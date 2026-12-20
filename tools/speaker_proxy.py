#!/usr/bin/env python3
"""Fast room-voice proxy and background-worker scheduler for the speaker house path.

The proxy is a persistent service (not a wake per call):

  * quick talk: a fast model (``opencode-go/deepseek-v4.1-flash`` by default,
    configurable in ``spatial/work/household/speaker-proxy.json``) streams text;
    ``SAY:`` lines are sent sentence-by-sentence through
    ``household_responder.SpeechStream`` to the Bose (with the Note3 fallback);
  * long work: the fast model emits ``JOB: <task>``; ``JobManager`` runs a
    separate OMP worker model in its own process, records progress in
    ``spatial/work/household/jobs/`` and the worker's ``NARRATE:``/``FINAL:``
    lines are sent back through the proxy model for spoken narration;
  * the call watcher keeps detecting room calls and playing the Yes clip; when
    this service's heartbeat is fresh it appends call events to
    ``speaker-proxy-inbox.jsonl`` instead of waking the speaker mind.

No direct tool calls run in the voice turn (``--no-tools``); workers have the
normal repository tools. The service heartbeats ``speaker-proxy.status.json`` so
the call watcher falls back to the old speaker wake if this process is down.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if "household_responder" in sys.modules:
    hr = sys.modules["household_responder"]
else:
    _spec = importlib.util.spec_from_file_location("household_responder", _HERE / "household_responder.py")
    hr = importlib.util.module_from_spec(_spec)
    sys.modules["household_responder"] = hr
    _spec.loader.exec_module(hr)
ht = hr.ht
if str(_HERE.parent / "src") not in sys.path:
    sys.path.insert(0, str(_HERE.parent / "src"))
from mishe_tauftauf import engine_router  # noqa: E402
from mishe_tauftauf.state_files import read_json, read_json_lines, write_json  # noqa: E402

WORK = hr.WORK
INBOX = "speaker-proxy-inbox.jsonl"
STATE = "speaker-proxy-state.json"
STATUS = "speaker-proxy.status.json"
CONFIG = "speaker-proxy.json"
JOBS = "jobs"

DEFAULT_CONFIG = {
    "proxy_model": "opencode-go/deepseek-v4.1-flash",
    "proxy_thinking": "low",
    "worker_model": "opencode-go/deepseek-v4.1-flash",
    "worker_thinking": "medium",
    "max_workers": 1,
    "voice_timeout_s": 45,
    "worker_timeout_s": 1500,
    "context_s": 120,
    "max_context_rows": 40,
    "narrate_progress_s": 30,
    "result_chars": 1200,
    "omp_bin": "omp",
    "call_max_age_s": 180,
}


def _config(site: Path) -> dict:
    """Load and validate the site-local proxy config; missing keys use defaults."""
    raw = read_json(site / WORK / CONFIG)
    if not isinstance(raw, dict):
        raw = {}
    cfg = dict(DEFAULT_CONFIG)
    for key, default in DEFAULT_CONFIG.items():
        value = raw.get(key, default)
        if isinstance(default, int) and not isinstance(default, bool):
            if isinstance(value, int) and not isinstance(value, bool):
                cfg[key] = value
        elif isinstance(default, str) and isinstance(value, str) and value:
            cfg[key] = value
    cfg["max_workers"] = max(1, min(4, int(cfg["max_workers"])))
    cfg["voice_timeout_s"] = max(5, min(300, int(cfg["voice_timeout_s"])))
    cfg["worker_timeout_s"] = max(30, min(7200, int(cfg["worker_timeout_s"])))
    cfg["context_s"] = max(15, min(900, int(cfg["context_s"])))
    cfg["max_context_rows"] = max(5, min(100, int(cfg["max_context_rows"])))
    cfg["narrate_progress_s"] = max(0, min(3600, int(cfg["narrate_progress_s"])))
    cfg["result_chars"] = max(200, min(4000, int(cfg["result_chars"])))
    cfg["call_max_age_s"] = max(10, min(900, int(cfg["call_max_age_s"])))
    return cfg


def _omp_env(site: Path, repo: Path) -> dict:
    env = dict(os.environ)
    env["MISHE_SEED_HOME"] = str(site.resolve())
    env["MISHE_REPO"] = str(repo.resolve())
    local_bin = str(Path.home() / ".local/bin")
    env["PATH"] = ":".join([str(site.resolve() / "bin"), local_bin,
                            env.get("PATH") or "/usr/local/bin:/usr/bin:/bin"])
    try:
        routes = engine_router.load_routes(site)
    except (OSError, ValueError, TypeError):
        routes = None
    if isinstance(routes, dict) and isinstance(routes.get("env"), dict):
        for key, value in routes["env"].items():
            if isinstance(key, str) and isinstance(value, str):
                env[key] = value
    return env


def _omp_command(cfg: dict, repo: Path, prompt_file: Path, model: str, thinking: str,
                 *, tools: bool) -> list[str]:
    cmd = [cfg["omp_bin"], "--print", "--no-session", "--no-extensions", "--no-skills",
           "--mode", "json", "--thinking", thinking, "--cwd", str(repo), "--model", model]
    if tools:
        overlay = _HERE.parent / "src" / "mishe_tauftauf" / "wake_omp_overlay.yml"
        if overlay.is_file():
            cmd += ["--config", str(overlay)]
        cmd += ["--approval-mode", "yolo"]
    else:
        cmd += ["--no-tools"]
    return [*cmd, f"@{prompt_file}"]


def _write_state(path: Path, payload) -> None:
    try:
        write_json(path, payload, fsync=False)
    except OSError:
        pass


class JobManager:
    """Persisted background jobs and their separate OMP worker processes."""

    def __init__(self, proxy: "SpeakerProxy"):
        self.proxy = proxy
        self.site = proxy.site
        self.repo = proxy.repo
        self.cfg = proxy.cfg
        self.root = self.site / WORK / JOBS
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._running: set[str] = set()
        self._threads: list[threading.Thread] = []
        self._recovered = False

    def _path(self, job_id: str) -> Path:
        return self.root / f"{job_id}.json"

    def _load(self, job_id: str) -> dict | None:
        try:
            record = read_json(self._path(job_id))
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    def _save(self, record: dict) -> None:
        _write_state(self._path(str(record.get("id"))), record)

    def _records(self) -> list[dict]:
        with self.lock:
            out = []
            for path in self.root.glob("*.json"):
                try:
                    record = read_json(path)
                except (OSError, ValueError):
                    continue
                if isinstance(record, dict) and isinstance(record.get("id"), str):
                    out.append(record)
            out.sort(key=lambda r: r.get("created", 0))
            return out

    def submit(self, task: str) -> str | None:
        task = ht.tidy(task)
        if not task:
            return None
        with self.lock:
            base = f"job-{time.time_ns()}"
            job_id = base
            serial = 1
            while self._path(job_id).exists():
                serial += 1
                job_id = f"{base}-{serial}"
            record = {"id": job_id, "task": task, "state": "queued", "created": time.time(),
                      "started": None, "ended": None, "progress": [], "result": "", "error": ""}
            self._save(record)
        self.proxy.log(f"job queued {job_id}")
        return job_id

    def start(self) -> None:
        self._recover()
        thread = threading.Thread(target=self._loop, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _recover(self) -> None:
        if self._recovered:
            return
        self._recovered = True
        for record in self._records():
            if record.get("state") == "running":
                record.update(state="unknown", ended=time.time(),
                              error="proxy restarted while this job was running; effect UNKNOWN")
                self._save(record)
                self.proxy.enqueue_narration(record, "failed", str(record["error"]))

    def _loop(self) -> None:
        while not self.proxy.stop.wait(0.2):
            records = self._records()
            with self.lock:
                running = len(self._running)
            for record in records:
                if running >= int(self.cfg["max_workers"]):
                    break
                job_id = str(record["id"])
                if record.get("state") != "queued":
                    continue
                with self.lock:
                    if job_id in self._running:
                        continue
                    self._running.add(job_id)
                thread = threading.Thread(target=self._run_job, args=(job_id,), daemon=True)
                self._threads.append(thread)
                thread.start()
                running += 1

    def _progress(self, job_id: str, message: str) -> None:
        message = ht.tidy(message)
        if not message:
            return
        with self.lock:
            record = self._load(job_id)
            if record is None:
                return
            progress = record.get("progress")
            if not isinstance(progress, list):
                progress = []
            progress.append({"at": time.time(), "text": message[:500]})
            record["progress"] = progress[-50:]
            now = time.time()
            last = record.get("last_narrated")
            should = not isinstance(last, (int, float)) or now - float(last) >= int(self.cfg["narrate_progress_s"])
            if should:
                record["last_narrated"] = now
            self._save(record)
        if should:
            self.proxy.enqueue_narration(record, "progress", message)

    def _run_job(self, job_id: str) -> None:
        record = self._load(job_id)
        if record is None:
            self._forget(job_id)
            return
        prompt_path = self.root / f"{job_id}.prompt.md"
        out_path = self.root / f"{job_id}.out.jsonl"
        err_path = self.root / f"{job_id}.err"
        record.update(state="running", started=time.time(), ended=None)
        self._save(record)
        self.proxy.log(f"job running {job_id}")
        proc = None
        timer = None
        timed_out = threading.Event()
        rc = 1
        error = ""
        result = ""
        try:
            prompt_path.write_text(self.proxy.worker_prompt(record), encoding="utf-8")
            cmd = _omp_command(self.cfg, self.repo, prompt_path, self.cfg["worker_model"],
                               self.cfg["worker_thinking"], tools=True)
            err_handle = err_path.open("w", encoding="utf-8", errors="replace")
            try:
                proc = subprocess.Popen(cmd, env=self.proxy.env, cwd=str(self.repo),
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=err_handle, text=True, bufsize=1,
                                        start_new_session=True)
            finally:
                err_handle.close()

            def kill() -> None:
                timed_out.set()
                if proc is not None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass

            timer = threading.Timer(int(self.cfg["worker_timeout_s"]), kill)
            timer.daemon = True
            timer.start()
            parser = ht.WorkerReplyParser()
            errors: list[str] = []
            with out_path.open("w", encoding="utf-8", errors="replace") as raw:
                if proc.stdout is not None:
                    for line in proc.stdout:
                        raw.write(line)
                        event = ht.omp_stream_event(line)
                        if event is None:
                            continue
                        kind, value = event
                        if kind == "text":
                            for message in parser.feed(value):
                                self._progress(job_id, message)
                        elif kind == "reset":
                            parser = ht.WorkerReplyParser()
                        elif kind == "error":
                            errors.append(value)
            rc = proc.wait()
            timer.cancel()
            narrations, result = parser.finish()
            for message in narrations:
                self._progress(job_id, message)
            if timed_out.is_set():
                error = f"worker timed out after {self.cfg['worker_timeout_s']}s"
            elif rc != 0:
                try:
                    err_text = ht.tidy(err_path.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    err_text = ""
                tail = err_text[-600:]
                error = f"worker exited {rc}" + (f": {tail}" if tail else "")
                if errors:
                    error += f" ({errors[-1][:200]})"
            elif not ht.tidy(result):
                result = "worker finished without a FINAL summary"
        except Exception as exc:
            error = f"worker launch failed: {type(exc).__name__}: {exc}"
            rc = 1
        finally:
            if timer is not None:
                timer.cancel()
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
        with self.lock:
            current = self._load(job_id)
            if current is not None:
                if error:
                    current.update(state="failed", error=error[:1000], result=ht.tidy(result),
                                   ended=time.time())
                else:
                    current.update(state="done", result=ht.tidy(result), error="", ended=time.time())
                self._save(current)
                final = dict(current)
            else:
                final = record
        self._forget(job_id)
        if error:
            self.proxy.log(f"job failed {job_id}: {error[:160]}")
            self.proxy.enqueue_narration(final, "failed", error)
        else:
            self.proxy.log(f"job done {job_id}")
            self.proxy.enqueue_narration(final, "done", result)

    def _forget(self, job_id: str) -> None:
        with self.lock:
            self._running.discard(job_id)

    def summary(self, limit: int = 5) -> list[str]:
        rows = self._records()[-limit:]
        out = []
        for record in reversed(rows):
            state = record.get("state", "unknown")
            task = str(record.get("task") or "")[:120]
            if state == "done":
                detail = str(record.get("result") or "")[:160]
            elif state in ("failed", "unknown"):
                detail = str(record.get("error") or "")[:160]
            else:
                progress = record.get("progress")
                messages = [p.get("text") for p in progress if isinstance(p, dict)] if isinstance(progress, list) else []
                detail = str(messages[-1])[:160] if messages else ""
            line = f"{state}: {task}"
            if detail:
                line += f" ({detail})"
            out.append(line)
        return out or ["no background jobs"]


class SpeakerProxy:
    """Persistent fast voice proxy; calls and narrations share one speech queue."""

    def __init__(self, site: Path, repo: Path, *, config: dict | None = None):
        self.site = Path(site).resolve()
        self.repo = Path(repo).resolve()
        self.cfg = _config(self.site) if config is None else dict(DEFAULT_CONFIG, **config)
        self.env = _omp_env(self.site, self.repo)
        self.stop = threading.Event()
        self.voice_queue: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = 0
        self._seq_lock = threading.Lock()
        self.jobs = JobManager(self)
        self._threads: list[threading.Thread] = []
        self._state_path = self.site / WORK / STATE

    def log(self, message: str) -> None:
        print(f"speaker-proxy: {message}", flush=True)

    def _enqueue(self, priority: int, kind: str, payload: dict) -> None:
        with self._seq_lock:
            self._seq += 1
            seq = self._seq
        self.voice_queue.put((priority, seq, kind, payload))

    def enqueue_call(self, event: dict) -> None:
        self._enqueue(0, "call", event)

    def enqueue_narration(self, record: dict, kind: str, text: str) -> None:
        self._enqueue(1, "narration", {
            "job_id": record.get("id"), "task": record.get("task"),
            "kind": kind, "text": ht.tidy(text),
        })

    def _wait_mouth_free(self, timeout_s: float = 30.0) -> bool:
        lock = self.site / WORK / hr.SPEAK_LOCK
        deadline = time.monotonic() + timeout_s
        while not self.stop.is_set():
            try:
                if not lock.exists():
                    return True
                until = ht.epoch_text(lock.read_text(encoding="utf-8"))
                if until is None or until <= time.time():
                    return True
            except OSError:
                return True
            if time.monotonic() >= deadline:
                return False
            self.stop.wait(0.2)
        return False

    def _new_stream(self):
        if not self._wait_mouth_free():
            self.log("mouth stayed busy; voice line skipped")
            return None
        try:
            return hr.SpeechStream(self.site, lang="ru")
        except hr.StreamRefused as exc:
            self.log(f"mouth refused ({getattr(exc, 'code', '?')}): {exc}")
            return None

    def _stream_model(self, prompt: str, *, model: str, thinking: str, tools: bool,
                      timeout_s: float, on_event) -> dict:
        """Run one OMP JSON stream and pass decoded events to on_event."""
        out = {"rc": 1, "timed_out": False, "error": ""}
        with tempfile.TemporaryDirectory(prefix="speaker-proxy-") as tmp:
            prompt_file = Path(tmp) / "prompt.md"
            prompt_file.write_text(prompt, encoding="utf-8")
            err_path = Path(tmp) / "err.txt"
            cmd = _omp_command(self.cfg, self.repo, prompt_file, model, thinking, tools=tools)
            proc = None
            timer = None
            timed_out = threading.Event()
            try:
                with err_path.open("w", encoding="utf-8", errors="replace") as err_handle:
                    proc = subprocess.Popen(cmd, env=self.env, cwd=str(self.repo),
                                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=err_handle, text=True, bufsize=1,
                                            start_new_session=True)
                def kill() -> None:
                    timed_out.set()
                    if proc is not None:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            pass
                timer = threading.Timer(timeout_s, kill)
                timer.daemon = True
                timer.start()
                if proc.stdout is not None:
                    for line in proc.stdout:
                        event = ht.omp_stream_event(line)
                        if event is not None:
                            on_event(event[0], event[1])
                out["rc"] = proc.wait()
                timer.cancel()
                out["timed_out"] = timed_out.is_set()
                try:
                    out["error"] = ht.tidy(err_path.read_text(encoding="utf-8", errors="replace"))[-600:]
                except OSError:
                    out["error"] = ""
            except Exception as exc:
                out["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                if timer is not None:
                    timer.cancel()
                if proc is not None and proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
        return out

    @staticmethod
    def _event_rows(event: dict) -> list[tuple[float, str]]:
        rows = event.get("rows")
        out: list[tuple[float, str]] = []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                epoch = row.get("t", row.get("epoch"))
                text = row.get("text")
                if isinstance(epoch, (int, float)) and not isinstance(epoch, bool) and isinstance(text, str):
                    out.append((float(epoch), text))
        return out

    def call_prompt(self, event: dict) -> str:
        rows = self._event_rows(event)[-int(self.cfg["max_context_rows"]):]
        lines = [
            "You are Mishe's fast room voice (speaker proxy). Speak to the people in the room briefly and naturally.",
            "Reply in the language of the latest call: Russian for Cyrillic speech, English for English.",
            "You have no tools in this voice turn. For anything that needs more than a short conversational reply",
            "(files, code, repository work, device checks, research, multi-step analysis), delegate to a background",
            "worker: output a line starting exactly `JOB: ` with a clear self-contained task description.",
            "Output `SAY: <short spoken reply>` for what the room should hear, and optionally a following `JOB: ...` line.",
            "Never claim a job is done unless the job list below says done; you may report progress from it.",
            "Keep the spoken reply to one or two short sentences so it streams quickly.",
            "",
            "Room transcript around the call (UTC times):",
        ]
        for epoch, text in rows:
            lines.append(f"{ht.stamp_utc(epoch)} {text}")
        lines.append("")
        lines.append("Background jobs (recent / active):")
        for line in self.jobs.summary():
            lines.append(f"- {line}")
        call_time = event.get("t")
        if isinstance(call_time, (int, float)) and not isinstance(call_time, bool):
            lines.append("")
            lines.append(f"Latest call UTC: {ht.stamp_utc(float(call_time))}")
        lines.append("")
        lines.append("Now answer the room.")
        return "\n".join(lines) + "\n"

    def narration_prompt(self, item: dict) -> str:
        kind = item.get("kind", "update")
        task = ht.tidy(str(item.get("task") or ""))[:400]
        text = ht.tidy(str(item.get("text") or ""))[:int(self.cfg["result_chars"])]
        lines = [
            "You are Mishe's fast room voice narrating a background worker update to the people in the room.",
            "Say one brief sentence in Russian (or in the update's language if it is clearly English).",
            "Use only facts in the update below; do not invent results. Output only the sentence, optionally prefixed `SAY: `.",
            f"Task: {task}",
            f"Update kind: {kind}",
            f"Update: {text}",
        ]
        return "\n".join(lines) + "\n"

    def worker_prompt(self, record: dict) -> str:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        lines = [
            "# Background task for Mishe's room voice",
            "",
            f"Current UTC time: {now}",
            f"Site home: {self.site}",
            f"Repository: {self.repo}",
            f"Task id: {record.get('id')}",
            "",
            "Task:",
            str(record.get("task") or ""),
            "",
            "Work autonomously with the available tools. You are the long-task worker behind Mishe's",
            "room voice: do not speak or play audio yourself. Check repository and site evidence before",
            "acting, keep changes scoped and tested when you edit code, and report honestly if blocked.",
            "",
            "Protocol: while working, whenever there is a useful milestone, write a standalone assistant",
            "line starting `NARRATE: ` with one short Russian sentence for the room (at most one every",
            "~30 seconds; skip trivial steps). When finished, write a standalone line starting `FINAL: `",
            "with a concise Russian summary of what happened and what the room should know. Do not emit",
            "`FINAL:` before you are done, and do not put `NARRATE:` or `FINAL:` inside tool output.",
        ]
        return "\n".join(lines) + "\n"

    def _handle_call(self, event: dict) -> None:
        t = event.get("t")
        if not isinstance(t, (int, float)) or isinstance(t, bool):
            self.log("ignored malformed call event")
            return
        if time.time() - float(t) > int(self.cfg["call_max_age_s"]):
            self.log(f"ignored stale call from {ht.stamp_utc(float(t))}Z")
            return
        if hr.quiet(self.site):
            return
        prompt = self.call_prompt(event)
        parser = ht.ProxyReplyParser()
        stream = None
        submitted: list[str] = []
        model_error = ""

        def on_event(kind: str, value: str) -> None:
            nonlocal parser, stream, model_error
            if kind == "reset":
                parser = ht.ProxyReplyParser()
                return
            if kind == "error":
                model_error = value
                return
            if kind != "text":
                return
            speech, tasks = parser.feed(value)
            if speech:
                if stream is None:
                    stream = self._new_stream()
                if stream is not None:
                    stream.feed(speech)
            for task in tasks:
                job_id = self.jobs.submit(task)
                if job_id:
                    submitted.append(job_id)

        result = self._stream_model(prompt, model=self.cfg["proxy_model"],
                                    thinking=self.cfg["proxy_thinking"], tools=False,
                                    timeout_s=int(self.cfg["voice_timeout_s"]), on_event=on_event)
        speech, tasks = parser.finish()
        if speech:
            if stream is None:
                stream = self._new_stream()
            if stream is not None:
                stream.feed(speech)
        for task in tasks:
            job_id = self.jobs.submit(task)
            if job_id:
                submitted.append(job_id)
        if stream is not None:
            rc, used = stream.finish()
            self.log(f"call answered on {used} rc={rc} jobs={len(submitted)}")
        else:
            self.log(f"call handled without speech jobs={len(submitted)}")
        if model_error or result["timed_out"] or (result["rc"] != 0 and stream is None):
            why = model_error or ("timeout" if result["timed_out"] else f"rc={result['rc']}")
            self.log(f"voice model problem: {why[:160]}")

    def _handle_narration(self, item: dict) -> None:
        if hr.quiet(self.site):
            return
        prompt = self.narration_prompt(item)
        parser = ht.ProxyReplyParser()
        stream = None
        model_error = ""

        def on_event(kind: str, value: str) -> None:
            nonlocal parser, stream, model_error
            if kind == "reset":
                parser = ht.ProxyReplyParser()
                return
            if kind == "error":
                model_error = value
                return
            if kind != "text":
                return
            speech, _ignored = parser.feed(value)
            if speech:
                if stream is None:
                    stream = self._new_stream()
                if stream is not None:
                    stream.feed(speech)

        result = self._stream_model(prompt, model=self.cfg["proxy_model"],
                                    thinking=self.cfg["proxy_thinking"], tools=False,
                                    timeout_s=int(self.cfg["voice_timeout_s"]), on_event=on_event)
        speech, _ignored = parser.finish()
        if speech:
            if stream is None:
                stream = self._new_stream()
            if stream is not None:
                stream.feed(speech)
        if stream is None and not model_error and not result["timed_out"] and result["rc"] == 0:
            text = ht.tidy(str(item.get("text") or ""))[:400]
            fallback = {
                "done": f"Задача выполнена: {text}" if text else "Задача выполнена.",
                "failed": f"С задачей проблема: {text}" if text else "С задачей проблема.",
                "progress": f"Обновление: {text}" if text else "",
            }.get(str(item.get("kind")), f"Обновление: {text}" if text else "")
            if fallback:
                stream = self._new_stream()
                if stream is not None:
                    stream.feed(fallback)
        if stream is not None:
            rc, used = stream.finish()
            self.log(f"narration spoken on {used} rc={rc}")
        if model_error or result["timed_out"] or (result["rc"] != 0 and stream is None):
            why = model_error or ("timeout" if result["timed_out"] else f"rc={result['rc']}")
            self.log(f"narration model problem: {why[:160]}")

    def _voice_loop(self) -> None:
        while not self.stop.is_set():
            try:
                _priority, _seq, kind, payload = self.voice_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if kind == "call":
                    self._handle_call(payload)
                else:
                    self._handle_narration(payload)
            except Exception as exc:
                self.log(f"voice error ({kind}): {type(exc).__name__}: {exc}")
            finally:
                self.voice_queue.task_done()

    def start(self) -> None:
        self.jobs.start()
        thread = threading.Thread(target=self._voice_loop, daemon=True)
        self._threads.append(thread)
        thread.start()

    def heartbeat(self) -> None:
        _write_state(self.site / WORK / STATUS, {
            "pid": os.getpid(), "updated": time.time(), "state": "running",
            "queued_voice": self.voice_queue.qsize(),
            "jobs": len(self.jobs._records()),
        })

    def run(self) -> int:
        inbox_path = self.site / WORK / INBOX
        state = read_json(self._state_path)
        count = state.get("line_count") if isinstance(state, dict) else 0
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            count = 0
        self.log(f"started site={self.site} repo={self.repo}")
        self.start()
        last_beat = 0.0
        try:
            while not self.stop.is_set():
                now = time.time()
                if now - last_beat >= 2.0:
                    self.heartbeat()
                    last_beat = now
                events = read_json_lines(inbox_path)
                if len(events) < count:
                    count = 0
                if len(events) > count:
                    for event in events[count:]:
                        if isinstance(event, dict):
                            self.enqueue_call(event)
                    count = len(events)
                    _write_state(self._state_path, {"line_count": count})
                self.stop.wait(0.2)
        finally:
            self.stop.set()
            try:
                (self.site / WORK / STATUS).unlink(missing_ok=True)
            except OSError:
                pass
            self.log("stopped")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Persistent room-voice proxy and worker scheduler")
    parser.add_argument("--site")
    parser.add_argument("--repo")
    args = ht.parse_argv(parser, argv)
    site = hr.site_root(args.site)
    repo = Path(args.repo).resolve() if args.repo else site.parent
    proxy = SpeakerProxy(site, repo)

    def stop_handler(_signum, _frame):
        proxy.stop.set()

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    return proxy.run()


if __name__ == "__main__":
    raise SystemExit(main())

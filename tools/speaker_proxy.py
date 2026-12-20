#!/usr/bin/env python3
"""Persistent room-voice agent for the speaker house path.

One agent handles the room: each trigger gives it the text-around-us transcript
since its last check plus any background job result; it decides whether to
speak, act, or continue. All assistant text is streamed sentence-by-sentence
through ``household_responder.SpeechStream`` to the Bose speaker (Note3
fallback); thinking and tool calls are not spoken. The agent has the normal
repository tools and can launch a background worker via
``tools/speaker_job.py submit``; when that worker finishes, its result arrives
as another trigger and the same agent announces it.

The call watcher keeps detecting calls and plays the Yes clip; while this
service's heartbeat is fresh it appends call events to
``spatial/work/household/speaker-proxy-inbox.jsonl``. If the heartbeat goes
stale the watcher falls back to the normal speaker wake/DM path.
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
from mishe_tauftauf import engine_omp, engine_router, text_around_us as tau  # noqa: E402
from mishe_tauftauf.state_files import read_json, read_json_lines, write_json  # noqa: E402

WORK = hr.WORK
INBOX = "speaker-proxy-inbox.jsonl"
STATE = "speaker-proxy-state.json"
STATUS = "speaker-proxy.status.json"
CONFIG = "speaker-proxy.json"
JOBS = "jobs"

DEFAULT_CONFIG = {
    "agent_model": "opencode-go/deepseek-v4.1-flash",
    "agent_thinking": "low",
    "worker_model": "opencode-go/deepseek-v4.1-flash",
    "worker_thinking": "medium",
    "max_workers": 1,
    "agent_timeout_s": 180,
    "worker_timeout_s": 1500,
    "context_s": 120,
    "max_context_rows": 80,
    "omp_bin": "omp",
}


def _config(site: Path) -> dict:
    """Load and validate the site-local agent config; missing keys use defaults."""
    raw = read_json(site / WORK / CONFIG)
    if not isinstance(raw, dict):
        raw = {}
    if "agent_model" not in raw and isinstance(raw.get("proxy_model"), str):
        raw = dict(raw, agent_model=raw["proxy_model"])
    if "agent_thinking" not in raw and isinstance(raw.get("proxy_thinking"), str):
        raw = dict(raw, agent_thinking=raw["proxy_thinking"])
    cfg = dict(DEFAULT_CONFIG)
    for key, default in DEFAULT_CONFIG.items():
        value = raw.get(key, default)
        if isinstance(default, int) and not isinstance(default, bool):
            if isinstance(value, int) and not isinstance(value, bool):
                cfg[key] = value
        elif isinstance(default, str) and isinstance(value, str) and value:
            cfg[key] = value
    cfg["max_workers"] = max(1, min(4, int(cfg["max_workers"])))
    cfg["agent_timeout_s"] = max(15, min(1800, int(cfg["agent_timeout_s"])))
    cfg["worker_timeout_s"] = max(30, min(7200, int(cfg["worker_timeout_s"])))
    cfg["context_s"] = max(15, min(900, int(cfg["context_s"])))
    cfg["max_context_rows"] = max(5, min(200, int(cfg["max_context_rows"])))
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


def _omp_command(cfg: dict, repo: Path, prompt_file: Path, model: str, thinking: str) -> list[str]:
    cmd = engine_omp.command(model, repo, prompt_file, thinking)
    cmd[0] = cfg["omp_bin"]
    return cmd


def _write_state(path: Path, payload) -> None:
    try:
        write_json(path, payload, fsync=False)
    except OSError:
        pass


def _job_root(site: Path) -> Path:
    root = Path(site) / WORK / JOBS
    root.mkdir(parents=True, exist_ok=True)
    return root


def submit_job(site: Path, task: str) -> str | None:
    """Persist a queued background job; safe to call from the agent's shell."""
    task = ht.tidy(task)
    if not task:
        return None
    root = _job_root(site)
    base = f"job-{time.time_ns()}-{os.getpid()}"
    job_id = base
    serial = 1
    while (root / f"{job_id}.json").exists():
        serial += 1
        job_id = f"{base}-{serial}"
    record = {"id": job_id, "task": task, "state": "queued", "created": time.time(),
              "started": None, "ended": None, "progress": [], "result": "", "error": ""}
    write_json(root / f"{job_id}.json", record)
    return job_id


class JobManager:
    """Persisted background jobs and their separate OMP worker processes."""

    def __init__(self, proxy: "SpeakerProxy"):
        self.proxy = proxy
        self.site = proxy.site
        self.repo = proxy.repo
        self.cfg = proxy.cfg
        self.root = _job_root(self.site)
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
        job_id = submit_job(self.site, task)
        if job_id:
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
                self.proxy.notify_job(record, "unknown", str(record["error"]))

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
            self._save(record)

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
                               self.cfg["worker_thinking"])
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
            _narrations, result = parser.finish()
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
            self.proxy.notify_job(final, "failed", error)
        else:
            self.proxy.log(f"job done {job_id}")
            self.proxy.notify_job(final, "done", result)

    def _forget(self, job_id: str) -> None:
        with self.lock:
            self._running.discard(job_id)

    def summary(self, limit: int = 8) -> list[str]:
        rows = self._records()[-limit:]
        out = []
        for record in reversed(rows):
            state = record.get("state", "unknown")
            task = str(record.get("task") or "")[:140]
            if state == "done":
                detail = str(record.get("result") or "")[:180]
            elif state in ("failed", "unknown"):
                detail = str(record.get("error") or "")[:180]
            else:
                progress = record.get("progress")
                messages = [p.get("text") for p in progress if isinstance(p, dict)] if isinstance(progress, list) else []
                detail = str(messages[-1])[:180] if messages else ""
            line = f"{state}: {task}"
            if detail:
                line += f" ({detail})"
            out.append(line)
        return out or ["no background jobs"]


class SpeakerProxy:
    """One room agent running turns over transcript events and job results."""

    def __init__(self, site: Path, repo: Path, *, config: dict | None = None):
        self.site = Path(site).resolve()
        self.repo = Path(repo).resolve()
        base = _config(self.site) if config is None else dict(DEFAULT_CONFIG, **config)
        self.cfg = base
        self.env = _omp_env(self.site, self.repo)
        self.stop = threading.Event()
        self.triggers: queue.Queue = queue.Queue()
        self.jobs = JobManager(self)
        self._threads: list[threading.Thread] = []
        self._state_path = self.site / WORK / STATE
        self._state_lock = threading.Lock()
        state = read_json(self._state_path)
        self._state = state if isinstance(state, dict) else {}
        last = self._state.get("last_seen")
        self.last_seen = float(last) if isinstance(last, (int, float)) and not isinstance(last, bool) else None

    def log(self, message: str) -> None:
        print(f"speaker-proxy: {message}", flush=True)

    def _save_cursor(self, last_seen: float | None = None, line_count: int | None = None) -> None:
        with self._state_lock:
            if last_seen is not None:
                self.last_seen = last_seen
                self._state["last_seen"] = last_seen
            if line_count is not None:
                self._state["line_count"] = line_count
            _write_state(self._state_path, self._state)

    def enqueue_call(self, event: dict) -> None:
        self.triggers.put(("call", event))

    def notify_job(self, record: dict, state: str, text: str) -> None:
        self.triggers.put(("job", {
            "job_id": record.get("id"), "task": record.get("task"),
            "state": state, "text": ht.tidy(text),
        }))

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
            self.log("mouth stayed busy; spoken text skipped")
            return None
        try:
            return hr.SpeechStream(self.site, lang="ru")
        except hr.StreamRefused as exc:
            self.log(f"mouth refused ({getattr(exc, 'code', '?')}): {exc}")
            return None

    def _stream_model(self, prompt: str, *, model: str, thinking: str,
                      timeout_s: float, on_event) -> dict:
        out = {"rc": 1, "timed_out": False, "error": ""}
        with tempfile.TemporaryDirectory(prefix="speaker-proxy-") as tmp:
            prompt_file = Path(tmp) / "prompt.md"
            prompt_file.write_text(prompt, encoding="utf-8")
            err_path = Path(tmp) / "err.txt"
            cmd = _omp_command(self.cfg, self.repo, prompt_file, model, thinking)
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

    def _fresh_transcript(self, now: float) -> tuple[list[dict], list[dict]]:
        last = self.last_seen
        if last is None:
            last = now - min(int(self.cfg["context_s"]), 120)
        lookback = max(float(self.cfg["context_s"]), now - last + 5.0)
        lookback = min(lookback, 1800.0)
        rows = tau.recent(self.site, now, lookback)
        fresh: list[dict] = []
        history: list[dict] = []
        for row in rows:
            epoch = row.get("epoch")
            if not isinstance(epoch, (int, float)) or isinstance(epoch, bool):
                continue
            if float(epoch) > last:
                fresh.append(row)
            else:
                history.append(row)
        history_limit = int(self.cfg["max_context_rows"])
        if len(fresh) > history_limit:
            fresh = fresh[-history_limit:]
        if len(history) > 12:
            history = history[-12:]
        return fresh, history

    def _rows_text(self, rows: list[dict]) -> list[str]:
        lines = []
        for row in rows:
            epoch = row.get("epoch")
            text = str(row.get("text") or "")
            if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):
                lines.append(f"{ht.stamp_utc(float(epoch))} {text}")
        return lines

    def _event_lines(self, triggers: list[tuple[str, dict]]) -> list[str]:
        lines: list[str] = []
        for kind, payload in triggers:
            if kind == "call":
                t = payload.get("t")
                if isinstance(t, (int, float)) and not isinstance(t, bool):
                    lines.append(f"A call to Mishe was heard at {ht.stamp_utc(float(t))} UTC.")
                else:
                    lines.append("A call to Mishe was heard.")
            elif kind == "job":
                state = payload.get("state", "update")
                task = ht.tidy(str(payload.get("task") or ""))
                text = ht.tidy(str(payload.get("text") or ""))
                lines.append(f"Background job {payload.get('job_id')} is {state}. Task: {task}")
                if text:
                    lines.append(f"Job result/update: {text}")
            elif kind == "continue":
                lines.append("More room talk arrived; decide whether you need to continue.")
        return lines

    def agent_prompt(self, triggers: list[tuple[str, dict]], fresh: list[dict],
                     history: list[dict]) -> str:
        lines = [
            "You are Mishe's room voice and coordinator: one mind talking with the people in the room.",
            "ALL assistant text you write is streamed directly to the room speaker as audio. Thinking and",
            "tool calls are not spoken. You have the normal repository and host tools.",
            "You receive the room's text-around-us transcript since your last check. Decide whether to speak,",
            "act, or continue; if nothing needs saying, output no text and end the turn.",
            "Use tools directly for quick checks or work. For anything that will take a while, launch a",
            "background worker job so you can keep talking, then announce its result when it comes back:",
            f"  bash: .venv/bin/python tools/speaker_job.py submit --site {self.site} --task \"<self-contained task>\"",
            "A background job runs a separate worker model in its own process; when it finishes, its result",
            "arrives in a later turn of yours and you decide how to tell the room. Do not call",
            "household_responder.py yourself; your text is the mouth.",
            "Keep spoken answers natural and in the room's language; explain what matters, briefly.",
            "",
            "What the room said since your last check (UTC):",
        ]
        fresh_lines = self._rows_text(fresh)
        lines += fresh_lines or ["(nothing new was said)"]
        if history:
            lines.append("")
            lines.append("Earlier transcript context you already saw (UTC):")
            lines += self._rows_text(history)
        events = self._event_lines(triggers)
        if events:
            lines.append("")
            lines.append("Events that woke this check:")
            lines += events
        lines.append("")
        lines.append("Background jobs (recent / active):")
        for line in self.jobs.summary():
            lines.append(f"- {line}")
        lines.append("")
        lines.append("Now decide and act. If you speak, output only what the room should hear.")
        return "\n".join(lines) + "\n"

    def worker_prompt(self, record: dict) -> str:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        lines = [
            "# Background task for Mishe's room coordinator",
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
            "room voice: do not play audio or talk to the room yourself. Check repository and site",
            "evidence before acting, keep changes scoped and tested when you edit code, and report",
            "honestly if blocked.",
            "",
            "When finished, write a standalone assistant line starting `FINAL: ` with a concise summary",
            "of what happened and what the room should know. Do not emit `FINAL:` before you are done.",
        ]
        return "\n".join(lines) + "\n"

    def _agent_turn(self, triggers: list[tuple[str, dict]]) -> None:
        if hr.quiet(self.site):
            return
        now = time.time()
        fresh, history = self._fresh_transcript(now)
        events = self._event_lines(triggers)
        if not fresh and not events:
            return
        prompt = self.agent_prompt(triggers, fresh, history)
        stream = None
        stream_attempted = False
        model_error = ""

        def on_event(kind: str, value: str) -> None:
            nonlocal stream, stream_attempted, model_error
            if kind == "error":
                model_error = value
                return
            if kind != "text" or not value:
                return
            if not stream_attempted:
                stream_attempted = True
                stream = self._new_stream()
            if stream is not None:
                stream.feed(value)

        result = self._stream_model(prompt, model=self.cfg["agent_model"],
                                    thinking=self.cfg["agent_thinking"],
                                    timeout_s=int(self.cfg["agent_timeout_s"]), on_event=on_event)
        if fresh:
            newest = max(float(r["epoch"]) for r in fresh
                         if isinstance(r.get("epoch"), (int, float)) and not isinstance(r.get("epoch"), bool))
            self._save_cursor(last_seen=newest)
        if stream is not None:
            rc, used = stream.finish()
            self.log(f"agent spoke on {used} rc={rc}")
        else:
            self.log("agent stayed silent")
        if model_error or result["timed_out"] or (result["rc"] != 0 and stream is None):
            why = model_error or ("timeout" if result["timed_out"] else f"rc={result['rc']} {result['error']}")
            self.log(f"agent model problem: {why[:200]}")

    def _agent_loop(self) -> None:
        while not self.stop.is_set():
            try:
                first = self.triggers.get(timeout=0.2)
            except queue.Empty:
                continue
            items = [first]
            while True:
                try:
                    items.append(self.triggers.get_nowait())
                except queue.Empty:
                    break
            try:
                self._agent_turn(items)
                fresh_after, _ = self._fresh_transcript(time.time())
                if fresh_after and not self.stop.is_set() and not hr.quiet(self.site):
                    self.triggers.put(("continue", {}))
            except Exception as exc:
                self.log(f"agent turn error: {type(exc).__name__}: {exc}")
            finally:
                for _ in items:
                    self.triggers.task_done()

    def start(self) -> None:
        self.jobs.start()
        thread = threading.Thread(target=self._agent_loop, daemon=True)
        self._threads.append(thread)
        thread.start()

    def heartbeat(self) -> None:
        _write_state(self.site / WORK / STATUS, {
            "pid": os.getpid(), "updated": time.time(), "state": "running",
            "queued_triggers": self.triggers.qsize(),
            "jobs": len(self.jobs._records()),
        })

    def run(self) -> int:
        inbox_path = self.site / WORK / INBOX
        state = self._state
        count = state.get("line_count") if isinstance(state.get("line_count"), int) and not isinstance(state.get("line_count"), bool) else 0
        if count < 0:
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
                    self._save_cursor(line_count=count)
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
    parser = argparse.ArgumentParser(description="Persistent room-voice agent and worker scheduler")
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

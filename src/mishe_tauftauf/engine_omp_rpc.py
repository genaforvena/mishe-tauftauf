"""Run one wake as a live ``omp --mode rpc`` session.

The speaker mind answers people in real time. A one-shot engine turn cannot
hear room talk or messages that arrive after its dossier was built, and the
separate speaker proxy duplicated the wake lifecycle, model choice, wall and
mouth. Here the normal wake keeps its lock, dispatch, dossier and yield; the
selected omp candidate runs as one RPC process for that wake and receives new
text-around-us rows and addressed mail while it is awake (a call steers the
live turn; other updates queue as follow-ups).

The session ends on the engine's terminal ``agent_end``. A session that called
``mishe yield`` exits like any other yielded wake; one that ended without a
yield leaves the receipt missing and the next wake reconciles it.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import engine_boundary, engine_process, feed, text_around_us as tau, wall_text, yielding
from .engine_errors import EngineNotStarted, EngineRejected, EngineTimeout
from .state_files import read_json, read_json_lines, write_json

UPDATE_POLL_S = 0.5
CLOSE_GRACE_S = 10.0
WORK = Path("spatial/work/household")
RESPONDER = WORK / "responder.jsonl"
QUIET_FLAGS = ("quiet.flag", "speech-quiet.json")


def _quiet(home: Path | None) -> bool:
    if home is None:
        return False
    return any((home / WORK / name).exists() for name in QUIET_FLAGS)


def _own_spoken_spans(home: Path) -> list[tuple[float, float]]:
    """Intervals when Mishe's own voice played; old segments must not wake it again."""
    spans: list[tuple[float, float]] = []
    for row in read_json_lines(home / RESPONDER):
        if not isinstance(row, dict) or row.get("kind") != "spoken":
            continue
        t = row.get("t")
        if not isinstance(t, (int, float)) or isinstance(t, bool):
            continue
        end = row.get("end")
        tail = (float(end) if isinstance(end, (int, float)) and not isinstance(end, bool)
                and float(t) <= float(end) <= float(t) + 600 else float(t))
        spans.append((float(t), tail + 1.0))
    return spans


def _transcript_updates(home: Path, after_epoch: float, now: float) -> list[tuple[float, str]]:
    """Room-talk rows newer than ``after_epoch``, excluding Mishe's own spoken intervals."""
    window = max(5.0, min(3600.0, now - after_epoch + 5.0))
    rows = tau.recent(home, now, window)
    spans = _own_spoken_spans(home)
    out: list[tuple[float, str]] = []
    for row in rows:
        epoch = row.get("epoch")
        text = row.get("text")
        if (not isinstance(epoch, (int, float)) or isinstance(epoch, bool)
                or not isinstance(text, str) or not text):
            continue
        value = float(epoch)
        if value <= after_epoch:
            continue
        if any(start <= value <= end for start, end in spans):
            continue
        out.append((round(value, 1), text))
    return out


def _mail_updates(home: Path, role: str, after_seq: int) -> list[tuple[int, str, str, str]]:
    """Addressed tape entries newer than ``after_seq``: (sequence, timestamp, source, body)."""
    if not role:
        return []
    out: list[tuple[int, str, str, str]] = []
    for entry in feed.Feed(home).role_entries(role):
        if entry.sequence <= after_seq or not wall_text.addressed(entry, role):
            continue
        out.append((entry.sequence, entry.timestamp, entry.source, entry.body))
    out.sort(key=lambda row: row[0])
    return out


def _formatted_update(transcript: list[tuple[float, str]],
                      mail: list[tuple[int, str, str, str]]) -> str:
    parts = ["[text update while you are awake]"]
    if transcript:
        parts.append("New room talk (text-around-us, rough far-field transcript, UTC):")
        for epoch, text in transcript:
            parts.append(f"{time.strftime('%H:%M:%S', time.gmtime(epoch))} {text}")
    if mail:
        parts.append("New messages addressed to you on the plant tape:")
        for seq, stamp, _source, body in mail:
            parts.append(f"- #{seq} {stamp}: {body}")
    parts.append("Decide whether to answer or act. Speak to the room through the mouth; "
                 "keep working in this wake and call `mishe yield` before your turn ends.")
    return "\n".join(parts) + "\n"


def _inbox_ns(home: Path, role: str) -> int | None:
    try:
        return (home / "inbox" / role).stat().st_mtime_ns
    except OSError:
        return None


def _advance_snapshot(home: Path, key: str, *, tape_seq: int | None = None,
                      inbox_ns: int | None = None) -> None:
    """Record that the live session saw work that arrived during the wake.

    The wake settles its cursor from this snapshot. Without this, mail and the
    inbox touch consumed by the live session would wake the role again for the
    same text.
    """
    path = yielding.snapshot_path(home, key)
    try:
        raw = read_json(path)
    except (OSError, ValueError):
        return
    if not isinstance(raw, dict) or not isinstance(raw.get("snapshot"), dict):
        return
    snap = raw["snapshot"]
    changed = False
    if tape_seq is not None and tape_seq > int(snap.get("tape_seq") or 0):
        snap["tape_seq"] = tape_seq
        changed = True
    if inbox_ns is not None and inbox_ns > int(snap.get("inbox_ns") or 0):
        snap["inbox_ns"] = inbox_ns
        changed = True
    if changed:
        try:
            write_json(path, raw, fsync=False)
        except OSError:
            pass


class _Session:
    def __init__(self, proc: subprocess.Popen, stream_path: Path, err_path: Path,
                 *, home: Path | None, role: str, wake_key: str | None,
                 transcript_after: float, prompt_text: str):
        self.proc = proc
        self.stream_path = stream_path
        self.err_path = err_path
        self.home = home
        self.role = role
        self.wake_key = wake_key
        self.prompt_text = prompt_text
        self.transcript_cursor = transcript_after
        self.mail_cursor = 0
        if home is not None and wake_key:
            try:
                raw = read_json(yielding.snapshot_path(home, wake_key))
            except (OSError, ValueError):
                raw = None
            snap = raw.get("snapshot") if isinstance(raw, dict) else None
            if isinstance(snap, dict):
                value = snap.get("tape_seq")
                if isinstance(value, int) and not isinstance(value, bool):
                    self.mail_cursor = value
        self.lock = threading.RLock()
        self.write_lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.stop = threading.Event()
        self.ready = False
        self.terminal_end = False
        self.agent_started = False
        self.local_only = False
        self.prompt_error = ""
        self.reader_error = ""
        self._chunks = engine_boundary.RpcFrameDecoder()
        self._reader = threading.Thread(target=self._read_loop, name="omp-rpc-reader", daemon=True)
        self._controller = threading.Thread(target=self._control_loop, name="omp-rpc-control", daemon=True)

    def start(self) -> None:
        self._reader.start()
        self._controller.start()

    def _record_error(self, message: str) -> None:
        try:
            with self.err_path.open("a", encoding="utf-8", errors="replace") as handle:
                handle.write(message + "\n")
        except OSError:
            pass

    def _send(self, frame: dict) -> bool:
        line = json.dumps(frame, ensure_ascii=False) + "\n"
        with self.write_lock:
            try:
                if self.proc.stdin is None:
                    return False
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
                return True
            except (BrokenPipeError, OSError, ValueError):
                return False

    def _read_loop(self) -> None:
        skip = ("ready", "response", "extension_ui_request", "available_commands_update")
        try:
            if self.proc.stdout is None:
                return
            with self.stream_path.open("a", encoding="utf-8") as stream_handle:
                for line in self.proc.stdout:
                    if not line:
                        continue
                    frame = self._chunks.push(line)
                    if frame is None:
                        self._record_error("malformed or incomplete RPC frame")
                        continue
                    if frame.get("type") not in skip:
                        stream_handle.write(json.dumps(frame, ensure_ascii=False,
                                                       separators=(",", ":")) + "\n")
                        stream_handle.flush()
                    self._observe(frame)
        except Exception as exc:  # a broken pipe must close the session, not hang the wake
            self._record_error(f"RPC reader failed: {type(exc).__name__}: {exc}")
            with self.cond:
                self.reader_error = f"{type(exc).__name__}: {exc}"
                self.cond.notify_all()
        finally:
            with self.cond:
                self.ready = False
                self.cond.notify_all()

    def _observe(self, frame: dict) -> None:
        kind = frame.get("type")
        with self.cond:
            if kind == "ready":
                self.ready = True
            elif kind == "response":
                command = frame.get("command")
                if command == "prompt" and frame.get("success") is False:
                    self.prompt_error = str(frame.get("error") or "prompt failed")
                data = frame.get("data")
                if command == "prompt" and isinstance(data, dict) and data.get("agentInvoked") is False:
                    self.local_only = True
            elif kind == "prompt_result":
                if frame.get("agentInvoked") is False:
                    self.local_only = True
            elif kind == "agent_start":
                self.agent_started = True
                self.terminal_end = False
            elif kind == "agent_end":
                if frame.get("isTerminal") is not False:
                    self.terminal_end = True
            elif kind == "extension_ui_request":
                self._answer_ui(frame)
            self.cond.notify_all()

    def _answer_ui(self, frame: dict) -> None:
        request_id = frame.get("id")
        method = frame.get("method")
        if not isinstance(request_id, str):
            return
        if method in ("confirm", "select", "input", "editor"):
            response = {"type": "extension_ui_response", "id": request_id, "cancelled": True}
            if method == "confirm":
                response = {"type": "extension_ui_response", "id": request_id, "confirmed": False}
            self._send(response)

    def _wait_ready(self) -> bool:
        with self.cond:
            while not self.stop.is_set() and self.proc.poll() is None:
                if self.ready:
                    return True
                self.cond.wait(0.2)
        return False

    def _close_stdin(self) -> None:
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except (OSError, ValueError):
            pass

    def _finish_process(self) -> None:
        self._close_stdin()
        deadline = time.monotonic() + CLOSE_GRACE_S
        while self.proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except OSError:
                pass
            deadline = time.monotonic() + 2.0
            while self.proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass

    def _control_loop(self) -> None:
        try:
            if not self._wait_ready():
                return
            self._send({"id": "protocol-1", "type": "negotiate_protocol", "protocolVersion": 2})
            self._send({"id": "prompt-1", "type": "prompt", "message": self.prompt_text})
            update_id = 0
            while not self.stop.is_set() and self.proc.poll() is None:
                with self.cond:
                    terminal = self.terminal_end
                    started = self.agent_started
                    local_only = self.local_only
                    prompt_error = self.prompt_error
                if terminal or local_only or prompt_error:
                    break
                receipt = bool(self.home is not None and self.wake_key
                               and yielding.receipt_path(self.home, self.wake_key).exists())
                if receipt:
                    # The mind has ended its wake; let its current turn finish and
                    # leave later text for the next wake.
                    with self.cond:
                        self.cond.wait(0.1)
                    continue
                if self.home is not None and started:
                    now = time.time()
                    try:
                        rows = _transcript_updates(self.home, self.transcript_cursor, now)
                    except (OSError, ValueError):
                        rows = []
                    mail = []
                    try:
                        mail = _mail_updates(self.home, self.role, self.mail_cursor)
                    except (OSError, ValueError, feed.FeedError):
                        mail = []
                    if rows:
                        self.transcript_cursor = max(
                            [self.transcript_cursor] + [epoch for epoch, _ in rows])
                    transcript = [] if _quiet(self.home) else rows
                    if transcript or mail:
                        update_id += 1
                        called = any(source == "household-talk" for _, _, source, _ in mail)
                        frame = {
                            "id": f"update-{update_id}",
                            "type": "steer" if called else "follow_up",
                            "message": _formatted_update(transcript, mail),
                        }
                        with self.cond:
                            if self.terminal_end or self.stop.is_set():
                                break
                        if not self._send(frame):
                            break
                        if mail:
                            newest_seq = max(seq for seq, _, _, _ in mail)
                            self.mail_cursor = max(self.mail_cursor, newest_seq)
                            if self.wake_key:
                                _advance_snapshot(self.home, self.wake_key,
                                                  tape_seq=newest_seq,
                                                  inbox_ns=_inbox_ns(self.home, self.role))
                with self.cond:
                    self.cond.wait(UPDATE_POLL_S)
        finally:
            self._finish_process()

    def finish(self) -> None:
        self.stop.set()
        with self.cond:
            self.cond.notify_all()
        self._controller.join(timeout=CLOSE_GRACE_S + 5.0)
        if self.proc.poll() is None:
            self._close_stdin()
        self._reader.join(timeout=5.0)


def run_session(command: list[str], *, prompt_file: Path, stream: Path,
                env: dict, cwd: Path, timeout: float, hard_timeout: float | None,
                on_start=None, first_event=None, first_output_s: float | None = None,
                on_first_output=None, home: Path | None = None, role: str = "",
                wake_key: str | None = None) -> int:
    """Run one omp RPC session tied to a wake; returns the engine exit code.

    Timeout cuts share ``engine_process.wait_bounded`` so the soft deadline,
    hard cap, idle/stall gap and first-output bound keep the wake contract.
    """
    prompt_file = Path(prompt_file)
    stream = Path(stream)
    err_path = stream.with_suffix(".err")
    prompt_text = prompt_file.read_text(encoding="utf-8")
    err_handle = err_path.open("w", encoding="utf-8", errors="replace")
    try:
        try:
            proc = subprocess.Popen(command, env=env, cwd=cwd, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=err_handle, text=True,
                                    bufsize=1, start_new_session=True)
        except OSError as exc:
            raise EngineNotStarted(f"{command[0]}: {exc}") from exc
    finally:
        err_handle.close()
    if on_start is not None:
        on_start(proc.pid)
    stream.write_text("", encoding="utf-8")
    session = _Session(proc, stream, err_path, home=home, role=role, wake_key=wake_key,
                       transcript_after=max(0.0, prompt_file.stat().st_mtime - 1.0),
                       prompt_text=prompt_text)
    session.start()
    try:
        code = engine_process.wait_bounded(
            proc, timeout=timeout, watched=stream, hard_timeout=hard_timeout,
            first_output_s=first_output_s, first_event=first_event,
            on_first_output=on_first_output)
        if session.prompt_error:
            raise EngineRejected(f"prompt rejected: {session.prompt_error}")
        return code
    except EngineTimeout:
        session.stop.set()
        raise
    finally:
        session.finish()
        try:
            if proc.stderr is not None:
                proc.stderr.close()
        except OSError:
            pass
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass

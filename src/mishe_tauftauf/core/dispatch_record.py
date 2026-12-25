"""The dispatch record's own text format.

This is the boundary for the one external format the core owns: the JSON
object a supervisor writes next to its state so a successor can read what the
previous process left behind.

Everything that reads that text lives here — the role-name grammar, the JSON
decode and the field validation.  A record that does not satisfy the grammar
is refused with a reason, never repaired and never read as an absent record:
treating unreadable state as "nothing happened" is how one effect becomes
two.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

#: A role name that can name a file without escaping the store directory.
ROLE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z")

#: The states a dispatch record may hold.
STATES = ("pending", "started", "completed", "failed", "skipped", "unknown", "reconciled")


class DispatchRecordError(ValueError):
    """The record's text is not a dispatch record."""


def valid_role(role: Any) -> bool:
    """Whether ``role`` may name a record file."""
    return isinstance(role, str) and bool(ROLE_NAME_RE.fullmatch(role))


def decode_record(raw: Any) -> dict:
    """Decode a record's text into plain values.

    The returned dictionary holds only the fields a dispatch record may
    carry, each of the right type.  Anything else is refused.
    """
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DispatchRecordError(f"dispatch record is not UTF-8: {exc}") from exc
    if not isinstance(raw, str):
        raise DispatchRecordError("dispatch record must be text")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise DispatchRecordError(f"dispatch record is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise DispatchRecordError("dispatch record must be a JSON object")
    role = data.get("role")
    key = data.get("key")
    state = data.get("state")
    detail = data.get("detail", "")
    pid = data.get("pid")
    attempt = data.get("attempt", 1)
    used = data.get("used_keys", [])
    if not valid_role(role):
        raise DispatchRecordError("dispatch record role is not a plain role name")
    if not isinstance(key, str) or not key:
        raise DispatchRecordError("dispatch record key must be a nonempty string")
    if state not in STATES:
        raise DispatchRecordError(f"dispatch record state {state!r} is not a known state")
    if not isinstance(detail, str):
        raise DispatchRecordError("dispatch record detail must be text")
    if pid is not None and (isinstance(pid, bool) or not isinstance(pid, int)):
        raise DispatchRecordError("dispatch record pid must be an integer or absent")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise DispatchRecordError("dispatch record attempt must be a positive integer")
    if not isinstance(used, list) or any(not isinstance(item, str) or not item for item in used):
        raise DispatchRecordError("dispatch record used_keys must be a list of nonempty strings")
    return {"role": role, "key": key, "state": state, "detail": detail,
            "pid": pid, "attempt": attempt, "used_keys": used}


def encode_record(record: dict) -> str:
    """Encode a record's fields as its canonical text."""
    return json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"


def read_record_fields(path) -> dict:
    """Read a record file's fields.

    The file is the store's own, so its text is decoded here rather than
    in the store.  A file that cannot be read or parsed is an error, not
    an absent record.
    """
    from pathlib import Path
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise DispatchRecordError(f"dispatch record unreadable: {exc}") from exc
    return decode_record(raw)


def write_record_fields(path, fields: dict) -> None:
    """Write a record file's fields atomically."""
    import os
    import tempfile
    from pathlib import Path
    target = Path(path)
    payload = encode_record(fields)
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         prefix=f".{target.name}.", delete=False)
    try:
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, target)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def entry_age_seconds(timestamp: Any, *, now: float | None = None) -> float | None:
    """How old a published entry is, in seconds.

    The plant's clock domain is UTC.  A timestamp that cannot be read is
    not evidence about now, so the answer is ``None`` rather than a guess.
    """
    from datetime import datetime, timezone
    if not isinstance(timestamp, str):
        return None
    try:
        stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    moment = now if now is not None else datetime.now(timezone.utc).timestamp()
    return moment - stamp.timestamp()


def snapshot_is_unhealthy(text: Any) -> bool:
    """Whether a sensor's own words report a problem.

    The plant's frames put their verdict in the body, not in the first line:
    the headline reads GREEN whenever the silence watcher is live, whatever
    the renderer below it says.  So every line is scanned, with the plant's
    own pattern.  A frame whose body says RED, UNKNOWN, FAIL or STALE is a
    problem, and an empty frame says nothing at all.  STALE PEND: GREEN is
    the one healthy stale label and is not treated as unknown.
    """
    if not isinstance(text, str) or not text.strip():
        return True
    for line in text.splitlines():
        if line.startswith("STALE PEND: GREEN"):
            continue
        if line.startswith("STALE") or re.match(r"^(?:UNKNOWN|FAIL)\b", line):
            return True
        if re.match(r"^(?:HEADLINE:|STATE:|CI:|SERVICE ).*\b(?:RED|UNKNOWN|FAIL|STALE)\b", line):
            return True
    return False


def decode_tick_receipt(receipt: Any, role: str) -> tuple[str, int | None]:
    """Decode the canonical tick's bounded control receipts, failing closed."""
    if not isinstance(receipt, str):
        return "unknown", None
    match = re.fullmatch(r"wake seed ([a-zA-Z0-9_-]+) ([1-9][0-9]*)", receipt)
    if match and match.group(1) == role:
        return "wake", int(match.group(2))
    if (receipt == f"waiting seed {role} wall stable"
            or receipt == "wake window paused; sensor panes remain live; no new model delivery"
            or receipt == "wake window ended; no new wakes; in-flight work and sensors preserved"
            or receipt == f"UNKNOWN seed {role} live sensor reports a problem; no wake created"
            or receipt == f"held seed {role} mind busy"
            or receipt == f"held seed {role} mind busy; addressed message preserved while the window is ended"):
        return "skipped", None
    return "unknown", None


#: A wake key carries its creation time in nanoseconds: ``wake-<role>-<ns>``.
WAKE_KEY_RE = re.compile(r"wake-[a-z0-9-]+-([0-9]{10,})\Z")


def wake_key_opened_at(key: Any) -> float | None:
    """When a wake key was minted, in epoch seconds, or ``None`` if it carries no time.

    The key is durable: reconciliation rewrites a record's mtime and detail,
    never its key, so the key dates an open dispatch's *episode* (the first
    wake that went unreconciled) where the file mtime only dates the last
    rewrite. Legacy keys (``legacy-wake-...``) and other key shapes do not
    match, and the caller falls back to the mtime.
    """
    match = WAKE_KEY_RE.fullmatch(key) if isinstance(key, str) else None
    if not match:
        return None
    return int(match.group(1)) / 1e9


def build_parser(description: str, cmd_status, cmd_dispatch, cmd_reconcile,
                 cmd_supervise=None):
    """The core's own argument grammar.

    The core's command line is a small dialect of its own, so it is decoded
    here rather than in the caller.  The plant's CLI keeps its own grammar.
    """
    import argparse

    root = argparse.ArgumentParser(prog="mishe-core", description=description)
    root.add_argument("--home", type=Path, required=True,
                      help="the site home this supervisor acts for")
    root.add_argument("--state", default=None,
                      help="the dispatch record directory (default: HOME/core-dispatch)")
    root.add_argument("--session", default="mishe-self-development-current",
                      help="the tmux session the role's pane lives in")
    root.add_argument("--role", default="genome", help="the role to act for")
    sub = root.add_subparsers(dest="core_command", required=True)

    status = sub.add_parser("status", help="what the durable record says")
    status.set_defaults(func=cmd_status)

    dispatch = sub.add_parser("dispatch", help="run one turn for the role")
    dispatch.add_argument("--key", required=True,
                          help="the durable identity of this work")
    dispatch.add_argument("--timeout", type=float, default=900.0)
    dispatch.add_argument("--self-pick-seconds", type=float, default=0)
    dispatch.set_defaults(func=cmd_dispatch)

    reconcile = sub.add_parser("reconcile", help="close an open dispatch")
    reconcile.add_argument("--detail", required=True,
                            help="what was checked, in prose")
    reconcile.add_argument("--key", default=None,
                            help="the dispatch this reconciliation names")
    reconcile.set_defaults(func=cmd_reconcile)

    if cmd_supervise is not None:
        supervise = sub.add_parser("supervise",
                                    help="run the supervisor as a resident")
        supervise.add_argument("--key-prefix", default="core-",
                               help="the prefix of each turn's durable key")
        supervise.add_argument("--interval", type=float, default=15.0)
        supervise.add_argument("--timeout", type=float, default=900.0)
        supervise.add_argument("--self-pick-seconds", type=float, default=0)
        supervise.set_defaults(func=cmd_supervise)
    return root


def decode_arguments(parser, argv):
    """Decode the core's own arguments."""
    return parser.parse_args(argv)


def process_state(pid: Any) -> str | None:
    """The kernel's state letter for a pid (``R``, ``S``, ``Z``, ...), or None.

    None means the pid cannot be read at all: gone, unreadable, or not a pid.
    A caller must not read None as a state, and a zombie (``Z``) is a state,
    not a live process.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
    except (OSError, UnicodeError, IndexError):
        return None
    return fields[0] if fields else None


def process_alive(pid: Any) -> bool:
    """Whether a process is still running.

    A zombie is not running work, so it does not count.  A pid that cannot
    be read at all is not evidence that the process is alive, so the answer
    is ``False`` rather than a guess.
    """
    state = process_state(pid)
    return state is not None and state != "Z"


def wake_process_role(pid: Any) -> str | None:
    """The role a live wake engine names in its own environment, or None.

    The engine child carries ``MISHE_ROLE=<role>`` and a non-empty
    ``MISHE_WAKE_KEY`` (``wake.py`` builds its environment). A pid whose /proc
    environment cannot be read (gone, zombie, another user's process, or a
    reused pid of a non-engine process) is None, never a guess.
    """
    if not process_alive(pid):
        return None
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    role = None
    has_key = False
    for field in raw.split(b"\0"):
        if field.startswith(b"MISHE_ROLE="):
            role = field[len(b"MISHE_ROLE="):].decode("utf-8", "replace") or None
        elif field.startswith(b"MISHE_WAKE_KEY=") and len(field) > len(b"MISHE_WAKE_KEY="):
            has_key = True
    return role if has_key else None


def process_is_role_wake(pid: Any, role: str) -> bool:
    """Whether ``pid`` is a live wake engine for ``role`` (see ``wake_process_role``)."""
    return wake_process_role(pid) == role


def process_group_members(pgid: int) -> list[int]:
    """The live pids in one process group.

    The kernel's own procfs table is the only authority on which processes
    are still running: the group leader may have exited and its pid may be
    gone, while its children are still alive.  A zombie is not running
    work, so it is not a member.
    """
    import os
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    members = []
    for name in entries:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8") as handle:
                fields = handle.read().rsplit(")", 1)[1].split()
        except (OSError, UnicodeError):
            continue
        # After the comm field: state, ppid, pgrp, ...
        if len(fields) < 3:
            continue
        if fields[2] != str(pgid):
            continue
        if fields[0] == "Z":
            continue
        members.append(int(name))
    return members

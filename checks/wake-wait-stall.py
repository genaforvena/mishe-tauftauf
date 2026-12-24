#!/usr/bin/env python3
"""Detector for hard-cap wakes cut during a wait with a running job.

``wake-waste`` reports lost wakes. This check reads the routing ledger for hard-cap outcomes in
the last two hours and looks at the bounded tail of each wake's retained stream. It flags the
case where the last ``wait`` still showed a running job, and the case where a foreground
``bash sleep`` was still pending at the cap (the 2026-11-30 field-review wake polled a delivery
fence this way). It reports the job kind, identity and observed runtime so the resolver can tell
a shell command from a subagent task.

The tail bound (4 MB) is deliberate: the Senses 2026-11-19 wake held the relevant wait updates in
its last 2 MB, and a producer must not have to page in a 44 MB stream to answer.  This detector only
observes; it does not change any engine timeout or wait cap.

Exit: 0 GREEN, 2 RED (a hard-cap wake in the window was cut during a wait with a running job or
a foreground sleep), 3 UNKNOWN (the routing ledger or a required wake stream cannot be read).
"""
import argparse
import calendar
import json
import re
import sys
import time
from pathlib import Path

WINDOW_S = 2 * 3600
TAIL_BYTES = 4_000_000
JOB_KINDS = {"bash": "bash command", "task": "subagent task"}
SLEEP_RE = re.compile(r"^\s*sleep\s+\d+(?:\.\d+)?\s*$")
YIELD_RE = re.compile(r"\bmishe\s+yield\b")


def decode_event(ev):
    try:
        at = calendar.timegm(time.strptime(ev["at"], "%Y-%m-%dT%H:%M:%SZ"))
        if ev.get("event") != "outcome" or "hard cap" not in str(ev.get("reason", "")):
            return None
        return {"event": "outcome", "reason": str(ev["reason"]), "role": ev.get("role", "?"),
                "wake": ev.get("wake", ""), "at": at}
    except (ValueError, KeyError, TypeError):
        return None


def decode(line):
    try:
        ev = json.loads(line)
        at = calendar.timegm(time.strptime(ev["at"], "%Y-%m-%dT%H:%M:%SZ"))
        if ev.get("event") != "outcome" or "hard cap" not in str(ev.get("reason", "")):
            return None
        return {"event": "outcome", "reason": str(ev["reason"]), "role": ev.get("role", "?"),
                "wake": ev.get("wake", ""), "at": at}
    except (ValueError, KeyError, TypeError):
        return None


def _tail_bytes(path):
    """The last TAIL_BYTES of a stream, without reading the whole file."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > TAIL_BYTES:
            fh.seek(size - TAIL_BYTES)
            raw = fh.read(TAIL_BYTES)
            first_newline = raw.find(b"\n")
            return raw[first_newline + 1:] if first_newline >= 0 else b""
        return fh.read(TAIL_BYTES)


def last_wait_job(path):
    """The running job in the last wait, or None after reading a usable tail.

    A wait that ended normally resolved its jobs; only an aborted wait or one with no end event
    can be the thing the hard cap cut. A foreground ``bash sleep`` is the same wait without a job
    list; its command is the job identity. Concurrent waits are disambiguated by tool call id and
    the call with the most recent event wins, so a completed earlier wait cannot mask the last one.
    """
    calls = {}
    seq = 0
    has_event = False
    for line in _tail_bytes(path).decode("utf-8", "replace").splitlines():
        try:
            ev = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(ev, dict) or not isinstance(ev.get("type"), str):
            continue
        has_event = True
        if ev["type"] not in ("tool_execution_start", "tool_execution_update", "tool_execution_end"):
            continue
        tool = ev.get("toolName")
        call_id = str(ev.get("toolCallId", ""))
        args = ev.get("args") if isinstance(ev.get("args"), dict) else {}
        command = args.get("command")
        sleep = tool == "bash" and isinstance(command, str) and SLEEP_RE.match(command)
        # Engine end events omit `args`; the call id carries the sleep classification forward.
        if tool != "wait" and not sleep and call_id not in calls:
            continue
        call = calls.setdefault(call_id, {"jobs": [], "end": None, "seq": 0})
        seq += 1
        call["seq"] = seq
        if sleep:
            call["jobs"] = [{"id": command, "label": str(ev.get("intent") or command),
                             "type": "bash", "status": "running"}]
        if ev["type"] == "tool_execution_update":
            details = (ev.get("partialResult") or {}).get("details") or {}
            jobs = details.get("jobs")
            if isinstance(jobs, list):
                call["jobs"] = jobs
        elif ev["type"] == "tool_execution_end":
            content = (ev.get("result") or {}).get("content") or []
            text = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
            call["end"] = (bool(ev.get("isError")), text.lower())
    if not has_event:
        raise ValueError("wake stream tail has no readable events")
    if not calls:
        return None
    call = max(calls.values(), key=lambda c: c["seq"])
    if call["end"] and not call["end"][0] and "abort" not in call["end"][1]:
        return None
    for job in call["jobs"]:
        if isinstance(job, dict) and job.get("status") == "running":
            return {"id": str(job.get("id", "?")),
                    "label": str(job.get("label") or job.get("id", "?")),
                    "type": str(job.get("type", "?")),
                    "model": str(job.get("resolvedModel") or "?"),
                    "duration_ms": job.get("durationMs")}
    return None


def evaluate(events, home, now):
    """Return (exit_code, message).  events are decoded hard-cap ledger events."""
    hits = []
    unavailable = []
    for ev in events:
        if not ev or not ev["wake"] or not 0 <= now - ev["at"] <= WINDOW_S:
            continue
        path = Path(home) / "wakes" / f"{ev['wake']}.prompt.out.jsonl"
        try:
            job = last_wait_job(path)
        except OSError as exc:
            unavailable.append(f"{ev['role']} {ev['wake']}: wake stream unreadable ({exc.strerror})")
            continue
        except ValueError as exc:
            unavailable.append(f"{ev['role']} {ev['wake']}: {exc}")
            continue
        if job:
            hits.append((ev, job))
    missing_detail = "; unclassified hard-cap wakes: " + "; ".join(unavailable) if unavailable else ""
    if not hits:
        if unavailable:
            return 3, "wake-wait-stall: UNKNOWN" + missing_detail
        return 0, "wake-wait-stall: GREEN no hard-cap wake in the last 2 h was cut during a wait with a running job"
    parts = []
    for ev, job in hits:
        duration = f"{job['duration_ms'] / 1000:.0f}s" if isinstance(job["duration_ms"], (int, float)) else "?"
        kind = JOB_KINDS.get(job["type"], f"{job['type']} job")
        model = f" ({job['model']})" if job["model"] != "?" else ""
        label = f". Job label: {job['label']}" if job["label"] != job["id"] else ""
        hazard = (". The wake backgrounded its own `mishe yield`; run it in the foreground as the last action"
                  if YIELD_RE.search(f"{job['id']} {job['label']}") else "")
        parts.append(f"{ev['role']} {ev['wake']}: {kind} {job['id']}{model} was still running after "
                     f"{duration} when `{ev['reason']}`{label}{hazard}")
    return 2, (f"wake-wait-stall: {len(hits)} hard-cap wake(s) cut during a wait with a running job -> "
               + "; ".join(parts) + missing_detail)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", type=Path, required=True)
    a = ap.parse_args(argv)
    ledger = a.home / "engine" / "routing-ledger.jsonl"
    if not ledger.is_file():
        print("wake-wait-stall: no routing ledger; cannot tell", file=sys.stderr)
        return 3
    try:
        if str(Path(__file__).resolve().parents[1] / "src") not in sys.path:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from mishe_tauftauf.router_text import ledger_tail_events
        rows = ledger_tail_events(ledger, 4000)
    except OSError as exc:
        print(f"wake-wait-stall: ledger unreadable: {exc}", file=sys.stderr)
        return 3
    events = [event for ev in rows if (event := decode_event(ev)) is not None]
    code, message = evaluate(events, a.home, time.time())
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())

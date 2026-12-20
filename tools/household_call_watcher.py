#!/usr/bin/env python3
"""Household call watcher: when the room calls Mishe, send the streamed talk to the speaker mind.

The room transcript is the text-around-us stream (`private/text-around-us/YYYY-MM-DD.jsonl`,
written by the audio listener for every transcribed segment). Each pass reads the rows since
its cursor. When a row names Mishe:

  1. `household_responder.ack()` plays the pre-recorded "Yes" clip (quiet flags, the speaking
     lock and the speaker-to-Note3 fallback still gate it);
  2. the text-around-us stream around the call is sent to the `speaker` role as a DM on the
     plant's chat tape (`mishe append --source household-talk`), which also touches its inbox
     and wakes it like any other role. The wake works with its normal tools and answers the
     room with `household_responder.py speak`.

Nothing here interprets or answers the request. There is no intent matching, no reply
template, and no separate one-turn model unit: the speaker mind is an ordinary role.

Quiet: while `quiet.flag` or `speech-quiet.json` exists a call is neither acknowledged nor
sent (it is consumed). Stop phrases are handled at capture (`text_around_us.accept` suspends
the microphone), and the listener stops recording while a spoken line holds `speaking.lock`.

State: `spatial/work/household/speaker-calls.json` holds the last streamed row seen (epoch),
so a call reaches the speaker once. Every decision is printed as one JSON line on stdout.

Subcommands:
  once [--site SITE] [--dry-run]      one pass over the transcript stream
  loop [--site SITE] [--interval 5]   repeat `once` (for a user service)
"""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if "household_responder" in sys.modules:  # already loaded (tests, or a host that imported it)
    hr = sys.modules["household_responder"]
else:
    _spec = importlib.util.spec_from_file_location("household_responder", _HERE / "household_responder.py")
    hr = importlib.util.module_from_spec(_spec)
    sys.modules["household_responder"] = hr
    _spec.loader.exec_module(hr)
ht = hr.ht
sys.path.insert(0, str(_HERE.parent / "src"))
from mishe_tauftauf import text_around_us as tau  # noqa: E402

WORK = hr.WORK
STATE = "speaker-calls.json"
LOCK = "call-watcher.lock"
PROXY_STATUS = "speaker-proxy.status.json"
PROXY_INBOX = "speaker-proxy-inbox.jsonl"
#: How fresh the proxy heartbeat must be before calls are handed to it instead of a wake.
PROXY_FRESH_S = 15.0
#: How far back a pass looks for unseen transcript rows; one hour covers a stopped loop.
STREAM_LOOKBACK_S = 3600.0
#: How much of the text-around-us stream travels with a call in the DM to the speaker mind.
STREAM_CONTEXT_S = 180.0
MAX_MESSAGE_ROWS = 80


def proxy_alive(site: Path, now: float | None = None) -> bool:
    """Whether the persistent speaker proxy has a fresh heartbeat."""
    now = time.time() if now is None else now
    try:
        doc = ht.parse_json((site / WORK / PROXY_STATUS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict):
        return False
    updated = doc.get("updated")
    if not isinstance(updated, (int, float)) or isinstance(updated, bool):
        return False
    age = now - float(updated)
    return -60.0 <= age <= PROXY_FRESH_S


def enqueue_proxy_call(site: Path, call_t: float, context: list[dict], now: float | None = None) -> tuple[bool, str]:
    """Append one call event to the proxy inbox; returns (ok, event id or error)."""
    now = time.time() if now is None else now
    rows = []
    for row in context[-MAX_MESSAGE_ROWS:]:
        if not isinstance(row, dict):
            continue
        epoch = row.get("epoch")
        if not isinstance(epoch, (int, float)) or isinstance(epoch, bool):
            continue
        rows.append({"t": float(epoch), "text": str(row.get("text") or "")})
    event_id = f"call-{int(call_t * 1000)}-{int(now * 1000)}"
    event = {"v": 1, "id": event_id, "t": call_t, "rows": rows}
    try:
        path = site / WORK / PROXY_INBOX
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    return True, event_id


def load_cursor(site: Path) -> float | None:
    """The epoch of the last transcript row already seen, or None before the first pass."""
    p = site / WORK / STATE
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        return float(doc["last"]) if isinstance(doc, dict) and "last" in doc else None
    except (OSError, ValueError, TypeError):
        return None


def save_cursor(site: Path, last: float) -> None:
    p = site / WORK / STATE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last": last}) + "\n", encoding="utf-8")
    tmp.replace(p)


def _own_spans(site: Path) -> list[tuple[float, float]]:
    """Intervals when Mishe's own voice played, from the responder log.

    The listener stops recording while `speaking.lock` holds, but an older release or a
    segment cut across the start can still carry Mishe's voice into the transcript; the
    watcher must not wake the mind from Mishe's own words.
    """
    spans = []
    for row in hr._exchanges(site):
        if row.get("kind") != "spoken":  # an ack starts after the call row and must not mask it
            continue
        t = row.get("t")
        if not isinstance(t, (int, float)):
            continue
        end = row.get("end")
        tail = float(end) if isinstance(end, (int, float)) and float(t) <= float(end) <= float(t) + 600 else float(t)
        spans.append((float(t), tail + 1.0))
    return spans


def compose_message(site: Path, call_t: float, context: list[dict]) -> str:
    """The DM sent to the speaker: the call time and the streamed text around it."""
    lines = [
        "[dm] to=speaker",
        f"Mishe was called in the room at {ht.stamp_utc(call_t)}Z. "
        f"Text around us stream (last {int(STREAM_CONTEXT_S // 60)} min):",
    ]
    for row in context[-MAX_MESSAGE_ROWS:]:
        text = str(row.get("text") or "").strip()
        if text:
            lines.append(f"{ht.stamp_utc(float(row['epoch']))} {text}")
    day = tau.day_of(call_t)
    lines.append(f"Transcript: {tau.private_dir(site)}/{day}.jsonl")
    return "\n".join(lines) + "\n"


def send_to_speaker(site: Path, message: str) -> tuple[bool, str]:
    """Append the DM and wake the speaker role through the plant CLI (also touches its inbox)."""
    mishe = site / "bin" / "mishe"
    if not mishe.exists():
        return False, f"{mishe} missing"
    try:
        done = subprocess.run([str(mishe), "append", "--source", "household-talk"],
                              input=message, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if done.returncode != 0:
        return False, f"rc={done.returncode}: {ht.tidy(done.stderr)[:200]}"
    return True, ht.tidy(done.stdout)


def once(site: Path, dry_run: bool = False, now: float | None = None) -> list[dict]:
    """One pass, serialized with any other watcher (old release or loop service) on this site."""
    lock_fh = (site / WORK / LOCK).open("a")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        return []
    try:
        return _once(site, dry_run, now)
    finally:
        fcntl.flock(lock_fh, fcntl.LOCK_UN)
        lock_fh.close()


def _once(site: Path, dry_run: bool, now: float | None) -> list[dict]:
    now = time.time() if now is None else now
    decisions: list[dict] = []
    rows = tau.recent(site, now, STREAM_LOOKBACK_S)
    last = load_cursor(site)
    if last is None:
        # First pass ever: start from the newest row on disk and never replay old talk.
        newest = max((float(r["epoch"]) for r in rows), default=now)
        if not dry_run:
            save_cursor(site, newest)
        decisions.append({"action": "start", "cursor": newest})
        return _print(decisions)
    fresh = [r for r in rows if float(r["epoch"]) > last]
    if not fresh:
        return decisions
    newest = max(float(r["epoch"]) for r in fresh)
    spans = _own_spans(site)
    calls = [r for r in fresh if not any(a <= float(r["epoch"]) <= b for a, b in spans)
             and ht.names_mishe(str(r.get("text") or ""))]
    if not calls:
        if not dry_run:
            save_cursor(site, newest)
        return decisions
    call = calls[0]
    call_t = float(call["epoch"])
    if hr.quiet(site):
        if not dry_run:
            save_cursor(site, newest)
        decisions.append({"t": call_t, "action": "skip", "reason": "quiet"})
        return _print(decisions)
    context = tau.recent(site, now, STREAM_CONTEXT_S)
    message = compose_message(site, call_t, context)
    ack = hr.ack(site, call_t, now, dry_run=dry_run)
    use_proxy = proxy_alive(site, now)
    if dry_run:
        decisions.append({"t": call_t, "action": "dry-run",
                          "intent": "proxy-call" if use_proxy else "wake-speaker",
                          "ack": bool(ack), "message": message})
        return _print(decisions)
    if use_proxy:
        sent, detail = enqueue_proxy_call(site, call_t, context, now)
        if not sent:
            print(f"speaker proxy handoff failed: {detail}", file=sys.stderr)
            decisions.append({"t": call_t, "action": "failed", "reason": detail})
            return _print(decisions)
        save_cursor(site, newest)
        decisions.append({"t": call_t, "action": "proxy-call", "ack": bool(ack),
                          "event": detail, "rows": len(context)})
        return _print(decisions)
    sent, detail = send_to_speaker(site, message)
    if not sent:
        # leave the cursor where it was so the next pass retries the same call
        print(f"speaker not woken: {detail}", file=sys.stderr)
        decisions.append({"t": call_t, "action": "failed", "reason": detail})
        return _print(decisions)
    save_cursor(site, newest)
    decisions.append({"t": call_t, "action": "wake-speaker", "ack": bool(ack),
                      "entry": detail, "rows": len(context)})
    return _print(decisions)


def _print(decisions: list[dict]) -> list[dict]:
    for d in decisions:
        print(json.dumps(d, ensure_ascii=False))
    return decisions


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("once", "loop"):
        sp = sub.add_parser(name)
        sp.add_argument("--site")
        sp.add_argument("--dry-run", action="store_true")
        sp.add_argument("--interval", type=float, default=5.0)
    a = ht.parse_argv(p, argv)
    site = hr.site_root(a.site)
    if a.cmd == "once":
        once(site, dry_run=a.dry_run)
        return 0
    # The resident loop owns the call-watcher lock for its whole lifetime: older one-shot
    # passes chained by a resident listener (pinned release) skip instead of warning the
    # retired speaker wake path while this service is the live proxy handoff.
    lock_fh = (site / WORK / LOCK).open("a")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        while True:
            _once(site, a.dry_run, None)
            time.sleep(a.interval)
    finally:
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
        finally:
            lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())

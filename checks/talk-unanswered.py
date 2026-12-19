#!/usr/bin/env python3
"""Detector: did a call that got "Yes" then get an answer or a recorded decision?

Why this exists (Ilya, 2026-12-19): a spoken call to Mishe's name gets the pre-recorded "Yes"
clip, and then sometimes nothing follows: a bare name with no follow-up used to end there, and
a voice answer that could not start (busy, capped) left only the "Yes". The watcher and the
voice unit already leave their decisions in files; this check reads them together so an
acknowledged call with neither a spoken line nor a recorded decision is visible as RED and
wakes the speaker mind.

Readings:
  * ``spatial/work/household/responder.jsonl`` — acks, spoken lines, and name-only closures
    (a caller who said only the name, written by the call watcher when its follow-up window closed).
  * ``private/talk/exchanges.jsonl`` — the voice unit's per-call decisions
    (answered, silent, quiet, unspoken, failed).
  * ``private/talk/pending-<t>.json`` — a call still with the voice unit; a pending file older
    than 7 minutes means that unit died without reporting.

Verdicts:
  GREEN    every acknowledged call in the window older than the answer grace got a spoken line
           or a recorded decision (exchange row, name-only closure, or a young pending answer).
  RED      an acknowledged call older than the grace got none of those; a stale pending answer
           (older than 7 min) is also RED.
  UNKNOWN  no acknowledged call older than the grace in the window (a quiet room is not a fault),
           or the logs cannot be read at all.

Exit codes (duty runner): 0 GREEN, 2 RED, 3 UNKNOWN. One line on stdout becomes the duty detail.
Usage: talk-unanswered.py [--home SITE_HOME] [--window-min 15]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SIGNAL = "talk-unanswered"
RESPONDER = Path("spatial/work/household") / "responder.jsonl"
TALK = Path("private") / "talk"
EXCHANGES = TALK / "exchanges.jsonl"
WINDOW_S = 900.0
#: Longer than the voice unit's own answer limit (60 s) plus waiting out a line in flight.
GRACE_S = 150.0
#: Matches household_voice_mind.STALE_S: a pending answer older than this died without reporting.
PENDING_STALE_S = 420.0


def _rows(path: Path) -> list[dict] | None:
    """Parsed JSON object rows; None only when the file cannot be read at all."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _num(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _pending(home: Path, now: float) -> list[tuple[float, float]] | None:
    """(call time, file age) for every pending voice answer; None when the directory is unreadable."""
    path = home / TALK
    if not path.exists():
        return []
    try:
        files = list(path.glob("pending-*.json"))
    except OSError:
        return None
    out = []
    for file in files:
        try:
            t = float(file.name[len("pending-"):-len(".json")])
            age = now - file.stat().st_mtime
        except (ValueError, OSError):
            continue
        out.append((t, age))
    return out


def _clock(t: float) -> str:
    return time.strftime("%H:%M:%SZ", time.gmtime(t))


def measure(home: Path, now: float | None = None, window_s: float = WINDOW_S) -> dict:
    """One reading: every old ack in the window against its spoken line or recorded decision."""
    now = time.time() if now is None else now
    since = now - window_s
    rows = _rows(home / RESPONDER)
    if rows is None:
        return {"verdict": UNKNOWN, "why": "the responder log cannot be read"}
    if (home / EXCHANGES).exists():
        exchanges = _rows(home / EXCHANGES)
        if exchanges is None:
            return {"verdict": UNKNOWN, "why": "the voice exchange log cannot be read"}
    else:
        exchanges = []
    pending = _pending(home, now)
    if pending is None:
        return {"verdict": UNKNOWN, "why": "the pending answer directory cannot be read"}
    acks = sorted({round(h, 1) for row in rows if row.get("kind") == "ack"
                   for h in [_num(row.get("heard", row.get("t")))]
                   if h is not None and since <= h <= now - GRACE_S})
    if not acks:
        return {"verdict": UNKNOWN,
                "why": f"no acknowledged call older than {int(GRACE_S)} s in the last {round(window_s / 60)} min"}
    spoken = [s for row in rows if row.get("kind") == "spoken"
              for s in [_num(row.get("t"))] if s is not None]
    closed = [c for row in rows if row.get("kind") == "name-only"
              for c in [_num(row.get("heard", row.get("t")))] if c is not None]
    decided = [x for row in exchanges for x in [_num(row.get("t"))] if x is not None]
    unanswered, stale = [], []
    for h in acks:
        if any(h - 2.0 <= s <= h + GRACE_S for s in spoken):
            continue
        if any(abs(c - h) <= 1.5 for c in closed):
            continue
        if any(abs(x - h) <= 1.5 for x in decided):
            continue
        near = [age for t, age in pending if abs(t - h) <= 1.5]
        if near and min(near) <= PENDING_STALE_S:
            continue
        if near:
            stale.append(h)
            continue
        unanswered.append(h)
    if unanswered or stale:
        oldest = min(unanswered + stale)
        if unanswered:
            why = (f"{len(unanswered)} acknowledged call(s) got no spoken line or recorded decision "
                   f"within {int(GRACE_S)} s; oldest {_clock(oldest)}")
        else:
            why = (f"a voice answer for the call at {_clock(oldest)} is still pending after "
                   f"{int(PENDING_STALE_S)} s")
        return {"verdict": RED, "why": why, "unanswered": unanswered + stale}
    return {"verdict": GREEN, "acked": len(acks),
            "why": f"{len(acks)} acknowledged call(s) followed by a spoken line or a recorded decision"}


def publish(home: Path, reading: dict, detail: str, now: float) -> None:
    """Record the reading as the ``talk-unanswered`` signal; an UNKNOWN keeps the stamp fresh."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf import signal_store

    signal_store.register(home, SIGNAL, max_age=1200.0, subscribers=("speaker",), wake_on="state", now=now)
    if reading["verdict"] == UNKNOWN:
        signal_store.observe_unknown(home, SIGNAL, now=now, source="checks/talk-unanswered.py",
                                     reason=detail)
        signal_store.refresh(home, SIGNAL, now=now)
    else:
        value = "GREEN" if reading["verdict"] == GREEN else "RED"
        signal_store.observe(home, SIGNAL, value, now=now, source="checks/talk-unanswered.py",
                             reason="" if value == "GREEN" else detail)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, default=None, help="site home; defaults to MISHE_SEED_HOME")
    p.add_argument("--window-min", type=float, default=WINDOW_S / 60)
    args = p.parse_args(argv)

    raw = args.home or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFAUF_HOME")
    if not raw:
        print("UNKNOWN talk-unanswered: no site home", file=sys.stderr)
        return UNKNOWN
    home = Path(raw)
    now = time.time()
    reading = measure(home, now=now, window_s=args.window_min * 60)
    word = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[reading["verdict"]]
    detail = reading.get("why") or ""
    print(f"{word} {SIGNAL}: {detail}")
    publish(home, reading, detail, now)
    return reading["verdict"]


if __name__ == "__main__":
    sys.exit(main())

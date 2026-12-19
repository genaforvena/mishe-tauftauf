#!/usr/bin/env python3
"""Detector: did a spoken conversation that ended reach the speaker mind for review?

Why: the owner asked (Ilya, 2026-12-19) that the speaker mind get a signal once a
conversation is over, so it analyzes the talk and improves. The call watcher records
``talk-conversation`` when an exchange closes -- a stop word, the quiet flag, or a window
with no new sentence -- with the exchange's start, end, minutes and answered sentences.
The full talk stays in the site home (private/text-around-us, private/talk/exchanges.jsonl,
spatial/work/household/responder.jsonl), which the speaker charter points the mind to.

This check only keeps that record fresh: it re-reads the newest reading and re-publishes
it, so an expired record reads UNKNOWN (a stale end is not a reviewed one) and a missing
one is named. What is judged here is that the record exists and is readable, never the
quality of the conversation, which is the mind's review.

GREEN   a talk-conversation record younger than max_age is readable
RED     the record is unreadable or its value malformed
UNKNOWN no record yet, or none in the last 30 min (the signal's max_age)

Usage: talk-conversation.py [--home SITE_HOME]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SIGNAL = "talk-conversation"
MAX_AGE_S = 1800.0  # the talk-conversation duty's max_age in duties.json


def _reading(home: Path) -> dict | None:
    """The stored talk-conversation reading, or None when there is none."""
    path = home / "signals" / f"{SIGNAL}.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def measure(home: Path, now: float | None = None, max_age_s: float = MAX_AGE_S) -> dict:
    """One reading: is the newest conversation-ended record fresh and well formed?"""
    now = time.time() if now is None else now
    doc = _reading(home)
    if doc is None:
        return {"verdict": UNKNOWN, "why": "no conversation-ended record yet"}
    value = doc.get("value")
    # the signal store writes the edge time as ``observed_at``; ``at`` is accepted for older records
    at = doc.get("observed_at", doc.get("at"))
    if value in ("RED", "UNKNOWN", None) or doc.get("state") == "UNKNOWN":
        # this check's own verdicts, republished over the record: an UNKNOWN is stored as a null
        # value and a RED as its word. Neither is a conversation record, and a null read as
        # "malformed" flipped UNKNOWN <-> RED on every pass (2026-12-19 21:29Z).
        return {"verdict": UNKNOWN, "why": "no conversation-ended record yet"}
    if not isinstance(value, str) or not value.startswith("ended ") or not isinstance(at, (int, float)):
        return {"verdict": RED, "why": "the conversation-ended record is malformed"}
    age = now - float(at)
    if age > max_age_s:
        return {"verdict": UNKNOWN,
                "why": f"newest record {int(age / 60)} min old: no conversation ended in the last {int(max_age_s / 60)} min"}
    return {"verdict": GREEN, "value": value, "why": value}


def publish(home: Path, reading: dict, detail: str, now: float) -> None:
    """Record the reading as the ``talk-conversation`` signal; an UNKNOWN keeps the stamp fresh."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf import signal_store

    signal_store.register(home, SIGNAL, max_age=MAX_AGE_S, subscribers=("speaker",), now=now)
    if reading["verdict"] == UNKNOWN:
        signal_store.observe_unknown(home, SIGNAL, now=now, source="checks/talk-conversation.py",
                                     reason=detail)
    elif reading["verdict"] == GREEN:
        # re-observe the same value under a fresh event so the record stays fresh without a
        # new edge: the subscriber already has this conversation in its history
        signal_store.observe(home, SIGNAL, reading["value"], now=now, event=reading["value"],
                             source="checks/talk-conversation.py")
    else:
        signal_store.observe(home, SIGNAL, "RED", now=now, source="checks/talk-conversation.py",
                             reason=detail)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, default=None, help="site home; defaults to MISHE_SEED_HOME")
    args = p.parse_args(argv)
    raw = args.home or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not raw:
        print("UNKNOWN talk-conversation: no site home", file=sys.stderr)
        return UNKNOWN
    home = Path(raw)
    now = time.time()
    reading = measure(home, now=now)
    word = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[reading["verdict"]]
    detail = reading.get("why") or ""
    print(f"{word} {SIGNAL}: {detail}")
    publish(home, reading, detail, now)
    return reading["verdict"]


if __name__ == "__main__":
    sys.exit(main())

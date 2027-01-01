#!/usr/bin/env python3
"""How each model answered the household: `speaker_models.py [--days N] [--site SITE]`.

Reads logs that already exist (speaker wake streams, responder.jsonl, call-watcher.log,
intent.jsonl) and counts; it judges nothing. "called again" counts spoken lines followed by
another call within 90 s. That is a proxy for a reply that did not land, not a verdict: a
lively talk also calls again. Answer quality needs a person or a reading of the wake.
"""
from __future__ import annotations

import argparse
import importlib.util
import statistics
import sys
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
AGAIN_S = 90.0


def _rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    found = []
    for line in ht.nonblank_lines(path.read_text(encoding="utf-8", errors="replace")):
        try:
            row = ht.parse_json(line)
        except ValueError:
            continue  # the call watcher's log also carries stderr prose
        if isinstance(row, dict) and isinstance(row.get("t"), (int, float)):
            found.append(row)
    return found


def _wake_model(path: Path) -> str:
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                message = ht.parse_json(line).get("message")
            except (ValueError, AttributeError):
                continue
            if isinstance(message, dict) and message.get("model"):
                return str(message["model"])
    return "UNKNOWN"


def table(site: Path, since: float) -> tuple[dict, dict]:
    work = site / hr.WORK
    spoken = [r for r in _rows(work / "responder.jsonl") if r.get("kind") == "spoken"]
    calls = [r["t"] for r in _rows(work / "call-watcher.log") if r.get("action") == "wake-speaker"]
    wakes: dict = {}
    for path in sorted((site / "wakes").glob("wake-speaker-*.prompt.out.jsonl")):
        start, end = ht.wake_epoch(path.name), path.stat().st_mtime
        if start is None or start < since:
            continue
        said = [r["t"] for r in spoken if start <= r["t"] <= end]
        entry = wakes.setdefault(_wake_model(path), {"wakes": 0, "spoke": 0, "lines": 0,
                                                     "first_line_s": [], "called_again": 0})
        entry["wakes"] += 1
        entry["lines"] += len(said)
        if said:
            entry["spoke"] += 1
            # the delay the room felt: from the last call before the wake's first line
            heard = [c for c in calls if start - 600 <= c <= said[0]]
            entry["first_line_s"].append(round(said[0] - (min(heard, key=lambda c: abs(c - start)) if heard else start)))
        entry["called_again"] += sum(1 for t in said if any(t < c <= t + AGAIN_S for c in calls))
    front: dict = {}
    for row in _rows(work / "intent.jsonl"):
        if row["t"] < since or not row.get("model"):
            continue
        entry = front.setdefault(str(row["model"]), {"verdicts": {}, "latency_s": []})
        right = row.get("right")
        kind = "right" if right is True else "wrong" if right is False else "unjudged"
        entry["verdicts"][kind] = entry["verdicts"].get(kind, 0) + 1
        if isinstance(row.get("latency_s"), (int, float)):
            entry["latency_s"].append(row["latency_s"])
    return wakes, front


def render(wakes: dict, front: dict) -> str:
    median = lambda xs: f"{statistics.median(xs):.0f} s" if xs else "-"
    lines = ["speaker wakes by model: wakes / with speech / lines / median call-to-line / called again"]
    for model, e in sorted(wakes.items(), key=lambda kv: -kv[1]["wakes"]):
        lines.append(f"  {model}: {e['wakes']} / {e['spoke']} / {e['lines']} / {median(e['first_line_s'])} / {e['called_again']}")
    if not wakes:
        lines.append("  no speaker wakes in the window")
    lines.append("room replies by model (intent router): verdicts / median seconds")
    for model, e in sorted(front.items()):
        counts = ", ".join(f"{k} {v}" for k, v in sorted(e["verdicts"].items()))
        lines.append(f"  {model}: {counts} / {median(e['latency_s'])}")
    if not front:
        lines.append("  no room replies in the window")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--site")
    p.add_argument("--days", type=float, default=1.0)
    a = ht.parse_argv(p, argv)
    print(render(*table(hr.site_root(a.site), time.time() - a.days * 86400)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

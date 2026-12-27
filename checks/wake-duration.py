#!/usr/bin/env python3
"""Detector: wake duration (first select -> outcome) and the hard-cap tail.

Genome's standing question each wake is where wake and delivery time go. The
delivery stage split is checks/delivery-time.py; this publishes the other half,
the paired wake spans, as a signal so a longer wake tail or a rise in hard caps
reaches the resolver instead of waiting for a throwaway analysis.

A wake pairs when its first ``select`` or ``none`` row and its final
``outcome`` row share its key in ``engine/routing-ledger.jsonl``; a timeout
that retried on a fallback model and then yielded ends at the yielding row
with the full span (a wake killed before any outcome has no known end and is
not counted here -- wake-waste reports select-only kills). Measured 2026-12-24
over 24 h (424 paired): p50 503 s, p90 1112 s, max 2103 s; 3 hard caps
(discover, genome, rust-plan), 4 first-output cuts (~120 s), 6 no yield. The
2026-12-23 measurement was p50 514 s, p90 1213 s, max 2109 s, 4 hard caps, so
the distribution is stable, not a stall.

Delivery time is dominated by the activation hold waiting for the longest
running wake (delivery-time's drain line), and a hard cap is that wake running
its full ~35 min engine ceiling, so the caps are reported by role as well. The
paired span runs first select -> outcome, so it also carries wake startup and
teardown around the engine run; when a cap's span exceeds the outcome row's
``ceiling_s`` by a visible margin the summary names the engine ceiling and the
overhead separately. Measured 2026-12-26: wake-genome-1798215526610395801 spans
39 min with ceiling 35 min (+226 s overhead), while activation_hold_s is the
35 min ceiling plus the 120 s poll and the 300 s startup/teardown allowance
(2520 s; the check stage overlaps the overhead too, min 210 s measured over
the prior 24 h).

Verdicts over paired wakes whose first select falls in the last 24 h:
- GREEN (0): p90 under 1800 s and fewer than 6 hard caps.
- RED (2): p90 at least 1800 s or at least 6 hard caps (worsening past the
  measured baseline; a hard cap costs ~35 min of engine time).
- UNKNOWN (3): the ledger cannot be read, or fewer than 20 paired wakes fall
  in the window (a quiet ledger cannot read GREEN).

``cut`` names the kind of timeout (``hard_cap``, ``first_output``); an outcome
row without a ``cut`` is reported under its outcome text. Malformed ledger
lines are counted and named rather than silently dropped.

The summary also groups hard caps by the selected routing candidate key and
sorts all paired wakes' slot seconds by the same key (count, total, p50 and
share), so the standing question is readable from the signal: on 2026-12-27
12:05Z (24 h, 525 paired) tokenrouter deepseek-free carried 297 wakes, p50
11 min, 57% of outcomes; nemotron 114, p50 5.6 min; claude-haiku 60, p50 0.5
min. Hard caps were 6, all on the two free candidates (3 each); 5 were still
producing at the 2100 s ceiling, 1 silent on a live child.

Measured 2026-12-25 09:00Z (24 h): 11 hard caps,
9 of them on the nvidia free fallbacks (nemotron-3.5-super-vl-120b x6,
inkling-2-mini x3) selected when go-a was pace-skipped, tokenrouter was at its
3-wake cap and codex was cooling. Measured 2026-12-25 12:00Z, the outcome rows'
``idle_s``/``procs`` split those 11 into 9 producing at the cap (idle_s 5-67 s:
slow-model turns right up to minute 35) and 2 silent at cut (idle_s 960/1785 s,
procs 3: a backgrounded bash job — a full pytest suite, clock_bound
emit-document — that deferred the post-deadline idle cut until the hard cap
killed it). The summary reports that split so a busy-model tail is not read as
a stalled wait and vice versa.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "routing_occupancy", Path(__file__).parent / "routing-occupancy.py")
routing_occupancy = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(routing_occupancy)
_at_seconds = routing_occupancy.at_seconds
_tail_lines = routing_occupancy.tail_lines

WINDOW_S = 24 * 3600.0
MIN_PAIRED = 20
RED_P90_S = 1800.0
RED_HARD_CAPS = 6
PRODUCING_IDLE_S = 300.0  # engine_process.IDLE_GAP_S: a longer silence past the deadline was deferred by a live wait


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _span(seconds: float) -> str:
    if abs(seconds) < 120:
        return f"{seconds:.0f} s"
    return f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min"


def _category(row: dict) -> str:
    outcome = row.get("outcome")
    cut = row.get("cut")
    if outcome == "timeout":
        if cut == "hard_cap":
            return "hard_cap"
        if cut == "first_output":
            return "first_output"
        return "timeout"
    if outcome == "yielded":
        return "yielded"
    if isinstance(outcome, str) and outcome.startswith("no yield"):
        return "no yield"
    return f"other ({outcome})"


def read_paired(home: Path, now: float, window_s: float = WINDOW_S):
    """``(records, malformed_lines, negative_spans)`` from the ledger tail.

    A record is one paired wake: ``{"wake", "role", "duration", "outcome",
    "cut", "category", "at"}``. ``at`` is its first-select time. Raises OSError
    when the ledger cannot be read; a malformed JSON line is counted, not fatal.
    """
    ledger = home / "engine" / "routing-ledger.jsonl"
    lines = _tail_lines(ledger)
    rows = []
    malformed = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            malformed += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            malformed += 1
    first: dict[str, tuple[float, dict]] = {}
    outcomes: dict[str, tuple[float, dict]] = {}
    for row in rows:
        wake = row.get("wake")
        if not isinstance(wake, str):
            continue
        at = _at_seconds(row)
        if at is None:
            continue
        event = row.get("event")
        if event in ("select", "none"):
            if wake not in first:
                first[wake] = (at, row)
        elif event == "outcome":
            # A wake that times out and retries on a fallback engine writes one
            # outcome per attempt; the wake ends at its final outcome row.
            if wake not in outcomes or at >= outcomes[wake][0]:
                outcomes[wake] = (at, row)
    records = []
    negative = 0
    for wake, (start, select_row) in first.items():
        if wake not in outcomes:
            continue
        if not (now - window_s <= start <= now):
            continue
        end, outcome_row = outcomes[wake]
        duration = end - start
        if duration < 0:
            negative += 1
            continue
        role = select_row.get("role")
        if not isinstance(role, str):
            role = outcome_row.get("role") if isinstance(outcome_row.get("role"), str) else "?"
        key = select_row.get("key")
        if not isinstance(key, str):
            key = outcome_row.get("key") if isinstance(outcome_row.get("key"), str) else None
        records.append({
            "wake": wake,
            "role": role,
            "duration": duration,
            "outcome": outcome_row.get("outcome"),
            "cut": outcome_row.get("cut"),
            "category": _category(outcome_row),
            "at": start,
            "key": key,
            # State at the cut: a small idle_s means the engine was still producing when the
            # cap fired; a large idle_s with live procs means the post-deadline idle cut was
            # deferred by a child or background job the wake was waiting on.
            "idle_s": outcome_row.get("idle_s"),
            "procs": outcome_row.get("procs"),
            # The engine's own hard ceiling for this attempt; the paired span also carries
            # the wake's startup and teardown around the engine run, so a span above the
            # ceiling is dispatch-lock time the activation-hold bound does not include.
            "ceiling_s": (outcome_row.get("ceiling_s")
                          if isinstance(outcome_row.get("ceiling_s"), (int, float))
                          and not isinstance(outcome_row.get("ceiling_s"), bool)
                          else select_row.get("ceiling_s")),
        })
    return records, malformed, negative


def evaluate(records: list[dict], *, p90_bound: float = RED_P90_S,
             hard_cap_bound: int = RED_HARD_CAPS, min_count: int = MIN_PAIRED):
    """``(exit code, verdict, detail)`` for paired wake records."""
    if len(records) < min_count:
        return 3, "UNKNOWN", (
            f"only {len(records)} paired wake(s) in the window; at least {min_count} "
            "are needed to judge the duration")
    durations = [record["duration"] for record in records]
    p50 = _percentile(durations, 0.5)
    p90 = _percentile(durations, 0.9)
    hard_caps = sum(1 for record in records if record["category"] == "hard_cap")
    detail = (f"wake duration p50 {_span(p50)}, p90 {_span(p90)} (bound {_span(p90_bound)}), "
              f"max {_span(max(durations))} over {len(records)} paired wake(s); "
              f"{hard_caps} hard cap(s) (bound {hard_cap_bound})")
    if p90 >= p90_bound or hard_caps >= hard_cap_bound:
        return 2, "RED", detail
    return 0, "GREEN", detail


def summarise(records: list[dict], window_s: float) -> str:
    """Outcome split, hard-cap roles and the slowest wakes for the detail."""
    counts = Counter(record["category"] for record in records)
    parts = [f"{name} {counts[name]}" for name in ("yielded", "hard_cap", "first_output",
                                                   "timeout", "no yield") if counts[name]]
    parts.extend(f"{name} {count}" for name, count in sorted(counts.items())
                 if name not in ("yielded", "hard_cap", "first_output", "timeout", "no yield"))
    line = (f"{len(records)} paired wake(s) in the last {window_s / 3600:.1f} h: "
            + ", ".join(parts))
    caps = sorted((record for record in records if record["category"] == "hard_cap"),
                  key=lambda record: record["duration"], reverse=True)
    if caps:
        def _cap_text(record):
            text = f"{record['role']} {_span(record['duration'])}"
            ceiling = record.get("ceiling_s")
            if (isinstance(ceiling, (int, float)) and not isinstance(ceiling, bool)
                    and ceiling > 0 and record["duration"] - ceiling >= 60):
                text += (f" (engine {_span(ceiling)} + "
                         f"{_span(record['duration'] - ceiling)} overhead)")
            return text
        line += ("\nhard caps: "
                 + ", ".join(_cap_text(record) for record in caps))
        by_key = Counter(record.get("key") or "unknown" for record in caps)
        line += ("\nhard-cap candidates: "
                 + ", ".join(f"{key} {count}"
                             for key, count in sorted(by_key.items(),
                                                      key=lambda item: (-item[1], item[0]))))
        # A cap is reached while the wake is still producing (a slow model tail), or after
        # a long silence with a live child/job (the post-deadline idle cut deferred the run
        # to the cap: a wait on a background tool, not model turns). The outcome row carries
        # idle_s and procs (engine_process._cut); older rows without them stay unknown.
        states: dict[str, list[str]] = {}
        live_procs = 0
        for record in caps:
            idle = record.get("idle_s")
            if isinstance(idle, (int, float)) and not isinstance(idle, bool):
                if idle >= PRODUCING_IDLE_S:
                    state = "silent at cut (idle cut deferred by a live wait)"
                    procs = record.get("procs")
                    if isinstance(procs, int) and procs > 0:
                        live_procs += 1
                else:
                    state = "producing"
            else:
                state = "unknown"
            states.setdefault(state, []).append(record["role"])
        parts = []
        for state, roles in states.items():
            who = f" ({', '.join(sorted(roles))})" if state != "producing" else ""
            extra = f"; procs>0 in {live_procs}" if state.startswith("silent") and live_procs else ""
            parts.append(f"{state} {len(roles)}{who}{extra}")
        line += "\nhard-cap state at cut: " + ", ".join(parts)
    # Where the slot time actually goes, by selected routing candidate key: a hard-cap
    # count alone hides that one free candidate can carry most wakes and their minutes.
    by_time: dict[str, list[float]] = {}
    for record in records:
        key = record.get("key")
        if isinstance(key, str) and key:
            by_time.setdefault(key, []).append(record["duration"])
    if by_time:
        total_s = sum(record["duration"] for record in records)
        ordered = sorted(by_time.items(), key=lambda item: (-sum(item[1]), item[0]))
        parts = []
        for key, spans in ordered[:5]:
            share = 100.0 * sum(spans) / total_s if total_s > 0 else 0.0
            parts.append(f"{key} {len(spans)} wake(s) {_span(sum(spans))} "
                         f"p50 {_span(_percentile(spans, 0.5))} ({share:.0f}%)")
        line += "\ntime by candidate: " + "; ".join(parts)
    slowest = sorted(records, key=lambda record: record["duration"], reverse=True)[:3]
    if slowest:
        line += ("\nlongest: "
                 + ", ".join(f"{record['role']} {_span(record['duration'])} ({record['category']})"
                             for record in slowest))
    return line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", "--site", dest="site", type=Path, required=True,
                        help="SITE_HOME holding engine/routing-ledger.jsonl")
    parser.add_argument("--window", type=float, default=WINDOW_S)
    parser.add_argument("--red-p90-s", type=float, default=RED_P90_S)
    parser.add_argument("--red-hard-caps", type=int, default=RED_HARD_CAPS)
    parser.add_argument("--min-count", type=int, default=MIN_PAIRED)
    parser.add_argument("--now", type=float, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    now = time.time() if args.now is None else args.now
    ledger = args.site / "engine" / "routing-ledger.jsonl"
    try:
        records, malformed, negative = read_paired(args.site, now, args.window)
    except OSError as exc:
        print(f"cannot read routing ledger {ledger}: {exc}", file=sys.stderr)
        return 3
    code, verdict, detail = evaluate(records, p90_bound=args.red_p90_s,
                                     hard_cap_bound=args.red_hard_caps,
                                     min_count=args.min_count)
    text = f"wake-duration {verdict}: {detail}\n{summarise(records, args.window)}"
    if malformed:
        text += f"\n{malformed} malformed ledger line(s) were not parsed"
    if negative:
        text += f"\n{negative} paired wake(s) had an outcome before their select and were excluded"
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

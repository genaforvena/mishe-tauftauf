#!/usr/bin/env python3
"""Detector: an interval memory-full stall that the avg60 decision reading missed.

`host_capacity.observe()` records each tick's slice memory PSI cumulative `total`
microseconds (`memory_full_total_us`, `memory_some_total_us`) beside the avg60
`memory_full`/`memory_some` in `SITE_HOME/recovery/host-samples.jsonl` (commit
1e86df6dd). The kernel PSI documentation exports the total "to allow detection of
latency spikes which wouldn't necessarily make a dent in the time averages, or to
average trends over custom time frames". `decide()` cuts on the avg60
`memory_full` at 5%. This check computes the exact stall fraction over each tick
from consecutive totals:

    interval_full_pct = (full_total_now - full_total_prev)
                        / ((checked_at_now - checked_at_prev) * 1e6) * 100

and reports RED when an interval reaches 5% while the avg60 `memory_full`
stayed below 5 at both the tick before the interval and its ending row — the
counterexample the 2026-11-01 host-capacity metric review asked for. An
interval that starts with avg60 already at the cut is the tail of pressure
`decide()` already flagged, not a stall it missed. The interval `some`
fraction is reported for health's calibration; no `some` threshold is set here.

The check reads only the last TAIL_ROWS lines of the tape (rows older than that
are outside the bounded replay) and judges disagreements whose ending row is
inside WINDOW_S (24 h): one transient stall stays RED for a day, like the
filesystem stall detectors, and then ages out instead of holding the signal RED
for the whole ~6-day tail. UNKNOWN is returned when the file is missing,
the newest row is older than STALE_S or carries no valid cumulative totals
(recording regression), a line in the tail is malformed, or no usable interval
exists in the window. A counter reset (negative delta) or a gap longer than
MAX_GAP_S is skipped as missing interval evidence, never GREEN and never RED.

Exit status:
  0  GREEN: at least one usable interval in the window, none disagreed with avg60 full
  2  RED: at least one interval in the window reached the 5% full cut while avg60 full was below 5
  3  UNKNOWN: missing, stale, torn or unpaired totals; no usable interval
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf.coverage_event import EVENT_MARK

OK, RED, UNKNOWN = 0, 2, 3

MAX_FULL_PCT = 5.0  # the same memory_full cut decide() uses for overloaded/CRITICAL
TAIL_ROWS = 4096
WINDOW_S = 86400.0
STALE_S = 600
MAX_GAP_S = 600


def _number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _total(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def load_rows(path: str) -> tuple[list[dict], int]:
    """Complete rows from the tail of the sample file and the count of torn lines.

    An unterminated final line is treated as an in-flight append and ignored; a
    malformed line anywhere else in the tail is torn evidence, so the caller
    returns UNKNOWN rather than judging a partial series.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            lines = collections.deque(handle, maxlen=TAIL_ROWS)
    except FileNotFoundError:
        return [], 0
    rows, torn = [], 0
    for index, line in enumerate(lines):
        if not line.endswith("\n"):
            if index == len(lines) - 1:
                continue
            torn += 1
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or not _number(row.get("checked_at")):
                raise ValueError("row has no numeric checked_at")
        except (ValueError, TypeError):
            torn += 1
            continue
        rows.append(row)
    rows.sort(key=lambda row: row["checked_at"])
    return rows, torn


def _totals(row: dict) -> tuple[int, int] | None:
    observation = row.get("observation")
    if not isinstance(observation, dict):
        return None
    full = observation.get("memory_full_total_us")
    some = observation.get("memory_some_total_us")
    if not (_total(full) and _total(some)):
        return None
    return full, some


def _event_identity(row: dict) -> str:
    """Stable identity of the newest hit: its sample tick, never the window's moving count.

    A second interval stall inside the 24 h RED moves this identity, so subscribers wake for the
    new incident instead of the first hit's RED hiding every later one.
    """
    stamp = f"{row['checked_at']:.6f}"
    return hashlib.sha256(stamp.encode("utf-8")).hexdigest()[:16]


def judge(rows: list[dict], torn: int, now: float) -> tuple[int, str]:
    if not rows:
        return UNKNOWN, "no complete rows in the sample file tail"
    if torn:
        return UNKNOWN, f"{torn} torn sample line(s); the series is not continuous"
    newest = rows[-1]
    age = now - newest["checked_at"]
    stamp = time.strftime("%H:%M:%SZ", time.gmtime(newest["checked_at"]))
    if age > STALE_S:
        return UNKNOWN, f"newest sample ({stamp}) is {age:.0f} s old"
    latest = _totals(newest)
    if latest is None:
        return UNKNOWN, (f"newest sample ({stamp}) carries no valid cumulative PSI totals; "
                         "interval replay is not measurable")
    with_totals = [row for row in rows if _totals(row) is not None]
    intervals, resets, gaps = [], 0, 0
    for previous, row in zip(with_totals, with_totals[1:]):
        dt = row["checked_at"] - previous["checked_at"]
        if dt <= 0:
            gaps += 1
            continue
        if dt > MAX_GAP_S:
            gaps += 1
            continue
        prev_full, prev_some = _totals(previous)
        full, some = _totals(row)
        d_full, d_some = full - prev_full, some - prev_some
        if d_full < 0 or d_some < 0:
            resets += 1
            continue
        avg = row.get("observation", {}).get("memory_full")
        prev_avg = previous.get("observation", {}).get("memory_full")
        if not (_number(avg) and _number(prev_avg)):
            gaps += 1
            continue
        intervals.append((row, dt, d_full / (dt * 1e6) * 100.0,
                          d_some / (dt * 1e6) * 100.0, float(avg), float(prev_avg)))
    intervals = [item for item in intervals
                 if item[0]["checked_at"] >= now - WINDOW_S]
    if not intervals:
        detail = []
        if resets:
            detail.append(f"{resets} counter reset(s)")
        if gaps:
            detail.append(f"{gaps} gap(s)")
        return UNKNOWN, ("no usable interval between cumulative PSI total rows"
                         f" in the last {WINDOW_S / 3600:.0f} h"
                         + (f" ({', '.join(detail)})" if detail else ""))
    hits = [item for item in intervals
            if item[2] >= MAX_FULL_PCT and item[4] < MAX_FULL_PCT and item[5] < MAX_FULL_PCT]
    if hits:
        row, dt, full_pct, some_pct, avg, prev_avg = hits[-1]
        hit_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(row["checked_at"]))
        return RED, (f"{hit_stamp}: interval memory full {full_pct:.2f}% over {dt:.0f} s "
                     f"reached the {MAX_FULL_PCT:g}% cut while avg60 full was {avg:.2f}% "
                     f"(state {row.get('state', '?')}, interval some {some_pct:.2f}%); "
                     f"{len(hits)} of {len(intervals)} interval(s) disagree"
                     f"\n{EVENT_MARK}{_event_identity(row)}")
    first = time.strftime("%H:%M:%SZ", time.gmtime(intervals[0][0]["checked_at"] - intervals[0][1]))
    last = time.strftime("%H:%M:%SZ", time.gmtime(intervals[-1][0]["checked_at"]))
    return OK, (f"{len(intervals)} interval(s) {first}..{last} from {len(with_totals)} rows "
                f"with totals: none reached {MAX_FULL_PCT:g}% interval full while avg60 full "
                f"< {MAX_FULL_PCT:g}% (max interval full {max(i[2] for i in intervals):.3f}%, "
                f"max interval some {max(i[3] for i in intervals):.3f}%, "
                f"max avg60 full {max(i[4] for i in intervals):.2f}%)"
                + (f"; skipped {resets} counter reset(s), {gaps} gap(s)" if resets or gaps else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", required=True, help="the host-samples tape")
    parser.add_argument("--now", type=float, default=None, help="clock override (tests)")
    args = parser.parse_args(argv)
    now = time.time() if args.now is None else args.now
    rows, torn = load_rows(args.samples)
    code, line = judge(rows, torn, now)
    label = {OK: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[code]
    print(f"host-psi-interval: {label} {line}")
    return code


if __name__ == "__main__":
    sys.exit(main())

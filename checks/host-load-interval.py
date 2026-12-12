#!/usr/bin/env python3
"""Detector: a retained below-threshold interval for loading one more large model.

`host-load-headroom` judges the current moment. A model load is a commitment for
tens of minutes, so a single GREEN reading is not enough proof: the decision needs
a continuous stretch of retained samples, all below the trip thresholds. The
`host-load-tripwire` producer appends one sample per run to
`health/host-load-samples.jsonl` (6 h kept), and this check judges that file.

The interval is GREEN only when:
  * samples cover at least WINDOW_S of continuous time ending within STALE_S of now,
  * no two consecutive samples are further apart than MAX_GAP_S (a gap is missing
    evidence, not a quiet stretch),
  * every sample has MemAvailable >= MIN_AVAILABLE_KB, IO PSI some avg10 <= MAX_IO_AVG10
    and memory PSI some avg10 < MAX_MEM_AVG10 (the tripwire's RED thresholds).

A missing field (an unreadable /proc reading at sample time) is UNKNOWN, never GREEN.
A missing or stale file is UNKNOWN: evidence that is not fresh proves nothing.

The limits bite differently, and the retained series says so. Replayed over the
six hours kept on 2026-12-12 evening, MemAvailable never fell below 17.4 GB
(median 22), yet memory PSI reached 10 in about a sixth of the samples and IO PSI
exceeded 15 in about an eighth. Replaying the file from each sample in turn, most
windows were RED on IO PSI or on memory PSI, none on MemAvailable, and only about
an eighth were GREEN; the longest continuous clear stretch was roughly 1.5 h for
IO and 1.7 h for memory, and even a 10-minute window was GREEN in under half the
replays. The exact counts drift with the rolling file, so judge a fresh replay
rather than trusting a number here: this is a persistently busy host, not a rare
spike. A memory-PSI RED with tens of GB free is reclaim/IO pressure under a
cgroup `MemoryHigh` (what `host-load-headroom` labels "pressure-only"), not host
exhaustion; this check keeps it RED because the 2026-12-11 Qwen4 retry reached
10.05 with only 3.9 GB available and the gate exists to protect that load. A PSI
RED still prints the MemAvailable it saw, so a reader can tell that reclaim from
a memory-short host without opening the samples.

Exit status:
  0  a complete below-threshold interval of WINDOW_S is retained
  2  the interval contains a sample at or above a trip threshold
  3  undecidable: file missing/stale, a gap, a torn or incomplete sample
"""
from __future__ import annotations

import argparse
import json
import sys
import time

WINDOW_S = 1800
MAX_GAP_S = 300
STALE_S = 300
MIN_AVAILABLE_KB = 6 * 1024 * 1024
MAX_IO_AVG10 = 15.0
MAX_MEM_AVG10 = 10.0

OK, RED, UNKNOWN = 0, 2, 3


def load_samples(path: str) -> tuple[list[dict], int]:
    """Return the complete sample rows and the count of malformed lines.

    A line is complete only when every reading it carries is a number: `at` is
    required, and available/io/mem must be numeric when present. A string reading
    (`"io_avg10": "9.2"`) would otherwise reach `judge`'s comparisons and raise there,
    so the check would exit on a traceback instead of saying UNKNOWN.
    """
    rows, torn = [], 0
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                    float(row["at"])
                    for field in ("available_kb", "io_avg10", "mem_avg10"):
                        value = row.get(field)
                        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                            raise TypeError(f"{field} is not a number")
                except (ValueError, KeyError, TypeError):
                    torn += 1
                    continue
                rows.append(row)
    except FileNotFoundError:
        return [], 0
    rows.sort(key=lambda row: row["at"])
    return rows, torn


def judge(rows: list[dict], torn: int, now: float) -> tuple[int, str]:
    if not rows:
        return UNKNOWN, "no retained samples"
    if torn:
        return UNKNOWN, f"{torn} torn sample line(s); the interval is not continuous"
    newest = rows[-1]["at"]
    if now - newest > STALE_S:
        return UNKNOWN, f"newest sample is {now - newest:.0f} s old"
    start = newest - WINDOW_S
    window = [row for row in rows if row["at"] >= start]
    if window[0]["at"] > start + MAX_GAP_S:
        return UNKNOWN, (f"samples cover only {newest - window[0]['at']:.0f} s of the "
                         f"{WINDOW_S} s window")
    for previous, row in zip(window, window[1:]):
        if row["at"] - previous["at"] > MAX_GAP_S:
            return UNKNOWN, (f"gap of {row['at'] - previous['at']:.0f} s at "
                             f"{time.strftime('%H:%M:%SZ', time.gmtime(row['at']))}")
    for row in window:
        available = row.get("available_kb")
        io = row.get("io_avg10")
        mem = row.get("mem_avg10")
        stamp = time.strftime("%H:%M:%SZ", time.gmtime(row["at"]))
        if available is None or io is None or mem is None:
            return UNKNOWN, f"{stamp}: an unreadable /proc reading (available {available}, io {io}, mem {mem})"
        if available < MIN_AVAILABLE_KB:
            return RED, f"{stamp}: MemAvailable {available / 1048576:.1f} GB"
        if io > MAX_IO_AVG10:
            return RED, (f"{stamp}: IO PSI some avg10 {io} "
                         f"(MemAvailable {available / 1048576:.1f} GB, pressure-only)")
        if mem >= MAX_MEM_AVG10:
            return RED, (f"{stamp}: memory PSI some avg10 {mem} "
                         f"(MemAvailable {available / 1048576:.1f} GB, pressure-only)")
    return OK, (f"{len(window)} samples over {newest - window[0]['at']:.0f} s, all below "
                f"threshold (MemAvailable >= {MIN_AVAILABLE_KB // 1048576} GB, "
                f"IO avg10 <= {MAX_IO_AVG10:g}, memory avg10 < {MAX_MEM_AVG10:g})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", required=True, help="the retained sample file")
    parser.add_argument("--now", type=float, default=None, help="clock override (tests)")
    args = parser.parse_args(argv)
    now = time.time() if args.now is None else args.now
    rows, torn = load_samples(args.samples)
    code, line = judge(rows, torn, now)
    label = {OK: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[code]
    print(f"host-load-interval: {label} {line}")
    return code


if __name__ == "__main__":
    sys.exit(main())

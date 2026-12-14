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
  * every sample has MemAvailable >= MIN_AVAILABLE_KB, the window medians of
    IO PSI some avg10 and memory PSI some avg10 are at or below MAX_IO_AVG10 and
    below MAX_MEM_AVG10 respectively, and no PSI reading stays at its limit for
    more than MAX_PSI_RUN consecutive samples (a spike is not a stretch)

A missing field (an unreadable /proc reading at sample time) is UNKNOWN, never GREEN.
A missing or stale file is UNKNOWN: evidence that is not fresh proves nothing.

The limits bite differently, and the retained series says so. Replayed over the
six hours kept on 2026-12-12 evening, MemAvailable never fell below 17.4 GB
(median 22), so it keeps its per-sample limit: one sample below the floor is a
host that is actually short. The floor is 12 GB, the same headroom gate the
moment reading uses (one RTX 3060's VRAM, which a loaded model still needs in
host RAM for experts and context; see `checks/host-load-tripwire.py`). The two
PSI readings are bursts. Memory PSI reached
10 in about a third of the samples, in separate bursts, and is uncorrelated
with headroom (Pearson -0.12) and with IO (0.03): it is a neighbour cgroup's
reclaim under its own `MemoryHigh` (what `host-load-headroom` labels
"pressure-only"), not host exhaustion. IO PSI exceeded 15 in 30 samples, in
17 runs of one to five samples (at most eight minutes), each naming concurrent
wake I/O across plants; no 30-minute window's IO median exceeded 15 (max
14.77). So both PSI readings are judged on the window median: one 10-second
burst does not condemn a 30-minute stretch, sustained pressure does. Replaying
the file from each sample in turn, IO per-sample with memory on the median
gave 26 GREEN windows out of 148 (6 RED on memory, 116 on IO); judging both on
the median gives 79 GREEN (54 RED on memory, 1 on IO) in a 133-window replay at
2026-12-14 07:44Z — the memory median rule still bites. The exact counts drift
with the rolling file, so judge a fresh replay rather than trusting a number here.
A PSI RED still prints the
median, the peak and the MemAvailable it saw, so a reader can tell reclaim
from a memory-short host without opening the samples.

A median is a 50 % step, not a burst filter. Measured on the retained series
2026-12-13: a window holds about 14 samples, and the median crosses exactly when
half of them are at the limit (the largest high-sample fraction among GREEN
windows was 0.50, the smallest among RED 0.50), so a run covering just over half
the window still REDs while a run of six samples (about 15 minutes at the 2-4
minute cadence) rides under it. No PSI reading may therefore stay at its limit
for more than MAX_PSI_RUN consecutive samples: one burst (one or two samples)
still does not condemn the window, a sustained stretch does.

Exit status:
  0  a complete below-threshold interval of WINDOW_S is retained
  2  a sample is below the MemAvailable limit, or a PSI window median is at its trip threshold
  3  undecidable: file missing/stale, a gap, a torn or incomplete sample
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time

WINDOW_S = 1800
MAX_GAP_S = 300
STALE_S = 300
MIN_AVAILABLE_KB = 12 * 1024 * 1024
MAX_IO_AVG10 = 15.0
MAX_MEM_AVG10 = 10.0
MAX_PSI_RUN = 5  # consecutive samples at a PSI limit; a window holds ~14, and the median only bites at 7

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


def _longest_run(window: list[dict], hit) -> tuple[int, float | None]:
    """(length, end stamp) of the longest run of consecutive samples satisfying hit."""
    best: tuple[int, float | None] = (0, None)
    run = 0
    for row in window:
        run = run + 1 if hit(row) else 0
        if run > best[0]:
            best = (run, row["at"])
    return best

def _memory_shape(row: dict) -> str:
    """` (anon 5.2 GB, swap 1.4 GB)` for a low-headroom sample, or "" when it predates the fields.

    MemAvailable alone cannot say which memory went away. Rows recorded before
    2026-12-13 carry neither field, so they print nothing rather than a guess; the
    swap figure is the used amount (total - free) the producer stored.
    """
    parts = []
    anon = row.get("anon_kb")
    swap = row.get("swap_used_kb")
    if isinstance(anon, (int, float)) and not isinstance(anon, bool):
        parts.append(f"anon {anon / 1048576:.1f} GB")
    if isinstance(swap, (int, float)) and not isinstance(swap, bool):
        parts.append(f"swap used {swap / 1048576:.1f} GB")
    return f" ({', '.join(parts)})" if parts else ""


def _dominant_cgroup(hint: str) -> str:
    """`; pressure in <cgroup> (its share of psystem)` from a holder hint, or "".

    A memory-PSI RED is usually a neighbour cgroup's reclaim under its own
    MemoryHigh, not host exhaustion (the 2026-12-12 measurement in the docstring), and
    the reader's next question is which cgroup. The tripwire's holder hint already
    lists the slice PSI some avg10 readings it saw; name the largest. When the
    hint also carries a `units` segment (leaf service/scope PSI at the limit,
    recorded since 2026-12-14), append the hottest unit: on 2026-12-14 the
    slice line alone named only the parent `mishe-plants.slice` while
    `mishe-wake@discover` carried PSI 23-85 inside it. Prose only: the verdict
    never depends on it, and an empty or unparseable hint adds nothing.
    """
    best_name, best_value = None, 0.0
    unit_name, unit_value = None, 0.0
    for chunk in re.split(r";", hint):
        chunk = chunk.strip()
        in_units = chunk.startswith("units ")
        if chunk.startswith("slices "):
            chunk = chunk[len("slices "):]
        elif in_units:
            chunk = chunk[len("units "):]
        for part in re.split(r",", chunk):
            part = part.strip()
            fields = part.rsplit(" ", 1)
            if len(fields) != 2:
                continue
            try:
                value = float(fields[1])
            except ValueError:
                continue
            if in_units:
                if fields[0].endswith((".service", ".scope")) and value > unit_value:
                    unit_name, unit_value = fields[0], value
            elif "/" in fields[0] and value > best_value:
                # only slice paths; a process's "N MB (M pid)" is not a PSI share
                best_name, best_value = fields[0], value
    suffix = ""
    if unit_name is not None and unit_value >= MAX_MEM_AVG10:
        suffix = f"; hottest unit {unit_name} memPSI {unit_value:g}"
    if best_name is None:
        return suffix
    return f"; pressure in {best_name} (its share of psystem {best_value:g}){suffix}"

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
            return RED, (f"{stamp}: MemAvailable {available / 1048576:.1f} GB"
                         f"{_memory_shape(row)}")
    median_io = statistics.median(row["io_avg10"] for row in window)
    if median_io > MAX_IO_AVG10:
        peak = max(window, key=lambda row: row["io_avg10"])
        return RED, (f"{time.strftime('%H:%M:%SZ', time.gmtime(peak['at']))}: IO PSI some "
                     f"avg10 median {median_io:g} in {WINDOW_S} s (peak {peak['io_avg10']} at "
                     f"{time.strftime('%H:%M:%SZ', time.gmtime(peak['at']))}, MemAvailable "
                     f"{peak.get('available_kb', 0) / 1048576:.1f} GB, pressure-only)")
    median_mem = statistics.median(row["mem_avg10"] for row in window)
    if median_mem >= MAX_MEM_AVG10:
        peak = max(window, key=lambda row: row["mem_avg10"])
        return RED, (f"{time.strftime('%H:%M:%SZ', time.gmtime(peak['at']))}: memory PSI some "
                     f"avg10 median {median_mem:g} in {WINDOW_S} s (peak {peak['mem_avg10']} at "
                     f"{time.strftime('%H:%M:%SZ', time.gmtime(peak['at']))}, MemAvailable "
                     f"{peak.get('available_kb', 0) / 1048576:.1f} GB, pressure-only"
                     f"{_dominant_cgroup(str(peak.get('holders') or ''))})")
    for label, key, hit in (("IO", "io_avg10", lambda row: row["io_avg10"] > MAX_IO_AVG10),
                            ("memory", "mem_avg10", lambda row: row["mem_avg10"] >= MAX_MEM_AVG10)):
        run, run_end = _longest_run(window, hit)
        if run > MAX_PSI_RUN:
            sample = max((row for row in window if row["at"] <= run_end), key=lambda row: row["at"])
            attribution = (_dominant_cgroup(str(sample.get("holders") or ""))
                           if label == "memory" else "")
            return RED, (f"{time.strftime('%H:%M:%SZ', time.gmtime(run_end))}: {label} PSI some "
                         f"avg10 at its limit for {run} consecutive samples (median "
                         f"{statistics.median(row[key] for row in window):g}, MemAvailable "
                         f"{sample.get('available_kb', 0) / 1048576:.1f} GB, pressure-only"
                         f"{attribution})")
    return OK, (f"{len(window)} samples over {newest - window[0]['at']:.0f} s, all below "
                f"threshold (MemAvailable >= {MIN_AVAILABLE_KB // 1048576} GB, "
                f"IO avg10 window median {median_io:g} <= {MAX_IO_AVG10:g}, memory avg10 window median "
                f"{median_mem:g} < {MAX_MEM_AVG10:g})")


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

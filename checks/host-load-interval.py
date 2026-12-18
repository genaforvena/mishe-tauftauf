#!/usr/bin/env python3
"""Detector: a retained below-threshold interval for loading one more large model.

`host-load-headroom` judges the current moment. A model load is a commitment for
tens of minutes, so a single GREEN reading is not enough proof: the decision needs
a continuous stretch of retained samples, all below the trip thresholds. The
`host-load-tripwire` producer appends one sample per run to
`health/host-load-samples.jsonl` (6 h kept), and this check judges that file.

The interval is GREEN only when:
  * the retained series reaches the window start (a sample at or before it, and the first
    sample inside it no more than MAX_GAP_S after it: a file that begins inside the window
    never observed its beginning), so samples cover at least WINDOW_S of continuous time
    ending within STALE_S of now,
  * no two consecutive samples are further apart than MAX_GAP_S (a gap is missing
    evidence, not a quiet stretch; when a containment trip's records cover the gap
    it is named on the line, so a guard stop is not rediscovered by hand),
  * every sample has MemAvailable >= MIN_AVAILABLE_KB, the window medians of
    IO PSI some avg10 and memory PSI some avg10 are at or below MAX_IO_AVG10 and
    below MAX_MEM_AVG10 respectively, and no PSI reading stays at its limit for
    more than MAX_PSI_RUN consecutive samples (a spike is not a stretch)
  * OR a PSI RED is neighbour-only: every hot sample's slice hint (memory
    `slices`, IO `slices-io`) names a non-own slice at or over the limit and
    no own slice at or over it (see `_neighbour_only_memory` and
    `_neighbour_only_io`). Headroom REDs never take this exit.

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
from pathlib import Path

WINDOW_S = 1800
MAX_GAP_S = 300
STALE_S = 300
MIN_AVAILABLE_KB = 12 * 1024 * 1024
MAX_IO_AVG10 = 15.0
MAX_MEM_AVG10 = 10.0
MAX_PSI_RUN = 5  # consecutive samples at a PSI limit; a window holds ~14, and the median only bites at 7
OWN_SLICE_MARKER = "mishe.slice/mishe-plants.slice"  # this plant's slice path in a holders slices hint
CONTAINMENT_STATE = "/var/lib/mishe-containment"
"""The host guard's latch directory: a live `tripped` latch or an archived `tripped-<ns>.json`."""

OK, RED, UNKNOWN = 0, 2, 3


def containment_trips(start: float, end: float, state: str = CONTAINMENT_STATE) -> list[tuple[float, str]]:
    """(time, reason) of containment trips that can cover the span start..end, newest first.

    A stop is stamped twice: the latch's own `at` (the stop) and, after a rearm, the
    archive name `tripped-<ns>.json` (the clear). A trip covers the span when the stop is
    at or before `end` and the clear is unknown (the latch is still live) or at or after
    `start`. Without this a gap after a guard stop reads as an unexplained silence.
    """
    path = Path(state)
    records = []
    if (path / "tripped").exists():
        records.append((path / "tripped", None))
    for archive in path.glob("tripped-*.json"):
        stamp = archive.name.removesuffix(".json").partition("-")[2]
        records.append((archive, int(stamp) / 1e9 if stamp.isdigit() else None))
    found = []
    for record, cleared in records:
        try:
            row = json.loads(record.read_text(encoding="utf-8"))
            at = float(row["at"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if at <= end and (cleared is None or cleared >= start):
            found.append((at, str(row.get("reason") or "reason not recorded")))
    return sorted(found, reverse=True)


def _trip_note(start: float, end: float, state: str = CONTAINMENT_STATE) -> str:
    """The span's containment clause, or '' when no trip covers it (or the state is unreadable)."""
    try:
        trips = containment_trips(start, end, state)
    except OSError:
        return ""
    if not trips:
        return ""
    at, reason = trips[0]
    more = f" and {len(trips) - 1} more" if len(trips) > 1 else ""
    return ("; containment trip " + time.strftime("%H:%M:%SZ", time.gmtime(at)) + f" ({reason}){more}"
            " covers the gap")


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


def _slice_readings(hint: str, segment: str = "slices") -> dict[str, float]:
    """`{cgroup path: PSI}` from a holders ``slices`` (or ``slices-io``) segment, or {}.

    ``slices-io`` carries each slice's own ``io.pressure``; the two segments are
    kept apart because a slice can inherit a parent's memory stall while holding
    the IO itself.
    """
    out: dict[str, float] = {}
    prefix = f"{segment} "
    for chunk in re.split(r";", hint):
        chunk = chunk.strip()
        if not chunk.startswith(prefix):
            continue
        for part in re.split(r",", chunk[len(prefix):]):
            fields = part.strip().rsplit(" ", 1)
            if len(fields) != 2:
                continue
            try:
                out[fields[0]] = float(fields[1])
            except ValueError:
                continue
    return out


def _neighbour_only(window: list[dict], key: str, limit: float,
                    segment: str = "slices", strict: bool = False) -> str | None:
    """Leaf of the neighbour cgroup behind every hot sample, or None.

    The unflipped rule reads a PSI RED (window median or run cap) as a
    failed interval even when every hot sample attributes the stall outside
    our own slice: on 2026-12-14 seven samples ran 13:40-13:54Z at host PSI
    30-48 with 20+ GB available while ``mishe-plants.slice`` read 0 and
    ``gk-wake@oracle`` stalled in ``gk.slice``, holding the load gate RED
    for a neighbour's reclaim. The flip needs proof in every hot sample:
    a hint naming a non-own slice at or over the limit and no own slice at
    or over it. A hot sample with no usable hint, or our slice hot in any
    of them, returns None and the RED stands. Older rows predate the hint
    and so never flip. ``strict`` matches a host reading judged with ``>``
    (IO): exactly at the limit is then not hot.

    Own slice must also be PRESENT below the limit in every hot sample:
    absence is not quiet. The producer records slices hottest-first
    (limit=64), so an own slice read near zero can be truncated out of a
    long hot list, and a truncated-away own slice must not read as proof
    it was quiet — the tripwire's ``_hot_leaf`` already fails closed the
    same way (``not own`` -> None). 2026-12-15 replay: all 24 hot samples
    since 09:44Z carried own at 0-0.6 (one transient 32.05 at 10:26:49Z
    correctly refused the flip), so the hole was latent, not live.
    """
    def at(value: float) -> bool:
        return value > limit if strict else value >= limit
    leaf = None
    for row in window:
        if not at(row[key]):
            continue
        readings = _slice_readings(str(row.get("holders") or ""), segment)
        if not readings:
            return None
        own = [value for path, value in readings.items()
               if OWN_SLICE_MARKER in path]
        if not own:
            return None
        if any(at(value) for value in own):
            return None
        hot = [(value, path) for path, value in readings.items()
               if at(value) and OWN_SLICE_MARKER not in path]
        if not hot:
            return None
        top = max(hot)[0]
        near = [path for value, path in hot if value >= top - 0.5]
        leaf = max(near, key=lambda p: (p.count("/"), p)).rsplit("/", 1)[-1]
    return leaf


def _own_note(window: list[dict], key: str, limit: float, segment: str = "slices",
              strict: bool = False) -> str:
    """`; our slice mishe-plants.slice X at HH:MM:SSZ` for the hottest own reading, or "".

    The neighbour exit needs our slice at or over the limit in ONE hot sample, so a
    refused RED must show the reading that refused it, with its sample.
    """
    def at(value: float) -> bool:
        return value > limit if strict else value >= limit
    own = [(value, row["at"]) for row in window if at(row[key])
           for path, value in _slice_readings(str(row.get("holders") or ""), segment).items()
           if OWN_SLICE_MARKER in path and at(value)]
    if not own:
        return ""
    value, at_time = max(own)
    return (f"; our slice mishe-plants.slice {value:g} at "
            f"{time.strftime('%H:%M:%SZ', time.gmtime(at_time))}")


def _neighbour_only_memory(window: list[dict]) -> str | None:
    """The memory exit: every memory-hot sample attributes the stall outside our slice."""
    return _neighbour_only(window, "mem_avg10", MAX_MEM_AVG10)


def _neighbour_only_io(window: list[dict]) -> str | None:
    """The IO exit: every IO-hot sample attributes the stall outside our slice.

    Reads the ``slices-io`` segment (each slice's own ``io.pressure``), which
    the producer records only beside an IO trip; older rows never flip.
    """
    return _neighbour_only(window, "io_avg10", MAX_IO_AVG10, "slices-io", strict=True)


def judge(rows: list[dict], torn: int, now: float, state: str = CONTAINMENT_STATE) -> tuple[int, str]:
    if not rows:
        return UNKNOWN, "no retained samples"
    if torn:
        return UNKNOWN, f"{torn} torn sample line(s); the interval is not continuous"
    newest = rows[-1]["at"]
    if now - newest > STALE_S:
        return UNKNOWN, f"newest sample is {now - newest:.0f} s old"
    start = newest - WINDOW_S
    # The retained series must reach the window start. A file that begins inside the
    # window has never observed the stretch before its first line, so its "one gap"
    # tolerance would admit a window with minutes of history missing entirely (a
    # 26-minute-old file read GREEN for a 30-minute gate). MAX_GAP_S still covers a
    # leading hole in an older file, judged below like any other gap.
    if rows[0]["at"] > start:
        return UNKNOWN, (f"samples begin {rows[0]['at'] - start:.0f} s into the "
                         f"{WINDOW_S} s window" + _trip_note(start, rows[0]["at"], state))
    window = [row for row in rows if row["at"] >= start]
    if window[0]["at"] > start + MAX_GAP_S:
        return UNKNOWN, (f"samples cover only {newest - window[0]['at']:.0f} s of the "
                         f"{WINDOW_S} s window" + _trip_note(start, window[0]["at"], state))
    for previous, row in zip(window, window[1:]):
        if row["at"] - previous["at"] > MAX_GAP_S:
            return UNKNOWN, (f"gap of {row['at'] - previous['at']:.0f} s at "
                             f"{time.strftime('%H:%M:%SZ', time.gmtime(row['at']))}"
                             + _trip_note(previous["at"], row["at"], state))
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
        neighbour = _neighbour_only_io(window)
        if neighbour is not None:
            stamp = time.strftime("%H:%M:%SZ", time.gmtime(peak["at"]))
            return OK, (f"{stamp}: IO PSI median {median_io:g} in {WINDOW_S} s "
                        f"is neighbour-io-only ({neighbour}; peak {peak['io_avg10']} "
                        f"at {stamp}, MemAvailable {peak.get('available_kb', 0) / 1048576:.1f} GB); "
                        f"every hot sample attributes the stall outside our slice")
        return RED, (f"{time.strftime('%H:%M:%SZ', time.gmtime(peak['at']))}: IO PSI some "
                     f"avg10 median {median_io:g} in {WINDOW_S} s (peak {peak['io_avg10']} at "
                     f"{time.strftime('%H:%M:%SZ', time.gmtime(peak['at']))}, MemAvailable "
                     f"{peak.get('available_kb', 0) / 1048576:.1f} GB, pressure-only"
                     f"{_own_note(window, 'io_avg10', MAX_IO_AVG10, 'slices-io', strict=True)})")
    median_mem = statistics.median(row["mem_avg10"] for row in window)
    if median_mem >= MAX_MEM_AVG10:
        peak = max(window, key=lambda row: row["mem_avg10"])
        neighbour = _neighbour_only_memory(window)
        if neighbour is not None:
            stamp = time.strftime("%H:%M:%SZ", time.gmtime(peak["at"]))
            return OK, (f"{stamp}: memory PSI median {median_mem:g} in {WINDOW_S} s "
                        f"is neighbour-memory-only ({neighbour}; peak {peak['mem_avg10']} "
                        f"at {stamp}, MemAvailable {peak.get('available_kb', 0) / 1048576:.1f} GB); "
                        f"every hot sample attributes the stall outside our slice")
        # Our slice's own reading anywhere in the window, not only in the peak
        # sample: 2026-12-14 20:08Z peaked at 86.7 with our slice absent from that
        # hint while mishe-plants.slice carried 12.48 two minutes later. The exit
        # needs our slice at or over the limit in ONE hot sample, so naming it
        # with its sample is what makes the RED's refusal legible.
        own = [(value, row["at"]) for row in window
               for path, value in _slice_readings(str(row.get("holders") or "")).items()
               if OWN_SLICE_MARKER in path and value >= MAX_MEM_AVG10]
        own_note = ""
        if own:
            value, at = max(own)
            own_note = (f"; our slice mishe-plants.slice {value:g} at "
                        f"{time.strftime('%H:%M:%SZ', time.gmtime(at))}")
        return RED, (f"{time.strftime('%H:%M:%SZ', time.gmtime(peak['at']))}: memory PSI some "
                     f"avg10 median {median_mem:g} in {WINDOW_S} s (peak {peak['mem_avg10']} at "
                     f"{time.strftime('%H:%M:%SZ', time.gmtime(peak['at']))}, MemAvailable "
                     f"{peak.get('available_kb', 0) / 1048576:.1f} GB, pressure-only"
                     f"{_dominant_cgroup(str(peak.get('holders') or ''))}{own_note})")
    for label, key, hit in (("IO", "io_avg10", lambda row: row["io_avg10"] > MAX_IO_AVG10),
                            ("memory", "mem_avg10", lambda row: row["mem_avg10"] >= MAX_MEM_AVG10)):
        run, run_end = _longest_run(window, hit)
        if run > MAX_PSI_RUN:
            sample = max((row for row in window if row["at"] <= run_end), key=lambda row: row["at"])
            probe = _neighbour_only_memory if label == "memory" else _neighbour_only_io
            neighbour = probe(window)
            if neighbour is not None:
                stamp = time.strftime("%H:%M:%SZ", time.gmtime(run_end))
                return OK, (f"{stamp}: {label} PSI at its limit for {run} consecutive "
                            f"samples is neighbour-{label.lower()}-only ({neighbour}; median "
                            f"{statistics.median(row[key] for row in window):g}, MemAvailable "
                            f"{sample.get('available_kb', 0) / 1048576:.1f} GB); every hot "
                            f"sample attributes the stall outside our slice")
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

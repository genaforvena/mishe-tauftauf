#!/usr/bin/env python3
"""Detector: the root filesystem completes a create+fsync probe promptly.

The containment guard's own filesystem probe (/var/tmp) was moved to a second
drive on 2026-10-31 because the root drive's fsync stalls (up to 10 s, probe
A/B in operator/dual-probe.jsonl) tripped the whole plant eleven times in 17
hours. Moving the probe stopped the trips; it must not also stop anyone seeing
the stalls. SITE/operator/dual_probe.py keeps probing a root-filesystem
directory every second. It appends every probe to /dev/shm/dual-probe.jsonl (its
full history) and mirrors only the last hour into SITE/operator/dual-probe.jsonl
(the mirror trims each minute so it does not put a truncate-and-rewrite flush on
the root drive).

This check reads this plant's root records from both logs and deduplicates the
overlap. The tmpfs log supplies the full recurrence history while it is alive.
The durable mirror still supplies recent evidence if the tmpfs log is gone.

Each stall line carries the stalled probe's io_psi (PSI io 'some' avg10): the
share of the prior 10 s during which some task was stalled on I/O. A near-zero
value means nothing was I/O-contended at the stall, which points away from a
write storm; a high value only says the machine *was* I/O-contended and cannot
by itself separate a local write storm from a device latency cliff, since a
blocked task raises the same counter either way.

A stall line also carries mem_psi (PSI memory 'some' avg10) once the recorder
samples it. A high mem_psi beside a high io_psi points at reclaim — the page
cache being charged and swept (2026-11-16: site-home reads charging the plants
slice) — rather than a plain write storm, so the two pressures together narrow
the cause that io_psi alone could not.

With two or more stalls in the window the verdict also carries the peak io_psi
and peak mem_psi across all of them, not just the longest stall's own readings.
The worst-by-duration cliff need not be the most contended or the one carrying
a reclaim signature; the peak keeps that distinction visible in the signal.

The same diagnostics are carried on the quiet (GREEN) line when the last 24 h
holds a recurrence: worst duration, peak pressures and the number of distinct
bursts. That is the state a reader sees almost all the time; a pressure spike
that would change disposition must not be visible only while the signal is RED.

Exit status:
  0  the probe is fresh and no root probe in the window reached STALL_S
  2  a root-filesystem probe took STALL_S or longer inside the window
  3  undecidable: the logs are missing, stale, or hold no root probes
"""
from __future__ import annotations

BURST_GAP_S = 120.0
"""Episodes separated by at least this much quiet are separate bursts of stalls.

A window can hold several distinct bursts. While the signal stays RED through
all of them, a total count alone cannot tell a responder that stalls recurred
after a quiet gap, and a second RED is not a new edge that wakes one. Naming
the bursts in the refreshed cause keeps that recurrence visible without
changing the signal value, its thresholds or its window.
"""

import argparse
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
import json
import os
from operator import itemgetter
import statistics
import sys
import time
from pathlib import Path

WINDOW_S = 900.0
RECURRENCE_S = 86400.0
STALE_S = 300.0
STALL_S = 5.0
BAND_S = 0.3
"""Slow root probes below STALL_S are shown on the quiet line, never a verdict by themselves."""
TARGET = "root"
EPISODE_CLUSTER_S = 2.0
"""Stall records closer than this are one host-wide cliff seen by several plants' probes.

Each plant runs its own dual_probe.py into the shared /dev/shm log, so a single
root-drive latency cliff yields one stall record per plant within milliseconds.
Counting those as separate stalls overstates the number of events and misattributes
one cliff as several. The probe interval is 1 s; 2 s keeps distinct (10 s-apart)
stalls separate while collapsing same-instant multi-probe reports."""
LIVE_LOG = "/dev/shm/dual-probe.jsonl"
"""The probe's full, volatile log (tmpfs). Read with the durable mirror, never alone."""


def psi_suffix(record: dict) -> str:
    """The stalled probe's own pressure readings, when the recorder carried them.

    dual_probe.py samples PSI io and memory 'some avg10' at the moment of a slow
    probe, so a stall line shows how contended the machine was there. Near-zero
    io_psi means no other task was I/O-blocked (points away from a write storm);
    a high io_psi is expected both from a local write storm and from a device
    latency cliff. A high mem_psi beside it points at reclaim, which io_psi alone
    could not separate. Either field may be absent on records written before it
    existed, so each is rendered only when present.
    """
    parts = []
    io = record.get("psi_io")
    if isinstance(io, (int, float)):
        parts.append(f"io_psi {io:.2f}")
    mem = record.get("psi_mem")
    if isinstance(mem, (int, float)):
        parts.append(f"mem_psi {mem:.2f}")
    return ", " + ", ".join(parts) if parts else ""

WRITER_ATTRIBUTION_S = 120.0
"""How far back from the newest stall the per-unit writer totals reach.

The probe records per-unit root-device write deltas only on the rows it marks slow, and
those rows sit at every 1 s probe, so one stall row shows one interval: on 2026-12-10 the
16.6 s cliff's row named a 267.9 MB write by rust-plan while most of the burst's other
slow rows each named 50-215 MB by the same unit. Summing the rows in the window names the
writer that spans the stall instead of whichever interval the worst probe happened to see.
"""


def writer_coverage(rows: list[dict]) -> tuple[int, float | None]:
    """(rows carrying root_write_top, seconds their intervals span).

    The probe records write deltas only on slow rows, so a quiet window has no
    writer rows at all and a burst window's slow rows cover only the burst.
    Naming the coverage keeps a sampled total from reading as a complete
    120 s total. Each carried row's delta covers since the previous probe
    (~1 s normally, the stall's own duration after a long probe); consecutive
    carried rows within 10 s are one covered stretch, and a wider gap starts
    a new stretch of 1 s, so sparse rows do not claim the gaps between them.
    """
    ats = sorted(r["at"] for r in rows if isinstance(r.get("root_write_top"), list))
    if not ats:
        return 0, None
    covered = 1.0
    for prev, at in zip(ats, ats[1:]):
        gap = at - prev
        covered += gap if gap <= 10 else 1.0
    return len(ats), covered
BASELINE_MINUTES_S = 7200.0
"""How far back from the newest stall the quiet-minute write baseline reaches.

dual_probe.py records ``root_write_baseline`` on every root minute row since
2026-12-13 06:02Z: each unit's root-device bytes over that minute. The
slow-row ``root_write_top`` totals name a candidate, but without a baseline
a few hundred MB reads as exceptional when a wake writes that in a quiet
minute too (2026-12-13 07:37Z: rust-plan 316 MB in the 11.81 s stall minute;
its own minute median over the prior 2 h was far lower, while genome wrote
166 MB in a quiet minute at 07:19Z). Two hours of minutes is the comparison
the reader needs; it is context, never a verdict.
"""
BASELINE_MIN_ROWS = 3
"""Fewer minute rows than this cannot support a median; the suffix is omitted."""


def minute_write_baseline_suffix(seen: list[dict], end: float, unit: str) -> str:
    """The named unit's minute-write rate over the prior two hours, when measured.

    Returns text without a leading separator, or "" when fewer than
    BASELINE_MIN_ROWS minute rows in [end - BASELINE_MINUTES_S, end] carry a
    baseline naming ``unit`` (the probe's baseline recording began
    2026-12-13; older logs and non-recording probes stay silent, never zero).
    """
    rates: list[float] = []
    for row in seen:
        if row.get("event") != "minute" or not (end - BASELINE_MINUTES_S <= row["at"] <= end):
            continue
        baseline = row.get("root_write_baseline")
        window = row.get("root_write_window_s")
        if not isinstance(baseline, list) or not isinstance(window, (int, float)) or window <= 0:
            continue
        for item in baseline:
            if (isinstance(item, list) and len(item) == 2 and item[0] == unit
                    and isinstance(item[1], (int, float)) and item[1] >= 0):
                rates.append(item[1] / window / 1e6)
                break
    if len(rates) < BASELINE_MIN_ROWS:
        return ""
    rates.sort()
    median = statistics.median(rates)
    return (f"{unit} minute-write baseline (prior 2 h, n={len(rates)}): "
            f"median {median:.2f} MB/s, max {rates[-1]:.2f}")

CWD_TOP_N = 2


def writer_cwds(rows: list[dict]) -> list[tuple[str, float]]:
    """(working directory, bytes) of the busiest unit's writers across ``rows``, heaviest first.

    The probe records ``root_write_cwds`` on slow rows whose busiest unit had live
    processes that wrote. It is each process's ``/proc/<pid>/cwd``, NOT the path its
    writes landed on: a shell redirect ``> /tmp/x`` run from the repository reports the
    repository (2027-01-01 05:24Z: rust-plan wrote 291.8MB to /tmp/rp-tf.out with cwd
    /home/mesh-home/mishe-tauftauf, then deleted it; health read "from <repo>" as the
    destination and found nothing in the repo). The directory only names the landing
    path when the writer had chdir'd into it (2026-12-15: cwd /tmp/rp-h4). Rows written
    before the field existed carry none.
    """
    totals: dict[str, float] = {}
    for row in rows:
        for item in row.get("root_write_cwds") or []:
            if (isinstance(item, list) and len(item) == 2
                    and isinstance(item[0], str) and isinstance(item[1], (int, float))):
                totals[item[0]] = totals.get(item[0], 0) + item[1]
    return sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:CWD_TOP_N]


def cause_suffix(seen: list[dict], stalls: list[dict]) -> str:
    """Which units wrote to the root drive around the stalls, and how dirty it was there.

    dual_probe.py records on each root slow row the write bytes each plant unit added to
    the root device since the previous probe (``root_write_top``) and the host's Dirty and
    Writeback at that moment. The totals are summed over every slow row within
    WRITER_ATTRIBUTION_S before the newest stall, because a single interval is one sample
    of a burst; Dirty and Writeback are the newest row in that window that carries them. A named unit
    is a candidate, not proof: page cache can be written back long after the process that
    dirtied it. The busiest unit's rows also carry ``root_write_procs`` (pid, bytes), the
    processes inside it that wrote, and ``root_write_cwds`` (working directory, bytes), so a
    reader can name the engine or tool, not only the unit, and the path its writes landed on;
    pids are host-local and reused, so they are evidence for the hour's rows, not identity,
    while ``root_write_cwds`` is the writer's working directory, not its file destination: it
    tells a test tree in ``/tmp`` (root drive) from one under ``$TMPDIR`` on the spare drive
    only when the writer chdir'd there (2026-12-15: rust-plan wrote its 3.1 GB in
    ``/tmp/rp-h4``), not when a redirect from the repo wrote ``/tmp/rp-tf.out`` (2027-01-01).
    Rows written before these fields existed carry none, so each renders only when present.
    """
    end = max(r["at"] for r in stalls)
    rows = [r for r in seen if r.get("event") == "slow"
            and end - WRITER_ATTRIBUTION_S <= r["at"] <= end]
    totals: dict[str, float] = {}
    for row in rows:
        for item in row.get("root_write_top") or []:
            if (isinstance(item, list) and len(item) == 2
                    and isinstance(item[0], str) and isinstance(item[1], (int, float))):
                totals[item[0]] = totals.get(item[0], 0) + item[1]
    parts = []
    top = sorted((kv for kv in totals.items() if kv[1] > 0), key=lambda kv: (-kv[1], kv[0]))[:3]
    if top:
        named = ", ".join(f"{unit} {bytes_ / 1e6:.1f}MB" for unit, bytes_ in top)
        carried, in_unit = writer_coverage(rows)
        coverage = f" (slow rows {carried}/{len(rows)}" + (f", {in_unit:.0f}s of {WRITER_ATTRIBUTION_S:.0f}s covered)" if in_unit is not None else ")")
        parts.append(f"root writers over {WRITER_ATTRIBUTION_S:.0f}s {named}{coverage}")
        baseline = minute_write_baseline_suffix(seen, end, top[0][0])
        if baseline:
            parts.append(baseline)
    procs: dict[int, float] = {}
    for row in rows:
        for item in row.get("root_write_procs") or []:
            if (isinstance(item, list) and len(item) == 2
                    and isinstance(item[0], int) and isinstance(item[1], (int, float))):
                procs[item[0]] = procs.get(item[0], 0) + item[1]
    top_procs = sorted(procs.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    if top_procs:
        parts.append("by pid " + ", ".join(f"{pid} {b / 1e6:.1f}MB" for pid, b in top_procs))
    cwds = writer_cwds(rows)
    if cwds:
        parts.append("writers' cwd " + ", ".join(f"{path} {b / 1e6:.1f}MB" for path, b in cwds))
    for row in sorted(rows, key=lambda r: r["at"], reverse=True):
        dirty = row.get("dirty_kb")
        if isinstance(dirty, (int, float)):
            text = f"dirty {dirty / 1024:.1f}MB"
            writeback = row.get("writeback_kb")
            if isinstance(writeback, (int, float)):
                text += f" writeback {writeback / 1024:.1f}MB"
            parts.append(text)
            break
    return "; " + "; ".join(parts) if parts else ""


def timing_suffix(stalls: list[dict], episode_count: int, now: float) -> str:
    """How recent and how spread the stalls were — the lead time a reader can measure from the signal.

    The episode count alone cannot tell a fresh cliff that is still decaying from a burst spread
    over minutes, or how long ago the last stall was seen. Those two numbers are what decide
    whether a responder is early or late, so they belong in the reason rather than in a 25 MB
    probe log nobody reads at 03:00.
    """
    last = max(r["at"] for r in stalls)
    first = min(r["at"] for r in stalls)
    out = f"; most recent stall {now - last:.0f}s ago"
    if episode_count > 1:
        out += f"; bursts span {(last - first) / 60:.0f} min"
    return out


def peak_psi_suffix(stalls: list[dict]) -> str:
    """Highest pressure across every stall in the window, not only the longest one.

    The worst-by-duration stall can understate contention: in the 2026-11-20
    burst the 23.6 s cliff carried io_psi 57 while a 14.9 s cliff carried 93.
    A reclaim spike on a shorter stall is hidden the same way, so the burst-wide
    peak is what lets a reader separate device latency from reclaim in the
    signal alone. A single stall already renders its own pressure in psi_suffix.
    """
    if len(stalls) < 2:
        return ""
    ios = [r["psi_io"] for r in stalls if isinstance(r.get("psi_io"), (int, float))]
    mems = [r["psi_mem"] for r in stalls if isinstance(r.get("psi_mem"), (int, float))]
    parts = []
    if ios:
        parts.append(f"peak io_psi {max(ios):.2f}")
    if mems:
        parts.append(f"peak mem_psi {max(mems):.2f}")
    return "; " + ", ".join(parts) if parts else ""


def reclaim_counter_suffix(seen: list[dict], stalls: list[dict]) -> str:
    """Whether the plant slice's memory.high events ran during these stalls.

    dual_probe.py records the slice's cumulative ``memory.high`` event count beside
    each probe (``slice_mem_high``). Reclaim at memory.high is invisible in PSI when it
    is cheap, so a stall at mem_psi 0 can still be a reclaim sweep. The counter is
    cumulative, so the reading that matters is its rise across the stall span (the
    probe before the first stall to the last stall's own row), never one row's value.
    Absent counters (older rows, another plant's log) render nothing.
    """
    rows = sorted((r for r in seen if isinstance(r.get("slice_mem_high"), int)), key=lambda r: r["at"])
    if not rows or not stalls:
        return ""
    start = min(r["at"] for r in stalls)
    end = max(r["at"] for r in stalls)
    before = [r for r in rows if r["at"] < start]
    # The span end may fall between probe rows: the last counter at or before it is
    # the newest reading the probe took inside the stall, and a later row would add
    # reclaim that happened after it.
    during = [r for r in rows if r["at"] <= end]
    if not before or not during or during[-1] is before[-1]:
        return ""
    delta = during[-1]["slice_mem_high"] - before[-1]["slice_mem_high"]
    return f"; slice memory.high events across stalls: {delta}"


def episodes(stalls: list[dict]) -> list[list[dict]]:
    """Group stall records by time proximity; one cliff seen by N probes is one episode."""
    groups: list[list[dict]] = []
    for record in sorted(stalls, key=lambda r: r["at"]):
        if groups and record["at"] - groups[-1][-1]["at"] <= EPISODE_CLUSTER_S:
            groups[-1].append(record)
        else:
            groups.append([record])
    return groups


def bursts(eps: list[list[dict]]) -> list[list[list[dict]]]:
    """Split episodes on quiet gaps; a multi-probe cliff is still one episode."""
    groups: list[list[list[dict]]] = []
    for ep in eps:
        if groups and ep[0]["at"] - groups[-1][-1][-1]["at"] >= BURST_GAP_S:
            groups.append([ep])
        elif groups:
            groups[-1].append(ep)
        else:
            groups.append([ep])
    return groups


def burst_suffix(eps: list[list[dict]], *, with_newest: bool = True) -> str:
    """Name distinct bursts so recurrence inside one window is visible.

    RED also names the newest burst's time. The GREEN recurrence line already
    says how long ago the last stall was, so it asks without the stamp rather
    than print the same instant twice.
    """
    groups = bursts(eps)
    if len(groups) < 2:
        return ""
    out = f"; {len(groups)} separate bursts (gaps >= {BURST_GAP_S / 60:.0f} min)"
    if with_newest:
        newest = max(r["at"] for ep in groups[-1] for r in ep)
        stamp = datetime.fromtimestamp(newest, timezone.utc).strftime("%H:%M:%SZ")
        out += f", newest {stamp}"
    return out


SWAP_LEAD_S = 600.0
"""How far before the first stall the swap-out delta starts (2026-11-29: the 14:07-14:10 burst had no swap line)."""
SWAP_BRACKET_S = 20.0
"""Allow up to two 10-second sampling intervals outside either end of the stall span."""


def stall_span_swap(swaps: list[dict], start: float, end: float) -> tuple[str, str]:
    """Bound the global swap-out and swap-in counter deltas from first probe start through last completion.

    Both counters are named: over the retained probe history to 2026-12-10 the
    median stall had 71 pages/60 s of swap-in and 0 of swap-out (the 08:41Z and
    10:59Z cliffs had no swap-out at all), so a line that said only
    "swap-out: 0" read as "no swap" while the drive was serving swap-in reads.
    """
    measured = measure_span_swap(swaps, start, end)
    if isinstance(measured, str):
        return f"; swap across stalls: unmeasured ({measured})", ""
    out_pages, in_pages, seconds = measured
    return f"; swap across stalls: swap-out {out_pages:.0f} pages, swap-in {in_pages:.0f} pages over {seconds:.0f}s", ""


def measure_span_swap(swaps: list[dict], start: float, end: float) -> tuple[float, float, float] | str:
    """(swap-out pages, swap-in pages, seconds) across one span, or why it cannot be measured."""
    at = itemgetter("at")
    left = bisect_right(swaps, start, key=at) - 1
    right = bisect_left(swaps, end, key=at)
    if (left < 0 or right == len(swaps)
            or start - swaps[left]["at"] > SWAP_BRACKET_S
            or swaps[right]["at"] - end > SWAP_BRACKET_S):
        return "no nearby bracketing samples"
    span = swaps[left:right + 1]
    pages = []
    for key, label in (("pswpout", "swap-out"), ("pswpin", "swap-in")):
        # Older swap probes may lack pswpin, which has historically meant zero;
        # pswpout is required for this report and must not silently default to zero.
        if key == "pswpout" and any(not isinstance(row.get(key), (int, float)) for row in span):
            return f"{label} counter missing"
        if any(a.get(key, 0) > b.get(key, 0) for a, b in zip(span, span[1:])):
            return f"{label} counter reset"
        pages.append(span[-1].get(key, 0) - span[0].get(key, 0))
    return pages[0], pages[1], span[-1]["at"] - span[0]["at"]


def stall_span_swap_summed(swaps: list[dict], spans: list[tuple[float, float]]) -> str:
    """Sum the swap measurement over each span so one unbracketed edge cannot erase the rest.

    A single span from the first stall to the last is what the line used, and on
    2026-12-18 one guard io-probe receipt at 19:58Z, 302 s from the next swap sample,
    made the whole 8 h span read "unmeasured" although swap was sampled every 10 s
    (p90 gap 10 s) and most of the span was bracketed. Spans are merged when they
    overlap or share a swap sample, each is measured alone, and the line names how
    many were not; a counter reset anywhere still wins.
    """
    merged: list[list[float]] = []
    at = itemgetter("at")
    for start, end in sorted(spans):
        # Extend to a span's own bracketing samples so an overlapping span shares them.
        left = bisect_right(swaps, start, key=at) - 1
        right = bisect_left(swaps, end, key=at)
        lo = swaps[left]["at"] if left >= 0 and start - swaps[left]["at"] <= SWAP_BRACKET_S else start
        hi = swaps[right]["at"] if right < len(swaps) and swaps[right]["at"] - end <= SWAP_BRACKET_S else end
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    if merged:
        # A reset between two spans is still a reset: the summed total would silently
        # undercount the swap it dropped. Check monotonicity over all samples we read.
        used = [r for r in swaps if merged[0][0] <= r["at"] <= merged[-1][1]]
        if any(not isinstance(r.get("pswpout"), (int, float)) for r in used):
            return "; swap across stalls: unmeasured (swap-out counter missing)"
        for key, label in (("pswpout", "swap-out"), ("pswpin", "swap-in")):
            if any(a.get(key, 0) > b.get(key, 0) for a, b in zip(used, used[1:])):
                return f"; swap across stalls: unmeasured ({label} counter reset)"
    total_out = total_in = seconds = 0
    measured = unmeasured = 0
    for start, end in merged:
        result = measure_span_swap(swaps, start, end)
        if isinstance(result, str):
            if result != "no nearby bracketing samples":
                return f"; swap across stalls: unmeasured ({result})"
            unmeasured += 1
            continue
        out_pages, in_pages, span_s = result
        total_out += out_pages
        total_in += in_pages
        seconds += span_s
        measured += 1
    if not measured:
        return "; swap across stalls: unmeasured (no nearby bracketing samples)"
    note = f"; {unmeasured} of {len(merged)} stall span(s) unmeasured" if unmeasured else ""
    return (f"; swap across stalls: swap-out {total_out:.0f} pages, swap-in {total_in:.0f} pages "
            f"over {seconds:.0f}s{note}")


def swap_suffix(records: list[dict], stalls: list[dict], now: float) -> tuple[str, str]:
    """Return the nearby swap deltas and the longer swap-out lead-up for context."""
    swaps = sorted((r for r in records if r.get("event") == "swap"
                    and isinstance(r.get("at"), (int, float)) and r["at"] <= now),
                   key=lambda r: r["at"])
    first_start = min(r["at"] for r in stalls)
    nearby = stall_span_swap_summed(swaps, [(ep[0]["at"], max(r["at"] + r["total"] for r in ep))
                                            for ep in episodes(stalls)])
    lo = first_start - SWAP_LEAD_S
    hi = max(r["at"] for r in stalls)
    start = [r for r in swaps if r["at"] <= lo]
    end = [r for r in swaps if r["at"] <= hi]
    if not start or not end or end[-1]["at"] <= start[-1]["at"]:
        return nearby, "; lead-up swap-out: unmeasured (missing samples)"
    a, b = start[-1], end[-1]
    if not all(isinstance(row.get("pswpout"), (int, float)) for row in (a, b)):
        return nearby, "; lead-up swap-out: unmeasured (counter missing)"
    delta = b["pswpout"] - a["pswpout"]
    if delta < 0:
        return nearby, "; lead-up swap-out: unmeasured (counter reset)"

    # /proc/swaps Used is net occupancy in KiB. pswpout counts whole-host pages.
    device_deltas = {}
    for key in {*a, *b}:  # a swapfile activated inside the window exists only in the newest sample
        if key.startswith("swap_used:/"):
            a_val = a.get(key, 0)
            b_val = b.get(key, 0)
            if isinstance(a_val, (int, float)) and isinstance(b_val, (int, float)):
                d = b_val - a_val
                if d > 0:
                    device_deltas[key] = d

    span_min = (b["at"] - a["at"]) / 60
    context = f"; lead-up swap-out {delta:.0f} pages over {span_min:.0f} min up to newest probe start"
    if device_deltas:
        device, growth = max(device_deltas.items(), key=lambda item: (item[1], item[0]))
        context += f" (net swap use {device.removeprefix('swap_used:')} +{growth:.0f} KiB)"
    return nearby, context


def evaluate(records: list[dict], now: float) -> tuple[int, list[str]]:
    seen = [r for r in records if r.get("dir") == TARGET and isinstance(r.get("at"), (int, float))]
    if not seen:
        return 3, ["no root-filesystem probe records"]
    newest = max(r["at"] for r in seen)
    stalls = [r for r in seen if r.get("event") == "slow" and now - r["at"] <= WINDOW_S
              and (r.get("total") or 0) >= STALL_S]
    stale = now - newest > STALE_S
    # A stale log only makes the list incomplete toward the present; a stall already written is
    # still readable, so a stale read with one keeps RED instead of dropping to UNKNOWN. The
    # fsync block that delays the probe's next write is the same event this check watches.
    if stale and not stalls:
        return 3, [f"root probe log is stale: newest record {now - newest:.0f}s old (limit {STALE_S:.0f}s)"]
    stale_note = ""
    if stale:
        stale_note = (f"; probe log stale at this read: newest record {now - newest:.0f}s old "
                      f"(limit {STALE_S:.0f}s), so newer stalls may be missing")
    if stalls:
        worst = max(stalls, key=lambda r: r["total"])
        eps = episodes(stalls)
        if len(eps) < len(stalls):
            lead = (f"{len(eps)} root-filesystem stall episode(s) >= {STALL_S:.0f}s in "
                    f"{WINDOW_S:.0f}s ({len(stalls)} probe reports)")
        else:
            lead = (f"{len(stalls)} root-filesystem stall(s) >= {STALL_S:.0f}s in the last "
                    f"{WINDOW_S:.0f}s")
        nearby_swap, lead_up_swap = swap_suffix(records, stalls, now)
        return 2, [f"{lead}; worst {worst['total']:g}s (create {worst.get('create')}, fsync {worst.get('fsync')})"
                   f"{psi_suffix(worst)}{cause_suffix(seen, stalls)}{timing_suffix(stalls, len(eps), now)}{peak_psi_suffix(stalls)}"
                   f"{reclaim_counter_suffix(seen, stalls)}"
                   f"{nearby_swap}{burst_suffix(eps)}{lead_up_swap}{stale_note}"]
    recurrence = [r for r in seen if r.get("event") == "slow" and now - r["at"] <= RECURRENCE_S
                  and (r.get("total") or 0) >= STALL_S]
    line = f"root probe fresh ({now - newest:.0f}s) with no stall >= {STALL_S:.0f}s in {WINDOW_S:.0f}s"
    if recurrence:
        last = max(r["at"] for r in recurrence)
        eps = episodes(recurrence)
        count = (f"{len(eps)} stall(s)" if len(eps) == len(recurrence)
                 else f"{len(eps)} stall episode(s) from {len(recurrence)} probe reports")
        worst_hist = max(recurrence, key=lambda r: r["total"])
        pressure = (peak_psi_suffix(recurrence) if len(recurrence) >= 2
                    else psi_suffix(worst_hist))
        line += (f"; recurrence: {count} >= {STALL_S:.0f}s in the last "
                 f"{RECURRENCE_S / 3600:.0f} h, worst {worst_hist['total']:g}s"
                 f"{pressure}"
                 f"{burst_suffix(eps, with_newest=False)}"
                 f"{recurrence_writer_suffix(seen, now)}"
                 f", most recent {(now - last) / 60:.0f} min ago")
    return 0, [line + sub_threshold_band_suffix(seen, now) + rising_rate_suffix(seen, now)]


def recurrence_writer_suffix(seen: list[dict], now: float) -> str:
    """Top root-device writers over the 24 h recurrence, on the quiet line.

    The GREEN line is the state a reader sees almost all the time, and it said
    "204 stall(s) in 24 h" with no owner: naming writers only on RED hides them
    whenever the 900 s window happens to be quiet, which is most of the time.
    On 2026-12-11 07:31Z the 24 h totals were field-review 23.8 GB over 151
    slow rows and rust-plan 8.5 GB over 53, while the signal read GREEN. Same
    window and summing as cause_suffix, so the two lines never disagree about
    method; a unit named here is a candidate, not proof (page cache is written
    back after the process that dirtied it is gone).
    """
    rows = [r for r in seen if r.get("event") == "slow" and now - r["at"] <= RECURRENCE_S]
    totals: dict[str, float] = {}
    for row in rows:
        for item in row.get("root_write_top") or []:
            if (isinstance(item, list) and len(item) == 2
                    and isinstance(item[0], str) and isinstance(item[1], (int, float))):
                totals[item[0]] = totals.get(item[0], 0) + item[1]
    top = sorted((kv for kv in totals.items() if kv[1] > 0), key=lambda kv: (-kv[1], kv[0]))[:3]
    if not top:
        return ""
    return "; root writers over 24 h " + ", ".join(f"{unit} {bytes_ / 1e9:.1f}GB" for unit, bytes_ in top)


def sub_threshold_band_suffix(seen: list[dict], now: float) -> str:
    """Show the slow-but-under-STALL_S band on the quiet line, so it is visible without moving RED.

    On 2026-11-22 the last 24 h held 263 root fsyncs of 0.3 to 5 s against 8 at or above 5 s:
    the RED threshold alone hid almost every slow write. This names the band (distinct probe
    seconds, since several plants' probes report the same instant) without changing any verdict.
    """
    band = [r for r in seen if r.get("event") == "slow" and now - r["at"] <= RECURRENCE_S
            and BAND_S <= (r.get("total") or 0) < STALL_S]
    if not band:
        return ""
    worst = max(band, key=lambda r: r["total"])
    last = max(r["at"] for r in band)
    seconds = len({int(r["at"]) for r in band})
    return (f"; sub-threshold band {BAND_S:g}-{STALL_S:g} s: {seconds} probe-second(s) in "
            f"{RECURRENCE_S / 3600:.0f} h (worst {worst['total']:.2f}s, most recent "
            f"{(now - last) / 60:.0f} min ago)")


RATE_WINDOW_S = 1800.0
RATE_BASELINE_WINDOWS = 12
RATE_MIN_S = 1.0
RATE_CLUSTER_S = 0.5
"""Probes closer than this are one probe-second. The probe interval is 1 s, so distinct
probe-seconds sit about 1 s apart and must NOT merge; a cliff seen by two probe processes
lands within milliseconds. 1.5 s merged 1.0-1.49 s neighbours and halved the sustained-rate count
(review finding on cf86f3fa, 2026-12-08)."""



def rising_rate_suffix(seen: list[dict], now: float) -> str:
    """Quiet-line rate of root probes >= RATE_MIN_S per 30 min, against the 6 h median.

    2026-11-24: the single-stall RED fired on one 6.0 s probe while the rate of 1 s+ probes had
    already jumped to 13 per 30 min for two windows, against a median of 2 over the prior 6 h.
    A rise like that is the lead the 5 s verdict cannot give. This names it on the quiet line
    and does not move the verdict; promoting it to RED is a separate decision.
    """
    recent, baseline, any_slow = rate_counts(seen, now)
    if recent == 0 and not any_slow:
        return ""
    trend = "rising" if is_rising(recent, baseline) else "not rising"
    return (f"; probes >= {RATE_MIN_S:g} s: {recent} in the last {RATE_WINDOW_S / 60:.0f} min "
            f"vs 6 h median {baseline:g} per {RATE_WINDOW_S / 60:.0f} min ({trend})")


def rate_counts(seen: list[dict], now: float) -> tuple[int, float, bool]:
    """(probe-seconds >= RATE_MIN_S in the last RATE_WINDOW_S, their 6 h median, any such probe at all).

    A probe-second is one second in which some probe was slow, not one record: the
    probes run at a 1 s interval, so records closer than RATE_CLUSTER_S (0.5 s) are the same
    second seen twice (two probe processes, a restart overlap, a legacy untagged row
    beside a tagged one); records 1 s apart are distinct probe-seconds. Counting records made a single 8 s cliff into 2, and
    /dev/shm/dual-probe.jsonl holds 55 such near-duplicate pairs.

    A cluster that straddles a window boundary is one probe-second and is counted in the
    window holding its latest record: deduplicating by the earliest record dropped a fresh
    duplicate beside an older one, so the newest window read one low and the older window
    one high. The windows are cut first, then each window's records are deduplicated.
    """
    times = sorted(r["at"] for r in seen if r.get("event") == "slow" and (r.get("total") or 0) >= RATE_MIN_S
                   and now - r["at"] < RATE_WINDOW_S * (RATE_BASELINE_WINDOWS + 1))
    clusters: list[float] = []
    for at in times:
        if clusters and at - clusters[-1] < RATE_CLUSTER_S:
            clusters[-1] = at
        else:
            clusters.append(at)
    def count(i: int) -> int:
        lo, hi = RATE_WINDOW_S * i, RATE_WINDOW_S * (i + 1)
        return sum(1 for t in clusters if lo <= now - t < hi)
    baseline = statistics.median(count(i) for i in range(1, RATE_BASELINE_WINDOWS + 1))
    return count(0), baseline, bool(clusters)


def is_rising(recent: int, baseline: float) -> bool:
    return recent >= RATE_FACTOR * max(baseline, 1) and recent >= RATE_MIN_COUNT

RATE_FACTOR = 2
"""How far above the 6 h median a window must be to read as rising."""

RATE_MIN_COUNT = 5
"""Fewest probe-seconds in a window that may read as rising, whatever its baseline.

A quiet 6 h median reads 1 (one probe-second in a window), so 2 * max(baseline, 1) is
already 2 there: without this floor a single busy window reads as a rise. The band's
backtest (root-fs-band.py's header) measured its 1.90 lift on fires of >= 5; below that
nothing says a cliff follows.
"""


def load_many(paths: list[Path], *, source: str, targets: tuple[str, ...]) -> list[dict]:
    """Stream local and legacy reports once for several probe directories.

    Reading and parsing the shared probe log once per directory cost the
    /var/tmp check three passes over a 40 MB log and pushed it past its 60 s
    producer timeout on 2026-12-21.
    """
    wanted = set(targets)
    keep_swap = TARGET in wanted
    records: dict[tuple[float, str, str | None], dict] = {}
    for path in paths:
        file_records: dict[tuple[float, str, str | None], dict] = {}
        try:
            with path.open("rb") as stream:
                for line in stream:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(record, dict):
                        continue
                    directory = record.get("dir")
                    event = record.get("event")
                    # Swap samples carry no dir tag; keep them so a RED can say whether swap-out drove it.
                    if directory not in wanted and not (keep_swap and event == "swap"):
                        continue
                    # Rows with no source tag come from a dual_probe.py that predates the tag
                    # (2026-11-29: 22 of 38 root cliffs >= 5 s in 24 h were untagged, and the
                    # filter dropped them). They time the same root device, so they count.
                    # Rows tagged with another home are still another plant's and stay out.
                    writer = record.get("source")
                    if writer not in (None, source):
                        continue
                    at = record.get("at")
                    if isinstance(at, (int, float)) and isinstance(event, str):
                        # Different writers can report the same millisecond and event, and the
                        # probe times more than one directory in one log: a scratch slow row
                        # must never overwrite a /var/tmp stall at the same stamp.
                        file_records[at, event, writer, directory] = record
        except OSError:
            continue
        records.update(file_records)
    return list(records.values())


def load(paths: list[Path], *, source: str, target: str = TARGET) -> list[dict]:
    """Stream local and legacy reports for one probe directory, deduplicating mirror copies."""
    return load_many(paths, source=source, targets=(target,))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    parser.add_argument("--live-log", default=LIVE_LOG,
                        help="the probe's full-history log; read together with the durable mirror")
    args = parser.parse_args(argv)
    paths = [Path(args.live_log), Path(args.home) / "operator" / "dual-probe.jsonl"]
    records = load(paths, source=os.path.realpath(args.home))
    if not records:
        print(f"UNKNOWN: no readable local root probe records among {', '.join(str(p) for p in paths)}")
        return 3
    code, lines = evaluate(records, time.time())
    print({0: "OK", 2: "FAIL", 3: "UNKNOWN"}[code] + ": " + "; ".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Detector: the root drive's sub-threshold band is rising (lead signal for root-fs-stall).

root-fs-stall goes RED only on a probe >= 5 s. A 2026-11-29 backtest over 9.31 days, using
this check's reader and the same >= 1 s rate rule, measured a cliff in the next hour on
45.7% of rising minutes versus a 24.0% base rate (3121 minutes, lift 1.90). Where a cliff
episode was preceded by a rise, the median lead was 33 min. It is a partial lead, not a
cliff detector: 14 of 68 cliff episodes had no rising minute in the prior hour, so
root-fs-stall stays the RED for the cliff. This detector promotes the rise to its own
verdict instead of leaving it on a quiet line. Earlier backtests that used the per-minute
`slow` summary counted probes >= 0.3 s, not >= 1 s, and understated the lead.
Its line also names the worst 1 s+ fsync in the window with its age and the newest one's age, so a
reader can tell whether the worst stall is old while the band still rises on later, smaller probes.
The line also names the plant units that wrote the root device across those probes, from the
probes' own write attribution, so a rising band can be read against who was writing: the
2026-12-11 03:2xZ episode had mishe-wake@pub.service as the top writer on all 12 probe-seconds.
The line also names swap-out and swap-in across the window from the probe's own swap
samples, so a rising band during paging can be told from one on a dirty inode.
The line also names the plant slice subtree's memory.high reclaim across the window, from the
probes' own memory.events counter, with its rate: the counter is hierarchical, so it names
descendant throttle, not the slice reaching its cap. It also names live units under the slice
that sit near their own memory.high, with their local high count, because those are the
reclaim's owner: 2026-12-09 a wake unit sat at its 1.5 GiB high while every other leaf read 0.
It also names the slice's own swap cap when nearly spent, from memory.swap.max and
memory.swap.current: the leaf rows read each leaf's memory.high, but a leaf's swap.max can
read max while the slice above it caps the subtree (2026-12-13 08:15Z: 227MiB of 256MiB slice
swap used while every live wake leaf read max and steward sat at its 1536MiB high).
The pressure medians are host-wide PSI, so a neighbour's reclaim appears in them too.
It reads the same probe logs as root-fs-stall and uses the same rate rule
(rate_counts / is_rising there): RED when probes >= 1 s in the last 30 min are at least
twice the 6 h median and at least 5, and the newest such probe is within
LIVE_SHARE_S (600 s). A count still inside the window whose newest probe is
older than that reads GREEN ("was rising but is no longer live"): on
2026-12-14 a replay of the day's log showed 51% of rising minutes had their
newest probe >10 min old, so RED persisted up to ~28 min after a burst ended
and scheduled wakes for a finished event (22:13Z RED, newest probe 16 min
old, 0 in the last 10 min; GREEN three minutes later as the count decayed).
It is stateless: each run decides from the window.

Exit status:
  0  the band is not rising, or was rising but no live probe remains
  2  the band is rising and live (>= 2x its 6 h median, >= 5 probe-seconds in 30 min,
     newest >= 1 s probe within LIVE_SHARE_S)
  3  undecidable: no readable root probe log, or a stale one
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import time
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("root_fs_stall", Path(__file__).parent / "root-fs-stall.py")
stall = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(stall)


LIVE_SHARE_S = 600.0
"""How recent a probe-second must be to count as live on the episode line."""


def band_detail(seen: list[dict], now: float) -> str:
    """Worst and newest 1 s+ root fsync inside the rate window, each with its age.

    Also names how many separate episodes make the count and how many sit in the last 10 min,
    so a reader can tell a broad rise from one long cliff counted several times and a stale
    count from a live one: sustained multi-second fsyncs on one dirty inode produce
    consecutive 1 s+ probe-seconds with no quiet second between them.

    The live share is counted because the count alone aged badly. 2026-12-14 05:11Z read
    "24 in the last 30 min ... most recent 23 min ago; 24 episode(s), longest 1 probe-second(s)"
    and turned observer-checks RED; the retained log's 30-60 min window held 30 root
    probe-seconds and the 0-30 min window 0, so the whole count was one 37-minute-old burst
    still inside the window, and the next run 11 min later read 0 (GREEN). Without it a reader
    cannot tell that shape from a rise still arriving.

    And whether a full ``stall.STALL_S`` stall is in the same window: replayed over the
    46.8 h in /dev/shm/dual-probe.jsonl (2026-12-10), only 2 of 12 stall episodes were
    preceded by a band fire, while 31 of 52 fires sat in the 30 min after one. A rising
    count alone therefore reads mostly as a broad rise or a recovery, not a lead; the
    coexistence clause lets a reader see which this is without changing the verdict.
    """

    slow = [r for r in seen if r.get("event") == "slow"
            and isinstance(r.get("total"), (int, float)) and r["total"] >= stall.RATE_MIN_S
            and now - r["at"] < stall.RATE_WINDOW_S]
    if not slow:
        return ""
    worst = max(slow, key=lambda r: r["total"])
    last = max(slow, key=lambda r: r["at"])
    eps = stall.episodes(slow)
    live = sum(1 for r in slow if now - r["at"] < LIVE_SHARE_S)
    episodes = (f"; {len(eps)} episode(s) ({live} in the last {LIVE_SHARE_S / 60:.0f} min), "
                f"longest {max(len(ep) for ep in eps)} probe-second(s)"
                if len(eps) < len(slow) or len(eps) > 1 else "")
    full = sum(1 for r in slow if r["total"] >= stall.STALL_S)
    full_note = (f"; includes {full} probe(s) >= {stall.STALL_S:g} s"
                 if full else f"; no probe >= {stall.STALL_S:g} s in the window")
    return (f"; worst {worst['total']:.2f}s ({(now - worst['at']) / 60:.0f} min ago), "
            f"most recent {(now - last['at']) / 60:.0f} min ago{episodes}{full_note}")




WRITER_TOP_N = 3


def writer_detail(seen: list[dict], now: float) -> str:
    """Which plant units wrote root device bytes across the 1 s+ probes in the window.

    Each slow row carries ``root_write_top`` (unit, bytes added since the previous probe)
    when the probe could read the slice's io.stat; rows written before that field
    existed carry none.  The window's rows are summed because one probe interval is one
    sample of a burst.  A named unit is a candidate, not proof: page cache can be
    written back long after the process that dirtied it.  When some rows carry the
    field and others do not, the attributed row count is printed with the total, so a
    partial reading is not read as a complete one; no row carrying it is unmeasured,
    not zero.
    The rows also carry the busiest unit's writers' working directories
    (``root_write_cwds``). That is the process cwd, not the write destination: a redirect
    to /tmp from the repository reports the repository (2027-01-01). Only a writer that
    chdir'd into /tmp showed /tmp here (2026-12-15); ``/tmp`` is on the root drive while
    ``$TMPDIR`` is the spare drive.
    """
    slow = [r for r in seen if r.get("event") == "slow"
            and isinstance(r.get("total"), (int, float)) and r["total"] >= stall.RATE_MIN_S
            and now - r["at"] < stall.RATE_WINDOW_S]
    totals: dict[str, float] = {}
    carried = 0
    for row in slow:
        items = row.get("root_write_top")
        if not isinstance(items, list):
            continue
        carried += 1
        for item in items:
            if (isinstance(item, list) and len(item) == 2
                    and isinstance(item[0], str) and isinstance(item[1], (int, float))):
                totals[item[0]] = totals.get(item[0], 0) + item[1]
    top = sorted((kv for kv in totals.items() if kv[1] > 0), key=lambda kv: (-kv[1], kv[0]))[:WRITER_TOP_N]
    if not top:
        return "; root writers: unmeasured (no probe carried a write attribution)"
    named = ", ".join(f"{unit} {bytes_ / 1e6:.1f}MB" for unit, bytes_ in top)
    partial = f" (from {carried} of {len(slow)} probes)" if carried < len(slow) else ""
    baseline = stall.minute_write_baseline_suffix(seen, now, top[0][0])
    suffix = f"; {baseline}" if baseline else ""
    cwds = stall.writer_cwds(slow)
    where = "; writers' cwd " + ", ".join(f"{path} {b / 1e6:.1f}MB" for path, b in cwds) if cwds else ""
    return f"; root writers across probes: {named}{partial}{suffix}{where}"

RISE_NEAR_S = 600.0
"""A full stall this close to the newest sub-threshold probe is named as nearby, nothing more."""


def rise_side_detail(seen: list[dict], now: float) -> str:
    """Where the newest sub-threshold probe sits relative to the last full stall.

    2026-12-10: the band replayed RED at 19:10Z with no probe >= 5 s in 30 min, 84 min after a
    26-minute sustained cliff (15:31-15:57Z, ~160 probe-seconds, fsyncs completing at 10 s and
    20 s, field-review writing 24 GB), and was RED at 15:28Z before that cliff began. A count
    and a median read the same in both cases. The line states the two facts and their order;
    it does not call the rise a recovery or a lead, because a fresh rise after an old cliff
    would carry the same numbers as a decay, and the verdict does not change either way.
    Replayed against the next 30 min (2026-12-10, 64.6 h, 18 full-stall bursts): the side did
    not separate them. Fires where a full stall was already in the window were followed by
    another within 30 min 1 of 2 times; the near case (band within 10 min after a stall) 1 of
    5; the far case 2 of 10. The base rate after any full stall in the last 30 min is 27%
    (4 of 15 half-hour samples) against 9% otherwise, and only 4 of 18 stalls had a band
    fire in the 30 min before. So the note is context for a reader, not evidence of a lead;
    it stays because it is cheap and honest, and a claimed lead would need a different
    measurement.

    2026-12-13 re-measurement over the 50.2 h retained in /dev/shm/dual-probe.jsonl, minute by
    minute with this reader and a 1-minute cliff definition (a root probe >= 5 s): the rising
    verdict predicts a cliff in the next 30 min on 28.9% of fires against a 16.0% base rate
    (lift 1.81), and in the next hour 37.6% against 28.2% (lift 1.33); it caught 22 of 29
    cliffs in the prior hour. Raising the floor to 8 or 12 probe-seconds lifts the next-hour
    rate to 0.44-0.50 but drops recall to about half. A rise with no full stall in the prior
    30 min predicts a next-hour cliff at 26.7%, the base rate, while one after a stall predicts
    44.9%: the count is largely one cliff and its aftermath, so the 30 min horizon is the
    honest lead and the floor stays 5.

    A full stall is itself a >= 1 s probe, so it is excluded from the sub-threshold set; the
    lead test caught that the first version could never reach its lead branch.
    """
    full = [r for r in seen if r.get("event") == "slow" and (r.get("total") or 0) >= stall.STALL_S]
    band = [r for r in seen if r.get("event") == "slow"
            and isinstance(r.get("total"), (int, float))
            and stall.RATE_MIN_S <= r["total"] < stall.STALL_S
            and now - r["at"] < stall.RATE_WINDOW_S]
    if not full or not band:
        return ""
    last_band = max(r["at"] for r in band)
    last_full = max(r["at"] for r in full)
    if last_full > last_band:
        return f"; a full stall {(last_full - last_band) / 60:.0f} min after the newest sub-threshold probe"
    age = (last_band - last_full) / 60
    near = " (within the same window)" if age <= RISE_NEAR_S / 60 else ""
    return f"; newest sub-threshold probe {age:.0f} min after the last full stall{near}"


VMSTAT_KEYS = ("pgscan_direct", "pgsteal_direct", "pgscan_kswapd", "pgsteal_kswapd",
               "pgmajfault", "workingset_refault_anon", "workingset_refault_file")
"""Whole-machine reclaim counters read from the probe's swap samples. A missing key is UNKNOWN."""


def _vmstat_delta(a: dict, b: dict) -> dict:
    """Per-key b - a over the keys both samples carry; a key either lacks or that went backwards is left out."""
    out = {}
    for key in VMSTAT_KEYS:
        x, y = a.get(key), b.get(key)
        if isinstance(x, int) and isinstance(y, int) and y >= x:
            out[key] = y - x
    return out


def reclaim_swap_detail(records: list[dict], now: float) -> str:
    """Whole-machine reclaim and refault counters across the band window, from the swap samples.

    2026-12-11: over 24 h the 233 root stalls >= 5 s carried a median 3.6 pages/s of swap-in
    in the 30 s before them, so swap volume alone could not explain the band. The kernel's
    pgscan/pgsteal (direct and kswapd), pgmajfault and workingset_refault counters separate
    reclaim thrashing from a dirty inode without a new probe field: the swap sample already
    runs every 10 s. Direct reclaim is the one that blocks on a dirty page; kswapd is
    background. Refaults say the reclaimed pages were needed again, which is thrashing.
    Uses the same 20 s bracket as the swap delta, and prints the span: a long one is coarse.
    Unmeasured when no sample brackets the window, or when the samples carry no counter
    (older probe rows): a missing reading is never zero.
    """
    # Another plant's probe on this host writes counter-less swap rows (only pswpin/pswpout)
    # every 10 s, interleaved with ours: either bracket row may be one of those. Prefer the
    # newest counted row at each end; when none does, the old messages still say why.
    swaps = sorted((r for r in records if r.get("event") == "swap"
                    and isinstance(r.get("at"), (int, float))), key=lambda r: r["at"])
    lo, hi = now - stall.RATE_WINDOW_S, now
    left_all = [r for r in swaps if r["at"] <= lo]
    counted_left = [r for r in left_all if any(k in r for k in VMSTAT_KEYS)]
    left = counted_left if counted_left else left_all
    right = [r for r in swaps if r["at"] <= hi]
    # The freshness limit is the right-edge invariant of the *reading*: a counter-less row
    # (another plant's probe) may be the newest row, but it cannot stand in for a stale
    # counted sample. Choose the counted row first, then test its age.
    counted = [r for r in right if any(k in r for k in VMSTAT_KEYS)]
    newest = counted[-1] if counted else (right[-1] if right else None)
    if not left_all or newest is None or left[-1]["at"] < lo - stall.SWAP_BRACKET_S \
            or now - newest["at"] > RECLAIM_RIGHT_BRACKET_S:
        return "; reclaim across band: unmeasured (no bracketing samples)"
    if not any(k in left[-1] or k in newest for k in VMSTAT_KEYS):
        return "; reclaim across band: unmeasured (samples carry no vmstat counters)"
    d = _vmstat_delta(left[-1], newest)
    if not d:
        # 2026-12-11: right after the probe gained these counters, the bracketing sample is
        # an older row with none; that is a missing baseline, not a kernel counter reset.
        if not any(k in left[-1] for k in VMSTAT_KEYS):
            return "; reclaim across band: unmeasured (no vmstat baseline in the bracketing sample)"
        return "; reclaim across band: unmeasured (counter reset)"
    span = newest["at"] - left[-1]["at"]
    labels = (("pgscan_direct", "direct scan"), ("pgsteal_direct", "direct steal"),
              ("pgscan_kswapd", "kswapd scan"), ("pgsteal_kswapd", "kswapd steal"),
              ("workingset_refault_anon", "refault anon"), ("workingset_refault_file", "refault file"),
              ("pgmajfault", "major faults"))
    parts = [f"{label} {d[key]}" for key, label in labels if key in d]
    missing = [k for k in VMSTAT_KEYS if k not in d]
    tail = f", {len(missing)} counter(s) unknown" if missing else ""
    return f"; reclaim across {span:.0f}s (pages): " + ", ".join(parts) + tail


RECLAIM_RIGHT_BRACKET_S = 300.0
"""How old the newest sample at the window's right end may be before the reclaim delta is unmeasured.

2026-12-12: swap samples are written only on slow probes (median gap 16 s, p90 297 s over
the retained log), not every 10 s, so in a quiet minute the newest counted row is often
two minutes old while the band window itself is complete and both counters are present.
Reusing the 20 s swap bracket there printed "unmeasured (no bracketing samples)" for whole
wakes. The left end keeps ``stall.SWAP_BRACKET_S``: the window's start is a fixed instant,
and a far sample there would average a burst away. The printed span keeps the two
samples' distance visible.
"""
RECLAIM_AT_PROBES_WIN_S = 30.0
"""How far before a band probe the swap samples are read for its reclaim rate."""


def reclaim_at_probes_detail(records: list[dict], now: float) -> str:
    """Direct-reclaim rate at each 1 s+ probe: the pages/s the allocator was blocked reclaiming.

    2026-12-11: the band line carried the reclaim total across the whole window, which cannot
    say whether reclaim caused the probes or ran alongside them. Correlated by hand over 72 min
    of new-schema log, 7 direct-reclaim bursts (up to 68k pages/s) had no probe >= 1 s within
    30 s while every probe >= 1 s sat in a quiet reclaim window; that is one window, so the
    check now prints the median and max at the probes and a reader compares probe and burst
    counts instead of trusting a single correlation. Unmeasured when no probe is bracketed by
    two swap samples carrying the counter: a missing reading is never zero.
    """
    swaps = sorted((r for r in records if r.get("event") == "swap"
                    and isinstance(r.get("at"), (int, float))
                    and isinstance(r.get("pgscan_direct"), int)), key=lambda r: r["at"])
    probes = sorted((r for r in records if r.get("dir") == stall.TARGET
                     and r.get("event") == "slow" and isinstance(r.get("at"), (int, float))
                     and (r.get("total") or 0) >= stall.RATE_MIN_S
                     and now - stall.RATE_WINDOW_S <= r["at"] <= now), key=lambda r: r["at"])
    if not probes:
        return "; reclaim at probes: no probe in the window"
    if not swaps:
        return "; reclaim at probes: unmeasured (no swap sample carries the direct-scan counter)"
    rates = []
    for probe in probes:
        left = [r for r in swaps if r["at"] <= probe["at"]]
        right = [r for r in swaps if r["at"] >= probe["at"]]
        if not left or not right:
            continue
        a, b = left[-1], right[0]
        if probe["at"] - a["at"] > RECLAIM_AT_PROBES_WIN_S or b["at"] - probe["at"] > RECLAIM_AT_PROBES_WIN_S \
                or b["at"] <= a["at"] or b["pgscan_direct"] < a["pgscan_direct"]:
            continue
        rates.append((b["pgscan_direct"] - a["pgscan_direct"]) / (b["at"] - a["at"]))
    if not rates:
        return "; reclaim at probes: unmeasured (no probe is bracketed by two counted samples)"
    rates.sort()
    median = rates[len(rates) // 2]
    return (f"; reclaim at probes (direct scan pages/s, n={len(rates)} of {len(probes)}): "
            f"median {median:.0f}, max {rates[-1]:.0f}")

def swap_detail(records: list[dict], now: float) -> str:
    """Swap-out and swap-in the probes saw across the band window, bracketed by samples.

    The probes record pswpin/pswpout every 10 s, so the deltas say whether the band rose
    while the host paged out (dirty pages under memory pressure) or not (a dirty inode).
    Unmeasured when no sample brackets the window: a missing reading is not zero.
    """
    swaps = sorted((r for r in records if r.get("event") == "swap"
                    and isinstance(r.get("at"), (int, float))), key=lambda r: r["at"])
    lo, hi = now - stall.RATE_WINDOW_S, now
    left = [r for r in swaps if r["at"] <= lo]
    right = [r for r in swaps if r["at"] <= hi]
    newest = right[-1] if right else None
    if not left or newest is None or left[-1]["at"] < lo - stall.SWAP_BRACKET_S \
            or now - newest["at"] > stall.SWAP_BRACKET_S:
        return "; swap across band: unmeasured (no bracketing samples)"
    a, b = left[-1], right[-1]
    out, inp = b["pswpout"] - a["pswpout"], b["pswpin"] - a["pswpin"]
    if out < 0 or inp < 0:
        return "; swap across band: unmeasured (counter reset)"
    return f"; swap across band: {out} pages out, {inp} in over {b['at'] - a['at']:.0f}s"

def pressure_detail(records: list[dict], now: float) -> str:
    """Median memory and IO pressure the 1 s+ probes saw inside the rate window.

    Each slow probe records ``/proc/pressure/{memory,io}`` ``some avg10`` at the moment it
    ran, which is host-wide: a neighbour slice's reclaim appears in it even when Mishe is idle.
    Evidence 2026-12-09 22:20Z: host memory some avg10 28.2 while ``mishe.slice`` read 0.00
    and ``tgft.slice`` (another tenant under user@1000) read 32.75. So these medians say which
    host pressure the band rode, not that the plant slice caused it. Over the 6 h to
    2026-12-09 22:10Z, 71 probes >= 1 s had mem median 21.6 and io median 18.5, and the worst
    (12.46 s) was io-dominated (mem 7.9, io 54.1): the band is not one cause, so both are
    named rather than one being picked. Unmeasured when no probe in the window carried the
    reading: a missing reading is not zero.
    """
    slow = [r for r in records if r.get("event") == "slow"
            and r.get("dir") == stall.TARGET and isinstance(r.get("at"), (int, float))
            and isinstance(r.get("total"), (int, float)) and r["total"] >= stall.RATE_MIN_S
            and now - r["at"] < stall.RATE_WINDOW_S]
    parts = []
    for key, label in (("psi_mem", "memory"), ("psi_io", "io")):
        vals = sorted(r[key] for r in slow if isinstance(r.get(key), (int, float)))
        if vals:
            parts.append(f"{label} {vals[len(vals) // 2]:.1f}")
    if not parts:
        return "; probe pressure: unmeasured (no probe carried a reading)"
    return "; probe pressure median (host PSI avg10): " + ", ".join(parts)

def reclaim_detail(records: list[dict], now: float) -> str:
    """Plant-slice subtree reclaim events (``memory.high``) the probes saw across the band window.

    The probes record the slice's cumulative ``memory.events`` high count, which is
    hierarchical: a child unit's throttle counts here even when the slice itself sits below
    its own 16 GiB high. Evidence 2026-12-09 22:2xZ: over 60 s it rose 9960 while the slice's
    ``memory.events.local`` high rose 0. So a delta says some plant-slice descendant was
    throttled, not that the slice hit its cap. It is context, not a cause: over the 6 h to
    2026-12-09 22:10Z the per-minute delta had median ~1500 even in minutes with no slow
    probe, and slow-probe minutes were 36% of the top reclaim quartile against 32.5% of the
    rest, so the counter alone does not separate band minutes. ``throttled_units_detail``
    names the owner separately: read it beside this delta, since a neighbour's pressure
    appears in the medians while only a unit under our slice appears there.
    Unmeasured when no sample brackets the window: samples exist only on slow rows (median
    gap 16 s, p90 297 s over the whole retained log), so most quiet minutes print unmeasured
    rather than zero. ``RECLAIM_BRACKET_S`` allows a sample up to 5 min outside the window,
    because the tight swap bracket bracketed 1% of windows over 72 h; the printed span says
    how far apart the two samples were. The two cases are named apart: samples present but
    none bracketing the window is "no bracketing samples", while no sample carrying the
    counter at all is "probes carry no slice counter", which points at the probe writer
    instead. A counter reset is reported as unmeasured too.
    """
    highs = sorted((r for r in records if r.get("event") == "slow"
                    and isinstance(r.get("at"), (int, float))
                    and isinstance(r.get("slice_mem_high"), int)), key=lambda r: r["at"])
    if not highs:
        return "; slice memory.high events: unmeasured (probes carry no slice counter)"
    lo, hi = now - stall.RATE_WINDOW_S, now
    left = [r for r in highs if r["at"] <= lo]
    right = [r for r in highs if r["at"] <= hi]
    newest = right[-1] if right else None
    if not left or newest is None or left[-1]["at"] < lo - RECLAIM_BRACKET_S \
            or now - newest["at"] > RECLAIM_BRACKET_S:
        return "; slice memory.high events: unmeasured (no bracketing samples)"
    delta = newest["slice_mem_high"] - left[-1]["slice_mem_high"]
    if delta < 0:
        return "; slice memory.high events: unmeasured (counter reset)"
    return (f"; slice subtree memory.high events: {delta} over {newest['at'] - left[-1]['at']:.0f}s"
            f" ({delta / max(newest['at'] - left[-1]['at'], 1):.0f}/s)")


RECLAIM_BRACKET_S = 300.0
"""How far outside the band window a sample may sit and still bracket the slice reclaim delta.

The probe writes a row only on a slow probe (>= 0.3 s), and rows carrying the slice counter
have a median gap of 16 s but a p90 of 297 s. Measured over 72.3 h of retained log at 5-minute
steps, the swap bracket (20 s) bracketed 1% of windows, 60 s bracketed 5% and 300 s bracketed
35%, so the tight bracket printed the reclaim delta in almost no RED line. The span between
the two samples is printed with the delta, so a loose bracket widens the stated span rather
than the claim: a reader sees "over Ns" and can discount a long one.
"""



THROTTLE_WARN_SHARE = 0.5
"""A live unit using more than this share of its own ``memory.high`` is named as the reclaim's owner."""


def plant_slice() -> Path:
    """The plant slice's cgroup directory, from this process's own cgroup path."""
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            head, sep, _ = line.split("::", 1)[1].strip().partition("/mishe-plants.slice")
            if sep:
                return Path("/sys/fs/cgroup") / (head + "/mishe-plants.slice").lstrip("/")
    raise OSError("this process is not under mishe-plants.slice")


def throttled_units(slice_dir: Path, warn: float = THROTTLE_WARN_SHARE) -> list[dict]:
    """Live units under the slice at or above ``warn`` of their own ``memory.high``.

    A leaf counts only while it still has a process: systemd leaves a finished oneshot's
    cgroup behind with whatever value it held at exit (2026-12-09 22:38Z: a dead
    mishe-wake@system1.service leaf still read 1.61 GB until it was removed).
    """
    rows = []
    for leaf in sorted(slice_dir.iterdir()):
        try:
            high = int((leaf / "memory.high").read_text().strip())
            current = int((leaf / "memory.current").read_text().strip())
            if not (leaf / "cgroup.procs").read_text().split():
                continue
            local = next(int(line.split()[1]) for line in
                         (leaf / "memory.events.local").read_text().splitlines()
                         if line.startswith("high "))
        except (OSError, ValueError, StopIteration):
            continue
        if high > 0 and current >= warn * high:
            rows.append({"unit": leaf.name, "share": current / high, "current": current,
                         "high": high, "local": local})
    return sorted(rows, key=lambda r: r["share"], reverse=True)


HEADROOM_WARN_SHARE = 0.8
"""A live leaf this close to its ``memory.high`` with reclaim already firing is about to be throttled."""


def leaves_near_high(slice_dir: Path, warn: float = HEADROOM_WARN_SHARE) -> list[dict]:
    """Live leaves at or above ``warn`` of their own high whose local high count has moved.

    ``throttled_units`` at 50% answers "who owns reclaim now"; this answers "who is about
    to". Evidence 2026-12-09 23:26Z: mishe-wake@health.service read 1524MiB of 1536MiB
    (99%) with local high 15194, so it was being throttled continuously, and the 50% line
    named it without saying how close to the cap it was. A leaf at 80% of high with
    ``high`` 0 is merely large, so it is not listed: only reclaim that has fired counts.
    """
    rows = []
    for leaf in sorted(slice_dir.iterdir()):
        try:
            high = int((leaf / "memory.high").read_text().strip())
            current = int((leaf / "memory.current").read_text().strip())
            if not (leaf / "cgroup.procs").read_text().split():
                continue
            local = next(int(line.split()[1]) for line in
                         (leaf / "memory.events.local").read_text().splitlines()
                         if line.startswith("high "))
        except (OSError, ValueError, StopIteration):
            continue
        if high > 0 and local > 0 and current >= warn * high:
            stats = _cgroup_kib(leaf / "memory.stat", ("anon", "file"))
            rows.append({"unit": leaf.name, "share": current / high, "current": current,
                         "high": high, "local": local,
                         "anon": stats.get("anon"), "file": stats.get("file")})
    return sorted(rows, key=lambda r: r["share"], reverse=True)


def memory_split(row: dict) -> str:
    """The near-high leaf's anonymous and file bytes, when its ``memory.stat`` was readable.

    A unit pinned at its ``memory.high`` by file cache is throttled for reclaimable bytes the
    kernel would rather keep than drop (2026-12-11 02:41Z: mishe-wake@pub.service at 1536MiB
    of 1536MiB with anon 481MiB and file 1083MiB, local high climbing ~170/s while every
    other leaf read 0). A unit pinned by anon is a working set above its cap. Same number,
    different decision, so the line says which. Missing keys print nothing, never zero.
    """
    parts = [f"{label} {row[key] / 2**20:.0f}MiB" for key, label in (("anon", "anon"), ("file", "file"))
             if isinstance(row.get(key), int)]
    return ", " + " + ".join(parts) if parts else ""


SWAP_CAP_WARN_SHARE = 0.8
"""A slice this close to its ``memory.swap.max`` is out of swap for every leaf under it.

The measured case sat at 89% (2026-12-13 08:15Z), so a 0.9 threshold would not have shown it.
"""


def slice_swap_cap(slice_dir: Path, warn: float = SWAP_CAP_WARN_SHARE) -> dict | None:
    """The slice's own swap cap and use, when it is at or above ``warn`` of the cap.

    A leaf's ``memory.swap.max`` can read ``max`` while the slice above it caps the whole
    subtree, so the per-leaf rows cannot show that swap is exhausted. Evidence
    2026-12-13 08:15Z: memory.swap.current 237989888 of memory.swap.max 268435456 (89%)
    under the protected host drop-in's ``MemorySwapMax=256M``, while every live wake leaf
    read ``max`` and steward sat at 1532MiB of its 1536MiB ``memory.high``. A slice that
    hit its swap cap cannot page out more, so its leaves are throttled on memory.high
    instead and the root drive takes the writeback. An unreadable file is unmeasured,
    never zero.
    """
    try:
        cap = int((slice_dir / "memory.swap.max").read_text().strip())
        current = int((slice_dir / "memory.swap.current").read_text().strip())
    except (OSError, ValueError):
        return None
    if cap <= 0 or current < warn * cap:
        return None
    return {"current": current, "max": cap, "share": current / cap}


SWAP_HOLDER_TOP_N = 3
"""How many leaves the swap-cap clause names: the holders a reader can act on, not the tail."""


def swap_holders(slice_dir: Path, limit: int = SWAP_HOLDER_TOP_N) -> list[dict]:
    """The slice's direct children holding the most swap, largest first.

    ``memory.swap.current`` on the slice is hierarchical, so a spent cap names no owner.
    Evidence 2026-12-13 08:40Z: 224MiB of 256MiB held while the band was quiet, with
    mishe-audio-listener.service at 69MiB and tmux scopes at 3-10MiB each - a reader who
    sees "88% used" cannot tell an idle listener from a leak without this. A child whose
    file is unreadable is skipped; an empty result says nothing rather than zero.
    """
    rows = []
    try:
        leaves = list(slice_dir.iterdir())
    except OSError:
        return []
    for leaf in leaves:
        try:
            used = int((leaf / "memory.swap.current").read_text().strip())
        except (OSError, ValueError):
            continue
        if used > 0:
            rows.append({"unit": leaf.name, "swap": used})
    return sorted(rows, key=lambda r: r["swap"], reverse=True)[:limit]



def throttled_units_detail(slice_dir: Path | None = None, warn: float = THROTTLE_WARN_SHARE) -> str:
    """Name the live units that own the slice's reclaim, or say none is near its throttle.

    The slice's ``memory.events`` high is hierarchical and names no owner; this reads each
    leaf instead. Evidence 2026-12-09 22:36Z: mishe-wake@system1.service at 1.61 GB of
    1610612736 with local high 5892 and climbing while every other leaf read 0. An
    unreadable slice is unmeasured, never "no throttle". A leaf within
    ``HEADROOM_WARN_SHARE`` of its high joins the same clause with its remaining headroom,
    because "at 50% of high" cannot say whether a unit is throttled or comfortable.
    """
    try:
        rows = throttled_units(slice_dir or plant_slice(), warn)
    except OSError as exc:
        return f"; throttled under slice: unmeasured ({exc})"
    near = []
    try:
        near = leaves_near_high(slice_dir or plant_slice())
    except OSError:
        pass
    headroom = ""
    if near:
        headroom = "; near high: " + ", ".join(
            f"{r['unit']} {r['current'] / 2**20:.0f}MiB of {r['high'] / 2**20:.0f}MiB "
            f"({r['share']:.0%}, local high {r['local']}, headroom {(r['high'] - r['current']) / 2**20:.0f}MiB"
            f"{memory_split(r)})"
            for r in near[:3])
    if not rows:
        return f"; throttled under slice: none at {warn:.0%} of high{headroom}"
    named = ", ".join(f"{r['unit']} at {r['current'] / 2**20:.0f}MiB of {r['high'] / 2**20:.0f}MiB "
                      f"high (local high {r['local']})" for r in rows[:3])
    more = f" and {len(rows) - 3} more" if len(rows) > 3 else ""
    return f"; throttled under slice: {named}{more}{headroom}"


def slice_swap_detail(slice_dir: Path | None = None) -> str:
    """Name the slice's swap cap when it is nearly spent, or say nothing when it is not.

    Printed beside the leaf ``memory.high`` rows because they answer different questions:
    a leaf at its high is being reclaimed now, a slice at its swap cap is why reclaim
    cannot page out instead.
    """
    try:
        slice_dir = slice_dir or plant_slice()
        row = slice_swap_cap(slice_dir)
    except OSError as exc:
        return f"; slice swap cap: unmeasured ({exc})"
    if row is None:
        return ""
    held = ", ".join(f"{r['unit']} {r['swap'] / 2**20:.0f}MiB" for r in swap_holders(slice_dir))
    return (f"; slice swap cap: {row['current'] / 2**20:.0f}MiB of {row['max'] / 2**20:.0f}MiB used "
            f"({row['share']:.0%}{'; top holders: ' + held if held else ''})")


SIBLING_TOP_N = 3
"""How many sibling slices the pressure line names: one line, so only the leaders are useful."""

RELAIM_RATE_PAIR_MAX_S = 600
"""Longest gap between two probe samples still used for a reclaim rate (median 16 s, p90 297 s)."""


def user_service_slice() -> Path:
    """The user service cgroup that holds every sibling slice, found above our own slice."""
    here = plant_slice()
    for parent in here.parents:
        if parent.name.startswith("user@") and parent.name.endswith(".service"):
            return parent
    raise OSError(f"no user@*.service ancestor above {here}")


def _cgroup_kib(path: Path, keys: tuple[str, ...]) -> dict[str, int]:
    """Flat-key counters from a cgroup file, e.g. ``anon`` from memory.stat; missing keys are absent."""
    out: dict[str, int] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and parts[0] in keys:
            try:
                out[parts[0]] = int(parts[1])
            except ValueError:
                continue
    return out


def _largest_leaf(slice_dir: Path, depth: int = 3) -> tuple[str, int] | None:
    """(name, anon bytes) of the deepest live cgroup under ``slice_dir`` with the most anonymous memory."""
    best: tuple[str, int] | None = None
    frontier = [(slice_dir, 0)]
    while frontier:
        cur, level = frontier.pop()
        if level:
            try:
                live = bool((cur / "cgroup.procs").read_text().split())
            except OSError:
                live = False
            anon = _cgroup_kib(cur / "memory.stat", ("anon",)).get("anon", 0)
            if live and (best is None or anon > best[1]):
                best = (cur.name, anon)
        if level >= depth:
            continue
        try:
            frontier.extend((child, level + 1) for child in cur.iterdir()
                            if child.is_dir() and (child / "memory.stat").exists())
        except OSError:
            continue
    return best


def sibling_pressure(base: Path) -> list[dict]:
    """Each slice under ``base`` ranked by resident plus swapped bytes, with its reclaim and biggest unit.

    ``memory.current`` alone names the wrong slice: careful reclaim leaves mostly clean page cache,
    which costs no pressure (2026-12-09 23:16Z: mishe.slice 14.06 GiB current, 9.67 of it file while
    anon was 2.68). Anonymous memory and swap are the bytes that force reclaim, so they rank, and
    ``memory.events`` high beside them says how hard the slice was throttled. Unreadable slices are
    skipped, never counted as zero.
    """
    rows = []
    for entry in sorted(base.iterdir()):
        if not entry.is_dir() or not (entry / "memory.current").exists():
            continue
        stats = _cgroup_kib(entry / "memory.stat", ("anon", "file"))
        if "anon" not in stats:
            continue
        try:
            swap_now = int((entry / "memory.swap.current").read_text().strip())
        except (OSError, ValueError):
            swap_now = 0
        high = _cgroup_kib(entry / "memory.events", ("high",)).get("high", 0)
        try:
            current = int((entry / "memory.current").read_text().strip())
        except (OSError, ValueError):
            continue
        rows.append({"slice": entry.name, "anon": stats["anon"], "file": stats.get("file", 0),
                     "swap": swap_now, "high": high, "current": current,
                     "leaf": _largest_leaf(entry)})
    return sorted(rows, key=lambda r: r["anon"] + r["swap"], reverse=True)


def reclaim_rates(records: list[dict], now: float) -> dict[str, float]:
    """Plant-slice memory.high event rate per second from consecutive slow-probe samples in the window.

    The counter is hierarchical and cumulative, so a rate is a delta between two samples, not a
    level. Pairs further apart than ``RELAIM_RATE_PAIR_MAX_S`` are skipped: the median gap is 16 s
    but the p90 is 297 s, and a rate over a quiet hour would average a burst to nothing.
    """
    samples = sorted((r for r in records if r.get("event") == "slow"
                      and isinstance(r.get("at"), (int, float))
                      and isinstance(r.get("slice_mem_high"), int)
                      and now - r["at"] < stall.RATE_WINDOW_S), key=lambda r: r["at"])
    rates = []
    for left, right in zip(samples, samples[1:]):
        gap = right["at"] - left["at"]
        delta = right["slice_mem_high"] - left["slice_mem_high"]
        if 0 < gap <= RELAIM_RATE_PAIR_MAX_S and delta >= 0:
            rates.append(delta / gap)
    if not rates:
        return {}
    rates.sort()
    mid = len(rates) // 2
    median = rates[mid] if len(rates) % 2 else (rates[mid - 1] + rates[mid]) / 2
    return {"median": median, "max": rates[-1]}


def top_sibling_pressure_detail(base: Path | None = None, records: list[dict] | None = None,
                                now: float | None = None) -> str:
    """Name the slices that hold the host's pressure, ours included, or say it is unmeasured.

    A neighbour slice's reclaim appears in the host PSI medians without any owner, so this line
    reads the sibling slices directly. It is context, not proof: the band is a probe count, so the
    line says which slices hold the memory, and a given slow probe still needs its own attribution.
    """
    try:
        rows = sibling_pressure(base or user_service_slice())
    except OSError as exc:
        return f"; top pressure under user service: unmeasured ({exc})"
    if not rows:
        return "; top pressure under user service: unmeasured (no readable sibling slice)"
    rates = reclaim_rates(records or [], now if now is not None else time.time())
    rate = (f"; plant-slice memory.high rate {rates['median']:.0f}/s median {rates['max']:.0f}/s peak"
            if rates else "; plant-slice memory.high rate unmeasured")
    named = []
    for r in rows[:SIBLING_TOP_N]:
        leaf = f", top {r['leaf'][0]} {r['leaf'][1] / 2**30:.1f}GiB anon" if r["leaf"] else ""
        named.append(f"{r['slice']} {r['anon'] / 2**30:.1f}GiB anon + {r['swap'] / 2**30:.1f}GiB swap "
                     f"(high {r['high']}, {r['current'] / 2**30:.1f}GiB current{leaf})")
    return "; top pressure under user service by anon+swap: " + "; ".join(named) + rate


def evaluate(records: list[dict], now: float, base: Path | None = None) -> tuple[int, list[str]]:
    seen = [r for r in records if r.get("dir") == stall.TARGET and isinstance(r.get("at"), (int, float))]
    if not seen:
        return 3, ["no root-filesystem probe records"]
    newest = max(r["at"] for r in seen)
    if now - newest > stall.STALE_S:
        return 3, [f"root probe log is stale: newest record {now - newest:.0f}s old (limit {stall.STALE_S:.0f}s)"]
    recent, baseline, _ = stall.rate_counts(seen, now)
    line = (f"probes >= {stall.RATE_MIN_S:g} s: {recent} in the last {stall.RATE_WINDOW_S / 60:.0f} min "
            f"vs 6 h median {baseline:g}" + band_detail(seen, now) + writer_detail(seen, now)
            + rise_side_detail(seen, now)
            + swap_detail(records, now) + reclaim_swap_detail(records, now)
            + reclaim_at_probes_detail(records, now)
            + reclaim_detail(records, now) + throttled_units_detail() + slice_swap_detail()
            + pressure_detail(records, now)
            + top_sibling_pressure_detail(base, records, now))
    rising = stall.is_rising(recent, baseline)
    if rising:
        newest_slow = max((r["at"] for r in seen if r.get("event") == "slow"
                           and isinstance(r.get("total"), (int, float))
                           and r["total"] >= stall.RATE_MIN_S), default=None)
        live = newest_slow is not None and now - newest_slow < LIVE_SHARE_S
        if live:
            return 2, [f"sub-threshold band rising: {line}"]
        return 0, [f"sub-threshold band was rising but is no longer live: {line}"]
    return 0, [f"sub-threshold band not rising: {line}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    parser.add_argument("--live-log", default=stall.LIVE_LOG)
    args = parser.parse_args(argv)
    paths = [Path(args.live_log), Path(args.home) / "operator" / "dual-probe.jsonl"]
    records = stall.load(paths, source=os.path.realpath(args.home))
    if not records:
        print(f"UNKNOWN: no readable local root probe records among {', '.join(str(p) for p in paths)}")
        return 3
    code, lines = evaluate(records, time.time())
    print({0: "OK", 2: "FAIL", 3: "UNKNOWN"}[code] + ": " + "; ".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

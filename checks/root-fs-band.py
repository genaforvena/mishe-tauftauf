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
The line also names swap-out and swap-in across the window from the probe's own swap
samples, so a rising band during paging can be told from one on a dirty inode.
The line also names the plant slice subtree's memory.high reclaim across the window, from the
probes' own memory.events counter, with its rate: the counter is hierarchical, so it names
descendant throttle, not the slice reaching its cap. It also names live units under the slice
that sit near their own memory.high, with their local high count, because those are the
reclaim's owner: 2026-12-09 a wake unit sat at its 1.5 GiB high while every other leaf read 0.
The pressure medians are host-wide PSI, so a neighbour's reclaim appears in them too.
It reads the same probe logs as root-fs-stall and uses the same rate rule
(rate_counts / is_rising there): RED when probes >= 1 s in the last 30 min are at least
twice the 6 h median and at least 5. It is stateless: each run decides from the window.

Exit status:
  0  the band is not rising
  2  the band is rising (>= 2x its 6 h median, >= 5 probe-seconds in 30 min)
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


def band_detail(seen: list[dict], now: float) -> str:
    """Worst and newest 1 s+ root fsync inside the rate window, each with its age.

    Also names how many separate episodes make the count, so a reader can tell a broad
    rise from one long cliff counted several times: sustained multi-second fsyncs on one
    dirty inode produce consecutive 1 s+ probe-seconds with no quiet second between them.
    """
    slow = [r for r in seen if r.get("event") == "slow"
            and isinstance(r.get("total"), (int, float)) and r["total"] >= stall.RATE_MIN_S
            and now - r["at"] < stall.RATE_WINDOW_S]
    if not slow:
        return ""
    worst = max(slow, key=lambda r: r["total"])
    last = max(slow, key=lambda r: r["at"])
    eps = stall.episodes(slow)
    episodes = (f"; {len(eps)} episode(s), longest {max(len(ep) for ep in eps)} probe-second(s)"
                if len(eps) < len(slow) or len(eps) > 1 else "")
    return (f"; worst {worst['total']:.2f}s ({(now - worst['at']) / 60:.0f} min ago), "
            f"most recent {(now - last['at']) / 60:.0f} min ago{episodes}")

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
    gap 31 s, p90 615 s over the last 6 h), so most quiet minutes print unmeasured rather
    than zero. A counter reset is reported as unmeasured too.
    """
    highs = sorted((r for r in records if r.get("event") == "slow"
                    and isinstance(r.get("at"), (int, float))
                    and isinstance(r.get("slice_mem_high"), int)), key=lambda r: r["at"])
    lo, hi = now - stall.RATE_WINDOW_S, now
    left = [r for r in highs if r["at"] <= lo]
    right = [r for r in highs if r["at"] <= hi]
    newest = right[-1] if right else None
    if not left or newest is None or left[-1]["at"] < lo - stall.SWAP_BRACKET_S \
            or now - newest["at"] > stall.SWAP_BRACKET_S:
        return "; slice memory.high events: unmeasured (no bracketing samples)"
    delta = newest["slice_mem_high"] - left[-1]["slice_mem_high"]
    if delta < 0:
        return "; slice memory.high events: unmeasured (counter reset)"
    return (f"; slice subtree memory.high events: {delta} over {newest['at'] - left[-1]['at']:.0f}s"
            f" ({delta / max(newest['at'] - left[-1]['at'], 1):.0f}/s)")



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


def throttled_units_detail(slice_dir: Path | None = None, warn: float = THROTTLE_WARN_SHARE) -> str:
    """Name the live units that own the slice's reclaim, or say none is near its throttle.

    The slice's ``memory.events`` high is hierarchical and names no owner; this reads each
    leaf instead. Evidence 2026-12-09 22:36Z: mishe-wake@system1.service at 1.61 GB of
    1610612736 with local high 5892 and climbing while every other leaf read 0. An
    unreadable slice is unmeasured, never "no throttle".
    """
    try:
        rows = throttled_units(slice_dir or plant_slice(), warn)
    except OSError as exc:
        return f"; throttled under slice: unmeasured ({exc})"
    if not rows:
        return f"; throttled under slice: none at {warn:.0%} of high"
    named = ", ".join(f"{r['unit']} at {r['current'] / 2**20:.0f}MiB of {r['high'] / 2**20:.0f}MiB "
                      f"high (local high {r['local']})" for r in rows[:3])
    more = f" and {len(rows) - 3} more" if len(rows) > 3 else ""
    return f"; throttled under slice: {named}{more}"


def evaluate(records: list[dict], now: float) -> tuple[int, list[str]]:
    seen = [r for r in records if r.get("dir") == stall.TARGET and isinstance(r.get("at"), (int, float))]
    if not seen:
        return 3, ["no root-filesystem probe records"]
    newest = max(r["at"] for r in seen)
    if now - newest > stall.STALE_S:
        return 3, [f"root probe log is stale: newest record {now - newest:.0f}s old (limit {stall.STALE_S:.0f}s)"]
    recent, baseline, _ = stall.rate_counts(seen, now)
    line = (f"probes >= {stall.RATE_MIN_S:g} s: {recent} in the last {stall.RATE_WINDOW_S / 60:.0f} min "
            f"vs 6 h median {baseline:g}" + band_detail(seen, now) + swap_detail(records, now)
            + reclaim_detail(records, now) + throttled_units_detail() + pressure_detail(records, now))
    if stall.is_rising(recent, baseline):
        return 2, [f"sub-threshold band rising: {line}"]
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

"""Per-unit CPU attribution sense: cgroup usage_usec deltas for units under mishe-plants.slice.

Per-PID /proc sampling (``sense.proc.top-cpu``) misses most of the load on a saturated
slice: discover measured 804 process births in 30 s, 784 of them alive under 1 s, which a
two-read /proc window cannot see. Each unit's cgroup ``cpu.stat usage_usec`` keeps the CPU
its whole subtree used, exited children included, so a delta per unit attributes it.

Units are direct children of the slice (``*.service``, ``*.scope`` and ``*.slice``). A unit that exits
inside the window drops out of the child listing, so its CPU is not attributed. The slice's
own counter still counts it, which is why the verdict reconciles the unit sum against the
slice root: a gap above ``RECONCILE_TOLERANCE`` is ``drift``, not a quiet attribution.

Each snapshot brackets the unit listing with two root reads and uses their mean, so the
root and the units share an effective instant. The listing itself takes tens of ms; at
several cores of slice load an unbracketed root sampled first would systematically
disagree with the unit sum by the CPU burned during the listing (measured 2026-12-13:
live paired trials, mean |gap| 4.6% unbracketed vs 0.9% bracketed).

The listing decodes every unit body in one decoder invocation
(``parse_cpu_stat_batch``): each per-body decode spawns the binary (~1 ms), so
per-body calls made a sequential listing of ~70 units take ~80 ms and a pooled
one ~44 ms (2026-12-13 interleaved trials: pooled median |gap| 0.84% 0/6 drift
vs sequential 1.03% 1/6 drift). Bodies are read first, then decoded together,
so the listing is file reads plus one spawn; an older binary without the
batch verb falls back to per-body calls.

The window is accumulated over ``SUB_WINDOWS`` bracketed sub-windows (2026-12-13 live
paired trials: 2-snapshot drifted with gaps to 38%; sub-window-only drifted
3/5 on pin c17ffdbcb; batched listings at 5 sub-windows still drifted 2/8,
all with exited units — the seen-then-died tail, gaps 5-10% — while batched
at 10 and 20 sub-windows drifted 0/6 each). Short-lived producers born and
dead inside a sub-window escape both its snapshots; more, shorter
sub-windows catch them while alive.

Observation only. It reads snapshots across ``sample_seconds`` and changes nothing.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from .cpu_stat_text import is_unit_entry, parse_cpu_stat, parse_cpu_stat_batch, read_cpu_stat_file
from .slice_throttle import default_cgroup_root

SLICE = "mishe-plants.slice"
SENSE_ID = "sense.proc.unit-cpu"
RECONCILE_TOLERANCE = 0.05
TOP_UNITS = 8
SAMPLE_SECONDS = 1.0
SUB_WINDOWS = 10

def _usage(path: Path) -> int | None:
    counters = parse_cpu_stat(read_cpu_stat_file(path / "cpu.stat"), ("usage_usec",))
    return None if counters is None else counters["usage_usec"]


def _snapshot(slice_path: Path) -> tuple[int, dict[str, int]] | None:
    """Slice usage_usec and each direct unit's usage_usec, or None when the slice is unreadable.
    The root counter is read before and after the unit listing and averaged, so both
    snapshots' roots are sampled at the same effective instant as their unit listings.
    Units listed but none decoded also fails: attribution was attempted and lost.
    A genuinely unit-less slice still returns an empty map.
    """
    root_first = _usage(slice_path)
    if root_first is None:
        return None
    try:
        names = [name for name in os.listdir(slice_path)
                 if is_unit_entry(name) and (slice_path / name).is_dir()]
    except OSError:
        return None
    bodies = [read_cpu_stat_file(slice_path / name / "cpu.stat") for name in names]
    usages = parse_cpu_stat_batch(bodies, ("usage_usec",))
    units = {name: decoded["usage_usec"]
             for name, decoded in zip(names, usages)
             if decoded is not None and "usage_usec" in decoded}
    if names and not units:
        # Every unit failed to decode (whole-batch decoder failure): an empty map
        # here would reconcile trivially against an unchanged root and report
        # verified idle on unmeasured attribution. Fail the snapshot instead.
        return None
    root_second = _usage(slice_path)
    if root_second is None:
        return None
    return (root_first + root_second) // 2, units


def _unknown(reason: str) -> dict:
    return {"id": SENSE_ID, "state": "unknown", "kind": "read",
            "sample": f"{SLICE} unit cpu unknown: {reason}; not measured, not calm"}


def unit_cpu_verdict(snapshots: list[tuple[int, dict[str, int]]],
                     span_seconds: float) -> dict:
    """Per-unit CPU over the window, reconciled against the slice root. Pure: no reads.

    ``snapshots`` are bracketed snapshots in time order. Deltas accumulate over
    consecutive pairs: a unit born and dead inside one sub-window still escapes,
    but one that died after being seen contributes its deltas up to its last
    sighting, and its name is listed in ``exited_in_window``.
    """
    if span_seconds <= 0 or len(snapshots) < 2:
        return _unknown("non-positive sample window" if span_seconds <= 0 else "too few snapshots")
    root_delta = 0
    per_unit: dict[str, int] = {}
    exited: set[str] = set()
    for (root0, units0), (root1, units1) in zip(snapshots, snapshots[1:]):
        step = root1 - root0
        if step < 0:
            return _unknown("slice counter went backwards (slice recreated)")
        root_delta += step
        for name, later in units1.items():
            # A unit absent from the sub-window baseline was born inside it, so its whole usage is in-window.
            earlier = units0.get(name, 0)
            if later < earlier:
                continue  # a recycled name: its counter is not this unit's delta
            per_unit[name] = per_unit.get(name, 0) + (later - earlier)
        exited.update(name for name in units0 if name not in units1)
    rows = sorted(per_unit.items(), key=lambda row: -row[1])
    unit_sum = sum(delta for _, delta in rows)
    exited_sorted = sorted(exited)
    if root_delta == 0:
        gap = 0.0 if unit_sum == 0 else 1.0
    else:
        gap = abs(root_delta - unit_sum) / root_delta
    span_usec = span_seconds * 1e6
    rate = lambda usec: round(100.0 * usec / span_usec, 1)  # noqa: E731 - % of one core
    top = rows[:TOP_UNITS]
    units_text = " ".join(f"{name}={rate(delta)}%" for name, delta in top) or "none"
    head = (f"{SLICE} root={rate(root_delta)}% of one core units={rate(unit_sum)}% "
            f"reconcile-gap={round(100 * gap, 1)}% tolerance={round(100 * RECONCILE_TOLERANCE)}% "
            f"window={round(span_seconds, 2)}s exited-in-window={len(exited_sorted)}")
    reading = {"id": SENSE_ID, "kind": "read",
               "window_seconds": round(span_seconds, 3),
               "root_usec": root_delta, "unit_sum_usec": unit_sum,
               "reconcile_gap": round(gap, 4),
               "exited_in_window": exited_sorted,
               "units": [{"unit": name, "usec": delta, "rate": rate(delta)} for name, delta in top]}
    if gap <= RECONCILE_TOLERANCE:
        reading["state"] = "verified"
        reading["sample"] = f"{head} top: {units_text}"
    else:
        reading["state"] = "drift"
        reading["sample"] = (f"{head} unit sum disagrees with slice root beyond tolerance; "
                             f"attribution is partial. top: {units_text}")
    return reading


def read_unit_cpu(cgroup_root: Path | None = None,
                  sample_seconds: float = SAMPLE_SECONDS) -> dict:
    """One reading: SUB_WINDOWS bracketed snapshots across the window, reconciled."""
    slice_path = (cgroup_root or default_cgroup_root()) / SLICE
    first = _snapshot(slice_path)
    if first is None:
        return _unknown("slice cpu.stat unreadable")
    snapshots = [first]
    started = time.monotonic()
    for _index in range(SUB_WINDOWS):
        time.sleep(sample_seconds / SUB_WINDOWS)
        snap = _snapshot(slice_path)
        if snap is None:
            return _unknown("slice cpu.stat unreadable at later sample")
        snapshots.append(snap)
    span = time.monotonic() - started
    return unit_cpu_verdict(snapshots, span)

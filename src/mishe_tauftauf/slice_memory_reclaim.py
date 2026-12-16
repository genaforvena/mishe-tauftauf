"""Bounded page-cache reclaim for the plants slice: gated ``memory.reclaim`` writes.

The plants slice (``memory.high`` 16 GiB) thrashes at its high watermark mostly
on stale file cache held by long-lived panes, not on wake working sets
(measured 2026-12-16 01:49Z: file 8 GiB vs anon 4.8 GiB at 15.8 GiB current;
two bounded ``echo 4G > memory.reclaim`` writes each reclaimed ~4 GiB in ~2 s
with no new ``max``/OOM event and no limit changed).

This duty runs every 300 s and writes to ``memory.reclaim`` only when all gates
hold: the slice is ``mishe-plants.slice``, ``memory.current`` is above 85% of a
finite ``memory.high``, and slice memory PSI is calm (``some`` avg10 and avg60
both below 1.0). The write is capped at 2 GiB per run and never asks to reclaim
below half of ``memory.high``. It changes no limit; stopping the duty is the
whole undo. Unreadable inputs are reported, never treated as calm.

Detector: after a write the run prints current before/after and the delta of
``memory.events high``; the signal stays healthy while current sits below high
and the high counter does not grow between writes.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .slice_throttle import default_cgroup_root

SLICE = "mishe-plants.slice"
TRIGGER_FRACTION = 0.85
FLOOR_FRACTION = 0.50
PSI_CALM_MAX = 1.0
MAX_RECLAIM_BYTES = 2 * 1024 * 1024 * 1024


def reclaim_decision(current: int | None, high: int | None,
                     psi_avg10: float | None, psi_avg60: float | None) -> tuple[bool, str, int]:
    """(write?, reason, bytes) from decoded readings; every unknown blocks."""
    if current is None or high is None:
        return False, "memory.current/memory.high unreadable", 0
    if psi_avg10 is None or psi_avg60 is None:
        return False, "memory.pressure unreadable", 0
    if current <= TRIGGER_FRACTION * high:
        return False, f"current {current} at or below {TRIGGER_FRACTION:.0%} of high {high}", 0
    if psi_avg10 >= PSI_CALM_MAX or psi_avg60 >= PSI_CALM_MAX:
        return False, f"PSI not calm (some avg10={psi_avg10} avg60={psi_avg60})", 0
    amount = min(MAX_RECLAIM_BYTES, current - int(FLOOR_FRACTION * high))
    if amount <= 0:
        return False, "no headroom above floor", 0
    return True, f"current {current} > {TRIGGER_FRACTION:.0%} of high {high}, PSI calm", amount


def _read_int(path: Path) -> int | None:
    """Non-negative integer body, or None (``max``/missing/garbled all block)."""
    try:
        text = path.read_text()
    except OSError:
        return None
    text = text.strip()
    return int(text) if text.isdigit() else None


def _read_psi_some(path: Path) -> tuple[float | None, float | None]:
    """(avg10, avg60) of the ``some`` line of memory.pressure; (None, None) when unreadable."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None, None
    for line in lines:
        parts = line.split()
        if parts[:1] == ["some"]:
            fields = dict(part.split("=", 1) for part in parts[1:] if "=" in part)
            try:
                return float(fields["avg10"]), float(fields["avg60"])
            except (KeyError, ValueError):
                return None, None
    return None, None


def _read_high_event(path: Path) -> int | None:
    """``high`` counter from memory.events; None when unreadable."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and parts[0] == "high" and parts[1].isdigit():
            return int(parts[1])
    return None


def run_reclaim(cgroup_root: Path, slice_name: str = SLICE, *, write: bool = True) -> dict:
    """One gated reclaim attempt on ``slice_name`` under ``cgroup_root``; returns the record."""
    base = cgroup_root / slice_name
    current = _read_int(base / "memory.current")
    high = _read_int(base / "memory.high")
    psi10, psi60 = _read_psi_some(base / "memory.pressure")
    high_before = _read_high_event(base / "memory.events")
    ok, reason, amount = reclaim_decision(current, high, psi10, psi60)
    record = {"slice": slice_name, "current_before": current, "high": high,
              "psi_some_avg10": psi10, "psi_some_avg60": psi60,
              "events_high_before": high_before, "write": False, "amount": 0,
              "current_after": None, "events_high_after": None, "reason": reason}
    if not ok:
        return record
    record["amount"] = amount
    if not write:
        record["reason"] = f"would reclaim {amount} bytes ({reason})"
        return record
    try:
        (base / "memory.reclaim").write_text(f"{amount}\n")
    except OSError as exc:
        record["reason"] = f"{reason}; memory.reclaim write failed: {exc}"
        record["error"] = str(exc)
        return record
    current_after = _read_int(base / "memory.current")
    events_after = _read_high_event(base / "memory.events")
    record["write"] = True
    record["current_after"] = current_after
    record["events_high_after"] = events_after
    if current_after is not None and current is not None:
        record["reclaimed"] = current - current_after
    delta = events_after - high_before if events_after is not None and high_before is not None else None
    record["reason"] = (f"wrote {amount} bytes ({reason}); "
                        f"reclaimed={record.get('reclaimed')} events_high_delta={delta}")
    return record


def main(argv: list[str] | None = None) -> int:
    """Duty entry point: one gated reclaim attempt, printed for the signal detail.

    Exit 0 when the gate was evaluated (written or correctly skipped); exit 1
    only when a permitted write itself failed, so the duty ages to UNKNOWN
    instead of claiming a reclaim that did not happen.
    """
    parser = argparse.ArgumentParser(prog="python3 -m mishe_tauftauf.slice_memory_reclaim")
    parser.add_argument("--slice", default=SLICE)
    parser.add_argument("--cgroup-root", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true", help="evaluate the gate, write nothing")
    args = parser.parse_args(argv)
    record = run_reclaim(args.cgroup_root or default_cgroup_root(), args.slice,
                         write=not args.dry_run)
    print(f"{record['slice']} reclaim: {record['reason']}")
    return 1 if "error" in record else 0


if __name__ == "__main__":
    sys.exit(main())

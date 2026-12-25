"""Raise a guarded unit's own memory floor before the CLI imports anything heavy.

The protected host drop-in shadows the generated ``MemoryHigh=1536M`` with 1G.
A producer or wake restores its floor later from inside its own process, but the
module imports in between run at the 1G throttle. The detector samples that
window: on 2026-11-30 00:53Z ``restore-readiness`` started at 00:53:21Z,
``wake-memory-floor`` reported RED at 00:53:25Z (1G for 3 s), and the producer's
own check only ran at 00:53:26Z. This module performs the same cgroup write as
``wake_memory.ensure_memory_high``, earlier, with stdlib only and no package
imports. It is deliberately silent and never raises: the later in-process
guard remains the authority and the detector keeps observing recurrence.
"""
from __future__ import annotations

import os
from pathlib import Path


FLOOR_BYTES = 1536 * 1024 * 1024
"""The declared floor. ``units`` derives both of its byte constants from this."""

WAKE_FLOOR_BYTES_BY_ROLE: dict[str, int] = {}
"""Per-role wake floors above the shared one; ``units.WAKE_MEMORY_HIGH_BY_ROLE``
declares the same (empty since 2026-12-25: discover 1792M exception reverted
after Dec 24 stalls above 1792M; the retention planner already streamed Dec 13
and the Dec 24 stalls were research/body/clock_bound.py on the full lane)."""


def floor_for_unit(unit: str) -> int:
    """The floor this unit's own cgroup must reach: its role exception, else the shared floor."""
    prefix, suffix = "mishe-wake@", ".service"
    if unit.startswith(prefix) and unit.endswith(suffix):
        role = unit[len(prefix):-len(suffix)]
        return WAKE_FLOOR_BYTES_BY_ROLE.get(role, FLOOR_BYTES)
    return FLOOR_BYTES


SPARE_TMP = "/var/tmp"
"""The spare drive's temp directory: its own filesystem, not the root drive."""


def spare_tmp_dir() -> Path | None:
    """The spare drive's temp directory when it is a separate, writable filesystem, else None.

    ``/tmp`` is on the root drive here, and a multi-hundred-MB write there
    (2026-12-14 04:11Z: a wake copied the 286 MB chat tape into ``/tmp``) blocks
    the fsync of every unit sharing that drive. Stdlib only: this runs before
    any package import.
    """
    spare = Path(SPARE_TMP)
    try:
        if os.path.ismount(spare) and os.access(spare, os.W_OK):
            return spare
    except OSError:
        pass
    return None


def point_temp_at_spare_drive() -> str | None:
    """Set ``TMPDIR`` to the spare drive for this unit and its children; the value when set.

    The operator's explicit ``TMPDIR`` wins, and nothing is set when the spare
    drive is not a separate writable filesystem, so this only moves temp off the
    root drive. Never raises: a unit must start even when this cannot.
    """
    spare = spare_tmp_dir()
    if spare is None or os.environ.get("TMPDIR"):
        return None
    os.environ["TMPDIR"] = str(spare)
    return str(spare)

GUARDED_PREFIXES = ("mishe-wake@", "mishe-producer-")
SLICE = "/mishe-plants.slice/"

CGROUP_FILE = "/proc/self/cgroup"
CGROUP_ROOT = "/sys/fs/cgroup"


def _own_cgroup() -> tuple[str, str] | None:
    """This process's guarded plant unit name and cgroup path, or None."""
    try:
        lines = Path(CGROUP_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        path = parts[2]
        if SLICE not in path:
            continue
        unit = path.rstrip("/").rsplit("/", 1)[-1]
        if unit.startswith(GUARDED_PREFIXES):
            return unit, path
    return None


def _byte_value(path: Path, name: str) -> int | None:
    """A cgroup control file as a byte count; ``max`` and read errors are None."""
    try:
        text = (path / name).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def own_control_dir() -> tuple[str, Path] | None:
    """The calling guarded unit's name and cgroup control directory, or None."""
    found = _own_cgroup()
    if found is None:
        return None
    unit, path = found
    return unit, Path(CGROUP_ROOT) / path.lstrip("/")


def raise_own_floor() -> dict:
    """Raise the calling unit's ``memory.high`` to the floor when it sits below.

    Never touches a hard ceiling below the floor, and never raises on a read or
    write failure. The record is returned for callers that keep evidence; this
    early call has no site home to write to, so the later producer/wake record
    remains the durable one.
    """
    record: dict[str, object] = {"unit": None, "before": None, "after": None, "applied": False}
    found = _own_cgroup()
    if found is None:
        record["reason"] = "not a guarded plant unit"
        return record
    unit, path = found
    record["unit"] = unit
    control = Path(CGROUP_ROOT) / path.lstrip("/")
    before = _byte_value(control, "memory.high")
    record["before"] = before
    record["after"] = before
    if before is None:
        record["reason"] = "memory.high unreadable"
        return record
    floor = floor_for_unit(unit)
    if before >= floor:
        return record
    maximum = _byte_value(control, "memory.max")
    if maximum is not None and maximum < floor:
        record["reason"] = "hard ceiling below the floor"
        return record
    try:
        (control / "memory.high").write_text(str(floor), encoding="utf-8")
    except OSError:
        record["reason"] = "memory.high not writable"
        return record
    after = _byte_value(control, "memory.high")
    record["after"] = after
    record["applied"] = after is not None and after >= floor
    return record

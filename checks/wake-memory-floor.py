#!/usr/bin/env python3
"""Detector: a running wake or producer sitting below its declared memory floor.

The gap this closes.  The generated wake and producer units declare
``MemoryHigh=1536M``, the protected catch-all drop-in
(``mishe-.service.d/zzzzzz-host-containment.conf``) declares ``MemoryHigh=1G``,
and a ``systemctl --user daemon-reload`` writes the drop-in's 1G back onto every
*running* unit's cgroup.  At 1G the engine is throttled at the mark and stalls
until its timeout throws the work away.  Measured 2026-11-10 (five 1800 s
timeouts) and 2026-11-18 (genome, health, rust-plan, senses and steward throttled
at 1G; host ``full`` PSI 39-61 % with 25 GiB free), and again at 03:32:21Z on
``mishe-wake@rust-plan.service``, peak 1076M, ``memory.events.local high``
118506.

``wake_memory.MemoryFloorGuard`` repairs that while the unit runs, and each wake
and producer records the revert and repair counters it saw.  Nothing read the
resulting state: the only detector for a throttled plant was host memory PSI,
which reported the 03:32 recurrence at 03:39 -- seven minutes after the throttle
began, and only because five units were throttled at once.

This check reads the live value instead of the intent.  It walks ``/proc`` for
processes whose cgroup is a leaf of the plant slice, keeps the leaves named
``mishe-wake@*.service`` or ``mishe-producer-*.service``, and reads each leaf's
own ``memory.high``.  A leaf counts only while it still has a process, because
systemd leaves the cgroup of a dead oneshot behind with whatever value it held
when it exited.

A low reading is re-read for ``--persist`` seconds before it is reported. The
guard's repair window is up to its two-second tick (``FLOOR_POLL_SECONDS``), so the
window must exceed it: at 3 s a reload that lands mid-window could still be waiting
for the next tick when the confirmation read ran, and a repair in progress was
reported as a fault (2026-12-15 01:52Z: health RED with memory.high=1G for 3 s while
its guard record shows every revert repaired). 5 s covers a tick plus the write, and
still lets a unit the guard is not repairing -- either the running release does not
contain the guard, or its cgroup write is failing -- read RED, naming the unit and
both values.

It never writes: no cgroup, no unit, no config.  A tree it cannot read, or a
floor it cannot learn, is UNKNOWN (exit 3), never a pass.  A leaf whose cgroup was
removed between /proc enumeration and the read is a oneshot that has exited: it is
skipped, not UNKNOWN, because cgroup v2 cannot remove a populated cgroup.

Exit status:
  0  GREEN   every guarded leaf still present at read time reads at least the floor
  2  RED     a leaf with a process reads below the floor for --persist seconds
  3  UNKNOWN the declared floor cannot be learned, the process tree cannot be
             enumerated, or a present guarded leaf's memory.high cannot be read
             (or is not a number) while it has processes

``--floor`` overrides the declared floor (bytes); without it the floor comes from
the running release's ``mishe_tauftauf.units.WAKE_MEMORY_HIGH_BYTES``.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time

GUARDED = (("mishe-wake@", ".service"), ("mishe-producer-", ".service"))
"""Unit-name prefixes the plant restores a floor for, and the suffix every one carries."""

SLICE = "/mishe-plants.slice/"
"""Every plant unit's leaf is below this slice; a process elsewhere is not this check's business."""

PROC = pathlib.Path("/proc")

PERSIST_DEFAULT = 5.0
"""Seconds a low reading must survive: longer than the guard's ``FLOOR_POLL_SECONDS`` tick."""

STALL_WINDOW_DEFAULT = 300.0
"""Seconds after a unit's memory evidence is written in which its guard events are still read."""

STALL_GAP_DEFAULT = 10.0
"""A guard tick gap above this many seconds means the repair thread missed five 2 s polls."""


def _load_declared(home: pathlib.Path | None = None):
    """The running release's ``units`` module, or Undecidable when it cannot be read."""
    try:
        from mishe_tauftauf import units
        return units
    except Exception as first:
        if home is None:
            raise Undecidable(f"cannot learn the declared floor: {type(first).__name__}: {first}") from first
        release = pathlib.Path(home) / "runtime" / "current" / "src"
        if not release.is_dir():
            raise Undecidable(f"cannot learn the declared floor: {first}; {release} is not a directory") from first
        sys.path.insert(0, str(release))
        try:
            from mishe_tauftauf import units
            return units
        except Exception as exc:
            raise Undecidable(f"cannot learn the declared floor: {type(exc).__name__}: {exc}") from exc


def declared_floor(home: pathlib.Path | None = None) -> int:
    """The shared floor the unit generator declares, from the bytes this plant runs."""
    value = int(_load_declared(home).WAKE_MEMORY_HIGH_BYTES)
    if value <= 0:
        raise Undecidable(f"the declared floor is not a positive byte count: {value}")
    return value


def declared_floors(home: pathlib.Path | None = None) -> dict:
    """Per-unit floors: every role's declared MemoryHigh, producers at the shared floor.

    A wake role with an exception (``units.WAKE_MEMORY_HIGH_BY_ROLE``) must sit
    at its own higher floor; judging it against the shared floor would pass a
    discover wake that fell back to 1536M and stalls again.
    """
    units = _load_declared(home)
    floors = {}
    for role, declared in getattr(units, "WAKE_MEMORY_HIGH_BY_ROLE", {}).items():
        value = int(str(declared).rstrip("M")) * 1024 * 1024
        prefix = getattr(units, "WAKE_UNIT_PREFIX", "mishe-wake@")
        floors[f"{prefix}{role}.service"] = value
    return floors


def floor_for(unit: str, floor, exceptions: dict | None = None) -> int:
    """The floor one unit leaf is judged against."""
    if exceptions and unit in exceptions:
        return int(exceptions[unit])
    return int(floor)


class Undecidable(Exception):
    """The question cannot be decided from here; the answer is UNKNOWN."""


def cgroup_root(mountinfo: pathlib.Path = pathlib.Path("/proc/self/mountinfo")) -> pathlib.Path:
    """Where cgroup v2 is mounted, because ``/proc`` cgroup paths are relative to it."""
    try:
        text = mountinfo.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise Undecidable(f"cannot read {mountinfo}: {exc}") from exc
    for line in text.splitlines():
        after, _, fstype = line.partition(" - ")
        if fstype.split(" ", 1)[0] != "cgroup2":
            continue
        point = after.split()[4] if len(after.split()) > 4 else ""
        if point:
            return pathlib.Path(point)
    raise Undecidable("no cgroup2 mount is listed")


def guarded_leaves(root: pathlib.Path = PROC) -> dict[str, pathlib.Path]:
    """Map every guarded unit leaf that has at least one process to its cgroup path."""
    leaves: dict[str, pathlib.Path] = {}
    mount = cgroup_root()
    try:
        procs = list(root.iterdir())
    except OSError as exc:
        raise Undecidable(f"cannot enumerate {root}: {exc}") from exc
    for proc in procs:
        if not proc.name.isdigit():
            continue
        try:
            lines = (proc / "cgroup").read_text(encoding="utf-8", errors="replace").splitlines()
        except (FileNotFoundError, ProcessLookupError):
            continue  # the process exited between the listing and the read
        except OSError as exc:
            raise Undecidable(f"cannot read {proc / 'cgroup'}: {exc}") from exc
        for line in lines:
            fields = line.split(":", 2)
            if len(fields) != 3 or not fields[0].startswith("0"):
                continue  # only the cgroup v2 (unified) entry names the cgroup path
            path = fields[2].strip()
            prefix, slice_sep, rest = path.rpartition(SLICE)
            if not slice_sep:
                continue  # not inside the plant slice
            leaf = rest.split("/", 1)[0]
            if leaf and leaf.endswith(GUARDED[0][1]) and leaf.startswith(tuple(p for p, _ in GUARDED)):
                # The leaf's own cgroup, never a child's. A process nested under the unit
                # (``.../mishe-wake@health.service/sub``) is judged by its leaf, so the entry
                # must stop at the leaf name; ``/sub`` carries a different ``memory.high``,
                # and storing its path would also make the answer depend on /proc order.
                leaves[leaf] = mount / (prefix + SLICE + leaf).lstrip("/")
    return leaves


GONE = object()
"""A leaf enumerated from /proc whose cgroup was removed before its memory.high was read."""


def read_high(cgroup: pathlib.Path):
    """The leaf's own memory.high in bytes, or a marker for gone / unreadable.

    A missing memory.high is only a vanished leaf if the cgroup directory is also
    absent. A present or unstatable directory remains UNKNOWN. cgroup v2 cannot
    remove a populated cgroup, so a vanished leaf is not a floor fault. Other
    read errors and non-numeric values such as ``max`` also remain UNKNOWN.
    """
    try:
        text = (cgroup / "memory.high").read_text(encoding="utf-8").strip()
    except (FileNotFoundError, ProcessLookupError):
        try:
            cgroup.stat()
        except (FileNotFoundError, ProcessLookupError):
            return GONE
        except OSError:
            return None
        return None
    except OSError:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def inspect(leaves: dict[str, pathlib.Path], floor, exceptions: dict | None = None) -> list[dict]:
    """Read every guarded leaf once, naming the ones below its own floor."""
    rows = []
    for unit, cgroup in sorted(leaves.items()):
        high = read_high(cgroup)
        gone = high is GONE
        want = floor_for(unit, floor, exceptions)
        rows.append({"unit": unit, "cgroup": cgroup, "floor": want,
                     "high": None if gone else high, "gone": gone,
                     "unreadable": high is None,
                     "below": isinstance(high, int) and high < want})
    return rows


def stalled_guards(home, *, now: float, window: float = STALL_WINDOW_DEFAULT,
                   max_gap: float = STALL_GAP_DEFAULT) -> list[dict]:
    """Recent wake/producer guard evidence whose tick gap shows a stalled repair thread.

    The live scan can miss a lowered window between its 120 s runs. Each guard records
    the tick gap before every revert it saw, so a thread starved for tens of seconds
    leaves its own evidence in the unit's ``.memory.json`` written at exit. Unreadable
    or malformed side files are skipped; the live reading remains authoritative.
    """
    if home is None:
        return []
    found = []
    for directory in (home / "wakes", home / "signals"):
        if not directory.is_dir():
            continue
        for path in directory.glob("*.memory.json"):
            try:
                if abs(now - path.stat().st_mtime) > window:
                    continue
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            guard = record.get("guard") if isinstance(record, dict) else None
            if not isinstance(guard, dict):
                continue
            events = guard.get("events")
            if not isinstance(events, list):
                continue
            for event in events:
                if not isinstance(event, dict):
                    continue
                gap = event.get("gap")
                if (isinstance(gap, (int, float)) and not isinstance(gap, bool)
                        and gap > max_gap):
                    found.append({"unit": str(guard.get("unit") or path.stem),
                                  "gap": float(gap), "at": event.get("at"),
                                  "path": str(path)})
    return sorted(found, key=lambda item: item["gap"], reverse=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=pathlib.Path, help="site home; accepted for the runner's argv")
    parser.add_argument("--floor", type=int, default=None, help="expected memory.high in bytes")
    parser.add_argument("--persist", type=float, default=PERSIST_DEFAULT,
                        help="seconds a low reading must survive to count as a fault; "
                             "must exceed the guard's two-second repair tick")
    parser.add_argument("--stall-window", type=float, default=STALL_WINDOW_DEFAULT,
                        help="seconds after a unit's memory evidence is written to read its guard events")
    parser.add_argument("--stall-gap", type=float, default=STALL_GAP_DEFAULT,
                        help="guard tick gap in seconds that counts as a stalled repair thread")
    args = parser.parse_args(argv)
    try:
        floor = args.floor if args.floor is not None else declared_floor(args.home)
        exceptions = {} if args.floor is not None else declared_floors(args.home)
        leaves = guarded_leaves()
    except Undecidable as exc:
        print(f"wake-memory-floor: {exc}", file=sys.stderr)
        return 3
    first = [row for row in inspect(leaves, floor, exceptions) if not row["gone"]]
    suspects = [row for row in first if row["below"]]
    unreadable = [row for row in first if row["unreadable"]]
    if suspects:
        time.sleep(max(0.0, args.persist))
        # Re-enumerate /proc: a short-lived producer sampled below floor can finish
        # during the confirmation window. Its removed cgroup reads as GONE from the
        # stale first snapshot and was mis-reported as "unreadable while it has
        # processes" (17:26Z RED). A unit still present here is genuinely running, so
        # an unreadable confirmation on it stays UNKNOWN (8ad00645, 2f79198e).
        try:
            live = guarded_leaves()
        except Undecidable as exc:
            print(f"wake-memory-floor: {exc}", file=sys.stderr)
            return 3
        again = {row["unit"]: row for row in inspect(live, floor, exceptions) if not row["gone"]}
        still_below = []
        for row in suspects:
            if row["unit"] not in live:
                continue  # the unit's last process exited: a finished oneshot, no floor to violate
            reread = again.get(row["unit"])
            if reread is None or reread["unreadable"]:
                # A below-floor reading that stays but turns unreadable on
                # confirmation remains UNKNOWN; it must not become a pass (8ad00645).
                unreadable.append(reread or row)
            elif reread["below"]:
                still_below.append(reread)
        suspects = still_below
    if suspects:
        # A confirmed low floor determines RED. Report it before another
        # /proc scan for unreadable units can fail.
        for row in suspects:
            print(f"wake-memory-floor: RED {row['unit']} memory.high={row['high']} below the "
                  f"declared floor {row['floor']} for {args.persist:g}s", file=sys.stderr)
        return 2
    if unreadable:
        # A oneshot whose last process exits between the /proc listing and the
        # memory.high read has no cgroup left to judge (2026-11-29 12:21Z: the
        # host-capacity oneshot exited mid-check and read as unreadable). Re-enumerate
        # and drop only units that have left /proc; one still running with an
        # unreadable memory.high stays UNKNOWN.
        try:
            present_now = guarded_leaves()
        except Undecidable as exc:
            print(f"wake-memory-floor: {exc}", file=sys.stderr)
            return 3
        finished = {row["unit"] for row in unreadable if row["unit"] not in present_now}
        unreadable = [row for row in unreadable if row["unit"] not in finished]
        first = [row for row in first if row["unit"] not in finished]
    if unreadable:
        for row in unreadable:
            print(f"wake-memory-floor: {row['unit']} memory.high is unreadable while it has "
                  f"processes ({row['cgroup']})", file=sys.stderr)
        return 3
    stalled = stalled_guards(args.home, now=time.time(),
                             window=args.stall_window, max_gap=args.stall_gap)
    if stalled:
        for row in stalled:
            print(f"wake-memory-floor: RED {row['unit']} guard tick gap {row['gap']:.1f}s "
                  f"before repairing (evidence {row['path']})", file=sys.stderr)
        return 2
    print(f"wake-memory-floor: GREEN {len(first)} guarded unit(s) at or above {floor} "
          f"({', '.join(r['unit'] for r in first) or 'none running'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

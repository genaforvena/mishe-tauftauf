"""Boundary adapter: decodes the host pressure and scan write-byte samples appended to each scan stage line.

discovery.py records one stage line per scan step. The kernel's PSI files (``/proc/pressure/*``) and the
scan process's own ``/proc/self/io`` are external text representations, so they are read and decoded here
and nowhere else; discovery.py only receives the finished ``| wbytes=... psi_mem=... psi_io=...`` suffix.
"""
from __future__ import annotations

from pathlib import Path

from . import cgroup_self_text

PRESSURE_DIR = Path("/proc/pressure")
SELF_IO = Path("/proc/self/io")
OWN_CGROUP_FILE = Path("/proc/self/cgroup")
CGROUP_ROOT = Path("/sys/fs/cgroup")


def parse_psi(text: str) -> str:
    """A PSI body as ``avg10/total`` for ``some``, then ``avg10/total`` for ``full`` after ``/``.

    ``avg10`` is a decaying average over the last ten seconds, not a counter: two samples cannot
    be subtracted to get the pressure one stage saw (the average falls whenever the host quiets
    down, which made the snapshot delta read None on 42 of 90 cost rows). ``total`` is the
    cumulative stall microseconds and does add up, so the stage delta uses it and keeps ``avg10``
    only as the instantaneous level at each marker.

    Raises ValueError/IndexError on a malformed body; the caller turns that into ``?``."""
    lines = text.splitlines()

    def field(line: str, key: str) -> str:
        return dict(item.split("=", 1) for item in line.split()[1:]).get(key, "?")

    some = field(lines[0], "avg10") + "/" + field(lines[0], "total")
    if len(lines) < 2:
        # Keep the field count fixed so a reader can tell this from the two-field avg10-only
        # sample written before the totals were recorded.
        return some + "/?/?"
    return some + "/" + field(lines[1], "avg10") + "/" + field(lines[1], "total")



def parse_write_bytes(text: str) -> int:
    """The ``write_bytes:`` counter of a /proc/<pid>/io body."""
    return next(int(line.split()[1]) for line in text.splitlines() if line.startswith("write_bytes:"))


def parse_host_sample(text: str | None) -> dict:
    """The host sample that trails one stage line (``wbytes=N psi_mem=… psi_io=…``) as numbers.

    A field that is absent or not a number (the ``?`` an unreadable file yields) reads as None,
    so a caller can tell "not measured" from a measured zero. Each pressure is a pair per line:
    ``[some avg10, some total, full avg10, full total]``, in that order. A stage line written
    before the totals were sampled carries only ``avg10`` per line, and its totals read None.
    """
    fields: dict[str, str] = {}
    for item in (text or "").split():
        key, _, value = item.partition("=")
        fields[key] = value

    def number(value: str | None) -> float | None:
        try:
            return float(value) if value is not None else None
        except ValueError:
            return None

    def psi(value: str | None) -> list[float | None]:
        # [some avg10, some total, full avg10, full total]. A two-field sample predates the
        # totals and carries only avg10 for some and full, so its totals read unknown.
        parts = (value or "?").split("/")
        if len(parts) == 2:
            return [number(parts[0]), None, number(parts[1]), None]
        parts += ["?"] * (4 - len(parts))
        return [number(part) for part in parts]

    write_bytes = fields.get("wbytes")

    def count(value: str | None) -> int | None:
        return int(value) if value is not None and value.isdigit() else None

    return {
        "wbytes": count(write_bytes),
        "psi_mem": psi(fields.get("psi_mem")),
        "psi_io": psi(fields.get("psi_io")),
        "cg_psi_mem": psi(fields.get("cg_psi_mem")),
        "cg_psi_cpu": psi(fields.get("cg_psi_cpu")),
        "cg_mem_high": count(fields.get("cg_mem_high")),
        "cg_mem_max": count(fields.get("cg_mem_max")),
    }


def stage_deltas(start: dict, done: dict) -> dict:
    """What one stage consumed: its write-byte total and each pressure's stall-microsecond total.

    The pressure deltas come from PSI ``total`` (cumulative stall time), never ``avg10``: avg10 is
    a decaying ten-second average, so subtracting two samples gives a negative number whenever
    the host quieted down (42 of 90 snapshot rows lost psi_mem_some that way, and the field read
    None as if it had never been measured). Each value is None when either sample lacks it or a
    counter went backwards (a reset between the samples), never a zero standing in for missing
    evidence.
    """
    def delta(before, after):
        if before is None or after is None or after < before:
            return None
        return round(after - before, 2)

    def psi_delta(key: str, index: int):
        before = (start.get(key) or [None, None, None, None])[index]
        after = (done.get(key) or [None, None, None, None])[index]
        return delta(before, after)

    return {
        "wbytes": delta(start.get("wbytes"), done.get("wbytes")),
        "psi_mem_some_us": delta(start["psi_mem"][1], done["psi_mem"][1]),
        "psi_mem_full_us": delta(start["psi_mem"][3], done["psi_mem"][3]),
        "psi_io_some_us": delta(start["psi_io"][1], done["psi_io"][1]),
        "psi_io_full_us": delta(start["psi_io"][3], done["psi_io"][3]),
        # The calling cgroup's own pressure (the readings-service cgroup, a descendant of
        # the plants slice), not the host-wide /proc/pressure files: this separates the
        # scan's own memory/CPU stalls from background pressure shared across plants.
        "cg_psi_mem_some_us": psi_delta("cg_psi_mem", 1),
        "cg_psi_mem_full_us": psi_delta("cg_psi_mem", 3),
        "cg_psi_cpu_some_us": psi_delta("cg_psi_cpu", 1),
        "cg_psi_cpu_full_us": psi_delta("cg_psi_cpu", 3),
    }


def memory_events_delta(start_host: str | None, done_host: str | None) -> dict:
    """The calling cgroup's ``memory.events`` high/max counts consumed across the snapshot.

    Each counter is None when either stage line lacks it, its token is ``?`` (unreadable), or
    the count went backwards (the cgroup was recreated). ``reason`` names those gaps; a
    measured zero delta is a real 0 and keeps ``reason`` None.
    """
    result: dict[str, object] = {"high": None, "max": None, "reason": None}
    if start_host is None or done_host is None:
        result["reason"] = "snapshot stage markers missing"
        return result
    start = parse_host_sample(start_host)
    done = parse_host_sample(done_host)
    reasons: list[str] = []
    for key, field in (("high", "cg_mem_high"), ("max", "cg_mem_max")):
        before, after = start[field], done[field]
        if before is None or after is None:
            reasons.append(f"{key} unreadable")
        elif after < before:
            reasons.append(f"{key} counter reset")
        else:
            result[key] = after - before
    if reasons:
        result["reason"] = "; ".join(reasons)
    return result


def _tape_bytes(events: dict[str, tuple[float, float, str]]) -> int | None:
    """The tape size one scan reported before its snapshot read, or None when it did not.

    ``stage:snapshot:tape-bytes=N`` carries N in the event text (None when the stat failed),
    so a row can hold it after the trace is deleted and wbytes stays readable against the tape.
    """
    for event in events:
        if event.startswith("stage:snapshot:tape-bytes="):
            value = event.removeprefix("stage:snapshot:tape-bytes=")
            return int(value) if value.isdigit() else None
    return None


def snapshot_timing(trace_text: str) -> dict:
    """Snapshot stage seconds and whole-scan seconds from one scan's stage trace.

    Each line is ``<epoch> +<elapsed>s <event> | <host sample>``; the stage events are the ones
    discovery.py writes. Missing stage events read as None rather than failing the caller.

    ``local_readings_s`` times the ``stage:local-readings`` window, which holds the git-backed
    readings (head-rewinds, disk trend, space light). A slow scan's cost sits there as often as in
    the snapshot, and the snapshot-only timing record cannot show it (2026-11-30: three readings
    runs cut at 300 s, the stopped ones naming ``stage:snapshot`` and ``_head_rewinds`` in turns).

    ``total_s`` is the last event's elapsed time, so ``pre_snapshot_s`` (the snapshot start's
    elapsed) and ``post_snapshot_s`` (``total_s`` minus the snapshot's end) are the scan time
    outside the two measured stages, and ``largest_gap`` names the widest window between any two
    consecutive events with its seconds. A scan whose total is far above its stages shows which
    unwatched window holds the cost, which is how the 2026-12-20 20:33Z scan (85.9 s total,
    9.3 s snapshot, 2.9 s local-readings) reads without its trace.
    """
    events: dict[str, tuple[float, float, str]] = {}
    for line in trace_text.splitlines():
        parts = line.split(" ", 2)
        if len(parts) < 3:
            continue
        event, _, host = parts[2].partition(" | ")
        events[event] = (float(parts[1].removeprefix("+").removesuffix("s")), float(parts[0]), host)
    start = events.get("stage:snapshot:start")
    done = events.get("stage:snapshot:done")
    tape_done = events.get("stage:snapshot:tape-read:done")
    verify_done = events.get("stage:snapshot:verify-child:done")
    combined_done = events.get("stage:snapshot:combined-pass:done")
    local_start = events.get("stage:local-readings:start")
    local_done = events.get("stage:local-readings:done")
    total = max((elapsed for elapsed, _, _ in events.values()), default=None)
    largest = _largest_gap(events)
    return {
        "snapshot_tape_bytes": _tape_bytes(events),
        "snapshot_started_at": start[1] if start else None,
        "snapshot_finished_at": done[1] if done else None,
        "snapshot_memory_events": memory_events_delta(start[2] if start else None,
                                                      done[2] if done else None),
        "snapshot_s": round(done[0] - start[0], 3) if start and done else None,
        "snapshot_tape_read_s": None if combined_done else (
            round(tape_done[0] - start[0], 3) if start and tape_done else None),
        "snapshot_verify_child_s": None if combined_done else (
            round(verify_done[0] - tape_done[0], 3) if tape_done and verify_done else None),
        "local_readings_s": (round(local_done[0] - local_start[0], 3)
                             if local_start and local_done else None),
        "total_s": round(total, 3) if total is not None else None,
        # pre/post are the scan's time outside the snapshot; largest_gap names the widest
        # window between two events, so on a scan with no inner markers it repeats the
        # snapshot span. Read a gap equal to the snapshot as "no finer evidence", not a cost.
        "pre_snapshot_s": round(start[0], 3) if start else None,
        "post_snapshot_s": (round(total - done[0], 3)
                            if done and total is not None else None),
        "largest_gap": largest,
        "snapshot_start_host": start[2] if start else None,
        "snapshot_done_host": done[2] if done else None,
        "snapshot_cost": (stage_deltas(parse_host_sample(start[2]), parse_host_sample(done[2]))
                          if start and done else None),
    }


def _largest_gap(events: dict[str, tuple[float, float, str]]) -> dict | None:
    """The widest window between consecutive trace events: ``{"from", "to", "seconds"}``.

    Stage lines are emitted at stage boundaries only, so a gap is time spent between two named
    stages (or inside a stage with no inner markers). The labels are the events on either side,
    so a reader can tell a snapshot-internal gap from one in an unlabelled region. None when
    fewer than two events parsed."""
    # Sort by elapsed only, keeping trace order for ties: elapsed is rounded to 3 decimals, so a
    # stage's :done and the next :start often share a millisecond. Sorting by (elapsed, event)
    # put the alphabetical successor first and named the gap with the next stage's marker (e.g.
    # local-readings:start -> body-network-readings:start) even though :done was recorded.
    order = sorted(((elapsed, event) for event, (elapsed, _, _) in events.items()),
                   key=lambda item: item[0])
    if len(order) < 2:
        return None
    (before, from_event), (after, to_event) = max(
        zip(order, order[1:]), key=lambda pair: pair[1][0] - pair[0][0])
    return {"from": from_event, "to": to_event, "seconds": round(after - before, 3)}


def _psi(name: str) -> str:
    try:
        return parse_psi((PRESSURE_DIR / name).read_text(encoding="ascii"))
    except (OSError, IndexError, ValueError):
        return "?"


def _write_bytes() -> int | str:
    try:
        return parse_write_bytes(SELF_IO.read_text(encoding="ascii"))
    except (OSError, StopIteration, ValueError, IndexError):
        return "?"


def _own_cgroup_dir() -> Path | None:
    """The directory of the calling process's cgroup v2, or None when unreadable."""
    try:
        rel = cgroup_self_text.parse_own_cgroup(OWN_CGROUP_FILE.read_text(encoding="utf-8"))
    except OSError:
        return None
    if rel is None:
        return None
    return CGROUP_ROOT / cgroup_self_text.relative_cgroup_path(rel)


def _cgroup_memory_events(cg_dir: Path | None) -> str:
    """The calling cgroup's memory.events high/max counts, or ``?`` when either is unreadable.

    The readings producer runs the scan in its own service cgroup, so /proc/self/cgroup is
    the readings-service cgroup. The counts are cumulative kernel counters; the snapshot
    timing row stores their delta across the snapshot.
    """
    unknown = "cg_mem_high=? cg_mem_max=?"
    if cg_dir is None:
        return unknown
    try:
        events = cgroup_self_text.parse_memory_events(
            (cg_dir / "memory.events").read_text(encoding="utf-8"))
    except OSError:
        return unknown

    def text(value: int | None) -> str:
        return str(value) if value is not None else "?"

    return f"cg_mem_high={text(events.get('high'))} cg_mem_max={text(events.get('max'))}"


def _cgroup_pressure(cg_dir: Path | None, filename: str) -> str:
    """The calling cgroup's own PSI body (``memory.pressure``/``cpu.pressure``), or ``?``."""
    if cg_dir is None:
        return "?"
    try:
        return parse_psi((cg_dir / filename).read_text(encoding="ascii"))
    except (OSError, IndexError, ValueError):
        return "?"


def stage_suffix() -> str:
    """Host pressure, cumulative write accounting and cgroup counters for each scan stage line.

    ``wbytes`` includes writes charged to the scan and its reaped children. A stage delta
    can include a child's earlier writes if it was reaped during that stage. The sample
    omits ``cancelled_write_bytes`` and can include writes that never reach storage.
    Each pressure is ``avg10/total`` for ``some`` then for ``full``: ``avg10`` is the host's
    ten-second level, and ``total`` (cumulative stall microseconds) is what a stage delta
    subtracts. ``cg_mem_high``/``cg_mem_max`` are the calling
    cgroup's cumulative memory.events high/max counts, sampled at the same marker so the
    snapshot row can carry their delta. ``cg_psi_mem``/``cg_psi_cpu`` are the calling
    cgroup's own ``memory.pressure``/``cpu.pressure`` bodies in the same encoding, so the
    snapshot row can separate the scan's own stalls from host-wide pressure shared with
    other plants.
    An unreadable file yields ``?`` and the scan continues.
    """
    cg_dir = _own_cgroup_dir()
    return (f"| wbytes={_write_bytes()} psi_mem={_psi('memory')} psi_io={_psi('io')} "
            f"{_cgroup_memory_events(cg_dir)} "
            f"cg_psi_mem={_cgroup_pressure(cg_dir, 'memory.pressure')} "
            f"cg_psi_cpu={_cgroup_pressure(cg_dir, 'cpu.pressure')}")

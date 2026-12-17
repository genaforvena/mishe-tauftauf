#!/usr/bin/env python3
"""Detector: the plant slice is CPU-throttled by its own quota (cause, not symptom).

On 2026-12-06 the plant's producers hit TimeoutStartSec (60 s) while waiting for CPU.
The slice quota was binding: the kernel throttled it in most periods. No signal saw
that cause; producers only reported their own "Failed with result 'timeout'" after the
fact. This check reads the cumulative cpu.stat counters of the plant slice and reports
the share of enforcement periods in which the quota bound, measured between this run
and the previous one. It reports cpu.max from the same sample because the configured
quota can change independently of the stored sample history, and, when it is told the
machine's CPU count, the slice's average CPU use next to its real budget (the smaller of
that count and the quota): a quota that binds while the slice uses far less than its
budget is mis-sized, not overloaded.

State: one JSON file (--state) holding the previous sample, including the slice's
cumulative cpu.pressure `full` total, so the next run can measure the exact stall share
over the gap instead of relying on the kernel's decaying averages. The first run, a
stale previous sample, or counters that went backwards are UNKNOWN, never GREEN.

Exit status:
  0  quota bound in less than FAIL_FRACTION of the periods since the last sample, or it
     bound while the slice stayed well under its own quota and stalled nothing, or a
     lone below-saturation stall (first of STALLS_REQUIRED consecutive stalls, counted
     in the saved `stall_run`; saturated, unreadable-pressure and unknown-usage stalls
     FAIL at once)
  2  quota bound in at least FAIL_FRACTION of the periods and the slice is starved:
     saturated at its quota, or runnable work is stalled (cpu.pressure full avg300
     or the share over the sample gap at least STALL_PRESSURE; avg10 alone counts
     only when no sample-gap share is available), or the pressure file is unreadable;
     a below-saturation stall FAILs only on the STALLS_REQUIRED-th consecutive gap
  3  undecidable: no previous sample, stale sample, or the cgroup cannot be read
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

PLANTS_SLICE = "mishe-plants.slice"
ACTIVE_STATES = ("active", "activating", "deactivating", "reloading")
UNIT_SHOW_PROPERTIES = ("Id", "CPUUsageNSec", "ActiveState", "Slice",
                        "ActiveEnterTimestampMonotonic", "InactiveEnterTimestampMonotonic")

# Provisional threshold: 2026-12-06 the slice was throttled in most periods during
# producer timeouts. Tune from the recorded series; it is not yet a grounded number.
FAIL_FRACTION = 0.25
# A quota below the machine's CPU count binds on any workload that wants more, so the
# share alone is not starvation (measured 2026-12-08: 70% of periods bound, 6% full
# avg10 pressure). A slice using at least SATURATED_FRACTION of its quota, or one whose
# runnable work stalls, is the starved case the 2026-12-06 incident showed.
SATURATED_FRACTION = 0.9
# Provisional, like FAIL_FRACTION: the incident's pressure series was not retained.
STALL_PRESSURE = 10.0
# A single stalled gap FAILs immediately when the slice is saturated (avg at
# SATURATED_FRACTION of quota), when pressure is unreadable, or when usage is
# unknown (avg is None) -- none of those can rule out starvation. A lone stall
# below saturation, judged on the exact gap window, is recorded as a first
# stall and reads OK; only the second consecutive stalled gap FAILs. Measured
# 2026-12-15: 94 RED samples in 24 h fell in 42 runs, 28 of them singletons,
# with no producer timeout in the window; the verdict flipped RED/GREEN every
# 2 min on wake/view bursts. Same shape as host-load-tripwire.py's
# PRESSURE_RUNS_REQUIRED=2. A gap far larger than the 2-min timer cadence, or a
# quota change, breaks consecutiveness (previous sample is not the last run).
STALLS_REQUIRED = 2
CONSECUTIVE_MAX_GAP_S = 600.0
DEFAULT_SLICE = (
    "/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/"
    "mishe.slice/mishe-plants.slice"
)
MAX_SAMPLE_GAP_S = 900.0



def visible_cpus() -> int:
    """CPUs this process may run on (cgroup cpuset and taskset), not the host's total.

    `os.cpu_count()` is the host count; a task confined to fewer CPUs should read the
    smaller set, or the "used X of N cpus" line overstates headroom. Measured here
    2026-12-08: both read 16 (affinity ffff), so the live line was not inflated.
    """
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:  # pragma: no cover - POSIX-only fallback
        return os.cpu_count() or 1


def default_slice() -> str:
    return DEFAULT_SLICE.format(uid=os.getuid())


def read_cpu_stat(slice_dir: str) -> dict[str, int] | None:
    try:
        with open(os.path.join(slice_dir, "cpu.stat")) as handle:
            values = {}
            for line in handle:
                parts = line.split()
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    values[parts[0]] = int(parts[1])
    except OSError:
        return None
    needed = ("nr_periods", "nr_throttled", "throttled_usec")
    if not all(key in values for key in needed):
        return None
    return {key: values[key] for key in needed + ("usage_usec",) if key in values}


def read_quota(slice_dir: str) -> str | None:
    try:
        with open(os.path.join(slice_dir, "cpu.max")) as handle:
            return handle.read().strip()
    except OSError:
        return None


def read_pressure(slice_dir: str) -> dict[str, float] | None:
    """PSI `full`/`some` avg10, avg300 and cumulative totals of the slice, or None when unreadable.

    `full` is the share of time every runnable task was stalled, so it separates a
    quota that binds harmfully from one that binds on short bursts while work flows.
    avg300 is the 5-minute average: avg10 reads 0 between throttled bursts, and a
    sample period of 2-7 minutes is closer to avg300 than to avg10. The `total`
    microseconds let the next sample measure the exact share over the gap between
    two samples (`*_total` keys), which the decaying averages cannot.
    """
    values = {}
    try:
        with open(os.path.join(slice_dir, "cpu.pressure")) as handle:
            for line in handle:
                parts = line.split()
                if len(parts) >= 2 and parts[0] in ("some", "full"):
                    for field in parts[1:]:
                        key, _, raw = field.partition("=")
                        if key in ("avg10", "avg300"):
                            values[parts[0] + ("" if key == "avg10" else "300")] = float(raw)
                        elif key == "total":
                            values[parts[0] + "_total"] = float(raw)
    except (OSError, ValueError):
        return None
    return values or None


def read_child_usage(slice_dir: str) -> dict[str, int] | None:
    """usage_usec per child cgroup (the slice itself as ""), or None when unreadable.

    A throttled slice cannot say which of its units wanted the CPU; the children's
    cumulative usage between two samples can, so the FAIL names the consumers to check.
    """
    try:
        names = os.listdir(slice_dir)
    except OSError:
        return None
    usage = {"": _usage_usec(slice_dir)}
    for name in names:
        path = os.path.join(slice_dir, name)
        if os.path.isdir(path):
            value = _usage_usec(path)
            if value is not None:
                usage[name] = value
    if usage[""] is None:
        return None
    return usage


def _usage_usec(directory: str) -> int | None:
    try:
        with open(os.path.join(directory, "cpu.stat")) as handle:
            for line in handle:
                key, _, raw = line.partition(" ")
                if key == "usage_usec" and raw.strip().isdigit():
                    return int(raw)
    except OSError:
        return None
    return None


def read_unit_usage(run=None) -> dict[str, dict] | None:
    """Per-unit CPU accounting for loaded user units assigned to mishe-plants.slice.

    The children listing in the state only holds units that still exist at the sample;
    a producer or wake that started and exited between two samples is gone from it, and
    its CPU shows only as "unattributed". systemd keeps each loaded unit's last
    activation CPUUsageNSec and its Slice after it goes inactive, so a second sample's
    counter difference recovers that exited CPU. Slice is the unit's configured slice
    and is empty for transient units outside it, so it also excludes them exactly.

    Returns None when systemctl cannot be read: attribution is then unavailable, never
    treated as zero.
    """
    runner = run or subprocess.run
    try:
        listed = runner(["systemctl", "--user", "list-units", "--all", "--type=service,scope",
                         "--no-legend", "--plain"], capture_output=True, text=True, timeout=10)
        if listed.returncode != 0:
            return None
        names = [line.split()[0] for line in listed.stdout.splitlines() if line.split()]
        if not names:
            return {}
        shown = runner(["systemctl", "--user", "show", *names,
                        "--property=" + ",".join(UNIT_SHOW_PROPERTIES)],
                       capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if shown.returncode != 0:
        return None
    units: dict[str, dict] = {}
    for block in shown.stdout.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key] = value.strip()
        name = fields.get("Id")
        if not name or fields.get("Slice") != PLANTS_SLICE:
            continue
        cpu = fields.get("CPUUsageNSec", "")
        if not cpu.isdigit():
            continue
        ended = fields.get("InactiveEnterTimestampMonotonic", "0")
        started = fields.get("ActiveEnterTimestampMonotonic", "0")
        units[name] = {
            "cpu": int(cpu),
            "active": fields.get("ActiveState") in ACTIVE_STATES,
            "started": int(started) if started.isdigit() else 0,
            "ended": int(ended) if ended.isdigit() else 0,
        }
    return units


def attribute_unit_cpu(previous: dict, current: dict, gap: float,
                       current_children: dict | None) -> dict[str, float]:
    """CPU-seconds per unit over the gap for units systemd still accounts for.

    Pure: uses the "units" maps stored in two samples. Units present in
    `current_children` are already attributed by the cgroup counter and are skipped.
    CPUUsageNSec accumulates within one activation and resets on the next start;
    ActiveState "activating" is a oneshot's live run, whose InactiveEnterTimestampMonotonic
    still names the previous run's end until it finishes.
    """
    before = previous.get("units") if isinstance(previous, dict) else None
    after = current.get("units") if isinstance(current, dict) else None
    previous_mono = previous.get("mono") if isinstance(previous, dict) else None
    if not isinstance(before, dict) or not isinstance(after, dict):
        return {}
    if not isinstance(previous_mono, (int, float)) or isinstance(previous_mono, bool):
        return {}
    if gap <= 0:
        return {}
    children = current_children if isinstance(current_children, dict) else {}
    elapsed: dict[str, float] = {}
    for name, cur in after.items():
        if not isinstance(cur, dict) or name in children:
            continue
        cpu = cur.get("cpu")
        ended = cur.get("ended")
        active = bool(cur.get("active"))
        if not isinstance(cpu, int) or isinstance(cpu, bool):
            continue
        ended = ended if isinstance(ended, (int, float)) and not isinstance(ended, bool) else 0
        prev = before.get(name)
        if not isinstance(prev, dict):
            # Not in the previous listing: count it if it ran or is running inside the gap.
            if active or ended / 1e6 >= float(previous_mono):
                elapsed[name] = cpu
            continue
        p_cpu = prev.get("cpu")
        if not isinstance(p_cpu, int) or isinstance(p_cpu, bool):
            p_cpu = 0
        p_active = bool(prev.get("active"))
        p_ended = prev.get("ended")
        p_ended = p_ended if isinstance(p_ended, (int, float)) and not isinstance(p_ended, bool) else 0
        if p_active and active:
            # Same run, unless a previous run ended and a new activation is running now.
            delta = cpu - p_cpu if (cpu >= p_cpu and ended == p_ended) else cpu
        elif p_active and not active:
            # The active run finished during the gap; its final CPU is the current total.
            delta = cpu - p_cpu if (cpu >= p_cpu and ended != p_ended) else (0 if ended == p_ended else cpu)
        elif not p_active and active:
            delta = cpu  # a new activation, counter reset
        else:
            delta = cpu if ended != p_ended else 0  # ran again entirely between samples
        if delta > 0:
            elapsed[name] = delta
    return {name: nsec / 1e9 / gap for name, nsec in elapsed.items()}


def top_consumers(previous: dict, current: dict, now: float, limit: int = 3,
                  slice_dir: str | None = None,
                  ended_units: dict[str, float] | None = None) -> str | None:
    """The busiest consumers between the previous sample and `now`, or None without samples.

    Rows are grouped by the primary process name a unit holds, because one program ran
    many units: measured 2026-12-11, 49 `tmux-spawn-*` scopes held the long-lived views
    (`health_view.py` alone at 0.7 cpu) and the top three UUID rows named 3 of ~3.5 cpu
    while hiding that they were one program. A group names the busiest unit and the
    units it covers (`health_view.py (tmux-spawn-…, 29 units) 1.6 cpu`); a unit with no
    readable process keeps its own name. The trailing sum covers every child, so the
    line cannot read as if the named groups were the whole slice.
    """
    before = previous.get("children")
    after = current.get("children")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    gap = now - float(previous.get("at", 0.0))
    if gap <= 0:
        return None
    rows = []
    for name, used in after.items():
        earlier = before.get(name, 0)
        if name and isinstance(earlier, int) and isinstance(used, int) and used >= earlier:
            rows.append(((used - earlier) / 1e6 / gap, name))
    rows.sort(reverse=True)
    ended_units = {name: cpu for name, cpu in (ended_units or {}).items() if cpu > 0}
    if (not rows or rows[0][0] <= 0) and not ended_units:
        return None
    groups: dict[str, list[tuple[float, str]]] = {}
    for cpu, name in rows:
        label = primary_process(slice_dir, name) if slice_dir else None
        groups.setdefault(label or name, []).append((cpu, name))
    folded = sorted(((sum(cpu for cpu, _ in members), label, members)
                     for label, members in groups.items()), reverse=True)
    named = []
    for cpu, label, members in folded[:limit]:
        if cpu <= 0:
            continue
        unit = members[0][1]
        more = f", {len(members)} units" if len(members) > 1 else ""
        named.append(f"{label} ({unit}{more}) {cpu:.1f} cpu")
    total = sum(cpu for cpu, _ in rows)
    # Children that ended between samples are absent from `after`, so their CPU is
    # invisible here: 2026-12-12 the line read "1.5 cpu over 66 units" while the slice
    # used 3.4 -- the short-lived producers/wakes that exited in the window. Name the
    # remainder against the slice total instead of understating it.
    gone = sum(1 for name in before if name and name not in after)
    before_slice = previous.get("usage_usec")
    after_slice = current.get("usage_usec")
    fmt = lambda value: f"{value:.2f}" if value < 1 else f"{value:.1f}"  # noqa: E731
    ended_total = 0.0
    ended_text = ""
    if ended_units:
        ended_total = sum(ended_units.values())
        top_ended = sorted(ended_units.items(), key=lambda item: -item[1])[:limit]
        listed = ", ".join(f"{name} {fmt(cpu)}" for name, cpu in top_ended)
        more = f", {len(ended_units) - len(top_ended)} more" if len(ended_units) > len(top_ended) else ""
        ended_text = f"ended between samples: {listed}{more} ({fmt(ended_total)} cpu total)"
    remainder = ""
    if isinstance(before_slice, int) and isinstance(after_slice, int) and after_slice >= before_slice:
        slice_cpu = (after_slice - before_slice) / 1e6 / gap
        left = slice_cpu - total - ended_total
        parts = [ended_text] if ended_text else []
        if left > 0.05:
            detail = f"{left:.1f} cpu unattributed"
            if gone:
                detail += f" ({gone} unit(s) ended between samples)"
            parts.append(detail)
        if parts:
            remainder = "; " + "; ".join(parts)
    elif ended_text:
        remainder = f"; {ended_text}"
    elif gone:
        remainder = f"; {gone} unit(s) ended between samples (CPU unattributed)"
    return f"{', '.join(named)}; {len(named)} named of {total:.1f} cpu over {len(rows)} units{remainder}"


def primary_process(slice_dir: str, unit: str, proc: str = "/proc") -> str | None:
    """The name of the unit's first process, or None when unreadable."""
    try:
        with open(os.path.join(slice_dir, unit, "cgroup.procs")) as handle:
            pid = handle.read().split()[0]
    except (OSError, IndexError):
        return None
    name = _process_name(proc, pid)
    # Bounded and printable: a name is shown on the FAIL line, so no newline or flood.
    return "".join(c if c.isprintable() else "?" for c in name or "")[:60] or None



def process_hint(slice_dir: str, unit: str, limit: int = 2, proc: str = "/proc") -> str:
    """` (name1, name2)` naming the processes a unit holds, or "" when unreadable.

    A cgroup name like `tmux-spawn-fa597c50-….scope` says nothing to a human reading the
    FAIL line; the process names inside it (`plant_tape`) say what to inspect. An
    interpreter's comm is just `python`, so its script or `-m` module is named instead:
    measured here 2026-12-08, the busiest pane was `python -m mishe_tauftauf.plant_tape`.
    Best-effort: an unreadable unit or pid is omitted, never an error, and only the unit
    name is stored in the state.
    """
    try:
        with open(os.path.join(slice_dir, unit, "cgroup.procs")) as handle:
            pids = handle.read().split()
    except OSError:
        return ""
    names = []
    for pid in pids:
        name = _process_name(proc, pid)
        # Bounded and printable: a name is shown on the FAIL line, so no newline or flood.
        name = "".join(c if c.isprintable() else "?" for c in name or "")[:60] or None
        if name and name not in names:
            names.append(name)
        if len(names) >= limit:
            break
    return f" ({', '.join(names)})" if names else ""


def _process_name(proc: str, pid: str) -> str | None:
    """The comm, or for a python interpreter the script basename or `-m` module."""
    try:
        with open(os.path.join(proc, pid, "comm")) as handle:
            comm = handle.read().strip()
        with open(os.path.join(proc, pid, "cmdline"), "rb") as handle:
            argv = [part.decode("utf-8", "replace") for part in handle.read().split(b"\0") if part]
    except OSError:
        return None
    if comm.startswith("python") and argv:
        rest = argv[1:]
        skip = False
        for index, arg in enumerate(rest):
            if skip:
                skip = False  # the previous option's value (`-W ignore`), not a script name
                continue
            if arg == "-m" and index + 1 < len(rest):
                return rest[index + 1].rsplit(".", 1)[-1]
            if arg == "-c":
                break  # `python -c CODE`: the argument is program text, not a name; use comm
            if arg in ("-W", "-X"):
                skip = True
                continue
            if not arg.startswith("-"):
                return os.path.basename(arg)
    return comm or None

STATE_KEYS = ("at", "nr_periods", "nr_throttled", "throttled_usec")


def load_state(path: str) -> dict | None:
    """The previous sample, or None when it is missing or not a usable sample (UNKNOWN, exit 3)."""
    try:
        with open(path) as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    for key in STATE_KEYS:
        value = state.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
    return state


def save_state(path: str, state: dict) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(state, handle)
    os.replace(tmp, path)


def quota_cpus(quota: str | None) -> float | None:
    """The quota in CPUs (`450000 100000` -> 4.5), or None when it is unreadable or unlimited."""
    if not quota:
        return None
    try:
        limit, _, period = quota.partition(" ")
        if limit == "max":
            return None
        return int(limit) / int(period)
    except (ValueError, ZeroDivisionError):
        return None


def _pressure_share(previous: dict, pressure: dict[str, float] | None, gap: float) -> float | None:
    """The slice's `full` stall share over the sample gap, in percent, or None without totals.

    avg10 and avg300 are decaying kernel averages: avg10 can read 0 in a lull while the
    gap was stalled, and avg300 mixes the gap with up to five earlier minutes. The
    difference of the cumulative `full total` microseconds over the exact gap is the
    share that belongs to this sample, and it needs the previous sample's stored total.
    """
    if not pressure or gap <= 0:
        return None
    then = previous.get("pressure_total")
    now_total = pressure.get("full_total")
    if not isinstance(then, dict) or not isinstance(now_total, (int, float)):
        return None
    earlier = then.get("full")
    if not isinstance(earlier, (int, float)) or now_total < earlier:
        return None
    return (now_total - earlier) / 1e6 / gap * 100


def _decide(previous: dict | None, current: dict, now: float, cpus: int | None = None,
           quota: str | None = None, pressure: dict[str, float] | None = None,
           slice_dir: str | None = None,
           ended_units: dict[str, float] | None = None) -> tuple[int, str, int]:
    """Return (exit code, line, stall_run) for the sample `current` taken at wall time `now`.

    With `cpus`, the line also states the slice's average CPU use next to the machine's
    count, so a binding quota can be told from a slice that is merely busy. With `quota`,
    a configured limit that differs from the previous sample's is UNKNOWN: the share
    would mix two quotas, and a slice using SATURATED_FRACTION of it is a FAIL even
    without a pressure stall. With `pressure`, the slice's PSI averages say whether the
    throttle actually stalls runnable work.
    """
    if previous is None:
        return 3, "UNKNOWN: no previous sample; the throttle share needs two samples", 0
    gap = now - float(previous.get("at", 0.0))
    if gap <= 0 or gap > MAX_SAMPLE_GAP_S:
        return 3, f"UNKNOWN: previous sample is {gap:.0f}s old (limit {MAX_SAMPLE_GAP_S:.0f}s)", 0
    periods = current["nr_periods"] - int(previous["nr_periods"])
    throttled = current["nr_throttled"] - int(previous["nr_throttled"])
    if periods < 0 or throttled < 0:
        return 3, "UNKNOWN: cpu.stat counters went backwards (cgroup reset?)", 0
    if periods == 0:
        return 3, "UNKNOWN: no enforcement periods since the previous sample", 0
    if quota is not None and previous.get("cpu_max") not in (None, quota):
        return 3, (f"UNKNOWN: cpu.max changed between samples "
                   f"({previous.get('cpu_max')} -> {quota}); the throttle share would mix two quotas"), 0
    fraction = throttled / periods
    stalled_s = (current["throttled_usec"] - int(previous["throttled_usec"])) / 1e6
    line = (f"quota bound in {throttled} of {periods} periods ({fraction:.0%}) over {gap:.0f}s; "
            f"throttled task-seconds {stalled_s:.1f} (summed over runqueues); warn at {FAIL_FRACTION:.0%}")
    consumers = top_consumers(previous, current, now, slice_dir=slice_dir,
                              ended_units=ended_units)
    detail = f"; busiest units: {consumers}" if consumers else ""
    used = current.get("usage_usec")
    before = previous.get("usage_usec")
    avg = None
    if isinstance(used, int) and isinstance(before, int) and used >= before:
        avg = (used - before) / 1e6 / gap
    window = _pressure_share(previous, pressure, gap)
    if cpus and avg is not None:
        # The slice's real budget is its quota when that is below the machine's count: the
        # 2026-12-09 reading said "3.3 of 16 cpus (20%)" while mishe.slice's CPUQuota=450%
        # (4.5 cpus) was bound 39% of periods -- 73% of the budget, not 20%.
        limit = quota_cpus(quota)
        budget = min(cpus, limit) if limit is not None else cpus
        line += f"; used {avg:.1f} of {budget:.1f} cpus ({avg / budget:.0%})"
    if pressure:
        # avg10 is a short window and can read 0 in the instant between throttled bursts;
        # avg300 is the whole 5-minute window, which is what a 2-7-minute sample covers.
        line += (f"; cpu.pressure full avg10 {pressure.get('full', 0.0):.1f}% "
                 f"some avg10 {pressure.get('some', 0.0):.1f}% "
                 f"(avg300 full {pressure.get('full300', 0.0):.1f}% "
                 f"some {pressure.get('some300', 0.0):.1f}%)")
        if window is not None:
            line += f"; full over this sample {window:.0f}%"
    if fraction >= FAIL_FRACTION:
        # The exact share over the sample gap is the only non-decaying measure of
        # this sample, so when it exists it decides alone: avg10 is a 10-second
        # spike at the sample instant (2026-12-14: 9 avg10-only REDs in 24 h, all
        # window 8-9%, 7 of 9 cleared next sample) and avg300 mixes the gap with
        # up to five earlier minutes, so it can be high from an earlier stall
        # while this gap was quiet (2026-12-14T23:14Z: avg300 8.7%, window 13%)
        # or missed by its decay (2026-12-13: avg300 13.8%, window 9.3%). Without
        # a stored total they are the fallback: avg300 covers the whole 5-minute
        # window a 2-7-minute sample sits in, and avg10 alone is a 10-second spike,
        # so it stands in only when neither window nor avg300 says anything.
        stalled300 = pressure is not None and pressure.get("full300", pressure.get("full", 0.0)) >= STALL_PRESSURE
        stalled10 = pressure is not None and pressure.get("full", 0.0) >= STALL_PRESSURE
        if window is not None:
            stalled = window >= STALL_PRESSURE
        else:
            stalled = stalled300 or stalled10
        limit = quota_cpus(quota)
        saturated = avg is not None and limit is not None and avg >= SATURATED_FRACTION * limit
        if stalled or pressure is None:
            if window is not None:
                why = f"cpu.pressure full stalled {window:.0f}% of the sample gap"
            elif stalled300:
                why = f"cpu.pressure avg300 full is at least {STALL_PRESSURE:.0f}%"
            elif stalled:
                why = f"cpu.pressure avg10 full is at least {STALL_PRESSURE:.0f}%"
            else:
                why = "cpu.pressure is unreadable, so stalling cannot be ruled out"
            # Hysteresis: a lone stall below saturation, with readable
            # pressure and known usage, is a first stall (OK, counted in
            # `stall_run`); only STALLS_REQUIRED consecutive stalls FAIL.
            # Saturated, unreadable-pressure, and unknown-usage stalls FAIL
            # at once: none of them can rule out starvation on one sample.
            prior_run = previous.get("stall_run", 0)
            if not (isinstance(prior_run, int) and not isinstance(prior_run, bool) and prior_run >= 0):
                prior_run = 0
            if gap > CONSECUTIVE_MAX_GAP_S or previous.get("cpu_max") != quota:
                prior_run = 0
            run = prior_run + 1
            if (pressure is not None and avg is not None and not saturated
                    and run < STALLS_REQUIRED):
                return 0, ("OK: " + line + f"; {why} (first of {STALLS_REQUIRED} consecutive "
                           f"stalls; FAILs if the next sample also stalls){detail}"), run
            return 2, ("FAIL: " + line + f"; {why}{detail}; the 2026-12-06 CPU-starvation incident "
                       "showed producer timeouts under this cause; check current producers for timeouts"), run
        if saturated:
            return 2, ("FAIL: " + line + f"; the slice used {avg / limit:.0%} of its "
                       f"{limit:.1f}-cpu quota, so the quota is starving real work even though "
                       f"cpu.pressure shows no full stall{detail}; the 2026-12-06 incident showed "
                       "producer timeouts under this cause; check current producers for timeouts"), 0
        line += ("; the quota binds but the slice stays under it and cpu.pressure shows no stall, "
                 "so this is a mis-sized ceiling, not starvation")
    return 0, "OK: " + line, 0


def decide(previous: dict | None, current: dict, now: float, cpus: int | None = None,
           quota: str | None = None, pressure: dict[str, float] | None = None,
           slice_dir: str | None = None,
           ended_units: dict[str, float] | None = None) -> tuple[int, str]:
    """(exit code, line); `main` uses `_decide` to persist the stall run."""
    code, line, _run = _decide(previous, current, now, cpus=cpus, quota=quota,
                               pressure=pressure, slice_dir=slice_dir,
                               ended_units=ended_units)
    return code, line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slice", default=None, help="cgroup directory of the plant slice")
    parser.add_argument("--state", required=True, help="JSON file holding the previous sample")
    parser.add_argument("--now", type=float, default=None, help="wall time (tests)")
    args = parser.parse_args(argv)
    slice_dir = args.slice or default_slice()
    now = args.now if args.now is not None else time.time()
    current = read_cpu_stat(slice_dir)
    if current is None:
        print(f"UNKNOWN: cannot read cpu.stat of {slice_dir}")
        return 3
    children = read_child_usage(slice_dir)
    if children is not None:
        current["children"] = children
    # Only ask systemd for a real cgroup slice holding unit cgroups: a fake test slice
    # has no unit attribution to gain, and tests must not depend on the host.
    real_slice = args.slice is None or str(slice_dir).startswith("/sys/fs/cgroup/")
    units = (read_unit_usage() if real_slice and children and any(name for name in children)
             else None)
    if units is not None:
        current["units"] = units
    mono = time.monotonic()
    previous = load_state(args.state)
    ended_units = {}
    if isinstance(previous, dict) and "units" in previous and "units" in current and children:
        ended_units = attribute_unit_cpu(previous, current, now - float(previous.get("at", 0.0)),
                                         children)
    quota = read_quota(slice_dir)
    pressure = read_pressure(slice_dir)
    code, line, run = _decide(previous, current, now, cpus=visible_cpus(), quota=quota,
                              pressure=pressure, slice_dir=slice_dir, ended_units=ended_units)
    totals = None
    if pressure and "full_total" in pressure:
        totals = {"full": pressure["full_total"]}
    save_state(args.state, {"at": now, **current, "cpu_max": quota, "pressure_total": totals,
                            "stall_run": run, "mono": mono})
    print(f"{line}; cpu.max {quota if quota is not None else 'unreadable'}")
    return code


if __name__ == "__main__":
    sys.exit(main())

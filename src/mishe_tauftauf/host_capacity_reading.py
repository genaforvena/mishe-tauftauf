"""Host capacity as a signal graph: anon pressure instead of total cgroup current.

Kernel-documented fact (cgroup-v2 admin guide): memory.current includes file memory.
The kernel's file category is cached filesystem data including tmpfs and shared memory; the shmem share is swap-backed, so file is not all droppable cache, and memory.high is a throttle that triggers reclaim pressure.
The kernel does not document reclaim "holding the slice near high" or current/high parking near
0.9; that is not claimed here. Replay-measured fact (artifact signals-replay-20261101):
the anon reading cuts LIMITED/CRITICAL starts from 33 to 14 on joined rows only
(15,384 of 47,117 host rows). The remaining starts are PSI memory stalls; the
"anon refaults dominant" attribution is narrative in REPLAY.md and is not produced by
replay.py or result.json, so it is unverified. This module reads anon, file and
shmem separately (file includes swap-backed shmem); the decision is still
host_capacity.decide, fed the anon reading. Nothing here is wired into the running
controller.

Pure: no I/O, no clock. The caller supplies a joined sample and `now`.
"""

import math

from . import host_capacity
from . import live_signal as ls

MEMORY_FULL_CRITICAL = 25.0
"""Decision cut at which host_capacity.decide flips to CRITICAL (memory_full >= 25)."""

MEMORY_FULL_OVERLOAD = 5.0
"""Decision cut at which host_capacity.decide's `overloaded` flips (memory_full >= 5)."""


def _graded(memory_full: float | None, cut: float) -> float | None:
    if memory_full is None:
        return None
    if (
        not isinstance(memory_full, (int, float))
        or not math.isfinite(memory_full)
        or memory_full < 0
    ):
        return None
    return max(0.0, 1.0 - memory_full / cut)


def headroom(memory_full: float | None) -> float | None:
    """Graded headroom to the CRITICAL cut: max(0, 1 - memory_full/25).

    Pure shadow reading, never a decision: 1.0 at no pressure, 0.0 at the CRITICAL cut,
    UNKNOWN when the input is missing. It grades the LIMITED-to-CRITICAL span; decide()
    already treats memory_full >= 5 as overloaded, so a NORMAL row sits in 0.80-1.00 and
    cannot approach a threshold below that band. For NORMAL rows use headroom_overload.
    """
    return _graded(memory_full, MEMORY_FULL_CRITICAL)


def headroom_overload(memory_full: float | None) -> float | None:
    """Graded headroom to the LIMITED (overload) cut: max(0, 1 - memory_full/5).

    Pure shadow reading, never a decision: 1.0 at no pressure, 0.0 at memory_full >= 5,
    the cut a NORMAL sample can actually approach. UNKNOWN when the input is missing.
    """
    return _graded(memory_full, MEMORY_FULL_OVERLOAD)


def sample_signals(sample: dict, *, at: float, max_age: float = 60.0) -> dict:
    """Return named Signals from one joined sample, or UNKNOWN where input is missing.

    sample keys: anon, file, current, high, max, memory_full, io_full,
    available_ratio, events (dict with oom_kill). `at` is the observation time of
    the sample. Each part is observed separately so one missing part does not
    pass as OK.
    """

    def get(key):
        return sample.get(key) if isinstance(sample, dict) else None

    high, maximum = get("high"), get("max")
    out = {}
    out["limits"] = ls.observe(
        (high, maximum)
        if all(type(v) in (int, float) and v > 0 for v in (high, maximum))
        and high < maximum
        else None,
        at=at,
        source="memory.high/max",
    )
    for name in ("anon", "file", "current"):
        out[name] = ls.observe(
            get(name) if type(get(name)) in (int, float) and get(name) >= 0 else None,
            at=at,
            source=f"memory.{name}",
        )
    for name in ("memory_full", "io_full", "available_ratio"):
        out[name] = ls.observe(get(name), at=at, source=name)
    out["headroom"] = ls.map_(out["memory_full"], headroom)
    out["headroom_overload"] = ls.map_(out["memory_full"], headroom_overload)
    events = get("events")
    oom = events.get("oom_kill") if isinstance(events, dict) else None
    out["oom_kill"] = ls.observe(
        oom if type(oom) is int and oom >= 0 else None,
        at=at,
        source="memory.events oom_kill",
    )
    return out


def controller_observation(
    sample: dict, *, at: float, now: float, max_age: float = 60.0
):
    """Anon-based observation for host_capacity.decide, or None if any part is not OK.

    `current` is replaced by anon so decide()'s memory checks see anon pressure.
    The file-cache reading is kept in the sample for display and replay only.
    """
    signals = sample_signals(sample, at=at, max_age=max_age)
    fresh = {k: ls.hold_until_expiry(s, now, max_age) for k, s in signals.items()}
    if any(s.state != ls.OK for s in fresh.values()):
        return None
    obs = dict(
        memory_full=fresh["memory_full"].value,
        io_full=fresh["io_full"].value,
        available_ratio=fresh["available_ratio"].value,
        current=fresh["anon"].value,
        high=fresh["limits"].value[0],
        max=fresh["limits"].value[1],
        events={"oom_kill": fresh["oom_kill"].value},
    )
    return obs


def decide_anon(
    previous,
    sample: dict,
    *,
    at: float,
    now: float,
    max_age: float = 60.0,
    anon_reading: bool = True,
):
    """host_capacity.decide on the anon reading. Missing or stale input yields UNKNOWN.

    anon_reading=False is for a caller that passes a raw-current sample (the legacy dashboard rule).
    """
    obs = controller_observation(sample, at=at, now=now, max_age=max_age)
    return host_capacity.decide(previous, obs, now=now, anon_reading=anon_reading)


def _ratio(part, high):
    return "n/a" if part is None or not high else f"{part / high:.2f}"


def dashboard_frame(
    sample: dict,
    *,
    previous_current,
    previous_signal,
    at: float,
    now: float,
    max_age: float = 60.0,
):
    """(line, current_row, signal_row): each rule chains on its own previous row.

    A single previous row cannot serve both rules: the current rule holds LIMITED on its own
    history, the signal rule on the anon history. Callers pass each rule's last row back in.
    Missing or stale input yields UNKNOWN rows for that rule and an UNKNOWN line naming the part.
    """
    signals = sample_signals(sample, at=at, max_age=max_age)
    fresh = {k: ls.hold_until_expiry(s, now, max_age) for k, s in signals.items()}
    missing = sorted(k for k, s in fresh.items() if s.state != ls.OK)
    if missing:
        line = "UNKNOWN — host capacity signal unavailable: " + ", ".join(missing)
        return line, None, None
    high = fresh["limits"].value[0]
    legacy = decide_anon(
        previous_current,
        dict(sample, anon=sample["current"]),
        at=at,
        now=now,
        max_age=max_age,
        anon_reading=False,
    )
    signal = decide_anon(previous_signal, sample, at=at, now=now, max_age=max_age)
    line = (
        f"HOST CAPACITY — anon/high {_ratio(fresh['anon'].value, high)} "
        f"file/high {_ratio(fresh['file'].value, high)} "
        f"current/high {_ratio(fresh['current'].value, high)} "
        f"mem-full60 {fresh['memory_full'].value:g} io-full {fresh['io_full'].value:g} "
        f"headroom {fresh['headroom'].value:.2f} "
        f"headroom-overload {fresh['headroom_overload'].value:.2f}; "
        f"signal rule={signal['state']} current rule={legacy['state']}"
    )
    return line, legacy, signal


def dashboard_line(
    sample: dict,
    *,
    previous_current=None,
    previous_signal=None,
    at: float,
    now: float,
    max_age: float = 60.0,
) -> str:
    """One host-capacity line for a scratch frame: the signal-graph reading next to the current rule."""
    return dashboard_frame(
        sample,
        previous_current=previous_current,
        previous_signal=previous_signal,
        at=at,
        now=now,
        max_age=max_age,
    )[0]

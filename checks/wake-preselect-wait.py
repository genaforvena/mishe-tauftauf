#!/usr/bin/env python3
"""Detector: wakes spend a long time before their first engine is selected.

A wake key's epoch is the ``now`` clock used at minting: CLI startup time for an
immediate admission, refreshed to admission time after a real hold or dispatch
slot wait (``wake.py``). The supervisor later claims a slot, then the router
selects a candidate and writes the first ``select`` row to
``engine/routing-ledger.jsonl``. The key-to-select gap is post-admission
pre-select time; the ledger has no event that splits slot admission from
routing delay, and a start that waited before admission has that wait outside
the key-to-select gap. The request-to-admission wait is reported separately
from the work record's request clock (``requested_at``, or historical
``started_at``), beside the key-to-select gap.

Measured 2026-12-12 over the most recent 800 wakes that both selected and
reported an outcome (31.8 h): p50 59 s, p90 514 s, max 1577 s; 181 of 800
waited at least 300 s before select and 13 at least 900 s, spread across all
roles. Their first-select trails named at-capacity candidates most often.
In that sample, select-to-outcome minus measured engine time was about
zero. This point-in-time result does not establish that post-select delay
is generally negligible; the 2026-12-18 sample below shows long post-select
spans too. Raising the slot count
or a per-model cap is high-impact scheduler territory (fresh review plus
revert/reapply); this detector only keeps the tail visible so that decision
stays evidence-based.

Verdicts, over paired wakes (a first ``select`` or ``none`` with a matching
``outcome``) whose select falls in the last 24 hours. The thresholds trip on
worsening past the 2026-12-12 baseline (above), not on the baseline itself:
the baseline tail is a standing condition awaiting a scheduler decision, and
re-waking its resolver hourly for it would hide a real worsening.

The detail also splits the tail by concurrent key-span count at the wake's
key epoch, compared with ``wake-concurrency.json`` max. The key epoch is the
clock the key was minted from: CLI startup for an immediate admission (just
before the slot claim), refreshed to admission time after a real hold or slot
wait; keys minted before that refresh keep the CLI startup clock and include
the wait for a slot. The count is therefore still not a clean
slot-full/slot-free split, and measurements from 2026-12-12 and 2026-12-13
under the old key clock do not establish slot occupancy or causation. Because
historical key spans include queued starts and current ones include pre-select
admission time, the detail also splits the wait by the count of OTHER wakes
between their select and outcome at this wake's select: those are the wakes
actually holding slots (this wake holds one itself, so ``slot_max - 1`` others
means every other slot is busy). At 2026-12-18 09:58Z (278 paired) pre-select p50 was 223 s with four
or more others running (81 wakes) against 2 s below that (197 wakes); 32 and 36
waited at least 300 s, so the running band is a strong but not a complete
explanation of the tail. That count excludes starts not yet selected and
wakes whose outcome row is missing, so it is a lower bound on holders.

The long-wait split asks the same question over the whole wait rather than at
its select instant: whether every slot was held at SOME instant between the
key epoch and the select. At 2026-12-18 17:48Z (105 long paired waits) 32
never saw a full slot set (p50 599 s) and 73 did (p50 713 s); all 32 of the
never-full started with a free slot too, so for a third of the tail slots
were not the visible cause, even under the lower-bound caveat. A full set
alone does not show capacity caused the wait, either: at 2026-12-18 18:20Z
(108 long waits) 76 saw one, but only 23 selected within a minute of the next
span ending and 31 saw a free slot again after the last full instant, so the
wait often outlived the crowd. The split also reports long waits whose select
came within 5 s of ANY other span's end: 104 of 108 long waits against 60 of
247 short ones, the late-start signature of the dispatch queue (a tight span
ends, a queued start takes the slot), which the span lower bound cannot
measure directly.

On 2026-12-20 01:10Z (497 paired wakes, cap 5) 48 long waits never saw a full
set and every one of them had a slot free for its whole wait, yet 47 selected
within 5 s of a span end -- the same handoff share as the 87 that did see a
full set (84). So the never-full tail is not "capacity was free and the start
did not notice": it is a queue whose head is held by an earlier live ticket
while its holder cannot take a slot (the start keeps its ticket across the
role/claim/quiet retries, and drops it only when the role lock refuses), and it
advances only when a running wake ends. The per-class handoff line reports
that split; it does not by itself establish which lock the head waited on.

The detail also splits long waits by whether their key-epoch-to-select interval
overlaps a delivered promotion's activation hold (``lock_wait.hold_started_at``
to ``delivered_at``). Measured 2026-12-20 07:22Z: 0 of 107 long waits overlapped
a hold window; the 47 never-full all ended within 5 s of a span end. So the
never-full tail is not the promotion fence in this window: a start whose unit is
skipped by a hold returns before any select row and appears in wake-starvation's
pending-replay age instead, and a waiting start takes a freed slot within a poll.
That leaves hidden holders missing from the paired select spans (the occupancy
lower bound) as the consistent explanation, not a quiet-lock queue stall.

The detail also splits starts by whether the wake key epoch falls within 120 s of
a delivery hold release (``delivered_at`` of a delivered ``work/releases`` record).
A promotion fences new wakes with the site ``hold`` file while waiting for the
dispatch lock and then calls ``resume_owed``, starting every owed role together;
the hold itself hides starts, so that burst shows up here only as queue wait. On
2026-12-19 (489 paired wakes, 137 waits >= 300 s) 189 of all starts and 48 of the
long waits fell in the 120 s after a release, about a quarter of the day worth of
starts in windows covering roughly a tenth of it; the longest waits include them
(pub and witness both keyed 2 s after the 02:33:44Z release), while burst starts'
p90 (817 s) is close to other starts' (883 s): the hold suppresses starts and the
release drains every owed role at once into the slot queue. That burst and the
slot cap are scheduler territory, so the split reports the shape and leaves
thresholds alone.

These splits are reporting only and do not change any verdict threshold.

On 2026-12-23 the request-to-admission wait was split by overlap with a promotion
hold window (``lock_wait.hold_started_at`` to ``delivered_at``). Over the 3.3 h
with explicit ``requested_at`` records, 43 of 45 waits of 300 s+ overlapped a
hold and the overlap was 80-98% of each wait; the holds themselves covered 85%
of the last 24 h (76 delivered promotions, p50 14.7 min each, p50 gap 107 s).
A start requested during a hold waits in place until the release, and during the
drain the wake slots ran at a mean of 2.3 of 5 (p50 1), so the hold, not the
pre-select gap, is the standing pre-engine wait. A queued or hold-waiting start
holds no shared dispatch lock: ``core.supervisor._running`` tries the quiet lock
non-blocking and closes it with the other handles on any failed attempt, so only
a wake that already holds a slot keeps the drain alive. The hold-coverage and
admission-split lines expose both; policy on hold frequency is delivery's call.

On 2026-12-26 09:55Z the request-to-admission long waits (300 s+) were split
by hold overlap and slot fullness. Of 249 waits over the last 24 h (p50 451 s
over 425 paired wakes), 78 overlapped a delivered hold, 162 outside a hold saw
all 5 shared slots held at some instant (closed select spans), and 9 never did.
The hold overlap explains the fenced group; the larger outside group is the
slot-cap queue, and the 9 remain a lower bound because missing outcome rows are
not counted.

On 2026-12-27 02:00Z the outside-hold long waits were measured against the cap
by duration, not one instant: 92 of 151 were full >=90% of the wait (p50 0.98),
only 7 <25%. The admission-slot line now reports that full-set duration fraction
p50 and the count >=90% so "full at some instant" no longer reads as brief
pressure when the cap bound almost continuously.

The same day's counterfactual named a reporting gap: wake.py caps shared concurrency
at 1 while plant-cpu-throttle or host-load-headroom is not a fresh GREEN reading
(and for 180 s recovery after it clears), while the slot split above compares only
against the configured cap. The host-pressure cap overlap line splits outside-hold
long waits by overlap with those pressure windows from signals/edges.jsonl (a
lower bound: a stale or missing reading emits no edge) and reports the
never-full-at-slot_max waits on each side, so a cap-1 wait is not read as free
capacity. Measured 2026-12-27 03:35Z: 34 of 151 outside-hold long waits overlapped a
pressure window (p50 663 s), a shared slot was held during the overlap for 34 of 34,
and 5 of the 6 never-full-at-cap-5 waits overlapped pressure; only 1 was never full
outside pressure.

The waiting band (occupancy 30 s before each long wait's select) exists because the
window mean is a clock average: on 2026-12-18 it read 2.79 of 5 while the band
read p50 5 of 5, and 41 of 106 long waits still had a slot open at their own
band instant. That last number, not the clock mean, is what separates a queue
that waited for slots from one that waited for something else.

* GREEN (0): p90 under 300 s, under a quarter of the last 100 paired wakes
  waited at least 300 s, and none waited at least 900 s.
* AMBER (1): p90 reaches 300 s, or at least a quarter of the last 100 paired
  wakes waited at least 300 s, or any paired wake waited at least 900 s --
  the measured baseline reads here.
* RED (2): p90 reaches 900 s, or at least a tenth of the last 100 paired
  wakes waited at least 900 s, or any paired wake waited at least 1800 s.
* UNKNOWN (3): the ledger cannot be read, or fewer than 20 paired wakes
  fall in the window.
"""
from __future__ import annotations

import argparse
import bisect
import heapq
import importlib.util
import json
import re
import time
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "routing_occupancy", Path(__file__).parent / "routing-occupancy.py")
routing_occupancy = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(routing_occupancy)
_at_seconds = routing_occupancy.at_seconds
_epoch = routing_occupancy.epoch
_occupancy_at = routing_occupancy.occupancy_at
_select_spans = routing_occupancy.select_spans
_slot_max = routing_occupancy.slot_max
_tail_lines = routing_occupancy.tail_lines

WINDOW_S = 24 * 3600.0
WAKE_HARD_CAP_S = 30 * 60
MIN_PAIRED = 20
RECENT_N = 100
LONG_S = 300.0
RED_S = 900.0
RED_MAX_S = 1800.0
RED_SHARE = 0.10
AMBER_SHARE = 0.25
# Mirrors wake.PRESSURE_SIGNALS / wake.PRESSURE_RECOVERY_SECONDS: while either signal is
# not a fresh GREEN reading, and for this recovery span after it clears, wake.py's
# limit_cap returns 1 instead of slot_max. Kept literal so the check runs standalone.
PRESSURE_SIGNALS = ("plant-cpu-throttle", "host-load-headroom")
PRESSURE_RECOVERY_S = 180.0

def _peak_concurrent(spans: list[tuple[float, float]]) -> int:
    """Most spans covering one instant (a slot is held by one wake at a time)."""
    points = sorted([(start, 1) for start, _end in spans] + [(end, -1) for _start, end in spans])
    running = peak = 0
    for _at, delta in points:
        running += delta
        peak = max(peak, running)
    return peak


def paired_waits(events: list[dict], now: float, window_s: float = WINDOW_S) -> list[tuple[str, float]]:
    """(role, pre-select wait seconds) for paired wakes in the window.

    Kept for callers that need only the aggregate; see ``paired_waits_detailed``.
    """
    return [(role, wait) for role, wait, _kept, _at, _alive, _dur in paired_waits_detailed(events, now, window_s)]


def _paired_records(events: list[dict], now: float, window_s: float = WINDOW_S
                    ) -> list[tuple[str, str, float, float, float, float]]:
    """(wake, role, wait, key epoch, first select at, outcome at) paired in the window.

    A wake pairs when its first ``select``/``none`` row and an ``outcome`` row
    share its key; the wait is first-select time minus the key epoch. Negative
    waits (clock skew of a second or two) clamp to zero.
    """
    first: dict[str, tuple[str, float]] = {}
    outcome_at: dict[str, float] = {}
    key_epoch: dict[str, float] = {}
    for row in events:
        if not isinstance(row, dict):
            continue
        wake = row.get("wake")
        if not isinstance(wake, str):
            continue
        event = row.get("event")
        at = _at_seconds(row)
        if event == "outcome":
            if at is not None and wake not in outcome_at:
                outcome_at[wake] = at
        elif event in ("select", "none") and wake not in first:
            parsed = _epoch(wake)
            if parsed is not None and at is not None:
                first[wake] = (parsed[0], at)
                key_epoch[wake] = parsed[1]
    paired = []
    for wake, (role, at) in first.items():
        if wake not in outcome_at:
            continue
        if at <= now - window_s:
            continue
        epoch = key_epoch[wake]
        paired.append((wake, role, max(0.0, at - epoch), epoch, at, outcome_at[wake]))
    return paired


def _request_clocks(home: Path, wakes: list[str]) -> tuple[dict[str, float], int]:
    """(wake key -> request clock seconds, count read from explicit ``requested_at``).

    ``requested_at`` is the request clock a current record carries; older records
    only have ``started_at``, which was the request clock before the admission
    clock refresh (and equals the key epoch for records written between the
    refresh and ``requested_at``). A missing or malformed record is excluded, never
    guessed from the key epoch.
    """
    out: dict[str, float] = {}
    explicit = 0
    root = home / "wakes"
    for wake in wakes:
        if wake in out or Path(wake).name != wake or not wake.startswith("wake-"):
            continue
        try:
            row = json.loads((root / f"{wake}.work-start.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        at = row.get("requested_at")
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            explicit += 1
        else:
            at = row.get("started_at")
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            out[wake] = float(at)
    return out, explicit


def _request_to_admission(records: list[tuple[str, str, float, float, float, float]],
                          request_clocks: dict[str, float]) -> list[float]:
    """Seconds each paired wake waited from its request clock to its key epoch.

    The key epoch is admission time for a start whose clock wake.py refreshed after
    a hold or dispatch-slot wait, so this wait is excluded from ``select - key``.
    """
    waits = []
    for wake, _role, _wait, epoch, _at, _outcome in records:
        requested = request_clocks.get(wake)
        if requested is not None:
            waits.append(max(0.0, epoch - requested))
    return sorted(waits)


def _admission_hold_split(records: list[tuple[str, str, float, float, float, float]],
                          request_clocks: dict[str, float],
                          holds: list[tuple[float, float]]) -> tuple[list[float], list[float]]:
    """(request-to-admission waits overlapping a hold, waits outside one).

    The interval is [request clock, key epoch]. A promotion hold fences new wake
    starts, so a unit requested inside the window waits in place until the release.
    """
    inside: list[float] = []
    outside: list[float] = []
    for wake, _role, _wait, epoch, _at, _outcome in records:
        requested = request_clocks.get(wake)
        if requested is None:
            continue
        wait = max(0.0, epoch - requested)
        if any(start < epoch and end > requested for start, end in holds):
            inside.append(wait)
        else:
            outside.append(wait)
    return sorted(inside), sorted(outside)


def _hold_union(holds: list[tuple[float, float]], now: float,
                window_s: float = WINDOW_S) -> tuple[float, list[tuple[float, float]]]:
    """(seconds covered, merged intervals) of holds clipped to the trailing window."""
    low = now - window_s
    merged: list[tuple[float, float]] = []
    for start, end in sorted(holds):
        start, end = max(start, low), min(end, now)
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return sum(end - start for start, end in merged), merged


def paired_waits_detailed(
    events: list[dict], now: float, window_s: float = WINDOW_S
) -> list[tuple[str, float, float, float, float, float]]:
    """(role, wait, key_spans_at_key, select_at, other_key_spans, post_select_duration_s).

    A wake pairs when its first ``select``/``none`` row and an ``outcome``
    row share its key; the wait is first-select time minus the key epoch.
    Negative waits (clock skew of a second or two) clamp to zero.

    ``key_spans_at_key`` counts paired wakes whose [key epoch, outcome) span
    covers this wake's key epoch. This is concurrent-start context, not a
    slot-holder count: the key epoch is the admission clock (CLI startup time
    for an immediate admission, just before ``Supervisor._running`` claims a
    slot; refreshed to admission time after a real hold or slot wait).
    Historical keys minted before that refresh carry the CLI startup clock and
    count a queued start before it holds a slot. Paired wakes also omit starts
    without a matching outcome.

    ``other_key_spans`` counts the same paired wakes, but by [first select,
    outcome) spans active at this wake's first select: a span only starts when
    its wake has been selected, so a start still queued at that instant is not
    counted. The supervisor selects only after taking a slot; this is a
    point-in-time, paired lower bound on other running wakes.

    The span end is the outcome row, which a ledger can lose (a wake killed
    before it reports), and the span starts at the key epoch (at admission for
    refreshed keys; at CLI startup for historical keys, before the wake had a
    slot). Measured 2026-12-18 on the site ledger under the then CLI-start
    keys it peaked at 13 against a cap of 5, while the select-to-outcome spans
    of the same wakes peaked at exactly 5, and at the key-span peak only 5
    starts had selected and 8 were not yet selected. So that peak was observed
    pre-select demand (inflated by queued starts and limited by missing
    history), not a count of running minds; ``evaluate`` reports it next to the
    cap for that reading.

    ``post_select_duration_s`` is outcome minus first select. The detail bands
    it by whether the wake had at least ``slot_max - 1`` other paired selected
    spans at its own first select, meaning all other configured slots were
    represented by a known selected span. The former ``> slot_max`` band was
    structurally beyond the cap. A separate occupancy check counts only spans
    known to cover a whole ledger second, avoiding false breaches when events
    share a second; missing outcome rows stay UNKNOWN and are excluded from
    that check. These are conservative ledger observations, not proof that
    every instant of actual slot occupancy was recorded.
    """
    paired = _paired_records(events, now, window_s)
    key_lives = [(wake, epoch, outcome) for wake, _role, _wait, epoch, _at, outcome in paired]
    lives = [(wake, at, outcome) for wake, _role, _wait, _epoch, at, outcome in paired]
    detailed = []
    for wake, role, wait, epoch, at, outcome in paired:
        # holders spans the paired [key epoch, outcome) set; alive spans the
        # [first select, outcome) set. Both leave out this wake itself, and a
        # span that starts at the same instant did not make it wait.
        key_others = [(start, end) for other, start, end in key_lives if other != wake]
        others = [(start, end) for other, start, end in lives if other != wake and start != at]
        holders = sum(1 for start, end in key_others if start <= epoch < end)
        alive = sum(1 for start, end in others if start <= at < end)
        detailed.append((role, wait, float(holders), at, float(alive), max(0.0, outcome - at)))
    detailed.sort(key=lambda item: item[3])
    return detailed


def _occupancy_counts(spans: list[tuple[str, float, float]]) -> list[tuple[float, int]]:
    """(whole-second instant, count) where closed select spans are known active.

    Ledger timestamps may share a second. Count a span only if its select is at
    or before the second and its outcome is at or after the next second. A
    sweep keeps starts and ends paired, so a short span that began later in the
    same second cannot make the count negative or create a false overlap.
    """
    valid = sorted((start, end) for _role, start, end in spans if end > start)
    if not valid:
        return []
    first_second = int(valid[0][0])
    last_second = int(max(end for _start, end in valid))
    starts = iter(valid)
    pending = next(starts, None)
    active_ends: list[float] = []
    counts = []
    for second in range(first_second, last_second + 1):
        while pending is not None and pending[0] <= second:
            heapq.heappush(active_ends, pending[1])
            pending = next(starts, None)
        while active_ends and active_ends[0] < second + 1:
            heapq.heappop(active_ends)
        if active_ends:
            counts.append((float(second), len(active_ends)))
    return counts


def _occupancy_violations(spans: list[tuple[str, float, float]], slot_max: int) -> list[tuple[float, int]]:
    """(whole-second instant, count) where selected spans prove a cap breach."""
    return [(at, count) for at, count in _occupancy_counts(spans) if count > slot_max]


def _occupancy_peak(spans: list[tuple[str, float, float]]) -> int:
    """Strict whole-second occupancy peak from paired select/outcome spans."""
    return max((count for _at, count in _occupancy_counts(spans)), default=0)



def _occupancy_when_waiting(paired: list, closed_spans: list[tuple[str, float, float]],
                            slot_max: int, lead_s: float = 30.0) -> tuple[list[int], list[int]]:
    """(occupancy ``lead_s`` before each long wait's select, for each short wait) as counts.

    The window mean answers how busy the plant is on the clock. The question
    the tail asks is how busy it was while a wake was waiting: occupancy at
    select minus ``lead_s`` is the last instant every wait in the band had
    already covered, and a wake with a slot open there waited for something
    other than saturation. Sampled every 10 s between a long wait's key epoch
    and its select gives the same answer for the whole wait, at 10 s
    resolution; the single instant keeps it one cheap sweep.
    """
    longs = [at - lead_s for _role, wait, _holders, at, _alive, _dur in paired if wait >= LONG_S]
    shorts = [at - lead_s for _role, wait, _holders, at, _alive, _dur in paired if wait < LONG_S]
    return _occupancy_at(longs, closed_spans), _occupancy_at(shorts, closed_spans)


def _attempt_slot_seconds(events: list[dict], now: float, window_s: float = WINDOW_S) -> tuple[dict, int]:
    """Return per-candidate observed timeout/total attempt seconds and unclosed count.

    Fallback and outcome rows close the selected candidate attempt with the same
    wake, role, and key. Unclosed and malformed intervals are not estimated.
    """
    opened: dict[tuple[str, str, str], float] = {}
    totals: dict[str, dict[str, float]] = {}
    for row in events:
        if not isinstance(row, dict):
            continue
        wake, role, key = row.get("wake"), row.get("role"), row.get("key")
        if not all(isinstance(value, str) and value for value in (wake, role, key)):
            continue
        at = _at_seconds(row)
        if at is None:
            continue
        ident = (wake, role, key)
        event = row.get("event")
        if event == "select":
            if now - window_s - 4200 <= at <= now:
                opened[ident] = at
        elif event in ("fallback", "outcome"):
            start = opened.pop(ident, None)
            if start is None or at < start or at > now or at < now - window_s:
                continue
            slot = totals.setdefault(key, {"seconds": 0.0, "timeout_seconds": 0.0, "timeouts": 0})
            seconds = at - start
            slot["seconds"] += seconds
            if event == "outcome" and row.get("outcome") == "timeout":
                slot["timeout_seconds"] += seconds
                slot["timeouts"] += 1
    unclosed = sum(1 for start in opened.values() if now - window_s <= start <= now)
    return totals, unclosed



BURST_AFTER_RELEASE_S = 120.0
"""A delivery hold release resumes every owed role at once; starts inside this window are burst starts."""


def _delivery_releases(home: Path, now: float, window_s: float = WINDOW_S) -> list[float]:
    """Sorted ``delivered_at`` times of releases whose hold released in the window.

    A promotion fences new wakes with the site ``hold`` file while it waits for the
    dispatch lock, then releases the hold and calls ``resume_owed``, which starts every
    owed role together. Starts waiting in the queue then show up as pre-select wait
    although the wake unit did not exist during the hold. These release times let the
    detail split the tail by that burst; an unreadable release directory is reporting
    absence only and yields no split (never a verdict input).
    """
    try:
        paths = sorted((home / "work" / "releases").glob("*.json"))
    except OSError:
        return []
    releases = set()
    for path in paths:
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(row, dict) or row.get("phase") != "delivered":
            continue
        at = row.get("delivered_at")
        if isinstance(at, (int, float)) and not isinstance(at, bool) and now - window_s <= at <= now:
            releases.add(float(at))
    return sorted(releases)


def _delivery_holds(home: Path, now: float,
                    window_s: float = WINDOW_S) -> list[tuple[float, float]]:
    """Sorted [hold_started_at, hold_released_at] windows of delivered promotions.

    A promotion's activation hold writes the site ``hold`` file at
    ``lock_wait.hold_started_at`` and releases it at ``delivered_at`` (or
    ``lock_wait.acquired_at`` when the release stamp is absent). A wake whose
    wait interval overlaps one of these windows was fenced by the hold, so the
    queue head could not take a free slot even though capacity was open. The
    split is reporting-only and never changes a verdict; unreadable release
    records are omitted rather than guessed.
    """
    try:
        paths = sorted((home / "work" / "releases").glob("*.json"))
    except OSError:
        return []
    holds = []
    for path in paths:
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(row, dict) or row.get("phase") != "delivered":
            continue
        lock_wait = row.get("lock_wait")
        if not isinstance(lock_wait, dict):
            continue
        start = lock_wait.get("hold_started_at")
        end = row.get("delivered_at")
        if not (isinstance(end, (int, float)) and not isinstance(end, bool)):
            end = lock_wait.get("acquired_at")
        numeric = (isinstance(start, (int, float)) and not isinstance(start, bool)
                   and isinstance(end, (int, float)) and not isinstance(end, bool)
                   and start < end and end >= now - window_s and start <= now)
        if numeric:
            holds.append((float(start), float(end)))
    return sorted(holds)


def _hold_phase_split(home: Path, now: float,
                      window_s: float = WINDOW_S) -> dict:
    """Split delivered promotions' fence time into its three phases.

    A promotion fences new wakes from its early hold (``created_at``) through
    the check stage to ``waiting_since``, then waits for running wakes to
    release the shared dispatch lock until ``lock_wait.acquired_at``, then
    activates and observes until ``delivered_at``. The medians answer where
    the hold actually goes so hold-frequency policy is not argued over a
    single total. Only delivered records whose stamps are numeric, ordered
    and inside the window count; unreadable or partial records are skipped,
    never guessed. ``early_fenced`` counts releases whose hold started within
    5 s of ``created_at`` (the 2026-12-22 fence-at-promotion-start path).
    """
    try:
        paths = sorted((home / "work" / "releases").glob("*.json"))
    except OSError:
        return {"n": 0}
    check_s: list[float] = []
    drain_s: list[float] = []
    activate_s: list[float] = []
    early_fenced = 0
    for path in paths:
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(row, dict) or row.get("phase") != "delivered":
            continue
        lock_wait = row.get("lock_wait")
        if not isinstance(lock_wait, dict):
            continue
        stamps = [row.get("created_at"), row.get("waiting_since"),
                  lock_wait.get("acquired_at"), row.get("delivered_at")]
        if not all(isinstance(s, (int, float)) and not isinstance(s, bool) for s in stamps):
            continue
        created, waiting, acquired, delivered = (float(s) for s in stamps)
        if not (created <= waiting <= acquired <= delivered):
            continue
        if delivered < now - window_s or created > now:
            continue
        check_s.append(waiting - created)
        drain_s.append(acquired - waiting)
        activate_s.append(delivered - acquired)
        started = lock_wait.get("hold_started_at")
        if isinstance(started, (int, float)) and not isinstance(started, bool):
            if abs(float(started) - created) <= 5.0:
                early_fenced += 1
    if not check_s:
        return {"n": 0}
    return {"n": len(check_s), "check": sorted(check_s), "drain": sorted(drain_s),
            "activate": sorted(activate_s), "early_fenced": early_fenced}


def _hold_overlap_split(paired: list, holds: list[tuple[float, float]],
                        long_s: float = LONG_S) -> tuple[list[float], list[float]]:
    """(long waits overlapping a promotion hold, long waits not overlapping one).

    The interval is the wake's key epoch to its first select. It overlaps a hold
    when a hold window started before the select and released after the epoch,
    which is the observable condition for a queued start fenced by the quiet
    lock. Only long waits are split because short ones are not the tail.
    """
    inside: list[float] = []
    outside: list[float] = []
    for _role, wait, _holders, at, _alive, _dur in paired:
        if wait < long_s:
            continue
        epoch = at - wait
        if any(start < at and end > epoch for start, end in holds):
            inside.append(wait)
        else:
            outside.append(wait)
    return sorted(inside), sorted(outside)


def _max_slot_occupancy(spans: list[tuple[str, float, float]],
                        start: float, end: float) -> int:
    """Most closed select spans active at one instant inside ``[start, end)``.

    Closed select spans are a lower bound on running wakes; the caller passes
    only spans that occupy a shared dispatch slot.
    """
    if end <= start:
        return 0
    points: list[tuple[float, int]] = []
    for _wake, span_start, span_end in spans:
        if span_end <= start or span_start >= end:
            continue
        points.append((max(span_start, start), 1))
        points.append((min(span_end, end), -1))
    points.sort()
    current = peak = 0
    for _at, delta in points:
        current += delta
        peak = max(peak, current)
    return peak


def _admission_slot_split(records: list[tuple[str, str, float, float, float, float]],
                          request_clocks: dict[str, float],
                          holds: list[tuple[float, float]],
                          spans: list[tuple[str, float, float]],
                          slot_max: int,
                          long_s: float = LONG_S) -> dict[str, list[float]]:
    """Split long request-to-admission waits by hold overlap and slot fullness.

    The interval is [request clock, key epoch]. Waits overlapping a delivered
    promotion hold are counted separately (the hold fences new starts); the rest
    are split by whether the closed select spans show every shared slot held at
    some instant during the wait. Closed spans are a lower bound on occupancy, so
    'never full' can overstate free slots; it is not proof a slot was free.
    """
    inside_hold: list[float] = []
    full: list[float] = []
    never_full: list[float] = []
    for wake, _role, _wait, epoch, _at, _outcome in records:
        requested = request_clocks.get(wake)
        if requested is None:
            continue
        wait = max(0.0, epoch - requested)
        if wait < long_s:
            continue
        if any(start < epoch and end > requested for start, end in holds):
            inside_hold.append(wait)
        elif _max_slot_occupancy(spans, requested, epoch) >= slot_max:
            full.append(wait)
        else:
            never_full.append(wait)
    return {"inside_hold": sorted(inside_hold), "full": sorted(full),
            "never_full": sorted(never_full)}


def _slot_full_fraction(spans: list[tuple[str, float, float]],
                        start: float, end: float, slot_max: int) -> float:
    """Fraction of [start, end] during which closed select spans hold every shared slot.

    The ``full at some instant`` split counts a wait once no matter how briefly the cap
    bound. This measures the binding duration: closed spans are the same lower bound,
    so the fraction can understate a true full set but never overstate one.
    """
    if end <= start:
        return 0.0
    points: list[tuple[float, int]] = []
    for _wake, left, right in spans:
        a, b = max(left, start), min(right, end)
        if a < b:
            points.append((a, 1))
            points.append((b, -1))
    points.sort()
    full = 0.0
    running = 0
    last = start
    index = 0
    while index < len(points):
        at = points[index][0]
        if running >= slot_max:
            full += at - last
        delta = 0
        while index < len(points) and points[index][0] == at:
            delta += points[index][1]
            index += 1
        running += delta
        last = at
    if running >= slot_max:
        full += end - last
    return full / (end - start)


def _outside_hold_full_fractions(records: list[tuple[str, str, float, float, float, float]],
                                 request_clocks: dict[str, float],
                                 holds: list[tuple[float, float]],
                                 spans: list[tuple[str, float, float]],
                                 slot_max: int,
                                 long_s: float = LONG_S) -> list[float]:
    """Per-wait full-set duration fractions for long waits outside a promotion hold."""
    fractions: list[float] = []
    for wake, _role, _wait, epoch, _at, _outcome in records:
        requested = request_clocks.get(wake)
        if requested is None:
            continue
        wait = max(0.0, epoch - requested)
        if wait < long_s:
            continue
        if any(start < epoch and end > requested for start, end in holds):
            continue
        fractions.append(_slot_full_fraction(spans, requested, epoch, slot_max))
    return sorted(fractions)


def _pressure_windows(home: Path, now: float,
                      window_s: float = WINDOW_S) -> list[tuple[float, float]] | None:
    """Merged host-pressure windows [first non-GREEN edge, GREEN edge + recovery].

    Reads ``signals/edges.jsonl``: a non-GREEN edge opens pressure and the next
    GREEN edge closes it, extended by PRESSURE_RECOVERY_S because wake.py keeps the cap
    of 1 during recovery. An edge sequence that never turns GREEN stays open to ``now``.
    Also adds the latest start-ledger recovery marker (``_pressure_last`` /
    ``_pressure_hold_last``): wake.py anchors recovery at the last pressure-mode start
    and reopens it at the completion of a wake that entered under pressure when the
    window had lapsed, which emits no signal edge. Earlier marker reopenings are not
    retained in the ledger. A stale or missing reading emits no edge, so the true
    pressure time can only be longer; None means the edge log is unreadable (reporting
    absence, not no pressure).
    """
    path = Path(home) / "signals" / "edges.jsonl"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    names = "|".join(re.escape(name) for name in PRESSURE_SIGNALS)
    pattern = re.compile(r'"name": "(?:' + names + r')"')
    rows: list[tuple[float, int, str, dict]] = []
    for order, match in enumerate(pattern.finditer(text)):
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.start())
        line = text[start:] if end == -1 else text[start:end]
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("name") not in PRESSURE_SIGNALS:
            continue
        at = _at_seconds(row)
        if at is not None:
            rows.append((at, order, str(row.get("name")), row))
    rows.sort(key=lambda item: (item[0], item[1]))
    open_start: dict[str, float] = {}
    raw: list[tuple[float, float]] = []
    for at, _order, name, row in rows:
        if row.get("state") == "OK" and row.get("value") == "GREEN":
            started = open_start.pop(name, None)
            if started is not None:
                raw.append((started, at + PRESSURE_RECOVERY_S))
        elif name not in open_start:
            open_start[name] = at
    for started in open_start.values():
        raw.append((started, max(now, started) + PRESSURE_RECOVERY_S))
    try:
        ledger = json.loads((Path(home) / "wake-start-ledger.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ledger = None
    if isinstance(ledger, dict):
        for key in ("_pressure_last", "_pressure_hold_last"):
            at = ledger.get(key)
            if isinstance(at, (int, float)) and not isinstance(at, bool):
                raw.append((float(at), float(at) + PRESSURE_RECOVERY_S))
    merged: list[tuple[float, float]] = []
    for start, end in sorted(raw):
        if end <= now - window_s or start >= now:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _pressure_cap_split(records: list[tuple[str, str, float, float, float, float]],
                        request_clocks: dict[str, float],
                        holds: list[tuple[float, float]],
                        pressure_windows: list[tuple[float, float]],
                        spans: list[tuple[str, float, float]],
                        slot_max: int,
                        long_s: float = LONG_S) -> dict:
    """Outside-hold long waits split by overlap with a host-pressure window.

    Any overlap counts; a wait spanning both pressure and healthy time is classified
    under pressure. For overlapping waits it checks whether at least one shared slot was
    held during the pressure overlap (effective cap there is 1, not ``slot_max``) and
    counts never-full-at-``slot_max`` waits on each side.
    """
    overlap: list[float] = []
    outside: list[float] = []
    held_cap1 = 0
    never_full = 0
    never_full_outside = 0
    for wake, _role, _wait, epoch, _at, _outcome in records:
        requested = request_clocks.get(wake)
        if requested is None:
            continue
        wait = max(0.0, epoch - requested)
        if wait < long_s:
            continue
        if any(start < epoch and end > requested for start, end in holds):
            continue
        windows = [(max(start, requested), min(end, epoch))
                   for start, end in pressure_windows if start < epoch and end > requested]
        peak = _max_slot_occupancy(spans, requested, epoch)
        if windows:
            overlap.append(wait)
            if peak < slot_max:
                never_full += 1
            if any(end > start and _max_slot_occupancy(spans, start, end) >= 1
                   for start, end in windows):
                held_cap1 += 1
        else:
            outside.append(wait)
            if peak < slot_max:
                never_full_outside += 1
    return {"overlap": sorted(overlap), "outside": sorted(outside),
            "held_cap1": held_cap1, "never_full": never_full,
            "never_full_outside": never_full_outside}


def _release_burst_split(paired: list, releases: list[float],
                         burst_s: float = BURST_AFTER_RELEASE_S) -> tuple[list[float], list[float]]:
    """(wait seconds of starts inside a release burst, of other starts).

    A wake's key epoch is ``select_at - wait``; a wake counts as a burst start when
    that epoch falls within ``burst_s`` after a delivery hold release. The split is
    descriptive: the thresholds stay those of the wait tail overall.
    """
    burst: list[float] = []
    other: list[float] = []
    if not releases:
        return burst, other
    for _role, wait, _held, at, _alive, _dur in paired:
        epoch = at - wait
        index = bisect.bisect_right(releases, epoch) - 1
        if index >= 0 and epoch - releases[index] <= burst_s:
            burst.append(wait)
        else:
            other.append(wait)
    return sorted(burst), sorted(other)


#: A burst start that has not selected within this long queued behind the batch's slots.
BATCH_ADMIT_S = 60.0


def _release_batches(paired: list, releases: list[float],
                     burst_s: float = BURST_AFTER_RELEASE_S) -> list[list[float]]:
    """Sorted waits per delivery release of paired starts keyed inside its burst window.

    Uses the same newest-release-at-or-before-epoch rule as
    ``_release_burst_split``: a start belongs to the release whose key-epoch window
    contains it. Releases with no paired start are omitted. Reporting only; it
    shows whether a release starts more wakes than the slot cap can admit at once.
    """
    batches: dict[int, list[float]] = {}
    for _role, wait, _held, at, _alive, _dur in paired:
        epoch = at - wait
        index = bisect.bisect_right(releases, epoch) - 1
        if index >= 0 and epoch - releases[index] <= burst_s:
            batches.setdefault(index, []).append(wait)
    return [sorted(batches[index]) for index in sorted(batches)]


def _percentile(sorted_waits: list[float], q: float) -> float:
    if not sorted_waits:
        return 0.0
    index = min(len(sorted_waits) - 1, int(q * len(sorted_waits)))
    return sorted_waits[index]


def _wake_spans(events: list[dict], now: float, window_s: float = WINDOW_S) -> list[tuple[float, float]]:
    """Observed [key epoch, outcome] spans, used as concurrent-start context.

    These are not slot occupancy spans. The key epoch is the admission clock
    (CLI startup time for an immediate start, just before the slot claim;
    refreshed to admission time after a real hold or slot wait), and historical
    keys minted before that refresh keep the CLI startup clock, so those spans
    count queued starts before they hold a slot. Starts with no first select are
    absent; starts without an outcome
    are included only up to the cut the attempt can reach -- the select row's
    ``ceiling_s`` when it carries one, else the 30-minute fallback (route caps here
    run to 4200 s, so a fixed 30 minutes dropped wakes still inside their real
    cap). The result describes observed concurrent-start context, not running
    minds or slot use.
    """
    first: dict[str, float] = {}
    ceiling: dict[str, float] = {}
    outcome_at: dict[str, float] = {}
    for row in events:
        if not isinstance(row, dict):
            continue
        wake = row.get("wake")
        event = row.get("event")
        at = _at_seconds(row)
        parsed = _epoch(wake) if isinstance(wake, str) else None
        if parsed is None or at is None:
            continue
        if event == "outcome":
            outcome_at.setdefault(wake, at)
        elif event in ("select", "none"):
            if wake not in first:
                first[wake] = parsed[1]
                value = row.get("ceiling_s")
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                    ceiling[wake] = float(value)
    spans = []
    window_start = now - window_s
    for wake, start in first.items():
        outcome = outcome_at.get(wake)
        if outcome is None and now - start > ceiling.get(wake, WAKE_HARD_CAP_S):
            continue
        end = min(outcome if outcome is not None else now, now)
        clipped_start = max(start, window_start)
        if end > clipped_start:
            spans.append((clipped_start, end))
    return spans


def _mean_concurrent(spans: list[tuple[float, float]], now: float,
                     window_s: float = WINDOW_S) -> float:
    """Mean observed concurrent key spans over the whole window."""
    return sum(end - start for start, end in spans) / window_s


def _mean_span_concurrent(spans: list[tuple[str, float, float]], now: float,
                          window_s: float = WINDOW_S) -> float:
    """Mean number of selected wakes running at once over the whole window.

    Each paired [first select, outcome) span is a wake known to hold a slot for
    that interval, so their overlap integral is a lower bound on slot use (wakes
    whose outcome row is missing are excluded, and a span is clipped to the
    window). Against the slot cap it says how full the fleet runs on the clock,
    not what a waiting wake faced: that is ``_occupancy_when_waiting``, and a
    clock mean below the cap is not by itself evidence of serialization
    (2026-12-18: p50 2 of 5 on the clock, p50 5 of 5 30 s before a long
    select, yet 41 of 106 long waits had a slot open there).
    """
    start = now - window_s
    busy = 0.0
    for _wake, left, right in spans:
        lo, hi = max(left, start), min(right, now)
        if hi > lo:
            busy += hi - lo
    return busy / window_s


def _wait_slot_classes(paired: list, spans: list[tuple[str, float, float]], slot_max: int,
                       long_s: float = LONG_S) -> list[tuple[int, str, bool]]:
    """(row index, "full"|"never-full", began with a free slot) for each long wait.

    ``paired`` rows carry (wake, role, wait, key spans, select at, other key spans,
    post-select duration); the wake names its own span, so a wait is matched by key
    rather than by its select instant (two wakes can select in the same second). For
    each long wait the closed select spans of other wakes are swept over [key epoch,
    select); at least ``slot_max`` of them at one instant means every slot was held.
    The spans exclude starts not yet selected and wakes with a missing outcome, so
    "never-full" is only as good as the lower bound: it is the case worth separating,
    because there the wake waited while a slot was free. The third field narrows that
    case to waits that started while fewer than ``slot_max`` slots were held: a start
    that began with every slot busy was queued for capacity and is not a mystery even
    if one holder ended before its select.
    """
    by_select: dict[float, list[tuple[float, float]]] = {}
    for _role, left, right in spans:
        by_select.setdefault(left, []).append((left, right))
    holders = [(left, right) for group in by_select.values() for left, right in group]
    classes: list[tuple[int, str, bool]] = []
    for index, (_role, wait, _held, at, _alive, _dur) in enumerate(paired):
        if wait < long_s:
            continue
        start = at - wait
        points = []
        for other_at, group in by_select.items():
            for left, right in group:
                if other_at == at or right <= start or left >= at:
                    continue
                points.append((max(left, start), 1))
                points.append((min(right, at), -1))
        points.sort()
        running = peak = 0
        for _instant, delta in points:
            running += delta
            peak = max(peak, running)
        if peak >= slot_max:
            classes.append((index, "full", False))
        else:
            began_free = sum(1 for left, right in holders if left <= start < right) < slot_max
            classes.append((index, "never-full", began_free))
    return classes


def _wait_slot_split(paired: list, spans: list[tuple[str, float, float]], slot_max: int,
                     long_s: float = LONG_S,
                     classes: list[tuple[int, str, bool]] | None = None,
                     ) -> tuple[list[float], list[float], list[float]]:
    """(long waits that never saw every slot held, that did, that began with a free slot and
    still saw no full set), from ``_wait_slot_classes`` (recomputed when not passed)."""
    if classes is None:
        classes = _wait_slot_classes(paired, spans, slot_max, long_s)
    never_full = sorted(paired[index][1] for index, kind, _free in classes if kind == "never-full")
    was_full = sorted(paired[index][1] for index, kind, _free in classes if kind == "full")
    began_free = sorted(paired[index][1] for index, kind, free in classes
                        if kind == "never-full" and free)
    return never_full, was_full, began_free


def _handoff_by_class(paired: list, spans: list[tuple[str, float, float]],
                      classes: list[tuple[int, str, bool]], slack_s: float = 5.0,
                      ) -> dict[str, list[int]]:
    """{class: [handoffs, count]} of long waits whose select came within ``slack_s`` of a span end.

    The same closed select spans as ``_handoff_share``: a handoff means a slot freed just
    as the start selected. In the never-full class the sweep found a slot free for the
    whole wait, so a handoff there points at the ticket queue (an earlier live ticket
    holds the queue while its holder cannot take a slot), not at the slot count. Spans
    are a lower bound, so both counts are floors.
    """
    ends = sorted(right for _role, _left, right in spans)
    out = {"never-full": [0, 0], "full": [0, 0]}
    for index, kind, _free in classes:
        at = paired[index][3]
        out[kind][1] += 1
        position = bisect.bisect_right(ends, at)
        if position > 0 and at - ends[position - 1] <= slack_s:
            out[kind][0] += 1
    return out


def _handoff_share(paired: list, spans: list[tuple[str, float, float]],
                   slack_s: float = 5.0) -> tuple[int, int]:
    """(long waits, short waits) whose select came within ``slack_s`` of another span's end.

    A start that takes a slot the instant a wake ends is the late-start
    signature of the dispatch queue: it was waiting for a slot, not for the
    engine. The spans are the same closed select spans (a lower bound), so a
    start that followed an unseen holder is not counted; the share is a floor
    on handoffs, not a count of queued wakes.
    """
    ends = sorted(right for _role, _left, right in spans)
    long_n = short_n = 0
    for _role, wait, _held, at, _alive, _dur in paired:
        index = bisect.bisect_right(ends, at)
        handoff = index > 0 and at - ends[index - 1] <= slack_s
        if wait >= LONG_S:
            long_n += handoff
        else:
            short_n += handoff
    return long_n, short_n


def _key_span_at_or_above_cap_share(spans: list[tuple[float, float]], now: float, slot_max: int,
                                    window_s: float = WINDOW_S) -> float:
    """Fraction of the window with at least ``slot_max`` observed key spans."""
    start = now - window_s
    points = sorted((at, delta) for left, right in spans
                    for at, delta in ((left, 1), (right, -1)))
    full = 0.0
    last = start
    running = 0
    index = 0
    while index < len(points):
        event_at = points[index][0]
        at = min(max(event_at, start), now)
        if running >= slot_max:
            full += at - last
        delta = 0
        while index < len(points) and points[index][0] == event_at:
            delta += points[index][1]
            index += 1
        running += delta
        last = at
    if last < now:
        if running >= slot_max:
            full += now - last
    return full / window_s


def evaluate(home: Path, now: float) -> tuple[int, list[str]]:
    """Return (exit_code, message lines) for the ledger under ``home``."""
    ledger = home / "engine" / "routing-ledger.jsonl"
    try:
        lines = _tail_lines(ledger)
    except OSError as exc:
        return 3, [f"cannot read routing ledger {ledger}: {exc}"]
    events = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            events.append(row)
    attempt_seconds, unclosed_attempts = _attempt_slot_seconds(events, now)
    paired = paired_waits_detailed(events, now)
    records = _paired_records(events, now)
    request_clocks, explicit_clocks = _request_clocks(home, [record[0] for record in records])
    admission_waits = _request_to_admission(records, request_clocks)
    if len(paired) < MIN_PAIRED:
        return 3, [
            f"wake-preselect-wait UNKNOWN: only {len(paired)} paired wake(s) in the last 24 h "
            f"(need {MIN_PAIRED}); ledger tail had {len(events)} usable row(s)"
        ]
    waits = sorted(wait for _role, wait, _holders, _at, _alive, _dur in paired)
    recent = paired[-RECENT_N:]
    recent_waits = [wait for _role, wait, _holders, _at, _alive, _dur in recent]
    long_recent = sum(1 for wait in recent_waits if wait >= LONG_S)
    red_recent = sum(1 for wait in recent_waits if wait >= RED_S)
    worst_role = max(paired, key=lambda item: item[1])[0]
    share = long_recent / len(recent_waits) if recent_waits else 0.0
    red_share = red_recent / len(recent_waits) if recent_waits else 0.0
    p90 = _percentile(waits, 0.9)
    slot_max = _slot_max(home)
    full = [wait for _role, wait, holders, _at, _alive, _dur in paired if holders >= slot_max]
    free = [wait for _role, wait, holders, _at, _alive, _dur in paired if holders < slot_max]
    # This wake holds one slot at its own select, so all other slots busy is
    # slot_max - 1 other selected spans. A strict whole-second occupancy check
    # below separately detects only cap breaches the ledger can prove.
    holding = sorted(wait for _role, wait, _holders, _at, alive, _dur in paired if alive >= slot_max - 1)
    not_holding = sorted(wait for _role, wait, _holders, _at, alive, _dur in paired if alive < slot_max - 1)
    holding_dur = sorted(dur for _role, _wait, _holders, _at, alive, dur in paired if alive >= slot_max - 1)
    not_holding_dur = sorted(dur for _role, _wait, _holders, _at, alive, dur in paired if alive < slot_max - 1)
    # The supervisor claims a slot before routing selects. The new occupancy
    # line measures provable whole-second occupancy breaches; the per-wake
    # band below is instead the meaningful comparison to at least all other
    # slots busy.
    closed_spans, open_ended = _select_spans(events, now)
    # Interactive roles (speaker) hold a dedicated lane outside the shared cap;
    # count only spans that occupy one of the slot_max shared slots.
    closed_spans = routing_occupancy.slot_spans(closed_spans)
    occupancy_peak = _occupancy_peak(closed_spans)
    breaches = _occupancy_violations(closed_spans, slot_max)
    spans = _wake_spans(events, now)
    busy = _key_span_at_or_above_cap_share(spans, now, slot_max)
    classes = _wait_slot_classes(paired, closed_spans, slot_max)
    never_full, was_full, began_free = _wait_slot_split(paired, closed_spans, slot_max,
                                                        classes=classes)
    handoff_class = _handoff_by_class(paired, closed_spans, classes)
    releases = _delivery_releases(home, now)
    batches = _release_batches(paired, releases)
    batch_line = (
        f"release batches: {len(batches)} release(s) started "
        f"{sum(len(batch) for batch in batches)} paired wake(s) "
        f"(mean {sum(len(b) for b in batches) / len(batches):.1f}, "
        f"max {max(len(b) for b in batches)} per release); per release mean "
        f"{sum(sum(1 for w in b if w < BATCH_ADMIT_S) for b in batches) / len(batches):.1f} "
        f"selected within {BATCH_ADMIT_S:.0f} s, "
        f"{sum(sum(1 for w in b if w >= BATCH_ADMIT_S) for b in batches) / len(batches):.1f} "
        f"queued longer, "
        f"{sum(sum(1 for w in b if w >= LONG_S) for b in batches) / len(batches):.1f} "
        f"waited >= {LONG_S:.0f} s "
        f"(a batch larger than the {slot_max}-slot cap queues the excess for a wake turn)"
        if batches else
        "release batches: no paired wake started in a delivery release burst"
    )
    handoff_long, handoff_short = _handoff_share(paired, closed_spans)
    burst_waits, other_waits = _release_burst_split(paired, releases)
    burst_long = sum(1 for wait in burst_waits if wait >= LONG_S)
    holds = _delivery_holds(home, now)
    hold_inside, hold_outside = _hold_overlap_split(paired, holds)
    admission_inside, admission_outside = _admission_hold_split(records, request_clocks, holds)
    admission_slots = _admission_slot_split(records, request_clocks, holds,
                                            closed_spans, slot_max)
    outside_hold_fractions = _outside_hold_full_fractions(
        records, request_clocks, holds, closed_spans, slot_max)
    pressure_windows = _pressure_windows(home, now)
    if pressure_windows is not None:
        pressure_split = _pressure_cap_split(records, request_clocks, holds,
                                             pressure_windows, closed_spans, slot_max)
        pressure_line = (
            f"host-pressure cap overlap: {len(pressure_split['overlap'])} of "
            f"{len(pressure_split['overlap']) + len(pressure_split['outside'])} outside-hold "
            f"long waits overlap a pressure window (p50 "
            f"{_percentile(pressure_split['overlap'], 0.5):.0f} s); the effective cap there "
            f"is 1, and at least one shared slot was held during the pressure overlap for "
            f"{pressure_split['held_cap1']} of {len(pressure_split['overlap'])}; of the "
            f"{len(admission_slots['never_full'])} never-full-at-cap-{slot_max} waits, "
            f"{pressure_split['never_full']} overlap pressure and "
            f"{pressure_split['never_full_outside']} outside"
            f" (edge rows plus the latest recovery marker only: non-GREEN reading "
            f"through {PRESSURE_RECOVERY_S:.0f} s recovery; earlier marker-reopened "
            f"recovery windows are not retained and a stale or missing reading emits "
            f"no edge, a lower bound)"
            if pressure_split["overlap"] else
            f"host-pressure cap overlap: none of {len(pressure_split['outside'])} "
            f"outside-hold long waits overlap a pressure window (edge rows plus the "
            f"latest recovery marker only; earlier marker-reopened windows are not "
            f"retained and a stale or missing reading emits no edge, a lower bound)"
        )
    else:
        pressure_line = ("host-pressure cap overlap: signals/edges.jsonl unreadable, "
                         "pressure-cap split UNKNOWN")
    admission_slot_total = (len(admission_slots["inside_hold"])
                            + len(admission_slots["full"])
                            + len(admission_slots["never_full"]))
    covered_s, merged_holds = _hold_union(holds, now)
    hold_durations = sorted(end - start for start, end in merged_holds)
    hold_gaps = sorted(merged_holds[i + 1][0] - merged_holds[i][1]
                       for i in range(len(merged_holds) - 1))
    hold_coverage_line = (
        f"promotion hold coverage: {covered_s / WINDOW_S:.0%} of the last 24 h "
        f"({len(merged_holds)} hold window(s), p50 "
        f"{_percentile(hold_durations, 0.5):.0f} s, max "
        f"{hold_durations[-1]:.0f} s, p50 gap {_percentile(hold_gaps, 0.5):.0f} s); "
        f"every covered wake start waits in place for the release"
        if holds else
        "promotion hold coverage: no readable delivered release hold window in the window"
    )
    phases = _hold_phase_split(home, now)
    hold_phase_line = (
        f"promotion hold phase split: {phases['n']} delivered release(s), check p50 "
        f"{_percentile(phases['check'], 0.5):.0f} s, activation drain-wait for running wakes "
        f"p50 {_percentile(phases['drain'], 0.5):.0f} s, activation p50 "
        f"{_percentile(phases['activate'], 0.5):.0f} s; fence began at promotion start "
        f"(during check) for {phases['early_fenced']} of {phases['n']}"
        if phases["n"] else
        "promotion hold phase split: no delivered release with ordered phase stamps in the window"
    )
    admission_hold_line = (
        f"request-to-admission wait by promotion hold overlap: {len(admission_inside)} of "
        f"{len(admission_inside) + len(admission_outside)} wake(s) overlap a hold "
        f"(p50 {_percentile(admission_inside, 0.5):.0f} s, "
        f"{sum(1 for w in admission_inside if w >= LONG_S)} waited >= {LONG_S:.0f} s); "
        f"outside holds {len(admission_outside)} (p50 "
        f"{_percentile(admission_outside, 0.5):.0f} s, "
        f"{sum(1 for w in admission_outside if w >= LONG_S)} waited >= {LONG_S:.0f} s); "
        f"a hold fences new starts until the drain releases (the drain is kept alive only "
        f"by wakes already holding a slot, not by queued starts)"
    )
    admission_slot_line = (
        f"request-to-admission long waits ({LONG_S:.0f} s+): {admission_slot_total}; "
        + (f"inside a promotion hold {len(admission_slots['inside_hold'])} (p50 "
           f"{_percentile(admission_slots['inside_hold'], 0.5):.0f} s); "
           if holds else
           "hold overlap unavailable (no readable delivered release hold window); ")
        + f"outside a hold {len(admission_slots['full']) + len(admission_slots['never_full'])} "
        f"(full at some instant {len(admission_slots['full'])}, never full "
        f"{len(admission_slots['never_full'])}; closed select spans only, a lower bound, "
        f"so 'never full' can overstate free slots)"
        + (f"; outside-hold full-set duration fraction p50 "
           f"{_percentile(outside_hold_fractions, 0.5):.2f}, "
           f"{sum(1 for f in outside_hold_fractions if f >= 0.9)}/"
           f"{len(outside_hold_fractions)} full >=90% of the wait"
           if outside_hold_fractions else "")
    )
    hold_line = (
        f"pre-select long waits overlapping a promotion activation hold: {len(hold_inside)} of "
        f"{len(hold_inside) + len(hold_outside)} p50 {_percentile(hold_inside, 0.5):.0f} s; "
        f"outside holds {len(hold_outside)} p50 {_percentile(hold_outside, 0.5):.0f} s "
        f"(a hold fences new wake starts while it drains running wakes; the quiet lock "
        f"refuses them, so their queue wait overlaps the hold window)"
        if holds else
        "long waits overlapping a promotion activation hold: no readable delivered release "
        "hold window in the window"
    )
    burst_line = (
        f"starts within {BURST_AFTER_RELEASE_S:.0f} s of a delivery hold release: "
        f"{len(burst_waits)} of {len(paired)} paired wakes, {burst_long} of "
        f"{len(never_full) + len(was_full)} long pre-select waits; wait p50 "
        f"{_percentile(burst_waits, 0.5):.0f} s p90 {_percentile(burst_waits, 0.9):.0f} s "
        f"against other starts p50 {_percentile(other_waits, 0.5):.0f} s "
        f"p90 {_percentile(other_waits, 0.9):.0f} s "
        f"(a release resumes every owed role at once; the hold itself suppresses starts, "
        f"so its burst appears here as queue wait)" if releases else
        "starts within a delivery hold release burst: no readable delivered release in the window"
    )
    # The window mean answers how busy the plant is on the clock, not what a
    # waiting wake faced. The waiting band is the discriminating number: a long
    # wait at an instant with a free slot waited for something other than a
    # full slot set, so a mean below the cap alone cannot be read as
    # serialization (2026-12-18: occupancy p50 2 of 5 at 30 s before a long
    # select, with 576 of 1,253 long waits below the cap there).
    long_occ, short_occ = _occupancy_when_waiting(paired, closed_spans, slot_max)
    long_idle = sum(1 for count in long_occ if count < slot_max)
    observed_attempt_s = sum(slot["seconds"] for slot in attempt_seconds.values())
    timeout_attempt_s = sum(slot["timeout_seconds"] for slot in attempt_seconds.values())
    timeout_candidates = sorted(attempt_seconds.items(),
                                key=lambda item: (-item[1]["timeout_seconds"], item[0]))
    timeout_share = timeout_attempt_s / observed_attempt_s if observed_attempt_s else 0.0
    timeout_line = (
        f"timeout slot-seconds by candidate in last 24 h: {timeout_attempt_s:.0f} of "
        f"{observed_attempt_s:.0f} observed attempt s ({timeout_share:.0%}): "
        + ("; ".join(f"{key} {slot['timeout_seconds']:.0f} s ({slot['timeouts']} timeout(s))"
                     for key, slot in timeout_candidates if slot["timeout_seconds"] > 0)[:1200]
           or "none")
        + (f"; {unclosed_attempts} selected attempt(s) remain open/unknown" if unclosed_attempts else "")
    )
    by_candidate = "; ".join(
        f"{key} {slot['seconds'] / 3600:.1f} h"
        for key, slot in sorted(attempt_seconds.items(), key=lambda item: -item[1]["seconds"])
        if slot["seconds"] > 0)
    slot_line = (f"slot-hours by candidate in last 24 h: {by_candidate}" if by_candidate
                 else "slot-hours by candidate in last 24 h: none")
    admission_line = (
        f"request-to-admission wait (work record request clock to key epoch, outside the "
        f"pre-select gap): {len(admission_waits)} of {len(paired)} paired wake(s) have a "
        f"request clock ({explicit_clocks} explicit requested_at, "
        f"{len(admission_waits) - explicit_clocks} historical started_at)"
        + (f", p50 {_percentile(admission_waits, 0.5):.0f} s, "
           f"p90 {_percentile(admission_waits, 0.9):.0f} s, max {admission_waits[-1]:.0f} s, "
           f"{sum(1 for w in admission_waits if w >= LONG_S)} waited >= {LONG_S:.0f} s"
           if admission_waits else "")
        + (f"; {len(paired) - len(admission_waits)} of {len(paired)} paired wake(s) have no "
           f"readable work record" if len(admission_waits) < len(paired) else "")
    )
    detail = [
        f"paired wakes in last 24 h: {len(paired)}",
        f"pre-select wait p50 {_percentile(waits, 0.5):.0f} s, "
        f"p90 {p90:.0f} s, max {waits[-1]:.0f} s ({worst_role})",
        admission_line,
        admission_hold_line,
        admission_slot_line,
        pressure_line,
        hold_coverage_line,
        hold_phase_line,
        f"last {len(recent_waits)} paired: {long_recent} waited >= {LONG_S:.0f} s ({share:.0%}), "
        f"{red_recent} waited >= {RED_S:.0f} s ({red_share:.0%})",
        f"key-span count at least {slot_max} at key: {len(full)} wake(s), "
        f"{sum(1 for w in full if w >= LONG_S)} waited >= {LONG_S:.0f} s; "
        f"below {slot_max}: {len(free)} wake(s), "
        f"{sum(1 for w in free if w >= LONG_S)} waited >= {LONG_S:.0f} s",
        f"selected span occupancy: peak {occupancy_peak} of cap {slot_max} over {len(closed_spans)} "
        f"closed select span(s); "
        + (f"{len(breaches)} instant(s) above the cap, worst {max(count for _at, count in breaches)}"
           if breaches else "no instant above the cap")
        + (f"; {open_ended} selected wake(s) have missing or unusable outcomes, so their end is "
           f"UNKNOWN and they are not counted" if open_ended else ""),
        f"mean selected wakes running: {_mean_span_concurrent(closed_spans, now):.2f} of cap {slot_max} "
        f"(over the closed select spans; a lower bound on slot use, and a clock average: read it with "
        f"the waiting band below, not as a cause)",
        f"selected wakes running 30 s before a long pre-select wait's select: "
        f"p50 {_percentile([float(c) for c in long_occ], 0.5):.0f} of cap {slot_max}, "
        f"{long_idle} of {len(long_occ)} long pre-select wait(s) had a slot open at that instant "
        f"(a lower bound, so this overstates free slots; a short wait's p50 there is "
        f"{_percentile([float(c) for c in short_occ], 0.5):.0f})",
        f"pre-select wait p50 by other selected spans at first select (running, not queued): "
        f">= {slot_max - 1} {_percentile(holding, 0.5):.0f} s ({len(holding)} wake(s)), "
        f"{sum(1 for w in holding if w >= LONG_S)} waited >= {LONG_S:.0f} s; "
        f"< {slot_max - 1} {_percentile(not_holding, 0.5):.0f} s ({len(not_holding)} wake(s)), "
        f"{sum(1 for w in not_holding if w >= LONG_S)} waited >= {LONG_S:.0f} s",
        f"post-select duration p50 by running band: >= {slot_max - 1} others "
        f"{_percentile(holding_dur, 0.5):.0f} s ({len(holding_dur)} wake(s)); "
        f"< {slot_max - 1} {_percentile(not_holding_dur, 0.5):.0f} s ({len(not_holding_dur)} wake(s))",
        timeout_line,
        slot_line,
        f"pre-select long waits ({LONG_S:.0f} s+) by whether every slot was held at some instant during the "
        f"wait: never full {len(never_full)} wake(s) p50 {_percentile(never_full, 0.5):.0f} s; "
        f"full at some instant {len(was_full)} wake(s) p50 {_percentile(was_full, 0.5):.0f} s; "
        f"of the never-full, began with a free slot {len(began_free)} wake(s) p50 "
        f"{_percentile(began_free, 0.5):.0f} s "
        f"(closed select spans only, a lower bound, so 'never full' can overstate free slots)",
        burst_line,
        batch_line,
        hold_line,
        f"pre-select long waits whose select followed another span's end within 5 s: {handoff_long} of "
        f"{len(never_full) + len(was_full)} (short pre-select waits: {handoff_short} of "
        f"{len(paired) - len(never_full) - len(was_full)}; a handoff means a slot freed just as it "
        f"started, so it waited in the queue rather than for the engine)",
        f"handoff at select within 5 s of a span end by class: never-full "
        f"{handoff_class['never-full'][0]} of {handoff_class['never-full'][1]}, full "
        f"{handoff_class['full'][0]} of {handoff_class['full'][1]} (never-full had a slot free "
        f"for the whole wait, so a handoff there is the ticket queue, not the slot count)",
        f"key-span count >= {slot_max} for {busy:.0%} of the window "
        f"(mean {_mean_concurrent(spans, now):.1f} observed concurrent key spans; "
        f"not a slot occupancy measure)",
        f"peak concurrent key spans: {_peak_concurrent(spans)} "
        f"(slot cap {slot_max}; includes starts not yet selected, so this is not a running-wake count)",
    ]
    if breaches:
        return 2, [f"wake-preselect-wait RED: {len(breaches)} instant(s) with more than "
                   f"{slot_max} selected wakes (slot cap breach)"] + detail

    if waits[-1] >= RED_MAX_S or p90 >= RED_S or red_share >= RED_SHARE:
        return 2, ["wake-preselect-wait RED: pre-select waits worsened past the 2026-12-12 baseline"] + detail
    if waits[-1] >= RED_S or p90 >= LONG_S or share >= AMBER_SHARE:
        return 1, ["wake-preselect-wait AMBER: pre-select tail at or past the measured baseline"] + detail
    return 0, ["wake-preselect-wait GREEN: pre-select waits are short"] + detail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", "--home", dest="site", type=Path,
                        default=Path(__file__).resolve().parent.parent / ".mishe-tauftauf",
                        help="site home (--home is the name the scheduler coverage check passes)")
    args = parser.parse_args(argv)
    code, lines = evaluate(args.site, time.time())
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

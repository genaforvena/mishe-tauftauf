#!/usr/bin/env python3
"""Detector: where delivered promotions spend their time, and a RED bound on the whole.

Genome's standing question each wake is where delivery time goes. The stage
boundaries already live in each delivered record under ``SITE/work/releases``
(``release_promotion.promote`` writes them), so this reads them and publishes
the split instead of re-deriving it by hand:

  total       delivered_at - created_at
  pre         created_at - commit_at          (commit to promotion start: cadence queue,
                                              push hook, sibling gate)
  end_to_end  delivered_at - commit_at        (commit to live bytes; the wait a committer sees)
  slot_wait   check_started_at - created_at   (host-wide delivery-check slot wait before
                                               the wake fence is written; f2d4c15e1)
  check       check.at - check_started_at     (the whole suite on the release tree; legacy
                                               records without check_started_at use created_at)
  wait        lock_wait.acquired_at - lock_wait.first_busy_at
              (the activation hold: running wakes must drain before the exclusive lock)
  activation  delivered_at - activation_started_at

A record written before a boundary was recorded contributes to the stages it
has; ``n`` per stage is printed so a short denominator is visible. A stage
whose n is below 80% of the window's rows prints an explicit ``insufficient
(n=... of ...)`` instead of percentiles, so a healthy p90 over two rows cannot
read as coverage of the window. When a record carries commit_at, check and
activation boundaries, the summary also prints ``residual``:
end_to_end - (pre + check + activation) = total - (check + activation), the
per-row wait+gap. It is derived from one row per delivery rather than from
subtracting marginal quantiles (a p90 of the total is not the sum of stage
p90s), and it is a regression guard, not a delivery-time promise. The verdict
uses the newest ``--window`` delivered promotions (default 24 h) and goes RED
only when the total p50 or p90 exceeds its bound; the stage split and the
residual series are the evidence that says which stage to work on, not a gate. Measured 2026-12-20
over 40 deliveries in 24 h: total p50 1029 s / p90 1939 s / max 2287 s, check
p50 220 s, wait p50 770 s (p90 1706 s, max 2036 s), activation p50 31 s. The
wait is about three quarters of the total and is the standing cause. The newest
delivery's detail also names the oldest holder any lock probe sampled (role and
elapsed run time at that sample), so the cause of a long wait is visible without
re-opening the release record by hand. The process age is the wake's supervisor
CLI process (the unit process that holds the quiet lock), so it includes the
pre-lock wait: the promotion hold wait and the dispatch slot queue. It is not
engine runtime: measured 2026-12-23 17:35Z, a holder's process age was 5513 s
while its engine had run 945 s; its engine soft deadline is 1800 s and the engine
ceiling a few hundred seconds more, so process age past the deadline is normal
and no evidence of an overrun. The summary therefore counts the soft-deadline
overrun on the wake run age from each role's STARTED dispatch record mtime
(``held_s``), which is the engine run age (the record is written at lock
acquisition and rewritten when the engine starts): measured 2026-12-21, a
steward process aged 42 min had run its engine 31 min after a 12 min slot wait.
Since 2026-12-23 18:01Z (12ef44c80) the pre-lock wait is also bounded by the
unit's TimeoutStartSec minus the engine budget (~3185 s), which the post-fix
probes hold to. The summary's tail-holder line names the
role(s) still live in the last holder sample of each wait, which is who actually
ended the drain (2026-12-20: speaker was the last live holder in 5 of the last 5
deliveries, four of them chaining speaker wakes during the hold).

The started-after-hold line counts waits whose probes saw a holder begin after
the activation hold was written: that holder was fenced and took the shared lock
anyway, so it is what can extend a wait past the fence (2026-12-20: speaker in
5 of 38 waits, all before the fence's pin went live; the newest wait had none).
The same line prints how long ago the newest late-starter hold was, so the
24 h count is not read as a current late starter after a fix.

The pre-fence starter line reads the wake work records beside the release
records: how many waits had a wake start before the promotion wrote its hold
(``created_at`` .. ``hold_started_at``) that then ended the drain, and the wait
a hold written at promotion start would have saved. Measured 2026-12-21 over 45
deliveries: 19 waits had a start inside that window, 9 (20%) ended on one, and
the projection over the window was 3.1 min/wait (up to 25 min on one wait);
the cost side (check p50 4 min over the 24 h, 71 check-failed records in 7 d)
is why this was published before the change. Commit 2026-12-22 writes the
promotion hold at promotion start, so this line measures starts inside the
pre-fence window that remain (expected 0). Since f2d4c15e1 (2027-01-01) the
promotion also waits in the host-wide delivery-check slot before it writes the
hold, so this window now includes that slot wait (created_at .. check_started_at
is ``slot_wait`` above); the output line now reads ``pre-fence starter``.

The fence-regime line splits the delivered records by whether the hold was
written before ``check.at`` (``fence_regimes``): early-fenced records against
legacy records, each with its wait p50 and pre-fence starters, so the
before/after comparison is printed directly instead of re-deriving it when
judging whether the early fence shortened the wait. Early-fenced means before
the check, not at creation: after f2d4c15e1 the hold follows the slot wait.

The drain line reports whether the last running wake was cut by the engine
process: the check also prints the releasing wake's ``cut`` kind from its wake
work record. Measured 2026-12-26 over the prior 3 days: 127 measured drains,
113 released by a yielded wake, 10 by a hard-cap wake (8%), 2 idle_gap, 2 stall.

RED bounds: total p50 over --max-p50-s or p90 over --max-p90-s. They are set
well above the 2026-12-20 measurement so the ordinary shape does not re-wake
the resolver; a real regression (a stage that doubles, a promotion that stops
reaching delivery) crosses them. UNKNOWN when the release directory cannot be
listed, when fewer than --min-count delivered promotions are in the window
(nothing recent to judge, so this cannot read GREEN for a pin nobody moved).
A record that cannot be parsed is named in the detail instead of aborting the
split, so incomplete evidence stays visible.

Exit: 0 GREEN, 2 RED, 3 UNKNOWN. GREEN prints to stdout, the others to stderr.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

DEFAULT_WINDOW_S = 24 * 3600.0
DEFAULT_MAX_P50_S = 2400.0
"""About 2.3x the 2026-12-20 p50 (1029 s): room for a long activation hold while keeping the RED bound above ordinary variation."""

DEFAULT_MAX_P90_S = 3600.0
"""The 2026-12-20 p90 is 1939 s; an hour is past every measured promotion except the retried ones."""

DEFAULT_MIN_COUNT = 3
"""Fewer deliveries than this cannot describe a distribution; the cadence produces several per hour."""

DEFAULT_STAGE_COVERAGE = 0.8
"""A stage line whose denominator is below this share of the window's rows prints insufficient
instead of percentiles, so a healthy p90 over two rows cannot read as coverage of the window."""

DEFAULT_SOFT_DEADLINE_S = 1800.0
"""The installed wake unit's ``--timeout`` (units.WAKE_TIMEOUT): the engine's soft deadline. Compared
with the holder's wake run age (``held_s``), not its process age, which also counts the pre-lock hold
wait and slot queue and is not engine runtime."""


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _percentile(values, fraction):
    ordered = sorted(value for value in values if value is not None)
    if not ordered:
        return None
    position = (len(ordered) - 1) * fraction
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _holder_role(holder):
    """The wake role named by a holder argv, or ``None`` when it cannot be decoded."""
    argv = holder.get("argv")
    if not isinstance(argv, str):
        return None
    words = argv.split()
    try:
        index = words.index("wake")
    except ValueError:
        return None
    if index + 1 >= len(words) or words[index + 1].startswith("-"):
        return None
    return words[index + 1]


def longest_holder(lock_wait):
    """``(role, elapsed_s)`` of the oldest live holder any probe in the wait saw.

    The release record keeps ``first_holders`` and sparse ``holder_samples`` while
    the activation hold waits.  Naming the oldest holder in the delivery-time detail
    makes the standing "where did the wait go" question readable without opening the
    record; ``None`` means no probe carried a usable role and age.  ``elapsed_s`` is
    the supervisor process age, which includes the pre-lock wait (promotion hold
    wait and dispatch slot queue) and is not engine runtime; the soft-deadline
    count uses ``longest_held`` instead.
    """
    if not isinstance(lock_wait, dict):
        return None
    probes = [lock_wait.get("first_holders")]
    for sample in lock_wait.get("holder_samples") or []:
        if isinstance(sample, dict):
            probes.append(sample.get("holders"))
    best = None
    for probe in probes:
        if not isinstance(probe, dict) or probe.get("available") is not True:
            continue
        holders = probe.get("holders")
        if not isinstance(holders, list):
            continue
        for holder in holders:
            if not isinstance(holder, dict):
                continue
            elapsed = _number(holder.get("elapsed_s"))
            role = _holder_role(holder)
            if elapsed is None or role is None:
                continue
            if best is None or elapsed >= best[1]:
                best = (role, elapsed)
    return best


def longest_held(lock_wait):
    """``(role, held_s)`` of the holder with the largest wake run age.

    ``elapsed_s`` is the supervisor process age, which includes the pre-lock wait
    (promotion hold wait and dispatch slot queue) before the shared quiet lock is
    taken (measured 2026-12-21: a steward process age read 42 min while its engine
    ran 31 min after a 12 min slot wait). ``held_s`` is the age of the role's
    STARTED dispatch record: written at lock acquisition and rewritten when the
    engine starts, so it is the engine run age, the field to compare with the soft
    deadline. Records probed before that field existed have none. Returns ``None``
    when no holder carries ``held_s``.
    """
    if not isinstance(lock_wait, dict):
        return None
    probes = [lock_wait.get("first_holders")]
    for sample in lock_wait.get("holder_samples") or []:
        if isinstance(sample, dict):
            probes.append(sample.get("holders"))
    best = None
    for probe in probes:
        if not isinstance(probe, dict) or probe.get("available") is not True:
            continue
        holders = probe.get("holders")
        if not isinstance(holders, list):
            continue
        for holder in holders:
            if not isinstance(holder, dict):
                continue
            held = _number(holder.get("held_s"))
            role = _holder_role(holder)
            if held is None or role is None:
                continue
            if best is None or held >= best[1]:
                best = (role, held)
    return best


def holders_at_refusal(lock_wait):
    """How many holders held the dispatch lock at the first refusal, or ``None``.

    The first-refusal holder count predicts the wait better than the oldest
    holder's age (2026-12-20: p50 wait grows from 3 min at 1 holder to 17 min
    at 5), so the split names it beside the age without opening the record.
    """
    if not isinstance(lock_wait, dict):
        return None
    first = lock_wait.get("first_holders")
    if not isinstance(first, dict) or first.get("available") is not True:
        return None
    holders = first.get("holders")
    return len(holders) if isinstance(holders, list) else None


def late_starters(lock_wait):
    """Roles a probe saw holding the lock whose run began after the activation hold.

    ``hold_started_at`` is when the promotion fenced new wakes; a holder that
    started later took the shared lock anyway (measured 2026-12-20 03:24, 10:53,
    11:33, 12:06, 12:15, 13:56, 13:59: speaker each time, chaining its own wakes
    through a hold it was fenced from).  ``first_busy_at`` and each holder's
    ``elapsed_s`` from the same probe give the holder's start; without a recorded
    hold (a gap appeared inside the patience poll) there is nothing to be late
    for and the result is ``None``.
    """
    if not isinstance(lock_wait, dict):
        return None
    hold = _number(lock_wait.get("hold_started_at"))
    if hold is None:
        return None
    roles = set()
    probes = [(lock_wait.get("first_busy_at"), lock_wait.get("first_holders"))]
    for sample in lock_wait.get("holder_samples") or []:
        if isinstance(sample, dict):
            probes.append((sample.get("at"), sample.get("holders")))
    usable = False
    for at, probe in probes:
        at = _number(at)
        if at is None or not isinstance(probe, dict) or probe.get("available") is not True:
            continue
        holders = probe.get("holders")
        if not isinstance(holders, list):
            continue
        for holder in holders:
            if not isinstance(holder, dict):
                continue
            elapsed = _number(holder.get("elapsed_s"))
            role = _holder_role(holder)
            if elapsed is None or role is None:
                continue
            usable = True
            if at - elapsed > hold + 2:
                roles.add(role)
    return tuple(sorted(roles)) if usable else None


def tail_holders(lock_wait):
    """Roles still holding the dispatch lock in the wait's last holder sample.

    ``holder_samples`` is probed every ``sample_every_s`` during the activation
    hold, so when a wait spans at least one interval its last entry is the
    closest record to who ended the drain. Older records, and waits shorter than
    the interval (only the first-refusal probe), return ``None``; an available
    empty sample returns an empty tuple, meaning the last probe saw nobody.
    """
    if not isinstance(lock_wait, dict):
        return None
    samples = lock_wait.get("holder_samples")
    if not isinstance(samples, list) or len(samples) < 2:
        # A single probe is the first-refusal sample, not evidence of the tail.
        return None
    last = samples[-1]
    if not isinstance(last, dict):
        return None
    probe = last.get("holders")
    if not isinstance(probe, dict) or probe.get("available") is not True:
        return None
    holders = probe.get("holders")
    if not isinstance(holders, list):
        return None
    roles = []
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        role = _holder_role(holder)
        if role is not None:
            roles.append(role)
    return tuple(sorted(roles))


def stages(record):
    """Stage durations of one promotion record; ``None`` where its record lacks that boundary."""
    created = _number(record.get("created_at"))
    delivered = _number(record.get("delivered_at"))
    if created is None or delivered is None:
        return None
    check = _number((record.get("check") or {}).get("at"))
    check_started = _number(record.get("check_started_at"))
    wait = record.get("lock_wait") or {}
    busy = _number(wait.get("first_busy_at"))
    acquired = _number(wait.get("acquired_at"))
    started = _number(record.get("activation_started_at"))
    commit_at = _number(record.get("commit_at"))
    pre = None if commit_at is None else created - commit_at
    end_to_end = None if commit_at is None else delivered - commit_at
    slot_wait = None if check_started is None else check_started - created
    check_s = (None if check is None else
               check - (check_started if check_started is not None else created))
    activation_s = None if started is None else delivered - started
    residual = None
    if pre is not None and check_s is not None and activation_s is not None:
        # end_to_end - (pre + slot_wait + check + activation) = total - (slot_wait + check
        # + activation), i.e. the wait plus any unrecorded gap; it must come from one row,
        # never from marginal quantiles.
        residual = end_to_end - (pre + (slot_wait or 0.0) + check_s + activation_s)
    return {
        "sha": str(record.get("sha") or "")[:10],
        "total": delivered - created,
        "pre": pre,
        "end_to_end": end_to_end,
        "slot_wait": slot_wait,
        "check": check_s,
        "wait": None if busy is None or acquired is None else acquired - busy,
        "activation": activation_s,
        "residual": residual,
        "longest_holder": longest_holder(wait),
        "longest_held": longest_held(wait),
        "holders_at_refusal": holders_at_refusal(wait),
        "tail_holders": tail_holders(wait),
        "late_starters": late_starters(wait),
        "hold_started_at": _number(wait.get("hold_started_at")),
        "created_at": created,
        "commit_at": commit_at,
        "check_started_at": check_started,
        "check_at": check,
        "acquired_at": acquired,
    }


def read_wakes(home: Path, since: float):
    """Wake work records started at or after ``since``; ``None`` when the directory cannot be read.

    Used only to attribute waits to a wake that started before the hold was written
    (``created_at`` .. ``hold_started_at``), while the promotion was unfenced.
    A wake record without numeric ``started_at``/``ended_at`` is skipped.
    """
    directory = home / "wakes"
    try:
        paths = sorted(directory.glob("wake-*.work.json"))
    except OSError:
        return None
    wakes = []
    for path in paths:
        stem = path.name[len("wake-"):-len(".work.json")]
        key = stem.rsplit("-", 1)[-1]
        if key.isdigit() and int(key) / 1e9 < since:
            continue
        try:
            wake = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(wake, dict):
            continue
        started = _number(wake.get("started_at"))
        ended = _number(wake.get("ended_at"))
        if started is None or ended is None or started < since:
            continue
        cut = wake.get("cut")
        cut_kind = cut.get("kind") if isinstance(cut, dict) else None
        wakes.append({"role": str(wake.get("role") or ""), "started_at": started,
                      "ended_at": ended, "cut_kind": cut_kind if isinstance(cut_kind, str) else None})
    return wakes


def check_window_starters(rows, wakes, *, grace: float = 15.0):
    """How often a wake started before the hold was written and ended the drain.

    The promotion writes its wake hold after the pre-fence window, so a wake
    triggered inside ``created_at`` .. ``hold_started_at`` takes a free slot and can
    become the longest holder (measured 2026-12-21 over 45 deliveries: 9 waits,
    20%, ended on a wake started before the hold, projected saving 3.1 min/wait
    on average and up to 25 min on one wait). Since f2d4c15e1 that window includes
    the host-wide delivery-check slot wait. Returns
    ``(affected, with_starter, projected_saving, total_rows)``; ``affected``
    counts waits whose acquisition was set by such a starter, ``projected_saving``
    is seconds that a fence written at promotion start would have avoided
    (drain ends at the last wake already running when the promotion was created
    or at check end, whichever is later).  ``None`` when no wake data was read.
    """
    if wakes is None:
        return None
    affected = with_starter = 0
    projected = 0.0
    for row in rows:
        created = row.get("created_at")
        hold = row.get("hold_started_at")
        acquired = row.get("acquired_at")
        if not all(isinstance(value, (int, float)) for value in (created, hold, acquired)):
            continue
        started_inside = [w for w in wakes if created < w["started_at"] < hold]
        if not started_inside:
            continue
        with_starter += 1
        running_at_creation = [w["ended_at"] for w in wakes
                               if w["started_at"] <= created < w["ended_at"]]
        last_existing = max(running_at_creation, default=created)
        last_starter = max(w["ended_at"] for w in started_inside)
        if last_starter <= last_existing or acquired < last_starter - grace:
            continue
        affected += 1
        projected += max(0.0, acquired - max(last_existing, hold))
    return affected, with_starter, projected, len(rows)


def fence_regimes(rows):
    """Split delivered rows by whether the promotion fenced wakes before its check.

    Commit 64312ea968 (2026-12-22) writes the hold at promotion start, so
    ``hold_started_at`` precedes ``check.at``; earlier records wrote the hold
    after the check, so the two stamps are equal within probe granularity or
    ``hold_started_at`` follows ``check.at``. A record with no hold (a quiet gap
    took the lock without fencing) or no check stamp belongs to neither regime.
    Returns ``(early, legacy)``, each a list of rows in record order.
    """
    early, legacy = [], []
    for row in rows:
        hold = row.get("hold_started_at")
        check = row.get("check_at")
        if hold is None or check is None:
            continue
        (early if hold < check else legacy).append(row)
    return early, legacy


def fence_regime_line(rows, wakes):
    """The before/after comparison for the early fence, or ``""`` with neither regime.

    Prints the count written before the check, each regime's wait p50 (the stage the
    fence can shorten) and pre-fence starters (what the fence removes). With
    only one regime so far this reads as the baseline; once records exist on
    both sides the same line answers the keep/revise question.
    """
    early, legacy = fence_regimes(rows)
    if not early and not legacy:
        return ""
    parts = []
    for label, group in (("early-fenced", early), ("legacy", legacy)):
        waits = [row["wait"] for row in group if row.get("wait") is not None]
        wait = _percentile(waits, 0.5) if waits else None
        starters = None
        if wakes is not None:
            summary = check_window_starters(group, wakes)
            starters = summary[1] if summary is not None else None
        part = f"{label} n={len(group)}"
        if wait is not None:
            part += f" wait p50 {_span(wait)}"
        if starters is not None:
            part += f", pre-fence starters {starters}"
        parts.append(part)
    return (f"fence regime: {len(early)} of {len(early) + len(legacy)} record(s) hold written "
            "before the check; " + " vs ".join(parts))


def drain_attribution(rows, wakes, *, grace: float = 5.0):
    """How much of the activation wait each holder's remaining run explains.

    The hold ends when the last running wake releases the dispatch lock, so for
    every wait the wakes already running at ``hold_started_at`` are read and
    their remaining run (``ended_at - hold_started_at``, the longest one) is
    compared with the hold itself. The drain can only finish once the check is
    done, so the anchor is ``max(hold_started_at, check_at)``: a promotion that
    fences at its start includes the check time while wakes settle during it.
    Returns ``(measured, at_holder_end, remaining_p50, remaining_p90,
    hold_p50)``: ``measured`` waits with a known running wake, how many of them
    ended within ``grace`` of that wake's end (so the drain, not a later start
    or the poll, ended the hold), and the percentiles of ``remaining`` and of
    the hold.  ``None`` without wake data, and a wait with no running wake is
    not counted (its hold waited on something the records do not show).
    """
    if wakes is None:
        return None
    remaining, holds = [], []
    at_holder_end = measured = 0
    for row in rows:
        hold = row.get("hold_started_at")
        acquired = row.get("acquired_at")
        if not isinstance(hold, (int, float)) or not isinstance(acquired, (int, float)):
            continue
        check_at = row.get("check_at")
        anchor = max(hold, check_at) if isinstance(check_at, (int, float)) else hold
        running = [w["ended_at"] for w in wakes
                   if w["started_at"] <= anchor < w["ended_at"]]
        if not running:
            continue
        measured += 1
        last = max(running)
        remaining.append(last - anchor)
        holds.append(acquired - anchor)
        if last <= acquired + grace:
            at_holder_end += 1
    if not measured:
        return 0, 0, None, None, None
    remaining.sort()
    holds.sort()
    return (measured, at_holder_end,
            remaining[len(remaining) // 2], remaining[min(len(remaining) - 1, int(0.9 * len(remaining)))],
            holds[len(holds) // 2])


def drain_cuts(rows, wakes, *, grace: float = 5.0):
    """Cut kinds of the wakes whose end released each measured drain.

    Same population as ``drain_attribution``: for every wait with a running wake
    at the drain anchor, take the wake that ended last and record whether it
    ended on its own (``no cut``: a yielded wake's work record carries
    ``cut.kind = "none"``) or was cut by the engine process, e.g. ``hard_cap``
    for a wake that ran to the 2100 s ceiling. Measured 2026-12-26 over the last
    3 days: 127 measured drains, 113 released by a yielded wake, 10 by a
    hard-cap wake, 2 idle_gap, 2 stall. Returns a ``{kind: count}`` map, or
    ``None`` without wake data (the same signal as ``drain_attribution``
    returning ``None``).
    """
    if wakes is None:
        return None
    counts = {}
    for row in rows:
        hold = row.get("hold_started_at")
        acquired = row.get("acquired_at")
        if not isinstance(hold, (int, float)) or not isinstance(acquired, (int, float)):
            continue
        check_at = row.get("check_at")
        anchor = max(hold, check_at) if isinstance(check_at, (int, float)) else hold
        running = [w for w in wakes if w["started_at"] <= anchor < w["ended_at"]]
        if not running:
            continue
        last = max(running, key=lambda w: w["ended_at"])
        if last["ended_at"] > acquired + grace:
            continue
        kind = last.get("cut_kind")
        if not kind or kind == "none":
            kind = "no cut"
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def read_delivered(directory: Path, now: float, window: float):
    """Delivered promotions inside the window, the newest delivered one, and unreadable records.

    Returns ``(rows, newest, unreadable)`` where ``rows`` are ordered by delivery time
    and ``unreadable`` names every record that could not be parsed: the split is still
    published from what was read, but a reader sees that the population is incomplete.
    Raises ``OSError`` when the directory cannot be listed at all.
    """
    rows = []
    newest = None
    unreadable = []
    for path in sorted(directory.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable.append(path.name)
            continue
        if not isinstance(record, dict) or record.get("phase") != "delivered":
            continue
        row = stages(record)
        if row is None:
            continue
        row["delivered_at"] = _number(record.get("delivered_at"))
        if newest is None or row["delivered_at"] > newest["delivered_at"]:
            newest = row
        if now - row["delivered_at"] <= window:
            rows.append(row)
    rows.sort(key=lambda row: row["delivered_at"])
    return rows, newest, unreadable


def _span(seconds: float) -> str:
    if abs(seconds) < 120:
        return f"{seconds:.0f} s"
    return f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min"


def summarise(rows, newest, window: float, now: float,
              soft_deadline: float = DEFAULT_SOFT_DEADLINE_S,
              coverage: float = DEFAULT_STAGE_COVERAGE) -> str:
    """The detail: per-stage percentiles over the window, then the newest delivery's own split.

    The oldest-holder line aggregates the per-record ``longest_holder`` probes, so a reader can
    see whether the wait is held by wakes running past the soft deadline without opening records.
    """
    if not rows:
        if newest is None:
            return "no delivered promotion record has a delivery time; the split is UNKNOWN"
        return (f"no promotion delivered in the last {_span(window)}; the newest delivered is "
                f"{newest['sha']} {_span(now - newest['delivered_at'])} ago")
    lines = [f"{len(rows)} delivered promotion(s) in the last {_span(window)}"]
    coverage_floor = max(1, math.ceil(coverage * len(rows)))
    for name in ("total", "slot_wait", "check", "wait", "activation", "pre", "end_to_end", "residual"):
        values = [row[name] for row in rows if row[name] is not None]
        if not values:
            if name in ("pre", "end_to_end", "residual"):
                continue
            lines.append(f"{name}: not recorded")
            continue
        if len(values) < coverage_floor:
            lines.append(f"{name} insufficient (n={len(values)} of {len(rows)}; "
                         f"needs {coverage_floor})")
            continue
        label = ("residual (wait+gap; regression guard, not a promise)"
                 if name == "residual" else name)
        lines.append(f"{label} n={len(values)} p50 {_span(_percentile(values, 0.5))} "
                     f"p90 {_span(_percentile(values, 0.9))} max {_span(max(values))}")
    holder_ages = [row["longest_holder"][1] for row in rows
                   if row.get("longest_holder") is not None]
    if holder_ages:
        lines.append(f"wait oldest holder process age n={len(holder_ages)}/{len(rows)} "
                     f"p50 {_span(_percentile(holder_ages, 0.5))} "
                     f"p90 {_span(_percentile(holder_ages, 0.9))} max {_span(max(holder_ages))}; "
                     "includes pre-lock hold/queue wait, not engine runtime")
    elif rows:
        lines.append("wait oldest holder age: no holder probe recorded")
    held_ages = [row["longest_held"][1] for row in rows
                 if row.get("longest_held") is not None]
    if held_ages:
        over = sum(1 for age in held_ages if age >= soft_deadline)
        lines.append(f"wait oldest holder wake run age n={len(held_ages)}/{len(rows)} "
                     f"p50 {_span(_percentile(held_ages, 0.5))} "
                     f"p90 {_span(_percentile(held_ages, 0.9))} max {_span(max(held_ages))}; "
                     f"at or past the {_span(soft_deadline)} wake soft deadline: "
                     f"{over} of {len(held_ages)}")
    refusal_counts = [row["holders_at_refusal"] for row in rows
                      if row.get("holders_at_refusal") is not None]
    if refusal_counts:
        at_cap = sum(1 for count in refusal_counts if count >= 5)
        lines.append(f"wait holders at first refusal n={len(refusal_counts)}/{len(rows)} "
                     f"p50 {_percentile(refusal_counts, 0.5):g} max {max(refusal_counts)}; "
                     f"5 or more: {at_cap}")
    tails = [(row["tail_holders"], row) for row in rows
             if row.get("tail_holders") is not None]
    if tails:
        counts = {}
        for roles, _row in tails:
            for role in roles:
                counts[role] = counts.get(role, 0) + 1
        named = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        lines.append(f"wait tail holder from last sample n={len(tails)}/{len(rows)}: "
                     + (", ".join(f"{role} {count}" for role, count in named) or "none"))
    late_rows = [row for row in rows if row.get("late_starters") is not None]
    if late_rows:
        counts = {}
        for row in late_rows:
            for role in row["late_starters"]:
                counts[role] = counts.get(role, 0) + 1
        named = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        waits_with_late = sum(1 for row in late_rows if row["late_starters"])
        recent_hold = max((row["hold_started_at"] for row in late_rows
                           if row["late_starters"] and row.get("hold_started_at") is not None),
                          default=None)
        recency = (f"; newest late-starter hold {_span(now - recent_hold)} ago"
                   if recent_hold is not None else "")
        lines.append(f"wait started after its hold n={len(late_rows)}/{len(rows)}: "
                     f"{waits_with_late} wait(s) with a late starter"
                     + (f" (last role started: {', '.join(f'{role} {count}' for role, count in named)})"
                        if named else "")
                     + recency)
    if newest is not None:
        split = ", ".join(f"{name} {_span(newest[name])}" for name in ("pre", "check", "wait", "activation")
                          if newest.get(name) is not None)
        if newest.get("end_to_end") is not None:
            split = f"commit-to-delivered {_span(newest['end_to_end'])} ({split})"
        holder = newest.get("longest_holder")
        if holder is not None:
            split += f"; oldest holder {holder[0]} process age {_span(holder[1])} (pre-lock wait included)"
        held = newest.get("longest_held")
        if held is not None:
            split += f"; oldest holder {held[0]} wake run {_span(held[1])}"
        if newest.get("holders_at_refusal") is not None:
            split += f"; {newest['holders_at_refusal']} holder(s) at first refusal"
        tail = newest.get("tail_holders")
        if tail is not None:
            split += ("; tail holder " + ", ".join(tail)) if tail else "; tail sample saw no holder"
        late_newest = newest.get("late_starters")
        if late_newest is not None:
            split += ("; started after hold: " + ", ".join(late_newest)) if late_newest else "; no late starter"
        lines.append(f"newest delivered {newest['sha']}: total {_span(newest['total'])} ({split})")
    return "\n".join(lines)


def evaluate(rows, *, max_p50: float = DEFAULT_MAX_P50_S, max_p90: float = DEFAULT_MAX_P90_S,
             min_count: int = DEFAULT_MIN_COUNT):
    """``(exit code, verdict, detail)`` for already-read rows."""
    totals = [row["total"] for row in rows]
    if len(totals) < min_count:
        return 3, "UNKNOWN", (f"only {len(totals)} delivered promotion(s) in the window; "
                              f"at least {min_count} are needed to judge the time")
    p50 = _percentile(totals, 0.5)
    p90 = _percentile(totals, 0.9)
    if p50 > max_p50 or p90 > max_p90:
        return 2, "RED", (f"promotion total time p50 {_span(p50)} (bound {_span(max_p50)}), "
                          f"p90 {_span(p90)} (bound {_span(max_p90)}) over {len(totals)} delivery(ies)")
    return 0, "GREEN", (f"promotion total time p50 {_span(p50)} (bound {_span(max_p50)}), "
                        f"p90 {_span(p90)} (bound {_span(max_p90)}) over {len(totals)} delivery(ies)")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=Path, required=True, help="SITE_HOME holding work/releases")
    parser.add_argument("--window", type=float, default=DEFAULT_WINDOW_S)
    parser.add_argument("--max-p50-s", type=float, default=DEFAULT_MAX_P50_S)
    parser.add_argument("--max-p90-s", type=float, default=DEFAULT_MAX_P90_S)
    parser.add_argument("--min-count", type=int, default=DEFAULT_MIN_COUNT)
    parser.add_argument("--soft-deadline-s", type=float, default=DEFAULT_SOFT_DEADLINE_S,
                        help="wake soft deadline used to count waits held past it (default 1800 s)")
    parser.add_argument("--now", type=float, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    now = time.time() if args.now is None else args.now
    directory = args.home / "work" / "releases"
    try:
        if not directory.is_dir():
            raise FileNotFoundError(str(directory))
        rows, newest, unreadable = read_delivered(directory, now, args.window)
    except (OSError, ValueError) as exc:
        print(f"release records unreadable under {directory}: {exc.__class__.__name__}: {exc}",
              file=sys.stderr)
        return 3
    code, verdict, detail = evaluate(rows, max_p50=args.max_p50_s, max_p90=args.max_p90_s,
                                     min_count=args.min_count)
    text = (f"delivery-time {verdict}: {detail}\n"
            f"{summarise(rows, newest, args.window, now, args.soft_deadline_s)}")
    if rows:
        oldest = min(row["created_at"] for row in rows)
        wakes = read_wakes(args.home, oldest - 3600.0)
        summary = check_window_starters(rows, wakes)
        if summary is None:
            text += "\npre-fence starter: wake records unreadable"
        else:
            affected, with_starter, projected, total = summary
            text += (f"\npre-fence starter (created_at..hold_started_at, includes any host "
                     f"check-slot wait): {with_starter} of {total} wait(s) had a wake start "
                     f"before the hold; {affected} of them ended at acquisition "
                     f"(projected {_span(projected)} total, {projected / total:.0f} s/wait saving if "
                     f"the hold were written at promotion start)")
        regime = fence_regime_line(rows, wakes)
        if regime:
            text += f"\n{regime}"
        drain = drain_attribution(rows, wakes)
        if drain is not None:
            measured, at_end, rem_p50, rem_p90, hold_p50 = drain
            if measured:
                text += (f"\ndrain: {at_end} of {measured} wait(s) ended at the last running wake's end; "
                         f"that wake had p50 {_span(rem_p50)} p90 {_span(rem_p90)} left at the hold "
                         f"(hold p50 {_span(hold_p50)}), so the hold is the drain of a long wake, "
                         f"not the poll")
        cuts = drain_cuts(rows, wakes)
        if cuts:
            named = ", ".join(f"{kind} {count}" for kind, count in
                              sorted(cuts.items(), key=lambda item: (-item[1], item[0])))
            text += (f"\ndrain-releasing wake cut: {sum(cuts.values())} wait(s) ended at a wake's "
                     f"own end: {named} (no cut means it yielded on its own)")
    if unreadable:
        text += (f"\n{len(unreadable)} release record(s) could not be read and are missing from the split: "
                 + ", ".join(unreadable[:5]) + (" ..." if len(unreadable) > 5 else ""))
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())

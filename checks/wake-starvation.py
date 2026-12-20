#!/usr/bin/env python3
"""Detector: wake starvation — repeated unserved wake starts and a stuck replay backlog.

A promotion's exclusive activation needs the dispatch lock vacated, so when wakes are
running it writes a short ``hold`` and fences new starts until they drain. A wake that
already waited for a free dispatch slot and then finds the hold skips without work and
records a pending replay (``wake.record_wake_unserved``). 2026-12-18 00:00-02:40Z the
moving-pin cadence launched a promotion back to back with every commit while 5 wakes ran
5-19 min, so holds lasted up to ~16 min, 13 core roles skipped 9-17 times each and
completed only 1-3 wakes, and pending replays sat behind saturated slots for 20+ min.
The cadence replay gate (delivery-cadence.py) and overdue-intention's HELD classification
reduce or hide the symptom; this check keeps the recurrence itself visible: it turns RED
when unserved skips occur repeatedly (>= SKIPS_RED in a trailing hour, counted from the
per-role stamps in ``wake-skip-ledger.json`` as they advance between samples) or when a
pending replay in ``wake-replay-ledger.json`` has aged past PENDING_AGE_RED_S.

The RED's cause line names each pending role's unit state and, when the site's ``hold``
exists, that hold (kind, writer pid, age) beside the slot queue: a fence in front of the
queue is what a resolver lifts or waits out. It is not read as a slot or routing refusal.
2026-12-18 19:15-19:41Z: a promotion hold fenced seven waiting units, which skipped in
the same second at 19:41:41Z, while the cause named only the slot queue.

Exit: 0 GREEN (skip rate and pending replay age under the bounds)
      2 RED (>= SKIPS_RED unserved skips in the trailing WINDOW_S, or a pending replay
             aged >= PENDING_AGE_RED_S: wake starvation; resolver genome)
      3 UNKNOWN (a ledger or the detector state is unreadable, or state cannot be written)
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import hold_text, wake  # noqa: E402

_SPEC = importlib.util.spec_from_file_location(
    "routing_occupancy", Path(__file__).parent / "routing-occupancy.py")
routing_occupancy = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(routing_occupancy)

STATE_NAME = "wake-starvation.json"
WINDOW_S = 3600.0
SKIPS_RED = 10
PENDING_AGE_RED_S = 1800.0
HOLD_CAUSE_SHARE = 0.75
"""Share of a pending replay's wait a released promotion hold must overlap to be called its cause.

2026-12-20: novice's replay waited 36 min; promotion 93d7b6b46bae fenced 7 of those minutes
and the old check still said "the fence, not a dispatch slot or routing refusal, delayed it".
A hold that covers only a minority of the wait is named with the split, never as sole cause.
"""
# Per-role wake unit (``<site prefix>-wake@ROLE.service``): a queued replay keeps a pending entry live.


def _state_path(home: Path) -> Path:
    return Path(home) / "checks" / STATE_NAME


def _read_ledger(home: Path, name: str) -> tuple[dict | None, str]:
    """``(role -> stamp, error)`` from a role-stamp ledger; a missing ledger is empty, not an error."""
    path = Path(home) / name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, ""
    except (OSError, ValueError, TypeError) as exc:
        return None, f"{name} unreadable: {exc}"
    if not isinstance(data, dict):
        return None, f"{name} is not a JSON object"
    for role, stamp in data.items():
        if not isinstance(role, str) or not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
            return None, f"{name} entry for {role!r} is not numeric"
    return {role: float(stamp) for role, stamp in data.items()}, ""


def _read_state(home: Path) -> tuple[dict | None, str]:
    path = _state_path(home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"seen": {}, "events": []}, ""
    except (OSError, ValueError, TypeError) as exc:
        return None, f"state unreadable: {exc}"
    if not isinstance(data, dict):
        return None, "state is not a JSON object"
    seen = data.get("seen")
    events = data.get("events")
    if not isinstance(seen, dict) or not isinstance(events, list):
        return None, "state lacks seen/events"
    for role, stamp in seen.items():
        if not isinstance(role, str) or not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
            return None, f"state seen entry for {role!r} is not numeric"
    clean = []
    for item in events:
        if (not isinstance(item, list) or len(item) != 2 or not isinstance(item[0], str)
                or not isinstance(item[1], (int, float)) or isinstance(item[1], bool)):
            return None, "state event entry is malformed"
        clean.append([item[0], float(item[1])])
    return {"seen": {r: float(s) for r, s in seen.items()}, "events": clean}, ""


def _write_state(home: Path, state: dict) -> str:
    path = _state_path(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    except OSError as exc:
        return f"state write failed: {exc}"
    return ""


def _boot_epoch(now: float) -> float:
    """Wall clock of systemd's monotonic origin; ``0.0`` when the host cannot say."""
    try:
        return now - time.monotonic()
    except (AttributeError, OSError):
        return 0.0


def _wake_unit_evidence(home: Path, roles: list[str]) -> dict[str, dict[str, str]]:
    """``role -> {"state", "started_at"}`` of each role's wake unit, or ``unknown``.

    ``activating*`` needs a running process to mean a queued drain: after a start the unit
    stays ``activating/start`` while it waits for a dispatch slot, but a start that ended
    waiting on a model leaves the same ``activating`` with no process, so ActiveState alone
    reported a dead trigger as live (2026-12-18). The process is what tells them apart: the
    replay trigger is waiting for a slot only while a MainPID is alive.

    ``started_at`` is systemd's monotonic timestamp in microseconds for the unit's last
    run. systemd reports zero for completed units after collecting their runtime state
    (observed 2026-12-18), so zero is
    unknown history, not proof the unit never ran. A nonzero timestamp may establish that
    a start happened after the pending replay stamp.

    ``LoadState`` must be ``loaded`` too: ``systemctl show`` on a unit name that does not
    exist still prints ``Id=`` with ``LoadState=not-found`` and an ``inactive`` ActiveState,
    so a misresolved prefix read as a confident ``not-live:inactive`` instead of ``unknown``
    (witness, 2026-12-18: the wrong name looked like evidence and hid the wrong prefix).
    """
    unknown = {"state": "unknown", "started_at": "unknown"}
    if not roles:
        return {}
    prefix = wake.wake_prefix(home)
    units = [f"{prefix}-wake@{role}.service" for role in roles]
    try:
        done = subprocess.run(
            ["systemctl", "--user", "show", *units, "-p", "Id", "-p", "LoadState",
             "-p", "ActiveState", "-p", "MainPID", "-p", "InactiveExitTimestampMonotonic",
             "--no-ask-password"],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {role: dict(unknown) for role in roles}
    if done.returncode != 0:
        return {role: dict(unknown) for role in roles}
    # systemctl separates units with a blank line, but prints MainPID before Id= inside
    # each block, so keying on Id= would give one unit's PID to its predecessor.
    seen: dict[str, dict[str, str]] = {}
    for chunk in done.stdout.split("\n\n"):
        props: dict[str, str] = {}
        for line in chunk.splitlines():
            if "=" in line:
                prop, value = line.split("=", 1)
                props[prop] = value.strip()
        if props.get("Id"):
            seen[props["Id"]] = props
    out: dict[str, dict[str, str]] = {}
    for role in roles:
        props = seen.get(f"{prefix}-wake@{role}.service")
        if props is None or props.get("LoadState", "") != "loaded":
            # A name no unit file carries: the prefix is wrong, not the unit inactive.
            out[role] = dict(unknown)
            continue
        active = props.get("ActiveState", "")
        # MainPID is the process: a start that ended waiting (or never began) has none,
        # whatever ActiveState still says.
        if props.get("MainPID", "") == "0" and active in ("active", "activating"):
            state = "not-live:no-process"
        elif active in ("active", "activating"):
            state = active
        else:
            state = f"not-live:{active}"
        started = props.get("InactiveExitTimestampMonotonic", "")
        out[role] = {"state": state, "started_at": started if started not in ("", "0") else "unknown"}
    return out


def _age_text(started: str, boot_epoch: float) -> str:
    """How long ago a monotonic microsecond stamp was, or ``unknown`` when it cannot be placed."""
    if started == "unknown" or not boot_epoch:
        return "unknown"
    try:
        stamp = boot_epoch + float(started) / 1_000_000.0
    except (TypeError, ValueError, OverflowError):
        return "unknown"
    if not math.isfinite(stamp):
        return "unknown"
    return f"{max(0.0, time.time() - stamp):.0f}s ago"


def _hold_note(home: Path, now: float) -> str:
    """What the site's ``hold`` file says, decoded, or "" when no hold fences starts.

    2026-12-18 19:15:31Z a promotion wrote ``hold`` (``pid=2878032``) and every new wake
    start was fenced for 26 min; at 19:41:41Z seven waiting units skipped on it. The
    cause line then named only the slot queue, so a resolver would size the queue or the
    router, never the fence. The hold is read here through the same decoder promotion
    writes with, so a fence in front of the queue is named with it.
    """
    path = Path(home) / "hold"
    try:
        text = path.read_text(encoding="utf-8")
        written = path.stat().st_mtime
    except (OSError, UnicodeDecodeError):
        return ""
    kind = "promotion" if hold_text.is_promotion_hold(text) else "manual or boot-guard"
    pid = hold_text.owner_pid(text)
    age = max(0.0, now - written)
    writer = f"writer pid {pid}" if pid is not None else "no named writer"
    return (f"a {kind} hold written {age:.0f}s ago ({writer}) fences every new wake start; "
            "skips and pending replays under it are the hold's doing, not a slot or routing refusal")


def _promotion_hold_note(home: Path, pending: dict[str, float], now: float) -> tuple[str, bool]:
    """Name a released promotion activation hold that still explains a pending replay.

    A promotion fences every new wake start with the site ``hold`` file while it waits
    for running wakes to drain (``release_promotion.held_delivery_lock``), then unlinks
    the file just before writing ``delivered_at``. A check that samples after the
    release sees no ``hold`` file and called the 26-minute replay wait a dispatch-slot
    queue (2026-12-19 21:31-21:57Z: promotion 4b2fb8a1 held new wakes 25.7 min for a
    discover wake cut at its hard cap). The record keeps the window, so read it: only
    records modified at or after the oldest pending stamp can have fenced that replay,
    which keeps the scan small, and an unreadable record proves nothing.
    """
    if not pending:
        return "", False
    releases = Path(home) / "work" / "releases"
    try:
        candidates = sorted(
            (path for path in releases.glob("*.json")
             if path.stat().st_mtime >= min(pending.values())),
            key=lambda path: path.stat().st_mtime, reverse=True)[:32]
    except OSError:
        return "", False
    notes: list[str] = []
    oldest_role = min(pending, key=pending.get)
    explains_oldest = False
    for path in candidates:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not isinstance(record, dict):
            continue
        lock_wait = record.get("lock_wait")
        if not isinstance(lock_wait, dict):
            continue
        start = lock_wait.get("hold_started_at")
        end = record.get("delivered_at")
        if end is None:
            end = lock_wait.get("acquired_at")
        numeric = (isinstance(start, (int, float)) and not isinstance(start, bool)
                   and isinstance(end, (int, float)) and not isinstance(end, bool)
                   and math.isfinite(start) and math.isfinite(end))
        if not numeric or end < start:
            continue
        oldest = min(pending.values())
        if end < oldest or now < start:
            continue
        splits: list[tuple[str, float, float, float]] = []
        for role, stamp in sorted(pending.items()):
            total = max(0.0, now - stamp)
            overlap = max(0.0, min(end, now) - max(start, stamp))
            if stamp > end or overlap <= 0 or total <= 0:
                continue
            before = max(0.0, min(start, now) - stamp)
            after = max(0.0, now - max(end, stamp))
            splits.append((role, total, overlap, before, after))
        if not splits:
            continue
        explained = [split for split in splits if split[2] >= HOLD_CAUSE_SHARE * split[1]]
        partial = [split for split in splits if split not in explained]
        name = str(record.get("sha") or record.get("id") or path.stem)[:12]
        head = (f"promotion {name} fenced new wakes {_fmt_clock(start)}-{_fmt_clock(end)} "
                f"({(end - start) / 60:.0f} min)")
        sentences = [head]
        if explained:
            if oldest_role in {split[0] for split in explained}:
                explains_oldest = True
            sentences.append(
                "pending " + ", ".join(
                    f"{role} ({overlap / 60:.0f} of its {total / 60:.0f} min wait)"
                    for role, total, overlap, _before, _after in explained)
                + " overlapped that hold, so the fence, not a dispatch slot or routing refusal, delayed it")
        if partial:
            sentences.append(
                "pending " + ", ".join(
                    f"{role} waited {total / 60:.0f} min and overlapped that hold only "
                    f"{overlap / 60:.0f} min ({before / 60:.0f} min before, {after / 60:.0f} min after)"
                    for role, total, overlap, before, after in partial)
                + ", so the hold is not the sole cause")
        notes.append("; ".join(sentences))
    if not notes:
        return "", False
    return ("; ".join(notes), explains_oldest)


def _stamp_wall(started: str, boot_epoch: float) -> float | None:
    """The live unit's monotonic start on the wall clock, or None when it cannot be placed."""
    try:
        value = boot_epoch + float(started) / 1_000_000.0
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _fmt_clock(stamp: float) -> str:
    """UTC wall-clock ``HH:MM:SS`` for a reader, not an epoch."""
    return time.strftime("%H:%M:%SZ", time.gmtime(stamp))


def _wait_holders(spans: list[tuple[str, float, float]], role: str,
                  start: float, stop: float) -> str:
    """The wakes that held a slot for most of ``role``'s wait, with their durations.

    A named holder is the unit a resolver would look at (2026-12-19: the ``senses``
    replay waited from its stamp at 5 of 5, with ``health`` holding one slot through
    most of it). The names are evidence for the hour, not identity.
    """
    if stop - start < 60:
        return ""
    holders = sorted(((other, min(end, stop) - max(begin, start)) for other, begin, end in spans
                      if other != role and min(end, stop) - max(begin, start) >= 0.25 * (stop - start)),
                     key=lambda kv: -kv[1])[:3]
    if not holders:
        return ""
    return ("the slots it waited for were held by "
            + ", ".join(f"{other} ({seconds / 60:.0f} min)" for other, seconds in holders))


SPAN_STEP_S = 30.0
"""Resolution of the wait-span occupancy below: a slot boundary finer than this is noise."""


def _slots_note(home: Path, now: float, pending: dict[str, float],
                evidence: dict[str, dict[str, str]] | None = None,
                boot_epoch: float | None = None) -> tuple[str, bool | None]:
    """(how full the dispatch slots were while each pending replay waited, every wait full?).

    The RED used to end on the unmeasured phrase "queued for a dispatch slot or a
    crowded routing candidate". Genome measured the same ledger on 2026-12-18
    (``wake-preselect-wait``): long waits saw p50 5 of 5 slots held 30 s before
    their select, short waits p50 0. This names the number while the replay waits,
    with the whole-second span rule the preselect check reports with, so a resolver
    can tell a full queue from a routing delay without opening the ledger.

    The measurement starts at the replay stamp, not at the replayed unit's start:
    2026-12-19 02:05Z a RED on ``senses`` reported "at most 0 of 1 pending replay(s)
    saw all 5 slots held (the oldest saw at least 2)" because the stamp sat inside the
    earlier unit's pre-hold wait, when two wakes ran; the replay itself then waited
    30 min at 5 of 5 and named nothing. The stamp is where the trigger went unserved,
    and the span is the whole time it stayed so.

    Closed select spans only: a selected wake with no outcome row has no known end
    and is counted as unknown, never as load. ``("", None)`` when the ledger cannot
    be read -- that is UNKNOWN, never a claim that a slot was free. So is a wait span
    no closed span covers for a whole second (``occupancy_at`` drops it): the count is
    reported as unknown, not as 0 of N held. The count is a lower bound while an
    uncounted wake exists, so the flag is True only when every wait held the whole
    slot set at some instant and False only when no wake is uncounted: the cause can
    stop calling a measured free span a queue, but never on a count that may miss a
    holder. When the ledger covers it, the holder that made the replayed unit wait is
    named with the time it held a slot.

    Only the part of a wait inside the window ``select_spans`` pairs spans in is
    measured. A stamp older than that window is measured from the window's start,
    and the clipped minutes are named as outside the measurement. Spans selected
    before the window but still running inside it are paired, so load crossing the
    boundary is counted; the free-slot verdict is withheld for a clipped wait: the
    unmeasured part may have held every slot.

    """
    if not pending:
        return "", None
    events = routing_occupancy.read_events(Path(home) / "engine" / "routing-ledger.jsonl")
    if not events:
        return "", None
    window = routing_occupancy.DEFAULT_WINDOW_S
    spans, open_ended = routing_occupancy.select_spans(events, now, window)
    spans = routing_occupancy.slot_spans(spans)
    end = min(now, time.time())
    cap = routing_occupancy.slot_max(home)
    unknown = (f"; {open_ended} selected wake(s) with no outcome row are not counted"
               if open_ended else "")
    # The oldest instant inside the measured window.
    oldest_measured = now - window
    waits: list[tuple[str, float, float, list[int], bool]] = []
    uncovered = clipped = outside = 0
    for role, stamp in sorted(pending.items()):
        # An ``activating`` unit has NOT ended its wait: the pending replay is
        # cleared only after the wake acquires a dispatch slot, so its unit start
        # is when it queued again, not when the wait ended (2026-12-19 11:45Z:
        # docs unit activated 11:26:16 and was still queued for a slot 19 min
        # later, while the detail said it "started at 11:26:16Z"). An active
        # unit is running its engine; a later unit start bounds the wait.
        row = (evidence or {}).get(role) or {}
        state = str(row.get("state", "unknown"))
        queued = state == "activating"
        start = (_stamp_wall(row.get("started_at", "unknown"), boot_epoch or 0.0)
                 if boot_epoch else None)
        began = (not queued) and start is not None and stamp < start <= end
        stop = start if began else end
        from_stamp = stamp
        if stamp < oldest_measured:
            # A wait that ended before the window has no measurable second at all: it is
            # UNKNOWN, never a measured zero (a unit started 25 h ago read "0 of 2 held").
            if stop <= oldest_measured:
                outside += 1
                continue
            clipped += 1
            from_stamp = oldest_measured
        seconds = list(range(int(from_stamp), int(stop), int(SPAN_STEP_S))) + [stop]
        # No closed span with no uncounted wake is a measured zero: the ledger was
        # read and no selected wake covers the wait (92ab7889d; 0860bad9b dropped it).
        held = (routing_occupancy.occupancy_at(seconds, spans) if spans
                else ([] if open_ended else [0] * len(seconds)))
        if len(held) != len(seconds):
            uncovered += 1
            continue
        waits.append((role, from_stamp, stop, held, began))
    # ``occupancy_at`` returns [] when spans exist but none covers a whole second (a
    # fast wake whose select and outcome share one second, dropped by the span rule).
    # That is UNKNOWN, not a measured zero: reading it as a zero made ``full ==
    # len(held)`` true at 0 == 0 and claimed "every one of the 0 pending replay(s)
    # started with all N slots held" with the full-queue verdict.
    if uncovered == len(pending) and pending:
        return (f"dispatch occupancy while the {len(pending)} pending replay(s) waited is "
                f"unknown: no closed select span covers a whole second of their wait{unknown}"), None
    full = sum(1 for wait in waits if max(wait[3]) >= cap)
    shape = (f"dispatch occupancy while each pending replay waited: "
             f"{full} of {len(waits)} waited with all {cap} slots held at some instant")
    if waits:
        # Longest wait first: the pending map is iterated in role order, so waits[0] was
        # whichever role sorts first, not the oldest replay the RED is about.
        role, stamp, stop, held, began = max(waits, key=lambda wait: wait[2] - wait[1])
        waited = max(0.0, stop - stamp)
        if waited >= 60:
            shape += (f"; {role} waited {waited / 60:.0f} min (max {max(held)} of {cap} held)"
                      + (f" and then started at {_fmt_clock(stop)}" if began else ""))
            holders = _wait_holders(spans, role, stamp, stop) if began else ""
            if holders:
                shape += f"; {holders}"
    if clipped:
        shape += (f"; {clipped} wait(s) started before the {window / 3600:.0f} h ledger "
                  f"window and are measured only from it")
    if outside:
        shape += (f"; {outside} wait(s) ended before the {window / 3600:.0f} h ledger window "
                  f"and are not measured")
    if uncovered:
        shape += f"; {uncovered} wait(s) are not covered by a closed span"
    if open_ended:
        # The count is a lower bound: an uncounted wake may have held every slot, so no free
        # span verdict is complete and the queue claim stays, neither confirmed nor replaced.
        return shape + unknown, None
    if clipped or outside:
        # The wait before the window was not measured, so a free span inside it is not
        # proof the queue was free: the queue claim stays, neither confirmed nor replaced.
        return shape, None
    if not waits:
        return shape, None
    if full == len(waits):
        return shape, True
    if not full:
        shape += "; no pending replay waited with a full slot set, so the queue alone does not explain it"
    return shape, False


def _cause(evidence: dict[str, dict[str, str]], pending: dict[str, float],
           boot_epoch: float, start_ledger: dict[str, float] | None = None,
           hold: str = "", slots: str = "", slots_full: bool | None = None,
           fenced: bool = False) -> str:
    """The named cause for a RED, taken from what the units actually say.

    A live unit has a process and may be waiting on a slot or model selection. A unit
    without a process is classified only from its retained last-start timestamp: an older
    one means no post-stamp start is recorded, a newer one means it started then exited,
    and no timestamp leaves the history unknown. systemd collects that timestamp when a
    unit completes, so ``start_ledger`` (``wake-start-ledger.json``) is the fallback: a
    role stamp newer than the replay proves a start was requested after the skip, while an
    older one or none leaves the history unknown. The ledger value may be a write-ahead
    reservation, so it is only read as "a start was requested", never over an exact systemd
    timestamp. The unknown case needs journal evidence to distinguish completion, a hold
    condition skip, or another admission result. ``hold`` is ``_hold_note``'s decoded
    sentence for a hold fencing starts now, named beside the queue it stands in front of.
    ``slots``/``slots_full`` are ``_slots_note``'s measured sentence and verdict: a
    measured free slot replaces the queue claim with the routing candidate alone, and
    an unreadable ledger leaves the old sentence without a count.
    """
    if not pending:
        return "the skips in the window exceeded the bound; no replay is pending"
    start_ledger = start_ledger or {}
    no_start: list[str] = []
    started_then_left: list[str] = []
    unsure: list[str] = []
    queued: list[str] = []
    for role in sorted(pending):
        row = evidence.get(role) or {}
        state = row.get("state", "unknown")
        started = row.get("started_at", "unknown")
        if state == "unknown":
            unsure.append(role)
        elif not state.startswith("not-live:"):
            # A live unit is a process that has not been admitted: the replay started and is
            # still waiting inside the start path (dispatch slot, ticket queue or model choice).
            # Measured 2026-12-18 12:22Z: docs and health units activating/start with live
            # MainPIDs 20 min after their 11:41-11:46Z replay stamps, each later spawning an
            # engine, while both had recorded starts at 12:20Z.
            queued.append(f"{role} ({state}, unit up since {_age_text(started, boot_epoch)})"
                          if started != "unknown" else f"{role} ({state})")
            continue  # a live process: queued for a slot or choosing a model
        elif started == "unknown" or not boot_epoch:
            # No retained start time, or no way to put monotonic time on the stamp's clock.
            recorded = start_ledger.get(role)
            if recorded is not None and recorded > pending[role]:
                started_then_left.append(role)
            else:
                unsure.append(role)
        else:
            try:
                started_wall = boot_epoch + float(started) / 1_000_000.0
            except (TypeError, ValueError, OverflowError):
                unsure.append(role)
                continue
            if not math.isfinite(started_wall):
                unsure.append(role)
                continue
            (started_then_left if started_wall >= pending[role] else no_start).append(role)
    if no_start and len(no_start) == len(pending):
        return (f"no post-stamp start is recorded for wake unit(s) {', '.join(no_start)}, so "
                f"nothing is queued for a slot; inspect the start/admission path and clear the replay"
                + (f"; {hold}" if hold else ""))
    if no_start or started_then_left:
        parts = []
        if no_start:
            parts.append(f"no post-stamp start is recorded for {', '.join(no_start)}")
        if started_then_left:
            parts.append(f"{', '.join(started_then_left)} started after the stamp but is no longer "
                         "live; inspect its journal for completion or admission refusal")
        if unsure:
            parts.append(f"state or retained start history for {', '.join(unsure)} is unknown; inspect "
                         "the unit and its start/admission journal")
        if queued:
            parts.append(f"{', '.join(queued)} is live and waiting on its dispatch/model path")
        if hold:
            parts.append(hold)
        return "; ".join(parts)
    if unsure:
        return (f"wake unit state or retained start history for {', '.join(unsure)} is unknown; "
                "inspect the unit and its start/admission journal before attributing the replay "
                "to the start path or slot queue"
                + (f"; {hold}" if hold else ""))
    if fenced:
        lead = ("a promotion activation hold fenced every new wake start while the replay waited, "
                "so the hold, not a dispatch slot or routing candidate, is the cause")
    elif slots_full is False:
        lead = "the replay waits while a slot was open at its stamp, so a routing or model choice, not the queue, is the candidate"
    else:
        lead = "the replay is queued for a dispatch slot or a crowded routing candidate"
    return (f"{lead}: " + ", ".join(queued)
            + (f"; {slots}" if slots else "") + (f"; {hold}" if hold else ""))


def evaluate(home, now: float, unit_evidence=None, boot_epoch: float | None = None,
             start_ledger: dict[str, float] | None = None) -> tuple[int, str]:
    """(exit code, detail) for the current sample at ``now``.

    ``unit_evidence`` reads ``role -> {"state", "started_at"}`` (``_wake_unit_evidence``
    when None); ``boot_epoch`` puts a monotonic start time in microseconds on the stamp's
    wall clock and is read from the host when None. A missing retained start time or epoch is unknown,
    not evidence that the unit never ran; ``start_ledger`` (read from the site when None)
    then only proves a start was requested after the replay, never that it completed.
    """
    home = Path(home)
    skips, error = _read_ledger(home, wake.UNSERVED_LEDGER)
    if error:
        return 3, f"wake-starvation UNKNOWN: {error}"
    replays, error = _read_ledger(home, wake.REPLAY_LEDGER)
    if error:
        return 3, f"wake-starvation UNKNOWN: {error}"
    state, error = _read_state(home)
    if error:
        return 3, f"wake-starvation UNKNOWN: {error}"
    seen, events = state["seen"], state["events"]
    # A skip-ledger stamp only moves forward when record_wake_unserved runs, so a newer
    # stamp for a role is one new unserved start. Re-reading an unchanged stamp adds nothing.
    for role, stamp in skips.items():
        if stamp > seen.get(role, float("-inf")):
            seen[role] = stamp
            events.append([role, stamp])
    cutoff = now - WINDOW_S
    events = [event for event in events if event[1] >= cutoff and event[1] <= now]
    error = _write_state(home, {"seen": seen, "events": events})
    if error:
        return 3, f"wake-starvation UNKNOWN: {error}"
    pending = {role: stamp for role, stamp in replays.items() if stamp <= now}
    oldest_role, oldest_age = (min(pending, key=pending.get), now - min(pending.values())) \
        if pending else (None, 0.0)
    evidence: dict[str, dict[str, str]] = {}
    if pending:
        try:
            evidence = (_wake_unit_evidence(home, sorted(pending)) if unit_evidence is None
                        else unit_evidence(sorted(pending)))
        except Exception:
            evidence = {role: {"state": "unknown", "started_at": "unknown"} for role in pending}
        if boot_epoch is None:
            boot_epoch = _boot_epoch(now)
    units_text = ", ".join(f"{role}={(evidence.get(role) or {}).get('state', 'unknown')}"
                           for role in sorted(pending))
    counts: dict[str, int] = {}
    for role, _stamp in events:
        counts[role] = counts.get(role, 0) + 1
    summary = ", ".join(f"{role}={count}" for role, count in sorted(counts.items()))
    by_skip_rate = len(events) >= SKIPS_RED
    by_pending_age = oldest_age >= PENDING_AGE_RED_S
    if by_skip_rate or by_pending_age:
        if pending and start_ledger is None:
            start_ledger, error = _read_ledger(home, wake.START_LEDGER)
            if error:
                start_ledger = {}
        reasons = []
        if by_skip_rate:
            reasons.append(f"{len(events)} unserved wake skips in the last {int(WINDOW_S)}s ({summary})")
        if by_pending_age:
            # Genome's 24 h sample (46 wakes keyed while all 5 slots ran waited p50 340 s,
            # max 2151 s, mean occupancy 1.2 of 5; only 4 of 53 tail wakes named an
            # at-capacity cap) showed the slot queue is a real tail, so it stays named and
            # the model choice stays open. It is not the only gate: a promotion hold fences
            # every start outright, so ``_hold_note`` names it when one is present.
            reasons.append(f"pending replay for {oldest_role} aged {oldest_age:.0f}s "
                           f"(>= {PENDING_AGE_RED_S:.0f}s; {len(pending)} pending; wake units: {units_text})")
        hold = _hold_note(home, now)
        promo_hold, fenced = _promotion_hold_note(home, pending, now)
        if promo_hold:
            hold = f"{hold}; {promo_hold}" if hold else promo_hold
        slots, slots_full = _slots_note(home, now, pending, evidence, boot_epoch)
        return 2, ("wake-starvation RED: " + "; ".join(reasons) + "; resolver genome: "
                   + _cause(evidence, pending, boot_epoch or 0.0, start_ledger or {}, hold,
                            slots, slots_full, fenced))
    pending_text = (f"{len(pending)} pending replay(s), oldest {oldest_role} {oldest_age:.0f}s"
                    + (f"; wake units: {units_text}" if pending else "")
                    if pending else "no pending replays")
    return 0, (f"wake-starvation GREEN: {len(events)} unserved skip(s) in the last {int(WINDOW_S)}s"
               + (f" ({summary})" if summary else "") + f"; {pending_text}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Detect repeated unserved wake skips and stale replay backlog")
    ap.add_argument("--home", required=True)
    ap.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)
    now = time.time() if args.now is None else args.now
    code, text = evaluate(args.home, now)
    print(text, flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

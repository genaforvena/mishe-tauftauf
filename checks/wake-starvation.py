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

Exit: 0 GREEN (skip rate and pending replay age under the bounds)
      2 RED (>= SKIPS_RED unserved skips in the trailing WINDOW_S, or a pending replay
             aged >= PENDING_AGE_RED_S: wake starvation; resolver genome)
      3 UNKNOWN (a ledger or the detector state is unreadable, or state cannot be written)
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import wake  # noqa: E402

STATE_NAME = "wake-starvation.json"
WINDOW_S = 3600.0
SKIPS_RED = 10
PENDING_AGE_RED_S = 1800.0
"""Per-role wake unit (``<site prefix>-wake@ROLE.service``): a queued replay keeps a pending entry live."""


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


def _wake_unit_states(home: Path, roles: list[str]) -> dict[str, str]:
    """``role -> state`` of each role's wake unit; ``unknown`` when systemd cannot be read.

    ``activating*`` needs a running process to mean a queued drain: after a start the unit
    stays ``activating/start`` while it waits for a dispatch slot, but a start that ended
    waiting on a model leaves the same ``activating`` with no process, so ActiveState alone
    reported a dead trigger as live (2026-12-18). The process is what tells them apart: the
    replay trigger is waiting for a slot only while a MainPID is alive.

    ``LoadState`` must be ``loaded`` too: ``systemctl show`` on a unit name that does not
    exist still prints ``Id=`` with ``LoadState=not-found`` and an ``inactive`` ActiveState,
    so a misresolved prefix read as a confident ``not-live:inactive`` instead of ``unknown``
    (witness, 2026-12-18: the wrong name looked like evidence and hid the wrong prefix).
    """
    if not roles:
        return {}
    prefix = wake.wake_prefix(home)
    units = [f"{prefix}-wake@{role}.service" for role in roles]
    try:
        done = subprocess.run(
            ["systemctl", "--user", "show", *units, "-p", "Id", "-p", "LoadState",
             "-p", "ActiveState", "-p", "MainPID", "--no-ask-password"],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {role: "unknown" for role in roles}
    if done.returncode != 0:
        return {role: "unknown" for role in roles}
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
    states: dict[str, str] = {}
    for name, props in seen.items():
        active = props.get("ActiveState", "")
        if props.get("LoadState", "") != "loaded":
            # A name no unit file carries: the prefix is wrong, not the unit inactive.
            states[name] = "unknown"
        # MainPID is the process: a start that ended waiting (or never began) has none,
        # whatever ActiveState still says.
        elif props.get("MainPID", "") == "0" and active in ("active", "activating"):
            states[name] = "not-live:no-process"
        else:
            states[name] = active
    out: dict[str, str] = {}
    for role in roles:
        state = states.get(f"{prefix}-wake@{role}.service", "")
        if state in ("active", "activating", "unknown"):
            out[role] = state
        elif state:
            out[role] = state if state.startswith("not-live:") else f"not-live:{state}"
        else:
            out[role] = "unknown"
    return out



def _cause(states: dict[str, str], pending: dict[str, float]) -> str:
    """The named cause for a RED, taken from what the units actually say.

    Genome measured the slot queue as the cause (2026-12-18, 46 wakes keyed behind all 5
    slots waited p50 340 s) and the detail now names it. That holds only while the unit
    is alive: a replay whose unit is ``not-live`` was never queued for a slot, so naming
    the queue would send the resolver to measure something the signal already refutes.
    ``unknown`` (no LoadState, unreadable systemd) claims neither.
    """
    if not pending:
        return "the skips in the window exceeded the bound; no replay is pending"
    dead = sorted(role for role in pending if states.get(role, "unknown").startswith("not-live:"))
    if dead and len(dead) == len(pending):
        return (f"the wake unit(s) {', '.join(dead)} did not start, so nothing is queued for a "
                f"slot; inspect the start path (unit state, start limit) and clear the replay")
    if dead:
        return (f"{', '.join(dead)} did not start (not queued for a slot); the rest are queued for a "
                f"dispatch slot or a crowded routing candidate, not behind a hold (2026-12-18)")
    if any(states.get(role) == "unknown" for role in pending):
        return ("wake unit state is unknown, so a queued drain and a dead trigger are "
                "indistinguishable; resolve the unit state before measuring the slot queue")
    return ("the replay is queued for a dispatch slot or a crowded routing candidate, "
            "not behind a hold (2026-12-18)")


def evaluate(home, now: float, unit_states=None) -> tuple[int, str]:
    """(exit code, detail) for the current sample at ``now``."""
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
    pending = {role: max(0.0, now - stamp) for role, stamp in replays.items() if stamp <= now}
    oldest_role, oldest_age = max(pending.items(), key=lambda item: item[1]) if pending else (None, 0.0)
    states: dict[str, str] = {}
    if pending:
        reader = (lambda roles: _wake_unit_states(home, roles)) if unit_states is None else unit_states
        try:
            states = reader(sorted(pending))
        except Exception:
            states = {role: "unknown" for role in pending}
    units_text = ", ".join(f"{role}={states.get(role, 'unknown')}" for role in sorted(pending))
    counts: dict[str, int] = {}
    for role, _stamp in events:
        counts[role] = counts.get(role, 0) + 1
    summary = ", ".join(f"{role}={count}" for role, count in sorted(counts.items()))
    by_skip_rate = len(events) >= SKIPS_RED
    by_pending_age = oldest_age >= PENDING_AGE_RED_S
    if by_skip_rate or by_pending_age:
        reasons = []
        if by_skip_rate:
            reasons.append(f"{len(events)} unserved wake skips in the last {int(WINDOW_S)}s ({summary})")
        if by_pending_age:
            # The cause is not the hold: measured 2026-12-18 over the last 24 h of paired
            # wakes, 46 wakes keyed while all 5 slots ran waited p50 340 s (max 2151 s),
            # while mean occupancy was only 1.2 of 5. The remaining tail did NOT queue
            # behind an explicit per-model cap (only 4 of 53 tail wakes name at-capacity);
            # they sat on a crowded candidate. The detail names the slot queue and leaves
            # the model choice open, so the resolver does not re-measure either.
            reasons.append(f"pending replay for {oldest_role} aged {oldest_age:.0f}s "
                           f"(>= {PENDING_AGE_RED_S:.0f}s; {len(pending)} pending; wake units: {units_text})")
        return 2, ("wake-starvation RED: " + "; ".join(reasons) + "; resolver genome: " + _cause(states, pending))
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

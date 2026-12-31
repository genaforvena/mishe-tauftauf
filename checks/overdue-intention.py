#!/usr/bin/env python3
"""Detector: a due intention is served by a routed wake or intentional hold; otherwise it is RED.

Observed 2026-11-12: docs idle-initiative was due at 09:20Z and still unserved at 10:40Z. owed.check held it because
engines/docs.json selects budget-claude, which was UNKNOWN. A held intention writes no record, and next-due-armed only
proves that a timer exists, so nothing reported the lateness.

For every intention more than --grace-minutes past its ``due`` time:
  * a wake of that role that actually began work (wrote its prompt file) at or after the due time:
    served unless a durable model-wait retry shows that routing deferred the work;
  * a spontaneous intention whose role's engine budget signal is not GREEN: an intentional budget hold. A hold on a
    signal that is itself RED (the provider quota holds work) is HELD (reported, not a fault). A hold on an UNKNOWN,
    stale or unreadable budget signal is UNKNOWN, because missing evidence must not look like a deliberate hold;
  * a delivery or operator hold in force now (``home/hold`` or ``work/delivery-admission.json``) that blocks every wake:
    HELD, naming the hold. Observed 2026-11-12: the steward intention went RED at 14:04:32Z while a moving-pin delivery
    hold stood; the wake started the second the hold was released, so the RED named the wrong cause. A promotion whose
    newest delivered record is within RELEASE_RESUME_S also reads HELD (the hold was just removed and resumed wakes are
    starting). Observed 2026-12-27 00:17:24Z: a tick landed between hold release and the resumed prompts, naming
    network's due disposition RED "no wake and no hold". A promotion or root-migration hold whose named writer pid is
    gone is RED, not HELD: nobody will release it (2026-12-14 orphan promotion hold fenced wakes for 18 min);
    checks/hold-state.py reports the same way;
  * a model-wait retry due within the grace window: intentionally HELD; an older unserved model wait is RED;
  * a wake unit started at/after due but has not begun work (no prompt) while a live wake or
    delivery holds the dispatch locks: QUEUED/HELD, naming the holder. Observed 2026-12-18
    00:04Z: discover/idle-initiative read RED "not woken although budget GREEN" while its unit
    started at 00:04:13 was waiting on the slot held by a running docs wake; normal dispatch
    contention is not a routing fault. A started unit that was skipped (``wake-skip-ledger.json``
    records that start) whose trigger is still pending in ``wake-replay-ledger.json`` (the
    delivery admission or hold that skipped it also recorded the replay ``resume_owed`` will
    start) is HELD, naming pressure recovery/start spacing when visible; a skipped start with no
    matching pending replay, or a start whose dispatch is free, is still RED, because no live
    owner will run it. Observed 2026-12-18 01:18Z: units queued behind a running pub wake skipped
    on delivery admission at 01:17:41Z and read RED "skipped without work" until their pending
    replay started at 01:18:40Z;
  * anything else (no wake, no hold explanation): RED. A GREEN budget that did not wake the role is a routing fault.

The wake-start ledger is not proof of dispatch by itself: run_wake stamps it when the unit
starts, before the dispatch slot, admission checks, or model routing. An armed engine-wait
intention keeps the no-route outcome visible. Service requires a wake prompt file under
``wakes/`` for that role at or after the due time: a unit still queued behind the dispatch
lock, or one skipped because a hold or delivery admission arrived while waiting
(``wake-skip-ledger.json``), writes no prompt and does not serve an intention due before it.
A later skipped unit also cannot un-serve an earlier wake that did begin work.

Only stdlib and the repo's literal hold dialect (``mishe_tauftauf.hold_text``) are used, so the check runs from
committed HEAD bytes without importing the pinned release.

Exit status:
  0  no intention is overdue, or every overdue one is served or intentionally HELD
  2  an overdue intention has no wake and no budget-hold explanation (RED)
  3  undecidable: an intention, the wake ledger, an engine config or a budget signal is unreadable or stale (UNKNOWN)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

GRACE_S = 900.0
SIGNAL_FRESH_S = 900.0
DEFAULT_BUDGET_SIGNAL = "budget"
# Mirrors wake.START_SPACING_SECONDS and wake.PRESSURE_RECOVERY_SECONDS; the check runs from
# committed bytes without importing the pinned release, so it names them here for replay detail.
START_SPACING_S = 150.0
PRESSURE_RECOVERY_S = 180.0
# Mirrors wake.START_SPACING_SECONDS: the window after a promotion delivers in which its
# just-released fence still explains an overdue intention (owed wakes usually start within
# seconds, but their units and prompt files are written asynchronously).
RELEASE_RESUME_S = 150.0


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _load_intentions(home: Path):
    """Return (entries, problems). Each entry is (role, intention dict). Unreadable files are problems, never skipped."""
    entries, problems = [], []
    root = home / "intentions"
    if not root.is_dir():
        # A missing root is missing evidence, not an empty schedule.
        problems.append("intentions root missing or not a directory")
        return entries, problems
    for role_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for path in sorted(role_dir.glob("*.json")):
            try:
                item = _read_json(path)
            except (OSError, ValueError) as exc:
                problems.append(f"{role_dir.name}/{path.name} unreadable: {str(exc)[:100]}")
                continue
            if isinstance(item, dict) and item.get("id"):
                due = item.get("due")
                if due is not None and (isinstance(due, bool) or not isinstance(due, (int, float))):
                    problems.append(f"{role_dir.name}/{path.name} has non-numeric due {str(due)[:40]!r}")
                entries.append((role_dir.name, item))
            else:
                problems.append(f"{role_dir.name}/{path.name} has no id")
    return entries, problems


def _worked_starts(home: Path):
    """Latest start per role of a wake that began work (wrote ``<key>.prompt.md``), or a problem.

    ``run_wake`` writes the start ledger before dispatch and admission, so a queued or skipped
    unit start is not proof of service. The prompt is written only after the slot and admission
    checks pass and the wake has work to do; its filename carries the same start timestamp.
    """
    wakes = home / "wakes"
    try:
        entries = list(os.scandir(wakes))
    except FileNotFoundError:
        return {}, "wakes directory missing, so a started wake unit cannot be confirmed as work begun"
    except OSError as exc:
        return {}, f"wakes directory unreadable: {str(exc)[:100]}"
    latest = {}
    for entry in entries:
        name = entry.name
        if not (name.startswith("wake-") and name.endswith(".prompt.md")):
            continue
        stem = name[len("wake-"):-len(".prompt.md")]
        role, sep, digits = stem.rpartition("-")
        if not sep or not role or not digits.isdigit():
            continue
        start = float(digits)
        if start > 4e10:
            start /= 1e9
        if start > latest.get(role, 0.0):
            latest[role] = start
    return latest, None


def _seen_time(home: Path, name: str):
    """mtime of signals/NAME.seen, the freshness stamp; None when it was never touched."""
    try:
        return (home / "signals" / f"{name}.seen").stat().st_mtime
    except OSError:
        return None


def _budget_state(home: Path, role: str, now: float):
    """(state, value, reason) of the role's budget signal; state is OK, RED or UNKNOWN."""
    try:
        config = _read_json(home / "engines" / f"{role}.json")
    except FileNotFoundError:
        # No engine file: engines.for_role runs the role on the default claude engine and owed._budget_green
        # gates it on the default budget signal. Read it the same way instead of calling the role unreadable.
        config = {}
    except (OSError, ValueError) as exc:
        return "UNKNOWN", None, f"engine config for {role} unreadable: {str(exc)[:80]}"
    name = config.get("budget_signal", DEFAULT_BUDGET_SIGNAL) if isinstance(config, dict) else None
    if not isinstance(name, str) or not name:
        return "UNKNOWN", None, f"engine config for {role} names no budget signal"
    try:
        sig = _read_json(home / "signals" / f"{name}.json")
    except (OSError, ValueError) as exc:
        return "UNKNOWN", None, f"budget signal {name} unreadable: {str(exc)[:80]}"
    if not isinstance(sig, dict):
        return "UNKNOWN", None, f"budget signal {name} is not a JSON object"
    # Freshness is the .seen stamp (signal_store touches it on every observation). observed_at only moves on
    # a value edge, so a steady RED would read stale here while the producer keeps re-observing it.
    seen = _seen_time(home, name)
    if seen is None or now - seen > SIGNAL_FRESH_S:
        return "UNKNOWN", None, f"budget signal {name} stale or has no observation time"
    state = sig.get("state")
    if state == "OK" and sig.get("value") == "GREEN":
        return "OK", "GREEN", f"budget signal {name} GREEN"
    if state == "RED" or (state == "OK" and sig.get("value") == "RED"):
        return "RED", "RED", f"budget signal {name} RED"
    return "UNKNOWN", None, f"budget signal {name} is {state}"


def _charter_note(home: Path, role: str) -> str:
    """Name a missing charter: owed.check only dispatches roles whose charters/ROLE.md exists, so a RED with no
    charter is a roster fault, not a timer or budget fault. Observed 2026-11-26: discover and witness intentions
    went RED with no hint that their charters were absent from the site."""
    if (home / "charters" / f"{role}.md").is_file():
        return ""
    return f"; role has no charter (charters/{role}.md missing), so no wake can dispatch it"


def _hold_text_module():
    """The site's hold dialect, decoded by its literal boundary rather than here."""
    src = str(Path(__file__).resolve().parents[1] / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from mishe_tauftauf import hold_text
    return hold_text


def _stale_writer_hold(home: Path):
    """Name a promotion or root-migration hold whose named writer pid is gone, or None.

    Such a hold suppresses wake starts and no live owner will release it; treating it as an
    intentional HELD keeps this signal GREEN while every owed wake is blocked. Live writers,
    manual holds (no owner_pid), legacy pid-less promotion holds and unreadable text keep the
    conservative HELD path in _hold_reason.
    """
    hold = home / "hold"
    try:
        text = hold.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    try:
        hold_text = _hold_text_module()
    except Exception:  # noqa: BLE001 - an unloadable dialect must not turn a hold into RED
        return None
    pid = hold_text.owner_pid(text)
    if pid is None:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        kind = "promotion hold" if hold_text.is_promotion_hold(text) else "hold"
        return f"stale {kind} (writer pid {pid} is gone; no live owner will release it)"
    except (PermissionError, OSError):
        return None
    return None


def _recent_release(home: Path, now: float):
    """Epoch delivered_at of the newest promotion delivered within RELEASE_RESUME_S, or None."""
    try:
        files = list((home / "work" / "releases").glob("*.json"))
    except OSError:
        return None
    newest = None
    for path in files:
        try:
            record = _read_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        delivered = record.get("delivered_at")
        if isinstance(delivered, bool) or not isinstance(delivered, (int, float)):
            continue
        if delivered > now or now - delivered > RELEASE_RESUME_S:
            continue
        if newest is None or delivered > newest:
            newest = float(delivered)
    return newest


def _hold_reason(home: Path, now: float | None = None):
    """Name the hold that blocks wakes right now, or None. A present hold file is a fact even if unreadable.

    A promotion fence that was removed seconds ago still explains a due intention: the owed wake
    starts it resumes take a moment to write their prompts (2026-12-27 00:17:24Z tick landed in
    that gap and named network's due disposition RED "no wake and no hold").
    """
    hold = home / "hold"
    if hold.exists():
        try:
            text = hold.read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            text = ""
        return f"hold ({text[:120]})" if text else "hold (reason unreadable)"
    if (home / "work" / "delivery-admission.json").exists():
        return "delivery admission present"
    if now is not None:
        released = _recent_release(home, now)
        if released is not None:
            return f"promotion hold released {int(max(0.0, now - released))}s ago; owed wakes resuming"
    return None


def _lock_taken(path: Path, mode: int):
    """Whether another open file description holds ``path`` (flock probe), or None if unreadable.

    The probe acquires and immediately releases the lock when free; locks are per open file
    description, so the check's own wake holding a lock is still observed as taken.
    """
    import fcntl
    try:
        with path.open("a+") as handle:
            try:
                fcntl.flock(handle.fileno(), mode | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return False
    except OSError:
        return None


def _dispatch_holder(home: Path):
    """Name the live dispatch holder that a started-but-unbegun wake unit waits behind, or None.

    A running wake holds its ``.dispatch.run-<role>`` lock exclusively, a slot lock
    exclusively and the quiet lock shared; a delivery or activation holds the quiet lock
    exclusively. Read-only lock probes, so no wake or hold file is needed to explain normal
    dispatch contention.
    """
    import fcntl
    dispatch = home / "dispatch"
    if not dispatch.is_dir():
        return None
    holders = []
    try:
        role_locks = sorted(dispatch.glob(".dispatch.run-*"))
    except OSError:
        role_locks = []
    for path in role_locks:
        role = path.name[len(".dispatch.run-"):]
        if role and _lock_taken(path, fcntl.LOCK_SH):
            holders.append(role)
    slot_busy = False
    try:
        slots = sorted(dispatch.glob(".dispatch.slot-*"))
    except OSError:
        slots = []
    for path in slots:
        if _lock_taken(path, fcntl.LOCK_EX):
            slot_busy = True
            break
    quiet = dispatch / ".dispatch.lock"
    quiet_busy = _lock_taken(quiet, fcntl.LOCK_EX) if quiet.exists() else False
    if holders:
        behind = ", ".join(holders)
        extra = " (dispatch lock held)" if slot_busy or quiet_busy else ""
        return f"running wake {behind}{extra}"
    if slot_busy or quiet_busy:
        return "the dispatch lock (holder role unknown)"
    return None


def _engine_wait(home: Path, role: str, now: float):
    """Return the active model-wait retry for a role, if one is armed.

    run_wake records its start before checking whether any routed model is admitted.
    A waiting result therefore advances wake-start-ledger without dispatching work.
    The durable engine-wait intention is the evidence that this start only deferred.
    """
    path = home / "intentions" / role / "engine-wait.json"
    if not path.exists():
        return None
    try:
        item = _read_json(path)
    except (OSError, ValueError):
        # _load_intentions reports the unreadable file as UNKNOWN; don't turn it into a hold.
        return None
    if not isinstance(item, dict) or item.get("id") != "engine-wait":
        return None
    due = item.get("due")
    if isinstance(due, bool) or not isinstance(due, (int, float)):
        return None
    return float(due)


def _replay_wait(starts, now: float, started) -> str:
    """Name the visible start gate holding a pending replay back, or '' when none is visible."""
    gate = starts.get("_pressure_gate")
    if isinstance(gate, (int, float)) and not isinstance(gate, bool) and now < gate:
        return "pressure recovery start spacing"
    last_pressure = starts.get("_pressure_last")
    if (isinstance(last_pressure, (int, float)) and not isinstance(last_pressure, bool)
            and now - last_pressure < PRESSURE_RECOVERY_S):
        return "pressure recovery window"
    if isinstance(started, (int, float)) and not isinstance(started, bool) and now - started < START_SPACING_S:
        return "role start spacing"
    return ""


def evaluate(home: Path, now: float, grace: float = GRACE_S):
    entries, problems = _load_intentions(home)
    try:
        ledger = _read_json(home / "wake-start-ledger.json")
        starts = ledger if isinstance(ledger, dict) else None
    except (OSError, ValueError) as exc:
        starts = None
        problems.append(f"wake-start-ledger.json unreadable: {str(exc)[:100]}")
    unserved = {}
    skip_path = home / "wake-skip-ledger.json"
    if skip_path.exists():
        try:
            raw = _read_json(skip_path)
            if isinstance(raw, dict):
                unserved = raw
            else:
                problems.append("wake-skip-ledger.json is not a JSON object")
        except (OSError, ValueError) as exc:
            problems.append(f"wake-skip-ledger.json unreadable: {str(exc)[:100]}")
    replays = {}
    replay_path = home / "wake-replay-ledger.json"
    if replay_path.exists():
        try:
            raw = _read_json(replay_path)
            if isinstance(raw, dict):
                replays = raw
            else:
                problems.append("wake-replay-ledger.json is not a JSON object")
        except (OSError, ValueError) as exc:
            problems.append(f"wake-replay-ledger.json unreadable: {str(exc)[:100]}")
    overdue = [(role, item) for role, item in entries
               if isinstance(item.get("due"), (int, float)) and now - item["due"] > grace]
    if starts is None and overdue:
        problems.append("wake start ledger unavailable, so overdue intentions cannot be shown as served")
    worked, worked_problem = _worked_starts(home) if overdue else ({}, None)
    # Hold state is global: evaluate it once. Per-item evaluation re-scanned
    # work/releases (1798 files, ~1s each) and made the 45s producer timeout.
    stale_hold = _stale_writer_hold(home) if overdue else None
    blocked = _hold_reason(home, now) if overdue and not stale_hold else None
    red, held, unknown, served = [], [], [], []
    for role, item in overdue:
        due = item["due"]
        late = int((now - due) // 60)
        model_wait = _engine_wait(home, role, now)
        if model_wait is not None:
            wait_age = now - model_wait
            if wait_age <= grace:
                held.append(f"{role}/{item['id']} overdue {late} min, intentionally held: "
                            f"waiting for any routed model; retry due {int(model_wait)}")
            else:
                red.append(f"{role}/{item['id']} overdue {late} min; no routed model, "
                           f"and model-wait retry is {int(wait_age // 60)} min overdue")
            continue
        if starts is None:
            unknown.append(f"{role}/{item['id']} overdue {late} min, wake history unreadable so service is undecided")
            continue
        started = starts.get(role)
        skipped = unserved.get(role)
        if skipped is not None and (isinstance(skipped, bool) or not isinstance(skipped, (int, float))):
            problems.append(f"wake-skip-ledger.json entry for {role} is not numeric")
        replay = replays.get(role)
        if replay is not None and (isinstance(replay, bool) or not isinstance(replay, (int, float))):
            problems.append(f"wake-replay-ledger.json entry for {role} is not numeric")
        if worked_problem:
            unknown.append(f"{role}/{item['id']} overdue {late} min; {worked_problem}")
            continue
        worked_at = worked.get(role)
        if isinstance(worked_at, (int, float)) and worked_at >= due:
            served.append(f"{role}/{item['id']} served by a wake {int((worked_at - due) // 60)} min after due")
            continue
        if stale_hold:
            red.append(f"{role}/{item['id']} overdue {late} min, wakes blocked: {stale_hold}"
                       + _charter_note(home, role))
            continue
        if blocked:
            held.append(f"{role}/{item['id']} overdue {late} min, wakes held: {blocked}")
            continue
        started_after_due = isinstance(started, (int, float)) and started >= due
        skipped_start = (isinstance(skipped, (int, float))
                         and isinstance(started, (int, float))
                         and skipped >= started)

        def started_verdict():
            """(kind, text) for a unit that started at/after due without writing a prompt."""
            if not skipped_start:
                holder = _dispatch_holder(home)
                if holder:
                    return "held", (f"{role}/{item['id']} overdue {late} min, queued: wake unit "
                                    f"started {max(0, int(now - started))}s ago behind {holder}")
            elif (isinstance(replay, (int, float)) and not isinstance(replay, bool)
                  and replay >= started):
                why = _replay_wait(starts, now, started)
                detail = f" ({why})" if why else ""
                return "held", (f"{role}/{item['id']} overdue {late} min, skipped without work; "
                                f"replay pending{detail}: resume_owed retries each dispatch arm")
            why = ("wake unit started after due and was skipped without work"
                   if skipped_start else
                   "wake unit started after due but has not begun work and no live dispatch holder "
                   "explains the wait")
            return "red", (f"{role}/{item['id']} overdue {late} min; {why}"
                           + _charter_note(home, role))

        if item.get("spontaneous"):
            state, _, reason = _budget_state(home, role, now)
            if state == "OK":
                if started_after_due:
                    kind, text = started_verdict()
                    (held if kind == "held" else red).append(text)
                else:
                    red.append(f"{role}/{item['id']} overdue {late} min, not woken although {reason}" + _charter_note(home, role))
            elif state == "RED":
                held.append(f"{role}/{item['id']} overdue {late} min, intentionally held: {reason}")
            else:
                unknown.append(f"{role}/{item['id']} overdue {late} min, held by UNKNOWN evidence: {reason}")
        elif started_after_due:
            kind, text = started_verdict()
            (held if kind == "held" else red).append(text)
        else:
            red.append(f"{role}/{item['id']} overdue {late} min with no wake and no hold"
                       + _charter_note(home, role))
    lines = []
    lines += [f"RED: {r}" for r in red]
    lines += [f"UNKNOWN: {u}" for u in unknown] + [f"UNKNOWN: {p}" for p in problems]
    lines += [f"HELD: {h}" for h in held] + [f"served: {s}" for s in served]
    if red:
        return 2, lines
    if unknown or problems:
        return 3, lines
    return 0, lines or [f"no intention overdue by more than {int(grace // 60)} min"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--grace-minutes", type=float, default=GRACE_S / 60)
    args = parser.parse_args(argv)
    code, lines = evaluate(args.home, time.time(), args.grace_minutes * 60)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

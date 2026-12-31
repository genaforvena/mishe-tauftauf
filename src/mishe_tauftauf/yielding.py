"""``mishe yield``: how a woken mind ends its wake.

Settling updates the wall, advances the role's cursor to what the wake saw,
turns ``--continue``/``--again``/``--when`` into intentions, renews the idle
initiative, and writes the receipt last. The receipt is what lets the wake
runner mark the dispatch completed; a mind that never reaches it leaves the
dispatch open for the next wake to reconcile. Settling twice is a no-op.
"""
from __future__ import annotations

from pathlib import Path

from . import budget_producer, intentions, owed, signal_store
from .state_files import read_json, write_json

IDLE_ID = "idle-initiative"
DEFAULT_IDLE_SECONDS = 2 * 3600  # idle-initiative pace; was 6h (Ilya DM 299699: ~2h for roles with open plates)
WHEN_DEADLINE_SECONDS = 6 * 3600  # fallback timer paired with a --when that names no --again
# A continue yield must not be due at once: a due-now continue re-arms the next wake in the same
# minute, and the restart storm trips the unit's start limit (2026-11-11 health wall).
CONTINUE_FLOOR_SECONDS = 120
OPEN_LANE_SECONDS = 10 * 60  # a role with a ready lane and spare budget returns in 10 min (was 30 min, Ilya DM 300036; 2026-11-21: use all available inference)
SPARE_IDLE_SECONDS = 30 * 60  # an idle role whose last wake CHANGED something, with spare budget, keeps its idle initiative at 30 min (was 2 h)
CLAMP_SECONDS = 2 * 3600  # a role with an open lane (unread inbox or ready work) never sleeps past this (DM 300152)
BUDGET_MAX_AGE = 3600
# Spare floors: the share of a window that must remain. 2026-11-21 (Ilya): "no need to keep below 50%", give Mishe all
# available inference. Was 0.30/0.30; a nearly spent window still reads not-spare so the slow pace returns at the limit.
SPARE_5H, SPARE_7D = 0.10, 0.05
RESULTS = ("changed", "verified", "blocked")


def _pacing_budget(home):
    """engine/budget.json for the pacing reads, or None when it is absent, unreadable or not JSON.

    Settlement must not raise on bad budget evidence (2026-11-21 review of 4346a39f): a truncated file
    left the wake without its receipt and idle intention. Bad evidence reads as no spare budget.
    """
    try:
        return read_json(Path(home) / "engine" / "budget.json")
    except (OSError, ValueError):
        return None


def spare_budget(home, now) -> bool:
    """True only on fresh evidence: some account has both 5h and 7d windows FRESH, recent, not yet reset and above the spare floor.
    The reset rule is the router's own (budget_producer.window_fresh_at), so a window cannot read as spare past its reset.
    Missing, stale or unreadable evidence is UNKNOWN and reads as False."""
    data = _pacing_budget(home)
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
        return False
    for acct in data["accounts"].values():
        try:
            w = acct["windows"]
            ok = acct.get("state") == "FRESH"
            for name, floor in (("5h", SPARE_5H), ("7d", SPARE_7D)):
                x = w[name]
                ok = ok and x.get("state") == "FRESH" and 0 <= now - float(x["observed_at"]) <= BUDGET_MAX_AGE and float(x["remaining"]) >= floor
                ok = ok and budget_producer.window_fresh_at(x.get("observed_at"), x.get("reset_at"), now)
            if ok:
                return True
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return False

def fresh_free_keys(home, now) -> set[str]:
    """Candidate keys with a recent FREE row in the produced budget ledger."""
    data = _pacing_budget(home)
    if not isinstance(data, dict) or data.get("schema") != budget_producer.SCHEMA:
        return set()
    produced_at = data.get("produced_at")
    if type(produced_at) not in (int, float) or not now - budget_producer.MAX_AGE_S <= produced_at <= now:
        return set()
    models = data.get("free_models")
    if not isinstance(models, dict):
        return set()
    fresh = set()
    for key, row in models.items():
        if not isinstance(row, dict):
            continue
        if row.get("free") is not True or row.get("in_routes") is not True or row.get("verdict") != "FREE":
            continue
        observed_at = row.get("observed_at")
        if type(observed_at) in (int, float) and now - BUDGET_MAX_AGE <= observed_at <= now:
            fresh.add(key)
    return fresh


def open_lane(home, role) -> bool:
    from . import work_state
    record = work_state.load(home, role)
    return bool(record and record.get("state") != "UNKNOWN" and any(t.get("state") == "ready" for t in record.get("tasks", [])))


def _pending_due(home, role, now, name):
    """The due time of the role's unfired intention ``name``, or None when it is absent or already due."""
    for entry in intentions.list_(home, role):
        if entry.get("id") == name and "due" in entry and float(entry["due"]) > now:
            return float(entry["due"])
    return None


def _pending_again_due(home, role, now):
    return _pending_due(home, role, now, "again")


def _pending_recheck(home, role, now):
    return _pending_due(home, role, now, "again-recheck")


def idle_delay(home, role, now, idle_seconds, result=None) -> float:
    """Seconds until the role's next idle-initiative wake. With spare budget a role with open work returns in
    OPEN_LANE_SECONDS; an idle role keeps the short pace only after a wake that CHANGED something. A role whose last
    wake only verified (or was blocked) goes back to the slow default: more wakes for the productive, fewer for the
    flat (2026-11-21: the faster pace raised wakes 1.9x and the changed share fell from 24% to 20%)."""
    from . import engine_router

    if idle_seconds == DEFAULT_IDLE_SECONDS and (
        spare_budget(home, now) or engine_router.has_free_route(home, role, now=now, require_slot=False)
    ):
        if open_lane(home, role):
            return OPEN_LANE_SECONDS
        if result == "changed":
            return SPARE_IDLE_SECONDS
    return idle_seconds


def _clamp(seconds, lane_open: bool, label: str):
    """(seconds, note): a wait over CLAMP_SECONDS is cut to it while the role has an open lane."""
    if lane_open and seconds > CLAMP_SECONDS:
        return CLAMP_SECONDS, f"; clamped {label} from {int(seconds)}s to {CLAMP_SECONDS // 3600}h because the role has an open lane"
    return seconds, ""


def _subscribed_signals(home, role) -> list:
    return [name for name, entry in signal_store.registry(home).items() if role in entry.get("subscribers", [])]


def wakes_dir(home) -> Path:
    return Path(home) / "wakes"


def receipt_path(home, key: str) -> Path:
    return wakes_dir(home) / f"{key}.yield.json"


def snapshot_path(home, key: str) -> Path:
    return wakes_dir(home) / f"{key}.snapshot.json"


def settle(home, role: str, key: str, *, text: str, result: str, now: float,
           continue_: bool = False, again: float | None = None, when: dict | None = None,
           idle_seconds: float = DEFAULT_IDLE_SECONDS, wall_writer=None, artifacts=(), work_record=None) -> str:
    if result not in RESULTS:
        raise ValueError(f"result must be one of {', '.join(RESULTS)}")
    if not text or text.isspace():
        raise ValueError("a yield needs wall text")
    if receipt_path(home, key).exists():
        return f"yield {role} {key} already settled"
    raw = read_json(snapshot_path(home, key))
    if raw is None:
        raise ValueError(f"no wake {key!r} is open for {role!r}")
    snap = owed.Snapshot.from_json(raw["snapshot"])
    if raw.get("role") != role:
        raise ValueError(f"wake {key!r} belongs to {raw.get('role')!r}, not {role!r}")
    from . import work_receipts
    artifact_facts = [work_receipts.artifact(home, p) for p in artifacts]
    if work_record is not None:
        from . import work_state
        work_state.save(home, role, work_record)
    # Read before the cursor advances: an inbox that changed during this wake, or ready work, is open work.
    lane_open = owed.inbox_unread(home, role) or open_lane(home, role)
    if wall_writer is None:
        from . import wall
        wall_writer = wall.write
    wall_writer(Path(home), role, text)
    owed.advance(home, role, snap, now=now)
    if continue_:
        intentions.add(home, role, "continue", note="continue the work started in the previous wake", due=now + CONTINUE_FLOOR_SECONDS)
    # A signal wait always carries a deadline (DM 300071 item 3): without --again the
    # yield sets the default one rather than leaving a wait that may never fire.
    deadline_note = ""
    explicit_again = again is not None
    if when is not None and again is None:
        again = WHEN_DEADLINE_SECONDS
        deadline_note = f"; no --again given, so a {WHEN_DEADLINE_SECONDS // 3600}h deadline was set with the signal wait"
    # A role with an open lane never sleeps past the clamp (DM 300152): the wait is cut and the yield says so.
    clamp_note = ""
    requested_again = again
    if again is not None:
        again, clamp_note = _clamp(again, lane_open, "--again")
    idle, idle_clamp = _clamp(idle_delay(home, role, now, idle_seconds, result), lane_open, "idle")
    clamp_note += idle_clamp
    # A condition that already holds is not a wait: it fires at the next due tick and, paired, retires the
    # fallback timer the mind asked for. A mind that named an explicit --again wants that timer, so the
    # condition is left unarmed rather than spending a wake now (2026-11-17 genome: armed on the flipping
    # pin's VERIFIED latch, was woken five minutes later and lost the 50-minute timer it had paired).
    already_met = when is not None and intentions.is_met(home, {"when": when}, now=now)
    arm_when = when is not None and not (already_met and explicit_again)
    # The fallback timer and the signal condition of one yield share a pair: whichever fires first retires the other.
    pair = key if (requested_again is not None and arm_when) else None
    if requested_again is not None:
        # The explicit deadline is kept whole, so a clamp cannot retire it early (DM 300156). The clamp is
        # a separate, unpaired recheck: waking on it consumes only itself and the deadline still stands.
        intentions.add(home, role, "again", note="scheduled return", due=now + requested_again, pair=pair)
    pending_deadline = _pending_again_due(home, role, now) if requested_again is None else None
    if again is not None and requested_again is not None and again < requested_again:
        intentions.add(home, role, "again-recheck", note="open lane: recheck at the clamp; the scheduled return still stands", due=now + again)
    elif requested_again is None and lane_open and pending_deadline is not None:
        # A yield with no --again while the lane stays open keeps a still-pending recheck as it is (DM 300162), and
        # once the recheck has fired and been consumed, re-arms the next one from the pending paired deadline,
        # capped at the clamp, so successive rechecks reach the deadline (DM 300168). Rechecks never move the deadline.
        if not _pending_recheck(home, role, now):
            intentions.add(home, role, "again-recheck", note="open lane: recheck at the clamp; the scheduled return still stands",
                           due=now + min(CLAMP_SECONDS, pending_deadline - now))
    elif requested_again is not None or not lane_open:
        # A new unclamped --again or a closed lane retires the recheck. Unrelated yields with no pending deadline
        # keep the recheck (DM 300162) only through the branch above.
        intentions.remove(home, role, "again-recheck")
    dead_wait = ""
    if when is not None and when["signal"] not in signal_store.registry(home):
        dead_wait = f"; WARNING --when names signal {when['signal']!r}, which is not registered, so it cannot fire until it is registered"
    # An intention is a claim about the present, not an edge (intentions.is_met is level). A --when whose
    # condition already holds is therefore not a wait: the role reads as owed at once and the next due tick
    # wakes it, retiring its paired --again. A latch signal (moving-pin-delivery stays VERIFIED between pins)
    # makes the pattern fatal: "wake me on the next move" can never be written this way (2026-11-16 health:
    # woke 33 s after yielding for an unmoved pin). With an explicit --again the timer is what the mind asked
    # for, so the condition is not armed at all and the timer stands alone.
    if already_met:
        if arm_when:
            dead_wait += (f"; WARNING --when signal {when['signal']!r} already reads its awaited value, so the wait"
                          f" fires at once and retires any paired --again; use --again for a timer")
        else:
            dead_wait += (f"; --when signal {when['signal']!r} already reads its awaited value, so it is not armed;"
                          f" the --again timer stands and no wake is spent on it now")
    wait = requested_again if requested_again is not None else idle
    if wait > CLAMP_SECONDS and not _subscribed_signals(home, role):
        dead_wait += f"; WARNING {role} subscribes to no signal, so a wait over {CLAMP_SECONDS // 3600}h has nothing to wake it early"
    if requested_again is not None and not arm_when:
        # A bare --again is a pure timer: nothing but the clock wakes the role, so the wake it buys
        # can only re-read what it already saw. Operator measured 47 such wakes in 12 days
        # (35 verified, 9 changed, 3 blocked; standing disposition 2026-11-30) and kept re-arming
        # them. Name it at settle so the arming mind sees the disposition before the wake is spent;
        # a paired --when keeps the timer as its deadline and stays silent.
        dead_wait += "; WARNING bare --again with no --when: a pure timer buys a wake that can only re-read the same dossier; pair it with --when signal:NAME=VALUE or drop it (operator disposition 2026-11-30)"
    if arm_when:
        intentions.add(home, role, f"when-{when['signal']}", note="signal condition you asked to be woken on", when=when, pair=pair)
    elif when is not None and already_met:
        # The same id would have been overwritten by the add above. A superseded condition left behind would
        # fire on the next tick anyway (it is met), so this yield would still spend the wake it just avoided.
        intentions.remove(home, role, f"when-{when['signal']}")
    # A role has one ``again`` slot. A later yield that writes a new timer replaces the pair of an
    # earlier yield, leaving its ``when-*`` tagged with a pair no timer can match, so ``owed.advance``
    # can never retire it (60 orphaned across roles on 2026-12-25). Keep only a when-* paired with
    # the timer now on disk; a mind that still wants a condition re-arms it.
    _items = intentions.list_(home, role)
    _again = next((e for e in _items if e["id"] == "again"), None)
    _live_pair = _again.get("pair") if _again is not None else None
    for _e in _items:
        if _e["id"] != "again" and _e.get("pair") and _e["pair"] != _live_pair:
            intentions.remove(home, role, _e["id"])
    from . import dispositions
    try:
        _known_expired = {row.get("key") for row in dispositions.listing(home, now=now)
                          if row.get("kind") == "known" and row.get("expired")}
    except Exception:  # noqa: BLE001 - a broken store clears nothing; findings stay visible
        _known_expired = set()
    _subs = [(name, entry) for name, entry in sorted(signal_store.registry(home).items())
             if role in entry.get("subscribers", []) and "reoffer" in entry]
    # A re-offer that is already on disk was not consumed by this wake (the wake started
    # before its due). Keep its due: re-arming from now slid a re-offer forward by an hour
    # whenever a wake ran across its due, so it never appeared in a dossier (DM 315161).
    _existing_due = {item["id"]: item.get("due") for item in intentions.list_(home, role)}
    _turn_cases = []
    _pre = {}
    for name, entry in _subs:
        _known = dispositions.active(home, name, now=now)
        if _known and _known["kind"] == "known":
            _obs = (signal_store.recorded(home, name) or {}).get("observed_at")
            _turn_cases.append((name, _obs))
            _pre[name] = _known
    # One edges pass for the handful of known-dispositioned signals; no edges
    # read at all when none is dispositioned. turn_at per signal re-read the
    # whole log (~0.3 s x 104 for health, 2026-12-15) and made yield the wake's
    # slowest step under throttle, losing wakes at engine exit.
    _turns = signal_store.turns_at(home, _turn_cases) if _turn_cases else {}
    for name, entry in _subs:
        sig = signal_store.read(home, name, now=now)
        from . import work_state
        acknowledged = work_state.incident_wait(home, role, name, now=now, repo=Path(home).parent)
        known = _pre.get(name)
        turn_at = _turns.get(name)
        # A verdict-coverage answer keeps its recheck across a later RED flap too: owed.check
        # damps every repeat of the answered word, so a re-offer would buy a wake that could
        # only re-read the dossier (2026-12-16 gpu-free: the 15:30Z RED flap re-armed an
        # hourly re-offer under a valid answer). Only a state wake is damped that way.
        covers = (entry.get("wake_on", "change") == "state" and known is not None
                  and known["kind"] == "known" and owed.covered_word(home, name, sig, now=now))
        # Inlined so mypy narrows ``known`` to the dict: a boolean alias loses that.
        if (known and known["kind"] == "known"
                and (covers or turn_at is None or known["created"] >= turn_at)):
            intentions.add(home, role, f"disposition-{name}", due=known["recheck_at"],
                           note=f"Known disposition for {name} expires; in the wake that carries this "
                                f"intention re-read `mishe signal show {name}` and renew or clear it before yielding")
            intentions.remove(home, role, f"reoffer-{name}")
        elif sig.state != "OK" or (sig.value == "RED" and entry.get("wake_on", "change") != "note"):
            # level: a standing fault returns. A wake_on=note signal's RED is an observation,
            # not a fault to re-offer (its wake policy never wakes on the verdict word).
            lapsed_due = _existing_due.get(f"disposition-{name}")
            intentions.remove(home, role, f"disposition-{name}")
            # Another role's live answer is that fault's follow-up: its own recheck intention is
            # the path back, so a second re-offer under this role only buys a wake that re-reads
            # the same dossier. Charter 2026-11-20 moved the budget duties to steward, yet
            # budget-claude kept re-offering to senses hourly until senses had to spend a wake to
            # redispose it. Only the same turn is covered: a reading that turned after the answer
            # is a new incident, and an expired answer is not evidence.
            other_answer = owed.answers_elsewhere(known, role, turn_at)
            if acknowledged or other_answer:
                intentions.remove(home, role, f"reoffer-{name}")
            elif isinstance(lapsed_due, (int, float)) and lapsed_due <= now:
                # The recheck fell due while this wake was running: the dossier was built before
                # its due, so the resolver never saw it and the answer lapsed unanswered. Keep the
                # overdue recheck debt for the next arm instead of replacing it with a full
                # re-offer hour (2026-12-26 senses ran 08:53-09:02 across the 08:59:35Z lapse and
                # signal-coverage woke steward for the drop).
                intentions.add(home, role, f"disposition-{name}", due=lapsed_due,
                               note=f"Known disposition for {name} recheck came due during the wake; "
                                    f"re-read `mishe signal show {name}` and renew or clear it")
            else:
                scheduled = _existing_due.get(f"reoffer-{name}")
                intentions.add(home, role, f"reoffer-{name}",
                               due=scheduled if scheduled is not None else now + entry["reoffer"],
                               note=f"signal {name} is still not clear; if the reading is expected or "
                                    f"blocked, record the answer with `mishe disposition set {name} known "
                                    f"--owner {role} --evidence '<why it is expected/blocked>' "
                                    f"--ttl-hours <hours>`; otherwise investigate the cause")
        else:                                             # clear again: the re-offer is residue, not a standing fault
            intentions.remove(home, role, f"reoffer-{name}")
            intentions.remove(home, role, f"disposition-{name}")
            # Only an EXPIRED answer is residue. An unexpired one is a live judgement (a verdict
            # answer damps the same RED word on purpose), and a healthy sample between flaps must
            # not delete it: that re-woke the resolver on every flap, the storm the answer damps.
            if name in _known_expired and sig.state == "OK" and sig.value in ("GREEN", "VERIFIED"):
                dispositions.clear(home, name)
    intentions.add(home, role, IDLE_ID, note="idle initiative: look for useful work",
                   due=now + idle, spontaneous=True)
    from . import work_state
    work_state.settle_waits(home, role, now=now)
    write_json(receipt_path(home, key), {"role": role, "key": key, "result": result,
                                         "continue": continue_, "settled_at": now, "artifacts": artifact_facts})
    return f"yield {role} {key} settled ({result}){dead_wait}{deadline_note}{clamp_note}"


if __name__ == "__main__":
    # This module is a library, not a CLI. Running it with `python -m
    # mishe_tauftauf.yielding` used to exit 0 without writing a receipt, so a
    # model that guessed the module name recorded no yield and the router cooled
    # its candidate for 30 min (docs wake 1798374876052521593, 2026-12-27). Fail
    # loudly and point at the one canonical entrypoint.
    raise SystemExit("mishe_tauftauf.yielding is a library module; "
                     "use `mishe yield --result changed|verified|blocked` with the wall on stdin")

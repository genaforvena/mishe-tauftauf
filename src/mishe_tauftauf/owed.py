"""The deterministic owed check: does this role have anything to do?

Owed means: an unread inbox touch, a subscribed signal whose revision moved
past the role's cursor, or an intention that is due or whose condition holds.
Nothing owed means no model call. When a wake yields, its cursor normally moves
to the snapshot taken at wake start. Settlement can absorb a fresh all-clear
reading when every intervening revision is accounted for by an all-clear edge.
Replaying a verified recovery would spend a wake that finds nothing owed.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from . import dispositions, intentions, signal_name_text, signal_store, verdict_text
from .state_files import read_json, write_json

BUDGET_SIGNAL = "budget"
BUDGET_OK = "GREEN"


@dataclass
class Snapshot:
    reasons: list = field(default_factory=list)
    held: list = field(default_factory=list)
    held_by: dict = field(default_factory=dict)      # held tag -> why the budget gate closed
    inbox_ns: int = 0
    signal_revs: dict = field(default_factory=dict)
    consumed: list = field(default_factory=list)
    tape_seq: int = 0
    spontaneous_only: bool = False
    owed_at: dict = field(default_factory=dict)      # name -> when a non-OK edge last owed a wake
    guard_expiry: dict = field(default_factory=dict)  # name -> value a guard-caused expiry interrupted
    damped: list = field(default_factory=list)
    held_signals: dict = field(default_factory=dict)  # held signal name -> cursor rev it must stay behind

    def to_json(self) -> dict:
        return {"reasons": self.reasons, "held": self.held, "inbox_ns": self.inbox_ns,
                "signal_revs": self.signal_revs, "consumed": self.consumed,
                "tape_seq": self.tape_seq, "spontaneous_only": self.spontaneous_only,
                "owed_at": self.owed_at, "held_by": self.held_by,
                "guard_expiry": self.guard_expiry, "held_signals": self.held_signals}

    @classmethod
    def from_json(cls, data: dict) -> "Snapshot":
        return cls(reasons=list(data.get("reasons", [])), held=list(data.get("held", [])),
                   held_by=dict(data.get("held_by", {})),
                   inbox_ns=int(data.get("inbox_ns", 0)), signal_revs=dict(data.get("signal_revs", {})),
                   consumed=list(data.get("consumed", [])),
                   tape_seq=int(data.get("tape_seq", 0)), spontaneous_only=data.get("spontaneous_only") is True,
                   owed_at=dict(data.get("owed_at", {})), guard_expiry=dict(data.get("guard_expiry", {})),
                   damped=list(data.get("damped", [])),
                   held_signals=dict(data.get("held_signals", {})))


def inbox_path(home, role: str) -> Path:
    return Path(home) / "inbox" / role


def touch_inbox(home, role: str) -> None:
    """Mark mail for ``role``. The mtime always moves forward, even on a coarse clock."""
    import time
    path = inbox_path(home, role)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        previous = path.stat().st_mtime_ns
    except FileNotFoundError:
        previous = 0
    path.touch()
    stamp = max(time.time_ns(), previous + 1)
    os.utime(path, ns=(stamp, stamp))


def cursor_path(home, role: str) -> Path:
    return Path(home) / "cursors" / f"{role}.json"


def _cursor(home, role: str):
    """The role's cursor; zeros if none yet; None if present but unreadable."""
    try:
        data = read_json(cursor_path(home, role))
    except ValueError:
        return None
    if data is None:
        return {"inbox_ns": 0, "signals": {}}
    return data if isinstance(data, dict) else None


def tape_cursor(home, role: str) -> int:
    cursor = _cursor(home, role) or {}
    value = cursor.get("tape_seq", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _verdict(sig) -> str:
    """The verdict word of a reading: its value's word, or for an UNKNOWN the state itself.

    An UNKNOWN reading stores no value (``signal_store.observe_unknown``), and its word lives in
    the reason (``host-load-interval UNKNOWN: ...``). Without this, a state-wake signal that could
    not decide between two REDs compared None against 'RED' and owed a second wake for one fault.
    """
    return verdict_text.verdict_word(sig.value) or (sig.state if sig.state != signal_store.OK else "")


def _actionable(sig) -> bool:
    """A ``wake_on=state`` reading owes a wake when it is not OK, or when its verdict word is RED/UNKNOWN."""
    if sig.state != signal_store.OK:
        return True
    return _verdict(sig) in ("RED", "UNKNOWN")


def covered_word(home, name, reading, *, now: float) -> bool:
    """Whether an unexpired verdict-coverage answer covers this reading's verdict word.

    The anchor-free half of ``verdict_covered``: settle has no owed anchor, only the current
    reading, and asks whether a repeat of this word would wake anyone at all.
    """
    word = _verdict(reading)
    if not word:
        return False
    record = dispositions.active(home, name, now=now)
    return bool(record and record.get("kind") == "known" and record.get("coverage") == "verdict")


def verdict_covered(home, name, reading, last, *, now: float) -> bool:
    """Whether an unexpired verdict-coverage answer damps this actionable state reading.

    Opt-in through the disposition record (dispositions.COVERAGES): the answer covers the whole
    verdict, not one incident. Only a repeat of the verdict word the resolver last saw is damped;
    a new word still owes. A same-word RED with a worse measurement is damped too, which is the
    tradeoff the record states.

    Public because settle makes the same decision: while it holds, a repeat wake is
    damped, so re-arming ``reoffer-<name>`` would buy a wake that can only re-read the
    dossier (2026-12-16, operator/gpu-free).
    """
    if last is None:
        return False
    word = _verdict(reading)
    # An UNKNOWN anchor stores value=None (observe_unknown), whose verdict word is the
    # state itself; verdict_word(None) is "", so compare it as "UNKNOWN" or a
    # coverage=verdict answer for a standing UNKNOWN reading never covers a repeat.
    last_word = "UNKNOWN" if last[1] is None else verdict_text.verdict_word(last[1])
    if not word or word != last_word:
        return False
    record = dispositions.active(home, name, now=now)
    return bool(record and record.get("kind") == "known" and record.get("coverage") == "verdict")


def verdict_covered_record(home, name, reading, owners, *, now: float):
    """The active verdict-coverage known answer that damps this reading, else None.

    Shared by signal-coverage and silent-sources: both honor the same
    ``coverage="verdict"`` answer only when the current verdict word repeats an
    owner's last owed anchor, including a newer RED turn after a GREEN gap
    (large-load-gate, 2026-12-19).
    """
    record = dispositions.active(home, name, now=now)
    if not (record and record.get("kind") == "known" and record.get("coverage") == "verdict"):
        return None
    candidates = list(owners or ())
    owner = record.get("owner")
    if isinstance(owner, str) and owner and owner not in candidates:
        candidates.append(owner)
    if isinstance(reading, dict):
        reading = SimpleNamespace(value=reading.get("value"), state=reading.get("state"))
    for role in candidates:
        cursor = _cursor(home, role)
        last = (cursor.get("owed_at") or {}).get(name) if isinstance(cursor, dict) else None
        if last is not None and verdict_covered(home, name, reading, last, now=now):
            return record
    return None


def answers_elsewhere(record, role: str, turn: float | None) -> bool:
    """Whether another role's unexpired known answer already covers this reading's turn.

    A disposition names one owner and arms its recheck wake under that owner, so a second
    subscriber woken by the same standing reading can only re-read the dossier that answer
    already answered. 2026-12-19: charter moved the budget duties to steward, steward
    dispositioned budget-claude at 06:21Z (recheck 08:20Z), and senses still woke at 06:24Z
    on its own hourly re-offer to redispose the same spent window.

    Two cases stay owed: a reading that turned after the answer (a new incident the answer
    never saw), and the owner's own recheck, whose wake at ``recheck_at`` is the path that
    renews or clears the answer. The caller supplies the turn (``signal_store.turn_at``), so
    one rule serves both the owed check and yield settlement.
    """
    if not record or record.get("kind") != "known" or record.get("owner") in (None, role):
        return False
    return turn is None or turn <= record["created"]


def _same_state_fault(reading, last_value) -> bool:
    """Whether this state-wake reading repeats the fault the last owed edge named.

    The verdict word is compared, not the raw value: an UNKNOWN stores no value
    (``signal_store.observe_unknown``), so a None-vs-'RED' comparison made every check that
    could not decide look like a new fault. An UNKNOWN with no value is the same unresolved
    condition as the RED it interrupted, in either order; an explicit word in a value
    ('UNKNOWN: RED') stays distinct.
    """
    word = _verdict(reading)
    last_word = verdict_text.verdict_word(last_value)
    # An UNKNOWN anchor stores value=None, whose word is "" -- the None itself is the UNKNOWN.
    if last_value is None:
        last_word = "UNKNOWN"
    if word == last_word:
        return True
    if reading.value is None and word == "UNKNOWN":
        return last_word in ("RED", "UNKNOWN")
    if last_value is None:
        return word in ("RED", "UNKNOWN")
    return False


def _budget_gate(home, now: float, role: str) -> tuple[bool, str]:
    """(whether the role may spend paid inference, why not).

    The reason names the signal and its reading so a held spontaneous intention is not
    silent: UNKNOWN is a missing or stale reading, not a spent window.
    """
    try:
        config = read_json(Path(home) / "engines" / f"{role}.json")
        config = {} if config is None else config
        if not isinstance(config, dict): return False, "engine config is not an object"
        name = config.get("budget_signal", BUDGET_SIGNAL)
        if not isinstance(name, str) or not name: return False, "no budget signal is configured"
        sig = signal_store.read(home, name, now=now)
    except (OSError, ValueError) as exc:
        return False, f"budget signal unreadable: {exc}"
    if sig.state == signal_store.OK and sig.value == BUDGET_OK:
        return True, ""
    value = f" {sig.value}" if sig.value else ""
    return False, f"{name} is {sig.state}{value}"


def _budget_green(home, now: float, role: str) -> bool:
    """Whether the role's configured signal allows spending paid inference."""
    return _budget_gate(home, now, role)[0]


def inbox_unread(home, role: str) -> bool:
    """True when the inbox changed since the role's cursor last advanced (an unread DM is open work)."""
    cursor = _cursor(home, role)
    if cursor is None:
        return False
    try:
        return inbox_path(home, role).stat().st_mtime_ns > cursor.get("inbox_ns", 0)
    except FileNotFoundError:
        return False


_GUARD_SPANS_CACHE: dict = {}  # state dir -> ((dir mtime/ctime, live latch stat), spans)


def _guard_spans(state) -> list[tuple[float, float | None]]:
    """(stop, clear) spans of guard trips recorded as the live latch and its ``tripped-<ns>.json`` archives.

    A copy of the span set is returned; the state directory holds thousands of guard artifacts, and
    every owed check in the producer arm tail re-read ~250 trip archives before the cache (2026-12-17:
    29 checks per arm took 35 s quiet and tripped the 140 s producer timeout under load). The cache
    key covers the directory's own timestamps (creation/removal changes them) and the live latch's
    stat (it appears, disappears or is rewritten on a trip or clear).
    """
    from . import revive_boundary
    state = Path(state)
    try:
        st = state.stat()
        live = state / "tripped"
        try:
            lst = live.stat()
            live_sig = (lst.st_mtime_ns, lst.st_size)
        except OSError:
            live_sig = None
        sig = ((st.st_mtime_ns, st.st_ctime_ns), live_sig)
        paths = ([live] if live_sig is not None else []) + sorted(state.glob("tripped-*.json"))
    except OSError:
        return []
    cached = _GUARD_SPANS_CACHE.get(str(state))
    if cached is not None and cached[0] == sig:
        return list(cached[1])
    spans = []
    complete = True
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeError:
            # Archives are written before the atomic rename, so undecodable bytes are fixed
            # content and will not become a readable trip; caching the skip is safe.
            continue
        except OSError:
            # A transient read failure (EIO, EMFILE) must not poison the cache under this
            # signature: _guard_covers would miss the trip until the directory changes.
            complete = False
            continue
        trip = revive_boundary.guard_trip(path.name, text)
        if trip is not None:
            spans.append((trip[0], trip[1]))
    if complete:
        _GUARD_SPANS_CACHE[str(state)] = (sig, spans)
    return list(spans)


def _guard_covers(spans, at, max_age: float) -> bool:
    """Whether a guard trip stopped the producer across the age-out that expired a signal at ``at``."""
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return False
    for stop, clear in spans:
        if stop <= at and (clear is None or clear >= at - max_age):
            return True
    return False


def _load_edges(home, names):
    """Edge rows for ``names`` from one read of the log, or None when the log is unreadable.

    The log is ~12 MB and a per-name read costs a full pass: one owed check over a guard trip
    read it once per changed signal and blew the producer's start timeout (2026-12-16 20:22-20:25Z).
    Asking for every registered name instead decodes all ~48k rows even when one signal changed;
    only the changed names are queried by the guard-expiry check, so only those are read (2026-12-17
    04:51Z: the all-name pass took 6.7-42 s under host load and timed out the 2m20 producer unit).
    """
    try:
        return signal_store.history(home, sorted(names))
    except (OSError, UnicodeError):
        return None


def _new_edges(home, name: str, since: int, through: int, edges=None):
    """Edges for ``name`` in (since, through], or None when the log does not account for every revision."""
    try:
        if edges is not None and name in edges:
            rows = edges[name]
        else:
            rows = signal_store.history(home, [name])[name]
    except (OSError, UnicodeError):
        return None
    new = [e for e in rows if type(e.get("rev")) is int and since < e["rev"] <= through]
    if [e["rev"] for e in new] != list(range(since + 1, through + 1)):
        return None
    return rows, new


def _previous_ok_value(rows, before_rev: int):
    for edge in reversed(rows):
        rev = edge.get("rev")
        if type(rev) is int and rev < before_rev and edge.get("state") == signal_store.OK:
            value = edge.get("value")
            if value is not None:
                return value
    return None


def _guard_expiry_absorb(home, name: str, entry: dict, since: int, through: int, reading,
                         spans, marker, edges=None):
    """('expiry', value) / ('recovery', None) when guard-caused edges need no wake, else None.

    A guard trip skips the producer units, so an OK reading ages out into an UNKNOWN expiry edge
    and, after the rearm, recovers to the same OK value on the next producer tick. Both edges are
    consequences of the latch, not resolver work (2026-12-16: hold-state and human-typed-relayed
    each woke operator with the identical GREEN recovery after a trip). The stored reading is not
    rewritten; only the owed decision skips these edges.
    """
    if not spans:
        return None
    found = _new_edges(home, name, since, through, edges)
    if found is None:
        return None
    rows, new = found
    if marker is not None:
        if (len(new) == 1 and new[0].get("state") == signal_store.OK
                and new[0].get("value") == marker
                and reading.state == signal_store.OK and reading.value == marker):
            return ("recovery", None)
        return None
    if not new:
        return None
    max_age = float(entry.get("max_age", 0) or 0)
    first = new[0]
    expiry_reason = f"expired after {max_age:g}s without observation"
    if (first.get("state") != signal_store.UNKNOWN or first.get("value") is not None
            or first.get("reason") != expiry_reason
            or not _guard_covers(spans, first.get("at"), max_age)):
        return None
    previous = _previous_ok_value(rows, first["rev"])
    if previous is None:
        return None
    if len(new) == 1:
        return ("expiry", previous)
    if (len(new) == 2 and new[1].get("state") == signal_store.OK
            and new[1].get("value") == previous
            and reading.state == signal_store.OK and reading.value == previous):
        return ("recovery", None)
    return None


def _clear_reoffer(home, intention_id: str, *, now: float) -> bool:
    """Whether a met ``reoffer-NAME`` intention names a currently clear signal.

    A re-offer is a level check: it exists while its signal is not clear. If the signal
    recovered between the due time and the owed check (or while the wake waited in the
    queue), the intention is residue and must not buy a wake that can only read GREEN.
    Missing, unregistered, expired or RED readings stay owed.
    """
    name = intention_id[len("reoffer-"):]
    try:
        reading = signal_store.read(home, name, now=now)
    except (OSError, ValueError):
        return False
    entry = signal_store.registry(home).get(name) or {}
    if entry.get("wake_on") == "note":
        return reading.state == signal_store.OK
    return reading.state == signal_store.OK and not _actionable(reading)


def check(home, role: str, *, now: float, guard_state=None, prune: bool = True) -> Snapshot:
    from . import engine_router

    cursor = _cursor(home, role)
    snap = Snapshot()
    if cursor is None:
        snap.reasons.append("cursor-unreadable")       # never mistaken for "nothing owed"
        return snap
    # Carry the damping anchors forward: advance() rewrites owed_at whole, so a signal without an edge
    # this pass (a recovery, an OK sample, another signal's edge) must keep its anchor.
    snap.owed_at = dict(cursor.get("owed_at") or {})
    snap.guard_expiry = dict(cursor.get("guard_expiry") or {})
    guard_spans = None
    guard_edges = None
    try:
        snap.inbox_ns = inbox_path(home, role).stat().st_mtime_ns
    except FileNotFoundError:
        snap.inbox_ns = 0
    if snap.inbox_ns > cursor.get("inbox_ns", 0):
        snap.reasons.append("inbox")
    subscribed = [(name, entry) for name, entry in sorted(signal_store.registry(home).items())
                  if role in entry.get("subscribers", [])]
    cursor_signals = cursor.get("signals", {})
    changed = []
    for name, _entry in subscribed:
        snap.signal_revs[name] = signal_store.rev(home, name)
        if snap.signal_revs[name] > cursor_signals.get(name, 0):
            changed.append(name)
    # A signal-driven wake spends inference like a spontaneous one, so it passes the same budget
    # gate (gbt 2026-01-02: breaker/builder/docs/novice woke on signal:acceptance while budget-opencode-go
    # was UNKNOWN and the monthly cap took 429s). Budget signals themselves are exempt: a budget
    # resolver must be able to wake to act on the budget. The gate is computed once per pass, lazily.
    signal_allowed = None
    signal_why = ""
    for name, entry in subscribed:
        since = cursor_signals.get(name, 0)
        if snap.signal_revs[name] <= since:
            continue
        # Most signals carry a state word (GREEN/RED), so any value change is a state change
        # worth a wake. A signal registered ``wake_on="state"`` carries a drifting reading
        # (footprint: bytes of anon/charged memory, rewritten every sample); waking its
        # resolver on every sample is a storm, and the wake would find nothing owed. It wakes
        # only when the reading is actionable: not OK (silence, expiry or a failed read), or a
        # fresh OK reading whose verdict word is RED or UNKNOWN (signal-coverage, DM #304212:
        # a fresh RED is observation state OK, so the state test alone never woke its resolver).
        # A signal registered ``wake_on="note"`` is a watch whose GREEN/RED flips are observations,
        # not faults (root-fs-band fires 7.2 times a day): it wakes only when the reading is not OK
        # (silence, expiry or a failed read), and its fault word is damped like a state signal's.
        wake_on = entry.get("wake_on", "change")
        state_wake = wake_on == "state"
        note_wake = wake_on == "note"
        reading = signal_store.read(home, name, now=now)
        last = cursor.get("owed_at", {}).get(name)
        if guard_spans is None:
            if guard_state is None:
                from .plant_boot import TRIPPED_STATE
                guard_state = TRIPPED_STATE.parent
            guard_spans = _guard_spans(guard_state)
        if guard_spans and guard_edges is None:
            guard_edges = _load_edges(home, changed)
        absorbed = _guard_expiry_absorb(
            home, name, entry, since, snap.signal_revs[name], reading,
            guard_spans, snap.guard_expiry.get(name), guard_edges)
        if absorbed is not None:
            kind, previous = absorbed
            if kind == "expiry":
                snap.guard_expiry[name] = previous
            else:
                snap.guard_expiry.pop(name, None)
            if last is not None:
                snap.owed_at[name] = last
            continue
        snap.guard_expiry.pop(name, None)
        actionable = (reading.state != signal_store.OK) if note_wake else _actionable(reading)
        if wake_on == "change" or actionable:
            # Flap damping: a non-OK edge that repeats the value which last owed a wake, inside the
            # registered reoffer of that wake, is recorded as damped, not owed. A different value is a
            # different fault and always owes. Recovery (OK) edges still owe, so the resolver sees the close.
            # owed_at holds [when, value, reason] of the last owed non-OK edge; a damped or recovery edge keeps it.
            # A reason that changed is a new fault even when the value word is the same (RED with a new cause)
            # -- except for a ``wake_on="state"`` reading, whose reason is the measurement, not a fault
            # identity: a load gate flapping RED/GREEN on ordinary host I/O prints a new IO PSI number each
            # time (large-load-gate, 2026-12-12: 11 flips in 6 h), and each was a wake with nothing to do.
            reoffer = entry.get("reoffer")
            same_fault = (_same_state_fault(reading, last[1]) if (state_wake or note_wake)
                          else last[1:] == [reading.value, reading.reason]) if last is not None else False
            inside_reoffer = (last is not None and bool(reoffer)
                              and now - last[0] < float(reoffer))
            # A resolver may answer a state signal for its whole verdict, not one incident
            # (dispositions COVERAGES): the answer then damps any repeat of the same verdict
            # word until it expires. Opt-in only: a same-word RED with a worse measurement is
            # hidden too, so the resolver who read the signal records that tradeoff itself.
            covered = (state_wake and actionable
                       and verdict_covered(home, name, reading, last, now=now))
            # Another role's unexpired answer damps whatever this role would read: its recheck
            # wake is armed under its owner, so this wake could only re-read the same dossier
            # (2026-12-19: budget duties moved to steward 2026-11-20, yet senses kept waking
            # hourly on budget-claude's re-offer under steward's answer). The turn scan runs
            # only when such an answer exists, so a signal nobody has answered pays nothing.
            answered = dispositions.active(home, name, now=now)
            elsewhere = (actionable and answered is not None and answered.get("kind") == "known"
                         and answered.get("owner") not in (None, role)
                         and answers_elsewhere(answered, role,
                                               signal_store.turn_at(home, name, reading.observed_at)))
            if actionable and (inside_reoffer and same_fault or covered or elsewhere):
                snap.damped.append(name)
                if last is not None:
                    snap.owed_at[name] = last
                continue
            if not signal_name_text.is_budget_signal(name):
                # Every signal edge that would wake the role spends the same inference as a
                # spontaneous intention, so it passes the gate whatever its reading: a
                # change-signal GREEN edge (including a RED->GREEN recovery) is not
                # ``actionable`` but still owes the resolver a wake.
                if signal_allowed is None:
                    green, signal_why = _budget_gate(home, now, role)
                    signal_allowed = green or engine_router.has_free_route(
                        home, role, now=now, require_slot=True)
                    if not green and signal_allowed:
                        signal_why = ""
                    elif not green:
                        signal_why += "; no free route has a slot"
                if not signal_allowed:
                    # Held, not owed. The cursor stays behind this edge so the signal is offered
                    # again once the budget clears; advancing past it would drop the wake for good.
                    snap.held.append(f"signal:{name}")
                    snap.held_by[f"signal:{name}"] = signal_why
                    snap.held_signals[name] = since
                    continue
            snap.reasons.append(f"signal:{name}")
            if actionable:
                # A state signal's UNKNOWN expiry stores value=None. Keep the last conclusive
                # verdict word in the anchor: a verdict-coverage answer compares against it,
                # and null would erase the answered word so the next RED re-woke the resolver
                # (2026-12-16 gpu-free: RED -> coverage answer -> UNKNOWN expiry -> RED).
                kept = (last[1] if state_wake and last is not None and reading.value is None
                        else reading.value)
                snap.owed_at[name] = [now, kept, reading.reason]
            elif last is not None:
                snap.owed_at[name] = last
    spontaneous_allowed = None
    spontaneous_why = ""
    spontaneous_count = 0
    for item in intentions.list_(home, role):
        if not intentions.is_met(home, item, now=now):
            continue
        if item["id"][:8] == "reoffer-" and _clear_reoffer(home, item["id"], now=now):
            # A re-offer queued behind a recovery must not spend a wake on a clear signal.
            # Preview is read-only (prune=False); the active dispatch paths retire the file.
            if prune:
                intentions.remove(home, role, item["id"])
            continue
        tag = f"intention:{item['id']}"
        if item.get("spontaneous"):
            if spontaneous_allowed is None:
                green, spontaneous_why = _budget_gate(home, now, role)
                spontaneous_allowed = green or engine_router.has_free_route(
                    home, role, now=now, require_slot=True
                )
                if not green and spontaneous_allowed:
                    spontaneous_why = ""
                elif not green:
                    spontaneous_why += "; no free route has a slot"
            if not spontaneous_allowed:
                snap.held.append(tag)
                snap.held_by[tag] = spontaneous_why
                continue
            spontaneous_count += 1
        snap.reasons.append(tag)
        snap.consumed.append(item["id"])
    snap.spontaneous_only = bool(spontaneous_count) and spontaneous_count == len(snap.reasons)
    return snap


def _green_history_covers(edges, *, after: int, through: int) -> bool:
    last_rev = after
    for edge in edges:
        rev = edge.get("rev")
        if type(rev) is not int:
            return False
        if not after < rev <= through:
            continue
        if rev != last_rev + 1 or edge.get("state") != "OK" or edge.get("value") != BUDGET_OK:
            return False
        last_rev = rev
    return last_rev == through


def _settled_signal_revs(home, snap: Snapshot, *, now: float) -> dict:
    """Absorb a mid-wake recovery only when the edge log accounts for every revision.

    The live revision is read before the reading, so a later failure stays ahead
    of the cursor. A missing edge can hide a failure even when the latest reading
    is fresh, since the store publishes each revision before it appends its edge.
    """
    held = getattr(snap, "held_signals", None) or {}
    revs = dict(snap.signal_revs)
    for name, since in held.items():
        if name in revs:
            revs[name] = min(revs[name], since)
    recovered = {}
    for name, snap_rev in revs.items():
        if name in held:
            # A held edge is still owed. Absorbing it as a mid-wake recovery would drop the wake
            # the hold deliberately kept (a change-signal GREEN edge has no earlier RED in its
            # history, so the green-history cover would advance the cursor past it).
            continue
        live_rev = signal_store.rev(home, name)
        if snap_rev >= live_rev:
            continue
        try:
            reading = signal_store.read(home, name, now=now)
        except (OSError, ValueError, KeyError):
            continue
        if reading.state == "OK" and reading.value == BUDGET_OK:
            recovered[name] = live_rev
    if not recovered:
        return revs
    try:
        histories = signal_store.history(home, recovered)
    except (OSError, UnicodeError):
        return revs
    for name, live_rev in recovered.items():
        if _green_history_covers(histories[name], after=revs[name], through=live_rev):
            revs[name] = live_rev
    return revs


def advance(home, role: str, snap: Snapshot, *, now: float | None = None) -> None:
    """Move the cursor to what the wake saw and drop the intentions it consumed.

    Intentions that share a ``pair`` with a consumed one answered the same
    yield, so they go too: a fallback timer does not fire after its signal did.
    ``now`` defaults to the wall clock; settle passes its own clock.
    """
    now = time.time() if now is None else now
    write_json(cursor_path(home, role), {"inbox_ns": snap.inbox_ns, "signals": _settled_signal_revs(home, snap, now=now),
                                         "owed_at": dict(snap.owed_at), "guard_expiry": dict(snap.guard_expiry),
                                         "tape_seq": snap.tape_seq})
    listed = intentions.list_(home, role)
    consumed = set(snap.consumed)
    pairs = {e["pair"] for e in listed if e["id"] in consumed and e.get("pair")}
    for id in snap.consumed:
        intentions.remove(home, role, id)
    for e in listed:
        if pairs and e.get("pair") in pairs:
            intentions.remove(home, role, e["id"])
    # The recheck belongs to the deadline ``again``: once that deadline is answered or retired, its recheck is orphaned
    # (DM 300172). The recheck itself carries no pair, since consuming it must not retire the deadline or its signal.
    if "again" in snap.consumed or any(e["id"] == "again" and e.get("pair") in pairs for e in listed):
        intentions.remove(home, role, "again-recheck")

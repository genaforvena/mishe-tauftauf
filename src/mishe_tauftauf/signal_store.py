"""Durable signals: the files that observation scripts write and systemd watches.

``signals/NAME.json`` holds the last reading and is replaced only when the value
or state changes, so a path unit on it fires on an edge and never on a refresh.
``signals/NAME.seen`` is touched on every successful observation; its mtime is
freshness. A reading older than its declared ``max_age`` is UNKNOWN. The
registry (``signals/registry.json``) declares max_age and subscribing roles.
The registry is parsed once per (path, mtime, size): every ``read`` needs it, and
re-parsing the 293-entry file per signal made one view frame spend most of its
CPU in ``json`` (95 reads x 1 ms).
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from .live_signal import OK, STALE, UNKNOWN, Signal
from .space_text import nonblank
from .state_files import detail_brief, read_json, write_json

_NAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789-_")

# A value that names a state is not a reading: it says the input was not readable. Storing one
# as a successful observation lies about the state and refreshes the freshness stamp.
_RESERVED_VALUES = frozenset({OK, UNKNOWN, STALE})
#
# One parsed registry per (path, mtime_ns, size). Readers (a view frame, a dossier) call
# registry() many times per second on an unchanged file; the file is replaced atomically by
# register(), so its mtime and size change whenever the content can, and a stale parse is never
# served. Readers get the memo's entries shared; the writers' view (_raw_registry) copies them.
_REGISTRY_MEMO: dict = {}

SCRATCH_MAX_AGE_S = 86400.0
"""Age after which a ``*.detail.tmp`` in the signals directory has no writer and is removed.

The longest producer run is under an hour (duties timeouts reach 3300 s), so a day is far past any
live writer while still collecting every leftover on the next sweep.
"""
_REGISTRY_LOCK = threading.Lock()


def _dir(home) -> Path:
    path = Path(home) / "signals"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _check_name(name: str) -> str:
    if not name or not set(name) <= _NAME_OK:
        raise ValueError(f"signal name {name!r} must be lowercase letters, digits, - or _")
    return name


def _touch_seen(home, name: str, at: float) -> None:
    seen = _dir(home) / f"{name}.seen"
    seen.touch()
    os.utime(seen, ns=(int(at * 1e9), int(at * 1e9)))


# Roles that always subscribe to a named signal (DM 300152): every new pin is field-review's review trigger.
# Applied to an existing registration only, so an unregistered name is still refused by ``observe``.
DEFAULT_SUBSCRIBERS = {"moving-pin-delivery": ("field-review",)}


def _parsed_registry(home) -> dict:
    """The registry as stored, with the built-in subscribers applied; the parsed file is memoised.

    The memo key is the file's (path, inode, mtime_ns, size): ``register`` replaces the file
    atomically, so any content change gives a new inode even when the filesystem's coarse
    timestamp does not advance and the replacement has the same size (tmpfs measured: two
    same-size writes inside one millisecond tick share mtime_ns and size). A file that cannot
    be stat'ed is read directly (read_json then reports its own missing/invalid error). The
    returned entries are the memo's own objects: readers must copy an entry before changing it.
    """
    path = _dir(home) / "registry.json"
    try:
        stat = path.stat()
    except OSError:
        return _decoded_registry(path)
    key = (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)
    with _REGISTRY_LOCK:
        cached = _REGISTRY_MEMO.get("entry")
        if cached is not None and cached[0] == key:
            return cached[1]
        data = _decoded_registry(path)
        _REGISTRY_MEMO["entry"] = (key, data)
        return data


def _raw_registry(home) -> dict:
    """Every stored entry, malformed ones included, safe to mutate (the writers' view).

    Each entry, and each list inside it, is copied: ``register`` and ``retire`` edit what they
    get back, and that must never reach the memo.
    """
    return {name: {key: list(value) if isinstance(value, list) else value
                   for key, value in entry.items()} if isinstance(entry, dict) else entry
            for name, entry in _parsed_registry(home).items()}


def _decoded_registry(path: Path) -> dict:
    data = read_json(path)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("signal registry must be an object")
    return _with_defaults(data)


def _with_defaults(data: dict) -> dict:
    for name, roles in DEFAULT_SUBSCRIBERS.items():
        if isinstance(data.get(name), dict):
            data[name]["subscribers"] = sorted(set(data[name].get("subscribers", [])) | set(roles))
    return data


def registry(home) -> dict:
    """Readers' view: object entries only. A malformed (non-object) entry is named and judged UNKNOWN by
    signal-coverage; it must not crash the readers (admission, expiry, next-expiry) that run beside it.

    The outer dict is fresh per call; its entries are the memo's own, shared and not copied: a
    reader copies an entry before changing it (the memo is per (path, mtime, size), so a write to
    the file is never masked, but an in-place edit of a shared entry would be). Copying all 293
    entries per call cost more than parsing did (1.4 s of 4 s in one profile), for a mutation no
    reader performs.
    """
    return {name: entry for name, entry in _parsed_registry(home).items() if isinstance(entry, dict)}


def _registry_for_write(home) -> dict:
    """Writers' view: every stored entry, malformed ones included, so an unrelated write keeps the evidence."""
    return _raw_registry(home)


def register(home, name: str, *, max_age: float, subscribers=(), reoffer: float | None = None,
             wake_on: str = "change", ack: str | None = None, now: float | None = None) -> None:
    """Declare or refresh a signal's registration.

    ``wake_on`` decides when a subscriber is woken by an edge: ``"change"`` (the default) on any
    change to the stored value, the rule that fits a signal whose value is a state word; ``"state"``
    only when the reading is not OK (silence, expiry or a failed read), or its verdict word is
    RED/UNKNOWN, for a signal whose value is a drifting measurement (``footprint``) that must never
    wake its resolver on every sample; ``"note"`` only when the reading is not OK, never on a
    GREEN/RED verdict flip, for a watch whose fires are the common state and not a fault (root-fs-band).
    ``ack`` is an optional command template a subscriber runs after reading the signal detail;
    it is copied into the wake dossier so the step is not left to the mind's memory.
    """
    _check_name(name)
    if not max_age > 0:
        raise ValueError("max_age must be positive")
    if wake_on not in ("change", "state", "note"):
        raise ValueError("wake_on must be 'change', 'state' or 'note'")
    data = _registry_for_write(home)
    previous = data[name] if isinstance(data.get(name), dict) else {}
    registered_at = previous.get("registered_at", time.time() if now is None else now)
    data[name] = {"max_age": float(max_age), "subscribers": sorted(set(subscribers)),
                  "registered_at": float(registered_at), "wake_on": wake_on}
    if ack is not None:
        data[name]["ack"] = ack
    elif "ack" in previous:
        data[name]["ack"] = previous["ack"]
    if reoffer is not None:
        data[name]["reoffer"] = float(reoffer)
    elif "reoffer" in previous:
        # A check that refreshes its own registration does not know the duty's reoffer; dropping
        # it would make every known disposition on the signal unserveable (no recheck wake) until
        # the next sync, and each producer run would drop it again (household-mouth, 2026-12-20).
        data[name]["reoffer"] = previous["reoffer"]
    write_json(_dir(home) / "registry.json", data)


def _never_observed(home, name: str) -> bool:
    """No reading and no successful observation ever: a signal whose monitor is missing."""
    return _load(home, name) is None and _seen(home, name) is None


def _grace_deadline(home, name: str, entry: dict) -> float | None:
    """When a never-observed signal must turn UNKNOWN on the bus; None if it cannot yet be dated."""
    started = entry.get("registered_at")
    return None if started is None else float(started) + entry["max_age"]


def _entry(home, name: str) -> dict:
    entry = registry(home).get(name)
    if entry is None:
        raise ValueError(f"signal {name!r} is not registered")
    return entry


def _load(home, name: str) -> dict | None:
    """The stored reading, or None when absent or unreadable (never repaired)."""
    try:
        data = read_json(_dir(home) / f"{name}.json")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def rev(home, name: str) -> int:
    data = _load(home, name)
    value = data.get("rev") if data else 0
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def recorded(home, name: str) -> dict | None:
    """The last stored reading as written (value, state, observed_at, source), or None. Never repaired."""
    return _load(home, name)


def history(home, names) -> dict:
    """The stored edge rows for each name in ``names``, oldest first, in one pass over the log.

    Decoding goes through the ``state_files`` adapter: a torn line is skipped there, never
    repaired here, and a row that is not an object cannot match a name.
    """
    from .state_files import read_json_lines_named
    found = {name: [] for name in names}
    for edge in read_json_lines_named(_dir(home) / "edges.jsonl", found):
        found[edge["name"]].append(edge)
    return found


def turn_at(home, name: str, observed_at: float | None, *, sigdir=None) -> float | None:
    """When the current reading turned: the newest edge of ``name`` at or before ``observed_at``.

    The stored reading keeps only the last state, so its ``observed_at`` is the newest edge
    of any state, not the turn of this one. An UNKNOWN edge does not end the incident it
    followed: UNKNOWN is "not measured", not recovery (a run that could not read its input
    is the same incident, or an unknowable one), so only a healthy edge ends it. Both the
    coverage check and yield settlement compare a disposition against this turn; comparing
    against the raw edge instead made a valid answer look older than the reading it answers
    (budget-opencode-go and household-phones, 2026-12-09), so settlement re-offered hourly
    and never armed the recheck. No history falls back to ``observed_at``: the stricter
    comparison.
    """
    if not isinstance(observed_at, (int, float)):
        return None
    store = sigdir if sigdir is not None else _dir(home)
    from .state_files import read_json_lines_named
    rows = read_json_lines_named(store / "edges.jsonl", [name])
    try:
        reading = read_json(store / f"{name}.json")
    except ValueError:
        reading = None
    reading = reading if isinstance(reading, dict) else {}
    return _turn_from_rows(rows, reading, observed_at)

def _turn_from_rows(rows, reading, observed_at):
    """turn_at's scan over one signal's edge rows (any order preserved as stored)."""
    current = (reading.get("state"), reading.get("value"))
    current_event = reading.get("event")
    turn = None
    unmeasured = None   # start of the UNKNOWN run when the current reading is UNKNOWN
    for edge in reversed(rows):
        at = edge.get("at")
        if not isinstance(at, (int, float)) or at > observed_at:
            continue
        if current_event is not None and edge.get("event") not in (None, current_event):
            break  # a newer event under the same RED is a new incident
        seen = (edge.get("state"), edge.get("value"))
        if seen[0] not in (None, "OK") or seen[1] == "UNKNOWN":
            # UNKNOWN is not recovery: it does not end the incident it followed, and a
            # failed observation is no turn of its own. Keep looking for the run that opened it.
            # An UNKNOWN reading that follows no RED is that unmeasured run: its turn is the
            # oldest UNKNOWN of the run, not the newest stamp (rssi-motion, 2026-12-12).
            if current[0] == "UNKNOWN":
                unmeasured = at
            continue
        if seen[1] == "RED":
            turn = at  # a RED of the run: keep to its first RED across UNKNOWN gaps
            continue
        if seen == current:
            turn = at
            break  # rows are oldest first: this is the current reading's own newest edge
        break  # a healthy edge under a non-healthy reading is recovery: it opened nothing
    if turn is None and unmeasured is not None:
        turn = unmeasured
    return observed_at if turn is None else turn


def turns_at(home, cases, *, sigdir=None):
    """``{name: turn}`` for ``cases`` = (name, observed_at) pairs, one edges pass total.

    Yield settlement needs the turn only for the handful of subscribed signals
    carrying a known disposition (2026-12-15); turn_at per signal re-read the
    whole 11 MB edges log each time (~0.3 s x 104 for health, unloaded). Rows
    come from one pass; each reading is its own <name>.json.
    """
    store = sigdir if sigdir is not None else _dir(home)
    names = [name for name, observed_at in cases
             if isinstance(observed_at, (int, float))]
    if not names:
        return {}
    from .state_files import read_json_lines_named
    wanted = set(names)
    rows_by_name = {name: [] for name in names}
    for row in read_json_lines_named(store / "edges.jsonl", wanted):
        rows_by_name[row["name"]].append(row)
    out = {}
    for name, observed_at in cases:
        if not isinstance(observed_at, (int, float)):
            out[name] = None
            continue
        try:
            reading = read_json(store / f"{name}.json")
        except ValueError:
            reading = None
        reading = reading if isinstance(reading, dict) else {}
        out[name] = _turn_from_rows(rows_by_name[name], reading, observed_at)
    return out


def _seen(home, name: str) -> float | None:
    try:
        return (_dir(home) / f"{name}.seen").stat().st_mtime_ns / 1e9
    except FileNotFoundError:
        return None


def _store(home, name: str, *, value, state: str, reason: str, at: float, source: str, event=None) -> None:
    path = _dir(home) / f"{name}.json"
    if path.exists() and _load(home, name) is None:
        os.replace(path, path.with_name(f"{name}.corrupt-{int(at)}"))   # keep the evidence
    rev_no = rev(home, name) + 1
    write_json(path, {"value": value, "state": state, "reason": reason, "event": event,
                      "observed_at": at, "source": source, "rev": rev_no})
    _cause_path(home, name).unlink(missing_ok=True)   # an edge carries its own cause
    _append_edge(home, {"name": name, "state": state, "value": value, "reason": reason,
                        "event": event, "at": at, "source": source, "rev": rev_no})


def _append_edge(home, edge: dict) -> None:
    """One history line per stored edge. ``NAME.json`` keeps only the last state; this keeps the
    sequence, so loop stages can be timed from the edge that opened them. Path units watch the
    ``NAME.json`` files, never this log, so appending here does not wake subscribers."""
    with open(_dir(home) / "edges.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(edge, sort_keys=True, ensure_ascii=False) + "\n")


def observe(home, name: str, value, *, now: float, source: str, event=None, reason: str = "") -> bool:
    """Record a successful observation. True when it is an edge (json replaced).

    ``event`` names the occurrence behind a reading (a pin's patch id). The same value under a new
    event is an edge too, so a repeated VERIFIED for the next pin wakes subscribers; without one,
    an unchanged reading stays silent.

    ``reason`` carries the cause behind a not-OK reading (``doctor``'s problem list, for one). It is
    part of the stored reading and the dossier prints it, so a subscriber woken by the edge can read
    why without re-deriving it. A changed reason alone is not an edge: the value that carries it is.

    A value that names a state ("OK", "UNKNOWN", "STALE") is refused: it reports that the input
    was not readable, which is ``observe_unknown``'s meaning, and ``observe`` would store it as
    a fresh OK reading. That mistake is not cosmetic. Observing "UNKNOWN" makes an expired
    signal fresh and OK, which re-arms its expiry; the expiry rewrites the very file the
    subscriber's path unit watches, which starts the subscriber again. A health wake that
    reconciled its own expired probe signals that way drove itself into systemd's start limit
    (2026-11-10: 14 ``start-limit-hit`` refusals for ``mishe-wake@health.service``).
    """
    if isinstance(value, str) and value in _RESERVED_VALUES:
        raise ValueError(
            f"{value!r} is a state, not a reading: use observe_unknown to record an unreadable input")
    _entry(home, name)
    current = _load(home, name)
    edge = not (current and current.get("state") == OK and current.get("value") == value
                and current.get("event") == event)
    if edge:
        _store(home, name, value=value, state=OK, reason=reason, at=now, source=source, event=event)
    else:
        # An explicit empty stored cause ("") is a cause, not an absent one: compare against it
        # as-is so re-observing a non-empty cause after clearing refreshes the sidecar.
        cause = _cause(home, name)
        stored = cause if cause is not None else (current.get("reason") or "")
        if reason != stored:
            # The same reading with a new cause: refresh the cause beside the reading, not in it. A
            # rewrite of NAME.json is what path units watch, so this must not wake subscribers.
            write_json(_cause_path(home, name), {"value": value, "event": event, "reason": reason})
    _touch_seen(home, name, now)
    return edge


def _cause_path(home, name: str) -> Path:
    return _dir(home) / f"{name}.cause"


def _cause(home, name: str) -> str | None:
    """The latest cause for the stored OK reading, or None when none was refreshed since its edge."""
    try:
        data = read_json(_cause_path(home, name))
    except ValueError:
        return None
    return data.get("reason") if isinstance(data, dict) and isinstance(data.get("reason"), str) else None


def refresh(home, name: str, *, now: float) -> bool:
    """Advance the freshness stamp without recording a new value.

    Some observations are answers that carry no new value: the CI run for the newest
    commit has not started yet. The monitor is alive and read the world, so the signal
    must not age into a false UNKNOWN that wakes a resolver for a fault that is not
    there. The last recorded result still stands — a failure is never overwritten by a
    pending window — and a real result later replaces it as an edge.

    False when there is no reading to keep fresh: a never-observed signal still turns
    UNKNOWN on its registration grace, because nothing has been established yet.
    """
    _entry(home, name)
    if _load(home, name) is None:
        return False
    _touch_seen(home, name, now)
    return True


def beat(home, name: str) -> None:
    """Record that a producer completed a run, without changing the reading or its freshness stamp.

    Coverage reads ``NAME.ran`` as the cadence beat. A producer that ran on time and declared its
    input UNKNOWN leaves ``.seen`` untouched (a failure is not fresh evidence), so this beat is
    what keeps a live producer from being reported as a missed cadence.
    """
    _check_name(name)
    _entry(home, name)
    (Path(home) / "signals" / f"{name}.ran").touch()


def observe_unknown(home, name: str, *, now: float, reason: str, source: str) -> bool:
    """Record a failed observation as UNKNOWN now, so a stale GREEN is never left standing.

    Unlike ``observe`` this does not touch the ``.seen`` freshness stamp: a failure is not evidence
    that the input was fresh. True when it is an edge (json replaced).
    """
    _entry(home, name)
    current = _load(home, name)
    edge = not (current and current.get("state") == UNKNOWN and current.get("reason") == reason)
    if edge:
        _store(home, name, value=None, state=UNKNOWN, at=now, source=source, reason=reason)
    return edge


def retire(home, name: str, *, now: float, reason: str) -> list:
    """Remove a closed experiment's signal: its registration and its files, with a RETIRED edge in
    the history (the reason is kept there). Refuses an empty reason. Subscribers must be checked by
    the caller: a retired name is no longer readable, and its unit's failure hook must not depend on it.

    The files are the reading's own (``.json``, ``.seen``, ``.ran``, ``.detail``, ``.cause``) and the
    unit's ``.memory.json`` record: that is the memory floor the last run left under, not a reading,
    and nothing reads it once the unit is gone. Leaving it made a retired name still show files in
    ``ls SITE_HOME/signals/`` that no command accounts for (2026-12-12, gardener-weeds).

    Also removes the failure incident ``work/incidents/NAME.json`` when one exists: it belongs to the
    record, and a name registered again later must start a new incident (count 1, a fresh first_seen)
    instead of inheriting the retired one's history. It is archived under ``work/incidents/retired/``
    first, never deleted, so the original evidence survives.

    Returns the retired entry's subscribers. A subscribed name is watched by the generated wake
    ``.path`` unit of each subscriber, so retiring it leaves a dangling ``PathChanged`` line that
    doctor reports as drift until ``mishe sync`` regenerates the unit: a caller that has a sync
    should run it, and one that does not must tell the operator to.
    """
    text = nonblank(reason)
    if text is None:
        raise ValueError("retire needs a reason")
    _check_name(name)
    reg = _registry_for_write(home)
    if name not in reg:
        raise ValueError(f"signal {name!r} is not registered")
    subscribers = list(reg[name].get("subscribers", [])) if isinstance(reg[name], dict) else []
    _append_edge(home, {"name": name, "state": "RETIRED", "value": None, "reason": text,
                        "event": None, "at": float(now), "source": "retire", "rev": rev(home, name) + 1})
    del reg[name]
    write_json(_dir(home) / "registry.json", reg)
    for suffix in (".json", ".seen", ".ran", ".detail", ".cause", ".declared-unknown", ".memory.json"):
        (_dir(home) / f"{name}{suffix}").unlink(missing_ok=True)
    incident = Path(home) / "work" / "incidents" / f"{name}.json"
    if incident.exists():
        archived = incident.parent / "retired" / f"{name}.{int(now)}.json"
        archived.parent.mkdir(parents=True, exist_ok=True)
        os.replace(incident, archived)
    return subscribers


def _is_expired(seen: float, now: float, max_age: float) -> bool:
    return now - seen > max_age


DETAIL_REASON_MAX = 1200
"""Bound for an expiry reason quoted from the check's own detail (producers.REASON_MAX)."""


def _ran_at(home, name: str) -> float | None:
    try:
        return (_dir(home) / f"{name}.ran").stat().st_mtime_ns / 1e9
    except FileNotFoundError:
        return None


BEAT_DETAIL_SLOP_S = 5.0
"""Seconds of slack between a producer's ``.ran`` beat and the ``.detail`` it wrote.

The producer touches the beat and then replaces the detail, so the detail is normally a moment
newer; the slack covers their ordering and the clock resolution of the two writes.
"""


def _declared_unknown_reason(home, name: str, *, now: float, max_age: float) -> str | None:
    """The check's own cause when its producer ran within max_age but left ``.seen`` ageing.

    A declared-unknown exit is a live producer saying its input is stale or missing; it touches
    ``.ran`` and writes ``.detail``, never ``.seen``. When the last GREEN then expires, the plain
    "expired after ...s without observation" erases that neighbour reason and wakes a subscriber
    with text that reads as a dead producer (2026-12-12: audio-hint-livingroom, listener alive
    and dropping quiet segments, producer ran 30 s before the sweep). Quote the detail only while
    the beat is fresh: a stale beat is a producer that stopped, and the plain text is the truth.

    A fresh beat alone does not make the detail current: ``.ran`` is also touched by a producer
    step that does not write this signal's detail (the budget producer's routing re-observation),
    so a detail left by a removed check can outlive its producer. engine-routing, 2026-12-14: a
    Dec 3 line about a deleted check was stored as the 06:35Z UNKNOWN reading's reason. Only a
    detail written for this beat is quoted; an older one is residue, and the plain text is the
    truth.

    Nor does a current detail mean the run declared its input unknown: an ordinary GREEN run
    writes its detail and beat too. gpu-free, 2026-12-16: the guard tripped, its producer was
    skipped, the GREEN reading aged out, and the sweep quoted the last GREEN detail as the
    UNKNOWN reason. Only a beat carrying the ``.declared-unknown`` marker written by
    ``producers.run`` for an ``unknown_codes`` exit can supply the reason.
    """
    ran = _ran_at(home, name)
    if ran is None or now - ran > max_age or now - ran < 0:
        return None
    marker = _dir(home) / f"{name}.declared-unknown"
    try:
        marked = marker.stat().st_mtime
    except OSError:
        return None
    if marked + BEAT_DETAIL_SLOP_S < ran:
        return None
    detail = _dir(home) / f"{name}.detail"
    try:
        written = detail.stat().st_mtime
    except OSError:
        return None
    if written + BEAT_DETAIL_SLOP_S < ran:
        return None
    return detail_brief(detail, DETAIL_REASON_MAX) or None


def read(home, name: str, *, now: float) -> Signal:
    """The current reading. Missing, corrupt or expired input is UNKNOWN.

    An OK reading keeps whatever cause was recorded with its value: a value may itself name a
    failure (``doctor`` stores RED while the observation succeeded), and that cause is the only
    thing a subscriber woken by the edge has to act on once the transient has cleared.
    """
    max_age = _entry(home, name)["max_age"]
    data = _load(home, name)
    seen = _seen(home, name)
    if data is None or seen is None:
        return Signal(None, None, name, UNKNOWN, "no readable observation")
    if data.get("state") != OK:
        # An already-UNKNOWN reading keeps its edge reason on disk (numbers then freeze at the
        # edge: household-phones sat at 2026-12-12T06:46Z ages while its producer ran every 180s).
        # While the beat is fresh the check's own detail is the current cause; a stale beat means
        # the producer stopped, and the recorded reason is the truth.
        reason = (_declared_unknown_reason(home, name, now=now, max_age=max_age)
                  or data.get("reason") or "")
        return Signal(None, data.get("observed_at"), name, data.get("state") or UNKNOWN,
                      reason)
    if _is_expired(seen, now, max_age):
        reason = (_declared_unknown_reason(home, name, now=now, max_age=max_age)
                  or f"expired after {max_age:g}s (age {now - seen:.1f}s)")
        return Signal(None, seen, name, UNKNOWN, reason)
    cause = _cause(home, name)
    reason = cause if cause is not None else (data.get("reason") or "")
    event = data.get("event")
    return Signal(data.get("value"), seen, data.get("source") or name, OK, reason,
                  event if isinstance(event, str) and event else None)


def expire(home, *, now: float) -> list[str]:
    """Turn every expired OK signal UNKNOWN on disk (an edge), and a never-observed signal past its
    grace (registration + max_age) too, so a missing monitor wakes its subscribers once. Names changed.

    Also removes producer scratch captures older than ``SCRATCH_MAX_AGE_S`` (see
    :func:`_sweep_scratch`); their names go to the ``expire-scratch`` log line, not the return value,
    which stays the list of signals that changed.
    """
    changed = []
    reg = _registry_for_write(home)
    stamped = False
    for name, entry in sorted(reg.items()):
        if not isinstance(entry, dict):
            continue                                     # malformed: judged by signal-coverage, kept on disk
        if _never_observed(home, name):
            if entry.get("registered_at") is None:
                entry["registered_at"] = float(now)      # legacy entry: the grace starts at this sweep
                stamped = True
                continue
            if now >= _grace_deadline(home, name, entry):
                _store(home, name, value=None, state=UNKNOWN, at=now, source=name,
                       reason=f"never observed within {entry['max_age']:g}s of registration")
                changed.append(name)
            continue
        data = _load(home, name)
        seen = _seen(home, name)
        if data is None or seen is None or data.get("state") != OK:
            continue
        max_age = entry["max_age"]
        if _is_expired(seen, now, max_age):
            reason = (_declared_unknown_reason(home, name, now=now, max_age=max_age)
                      or f"expired after {max_age:g}s without observation")
            _store(home, name, value=None, state=UNKNOWN, at=now, source=data.get("source") or name,
                   reason=reason)
            changed.append(name)
    if stamped:
        write_json(_dir(home) / "registry.json", reg)
    removed = _sweep_scratch(home, now=now)
    if removed:
        print(f"mishe: expire-scratch: removed {len(removed)} orphaned detail scratch file(s)",
              file=sys.stderr)
    return changed


def _sweep_scratch(home, *, now: float) -> list[str]:
    """Remove producer scratch captures left behind by a run that died before its unlink.

    ``producers._run`` writes a check's stdout to ``NAME.<random>.detail.tmp`` and renames it onto
    ``NAME.detail``. A process killed between those steps (a unit timeout, a slice OOM kill) leaves
    the scratch file, and nothing read or removed it: SITE_HOME/signals held 393 such files from
    2026-12-04 to 2026-12-19 (the oldest 12 days). A live run's scratch is at most the longest
    producer run, so one older than a day has no writer; only the age decides, and the suffix is
    the producer's own, so no other file is matched.
    """
    removed = []
    cutoff = now - SCRATCH_MAX_AGE_S
    for path in _dir(home).glob("*.detail.tmp"):
        try:
            if path.stat().st_mtime <= cutoff:
                path.unlink()
                removed.append(path.name)
        except OSError:
            continue
    return removed


def next_expiry(home) -> float | None:
    """Earliest ``seen + max_age`` among signals still OK, or the grace deadline of a never-observed
    signal that has not yet turned UNKNOWN, or None."""
    due = []
    for name, entry in registry(home).items():
        data = _load(home, name)
        seen = _seen(home, name)
        if data and data.get("state") == OK and seen is not None:
            due.append(seen + entry["max_age"])
        elif _never_observed(home, name):
            deadline = _grace_deadline(home, name, entry)
            if deadline is not None:
                due.append(deadline)
    return min(due) if due else None

#!/usr/bin/env python3
"""Detector: the signal of signals — every registered signal has a live producer, a
subscriber and a response (Ilya DM #303234: a signal without a listener is silent).

Registry is generated, not curated: ``signals/registry.json`` (what the producer
machinery itself registered: max_age, subscribers, registered_at per signal) plus the
duties manifest for accounts coverage. One worst case per signal, judged only from
bytes on disk:

- unmeasured: registered, never observed (no reading and no .seen) past the store's
  own grace deadline ``registered_at + max_age`` — a missing or dead producer.
- stale: the freshness stamp (.seen) is older than max_age — a producer that missed
  its cadence (the store's expire sweep ages the reading to UNKNOWN; this is the
  coverage view of the same failure).
- unattended-red: a RED reading (failed-* unit signals included: their RED value is
  the reading) older than 15 min with no owner-role wake active since it turned
  (Ilya DM #303254: doctor RED stood 19:28-20:27 with no mind awake). Attendance is
  a wake-record fact, not a chat scan: an outcome is recorded by a role inside its
  wake, so any owner wake active past the turn covers both. Unreadable wake
  evidence is a reported note, never an accusation. The cause names the signal and
  its owner so the subscriber this verdict wakes (the resolver, and health through
  the duty's subscribers) can route it, and a RED a wake has seen since it turned
  is attended: it parks on the ordinary ignored bound instead.
- ignored: a RED or UNKNOWN reading unchanged for longer than ``max(2 * max_age,
  1800)`` — no wake, outcome or state change inside the bound. The age is measured
  from the turn of the RED/UNKNOWN run, not the newest re-observation, so a live
  producer that keeps declaring its input UNKNOWN cannot reset the bound. A lapsed
  known disposition is not counted ignored while its resolver's recheck is active,
  queued behind dispatch, or fenced by a live promotion hold inside the activation
  bound (the role stays owed for the next arm after release).
- unheard: a signal file on disk with no registry entry — nobody subscribes. Reported
  in the detail, never a RED cause by itself (legacy names age out as files).
- failing-producer: a failed ``mishe-producer-*`` user unit (systemctl --user
  evidence; an unreadable systemctl is reported, never assumed empty).
- self: the previous signal-coverage observation stamp older than its own max_age —
  this producer missed a cadence too, and the check names itself.

Exit 0 GREEN, 2 RED, 3 UNKNOWN (registry or manifest unreadable — coverage cannot be
judged, and a coverage check must not guess). Alerts only on RED or UNKNOWN: the duty
registers ``wake_on: "state"``, so GREEN coverage never wakes a subscriber.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SELF = "signal-coverage"
RESPONSE_MULT = 2     # a RED/UNKNOWN reading unanswered past 2 * max_age is ignored
RESPONSE_MIN = 1800   # ... but never judged quicker than half an hour
UNATTENDED_S = 900    # a RED older than this with no owner wake since it turned is unattended
QUEUE_WAIT_S = 1800   # mirrors units.WAKE_TIMEOUT: run_wake's lock_wait bound for a queued unit
HOLD_SPAN_BOUND_S = 2400   # mirrors release_promotion.ACTIVATION_HOLD_S when routes are unreadable
UNIT_PREFIX = "mishe"   # the plant's own unit prefix; _unit_prefix replaces it from plant.json
EVENT_MARK = "signal-event: "   # last detail line: producers.run reads it as the RED's event identity
RESERVED_FILES = ("registry.json",)   # non-signal json in signals/ besides *.memory.json
SIDE_FILE_SUFFIXES = (".memory.json", "-cursors.json")   # signal side files, never signals

# provider_budget.SIGNALS names the signal for each evaluated account; codex-a's
# signal is budget-codex, not a mechanical "budget-" prefix of the account id.
# Keep in step with that map; an unmapped account falls back to the prefix so a
# newly evaluated provider is still named as a dark lane until it is registered.
PROVIDER_SIGNALS = {"claude": "budget-claude", "codex-a": "budget-codex"}



def _read_json(path: Path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _seen_at(sigdir: Path, name: str) -> float | None:
    try:
        return (sigdir / f"{name}.seen").stat().st_mtime
    except OSError:
        return None


def _ran_at(sigdir: Path, name: str) -> float | None:
    """Cadence heartbeat: the producer's last completed run (written by producers.run)."""
    try:
        return (sigdir / f"{name}.ran").stat().st_mtime
    except OSError:
        return None


GATE_SKIP_MARK = "unmet condition check"


def _unit_prefix(home: Path) -> str:
    """This plant's unit-name prefix from its ``plant.json`` (``mishe`` for the main plant).

    Plants on one host share the user manager, each under its own prefix (tgft-, bssh-, ...).
    The failing-unit filter and the containment-skip lookup must name THIS plant's producer
    units: with a hardcoded ``mishe-`` a sibling judged the main plant's units and skipped its own.
    """
    data = _read_json(Path(home) / "plant.json")
    value = data.get("prefix") if isinstance(data, dict) else None
    return value if isinstance(value, str) and value else "mishe"


def _gate_skips(name: str, since: float, now: float, prefix: str = "mishe") -> int | None:
    """How many times the user unit <prefix>-producer-<name> was skipped by its containment
    condition (ConditionPathExists=!/var/lib/mishe-containment/tripped) in (since, now], from
    the user journal. None when the journal cannot be read: the caller then keeps the plain
    missed-cadence text.

    The journal is filtered by unit here, not scanned whole: on 2026-12-15 the unfiltered
    ``-o cat`` decode cost ~3 s per stale signal, and tgft's 91 stale signals overran the
    producer's 120 s timeout every run (tgft-producer-signal-coverage EngineTimeout)."""
    unit = f"{prefix}-producer-{name}.service"   # .service keeps 'devto' from matching 'devto-article-duplication'
    try:
        r = subprocess.run(["journalctl", "--user", "--no-pager", "-o", "cat",
                            "--since", f"@{int(since)}", "--until", f"@{int(now) + 1}",
                            "-u", unit],
                           capture_output=True, text=True, errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:
        return None
    return sum(1 for line in r.stdout.splitlines() if GATE_SKIP_MARK in line)


def _duty_names(repo: Path) -> set:
    """Producer duty names from ``duties.json``; empty when unreadable.

    Used only to recognise a signal reading's ``source`` as a real duty so a
    signal whose name differs from its producer (``text-around-us-delivery``
    from duty ``text-around-us-digest``, ``budget-free`` from ``fleet-budget``)
    can still be attributed to its containment-gate skips."""
    try:
        data = json.loads((repo / "duties.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    duties = data.get("duties") if isinstance(data, dict) else None
    if not isinstance(duties, list):
        return set()
    return {row["name"] for row in duties
            if isinstance(row, dict) and isinstance(row.get("name"), str)}


def _gate_skips_for(units: list, since: float, now: float, prefix: str = "mishe"):
    """Sum containment-gate skips across candidate producer names; None if unreadable."""
    total = 0
    for unit in dict.fromkeys(units):
        count = _gate_skips(unit, since, now, prefix)
        if count is None:
            return None
        total += count
    return total


def _failing_units(now: float, prefix: str = "mishe") -> tuple[list[str], str | None]:
    """Failed <prefix>-producer-* user units, or (names, note) when systemctl cannot answer."""
    binary = os.environ.get("MISHE_SYSTEMCTL_BIN", "systemctl")
    unit_prefix = f"{prefix}-producer-"
    try:
        proc = subprocess.run([binary, "--user", "--failed", "--plain", "--no-legend",
                                "--no-pager"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"unit state unmeasured: {exc}"
    if proc.returncode != 0:
        return [], "unit state unmeasured: systemctl exit " + str(proc.returncode)
    names = [line.split()[0] for line in proc.stdout.splitlines()
             if line.strip().startswith(unit_prefix)]
    return names, None


def _accounts_unmeasured(home: Path, repo: Path) -> tuple[list[str], str | None]:
    """Budget accounts with no duty that names them (covers/name text scan of the
    manifest — the only deterministic mapping there is; absent files are a note, not a
    verdict, because accounts coverage rides on files another duty owns)."""
    budget = _read_json(home / "engine" / "budget.json")
    manifest = (repo / "duties.json")
    try:
        text = manifest.read_text(encoding="utf-8")
    except OSError as exc:
        return [], f"duties.json unreadable: {exc}"
    if not isinstance(budget, dict) or not isinstance(budget.get("accounts"), dict):
        return [], "engine/budget.json unmeasured (owner: budget duties)"
    return sorted(a for a in budget["accounts"] if a not in text), None

def _dark_provider_verdicts(home: Path, registry: dict, now: float, repo: Path):
    """RED provider forecasts with no registered signal to carry them (codex-a, 2026-11-20).

    provider_budget writes every account's verdict to provider-budget-latest.json
    and observes budget-claude directly. The separate budget-codex duty checks
    spent windows. Its signal can be GREEN while the publisher forecasts exhaustion.
    The publisher rewrites the record every budget tick. An old record is a note,
    not a fresh finding.
    An active disposition is named in the cause so a waking mind sees the owner and
    recheck already recorded instead of a stale "disposition it" instruction; this
    only adds information — the verdict stays RED and the detector is not narrowed.
    """
    path = home / "operator" / "autonomy-repair-20261106" / "provider-budget-latest.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        age = now - path.stat().st_mtime
    except (OSError, ValueError):
        return [], "provider verdicts unmeasured (publisher record absent or unreadable)", []
    if age > 3600:
        return [], f"provider verdicts unmeasured (publisher record {age / 3600:.1f} h old)", []
    accounts = record.get("accounts") if isinstance(record, dict) else None
    if not isinstance(accounts, dict):
        return [], "provider verdicts unmeasured (publisher record has no accounts)", []
    causes, identities, summary = [], [], []
    for account, result in sorted(accounts.items()):
        name = PROVIDER_SIGNALS.get(account, f"budget-{account}")
        state = result.get("state") if isinstance(result, dict) else None
        if name in registry:
            signal_note = f"signal {name}"
            if account == "codex-a":
                signal_note = f"publisher includes burn forecasts, {name} checks spent windows"
            summary.append(f"{account}={state} ({signal_note})")
            continue
        summary.append(f"{account}={state} (NO signal {name})")
        if state == "RED":
            reason = result.get("reason") if isinstance(result, dict) else ""
            cause = (f"dark-provider-verdict: {account} RED — {reason}; "
                     f"no registered signal {name} to wake a subscriber")
            answer = _dispositioned(home, repo, name, now)
            if answer is not None:
                due = datetime.fromtimestamp(answer["recheck_at"], timezone.utc)
                cause += (f"; dispositioned {answer.get('kind')} by {answer.get('owner')} "
                          f"until {due:%d %b %H:%MZ} — RED is intended visibility")
            else:
                cause += " (register it with a reoffer and an owner, or disposition the known forecast)"
            causes.append(cause)
            identities.append(f"dark-provider:{account}")
    return causes, "provider-verdicts: " + "; ".join(summary), identities

def _wake_intervals(wakes: Path, owners) -> dict[str, list[tuple[float, float]]] | None:
    """``[start, end]`` per wake in ``wakes/``, for ``owners`` roles, or None when unreadable.

    The wake key in a file name carries the start (``wake-<role>-<ns>.``); the end is
    the yield time, falling back to the last output of a wake still running or cut
    without a yield. A wake silent for the whole window is indistinguishable from a
    dead one from disk bytes, and the next observation clears the difference once
    the live wake writes again.

    An empty ``owners`` (an ownerless signal) keeps every role: nobody was named, so
    any wake is the attention ``_attended`` looks for.
    """
    if not wakes.is_dir():
        return None
    try:
        entries = os.scandir(wakes)
    except OSError:
        return None
    owners = set(owners)
    out: dict[str, list[tuple[float, float]]] = {}
    with entries:
        for entry in entries:
            name = entry.name
            if not (name.startswith("wake-") and name.endswith(".prompt.md")):
                continue
            stem = name[len("wake-"):-len(".prompt.md")]
            role, sep, digits = stem.rpartition("-")
            if not sep or not digits.isdigit() or (owners and role not in owners):
                continue
            start = float(digits)
            if start > 4e10:
                start /= 1e9
            end = start
            for suffix in (".yield.json", ".prompt.out.jsonl", ".prompt.out.json"):
                try:
                    end = (wakes / f"wake-{role}-{digits}{suffix}").stat().st_mtime
                    break
                except OSError:
                    continue
            out.setdefault(role, []).append((start, end))
    return out

def _attended(intervals: dict[str, list[tuple[float, float]]] | None,
              owners, turn: float) -> bool | None:
    """True when a wake was active at or after ``turn``; None when unmeasured.

    A wake whose end reached the turn either started inside the window or ran across
    its start, so one comparison decides it. Outcomes need no separate evidence: a role
    records an outcome inside its wake, so wake activity covers both clauses at once.

    An empty ``owners`` means the signal has no subscriber: nobody was named to answer
    it, so ANY wake counts as attention. Judging it by its (empty) owner list said
    "unattended" forever while minds were awake (bssh budget probes, 2026-12-14).
    """
    if intervals is None:
        return None
    roles = set(owners) or set(intervals)
    return any(end >= turn for role in roles for _, end in intervals.get(role, ()))


def _lock_taken(path: Path, mode: int):
    """Whether another open file description holds ``path`` (flock probe), or None if unreadable."""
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
    """Name the live dispatch holder a started-but-unbegun owner wake waits behind, or None.

    Mirrors overdue-intention._dispatch_holder: a running wake holds its role lock
    exclusively and a slot lock exclusively; a delivery holds the quiet lock exclusively.
    """
    import fcntl
    dispatch = Path(home) / "dispatch"
    if not dispatch.is_dir():
        return None
    try:
        role_locks = sorted(dispatch.glob(".dispatch.run-*"))
    except OSError:
        role_locks = []
    for path in role_locks:
        role = path.name[len(".dispatch.run-"):]
        if role and _lock_taken(path, fcntl.LOCK_SH):
            return f"running wake {role}"
    try:
        slots = sorted(dispatch.glob(".dispatch.slot-*"))
    except OSError:
        slots = []
    if any(_lock_taken(path, fcntl.LOCK_EX) for path in slots):
        return "the dispatch lock (holder role unknown)"
    quiet = dispatch / ".dispatch.lock"
    if quiet.exists() and _lock_taken(quiet, fcntl.LOCK_EX):
        return "the dispatch lock (holder role unknown)"
    return None


def _live_wake_units(roles, prefix: str) -> set[str] | None:
    """Roles whose ``<prefix>-wake@<role>.service`` unit is still alive, or None if unmeasured.

    ``record_wake_start`` writes the start ledger before a unit waits for the dispatch slot,
    so a unit that died, timed out or failed afterwards leaves a ledger row with no live
    process. Only systemd's ActiveState proof counts; an unreadable or empty probe is
    unmeasured and returns None so the reading fails closed to unattended.
    """
    units = {f"{prefix}-wake@{role}.service": role for role in roles}
    if not units:
        return set()
    binary = os.environ.get("MISHE_SYSTEMCTL_BIN", "systemctl")
    try:
        proc = subprocess.run(
            [binary, "--user", "show", *sorted(units), "-p", "Id", "-p", "ActiveState"],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    live = set()
    seen = False
    for block in proc.stdout.strip().split("\n\n"):
        fields = {}
        for line in block.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key.strip()] = value.strip()
        unit = fields.get("Id")
        if not unit:
            continue
        seen = True
        role = units.get(unit)
        if role and fields.get("ActiveState") in ("active", "activating", "reloading"):
            live.add(role)
    if not seen:
        return None
    return live


def _queued_owner_wake(home: Path, owners, turn: float, now: float):
    """Describe an owner wake unit queued behind a live dispatch holder, or None.

    A wake unit writes its ``wake-start-ledger.json`` entry before waiting for the dispatch
    slot; its prompt file appears only once work begins. An owner unit started at/after the
    RED turn behind a live dispatch holder (and not skipped at/after that start) is already
    scheduled: normal dispatch contention is not an unattended reading. Without a live
    holder, after a skip, once the start has waited longer than the wake's lock-wait bound,
    or when the unit is no longer alive (unmeasured unit state included), the start explains
    nothing and the reading stays unattended.
    """
    starts = _read_json(Path(home) / "wake-start-ledger.json")
    if not isinstance(starts, dict):
        return None
    skip_path = Path(home) / "wake-skip-ledger.json"
    skips = _read_json(skip_path) if skip_path.exists() else {}
    if not isinstance(skips, dict):
        return None
    roles = set(owners)
    queued = []
    for role, start in starts.items():
        if roles and role not in roles:
            continue
        if isinstance(start, bool) or not isinstance(start, (int, float)):
            continue
        if start < turn or start > now or now - start > QUEUE_WAIT_S:
            continue
        skipped = skips.get(role)
        if isinstance(skipped, bool):
            return None
        if isinstance(skipped, (int, float)) and skipped >= start:
            continue
        queued.append(role)
    if not queued:
        return None
    holder = _dispatch_holder(home)
    if holder is None:
        return None
    live = _live_wake_units(queued, _unit_prefix(Path(home)))
    if not live:
        return None
    queued = sorted(role for role in queued if role in live)
    if not queued:
        return None
    return f"wake unit started for {', '.join(queued)} is queued behind {holder}"


def _resolver_wake_active(home: Path, owner: str, since: float, now: float) -> bool:
    """True when ``owner``'s wake unit is live and a wake started at/after ``since``.

    A lapsed known disposition whose resolver is mid-wake is being rechecked, not ignored:
    on 2026-12-20 health's 09:14Z wake renewed the 09:08Z-lapsed dispositions at 09:16:18Z,
    46 s after signal-coverage flagged them and woke steward for the race. Only systemd's
    live ActiveState plus a wake file started after the deadline proves it; an unmeasured
    probe returns False so a dead or unreadable resolver still raises the finding.
    """
    live = _live_wake_units([owner], _unit_prefix(Path(home)))
    if not live or owner not in live:
        return False
    intervals = _wake_intervals(Path(home) / "wakes", [owner])
    if intervals is None:
        return False
    return any(since <= start <= now for start, _end in intervals.get(owner, ()))


def _turn_at(sigdir: Path, name: str, observed_at: float) -> float:
    """When the current reading turned: the newest edge of ``name`` at or before it.

    The comparison lives in ``signal_store.turn_at`` so coverage and yield settlement
    cannot drift: an UNKNOWN edge does not end the incident it followed (household-phones
    and budget-codex, 2026-12-09), and settlement once compared against the raw edge and
    so missed a valid answer's recheck. Unreadable history falls back to the reading
    itself: the stricter comparison.
    """
    try:
        src = str(Path(__file__).resolve().parents[1] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import signal_store
        return signal_store.turn_at(Path(sigdir).parent, name, observed_at, sigdir=Path(sigdir))
    except Exception:  # noqa: BLE001 - no history is the stricter answer, never a mute
        return observed_at


def _dispositioned(home: Path, repo: Path, name: str, now: float, observed_at=None,
                   sigdir: Path | None = None):
    """An unexpired answer for the current reading of ``name``, else None.

    A signal-wide answer must not predate the reading it claims to answer: a later
    event under the same RED is a new incident. A role intentionally
    absent (operator-parked, ``parked:<name>``) answers for its own signal too: its UNKNOWN is
    by design, not an ignored reading (audio-hint-livingroom, DM #300947). An unreadable
    store is None (the finding stays visible), never an implicit mute."""
    try:
        import sys
        src = str(Path(repo) / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import dispositions
        answer = dispositions.active(Path(home), name, now=now)
        if answer is not None and observed_at is not None and sigdir is not None:
            observed_at = _turn_at(Path(sigdir), name, observed_at)
        if answer is not None and (observed_at is None or answer["created"] >= observed_at):
            return answer
        parked = dispositions.active(Path(home), "parked:" + name, now=now)
        return parked if parked and parked.get("kind") == "parked" else None
    except Exception:  # noqa: BLE001 - a broken store must not hide a finding
        return None


def _verdict_covered(home: Path, name: str, reading, owners, now: float):
    """The active verdict-coverage known answer that already damps this RED, else None.

    ``owed.verdict_covered_record`` is the shared comparison so signal-coverage and
    silent-sources use the same owner last-owed anchor and verdict word.
    """
    try:
        src = str(Path(__file__).resolve().parents[1] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import owed
        return owed.verdict_covered_record(Path(home), name, reading, owners, now=now)
    except Exception:  # noqa: BLE001 - an unreadable answer must not mute a finding
        return None


def _inactive_known_disposition(home: Path, repo: Path, name: str, now: float, turn):
    """A known disposition for ``name`` that cannot answer the current reading.

    ``active()`` deliberately returns None once the recheck is due, so the ignored
    cause cannot say who owed the answer or when it lapsed. Reading the record back
    from the listing keeps the finding actionable: a resolver and a deadline, not
    just an age. ``turn`` is the incident turn (not its newest re-observation): an
    unexpired answer created before a newer RED turn cannot answer it. A broken
    store still returns None; it never mutes the finding.
    """
    try:
        src = str(Path(repo) / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import dispositions
        for row in dispositions.listing(Path(home), now=now):
            if (row.get("key") == name and row.get("kind") == "known"
                    and (row.get("expired") is True or row["created"] < turn)):
                return row
    except Exception:  # noqa: BLE001 - a broken store must not hide a finding
        pass
    return None


def _miskeyed_signal_records(home: Path, repo: Path, name: str, now: float) -> list[str]:
    """Unexpired disposition keys under ``name:<suffix>``: exact finding answers, not this
    signal's answer (readers look up the bare name). Named in the cause so the resolver sees
    the shadow record instead of only 'no disposition' (2026-12-25 wake-waste:iceman-429)."""
    try:
        src = str(Path(repo) / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import dispositions
        prefix = name + ":"
        return sorted(
            str(row.get("key")) for row in dispositions.listing(Path(home), now=now)
            if row.get("expired") is not True
            and isinstance(row.get("key"), str)
            and row["key"][:len(prefix)] == prefix
        )
    except Exception:  # noqa: BLE001 - a broken store must not forge a mis-key finding
        return []


def _hold_spanning_deadline(home: Path, deadline: float) -> str | None:
    """Describe a current hold whose file predates the disposition deadline.

    This is supporting context only: a hold can suppress wake starts, but does not
    prove why a particular resolver did not answer. The mtime lets us avoid blaming
    a hold that began after the lapse. Decode hold text only at its literal boundary.
    """
    hold = Path(home) / "hold"
    try:
        stat = hold.stat()
        if stat.st_mtime > deadline:
            return None
        text = hold.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return "a current hold predates the recheck deadline; resolver wakes may be suppressed"
    try:
        src = str(Path(__file__).resolve().parents[1] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import hold_text
        pid = hold_text.owner_pid(text)
        if hold_text.is_promotion_hold(text):
            suffix = f" (writer pid {pid})" if pid is not None else ""
            return (f"promotion hold{suffix} predates the recheck deadline; "
                    "resolver wakes may be suppressed")
        if pid is not None:
            return (f"hold (writer pid {pid}) predates the recheck deadline; "
                    "resolver wakes may be suppressed")
    except Exception:  # noqa: BLE001 - malformed hold context must not hide the coverage finding
        pass
    return "current hold predates the recheck deadline; resolver wakes may be suppressed"


def _hold_writer_alive(pid) -> bool:
    """Whether a hold's writer pid is still running; an unnamed writer is treated as live."""
    if pid is None:
        return True
    if not isinstance(pid, int) or pid <= 0:
        return False
    return Path(f"/proc/{pid}").exists()


def _recheck_fenced_by_promotion_hold(home: Path, entry, deadline: float, now: float):
    """Describe a live promotion hold that fences the resolver's due recheck, or None.

    ``wake._start`` returns "held" and requests no unit while a promotion hold is active,
    leaving the role owed: the next arm retries after release, the same situation as a
    wake queued behind the dispatch holder. A lapsed known disposition whose resolver is
    fenced that way is held, not ignored (2026-12-23: household-*, disk-budget,
    boot-admission and others lapsed inside routine promotions and woke health for a hold
    that released minutes later). Fail closed: only a servable recheck, a promotion hold
    that started before the deadline, a live or unnamed writer, and a hold age within the
    activation hold bound defer; any other hold leaves the lapse RED.
    """
    if not _recheck_servable(entry):
        return None
    hold = Path(home) / "hold"
    try:
        stat = hold.stat()
    except OSError:
        return None
    if stat.st_mtime > deadline:
        return None
    try:
        text = hold.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    try:
        src = str(Path(__file__).resolve().parents[1] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import hold_text, release_promotion
        if not hold_text.is_promotion_hold(text):
            return None
        if not _hold_writer_alive(hold_text.owner_pid(text)):
            return None
        try:
            bound = release_promotion.activation_hold_s(Path(home))
        except Exception:  # noqa: BLE001 - fall back to the documented default bound
            bound = float(HOLD_SPAN_BOUND_S)
    except Exception:  # noqa: BLE001 - an unreadable hold never defers a lapse
        return None
    if not isinstance(bound, (int, float)) or bound <= 0:
        return None
    age = now - stat.st_mtime
    if age > bound:
        return None
    return (f"promotion hold active {age / 60:.0f} min, within the "
            f"{bound / 60:.0f} min activation bound")


def _recheck_servable(entry) -> bool:
    """Can ``yielding.settle`` arm this signal's known-disposition recheck wake?

    settle arms ``disposition-<name>`` only for a signal registered with a reoffer and
    at least one subscriber role (yielding.py:220). Without either, a valid disposition's
    ``recheck_at`` never becomes an intention: the acceptance lapses unserved while this
    check still reports the finding as answered. Observed on budget-claude 2026-11-20.
    """
    if not isinstance(entry, dict) or "reoffer" not in entry:
        return False
    return any(isinstance(role, str) and role for role in entry.get("subscribers", ()))


def _expired_healthy_dispositions(home: Path, sigdir: Path, registry: dict, now: float):
    """List expired known answers whose registered signal is currently healthy.

    This is a hygiene measurement, not a verdict: an expired answer must never hide
    a RED/UNKNOWN finding, and an unreadable or absent reading is not healthy.
    Unregistered records (for example release-review history) are outside this
    signal-specific count.
    """
    try:
        import sys
        src = str(Path(__file__).resolve().parents[1] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        if not (Path(home) / "dispositions").is_dir():
            return None, [], 0  # no dispositions directory: zero records, not unreadable
        from mishe_tauftauf import dispositions
        rows = dispositions.listing(Path(home), now=now)
    except Exception:  # noqa: BLE001 - preserve coverage verdict when the metric is unavailable
        return None, [], 1
    matching = []
    unreadable = 0
    for row in rows:
        if row.get("state") == "unreadable":
            unreadable += 1
            continue
        if row.get("kind") != "known" or row.get("expired") is not True:
            continue
        name = row.get("key")
        if not isinstance(name, str) or name not in registry:
            continue
        entry = registry[name]
        max_age = entry.get("max_age") if isinstance(entry, dict) else None
        seen = _seen_at(sigdir, name)
        if (not isinstance(max_age, (int, float)) or max_age <= 0
                or seen is None or now - seen > max_age):
            continue
        reading = _read_json(sigdir / f"{name}.json")
        if not isinstance(reading, dict):
            continue
        if reading.get("value") in ("GREEN", "VERIFIED"):
            matching.append(name)
    return len(matching), sorted(matching), unreadable


def _held_by_unfunded_decision(repo: Path, home: Path, now: float) -> bool:
    """True when the repo-change producer's own funding hold is the reason its reading is stale.

    Reuses repo_change_signal.decision_rung_unfunded, the producer's predicate, so the two cannot
    disagree. Any import or read failure returns False: the stale reading then stays RED."""
    src = str(Path(repo) / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    try:
        from mishe_tauftauf.repo_change_signal import decision_rung_unfunded
        return bool(decision_rung_unfunded(Path(home), now=now))
    except Exception:
        return False


def run(home: Path, now: float, *, repo: Path | None = None,
        sigdir: Path | None = None) -> tuple[int, dict]:
    repo = repo or Path(__file__).resolve().parent.parent
    sigdir = sigdir or Path(home) / "signals"
    prefix = _unit_prefix(Path(home))
    duty_names = _duty_names(Path(repo))
    registry = _read_json(sigdir / "registry.json")
    if not isinstance(registry, dict) or not registry:
        cause = "signals/registry.json unreadable: coverage cannot be judged"
        return UNKNOWN, {"verdict": "UNKNOWN", "cause": cause, "causes": [], "detail": cause}
    # A registration that is not an object cannot be judged: skipping it would let the rest publish GREEN.
    malformed = sorted(str(name) for name, entry in registry.items() if not isinstance(entry, dict))
    if malformed:
        cause = f"signals/registry.json entries are not objects: {', '.join(malformed)}; coverage cannot judge them"
        return UNKNOWN, {"verdict": "UNKNOWN", "cause": cause, "causes": [], "detail": cause}
    causes: list[str] = []
    identities: list[str] = []   # stable keys of the causes, no ages: see _event_digest
    counts = {"registered": len(registry), "ok": 0, "unmeasured": 0, "stale": 0,
              "ignored": 0, "unattended": 0, "unheard": 0, "unserveable": 0,
              "failing_units": [], "notes": []}
    detail_lines: list[str] = []
    wake_cache: dict[frozenset, dict | None] = {}
    resolver_wakes: dict = {}

    for name, entry in sorted(registry.items()):
        if not isinstance(entry, dict):
            continue
        max_age = entry.get("max_age")
        if not isinstance(max_age, (int, float)) or max_age <= 0:
            counts["notes"].append(f"{name}: registry entry without max_age")
            continue
        reading = _read_json(sigdir / f"{name}.json")
        seen = _seen_at(sigdir, name)
        if reading is None and seen is None:
            registered_at = entry.get("registered_at")
            if isinstance(registered_at, (int, float)) and now > registered_at + max_age:
                counts["unmeasured"] += 1
                causes.append(f"unmeasured: {name} registered but never observed "
                              f"({(now - registered_at) / 3600:.1f} h since registration)")
                identities.append(f"unmeasured:{name}")
            else:
                counts["notes"].append(f"{name}: never observed, inside grace")
            continue
        # Producer cadence: the last completed run or the last observation, whichever is later.
        # An UNKNOWN-declared run is a producer that ran on time; its input is judged below.
        beat = max((t for t in (seen, _ran_at(sigdir, name)) if t is not None), default=None)
        if beat is not None and now - beat > max_age:
            observed_at = reading.get("observed_at") if isinstance(reading, dict) else None
            answer = _dispositioned(home, repo, name, now, observed_at, sigdir)
            if answer is not None:
                # A resolver's recorded answer covers a stale producer too, not only an
                # ignored reading: event-driven signals have no cadence of their own, and
                # silence ages their stamp by design. It still expires.
                counts["notes"].append(f"{name}: stale dispositioned "
                                       f"{answer.get('kind')} by {answer.get('owner')}")
                if answer.get("kind") == "known" and not _recheck_servable(entry):
                    counts["unserveable"] += 1
                    causes.append(f"unserveable-disposition: {name} known disposition "
                                  f"by {answer.get('owner')} has recheck_at "
                                  f"{answer['recheck_at']:.0f} but no recheck wake — "
                                  f"registration needs a reoffer and a subscriber "
                                  f"(yielding.py:220)")
                    identities.append(f"unserveable:{name}:{answer.get('owner')}")
                continue
            if name == "repo-change-system1" and _held_by_unfunded_decision(repo, home, now):
                # The producer runs and deliberately holds this reading while the RouterAI decision
                # rung is unfunded (repo_change_signal.observe_system1). Not a missed cadence; it
                # resumes on the first funded reading. Fresh budget evidence only, so a broken budget
                # producer keeps this RED.
                counts["ok"] += 1
                counts["notes"].append(f"{name}: held by design, RouterAI decision rung unfunded "
                                       "(fresh budget reading below minimum); producer runs, reading held")
                continue
            counts["stale"] += 1
            units = [name]
            source = reading.get("source") if isinstance(reading, dict) else None
            if isinstance(source, str) and source in duty_names and source != name:
                # The signal is emitted by a differently-named duty; its producer unit is
                # the duty's, so look there for containment-gate skips too.
                units.append(source)
            skips = _gate_skips_for(units, beat, now, prefix)
            if skips:
                # A containment-gate skip is the trip's evidence, not a producer that forgot its
                # cadence: still RED (the reading is not fresh), but the cause says which it is.
                why = (f"{skips} run(s) skipped by the containment condition in that gap "
                       "(a trip, not a dead producer; RED until a run refreshes the reading — "
                       "a non-skipped run outside a windowed producer's publish window may exit "
                       "without observing)")
            elif skips is None:
                why = "producer missed cadence (journal unreadable, skips unknown)"
            else:
                why = "producer missed cadence"
            causes.append(f"stale: {name} freshness stamp {(now - beat) / 60:.0f} min old "
                          f"(max_age {max_age / 60:.0f} min) — {why}")
            identities.append(f"stale:{name}")
            continue
        if name == SELF:
            # This run recomputes its own verdict; its previous RED is judged by the
            # self stamp below, never answered as an ignored reading (that locked RED).
            counts["ok"] += 1
            continue
        value = reading.get("value") if isinstance(reading, dict) else None
        state = reading.get("state") if isinstance(reading, dict) else None
        observed_at = reading.get("observed_at") if isinstance(reading, dict) else None
        if (value in ("RED", "UNKNOWN") or state not in (None, "OK")) and \
                isinstance(observed_at, (int, float)):
            # A wake_on=note signal's RED verdict is an observation, not a fault owed a
            # response: it never wakes its subscriber, so judging it unattended/ignored
            # would wake that subscriber through this check instead. A not-OK/UNKNOWN
            # reading is still a fault and is judged below.
            if entry.get("wake_on") == "note" and value == "RED" and state == "OK":
                counts["notes"].append(f"{name}: RED observation recorded with wake_on=note")
                continue
            # Only a state word (RED/UNKNOWN) or a failed observation is owed a
            # response; a drifting reading (footprint, VERIFIED, samples=…) is
            # healthy data, not an alert, whatever its text says.
            bound = max(RESPONSE_MULT * max_age, RESPONSE_MIN)
            owners = [o for o in entry.get("subscribers", []) if isinstance(o, str)]
            # An incident turns when the RED/UNKNOWN run opened, not on every fresh
            # re-observation: a live producer that keeps declaring its input UNKNOWN
            # refreshes observed_at and edges, but must not reset the ignored bound.
            turn = _turn_at(sigdir, name, observed_at)
            if value == "RED" and now - turn > UNATTENDED_S:
                # Ilya DM #303254: a RED nobody's wake has crossed since it turned is
                # unattended, whatever its age — the parked/ignored bound below is for
                # REDs a subscriber has already had the chance to see. Attendance is
                # measured from the incident's turn (turn_at), not the newest RED edge:
                # an UNKNOWN gap inside one RED run keeps the first RED, and a wake
                # across that turn attends the whole incident (household-phones /
                # budget-codex, 2026-12-09; same comparison _dispositioned uses).
                key = frozenset(owners)
                if key not in wake_cache:
                    wake_cache[key] = _wake_intervals(Path(home) / "wakes", owners)
                attended = _attended(wake_cache[key], owners, turn)
                if attended is None:
                    counts["notes"].append(f"{name}: wake evidence unmeasured, "
                                           "attendance unknown")
                elif not attended:
                    covered = _verdict_covered(home, name, reading, owners, now)
                    if covered is not None:
                        counts["notes"].append(
                            f"{name}: {value or state} dispositioned known by "
                            f"{covered.get('owner')} (verdict coverage)")
                        continue
                    queued = _queued_owner_wake(Path(home), owners, turn, now)
                    if queued:
                        counts["notes"].append(f"{name}: {value or state} pending — {queued}")
                        continue
                    counts["unattended"] += 1
                    named = ", ".join(owners) or "health"
                    causes.append(f"unattended-red: {name} RED "
                                  f"{(now - turn) / 60:.0f} min with no wake of "
                                  f"owner {named} since it turned — wake {named} now")
                    identities.append(f"unattended-red:{name}")
                    continue
            if now - turn > bound:
                answer = _dispositioned(home, repo, name, now, turn)
                if answer is not None:
                    # The resolver's unexpired answer (SITE/dispositions) is the read-back
                    # the disposition store exists for; an expired one returns the finding.
                    counts["notes"].append(f"{name}: {value or state} dispositioned "
                                           f"{answer.get('kind')} by {answer.get('owner')}")
                    if answer.get("kind") == "known" and not _recheck_servable(entry):
                        counts["unserveable"] += 1
                        causes.append(f"unserveable-disposition: {name} known disposition "
                                      f"by {answer.get('owner')} has recheck_at "
                                      f"{answer['recheck_at']:.0f} but no recheck wake — "
                                      f"registration needs a reoffer and a subscriber "
                                      f"(yielding.py:220)")
                        identities.append(f"unserveable:{name}:{answer.get('owner')}")
                    continue
                covered = _verdict_covered(home, name, reading, owners, now)
                if covered is not None:
                    # A coverage=verdict answer covers the whole verdict, including a
                    # same-word RED turn that came after the answer was recorded.
                    counts["notes"].append(
                        f"{name}: {value or state} dispositioned known by "
                        f"{covered.get('owner')} (verdict coverage)")
                    continue
                inactive = _inactive_known_disposition(home, repo, name, now, turn)
                if (inactive is not None and inactive.get("expired") is True
                        and isinstance(inactive.get("recheck_at"), (int, float))
                        and isinstance(inactive.get("owner"), str) and inactive["owner"]):
                    owner = inactive["owner"]
                    lapse = datetime.fromtimestamp(inactive["recheck_at"], timezone.utc)
                    if _resolver_wake_active(Path(home), owner, inactive["recheck_at"], now):
                        counts["notes"].append(
                            f"{name}: {value or state} recheck in progress — resolver "
                            f"{owner} wake started after the {lapse:%H:%MZ} lapse is still running")
                        continue
                    queued = _queued_owner_wake(Path(home), [owner], inactive["recheck_at"], now)
                    if queued:
                        # The resolver's recheck unit started in time to answer the lapse and
                        # is only waiting for the serial dispatch slot; the same bounds as the
                        # unattended branch apply (live unit, no skip, within the lock-wait
                        # bound, live holder), so a dead or stalled start still reads ignored.
                        counts["notes"].append(
                            f"{name}: {value or state} recheck queued — {queued} for the "
                            f"{lapse:%H:%MZ} lapse; not counted as ignored")
                        continue
                    held = _recheck_fenced_by_promotion_hold(
                        Path(home), entry, inactive["recheck_at"], now)
                    if held:
                        # A promotion hold fences every wake start until it releases; the
                        # resolver's recheck stays owed and the next arm starts it. Counted
                        # as held, not ignored, under the same fail-closed bounds.
                        counts["notes"].append(
                            f"{name}: {value or state} recheck held — resolver {owner} "
                            f"fenced by {held} since the {lapse:%H:%MZ} lapse; "
                            f"not counted as ignored")
                        continue
                counts["ignored"] += 1
                cause = (f"ignored: {name} reading {value or state} unchanged "
                         f"{(now - turn) / 3600:.1f} h > bound {bound / 3600:.1f} h")
                identity = f"ignored:{name}"
                if inactive is not None and isinstance(inactive.get("recheck_at"), (int, float)):
                    due = datetime.fromtimestamp(inactive["recheck_at"], timezone.utc)
                    if inactive.get("expired") is True:
                        hold_context = _hold_spanning_deadline(home, inactive["recheck_at"])
                        if hold_context:
                            cause += (f"; known disposition by {inactive.get('owner')} lapsed "
                                      f"{due:%H:%M:%SZ}; {hold_context}; recheck after release")
                        else:
                            cause += (f"; known disposition by {inactive.get('owner')} lapsed "
                                      f"{due:%H:%M:%SZ} — recheck that resolver")
                        identity += f":lapsed:{inactive.get('owner')}:{inactive['recheck_at']:.0f}"
                        owner = inactive.get("owner")
                        if isinstance(owner, str) and owner:
                            if owner not in resolver_wakes:
                                resolver_wakes[owner] = _wake_intervals(Path(home) / "wakes", [owner])
                            # A wake after the deadline proves only that the resolver ran, not
                            # that it answered: the record is still expired, or this branch is
                            # not taken. Say exactly that, so the clause is not read as a
                            # recheck. Health woke at 01:19Z after the boot-admission lapse and
                            # renewed nothing; "wake seen since the lapse" read as covered.
                            attended = _attended(resolver_wakes[owner], [owner], inactive["recheck_at"])
                            if attended:
                                cause += (f"; resolver {owner} woken since, answer not renewed "
                                          f"({name} is still unread)")
                            elif attended is False:
                                # A started-but-unbegun unit writes no wake file yet: on
                                # 2026-12-20 health's runner waited 22 min for a dispatch slot
                                # while this said "not woken since the lapse". Say queued.
                                queued = _queued_owner_wake(Path(home), [owner],
                                                            inactive["recheck_at"], now)
                                cause += (f"; {queued}" if queued else
                                          f"; resolver {owner} not woken since the lapse")
                    else:
                        # An unexpired answer that predates this turn is written by some
                        # role, not necessarily the one registered to resolve the signal:
                        # a reader told only "that resolver" rechecks the wrong mind.
                        # Name the resolver the duty registered, which the registry entry
                        # only carries when the authority registered it (declared()).
                        declared = entry.get("resolver") if isinstance(entry.get("resolver"), str) else None
                        author = inactive.get("owner")
                        who = (f"{author} (registered resolver {declared})"
                               if declared and author and declared != author else author)
                        cause += (f"; known disposition by {who} predates "
                                  f"the current reading — recheck that resolver")
                        identity += f":predates:{inactive.get('owner')}:{inactive['created']:.0f}"
                elif owners:
                    # No disposition at all: the registry's subscribers are the only
                    # registered owner, so name them instead of leaving the reader to
                    # guess whose attention the unchanged reading is waiting for.
                    cause += f"; no disposition; subscriber {', '.join(owners)} owns the answer"
                    miskeyed = _miskeyed_signal_records(home, repo, name, now)
                    if miskeyed:
                        cause += (f"; record(s) under {', '.join(miskeyed)} do not answer "
                                  f"signal {name}: readers look it up by the bare name")
                else:
                    # No subscriber registered either: do not write "subscriber  owns
                    # the answer" with an empty name. Say who would have to take it.
                    cause += ("; no disposition; no subscriber registered — "
                              "whoever acts on this signal answers, or register one")
                causes.append(cause)
                identities.append(identity)
                continue
            counts["notes"].append(f"{name}: {value or state} fresh, response pending")
            continue
        counts["ok"] += 1

    # Signals on disk nobody subscribed to (no registry entry). *.memory.json files are
    # unit memory, not readings; *-cursors.json is a subscriber's cursor file (e.g.
    # repo-change-cursors.json, read by repo_change_signal); registry.json is not a signal.
    on_disk = {p.name[:-5] for p in sigdir.glob("*.json")
               if p.name not in RESERVED_FILES and not p.name.endswith(SIDE_FILE_SUFFIXES)}
    orphans = sorted(on_disk - set(registry))
    counts["unheard"] = len(orphans)
    if orphans:
        detail_lines.append("unheard (no subscriber): " + ", ".join(orphans[:12])
                            + (" …" if len(orphans) > 12 else ""))

    units, unit_note = _failing_units(now, prefix)
    counts["failing_units"] = units
    if unit_note:
        counts["notes"].append(unit_note)
    elif units:
        causes.append("failing-producer units: " + ", ".join(units))
        identities.append("failing-units:" + ",".join(sorted(units)))

    # Self: the previous own observation past its max_age is this producer failing.
    self_entry = registry.get(SELF)
    self_line = f"self not registered yet (first run)"
    if isinstance(self_entry, dict):
        self_seen = _seen_at(sigdir, SELF)
        self_max = self_entry.get("max_age", 0)
        if self_seen is None:
            self_line = f"self never observed (duty age unknown)"
        else:
            age = now - self_seen
            self_line = f"self stamp {age / 60:.0f} min old (max_age {self_max / 60:.0f} min)"
            if age > self_max:
                causes.append(f"self stale: signal-coverage stamp {age / 60:.0f} min old — "
                              "this producer missed its cadence")
                identities.append("self-stale")

    unmeasured_accounts, account_note = _accounts_unmeasured(Path(home), repo)
    if account_note:
        counts["notes"].append(account_note)
    # First covered case (Ilya DM #303234): budget-window-care.
    budget_case = []
    for probe in ("budget-opencode-go", "budget-claude", "budget-codex"):
        entry = registry.get(probe)
        if isinstance(entry, dict):
            reading = _read_json(sigdir / f"{probe}.json")
            value = reading.get("value", "unmeasured") if isinstance(reading, dict) else "unmeasured"
            subs = ",".join(entry.get("subscribers", [])) or "none"
            budget_case.append(f"{probe}={value}"
                               f" (subs {subs}, max_age {entry.get('max_age', 0) / 60:.0f}m)")
    detail_lines.append("budget-window-care: " + ("; ".join(budget_case) or "no budget signal registered"))
    dark_causes, dark_note, dark_ids = _dark_provider_verdicts(Path(home), registry, now, repo)
    counts["dark_providers"] = len(dark_causes)
    causes.extend(dark_causes)
    identities.extend(dark_ids)
    detail_lines.append(dark_note)
    if dark_note.startswith("provider verdicts unmeasured"):
        counts["notes"].append(dark_note)

    expired_healthy, expired_healthy_names, unreadable_dispositions = \
        _expired_healthy_dispositions(Path(home), sigdir, registry, now)
    if expired_healthy is not None:
        counts["expired_healthy_dispositions"] = expired_healthy
        detail_lines.append("expired-known-on-healthy-signal: "
                            f"{expired_healthy}"
                            + (f" ({', '.join(expired_healthy_names[:8])})"
                               if expired_healthy_names else ""))
    if unreadable_dispositions:
        counts["notes"].append("UNKNOWN disposition hygiene metric: "
                               f"{unreadable_dispositions} unreadable record(s)")

    # An unreadable unit state is UNKNOWN, never GREEN: a failing producer may be hidden behind it.
    verdict = RED if causes else (UNKNOWN if unit_note else GREEN)
    event = _event_digest(identities) if causes else None
    report = {"verdict": {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[verdict],
              "counts": counts, "causes": causes,
              "unmeasured_accounts": unmeasured_accounts, "self": self_line,
              "detail": "\n".join([f"{k}: {v}" for k, v in counts.items()
                                   if k not in ("failing_units", "notes") and v]
                                  + [f"unit {u} failed" for u in units]
                                  + detail_lines + counts["notes"][:6]
                                  + ([f"{EVENT_MARK}{event}"] if event else []))}
    return verdict, report


def _event_digest(identities) -> str:
    """Stable digest of the RED causes' identities (signal, owner, deadline — never ages).

    producers.run passes it as the signal's event, so a new lapse under an existing RED moves
    the revision and wakes subscribers once, while age growth and cause order stay quiet.
    A removed lapse also moves it: the set the subscriber must act on changed.
    """
    import hashlib
    return hashlib.sha256("\n".join(sorted(set(identities))).encode("utf-8")).hexdigest()[:16]


def main(argv: list[str] | None = None) -> int:
    here = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", default=here, required=here is None, help="site home")
    parser.add_argument("--now", type=float, default=None, help="test override for the epoch clock")
    args = parser.parse_args(argv)
    now = args.now if args.now is not None else time.time()
    code, report = run(Path(args.home), now)
    print(f"signal-coverage: {report['verdict']}"
          + (f": {report['causes'][0]}" if report.get("causes") else ""))
    for cause in report.get("causes", [])[1:]:
        print(f"  cause: {cause}")
    print(report.get("detail", report.get("cause", "")))
    return code


if __name__ == "__main__":
    sys.exit(main())

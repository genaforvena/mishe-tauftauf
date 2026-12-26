"""Shadow log of wake starts: what a wake gate would have seen, before any gate exists.

One ``start`` row per wake, written before the engine runs, and one ``end`` row once the
engine has settled, in ``decision-log/wake-gate.jsonl``.
The wake calls these functions for observation and ignores their failures.

``decision-log/wake-mail.jsonl`` records the default reader's path and CPU
before the engine starts. It also records reads that fail before a start.

The dossier hash covers derived inputs only (owed reasons, signal revisions, mail sequence
numbers, held and consumed intentions). It holds no message bodies and no timestamps, so
two wakes with the same pending work hash the same.

``same_dossier_as_last`` is the System 0 verdict: this role's previous wake had the same
hash and yielded ``verified`` (nothing changed).

``decision`` is always null. The System One per-start answer was retired (measured 2026-11-16:
owed-work precision 43% against a 41% base rate), so the wake path makes no provider call.
The field stays so older and newer rows share one schema.

``signal_readings`` snapshots the stored reading (revision, value, event) of each signal the
role subscribes to, read so that a producer publishing mid-read leaves the name ``unsettled``
instead of recording a mismatched value. A report can then attribute a wake to the exact
commit its signal carried. Rows written before this field have none: a consumer must read
them as UNKNOWN, not as the then-newest commit.
"""
from __future__ import annotations

import hashlib
import json
import resource
import time
from contextlib import contextmanager
from pathlib import Path

from . import signal_store, state_files, yielding


def _signal_readings(home, names) -> dict:
    """Each named signal's exact stored reading at wake start, or UNKNOWN when it cannot be trusted.

    ``readings`` maps a name to ``{"rev", "value", "event"}`` only when one consistent reading was
    read: the file's revision before and after the read must match, so a producer that published
    between them is not recorded as a different value under this revision. A name whose reading is
    absent, unreadable or raced is left out of ``readings`` and listed in ``unsettled``; a consumer
    must count it UNKNOWN, never attribute the wake to a newer or older value.
    """
    readings, unsettled = {}, []
    for name in sorted(names):
        try:
            before = signal_store.rev(home, name)
            data = signal_store.recorded(home, name)
            after = signal_store.rev(home, name)
        except (OSError, ValueError):
            data, before, after = None, None, None
        if data is None or before != after or data.get("rev") != after:
            unsettled.append(name)
            continue
        readings[name] = {"rev": after, "value": data.get("value"), "event": data.get("event")}
    return {"readings": readings, "unsettled": unsettled}


LOG_NAME = "wake-gate.jsonl"


def log_path(home) -> Path:
    return Path(home) / "decision-log" / LOG_NAME


def dossier_inputs(snap, mail) -> dict:
    """The decision-relevant inputs of one wake, as plain sorted data (no bodies, no times).

    ``mail`` is the read entries, or None when the read raised: an unknown read must not
    hash like "nothing unread", or the next wake would look like the same dossier and
    could be verified without mail it never saw.
    """
    return {
        "reasons": sorted(str(r) for r in snap.reasons),
        "signal_revs": {str(k): int(v) for k, v in sorted(snap.signal_revs.items())},
        "mail": None if mail is None else sorted(int(seq) for seq, _ in mail),
        "held": sorted(str(h) for h in snap.held),
        "consumed": sorted(str(c) for c in snap.consumed),
    }


def dossier_hash(inputs: dict) -> str:
    raw = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _rows(home) -> list:
    return state_files.read_json_lines(log_path(home))


def _torn_tail(path: Path) -> bool:
    """True when the file is non-empty and its last byte is not a newline (a torn write)."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            if handle.tell() == 0:
                return False
            handle.seek(-1, 2)
            return handle.read(1) != b"\n"
    except FileNotFoundError:
        return False


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A torn earlier write leaves a fragment with no newline; close it first so the new
    # row starts on its own line instead of being concatenated onto the fragment.
    prefix = "\n" if _torn_tail(path) else ""
    with path.open("a", encoding="utf-8") as handle:
        handle.write(prefix + json.dumps(row, sort_keys=True) + "\n")


def blocked_rows(home) -> list:
    """The ``blocked`` rows of the wake-gate log: starts the plant-wide barrier refused.

    A malformed or torn line is skipped by ``state_files.read_json_lines`` so it cannot hide
    the rows after it; a row that is not a mapping is dropped here, since only its ``ts`` and
    ``owner`` fields are read. An unreadable log raises ``OSError`` for the caller to report
    as UNKNOWN rather than as an empty count.
    """
    path = log_path(home)
    if not path.exists():
        raise FileNotFoundError(path)
    rows = state_files.read_json_lines(path)
    return [row for row in rows if isinstance(row, dict) and row.get("kind") == "blocked"]


def same_dossier_verdict(rows: list, role: str, digest: str) -> bool:
    """True when this role's last start had the same hash and that wake yielded verified.

    A verified receipt alone is not enough: an engine can write its receipt and then raise,
    and that end row carries state ``unknown`` with result ``verified``. Only a wake whose
    engine settled normally (state ``yielded``) counts.
    """
    last_start = None
    for row in rows:
        if row.get("kind") == "start" and row.get("role") == role:
            last_start = row
    if last_start is None or last_start.get("dossier_hash") != digest:
        return False
    for row in reversed(rows):
        if row.get("kind") == "end" and row.get("key") == last_start.get("key"):
            return row.get("state") == "yielded" and row.get("result") == "verified"
    return False


def _mail_read_clocks() -> tuple[float, float, float] | None:
    try:
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
    except OSError:
        return None
    return time.perf_counter(), time.process_time(), children.ru_utime + children.ru_stime


@contextmanager
def observe_mail_read(home, role: str, key: str, *, fold, feed_source: str):
    """Record the read even if it raises, without changing its result."""
    start = _mail_read_clocks()
    state = "failed"
    try:
        yield
        state = "returned"
    finally:
        try:
            end = _mail_read_clocks()
            elapsed_s = cpu_s = children_cpu_s = None
            if start is not None and end is not None:
                elapsed_s, cpu_s, children_cpu_s = (round(b - a, 6) for a, b in zip(start, end))
            _append(Path(home) / "decision-log" / "wake-mail.jsonl", {
                "kind": "mail-read", "role": role, "key": key, "ts": int(time.time()),
                "state": state, "fold_path": fold.path if fold is not None else None,
                "feed_source": str(Path(feed_source).resolve()),
                "elapsed_s": elapsed_s, "cpu_s": cpu_s, "children_cpu_s": children_cpu_s,
            })
        except Exception:  # noqa: BLE001 - shadow logging must not affect the wake
            pass


def record_start(home, role: str, key: str, *, snap, mail, now: float) -> None:
    """Append the start row. Never raises: this is shadow data only.

    ``signal_readings`` is a consistent snapshot of every signal this role subscribes to
    (``snap.signal_revs``), so a later report can attribute the wake to the exact value it saw --
    the repo-change SHA for a repo-change wake -- instead of inferring the newest commit at wake
    start, which overlaps with a peer wake's interval. A reading that raced a producer or is
    absent is listed in ``unsettled`` and stays UNKNOWN for the report; this row never guesses it.
    """
    try:
        inputs = dossier_inputs(snap, mail)
        digest = dossier_hash(inputs)
        rows = _rows(home)
        trigger = (snap.reasons[0] if snap.reasons else "none")
        _append(log_path(home), {
            "kind": "start", "role": role, "key": key, "ts": int(now),
            "trigger": trigger,
            "reasons": inputs["reasons"], "dossier_hash": digest,
            "same_dossier_as_last": same_dossier_verdict(rows, role, digest),
            "decision": None,
            "signal_readings": _signal_readings(home, inputs["signal_revs"]),
        })
    except Exception:  # noqa: BLE001 - shadow logging must not affect the wake
        return


def record_blocked(home, role: str, owner: str, *, now: float) -> None:
    """Append one row for a start the plant-wide barrier refused, naming the record's owner.

    The start did happen: the unit ran, took the ledger record and was then sent to the
    stale record's role instead of doing work (``wake.run_wake``).  Counting these rows
    is how ``producers.blocked_starts`` sees that cost; never raises, like the other rows.
    """
    try:
        _append(log_path(home), {"kind": "blocked", "role": role, "owner": owner, "ts": int(now)})
    except Exception:  # noqa: BLE001 - shadow logging must not affect the wake
        return


def record_end(home, role: str, key: str, *, state: str, detail: str) -> None:
    """Append the end row with the yield result when the engine left one. Never raises."""
    try:
        result = None
        receipt = state_files.read_json(yielding.receipt_path(home, key))
        if receipt is not None:
            result = receipt.get("result")
        snapshot = state_files.read_json(yielding.snapshot_path(home, key))
        model = snapshot.get("model") if isinstance(snapshot, dict) else None
        _append(log_path(home), {"kind": "end", "role": role, "key": key, "ts": int(time.time()),
                                 "state": state, "result": result, "model": model,
                                 "detail": (detail or "")[:200]})
    except Exception:  # noqa: BLE001 - shadow logging must not affect the wake
        return


def record_aborted(home, role: str, key: str, *, snap, mail, now: float, detail: str) -> None:
    """Append the start/end pair for a wake that failed before its engine could run. Never raises.

    The mail read happens before ``wake._execute`` writes its rows, and a read that raises ends
    the wake right there (the supervisor settles the dispatch UNKNOWN and re-raises). Without
    this pair such a wake is invisible to every reader of the ledger, and ``mishe history``
    says "no wakes recorded yet" although the wake really ran (DM 312970, 2026-12-12).
    """
    try:
        record_start(home, role, key, snap=snap, mail=mail, now=now)
        _append(log_path(home), {"kind": "end", "role": role, "key": key, "ts": int(time.time()),
                                 "state": "unknown", "result": None, "detail": (detail or "")[:200]})
    except Exception:  # noqa: BLE001 - shadow logging must not affect the wake
        return

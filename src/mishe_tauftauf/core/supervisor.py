"""The supervisor: at most N roles at once (default 1), one durable record each, no replay.

The rules it enforces are the whole point:

* only a declared role is dispatched;
* at most ``max_concurrent`` dispatches at once and never two for one role,
  so two workers never share a wake;
* a dispatch whose outcome was not recorded (and whose role is not running)
  stays open and blocks the next attempt, because its effect may have happened;
* an open dispatch is reconciled explicitly, never by retried.

The claim is held by a lock that spans the whole
check-and-claim, so two processes cannot both decide that no dispatch is
open and then each start one.
"""
from __future__ import annotations

import fcntl
import os
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Callable, Collection

from ..dispatch_ticket_text import PREFIX as TICKET_PREFIX, replay_marker_name, ticket_number
from .dispatch_record import process_alive as _process_alive
from .interfaces import (COMPLETED, FAILED, RECONCILED, SKIPPED, STARTED,
                         UNKNOWN, Dispatch, Observation, RoleRegistry, Worker)
from .registry import check_registry
from .state import DispatchRecord, DispatchStore
TICKET_HANDLES: list = []
"""Open ticket handles, kept for the life of the process so their flock stays held."""
SLOT_POLL_INITIAL_S = 0.02
"""First retry interval for a queued start; a slot freeing promptly is taken promptly."""
SLOT_POLL_MAX_S = 0.1
"""Ceiling once a start has waited: 2026-12-21 Z 8-10 queued wrappers polled every 20 ms
for minutes inside the throttled mishe-plants.slice (10% of one CPU in a 5 s sample) and
re-read wake-concurrency.json, tickets and pressure signals at 50 Hz."""
SLOT_POLL_SLOW_AFTER = 50
"""Attempts at the initial interval (about 1 s) before backing off toward the ceiling."""


def _ticket_number(ticket: Path) -> int | None:
    return ticket_number(ticket.name)


def _holder_alive(ticket: Path) -> bool:
    """Whether any process still holds an exclusive lock on ``ticket``.

    A waiting or running start keeps its ticket open with an exclusive lock; a
    child that inherited its descriptor keeps the same lock if its parent exits.
    The kernel releases the lock when all copies of that open file description
    close, so a locked file is live and an unlocked one is a leftover.
    """
    try:
        with ticket.open("a+") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return False
    except OSError:
        return False


def take_ticket(directory: Path, *, replay: bool = False) -> Path:
    """Claim the next queue number and return its open, exclusively locked ticket.

    The caller holds the claim lock, so numbers are handed out one at a time.
    Leftovers of dead holders are removed first. ``replay`` starts write a
    sidecar marker so admission can let a pending replay jump fresher tickets.
    """
    live = []
    for ticket in sorted(directory.glob(f"{TICKET_PREFIX}*")):
        number = _ticket_number(ticket)
        if number is None:
            continue
        marker = directory / replay_marker_name(ticket.name)
        if _holder_alive(ticket):
            live.append(number)
        else:
            try:
                ticket.unlink()
            except OSError:
                pass
            try:
                marker.unlink()
            except OSError:
                pass
    number = (max(live) + 1) if live else 1
    while True:
        path = directory / f"{TICKET_PREFIX}{number:08d}"
        try:
            handle = path.open("x+")
            break
        except FileExistsError:
            number += 1
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    if replay:
        try:
            (directory / replay_marker_name(path.name)).write_text("", encoding="utf-8")
        except OSError:
            pass
    TICKET_HANDLES.append(handle)
    return path


def queued_ahead(ticket: Path, directory: Path, *, replay: bool = False) -> int:
    """How many live tickets must go ahead of ``ticket`` before it may take a slot.

    Pending-replay starts (marked with a sidecar file) outrank fresh starts:
    a replay counts only older live replay tickets ahead of it, while a fresh
    start counts every live replay ticket plus older live tickets.
    """
    mine = _ticket_number(ticket)
    ahead = 0
    for other in directory.glob(f"{TICKET_PREFIX}*"):
        number = _ticket_number(other)
        if number is None or mine is None or not _holder_alive(other):
            continue
        other_replay = (directory / replay_marker_name(other.name)).exists()
        if replay:
            if other_replay and number < mine:
                ahead += 1
        elif number < mine or other_replay:
            ahead += 1
    return ahead


def release_ticket_handle(ticket: Path) -> None:
    """Release the open handle for ``ticket``, if this process holds one.

    Remove by handle identity from a snapshot, never by an enumerated
    index: close() can yield to a peer thread that deletes its own entry
    first, shifting the list under a stale index (the slots test's
    IndexError on f04c89e5, 2026-12-13). Tolerate a peer having removed
    this very handle first.
    """
    for handle in list(TICKET_HANDLES):
        if handle.name == str(ticket):
            try:
                TICKET_HANDLES.remove(handle)
            except ValueError:
                pass        # a peer thread released it first
            handle.close()
            break


class SupervisorError(RuntimeError):
    """The supervisor refused to act, and says why."""


def describe_exception(exc: BaseException) -> str:
    """Type and message of a raised exception, never raising itself.

    An exception whose __str__ fails must not replace the original error or
    leave its dispatch record open, so the message falls back to the type.
    """
    try:
        return f"{type(exc).__name__}: {exc}"
    except BaseException:
        return f"{type(exc).__name__}: <message could not be formatted>"


class DispatchBusy(SupervisorError):
    """Another process holds the dispatch lock."""


class Supervisor:
    """Dispatch one role's work at a time through a durable record.

    The supervisor owns no protocol.  What a dispatch means, what the worker
    does with it and how the result becomes a canonical record are the
    adapter's business; the supervisor owns the ordering and the refusal
    rules.
    """

    def __init__(self, *, store: DispatchStore, registry: RoleRegistry,
                 worker: Worker, observer=None, lock_timeout: float = 5.0,
                 limit_cap: Callable[[], int] | None = None,
                 priority_roles: Collection[str] = ()):
        check_registry(registry)
        self.store = store
        self.registry = registry
        self.worker = worker
        self.observer = observer
        self.lock_timeout = lock_timeout
        self.limit_cap = limit_cap
        self.priority_roles = frozenset(priority_roles)

    def status(self, role: str) -> DispatchRecord | None:
        """The record a successor reads for ``role``."""
        return self.store.read(role)

    def open_dispatch(self, role: str | None = None) -> DispatchRecord | None:
        """The record that still holds an unresolved effect, if any.

        A record in ``started`` state whose worker is still running is
        open: it names work that may have had an effect, so it blocks the
        next dispatch until somebody checks it.
        """
        if role is not None:
            record = self.store.read(role)
            return record if record is not None and record.state in {STARTED, UNKNOWN} else None
        open_records = self.store.open_records()
        return open_records[0] if open_records else None

    @contextmanager
    def _running(self, role: str, *, replay: bool = False):
        """Claim a slot for ``role`` and hold it for the whole run.

        Takes, in one all-or-nothing attempt that is retried until
        ``lock_timeout``: the short claim lock (serializes check-and-claim),
        a SHARED hold on the quiet lock (``.dispatch.lock``: delivery,
        activation and hold take it exclusively, so they wait for every
        running wake to end), the role's own run lock (a role never runs
        twice at once) and one free slot (at most ``max_concurrent``
        wakes at once).  Yields ``release_claim``: call it once the durable
        record is written, so other starts are not held up by this wake's run.
        """
        store = self.store
        store.root.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.lock_timeout
        ticket = None
        """This start's queue number, taken under the claim on its first attempt."""
        priority = role in self.priority_roles
        def drop_ticket() -> None:
            # Clear first: the handle is removed by path name, and once this
            # start released it another start may reuse the same ticket number.
            # Releasing twice (claim release, then the generator's finally after
            # the worker ran) must not close the successor's ticket.
            nonlocal ticket
            if ticket is not None:
                mine, ticket = ticket, None
                release_ticket_handle(mine)
        attempts = 0
        while True:
            attempts += 1
            # Re-evaluate the cap every attempt: a start that waited while host
            # pressure capped concurrency to one must use the free slots as soon
            # as the pressure reading clears (2026-12-20: eleven starts queued
            # at the pressure cap kept waiting for slot 0 after all four other
            # slots were free and pressure had cleared).
            limit = store.max_concurrent()
            if self.limit_cap is not None:
                limit = max(1, min(limit, int(self.limit_cap())))
            handles = []
            why = ""
            try:
                for name, path, mode in (("claim", store.claim_lock_path, fcntl.LOCK_EX),
                                         ("quiet", store.lock_path, fcntl.LOCK_SH),
                                         ("role", store.role_lock_path(role), fcntl.LOCK_EX)):
                    handle = path.open("a+")
                    handles.append((name, handle))
                    try:
                        fcntl.flock(handle.fileno(), mode | fcntl.LOCK_NB)
                    except OSError:
                        why = {"claim": "another start is claiming",
                               "quiet": "a delivery or activation holds the dispatch lock",
                               "role": f"{role} is already running"}[name]
                        if name == "role":
                            # A ticket is the queue position only for a start that can take a
                            # slot. A role-blocked start that kept it would sit at the head of
                            # the queue (queued_ahead counts its live ticket) while a sibling
                            # runs, stalling starts behind it even when a slot is free. The
                            # claim and quiet locks are different: a holder blocked there is
                            # still in line for a slot, so it keeps its place.
                            drop_ticket()
                        break
                else:
                    if priority:
                        # Interactive roles have their own lane: a dedicated slot outside
                        # wake-concurrency.json and the host-pressure cap, so a room call
                        # never queues behind background wakes. The role lock above still
                        # keeps at most one wake of this role alive.
                        handle = store.priority_slot_lock_path(role).open("a+")
                        try:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except OSError:
                            handle.close()
                            why = f"{role}'s priority wake lane is busy"
                        else:
                            handles.append(("slot", handle))
                    else:
                        # Fair queueing: under the claim this start takes a queue number and,
                        # while a slot is free, lets every earlier live ticket go first.
                        # Without it starts poll every 20 ms and a wake keyed during a burst
                        # is overtaken repeatedly (measured 2026-12-13: pre-select wait p50
                        # 5 s with no overtaker, 248 s after 1-2, 968 s after 6+).
                        if ticket is None:
                            ticket = take_ticket(store.root, replay=replay)
                        if queued_ahead(ticket, store.root, replay=replay):
                            why = "an earlier queued wake goes first"
                        if not why:
                            for slot in range(limit):
                                handle = store.slot_lock_path(slot).open("a+")
                                try:
                                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                                except OSError:
                                    handle.close()
                                    continue
                                handles.append(("slot", handle))
                                break
                            else:
                                # Slots are saturated. KEEP the ticket: it is the queue
                                # position. Releasing it here (44adf51e9) made every
                                # waiter retake ticket #1 each pass, so handoff was a
                                # polling race and the oldest waiter starved: 2026-12-19
                                # docs waited 10:44->11:21 then 11:26->11:56 while 17
                                # slots went to younger starts (no docs select row).
                                # A start that fails the role lock drops its ticket above; one
                                # waiting on the claim or quiet lock keeps its queue place.
                                why = f"all {limit} wake slot(s) are busy"
                if not why:
                    break
            except BaseException:
                for _, handle in handles:
                    handle.close()
                drop_ticket()
                raise
            for _, handle in handles:
                handle.close()
            if time.monotonic() >= deadline:
                drop_ticket()
                raise DispatchBusy(
                    f"{why}; priority lane unavailable" if priority
                    else f"{why}; at most {limit} mind(s) run at a time")
            if attempts <= SLOT_POLL_SLOW_AFTER:
                time.sleep(SLOT_POLL_INITIAL_S)
            else:
                time.sleep(min(SLOT_POLL_MAX_S,
                               SLOT_POLL_INITIAL_S * (1 + (attempts - SLOT_POLL_SLOW_AFTER) // 25)))
        claim = dict(handles)["claim"]
        released: list[bool] = []

        def release_claim() -> None:
            if not released:
                released.append(True)
                fcntl.flock(claim.fileno(), fcntl.LOCK_UN)
                # Fairness binds only until this start holds its slot: later starts
                # must not queue behind a wake that is already running.
                drop_ticket()
        try:
            yield release_claim
        finally:
            drop_ticket()
            for _, handle in handles:
                handle.close()    # closing drops the flock

    @contextmanager
    def _claim(self):
        """The short claim lock alone, for reconciling a record."""
        path = self.store.claim_lock_path
        path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.lock_timeout
        with path.open("a+") as handle:
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise DispatchBusy("another start holds the dispatch claim") from exc
                    time.sleep(0.02)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def running(self, role: str, *, replay: bool = False):
        """Claim a slot for a caller that runs its own reconcile wake (see ``_running``)."""
        return self._running(role, replay=replay)

    def dispatch(self, role: str, key: str, payload: dict | None = None, *,
                 discard_skipped_poll: bool = False, slot=None, replay: bool = False) -> DispatchRecord:
        """Run one dispatch for ``role``.

        Refuses when the role is not declared, when this role's own dispatch
        is still open, when ``key`` is already in use, or when the durable
        record cannot be read.  The refusal is explicit: the caller must
        reconcile, not retry.

        The lock is held for the whole dispatch, including the worker's
        run.  One mind at a time means one *running* mind at a time: if the
        lock were released while the worker ran, a second role could start
        a turn beside it.

        ``slot`` is the release callable of an already-held ``running(role)``
        context (``run_wake`` holds one admission across both the decision and
        dispatch, so the slot and queue ticket are not dropped in between and
        the oldest waiter cannot lose its place to a younger start).
        """
        if not self.registry.knows(role):
            raise SupervisorError(f"role {role!r} is not declared for this supervisor")
        if not key:
            raise SupervisorError("a dispatch needs a durable key")
        with (self._running(role, replay=replay) if slot is None else nullcontext(slot)) as release_claim:
            # An open record bars only its own role's next dispatch (that role
            # reconciles it first) and any reuse of its key. Another role's
            # unreconciled effect is that role's to reconcile: it does not freeze
            # the plant (2026-12-12: one open record consumed 56 of 83 wake starts
            # in two hours).  An open record of a role that is running right now is
            # normal, and does not block (up to max_concurrent wakes run at once).
            # The check and the claim are under the claim lock, so two processes
            # cannot both see "nothing open" and each start a turn for the same role.
            for record in self.store.records():
                if record.state in {STARTED, UNKNOWN} and (record.role == role or record.key == key):
                    raise SupervisorError(
                        f"dispatch {record.key!r} for role {record.role!r} is {record.state.name}; "
                        "reconcile it before dispatching")
            existing = self.store.read(role)
            # A key names one piece of work, for the whole history of the
            # role and not only for its latest record.  Dispatching a key
            # that was used before would run that work again.
            if key in self.store.used_keys(role):
                raise SupervisorError(
                    f"dispatch {key!r} for role {role!r} has already been "
                    "dispatched; a new dispatch needs a new key")
            attempt = (existing.attempt + 1) if existing is not None else 1
            path = self.store.path_for(role)
            previous = path.read_bytes() if discard_skipped_poll and path.exists() else None
            record = DispatchRecord(role=role, key=key, state=STARTED, attempt=attempt)
            self.store.write(record)
            release_claim()
            # The worker's pid is written into the record as soon as the
            # worker exists, so a successor that reads the record while the
            # worker runs can find it and refuse to sit beside it.
            def publish(pid: int) -> None:
                current = self.store.read(role)
                if current is None or current.state != STARTED:
                    return
                self.store.write(DispatchRecord(role=role, key=key, state=STARTED,
                                                detail=current.detail, pid=pid,
                                                attempt=attempt))
            def publish_detail(detail: str) -> None:
                current = self.store.read(role)
                if current is None or current.state != STARTED or current.key != key:
                    raise SupervisorError("dispatch claim changed while publishing its wake")
                self.store.write(DispatchRecord(role=role, key=key, state=STARTED,
                                                detail=detail, pid=current.pid,
                                                attempt=attempt))
            request = Dispatch(role=role, key=key,
                               payload=dict(payload or {}, publish_pid=publish,
                                            publish_detail=publish_detail))
            try:
                result = self.worker.run(request)
            except BaseException as exc:
                # The worker raised.  Its effect is unknown, not absent: the
                # record stays open so a successor reconciles instead of replaying.
                current = self.store.read(role)
                record = DispatchRecord(role=role, key=key, state=UNKNOWN,
                                        detail=(f"{current.detail}; " if current and current.detail else "")
                                               + f"worker raised: {describe_exception(exc)}",
                                        pid=current.pid if current is not None else None,
                                        attempt=attempt)
                self.store.write(record)
                raise
            state = {"completed": COMPLETED, "failed": FAILED, "skipped": SKIPPED,
                     "unknown": UNKNOWN}[result.outcome]
            if state == SKIPPED and discard_skipped_poll:
                # Only the resident's canonical tick uses this: SKIPPED means
                # no wake was created or delivered. A crash before restoration
                # leaves STARTED, not a replayable claim.
                self.store.restore_after_skipped_poll(role, previous)
                return DispatchRecord(role=role, key=key, state=state,
                                      detail=result.detail, pid=result.pid,
                                      attempt=attempt)
            record = DispatchRecord(role=role, key=key, state=state,
                                    detail=result.detail, pid=result.pid,
                                    attempt=attempt)
            self.store.write(record)
            return record

    def reconcile(self, role: str, *, detail: str, key: str | None = None) -> DispatchRecord:
        """Close an open dispatch after a human or an adapter checked it.

        This is the only way out of ``started`` or ``unknown``.  It records
        what was found; it never re-runs the work.

        The reconciliation is under the dispatch lock.  Without it, an
        operator could close a dispatch whose worker was still running, and
        the next role would start a turn beside it — two minds on the plant
        at once, which is the rule the lock exists to hold.
        """
        if not detail:
            raise SupervisorError("a reconciliation must say what was checked")
        with self._claim():
            record = self.store.read(role)
            if record is None:
                raise SupervisorError(f"there is no dispatch to reconcile for role {role!r}")
            if record.state not in {STARTED, UNKNOWN}:
                raise SupervisorError(
                    f"dispatch {record.key!r} is {record.state.name}; only an open dispatch reconciles")
            if key is not None and key != record.key:
                raise SupervisorError(
                    f"dispatch {record.key!r} is not the dispatch named {key!r}")
            if self.store.is_running(role) or (record.pid is not None and _process_alive(record.pid)):
                # The worker is still running.  Closing the record now would
                # let the next dispatch start a second worker beside it.
                raise SupervisorError(
                    f"dispatch {record.key!r} still has a live worker "
                    f"(pid {record.pid}); stop it before reconciling")
            reconcile_check = getattr(self.worker, "reconcile_check", None)
            if callable(reconcile_check):
                reconcile_check(record)
            closed = DispatchRecord(role=record.role, key=record.key, state=RECONCILED,
                                    detail=detail, pid=record.pid, attempt=record.attempt)
            self.store.write(closed)
        return closed

    def observe(self) -> Observation:
        """The current reading of whether the supervisor's state is trustworthy.

        With no observation source there is no evidence, so the reading is
        UNKNOWN — never healthy.  A missing detector is not a passing
        detector.
        """
        if self.observer is None:
            return Observation(fresh=False, healthy=False,
                               detail="no observation source is configured")
        return self.observer()

"""Several minds may run at once, up to a configured limit; the default stays one."""
import json
import threading

import pytest

from mishe_tauftauf.core import DispatchStore, StaticRoleRegistry, Supervisor, SupervisorError, WorkerResult
from mishe_tauftauf.core.supervisor import DispatchBusy

ROLES = ("genome", "health", "docs")


class Gate:
    """A worker that blocks until released, so wakes overlap."""

    def __init__(self):
        self.started, self.release = threading.Semaphore(0), threading.Event()

    def run(self, dispatch):
        self.started.release()
        self.release.wait(10)
        return WorkerResult(outcome="completed", detail="ok")


def make(tmp_path, worker, timeout=1.0):
    return Supervisor(store=DispatchStore(tmp_path / "dispatch"), registry=StaticRoleRegistry(ROLES),
                      worker=worker, lock_timeout=timeout)


def limit(tmp_path, n):
    (tmp_path / "wake-concurrency.json").write_text(json.dumps({"max": n}))


def run_in_thread(sup, role, key, errors):
    def target():
        try:
            sup.dispatch(role, key)
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=target)
    thread.start()
    return thread


def test_default_limit_is_one(tmp_path):
    gate = Gate()
    sup = make(tmp_path, gate)
    errors = []
    first = run_in_thread(sup, "genome", "k1", errors)
    gate.started.acquire(timeout=5)
    with pytest.raises(DispatchBusy):
        sup.dispatch("health", "k2")
    gate.release.set()
    first.join()
    assert not errors


@pytest.mark.parametrize("bad", ["x", 0, 99, True, -1])
def test_a_bad_limit_reads_as_one(tmp_path, bad):
    (tmp_path / "wake-concurrency.json").write_text(json.dumps({"max": bad}))
    assert DispatchStore(tmp_path / "dispatch").max_concurrent() == 1
    (tmp_path / "wake-concurrency.json").write_text("not json")
    assert DispatchStore(tmp_path / "dispatch").max_concurrent() == 1


def test_concurrency_cap_narrows_configured_slots(tmp_path):
    limit(tmp_path, 2)
    gate = Gate()
    sup = Supervisor(store=DispatchStore(tmp_path / "dispatch"), registry=StaticRoleRegistry(ROLES),
                     worker=gate, lock_timeout=1.0, limit_cap=lambda: 1)
    errors = []
    first = run_in_thread(sup, "genome", "k1", errors)
    gate.started.acquire(timeout=5)
    with pytest.raises(DispatchBusy):
        sup.dispatch("health", "k2")
    gate.release.set()
    first.join()
    assert not errors


def test_two_slots_run_two_roles_and_refuse_a_third_and_a_repeat(tmp_path):
    limit(tmp_path, 2)
    gate = Gate()
    sup = make(tmp_path, gate)
    errors = []
    a = run_in_thread(sup, "genome", "k1", errors)
    b = run_in_thread(sup, "health", "k2", errors)
    gate.started.acquire(timeout=5)
    gate.started.acquire(timeout=5)
    store = sup.store
    assert store.is_running("genome") and store.is_running("health")
    assert store.stale_open_records() == []          # running records are not stale
    with pytest.raises(DispatchBusy):                 # no third slot
        sup.dispatch("docs", "k3")
    with pytest.raises(DispatchBusy):                 # a role never runs twice
        sup.dispatch("genome", "k4")
    gate.release.set()
    a.join()
    b.join()
    assert not errors
    assert not store.is_running("genome")
    assert sup.status("genome").state.name == "completed"


def test_a_dead_open_record_blocks_its_own_role_and_key_not_other_roles(tmp_path):
    limit(tmp_path, 2)

    class Dies:
        def run(self, dispatch):
            raise RuntimeError("provider died")

    sup = make(tmp_path, Dies())
    with pytest.raises(RuntimeError):
        sup.dispatch("genome", "k1")
    assert [r.role for r in sup.store.stale_open_records()] == ["genome"]
    # Another role proceeds; the open role and the open key stay refused.
    with pytest.raises(RuntimeError):
        sup.dispatch("health", "k2")
    with pytest.raises(SupervisorError):
        sup.dispatch("genome", "k3")
    with pytest.raises(SupervisorError):
        sup.dispatch("docs", "k1")


def test_a_delivery_style_exclusive_lock_waits_for_every_running_wake(tmp_path):
    import fcntl
    limit(tmp_path, 2)
    gate = Gate()
    sup = make(tmp_path, gate)
    errors = []
    t = run_in_thread(sup, "genome", "k1", errors)
    gate.started.acquire(timeout=5)
    with sup.store.lock_path.open("a+") as handle:
        with pytest.raises(OSError):
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    gate.release.set()
    t.join()
    with sup.store.lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)   # free again
    assert not errors


def test_a_running_role_cannot_be_reconciled_away(tmp_path):
    limit(tmp_path, 2)
    gate = Gate()
    sup = make(tmp_path, gate)
    errors = []
    t = run_in_thread(sup, "genome", "k1", errors)
    gate.started.acquire(timeout=5)
    with pytest.raises(SupervisorError):
        sup.reconcile("genome", detail="checked")
    gate.release.set()
    t.join()

def test_a_free_slot_waits_for_an_earlier_queued_ticket(tmp_path):
    """A start with a free slot still lets an earlier queued ticket go first.

    Without the ticket each start polls every 20 ms and a later start can win
    the race repeatedly (measured 2026-12-13: pre-select wait p50 5 s with no
    overtaker, 248 s after 1-2, 968 s after 6+).
    """
    from mishe_tauftauf.core.supervisor import TICKET_HANDLES, take_ticket

    limit(tmp_path, 2)
    sup = make(tmp_path, Gate())
    earlier = take_ticket(sup.store.root)          # an earlier start is queued
    acquired = threading.Event()

    class Records:
        def run(self, dispatch):
            acquired.set()
            return WorkerResult(outcome="completed", detail="ok")

    sup.worker = Records()
    errors = []
    thread = run_in_thread(sup, "genome", "k1", errors)
    assert not acquired.wait(0.3)                   # free slot, but not its turn
    for handle in TICKET_HANDLES:
        if handle.name == str(earlier):
            handle.close()                         # the earlier start is gone
    TICKET_HANDLES.clear()
    thread.join(10)
    assert acquired.is_set()
    assert not errors


def test_releasing_a_ticket_survives_a_peer_removal_during_close(tmp_path):
    """A peer release landing while this handle closes must not break ours.

    The f04c89e5 delivery failure: release enumerated TICKET_HANDLES,
    closed its handle (which can yield to a peer thread), then deleted by
    the stale index -> IndexError. The fake peer handle deletes the
    earlier entry inside its own close(), forcing that interleaving.
    """
    from mishe_tauftauf.core.supervisor import TICKET_HANDLES, release_ticket_handle

    class FakeHandle:
        def __init__(self, name, on_close=None):
            self.name, self.on_close, self.closed = name, on_close, False

        def close(self):
            self.closed = True
            if self.on_close is not None:
                self.on_close()

    mine = tmp_path / "ticket-mine"
    peer = tmp_path / "ticket-peer"
    keep = FakeHandle(str(tmp_path / "ticket-keep"))
    peer_handle = FakeHandle(str(peer), on_close=lambda: TICKET_HANDLES.remove(keep))
    mine_handle = FakeHandle(str(mine))
    saved = list(TICKET_HANDLES)
    TICKET_HANDLES[:] = [keep, peer_handle, mine_handle]
    try:
        release_ticket_handle(peer)
        assert peer_handle.closed and not mine_handle.closed
        assert TICKET_HANDLES == [mine_handle]     # peer gone, keep taken by peer, mine intact
        release_ticket_handle(mine)
        assert mine_handle.closed and TICKET_HANDLES == []
        release_ticket_handle(mine)                # already released: a no-op, not an error
    finally:
        TICKET_HANDLES[:] = saved


def test_a_start_at_the_slot_cap_does_not_hold_its_ticket(tmp_path):
    """A start that cannot get a slot gives its ticket back instead of queueing forever.

    Tickets are taken once per start and kept until it runs, so a start polling
    behind a saturated cap held its number for its whole lock timeout, and every
    later start queued behind it (measured 2026-12-18 05:36Z: 17 live tickets for
    8 slots). At the cap nobody behind waits for this start, only for the running
    wakes, so it releases the ticket and takes a fresh one on its next pass.
    """
    from mishe_tauftauf.core.supervisor import TICKET_CAP_REFUSALS, TICKET_HANDLES

    limit(tmp_path, 1)
    sup = make(tmp_path, Gate(), timeout=0.3)
    errors = []
    first = run_in_thread(sup, "genome", "k1", errors)
    sup.worker.started.acquire()
    second = run_in_thread(sup, "health", "k2", errors)   # waits for the only slot
    second.join(10)                                      # it times out while first runs
    try:
        assert any(isinstance(exc, DispatchBusy) for exc in errors)  # it timed out, honestly
        assert TICKET_CAP_REFUSALS                                # and it hit the cap while trying
        # The running wake dropped its own ticket when it got its slot, so nothing
        # is left: the loser gave its number back instead of holding the queue.
        assert TICKET_HANDLES == []
    finally:
        sup.worker.release.set()
        first.join(10)

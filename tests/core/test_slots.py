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


def test_a_waiting_start_uses_a_new_slot_when_the_pressure_cap_lifts(tmp_path):
    """Pressure mode caps slots while it lasts; a queued start must see the cap lift."""
    import time

    limit(tmp_path, 2)
    cap = {"max": 1}
    gate = Gate()
    sup = Supervisor(store=DispatchStore(tmp_path / "dispatch"), registry=StaticRoleRegistry(ROLES),
                     worker=gate, lock_timeout=5.0, limit_cap=lambda: cap["max"])
    errors = []
    first = run_in_thread(sup, "genome", "k1", errors)
    assert gate.started.acquire(timeout=5)
    waiter = run_in_thread(sup, "health", "k2", errors)
    ticket_dir = tmp_path / "dispatch"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not list(ticket_dir.glob(".dispatch.ticket-*")):
        time.sleep(0.01)
    try:
        assert not gate.started.acquire(timeout=0.2), "cap 1 must hold the second start"
        cap["max"] = 2
        assert gate.started.acquire(timeout=5), "free slot was ignored after the cap lifted"
    finally:
        gate.release.set()
        first.join(5)
        waiter.join(5)
    assert not errors


def test_an_interactive_start_uses_its_own_lane_outside_the_shared_cap(tmp_path):
    """The room speaker must not wait for a shared slot or the pressure cap."""
    import threading

    limit(tmp_path, 2)

    class Ordered:
        def __init__(self):
            self.roles = []
            self.first_started = threading.Event()
            self.speaker_done = threading.Event()
            self.release = threading.Event()

        def run(self, dispatch):
            self.roles.append(dispatch.role)
            if dispatch.role == "genome":
                self.first_started.set()
                self.release.wait(10)
            elif dispatch.role == "speaker":
                self.speaker_done.set()
            return WorkerResult(outcome="completed", detail="ok")

    worker = Ordered()
    sup = Supervisor(store=DispatchStore(tmp_path / "dispatch"),
                     registry=StaticRoleRegistry(("genome", "health", "speaker")),
                     worker=worker, lock_timeout=5.0, limit_cap=lambda: 1,
                     priority_roles=("speaker",))
    errors = []
    first = run_in_thread(sup, "genome", "k1", errors)
    assert worker.first_started.wait(5)
    background = run_in_thread(sup, "health", "k2", errors)
    interactive = run_in_thread(sup, "speaker", "k3", errors)
    assert worker.speaker_done.wait(5), "interactive wake waited for the shared slot"
    assert "health" not in worker.roles          # background still held by the pressure cap
    worker.release.set()
    for thread in (first, background, interactive):
        thread.join(10)
    assert not errors
    assert worker.roles[:2] == ["genome", "speaker"] and worker.roles[2] == "health"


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


def test_a_pending_replay_ticket_takes_a_slot_ahead_of_an_earlier_fresh_ticket(tmp_path):
    """A replay that queued after a fresh start still takes the slot first."""
    from mishe_tauftauf.core.supervisor import TICKET_HANDLES, take_ticket

    limit(tmp_path, 1)
    sup = make(tmp_path, Gate())
    fresh = take_ticket(sup.store.root)            # fresh start queued first
    acquired = threading.Event()
    errors = []

    def replay_start():
        try:
            with sup.running("health", replay=True) as release:
                release()
                acquired.set()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=replay_start)
    thread.start()
    try:
        assert acquired.wait(5), "pending replay waited behind an earlier fresh ticket"
    finally:
        thread.join(5)
        for handle in list(TICKET_HANDLES):
            if handle.name == str(fresh):
                handle.close()
        TICKET_HANDLES.clear()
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


def test_a_start_at_the_slot_cap_keeps_its_ticket_and_goes_first(tmp_path):
    """A waiter blocked at the slot cap holds its queue ticket, and the older waiter wins.

    Releasing the ticket at the cap (44adf51e9) made every waiting start retake
    ticket #1 on each pass, so slot handoff was a polling race: 2026-12-19 docs
    waited 26 min with no select while 16 younger starts were given slots.
    """
    import time
    from mishe_tauftauf.core.supervisor import TICKET_HANDLES

    limit(tmp_path, 1)

    class Ordered:
        def __init__(self):
            self.roles = []
            self.holding = threading.Event()
            self.release = threading.Event()

        def run(self, dispatch):
            self.roles.append(dispatch.role)
            if dispatch.role == "genome":
                self.holding.set()
                self.release.wait(10)
            return WorkerResult(outcome="completed", detail="ok")

    worker = Ordered()
    sup = Supervisor(store=DispatchStore(tmp_path / "dispatch"),
                     registry=StaticRoleRegistry(ROLES), worker=worker, lock_timeout=5.0)
    errors = []
    baseline = len(TICKET_HANDLES)
    first = run_in_thread(sup, "genome", "k1", errors)
    assert worker.holding.wait(5)

    early = run_in_thread(sup, "health", "k2", errors)   # queues behind the full cap
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len(TICKET_HANDLES) <= baseline:
        time.sleep(0.01)
    assert len(TICKET_HANDLES) == baseline + 1, "the waiter at the cap must keep its queue ticket"

    late = run_in_thread(sup, "docs", "k3", errors)      # takes a higher ticket
    while time.monotonic() < deadline and len(TICKET_HANDLES) < baseline + 2:
        time.sleep(0.01)

    worker.release.set()                                 # the only slot frees
    for thread in (first, early, late):
        thread.join(10)
    assert not errors
    assert worker.roles == ["genome", "health", "docs"]
    # Queue position ends with the waits; no ticket is left behind.
    assert len(TICKET_HANDLES) == baseline


def test_a_start_blocked_on_the_role_lock_drops_its_queue_ticket(tmp_path, monkeypatch):
    """A ticket holder that hits the role lock must not stall starts behind it."""
    import fcntl
    from mishe_tauftauf.core import supervisor as supervisor_module

    limit(tmp_path, 1)
    gate = Gate()
    store = DispatchStore(tmp_path / "dispatch")
    sup = Supervisor(store=store, registry=StaticRoleRegistry(ROLES), worker=gate, lock_timeout=5.0)
    errors = []
    first = run_in_thread(sup, "health", "k1", errors)
    assert gate.started.acquire(timeout=5)

    sibling = store.role_lock_path("genome").open("a+")
    ticket_taken, sibling_running = threading.Event(), threading.Event()

    def sibling_start():
        ticket_taken.wait(5)
        fcntl.flock(sibling.fileno(), fcntl.LOCK_EX)
        sibling_running.set()

    sibling_thread = threading.Thread(target=sibling_start)
    sibling_thread.start()
    try:
        real_take = supervisor_module.take_ticket

        def take_then_sibling_runs(directory, **kwargs):
            ticket = real_take(directory)
            # The same role starts and takes the role lock right after this
            # start queued at the slot cap.
            ticket_taken.set()
            return ticket

        monkeypatch.setattr(supervisor_module, "take_ticket", take_then_sibling_runs)
        genome = run_in_thread(sup, "genome", "k2", errors)
        assert sibling_running.wait(5)
        gate.release.set()                       # the only slot frees; genome is role-blocked
        first.join(10)
        docs = run_in_thread(sup, "docs", "k3", errors)
        docs.join(1.0)
        assert not docs.is_alive(), "docs must not queue behind a role-blocked ticket holder"
    finally:
        ticket_taken.set()
        sibling_thread.join(5)
        fcntl.flock(sibling.fileno(), fcntl.LOCK_UN)
        sibling.close()
        gate.release.set()
    for thread in (first, genome, docs if 'docs' in locals() else None):
        if thread is not None:
            thread.join(10)
    assert not errors


def test_a_start_that_times_out_at_the_slot_cap_releases_its_ticket(tmp_path):
    """Giving up at the cap drops the queue ticket; a leaked live ticket would block later starts."""
    from mishe_tauftauf.core.supervisor import TICKET_HANDLES

    limit(tmp_path, 1)
    gate = Gate()
    sup = make(tmp_path, gate, timeout=0.3)
    errors = []
    baseline = len(TICKET_HANDLES)
    first = run_in_thread(sup, "genome", "k1", errors)
    assert gate.started.acquire(timeout=5)
    with pytest.raises(DispatchBusy):
        sup.dispatch("health", "k2")   # times out while genome holds the only slot
    assert len(TICKET_HANDLES) == baseline, "a timed-out start must not keep its ticket"
    gate.release.set()
    first.join(10)
    assert not errors

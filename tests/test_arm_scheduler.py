import fcntl
import time


from fnmatch import fnmatchcase
from mishe_tauftauf import arm

class FakeRun:
    def __init__(self, listed=""):
        self.calls = []
        self.listed = listed

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        stdout = self.listed if argv[:4] == ["systemctl", "--user", "list-units", "--type=timer"] else ""
        if argv[:4] == ["systemctl", "--user", "list-units", "--type=timer"]:
            stdout = "".join(line for line in stdout.splitlines(keepends=True)
                             if line.strip() and fnmatchcase(line.split()[0], argv[-1]))

        class Done:
            returncode = 0
            stderr = b""

        done = Done()
        done.stdout = stdout
        return done


def test_each_arm_gets_a_fresh_unit_name(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"])
    arm.systemd_scheduler(2_000_000_100.0, command=["python", "due"])
    names = [next(a[len("--unit="):] for a in c if a.startswith("--unit="))
             for c in fake.calls if c[0] == "systemd-run"]
    assert len(names) == 2
    assert names[0] != names[1]
    assert all(n.startswith("mishe-next-due-") for n in names)


def test_arm_never_reuses_the_running_due_service_name(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"])
    unit = next(a for c in fake.calls if c[0] == "systemd-run" for a in c if a.startswith("--unit="))
    assert unit != f"--unit={arm.timer_base(None)}"


def test_earlier_pending_timers_are_stopped_before_rearm(monkeypatch):
    listed = "mishe-next-due-local-aaaa1111.timer loaded active waiting\n"
    fake = FakeRun(listed=listed)
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"])
    stops = [c[-1] for c in fake.calls if c[:3] == ["systemctl", "--user", "stop"]]
    assert "mishe-next-due-local-aaaa1111.timer" in stops
    assert stops.index("mishe-next-due-local-aaaa1111.timer") < next(
        i for i, c in enumerate(fake.calls) if c[0] == "systemd-run")


def test_none_only_removes_pending_timers(monkeypatch):
    fake = FakeRun(listed="mishe-next-due-local-aaaa1111.timer loaded active waiting\n")
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(None, command=["python", "due"])
    assert not any(c[0] == "systemd-run" for c in fake.calls)
    assert ["systemctl", "--user", "stop", "mishe-next-due-local-aaaa1111.timer"] in fake.calls




def test_timer_name_and_glob_are_plant_scoped(monkeypatch):
    fake = FakeRun(listed="mishe-next-due-deadbeef-aaaa1111.timer loaded active waiting\n"
                          "mishe-next-due-cafebabe-bbbb2222.timer loaded active waiting\n")
    monkeypatch.setattr(arm.subprocess, "run", fake)
    command = ["python", "-m", "mishe_tauftauf", "--home", "/site/us", "due"]
    arm.systemd_scheduler(2_000_000_000.0, command=command)
    base = arm.timer_base("/site/us")
    unit = next(a for c in fake.calls if c[0] == "systemd-run" for a in c if a.startswith("--unit="))
    assert unit.startswith(f"--unit={base}-")
    globs = [c[-1] for c in fake.calls
             if c[:4] == ["systemctl", "--user", "list-units", "--type=timer"]]
    assert globs == [f"{base}-*.timer"] * 2   # the read-only fast path, then the recheck under the lock


def test_without_home_keeps_the_untagged_name(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"])
    unit = next(a for c in fake.calls if c[0] == "systemd-run" for a in c if a.startswith("--unit="))
    assert unit.startswith("--unit=mishe-next-due-local-")


def test_untagged_arm_never_stops_a_tagged_neighbour_timer(monkeypatch):
    """A plain arm has no --home; its glob must not match another plant's tagged timer."""
    fake = FakeRun(listed="mishe-next-due-deadbeef-aaaa1111.timer loaded active waiting\n")
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"])
    stops = [c[-1] for c in fake.calls if c[:3] == ["systemctl", "--user", "stop"]]
    assert "mishe-next-due-deadbeef-aaaa1111.timer" not in stops
    globs = [c[-1] for c in fake.calls
             if c[:4] == ["systemctl", "--user", "list-units", "--type=timer"]]
    assert globs and all("deadbeef" not in g and "mishe-next-due-*.timer" not in g for g in globs)


def calendar_of(fake):
    call = next(c for c in fake.calls if c[0] == "systemd-run")
    return next(a[len("--on-calendar="):] for a in call if a.startswith("--on-calendar="))


def test_an_overdue_target_retries_on_a_backoff_not_every_second(monkeypatch):
    # After a long outage every intention is overdue; re-arming for now+1 s spun the plant at several
    # refused wake requests per second (2026-11-05 22:33-22:42Z: 3-5 per second, 3700 start-limit refusals/hour).
    import time
    from datetime import datetime, timezone
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    now = time.time()
    arm.systemd_scheduler(now - 20000, command=["python", "due"])
    moment = datetime.strptime(calendar_of(fake), "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
    wait = moment.timestamp() - now
    assert arm.OVERDUE_RETRY_SECONDS - 3 <= wait <= arm.OVERDUE_RETRY_SECONDS + 3
    assert arm.OVERDUE_RETRY_SECONDS >= 60


def test_a_near_future_target_keeps_its_precision(monkeypatch):
    import time
    from datetime import datetime, timezone
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    now = time.time()
    arm.systemd_scheduler(now + 30, command=["python", "due"])
    moment = datetime.strptime(calendar_of(fake), "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
    assert 27 <= moment.timestamp() - now <= 33


def test_an_imminent_target_is_not_pushed_out_by_the_backoff(monkeypatch):
    import time
    from datetime import datetime, timezone
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    now = time.time()
    arm.systemd_scheduler(now + 0.4, command=["python", "due"])
    moment = datetime.strptime(calendar_of(fake), "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
    assert 0 <= moment.timestamp() - now <= 3


def test_scheduled_return_uses_callers_source_pin_and_plant_slice(monkeypatch):
    from pathlib import Path
    fake=FakeRun();monkeypatch.setattr(arm.subprocess,"run",fake)
    arm.systemd_scheduler(2_000_000_000.0,command=["python","due"])
    call=next(c for c in fake.calls if c[0]=="systemd-run")
    assert "--setenv=PYTHONPATH="+str(Path(arm.__file__).resolve().parents[1]) in call
    assert "--slice=mishe-plants.slice" in call


def test_the_due_service_is_a_bounded_oneshot(monkeypatch):
    # 2026-11-16 04:36Z: the promotion drain caught a running next-due service whose
    # systemd-run default Type=simple is "unbounded" to consumer_fence; the pin rolled
    # back and the rollback probe failed the same way. The due handler fires every
    # OVERDUE_RETRY_SECONDS while a role is owed, so the overlap is likely, not rare.
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"])
    call = next(c for c in fake.calls if c[0] == "systemd-run")
    assert "--service-type=oneshot" in call


def test_a_refused_systemd_run_surfaces_the_manager_error(monkeypatch):
    """DM 299366: the armer swallowed stderr, so a failed arm could not be diagnosed."""
    class Refused:
        returncode = 1
        stderr = b"Failed to start transient unit: Unit is bound to an existing unit"
        stdout = b""

    monkeypatch.setattr(arm.subprocess, "run", lambda argv, **kwargs: Refused())
    try:
        arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"])
        raise AssertionError("a refused arm must raise, not pass silently")
    except RuntimeError as exc:
        assert "rc=1" in str(exc) and "bound to an existing unit" in str(exc), str(exc)


def test_concurrent_rearms_serialise_so_no_arm_cancels_its_peer(monkeypatch, tmp_path):
    """Two arms racing must not interleave their stop/start.

    2026-11-11: producers ending in the same second each re-armed the next-due timer; B's
    ``systemctl stop`` caught A's still-pending start job and cancelled it, so A's
    ``systemd-run`` returned rc=1 "Job ... canceled" (delivery-requests 00:52:46Z,
    household-daylight 01:50:07Z). The lock file must make each replace atomic.
    """
    import threading
    import time

    lock = tmp_path / "next-due.lock"
    entered = threading.Event()   # a fresh timer start is in flight
    release = threading.Event()   # let that arm finish
    log = []
    log_lock = threading.Lock()

    class GatedRun:
        def __call__(self, argv, **kwargs):
            with log_lock:
                log.append((threading.current_thread().name, tuple(argv[:3])))
            if argv[0] == "systemd-run":
                entered.set()
                release.wait(5)

            class Done:
                returncode = 0
                stderr = b""
                stdout = ""

            return Done()

    monkeypatch.setattr(arm.subprocess, "run", GatedRun())

    def arm_once():
        arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"], lock=lock)

    first = threading.Thread(target=arm_once, name="a")
    first.start()
    assert entered.wait(5), "the first arm never reached its fresh timer"
    second = threading.Thread(target=arm_once, name="b")
    second.start()
    time.sleep(0.2)                                  # b is contending for the lock
    # b may run its read-only queries before the lock; it must not reach the mutating start.
    assert not any(name == "b" and argv[0] == "systemd-run" for name, argv in log), \
        "b started a timer before the first arm released the lock"
    release.set()
    first.join(5)
    second.join(5)
    assert not first.is_alive() and not second.is_alive()
    # Every mutating call is serialised: all of a's stop/start precede all of b's.
    mutating = [(name, argv) for name, argv in log if argv[0] in ("systemd-run",)
                or argv[:3] == ("systemctl", "--user", "stop")]
    assert [name for name, _ in mutating] == sorted(name for name, _ in mutating)
    assert {name for name, _ in mutating} == {"a", "b"}


def test_a_lock_timeout_with_a_timer_already_covering_the_target_is_not_a_failure(monkeypatch, tmp_path):
    """2026-12-12 18:44Z: producers failed on next-due.lock while peers handed it to each other.

    The signal was already written and only this re-arm failed. When a pending timer already fires
    no later than the target, the arm that won the lock did the same job, so the timeout is not a
    unit failure. Without such a timer the timeout must still raise.
    """
    import time
    lock = tmp_path / "next-due.lock"
    holder = lock.open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    monkeypatch.setattr(arm, "LOCK_WAIT_SECONDS", 0.3)
    target = time.time() + 600
    covered = _listing(_row(30, "mishe-next-due-local-aaaa1111.timer"))
    listed = [""]
    peer_arms = [True]
    listings = [0]

    def run(argv, **kwargs):
        # A peer arms while this waiter sleeps on the lock: the pre-lock listing is empty and
        # only a listing read after the wait sees the peer's timer.
        if argv[:3] == ["systemctl", "--user", "list-units"]:
            listings[0] += 1
            if peer_arms[0] and listings[0] > 1:
                listed[0] = covered
        return TimerListing(listed[0])(argv, **kwargs)

    monkeypatch.setattr(arm.subprocess, "run", run)
    try:
        # No timer at first, a covering one by the time the wait times out: not a failure.
        arm.systemd_scheduler(target, command=["python", "due"], lock=lock)
        peer_arms[0] = False
        listed[0] = ""
        try:
            arm.systemd_scheduler(target, command=["python", "due"], lock=lock)
        except TimeoutError:
            pass
        else:
            raise AssertionError("an uncovered lock timeout must still fail the arm")
    finally:
        holder.close()


def test_a_lock_timeout_retries_once_for_a_peer_arm_that_finishes_just_after_the_timeout(monkeypatch, tmp_path):
    """2026-12-25 18:25Z: large-load-gate timed out 1 s after the arm peer acquired the lock,
    before its systemd-run had created the timer (#317876). One short retry lets the peer finish:
    the recheck under the lock sees the covering timer and returns without starting another one."""
    import time
    lock = tmp_path / "next-due.lock"
    holder = lock.open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    monkeypatch.setattr(arm, "LOCK_WAIT_SECONDS", 0.15)
    monkeypatch.setattr(arm, "LOCK_RETRY_SECONDS", 1.0)
    target = time.time() + 600
    covered = _listing(_row(30, "mishe-next-due-local-aaaa1111.timer"))
    fake = TimerListing(covered)
    state = {"listings": 0}

    def run(argv, **kwargs):
        if argv[:4] == ["systemctl", "--user", "list-units", "--type=timer"]:
            state["listings"] += 1
            # The pre-lock listing and the timeout recheck see nothing; the peer's arm completes
            # during the recheck (it releases the lock and its timer appears on the next listing).
            if state["listings"] <= 2:
                if state["listings"] == 2:
                    holder.close()

                class Empty:
                    returncode = 0
                    stdout = ""
                    stderr = b""

                return Empty()
        return fake(argv, **kwargs)

    monkeypatch.setattr(arm.subprocess, "run", run)
    try:
        arm.systemd_scheduler(target, command=["python", "due"], lock=lock)
    finally:
        holder.close()
    assert state["listings"] >= 3
    assert not any(c[:3] == ["systemctl", "--user", "stop"] for c in fake.calls)
    assert not any(c[0] == "systemd-run" for c in fake.calls)


class _Clock:
    """A time proxy whose ``time()`` advances through a fixed sequence (other attrs delegate)."""
    def __init__(self, *stamps):
        self.stamps = list(stamps)

    def time(self):
        return self.stamps.pop(0) if len(self.stamps) > 1 else self.stamps[0]

    def __getattr__(self, name):
        return getattr(time, name)


def test_a_queued_arm_does_not_replace_a_peers_overdue_retry_timer(monkeypatch, tmp_path):
    """2026-12-24 08:47-08:48Z: 11 timers started in 19 s and 3 producers failed to arm.

    An overdue target retries at ``now + OVERDUE_RETRY_SECONDS``. A producer that queued on
    next-due.lock compared the peer's timer (armed from a later ``now``) against its stale entry
    ``when``, judged it uncovered and stopped/replaced it, cascading replacements until late
    waiters hit LOCK_WAIT_SECONDS. The recheck must use the target recomputed at the current clock.
    """
    monkeypatch.setattr(arm, "time", _Clock(1_000_000.0, 1_000_025.0))
    from datetime import datetime, timezone
    peer_instant = datetime.fromtimestamp(1_000_125.0, timezone.utc)
    peer = _listing(f"{peer_instant:%a %Y-%m-%d %H:%M:%S} UTC 0s - - "
                    "mishe-next-due-local-aaaa1111.timer")
    fake = TimerListing(peer)
    monkeypatch.setattr(arm.subprocess, "run", fake)
    lock = tmp_path / "next-due.lock"
    arm.systemd_scheduler(1_000_000.0 - 60, command=["python", "due"], lock=lock)
    assert not any(c[0] == "systemd-run" for c in fake.calls)
    assert not any(c[:3] == ["systemctl", "--user", "stop"] for c in fake.calls)


def test_a_lock_timeout_rechecks_with_the_clocks_current_overdue_target(monkeypatch, tmp_path):
    """The same stale comparison in the timeout branch failed producers whose signal was written."""
    import fcntl
    monkeypatch.setattr(arm, "time", _Clock(1_000_000.0, 1_000_025.0))
    monkeypatch.setattr(arm, "LOCK_WAIT_SECONDS", 0.1)
    from datetime import datetime, timezone
    peer_instant = datetime.fromtimestamp(1_000_125.0, timezone.utc)
    peer = TimerListing(_listing(f"{peer_instant:%a %Y-%m-%d %H:%M:%S} UTC 0s - - "
                                 "mishe-next-due-local-aaaa1111.timer"))
    listings = [0]

    def run(argv, **kwargs):
        if argv[:4] == ["systemctl", "--user", "list-units", "--type=timer"]:
            listings[0] += 1
            if listings[0] == 1:                 # nothing armed before the wait
                class Empty:
                    returncode = 0
                    stdout = ""
                    stderr = b""
                return Empty()
        return peer(argv, **kwargs)

    monkeypatch.setattr(arm.subprocess, "run", run)
    lock = tmp_path / "next-due.lock"
    holder = lock.open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        arm.systemd_scheduler(1_000_000.0 - 60, command=["python", "due"], lock=lock)
    finally:
        holder.close()
    assert not any(c[0] == "systemd-run" for c in peer.calls)

def test_wedged_replacement_lock_fails_fast_with_diagnostic(monkeypatch, tmp_path):
    """A dead holder must not kill every arming producer at systemd's 60 s start timeout."""
    lock = tmp_path / "next-due.lock"
    holder = lock.open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    monkeypatch.setattr(arm, "LOCK_WAIT_SECONDS", 0.2)
    calls = []
    fake = FakeRun(listed="mishe-next-due-local-aaaa1111.timer loaded active waiting\n")
    monkeypatch.setattr(arm.subprocess, "run", lambda argv, **kw: (calls.append(argv), fake(argv, **kw))[1])
    try:
        started = time.monotonic()
        try:
            arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"], lock=lock)
        except TimeoutError as exc:
            assert "next-due.lock" in str(exc) and "0.2s" in str(exc)
        else:
            raise AssertionError("a wedged lock must fail, not arm")
        assert time.monotonic() - started < 2
        # The pre-lock listing may have run; no stop or start may happen outside the lock.
        assert not any(c[0] == "systemd-run" or c[:3] == ["systemctl", "--user", "stop"] for c in calls)
    finally:
        holder.close()


def test_lock_timeout_names_the_holder(monkeypatch, tmp_path):
    """A timeout must say which process held the lock, so the next incident is attributable."""
    lock = tmp_path / "next-due.lock"
    with arm.replacement_lock(lock):
        pass                                   # a holder that wrote its record and released
    holder = lock.open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    holder.seek(0)
    holder.truncate()
    holder.write("pid=4242 since=2026-12-06T21:51:00Z argv=produce ci\n")
    holder.flush()
    monkeypatch.setattr(arm, "LOCK_WAIT_SECONDS", 0.1)
    try:
        try:
            with arm.replacement_lock(lock):
                raise AssertionError("a held lock must time out")
        except TimeoutError as exc:
            assert "pid=4242" in str(exc) and "produce ci" in str(exc)
    finally:
        holder.close()


def test_replacement_lock_proceeds_after_holder_releases(tmp_path):
    """Bounded polling must still serialise a contending arm behind the holder."""
    import threading

    lock = tmp_path / "next-due.lock"
    holder = lock.open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    entered = []
    done = threading.Event()

    def arm_once():
        try:
            with arm.replacement_lock(lock):
                entered.append(True)
        finally:
            done.set()

    thread = threading.Thread(target=arm_once)
    thread.start()
    time.sleep(0.1)
    assert not entered
    holder.close()
    assert done.wait(2)
    thread.join(2)
    assert entered == [True]


def _listing(*rows):
    return "\n".join(rows) + "\n"


def _row(seconds_from_now, name):
    import time
    from datetime import datetime, timezone
    when = datetime.fromtimestamp(time.time() + seconds_from_now, timezone.utc)
    return f"{when:%a %Y-%m-%d %H:%M:%S} UTC {seconds_from_now}s - - {name}"


class TimerListing:
    """Answers the batched ``show`` calls from a canned timer listing and records every call.

    ``env`` is the PYTHONPATH the pending timers' services report (default: this release's source).
    The listing rows carry each timer's NEXT instant, served back as NextElapseUSecRealtime.
    """

    def __init__(self, listing, env=None):
        self.listing = listing
        self.env = env if env is not None else "PYTHONPATH=" + arm._source_root()
        self.calls = []
        self.next_by_timer = {}
        for line in listing.splitlines():
            parts = line.split()
            if len(parts) >= 6:
                # Row: "<Dow> <date> <time> UTC <left> - - <timer>"; NEXT is the first 5 tokens.
                self.next_by_timer[parts[-1]] = " ".join(parts[:4])

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)

        class Done:
            returncode = 0
            stderr = b""
        done = Done()
        if argv[:3] == ["systemctl", "--user", "list-timers"]:
            done.stdout = self.listing
        elif argv[:4] == ["systemctl", "--user", "list-units", "--type=timer"]:
            names = [line.split()[-1] for line in self.listing.splitlines() if line.strip()]
            done.stdout = "".join(f"{name} loaded active waiting\n" for name in names
                                  if fnmatchcase(name, argv[-1]))
        elif argv[:3] == ["systemctl", "--user", "show"] and "Triggers" in argv:
            units_argv = [a for a in argv[3:] if not a.startswith("-") and a != "Id,Triggers,NextElapseUSecRealtime" and a != "Id,Triggers"]
            blocks = []
            for name in units_argv:
                blocks.append(f"NextElapseUSecRealtime={self.next_by_timer.get(name, '')}")
                blocks.append(f"Id={name}")
                blocks.append(f"Triggers={name.replace('.timer', '.service')}")
                blocks.append("")
            done.stdout = "\n".join(blocks)
        elif argv[:3] == ["systemctl", "--user", "show"] and "Environment" in argv:
            units_argv = [a for a in argv[3:] if not a.startswith("-") and a != "Id,Environment"]
            blocks = []
            for name in units_argv:
                blocks.append(f"Environment={self.env}")
                blocks.append(f"Id={name}")
                blocks.append("")
            done.stdout = "\n".join(blocks)
        elif argv[:3] == ["systemctl", "--user", "show"]:
            units_argv = [a for a in argv[3:] if not a.startswith("-")]
            blocks = []
            for name in units_argv:
                if name.endswith(".timer"):
                    blocks.append(f"NextElapseUSecRealtime={self.next_by_timer.get(name, '')}")
                    blocks.append(f"Id={name}")
                    blocks.append(f"Triggers={name.replace('.timer', '.service')}")
                segments = name.split()
                if segments and segments[0].endswith(".service"):
                    blocks.append(f"Environment={self.env}")
                    blocks.append(f"Id={name}")
                blocks.append("")
            done.stdout = "\n".join(blocks)
        else:
            done.stdout = ""
        return done


def test_overdue_target_keeps_a_retry_already_due_in_the_window(monkeypatch):
    import time
    fake = TimerListing(_listing(_row(60, "mishe-next-due-local-aaaa1111.timer")))
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(time.time() - 3600, command=["python", "due"])
    assert not any(c[:3] == ["systemctl", "--user", "stop"] for c in fake.calls)
    assert not any(c[0] == "systemd-run" for c in fake.calls)


def test_overdue_target_replaces_an_in_window_retry_armed_by_an_older_release(monkeypatch):
    # The c14bac1f move observe failed on this: a retry due in the window, armed under the old pin, was kept.
    import time
    fake = TimerListing(_listing(_row(60, "mishe-next-due-local-9bb6d573d265.timer")),
                        env="PYTHONPATH=/home/x/releases/422912216/src MISHE_WORKLOAD_SLICE=mishe-plants.slice")
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(time.time() - 3600, command=["python", "due"])
    assert ["systemctl", "--user", "stop", "mishe-next-due-local-9bb6d573d265.timer"] in fake.calls
    assert any(c[0] == "systemd-run" for c in fake.calls)


def test_overdue_target_replaces_a_retry_later_than_the_window(monkeypatch):
    import time
    fake = TimerListing(_listing(_row(3000, "mishe-next-due-local-aaaa1111.timer")))
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(time.time() - 3600, command=["python", "due"])
    assert ["systemctl", "--user", "stop", "mishe-next-due-local-aaaa1111.timer"] in fake.calls
    assert any(c[0] == "systemd-run" for c in fake.calls)


def test_unparseable_listing_falls_back_to_replacement(monkeypatch):
    import time
    fake = TimerListing(_listing("n/a n/a n/a n/a mishe-next-due-local-aaaa1111.timer"))
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(time.time() - 3600, command=["python", "due"])
    assert any(c[0] == "systemd-run" for c in fake.calls)


def test_a_future_target_keeps_a_pending_timer_that_fires_sooner(monkeypatch):
    # Every producer signal write arms; replacing the pending timer each time restarted it every few
    # seconds with the same NEXT (measured 2026-11-18 09:09Z: the unit name changed at every 5 s
    # sample, NEXT still 30-45 s out). A timer that fires at or before the target already covers it:
    # it fires once, and the due handler re-arms to whatever is then earliest.
    import time
    fake = TimerListing(_listing(_row(30, "mishe-next-due-local-aaaa1111.timer")))
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(time.time() + 600, command=["python", "due"])
    assert not any(c[0] == "systemd-run" for c in fake.calls)
    assert not any(c[:3] == ["systemctl", "--user", "stop"] for c in fake.calls)


def test_a_pending_timer_later_than_the_target_is_replaced(monkeypatch):
    import time
    fake = TimerListing(_listing(_row(600, "mishe-next-due-local-aaaa1111.timer")))
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(time.time() + 30, command=["python", "due"])
    assert ["systemctl", "--user", "stop", "mishe-next-due-local-aaaa1111.timer"] in fake.calls
    assert any(c[0] == "systemd-run" for c in fake.calls)


def test_a_pending_timer_armed_by_an_older_release_is_replaced_for_a_future_target(monkeypatch):
    # The c14bac1f guard applied to every keep, not only the overdue retry: an old-pin timer kept
    # across a pin move would run old code at the new target.
    import time
    fake = TimerListing(_listing(_row(30, "mishe-next-due-local-9bb6d573d265.timer")),
                        env="PYTHONPATH=/home/x/releases/422912216/src MISHE_WORKLOAD_SLICE=mishe-plants.slice")
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(time.time() + 600, command=["python", "due"])
    assert ["systemctl", "--user", "stop", "mishe-next-due-local-9bb6d573d265.timer"] in fake.calls
    assert any(c[0] == "systemd-run" for c in fake.calls)


def test_an_old_handler_arms_the_pin_not_its_own_release(monkeypatch, tmp_path):
    # 2026-11-18 08:06Z rollout of f8004457: the last writer named the replaced release, so the probe
    # saw a pending timer on the old pin and rolled the move back.
    pin = tmp_path / "releases" / ("a" * 40) / "src"
    (pin / "mishe_tauftauf").mkdir(parents=True)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "current").symlink_to(pin.parent)
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"],
                          source=arm.pin_source(str(tmp_path)))
    env = next(a for c in fake.calls if c[0] == "systemd-run"
               for a in c if a.startswith("--setenv=PYTHONPATH="))
    assert env == "--setenv=PYTHONPATH=" + str(pin.resolve())
    assert env != "--setenv=PYTHONPATH=" + arm._source_root()


def test_pin_source_is_this_release_when_the_pointer_names_nothing(tmp_path):
    assert arm.pin_source(str(tmp_path)) == arm._source_root()
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "current").symlink_to(tmp_path / "gone")
    assert arm.pin_source(str(tmp_path)) == arm._source_root()


def test_overdue_target_keeps_an_in_window_retry_armed_by_the_pin(monkeypatch, tmp_path):
    import time
    pin = str((tmp_path / "src").resolve())
    fake = TimerListing(_listing(_row(60, "mishe-next-due-local-aaaa1111.timer")),
                        env="PYTHONPATH=" + pin + " MISHE_WORKLOAD_SLICE=mishe-plants.slice")
    monkeypatch.setattr(arm.subprocess, "run", fake)
    arm.systemd_scheduler(time.time() - 3600, command=["python", "due"], source=pin)
    assert not any(c[0] == "systemd-run" for c in fake.calls)

def test_a_burst_of_no_op_arms_does_not_time_out_on_the_lock(monkeypatch, tmp_path):
    """Many producers re-arming the same pending timer must all get the lock in time.

    2026-12-07: a no-op arm (pending timer already fires in time) held next-due.lock for its whole
    systemctl query sequence, so a burst of concurrent signal writes queued behind the lock and
    timed out at LOCK_WAIT_SECONDS (17 "arming skipped" in 24 h, audio-listener-coverage RED
    19:02-19:31Z). The no-op decision now runs before the lock.

    Each slow systemctl call is simulated at 50 ms (real list-timers takes 0.16-0.83 s). A no-op
    arm made four such calls while holding the lock. With a 1 s wait, 25 concurrent no-op arms
    (about 5 s of serial lock time) must not time out, and exactly the one pending timer must remain.
    """
    import threading

    fake = TimerListing(_listing(_row(30, "mishe-next-due-local-aaaa1111.timer")))

    def slow(argv, **kwargs):
        time.sleep(0.05)
        return fake(argv, **kwargs)

    monkeypatch.setattr(arm.subprocess, "run", slow)
    monkeypatch.setattr(arm, "LOCK_WAIT_SECONDS", 1.0)
    lock = tmp_path / "next-due.lock"
    errors = []

    def arm_once():
        try:
            arm.systemd_scheduler(time.time() + 600, command=["python", "due"], lock=lock)
        except TimeoutError as exc:
            errors.append(str(exc))

    threads = [threading.Thread(target=arm_once) for _ in range(25)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors, f"{len(errors)} of 25 no-op arms timed out on the lock: {errors[0]}"
    assert not any(c[0] == "systemd-run" for c in fake.calls)   # nothing was replaced


def test_the_timer_base_carries_the_sites_own_prefix(tmp_path):
    # finest-tunes is plant tgft: its scheduler units are tgft-next-due-*, not ours
    # (doctor RED 2026-12-12: a sibling fork armed timers in the main plant's namespace).
    (tmp_path / "plant.json").write_text('{"prefix": "tgft"}', encoding="utf-8")
    assert arm.timer_base(tmp_path).startswith("tgft-next-due-")
    (tmp_path / "plant.json").write_text('{"prefix": "mishe"}', encoding="utf-8")
    assert arm.timer_base(tmp_path).startswith("mishe-next-due-")
    # The base is derived, never the module's main-plant name: a constant kept tgft
    # arming mishe-next-due-* in mishe-plants.slice (doctor RED, 2026-12-12).
    assert not hasattr(arm, "TIMER_UNIT")
    assert arm.timer_base(None) == "mishe-next-due-local"

def test_pending_timers_include_the_legacy_mishe_base_for_the_same_home_tag(monkeypatch):
    """A pre-prefix pin armed ``mishe-next-due-<tgft-tag>-*``; the tgft arm must stop it.

    tgft 2026-12-12: that legacy timer stayed pending on the old pin beside the tgft timer,
    failed the promotion's future-consumer check, and rolled the pin back. The home tag is
    the same, so the legacy base is this plant's own earlier scheduler, not a neighbour's.
    """
    calls = []
    listed = {"tgft-next-due-63b3547b-*.timer": "tgft-next-due-63b3547b-aaa.timer loaded active waiting\n",
              "mishe-next-due-63b3547b-*.timer": "mishe-next-due-63b3547b-bbb.timer loaded active waiting\n"}
    def fake(args, **kw):
        calls.append(args)
        out = listed.get(args[-1], "")
        return type("R", (), {"stdout": out, "returncode": 0, "stderr": ""})()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    names = arm._pending_timers("tgft-next-due-63b3547b")
    assert names == ["mishe-next-due-63b3547b-bbb.timer", "mishe-next-due-63b3547b.timer",
                     "tgft-next-due-63b3547b-aaa.timer", "tgft-next-due-63b3547b.timer"]

def test_an_unbound_site_keeps_the_main_plant_prefix(tmp_path):
    assert arm.timer_base(tmp_path).startswith("mishe-next-due-")


def test_due_timer_exports_the_site_home_it_will_wake(monkeypatch):
    """The transient due service must carry the site home, or wake.systemd_starter falls back
    to the main plant's prefix and starts mishe-wake@ROLE for another plant's roles."""
    fake = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake)
    command = ["python", "-m", "mishe_tauftauf", "--home", "/site/gk", "due"]
    arm.systemd_scheduler(2_000_000_000.0, command=command)
    call = next(c for c in fake.calls if c[0] == "systemd-run")
    assert "--setenv=MISHE_SEED_HOME=/site/gk" in call
    # A home-less arm has no site to name and must not invent one.
    fake2 = FakeRun()
    monkeypatch.setattr(arm.subprocess, "run", fake2)
    arm.systemd_scheduler(2_000_000_000.0, command=["python", "due"])
    call2 = next(c for c in fake2.calls if c[0] == "systemd-run")
    assert not any(a.startswith("--setenv=MISHE_SEED_HOME=") for a in call2)

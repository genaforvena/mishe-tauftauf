import fcntl
import json
import os
from pathlib import Path
import sys
import signal
import subprocess
import time

import pytest

from mishe_tauftauf import recovery_io as recovery


def config():
    return {"interval": 10, "stable_seconds": 20, "deadline": 60,
            "render_slots": 1, "render_cooldown": 30, "probes": []}


def sample():
    return {"memory_full": 40., "io_full": 60., "available_ratio": .04}


def test_controller_runs_with_shared_seed_and_publication_locks_held(tmp_path):
    for name in (".seed.lock", ".publication.lock"):
        (tmp_path / name).touch()
    with (tmp_path / ".seed.lock").open("r+") as seed, (tmp_path / ".publication.lock").open("r+") as pub:
        fcntl.flock(seed, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(pub, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = time.monotonic()
        row = recovery.check(tmp_path, config(), observation=sample(), now=100)
        # The seed-lock probe waits its debounce window, then reports UNKNOWN; the controller must still finish.
        assert time.monotonic() - started < recovery.SEED_LOCK_WINDOW_SECONDS + 2
    assert row["capacity"]["limited"]
    assert row["functions"]["seed-lock"]["state"] == "UNKNOWN"
    assert list((tmp_path / "recovery/events").glob("*.json"))
    assert list((tmp_path / "recovery/outbox").glob("*.json"))


def test_identical_failure_does_not_generate_more_notifications(tmp_path):
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    before = set((tmp_path / "recovery/outbox").glob("*.json"))
    recovery.check(tmp_path, config(), observation=sample(), now=110)
    assert set((tmp_path / "recovery/outbox").glob("*.json")) == before


def test_failed_and_timed_out_probes_keep_original_output():
    row = recovery.run_probe([sys.executable, "-c", "print('original failure'); raise SystemExit(7)"], timeout=2)
    assert row["ok"] is False
    assert row["code"] == 7
    assert "original failure" in row["stdout"]
    started = time.monotonic()
    row = recovery.run_probe([sys.executable, "-c", "import time; print('started', flush=True); time.sleep(60)"], timeout=.1)
    assert time.monotonic() - started < 3
    assert row["ok"] is None
    assert "started" in row["stdout"]


def test_corrupt_state_is_retained_and_cannot_be_reported_healthy(tmp_path):
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    state = tmp_path / "recovery/state.json"
    state.write_text("{original torn state")
    with pytest.raises(ValueError):
        recovery.check(tmp_path, config(), observation=sample(), now=110)
    assert state.read_text() == "{original torn state"
    assert recovery.status(tmp_path, now=110)["state"] == "UNKNOWN"


def test_missing_stale_and_future_controller_never_read_green(tmp_path):
    assert recovery.status(tmp_path, now=100)["state"] == "UNKNOWN"
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    assert recovery.status(tmp_path, now=200)["state"] == "UNKNOWN"
    assert recovery.status(tmp_path, now=99)["state"] == "UNKNOWN"


def test_backup_requires_explicit_matching_acceptance(tmp_path):
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    row = recovery.check(tmp_path, config(), observation=sample(), now=161)
    assert row["functions"]["host-pressure"]["backup_requested"] == "genome"
    with pytest.raises(ValueError):
        recovery.accept_incident(tmp_path, "host-pressure", owner="witness", now=162)
    row = recovery.accept_incident(tmp_path, "host-pressure", owner="genome", now=162)
    assert row["functions"]["host-pressure"]["resolver"] == "genome"


def test_new_probe_does_not_close_from_an_unrelated_success(tmp_path):
    (tmp_path / ".seed.lock").touch()
    cfg = config()
    cfg["probes"] = [{"name": "provider", "owner": "health", "backup": "genome",
                      "argv": [sys.executable, "-c", "raise SystemExit(2)"], "timeout": 2}]
    row = recovery.check(tmp_path, cfg, observation=sample(), now=100)
    assert row["functions"]["provider"]["state"] == "FAILED"
    assert row["functions"]["seed-lock"]["state"] == "HEALTHY"


def test_guard_does_not_accept_three_field_or_invalid_function_state(tmp_path):
    root = tmp_path / "recovery"
    root.mkdir()
    (root / "state.json").write_text(json.dumps({"version": 1, "checked_at": 100, "state": "GREEN"}))
    assert recovery.status(tmp_path, now=100)["state"] == "UNKNOWN"


def test_admission_returns_explicit_unknown_on_defer_and_restores_original_command(tmp_path):
    from mishe_tauftauf import render_admission as admission
    cfg = config()
    recovery.check(tmp_path, cfg, observation=sample(), now=100)
    command = [sys.executable, "-c", "print('original renderer timestamp=99')"]
    first = admission.render(tmp_path, "health", command, now=100)
    assert first["code"] == 0
    second = admission.render(tmp_path, "health", command, now=101)
    assert second["code"] == 1
    assert second["stdout"].startswith("UNKNOWN")
    assert "timestamp=99" in second["stdout"]
    assert "cached_at=100" in second["stdout"]
    third = admission.render(tmp_path, "health", command, now=131)
    assert not third["stdout"].startswith("UNKNOWN")


def test_occupied_slot_is_nonblocking_and_cannot_fake_a_render(tmp_path):
    from mishe_tauftauf import render_admission as admission
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    slot = tmp_path / "recovery/render-slot-0.lock"
    with slot.open("a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        row = admission.render(tmp_path, "health", [sys.executable, "-c", "print('should not execute')"], now=100)
    assert row["stdout"].startswith("UNKNOWN")
    assert "should not execute" not in row["stdout"]


def test_large_gap_between_good_probes_cannot_prove_continuous_restoration(tmp_path):
    (tmp_path / ".seed.lock").touch()
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    clear = {"memory_full": 0., "io_full": 0., "available_ratio": .5}
    recovery.check(tmp_path, config(), observation=clear, now=110)
    row = recovery.check(tmp_path, config(), observation=clear, now=1000)
    assert row["capacity"]["limited"] is True


def test_renderer_retains_original_python_import_root(tmp_path, monkeypatch):
    from mishe_tauftauf import render_admission as admission
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    monkeypatch.setenv("PYTHONPATH", "/new/recovery/snapshot")
    monkeypatch.setenv("MISHE_RECOVERY_PREVIOUS_PYTHONPATH_SET", "x")
    monkeypatch.setenv("MISHE_RECOVERY_PREVIOUS_PYTHONPATH", "/original/runtime")
    row = admission.render(tmp_path, "health", [sys.executable, "-c", "import os; print(os.environ['PYTHONPATH'])"], now=100)
    assert row["stdout"].strip() == "/original/runtime"


def test_tampered_green_aggregate_does_not_hide_failed_function(tmp_path):
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    path = tmp_path / "recovery/state.json"
    row = json.loads(path.read_text())
    row["state"] = "GREEN"
    path.write_text(json.dumps(row))
    assert recovery.status(tmp_path, now=100)["state"] == "UNKNOWN"


@pytest.mark.parametrize("value", [[], None, 7, {"version": 1}])
def test_nonobject_or_incomplete_state_is_unknown(tmp_path, value):
    root = tmp_path / "recovery"
    root.mkdir()
    (root / "state.json").write_text(json.dumps(value))
    assert recovery.status(tmp_path, now=100)["state"] == "UNKNOWN"


def test_noisy_probe_has_a_production_bound_and_keeps_prefix():
    row = recovery.run_probe([sys.executable, "-c", "import os;\nwhile True: os.write(1,b'x'*8192)"], timeout=2, output_limit=16384)
    assert row["ok"] is None
    assert len(row["stdout"]) <= 16384
    assert "output limit" in row["stderr"]


def test_removing_a_probe_cannot_hide_its_open_failure(tmp_path):
    cfg = config()
    cfg["probes"] = [{"name": "provider", "owner": "health", "backup": "genome",
                      "argv": [sys.executable, "-c", "raise SystemExit(2)"], "timeout": 2}]
    recovery.check(tmp_path, cfg, observation=sample(), now=100)
    with pytest.raises(ValueError, match="coverage removed"):
        recovery.check(tmp_path, config(), observation=sample(), now=110)


def test_one_bad_notification_does_not_starve_later_events(tmp_path, monkeypatch):
    root = tmp_path / "recovery"
    recovery.event(root, {"first": "failure"}, recipients=["health"])
    recovery.event(root, {"second": "failure"}, recipients=["genome"])
    called = []
    def fail(argv, **kwargs):
        called.append(argv[-1])
        return {"ok": None, "code": None, "stdout": "", "stderr": "controlled timeout"}
    monkeypatch.setattr(recovery, "run_probe", fail)
    recovery.deliver(tmp_path)
    recovery.deliver(tmp_path)
    assert len(called) == 2 and called[0] != called[1]


def test_crash_between_receipt_and_unlink_does_not_wedge_the_outbox(tmp_path, monkeypatch):
    root = tmp_path / "recovery"
    recovery.event(root, {"first": "failure"}, recipients=["genome"])
    entry = next((root / "outbox").glob("*.json"))
    # The sentinel kill landed after the immutable receipt was saved, before the unlink.
    recovery.save(root / "delivered" / entry.name, dict(recovery.read_json(entry), receipt={"ok": True}), immutable=True)
    sent = []
    monkeypatch.setattr(recovery, "run_probe", lambda argv, **kw: sent.append(argv) or {"ok": True})
    recovery.deliver(tmp_path)                       # used to raise FileExistsError, every retry, forever
    assert not entry.exists() and sent == []         # finished the unlink; nothing re-sent
    # A receipt that names a different event is not proof of this one: keep the entry, say so.
    recovery.event(root, {"second": "failure"}, recipients=["health"])
    other = next((root / "outbox").glob("*.json"))
    recovery.save(root / "delivered" / other.name, {"event": "someone-else", "receipt": {"ok": True}}, immutable=True)
    recovery.deliver(tmp_path)
    assert other.exists() and "different event" in recovery.read_json(root / "delivery-last.json")["receipt"]["stderr"]


def test_conflicting_delivered_receipt_keeps_outbox_and_does_not_starve(tmp_path, monkeypatch):
    # Witness 131741 control: a negative receipt for the same event used to unlink the outbox.
    root = tmp_path / "recovery"
    recovery.event(root, {"first": "failure"}, recipients=["genome"])
    bad = next((root / "outbox").glob("*.json"))
    item = recovery.read_json(bad)
    recovery.save(root / "delivered" / bad.name, dict(item, receipt={"ok": False}), immutable=True)
    recovery.event(root, {"second": "failure"}, recipients=["health"])
    sent = []
    monkeypatch.setattr(recovery, "run_probe", lambda argv, **kw: sent.append(argv[-1]) or {"ok": True})
    recovery.deliver(tmp_path, limit=2)             # both entries in one pass; order is not the subject
    assert bad.exists() and "not a successful match" in recovery.read_json(root / "delivery-last.json")["receipt"]["stderr"]
    assert len(sent) == 1 and "to=health" in sent[0]   # the later event was delivered, not starved
    # Successful receipt addressed to a different recipient is also not proof of this delivery.
    other_root = tmp_path / "other" / "recovery"
    recovery.event(other_root, {"third": "failure"}, recipients=["genome"])
    entry = next((other_root / "outbox").glob("*.json"))
    wrong = dict(recovery.read_json(entry), recipient="health", receipt={"ok": True})
    recovery.save(other_root / "delivered" / entry.name, wrong, immutable=True)
    recovery.deliver(tmp_path / "other")
    assert entry.exists()


def test_evaluation_cannot_claim_success_with_missing_current_monitoring(tmp_path):
    root = tmp_path / "recovery"
    root.mkdir()
    recovery.save(root / "baseline.json", {"activated_at": 100, "samples": [{"memory_full": 40, "io_full": 60, "control_ok": False}]})
    (root / "samples.jsonl").write_text(json.dumps({"at": 110, "memory_full": 1, "io_full": 1, "control_ok": True}) + "\n")
    assert recovery.evaluate(tmp_path, now=200)["verdict"] == "UNKNOWN"


def test_original_renderer_is_bounded_when_its_wrapper_is_killed(tmp_path):
    pid_path = tmp_path / "renderer.pid"
    code = "import os,time; from pathlib import Path; Path(" + repr(str(pid_path)) + ").write_text(str(os.getpid())); time.sleep(60)"
    wrapper = "from mishe_tauftauf.recovery_io import run_probe; import sys; run_probe([sys.executable,'-c',sys.argv[1]],timeout=.5)"
    parent = subprocess.Popen([sys.executable, "-c", wrapper, code], start_new_session=True)
    try:
        # The marker is the renderer, which starts only after the wrapper imports
        # and the supervisor (a second Python) starts. Measured 2026-12-09 under
        # 32 busy loops: 0.7 to 17 s, while a bare python control was 0.1 to 1.1 s.
        # A 3 s bound failed on a loaded suite. The wait is a bound, not a delay.
        cutoff = time.monotonic() + 30
        while not pid_path.exists() and time.monotonic() < cutoff:
            time.sleep(.01)
        assert pid_path.exists()
        child = int(pid_path.read_text())
        parent.kill()
        parent.wait(timeout=2)
        def child_state():
            # The kernel may reap the child between any two reads: /proc/<pid> then vanishes (FileNotFoundError)
            # or the pid is already gone (ProcessLookupError), and a read racing the exit can come back short.
            try:
                fields = Path(f"/proc/{child}/stat").read_text().split()
            except (FileNotFoundError, ProcessLookupError):
                return None
            return fields[2] if len(fields) > 2 else None

        # Bounded poll, not a sleep: measured death 0.00 to 0.05 s under load on
        # 2026-12-09; the bound only covers a lagging supervisor.
        cutoff = time.monotonic() + 3
        state = child_state()
        while state not in (None, "Z") and time.monotonic() < cutoff:
            time.sleep(.02)
            state = child_state()
        assert state in (None, "Z")
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=2)


def test_real_outbox_publication_uses_prose_and_is_idempotent(tmp_path, monkeypatch):
    # The publisher runs mishe-tape in a child process; a disposable tmp_path has
    # no site bin, so name the built framer explicitly (MISHE_TAPE_BIN override).
    # Without a built binary the publish path cannot run: skip, do not fail.
    tape = os.environ.get("MISHE_TAPE_BIN") or str(Path(__file__).resolve().parents[1] / ".mishe-tauftauf" / "bin" / "mishe-tape")
    if not (os.path.isfile(tape) and os.access(tape, os.X_OK)):
        pytest.skip("no built mishe-tape: set MISHE_TAPE_BIN to exercise real outbox publication")
    monkeypatch.setenv("MISHE_TAPE_BIN", tape)
    from mishe_tauftauf.feed import Feed
    root = tmp_path / "recovery"
    recovery.event(root, {"at": 100, "function": {"name": "seed-lock", "state": "FAILED", "episode": 1, "resolver": "health"}}, recipients=["health"])
    recovery.deliver(tmp_path)
    assert not list((root / "outbox").glob("*.json"))
    recovery.deliver(tmp_path)
    entries = Feed(tmp_path).entries()
    assert len(entries) == 1
    assert entries[0].body.startswith("[dm] to=health\n")
    assert "seed-lock" in entries[0].body


def test_transient_pass_during_open_failure_does_not_create_a_notice_flood(tmp_path, monkeypatch):
    observed = {"ok": False, "seconds": .01}
    monkeypatch.setattr(recovery, "seed_lock_probe", lambda home: dict(observed))
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    initial = set((tmp_path / "recovery/outbox").glob("*.json"))
    observed["ok"] = True
    recovery.check(tmp_path, config(), observation=sample(), now=110)
    observed["ok"] = False
    recovery.check(tmp_path, config(), observation=sample(), now=120)
    assert set((tmp_path / "recovery/outbox").glob("*.json")) == initial


def test_renderer_slot_survives_wrapper_death_until_helper_exits(tmp_path):
    from mishe_tauftauf import render_admission as admission
    recovery.check(tmp_path, config(), observation=sample(), now=100)
    marker = tmp_path / "helper.pid"
    child = "import os,time;from pathlib import Path;Path(" + repr(str(marker)) + ").write_text(str(os.getpid()));time.sleep(60)"
    code = "from pathlib import Path;import sys;from mishe_tauftauf import render_admission as a;original=a.run_probe;a.run_probe=lambda argv,**kw:original(argv,timeout=30,**({'pass_fds':kw['pass_fds']} if 'pass_fds' in kw else {}));a.render(Path(sys.argv[1]),'health',[sys.executable,'-c',sys.argv[2]],now=100)"
    started = time.monotonic()
    wrapper = subprocess.Popen([sys.executable, "-c", code, str(tmp_path), child])
    try:
        # Starting a probe is several processes; under a loaded suite that is
        # seconds, not milliseconds. A 4 s bound was exceeded (delivery of
        # f660e2ff); measured 7.4 s at load ~35. Keep the wait long, then
        # report how long it actually took.
        cutoff = started + 30
        while not marker.exists() and time.monotonic() < cutoff:
            time.sleep(.01)
        assert marker.exists(), f"helper did not start within 30 s (waited {time.monotonic() - started:.1f} s; wrapper poll={wrapper.poll()})"
        pid = int(marker.read_text())
        def helper_alive():
            # The kernel may reap the pid between any two reads: /proc/<pid> then
            # vanishes (FileNotFoundError) or the read races the exit
            # (ProcessLookupError, CI 2026-12-13). Either means it is gone.
            try:
                return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
            except (FileNotFoundError, ProcessLookupError):
                return False
        wrapper.kill()
        wrapper.wait(timeout=2)
        row = admission.render(tmp_path, "genome", [sys.executable, "-c", "print('overlap')"], now=100)
        # The helper holds the inherited slot until the supervisor ends it on
        # wrapper death. Under a loaded suite that kill can already have
        # happened, so a free slot is only acceptable when the helper is gone;
        # a slot admitted while it lives would be the overlap bug. A refusal
        # must be slot occupancy, not a cooldown or policy deferral.
        if row["code"] == 0:
            assert not helper_alive()
        else:
            assert "all render slots occupied" in row["stdout"], row
        # The slot frees once the helper exits; under a loaded suite that can
        # take longer than a fixed sleep, so retry within a bounded deadline.
        cutoff = time.monotonic() + 10
        while True:
            # The retry must start past the 30 s cooldown that an admitted
            # genome probe starts (cooldowns are per role). Starting at 100 let a
            # quick marker leave the retry window (marker + 10 s) inside the
            # cooldown; the loaded run then deferred with "pressure cooldown".
            row = admission.render(tmp_path, "genome", [sys.executable, "-c", "print('recovered')"], now=131 + time.monotonic() - started)
            if row["code"] == 0 or time.monotonic() > cutoff:
                break
            time.sleep(.2)
        assert row["code"] == 0 and "recovered" in row["stdout"], row
    finally:
        if wrapper.poll() is None:
            wrapper.kill()
            wrapper.wait(timeout=2)


def test_wrapper_death_cannot_leave_a_detached_pipe_descendant(tmp_path):
    marker = tmp_path / "grandchild.pid"
    grandchild = "import os,time;from pathlib import Path;Path(" + repr(str(marker)) + ").write_text(str(os.getpid()));time.sleep(60)"
    # The supervisor kills the whole process group when the direct child exits,
    # so the child must stay alive until the grandchild has written its marker.
    # A fixed 0.4 s sleep let a loaded host kill the grandchild before it started.
    child = ("import os,subprocess,sys,time;subprocess.Popen([sys.executable,'-c',sys.argv[1]]);"
             "deadline=time.monotonic()+30\n"
             "while not os.path.exists(sys.argv[2]) and time.monotonic()<deadline: time.sleep(.02)\n"
             "time.sleep(60)")
    wrapper_code = "import sys;from mishe_tauftauf.recovery_io import run_probe;run_probe([sys.executable,'-c',sys.argv[1],sys.argv[2],sys.argv[3]],timeout=60)"
    started = time.monotonic()
    wrapper = subprocess.Popen([sys.executable, "-c", wrapper_code, child, grandchild, str(marker)])
    try:
        # See the helper-start note above: a loaded suite needs seconds.
        cutoff = started + 30
        while not marker.exists() and time.monotonic() < cutoff:
            time.sleep(.01)
        assert marker.exists(), f"grandchild did not start within 30 s (waited {time.monotonic() - started:.1f} s; wrapper poll={wrapper.poll()})"
        pid = int(marker.read_text())
        wrapper.kill()
        wrapper.wait(timeout=2)
        # The supervisor kills the group on parent death; under load that can
        # lag a fixed sleep, so wait for the verdict within a bounded deadline.
        def gone():
            try:
                return Path(f"/proc/{pid}/stat").read_text().split()[2] == "Z"
            except (FileNotFoundError, ProcessLookupError):
                return True
        cutoff = time.monotonic() + 10
        while not gone() and time.monotonic() < cutoff:
            time.sleep(.05)
        assert gone()
    finally:
        if wrapper.poll() is None:
            wrapper.kill();wrapper.wait(timeout=2)
        if marker.exists():
            try:os.kill(int(marker.read_text()), signal.SIGKILL)
            except ProcessLookupError:pass


def test_probe_cannot_notify_its_parent_services_watchdog(monkeypatch):
    monkeypatch.setenv("NOTIFY_SOCKET", "/tmp/parent-notification-socket")
    monkeypatch.setenv("WATCHDOG_PID", "42")
    monkeypatch.setenv("WATCHDOG_USEC", "100000")
    row = recovery.run_probe([sys.executable, "-c", "import os;print([k for k in ('NOTIFY_SOCKET','WATCHDOG_PID','WATCHDOG_USEC') if k in os.environ])"], timeout=2)
    assert row["ok"] is True and row["stdout"].strip() == "[]"


def test_deliberate_stall_stops_the_watchdog_keepalive(tmp_path, monkeypatch):
    """Wedged work must not look live: the keepalive follows a completed pass, not a timer."""
    passes = []
    started = []

    def check(home, cfg):
        passes.append(time.monotonic())
        if len(passes) == 2:
            started.append(True)
            time.sleep(5)
        return {"state": "GREEN"}

    def notify():
        assert not started, "the watchdog was notified during a stalled pass"
        sent.append(time.monotonic())

    sent = []
    monkeypatch.setattr(recovery, "check", check)
    monkeypatch.setattr(recovery, "notify_watchdog", notify)

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({**config(), "interval": 0.05}))
    argv = ["recovery", "--home", str(tmp_path), "--config", str(config_path), "watch"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(recovery, "validate_config", lambda cfg: cfg)

    def stop(_frame, _signum):
        raise SystemExit(0)

    signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, 2.0)
    try:
        with pytest.raises(SystemExit) as ended:
            recovery.main()
        assert ended.value.code in (0, None)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    # The first pass finished and notified; the stalled second pass never did.
    assert len(passes) == 2 and len(sent) == 1


def test_fresh_host_emergency_precedes_unattempted_historical_outbox(tmp_path, monkeypatch):
    root = tmp_path / "recovery"
    for name, payload in [("0" * 64, {"host_capacity": {"state": "UNKNOWN", "action_error": "historical failure", "checked_at": 50}}), ("f" * 64, {"host_capacity": {"state": "CRITICAL", "oom_delta": 1, "checked_at": 100}})]:
        recovery.save(root / "outbox" / (name + "-health.json"), {"event": name, "recipient": "health", "payload": payload})
    called = []
    def fail(argv, **kwargs):
        called.append(argv[-1])
        return {"ok": None, "code": None, "stdout": "", "stderr": "controlled failure"}
    monkeypatch.setattr(recovery, "run_probe", fail)
    recovery.deliver(tmp_path)
    assert "f" * 64 in called[0]
    # A failed urgent item returns to ordinary oldest-attempt fairness.
    recovery.deliver(tmp_path)
    assert "0" * 64 in called[1]


def test_guard_row_written_during_seed_lock_wait_is_fresh_not_future(tmp_path, monkeypatch):
    # A busy seed lock makes the controller wait up to the debounce window before it reads the guard.
    # The guard runs every ~15 s, so its row can legitimately be written inside that wait, i.e. after
    # the controller's `now`. That row is fresh; it must not be judged stale for a negative age.
    now = 1000.0

    def busy_seed_lock(home):
        (Path(home) / "recovery").mkdir(parents=True, exist_ok=True)
        (Path(home) / "recovery" / "guard.json").write_text(json.dumps({
            "checked_at": now + 3.0, "functional_state": "DEGRADED", "state": "FRESH",
            "scope": "independent producer schema/freshness only, not function restoration"}))
        return {"ok": None, "reason": "seed lock held", "seconds": 3.2}

    monkeypatch.setattr(recovery, "seed_lock_probe", busy_seed_lock)
    row = recovery.check(tmp_path, config(), observation=sample(), now=now)
    assert row["checks"]["independent-guard"]["ok"] is True
    assert row["functions"]["independent-guard"]["first_failed"] is None


def test_guard_row_far_in_future_still_fails_closed(tmp_path, monkeypatch):
    now = 1000.0

    def bogus_clock(home):
        (Path(home) / "recovery").mkdir(parents=True, exist_ok=True)
        (Path(home) / "recovery" / "guard.json").write_text(json.dumps({
            "checked_at": now + 500.0, "functional_state": "READY", "state": "FRESH", "scope": "x"}))
        return {"ok": True, "reason": "lock available", "seconds": 0.0}

    monkeypatch.setattr(recovery, "seed_lock_probe", bogus_clock)
    row = recovery.check(tmp_path, config(), observation=sample(), now=now)
    assert row["checks"]["independent-guard"]["ok"] is None


def test_host_capacity_row_written_during_seed_lock_wait_is_fresh_not_future(tmp_path, monkeypatch):
    # Host-capacity rows arrive every ~5 s; a seed-lock wait of ~3 s lets a fresh row land after the
    # controller's `now`. Before this fix that row read as a negative age and the pass was UNKNOWN.
    now = 1000.0

    def busy_seed_lock(home):
        (Path(home) / "recovery").mkdir(parents=True, exist_ok=True)
        (Path(home) / "recovery" / "host-capacity.json").write_text(json.dumps({
            "checked_at": now + 2.5, "max_age": 20, "limited": False, "clear_since": None,
            "observation": {"current": 1.0e9, "high": 17179869184.0}}))
        return {"ok": None, "reason": "seed lock held", "seconds": 3.2}

    monkeypatch.setattr(recovery, "seed_lock_probe", busy_seed_lock)
    row = recovery.check(tmp_path, config(), observation=sample(), now=now)
    assert row["functions"]["host-pressure"]["state"] != "UNKNOWN"
    assert row["checks"]["host-pressure"]["ok"] is not None


def test_host_capacity_row_far_in_future_still_fails_closed(tmp_path, monkeypatch):
    now = 1000.0

    def bogus_clock(home):
        (Path(home) / "recovery").mkdir(parents=True, exist_ok=True)
        (Path(home) / "recovery" / "host-capacity.json").write_text(json.dumps({
            "checked_at": now + 500.0, "max_age": 20, "limited": False, "clear_since": None,
            "observation": {"current": 1.0e9, "high": 17179869184.0}}))
        return {"ok": True, "reason": "lock available", "seconds": 0.0}

    monkeypatch.setattr(recovery, "seed_lock_probe", bogus_clock)
    row = recovery.check(tmp_path, config(), observation=sample(), now=now)
    assert row["checks"]["host-pressure"]["ok"] is None

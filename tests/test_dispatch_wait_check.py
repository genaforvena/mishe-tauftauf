"""Verdicts for checks/dispatch-wait.py: a promotion waiting on running wakes."""
import fcntl
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parent.parent / "checks" / "dispatch-wait.py"


@pytest.fixture
def dw():
    spec = importlib.util.spec_from_file_location("dispatch_wait", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_home(tmp_path, *, promote=None, wake_pid=None, wake_key="wake-genome-1"):
    home = tmp_path / ".mishe-tauftauf"
    dispatch = home / "dispatch"
    dispatch.mkdir(parents=True)
    (dispatch / ".dispatch.lock").write_text("")
    if wake_pid is not None:
        (dispatch / "genome.json").write_text(json.dumps({
            "role": "genome", "key": wake_key, "state": "started",
            "pid": wake_pid, "attempt": 1, "detail": "", "used_keys": []}))
    if promote is not None:
        releases = home / "work" / "releases"
        releases.mkdir(parents=True)
        (releases / "abc-1.json").write_text(json.dumps(promote))
    return home


def fake_wake_environ(monkeypatch, key_by_pid):
    """Make /proc/<pid>/environ read each pid's wake key, as a live engine's would."""
    real_read_bytes = Path.read_bytes

    def read_bytes(self):
        parts = self.parts
        if len(parts) == 4 and parts[1] == "proc" and parts[2].isdigit() and parts[3] == "environ":
            key = key_by_pid.get(int(parts[2]))
            if key is not None:
                return f"MISHE_ROLE=genome\0MISHE_WAKE_KEY={key}\0".encode()
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


def test_no_promotion_and_free_lock_is_green(dw, tmp_path):
    home = make_home(tmp_path)
    code, lines = dw.evaluate(home, 1000.0)
    assert code == 0
    assert "promotion waiting on wakes: none" in lines


def test_promotion_waiting_past_amber_is_amber(dw, tmp_path):
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote)
    code, lines = dw.evaluate(home, 1000.0 + dw.AMBER_WAIT_S + 5)
    assert code == 1
    assert any("waiting on wakes for" in ln for ln in lines)


def test_promotion_waiting_past_red_is_red(dw, tmp_path, monkeypatch):
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote)
    monkeypatch.setattr(dw, "promote_is_live", lambda record: True)
    code, _ = dw.evaluate(home, 1000.0 + dw.RED_WAIT_S + 1, red_wait=dw.RED_WAIT_S)
    assert code == 2


def test_promotion_waiting_briefly_is_green(dw, tmp_path):
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote)
    code, _ = dw.evaluate(home, 1060.0)
    assert code == 0


def test_running_wake_is_named_and_lock_is_held(dw, tmp_path, monkeypatch):
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote, wake_pid=os.getpid())
    fake_wake_environ(monkeypatch, {os.getpid(): "wake-genome-1"})
    # A running wake holds the quiet lock SHARED; the exclusive probe then cannot succeed.
    holder = (home / "dispatch" / ".dispatch.lock").open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_SH)
    try:
        code, lines = dw.evaluate(home, 1100.0)
    finally:
        holder.close()
    assert code == 0
    assert any("quiet lock: held" in ln for ln in lines)
    assert any("holds: genome pid" in ln for ln in lines)


def test_dead_wake_pid_is_not_named(dw, tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    home = make_home(tmp_path, wake_pid=child.pid)
    code, lines = dw.evaluate(home, 1000.0)
    assert code == 0
    assert not any("holds:" in ln for ln in lines)


def test_reused_pid_of_another_wake_is_not_named(dw, tmp_path, monkeypatch):
    # Live 2026-12-20 22:08Z: the dead 21:46Z witness record kept pid 1286642,
    # which the next witness engine had taken. The pid is alive, but it is not
    # the recorded wake, so it must not be listed as a holder.
    home = make_home(tmp_path, wake_pid=os.getpid(), wake_key="wake-witness-dead")
    fake_wake_environ(monkeypatch, {os.getpid(): "wake-witness-live"})
    code, lines = dw.evaluate(home, 1000.0)
    assert code == 0
    assert not any("holds:" in ln for ln in lines)


def test_pid_without_readable_environ_is_not_named(dw, tmp_path):
    # A zombie's environ is empty: pid_alive alone would call it a holder.
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        home = make_home(tmp_path, wake_pid=child.pid)
        code, lines = dw.evaluate(home, 1000.0)
    finally:
        child.wait()
    assert code == 0
    assert not any("holds:" in ln for ln in lines)


def test_unreadable_lock_is_unknown(dw, tmp_path):
    home = make_home(tmp_path)
    (home / "dispatch" / ".dispatch.lock").unlink()
    code, _ = dw.evaluate(home, 1000.0)
    assert code == 3


def test_missing_created_at_is_unknown(dw, tmp_path):
    home = make_home(tmp_path, promote={"phase": "waiting-for-wakes", "sha": "ab"})
    code, _ = dw.evaluate(home, 1000.0)
    assert code == 3


def test_wait_ages_from_waiting_since_not_created_at(dw, tmp_path):
    # The check stage runs before the lock wait: created_at is stamped at the start of the
    # promotion, waiting_since when it enters waiting-for-wakes. Aging from created_at reported
    # the check time as wait (2026-12-13: 642d33e0 checked 12.3 min, then waited 16.6).
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab",
               "created_at": 1000.0, "waiting_since": 1000.0 + dw.AMBER_WAIT_S}
    home = make_home(tmp_path, promote=promote)
    code, lines = dw.evaluate(home, 1000.0 + dw.AMBER_WAIT_S + 5)
    assert code == 0, lines
    assert any("waiting on wakes for 5s" in ln for ln in lines)


def test_wait_is_not_aged_past_a_newer_restamp(dw, tmp_path):
    # The phase is not rewritten when its process dies: a promotion stopped by the 2026-12-13
    # reboot kept "waiting-for-wakes" with an old waiting_since. The wait is no older than the
    # record's newest stamp, so a restamped wait reads as the fresh wait, not the old one.
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab",
               "created_at": 1000.0, "waiting_since": 1000.0 + dw.RED_WAIT_S + 590}
    home = make_home(tmp_path, promote=promote)
    code, lines = dw.evaluate(home, 1000.0 + dw.RED_WAIT_S + 600, red_wait=dw.RED_WAIT_S)
    assert code == 0, lines
    assert any("waiting on wakes for 10s" in ln for ln in lines)


def test_wait_inside_promotion_hold_bound_is_not_red(dw, tmp_path):
    # 2026-12-10: promotion 397aadeb waited 3838 s behind a wake; the promotion's own bound
    # (route hard cap plus quiet poll and wake lock overhead) is longer, so this wait is
    # legal, not RED.
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote)
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps({"version": 1, "hard_timeout_s": 4200, "roles": {"genome": [{"engine": "omp", "model": "m"}]}}))
    from mishe_tauftauf import release_promotion as rp
    bound = dw.promotion_hold_bound(home)
    assert bound == 4200 + rp.QUIET_POLL_S + rp.WAKE_LOCK_OVERHEAD_S
    code, lines = dw.evaluate(home, 1000.0 + 3838.0)
    assert code == 1
    assert any(line.startswith("red bound:") for line in lines)


def test_wait_past_promotion_hold_bound_with_a_live_promotion_is_red(dw, tmp_path, monkeypatch):
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote)
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps({"version": 1, "hard_timeout_s": 4200, "roles": {"genome": [{"engine": "omp", "model": "m"}]}}))
    bound = dw.promotion_hold_bound(home)
    monkeypatch.setattr(dw, "promote_is_live", lambda record: True)
    code, lines = dw.evaluate(home, 1000.0 + bound + 1)
    assert code == 2, lines


def test_wait_past_bound_with_a_dead_promotion_is_green(dw, tmp_path):
    # 2026-12-13: the host rebooted while d326a898 was waiting; the record stayed
    # "waiting-for-wakes" and dispatch-wait read RED for 5 h over a process that was gone.
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote)
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps({"version": 1, "hard_timeout_s": 4200, "roles": {"genome": [{"engine": "omp", "model": "m"}]}}))
    bound = dw.promotion_hold_bound(home)
    code, lines = dw.evaluate(home, 1000.0 + bound + 1)
    assert code == 0, lines
    assert any("dead run" in ln for ln in lines)


def test_wait_past_bound_with_unknown_liveness_is_unknown(dw, tmp_path, monkeypatch):
    # A dead input must stay UNKNOWN or RED, never GREEN: when liveness cannot be told, say so.
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote)
    monkeypatch.setattr(dw, "promote_is_live", lambda record: None)
    code, lines = dw.evaluate(home, 1000.0 + dw.RED_WAIT_S + 1, red_wait=dw.RED_WAIT_S)
    assert code == 3, lines
    assert any("cannot tell whether the promotion is still running" in ln for ln in lines)


def test_lock_shares_reads_a_real_flock_and_names_a_zero_share(dw, tmp_path):
    lock = tmp_path / ".dispatch.lock"
    lock.write_text("")
    assert dw.lock_shares(lock, [os.getpid()], 0.1) == {os.getpid(): 0.0}
    with lock.open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_SH)
        assert dw.lock_shares(lock, [os.getpid()], 0.1) == {os.getpid(): 1.0}
    assert dw.lock_shares(lock, [999999999], 0.1) == {999999999: None}


def test_waiting_promotion_names_each_wake_s_own_share(dw, tmp_path, monkeypatch):
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    home = make_home(tmp_path, promote=promote, wake_pid=os.getpid())
    fake_wake_environ(monkeypatch, {os.getpid(): "wake-genome-1"})
    monkeypatch.setattr(dw, "lock_shares", lambda lock, pids, sample_s: {pid: 0.25 for pid in pids})
    code, lines = dw.evaluate(home, 1100.0, sample_s=1.0)
    assert code == 0
    assert any("holds: genome pid" in ln and "held 25% of the last 1s" in ln for ln in lines)


def test_no_wait_pays_no_sampling_cost(dw, tmp_path, monkeypatch):
    home = make_home(tmp_path, wake_pid=os.getpid())
    fake_wake_environ(monkeypatch, {os.getpid(): "wake-genome-1"})
    monkeypatch.setattr(dw, "lock_shares", lambda *a: (_ for _ in ()).throw(AssertionError("sampled")))
    code, lines = dw.evaluate(home, 1000.0, sample_s=1.0)
    assert code == 0 and any("running wakes: 1" in ln for ln in lines)


def test_waiting_promotion_samples_supervisor_parent_not_engine_child(dw, tmp_path, monkeypatch):
    # The recorded pid is the engine child; its parent (this test process)
    # holds the lock shared, as the supervisor does for a whole run. Sampling
    # the child read 0% by construction (2026-12-13); the parent must read 100%.
    promote = {"phase": "waiting-for-wakes", "sha": "0123456789ab", "created_at": 1000.0}
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        home = make_home(tmp_path, promote=promote, wake_pid=child.pid)
        fake_wake_environ(monkeypatch, {child.pid: "wake-genome-1"})
        holder = (home / "dispatch" / ".dispatch.lock").open("a+")
        fcntl.flock(holder.fileno(), fcntl.LOCK_SH)
        try:
            assert dw.parent_pid(child.pid) == os.getpid()
            code, lines = dw.evaluate(home, 1100.0, sample_s=0.2)
        finally:
            holder.close()
    finally:
        child.terminate()
        child.wait(timeout=5)
    assert code == 0
    assert any("held 100% of the last" in ln for ln in lines), lines

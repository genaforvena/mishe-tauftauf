import fcntl
import time
from pathlib import Path

from mishe_tauftauf import delivery_requests, release_promotion as p, roles, wake
from mishe_tauftauf.core.state import DispatchStore


def _lock_path(home):
    path = DispatchStore(Path(home) / "dispatch").lock_path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _no_site_effects(monkeypatch):
    monkeypatch.setattr(delivery_requests, "check_admission", lambda home: None)
    monkeypatch.setattr(wake, "resume_owed", lambda *a, **k: None)
    monkeypatch.setattr(roles, "declared", lambda home: [])


def test_wait_records_first_holder_and_fence_start(tmp_path, monkeypatch):
    _no_site_effects(monkeypatch)
    home = tmp_path / "home"; home.mkdir()
    blocker = _lock_path(home).open("a+")
    fcntl.flock(blocker.fileno(), fcntl.LOCK_EX)
    calls = []

    def sleep(_s):
        calls.append(_s)
        time.sleep(0.01)  # a real wait so waited_s is distinguishable from the no-wait 0.0 path
        if len(calls) == 2:  # a wake ends after the hold has been placed
            fcntl.flock(blocker.fileno(), fcntl.LOCK_UN)
            blocker.close()

    timings = {}
    probe = lambda home: {"holders": [{"pid": 4242, "argv": "mishe wake genome"}]}
    with p.held_delivery_lock(home, 600, sleep=sleep, patience_s=0, holder_probe=probe, timings=timings):
        assert timings["acquired_at"] >= timings["first_busy_at"]
    assert timings["first_holders"] == probe(home)
    assert timings["hold_started_at"] is not None
    assert timings["hold_started_at"] >= timings["first_busy_at"]
    assert timings["waited_s"] > 0
    assert not (home / "hold").exists()  # the hold this call wrote is released


def test_no_wait_path_records_zero_wait(tmp_path, monkeypatch):
    _no_site_effects(monkeypatch)
    home = tmp_path / "home"; home.mkdir()
    timings = {}
    with p.held_delivery_lock(home, 0, timings=timings):
        pass
    assert timings["waited_s"] == 0.0
    assert timings["hold_started_at"] is None
    assert timings["first_busy_at"] is None
    assert timings["holder_samples"] == []


def test_hold_wait_samples_holders_sparsely_and_keeps_the_late_one(tmp_path, monkeypatch):
    # A wake that holds past the first sample must be named again later: one sample at first
    # refusal cannot say who was still holding the lock near acquisition.
    _no_site_effects(monkeypatch)
    home = tmp_path / "home"; home.mkdir()
    blocker = _lock_path(home).open("a+")
    fcntl.flock(blocker.fileno(), fcntl.LOCK_EX)
    now = [1000.0]
    probes = []

    def clock():
        return now[0]

    def sleep(_s):
        now[0] += _s
        if len(probes) >= 5:
            fcntl.flock(blocker.fileno(), fcntl.LOCK_UN)
            blocker.close()

    def probe(home):
        probes.append(now[0])
        return {"holders": [{"pid": 1000 + len(probes), "argv": f"mishe wake r{len(probes)}"}]}

    timings = {}
    with p.held_delivery_lock(home, 100000, sleep=sleep, patience_s=0, holder_probe=probe,
                              clock=clock, timings=timings):
        pass
    samples = timings["holder_samples"]
    assert len(samples) == 4  # first_holders plus at most max_samples beyond it
    assert all(b["clock"] - a["clock"] >= 300 for a, b in zip(samples, samples[1:]))  # 5 s polls, 300 s spacing
    assert samples[-1]["holders"]["holders"][0]["pid"] == 1000 + len(probes)  # the last probe is kept
    assert timings["first_holders"]["holders"][0]["pid"] != samples[-1]["holders"]["holders"][0]["pid"]


def test_hold_wait_sample_count_is_capped(tmp_path, monkeypatch):
    _no_site_effects(monkeypatch)
    home = tmp_path / "home"; home.mkdir()
    blocker = _lock_path(home).open("a+")
    fcntl.flock(blocker.fileno(), fcntl.LOCK_EX)
    now = [1000.0]
    probes = []

    def sleep(_s):
        now[0] += _s
        if len(probes) >= 3:  # first_holders plus the two capped samples
            fcntl.flock(blocker.fileno(), fcntl.LOCK_UN)
            blocker.close()

    def probe(home):
        probes.append(now[0])
        return {"holders": []}

    timings = {}
    with p.held_delivery_lock(home, 600, sleep=sleep, patience_s=0, holder_probe=probe,
                              clock=lambda: now[0], timings=timings, max_samples=2):
        pass
    assert len(timings["holder_samples"]) == 2

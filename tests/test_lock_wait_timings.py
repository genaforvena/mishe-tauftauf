import fcntl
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
    assert timings["waited_s"] >= 0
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

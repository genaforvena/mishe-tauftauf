"""An abandoned test temp tree is reclaimed; a live or recent one is kept.

A run killed mid-suite never reaches pytest_sessionfinish, so its /var/tmp tree stayed
forever: 1080 trees and 11 GB by 2026-12-13, the oldest from 2026-12-07.
"""
import os

from tests import conftest
from tests.conftest import reclaim_stale_temps

UID = os.getuid()
NOW = 1_800_000_000.0
DAY = 24 * 60 * 60


def _tree(root, pid, age):
    path = root / f"mishe-pytest-{UID}-{pid}"
    path.mkdir()
    (path / "payload").write_bytes(b"x" * 16)
    os.utime(path, (NOW - age, NOW - age))
    return path


def test_an_old_tree_with_a_dead_pid_is_removed(tmp_path):
    # PID 1 is alive but is not this tree's owner; an absurdly high pid is certainly dead.
    dead = _tree(tmp_path, 4194303, 2 * DAY)
    removed = reclaim_stale_temps(tmp_path, UID, NOW)
    assert removed == [dead.name]
    assert not dead.exists()


def test_a_live_run_keeps_its_tree_however_old(tmp_path, monkeypatch):
    live = _tree(tmp_path, os.getpid(), 30 * DAY)
    # The live process started before its tree was made. Procfs reports real time,
    # while NOW is a fixed future epoch, so without pinning the start time this
    # looks like a reused pid once the real clock passes NOW - 30 days.
    monkeypatch.setattr(conftest, "_process_started_at", lambda _pid: NOW - 40 * DAY)
    assert reclaim_stale_temps(tmp_path, UID, NOW) == []
    assert live.is_dir()


def test_a_reused_pid_does_not_keep_an_abandoned_tree(tmp_path, monkeypatch):
    stale = _tree(tmp_path, 4194303, 2 * DAY)
    monkeypatch.setattr(conftest, "_pid_alive", lambda _pid: True)
    monkeypatch.setattr(conftest, "_process_started_at", lambda _pid: NOW - DAY)
    assert reclaim_stale_temps(tmp_path, UID, NOW) == [stale.name]
    assert not stale.exists()


def test_a_recent_tree_is_kept_even_with_a_dead_pid(tmp_path):
    recent = _tree(tmp_path, 4194303, 60)
    assert reclaim_stale_temps(tmp_path, UID, NOW) == []
    assert recent.is_dir()


def test_other_users_and_non_tree_files_are_left_alone(tmp_path):
    other = tmp_path / f"mishe-pytest-{UID + 1}-4194303"
    other.mkdir()
    os.utime(other, (NOW - 2 * DAY, NOW - 2 * DAY))
    stray = tmp_path / f"mishe-pytest-{UID}-notapid"
    stray.mkdir()
    os.utime(stray, (NOW - 2 * DAY, NOW - 2 * DAY))
    assert reclaim_stale_temps(tmp_path, UID, NOW) == []
    assert other.is_dir() and stray.is_dir()


def test_reclaim_is_capped_and_leaves_backlog_for_later(tmp_path):
    trees = [_tree(tmp_path, 4194303 + index, 2 * DAY) for index in range(3)]
    removed = reclaim_stale_temps(tmp_path, UID, NOW, limit=2)
    assert len(removed) == 2
    assert sum(tree.exists() for tree in trees) == 1
    assert len(reclaim_stale_temps(tmp_path, UID, NOW, limit=2)) == 1
    assert all(not tree.exists() for tree in trees)


def test_explicit_tmpdir_is_not_overridden(tmp_path, monkeypatch):
    # delivery_check sets TMPDIR on tmpfs; conftest must not move the suite back
    # to /var/tmp where its writes stalled the guard's fsync probe.
    from types import SimpleNamespace
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    config = SimpleNamespace(option=SimpleNamespace(basetemp=None), addinivalue_line=lambda *_: None)
    conftest.pytest_configure(config)
    assert config.option.basetemp is None


def test_unset_tmpdir_still_uses_spare_root(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setattr(conftest, "SPARE_TEMP_ROOT", tmp_path)
    config = SimpleNamespace(option=SimpleNamespace(basetemp=None), addinivalue_line=lambda *_: None)
    conftest.pytest_configure(config)
    assert config.option.basetemp == str(tmp_path / f"mishe-pytest-{UID}-{os.getpid()}")

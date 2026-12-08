"""checks/inotify-headroom.py: the headroom verdict must never read GREEN while holders are hidden.

Covers the FAIL path (lower bound at or above the warn fraction), the UNKNOWN path (hidden
processes or an unreadable manager), and the OK path, using a fake /proc tree so the test
does not depend on the host's real inotify holders.
"""

import importlib.util
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "inotify_headroom", REPO / "checks/inotify-headroom.py"
)
headroom = importlib.util.module_from_spec(spec)
spec.loader.exec_module(headroom)


def make_proc(root: Path, holders: int, others: int = 0) -> Path:
    """Build a fake /proc: `holders` processes of this uid holding one inotify fd each,
    plus `others` processes of this uid holding a plain file fd."""
    proc = root / "proc"
    proc.mkdir()
    pid = 100
    for _ in range(holders):
        fd_dir = proc / str(pid) / "fd"
        fd_dir.mkdir(parents=True)
        (fd_dir / "3").symlink_to("anon_inode:inotify")
        pid += 1
    for _ in range(others):
        fd_dir = proc / str(pid) / "fd"
        fd_dir.mkdir(parents=True)
        (fd_dir / "3").symlink_to("/dev/null")
        pid += 1
    return proc


@pytest.fixture(autouse=True)
def no_systemd(monkeypatch):
    # Default: the user manager's active path units are unknown; tests that need a count set it.
    monkeypatch.setattr(headroom, "active_path_units", lambda: None)


def test_count_instances_counts_only_inotify_fds(tmp_path, monkeypatch):
    proc = make_proc(tmp_path, holders=3, others=2)
    monkeypatch.setattr(headroom.os, "getuid", lambda: os.stat(proc).st_uid)
    assert headroom.count_instances(str(proc)) == (3, 0, [])


def test_count_instances_missing_proc_is_undecidable(tmp_path):
    assert headroom.count_instances(str(tmp_path / "absent")) == (0, -1, [])


def test_read_limit_missing_or_garbage(tmp_path):
    assert headroom.read_limit(str(tmp_path / "absent")) is None
    bad = tmp_path / "limit"
    bad.write_text("not-a-number\n")
    assert headroom.read_limit(str(bad)) is None
    good = tmp_path / "good"
    good.write_text("512\n")
    assert headroom.read_limit(str(good)) == 512


def test_fail_when_lower_bound_reaches_warn_fraction(tmp_path, monkeypatch, capsys):
    proc = make_proc(tmp_path, holders=9)
    monkeypatch.setattr(headroom.os, "getuid", lambda: os.stat(proc).st_uid)
    monkeypatch.setattr(headroom, "LIMIT_PATH", str(tmp_path / "absent"))
    monkeypatch.setattr(headroom, "count_instances", lambda: (9, 0, []))
    # 9 of 10 is 90%, at or above the 85% warn fraction: FAIL with exit 2.
    assert headroom.main(["--limit", "10"]) == 2
    assert capsys.readouterr().out.startswith("FAIL:")


def test_path_units_raise_the_lower_bound_to_fail(monkeypatch, capsys):
    monkeypatch.setattr(headroom, "count_instances", lambda: (1, 0, []))
    monkeypatch.setattr(headroom, "active_path_units", lambda: 233)
    # The user manager holds one instance per path unit even when /proc cannot show it.
    assert headroom.main(["--limit", "256"]) == 2
    assert "at least 233 of 256" in capsys.readouterr().out


def test_hidden_holders_are_unknown_never_ok(monkeypatch, capsys):
    monkeypatch.setattr(headroom, "count_instances", lambda: (10, 4, ["1367:sd-pam"]))
    monkeypatch.setattr(headroom, "active_path_units", lambda: 10)
    assert headroom.main(["--limit", "512"]) == 3
    out = capsys.readouterr().out
    assert out.startswith("UNKNOWN:")
    assert "lower bound only" in out
    assert "1367:sd-pam" in out


def test_unknown_when_manager_unreadable_even_with_no_hidden_processes(
    monkeypatch, capsys
):
    monkeypatch.setattr(headroom, "count_instances", lambda: (10, 0, []))
    monkeypatch.setattr(headroom, "active_path_units", lambda: None)
    assert headroom.main(["--limit", "512"]) == 3
    assert capsys.readouterr().out.startswith("UNKNOWN:")


def test_ok_only_when_fully_readable_and_below_warn(monkeypatch, capsys):
    monkeypatch.setattr(headroom, "count_instances", lambda: (10, 0, []))
    monkeypatch.setattr(headroom, "active_path_units", lambda: 10)
    assert headroom.main(["--limit", "512"]) == 0
    assert capsys.readouterr().out.startswith("OK:")


def test_unknown_when_limit_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(headroom, "read_limit", lambda *a, **k: None)
    assert headroom.main([]) == 3
    assert capsys.readouterr().out.startswith("UNKNOWN: cannot read")

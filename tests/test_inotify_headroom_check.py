"""checks/inotify-headroom.py: the headroom verdict must never read GREEN while holders are hidden.

Covers the FAIL path (lower bound at or above the warn fraction), the UNKNOWN path (hidden
processes or an unreadable manager), and the OK path, using a fake /proc tree so the test
does not depend on the host's real inotify holders.
"""

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "inotify_headroom", REPO / "checks/inotify-headroom.py"
)
headroom = importlib.util.module_from_spec(spec)
spec.loader.exec_module(headroom)

# The autouse fixture stubs the privileged count so tests never touch the host's sudo; the tests
# that exercise it restore the real function.
REAL_EXACT_INSTANCES = headroom.exact_instances
REAL_EMFILE_FLOOR = headroom.emfile_floor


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
    # Default: the user manager's active path units are unknown, the privileged count is
    # unavailable and the journal was read with no EMFILE line; tests that need any of them set it.
    monkeypatch.setattr(headroom, "active_path_units", lambda: None)
    monkeypatch.setattr(headroom, "exact_instances", lambda: None)
    monkeypatch.setattr(headroom, "emfile_floor", lambda window: (None, True))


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


def test_exact_privileged_count_is_authoritative_and_can_fail(monkeypatch, capsys):
    # Hidden holders no longer force UNKNOWN: the exact count decides OK and FAIL.
    monkeypatch.setattr(headroom, "count_instances", lambda: (10, 4, ["1367:sd-pam"]))
    monkeypatch.setattr(headroom, "exact_instances", lambda: 500)
    monkeypatch.setattr(headroom, "read_limit", lambda *a, **k: 1024)
    assert headroom.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("OK: inotify instances 500 of 1024")
    assert "exact as root" in out

    monkeypatch.setattr(headroom, "exact_instances", lambda: 820)
    assert headroom.main([]) == 2
    assert capsys.readouterr().out.startswith("FAIL:")


def test_exact_count_is_not_read_as_green_when_limit_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(headroom, "exact_instances", lambda: 500)
    monkeypatch.setattr(headroom, "read_limit", lambda *a, **k: None)
    assert headroom.main([]) == 3
    assert capsys.readouterr().out.startswith("UNKNOWN: cannot read")


def test_exact_instances_returns_none_when_sudo_is_denied(monkeypatch):
    def denied(*a, **k):
        return subprocess.CompletedProcess(a[0], 1, "", "sudo: a password is required")

    monkeypatch.setattr(headroom.subprocess, "run", denied)
    assert headroom.exact_instances() is None


def test_exact_instances_passes_the_invoking_uid(monkeypatch):
    monkeypatch.setattr(headroom, "exact_instances", REAL_EXACT_INSTANCES)
    seen = {}

    def capture(argv, **k):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, "42\n", "")

    monkeypatch.setattr(headroom.subprocess, "run", capture)
    assert headroom.exact_instances() == 42
    assert seen["argv"][:3] == ["sudo", "-n", "sh"]
    assert seen["argv"][-1] == str(os.getuid())


def test_recent_emfile_outranks_an_ok_live_count(monkeypatch, capsys):
    # 2026-12-06: the live count fell back after the burst; the journal line is the proof it failed.
    monkeypatch.setattr(headroom, "exact_instances", lambda: 10)
    monkeypatch.setattr(headroom, "read_limit", lambda *a, **k: 1024)
    monkeypatch.setattr(headroom, "emfile_floor",
                        lambda window: ("2026-12-06T11:47:52+00:00 systemd[1359]: Failed to allocate inotify fd: Too many open files", True))
    assert headroom.main([]) == 2
    out = capsys.readouterr().out
    assert out.startswith("FAIL: 2026-12-06T11:47:52")
    assert "EMFILE" in out


def test_unreadable_journal_is_never_green(monkeypatch, capsys):
    # Without the journal an EMFILE burst cannot be ruled out, so a low live count is not GREEN.
    monkeypatch.setattr(headroom, "exact_instances", lambda: 10)
    monkeypatch.setattr(headroom, "read_limit", lambda *a, **k: 1024)
    monkeypatch.setattr(headroom, "emfile_floor", lambda window: (None, False))
    assert headroom.main([]) == 3
    out = capsys.readouterr().out
    assert out.startswith("UNKNOWN:")
    assert "journal was not readable" in out


def test_emfile_floor_reads_the_bounded_journal_and_reports_its_newest_line(monkeypatch):
    monkeypatch.setattr(headroom, "emfile_floor", REAL_EMFILE_FLOOR)
    seen = {}

    def capture(argv, **k):
        seen["argv"] = argv
        return subprocess.CompletedProcess(
            argv, 0,
            "2026-12-06T11:45:15+00:00 systemd[1359]: Failed to allocate inotify fd: Too many open files\n"
            "unrelated line\n"
            "2026-12-06T11:47:52+00:00 systemd[1359]: Failed to allocate inotify fd: Too many open files\n",
            "")

    monkeypatch.setattr(headroom.subprocess, "run", capture)
    line, read_ok = headroom.emfile_floor(21600)
    assert read_ok is True
    assert line.startswith("2026-12-06T11:47:52")
    assert "--since=-21600s" in seen["argv"]
    # The priority filter is what keeps the query fast; the EMFILE lines are priority err.
    assert seen["argv"][seen["argv"].index("-p") + 1] == "err"


def test_emfile_floor_no_match_is_read_but_empty(monkeypatch):
    monkeypatch.setattr(headroom, "emfile_floor", REAL_EMFILE_FLOOR)
    # journalctl exits 1 when nothing matches; that is an empty window, not an unreadable journal.
    monkeypatch.setattr(headroom.subprocess, "run",
                        lambda argv, **k: subprocess.CompletedProcess(argv, 1, "-- No entries --\n", ""))
    assert headroom.emfile_floor(21600) == (None, True)


def test_emfile_floor_failed_journal_is_unread(monkeypatch):
    monkeypatch.setattr(headroom, "emfile_floor", REAL_EMFILE_FLOOR)
    monkeypatch.setattr(headroom.subprocess, "run",
                        lambda argv, **k: subprocess.CompletedProcess(argv, 2, "", "Failed to open journal"))
    assert headroom.emfile_floor(21600) == (None, False)


def test_root_count_script_counts_a_live_inotify_fd_quickly():
    # Regression for 2026-12-08: the per-process loop took ~35 s on 578 processes and timed the
    # probe out. The single find+awk pass must count a real inotify instance of this uid and
    # finish well inside the probe's 30 s limit. Run unprivileged here: it reads our own fds.
    import ctypes
    import time

    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init()
    assert fd >= 0
    try:
        start = time.monotonic()
        out = subprocess.run(
            ["sh", "-c", headroom.ROOT_COUNT_SCRIPT, "sh", str(os.getuid())],
            capture_output=True, text=True, timeout=25, check=True,
        )
        elapsed = time.monotonic() - start
        script_count = int(out.stdout.strip())
        python_count, _, _ = headroom.count_instances()
        assert script_count >= 1
        assert abs(script_count - python_count) <= 2  # processes may start or exit between reads
        assert elapsed < 10
    finally:
        os.close(fd)


def test_root_count_script_counts_only_the_given_uid():
    # Regression 2026-12-08: `awk -v uid=\"$uid\"` passed the literal quotes, so a[2] == uid
    # never matched and the script printed 0 for every uid; main() then reported OK from a zero
    # exact count. A wrong uid must count nothing while ours counts at least one instance.
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init()
    assert fd >= 0
    try:
        def run(uid):
            return int(subprocess.run(
                ["sh", "-c", headroom.ROOT_COUNT_SCRIPT, "sh", uid],
                capture_output=True, text=True, timeout=25, check=True,
            ).stdout.strip())

        assert run(str(os.getuid())) >= 1
        assert run("99999") == 0
    finally:
        os.close(fd)

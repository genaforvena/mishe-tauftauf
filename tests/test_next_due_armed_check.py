"""checks/next-due-armed.py: RED when the due-time timer is not armed; UNKNOWN when it cannot tell."""
import fcntl
import importlib.util
import json
import subprocess
import sys
import threading
import time
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('next_due_armed', REPO / 'checks/next-due-armed.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
from mishe_tauftauf import arm  # noqa: E402

NOW = 1_794_123_000.0


def home(tmp_path, at, marker=True):
    if at is not None:
        (tmp_path / 'next-due.json').write_text(json.dumps({'at': at}))
    if marker:
        (tmp_path / 'units-installed').write_text('x')
    return tmp_path


def test_armed_and_fresh_is_green(tmp_path):
    code, _ = check.evaluate(home(tmp_path, NOW + 600), NOW, ['mishe-next-due-abc.timer'])
    assert code == 0


def test_frozen_due_time_with_no_timer_is_red(tmp_path):
    code, lines = check.evaluate(home(tmp_path, NOW - 3600, marker=False), NOW, [])
    assert code == 2
    assert any('never armed' in line for line in lines)
    assert any('units-installed' in line for line in lines)


def test_overdue_due_with_armed_retry_timer_is_green(tmp_path):
    # arm.py re-arms an overdue target on a 120 s backoff; the armed retry timer is the evidence, not a RED.
    code, lines = check.evaluate(home(tmp_path, NOW - 3600), NOW, ['mishe-next-due-abc.timer'])
    assert code == 0, lines


def test_future_due_without_timer_is_red(tmp_path):
    code, lines = check.evaluate(home(tmp_path, NOW + 600), NOW, [])
    assert code == 2 and 'no mishe-next-due timer' in lines[0]


def test_due_just_fired_with_rearm_gap_is_unknown_not_red(tmp_path):
    # 2026-11-22 11:07:29Z: the sample landed seconds after the due timer fired, before its handler re-armed.
    code, lines = check.evaluate(home(tmp_path, NOW - 2), NOW, [])
    assert code == 3, lines
    assert any('re-arm not yet visible' in line for line in lines)


def test_due_passed_beyond_grace_without_timer_is_red(tmp_path):
    code, lines = check.evaluate(home(tmp_path, NOW - 3600), NOW, [])
    assert code == 2 and any('never armed' in line for line in lines)


def test_check_stays_green_at_sample_inside_activation_sync(tmp_path, monkeypatch):
    # regression (2026-12-17 23:30Z): the marker snapshot must survive a promotion's
    # no-enable sync so a producer sample taken there does not publish RED.
    from mishe_tauftauf import release_promotion as p, runtime_cli
    from mishe_tauftauf.state_files import write_json
    repo = tmp_path / "repo"; repo.mkdir()
    home = tmp_path / "home"; home.mkdir()
    (home / "next-due.json").write_text(json.dumps({"at": NOW + 600}))
    marker = home / "units-installed"; marker.write_text("x")
    (home / "bin").mkdir()
    for name in ("mishe", "mishe-tauftauf"):
        w = home / "bin" / name; w.write_text("x"); w.chmod(0o755)
    write_json(home / "coordination-mode.json", {})
    monkeypatch.setattr(p, "point", lambda h, s: None)
    monkeypatch.setattr(p, "current_link", lambda h: home / "current")
    monkeypatch.setattr(p, "config_paths", lambda h: [])
    monkeypatch.setattr(p, "reload_units", lambda: None)
    def sync(args, h, t):
        assert getattr(args, "preserve_marker", False) is True
    monkeypatch.setattr(runtime_cli, "run_units", sync)
    seen = {}
    def probe(h):
        seen["code"], seen["lines"] = check.evaluate(home, NOW, ["mishe-next-due-abc.timer"])
    monkeypatch.setattr(p, "ensure_dual_probe", probe)
    p.activate(home, repo, repo, "deadbeef")
    assert seen["code"] == 0, seen["lines"]


def test_gap_after_fire_with_missing_marker_is_still_red(tmp_path):
    code, lines = check.evaluate(home(tmp_path, NOW - 2, marker=False), NOW, [])
    assert code == 2 and any('units-installed' in line for line in lines)


def test_unreadable_next_due_is_unknown(tmp_path):
    code, _ = check.evaluate(home(tmp_path, None), NOW, ['mishe-next-due-abc.timer'])
    assert code == 3


def test_timer_listing_unavailable_is_unknown_not_green(tmp_path):
    code, _ = check.evaluate(home(tmp_path, NOW + 600), NOW, None)
    assert code == 3


def test_cli_exit_code_when_home_missing(tmp_path):
    done = subprocess.run([sys.executable, str(REPO / 'checks/next-due-armed.py'), '--home', str(tmp_path / 'nope')],
                          capture_output=True, text=True)
    assert done.returncode in (2, 3)


def timer_name(path):
    tag = sha256(str(path.resolve()).encode()).hexdigest()[:8]
    return f"mishe-next-due-{tag}-123456789abc.timer"


@pytest.mark.parametrize(("listing", "manager_status", "expected"), [
    ("neighbour-only", 0, 2),
    ("local", 0, 0),
    ("neighbour-only", 1, 3),
])
def test_cli_checks_arming_for_this_home(tmp_path, monkeypatch, listing, manager_status, expected):
    local_home = home(tmp_path, NOW + 600)
    timers = [timer_name(tmp_path.with_name(tmp_path.name + "-other"))]
    if listing == "local":
        timers.append(timer_name(local_home))

    def list_timers(argv, **kwargs):
        rows = [
            f"Fri 2026-11-20 02:48:29 UTC 1min 25s - - {name} {name.removesuffix('.timer')}.service"
            for name in timers
            if argv[-1] == "--plain" or fnmatchcase(name, argv[-1])
        ]
        return subprocess.CompletedProcess(argv, manager_status, "\n".join(rows), "")

    monkeypatch.setattr(check.time, "time", lambda: NOW)
    monkeypatch.setattr(check.subprocess, "run", list_timers)
    assert check.main(["--home", str(local_home)]) == expected


def test_timer_listing_waits_for_scheduler_replacement_lock(tmp_path, monkeypatch):
    # Sampling outside the scheduler's stop/start can report a false "never armed".
    lock = tmp_path / "next-due.lock"
    holder = lock.open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    timer = timer_name(tmp_path)

    class Done:
        returncode = 0
        stdout = f'Thu 2026 {timer} {timer.removesuffix(".timer")}.service\n'
        stderr = ''

    monkeypatch.setattr(check.subprocess, "run", lambda *a, **k: Done())
    result = {}

    def listed():
        try:
            result["value"] = check.list_timers(tmp_path)
        except Exception as exc:
            result["error"] = exc

    thread = threading.Thread(target=listed)
    thread.start()
    time.sleep(0.1)
    assert thread.is_alive()          # still waiting for the holder
    holder.close()
    thread.join(2)
    assert not thread.is_alive()
    assert "error" not in result
    assert result["value"] == (0, [timer])
    assert lock.exists()


def test_wedged_lock_is_unknown_not_a_false_red(tmp_path, monkeypatch):
    lock = tmp_path / "next-due.lock"
    holder = lock.open("a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    monkeypatch.setattr(arm, "LOCK_WAIT_SECONDS", 0.2)
    calls = []
    monkeypatch.setattr(check.subprocess, "run", lambda *a, **k: calls.append(a))
    try:
        started = time.monotonic()
        code, lines = check.list_timers(tmp_path)
        assert time.monotonic() - started < 2
        assert code == 3 and any("lock" in line for line in lines)
        assert not calls
    finally:
        holder.close()

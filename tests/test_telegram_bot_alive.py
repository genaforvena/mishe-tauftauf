"""Tests for the Telegram bot liveness detector.

Each test names the mutation that would make it fail: a detector that trusts
'active (running)' without a fresh poll heartbeat, that reads RED as UNKNOWN,
or that restarts without a bound would all pass the others and fail here.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "telegram_bot_alive", ROOT / "checks" / "telegram-bot-alive.py"
)
check = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = check
spec.loader.exec_module(check)
REAL_RETIRED_DROPIN = check.retired_dropin

@pytest.fixture(autouse=True)
def no_real_retirement_drop_in(monkeypatch):
    # The live host carries the retirement drop-in; isolate every test from it.
    monkeypatch.setattr(check, "retired_dropin", lambda unit=check.UNIT: False)


NOW = 10_000.0
ACTIVE = {"ActiveState": "active", "MainPID": "4242", "Result": "success"}
FRESH = {"ts": NOW - 20, "cycles": 40, "replies": 3, "username": "ilya_fake_bot"}


def test_unit_state_reads_the_four_systemd_properties():
    calls = []

    def fake(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(
            returncode=0,
            stdout="ActiveState=active\nMainPID=4242\nResult=success\n"
                   "ActiveEnterTimestamp=Mon 2026-11-16 17:00:00 UTC\n",
            stderr="",
        )

    state = check.unit_state("ilya-telegram-bot.service", runner=fake)
    assert state["ActiveState"] == "active" and state["MainPID"] == "4242"
    assert calls[0][:3] == ["systemctl", "--user", "show"]
    assert calls[0].count("-p") == len(check.SHOW_PROPS)


def test_active_unit_with_fresh_heartbeat_is_green():
    assert check.evaluate(ACTIVE, FRESH, NOW)[0] == 0


def test_dead_unit_is_red_even_with_a_fresh_heartbeat():
    dead = dict(ACTIVE, ActiveState="failed", Result="exit-code")
    assert check.evaluate(dead, FRESH, NOW)[0] == 2


def test_stale_heartbeat_is_red_when_the_unit_still_says_active():
    stale = dict(FRESH, ts=NOW - check.MAX_HEARTBEAT_AGE - 1)
    assert check.evaluate(ACTIVE, stale, NOW)[0] == 2


def test_missing_heartbeat_is_unknown_not_green():
    assert check.evaluate(ACTIVE, None, NOW)[0] == 3

def test_fresh_startup_heartbeat_with_zero_cycles_is_green():
    # The first getUpdates call blocks up to 10 s; a duty running in that window
    # must not restart a healthy bot just because no cycle has finished yet.
    assert check.evaluate(ACTIVE, dict(FRESH, cycles=0), NOW)[0] == 0


def test_restart_budget_is_bounded_and_windowed():
    heal = {"restarts": [NOW - 10, NOW - 20, NOW - 3600]}
    assert check.restart_budget(heal, NOW) == 0
    heal = {"restarts": [NOW - 20]}
    assert check.restart_budget(heal, NOW) == 1
    assert check.restart_budget({"restarts": []}, NOW) == check.RESTART_MAX


def test_red_triggers_one_restart_and_green_after(monkeypatch, tmp_path):
    """A dead poll loop is repaired once; the fresh heartbeat proves it."""
    state_calls = []
    heartbeats = iter([dict(FRESH, ts=NOW - 500), FRESH])
    restarts = []

    monkeypatch.setattr(check, "unit_state",
                        lambda unit=check.UNIT: state_calls.append(unit) or ACTIVE)
    monkeypatch.setattr(check, "read_heartbeat", lambda path: next(heartbeats))
    monkeypatch.setattr(check, "time", SimpleNamespace(
        time=lambda: NOW, sleep=lambda seconds: None))
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: restarts.append(a[0]) or SimpleNamespace(
            returncode=0, stdout="", stderr=""),
        SubprocessError=subprocess.SubprocessError))
    monkeypatch.setattr(sys, "argv", [
        "telegram-bot-alive.py", "--home", str(tmp_path),
    ])

    assert check.main() == 0
    assert len(restarts) == 1 and restarts[0][:3] == ["systemctl", "--user", "restart"]
    heal = check.read_heal(tmp_path / "health" / "ilya-telegram-bot-heal.json")
    assert len(heal["restarts"]) == 1


def test_unknown_never_restarts(monkeypatch, tmp_path):
    restarts = []
    monkeypatch.setattr(check, "unit_state", lambda unit=check.UNIT: ACTIVE)
    monkeypatch.setattr(check, "read_heartbeat", lambda path: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: restarts.append(a[0]),
        SubprocessError=subprocess.SubprocessError))
    monkeypatch.setattr(sys, "argv", ["telegram-bot-alive.py", "--home", str(tmp_path)])

    assert check.main() == 3
    assert restarts == []


def test_restart_budget_spent_leaves_red(monkeypatch, tmp_path):
    restarts = []
    heal_path = tmp_path / "health" / "ilya-telegram-bot-heal.json"
    heal_path.parent.mkdir(parents=True)
    heal_path.write_text('{"restarts": [%s, %s]}' % (NOW, NOW - 10))
    monkeypatch.setattr(check, "unit_state", lambda unit=check.UNIT: ACTIVE)
    monkeypatch.setattr(check, "read_heartbeat", lambda path: dict(FRESH, ts=NOW - 500))
    monkeypatch.setattr(check, "time", SimpleNamespace(
        time=lambda: NOW, sleep=lambda seconds: None))
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: restarts.append(a[0]),
        SubprocessError=subprocess.SubprocessError))
    monkeypatch.setattr(sys, "argv", ["telegram-bot-alive.py", "--home", str(tmp_path)])

    assert check.main() == 2
    assert restarts == []


def test_red_reason_names_the_unit_from_the_argument(monkeypatch, tmp_path, capsys):
    # A detector invoked with --unit lzhezalia-bot.service must not report
    # ilya's unit in its RED reason. This covers evaluate() and main() wiring:
    # a hardcoded module default in either place fails this test.
    heal_path = tmp_path / "health" / "lzhezalia-bot-heal.json"
    heal_path.parent.mkdir(parents=True)
    heal_path.write_text('{"restarts": [%s, %s]}' % (NOW, NOW - 10))
    seen = []

    def fake_unit_state(unit=check.UNIT):
        seen.append(unit)
        return dict(ACTIVE, ActiveState="failed", Result="exit-code")

    monkeypatch.setattr(check, "unit_state", fake_unit_state)
    monkeypatch.setattr(check, "read_heartbeat", lambda path: FRESH)
    # Pin time so the two restarts at NOW/NOW-10 really spend the budget; without
    # this the real epoch makes them look ancient and main() restarts the LIVE unit.
    monkeypatch.setattr(check, "time", SimpleNamespace(
        time=lambda: NOW, sleep=lambda seconds: None))
    # Fail loudly if the restart branch is ever entered: no test may call systemd.
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("test must not restart a unit")),
        SubprocessError=subprocess.SubprocessError))
    monkeypatch.setattr(sys, "argv", [
        "telegram-bot-alive.py", "--home", str(tmp_path),
        "--unit", "lzhezalia-bot.service",
        "--heartbeat", str(tmp_path / "health" / "lzhezalia-bot.json"),
        "--state", str(heal_path),
    ])

    assert check.main() == 2
    out = capsys.readouterr().out
    assert "lzhezalia-bot.service" in out
    assert "ilya-telegram-bot.service" not in out
    assert seen == ["lzhezalia-bot.service"]


def test_active_unit_with_no_mainpid_is_red_not_a_traceback():
    # Review finding 2026-11-16: `state['MainPID']` raised KeyError when the
    # property was absent, exiting 1 instead of the declared 2/3.
    assert check.evaluate({"ActiveState": "active", "Result": "success"},
                          FRESH, NOW)[0] == 2


def test_non_numeric_heartbeat_ts_is_unknown_not_a_traceback():
    # A null or non-numeric timestamp is an unreadable heartbeat (UNKNOWN 3),
    # not an uncaught TypeError from float().
    assert check.evaluate(ACTIVE, {"ts": None, "cycles": 1}, NOW)[0] == 3
    assert check.evaluate(ACTIVE, {"ts": "not-a-number", "cycles": 1}, NOW)[0] == 3
    assert check.evaluate(ACTIVE, {"cycles": 1}, NOW)[0] == 3


def test_non_finite_heartbeat_ts_is_unknown_not_green():
    # Review finding 2026-11-16: float("nan")/float("inf") parse fine, so a
    # NaN age (nan > 180 is False) or -inf age reported a dead heartbeat as
    # fresh GREEN. A non-finite timestamp is unreadable -> UNKNOWN 3.
    for ts in (float("nan"), float("inf"), float("-inf"), "nan", "inf"):
        code, reason = check.evaluate(ACTIVE, {"ts": ts, "cycles": 5}, NOW)
        assert code == 3, (ts, code, reason)


def test_malformed_heartbeat_file_is_unknown_and_never_restarts(monkeypatch, tmp_path):
    restarts = []
    heartbeat = tmp_path / "health" / "ilya-telegram-bot.json"
    heartbeat.parent.mkdir(parents=True)
    heartbeat.write_text('{"ts": null, "cycles": 5}', encoding="utf-8")
    monkeypatch.setattr(check, "unit_state", lambda unit=check.UNIT: ACTIVE)
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: restarts.append(a[0]),
        SubprocessError=subprocess.SubprocessError))
    monkeypatch.setattr(sys, "argv", ["telegram-bot-alive.py", "--home", str(tmp_path)])

    assert check.main() == 3
    assert restarts == []


def test_retired_unit_is_green_and_never_restarted(monkeypatch, tmp_path):
    """Operator 2026-12-09: the clone bot holds the token; the old unit is held inactive
    by a drop-in on purpose. A routine restart must not run and the duty must stay GREEN."""
    dead = {"ActiveState": "inactive", "MainPID": "0", "Result": "exec-condition"}
    restarts = []
    monkeypatch.setattr(check, "unit_state", lambda unit=check.UNIT: dead)
    monkeypatch.setattr(check, "read_heartbeat", lambda path: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: restarts.append(a[0]),
        SubprocessError=subprocess.SubprocessError))
    dropin_dir = tmp_path / "cfg" / "ilya-telegram-bot.service.d"
    dropin_dir.mkdir(parents=True)
    (dropin_dir / check.RETIRED_DROPIN).write_text("[Service]\nExecCondition=/bin/false\n")
    monkeypatch.setattr(check, "retired_dropin",
                        lambda unit=check.UNIT: REAL_RETIRED_DROPIN(unit, tmp_path / "cfg"))
    monkeypatch.setattr(sys, "argv", ["telegram-bot-alive.py", "--home", str(tmp_path / "home")])

    assert check.main() == 0
    assert restarts == []


def test_retired_detection_needs_the_drop_in_file(tmp_path):
    assert REAL_RETIRED_DROPIN(config_dir=tmp_path) is False
    (tmp_path / "ilya-telegram-bot.service.d").mkdir()
    assert REAL_RETIRED_DROPIN(config_dir=tmp_path) is False
    (tmp_path / "ilya-telegram-bot.service.d" / check.RETIRED_DROPIN).write_text("x")
    assert REAL_RETIRED_DROPIN(config_dir=tmp_path) is True


def test_retired_but_active_unit_is_red_and_never_restarted(monkeypatch, tmp_path):
    """Review finding 2026-12-09 on 03480f2b: a retired unit that is active (for example
    started by hand) shares the token with its replacement. It must read RED, not GREEN,
    and the bounded restart must not run on a retired unit."""
    restarts = []
    running = {"ActiveState": "active", "MainPID": "5151", "Result": "success"}
    monkeypatch.setattr(check, "unit_state", lambda unit=check.UNIT: running)
    monkeypatch.setattr(check, "read_heartbeat", lambda path: FRESH)
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: restarts.append(a[0]),
        SubprocessError=subprocess.SubprocessError))
    dropin_dir = tmp_path / "cfg" / "ilya-telegram-bot.service.d"
    dropin_dir.mkdir(parents=True)
    (dropin_dir / check.RETIRED_DROPIN).write_text("[Service]\nExecCondition=/bin/false\n")
    monkeypatch.setattr(check, "retired_dropin",
                        lambda unit=check.UNIT: REAL_RETIRED_DROPIN(unit, tmp_path / "cfg"))
    monkeypatch.setattr(sys, "argv", ["telegram-bot-alive.py", "--home", str(tmp_path / "home")])

    assert check.main() == 2
    assert restarts == []
    assert check.evaluate(running, FRESH, NOW, retired=True)[0] == 2


def test_inactive_unit_without_retirement_is_still_red():
    dead = {"ActiveState": "inactive", "MainPID": "0", "Result": "exec-condition"}
    assert check.evaluate(dead, None, NOW, retired=False)[0] == 2

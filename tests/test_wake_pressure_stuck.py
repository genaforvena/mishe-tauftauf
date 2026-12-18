"""checks/wake-pressure-stuck.py: pressure mode kept on while every pressure signal reads fresh GREEN.

2026-12-17 20:26Z..2026-12-18 02:19Z: a chained wake started inside the 180 s recovery window
extended the window at every finish, capping wake concurrency to one while both pressure signals
were GREEN. The detector is RED only after the state persists past a legitimate recovery window.
"""
import importlib.util
import json
from pathlib import Path

from mishe_tauftauf import signal_store as store
from mishe_tauftauf import wake

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wake_pressure_stuck", REPO / "checks/wake-pressure-stuck.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

RED = 1000.0
GREEN = 1001.0


def _home(tmp_path, signal="plant-cpu-throttle"):
    store.register(tmp_path, signal, max_age=86400, subscribers=["genome"], now=RED)
    return tmp_path


def _stuck_ledger(home, last_pressure):
    """A recent _pressure_last makes _pressure_in_effect true while both signals read GREEN."""
    wake._ledger_update(home, lambda ledger: ledger.__setitem__(wake.PRESSURE_LAST_KEY, last_pressure))


def test_no_registered_pressure_signal_is_green(tmp_path):
    code, text = check.evaluate(tmp_path, 5000.0)
    assert code == 0 and "no pressure signal registered" in text


def test_non_green_signal_justifies_pressure_mode_and_clears_state(tmp_path):
    home = _home(tmp_path)
    store.observe(home, "plant-cpu-throttle", "RED", now=2000, source="test")
    _stuck_ledger(home, 1990.0)
    (home / "checks").mkdir()
    (home / "checks" / check.STATE_NAME).write_text(json.dumps({"since": 1000.0}))
    code, text = check.evaluate(home, 5000.0)
    assert code == 0 and "justified" in text
    assert not (home / "checks" / check.STATE_NAME).exists()


def test_legitimate_recovery_window_never_reaches_red(tmp_path):
    home = _home(tmp_path)
    store.observe(home, "plant-cpu-throttle", "RED", now=RED, source="test")
    store.observe(home, "plant-cpu-throttle", "GREEN", now=GREEN, source="test")
    now = GREEN + 10.0
    _stuck_ledger(home, now - 5.0)           # a wake that overlapped pressure just finished
    code, detail = check.evaluate(home, now)
    assert code == 0                              # within the recovery window: first suspicion sample
    _stuck_ledger(home, now + 100.0 - 5.0)        # still inside one 180 s window at the next sample
    code, detail = check.evaluate(home, now + 100.0)
    assert code == 0                              # persisted < STUCK_AFTER_S
    code, detail = check.evaluate(home, now + 200.0)   # window lapsed: ledger stale, not in effect
    assert code == 0 and "pressure mode not stuck" in detail
    assert not (home / "checks" / check.STATE_NAME).exists()


def test_stuck_pressure_gate_on_green_host_turns_red_after_persistence(tmp_path):
    home = _home(tmp_path)
    store.observe(home, "plant-cpu-throttle", "RED", now=RED, source="test")
    store.observe(home, "plant-cpu-throttle", "GREEN", now=GREEN, source="test")
    now = GREEN + 1000.0
    _stuck_ledger(home, now - 10.0)
    code, detail = check.evaluate(home, now)
    assert code == 0 and "suspected window" in detail
    later = now + check.STUCK_AFTER_S + 1.0
    _stuck_ledger(home, later - 10.0)             # the chained finish kept the window alive
    code, detail = check.evaluate(home, later)
    assert code == 2 and "RED" in detail and "plant-cpu-throttle" in detail
    # Once the gate clears, green and the persistence state resets.
    code, detail = check.evaluate(home, later + 500.0)
    assert code == 0 and not (home / "checks" / check.STATE_NAME).exists()


def test_stale_signal_justifies_pressure_mode(tmp_path):
    home = _home(tmp_path)
    store.observe(home, "plant-cpu-throttle", "GREEN", now=GREEN, source="test")
    code, detail = check.evaluate(home, GREEN + 200000.0)    # signal aged past max_age
    assert code == 0 and "justified" in detail

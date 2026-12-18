"""checks/wake-starvation.py: repeated unserved wake skips and stale replay backlog.

2026-12-18 00:00-02:40Z: promotion holds fenced queued wakes repeatedly, 13 roles skipped
9-17 times each while pending replays waited 20+ min behind saturated slots.
"""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wake_starvation", REPO / "checks/wake-starvation.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = 2000000.0


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_missing_ledgers_are_green(tmp_path):
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 0 and "0 unserved skip" in text and "no pending replays" in text


def test_one_burst_under_threshold_is_green(tmp_path):
    _write(tmp_path / "wake-skip-ledger.json",
           {f"role-{i}": NOW - 60 - i for i in range(5)})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 0 and "5 unserved skip" in text


def test_unchanged_skip_stamps_are_not_counted_again(tmp_path):
    skips = {f"role-{i}": NOW - 60 for i in range(5)}
    _write(tmp_path / "wake-skip-ledger.json", skips)
    assert check.evaluate(tmp_path, NOW)[0] == 0
    code, text = check.evaluate(tmp_path, NOW + 120)
    assert code == 0 and "5 unserved skip" in text


def test_ten_skips_in_an_hour_turns_red(tmp_path):
    skips = {f"role-{i}": NOW - 60 - i for i in range(10)}
    _write(tmp_path / "wake-skip-ledger.json", skips)
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 2 and "10 unserved wake skips" in text and "role-0=1" in text


def test_skips_older_than_window_are_pruned(tmp_path):
    _write(tmp_path / "wake-skip-ledger.json", {f"r{i}": NOW - 4000 for i in range(12)})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 0 and "0 unserved skip" in text


def test_new_stamps_between_samples_accumulate_into_red(tmp_path):
    skips = {f"r{i}": NOW - 4000 for i in range(12)}
    _write(tmp_path / "wake-skip-ledger.json", skips)
    assert check.evaluate(tmp_path, NOW)[0] == 0          # first sample: old stamps pruned
    # In the hour, each role skips again at a newer stamp (the 02:41 burst).
    _write(tmp_path / "wake-skip-ledger.json", {f"r{i}": NOW - 10 for i in range(10)})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 2


def test_old_pending_replay_turns_red(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"health": NOW - 1801})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 2 and "health" in text and "1801s" in text


def test_fresh_pending_replay_is_green(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"health": NOW - 600})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 0 and "1 pending replay" in text and "oldest health 600s" in text


def test_corrupt_ledger_or_state_is_unknown(tmp_path):
    (tmp_path / "wake-skip-ledger.json").write_text("{not json", encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 3 and "UNKNOWN" in text
    (tmp_path / "wake-skip-ledger.json").unlink()
    (tmp_path / "wake-replay-ledger.json").write_text('{"health": "soon"}', encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 3 and "UNKNOWN" in text
    (tmp_path / "wake-replay-ledger.json").unlink()
    (tmp_path / "checks").mkdir()
    (tmp_path / "checks" / check.STATE_NAME).write_text("[]", encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 3 and "state" in text


def test_pending_replay_detail_names_live_and_dead_wake_units(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"pub": NOW - 900, "rust-plan": NOW - 1801})
    states = {"pub": "activating", "rust-plan": "not-live:inactive"}
    code, text = check.evaluate(tmp_path, NOW, unit_states=lambda roles: states)
    assert code == 2
    assert "wake units: pub=activating, rust-plan=not-live:inactive" in text
    # rust-plan's unit never started, so it cannot be queued for a dispatch slot.
    assert "rust-plan did not start" in text


def test_pending_replay_with_a_dead_unit_names_the_start_path_not_the_slot_queue(tmp_path):
    """A replay whose unit is not live was never queued for a slot.

    Genome measured the slot queue as the cause of the 2026-12-18 RED, and the detail
    named it unconditionally. For a unit that did not start that cause is already refuted
    by the signal's own unit state, so the resolver must be sent to the start path.
    """
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 1900})
    code, text = check.evaluate(tmp_path, NOW, unit_states=lambda roles: {"novice": "not-live:inactive"})
    assert code == 2
    assert "novice did not start" in text
    assert "nothing is queued for a slot" in text
    assert "crowded routing candidate" not in text


def test_pending_replay_with_a_live_unit_names_the_slot_queue(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"pub": NOW - 1900})
    code, text = check.evaluate(tmp_path, NOW, unit_states=lambda roles: {"pub": "activating"})
    assert code == 2
    assert "queued for a dispatch slot or a crowded routing candidate" in text


def test_pending_replay_unit_state_failure_is_unknown_not_red(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"health": NOW - 600})
    code, text = check.evaluate(tmp_path, NOW, unit_states=lambda roles: (_ for _ in ()).throw(RuntimeError("no systemd")))
    assert code == 0
    assert "oldest health 600s" in text and "wake units: health=unknown" in text


def test_wake_unit_states_parse_regardless_of_property_order(tmp_path, monkeypatch):
    """systemd prints MainPID before Id; the parser must key each property to its unit."""
    import subprocess

    prefix = check.wake.wake_prefix(tmp_path)
    stdout = (
        f"MainPID=4242\nId={prefix}-wake@pub.service\nActiveState=activating\n"
        f"LoadState=loaded\n\n"
        f"MainPID=0\nId={prefix}-wake@health.service\nActiveState=activating\n"
        f"LoadState=loaded\n"
    )
    monkeypatch.setattr(check.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout, ""))
    states = check._wake_unit_states(tmp_path, ["pub", "health", "docs"])
    assert states["pub"] == "activating"
    assert states["health"] == "not-live:no-process"
    assert states["docs"] == "unknown"


def test_wake_unit_states_report_a_missing_unit_as_unknown(tmp_path, monkeypatch):
    """A prefix naming no unit is an unresolved name, not an inactive unit.

    ``systemctl show`` prints Id= for a nonexistent unit (LoadState=not-found, inactive,
    MainPID=0), so without LoadState the misresolved name read as confident evidence.
    """
    import subprocess

    prefix = check.wake.wake_prefix(tmp_path)
    stdout = (
        f"MainPID=0\nId={prefix}-wake@pub.service\nActiveState=inactive\n"
        f"LoadState=not-found\n\n"
        f"MainPID=0\nId={prefix}-wake@docs.service\nActiveState=inactive\n"
        f"LoadState=loaded\n"
    )
    monkeypatch.setattr(check.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout, ""))
    states = check._wake_unit_states(tmp_path, ["pub", "docs"])
    assert states["pub"] == "unknown"
    assert states["docs"] == "not-live:inactive"

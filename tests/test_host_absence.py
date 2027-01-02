"""checks/host-absence.py: a long host absence is named with its bounds and how the prior boot ended."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("host_absence", REPO / "checks" / "host-absence.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

DAY = 86400.0
NOW = 1_800_000_000.0


def boots(prev_last: float, cur_first: float, prev_first: float | None = None):
    return [
        {"index": -1, "first_entry": prev_first if prev_first is not None else prev_last - 3600,
         "last_entry": prev_last, "boot_id": "a"},
        {"index": 0, "first_entry": cur_first, "last_entry": NOW, "boot_id": "b"},
    ]


def test_short_absence_is_green_and_names_the_gap():
    code, lines = mod.evaluate(boots(NOW - 1000, NOW - 900), "", NOW)
    assert code == 0
    assert "GREEN" in lines[0]
    assert "1.7 min" in lines[0]


def test_long_absence_is_red_with_bounds_and_clean_poweroff():
    prev_last = NOW - 100 * 60 - 171 * 60
    cur_first = NOW - 100 * 60
    tail = "systemd-poweroff.service: Deactivated successfully.\nReached target poweroff.target - System Power Off.\n"
    code, lines = mod.evaluate(boots(prev_last, cur_first), tail, NOW)
    assert code == 2
    assert "RED" in lines[0]
    assert "171.0 min" in lines[0]
    assert "clean poweroff" in lines[0]


def test_long_absence_without_shutdown_record_names_crash():
    prev_last = NOW - 3600 - 1800
    cur_first = NOW - 3600
    code, lines = mod.evaluate(boots(prev_last, cur_first), "some earlier line\n", NOW)
    assert code == 2
    assert "no clean shutdown record" in lines[0]


def test_old_absence_is_green_after_window():
    prev_last = NOW - 2 * DAY - 3600
    cur_first = NOW - 2 * DAY
    code, lines = mod.evaluate(boots(prev_last, cur_first), "", NOW)
    assert code == 0
    assert "older than 24 h" in lines[0]


def test_single_boot_is_unknown_never_green():
    code, lines = mod.evaluate(boots(NOW - 1000, NOW - 900)[-1:], "", NOW)
    assert code == 3
    assert "UNKNOWN" in lines[0]


def test_long_absence_survives_a_later_reboot_inside_the_window():
    prev_last = NOW - 300 * 60
    cur_first = prev_last + 171 * 60
    rows = [
        {"index": -2, "first_entry": prev_last - 3600, "last_entry": prev_last, "boot_id": "a"},
        {"index": -1, "first_entry": cur_first, "last_entry": cur_first + 600, "boot_id": "b"},
        {"index": 0, "first_entry": cur_first + 900, "last_entry": NOW, "boot_id": "c"},
    ]
    code, lines = mod.evaluate(rows, "Reached target poweroff.target.\n", NOW)
    assert code == 2
    assert "171.0 min" in lines[0]
    assert "clean poweroff" in lines[0]
    assert mod.recent_long_absence(rows, NOW) == (rows[0], rows[1])


def test_old_long_absence_followed_by_recent_short_boot_is_green():
    a_last = NOW - 3 * DAY
    b_first = a_last + 171 * 60
    rows = [
        {"index": -2, "first_entry": b_first - 3600, "last_entry": a_last, "boot_id": "a"},
        {"index": -1, "first_entry": b_first, "last_entry": NOW - 700, "boot_id": "b"},
        {"index": 0, "first_entry": NOW - 600, "last_entry": NOW, "boot_id": "c"},
    ]
    code, lines = mod.evaluate(rows, "", NOW)
    assert code == 0
    assert "GREEN" in lines[0]


def test_parse_boot_list_accepts_wrapped_and_jsonl_and_rejects_malformed():
    rows = [{"index": -1, "boot_id": "a", "first_entry": 1_000_000, "last_entry": 2_000_000},
            {"index": 0, "boot_id": "b", "first_entry": 3_000_000, "last_entry": 4_000_000}]
    assert len(mod.parse_boot_list(json.dumps(rows))) == 2
    assert len(mod.parse_boot_list("\n".join(json.dumps(r) for r in rows))) == 2
    assert mod.parse_boot_list("not json") == []
    assert mod.parse_boot_list(json.dumps([{"index": 0, "first_entry": "bad"}])) == []


def test_cli_reads_fixture_files_and_exits_red(tmp_path):
    prev_last = (NOW - 171 * 60 - 60) * 1_000_000
    cur_first = (NOW - 60) * 1_000_000
    bf = tmp_path / "boots.json"
    bf.write_text(json.dumps([
        {"index": -1, "boot_id": "a", "first_entry": prev_last - 3600_000_000, "last_entry": prev_last},
        {"index": 0, "boot_id": "b", "first_entry": cur_first, "last_entry": int(NOW * 1_000_000)},
    ]))
    tf = tmp_path / "tail.txt"
    tf.write_text("Finished systemd-poweroff.service - System Power Off.\n")
    import subprocess, sys
    proc = subprocess.run([sys.executable, str(REPO / "checks" / "host-absence.py"),
                           "--boots-file", str(bf), "--previous-tail-file", str(tf),
                           "--suspend-state", str(tmp_path / "suspend.json")],
                          capture_output=True, text=True)
    assert proc.returncode == 2
    assert "clean poweroff" in proc.stdout


def test_suspend_increase_over_bound_is_red_and_stays_until_window_ends():
    now = NOW
    event, state = mod.advance_suspend(None, 0.0, "boot-b", now - 120)
    assert event is None
    event, state = mod.advance_suspend(state, 171 * 60.0, "boot-b", now)
    assert event is not None
    assert event["gap"] == 171 * 60.0
    assert "suspended 171.0 min" in mod.suspend_line(event)
    # The same total on the next check is the same suspension, still RED.
    again, state = mod.advance_suspend(state, 171 * 60.0, "boot-b", now + 300)
    assert again is not None and again["gap"] == 171 * 60.0
    # After the 24 h window it ages out with no new increase.
    old, state = mod.advance_suspend(state, 171 * 60.0, "boot-b", now + mod.WINDOW_S + 1)
    assert old is None
    assert "last_gap" not in state


def test_suspend_short_increase_is_not_red():
    event, state = mod.advance_suspend(None, 0.0, "boot-b", NOW - 120)
    event, state = mod.advance_suspend(state, 300.0, "boot-b", NOW)
    assert event is None
    assert state["suspend_total"] == 300.0


def test_suspend_first_check_of_a_boot_uses_the_whole_cumulative_total():
    event, state = mod.advance_suspend(None, 900.0, "boot-b", NOW)
    assert event is not None
    assert event["gap"] == 900.0
    assert state["last_gap"] == 900.0


def test_suspend_gap_survives_a_later_reboot_inside_the_window():
    _, state = mod.advance_suspend(None, 900.0, "boot-a", NOW - 3600)
    event, state = mod.advance_suspend(state, 0.0, "boot-b", NOW)
    assert event is not None
    assert event["gap"] == 900.0
    assert state["boot_id"] == "boot-b"
    assert state["suspend_total"] == 0.0


def test_suspend_seconds_clamps_sampling_noise_and_rejects_real_negative(monkeypatch):
    class FakeTime:
        CLOCK_BOOTTIME = 1

        @staticmethod
        def clock_gettime(_clock):
            return 100.0

        @staticmethod
        def monotonic():
            return 100.0000003

    monkeypatch.setattr(mod, "time", FakeTime)
    assert mod.suspend_seconds() == 0.0

    class BadTime(FakeTime):
        @staticmethod
        def monotonic():
            return 105.0

    monkeypatch.setattr(mod, "time", BadTime)
    assert mod.suspend_seconds() is None


def test_cli_reports_suspend_and_unknown_clock(tmp_path):
    import subprocess, sys
    bf = tmp_path / "boots.json"
    bf.write_text(json.dumps([
        {"index": -1, "boot_id": "a", "first_entry": (NOW - 3600) * 1_000_000,
         "last_entry": (NOW - 3060) * 1_000_000},
        {"index": 0, "boot_id": "b", "first_entry": (NOW - 3000) * 1_000_000,
         "last_entry": int(NOW * 1_000_000)},
    ]))
    tf = tmp_path / "tail.txt"
    tf.write_text("Finished systemd-poweroff.service - System Power Off.\n")
    state = tmp_path / "suspend.json"
    cmd = [sys.executable, str(REPO / "checks" / "host-absence.py"),
           "--boots-file", str(bf), "--previous-tail-file", str(tf),
           "--suspend-state", str(state)]
    first = subprocess.run(cmd + ["--suspend-seconds", "0"], capture_output=True, text=True)
    assert first.returncode == 0
    assert "GREEN" in first.stdout
    second = subprocess.run(cmd + ["--suspend-seconds", "10260"], capture_output=True, text=True)
    assert second.returncode == 2
    assert "suspended 171.0 min" in second.stdout
    # First check of a new boot with no counter baseline and negative total is
    # not measurable: UNKNOWN, never GREEN.
    unknown = subprocess.run(cmd + ["--suspend-seconds", "-1"], capture_output=True, text=True)
    assert unknown.returncode == 3
    assert "UNKNOWN" in unknown.stdout

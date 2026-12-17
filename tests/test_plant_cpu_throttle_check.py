"""checks/plant-cpu-throttle.py: throttle share from two cpu.stat samples, never GREEN on a gap.

Uses a fake cgroup directory so the test does not depend on the host's real quota.
"""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "plant_cpu_throttle", REPO / "checks/plant-cpu-throttle.py"
)
throttle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(throttle)


def _slice(tmp_path, periods, throttled, usec=0, quota="300000 100000"):
    d = tmp_path / "plants.slice"
    d.mkdir(exist_ok=True)
    (d / "cpu.stat").write_text(
        f"usage_usec 1\nuser_usec 1\nsystem_usec 0\nnr_periods {periods}\n"
        f"nr_throttled {throttled}\nthrottled_usec {usec}\n"
    )
    (d / "cpu.max").write_text(quota + "\n")
    return d


def test_first_run_is_unknown_and_writes_state(tmp_path, capsys):
    d = _slice(tmp_path, 1000, 500)
    state = tmp_path / "state.json"
    assert throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"]) == 3
    assert "no previous sample" in capsys.readouterr().out
    saved = json.loads(state.read_text())
    assert saved["nr_throttled"] == 500 and saved["at"] == 100.0


def test_binding_quota_is_fail(tmp_path, capsys):
    state = tmp_path / "state.json"
    d = _slice(tmp_path, 1000, 500, quota="450000 100000")
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice(tmp_path, 1200, 700, usec=50_000_000, quota="450000 100000")  # 200 periods, 200 throttled
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    assert code == 2
    assert out.startswith("FAIL: quota bound in 200 of 200 periods (100%)")
    assert "cpu.max 450000 100000" in out
    assert "300% quota" not in out


def test_unthrottled_quota_is_ok(tmp_path, capsys):
    state = tmp_path / "state.json"
    d = _slice(tmp_path, 1000, 500)
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice(tmp_path, 1200, 502)  # 2 of 200 periods
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    assert code == 0
    assert capsys.readouterr().out.startswith("OK: quota bound in 2 of 200 periods (1%)")


def test_stale_previous_sample_is_unknown(tmp_path, capsys):
    state = tmp_path / "state.json"
    d = _slice(tmp_path, 1000, 500)
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    d = _slice(tmp_path, 9000, 9000)
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "5000"])
    assert code == 3
    assert "previous sample is" in capsys.readouterr().out


def test_counter_reset_is_unknown(tmp_path, capsys):
    state = tmp_path / "state.json"
    d = _slice(tmp_path, 1000, 500)
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    d = _slice(tmp_path, 10, 1)
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    assert code == 3
    assert "went backwards" in capsys.readouterr().out


def test_unreadable_cgroup_is_unknown(tmp_path, capsys):
    code = throttle.main(["--slice", str(tmp_path / "missing"), "--state", str(tmp_path / "s.json"), "--now", "1"])
    assert code == 3
    assert "cannot read cpu.stat" in capsys.readouterr().out


@pytest.mark.parametrize("state_text", [
    '{"at": 100}',                                   # dict without the counter keys
    '{"at": 100, "nr_periods": "x", "nr_throttled": 0, "throttled_usec": 0}',  # non-numeric
    '{"at": true, "nr_periods": 0, "nr_throttled": 0, "throttled_usec": 0}',  # bool is not a sample
    '[1, 2, 3]',                                     # not a dict
])
def test_malformed_previous_state_is_unknown_not_traceback(tmp_path, capsys, state_text):
    d = _slice(tmp_path, 0, 0)
    state = tmp_path / "state.json"
    state.write_text(state_text)
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    assert code == 3
    assert capsys.readouterr().out.startswith("UNKNOWN")


def _sample(periods, throttled, usage):
    return {"at": 100.0, "nr_periods": periods, "nr_throttled": throttled,
            "throttled_usec": 0, "usage_usec": usage}


def test_cpu_count_adds_headroom_to_the_line():
    # 100 s of CPU over 60 s on a 16-CPU machine with no quota: the machine count is the budget.
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 100_000_000),
                                 160.0, cpus=16)
    assert code == 2
    assert "used 1.7 of 16.0 cpus (10%)" in line


def test_headroom_uses_the_slice_quota_when_it_is_below_the_machine():
    # The 2026-12-09 live shape: 3.3 cpus used on 16 host cpus under a 4.5-cpu slice quota.
    # The share against the real budget is 73%, not the 20% the host count printed.
    # Below saturation a lone stall is a first stall (OK); the second consecutive FAILs.
    prev = _sample(100, 50, 0)
    prev["stall_run"] = 1
    prev["cpu_max"] = "450000 100000"
    code, line = throttle.decide(prev, _sample(200, 150, 198_000_000), 160.0,
                                 cpus=16, quota="450000 100000", pressure={"some": 20.0, "full": 12.0})
    assert code == 2
    assert "used 3.3 of 4.5 cpus (73%)" in line


def test_no_cpu_count_keeps_the_line_unchanged():
    _, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 100_000_000), 160.0)
    assert "cpus" not in line



def test_avg300_keeps_a_stalled_throttle_visible_when_avg10_reads_zero():
    # Measured 2026-12-11: 71% of periods bound and avg10 full 0 while avg300 full was 25.7.
    # A 2-7 minute sample must judge stalling on the 5-minute average, not the instant.
    # First stall reads OK; second consecutive FAILs with the avg300 reason.
    prev = _sample(100, 50, 0)
    prev["stall_run"] = 1
    code, line = throttle.decide(prev, _sample(200, 150, 60_000_000), 160.0,
                                 cpus=16, pressure={"some": 1.0, "full": 0.0,
                                                    "some300": 22.0, "full300": 18.0})
    assert code == 2
    assert "cpu.pressure avg300 full is at least 10%" in line


def test_avg10_keeps_a_fresh_stall_visible_when_avg300_has_decayed():
    # Mirror of the avg300 case: the stall began inside the last 10 s, so avg300 has
    # decayed below STALL_PRESSURE while avg10 full is already spiking. Judging on
    # avg300 alone would call this a mis-sized ceiling while work stalls now.
    prev = _sample(100, 50, 0)
    prev["stall_run"] = 1
    code, line = throttle.decide(prev, _sample(200, 150, 60_000_000), 160.0,
                                 cpus=16, pressure={"some": 30.0, "full": 28.0,
                                                    "some300": 8.0, "full300": 6.0})
    assert code == 2
    assert "cpu.pressure avg10 full is at least 10%" in line

def test_avg10_spike_with_a_window_below_threshold_is_not_a_stall():
    # 2026-12-14 24h mine: 9 avg10-only REDs, window 8-9%, 7/9 gone next sample,
    # zero producer timeouts in 57,547 runs. The window share proves the stall
    # did not fill the sample gap, so a 10s spike alone must not FAIL.
    # 60s gap: 4.8s growth = 8% window, under STALL_PRESSURE.
    code, line = throttle.decide(_prev_with_total(1_000_000.0), _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 30.0, "full": 28.0,
                                           "some300": 8.0, "full300": 6.0,
                                           "full_total": 5_800_000.0})
    assert code == 0
    assert "full over this sample 8%" in line
    assert "mis-sized ceiling, not starvation" in line


def test_the_window_share_overrules_a_high_avg300_from_an_earlier_stall():
    # 2026-12-14T23:14Z live: avg300 full 8.7 and avg10 2.8 while the exact share
    # over the 136 s gap was 13%. avg300 still carried an earlier stall, so it can
    # not decide this sample in either direction once the total delta exists.
    # A lone 13% window is a first stall (OK); the second consecutive FAILs.
    prev = _prev_with_total(1_000_000.0)
    prev["stall_run"] = 1
    prev["cpu_max"] = "450000 100000"
    code, line = throttle.decide(prev, _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 3.0, "full": 2.8,
                                           "some300": 9.2, "full300": 8.7,
                                           "full_total": 8_800_000.0})
    assert code == 2
    assert "cpu.pressure full stalled 13% of the sample gap" in line


def test_the_window_share_overrules_a_decayed_avg300_and_a_spiking_avg10():
    # 2026-12-13: avg10 0.9 / avg300 13.8 sat in a 9.3% window. The exact share is
    # the only measure of this sample, so a quiet gap is not a stall even when
    # avg300 (an earlier stall) or avg10 (an instant spike) says otherwise.
    code, line = throttle.decide(_prev_with_total(1_000_000.0), _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 30.0, "full": 28.0,
                                           "some300": 15.0, "full300": 13.8,
                                           "full_total": 6_580_000.0})
    assert code == 0
    assert "full over this sample 9%" in line
    assert "mis-sized ceiling, not starvation" in line


def test_quota_change_between_samples_is_unknown_not_a_mixed_share(tmp_path, capsys):
    state = tmp_path / "state.json"
    throttle.main(["--slice", str(_slice(tmp_path, 1000, 500, quota="300000 100000")),
                   "--state", str(state), "--now", "100"])
    capsys.readouterr()
    code = throttle.main(["--slice", str(_slice(tmp_path, 1200, 700, quota="450000 100000")),
                          "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    assert code == 3
    assert out.startswith("UNKNOWN: cpu.max changed between samples (300000 100000 -> 450000 100000)")


def test_pressure_separates_a_stalling_throttle_from_a_busy_slice():
    _, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 100_000_000), 160.0,
                              pressure={"some": 12.5, "full": 9.0, "some300": 14.0, "full300": 11.5})
    assert "cpu.pressure full avg10 9.0% some avg10 12.5% (avg300 full 11.5% some 14.0%)" in line


def test_no_pressure_keeps_the_line_unchanged():
    _, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 100_000_000), 160.0)
    assert "cpu.pressure full" not in line


def test_unreadable_pressure_file_is_not_a_failure(tmp_path, capsys):
    state = tmp_path / "state.json"
    d = _slice(tmp_path, 1000, 500)
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice(tmp_path, 1200, 502)
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    assert code == 0
    assert "cpu.pressure" not in capsys.readouterr().out


def test_pressure_file_is_read_from_the_slice(tmp_path):
    d = _slice(tmp_path, 1000, 500)
    (d / "cpu.pressure").write_text(
        "some avg10=4.16 avg60=4.86 avg300=6.75 total=1\n"
        "full avg10=3.95 avg60=4.77 avg300=6.58 total=2\n"
    )
    assert throttle.read_pressure(str(d)) == {"some": 4.16, "full": 3.95, "some300": 6.75,
                                              "full300": 6.58, "some_total": 1.0, "full_total": 2.0}


def test_binding_quota_with_idle_slice_is_not_fail():
    # The live 2026-12-08 shape: 4.5-cpu quota on 16 cpus, 70% of periods bound but the
    # slice uses a tenth of the machine and stalls nothing. A mis-sized ceiling, not starvation.
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, pressure={"some": 6.2, "full": 6.1})
    assert code == 0
    assert line.startswith("OK: ")
    assert "mis-sized ceiling, not starvation" in line


def test_binding_quota_with_stalled_work_is_fail():
    prev = _sample(100, 50, 0)
    prev["stall_run"] = 1
    code, line = throttle.decide(prev, _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, pressure={"some": 14.0, "full": 10.5, "some300": 13.0, "full300": 10.2})
    assert code == 2
    assert "cpu.pressure avg300 full is at least 10%" in line


def test_first_stall_below_saturation_is_ok_and_counts():
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 14.0, "full": 10.5, "some300": 13.0, "full300": 10.2})
    assert code == 0
    assert "first of 2 consecutive stalls" in line
    assert "mis-sized ceiling" not in line


def test_second_consecutive_stall_fails():
    prev = _sample(100, 50, 0)
    prev["stall_run"] = 1
    prev["cpu_max"] = "450000 100000"
    code, line = throttle.decide(prev, _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 14.0, "full": 10.5, "some300": 13.0, "full300": 10.2})
    assert code == 2
    assert "first of 2 consecutive stalls" not in line


def test_quiet_gap_resets_stall_run():
    prev = _sample(100, 50, 0)
    prev["stall_run"] = 1
    code, line = throttle.decide(prev, _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 6.0, "full": 5.0})
    assert code == 0
    assert "mis-sized ceiling, not starvation" in line


def test_large_gap_breaks_consecutiveness():
    prev = _sample(100, 50, 0)
    prev["stall_run"] = 1
    code, line = throttle.decide(prev, _sample(200, 150, 96_000_000 + 600_000_000), 800.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 14.0, "full": 10.5, "some300": 13.0, "full300": 10.2})
    assert code == 0
    assert "first of 2 consecutive stalls" in line


def test_saturated_stall_fails_on_first_sample():
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 270_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 14.0, "full": 10.5, "some300": 13.0, "full300": 10.2})
    assert code == 2
    assert "first of 2 consecutive stalls" not in line


def test_unknown_usage_stall_fails_on_first_sample():
    # usage_usec missing on previous sample: avg is None, cannot rule out saturation.
    prev = {"at": 100.0, "nr_periods": 100, "nr_throttled": 50, "throttled_usec": 0}
    code, line = throttle.decide(prev, {"at": 160.0, "nr_periods": 200, "nr_throttled": 150,
                                         "throttled_usec": 0}, 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 14.0, "full": 10.5, "some300": 13.0, "full300": 10.2})
    assert code == 2


def test_stall_run_is_saved_and_inherited_via_main(tmp_path, capsys):
    # Live shape: first stalled run saves stall_run=1; a second identical gap FAILs.
    state = tmp_path / "state.json"
    d = _slice(tmp_path, 1000, 500, usec=0, quota="450000 100000")
    (d / "cpu.pressure").write_text(
        "some avg10=14 avg60=14 avg300=13 total=1000000\n"
        "full avg10=10.5 avg60=11 avg300=10.2 total=2000000\n"
    )
    assert throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"]) == 3
    capsys.readouterr()
    d = _slice(tmp_path, 1200, 700, usec=96_000_000, quota="450000 100000")
    (d / "cpu.pressure").write_text(
        "some avg10=14 avg60=14 avg300=13 total=3000000\n"
        "full avg10=10.5 avg60=11 avg300=10.2 total=8000000\n"
    )
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    assert code == 0
    assert "first of 2 consecutive stalls" in out
    assert json.loads(state.read_text())["stall_run"] == 1
    d = _slice(tmp_path, 1400, 900, usec=192_000_000, quota="450000 100000")
    (d / "cpu.pressure").write_text(
        "some avg10=14 avg60=14 avg300=13 total=5000000\n"
        "full avg10=10.5 avg60=11 avg300=10.2 total=14000000\n"
    )
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "220"])
    out = capsys.readouterr().out
    assert code == 2
    assert json.loads(state.read_text())["stall_run"] == 2


def test_binding_quota_without_pressure_stays_fail():
    # Unreadable pressure cannot rule out stalling, so it keeps the FAIL.
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16)
    assert code == 2
    assert "cpu.pressure is unreadable" in line


def test_binding_quota_with_saturated_slice_is_fail_without_pressure_stall():
    # A whole 4.5-cpu quota used with only 5% full pressure: the work itself is capped, so the
    # documented "saturated at its quota" case (SATURATED_FRACTION) must still FAIL.
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 270_000_000), 160.0,
                                 cpus=16, quota="450000 100000", pressure={"some": 6.0, "full": 5.0})
    assert code == 2
    assert "used 4.5 of 4.5 cpus" in line
    assert "100% of its 4.5-cpu quota" in line
    assert "mis-sized ceiling" not in line


def test_binding_quota_just_below_saturation_is_still_ok():
    # 4.0 cpus is 89% of the 4.5-cpu quota: just under SATURATED_FRACTION, so the no-stall OK holds.
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 240_000_000), 160.0,
                                 cpus=16, quota="450000 100000", pressure={"some": 6.0, "full": 5.0})
    assert code == 0
    assert "mis-sized ceiling, not starvation" in line


def test_saturation_needs_a_readable_quota():
    # Without a quota the average cannot be compared to a limit; the no-stall OK is unchanged.
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 270_000_000), 160.0,
                                 cpus=16, pressure={"some": 6.0, "full": 5.0})
    assert code == 0
    assert "mis-sized ceiling, not starvation" in line


def _prev_with_total(full_total, at=100.0):
    sample = _sample(100, 50, 0)
    sample["at"] = at
    sample["pressure_total"] = {"full": full_total}
    return sample


def test_stall_share_over_the_gap_uses_the_total_delta():
    # 60 s gap, 6 s cumulative full-stall growth: exactly 10% of the window, whatever
    # avg10 or avg300 happen to read at the sample instant.
    # Lone stall is a first stall (OK); second consecutive FAILs on the window.
    prev = _prev_with_total(1_000_000.0)
    prev["stall_run"] = 1
    prev["cpu_max"] = "450000 100000"
    code, line = throttle.decide(prev, _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 1.0, "full": 0.9, "some300": 2.0, "full300": 3.0,
                                           "full_total": 7_000_000.0})
    assert code == 2
    assert "full over this sample 10%" in line
    assert "cpu.pressure full stalled 10% of the sample gap" in line


def test_stall_share_below_the_threshold_is_not_a_stall():
    # 3 s over 60 s is 5%: under STALL_PRESSURE, so the no-stall OK stands.
    code, line = throttle.decide(_prev_with_total(1_000_000.0), _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, quota="450000 100000",
                                 pressure={"some": 1.0, "full": 0.9, "some300": 2.0, "full300": 3.0,
                                           "full_total": 4_000_000.0})
    assert code == 0
    assert "full over this sample 5%" in line
    assert "mis-sized ceiling, not starvation" in line


def test_stall_share_needs_the_previous_total():
    # No stored total (a state written before the total was kept) leaves the averages alone.
    code, line = throttle.decide(_sample(100, 50, 0), _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, pressure={"some": 6.0, "full": 5.0,
                                                    "full_total": 7_000_000.0})
    assert code == 0
    assert "full over this sample" not in line


def test_a_reset_pressure_total_is_skipped_not_negative():
    # A counter reset (reboot, cgroup recreation) must not read as a negative share.
    code, line = throttle.decide(_prev_with_total(9_000_000.0), _sample(200, 150, 96_000_000), 160.0,
                                 cpus=16, pressure={"some": 6.0, "full": 5.0,
                                                    "full_total": 1_000_000.0})
    assert code == 0
    assert "full over this sample" not in line


def test_pressure_totals_are_saved_for_the_next_sample(tmp_path, capsys):
    state = tmp_path / "state.json"
    d = _slice(tmp_path, 1000, 500)
    (d / "cpu.pressure").write_text(
        "some avg10=1.0 avg60=1.0 avg300=1.0 total=11\n"
        "full avg10=0.5 avg60=0.5 avg300=0.5 total=22\n"
    )
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    saved = json.loads(state.read_text())
    assert saved["pressure_total"] == {"full": 22.0}


@pytest.mark.parametrize("quota,expected", [("450000 100000", 4.5), ("max 100000", None),
                                           (None, None), ("bogus", None), ("100000 0", None)])
def test_quota_cpus(quota, expected):
    assert throttle.quota_cpus(quota) == expected


def _slice_with_children(tmp_path, periods, throttled, usec, children, quota="450000 100000"):
    d = _slice(tmp_path, periods, throttled, usec=usec, quota=quota)
    for name, usage in children.items():
        child = d / name
        child.mkdir(exist_ok=True)
        (child / "cpu.stat").write_text(f"usage_usec {usage}\n")
    return d


def test_child_usage_names_the_busiest_units_between_samples(tmp_path, capsys):
    # No cgroup.procs here, so each unit groups under its own name.
    state = tmp_path / "state.json"
    d = _slice_with_children(tmp_path, 1000, 500, 0, {"a.service": 10_000_000, "b.service": 5_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice_with_children(tmp_path, 1200, 700, 50_000_000,
                             {"a.service": 70_000_000, "b.service": 7_000_000, "c.service": 30_000_000})
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    assert code == 2
    # 60 s window: a grew 60 s (1.0 cpu), c appeared at 30 s (0.5 cpu), b grew 2 s (0.03 cpu).
    # The trailing sum says the three named rows are not the whole slice (1.5 cpu here).
    assert ("busiest units: a.service (a.service) 1.0 cpu, c.service (c.service) 0.5 cpu, "
            "b.service (b.service) 0.0 cpu; 3 named of 1.5 cpu over 3 units") in out


def test_units_held_by_one_program_are_named_as_one_group(tmp_path, capsys, monkeypatch):
    # 2026-12-11: 49 tmux scopes held the long-lived views, so the top three UUID rows
    # hid that health_view was most of the slice use. The group must sum them.
    monkeypatch.setattr(throttle, "primary_process",
                        lambda _slice, unit, proc="/proc": "health_view.py" if unit.startswith("pane") else None)
    state = tmp_path / "state.json"
    d = _slice_with_children(tmp_path, 1000, 500, 0, {"pane-a": 10_000_000, "pane-b": 10_000_000,
                                                      "audio.service": 5_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice_with_children(tmp_path, 1200, 700, 50_000_000,
                             {"pane-a": 40_000_000, "pane-b": 34_000_000, "audio.service": 35_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    # panes: 30 + 24 = 54 s over 60 s = 0.9 cpu, grouped above audio's 0.5.
    assert "health_view.py (pane-a, 2 units) 0.9 cpu, audio.service (audio.service) 0.5 cpu" in out
    assert "2 named of 1.4 cpu over 3 units" in out


def test_first_sample_has_no_consumer_names(tmp_path, capsys):
    d = _slice_with_children(tmp_path, 1000, 500, 0, {"a.service": 10_000_000})
    throttle.main(["--slice", str(d), "--state", str(tmp_path / "s.json"), "--now", "100"])
    assert "busiest units" not in capsys.readouterr().out


def test_reset_child_usage_is_skipped_not_negative(tmp_path, capsys):
    state = tmp_path / "state.json"
    d = _slice_with_children(tmp_path, 1000, 500, 0, {"a.service": 50_000_000, "b.service": 10_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice_with_children(tmp_path, 1200, 700, 50_000_000, {"a.service": 5_000_000, "b.service": 40_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    assert "a.service" not in out
    assert "b.service (b.service) 0.5 cpu" in out

def test_ended_units_cpu_is_named_unattributed_not_dropped(tmp_path, capsys):
    # 2026-12-12: the FAIL line read "3 named of 1.5 cpu" while the slice used 3.4;
    # units that ended between samples vanish from the after-sample, and their CPU
    # (short-lived producers/wakes) must be named as unattributed, not dropped.
    state = tmp_path / "state.json"
    def _write(d, periods, throttled, usage, children):
        (d / "cpu.stat").write_text(
            f"usage_usec {usage}\nuser_usec 0\nsystem_usec 0\nnr_periods {periods}\n"
            f"nr_throttled {throttled}\nthrottled_usec 0\n")
        for name in list(d.iterdir()):
            if name.is_dir():
                import shutil; shutil.rmtree(name)
        for name, u in children.items():
            c = d / name; c.mkdir(); (c / "cpu.stat").write_text(f"usage_usec {u}\n")
    d = _slice_with_children(tmp_path, 1000, 500, 0, {})
    _write(d, 1000, 500, 204_000_000, {"gone.service": 60_000_000, "b.service": 30_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    _write(d, 1100, 550, 408_000_000, {"b.service": 120_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    assert "1.9 cpu unattributed (1 unit(s) ended between samples)" in out


def test_child_usage_absent_from_the_slice_is_not_an_error(tmp_path, capsys):
    state = tmp_path / "state.json"
    d = _slice(tmp_path, 1000, 500)
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice(tmp_path, 1200, 700, usec=50_000_000)
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    assert code == 2
    assert "busiest units" not in out


def test_visible_cpus_is_the_affinity_set_not_the_host_count(monkeypatch):
    # os.cpu_count() read 16 on this 4-CPU host; the reader needs the CPUs it can run on.
    import os
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: {0, 1, 2, 3})
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    assert throttle.visible_cpus() == 4


def _fake_proc(tmp_path, pid, comm, argv):
    entry = tmp_path / "proc" / str(pid)
    entry.mkdir(parents=True)
    (entry / "comm").write_text(comm + "\n")
    (entry / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    return tmp_path / "proc"


def test_consumer_line_names_the_processes_a_unit_holds(tmp_path, capsys):
    # An opaque cgroup name (`a.service`) is useless to a human; the process names inside it are not.
    state = tmp_path / "state.json"
    d = _slice_with_children(tmp_path, 1000, 500, 0, {"a.service": 10_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice_with_children(tmp_path, 1200, 700, 50_000_000, {"a.service": 70_000_000})
    (d / "a.service" / "cgroup.procs").write_text("4242\n")
    proc = _fake_proc(tmp_path, 4242, "python", ["python", "-m", "mishe_tauftauf.plant_tape", "--follow"])
    assert throttle.process_hint(str(d), "a.service", proc=str(proc)) == " (plant_tape)"


def test_process_hint_names_a_script_by_basename_and_dedupes():
    # Direct unit tests: no dependence on which processes this host happens to run.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "slice"
        (d / "u.scope").mkdir(parents=True)
        (d / "u.scope" / "cgroup.procs").write_text("11\n12\n13\n")
        for pid, comm, argv in [(11, "python3", ["python3", "tools/network_view.py"]),
                               (12, "python3", ["python3", "tools/network_view.py"]),
                               (13, "arecord", ["arecord", "-q"])]:
            entry = Path(tmp) / "proc" / str(pid)
            entry.mkdir(parents=True)
            (entry / "comm").write_text(comm + "\n")
            (entry / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        assert throttle.process_hint(str(d), "u.scope", proc=str(Path(tmp) / "proc")) == " (network_view.py, arecord)"


def test_process_hint_skips_an_interpreter_option_value():
    # `python3 -W ignore tools/x.py` runs tools/x.py; "ignore" is -W's value, not the script.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "slice"
        (d / "u.scope").mkdir(parents=True)
        (d / "u.scope" / "cgroup.procs").write_text("31\n32\n")
        _fake_proc(tmp_path=Path(tmp), pid=31, comm="python3", argv=["python3", "-W", "ignore", "tools/x.py"])
        _fake_proc(tmp_path=Path(tmp), pid=32, comm="python3", argv=["python3", "-X", "dev", "-m", "mishe_tauftauf.plant_tape"])
        assert throttle.process_hint(str(d), "u.scope", proc=str(Path(tmp) / "proc")) == " (x.py, plant_tape)"


def test_unreadable_unit_processes_are_omitted_not_an_error(tmp_path, capsys):
    # A pid that vanished (no /proc entry) still reports the unit's CPU share, unnamed.
    state = tmp_path / "state.json"
    d = _slice_with_children(tmp_path, 1000, 500, 0, {"a.service": 10_000_000})
    throttle.main(["--slice", str(d), "--state", str(state), "--now", "100"])
    capsys.readouterr()
    d = _slice_with_children(tmp_path, 1200, 700, 50_000_000, {"a.service": 70_000_000})
    (d / "a.service" / "cgroup.procs").write_text("999999999\n")
    code = throttle.main(["--slice", str(d), "--state", str(state), "--now", "160"])
    out = capsys.readouterr().out
    assert code == 2
    assert "busiest units: a.service (a.service) 1.0 cpu" in out


def test_process_hint_never_prints_inline_program_text(tmp_path):
    # `python -c CODE` is program text, not a name; the FAIL line must not carry it.
    d = tmp_path / "slice"
    (d / "u.scope").mkdir(parents=True)
    (d / "u.scope" / "cgroup.procs").write_text("21\n22\n")
    _fake_proc(tmp_path, 21, "python3", ["python3", "-c", "import os\nprint(1)"])
    _fake_proc(tmp_path, 22, "python3", ["python3", "-c", "x" * 500])
    hint = throttle.process_hint(str(d), "u.scope", proc=str(tmp_path / "proc"))
    assert hint == " (python3)"
    assert "\n" not in hint and len(hint) < 20


def _unit(cpu, active, started=0, ended=0):
    return {"cpu": cpu, "active": active, "started": started, "ended": ended}


def test_attribute_unit_cpu_recovers_runs_ended_between_samples():
    previous = {"mono": 1000.0, "units": {
        "finish.service": _unit(10_000_000_000, True, started=500, ended=900),
        "again.service": _unit(2_000_000_000, False, ended=990_000_000),
        "quiet.service": _unit(3_000_000_000, False, ended=990_000_000),
    }}
    current = {"mono": 1100.0, "units": {
        # finished during the gap: active -> inactive with a new InactiveEnterTimestamp
        "finish.service": _unit(22_500_000_000, False, started=500, ended=1_060_000_000),
        # started and finished entirely between samples, so the counter restarted
        "again.service": _unit(8_000_000_000, False, ended=1_070_000_000),
        "quiet.service": _unit(3_000_000_000, False, ended=990_000_000),
        # newly loaded and ended inside the window
        "new.service": _unit(4_000_000_000, False, ended=1_050_000_000),
        # loaded but its last run ended before the previous sample
        "old.service": _unit(9_000_000_000, False, ended=500_000_000),
    }}
    elapsed = throttle.attribute_unit_cpu(previous, current, 100.0, {})
    assert round(elapsed["finish.service"], 4) == 0.125
    assert round(elapsed["again.service"], 4) == 0.08
    assert round(elapsed["new.service"], 4) == 0.04
    assert "quiet.service" not in elapsed
    assert "old.service" not in elapsed
    # a unit still present as a child cgroup is attributed by the cgroup delta, not twice
    capped = throttle.attribute_unit_cpu(previous, current, 100.0, {"finish.service": 1})
    assert "finish.service" not in capped and "again.service" in capped


def test_read_unit_usage_keeps_only_plants_slice_units():
    listing = "mishe-producer-readings.service loaded inactive dead x\noutside.service loaded inactive dead y\n"
    shown = (
        "Id=mishe-producer-readings.service\nCPUUsageNSec=22522739000\nActiveState=inactive\n"
        "Slice=mishe-plants.slice\nActiveEnterTimestampMonotonic=0\n"
        "InactiveEnterTimestampMonotonic=210151914485\n\n"
        "Id=outside.service\nCPUUsageNSec=99000000000\nActiveState=inactive\n"
        "Slice=\nActiveEnterTimestampMonotonic=0\nInactiveEnterTimestampMonotonic=210000000000\n"
    )
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        out = listing if "list-units" in argv else shown
        return type("R", (), {"returncode": 0, "stdout": out, "stderr": ""})()

    units = throttle.read_unit_usage(run)
    assert set(units) == {"mishe-producer-readings.service"}
    assert units["mishe-producer-readings.service"]["cpu"] == 22_522_739_000
    assert units["mishe-producer-readings.service"]["active"] is False
    assert units["mishe-producer-readings.service"]["ended"] == 210_151_914_485
    assert any("list-units" in call for call in calls) and any("show" in call for call in calls)

    def failing(argv, **kwargs):
        return type("R", (), {"returncode": 1, "stdout": "", "stderr": "no bus"})()

    assert throttle.read_unit_usage(failing) is None


def test_ended_units_are_named_and_reduce_the_unattributed_remainder():
    previous = {"at": 100.0, "usage_usec": 0, "children": {"": 0, "a.service": 0}}
    current = {"at": 200.0, "usage_usec": 150_000_000,
               "children": {"": 150_000_000, "a.service": 25_000_000}}
    # Gap 100 s: slice 1.5 cpu, active child 0.25 cpu, ended unit 0.5 cpu -> 0.75 left.
    line = throttle.top_consumers(previous, current, 200.0,
                                  ended_units={"mishe-producer-readings.service": 0.5})
    assert "ended between samples: mishe-producer-readings.service 0.50" in line
    assert "0.8 cpu unattributed" in line
    # Without the systemd attribution the same sample names only the remainder.
    plain = throttle.top_consumers(previous, current, 200.0)
    assert "1.2 cpu unattributed" in plain and "ended between samples:" not in plain

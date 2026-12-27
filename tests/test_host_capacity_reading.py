from mishe_tauftauf import host_capacity_reading as hcr

GB = 1024**3


def _sample(**over):
    base = {
        "anon": 2 * GB,
        "file": 9 * GB,
        "current": 11 * GB,
        "high": 16 * GB,
        "max": 17 * GB,
        "memory_full": 0.0,
        "io_full": 1.0,
        "available_ratio": 0.6,
        "events": {"oom_kill": 0},
    }
    base.update(over)
    return base


def test_file_cache_alone_does_not_limit_the_signal_rule():
    # current is 0.69*high (cache-heavy), anon is 0.13*high: the signal rule stays NORMAL.
    line = hcr.dashboard_line(
        _sample(), previous_current=None, previous_signal=None, at=100.0, now=100.0
    )
    assert "signal rule=NORMAL" in line
    assert "current/high 0.69" in line and "anon/high 0.12" in line


def test_real_anon_growth_still_limits_the_signal_rule():
    s = _sample(anon=15.8 * GB, current=16.5 * GB)
    line = hcr.dashboard_line(
        s, previous_current=None, previous_signal=None, at=100.0, now=100.0
    )
    assert "signal rule=CRITICAL" in line  # anon 0.99*high >= 0.9*max


def test_missing_part_is_unknown_not_normal():
    s = _sample()
    del s["file"]
    line = hcr.dashboard_line(
        s, previous_current=None, previous_signal=None, at=100.0, now=100.0
    )
    assert line.startswith("UNKNOWN") and "file" in line


def test_stale_sample_is_unknown_not_normal():
    line = hcr.dashboard_line(
        _sample(),
        previous_current=None,
        previous_signal=None,
        at=100.0,
        now=1000.0,
        max_age=60.0,
    )
    assert line.startswith("UNKNOWN")


def test_anon_alone_at_max_reaches_critical():
    # Genome blocker (2026-11-01): anon-based decide must still reach CRITICAL when anon alone is at memory.max.
    s = _sample(anon=17 * GB, current=17 * GB)
    line = hcr.dashboard_line(
        s, previous_current=None, previous_signal=None, at=100.0, now=100.0
    )
    assert "signal rule=CRITICAL" in line


def test_anon_at_ninety_percent_of_max_reaches_critical_boundary():
    s = _sample(
        anon=17 * GB * 0.9, current=17 * GB * 0.9
    )  # exact float boundary of max*.9
    obs = hcr.controller_observation(s, at=100.0, now=100.0)
    assert (
        hcr.host_capacity.decide(None, obs, now=100.0, anon_reading=True)["state"]
        == "CRITICAL"
    )


def test_anon_just_below_ninety_percent_of_max_is_not_critical_on_max_rule():
    s = _sample(anon=17 * GB * 0.89, current=17 * GB * 0.89)
    obs = hcr.controller_observation(s, at=100.0, now=100.0)
    assert (
        hcr.host_capacity.decide(None, obs, now=100.0, anon_reading=True)["state"]
        != "CRITICAL"
    )


def test_each_rule_chains_on_its_own_history():
    # Controller latched LIMITED on the current rule (cache-heavy plateau), signal rule never latched.
    # One shared previous row would give the wrong state for one of the two rules.
    # Current rule: cache-heavy sample (current 15 GB: over 0.9*high, under 0.9*max) latches LIMITED.
    held_legacy = hcr.decide_anon(
        None, dict(_sample(current=15 * GB), anon=15 * GB), at=100.0, now=100.0
    )
    assert held_legacy["state"] == "LIMITED"
    line, legacy, signal = hcr.dashboard_frame(
        _sample(),
        previous_current=held_legacy,
        previous_signal=None,
        at=110.0,
        now=110.0,
    )
    assert legacy["state"] == "LIMITED" and signal["state"] == "NORMAL"
    assert "signal rule=NORMAL current rule=LIMITED" in line


def test_frame_returns_rows_for_chaining_and_none_when_unknown():
    line, legacy, signal = hcr.dashboard_frame(
        _sample(), previous_current=None, previous_signal=None, at=100.0, now=100.0
    )
    assert legacy is not None and signal is not None
    line, legacy, signal = hcr.dashboard_frame(
        _sample(anon=None),
        previous_current=None,
        previous_signal=None,
        at=100.0,
        now=100.0,
    )
    assert legacy is None and signal is None and line.startswith("UNKNOWN")


def test_headroom_one_at_no_pressure_zero_at_critical_cut():
    assert hcr.headroom(0.0) == 1.0
    assert hcr.headroom(12.5) == 0.5
    assert hcr.headroom(25.0) == 0.0
    assert hcr.headroom(41.19) == 0.0
    assert hcr.headroom(None) is None
    assert hcr.headroom(float("nan")) is None


def test_headroom_overload_one_at_no_pressure_zero_at_limited_cut():
    assert hcr.headroom_overload(0.0) == 1.0
    assert hcr.headroom_overload(2.5) == 0.5
    assert hcr.headroom_overload(5.0) == 0.0
    assert hcr.headroom_overload(12.5) == 0.0
    assert hcr.headroom_overload(None) is None
    assert hcr.headroom_overload(float("nan")) is None


def test_normal_rows_are_graded_by_overload_headroom_not_critical_headroom():
    # memory_full=2 is NORMAL (overload cut 5): the critical-cut reading stays in 0.80-1.00,
    # while headroom_overload shows the real distance to the LIMITED flip.
    assert hcr.headroom(2.0) == 0.92
    assert hcr.headroom_overload(2.0) == 0.6
    line = hcr.dashboard_line(
        _sample(memory_full=2.0),
        previous_current=None,
        previous_signal=None,
        at=100.0,
        now=100.0,
    )
    assert "headroom 0.92 headroom-overload 0.60" in line


def test_dashboard_line_reports_headroom():
    line = hcr.dashboard_line(
        _sample(memory_full=12.5),
        previous_current=None,
        previous_signal=None,
        at=100.0,
        now=100.0,
    )
    assert "headroom 0.50" in line

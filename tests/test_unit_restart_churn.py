"""Drill for checks/unit-restart-churn.py: a unit restarting in a loop goes RED before the start limit.

Simulated, not live: a fake systemctl stands in for the host, so no real unit is touched.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

from mishe_tauftauf import duties, owed, producers, signal_store

REPO = Path(__file__).resolve().parents[1]
CHECK = REPO / "checks" / "unit-restart-churn.py"


def _load():
    spec = importlib.util.spec_from_file_location("unit_restart_churn", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Host:
    def __init__(self):
        self.count = 0
        self.active = "active"

    def run(self, args):
        class R:
            returncode = 0
            stderr = ""
            stdout = f"ActiveState={self.active}\nNRestarts={self.count}\n"
        return R()


def test_steady_unit_stays_green_and_loop_goes_red():
    mod = _load()
    host = _Host()
    state, now = {}, 1000.0
    code, _, state = mod.evaluate(state, ["u.service"], now, host.run, 900, 3)
    assert code == 3  # one count cannot measure churn
    host.count = 1
    code, _, state = mod.evaluate(state, ["u.service"], now + 300, host.run, 900, 3)
    assert code == 0  # one restart in 5 min is not a loop
    host.count, host.active = 4, "activating"
    code, lines, state = mod.evaluate(state, ["u.service"], now + 600, host.run, 900, 3)
    assert code == 2, lines  # 4 restarts since baseline within 15 min


def test_window_slides_and_manual_reset_restarts_baseline():
    mod = _load()
    host = _Host()
    state, now = {}, 1000.0
    mod.evaluate(state, ["u.service"], now, host.run, 900, 3)
    host.count = 2
    _, _, state = mod.evaluate(state, ["u.service"], now + 100, host.run, 900, 3)
    host.count = 0  # stopped and started by hand: counter went down
    code, lines, state = mod.evaluate(state, ["u.service"], now + 200, host.run, 900, 3)
    assert code == 3, lines
    assert state["u.service"] == [[now + 200, 0]]
    code, lines, _ = mod.evaluate(state, ["u.service"], now + 300, host.run, 900, 3)
    assert code == 0, lines


@pytest.mark.parametrize("prior_time", [None, 99.0, 1000.0, 1001.0])
def test_unusable_baseline_is_unknown_until_the_next_comparison(prior_time):
    mod = _load()
    host = _Host()
    host.count = 1
    unit = "probe.service"
    state = {} if prior_time is None else {unit: [[prior_time, 0]]}
    thresholds = {unit: 1}
    code, lines, state = mod.evaluate(state, [unit], 1000.0, host.run, 900, 3, thresholds)
    assert code == 3, lines
    assert state[unit] == [[1000.0, 1]]
    code, lines, _ = mod.evaluate(state, [unit], 1120.0, host.run, 900, 3, thresholds)
    assert code == 0, lines


def test_confirmed_restart_is_red_while_another_unit_records_its_baseline():
    mod = _load()
    host = _Host()
    host.count = 1
    state = {"probe.service": [[1000.0, 0]]}
    code, lines, _ = mod.evaluate(state, ["new.service", "probe.service"], 1120.0,
                                  host.run, 900, 3, {"probe.service": 1})
    assert code == 2, lines
    assert any("probe.service: 1 restart(s)" in line for line in lines), lines
    assert any("new.service: baseline recorded" in line for line in lines), lines


def test_unreadable_unit_is_unknown():
    mod = _load()

    def broken(args):
        class R:
            returncode = 1
            stdout = ""
            stderr = "boom"
        return R()

    code, _, _ = mod.evaluate({}, ["u.service"], 1000.0, broken, 900, 3)
    assert code == 3


def test_failed_unit_is_red_even_with_frozen_counter():
    # A unit that exhausted its start limit stops restarting: the counter is flat, so the churn window
    # alone reads 0. The failed state must still be RED (2026-11-25 light-cycle-monitor, GREEN for 23 h).
    mod = _load()
    host = _Host()
    state, now = {}, 1000.0
    mod.evaluate(state, ["u.service"], now, host.run, 900, 3)
    host.count, host.active = 6, "failed"
    code, lines, state = mod.evaluate(state, ["u.service"], now + 1200, host.run, 900, 3)
    assert code == 2, lines
    assert any("failed after 6 restart" in line for line in lines), lines


def test_failed_unit_is_red_on_first_sample():
    mod = _load()
    host = _Host()
    host.count, host.active = 6, "failed"
    code, lines, _ = mod.evaluate({}, ["u.service"], 1000.0, host.run, 900, 3)
    assert code == 2, lines


def test_per_unit_threshold_turns_one_restart_red_for_the_probe_only():
    # mishe-dual-probe.service restarts once and must go RED; light-cycle-monitor keeps its threshold of 3.
    mod = _load()
    host = _Host()
    state, now = {}, 1000.0
    thresholds = {"probe.service": 1}
    _, _, state = mod.evaluate(state, ["probe.service", "lcm.service"], now, host.run, 900, 3, thresholds)
    host.count = 1
    code, lines, state = mod.evaluate(state, ["probe.service", "lcm.service"], now + 60, host.run, 900, 3, thresholds)
    assert code == 2, lines
    assert any("probe.service: 1 restart(s)" in line for line in lines), lines
    host.count = 1
    code, lines, state = mod.evaluate(state, ["lcm.service"], now + 120, host.run, 900, 3, thresholds)
    assert code == 0, lines  # lcm alone: one restart is under its threshold of 3


def test_slice_oom_kill_delta_reports_activity_without_naming_a_victim():
    # The aggregate slice counter records OOM activity but cannot identify which unit was killed.
    mod = _load()
    host = _Host()
    state, now = {"oom_kill": [700.0, 1]}, 1000.0
    code, lines, state = mod.evaluate(state, ["u.service"], now, host.run, 900, 3, oom_kill=2)
    assert code == 3  # u.service has no baseline yet
    assert any("oom_kill 1 -> 2" in line for line in lines), lines
    assert any("in the window" in line and "victim UNKNOWN" in line for line in lines), lines
    assert not any("sent the kill(s)" in line for line in lines), lines
    assert state["oom_kill"] == [now, 2]


def test_no_oom_delta_reports_nothing_and_keeps_prior_sample():
    mod = _load()
    host = _Host()
    state, now = {"oom_kill": [700.0, 7]}, 1000.0
    code, lines, state = mod.evaluate(state, ["u.service"], now, host.run, 900, 3, oom_kill=7)
    assert not any("oom_kill" in line for line in lines), lines
    assert state["oom_kill"] == [now, 7]


def test_unreadable_oom_counter_preserves_last_good_and_makes_check_unknown():
    mod = _load()
    host = _Host()
    now = 1000.0
    state = {"oom_kill": [now - 300, 3], "u.service": [[now - 300, 0]]}
    code, lines, state = mod.evaluate(state, ["u.service"], now, host.run, 900, 3, oom_kill=-1)
    assert code == 3, lines
    assert any("kill source is UNKNOWN" in line for line in lines), lines
    assert state["oom_kill"] == [now - 300, 3]  # unreadable must not erase the last good sample


def test_first_oom_counter_sample_is_unknown_until_a_comparable_baseline_exists():
    mod = _load()
    host = _Host()
    now = 1000.0
    state = {"u.service": [[now - 300, 0]]}
    code, lines, state = mod.evaluate(state, ["u.service"], now, host.run, 900, 3, oom_kill=7)
    assert code == 3, lines
    assert any("no comparable prior sample" in line for line in lines), lines


def test_stale_oom_counter_sample_does_not_attribute_a_delta_to_the_window():
    mod = _load()
    host = _Host()
    now = 5000.0
    state = {"oom_kill": [now - 901, 7], "u.service": [[now - 300, 0]]}
    code, lines, state = mod.evaluate(state, ["u.service"], now, host.run, 900, 3, oom_kill=8)
    assert code == 3, lines
    assert any("no comparable prior sample" in line for line in lines), lines
    assert not any("sent the kill(s)" in line for line in lines), lines


def test_slice_events_path_decodes_cgroup_v2_record_and_mount_root(tmp_path):
    mod = _load()
    mount = tmp_path / "cgroup2"
    mountinfo = f"34 24 0:29 /tenant {mount} rw - cgroup2 cgroup2 rw"
    process = tmp_path / "proc/123"
    process.mkdir(parents=True)
    process.joinpath("cgroup").write_text(
        "0::/tenant/user.slice/mishe.slice/mishe-plants.slice/check.service\n"
    )
    slice_dir = mount / "user.slice/mishe.slice/mishe-plants.slice"
    slice_dir.mkdir(parents=True)
    (slice_dir / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 4\n")
    mountinfo_path = tmp_path / "mountinfo"
    mountinfo_path.write_text(mountinfo + "\n")

    assert mod.slice_events_path(
        "0::/tenant/user.slice/mishe.slice/mishe-plants.slice/check.service\n", mountinfo
    ) == mount / "user.slice/mishe.slice/mishe-plants.slice/memory.events"
    assert mod.slice_oom_kill(
        proc_root=tmp_path / "proc", mountinfo=mountinfo_path
    ) == 4
    (slice_dir / "memory.events").unlink()
    assert mod.slice_oom_kill(
        proc_root=tmp_path / "proc", mountinfo=mountinfo_path
    ) == -1


def test_duty_routes_a_restart_to_health_without_refreshing_an_incomplete_reading(tmp_path, monkeypatch):
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(r'''#!/bin/sh
printf 'ActiveState=active\n'
case "$3" in
    mishe-dual-probe.service) printf 'NRestarts=%s\n' "$RESTART_CHURN_COUNT" ;;
    *) printf 'NRestarts=0\n' ;;
esac
''')
    systemctl.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("RESTART_CHURN_COUNT", "0")

    name = "unit-restart-churn"
    now = 10_000.0
    from mishe_tauftauf import signal_store as store
    store.register(tmp_path, "budget", max_age=10 ** 9, subscribers=[])
    store.observe(tmp_path, "budget", "GREEN", now=now, source="t")
    duty = next(item for item in duties.declared(REPO, tmp_path) if item["name"] == name)
    proc = tmp_path / "proc"
    process = proc / "123"
    process.mkdir(parents=True)
    process.joinpath("cgroup").write_text(
        "0::/tenant/user.slice/mishe.slice/mishe-plants.slice/check.service\n"
    )
    cgroup_mount = tmp_path / "cgroup2"
    slice_dir = cgroup_mount / "user.slice/mishe.slice/mishe-plants.slice"
    slice_dir.mkdir(parents=True)
    (slice_dir / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 4\n")
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(f"34 24 0:29 /tenant {cgroup_mount} rw - cgroup2 cgroup2 rw\n")
    duty["command"] = [*duty["command"], "--proc-root", str(proc), "--mountinfo", str(mountinfo)]
    signal_store.register(tmp_path, name, now=now, **duty["signal"])

    def run(at):
        assert producers.run(tmp_path, name, duty["command"], now=at, timeout=duty["timeout"],
                             red_codes=tuple(duty["red_codes"]), unknown_codes=tuple(duty["unknown_codes"])) == 0
        return signal_store.read(tmp_path, name, now=at)

    assert run(now).state == "UNKNOWN"
    now += duty["every"]
    assert run(now).value == "GREEN"
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=now))

    monkeypatch.setenv("RESTART_CHURN_COUNT", "1")
    now += duty["every"]
    red = run(now)
    assert red.value == "RED"
    assert "mishe-dual-probe.service: 1 restart(s)" in red.reason
    assert f"signal:{name}" in owed.check(tmp_path, "health", now=now).reasons
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=now))

    (tmp_path / "unit-restart-churn.json").unlink()
    assert run(now + duty["every"]).observed_at == red.observed_at
    late = now + duty["signal"]["max_age"] + 1
    assert signal_store.expire(tmp_path, now=late) == [name]
    assert signal_store.read(tmp_path, name, now=late).state == "UNKNOWN"
    assert f"signal:{name}" in owed.check(tmp_path, "health", now=late).reasons

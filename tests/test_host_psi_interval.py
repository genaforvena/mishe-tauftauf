"""checks/host-psi-interval.py: interval full fraction vs avg60 full disagreement."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "host_psi_interval", REPO / "checks/host-psi-interval.py")
interval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(interval)

NOW = 1_800_000_000.0


def row(at, full_total, some_total, avg60=0.0, state="NORMAL", **extra):
    observation = {"memory_full": avg60, "memory_some": 0.0,
                   "memory_full_total_us": full_total,
                   "memory_some_total_us": some_total}
    observation.update(extra)
    return {"version": 1, "checked_at": at, "observation": observation,
            "state": state, "limited": state != "NORMAL"}


def series(n=3, step=137.0, full_us_per_s=14.0, some_us_per_s=24.0):
    """Rows whose memory-full stall is ~0.0014% per tick."""
    rows = []
    full = 16_778_000_000
    some = 18_681_000_000
    for i in range(n):
        rows.append(row(NOW - (n - 1 - i) * step, full, some))
        full += int(full_us_per_s * step)
        some += int(some_us_per_s * step)
    return rows


def test_quiet_intervals_are_green():
    code, line = interval.judge(series(), 0, NOW)
    assert code == interval.OK, line
    assert "2 interval(s)" in line and "none reached 5% interval full" in line


def test_interval_reaching_the_cut_while_avg60_below_is_red():
    rows = series()
    # 6% full stall over 137 s on the last interval, avg60 full stayed at 2.0%.
    rows[-1]["observation"]["memory_full_total_us"] += int(0.06 * 137.0 * 1e6)
    rows[-1]["observation"]["memory_full"] = 2.0
    code, line = interval.judge(rows, 0, NOW)
    assert code == interval.RED, line
    assert "6.0" in line and "avg60 full was 2.00%" in line


def test_exactly_the_cut_interval_is_red():
    rows = series()
    rows[-1]["observation"]["memory_full_total_us"] += int(0.05 * 137.0 * 1e6)
    rows[-1]["observation"]["memory_full"] = 0.0
    code, line = interval.judge(rows, 0, NOW)
    assert code == interval.RED, line


def test_interval_starting_under_at_the_cut_avg60_is_not_a_disagreement():
    """avg60 already at/above 5% at the previous tick: decide() flagged the pressure,
    so the interval ending under 5% is its tail, not a stall the average missed."""
    rows = series()
    rows[-2]["observation"]["memory_full"] = 14.39
    rows[-2]["state"] = "LIMITED"
    rows[-1]["observation"]["memory_full_total_us"] += int(0.08 * 137.0 * 1e6)
    rows[-1]["observation"]["memory_full"] = 4.43
    code, line = interval.judge(rows, 0, NOW)
    assert code == interval.OK and "none reached 5% interval full" in line, line


def test_avg60_at_the_cut_is_not_a_disagreement():
    rows = series()
    rows[-1]["observation"]["memory_full_total_us"] += int(0.06 * 137.0 * 1e6)
    rows[-1]["observation"]["memory_full"] = 5.0
    code, line = interval.judge(rows, 0, NOW)
    assert code == interval.OK, line


def disagreement_at(age_s):
    """A 6% interval disagreement ending ``age_s`` before NOW, plus two quiet
    recent rows at NOW-274 and NOW."""
    rows = []
    full, some = 16_778_000_000, 18_681_000_000
    start = NOW - age_s - 137.0
    rows.append(row(start, full, some))
    full += int(0.06 * 137.0 * 1e6)
    some += int(0.06 * 137.0 * 1e6)
    rows.append(row(start + 137.0, full, some, avg60=2.0))
    for at in (NOW - 274.0, NOW):
        delta = at - rows[-1]["checked_at"]
        full += max(1, int(0.0001 * delta * 1e6))
        some += max(1, int(0.0001 * delta * 1e6))
        rows.append(row(at, full, some, avg60=0.0))
    return rows


def test_disagreement_inside_the_window_is_red():
    code, line = interval.judge(disagreement_at(23 * 3600.0), 0, NOW)
    assert code == interval.RED and "6.0" in line, line


def test_disagreement_older_than_the_window_ages_out():
    code, line = interval.judge(disagreement_at(25 * 3600.0), 0, NOW)
    assert code == interval.OK, line
    assert "none reached 5% interval full" in line, line


def test_latest_row_without_totals_is_unknown():
    rows = series(2)
    rows[-1]["observation"].pop("memory_full_total_us")
    rows[-1]["observation"].pop("memory_some_total_us")
    code, line = interval.judge(rows, 0, NOW)
    assert code == interval.UNKNOWN and "no valid cumulative PSI totals" in line, line


def test_stale_newest_row_is_unknown():
    rows = series()
    code, line = interval.judge(rows, 0, NOW + 601)
    assert code == interval.UNKNOWN and "old" in line, line


def test_one_row_with_totals_has_no_interval():
    code, line = interval.judge(series(1), 0, NOW)
    assert code == interval.UNKNOWN and "no usable interval" in line, line


def test_counter_reset_is_skipped_not_red():
    rows = series(3)
    rows[-1]["observation"]["memory_full_total_us"] = 100
    rows[-1]["observation"]["memory_some_total_us"] = 200
    code, line = interval.judge(rows, 0, NOW)
    assert code == interval.OK and "1 counter reset" in line, line


def test_gap_longer_than_bound_is_skipped():
    rows = series(2, step=1200.0, full_us_per_s=0.0, some_us_per_s=0.0)
    rows[-1]["observation"]["memory_full_total_us"] += int(0.20 * 1200.0 * 1e6)
    code, line = interval.judge(rows, 0, NOW)
    assert code == interval.UNKNOWN and "1 gap" in line, line


def test_torn_line_is_unknown():
    code, line = interval.judge(series(), 1, NOW)
    assert code == interval.UNKNOWN and "torn" in line, line


def test_missing_file_and_empty_file_are_unknown(tmp_path):
    assert interval.load_rows(str(tmp_path / "absent.jsonl")) == ([], 0)
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    rows, torn = interval.load_rows(str(empty))
    assert interval.judge(rows, torn, NOW)[0] == interval.UNKNOWN


def test_unterminated_last_line_is_an_inflight_append(tmp_path):
    path = tmp_path / "samples.jsonl"
    good = [json.dumps(r) + "\n" for r in series()]
    path.write_text("".join(good) + '{"version": 1, "checked_at": ')
    rows, torn = interval.load_rows(str(path))
    assert torn == 0 and len(rows) == len(good)
    assert interval.judge(rows, torn, NOW)[0] == interval.OK


def test_malformed_interior_line_is_torn(tmp_path):
    path = tmp_path / "samples.jsonl"
    lines = [json.dumps(r) + "\n" for r in series()]
    lines.insert(1, "not json\n")
    path.write_text("".join(lines))
    rows, torn = interval.load_rows(str(path))
    assert torn == 1
    assert interval.judge(rows, torn, NOW)[0] == interval.UNKNOWN


def test_cli_exit_codes(tmp_path):
    path = tmp_path / "samples.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in series()))
    result = subprocess.run(
        [sys.executable, str(REPO / "checks/host-psi-interval.py"),
         "--samples", str(path), "--now", str(NOW)],
        capture_output=True, text=True)
    assert result.returncode == 0 and "host-psi-interval: GREEN" in result.stdout, result.stderr
    rows = series()
    rows[-1]["observation"]["memory_full_total_us"] += int(0.2 * 137.0 * 1e6)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    result = subprocess.run(
        [sys.executable, str(REPO / "checks/host-psi-interval.py"),
         "--samples", str(path), "--now", str(NOW)],
        capture_output=True, text=True)
    assert result.returncode == 2 and "host-psi-interval: RED" in result.stdout, result.stderr


def _event_of(line):
    from mishe_tauftauf import coverage_event
    last = line.splitlines()[-1]
    assert last.startswith(coverage_event.EVENT_MARK), line
    return last[len(coverage_event.EVENT_MARK):]


def test_a_new_hit_moves_the_declared_event_under_the_same_red(tmp_path):
    """A second stall inside the 24 h RED is a new incident, not hidden by the first."""
    from mishe_tauftauf import coverage_event
    rows = series()
    rows[-1]["observation"]["memory_full_total_us"] += int(0.06 * 137.0 * 1e6)
    rows[-1]["observation"]["memory_full"] = 2.0
    code1, line1 = interval.judge(rows, 0, NOW)
    assert code1 == interval.RED, line1
    event1 = _event_of(line1)

    shifted = [dict(r, observation=dict(r["observation"])) for r in rows]
    shifted[-1]["checked_at"] += 1.0
    code2, line2 = interval.judge(shifted, 0, NOW + 1.0)
    assert code2 == interval.RED, line2
    assert _event_of(line2) != event1

    # An older hit added behind the same newest hit leaves the identity unchanged.
    older = [dict(r, observation=dict(r["observation"])) for r in rows]
    delta = int(0.06 * 137.0 * 1e6)
    older[-2]["observation"]["memory_full_total_us"] += delta
    older[-2]["observation"]["memory_full"] = 2.0
    older[-1]["observation"]["memory_full_total_us"] += delta
    code3, line3 = interval.judge(older, 0, NOW)
    assert code3 == interval.RED, line3
    assert _event_of(line3) == event1

    detail = tmp_path / "host-psi-interval.detail"
    detail.write_text(f"host-psi-interval: RED {line1}\n")
    assert coverage_event.declared_event("host-psi-interval", detail) == event1

"""checks/host-load-interval.py: a 30-minute below-threshold interval, or an honest UNKNOWN.

The interval is only GREEN from continuous, fresh, complete samples: a gap, a torn
line, an unreadable reading or a stale file is missing evidence, not a quiet stretch.
"""

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "host_load_interval", REPO / "checks/host-load-interval.py")
interval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(interval)

NOW = 1_800_000_000.0
GOOD = {"available_kb": 20 * 1024 * 1024, "io_avg10": 2.0, "mem_avg10": 0.2}


def rows(count=31, step=60, **overrides):
    out = []
    for index in range(count):
        row = {"at": NOW - (count - 1 - index) * step, **GOOD}
        row.update(overrides)
        out.append(row)
    return out


def test_complete_below_threshold_interval_is_green():
    code, _ = interval.judge(rows(), 0, NOW)
    assert code == interval.OK


@pytest.mark.parametrize("overrides", [
    {"mem_avg10": 10.0},
    {"io_avg10": 15.5},
    {"available_kb": 5 * 1024 * 1024},
])
def test_any_sample_at_a_trip_threshold_is_red(overrides):
    sample = rows()
    sample[10].update(overrides)
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED, line


def test_memory_psi_below_ten_is_green():
    code, _ = interval.judge(rows(mem_avg10=9.99), 0, NOW)
    assert code == interval.OK
def test_gap_in_samples_is_unknown():
    sample = rows()
    del sample[10:16]  # a 7-minute hole: missing evidence, not a quiet stretch
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.UNKNOWN and "gap" in line


def test_stale_file_is_unknown():
    code, line = interval.judge(rows(), 0, NOW + interval.STALE_S + 1)
    assert code == interval.UNKNOWN and "old" in line


def test_unreadable_reading_is_unknown_not_green():
    sample = rows()
    sample[5]["mem_avg10"] = None
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.UNKNOWN and "unreadable" in line


def test_torn_line_is_unknown(tmp_path):
    path = tmp_path / "samples.jsonl"
    path.write_text('{"at": 1, "available_kb": 1}\nnot json\n')
    loaded, torn = interval.load_samples(str(path))
    assert len(loaded) == 1 and torn == 1
    code, _ = interval.judge(loaded, torn, 2.0)
    assert code == interval.UNKNOWN


def test_missing_file_is_unknown(tmp_path):
    loaded, torn = interval.load_samples(str(tmp_path / "absent.jsonl"))
    assert (loaded, torn) == ([], 0)
    assert interval.judge(loaded, torn, NOW)[0] == interval.UNKNOWN

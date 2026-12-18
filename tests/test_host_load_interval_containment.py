"""checks/host-load-interval.py names a containment trip that covers a sample gap.

A gap is still UNKNOWN (missing evidence is not a quiet stretch), but the line says
whether a host-guard stop explains it: on 2026-12-15 two explicit trips
(14:30-14:44Z and 15:04-15:23Z) left the window without samples and a reader had
to rediscover the cause from the journal by hand.
"""

import importlib.util
import json
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "host_load_interval", REPO / "checks" / "host-load-interval.py")
interval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(interval)

NOW = 1_800_000_000.0
GOOD = {"available_kb": 20 * 1024 * 1024, "io_avg10": 2.0, "mem_avg10": 0.2}
GAP_START, GAP_END = NOW - 1300, NOW - 800  # 500 s without samples, wider than MAX_GAP_S


def samples(first=NOW - 1800, last=NOW, step=60, skip=(GAP_START, GAP_END)):
    out = []
    at = first
    while at <= last:
        if not (skip[0] < at < skip[1]):
            out.append({"at": at, **GOOD})
        at += step
    return out


def archive(directory, cleared, stopped, reason="explicit stop"):
    (directory / f"tripped-{int(cleared * 1e9)}.json").write_text(
        json.dumps({"at": stopped, "reason": reason, "observation": None}))


def test_a_gap_with_no_trip_record_stays_unannotated(tmp_path):
    code, line = interval.judge(samples(), 0, NOW, state=tmp_path)
    assert code == interval.UNKNOWN and "gap of" in line and "containment" not in line, line


def test_a_trip_covering_the_gap_is_named_with_its_reason(tmp_path):
    stopped = GAP_START - 30
    archive(tmp_path, cleared=GAP_END + 60, stopped=stopped)
    code, line = interval.judge(samples(), 0, NOW, state=tmp_path)
    assert code == interval.UNKNOWN
    assert f"containment trip {time.strftime('%H:%M:%SZ', time.gmtime(stopped))} (explicit stop)" in line, line


def test_a_trip_cleared_before_the_gap_does_not_explain_it(tmp_path):
    archive(tmp_path, cleared=GAP_START - 300, stopped=GAP_START - 900)
    code, line = interval.judge(samples(), 0, NOW, state=tmp_path)
    assert code == interval.UNKNOWN and "containment" not in line, line


def test_a_live_latch_covers_a_gap_after_it(tmp_path):
    (tmp_path / "tripped").write_text(json.dumps({"at": GAP_START - 30, "reason": "explicit stop"}))
    code, line = interval.judge(samples(), 0, NOW, state=tmp_path)
    assert code == interval.UNKNOWN and "(explicit stop) covers the gap" in line, line


def test_a_leading_coverage_gap_is_judged_against_its_own_span(tmp_path):
    # An older file with a leading hole wider than MAX_GAP_S: the missing span is
    # window start .. first in-window sample, not first sample .. newest. (A file
    # that begins inside the window is a different branch, named as such.)
    stopped = NOW - 1750
    # Cleared after the window start but before the first in-window sample: only
    # the window-start span admits this trip, so the test fails if the span
    # starts at the first sample instead.
    archive(tmp_path, cleared=NOW - 1500, stopped=stopped)
    code, line = interval.judge(samples(first=NOW - 2100, skip=(NOW - 1850, NOW - 1400)), 0, NOW, state=tmp_path)
    assert code == interval.UNKNOWN and "samples cover only" in line, line
    assert "(explicit stop) covers the gap" in line, line


def test_two_trips_say_how_many_more_covered_it(tmp_path):
    archive(tmp_path, cleared=GAP_END + 60, stopped=GAP_START - 30)
    archive(tmp_path, cleared=GAP_END + 120, stopped=GAP_START + 10)
    code, line = interval.judge(samples(), 0, NOW, state=tmp_path)
    assert code == interval.UNKNOWN and "and 1 more" in line, line


def test_an_unreadable_trip_record_adds_no_guess(tmp_path):
    (tmp_path / "tripped-1800000000000000000.json").write_text("{not json")
    code, line = interval.judge(samples(), 0, NOW, state=tmp_path)
    assert code == interval.UNKNOWN and "containment" not in line, line

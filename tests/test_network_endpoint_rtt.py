"""Endpoint round-trip line: newest reading per endpoint with age; stale or absent is UNKNOWN, never a calm number."""
import calendar
import importlib.util
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def _load_view():
    spec = importlib.util.spec_from_file_location("network_view_endpoint_test", REPO / "tools" / "network_view.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


view = _load_view()
NOW = calendar.timegm(time.strptime("2026-12-11T02:00Z", "%Y-%m-%dT%H:%MZ"))


def test_no_rows_is_unknown():
    assert view.endpoint_rtt_line([], NOW).startswith("UNKNOWN (no endpoint round-trip reading yet)")


def test_newest_reading_per_endpoint_with_age():
    rows = [
        {"at": "2026-12-11T01:00Z", "target": "144.225.67.36", "avg_ms": 150.0, "loss": 0},
        {"at": "2026-12-11T01:27Z", "target": "144.225.67.36", "avg_ms": 199.1, "loss": 0},
        {"at": "2026-12-11T01:27Z", "target": "144.225.67.208", "avg_ms": 202.1, "loss": 0},
    ]
    line = view.endpoint_rtt_line(rows, NOW)
    assert "144.225.67.36 199.1 ms, loss 0%, 33 min ago" in line
    assert "144.225.67.208 202.1 ms, loss 0%, 33 min ago" in line
    assert "150" not in line


def test_retired_endpoint_after_rotation_is_not_shown_unknown():
    # Live 2026-12-12 22:00Z: .208/.36 retired at rotation to .22, yet the pane
    # showed both as "UNKNOWN (last reading 37/45 h old)" beside a GREEN
    # network-endpoint detector, which judges only the newest batch.
    rows = [
        {"at": "2026-12-11T01:27Z", "target": "144.225.67.36", "avg_ms": 199.1, "loss": 0},
        {"at": "2026-12-11T09:23Z", "target": "144.225.67.208", "avg_ms": 26.8, "loss": 0.0},
        {"at": "2026-12-11T20:58Z", "target": "144.225.67.22", "avg_ms": 26.6, "loss": 0.0},
    ]
    line = view.endpoint_rtt_line(rows, NOW + 20 * 3600)
    assert "144.225.67.22 26.6 ms, loss 0%, 62 min ago" in line, line
    assert "144.225.67.208" not in line and "144.225.67.36" not in line, line


def test_stale_reading_is_unknown_not_calm():
    rows = [{"at": "2026-12-10T22:52Z", "target": "144.225.67.36", "avg_ms": 1.26, "loss": 0}]
    line = view.endpoint_rtt_line(rows, NOW)
    assert "UNKNOWN (last reading" in line
    assert "1.26 ms" not in line


def test_no_answer_is_unknown():
    rows = [{"at": "2026-12-11T01:59Z", "target": "144.225.67.36", "avg_ms": None, "loss": 100}]
    assert "UNKNOWN (no answer" in view.endpoint_rtt_line(rows, NOW)


def test_lossy_reading_names_the_ping_count():
    # Live 2026-12-16 12:19Z: "loss 12%" from the 8-ping probe is one lost reply,
    # not a lossy link; the count beside the share makes that readable.
    rows = [{"at": "2026-12-16T10:33Z", "target": "144.225.67.172", "avg_ms": 29.765,
             "loss": 12.0, "packets": 8}]
    now = calendar.timegm(time.strptime("2026-12-16T12:19Z", "%Y-%m-%dT%H:%MZ"))
    line = view.endpoint_rtt_line(rows, now)
    assert "loss 12% (1 of 8 pings), 106 min ago" in line, line
    clean = [{"at": "2026-12-16T10:33Z", "target": "144.225.67.172", "avg_ms": 29.7,
              "loss": 0.0, "packets": 8}]
    assert "loss 0%, " in view.endpoint_rtt_line(clean, now)
    no_count = [{"at": "2026-12-16T10:33Z", "target": "144.225.67.172", "avg_ms": 29.7,
                 "loss": 12.0}]
    assert "loss 12%, " in view.endpoint_rtt_line(no_count, now)


def test_bad_rows_are_skipped_and_missing_file_is_empty(tmp_path):
    assert view.endpoint_rtt_rows(tmp_path / "absent.jsonl") == []
    p = tmp_path / "rtt.jsonl"
    p.write_text('not json\n{"at": "bad", "target": "x"}\n')
    assert view.endpoint_rtt_line(view.endpoint_rtt_rows(p), NOW).startswith("UNKNOWN (no endpoint")


def test_stale_reading_under_guard_trip_is_named_as_guard_hold():
    rows = [{"at": "2026-12-11T09:23Z", "avg_ms": 26.8, "loss": 0.0, "target": "144.225.67.208"}]
    now = calendar.timegm(time.strptime("2026-12-11T13:00Z", "%Y-%m-%dT%H:%MZ"))
    line = view.endpoint_rtt_line(rows, now, guard_holding=True)
    assert "held back by the host guard" in line
    assert "UNKNOWN" in line
    plain = view.endpoint_rtt_line(rows, now, guard_holding=False)
    assert "held back" not in plain and "last reading" in plain

"""slow_since_line: since when the secure handshake has stayed slow, in whole UTC hours."""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("network_view_slow_since", REPO / "tools" / "network_view.py")
view = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(REPO / "tools"))
spec.loader.exec_module(view)


def row(at, handshake):
    host = {"connect_ms": 70.0, "tls_ms": handshake + 70.0, "total_ms": handshake + 200.0, "ok": True}
    return {"at": at, "internet": {"gstatic": dict(host), "cloudflare": dict(host)}}


def hour_rows(hour, handshake, n=4):
    return [row(f"2026-11-27T{hour:02d}:{m:02d}:00Z", handshake) for m in range(0, n * 10, 10)]


def test_slow_run_starts_at_first_slow_hour():
    data = hour_rows(7, 280) + hour_rows(8, 700) + hour_rows(9, 720)
    text = view.slow_since_line(data)
    assert "since 2026-11-27 08:00Z" in text
    assert "2 hours" in text


def test_newest_hour_not_slow_says_so():
    data = hour_rows(8, 700) + hour_rows(9, 280)
    assert view.slow_since_line(data).startswith("not slow in the newest hour")


def test_thin_hour_is_unknown_and_marks_start_as_at_least():
    data = hour_rows(7, 700, n=1) + hour_rows(8, 700) + hour_rows(9, 720)
    assert "since at least 2026-11-27 08:00Z" in view.slow_since_line(data)


def test_no_rows_is_unknown():
    assert view.slow_since_line([]).startswith("UNKNOWN")


def test_thin_newest_hour_is_named_as_filling_not_barely_unknown():
    # probes land every ~3.4 min, so every hour starts with 1-2 rows; the newest hour then reads
    # UNKNOWN for its first minutes unless the line says the hour is still filling
    data = hour_rows(8, 700) + hour_rows(9, 700, n=2)
    line = view.slow_since_line(data)
    assert line.startswith("UNKNOWN")
    assert "still filling" in line
    assert "21:00" not in line or "newest hour 09:00Z" in line
    assert "2 of 3" in line
    assert "too few handshake rows" not in line


def test_gap_before_slow_run_is_named_with_earlier_slow_state():
    data = hour_rows(7, 780, n=6) + hour_rows(11, 800) + hour_rows(12, 820)
    line = view.slow_since_line(data)
    assert "since at least 2026-11-27 11:00Z" in line
    assert "no probes 11-27 07:50Z–11:00Z" in line
    assert "earlier slow too" in line
    assert "6 h across the gap since 2026-11-27 07:00Z" in line
    assert len(line) <= 190  # the pane is 172 columns; the longer-run clause may extend it slightly


def test_gap_with_earlier_slow_run_names_the_longer_run():
    # 5 slow hours, then a gap, then 2 more slow hours: the line names both the current
    # run and the longer run across the gap, so a gap cannot hide a sustained slowdown
    data = hour_rows(5, 750, n=6) + hour_rows(6, 760, n=6) + hour_rows(7, 770, n=6)
    data += hour_rows(8, 780, n=6) + hour_rows(9, 790, n=6)
    data += hour_rows(13, 800) + hour_rows(14, 820)
    line = view.slow_since_line(data)
    assert "since at least 2026-11-27 13:00Z" in line
    assert "10 h across the gap since 2026-11-27 05:00Z" in line
    assert len(line) <= 190




def test_gap_with_earlier_fast_hours_does_not_name_a_longer_run():
    data = hour_rows(7, 280, n=6) + hour_rows(11, 800) + hour_rows(12, 820)
    line = view.slow_since_line(data)
    assert "across the gap" not in line


def test_gap_before_slow_run_does_not_call_an_earlier_fast_hour_slow():
    data = hour_rows(7, 280, n=6) + hour_rows(11, 800) + hour_rows(12, 820)
    line = view.slow_since_line(data)
    assert "no probes 11-27 07:50Z–11:00Z" in line
    assert "earlier not slow" in line


def test_thin_hour_without_a_gap_names_no_gap():
    # one measured row in 08Z, but other probes ran that hour: thin, not silent
    data = hour_rows(8, 700, n=1)
    data += [{"at": f"2026-11-27T08:{m:02d}:00Z", "internet": {}} for m in (10, 20, 30, 40, 50)]
    data += hour_rows(9, 700) + hour_rows(10, 720)
    line = view.slow_since_line(data)
    assert "since at least 2026-11-27 09:00Z" in line
    assert "no probes" not in line

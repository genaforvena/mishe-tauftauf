"""The window's per-hour answer strip for one device: a sleeping device reads as a night pattern.

Rows are synthetic; each row carries one device with an answered or silent pass.
"""
import importlib.util
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sys.path.insert(0, str(REPO / "tools"))
view = load(REPO / "tools" / "network_view.py", "network_view_hour_rhythm_under_test")

DAY0 = 1_765_411_200  # midnight UTC; hour offsets from here are UTC hours
NOW = DAY0 + 24 * 3600 - 60


def row(hour, answered, minute=0):
    ts = DAY0 + hour * 3600 + minute * 60
    result = ({"ok": True, "wifi": "ASSOCIATED", "neigh": "REACHABLE", "avg_ms": 46.0, "loss_pct": 0.0,
               "steady_avg_ms": 40.0, "steady_max_ms": 55.0}
              if answered else
              {"ok": False, "why": "no reply", "wifi": "ASSOCIATED", "neigh": "FAILED"})
    return {"ts": ts, "devices": {"iMac-Rozalia": result}}


def test_night_silent_day_answers_shows_pattern():
    rows = []
    for hour in range(24):
        answers = 7 <= hour <= 8 or 19 <= hour <= 22
        for m in (0, 10, 20, 30, 40, 50):
            rows.append(row(hour, answers, m))
    line = view.device_hour_rhythm_text(rows, "iMac-Rozalia", NOW)
    strip = line.rsplit(": ", 1)[1]
    assert len(strip) == 24
    assert strip[7] == "█" and strip[21] == "█"
    assert strip[3] == "▁"  # silent hour is the lowest bar, not a gap
    assert "last 24h" in line


def test_hour_with_no_reading_is_a_dot_not_a_bar():
    rows = [row(h, True, m) for h in range(12) for m in (0, 15, 30)]  # only 0..11 UTC have readings
    line = view.device_hour_rhythm_text(rows, "iMac-Rozalia", NOW)
    strip = line.rsplit(": ", 1)[1]
    assert strip[13] == "·"
    assert strip[5] == "█"


def test_too_few_rows_says_nothing():
    rows = [row(h, True) for h in range(5)]
    assert view.device_hour_rhythm_text(rows, "iMac-Rozalia", NOW) is None


def test_device_absent_from_rows_is_not_counted_as_silence():
    rows = [{"ts": DAY0 + h * 3600, "devices": {"other": {"avg_ms": 1.0}}} for h in range(30)]
    assert view.device_hour_rhythm_text(rows, "iMac-Rozalia", NOW) is None


def test_rows_older_than_a_day_are_ignored():
    old = [row(h, True) for h in range(30)]
    for r in old:
        r["ts"] -= 3 * 24 * 3600
    assert view.device_hour_rhythm_text(old, "iMac-Rozalia", NOW) is None

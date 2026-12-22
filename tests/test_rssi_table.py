"""Note3 vantage in the rolling RSSI table: sampler path only, fail-closed stale/wrong-status."""
import datetime
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_under_test", REPO / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rt = load("rssi_table")
UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)


def _site(tmp_path, rows, fname="note3_samples_run_unit.jsonl"):
    hh = tmp_path / "spatial" / "work" / "household"
    hh.mkdir(parents=True)
    (hh / fname).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (tmp_path / "senses" / "map").mkdir(parents=True)
    rt.configure(str(tmp_path), now=NOW)
    return tmp_path


def _row(ts, rssi=-15, status="ok", reason=None):
    wifi = {"status": status, "rssi_dbm": rssi, "frequency_mhz": 2427}
    if reason:
        wifi = {"status": status, "reason": reason}
    return {"wall_ts": ts, "wifi": wifi}


def test_note3_vantage_reads_fresh_sampler_row(tmp_path):
    t = NOW.timestamp()
    _site(tmp_path, [_row(t - 120, -40), _row(t - 30, -15)])
    out = rt.note3_vantage()
    assert out["rssi"] == -15 and out["rssi_dbm"] == -15
    assert out["frequency_mhz"] == 2427
    assert out["rssi_age_s"] == 30.0


def test_note3_vantage_stale_row_is_unknown_never_old_value(tmp_path):
    t = NOW.timestamp()
    _site(tmp_path, [_row(t - 600, -15)])
    out = rt.note3_vantage()
    assert out["rssi"] == "UNKNOWN"
    assert "stale > 180" in out["reason"]


def test_stale_age_reason_bands_minutes_and_hours_not_raw_seconds(tmp_path):
    # Live 03:49Z map: "newest RSSI row is 10936.4 s old" beside the phone
    # line's "3 h". The reason must use the map's age bands; the raw numeric
    # age field and the stale bound stay exact.
    t = NOW.timestamp()
    _site(tmp_path, [_row(t - 600, -15)])
    out = rt.note3_vantage()
    assert out["rssi"] == "UNKNOWN"
    assert "Note3 sampler row is 10 min old (stale > 180 s)" in out["reason"]
    assert out["rssi_age_s"] == 600.0
    (tmp_path / "spatial" / "work" / "household" / "note3_samples_run_unit.jsonl").write_text(
        json.dumps(_row(t - 10936, -15)) + "\n", encoding="utf-8")
    out = rt.note3_vantage()
    assert "Note3 sampler row is 3 h old (stale > 180 s)" in out["reason"]
    assert rt._age_text(45) == "45 s"
    assert rt._age_text(600) == "10 min"
    assert rt._age_text(10936.4) == "3 h"


def test_note3_vantage_disconnected_wifi_is_unknown_with_reason(tmp_path):
    t = NOW.timestamp()
    _site(tmp_path, [_row(t - 10, status="unknown", reason="wifi not connected (DISCONNECTED)")])
    out = rt.note3_vantage()
    assert out["rssi"] == "UNKNOWN"
    assert "DISCONNECTED" in out["reason"]


def test_note3_vantage_missing_file_is_unknown(tmp_path):
    (tmp_path / "senses" / "map").mkdir(parents=True)
    rt.configure(str(tmp_path), now=NOW)
    out = rt.note3_vantage()
    assert out["rssi"] == "UNKNOWN"
    assert "no Note3 sampler file" in out["reason"]


def test_note3_vantage_unknown_row_names_row_reason_not_no_value(tmp_path):
    # The sampler row can be status "unknown" with no wifi key at all
    # (live: adb device not found). The reason must name that diagnostic,
    # not fall back to opaque "no value".
    t = NOW.timestamp()
    _site(tmp_path, [{"wall_ts": t - 10, "status": "unknown",
                      "reason": "adb: adb rc=1: adb: device '4d00553d61ab90b7' not found"}])
    out = rt.note3_vantage()
    assert out["rssi"] == "UNKNOWN"
    assert "adb: adb rc=1: adb: device '4d00553d61ab90b7' not found" in out["reason"]
    assert "no value" not in out["reason"]

def test_adapter_parses_rssi_and_ble_lines():
    assert rt.rt.parse_rssi_line("0 100 wifi_link_rssi_dbm=-52") == ("value", -52, 100)
    assert rt.rt.parse_rssi_line("0 100 wifi_link_rssi_dbm unavailable reason=disconnected")[0] == "unavailable"
    assert rt.rt.parse_ble_line("0 100 ble_scan_state adapter=x phase=window") == (100, "adapter=x phase=window")
    assert rt.rt.parse_kv_fields("adapter=x phase=window") == {"adapter": "x", "phase": "window"}

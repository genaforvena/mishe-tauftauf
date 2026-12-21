"""Parser tests for tools/note3_sampler.py (adb dumpsys -> derived Note3 row)."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("note3_sampler", ROOT / "tools/note3_sampler.py")
ns = importlib.util.module_from_spec(spec)
sys.modules["note3_sampler"] = ns
spec.loader.exec_module(ns)


WIFI_LINE = (
    "mWifiInfo SSID: \"home\", BSSID: aa:bb:cc:dd:ee:ff, MAC: 00:11:22:33:44:55, "
    "Supplicant state: COMPLETED, RSSI: -18, Link speed: 72Mbps, "
    "Frequency: 2437MHz, Net ID: 1\n"
)


def test_parse_wifi_keeps_link_numbers_and_drops_identifiers():
    out = ns.parse_wifi(WIFI_LINE)
    assert out == {"status": "ok", "rssi_dbm": -18, "frequency_mhz": 2437,
                   "link_speed_mbps": 72}
    assert "SSID" not in str(out) and "BSSID" not in str(out)


def test_parse_wifi_not_completed_is_unknown_with_state():
    out = ns.parse_wifi(WIFI_LINE.replace("COMPLETED", "DISCONNECTED"))
    assert out["status"] == "unknown"
    assert "DISCONNECTED" in out["reason"]
    assert "rssi_dbm" not in out


def test_parse_wifi_sentinel_rssi_is_not_a_link():
    out = ns.parse_wifi(WIFI_LINE.replace("RSSI: -18", "RSSI: -127"))
    assert out == {"status": "unknown", "reason": "wifi not connected (COMPLETED)"}


def test_parse_wifi_empty_line_is_unknown():
    assert ns.parse_wifi("  \n") == {"status": "unknown", "reason": "no mWifiInfo line"}


def test_parse_battery_reads_fields_from_dumpsys_battery():
    text = (
        "Current Battery Service state:\n"
        "  AC powered: false\n"
        "  USB powered: true\n"
        "  status: 2\n"
        "  level: 51\n"
    )
    assert ns.parse_battery(text) == {
        "level_pct": 51, "usb_powered": True, "ac_powered": False, "status_code": 2,
    }


def test_parse_battery_missing_fields_stay_none_not_zero():
    assert ns.parse_battery("Current Battery Service state:\n") == {
        "level_pct": None, "usb_powered": False, "ac_powered": False, "status_code": None,
    }

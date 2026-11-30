"""The window's DEVICE PING line: a silent or stale device reading is never a calm line.

Rows come from a temporary site; the line shows each device's average, its loss and the row's age.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sys.path.insert(0, str(REPO / "tools"))
view = load(REPO / "tools" / "network_view.py", "network_view_device_line_under_test")
care = load(REPO / "checks" / "network-care.py", "network_care_device_line_under_test")


def point_at(monkeypatch, tmp_path, rows):
    log = tmp_path / "devices.jsonl"
    if rows is not None:
        log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(view, "DEVICES_LOG", log)


def test_missing_log_is_unknown(monkeypatch, tmp_path):
    point_at(monkeypatch, tmp_path, None)
    assert view.devices_line(now=1000.0).startswith("UNKNOWN")


def test_fresh_row_shows_average_loss_and_age(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 3600, "devices": {"iMac-Rozalia": {"ok": True, "avg_ms": 900.0, "loss_pct": 0.0}}},
        {"ts": now - 120, "devices": {"iMac-Rozalia": {"ok": True, "avg_ms": 63.9, "loss_pct": 0.0}}},
    ])
    line = view.devices_line(now=now)
    assert "iMac-Rozalia 64 ms burst avg, steady pass no steady pass (UNKNOWN), 0% loss" in line
    assert "read 2 min ago" in line
    assert "STALE" not in line


def test_silent_device_is_named_not_shown_as_fast(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iPad-Rozalia": {"ok": False, "why": "timeout"}}},
    ])
    line = view.devices_line(now=now)
    assert line.startswith("UNKNOWN")
    assert "iPad-Rozalia no reply (timeout)" in line
    assert "ms avg" not in line


def test_old_row_is_marked_stale(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 40 * 60, "devices": {"iMac-Rozalia": {"ok": True, "avg_ms": 5.0, "loss_pct": 0.0}}},
    ])
    line = view.devices_line(now=now)
    assert line.startswith("UNKNOWN")
    assert "40 min old (STALE)" in line
    assert "ms avg" not in line


def test_malformed_lines_are_skipped(monkeypatch, tmp_path):
    now = 10_000.0
    log = tmp_path / "devices.jsonl"
    log.write_text("not json\n" + json.dumps({"ts": now - 30, "devices": {"iMac-Rozalia": {"ok": True, "avg_ms": 4.0, "loss_pct": 0.0}}}) + "\n")
    monkeypatch.setattr(view, "DEVICES_LOG", log)
    assert "iMac-Rozalia 4 ms burst avg, steady pass no steady pass (UNKNOWN), 0% loss" in view.devices_line(now=now)


def test_future_row_is_unknown_in_view_and_detector(monkeypatch, tmp_path):
    now = 10_000.0
    rows = [{"ts": now + 60, "devices": {"Example": {"ok": True, "avg_ms": 4.0, "loss_pct": 0.0}}}]
    point_at(monkeypatch, tmp_path, rows)
    assert care.devices_state(rows, now)[0] == 3
    line = view.devices_line(now=now)
    assert line.startswith("UNKNOWN")
    assert "from the future" in line
    assert "ms avg" not in line


@pytest.mark.parametrize(
    "reply",
    [
        {"ok": True, "avg_ms": 4.0},
        {"ok": True, "avg_ms": 4.0, "loss_pct": "broken"},
        {"ok": True, "avg_ms": float("nan"), "loss_pct": 0.0},
        {"ok": True, "avg_ms": 4.0, "loss_pct": 100.0},
    ],
)
def test_invalid_reply_is_unknown_in_view_and_detector(monkeypatch, tmp_path, reply):
    now = 10_000.0
    rows = [{"ts": now - 30, "devices": {"Example": reply}}]
    point_at(monkeypatch, tmp_path, rows)
    line = view.devices_line(now=now)
    assert line.startswith("UNKNOWN")
    assert "Example" in line
    assert "ms avg" not in line

    code, message = care.devices_state(rows, now)
    assert code == 3
    assert "Example" in message


def test_newer_empty_row_does_not_hide_behind_an_older_reply(monkeypatch, tmp_path):
    now = 10_000.0
    rows = [
        {"ts": now - 90, "devices": {"Example": {"ok": True, "avg_ms": 4.0, "loss_pct": 0.0}}},
        {"ts": now - 30, "devices": {}},
    ]
    point_at(monkeypatch, tmp_path, rows)
    assert view.devices_line(now=now).startswith("UNKNOWN")
    assert care.devices_state(rows, now)[0] == 3


@pytest.mark.parametrize("broken_row", [b'{"ts":', b'{"ts": null}', b'\xff'])
def test_unreadable_newest_row_is_unknown_in_view_and_detector(monkeypatch, tmp_path, capsys, broken_row):
    now = 10_000.0
    network = tmp_path / "network"
    network.mkdir()
    log = network / "devices.jsonl"
    good_row = {"ts": now - 60, "devices": {"Example": {"ok": True, "avg_ms": 4.0, "loss_pct": 0.0}}}
    log.write_bytes(json.dumps(good_row).encode() + b"\n" + broken_row + b"\n")
    monkeypatch.setattr(view, "DEVICES_LOG", log)
    monkeypatch.setattr(care.time, "time", lambda: now)

    assert view.devices_line(now=now).startswith("UNKNOWN")
    assert care.devices(tmp_path) == 3
    assert "unreadable" in capsys.readouterr().err


def test_arp_silent_device_says_not_answering_the_lan(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {"ok": False, "why": "no reply", "neigh": "FAILED"}}},
    ])
    line = view.devices_line(now=now)
    assert line.startswith("UNKNOWN")
    assert "iMac-Rozalia not answering the LAN (no ARP answer)" in line
    assert "no reply (no reply)" not in line


def test_arp_probing_device_is_not_called_no_reply_twice(monkeypatch, tmp_path):
    """The live iMac state 2026-11-26: ARP still PROBE, associated. Say it plainly, once."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {"ok": False, "why": "no reply",
                                                       "neigh": "PROBE", "wifi": "ASSOCIATED"}}},
    ])
    line = view.devices_line(now=now)
    assert "iMac-Rozalia not answering the LAN yet (ARP still probing), still on Wi-Fi" in line
    assert "no reply (no reply)" not in line


def test_non_object_device_value_is_unreadable_not_a_crash(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iPad-Rozalia": "garbage"}},
    ])
    line = view.devices_line(now=now)
    assert line.startswith("UNKNOWN")
    assert "iPad-Rozalia unreadable ping result" in line


def test_associated_silent_device_with_frozen_counters_is_linked(monkeypatch, tmp_path):
    """Associated on Wi-Fi but not answering, and the router's counters for it did not move: say so."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {"ok": False, "why": "no reply",
                                                       "neigh": "INCOMPLETE", "wifi": "ASSOCIATED"}}},
    ])
    reads = [{"ok": True, "ts": now - 600 + i, "clients": [
        {"name": "iMac-Rozalia", "rx": 144.0, "tx": 130.0, "dbm": -28},
        {"name": "iPhone", "rx": 100.0 + i, "tx": 50.0 + i, "dbm": -27},
    ]} for i in range(view.FROZEN_READS)]
    monkeypatch.setattr(view, "router_rows", lambda: reads)
    line = view.devices_line(now=now)
    assert "iMac-Rozalia not answering the LAN (no ARP answer), still on Wi-Fi" in line
    assert "counters unchanged over the last 6 reads" in line
    assert "(associated but not answering; a sleeping device or a dead link can look like this)" in line
    assert "not a network fault" not in line
    assert line.startswith("UNKNOWN")


def test_associated_silent_device_without_frozen_counters_is_not_linked(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {"ok": False, "why": "no reply",
                                                       "neigh": "INCOMPLETE", "wifi": "ASSOCIATED"}}},
    ])
    monkeypatch.setattr(view, "router_rows", lambda: [])
    line = view.devices_line(now=now)
    assert "still on Wi-Fi (associated but not answering; no router counters to tell a sleeping device from a dead link)" in line
    assert "counters unchanged" not in line
    assert "not a network fault" not in line
    assert "sleeping device looks like this" not in line


def test_steady_pass_shapes_a_slow_burst_without_hiding_the_spikes(monkeypatch, tmp_path):
    """Measured 2026-11-30: 5 back-to-back echoes on the iMac averaged 172 ms while 200 spaced
    ones from the same device ran 0.9 ms median. Both shapes appear, neither replaces the other."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {
            "ok": True, "avg_ms": 172.1, "loss_pct": 0.0,
            "neigh": "DELAY", "wifi": "ASSOCIATED",
            "steady_loss_pct": 0.0, "steady_avg_ms": 0.9, "steady_max_ms": 419.0,
        }}},
    ])
    line = view.devices_line(now=now)
    assert "iMac-Rozalia 172 ms burst avg, 1 ms avg when spaced out (burst up to 419 ms)" in line
    assert "ms burst avg, steady pass" not in line  # the spaced pass answered: never named UNKNOWN


def test_missing_steady_pass_is_named_unknown_not_a_pass(monkeypatch, tmp_path):
    """A dead or stopped steady pass is UNKNOWN, never a fast average."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {"ok": True, "avg_ms": 0.9, "loss_pct": 0.0}}},
    ])
    line = view.devices_line(now=now)
    assert "iMac-Rozalia 1 ms burst avg, steady pass no steady pass (UNKNOWN)" in line
    assert line.startswith("UNKNOWN")


def test_unreadable_steady_pass_is_named_unknown(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {
            "ok": True, "avg_ms": 0.9, "loss_pct": 0.0,
            "steady_loss_pct": 0.0, "steady_avg_ms": float("nan"), "steady_max_ms": 4.0,
        }}},
    ])
    line = view.devices_line(now=now)
    assert "steady pass steady pass unreadable (UNKNOWN)" in line
    assert line.startswith("UNKNOWN")


def test_silent_steady_pass_keeps_the_loss_history(monkeypatch, tmp_path):
    """A spaced pass with no reply is the same evidence as a silent burst, not a calm line."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {
            "ok": False, "why": "no reply", "neigh": "FAILED",
            "steady_loss_pct": 100.0, "steady_avg_ms": None,
        }}},
    ])
    line = view.devices_line(now=now)
    assert "iMac-Rozalia not answering the LAN (no ARP answer)" in line
    assert "ms burst avg" not in line
    assert line.startswith("UNKNOWN")


def spaced_rows(now, count, values, gap=60.0):
    """`count` rows `gap` seconds apart ending at `now`; None values are rows without the pass."""
    return [{"ts": now - (count - 1 - i) * gap,
             "devices": {"iMac-Rozalia": {
                 "ok": True, "avg_ms": 59.0, "loss_pct": 0.0, "neigh": "REACHABLE",
                 "wifi": "ASSOCIATED",
                 **({} if v is None else {"steady_loss_pct": 0.0, "steady_avg_ms": v,
                                          "steady_max_ms": v * 2.0})}}}
            for i, v in enumerate(values)]


def test_spaced_trend_answers_was_it_worse_than_usual(monkeypatch, tmp_path):
    """Measured 2026-11-30: four spaced samples 19.9-26.9 ms. The window shows that band as a
    sparkline beside the newest number, and names how many readings it comes from."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, spaced_rows(now, 4, [19.9, 26.9, 20.7, 21.2]))
    line = view.devices_line(now=now)
    assert "spaced trend " in line
    assert "4 of the last 4 readings" in line
    assert "max 27 ms" in line


def test_spaced_trend_is_not_drawn_from_too_few_readings(monkeypatch, tmp_path):
    """Two readings across one span is not a baseline: no sparkline, but the newest number stays."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, spaced_rows(now, 2, [19.9, 21.2]))
    line = view.devices_line(now=now)
    assert "spaced trend" not in line
    assert "21 ms avg when spaced out" in line


def test_spaced_trend_counts_a_missing_pass_as_missing(monkeypatch, tmp_path):
    """A row whose spaced pass did not answer is a reading we do not have, not a fast number."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, spaced_rows(now, 5, [19.9, None, 20.7, None, 21.2]))
    line = view.devices_line(now=now)
    assert "spaced trend " in line
    assert "3 of the last 5 readings" in line


def test_spaced_trend_breaks_across_a_producer_gap(monkeypatch, tmp_path):
    """A quiet host leaves a gap longer than the run interval; that is a new series, so the older
    readings are left out rather than drawn as one calm trend."""
    now = 10_000.0
    old = spaced_rows(now - 4000.0, 3, [19.9, 20.0, 20.1])
    fresh = spaced_rows(now, 3, [110.0, 120.0, 115.0])
    point_at(monkeypatch, tmp_path, old + fresh)
    line = view.devices_line(now=now)
    assert "3 of the last 3 readings" in line
    assert "max 120 ms" in line


def test_spaced_trend_is_absent_for_a_device_without_the_pass(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, spaced_rows(now, 5, [None] * 5))
    line = view.devices_line(now=now)
    assert "spaced trend" not in line
    assert "steady pass no steady pass (UNKNOWN)" in line

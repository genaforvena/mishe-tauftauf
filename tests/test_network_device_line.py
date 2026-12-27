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


def test_device_off_wifi_says_so(monkeypatch, tmp_path):
    """Live state 2026-12-02: iMac absent from the router's listing and ARP FAILED.

    A person must not read this as a fault on our side, nor mix it up with a powered-on device
    that dropped ARP: the window names the two states differently.
    """
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {"ok": False, "why": "no reply",
                                                      "neigh": "FAILED", "wifi": "ABSENT"}}},
    ])
    line = view.devices_line(now=now)
    assert line.startswith("UNKNOWN")
    assert "iMac-Rozalia off the Wi-Fi (not listed by the router) and not answering the LAN" in line
    assert "no ARP answer" not in line
    assert "still on Wi-Fi" not in line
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
    assert "still on Wi-Fi (associated since" in line and "counters unchanged" in line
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
    assert "still on Wi-Fi (associated but silent since" in line and "sleep or dead link unknown" in line
    assert "counters unchanged" not in line
    assert "not a network fault" not in line
    assert "sleeping device looks like this" not in line

def test_silent_device_head_names_how_long_it_has_been_silent(monkeypatch, tmp_path):
    """Live 2026-12-13 14:28Z: the iMac had been silent since 14:16Z, but the pane cut
    dropped the history clause carrying "still running since", so the window showed a
    silent device with no duration. The head clause must carry it."""
    now = 10_000.0
    silent = {"ok": False, "why": "no reply", "neigh": "FAILED", "wifi": "ASSOCIATED"}
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 1200, "devices": {"iMac-Rozalia": {"ok": True, "avg_ms": 37.0, "loss_pct": 0.0,
                                                        "steady_loss_pct": 4.8, "steady_avg_ms": 37.3,
                                                        "steady_max_ms": 312.0}}},
        {"ts": now - 900, "devices": {"iMac-Rozalia": silent}},
        {"ts": now - 60, "devices": {"iMac-Rozalia": silent}},
    ])
    monkeypatch.setattr(view, "router_rows", lambda: [])
    monkeypatch.setattr(view, "containment_pause", lambda a, b: None)
    line = view.devices_line(now=now)
    assert "silent since" in line and "15 min" in line, line
    row_text = "  DEVICE PING   " + line + "   (named household devices, read-only pings)"
    assert len(row_text) > view.PANE_COLS
    fitted = view._fit_pane([row_text], max_rows=10, max_cols=view.PANE_COLS)
    assert "silent since" in fitted[0] and "15 min" in fitted[0], fitted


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
    assert "iMac-Rozalia 172 ms burst avg, 1 ms spaced avg" in line
    assert "ms burst avg, steady pass" not in line  # the spaced pass answered: never named UNKNOWN

def test_spaced_loss_is_named_when_it_differs_from_burst_loss(monkeypatch, tmp_path):
    """Live 2026-12-13: the burst lost 0% while the spaced pass lost 7%; a bare
    "0% loss" hid the drops. Both passes are named when their losses differ."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {
            "ok": True, "avg_ms": 38.5, "loss_pct": 0.0,
            "neigh": "REACHABLE", "wifi": "ASSOCIATED",
            "steady_loss_pct": 6.98, "steady_avg_ms": 26.2, "steady_max_ms": 424.0,
        }}},
    ])
    line = view.devices_line(now=now)
    assert "0% loss burst, 7% loss spaced out" in line
    assert ", 0% loss;" not in line  # the bare burst-only form would hide the spaced drops

def test_equal_nonzero_loss_names_both_passes(monkeypatch, tmp_path):
    """Equal non-zero losses across both passes: a bare "N% loss" hides which pass
    dropped replies, so both passes are named. Only equal 0%/0% stays short."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {
            "ok": True, "avg_ms": 38.5, "loss_pct": 20.0,
            "neigh": "REACHABLE", "wifi": "ASSOCIATED",
            "steady_loss_pct": 20.0, "steady_avg_ms": 26.2, "steady_max_ms": 424.0,
        }}},
    ])
    line = view.devices_line(now=now)
    assert "20% loss burst, 20% loss spaced out" in line
    assert ", 20% loss;" not in line  # the bare form would hide which pass dropped replies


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

def test_burst_silence_with_spaced_reply_is_answered_badly_not_silent(monkeypatch, tmp_path):
    """Live 2026-12-15 02:46Z: iPad-Rozalia's burst got no reply (100% loss) while its
    spaced pass answered at 74% loss. The detector called it "no reply, still on
    Wi-Fi" and "last answered" an earlier run, contradicting the row's own figures."""
    now = 10_000.0
    dev = {"ok": False, "why": "no reply", "loss_pct": 100.0, "neigh": "REACHABLE",
           "wifi": "ASSOCIATED", "steady_loss_pct": 74.4681, "steady_avg_ms": 40.124,
           "steady_max_ms": 313.514}
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 300, "devices": {"iPad-Rozalia": dict(dev, ok=True, avg_ms=63.6,
                                                           loss_pct=20.0)}},
        {"ts": now - 60, "devices": {"iPad-Rozalia": dev}},
    ])
    line = view.devices_line(now=now)
    assert "burst pass got no reply, spaced pass answered (74% loss spaced out)" in line
    assert "still on Wi-Fi" in line
    assert "associated but silent" not in line
    assert "not answering since" not in line
    assert "silent in" not in line  # one answered run is not a silent run
    rows = view.nb.read_device_ping_rows(view.DEVICES_LOG)
    code, message = care.devices_state(rows, now)
    assert code == 3  # still UNKNOWN: the burst failed, honestly named
    assert "last answered" in message  # the spaced reply in the newest run counts
    assert "burst pass got no reply, spaced pass answered" in message


def test_compacted_pane_row_keeps_spaced_reply_not_silent():
    """Live 2026-12-15 10:02Z: the full line said spaced pass answered (54% loss)
    but the 192-col compact row said "iPad-Rozalia no reply", contradicting it."""
    row = ("  DEVICE PING   UNKNOWN: iPad-Rozalia burst pass got no reply, "
           "spaced pass answered (54% loss spaced out), still on Wi-Fi; "
           "Redmi-10 51 ms burst avg, 104 ms spaced avg, 0% loss; "
           "android-c8555260fe2d8f99 58 ms burst avg, 51 ms spaced avg, 0% loss; "
           "iMac-Rozalia 68 ms burst avg, 22 ms spaced avg, 0% loss; read 2 min ago")
    fitted = view._fit_pane(["  HOME INTERNET: OK", row], max_rows=5, max_cols=192)
    line = next(r for r in fitted if r.startswith("  DEVICE PING"))
    assert "burst dead, spaced 54% loss" in line, line
    assert "no reply" not in line and "silent" not in line, line
    for name in ("Redmi-10", "android-c8555260fe2d8f99", "iMac-Rozalia"):
        assert name in line, line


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
    assert "21 ms spaced avg" in line


def test_spaced_trend_counts_a_missing_pass_as_missing(monkeypatch, tmp_path):
    """A row whose spaced pass did not answer is a reading we do not have, not a fast number."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, spaced_rows(now, 5, [19.9, None, 20.7, None, 21.2]))
    line = view.devices_line(now=now)
    assert "spaced trend " in line
    assert "3 of the last 5 readings" in line


def test_spaced_trend_breaks_across_a_producer_gap(monkeypatch, tmp_path):
    """A quiet host leaves a gap longer than the run interval; that is a new series, so the older
    readings are left out rather than drawn as one calm trend. The kept series must be the NEW one:
    both runs lie inside the hour horizon, so returning the old run still reads "3 of the last 3"
    and the old max (review of f37dd8f4, 2026-12-08)."""
    now = 10_000.0
    old = spaced_rows(now - 2000.0, 3, [19.9, 20.0, 20.1])
    fresh = spaced_rows(now, 3, [110.0, 120.0, 115.0])
    point_at(monkeypatch, tmp_path, old + fresh)
    line = view.devices_line(now=now)
    assert "3 of the last 3 readings" in line
    assert "max 120 ms" in line
    assert "max 20 ms" not in line


def test_spaced_trend_is_absent_for_a_device_without_the_pass(monkeypatch, tmp_path):
    now = 10_000.0
    point_at(monkeypatch, tmp_path, spaced_rows(now, 5, [None] * 5))
    line = view.devices_line(now=now)
    assert "spaced trend" not in line
    assert "steady pass no steady pass (UNKNOWN)" in line
def test_day_trend_answers_was_it_worse_than_usual(monkeypatch, tmp_path):
    """With enough day-scale data, the line shows a day trend comparing recent to typical."""
    now = 10_000_000.0
    # 25 spaced readings spread across the day, ending at now, so the newest row is fresh.
    values = []
    for i in range(25):
        ts = now - (24 - i) * 3600  # 1 hour apart, last one at now
        v = 20.0 if i < 19 else 10.0     # first 19 at 20ms, last 6 at 10ms
        values.append({"ts": ts,
             "devices": {"iMac-Rozalia": {
                 "ok": True, "avg_ms": 59.0, "loss_pct": 0.0, "neigh": "REACHABLE",
                 "wifi": "ASSOCIATED",
                 "steady_loss_pct": 0.0, "steady_avg_ms": v, "steady_max_ms": v * 2.0}}})
    point_at(monkeypatch, tmp_path, values)
    line = view.devices_line(now=now)
    assert "day trend" in line
    assert "about usual" in line or "slower than usual" in line or "much slower than usual" in line


def test_day_trend_is_not_drawn_from_too_few_readings(monkeypatch, tmp_path):
    """Below DEVICE_DAY_TREND_MIN_SAMPLES no day trend is drawn."""
    now = 10_000_000.0
    # Only 10 readings over 24h, ending at now - below the minimum of 20
    values = []
    for i in range(10):
        ts = now - (9 - i) * 2 * 3600  # 2 hours apart, last one at now
        values.append({"ts": ts,
             "devices": {"iMac-Rozalia": {
                 "ok": True, "avg_ms": 59.0, "loss_pct": 0.0, "neigh": "REACHABLE",
                 "wifi": "ASSOCIATED",
                 "steady_loss_pct": 0.0, "steady_avg_ms": 20.0, "steady_max_ms": 40.0}}})
    point_at(monkeypatch, tmp_path, values)
    line = view.devices_line(now=now)
    assert "day trend" not in line
    # But the newest number should still appear
    assert "20 ms spaced avg" in line


def test_day_trend_counts_missing_pass_as_missing(monkeypatch, tmp_path):
    """A row whose spaced pass did not answer counts as missing, not as a fast number."""
    now = 10_000_000.0
    # 25 rows over the day ending at now, but 10 have no steady pass - only 15 answered, below minimum
    vals = [None, 20.0, None, 21.0, None, 22.0, None, 23.0, None, 24.0,
            None, 10.0, None, 11.0, None, 12.0, 13.0, 14.0, 15.0, 16.0,
            17.0, 18.0, 19.0, 20.0, 21.0]
    values = []
    for i, v in enumerate(vals):
        ts = now - (24 - i) * 3600
        d = {"ok": True, "avg_ms": 59.0, "loss_pct": 0.0, "neigh": "REACHABLE", "wifi": "ASSOCIATED"}
        if v is not None:
            d.update({"steady_loss_pct": 0.0, "steady_avg_ms": v, "steady_max_ms": v * 2.0})
        values.append({"ts": ts, "devices": {"iMac-Rozalia": d}})
    point_at(monkeypatch, tmp_path, values)
    line = view.devices_line(now=now)
    assert "day trend" not in line  # only 15 answered, below 20 minimum


def test_day_trend_does_not_break_across_gap(monkeypatch, tmp_path):
    """A producer gap longer than the run interval does NOT break the day trend series."""
    now = 10_000_000.0
    values = []
    # Early readings: 12 readings, 1 hour apart, from 24h ago to 13h ago
    for i in range(12):
        ts = now - (24 - i) * 3600
        values.append({"ts": ts,
             "devices": {"iMac-Rozalia": {
                 "ok": True, "avg_ms": 59.0, "loss_pct": 0.0, "neigh": "REACHABLE",
                 "wifi": "ASSOCIATED",
                 "steady_loss_pct": 0.0, "steady_avg_ms": 20.0, "steady_max_ms": 40.0}}})
    # Gap of 8 hours (longer than the 15min run interval); late readings end at now
    for i in range(13):
        ts = now - (12 - i) * 3600  # from 12h ago to now, 1 hour apart
        values.append({"ts": ts,
             "devices": {"iMac-Rozalia": {
                 "ok": True, "avg_ms": 59.0, "loss_pct": 0.0, "neigh": "REACHABLE",
                 "wifi": "ASSOCIATED",
                 "steady_loss_pct": 0.0, "steady_avg_ms": 10.0, "steady_max_ms": 20.0}}})
    point_at(monkeypatch, tmp_path, values)
    line = view.devices_line(now=now)
    assert "day trend" in line
    # The day series spans all 25 readings, not just the 13 after the gap
    assert "24 h" in line


def test_day_trend_excludes_recent_from_baseline(monkeypatch, tmp_path):
    """Recent readings are excluded from baseline so a spike doesn't inflate it."""
    now = 10_000_000.0
    values = []
    # Baseline: 19 readings at 20ms, 1h apart, from 24h ago to 6h ago
    for i in range(19):
        ts = now - (24 - i) * 3600
        values.append({"ts": ts,
             "devices": {"iMac-Rozalia": {
                 "ok": True, "avg_ms": 59.0, "loss_pct": 0.0, "neigh": "REACHABLE",
                 "wifi": "ASSOCIATED",
                 "steady_loss_pct": 0.0, "steady_avg_ms": 20.0, "steady_max_ms": 40.0}}})
    # Recent spike: 6 readings at 100ms, 1h apart, ending at now
    for i in range(6):
        ts = now - (5 - i) * 3600
        values.append({"ts": ts,
             "devices": {"iMac-Rozalia": {
                 "ok": True, "avg_ms": 59.0, "loss_pct": 0.0, "neigh": "REACHABLE",
                 "wifi": "ASSOCIATED",
                 "steady_loss_pct": 0.0, "steady_avg_ms": 100.0, "steady_max_ms": 200.0}}})
    point_at(monkeypatch, tmp_path, values)
    line = view.devices_line(now=now)
    # Baseline median should be ~20ms, not inflated by the 100ms spike
    assert "typical 20 ms" in line
    # Recent median should be ~100ms
    assert "recent 100 ms" in line
    # Should say "much slower than usual" (ratio 5:1 > 2)
    assert "much slower than usual" in line


def test_lossy_device_names_its_band_and_signal_and_compact_keeps_band():
    """Live 2026-12-15 11:00Z: iPad-Rozalia lost 85% of burst echoes at -24 dBm on 2.4 GHz while
    the other devices lost nothing. A loss figure without the band cannot say whether the device's
    own Wi-Fi or the shared 2.4 GHz radio is the story, so a lossy device carries its router place,
    and the 192-col compact tier keeps the band when it drops the wordier figures."""
    row = ("  DEVICE PING   iPad-Rozalia 42 ms burst avg, 59 ms spaced avg, "
           "0% loss burst, 42% loss spaced out (2.4 GHz -24 dBm from router); "
           "iMac-Rozalia 9 ms burst avg, 19 ms spaced avg, 0% loss; read 0 min ago")
    fitted = view._fit_pane(["  HOME INTERNET: OK", row], max_rows=5, max_cols=192)
    line = next(r for r in fitted if r.startswith("  DEVICE PING"))
    assert "2.4GHz-24dBm" in line, line
    assert "0% burst/42% spaced loss" in line, line



def test_lossy_device_carries_its_day_median_and_healthy_ones_do_not(monkeypatch, tmp_path):
    """Live 2026-12-15 18:41Z: iPad-Rozalia lost 75-85% of echoes at -29 dBm (strong signal, so
    not distance) and the window showed only the latest passes, so a reader could not tell a
    moment from a day-long condition. The head clause carries the 24 h median spaced loss; a
    healthy device gets no such token, keeping its clause short."""
    now = 1_000_000.0
    rows = []
    for i in range(24):
        ts = now - (24 - i) * 900
        rows.append({"ts": ts, "devices": {
            "iPad-Rozalia": {"ok": True, "avg_ms": 60.0, "loss_pct": 80.0,
                             "neigh": "REACHABLE", "wifi": "ASSOCIATED",
                             "steady_loss_pct": 70.0, "steady_avg_ms": 50.0,
                             "steady_max_ms": 90.0, "radio": "2.4 GHz -29 dBm"},
            "iMac-Rozalia": {"ok": True, "avg_ms": 9.0, "loss_pct": 0.0,
                             "neigh": "REACHABLE", "wifi": "ASSOCIATED",
                             "steady_loss_pct": 0.0, "steady_avg_ms": 8.0,
                             "steady_max_ms": 12.0}}})
    point_at(monkeypatch, tmp_path, rows)
    line = view.devices_line(now=now)
    assert "iPad-Rozalia" in line and "70% median spaced loss" in line, line
    assert "iMac-Rozalia" in line and "iMac-Rozalia 0% median" not in line, line

def test_compacted_pane_row_says_left_wifi_not_just_not_answering():
    """Live 2026-12-15 16:28Z: Redmi-10 was off the Wi-Fi (the router did not list it) and the
    192-col compact row said only "not answering", which reads as a fault on our side; an
    associated-but-silent device is a different story and must keep its own words."""
    row = ("  DEVICE PING   UNKNOWN: Redmi-10 off the Wi-Fi (not listed by the router) and "
           "not answering the LAN, not answering since 16:07Z (22 min); "
           "iMac-Rozalia not answering the LAN (no ARP answer), still on Wi-Fi, "
           "not answering since 15:02Z (1.4 h); read 1 min ago")
    fitted = view._fit_pane(["  HOME INTERNET: OK", row], max_rows=5, max_cols=192)
    line = next(r for r in fitted if r.startswith("  DEVICE PING"))
    assert "Redmi-10 left Wi-Fi" in line, line
    assert "iMac-Rozalia not answering" in line, line
    # Live 2026-12-19 12:33Z at 192 columns: the compact row said "iPad-Rozalia left
    # Wi-Fi" with no start time even though the full clause carried "since 12:12Z",
    # so a reader could not tell a device that just dropped off from one gone a day.
    assert "Redmi-10 left Wi-Fi since 16:07Z" in line, line
    assert "iMac-Rozalia not answering since 15:02Z" in line, line
    # A 100-column pane cannot keep both timestamps: it falls back to the same words
    # without them, not to the bare "silent" tiers that hide that the device left.
    narrow = view._device_ping_one_row(row, 100)
    assert "left Wi-Fi" in narrow and "not answering" in narrow, narrow
    assert "since" not in narrow, narrow


def test_lossy_device_without_a_router_read_says_band_unknown(monkeypatch, tmp_path):
    """A missing router read is not evidence of a good radio: the clause says UNKNOWN, never nothing."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {
            "ok": True, "avg_ms": 38.5, "loss_pct": 0.0,
            "neigh": "REACHABLE", "wifi": "ASSOCIATED",
            "steady_loss_pct": 6.98, "steady_avg_ms": 26.2, "steady_max_ms": 424.0,
        }}},
    ])
    line = view.devices_line(now=now)
    assert "band UNKNOWN: no fresh router read" in line, line


def test_healthy_device_does_not_carry_a_band_clause(monkeypatch, tmp_path):
    """The band rides only a lossy device: a healthy clause must stay short enough to keep all four names."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {"iMac-Rozalia": {
            "ok": True, "avg_ms": 38.5, "loss_pct": 0.0,
            "neigh": "REACHABLE", "wifi": "ASSOCIATED",
            "steady_loss_pct": 0.0, "steady_avg_ms": 26.2, "steady_max_ms": 424.0,
            "radio": "2.4 GHz -24 dBm",
        }}},
    ])
    line = view.devices_line(now=now)
    assert "from router" not in line and "band UNKNOWN" not in line, line


def _peer_rows(now, own_loss=80.0, peer_loss=0.0, peer_band="2.4 GHz -10 dBm", runs=24):
    rows = []
    for i in range(runs):
        rows.append({"ts": now - (runs - i) * 300, "devices": {
            "iPad-Rozalia": {"ok": True, "avg_ms": 60.0, "loss_pct": own_loss,
                             "neigh": "REACHABLE", "wifi": "ASSOCIATED",
                             "steady_loss_pct": own_loss, "steady_avg_ms": 50.0,
                             "steady_max_ms": 90.0, "radio": "2.4 GHz -30 dBm"},
            "android-c8555260fe2d8f99": {"ok": True, "avg_ms": 60.0, "loss_pct": peer_loss,
                                         "neigh": "REACHABLE", "wifi": "ASSOCIATED",
                                         "steady_loss_pct": peer_loss, "steady_avg_ms": 40.0,
                                         "steady_max_ms": 80.0, "radio": peer_band},
        }})
    return rows


def test_lossy_device_with_clean_same_band_peers_names_the_device_not_the_band(monkeypatch, tmp_path):
    """Live 2026-12-19: iPad-Rozalia lost 45-85% on 2.4 GHz at -30 dBm while the other
    2.4 GHz clients answered 0% in all 546 lossy runs. The head clause says whose link
    the loss is, so a reader does not read a strong-signal loss as a shared-band moment."""
    now = 1_000_000.0
    point_at(monkeypatch, tmp_path, _peer_rows(now))
    line = view.devices_line(now=now)
    assert "same-band peers clean in the same runs" in line, line
    assert "the device, not the band" in line, line


def test_a_losing_peer_stops_the_device_not_band_claim(monkeypatch, tmp_path):
    """One same-band peer losing >= 30% in any run is a band-wide moment signal:
    the phrase must not appear, because the evidence does not single out the device."""
    now = 1_000_000.0
    point_at(monkeypatch, tmp_path, _peer_rows(now, peer_loss=35.0))
    line = view.devices_line(now=now)
    assert "same-band peers" not in line, line


def test_too_few_lossy_runs_draws_no_peer_phrase(monkeypatch, tmp_path):
    """Fewer than 20 lossy runs in the last day is not enough evidence for the claim."""
    now = 1_000_000.0
    point_at(monkeypatch, tmp_path, _peer_rows(now, runs=5))
    line = view.devices_line(now=now)
    assert "same-band peers" not in line, line


def test_compact_tier_keeps_the_peer_evidence_at_192_columns():
    """Live 2026-12-19: at 192 columns the compact DEVICE PING tier kept the loss
    pair, band and 24 h median but dropped the peer clause, so the one sentence
    that says whose link the loss is never reached a reader. The peer variant of
    each compact tier now precedes its peerless twin and shortens the clause to
    "peers clean"."""
    row = ("  DEVICE PING   iPad-Rozalia 42 ms burst avg, 59 ms spaced avg, "
           "0% loss burst, 42% loss spaced out (2.4 GHz -24 dBm from router), "
           "30% median spaced loss over 24 h, same-band peers clean in the same runs "
           "(120 reads, worst 2.0%): the device, not the band; "
           "iMac-Rozalia 9 ms burst avg, 19 ms spaced avg, 0% loss; read 0 min ago")
    fitted = view._fit_pane(["  HOME INTERNET: OK", row], max_rows=5, max_cols=192)
    line = next(r for r in fitted if r.startswith("  DEVICE PING"))
    assert "peers clean" in line, line
    assert "same-band peers clean in the same runs" not in line, line


def test_compact_tier_never_invents_a_peer_claim():
    """A row without peer evidence gets no "peers clean" word in any tier: the
    short form is rebuilt only from the full clause, never from a tier's own
    guess."""
    row = ("  DEVICE PING   iPad-Rozalia 42 ms burst avg, 59 ms spaced avg, "
           "0% loss burst, 42% loss spaced out (2.4 GHz -24 dBm from router), "
           "30% median spaced loss over 24 h; "
           "iMac-Rozalia 9 ms burst avg, 19 ms spaced avg, 0% loss; read 0 min ago")
    for cols in (192, 140, 120, 100, 90):
        line = view._device_ping_one_row("  DEVICE PING   " + row[len("  DEVICE PING   "):], cols)
        assert "peers clean" not in line, (cols, line)


def test_a_silence_from_yesterday_is_dated_not_read_as_today(monkeypatch, tmp_path):
    """Live 2026-12-20 07:12Z: iPad-Rozalia left Wi-Fi at 12:12Z the day before, but the
    row said "since 12:12Z", which a reader could take for today's noon or any day's.
    A start on an earlier UTC day carries month-day; one today keeps HH:MMZ."""
    now = 88_260.0  # 1970-01-02 00:31:00Z
    rows = [{"ts": 82_800.0 + 600 * i, "devices": {
        "iPad-Rozalia": {"ok": False, "why": "timeout", "wifi": "ABSENT"}}}
        for i in range(10)]  # 23:00Z Jan 1 to 00:30Z Jan 2, 10 min gaps < DEVICE_GAP_S
    point_at(monkeypatch, tmp_path, rows)
    line = view.devices_line(now=now)
    assert "iPad-Rozalia no reply (timeout), not answering since 01-01 23:00Z" in line, line
    assert "still running since 01-01 23:00Z" in line, line
    assert "since 23:00Z" not in line, line
    # Same day still prints just the clock.
    assert view.nb.since_clock(82_800.0, 88_260.0) == "01-01 23:00Z"
    assert view.nb.since_clock(87_000.0, 88_260.0) == "00:10Z"


def test_compact_row_keeps_a_dated_since_stamp():
    """The 192-column tier carries the start time when it fits; a dated start must
    survive it instead of falling back to "left Wi-Fi" with no time."""
    row = ("  DEVICE PING   UNKNOWN: iPad-Rozalia off the Wi-Fi (not listed by the router) "
           "and not answering the LAN, not answering since 12-19 12:12Z (18.8 h); "
           "Redmi-10 2 ms burst avg, 4 ms spaced avg, 0% loss; read 1 min ago")
    line = view._device_ping_one_row(row, 192)
    assert "iPad-Rozalia left Wi-Fi since 12-19 12:12Z" in line, line


def test_80_column_row_names_both_problem_devices_not_just_the_first():
    """Live 2026-12-22 00:50Z at 80 columns: iMac-Rozalia asleep and android off the
    Wi-Fi made the line UNKNOWN, but the n=1 full prefix won and hid android's
    "left Wi-Fi" behind the cut. More named problem devices must beat fuller
    words for one; the problem-only tier shortens names to their first part so
    the lossy iPad and the read age both survive at 80 columns."""
    row = ("  DEVICE PING   UNKNOWN: iMac-Rozalia not answering the LAN (no ARP answer), "
           "still on Wi-Fi (associated since 12-21 23:31Z, 1.3 h; counters unchanged, "
           "sleep or dead link); android-c8555260fe2d8f99 off the Wi-Fi (not listed by "
           "the router) and not answering the LAN, not answering since 00:08Z (43 min); "
           "Redmi-10 196 ms burst avg, 148 ms spaced avg, 0% loss; "
           "iPad-Rozalia 78 ms burst avg, 109 ms spaced avg, 80% loss burst, "
           "92% loss spaced out; read 2 min ago")
    line = view._device_ping_one_row(row, 80)
    assert len(line) <= 80, line
    assert "iMac" in line and "android" in line, line
    assert "left Wi-Fi" in line, line
    assert "iPad" in line and "80/92% loss" in line, line
    assert "2 min ago" in line, line


def test_80_column_row_keeps_read_age_with_three_problem_devices():
    """Live 2026-12-26 14:47Z at 80 columns: android off Wi-Fi, iMac silent and the
    lossy iPad filled the kept-problem tier, which dropped the read-age tail and
    left the pane undated. Shortening the names to their first part keeps all
    three devices, their loss pair and the read age."""
    row = ("  DEVICE PING   UNKNOWN: android-c8555260fe2d8f99 off the Wi-Fi "
           "(not listed by the router) and not answering the LAN, not answering "
           "since 02:52Z (11.9 h); iMac-Rozalia not answering the LAN (no ARP "
           "answer), still on Wi-Fi (associated but silent since 14:32Z, 15 min; "
           "sleep or dead link unknown); iPad-Rozalia 117 ms burst avg, 12 ms "
           "spaced avg, 85% loss burst, 90% loss spaced out (2.4 GHz -29 dBm "
           "from router), 74% median spaced loss over 24 h; Redmi-10 70 ms burst "
           "avg, 129 ms spaced avg, 0% loss; read 2 min ago")
    line = view._device_ping_one_row(row, 80)
    assert len(line) <= 80, line
    assert "android left Wi-Fi" in line and "iMac silent" in line, line
    assert "iPad 85/90% loss" in line, line
    assert "2 min ago" in line, line


def test_80_column_row_keeps_the_lossy_device_before_healthy_ones(monkeypatch, tmp_path):
    """Live 2026-12-22 10:21Z at 80 columns: android left the Wi-Fi and iPad-Rozalia
    dropped 85% burst / 75% spaced, yet the prefix cut kept android and healthy
    Redmi-10 and hid the lossy iPad entirely. A lossy device must precede a healthy
    one in the row so the narrow pane still names it with its loss."""
    now = 10_000.0
    point_at(monkeypatch, tmp_path, [
        {"ts": now - 60, "devices": {
            "Redmi-10": {"ok": True, "avg_ms": 221.0, "loss_pct": 0.0,
                         "steady_loss_pct": 0.0, "steady_avg_ms": 129.0,
                         "neigh": "REACHABLE", "wifi": "ASSOCIATED"},
            "android-c8555260fe2d8f99": {"ok": False, "why": "no reply", "loss_pct": 100.0,
                                         "neigh": "INCOMPLETE", "wifi": "ABSENT"},
            "iMac-Rozalia": {"ok": True, "avg_ms": 93.0, "loss_pct": 0.0,
                             "steady_loss_pct": 0.0, "steady_avg_ms": 22.0,
                             "neigh": "REACHABLE", "wifi": "ASSOCIATED"},
            "iPad-Rozalia": {"ok": True, "avg_ms": 7.0, "loss_pct": 85.0,
                             "steady_loss_pct": 75.0, "steady_avg_ms": 85.0,
                             "neigh": "REACHABLE", "wifi": "ASSOCIATED",
                             "radio": "2.4 GHz -33 dBm"},
        }},
    ])
    monkeypatch.setattr(view, "router_rows", lambda: [])
    monkeypatch.setattr(view, "containment_pause", lambda a, b: None)
    line = view.devices_line(now=now)
    row = "  DEVICE PING   " + line + "   (named household devices, read-only pings)"
    fitted = view._device_ping_one_row(row, 80)
    assert len(fitted) <= 80, fitted
    assert "android" in fitted and "left Wi-Fi" in fitted, fitted
    assert "iPad" in fitted and "85/75% loss" in fitted, fitted
    assert "read 1 min ago" in fitted, fitted


def _ipad_history_rows(now, losses):
    """Spaced iPad readings ending at `now` with the given steady losses (newest last).

    Three-minute spacing keeps one unbroken producer series, as live rows are."""
    step = 180
    rows = []
    for i, loss in enumerate(losses):
        ts = now - (len(losses) - 1 - i) * step
        rows.append({"ts": ts, "devices": {
            "iPad-Rozalia": {"ok": True, "avg_ms": 30.0, "loss_pct": loss,
                             "steady_loss_pct": loss, "steady_avg_ms": 40.0,
                             "neigh": "REACHABLE", "wifi": "ASSOCIATED",
                             "radio": "2.4 GHz -30 dBm"},
        }})
    rows[-1]["devices"]["Redmi-10"] = {
        "ok": True, "avg_ms": 100.0, "loss_pct": 0.0,
        "steady_loss_pct": 0.0, "steady_avg_ms": 80.0,
        "neigh": "REACHABLE", "wifi": "ASSOCIATED", "radio": "5 GHz -30 dBm"}
    return rows


def test_clean_pass_keeps_the_day_loss_median_in_the_narrow_row(monkeypatch, tmp_path):
    """Live 2026-12-27: the iPad alternated 70% and 0% spaced passes; on a clean pass
    the 80-col DEVICE PING row dropped the 24 h median and read as recovery. Sixteen
    of the last day's passes were 70% loss, the newest clean: the sustained condition
    must still name the device."""
    now = 100_000.0
    losses = [70.0] * 17 + [0.0] * 7  # newest is clean; last 12 hold only 5 lossy (< 6)
    point_at(monkeypatch, tmp_path, _ipad_history_rows(now, losses))
    monkeypatch.setattr(view, "router_rows", lambda: [])
    monkeypatch.setattr(view, "containment_pause", lambda a, b: None)
    line = view.devices_line(now=now)
    assert "70% median spaced loss over" in line, line
    row = "  DEVICE PING   " + line + "   (named household devices, read-only pings)"
    fitted = view._device_ping_one_row(row, 80)
    assert len(fitted) <= 80, fitted
    assert "iPad" in fitted and "70% loss/24h" in fitted, fitted


def test_intermittent_loss_names_the_device_on_a_clean_pass(monkeypatch, tmp_path):
    """Six of the last twelve spaced reads at 70% loss while the newest pass is clean:
    the day median stays 0, so only the intermittent clause keeps the pane from
    reading the clean pass as recovery."""
    now = 100_000.0
    losses = [0.0] * 12 + [70.0, 0.0, 70.0, 0.0, 70.0, 0.0, 70.0, 0.0, 70.0, 0.0, 70.0, 0.0]
    point_at(monkeypatch, tmp_path, _ipad_history_rows(now, losses))
    monkeypatch.setattr(view, "router_rows", lambda: [])
    monkeypatch.setattr(view, "containment_pause", lambda a, b: None)
    line = view.devices_line(now=now)
    assert "lossy in 6 of the last 12 spaced reads" in line, line
    row = "  DEVICE PING   " + line + "   (named household devices, read-only pings)"
    fitted = view._device_ping_one_row(row, 80)
    assert len(fitted) <= 80, fitted
    assert "iPad" in fitted and "lossy 6/12" in fitted, fitted


def test_short_tier_keeps_left_wifi_apart_from_silent():
    """Live 2026-12-22 07:17Z at 100-120 columns: the short tier said
    "android-… silent" although the phone had left the Wi-Fi entirely. A
    household can wake a silent device; a gone one is off the network, so the
    short word must not flatten the two."""
    row = ("  DEVICE PING   UNKNOWN: iMac-Rozalia not answering the LAN (no ARP answer), "
           "still on Wi-Fi (associated since 12-21 23:31Z, 1.3 h); "
           "android-c8555260fe2d8f99 off the Wi-Fi (not listed by the router) and not "
           "answering the LAN, not answering since 00:08Z (43 min); "
           "Redmi-10 196 ms burst avg, 148 ms spaced avg, 0% loss; "
           "iPad-Rozalia 78 ms burst avg, 109 ms spaced avg, 80% loss burst, "
           "92% loss spaced out; read 2 min ago")
    for cols in (100, 120):
        line = view._device_ping_one_row(row, cols)
        assert len(line) <= cols, (cols, line)
        assert "android" in line and "left Wi-Fi" in line, (cols, line)

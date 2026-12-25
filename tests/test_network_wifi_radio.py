"""Wi-Fi channel and noise: decoded from read-only iwinfo lines, UNKNOWN/STALE in the window."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


boundary = load(REPO / "tools" / "network_boundary.py", "network_boundary_wifi_radio_under_test")
view = load(REPO / "tools" / "network_view.py", "network_view_wifi_radio_under_test")

INFO_24 = ["  Mode: Master  Channel: 13 (2.472 GHz) HT Mode: HE20",
           "  Signal: -25 dBm  Noise: -56 dBm"]
INFO_5 = ["  Mode: Master  Channel: 40 (5.200 GHz) HT Mode: HE80",
          "  Signal: -31 dBm  Noise: -56 dBm"]


def test_decode_channel_frequency_and_noise():
    assert boundary.decode_wifi_radio(INFO_24) == {
        "channel": 13, "freq_ghz": 2.472, "noise_dbm": -56, "width_mhz": 20}


def test_missing_fields_stay_unknown():
    assert boundary.decode_wifi_radio([]) is None
    assert boundary.decode_wifi_radio(["  Mode: Master  Channel: unknown"]) is None
    info = boundary.decode_wifi_radio(["  Mode: Master  Channel: 13 (2.472 GHz)"])
    assert info == {"channel": 13, "freq_ghz": 2.472, "noise_dbm": None, "width_mhz": None}


def test_router_row_carries_both_radios_without_changing_clients():
    stdout = "\n".join([
        "UPTIME 958323.10",
        "RADIO ra0", *INFO_24,
        "AA:BB:CC:00:00:01  -29 dBm / unknown (SNR -29)  0 ms ago",
        "\tRX: 39.0 MBit/s, MCS 4",
        "RADIO rax0", *INFO_5,
        "78:8A:86:FC:48:16  -32 dBm / unknown (SNR -32)  0 ms ago",
        "LEASES", "WAN", '{"up": true, "l3_device": "eth0"}', "LINKS",
    ])
    body = boundary.decode_router_output(stdout, {"ra0": "2.4", "rax0": "5"}, lambda mac: "x")
    assert body["radios"] == [
        {"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -56, "width_mhz": 20, "stats": None},
        {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -56, "width_mhz": 80, "stats": None},
    ]
    assert len(body["clients"]) == 2 and body["clients"][0]["rx"] == 39.0


def test_router_row_keeps_a_radio_that_returned_nothing():
    # iwinfo printed no channel or noise for rax0 (radio down, or its iwinfo pass failing): the band
    # must stay in the row with empty fields, never vanish and leave a calm one-band row behind.
    stdout = "\n".join([
        "UPTIME 958323.10",
        "RADIO ra0", *INFO_24,
        "RADIO rax0",
        "LEASES", "WAN", "LINKS",
    ])
    body = boundary.decode_router_output(stdout, dict(boundary.RADIO_BANDS), lambda mac: "x")
    assert body["radios"] == [
        {"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -56, "width_mhz": 20, "stats": None},
        {"band": "5", "channel": None, "freq_ghz": None, "noise_dbm": None, "width_mhz": None, "stats": None},
    ]


def test_view_line_names_both_bands_with_age(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    row = {"ts": 1000.0, "ok": True, "radios": [
        {"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -56},
        {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -60},
    ]}
    log.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_radio_line(now=1060.0)
    assert "2.4 GHz ch 13 (2.472 GHz), noise -56 dBm" in line
    assert "5 GHz ch 40 (5.2 GHz), noise -60 dBm" in line
    assert "read 60 s ago" in line and "STALE" not in line


def test_view_line_is_unknown_without_radio_reading(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    log.write_text('{"ts": 1000.0, "ok": true}\n')
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    assert view.wifi_radio_line(now=1060.0).startswith("UNKNOWN")


def test_view_line_marks_old_reading_stale(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    log.write_text('{"ts": 1000.0, "ok": true, "radios": '
                   '[{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -56}]}\n')
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    assert view.wifi_radio_line(now=1000.0 + view.STALE_ROUTER_S + 60).endswith("STALE")


def test_view_line_does_not_invent_a_missing_channel(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    log.write_text('{"ts": 1000.0, "ok": true, "radios": '
                   '[{"band": "5", "channel": null, "freq_ghz": null, "noise_dbm": -56}]}\n')
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    assert "5 GHz channel UNKNOWN" in view.wifi_radio_line(now=1060.0)


def test_view_line_names_a_band_absent_from_the_newest_read(tmp_path, monkeypatch):
    # a row written before a silent radio was kept carries one band only; the line must name the gap
    log = tmp_path / "router.jsonl"
    log.write_text('{"ts": 1000.0, "ok": true, "radios": '
                   '[{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -56}]}\n')
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_radio_line(now=1060.0)
    assert "5 GHz UNKNOWN (missing from the newest read)" in line, line


def test_view_line_names_one_noise_figure_when_the_radios_report_the_same(tmp_path, monkeypatch):
    # Live 2026-12-15 21:14Z: /proc/net/wireless on the router listed ra0, ra1, rax0, rax1 and
    # apcli0 all at noise -53, and all 405 stored reads carried the same value on both bands. Two
    # inline ", noise -53 dBm" clauses read as two per-band measurements, which would let a reader
    # blame the 5 GHz band's own noise for its 84% garbled frames.
    log = tmp_path / "router.jsonl"
    row = {"ts": 1000.0, "ok": True, "radios": [
        {"band": "2.4", "channel": 4, "freq_ghz": 2.427, "noise_dbm": -53},
        {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -53},
    ]}
    log.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_radio_line(now=1060.0)
    assert line.count("noise -53 dBm") == 1, line
    assert "one figure, not per band" in line, line
    assert "2.4 GHz ch 4 (2.427 GHz)" in line and "5 GHz ch 40 (5.2 GHz)" in line, line


def test_view_line_keeps_per_band_noise_when_the_radios_differ(tmp_path, monkeypatch):
    # Radios that really measure different floors keep their own numbers: then the figure is a
    # per-band reading and must stay beside its band.
    log = tmp_path / "router.jsonl"
    row = {"ts": 1000.0, "ok": True, "radios": [
        {"band": "2.4", "channel": 4, "freq_ghz": 2.427, "noise_dbm": -58},
        {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -71},
    ]}
    log.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_radio_line(now=1060.0)
    assert "2.4 GHz ch 4 (2.427 GHz), noise -58 dBm" in line, line
    assert "5 GHz ch 40 (5.2 GHz), noise -71 dBm" in line, line
    assert "not per band" not in line, line


care_spec = importlib.util.spec_from_file_location("network_care_wifi_under_test", REPO / "checks" / "network-care.py")
care = importlib.util.module_from_spec(care_spec)
care_spec.loader.exec_module(care)

NOW = 1_800_000_000.0


def wifi_row(ts, radios=None, ok=True, crowd=True):
    stats = {"tx_ok": 5000, "tx_fail": 50, "temp_c": 60, "tx_per": 3.3}
    radios = [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55, "stats": stats},
              {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -55, "stats": stats}] \
        if radios is None else radios
    row = {"ts": ts, "ok": ok, "radios": radios}
    if crowd:
        row["channel_crowd"] = {"2.4": {"channel": 13, "others": 9}, "5": {"channel": 40, "others": 3}}
    return row


def test_detector_unknown_when_one_bands_counters_are_missing():
    radios = [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55,
               "stats": {"tx_ok": 5000, "tx_fail": 50}},
              {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -55}]
    code, message = care.wifi_state([wifi_row(NOW - 60, radios=radios)], NOW)
    assert code == 3, message
    assert "counters missing on 5 GHz" in message


def test_detector_unknown_when_the_counters_are_missing():
    no_stats = [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55},
                {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -55}]
    code, message = care.wifi_state([wifi_row(NOW - 60, radios=no_stats)], NOW)
    assert code == 3, message
    assert "counters missing" in message


def test_detector_unknown_when_a_band_vanished_from_the_read():
    # a row from before a silent radio was kept: 5 GHz is simply absent, which must not read as GREEN
    only_24 = [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55,
                "stats": {"tx_ok": 5000, "tx_fail": 50, "tx_per": 1.0}}]
    code, message = care.wifi_state([wifi_row(NOW - 60, radios=only_24)], NOW)
    assert code == 3, message
    assert "no radio reading for 5 GHz" in message


def test_detector_unknown_when_a_radio_returned_nothing():
    silent = [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55,
               "stats": {"tx_ok": 5000, "tx_fail": 50, "tx_per": 1.0}},
              {"band": "5", "channel": None, "freq_ghz": None, "noise_dbm": None, "stats": None}]
    code, message = care.wifi_state([wifi_row(NOW - 60, radios=silent)], NOW)
    assert code == 3, message
    assert "5 GHz radio returned no channel or noise" in message


def test_detector_unknown_when_the_drivers_frame_loss_is_missing():
    stats = {"tx_ok": 5000, "tx_fail": 50, "temp_c": 60}  # the driver printed no PER after its counter
    radios = [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55, "stats": stats},
              {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -55,
               "stats": dict(stats, tx_per=0.1)}]
    code, message = care.wifi_state([wifi_row(NOW - 60, radios=radios)], NOW)
    assert code == 3, message
    assert "frame-loss rate missing on 2.4 GHz" in message and "no PER" in message


def test_detector_is_green_on_a_fresh_reading():
    code, message = care.wifi_state([wifi_row(NOW - 60)], NOW)
    assert code == 0, message
    assert "2.4 GHz ch 13" in message and "5 GHz ch 40" in message


def test_detector_unknown_without_a_radio_reading():
    assert care.wifi_state([], NOW)[0] == 3
    assert care.wifi_state([wifi_row(NOW - 60, radios=[])], NOW)[0] == 3
    assert care.wifi_state([wifi_row(NOW - 60, ok=False)], NOW)[0] == 3


def test_detector_unknown_when_the_reading_is_stale():
    code, message = care.wifi_state([wifi_row(NOW - care.WIFI_MAX_AGE_S - 60)], NOW)
    assert code == 3, message


def test_detector_unknown_when_channel_or_noise_missing():
    partial = [{"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": None}]
    assert care.wifi_state([wifi_row(NOW - 60, radios=partial)], NOW)[0] == 3


def test_detector_red_on_an_impossible_noise_value():
    bad = [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": 12}]
    code, message = care.wifi_state([wifi_row(NOW - 60, radios=bad)], NOW)
    assert code == 2, message


def test_network_wifi_duty_is_registered():
    items = json.loads((REPO / "duties.json").read_text())["duties"]
    (duty,) = [d for d in items if d.get("name") == "network-wifi"]
    assert duty["resolver"] == "network" and duty["max_age"] == 900
    assert duty["unknown_codes"] == [3] and duty["red_codes"] == [2]
    assert "wifi" in duty["command"]


def test_channel_crowd_counts_same_channel_and_overlapping_aps():
    # Live survey 2026-12-25: ra0 on ch 13 HE20 saw 50 APs (ch10 2, ch11 6, ch13 23 among
    # others); rax0 on ch 48 HE80 saw 6 (ch36 2, ch44 1, ch48 3). The CRC counter counts every
    # frame heard in the radio's spectrum, so same-channel and overlapping counts are both kept.
    lines = ["ra0 13 10:2 11:6 13:23 1:4", "rax0 48 36:2 44:1 48:3"]
    assert boundary.decode_channel_crowd(lines, {"2.4": 20, "5": 80}) == {
        "2.4": {"channel": 13, "others": 23, "overlap": 31},
        "5": {"channel": 48, "others": 3, "overlap": 6},
    }


def test_remote_survey_shell_pipeline_produces_channel_histogram(tmp_path):
    # Run the exact SURVEY fragment of network_router.REMOTE against stub router commands, so
    # shell quoting around the awk program is exercised instead of inspected as source text.
    router = load(REPO / "tools" / "network_router.py", "network_router_wifi_radio_under_test")
    start = router.REMOTE.index("echo SURVEY;")
    end = router.REMOTE.index("echo LEASES;")
    fragment = router.REMOTE[start:end]

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    iwinfo = bin_dir / "iwinfo"
    iwinfo.write_text(
        "#!/bin/sh\n"
        'case "$1" in ra0) echo "  Mode: Master  Channel: 13 (2.472 GHz) HT Mode: HE20";; '
        'rax0) echo "  Mode: Master  Channel: 48 (5.240 GHz) HT Mode: HE80";; esac\n'
    )
    iwpriv = bin_dir / "iwpriv"
    iwpriv.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        'ra0) printf "header one\\nheader two\\n x 13\\n x 11\\n x 13\\n x 10\\n";;\n'
        'rax0) printf "header one\\nheader two\\n x 36\\n x 44\\n x 48\\n x 48\\n x 48\\n";;\n'
        'esac\n'
    )
    iwinfo.chmod(0o755)
    iwpriv.chmod(0o755)

    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")
    r = subprocess.run(["/bin/sh", "-c", fragment], capture_output=True, text=True, env=env,
                       timeout=10)
    assert r.returncode == 0, r.stderr
    lines = [line for line in r.stdout.splitlines() if line.strip() and line.strip() != "SURVEY"]
    assert boundary.decode_channel_crowd(lines, {"2.4": 20, "5": 80}) == {
        "2.4": {"channel": 13, "others": 2, "overlap": 4},
        "5": {"channel": 48, "others": 3, "overlap": 5},
    }


def test_channel_crowd_overlap_without_width_is_unknown_not_same_channel():
    expected = {"5": {"channel": 48, "others": 3, "overlap": None}}
    assert boundary.decode_channel_crowd(["rax0 48 36:2 44:1 48:3"], {"5": None}) == expected
    assert boundary.decode_channel_crowd(["rax0 48 36:2 44:1 48:3"]) == expected


def test_overlap_channels_follows_channel_width():
    assert boundary.overlap_channels("5", 48, 20) == {48}
    assert boundary.overlap_channels("5", 48, 40) == {44, 48}
    assert boundary.overlap_channels("5", 48, 80) == {36, 40, 44, 48}
    assert boundary.overlap_channels("5", 60, 80) == {52, 56, 60, 64}
    assert boundary.overlap_channels("5", 40, 160) == set(range(36, 65, 4))
    assert boundary.overlap_channels("2.4", 13, 20) == {10, 11, 12, 13}
    assert boundary.overlap_channels("2.4", 13, None) is None


def test_channel_crowd_keeps_an_unmeasured_band_unknown_not_zero():
    assert boundary.decode_channel_crowd(["rax0 40"]) == {
        "5": {"channel": 40, "others": None, "overlap": None}}
    assert boundary.decode_channel_crowd([]) is None


def test_detector_unknown_when_the_channel_survey_is_missing():
    # A dead survey must not read as "no neighbours": the count is unmeasured, so UNKNOWN.
    code, message = care.wifi_state([wifi_row(NOW - 60, crowd=False)], NOW)
    assert code == 3, message
    assert "survey" in message
    row = wifi_row(NOW - 60)
    row["channel_crowd"] = {"2.4": {"channel": 13, "others": 9}}  # 5 GHz survey yielded nothing
    code, message = care.wifi_state([row], NOW)
    assert code == 3 and "5 GHz" in message, message


def test_view_radio_line_names_the_neighbour_count(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    row = {"ts": 1000.0, "ok": True, "radios": [
        {"band": "2.4", "channel": 4, "freq_ghz": 2.427, "noise_dbm": -52},
        {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -52},
    ], "channel_crowd": {"2.4": {"channel": 4, "others": 16}, "5": {"channel": 40, "others": None}}}
    log.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_radio_line(now=1060.0)
    assert "2.4 GHz 16 APs on ch 4" in line, line
    assert "5 GHz neighbours UNKNOWN" in line, line


def test_view_radio_line_names_overlapping_aps_when_wider_than_own_channel(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    row = {"ts": 1000.0, "ok": True, "radios": [
        {"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -52, "width_mhz": 20},
        {"band": "5", "channel": 48, "freq_ghz": 5.24, "noise_dbm": -52, "width_mhz": 80},
    ], "channel_crowd": {
        "2.4": {"channel": 13, "others": 23, "overlap": 31},
        "5": {"channel": 48, "others": 3, "overlap": 6}}}
    log.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_radio_line(now=1060.0)
    assert "2.4 GHz 31 APs overlap ch 13 (23 on ch 13)" in line, line
    assert "5 GHz 6 APs overlap its 80 MHz channel (3 on ch 48)" in line, line

"""The network window's reading of probe rows: a failed or missing row must never look calm.

These are the view's tests (tools/network_view.py, tools/network_boundary.py).
The probe that writes the rows is a separate responsibility with its own
contract and its own tests (tests/test_mishe_network_probe.py).
"""
import importlib.util
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


import pytest

sys.path.insert(0, str(REPO / "tools"))
view = load(REPO / "tools" / "network_view.py", "network_view_under_test")


@pytest.fixture(autouse=True)
def isolated_site(tmp_path, monkeypatch):
    """Point the view's default site files at an empty test site, never the live one.

    The view binds SITE from MISHE_SEED_HOME at import; every test that calls draw() otherwise
    reads the live probe/router/device logs and runs journal lookups for live device silences
    (five pane-layout tests spent ~8-12 s each there, and their outcome varied with host data).
    """
    network = tmp_path / "network"
    network.mkdir()
    monkeypatch.setattr(view, "SITE", tmp_path)
    monkeypatch.setattr(view, "SITE_PATH", tmp_path)
    monkeypatch.setattr(view, "PROBE", network / "probe.jsonl")
    monkeypatch.setattr(view, "TRANSFER_RUN_FILE", network / "transfer-run.json")
    monkeypatch.setattr(view, "WINDOW_STATE", network / "window.json")
    monkeypatch.setattr(view, "_PAUSE_FILE", network / "pause-cache.json")
    monkeypatch.setattr(view, "ROUTER_LOG", network / "router.jsonl")
    monkeypatch.setattr(view, "WIFI_RATE_STEP_STATE", network / "link-rate-steps.json")
    monkeypatch.setattr(view, "EGRESS_FILES",
                        [tmp_path / "health" / f"egress-{client}.json" for client in view.EGRESS_CLIENTS])
    monkeypatch.setattr(view, "DEVICES_LOG", network / "devices.jsonl")
    monkeypatch.setattr(view, "ENDPOINT_RTT_LOG", network / "endpoint-rtt.jsonl")
    monkeypatch.setattr(view, "DIRECT_HANDSHAKE_LOG", network / "direct-handshake.jsonl")
    monkeypatch.setattr(view, "SINGBOX_LOG", tmp_path / "analysis" / "router-singbox-stream.log")
    monkeypatch.setattr(view, "SINGBOX_STATUS", tmp_path / "analysis" / "router-singbox-stream.status.json")
    # draw() would otherwise run a live 10 MB tunnel/direct speed pair on the first draw test.
    monkeypatch.setattr(view, "transfer_line",
                        lambda **kwargs: "tunnel 5.97 MB/s vs direct 19.8 MB/s")


def test_view_verdict_down_when_no_secure_site_answers():
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    row = {"at": now, "gateway": {"loss_pct": 0.0, "avg_ms": 0.4},
           "internet": {"gstatic": {"ok": False, "curl_exit": 28}, "cloudflare": {"ok": False, "curl_exit": 28}}}
    assert view.verdict(row, 0).startswith("DOWN: router answers")


def test_view_verdict_unknown_for_old_format_and_stale_rows():
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    old = {"at": now, "gateway": {"loss_pct": 0.0}, "cloudflare": {"loss_pct": 0.0}}
    assert view.verdict(old, 0).startswith("UNKNOWN")
    fresh = {"at": now, "gateway": {"loss_pct": 0.0}, "internet": {"gstatic": {"ok": True, "total_ms": 300.0}}}
    assert view.verdict(fresh, 3600).startswith("UNKNOWN")  # stale probe is never a calm network
    assert view.verdict(fresh, 0) == "OK"


def test_wifi_decode_counts_clients_per_band_and_drops_macs():
    text = ("BAND 2.472\n7C:C3:A1:A5:20:D7  -28 dBm / unknown (SNR -28)  0 ms ago\n"
            "3A:2D:71:4B:CC:FC  -80 dBm / unknown  0 ms ago\nBAND 5.200\n")
    bands = view.nb.decode_wifi(text)
    assert bands == {"2.4": [-28, -80], "5": []}
    assert "7C:C3" not in repr(bands)


def test_band_name_maps_channel_frequency_to_band():
    nb = view.nb
    assert nb.band_name("2.472") == "2.4"
    assert nb.band_name("5.200") == "5"
    assert nb.band_name("6.135") == "6"
    assert nb.band_name("junk") == "junk"


def test_window_band_labels_match_the_router_rows():
    # The window's "2.4 GHz" / "5 GHz" labels and the band field in router.jsonl must be the same
    # strings: the window reads both, and a label drift would split one band into two in the view.
    import network_router as nr
    assert view.nb.band_name("2.472") == nr.BANDS["ra0"]
    assert view.nb.band_name("5.200") == nr.BANDS["rax0"]


def test_wifi_decode_rejects_empty_listing():
    import pytest
    with pytest.raises(ValueError):
        view.nb.decode_wifi("")


def test_wifi_decode_ids_carry_the_recorded_client_id_not_the_mac():
    # The live listing is the only place a MAC appears; it is mapped through the same short hash the
    # router row stores, so the window can name a client from the recorded read.
    import network_router as nr
    mac, other = "7C:C3:A1:A5:20:D7", "3A:2D:71:4B:CC:FC"
    text = (f"BAND 2.472\n{mac}  -28 dBm / unknown (SNR -28)  0 ms ago\n"
            f"{other}  -80 dBm / unknown  0 ms ago\nBAND 5.200\n")
    bands = view.nb.decode_wifi_ids(text, nr.client_id)
    assert bands == {"2.4": [(nr.client_id(mac), -28), (nr.client_id(other), -80)], "5": []}
    assert "7C:C3" not in repr(bands)


def _wifi_read(monkeypatch, stdout):
    monkeypatch.setattr(view.subprocess, "run",
                        lambda *args, **kwargs: view.subprocess.CompletedProcess(args, 0, stdout, ""))
    monkeypatch.setitem(view._wifi, "at", 0.0)


def test_live_wifi_line_names_the_weak_device_the_recorded_read_knows(tmp_path, monkeypatch):
    import network_router as nr
    mac = "7C:C3:A1:A5:20:D7"
    _router_log(tmp_path, monkeypatch,
                {"ts": time.time(), "ok": True,
                 "clients": [{"id": nr.client_id(mac), "name": "iMac-Rozalia", "band": "2.4", "dbm": -81}]})
    _wifi_read(monkeypatch, f"BAND 2.472\n{mac}  -81 dBm / unknown (SNR -81)  0 ms ago\nBAND 5.200\n")
    text, weak = view.wifi_facts()
    assert "weak devices: iMac-Rozalia -81 dBm on 2.4 GHz" in text
    assert weak is True


def test_live_wifi_line_keeps_the_bare_dbm_when_no_recorded_name_matches(tmp_path, monkeypatch):
    _router_log(tmp_path, monkeypatch, {"ts": time.time(), "ok": True, "clients": []})
    _wifi_read(monkeypatch, "BAND 2.472\n7C:C3:A1:A5:20:D7  -81 dBm / unknown  0 ms ago\nBAND 5.200\n")
    text, weak = view.wifi_facts()
    assert "weak devices: -81 dBm on 2.4 GHz" in text
    assert weak is True


def test_live_wifi_line_names_every_weak_device_with_its_band(tmp_path, monkeypatch):
    import network_router as nr
    weak24, weak5 = "7C:C3:A1:A5:20:D7", "AA:BB:CC:DD:EE:03"
    _router_log(tmp_path, monkeypatch, {"ts": time.time(), "ok": True, "clients": [
        {"id": nr.client_id(weak24), "name": "iMac-Rozalia", "band": "2.4", "dbm": -81},
        {"id": nr.client_id(weak5), "name": "Redmi-10", "band": "5", "dbm": -78},
    ]})
    _wifi_read(monkeypatch, f"BAND 2.472\n{weak24}  -81 dBm / unknown  0 ms ago\n"
                            f"BAND 5.200\n{weak5}  -78 dBm / unknown  0 ms ago\n")
    text, weak = view.wifi_facts()
    assert "weak devices: iMac-Rozalia -81 dBm on 2.4 GHz, Redmi-10 -78 dBm on 5 GHz" in text
    assert "WEAK SIGNAL" in text and weak is True


def test_live_wifi_line_caps_weak_device_names_and_counts_the_rest(tmp_path, monkeypatch):
    import network_router as nr
    macs = [f"AA:BB:CC:DD:EE:0{n}" for n in range(4)]
    _router_log(tmp_path, monkeypatch, {"ts": time.time(), "ok": True, "clients": [
        {"id": nr.client_id(mac), "name": f"Phone-{n}", "band": "2.4", "dbm": -80 - n}
        for n, mac in enumerate(macs)
    ]})
    _wifi_read(monkeypatch, "BAND 2.472\n" + "".join(
        f"{mac}  {-80 - n} dBm / unknown  0 ms ago\n" for n, mac in enumerate(macs)) + "BAND 5.200\n")
    text, weak = view.wifi_facts()
    assert "weak devices: Phone-3 -83 dBm on 2.4 GHz, Phone-2 -82 dBm on 2.4 GHz, " \
           "Phone-1 -81 dBm on 2.4 GHz (+1 more)" in text, text
    assert weak is True


def test_live_wifi_line_keeps_single_weakest_wording_when_all_devices_are_strong(tmp_path, monkeypatch):
    _router_log(tmp_path, monkeypatch, {"ts": time.time(), "ok": True, "clients": []})
    _wifi_read(monkeypatch, "BAND 2.472\nAA:BB:CC:DD:EE:01  -35 dBm / unknown  0 ms ago\n"
                            "BAND 5.200\nAA:BB:CC:DD:EE:02  -42 dBm / unknown  0 ms ago\n")
    text, weak = view.wifi_facts()
    assert "weakest -42 dBm on 5 GHz" in text and "weak devices" not in text
    assert weak is False and "WEAK SIGNAL" not in text

def test_live_wifi_uses_recorded_listing_during_router_self_limit(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    good = {"ts": now - 300, "ok": True, "clients": [
        {"id": "client1", "name": "iMac-Rozalia", "band": "2.4", "dbm": -81}],
        "radios": [{"band": "2.4"}, {"band": "5"}],
        "router_load": {"load_1m": 2.0, "load_5m": 1.8, "mem_available_mb": 150.0}}
    skip = {"ts": now, "ok": False, "error": "skipped: router over its self-limit"}
    _router_log(tmp_path, monkeypatch, [good, skip])
    monkeypatch.setattr(view.time, "time", lambda: now)
    monkeypatch.setitem(view._wifi, "at", now - view.ROUTER_EVERY_S - 1)
    monkeypatch.setitem(view._wifi, "text", "cached live listing that must not mask the hold")
    monkeypatch.setitem(view._wifi, "held", False)

    def no_ssh(*args, **kwargs):
        raise AssertionError("the live Wi-Fi listing must not ssh during the self-limit hold")

    monkeypatch.setattr(view.subprocess, "run", no_ssh)
    line = view.wifi_line()
    assert "2.4 GHz 1" in line and "5 GHz 0" in line
    assert "iMac-Rozalia -81 dBm on 2.4 GHz" in line
    assert "live listing held while router is busy" in line
    assert "read 300 s ago" in line and "cached live listing" not in line


def test_live_wifi_hold_without_a_recorded_listing_is_unknown(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    loaded = {"ts": now - 300, "ok": True,
              "router_load": {"load_1m": 2.0, "load_5m": 1.8, "mem_available_mb": 150.0}}
    skip = {"ts": now, "ok": False, "error": "skipped: router over its self-limit"}
    _router_log(tmp_path, monkeypatch, [loaded, skip])
    monkeypatch.setattr(view.time, "time", lambda: now)

    def no_ssh(*args, **kwargs):
        raise AssertionError("the live Wi-Fi listing must not ssh during the self-limit hold")

    monkeypatch.setattr(view.subprocess, "run", no_ssh)
    assert view.wifi_line() == "UNKNOWN (router busy; no recorded Wi-Fi listing to show)"


def test_live_wifi_listing_resumes_after_router_self_limit(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    good = {"ts": now - view.network_router.COOLDOWN_S - 1, "ok": True, "clients": [],
            "router_load": {"load_1m": 2.0, "load_5m": 1.8, "mem_available_mb": 150.0}}
    _router_log(tmp_path, monkeypatch, good)
    monkeypatch.setattr(view.time, "time", lambda: now)
    calls = []

    def ssh(*args, **kwargs):
        calls.append(args)
        return view.subprocess.CompletedProcess(args, 0, "BAND 2.472\nBAND 5.200\n", "")

    monkeypatch.setattr(view.subprocess, "run", ssh)
    monkeypatch.setitem(view._wifi, "at", 0.0)
    monkeypatch.setitem(view._wifi, "held", True)
    line = view.wifi_line()
    assert len(calls) == 1
    assert "live listing held" not in line and "read 0 s ago" in line


def test_wifi_line_fits_one_pane_row_even_with_a_long_device_name(monkeypatch):
    monkeypatch.setattr(view.shutil, "get_terminal_size",
                        lambda: view.shutil.os.terminal_size((192, 42)))
    # The note beside the line grew a threshold legend once and wrapped the WI-FI row, pushing the
    # frame's title off the pane. Keep the whole row inside the pane's 172 columns.
    long_text = ("6 clients (2.4 GHz 5; 5 GHz 1), weakest A-Very-Long-Household-Device-Name "
                 "-36 dBm on 2.4 GHz; read 41 s ago")
    monkeypatch.setattr(view, "wifi_line", lambda: long_text)
    monkeypatch.setattr(view, "router_facts", lambda: "router up 14.9 days; read 1 s ago")
    line = next(l for l in view.draw().splitlines() if l.startswith("  WI-FI  "))
    assert len(line) <= 172, (len(line), line)


def test_wifi_rows_fit_the_pane_when_several_devices_are_weak(monkeypatch):
    monkeypatch.setattr(view.shutil, "get_terminal_size",
                        lambda: view.shutil.os.terminal_size((192, 42)))
    # Naming every weak client makes the listing much longer than the old single-minimum wording.
    # All of it must stay on the pane: a wrapped row pushes the frame's title and code header away.
    long_text = ("7 clients (2.4 GHz 5; 5 GHz 2), weak devices: "
                 "Phone-3 -83 dBm on 2.4 GHz, Phone-2 -82 dBm on 2.4 GHz, "
                 "Phone-1 -81 dBm on 2.4 GHz (+1 more); read 21 s ago  WEAK SIGNAL")
    monkeypatch.setattr(view, "wifi_line", lambda: long_text)
    monkeypatch.setattr(view, "router_facts", lambda: "router up 14.9 days; read 1 s ago")
    drawn = view.draw().splitlines()
    start = next(i for i, line in enumerate(drawn) if line.startswith("  WI-FI  "))
    end = next(i for i in range(start + 1, len(drawn)) if drawn[i].startswith("  WI-FI RADIO"))
    wifi_rows = drawn[start:end]
    assert all(len(row) <= 172 for row in wifi_rows), wifi_rows
    joined = " ".join(wifi_rows)
    assert "Phone-1 -81 dBm on 2.4 GHz" in joined, joined
    assert "read 21 s ago" in joined and "WEAK SIGNAL" in joined, joined


def test_live_wifi_line_names_a_band_its_listing_did_not_show(tmp_path, monkeypatch):
    # the router has one access point per band; a listing that showed only one is a gap, not "0 clients"
    _router_log(tmp_path, monkeypatch, {"ts": time.time(), "ok": True, "clients": []})
    _wifi_read(monkeypatch, "BAND 2.472\n7C:C3:A1:A5:20:D7  -81 dBm / unknown  0 ms ago\n")
    text, _weak = view.wifi_facts()
    assert "2.4 GHz 1" in text and "5 GHz UNKNOWN" in text, text


def _probe(at, down):
    internet = {"gstatic": {"ok": not down, "total_ms": None if down else 300.0},
                "cloudflare": {"ok": not down, "total_ms": None if down else 280.0}}
    return {"at": at, "gateway": {"loss_pct": 0.0, "avg_ms": 0.4}, "internet": internet, "dns_ms": 50.0}


def test_outage_episodes_list_start_and_end_and_still_down():
    data = [_probe("2026-11-10T10:00:00Z", False), _probe("2026-11-10T10:01:00Z", True),
            _probe("2026-11-10T10:02:00Z", True), _probe("2026-11-10T10:05:00Z", False),
            _probe("2026-11-10T10:06:00Z", True)]
    assert view.outage_episodes(data) == [("2026-11-10T10:01:00Z", "2026-11-10T10:05:00Z"),
                                          ("2026-11-10T10:06:00Z", None)]
    lines = view.outage_lines(data)
    assert lines[0] == "  DOWN 11-10 10:01Z to 10:05Z (4 min)"
    assert lines[1] == "  DOWN since 11-10 10:06Z, still down at the last probe"


def test_outage_episode_across_midnight_carries_both_dates():
    data = [_probe("2026-11-10T23:50:00Z", False), _probe("2026-11-10T23:58:00Z", True),
            _probe("2026-11-11T00:06:00Z", False)]
    assert view.outage_lines(data)[0] == "  DOWN 11-10 23:58Z to 11-11 00:06Z (8 min)"


def test_outage_span_names_its_dates_and_length_not_just_times():
    data = [_probe("2026-11-14T16:54:05Z", False), _probe("2026-11-18T02:02:55Z", False)]
    assert view.outage_lines(data) == [
        "  NO PROBES 11-14 16:54Z to 11-18 02:02Z (4869 min): UNKNOWN, not calm",
        "  (over the last 2 probes in 3.4 days (11-14 16:54Z to 11-18 02:02Z))"]


def test_a_probe_silence_of_under_fifteen_minutes_is_not_a_gap():
    data = [_probe("2026-11-10T10:00:00Z", False), _probe("2026-11-10T10:03:00Z", False),
            _probe("2026-11-10T10:17:00Z", False)]
    assert view.probe_gaps(data) == []


def test_probe_silence_is_named_unknown_between_two_calm_probes_and_sorted_with_outages():
    # shape of the 2026-11-24 silence (16:12 -> 17:05Z): one DOWN run, then a long silence to the next row
    data = [_probe("2026-11-10T10:00:00Z", False), _probe("2026-11-10T10:03:00Z", True),
            _probe("2026-11-10T10:06:00Z", False), _probe("2026-11-10T11:00:00Z", False)]
    lines = view.outage_lines(data)
    assert lines[0] == "  DOWN 11-10 10:03Z to 10:06Z (3 min)"
    assert lines[1] == "  NO PROBES 11-10 10:06Z to 11-10 11:00Z (54 min): UNKNOWN, not calm"


def test_outage_lines_say_none_when_all_probes_answer_and_unknown_without_rows():
    data = [_probe("2026-11-10T10:00:00Z", False), _probe("2026-11-10T10:01:00Z", False)]
    assert view.outage_lines(data)[0].startswith("  none over the last 2 probes")
    assert view.outage_lines([])[0].startswith("  UNKNOWN")


def test_outage_skips_rows_from_before_the_secure_web_check():
    old = {"at": "2026-11-10T09:00:00Z", "gateway": {"loss_pct": 0.0, "avg_ms": 0.4}}
    assert view.outage_episodes([old, _probe("2026-11-10T09:01:00Z", False)]) == []



def test_router_reboots_are_the_uptime_steps_backwards():
    rows = [{"ts": 1000.0, "ok": True, "uptime_s": 587373}, {"ts": 1300.0, "ok": True, "uptime_s": 299},
            {"ts": 1600.0, "ok": False, "error": "ssh timeout"},
            {"ts": 1900.0, "ok": True, "uptime_s": 646}]
    # (read that showed the restart, when the router was back = read - its uptime)
    assert view.router_reboots(rows) == [(1300.0, 1001.0)]


def test_an_outage_around_a_router_reboot_names_it():
    # shape of 2026-12-12 14:26Z: both secure sites time out, the router reboot is read at 14:28Z
    # (299 s uptime, so it was back about 14:24Z) and the probes answer again at 14:50Z.
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:47:00Z", True), _probe("2026-12-12T14:50:00Z", False)]
    reboot = (view.nb.utc_epoch("2026-12-12T14:28:00Z"), view.nb.utc_epoch("2026-12-12T14:24:00Z"))
    lines = view.outage_lines(data, reboots=[reboot])
    assert lines[0] == ("  DOWN 12-12 14:26Z to 14:50Z (24 min); router restarted at 12-12 14:28Z; "
                        "but a probe was still DOWN at 12-12 14:47Z, 23 min after the router was back, "
                        "so the reboot does not explain all of it"), lines


def test_an_outage_that_ends_soon_after_the_reboot_is_not_called_unexplained():
    # the router was back at 14:24Z and the probes answer again at 14:27Z: the reboot is the story
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:27:00Z", False)]
    reboot = (view.nb.utc_epoch("2026-12-12T14:28:00Z"), view.nb.utc_epoch("2026-12-12T14:24:00Z"))
    lines = view.outage_lines(data, reboots=[reboot])
    assert lines[0] == "  DOWN 12-12 14:26Z to 14:27Z (1 min); router restarted at 12-12 14:28Z", lines


def test_an_outage_without_a_reboot_inside_it_names_no_cause():
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:50:00Z", False)]
    outside = view.nb.utc_epoch("2026-12-12T12:00:00Z")
    assert "router restarted" not in view.outage_lines(data, reboots=[outside])[0]
    assert "router restarted" not in view.outage_lines(data)[0]

def _singbox_log(tmp_path, proxy_n, direct_n, at="2026-12-12T14:30:00Z", ep="179.255.188.206"):
    log = tmp_path / "stream.log"
    lines = ([f"{at} x sing-box[8239]: ERROR[0113] [1 5.0s] connection: open connection "
              f"to 1.2.3.4:443 using outbound/vless[proxy]: dial tcp {ep}:443: i/o timeout\n"] * proxy_n
             + [f"{at} x sing-box[8239]: ERROR[0113] [1 5.0s] connection: open connection "
                f"to 1.2.3.4:443 using outbound/direct[direct]: dial tcp 8.8.8.8:443: i/o timeout\n"] * direct_n)
    log.write_text("".join(lines))
    return log


def test_outage_names_the_tunnel_leg_when_its_dials_timed_out(tmp_path):
    # 2026-12-12 14:26-14:50Z: 854 proxy dial timeouts to 179.255.188.206, no direct ones
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:50:00Z", False)]
    fn = view.make_singbox_outage_fn(_singbox_log(tmp_path, 30, 0))
    line = view.outage_lines(data, singbox=fn)[0]
    assert "30 tunnel dial timeouts reaching its server (179.255.188.206)" in line, line
    assert "not reaching the server (the server or the path to it)" in line, line
    assert "not a direct-WAN failure" in line, line


def test_reboot_episode_does_not_read_its_singbox_timeouts_as_a_leg_verdict(tmp_path):
    # 2026-12-20 18:10-18:17Z: the router restarted into the episode and sing-box's first dials
    # timed out while WAN came back; "not a direct-WAN failure" would contradict the DOWN probes.
    data = [_probe("2026-12-20T18:07:00Z", False), _probe("2026-12-20T18:10:00Z", True),
            _probe("2026-12-20T18:17:00Z", True), _probe("2026-12-20T18:20:00Z", False)]
    reboot = (view.nb.utc_epoch("2026-12-20T18:10:51Z"), view.nb.utc_epoch("2026-12-20T18:09:55Z"))
    fn = view.make_singbox_outage_fn(_singbox_log(tmp_path, 30, 0, at="2026-12-20T18:12:00Z"))
    line = view.outage_lines(data, reboots=[reboot], singbox=fn)[0]
    assert "router restarted at 12-20 18:10Z" in line, line
    assert "sing-box logged" not in line, line


def test_reboot_episode_counts_only_timeouts_after_the_unexplained_cutoff(tmp_path):
    # still DOWN 25 min after the router was back (more than ten): only the tail past that
    # cutoff can name a leg; timeouts during the restart are explained by the restart.
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:30:00Z", True), _probe("2026-12-12T14:40:00Z", True),
            _probe("2026-12-12T14:50:00Z", False)]
    reboot = (view.nb.utc_epoch("2026-12-12T14:28:00Z"), view.nb.utc_epoch("2026-12-12T14:24:00Z"))
    during = view.make_singbox_outage_fn(_singbox_log(tmp_path, 30, 0, at="2026-12-12T14:30:00Z"))
    line = view.outage_lines(data, reboots=[reboot], singbox=during)[0]
    assert "router restarted" in line and "does not explain all of it" in line, line
    assert "sing-box logged" not in line, line
    tail = view.make_singbox_outage_fn(_singbox_log(tmp_path, 30, 0, at="2026-12-12T14:40:00Z"))
    line = view.outage_lines(data, reboots=[reboot], singbox=tail)[0]
    assert "30 tunnel dial timeouts" in line, line


def test_outage_names_the_direct_leg_when_its_dials_timed_out(tmp_path):
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:50:00Z", False)]
    fn = view.make_singbox_outage_fn(_singbox_log(tmp_path, 0, 25))
    line = view.outage_lines(data, singbox=fn)[0]
    assert "25 direct dial timeouts and 0 tunnel" in line, line
    assert "the failing leg was the direct WAN, not the tunnel" in line, line


def test_outage_singbox_clause_stays_silent_without_a_dominant_leg(tmp_path):
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:50:00Z", False)]
    mixed = view.make_singbox_outage_fn(_singbox_log(tmp_path, 30, 30))
    assert "sing-box logged" not in view.outage_lines(data, singbox=mixed)[0]
    few = view.make_singbox_outage_fn(_singbox_log(tmp_path, 5, 0))
    assert "sing-box logged" not in view.outage_lines(data, singbox=few)[0]
    missing = view.make_singbox_outage_fn(tmp_path / "nope.log")
    assert "sing-box logged" not in view.outage_lines(data, singbox=missing)[0]
    # timeouts outside the episode window do not name it either
    outside = view.make_singbox_outage_fn(_singbox_log(tmp_path, 30, 0, at="2026-12-12T15:30:00Z"))
    assert "sing-box logged" not in view.outage_lines(data, singbox=outside)[0]


def test_outage_span_line_totals_the_down_runs():
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:50:00Z", False), _probe("2026-12-12T15:00:00Z", False),
            _probe("2026-12-12T15:10:00Z", True), _probe("2026-12-12T15:16:00Z", False)]
    lines = view.outage_lines(data)
    assert lines[-1] == ("  (2 DOWN runs totalling 30 min; over the last 6 probes in 53 min"
                         " (12-12 14:23Z to 12-12 15:16Z))")


def test_outage_span_note_skips_runs_shorter_than_one_probe_interval():
    # a single flaky DOWN probe (one interval, 3 min) is not an outage worth totalling
    data = [_probe("2026-12-13T09:00:00Z", False), _probe("2026-12-13T09:03:00Z", True),
            _probe("2026-12-13T09:06:00Z", False)]
    assert view.outage_lines(data)[-1].startswith("  (1 DOWN run totalling 3 min; ")
    short = [_probe("2026-12-13T09:00:00Z", False), _probe("2026-12-13T09:03:00Z", True),
             _probe("2026-12-13T09:04:00Z", False)]  # 1 min run: below MIN_OUTAGE_S
    assert "DOWN run" not in view.outage_lines(short)[-1]


def test_outage_span_names_short_flaky_runs_beside_the_total():
    # live 2026-12-17: 184-min run and a 2-min single-probe flake were listed as two DOWN lines
    # while the note said "1 DOWN run totalling 3.1 h"
    data = [_probe("2026-12-13T09:00:00Z", False), _probe("2026-12-13T09:03:00Z", True),
            _probe("2026-12-13T09:06:00Z", False), _probe("2026-12-13T09:10:00Z", False),
            _probe("2026-12-13T09:11:00Z", True), _probe("2026-12-13T09:12:00Z", False)]
    note = view.outage_lines(data)[-1]
    assert "1 DOWN run totalling 3 min plus 1 short DOWN flake (1 min, not counted);" in note, note


def test_outage_span_counts_a_run_still_going_at_the_last_probe():
    data = [_probe("2026-12-13T09:00:00Z", False), _probe("2026-12-13T09:03:00Z", True),
            _probe("2026-12-13T09:08:00Z", True)]
    note = view.outage_lines(data)[-1]
    assert note.startswith("  (1 DOWN run so far totalling 5 min; "), note


def test_outage_none_line_keeps_the_total_when_the_span_has_no_episodes():
    # episodes exist in `data` but none inside the loaded span is impossible here; instead:
    # a calm span with no episodes at all says plain `none`
    data = [_probe("2026-12-13T09:00:00Z", False), _probe("2026-12-13T09:03:00Z", False)]
    assert view.outage_lines(data)[0].startswith("  none over the last 2 probes")



def test_recorded_clients_line_unknown_without_log(tmp_path, monkeypatch):
    monkeypatch.setattr(view, "ROUTER_LOG", tmp_path / "router.jsonl")
    assert view.recorded_clients_line().startswith("UNKNOWN")


def test_recorded_clients_line_shows_count_weakest_and_age(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    now = 1_000_000.0
    clients = [{"band": "2.4", "dbm": -30, "name": "iPad", "id": "a", "rx": 1, "tx": 1},
               {"band": "5", "dbm": -36, "name": "Redmi-10", "id": "b", "rx": 1, "tx": 1}]
    log.write_text('{"ts": %s, "ok": true, "clients": %s}\n' % (now - 600, __import__("json").dumps(clients)))
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.recorded_clients_line(now)
    assert "2 clients" in line and "weakest Redmi-10 -36 dBm" in line and "read 600 s ago" in line
    assert "STALE" not in line


def test_recorded_clients_line_reports_failed_read_not_calm(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    log.write_text('{"ts": 1000000.0, "ok": false, "error": "ssh timeout"}\n')
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.recorded_clients_line(1000000.0 + 60)
    assert line.startswith("UNKNOWN") and "ssh timeout" in line


def test_recorded_clients_line_distinguishes_self_limit_skip_from_failed_read(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    now = 1_800_000_000.0
    clients = [{"band": "2.4", "dbm": -81, "name": "iMac-Rozalia", "id": "a"}]
    rows = [
        {"ts": now - 300, "ok": True, "clients": clients},
        {"ts": now, "ok": False, "error": "skipped: router over its self-limit"},
    ]
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    monkeypatch.setattr(view, "ROUTER_LOG", log)

    line = view.recorded_clients_line(now)

    assert line.startswith("UNKNOWN (no new read 0 s ago: skipped:")
    assert "last good listing: 1 client" in line and "read 300 s ago" in line


def test_recorded_clients_line_marks_stale(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    log.write_text('{"ts": 1000000.0, "ok": true, "clients": []}\n')
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    assert "STALE" in view.recorded_clients_line(1000000.0 + 3600)


def _rate_rows(now, series, name="WIN-Q6GL9FIR3QI", band="5", present_in_newest=True):
    """Router reads spread across each completed clock hour in `series` [(hour offset, rx, tx) ...]."""
    current = int(now // 3600) * 3600
    rows = []
    for offset, rx, tx in series:
        start = current + offset * 3600
        for k in (300, 900, 1500, 2100):
            rows.append({"ts": start + k, "ok": True,
                         "clients": [{"id": "c1", "name": name, "band": band, "dbm": -35,
                                      "rx": rx, "tx": tx}]})
    if present_in_newest:
        rows.append({"ts": now - 60, "ok": True,
                     "clients": [{"id": "c1", "name": name, "band": band, "dbm": -35,
                                  "rx": series[-1][1], "tx": series[-1][2]}]})
    else:
        rows.append({"ts": now - 60, "ok": True, "clients": []})
    rows.sort(key=lambda r: r["ts"])
    return rows


def test_wifi_rate_step_names_a_sustained_drop_with_onset_and_earlier_level():
    # A step that began hours ago must keep its earlier level as the baseline, not absorb itself.
    now = 1_800_000_000.0 - (1_800_000_000.0 % 3600) + 120
    series = [(-o, 400, 400) for o in range(8, 2, -1)] + [(-2, 260, 325), (-1, 260, 325)]
    steps = view.wifi_rate_steps(now, _rate_rows(now, series))
    assert len(steps) == 1
    s = steps[0]
    assert (s["name"], s["band"], s["rx"], s["tx"], s["base_rx"], s["base_tx"], s["hours"]) == \
        ("WIN-Q6GL9FIR3QI", "5", 260, 325, 400, 400, 2)
    onset = (int(now // 3600) - 2) * 3600
    assert s["onset"] == onset
    assert view.wifi_rate_step_note(now, _rate_rows(now, series)) == (
        "rate WIN-Q6GL9FIR3QI 5GHz 400/400\u2192260/325, since "
        f"{time.strftime('%m-%d %HZ', time.gmtime(onset))}, "
        "held 2.0 h; observed, not a verdict")


def test_wifi_rate_step_keeps_a_long_held_step_ahead_of_newer_two_hour_steps():
    # Live 2026-12-25 08:51Z: iPad and Rosalias-iPhone both showed 2-hour 2.4 GHz steps from 06Z
    # and filled the two-entry row, hiding WIN-Q6GL9FIR3QI's 20-hour 5 GHz step.
    now = 1_800_000_000.0 - (1_800_000_000.0 % 3600) + 120
    current = int(now // 3600) * 3600
    rows = []
    for offset in range(-10, 0):
        long_rx = 400 if offset <= -6 else 260
        short_rx = 400 if offset <= -3 else 180
        clients = [{"id": "long", "name": "WIN-Q6GL9FIR3QI", "band": "5", "dbm": -35,
                    "rx": long_rx, "tx": long_rx},
                   {"id": "short", "name": "iPad", "band": "2.4", "dbm": -30,
                    "rx": short_rx, "tx": short_rx}]
        for k in (300, 900, 1500, 2100):
            rows.append({"ts": current + offset * 3600 + k, "ok": True, "clients": clients})
    rows.append({"ts": now - 60, "ok": True, "clients": clients})
    steps = view.wifi_rate_steps(now, rows)
    assert [(s["name"], s["hours"]) for s in steps] == [("WIN-Q6GL9FIR3QI", 5), ("iPad", 2)]
    # One row per step, and each head fits the 80-column pane's 16-space + 64 content columns:
    # live 2026-12-25 12:02Z one 120-char row lost the onset and the iPad step at 80 columns.
    lines = view.wifi_rate_step_note(now, rows).split("\n")
    assert len(lines) == 2
    assert lines[0].startswith("rate WIN-Q6GL9FIR3QI 5GHz 400/400\u2192260/260, since ")
    assert lines[1].startswith("rate iPad 2.4GHz 400/400\u2192180/180, since ")
    # The onset clause is what survives the narrow cut; the wide-pane tail follows its comma.
    assert all(16 + len(line.split(", held ")[0]) <= 80 for line in lines), lines


def test_wifi_rate_step_clears_when_the_newest_hour_is_back_at_the_earlier_level():
    now = 1_800_000_000.0 - (1_800_000_000.0 % 3600) + 120
    series = [(-o, 400, 400) for o in range(8, 2, -1)] + [(-2, 260, 325), (-1, 400, 400)]
    assert view.wifi_rate_steps(now, _rate_rows(now, series)) == []


def test_wifi_rate_step_needs_two_held_hours_and_a_measured_baseline():
    now = 1_800_000_000.0 - (1_800_000_000.0 % 3600) + 120
    one_hour = [(-o, 400, 400) for o in range(8, 2, -1)] + [(-1, 260, 325)]
    assert view.wifi_rate_steps(now, _rate_rows(now, one_hour)) == []
    short_base = [(-o, 400, 400) for o in range(4, 2, -1)] + [(-2, 260, 325), (-1, 260, 325)]
    assert view.wifi_rate_steps(now, _rate_rows(now, short_base)) == []


def test_wifi_rate_step_ignores_a_client_no_longer_on_the_router():
    now = 1_800_000_000.0 - (1_800_000_000.0 % 3600) + 120
    series = [(-o, 400, 400) for o in range(8, 2, -1)] + [(-2, 260, 325), (-1, 260, 325)]
    assert view.wifi_rate_steps(now, _rate_rows(now, series, present_in_newest=False)) == []


def test_wifi_rate_step_survives_losing_its_baseline_to_the_48h_log(tmp_path, monkeypatch):
    # Live 2026-12-24 12Z 5 GHz step: its earlier-level baseline (06-11Z) falls out of the 48 h
    # router read log on 12-26 06-10Z while the lower level still holds. The carried record keeps
    # the step named with its original onset and baseline until the level recovers or breaks.
    now = 1_800_000_000.0 - (1_800_000_000.0 % 3600) + 120
    onset = (int(now // 3600) - 2) * 3600
    log = tmp_path / "router.jsonl"
    state = tmp_path / "link-rate-steps.json"
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    monkeypatch.setattr(view, "WIFI_RATE_STEP_STATE", state)
    series = [(-o, 400, 400) for o in range(8, 2, -1)] + [(-2, 260, 325), (-1, 260, 325)]
    log.write_text("".join(json.dumps(r) + "\n" for r in _rate_rows(now, series)), encoding="utf-8")
    assert len(view.wifi_rate_steps(now)) == 1

    def held_reads(t):
        """Retained router reads at `t`: last 48 h, baseline before the onset, lower level after."""
        current = int(t // 3600) * 3600
        series = [(off, *((400, 400) if current + off * 3600 < onset else (260, 325)))
                  for off in range(-47, 0)]
        return "".join(json.dumps(r) + "\n" for r in _rate_rows(t, series))

    # Redraw hourly as the 48 h log rolls past the baseline and then past the onset hour itself.
    later = now
    for h in range(1, 61):
        later = now + h * 3600
        log.write_text(held_reads(later), encoding="utf-8")
        assert len(view.wifi_rate_steps(later)) == 1, h
    steps = view.wifi_rate_steps(later)
    s = steps[0]
    newest_hour = (int(later // 3600) - 1) * 3600
    assert (s["name"], s["onset"], s["base_rx"], s["base_tx"], s["band"], s["hours"]) == \
        ("WIN-Q6GL9FIR3QI", onset, 400, 400, "5", int((newest_hour - onset) // 3600) + 1)
    assert s["rx"] == 260 and s["tx"] == 325
    note = view.wifi_rate_step_note(later)
    assert note.startswith("rate WIN-Q6GL9FIR3QI 5GHz 400/400\u2192260/325, since ")
    assert "held " in note and note.endswith("; observed, not a verdict")
    # One hour back at the earlier level ends the carried step.
    recovered = [(-o, 260, 325) for o in range(30, 2, -1)] + [(-1, 400, 400)]
    log.write_text("".join(json.dumps(r) + "\n" for r in _rate_rows(later, recovered)),
                   encoding="utf-8")
    assert view.wifi_rate_steps(later) == []
    assert view.wifi_rate_step_note(later) == ""


def test_carried_wifi_rate_step_drops_on_a_hole(tmp_path, monkeypatch):
    now = 1_800_000_000.0 - (1_800_000_000.0 % 3600) + 120
    log = tmp_path / "router.jsonl"
    state = tmp_path / "link-rate-steps.json"
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    monkeypatch.setattr(view, "WIFI_RATE_STEP_STATE", state)
    series = [(-o, 400, 400) for o in range(8, 2, -1)] + [(-2, 260, 325), (-1, 260, 325)]
    log.write_text("".join(json.dumps(r) + "\n" for r in _rate_rows(now, series)), encoding="utf-8")
    assert len(view.wifi_rate_steps(now)) == 1
    later = now + 2 * 3600
    # The hour right after the verified one is missing: a hole ends the run, never a carried step.
    holed = [(-o, 260, 325) for o in range(30, 0, -1) if o != 2]
    log.write_text("".join(json.dumps(r) + "\n" for r in _rate_rows(later, holed)), encoding="utf-8")
    assert view.wifi_rate_steps(later) == []


def test_wifi_quality_carries_the_link_rate_step_and_wide_pane_keeps_it(tmp_path, monkeypatch):
    # Live 2026-12-25 07:40Z: at the 192x42 household pane RECORDED 5-MIN is the first row the
    # fitting cuts, so the step that explains the 5 GHz degradation was invisible there. The
    # continuation now sits under WI-FI QUALITY and RECORDED 5-MIN no longer repeats it.
    # Since 2027-01-01 the step yields before the router/uplink counters when the wide pane is
    # over budget, so a roomy wide pane is used to prove the continuation stays under quality.
    now = time.time()
    series = [(-o, 400, 400) for o in range(8, 2, -1)] + [(-2, 260, 325), (-1, 260, 325)]
    log = tmp_path / "router.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in _rate_rows(now, series)), encoding="utf-8")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    monkeypatch.setattr(view, "WIFI_RATE_STEP_STATE", tmp_path / "link-rate-steps.json")
    monkeypatch.setattr(view.shutil, "get_terminal_size",
                        lambda: view.shutil.os.terminal_size((192, 80)))
    monkeypatch.setattr(view, "wifi_line", lambda: "5 clients; read 1 s ago")
    monkeypatch.setattr(view, "router_facts", lambda: "router up 1 d; read 1 s ago")
    monkeypatch.setattr(view, "devices_line", lambda now=None: "dev")
    drawn = view.draw().splitlines()
    quality = next(i for i, line in enumerate(drawn) if line.startswith("  WI-FI QUALITY"))
    block = drawn[quality:next(i for i in range(quality + 1, len(drawn))
                               if drawn[i].startswith("  RECORDED 5-MIN"))
                  if any(l.startswith("  RECORDED 5-MIN") for l in drawn) else quality + 4]
    assert any(line.lstrip().startswith("rate WIN-Q6GL9FIR3QI 5GHz 400/400\u2192260/325")
               for line in block), drawn[quality:quality + 5]
    assert "link rate:" not in view.recorded_clients_line(now)
    calm = [(-o, 400, 400) for o in range(2, 9)]
    log.write_text("".join(json.dumps(r) + "\n" for r in _rate_rows(now, calm)), encoding="utf-8")
    assert view.wifi_rate_step_note(now) == ""


def test_fit_pane_wide_cuts_rate_steps_and_bonus_rows_before_router_counters():
    # Live 2027-01-01 11:53Z at 192x42: the 61-row frame was over budget by
    # more than the trend and RECORDED 5-MIN rows could give, so the rank ate
    # ROUTER LOAD, ROUTER, UPLINK and WAN LINK every frame while the link-rate
    # step rows (and the bonus TCP/PaperVPN rows) stayed. The charter's
    # router/uplink answers (uptime, load, WAN link state, errors/drops) must
    # outlive the PHY-rate detail and the bonus rows.
    rows = ["  HOME INTERNET: OK",
            "  TUNNEL TRANSFER  tunnel 5.97 MB/s vs direct 19.8 MB/s (read-only; 10 MB each way)",
            "  RECORDED 5-MIN 7 clients; read 1 s ago",
            "  WI-FI QUALITY 2.4 GHz 18.5% last 52 min, about usual",
            "                5 GHz 8.8% last 52 min, worse",
            "                radio 57 C; read 1 s ago   (read-only router counters)",
            "                rate Rosalias-iPhone 2.4GHz 114/114\u219260/30, since 01-01 08Z",
            "                rate iPad-Rozalia 2.4GHz 180/160\u219294/137, since 01-01 08Z",
            "  ROUTER        router up 11.7 days, load 0.22; read 0 s ago",
            "  UPLINK        eth0: rx errors 0, dropped 100152; read 0 s ago",
            "  WAN LINK      eth0: 1000 Mb/s full duplex; read 0 s ago",
            "  UPLINK RATE   308 receive drops in the last 52 min; read 0 s ago",
            "  TCP RETRANS   0.029% of TCP segments were retransmissions; read 0 s ago",
            "  ROUTER LOAD   load 0.22 (5 min), free RAM 230 MB; read 0 s ago",
            "  PAPERVPN END  144.225.67.204 26.411 ms; read 0 s ago",
            "  VPN           sing-box running; read 0 s ago",
            "  EXIT NODE     all GREEN",
            "  note: closing line"]
    # 17 rows into 12 (+ the cut note row): the five cuts are the two rate
    # steps, RECORDED 5-MIN, TCP RETRANS and PAPERVPN END; the router/uplink
    # answers must all stay.
    fitted = view._fit_pane(rows, max_rows=13, max_cols=192)
    assert len(fitted) <= 13, fitted
    joined = "\n".join(fitted)
    for kept in ("  ROUTER ", "  UPLINK ", "  WAN LINK", "  UPLINK RATE", "  ROUTER LOAD"):
        assert kept in joined, (kept, fitted)
    assert "rate Rosalias-iPhone" not in joined, fitted
    assert "rate iPad-Rozalia" not in joined, fitted
    assert "  TUNNEL TRANSFER" not in joined.split("cut to fit the pane")[0], fitted
    assert "TCP RETRANS" not in joined.split("cut to fit the pane")[0], fitted
    assert "PAPERVPN END" not in joined.split("cut to fit the pane")[0], fitted
    note = joined.split("cut to fit the pane", 1)[1]
    assert "link-rate step" in note and "TCP RETRANS" in note and "PAPERVPN END" in note, fitted
    assert "TUNNEL TRANSFER" in note, fitted


def test_router_facts_shows_the_read_age_and_does_not_freeze_it(monkeypatch):
    # The ROUTER line was the only router-derived reading with no age. A cached read must show its
    # real age, not a frozen "0 s ago" from the instant it was read.
    now = [1_795_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setitem(view._router, "at", 0.0)
    monkeypatch.setitem(view._router, "text", None)
    monkeypatch.setitem(view._router, "read_at", 0.0)
    stdout = "864000\n0.15 0.20 0.25 1/1 1234\n{\"up\":true,\"uptime\":100}\n"
    monkeypatch.setattr(view.subprocess, "run",
                        lambda *a, **k: view.subprocess.CompletedProcess(a, 0, stdout, ""))
    line = view.router_facts()
    assert "router up 10.0 days" in line and "WAN up" in line and "read 0 s ago" in line
    assert "load 0.15 0.20 0.25 (1/5/15 min)" in line  # three bare numbers are not self-explaining
    now[0] += 10  # still inside the 60 s cache: the age must grow with the clock
    line = view.router_facts()
    assert "read 10 s ago" in line and "read 0 s ago" not in line


def test_router_facts_names_a_fresh_boot_in_hours_not_fractions_of_a_day(monkeypatch):
    # After the 2026-12-20 restart the live line read "router up 0.1 days" for a 3.3 h boot;
    # a person should see the unit they would use for it.
    now = [1_795_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setitem(view._router, "at", 0.0)
    monkeypatch.setitem(view._router, "text", None)
    monkeypatch.setitem(view._router, "read_at", 0.0)
    stdout = "11749\n0.15 0.20 0.25 1/1 1234\n{\"up\":true,\"uptime\":100}\n"
    monkeypatch.setattr(view.subprocess, "run",
                        lambda *a, **k: view.subprocess.CompletedProcess(a, 0, stdout, ""))
    line = view.router_facts()
    assert "router up 3.3 h" in line and "0.1 days" not in line


def test_router_facts_malformed_loadavg_is_unknown_not_a_numberless_line(monkeypatch):
    now = [1_795_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setitem(view._router, "at", 0.0)
    monkeypatch.setitem(view._router, "text", None)
    monkeypatch.setitem(view._router, "read_at", 0.0)
    stdout = "864000\nloadavg unavailable\n{\"up\":true,\"uptime\":100}\n"
    monkeypatch.setattr(view.subprocess, "run",
                        lambda *a, **k: view.subprocess.CompletedProcess(a, 0, stdout, ""))
    assert view.router_facts().startswith("UNKNOWN (ssh read failed)")


def test_router_facts_failed_read_is_unknown_with_age_and_cached(monkeypatch):
    # A dead SSH path must say UNKNOWN with its age (never a calm router line), and the 60 s cache
    # must hold on failure so a dead path is not retried on every redraw.
    now = [1_795_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setitem(view._router, "at", 0.0)
    monkeypatch.setitem(view._router, "text", None)
    monkeypatch.setitem(view._router, "read_at", 0.0)
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise OSError("ssh down")

    monkeypatch.setattr(view.subprocess, "run", boom)
    line = view.router_facts()
    assert line.startswith("UNKNOWN (ssh read failed)") and "read 0 s ago" in line
    now[0] += 10
    assert view.router_facts().startswith("UNKNOWN")
    assert len(calls) == 1  # cached on failure, not retried every redraw
    now[0] += 55  # past the 60 s cache: one retry, still UNKNOWN
    assert view.router_facts().startswith("UNKNOWN")
    assert len(calls) == 2


def test_gateway_line_shows_jitter_and_unknown_when_missing():
    rows = [{"gateway": {"loss_pct": 0.0, "avg_ms": 0.47, "jitter_ms": 0.027}}]
    line = view.gateway_line(rows)
    assert "jitter 0.03 ms" in line
    old = [{"gateway": {"loss_pct": 0.0, "avg_ms": 0.47}}]
    assert "jitter UNKNOWN" in view.gateway_line(old)
    assert "jitter UNKNOWN" in view.gateway_line([{"gateway": None}])
    assert "jitter UNKNOWN" in view.gateway_line([])


def test_probe_backed_quality_rows_repeat_the_sample_age():
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "gateway": {"avg_ms": 1.0, "loss_pct": 0.0, "jitter_ms": 0.1},
           "internet": {"gstatic": {"ok": True, "total_ms": 120.0}}, "dns_ms": 3.0}
    for line in (view.gateway_line([row]), view.web_line("gstatic.com", "gstatic", [row]),
                 view.dns_line([row])):
        assert "sample " in line and " s old" in line
    stale_stamp = {**row, "at": "not-a-time"}
    assert "sample age UNKNOWN" in view.gateway_line([stale_stamp])
    old_stamp = {**row, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                             time.gmtime(time.time() - view.STALE_S - 60))}
    assert "STALE" in view.gateway_line([old_stamp])


def _site_rows(ms_by_site):
    """Rows sharing one stamp, one per index: site -> its sequence of page times."""
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    length = max(len(seq) for seq in ms_by_site.values())
    out = []
    for i in range(length):
        out.append({"at": at, "internet": {name: {"ok": True, "total_ms": seq[min(i, len(seq) - 1)]}
                                           for name, seq in ms_by_site.items()}})
    return out


def test_web_row_names_a_host_far_above_its_own_usual():
    # Live 2026-12-23 22:02Z: gstatic 1752 ms beside cloudflare 986 ms read "about usual" on
    # the mean, so the slow site was not named. Each host is judged against its own median.
    data = _site_rows({"gstatic": [900.0] * 159 + [1800.0],
                       "cloudflare": [900.0] * 160})
    gstatic = view.web_line("gstatic.com", "gstatic", data)
    cloudflare = view.web_line("cloudflare.com", "cloudflare", data)
    assert "newest 2.0x usual 900 ms" in gstatic
    assert "usual" not in cloudflare


def test_web_row_usual_is_silent_without_a_baseline():
    data = _site_rows({"gstatic": [900.0] * 64 + [5000.0]})
    line = view.web_line("gstatic.com", "gstatic", data)
    assert "usual" not in line and "sample " in line


def test_gateway_worst_loss_names_loaded_span_not_the_sparkline():
    rows = [{"at": f"2026-11-18T{h:02d}:00:00Z", "gateway": {"avg_ms": 0.5, "loss_pct": 0.0}}
            for h in range(24)]
    line = view.gateway_line(rows)
    assert "worst loss 0% (over 23.0 h)" in line


def test_gateway_worst_loss_keeps_blip_outside_sparkline_and_labels_it():
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 17, tzinfo=timezone.utc)
    rows = [{"at": "2026-11-16T00:00:00Z", "gateway": {"avg_ms": 0.5, "loss_pct": 12.0}}]
    rows += [{"at": (base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "gateway": {"avg_ms": 0.5, "loss_pct": 0.0}} for h in range(48)]
    line = view.gateway_line(rows)
    assert "worst loss 12% (over 3.0 days)" in line


def test_gateway_worst_loss_without_timestamps_invents_no_span():
    line = view.gateway_line([{"gateway": {"avg_ms": 0.5, "loss_pct": 3.0}}])
    assert "worst loss 3%" in line and "(over" not in line


def test_gateway_worst_loss_survives_a_malformed_timestamp_without_a_span():
    rows = [{"at": "not-a-time", "gateway": {"avg_ms": 0.5, "loss_pct": 3.0}},
            {"at": "2026-11-18T01:00:00Z", "gateway": {"avg_ms": 0.5, "loss_pct": 0.0}}]
    line = view.gateway_line(rows)
    assert "worst loss 3%" in line and "(over" not in line


def _router_log(tmp_path, monkeypatch, row):
    import json
    log = tmp_path / "router.jsonl"
    rows = row if isinstance(row, list) else [row]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(view, "ROUTER_LOG", log)


def test_uplink_line_shows_wan_errors_and_drops_with_age(tmp_path, monkeypatch):
    row = {"ts": 1000000.0, "ok": True, "clients": [],
           "uplink": {"device": "eth0", "rx_errors": 7, "rx_dropped": 42, "tx_errors": 3, "tx_dropped": 5}}
    _router_log(tmp_path, monkeypatch, row)
    line = view.uplink_line(1000000.0 + 60)
    assert "eth0" in line and "rx errors 7, dropped 42" in line and "tx errors 3, dropped 5" in line
    assert "read 60 s ago" in line and "STALE" not in line


def test_uplink_line_unknown_when_counters_missing(tmp_path, monkeypatch):
    _router_log(tmp_path, monkeypatch, {"ts": 1000000.0, "ok": True, "clients": [], "uplink": None})
    assert view.uplink_line(1000000.0 + 60).startswith("UNKNOWN")


def test_uplink_line_failed_read_is_unknown_not_zero(tmp_path, monkeypatch):
    _router_log(tmp_path, monkeypatch, {"ts": 1000000.0, "ok": False, "error": "ssh exit 255"})
    line = view.uplink_line(1000000.0 + 60)
    assert line.startswith("UNKNOWN") and "rx errors" not in line


def test_uplink_line_keeps_last_good_counters_during_a_self_limit_hold(tmp_path, monkeypatch):
    good = {"ts": 1_000_000.0, "ok": True, "clients": [],
            "uplink": {"device": "eth0", "rx_errors": 7, "rx_dropped": 42, "tx_errors": 3, "tx_dropped": 5}}
    skip = {"ts": 1_000_300.0, "ok": False,
            "error": "skipped: router over its self-limit at the last read (load 1.65 (5 min), free RAM 135.6 MB)"}
    _router_log(tmp_path, monkeypatch, good)
    with open(view.ROUTER_LOG, "a") as fh:
        fh.write(json.dumps(skip) + "\n")
    line = view.uplink_line(1_000_300.0)
    assert line.startswith("UNKNOWN") and "skipped: router over its self-limit" in line
    assert "last good: eth0: rx errors 7, dropped 42; tx errors 3, dropped 5" in line
    assert "read 300 s ago" in line and "STALE" not in line


def test_uplink_line_hides_old_counters_after_a_real_read_failure(tmp_path, monkeypatch):
    good = {"ts": 1_000_000.0, "ok": True, "clients": [],
            "uplink": {"device": "eth0", "rx_errors": 7, "rx_dropped": 42, "tx_errors": 3, "tx_dropped": 5}}
    failed = {"ts": 1_000_300.0, "ok": False, "error": "ssh exit 255"}
    _router_log(tmp_path, monkeypatch, good)
    with open(view.ROUTER_LOG, "a") as fh:
        fh.write(json.dumps(failed) + "\n")
    line = view.uplink_line(1_000_300.0)
    assert line.startswith("UNKNOWN") and "rx errors" not in line


def _uplink_read(ts, uptime, rx_dropped, rx_packets=None):
    return {"ts": ts, "ok": True, "uptime_s": uptime, "clients": [],
            "uplink": {"device": "eth0", "rx_errors": 0, "rx_dropped": rx_dropped,
                       "tx_errors": 0, "tx_dropped": 0},
            "wan_link": {"device": "eth0", "speed_mbps": 1000, "duplex": "full",
                         "carrier_up": 0, "carrier_down": 0,
                         "rx_packets": rx_packets, "rx_dropped": rx_dropped}}


def _wan_read(ts, carrier_down, uptime=1073362, speed=1000, duplex="full"):
    row = _uplink_read(ts, uptime, 100)
    row["wan_link"] = {"device": "eth0", "speed_mbps": speed, "duplex": duplex,
                       "carrier_up": carrier_down, "carrier_down": carrier_down}
    return row


def test_wan_link_line_shows_negotiated_speed_and_quiet_drops(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, [_wan_read(now - 1800, 2), _wan_read(now, 2)])
    line = view.wan_link_line(now)
    assert "eth0: 1000 Mb/s full duplex" in line
    assert "link down 2 times since boot (12.4 days)" in line
    assert "none in the last hour" in line
    assert "read 0 s ago" in line


def test_wan_link_line_counts_a_drop_in_the_last_hour(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, [_wan_read(now - 1800, 2), _wan_read(now, 3)])
    assert ", 1 in the last hour" in view.wan_link_line(now)


def test_wan_link_line_marks_a_reset_after_a_router_reboot(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, [_wan_read(now - 1800, 7), _wan_read(now, 1, uptime=900)])
    line = view.wan_link_line(now)
    assert "at least 1 in the last hour (counters reset by a reboot)" in line
    assert "in the last hour," not in line
    assert "link down 1 time since boot (15 min)" in line


def test_wan_link_line_counts_across_a_reset_inside_the_hour(tmp_path, monkeypatch):
    # 3 -> 4 (1 drop), reboot, 2 since: 3 in the hour, not the endpoint difference of -1.
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, [_wan_read(now - 2400, 3), _wan_read(now - 1200, 4),
                                        _wan_read(now, 2, uptime=900)])
    assert ", at least 3 in the last hour (counters reset by a reboot)" in view.wan_link_line(now)


def test_wan_link_line_unknown_without_physical_state(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, {"ts": now, "ok": True, "clients": [], "uplink": None})
    assert view.wan_link_line(now).startswith("UNKNOWN")
    _router_log(tmp_path, monkeypatch, [_wan_read(now - 60, 2, speed=None)])
    assert view.wan_link_line(now).startswith("UNKNOWN (eth0 link speed not reported")


def test_wan_link_line_keeps_last_good_link_during_a_self_limit_hold(tmp_path, monkeypatch):
    # Live 2026-12-15 01:15Z: a 15-minute self-limit hold made WAN LINK only
    # "last router read failed ... skipped", so the negotiated speed and the
    # carrier drops vanished exactly while the router was busy.
    now = 1_000_000.0
    good = _wan_read(now - 900, 2)
    skip = {"ts": now, "ok": False,
            "error": "skipped: router over its self-limit at the last read (load 2.07 (5 min), free RAM 218.8 MB)"}
    _router_log(tmp_path, monkeypatch, [good, skip])
    line = view.wan_link_line(now)
    assert line.startswith("UNKNOWN") and "skipped: router over its self-limit" in line
    assert "last good: eth0 1000 Mb/s, link down 2 times since boot" in line
    assert "read 900 s ago" in line and "STALE" not in line


def test_uplink_rate_over_the_last_hour(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, _uplink_read(now - 3000, 100000, 1000, rx_packets=1_000_000))
    log = tmp_path / "router.jsonl"
    log.write_text(log.read_text() + json.dumps(_uplink_read(now, 103000, 1300, rx_packets=1_300_000)) + "\n")
    line = view.uplink_rate_line(now)
    assert "300 receive drops in the last 50 min (about 360 per hour," in line
    # 300 drops against 300000 packets: 0.1%, a scale for the count
    assert "0.1% of rx packets" in line
    assert "read 0 s ago" in line and "STALE" not in line


def test_uplink_rate_share_is_unknown_when_packets_were_not_recorded(tmp_path, monkeypatch):
    # Older router rows have no rx_packets: the share must say UNKNOWN, not assume a small one.
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, _uplink_read(now - 3000, 100000, 1000))
    log = tmp_path / "router.jsonl"
    log.write_text(log.read_text() + json.dumps(_uplink_read(now, 103000, 1300)) + "\n")
    line = view.uplink_rate_line(now)
    assert "share UNKNOWN: packets not recorded" in line


def test_uplink_rate_share_says_a_real_loss_loudly(tmp_path, monkeypatch):
    # 300 drops against 700 packets is 30%: the same count as the test above, a different verdict.
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, _uplink_read(now - 3000, 100000, 1000, rx_packets=10_000))
    log = tmp_path / "router.jsonl"
    log.write_text(log.read_text() + json.dumps(_uplink_read(now, 103000, 1300, rx_packets=10_700)) + "\n")
    assert "30.0% of rx packets" in view.uplink_rate_line(now)


def test_uplink_rate_share_uses_packet_carrying_reads_in_a_mixed_window(tmp_path, monkeypatch):
    # Live 2026-12-16: rx_packets recording began mid-window (first row 06:34Z), so the
    # window's first read still has no packets while later reads do. The share must use
    # the first packet-carrying read, not stay UNKNOWN until the last old row ages out.
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, [
        _uplink_read(now - 3000, 100000, 1000),
        _uplink_read(now - 1800, 101200, 1150, rx_packets=600_000),
        _uplink_read(now, 103000, 1300, rx_packets=900_000),
    ])
    # 150 drops against 300000 packets over the carrying span: 0.05%
    assert "0.05% of rx packets" in view.uplink_rate_line(now)


def test_uplink_rate_share_does_not_difference_across_a_reboot(tmp_path, monkeypatch):
    # A reboot inside the window restarts both counters. The carrying span must start
    # after the reboot, not pair a pre-reboot packet count with a post-reboot one.
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, [
        _uplink_read(now - 3000, 100000, 1000, rx_packets=1_000_000),
        _uplink_read(now - 1200, 1000, 10, rx_packets=2_000),
        _uplink_read(now, 2200, 40, rx_packets=3_200),
    ])
    # Post-reboot span has 30 drops against 1200 packets: 2.4%, not a cross-reboot difference.
    assert "2.4% of rx packets" in view.uplink_rate_line(now)


def test_uplink_rate_restarts_after_a_reboot(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, _uplink_read(now - 3000, 90000, 5000))
    log = tmp_path / "router.jsonl"
    log.write_text(log.read_text() + json.dumps(_uplink_read(now - 2000, 1000, 10)) + "\n"
                   + json.dumps(_uplink_read(now, 3000, 40)) + "\n")
    # after the reboot the span is 2000 s with 30 drops: the pre-reboot counter is not subtracted
    assert "30 receive drops" in view.uplink_rate_line(now)


def test_uplink_rate_marks_a_dead_producer_as_stale(tmp_path, monkeypatch):
    # The two reads still bracket ten minutes of counters an hour later, but the newest is 20 min old:
    # a dead producer must not leave a calm trend beside lines that say STALE.
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, [_uplink_read(now - 1800, 100000, 1000),
                                        _uplink_read(now - 1200, 100600, 1300)])
    line = view.uplink_rate_line(now)
    assert "300 receive drops in the last 10 min" in line
    assert "read 1200 s ago  STALE" in line


def _hourly_reads(now, per_hour_rates, uptime0=100000):
    """Reads every 10 min over len(per_hour_rates) hours ending at now; rates are drops per hour, oldest first."""
    start = now - len(per_hour_rates) * 3600
    reads, drops, t = [], 0.0, start
    while t <= now:
        reads.append(_uplink_read(t, uptime0 + (t - start), int(drops)))
        hour = min(int((t - start) // 3600), len(per_hour_rates) - 1)
        drops += per_hour_rates[hour] * 600 / 3600
        t += 600
    return reads


def _write_reads(tmp_path, monkeypatch, reads):
    log = tmp_path / "router.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in reads))
    monkeypatch.setattr(view, "ROUTER_LOG", log)


def test_uplink_trend_says_same_when_the_hours_are_flat(tmp_path, monkeypatch):
    now = 1_000_000.0
    reads = _hourly_reads(now, [330] * 7)
    _write_reads(tmp_path, monkeypatch, reads)
    line = view.uplink_rate_line(now)
    assert "about 330 per hour" in line and "about the same as the 6 earlier hours" in line


def test_uplink_rate_names_the_average_since_boot(tmp_path, monkeypatch):
    # 7 h of steady 330/h: the reader gets the boot-long average as scale, so a steady rate reads as normal.
    now = 1_000_000.0
    reads = _hourly_reads(now, [330] * 7)
    _write_reads(tmp_path, monkeypatch, reads)
    line = view.uplink_rate_line(now)
    last = max(reads, key=lambda r: r["ts"])
    expect = last["uplink"]["rx_dropped"] * 3600 / last["uptime_s"]
    assert f"average since the router last booted about {expect:.0f} per hour" in line
    assert "about 330 per hour" in line and "about the same as the 6 earlier hours" in line


def test_uplink_trend_says_higher_when_this_hour_jumped(tmp_path, monkeypatch):
    now = 1_000_000.0
    reads = _hourly_reads(now, [100] * 6 + [600])
    _write_reads(tmp_path, monkeypatch, reads)
    assert "higher than the 6 earlier hours" in view.uplink_rate_line(now)


def test_uplink_trend_needs_three_earlier_hours(tmp_path, monkeypatch):
    now = 1_000_000.0
    reads = _hourly_reads(now, [330] * 2)
    _write_reads(tmp_path, monkeypatch, reads)
    assert "no comparison (fewer than 3 earlier hours" in view.uplink_rate_line(now)


def test_uplink_rate_unknown_with_one_read(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, _uplink_read(now, 3000, 40))
    assert view.uplink_rate_line(now).startswith("UNKNOWN")


def _tcp_read(ts, uptime, out_segs, retrans_segs):
    row = _uplink_read(ts, uptime, 100)
    row["tcp"] = {"out_segs": out_segs, "retrans_segs": retrans_segs}
    return row


def test_tcp_retrans_names_the_share_over_the_hour(tmp_path, monkeypatch):
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, [_tcp_read(now - 1800, 100000, 10000, 40000),
                                         _tcp_read(now, 101800, 11000, 41000)])
    line = view.tcp_retrans_line(now)
    # 1000 new segments and 1000 retransmissions in the span: half of what TCP sent was sent again
    assert "50% of TCP segments sent in the last 30 min were retransmissions (1000 of 2000)" in line
    assert "read 0 s ago" in line and "STALE" not in line


def test_tcp_retrans_keeps_a_sub_percent_share_from_rounding_up(tmp_path, monkeypatch):
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, [_tcp_read(now - 1800, 100000, 1000000, 2000),
                                         _tcp_read(now, 101800, 1100000, 2700)])
    # 700 of 100700 segments: 0.7%, shown as 0.7%, never rounded up to "1%"
    assert view.tcp_retrans_line(now).startswith("0.7% of TCP segments sent")


def test_tcp_retrans_restarts_after_a_reboot(tmp_path, monkeypatch):
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, [_tcp_read(now - 3000, 90000, 5000, 9000),
                                         _tcp_read(now - 2000, 900, 200, 100),
                                         _tcp_read(now, 1800, 400, 200)])
    # after the reboot: 200 out, 100 retransmissions -> a third of the segments were repeats; the
    # pre-reboot counters are not subtracted
    assert "33% of TCP segments sent" in view.tcp_retrans_line(now)


def test_tcp_retrans_restarts_when_a_counter_goes_backwards(tmp_path, monkeypatch):
    # The probe once recorded the wrong columns; a counter that falls without a reboot is a
    # producer restart, and the span after it must not be differenced against the old scale.
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, [_tcp_read(now - 3000, 100000, 118000000, 96000000),
                                         _tcp_read(now - 1200, 100100, 96000000, 700000),
                                         _tcp_read(now, 101300, 96600000, 700400)])
    line = view.tcp_retrans_line(now)
    # after the reset: 600000 out, 400 retransmissions
    assert "0.067% of TCP segments sent in the last 20 min" in line


def test_tcp_retrans_restarts_when_only_the_retransmission_counter_goes_backwards(tmp_path, monkeypatch):
    # A corrected retransmission series can fall while OutSegs keeps rising. The step still
    # mixes two counter scales, so the span must restart there, not be differenced across it.
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, [_tcp_read(now - 3000, 100000, 100000, 118000000),
                                         _tcp_read(now - 1200, 100100, 100100, 700000),
                                         _tcp_read(now, 101300, 101300, 700400)])
    line = view.tcp_retrans_line(now)
    # after the reset: 1200 out, 400 retransmissions
    assert "25% of TCP segments sent in the last 20 min" in line, line


def test_tcp_retrans_is_unknown_without_the_counters(tmp_path, monkeypatch):
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, [_uplink_read(now - 1800, 100000, 1000),
                                         _uplink_read(now, 101800, 1300)])
    assert view.tcp_retrans_line(now).startswith("UNKNOWN (fewer than two TCP counter reads")
    _write_reads(tmp_path, monkeypatch, [_tcp_read(now - 300, 100000, 10000, 40000),
                                         _tcp_read(now, 100300, 11000, 41000)])
    assert view.tcp_retrans_line(now).startswith("UNKNOWN (under 10 min of TCP counters")


def test_tcp_retrans_marks_a_dead_producer_as_stale(tmp_path, monkeypatch):
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, [_tcp_read(now - 3000, 100000, 10000, 40000),
                                         _tcp_read(now - 1200, 101800, 11000, 41000)])
    assert "read 1200 s ago  STALE" in view.tcp_retrans_line(now)


def test_tcp_retrans_restarts_at_a_step_with_more_retransmissions_than_sends(tmp_path, monkeypatch):
    # The recorded 2026-12-11 18-20Z rows: every step had more retransmissions than sends, and the
    # line still showed 53% because it differenced the whole hour against its first read. Such a
    # step mixes two counter scales; the span starts after it.
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, [_tcp_read(now - 3000, 100000, 118000000, 95000000),
                                         _tcp_read(now - 1200, 101800, 110000, 700400),
                                         _tcp_read(now, 103600, 120000, 701000)])
    line = view.tcp_retrans_line(now)
    # after the restart: 10000 out, 600 retransmissions
    assert line.startswith("6% of TCP segments sent in the last 20 min")


def _hourly_tcp_reads(now, hourly_pairs):
    """Five-minute reads across the completed hours before `now`, one (out, retrans) step per hour.

    hourly_pairs is newest first: each pair is the segments sent and retransmitted in that hour.
    Counters accumulate oldest hour first, as the kernel's do.
    """
    reads = []
    out_total = retrans_total = 10_000_000
    ts = now - len(hourly_pairs) * 3600
    uptime = 1_000_000
    for out_hour, retrans_hour in reversed(hourly_pairs):
        for step in range(13):  # 13 reads an hour, five minutes apart
            reads.append(_tcp_read(ts, uptime, out_total + out_hour * step // 12,
                                   retrans_total + retrans_hour * step // 12))
            ts += 300
            uptime += 300
        out_total += out_hour
        retrans_total += retrans_hour
    return reads


def test_tcp_retrans_calls_a_share_far_above_the_earlier_hours_worse_than_usual(tmp_path, monkeypatch):
    now = 1_000_000.0
    # Earlier hours were calm (100 of 1,000,000 sent again); this hour is 100 times worse.
    _write_reads(tmp_path, monkeypatch, _hourly_tcp_reads(now, [(100_000, 20_000)] + [(1_000_000, 100)] * 3))
    line = view.tcp_retrans_line(now)
    assert "worse than usual (usual 0.01% over 3 earlier hours)" in line


def test_tcp_retrans_says_about_usual_when_the_hour_matches_the_earlier_ones(tmp_path, monkeypatch):
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, _hourly_tcp_reads(now, [(1_000_000, 2_000)] * 4))
    assert "about usual (0.2% over 3 earlier hours)" in view.tcp_retrans_line(now)


def test_tcp_retrans_names_a_share_many_times_the_usual_that_stays_under_the_alarm_floor(
        tmp_path, monkeypatch):
    now = 1_000_000.0
    # Earlier hours were calm (100 of 1,000,000 sent again); this hour is 20 times worse but
    # only 0.5 points above, under the alarm floor: it must not read "about usual".
    _write_reads(tmp_path, monkeypatch, _hourly_tcp_reads(now, [(990_000, 5_000)] + [(1_000_000, 100)] * 3))
    line = view.tcp_retrans_line(now)
    assert "higher than usual but under the alarm floor (usual 0.01% over 3 earlier hours)" in line
    assert "about usual" not in line
    assert "worse than usual" not in line


def test_tcp_retrans_has_no_usual_without_three_complete_hours(tmp_path, monkeypatch):
    now = 1_000_000.0
    _write_reads(tmp_path, monkeypatch, _hourly_tcp_reads(now, [(1_000_000, 2_000)] * 2))
    assert ", no usual yet" in view.tcp_retrans_line(now)

def test_tcp_retrans_names_a_client_coinciding_with_a_worse_hour(tmp_path, monkeypatch):
    now = 1_000_000.0
    reads = _hourly_tcp_reads(now, [(100_000, 20_000)] + [(1_000_000, 100)] * 3)
    for row in reads[-13:]:  # the newest (worse) hour only
        row["clients"] = [{"name": "guest-laptop"}]
    _write_reads(tmp_path, monkeypatch, reads)
    line = view.tcp_retrans_line(now)
    assert "worse than usual" in line
    assert ", coinciding with guest-laptop present" in line


def test_tcp_retrans_stays_bare_when_no_client_coincides(tmp_path, monkeypatch):
    now = 1_000_000.0
    reads = _hourly_tcp_reads(now, [(100_000, 20_000)] + [(1_000_000, 100)] * 3)
    for row in reads:  # present throughout: not an extra client for this hour
        row["clients"] = [{"name": "guest-laptop"}]
    _write_reads(tmp_path, monkeypatch, reads)
    line = view.tcp_retrans_line(now)
    assert "worse than usual" in line and "coinciding" not in line


def test_tcp_retrans_stays_bare_on_a_calm_hour_with_a_new_client(tmp_path, monkeypatch):
    now = 1_000_000.0
    reads = _hourly_tcp_reads(now, [(1_000_000, 2_000)] * 4)
    for row in reads[-13:]:
        row["clients"] = [{"name": "guest-laptop"}]
    _write_reads(tmp_path, monkeypatch, reads)
    line = view.tcp_retrans_line(now)
    assert "about usual" in line and "coinciding" not in line


def test_router_health_flags_the_self_limit(tmp_path, monkeypatch):
    now = 1_000_000.0
    row = {"ts": now, "ok": True, "clients": [], "router_load": {"load_1m": 1.4, "mem_available_mb": 300.0}}
    _router_log(tmp_path, monkeypatch, row)
    line = view.router_health_line(now)
    assert "load 1.40" in line and "over the self-limit" in line


def test_router_health_shows_the_skip_reason(tmp_path, monkeypatch):
    now = 1_000_000.0
    reason = "skipped: router over its self-limit at the last read (load 1.08 (5 min), free RAM 196 MB)"
    _router_log(tmp_path, monkeypatch, {"ts": now, "ok": False, "error": reason})
    line = view.router_health_line(now)
    assert line.startswith("UNKNOWN") and "skipped: router over its self-limit" in line


def test_router_health_keeps_the_last_real_load_after_a_skip(tmp_path, monkeypatch):
    now = 1_000_000.0
    real = {"ts": now - 1800, "ok": True, "clients": [], "router_load": {"load_5m": 0.31, "mem_available_mb": 207.0}}
    skip = {"ts": now, "ok": False, "error": "skipped: router over its self-limit at the last read"}
    _router_log(tmp_path, monkeypatch, real)
    with open(view.ROUTER_LOG, "a") as fh:
        fh.write(json.dumps(skip) + "\n")
    line = view.router_health_line(now)
    assert line.startswith("UNKNOWN") and "skipped: router over its self-limit" in line
    assert "last real load 0.31 (5 min), free RAM 207 MB, read 30 min ago" in line


def test_router_health_says_when_the_busy_hold_ends(tmp_path, monkeypatch):
    now = 1_000_000.0
    real = {"ts": now - 300, "ok": True, "clients": [], "router_load": {"load_5m": 1.9, "mem_available_mb": 226.0}}
    skip = {"ts": now, "ok": False, "error": "skipped: router over its self-limit at the last read"}
    _router_log(tmp_path, monkeypatch, real)
    with open(view.ROUTER_LOG, "a") as fh:
        fh.write(json.dumps(skip) + "\n")
    line = view.router_health_line(now)
    due = time.strftime("%H:%M", time.gmtime(now - 300 + view.network_router.COOLDOWN_S))
    assert line.startswith("UNKNOWN (router paused to spare it") and f"next read about {due} UTC" in line
    assert "skipped: router over its self-limit" in line


def test_router_health_unknown_without_numbers(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, {"ts": now, "ok": True, "clients": [], "router_load": None})
    assert view.router_health_line(now).startswith("UNKNOWN")


def test_router_health_names_the_busiest_process(tmp_path, monkeypatch):
    now = 1_000_000.0
    row = {"ts": now, "ok": True, "clients": [], "router_load": {"load_5m": 1.9, "mem_available_mb": 226.0},
           "router_top": {"command": "sing-box", "cpu_pct": 62.0}}
    _router_log(tmp_path, monkeypatch, row)
    line = view.router_health_line(now)
    assert "busiest sing-box 62% CPU" in line


def test_router_health_without_a_top_process_says_nothing_extra(tmp_path, monkeypatch):
    now = 1_000_000.0
    row = {"ts": now, "ok": True, "clients": [], "router_load": {"load_5m": 0.3, "mem_available_mb": 226.0},
           "router_top": None}
    _router_log(tmp_path, monkeypatch, row)
    line = view.router_health_line(now)
    assert "busiest" not in line and "load 0.30" in line



def test_router_health_after_a_skip_names_the_sampled_reads_process(tmp_path, monkeypatch):
    now = 1_000_000.0
    real = {"ts": now - 300, "ok": True, "clients": [], "router_load": {"load_5m": 1.9, "mem_available_mb": 226.0},
            "router_top": {"command": "sing-box", "cpu_pct": 62.0}}
    skip = {"ts": now, "ok": False, "error": "skipped: router over its self-limit at the last read"}
    _router_log(tmp_path, monkeypatch, real)
    with open(view.ROUTER_LOG, "a") as fh:
        fh.write(json.dumps(skip) + "\n")
    assert "busiest sing-box 62% CPU" in view.router_health_line(now)


def _load_rows(now, loads, step=300):
    rows = [{"ts": now - step * (len(loads) - 1 - i), "ok": True,
             "router_load": {"load_5m": load, "mem_available_mb": 220.0}}
            for i, load in enumerate(loads)]
    return rows


def test_router_health_counts_how_long_the_breach_has_lasted(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, _load_rows(now, [0.2] * 3 + [1.5] * 6))  # 25 minutes over
    line = view.router_health_line(now)
    assert "over the self-limit for 25 min" in line and "alarm at 30 min" in line


def test_router_health_drops_the_alarm_note_past_thirty_minutes(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, _load_rows(now, [1.5] * 7))  # 30 minutes over
    line = view.router_health_line(now)
    assert "over the self-limit for 30 min" in line and "alarm at" not in line


def test_router_health_forgets_a_breach_that_ended(tmp_path, monkeypatch):
    now = 1_000_000.0
    _router_log(tmp_path, monkeypatch, _load_rows(now, [1.5] * 4 + [0.2]))  # spike ended 0 min ago
    line = view.router_health_line(now)
    assert "within the self-limit" in line and "over the self-limit" not in line


def _web_rows(n, ms, ok=True, now=None):
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time()))
    return [{"at": at, "internet": {name: {"ok": ok, "total_ms": ms if ok else None}
                                    for name in ("gstatic", "cloudflare")}} for _ in range(n)]


def test_usuality_unknown_with_no_rows():
    assert view.usuality_line([]).startswith("UNKNOWN")


def test_usuality_unknown_with_too_few_samples():
    line = view.usuality_line(_web_rows(10, 300))
    assert line.startswith("UNKNOWN") and "10" in line and "120" in line


def test_usuality_flat_day_is_about_usual():
    line = view.usuality_line(_web_rows(200, 300))
    assert "about usual" in line and "median 300 ms vs typical 300 ms" in line


def test_usuality_names_the_window_it_measured_instead_of_saying_now():
    # The INTERNET lines show the newest probe; USUAL is the median of the last ten probes, which at
    # the probe cadence is about half an hour. A second "now" made the pane look self-contradictory.
    now = time.time()
    rows = []
    for i in range(200):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - (199 - i) * 204))  # ~3.4 min apart
        rows.append({"at": at, "internet": {name: {"ok": True, "total_ms": 300.0}
                                            for name in ("gstatic", "cloudflare")}})
    line = view.usuality_line(rows, now=now)
    assert "last 10 probes (31 min)" in line and " now " not in line


def test_usuality_window_span_is_the_samples_own_not_the_cadence():
    # Two failed probes inside the last ten good ones push the median's window out; the line must say so
    # rather than claim the ten probes covered the usual half hour.
    now = time.time()
    rows = []
    for i in range(200):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - (199 - i) * 204))
        ok = not (195 <= i <= 196)
        rows.append({"at": at, "internet": {name: {"ok": ok, "total_ms": 300.0 if ok else None}
                                            for name in ("gstatic", "cloudflare")}})
    line = view.usuality_line(rows, now=now)
    assert "last 10 probes (37 min)" in line


def test_usuality_uses_only_the_last_day_not_all_loaded_rows():
    # 240 rows ten minutes apart span 40 h; only the last day (300 ms) must shape the baseline.
    now = time.time()
    rows = []
    for age_steps in range(240):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - age_steps * 600))
        ms = 100.0 if age_steps >= 144 else 300.0  # older than a day: a misleading fast dip
        rows.append({"at": at, "internet": {name: {"ok": True, "total_ms": ms}
                                            for name in ("gstatic", "cloudflare")}})
    rows.reverse()  # probe.jsonl is oldest-first
    line = view.usuality_line(rows, now=now)
    assert "about usual" in line and "14 h of samples" in line
    assert "trend 24 h:" in line
    assert "over 1.7 d" not in line and "much slower" not in line


def test_usuality_span_is_labeled_as_samples_not_the_slowdown_duration():
    # The headline already says the slowdown lasted N min. A bare "over 24 h" in USUAL read as the
    # slowdown lasting a day, contradicting the line above it; that span is the sample window.
    now = time.time()
    rows = []
    for i in range(200):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - (199 - i) * 204))
        ms = 900.0 if i >= 190 else 300.0
        rows.append({"at": at, "internet": {name: {"ok": True, "total_ms": ms}
                                            for name in ("gstatic", "cloudflare")}})
    line = view.usuality_line(rows, now=now)
    assert f"{view.usuality_facts(rows, now)['base_span']} of samples" in line
    assert "slower than usual, over" not in line
    assert "much slower than usual over 24 h" not in line
    assert "over the last 31 min" in view.headline_state("OK", rows, now=now)


def test_usuality_baseline_label_names_the_baselines_own_span_not_the_loaded_day():
    # The typical drops the newest 60 good samples so a spike cannot inflate it. A 24 h day at the
    # real 204 s cadence leaves a baseline of about 21 h; the old label claimed the whole day.
    now = time.time()
    rows = _timed_phase_rows(423, now, 204, 40.0, 70.0)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["tls_ms"] = 200.0
            check["total_ms"] = 270.0

    facts = view.usuality_facts(rows, now=now)
    assert facts["span"] == "24 h" and facts["base_span"] == "21 h"
    usual = view.usuality_line(rows, now=now, facts=facts)
    phase = view.phase_line(rows, now=now, facts=facts)
    assert "21 h of samples" in usual and "24 h of samples" not in usual
    assert "trend 24 h:" in usual
    assert "21 h of samples" in phase and "24 h of samples" not in phase
    assert all(len(part) <= 172 for part in usual.split("\n"))
    assert all(len(part) <= 172 for part in phase.split("\n"))


def test_usuality_baseline_label_follows_a_web_gap_not_the_loaded_day():
    # Twelve hours of failed web checks leave the baseline covering only the good hours; its label
    # must follow those rows rather than the loaded window.
    now = time.time()
    rows = []
    for i in range(288):  # 300 s apart, a full day
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - (287 - i) * 300))
        ok = i >= 144
        slow = ok and i >= 278
        chk = {"ok": ok, "connect_ms": 40.0, "tls_ms": 200.0 if slow else 70.0,
               "total_ms": 270.0 if slow else 140.0}
        rows.append({"at": at, "internet": {name: dict(chk) for name in ("gstatic", "cloudflare")}})
    facts = view.usuality_facts(rows, now=now)
    assert facts["span"] == "24 h" and facts["base_span"] == "7 h"
    usual = view.usuality_line(rows, now=now, facts=facts)
    phase = view.phase_line(rows, now=now, facts=facts)
    assert "7 h of samples" in usual and "24 h of samples" not in usual
    assert "7 h of samples" in phase and "24 h of samples" not in phase


def test_usuality_recent_spike_is_slower_than_usual():
    rows = _web_rows(200, 300)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["total_ms"] = 450.0  # 1.5x the day's typical
    line = view.usuality_line(rows)
    assert "slower than usual" in line and "about usual" not in line


def test_usuality_big_spike_is_much_slower_than_usual():
    rows = _web_rows(200, 300)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["total_ms"] = 900.0  # 3x the day's typical
    assert "much slower than usual" in view.usuality_line(rows)


def _evening_rows(now, evening_ms, tonight_ms, other_ms=300.0):
    """Three days of rows at the real cadence ending inside the evening phase: earlier evenings at
    `evening_ms`, tonight's evening at `tonight_ms`, every other hour at `other_ms`."""
    rows = []
    for i in range(3 * 424):
        t = now - (3 * 424 - 1 - i) * 204
        hour = time.gmtime(t).tm_hour
        tonight = hour in range(18, 21) and (now - t) < 86400
        ms = tonight_ms if tonight else (evening_ms if hour in range(18, 21) else other_ms)
        rows.append({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)),
                     "internet": {name: {"ok": True, "total_ms": ms}
                                  for name in ("gstatic", "cloudflare")}})
    return rows


def _uneven_evening_rows(now, evening_ms, busy_ms, busy_copies=8):
    """Evenings at `evening_ms`, except one hour that is both slower and far more often sampled.

    A pooled median counts rows, so an hour holding most of the pool's samples sets it even when
    every other hour disagrees; the hourly-median baseline counts each hour once.
    """
    rows = []
    for i in range(3 * 424):
        t = now - (3 * 424 - 1 - i) * 204
        hour = time.gmtime(t).tm_hour
        ms = busy_ms if hour == 19 else (evening_ms if hour in range(18, 21) else 300.0)
        rows.append({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)),
                     "internet": {name: {"ok": True, "total_ms": ms}
                                  for name in ("gstatic", "cloudflare")}})
        if hour == 19:
            rows.extend(dict(rows[-1]) for _ in range(busy_copies))  # the slow hour measured far more often
    return rows


def test_ordinary_evening_is_about_usual_for_the_evening(monkeypatch):
    # Evenings run structurally elevated (the retained rows' evening median is about 1.3x the
    # pooled day median), so the pooled baseline read "slower than usual" on every ordinary
    # evening. The typical must come from the evenings' own samples. The clock is frozen to the
    # rows' own moment, or `age` reads them a year stale.
    now = 1_795_113_900  # 2025-11-19T19:30:00Z, inside the evening phase
    monkeypatch.setattr(time, "time", lambda: now)
    rows = _evening_rows(now, evening_ms=480.0, tonight_ms=500.0)
    line = view.usuality_line(rows, now=now)
    assert "typical 480 ms" in line and "of evenings" in line and "about usual" in line
    assert "slower than usual" not in line
    assert view.headline_state("OK", rows, now=now) == "OK"


def test_evening_baseline_counts_each_hour_once(monkeypatch):
    # One busy hour sampled twice as often must not drag the evening's typical: the baseline is the
    # median of the hours' own medians, so two of three ordinary hours decide it.
    now = 1_795_113_900  # 2025-11-19T19:30:00Z, inside the evening phase
    monkeypatch.setattr(time, "time", lambda: now)
    rows = _uneven_evening_rows(now, evening_ms=480.0, busy_ms=900.0)
    facts = view.usuality_facts(rows, now=now)
    assert facts["clock_base"] == 480.0


def test_slow_evening_flags_against_the_evenings_own_baseline(monkeypatch):
    # A genuinely slow evening must still flag, and tonight's own slow samples must not calibrate
    # the baseline they are judged against: the pool is earlier evenings.
    now = 1_795_113_900  # 2025-11-19T19:30:00Z, inside the evening phase
    monkeypatch.setattr(time, "time", lambda: now)
    rows = _evening_rows(now, evening_ms=480.0, tonight_ms=1300.0)
    line = view.usuality_line(rows, now=now)
    assert "typical 480 ms" in line and "of evenings" in line and "much slower than usual" in line
    assert "for the evening" in view.headline_state("OK", rows, now=now)


def test_thin_evening_support_falls_back_to_the_day_comparison(monkeypatch):
    # One day of rows holds only about three hours of evening samples; with no evening baseline
    # the comparison falls back to the pooled day median, labelled "of samples", and the headline
    # does not claim an evening it has no samples for.
    now = 1_795_113_900  # 2025-11-19T19:30:00Z, inside the evening phase
    monkeypatch.setattr(time, "time", lambda: now)
    rows = _evening_rows(now, evening_ms=450.0, tonight_ms=450.0)[-424:]  # the last day only
    facts = view.usuality_facts(rows, now=now)
    line = view.usuality_line(rows, now=now, facts=facts)
    assert facts["clock_base"] is None
    assert "of samples" in line and "of evenings" not in line
    assert "for the evening" not in view.headline_state("OK", rows, now=now, facts=facts)


def _busy_window_rows(now, busy_ms, tonight_ms, other_ms=300.0):
    """Three days at the real cadence ending inside the 16-20h busy window, independent of the
    view's phase constant: earlier busy hours at `busy_ms`, tonight's busy hours at `tonight_ms`,
    every other hour at `other_ms`. Building the data from the measured peak keeps this a test of
    the constant, not a restatement of it.
    """
    rows = []
    for i in range(3 * 424):
        t = now - (3 * 424 - 1 - i) * 204
        hour = time.gmtime(t).tm_hour
        busy = 16 <= hour <= 20
        tonight = busy and (now - t) < 86400
        ms = tonight_ms if tonight else (busy_ms if busy else other_ms)
        rows.append({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)),
                     "internet": {name: {"ok": True, "total_ms": ms}
                                  for name in ("gstatic", "cloudflare")}})
    return rows


def test_busy_peak_hours_get_the_busy_baseline_not_the_day(monkeypatch):
    # The retained day's web-latency peak is 16-18h UTC (609/671/562 ms), not 18-20h. With an
    # 18-20h-only phase an ordinary 17h was judged against the quiet day median and read
    # "slower than usual" every day at the busiest hour. The phase must cover the peak hours.
    now = 1_795_106_700  # 2025-11-19T17:30:00Z, inside the 16-20h busy window
    monkeypatch.setattr(time, "time", lambda: now)
    rows = _busy_window_rows(now, busy_ms=650.0, tonight_ms=680.0)
    assert "of evenings" in view.usuality_line(rows, now=now)
    assert view.headline_state("OK", rows, now=now) == "OK"


def test_slow_peak_hour_still_flags_against_the_busy_baseline(monkeypatch):
    # Widening the phase must not silence a genuine slowdown at the peak: tonight's own slow samples
    # still flag against the earlier busy hours, and the headline says "for the evening".
    now = 1_795_106_700  # 2025-11-19T17:30:00Z
    monkeypatch.setattr(time, "time", lambda: now)
    rows = _busy_window_rows(now, busy_ms=650.0, tonight_ms=1400.0)
    line = view.usuality_line(rows, now=now)
    assert "typical 650 ms" in line and "of evenings" in line and "much slower than usual" in line
    assert "for the evening" in view.headline_state("OK", rows, now=now)


def test_non_evening_hours_keep_the_pooled_typical():
    # Outside the evening phase the pooled wording stays as it was.
    noon = 1_795_003_200  # 2025-11-18T12:00:00Z
    line = view.usuality_line(_web_rows(200, 300, now=noon), now=noon)
    assert "vs typical 300 ms" in line and "evening" not in line


def test_usuality_excludes_failed_web_checks_from_the_baseline():
    rows = _web_rows(200, 300)
    for row in rows[:50]:
        for check in row["internet"].values():
            check["ok"] = False
            check["total_ms"] = None
    line = view.usuality_line(rows)
    assert not line.startswith("UNKNOWN") and "300 ms" in line


def test_usuality_marks_a_stale_last_probe():
    rows = _web_rows(200, 300)
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
    rows[-1]["at"] = old
    assert "STALE" in view.usuality_line(rows)


def _host_rows(n_busy, n_calm, busy_ms, calm_ms):
    """Probe rows with a CPU-wait reading, the busy one newest (the line reads the newest row).

    The newest busy row carries a slow page, which is what makes the line ask the question at all;
    the recorded rows around it are what it answers with."""
    rows = []
    for i in range(n_busy + n_calm):
        busy = i >= n_calm
        ms = busy_ms if busy else calm_ms
        rows.append({"host": {"cpu_some10": 80.0 if busy else 5.0, "io_some10": 1.0},
                     "internet": {"gstatic": {"ok": True, "total_ms": ms}}})
    return rows


def test_host_busy_blames_the_host_only_when_busy_probes_really_are_slower():
    line = view.host_busy_line(_host_rows(40, 200, 1800.0, 300.0))
    assert "SLOW HERE: busy host, pages 1800 ms vs 300 ms calm, likely this machine" in line


def test_host_busy_does_not_blame_the_host_when_busy_probes_are_no_slower():
    # The newest page is slow, so the line asks; the busy-host median is not above the calm one.
    rows = _host_rows(40, 200, 700.0, 840.0)
    rows[-1]["internet"]["gstatic"]["total_ms"] = 1600.0
    line = view.host_busy_line(rows)
    assert "SLOW HERE: busy host, but pages 700 ms vs 840 ms calm, so not the host alone" in line


def test_host_busy_says_it_cannot_tell_with_too_few_busy_probes():
    line = view.host_busy_line(_host_rows(5, 200, 1800.0, 300.0))
    assert "too few busy probes to tell if it is the cause" in line


def test_host_busy_stays_quiet_on_a_fast_probe():
    line = view.host_busy_line(_host_rows(40, 200, 300.0, 300.0))
    assert "SLOW HERE" not in line
    assert "CPU waiting" in line


def test_headline_names_a_sustained_slowdown_without_changing_the_verdict(monkeypatch):
    # Pinned outside the evening hours and with the clock frozen: during them the typical is the
    # evening's own and the headline adds "for the evening" (its own test below). `age` reads the
    # real clock, so it must be frozen to the same pinned moment or every row reads stale.
    noon = 1_795_003_200  # 2025-11-18T12:00:00Z
    monkeypatch.setattr(time, "time", lambda: noon)
    rows = _web_rows(200, 300, now=noon)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["total_ms"] = 900.0  # 3x the day's typical, as the USUAL line would see it
    assert view.headline_state("OK", rows, now=noon) == "OK, but much slower than usual over the last 10 probes"
    assert "much slower than usual" in view.usuality_line(rows, now=noon)


def test_headline_uses_the_probes_own_times_for_the_window():
    now = time.time()
    rows = []
    for i in range(200):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - (199 - i) * 204))
        ms = 900.0 if i >= 190 else 300.0
        rows.append({"at": at, "internet": {name: {"ok": True, "total_ms": ms}
                                            for name in ("gstatic", "cloudflare")}})
    assert "much slower than usual over the last 31 min" in view.headline_state("OK", rows, now=now)


def test_headline_leaves_down_unknown_short_and_stale_states_alone():
    rows = _web_rows(200, 300)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["total_ms"] = 900.0
    assert view.headline_state("DOWN: router answers", rows) == "DOWN: router answers"
    assert view.headline_state("UNKNOWN (no fresh probe)", rows) == "UNKNOWN (no fresh probe)"
    assert view.headline_state("OK", _web_rows(10, 300)) == "OK"  # no baseline yet
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
    rows[-1]["at"] = old
    assert view.headline_state("OK", rows) == "OK"  # stale is never a calm claim about slowness


def test_day_spark_buckets_the_day_and_handles_empty():
    assert len(view.day_spark([300.0] * 200)) == view.USUAL_BUCKETS
    assert view.day_spark([]) == "(no data)"


def test_day_spark_draws_a_dead_stretch_as_a_gap_not_skipped():
    # A middle stretch of failed checks must keep its place on the trend, not close up.
    line = view.day_spark([300.0] * 100 + [None] * 100 + [600.0] * 200)
    assert len(line) == view.USUAL_BUCKETS
    assert "·" in line and line.index("·") > 0 and line.rindex("·") < len(line) - 1
    assert view.day_spark([None] * 50) == "(no data)"


def test_probe_cadence_is_measured_not_a_fixed_minute_claim():
    rows = [{"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(i * 180))} for i in range(5)]
    line = view.probe_age_line(rows, 220, 40)
    assert "probes about 3.0 min apart" in line
    assert "one probe a minute" not in line


def test_usual_trend_names_its_day_window_not_the_default_40_probes():
    # The header's default is "last 40 probes"; day_spark buckets a whole day of samples into 40
    # means. Without its own label a day-long latency ramp reads as a two-hour ramp.
    now = time.time()
    rows = []
    for i in range(200):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - (199 - i) * 204))
        rows.append({"at": at, "internet": {name: {"ok": True, "total_ms": 300.0}
                                            for name in ("gstatic", "cloudflare")}})
    line = view.usuality_line(rows, now=now)
    assert f"trend {view.usuality_facts(rows, now)['span']}:" in line
    assert "trend: " not in line


def test_header_says_a_wider_sparkline_window_is_labelled():
    rows = [{"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(i * 180))} for i in range(5)]
    line = view.probe_age_line(rows, 220, 40)
    assert "sparklines = last 40 probes unless labelled" in line


def test_probe_cadence_follows_a_slow_producer():
    rows = [{"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(i * 600))} for i in range(5)]
    assert "probes about 10.0 min apart" in view.probe_age_line(rows, 700, 40)


def test_probe_cadence_unknown_without_usable_timestamps():
    assert view.probe_cadence_phrase([]) == "probe cadence UNKNOWN"
    assert view.probe_cadence_phrase([{"at": "not-a-time"}]) == "probe cadence UNKNOWN"


def test_probe_header_marks_a_dead_producer_stale_not_just_old():
    # The per-site rows keep their last numbers and "failed in last 40: 0" after the producer dies;
    # the header is the only line governing all of them, so it must say STALE, not only count seconds.
    rows = [{"at": "2026-11-20T01:00:00Z"}] * 5
    fresh = view.probe_age_line(rows, 20, 40)
    stale = view.probe_age_line(rows, view.STALE_S + 60, 40)
    assert "STALE" not in fresh
    assert "last probe: 360s ago" in stale
    assert "STALE" in stale


def test_probe_header_with_no_timestamp_is_unknown_not_stale_calm():
    line = view.probe_age_line([{"at": "not-a-time"}], None, 40)
    assert "last probe: never" in line
    assert "STALE" not in line


def test_probe_header_names_unreadable_log_lines_as_not_calm():
    # A line with no readable row is invisible in every row after it; the header is the one place
    # that says the log is not whole.
    rows = [{"at": "2026-11-20T01:00:00Z"}] * 5
    line = view.probe_age_line(rows, 20, 40, skipped=2)
    assert "2 unreadable log lines skipped, not calm" in line
    assert "unreadable" not in view.probe_age_line(rows, 20, 40)
    assert "1 unreadable log line skipped" in view.probe_age_line(rows, 20, 40, skipped=1)


def test_probe_header_names_rows_kept_from_damaged_lines():
    # A NUL run in front of a row is damage the reader should see, and the row behind it is a real
    # reading: the header says it was kept, and the phrase survives an 80-column pane.
    rows = [{"at": "2026-11-20T01:00:00Z"}] * 5
    assert "2 rows kept from lines damaged at a restart" in view.probe_age_line(rows, 20, 40, holes=2)
    assert "1 row kept from lines damaged at a restart" in view.probe_age_line(rows, 20, 40, holes=1)
    assert "kept" not in view.probe_age_line(rows, 20, 40)
    narrow = view._fit_pane([view.probe_age_line(rows, 20, 40, holes=2)], max_cols=80)[0]
    assert "2 rows kept from lines damaged at a restart" in narrow


def test_decoder_keeps_the_row_behind_nul_bytes():
    # Live 2026-12-18: probe.jsonl held two lines that began with ~300 NUL bytes followed by a
    # complete, valid row. Dropping them lost two real readings.
    good = '{"at": "2026-12-18T00:00:00Z"}'
    text = "\n".join([good, "\x00" * 20 + good, "", good])
    rows = view.nb.decode_rows(text)
    assert len(rows) == 3 and view.nb.NUL_HOLES[0] == 1 and view.nb.SKIPPED_LINES[0] == 0
    # A NUL line with no row behind it is still lost, and counted as skipped.
    view.nb.decode_rows("\x00" * 20 + "\n" + good)
    assert view.nb.SKIPPED_LINES[0] == 1 and view.nb.NUL_HOLES[0] == 1
    # A line that is wrong another way is skipped, not called a hole.
    view.nb.decode_json_lines(good + "\nnot json\n")
    assert view.nb.SKIPPED_LINES[0] == 1 and view.nb.NUL_HOLES[0] == 0
    view.nb.decode_rows(good)
    assert view.nb.SKIPPED_LINES[0] == 0 and view.nb.NUL_HOLES[0] == 0  # each call counts its own

def _phase_rows(count, connect, tls, hour, day=10):
    """Probes at a fixed UTC clock hour carrying all three phases; baselines read the hour from `at`."""
    at = f"2026-11-{day:02d}T{hour:02d}:00:00Z"
    return [{"at": at, "internet": {name: {"ok": True, "connect_ms": connect, "tls_ms": tls,
                                            "total_ms": tls + 72.0}
                                    for name in ("gstatic", "cloudflare")}} for _ in range(count)]


def _fresh_phase_row(connect, tls):
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {"at": at, "internet": {name: {"ok": True, "connect_ms": connect, "tls_ms": tls,
                                          "total_ms": tls + 72.0}
                                   for name in ("gstatic", "cloudflare")}}


def test_dns_line_explains_why_the_connect_time_below_can_be_smaller():
    line = view.dns_line([{"dns_ms": 73.3}])
    assert "73 ms" in line
    assert "the connect time below includes a lookup; cached answers are faster" in line
    assert len(line) <= 172  # the pane is 172 columns; a wrapped explanation is unreadable


def test_dns_line_is_unknown_when_the_probe_did_not_measure_lookup_time():
    line = view.dns_line([{"dns_ms": None}])
    assert "UNKNOWN" in line
    assert "cached answers are faster" in line


def test_dns_line_names_a_lookup_far_above_the_earlier_median_even_below_the_absolute_bar():
    """~380 ms is 5x the usual ~70 ms but under SLOW_DNS_MS, so the absolute bar alone stays quiet."""
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    data = [{"dns_ms": 70.0} for _ in range(80)] + [{"at": at, "dns_ms": 380.0}]
    line = view.dns_line(data)
    assert "5.4x usual 70 ms" in line
    assert len(line) <= 172


def test_dns_line_keeps_quiet_when_the_newest_lookup_is_about_usual():
    data = [{"dns_ms": 70.0} for _ in range(80)] + [{"dns_ms": 72.0}]
    assert "usual" not in view.dns_line(data)


def test_dns_line_does_not_compare_before_it_has_a_baseline():
    assert "usual" not in view.dns_line([{"dns_ms": 70.0}, {"dns_ms": 380.0}])


def test_phase_line_splits_reaching_the_site_from_the_handshake():
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)])
    assert "reaching the site 70 ms" in line and "secure handshake 830 ms" in line
    assert "rest of page 72 ms" in line
    assert "last probe" in line


def test_phase_line_names_the_lookup_inside_reaching_the_site_when_measured():
    row = _fresh_phase_row(70.0, 900.0)
    for name in ("gstatic", "cloudflare"):
        row["internet"][name]["lookup_ms"] = 68.0
    line = view.phase_line([row])
    assert "reaching the site 70 ms (name lookup 68 ms of it)" in line
    assert "secure handshake 830 ms" in line


def test_phase_line_reads_unchanged_without_a_lookup_field():
    assert "(name lookup" not in view.phase_line([_fresh_phase_row(70.0, 900.0)])


def test_phase_line_names_both_hosts_when_one_handshake_stalls():
    row = _fresh_phase_row(70.0, 900.0)
    row["internet"]["gstatic"]["tls_ms"] = 299.0
    row["internet"]["gstatic"]["total_ms"] = 371.0
    row["internet"]["cloudflare"]["tls_ms"] = 1262.0
    row["internet"]["cloudflare"]["total_ms"] = 1334.0
    line = view.phase_line([row])
    assert "secure handshake 710 ms" in line  # keep the mean; the split explains it
    assert "\n                handshakes: gstatic 229 ms, cloudflare 1192 ms (cloudflare slower)" in line


def test_phase_line_names_the_slow_host_in_either_direction():
    row = _fresh_phase_row(70.0, 900.0)
    row["internet"]["gstatic"]["tls_ms"] = 1262.0
    row["internet"]["gstatic"]["total_ms"] = 1334.0
    row["internet"]["cloudflare"]["tls_ms"] = 299.0
    row["internet"]["cloudflare"]["total_ms"] = 371.0
    assert "(gstatic slower)" in view.phase_line([row])


def test_phase_line_has_no_split_when_hosts_track_each_other():
    assert "handshakes:" not in view.phase_line([_fresh_phase_row(70.0, 300.0)])


def test_phase_line_has_no_split_when_one_host_did_not_answer():
    row = _fresh_phase_row(70.0, 300.0)
    row["internet"]["gstatic"] = {"ok": False, "tls_ms": None}
    line = view.phase_line([row])
    assert not line.startswith("UNKNOWN") and "handshakes:" not in line


def test_phase_line_split_needs_both_a_ratio_and_a_gap():
    row = _fresh_phase_row(70.0, 300.0)
    row["internet"]["gstatic"]["tls_ms"] = 190.0
    row["internet"]["gstatic"]["total_ms"] = 262.0
    row["internet"]["cloudflare"]["tls_ms"] = 210.0  # 1.1x, 20 ms apart
    row["internet"]["cloudflare"]["total_ms"] = 282.0
    assert "handshakes:" not in view.phase_line([row])
    row["internet"]["cloudflare"]["tls_ms"] = 385.0  # 2.03x but only 195 ms apart
    row["internet"]["cloudflare"]["total_ms"] = 457.0
    assert "handshakes:" not in view.phase_line([row])
    row["internet"]["cloudflare"]["tls_ms"] = 400.0  # 2.1x and 210 ms apart
    row["internet"]["cloudflare"]["total_ms"] = 472.0
    assert "handshakes:" in view.phase_line([row])


def test_phase_line_is_unknown_for_a_stale_probe():
    row = _fresh_phase_row(70.0, 900.0)
    row["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
    assert view.phase_line([row]).startswith("UNKNOWN")


def test_phase_line_is_unknown_when_the_probe_did_not_measure_the_phases():
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    row = {"at": at, "internet": {name: {"ok": True, "total_ms": 300.0}
                                  for name in ("gstatic", "cloudflare")}}
    line = view.phase_line([row])
    assert line.startswith("UNKNOWN") and "did not measure all three phases" in line


def test_phase_line_is_unknown_when_both_checks_failed():
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    row = {"at": at, "internet": {name: {"ok": False, "connect_ms": None, "tls_ms": None}
                                  for name in ("gstatic", "cloudflare")}}
    assert view.phase_line([row]).startswith("UNKNOWN")


def test_phase_line_is_unknown_without_rows():
    assert view.phase_line([]).startswith("UNKNOWN")


def test_phase_line_reports_the_night_and_evening_handshake_baselines():
    rows = _phase_rows(80, 70.0, 270.0, hour=2) + _phase_rows(80, 70.0, 460.0, hour=19)
    rows.append(_fresh_phase_row(70.0, 300.0))
    line = view.phase_line(rows)
    assert "nights ~200" in line and "evenings ~390" in line
    assert not line.startswith("UNKNOWN")


def test_phase_line_uses_long_retained_handshake_history_for_its_usual_value():
    # The baseline is pinned to one UTC hour, so the assertion does not depend on the hour the
    # suite runs at: a window straddling both dayparts prints the night/evening label instead of
    # the pooled span, and CI failed on exactly that at 9ab46282.
    now = time.time()
    baseline = _timed_phase_rows(200, now - 86400, 86400 // 200, 70.0, 290.0)
    recent = _timed_phase_rows(10, now, 204, 70.0, 900.0)
    line = view.phase_line(recent, now=now, baseline_data=baseline)
    assert "handshake usually 220 ms" in line
    assert "of samples" in line
    assert "handshake usually 830 ms" not in line


def test_phase_line_names_the_direct_path_only_when_the_tunnel_is_clearly_slower():
    # The direct WAN handshake to ordinary hosts is now measured every 2 h by the endpoint-rtt
    # producer in the same read-only router pass, while the exit endpoint's own handshake
    # (outside the tunnel) is measured beside it, so a handshake several times the direct figure
    # is the endpoint's answer, and a person cannot tell that from an ISP problem by the number
    # alone.
    now = time.time()
    stamp = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now - 600))
    rows = [{"at": stamp, "handshake_ms": 834.0}]
    direct = [{"at": stamp, "host": "www.gstatic.com", "handshake_ms": 141.0}]
    slow = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rows,
                           direct_rows=direct)
    assert "direct 141 ms (gstatic, 10 min ago)" in slow
    assert "exit endpoint's own handshake, measured 10 min ago, was 834 ms" in slow
    assert "so the endpoint is the slow leg" in slow
    assert "tunnel is the slow leg" not in slow
    ordinary = view.phase_line([_fresh_phase_row(70.0, 250.0)], now=now, endpoint_rows=rows,
                               direct_rows=direct)
    assert "direct 141 ms" not in ordinary
    assert all(len(part) <= 172 for part in slow.split("\n"))


def test_phase_line_direct_path_reading_age_and_unknown():
    now = time.time()

    def stamp(age_s):
        return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now - age_s))

    rows = [{"at": stamp(600), "handshake_ms": 834.0}]
    # Two hosts answered: the clause prints the median of the newest batch and names the count,
    # not two unrelated per-host figures or one old host's number standing in for the path.
    both = [{"at": stamp(1200), "host": "www.gstatic.com", "handshake_ms": 141.0},
            {"at": stamp(1200), "host": "www.cloudflare.com", "handshake_ms": 119.0}]
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rows,
                           direct_rows=both)
    assert "direct 130 ms (2 hosts, 20 min ago)" in line
    # One host timing out leaves the answered one as the direct figure.
    partial = [{"at": stamp(1200), "host": "www.gstatic.com", "handshake_ms": 141.0},
               {"at": stamp(1200), "host": "www.cloudflare.com", "handshake_ms": None}]
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rows,
                           direct_rows=partial)
    assert "direct 141 ms (gstatic, 20 min ago)" in line
    # A stale or all-unanswered direct batch is UNKNOWN, never a calm old number.
    stale = [{"at": stamp(5 * 3600), "host": "www.gstatic.com", "handshake_ms": 141.0}]
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rows,
                           direct_rows=stale)
    assert "direct UNKNOWN (no reading in 2.5 h)" in line
    none_answered = [{"at": stamp(600), "host": "www.gstatic.com", "handshake_ms": None}]
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rows,
                           direct_rows=none_answered)
    assert "direct UNKNOWN (no reading in 2.5 h)" in line
    assert "141" not in line and "130" not in line


def test_phase_line_endpoint_handshake_names_its_usual_from_same_target_reads():
    # The newest endpoint handshake alone cannot say whether the endpoint is always this slow or
    # just became slow; earlier reads of the same address give the usual figure, and a rotated-out
    # address's reads must not set it.
    now = time.time()

    def stamp(age_s):
        return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now - age_s))

    rows = [
        {"at": stamp(600), "target": "144.225.67.241", "handshake_ms": 800.0},
        {"at": stamp(2 * 3600 + 10), "target": "144.225.67.241", "handshake_ms": 700.0},
        {"at": stamp(4 * 3600 + 10), "target": "144.225.67.241", "handshake_ms": 900.0},
        {"at": stamp(6 * 3600 + 10), "target": "144.225.67.241", "handshake_ms": 1200.0},
        {"at": stamp(8 * 3600 + 10), "target": "198.51.100.7", "handshake_ms": 150.0},
    ]
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rows)
    assert "was 800 ms (usually 900 ms; 3 reads), so the endpoint is the slow leg" in line
    assert "150" not in line
    rotated = [{"at": stamp(600), "target": "198.51.100.7", "handshake_ms": 700.0}] + rows[1:]
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rotated)
    assert "(usually" not in line
    assert all(len(part) <= 172 for part in line.split("\n"))


def test_phase_line_does_not_blame_the_endpoint_when_its_own_handshake_is_fast():
    # A fast endpoint handshake beside a slow page handshake must not read as "the endpoint is the
    # slow leg": the newest value (170 ms, under twice the 200 ms direct path) contradicts it,
    # even when earlier same-target reads were slow.
    now = time.time()

    def stamp(age_s):
        return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now - age_s))

    rows = [
        {"at": stamp(600), "target": "144.225.67.241", "handshake_ms": 170.0},
        {"at": stamp(2 * 3600 + 10), "target": "144.225.67.241", "handshake_ms": 800.0},
        {"at": stamp(4 * 3600 + 10), "target": "144.225.67.241", "handshake_ms": 900.0},
        {"at": stamp(6 * 3600 + 10), "target": "144.225.67.241", "handshake_ms": 700.0},
    ]
    direct = [{"at": stamp(600), "host": "www.gstatic.com", "handshake_ms": 141.0}]
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rows,
                           direct_rows=direct)
    assert "was 170 ms (usually 800 ms; 3 reads)" in line
    assert "not the slow leg now" in line
    assert "endpoint is the slow leg" not in line
    assert all(len(part) <= 172 for part in line.split("\n"))
    bare = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=rows[:1],
                           direct_rows=direct)
    assert "was 170 ms" in bare and "not the slow leg now" in bare
    assert "(usually" not in bare


def test_phase_line_endpoint_handshake_unknown_when_missing_or_stale():
    now = time.time()
    slow_no_rows = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now, endpoint_rows=[])
    assert "direct UNKNOWN (no reading in 2.5 h)" in slow_no_rows
    assert "exit endpoint's own handshake is UNKNOWN" in slow_no_rows
    assert "endpoint is the slow leg" not in slow_no_rows
    old = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now - 5 * 3600))
    stale = view.phase_line([_fresh_phase_row(70.0, 900.0)], now=now,
                            endpoint_rows=[{"at": old, "handshake_ms": 800.0}])
    assert "exit endpoint's own handshake is UNKNOWN" in stale
    assert "last measured 5 h ago at 800 ms" in stale
    assert "endpoint is the slow leg" not in stale


def test_phase_line_phases_sum_to_the_page_total():
    line = view.phase_line([_fresh_phase_row(70.0, 900.0)])
    assert "reaching the site 70 ms, secure handshake 830 ms, rest of page 72 ms" in line
    assert "secure handshake 900 ms" not in line  # curl's cumulative appconnect is not a phase


def test_phase_line_is_unknown_when_a_checkpoint_is_reversed():
    row = _fresh_phase_row(70.0, 900.0)
    row["internet"]["gstatic"]["total_ms"] = 800.0  # before the handshake finished
    row["internet"]["cloudflare"]["total_ms"] = 800.0
    assert view.phase_line([row]).startswith("UNKNOWN")


def test_phase_line_drops_a_baseline_it_cannot_support():
    rows = _phase_rows(10, 70.0, 270.0, hour=2)  # ten night rows, far under PHASE_BASELINE_MIN
    rows.append(_fresh_phase_row(70.0, 300.0))
    line = view.phase_line(rows)
    assert line.startswith("reaching the site")
    assert "nights" not in line and "evenings" not in line
    assert "too few probes" in line


def _timed_phase_rows(n, now, step, connect, tls, body=70.0):
    """Rows spaced `step` seconds ending at `now`, each with all three curl checkpoints."""
    rows = []
    for i in range(n):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - (n - 1 - i) * step))
        rows.append({"at": at, "internet": {name: {"ok": True, "connect_ms": connect,
                                                   "tls_ms": tls, "total_ms": tls + body}
                                            for name in ("gstatic", "cloudflare")}})
    return rows


def test_phase_line_names_the_phase_behind_a_sustained_slowdown():
    # The newest probe can be ordinary while the ten-probe median stays slow; the phase line must
    # use the same window and baseline as USUAL so the reader can see what moved.
    now = time.time()
    rows = _timed_phase_rows(200, now, 204, 70.0, 290.0)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["tls_ms"] = 445.0  # handshake 375 ms instead of the usual 220 ms
            check["total_ms"] = 515.0
    line = view.phase_line(rows, now=now)
    facts = view.usuality_facts(rows, now=now)
    assert "slowdown is in the secure handshake: last 10 probes (31 min) 375 ms" in line
    # The typical is the day's baseline, not the ten-probe recent window beside it; both lines must
    # say so, or a reader carries "31 min" onto the typical figures.
    assert f"vs typical 220 ms ({facts['base_span']} of samples)" in line
    assert "median 515 ms vs typical 360 ms" in view.usuality_line(rows, now=now, facts=facts)
    assert all(len(part) <= 172 for part in line.split("\n"))  # the pane is 172 columns


def test_slowdown_brief_names_the_phase_a_narrow_pane_would_lose():
    # At 80x24 WHERE TIME GOES is cut every frame, so a reader saw "much slower
    # than usual" with no hint which leg moved. The brief keeps the same phase
    # as the note, in a clause short enough to survive the row's shortening.
    now = time.time()
    rows = _timed_phase_rows(200, now, 204, 70.0, 290.0)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["tls_ms"] = 445.0
            check["total_ms"] = 515.0
    facts = view.usuality_facts(rows, now=now)
    brief = view._slowdown_brief(facts)
    assert brief.startswith("secure handshake: 375 ms vs usual ")
    assert "slowdown is in the secure handshake" in view._slowdown_note(facts)
    assert len("  SLOW PHASE    " + brief) <= 80


def test_slowdown_brief_is_silent_without_a_flagged_slowdown():
    now = time.time()
    facts = view.usuality_facts(_timed_phase_rows(200, now, 204, 70.0, 290.0), now=now)
    assert view._slowdown_brief(facts) == ""


def test_slowdown_brief_says_unknown_when_the_phases_are_too_thin():
    # A flagged slowdown with one measured recent probe must not be turned into
    # a phase claim; the brief says UNKNOWN, the same as the note.
    now = time.time()
    rows = _timed_phase_rows(200, now, 204, 70.0, 290.0)
    for row in rows[-10:-1]:
        for check in row["internet"].values():
            for field in ("connect_ms", "tls_ms"):
                check.pop(field, None)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["tls_ms"] = 445.0
            check["total_ms"] = 515.0
    facts = view.usuality_facts(rows, now=now)
    assert facts["compare"] not in (None, "about usual")
    assert facts["phase_support"] == 1
    assert view._slowdown_brief(facts) == "phase UNKNOWN"
    assert "slowdown phase UNKNOWN" in view._slowdown_note(facts)


def test_phase_line_has_no_slowdown_note_when_the_page_is_usual():
    now = time.time()
    line = view.phase_line(_timed_phase_rows(200, now, 204, 70.0, 290.0), now=now)
    assert "slowdown is in" not in line


def test_phase_line_has_no_slowdown_note_when_no_phase_dominates():
    now = time.time()
    rows = _timed_phase_rows(200, now, 204, 70.0, 290.0)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["connect_ms"] = 100.0   # +30 ms reaching
            check["tls_ms"] = 350.0       # handshake 250 ms instead of 220 (+30)
            check["total_ms"] = 450.0     # +30 ms reply
    assert "slower than usual" in view.usuality_line(rows, now=now)
    assert "slowdown is in" not in view.phase_line(rows, now=now)


def test_phase_line_has_no_slowdown_note_without_measured_phases():
    rows = _web_rows(200, 300)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["total_ms"] = 900.0
    line = view.phase_line(rows)
    assert line.startswith("UNKNOWN") and "slowdown is in" not in line


def _total_only_row(row, total_ms):
    """Keep a web sample but remove every phase checkpoint from a probe row."""
    for check in row["internet"].values():
        check.pop("connect_ms", None)
        check.pop("tls_ms", None)
        check["total_ms"] = total_ms


def test_phase_line_reports_unknown_support_when_one_recent_probe_has_phases():
    # A field review reproduced a claim of a ten-probe handshake median from one measured probe.
    # USUAL can still flag the slowdown; the attribution must not pretend to ten observations.
    now = time.time()
    rows = _timed_phase_rows(200, now, 204, 70.0, 290.0)
    for row in rows[-10:-1]:
        _total_only_row(row, 700.0)
    for check in rows[-1]["internet"].values():
        check["tls_ms"] = 600.0
        check["total_ms"] = 700.0
    facts = view.usuality_facts(rows, now=now)
    assert facts["phase_support"] == 1
    assert "slower than usual" in view.usuality_line(rows, now=now, facts=facts)
    line = view.phase_line(rows, now=now, facts=facts)
    assert "slowdown is in" not in line
    assert ("slowdown phase UNKNOWN (phases measured on 1 of 10 recent probes, "
            "140 baseline rows)") in line
    assert all(len(part) <= 172 for part in line.split("\n"))


def test_phase_line_reports_unknown_support_when_the_baseline_has_no_phases():
    now = time.time()
    rows = _timed_phase_rows(200, now, 204, 70.0, 290.0)
    for row in rows[:-10]:
        _total_only_row(row, 360.0)
    for row in rows[-10:]:
        for check in row["internet"].values():
            check["tls_ms"] = 600.0
            check["total_ms"] = 700.0
    facts = view.usuality_facts(rows, now=now)
    assert facts["phase_support"] == 10 and facts["phase_base_support"] == 0
    line = view.phase_line(rows, now=now, facts=facts)
    assert "slowdown is in" not in line
    assert "slowdown phase UNKNOWN (phases measured on 10 of 10 recent probes, 0 baseline rows)" in line


def test_phase_line_names_partial_support_and_compares_the_measured_rows_only():
    # Half the window has phases; the others only have a web total. The attribution's extra time
    # must come from the measured rows, not a median mixed with the total-only ones.
    now = time.time()
    rows = _timed_phase_rows(200, now, 204, 70.0, 290.0)
    sparse = set(id(row) for row in rows[-10::2])
    for row in rows[-10:]:
        if id(row) in sparse:
            _total_only_row(row, 1000.0)
        else:
            for check in row["internet"].values():
                check["tls_ms"] = 445.0
                check["total_ms"] = 515.0
    facts = view.usuality_facts(rows, now=now)
    assert facts["phase_support"] == 5
    assert "median 758 ms vs typical 360 ms" in view.usuality_line(rows, now=now, facts=facts)
    line = view.phase_line(rows, now=now, facts=facts)
    assert ("slowdown is in the secure handshake: 5 of last 10 probes (27 min) measured "
            f"375 ms vs typical 220 ms ({facts['base_span']} of samples)") in line
    assert "758 ms" not in line


def test_slowdown_phase_recent_span_names_only_the_measured_rows():
    # Phase checkpoints on only part of the recent window: the parenthetical minutes must span the
    # rows that supplied the median, not every web-good probe. Five newest probes span ~14 min;
    # all ten web-good probes span ~31 min, which would overstate the measured support.
    now = time.time()
    rows = _timed_phase_rows(200, now, 204, 70.0, 290.0)
    for row in rows[-10:-5]:
        _total_only_row(row, 1000.0)
    for row in rows[-5:]:
        for check in row["internet"].values():
            check["tls_ms"] = 445.0
            check["total_ms"] = 515.0
    facts = view.usuality_facts(rows, now=now)
    assert facts["window_count"] == 10 and facts["phase_support"] == 5
    assert facts["window"] == "last 10 probes (31 min)"
    line = view.phase_line(rows, now=now, facts=facts)
    assert "slowdown is in the secure handshake: 5 of last 10 probes (14 min) measured" in line
    assert "(31 min)" not in line
    assert all(len(part) <= 172 for part in line.split("\n"))


def test_slowdown_phase_typical_names_its_own_rows_span_not_the_web_baseline():
    # The phase typical is built only from rows where a host measured all three curl checkpoints.
    # Labelling it with the web baseline's span claims hours the phase rows never covered.
    now = time.time()
    n, step = 423, 204
    phase_baseline = set(range(263, 363))  # 100 rows ~ 5.6 h, not the web baseline's ~21 h
    rows = []
    for i in range(n):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - (n - 1 - i) * step))
        slow = i >= 413
        full = i in phase_baseline or slow
        chk = {"ok": True, "total_ms": 700.0 if slow else 340.0}
        if full:
            chk["connect_ms"] = 40.0
            chk["tls_ms"] = 470.0 if slow else 270.0
        rows.append({"at": at, "internet": {name: dict(chk) for name in ("gstatic", "cloudflare")}})
    facts = view.usuality_facts(rows, now=now)
    assert facts["base_span"] == "21 h" and facts["phase_base_span"] == "6 h"
    assert facts["phase_base_support"] == 100
    usual = view.usuality_line(rows, now=now, facts=facts)
    line = view.phase_line(rows, now=now, facts=facts)
    assert "slowdown is in the secure handshake" in line
    assert "vs typical 230 ms (6 h of samples)" in line
    assert "21 h of samples" not in line
    assert "21 h of samples" in usual
    assert all(len(part) <= 172 for part in line.split("\n"))


def test_render_frame_shows_the_window_when_a_line_is_fine(monkeypatch):
    monkeypatch.setattr(view, "draw", lambda: "the window")
    assert view.render_frame() == "the window"


def test_render_frame_keeps_the_window_alive_and_loud_on_an_error(monkeypatch):
    # A partly edited view once raised NameError in the SPEED line, the loop died and the outer
    # window vanished; only the five-minute check noticed.  The frame must say it is broken.
    def boom():
        raise NameError("name 'SPEED_BASELINE_NIGHTS' is not defined")
    monkeypatch.setattr(view, "draw", boom)
    frame = view.render_frame()
    assert "WINDOW ERROR" in frame
    assert "NameError: name 'SPEED_BASELINE_NIGHTS' is not defined" in frame
    assert "UNKNOWN" in frame


def test_spike_row_counts_the_probes_the_median_hides():
    # Three of the last ten web probes are over a second while the median sits near the typical.
    recent = [370.0, 1117.0, 379.0, 364.0, 413.0, 392.0, 1182.0, 366.0, 375.0, 1055.0]
    line = view.spike_share_line({"recent_good": recent})
    assert line.startswith("  SPIKES")
    assert "3 of the last 10 web probes over 1 s" in line
    assert len(line) <= 172


def test_spike_row_is_unknown_without_web_samples():
    assert "UNKNOWN" in view.spike_share_line({})


def test_spike_row_counts_samples_when_the_baseline_is_too_thin():
    # Fewer than USUAL_MIN_SAMPLES web samples: no USUAL comparison, but the SPIKES row must still
    # count the samples it has instead of claiming there are none.
    import time as _time
    now = 1_800_000_000.0
    data = []
    for i, ms in enumerate([370, 1117, 379, 364, 413, 392, 1182, 366, 375, 1055]):
        stamp = _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime(now - (10 - i) * 300))
        check = {"ok": True, "total_ms": ms}
        data.append({"at": stamp, "internet": {"gstatic": check, "cloudflare": check}})
    facts = view.usuality_facts(data, now=now)
    assert facts["compare"] is None
    line = view.spike_share_line(facts)
    assert "UNKNOWN" not in line
    assert "3 of the last 10 web probes over 1 s" in line


def test_a_gap_during_a_containment_pause_names_the_trip_not_a_bare_unknown():
    # shape of the 2026-11-24 silence (16:12 -> 17:05Z): the producers were skipped by the guard
    data = [_probe("2026-11-24T16:12:12Z", False), _probe("2026-11-24T17:05:48Z", False)]
    a = view.nb.utc_epoch("2026-11-24T16:12:12Z")
    b = view.nb.utc_epoch("2026-11-24T17:05:48Z")
    pause = (view.nb.utc_epoch("2026-11-24T16:14:02Z"), view.nb.utc_epoch("2026-11-24T17:05:48Z"))
    lines = view.outage_lines(data, paused=lambda x, y: pause if (x, y) == (a, b) else None)
    assert lines[0] == ("  NO PROBES 11-24 16:12Z to 11-24 17:05Z (54 min): host paused by containment "
                        "trip 16:14Z to 17:05Z, UNKNOWN not calm")


def test_a_gap_with_no_pause_on_record_stays_plain_unknown():
    data = [_probe("2026-11-24T16:12:12Z", False), _probe("2026-11-24T17:05:48Z", False)]
    assert view.outage_lines(data)[0].endswith("UNKNOWN, not calm")
    assert view.outage_lines(data, paused=lambda x, y: None)[0].endswith("UNKNOWN, not calm")

def test_a_gap_across_a_host_reboot_names_the_boot_and_stays_unknown(monkeypatch):
    # 2026-12-13 14:55-16:58Z: no probes for 122 min because the host was shut down at 14:56Z
    # and booted at 16:49Z. With no shutdown record (an unclean crash) the boot stamp is the
    # only evidence; the line must name it and must NOT turn into "calm".
    data = [_probe("2026-12-13T14:55:00Z", False), _probe("2026-12-13T16:58:00Z", False)]
    boot = view.nb.utc_epoch("2026-12-13T16:49:59Z")
    monkeypatch.setattr(view, "host_reboots", lambda a, b: (boot,))
    monkeypatch.setattr(view, "host_downtime", lambda a, b: None)
    line = view.outage_lines(data)[0]
    assert "host rebooted at 16:49Z" in line
    assert line.endswith("UNKNOWN not calm")


def test_a_gap_across_a_host_shutdown_names_when_the_host_was_off(monkeypatch):
    # The boot stamp is only the end of the silence. The shutdown record spans it: the line must
    # read "host off 14:56Z to 16:49Z", so a reader sees the host's own downtime, not a reboot.
    data = [_probe("2026-12-13T14:55:00Z", False), _probe("2026-12-13T16:58:00Z", False)]
    off = (view.nb.utc_epoch("2026-12-13T14:56:03Z"), view.nb.utc_epoch("2026-12-13T16:49:59Z"))
    monkeypatch.setattr(view, "host_reboots", lambda a, b: (off[1],))
    monkeypatch.setattr(view, "host_downtime", lambda a, b: off)
    line = view.outage_lines(data)[0]
    assert "host off 14:56Z to 16:49Z" in line and "host rebooted" not in line, line
    assert line.endswith("UNKNOWN not calm")


def test_a_partial_containment_pause_is_not_read_as_the_whole_silence(monkeypatch):
    # The 17:07Z wall's finding: the trip record covered 7 min of a 122 min silence, and the
    # line read as if the trip had been the cause of all of it.
    data = [_probe("2026-12-13T14:55:00Z", False), _probe("2026-12-13T16:58:00Z", False)]
    pause = (view.nb.utc_epoch("2026-12-13T16:50:00Z"), view.nb.utc_epoch("2026-12-13T16:57:00Z"))
    off = (view.nb.utc_epoch("2026-12-13T14:56:03Z"), view.nb.utc_epoch("2026-12-13T16:49:59Z"))
    monkeypatch.setattr(view, "host_downtime", lambda a, b: off)
    line = view.outage_lines(data, paused=lambda a, b: pause)[0]
    assert "7 min of 123" in line and "host off 14:56Z to 16:49Z" in line, line


def test_a_pause_that_covers_the_silence_is_the_only_cause_named(monkeypatch):
    data = [_probe("2026-12-13T14:55:00Z", False), _probe("2026-12-13T16:58:00Z", False)]
    a = view.nb.utc_epoch("2026-12-13T14:55:00Z")
    b = view.nb.utc_epoch("2026-12-13T16:58:00Z")
    off = (view.nb.utc_epoch("2026-12-13T14:56:03Z"), view.nb.utc_epoch("2026-12-13T16:49:59Z"))
    monkeypatch.setattr(view, "host_reboots", lambda x, y: (off[1],))
    monkeypatch.setattr(view, "host_downtime", lambda x, y: off)
    line = view.outage_lines(data, paused=lambda x, y: (a + 60, b - 60))[0]
    assert "host rebooted" not in line and "host off" not in line and "min of" not in line, line


def test_boot_stamps_are_read_once_per_cache_window(monkeypatch):
    calls = []

    class Run:
        returncode = 0
        stdout = ("reboot   system boot  6.8.0-155-generi Sun Dec 13 16:49:59 2026   still running\n"
                  "shutdown system down  6.8.0-155-generi Sun Dec 13 14:56:03 2026 - Sun Dec 13 16:49:59 2026  (01:53)\n")

    def run(*args, **kwargs):
        calls.append(args)
        return Run()

    monkeypatch.setattr(view.subprocess, "run", run)
    monkeypatch.setattr(view, "_boots", {"at": None, "stamps": (), "downs": ()})
    first = view.boot_stamps(now=1000.0)
    view.boot_stamps(now=1001.0)
    assert len(calls) == 1
    epoch = lambda s: view.time.mktime(view.time.strptime(s, "%a %b %d %H:%M:%S %Y"))
    assert first == (epoch("Sun Dec 13 16:49:59 2026"),)
    assert view.boot_records(now=1001.0)[1] == ((epoch("Sun Dec 13 14:56:03 2026"),
                                                 epoch("Sun Dec 13 16:49:59 2026")),)


def test_wtmp_files_include_rotated_archives_not_gzip(monkeypatch):
    fake = {"wtmp", "wtmp.1", "wtmp.2.gz", "lastlog"}
    monkeypatch.setattr(view.os, "listdir", lambda path: list(fake))
    monkeypatch.setattr(view.os.path, "isfile", lambda path: path.startswith("/var/log/wtmp"))
    assert view.wtmp_files() == ("/var/log/wtmp", "/var/log/wtmp.1")


def test_boot_records_keep_an_old_shutdown_from_the_rotated_wtmp(monkeypatch):
    # Live 2027-01-01: wtmp rotated at 00:18Z, so `last` alone no longer knew the
    # 12-27 18:07Z - 12-31 07:58Z shutdown and the 3.6-day probe silence lost its cause.
    calls = []

    class Run:
        returncode = 0
        stdout = ("wtmp begins Fri Jan  1 00:18:12 2027\n"
                  "shutdown system down  6.8.0-155-generi Fri Jan  1 00:38:11 2027 - Fri Jan  1 03:29:37 2027  (02:51)\n"
                  "wtmp begins Thu Dec 31 23:55:00 2026\n"
                  "shutdown system down  6.8.0-155-generi Sun Dec 27 18:07:48 2026 - Thu Dec 31 07:58:17 2026 (3+13:50)\n")

    def run(*args, **kwargs):
        calls.append(args[0])
        return Run()

    monkeypatch.setattr(view.subprocess, "run", run)
    monkeypatch.setattr(view, "wtmp_files", lambda: ("/var/log/wtmp", "/var/log/wtmp.1"))
    monkeypatch.setattr(view, "_boots", {"at": None, "stamps": (), "downs": ()})
    downs = view.boot_records(now=1000.0)[1]
    assert "-f" in calls[0] and "/var/log/wtmp.1" in calls[0], calls[0]
    epoch = lambda s: view.time.mktime(view.time.strptime(s, "%a %b %d %H:%M:%S %Y"))
    assert (epoch("Sun Dec 27 18:07:48 2026"), epoch("Thu Dec 31 07:58:17 2026")) in downs


def test_folded_silence_note_keeps_a_named_cause_when_it_fits():
    spans = ["  NO PROBES 12-26 01:54Z to 12-26 02:17Z (23 min): UNKNOWN, not calm",
             "  NO PROBES 12-26 02:27Z to 12-26 02:55Z (27 min): UNKNOWN, not calm",
             "  NO PROBES 12-27 18:04Z to 12-31 08:06Z (5161 min): "
             "host off 18:07Z to 07:58Z, UNKNOWN not calm"]
    note = view._silence_note(spans, 192)
    assert "12-27 18:04-12-31 08:06Z (host off)" in note and len(note) <= 192, note
    # At 80 columns the span survives even when its cause cannot: times beat the tag.
    narrow = view._silence_note(spans[-1:], 80)
    assert "12-27 18:04-12-31 08:06Z" in narrow and "host off" not in narrow and len(narrow) <= 80, narrow


def test_host_downtime_only_names_a_shutdown_that_ended_inside_the_window(monkeypatch):
    off = (view.nb.utc_epoch("2026-12-13T14:56:03Z"), view.nb.utc_epoch("2026-12-13T16:49:59Z"))
    monkeypatch.setattr(view, "boot_records", lambda now=None: ((), (off,)))
    a, b = view.nb.utc_epoch("2026-12-13T14:55:00Z"), view.nb.utc_epoch("2026-12-13T16:58:00Z")
    assert view.host_downtime(a, b) == off
    # a silence that ended before the host came back is not explained by a later boot
    assert view.host_downtime(a, view.nb.utc_epoch("2026-12-13T16:00:00Z")) is None

def test_wifi_usuality_does_not_call_one_quiet_hour_a_baseline():
    # Live 2026-12-13 18:37Z: the 5 GHz receive share was 76% and the line said "much worse
    # than usual (usual 11.8%)" -- that 11.8% was one quiet hour 23 h back while the other
    # completed hours ran 19-88%. A reader of the bare figure would wait for a return to a
    # normal the band never had, so a baseline that is not the band's typical hour is refused
    # and the plain 24 h median is used.
    earlier = [66.5, None, None, 73.0, 63.7, 82.7, 88.4, 54.9, 83.3, 42.5, 25.7, 22.7,
               46.4, 19.4, 44.6, 25.4, 20.0, 19.4, 20.3, 35.0, 49.8, 42.9, 11.8, None]
    text = view.wifi_usuality(76.2, earlier, 32.0)
    assert "much worse" in text, text
    assert "usual 11.8%" not in text, text
    assert "run above it for at least 20 h" not in text, text
    # 21 known hours -> median 42.9
    assert "median of 21 measured hours 42.9%" in text, text


def test_wifi_usuality_steady_band_keeps_the_plain_baseline():
    # No run to explain: the baseline is the band's own level, so no run note is added.
    text = view.wifi_usuality(31.0, [30.0] * 10, 30.0)
    assert text == ", about usual", text
    text = view.wifi_usuality(50.0, [30.0] * 10, 30.0)
    assert "worse" in text and "run above it" not in text, text
    assert "usual 30.0%" in text, text


def test_wifi_usuality_uses_lifetime_when_every_completed_hour_is_in_the_run():
    # No completed hour is calm against the lifetime share, so the baseline must reach back
    # to the since-boot counters rather than using the median of the bad run. The detector only
    # calls a run sustained at its configured minimum length.
    earlier = [55.0] * view.WIFI_BASELINE_RUN_MIN
    assert view._wifi_run_baseline(earlier, 10.0) == (10.0, len(earlier), True)
    text = view.wifi_usuality(80.0, earlier, 10.0)
    assert "usual 10.0% since boot" in text, text


def test_probe_gaps_look_up_pauses_concurrently_and_a_failed_lookup_stays_unknown():
    # A cold draw used to ask the journal once per gap, serially (~0.4 s each in the live pane).
    # The gaps are known upfront, so the lookups overlap; a lookup that raises is no pause
    # (UNKNOWN), never an exception out of the outage list.
    import threading
    times = ["2026-11-10T10:00:00Z", "2026-11-10T10:03:00Z", "2026-11-10T11:03:00Z",
             "2026-11-10T11:06:00Z", "2026-11-10T12:06:00Z", "2026-11-10T12:09:00Z",
             "2026-11-10T13:09:00Z"]
    data = [_probe(at, False) for at in times]
    lock = threading.Lock()
    inflight = {"now": 0, "max": 0}

    def paused(a, b):
        with lock:
            inflight["now"] += 1
            inflight["max"] = max(inflight["max"], inflight["now"])
        time.sleep(0.3)
        with lock:
            inflight["now"] -= 1
        return None

    start = time.time()
    gaps = view.probe_gaps(data, paused)
    elapsed = time.time() - start
    assert len(gaps) == 3 and all(line.endswith("UNKNOWN, not calm") for _, line in gaps), gaps
    assert inflight["max"] >= 2, inflight
    assert elapsed < 0.85, elapsed  # serial would be ~0.9 s of sleeps alone

    def boom(a, b):
        raise RuntimeError("journal gone")

    gaps = view.probe_gaps(data, boom)
    # A failed check is unchecked, not a verified absence: every gap line must say the
    # pause check itself failed (the correlated-failure case a reader named on 5251057).
    assert len(gaps) == 3 and all("pause check failed" in line for _, line in gaps), gaps


def test_containment_pause_reads_the_skip_lines_of_the_network_producers(monkeypatch):
    journal = "\n".join([
        "2026-11-24T16:14:02+00:00 mesh-home systemd[1116]: mishe-arm.service - Re-arm was skipped "
        "because of an unmet condition check (ConditionPathExists=!/var/lib/mishe-containment/tripped).",
        "2026-11-24T16:14:04+00:00 mesh-home systemd[1116]: mishe-producer-network-probe.service - "
        "Mishe producer network-probe was skipped because of an unmet condition check "
        "(ConditionPathExists=!/var/lib/mishe-containment/tripped).",
        "2026-11-24T16:40:00+00:00 mesh-home systemd[1116]: mishe-producer-network-devices.service - "
        "skipped because of an unmet condition check (ConditionPathExists=!/var/lib/mishe-containment/tripped).",
        "2026-11-24T19:00:00+00:00 mesh-home systemd[1116]: mishe-producer-network-probe.service - "
        "skipped because of an unmet condition check (ConditionPathExists=!/var/lib/mishe-containment/tripped).",
    ])

    class Run:
        returncode = 0
        stdout = journal

    view._pause_cache.clear()
    monkeypatch.setattr(view.subprocess, "run", lambda *args, **kwargs: Run())
    a = view.nb.utc_epoch("2026-11-24T16:12:12Z")
    b = view.nb.utc_epoch("2026-11-24T17:05:48Z")
    start, end = view.containment_pause(a, b)
    assert (view.hhmm(start), view.hhmm(end)) == ("16:14", "16:40")


def test_a_failed_journal_read_raises_so_the_gap_stays_unchecked(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("no journalctl")

    view._pause_cache.clear()
    monkeypatch.setattr(view.subprocess, "run", boom)
    try:
        view.containment_pause(1795536000, 1795540000)
    except view.PauseCheckFailed:
        pass
    else:
        raise AssertionError("a failed journal read must raise, not return a verified None")
    # The failed verdict is not cached: a later copy must retry, not inherit a pinned None.
    assert (1795536000, 1795540000) not in view._pause_cache


def test_an_empty_journal_window_is_a_verified_no_pause_not_a_failure(monkeypatch, tmp_path):
    # journalctl exits 1 when no line matches (systemd prints "-- No entries --"). Counting that
    # as a failed read worded every trip-free device gap "not checked" and re-ran the same
    # multi-second journal read on every draw (2026-12-15).
    class Empty:
        returncode = 1
        stdout = "-- No entries --\n"

    _fresh_pause_state(monkeypatch, tmp_path)
    monkeypatch.setattr(view.subprocess, "run", lambda *args, **kwargs: Empty())
    assert view.containment_pause(1795536000, 1795540000) is None
    # The verified absence is remembered: a redraw must not pay the journal read again.
    assert view._pause_cache[(1795536000, 1795540000)] is None


def test_a_nonzero_journal_exit_without_the_empty_notice_still_raises(monkeypatch):
    class Broken:
        returncode = 1
        stdout = "Failed to open journal: No such file or directory\n"

    view._pause_cache.clear()
    monkeypatch.setattr(view.subprocess, "run", lambda *args, **kwargs: Broken())
    try:
        view.containment_pause(1795536000, 1795540000)
    except view.PauseCheckFailed:
        pass
    else:
        raise AssertionError("only the empty-window notice may turn rc=1 into a verdict")
    assert (1795536000, 1795540000) not in view._pause_cache


def _fresh_pause_state(monkeypatch, tmp_path):
    """Point the pause cache at a temp file and forget every verdict."""
    monkeypatch.setattr(view, "_PAUSE_FILE", tmp_path / "pause-cache.json")
    view._pause_cache.clear()
    view._pause_disk_loaded[0] = False


def test_a_verified_pause_verdict_survives_a_cold_copy_without_re_reading_the_journal(monkeypatch, tmp_path):
    journal = ("2026-11-24T16:14:04+00:00 mesh-home systemd[1116]: mishe-producer-network-probe.service - "
               "Mishe producer network-probe was skipped because of an unmet condition check "
               "(ConditionPathExists=!/var/lib/mishe-containment/tripped).")

    class Run:
        returncode = 0
        stdout = journal

    _fresh_pause_state(monkeypatch, tmp_path)
    monkeypatch.setattr(view.subprocess, "run", lambda *args, **kwargs: Run())
    a = view.nb.utc_epoch("2026-11-24T16:12:12Z")
    b = view.nb.utc_epoch("2026-11-24T17:05:48Z")
    start, _end = view.containment_pause(a, b)
    assert view.hhmm(start) == "16:14"
    # A cold copy (fresh in-memory cache, same file) must answer from disk and
    # never call the journal again.
    view._pause_cache.clear()
    view._pause_disk_loaded[0] = False

    def boom(*args, **kwargs):
        raise AssertionError("journal re-read on a cold draw")

    monkeypatch.setattr(view.subprocess, "run", boom)
    start, _end = view.containment_pause(a, b)
    assert view.hhmm(start) == "16:14"


def test_a_failed_journal_read_is_not_persisted_as_a_pause_verdict(monkeypatch, tmp_path):
    def boom(*args, **kwargs):
        raise OSError("no journalctl")

    _fresh_pause_state(monkeypatch, tmp_path)
    monkeypatch.setattr(view.subprocess, "run", boom)
    try:
        view.containment_pause(1795536000, 1795540000)
    except view.PauseCheckFailed:
        pass
    else:
        raise AssertionError("a failed journal read must raise, not return a verified None")
    # Nothing verified, so nothing may be written for later copies to pin UNKNOWN.
    assert not (tmp_path / "pause-cache.json").exists()
    assert (1795536000, 1795540000) not in view._pause_cache


def test_singbox_line_counts_only_stored_lines_in_the_last_hour(tmp_path):
    now = 1796814000  # 2026-12-09 11:00Z
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    log.write_text(
        f"{stamp(now - 30 * 60)} Fri Dec  9 13:30:00 2026 daemon.err sing-box[1]: ERROR[1] a\n"
        f"{stamp(now - 30 * 60)} Fri Dec  9 13:30:00 2026 daemon.err sing-box[1]: ERROR[2] b\n"
        f"{stamp(now - 3 * 3600)} Fri Dec  9 11:00:00 2026 daemon.err sing-box[1]: ERROR[3] c\n"
        "no stamp here\n")
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": True, "last_success": stamp(now - 60)}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert text.startswith("2 error lines over the last 30 min, 3 stored in the retained log")
    assert "collector last read 1 min ago" in text
    assert "STALE" not in text


def test_singbox_counts_skip_malformed_prestamp_lines_without_parse(tmp_path):
    # A pre-window stamp with the right separators but non-digit fields must not be counted in
    # `total` by the cheap shape path: only a shape-exact stamp earns the skip, else it parses
    # (and fails) exactly as before.
    now = 1796814000  # 2026-12-09 11:00Z
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    log.write_text(
        f"{stamp(now - 30 * 60)} x sing-box[1]: ERROR[1] a\n"
        "2026-aa-bbTcc:dd:eeZ x sing-box[1]: ERROR[2] bad digits\n"
        "2026-12-09T08:xx:00Z x sing-box[1]: ERROR[3] bad minute\n")
    counts, total, newest, kinds, dests, outbounds, _costs, _hours = view._singbox_counts(now, path=log, minutes=60)
    assert total == 1, (counts, total, newest)  # only the well-formed in-window line
    assert sum(counts) == 1

def test_singbox_counts_skip_shifted_stamps_before_any_parse(tmp_path):
    # Reader point on 5251057: a stamp whose hour is not zero-padded shifts every field one
    # place left, and an offset stamp puts its sign where Z would be. The fixed-width Z guard
    # rejects both before any parse, so neither can reach a minute count or the total.
    now = 1796814000  # 2026-12-09 11:00Z
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    log.write_text(
        f"{stamp(now - 30 * 60)} x sing-box[1]: ERROR[1] a\n"
        "2026-12-09T10:31:00Z x sing-box[1]: ERROR[2] in window\n"
        "2026-12-09T9:31:00Z x sing-box[1]: ERROR[3] non-padded hour\n"
        "2026-12-09T10:32:00+00:00 x sing-box[1]: ERROR[4] offset stamp\n")
    counts, total, newest, kinds, dests, outbounds, _costs, _hours = view._singbox_counts(now, path=log, minutes=60)
    assert total == 2, (counts, total, newest)
    assert sum(counts) == 2
    assert newest == 1796812260  # 10:31Z, the newest accepted stamp

def test_singbox_counts_a_stamp_exactly_at_the_cutoff_in_the_first_bucket(tmp_path):
    # Reader point on 5251057: stamp == cutoff is not < cutoff, so the lexicographic
    # shortcut must not skip it -- it falls through to the parser and lands in bucket 0.
    now = 1796814000  # 2026-12-09 11:00Z; the 60-minute cutoff is 10:00:00Z
    log = tmp_path / "stream.log"
    log.write_text(
        "2026-12-09T09:59:59Z x sing-box[1]: ERROR[1] before\n"
        "2026-12-09T10:00:00Z x sing-box[1]: ERROR[2] at cutoff\n"
        "2026-12-09T10:00:01Z x sing-box[1]: ERROR[3] after\n")
    counts, total, newest, kinds, dests, outbounds, _costs, _hours = view._singbox_counts(now, path=log, minutes=60)
    assert total == 3, (counts, total, newest)
    assert sum(counts) == 2  # the at-cutoff and after lines; the before line only adds to total
    assert counts[0] == 2
    assert newest == 1796810401  # 10:00:01Z


def test_singbox_line_is_unknown_without_a_log_and_stale_with_a_dead_collector(tmp_path):
    now = 1796814000
    assert view.singbox_line(now=now, path=tmp_path / "missing.log",
                             status_path=tmp_path / "missing.json").startswith("UNKNOWN")
    log = tmp_path / "stream.log"
    log.write_text("2026-12-09T10:00:00Z x sing-box[1]: ERROR[1] a\n")
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": False, "last_success": "2026-12-09T09:00:00Z"}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "collector last read 120 min ago" in text and "STALE" in text
    # a fresh collector with a log that has no line in the hour says so, not by drawing a flat spark
    status.write_text(json.dumps({"ok": True, "last_success": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 60))}))
    empty = view.singbox_line(now=now, path=tmp_path / "empty.log", status_path=status)
    assert empty.startswith("UNKNOWN (no sing-box log collected yet)") or "no error lines" in empty


def test_singbox_line_names_the_dominant_kind_and_destination(tmp_path):
    now = 1796814000
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    same_min = now - 30 * 60
    log.write_text(
        f"{stamp(same_min)} x sing-box[1]: ERROR[1] connection: open connection to 45.15.184.29:443 using outbound/direct[direct]: dial tcp 45.15.184.29:443: i/o timeout\n"
        f"{stamp(same_min)} x sing-box[1]: ERROR[2] connection: open connection to 45.15.184.29:443 using outbound/direct[direct]: dial tcp 45.15.184.29:443: i/o timeout\n"
        f"{stamp(same_min)} x sing-box[1]: ERROR[3] connection: report handshake success: connection refused\n"
        f"{stamp(same_min)} x sing-box[1]: ERROR[4] connection: open connection to 1.1.1.1:443 using outbound/direct[direct]: dial tcp 1.1.1.1:443: i/o timeout\n")
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": True, "last_success": stamp(now - 60)}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "mostly dial timeout (3 of 4) to 45.15.184.29:443" in text


def test_singbox_line_names_no_destination_when_the_flood_is_spread_out(tmp_path):
    now = 1796814000
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    minute = now - 30 * 60
    log.write_text(
        f"{stamp(minute)} x sing-box[1]: ERROR[1] dial tcp 1.1.1.1:443: i/o timeout\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[2] something else entirely\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[3] report handshake success: connection refused\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[4] link icmp connection: icmp is not supported by default outbound: proxy\n")
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": True, "last_success": stamp(now - 60)}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    after_log = text.split("stored in the retained log")[1]
    assert "mostly" not in after_log and " to " not in after_log


def test_singbox_line_counts_a_refused_reply_apart_from_a_refused_dial(tmp_path):
    # Live 2026-12-13: the hour's lines were "report handshake success: connection
    # refused" -- sing-box failing to write the inbound's reply after the outbound
    # connected -- and counting them as plain "connection refused" put them beside
    # dial timeouts as if they were the same failure. They must be their own kind.
    now = 1796814000
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    minute = now - 30 * 60
    log.write_text(
        f"{stamp(minute)} x sing-box[1]: ERROR[1] report handshake success: connection refused\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[2] report handshake success: connection refused\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[3] connection refused\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[4] report handshake success: connection reset by peer\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[5] report handshake success: connection timed out\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[6] report handshake success: connection refused\n")
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": True, "last_success": stamp(now - 60)}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "mostly handshake reply refused (3 of 6)" in text
    counts, _total, _newest, kinds, _dests, _outbounds, _costs, _hours = view._singbox_counts(now, path=log)
    # The report's other wrapped errors are the same inbound-side failure and must not
    # fall into "other": live 2026-12-15 the hour had 14 resets and 5 timeouts beside
    # 172 refusals, and only the refusals were named.
    assert kinds == {"handshake reply refused": 3, "connection refused": 1,
                     "handshake reply reset": 1, "handshake reply timed out": 1}


def test_singbox_line_separates_the_tunnel_from_direct_dials(tmp_path):
    now = 1796814000
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    minute = now - 30 * 60
    log.write_text(
        f"{stamp(minute)} x sing-box[1]: ERROR[1] open connection to 144.225.67.22:443 using outbound/vless[proxy]: connection reset by peer\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[2] open connection to 45.15.184.29:443 using outbound/direct[direct]: dial tcp 45.15.184.29:443: i/o timeout\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[3] open connection to 45.15.184.29:443 using outbound/direct[direct]: dial tcp 45.15.184.29:443: i/o timeout\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[4] report handshake success: connection refused\n")
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": True, "last_success": stamp(now - 60)}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "1 tunnel, 2 direct (of 3 that name an outbound)" in text
    assert "to 45.15.184.29:443" in text  # the destination is still named


def test_singbox_line_names_the_cost_of_the_retried_handshakes(tmp_path):
    # Live 2026-12-15: the tunnel's TLS handshake ran 0.7-0.9 s against 0.15 s direct, and the
    # router's failed handshake reports carried that cost (median 0.65 s, max 2.9 s). A count of
    # the errors alone does not show what each retry cost a person waiting for a page.
    now = 1796814000
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    minute = now - 30 * 60
    log.write_text(
        f"{stamp(minute)} x sing-box[1]: ERROR[1] [1 300ms] connection: report handshake success: connection refused\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[2] [2 1.2s] connection: report handshake success: connection refused\n"
        f"{stamp(minute)} x sing-box[1]: ERROR[3] [3 2.4s] connection: report handshake success: connection timed out\n")
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": True, "last_success": stamp(now - 60)}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "retried handshakes cost a median 1.20 s (max 2.4 s, 3 of them)" in text
    # A line that is not a handshake report contributes no cost, and few of them means no clause.
    log.write_text(f"{stamp(minute)} x sing-box[1]: ERROR[4] [4 1.5s] connection: report handshake success: connection refused\n")
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "retried handshakes" not in text


def test_singbox_line_compares_the_hour_with_the_stored_earlier_hours(tmp_path):
    # Live 2026-12-18 06:44Z: the hour had 347 lines with no baseline in the window to judge it,
    # while the collector's 3-day log held 72 earlier hours (median 236, up to 2,680). The
    # baseline comes from the whole stored log, and the current partial hour is never one of it.
    now = 1796814000
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    now += 600  # ten minutes into an hour: the current hour's lines stay in it, no boundary straddle
    earlier = "".join(
        "".join(f"{stamp(now - h * 3600 - 1800 - m * 60)} x sing-box[1]: ERROR[{h}-{m}] a\n" for m in range(10))
        for h in range(1, 13))
    # The current lines sit in the current (partial) hour: a baseline must never be built
    # from the very hour it judges.
    cur = "".join(f"{stamp(now - 30 - n)} x sing-box[1]: ERROR[cur-{n}] b\n" for n in range(20))
    log.write_text(earlier + cur)
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": True, "last_success": stamp(now - 60)}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "busier than usual (10 per hour over 12 earlier hours)" in text
    # Fewer than a dozen earlier hours is no baseline: no clause rather than a guess.
    log.write_text("".join(f"{stamp(now - 3600 - m * 60)} x sing-box[1]: ERROR[{m}] a\n" for m in range(10))
                   + cur)
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "usual" not in text


def test_singbox_line_names_no_outbound_split_when_untagged_lines_dominate(tmp_path):
    now = 1796814000
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    log = tmp_path / "stream.log"
    minute = now - 30 * 60
    log.write_text(
        f"{stamp(minute)} x sing-box[1]: ERROR[1] open connection to 1.1.1.1:443 using outbound/direct[direct]: i/o timeout\n"
        + "".join(f"{stamp(minute)} x sing-box[1]: ERROR[{n}] report handshake success: connection refused\n"
                  for n in range(2, 5)))
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"ok": True, "last_success": stamp(now - 60)}))
    text = view.singbox_line(now=now, path=log, status_path=status)
    assert "name an outbound" not in text


def test_draw_fits_the_pane_and_keeps_the_verdict(monkeypatch):
    # Live 2026-12-12 09:47Z: the frame was 58 rows with a 560-column DEVICE
    # PING line, so the HOME INTERNET verdict scrolled off the 42-row pane.
    monkeypatch.setattr(view, "wifi_line", lambda: "6 clients; read 1 s ago")
    monkeypatch.setattr(view, "router_facts", lambda: "router up 1 d; read 1 s ago")
    monkeypatch.setattr(view, "devices_line", lambda now=None: "dev " + "x " * 300)
    drawn = view.draw().splitlines()
    assert len(drawn) <= view.PANE_ROWS, drawn
    assert all(len(l) <= view.PANE_COLS for l in drawn), [len(l) for l in drawn]
    assert any("HOME INTERNET:" in l for l in drawn), drawn
    assert drawn[0].startswith("MISHE NETWORK"), drawn
    assert any("cut to fit the pane" in l for l in drawn), drawn


def test_draw_fits_a_small_actual_pane(monkeypatch):
    # Live 2026-12-13 03:12Z: the plants pane is 80x24, but draw fitted
    # 192x41, so the header and HOME INTERNET verdict scrolled off the top.
    monkeypatch.setattr(view.shutil, "get_terminal_size",
                        lambda: view.shutil.os.terminal_size((80, 24)))
    monkeypatch.setattr(view, "wifi_line", lambda: "6 clients; read 1 s ago")
    monkeypatch.setattr(view, "router_facts", lambda: "router up 1 d; read 1 s ago")
    drawn = view.draw().splitlines()
    assert len(drawn) <= 23, drawn
    assert all(len(l) <= 80 for l in drawn), [len(l) for l in drawn]
    assert drawn[0].startswith("MISHE NETWORK"), drawn
    assert any("HOME INTERNET:" in l for l in drawn), drawn
    assert any(l.startswith("  note: pings to public addresses") for l in drawn), drawn

def test_draw_uses_a_tall_pane_instead_of_capping_at_the_old_default(monkeypatch):
    # Live 2026-12-14 22:20Z: the pane was 192x53, but draw still capped at
    # PANE_ROWS (41, from the 192x42 pane of 2026-12-12), so 9 readings were
    # cut every frame (the router and uplink counters, ROUTER LOAD) while 12
    # rows the pane could show went unused. The frame is now fitted to the
    # terminal's own rows; the default stays only for callers with no size.
    monkeypatch.setattr(view.shutil, "get_terminal_size",
                        lambda: view.shutil.os.terminal_size((192, 53)))
    monkeypatch.setattr(view, "wifi_line", lambda: "6 clients; read 1 s ago")
    monkeypatch.setattr(view, "router_facts", lambda: "router up 1 d; read 1 s ago")
    drawn = view.draw().splitlines()
    assert len(drawn) > view.PANE_ROWS, (len(drawn), drawn)
    assert len(drawn) <= 52, drawn
    assert drawn[0].startswith("MISHE NETWORK"), drawn
    assert any("HOME INTERNET:" in l for l in drawn), drawn

def test_draw_names_the_running_code_in_the_title_not_a_row(monkeypatch):
    # Live 2026-12-14 17:58Z at 80x24: the standalone view-code row was cut
    # (and, the row before it, last-probe -- the freshness header for every
    # reading below). Sparing both rows in _fit_pane spends protected
    # readings instead (replay: UPLOAD, DEVICE PING, VPN). The title row is
    # never cut, so a short sha rides there for free and frees its row.
    monkeypatch.setattr(view.shutil, "get_terminal_size",
                        lambda: view.shutil.os.terminal_size((80, 24)))
    monkeypatch.setattr(view, "VERSION", ("abc1234", 0))
    monkeypatch.setattr(view, "wifi_line", lambda: "6 clients; read 1 s ago")
    monkeypatch.setattr(view, "router_facts", lambda: "router up 1 d; read 1 s ago")
    drawn = view.draw().splitlines()
    assert len(drawn) <= 23, drawn
    assert all(len(l) <= 80 for l in drawn), [len(l) for l in drawn]
    assert "code abc1234" in drawn[0], drawn
    assert not any(l.startswith("  view code") for l in drawn), drawn
    assert any("HOME INTERNET:" in l for l in drawn), drawn


def test_narrow_pane_keeps_the_last_probe_freshness_header():
    # Live 2026-12-14 17:58Z at 80x24: "age (3h) and cadence (3.4 min)" for
    # every reading below was cut by the fallback while trend/detail rows
    # survived in fuller frames. It governs the whole frame like the
    # verdict, so spare it in the fallback and the note-making drop.
    rows = ["MISHE NETWORK x",
            "  HOME INTERNET: OK",
            "  last probe: 5s ago (probes about 3.4 min apart; sparklines = last 40)",
            "  router (LAN) 0.4 ms",
            "  gstatic.com 100 ms",
            "  cloudflare.com 100 ms",
            "  SPEED DOWN 35 Mbps",
            "  UPLOAD UP 11 Mbps",
            "  WI-FI 7 clients",
            "  DEVICE PING ok",
            "  VPN running",
            "  EXIT NODE all GREEN"]
    rows += ["  detail %02d reading filler filler" % i for i in range(12)]
    rows += ["", "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=15, max_cols=80)
    assert len(fitted) <= 15, fitted
    joined = "\n".join(fitted)
    assert "last probe: 5s ago" in joined, fitted
    assert "SPEED" in joined and "WI-FI" in joined, fitted
    assert fitted[-1] == "  note: closing", fitted


def test_full_frame_is_uncut_when_the_flag_is_set(monkeypatch):
    # `--once --full` must show every reading the pane's cut note only names.
    # The fitted pane (80x24 here) still cuts; the flag lifts the fit.
    monkeypatch.setattr(view.shutil, "get_terminal_size", lambda *a, **k: view.shutil.os.terminal_size((80, 24)))
    monkeypatch.setattr(view, "render_frame", lambda: "", raising=False)
    fitted = view._fit_pane(["  HOME INTERNET: OK"] + ["  detail %d %s" % (i, "word " * 60) for i in range(60)])
    assert any("cut to fit the pane" in l for l in fitted)
    monkeypatch.setattr(view, "FULL_FRAME", True)
    out = view.draw()
    assert "cut to fit the pane" not in out


def test_fit_pane_wraps_and_names_the_cut():
    rows = view._fit_pane(["  HOME INTERNET: OK"] + ["  detail %d %s" % (i, "word " * 60) for i in range(60)]
                          + ["  note: closing line"])
    assert len(rows) <= view.PANE_ROWS, rows
    assert rows[0] == "  HOME INTERNET: OK"
    assert rows[-1] == "  note: closing line"
    assert any("cut to fit the pane" in l for l in rows), rows


def _overfull_with_outages(n=40):
    episodes = ["  DOWN 12-%02d 09:35Z to 09:45Z (10 min)" % (i + 1) for i in range(n)]
    span = "  (over the last 1440 probes in 3.5 days)"
    return (["  HOME INTERNET: OK", "  OUTAGES (home internet DOWN, from the probes)"]
            + episodes + [span]
            + ["  WI-FI         8 clients; read 1 s ago"]
            + ["  WI-FI RADIO   2.4 GHz ch 13; read 1 s ago",
               "  WI-FI QUALITY 2.4 GHz 22.5% of attempts failed; received frames with errors 40% last hour",
               "                 5 GHz 10.0% of attempts failed; driver's error rate 0.8%",
               "                 radio 59 C; read 1 s ago"]
            + ["  VPN           sing-box running", "  note: closing line"])


def test_fit_pane_keeps_the_span_note_not_the_oldest_outages():
    # Live 2026-12-12 10:50Z: the cut kept the four oldest episodes and dropped
    # the span note; a reader asking "how bad lately?" got the oldest history.
    rows = view._fit_pane(_overfull_with_outages())
    assert len(rows) <= view.PANE_ROWS, rows
    assert any("older outage episodes cut" in r for r in rows), rows
    assert any(r.startswith("  (over the last") for r in rows), rows


def test_fit_pane_keeps_the_newest_outage_episode():
    rows = view._fit_pane(_overfull_with_outages())
    episodes = [r for r in rows if r.startswith("  DOWN ")]
    assert episodes, rows
    # The newest episode is the last in input order; the oldest ones go first.
    assert episodes[-1] == "  DOWN 12-40 09:35Z to 09:45Z (10 min)", rows
    assert "  DOWN 12-01 09:35Z to 09:45Z (10 min)" not in rows, rows

def test_fit_pane_recognizes_the_span_line_that_opens_with_the_down_total():
    # Live 2026-12-13 11:17Z, 80x24: the span line opens with the DOWN total
    # ("  (5 DOWN runs totalling 1.9 h; over the last 1440 probes ...)"), and
    # the trim matched only "  (over the last", so it counted the span as an
    # episode: repeated passes cut the newest DOWN run and kept the span.
    episodes = ["  DOWN 12-%02d 09:35Z to 09:45Z (10 min)" % (i + 1) for i in range(5)]
    span = "  (5 DOWN runs totalling 50 min; over the last 1440 probes in 3.5 days)"
    rows = (["  HOME INTERNET: OK", "  OUTAGES (home internet DOWN, from the probes)"]
            + episodes + [span, "  WI-FI         8 clients; read 1 s ago",
                          "  VPN           sing-box running", "  note: closing line"])
    fitted = view._fit_pane(rows, max_rows=8, max_cols=80)
    assert span in fitted, fitted
    assert "  DOWN 12-05 09:35Z to 09:45Z (10 min)" in fitted, fitted

def test_fit_pane_outage_cut_note_counts_the_episodes_it_dropped():
    # Live 2026-12-12 13:42Z: the note said only "older outage episodes
    # cut", so a reader could not tell two dropped episodes from twenty.
    rows = view._fit_pane(_overfull_with_outages())
    note = next(r for r in rows if "older outage episode" in r)
    said = int(note.split()[1])
    kept = len([r for r in rows if r.startswith("  DOWN ")])
    assert said + kept == 40, (said, kept, rows)


def test_fit_pane_counts_outages_when_trimming_takes_multiple_passes():
    # A generated cut note starts with its count, so later passes must still
    # recognize it instead of treating it as another outage episode forever.
    source = _overfull_with_outages(5)
    rows = view._fit_pane(source, max_rows=10)
    note = next(r for r in rows if "older outage episode" in r)
    said = int(note.split()[1])
    kept = len([r for r in rows if r.startswith("  DOWN ")])
    assert len(rows) <= 10, rows
    assert said + kept == 5, (said, kept, rows)


def test_fit_pane_outage_cut_note_counts_only_down_episodes():
    # Live 2026-12-14 03:44Z, 80x24: the note said "8 older outage episodes
    # cut" while nine episodes exist and no DOWN row was even kept. The row
    # arithmetic counted the probe silences ("NO PROBES ...") beside the
    # episodes as episodes, so count DOWN rows themselves.
    rows = (["  HOME INTERNET: OK", "  OUTAGES (home internet DOWN, from the probes)",
             "  NO PROBES 12-11 09:59Z to 12-11 10:57Z (58 min): UNKNOWN, not calm",
             "  NO PROBES 12-12 06:26Z to 12-12 06:43Z (17 min): UNKNOWN, not calm",
             "  DOWN 12-12 14:26Z to 14:50Z (24 min)",
             "  (7 DOWN runs totalling 3.6 h; over the last 1440 probes in 3.7 days)",
             "  WI-FI         8 clients; read 1 s ago", "  note: closing line"])
    fitted = view._fit_pane(rows, max_rows=7, max_cols=192)
    note = next((r for r in fitted if "older outage episode" in r), None)
    # One episode was in the list and it stayed, so nothing was cut: no note at all.
    assert note is None, fitted
    assert "  DOWN 12-12 14:26Z to 14:50Z (24 min)" in fitted, fitted


def test_fit_pane_keeps_the_longest_down_run_beside_a_newer_flake():
    # Live 2026-12-17 17:51Z, 192x42: the only counted outage (184 min,
    # 12-15 03:15-06:20Z) was evicted while the newer 2-min flake stayed and
    # the span note said "1 DOWN run totalling 3.1 h" with its start and end
    # nowhere on the pane. The longest DOWN row must survive beside the
    # newest DOWN row.
    rows = [
        "  HOME INTERNET: OK",
        "  HOST BUSY     cpu 12% busy",
        "  OUTAGES (home internet DOWN, from the probes)",
        "  DOWN 12-15 03:15Z to 06:20Z (184 min)",
        "  NO PROBES 12-15 15:02Z to 12-15 15:25Z (24 min): UNKNOWN, not calm",
        "  DOWN 12-16 21:04Z to 21:06Z (2 min)",
        "  NO PROBES 12-17 13:00Z to 12-17 13:44Z (44 min): UNKNOWN, not calm",
        "  (1 DOWN run totalling 3.1 h plus 1 short DOWN flake; over the last 1440 probes)",
        "  WI-FI         8 clients; read 1 s ago",
        "  VPN           sing-box running",
        "  note: closing line",
    ]
    fitted = view._fit_pane(rows, max_rows=10, max_cols=192)
    assert len(fitted) <= 10, fitted
    assert "  DOWN 12-15 03:15Z to 06:20Z (184 min)" in fitted, fitted
    assert "  DOWN 12-16 21:04Z to 21:06Z (2 min)" in fitted, fitted
    # The older silence is the one evicted and named, not the long DOWN.
    assert any(r.startswith("  ... 1 older probe silence") and "12-15 15:02-15:25Z" in r
               for r in fitted), fitted
    assert not any("older outage episode" in r for r in fitted), fitted


def test_fit_pane_fallback_keeps_the_newest_outage_and_span():
    # Live 2026-12-14 13:17Z, 80x24: after the outage trim had already halved
    # the episodes, the fallback middle-drop ate the span line and the newest
    # DOWN episode, so the pane kept only "OUTAGES (home internet DOWN)" and
    # "... 4 older outage episodes cut to fit the pane" -- an outage list that
    # read as empty. Only one DOWN episode and one span may ever exist after
    # the trim, so they are never the fallback's to spend.
    rows = (["  HOME INTERNET: OK", "  OUTAGES (home internet DOWN, from the probes)"]
            + ["  NO PROBES 12-13 21:32Z to 12-14 02:17Z (285 min): UNKNOWN, not calm"] * 6
            + ["  DOWN 12-12 14:26Z to 14:50Z (24 min)",
               "  (5 DOWN runs totalling 1.9 h; over the last 1440 probes in 3.8 days)"]
            + ["  WI-FI         8 clients; read 1 s ago", "  note: closing line"])
    fitted = view._fit_pane(rows, max_rows=12, max_cols=80)
    assert len(fitted) <= 12, fitted
    assert "  DOWN 12-12 14:26Z to 14:50Z (24 min)" in fitted, fitted
    assert any(r.startswith("  (5 DOWN runs totalling") for r in fitted), fitted

def test_fit_pane_narrow_span_keeps_start_and_end_dates():
    # Live 2026-12-21 20:49Z at 80x24: the OUTAGES span row
    # "  (1 DOWN run totalling 7 min; over the last 1440 probes in 3.4 days
    # (12-18 18:10Z to 12-21 20:49Z))" went through the generic cut at col 78
    # and ended "… (12-18 1 …", losing the end date and the whole span it
    # describes. A narrow pane drops the coverage wording before any date.
    row = ("  (1 DOWN run totalling 7 min; over the last 1440 probes in 3.4 days "
           "(12-18 18:10Z to 12-21 20:49Z))")
    fitted = view._fit_pane(["  OUTAGES", row], max_rows=24, max_cols=80)
    assert len(fitted) == 2, fitted
    span = fitted[1]
    assert len(span) <= 80, span
    assert "1 DOWN run totalling 7 min" in span, span
    assert "12-18 18:10Z to 12-21 20:49Z" in span, span
    assert ";;" not in span, span
    # A roomy pane keeps the full span wording and coverage.
    wide = view._fit_pane(["  OUTAGES", row], max_rows=24, max_cols=192)
    assert wide[1] == row, wide


def test_fit_pane_evicts_old_silences_before_current_router_sections():
    # Live 2026-12-16 04:56Z at 192x42: the outage trim evicted only older
    # DOWN groups, so five old NO PROBES silences kept their rows while the
    # current ROUTER, UPLINK, WAN LINK, TCP RETRANS, ROUTER LOAD, VPN and
    # sing-box LOG readings were cut by rank. The newest DOWN episode, the
    # span note and silences newer than it stay; older history goes first
    # and is named in the cut note.
    silences = ["  NO PROBES 12-1%d 0%d:00Z to 12-1%d 0%d:30Z (30 min): UNKNOWN, not calm" % (i, i, i, i)
                for i in range(5)]
    rows = (["  HOME INTERNET: OK", "  OUTAGES (home internet DOWN, from the probes)"]
            + silences
            + ["  DOWN 12-15 03:15Z to 06:20Z (184 min)",
               "  NO PROBES 12-15 15:02Z to 12-15 15:25Z (24 min): UNKNOWN, not calm",
               "  (2 DOWN runs totalling 3.5 h; over the last 1440 probes in 3.8 days)"]
            + ["  WI-FI         8 clients; read 1 s ago"]
            + ["  ROUTER        router up 1.0 days; read 1 s ago",
               "  UPLINK RATE   311 receive drops in the last 53 min; read 1 s ago",
               "  TCP RETRANS   1% of TCP segments were retransmissions; read 1 s ago"]
            + ["  VPN           sing-box running", "  note: closing line"])
    fitted = view._fit_pane(rows, max_rows=14, max_cols=192)
    assert len(fitted) <= 14, fitted
    assert "  DOWN 12-15 03:15Z to 06:20Z (184 min)" in fitted, fitted
    assert any(r.startswith("  NO PROBES 12-15 15:02Z") for r in fitted), fitted
    kept_silences = [r for r in fitted if r.startswith("  NO PROBES")]
    assert kept_silences[-1] == "  NO PROBES 12-15 15:02Z to 12-15 15:25Z (24 min): UNKNOWN, not calm", fitted
    assert "  NO PROBES 12-10 00:00Z to 12-10 00:30Z (30 min): UNKNOWN, not calm" not in kept_silences, fitted
    assert any(r.startswith("  ROUTER ") for r in fitted), fitted
    summary = next((r for r in fitted if r.startswith("  ... 3 older probe silences")), None)
    assert summary is not None, fitted
    assert "UNKNOWN, not calm" in summary and "12-10 00:00-00:30Z" in summary, fitted
    assert not any("cut to fit the pane" in r and "NO PROBES" in r for r in fitted), fitted


def test_fit_pane_combines_older_down_and_silence_history_in_one_row():
    # Live 2026-12-16 07:45Z at 192x42: one older DOWN and four older probe
    # silences were evicted; the cut note listed the bare word "NO PROBES"
    # four times without times and wrapped onto a second row. The outage note
    # now keeps both counts and the silence spans in one row when it fits.
    silences = ["  NO PROBES 12-13 14:55Z to 12-13 16:58Z (122 min): UNKNOWN, not calm",
                "  NO PROBES 12-13 21:32Z to 12-14 02:17Z (285 min): UNKNOWN, not calm",
                "  NO PROBES 12-14 10:13Z to 12-14 12:13Z (121 min): UNKNOWN, not calm",
                "  NO PROBES 12-15 05:23Z to 12-15 06:20Z (56 min): UNKNOWN, not calm"]
    rows = (["  HOME INTERNET: OK", "  OUTAGES (home internet DOWN, from the probes)",
             "  DOWN 12-12 14:26Z to 12-12 14:50Z (24 min)"]
            + silences
            + ["  DOWN 12-15 03:15Z to 06:20Z (184 min)",
               "  NO PROBES 12-15 15:02Z to 12-15 15:25Z (24 min): UNKNOWN, not calm",
               "  (2 DOWN runs totalling 3.5 h; over the last 1440 probes in 3.8 days)",
               "  WI-FI         8 clients; read 1 s ago",
               "  VPN           sing-box running", "  note: closing line"])
    fitted = view._fit_pane(rows, max_rows=9, max_cols=192)
    assert len(fitted) <= 9, fitted
    note = next((r for r in fitted if r.startswith("  ... 1 older outage episode")), None)
    assert note is not None, fitted
    assert "; 4 older probe silences (UNKNOWN, not calm): " in note, fitted
    assert "12-13 14:55-16:58Z" in note and "12-15 05:23-06:20Z" in note, fitted
    assert sum(1 for r in fitted if r.startswith("  ... 1 older outage episode")) == 1, fitted
    assert not any("cut to fit the pane" in r and "NO PROBES" in r for r in fitted), fitted


def test_cut_prefix_match_does_not_shadow_uplink_rate():
    assert view._cut_prefix_match("  UPLINK RATE   311 receive drops", "  UPLINK ") is False
    assert view._cut_prefix_match("  UPLINK        sing-box running", "  UPLINK ") is True
    assert view._cut_prefix_match("  WAN LINK      eth0", "  WAN LINK") is True
    assert view._cut_label("  UPLINK RATE   311 receive drops") == "UPLINK RATE"

def test_fit_pane_wide_cuts_trend_rows_before_router_counters():
    # Live 2026-12-16 05:26Z at 192x42: HOST BUSY/SPIKES/USUAL/SLOW SINCE
    # were absent from _CUT_RANK, so every router counter was cut while
    # those trend rows stayed. WHERE TIME GOES/TUNNEL TRANSFER (current
    # leg and tunnel-vs-direct) are not trend commentary and stay.
    rows = ["  HOME INTERNET: OK",
            "  HOST BUSY     CPU waiting 12% of the time",
            "  WHERE TIME GOES  reaching the site 80 ms, handshake 774 ms",
            "  TUNNEL TRANSFER  tunnel 0.76 MB/s vs direct 5.7 MB/s",
            "  SLOW SINCE    handshake slow since 12-15 06:00Z, 24 hours",
            "  USUAL         median 914 ms vs typical 935 ms (about usual)",
            "  SPIKES        3 of the last 10 web probes over 1 s",
            "  RECORDED 5-MIN 8 clients; read 1 s ago",
            "  ROUTER        router up 1.0 days; read 1 s ago",
            "  UPLINK        eth0: rx errors 0, dropped 14899; read 1 s ago",
            "  WAN LINK      eth0 1000 Mbps full; read 1 s ago",
            "  UPLINK RATE   311 receive drops in the last 53 min; read 1 s ago",
            "  TCP RETRANS   1% were retransmissions; read 1 s ago",
            "  ROUTER LOAD   load 0.52 (5 min); read 1 s ago",
            "  VPN           sing-box running",
            "  EXIT NODE     all GREEN",
            "  note: closing line"]
    fitted = view._fit_pane(rows, max_rows=13, max_cols=192)
    assert len(fitted) <= 13, fitted
    joined = "\n".join(fitted)
    for gone in ("  HOST BUSY", "  SPIKES", "  USUAL", "  SLOW SINCE"):
        assert not any(r.startswith(gone) for r in fitted), (gone, fitted)
    for kept in ("  ROUTER ", "  UPLINK ", "  WAN LINK", "  UPLINK RATE",
                 "  TCP RETRANS", "  WHERE TIME GOES", "  TUNNEL TRANSFER",
                 "  ROUTER LOAD"):
        assert kept in joined, (kept, fitted)


def test_fit_pane_cutting_recorded_5min_takes_its_embedded_lines():
    # Live 2026-12-16 09:10Z: RECORDED 5-MIN's two embedded continuation
    # rows stayed on the pane unlabeled under WI-FI QUALITY while the cut
    # note said RECORDED 5-MIN was cut. A section is cut whole, embedded
    # lines included.
    rows = ["  HOME INTERNET: OK",
            "  RECORDED 5-MIN 8 clients (2.4 GHz 5; 5 GHz 3); read 1 s ago\n"
            "                    clients over the last hour: █████████\n"
            "                    unchanged over the last 6 reads (rates and signal): iMac-Rozalia",
            "  ROUTER        router up 1.0 days; read 1 s ago",
            "  UPLINK        eth0: rx errors 0, dropped 14899; read 1 s ago",
            "  WAN LINK      eth0 1000 Mbps full; read 1 s ago",
            "  ROUTER LOAD   load 0.52 (5 min); read 1 s ago",
            "  VPN           sing-box running",
            "  EXIT NODE     all GREEN",
            "  note: closing line"]
    fitted = view._fit_pane(rows, max_rows=9, max_cols=192)
    assert len(fitted) <= 9, fitted
    assert not any(r.startswith("  RECORDED 5-MIN") for r in fitted), fitted
    assert not any("clients over the last hour" in r for r in fitted), fitted
    assert not any("unchanged over the last" in r for r in fitted), fitted
    assert any("RECORDED 5-MIN" in r and "cut to fit the pane" in r for r in fitted), fitted
    assert fitted[-1] == "  note: closing line", fitted


def test_fit_pane_wifi_quality_rows_survive_a_crowded_pane():
    # The 5 GHz line and the temperature row were cut while the 2.4 GHz line
    # stayed, so a band could look calm simply because its row was dropped.
    rows = view._fit_pane(_overfull_with_outages(20))
    joined = "\n".join(rows)
    assert "WI-FI QUALITY" in joined, rows
    assert "5 GHz 10.0% of attempts failed" in joined, rows

def test_fit_pane_keeps_the_exit_node_reason_rows():
    # Live 80x24 02:25Z: "2 of 3 not GREEN: note3 UNKNOWN …" survived while
    # note3's reason row, a 17-space continuation of EXIT NODE, was dropped
    # by the fallback as if it were expendable section detail.
    rows = ["MISHE NETWORK", "  HOME INTERNET: OK"]
    rows += [f"  filler{i} a reading" for i in range(30)]
    rows += ["  EXIT NODE     2 of 3 not GREEN: note3 UNKNOWN",
             "                 note3 UNKNOWN: egress file stale",
             "  note: end"]
    fitted = view._fit_pane(rows, max_rows=8, max_cols=200)
    joined = "\n".join(fitted)
    assert "  EXIT NODE" in joined, fitted
    assert "egress file stale" in joined, fitted


def test_fit_pane_keeps_the_wifi_head_when_its_continuations_do_not_fit():
    # Review of release ba60db70: the last middle-drop pass removed any group
    # except EXIT NODE and the note, so a wrapped WI-FI block lost its reading row
    # while less important rows stayed. Its continuations go first, and the head
    # is shortened with a marked omission, not silently.
    wifi = "  WI-FI " + "; ".join(f"band{i} detail" for i in range(60))
    rows = ["MISHE NETWORK", "  HOME INTERNET: OK", wifi, "  DEVICE PING iPad: ok",
            "  EXIT NODE: x", "  note: end"]
    fitted = view._fit_pane(rows, max_rows=8, max_cols=200)
    assert len(fitted) <= 8, fitted
    head = next(r for r in fitted if r.startswith("  WI-FI "))
    assert head.rstrip().endswith("…"), head
    assert "  EXIT NODE" in "\n".join(fitted), fitted


def test_fit_pane_outage_cut_leaves_room_for_the_rows_below():
    # Live 2026-12-12 11:32Z: a nine-episode OUTAGES list was trimmed one
    # episode at a time, so it ate the whole overflow and the UPLINK, TCP
    # RETRANS and sing-box LOG rows were cut instead; a rising drop counter
    # or a tunnel error flood went unseen.
    rows = _overfull_with_outages(40)
    vpn_at = rows.index("  VPN           sing-box running")
    rows[vpn_at:vpn_at] = [
        "  UPLINK        eth0: rx errors 0, dropped 56972 (since router boot)",
        "  TCP RETRANS   0.29% of TCP segments sent in the last hour were retransmissions",
        "  sing-box LOG  170 error lines over the last 59 min",
    ]
    fitted = view._fit_pane(rows)
    assert len(fitted) <= view.PANE_ROWS, fitted
    joined = "\n".join(fitted)
    for kept in ("  UPLINK", "  TCP RETRANS", "  sing-box LOG", "  (over the last"):
        assert kept in joined, (kept, fitted)
    episodes = [r for r in fitted if r.startswith("  DOWN ")]
    assert episodes[-1] == "  DOWN 12-40 09:35Z to 09:45Z (10 min)", fitted


def test_fit_pane_wide_outage_shortening_marks_the_omission():
    # Release 194b25f5 review: on a wide pane the outage loop replaced a
    # wrapped DOWN episode with _one_row(w[0]) -- the first wrapped fragment
    # already fits, so it was kept unchanged and w[1:] vanished with no
    # ellipsis. Shortening the source row must mark the omission.
    episode = ("  DOWN 12-01 09:35Z to 09:45Z (10 min); probe detail "
               + "x " * 50
               + "; cause: cable unplugged at gateway, still investigating upstream trace")
    rows = (["  HOME INTERNET: OK", "  OUTAGES (home internet DOWN, from the probes)"]
            + [episode] * 20
            + ["  (over the last 1440 probes in 3.5 days)",
               "  VPN           sing-box running", "  note: closing line"])
    fitted = view._fit_pane(rows, max_rows=23, max_cols=192)
    assert len(fitted) <= 23, fitted
    assert all(len(r) <= 192 for r in fitted), fitted
    episodes = [r for r in fitted if r.startswith("  DOWN ")]
    assert episodes, fitted
    for kept in episodes:
        assert kept.rstrip().endswith("…"), kept


def test_fit_pane_cuts_a_section_with_its_wrapped_rows():
    # Live 2026-12-12 11:40Z: cutting by row left continuation rows behind
    # ("TCP counters)", a stray sparkline, "marker and trip records)"), so the
    # pane filled with orphaned detail and dropped EXIT NODE and the closing
    # note instead. A section goes whole: its row and its wrapped rows.
    rows = _overfull_with_outages(40)
    vpn_at = rows.index("  VPN           sing-box running")
    rows[vpn_at:vpn_at] = [
        "  TCP RETRANS   0.29% of TCP segments sent in the last hour were " + "retransmissions " * 20,
        "  HOST GUARD    TRIP RECORD 309 min ago, but the router was read 65 s ago " + "and more " * 20,
    ]
    fitted = view._fit_pane(rows)
    assert len(fitted) <= view.PANE_ROWS, fitted
    assert fitted[-1] == "  note: closing line", fitted
    # No continuation without its section: every indented row follows a
    # section row that is still there.
    seen = set()
    for r in fitted:
        if r.startswith("  TCP RETRANS"):
            seen.add("TCP RETRANS")
        if r.startswith("  HOST GUARD"):
            seen.add("HOST GUARD")
        if r.startswith(" " * 16) and "retransmissions" in r:
            assert "TCP RETRANS" in seen, fitted
        if r.startswith(" " * 16) and "and more" in r:
            assert "HOST GUARD" in seen, fitted


def test_fit_pane_keeps_the_closing_note_under_the_cut_name():
    # Live 2026-12-12: a long queue of wrapped sections filled the pane and
    # the cut note, inserted before the last group, took the closing note's
    # row: the pane ended on "... 57 line(s) cut" and lost the note's caveat.
    rows = (["  HOME INTERNET: OK"]
            + ["  ZZZ queue%d  " % i + "x " * 120 for i in range(40)]
            + ["  EXIT NODE     via x.example", "  note: closing line"])
    fitted = view._fit_pane(rows)
    assert len(fitted) <= view.PANE_ROWS, fitted
    assert any("cut to fit the pane" in r for r in fitted), fitted
    assert fitted[-1] == "  note: closing line", fitted


def test_fit_pane_spends_blank_separators_before_a_section():
    # Live 2026-12-12 12:22Z: five blank separator rows survived while eleven
    # sections (UPLINK, WAN LINK, TCP RETRANS, ...) were cut, so a rising WAN
    # drop counter hid behind whitespace. Blanks carry no reading.
    rows = ["  HOME INTERNET: OK"]
    for i in range(30):
        rows += ["", "  section%d    reading %d" % (i, i)]
    rows += ["", "  EXIT NODE     via x.example", "  note: closing line"]
    fitted = view._fit_pane(rows)
    assert len(fitted) <= view.PANE_ROWS, fitted
    # The invariant: a blank may stay only while no section was cut. Blanks go
    # first, so a blank beyond the one before the closing note means every
    # section fit.
    kept = sum(1 for r in fitted if r.startswith("  section"))
    blanks = sum(1 for r in fitted if r == "")
    assert kept == 30 or blanks <= 1, fitted
    assert fitted[-1] == "  note: closing line", fitted


def test_fit_pane_device_ping_truncation_keeps_read_age():
    # Live 2026-12-12 15:46Z: the DEVICE PING cut left "…not answering the LAN
    # (no ARP answer)," with no read age; a reader could not tell fresh silence
    # from a stale producer.
    row = ("  DEVICE PING   UNKNOWN: iMac-Rozalia not answering the LAN "
           "(no ARP answer), still on Wi-Fi (associated but not answering; "
           "no router counters to tell a sleeping device from a dead link); "
           "iMac-Rozalia silent in 2 runs over the last 24 h; "
           "iMac-Rozalia: answers by UTC hour, last 24h (00 to 23): x; read 3 min ago")
    fitted = view._fit_pane([row, "  HOME INTERNET: OK", "  note: closing line"], max_rows=10)
    joined = "\n".join(fitted)
    assert "DEVICE PING" in joined and "iMac-Rozalia" in joined, fitted
    assert "read 3 min ago" in joined, fitted
    assert "(trend cut)" in joined, fitted
    # Live 2026-12-12 20:59Z: the comma cut left "…still on Wi-Fi (associated but not
    # answerin…", mid-parenthesis. The cut must land on a clause boundary.
    device_row = next(r for r in fitted if r.startswith("  DEVICE PING"))
    assert device_row.count("(") == device_row.count(")"), device_row


def test_fit_pane_cuts_device_ping_last():
    # Live 2026-12-12 15:46Z: DEVICE PING was in the first cut group, so the
    # UNKNOWN silent device hid behind the cut note while calmer detail stayed.
    assert view._CUT_RANK[-1] == ("  DEVICE PING",)
    rows = _overfull_with_outages(40)
    rows.insert(rows.index("  VPN           sing-box running"),
                "  DEVICE PING   UNKNOWN: iMac-Rozalia not answering the LAN (no ARP answer); read 3 min ago",
                )
    fitted = view._fit_pane(rows)
    assert len(fitted) <= view.PANE_ROWS, fitted
    assert any(r.startswith("  DEVICE PING") and "iMac-Rozalia" in r for r in fitted), fitted

def test_fit_pane_device_ping_cut_keeps_loss():
    # Live 2026-12-12 21:25Z: loss was glued after the day trend at char ~245 of a
    # 484-char line, past the clause cut, so the pane never showed it while healthy.
    row = ("  DEVICE PING   iMac-Rozalia 117 ms burst avg, 31 ms avg when spaced out "
           "(burst up to 198 ms), 0% loss; "
           "spaced trend x (3 of the last 17 readings, max 33 ms); "
           "day trend y (typical 22 ms, recent 21 ms, about usual over 24 h); "
           "iMac-Rozalia silent in 3 runs over the last 24 h; "
           "iMac-Rozalia: answers by UTC hour, last 24h (00 to 23): x; read 2 min ago")
    fitted = view._fit_pane([row, "  HOME INTERNET: OK", "  note: closing line"], max_rows=10)
    device_row = next(r for r in fitted if r.startswith("  DEVICE PING"))
    assert "0% loss" in device_row, device_row
    assert "read 2 min ago" in device_row, device_row

def test_fit_pane_device_ping_never_splits_a_loss_pair_or_the_marker():
    # Live 2026-12-13 13:49Z (0% burst loss, 5% spaced): at 120 columns the cut
    # landed after "0% loss burst," and textwrap put "5% loss spaced out" on the
    # next row, so the drops read like other detail. At 130 columns the head
    # plus the age marker exceeded the width and "ago (trend cut)" wrapped onto
    # a second row, which says nothing about the reading.
    row = ("  DEVICE PING   iMac-Rozalia 200 ms burst avg, 36 ms avg when spaced out "
           "(spaced out up to 519 ms), 0% loss burst, 5% loss spaced out; "
           "spaced trend x; day trend y; read 1 min ago")
    for cols in (120, 121, 130, 140):
        fitted = view._fit_pane([row], max_rows=10, max_cols=cols)
        assert len(fitted) == 1, (cols, fitted)
        assert len(fitted[0]) <= cols, (cols, fitted)
        assert "loss burst," not in fitted[0] or "loss spaced out" in fitted[0], (cols, fitted[0])
        assert fitted[0].endswith("(trend cut)"), (cols, fitted[0])
    wide = view._fit_pane([row], max_rows=10, max_cols=192)
    assert "0% loss burst, 5% loss spaced out" in wide[0], wide

def test_fit_pane_wide_device_ping_labels_each_loss_pass():
    # "20/74% loss" left the reader to guess which pass each figure was (live
    # 2026-12-15 10:34Z at 192 cols). With room, each figure is named by pass;
    # at 80 cols the short pair stays so it cannot cost a device its name.
    row = ("  DEVICE PING   iPad-Rozalia 20 ms burst avg, 74 ms spaced avg, "
           "20% loss burst, 74% loss spaced out; Redmi-10 4 ms burst avg, "
           "8 ms spaced avg, 0% loss; read 1 min ago")
    wide = view._fit_pane([row], max_rows=10, max_cols=192)
    # At 192 columns the row may fit whole (both passes spelled out with
    # "loss") or be compacted; either way each pass must be named.
    assert ("20% burst/74% spaced loss" in wide[0]
            or ("20% loss burst" in wide[0] and "74% loss spaced out" in wide[0])), wide
    narrow = view._fit_pane([row], max_rows=10, max_cols=80)
    assert len(narrow[0]) <= 80 and "20/74% loss" in narrow[0], narrow


def test_fit_pane_wide_device_ping_keeps_pass_labels_with_four_devices():
    # Live 2026-12-18 02:36Z at 192 cols: four devices, two with band + day
    # median, overflowed the labelled tier and fell back to the unlabelled
    # pair "0/2% loss" / "85/75% loss"; the pane must keep naming each pass
    # (dropping the median and shortening long names is preferable).
    row = ("  DEVICE PING   Redmi-10 176 ms burst avg, 95 ms spaced avg, "
           "0% loss burst, 2% loss spaced out (5 GHz -32 dBm from router); "
           "android-c8555260fe2d8f99 71 ms burst avg, 45 ms spaced avg, 0% loss; "
           "iMac-Rozalia 41 ms burst avg, 19 ms spaced avg, 0% loss; "
           "iPad-Rozalia 5 ms burst avg, 77 ms spaced avg, 85% loss burst, "
           "75% loss spaced out (2.4 GHz -31 dBm from router), "
           "67% median spaced loss over 23 h; spaced trend x; day trend y; "
           "read 1 min ago")
    fitted = view._fit_pane([row], max_rows=10, max_cols=192)
    assert len(fitted) == 1 and len(fitted[0]) <= 192, fitted
    line = fitted[0]
    assert "0% burst/2% spaced loss" in line and "85% burst/75% spaced loss" in line, line
    assert "0/2% loss" not in line and "85/75% loss" not in line, line
    assert "read 1 min ago" in line, line
    for frag in ("Redmi-10", "android-", "iMac-Roz", "iPad-Roz"):
        assert frag in line, line
    # A 150-column pane has room for the labelled pair once the band place is
    # dropped; below 137 columns the labels need more room than the four names,
    # losses, read age and trend-cut marker together, so the short pair stays.
    medium = view._fit_pane([row], max_rows=10, max_cols=150)
    assert len(medium) == 1 and len(medium[0]) <= 150, medium
    assert "0% burst/2% spaced loss" in medium[0] and "85% burst/75% spaced loss" in medium[0], medium
    assert "read 1 min ago" in medium[0], medium
    narrow = view._fit_pane([row], max_rows=10, max_cols=120)
    assert len(narrow) == 1 and len(narrow[0]) <= 120, narrow
    assert "0/2% loss" in narrow[0] and "85/75% loss" in narrow[0], narrow
    assert "read 1 min ago" in narrow[0], narrow
    for frag in ("Redmi-10", "android-", "iMac-Roz", "iPad-Roz"):
        assert frag in narrow[0], narrow

def test_fit_pane_narrow_device_ping_keeps_other_devices_and_loss():
    # Live 2026-12-15 00:27Z at 80 cols: one silent device's 100+ char first
    # clause ate the row ("UNKNOWN: iMac-Rozalia not answering the LAN …;
    # read 3 min ago"), so iPad-Rozalia's 40%/60% loss never showed; the
    # wide-pane special case degenerated to just the age marker.
    row = ("  DEVICE PING   UNKNOWN: iMac-Rozalia not answering the LAN "
           "(no ARP answer), still on Wi-Fi (associated but silent since "
           "22:38Z, 108 min ago; sleep or dead link unknown); "
           "iPad-Rozalia 12 ms burst avg, 9 ms spaced avg, 40% loss burst, "
           "60% loss spaced out; iPhone 5 ms burst avg, 4 ms spaced avg, "
           "0% loss; read 3 min ago")
    fitted = view._fit_pane([row], max_rows=10, max_cols=80)
    assert len(fitted) == 1 and len(fitted[0]) <= 80, fitted
    device_row = fitted[0]
    assert "iMac-Rozalia" in device_row and ("not answering" in device_row or "silent" in device_row), device_row
    assert "iPad-Rozalia" in device_row and "40/60% loss" in device_row, device_row
    assert device_row.count("(") == device_row.count(")"), device_row
    # No silent device: a lossy healthy device still names its loss pair.
    row2 = ("  DEVICE PING   iMac-Rozalia 9 ms burst avg, 14 ms spaced avg, "
            "0% loss; iPad-Rozalia 159 ms burst avg, 30 ms spaced avg, "
            "80% loss burst, 94% loss spaced out; read 2 min ago")
    fitted2 = view._fit_pane([row2], max_rows=10, max_cols=80)
    assert "iPad-Rozalia" in fitted2[0] and "80/94% loss" in fitted2[0], fitted2

def test_fit_pane_narrow_device_ping_four_devices_keeps_loss_and_silent():
    # Live 00:42-00:45Z at 80 cols: with all four named devices present the
    # compact tier ("name N ms") is 108 chars, so the row fell back to a
    # 1-device prefix and iPad's 40/69% loss (and the other devices) vanished.
    # The bare tier drops ms/age and shortens long names, keeping every
    # device, the silent marker and the loss pair.
    row = ("  DEVICE PING   UNKNOWN: iMac-Rozalia not answering the LAN "
           "(no ARP answer), still on Wi-Fi (associated since 00:45Z, "
           "1 min; counters unchanged, sleep or dead link); "
           "Redmi-10 1 ms burst avg, 2 ms spaced avg, 0% loss; "
           "android-c8555260fe2d8f99 19 ms burst avg, 10 ms spaced avg, "
           "0% loss; iPad-Rozalia 164 ms burst avg, 97 ms spaced avg, "
           "40% loss burst, 69% loss spaced out; read 1 min ago")
    fitted = view._fit_pane([row], max_rows=10, max_cols=80)
    assert len(fitted) == 1 and len(fitted[0]) <= 80, fitted
    r = fitted[0]
    assert "40/69% loss" in r, r
    assert "silent" in r, r
    for frag in ("iMac-Roz", "iPad-Roz", "Redmi-10", "android-"):
        assert frag in r, r
    # A "no reply" device (REACHABLE neighbour, silent burst) is a problem
    # word too, not a healthy "name N ms" clause.
    row2 = ("  DEVICE PING   UNKNOWN: iPad-Rozalia no reply, still on Wi-Fi "
            "(associated but silent since 00:42Z, 1 min; sleep or dead link "
            "unknown); Redmi-10 2 ms burst avg, 7 ms spaced avg, 0% loss; "
            "android-c8555260fe2d8f99 72 ms burst avg, 49 ms spaced avg, "
            "0% loss; iMac-Rozalia 43 ms burst avg, 3 ms spaced avg, "
            "0% loss; read 0 min ago")
    fitted2 = view._fit_pane([row2], max_rows=10, max_cols=80)
    assert "silent" in fitted2[0], fitted2
    assert "iMac-Roz" in fitted2[0] and "Redmi-10" in fitted2[0], fitted2


def test_fit_pane_narrow_device_ping_unknown_keeps_silent_loss_and_gone_count():
    # Live 2026-12-24 21:56Z at 80 cols: two phones left Wi-Fi (Redmi-10 and
    # android-…), the iMac was associated but silent and the iPad answered at
    # 85%/81% loss. The row at 80 cols named only the two gone phones, dropped
    # the silent iMac and the iPad's loss pair, and showed no UNKNOWN word.
    # When all four clauses cannot fit, keep UNKNOWN, name the live problems
    # (silent, loss pair) and count the phones that left Wi-Fi.
    row = ("  DEVICE PING   UNKNOWN: Redmi-10 off the Wi-Fi (not listed by "
           "the router) and not answering the LAN, not answering since "
           "01:05Z (20.9 h); android-c8555260fe2d8f99 off the Wi-Fi (not "
           "listed by the router) and not answering the LAN, not answering "
           "since 12-22 00:08Z (2.9 days); iMac-Rozalia not answering the LAN "
           "(no ARP answer), still on Wi-Fi (associated since 18:33Z, 3.4 h; "
           "counters unchanged, sleep or dead link); iPad-Rozalia 5 ms burst "
           "avg, 79 ms spaced avg, 85% loss burst, 75% loss spaced out "
           "(2.4 GHz -38 dBm from router); read 1 min ago")
    fitted = view._fit_pane([row], max_rows=10, max_cols=80)
    assert len(fitted) == 1 and len(fitted[0]) <= 80, fitted
    r = fitted[0]
    assert "UNKNOWN" in r, r
    assert "silent" in r, r
    assert "85/75% loss" in r, r
    assert "2 left Wi-Fi" in r, r


def test_fit_pane_narrow_device_ping_keeps_loss_when_only_one_gone():
    # Live 2026-12-26 07:53Z at 80 cols: android left Wi-Fi, iMac was
    # associated but silent, iPad had 85% loss, Redmi was healthy. The tier
    # pool tried the age-bearing 2-device prefix (android + iMac) before the
    # shorter n=3 compact tier, so the row hid the lossy iPad and Redmi.
    row = ("  DEVICE PING   UNKNOWN: android-c8555260fe2d8f99 off the Wi-Fi "
           "(not listed by the router) and not answering the LAN, not answering "
           "since 02:52Z (5.1 h); iMac-Rozalia not answering the LAN (no ARP "
           "answer), still on Wi-Fi (associated since 05:13Z, 2.7 h; counters "
           "unchanged, sleep or dead link); iPad-Rozalia 152 ms burst avg, "
           "steady pass steady pass unreadable (UNKNOWN), 85% loss "
           "(2.4 GHz -29 dBm from router), 72% median spaced loss over 24 h; "
           "Redmi-10 216 ms burst avg, 120 ms spaced avg, 0% loss; "
           "spaced trend x; day trend y; read 2 min ago")
    fitted = view._fit_pane([row], max_rows=10, max_cols=80)
    assert len(fitted) == 1 and len(fitted[0]) <= 80, fitted
    r = fitted[0]
    assert "85% loss" in r, r
    assert "iMac silent" in r and "android left Wi-Fi" in r, r
    assert "2 min ago" in r, r


def test_fit_pane_narrow_device_ping_keeps_read_age_with_four_devices():
    # Live 80x24 2026-12-21 20:21Z: all four devices and "0/7% loss" fit, but
    # the full "; read 2 min ago" tail was dropped, leaving a reading undated.
    # The shorter marker keeps the same age beside every device; a roomier
    # pane still uses the full "read" wording.
    row = ("  DEVICE PING   Redmi-10 126 ms burst avg, 101 ms spaced avg, 0% loss; "
           "android-c8555260fe2d8f99 72 ms burst avg, 69 ms spaced avg, 0% loss; "
           "iMac-Rozalia 56 ms burst avg, 27 ms spaced avg, 0% loss; "
           "iPad-Rozalia 49 ms burst avg, 43 ms spaced avg, 0% loss burst, "
           "7% loss spaced out (2.4 GHz -31 dBm from router); "
           "spaced trend x; day trend y; read 2 min ago")
    narrow = view._fit_pane([row], max_rows=10, max_cols=80)
    assert len(narrow) == 1 and len(narrow[0]) <= 80, narrow
    assert narrow[0].endswith(" …; 2 min ago"), narrow
    assert "0/7% loss" in narrow[0], narrow
    for frag in ("Redmi-10", "android-…", "iMac-Roz…", "iPad-Roz…"):
        assert frag in narrow[0], narrow
    roomy = view._fit_pane([row], max_rows=10, max_cols=120)
    assert "read 2 min ago" in roomy[0], roomy


def test_fit_pane_wide_device_ping_keeps_every_device():
    # Live 2026-12-15 00:52Z at 192 cols: the clause cut kept only iPad's
    # first clause, so iMac's open 2 h silence run, Redmi and android's loss
    # never showed, though a compact all-device summary fits easily. The
    # history clauses ("silent in N runs", "answers by UTC hour") describe
    # past runs, not devices, and must not be compacted as devices.
    row = ("  DEVICE PING   UNKNOWN: iMac-Rozalia not answering the LAN "
           "(no ARP answer), still on Wi-Fi (associated since 00:45Z, "
           "1 min; counters unchanged, sleep or dead link); "
           "Redmi-10 1 ms burst avg, 2 ms spaced avg, 0% loss; "
           "android-c8555260fe2d8f99 19 ms burst avg, 10 ms spaced avg, "
           "0% loss; iPad-Rozalia 164 ms burst avg, 97 ms spaced avg, "
           "40% loss burst, 69% loss spaced out; "
           "Redmi-10 silent in 1 run over the last 24 h; "
           "iPad-Rozalia: answers by UTC hour, last 24h (00 to 23): x; read 1 min ago")
    fitted = view._fit_pane([row], max_rows=10, max_cols=192)
    assert len(fitted) == 1 and len(fitted[0]) <= 192, fitted
    r = fitted[0]
    assert "40% burst/69% spaced loss" in r, r
    for frag in ("iMac-Rozalia", "iPad-Rozalia", "Redmi-10", "android-"):
        assert frag in r, r
    assert "read 1 min ago" in r, r
    assert r.count("iPad-Rozalia") == 1 and r.count("Redmi-10") == 1, r

def test_fit_pane_cuts_speed_only_after_router_counters():
    # Live 2026-12-13 03:52Z: at 80x24 the pane cut SPEED/UPLOAD in the
    # second group, so the household window never showed how fast the
    # connection is, while ROUTER LOAD and uplink counter detail survived.
    rows = ["  HOME INTERNET: OK",
            "  SPEED         37.9 down Mbps",
            "  UPLOAD        32.2 up Mbps",
            "  ROUTER LOAD   detail a",
            "  ROUTER        up 1d",
            "  UPLINK        eth0 ok",
            "  WAN LINK      ok",
            "  UPLINK RATE   ok",
            "  TCP RETRANS   ok",
            "  VPN           ok",
            "  HOST GUARD    ok",
            "  sing-box LOG  ok",
            "  DEVICE PING   ok",
            "  EXIT NODE     ok",
            "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=10, max_cols=80)
    assert len(fitted) <= 10, fitted
    assert any(r.startswith("  SPEED") for r in fitted), fitted
    assert any(r.startswith("  UPLOAD") for r in fitted), fitted


def test_fit_pane_cut_note_names_whole_sections_and_counts_the_rest():
    # Live 2026-12-13 03:52Z: the cut note was sliced at max_cols, so on an
    # 80-col pane its tail section names were silently lost. It also grew to
    # four rows of 23 (05:00Z), so names fill whole lines up to a cap and the
    # rest is one "and N more": a name is never split, and the count is exact.
    rows = ["  HOME INTERNET: OK",
            "  RECORDED 5-MIN x",
            "  ROUTER LOAD   x",
            "  ROUTER        x",
            "  UPLINK        x",
            "  WAN LINK      x",
            "  UPLINK RATE   x",
            "  TCP RETRANS   x",
            "  PAPERVPN END  x",
            "  VPN           x",
            "  HOST GUARD    x",
            "  sing-box LOG  x",
            "  SPEED         x",
            "  DEVICE PING   x",
            "  EXIT NODE     ok",
            "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=8, max_cols=50)
    assert len(fitted) <= 8, fitted
    assert all(len(r) <= 50 for r in fitted), fitted
    joined = "\n".join(fitted)
    assert "cut to fit the pane" in joined, fitted
    note_lines = [r for r in fitted if "cut to fit the pane" in r or r.startswith("    ")]
    note_text = " ".join(note_lines)
    assert len(note_lines) <= 2, fitted
    # Whole names only: the first named sections are complete, not sliced.
    for name in ("RECORDED 5-MIN", "ROUTER LOAD"):
        assert name in note_text, (name, fitted)
    # Every name that did not fit is accounted for by the count.
    total = int(note_text.split("reading(s) cut")[0].split()[-1])
    listed = note_text.split(":", 1)[1]
    names, _, tail = listed.rpartition(" and ")
    more = int(tail.split()[0]) if tail.endswith("more") else 0
    named = len([n for n in names.split(",") if n.strip()])
    assert named + more == total, (note_text, fitted)


def test_cut_note_does_not_name_dropped_section_headings():
    # Live 2026-12-16 08:02Z at 192x42: two section headings dropped as
    # overhead were listed in the cut note as "ROUTER AND LOCAL LINK,
    # INTERNET" while the router LAN ping, gstatic.com and cloudflare.com rows
    # stayed visible under them. A heading is not a reading and must not be
    # named as a cut one.
    rows = ["  HOME INTERNET: OK",
            "  ROUTER AND LOCAL LINK (ping, average of 5)",
            "  router (LAN)   0.5 ms",
            "  INTERNET (secure web pages, full time to finish)",
            "  gstatic.com    1014 ms",
            "  cloudflare.com 1003 ms",
            "  ROUTER LOAD    x",
            "  ROUTER         y",
            "  UPLINK         x",
            "  WAN LINK       x",
            "  UPLINK RATE    x",
            "  EXIT NODE      ok",
            "",
            "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=10, max_cols=192)
    assert len(fitted) <= 10, fitted
    joined = "\n".join(fitted)
    note = joined.split("cut to fit the pane", 1)[1]
    assert "ROUTER AND LOCAL LINK" not in note, fitted
    assert "INTERNET" not in note, fitted
    assert "ROUTER LOAD, ROUTER" in note, fitted
    assert "2 reading(s) cut" in joined, fitted
    assert any(r.startswith("  router (LAN)") for r in fitted), fitted
    assert any(r.startswith("  gstatic.com") for r in fitted), fitted


def test_cut_label_keeps_a_multiword_row_label():
    # Live 2026-12-14 22:44Z at 80x24: the cut note said HOST, SLOW, WHERE and
    # TUNNEL for HOST BUSY, SLOW SINCE, WHERE TIME GOES and TUNNEL TRANSFER, so
    # a reader could not tell which readings went.
    assert view._cut_label("  HOST BUSY     CPU waiting 13% of the time") == "HOST BUSY"
    assert view._cut_label("  SLOW SINCE    not slow in the newest hour") == "SLOW SINCE"
    assert view._cut_label("  WHERE TIME GOES  reaching the site 2 ms") == "WHERE TIME GOES"
    assert view._cut_label("  TUNNEL TRANSFER  tunnel 1.86 MB/s vs direct") == "TUNNEL TRANSFER"
    assert view._cut_label("  NO PROBES 12-14 10:13Z to 12-14 12:13Z") == "NO PROBES"
    # The label column's wide gap ends the run: the value is not a label even
    # when it starts with an uppercase word.
    assert view._cut_label("  OUTAGES (home internet DOWN, from the probes)") == "OUTAGES"
    # A continuation row has no label; it still never reads as a bare number.
    assert view._cut_label("                5 GHz 3.8% last 56 min") == "5 GHz"


def test_one_row_keeps_head_and_age():
    # A shortened reading must look shortened and still show how fresh it is.
    row = ("  DNS lookup                 59 ms  " + "▆" * 40
           + "  (the connect time below includes a lookup; cached answers are faster); sample 124 s old")
    short = view._one_row(row, 80)
    assert len(short) <= 80, short
    assert short.startswith("  DNS lookup"), short
    assert short.endswith(" …; sample 124 s old"), short


def test_one_row_keeps_short_rows_untouched():
    row = "  HOME INTERNET: OK"
    assert view._one_row(row, 80) == row

def test_value_first_trims_a_long_age_clause_to_its_age():
    # Live 2026-12-14 08:20Z at 80 columns: SPEED kept "DOWN 35.4 Mbps" but the
    # age clause "measured 6.1 h ago (5 MB download, night only); faster than
    # usual vs ..." was too long to count as the age, so the pane showed no age.
    row = ("  SPEED         DOWN 35.4 Mbps, measured 6.1 h ago (5 MB download, night only); "
           "faster than usual vs 21.6 Mbps over 13 earlier nights (10.9 to 38)")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert "35.4 Mbps" in short, short
    assert short.endswith(" …; measured 6.1 h ago"), short


def test_value_first_finds_an_age_nested_in_a_parenthetical():
    # UPLINK's only age sits inside "(since router boot; read 112 s ago)", which
    # is not a clause of its own at the top level.
    row = ("  UPLINK        eth0: rx errors 0, dropped 14899; tx errors 0, dropped 0 "
           "(since router boot; read 112 s ago)")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert short.endswith(" …; read 112 s ago"), short



def test_value_first_keeps_an_old_age_before_a_trailing_note_or_inside_a_parenthetical():
    # Live 80x24 2026-12-21 18:36Z: EXIT NODE said "all GREEN: mesh-home GREEN,
    # note3 GREEN …" with its "oldest 5 min old" freshness cut, and HOST BUSY
    # dropped the age nested as "(probe 18:36:47Z, 99 s old)".
    row = ("  EXIT NODE     all GREEN: mesh-home GREEN, note3 GREEN, imac-rozalia GREEN; "
           "oldest 5 min old   (read-only, the egress duties' files)")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert short.endswith(" …; oldest 5 min old"), short
    row = ("  HOST BUSY     CPU waiting 86% of the time, disk/IO waiting 1% "
           "(probe 2026-12-21T18:36:47Z, 99 s old)")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert short.endswith(" …; 99 s old"), short


def test_value_first_keeps_the_measured_value_and_the_age():
    # Live 2026-12-13 05:52Z: a plain clause cut left "SPEED  DOWN …" with no
    # Mbps and "DNS lookup" with only its sparkline.
    row = ("  DNS lookup                 59 ms  " + "▆" * 40
           + "  (the connect time below includes a lookup; cached answers are faster); sample 124 s old")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert short.startswith("  DNS lookup")
    assert "59 ms" in short, short
    assert short.endswith(" …; sample 124 s old"), short


def test_value_first_keeps_an_aligned_field_whole_never_a_unitless_number():
    # Live 2026-12-21 17:09Z at 80x24: the gateway row read
    # "router (LAN)  0.4 ms  0% loss   jitter …; sample 181 s old" -- the
    # probe HAD jitter_ms 0.02, and the same ellipsis is what the view prints
    # when jitter was not measured at all. A word cut inside the aligned
    # "jitter 0.06 ms" field must not happen: keep the field whole or drop it.
    row = ("  router (LAN)              0.4 ms  0% loss   jitter 0.06 ms    "
           + "\u2582" * 40 + "  worst loss 0% (over 3.4 days); sample 40 s old")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert "jitter 0.06 ms" in short, short  # the number keeps its unit
    assert not short.split(";")[0].rstrip().endswith("jitter"), short
    assert short.endswith(" …; sample 40 s old"), short


def test_shortened_stale_row_keeps_the_stale_verdict_at_80_columns():
    # The last-probe header is spared the cut, but at 80 columns the narrow
    # shortening dropped its trailing STALE: a dead producer's last numbers
    # then read calm. STALE is a verdict, so it survives beside the age, once,
    # and only when the row is actually stale.
    rows = [{"at": "2026-12-14T20:00:00Z"}]
    stale = view.probe_age_line(rows, view.STALE_S + 60, 40)
    short = view._value_first(stale, 80)
    assert len(short) <= 80, short
    assert short.count("STALE") == 1, short
    assert short.endswith("STALE"), short
    fresh = view.probe_age_line(rows, 20, 40)
    assert "STALE" not in view._value_first(fresh, 80)


def test_shortened_rows_keep_every_verdict_not_only_stale():
    # The same cut decides WEAK SIGNAL and COLLAPSE: at 80 columns the Wi-Fi
    # row kept its client counts and lost WEAK SIGNAL, so a house with a weak
    # client read healthy, and the tunnel row lost COLLAPSE. Each verdict is
    # kept (once) when the pane can hold it, and never invented when the row
    # does not carry it.
    weak = ("  WI-FI         7 clients (2.4 GHz 5; 5 GHz 2), weak devices: "
            "iMac-Rozalia -81 dBm on 2.4 GHz  WEAK SIGNAL; read 0 s ago")
    collapse = ("  TUNNEL TRANSFER  tunnel 1.2 Mbps vs direct 12.4 Mbps (10x slower)"
                " COLLAPSE   (read-only; 1 MB each way)")
    for row, word in ((weak, "WEAK SIGNAL"), (collapse, "COLLAPSE")):
        for shortener in (view._value_first, view._one_row):
            short = shortener(row, 80)
            assert len(short) <= 80, short
            assert short.count(word) == 1, (word, short)
            assert short.count("read 0 s ago") <= 1, short
        calm = row.replace(word, "")
        assert word not in view._value_first(calm, 80), calm


def test_value_first_keeps_a_whole_numbered_clause_and_drops_a_long_run():
    # A clause carrying a number is kept whole before a long sparkline: the
    # clause cut mid-way would drop the number it exists to show.
    row = ("  gstatic.com  302 ms  " + "▇" * 20 + " failed in last 10: 0;"
           + "  the explanation is long enough not to fit the pane at all; sample 46 s old")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert "failed in last 10: 0" in short, short
    assert short.endswith(" …; sample 46 s old"), short


def test_value_first_ranks_a_measured_field_ahead_of_the_sparkline(monkeypatch):
    # Live 80x24 2026-12-21 18:06Z: the gateway row kept "0% loss" and the
    # sparkline but dropped "jitter 0.01 ms" -- the pane showed no jitter while
    # the probe had measured one, the same silent absence as "jitter UNKNOWN".
    # Pin the clock to the observed instant: run hours later the row turns
    # STALE and the verdict marker's budget displaces a different clause.
    monkeypatch.setattr(view.time, "time", lambda: view.nb.utc_epoch("2026-12-21T18:06:00Z"))
    data = [{"at": "2026-12-21T17:56:00Z",
             "gateway": {"avg_ms": 0.4, "loss_pct": 0, "jitter_ms": 0.06}}]
    row = view.gateway_line(data)
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert "jitter 0.06 ms" in short, short
    assert "; sample " in short, short



def test_value_first_keeps_a_short_row_untouched():
    row = "  HOME INTERNET: OK"
    assert view._value_first(row, 80) == row


def test_value_first_never_repeats_a_clause():
    # Live 2026-12-13 06:26Z: both bands print ", noise -53 dBm", so the
    # repeated clause was kept twice while the 5 GHz band's clause was dropped.
    row = ("  WI-FI RADIO   2.4 GHz ch 2 (2.417 GHz), noise -53 dBm; "
           "5 GHz ch 40 (5.2 GHz), noise -53 dBm; read 10 s ago"
           "   (read-only iwinfo on the router)")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert short.count("noise -53 dBm") == 1, short


def test_value_first_charges_each_repeated_field_it_prints():
    # Review of 719a82f0b (2026-12-23): the keep set held field texts, so two
    # identical head fields were charged once and printed twice, overflowing
    # the row's budget by one field. Each occurrence must be kept or dropped
    # on its own.
    row = "  X  100 ms  jitter 0.06 ms  jitter 0.06 ms; sample 40 s old"
    for cols in (48, 50, 55):
        short = view._value_first(row, cols)
        assert len(short) <= cols, (cols, short)
        assert short.count("jitter 0.06 ms") <= 1, (cols, short)
    # Both copies still print when the pane has room for both.
    wide = view._value_first(row, 80)
    assert wide.count("jitter 0.06 ms") == 2, wide


def test_narrow_radio_row_keeps_both_bands_beside_the_age():
    # Live 2026-12-17 17:11Z at 80 columns: the generic narrow cut kept only
    # "2.4 GHz ch 4 (2.427 GHz) …; read 128 s ago", dropping the 5 GHz channel
    # without a word. A narrow pane must not read like a one-band house.
    row = ("  WI-FI RADIO   2.4 GHz ch 4 (2.427 GHz); 5 GHz ch 40 (5.2 GHz); "
           "noise -54 dBm on every radio (the driver's one figure, not per band); "
           "read 128 s ago   (read-only iwinfo on the router)")
    short = view._wifi_radio_one_row(row, 80)
    assert len(short) <= 80, short
    assert short.startswith("  WI-FI RADIO   2.4 GHz ch 4; 5 GHz ch 40;"), short
    assert "read 128 s ago" in short, short
    fitted = view._fit_pane([row], max_rows=5, max_cols=80)
    assert fitted == [short], fitted


def test_narrow_radio_row_names_an_unknown_band_and_keeps_stale():
    row = ("  WI-FI RADIO   2.4 GHz ch 11 (2.462 GHz); "
           "5 GHz UNKNOWN (missing from the newest read); "
           "noise -50 dBm on every radio (the driver's one figure, not per band); "
           "read 400 s ago  STALE   (read-only iwinfo on the router)")
    short = view._wifi_radio_one_row(row, 80)
    assert len(short) <= 80, short
    assert "2.4 ch 11" in short and "5 GHz UNKNOWN" in short, short
    assert short.count("STALE") == 1 and "read 400 s ago" in short, short


def test_narrow_radio_row_keeps_different_per_band_noise_and_both_bands():
    row = ("  WI-FI RADIO   2.4 GHz ch 1 (2.412 GHz), noise -49 dBm; "
           "5 GHz ch 36 (5.18 GHz), noise -55 dBm; read 12 s ago"
           "   (read-only iwinfo on the router)")
    short = view._wifi_radio_one_row(row, 80)
    assert len(short) <= 80, short
    assert "2.4" in short and "5" in short and "ch 36" in short, short
    assert "-49" in short and "-55" in short, short
    assert short.endswith("read 12 s ago"), short


def test_value_first_keeps_the_value_when_the_head_alone_overflows():
    # A long head (no clause before the value) must not lose the value: a bare
    # word-boundary cut kept "0.07% of" without the minutes it covers.
    row = ("  TCP RETRANS   0.07% of TCP segments sent in the last 57 min were "
           "retransmissions (602 of 858497), about usual (0.056% over 6 earlier hours)")
    short = view._value_first(row, 80)
    assert len(short) <= 80, short
    assert short.startswith("  TCP RETRANS   0.07% of"), short


def test_narrow_pane_shortens_rows_instead_of_wrapping():
    # Live 2026-12-13 03:52Z: wrapping 150-400 column rows into 2-5 rows each
    # left SPEED and UPLOAD cut on the 80x24 pane.
    rows = ["  HOME INTERNET: OK",
            "  SPEED         37.9 down Mbps, measured 3 h ago; faster than usual",
            "  USUAL         " + "median 311 ms vs typical 393 ms; " * 4,
            "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=23, max_cols=80)
    assert all(len(r) <= 80 for r in fitted), fitted
    assert any(r.startswith("  SPEED") for r in fitted), fitted


def test_narrow_pane_ranks_speed_over_the_trend_rows():
    # Live 2026-12-13 05:11Z: USUAL, SPIKES, SLOW SINCE, WHERE TIME GOES and
    # TUNNEL TRANSFER filled rows while SPEED and UPLOAD were cut next.
    rows = ["  HOME INTERNET: OK"]
    rows += ["  probe %02d  %d ms  0%% loss  sample 1 min old" % (i, i) for i in range(10)]
    rows += ["  USUAL     median 311 ms vs typical 393 ms (about usual)",
             "  SPIKES    0 of the last 10 web probes over 1 s",
             "  SLOW SINCE    not slow in the newest hour (median 192 ms)",
             "  WHERE TIME GOES  reaching the site 65 ms; handshake 187 ms",
             "  TUNNEL TRANSFER  tunnel 1.8 MB/s vs direct 5.7 MB/s",
             "  SPEED  37.9 down Mbps", "  UPLOAD  32.2 up Mbps",
             "  WI-FI  6 clients; read 1 s ago", "  EXIT NODE  all GREEN",
             "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=18, max_cols=80)
    assert len(fitted) <= 18, fitted
    assert any(r.startswith("  SPEED") for r in fitted), fitted
    assert any(r.startswith("  UPLOAD") for r in fitted), fitted

def test_narrow_pane_keeps_the_vpn_line():
    # Live 2026-12-13 07:59Z: the 80x24 pane showed SPEED, UPLOAD, WI-FI and
    # EXIT NODE but cut VPN whole ("... 22 line(s) cut"), so a narrow reader
    # could not tell whether sing-box/tun0 was running.
    rows = ["  HOME INTERNET: OK"]
    rows += ["  probe %02d  %d ms  0%% loss  sample 1 min old" % (i, i) for i in range(10)]
    rows += ["  USUAL     median 311 ms vs typical 393 ms (about usual)",
             "  SPIKES    0 of the last 10 web probes over 1 s",
             "  SPEED  37.9 down Mbps", "  UPLOAD  32.2 up Mbps",
             "  WI-FI  6 clients; read 1 s ago", "  EXIT NODE  all GREEN",
             "  VPN     sing-box running, tun0 up on the router; read 120 s ago",
             "  sing-box LOG  170 error lines over the last 59 min",
             "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=18, max_cols=80)
    assert len(fitted) <= 18, fitted
    assert any(r.startswith("  VPN") and "sing-box running" in r for r in fitted), fitted
    assert any(r.startswith("  SPEED") for r in fitted), fitted
    assert any(r.startswith("  UPLOAD") for r in fitted), fitted


def test_narrow_cut_note_is_capped_at_two_rows():
    # The note must not cost more rows than it explains.
    rows = ["  HOME INTERNET: OK"] + ["  ROUTER LOAD   x"] + ["  UPLINK RATE   x"]
    rows += ["  detail %d %s" % (i, "word " * 40) for i in range(40)]
    rows += ["  EXIT NODE  ok", "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=12, max_cols=80)
    assert len(fitted) <= 12, fitted
    note = [r for r in fitted if "cut to fit the pane" in r or r.startswith("    ")]
    assert 1 <= len(note) <= 2, (note, fitted)
    assert any("and " in r and "more" in r for r in note), note


def test_narrow_pane_keeps_device_ping_and_wifi_quality_bands():
    # Live 2026-12-14 08:54Z at 80x24: DEVICE PING (whether a household device
    # answers) and the 5 GHz WI-FI QUALITY continuation were cut by rank
    # while HOST BUSY (diagnostic context for surviving web rows) and the bare
    # OUTAGES heading stayed. The charter asks who is weak on Wi-Fi; one band
    # must not look calm because its row was dropped.
    rows = ["  HOME INTERNET: OK",
            "  HOST BUSY     CPU waiting 4% of the time (probe 1 min ago)",
            "  OUTAGES (home internet DOWN, from the probes)",
            "  DOWN 12-12 14:26Z to 14:50Z (24 min); router restarted at 14:28Z",
            "  WI-FI QUALITY 2.4 GHz 22.5% of attempts failed; read 1 s ago",
            "                5 GHz 10.0% of attempts failed; much worse than usual",
            "                radio 59 C; read 1 s ago",
            "  DEVICE PING   iMac-Rozalia 117 ms burst avg, 0% loss; read 2 min ago",
            "  VPN           sing-box running, tun0 up on the router; read 1 s ago",
            "  EXIT NODE     all GREEN"]
    rows += ["  detail %02d reading filler filler filler" % i for i in range(6)]
    rows += ["  note: closing"]
    fitted = view._fit_pane(rows, max_rows=11, max_cols=80)
    assert len(fitted) <= 11, fitted
    joined = "\n".join(fitted)
    assert "DEVICE PING" in joined and "iMac-Rozalia" in joined, fitted
    assert "5 GHz 10.0% of attempts failed" in joined, fitted
    # The cut note may still name HOST BUSY (the cut-note label is now its
    # whole two-word name); what must not survive is its row.
    assert not any(r.startswith("  HOST BUSY") for r in fitted), fitted
    assert fitted[-1] == "  note: closing", fitted

def test_narrow_pane_cuts_the_radio_temperature_before_a_wifi_band():
    # Live 2026-12-14 13:47Z at 80x24: the WI-FI QUALITY continuations were what
    # kept gstatic/cloudflare (the charter's "how well is the internet
    # reachable") off the pane, and the only continuation left once the bands
    # were spared was "radio 57 C" -- a temperature, not a band's health. At 9
    # rows the old spare kept the radio row and dropped the 5 GHz band row.
    rows = ["  HOME INTERNET: OK",
            "  gstatic.com               609 ms  failed in last 40: 0; sample 1 s old",
            "  DNS lookup                199 ms; sample 1 s old",
            "  SPEED         DOWN 35.4 Mbps; measured 1 h ago",
            "  WI-FI QUALITY 2.4 GHz 22.5% of attempts failed; read 1 s ago",
            "                5 GHz 10.0% of attempts failed; much worse than usual",
            "                radio 57 C; read 1 s ago",
            "  VPN           sing-box running; read 1 s ago",
            "  EXIT NODE     all GREEN",
            "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=9, max_cols=80)
    assert len(fitted) <= 9, fitted
    joined = "\n".join(fitted)
    assert "5 GHz 10.0% of attempts failed" in joined, fitted
    assert "radio 57 C" not in joined, fitted
    assert fitted[-1] == "  note: closing", fitted

def test_narrow_pane_keeps_both_web_timings_before_the_outage_span():
    # Live 2026-12-14 14:36Z at 80x24: gstatic survived but cloudflare.com was
    # cut while the outage span line (a total over days) and the LAN router
    # ping were spared by the fallback. The secure-web rows are the charter's
    # reachability answer beside the verdict, so they are spared in the
    # fallback and in the note-making drop; at 13 rows the old code cut
    # cloudflare and kept the span, the new code keeps both web rows.
    rows = ["  HOME INTERNET: OK",
            "  router (LAN)              0.5 ms 0% loss; sample 3 s old",
            "  INTERNET (secure web pages, full time to finish)",
            "  gstatic.com               434 ms; sample 3 s old",
            "  cloudflare.com            509 ms; sample 3 s old",
            "  DNS lookup                  1 ms; sample 3 s old",
            "  SPEED         DOWN 35.4 Mbps; measured 12.3 h ago",
            "  OUTAGES (home internet DOWN, from the probes)",
            "  DOWN 12-10 22:12Z to 22:19Z (7 min)",
            "  DOWN 12-11 09:35Z to 09:45Z (10 min)",
            "  DOWN 12-12 14:26Z to 14:50Z (24 min)",
            "  (5 DOWN runs totalling 1.9 h; over the last 1440 probes in 3.8 days)",
            "  WI-FI         7 clients; read 0 s ago",
            "  VPN           sing-box running; read 1 s ago",
            "  EXIT NODE     all GREEN"]
    rows += ["  detail %02d reading filler filler filler" % i for i in range(9)]
    rows += ["", "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=13, max_cols=80)
    assert len(fitted) <= 13, fitted
    joined = "\n".join(fitted)
    assert "gstatic.com" in joined and "434 ms" in joined, fitted
    assert "cloudflare.com" in joined and "509 ms" in joined, fitted
    assert fitted[-1] == "  note: closing", fitted

def test_narrow_pane_keeps_the_dns_lookup_line():
    # Live 2026-12-14 13:30Z at 80x24: DNS lookup (the charter's name-resolution
    # latency) was cut by the note-making drop while USUAL/SPIKES trend rows
    # survived in a fuller synthetic frame, so spare every narrow cut path.
    rows = ["  HOME INTERNET: OK",
            "  DNS lookup                199 ms  spark; sample 129 s old",
            "  HOST BUSY     CPU waiting 4% of the time (probe 1 min ago)",
            "  USUAL         median 423 ms vs typical 356 ms (about usual)",
            "  SPIKES        1 of the last 10 web probes over 1 s",
            "  SPEED         DOWN 35.4 Mbps; measured 11.2 h ago",
            "  OUTAGES (home internet DOWN, from the probes)",
            "  DOWN 12-12 14:26Z to 14:50Z (24 min); router restarted at 14:28Z",
            "  WI-FI QUALITY 2.4 GHz 22.5% of attempts failed; read 1 s ago",
            "                5 GHz 10.0% of attempts failed; much worse than usual",
            "  DEVICE PING   iMac-Rozalia 117 ms burst avg, 0% loss; read 2 min ago",
            "  VPN           sing-box running, tun0 up on the router; read 1 s ago",
            "  EXIT NODE     all GREEN"]
    rows += ["  detail %02d reading filler filler filler" % i for i in range(6)]
    rows += ["  note: closing"]
    fitted = view._fit_pane(rows, max_rows=11, max_cols=80)
    assert len(fitted) <= 11, fitted
    joined = "\n".join(fitted)
    assert "DNS lookup" in joined and "199 ms" in joined, fitted
    assert "DEVICE PING" in joined, fitted
    assert fitted[-1] == "  note: closing", fitted

def test_narrow_pane_keeps_the_lan_router_ping():
    # Live 2026-12-14 15:22Z at 80x24: a 56-line raw frame replayed at 23 rows
    # cut the LAN router ping while the outage span stayed; sparing it kept
    # every other survivor and spent the OUTAGES heading instead (the
    # "... N older outage episodes" note, the newest DOWN row and the span
    # still explain the list). Gateway latency is how a reader tells a local
    # fault from an ISP one, so spare it in the fallback and the note drop.
    rows = ["  HOME INTERNET: OK",
            "  router (LAN)              0.4 ms 0% loss; sample 3 s old",
            "  gstatic.com               4424 ms; sample 3 s old",
            "  cloudflare.com            1150 ms; sample 3 s old",
            "  DNS lookup                308 ms; sample 3 s old",
            "  SPEED         DOWN 35.4 Mbps; measured 13.1 h ago",
            "  OUTAGES (home internet DOWN, from the probes)",
            "  DOWN 12-10 22:12Z to 22:19Z (7 min)",
            "  DOWN 12-12 14:26Z to 14:50Z (24 min)",
            "  (5 DOWN runs totalling 1.9 h; over the last 1440 probes in 3.8 days)",
            "  WI-FI         7 clients; read 0 s ago",
            "  VPN           sing-box running; read 1 s ago",
            "  EXIT NODE     all GREEN"]
    rows += ["  detail %02d reading filler filler filler" % i for i in range(9)]
    rows += ["", "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=13, max_cols=80)
    assert len(fitted) <= 13, fitted
    joined = "\n".join(fitted)
    assert "router (LAN)" in joined and "0.4 ms" in joined, fitted
    assert "gstatic.com" in joined and "cloudflare.com" in joined, fitted
    assert "12-12 14:26Z" in joined, fitted
    assert fitted[-1] == "  note: closing", fitted

def test_narrow_live_frame_keeps_device_ping_upload_and_vpn_over_span_and_rate_steps():
    # Live 80x24 2026-12-26 11:42Z: the fallback's last resort dropped from the
    # back, spending UPLOAD, VPN and DEVICE PING while the old probe-silence
    # span and the link-rate step continuations kept their rows. Two household
    # devices were silent and the main pane showed neither. Rate steps and the
    # span yield first; the silence episode itself still carries start/end.
    rows = ["MISHE NETWORK  11:42:38Z   code a3d82ac4e; UNKNOWN if not measured",
            "  HOME INTERNET: OK",
            "  last probe: 120s ago   (probes about 3.4 min apart)",
            "  router (LAN)              0.5 ms jitter 0.03 ms; sample 120 s old",
            "  gstatic.com               1309 ms failed in last 40: 0; sample 120 s old",
            "  cloudflare.com            1148 ms failed in last 40: 0; sample 120 s old",
            "  DNS lookup                 66 ms; sample 120 s old",
            "  SPEED         DOWN 28.5 Mbps; measured 9.4 h ago",
            "  UPLOAD        UP 27.3 Mbps; measured 9.4 h ago",
            "  OUTAGES (home internet DOWN, from the probes)",
            "  ... 1 older probe silence (UNKNOWN, not calm): 12-26 01:54-02:17Z",
            "  (over the last 1440 probes in 3.4 days (12-23 01:26Z to 12-26 11:40Z))",
            "  WI-FI         5 clients (2.4 GHz 3; 5 GHz 2); read 34 s ago",
            "  WI-FI RADIO   2.4 GHz ch 13; 5 GHz ch 48; noise -58 dBm; read 75 s ago",
            "  WI-FI QUALITY 2.4 GHz 27.4% last 55 min, about usual, 4.0 sends/s; read 1 s ago",
            "                5 GHz 5.4% last 55 min, about usual, 6.3 sends/s",
            "                rate iPad 2.4GHz 180/146→114/137, since 12-25 16Z",
            "                rate Redmi-10 5GHz 380/433→292/433, since 12-26 07Z",
            "  EXIT NODE     2 of 3 not GREEN: note3 UNKNOWN; oldest 5 min old",
            "                 note3 UNKNOWN: the phone is not connected over USB",
            "                 imac-rozalia UNKNOWN: may be asleep (on Wi-Fi at -25 dBm)",
            "  DEVICE PING   UNKNOWN: android-c8555260fe2d8f99 off the Wi-Fi (not listed by the router) "
            "and not answering the LAN, not answering since 02:52Z (8.9 h); iMac-Rozalia not answering "
            "the LAN (no ARP answer), still on Wi-Fi; iPad-Rozalia 85% loss burst, 98% loss spaced out; "
            "Redmi-10 0% loss; read 1 min ago",
            "  VPN           sing-box running, tun0 up on the router; read 1 s ago",
            "  note: pings to public addresses are not used: the router answers them itself,",
            "  so they look fast even when the internet is down. Internet checks are secure page loads."]
    fitted = view._fit_pane(rows, max_rows=23, max_cols=80)
    assert len(fitted) <= 23, fitted
    assert all(len(r) <= 80 for r in fitted), [len(r) for r in fitted]
    joined = "\n".join(fitted)
    assert any(r.startswith("  DEVICE PING") and "iMac" in r and "iPad" in r
               and "android" in r and "min ago" in r for r in fitted), fitted
    assert any(r.startswith("  UPLOAD") for r in fitted), fitted
    assert any(r.startswith("  VPN") for r in fitted), fitted
    assert "older probe silence" in joined and "01:54-02:17Z" in joined, fitted
    assert "link-rate step" in joined, fitted
    assert fitted[-1].startswith("  so they look fast"), fitted

def test_narrow_cut_note_spends_the_blank_before_the_outages_heading():
    # Live 2026-12-14 16:04Z at 80x24: making the note's second row cut the
    # OUTAGES heading while the blank separator before the closing note
    # stayed. The blank carries no reading, so it goes first and the heading
    # stays beside the newest DOWN row, the older-episodes note and the span.
    rows = ["  HOME INTERNET: OK",
            "  router (LAN)   1 ms",
            "  gstatic.com    100 ms",
            "  cloudflare.com 100 ms",
            "  SPEED   1 Mbps",
            "  UPLOAD  1 Mbps",
            "  OUTAGES (home internet DOWN, from the probes)",
            "  ... 4 older outage episodes cut to fit the pane",
            "  DOWN 12-12 14:26Z to 14:50Z (24 min)",
            "  (5 DOWN runs totalling 1.9 h; over the last 1440 probes)",
            "  WI-FI   6 clients",
            "  VPN     sing-box running",
            "  EXIT NODE  all GREEN",
            "",
            "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=10, max_cols=80)
    assert len(fitted) <= 10, fitted
    joined = "\n".join(fitted)
    assert joined.count("OUTAGES") == 1, fitted  # the heading, not named as a cut
    assert "  OUTAGES (home internet DOWN, from the probes)" in fitted, fitted
    # At 10 rows the span and newest DOWN rows are still cut; what the fix
    # buys is that the blank, not the heading, is what goes for the note.
    assert "OUTAGES" not in joined.split("cut to fit the pane", 1)[1], fitted
    assert fitted[-1] == "  note: closing", fitted

def test_narrow_cut_note_fills_the_first_line_before_reserving_its_tail():
    # Live 2026-12-14 17:10Z at 80 cols: the first note line stopped at
    # "…USUAL" (49 cols) reserving room for " and 15 more", while " SPIKES"
    # fit whole and the second line still had room for one more name.
    # Only the last note line carries the tail, so only it reserves room.
    rows = ["  HOME INTERNET: OK",
            "  ROUTER AND LOCAL LINK (ping, average of 5)",
            "  INTERNET (secure web pages, full time to finish)",
            "  HOST BUSY     x",
            "  USUAL         x",
            "  SPIKES        x",
            "  SLOW SINCE    x",
            "  WHERE TIME GOES x",
            "  TUNNEL TRANSFER x",
            "  RECORDED 5-MIN x",
            "  ROUTER LOAD   x",
            "  ROUTER        y",
            "  UPLINK        x",
            "  WAN LINK      x",
            "  UPLINK RATE   x",
            "  TCP RETRANS   x",
            "  PAPERVPN END  x",
            "  HOST GUARD    x",
            "  sing-box LOG  x",
            "  EXIT NODE     ok",
            "",
            "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=6, max_cols=80)
    assert len(fitted) <= 6, fitted
    note = [r for r in fitted if "cut to fit the pane" in r or r.startswith("    ")]
    assert len(note) == 2, fitted
    # The first line grew until the next name could not fit beside it: no
    # room was held back for the tail on a line that does not carry it.
    assert " and " not in note[0], note
    nxt = note[1].strip().split(",")[0].split(" and ")[0]
    assert len(note[0]) + 2 + len(nxt) > 80, note
    assert " and " in note[1] and note[1].endswith("more"), note
    assert fitted[-1] == "  note: closing", fitted

def test_narrow_pane_keeps_router_load_breach():
    # Live 2026-12-27 05:45Z at 80x24: ROUTER LOAD was cut whole by rank and
    # its generic shortener kept the load number while dropping "over the
    # self-limit for 53 min", so a sustained router overload (duty RED from
    # 30 min) was visible nowhere while HOME INTERNET still read OK.
    rows = ["  HOME INTERNET: OK",
            "  last probe: 92s ago",
            "  router (LAN)   0.5 ms",
            "  gstatic.com    1014 ms",
            "  cloudflare.com 1003 ms",
            "  DNS lookup     60 ms",
            "  SPEED          DOWN 28.5 Mbps",
            "  UPLOAD         UP 11.1 Mbps",
            "  WI-FI          6 clients",
            "  WI-FI RADIO    2.4 GHz ch 13",
            "  WI-FI QUALITY  2.4 GHz 24% failed",
            "  DEVICE PING    all fine",
            "  VPN            sing-box running",
            "  EXIT NODE      2 of 3 not GREEN",
            "  HOST BUSY      x", "  USUAL          x", "  SPIKES         x",
            "  SLOW SINCE     x", "  WHERE TIME GOES x", "  TUNNEL TRANSFER x",
            "  RECORDED 5-MIN x",
            "  ROUTER LOAD   load 2.10 (5 min), free RAM 80 MB, over the self-limit "
            "for 53 min (limit: load 1, free RAM 120 MB), busiest sing-box 60% CPU; "
            "read 10 s ago",
            "  ROUTER         x", "  UPLINK         x", "  WAN LINK       x",
            "  UPLINK RATE    x", "  TCP RETRANS    x", "  PAPERVPN END   x",
            "  HOST GUARD     x", "  ARP            x", "  CHANNEL        x",
            "  note: closing"]
    fitted = view._fit_pane(rows, max_rows=24, max_cols=80)
    assert len(fitted) <= 24, fitted
    load = [r for r in fitted if r.startswith("  ROUTER LOAD")]
    assert len(load) == 1, fitted
    assert len(load[0]) <= 80, load
    assert "load 2.10" in load[0] and "over the self-limit for 53 min" in load[0], load
    assert "read 10 s ago" in load[0], load
    assert fitted[-1] == "  note: closing", fitted
    # A calm ROUTER LOAD row is still cut by rank on the same crowded pane.
    calm = [r.replace("over the self-limit for 53 min (limit: load 1, free RAM 120 MB)",
                      "within the self-limit (limit: load 1, free RAM 120 MB)")
            for r in rows]
    fitted_calm = view._fit_pane(calm, max_rows=24, max_cols=80)
    assert not any(r.startswith("  ROUTER LOAD") for r in fitted_calm), fitted_calm


def test_router_load_one_row_keeps_breach_phrase_and_age():
    row = ("  ROUTER LOAD   load 2.10 (5 min), free RAM 80 MB, over the self-limit "
           "for 53 min (limit: load 1, free RAM 120 MB), busiest sing-box 60% CPU; "
           "read 10 s ago  STALE")
    short = view._router_load_one_row(row, 80)
    assert len(short) <= 80 and short.startswith("  ROUTER LOAD"), short
    assert "over the self-limit for 53 min" in short, short
    assert "read 10 s ago" in short and "STALE" in short, short
    paused = ("  ROUTER LOAD   UNKNOWN (router paused to spare it; next read about "
              "05:50 UTC: skipped: load): last real load 2.10 (5 min), free RAM 80 MB, "
              "read 4 min ago, over the self-limit for 53 min")
    short = view._router_load_one_row(paused, 80)
    assert len(short) <= 80 and short.startswith("  ROUTER LOAD"), short
    assert "UNKNOWN" in short and "over the self-limit for 53 min" in short, short
    assert "read 4 min ago" in short, short
    # A non-breaching row keeps the existing generic shortening.
    calm = ("  ROUTER LOAD   load 0.52 (5 min), free RAM 231 MB, within the self-limit "
            "(limit: load 1, free RAM 120 MB), busiest sing-box 16% CPU; read 10 s ago")
    assert view._router_load_one_row(calm, 80) == view._value_first(calm, 80)


def test_router_boot_logs_reads_saved_and_failed_flags_from_reboot_rows():
    rows = [{"ts": 1000.0, "ok": True, "uptime_s": 587373},
            {"ts": 1300.0, "ok": True, "uptime_s": 299, "boot_log": "router-boot-x.log"},
            {"ts": 1900.0, "ok": True, "uptime_s": 10, "boot_log_error": "ssh timed out"}]
    assert view.router_boot_logs(rows) == {1300.0: "saved", 1900.0: "failed"}


def test_outage_names_whether_the_boot_log_was_kept():
    data = [_probe("2026-12-12T14:23:00Z", False), _probe("2026-12-12T14:26:00Z", True),
            _probe("2026-12-12T14:27:00Z", False)]
    reboot = (view.nb.utc_epoch("2026-12-12T14:28:00Z"), view.nb.utc_epoch("2026-12-12T14:24:00Z"))
    saved = view.outage_lines(data, reboots=[reboot], boot_logs={reboot[0]: "saved"})[0]
    assert "boot log kept for diagnosis" in saved, saved
    failed = view.outage_lines(data, reboots=[reboot], boot_logs={reboot[0]: "failed"})[0]
    assert "boot log could not be kept" in failed and "UNKNOWN" in failed, failed
    plain = view.outage_lines(data, reboots=[reboot])[0]
    assert "boot log" not in plain, plain


def _lease_row(ts, host, ip, ok=True):
    return {"ts": ts, "ok": ok, "leases": [{"host": host, "ip": ip}] if ip else []}


def test_lease_move_says_same_device_moved_without_showing_addresses():
    now = 1_798_842_854.0
    rows = [
        _lease_row(now - 7200, "iPad", "192.168.8.235"),
        _lease_row(now - 3600, "iPad", "192.168.8.235"),
        _lease_row(now - 1800, "iPad", "192.168.8.201"),
        _lease_row(now - 600, "iPad", "192.168.8.201"),
    ]
    text = view.lease_move_text("iPad-Rozalia", now, rows=rows)
    assert text.startswith("moved to a new address at "), text
    assert "192.168" not in text, text


def test_lease_move_is_silent_when_address_never_changed_or_read_failed():
    now = 1_798_842_854.0
    steady = [_lease_row(now - 600 * k, "iPad", "192.168.8.201") for k in range(4)]
    assert view.lease_move_text("iPad-Rozalia", now, rows=steady) == ""
    # A failed read and a read with no lease for the device are skipped, not counted as moves.
    gappy = [_lease_row(now - 900, "iPad", "192.168.8.201"),
             _lease_row(now - 800, "iPad", "192.168.8.201", ok=False),
             _lease_row(now - 700, "Redmi-10", "192.168.8.203"),
             _lease_row(now - 600, "iPad", "192.168.8.201")]
    assert view.lease_move_text("iPad-Rozalia", now, rows=gappy) == ""


def test_lease_move_older_than_a_day_is_not_named():
    now = 1_798_842_854.0
    old = [_lease_row(now - 3 * 86400, "Redmi-10", "192.168.8.203"),
           _lease_row(now - 2 * 86400, "Redmi-10", "192.168.8.210"),
           _lease_row(now - 2 * 86400 + 600, "Redmi-10", "192.168.8.210")]
    assert view.lease_move_text("Redmi-10", now, rows=old) == ""


def test_lease_move_is_shown_on_the_live_192_column_device_row(monkeypatch):
    # The move used to be a trend clause: _fit_pane cuts the DEVICE PING trend appendix
    # at the live 192-column pane width, so a real move was never visible. It rides the
    # device clause and survives the compact all-device tiers when the pane has room,
    # without trading away the other devices' latencies.
    now = 1_798_842_854.0
    devices = {
        "Redmi-10": {"ok": True, "avg_ms": 200, "loss_pct": 0,
                     "steady_avg_ms": 90, "steady_loss_pct": 0},
        "android-c8555260fe2d8f99": {"ok": True, "avg_ms": 56, "loss_pct": 0,
                                     "steady_avg_ms": 40, "steady_loss_pct": 0},
        "iMac-Rozalia": {"ok": True, "avg_ms": 30, "loss_pct": 0,
                         "steady_avg_ms": 18, "steady_loss_pct": 0},
        "iPad-Rozalia": {"ok": True, "avg_ms": 20, "loss_pct": 0,
                         "steady_avg_ms": 12, "steady_loss_pct": 0},
    }
    device_rows = [{"ts": now - 60, "devices": devices}]
    lease_rows = [_lease_row(now - 3600, "iPad", "192.168.8.201"),
                  _lease_row(now - 1200, "iPad", "192.168.8.201"),
                  _lease_row(now - 600, "iPad", "192.168.8.235")]
    monkeypatch.setattr(view.nb, "read_device_ping_rows", lambda path: device_rows)
    monkeypatch.setattr(view, "router_rows", lambda: lease_rows)
    line = view.devices_line(now)
    assert "moved to a new address at" in line, line
    assert "192.168" not in line, line
    row = "  DEVICE PING   " + line + "   (named household devices, read-only pings)"
    wide = view._fit_pane([row], max_rows=41, max_cols=192)[0]
    assert "moved to a new address at" in wide, wide
    assert "192.168" not in wide, wide
    for latency in ("200 ms", "56 ms", "30 ms"):
        assert latency in wide, wide
    # On a narrow 120-column pane the move note yields to the readings instead of
    # shortening devices down to bare names.
    narrow = view._fit_pane([row], max_rows=41, max_cols=120)[0]
    assert "moved to a new address" not in narrow, narrow
    for latency in ("200 ms", "56 ms", "30 ms"):
        assert latency in narrow, narrow


def test_lease_move_is_shown_for_a_silent_device_on_the_192_column_pane():
    row = ("  DEVICE PING   UNKNOWN: iMac-Rozalia not answering the LAN (no ARP answer), "
           "still on Wi-Fi (associated but silent since 22:41Z (1.8 h)), "
           "moved to a new address at 23:10Z; "
           "Redmi-10 176 ms burst avg, 95 ms spaced avg, 0% loss; "
           "android-c8555260fe2d8f99 71 ms burst avg, 45 ms spaced avg, 0% loss; "
           "iPad-Rozalia 5 ms burst avg, 77 ms spaced avg, 0% loss; "
           "spaced trend x; day trend y; read 1 min ago")
    wide = view._fit_pane([row], max_rows=10, max_cols=192)[0]
    assert "moved to a new address at 23:10Z" in wide, wide
    assert "UNKNOWN:" in wide and "iMac-Roz…" in wide, wide
    for latency in ("176 ms", "71 ms", "5 ms"):
        assert latency in wide, wide
    assert len(wide) <= 192, wide

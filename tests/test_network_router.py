"""Router reading: parsing of the read-only router output. A malformed reading is a ValueError, never a pass."""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import network_router as nr  # noqa: E402

SAMPLE = """UPTIME 569000.12
RADIO ra0
AA:BB:CC:00:00:01  -29 dBm / unknown (SNR -29)  0 ms ago
\tRX: 39.0 MBit/s, MCS 4, 20MHz                      0 Pkts.
\tTX: 130.0 MBit/s, MCS 14, 20MHz                    0 Pkts.
\texpected throughput: unknown
AA:BB:CC:00:00:02  -9 dBm / unknown (SNR -9)  0 ms ago
\tRX: 86.0 MBit/s, VHT-MCS 8, 20MHz, VHT-NSS 1         0 Pkts.
\tTX: 100.0 MBit/s, VHT-MCS 9, 20MHz, VHT-NSS 1         0 Pkts.
RADIO rax0
78:8A:86:FC:48:16  -32 dBm / unknown (SNR -32)  0 ms ago
\tRX: 234.0 MBit/s, VHT-MCS 5, 80MHz, VHT-NSS 1         0 Pkts.
\tTX: 433.0 MBit/s, VHT-MCS 9, 80MHz, VHT-NSS 1         0 Pkts.
LEASES
1794500000 aa:bb:cc:00:00:01 192.168.8.50 iPad-Rozalia 01:aa
1794500001 aa:bb:cc:00:00:02 192.168.8.51 * 01:bb
WAN
{"up": true, "uptime": 123456, "l3_device": "eth0"}
LINKS
1: lo: <LOOPBACK,UP> mtu 65536 qdisc noqueue state UNKNOWN
    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00
    RX:  bytes  packets errors dropped  missed   mcast
    1000     10      0       0       0       0
    TX:  bytes  packets errors dropped carrier collsns
    1000     10      0       0       0       0
2: eth0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq_codel state UP
    link/ether 00:11:22:33:44:55 brd ff:ff:ff:ff:ff:ff
    RX:  bytes  packets errors dropped  missed   mcast
    987654321 1234567 7      42      0       9
    TX:  bytes  packets errors dropped carrier collsns
    123456789 765432  3       5       0       0
3: eth1: <BROADCAST,UP> mtu 1500 qdisc noop state DOWN
    RX:  bytes  packets errors dropped  missed   mcast
    0        0       0       0       0       0
    TX:  bytes  packets errors dropped carrier collsns
    0        0       0       0       0       0
PHY
device eth0
speed 1000
duplex full
carrier_up_count 2
carrier_down_count 2
WAN_STAT rx_packets 1234567
WAN_STAT rx_dropped 42
"""


def test_clients_names_bands_and_rates():
    body = nr.parse(SAMPLE)
    assert body["uptime_s"] == 569000
    assert body["wan"] == {"up": True, "uptime_s": 123456}
    assert body["uplink"] == {"device": "eth0", "rx_errors": 7, "rx_dropped": 42,
                              "tx_errors": 3, "tx_dropped": 5}
    c = body["clients"]
    assert len(c) == 3
    assert c[0]["name"] == "iPad-Rozalia" and c[0]["band"] == "2.4" and c[0]["dbm"] == -29
    assert c[0]["rx"] == 39.0 and c[0]["tx"] == 130.0
    assert c[1]["name"] == "unnamed device"  # lease hostname "*"
    assert c[2]["band"] == "5" and c[2]["name"] == "unnamed device"  # MAC not in the leases


def test_leases_carry_address_host_and_hashed_id():
    body = nr.parse(SAMPLE)
    assert body["leases"][0] == {"ip": "192.168.8.50", "host": "iPad-Rozalia",
                                 "id": nr.client_id("aa:bb:cc:00:00:01")}
    assert body["leases"][1]["host"] == ""  # lease hostname "*"
    assert "aa:bb:cc:00:00:01" not in json.dumps(body)


def test_mac_is_hashed_not_shown():
    body = nr.parse(SAMPLE)
    text = json.dumps(body)
    assert "AA:BB" not in text and "78:8A" not in text
    assert all(len(x["id"]) == 8 for x in body["clients"])


def test_unreadable_output_is_an_error():
    try:
        nr.parse("garbage")
    except ValueError:
        return
    raise AssertionError("no uptime line must be a ValueError")


def test_failed_run_is_a_row_not_a_pass():
    row = nr._row(1.0, error="ssh exit 255: no route")
    assert row["ok"] is False and "error" in row and "clients" not in row


def test_trim_keeps_two_days():
    now = 1_000_000.0
    rows = [{"ts": now - 3 * 86400}, {"ts": now - 60}]
    assert nr.trim(rows, now) == [{"ts": now - 60}]


def test_wan_physical_link_is_read_from_the_router_sysfs_values():
    body = nr.parse(SAMPLE)
    assert body["wan_link"] == {"device": "eth0", "speed_mbps": 1000, "duplex": "full",
                                "carrier_up": 2, "carrier_down": 2,
                                "rx_packets": 1234567, "rx_dropped": 42}


def test_missing_wan_phy_values_stay_none_not_zero():
    body = nr.parse("UPTIME 10.0\nPHY\ndevice eth0\nspeed \nduplex unknown\ncarrier_down_count 1\n")
    assert body["wan_link"] == {"device": "eth0", "speed_mbps": None, "duplex": "unknown",
                                "carrier_up": None, "carrier_down": 1,
                                "rx_packets": None, "rx_dropped": None}
    assert nr.parse("UPTIME 10.0\nPHY\ndevice \nspeed 1000\n")["wan_link"] is None


def test_uplink_counters_read_the_wan_device_only():
    body = nr.parse(SAMPLE)
    assert body["uplink"]["device"] == "eth0"  # not lo, not eth1


def test_uplink_unknown_when_wan_device_has_no_block():
    text = SAMPLE.replace('"l3_device": "eth0"', '"l3_device": "wwan9"')
    assert nr.parse(text)["uplink"] is None


def test_uplink_unknown_without_links_section():
    text = SAMPLE.split("LINKS")[0]
    assert nr.parse(text)["uplink"] is None



TCP_HEADER = ("Tcp: RtoAlgorithm RtoMin RtoMax MaxConn ActiveOpens PassiveOpens AttemptFails "
              "EstabResets CurrEstab InSegs OutSegs RetransSegs InErrs OutRsts InCsumErrors")


def _tcp(header, values):
    return SAMPLE.replace("PHY\n", f"TCP\n{header}\nTcp: {values}\nPHY\n")


def test_tcp_counters_are_read_by_header_name():
    # OutSegs is column 11 of the value row and RetransSegs column 12: a positional read shifted by
    # the header's own "Tcp:" field recorded InSegs and OutSegs instead (the 2026-12-11 false 53-81%).
    body = nr.parse(_tcp(TCP_HEADER, "1 200 120000 -1 1401058 32469 63220 14226 97 118858859 96676953 699001 734 2771563 261"))
    assert body["tcp"] == {"out_segs": 96676953, "retrans_segs": 699001}


def test_tcp_unknown_not_zero_when_a_counter_is_missing():
    assert nr.parse(SAMPLE)["tcp"] is None
    assert nr.parse(_tcp(TCP_HEADER, "1 200"))["tcp"] is None
    no_retrans = TCP_HEADER.replace(" RetransSegs", "")
    assert nr.parse(_tcp(no_retrans, "1 200 120000 -1 1 2 3 4 5 6 7"))["tcp"] is None
    assert nr.parse(_tcp(TCP_HEADER, "1 200 120000 -1 1 2 3 4 5 6 x 7"))["tcp"] is None


def test_router_load_and_free_ram_are_read_from_the_same_pass():
    text = SAMPLE.replace("LINKS\n", "LOAD\n0.42 0.30 0.25 1/200 999\nMemTotal:  235000 kB\nMemAvailable:  180224 kB\nLINKS\n")
    assert nr.parse(text)["router_load"] == {"load_1m": 0.42, "load_5m": 0.30, "mem_available_mb": 176.0}


def test_router_load_unknown_not_zero_when_missing():
    assert nr.parse(SAMPLE)["router_load"] is None
    partial = SAMPLE.replace("LINKS\n", "LOAD\nnot a load line\nLINKS\n")
    assert nr.parse(partial)["router_load"] is None


def _loaded(ts, load, mem, load5=None):
    """A real router read. load is the 1-minute value; load5 defaults to the same so old-style tests stay about one number."""
    load5 = load if load5 is None else load5
    return {"ts": ts, "ok": True, "router_load": {"load_1m": load, "load_5m": load5, "mem_available_mb": mem}}


def test_a_one_minute_burst_alone_does_not_hold_the_probe_off():
    # the 2026-11-15 case: 1-minute load 2.56 spiked on a router whose 5-minute average was calm
    assert nr.backoff_reason([_loaded(1000.0, 2.56, 200.0, load5=0.45)], 1060.0) is None


def test_sustained_five_minute_load_holds_the_probe_off():
    assert nr.backoff_reason([_loaded(1000.0, 0.3, 200.0, load5=1.2)], 1060.0) is not None


def test_row_without_five_minute_load_falls_back_to_one_minute():
    old = {"ts": 1000.0, "ok": True, "router_load": {"load_1m": 1.4, "mem_available_mb": 200.0}}
    assert nr.backoff_reason([old], 1060.0) is not None


def test_over_the_load_limit_holds_the_probe_off_for_the_cooldown():
    rows = [_loaded(1000.0, 1.4, 200.0)]
    assert nr.backoff_reason(rows, 1060.0) is not None
    assert nr.backoff_reason(rows, 1000.0 + nr.COOLDOWN_S + 1) is None


def test_free_ram_under_the_floor_also_holds_the_probe_off():
    assert nr.backoff_reason([_loaded(1000.0, 0.1, 100.0)], 1060.0) is not None


def test_within_limit_missing_or_no_rows_never_hold_off():
    assert nr.backoff_reason([_loaded(1000.0, 0.2, 240.0)], 1060.0) is None
    assert nr.backoff_reason([{"ts": 1000.0, "ok": True, "router_load": None}], 1060.0) is None
    assert nr.backoff_reason([], 1060.0) is None


def test_skipped_row_does_not_hide_the_last_real_load():
    skipped = {"ts": 1500.0, "ok": False, "error": "skipped"}
    assert nr.backoff_reason([_loaded(1000.0, 1.4, 200.0), skipped], 1600.0) is not None


def test_main_skips_ssh_while_held_off(tmp_path, monkeypatch):
    home = tmp_path
    (home / "network").mkdir()
    import json as _json
    import time as _time
    now = _time.time()
    (home / "network" / "router.jsonl").write_text(_json.dumps(_loaded(now - 60, 1.4, 200.0)) + "\n")
    calls = []
    monkeypatch.setattr(nr, "measure", lambda now=None: calls.append(now) or {"ts": now, "ok": True})
    assert nr.main(["--home", str(home)]) == 3
    assert calls == []
    last = _json.loads((home / "network" / "router.jsonl").read_text().splitlines()[-1])
    assert last["ok"] is False and "self-limit" in last["error"]


def test_skipped_row_carries_last_real_load_and_its_age(tmp_path, monkeypatch):
    home = tmp_path
    (home / "network").mkdir()
    import json as _json
    import time as _time
    now = _time.time()
    (home / "network" / "router.jsonl").write_text(_json.dumps(_loaded(now - 120, 1.4, 200.0)) + "\n")
    monkeypatch.setattr(nr, "measure", lambda now=None: {"ts": now, "ok": True})
    assert nr.main(["--home", str(home)]) == 3
    last = _json.loads((home / "network" / "router.jsonl").read_text().splitlines()[-1])
    assert last["ok"] is False and "self-limit" in last["error"]
    assert last["last_load"]["mem_available_mb"] == 200.0
    assert 115 <= last["last_load_age_s"] <= 130


def test_router_top_process_is_the_busiest_row_of_top():
    text = SAMPLE.replace("LINKS\n", "TOP\n  707 1 root S 2300m 0% 72% /usr/bin/sing-box run -c /etc/sing-box/config.json\nLINKS\n")
    assert nr.parse(text)["router_top"] == {"command": "sing-box", "cpu_pct": 72.0}


def test_router_top_absent_or_unparsable_is_none_not_a_guess():
    assert nr.parse(SAMPLE)["router_top"] is None
    assert nr.parse(SAMPLE.replace("LINKS\n", "TOP\nnot a top row\nLINKS\n"))["router_top"] is None


def test_boot_capture_is_triggered_by_an_uptime_step_backwards():
    rows = [{"ts": 1000.0, "ok": True, "uptime_s": 587373}]
    assert nr.boot_capture_needed(rows, 60.0) is True
    assert nr.boot_capture_needed(rows, 588000.0) is False


def test_first_kept_read_captures_only_a_fresh_boot():
    assert nr.boot_capture_needed([], 120.0) is True
    assert nr.boot_capture_needed([], 3600.0) is False


def test_failed_boot_capture_retries_only_while_that_boot_is_fresh():
    rows = [{"ts": 1000.0, "ok": True, "uptime_s": 30.0, "boot_log_error": "ssh timed out"}]
    assert nr.boot_capture_needed(rows, 330.0) is True
    assert nr.boot_capture_needed(rows, 900.0) is False


def test_saved_boot_capture_is_not_repeated():
    rows = [{"ts": 1000.0, "ok": True, "uptime_s": 30.0, "boot_log": "router-boot-x.log"}]
    assert nr.boot_capture_needed(rows, 330.0) is False


def test_main_saves_boot_evidence_after_a_restart(tmp_path, monkeypatch):
    import json as _json
    import time as _time
    home = tmp_path
    (home / "network").mkdir()
    now = _time.time()
    old = {"ts": now - 300, "ok": True, "uptime_s": 500000,
           "router_load": {"load_1m": 0.1, "load_5m": 0.1, "mem_available_mb": 200.0}}
    (home / "network" / "router.jsonl").write_text(_json.dumps(old) + "\n")
    monkeypatch.setattr(nr, "measure", lambda now=None: {
        "ts": now, "ok": True, "uptime_s": 60, "router_load": {"load_1m": 0.1, "load_5m": 0.1, "mem_available_mb": 200.0}})
    calls = []
    monkeypatch.setattr(nr, "capture_boot", lambda h, t: calls.append(t) or ("router-boot-x.log", None))
    assert nr.main(["--home", str(home)]) == 0
    last = _json.loads((home / "network" / "router.jsonl").read_text().splitlines()[-1])
    assert last["boot_log"] == "router-boot-x.log" and len(calls) == 1


def test_main_records_a_failed_boot_capture_instead_of_dropping_it(tmp_path, monkeypatch):
    import json as _json
    import time as _time
    home = tmp_path
    (home / "network").mkdir()
    now = _time.time()
    old = {"ts": now - 300, "ok": True, "uptime_s": 500000}
    (home / "network" / "router.jsonl").write_text(_json.dumps(old) + "\n")
    monkeypatch.setattr(nr, "measure", lambda now=None: {"ts": now, "ok": True, "uptime_s": 60})
    monkeypatch.setattr(nr, "capture_boot", lambda h, t: (None, "ssh exit 255: Host unreachable"))
    assert nr.main(["--home", str(home)]) == 0
    last = _json.loads((home / "network" / "router.jsonl").read_text().splitlines()[-1])
    assert last["boot_log_error"] == "ssh exit 255: Host unreachable" and "boot_log" not in last


def test_capture_boot_writes_the_evidence_and_reports_failures(tmp_path, monkeypatch):
    import subprocess
    seen = []

    def ok(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="=== UPTIME ===\n123.0 456.0\n=== LOGREAD ===\nearly boot\n", stderr="")

    monkeypatch.setattr(nr.subprocess, "run", ok)
    name, err = nr.capture_boot(tmp_path, 1797800000.0)
    assert err is None and name.startswith("router-boot-") and name.endswith(".log")
    text = (tmp_path / "network" / name).read_text()
    assert "read-only capture at" in text and "=== UPTIME ===" in text and "early boot" in text
    assert "router" in seen[0] and "dmesg" in seen[0][-1] and "logread" in seen[0][-1]

    monkeypatch.setattr(nr.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="nothing", stderr=""))
    name, err = nr.capture_boot(tmp_path, 1797800100.0)
    assert name is None and "UPTIME" in err

    monkeypatch.setattr(nr.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 255, stdout="", stderr="Host unreachable"))
    name, err = nr.capture_boot(tmp_path, 1797800200.0)
    assert name is None and "ssh exit 255" in err

"""The network window's EXIT NODE line reads the egress duty's file and is never a calm GREEN by accident.

A missing, unreadable or stale file is UNKNOWN; a RED or unknown client is named.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sys.path.insert(0, str(REPO / "tools"))
view = load(REPO / "tools" / "network_view.py", "network_view_exit_under_test")


def write(tmp_path, results, age_s=0.0):
    path = tmp_path / "egress-fleet.json"
    path.write_text(json.dumps({"results": results}), encoding="utf-8")
    t = 1_000_000.0
    os.utime(path, (t, t))
    return path, t + age_s


def test_missing_file_is_unknown(tmp_path):
    line = view.exit_line(now=1.0, paths=[tmp_path / "egress-absent.json"])
    assert "UNKNOWN" in line and "no reading yet" in line


def test_all_green_fresh_file(tmp_path):
    path, now = write(tmp_path, [{"client": "mesh-home", "state": "GREEN"}, {"client": "note3", "state": "GREEN"}], age_s=60)
    line = view.exit_line(now=now, paths=[path])
    assert line.startswith("all GREEN: mesh-home GREEN, note3 GREEN")
    assert "oldest 1 min old" in line


def test_red_client_is_named(tmp_path):
    path, now = write(tmp_path, [{"client": "mesh-home", "state": "GREEN"}, {"client": "note3", "state": "RED"}])
    line = view.exit_line(now=now, paths=[path])
    assert line.startswith("1 of 2 not GREEN")
    assert "note3 RED" in line


def test_odd_state_is_unknown_not_green(tmp_path):
    path, now = write(tmp_path, [{"client": "mesh-home", "state": "BLUE"}])
    line = view.exit_line(now=now, paths=[path])
    assert "mesh-home UNKNOWN" in line
    assert "all GREEN" not in line


def test_stale_file_is_unknown(tmp_path):
    path, now = write(tmp_path, [{"client": "mesh-home", "state": "GREEN"}], age_s=0)
    line = view.exit_line(now=now + view.EGRESS_STALE_S + 60, paths=[path])
    assert "UNKNOWN" in line and "min old" in line


def test_corrupt_file_is_unknown(tmp_path):
    path = tmp_path / "egress-fleet.json"
    path.write_text("{not json", encoding="utf-8")
    assert "could not be read" in view.exit_line(now=1.0, paths=[path])


def test_non_green_client_names_its_cause(tmp_path):
    path, now = write(tmp_path, [
        {"client": "mesh-home", "state": "GREEN", "reasons": []},
        {"client": "imac-rozalia", "state": "UNKNOWN",
         "reasons": ["the client could not be reached: ssh: connect to host 192.168.8.214 port 22: No route to host"]},
    ])
    line = view.exit_line(now=now, paths=[path], presence={})
    head, detail = line.split("\n")
    assert head.startswith("1 of 2 not GREEN")
    assert "mesh-home GREEN" in head and "imac-rozalia UNKNOWN" in head
    assert "imac-rozalia UNKNOWN: the client could not be reached" in detail
    assert "No route to host" not in detail or len(detail) <= 17 + 24 + 2 + view.REASON_CHARS


def test_a_client_still_on_wifi_is_explained_that_way(tmp_path):
    path, now = write(tmp_path, [
        {"client": "mesh-home", "state": "GREEN"},
        {"client": "imac-rozalia", "state": "UNKNOWN",
         "reasons": ["the client could not be reached: ssh: connect to host 192.168.8.214 port 22: No route to host"]},
    ])
    detail = view.exit_line(now=now, paths=[path], presence={"imacrozalia": -29}, ping={}).split("\n")[1]
    assert "imac-rozalia UNKNOWN: may be asleep (on Wi-Fi at -29 dBm)" in detail
    assert "not answering ssh" in detail
    assert "No route to host" not in detail
    assert len(detail) <= 17 + 24 + 2 + view.REASON_CHARS
    # Live 2026-12-25 15:31Z at 80x24: "imac-rozalia UNKNOWN: still on Wi-Fi at -25 dBm …"
    # cut the old trailing "may be asleep", so the explanation now leads and survives the cut.
    short = view._value_first(detail, 80)
    assert len(short) <= 80
    assert "may be asleep" in short and "-29 dBm" in short


def test_an_absent_phone_is_plain_words_without_its_serial(tmp_path):
    path, now = write(tmp_path, [
        {"client": "note3", "state": "UNKNOWN",
         "reasons": ["the client could not be reached: adb: device '4d00553d61ab90b7' not found"]},
    ])
    detail = view.exit_line(now=now, paths=[path], presence={}).split("\n")[1]
    assert detail.strip() == "note3 UNKNOWN: the phone is not connected over USB"
    assert "4d00553d61ab90b7" not in detail


def test_a_client_that_answered_its_lan_ping_is_called_awake_not_asleep(tmp_path):
    # Live 2027-01-01 07:42Z: iMac-Rozalia answered a LAN ping (0% loss, REACHABLE) between two
    # egress runs that both failed ssh. Saying "may be asleep" then hides that ssh is the fault.
    path, now = write(tmp_path, [
        {"client": "mesh-home", "state": "GREEN"},
        {"client": "imac-rozalia", "state": "UNKNOWN",
         "reasons": ["the client could not be reached: ssh: connect to host 192.168.8.214 port 22: No route to host"]},
    ])
    detail = view.exit_line(now=now, paths=[path], presence={"imacrozalia": -27},
                            ping={"imacrozalia": (True, now - 120)}).split("\n")[1]
    assert "imac-rozalia UNKNOWN: awake, ssh not answering" in detail
    assert "-27 dBm" in detail and "LAN reply 2 min ago" in detail
    assert "may be asleep" not in detail
    assert len(detail) <= 17 + 24 + 2 + view.REASON_CHARS


def test_a_silent_client_names_its_last_lan_reply_age(tmp_path):
    path, now = write(tmp_path, [
        {"client": "imac-rozalia", "state": "UNKNOWN",
         "reasons": ["the client could not be reached: ssh: connect to host 192.168.8.214 port 22: No route to host"]},
    ])
    detail = view.exit_line(now=now, paths=[path], presence={"imacrozalia": -27},
                            ping={"imacrozalia": (False, now - 4.2 * 3600)}).split("\n")[1]
    assert "may be asleep, ssh not answering" in detail
    assert "-27 dBm" in detail and "LAN reply 4.2 h ago" in detail
    assert len(detail) <= 17 + 24 + 2 + view.REASON_CHARS


def test_lan_reply_under_a_minute_reads_just_now(tmp_path):
    path, now = write(tmp_path, [
        {"client": "imac-rozalia", "state": "UNKNOWN",
         "reasons": ["the client could not be reached: ssh: connect to host 192.168.8.214 port 22: No route to host"]},
    ])
    detail = view.exit_line(now=now, paths=[path], presence={"imacrozalia": -27},
                            ping={"imacrozalia": (True, now - 10)}).split("\n")[1]
    assert "LAN reply just now" in detail


def test_device_ping_presence_reads_fresh_log_and_rejects_stale(tmp_path):
    log = tmp_path / "devices.jsonl"
    now = 2_000_000.0
    rows = [
        {"ts": now - 600, "devices": {
            "iMac-Rozalia": {"ok": True, "avg_ms": 2.0, "loss_pct": 0.0},
            "iPad-Rozalia": {"ok": False, "loss_pct": 100.0, "why": "no reply"}}},
        {"ts": now - 240, "devices": {
            "iMac-Rozalia": {"ok": False, "loss_pct": 100.0, "why": "no reply"},
            "iPad-Rozalia": {"ok": False, "loss_pct": 100.0, "why": "no reply"}}},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    got = view.device_ping_presence(now=now, path=log)
    assert got["imacrozalia"] == (False, now - 600)
    assert got["ipadrozalia"] == (False, None)
    assert view.device_ping_presence(now=now + view.nb.DEVICE_PING_MAX_AGE_S + 1, path=log) == {}
    assert view.device_ping_presence(now=now, path=tmp_path / "absent.jsonl") == {}


def test_a_client_not_on_wifi_keeps_its_cause(tmp_path):
    path, now = write(tmp_path, [{"client": "note3", "state": "RED",
                                  "reasons": ["tailscale reports the exit node unreachable"]}])
    detail = view.exit_line(now=now, paths=[path], presence={"imacrozalia": -29}).split("\n")[1]
    assert "tailscale reports the exit node unreachable" in detail
    assert "still on Wi-Fi" not in detail


def test_wifi_presence_matches_the_router_name_and_ignores_a_stale_read(tmp_path):
    log = tmp_path / "router.jsonl"
    log.write_text(json.dumps({"ts": 1000.0, "ok": True,
                               "clients": [{"name": "iMac-Rozalia", "dbm": -29, "band": "2.4"}]}) + "\n",
                   encoding="utf-8")
    assert view.wifi_presence(now=1060.0, path=log) == {"imacrozalia": -29}
    assert view.wifi_presence(now=1000.0 + view.STALE_ROUTER_S + 60, path=log) == {}
    assert view.wifi_presence(now=1000.0, path=tmp_path / "absent.jsonl") == {}


def test_cause_line_stays_one_window_width(tmp_path):
    path, now = write(tmp_path, [{"client": "note3", "state": "RED",
                                  "reasons": ["x" * 400]}])
    detail = view.exit_line(now=now, paths=[path]).split("\n")[1]
    assert detail.endswith("…")
    assert len(detail) <= 17 + 24 + 2 + view.REASON_CHARS


def test_green_client_causes_are_not_shown(tmp_path):
    path, now = write(tmp_path, [{"client": "mesh-home", "state": "GREEN",
                                  "reasons": ["a stale note about something else"]}])
    assert "\n" not in view.exit_line(now=now, paths=[path])


def test_a_bad_client_without_reasons_keeps_the_head_only(tmp_path):
    path, now = write(tmp_path, [{"client": "note3", "state": "RED", "reasons": []}])
    assert "\n" not in view.exit_line(now=now, paths=[path])


def test_at_most_three_clients_are_explained(tmp_path):
    results = [{"client": f"c{i}", "state": "RED", "reasons": [f"cause {i}"]} for i in range(5)]
    path, now = write(tmp_path, results)
    lines = view.exit_line(now=now, paths=[path]).split("\n")
    assert len(lines) == 1 + view.REASON_CLIENTS


def test_per_client_files_each_named(tmp_path):
    """The three per-client egress files are read together; a missing client is UNKNOWN, not hidden."""
    files = []
    now = 1_000_000.0 + 60
    for client, state in (("mesh-home", "GREEN"), ("note3", "GREEN")):
        p = tmp_path / f"egress-{client}.json"
        p.write_text(json.dumps({"results": [{"client": client, "state": state, "reasons": []}]}), encoding="utf-8")
        os.utime(p, (1_000_000.0, 1_000_000.0))
        files.append(p)
    files.append(tmp_path / "egress-imac-rozalia.json")  # not written yet
    line = view.exit_line(now=now, paths=files, presence={})
    assert line.startswith("1 of 3 not GREEN")
    assert "mesh-home GREEN" in line and "note3 GREEN" in line and "imac-rozalia UNKNOWN" in line


def test_a_narrow_pane_keeps_the_client_that_is_not_green(tmp_path):
    """The row's whole point must survive the 80-column cut: which client is not GREEN.

    Live 2026-12-14 23:40Z the pane showed "1 of 3 not GREEN: mesh-home GREEN …"
    and the UNKNOWN imac-rozalia fell off, because the state list kept file order.
    """
    files = []
    now = 1_000_000.0 + 60
    for client, state in (("mesh-home", "GREEN"), ("note3", "GREEN")):
        p = tmp_path / f"egress-{client}.json"
        p.write_text(json.dumps({"results": [{"client": client, "state": state, "reasons": []}]}),
                     encoding="utf-8")
        os.utime(p, (1_000_000.0, 1_000_000.0))
        files.append(p)
    files.append(tmp_path / "egress-imac-rozalia.json")  # not written yet: UNKNOWN
    line = view.exit_line(now=now, paths=files, presence={})
    assert line.index("imac-rozalia") < line.index("mesh-home"), line
    short = view._value_first("  EXIT NODE     " + line + "   (read-only, the egress duties' files)", 80)
    assert len(short) <= 80, short
    # The state word must survive too: with the shorter age tail the whole
    # first (non-GREEN) client fits beside it (live 2026-12-15 00:27Z the tail
    # "oldest reading 3 min ago" cut "UNKNOWN" off, leaving only the name).
    assert "imac-rozalia UNKNOWN" in short, short

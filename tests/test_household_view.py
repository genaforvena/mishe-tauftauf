"""The household window reads change from the log; pairs must be adjacent frames."""
import importlib.util
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("household_view", ROOT / "tools/household_view.py")
hv = importlib.util.module_from_spec(spec)
sys.modules["household_view"] = hv
spec.loader.exec_module(hv)


def test_few_rows_pair_adjacent_frames(tmp_path, monkeypatch):
    log = tmp_path / "signatures.jsonl"
    rows = [{"room": "living room", "status": "ok", "grid": [g] * 48, "captured_at_epoch_s": i,
             "mean_luma": g} for i, g in enumerate([10, 10, 50, 50, 90])]
    log.write_text("\n".join(__import__("json").dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "LOG", log)
    cam = {"reading": None, "hist": [], "dist": []}
    hv.refresh("living room", cam)
    # adjacent differences: 0, 40, 0, 40 (not all zeros as with self-pairing)
    assert cam["dist"] == [0.0, 40.0, 0.0, 40.0]


def test_single_row_has_no_change(tmp_path, monkeypatch):
    log = tmp_path / "signatures.jsonl"
    log.write_text('{"room": "bedroom", "status": "ok", "grid": [5,5,5,5], "captured_at_epoch_s": 1}\n')
    monkeypatch.setattr(hv, "LOG", log)
    cam = {"reading": None, "hist": [], "dist": []}
    hv.refresh("bedroom", cam)
    assert cam["dist"] == []


def test_room_box_discloses_how_long_the_mac_has_been_unreachable(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"room": "bedroom", "status": "ok", "captured_at_epoch_s": now - 90000},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "scp: Connection closed", "captured_at_epoch_s": now - 7200},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "scp: Connection closed", "captured_at_epoch_s": now - 60},
    ], "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                   "reason": "scp: Connection closed", "captured_at_epoch_s": now - 60},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    assert any("UNKNOWN: unreachable for 2 h" in l for l in lines), lines
    assert any("last reason: scp: Connection closed" in l for l in lines), lines


def test_room_box_wraps_long_camera_reason_at_narrow_pane_width(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    reason = ("DeviceUnreachable: upload: scp exited 255 to "
              "ilya@192.168.8.214: Connection refused")
    cam = {"rows": [{"room": "bedroom", "status": "unavailable",
                     "reason_code": "mac_unreachable", "reason": reason,
                     "captured_at_epoch_s": now - 60}],
           "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                       "reason": reason, "captured_at_epoch_s": now - 60},
           "dist": []}

    rendered = hv.room_box("bedroom (mac)", cam, 46)

    assert any("ilya@192.168.8.214" in line for line in rendered), rendered
    assert any("Connection refused" in line for line in rendered), rendered
    assert all(len(line) <= 46 for line in rendered), rendered


def test_room_box_discloses_age_of_last_usable_frame_during_unreachable_streak(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"room": "bedroom", "status": "ok", "captured_at_epoch_s": now - 4 * 3600,
         "grid": [0] * 24, "grid_w": 6, "grid_h": 4},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "captured_at_epoch_s": now - 3 * 3600},
    ], "hist": [{"captured_at_epoch_s": now - 4 * 3600}],
       "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                   "captured_at_epoch_s": now - 60}, "dist": []}

    lines = hv.room_box("bedroom (mac)", cam, 60)

    assert any("last usable frame 4 h ago" in line for line in lines), lines


def test_room_box_keeps_last_usable_frame_unknown_without_successful_history(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [{"room": "bedroom", "status": "unavailable",
                     "reason_code": "mac_unreachable", "captured_at_epoch_s": now - 60}],
           "hist": [], "reading": {"status": "unavailable",
                                    "reason_code": "mac_unreachable",
                                    "captured_at_epoch_s": now - 60}, "dist": []}

    lines = hv.room_box("bedroom (mac)", cam, 60)

    assert any("last usable frame UNKNOWN (no retained success)" in line
               for line in lines), lines


def test_truncated_camera_failure_history_marks_streak_age_as_a_lower_bound(tmp_path, monkeypatch):
    import json

    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    log = tmp_path / "signatures.jsonl"
    rows = [{"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
             "reason": "scp: Connection closed", "captured_at_epoch_s": now - (600 - i) * 60}
            for i in range(601)]
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    monkeypatch.setattr(hv, "LOG", log)
    cam = {"reading": None, "hist": [], "dist": []}

    hv.refresh("bedroom", cam)
    lines = hv.room_box("bedroom (mac)", cam, 60)

    assert any("UNKNOWN: unreachable ≥ " in line for line in lines), lines


def test_truncated_history_reports_the_last_ok_age_not_the_streak_length(monkeypatch):
    # Counterexample the streak lower bound hides: the Mac was last seen 5 h ago and
    # the retained rows start 2 h ago inside the outage, so "unreachable ≥ 2 h" alone
    # reads as "last seen 2 h ago". The last ok frame's own age must still be shown.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows_truncated": True, "rows": [
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "captured_at_epoch_s": now - 7200},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "captured_at_epoch_s": now - 60},
    ], "hist": [{"captured_at_epoch_s": now - 5 * 3600}],
       "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                   "captured_at_epoch_s": now - 60}, "dist": []}

    lines = hv.room_box("bedroom (mac)", cam, 60)

    assert any("UNKNOWN: unreachable ≥ 2 h" in line for line in lines), lines
    assert any("last usable frame 5 h ago" in line for line in lines), lines


def test_long_outage_filling_the_window_still_reports_the_last_ok_age(tmp_path, monkeypatch):
    # A 22 h outage can fill all 600 retained rows, so no success survives in the
    # window and "last usable frame" used to read UNKNOWN. The reverse scan of the
    # log must find the last ok frame before the outage.
    import json

    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    log = tmp_path / "signatures.jsonl"
    rows = [{"room": "bedroom", "status": "ok", "captured_at_epoch_s": now - 30 * 3600}]
    rows += [{"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
              "reason": "scp: Connection closed", "captured_at_epoch_s": now - 600 * 60 + i * 60}
             for i in range(600)]
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    monkeypatch.setattr(hv, "LOG", log)
    cam = {"reading": None, "hist": [], "dist": []}

    hv.refresh("bedroom", cam)
    lines = hv.room_box("bedroom (mac)", cam, 60)

    assert any("UNKNOWN: unreachable ≥ " in line for line in lines), lines
    assert any("last usable frame 30 h ago" in line for line in lines), lines



def test_room_box_names_the_blind_run_before_an_unreachable_streak(monkeypatch):
    # Live 2026-12-13: bedroom answered blind (dark_flat) 13:36-14:13Z, then
    # mac_unreachable/upload from 14:17Z. The box said only "unreachable
    # ≥ 12 min" + "last usable 75 min ago", hiding ~55 min the camera answered
    # but was blind. The preceding run must be named, and its span measured
    # to now (not merely to the first unreachable row).
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": now - 5400},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": now - 3600},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": now - 1800},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "captured_at_epoch_s": now - 600},
    ], "hist": [{"captured_at_epoch_s": now - 5400}],
       "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                   "reason": "scp: Connection closed", "captured_at_epoch_s": now - 600},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    assert any("blind on camera for 60 min before that" in l for l in lines), lines
    assert any("last usable frame 90 min ago" in l for l in lines), lines

def test_room_box_names_the_blind_run_before_a_no_camera_streak(monkeypatch):
    # Symmetry twin of the mac_unreachable case: a blind run before a
    # mac_no_camera suffix shrank to the last failure kind the same way
    # (cut wake's hypothesis, 2026-12-13). Any unavailable suffix names it.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": now - 5400},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": now - 3600},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_no_camera",
         "captured_at_epoch_s": now - 600},
    ], "hist": [{"captured_at_epoch_s": now - 5400}],
       "reading": {"status": "unavailable", "reason_code": "mac_no_camera",
                   "reason": "no camera device", "captured_at_epoch_s": now - 600},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    assert any("camera: UNKNOWN" in l for l in lines), lines
    assert any("blind on camera for 60 min before that" in l for l in lines), lines
    assert any("last usable frame 90 min ago" in l for l in lines), lines
def test_room_box_wraps_capture_incomplete_reason_instead_of_truncating(monkeypatch):
    # Live 2026-12-15 00:42Z: mac_capture_incomplete fell to the else branch,
    # which truncated at width-20, so the pane read 'camera: UNKNOWN -
    # DeviceCaptureIncomplete:' and hid the scp fetch tail. The whole reason
    # must reach the pane wrapped, as in the mac_unreachable branch.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    reason = ("DeviceCaptureIncomplete: fetching remote frame failed rc=1: "
              "scp: /tmp/mishe-cam-1797295274.jpg: No such file or directory")
    cam = {"rows": [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": now - 5400},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_capture_incomplete",
         "reason": reason, "captured_at_epoch_s": now - 600},
    ], "hist": [{"captured_at_epoch_s": now - 5400}],
       "reading": {"status": "unavailable", "reason_code": "mac_capture_incomplete",
                   "reason": reason, "captured_at_epoch_s": now - 600},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 46)
    joined = " ".join(l.strip(" │") for l in lines)
    assert "DeviceCaptureIncomplete:" in joined, lines
    assert "No such file or directory" in joined, lines
    assert "last usable frame 90 min ago" in joined, lines

def test_room_box_names_the_ongoing_blind_run(monkeypatch):
    # Live 2026-12-14 13:23Z: bedroom blind declared after dark_flat ok rows;
    # the box read generic UNKNOWN (reason truncated at width) with no span.
    # The ongoing run must be named from its first dark row to now.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 80.0, "captured_at_epoch_s": now - 5400},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 1.0, "captured_at_epoch_s": now - 3600},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "mean_luma": 1.0, "captured_at_epoch_s": now - 600},
    ], "hist": [{"captured_at_epoch_s": now - 5400}],
       "reading": {"status": "blind", "dark_flat": True, "mean_luma": 1.0,
                   "reason": "camera blind: near-black and flat for 10 samples over 2423s",
                   "captured_at_epoch_s": now - 600},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    assert any("camera: blind (no usable image)" in l for l in lines), lines
    assert any("blind on camera for 60 min" in l for l in lines), lines
    assert any("last usable frame 90 min ago" in l for l in lines), lines
    assert not any("camera: UNKNOWN" in l for l in lines), lines

def test_room_box_fresh_camera_never_claims_a_dark_streak(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [{"room": "bedroom", "status": "ok", "captured_at_epoch_s": now - 5}],
           "reading": {"status": "ok", "captured_at_epoch_s": now - 5, "mean_luma": 42.0,
                       "grid": [10] * 24, "grid_w": 6, "grid_h": 4},
           "dist": [1.0]}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    assert any("camera 5s old" in l for l in lines), lines
    assert not any("UNKNOWN: unreachable" in l for l in lines), lines

def test_room_box_dim_frame_never_certifies_quiet(monkeypatch):
    # The map refuses floor-luma frames as motion evidence (DIM_LUMA=20);
    # the pane's ok branch must not print '· quiet' over one either. Luma 16
    # with a near-zero grid distance reads dim, never quiet; luma 42 keeps
    # its motion state.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    dim = {"rows": [{"room": "living room", "status": "ok", "captured_at_epoch_s": now - 5}],
           "reading": {"status": "ok", "captured_at_epoch_s": now - 5, "mean_luma": 16.0,
                       "grid": [10] * 24, "grid_w": 6, "grid_h": 4},
           "dist": [0.5]}
    lines = hv.room_box("living room (webcam)", dim, 60)
    assert any("dim, motion unmeasurable" in l for l in lines), lines
    assert not any("quiet" in l for l in lines), lines
    lit = {"rows": dim["rows"],
           "reading": {"status": "ok", "captured_at_epoch_s": now - 5, "mean_luma": 42.0,
                       "grid": [10] * 24, "grid_w": 6, "grid_h": 4},
           "dist": [0.5]}
    lines = hv.room_box("living room (webcam)", lit, 60)
    assert any("· quiet" in l for l in lines), lines
    assert not any("dim, motion unmeasurable" in l for l in lines), lines


def test_room_box_names_wifi_presence_when_the_sleeping_mac_still_answers_the_router(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    monkeypatch.setattr(hv, "_wifi_presence", lambda target: -27 if target == "ilya@192.168.8.214" else None)
    cam = {"target": "ilya@192.168.8.214", "rows": [
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "ssh: No route to host", "captured_at_epoch_s": now - 7200},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "ssh: No route to host", "captured_at_epoch_s": now - 60},
    ], "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                   "reason": "ssh: No route to host", "captured_at_epoch_s": now - 60},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    assert any("still on Wi-Fi (-27 dBm): may be asleep" in l for l in lines), lines
    assert any("last reason: ssh: No route to host" in l for l in lines), lines


def test_room_box_keeps_the_bare_reason_when_the_router_did_not_see_the_mac(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    monkeypatch.setattr(hv, "_wifi_presence", lambda target: None)
    cam = {"target": "ilya@192.168.8.214", "rows": [
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "ssh: No route to host", "captured_at_epoch_s": now - 60},
    ], "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                   "reason": "ssh: No route to host", "captured_at_epoch_s": now - 60},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    assert not any("still on Wi-Fi" in l for l in lines), lines
    assert any("last reason: ssh: No route to host" in l for l in lines), lines


def test_wifi_presence_matches_the_resolved_host_name_to_the_router(tmp_path, monkeypatch):
    import json
    import time
    log = tmp_path / "router.jsonl"
    log.write_text(json.dumps({"ts": time.time() - 60, "ok": True, "clients": [
        {"name": "iMac-Rozalia", "dbm": -31}]}) + "\n")
    monkeypatch.setattr(hv.socket, "gethostbyaddr", lambda host: ("iMac-Rozalia.lan", [], [host]))
    hv._wifi_presence("ilya@iMac-Rozalia")  # loads network_view once, against the live log
    network_view = sys.modules["network_view"]
    # wifi_presence binds ROUTER_LOG as a default at definition time, so patch the default.
    monkeypatch.setattr(network_view.wifi_presence, "__defaults__", (None, log))
    assert hv._wifi_presence("ilya@192.168.8.214") == -31  # resolved host, not the ssh user
    assert hv._wifi_presence(None) is None
    monkeypatch.setattr(hv.socket, "gethostbyaddr", lambda host: (_ for _ in ()).throw(hv.socket.herror()))
    assert hv._wifi_presence("ilya@192.168.8.214", now=1_800_000_000.0) is None


def test_unreachable_streak_is_none_without_unreachable_newest_row():
    assert hv._unreachable_streak({"rows": []}, now=100.0) is None
    cam = {"rows": [{"reason_code": "mac_no_camera", "captured_at_epoch_s": 50.0}]}
    assert hv._unreachable_streak(cam, now=100.0) is None

def test_unreachable_streak_walks_over_mixed_unavailable_codes():
    # Live 2026-12-15 00:55Z: 30 unavailable bedroom rows since 22:43Z, one
    # mac_capture_incomplete at 00:41Z inside the run. The walk broke there
    # and the box read 'unreachable for 10 min' beside 'last usable 2 h ago'.
    # Any unavailable suffix counts; a usable row still ends the streak.
    cam = {"rows": [
        {"status": "ok", "reason_code": "", "captured_at_epoch_s": 1000.0},
        {"status": "unavailable", "reason_code": "mac_unreachable", "captured_at_epoch_s": 2000.0},
        {"status": "unavailable", "reason_code": "mac_capture_incomplete", "captured_at_epoch_s": 3000.0},
        {"status": "unavailable", "reason_code": "mac_unreachable", "captured_at_epoch_s": 4000.0},
    ]}
    assert hv._unreachable_streak(cam, now=7600.0) == 5600.0
    # An older unavailable row before a usable one does not extend the streak.
    cam["rows"].insert(0, {"status": "unavailable", "reason_code": "mac_no_camera",
                           "captured_at_epoch_s": 500.0})
    assert hv._unreachable_streak(cam, now=7600.0) == 5600.0


def test_daylight_and_rhythm_are_unknown_without_their_files(tmp_path, monkeypatch):
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", tmp_path / "daylight.json")
    monkeypatch.setattr(hv, "ACTIVITY_FILE", tmp_path / "activity.json")
    assert hv.daylight_lines(1e9) == ["  DAYLIGHT: UNKNOWN (no daylight curve yet)"]
    assert hv.rhythm_lines(1e9) == ["  RHYTHM: UNKNOWN (no activity reading yet)"]


def test_daylight_row_shows_each_room_with_missing_hours_as_dots(tmp_path, monkeypatch):
    import json
    daylight = tmp_path / "daylight.json"
    hours = {f"{h:02d}": {"samples": 0, "median_luma": None, "lamp_steps": 0} for h in range(24)}
    hours["05"] = {"samples": 9, "median_luma": 60.4, "lamp_steps": 0}
    hours["07"] = {"samples": 9, "median_luma": 68.6, "lamp_steps": 0}
    daylight.write_text(json.dumps({"rooms": {"living room": {"hours": hours}}}))
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", daylight)
    import calendar
    now = calendar.timegm((2026, 1, 1, 7, 30, 0, 0, 0, 0))
    lines = hv.daylight_lines(now)
    row = next(line for line in lines if "DAYLIGHT living room" in line)
    assert row.count("·") == 22 and "this hour 07:00Z median luma 68.6" in row
    assert "last hour" not in row and "latest" not in row
    assert not any("STALE" in line for line in lines)


def test_daylight_current_hour_without_median_reads_unknown_not_another_hour(tmp_path, monkeypatch):
    import calendar
    import json
    daylight = tmp_path / "daylight.json"
    hours = {f"{h:02d}": {"samples": 0, "median_luma": None, "lamp_steps": 0} for h in range(24)}
    hours["05"] = {"samples": 9, "median_luma": 60.4, "lamp_steps": 0}
    hours["23"] = {"samples": 9, "median_luma": 75.1, "lamp_steps": 0}
    daylight.write_text(json.dumps({"rooms": {"bedroom": {"hours": hours}}}))
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", daylight)
    now = calendar.timegm((2026, 1, 1, 4, 0, 0, 0, 0, 0))
    row = next(line for line in hv.daylight_lines(now) if "DAYLIGHT bedroom" in line)
    assert "this hour 04:00Z median luma UNKNOWN" in row
    assert "75.1" not in row and "last hour" not in row


def test_daylight_row_states_how_many_days_each_hour_rests_on(tmp_path, monkeypatch):
    import json
    daylight = tmp_path / "daylight.json"
    hours = {f"{h:02d}": {"samples": 0, "median_luma": None, "lamp_steps": 0, "days": 0} for h in range(24)}
    hours["05"] = {"samples": 9, "median_luma": 60.4, "lamp_steps": 0, "days": 12}
    hours["07"] = {"samples": 4, "median_luma": 68.6, "lamp_steps": 0, "days": 1}
    daylight.write_text(json.dumps({"rooms": {"living room": {"hours": hours}}}))
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", daylight)
    lines = hv.daylight_lines(daylight.stat().st_mtime + 60)
    row = next(line for line in lines if "DAYLIGHT living room" in line)
    assert "days per hour 1-12" in row, lines
    assert "07Z thinnest: 1 day" in row, lines


def test_daylight_day_depth_is_unknown_when_the_curve_has_no_day_count(tmp_path, monkeypatch):
    import json
    daylight = tmp_path / "daylight.json"
    hours = {"07": {"samples": 4, "median_luma": 68.6, "lamp_steps": 0}}
    daylight.write_text(json.dumps({"rooms": {"living room": {"hours": hours}}}))
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", daylight)
    lines = hv.daylight_lines(daylight.stat().st_mtime + 60)
    assert any("day depth UNKNOWN" in line for line in lines), lines


def test_daylight_depth_range_ignores_hours_without_a_day_count(tmp_path, monkeypatch):
    # A curve written during the transition: one hour has a count, one predates it.
    # The uncounted hour must not be read as 0 days and hidden inside a "1-12" range.
    import json
    daylight = tmp_path / "daylight.json"
    hours = {"05": {"samples": 9, "median_luma": 60.4, "lamp_steps": 0, "days": 12},
             "07": {"samples": 4, "median_luma": 68.6, "lamp_steps": 0}}
    daylight.write_text(json.dumps({"rooms": {"living room": {"hours": hours}}}))
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", daylight)
    lines = hv.daylight_lines(daylight.stat().st_mtime + 60)
    row = next(line for line in lines if "DAYLIGHT living room" in line)
    assert "days per hour 12 (1 hour uncounted)" in row, lines
    assert "thinnest" not in row, lines


def test_old_daylight_file_says_stale_not_current(tmp_path, monkeypatch):
    import json
    daylight = tmp_path / "daylight.json"
    daylight.write_text(json.dumps({"rooms": {"living room": {"hours": {}}}}))
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", daylight)
    lines = hv.daylight_lines(daylight.stat().st_mtime + hv.FEED_MAX_AGE_S + 120)
    assert any("STALE" in line for line in lines)


def test_camera_freshness_note_names_a_long_unreachable_room_as_no_usable_frame(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "bedroom": {"rows": [{"status": "ok", "captured_at_epoch_s": now - 9 * 3600},
                             {"status": "unavailable", "reason_code": "mac_unreachable",
                              "captured_at_epoch_s": now - 100}]},
        "living room": {"rows": [{"status": "ok", "captured_at_epoch_s": now - 30}]},
    })
    note = hv.camera_freshness_note(now)
    assert note == ("camera: no usable frame for 9 h in at least one room — today's frames are "
                    "missing; hourly curve is retained history, not today")


def test_camera_freshness_note_is_silent_when_every_room_is_fresh(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "bedroom": {"rows": [{"status": "ok", "captured_at_epoch_s": now - 60}]},
        "living room": {"rows": [{"status": "ok", "captured_at_epoch_s": now - 30}]},
    })
    assert hv.camera_freshness_note(now) is None


def test_camera_freshness_note_is_not_silent_when_one_room_has_no_ok_frame(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "bedroom": {"rows": [{"status": "ok", "captured_at_epoch_s": now - 300}]},
        "living room": {"rows": [{"status": "unavailable", "reason_code": "mac_unreachable",
                                  "captured_at_epoch_s": now - 100}]},
    })
    assert hv.camera_freshness_note(now) == (
        "camera: no ok frame on record in at least one room (that curve is UNKNOWN, not dark)")


def test_camera_freshness_note_says_unknown_without_any_ok_frame(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "bedroom": {"rows": [{"status": "unavailable", "reason_code": "mac_unreachable",
                              "captured_at_epoch_s": now - 100}]},
    })
    assert hv.camera_freshness_note(now) == "camera: no ok frame on record (curve is UNKNOWN, not dark)"


def test_daylight_lines_append_the_camera_freshness_note(tmp_path, monkeypatch):
    import json
    daylight = tmp_path / "daylight.json"
    hours = {f"{h:02d}": {"samples": 1, "median_luma": 50.0, "lamp_steps": 0} for h in range(24)}
    daylight.write_text(json.dumps({"rooms": {"bedroom": {"hours": hours}}}))
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", daylight)
    now = daylight.stat().st_mtime + 60
    monkeypatch.setattr(hv, "CAMERAS", {
        "bedroom": {"rows": [{"status": "ok", "captured_at_epoch_s": now - 5 * 3600}]},
    })
    lines = hv.daylight_lines(now)
    assert any("camera: no usable frame for 5 h" in line for line in lines), lines


def test_camera_freshness_note_ages_a_room_from_the_backwards_scan_when_the_window_hides_its_successes(monkeypatch):
    # Counterexample: a 20 h outage fills the 600-row window, so no ok row is left,
    # yet the last frame was 20 h ago, not "no ok frame on record".
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "bedroom": {"rows": [{"status": "unavailable", "reason_code": "mac_unreachable",
                              "captured_at_epoch_s": now - 100}],
                    "last_ok": now - 20 * 3600},
        "living room": {"rows": [{"status": "ok", "captured_at_epoch_s": now - 30}], "last_ok": None},
    })
    note = hv.camera_freshness_note(now, last_ok={"bedroom": now - 20 * 3600})
    assert note == ("camera: no usable frame for 20 h in at least one room — today's frames are "
                    "missing; hourly curve is retained history, not today")
    # without the scan the room stays UNKNOWN, never a shorter dark time
    assert hv.camera_freshness_note(now) == (
        "camera: no ok frame on record in at least one room (that curve is UNKNOWN, not dark)")


def test_last_ok_by_room_scans_only_rooms_without_an_ok_row(tmp_path, monkeypatch):
    log = tmp_path / "signatures.jsonl"
    rows = [{"room": "bedroom", "status": "ok", "captured_at_epoch_s": 50},
            {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
             "captured_at_epoch_s": 60}]
    import json
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(hv, "LOG", log)
    monkeypatch.setattr(hv, "CAMERAS", {
        "bedroom": {"rows": [{"status": "unavailable", "captured_at_epoch_s": 60}]},
        "living room": {"rows": [{"status": "ok", "captured_at_epoch_s": 30}]},
    })
    assert hv.last_ok_by_room() == {"bedroom": 50}


def test_rhythm_line_comes_from_the_activity_summary(tmp_path, monkeypatch):
    import json
    activity = tmp_path / "activity.json"
    activity.write_text(json.dumps({"summary": {"lights_out_utc": "23:58Z",
                                               "first_activity_after_lights_out_utc": None,
                                               "longest_quiet_block_living_room": None},
                                    "sound_by_hour": {"livingroom": {"07": {"samples": 3, "median_rms": 410.0}}}}))
    monkeypatch.setattr(hv, "ACTIVITY_FILE", activity)
    lines = hv.rhythm_lines(activity.stat().st_mtime + 10)
    assert "RHYTHM (provisional): lights out 23:58Z; first living-room activity after that UNKNOWN" in lines[0]
    assert lines[1].startswith("  SOUND by UTC hour, living room (median rms of all segments, pooled")
    assert "day depth UNKNOWN (curve has no day count)" in lines[1], lines


def test_rhythm_sound_row_states_days_per_hour(tmp_path, monkeypatch):
    import json
    activity = tmp_path / "activity.json"
    activity.write_text(json.dumps({"summary": {"lights_out_utc": "23:58Z",
                                               "first_activity_after_lights_out_utc": None,
                                               "longest_quiet_block_living_room": None},
                                    "sound_by_hour": {"livingroom": {
                                        "07": {"samples": 3, "median_rms": 410.0, "days": 14},
                                        "08": {"samples": 3, "median_rms": 420.0, "days": 12}}}}))
    monkeypatch.setattr(hv, "ACTIVITY_FILE", activity)
    lines = hv.rhythm_lines(activity.stat().st_mtime + 10)
    assert "days per hour 12-14" in lines[1], lines
    assert "08Z thinnest: 12 days" in lines[1], lines


def test_rhythm_line_shows_the_night_date_from_the_summary(tmp_path, monkeypatch):
    import datetime, json, time
    activity = tmp_path / "activity.json"
    now = time.time()
    lo_iso = datetime.datetime.fromtimestamp(now - 10 * 86400, datetime.timezone.utc).isoformat(timespec="seconds")
    activity.write_text(json.dumps({"summary": {"lights_out_utc": "04:11Z", "lights_out_iso": lo_iso,
                                                "first_activity_after_lights_out_utc": None,
                                                "longest_quiet_block_living_room": None}}))
    monkeypatch.setattr(hv, "ACTIVITY_FILE", activity)
    lines = hv.rhythm_lines(now)
    assert "lights out 04:11Z on " + lo_iso[:10] + " (10d ago)" in lines[0]

def test_once_writes_the_view_without_a_none_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(hv, "LOG", tmp_path / "signatures.jsonl")
    monkeypatch.setattr(hv, "CAMERAS", {})
    monkeypatch.setattr(sys, "argv", ["household_view.py", "--once"])
    hv.main()
    out = capsys.readouterr().out
    assert "MISHE SENSES" in out
    assert "None" not in out.splitlines()

def test_once_refreshes_cameras_before_drawing(tmp_path, monkeypatch, capsys):
    import json
    now = time.time()
    log = tmp_path / "signatures.jsonl"
    row = {"room": "bedroom", "status": "ok", "captured_at_epoch_s": now - 5 * 3600,
           "grid": [50] * 48, "grid_w": 8, "grid_h": 6, "mean_luma": 50.0}
    log.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(hv, "LOG", log)
    daylight = tmp_path / "daylight.json"
    hours = {"%02d" % h: {"samples": 1, "median_luma": 50.0, "lamp_steps": 0} for h in range(24)}
    daylight.write_text(json.dumps({"rooms": {"bedroom": {"hours": hours}}}))
    monkeypatch.setattr(hv, "DAYLIGHT_FILE", daylight)
    monkeypatch.setattr(hv, "CAMERAS", {
        "bedroom": {"source": "mac", "target": None, "every": 240,
                    "last": 0.0, "hist": [], "dist": [], "reading": None},
    })
    monkeypatch.setattr(sys, "argv", ["household_view.py", "--once"])
    hv.main()
    out = capsys.readouterr().out
    assert "camera: no usable frame for 5 h" in out
    assert "no ok frame on record" not in out

def test_phones_render_note3_sampler_and_redmi10_battery(tmp_path, monkeypatch):
    import json
    now = 1794342600.0
    household = tmp_path / "spatial" / "work" / "household"
    household.mkdir(parents=True)
    monkeypatch.setattr(hv, "SITE", tmp_path)
    samples = household / "note3_samples_run1.jsonl"
    fresh = {"battery": {"level_pct": 100, "usb_powered": True, "ac_powered": False}, "wall_ts": now - 44}
    stale = {"battery": {"level_pct": 42, "usb_powered": False, "ac_powered": False}, "wall_ts": now - 900}
    samples.write_text(json.dumps(stale) + "\n" + json.dumps(fresh) + "\n")

    def fake_time():
        return now
    # Monkeypatched, not assigned: `hv.time` is the global time module, so a raw
    # assignment leaks the frozen clock to every later test in the session.
    monkeypatch.setattr(hv.time, "time", fake_time)

    latest = tmp_path / "latest.json"
    monkeypatch.setattr(hv, "LATEST", latest)
    phones_log = tmp_path / "phones.jsonl"
    phones_log.write_text("\n".join(json.dumps(
        {"t": now - 60, "redmi10": {"status": "ok"}}) for _ in range(3)) + "\n")
    monkeypatch.setattr(hv, "PHONES_FILE", phones_log)

    def stream_row(**body):
        latest.write_text(json.dumps({"observations": [
            {"id": "sense.body.redmi10.stream", **body}]}) + "\n")

    # a streaming phone carries a live reading in `values`; fraction -> percent
    stream_row(values={"battery": {"level": 0.92, "charging": True, "epoch": now - 5}})
    bat, age = hv.note3_battery()
    assert bat["level_pct"] == 100 and 40 <= age <= 50
    cur = hv.redmi10_battery()
    assert cur is not None and cur[0]["level"] == 0.92 and cur[2] is True
    assert now - cur[1] == 5

    # a stale stream keeps only labelled history, never current
    stream_row(history={"battery": {"level": 0.4, "charging": False, "epoch": now - 23000}})
    hist = hv.redmi10_battery()
    assert hist is not None and hist[0]["level"] == 0.4 and hist[2] is False
    assert now - hist[1] == 23000

    # stale sampler row reads UNKNOWN, fresh reads battery
    old = {"battery": fresh["battery"], "wall_ts": now - 400}
    samples.write_text(json.dumps(old) + "\n")
    bat, age = hv.note3_battery()
    assert age > 300

    # no stream row -> None
    latest.write_text(json.dumps({"observations": []}) + "\n")
    assert hv.redmi10_battery() is None

    # the drawn PHONES block: a streaming phone shows a live percent reading
    stream_row(values={"battery": {"level": 0.92, "charging": True, "epoch": now - 5}})
    lines = hv.draw().splitlines()
    phones = [l for l in lines if l.startswith("  redmi10")]
    assert "  redmi10  battery=92%  charging=yes  (row 5s old)" in phones
    # A fresh snapshot can still carry a phone-clock-skewed raw epoch. Prefer the
    # stream reader's corrected row age even when the saved reading itself is new.
    stream_row(row_age_s=5,
               values={"battery": {"level": 0.92, "charging": True, "epoch": now - 605}})
    lines = hv.draw().splitlines()
    phones = [l for l in lines if l.startswith("  redmi10")]
    assert "  redmi10  battery=92%  charging=yes  (row 5s old)" in phones
    assert not any("row 605s old" in l for l in phones)
    # a lagging discovery snapshot must not be drawn as phone silence: the row was
    # 5s old when read 10 min ago, even though the battery epoch now looks 605s old
    import os
    stream_row(row_age_s=5,
               values={"battery": {"level": 0.92, "charging": True, "epoch": now - 605}})
    os.utime(latest, (now - 600, now - 600))
    assert hv.redmi10_reading_freshness(now) == (5.0, 600.0)
    lines = hv.draw().splitlines()
    phones = [l for l in lines if l.startswith("  redmi10")]
    assert any("phone row 5s old at reading" in l and "reading 10 min old" in l for l in phones)

    # A fresh sampler row that could not reach the phone still exists and names
    # why; it must not read like a site with no sampler rows at all.
    samples.write_text(json.dumps({
        "reason": "adb: adb rc=1: adb: device '4d00553d61ab90b7' not found",
        "status": "unknown", "wall_ts": now - 12}) + "\n")
    lines = hv.draw().splitlines()
    note3_lines = [l for l in lines if l.startswith("  note3")]
    assert any("UNKNOWN (sampler row 12s old: adb: adb rc=1: adb: device" in l for l in note3_lines), note3_lines
    assert not any("no sampler row" in l for l in note3_lines)
    samples.unlink()
    lines = hv.draw().splitlines()
    assert any("  note3    UNKNOWN (no sampler row)" in l for l in lines)




def test_redmi10_acceleration_line_separates_channel_stop_from_stream_stop():
    now = 1795993600.0
    accel = {"acceleration_unavailable_reason": "stale",
             "acceleration_unavailable_age_ms": 14_170_263.0,
             "acceleration_unavailable_epoch_s": 1_795_991_039}
    line = hv.redmi10_acceleration_line(accel, now=now)
    assert line == ("  redmi10  acceleration stale (phone-reported 3.9h without usable values; "
                    "rows to 22:23Z phone stamp, 42 min ago)")
    # The 3.9 h is the phone's acceleration count, not the age of the phone stream:
    # rows still arrived at 22:23Z, 0.7 h before this draw.
    assert "phone-age" not in line
    assert now - accel["acceleration_unavailable_epoch_s"] < 3600

    # A day-old last row must not read like this evening's: the host age is named,
    # so a dead channel cannot pass for a 20-minute blip (2026-12-13: 96 h,
    # banded to days at 48 h like the map).
    accel["acceleration_unavailable_epoch_s"] = now - 96 * 3600
    assert "rows to 23:06Z phone stamp, 4.0d ago" in hv.redmi10_acceleration_line(accel, now=now)

    # A shorter count with the same last row must print a shorter silence.
    accel["acceleration_unavailable_age_ms"] = 3_600_000.0
    assert "phone-reported 1.0h without usable values" in hv.redmi10_acceleration_line(accel, now=now)


def test_redmi10_acceleration_line_fails_closed():
    base = {"acceleration_unavailable_reason": "stale",
            "acceleration_unavailable_epoch_s": 1_795_991_039}
    now = 1795993600.0
    assert hv.redmi10_acceleration_line({"motion_ratio": 0.5}, now=now) is None
    assert hv.redmi10_acceleration_line({**base, "acceleration_unavailable_reason": None}, now=now) is None

    bad_age = hv.redmi10_acceleration_line({**base, "acceleration_unavailable_age_ms": -5}, now=now)
    assert "without usable values" not in bad_age and "rows to 22:23Z" in bad_age
    nan_age = hv.redmi10_acceleration_line({**base, "acceleration_unavailable_age_ms": float("nan")}, now=now)
    assert "without usable values" not in nan_age

    future = hv.redmi10_acceleration_line({**base, "acceleration_unavailable_epoch_s": now + 3600}, now=now)
    assert "rows to" not in future
    string_epoch = hv.redmi10_acceleration_line({**base, "acceleration_unavailable_epoch_s": "1795991039"}, now=now)
    assert "rows to" not in string_epoch
    assert hv.redmi10_acceleration_line({"acceleration_unavailable_reason": "stale"}, now=now) == (
        "  redmi10  acceleration stale")


def test_redmi10_acceleration_stale_dense_queue_is_never_present():
    now = 1795993600.0
    accel = {"state": "stale", "motion_ratio": 0.1668, "motion_count": 317,
             "break_seconds": 231789.0, "acceleration_unavailable_reason": None}
    assert hv.redmi10_acceleration_line(accel, now=now) == (
        "  redmi10  acceleration stale "
        "(last motion=16.7%, 2.7d ago, history only, not current)")
    assert hv.redmi10_acceleration_line(
        {**accel, "motion_count": 0, "motion_ratio": 0.0}, now=now) == (
        "  redmi10  acceleration stale "
        "(no acceleration values, 2.7d ago, history only, not current)")
    assert hv.redmi10_acceleration_line(
        {**accel, "break_seconds": None}, now=now) == (
        "  redmi10  acceleration stale "
        "(last motion=16.7%, age UNKNOWN, history only, not current)")
    # A fresh queue with no acceleration values is UNKNOWN, never motion=0%.
    assert hv.redmi10_acceleration_line(
        {"state": "verified", "motion_ratio": 0.0, "motion_count": 0,
         "acceleration_unavailable_reason": None}, now=now) is None


def test_redmi10_reading_freshness_fails_closed_without_a_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(hv, "LATEST", tmp_path / "absent.json")
    assert hv.redmi10_reading_freshness(1794342600.0) is None


def test_redmi10_stability_counts_onsets_and_fails_closed(tmp_path, monkeypatch):
    import json
    now = 1795126500.0
    path = tmp_path / "phones.jsonl"
    rows = [
        {"t": now - 900, "redmi10": {"status": "ok"}},       # outside window
        {"t": now - 500, "redmi10": {"status": "ok"}},
        {"t": now - 400, "redmi10": {"status": "unknown"}},  # onset
        {"t": now - 300, "redmi10": {"status": "stale"}},
        {"t": now - 200, "redmi10": {"status": "ok"}},       # recovery
        {"t": now - 100, "redmi10": {"status": "ok"}},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "PHONES_FILE", path)
    # 1 ok->unknown onset, 3/5 fresh rows inside the 600 s window
    assert hv.redmi10_stability(now, window_s=600) == (1, 3, 5)
    assert hv.redmi10_stability(now, window_s=50) is None      # empty window
    path.write_text("{broken json\n")
    assert hv.redmi10_stability(now, window_s=600) is None     # malformed
    path.write_text("5\n[1]\n" + "\n".join(json.dumps(r) for r in rows) + "\n")
    assert hv.redmi10_stability(now, window_s=600) == (1, 3, 5)  # non-object rows are skipped
    monkeypatch.setattr(hv, "PHONES_FILE", tmp_path / "absent.jsonl")
    assert hv.redmi10_stability(now, window_s=600) is None     # missing


def test_signal_stability_counts_flips_and_fails_closed(tmp_path, monkeypatch):
    import json
    now = 1795127354.0
    path = tmp_path / "edges.jsonl"
    rows = [
        {"at": now - 900, "name": "budget-claude", "value": "RED"},      # outside window
        {"at": now - 500, "name": "budget-claude", "value": "GREEN"},
        {"at": now - 400, "name": "budget-claude", "value": None},       # UNKNOWN is a flip
        {"at": now - 300, "name": "budget-claude", "value": None},       # no flip
        {"at": now - 200, "name": "budget-claude", "value": "RED"},      # flip
        {"at": now - 100, "name": "budget-claude", "value": "GREEN"},    # flip
        {"at": now - 150, "name": "another-signal", "value": "RED"},     # ignored
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "SIGNALS_EDGES", path)
    assert hv.signal_stability("budget-claude", now, window_s=600) == (3, 2, 5)
    assert hv.signal_stability("budget-claude", now, window_s=50) is None     # empty window
    path.write_text("{broken json\n")
    assert hv.signal_stability("budget-claude", now, window_s=600) is None    # malformed
    path.write_text("5\n" + json.dumps(rows[1]) + "\n")
    assert hv.signal_stability("budget-claude", now, window_s=600) is None    # non-object line: malformed history
    monkeypatch.setattr(hv, "SIGNALS_EDGES", tmp_path / "absent.jsonl")
    assert hv.signal_stability("budget-claude", now, window_s=600) is None    # missing


def test_redmi10_daily_shape_shows_hourly_rhythm(tmp_path, monkeypatch):
    import calendar, json
    base = calendar.timegm((2026, 11, 19, 0, 0, 0, 0, 0, 0))  # 00Z
    rows = []
    # hour 2 all stale (quiet), hour 14 all ok (busy), hour 5 half fresh;
    # two days each so the extremes have depth and may be named
    for day in (0, 1):
        for hour, statuses in ((2, ["stale", "stale"]), (14, ["ok", "ok"]), (5, ["ok", "stale"])):
            for i, st in enumerate(statuses):
                rows.append({"t": base + day * 86400 + hour * 3600 + i * 60,
                             "redmi10": {"status": st}})
    path = tmp_path / "phones.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "PHONES_FILE", path)

    profile = hv.redmi10_hourly()
    assert profile[2] == 0.0
    assert profile[14] == 1.0
    assert profile[5] == 0.5
    assert profile[3] is None            # no rows that hour -> dot, never a guess

    lines = hv.redmi10_daily_lines(base + 86400 + 14 * 3600)
    assert "quietest 02Z" in lines[1] and "busiest 14Z" in lines[1]
    assert "now 14Z" in lines[1]
    assert "days per hour 2-2" in lines[1]     # days behind each hour, stated not hidden
    assert "▁" in lines[0] and "█" in lines[0]

    # one read per draw: passing rows avoids a second file read, keeps the 7d stats
    assert hv.redmi10_stability(base + 14 * 3600 + 120, window_s=600, rows=rows) == (2, 5, 8)


def test_redmi10_daily_shape_names_days_and_ignores_thin_hours(tmp_path, monkeypatch):
    import calendar, json
    base = calendar.timegm((2026, 11, 19, 0, 0, 0, 0, 0, 0))  # 00Z
    rows = []
    # hour 2: one stale row on one day only -> thin, must not be crowned quietest
    rows.append({"t": base + 2 * 3600, "redmi10": {"status": "stale"}})
    # hour 9: two days, half fresh
    for day in (0, 1):
        for i, st in enumerate(["ok", "stale"]):
            rows.append({"t": base + day * 86400 + 9 * 3600 + i * 60,
                         "redmi10": {"status": st}})
    # hour 20: two days, all ok -> busiest
    for day in (0, 1):
        rows.append({"t": base + day * 86400 + 20 * 3600, "redmi10": {"status": "ok"}})
    # a future-dated row (clock step) must not invent a day for hour 2
    rows.append({"t": base + 2 * 3600 + 5 * 86400, "redmi10": {"status": "ok"}})
    path = tmp_path / "phones.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "PHONES_FILE", path)

    now = base + 2 * 86400
    profile = hv.redmi10_hour_profile(now=now)
    assert profile[2] == (0.0, 1, 1)      # future row excluded, one day
    assert profile[9] == (0.5, 2, 4)
    lines = hv.redmi10_daily_lines(now)
    assert "quietest 09Z (50% fresh)" in lines[1]
    assert "busiest 20Z (100%)" in lines[1]
    assert "days per hour 1-2" in lines[1]
    assert "thinnest" not in lines[1], lines  # 21 hours uncounted: a rowless hour could be thinner
def test_redmi10_daily_shape_thinnest_unnamed_when_an_hour_has_no_rows(tmp_path, monkeypatch):
    # Hours 0-2 and 9 have rows; the other 20 hours are uncounted, so no
    # thinnest hour is named even though counted days differ (1 vs 2):
    # an hour with no rows at all could be thinner (_day_span precedent).
    import calendar, json
    base = calendar.timegm((2026, 11, 19, 0, 0, 0, 0, 0, 0))
    rows = [{"t": base + 2 * 3600, "redmi10": {"status": "ok"}}]
    for day in (0, 1):
        rows.append({"t": base + day * 86400 + 9 * 3600, "redmi10": {"status": "ok"}})
    path = tmp_path / "phones.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "PHONES_FILE", path)
    lines = hv.redmi10_daily_lines(base + 2 * 86400 + 3600)
    assert "days per hour 1-2" in lines[1], lines
    assert "thinnest" not in lines[1], lines
def test_redmi10_daily_shape_all_hours_counted_names_thinnest(tmp_path, monkeypatch):
    # Every hour has rows on >=2 days except 03Z (one day only): all 24
    # profiled hours counted, so the thinnest hour is named.
    import calendar, json
    base = calendar.timegm((2026, 11, 19, 0, 0, 0, 0, 0, 0))
    rows = []
    for day in (0, 1):
        for h in range(24):
            rows.append({"t": base + day * 86400 + h * 3600, "redmi10": {"status": "stale"}})
    # hour 9 fresh on both days so `valid` (and quiet/busy) exist; 03Z stays 1-day
    rows = [r for r in rows if not (r["t"] % 86400 == 3 * 3600 and r["t"] >= base + 86400)]
    rows.append({"t": base + 9 * 3600, "redmi10": {"status": "ok"}})
    rows.append({"t": base + 86400 + 9 * 3600, "redmi10": {"status": "ok"}})
    path = tmp_path / "phones.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "PHONES_FILE", path)
    lines = hv.redmi10_daily_lines(base + 2 * 86400 + 3600)
    assert "days per hour 1-2" in lines[1], lines
    assert "03Z thinnest: 1 day" in lines[1], lines
def test_redmi10_daily_shape_names_whole_down_days(tmp_path, monkeypatch):
    import calendar, json
    base = calendar.timegm((2026, 11, 19, 0, 0, 0, 0, 0, 0))  # 00Z
    rows = []
    # day 0 (11-19): one ok row in hour 9, rest of the day unrecorded but fresh elsewhere
    rows.append({"t": base + 9 * 3600, "redmi10": {"status": "ok"}})
    # day 1 (11-20): a whole day of stale rows -> a down day, must be named
    for h in range(24):
        rows.append({"t": base + 86400 + h * 3600, "redmi10": {"status": "stale"}})
    # day 2 (11-21): ok rows, and today (day 3) is in progress and excluded
    for h in (9, 20):
        rows.append({"t": base + 2 * 86400 + h * 3600, "redmi10": {"status": "ok"}})
    path = tmp_path / "phones.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "PHONES_FILE", path)

    now = base + 3 * 86400 + 12 * 3600  # noon on day 3; today not yet a past day
    lines = hv.redmi10_daily_lines(now)
    assert any("whole down days (no fresh row): 1 of 3 past days, latest 11-20" in l
               for l in lines), lines


def test_redmi10_daily_shape_omits_down_day_line_when_all_days_fresh(tmp_path, monkeypatch):
    import calendar, json
    base = calendar.timegm((2026, 11, 19, 0, 0, 0, 0, 0, 0))
    rows = [{"t": base + d * 86400 + 9 * 3600, "redmi10": {"status": "ok"}} for d in range(2)]
    path = tmp_path / "phones.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "PHONES_FILE", path)

    lines = hv.redmi10_daily_lines(base + 2 * 86400 + 3600)
    assert not any("whole down days" in l for l in lines), lines


def test_redmi10_daily_shape_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(hv, "PHONES_FILE", tmp_path / "absent.jsonl")
    assert hv.redmi10_hourly() is None
    assert hv.redmi10_daily_lines(0)[0].endswith("UNKNOWN (no collector rows)")
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{broken json\n")
    monkeypatch.setattr(hv, "PHONES_FILE", bad)
    assert hv.redmi10_hourly() is None
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n")
    monkeypatch.setattr(hv, "PHONES_FILE", empty)
    assert hv.redmi10_hourly() is None


def test_redmi10_silence_line_compares_the_ongoing_gap():
    now = 1795992000.0

    def row(offset, status):
        return {"t": now + offset, "redmi10": {"status": status}}

    rows = [row(-60000, "ok"), row(-50000, "stale"), row(-20000, "ok"),
            row(-19000, "ok"), row(-18000, "stale"), row(-6500, "ok"),
            row(-6000, "ok"), row(-5000, "stale"), row(-4000, "unknown")]
    line = hv.redmi10_silence_line(now, rows=rows)
    assert "current silence 100 min" in line
    assert "2/2 completed gaps in 7d lasted at least this long" in line
    assert "last ok sample" in line
    assert hv.redmi10_silence_line(now, rows=list(reversed(rows))) == line

    # Current silence longer than every completed gap: say so, don't call it normal.
    short = [row(-60000, "ok"), row(-59000, "stale"), row(-58000, "ok"),
             row(-6000, "ok"), row(-5000, "stale")]
    assert "0/1 completed gaps in 7d lasted at least this long" in (
        hv.redmi10_silence_line(now, rows=short))


def test_redmi10_silence_line_fails_closed(tmp_path, monkeypatch):
    now = 1795992000.0
    monkeypatch.setattr(hv, "PHONES_FILE", tmp_path / "absent.jsonl")
    assert hv.redmi10_silence_line(now) is None
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{broken json\n")
    monkeypatch.setattr(hv, "PHONES_FILE", bad)
    assert hv.redmi10_silence_line(now) is None

    def row(offset, status):
        return {"t": now + offset, "redmi10": {"status": status}}

    assert hv.redmi10_silence_line(now, rows=[row(-10, "ok"), row(-5, "ok")]) is None
    assert hv.redmi10_silence_line(now, rows=[row(-10, "ok"), row(+5, "stale")]) is None
    line = hv.redmi10_silence_line(now, rows=[row(-900, "ok"), row(-800, "stale")])
    assert line.endswith("no completed gaps in 7d to compare (UNKNOWN)")


def test_budget_forecast_line_names_the_margin(tmp_path, monkeypatch):
    import json
    now = 1795129932.0
    row = {"state": "FRESH", "used": 0.25, "burn_h": 0.0067, "eta_s": 401265,
           "reset_at": now + 445668, "observed_at": now - 10}
    path = tmp_path / "budget.json"
    path.write_text(json.dumps({"accounts": {"claude": {
        "state": "FRESH", "windows": {"7d": row, "5h": {}}}}}))
    monkeypatch.setattr(hv, "BUDGET_FILE", path)
    line = hv.budget_forecast_line(now)
    assert "25% used" in line and "12h short of reset" in line
    assert "burn 0.67%/h" in line and "need <=0.61%/h" in line


def test_budget_forecast_line_when_it_reaches_reset(tmp_path, monkeypatch):
    import json
    now = 1795129932.0
    row = {"state": "FRESH", "used": 0.10, "burn_h": 0.004, "eta_s": 810000,
           "reset_at": now + 300000, "observed_at": now - 5}
    path = tmp_path / "budget.json"
    path.write_text(json.dumps({"accounts": {"claude": {
        "state": "FRESH", "windows": {"7d": row}}}}))
    monkeypatch.setattr(hv, "BUDGET_FILE", path)
    line = hv.budget_forecast_line(now)
    assert "reaches reset" in line and "spare" in line and "short" not in line


def test_budget_forecast_line_fails_closed(tmp_path, monkeypatch):
    import json
    now = 1795129932.0
    path = tmp_path / "budget.json"
    monkeypatch.setattr(hv, "BUDGET_FILE", path)
    assert hv.budget_forecast_line(now) is None                     # missing
    path.write_text("{broken\n")
    assert hv.budget_forecast_line(now) is None                     # malformed
    good = {"state": "FRESH", "used": 0.25, "burn_h": 0.0067, "eta_s": 401265,
            "reset_at": now + 445668, "observed_at": now - 10}
    def write(accounts):
        path.write_text(json.dumps({"accounts": accounts}))
    write({"claude": {"state": "FRESH", "windows": {"7d": good}}})
    assert hv.budget_forecast_line(now) is not None
    write({"claude": {"state": "FRESH", "windows": {"7d": dict(good, observed_at=now - 1000)}}})
    assert hv.budget_forecast_line(now) is None                     # stale row
    write({"claude": {"state": "FRESH", "windows": {"5h": good}}})
    assert hv.budget_forecast_line(now) is None                     # no 7d
    write({"claude": {"state": "STALE", "windows": {"7d": good}}})
    assert hv.budget_forecast_line(now) is None                     # non-fresh account
    write({"claude": {"state": "FRESH", "windows": {"7d": dict(good, burn_h="x")}}})
    assert hv.budget_forecast_line(now) is None                     # malformed field
    write(5)
    assert hv.budget_forecast_line(now) is None                     # non-object accounts




def test_budget_forecast_unknown_reason_distinguishes_a_spent_window(tmp_path, monkeypatch):
    import json
    now = 1795129932.0
    path = tmp_path / "budget.json"
    monkeypatch.setattr(hv, "BUDGET_FILE", path)
    assert hv.budget_forecast_unknown_reason(now) == "no readable budget view"
    path.write_text("{broken\n")
    assert hv.budget_forecast_unknown_reason(now) == "no readable budget view"
    good = {"state": "FRESH", "used": 0.25, "burn_h": 0.0067, "eta_s": 401265,
            "reset_at": now + 445668, "observed_at": now - 10}

    def write(row, account="claude", state="FRESH"):
        path.write_text(json.dumps({"accounts": {account: {
            "state": state, "windows": {"7d": row}}}}))

    spent = dict(good, used=1.0, burn_h=0.0, eta_s=None, reset_at=now + 432000)
    write(spent)
    reason = hv.budget_forecast_unknown_reason(now)
    assert "100% used" in reason and "no burn forecast" in reason and "reset" in reason
    write(dict(good, observed_at=now - 1000))
    assert hv.budget_forecast_unknown_reason(now) == "7d budget row stale"
    write(dict(good, burn_h=0.0))
    assert hv.budget_forecast_unknown_reason(now) == "7d forecast fields unreadable"
    write(dict(good, used=1.0, burn_h=0.0, eta_s=None, reset_at=now - 10))
    assert "reset" not in hv.budget_forecast_unknown_reason(now)
    write(good, account="codex-a")
    assert hv.budget_forecast_unknown_reason(now) == "no fresh account row"
    path.write_text(json.dumps({"accounts": {"claude": {
        "state": "FRESH", "windows": {"5h": good}}}}))
    assert hv.budget_forecast_unknown_reason(now) == "no fresh 7d budget row"


def test_budget_forecast_unknown_reason_names_the_last_window_reading(tmp_path, monkeypatch):
    import json
    now = 1795129932.0
    path = tmp_path / "budget.json"
    monkeypatch.setattr(hv, "BUDGET_FILE", path)
    # Non-FRESH account with a window that has an observed_at: names it.
    path.write_text(json.dumps({"accounts": {"claude": {
        "state": "UNREADABLE", "windows": {"7d": {"state": "STALE", "observed_at": now - 7200}}}}}))
    reason = hv.budget_forecast_unknown_reason(now)
    assert "no fresh account row" in reason and "last window reading" in reason
    assert time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now - 7200)) in reason
    # Non-FRESH account with empty windows: falls back to the view's produced_at.
    path.write_text(json.dumps({"produced_at": now - 3600, "accounts": {"claude": {
        "state": "UNREADABLE", "windows": {}}}}))
    reason = hv.budget_forecast_unknown_reason(now)
    assert "no fresh account row" in reason and "budget view written" in reason
    assert time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now - 3600)) in reason
    # Non-FRESH account with no timestamps at all: still fails closed, no guess.
    path.write_text(json.dumps({"accounts": {"claude": {
        "state": "UNREADABLE", "windows": {}}}}))
    assert hv.budget_forecast_unknown_reason(now) == "no fresh account row; no window reading on record"

def test_budget_forecast_line_reads_codex_without_a_claude_row(tmp_path, monkeypatch):
    import json
    now = 1795129932.0
    row = {"state": "FRESH", "used": 0.48, "burn_h": 0.0114, "eta_s": 167109,
           "reset_at": now + 456610, "observed_at": now - 10}
    path = tmp_path / "budget.json"
    path.write_text(json.dumps({"accounts": {"codex-a": {
        "state": "FRESH", "windows": {"7d": row}}}}))
    monkeypatch.setattr(hv, "BUDGET_FILE", path)
    line = hv.budget_forecast_line(now, "codex-a", "codex")
    assert "budget-codex 7d: 48% used" in line and "short of reset" in line
    assert hv.budget_forecast_line(now) is None


def test_map_evidence_line_reports_the_weak_room_test(tmp_path, monkeypatch):
    import json
    import time
    fp = tmp_path / "rssi-fingerprint.json"
    state = tmp_path / "map-state.json"
    fp.write_text(json.dumps({"loo": {"n": 3, "correct": 0,
                                      "majority_baseline_accuracy": 0.67}}))
    state.write_text(json.dumps({"markers": {
        "ilya": {"age_h": 202.6}, "rozalia": {"age_h": 202.5}, "bruno": {"age_h": 205.4}}}))
    now = time.time()
    monkeypatch.setattr(hv, "RSSI_FP_FILE", fp)
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    line = hv.map_evidence_line(now)
    assert "0/3 correct" in line and "67% by always guessing" in line
    assert "3 labels, newest label 202 h old" in line
    assert "no better than a guess" in line


def test_map_evidence_line_when_the_room_test_beats_the_baseline(tmp_path, monkeypatch):
    import json
    import time
    fp = tmp_path / "rssi-fingerprint.json"
    fp.write_text(json.dumps({"loo": {"n": 3, "correct": 2,
                                      "majority_baseline_accuracy": 0.5}}))
    monkeypatch.setattr(hv, "RSSI_FP_FILE", fp)
    monkeypatch.setattr(hv, "MAP_STATE_FILE", tmp_path / "absent-state.json")
    # no state file -> label ages UNKNOWN, but the room test is still reported
    assert hv.map_evidence_line(time.time()) is None  # state is required
    state = tmp_path / "map-state.json"
    state.write_text(json.dumps({"markers": {"ilya": {"age_h": "x"}}}))
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    line = hv.map_evidence_line(time.time())
    assert "2/3 correct vs 50% by always guessing" in line
    assert "label ages UNKNOWN" in line and "beats the majority baseline" in line
    assert "no better" not in line


def test_map_evidence_line_fails_closed(tmp_path, monkeypatch):
    import json
    import os
    import time
    fp = tmp_path / "rssi-fingerprint.json"
    state = tmp_path / "map-state.json"
    monkeypatch.setattr(hv, "RSSI_FP_FILE", fp)
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    now = time.time()
    assert hv.map_evidence_line(now) is None                        # missing
    fp.write_text("{broken\n")
    state.write_text("{}")
    assert hv.map_evidence_line(now) is None                        # malformed fingerprint
    good = {"loo": {"n": 3, "correct": 0, "majority_baseline_accuracy": 0.67}}
    fp.write_text(json.dumps(good))
    assert hv.map_evidence_line(now) is not None                    # baseline case
    fp.write_text(json.dumps({}))
    assert hv.map_evidence_line(now) is None                        # no loo
    fp.write_text(json.dumps({"loo": {"n": 0, "correct": 0, "majority_baseline_accuracy": 0.67}}))
    assert hv.map_evidence_line(now) is None                        # no labelled moments
    fp.write_text(json.dumps({"loo": {"n": 3, "correct": 4, "majority_baseline_accuracy": 0.67}}))
    assert hv.map_evidence_line(now) is None                        # impossible score
    fp.write_text(json.dumps({"loo": {"n": 3, "correct": 0, "majority_baseline_accuracy": "x"}}))
    assert hv.map_evidence_line(now) is None                        # malformed field
    fp.write_text(json.dumps(good))
    state.write_text("{broken\n")
    assert hv.map_evidence_line(now) is None                        # malformed map state
    state.write_text("{}")
    os.utime(state, (now - hv.MAP_EVIDENCE_MAX_AGE_S - 120,) * 2)
    assert hv.map_evidence_line(now) is None                        # stale renderer

def test_map_priors_line_is_fresh_when_priors_are_fresh_and_adopted(tmp_path, monkeypatch):
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    priors = tmp_path / "priors.json"
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 3600, timezone.utc).isoformat(),
        "validation": "leave-one-day-out",
        "room_hours": {"bedroom": {"newest_age_hours": 2.0}},
        "rooms": {
            "bedroom": {
                "by_hour_utc": {
                    "0": {
                        "beats_hand_set": True,
                        "heldout_n": 20,
                        "heldout_days": 20,
                        "p_active": 0.6,
                        "n": 20,
                    }
                },
                "night_gate": {"adopted": True},
                "day_gate": {"adopted": True},
            }
        },
    }
    priors.write_text(json.dumps(doc))
    os.utime(priors, (now, now))
    monkeypatch.setattr(hv, "MAP_PRIORS_FILE", priors)
    line = hv.map_priors_line(now)
    assert line.startswith("MAP LEARNED PRIORS: fresh,"), line
    assert "1 adopted hour prior (of 24 room-hours)" in line and "newest 2 h old" in line, line
    assert "held-out down to 20 days" in line, line


def test_map_priors_line_reports_a_room_age_range_not_the_max_as_newest(tmp_path, monkeypatch):
    """2026-12-27 live: bedroom source 18.2 h old, living room 1.2 h old, and the line said
    "newest 18 h old" beside a 60 s old living-room camera: 18 h is the max, not the newest."""
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    priors = tmp_path / "priors.json"
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 3600, timezone.utc).isoformat(),
        "validation": "leave-one-day-out",
        "room_hours": {
            "bedroom": {"newest_age_hours": 18.2},
            "living_room": {"newest_age_hours": 1.2},
        },
        "rooms": {
            "bedroom": {
                "by_hour_utc": {
                    "0": {"beats_hand_set": True, "heldout_n": 20, "heldout_days": 20,
                          "p_active": 0.6, "n": 20}
                },
                "night_gate": {"adopted": True},
                "day_gate": {"adopted": True},
            },
            "living_room": {
                "by_hour_utc": {},
                "night_gate": {"adopted": False},
                "day_gate": {"adopted": False},
            },
        },
    }
    priors.write_text(json.dumps(doc))
    os.utime(priors, (now, now))
    monkeypatch.setattr(hv, "MAP_PRIORS_FILE", priors)
    line = hv.map_priors_line(now)
    assert "newest per room 72 min to 18 h old" in line, line
    assert "newest 18 h" not in line, line


def test_map_priors_line_is_stale_when_mtime_is_old(tmp_path, monkeypatch):
    import os, time
    now = time.time()
    priors = tmp_path / "priors.json"
    priors.write_text("{}")
    os.utime(priors, (now - hv.MAP_EVIDENCE_MAX_AGE_S - 60, now - hv.MAP_EVIDENCE_MAX_AGE_S - 60))
    monkeypatch.setattr(hv, "MAP_PRIORS_FILE", priors)
    assert hv.map_priors_line(now) == "MAP LEARNED PRIORS: stale (no fresh learned priors file)"


def test_map_priors_line_is_hand_set_when_generated_utc_missing(tmp_path, monkeypatch):
    import json, os, time
    now = time.time()
    priors = tmp_path / "priors.json"
    doc = {"validation": "leave-one-day-out", "rooms": {}}
    priors.write_text(json.dumps(doc))
    os.utime(priors, (now, now))
    monkeypatch.setattr(hv, "MAP_PRIORS_FILE", priors)
    assert hv.map_priors_line(now) == "MAP LEARNED PRIORS: hand-set (learned priors undated)"


def test_map_priors_line_is_none_when_file_missing(tmp_path, monkeypatch):
    import time
    now = time.time()
    monkeypatch.setattr(hv, "MAP_PRIORS_FILE", tmp_path / "does-not-exist.json")
    assert hv.map_priors_line(now) is None


def test_patterns_line_reads_old_manual_scores_without_a_thirty_minute_mtime_gate(tmp_path, monkeypatch):
    """Live 2026-12-27: patterns.json from Dec 25 15:34 (41 h old, manual scorer) read
    "stale (no fresh pattern scores file)" even though its generated_utc was inside 48 h."""
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    pat = tmp_path / "patterns.json"
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 41 * 3600, timezone.utc).isoformat(),
        "hypotheses": [
            {"id": "H2-living-evening-peak", "n": 47, "hit_rate": 0.064,
             "interval95": [0.022, 0.172]},
        ],
    }
    pat.write_text(json.dumps(doc))
    os.utime(pat, (now - 41 * 3600, now - 41 * 3600))
    monkeypatch.setattr(hv, "PATTERNS_FILE", pat)
    line = hv.patterns_line(now)
    assert line == "PATTERNS: fresh, 1 scored; 1 rejected (H2-living-evening-peak hit 3/47)", line


def test_patterns_line_does_not_count_an_unknown_partial_count_as_scored(tmp_path, monkeypatch):
    """Live 2026-12-27: patterns.json had H2 scored and H3 UNKNOWN with n=1 and no
    hit_rate/interval; the line said "2 scored; 1 rejected" and left the reader
    wondering what happened to the second scored claim."""
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    pat = tmp_path / "patterns.json"
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 60, timezone.utc).isoformat(),
        "hypotheses": [
            {"id": "H1-sleep-0305", "status": "UNKNOWN", "n": 0},
            {"id": "H2-living-evening-peak", "status": "NEW", "n": 49, "hits": 3,
             "hit_rate": 0.061, "interval95": [0.021, 0.165]},
            {"id": "H3-bruno-bedroom-window", "status": "UNKNOWN", "n": 1,
             "hit_rate": None, "interval95": None},
            {"id": "H4-lights-out-after-motion", "status": "UNKNOWN", "n": 0},
            {"id": "H5-redmi-means-home", "status": "UNKNOWN", "n": 0},
        ],
    }
    pat.write_text(json.dumps(doc))
    os.utime(pat, (now, now))
    monkeypatch.setattr(hv, "PATTERNS_FILE", pat)
    line = hv.patterns_line(now)
    assert line == ("PATTERNS: fresh, 1 of 5 scored; 1 rejected "
                    "(H2-living-evening-peak hit 3/49); 4 UNKNOWN (no verdict yet)"), line


def test_patterns_line_names_a_scored_hypothesis_whose_interval_spans_half(tmp_path, monkeypatch):
    """Live 2027-01-01: H4 scored 9/24, CI [0.212, 0.573]; the line said "2 of 5 scored; 1
    rejected ...; 4 UNKNOWN" and never named the second scored claim or its number."""
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    pat = tmp_path / "patterns.json"
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 60, timezone.utc).isoformat(),
        "hypotheses": [
            {"id": "H1-sleep-0305", "status": "UNKNOWN", "n": 0},
            {"id": "H2-living-evening-peak", "status": "NEW", "n": 51, "hits": 3,
             "hit_rate": 0.059, "interval95": [0.02, 0.159]},
            {"id": "H3-bruno-bedroom-window", "status": "UNKNOWN", "n": 1,
             "hit_rate": None, "interval95": None},
            {"id": "H4-lights-out-after-motion", "status": "NEW", "n": 24, "hits": 9,
             "hit_rate": 0.375, "interval95": [0.212, 0.573]},
            {"id": "H5-redmi-means-home", "status": "UNKNOWN", "n": 0},
        ],
    }
    pat.write_text(json.dumps(doc))
    os.utime(pat, (now, now))
    monkeypatch.setattr(hv, "PATTERNS_FILE", pat)
    line = hv.patterns_line(now)
    assert line == ("PATTERNS: fresh, 2 of 5 scored; 1 rejected "
                    "(H2-living-evening-peak hit 3/51); 1 inconclusive "
                    "(H4-lights-out-after-motion hit 9/24); 3 UNKNOWN (no verdict yet)"), line


def test_patterns_line_is_stale_after_48_h_even_with_a_fresh_mtime(tmp_path, monkeypatch):
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    pat = tmp_path / "patterns.json"
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 49 * 3600, timezone.utc).isoformat(),
        "hypotheses": [],
    }
    pat.write_text(json.dumps(doc))
    os.utime(pat, (now, now))
    monkeypatch.setattr(hv, "PATTERNS_FILE", pat)
    assert hv.patterns_line(now) == "PATTERNS: stale (pattern scores older than 48 h)"


def test_map_priors_line_keeps_hand_set_when_no_hour_is_adopted(tmp_path, monkeypatch):
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    priors = tmp_path / "priors.json"
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 3600, timezone.utc).isoformat(),
        "validation": "leave-one-day-out",
        "room_hours": {"bedroom": {"newest_age_hours": 2.0}},
        "rooms": {
            "bedroom": {
                "by_hour_utc": {
                    "0": {
                        "beats_hand_set": False,
                        "heldout_n": 50,
                        "heldout_days": 30,
                        "p_active": 0.5,
                    }
                },
                "night_gate": {"adopted": True},
            }
        },
    }
    priors.write_text(json.dumps(doc))
    os.utime(priors, (now, now))
    monkeypatch.setattr(hv, "MAP_PRIORS_FILE", priors)
    assert hv.map_priors_line(now) == "MAP LEARNED PRIORS: hand-set (no adopted hour priors)"


def test_map_priors_line_counts_only_hours_the_renderer_reads_under_its_gate(tmp_path, monkeypatch):
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    priors = tmp_path / "priors.json"
    good = {"beats_hand_set": True, "heldout_n": 30, "heldout_days": 30, "p_active": 0.7}
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 3600, timezone.utc).isoformat(),
        "validation": "leave-one-day-out",
        "room_hours": {"bedroom": {"newest_age_hours": 2.0}},
        "rooms": {
            "bedroom": {
                "by_hour_utc": {"0": good, "12": good, "22": good},
                # Night adopted, day refused: hour 12 is never read as learned.
                "night_gate": {"adopted": True},
                "day_gate": {"adopted": False, "reason": "clustered"},
            },
            "living_room": {
                "by_hour_utc": {"3": good, "14": good},
                # Neither window adopted: none of its hour cells are adopted.
                "night_gate": {"adopted": False},
                "day_gate": {"adopted": False},
            },
        },
    }
    priors.write_text(json.dumps(doc))
    os.utime(priors, (now, now))
    monkeypatch.setattr(hv, "MAP_PRIORS_FILE", priors)
    line = hv.map_priors_line(now)
    assert "2 adopted hour priors (of 48 room-hours)" in line, line


def test_map_priors_line_requires_the_renderers_twenty_heldout_hours(tmp_path, monkeypatch):
    import json, os, time
    from datetime import datetime, timezone
    now = time.time()
    priors = tmp_path / "priors.json"
    doc = {
        "generated_utc": datetime.fromtimestamp(now - 3600, timezone.utc).isoformat(),
        "validation": "leave-one-day-out",
        "rooms": {
            "bedroom": {
                "by_hour_utc": {
                    "0": {
                        "beats_hand_set": True,
                        "heldout_n": 19,
                        "heldout_days": 30,
                        "p_active": 0.6,
                    }
                },
                "night_gate": {"adopted": True},
            }
        },
    }
    priors.write_text(json.dumps(doc))
    os.utime(priors, (now, now))
    monkeypatch.setattr(hv, "MAP_PRIORS_FILE", priors)
    assert hv.map_priors_line(now) == "MAP LEARNED PRIORS: hand-set (no adopted hour priors)"

def test_where_is_ilya_line_states_the_weak_test_and_stale_phone(tmp_path, monkeypatch):
    import json
    import time
    fp = tmp_path / "rssi-fingerprint.json"
    state = tmp_path / "map-state.json"
    fp.write_text(json.dumps({
        "loo": {"n": 3, "correct": 0, "majority_baseline_accuracy": 0.33},
        "confidence": "UNKNOWN",
        "live": {"state": "UNKNOWN", "rssi_age_s": 107362.9,
                 "reason": "redmi10 rssi stale"}}))
    state.write_text(json.dumps({"markers": {"ilya": {"age_h": 999.8}}}))
    monkeypatch.setattr(hv, "RSSI_FP_FILE", fp)
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    line = hv.where_is_ilya_line(time.time())
    assert line.startswith("WHERE IS ILYA: UNKNOWN.")
    assert "Room placement is no better than a guess (MAP EVIDENCE below)" in line
    assert "no current phone-app RSSI reading (last one 29 h old)" in line
    assert "Not validated against labels yet" not in line
    assert len(line) <= hv.MAX_COLS


def test_where_is_ilya_line_does_not_claim_a_validated_location(tmp_path, monkeypatch):
    import json
    import time
    fp = tmp_path / "rssi-fingerprint.json"
    state = tmp_path / "map-state.json"
    fp.write_text(json.dumps({
        "loo": {"n": 10, "correct": 9, "majority_baseline_accuracy": 0.5},
        "confidence": 0.9,
        "live": {"state": "fresh", "rssi_age_s": 30.0, "dbm": -55.0}}))
    state.write_text(json.dumps({"markers": {"ilya": {"age_h": 2.0}}}))
    monkeypatch.setattr(hv, "RSSI_FP_FILE", fp)
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    line = hv.where_is_ilya_line(time.time())
    assert "Room placement beats the guessing baseline, but an RSSI room guess " \
           "is not a validated location" in line
    assert "a live phone-app RSSI reading exists" in line
    assert len(line) <= hv.MAX_COLS


def test_where_is_ilya_line_names_unknown_map_confidence(tmp_path, monkeypatch):
    import json
    import time
    fp = tmp_path / "rssi-fingerprint.json"
    state = tmp_path / "map-state.json"
    fp.write_text(json.dumps({
        "loo": {"n": 3, "correct": 2, "majority_baseline_accuracy": 0.33},
        "confidence": "UNKNOWN",
        "live": {"state": "UNKNOWN", "reason": "no redmi10 rssi"}}))
    state.write_text(json.dumps({"markers": {}}))
    monkeypatch.setattr(hv, "RSSI_FP_FILE", fp)
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    line = hv.where_is_ilya_line(time.time())
    assert "Room placement beats the guessing baseline, but the map's room " \
           "confidence is UNKNOWN" in line
    assert "no usable live phone-app RSSI reading" in line
    assert len(line) <= hv.MAX_COLS


def test_where_is_ilya_line_fails_closed_without_fresh_map_evidence(tmp_path, monkeypatch):
    import json
    import os
    import time
    fp = tmp_path / "rssi-fingerprint.json"
    state = tmp_path / "map-state.json"
    monkeypatch.setattr(hv, "RSSI_FP_FILE", fp)
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    now = time.time()
    line = hv.where_is_ilya_line(now)
    assert line.startswith("WHERE IS ILYA: UNKNOWN.")
    assert "No fresh map evidence" in line
    fp.write_text(json.dumps({"loo": {"n": 3, "correct": 0,
                                      "majority_baseline_accuracy": 0.67}}))
    state.write_text(json.dumps({"markers": {}}))
    os.utime(fp, (now - hv.MAP_EVIDENCE_MAX_AGE_S - 120,) * 2)
    assert "No fresh map evidence" in hv.where_is_ilya_line(now)


def test_draw_uses_the_derived_where_is_ilya_line(tmp_path, monkeypatch):
    import json
    fp = tmp_path / "rssi-fingerprint.json"
    state = tmp_path / "map-state.json"
    fp.write_text(json.dumps({
        "loo": {"n": 3, "correct": 0, "majority_baseline_accuracy": 0.33},
        "confidence": "UNKNOWN",
        "live": {"state": "UNKNOWN", "rssi_age_s": 107362.9}}))
    state.write_text(json.dumps({"markers": {"ilya": {"age_h": 999.8}}}))
    monkeypatch.setattr(hv, "SITE", tmp_path)
    monkeypatch.setattr(hv, "RSSI_FP_FILE", fp)
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    monkeypatch.setattr(hv, "CAMERAS", {})
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "missing-heartbeat.json")
    out = hv.draw(max_rows=hv.MAX_ROWS)
    line = next(l for l in out.splitlines() if l.startswith("WHERE IS ILYA"))
    assert "no better than a guess" in line and "last one 29 h old" in line
    assert "Not validated against labels yet" not in out


def test_bruno_line_names_the_map_ghost_instead_of_no_observation(tmp_path, monkeypatch):
    import json
    import time
    state = tmp_path / "map-state.json"
    state.write_text(json.dumps({"markers": {
        "bruno": {"room": "bedroom",
                  "why": "ghost: label bedroom_window_watching_rozalia is 2.0d old",
                  "age_h": 48.0}}}))
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    line = hv.bruno_line(time.time())
    assert line.startswith("BRUNO: UNKNOWN;")
    assert "bedroom_window_watching_rozalia 2.0d old" in line
    assert "(bedroom)" in line
    assert "no current observation" in line
    assert "no observation yet" not in line
    pat_file = tmp_path / "patterns.json"
    pat_file.write_text('{"generated_utc": "2026-12-25T15:34:07+00:00", "hypotheses": []}')
    monkeypatch.setattr(hv, "PATTERNS_FILE", pat_file)
    pat = hv.patterns_line(time.time())
    assert len(("  " + pat + "  " + line)) <= hv.MAX_COLS


def test_bruno_line_says_a_week_old_ghost_label_cannot_place_him(tmp_path, monkeypatch):
    import json
    import time
    state = tmp_path / "map-state.json"
    state.write_text(json.dumps({"markers": {
        "bruno": {"room": "bedroom",
                  "why": "ghost: label bedroom_window_watching_rozalia is 41.8d old",
                  "age_h": 1003.3}}}))
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    line = hv.bruno_line(time.time())
    assert line == "BRUNO: UNKNOWN; last label 41.8 d old (bedroom), too old to place him."
    assert "ghost label" not in line
    # A young ghost still names the label, as before.
    state.write_text(json.dumps({"markers": {
        "bruno": {"room": "bedroom",
                  "why": "ghost: label bedroom_window_watching_rozalia is 2.0d old",
                  "age_h": 48.0}}}))
    assert "ghost label bedroom_window_watching_rozalia 2.0d old" in hv.bruno_line(time.time())


def test_bruno_line_reads_no_observation_only_without_a_fresh_marker(tmp_path, monkeypatch):
    import json
    import os
    import time
    state = tmp_path / "map-state.json"
    state.write_text(json.dumps({"markers": {"ilya": {"age_h": 999.8}}}))
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    now = time.time()
    assert hv.bruno_line(now) == "BRUNO: no observation yet."
    # stale map state must not claim there are no labels from old data
    os.utime(state, (now - 7 * 86400, now - 7 * 86400))
    assert hv.bruno_line(now) == "BRUNO: no observation yet."


def test_draw_uses_the_derived_bruno_line(tmp_path, monkeypatch):
    import json
    state = tmp_path / "map-state.json"
    state.write_text(json.dumps({"markers": {
        "bruno": {"room": "bedroom",
                  "why": "ghost: label bedroom_window_watching_rozalia is 41.8d old"}}}))
    monkeypatch.setattr(hv, "SITE", tmp_path)
    monkeypatch.setattr(hv, "PATTERNS_FILE", tmp_path / "missing-patterns.json")
    monkeypatch.setattr(hv, "MAP_STATE_FILE", state)
    monkeypatch.setattr(hv, "CAMERAS", {})
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "missing-heartbeat.json")
    out = hv.draw(max_rows=hv.MAX_ROWS)
    line = next(l for l in out.splitlines() if l.startswith("PATTERNS:"))
    assert "bedroom_window_watching_rozalia" in line and "BRUNO: UNKNOWN" in line
    assert "BRUNO: no observation yet" not in out


def test_audio_listener_line_reports_process_state(tmp_path, monkeypatch):
    import json
    import os
    now = 1795194160.0
    path = tmp_path / "audio-listener-status.json"
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "WARMING", "wall_s": 240.4,
                                "suspended_s": 1800.0, "suspended_stop_s": 1800.0,
                                "suspended_speaking_s": 0.0}))
    os.utime(path, (now - 5, now - 5))
    monkeypatch.setattr(hv, "AUDIO_STATUS", path)
    line = hv.audio_listener_line(now)
    assert "LISTENING" in line and "coverage warming up" in line and "240 of 600 s listened" in line
    assert "(30 min suspended by a household stop)" in line  # a stop, not a slow restart, explains it
    assert "heartbeat 5s old" in line
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "WARMING"}))
    assert "coverage warming up" in hv.audio_listener_line(now) and "of 600 s" not in hv.audio_listener_line(now)
    # WARMING already carried the yield clause; it must also name a stale release, or the
    # minutes right after a restart hide wrong-release bytes behind "warming up".
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "WARMING", "wall_s": 372.0,
                                "suspended_s": 0.0, "analysed_1h": 52, "passed_1h": 52,
                                "text_1h": 0, "text_share_passed": 0.0,
                                "loud_1h": 3, "text_loud_1h": 0, "very_loud_1h": 0,
                                "code_state": "stale", "code_release": "384e1559e349",
                                "pin_release": "abc123456789", "started_s_ago": 372}))
    os.utime(path, (now - 5, now - 5))
    line = hv.audio_listener_line(now)
    assert "coverage warming up" in line and "text in 0 of 3 loud (RMS>=800) segments" in line
    assert "code 384e1559e for 6 min, pin abc123456 - restart to follow" in line
    # Transcriber yield beside coverage: GREEN coverage with a silent transcriber must not read healthy.
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
                                "analysed_1h": 100, "text_1h": 6, "text_share": 0.06}))
    os.utime(path, (now - 5, now - 5))
    line = hv.audio_listener_line(now)
    assert "coverage GREEN" in line and "text in 6 of 100 analysed segments (6%)" in line
    # Counterexample: nothing analysed is UNKNOWN yield, not 0%; an old status without the keys claims nothing.
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
                                "analysed_1h": 0, "text_1h": 0, "text_share": None}))
    assert "nothing analysed in the last hour" in hv.audio_listener_line(now)
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0}))
    line = hv.audio_listener_line(now)
    assert "analysed segments" not in line and "gate-passed" not in line
    # Gate-passed denominator preferred when present: separates quiet room from dead transcriber.
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
                                "analysed_1h": 514, "passed_1h": 421, "text_1h": 2,
                                "text_share": 0.004, "text_share_passed": 0.005}))
    os.utime(path, (now - 5, now - 5))
    line = hv.audio_listener_line(now)
    assert "text in 2 of 421 gate-passed segments (0%)" in line
    # Loud denominator beside it: 0% over floor noise must not read as a dead transcriber.
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
                                "analysed_1h": 185, "passed_1h": 185, "text_1h": 0,
                                "text_share": 0.0, "text_share_passed": 0.0,
                                "loud_1h": 7, "text_loud_1h": 0}))
    os.utime(path, (now - 5, now - 5))
    line = hv.audio_listener_line(now)
    assert "text in 0 of 185 gate-passed segments (0%); text in 0 of 7 loud (RMS>=800) segments" in line
    # Very-loud subset named when present; absent/zero adds nothing (old status).
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
                                "analysed_1h": 185, "passed_1h": 185, "text_1h": 0,
                                "text_share": 0.0, "text_share_passed": 0.0,
                                "loud_1h": 72, "text_loud_1h": 0,
                                "very_loud_1h": 65, "text_very_loud_1h": 0}))
    os.utime(path, (now - 5, now - 5))
    line = hv.audio_listener_line(now)
    assert "text in 0 of 72 loud (RMS>=800) segments, including 0 of 65 very loud (RMS>=3400)" in line
    # Below very-loud min-n (10) the subclause is noise: 0 of 1 at night must not read as failure.
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
                                "analysed_1h": 134, "passed_1h": 134, "text_1h": 5,
                                "text_share": 0.037, "text_share_passed": 0.037,
                                "loud_1h": 134, "text_loud_1h": 5,
                                "very_loud_1h": 1, "text_very_loud_1h": 0}))
    os.utime(path, (now - 5, now - 5))
    line = hv.audio_listener_line(now)
    assert "text in 5 of 134 loud (RMS>=800) segments" in line and "very loud" not in line
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
                                "analysed_1h": 514, "passed_1h": 0, "text_1h": 0,
                                "text_share": 0.0, "text_share_passed": None}))
    assert "nothing passed the energy gate in the last hour" in hv.audio_listener_line(now)


def test_audio_listener_line_names_code_older_than_the_pin(tmp_path, monkeypatch):
    import json
    import os
    now = 1795194160.0
    path = tmp_path / "audio-listener-status.json"
    doc = {"state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
           "code_state": "stale", "code_release": "384e1559e349", "pin_release": "abc123456789",
           "started_s_ago": 7200}
    path.write_text(json.dumps(doc))
    os.utime(path, (now - 5, now - 5))
    monkeypatch.setattr(hv, "AUDIO_STATUS", path)
    line = hv.audio_listener_line(now)
    # The pin moved without restarting the listener (2026-12-14): coverage alone would read healthy.
    assert "code 384e1559e for 120 min, pin abc123456 - restart to follow" in line
    # Counterexamples: a just-moved pin, unknown code identity and an old status add nothing.
    for change in ({"code_state": "moved"}, {"code_state": "unknown"}, {"code_state": None}):
        path.write_text(json.dumps(dict(doc, **change)))
        os.utime(path, (now - 5, now - 5))
        assert "restart to follow" not in hv.audio_listener_line(now)


def test_audio_listener_line_does_not_show_green_while_suspended(tmp_path, monkeypatch):
    import json
    import os
    now = 1795194160.0
    path = tmp_path / "audio-listener-status.json"
    path.write_text(json.dumps({"state": "SUSPENDED", "suspend_cause": "household_stop",
                                "coverage_state": "GREEN", "coverage": 0.9,
                                "suspended_s": 1800.0, "suspended_stop_s": 1800.0,
                                "suspended_speaking_s": 0.0}))
    os.utime(path, (now - 5, now - 5))
    monkeypatch.setattr(hv, "AUDIO_STATUS", path)
    line = hv.audio_listener_line(now)
    assert "UNKNOWN" in line and "suspended by a household stop" in line
    assert "coverage GREEN" not in line
    # A speaking-lock snapshot is Mishe's own voice: coverage stands and the pause is named.
    path.write_text(json.dumps({"state": "SUSPENDED", "suspend_cause": "speaking",
                                "coverage_state": "GREEN", "coverage": 0.9,
                                "suspended_s": 120.0, "suspended_stop_s": 0.0,
                                "suspended_speaking_s": 120.0}))
    os.utime(path, (now - 5, now - 5))
    line = hv.audio_listener_line(now)
    assert "UNKNOWN" not in line and "coverage GREEN" in line and "paused while Mishe spoke" in line
    # An old snapshot with no cause does not claim a household stop.
    path.write_text(json.dumps({"state": "SUSPENDED", "coverage_state": "GREEN", "coverage": 0.9,
                                "suspended_s": 1800.0}))
    os.utime(path, (now - 5, now - 5))
    line = hv.audio_listener_line(now)
    assert "UNKNOWN" in line and "household stop" not in line


def test_audio_listener_line_fails_closed(tmp_path, monkeypatch):
    import json
    import os
    now = 1795194160.0
    path = tmp_path / "audio-listener-status.json"
    monkeypatch.setattr(hv, "AUDIO_STATUS", path)
    assert hv.audio_listener_line(now) == "  LISTENER: UNKNOWN (no readable heartbeat)"
    path.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN"}))
    os.utime(path, (now - 900, now - 900))
    line = hv.audio_listener_line(now)
    assert "UNKNOWN" in line and "not reporting" in line
    path.write_text("{broken\n")
    os.utime(path, (now, now))
    assert "UNKNOWN" in hv.audio_listener_line(now)


def test_containment_trip_line_names_a_trip_inside_the_gap(tmp_path, monkeypatch):
    import json
    now = 1795998000.0
    directory = tmp_path / "containment"
    directory.mkdir()
    (directory / "tripped-100.json").write_text(json.dumps({"at": now - 3600, "reason": "old trip"}))
    (directory / "tripped-200.json").write_text(json.dumps({"at": now - 600, "reason": "SSH listener unavailable"}))
    monkeypatch.setattr(hv, "CONTAINMENT_DIR", directory)
    line = hv.containment_trip_line(now, now - 900)
    assert "containment trip" in line and "SSH listener unavailable" in line
    assert "guard owner" in line and "old trip" not in line
    assert hv.containment_trip_line(now, now - 300) is None  # trip predates the heartbeat
    assert hv.containment_trip_line(now, None) is None
    (directory / "tripped-200.json").write_text("{broken\n")
    assert hv.containment_trip_line(now, now - 900) is None  # unreadable trip, fail closed


def test_sound_lines_show_trip_cause_only_for_a_stale_listener(tmp_path, monkeypatch):
    import json
    import os
    now = 1795998000.0
    status = tmp_path / "audio-listener-status.json"
    status.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN"}))
    os.utime(status, (now - 900, now - 900))
    monkeypatch.setattr(hv, "AUDIO_STATUS", status)
    monkeypatch.setattr(hv, "AUDIO", tmp_path / "absent.jsonl")
    directory = tmp_path / "containment"
    directory.mkdir()
    (directory / "tripped-200.json").write_text(json.dumps({"at": now - 600, "reason": "SSH listener unavailable"}))
    monkeypatch.setattr(hv, "CONTAINMENT_DIR", directory)
    lines = hv.sound_lines(now)
    assert lines[0].startswith("  LISTENER: UNKNOWN")
    assert "containment trip" in lines[1]
    os.utime(status, (now - 5, now - 5))
    assert not any("containment trip" in line for line in hv.sound_lines(now))


def test_sound_lines_show_listener_state_even_without_a_log(tmp_path, monkeypatch):
    monkeypatch.setattr(hv, "AUDIO", tmp_path / "absent.jsonl")
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "absent.json")
    lines = hv.sound_lines(1795194160.0)
    assert lines[0].startswith("  LISTENER: UNKNOWN")
    assert "no audio log" in lines[1]

def test_sound_lines_heard_section_names_gate_passed_not_every_segment(tmp_path, monkeypatch):
    # Live 2026-12-15: last hour 437 of 515 segments were SILENT_OR_DROPPED
    # (never transcribed). "every segment is transcribed" certified checking
    # the listener did not do; the empty list must name the gate as a cause.
    import json as _json
    import os as _os
    now = 1797297000.0
    status = tmp_path / "audio-listener-status.json"
    status.write_text(_json.dumps({"state": "LISTENING", "coverage_state": "GREEN"}))
    _os.utime(status, (now - 5, now - 5))
    monkeypatch.setattr(hv, "AUDIO_STATUS", status)
    audio = tmp_path / "audio.jsonl"
    # One dropped row (never transcribed) and one gate-passed NO_SPEECH row,
    # both inside the transcript window, no kept text.
    rows = [
        {"t": now - 30, "room": "livingroom", "source": "mic", "rms": 250,
         "status": "SILENT_OR_DROPPED"},
        {"t": now - 20, "room": "livingroom", "source": "mic", "rms": 500,
         "status": "NO_SPEECH"},
    ]
    audio.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "AUDIO", audio)
    lines = hv.sound_lines(now)
    joined = "\n".join(lines)
    assert "every gate-passed segment is transcribed" in joined
    assert "every segment is transcribed now" not in joined
    assert "dropped at the energy gate" in joined

def test_audio_unheard_minutes_totals_row_gaps_and_fails_closed(tmp_path):
    import json
    now = 1795998000.0
    path = tmp_path / "audio.jsonl"
    assert hv.audio_unheard_detail(path, now) is None  # unreadable log stays UNKNOWN
    # 1 h window: 10 s cadence except one 300 s gap; the 60 s threshold ignores jitter.
    ws = now - 3600
    ts = list(range(int(ws), int(now) - 1200, 10)) + list(range(int(now) - 900, int(now), 10))
    rows = [{"room": "livingroom", "source": "mic", "rms": 500, "status": "NO_SPEECH", "t": t}
            for t in ts]
    # A different room's rows never count as living-room listening.
    rows += [{"room": "kitchen", "source": "mic", "rms": 500, "status": "NO_SPEECH", "t": now - 1}]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    total_s, gaps = hv.audio_unheard_detail(path, now, window_s=3600)
    assert int(total_s // 60) == 5  # 300 s gap -> 5 min
    assert len(gaps) == 1 and gaps[0][1] - gaps[0][0] == 310
    # Trailing silence (listener currently dead) counts too: 1200 s -> 20 min.
    total_s, gaps = hv.audio_unheard_detail(path, now + 1200, window_s=3600)
    assert int(total_s // 60) == 25
    assert gaps[-1] == (ts[-1], now + 1200)
    # A readable log with no living-room row inside the window reports the whole window.
    total_s, gaps = hv.audio_unheard_detail(path, now + 4000, window_s=3600)
    assert int(total_s // 60) == 60
    assert gaps == [(now + 4000 - 3600, now + 4000)]


def test_sound_lines_names_unreadable_audio_log_as_unknown_unheard(tmp_path, monkeypatch):
    import json
    import os
    now = 1795998000.0
    status = tmp_path / "audio-listener-status.json"
    status.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN"}))
    os.utime(status, (now - 5, now - 5))
    monkeypatch.setattr(hv, "AUDIO_STATUS", status)
    monkeypatch.setattr(hv, "AUDIO", tmp_path / "missing.jsonl")
    listener = hv.sound_lines(now)[0]
    assert "unheard UNKNOWN (audio log unreadable)" in listener


def test_sound_lines_names_how_much_of_the_day_was_unheard(tmp_path, monkeypatch):
    import json
    import os
    now = 1795998000.0
    status = tmp_path / "audio-listener-status.json"
    status.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN"}))
    os.utime(status, (now - 900, now - 900))  # listener not reporting right now
    monkeypatch.setattr(hv, "AUDIO_STATUS", status)
    monkeypatch.setattr(hv, "CONTAINMENT_DIR", tmp_path / "none")
    # 24 h of 30 s rows with a 5-min hole: "unheard 5 min of the last 24 h".
    ws = int(now) - 24 * 3600
    ts = [t for t in range(ws, int(now) + 1, 30) if not (int(now) - 1200 < t < int(now) - 900)]
    audio = tmp_path / "audio.jsonl"
    audio.write_text("\n".join(json.dumps({
        "room": "livingroom", "source": "mic", "rms": 500, "status": "NO_SPEECH", "t": t})
        for t in ts) + "\n")
    monkeypatch.setattr(hv, "AUDIO", audio)
    listener = hv.sound_lines(now)[0]
    assert listener.startswith("  LISTENER: UNKNOWN")
    assert "unheard 5 min of the last 24 h" in listener
    # A fully heard day says nothing about unheard time.
    audio.write_text("\n".join(json.dumps({
        "room": "livingroom", "source": "mic", "rms": 500, "status": "NO_SPEECH", "t": t})
        for t in range(ws, int(now) + 1, 30)) + "\n")
    assert "unheard" not in hv.sound_lines(now)[0]


def test_sound_lines_names_when_unheard_gaps_happened_and_containment_trips(tmp_path, monkeypatch):
    import json
    import os
    now = 1795998000.0
    status = tmp_path / "audio-listener-status.json"
    status.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN"}))
    os.utime(status, (now - 5, now - 5))
    monkeypatch.setattr(hv, "AUDIO_STATUS", status)
    trips = tmp_path / "containment"
    trips.mkdir()
    monkeypatch.setattr(hv, "CONTAINMENT_DIR", trips)
    ws = int(now) - 24 * 3600
    # Every 30 s except two holes: 01:00 h (360 s -> 6 min) and 00:30 h (180 s -> 3 min).
    ts = [t for t in range(ws, int(now) + 1, 30)
          if not (now - 10800 <= t <= now - 10500)
          and not (now - 1800 <= t <= now - 1680)]
    audio = tmp_path / "audio.jsonl"
    audio.write_text("\n".join(json.dumps({
        "room": "livingroom", "source": "mic", "rms": 500, "status": "NO_SPEECH", "t": t})
        for t in ts) + "\n")
    monkeypatch.setattr(hv, "AUDIO", audio)
    # Trip records inside each gap; one old trip outside both never attributes a gap.
    for i, at in enumerate((now - 10700, now - 1700, now - 50000)):
        (trips / ("tripped-%d.json" % i)).write_text(json.dumps({"at": at, "reason": "probe"}))
    listener = hv.sound_lines(now)[0]
    assert ("unheard 9 min of the last 24 h (2 gaps, longest 6 min, "
            "latest ended 27 min ago; a containment trip record falls inside each gap)") in listener
    # Without the second trip record, the line states the partial attribution, not all.
    (trips / "tripped-1.json").unlink()
    assert "a containment trip record falls inside 1 of 2 gaps" in hv.sound_lines(now)[0]
    # A short counted gap (90 s) is totalled but not named as a blind outage.
    short = [t for t in range(ws, int(now) + 1, 30)
             if not (now - 3600 <= t <= now - 3570)]
    audio.write_text("\n".join(json.dumps({
        "room": "livingroom", "source": "mic", "rms": 500, "status": "NO_SPEECH", "t": t})
        for t in short) + "\n")
    short_listener = hv.sound_lines(now)[0]
    assert "unheard 1 min of the last 24 h" in short_listener
    assert "containment trip" not in short_listener


def test_sound_lines_names_a_gap_covered_by_mishes_own_speaking(tmp_path, monkeypatch):
    import json
    import os
    now = 1795998000.0
    status = tmp_path / "audio-listener-status.json"
    status.write_text(json.dumps({"state": "LISTENING", "coverage_state": "GREEN"}))
    os.utime(status, (now - 5, now - 5))
    monkeypatch.setattr(hv, "AUDIO_STATUS", status)
    trips = tmp_path / "containment"
    trips.mkdir()
    monkeypatch.setattr(hv, "CONTAINMENT_DIR", trips)
    ws = int(now) - 24 * 3600
    hole_a = (now - 7200, now - 6900)
    hole_b = (now - 3600, now - 3390)
    ts = [t for t in range(ws, int(now) + 1, 30)
          if not (hole_a[0] < t < hole_a[1]) and not (hole_b[0] < t < hole_b[1])]
    audio = tmp_path / "audio.jsonl"
    audio.write_text("\n".join(json.dumps({
        "room": "livingroom", "source": "mic", "rms": 500, "status": "NO_SPEECH", "t": t})
        for t in ts) + "\n")
    monkeypatch.setattr(hv, "AUDIO", audio)
    (trips / "tripped-0.json").write_text(json.dumps({"at": (hole_a[0] + hole_a[1]) / 2, "reason": "probe"}))
    responder = tmp_path / "responder.jsonl"
    monkeypatch.setattr(hv, "RESPONDER_FILE", responder)
    # A spoken line holds the mute for hole_b (5 s slack at each end, inside the 30 s bound).
    responder.write_text(json.dumps({"kind": "spoken", "t": hole_b[0] + 5, "end": hole_b[1] - 5}) + "\n")
    listener = hv.sound_lines(now)[0]
    assert "a containment trip record falls inside 1 of 2 gaps" in listener
    assert "1 of 2 is Mishe's own speaking pause" in listener
    # A line covering only a small part of the gap does not explain it.
    responder.write_text(json.dumps({"kind": "spoken", "t": hole_b[0] + 5, "end": hole_b[0] + 40}) + "\n")
    assert "speaking pause" not in hv.sound_lines(now)[0]
    # Missing responder history stays unattributed (no claim from silence).
    responder.unlink()
    assert "speaking pause" not in hv.sound_lines(now)[0]
    # Every notable gap covered by spoken/ack rows reads as Mishe's own pause.
    (trips / "tripped-0.json").unlink()
    responder.write_text("\n".join(json.dumps(r) for r in (
        {"kind": "spoken", "t": hole_a[0] + 5, "end": hole_a[1] - 5},
        {"kind": "ack", "t": hole_b[0] + 5, "end": hole_b[1] - 5},
    )) + "\n")
    assert "each is Mishe's own speaking pause" in hv.sound_lines(now)[0]


def test_mouth_line_quiet_unknown_reads_as_quiet_not_broken(tmp_path, monkeypatch):
    from mishe_tauftauf import signal_store
    now = 1797744262.0
    monkeypatch.setattr(hv, "SITE", tmp_path)
    signal_store.register(tmp_path, "household-mouth", max_age=1200.0, subscribers=(), now=now)
    signal_store.observe_unknown(
        tmp_path, "household-mouth", now=now - 30, source="checks/household-mouth.py",
        reason="UNKNOWN household-mouth: no line spoken in the last 15 min "
               "(last at 03:50Z on the speaker, 1.6 h ago) — quiet room, nothing to judge, not a fault")
    signal_store.refresh(tmp_path, "household-mouth", now=now - 30)
    line = hv.mouth_line(now)
    assert line.startswith("  MOUTH: UNKNOWN — no line spoken in the last 15 min")
    assert "not a fault" in line and "UNKNOWN household-mouth:" not in line


def test_mouth_line_green_and_red_come_from_the_signal_reading(tmp_path, monkeypatch):
    from mishe_tauftauf import signal_store
    now = 1797744262.0
    monkeypatch.setattr(hv, "SITE", tmp_path)
    signal_store.register(tmp_path, "household-mouth", max_age=1200.0, subscribers=(), now=now)
    signal_store.observe(tmp_path, "household-mouth", "GREEN", now=now - 30, source="checks/household-mouth.py")
    assert hv.mouth_line(now) == "  MOUTH: GREEN — a line played on the speaker in the last 15 min"
    signal_store.observe(tmp_path, "household-mouth", "RED", now=now - 20, source="checks/household-mouth.py",
                         reason="the voice played only on the Note3 fallback (1 line(s))")
    line = hv.mouth_line(now)
    assert line == "  MOUTH: RED — the voice played only on the Note3 fallback (1 line(s))"


def test_mouth_line_unregistered_signal_reads_unknown(tmp_path, monkeypatch):
    now = 1797744262.0
    monkeypatch.setattr(hv, "SITE", tmp_path)
    assert hv.mouth_line(now).startswith("  MOUTH: UNKNOWN (household-mouth signal unreadable")


def test_rms_spark_is_on_a_fixed_scale_not_the_loudest_row():
    # A quiet window must read quiet: the old max-relative scaling drew a
    # full-height block for any window, however low its levels.
    def rank(value):
        return hv.SPARK.index(value)

    quiet = hv.rms_spark([200, 210, 217, 250])
    gate = hv.rms_spark([300])
    loud = hv.rms_spark([1200])
    assert max(rank(c) for c in quiet) < rank(gate) < rank(loud)
    # Equal levels draw equal heights in different windows (comparable windows).
    assert hv.rms_spark([500])[0] == hv.rms_spark([500, 900])[0]
    # One loud sample no longer flattens the rest of the window to a block.
    mixed = hv.rms_spark([250, 600, 250])
    assert rank(mixed[1]) > rank(mixed[0])
    assert hv.rms_spark([1e6]) == hv.SPARK[-1]  # the scale is capped, not stretched
    # An explicit top keeps the old relative shape for callers that pass one.
    assert hv.rms_spark([50, 100], top=100) == "▄█"
    assert hv.rms_spark([]) == ""


def test_phones_signal_lines_name_the_stale_phone_and_its_reason(tmp_path, monkeypatch):
    import json
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({
        "note3": {"status": "ok", "age_s": 30},
        "redmi10": {"status": "stale", "age_s": 212444.0,
                    "reason": "Redmi10 stream row 212444s old (reader requires <=120s)"}}))
    lines = hv.phones_signal_lines()
    assert len(lines) == 1
    assert lines[0].startswith("  signal   redmi10 stale: Redmi10 stream row 212444s old")
    assert "note3" not in "".join(lines)


def test_phones_signal_lines_all_ok_adds_nothing(tmp_path, monkeypatch):
    import json
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({"note3": {"status": "ok"}, "redmi10": {"status": "ok"}}))
    assert hv.phones_signal_lines() == []


def test_phones_signal_lines_fail_closed(tmp_path, monkeypatch):
    import json
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    assert hv.phones_signal_lines() == [
        "  signal   household-phones detail: UNKNOWN (no readable detail)"]
    detail.write_text("{broken")
    assert "UNKNOWN" in hv.phones_signal_lines()[0]
    detail.write_text(json.dumps({"note3": {"status": "ok"}}))
    assert hv.phones_signal_lines() == [
        "  signal   redmi10 UNKNOWN (no entry in detail)"]


def test_phones_signal_lines_name_a_silent_body_app_beside_ok_sampler(tmp_path, monkeypatch):
    import json
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    body_app = {"status": "silent", "reason": "Note3 body-app stream silent 43.5 days (light and RSSI)"}
    detail.write_text(json.dumps({"note3": {"status": "ok", "body_app": body_app},
                                  "redmi10": {"status": "ok"}}))
    lines = hv.phones_signal_lines()
    assert lines == ["  signal   note3 body app silent 43.5 days (light and RSSI)"]


def test_phones_signal_lines_live_body_app_adds_nothing(tmp_path, monkeypatch):
    import json
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({"note3": {"status": "ok", "body_app": {"status": "live"}},
                                  "redmi10": {"status": "ok"}}))
    assert hv.phones_signal_lines() == []


def test_phones_signal_lines_name_redmi_presence_gap_beside_ok(tmp_path, monkeypatch):
    import json
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    note = "Wi-Fi RSSI not current (link down): no presence sighting from this phone; lux and battery only"
    detail.write_text(json.dumps({"note3": {"status": "ok"},
                                  "redmi10": {"status": "ok", "note": note}}))
    assert hv.phones_signal_lines() == [
        "  signal   redmi10 ok, but " + note[:160]]


def test_phones_signal_lines_one_line_per_phone_so_pane_cut_keeps_both(tmp_path, monkeypatch):
    import json
    # Live shape: ok sampler + silent Note3 body app + ok-note + stale
    # redmi10. Two note3 fragments on one line; redmi10 keeps its own line,
    # so the pane-fit shrink (keep_head=1) cannot drop the second phone.
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({
        "note3": {"status": "ok", "note": "sampler fresh, sampler only",
                  "body_app": {"status": "silent",
                               "reason": "Note3 body-app stream silent 59.7 days (light and RSSI)"}},
        "redmi10": {"status": "stale",
                    "reason": "Redmi10 phone last sent a row at 19:37:52Z (74.3 h ago)"}}))
    lines = hv.phones_signal_lines()
    assert len(lines) == 2
    assert lines[0].startswith("  signal   note3 body app silent 59.7 days")
    assert "ok, but sampler fresh" in lines[0]
    assert lines[1].startswith("  signal   redmi10 stale: Redmi10 phone last sent")

def test_phones_signal_lines_do_not_repeat_the_body_app_reason_inside_the_ok_note(tmp_path, monkeypatch):
    import json
    # Live shape: note3_summary's ok-note embeds the body-app reason verbatim
    # ("sampler fresh, but <reason>; the raw light above comes from the sampler
    # only"). Joined after the body-app fragment, the repeat spent the 170-col
    # cap and truncated the sampler-only clause mid-word ("the raw ligh").
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    reason = "Note3 body-app stream silent 59.7 days (light and RSSI)"
    detail.write_text(json.dumps({
        "note3": {"status": "ok",
                  "note": f"sampler fresh, but {reason.split(' (')[0]}; "
                          "the raw light above comes from the sampler only",
                  "body_app": {"status": "silent", "reason": reason}},
        "redmi10": {"status": "stale",
                    "reason": "Redmi10 phone last sent a row at 19:37:52Z (74.4 h ago)"}}))
    lines = hv.phones_signal_lines()
    assert len(lines) == 2
    assert lines[0].count("body app silent") == 1
    assert "59.7 days" in lines[0]
    assert lines[0].endswith("the raw light above comes from the sampler only")
    assert len(lines[0]) <= hv.MAX_COLS
    assert lines[1].startswith("  signal   redmi10 stale:")

def test_phones_signal_lines_keep_actionable_bracket_hint_when_capped(tmp_path, monkeypatch):
    import json
    # Live shape: Note3 attached in MTP mode, no ADB interface. The reason
    # carries the only actionable step in a trailing bracket; cutting at the
    # 170-col cap used to drop that hint and keep only low-value adb noise.
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    reason = (
        "Note3 sampler row unknown: adb: adb rc=1: adb: device "
        "'4d00553d61ab90b7' not found [phone attached on USB in MTP mode only "
        "(04e8:6860), no ADB interface; enable USB debugging on the phone]"
    )
    detail.write_text(json.dumps({
        "note3": {"status": "unknown", "reason": reason,
                  "body_app": {"status": "silent",
                               "reason": "Note3 body-app stream silent 3.6 days (light and RSSI)"}},
        "redmi10": {"status": "stale", "reason": "old"},
    }))
    lines = hv.phones_signal_lines()
    assert len(lines) == 2
    assert len(lines[0]) <= hv.MAX_COLS
    assert "enable USB debugging on the phone]" in lines[0]
    assert lines[0].endswith("]")
    # The duration and the two separate paths (body app vs adb sampler) must
    # survive beside the hint, not be replaced by duplicate wording.
    assert "body app silent 3.6 days" in lines[0], lines[0]
    assert "sampler UNKNOWN: adb device not found" in lines[0], lines[0]
    assert lines[1].startswith("  signal   redmi10 stale:")


def _peer_latest(tmp_path, row):
    import json
    path = tmp_path / "latest.json"
    path.write_text(json.dumps({"observations": [row]}))
    return path


def test_phones_signal_lines_keep_peer_clause_in_the_row_cap(tmp_path, monkeypatch):
    import json
    # Live 2026-12-27: the stale reason alone is exactly 170 columns and the
    # tailnet peer-offline clause the map shows was cut off the right edge.
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({
        "note3": {"status": "ok"},
        "redmi10": {"status": "stale", "reason": (
            "Redmi10 phone last sent a row at Dec 21 23:35Z (136.7 h ago; "
            "row 5.7d old, reader requires <=2 min, stale beyond 15 min); "
            "on Wi-Fi 5 GHz -30 dBm")}}))
    monkeypatch.setattr(hv, "LATEST", _peer_latest(tmp_path, {
        "id": "sense.body.redmi10.peer-delivery", "state": "verified",
        "verdict": "peer-absent", "peer_online": False,
        "delivery_age_seconds": 491840.0}))
    lines = hv.phones_signal_lines()
    assert len(lines) == 1
    line = lines[0]
    assert len(line) <= hv.MAX_COLS
    assert line.endswith("; peer offline: off tailnet or unreachable")
    assert "Dec 21 23:35Z" in line and "on Wi-Fi 5 GHz -30 dBm" in line
    assert "(136.7 h ago)" in line, line
    assert line.count("(") == line.count(")")


def test_phones_signal_lines_keep_stale_duration_when_capped(tmp_path, monkeypatch):
    import json
    # Live 2027-01-02 11:06Z: the age "37.5 h ago" sat in the same parenthetical
    # as the reader's thresholds; the 170-column compaction used to drop the
    # whole parenthesis, leaving only "last sent a row at Dec 31 21:31Z" beside
    # the peer clause and hiding how long the outage had lasted.
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({
        "note3": {"status": "ok"},
        "redmi10": {"status": "stale", "reason": (
            "Redmi10 phone last sent a row at Dec 31 21:31Z (37.5 h ago; "
            "row 37 h old, reader requires <=2 min, stale beyond 15 min); "
            "on Wi-Fi 5 GHz -34 dBm")}}))
    monkeypatch.setattr(hv, "LATEST", _peer_latest(tmp_path, {
        "id": "sense.body.redmi10.peer-delivery", "state": "verified",
        "verdict": "peer-absent", "peer_online": False,
        "delivery_age_seconds": 135000.0}))
    lines = hv.phones_signal_lines()
    assert len(lines) == 1
    line = lines[0]
    assert len(line) <= hv.MAX_COLS
    assert "(37.5 h ago)" in line, line
    assert "reader requires" not in line and "stale beyond" not in line
    assert "on Wi-Fi 5 GHz -34 dBm" in line
    assert line.endswith("; peer offline: off tailnet or unreachable")
    assert line.count("(") == line.count(")")


def test_phones_signal_lines_peer_unknown_or_missing_adds_no_clause(tmp_path, monkeypatch):
    import json
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({
        "note3": {"status": "ok"},
        "redmi10": {"status": "stale",
                    "reason": "Redmi10 phone last sent a row at 19:37:52Z (74.3 h ago)"}}))
    for row in ({"id": "sense.body.redmi10.peer-delivery", "state": "unknown",
                 "verdict": "peer-absent", "delivery_age_seconds": 10.0},
                None):
        if row is None:
            monkeypatch.setattr(hv, "LATEST", tmp_path / "missing.json")
        else:
            monkeypatch.setattr(hv, "LATEST", _peer_latest(tmp_path, row))
        line = hv.phones_signal_lines()[0]
        assert "peer" not in line
        assert line.startswith("  signal   redmi10 stale:") and len(line) <= hv.MAX_COLS


def test_phones_signal_lines_peer_present_not_sending_names_both_causes(tmp_path, monkeypatch):
    import json
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({
        "note3": {"status": "ok"},
        "redmi10": {"status": "stale", "reason": "Redmi10 phone last sent a row 3 h ago"}}))
    monkeypatch.setattr(hv, "LATEST", _peer_latest(tmp_path, {
        "id": "sense.body.redmi10.peer-delivery", "state": "verified",
        "verdict": "present-not-sending", "peer_online": True,
        "delivery_age_seconds": 10800.0}))
    line = hv.phones_signal_lines()[0]
    assert len(line) <= hv.MAX_COLS
    assert "peer online" in line and "present but not sending" in line
    assert "broken path and silent app both fit" in line



def test_note3_line_names_silent_body_app_beside_fresh_sampler(tmp_path, monkeypatch):
    import json
    now = 1795994000.0
    household = tmp_path / "spatial" / "work" / "household"
    household.mkdir(parents=True)
    (household / "note3_samples_run1.jsonl").write_text(
        json.dumps({"wall_ts": now - 44, "battery": {"level_pct": 100}}) + "\n")
    monkeypatch.setattr(hv, "SITE", tmp_path)
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    reason = "Note3 body-app stream silent 46.7 days (light and RSSI)"
    detail.write_text(json.dumps({"note3": {"status": "ok", "body_app": {
        "status": "silent", "reason": reason}}}))

    line = hv.note3_lines(now)[0]
    assert line == "  NOTE3 sampler: last raw sample 44s ago; body app silent: " + reason
    assert "sensor feed" not in line

    # a live body-app receipt adds no silence claim
    detail.write_text(json.dumps({"note3": {"status": "ok", "body_app": {"status": "live"}}}))
    assert hv.note3_lines(now) == ["  NOTE3 sampler: last raw sample 44s ago"]

def test_note3_line_names_failed_adb_row_unknown_not_a_raw_sample(tmp_path, monkeypatch):
    # 2026-12-26 live: the newest sampler row was a fresh adb-failure row
    # (status unknown, no sensor values) and the pane said "last raw sample
    # 40s ago", reading as a working sampler beside the silent body app (the
    # map fixed the same wording on 2026-12-22).
    import json
    now = 1795994000.0
    household = tmp_path / "spatial" / "work" / "household"
    household.mkdir(parents=True)
    samples = household / "note3_samples_run_unit.jsonl"
    samples.write_text(json.dumps({
        "wall_ts": now - 40, "status": "unknown",
        "reason": "adb: adb rc=1: adb: device 'abc' not found"}) + "\n")
    monkeypatch.setattr(hv, "SITE", tmp_path)
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    detail.write_text(json.dumps({"note3": {"status": "unknown", "body_app": {
        "status": "silent",
        "reason": "Note3 body-app stream silent 4.3 days (light and RSSI)"}}}))
    line = hv.note3_lines(now)[0]
    assert line == ("  NOTE3 sampler: UNKNOWN (attempt 40s ago: "
                    "adb: adb rc=1: adb: device 'abc' not found)"
                    "; body app silent: Note3 body-app stream silent 4.3 days (light and RSSI)")
    assert "last raw sample" not in line

    samples.write_text(json.dumps({
        "wall_ts": now - 600, "status": "unknown", "reason": "adb rc=1"}) + "\n")
    line = hv.note3_lines(now)[0]
    assert "attempt 600s ago" in line and line.endswith("  STALE (UNKNOWN)")

def test_note3_line_shows_wifi_rssi_only_when_the_link_is_ok(tmp_path, monkeypatch):
    # 2026-12-10: the sampler reads the Wi-Fi link; a no-link row must not print a number.
    import json
    now = 1795994000.0
    household = tmp_path / "spatial" / "work" / "household"
    household.mkdir(parents=True)
    samples = household / "note3_samples_run1.jsonl"
    monkeypatch.setattr(hv, "SITE", tmp_path)
    detail = tmp_path / "household-phones.detail"
    detail.write_text(json.dumps({"note3": {"status": "ok", "body_app": {"status": "live"}}}))
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)
    samples.write_text(json.dumps({"wall_ts": now - 44,
                                   "wifi": {"status": "ok", "rssi_dbm": -14}}) + "\n")
    assert hv.note3_lines(now) == ["  NOTE3 sampler: last raw sample 44s ago; wifi -14 dBm to its access point"]
    samples.write_text(json.dumps({"wall_ts": now - 44,
                                   "wifi": {"status": "no-link", "rssi_dbm": None}}) + "\n")
    assert hv.note3_lines(now) == ["  NOTE3 sampler: last raw sample 44s ago"]


def test_note3_line_fails_closed_when_body_app_detail_is_unreadable(tmp_path, monkeypatch):
    import json
    now = 1795994000.0
    household = tmp_path / "spatial" / "work" / "household"
    household.mkdir(parents=True)
    (household / "note3_samples_run1.jsonl").write_text(
        json.dumps({"wall_ts": now - 44}) + "\n")
    monkeypatch.setattr(hv, "SITE", tmp_path)
    detail = tmp_path / "household-phones.detail"
    monkeypatch.setattr(hv, "PHONES_DETAIL", detail)

    for body in (None, "{not json", json.dumps({"redmi10": {"status": "stale"}})):
        if body is None:
            detail.unlink(missing_ok=True)
        else:
            detail.write_text(body)
        line = hv.note3_lines(now)[0]
        assert line == ("  NOTE3 sampler: last raw sample 44s ago"
                        "; body app validity UNKNOWN (detail unreadable)")
        assert "sensor feed" not in line


def test_phone_body_coverage_line_names_joint_blackout_and_base_rate():
    now = 1796000000.0
    detail = {"note3": {"status": "ok", "body_app": {"status": "silent"}},
              "redmi10": {"status": "stale"}}
    rows = [{"t": now - 100000, "redmi10": {"status": "ok"}},  # outside 24h
            {"t": now - 80000, "redmi10": {"status": "ok"}},
            {"t": now - 70000, "redmi10": {"status": "stale"}},
            {"t": now - 60000, "redmi10": {"status": "ok"}}]
    assert hv.phone_body_coverage_line(now, detail, rows) == (
        "  phone bodies: 0 of 2 current (note3 body app silent, redmi10 stale) — "
        "redmi10 fresh in 66% of 3 samples in 24h")


def test_phone_body_coverage_line_counts_only_body_app_as_note3_current():
    now = 1796000000.0
    rows = [{"t": now - 100, "redmi10": {"status": "ok"}}]
    live = {"note3": {"status": "ok", "body_app": {"status": "live"}},
            "redmi10": {"status": "ok"}}
    assert "2 of 2 current" in hv.phone_body_coverage_line(now, live, rows)
    sampler_only = {"note3": {"status": "ok", "body_app": {"status": "silent"}},
                    "redmi10": {"status": "ok"}}
    assert "1 of 2 current (note3 body app silent, redmi10 ok)" in (
        hv.phone_body_coverage_line(now, sampler_only, rows))


def test_phone_body_coverage_line_fails_closed(tmp_path, monkeypatch):
    import json
    now = 1796000000.0
    detail = {"note3": {"body_app": {"status": "silent"}}, "redmi10": {"status": "stale"}}
    path = tmp_path / "detail.json"
    monkeypatch.setattr(hv, "PHONES_DETAIL", path)
    assert hv.phone_body_coverage_line(now) == (
        "  phone bodies: UNKNOWN (no readable phone detail)")
    path.write_text("{broken")
    assert hv.phone_body_coverage_line(now) == (
        "  phone bodies: UNKNOWN (malformed phone detail)")
    path.write_text(json.dumps({"note3": {"status": "ok"}, "redmi10": {"status": "stale"}}))
    assert hv.phone_body_coverage_line(now) == (
        "  phone bodies: UNKNOWN (missing body detail)")
    assert hv.phone_body_coverage_line(now, detail, []) == (
        "  phone bodies: UNKNOWN (no collector rows)")
    assert hv.phone_body_coverage_line(now, detail, [
        {"t": now - 100000, "redmi10": {"status": "ok"}}]) == (
        "  phone bodies: UNKNOWN (no collector rows in 24h)")
    # a malformed redmi10 entry is one non-fresh sample, never a crash or a zero denominator
    line = hv.phone_body_coverage_line(now, detail, [
        {"t": now - 10, "redmi10": 7}, {"t": now - 20, "redmi10": {"status": "ok"}}])
    assert "fresh in 50% of 2 samples in 24h" in line


def test_phone_body_coverage_line_names_longest_nonok_span_in_7d():
    now = 1796000000.0
    detail = {"note3": {"status": "ok", "body_app": {"status": "silent"}},
              "redmi10": {"status": "ok"}}
    rows = [
        {"t": now - 8 * 86400, "redmi10": {"status": "stale"}},  # outside 7d window
        {"t": now - 3 * 86400, "redmi10": {"status": "stale"}},
        {"t": now - 3 * 86400 + 37 * 3600, "redmi10": {"status": "stale"}},
        {"t": now - 100, "redmi10": {"status": "ok"}},
    ]
    line = hv.phone_body_coverage_line(now, detail, rows)
    # The longest run starts at the 7d window edge: first-to-last is a lower
    # bound and its onset predates the window, so both facts are named.
    assert "longest non-ok span at least 37.0 h in 7d" in line
    assert "begins at the 7d window edge, onset not shown" in line
    assert "fresh in 100% of 1 samples in 24h" in line
    # An interior run (an ok row precedes it in the window) keeps the plain
    # lower-bound wording and no edge clause.
    interior = [
        {"t": now - 4 * 86400, "redmi10": {"status": "ok"}},
        {"t": now - 3 * 86400, "redmi10": {"status": "stale"}},
        {"t": now - 3 * 86400 + 37 * 3600, "redmi10": {"status": "stale"}},
        {"t": now - 100, "redmi10": {"status": "ok"}},
    ]
    line = hv.phone_body_coverage_line(now, detail, interior)
    assert "longest non-ok span at least 37.0 h in 7d" in line
    assert "begins at the 7d window edge" not in line


def test_phone_body_coverage_line_omits_span_when_all_ok_or_window_empty():
    now = 1796000000.0
    detail = {"note3": {"status": "ok", "body_app": {"status": "live"}},
              "redmi10": {"status": "ok"}}
    ok_rows = [{"t": now - 100, "redmi10": {"status": "ok"}}]
    assert "longest non-ok span" not in hv.phone_body_coverage_line(now, detail, ok_rows)
    # all non-ok rows older than 7d: the span window is empty, so no span is named
    old_stale = [{"t": now - 8 * 86400, "redmi10": {"status": "stale"}},
                 {"t": now - 100, "redmi10": {"status": "ok"}}]
    line = hv.phone_body_coverage_line(now, detail, old_stale)
    assert "longest non-ok span" not in line
def test_redmi10_clock_line_names_offset_and_drift():
    now = 1796002000.0
    rows = [
        {"t": now - 18000, "redmi10": {"phone_stamp_lag_s": 145.2}},
        {"t": now - 60, "redmi10": {"phone_stamp_lag_s": 159.5}},
    ]
    assert hv.redmi10_clock_line(now, rows) == (
        "  redmi10  clock: 160s behind host (drift +14s over 5.0h; "
        "correction fails closed above 600s)")


def test_redmi10_clock_line_fails_closed_on_bad_or_old_lags():
    now = 1796002000.0
    assert "UNKNOWN" in hv.redmi10_clock_line(now, [])
    assert "UNKNOWN" in hv.redmi10_clock_line(now, [
        {"t": now - 10, "redmi10": {"phone_stamp_lag_s": 145}}])
    assert "UNKNOWN" in hv.redmi10_clock_line(now, [
        {"t": now - 100000, "redmi10": {"phone_stamp_lag_s": 145}},
        {"t": now - 10, "redmi10": {"phone_stamp_lag_s": 150}}])
    assert "UNKNOWN" in hv.redmi10_clock_line(now, [
        {"t": now - 10, "redmi10": {"phone_stamp_lag_s": 601}},
        {"t": now - 20, "redmi10": {"phone_stamp_lag_s": 150}}])
    assert "UNKNOWN" in hv.redmi10_clock_line(now, [
        {"t": now - 10, "redmi10": 7},
        {"t": now - 20, "redmi10": {"phone_stamp_lag_s": "150"}}])


def test_text_around_us_tail_reads_the_private_day_read_only(tmp_path, monkeypatch):
    import json as _json
    from mishe_tauftauf import text_around_us as tau
    now = 1_796_864_000.0
    day = tau.day_of(now)
    rows = [{"epoch": now - 60 + i, "t": "00:%02d:00" % i, "text": "line %d" % i} for i in range(35)]
    p = tau._day_path(tmp_path, day)
    p.parent.mkdir(parents=True)
    p.write_text("\n".join(_json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    before = (p.read_text(), p.stat().st_mtime_ns)
    monkeypatch.setattr(hv, "SITE", tmp_path)
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "missing-heartbeat.json")
    lines = hv.text_around_us_lines(now, 60)
    assert lines[0].strip().startswith("LISTENER: UNKNOWN")
    assert any("today: 35 lines kept (tail 30)" in l for l in lines)
    assert any("line 34" in l for l in lines) and not any("line 4 " in l or l.endswith("line 4") for l in lines)
    assert (p.read_text(), p.stat().st_mtime_ns) == before
    assert not list(tmp_path.glob("private/text-around-us/*.tmp"))


def test_text_around_us_says_no_transcript_yet_never_blank(tmp_path, monkeypatch):
    now = 1_796_864_000.0
    monkeypatch.setattr(hv, "SITE", tmp_path)
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "missing-heartbeat.json")
    lines = hv.text_around_us_lines(now, 60)
    assert any("no transcript yet" in l for l in lines)
    # an empty day file is the same honest state, not an empty section
    from mishe_tauftauf import text_around_us as tau
    p = tau._day_path(tmp_path, tau.day_of(now))
    p.parent.mkdir(parents=True)
    p.write_text("")
    assert any("no transcript yet" in l for l in hv.text_around_us_lines(now, 60))


def test_text_around_us_unreadable_file_is_unknown(tmp_path, monkeypatch):
    import json as _json
    from mishe_tauftauf import text_around_us as tau
    now = 1_796_864_000.0
    p = tau._day_path(tmp_path, tau.day_of(now))
    p.parent.mkdir(parents=True)
    p.write_text(_json.dumps({"epoch": now, "t": "00:00:00", "text": "ok"}) + "\ngarbage\n")
    monkeypatch.setattr(hv, "SITE", tmp_path)
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "missing-heartbeat.json")
    assert any("transcript UNKNOWN (unreadable: JSONDecodeError)" in l for l in hv.text_around_us_lines(now, 60))


def test_wrap_text_keeps_words_whole_and_long_words():
    assert hv.wrap_text("aa bb cc dd", 5) == ["aa bb", "cc dd"]
    assert hv.wrap_text("abcdefghij", 4) == ["abcdefghij"]
    assert hv.wrap_text("", 10) == [""]


def test_draw_shows_the_text_around_us_section(tmp_path, monkeypatch, capsys):
    import json as _json
    from mishe_tauftauf import text_around_us as tau
    now = time.time()
    p = tau._day_path(tmp_path, tau.day_of(now))
    p.parent.mkdir(parents=True)
    p.write_text(_json.dumps({"epoch": now, "t": "00:00:00", "text": "Привет дом"}, ensure_ascii=False) + "\n")
    monkeypatch.setattr(hv, "SITE", tmp_path)
    monkeypatch.setattr(hv, "LOG", tmp_path / "signatures.jsonl")
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "missing-heartbeat.json")
    monkeypatch.setattr(hv, "CAMERAS", {})
    monkeypatch.setattr(sys, "argv", ["household_view.py", "--once"])
    hv.main()
    out = capsys.readouterr().out
    assert "TEXT AROUND US" in out
    assert "00:00:00Z  Привет дом" in out


def test_text_around_us_unknown_line_names_the_digest_signal(tmp_path, monkeypatch):
    now = 1_796_864_000.0
    monkeypatch.setattr(hv, "SITE", tmp_path)
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "missing-heartbeat.json")
    lines = hv.text_around_us_lines(now, 60)
    assert any("DIGEST: UNKNOWN" in l and "text-around-us-delivery" in l for l in lines)

def test_digest_line_sub_minute_age_says_seconds_not_zero_min(tmp_path, monkeypatch):
    import json
    now = 1_796_864_000.0
    sig = tmp_path / "signals"
    sig.mkdir(parents=True)
    (sig / "text-around-us-delivery.json").write_text(json.dumps(
        {"state": "OK", "value": "delivered", "observed_at": now - 20}))
    monkeypatch.setattr(hv, "SITE", tmp_path)
    assert hv.digest_line(now) == "  DIGEST: delivered (delivered, 20 s ago)"


def test_draw_fits_the_pane_without_dropping_the_tail(tmp_path, monkeypatch):
    import json as _json
    from mishe_tauftauf import text_around_us as tau
    now = time.time()
    rows = [{"epoch": now - 3600 + i, "t": "00:%02d:00" % (i % 60),
             "text": "transcript line %d with several words to wrap around" % i}
            for i in range(40)]
    p = tau._day_path(tmp_path, tau.day_of(now))
    p.parent.mkdir(parents=True)
    p.write_text("\n".join(_json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    monkeypatch.setattr(hv, "SITE", tmp_path)
    monkeypatch.setattr(hv, "CAMERAS", {})
    monkeypatch.setattr(hv, "AUDIO_STATUS", tmp_path / "missing-heartbeat.json")
    out = hv.draw(max_rows=hv.MAX_ROWS)
    lines = out.splitlines()
    assert len(lines) <= hv.MAX_ROWS, lines
    assert all(len(l) <= hv.MAX_COLS for l in lines), [len(l) for l in lines]
    assert any("PATTERNS:" in l for l in lines), lines
    assert any("WHERE IS ILYA:" in l for l in lines), lines
    assert "MISHE SENSES" in lines[0], lines
    # A cut must be named, never silent: transcript omission or backstop cut line.
    assert any("cut to fit the pane" in l or "not shown to fit the pane" in l for l in lines), lines


def test_fit_keeps_the_first_signal_validity_reading_above_its_omission():
    lines = [
        "SIGNAL VALIDITY (one verdict is a reading, not a stable state)",
        "  budget-claude: 3 verdict flips in 7d, GREEN in 50% of 4 verdicts",
        "  budget-claude 7d: 40% used, forecast reaches reset with 10h spare (burn 1.00%/h)",
        "  budget-codex 7d forecast: UNKNOWN (no fresh 7d budget row)",
        "",
        "",
        "SOUND, VOICE, SENSOR FEEDS",
        "  LISTENER: LISTENING",
        "TEXT AROUND US (host screen only; read-only tail of today's private transcript)",
        "  tail",
        "DAYLIGHT, RHYTHM (camera source; all retained days; not validated)",
        "WHERE IS ILYA: UNKNOWN. Not validated against labels yet.",
    ]
    out = hv._fit_lines(lines, 10)
    assert len(out) <= 10, out
    assert out[0].startswith("SIGNAL VALIDITY"), out
    # The section is never a header over an omission note alone: its flip
    # reading survives, and the cut names the content lines actually dropped
    # (the two forecast lines; the two blank separator rows are not "lines cut").
    assert "verdict flips" in out[1], out
    assert "2 more signal-validity line(s) cut to fit the pane" in out[2], out
    assert "budget-codex" not in "\n".join(out), out
    assert "WHERE IS ILYA" in out[-1], out


def test_fit_keeps_the_map_evidence_line_when_the_closing_tail_is_trimmed():
    # The live closing tail is DAYLIGHT..PATTERNS; at 41 rows the backstop drops
    # tail rows to fit. MAP EVIDENCE sits between the protected WHERE IS and
    # PATTERNS and was the only unprotected closing row, so it vanished silently.
    lines = [
        "SIGNAL VALIDITY (one verdict is a reading, not a stable state)",
        "  budget-claude: 3 verdict flips in 7d, GREEN in 50% of 4 verdicts",
        "",
        "SOUND, VOICE, SENSOR FEEDS",
        "  LISTENER: LISTENING",
        "TEXT AROUND US (host screen only; read-only tail of today's private transcript)",
        "  tail",
        "DAYLIGHT, RHYTHM (camera source; all retained days; not validated)",
        "  camera: no usable frame for 31 h in at least one room — today's frames are "
        "missing; hourly curve is retained history, not today",
        "           hours 00Z..23Z",
        "  RHYTHM (provisional): lights out 02:44Z on 2026-11-10",
        "WHERE IS ILYA: UNKNOWN. Not validated against labels yet.",
        "  MAP EVIDENCE: RSSI room test 0/3 correct vs 33% by always guessing — "
        "room placement is no better than a guess",
        "PATTERNS: fresh, 2 scored; 1 rejected; (H2-living-evening-peak).  BRUNO: no observation yet.",
    ]
    out = hv._fit_lines(lines, 10)
    assert len(out) <= 10, out
    joined = "\n".join(out)
    assert "MAP EVIDENCE: RSSI room test 0/3 correct" in joined, joined
    assert "WHERE IS ILYA" in joined and "PATTERNS:" in joined, joined


def test_fit_keeps_the_transcript_header_note_and_newest_line_above_older_head():
    # 2026-12-23: live head rows grew enough that the closing fallback trimmed
    # the trimmable head from its end, dropping the transcript's newest line
    # (and then its header) that the shrink passes had preserved.
    lines = ([f"  older head row {i}" for i in range(30)]
             + ["TEXT AROUND US (host screen only; read-only tail of today's private transcript)",
                "  ... 3 more transcript line(s) cut to fit the pane",
                "  00:00:00Z  Привет дом",
                "",
                "DAYLIGHT, RHYTHM (camera source; all retained days; not validated)",
                "  camera: no ok frame on record (curve is UNKNOWN, not dark)",
                "WHERE IS ILYA: UNKNOWN. Not validated against labels yet.",
                "PATTERNS: fresh, 2 scored; 1 rejected; (H2-living-evening-peak)."])
    out = hv._fit_lines(lines, 12)
    assert len(out) <= 12, out
    joined = "\n".join(out)
    assert "TEXT AROUND US" in joined, joined
    assert "00:00:00Z  Привет дом" in joined, joined
    assert "WHERE IS ILYA" in joined and "PATTERNS:" in joined, joined


def test_fit_keeps_the_sound_and_signal_validity_core_above_phone_detail():
    # 2026-12-25 live 41-row frame: the fallback cut the end of head row by row
    # and deleted the whole SOUND, VOICE, SENSOR FEEDS block (LISTENER, MOUTH)
    # and SIGNAL VALIDITY while keeping phone detail rows above them.
    lines = (
        ["MISHE SENSES 00:00:00Z header", ""]
        + [f"box row {i}" for i in range(17)]
        + ["", "PHONES", "  signal   note3 body app silent",
           "  signal   redmi10 stale", "  phone bodies: 0 of 2 current"]
        + [f"  note3/redmi10 detail {i}" for i in range(10)]
        + ["SIGNAL VALIDITY (one verdict is a reading, not a stable state)",
           "  budget-claude: 34 verdict flips in 7d, GREEN in 40% of 35 verdicts",
           "  ... 4 more signal-validity line(s) cut to fit the pane",
           "SOUND, VOICE, SENSOR FEEDS",
           "  LISTENER: LISTENING, coverage GREEN; text in 0 of 347 gate-passed segments "
           "(0%); text in 0 of 49 loud (RMS>=800) segments (heartbeat 16s old); unheard 183 min of the",
           "    last 24 h",
           "  livingroom / plughw:CARD=Camera,DEV=0  rms 500  NO_SPEECH  3s ago",
           "    level ▂▂▂▂▂▂",
           "  heard in the last 10 min (every gate-passed segment is transcribed):",
           "  ... 1 more sound-detail line(s) cut to fit the pane",
           "  MOUTH: RED — the newest line did not play (ack-failed on note3)",
           "  VOICE clone: OK", "  NOTE3 sampler: last raw sample 53s ago",
           "TEXT AROUND US (host screen only; read-only tail of today's private transcript)",
           "  ... 4 more transcript line(s) cut to fit the pane",
           "  ... 28 more transcript line(s) not shown to fit the pane; today: 69 lines kept",
           "",
           "DAYLIGHT, RHYTHM (camera source; all retained days; not validated)",
           "  DAYLIGHT bedroom  ▃▃▃", "  DAYLIGHT living room  ▁▁▁",
           "           hours 00Z..23Z, lamp steps removed, scale 0-255 luma",
           "           camera: no usable frame for 12 h in at least one room",
           "  RHYTHM (provisional): lights out 17:20Z on 2026-12-24 (last night)",
           "",
           "WHERE IS ILYA: UNKNOWN. Room placement is no better than a guess.",
           "  MAP EVIDENCE: RSSI room test 0/3 correct vs 33% by always guessing",
           "  hint only: most recent motion in the bedroom camera",
           "PATTERNS: fresh, 2 scored; 1 rejected; (H2-living-evening-peak)."])
    out = hv._fit_lines(lines, 41)
    assert len(out) <= 41, out
    joined = "\n".join(out)
    assert "SIGNAL VALIDITY" in joined, joined
    assert "budget-claude: 34 verdict flips" in joined, joined
    assert "SOUND, VOICE, SENSOR FEEDS" in joined, joined
    assert "LISTENER: LISTENING" in joined, joined
    assert "MOUTH: RED" in joined, joined
    assert "WHERE IS ILYA" in joined and "PATTERNS:" in joined, joined


def test_fit_keeps_the_signal_validity_omission_note_above_the_head_trim():
    # 2027-01-01 live 41-row pane: the shrink cut the two 7d forecast lines and
    # wrote "2 more signal-validity line(s) cut to fit the pane", then the head
    # fallback dropped that note too because it was not in _head_core, so the
    # section read as header + verdict alone with no sign of a cut.
    lines = (
        ["MISHE SENSES 00:00:00Z header", ""]
        + [f"box row {i}" for i in range(17)]
        + ["", "PHONES", "  signal   note3 body app silent",
           "  signal   redmi10 stale", "  phone bodies: 0 of 2 current"]
        + [f"  note3/redmi10 detail {i}" for i in range(10)]
        + ["SIGNAL VALIDITY (one verdict is a reading, not a stable state)",
           "  budget-claude: 34 verdict flips in 7d, GREEN in 40% of 35 verdicts",
           "  budget-claude 7d: 40% used, forecast reaches reset with 10h spare",
           "  budget-codex 7d forecast: UNKNOWN (no fresh 7d budget row)",
           "SOUND, VOICE, SENSOR FEEDS",
           "  LISTENER: LISTENING, coverage GREEN",
           "  MOUTH: RED",
           "TEXT AROUND US (host screen only; read-only tail of today's private transcript)",
           "  tail",
           "DAYLIGHT, RHYTHM (camera source; all retained days; not validated)",
           "WHERE IS ILYA: UNKNOWN. Not validated against labels yet.",
           "  MAP EVIDENCE: RSSI room test 0/3 correct",
           "PATTERNS: fresh, 2 scored"])
    out = hv._fit_lines(lines, 41)
    assert len(out) <= 41, out
    joined = "\n".join(out)
    assert "budget-claude 7d" not in joined, joined
    assert "2 more signal-validity line(s) cut to fit the pane" in joined, joined
    assert "SIGNAL VALIDITY" in joined and "SOUND, VOICE, SENSOR FEEDS" in joined, joined


def test_fit_no_transcript_keeps_digest_and_names_header_cut():
    # 2026-12-31 live 41-row pane: with no transcript yet, the deeper shrink
    # dropped the section's LISTENER and DIGEST header rows and labelled them
    # "2 more transcript line(s) cut to fit the pane" right above
    # "no transcript yet", hiding the digest delivery line.
    lines = (
        ["MISHE SENSES 00:00:00Z header", ""]
        + [f"box row {i}" for i in range(10)]
        + ["PHONES", "  signal   note3 body app silent", "  signal   redmi10 stale",
           "  phone bodies: 0 of 2 current", "  note3    UNKNOWN (sampler row 56s old)",
           "  redmi10  last known battery=80% charging=no", "",
           "SIGNAL VALIDITY (one verdict is a reading, not a stable state)",
           "  budget-claude: 6 verdict flips in 7d, GREEN in 37% of 8 verdicts",
           "  budget-claude 7d forecast: UNKNOWN (no fresh 7d budget row)",
           "  budget-codex 7d forecast: UNKNOWN (no fresh 7d budget row)",
           "SOUND, VOICE, SENSOR FEEDS",
           "  LISTENER: LISTENING, coverage GREEN",
           "  MOUTH: UNKNOWN — quiet room, nothing to judge, not a fault",
           "TEXT AROUND US (host screen only; read-only tail of today's private transcript)",
           "  LISTENER: LISTENING, coverage GREEN",
           "  DIGEST: delivered (delivered, 91 min ago)",
           "  no transcript yet",
           "",
           "DAYLIGHT, RHYTHM (camera source; all retained days; not validated)",
           "  DAYLIGHT bedroom  ▃▃▃",
           "  DAYLIGHT living room  ▁▁▁",
           "WHERE IS ILYA: UNKNOWN. Room placement is no better than a guess.",
           "  MAP EVIDENCE: RSSI room test 0/3 correct vs 33% by always guessing",
           "PATTERNS: stale (pattern scores older than 48 h)  BRUNO: UNKNOWN."]
    )
    out = hv._fit_lines(lines, 24)
    assert len(out) <= 24, out
    joined = "\n".join(out)
    assert "no transcript yet" in joined, joined
    assert "DIGEST: delivered (delivered, 91 min ago)" in joined, joined
    assert "transcript line(s) cut" not in joined, joined
    assert "1 more transcript header line(s) cut to fit the pane" in joined, joined
    assert "WHERE IS ILYA" in joined and "PATTERNS:" in joined, joined


def test_fit_keeps_the_daylight_curves_the_legend_and_outage_note_describe():
    # 2026-12-25 live 41-row frame: the closing fallback dropped both DAYLIGHT
    # curve rows (unprotected) while keeping the "hours 00Z..23Z" legend and
    # "camera: no usable frame for 16 h ... hourly curve is retained history, not today", so the
    # pane pointed at a curve it did not show. It also dropped the wrapped
    # RHYTHM continuations silently, leaving the first row ending mid-sentence
    # ("longest quiet block 00:48Z on 2026-11-18") as if complete.
    lines = (
        ["MISHE SENSES 00:00:00Z header", ""]
        + [f"box row {i}" for i in range(16)]
        + ["", "PHONES", "  signal   note3 body app silent",
           "  signal   redmi10 stale", "  phone bodies: 0 of 2 current"]
        + ["SIGNAL VALIDITY (one verdict is a reading, not a stable state)",
           "  budget-claude: 32 verdict flips in 7d, GREEN in 39% of 33 verdicts",
           "SOUND, VOICE, SENSOR FEEDS",
           "  LISTENER: LISTENING, coverage GREEN",
           "    (heartbeat 1s old); unheard 183 min of the last 24 h",
           "  MOUTH: RED — the newest line did not play (spoken-failed on note3)",
           "TEXT AROUND US (host screen only; read-only tail of today's private transcript)",
           "  ... 4 more transcript line(s) cut to fit the pane",
           "  11:06:48Z  симой",
           "  ... 29 more transcript line(s) not shown to fit the pane; today: 140 lines kept "
           "(newest fitting above)",
           "DAYLIGHT, RHYTHM (camera source; all retained days; not validated)",
           "  DAYLIGHT bedroom      ▃▃▃▃▃▃▃▃▃  last hour 23:00Z luma 75.1",
           "  DAYLIGHT living room  ▁▁▁▁▁▁▂▂▂  last hour 23:00Z luma 28.3",
           "           hours 00Z..23Z, lamp steps removed, scale 0-255 luma; an hour is the "
           "median of all retained days, not today",
           "           camera: no usable frame for 16 h in at least one room — today's frames are "
           "missing; hourly curve is retained history, not today",
           "  RHYTHM (provisional): lights out 17:20Z on 2026-12-24 (last night); "
           "first living-room activity after that 17:48Z; longest quiet block 00:48Z on "
           "2026-11-18 to 05:53Z on 2026-11-18 (305 min; 37d ago). UNKNOWN, "
           "no usable frame: bedroom 243 UNKNOWN gap(s). Not checked against the household yet.",
           "  SOUND by UTC hour, living room (median rms of all segments): ▄▆▄▄▄▅▄████▄▃▃  days",
           "WHERE IS ILYA: UNKNOWN. Room placement is no better than a guess.",
           "  MAP EVIDENCE: RSSI room test 0/3 correct vs 33% by always guessing",
           "PATTERNS: fresh, 2 scored; 1 rejected; (H2-living-evening-peak)."]
    )
    out = hv._fit_lines(lines, 41)
    assert len(out) <= 41, out
    joined = "\n".join(out)
    assert "DAYLIGHT bedroom" in joined, joined
    assert "DAYLIGHT living room" in joined, joined
    assert "today's frames are missing" in joined, joined
    rhythm = next(r for r in out if r.startswith("  RHYTHM"))
    assert rhythm.endswith(" …"), rhythm
    assert len(rhythm) <= hv.MAX_COLS, rhythm
    assert "WHERE IS ILYA" in joined and "MAP EVIDENCE" in joined and "PATTERNS:" in joined, joined


def test_fit_keeps_the_wrapped_tail_of_a_kept_row_instead_of_cutting_it():
    # 2026-12-31 live 41-row pane: the closing fallback dropped individual rows
    # and silently cut the wrapped continuation row off protected lines, so the
    # pane read "phone bodies ... (begins at" and "BRUNO ... too old to" as if
    # complete. A kept row's continuation rows must survive with it.
    bodies = ("  phone bodies: 1 of 2 current (note3 body app live, redmi10 stale) — "
              "redmi10 fresh in 37% of 289 samples in 24h; longest non-ok span at least "
              "159.1 h in 7d (begins at the 7d window edge, onset not shown)")
    patterns = ("PATTERNS: fresh, 1 of 5 scored; 1 rejected (H2-living-evening-peak hit 3/50); "
                "4 UNKNOWN (no verdict yet)  BRUNO: UNKNOWN; last label 50.6 d old (bedroom), "
                "too old to place him.")
    assert len(bodies) > hv.MAX_COLS and len(patterns) > hv.MAX_COLS
    lines = (
        ["MISHE SENSES 00:00:00Z header", ""]
        + [f"box row {i}" for i in range(17)]
        + ["", "PHONES", "  signal   redmi10 stale", bodies]
        + [f"  note3/redmi10 detail {i}" for i in range(8)]
        + ["SIGNAL VALIDITY (one verdict is a reading, not a stable state)",
           "  budget-claude: 9 verdict flips in 7d, GREEN in 45% of 11 verdicts",
           "SOUND, VOICE, SENSOR FEEDS",
           "  LISTENER: LISTENING, coverage GREEN",
           "  MOUTH: UNKNOWN — quiet room, nothing to judge, not a fault",
           "TEXT AROUND US (host screen only; read-only tail of today's private transcript)",
           "  no transcript yet",
           "",
           "DAYLIGHT, RHYTHM (camera source; all retained days; not validated)",
           "  DAYLIGHT bedroom      ▃▃▃",
           "  DAYLIGHT living room  ▁▁▁",
           "           hours 00Z..23Z, lamp steps removed, scale 0-255 luma",
           "  RHYTHM (provisional): lights out 18:50Z on 2026-12-31 (last night); "
           "first living-room activity after that 19:24Z; longest quiet block 00:48Z on "
           "2026-11-18 to 05:53Z on 2026-11-18 (305 min; 37d ago). UNKNOWN.",
           "WHERE IS ILYA: UNKNOWN. Room placement is no better than a guess (MAP EVIDENCE below).",
           "  MAP EVIDENCE: RSSI room test 0/3 correct vs 33% by always guessing",
           patterns])
    out = hv._fit_lines(lines, 41)
    assert len(out) <= 41, out
    norm = " ".join("\n".join(out).split())
    assert "onset not shown)" in norm, norm
    assert "too old to place him." in norm, norm


def test_coverage_line_counts_only_the_trailing_day():
    now = 1_800_000_000.0
    cam = {"rows": [
        {"status": "ok", "captured_at_epoch_s": now - 3 * 86400},   # outside the window
        {"status": "ok", "captured_at_epoch_s": now - 3600},
        {"status": "unavailable", "captured_at_epoch_s": now - 1800},
        {"status": "unavailable", "captured_at_epoch_s": now - 900},
        {"status": "ok", "captured_at_epoch_s": now - 60},
    ]}
    assert hv.coverage_line(cam, now) == ("seen 2 of 4 (50%) over 59 min"
                                          "; unseen 2 (2 unavailable)")


def test_coverage_line_names_longest_no_row_gap_in_window():
    # Live 2026-12-15 00:50Z: living room read 'seen 368 of 368 (100%) over
    # 19 h' over a window containing a 2 h host-down hole (shutdown
    # 10:16Z/reboot 12:09Z) with no rows at all. Row-counting alone claimed
    # a day nobody saw; the hole must be named beside the share.
    now = 1_800_000_000.0
    cam = {"rows": [
        {"status": "ok", "captured_at_epoch_s": now - 10800},
        {"status": "ok", "captured_at_epoch_s": now - 3600},
    ]}
    assert hv.coverage_line(cam, now) == ("seen 2 of 2 (100%) over 2 h"
                                          "; longest gap 2 h (no rows)")


def test_coverage_line_is_none_without_rows_in_the_window():
    now = 1_800_000_000.0
    assert hv.coverage_line({"rows": []}, now) is None
    old = {"rows": [{"status": "ok", "captured_at_epoch_s": now - 2 * 86400}]}
    assert hv.coverage_line(old, now) is None


def test_room_box_shows_coverage_so_a_fresh_frame_cannot_hide_a_dark_night(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    frame = {"status": "ok", "captured_at_epoch_s": now - 30, "mean_luma": 40,
             "grid": [40] * 48, "grid_w": 8, "grid_h": 6}
    rows = [frame] + [{"status": "unavailable", "reason_code": "mac_unreachable",
                       "captured_at_epoch_s": now - 3600 * (i + 1)} for i in range(3)]
    cam = {"rows": rows, "hist": [frame], "dist": [], "reading": frame}
    lines = hv.room_box("bedroom", cam, 70)
    assert any("seen 1 of 4 (25%)" in l for l in lines), lines

def test_coverage_and_last_ok_age_exclude_dark_flat_ok():
    now = 1_800_000_000.0
    cam = {"rows": [
        {"status": "ok", "dark_flat": False, "captured_at_epoch_s": now - 3600},
        {"status": "ok", "dark_flat": True, "captured_at_epoch_s": now - 60},
        {"status": "blind", "dark_flat": True, "captured_at_epoch_s": now - 30},
    ], "hist": [], "last_ok": None}
    assert hv.coverage_line(cam, now) == ("seen 1 of 3 (33%) over 59 min"
                                          "; unseen 2 (1 dark, 1 blind)")
    assert hv._last_ok_age(cam, now) == 3600.0

def test_coverage_last_ok_and_room_box_exclude_near_black_unflagged_ok(monkeypatch):
    # Retained 2026-12-12/13: five bedroom ok rows with dark_flat False at luma
    # 2.3-3.4 (dark_flat also needs stdev < 3). The map/daylight floor is 4.0;
    # this pane must agree or it says 'seen/last usable minutes ago' over a
    # frame the map calls dark.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"status": "ok", "dark_flat": False, "mean_luma": 80.0, "captured_at_epoch_s": now - 3600},
        {"status": "ok", "dark_flat": False, "mean_luma": 2.29, "captured_at_epoch_s": now - 300},
    ], "hist": [], "last_ok": None,
       "reading": {"status": "ok", "dark_flat": False, "mean_luma": 2.29,
                   "captured_at_epoch_s": now - 300, "grid": [10] * 24, "grid_w": 6, "grid_h": 4},
       "dist": [1.0]}
    assert hv._last_ok_age(cam, now) == 3600.0
    assert hv.coverage_line(cam, now) == ("seen 1 of 2 (50%) over 55 min"
                                          "; unseen 1 all too dark")
    lines = hv.room_box("bedroom", cam, 70)
    assert any("dark frame (not a usable image)" in l for l in lines), lines
    assert any("last usable frame 60 min ago" in l for l in lines), lines
    assert not any("camera 300s old" in l for l in lines), lines


def test_room_box_calls_routine_dark_a_dark_frame_not_blind(monkeypatch):
    # Live 2026-12-27 16:35Z: bedroom status ok with dark_flat+dark_routine
    # (collector kept it as a routine dark observation, not blind). The box
    # said 'blind on camera for 84 min', contradicting the collector verdict
    # and reading at night as a covered lens.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 80.0,
         "captured_at_epoch_s": now - 4200},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "dark_routine": True,
         "mean_luma": 0.2, "captured_at_epoch_s": now - 3600},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "dark_routine": True,
         "mean_luma": 0.0, "captured_at_epoch_s": now - 60},
    ]
    cam = {"rows": rows, "hist": [rows[0]], "dist": [],
           "reading": rows[-1]}
    lines = hv.room_box("bedroom (mac)", cam, 76)
    assert any("dark frame (not a usable image)" in l for l in lines), lines
    assert any("dark on camera for 60 min (routine at this hour, not blind)" in l
               for l in lines), lines
    assert not any("blind on camera" in l for l in lines), lines


def test_room_box_short_dark_frame_does_not_claim_blind(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 80.0,
         "captured_at_epoch_s": now - 4200},
        {"room": "bedroom", "status": "ok", "dark_flat": True,
         "mean_luma": 0.2, "captured_at_epoch_s": now - 3600},
        {"room": "bedroom", "status": "ok", "dark_flat": True,
         "mean_luma": 0.0, "captured_at_epoch_s": now - 60},
    ]
    cam = {"rows": rows, "hist": [rows[0]], "dist": [],
           "reading": rows[-1]}
    lines = hv.room_box("bedroom (mac)", cam, 70)
    assert any("dark on camera for 60 min" in l for l in lines), lines
    assert not any("blind on camera" in l for l in lines), lines


def test_coverage_line_splits_dark_from_broken_unseen_frames():
    # A night-dark camera and a broken one can both read '49%'; the unseen share
    # must say which. Retained 2026-12-13 bedroom: mostly dark_flat at luma ~0.4.
    now = 1_800_000_000.0
    cam = {"rows": [
        {"status": "ok", "captured_at_epoch_s": now - 60},
        {"status": "ok", "dark_flat": True, "captured_at_epoch_s": now - 120},
        {"status": "blind", "dark_flat": True, "captured_at_epoch_s": now - 180},
        {"status": "blind", "captured_at_epoch_s": now - 240},
        {"status": "unavailable", "reason_code": "mac_unreachable", "captured_at_epoch_s": now - 300},
        {"status": "unavailable", "reason_code": "mac_unreachable", "captured_at_epoch_s": now - 360},
    ]}
    assert hv.coverage_line(cam, now) == ("seen 1 of 6 (17%) over 5 min"
                                          "; unseen 5 (1 dark, 2 blind, 2 unavailable)")

def test_room_box_wraps_coverage_instead_of_truncating_at_pane_width(monkeypatch):
    # Live 2026-12-14 13:48Z: bedroom box (half-pane, 46 wide) read
    # 'seen 130 of 202 frames (64%) over the las…' — duration and the unseen
    # kind split were cut by box() truncation. The suffix must wrap intact.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    frame = {"status": "ok", "captured_at_epoch_s": now - 30, "mean_luma": 40,
             "grid": [40] * 48, "grid_w": 8, "grid_h": 6}
    rows = [frame] + [{"status": "blind", "dark_flat": True,
                       "captured_at_epoch_s": now - 3600 * (i + 1)} for i in range(3)]
    cam = {"rows": rows, "hist": [frame], "dist": [], "reading": frame}
    lines = hv.room_box("bedroom", cam, 46)
    assert any("seen 1 of 4 (25%) over 2 h" in l for l in lines), lines
    assert any("unseen 3 (3 blind)" in l for l in lines), lines
    assert not any("over the las" in l or l.rstrip().endswith("…") for l in lines), lines

def test_room_box_wraps_inside_the_unseen_clause_at_pane_width(monkeypatch):
    # Live 2026-12-14 13:52Z: ';'-only wrap still truncated inside the parens
    # ('unseen 71 (9 dark, 49 blind, 13 unavaila…'). Comma-break inside too.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    frame = {"status": "ok", "captured_at_epoch_s": now - 30, "mean_luma": 40,
             "grid": [40] * 48, "grid_w": 8, "grid_h": 6}
    rows = [frame]
    rows += [{"status": "ok", "dark_flat": True, "captured_at_epoch_s": now - 1000 * (i + 1)} for i in range(9)]
    rows += [{"status": "blind", "dark_flat": True, "captured_at_epoch_s": now - 1000 * (i + 10)} for i in range(9)]
    rows += [{"status": "unavailable", "captured_at_epoch_s": now - 1000 * (i + 20)} for i in range(9)]
    cam = {"rows": rows, "hist": [frame], "dist": [], "reading": frame}
    lines = hv.room_box("bedroom", cam, 46)
    assert any("9 dark" in l for l in lines), lines
    assert any("9 blind" in l for l in lines), lines
    assert any("9 unavailable" in l for l in lines), lines
    assert not any(l.rstrip().endswith("…") for l in lines), lines

def test_preceding_blind_run_includes_near_black_unflagged(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"status": "ok", "dark_flat": False, "mean_luma": 80.0, "captured_at_epoch_s": now - 5400},
        {"status": "ok", "dark_flat": False, "mean_luma": 2.29, "captured_at_epoch_s": now - 3600},
        {"status": "unavailable", "captured_at_epoch_s": now - 600},
    ], "hist": [], "last_ok": None}
    secs, trunc = hv._preceding_blind_run(cam, now=now)
    assert secs == 3600.0 and trunc is False


def fake_site(tmp_path, pin="A", running="old"):
    site = tmp_path / "site"
    for name in ("A", "B"):
        tools = site / "releases" / name / "tools"
        tools.mkdir(parents=True)
        for f in ("household_view.py", "camera_signature.py", "household_activity.py"):
            (tools / f).write_text(f"{name} {f}\n")
    (site / "runtime").mkdir(parents=True)
    (site / "runtime" / "current").symlink_to(site / "releases" / pin)
    return site


def test_release_run_watches_the_pinned_files(tmp_path, monkeypatch):
    # A pane loaded from a release must follow the pin, or a promotion leaves it
    # on a superseded release until someone respawns it by hand.
    site = fake_site(tmp_path)
    monkeypatch.setattr(hv, "SITE", site)
    monkeypatch.setattr(hv, "loaded_release_root", lambda: site / "releases" / "B")
    files = hv.reload_files()
    assert files[0] == site / "releases" / "A" / "tools" / "household_view.py"
    assert len(files) == 3


def test_checkout_run_follows_its_own_files(tmp_path, monkeypatch):
    site = fake_site(tmp_path)
    monkeypatch.setattr(hv, "SITE", site)
    monkeypatch.setattr(hv, "loaded_release_root", lambda: None)
    assert hv.reload_files() == hv.OWN_FILES


def test_unreadable_pin_keeps_the_running_copy_files(tmp_path, monkeypatch):
    site = tmp_path / "site"
    (site / "runtime").mkdir(parents=True)
    monkeypatch.setattr(hv, "SITE", site)
    monkeypatch.setattr(hv, "loaded_release_root", lambda: site / "releases" / "B")
    assert hv.reload_files() == hv.OWN_FILES


def test_pin_move_to_identical_bytes_still_reads_as_stale(tmp_path, monkeypatch):
    # Same mtimes across releases: the watched path names must still differ.
    site = fake_site(tmp_path)
    monkeypatch.setattr(hv, "SITE", site)
    monkeypatch.setattr(hv, "loaded_release_root", lambda: site / "releases" / "B")
    stamp_a = hv.own_stamp()
    (site / "runtime" / "current").unlink()
    (site / "runtime" / "current").symlink_to(site / "releases" / "B")
    assert hv.own_stamp() != stamp_a


def test_a_copy_that_would_not_start_is_refused_and_the_pane_stays(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(hv.os, "execv", lambda *a: calls.append(a))
    monkeypatch.setattr(hv, "reload_files", lambda: (tmp_path / "v.py",))
    (tmp_path / "v.py").write_text("raise SystemExit('no')\n")
    monkeypatch.setattr(hv, "REFUSED", None)
    stamp = ("different",)
    assert hv.maybe_reexec(stamp) == stamp
    assert calls == []
    assert hv.REFUSED is not None
    assert "EDIT REFUSED" in hv.refused_line()


def _rhythm_rows(base):
    """Six nightly 11 h outages: starts 21Z..02Z, returns 08Z..13Z."""
    rows = []
    for i in range(6):
        start = base + i * 86400 + (21 + i) * 3600
        end = start + 11 * 3600
        rows.append({"room": "bedroom", "status": "ok", "grid": [10] * 48,
                     "mean_luma": 10, "captured_at_epoch_s": start - 3600})
        rows.append({"room": "bedroom", "status": "unavailable",
                     "reason_code": "mac_unreachable", "captured_at_epoch_s": start})
        rows.append({"room": "bedroom", "status": "unavailable",
                     "reason_code": "mac_unreachable", "captured_at_epoch_s": end})
        rows.append({"room": "bedroom", "status": "ok", "grid": [10] * 48,
                     "mean_luma": 10, "captured_at_epoch_s": end + 3600})
    return rows


def test_outage_rhythm_names_the_middle_half_of_long_outages():
    rows = _rhythm_rows(1_796_083_200)  # 2026-12-01T00:00:00Z
    rhythm = hv.outage_rhythm(rows)
    assert rhythm["runs"] == 6
    assert rhythm["start"] == (22, 1)   # 21Z..02Z across midnight, not split
    assert rhythm["end"] == (9, 12)


def test_outage_rhythm_is_unknown_when_history_is_thin():
    base = 1_796_083_200
    thin = _rhythm_rows(base)[:4 * 4]  # four long runs
    assert hv.outage_rhythm(thin) is None
    short = hv.outage_rhythm([r for r in _rhythm_rows(base)
                              if r["captured_at_epoch_s"] < base + 86400])
    assert short is None


def test_refresh_derives_outage_rhythm_from_the_full_log(tmp_path, monkeypatch):
    import json

    log = tmp_path / "signatures.jsonl"
    rows = _rhythm_rows(1_796_083_200)
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(hv, "LOG", log)
    cam = {"reading": None, "hist": [], "dist": []}
    hv.refresh("bedroom", cam)
    assert cam["outage_rhythm"]["runs"] == 6


def test_outage_rhythm_names_an_outlier_longest_outage():
    base = 1_796_083_200
    rows = _rhythm_rows(base)
    # Stretch the last run from 11 h to 40 h by moving its ending rows later.
    last_start = base + 5 * 86400 + 26 * 3600
    for r in rows:
        if r["captured_at_epoch_s"] > last_start:
            r["captured_at_epoch_s"] += 29 * 3600
    rhythm = hv.outage_rhythm(rows)
    assert rhythm["longest"]["seconds"] == 40 * 3600
    assert rhythm["next_seconds"] == 11 * 3600


def test_room_box_names_an_outlier_outage_beside_a_uniform_rhythm(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"room": "bedroom", "status": "ok", "captured_at_epoch_s": now - 4 * 3600},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "scp: Connection closed", "captured_at_epoch_s": now - 1200},
    ], "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                   "reason": "scp: Connection closed", "captured_at_epoch_s": now - 60},
       "outage_rhythm": {"runs": 6, "days": 11, "start": (22, 1), "end": (9, 12),
                         "longest": {"seconds": 40 * 3600, "start": now - 3 * 86400,
                                     "end": now - 3 * 86400 + 40 * 3600},
                         "next_seconds": 11 * 3600},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    joined = " ".join(l.strip() for l in lines)
    assert "longest outage: 40 h" in joined, lines
    assert "next" in joined and "longest 11 h" in joined, lines

    uniform = dict(cam, outage_rhythm={"runs": 6, "days": 11, "start": (22, 1), "end": (9, 12),
                                       "longest": {"seconds": 11 * 3600, "start": now - 86400,
                                                   "end": now - 86400 + 11 * 3600},
                                       "next_seconds": 10 * 3600})
    joined_uniform = " ".join(l.strip() for l in hv.room_box("bedroom (mac)", uniform, 60))
    assert "longest outage" not in joined_uniform


def test_room_box_prints_the_outage_rhythm_during_a_mac_outage(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv.time, "time", lambda: now)
    cam = {"rows": [
        {"room": "bedroom", "status": "ok", "captured_at_epoch_s": now - 4 * 3600},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "scp: Connection closed", "captured_at_epoch_s": now - 1200},
    ], "reading": {"status": "unavailable", "reason_code": "mac_unreachable",
                   "reason": "scp: Connection closed", "captured_at_epoch_s": now - 60},
       "outage_rhythm": {"runs": 6, "days": 11, "start": (22, 1), "end": (9, 12)},
       "dist": []}
    lines = hv.room_box("bedroom (mac)", cam, 60)
    joined = " ".join(l.strip() for l in lines)
    assert "rhythm: 6 outages >2 h in 11 d" in joined, lines
    assert "starts 22Z–01Z, back" in joined and "09Z–12Z" in joined, lines


def test_motion_hint_ages_an_outage_stale_bedroom_frame(monkeypatch):
    # Live 2026-12-26 01:41Z: bedroom unreachable >= 12 h, yet the pane said
    # "most recent motion in the bedroom camera (index 63.9)" with no age,
    # reading as fresh motion in a room nobody observed.
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "living room": {"dist": [0.0], "rows": [{"status": "ok", "captured_at_epoch_s": now - 60}],
                        "hist": []},
        "bedroom": {"dist": [63.9], "rows": [{"status": "ok", "captured_at_epoch_s": now - 12 * 3600},
                                             {"status": "unavailable", "reason_code": "mac_unreachable",
                                              "captured_at_epoch_s": now - 60}],
                    "hist": []},
    })
    line = hv.motion_hint_line(now)
    assert line == ("  hint only: most recent motion in the bedroom camera 12 h ago "
                    "(index 63.9), which does not say who"), line


def test_motion_hint_ages_a_fresh_frame(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "living room": {"dist": [24.5],
                        "rows": [{"status": "ok", "captured_at_epoch_s": now - 35}], "hist": []},
    })
    line = hv.motion_hint_line(now)
    assert line == ("  hint only: most recent motion in the living room camera 35 s ago "
                    "(index 24.5), which does not say who"), line


def test_motion_hint_is_silent_below_the_motion_floor_and_without_dist(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "living room": {"dist": [6.0], "rows": [{"status": "ok", "captured_at_epoch_s": now - 60}],
                        "hist": []},
        "bedroom": {"dist": [], "rows": [{"status": "unavailable", "captured_at_epoch_s": now - 60}],
                    "hist": []},
    })
    assert hv.motion_hint_line(now) is None
    assert hv.motion_hint_line(now) is None


def test_motion_hint_omits_age_when_the_room_has_no_timestamp(monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(hv, "CAMERAS", {
        "living room": {"dist": [7.5], "rows": [], "hist": []},
    })
    assert hv.motion_hint_line(now) == (
        "  hint only: most recent motion in the living room camera (index 7.5), "
        "which does not say who")


def test_fit_closing_note_counts_only_content_rows_it_cut():
    # Live 2027-01-01: the closing fallback note counted blank separator rows
    # as cut lines ("18 more" where fewer content lines were removed).
    lines = ["PHONES", "  signal ok"]
    lines += [f"  phone detail {i}" for i in range(30)]
    lines += ["", "", "", "SOUND, VOICE", "  mouth quiet"]
    lines += [""] * 6
    lines += [f"  room {i}" for i in range(30)]
    lines += ["DAYLIGHT", "  closing"]
    out = hv._fit_lines(lines, 20)
    notes = [r for r in out if "cut to fit the pane" in r]
    assert len(notes) == 1
    cut = int(notes[0].split("... ")[1].split(" more")[0])
    content_before = sum(1 for r in lines if r.strip())
    content_after = sum(1 for r in out if r.strip())
    # the note itself is content but is not one of the source lines
    assert cut == content_before - (content_after - 1)

"""Blind-camera classification and phone freshness for tools/household_collector.py."""
import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("household_collector", ROOT / "tools/household_collector.py")
hc = importlib.util.module_from_spec(spec)
sys.modules["household_collector"] = hc
spec.loader.exec_module(hc)


def _grid(mean, sd):
    # a 48-cell grid with exactly this mean and population stdev
    return [round(mean - sd, 4), round(mean + sd, 4)] * 24


def _run(t0, n, mean, sd, step=50.0):
    """n consecutive rows of one room, as the collector would store them (oldest first)."""
    rows = []
    for i in range(n):
        g = _grid(mean, sd)
        rows.append({"room": "living room", "status": "ok", "captured_at_epoch_s": t0 + i * step,
                     "mean_luma": mean, "grid": g, "dark_flat": hc.dark_flat(g, mean)})
    return rows


def test_covered_lens_single_frame_is_not_yet_blind():
    # one near-black flat frame is only a candidate; blindness needs the run
    grid = [1] * 48
    assert hc.decide_blind([], 1000.0, grid, 1.0) == (False, "")
    assert hc.dark_flat(grid, 1.0)


def test_covered_lens_persisting_is_blind():
    # a lens covered by a door: near-black, no structure, for well over five minutes
    hist = _run(1000.0, 6, 1.0, 0.0)  # 6 prior samples, 50 s apart: 250 s of history
    blind, reason = hc.decide_blind(hist, 1000.0 + 6 * 50.0, [1] * 48, 1.0)
    assert blind and "near-black and flat" in reason


def test_dusk_living_room_is_never_blind():
    # the 14:24-14:33Z rows of the defect report: luma 15-16, stdev 0.4-1.5 flapping frame to frame
    sds = [0.47, 0.99, 0.82, 0.63, 0.52, 1.44, 0.62, 0.76, 0.56, 1.08, 0.87, 0.76, 0.56]
    hist, t = [], 2000.0
    for i in range(60):
        sd = sds[i % len(sds)]
        g = _grid(15.4 + 0.1 * (i % 5), sd)
        blind, _ = hc.decide_blind(hist, t, g, 15.4 + 0.1 * (i % 5))
        assert not blind, f"dusk frame {i} went blind"
        hist.append({"room": "living room", "captured_at_epoch_s": t, "mean_luma": 15.4,
                     "dark_flat": hc.dark_flat(g, 15.4 + 0.1 * (i % 5))})
        t += 50.0


def test_dim_room_with_structure_is_not_dark_flat():
    grid = [5, 12, 2, 9, 14, 3, 7, 11] * 6
    assert hc.dark_flat(grid, 8.0) is False
    assert hc.decide_blind(_run(1000.0, 8, 8.0, 4.5), 1400.0, grid, 8.0) == (False, "")


def test_gap_in_observation_restarts_the_run():
    # six dark-flat frames, then a two-hour gap: the new frame is not yet persistent
    hist = _run(1000.0, 6, 1.0, 0.0)
    blind, _ = hc.decide_blind(hist, 1000.0 + 6 * 50.0 + 7200.0, [1] * 48, 1.0)
    assert blind is False


def test_continuity_gap_follows_the_rooms_own_cadence():
    # the bedroom Mac is due every 240 s: a 180 s bound would break every dark run at its
    # first step back (0 blind bedroom rows in 12060), so the bound follows the observed step
    bedroom = [{"captured_at_epoch_s": 1000.0 + i * 260.0} for i in range(20)]
    assert hc.continuity_gap(bedroom) == 520.0
    webcam = [{"captured_at_epoch_s": 1000.0 + i * 45.0} for i in range(20)]
    assert hc.continuity_gap(webcam) == hc.BLIND_MAX_GAP_S
    assert hc.continuity_gap([]) == hc.BLIND_MAX_GAP_S


def test_slow_room_dark_run_is_blind_at_its_own_cadence():
    # six dark frames 260 s apart: not continuous at 180 s, continuous at the room's bound
    hist = _run(1000.0, 6, 1.0, 0.0, step=260.0)
    t = 1000.0 + 6 * 260.0
    assert hc.decide_blind(hist, t, [1] * 48, 1.0)[0] is False
    assert hc.decide_blind(hist, t, [1] * 48, 1.0, hc.continuity_gap(hist))[0] is True


def test_rows_without_dark_flat_break_the_run():
    # rows written before this rule carry no dark_flat field: they cannot prove persistence
    hist = [dict(r, dark_flat=None) for r in _run(1000.0, 6, 1.0, 0.0)]
    assert hc.decide_blind(hist, 1300.0, [1] * 48, 1.0)[0] is False


def test_lit_room_with_structure_is_not_blind():
    grid = [20, 79, 94, 123, 143, 132, 184, 167, 20, 78, 90, 46, 35, 31, 157, 154, 15, 83,
            80, 35, 25, 27, 117, 84, 15, 49, 61, 38, 39, 38, 40, 49, 17, 39, 47, 29, 39, 30,
            30, 39, 16, 26, 47, 48, 30, 29, 23, 20]
    assert hc.decide_blind([], 0.0, grid, 59.5) == (False, "")


def test_dim_room_with_structure_is_not_blind():
    # night, lamps off: low luma but real structure must stay a valid reading
    grid = [5, 12, 2, 9, 14, 3, 7, 11] * 6
    assert hc.decide_blind([], 0.0, grid, 8.0)[0] is False


def test_stale_note3_is_unknown(tmp_path):
    site = tmp_path
    f = site / "spatial/work/household/note3_samples_run1.jsonl"
    f.parent.mkdir(parents=True)
    now = time.time()
    f.write_text(json.dumps({"wall_ts": now - 3600, "sensors": {}, "battery": {"level_pct": 50}}) + "\n")
    out = hc.note3_summary(str(site), now)
    assert out["status"] == "stale" and "sampler stopped" in out["reason"]


def test_missing_note3_is_unavailable(tmp_path):
    assert hc.note3_summary(str(tmp_path), time.time())["status"] == "unavailable"


def test_fresh_adb_failure_row_is_not_ok(tmp_path):
    # the sampler writes an explicit unknown row when adb fails; its wall_ts is fresh,
    # so age alone must not report the phone as GREEN
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    f.parent.mkdir(parents=True)
    now = time.time()
    f.write_text(json.dumps({"wall_ts": now - 2, "status": "unknown", "reason": "adb: rc=1"}) + "\n")
    out = hc.note3_summary(str(tmp_path), now)
    assert out["status"] == "unknown" and "adb: rc=1" in out["reason"]


def test_fresh_note3_with_inactive_light_is_not_ok(tmp_path):
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    f.parent.mkdir(parents=True)
    now = time.time()
    row = {"wall_ts": now - 5, "battery": {"level_pct": 48},
           "sensors": {"light": {"status": "unknown", "reason": "not active (no listener)"},
                       "accelerometer": {"status": "ok", "values": [-0.1, 0.1, 10.2]}}}
    f.write_text(json.dumps(row) + "\n")
    out = hc.note3_summary(str(tmp_path), now)
    assert out["status"] == "unknown" and "light" in out["reason"]


def test_fresh_note3_reports_raw_light_with_its_calibrated_band(tmp_path):
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    f.parent.mkdir(parents=True)
    now = time.time()
    # Channel 0 is calibrated lux only inside 0-14 lux (bound 0.2): a value in
    # the band is named as lux, one above it stays raw with lux UNKNOWN. The
    # old note said "not verified" for both, so a reader could not tell which.
    for ch0, inside in ((7.5, True), (2300.0, False)):
        row = {"wall_ts": now - 5, "battery": {"level_pct": 48},
               "sensors": {"light": {"status": "ok", "values": [ch0, 2300.0, 0.0]},
                           "accelerometer": {"status": "ok", "values": [-0.1, 0.1, 10.2]}}}
        f.write_text(json.dumps(row) + "\n")
        out = hc.note3_summary(str(tmp_path), now)
        assert out["status"] == "ok" and out["light_raw"] == [ch0, 2300.0, 0.0]
        if inside:
            assert "inside the calibrated 0-14 lux band" in out["light_note"]
        else:
            assert "outside the calibrated 0-14 lux band, lux UNKNOWN" in out["light_note"]


def _redmi_log(tmp_path, rows):
    # rows: (epoch, text) pairs in the stream format "<seq> <epoch> <kind> <fields>"
    f = tmp_path / "redmi10.observations.log"
    f.write_text("".join(f"{i} {int(e)} {text}\n" for i, (e, text) in enumerate(rows, 1)))
    return str(f)


def test_stale_redmi_stream_row_is_not_ok(tmp_path):
    # the newest phone row is 1032 s old: the live log must not read as a GREEN Redmi10
    now = time.time()
    log = _redmi_log(tmp_path, [(now - 1032, "light lux=4.0 accuracy=3")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "stale"


def test_mid_age_redmi_row_is_unknown_not_green(tmp_path):
    # 200 s sits between the reader's 120 s gate and the collector's 900 s stale bound:
    # the printed 900 s limit must never be read as the freshness acceptance threshold
    now = time.time()
    log = _redmi_log(tmp_path, [(now - 200, "light lux=4.0 accuracy=3"),
                                (now - 200, "battery level=0.84 charging=false")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "unknown" and "old" in out["reason"] and out["lux"] is None


def test_stale_redmi_reason_names_the_effective_reader_limit(tmp_path):
    now = time.time()
    log = _redmi_log(tmp_path, [(now - 1032, "light lux=4.0 accuracy=3")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "stale" and "requires <=2 min" in out["reason"]
    assert "stale beyond 15 min" in out["reason"] and "1032s old" not in out["reason"]
    assert out["age_s"] > 1000  # numeric field stays raw for consumers


def test_stale_redmi_reason_says_when_the_phone_last_sent(tmp_path):
    # a person reads the wall clock of the last phone row, not only a count of seconds
    now = 1795714493.0
    last = 1795686468  # 09:47:48Z, the last row the household window showed
    log = _redmi_log(tmp_path, [(last, "light lux=4.0 accuracy=3")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "stale" and "last sent a row at 09:47:48Z" in out["reason"]
    assert "7.8 h ago" in out["reason"] and "row 7 h old" in out["reason"]


def test_stale_redmi_reason_dates_a_row_from_an_earlier_day(tmp_path):
    # same-day rows keep the clock; an earlier calendar day adds the date, else
    # "at 19:06:01Z (72.7 h ago)" on Dec 19 reads like 41 min ago.
    now = 1797709620.0  # 2026-12-19T19:47:00Z
    last = int(now - 261720)  # 2026-12-16T19:05:00Z
    log = _redmi_log(tmp_path, [(last, "light lux=4.0 accuracy=3")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "stale"
    assert "last sent a row at Dec 16 19:05Z" in out["reason"]
    assert "72.7 h ago" in out["reason"]


def _network_devices(tmp_path, at_epoch, redmi):
    d = tmp_path / "network"
    d.mkdir(parents=True, exist_ok=True)
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at_epoch))
    (d / "devices.jsonl").write_text(json.dumps({"at": at, "devices": {"Redmi-10": redmi}}) + "\n")


def test_stale_redmi_reason_names_home_wifi_presence(tmp_path):
    now = 1797528000.0
    log = _redmi_log(tmp_path, [(now - 22 * 3600, "light lux=4.0 accuracy=3")])
    _network_devices(tmp_path, now - 120,
                     {"wifi": "ASSOCIATED", "radio": "5 GHz -31 dBm", "ok": True})
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "stale"
    assert out["reason"].endswith("; on Wi-Fi 5 GHz -31 dBm")
    # survives the senses-window 170-col signal line without truncation
    assert len("  signal   redmi10 stale: " + out["reason"]) <= 170


def test_stale_redmi_reason_names_absence_from_fresh_router(tmp_path):
    now = 1797528000.0
    log = _redmi_log(tmp_path, [(now - 22 * 3600, "light lux=4.0 accuracy=3")])
    _network_devices(tmp_path, now - 120,
                     {"wifi": "ABSENT", "radio": "UNKNOWN", "ok": False})
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "stale"
    assert out["reason"].endswith("; not on Wi-Fi")


def test_stale_redmi_reason_omits_network_clause_when_presence_unknown_or_stale(tmp_path):
    now = 1797528000.0
    log = _redmi_log(tmp_path, [(now - 22 * 3600, "light lux=4.0 accuracy=3")])
    base = hc.redmi_summary(str(tmp_path), now, log_path=log)["reason"]
    assert "Wi-Fi" not in base  # missing device log adds no claim
    _network_devices(tmp_path, now - 120, {"wifi": "UNKNOWN", "radio": "UNKNOWN", "ok": True})
    assert hc.redmi_summary(str(tmp_path), now, log_path=log)["reason"] == base
    _network_devices(tmp_path, now - hc.NETWORK_DEVICES_MAX_AGE_S - 60,
                     {"wifi": "ASSOCIATED", "radio": "5 GHz -31 dBm", "ok": True})
    assert hc.redmi_summary(str(tmp_path), now, log_path=log)["reason"] == base


def test_fresh_redmi_stream_row_with_values_is_ok(tmp_path):
    now = time.time()
    log = _redmi_log(tmp_path, [(now - 4, "battery level=0.84 charging=false"),
                                (now - 3, "light lux=4.0 accuracy=3")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "ok" and out["lux"] == 4.0 and out["battery_raw"] == 0.84


def test_live_redmi_clock_skew_uses_effective_age(tmp_path):
    import os

    now = time.time()
    log = _redmi_log(tmp_path, [(now - 145, "light lux=4.0 accuracy=3"),
                                (now - 140, "battery level=0.84 charging=false")])
    os.utime(log, (now - 1, now - 1))
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "ok" and out["lux"] == 4.0
    assert out["raw_age_s"] > 120 and out["age_s"] < 120
    assert 130 <= out["phone_stamp_lag_s"] <= 150


def test_fresh_redmi_heartbeat_without_values_is_unknown(tmp_path):
    now = time.time()
    log = _redmi_log(tmp_path, [(now - 2, "ble_status source=androidbody_bluetooth_api api=33")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "unknown" and "no current" in out["reason"]


def test_missing_redmi_stream_log_is_unavailable_not_a_crash(tmp_path):
    # the production exit-4 contract: an absent or unreadable log is a row, never an exception
    out = hc.redmi_summary(str(tmp_path), time.time(), log_path=str(tmp_path / "absent.log"))
    assert out["status"] == "unavailable" and "stream log unreadable" in out["reason"]


def test_production_redmi_call_uses_the_reader_default_path(tmp_path, monkeypatch):
    # log_path=None (the production call from cmd_phones) must pass no override, so the reader's own default applies
    from mishe_tauftauf import redmi10_stream
    seen = {}

    def fake(**kwargs):
        seen.update(kwargs)
        return {"state": "unknown", "sample": "fake"}

    monkeypatch.setattr(redmi10_stream, "read_redmi10_stream", fake)
    out = hc.redmi_summary(str(tmp_path), time.time())
    assert set(seen) == {"now"} and out["status"] == "unavailable"


def test_redmi_snapshot_lag_no_longer_hides_fresh_samples(tmp_path):
    # a discovery snapshot written 5 min ago must not matter: the live row is 3 s old
    now = time.time()
    (tmp_path / "discovery").mkdir()
    (tmp_path / "discovery/latest.json").write_text(json.dumps({"observations": [
        {"id": "sense.body.redmi10.stream", "last_row_epoch": now - 300, "values": None}]}))
    log = _redmi_log(tmp_path, [(now - 3, "light lux=7.0 accuracy=3")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "ok" and out["lux"] == 7.0


class _FakeCamsig:
    def __init__(self, grid, mean_luma, t=1.0):
        self.row = {"status": "ok", "grid": grid, "mean_luma": mean_luma, "captured_at_epoch_s": t}

    def run(self, source, target, device, extra):
        return dict(self.row)


def _camera_exit(monkeypatch, tmp_path, grid, mean_luma, t=1.0):
    (tmp_path / "spatial/work/household").mkdir(parents=True, exist_ok=True)
    (tmp_path / "spatial/work/household/rooms.json").write_text(
        json.dumps([{"name": "living room", "source": "webcam"}]))
    monkeypatch.setattr(hc, "load_camsig", lambda: _FakeCamsig(grid, mean_luma, t))
    return hc.main(["camera", "--room", "living room", "--source", "webcam", "--site", str(tmp_path)])


def test_blind_camera_is_recorded_red_not_a_crash(tmp_path, monkeypatch):
    # A covered lens is an observed state: once persistent, the row is written as blind
    # and the producer must see code 2 (RED observation), not 1 (cannot tell).
    sig = tmp_path / "spatial/work/household/signatures.jsonl"
    sig.parent.mkdir(parents=True)
    sig.write_text("".join(json.dumps(r) + "\n" for r in _run(1000.0, 6, 1.0, 0.0)))
    assert _camera_exit(monkeypatch, tmp_path, [1] * 48, 1.0, t=1300.0) == 2
    row = json.loads(sig.read_text().splitlines()[-1])
    assert row["status"] == "blind" and row["dark_flat"] is True


def _utc_hour(y, m, d, h):
    import datetime
    return datetime.datetime(y, m, d, h, tzinfo=datetime.timezone.utc).timestamp()


def test_dark_routine_requires_recovered_dark_hours():
    hist = []
    for day in (13, 14, 15):
        hist.append({"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 0.4,
                     "captured_at_epoch_s": _utc_hour(2026, 12, day, 3)})
        hist.append({"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 70.0,
                     "captured_at_epoch_s": _utc_hour(2026, 12, day, 6)})
    t = _utc_hour(2026, 12, 17, 23)
    assert hc.dark_routine(hist, t) is True
    # one recovered morning is not a habit yet
    assert hc.dark_routine(hist[:2], t) is False
    # a dark night with no lit morning is not routine darkness (a covered lens)
    covered = [{"room": "bedroom", "status": "blind", "dark_flat": True, "mean_luma": 0.2,
                "captured_at_epoch_s": _utc_hour(2026, 12, d, 3)} for d in (13, 14, 15)]
    assert hc.dark_routine(covered, t) is False
    # light before dark on the same date is not a recovery
    reverse = []
    for day in (13, 14, 15):
        reverse.append({"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 70.0,
                        "captured_at_epoch_s": _utc_hour(2026, 12, day, 1)})
        reverse.append({"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 0.4,
                        "captured_at_epoch_s": _utc_hour(2026, 12, day, 3)})
    assert hc.dark_routine(reverse, t) is False


def _day_hist(day_hour, lit_after_min, days=(12, 13, 14)):
    hist = []
    for day in days:
        hist.append({"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 0.5,
                     "captured_at_epoch_s": _utc_hour(2026, 12, day, day_hour)})
        if lit_after_min is not None:
            hist.append({"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 70.0,
                         "captured_at_epoch_s": _utc_hour(2026, 12, day, day_hour) + lit_after_min * 60})
    return hist


def test_dark_routine_daytime_band_needs_same_band_runs_that_lit_again():
    t = _utc_hour(2026, 12, 16, 13)
    # three daytime dark runs in the 13Z band that lit again 25 min later: routine
    assert hc.dark_routine(_day_hist(13, 25), t) is True
    # the band is the current hour +/- 1: a run at 16Z says nothing about 13Z
    assert hc.dark_routine(_day_hist(16, 25), t) is False
    # a dark run that never lit again is a covered lens, not routine darkness
    assert hc.dark_routine(_day_hist(13, None), t) is False
    # lighting only after the recovery bound is not a same-run recovery
    assert hc.dark_routine(_day_hist(13, int(hc.DAY_DARK_RECOVERY_S / 60) + 5), t) is False


def test_dark_routine_daytime_lookback_spans_monthly_recurrence():
    # 2026-12-27 15Z: the band has 12-24 (3 d old) inside the old 14-day window and
    # 12-12 16Z (15 d old) just outside it. Recurring afternoon dark episodes are
    # ~12-15 days apart, so a 14-day lookback never reached the two recovered dates.
    t = _utc_hour(2026, 12, 27, 15)
    hist = _day_hist(15, 25, days=(12, 24))
    assert hc.dark_routine(hist, t) is True
    # a recovered date older than the 30-day lookback does not count
    old = _day_hist(15, 25, days=(24,))
    old.append({"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 0.5,
                "captured_at_epoch_s": _utc_hour(2026, 11, 20, 15)})
    old.append({"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 70.0,
                "captured_at_epoch_s": _utc_hour(2026, 11, 20, 15) + 25 * 60})
    assert hc.dark_routine(old, t) is False


def test_dark_routine_current_daytime_run_past_recovery_bound_is_not_routine():
    # Earlier recovered dates do not license a current daytime run that has not lit
    # again within the 2 h daytime recovery bound: that is a covered lens.
    t = _utc_hour(2026, 12, 27, 15)
    hist = _day_hist(15, 25, days=(12, 24))
    assert hc.dark_routine(hist, t, t - 60) is True
    assert hc.dark_routine(hist, t, t - hc.DAY_DARK_RECOVERY_S) is True
    assert hc.dark_routine(hist, t, t - hc.DAY_DARK_RECOVERY_S - 1) is False


def _bedroom_dark_exit(monkeypatch, tmp_path, t, hist_extra=(), run_rows=6):
    hist = []
    for day in (15, 16):
        hist.append({"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 0.4,
                     "captured_at_epoch_s": _utc_hour(2026, 12, day, 3)})
        hist.append({"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 70.0,
                     "captured_at_epoch_s": _utc_hour(2026, 12, day, 6)})
    hist.extend(hist_extra)
    for i in range(run_rows):
        hist.append({"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 0.0,
                     "captured_at_epoch_s": t - 260.0 * (run_rows - i)})
    sig = tmp_path / "spatial/work/household/signatures.jsonl"
    sig.parent.mkdir(parents=True, exist_ok=True)
    sig.write_text("".join(json.dumps(r) + "\n" for r in hist))
    (tmp_path / "spatial/work/household/rooms.json").write_text(
        json.dumps([{"name": "bedroom", "source": "mac"}]))
    monkeypatch.setattr(hc, "load_camsig", lambda: _FakeCamsig([1] * 48, 0.0, t))
    code = hc.main(["camera", "--room", "bedroom", "--source", "mac", "--site", str(tmp_path)])
    return code, json.loads(sig.read_text().splitlines()[-1])


def test_night_dark_bedroom_is_recorded_dark_not_blind_red(tmp_path, monkeypatch):
    t = _utc_hour(2026, 12, 18, 2)
    code, row = _bedroom_dark_exit(monkeypatch, tmp_path, t)
    assert code == 0
    assert row["status"] == "ok" and row["dark_flat"] is True and row["dark_routine"] is True


def test_daytime_persistent_dark_without_daytime_recoveries_stays_blind_red(tmp_path, monkeypatch):
    # Night recoveries do not license a daytime blind: the daytime band has no history.
    t = _utc_hour(2026, 12, 18, 13)
    code, row = _bedroom_dark_exit(monkeypatch, tmp_path, t)
    assert code == 2
    assert row["status"] == "blind" and "near-black and flat" in row["reason"]


def test_daytime_persistent_dark_with_recovered_daytime_runs_is_dark_not_blind(tmp_path, monkeypatch):
    # 2026-12-20 13Z was the third daytime near-black run since 11-06 that lit again.
    t = _utc_hour(2026, 12, 20, 13)
    extra = [{"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 0.5,
              "captured_at_epoch_s": _utc_hour(2026, 12, d, 13)}
             for d in (13, 14)]
    extra += [{"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 40.0,
               "captured_at_epoch_s": _utc_hour(2026, 12, d, 14)}
              for d in (13, 14)]
    code, row = _bedroom_dark_exit(monkeypatch, tmp_path, t, extra)
    assert code == 0
    assert row["status"] == "ok" and row["dark_routine"] is True


def test_daytime_covered_lens_past_recovery_bound_stays_blind_red(tmp_path, monkeypatch):
    # Earlier recovered afternoon dates in the band do not mask a current dark run
    # that has gone past the 2 h daytime recovery bound without lighting again.
    t = _utc_hour(2026, 12, 27, 15)
    extra = [{"room": "bedroom", "status": "ok", "dark_flat": True, "mean_luma": 0.5,
              "captured_at_epoch_s": _utc_hour(2026, 12, d, 15)}
             for d in (12, 24)]
    extra += [{"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 70.0,
               "captured_at_epoch_s": _utc_hour(2026, 12, d, 15) + 25 * 60}
              for d in (12, 24)]
    # 30 rows at 260 s span 7540 s, past DAY_DARK_RECOVERY_S (7200 s)
    code, row = _bedroom_dark_exit(monkeypatch, tmp_path, t, extra, run_rows=30)
    assert code == 2
    assert row["status"] == "blind" and "near-black and flat" in row["reason"]


def test_first_dark_frame_exits_green_not_red(tmp_path, monkeypatch):
    assert _camera_exit(monkeypatch, tmp_path, [1] * 48, 1.0, t=1000.0) == 0


def test_lit_camera_is_green(tmp_path, monkeypatch):
    grid = [10, 200] * 24
    assert _camera_exit(monkeypatch, tmp_path, grid, 120.0) == 0


def test_unavailable_room_is_cannot_tell(tmp_path, monkeypatch):
    (tmp_path / "spatial/work/household").mkdir(parents=True)
    (tmp_path / "spatial/work/household/rooms.json").write_text("[]")
    assert hc.main(["camera", "--room", "living room", "--source", "webcam", "--site", str(tmp_path)]) == 1


class _FakeMacCamsig:
    def __init__(self, row):
        self.row = row

    def run(self, source, target, device, extra):
        return {"captured_at_epoch_s": 1.0, "source": source, **self.row}


def _mac_exit(monkeypatch, tmp_path, row):
    (tmp_path / "spatial/work/household").mkdir(parents=True, exist_ok=True)
    (tmp_path / "spatial/work/household/rooms.json").write_text(
        json.dumps([{"name": "bedroom", "source": "mac", "target": "user@host"}]))
    monkeypatch.setattr(hc, "load_camsig", lambda: _FakeMacCamsig(row))
    return hc.main(["camera", "--room", "bedroom", "--source", "mac", "--site", str(tmp_path)])


UNREACHABLE = {"status": "unavailable", "reason_code": "mac_unreachable",
               "reason": "CalledProcessError: Command '['scp', ...]' returned non-zero exit status 255."}


def test_unreachable_mac_is_unknown_not_a_crash(tmp_path, monkeypatch):
    # The reason_code the camera emits for a failed ssh/scp is missing input: exit 4 (declared unknown code).
    assert _mac_exit(monkeypatch, tmp_path, UNREACHABLE) == 4


def test_missing_remote_frame_is_unknown_not_a_crash(tmp_path, monkeypatch):
    row = {"status": "unavailable", "reason_code": "mac_capture_incomplete",
           "reason": "DeviceCaptureIncomplete: fetching remote frame failed rc=1: No such file or directory"}
    assert _mac_exit(monkeypatch, tmp_path, row) == 4


def test_mac_timeout_with_the_code_is_unknown(tmp_path, monkeypatch):
    row = {**UNREACHABLE, "reason": "TimeoutExpired: ssh timed out after 180 seconds"}
    assert _mac_exit(monkeypatch, tmp_path, row) == 4


def test_mac_failure_without_the_code_stays_a_crash(tmp_path, monkeypatch):
    # A message that merely looks like an scp failure, with no reason_code, is not trusted: exit 1.
    row = {"status": "unavailable", "reason": UNREACHABLE["reason"]}
    assert _mac_exit(monkeypatch, tmp_path, row) == 1


def test_unknown_mac_failure_without_code_stays_a_crash(tmp_path, monkeypatch):
    assert _mac_exit(monkeypatch, tmp_path, {"status": "unavailable", "reason": "some unclassified error"}) == 1


def test_mac_config_error_stays_a_crash(tmp_path, monkeypatch):
    assert _mac_exit(monkeypatch, tmp_path, {"status": "unavailable", "reason": "mac needs USER@HOST"}) == 1


def test_captured_unreachable_mac_record_exits_unknown(tmp_path, monkeypatch):
    # Real path: camera_signature.run with scp failing as in the site's captured record
    # (signatures.jsonl, scp rc 255 to the bedroom Mac). Nothing faked above the subprocess layer.
    import shutil
    import subprocess as sp
    camsig = hc.load_camsig()

    def scp_refused(args, **kwargs):
        if args[0] == "scp":  # upload carries no check=True now; its rc becomes the reason
            return sp.CompletedProcess(args, 255, "", "Connection closed")
        return sp.CompletedProcess(args, 255, "", "")

    monkeypatch.setattr(camsig.subprocess, "run", scp_refused)
    monkeypatch.setattr(hc, "load_camsig", lambda: camsig)
    (tmp_path / "spatial/work/household").mkdir(parents=True, exist_ok=True)
    (tmp_path / "spatial/work/household/rooms.json").write_text(
        json.dumps([{"name": "bedroom", "source": "mac", "target": "ilya@192.168.8.214"}]))
    assert hc.main(["camera", "--room", "bedroom", "--source", "mac", "--site", str(tmp_path)]) == 4
    row = json.loads((tmp_path / "spatial/work/household/signatures.jsonl").read_text().splitlines()[-1])
    assert row["reason_code"] == "mac_unreachable" and "grid" not in row
    assert row["reason"] == "DeviceUnreachable: upload: scp exited 255 to ilya@192.168.8.214: Connection closed"
    assert "mac_camera_snap" not in row["reason"] and row["failure_stage"] == "upload"


def test_webcam_held_on_every_attempt_exits_unknown_not_a_crash(tmp_path, monkeypatch):
    # Real path: camera_signature.run with fswebcam reporting the V4L2 input busy on every attempt,
    # as in the 2026-11-09 00:14 livingroom failure. Nothing faked above the subprocess layer.
    import shutil
    import subprocess as sp
    camsig = hc.load_camsig()
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(camsig.time, "sleep", lambda s: None)

    def held(args, **kwargs):
        return sp.CompletedProcess(args, 0, stdout="", stderr="VIDIOC_S_INPUT: Device or resource busy")

    monkeypatch.setattr(camsig.subprocess, "run", held)
    monkeypatch.setattr(hc, "load_camsig", lambda: camsig)
    (tmp_path / "spatial/work/household").mkdir(parents=True, exist_ok=True)
    (tmp_path / "spatial/work/household/rooms.json").write_text(
        json.dumps([{"name": "living room", "source": "webcam"}]))
    assert hc.main(["camera", "--room", "living room", "--source", "webcam", "--site", str(tmp_path)]) == 4
    row = json.loads((tmp_path / "spatial/work/household/signatures.jsonl").read_text().splitlines()[-1])
    assert row["reason_code"] == "device_busy" and row["status"] == "unavailable" and "grid" not in row


def _note3_body_space(tmp_path, receipt_epoch):
    body = tmp_path / "body"
    body.mkdir(exist_ok=True)
    node = {"node": "note3", "light": {"consumer_receipt_epoch_s": receipt_epoch},
            "wifi_link_rssi": {"consumer_receipt_epoch_s": receipt_epoch}}
    (body / "space.json").write_text(json.dumps({"nodes": [node]}))


def test_note3_sampler_fresh_but_body_app_silent_is_flagged(tmp_path):
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    f.parent.mkdir(parents=True)
    now = time.time()
    f.write_text(json.dumps({"wall_ts": now - 5,
                             "sensors": {"light": {"status": "ok", "values": [0.0, 2300.0, 0.0]},
                                         "accelerometer": {"status": "ok", "values": [0, 0, 10]}}}) + "\n")
    _note3_body_space(tmp_path, now - 43 * 86400)
    out = hc.note3_summary(str(tmp_path), now)
    assert out["status"] == "ok"
    assert out["body_app"]["status"] == "silent"
    assert "43.0 days" in out["body_app"]["reason"]
    assert "sampler fresh" in out["note"]


def test_note3_short_silence_names_minutes_and_hours_not_zero_days(tmp_path):
    # Live 2026-12-16 03:16Z: a 963 s receipt stall rendered "silent 0.0 days",
    # which reads as no silence. Bands: minutes under an hour, hours under a
    # day, days beyond; the boundary at a day keeps the days form.
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    f.parent.mkdir(parents=True)
    now = time.time()
    f.write_text(json.dumps({"wall_ts": now - 5,
                             "sensors": {"light": {"status": "ok", "values": [0.0, 2300.0, 0.0]}}}) + "\n")
    for age, expected in ((963, "16 min"), (4300, "1.2 h"), (86400, "1.0 days")):
        _note3_body_space(tmp_path, now - age)
        reason = hc.note3_summary(str(tmp_path), now)["body_app"]["reason"]
        assert expected in reason, (age, reason)
        assert "0.0 days" not in reason


def test_note3_body_app_live_has_no_note(tmp_path):
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    f.parent.mkdir(parents=True)
    now = time.time()
    f.write_text(json.dumps({"wall_ts": now - 5,
                             "sensors": {"light": {"status": "ok", "values": [0.0, 2300.0, 0.0]},
                                         "accelerometer": {"status": "ok", "values": [0, 0, 10]}}}) + "\n")
    _note3_body_space(tmp_path, now - 10)
    out = hc.note3_summary(str(tmp_path), now)
    assert out["body_app"]["status"] == "live" and "note" not in out


def test_note3_body_app_missing_is_unknown_not_silent(tmp_path):
    now = time.time()
    out = hc.note3_body_app(str(tmp_path), now)
    assert out["status"] == "unknown"


def test_silent_note3_reports_unknown_app_state_when_durable_state_is_stale(tmp_path):
    now = time.time()
    boundary = tmp_path / "body/space.json"
    boundary.parent.mkdir(parents=True)
    boundary.write_text(json.dumps({"nodes": [{
        "node": "note3",
        "light": {"consumer_receipt_epoch_s": now - 52 * 86400},
        "wifi_link_rssi": {"consumer_receipt_epoch_s": now - 52 * 86400},
        "node_state": {"status": "stale", "reason": "node-state-stale"},
    }]}))

    out = hc.note3_body_app(str(tmp_path), now)

    assert out["status"] == "silent"
    assert out["app_state_unknown"] is True


def test_silent_note3_reports_unknown_app_state_when_durable_state_is_missing(tmp_path):
    now = time.time()
    boundary = tmp_path / "body/space.json"
    boundary.parent.mkdir(parents=True)
    boundary.write_text(json.dumps({"nodes": [{
        "node": "note3",
        "light": {"consumer_receipt_epoch_s": now - 52 * 86400},
        "wifi_link_rssi": {"consumer_receipt_epoch_s": now - 52 * 86400},
    }]}))

    out = hc.note3_body_app(str(tmp_path), now)

    assert out["status"] == "silent"
    assert out["app_state_unknown"] is True


def test_silent_note3_does_not_mark_a_fresh_durable_state_unknown(tmp_path):
    now = time.time()
    boundary = tmp_path / "body/space.json"
    boundary.parent.mkdir(parents=True)
    boundary.write_text(json.dumps({"nodes": [{
        "node": "note3",
        "light": {"consumer_receipt_epoch_s": now - 52 * 86400},
        "wifi_link_rssi": {"consumer_receipt_epoch_s": now - 52 * 86400},
        "node_state": {"status": "fresh", "observed_at_epoch_s": now - 10,
                       "mode": "ON_COLLECT_ONLY"},
    }]}))

    out = hc.note3_body_app(str(tmp_path), now)

    assert out["status"] == "silent"
    assert out["app_state_unknown"] is False


def test_redmi_ok_without_current_wifi_rssi_carries_presence_note(tmp_path):
    # lux and battery are fresh (ok), but no current Wi-Fi RSSI: the note must say no presence sighting
    now = time.time()
    log = _redmi_log(tmp_path, [(now - 5, "light lux=4.0 accuracy=3"),
                                (now - 5, "battery level=0.84 charging=false")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "ok"
    assert "no presence sighting" in out["note"]


def test_redmi_ok_with_current_wifi_rssi_has_no_presence_note(tmp_path):
    now = time.time()
    log = _redmi_log(tmp_path, [(now - 5, "light lux=4.0 accuracy=3"),
                                (now - 5, "battery level=0.84 charging=false"),
                                (now - 5, "wifi_link_rssi_dbm=-56")])
    out = hc.redmi_summary(str(tmp_path), now, log_path=log)
    assert out["status"] == "ok"
    assert "note" not in out


def test_mac_without_camera_device_is_unknown_not_a_crash(tmp_path, monkeypatch):
    # 2026-11-29: the reachable Mac has no camera device; that is missing input, exit 4.
    no_camera = {"status": "unavailable", "reason_code": "mac_no_camera",
                 "reason": "DeviceNoCamera: Mac has no camera device: nodevice"}
    assert _mac_exit(monkeypatch, tmp_path, no_camera) == 4


def test_note3_summary_exposes_wifi_rssi_from_a_fresh_row(tmp_path):
    # 2026-12-10: the adb sampler reads the Wi-Fi link; the summary must carry it,
    # and a row whose wifi block is not ok must not turn into a number.
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    f.parent.mkdir(parents=True)
    now = time.time()
    base = {"sensors": {"light": {"status": "ok", "values": [0.0, 2300.0, 0.0]},
                        "accelerometer": {"status": "ok", "values": [0, 0, 10]}}}
    f.write_text(json.dumps({**base, "wall_ts": now - 5,
                             "wifi": {"status": "ok", "rssi_dbm": -14}}) + "\n")
    assert hc.note3_summary(str(tmp_path), now)["wifi_rssi_dbm"] == -14
    f.write_text(json.dumps({**base, "wall_ts": now - 5,
                             "wifi": {"status": "no-link", "rssi_dbm": None}}) + "\n")
    assert hc.note3_summary(str(tmp_path), now)["wifi_rssi_dbm"] is None

def test_cmd_phones_unknown_when_body_app_silent_but_sampler_ok(tmp_path, monkeypatch):
    # 2026-12-22 initiative: a silent body app beside a healthy adb sampler no longer
    # by itself forces UNKNOWN; the two paths are reported side by side in the row.
    site = str(tmp_path)
    (tmp_path / "spatial/work/household").mkdir(parents=True)
    (tmp_path / "body").mkdir(parents=True)
    (tmp_path / "body/space.json").write_text(json.dumps({
        "nodes": [{"node": "note3", "node_state": {"status": "stale"},
                   "light": {"consumer_receipt_epoch_s": time.time() - 7000},
                   "wifi_link_rssi": {"consumer_receipt_epoch_s": time.time() - 7000}}]}))
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    now = time.time()
    row = {"wall_ts": now - 5,
           "sensors": {"light": {"status": "ok", "values": [0.0, 2300.0, 0.0]},
                       "accelerometer": {"status": "ok", "values": [0, 0, 10]}},
           "battery": {"level_pct": 50},
           "wifi": {"status": "ok", "rssi_dbm": -14}}
    f.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(hc, "redmi_summary", lambda site, now, log_path=None: {"status": "ok", "lux": 4.0})
    code = hc.main(["phones", "--site", site])
    # note3 ok, redmi10 ok, body app silent -> GREEN (body app does not gate anymore)
    assert code == 0
    out = json.loads((tmp_path / "spatial/work/household/phones.jsonl").read_text().splitlines()[-1])
    assert out["note3"]["status"] == "ok" and out["note3"]["wifi_rssi_dbm"] == -14
    assert out["note3"]["body_app"]["status"] == "silent"
    assert out["redmi10"]["status"] == "ok"


def test_cmd_phones_unknown_when_note3_stale(tmp_path, monkeypatch):
    # note3 stale -> UNKNOWN regardless of body app / redmi10.
    site = str(tmp_path)
    (tmp_path / "spatial/work/household").mkdir(parents=True)
    f = tmp_path / "spatial/work/household/note3_samples_run1.jsonl"
    now = time.time()
    f.write_text(json.dumps({"wall_ts": now - 3600, "sensors": {},
                             "battery": {"level_pct": 50}}) + "\n")
    monkeypatch.setattr(hc, "redmi_summary", lambda site, now, log_path=None: {"status": "ok"})
    code = hc.main(["phones", "--site", site])
    assert code == hc.PHONES_UNKNOWN_EXIT
    out = json.loads((tmp_path / "spatial/work/household/phones.jsonl").read_text().splitlines()[-1])
    assert out["note3"]["status"] == "stale"

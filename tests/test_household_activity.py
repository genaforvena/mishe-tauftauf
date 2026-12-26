"""Household activity: lights, quiet blocks and rhythm are derived; no usable rows is UNKNOWN."""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("household_activity", ROOT / "tools/household_activity.py")
ha = importlib.util.module_from_spec(spec)
sys.modules["household_activity"] = ha
spec.loader.exec_module(ha)

T0 = 1794000000  # fixed UTC instant


def _frames(room, start, stop, luma_at, moving_at, every=45):
    """Ok signature rows; a moving frame alternates the grid so consecutive frames differ."""
    rows = []
    for i, t in enumerate(range(start, stop, every)):
        grid = [(200 if (i % 2 and moving_at(t)) else 0)] * 48
        rows.append({"room": room, "status": "ok", "captured_at_epoch_s": float(t),
                     "mean_luma": luma_at(t), "grid": grid, "grid_h": 6, "grid_w": 8})
    return rows


def _site(tmp_path, sig_rows, audio_rows=()):
    base = tmp_path / "site/spatial/work/household"
    base.mkdir(parents=True)
    (base / "signatures.jsonl").write_text("".join(json.dumps(r) + "\n" for r in sig_rows))
    (base / "audio.jsonl").write_text("".join(json.dumps(r) + "\n" for r in audio_rows))
    return tmp_path / "site", base


def test_lamp_off_is_lights_out_and_moving_frames_are_not_quiet():
    lamp_off = T0 + 3000
    lr = _frames("living room", T0, lamp_off + 6 * 3600, lambda t: 80 if t < lamp_off else 40,
                 moving_at=lambda t: t < T0 + 2000)
    recs, times = ha.frame_records(lr)
    events = ha.luma_events(recs, times)
    offs = [e for e in events if e["kind"] == "off"]
    assert len(offs) == 1 and abs(offs[0]["t"] - lamp_off) <= ha.EVENT_GAP
    summary = ha.summarize((recs, times), ([], []))
    assert summary["lights_out_utc"] == ha.hhmm(offs[0]["t"])
    # Moving frames before T0+2000 are activity, not quiet; the quiet tail is.
    quiet = summary["longest_quiet_block_living_room"]
    assert quiet is not None and quiet["from_utc"] >= ha.hhmm(T0 + 2000 + ha.ACT_WINDOW)


def test_lamp_events_are_seen_at_the_live_170s_camera_cadence():
    # The living-room webcam duty runs every 150 s (about 170 s per retained frame). The
    # old 2/3/4 frame-count minimums stopped detecting any lamp step when the cadence
    # dropped: the 180 s "now" window held one frame and the 600 s "ahead" window three,
    # so "lights out" froze on the last dense-cadence night (2026-11-10) for 44 days.
    lamp_off = T0 + 3000
    lr = _frames("living room", T0, lamp_off + 6 * 3600, lambda t: 80 if t < lamp_off else 40,
                 moving_at=lambda t: False, every=170)
    recs, times = ha.frame_records(lr)
    events = ha.luma_events(recs, times)
    offs = [e for e in events if e["kind"] == "off"]
    assert len(offs) == 1 and abs(offs[0]["t"] - lamp_off) <= 2 * 170
    summary = ha.summarize((recs, times), ([], []))
    assert summary["lights_out_utc"] == ha.hhmm(offs[0]["t"])


def test_a_gap_still_suppresses_lamp_events_at_the_live_cadence():
    # Same 170 s cadence, but frames are missing across the lamp-off: sparse delivery must
    # not turn the step into a lamp event just because the sample minimum is lower.
    lamp_off = T0 + 3000
    rows = _frames("living room", T0, lamp_off + 6 * 3600, lambda t: 80 if t < lamp_off else 40,
                   moving_at=lambda t: False, every=170)
    rows = [r for r in rows if not (lamp_off - 900 < r["captured_at_epoch_s"] < lamp_off + 900)]
    recs, times = ha.frame_records(rows)
    assert ha.luma_events(recs, times) == []


def test_first_activity_after_lights_out_ignores_the_lamp_transient():
    lamp_off = T0 + 3000
    # The grid churns for 1000 s right after the lamp goes off (the transient). The first
    # activity reported must come after the 600 s window has passed, not at the first churn.
    lr = _frames("living room", T0, lamp_off + 6 * 3600, lambda t: 80 if t < lamp_off else 40,
                 moving_at=lambda t: lamp_off <= t < lamp_off + 1000)
    recs, times = ha.frame_records(lr)
    summary = ha.summarize((recs, times), ([], []))
    first = summary["first_activity_after_lights_out_utc"]
    assert first is not None
    assert first > ha.hhmm(lamp_off + ha.ACT_WINDOW)


def test_missing_parts_read_unknown_in_the_rhythm_line():
    line = ha.rhythm_line(ha.summarize(([], []), ([], [])))
    assert "lights out UNKNOWN" in line and "longest quiet block UNKNOWN" in line
    assert "provisional" in line.lower()


def test_summary_carries_the_nights_absolute_date():
    lamp_off = T0 + 3000
    lr = _frames("living room", T0, lamp_off + 6 * 3600, lambda t: 80 if t < lamp_off else 40,
                 moving_at=lambda t: t < T0 + 2000)
    recs, times = ha.frame_records(lr)
    summary = ha.summarize((recs, times), ([], []))
    assert summary["lights_out_iso"].startswith(ha.iso_utc(lamp_off)[:10])


def test_rhythm_line_dates_an_old_night_as_days_ago():
    from datetime import datetime, timezone
    summary = {"lights_out_utc": "02:44Z", "lights_out_iso": "2026-11-10T02:44:41+00:00",
               "first_activity_after_lights_out_utc": "08:53Z",
               "longest_quiet_block_living_room": {"from_utc": "02:53Z", "to_utc": "08:52Z", "minutes": 358}}
    now = datetime(2026, 11, 20, 4, 11, tzinfo=timezone.utc).timestamp()
    line = ha.rhythm_line(summary, now)
    assert "lights out 02:44Z on 2026-11-10 (10d ago)" in line
    assert "longest quiet block 02:53Z to 08:52Z (358 min)" in line


def test_rhythm_line_of_today_says_today():
    from datetime import datetime, timezone
    summary = {"lights_out_utc": "02:44Z", "lights_out_iso": "2026-11-20T02:44:41+00:00"}
    now = datetime(2026, 11, 20, 4, 11, tzinfo=timezone.utc).timestamp()
    assert "lights out 02:44Z on 2026-11-20 (today)" in ha.rhythm_line(summary, now)


def test_rhythm_line_dates_the_previous_calendar_night_as_last_night():
    # Live 2026-12-25 02:45Z: lights out at 17:20Z on Dec 24 is last night even though
    # it is within 24 hours; "today" means the same calendar date.
    from datetime import datetime, timezone
    summary = {"lights_out_utc": "17:20Z", "lights_out_iso": "2026-12-24T17:20:00+00:00"}
    now = datetime(2026, 12, 25, 2, 45, tzinfo=timezone.utc).timestamp()
    assert "lights out 17:20Z on 2026-12-24 (last night)" in ha.rhythm_line(summary, now)


def test_rhythm_line_calls_the_live_5h_old_lights_out_last_night():
    # Live 2026-12-26 01:18Z: lights out 19:42Z on Dec 25 is 5.6 h old, not "1d ago".
    from datetime import datetime, timezone
    summary = {"lights_out_utc": "19:42Z", "lights_out_iso": "2026-12-25T19:42:00+00:00"}
    now = datetime(2026, 12, 26, 1, 18, tzinfo=timezone.utc).timestamp()
    assert "lights out 19:42Z on 2026-12-25 (last night)" in ha.rhythm_line(summary, now)


def test_rhythm_line_calls_a_previous_day_older_than_24h_days_ago():
    from datetime import datetime, timezone
    summary = {"lights_out_utc": "17:20Z", "lights_out_iso": "2026-12-24T17:20:00+00:00"}
    now = datetime(2026, 12, 25, 23, 0, tzinfo=timezone.utc).timestamp()
    line = ha.rhythm_line(summary, now)
    assert "lights out 17:20Z on 2026-12-24 (1d ago)" in line
    assert "last night" not in line


def test_rhythm_line_with_unusable_date_makes_no_new_claim():
    summary = {"lights_out_utc": "02:44Z", "lights_out_iso": "not-a-date"}
    assert "lights out 02:44Z;" in ha.rhythm_line(summary, T0)


def test_summary_dates_the_longest_quiet_block():
    from datetime import datetime
    lamp_off = T0 + 3000
    lr = _frames("living room", T0, lamp_off + 6 * 3600, lambda t: 80 if t < lamp_off else 40,
                 moving_at=lambda t: t < T0 + 2000)
    recs, _ = ha.frame_records(lr)
    quiet = ha.summarize((recs, []), ([], []))["longest_quiet_block_living_room"]
    assert quiet["from_iso"] and quiet["to_iso"]
    assert ha.hhmm(datetime.fromisoformat(quiet["from_iso"]).timestamp()) == quiet["from_utc"]
    assert ha.hhmm(datetime.fromisoformat(quiet["to_iso"]).timestamp()) == quiet["to_utc"]


def test_rhythm_line_dates_a_quiet_block_from_a_different_night():
    from datetime import datetime, timezone
    summary = {"lights_out_utc": "02:44Z", "lights_out_iso": "2026-11-10T02:44:41+00:00",
               "first_activity_after_lights_out_utc": "08:53Z",
               "longest_quiet_block_living_room": {
                   "from_utc": "18:02Z", "to_utc": "10:41Z", "minutes": 999,
                   "from_iso": "2026-11-22T18:02:26+00:00", "to_iso": "2026-11-23T10:41:32+00:00"}}
    now = datetime(2026, 11, 29, 23, 30, tzinfo=timezone.utc).timestamp()
    line = ha.rhythm_line(summary, now)
    assert "lights out 02:44Z on 2026-11-10 (19d ago)" in line
    assert ("longest quiet block 18:02Z on 2026-11-22 to 10:41Z on 2026-11-23 "
            "(999 min; 7d ago)") in line
    assert "))" not in line


def test_rhythm_line_keeps_an_undated_or_unreadable_quiet_block_time_only():
    summary = {"lights_out_utc": "02:44Z", "lights_out_iso": "not-a-date",
               "longest_quiet_block_living_room": {
                   "from_utc": "18:02Z", "to_utc": "10:41Z", "minutes": 999,
                   "from_iso": "not-a-date", "to_iso": "also-not-a-date"}}
    line = ha.rhythm_line(summary, T0)
    assert "lights out 02:44Z;" in line
    assert "longest quiet block 18:02Z to 10:41Z (999 min)" in line
    assert "2026-" not in line


def test_sound_is_bucketed_by_utc_hour_of_day():
    import datetime
    day0 = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
    day1 = day0 + 86400
    rows = [{"t": day0 + k, "room": "livingroom", "rms": v} for k, v in ((0, 100), (30, 300), (60, 500))]
    rows.append({"t": day1, "room": "livingroom", "rms": 700})
    rows.append({"t": "bad", "room": "livingroom", "rms": 1})
    out = ha.sound_by_hour(rows)
    hour = f"{ha.time.gmtime(day0).tm_hour:02d}"
    assert out["livingroom"][hour] == {"samples": 4, "median_rms": 400.0, "days": 2}


def test_no_usable_rows_returns_none_and_main_exits_unknown(tmp_path):
    site, base = _site(tmp_path, [{"room": "living room", "status": "blind"}])
    assert ha.build([{"room": "living room", "status": "blind"}], [], 0.0) is None
    assert ha.main(["--site", str(site)]) == 1
    assert not (base / "activity.json").exists()


def test_main_writes_activity_json_atomically_and_exits_zero(tmp_path):
    lr = _frames("living room", T0, T0 + 4000, lambda t: 60, moving_at=lambda t: False)
    site, base = _site(tmp_path, lr, [{"t": T0, "room": "livingroom", "rms": 120}])
    assert ha.main(["--site", str(site)]) == 0
    report = json.loads((base / "activity.json").read_text())
    assert report["rooms"]["living room"]["ok_samples"] == len(lr)
    assert "bedroom" not in report["rooms"]
    assert report["sound_by_hour"]["livingroom"]
    assert not (base / "activity.json.tmp").exists()


def test_main_prints_the_rhythm_line_with_its_age(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timezone
    now = datetime(2026, 11, 20, 4, 11, tzinfo=timezone.utc).timestamp()
    summary = {"lights_out_utc": "02:44Z", "lights_out_iso": "2026-11-10T02:44:41+00:00",
               "first_activity_after_lights_out_utc": "08:53Z"}
    monkeypatch.setattr(ha.time, "time", lambda: now)
    monkeypatch.setattr(ha, "build", lambda *a, **k: {"summary": summary})
    site = tmp_path / "site"
    site.mkdir()
    assert ha.main(["--site", str(site)]) == 0
    assert "lights out 02:44Z on 2026-11-10 (10d ago)" in capsys.readouterr().out


def test_household_activity_duty_is_declared_with_bounded_timing():
    manifest = json.loads((ROOT / "duties.json").read_text())
    item = next(d for d in manifest["duties"] if d["name"] == "household-activity")
    assert item["resolver"] == "senses"
    assert item["command"][1] == "{repo}/tools/household_activity.py"
    assert item["command"][-2:] == ["--site", "{home}"]
    assert item["every"] == 600 and item["max_age"] >= item["every"] + item["timeout"]
    assert item["max_age"] <= 6 * item["every"]


def test_unobserved_gap_is_unknown_and_never_part_of_a_quiet_block():
    # Still frames, then a 2 h hole (camera unreachable), then still frames again.
    part1 = _frames("living room", T0, T0 + 3000, lambda t: 40, moving_at=lambda t: False)
    part2 = _frames("living room", T0 + 3000 + 7200, T0 + 3000 + 7200 + 3000, lambda t: 40,
                    moving_at=lambda t: False)
    recs, times = ha.frame_records(part1 + part2)
    gaps = ha.unobserved_gaps(times)
    assert len(gaps) == 1 and 7200 <= gaps[0][1] - gaps[0][0] <= 7200 + 45
    summary = ha.summarize((recs, times), ([], []))
    assert summary["unknown_intervals"]["living room"][0]["minutes"] == 120
    quiet = summary["longest_quiet_block_living_room"]
    # Neither part alone is a 10-minute run across the hole: the quiet block must not span the gap.
    assert quiet is None or (ha.hhmm(gaps[0][0]) >= quiet["to_utc"] or quiet["from_utc"] >= ha.hhmm(gaps[0][1]))
    assert "UNKNOWN" in ha.gap_text(summary)


def test_operator_blind_interval_is_tagged_unknown_with_null_start(tmp_path):
    lr = _frames("living room", T0, T0 + 3000, lambda t: 40, moving_at=lambda t: False)
    blind = [{"room": "living room", "from_utc": None, "to_utc": "09:34Z", "minutes": None,
              "reason": "camera blind"}]
    report = ha.build(lr, [], float(T0 + 3000), blind)
    spans = report["summary"]["unknown_intervals"]["living room"]
    assert spans == blind and report["summary"]["unknown_intervals"]["bedroom"] == []
    assert ha.operator_blind(tmp_path) == []


def test_night_lights_out_is_not_the_last_daytime_lamp_off():
    # Night: off at 23:58, the lamp comes back on at 10:13 (10 h dark run). Day: a short
    # on/off pair and a later daytime off. The last off of the day must not be the night.
    night_off = T0
    events = [
        {"t": night_off, "kind": "off"},
        {"t": night_off + 4 * 3600, "kind": "off"},
        {"t": night_off + 10 * 3600 + 15 * 60, "kind": "on"},
        {"t": night_off + 11 * 3600 + 24 * 60, "kind": "off"},
        {"t": night_off + 11 * 3600 + 40 * 60, "kind": "on"},
        {"t": night_off + 11 * 3600 + 56 * 60, "kind": "off"},
        {"t": night_off + 12 * 3600 + 12 * 60, "kind": "off"},
    ]
    assert ha.night_lights_out(events) == night_off


def test_night_lights_out_is_unknown_without_a_closed_dark_run():
    # Only a short daytime dark run closes; nothing reaches four hours: UNKNOWN, not the last off.
    events = [{"t": T0, "kind": "off"}, {"t": T0 + 1200, "kind": "on"}, {"t": T0 + 2400, "kind": "off"}]
    assert ha.night_lights_out(events) is None


def test_visit_window_tags_guests_and_is_unknown_when_unreadable(tmp_path):
    from datetime import datetime, timezone
    now = datetime(2026, 11, 7, 18, 0, tzinfo=timezone.utc).timestamp()
    (tmp_path).mkdir(exist_ok=True)
    assert ha.visit_window(tmp_path, now) == {"guests_present": False, "source": "none"}
    (tmp_path / "visit.json").write_text(json.dumps({
        "start_utc": "2026-11-07T17:00:00+00:00", "end_utc": "2026-11-08T01:00:00+00:00",
        "note": "guests"}))
    tagged = ha.visit_window(tmp_path, now)
    assert tagged["guests_present"] is True and tagged["source"] == "visit.json"
    (tmp_path / "visit.json").write_text("{not json")
    assert ha.visit_window(tmp_path, now)["guests_present"] is None


def test_labelled_cleaning_leaves_the_rhythm_but_stays_visible(tmp_path):
    # A vacuum stretch (lamp-free, busy frames) must not read as the household's evening.
    cleaning = [{"start": float(T0 + 1500), "end": float(T0 + 2400), "note": "robot vacuum"}]
    lr = _frames("living room", T0, T0 + 3000, lambda t: 40, moving_at=lambda t: T0 + 1500 <= t <= T0 + 2400)
    audio = [{"t": float(T0 + 1800), "room": "livingroom", "rms": 900.0},
             {"t": float(T0 + 100), "room": "livingroom", "rms": 50.0}]
    report = ha.build(lr, audio, float(T0 + 3000), cleaning=cleaning, cleaning_status="ok")
    summary = report["summary"]
    assert summary["labelled_cleaning"] == [{"from_utc": ha.hhmm(T0 + 1500), "to_utc": ha.hhmm(T0 + 2400),
                                             "minutes": 15, "note": "robot vacuum"}]
    assert report["cleaning_status"] == "ok"
    assert summary["unknown_intervals"]["living room"] == []  # labelled, not UNKNOWN
    sound = report["sound_by_hour"]["livingroom"]
    assert sum(h["samples"] for h in sound.values()) == 1  # the 50.0 row only
    assert all(h["median_rms"] == 50.0 for h in sound.values())


def test_cleaning_file_absent_or_unreadable_is_reported_not_applied(tmp_path):
    base = tmp_path
    assert ha.cleaning_windows(base) == ([], "none")
    (base / "cleaning.json").write_text("{not json")
    assert ha.cleaning_windows(base) == ([], "unreadable")
    (base / "cleaning.json").write_text(json.dumps([{"start_utc": "2026-11-07T17:00:00+00:00",
                                                     "end_utc": "2026-11-07T17:30:00+00:00", "note": "x"}]))
    windows, status = ha.cleaning_windows(base)
    assert status == "ok" and len(windows) == 1


def test_night_candidate_needs_both_rooms_settled_for_the_run(tmp_path):
    # Bedroom quiet all night, living room quiet only until T0+1800: the candidate must not start
    # before the living room is quiet too, and must end where either room stops being settled.
    br = _frames("bedroom", T0, T0 + 5400, lambda t: 30, moving_at=lambda t: False)
    lr = _frames("living room", T0, T0 + 5400, lambda t: 40,
                 moving_at=lambda t: t < T0 + 1800)
    lall, ltimes = ha.frame_records(lr)
    brecs, _ = ha.frame_records(br)
    runs_ = ha.both_rooms_settled_runs(lall, ltimes, brecs)
    assert runs_, "a 30 min settled run with both rooms quiet must be reported"
    assert runs_[0][0] >= T0 + 1800 + ha.ACT_WINDOW


def test_buckets_carry_absolute_date_so_a_stale_label_is_not_read_as_now():
    # Frames from the previous UTC day: the bucket label alone (e.g. "14:15Z") is ambiguous.
    day_before = T0 - 86400
    rows = _frames("bedroom", day_before, day_before + 3600, lambda t: 40.0, lambda t: True)
    report = ha.build(rows, [], now=float(T0))
    buckets = report["rooms"]["bedroom"]["buckets"]
    assert buckets and all(b["utc_iso"].startswith(ha.datetime.datetime.fromtimestamp(
        day_before, ha.datetime.timezone.utc).strftime("%Y-%m-%d")) for b in buckets)
    assert report["frame_age_s"] > 80000  # newest frame ~1 h into the old day
    assert report["newest_frame_utc"].startswith("2026-")


def test_fresh_frames_have_small_age_and_future_rows_have_negative_age():
    fresh = _frames("living room", T0 - 120, T0 - 30, lambda t: 40.0, lambda t: True)
    assert 0 < ha.build(fresh, [], now=float(T0))["frame_age_s"] < 300
    future = _frames("living room", T0 + 600, T0 + 900, lambda t: 40.0, lambda t: True)
    assert ha.build(future, [], now=float(T0))["frame_age_s"] < 0


def test_per_room_newest_frame_stamps_name_the_room_that_supplied_the_frame():
    lr = _frames("living room", T0 - 120, T0 - 30, lambda t: 40.0, lambda t: True)
    br = _frames("bedroom", T0 - 86400, T0 - 86000, lambda t: 30.0, lambda t: False)
    report = ha.build(lr + br, [], now=float(T0))
    by_room = report["newest_frame_by_room"]
    lr_times = [r["captured_at_epoch_s"] for r in lr]
    br_times = [r["captured_at_epoch_s"] for r in br]
    assert by_room["living room"] == ha.iso_utc(max(lr_times))
    assert by_room["bedroom"] == ha.iso_utc(max(br_times))
    assert report["newest_frame_utc"] == by_room["living room"]


def test_per_room_newest_frame_stamp_is_null_when_a_room_has_no_usable_frames():
    lr = _frames("living room", T0 - 120, T0 - 30, lambda t: 40.0, lambda t: True)
    report = ha.build(lr, [], now=float(T0))
    assert report["newest_frame_by_room"]["bedroom"] is None
    assert report["newest_frame_by_room"]["living room"] == report["newest_frame_utc"]

def test_dark_flat_ok_frames_are_never_usable_activity():
    rows = _frames("bedroom", T0, T0 + 600, lambda t: 0.0, moving_at=lambda t: False)
    for r in rows:
        r["dark_flat"] = True
    assert ha.load_frames(rows) == {"living room": [], "bedroom": []}
    report = ha.build(_frames("living room", T0, T0 + 300, lambda t: 40, moving_at=lambda t: False) + rows, [], now=float(T0 + 600))
    assert "bedroom" not in report["rooms"]
    assert report["newest_frame_by_room"]["bedroom"] is None

def test_near_black_ok_frames_below_dark_luma_are_never_usable_activity():
    # Live 2026-12-13 06:19Z: bedroom dawn frame luma 2.29, stdev 3.06, so
    # dark_flat (luma < 4 AND stdev < 3) was False and the frame fed buckets
    # and the newest-frame stamp while the map read no usable image under 4.
    rows = _frames("bedroom", T0, T0 + 600, lambda t: 2.29, moving_at=lambda t: False)
    assert all(r.get("dark_flat") is not True for r in rows)
    assert ha.load_frames(rows) == {"living room": [], "bedroom": []}
    report = ha.build(_frames("living room", T0, T0 + 300, lambda t: 40, moving_at=lambda t: False) + rows, [], now=float(T0 + 600))
    assert "bedroom" not in report["rooms"]
    assert report["newest_frame_by_room"]["bedroom"] is None

def test_dim_frames_never_certify_quiet_or_settled():
    # Retained bedroom dim mode (luma ~5, not dark_flat): pair change p99 2.6, so QUIET
    # held tautologically. A still dim stretch must not become settled/quiet evidence,
    # while an equally still observable stretch (luma 40) still does.
    dim_br = _frames("bedroom", T0, T0 + 3600, lambda t: 5.0, moving_at=lambda t: False)
    brecs, btimes = ha.frame_records(dim_br)
    summary = ha.summarize(([], []), (brecs, btimes))
    assert summary["settled_for_night"] == []
    assert summary["thresholds"]["quiet_min_luma"] == ha.QUIET_MIN_LUMA
    dim_lr = _frames("living room", T0, T0 + 3600, lambda t: 16.0, moving_at=lambda t: False)
    lrecs, ltimes = ha.frame_records(dim_lr)
    assert ha.summarize((lrecs, ltimes), ([], []))["longest_quiet_block_living_room"] is None
    assert ha.both_rooms_settled_runs(lrecs, ltimes, brecs) == []
    bright_br = _frames("bedroom", T0, T0 + 3600, lambda t: 40.0, moving_at=lambda t: False)
    bb, bt = ha.frame_records(bright_br)
    assert ha.summarize(([], []), (bb, bt))["settled_for_night"]

def test_dim_pairs_never_feed_bucket_or_trailing_activity():
    # Retained replay 2026-12-15: 24.2% of living-room pairs touch a frame under
    # luma 20. Their change is a floor reading, so buckets count them as dim_pairs
    # and take their median only from measurable pairs; an all-dim bucket's
    # activity is None, not a stillness number. A mixed bucket keeps its
    # measurable pairs only, even when its mean luma reads above the floor.
    dim = _frames("living room", T0, T0 + 900, lambda t: 5.0, moving_at=lambda t: True)
    series = ha.buckets(dim)
    assert series and all(b["activity"] is None and b.get("dim_pairs", 0) > 0
                           and b["frame_pairs"] == 0 for b in series)
    recs, _ = ha.frame_records(dim)
    assert all(r["change"] is None and r["activity"] is None for r in recs)
    mixed = _frames("living room", T0, T0 + 900,
                    lambda t: 5.0 if t < T0 + 450 else 80.0, moving_at=lambda t: True)
    for b in ha.buckets(mixed):
        if b["activity"] is not None:
            assert b["frame_pairs"] >= 3 and b["activity"] > 0.1
    assert any(b.get("dim_pairs") for b in ha.buckets(mixed))
    bright = ha.buckets(_frames("living room", T0, T0 + 900, lambda t: 80.0,
                                 moving_at=lambda t: True))
    assert bright and all(b["activity"] is not None and "dim_pairs" not in b for b in bright)


def _dark(room, start, stop, every=300):
    """Rows the camera delivered that cannot be used: ok frames flagged dark_flat."""
    return [{"room": room, "status": "ok", "dark_flat": True, "captured_at_epoch_s": float(t),
             "mean_luma": 0.3, "grid": [0] * 48, "grid_h": 6, "grid_w": 8}
            for t in range(start, stop, every)]


def test_gap_class_reads_the_rows_the_camera_delivered():
    bright = _frames("bedroom", T0, T0 + 600, lambda t: 60, moving_at=lambda t: False)
    rows = bright + _dark("bedroom", T0 + 3600, T0 + 7200) + \
        [{"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
          "captured_at_epoch_s": float(T0 + 9000)}]
    arrived = ha.arrived_rows(rows, "bedroom")
    assert ha.gap_class(T0 + 600, T0 + 3000, arrived) == ("silent", 0)
    assert ha.gap_class(T0 + 3600, T0 + 7200, arrived) == ("dark", 11)  # rows at 3900..6900
    assert ha.gap_class(T0 + 7200, T0 + 9000, arrived) == ("unreachable", 1)  # the row says mac_unreachable
    # A blind row is named blind, not lumped with a failed upload.
    blind = [{"room": "bedroom", "status": "blind", "captured_at_epoch_s": float(T0 + 9500)}]
    assert ha.gap_class(T0 + 8900, T0 + 9900, arrived + blind) == ("attempted", 2)
    assert ha.gap_class(T0 + 9200, T0 + 9900, arrived + blind) == ("blind", 1)
    # A row outside the span never classifies it, and another room's rows are ignored.
    assert ha.gap_class(T0 + 7200, T0 + 8000, arrived) == ("silent", 0)
    assert ha.arrived_rows(rows, "living room") == []


def test_dark_gap_is_named_dark_not_unreachable_in_the_summary():
    # Live 2026-12-19: bedroom usable frames stop at 21:03Z and dark rows keep arriving.
    # The retained span must say the camera delivered and the room was dark.
    usable = _frames("bedroom", T0, T0 + 600, lambda t: 60, moving_at=lambda t: False)
    rows = usable + _dark("bedroom", T0 + 3600, T0 + 7200)
    report = ha.build(rows, [], float(T0 + 7200))
    spans = report["summary"]["unknown_intervals"]["bedroom"]
    dark = [s for s in spans if s["class"] == "dark"]
    assert len(dark) == 1 and dark[0]["arrived"] == 12
    assert "dark, not unreachable" in dark[0]["reason"]
    assert "too dark" in dark[0]["reason"]
    text = ha.gap_text(report["summary"])
    assert "bedroom 1 UNKNOWN gap(s) (1 dark)" in text
    assert "camera unreachable or blind" not in text


def test_no_camera_gap_is_not_called_host_unreachable():
    # Live 2026-12-22: the bedroom Mac answered ssh again at 09:47Z but reported
    # "Mac has no camera device: nodevice" (mac_no_camera). The room summary must
    # say the host answered without a camera, not that it could not be reached.
    usable = _frames("bedroom", T0, T0 + 600, lambda t: 60, moving_at=lambda t: False)
    rows = usable + [
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_no_camera",
         "captured_at_epoch_s": float(T0 + 1200)}]
    arrived = ha.arrived_rows(rows, "bedroom")
    assert ha.gap_class(T0 + 600, T0 + 1200, arrived) == ("no_camera", 1)
    report = ha.build(rows, [], float(T0 + 1300))
    spans = report["summary"]["unknown_intervals"]["bedroom"]
    no_cam = [s for s in spans if s["class"] == "no_camera"]
    assert len(no_cam) == 1
    assert "no camera device" in no_cam[0]["reason"]
    assert "camera host unreachable" not in no_cam[0]["reason"]
    text = ha.gap_text(report["summary"])
    assert "1 camera device unavailable" in text
    assert "camera host unreachable" not in text


def test_silent_gap_keeps_unreachable_and_the_open_tail_is_listed():
    # Frames stop for good: no row arrives after the last usable frame, so the open span
    # to now is the honest UNKNOWN, and it must be listed (it used to be invisible).
    usable = _frames("bedroom", T0, T0 + 600, lambda t: 60, moving_at=lambda t: False)
    report = ha.build(usable, [], float(T0 + 600 + 3600))
    spans = report["summary"]["unknown_intervals"]["bedroom"]
    assert len(spans) == 1 and spans[0]["class"] == "silent" and spans[0].get("open") is True
    assert "camera unreachable or blind" in spans[0]["reason"]
    assert "bedroom 1 UNKNOWN gap(s) (1 camera unreachable or blind)" in ha.gap_text(report["summary"])


def test_open_tail_splits_dark_delivery_from_a_later_silence():
    usable = _frames("bedroom", T0, T0 + 600, lambda t: 60, moving_at=lambda t: False)
    rows = usable + _dark("bedroom", T0 + 600, T0 + 3000)
    report = ha.build(rows, [], float(T0 + 3000 + 3600))
    spans = report["summary"]["unknown_intervals"]["bedroom"]
    assert [s["class"] for s in spans] == ["dark", "silent"]
    assert spans[0].get("open") is None and spans[1].get("open") is True


def test_a_span_crossing_midnight_carries_the_day_it_ended():
    # Live 2026-12-19: "17:45Z to 16:39Z" was a 1374-minute unreachable span, but the pair
    # reverses across midnight and nothing said which day either clock was on.
    import datetime
    start = datetime.datetime(2026, 12, 18, 17, 45, tzinfo=datetime.timezone.utc).timestamp()
    rows = [{"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
             "captured_at_epoch_s": start + 600}]
    span = ha.span_segments(start, start + 1374 * 60, rows)[0]
    assert span["from_utc"] == "17:45Z"
    assert span["to_utc"] == "2026-12-19 16:39Z"
    assert span["minutes"] == 1374
    same_day = ha.span_segments(start, start + 600, rows)[0]
    assert same_day["from_utc"] == "17:45Z" and same_day["to_utc"] == "17:55Z"

"""Map renderer: activity and phone evidence are dated; stale, undated, future or missing is never current."""
import datetime
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("map_render", ROOT / "tools/map_render.py")
mr = importlib.util.module_from_spec(spec)
sys.modules["map_render"] = mr
spec.loader.exec_module(mr)

UTC = datetime.timezone.utc


def _now():
    return datetime.datetime.now(UTC)


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _site(tmp_path, activity=None, phones=None):
    site = tmp_path / "site"
    hh = site / "spatial/work/household"
    hh.mkdir(parents=True)
    (hh / "labels.tsv").write_text("")
    if activity is not None:
        (hh / "activity.json").write_text(json.dumps(activity))
    if phones is not None:
        (hh / "phones.jsonl").write_text("".join(json.dumps(r) + "\n" for r in phones))
    return site


def _activity(room_buckets, generated=None):
    rooms = {}
    for room, buckets in room_buckets.items():
        rooms[room] = {"buckets": buckets, "usable_buckets": sum(b.get("activity") is not None for b in buckets)}
    return {"generated_utc": generated or _iso(_now()), "rooms": rooms}


def _bucket(when, activity=0.05, luma=70.0, with_iso=True):
    b = {"utc": when.strftime("%H:%MZ"), "activity": activity, "mean_luma": luma}
    if with_iso:
        b["utc_iso"] = _iso(when)
    return b


def _render(site):
    assert mr.main(["--site", str(site)]) == 0
    state = json.loads((site / "senses/map/map-state.json").read_text())
    svg = (site / "senses/map/apartment-map.svg").read_text()
    return state, svg


def test_parse_iso_accepts_utc_z_suffix():
    expected = datetime.datetime(2026, 12, 5, 5, 10, tzinfo=UTC)
    assert mr.parse_iso("2026-12-05T05:10:00Z") == expected


def test_fresh_bucket_is_current_and_cited(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({"bedroom": [_bucket(now - datetime.timedelta(minutes=20), 0.09)]}))
    state, svg = _render(site)
    act = state["room_activity"]["bedroom"]
    assert act["state"] == "current"
    assert act["activity"] == 0.09
    assert "activity 0.090" in svg
    evidence = json.dumps(state["markers"])
    assert "camera busiest room bedroom" in evidence
    assert "newest usable bucket 5 min old" in evidence


def test_clock_skew_bucket_is_not_described_as_negative_age(tmp_path):
    now = _now().replace(microsecond=0)
    site = _site(tmp_path, _activity({"bedroom": [_bucket(now + datetime.timedelta(seconds=45), 0.09)]}))
    state, _ = _render(site)
    assert state["room_activity"]["bedroom"]["state"] == "current"
    evidence = json.dumps(state["markers"])
    assert "newest usable bucket less than 1 min in future" in evidence
    assert "-1 min old" not in evidence

def test_sub_minute_busiest_bucket_age_says_seconds_not_zero_min(tmp_path):
    now = _now().replace(microsecond=0)
    site = _site(tmp_path, _activity({"bedroom": [_bucket(now - datetime.timedelta(seconds=20), 0.09)]}))
    state, _ = _render(site)
    evidence = json.dumps(state["markers"])
    assert re.search(r"newest usable bucket [0-9]+ s old", evidence)

def test_closed_bucket_age_counts_from_coverage_end_not_start(tmp_path):
    # Live 2027-01-01 13:01Z: the 12:30 bucket (window 12:30-12:45) is 31 min past its
    # start but only 16 min past its window end while the 12:45 bucket waits for the
    # next producer run. Measuring from the window end keeps it current, not stale.
    now = _now()
    site = _site(tmp_path, _activity({"living room": [
        _bucket(now - datetime.timedelta(minutes=31), 0.02)]}))
    state, _ = _render(site)
    act = state["room_activity"]["living_room"]
    assert act["state"] == "current"
    assert 15 * 60 <= act["age_s"] <= 17 * 60


def test_open_bucket_covering_now_is_current_with_zero_age(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({"living room": [
        _bucket(now - datetime.timedelta(minutes=5), 0.02)]}))
    state, _ = _render(site)
    act = state["room_activity"]["living_room"]
    assert act["state"] == "current"
    assert act["age_s"] == 0.0


def test_bucket_window_ended_past_freshness_is_historical(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({"bedroom": [
        _bucket(now - datetime.timedelta(minutes=46), 0.02)]}))
    state, _ = _render(site)
    act = state["room_activity"]["bedroom"]
    assert act["state"] == "historical"
    assert "newest usable bucket 31 min old" in act["reason"]


def test_historical_bucket_age_bands_to_hours_not_minutes(tmp_path):
    # 524 min live 06:43Z read beside the bedroom tile's `8 h`: same bucket, two units.
    now = _now()
    site = _site(tmp_path, _activity({"bedroom": [_bucket(now - datetime.timedelta(minutes=524), 0.09)]}))
    state, _ = _render(site)
    reason = state["room_activity"]["bedroom"]["reason"]
    assert "newest usable bucket 8 h old" in reason
    assert "524 min old" not in reason
    assert "0 min old" not in reason

def test_recent_frame_second_age_says_seconds_not_zero_min(tmp_path):
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["newest_frame_by_room"] = {"bedroom": _iso(now - datetime.timedelta(seconds=20))}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    reason = state["room_activity"]["bedroom"]["reason"]
    # The render reads its own clock a moment after `now` was taken, so the frame's age can
    # cross the next second boundary (20 s -> 21 s) between setup and render.
    assert re.search(r"camera frame recent, newest (20|21) s old, but no usable activity bucket", reason)
    assert "0 min old" not in reason


def test_floor_luma_bucket_is_marked_dim_not_still(tmp_path):
    # At the sensor floor a low activity number is unmeasurable motion, not a still room:
    # the state says so and the svg footer carries the caveat beside the activity number.
    now = _now()
    site = _site(tmp_path, _activity({"living room": [_bucket(now - datetime.timedelta(minutes=5), 0.001, luma=16.9)]}))
    state, svg = _render(site)
    living = state["room_activity"]["living_room"]
    assert living["dim"] is True
    assert "mean luma 16.9 below 20" in living["reason"]
    assert "dim: motion unmeasurable at this luma" in svg


def test_lit_bucket_is_not_marked_dim(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({"living room": [_bucket(now - datetime.timedelta(minutes=5), 0.02, luma=70.0)]}))
    state, svg = _render(site)
    assert "dim" not in state["room_activity"]["living_room"]
    assert "dim: motion unmeasurable" not in svg

def test_postfix_mixed_bucket_not_marked_dim(tmp_path):
    # Post-fix bucket with measurable frame_pairs + dim_pairs, mean luma dragged
    # under DIM_LUMA by dim frames: activity rests on measurable pairs, not dim.
    now = _now()
    b = _bucket(now - datetime.timedelta(minutes=5), 0.02, luma=12.0)
    b["frame_pairs"] = 5
    b["dim_pairs"] = 3
    site = _site(tmp_path, _activity({"living room": [b]}))
    state, svg = _render(site)
    assert "dim" not in state["room_activity"]["living_room"]
    assert "dim: motion unmeasurable" not in svg


def test_previous_day_bucket_is_historical_not_busiest_now(tmp_path):
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    site = _site(tmp_path, _activity({"bedroom": [_bucket(yesterday, 0.2)]}))
    state, svg = _render(site)
    act = state["room_activity"]["bedroom"]
    assert act["state"] == "historical"
    assert "historical 0.200" in svg and "not current" in svg
    assert "activity 0.200" not in svg
    evidence = json.dumps(state["markers"])
    assert "camera busiest room" not in evidence
    assert "historical only" in evidence

def test_historical_room_names_camera_unreachable_when_summary_says_so(tmp_path):
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "20:50Z", "minutes": 551,
         "reason": "no usable frame for over 300 s: camera unreachable or blind, not dark",
         "to_utc": "06:02Z"}]}}
    site = _site(tmp_path, activity)
    state, svg = _render(site)
    act = state["room_activity"]["bedroom"]
    assert act["state"] == "historical"
    assert "camera unreachable or blind" in act["reason"]
    assert "camera unreachable or blind" in svg


def test_historical_room_without_unknown_intervals_keeps_age_reason(tmp_path):
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    site = _site(tmp_path, _activity({"bedroom": [_bucket(yesterday, 0.2)]}))
    state, svg = _render(site)
    act = state["room_activity"]["bedroom"]
    assert act["state"] == "historical"
    assert "camera unreachable or blind" not in act["reason"]
    assert "newest usable bucket" in act["reason"]
    assert "camera unreachable or blind" not in svg


def test_historical_room_with_recent_camera_frame_does_not_claim_unreachable(tmp_path):
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["newest_frame_by_room"] = {"bedroom": _iso(now - datetime.timedelta(minutes=4))}
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "21:26Z", "minutes": 578,
         "reason": "no usable frame for over 300 s: camera unreachable or blind, not dark",
         "to_utc": "07:04Z"}]}}
    site = _site(tmp_path, activity)
    state, svg = _render(site)
    act = state["room_activity"]["bedroom"]
    assert "camera unreachable or blind" not in act["reason"]
    assert "newest usable bucket" in act["reason"]
    assert "camera frame recent, newest 4 min old, but no usable activity bucket" in act["reason"]
    assert "camera unreachable or blind" not in svg

def test_historical_sparse_pairs_named_not_bare_no_usable(tmp_path):
    # Live shape 2026-12-15: newest bedroom buckets have frames but only 2 measurable
    # pairs (<3 producer median threshold), so activity reads stale while the frame is
    # 5 min old. The cause must name the pair count, not just "no usable bucket".
    now = _now()
    stale = _bucket(now - datetime.timedelta(minutes=60), 0.1)
    sparse = {"utc": (now - datetime.timedelta(minutes=12)).strftime("%H:%MZ"),
              "utc_iso": _iso(now - datetime.timedelta(minutes=12)),
              "activity": None, "mean_luma": 88.4, "frame_pairs": 2}
    activity = _activity({"bedroom": [stale, sparse]})
    activity["newest_frame_by_room"] = {"bedroom": _iso(now - datetime.timedelta(minutes=5))}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    act = state["room_activity"]["bedroom"]
    assert act["state"] == "historical"
    assert "newest buckets have only 2 measurable pairs, need 3" in act["reason"]
    assert "camera frame recent, newest 5 min old, but no usable activity bucket" in act["reason"]


def test_sparse_newest_bucket_kept_after_frame_ages_past_recent(tmp_path):
    # Live 2026-12-26 15:45Z: bedroom had two usable frames at 14:21/14:26Z
    # after ~25 h unreachable, one pair (<3) so no activity median, then went
    # unreachable again. 76 min later the activity is still stale; say why the
    # newest frame did not count beside the current unreachable cause.
    now = _now()
    stale = _bucket(now - datetime.timedelta(days=2), 0.1)
    sparse = {"utc": (now - datetime.timedelta(minutes=90)).strftime("%H:%MZ"),
              "utc_iso": _iso(now - datetime.timedelta(minutes=90)),
              "activity": None, "mean_luma": 70.8, "frame_pairs": 1}
    activity = _activity({"bedroom": [stale, sparse]})
    activity["newest_frame_by_room"] = {"bedroom": _iso(now - datetime.timedelta(minutes=76))}
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "14:30Z", "to_utc": "15:45Z", "minutes": 76, "class": "unreachable",
         "reason": "camera host unreachable: 12 row(s) could not reach it"}]}}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    cause = state["room_activity"]["bedroom"]["cause"]
    assert "newest buckets have only 1 measurable pair, need 3" in cause
    assert "camera host unreachable (ssh/scp failed, no frame)" in cause
    assert not cause.startswith("camera frame recent")


def test_newer_dim_bucket_named_dim_not_sparse(tmp_path):
    # Live 2026-12-17 21:42Z: living-room last usable bucket 21:00Z (luma 23.3),
    # newer 21:30Z bucket had 1 measurable + 2 dim pairs at luma 19.6. Frames kept
    # arriving; calling that "bucket sparse (1 pair)" hides nightfall.
    now = _now()
    stale = _bucket(now - datetime.timedelta(minutes=60), 0.026, luma=23.3)
    stale["frame_pairs"] = 3
    stale["dim_pairs"] = 0
    dim = {"utc": (now - datetime.timedelta(minutes=12)).strftime("%H:%MZ"),
           "utc_iso": _iso(now - datetime.timedelta(minutes=12)),
           "activity": None, "mean_luma": 19.6, "frame_pairs": 1, "dim_pairs": 2}
    activity = _activity({"living room": [stale, dim]})
    activity["newest_frame_by_room"] = {"living room": _iso(now - datetime.timedelta(minutes=5))}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    cause = state["room_activity"]["living_room"]["cause"]
    assert "newest bucket dim: mean luma 19.6 below 20, motion unmeasurable" in cause
    assert "measurable pair" not in cause


def test_dim_touching_bucket_above_floor_is_not_called_below_floor(tmp_path):
    # Live 2026-01-02 17:19Z: bedroom newest bucket at mean luma 29 with zero measurable
    # pairs and dim-touching pairs was rendered "mean luma 29 below 20". It is above the
    # floor; the wording must not claim otherwise.
    now = _now()
    stale = _bucket(now - datetime.timedelta(minutes=60), 0.04, luma=45.8)
    stale["frame_pairs"] = 3
    stale["dim_pairs"] = 0
    dim = {"utc": (now - datetime.timedelta(minutes=10)).strftime("%H:%MZ"),
           "utc_iso": _iso(now - datetime.timedelta(minutes=10)),
           "activity": None, "mean_luma": 29.0, "frame_pairs": 0, "dim_pairs": 2}
    activity = _activity({"bedroom": [stale, dim]})
    activity["newest_frame_by_room"] = {"bedroom": _iso(now - datetime.timedelta(minutes=4))}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    cause = state["room_activity"]["bedroom"]["cause"]
    assert "mean luma 29.0, frame pairs still dim-touching, motion unmeasurable" in cause
    assert "below 20" not in cause


def test_newest_dim_bucket_with_zero_measurable_pairs_named_dim(tmp_path):
    # Living 21:15Z live shape: 5 dim pairs, 0 measurable pairs, luma 19.6.
    now = _now()
    stale = _bucket(now - datetime.timedelta(minutes=60), 0.026, luma=23.3)
    stale["frame_pairs"] = 3
    dim = {"utc": (now - datetime.timedelta(minutes=27)).strftime("%H:%MZ"),
           "utc_iso": _iso(now - datetime.timedelta(minutes=27)),
           "activity": None, "mean_luma": 19.6, "frame_pairs": 0, "dim_pairs": 5}
    activity = _activity({"living room": [stale, dim]})
    activity["newest_frame_by_room"] = {"living room": _iso(now - datetime.timedelta(minutes=5))}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    cause = state["room_activity"]["living_room"]["cause"]
    assert "newest bucket dim" in cause


def _frame_rows(hour, per_date, dim_per_date, dates=10, room="living room", start_date=None):
    """Retained-frame rows for one room at one UTC hour: ``per_date`` frames a day, ``dim_per_date`` dim."""
    start = start_date or (_now() - datetime.timedelta(days=dates)).date()
    rows = []
    for d in range(dates):
        day = start + datetime.timedelta(days=d)
        for i in range(per_date):
            t = datetime.datetime(day.year, day.month, day.day, hour, tzinfo=UTC) + datetime.timedelta(seconds=30 * i)
            rows.append({"captured_at_epoch_s": t.timestamp(), "room": room,
                         "mean_luma": 5.0 if i < dim_per_date else 60.0, "status": "ok"})
    return rows


def _write_frames(site, rows):
    path = site / "spatial/work/household/signatures.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _dim_site(tmp_path, rows):
    now = _now()
    stale = _bucket(now - datetime.timedelta(minutes=60), 0.026, luma=23.3)
    stale["frame_pairs"] = 3
    dim = {"utc": (now - datetime.timedelta(minutes=12)).strftime("%H:%MZ"),
           "utc_iso": _iso(now - datetime.timedelta(minutes=12)),
           "activity": None, "mean_luma": 19.6, "frame_pairs": 1, "dim_pairs": 2}
    activity = _activity({"living room": [stale, dim]})
    activity["newest_frame_by_room"] = {"living room": _iso(now - datetime.timedelta(minutes=5))}
    site = _site(tmp_path, activity)
    if rows is not None:
        _write_frames(site, rows)
    return site, now.hour


def test_dim_cause_says_how_usual_dimness_is_for_this_hour(tmp_path):
    # "Bucket dim" alone reads as a camera fault. The pane must say whether it is ordinary
    # for this room at this hour, from the retained frames the same sensor wrote.
    hour = _now().hour
    site, _ = _dim_site(tmp_path, _frame_rows(hour, 20, 4, dates=10))  # 40 of 200 frames dim, 20%
    state, svg = _render(site)
    living = state["room_activity"]["living_room"]
    short = "dim on 10/10 dates at %02dZ; 20%% of 200 frames" % hour
    assert "newest bucket dim" in living["cause"]
    assert ("dim on 10 of 10 dates at %02dZ: 20%% of 200 retained frames" % hour) in living["cause"]
    assert living["dim_history"] == {"frames": 200, "dim": 40, "dim_dates": 10, "dates": 10,
                                     "hour": hour, "short": short}
    # The picture's footer carries it too, for a dim *current* bucket (the state the SVG names).
    lit = {"utc": (now_ := _now()).strftime("%H:%MZ"), "utc_iso": _iso(now_), "activity": 0.001, "mean_luma": 16.9}
    current = _activity({"living room": [lit]})
    current["newest_frame_by_room"] = {"living room": _iso(now_)}
    site2 = _site(tmp_path / "svg", current)
    _write_frames(site2, _frame_rows(now_.hour, 20, 4, dates=10))
    _, svg2 = _render(site2)
    # The footer wraps across SVG text lines, so the clause is matched without the break.
    flat = " ".join(re.sub(r"<[^>]*>", " ", svg2).split())
    assert ("dim: motion unmeasurable at this luma; dim on 10/10 dates at %02dZ; 20%% of 200 frames"
            % now_.hour) in flat


def test_dim_cause_reports_a_rare_dim_frame_share(tmp_path):
    # 1 of 20 frames dim at this hour (5%): report the measured share and date count directly.
    hour = _now().hour
    site, _ = _dim_site(tmp_path, _frame_rows(hour, 20, 1, dates=10))
    state, _ = _render(site)
    cause = state["room_activity"]["living_room"]["cause"]
    assert ("dim on 10 of 10 dates at %02dZ: 5%% of 200 retained frames" % hour) in cause


def test_dim_cause_refuses_usualness_when_the_hour_is_thin(tmp_path):
    # 9 frames in this hour is not a share: the cause must stay UNKNOWN, never guess.
    site, _ = _dim_site(tmp_path, _frame_rows(_now().hour, 1, 1, dates=9))
    state, _ = _render(site)
    living = state["room_activity"]["living_room"]
    assert "no frame history for this hour, so how usual that is stays UNKNOWN" in living["cause"]
    assert "dim_history" not in living


def test_dim_cause_refuses_usualness_without_a_frame_store(tmp_path):
    site, _ = _dim_site(tmp_path, None)
    state, _ = _render(site)
    living = state["room_activity"]["living_room"]
    assert "how usual that is stays UNKNOWN" in living["cause"]
    assert "dim_history" not in living


def test_dim_history_counts_only_this_room_and_hour(tmp_path):
    site, hour = _dim_site(tmp_path, None)
    other_hour = (hour + 5) % 24
    _write_frames(site, _frame_rows(hour, 10, 3, dates=4)
                  + _frame_rows(hour, 10, 10, dates=4, room="bedroom")
                  + _frame_rows(other_hour, 10, 10, dates=4))
    mr.configure(str(site))
    assert mr.dim_history("living room", hour) == {"frames": 40, "dim": 12, "dim_dates": 4, "dates": 4}
    assert mr.dim_history("living room", other_hour)["dim"] == 40  # its own rows, still counted
    assert mr.dim_history("bedroom", hour)["frames"] == 40


def test_mixed_lit_bucket_stays_sparse_not_dim(tmp_path):
    # Counterexample: 2 measurable + 1 dim pair in a lit room (luma 70): the
    # reason the median failed is sparse measurable pairs, not darkness.
    now = _now()
    stale = _bucket(now - datetime.timedelta(minutes=60), 0.026, luma=70.0)
    sparse = {"utc": (now - datetime.timedelta(minutes=12)).strftime("%H:%MZ"),
              "utc_iso": _iso(now - datetime.timedelta(minutes=12)),
              "activity": None, "mean_luma": 70.0, "frame_pairs": 2, "dim_pairs": 1}
    activity = _activity({"bedroom": [stale, sparse]})
    activity["newest_frame_by_room"] = {"bedroom": _iso(now - datetime.timedelta(minutes=5))}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    cause = state["room_activity"]["bedroom"]["cause"]
    assert "newest buckets have only 2 measurable pairs, need 3" in cause
    assert "dim" not in cause


def test_historical_room_without_frame_stamp_keeps_retained_unknown_reason(tmp_path):
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["newest_frame_by_room"] = {"bedroom": "not a date"}
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "21:26Z", "minutes": 578,
         "reason": "no usable frame for over 300 s: camera unreachable or blind, not dark",
         "to_utc": "07:04Z"}]}}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    assert "camera unreachable or blind" in state["room_activity"]["bedroom"]["reason"]


def test_bare_hhmm_label_has_no_date_and_is_unknown(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({"living_room": [_bucket(now - datetime.timedelta(minutes=5), 0.3, with_iso=False)]}))
    state, svg = _render(site)
    act = state["room_activity"]["living_room"]
    assert act["state"] == "UNKNOWN"
    assert act["activity"] is None
    assert "without an absolute date" in act["reason"]
    assert "activity UNKNOWN" in svg
    assert "0.300" not in svg


def test_future_dated_bucket_is_rejected(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({"hallway": [_bucket(now + datetime.timedelta(hours=3), 0.5)]}))
    state, _ = _render(site)
    act = state["room_activity"]["hallway"]
    assert act["state"] == "UNKNOWN"
    assert "future-dated" in act["reason"]


def test_newest_usable_bucket_wins_and_unusable_is_skipped(tmp_path):
    now = _now()
    old = _bucket(now - datetime.timedelta(minutes=40), 0.1)
    new_unusable = _bucket(now - datetime.timedelta(minutes=5), None)
    fresh = _bucket(now - datetime.timedelta(minutes=10), 0.07)
    site = _site(tmp_path, _activity({"balcony": [old, new_unusable, fresh]}))
    state, _ = _render(site)
    assert state["room_activity"]["balcony"]["activity"] == 0.07


def test_newest_frame_utc_is_published_for_the_tile_view(tmp_path):
    now = _now()
    frame = _iso(now - datetime.timedelta(seconds=37))
    activity = _activity({"bedroom": [_bucket(now - datetime.timedelta(minutes=20), 0.09)]})
    activity["newest_frame_utc"] = frame
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    assert state["room_activity"]["_newest_frame_utc"] == frame


def test_per_room_newest_frame_stamps_are_published_room_keyed(tmp_path):
    now = _now()
    activity = _activity({"bedroom": [_bucket(now - datetime.timedelta(minutes=20), 0.09)]})
    activity["newest_frame_by_room"] = {"living room": _iso(now - datetime.timedelta(seconds=40)),
                                        "bedroom": _iso(now - datetime.timedelta(hours=3))}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    by_room = state["room_activity"]["_newest_frame_by_room"]
    assert by_room["living_room"] == _iso(now - datetime.timedelta(seconds=40))
    assert by_room["bedroom"] == _iso(now - datetime.timedelta(hours=3))


def test_missing_per_room_frame_stamps_fail_closed(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({"bedroom": [_bucket(now - datetime.timedelta(minutes=20), 0.09)]}))
    state, _ = _render(site)
    assert state["room_activity"]["_newest_frame_by_room"] is None


def test_missing_newest_frame_fails_closed(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({"bedroom": [_bucket(now - datetime.timedelta(minutes=20), 0.09)]}))
    state, _ = _render(site)
    assert state["room_activity"]["_newest_frame_utc"] is None


def test_missing_activity_file_is_unknown(tmp_path):
    site = _site(tmp_path, activity=None)
    state, svg = _render(site)
    assert state["room_activity"]["_error"].startswith("activity.json missing")
    assert "camera room activity UNKNOWN" in json.dumps(state["markers"])
    assert "activity UNKNOWN" in svg


def _phone(t, age_s=6.0, status="ok"):
    return {"redmi10": {"age_s": age_s, "status": status}, "t": t}


def _phone_note(state):
    return state["markers"]["ilya"]["guess"]["evidence"]


def test_fresh_phone_row_is_home(tmp_path):
    now = _now().timestamp()
    site = _site(tmp_path, _activity({}), phones=[_phone(now - 10, age_s=6.0)])
    state, _ = _render(site)
    assert "phone home" in _phone_note(state)


def test_previous_day_phone_row_is_unknown_not_home(tmp_path):
    day = _now().timestamp() - 86400
    site = _site(tmp_path, _activity({}), phones=[_phone(day, age_s=6.0)])
    state, _ = _render(site)
    assert "phone home" not in _phone_note(state)
    assert "phone presence UNKNOWN" in _phone_note(state)
    assert "last phone row 24 h old" in _phone_note(state)  # banded, not raw seconds


def test_future_phone_row_is_unknown(tmp_path):
    later = _now().timestamp() + 3600
    site = _site(tmp_path, _activity({}), phones=[_phone(later, age_s=6.0)])
    state, _ = _render(site)
    assert "future-dated" in _phone_note(state)


def test_failed_phone_status_is_unknown(tmp_path):
    now = _now().timestamp()
    site = _site(tmp_path, _activity({}), phones=[_phone(now - 5, age_s=6.0, status="unavailable")])
    state, _ = _render(site)
    assert "phone home" not in _phone_note(state)
    assert "phone status unavailable" in _phone_note(state)


def test_row_without_collector_time_is_unknown(tmp_path):
    now = _now().timestamp()
    row = {"redmi10": {"age_s": 6.0, "status": "ok"}}
    site = _site(tmp_path, _activity({}), phones=[row])
    state, _ = _render(site)
    assert "no collector time" in _phone_note(state)


def _network_devices(site, at, wifi="ASSOCIATED", radio="5 GHz -31 dBm"):
    d = site / "network"
    d.mkdir(parents=True, exist_ok=True)
    row = {"at": _iso(at), "devices": {"Redmi-10": {"wifi": wifi, "radio": radio, "ok": True}}}
    (d / "devices.jsonl").write_text(json.dumps(row) + "\n")


def test_stale_phone_with_fresh_network_association_is_home(tmp_path):
    day = _now() - datetime.timedelta(days=1)
    site = _site(tmp_path, _activity({}), phones=[_phone(day.timestamp(), age_s=6.0)])
    _network_devices(site, _now() - datetime.timedelta(minutes=1))
    state, _ = _render(site)
    note = _phone_note(state)
    assert "phone home (Redmi10 on Wi-Fi 5 GHz -31 dBm via network probe" in note
    assert "last phone row 24 h old" in note
    assert "phone presence UNKNOWN" not in note


def test_stale_phone_with_stale_network_read_is_unknown(tmp_path):
    day = _now() - datetime.timedelta(days=1)
    site = _site(tmp_path, _activity({}), phones=[_phone(day.timestamp(), age_s=6.0)])
    _network_devices(site, _now() - datetime.timedelta(minutes=16))
    state, _ = _render(site)
    note = _phone_note(state)
    assert "phone home" not in note
    assert "phone presence UNKNOWN (last phone row 24 h old)" in note


def test_stale_phone_with_fresh_network_absence_is_unknown(tmp_path):
    day = _now() - datetime.timedelta(days=1)
    site = _site(tmp_path, _activity({}), phones=[_phone(day.timestamp(), age_s=6.0)])
    _network_devices(site, _now() - datetime.timedelta(minutes=1), wifi="ABSENT", radio="ABSENT")
    state, _ = _render(site)
    note = _phone_note(state)
    assert "phone home" not in note
    assert "phone presence UNKNOWN" in note


def test_saved_twin_shows_the_same_phone_history_as_the_live_pane(tmp_path):
    now = _now().timestamp()
    rows = [_phone(now - 300 + i * 100, age_s=4.0, status=s)
            for i, s in enumerate(["ok", "stale", "ok"])]
    site = _site(tmp_path, _activity({}), phones=rows)
    _render(site)
    twin = (Path(site) / "senses" / "map" / "apartment-map.txt").read_text()
    assert "phone history: Redmi10 current-to-unavailable 1 time in 7d" in twin
    assert "current 66% of 3 samples" in twin
    assert "no usable collector rows" not in twin


def test_saved_twin_carries_home_wifi_clause_for_stale_phone(tmp_path):
    now = _now().replace(microsecond=0)
    site = _site(tmp_path, _activity({}), phones=[_phone(now.timestamp(), age_s=86400.0, status="stale")])
    (site / "network").mkdir(parents=True)
    (site / "network" / "devices.jsonl").write_text(json.dumps({
        "at": _iso(now),
        "devices": {"Redmi-10": {"wifi": "ASSOCIATED", "radio": "5 GHz -31 dBm"}}}) + "\n")
    (site / "discovery").mkdir(parents=True)
    (site / "discovery" / "latest.json").write_text(json.dumps({"observations": [{
        "id": "sense.body.redmi10.peer-delivery", "state": "verified", "verdict": "peer-absent",
        "peer_online": False, "delivery_age_seconds": 90000}]}))
    _render(site)
    twin = (Path(site) / "senses" / "map" / "apartment-map.txt").read_text()
    flat = " ".join(twin.split())
    assert "peer offline: off tailnet or unreachable; on Wi-Fi 5 GHz -31 dBm" in flat


def test_saved_twin_phone_history_unknown_when_collector_missing(tmp_path):
    site = _site(tmp_path, _activity({}))
    _render(site)
    twin = (Path(site) / "senses" / "map" / "apartment-map.txt").read_text()
    assert "phone history UNKNOWN" in twin


def test_saved_twin_carries_the_camera_room_bias(tmp_path):
    now = _now()
    bed, liv = [], []
    # The bias line measures hour-of-day only with >=6 shared samples. Three
    # quarter-hour buckets across ten dates give that hour enough support.
    for day in range(10):
        for quarter in range(3):
            when = (now.replace(hour=10, minute=0, second=0, microsecond=0)
                    - datetime.timedelta(days=day)
                    + datetime.timedelta(minutes=15 * quarter))
            bed.append(_bucket(when, 0.09))
            liv.append(_bucket(when, 0.03))
    site = _site(tmp_path, _activity({"bedroom": bed, "living room": liv}))
    _render(site)
    twin = (Path(site) / "senses" / "map" / "apartment-map.txt").read_text()
    assert "camera room bias: bedroom busier in 100% of 30 shared buckets" in twin


def test_saved_twin_camera_room_bias_unknown_without_activity(tmp_path):
    site = _site(tmp_path, _activity({}))
    _render(site)
    twin = (Path(site) / "senses" / "map" / "apartment-map.txt").read_text()
    assert "camera room bias UNKNOWN" in twin

def test_saved_twin_carries_night_prior_and_audio_lines(tmp_path):
    now = _now()
    site = _site(tmp_path, _activity({}))
    hh = Path(site) / "spatial" / "work" / "household"
    (hh / "daylight.json").write_text(json.dumps({"rooms": {"living room": {"hours": {
        "21": {"median_luma": 114.0, "samples": 477},
        "03": {"median_luma": 16.0, "samples": 523},
    }}}}))
    (hh / "activity.json").write_text(json.dumps({"rooms": {"living room": {"buckets": [
        {"utc": "21:00Z", "activity": 0.005},
        {"utc": "03:00Z", "activity": 0.002},
    ]}}}))
    (hh / "audio.jsonl").write_text(
        json.dumps({"room": "livingroom", "t": now.timestamp(), "status": "NO_HINT"}) + "\n")
    _render(site)
    # The twin wraps at 118 columns, so a long status line can break mid-phrase;
    # match on the whitespace-joined text, not on the wrapped layout.
    twin = " ".join((Path(site) / "senses" / "map" / "apartment-map.txt").read_text().split())
    assert "night prior 21-05Z fits: darkest 03Z luma 16 (living-room); quietest 03Z activity 0.002" in twin
    assert "audio livingroom: speech " in twin and "not a person claim" in twin


def test_saved_twin_keeps_unknown_status_lines_when_sources_are_missing(tmp_path):
    site = _site(tmp_path, _activity({}))
    _render(site)
    twin = (Path(site) / "senses" / "map" / "apartment-map.txt").read_text()
    assert "night prior 21-05Z: timing UNKNOWN" in twin
    assert "audio livingroom UNKNOWN (no audio log)" in twin

def test_missing_labels_file_renders_with_every_person_unknown(tmp_path):
    # labels.tsv is optional human input: a plant without it must still render a map
    site = _site(tmp_path, _activity({}))
    (site / "spatial/work/household/labels.tsv").unlink()
    state, _ = _render(site)
    assert all(row["room"] is None and row["confidence"] == "UNKNOWN"
               and row["why"] == "no label ever recorded" for row in state["markers"].values())




def test_rssi_fresh_live_without_labels_is_unknown_not_a_tie(tmp_path):
    # fresh phone RSSI but no labelled moment: nothing to match, so no tie and no crash
    import json
    site = _site(tmp_path, _activity({}))
    mapdir = Path(site) / "senses" / "map"
    mapdir.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    (mapdir / "rssi-table.json").write_text(json.dumps(
        {"generated_at": stamp, "vantages": [{"vantage": "redmi10", "rssi": -60.0, "rssi_age_s": 1,
                                               "phone_stamp_lag_s": 0}]}))
    (mapdir / "label-rssi-vectors.json").write_text(json.dumps({"moments": []}))
    state, _ = _render(site)
    assert state["rssi"]["state"] == "UNKNOWN"
    assert "no labelled moments" in state["rssi"]["text"]
    assert "tie" not in state["rssi"]["text"]


def _rssi_inputs(site, moments, dbm=-44.0):
    mapdir = Path(site) / "senses" / "map"
    mapdir.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    (mapdir / "rssi-table.json").write_text(json.dumps(
        {"generated_at": stamp, "vantages": [{"vantage": "redmi10", "rssi": dbm, "rssi_age_s": 1,
                                               "phone_stamp_lag_s": 0}]}))
    (mapdir / "label-rssi-vectors.json").write_text(json.dumps({"moments": moments}))


def _moment(who, room, dbm):
    return {"who": who, "room": room, "label_utc": "2026-11-11T13:00Z",
            "phone_to_ap": {"rssi_median_dbm": dbm, "n": 120}}


def test_rssi_same_value_for_every_label_is_named_not_a_failed_test(tmp_path):
    # three labels in two rooms, all at one dBm: nearest-neighbour scoring cannot separate them
    site = _site(tmp_path, _activity({}))
    _rssi_inputs(site, [_moment("bruno", "bedroom", -60),
                        _moment("ilya", "bedroom", -60),
                        _moment("rozalia", "kitchen_stall", -60)])
    state, _ = _render(site)
    text = state["rssi"]["text"]
    assert state["rssi"]["state"] == "fresh"
    assert "all 3 labels -60 dBm, no room spread" in text
    assert "leave-one-out 0/3, majority" in text
    assert "not a room claim" in text


def test_rssi_different_labels_do_not_claim_no_spread(tmp_path):
    site = _site(tmp_path, _activity({}))
    _rssi_inputs(site, [_moment("bruno", "bedroom", -60),
                        _moment("ilya", "bedroom", -50),
                        _moment("rozalia", "kitchen_stall", -70)])
    state, _ = _render(site)
    assert "no room spread" not in state["rssi"]["text"]


def test_rssi_one_label_does_not_claim_no_spread(tmp_path):
    site = _site(tmp_path, _activity({}))
    _rssi_inputs(site, [_moment("bruno", "bedroom", -60)])
    state, _ = _render(site)
    text = state["rssi"]["text"]
    assert "no room spread" not in text
    assert "nearest bedroom" in text


def test_rssi_line_without_vectors_is_unknown_not_a_room(tmp_path):
    # no label-rssi-vectors.json or rssi-table.json: the fingerprint cannot run, so the line is UNKNOWN
    site = _site(tmp_path, _activity({}))
    state, svg = _render(site)
    assert state["rssi"]["state"] == "UNKNOWN"
    assert "UNKNOWN" in state["rssi"]["text"]
    assert "not a room claim" not in state["rssi"]["text"]
    assert state["markers"]["ilya"]["room"] is None or state["markers"]["ilya"]["confidence"] == "UNKNOWN"


def test_rssi_known_stale_vector_says_stale_not_missing(tmp_path):
    # rssi_table.py writes a stale redmi10 vector as rssi UNKNOWN with a reason;
    # the line must not claim there is no redmi10 vector at all.
    import json
    site = _site(tmp_path, _activity({}))
    mapdir = Path(site) / "senses" / "map"
    mapdir.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    (mapdir / "rssi-table.json").write_text(json.dumps(
        {"generated_at": stamp, "vantages": [
            {"vantage": "redmi10", "rssi": "UNKNOWN", "rssi_age_s": 2300.0,
             "reason": "newest RSSI row is 2300 s old (stale > 60 s)"}]}))
    (mapdir / "label-rssi-vectors.json").write_text(json.dumps({"moments": []}))
    state, _ = _render(site)
    text = state["rssi"]["text"]
    assert state["rssi"]["state"] == "UNKNOWN"
    assert "stale" in text and "2300 s old" in text
    assert "no redmi10 rssi" not in text


def test_rssi_unavailable_vector_names_the_phone_not_a_missing_row(tmp_path):
    # rssi_table.py writes rssi "UNAVAILABLE" when the phone's newest row says it is
    # disconnected. The vector was read; the line must not blame the table for a
    # phone-side fact, and must keep the phone's own reason visible.
    import json
    site = _site(tmp_path, _activity({}))
    mapdir = Path(site) / "senses" / "map"
    mapdir.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    (mapdir / "rssi-table.json").write_text(json.dumps(
        {"generated_at": stamp, "vantages": [
            {"vantage": "redmi10", "rssi": "UNAVAILABLE", "rssi_age_s": 27.9,
             "phone_stamp_lag_s": 24.5, "reason": "phone reports disconnected"}]}))
    (mapdir / "label-rssi-vectors.json").write_text(json.dumps({"moments": []}))
    state, _ = _render(site)
    text = state["rssi"]["text"]
    assert state["rssi"]["state"] == "UNKNOWN"
    assert "unavailable" in text and "phone reports disconnected" in text
    assert "no redmi10 rssi" not in text
    twin = " ".join((Path(site) / "senses" / "map" / "apartment-map.txt").read_text().split())
    assert "unavailable" in twin and "phone reports disconnected" in twin


FLOORPLAN_FIXTURE = {
    "written_utc": "2026-11-12T19:50Z",
    "total_area_m2": {"value": 55, "provenance": "given"},
    "rooms": [
        {"id": "living_room", "label": "living room",
         "area_m2": {"value": 30, "provenance": "assumed"},
         "width_m": {"value": 6.0, "provenance": "assumed"},
         "depth_m": {"value": 5.0, "provenance": "assumed"},
         "position_m": {"x": 0.0, "y": 0.0, "provenance": "assumed"}},
        {"id": "bedroom", "label": "bedroom",
         "area_m2": {"value": 25, "provenance": "assumed"},
         "width_m": {"value": 5.0, "provenance": "assumed"},
         "depth_m": {"value": 5.0, "provenance": "assumed"},
         "position_m": {"x": 6.0, "y": 0.0, "provenance": "assumed"}},
    ],
}


def _floorplan(site, doc=FLOORPLAN_FIXTURE):
    mapdir = Path(site) / "senses" / "map"
    mapdir.mkdir(parents=True, exist_ok=True)
    (mapdir / "floorplan.json").write_text(json.dumps(doc))


def test_plan_draws_floorplan_rooms_with_area_and_assumed_dashes(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    state, svg = _render(site)
    assert state["floorplan"]["state"] == "ok"
    assert "30 m²" in svg and "25 m²" in svg
    assert "6.0 × 5.0 m [assumed]" in svg
    assert 'stroke-dasharray="8 5"' in svg  # assumed geometry is dashed, not solid


def test_unknown_token_is_hollow_and_halo_shows_uncertainty(tmp_path, monkeypatch):
    # the UNKNOWN ghost is only drawn inside the assumed night prior (in_night); pin it so the
    # assertion does not depend on the wall-clock hour the suite runs at
    monkeypatch.setattr(mr, "in_night", lambda hour: True)
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    state, svg = _render(site)
    # no label ever recorded for these people: UNKNOWN, so the token must be hollow
    assert state["markers"]["ilya"]["confidence"] == "UNKNOWN"
    assert 'fill="none" stroke="#f2c14e"' in svg
    assert "UNKNOWN" in svg


def test_room_with_list_or_object_id_is_skipped_and_render_completes(tmp_path):
    # an unhashable room id used to raise TypeError in svg() and stop main() before map-state.json
    doc = json.loads(json.dumps(FLOORPLAN_FIXTURE))
    doc["rooms"] = list(doc["rooms"]) + [
        dict(doc["rooms"][0], id=["kitchen"]),
        dict(doc["rooms"][0], id={"name": "hall"}),
    ]
    site = _site(tmp_path, _activity({}))
    _floorplan(site, doc)
    state, svg = _render(site)
    assert state["floorplan"]["state"] == "ok"
    assert "30 m²" in svg  # the valid rooms still draw


def test_missing_floorplan_is_unknown_and_draws_no_rooms(tmp_path):
    site = _site(tmp_path, _activity({}))
    state, svg = _render(site)
    assert state["floorplan"]["state"] == "UNKNOWN"
    assert "NO FLOORPLAN" in svg
    assert "30 m²" not in svg


def test_footer_states_leave_one_out_and_camera_coverage(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _, svg = _render(site)
    assert "Leave-one-out" in svg
    assert "Camera coverage: not drawn" in svg
    assert "Blind spot:" in svg


def test_footer_states_the_render_time_so_a_stale_map_is_visible(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _, svg = _render(site)
    assert "Rendered 20" in svg
    assert "has not refreshed" in svg


def _history(site, text):
    path = site / "senses/map/rssi-history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_history_non_object_lines_are_skipped_and_counted(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    good = json.dumps({"at": _iso(_now())})
    _history(site, "\n".join([good, "[]", "3", '"x"', '{"at": ', good]) + "\n")
    state, svg = _render(site)
    assert state["generated_utc"]
    assert "RSSI poll log (all vantages): 2 polls" in svg
    assert "4 unreadable polls" in svg


def test_history_only_bad_lines_says_zero_readable_rows(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _history(site, "[]\n3\n")
    _, svg = _render(site)
    assert "RSSI poll log (all vantages): 0 polls, 2 unreadable polls" in svg


def test_empty_history_file_is_zero_rows(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _history(site, "")
    _, svg = _render(site)
    assert "RSSI poll log (all vantages): 0 polls" in svg
    assert "unreadable rows" not in svg


def test_history_row_without_time_has_unknown_age(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _history(site, json.dumps({"rssi": -50}) + "\n")
    _, svg = _render(site)
    assert "RSSI poll log (all vantages): 1 polls, newest UNKNOWN old" in svg


def test_render_footer_ages_are_banded_not_raw_seconds(tmp_path):
    # Live SVG 04:40Z: "Live Redmi10 raw stamp age 14082 s" and "newest RSSI 325 s old;
    # report 427 s old" beside the pane's "3 h" — same stall, three units. Small
    # ages stay seconds; minutes/hours use the map's _age_text bands.
    site = _site(tmp_path, _activity({}))
    mr.configure(str(site))
    fp = Path(site) / "senses" / "map" / "rssi-fingerprint.json"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps({"loo": {"correct": 0, "n": 3, "majority_baseline_accuracy": 0.33},
                              "live": {"state": "stale", "rssi_age_s": 14082.0}}))
    footer = mr.fingerprint_footer()
    assert "raw stamp age 3 h" in footer
    assert "14082 s" not in footer
    doc = {"generated_utc": mr.NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "vantage": "router-station", "state": "SIGNAL", "newest_rssi_age_s": 7200,
           "house": {"joined": 739, "active": 83,
                     "auc": {"rssi_std": 0.639, "level_dev": 0.460},
                     "p_shift_null": {"rssi_std": 0.048},
                     "stratified_by_hour": {"p_shift_null": {"rssi_std": 0.111}}},
           "phone_motion_unknown_buckets": 740}
    (Path(site) / "senses/map/rssi-motion-router-station.json").write_text(json.dumps(doc))
    motion = mr.rssi_motion_footer()
    assert "newest RSSI 2 h old" in motion
    assert "7200 s" not in motion
    _history(site, json.dumps({"at": _iso(_now() - datetime.timedelta(hours=3))}) + "\n")
    assert "newest 3 h old" in mr.rssi_history_footer()



def test_ghost_age_bands_to_days_beyond_two_days():
    # Live SVG 2026-12-16 05:31Z: footer "is 832 h old" beside the legend's
    # "34.7d ago" for the same label. Under 48 h the hour count stays.
    assert mr._ghost_age(832.0) == "34.7d"
    assert mr._ghost_age(49.0) == "2.0d"
    assert mr._ghost_age(30.0) == "30 h"


def test_svg_token_names_the_learned_hour_prior_and_not_occupancy(tmp_path, monkeypatch):
    # The SVG/PNG is what a person opens: the tile legend already reads
    # "learned hour prior: bedroom 62%; not occupancy", while the SVG token
    # read only "best guess bedroom 0.62 UNKNOWN" and the static legend called
    # every guess "room level". A prior-placed UNKNOWN marker now names its
    # source beside the token.
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    monkeypatch.setattr(mr, "in_night", lambda hour: False)
    monkeypatch.setattr(mr, "phone_home", lambda: (None, "phone: test"))
    monkeypatch.setattr(mr, "room_prior",
                        lambda room, hour: (0.9 if room == "bedroom" else 0.7,
                                            "learned prior 0.90 (n=30, heldout_n=30, heldout_days=30)"))
    state, svg = _render(site)
    assert "UNKNOWN (learned hour prior, not occupancy)" in svg
    assert "ilya best guess bedroom 0.90 UNKNOWN (learned hour prior" in svg
    assert "rozalia best guess bedroom 0.90 UNKNOWN (learned hour prior" in svg
    assert "best guess, room level" not in svg


def test_week_old_ghost_label_is_history_not_a_guess_room(tmp_path):
    # A 42-day-old label used to place Bruno in the bedroom through the 0.15
    # ghost floor. Past 168 h the marker keeps the last label as history for
    # the window/footer, but no guess room or SVG token comes from it.
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    old = (_now() - datetime.timedelta(hours=169)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (site / "spatial/work/household/labels.tsv").write_text(
        "%s\tbruno=bedroom_window\n" % old)
    state, svg = _render(site)
    mk = state["markers"]["bruno"]
    assert mk["room"] == "bedroom" and mk["confidence"] == "UNKNOWN"
    assert mk["why"].startswith("ghost: label ")
    assert mk["guess"]["room"] is None
    assert mk["guess"]["confidence"] == 0.0
    assert "ghost: label" in mk["guess"]["evidence"]
    assert "bruno best guess" not in svg
    assert "bruno: UNKNOWN, last label bedroom" in svg
    assert "bruno: no position, ghost: label" in svg


def test_fingerprint_that_is_a_list_is_unknown_and_render_completes(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    fp = site / "senses/map/rssi-fingerprint.json"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text("[1, 2, 3]")
    mr.configure(str(site))
    assert mr.fingerprint_footer() == "Leave-one-out: UNKNOWN (rssi-fingerprint.json is not an object)"
    _, svg = _render(site)
    assert "Leave-one-out: UNKNOWN" in svg


def _night_prior_doc(now):
    cell = {"p_active": 0.9, "n": 30, "heldout_n": 20,
            "heldout_days": 20, "beats_hand_set": True}
    return {"v": 2, "validation": "leave-one-day-out", "generated_utc": _iso(now),
            "rooms": {"bedroom": {"by_hour_utc": {"23": cell},
                                 "night_gate": {"adopted": True, "heldout_n": 20, "heldout_days": 20,
                                                "reason": "learned hour prior beats hand-set 0.4 on held-out night hours"}}}}


def test_night_prior_uses_exact_twenty_hour_and_day_cell_only_when_adopted(tmp_path):
    now = datetime.datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    assert mr.night_bedroom_prior(23) == (mr.NIGHT_BEDROOM, "hand-set prior %.1f" % mr.NIGHT_BEDROOM)

    doc = _night_prior_doc(now)
    doc["rooms"]["bedroom"]["night_gate"]["adopted"] = False
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "beats hand-set" in note

    doc["rooms"]["bedroom"]["night_gate"]["adopted"] = True
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == 0.9  # exactly 20 held-out hours over 20 dates

    cell = doc["rooms"]["bedroom"]["by_hour_utc"]["23"]
    cell.update(heldout_n=5, heldout_days=5)
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "5 held-out hours < 20" in note and "aggregate 20" in note

    cell.update(heldout_n=20, heldout_days=19)
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "19 held-out days < 20" in note

    cell["heldout_days"] = 20
    cell["beats_hand_set"] = False
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "did not beat" in note

    cell["beats_hand_set"] = True
    cell["p_active"] = "0.9"
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

    cell["p_active"] = 0.9
    cell["heldout_n"] = "20"
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

def test_adopted_gate_without_a_usable_hour_names_the_refusal(tmp_path):
    # An adopted gate with a thin hour cell keeps the hand-set constant (the hour is
    # not evidence), but the note must say which gate made that call, and a malformed
    # p_active must be named rather than silently falling through.
    now = datetime.datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    doc = _night_prior_doc(now)
    cell = doc["rooms"]["bedroom"]["by_hour_utc"]["23"]
    cell.update(heldout_n=5, heldout_days=5)
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "5 held-out hours < 20" in note
    # No cell at all for this hour inside an adopted gate: the level fallback, when recorded.
    del doc["rooms"]["bedroom"]["by_hour_utc"]["23"]
    doc["rooms"]["bedroom"]["night_gate"]["level"] = {"p_level": 0.31, "heldout_n": 20,
                                                     "heldout_days": 20}
    priors.write_text(json.dumps(doc))
    value, note = mr.room_prior("bedroom", 23)
    assert value == 0.31 and "room level prior 0.31" in note and "adopted gate" in note
    # A malformed p_active is named rather than silently falling through.
    doc["rooms"]["bedroom"]["by_hour_utc"]["23"] = dict(
        cell, heldout_n=20, heldout_days=20, beats_hand_set=True, p_active="0.9")
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "no numeric p_active" in note

def test_night_prior_tie_names_both_rooms_and_keeps_the_bedroom(tmp_path):
    # Live 23Z: bedroom hand-set 0.4 and living-room learned 0.4 tie; max() over
    # (bedroom, living_room) kept the bedroom and printed only its hand-set
    # refusal, so the pane read as if no living-room prior existed at that hour.
    now = datetime.datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    living_cell = {"p_active": 0.4, "n": 30, "heldout_n": 20,
                   "heldout_days": 20, "beats_hand_set": True}
    priors.write_text(json.dumps({
        "v": 2, "validation": "leave-one-day-out", "generated_utc": _iso(now),
        "rooms": {"living_room": {
            "by_hour_utc": {"23": living_cell},
            "night_gate": {"adopted": True, "heldout_n": 20, "heldout_days": 20,
                           "reason": "learned hour prior beats hand-set 0.4 on held-out night hours"}}}}))
    rows = {p: {"room": None, "confidence": "UNKNOWN", "why": "no room label ever",
                "age_h": 0.0} for p in mr.PEOPLE}
    mr.add_guesses(rows, {})
    # equal priors: the bedroom (the hand-set prior's room) stays the pick ...
    assert rows["ilya"]["guess"]["room"] == "bedroom"
    assert rows["ilya"]["guess"]["confidence"] == 0.4
    # ... but the evidence names both rooms' notes rather than only the bedroom's
    # refusal: the living room's learned 0.4 is a value, the bedroom's is a refusal
    evidence = rows["ilya"]["guess"]["evidence"]
    assert "tie at 0.40: bedroom hand-set prior 0.4" in evidence
    assert "living_room learned prior 0.40" in evidence

    # a strictly larger living-room prior still wins, and names only itself
    living_cell["p_active"] = 0.6
    priors.write_text(json.dumps({"v": 2, "validation": "leave-one-day-out",
                                  "generated_utc": _iso(now),
                                  "rooms": {"living_room": {
                                      "by_hour_utc": {"23": living_cell},
                                      "night_gate": {"adopted": True, "heldout_n": 20,
                                                     "heldout_days": 20, "reason": "beats"}}}}))
    mr.add_guesses(rows, {})
    assert rows["ilya"]["guess"]["room"] == "living_room"
    assert "night prior 21-05 UTC (assumed local night, living_room;" in rows["ilya"]["guess"]["evidence"]

def test_night_prior_rejects_legacy_validation_and_missing_day_count(tmp_path):
    now = datetime.datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    doc = _night_prior_doc(now)
    cell = doc["rooms"]["bedroom"]["by_hour_utc"]["23"]

    del doc["validation"]
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

    doc["validation"] = "final-six-day-holdout"
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

    doc["validation"] = "leave-one-day-out"
    del cell["heldout_days"]
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

    # A legacy v1 artifact has neither the validation marker nor independent-day evidence.
    doc["v"] = 1
    del doc["validation"]
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM


def test_night_prior_rejects_stale_undated_and_future_evidence(tmp_path):
    now = datetime.datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    doc = _night_prior_doc(now)

    doc["generated_utc"] = _iso(now - datetime.timedelta(hours=mr.PRIOR_STALE_HOURS, minutes=1))
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "stale" in note

    del doc["generated_utc"]
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "undated" in note

    doc["generated_utc"] = "not-a-time"
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

    doc["generated_utc"] = _iso(now + datetime.timedelta(minutes=2))
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == mr.NIGHT_BEDROOM and "future-dated" in note


def test_night_prior_malformed_documents_fail_closed(tmp_path):
    now = datetime.datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    priors.write_text("not json")
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM
    for non_object in ("[]", "null", "3", '{"night_bedroom": {"adopted": true}, "rooms": []}'):
        priors.write_text(non_object)
        assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM


def test_night_guess_uses_an_adopted_living_room_prior(tmp_path):
    # The living-room night gate is adopted in the retained artifact, but only the
    # bedroom prior used to be read at night. An adopted living-room cell that beats
    # the hand-set bedroom prior must drive Ilya's and Rozalia's night guess.
    now = datetime.datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    doc = _night_prior_doc(now)
    living_cell = {"p_active": 0.7, "n": 32, "heldout_n": 32,
                   "heldout_days": 32, "beats_hand_set": True}
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {"23": living_cell},
        "night_gate": {"adopted": True, "heldout_n": 32, "heldout_days": 32,
                       "reason": "learned hour prior beats hand-set 0.4 on held-out night hours"}}
    priors.write_text(json.dumps(doc))

    rows = {p: {"room": None, "confidence": "UNKNOWN", "why": "no room label ever", "age_h": 0.0}
            for p in mr.PEOPLE}
    mr.add_guesses(rows, {})
    assert rows["ilya"]["guess"]["room"] == "bedroom"   # bedroom 0.9 beats living room 0.7
    assert "bedroom" in rows["ilya"]["guess"]["evidence"]

    del doc["rooms"]["bedroom"]["by_hour_utc"]["23"]  # bedroom hour now unusable
    priors.write_text(json.dumps(doc))
    mr.add_guesses(rows, {})
    assert rows["ilya"]["guess"]["room"] == "living_room"
    assert rows["rozalia"]["guess"]["room"] == "living_room"
    assert "living_room" in rows["ilya"]["guess"]["evidence"]
    assert "learned camera-motion proxy, not occupancy" in rows["ilya"]["guess"]["evidence"]

    doc["rooms"]["living_room"]["night_gate"]["adopted"] = False
    priors.write_text(json.dumps(doc))
    mr.add_guesses(rows, {})
    assert rows["ilya"]["guess"]["room"] == "bedroom"   # hand-set night prior kept


def test_day_hour_uses_day_gate_not_an_adopted_night_gate(tmp_path):
    # Live 2026-12-13 09Z: the living-room night gate is adopted (pooled night
    # Brier 0.2289 < 0.2371) while its day window is scored separately. Until
    # this wake room_prior consulted only night_gate, so a night adoption
    # licensed day hours (the legend showed "77% unvalidated" at 09Z) and an
    # artifact with no day_gate at all still drove day guesses. Each window's
    # gate now governs its own hours; a missing day gate fails closed.
    now = datetime.datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    cell = {"p_active": 0.77, "n": 35, "heldout_n": 35,
            "heldout_days": 35, "beats_hand_set": True}
    doc = {"v": 2, "validation": "leave-one-day-out", "generated_utc": _iso(now),
           "rooms": {"living_room": {
               "by_hour_utc": {"10": cell},
               "night_gate": {"adopted": True, "heldout_n": 293, "heldout_days": 38,
                              "reason": "learned hour prior beats hand-set 0.4 on held-out night hours"}}}}
    priors.write_text(json.dumps(doc))
    # Legacy artifact (no day_gate): the night adoption must not drive 10Z.
    value, note = mr.room_prior("living_room", 10)
    assert value == mr.NIGHT_BEDROOM and "hand-set" in note
    # An adopted day gate earns the same cell by day.
    doc["rooms"]["living_room"]["day_gate"] = {
        "adopted": True, "heldout_n": 569, "heldout_days": 37,
        "reason": "learned hour prior beats hand-set 0.4 on held-out day hours"}
    priors.write_text(json.dumps(doc))
    assert mr.room_prior("living_room", 10)[0] == 0.77
    # And a rejected day gate refuses it again, night adoption notwithstanding.
    doc["rooms"]["living_room"]["day_gate"]["adopted"] = False
    priors.write_text(json.dumps(doc))
    assert mr.room_prior("living_room", 10)[0] == mr.NIGHT_BEDROOM


def _write_rssi_table(site, **vantage):
    mapdir = Path(site) / "senses" / "map"
    mapdir.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    row = {"vantage": "redmi10", "rssi": -48.0}
    row.update(vantage)
    (mapdir / "rssi-table.json").write_text(json.dumps(
        {"generated_at": stamp, "vantages": [row]}))
    (mapdir / "label-rssi-vectors.json").write_text(json.dumps(
        {"moments": [_moment("ilya", "bedroom", -45.0), _moment("rozalia", "kitchen_stall", -55.0)]}))


def test_rssi_age_uses_phone_clock_lag_not_raw_stamp(tmp_path):
    # raw 200 s > the 180 s gate, but the phone stamp is 152 s behind: the vector is 48 s old
    site = _site(tmp_path, _activity({}))
    _write_rssi_table(site, rssi_age_s=200, phone_stamp_lag_s=152)
    state, _ = _render(site)
    assert state["rssi"]["state"] == "fresh"
    txt = state["rssi"]["text"]
    assert "measured 48 s ago" in txt
    assert "phone stamp 152 s behind host" in txt
    assert "raw stamp age 3 min" in txt
    twin = (Path(site) / "senses" / "map" / "apartment-map.txt").read_text()
    assert "measured 48 s ago" in twin


def test_rssi_without_usable_lag_is_unknown_not_a_guess(tmp_path):
    site = _site(tmp_path, _activity({}))
    for row in ({"rssi_age_s": 1}, {"rssi_age_s": 1, "phone_stamp_lag_s": 900},
                {"rssi_age_s": 400, "phone_stamp_lag_s": 152}):
        _write_rssi_table(site, **row)
        state, _ = _render(site)
        assert state["rssi"]["state"] == "UNKNOWN"
        assert "phone clock lag" in state["rssi"]["text"] or "stale" in state["rssi"]["text"]


def test_fingerprint_footer_names_measured_age_and_raw_stamp(tmp_path):
    site = _site(tmp_path, _activity({}))
    mr.configure(str(site))
    fp = Path(site) / "senses" / "map" / "rssi-fingerprint.json"
    fp.parent.mkdir(parents=True, exist_ok=True)
    doc = {"loo": {"correct": 0, "n": 3, "majority_baseline_accuracy": 0.67},
           "live": {"state": "fresh", "dbm": -48.0, "rssi_age_s": 155.0,
                    "phone_stamp_lag_s": 152.5, "effective_age_s": 2.5}}
    fp.write_text(json.dumps(doc))
    footer = mr.fingerprint_footer()
    assert "measured 2 s ago" in footer
    assert "phone stamp 152 s behind host" in footer
    assert "raw stamp age 2 min" in footer

    doc["live"] = {"state": "fresh", "dbm": -48.0, "rssi_age_s": 155.0}
    fp.write_text(json.dumps(doc))
    footer = mr.fingerprint_footer()
    assert "clock correction UNKNOWN" in footer
    assert "raw stamp age 2 min" in footer


def _router_station(site, rows):
    path = site / "senses/map/router-station-redmi10.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _rs_row(ts, dbm):
    return {"ts": ts, "clients": [{"name": "Redmi-10", "dbm": dbm}]}


def test_router_station_footer_reports_days_and_negative_drift(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    # day 0 at -30 dBm, day 1 at -32, day 2 at -36: slope -3 dBm/day
    _router_station(site, [
        _rs_row(1796000000, -30), _rs_row(1796001000, -30),
        _rs_row(1796086400, -32), _rs_row(1796087400, -32),
        _rs_row(1796172800, -36), _rs_row(1796173800, -36),
    ])
    _, svg = _render(site)
    assert "3 observed dates/3 calendar days" in svg
    assert "median -30 to -36 dBm" in svg
    assert "drift -3.00 dBm/day" in svg
    assert "latest date 2 samples" in svg
    assert "negative=weaker" in svg


def test_router_station_footer_uses_calendar_days_when_a_day_is_missing(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    # Day 1 is absent: the -4 dBm change spans two calendar days, so drift is -2/day.
    _router_station(site, [
        _rs_row(1796000000, -30),
        _rs_row(1796172800, -34),
    ])
    _, svg = _render(site)
    assert "2 observed dates/3 calendar days" in svg
    assert "median -30 to -34 dBm" in svg
    assert "drift -2.00 dBm/day" in svg
    assert "latest date 1 sample" in svg


def test_router_station_footer_single_day_is_unknown_not_zero_slope(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _router_station(site, [_rs_row(1796000000, -30), _rs_row(1796001000, -31)])
    _, svg = _render(site)
    assert "Router-station RSSI: UNKNOWN (only 1 day(s)" in svg
    assert "drift" not in svg


def test_rssi_motion_footer_reports_router_correlation_and_limits(tmp_path):
    site = _site(tmp_path, _activity({}))
    mr.configure(str(site))
    path = site / "senses/map/rssi-motion-router-station.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "generated_utc": mr.NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "vantage": "router-station", "state": "SIGNAL", "newest_rssi_age_s": 22,
        "house": {
            "joined": 739, "active": 83,
            "auc": {"rssi_std": 0.639, "level_dev": 0.460},
            "p_shift_null": {"rssi_std": 0.048},
            "stratified_by_hour": {"hours_used": 14,
                                    "p_shift_null": {"rssi_std": 0.111}},
        },
        "phone_motion_unknown_buckets": 740,
    }))

    _, svg = _render(site)

    assert "router-station" in svg
    assert "house-wide correlation only," in svg
    assert "not room presence or occupancy" in svg
    assert "AUC 0.639 vs level" in svg
    assert "0.460; day-shift p=0.048" in svg
    assert "hour-stratified p=0.111" in svg
    assert "phone motion UNKNOWN" in svg
    assert "newest RSSI 22 s old" in svg


def test_rssi_motion_footer_names_failed_verdict_gate(tmp_path):
    site = _site(tmp_path, _activity({}))
    mr.configure(str(site))
    path = site / "senses/map/rssi-motion-router-station.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "generated_utc": mr.NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "vantage": "router-station", "state": "NO_SIGNAL", "newest_rssi_age_s": 257,
        "house": {
            "joined": 1567, "active": 237,
            "auc": {"rssi_std": 0.587, "rssi_step": 0.585, "level_dev": 0.509},
            "p_shift_null": {"rssi_std": 0.04, "rssi_step": 0.04},
            "best_variance_feature": "rssi_std", "lead_over_level": 0.078,
            "stratified_by_hour": {"hours_used": 18,
                                    "p_shift_null": {"rssi_std": 0.04}},
        },
        "phone_motion_unknown_buckets": 2316,
    }))
    footer = mr.rssi_motion_footer()
    assert ("NO_SIGNAL (gate failed: auc 0.587 < 0.60); "
            "variability AUC 0.587 vs level 0.509") in footer
    # A report without the gate inputs keeps the old wording and invents no threshold.
    doc = json.loads(path.read_text())
    doc["house"].pop("lead_over_level")
    path.write_text(json.dumps(doc))
    old = mr.rssi_motion_footer()
    assert "NO_SIGNAL; variability AUC 0.587" in old
    assert "gate failed" not in old


def test_rssi_motion_footer_keeps_stale_or_missing_report_unknown(tmp_path):
    site = _site(tmp_path, _activity({}))
    mr.configure(str(site))

    assert "UNKNOWN" in mr.rssi_motion_footer()
    path = site / "senses/map/rssi-motion-router-station.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "generated_utc": "2020-01-01T00:00:00Z", "vantage": "router-station",
        "state": "SIGNAL", "house": {},
    }))
    assert "UNKNOWN" in mr.rssi_motion_footer()


def test_rssi_motion_footer_rejects_impossible_numeric_summary(tmp_path):
    site = _site(tmp_path, _activity({}))
    mr.configure(str(site))
    path = site / "senses/map/rssi-motion-router-station.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_utc": mr.NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "vantage": "router-station", "state": "SIGNAL", "newest_rssi_age_s": 22,
        "house": {"joined": 10, "active": 8,
                  "auc": {"rssi_std": 0.72, "level_dev": 0.46},
                  "p_shift_null": {"rssi_std": 0.04},
                  "stratified_by_hour": {"p_shift_null": {"rssi_std": 0.08}}},
        "phone_motion_unknown_buckets": 10,
    }
    malformed = []
    bad_auc = json.loads(json.dumps(report))
    bad_auc["house"]["auc"]["rssi_std"] = 1.2
    malformed.append(bad_auc)
    bad_p = json.loads(json.dumps(report))
    bad_p["house"]["p_shift_null"]["rssi_std"] = 1.1
    malformed.append(bad_p)
    bad_counts = json.loads(json.dumps(report))
    bad_counts["house"].update(joined=10, active=12)
    malformed.append(bad_counts)
    for doc in malformed:
        path.write_text(json.dumps(doc))
        assert "UNKNOWN" in mr.rssi_motion_footer()


def test_router_station_footer_missing_file_is_unknown(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _, svg = _render(site)
    assert "Router-station RSSI: UNKNOWN" in svg


def test_router_station_footer_skips_bad_rows_and_other_clients(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _router_station(site, [
        _rs_row(1796000000, -30),
        {"ts": 1796000100, "clients": [{"name": "Other", "dbm": -10}]},
        {"ts": "not-a-number", "clients": []},
        "not json",
        _rs_row(1796086400, -40),
    ])
    _, svg = _render(site)
    assert "2 observed dates/2 calendar days" in svg
    assert "drift -10.00 dBm/day" in svg
    assert "2 unreadable rows" in svg


def test_router_station_footer_survives_non_finite_and_out_of_range_ts(tmp_path):
    site = _site(tmp_path, _activity({}))
    _floorplan(site)
    _router_station(site, [
        _rs_row(1796000000, -30),
        {"ts": float("nan"), "clients": [{"name": "Redmi-10", "dbm": -5}]},
        {"ts": 1e300, "clients": [{"name": "Redmi-10", "dbm": -5}]},
        _rs_row(1796086400, -40),
    ])
    _, svg = _render(site)
    assert "2 calendar days" in svg
    assert "drift -10.00 dBm/day" in svg
    assert "2 unreadable rows" in svg


def test_day_learned_prior_places_only_household_members_not_unlabeled_bruno(monkeypatch):
    # the learned day prior is a camera-motion proxy, not occupancy: it may guess
    # for Ilya and Rozalia, never for a person with no label (Bruno)
    monkeypatch.setattr(mr, "in_night", lambda hour: False)
    monkeypatch.setattr(mr, "phone_home", lambda: (None, "phone: test"))
    monkeypatch.setattr(mr, "room_prior",
                        lambda room, hour: (0.9 if room == "living_room" else 0.7, "test prior"))
    rows = {p: {"room": None, "confidence": None, "age_h": 0.0, "why": "none"} for p in mr.PEOPLE}
    mr.add_guesses(rows, {})
    assert rows["ilya"]["guess"]["room"] == "living_room"   # the higher of the two rooms
    assert "camera-motion proxy, not occupancy" in rows["ilya"]["guess"]["evidence"]
    assert rows["rozalia"]["guess"]["room"] == "living_room"
    assert rows["bruno"]["guess"]["room"] is None


def test_day_guess_takes_the_higher_bedroom_prior_too(tmp_path):
    # Live 2026-12-15 11Z: bedroom learned 0.88, living room 0.74, and the day
    # branch read only the living room, so the guess said living_room 0.74. Both
    # rooms' day hours are learned and gated; by day the max is the same rule as
    # night, with the same tie note.
    now = datetime.datetime(2026, 12, 15, 11, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    cell = {"n": 30, "heldout_n": 30, "heldout_days": 30, "beats_hand_set": True}
    priors.write_text(json.dumps({
        "v": 2, "validation": "leave-one-day-out", "generated_utc": _iso(now),
        "rooms": {
            "bedroom": {"by_hour_utc": {"11": dict(cell, p_active=0.88)},
                        "day_gate": {"adopted": True, "heldout_n": 300, "heldout_days": 30}},
            "living_room": {"by_hour_utc": {"11": dict(cell, p_active=0.74)},
                            "day_gate": {"adopted": True, "heldout_n": 300, "heldout_days": 30}}}}))
    rows = {p: {"room": None, "confidence": "UNKNOWN", "why": "no room label ever",
                "age_h": 0.0} for p in mr.PEOPLE}
    mr.add_guesses(rows, {})
    assert rows["ilya"]["guess"]["room"] == "bedroom"
    assert rows["ilya"]["guess"]["confidence"] == 0.88
    assert "day prior 11 UTC" in rows["ilya"]["guess"]["evidence"]
    assert "bedroom; learned prior 0.88" in rows["ilya"]["guess"]["evidence"]

    # equal priors keep the bedroom but name both notes, as at night
    doc = json.loads(priors.read_text())
    doc["rooms"]["living_room"]["by_hour_utc"]["11"]["p_active"] = 0.88
    priors.write_text(json.dumps(doc))
    mr.add_guesses(rows, {})
    assert rows["ilya"]["guess"]["room"] == "bedroom"
    assert "tie at 0.88" in rows["ilya"]["guess"]["evidence"]


def _fingerprint_module():
    spec = importlib.util.spec_from_file_location(
        "rssi_fingerprint", ROOT / "tools/rssi_fingerprint.py")
    fp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fp)
    return fp


def test_loo_majority_baseline_is_a_tie_aware_guess():
    # A tie is no credit for nearest-neighbour. A majority guess between k tied
    # leaders is right with expected probability 1/k, so the baseline gets that share.
    fp = _fingerprint_module()
    moments = [
        {"who": "a", "room": "bedroom", "dbm": -60},
        {"who": "b", "room": "bedroom", "dbm": -60},
        {"who": "c", "room": "kitchen_stall", "dbm": -60},
    ]
    res = fp.loo(moments)
    # fold a leaves bedroom(b) + kitchen_stall(c): a 1:1 tie, held-out bedroom -> 1/2;
    # fold b is the same -> 1/2; fold c leaves bedroom 2:0, held-out kitchen -> 0
    assert res["correct"] == 0
    assert res["majority_baseline_accuracy"] == round(1 / 3, 2)


def test_loo_majority_baseline_counts_a_held_out_leader_as_a_hit():
    # 2 bedroom vs 3 kitchen_stall, all at one dBm. Each kitchen_stall fold leaves a
    # 2:2 leader tie; the held-out room is kitchen_stall, which sorts after bedroom,
    # so a first-of-sorted tie-break scores it as a miss while a real majority guess
    # has nowhere else to land. Each bedroom fold leaves a 3:1 kitchen_stall lead.
    fp = _fingerprint_module()
    moments = [
        {"who": "a", "room": "bedroom", "dbm": -60},
        {"who": "b", "room": "bedroom", "dbm": -60},
        {"who": "c", "room": "kitchen_stall", "dbm": -60},
        {"who": "d", "room": "kitchen_stall", "dbm": -60},
        {"who": "e", "room": "kitchen_stall", "dbm": -60},
    ]
    res = fp.loo(moments)
    # folds c/d/e tie 2:2, each worth 1/2; folds a/b miss (kitchen leads 3:1)
    assert res["majority_baseline_accuracy"] == round(1.5 / 5, 2)


def test_refused_night_gate_keeps_the_rooms_measured_level(tmp_path):
    # Live 2026-12-18: a refused window's base rate scored better than the hand-set 0.4
    # (bedroom day 0.2479 vs 0.2696, bedroom night 0.2085 vs 0.2177). A refusal that
    # carries the producer's level uses it; one without a level keeps the hand-set prior.
    now = datetime.datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    site = Path(_site(tmp_path, _activity({})))
    mr.configure(str(site), now)
    priors = site / "senses/map/priors.json"
    priors.parent.mkdir(parents=True, exist_ok=True)
    doc = _night_prior_doc(now)
    gate = doc["rooms"]["bedroom"]["night_gate"]
    gate["adopted"] = False
    gate["reason"] = "learned prior 0.21 beats hand-set 0.4 but not the night base rate 0.20"
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

    gate["level"] = {"p_level": 0.29, "brier_level": 0.2085, "brier_hand_set": 0.2177,
                     "heldout_n": 97, "heldout_days": 29}
    priors.write_text(json.dumps(doc))
    value, note = mr.night_bedroom_prior(23)
    assert value == 0.29
    assert note.startswith("room level prior 0.29 (") and "not the night base rate" in note

    # A level refused by the newest-days forward slice is not kept either: the
    # renderer falls back to the hand-set constant, as the producer's refusal says.
    gate["level"] = {"p_level": 0.29, "brier_level": 0.2085, "brier_hand_set": 0.2177,
                     "heldout_n": 97, "heldout_days": 29,
                     "forward_confirmed": False, "forward_n": 21,
                     "forward_days": 7, "forward_brier_level": 0.22,
                     "forward_brier_hand_set": 0.2076}
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

    # A non-numeric level is not a level: the hand-set constant stays.
    gate["level"] = {"p_level": "0.29"}
    priors.write_text(json.dumps(doc))
    assert mr.night_bedroom_prior(23)[0] == mr.NIGHT_BEDROOM

def test_historical_room_with_dark_interval_is_not_called_unreachable(tmp_path):
    # Live 2026-12-19: the bedroom camera delivered dark rows every ~5 min from 21:03Z; the
    # room line must say the frames are too dark to use, not that the camera is unreachable.
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["newest_frame_by_room"] = {"bedroom": _iso(now - datetime.timedelta(hours=5))}
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "21:03Z", "to_utc": _iso(now)[11:16] + "Z", "minutes": 300, "open": True,
         "class": "dark", "arrived": 54,
         "reason": "camera delivered 54 frame(s), all too dark to use (dark, not unreachable)"}]}}
    site = _site(tmp_path, activity)
    state, svg = _render(site)
    act = state["room_activity"]["bedroom"]
    assert act["cause"] == "camera frames arriving too dark to use (dark, not unreachable)"
    assert "camera unreachable or blind" not in act["reason"]
    assert "camera unreachable or blind" not in svg
    assert "too dark to use" in svg


def test_historical_room_with_silent_interval_still_names_unreachable(tmp_path):
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "20:50Z", "to_utc": "06:02Z", "minutes": 551, "class": "silent",
         "reason": "no frame arrived for over 300 s: camera unreachable or blind"}]}}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    assert state["room_activity"]["bedroom"]["cause"] == "camera unreachable or blind"

def test_historical_room_with_attempted_interval_keeps_mixed_causes(tmp_path):
    # An attempted span mixes row causes (unreachable and blind rows): name it as mixed
    # rather than picking one. Live 2026-12-19: 16 such bedroom spans after the split.
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "21:19Z", "to_utc": "05:35Z", "minutes": 496, "class": "attempted", "arrived": 110,
         "causes": ["unreachable", "blind"],
         "reason": "camera delivered 110 row(s) in the span, none a usable frame"}]}}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    assert state["room_activity"]["bedroom"]["cause"] == "camera delivered rows with no usable frame (mixed causes)"

def test_historical_room_with_unreachable_interval_names_the_host(tmp_path):
    # The commonest bedroom cause is the Mac host failing ssh/scp, not a blind camera;
    # "camera answering" would be false for it (5,408 retained rows say mac_unreachable).
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "21:19Z", "to_utc": "05:35Z", "minutes": 496, "class": "unreachable", "arrived": 110,
         "reason": "camera host unreachable: 110 row(s) could not reach it"}]}}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    assert state["room_activity"]["bedroom"]["cause"] == "camera host unreachable (ssh/scp failed, no frame)"

def test_historical_room_with_no_camera_interval_names_missing_device(tmp_path):
    # Live 2026-12-22: the Mac answered ssh and reported no camera device
    # (mac_no_camera). Calling that "host unreachable" would be false.
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "09:47Z", "to_utc": "10:04Z", "minutes": 17, "class": "no_camera", "arrived": 5,
         "reason": "camera host answered but had no camera device: 5 row(s) (device missing, not unreachable)"}]}}
    site = _site(tmp_path, activity)
    state, svg = _render(site)
    assert state["room_activity"]["bedroom"]["cause"] == (
        "camera host reachable but has no camera device (device missing, not unreachable)")
    assert "camera host unreachable" not in state["room_activity"]["bedroom"]["reason"]
    assert "no camera device" in svg

def test_historical_room_with_blind_interval_says_the_camera_answered(tmp_path):
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "21:19Z", "to_utc": "05:35Z", "minutes": 496, "class": "blind", "arrived": 110,
         "reason": "camera answered and saw nothing"}]}}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    assert state["room_activity"]["bedroom"]["cause"] == "camera answering but blind (lens covered or too dark for it)"

def test_open_span_outranks_a_later_looking_closed_label(tmp_path):
    # Live shape 2026-12-19: the closed 21:19-05:35Z span sorts after the open 21:03-02:26Z
    # dark span by its bare HH:MM label. The open span is the current one and must win.
    now = _now()
    yesterday = now - datetime.timedelta(days=1)
    activity = _activity({"bedroom": [_bucket(yesterday, 0.2)]})
    activity["summary"] = {"unknown_intervals": {"bedroom": [
        {"from_utc": "21:19Z", "to_utc": "05:35Z", "minutes": 496, "class": "attempted", "arrived": 110},
        {"from_utc": "21:03Z", "to_utc": "02:26Z", "minutes": 323, "class": "dark", "arrived": 72, "open": True}]}}
    site = _site(tmp_path, activity)
    state, _ = _render(site)
    assert state["room_activity"]["bedroom"]["cause"] == "camera frames arriving too dark to use (dark, not unreachable)"

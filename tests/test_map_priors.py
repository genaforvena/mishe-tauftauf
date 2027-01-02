"""Map priors learner: unavailable hours are excluded and adoption needs an independent-day win."""
import datetime
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("map_priors", ROOT / "tools/map_priors.py")
mp = importlib.util.module_from_spec(spec)
sys.modules["map_priors"] = mp
spec.loader.exec_module(mp)

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 11, 30, 23, 30, tzinfo=UTC)


def _site(tmp_path, rows):
    site = tmp_path / "site"
    feat = site / "features"
    feat.mkdir(parents=True)
    (feat / "house-hourly.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return site


def _row(days_ago, hour, motion, unavailable=0):
    base = NOW.replace(minute=0, second=0, microsecond=0)
    t = int((base - datetime.timedelta(days=days_ago)).replace(hour=hour).timestamp())
    return {"t": t, "v": 1,
            "camera": {"bedroom": {"motion": motion, "n": 14, "unavailable": unavailable}}}


def _pattern_rows(days):
    rows = []
    for day in days:
        rows += [_row(day, 21, 0.9), _row(day, 22, 0.9),
                 _row(day, 23, 0.001), _row(day, 0, 0.001)]
    return rows


def _build(tmp_path, rows):
    return mp.build(str(_site(tmp_path, rows)), NOW)


def test_unavailable_hours_are_excluded_from_the_series(tmp_path):
    # The newest date is entirely unavailable despite carrying motion numbers. Only the four
    # other UTC dates may choose the deployed threshold, counts, or held-out evidence.
    rows = [_row(0, h, 0.9, unavailable=14) for h in range(24)]
    rows += [_row(d, h, 0.9) for d in range(1, 5) for h in range(24)]
    out = _build(tmp_path, rows)
    assert out["v"] == 2 and out["validation"] == "leave-one-day-out"
    assert {k: out["room_hours"]["bedroom"][k] for k in ("total", "camera_available", "usable_days")} == {
        "total": 120, "camera_available": 96, "usable_days": 4}
    bedroom = out["rooms"]["bedroom"]
    assert bedroom["train_hours"] == 96
    assert bedroom["median_motion"] == 0.9
    cell = bedroom["by_hour_utc"]["12"]
    assert cell["n"] == 4 and cell["heldout_n"] == 4 and cell["heldout_days"] == 4


def test_night_supply_counts_unavailable_night_hours(tmp_path):
    # Day rows are usable; every night-window hour (21-05 UTC) on the newest date is
    # all-unavailable while the older date is usable. The day count can be met from one
    # usable night hour per date, so the separate night counts must show the gap.
    rows = [_row(0, h, 0.9) for h in range(6, 18)]
    rows += [_row(0, h, 0.9, unavailable=14) for h in (21, 22, 23, 0, 1, 2, 3, 4)]
    rows += [_row(1, h, 0.9) for h in range(24)]
    cell = _build(tmp_path, rows)["room_hours"]["bedroom"]
    # Night window is 21-05 UTC: 8 hours per date, 16 rows over two dates, of which
    # the newest date's 8 are all-unavailable.
    assert cell["night"] == 16 and cell["night_unavailable"] == 8


def test_night_supply_counts_ok_frames_without_motion_as_observed(tmp_path):
    # household_features writes motion only from consecutive ok-frame pairs within
    # 300 s, so an hour with ok frames but no pair has no motion number yet was
    # observed. Count it as night supply, not as unavailable: the loss share is
    # about frames the camera could not read, not about pair gaps.
    rows = [_row(0, h, 0.9) for h in range(6, 18)]
    rows += [_row(0, 21, None), _row(0, 22, 0.9, unavailable=14)]
    cell = _build(tmp_path, rows)["room_hours"]["bedroom"]
    assert cell["night"] == 2 and cell["night_unavailable"] == 1


def test_all_unavailable_store_is_unknown_not_a_prior(tmp_path):
    rows = [_row(10, h, 0.9, unavailable=14) for h in range(24)]
    out = _build(tmp_path, rows)
    assert "camera-available" in out["room_hours"]["bedroom"]["note"]
    assert "bedroom" not in out["rooms"]

def test_zero_frame_hour_with_motion_is_not_usable_evidence(tmp_path):
    # household_features writes motion only from ok-frame pairs, so n == 0 with a
    # motion number is contradictory store content, not an observed hour. The old
    # ``or n_frames == 0`` exemption admitted it; every frame-less hour must stay out
    # of the series so it cannot choose the threshold or score a held-out fold.
    rows = [_row(d, h, 0.9) for d in range(1, 5) for h in range(8, 12)]
    rows += [{"t": _row(0, 10, None)["t"], "v": 1,
              "camera": {"bedroom": {"n": 0, "motion": 0.9, "unavailable": 0}}}]
    cell = _build(tmp_path, rows)["room_hours"]["bedroom"]
    assert cell["total"] == 17 and cell["camera_available"] == 16

def test_night_supply_counts_blind_only_hours_as_unavailable(tmp_path):
    # A blind frame carries no image, exactly like an unavailable transfer, but the
    # producer counts it under "blind". An hour with every frame blind must not read
    # as observed night supply just because n > 0 and unavailable == 0: live
    # 2026-12-13, two bedroom night hours were 13 of 13 blind and counted observed.
    rows = [_row(0, h, 0.9) for h in range(6, 18)]
    rows += [{"t": _row(0, 22, None)["t"], "v": 1,
              "camera": {"bedroom": {"n": 13, "unavailable": 0, "blind": 13}}},
             _row(0, 21, 0.9, unavailable=14)]
    cell = _build(tmp_path, rows)["room_hours"]["bedroom"]
    assert cell["night"] == 2 and cell["night_unavailable"] == 2

def test_night_supply_counts_dark_flat_only_hours_as_unavailable(tmp_path):
    # A dark_flat ok frame carries no usable image, but the producer counts it
    # under "dark_flat", not "blind"/"unavailable". Live 2026-12-12 21Z: 9 of
    # 13 bedroom frames were dark_flat ok (plus 4 unavailable) and the hour
    # still carried a motion number from dark pairs, counting as observed.
    rows = [_row(0, h, 0.9) for h in range(6, 18)]
    rows += [{"t": _row(0, 21, None)["t"], "v": 1,
              "camera": {"bedroom": {"n": 13, "unavailable": 4, "blind": 0,
                                     "dark_flat": 9, "motion": 0.00107}}},
             _row(0, 22, 0.9, unavailable=14)]
    out = _build(tmp_path, rows)
    cell = out["room_hours"]["bedroom"]
    assert cell["night"] == 2 and cell["night_unavailable"] == 2
    # The dark_flat hour's motion number is not usable evidence either.
    assert cell["camera_available"] == 12

def test_night_supply_reads_pre_dark_flat_key_hours_from_luma(tmp_path):
    # Store rows written before the producer counted dark_flat carry no key, so
    # the explicit count reads 0 for exactly the dark hours. Live 2026-12-12
    # 21Z/22Z: no dark_flat key, luma_max 0.96/0.67, motion from dark pairs;
    # both counted observed. A pre-key hour whose every usable frame is under
    # the producer dark threshold is no-image; one at ordinary night luma is not.
    rows = [_row(0, h, 0.9) for h in range(6, 18)]
    rows += [{"t": _row(0, 21, None)["t"], "v": 1,
              "camera": {"bedroom": {"n": 13, "unavailable": 4, "blind": 0,
                                     "luma_max": 0.96, "motion": 0.00107}}},
             {"t": _row(0, 22, None)["t"], "v": 1,
              "camera": {"bedroom": {"n": 13, "unavailable": 0, "blind": 2,
                                     "luma_max": 16.0, "motion": 0.00138}}}]
    cell = _build(tmp_path, rows)["room_hours"]["bedroom"]
    assert cell["night"] == 2 and cell["night_unavailable"] == 1
    # The 22Z hour's every frame is under luma 20 and the row predates dim_pairs:
    # its motion rests on sensor-floor pairs, so it is observed supply but not
    # usable evidence. (Was 13 before the dim-motion exclusion.)
    assert cell["camera_available"] == 12

def test_pre_fix_all_dim_hour_is_not_usable_evidence(tmp_path):
    # Rows written before the producer excluded dim pairs carry no dim_pairs
    # key and their motion may rest entirely on sensor-floor pairs (every
    # frame under luma 20). Such an hour is unusable evidence, not a still
    # hour. A fixed-producer row carries dim_pairs and its motion is already
    # clean, so it stays usable even when its frames are dim.
    rows = [_row(0, h, 0.9) for h in range(6, 18)]
    rows += [{"t": _row(0, 21, None)["t"], "v": 1,
              "camera": {"bedroom": {"n": 13, "unavailable": 0, "blind": 0,
                                     "luma_max": 16.0, "motion": 0.00138}}},
             {"t": _row(0, 22, None)["t"], "v": 1,
              "camera": {"bedroom": {"n": 13, "unavailable": 0, "blind": 0,
                                     "luma_max": 16.0, "dim_pairs": 12,
                                     "motion": 0.00138}}}]
    cell = _build(tmp_path, rows)["room_hours"]["bedroom"]
    assert cell["camera_available"] == 13

def test_partly_available_hour_keeps_its_motion_reading(tmp_path):
    # One unavailable frame in an hour does not erase the hour: its motion is the
    # mean over the ok-frame pairs, so it is evidence. Only an hour with every
    # frame unavailable is dropped (the previous test). Counting 13 of 14 frames
    # as unusable here would discard the whole day.
    rows = [_row(0, h, 0.9, unavailable=1) for h in range(24)]
    rows += [_row(d, h, 0.001) for d in range(1, 5) for h in range(24)]
    out = _build(tmp_path, rows)
    assert out["room_hours"]["bedroom"]["camera_available"] == 120
    assert out["rooms"]["bedroom"]["train_hours"] == 120

def test_living_room_learned_from_its_own_camera_channel(tmp_path):
    rows = []
    for day in range(20):
        base = NOW.replace(minute=0, second=0, microsecond=0)
        for h, motion in ((21, 0.9), (22, 0.1)):
            t = int((base - datetime.timedelta(days=day)).replace(hour=h).timestamp())
            rows.append({"t": t, "v": 1,
                         "camera": {"living room": {"motion": motion, "n": 14, "unavailable": 0}}})
    out = _build(tmp_path, rows)
    assert "living_room" in out["rooms"] and "bedroom" not in out["rooms"]
    night = out["rooms"]["living_room"]["night_gate"]
    assert night["adopted"] is True and night["heldout_days"] == 20


def test_camera_night_dates_count_only_usable_night_hours(tmp_path):
    # Day hours carry usable rows, but every hour in the assumed night window
    # (21-05 UTC) is unavailable: no independent date can contribute a held-out
    # night hour, so the gate's day ceiling is camera supply, not the fit. Hours
    # outside the window are camera-available and still learnable.
    rows = [_row(0, h, 0.9) for h in range(6, 18)]
    for day in range(1, 40):
        rows += [_row(day, h, 0.9) for h in range(6, 18)]
        rows += [_row(day, h, 0.9, unavailable=14) for h in (21, 22, 23, 0, 1, 2, 3, 4)]
    out = _build(tmp_path, rows)
    cell = out["room_hours"]["bedroom"]
    assert cell["camera_night_dates"] == 0
    assert cell["usable_days"] == 40 and cell["camera_available"] == 480
    # Day hours alone cannot supply a held-out night hour: the gate counts zero
    # of both and stays unadopted rather than claiming a learned night prior.
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["heldout_n"] == 0 and night["heldout_days"] == 0
    assert night["adopted"] is False and "below gate" in night["reason"]
    assert "note" not in cell


def test_twenty_independent_days_can_clear_the_unchanged_hour_gate(tmp_path):
    out = _build(tmp_path, _pattern_rows(range(20)))
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["adopted"] is True
    assert night["heldout_n"] == 80 and night["heldout_n"] >= mp.MIN_HELDOUT
    assert night["heldout_days"] == 20
    assert night["brier_learned"] == 0.0 < night["brier_hand_set"] == 0.26
    cell = out["rooms"]["bedroom"]["by_hour_utc"]["21"]
    assert cell["heldout_n"] == 20 and cell["heldout_days"] == 20
    assert cell["beats_hand_set"] is True
    # Deployment uses every usable hour, not one validation fold.
    assert cell["p_active"] == 1.0 and cell["n"] == 20


def test_many_heldout_hours_from_too_few_dates_cannot_adopt(tmp_path):
    out = _build(tmp_path, _pattern_rows(range(5)))
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["heldout_n"] == 20
    assert night["heldout_days"] == 5
    assert night["brier_learned"] == 0.0 < night["brier_hand_set"] == 0.26
    assert night["adopted"] is False
    assert "days 5/20" in night["reason"] and "hand-set" in night["reason"]
    cell = out["rooms"]["bedroom"]["by_hour_utc"]["21"]
    assert cell["heldout_n"] == 5 and cell["heldout_days"] == 5
    assert cell["beats_hand_set"] is True


def test_one_usable_day_remains_unknown_not_a_fitted_prior(tmp_path):
    rows = [_row(0, h, 0.9 if h in (21, 22) else 0.001) for h in range(24)]
    out = _build(tmp_path, rows)
    assert out["room_hours"]["bedroom"]["camera_available"] == 24
    assert out["room_hours"]["bedroom"]["usable_days"] == 1
    assert "days (1)" in out["room_hours"]["bedroom"]["note"]
    assert "UNKNOWN" in out["room_hours"]["bedroom"]["note"]
    assert "bedroom" not in out["rooms"]


def test_thin_heldout_keeps_hand_set(tmp_path):
    rows = []
    for day in range(2):
        rows += [_row(day, 21, 0.9), _row(day, 22, 0.9), _row(day, 23, 0.001)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["adopted"] is False
    assert night["heldout_n"] == 6 and night["heldout_days"] == 2
    assert "below gate" in night["reason"] and "hand-set" in night["reason"]

def test_night_base_rate_is_scored_so_a_level_win_is_not_an_hour_shape(tmp_path):
    # Every night hour is equally active: the per-hour prior is one flat rate, so it
    # beats the hand-set 0.4 only because the room's level is high. The base rate is
    # the same flat prediction fitted on each fold's training hours, so it ties the
    # learned prior, and the reason must not claim an hour shape.
    rows = [_row(day, h, 0.9) for day in range(20) for h in (21, 22, 23, 0)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    # A level win is still a win over the constant the renderer would otherwise
    # use, so it is adopted; only the reason must not claim an hour shape, and
    # the clustered check (which governs a shape win over the base rate) is not
    # what refuses it.
    assert night["adopted"] is True
    assert night["brier_learned"] == night["brier_night_base"] == 0.0
    assert night["brier_learned"] < night["brier_hand_set"]
    assert "not the night base rate" in night["reason"]
    assert "learned hour prior Brier" in night["reason"]
    assert "room level (activity rate)" in night["reason"]


def test_night_base_rate_recorded_and_beaten_by_a_real_hour_shape(tmp_path):
    rows = []
    for day in range(20):
        rows += [_row(day, 21, 0.9), _row(day, 22, 0.9),
                 _row(day, 23, 0.1), _row(day, 0, 0.1)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["brier_learned"] < night["brier_night_base"] < night["brier_hand_set"]
    assert "and the night base rate" in night["reason"]
    assert "learned hour prior's Brier beats hand-set" in night["reason"]


def test_main_writes_priors_json_atomically(tmp_path):
    rows = _pattern_rows(range(2))
    site = _site(tmp_path, rows)
    rc = mp.main(["--site", str(site), "--now", str(NOW.timestamp())])
    assert rc == 0
    doc = json.loads((site / "senses/map/priors.json").read_text())
    assert doc["v"] == 2 and doc["validation"] == "leave-one-day-out"
    assert doc["source"] == "features/house-hourly.jsonl"
    assert (site / "senses/map/priors.json.tmp").exists() is False


def test_learned_prior_not_adopted_when_heldout_contradicts_training(tmp_path):
    rows = []
    for day in range(20):
        if day % 2:
            rows += [_row(day, 21, 0.001), _row(day, 22, 0.001),
                     _row(day, 23, 0.9), _row(day, 0, 0.9)]
        else:
            rows += [_row(day, 21, 0.9), _row(day, 22, 0.9),
                     _row(day, 23, 0.001), _row(day, 0, 0.001)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["heldout_n"] == 80 and night["heldout_days"] == 20
    assert night["adopted"] is False
    assert night["brier_learned"] > night["brier_hand_set"]
    assert "hand-set" in night["reason"]


def test_stale_feature_store_does_not_adopt_a_prior(tmp_path):
    rows = _pattern_rows(range(61, 69))
    out = _build(tmp_path, rows)
    assert "stale" in out["room_hours"]["bedroom"]["note"]
    assert out["room_hours"]["bedroom"]["newest_age_hours"] > mp.STALE_HOURS
    assert "bedroom" not in out["rooms"]


def test_per_hour_heldout_evidence_counts_unique_dates(tmp_path):
    out = _build(tmp_path, _pattern_rows(range(20)))
    by_hour = out["rooms"]["bedroom"]["by_hour_utc"]
    for hour in ("21", "22", "23", "0"):
        assert by_hour[hour]["heldout_n"] == 20
        assert by_hour[hour]["heldout_days"] == 20
        assert by_hour[hour]["brier_learned"] < by_hour[hour]["brier_hand_set"]
        assert by_hour[hour]["beats_hand_set"] is True
    # An hour with no held-out samples records zero and null evidence, never a guess.
    assert by_hour["5"]["heldout_n"] == 0 and by_hour["5"]["heldout_days"] == 0
    assert by_hour["5"]["brier_learned"] is None
    assert by_hour["5"]["brier_hand_set"] is None
    assert by_hour["5"]["beats_hand_set"] is None


def test_per_hour_evidence_recorded_even_when_aggregate_not_adopted(tmp_path):
    rows = [_row(day, 21, 0.9) for day in range(8)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["adopted"] is False and "hand-set" in night["reason"]
    cell = out["rooms"]["bedroom"]["by_hour_utc"]["21"]
    assert cell["heldout_n"] == 8 and cell["heldout_days"] == 8
    assert cell["brier_learned"] < cell["brier_hand_set"]
    assert cell["beats_hand_set"] is True


def test_heldout_date_is_excluded_from_both_threshold_and_hour_fit(tmp_path):
    # Whole-date exclusion changes fold medians and rates. The exact leave-one-day-out Brier
    # (0.26) differs from a leaked-global-threshold fit (0.36) and a fully leaked fit (0.1806).
    rows = [_row(day, 21, motion) for day, motion in enumerate(
        (0.1, 0.2, 0.3, 0.4, 0.9, 0.35))]
    out = _build(tmp_path, rows)
    bedroom = out["rooms"]["bedroom"]
    assert bedroom["median_motion"] == 0.325
    assert bedroom["by_hour_utc"]["21"]["n"] == 6
    assert bedroom["by_hour_utc"]["21"]["p_active"] == 0.5
    cell = bedroom["by_hour_utc"]["21"]
    assert cell["heldout_n"] == 6 and cell["heldout_days"] == 6
    assert cell["brier_learned"] == 0.26
    assert cell["brier_hand_set"] == 0.26


def test_dates_without_two_training_hours_have_no_heldout_evidence(tmp_path):
    rows = [_row(0, 21, 0.9), _row(1, 21, 0.001)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["adopted"] is False
    assert night["heldout_n"] == 0 and night["heldout_days"] == 0
    assert "hand-set" in night["reason"]


def test_clustered_margin_is_recorded_and_a_level_win_is_not_significant(tmp_path):
    # Every night hour is equally active: the per-hour prior is one flat rate, so
    # its pooled margin over the base rate is a level coincidence, not an hour
    # shape. Night hours cluster by date, so the margin is scored per date; a
    # level-only prior must not read as a clustered-significant hour shape.
    rows = [_row(day, h, 0.9) for day in range(20) for h in (21, 22, 23, 0)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    # The learned and base predictions coincide here, so every paired difference
    # is 0: the mean is recorded, the spread is 0 and no t can claim a win.
    assert night["clustered_mean"] == 0.0 and night["clustered_se"] == 0.0
    assert night["clustered_t"] is None
    assert night["clustered_significant"] is False
    # The clustered check governs a shape win over the base rate; this prior ties
    # the base rate, so the earlier level-only refusal stands and adoption does
    # not hinge on the clustered block.
    assert night["adopted"] is True
    assert "the win is the level" in night["reason"]


def test_clustered_margin_reads_significant_for_a_real_hour_shape(tmp_path):
    rows = []
    for day in range(20):
        rows += [_row(day, 21, 0.9), _row(day, 22, 0.9),
                 _row(day, 23, 0.001), _row(day, 0, 0.001)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["clustered_mean"] < 0
    assert night["clustered_significant"] is True


def test_day_gate_clustered_margin_uses_the_day_base_rate(tmp_path):
    # Daytime hours carry their own shape (10-11Z active, 12-13Z quiet) while
    # nights are flat. The day block must score the day shape against the fold's
    # *day* base rate, and a flat night must not read as a day win: the two
    # windows are scored separately, each against its own base.
    rows = []
    for day in range(20):
        rows += [_row(day, h, 0.5) for h in (10, 11)]
        rows += [_row(day, h, 0.1) for h in (12, 13)]
        rows += [_row(day, h, 0.3) for h in (21, 22, 23, 0)]
    out = _build(tmp_path, rows)
    room = out["rooms"]["bedroom"]
    day_gate = room["day_gate"]
    assert day_gate["heldout_n"] == 80 and day_gate["heldout_days"] == 20
    assert day_gate["clustered_mean"] < 0
    assert day_gate["clustered_significant"] is True
    night = room["night_gate"]
    assert night["clustered_mean"] == 0.0
    assert night["clustered_significant"] is False
    # Each window carries its own pooled adoption verdict, scored on its own
    # hours against its own base rate: the shaped day both beats hand-set and
    # its base rate, while the flat night's win over 0.4 is level-only (it
    # ties its base rate, clustered_mean 0). Neither window's verdict may
    # license the other's hours in the renderer.
    assert day_gate["adopted"] is True
    assert day_gate["brier_learned"] < day_gate["brier_hand_set"]
    assert day_gate["brier_learned"] < day_gate["brier_day_base"]
    assert "day base rate" in day_gate["reason"]
    assert "not the night base rate" in night["reason"]


def test_clustered_adoption_refuses_a_margin_that_flips_to_the_base_side():
    # Live 2026-12-18: the living-room day gate was adopted on a pooled win whose
    # per-date mean was +0.34, base side. The decision is one function so it can
    # be read directly: a pooled win is kept only when the clustered mean is on
    # the learned side (significant, or every date agreeing exactly).
    flipped = {"clustered_mean": 0.004, "clustered_t": 0.34,
               "clustered_significant": False, "clustered_confirmed": False}
    adopted, reason = mp._clustered_adoption(True, flipped)
    assert adopted is False
    assert "does not survive clustering by date (t 0.34, base side)" in reason
    unconfirmed = {"clustered_mean": -0.01, "clustered_t": -1.3,
                   "clustered_significant": False, "clustered_confirmed": True}
    adopted, reason = mp._clustered_adoption(True, unconfirmed)
    assert adopted is True
    assert "not significant once hours are clustered by date (t -1.3, learned side)" in reason
    confirmed = {"clustered_mean": -0.02, "clustered_t": -2.4,
                 "clustered_significant": True, "clustered_confirmed": True}
    assert mp._clustered_adoption(True, confirmed) == (True, "")
    # A pooled loss is not rescued by a clustered win, and no block (one date)
    # leaves the pooled verdict alone.
    assert mp._clustered_adoption(False, confirmed) == (False, "")
    assert mp._clustered_adoption(True, {}) == (True, "")


def test_clustered_refusal_reason_names_brier_scores_and_the_activity_rate(tmp_path):
    # The refusal sentence prints the learned Brier score (an error, lower is
    # better) beside the kept room level (an activity rate, a probability). Live
    # 2027-01-02 05Z: "learned prior 0.2451 beats hand-set pooled, but the margin
    # does not survive clustering by date (t 0.31, base side): room level 0.533
    # kept" read as if 0.2451 were a probability that lost to 0.533. The kept
    # number is a rate, not an error score, and both must say which they are.
    rows = []
    for day in range(1, 21):
        rows += [_row(day, h, 0.9 if h == 10 else 0.001) for h in range(5, 21)]
    for day in range(21, 23):
        rows.append(_row(day, 10, 0.001))
    day_gate = _build(tmp_path, rows)["rooms"]["bedroom"]["day_gate"]
    assert day_gate["adopted"] is False
    reason = day_gate["reason"]
    assert "learned hour prior Brier 0.0062 beats hand-set pooled" in reason
    assert "does not survive clustering by date (t 0.49, base side)" in reason
    assert ("room level (activity rate) %.3f kept" % day_gate["level"]["p_level"]) in reason


def test_level_is_recorded_only_on_a_clearing_win_over_the_hand_set():
    # Live 2026-12-18: every window's base rate scored better than the hand-set 0.4 on
    # held-out hours (living-room night the near tie, 0.2464 vs 0.2451). The level rides
    # beside a refusal only when it won, so the renderer never keeps a worse constant.
    day = datetime.date(2026, 11, 1)
    win = [(datetime.datetime.combine(day + datetime.timedelta(days=d), datetime.time(12),
                                      tzinfo=UTC), 0.9, 0.6, 1 if d < 16 else 0) for d in range(20)]
    block = mp._level_block(win)
    assert block["p_level"] == 0.6
    assert (block["brier_level"], block["brier_hand_set"]) == (0.2, 0.32)
    # A rate worse than the constant is not a level worth keeping.
    assert mp._level_block([(t, 0.9, 0.6, 0) for t, _, _, _ in win]) is None
    # A level needs the same independent-day floor as a shape: two dates of one flat
    # rate score a perfect level and would replace a known guess with an unvalidated one.
    assert mp._level_block(win[:10]) is None
    assert mp._level_block([]) is None


def test_level_only_win_is_recorded_beside_its_shape_caveat(tmp_path):
    # A flat level with no hour shape: every day is all-active or all-quiet, so the
    # per-hour prior is the room's level. The gate keeps its pooled adoption (the docs'
    # tile calls it "level, not hour shape") and the level it scores is recorded.
    # In this fixture the newest 7 held-out days are quiet while the fold base rate
    # averages ~0.239, so the level loses its newest-days forward slice to hand-set 0.4
    # and the gate reason names the refused level beside the hand-set constant.
    rows = []
    for day in range(24):
        motion = 0.9 if day < 12 else 0.1
        rows += [_row(day, 12, motion), _row(day, 13, motion), _row(day, 14, motion)]
    out = _build(tmp_path, rows)
    day_gate = out["rooms"]["bedroom"]["day_gate"]
    assert "the win is the level, not the hour shape" in day_gate["reason"]
    level = day_gate["level"]
    assert level["brier_level"] == day_gate["brier_day_base"]
    assert level["heldout_days"] >= mp.MIN_HELDOUT_DAYS
    assert level["forward_confirmed"] is False
    assert ("room level %.3f refused: the newest %d days" % (
        level["p_level"], mp.FORWARD_DAYS)) in day_gate["reason"]
    assert "hand-set 0.4 (room level" in day_gate["reason"]
    assert "scored level Brier" in day_gate["reason"]
    assert "hand-set Brier" in day_gate["reason"]


def test_level_block_records_its_newest_days_forward_slice():
    # A flat level that beats 0.4 on the aggregate can still lose the newest 7 days
    # after drift (live 2026-12-26: living-room day 0.523 scored 0.2554 against
    # hand-set 0.2389 on the newest 109 hours / 7 dates and bedroom night 0.310
    # scored 0.2861 against 0.2600, while bedroom day 0.543 scored 0.2530 against
    # 0.2574 and was kept).
    day = datetime.date(2026, 11, 1)
    ts = [datetime.datetime.combine(day + datetime.timedelta(days=d), datetime.time(h),
                                    tzinfo=UTC) for d in range(20) for h in (12, 13)]
    # All 20 days active: level 0.6 wins overall and on the newest 7 days.
    wins = [(t, 0.9, 0.6, 1) for t in ts]
    block = mp._level_block(wins)
    assert block["forward_n"] == 14 and block["forward_days"] == 7
    assert block["forward_confirmed"] is True
    # Old days active, newest 7 quiet: aggregate still favors 0.6 over 0.4
    # (0.23 vs 0.29), but the newest-7 forward slice loses (0.36 vs 0.16).
    drift = [(t, 0.9, 0.6, 1 if (d // 2) < 13 else 0) for d, t in enumerate(ts)]
    block = mp._level_block(drift)
    assert block["forward_confirmed"] is False
    assert (block["forward_brier_level"], block["forward_brier_hand_set"]) == (0.36, 0.16)
    # A thin newest slice (3 hours on one date) skips the forward check and keeps
    # the aggregate verdict, as the hour-shape forward block does. The 19 older
    # dates plus the newest date keep the 20-date aggregate floor.
    old = [(t, 0.9, 0.6, 1) for t in ts[:38]]
    new = [(datetime.datetime.combine(day + datetime.timedelta(days=30),
                                      datetime.time(12 + k), tzinfo=UTC), 0.9, 0.6, 0)
           for k in range(3)]
    block = mp._level_block(old + new)
    assert block is not None and "forward_confirmed" not in block


def test_forward_block_scores_only_the_newest_days():
    # The aggregate averages every held-out day; the forward slice is the same rows
    # read on the newest FORWARD_DAYS dates, so a gate that wins overall can still be
    # flagged for next week.
    day = datetime.date(2026, 11, 1)
    rows = []
    for d in range(14):
        t = datetime.datetime.combine(day + datetime.timedelta(days=d), datetime.time(22), tzinfo=UTC)
        # Older days: learned right. Newest 7 days: learned wrong, hand-set right.
        if d < 7:
            rows += [(t, 0.9, 0.5, 1), (t.replace(hour=23), 0.1, 0.5, 0)]
        else:
            rows += [(t, 0.9, 0.5, 0), (t.replace(hour=23), 0.1, 0.5, 1)]
    block = mp._forward_block(rows)
    assert block["forward_days"] == 7 and block["forward_n"] == 14
    assert block["forward_confirmed"] is False
    assert block["forward_brier_learned"] > block["forward_brier_hand_set"]


def test_forward_block_is_absent_when_the_slice_is_thin():
    t = datetime.datetime(2026, 11, 30, 22, tzinfo=UTC)
    assert mp._forward_block([]) == {}
    # Enough hours, one date: no independent-day evidence.
    assert mp._forward_block([(t, 0.9, 0.5, 1)] * 10) == {}


def test_adopted_gate_is_refused_when_the_newest_days_lose(tmp_path):
    # 28 patterned days adopt the night gate on the aggregate; the newest 7 days
    # then invert the hour shape, so the forward slice scores learned worse than the
    # hand-set constant and the gate is refused with the counts in its reason.
    rows = _pattern_rows(range(7, 28)) + [
        _row(day, 21, 0.001) for day in range(0, 7)] + [
        _row(day, 22, 0.001) for day in range(0, 7)] + [
        _row(day, 23, 0.9) for day in range(0, 7)] + [
        _row(day, 0, 0.9) for day in range(0, 7)]
    out = _build(tmp_path, rows)
    night = out["rooms"]["bedroom"]["night_gate"]
    assert night["forward_days"] == 7 and night["forward_confirmed"] is False
    assert night["adopted"] is False
    assert "refused: the newest 7 days" in night["reason"]
    assert "learned Brier" in night["reason"]
    assert "hand-set Brier" in night["reason"]

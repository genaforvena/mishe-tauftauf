"""house_predict: forecasts are written before the hour, built from past hours only, scored pairwise, never from absence."""
import importlib.util
import json
import math
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("house_predict", Path(__file__).resolve().parents[1] / "tools" / "house_predict.py")
hp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hp)

D0 = 498_648 * 3600            # an exact hour boundary


def cam_row(t, luma, motion=0.02):
    return {"v": 1, "t": t, "hour": "x", "camera": {"living room": {"n": 5, "luma_mean": luma, "motion": motion}}}

def test_pre_fix_all_dim_motion_is_unobserved_not_still():
    # A pre-fix row (no dim_pairs key) whose every frame is under luma 20 rests
    # on sensor-floor pairs: motion unmeasurable, so the target has no value.
    dim = {"camera": {"living room": {"n": 5, "luma_max": 16.0, "motion": 0.001}}}
    assert hp.value_of(dim, "lr_motion") is None
    assert hp.value_of(dim, "lr_light") is None  # no luma_mean either way
    fixed = {"camera": {"living room": {"n": 5, "luma_max": 16.0, "dim_pairs": 4, "motion": 0.001}}}
    assert hp.value_of(fixed, "lr_motion") == 0.001
    lit = {"camera": {"living room": {"n": 5, "luma_max": 80.0, "motion": 0.02}}}
    assert hp.value_of(lit, "lr_motion") == 0.02


def make_site(tmp_path, hours, fn=None):
    fn = fn or (lambda t: 100 + 40 * math.sin((t % 86400) / 86400 * 2 * math.pi))
    (tmp_path / "features").mkdir(exist_ok=True)
    with open(tmp_path / "features" / "house-hourly.jsonl", "w") as fh:
        for i in range(hours):
            t = D0 + i * 3600
            fh.write(json.dumps(cam_row(t, fn(t))) + "\n")
    return tmp_path


def read_log(tmp_path):
    p = tmp_path / "features" / "predictions.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def score(tmp_path):
    return json.loads((tmp_path / "features" / "predictions-score.json").read_text())


def test_forecasts_are_strictly_future_from_past_hours_and_only_for_targets_with_data(tmp_path):
    make_site(tmp_path, 72)
    now = D0 + 72 * 3600 + 600                       # 10 minutes into the first hour with no row yet
    code, detail = hp.run(tmp_path, now)
    recs = read_log(tmp_path)
    assert code == 0 and detail["forecasts"] == len(recs) == 8          # 2 targets with data x 2 nets x 2 horizons
    assert all(r["k"] == "forecast" and r["t"] > r["made"] == int(now) for r in recs)
    assert {r["slug"] for r in recs} == {"lr_light", "lr_motion"}          # no forecast for targets with no data at all
    by = {(r["net"], r["h"]): r for r in recs if r["slug"] == "lr_light"}
    assert by[("persist", 1)]["t"] == D0 + 73 * 3600 and by[("how", 24)]["t"] == D0 + 96 * 3600
    last_hour_value = 100 + 40 * math.sin(((D0 + 71 * 3600) % 86400) / 86400 * 2 * math.pi)
    assert abs(by[("persist", 1)]["v"] - last_hour_value) < 1e-9
    assert by[("how", 1)]["basis"].startswith("hour-of-day")
    assert hp.verify_chain(tmp_path / "features" / "predictions.jsonl")["state"] == "ok"


def test_rerunning_inside_the_same_hour_changes_nothing(tmp_path):
    make_site(tmp_path, 72)
    hp.run(tmp_path, D0 + 72 * 3600 + 60)
    before = (tmp_path / "features" / "predictions.jsonl").read_bytes()
    code, detail = hp.run(tmp_path, D0 + 72 * 3600 + 1200)
    assert detail["forecasts"] == 0 and (tmp_path / "features" / "predictions.jsonl").read_bytes() == before


def test_a_forecast_is_scored_when_its_hour_arrives_and_both_nets_are_paired(tmp_path):
    make_site(tmp_path, 72)
    hp.run(tmp_path, D0 + 72 * 3600 + 60)             # forecasts hour 73 (h=1)
    with open(tmp_path / "features" / "house-hourly.jsonl", "a") as fh:     # rows for hours 72 and 73 arrive
        for i in (72, 73):
            t = D0 + i * 3600
            fh.write(json.dumps(cam_row(t, 130.0)) + "\n")
    code, detail = hp.run(tmp_path, D0 + 74 * 3600 + 60)
    assert detail["scored"] == 4 and detail["unobserved"] == 0            # light and motion, both nets
    outs = [r for r in read_log(tmp_path) if r["k"] == "outcome" and r["slug"] == "lr_light"]
    assert {o["net"] for o in outs} == {"persist", "how"} and all(o["state"] == "scored" and o["obs"] == 130.0 for o in outs)
    row = score(tmp_path)["live"]["lr_light|1"]
    assert row["n"] == 1 and row["mae"]["persist"] is not None and row["mae"]["how"] is not None
    assert row["verdict"].startswith("too few")


def test_an_hour_without_a_value_is_unobserved_never_an_error_of_zero(tmp_path):
    make_site(tmp_path, 72)
    hp.run(tmp_path, D0 + 72 * 3600 + 60)
    with open(tmp_path / "features" / "house-hourly.jsonl", "a") as fh:
        fh.write(json.dumps({"v": 1, "t": D0 + 72 * 3600, "camera": {"living room": {"n": 3, "unavailable": 3}}}) + "\n")
        fh.write(json.dumps({"v": 1, "t": D0 + 73 * 3600, "camera": {"living room": {"n": 3, "unavailable": 3}}}) + "\n")
    code, detail = hp.run(tmp_path, D0 + 74 * 3600 + 60)
    outs = [r for r in read_log(tmp_path) if r["k"] == "outcome"]
    assert detail["scored"] == 0 and detail["unobserved"] == 4 and all(o["state"] == "unobserved" and "err" not in o for o in outs)
    assert score(tmp_path)["live"].get("lr_light|1", {"n": 0})["n"] == 0


def test_a_stale_store_makes_no_forecast_and_exits_unknown(tmp_path):
    make_site(tmp_path, 72)
    code, detail = hp.run(tmp_path, D0 + 72 * 3600 + 5 * 3600)
    assert code == 4 and detail["forecasts"] == 0 and "no forecast was made" in detail["reason"]
    assert read_log(tmp_path) == []
    assert hp.run(tmp_path / "nowhere", D0)[0] == 4


def test_missing_history_means_no_forecast_not_a_guess(tmp_path):
    make_site(tmp_path, 2)
    code, detail = hp.run(tmp_path, D0 + 2 * 3600 + 5)
    kinds = {(r["net"], r["h"]) for r in read_log(tmp_path)}
    assert ("persist", 1) in kinds and not any(n == "how" for n, _ in kinds)      # <3 same-hour samples


def test_an_edited_or_removed_log_line_is_detected(tmp_path):
    make_site(tmp_path, 72)
    hp.run(tmp_path, D0 + 72 * 3600 + 60)
    log = tmp_path / "features" / "predictions.jsonl"
    lines = log.read_bytes().split(b"\n")
    tampered = lines[1].replace(b'"v":', b'"v":9', 1) if b'"v":' in lines[1] else lines[1] + b" "
    log.write_bytes(b"\n".join([lines[0], tampered] + lines[2:]))
    assert hp.verify_chain(log)["state"] == "broken"
    log.write_bytes(b"\n".join([lines[0]] + lines[2:]))                     # a line removed
    assert hp.verify_chain(log)["state"] == "broken" and hp.verify_chain(tmp_path / "none")["state"] == "unknown"


def test_a_lost_state_file_is_rebuilt_from_the_log_without_duplicates(tmp_path):
    make_site(tmp_path, 72)
    hp.run(tmp_path, D0 + 72 * 3600 + 60)
    with open(tmp_path / "features" / "house-hourly.jsonl", "a") as fh:
        for i in (72, 73):
            fh.write(json.dumps(cam_row(D0 + i * 3600, 120.0)) + "\n")
    hp.run(tmp_path, D0 + 74 * 3600 + 60)
    state = json.loads((tmp_path / "features" / "predictions.state.json").read_text())
    n_lines = len(read_log(tmp_path))
    (tmp_path / "features" / "predictions.state.json").unlink()
    code, detail = hp.run(tmp_path, D0 + 74 * 3600 + 120)
    assert detail["forecasts"] == 0 and len(read_log(tmp_path)) == n_lines
    rebuilt = json.loads((tmp_path / "features" / "predictions.state.json").read_text())
    assert rebuilt["agg"] == state["agg"] and rebuilt["counts"] == state["counts"] and rebuilt["last"] == state["last"]


def test_surprise_is_a_big_miss_by_a_net_with_a_record(tmp_path):
    state = hp.fresh_state()
    slot = hp.agg_slot(state, "lr_light", 1)
    slot["nets"]["how"].update(n=30, abs=30 * 2.0)                          # usual miss: 2
    hp.apply_scored(state, [{"net": "how", "slug": "lr_light", "h": 1, "t": D0, "abs_err": 9.0, "forecast": 100, "obs": 109},
                            {"net": "how", "slug": "lr_light", "h": 1, "t": D0 + 3600, "abs_err": 2.5, "forecast": 100, "obs": 102.5}])
    assert [s["t"] for s in state["surprises"]] == [D0] and state["surprises"][0]["z"] == 4.5
    fresh = hp.fresh_state()
    hp.apply_scored(fresh, [{"net": "how", "slug": "lr_light", "h": 1, "t": D0, "abs_err": 99.0, "forecast": 1, "obs": 100}])
    assert fresh["surprises"] == []                                         # no record yet: not a surprise


def test_replay_is_walk_forward_labelled_and_finds_the_daily_rhythm(tmp_path):
    make_site(tmp_path, 24 * 12)
    code, detail = hp.run(tmp_path, D0 + 24 * 12 * 3600 + 60)
    rep = score(tmp_path)["replay"]
    day = rep["lr_light|24"]
    assert day["n"] > 100 and day["mae"]["how"] < day["mae"]["persist"] and day["verdict"] == "same-hour beats last-value"
    assert score(tmp_path)["live"] == {}                                    # replay never leaks into the live board



def test_legacy_saved_state_refreshes_and_scores_without_three_net_totals(tmp_path):
    make_site(tmp_path, 72)
    state = hp.fresh_state()
    state["agg"]["lr_light|1"] = {
        "nets": {"persist": {"n": 1, "abs": 3.0}, "how": {"n": 1, "abs": 1.0}},
        "pair": {"n": 1, "abs": {"persist": 3.0, "how": 1.0}},
        "recent": [],
    }
    (tmp_path / "features" / "predictions.state.json").write_text(json.dumps(state))

    code, detail = hp.run(tmp_path, D0 + 72 * hp.HOUR + 60)
    assert code == 0 and detail["scored"] == 0
    before = score(tmp_path)["live"]["lr_light|1"]
    assert before["n"] == 1 and before["mae"] == {"persist": 3.0, "how": 1.0}
    assert before["damp"]["n"] == 0 and before["damp"]["edge"] is None

    make_site(tmp_path, 74)
    code, detail = hp.run(tmp_path, D0 + 74 * hp.HOUR + 60)
    assert code == 0 and detail["scored"] == 4 and detail["chain"] == "ok"
    after = score(tmp_path)["live"]["lr_light|1"]
    assert after["n"] == 2 and after["damp"]["n"] == 0


def test_the_damped_net_forecasts_from_its_own_fitted_pull_and_is_logged_beside_the_baselines(tmp_path):
    make_site(tmp_path, 24 * 12)
    now = D0 + 24 * 12 * 3600 + 60
    hp.run(tmp_path, now)
    recs = [r for r in read_log(tmp_path) if r["k"] == "forecast" and r["net"] == "damp"]
    assert recs and {r["slug"] for r in recs} == {"lr_light"}     # motion is constant here: no fit, so no damped forecast
    rec = next(r for r in recs if r["slug"] == "lr_light" and r["h"] == 1)
    a = float(rec["basis"].split("=")[1])
    assert 0.0 <= a <= 1.0
    c = hp.hour_start(now)
    rows = hp.load_store(tmp_path / "features" / "house-hourly.jsonl")
    series = hp.Series({t: hp.value_of(r, "lr_light") for t, r in rows.items()})
    p, s = series.values[c - hp.HOUR], series.forecast("how", c, 1)[0]
    assert abs(rec["v"] - (p + a * (s - p))) < 1e-9               # exactly persist + a * (how - persist)


def test_the_damped_net_must_not_block_the_baselines_pair_and_old_state_slots_gain_it(tmp_path):
    state = hp.fresh_state()
    slot = hp.agg_slot(state, "lr_light", 1)
    del slot["nets"]["damp"], slot["pair"]["abs"]["damp"], slot["tri"]["abs"]["damp"]   # a slot written before the net
    hp.apply_scored(state, [{"net": "persist", "slug": "lr_light", "h": 1, "t": D0, "abs_err": 3.0, "forecast": 1, "obs": 4},
                            {"net": "how", "slug": "lr_light", "h": 1, "t": D0, "abs_err": 1.0, "forecast": 1, "obs": 4}])
    slot = hp.agg_slot(state, "lr_light", 1)
    assert slot["pair"]["n"] == 1 and slot["tri"]["n"] == 0       # baselines counted; no damp, so no tri
    assert hp.table_row(slot)["damp"]["verdict"].startswith("too few")


def day_clusters(persist, how, damp=None, days=4, n=10):
    """Per-UTC-day paired abs-error sums with the same ratio on every day: a tight CI around one edge."""
    out = {}
    for d in range(days):
        row = {"n": n, "persist": persist, "how": how}
        if damp is not None:
            row["damp"] = damp
        out[str(100 + d)] = row
    return out


def test_damped_is_judged_against_the_better_baseline_with_enough_pairs_and_a_robust_ci():
    cases = {"persist": 10.0, "how": 12.0}
    days = day_clusters(10.0, 12.0, 8.5)
    row = hp.net_row(30, {**cases, "damp": 8.5}, days)
    assert row["edge"] == 0.15 and row["ci"] == [0.15, 0.15] and row["verdict"] == "damped beats the better baseline"
    assert hp.net_row(30, {**cases, "damp": 10.2}, day_clusters(10.0, 12.0, 10.2))["verdict"] == "no difference"
    assert hp.net_row(30, {**cases, "damp": 11.0}, day_clusters(10.0, 12.0, 11.0))["verdict"] == "damped loses to the better baseline"
    assert hp.net_row(23, {**cases, "damp": 1.0}, days)["verdict"].startswith("too few")
    assert hp.net_row(30, {**cases, "damp": None}, days)["verdict"].startswith("too few")
    assert hp.net_row(30, {**cases, "damp": 8.5}, day_clusters(10.0, 12.0, 8.5, days=2))["verdict"].startswith("too few days")


def test_a_damped_edge_whose_day_clustered_ci_crosses_zero_is_not_called_a_win():
    # a +15% pooled edge that flips sign across days: point estimate >=5%, CI spans 0 -> not robust
    days = {str(100 + i): {"n": 10, "persist": 100.0 if i % 2 else 10.0, "how": 120.0 if i % 2 else 12.0,
                           "damp": 12.0 if i % 2 else 80.0} for i in range(6)}
    row = hp.net_row(60, {"persist": 55.0, "how": 66.0, "damp": 46.0}, days)
    assert row["edge"] > 0.05 and row["ci"][0] < 0 < row["ci"][1] and row["verdict"] == "not robust"


def test_baseline_verdict_needs_a_day_clustered_ci_excluding_zero():
    # strong day-level agreement: same-hour beats last-value by 20% on every day
    days = day_clusters(10.0, 8.0, days=5)
    row = {"n": 50, "mae": {"persist": 10.0, "how": 8.0}}
    assert hp.verdict(row, days) == "same-hour beats last-value" and row["edge"] == 0.2 and row["ci"] == [0.2, 0.2]
    # pooled edge +6.7% from days that disagree in sign: CI crosses 0 -> not robust
    split = {str(100 + i): {"n": 10, "persist": 100.0, "how": 70.0 if i < 4 else 140.0} for i in range(6)}
    row = {"n": 60, "mae": {"persist": 100.0, "how": (4 * 70.0 + 2 * 140.0) / 6}}
    assert hp.verdict(row, split) == "not robust" and row["ci"][0] < 0 < row["ci"][1]
    assert hp.verdict({"n": 60, "mae": {"persist": 10.0, "how": 9.7}}, day_clusters(10.0, 9.7)) == "no difference"
    assert hp.verdict({"n": 60, "mae": {"persist": 10.0, "how": 8.0}}, day_clusters(10.0, 8.0, days=2)).startswith("too few days")
    assert hp.verdict({"n": 23, "mae": {"persist": 10.0, "how": 8.0}}, days).startswith("too few")


def test_scored_hours_are_folded_into_utc_day_clusters_and_survive_a_rebuild(tmp_path):
    make_site(tmp_path, 72)
    hp.run(tmp_path, D0 + 72 * 3600 + 60)
    with open(tmp_path / "features" / "house-hourly.jsonl", "a") as fh:
        for i in (72, 73):
            fh.write(json.dumps(cam_row(D0 + i * 3600, 130.0)) + "\n")
    hp.run(tmp_path, D0 + 74 * 3600 + 60)
    state = json.loads((tmp_path / "features" / "predictions.state.json").read_text())
    slot = state["agg"]["lr_light|1"]
    assert sum(d["n"] for d in slot["pair"]["days"].values()) == 1
    assert sum(d["n"] for d in slot["tri"]["days"].values()) == 0        # no damped forecast on constant motion/light fit
    (tmp_path / "features" / "predictions.state.json").unlink()
    hp.run(tmp_path, D0 + 74 * 3600 + 120)
    rebuilt = json.loads((tmp_path / "features" / "predictions.state.json").read_text())
    assert rebuilt["agg"]["lr_light|1"]["pair"]["days"] == slot["pair"]["days"]


def label(t, category, room="living room"):
    return {"epoch": t, "t": "x", "kind": "house", "category": category, "room": room, "about": "temperature"}


def write_labels(site, labels):
    p = site / "analysis" / "text-around-us-labels.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(json.dumps(l) for l in labels) + "\n")


def test_labels_are_scored_held_out_against_the_room_hour(tmp_path):
    # Busy hours are even hours: a "cold" said only in busy hours should be kept.
    make_site(tmp_path, 200, fn=lambda t: 100)
    store = tmp_path / "features" / "house-hourly.jsonl"
    rows = [json.loads(x) for x in store.read_text().splitlines()]
    with open(store, "w") as fh:
        for r in rows:
            busy = (r["t"] // 3600) % 2 == 0
            fh.write(json.dumps({**r, "camera": {"living room": {"n": 5, "luma_mean": 50,
                                                                "motion": 0.5 if busy else 0.01}}}) + "\n")
    labels = [label(D0 + 2 * i * 3600, "cold") for i in range(12)]
    labels += [label(D0 + (2 * i + 1) * 3600, "hot") for i in range(12)]
    write_labels(tmp_path, labels)
    code, detail = hp.run(tmp_path, D0 + 200 * 3600)
    assert code == 0
    ls = score(tmp_path)["labels"]
    assert ls["labels"]["cold|living room"]["status"] == "kept"
    assert ls["labels"]["hot|living room"]["status"] == "dropped"
    assert ls["labels"]["cold|living room"]["interval95"][0] > ls["prior"]
    assert detail["labels_kept"] == ["cold|living room"]


def test_a_repeated_sentence_counts_one_hour_once(tmp_path):
    make_site(tmp_path, 72)
    write_labels(tmp_path, [label(D0 + 3600 * 5, "cold")] * 10)
    hp.run(tmp_path, D0 + 72 * 3600)
    e = score(tmp_path)["labels"]["labels"]["cold|living room"]
    assert e["n"] == 1 and e["status"] == "thin"


def test_an_unobserved_hour_is_not_a_miss_and_no_labels_means_no_score(tmp_path):
    make_site(tmp_path, 72)
    hp.run(tmp_path, D0 + 72 * 3600)
    assert score(tmp_path)["labels"] == {"prior": None, "labels": {}}
    write_labels(tmp_path, [label(D0 - 100 * 3600, "cold")])   # before the store
    hp.run(tmp_path, D0 + 73 * 3600)
    e = score(tmp_path)["labels"]["labels"]["cold|living room"]
    assert e["n"] == 0 and e["unobserved"] == 1 and e["status"] == "thin"


def test_hint_labels_are_not_house_predictions(tmp_path):
    make_site(tmp_path, 72)
    write_labels(tmp_path, [{"epoch": D0 + 3600, "t": "x", "kind": "hint", "category": "миша",
                             "room": None, "about": "addressed"}])
    hp.run(tmp_path, D0 + 72 * 3600)
    assert score(tmp_path)["labels"]["labels"] == {}

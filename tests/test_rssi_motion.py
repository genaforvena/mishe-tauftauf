"""RSSI motion study: log decoding, AUC, day-shift null, verdicts and UNKNOWN guards."""
import importlib.util
import json
import random
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_under_test", REPO / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rt, rm = load("rssi_text"), load("rssi_motion")
DAY = 86400
T0 = 1_795_000_000 - 1_795_000_000 % rm.BUCKET_S


def test_decode_only_the_two_kinds_and_refuse_the_rest():
    assert rt.parse_obs_line("5 100 wifi_link_rssi_dbm=-61 source=x") == (100, "rssi", -61)
    assert rt.parse_obs_line("6 101 acceleration x=0.1 y=0.2 z=9.8 accuracy=3") == (101, "accel", (0.1, 0.2, 9.8))
    assert rt.parse_obs_line("7 102 acceleration unavailable reason=stale") is None
    assert rt.parse_obs_line("8 103 wifi_link_rssi_dbm unavailable reason=disconnected") is None
    assert rt.parse_obs_line("9 x wifi_link_rssi_dbm=-61") is None
    assert rt.parse_obs_line("10 104 light lux=1.0") is None


def test_auc_orders_ties_and_empty_sides():
    assert rm.auc([3, 4], [1, 2]) == 1.0
    assert rm.auc([1, 2], [3, 4]) == 0.0
    assert rm.auc([1, 1], [1, 1]) == 0.5
    assert rm.auc([], [1]) is None


def make(days, planted, seed=1):
    """Bucket features and a label; planted makes RSSI jitter higher exactly in active buckets."""
    rng = random.Random(seed)
    feats, label = {}, {}
    for i in range(days * 96):
        t = T0 + i * rm.BUCKET_S
        active = (i % 96) in range(30, 50) and rng.random() < 0.7 or rng.random() < 0.05
        base = 1.0 + (1.5 if (planted and active) else 0.0)
        step = base + rng.random()
        feats[t] = {"rssi_std": step, "rssi_step": step, "level_dev": rng.random(), "phone_acc_std": None}
        label[t] = active
    return feats, label


def test_planted_jitter_is_signal_and_noise_is_not():
    f, lab = make(18, planted=True)
    assert rm.study(f, lab)["state"] == "SIGNAL"
    f, lab = make(18, planted=False)
    assert rm.study(f, lab)["state"] == "NO_SIGNAL"


def test_daily_rhythm_alone_is_not_signal():
    """Jitter that follows only the clock matches the label's clock but must not beat the day-shift null."""
    rng = random.Random(3)
    feats, label = {}, {}
    for i in range(18 * 96):
        t = T0 + i * rm.BUCKET_S
        busy = (i % 96) in range(30, 50)
        step = (2.5 if busy else 1.0) + rng.random()
        feats[t] = {"rssi_std": step, "rssi_step": step, "level_dev": rng.random(), "phone_acc_std": None}
        label[t] = busy and rng.random() < 0.9
    assert rm.study(feats, label)["state"] == "NO_SIGNAL"


def test_too_little_data_is_unknown():
    f, lab = make(1, planted=True)
    res = rm.study(f, lab)
    assert res["state"] == "UNKNOWN" and "need" in res["reason"]


def write_site(tmp_path, log_epoch_end, quiet=False):
    site = tmp_path / "site"
    (site / "spatial/work/household").mkdir(parents=True)
    (site / "senses/map").mkdir(parents=True)
    log = tmp_path / "obs.log"
    rng = random.Random(5)
    buckets, lines = [], []
    n = 0
    for i in range(10 * 96):
        t = T0 + i * rm.BUCKET_S
        act = 0.5 if (i % 96) in range(30, 50) else 0.01
        buckets.append({"activity": act, "frame_pairs": 3, "utc_iso": rm.rt.datetime.datetime.fromtimestamp(
            t, rm.rt.datetime.timezone.utc).isoformat()})
        for k in range(rm.MIN_RSSI + 5):
            if t + k * 5 <= log_epoch_end:
                n += 1
                lines.append(f"{n} {t + k * 5} wifi_link_rssi_dbm={-60 - (rng.randint(0, 3) if act > 0.1 else 0)} source=x")
    log.write_text("\n".join(lines) + "\n")
    doc = {"rooms": {"hall": {"activity_quantiles": {"p90": 0.2}, "buckets": buckets}}}
    (site / "spatial/work/household/activity.json").write_text(json.dumps(doc))
    (site / "senses/map/rssi-table.json").write_text(json.dumps({"vantages": [{"vantage": "redmi10", "source": str(log)}]}))
    return site


def test_run_reads_site_and_stale_log_is_unknown(tmp_path):
    end = T0 + 10 * DAY
    site = write_site(tmp_path, end)
    fresh = rm.run(str(site), None, rm.rt.datetime.datetime.fromtimestamp(end + 60, rm.rt.datetime.timezone.utc))
    assert fresh["state"] in {"SIGNAL", "NO_SIGNAL"} and fresh["house"]["joined"] > 900
    stale = rm.run(str(site), None, rm.rt.datetime.datetime.fromtimestamp(end + 2 * DAY, rm.rt.datetime.timezone.utc))
    assert stale["state"] == "UNKNOWN" and "not current" in stale["reason"]
    assert "newest RSSI row is 2.0d old" in stale["reason"] and "(limit 6 h)" in stale["reason"]
    assert stale["newest_rssi_age_s"] > 170000  # numeric field stays raw


def test_missing_inputs_are_unknown(tmp_path):
    now = rm.rt.datetime.datetime.fromtimestamp(T0, rm.rt.datetime.timezone.utc)
    assert rm.run(str(tmp_path), None, now)["state"] == "UNKNOWN"
    site = write_site(tmp_path, T0 + 10 * DAY)
    (site / "senses/map/rssi-table.json").unlink()
    assert "names no redmi10 log" in rm.run(str(site), None, now)["reason"]
    assert rm.run(str(site), str(tmp_path / "nope.log"), now)["state"] == "UNKNOWN"


def test_main_writes_file_and_exit_code(tmp_path, capsys):
    site = write_site(tmp_path, T0 + 10 * DAY)
    code = rm.main(["--site", str(site), "--now", rm.rt.datetime.datetime.fromtimestamp(
        T0 + 10 * DAY + 60, rm.rt.datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")])
    assert code == 0 and (site / "senses/map/rssi-motion.json").exists()
    assert (site / "senses/map/rssi-motion-router-station-60m.json").exists()
    assert capsys.readouterr().out.startswith("rssi-motion: ")


def test_stratified_by_hour_sees_planted_jitter_and_drops_the_clock_only_rhythm():
    f, lab = make(18, planted=True)
    hours, s = rm.stratified(f, lab)
    assert hours >= 2 and s["rssi_std"] > 0.6
    # whole-hour rhythm: hour strata remove it. A rhythm that starts mid-hour leaks into the boundary hours
    # (the stratified score is per hour, so it cannot separate buckets within one hour); see stratified().
    rng = random.Random(3)
    feats, label = {}, {}
    for i in range(18 * 96):
        t = T0 + i * rm.BUCKET_S
        busy = (i % 96) in range(32, 64)
        step = (2.5 if busy else 1.0) + rng.random()
        feats[t] = {"rssi_std": step, "rssi_step": step, "level_dev": rng.random(), "phone_acc_std": None}
        label[t] = busy and rng.random() < 0.9
    _, s_rhythm = rm.stratified(feats, label)
    assert s_rhythm["rssi_std"] < 0.6


def test_stratified_skips_thin_hours_and_reports_none_when_no_hour_qualifies():
    f, lab = make(1, planted=True)
    hours, s = rm.stratified(f, lab)
    assert hours <= 24 and all((v is None) == (hours == 0) or hours > 0 for v in s.values())
    assert rm.stratified({}, {})[0] == 0 and rm.stratified({}, {})[1]["rssi_std"] is None


def test_router_vantage_reads_only_the_named_client_and_keeps_sparse_buckets(tmp_path):
    site = write_site(tmp_path, T0 + 10 * DAY)
    rows = []
    for i in range(10 * 96 * 3):   # one router poll every 300 s over the camera window
        t = T0 + i * 300
        cl = [{"name": "Redmi-10", "dbm": -30 - (i * 7) % 5}, {"name": "iPad-Rozalia", "dbm": -20}]
        rows.append(json.dumps({"ts": t, "clients": cl}))
    rows.append(json.dumps({"ts": T0 + 50, "clients": [{"name": "Redmi-10", "dbm": None}]}))
    rows.append("not json")
    (tmp_path / "router.jsonl").write_text("\n".join(rows) + "\n")
    buckets, newest = rm.read_router(str(tmp_path / "router.jsonl"), T0)
    assert newest == T0 + (10 * 96 * 3 - 1) * 300
    assert all(-40 < v < -20 for b in buckets.values() for v in b["rssi"])
    assert sum(len(b["rssi"]) for b in buckets.values()) == 10 * 96 * 3
    now = rm.rt.datetime.datetime.fromtimestamp(newest, rm.rt.datetime.timezone.utc)
    res = rm.run(str(site), str(tmp_path / "router.jsonl"), now, vantage="router-station")
    assert res["vantage"] == "router-station"
    assert res["min_rssi_rows_per_bucket"] == rm.MIN_RSSI_ROUTER
    assert res["state"] in ("NO_SIGNAL", "SIGNAL", "UNKNOWN")
    assert res.get("rssi_buckets", 0) > 0
    bad = rm.run(str(site), None, now, vantage="nope")
    assert bad["state"] == "UNKNOWN"


def test_router_refuses_non_finite_json_and_keeps_the_median_key(tmp_path):
    # NaN / Infinity are not JSON: a NaN ts used to pass isinstance and crash int(ts) in read_router
    rows = [
        '{"ts": NaN, "clients": [{"name": "Redmi-10", "dbm": -40}]}',
        '{"ts": ' + str(T0 + 10) + ', "clients": [{"name": "Redmi-10", "dbm": Infinity}]}',
        '{"ts": ' + str(T0 + 20) + ', "clients": [{"name": "Redmi-10", "dbm": -41}]}',
        '{"ts": -Infinity, "clients": [{"name": "Redmi-10", "dbm": -41}]}',
    ]
    path = tmp_path / "router.jsonl"
    path.write_text("\n".join(rows) + "\n")
    buckets, newest = rm.read_router(str(path), T0)
    assert newest == T0 + 20
    assert [v for b in buckets.values() for v in b["rssi"]] == [-41]
    try:
        rm.rt.parse_json_line('{"ts": NaN}')
    except ValueError:
        pass
    else:
        raise AssertionError("parse_json_line accepted NaN")
    site = write_site(tmp_path, T0 + 10 * DAY)
    now = rm.rt.datetime.datetime.fromtimestamp(T0 + 20, rm.rt.datetime.timezone.utc)
    res = rm.run(str(site), str(path), now, vantage="router-station")
    assert "rssi_median_dbm" in res


def test_router_archive_keeps_each_poll_once_and_only_the_named_client(tmp_path):
    # network/router.jsonl keeps two days; the senses archive must keep every Redmi-10 poll once.
    src = tmp_path / "router.jsonl"
    def row(ts, name, dbm):
        return json.dumps({"ts": ts, "clients": [{"name": name, "dbm": dbm}]})
    src.write_text("\n".join([row(T0 + 300, "Redmi-10", -61), row(T0 + 300, "Other", -40),
                              row(T0 + 600, "Redmi-10", -63), "not json"]) + "\n")
    dest = rm.archive_router(str(tmp_path), str(src))
    assert len(open(dest).read().splitlines()) == 2
    src.write_text(src.read_text() + row(T0 + 900, "Redmi-10", -62) + "\n" + row(T0 + 600, "Redmi-10", -63) + "\n")
    rm.archive_router(str(tmp_path), str(src))
    kept = [json.loads(line) for line in open(dest).read().splitlines()]
    assert [k["ts"] for k in kept] == [T0 + 300, T0 + 600, T0 + 900]
    assert all([c["name"] for c in k["clients"]] == ["Redmi-10"] for k in kept)
    buckets, newest = rm.read_router(dest, T0)
    assert newest == T0 + 900


def test_aggregate_line_names_the_current_router_verdict_with_its_numbers_when_phone_is_unknown():
    m = rm
    phone = {"vantage": "redmi10", "state": "UNKNOWN", "reason": "newest RSSI row is 999 s old"}
    router = {"state": "SIGNAL", "newest_rssi_age_s": 400, "house": {"auc": {"rssi_step": 0.6, "rssi_std": 0.64, "level_dev": 0.5},
                                          "p_shift_null": {"std": 0.04}, "p_rotation_null": 0.005,
                                          "best_variance_feature": "std",
                                           "stratified_by_hour": {"p_shift_null": {"std": 0.11}},
                                           "joined": 80, "active": 9}}
    line = m.aggregate_line({"redmi10": phone, "router-station": router})
    assert line.startswith("rssi-motion: UNKNOWN (redmi10) newest RSSI row is 999 s old")
    # The signal keeps only this line as the UNKNOWN cause, so the router verdict must carry its
    # evidence (auc, pooled and hour-stratified p, buckets), not just the word SIGNAL.
    assert ("| router-station vantage is current: rssi-motion: SIGNAL house auc step 0.6 std 0.64 "
            "level 0.5, p 0.04 vs day-shift null, p 0.005 vs rotation null, hour-stratified p 0.11, "
            "80 buckets, 9 active (its line follows)") in line
    # A missing stratified section is said UNKNOWN, never omitted or filled with the pooled p.
    no_strat = {"state": "SIGNAL", "house": {k: v for k, v in router["house"].items()
                                            if k != "stratified_by_hour"}}
    assert "hour-stratified p UNKNOWN" in m.summary(no_strat)
    # A bool is not a p value: True would read as p 1.
    bool_p = {"state": "SIGNAL", "house": dict(router["house"],
                                               stratified_by_hour={"p_shift_null": {"std": True}})}
    assert "hour-stratified p UNKNOWN" in m.summary(bool_p)
    # A router summary with no usable auc is named as UNKNOWN with its own reason, never as a verdict.
    thin = {"vantage": "router-station", "state": "SIGNAL", "newest_rssi_age_s": 100, "house": {"reason": "too few joined buckets"}}
    assert "router-station vantage is current: rssi-motion: UNKNOWN (router-station) too few joined buckets" in \
        m.aggregate_line({"redmi10": phone, "router-station": thin})
    # One bound past is the ordinary poll race: the router polls about every 5.6 min
    # against this 450 s bound, so the verdict is still current, named as a race.
    racing = dict(router, newest_rssi_age_s=451)
    race_line = m.aggregate_line({"redmi10": phone, "router-station": racing})
    assert ("router-station vantage is current (newest row 7 min old, ordinary poll race "
            "past the 7 min bound)") in race_line
    assert "retained" not in race_line and "not current" not in race_line
    # A retained router verdict past two bounds is history, not current,
    # even though the 6 h study bound still calls it valid (the live map calls the same vantage stale).
    retained = dict(router, newest_rssi_age_s=3600)
    retained_line = m.aggregate_line({"redmi10": phone, "router-station": retained})
    assert "router-station verdict retained (newest row 60 min old, past the 7 min freshness bound; not current)" in retained_line
    assert "vantage is current" not in retained_line
    assert "rssi-motion: SIGNAL house auc step 0.6" in retained_line
    # No recorded age cannot claim freshness either.
    unaged = {k: v for k, v in router.items() if k != "newest_rssi_age_s"}
    assert "age unrecorded" in m.aggregate_line({"redmi10": phone, "router-station": unaged})
    # when the phone vantage is current, the line is only its own summary
    fresh = dict(router, state="NO_SIGNAL")
    phone_ok = {"state": "NO_SIGNAL", "house": router["house"]}
    assert "router-station" not in m.aggregate_line({"redmi10": phone_ok, "router-station": fresh})
    # and when neither vantage is current, the phone reason stands alone
    dead = {"state": "UNKNOWN", "reason": "log missing"}
    assert m.aggregate_line({"redmi10": phone, "router-station": dead}) == \
        "rssi-motion: UNKNOWN (redmi10) newest RSSI row is 999 s old"

def test_no_signal_summary_names_the_failed_verdict_gate():
    # Live 2026-12-25 router-station report: AUC 0.587 < 0.60 beside significant-looking p
    # values and NO_SIGNAL. The line must name the gate that failed, or a reader cannot tell
    # why a p <= 0.05 did not produce SIGNAL.
    house = {"auc": {"rssi_step": 0.585, "rssi_std": 0.587, "level_dev": 0.509},
             "p_shift_null": {"rssi_std": 0.04, "rssi_step": 0.04},
             "p_rotation_null": 0.005,
             "best_variance_feature": "rssi_std", "lead_over_level": 0.078,
             "stratified_by_hour": {"p_shift_null": {"rssi_std": 0.04}},
             "joined": 1567, "active": 237}
    line = rm.summary({"state": "NO_SIGNAL", "house": house})
    assert line.endswith("; gate failed: auc 0.587 < 0.60")
    bad_p = dict(house, p_shift_null={"rssi_std": 0.12, "rssi_step": 0.12})
    line2 = rm.summary({"state": "NO_SIGNAL", "house": bad_p})
    assert "gate failed: auc 0.587 < 0.60, p 0.120 > 0.05" in line2
    assert "gate failed" not in rm.summary({"state": "SIGNAL", "house": house})
    thin = {k: v for k, v in house.items() if k != "lead_over_level"}
    assert "gate failed" not in rm.summary({"state": "NO_SIGNAL", "house": thin})
    assert rm.gate_line({"best_variance_feature": "rssi_std",
                         "auc": {"rssi_std": True},
                         "p_shift_null": {"rssi_std": 0.04}, "lead_over_level": 0.1}) == ""


def test_summary_names_the_stale_vantage_and_never_reads_as_fresh_signal():
    m = rm
    # The retained stale result carries a SIGNAL study, but the top-level state is UNKNOWN
    # (the newest row passed STALE_S). The emitted line must name the vantage and stay UNKNOWN:
    # a bare "newest RSSI row is ..." left a dossier reader unsure which vantage died, and a
    # SIGNAL-flavoured line would read as current evidence when it is retained history.
    stale = {"vantage": "redmi10", "state": "UNKNOWN",
             "reason": "newest RSSI row is 999 s old (limit 21600 s); the result is not current",
             "house": {"state": "SIGNAL", "auc": {"rssi_step": 0.6, "rssi_std": 0.64,
                                                  "level_dev": 0.5}}}
    line = m.summary(stale)
    assert line.startswith("rssi-motion: UNKNOWN (redmi10)")
    assert "SIGNAL" not in line
    # A diagnostic reason that already names the vantage is not doubled.
    named = {"vantage": "router-station", "state": "UNKNOWN",
             "reason": "router-station newest RSSI row is 999 s old"}
    assert m.summary(named) == ("rssi-motion: UNKNOWN (router-station) "
                                "router-station newest RSSI row is 999 s old")
    # Missing vantage key defaults to the phone vantage, never a bare UNKNOWN.
    assert m.summary({"state": "UNKNOWN", "reason": "log missing"}) == \
        "rssi-motion: UNKNOWN (redmi10) log missing"

def test_rotation_null_keeps_continuity_and_is_not_floored_at_the_day_shift_minimum():
    """A rotation shift breaks the label alignment but keeps the series contiguous.

    Counterexample this guards: a variance feature whose real alignment is not at 24 h would
    read p=0.04 under the 24 day-shift null (the smallest it can give) whether or not the
    coincidence is real; the rotation null has 200 draws, so it can say 0.01 or 0.5.
    """
    f, lab = make(18, planted=True)
    p_rot = rm.p_rotation(f, lab, "rssi_step")
    assert p_rot is not None and p_rot < 0.05
    f, lab = make(18, planted=False)
    p_rot = rm.p_rotation(f, lab, "rssi_step")
    assert p_rot is not None and p_rot > 0.05
    # Deterministic: same seed, same answer; too few buckets is UNKNOWN (None), never a guess.
    assert rm.p_rotation(f, lab, "rssi_step") == rm.p_rotation(f, lab, "rssi_step")
    assert rm.p_rotation({T0: {"rssi_std": 1.0, "rssi_step": 1.0, "level_dev": 0.0, "phone_acc_std": None}},
                         {T0: True}, "rssi_step") is None

def test_rotation_null_keeps_every_bucket_in_every_rotation(monkeypatch):
    # The ring is span + BUCKET_S; with a ring of span the first and last buckets collide and every
    # rotated series loses one bucket (review 2026-12-23).
    f, lab = make(2, planted=False)
    seen = []
    real = rm.score

    def spy(feats, label, shift_s=0):
        seen.append(len(feats))
        return real(feats, label, shift_s)

    monkeypatch.setattr(rm, "score", spy)
    assert rm.p_rotation(f, lab, "rssi_step", rotations=10) is not None
    assert len(seen) == 11  # one observed score plus ten rotations
    assert all(count == len(f) for count in seen)


def test_camera_buckets_drop_sensor_floor_buckets():
    import datetime as dt
    def bucket(minute, **kw):
        b = {"utc_iso": dt.datetime.fromtimestamp(T0 + minute * 60, dt.timezone.utc).isoformat(),
             "activity": 0.5, "frame_pairs": 5, "mean_luma": 50.0}
        b.update(kw)
        return b
    doc = {"rooms": {"living room": {"activity_quantiles": {"p90": 0.4}, "buckets": [
        bucket(0),                                        # measurable: kept
        bucket(15, mean_luma=5.0),                       # fixture carries frame_pairs=5 (post-fix measurable): kept despite low mean luma
        bucket(30, dim_pairs=5, frame_pairs=0),          # fixed all-dim bucket: dropped
        bucket(45, dim_pairs=2, mean_luma=5.0),          # post-fix mixed: measurable pairs remain, mean luma low: kept
        bucket(60, mean_luma=None),                      # no luma recorded: kept (pre-luma curve)
    ]}}}
    rows = rm.camera_buckets(doc)["living room"]
    assert sorted(rows) == [T0, T0 + 15 * 60, T0 + 45 * 60, T0 + 60 * 60]


START = int(rm.rt.parse_iso(rm.COMPANION_START_UTC).timestamp())


def _camera_bucket(t, act):
    return {"utc_iso": rm.rt.datetime.datetime.fromtimestamp(
        t, rm.rt.datetime.timezone.utc).isoformat(), "activity": act, "frame_pairs": 3}


def test_coarse_camera_needs_half_the_sub_buckets_and_recomputes_p90():
    # The 60-minute companion window: only post-start 15-minute buckets count, a coarse window
    # needs at least 2 of its 4 sub-buckets, its activity is their mean, and p90 is recomputed
    # over that post-start coarse series rather than reused from the 15-minute quantiles.
    h0, h1, h2 = START, START + 3600, START + 7200
    buckets = [
        _camera_bucket(h0 - 900, 9.0),                                   # before start: ignored
        _camera_bucket(h0, 0.1), _camera_bucket(h0 + 900, 0.3),          # 2 of 4: mean 0.2
        _camera_bucket(h1, 0.2),                                         # 1 of 4: dropped
        _camera_bucket(h2, 1.0), _camera_bucket(h2 + 900, 1.0),
        _camera_bucket(h2 + 1800, 1.0),                                  # 3 of 4: mean 1.0
    ]
    doc = {"rooms": {"hall": {"activity_quantiles": {"p90": 0.2}, "buckets": buckets}}}
    rooms = rm.coarse_camera(doc, START)
    assert sorted(rooms["hall"]) == [h0, h2]
    assert rooms["hall"][h0] == (0.2, 1.0)  # sorted [0.2, 1.0], index int(2*0.9)=1
    assert rooms["hall"][h2] == (1.0, 1.0)


def _write_companion_site(tmp_path, first_hour, hours, planted=True, seed=7):
    site = tmp_path / "site"
    (site / "spatial/work/household").mkdir(parents=True)
    (site / "senses/map").mkdir(parents=True)
    rng = random.Random(seed)
    buckets, rows = [], []
    for h in range(hours):
        t = first_hour + h * 3600
        active = (h % 24) in range(8, 12) and rng.random() < 0.7 or rng.random() < 0.05
        act = 0.5 if active else 0.01
        for k in range(4):
            buckets.append(_camera_bucket(t + k * 900, act))
        for k in range(12):
            if active and planted:
                dbm = -60 + (5 if k % 2 else -5) + rng.randint(-1, 1)
            else:
                dbm = -60 + rng.randint(-1, 1)
            rows.append(json.dumps({"ts": t + k * 300,
                                    "clients": [{"name": "Redmi-10", "dbm": dbm}]}))
    doc = {"rooms": {"hall": {"activity_quantiles": {"p90": 0.2}, "buckets": buckets}}}
    (site / "spatial/work/household/activity.json").write_text(json.dumps(doc))
    archive = site / "senses/map/router-station-redmi10.jsonl"
    archive.write_text("\n".join(rows) + "\n")
    return site, archive


def test_companion_judges_only_post_start_data(tmp_path):
    # 13 days of data before the protocol start must not count toward the companion's joined
    # buckets: only the 3 post-start hours exist, so it stays UNKNOWN with joined == 3.
    site = tmp_path / "site"
    (site / "spatial/work/household").mkdir(parents=True)
    (site / "senses/map").mkdir(parents=True)
    buckets, rows = [], []
    for h in range(13 * 24):
        t = START - 13 * DAY + h * 3600
        act = 0.5 if (h % 24) in range(8, 12) else 0.01
        for k in range(4):
            buckets.append(_camera_bucket(t + k * 900, act))
        for k in range(12):
            rows.append(json.dumps({"ts": t + k * 300,
                                    "clients": [{"name": "Redmi-10", "dbm": -60 + (k % 3)}]}))
    for h in range(3):
        t = START + h * 3600
        for k in range(4):
            buckets.append(_camera_bucket(t + k * 900, 0.2))
        for k in range(12):
            rows.append(json.dumps({"ts": t + k * 300,
                                    "clients": [{"name": "Redmi-10", "dbm": -60 + (k % 3)}]}))
    doc = {"rooms": {"hall": {"activity_quantiles": {"p90": 0.2}, "buckets": buckets}}}
    (site / "spatial/work/household/activity.json").write_text(json.dumps(doc))
    archive = site / "senses/map/router-station-redmi10.jsonl"
    archive.write_text("\n".join(rows) + "\n")
    now = rm.rt.datetime.datetime.fromtimestamp(START + 3 * 3600, rm.rt.datetime.timezone.utc)
    res = rm.companion(str(site), str(archive), now)
    assert res["state"] == "UNKNOWN"
    assert res["house"]["joined"] == 3 and res["rssi_buckets"] == 3
    assert res["rssi_hours"] == 3 and res["rssi_largest_gap_s"] == 0
    assert res["protocol_start_utc"] == rm.COMPANION_START_UTC
    assert res["bucket_s"] == rm.COMPANION_BUCKET_S
    assert res["min_rssi_rows_per_bucket"] == rm.COMPANION_MIN_RSSI


def test_companion_reports_router_coverage_and_largest_gap(tmp_path):
    # Two post-start hours separated by 5 empty hours: a reader must see that the
    # elapsed "prospective since" span is not the observed span.
    site = tmp_path / "site"
    (site / "spatial/work/household").mkdir(parents=True)
    (site / "senses/map").mkdir(parents=True)
    buckets, rows = [], []
    for h in (0, 6):
        t = START + h * 3600
        for k in range(4):
            buckets.append(_camera_bucket(t + k * 900, 0.2))
        for k in range(12):
            rows.append(json.dumps({"ts": t + k * 300,
                                    "clients": [{"name": "Redmi-10", "dbm": -60 + (k % 3)}]}))
    doc = {"rooms": {"hall": {"activity_quantiles": {"p90": 0.2}, "buckets": buckets}}}
    (site / "spatial/work/household/activity.json").write_text(json.dumps(doc))
    archive = site / "senses/map/router-station-redmi10.jsonl"
    archive.write_text("\n".join(rows) + "\n")
    now = rm.rt.datetime.datetime.fromtimestamp(START + 7 * 3600, rm.rt.datetime.timezone.utc)
    res = rm.companion(str(site), str(archive), now)
    assert res["rssi_hours"] == 2 and res["rssi_largest_gap_s"] == 5 * 3600
    line = rm.companion_line(res)
    assert "; 2 h with router rows, largest gap 5 h)" in line


def test_companion_is_signal_with_planted_post_start_jitter_and_noise_is_not(tmp_path):
    planted_site, planted_log = _write_companion_site(
        tmp_path / "planted", START, 13 * 24, planted=True)
    now = rm.rt.datetime.datetime.fromtimestamp(
        START + 13 * DAY, rm.rt.datetime.timezone.utc)
    res = rm.companion(str(planted_site), str(planted_log), now)
    assert res["state"] == "SIGNAL"
    assert res["house"]["joined"] >= rm.MIN_JOINED
    assert res["house"]["active"] >= rm.MIN_ACTIVE
    quiet_site, quiet_log = _write_companion_site(
        tmp_path / "quiet", START, 13 * 24, planted=False, seed=8)
    quiet = rm.companion(str(quiet_site), str(quiet_log), now)
    assert quiet["state"] == "NO_SIGNAL"


def test_companion_is_unknown_without_post_start_rows_or_when_stale(tmp_path):
    site, archive = _write_companion_site(tmp_path, START, 13 * 24)
    fresh_now = rm.rt.datetime.datetime.fromtimestamp(
        START + 13 * DAY, rm.rt.datetime.timezone.utc)
    stale = rm.companion(str(site), str(archive), fresh_now + rm.rt.datetime.timedelta(days=2))
    assert stale["state"] == "UNKNOWN" and "not current" in stale["reason"]
    # A camera table whose buckets all predate START cannot produce coarse buckets.
    early_site, early_log = _write_companion_site(tmp_path / "early", START - 13 * DAY, 13 * 24)
    early = rm.companion(str(early_site), str(early_log), fresh_now)
    assert early["state"] == "UNKNOWN" and "protocol start" in early["reason"]


def test_companion_line_reports_progress_and_verdict():
    u = {"state": "UNKNOWN", "bucket_s": 3600, "protocol_start_utc": rm.COMPANION_START_UTC,
         "house": {"state": "UNKNOWN", "joined": 12, "active": 1,
                   "reason": "need >= 300 joined buckets and >= 20 active"}}
    line = rm.companion_line(u)
    assert line.startswith("rssi-motion companion 60m (bucket 3600 s, prospective since 2026-12-27T00:00:00Z): UNKNOWN")
    assert "12 joined, 1 active so far" in line
    f, lab = make(18, planted=True)
    sig = {"state": "SIGNAL", "bucket_s": 3600, "protocol_start_utc": rm.COMPANION_START_UTC,
           "house": rm.study(f, lab)}
    line = rm.companion_line(sig)
    assert line.startswith(
        "rssi-motion companion 60m (bucket 3600 s, prospective since 2026-12-27T00:00:00Z): SIGNAL house auc")

import json

import pytest

from mishe_tauftauf import system1_savings as s

NOW = 1_800_000_000.0


def _write_rows(home, rows):
    path = home / "decision-log" / "wake-gate.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _budget(home, observed=NOW):
    path = home / "engine" / "budget.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"routerai": {"decision": {
        "calls_today": 3, "daily_cap": 2000, "spent": 0.01, "spend_limit": 50.0, "observed_at": observed}}}),
        encoding="utf-8")


def _wake(key, ts, trigger, same, result):
    return [
        {"kind": "start", "key": key, "role": "x", "ts": ts, "trigger": trigger, "same_dossier_as_last": same},
        {"kind": "end", "key": key, "role": "x", "ts": ts + 5, "state": "yielded", "result": result},
    ]


def _signal_wakes(name, count, changed):
    """Count wakes co-firing on one signal, with `changed` of them yielding changed."""
    rows = []
    for i in range(count):
        key = f"{name}-{i}"
        result = "changed" if i < changed else "verified"
        rows += [
            {"kind": "start", "key": key, "role": "x", "ts": NOW - 100 - i,
             "trigger": "signal:" + name, "reasons": ["signal:" + name],
             "same_dossier_as_last": False},
            {"kind": "end", "key": key, "role": "x", "ts": NOW - 95 - i,
             "state": "yielded", "result": result},
        ]
    return rows


def test_measures_trigger_classes_and_projected_skip(tmp_path):
    rows = []
    rows += _wake("a", NOW - 100, "signal:ci", False, "changed")
    rows += _wake("b", NOW - 200, "inbox", True, "verified")
    rows += _wake("c", NOW - 300, "intention:again", True, "changed")
    rows += _wake("old", NOW - 2 * 86400, "inbox", False, "changed")  # outside the window
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["starts"] == 3
    assert out["starts_by_trigger"] == {"signal": 1, "inbox": 1, "intention": 1}
    assert out["changed_by_trigger"] == {
        "inbox": {"ended": 1, "yielded": 1, "changed": 0, "changed_rate": 0.0},
        "intention": {"ended": 1, "yielded": 1, "changed": 1, "changed_rate": 1.0},
        "signal": {"ended": 1, "yielded": 1, "changed": 1, "changed_rate": 1.0},
    }
    assert out["gate"] == "off" and out["avoided"] == 0
    assert out["projected_skip"] == 2
    assert out["changed_rate_all"] == round(2 / 3, 4)
    assert out["changed_rate_projected_skip"] == 0.5
    assert out["decision"]["calls_today"] == 3


def test_three_hour_role_idle_escape_leaves_same_dossier_wake_out_of_projected_skip(tmp_path):
    rows = _wake("idle", NOW - 20000, "intention:again", True, "verified")
    rows += _wake("busy", NOW - 100, "intention:again", True, "verified")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    # The role's first wake has no earlier start; the second is 19 900 s later, past the
    # 3 h escape. Both are forced, so a gate with that escape would skip neither.
    assert out["projected_skip"] == 2
    assert out["skip_eligible"] == 0
    assert out["skip_forced"] == 2



def test_skip_eligible_in_window_excludes_same_dossier_wakes_before_the_window(tmp_path):
    rows = _wake("old-first", NOW - 2 * 86400 - 100, "intention:again", False, "verified")
    rows += _wake("old-repeat", NOW - 2 * 86400, "intention:again", True, "changed")
    rows += _wake("first", NOW - 300, "intention:again", False, "verified")
    rows += _wake("second", NOW - 200, "intention:again", True, "verified")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    # The idle-escape projection spans the whole ledger (the old repeat is eligible), but the
    # report is a trailing-window measurement, so only the in-window repeat counts here.
    assert out["skip_eligible"] == 2
    assert out["skip_eligible_in_window"] == 1

def test_repeated_same_dossier_wakes_within_three_hours_stay_projected_skips(tmp_path):
    rows = _wake("first", NOW - 400, "intention:again", False, "verified")
    rows += _wake("second", NOW - 300, "intention:again", True, "verified")
    rows += _wake("third", NOW - 200, "intention:again", True, "changed")
    rows += _wake("fourth", NOW - 100, "intention:again", True, "blocked")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["skip_eligible"] == 3
    assert out["skip_forced"] == 0
    assert out["changed_rate_skip_eligible"] == round(1 / 3, 4)
    # A skipped wake that would have blocked also loses work, so the lost rate counts both.
    assert out["lost_rate_skip_eligible"] == round(2 / 3, 4)
    assert out["changed_rate_projected_skip"] == round(1 / 3, 4)
    # "second" is the first repeat (run2); the later ones extend the run.
    assert out["unchanged_runs"]["bands"] == {
        "run2": {"n": 1, "changed": 0, "changed_rate": 0.0},
        "run3": {"n": 1, "changed": 1, "changed_rate": 1.0},
        "run4": {"n": 1, "changed": 1, "changed_rate": 1.0},
    }
    assert out["unchanged_runs"]["settled_runs"]["run6+"] == {
        "settled": 0, "changed": 0, "changed_rate": None, "unsettled": 0, "by_trigger": {},
        "by_role": {}, "by_role_recent": {}, "by_reason": {}, "by_reason_recent": {}}


def test_a_longer_window_reads_the_same_ledger_without_moving_the_lifetime_counts(tmp_path):
    rows = _wake("old", NOW - 3 * 86400, "intention:again", False, "verified")
    rows += _wake("base", NOW - 300, "intention:again", False, "verified")
    rows += _wake("repeat", NOW - 200, "intention:again", True, "verified")
    rows += _wake("repeat2", NOW - 100, "intention:again", True, "changed")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    day = s.measure(tmp_path, now=NOW)
    week = s.measure(tmp_path, now=NOW, window_s=7 * 86400)
    # The window decides which starts count: "old" is outside 24 h and inside 7 days.
    assert day["window_h"] == 24 and week["window_h"] == 168
    assert week["starts"] == 4 and day["starts"] == 3
    # Lifetime projections read the whole ledger, so they do not move with the window.
    assert day["skip_eligible"] == week["skip_eligible"] == 2
    # The all-wakes rate is windowed like every other count: one changed of three ended
    # wakes in 24 h, one of four over the week.
    assert day["changed_rate_all"] == round(1 / 3, 4)
    assert week["changed_rate_all"] == 0.25


def test_skip_eligible_unsettled_counts_end_rows_that_never_settled(tmp_path):
    rows = _wake("first", NOW - 500, "intention:again", False, "verified")
    rows += _wake("second", NOW - 400, "intention:again", True, "verified")
    rows += _wake("third", NOW - 300, "intention:again", True, "changed")
    # An end row the engine never settled, and one with an unknown result: both stay
    # skip-eligible but no settled wake could have done work.
    rows += [
        {"kind": "start", "key": "torn", "role": "x", "ts": NOW - 200,
         "trigger": "intention:again", "same_dossier_as_last": True},
        {"kind": "end", "key": "torn", "role": "x", "ts": NOW - 195, "state": "unknown"},
        {"kind": "start", "key": "failed", "role": "x", "ts": NOW - 100,
         "trigger": "intention:again", "same_dossier_as_last": True},
        {"kind": "end", "key": "failed", "role": "x", "ts": NOW - 95, "state": "failed"},
    ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["skip_eligible"] == 4
    assert out["skip_eligible_unsettled"] == 2
    # The lost rate keeps the unsettled ends in its denominator: 1 changed of 4.
    assert out["lost_rate_skip_eligible"] == round(1 / 4, 4)

def test_settled_window_rates_drop_unsettled_ends_from_the_denominator(tmp_path):
    rows = _wake("first", NOW - 500, "intention:again", False, "verified")
    rows += _wake("second", NOW - 400, "intention:again", True, "changed")
    rows += _wake("third", NOW - 300, "intention:again", True, "verified")
    rows += [
        {"kind": "start", "key": "torn", "role": "x", "ts": NOW - 200,
         "trigger": "intention:again", "same_dossier_as_last": True},
        {"kind": "end", "key": "torn", "role": "x", "ts": NOW - 195, "state": "unknown"},
    ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    # The raw rate counts the unsettled end against 3 eligible wakes: 1 changed of 3.
    assert out["changed_rate_skip_eligible"] == round(1 / 3, 4)
    # Over settled ends only it is 1 changed of the 2 that settled. The window counts
    # 3 eligible wakes, so the settled denominator must be reported beside the rate:
    # pairing the rate with the raw count would divide by the unsettled end too.
    assert out["skip_eligible_in_window"] == 3
    assert out["skip_eligible_settled_in_window"] == 2
    assert out["settled_changed_rate_skip_eligible_in_window"] == 0.5
    assert out["settled_lost_rate_skip_eligible_in_window"] == 0.5


def test_settled_window_rate_is_none_without_a_settled_eligible_wake(tmp_path):
    rows = _wake("first", NOW - 500, "intention:again", False, "verified")
    rows += [
        {"kind": "start", "key": "torn", "role": "x", "ts": NOW - 200,
         "trigger": "intention:again", "same_dossier_as_last": True},
        {"kind": "end", "key": "torn", "role": "x", "ts": NOW - 195, "state": "failed"},
    ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    # An empty settled sample must read as None, not a vacuous zero rate.
    assert out["settled_changed_rate_skip_eligible_in_window"] is None
    assert out["settled_lost_rate_skip_eligible_in_window"] is None

def test_unsettled_end_keeps_its_changed_receipt_out_of_the_raw_numerators(tmp_path):
    # An UNKNOWN end can retain result="changed" (the engine wrote a receipt, then
    # failed). The raw skip-eligible rates must not credit it: it is not settled work,
    # and counting it in the numerator while subtracting it from the denominator makes
    # "raw rate x eligible - unsettled" disagree with the settled window rate.
    rows = _wake("first", NOW - 500, "intention:again", False, "verified")
    rows += _wake("second", NOW - 400, "intention:again", True, "changed")
    rows += _wake("third", NOW - 300, "intention:again", True, "verified")
    rows += [
        {"kind": "start", "key": "failed", "role": "x", "ts": NOW - 200,
         "trigger": "intention:again", "same_dossier_as_last": True},
        {"kind": "end", "key": "failed", "role": "x", "ts": NOW - 195, "state": "unknown",
         "result": "changed"},
    ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["skip_eligible"] == 3
    assert out["skip_eligible_unsettled"] == 1
    # One settled changed of three eligible: the unsettled receipt is not a second.
    assert out["changed_rate_skip_eligible"] == round(1 / 3, 4)
    assert out["lost_rate_skip_eligible"] == round(1 / 3, 4)
    # The settled window rate is over the two settled ends only.
    assert out["skip_eligible_settled_in_window"] == 2
    assert out["settled_changed_rate_skip_eligible_in_window"] == 0.5


def test_forced_in_window_counts_only_forced_wakes_inside_the_window(tmp_path):
    rows = _wake("old", NOW - 2 * 86400 - 20000, "intention:again", False, "verified")
    rows += _wake("old-repeat", NOW - 2 * 86400, "intention:again", True, "verified")
    rows += _wake("recent", NOW - 200, "intention:again", True, "verified")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    # Both forced wakes are lifetime (the old repeat is 17 h idle from its role's previous
    # start), but the report is trailing-window: only the recent repeat is inside it.
    assert out["skip_forced"] == 2
    assert out["skip_forced_in_window"] == 1

def test_a_differing_dossier_restarts_the_run_band(tmp_path):
    rows = _wake("z", NOW - 500, "intention:again", False, "verified")
    rows += _wake("a", NOW - 400, "intention:again", False, "verified")
    rows += _wake("b", NOW - 300, "intention:again", True, "verified")
    rows += _wake("c", NOW - 200, "inbox", False, "changed")
    rows += _wake("d", NOW - 100, "intention:again", True, "verified")
    for row in rows:
        row.setdefault("dossier_hash", "same")
    rows[6]["dossier_hash"] = "after-inbox"  # c's start Row index 6: z,a,b,c -> c start
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    # a repeats z's hash (run2, but a is not same-dossier so not counted); b repeats it again
    # (run3). c has another dossier, so d restarts at run1 instead of continuing at run4.
    assert set(out["unchanged_runs"]["bands"]) == {"run1", "run3"}
    assert out["unchanged_runs"]["bands"]["run3"]["n"] == 1


def test_deep_split_counts_a_run_the_start_row_does_not_verify(tmp_path):
    # A role's previous wake yielded changed, so the next start's same_dossier_as_last is
    # False even though its dossier hash is unchanged: seven wakes, runs 2..7, deep at 6 and 7.
    # The bands judge a skip rule and require the verified predecessor; the deep split judges
    # a run-length rule, so it must count both wakes or its deep sample is not the run's.
    rows = _wake("r1", NOW - 700, "intention:again", False, "changed")
    for i in range(2, 8):
        rows += _wake(f"r{i}", NOW - 700 + 10 * i, "intention:again", False, "verified")
    for row in rows:
        row.setdefault("dossier_hash", "same")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    # No start row carries the verified predecessor, so the skip bands stay empty ...
    assert out["unchanged_runs"]["bands"] == {}
    # ... while the deep split still sees both deep wakes of the unchanged run.
    deep = out["unchanged_runs"]["settled_runs"]["run6+"]
    assert deep["settled"] == 2 and deep["changed"] == 0
    assert deep["by_role"] == {"x": {"settled": 2, "changed": 0, "changed_rate": 0.0}}


def test_deep_run_settled_rate_excludes_unsettled_and_splits_by_trigger(tmp_path):
    # Seven identical-dossier wakes of one role: runs 2..7. Only runs 6 and 7 are deep.
    # Run 6 settled verified, run 7 has a failed engine (state unknown, no result).
    rows = _wake("r1", NOW - 700, "intention:again", False, "verified")
    for i, trigger in enumerate(("intention:again", "intention:again",
                                 "intention:again", "intention:again", "inbox"), start=2):
        rows += _wake(f"r{i}", NOW - 800 + 10 * i, trigger, True, "verified")
    rows += _wake("r7", NOW - 100, "intention:again", True, "changed")
    rows[-1]["state"] = "unknown"  # the engine failed after writing a changed receipt
    for row in rows:
        row.setdefault("dossier_hash", "same")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    deep = out["unchanged_runs"]["settled_runs"]["run6+"]
    # run6 settled verified; run7 did not settle, so its changed receipt is not counted
    assert deep["settled"] == 1 and deep["changed"] == 0
    assert deep["unsettled"] == 1
    assert deep["by_trigger"] == {"intention": 1}
    assert deep["by_role"] == {"x": {"settled": 1, "changed": 0, "changed_rate": 0.0}}


def test_deep_run_role_split_separates_a_plate_empty_role_from_one_with_work(tmp_path):
    # Two roles each run seven identical-dossier wakes: runs 6 and 7 are deep.
    # "idle" settles verified both times; "busy" settles changed once and blocked once.
    rows = []
    for role, results in (("idle", ("verified", "verified")), ("busy", ("changed", "blocked"))):
        for i in range(5):
            rows += _wake(f"{role}-{i}", NOW - 900 + 10 * i, "intention:again", True, "verified")
        for i, result in enumerate(results, start=5):
            rows += _wake(f"{role}-{i}", NOW - 900 + 10 * i, "intention:again", True, result)
    for row in rows:
        row.setdefault("dossier_hash", "same")
        row["role"] = row["key"].split("-")[0]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    by_role = out["unchanged_runs"]["settled_runs"]["run6+"]["by_role"]
    recent = out["unchanged_runs"]["settled_runs"]["run6+"]["by_role_recent"]
    # The pooled rate is 0.5, which alone would hide that one role never changed
    assert by_role["idle"] == {"settled": 2, "changed": 0, "changed_rate": 0.0}
    assert by_role["busy"] == {"settled": 2, "changed": 2, "changed_rate": 1.0}
    # All rows are inside the recent window here, so the dated split matches the lifetime one
    assert recent == by_role


def test_deep_run_recent_role_split_drops_rows_older_than_the_window(tmp_path):
    # Two roles each run seven identical-dossier wakes: runs 6 and 7 are deep for both.
    # "old" settles verified ten days back; "new" settles changed inside the window. The
    # lifetime split keeps both; the dated split keeps only the recent role.
    rows = []
    for role, base, result in (("old", NOW - s.RECENT_S - 10 * 86400, "verified"),
                               ("new", NOW - 900, "changed")):
        for i in range(7):
            rows += _wake(f"{role}-{i}", base + 10 * i, "intention:again", True, result)
    for row in rows:
        row.setdefault("dossier_hash", "same")
        row["role"] = row["key"].split("-")[0]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    deep = out["unchanged_runs"]["settled_runs"]["run6+"]
    assert deep["by_role"]["old"] == {"settled": 2, "changed": 0, "changed_rate": 0.0}
    assert deep["by_role"]["new"] == {"settled": 2, "changed": 2, "changed_rate": 1.0}
    assert deep["by_role_recent"] == {"new": {"settled": 2, "changed": 2, "changed_rate": 1.0}}

def test_deep_run_reason_split_separates_again_from_idle_initiative(tmp_path):
    # Seven identical-dossier wakes: runs 2..7. Runs 6 and 7 are deep and carry the same
    # dossier, but run 6 was an ``again`` timer and run 7 idle initiative. The pooled deep
    # rate is 1 of 2; the split must show which intention the changed wake came from.
    rows = []
    for i in range(5):
        rows += [
            {"kind": "start", "key": f"r{i}", "role": "x", "ts": NOW - 900 + 10 * i,
             "trigger": "intention:again", "reasons": ["intention:again"],
             "same_dossier_as_last": True, "dossier_hash": "same"},
            {"kind": "end", "key": f"r{i}", "role": "x", "ts": NOW - 895 + 10 * i,
             "state": "yielded", "result": "verified"},
        ]
    for i, (reasons, result) in enumerate(((["intention:again"], "changed"),
                                           (["intention:idle-initiative"], "verified")), start=5):
        rows += [
            {"kind": "start", "key": f"r{i}", "role": "x", "ts": NOW - 900 + 10 * i,
             "trigger": reasons[0], "reasons": reasons,
             "same_dossier_as_last": True, "dossier_hash": "same"},
            {"kind": "end", "key": f"r{i}", "role": "x", "ts": NOW - 895 + 10 * i,
             "state": "yielded", "result": result},
        ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    deep = s.measure(tmp_path, now=NOW)["unchanged_runs"]["settled_runs"]["run6+"]
    assert deep["settled"] == 2 and deep["changed"] == 1
    assert deep["by_reason"] == {"again_only": {"settled": 1, "changed": 1, "changed_rate": 1.0},
                                 "idle_only": {"settled": 1, "changed": 0, "changed_rate": 0.0}}
    assert deep["by_reason_recent"] == deep["by_reason"]


def test_trigger_rates_use_clean_yields_and_retain_failed_end_counts(tmp_path):
    rows = _wake("changed", NOW - 100, "signal:ci", False, "changed")
    rows += _wake("blocked", NOW - 90, "signal:ci", False, "blocked")
    rows += _wake("verified", NOW - 85, "signal:ci", False, "verified")
    rows += _wake("failed", NOW - 80, "signal:ci", False, "changed")
    rows[-1]["state"] = "unknown"  # the engine failed after writing the receipt
    rows += _wake("no-result", NOW - 70, "signal:ci", False, None)
    rows += _wake("failed-only", NOW - 60, "inbox", False, None)
    rows[-1]["state"] = "unknown"
    rows += _wake("running", NOW - 50, "intention:again", False, None)[:1]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)

    out = s.measure(tmp_path, now=NOW)

    assert out["changed_by_trigger"] == {
        "inbox": {"ended": 1, "yielded": 0, "changed": 0, "changed_rate": None},
        "intention": {"ended": 0, "yielded": 0, "changed": 0, "changed_rate": None},
        "signal": {"ended": 5, "yielded": 3, "changed": 1, "changed_rate": 0.3333},
    }
    assert out["ended"] == 6
    assert out["results"] == {"blocked": 1, "changed": 2, "none": 2, "verified": 1}


def test_per_signal_rates_from_reasons_with_cofiring(tmp_path):
    rows = [
        {"kind": "start", "key": "w1", "role": "x", "ts": NOW - 100,
         "trigger": "signal:a",
         "reasons": ["signal:a", "signal:b", "signal:a", "signal:", 42, None, "intention:again"],
         "same_dossier_as_last": False},
        {"kind": "end", "key": "w1", "role": "x", "ts": NOW - 95, "state": "yielded", "result": "changed"},
        {"kind": "start", "key": "w2", "role": "x", "ts": NOW - 90,
         "trigger": "signal:b", "reasons": ["signal:b"], "same_dossier_as_last": False},
        {"kind": "end", "key": "w2", "role": "x", "ts": NOW - 85, "state": "yielded", "result": "verified"},
    ]
    rows += _wake("w3", NOW - 80, "inbox", False, "changed")  # no signal reasons
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["changed_by_signal"] == {
        "a": {"ended": 1, "yielded": 1, "changed": 1, "verified": 0, "changed_rate": 1.0},
        "b": {"ended": 2, "yielded": 2, "changed": 1, "verified": 1, "changed_rate": 0.5},
    }
    assert set(out["sole_signal_receipts"]) == {"b"}
    assert out["retirement_candidates"] == []


def test_retirement_candidate_needs_volume_and_low_rate(tmp_path):
    rows = []
    rows += _signal_wakes("wasteful", 20, 1)    # 0.05 -> flag
    rows += _signal_wakes("productive", 20, 4)  # 0.20 -> no flag
    rows += _signal_wakes("rare", 5, 0)         # low volume -> exempt
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["changed_by_signal"]["wasteful"]["changed_rate"] == 0.05
    assert out["retirement_candidates"] == ["wasteful"]



def test_retirement_candidate_waits_for_settled_wakes(tmp_path):
    # 20 ended wakes, but only 7 settled; 1 of 7 changed reads 0.1429 below the 15% line.
    # The ratio is too unstable to flag until the denominator itself reaches 20 settled.
    rows = []
    for i in range(20):
        key = f"thin-{i}"
        rows.append({
            "kind": "start", "key": key, "role": "x", "ts": NOW - 100 - i,
            "trigger": "signal:thin", "reasons": ["signal:thin"], "same_dossier_as_last": False,
        })
        if i < 7:
            rows.append({
                "kind": "end", "key": key, "role": "x", "ts": NOW - 95 - i,
                "state": "yielded", "result": "changed" if i == 0 else "verified",
            })
        else:
            rows.append({
                "kind": "end", "key": key, "role": "x", "ts": NOW - 95 - i,
                "state": "unknown",
            })
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["changed_by_signal"]["thin"]["ended"] == 20
    assert out["changed_by_signal"]["thin"]["yielded"] == 7
    assert out["changed_by_signal"]["thin"]["changed_rate"] == round(1 / 7, 4)
    assert out["retirement_candidates"] == []


def test_retirement_review_reports_cofiring_evidence(tmp_path):
    rows = []
    for i in range(20):
        key = f"wasteful-{i}"
        reasons, result = ["signal:wasteful"], "verified"
        if i == 0:
            result = "changed"
            reasons = ["signal:wasteful", "inbox"]  # the DM would have woken this role anyway
        rows += [
            {"kind": "start", "key": key, "role": "x", "ts": NOW - 100 - i,
             "trigger": "signal:wasteful", "reasons": reasons, "same_dossier_as_last": False},
            {"kind": "end", "key": key, "role": "x", "ts": NOW - 95 - i,
             "state": "yielded", "result": result},
        ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["retirement_candidates"] == ["wasteful"]
    assert out["retirement_review"] == {
        "wasteful": {"changed": 1, "changed_cofired": 1, "changed_all_cofired": True},
    }


def test_retirement_review_flags_a_non_cofired_changed_wake(tmp_path):
    rows = []
    for i in range(20):
        key = f"wasteful-{i}"
        result = "changed" if i == 0 else "verified"
        rows += [
            {"kind": "start", "key": key, "role": "x", "ts": NOW - 100 - i,
             "trigger": "signal:wasteful", "reasons": ["signal:wasteful"],
             "same_dossier_as_last": False},
            {"kind": "end", "key": key, "role": "x", "ts": NOW - 95 - i,
             "state": "yielded", "result": result},
        ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["retirement_review"]["wasteful"] == {
        "changed": 1, "changed_cofired": 0, "changed_all_cofired": False,
    }


def _write_work_receipt(home, key, **fields):
    path = home / "wakes" / f"{key}.work.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(version=1, wake_key=key, role="x", claimed_result="verified",
                   evidence_state="KNOWN", commits_attributed=[], artifacts=[])
    payload.update(fields)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_sole_signal_receipts_count_factual_output_independently_of_yield(tmp_path):
    rows = _signal_wakes("delivery", 21, 1)
    rows[0]["reasons"].append("inbox")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    _write_work_receipt(tmp_path, "delivery-0", claimed_result="changed", commits_attributed=["a" * 40])
    artifact = {"path": "artifacts/verification.md", "size": 321, "sha256": "a" * 64}
    _write_work_receipt(tmp_path, "delivery-1", classification="commit-observed", artifacts=[artifact])
    _write_work_receipt(tmp_path, "delivery-2", commits_attributed=["b" * 40], artifacts=[artifact])
    _write_work_receipt(tmp_path, "delivery-3")
    for i in range(4, 21):
        _write_work_receipt(tmp_path, f"delivery-{i}")

    out = s.measure(tmp_path, now=NOW)

    assert out["retirement_review"]["delivery"]["changed_all_cofired"] is True
    assert out["sole_signal_receipts"]["delivery"] == {
        "known": 20, "unknown": 0, "with_attributed_commit": 1, "with_registered_artifact": 2,
    }


def test_sole_signal_receipts_report_bad_receipts_as_unknown(tmp_path):
    rows = _signal_wakes("delivery", 7, 0)
    rows[-1]["state"] = "unknown"
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    _write_work_receipt(tmp_path, "delivery-0", evidence_state="UNKNOWN")
    _write_work_receipt(tmp_path, "delivery-1", claimed_result="changed")
    _write_work_receipt(tmp_path, "delivery-2", artifacts=[None])
    _write_work_receipt(tmp_path, "delivery-3", role="other")
    _write_work_receipt(tmp_path, "delivery-4").write_text("{torn", encoding="utf-8")
    _write_work_receipt(tmp_path, "delivery-6")

    code, detail = s.duty(tmp_path, now=NOW)

    assert code == s.GREEN
    out = json.loads(detail.removeprefix("GREEN: "))
    assert out["sole_signal_receipts"]["delivery"] == {
        "known": 0, "unknown": 6, "with_attributed_commit": 0, "with_registered_artifact": 0,
    }


def test_cofired_ignores_own_duplicates_and_malformed_reasons():
    noisy = {"reasons": ["signal:a", "signal:a", 42, None, "signal:", ""]}
    assert s._cofired(noisy, "a") is False
    assert s._cofired({"reasons": ["signal:a", "intention:again"]}, "a") is True
    assert s._cofired({"reasons": ["signal:a", "signal:b"]}, "a") is True
    assert s._cofired({"reasons": None}, "a") is False


def test_retirement_candidate_excludes_signals_with_no_clean_yields(tmp_path):
    rows = []
    for i in range(20):
        key = f"unknown-{i}"
        rows += [
            {"kind": "start", "key": key, "role": "x", "ts": NOW - 100 - i,
             "trigger": "signal:unknown", "reasons": ["signal:unknown"], "same_dossier_as_last": False},
            {"kind": "end", "key": key, "role": "x", "ts": NOW - 95 - i,
             "state": "yielded", "result": "none"},
        ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    out = s.measure(tmp_path, now=NOW)
    assert out["changed_by_signal"]["unknown"]["changed_rate"] is None
    assert out["retirement_candidates"] == []


def test_live_gate_counts_skips_in_window(tmp_path):
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", True, "verified"))
    _budget(tmp_path)
    live = tmp_path / "decision-log" / "wake-gate-live.jsonl"
    live.write_text(json.dumps({"action": "skip", "ts": NOW - 10}) + "\n"
                    + json.dumps({"action": "skip", "ts": NOW - 2 * 86400}) + "\n", encoding="utf-8")
    out = s.measure(tmp_path, now=NOW)
    assert out["gate"] == "live" and out["avoided"] == 1


def test_missing_wake_ledger_is_unknown_not_green(tmp_path):
    _budget(tmp_path)
    code, line = s.duty(tmp_path, now=NOW)
    assert code == s.UNKNOWN and line.startswith("UNKNOWN")


def test_stale_or_missing_budget_is_unknown(tmp_path):
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path, observed=NOW - 7 * 3600)
    assert s.duty(tmp_path, now=NOW)[0] == s.UNKNOWN
    (tmp_path / "engine" / "budget.json").unlink()
    assert s.duty(tmp_path, now=NOW)[0] == s.UNKNOWN


@pytest.mark.parametrize("ledger", [
    "",
    "{not json\n",
    'null\n{"kind":"end","key":"orphan"}\n',
    '{"kind":"start","key":"missing-timestamp"}\n',
    '{"kind":"start","key":"nonfinite-timestamp","ts":"Infinity"}\n',
])
def test_ledger_without_readable_start_is_unknown(tmp_path, ledger):
    path = tmp_path / "decision-log" / "wake-gate.jsonl"
    path.parent.mkdir()
    path.write_text(ledger, encoding="utf-8")
    _budget(tmp_path)
    code, line = s.duty(tmp_path, now=NOW)
    assert code == s.UNKNOWN
    assert "wake-gate ledger has no readable start rows" in line


def test_torn_wake_line_preserves_readable_history_outside_window(tmp_path):
    _write_rows(tmp_path, _wake("old", NOW - 86401, "inbox", False, "changed"))
    path = tmp_path / "decision-log" / "wake-gate.jsonl"
    path.write_text("{torn\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    _budget(tmp_path)
    code, line = s.duty(tmp_path, now=NOW)
    assert code == s.GREEN
    numbers = json.loads(line.removeprefix("GREEN: "))
    assert numbers["starts"] == numbers["ended"] == 0


def test_main_prints_one_line_verdict(tmp_path, capsys):
    # main reads the real clock, so the budget observed_at is not fresh here: the verdict is UNKNOWN, and printed.
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    code = s.main(["--home", str(tmp_path)])
    out = capsys.readouterr().out
    assert code in (s.GREEN, s.UNKNOWN)
    assert out.startswith("mishe: system1-savings: ")


def _commit_rows(tmp_path, rows):
    path = tmp_path / "decision-log" / "commit-risk.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _commit(at, source, reason=None, *, label=None, outcome=None, final_label=None, sha=None):
    # A ledger has one row per commit, so the default sha is unique per row: the clustered
    # interval uses it as the unit of a clean row.
    row = {"at": at, "source": source, "reason": reason, "sha": sha or f"sha-{at}-{source}",
           "subject": "x", "label": label, "outcome": outcome, "final_label": final_label}
    if outcome is not None:
        row["outcome_basis"] = s.OUTCOME_BASIS
    return row


def test_rules_measure_the_deterministic_share_in_window(tmp_path):
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    rows = [_commit(NOW - 100, "system0", "path rule"),
            _commit(NOW - 90, "system0", "path rule"),
            _commit(NOW - 80, "system0", "subject rule"),
            _commit(NOW - 70, "system1", "decided"),
            _commit(NOW - 60, "system1", "decided"),
            _commit(NOW - 50, "system1", "decided"),
            _commit(NOW - 40, "escalate", "confidence below threshold"),
            _commit(NOW - 30, "escalate", "model chose the escape option"),
            _commit(NOW - 2 * 86400, "system0", "path rule"),
            _commit(NOW - 20, "unknown-source")]
    _commit_rows(tmp_path, rows)
    numbers = s.measure(tmp_path, now=NOW)["rules"]
    assert numbers == {"ledger": "ok", "system0": 3, "path_rule": 2, "subject_rule": 1,
                       "system1": 3, "escalate": 2, "rule_share": 0.375, "outcomes": {},
                       "outcome_bases": {},
                       "rung_strata": {"rows": 0, "z": None, "clusters": None},
                       "offer_strata": {"rows": 0, "z": None},
                       "outcome_fixes": 0, "outcome_fix": None,
                       "malformed": 1}


def test_rung_strata_pool_the_two_rungs_by_path_count(tmp_path):
    # One path: the rule is followed, the model is not. Three paths: both are followed.
    # Pooled raw rates would be model 1/2 against rule 1/2; within the path strata the
    # model only matches the rule where the rule was followed anyway, so z is negative.
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    _commit_rows(tmp_path, [
        dict(_commit(NOW - 100, "system0", "path rule", outcome="followed"), n_paths=1),
        dict(_commit(NOW - 90, "system1", "decided", outcome="clean"), n_paths=1),
        dict(_commit(NOW - 80, "system0", "path rule", outcome="followed"), n_paths=3),
        dict(_commit(NOW - 70, "system1", "decided", outcome="followed"), n_paths=3),
        # An escalation has no label of its own and is not one of the two rungs.
        dict(_commit(NOW - 60, "escalate", "confidence below threshold", outcome="followed"), n_paths=1),
        # A row without a path count is out of the strata, not counted as one path.
        _commit(NOW - 50, "system1", "decided", outcome="followed"),
    ])
    strata = s.measure(tmp_path, now=NOW)["rules"]["rung_strata"]
    assert strata == {"rows": 4, "z": -1.0,
                      "clusters": {"units": 4, "resamples": 820, "ci95": [-1.73, -1.0],
                                   "share_negative": 1.0}}


def test_rung_strata_separate_labels_at_the_same_path_count():
    # Two labels at one path count: `routine` rows were all followed, so that stratum has
    # no variance and drops out; `ordinary` rows were followed only when the rule decided
    # them. Kept apart the model's `ordinary` rows are followed less than the rule's
    # (z -1.73). Pooled into one path-count stratum the all-followed `routine` rows dilute
    # the same deficit to -1.53. The label is part of the stratum because the two rungs do
    # not take the same mix of work.
    groups = {(1, "routine"): {"rows": 4, "system1": 2, "system1_followed": 2, "followed": 4},
              (1, "ordinary"): {"rows": 4, "system1": 2, "system1_followed": 0, "followed": 2}}
    assert s._rung_strata(groups) == {"rows": 8, "z": -1.73, "clusters": None}
    assert s._rung_strata({1: {"rows": 8, "system1": 4, "system1_followed": 2, "followed": 6}}) == {
        "rows": 8, "z": -1.53, "clusters": None}


def test_rung_strata_are_none_without_a_stratum_of_both_rungs():
    assert s._rung_strata({1: {"rows": 3, "system1": 3, "system1_followed": 1, "followed": 1}}) == {
        "rows": 3, "z": None, "clusters": None}


def test_clustered_interval_widens_when_one_fix_follows_many_rows():
    # One later fix followed eight rule rows and no model row was followed. Pooled over the
    # sixteen rows the gap is z -3.87 either way, but as independent rows the resampled
    # interval collapses to that point while, with the fix as one unit, it widens to -6.00
    # .. -3.87: the eight rows are one observation, so the pooled z overstates it.
    groups = {(1, "ordinary"): {"rows": 16, "system1": 8, "system1_followed": 0, "followed": 8}}
    clustered = [("fix1", (1, "ordinary"), False, True)] * 8 + [
        (f"m{i}", (1, "ordinary"), True, False) for i in range(8)]
    assert s._rung_strata(groups, clustered)["clusters"] == {
        "units": 9, "resamples": 1338, "ci95": [-6.0, -3.87], "share_negative": 1.0}
    independent = [(f"f{i}", (1, "ordinary"), False, True) for i in range(8)] + [
        (f"m{i}", (1, "ordinary"), True, False) for i in range(8)]
    assert s._rung_strata(groups, independent)["clusters"] == {
        "units": 16, "resamples": 2000, "ci95": [-3.87, -3.87], "share_negative": 1.0}


def test_offer_strata_flip_the_raw_rate_when_path_count_explains_it():
    # Raw: reliable offers followed 9 of 11 (0.82), other offers 22 of 26 (0.85), so the
    # reliable label looks no better. Within path count it is: at one path five of five
    # reliable rows were followed against 22 of 24 others, and at eight paths four of
    # six against none of the two others. The strata, not the raw rate, are the
    # comparison the helper exists to make.
    strata = {1: {"rows": 29, "reliable": 5, "reliable_followed": 5, "followed": 27},
              8: {"rows": 8, "reliable": 6, "reliable_followed": 4, "followed": 4}}
    assert s._offer_strata(strata) == {"rows": 37, "z": 1.6}


def test_offer_strata_are_none_when_unmeasured_or_unmixed():
    # No scored row is unmeasured, not zero.
    assert s._offer_strata({}) == {"rows": 0, "z": None}
    # Every row offered the reliable labels: no comparison, so no z.
    assert s._offer_strata({1: {"rows": 3, "reliable": 3, "reliable_followed": 1, "followed": 1}}) == {
        "rows": 3, "z": None}


def test_rules_group_aged_outcomes_by_source_and_label(tmp_path):
    # The fix-or-revert outcome is filled only after its 72 h window, so a row older than
    # the 24 h window still carries the only outcome evidence there is.
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    _commit_rows(tmp_path, [
        _commit(NOW - 100, "system1", "decided", label="dispatch-path", outcome="followed"),
        _commit(NOW - 90, "system1", "decided", label="dispatch-path", outcome="clean"),
        # The same label from the other rung: a separate group, never pooled.
        _commit(NOW - 85, "system0", "path rule", label="dispatch-path", outcome="clean"),
        _commit(NOW - 80, "system0", "path rule", label="routine", outcome="clean"),
        _commit(NOW - 70, "escalate", "confidence below threshold", outcome="clean"),
        # An escalation carries no label of its own: its group is the label a mind settled it with.
        _commit(NOW - 65, "escalate", "confidence below threshold", outcome="followed",
                final_label="dispatch-path"),
        # 4 days old: outside the count window, still scored.
        _commit(NOW - 4 * 86400, "system1", "decided", label="ordinary", outcome="followed"),
        # Unscored rows stay out of every group; they are unknown, not clean.
        _commit(NOW - 60, "system1", "decided", label="ordinary"),
    ])
    rules = s.measure(tmp_path, now=NOW)["rules"]
    # Three system1 rows in the window: the unscored one still counts, it just has no group.
    assert rules["system1"] == 3 and rules["system0"] == 2 and rules["escalate"] == 2
    assert rules["outcomes"] == {
        "system1:dispatch-path": {"rows": 2, "followed": 1},
        "system0:dispatch-path": {"rows": 1, "followed": 0},
        "system0:routine": {"rows": 1, "followed": 0},
        "escalate:unsettled": {"rows": 1, "followed": 0},
        "escalate:dispatch-path": {"rows": 1, "followed": 1},
        "system1:ordinary": {"rows": 1, "followed": 1},
    }


def test_rules_exclude_unrecognized_outcome_bases_but_report_them(tmp_path):
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    recognized = _commit(NOW - 100, "system1", "decided", label="ordinary", outcome="followed")
    other = _commit(NOW - 90, "system1", "decided", label="ordinary", outcome="clean")
    other["outcome_basis"] = "hunk-overlap"
    missing = _commit(NOW - 80, "system0", "path rule", label="routine", outcome="followed")
    del missing["outcome_basis"]
    _commit_rows(tmp_path, [recognized, other, missing])

    rules = s.measure(tmp_path, now=NOW)["rules"]
    assert rules["outcomes"] == {"system1:ordinary": {"rows": 1, "followed": 1}}
    assert rules["outcome_bases"] == {
        "fix-or-revert-on-same-paths-within-72h": 1,
        "hunk-overlap": 1,
        "missing-or-invalid": 1,
    }


def test_missing_commit_ledger_is_unknown_block_without_unknowning_the_duty(tmp_path):
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    code, line = s.duty(tmp_path, now=NOW)
    rules = json.loads(line.removeprefix("GREEN: "))["rules"]
    assert code == s.GREEN
    assert rules == {"ledger": "missing", "system0": None, "path_rule": None,
                     "subject_rule": None, "system1": None, "escalate": None,
                     "rule_share": None, "outcomes": None, "outcome_bases": None,
                     "rung_strata": None, "offer_strata": None, "outcome_fixes": None,
                     "outcome_fix": None, "malformed": None}


def test_empty_commit_ledger_claims_no_share(tmp_path):
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    _commit_rows(tmp_path, [])
    rules = s.measure(tmp_path, now=NOW)["rules"]
    assert rules["ledger"] == "ok" and rules["system0"] == 0
    assert rules["rule_share"] is None and rules["malformed"] == 0


def test_followed_rows_name_the_later_fix_that_followed_them(tmp_path):
    # One later fix can follow many earlier commits, so the report names it and counts
    # the distinct fixes: 6 followed rows from one fix is one incident, not six samples.
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    rows = []
    for i, source in enumerate(("system0", "system0", "system1", "system0")):
        row = dict(_commit(NOW - 100 - i, source, "path rule" if source == "system0" else "decided",
                           outcome="followed" if i < 3 else "clean"), n_paths=1)
        if i < 2:
            row["outcome_fix"] = "f1"
        elif i == 2:
            row["outcome_fix"] = "f2"
        rows.append(row)
    # A followed row from a ledger written before the fix was stored is counted apart.
    rows.append(dict(_commit(NOW - 90, "system0", "path rule", outcome="followed"), n_paths=1))
    _commit_rows(tmp_path, rows)
    rules = s.measure(tmp_path, now=NOW)["rules"]
    assert rules["outcome_fixes"] == 2
    assert rules["outcome_fix"] == {"sha": "f1", "rows": 2, "unrecorded": 1}


@pytest.mark.parametrize("at", [True, "Infinity", "nan", None, NOW + 100])
def test_rules_reject_bad_and_future_timestamps(tmp_path, at):
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    _commit_rows(tmp_path, [_commit(at, "system0", "path rule")])
    rules = s.measure(tmp_path, now=NOW)["rules"]
    assert rules["system0"] == 0
    if isinstance(at, bool) or at is None:
        assert rules["malformed"] == 1
    else:
        assert rules["malformed"] == 0


def test_rules_count_a_torn_commit_line_as_malformed(tmp_path):
    # read_json_lines drops a line that is not JSON, so a torn row never reached the
    # _rules checks and malformed stayed at 0: the docstring promises torn rows are
    # counted (review of 059ad4d3, 2026-12-10).
    _write_rows(tmp_path, _wake("a", NOW - 10, "inbox", False, "changed"))
    _budget(tmp_path)
    _commit_rows(tmp_path, [_commit(NOW - 100, "system0", "path rule")])
    path = tmp_path / "decision-log" / "commit-risk.jsonl"
    path.write_text(path.read_text(encoding="utf-8") + '{"at": 1796', encoding="utf-8")
    rules = s.measure(tmp_path, now=NOW)["rules"]
    assert rules["system0"] == 1 and rules["malformed"] == 1


def _git_repo(tmp_path, commits):
    """A throwaway repo with one commit per ``(path, subject)``; returns the root and their SHAs."""
    import subprocess
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
    shas = []
    for path, subject in commits:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(subject + "\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", path], check=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=t",
                        "-c", "user.email=t@example.invalid", "commit", "-q", "-m", subject], check=True)
        shas.append(subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                   capture_output=True, text=True, check=True).stdout.strip())
    return root, shas


def _repo_change_wake(key, sha, result, *, reading=True):
    start = {"kind": "start", "key": key, "role": "x", "ts": NOW - 100,
             "trigger": "signal:repo-change-system1", "reasons": ["signal:repo-change-system1"],
             "same_dossier_as_last": False}
    if reading:
        start["signal_readings"] = {"readings": {"repo-change-system1": {
            "rev": 1, "value": sha[:12], "event": sha}}, "unsettled": []}
    else:
        start["signal_readings"] = {"readings": {}, "unsettled": ["repo-change-system1"]}
    end = {"kind": "end", "key": key, "role": "x", "ts": NOW - 90, "state": "yielded", "result": result}
    return [start, end]


def test_repo_change_classes_read_the_exact_recorded_commit(tmp_path):
    # The class comes from the SHA each start recorded, not from the newest commit at wake time:
    # two wakes that overlap and see different commits are each attributed to their own.
    repo, (code_sha, docs_sha) = _git_repo(tmp_path, [
        ("src/mishe_tauftauf/x.py", "code"), ("docs/page.md", "docs")])
    rows = (_repo_change_wake("code-1", code_sha, "changed")
            + _repo_change_wake("code-2", code_sha, "verified")
            + _repo_change_wake("docs-1", docs_sha, "verified"))
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    classes = s.measure(tmp_path, now=NOW, repo=repo)["repo_change_classes"]
    assert classes["code"] == {"ended": 2, "settled": 2, "changed": 1, "changed_rate": 0.5}
    assert classes["docs"] == {"ended": 1, "settled": 1, "changed": 0, "changed_rate": 0.0}
    assert classes["unattributed"]["ended"] == 0


def test_repo_change_classes_count_missing_readings_and_commits_as_unattributed(tmp_path):
    # An unsettled reading, a SHA the repo does not have and a start written before the field
    # existed are all UNKNOWN attribution: they are counted with their result, never guessed.
    repo, (code_sha,) = _git_repo(tmp_path, [("src/mishe_tauftauf/x.py", "code")])
    old = _repo_change_wake("old-row", code_sha, "blocked")
    del old[0]["signal_readings"]  # a start row from before the field existed
    rows = (_repo_change_wake("unsettled", code_sha, "changed", reading=False)
            + _repo_change_wake("absent-commit", "f" * 40, "verified") + old)
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    classes = s.measure(tmp_path, now=NOW, repo=repo)["repo_change_classes"]
    assert classes["unattributed"] == {"ended": 3, "settled": 3, "changed": 1, "changed_rate": 0.3333}
    assert classes["code"]["ended"] == 0


def test_repo_change_classes_need_one_commit_across_co_fired_signals(tmp_path):
    # A start can wake on two repo-change signals; one settled reading beside an unsettled one
    # (or two different commits) is not deterministic attribution, so it stays UNKNOWN.
    repo, (code_sha,) = _git_repo(tmp_path, [("src/mishe_tauftauf/x.py", "code")])
    same = _repo_change_wake("same", code_sha, "changed")
    same[0]["reasons"] = ["signal:repo-change-system1", "signal:repo-change-pub"]
    same[0]["signal_readings"]["readings"]["repo-change-pub"] = {
        "rev": 1, "value": code_sha[:12], "event": code_sha}
    half = _repo_change_wake("half", code_sha, "changed")
    half[0]["reasons"] = ["signal:repo-change-system1", "signal:repo-change-pub"]
    half[0]["signal_readings"]["unsettled"] = ["repo-change-pub"]
    split = _repo_change_wake("split", code_sha, "verified")
    split[0]["reasons"] = ["signal:repo-change-system1", "signal:repo-change-pub"]
    split[0]["signal_readings"]["readings"]["repo-change-pub"] = {
        "rev": 1, "value": "e" * 12, "event": "e" * 40}
    _write_rows(tmp_path, same + half + split)
    _budget(tmp_path)
    classes = s.measure(tmp_path, now=NOW, repo=repo)["repo_change_classes"]
    assert classes["code"] == {"ended": 1, "settled": 1, "changed": 1, "changed_rate": 1.0}
    assert classes["unattributed"]["ended"] == 2


def test_repo_change_classes_without_a_repo_stay_unattributed(tmp_path):
    repo, (code_sha,) = _git_repo(tmp_path, [("src/mishe_tauftauf/x.py", "code")])
    _write_rows(tmp_path, _repo_change_wake("code-1", code_sha, "changed"))
    _budget(tmp_path)
    classes = s.measure(tmp_path, now=NOW)["repo_change_classes"]
    assert classes["unattributed"]["ended"] == 1 and classes["code"]["ended"] == 0



def test_repo_change_classes_split_by_role_beside_the_pool(tmp_path):
    # The pool mixes every repo-change reader, so a role whose wakes read one way is hidden by
    # peers reading another: the by_role block must keep them apart, and count only settled ends.
    repo, (code_sha,) = _git_repo(tmp_path, [("src/mishe_tauftauf/x.py", "code")])
    rows = []
    for i, (role, result) in enumerate((("system1", "verified"), ("system1", "changed"),
                                       ("docs", "changed"), ("docs", "changed"))):
        wake = _repo_change_wake(f"w{i}", code_sha, result)
        wake[0]["role"] = wake[1]["role"] = role
        rows += wake
    unsettled = _repo_change_wake("unsettled", code_sha, "changed")
    unsettled[1]["state"] = "failed"
    rows += unsettled
    _write_rows(tmp_path, rows)
    _budget(tmp_path)
    classes = s.measure(tmp_path, now=NOW, repo=repo)["repo_change_classes"]
    assert classes["code"]["settled"] == 4 and classes["code"]["changed"] == 3
    assert classes["by_role"]["system1"]["code"] == {
        "settled": 2, "changed": 1, "changed_rate": 0.5}
    assert classes["by_role"]["docs"]["code"] == {
        "settled": 2, "changed": 2, "changed_rate": 1.0}

def test_path_class_separates_code_from_detector_and_docs_only():
    assert s._path_class(["src/mishe_tauftauf/x.py"]) == "code"
    assert s._path_class(["checks/pub-index-refresh.py", "tests/test_pub_index_refresh.py"]) == "docs"
    assert s._path_class(["docs/page.md"]) == "docs"
    assert s._path_class(["rust/mishe-records/src/lib.rs"]) == "other"
    assert s._path_class([]) is None and s._path_class(None) is None
    assert s._path_class(["src/x.py", "", None]) is None


def test_trigger_trend_splits_lifetime_rate_into_day_week_and_older(tmp_path):
    rows = []
    rows += _wake("day-1", NOW - 3600, "signal:repo", False, "changed")
    rows += _wake("day-2", NOW - 7200, "signal:repo", False, "verified")
    rows += _wake("week-1", NOW - 3 * 86400, "signal:repo", False, "verified")
    rows += _wake("week-2", NOW - 4 * 86400, "signal:repo", False, "verified")
    rows += _wake("old-1", NOW - 30 * 86400, "signal:repo", False, "changed")
    rows += _wake("old-2", NOW - 31 * 86400, "signal:repo", False, "verified")
    _write_rows(tmp_path, rows)
    _budget(tmp_path)

    out = s.measure(tmp_path, now=NOW)

    # The windowed rate sees only the day band; the trend shows all three populations.
    assert out["changed_by_trigger"]["signal"]["changed_rate"] == 0.5
    assert out["trigger_trend"]["signal"] == {
        "day": {"ended": 2, "settled": 2, "changed": 1, "changed_rate": 0.5},
        "week": {"ended": 2, "settled": 2, "changed": 0, "changed_rate": 0.0},
        "older": {"ended": 2, "settled": 2, "changed": 1, "changed_rate": 0.5},
    }


def test_trigger_trend_rate_divides_by_settled_not_ended(tmp_path):
    rows = _wake("settled", NOW - 3600, "signal:repo", False, "changed")
    rows += [
        {"kind": "start", "key": "failed", "role": "x", "ts": NOW - 7200, "trigger": "signal:repo"},
        {"kind": "end", "key": "failed", "role": "x", "ts": NOW - 7195, "state": "failed", "result": None},
    ]
    _write_rows(tmp_path, rows)
    _budget(tmp_path)

    day = s.measure(tmp_path, now=NOW)["trigger_trend"]["signal"]["day"]

    # A failed end could not have done work: it stays in `ended`, not in the rate's denominator.
    assert day == {"ended": 2, "settled": 1, "changed": 1, "changed_rate": 1.0}


def test_trigger_trend_bands_from_now_so_a_stale_ledger_is_not_recent(tmp_path):
    _write_rows(tmp_path, _wake("old", NOW - 10 * 86400, "signal:repo", False, "changed"))
    _budget(tmp_path)

    trend = s.measure(tmp_path, now=NOW)["trigger_trend"]["signal"]

    assert "day" not in trend and "week" not in trend
    assert trend["older"] == {"ended": 1, "settled": 1, "changed": 1, "changed_rate": 1.0}

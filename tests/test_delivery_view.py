"""tools/delivery_view.py: the checked-to-live report keeps missing evidence explicit.

The report reads the promote path's own records, so the tests build synthetic ones: a delivered
promotion with every timestamp, a rolled-back one (which must name its failure and show only a
duration the record actually carries), and one whose timestamps are missing (UNKNOWN, never a zero).
"""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("delivery_view", REPO / "tools" / "delivery_view.py")
view = importlib.util.module_from_spec(spec)
spec.loader.exec_module(view)


def record(**over):
    base = {
        "id": "release-1",
        "created_at": 1000.0, "check": {"at": 2000.0, "code": 0},
        "waiting_since": 2010.0, "activation_started_at": 2600.0, "delivered_at": 2700.0,
        "reviewed_at": 2730.0, "phase": "delivered", "sha": "b" * 40, "previous": "a" * 40,
    }
    base.update(over)
    return base


def home_with(tmp_path, records):
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    for i, rec in enumerate(records):
        (releases / f"{i}.json").write_text(json.dumps(rec), encoding="utf-8")
    return tmp_path


def test_stages_measures_each_stage_separately():
    s = view.stages(record())
    assert s == {"check_s": 1000.0, "wake_wait_s": 590.0, "drain_observe_s": 100.0,
                 "review_s": 30.0, "checked_to_live_s": 1700.0}


def test_stages_is_none_where_the_record_does_not_permit_the_measure():
    s = view.stages(record(waiting_since=None, activation_started_at=None, reviewed_at=None))
    assert s["check_s"] == 1000.0
    assert s["wake_wait_s"] is None and s["drain_observe_s"] is None
    assert s["review_s"] is None
    assert s["checked_to_live_s"] == 1700.0


def test_a_declared_non_promotion_record_is_skipped_not_unreadable(tmp_path):
    """A reviewer's finding lives in work/releases with recorded_at and no created_at.

    Counting it unreadable made the wrong-pin failure line read UNKNOWN (2026-12-11);
    pin-delivery already skips a non-promotion ``kind``, so the view follows the same
    declaration. A promotion record with no creation time stays unreadable.
    """
    home = home_with(tmp_path, [record()])
    releases = home / "work" / "releases"
    (releases / "observation.json").write_text(json.dumps(
        {"kind": "review-observation", "reviewer_role": "docs", "recorded_at": 900.0}), encoding="utf-8")
    records, unreadable = view.load_records(home)
    assert len(records) == 1 and unreadable == 0
    (releases / "torn-promotion.json").write_text(json.dumps({"kind": "promotion", "sha": "a" * 40}),
                                                 encoding="utf-8")
    records, unreadable = view.load_records(home)
    assert len(records) == 1 and unreadable == 1


def test_review_result_time_uses_only_a_merged_result_after_delivery(tmp_path):
    row = record(delivered_at=2700.0, reviewed_at=None)
    results = tmp_path / "work" / "reviews"
    results.mkdir(parents=True)
    path = results / "release-1.result.json"
    path.write_text(json.dumps({"id": "release-1", "merged": True,
                               "result": {"review_error": "reviewer unavailable"}}))
    os.utime(path, (2730.0, 2730.0))
    assert view.review_result_spans(tmp_path, [row]) == [(30.0, "error")]

    path.write_text(json.dumps({"id": "release-1", "merged": False,
                                "result": {"review": {"clear": True}}}))
    os.utime(path, (2740.0, 2740.0))
    assert view.review_result_spans(tmp_path, [row]) == []

    path.write_text(json.dumps({"id": "release-1", "merged": True,
                                "result": {"review": {"clear": True}}}))
    os.utime(path, (2690.0, 2690.0))
    assert view.review_result_spans(tmp_path, [row]) == []


def test_merged_error_result_counts_as_paired_without_the_record_error_key(tmp_path):
    """The merge keeps an unavailable reviewer in the result file, not always the record.

    A merged error is written to work/reviews, and the record gets ``review_error``
    only on the merge path that reaches it; re-running an inconclusive review
    archives the failed attempt and the record keeps no error key (8 delivered
    rows on 2026-12-10). The report pairs on the merged result file itself, so a
    failure that did happen never reads as a confident UNKNOWN.
    """
    row = record(delivered_at=2700.0, reviewed_at=None)
    results = tmp_path / "work" / "reviews"
    results.mkdir(parents=True)
    path = results / "release-1.result.json"
    path.write_text(json.dumps({"id": "release-1", "merged": True,
                               "result": {"review_error": "reviewer unavailable"}}))
    os.utime(path, (2730.0, 2730.0))
    assert view.review_result_spans(tmp_path, [row]) == [(30.0, "error")]


def test_missing_timestamps_never_become_zeros_in_the_summary():
    rows = [record(), record(waiting_since=None)]
    out = view.summarize(rows)
    assert out["wake_wait_s"]["n"] == 1
    assert out["review_s"]["n"] == 2


def test_delivery_busy_refusals_are_accounted_not_silently_dropped(tmp_path):
    home = home_with(tmp_path, [
        record(phase="delivered", created_at=1000.0),
        record(phase="delivery-busy", created_at=2000.0, sha="c" * 40,
               failure="delivery admission is owned by another request"),
    ])
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    assert "promotions in window: 2 delivered 1 rolled-back/UNKNOWN 0 delivery-busy 1" in text
    assert "no-effect delivery-busy refusal (newest): cccccccc" in text


def test_p90_is_nearest_rank_not_interpolated():
    rows = [record(waiting_since=2000.0 + i, activation_started_at=2000.0 + i + 10)
            for i in range(10)]
    out = view.summarize(rows)
    assert out["wake_wait_s"]["max"] == 10.0
    assert out["wake_wait_s"]["p90"] == 10.0
    assert out["wake_wait_s"]["mean"] == 10.0


def test_fence_modes_split_quiet_polled_and_hold_waits(monkeypatch, tmp_path):
    # held_delivery_lock retries on a 1 s sleep, so a first-try gap crosses the two record
    # saves in ~20 ms, never exactly zero. A fence at patience_s=600 means the hold was written.
    quick = [record(waiting_since=t, activation_started_at=t + d)
             for t, d in ((2010.0, 0.02), (2020.0, 0.05))]
    polled = record(waiting_since=2030.0, activation_started_at=2050.0)   # 20 s
    held = record(waiting_since=2060.0, activation_started_at=2660.0)    # 600 s
    unmeasured = record(waiting_since=None, activation_started_at=None)
    home = home_with(tmp_path, quick + [polled, held, unmeasured])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)
    # The unmeasured run is absent, never a zero-second fence, so it stays out of the count.
    assert "fence modes: 2/4 quiet gaps (<1s), 1 polled (gap inside quiet poll mean 0m20s)," in text
    assert "1 hold-waits (hold written mean 10m00s max 10m00s)" in text
    assert "release the shared dispatch lock" in text


def test_fence_modes_boundary_at_patience():
    modes = view.fence_modes([
        record(waiting_since=2000.0, activation_started_at=2599.0),  # just under 600 s
        record(waiting_since=3000.0, activation_started_at=3600.0),  # exactly 600 s
    ])
    assert modes == {"quiet": [], "polled": [599.0], "hold": [600.0]}


def test_fence_modes_use_each_records_patience_not_one_constant():
    modes = view.fence_modes([
        record(quiet_poll_s=120, waiting_since=2000.0, activation_started_at=2119.0),
        record(quiet_poll_s=120, waiting_since=3000.0, activation_started_at=3120.0),
        record(waiting_since=4000.0, activation_started_at=4590.0),  # legacy 600 s patience
    ])
    assert modes == {"quiet": [], "polled": [119.0, 590.0], "hold": [120.0]}


def test_fence_modes_treat_a_skipped_poll_as_a_hold_wait():
    # 2026-12-12: at >=3 holders the poll is skipped, so a 60 s drain is a
    # hold-wait, not a polled gap; a sub-second fence still reads quiet.
    skipped = {"lock_wait": {"quiet_poll_skipped": True, "quiet_poll_skip_holders": 5}}
    modes = view.fence_modes([
        record(quiet_poll_s=120, waiting_since=2000.0, activation_started_at=2060.0, **skipped),
        record(quiet_poll_s=120, waiting_since=3000.0, activation_started_at=3120.0),
    ])
    assert modes == {"quiet": [], "polled": [], "hold": [60.0, 120.0]}
    assert view.effective_patience_s(record(quiet_poll_s=120, **skipped)) == 0.0
    assert view.effective_patience_s(record(quiet_poll_s=120)) == 120.0


def test_legacy_unknown_recovery_keeps_its_reason_and_stage_unknown(monkeypatch, tmp_path):
    rolled = record(phase="UNKNOWN", delivered_at=None, reviewed_at=None,
                    failure="functional probe failed: old consumer invocations remain",
                    activation_started_at=2600.0)
    home = home_with(tmp_path, [record(), rolled])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))  # no waiting commits: unknown pin range
    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)
    assert "old consumer invocations remain" in text
    assert "UNKNOWN (recovery stage unrecorded)" in text
    assert "rollback duration UNKNOWN" in text
    assert "drain + functional observation" in text          # the delivered run still reports its stages
    assert "UNKNOWN: no pin" not in text                      # the pin itself resolved


def test_a_rolled_back_run_shows_only_the_recorded_duration(monkeypatch, tmp_path):
    rolled = record(phase="rolled-back", delivered_at=None, reviewed_at=None,
                    failure="functional probe failed: old consumer invocations remain",
                    activation_started_at=2600.0, rollback_at=2700.0, rollback_completed_at=2790.0)
    home = home_with(tmp_path, [record(), rolled])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)
    assert f"rolled back {'b' * 8}" in text
    assert "rollback 1m30s (completed)" in text
    assert "completed rollback time mean 1m30s max 1m30s  (n=1)" in text
    assert "not recorded" not in text


def test_a_failed_rollback_probe_never_claims_the_pin_was_restored(monkeypatch, tmp_path):
    rolled = record(phase="UNKNOWN", delivered_at=None, reviewed_at=None,
                    failure="pin observation failed", activation_started_at=2600.0,
                    rollback_at=2700.0, rollback_failed_at=2760.0, rollback_probe={"code": 1})
    home = home_with(tmp_path, [record(), rolled])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)
    assert "UNKNOWN (rollback probe failed)" in text
    assert "rollback 1m00s (probe failed)" in text
    assert "failed-probe rollback time mean 1m00s max 1m00s  (n=1)" in text
    assert "completed rollback time" not in text


def test_wrong_pin_failures_counts_one_cause_across_both_phases():
    cause = ("functional probe failed: pin observation failed: active or queued consumer has wrong pin: "
             "mishe-next-due-x.service")
    rows = [record(phase="rolled-back", failure=cause, rollback_probe={"code": 0}),
            record(phase="UNKNOWN", failure=cause, rollback_probe={"code": 1}),
            record(phase="rolled-back", failure="functional probe failed: another cause")]
    assert view.wrong_pin_failures(rows) == {"total": 2, "rolled-back": 1, "unknown-phase": 1}


def test_wrong_pin_failures_is_unknown_without_recovery_records():
    assert view.wrong_pin_failures([]) is None


def test_report_counts_wrong_pin_failures_by_cause_not_probe_outcome(tmp_path):
    cause = ("functional probe failed: pin observation failed: active or queued consumer has wrong pin: "
             "mishe-next-due-x.service")
    rolled = record(phase="rolled-back", delivered_at=None, reviewed_at=None, sha="c" * 40,
                    failure=cause, rollback_at=2700.0, rollback_completed_at=2760.0,
                    rollback_probe={"code": 0})
    probe_failed = record(phase="UNKNOWN", delivered_at=None, reviewed_at=None, sha="d" * 40,
                          failure=cause, rollback_at=2800.0, rollback_failed_at=2860.0,
                          rollback_probe={"code": 1})
    home = home_with(tmp_path, [record(), rolled, probe_failed])
    text = view.render(home, Path("/nope"), 24 * 3600.0, 5000.0)
    assert "rolled-back/UNKNOWN 2" in text
    assert "wrong-pin consumer failures in window: 2 (rolled back 1, UNKNOWN phase 1)" in text


def request(home, state="failed", sha="b" * 40, previous="a" * 40, error="",
            role="field-review", created_at=1000.0):
    path = home / "work" / "delivery-requests"
    path.mkdir(parents=True, exist_ok=True)
    row = {"id": f"req-{sha[:8]}-{state}", "state": state, "role": role, "created_at": created_at,
           "error": error, "spec": {"sha": sha, "previous": previous}}
    (path / f"{row['id']}.json").write_text(json.dumps(row), encoding="utf-8")
    return row


def test_owed_requests_separates_backlog_from_already_live_and_queued(tmp_path):
    # Two SHAs reachable from the fake repo, one not: git is stubbed to answer ancestry.
    home = home_with(tmp_path, [record()])
    live = request(home, sha="c" * 40)
    owed = request(home, sha="d" * 40)
    queued = request(home, state="queued", sha="e" * 40, previous="pin")
    superseded = request(home, state="queued", sha="a" * 40, previous="b" * 40)
    queued_live = request(home, state="queued", sha="c" * 40, previous="b" * 40)
    delivered = request(home, state="delivered", sha="f" * 40)
    reachable = {live["spec"]["sha"]}
    monkeypatch_git = view.git
    view.git = lambda repo, *args: (0, "") if args[-2] in reachable else (1, "")
    try:
        rows, unreadable = view.load_requests(home)
        out = view.owed_requests(rows, tmp_path, "pin")
        # Keep the actual reader-facing disposition explicit: this request remains
        # queued on disk, but its target is already on the installed pin.
        runtime = home / "runtime"
        runtime.mkdir()
        (runtime / "current").symlink_to("releases/pin")
        text = view.render(home, tmp_path, 86400.0, 6000.0)
    finally:
        view.git = monkeypatch_git
    assert unreadable == 0
    assert [r["spec"]["sha"] for r in out["owed"]] == [owed["spec"]["sha"]]
    assert [r["spec"]["sha"] for r in out["queued"]] == [queued["spec"]["sha"]]
    assert [r["spec"]["sha"] for r in out["superseded"]] == [superseded["spec"]["sha"]]
    assert [r["spec"]["sha"] for r in out["live"]] == [queued_live["spec"]["sha"]]
    assert delivered["spec"]["sha"] not in json.dumps(out)
    assert ("delivery request queued over another pin but already live "
            "(target on the pin): cccccccc field-review since") in text


def test_owed_requests_is_unknown_when_ancestry_of_a_queued_row_fails(tmp_path):
    home = home_with(tmp_path, [record()])
    request(home, state="queued", sha="a" * 40, previous="b" * 40)
    rows, _ = view.load_requests(home)
    monkeypatch_git = view.git
    view.git = lambda repo, *args: (128, "fatal: not a git repository")
    try:
        assert view.owed_requests(rows, tmp_path, "pin") is None
    finally:
        view.git = monkeypatch_git


def test_owed_requests_is_unknown_without_a_pin(tmp_path):
    home = home_with(tmp_path, [record()])
    request(home, sha="d" * 40)
    rows, _ = view.load_requests(home)
    assert view.owed_requests(rows, tmp_path, None) is None


def test_a_torn_request_file_is_unreadable_not_absent(tmp_path):
    home = home_with(tmp_path, [record()])
    request(home, sha="d" * 40)
    (home / "work" / "delivery-requests" / "torn.json").write_text("{not json", encoding="utf-8")
    rows, unreadable = view.load_requests(home)
    assert len(rows) == 1 and unreadable == 1



def test_a_reconciled_request_is_not_owed_again(tmp_path):
    home = home_with(tmp_path, [record()])
    request(home, sha="d" * 40)
    reconciled = request(home, sha="e" * 40)
    path = home / "work" / "delivery-requests" / f"{reconciled['id']}.json"
    path.write_text(json.dumps(dict(reconciled, reconciliation={"by": "genome", "at": "2026-11-08T16:18Z"})),
                    encoding="utf-8")
    rows, _ = view.load_requests(home)
    view.git = lambda repo, *args: (1, "")
    out = view.owed_requests(rows, tmp_path, "pin")
    assert [r["spec"]["sha"] for r in out["owed"]] == ["d" * 40]


def test_owed_owner_line_groups_by_role_oldest_first_and_keeps_unknown_age_visible():
    backlog = [
        {"role": "health", "created_at": 1000.0},
        {"role": "health", "created_at": 500.0},
        {"role": "rust-plan", "created_at": 800.0},
        {"role": "genome"},
    ]
    line = view.owed_owner_line(backlog, now=2000.0)
    assert line == ("  owed by owner: health 2 (oldest 25m00s), rust-plan 1 (oldest 20m00s),"
                    " genome 1 (oldest UNKNOWN); 1 row(s) UNKNOWN age")
    assert view.owed_owner_line([], now=2000.0) is None


def test_rebind_spans_counts_distinct_targets_once_and_names_both_bounds():
    backlog = [{"spec": {"sha": "a" * 40}}, {"spec": {"sha": "a" * 40}},
               {"spec": {"sha": "b" * 40}}]
    answers = {f"pin..{'a' * 40}": "1", f"{'a' * 40}..pin": "550",
               f"pin..{'b' * 40}": "2365", f"{'b' * 40}..pin": "550"}
    saved = view.git
    view.git = lambda repo, *args: ((0, "base") if args[0] == "merge-base"
                                    else (0, answers.get(args[-1], "")))
    try:
        spans = view.rebind_spans(backlog, Path("/nope"), "pin")
    finally:
        view.git = saved
    assert spans == {"targets": 2, "unrelated": 0, "ahead_min": 1, "ahead_max": 2365,
                     "behind_min": 550, "behind_max": 550, "trivial": 1}
    assert view.rebind_span_line(spans) == (
        "  owed targets vs pin: 2 distinct, ahead 1-2365 commit(s), behind 550;"
        " 1 within one commit of the pin")


def test_rebind_spans_names_an_unrelated_target_apart_from_the_range():
    """A shallow or squashed tree has no merge-base: its whole history is not rebind work."""
    backlog = [{"spec": {"sha": "a" * 40}}, {"spec": {"sha": "b" * 40}}]
    saved = view.git

    def fake(repo, *args):
        if args[0] == "merge-base":
            return (0, "base") if args[2] == "a" * 40 else (1, "")
        return (0, {"pin.." + "a" * 40: "2", "a" * 40 + "..pin": "9"}.get(args[-1], "1006"))
    view.git = fake
    try:
        spans = view.rebind_spans(backlog, Path("/nope"), "pin")
    finally:
        view.git = saved
    assert spans == {"targets": 2, "unrelated": 1, "ahead_min": 2, "ahead_max": 2,
                     "behind_min": 9, "behind_max": 9, "trivial": 0}
    assert "1 unrelated to the pin (no merge-base, not a rebind)" in view.rebind_span_line(spans)


def test_rebind_spans_with_only_unrelated_targets_prints_no_phony_range():
    backlog = [{"spec": {"sha": "b" * 40}}]
    saved = view.git
    view.git = lambda repo, *args: (1, "") if args[0] == "merge-base" else (0, "1006")
    try:
        spans = view.rebind_spans(backlog, Path("/nope"), "pin")
    finally:
        view.git = saved
    assert spans == {"targets": 1, "unrelated": 1}
    assert view.rebind_span_line(spans) == (
        "  owed targets vs pin: 1 distinct; 1 unrelated to the pin (no merge-base, not a rebind)")


def test_rebind_spans_is_unknown_rather_than_partial():
    backlog = [{"spec": {"sha": "a" * 40}}, {"spec": {"sha": "b" * 40}}]
    saved = view.git
    view.git = lambda repo, *args: (0, "base") if args[0] == "merge-base" else (
        (0, "1") if args[-2] == "a" * 40 else (128, ""))
    try:
        assert view.rebind_spans(backlog, Path("/nope"), "pin") is None
    finally:
        view.git = saved
    assert view.rebind_spans(backlog, Path("/nope"), None) is None
    assert view.rebind_spans([], Path("/nope"), "pin") is None


def test_restore_error_reports_the_stage_before_the_rollback_probe(tmp_path):
    rolled = record(phase="UNKNOWN", delivered_at=None, reviewed_at=None,
                    failure="pin observation failed", rollback_at=2700.0,
                    rollback_failed_at=2760.0, rollback_error="unit configuration could not be restored")
    home = home_with(tmp_path, [rolled])
    text = view.render(home, REPO, 24 * 3600.0, 4000.0)
    assert "UNKNOWN (rollback restore failed)" in text
    assert "unit configuration could not be restored" in text
    assert "rollback 1m00s (restore failed)" in text
    assert "failed-probe rollback time" not in text


def test_report_says_how_many_owed_rows_it_cut(tmp_path):
    home = home_with(tmp_path, [record()])
    (home / "runtime").mkdir()
    os.symlink(home / "releases" / ("c" * 40), home / "runtime" / "current")
    for n in range(6):
        request(home, sha=f"{n:x}" * 40)
    saved = view.git
    view.git = lambda repo, *args: (1, "")
    try:
        text = view.render(home, tmp_path, 24 * 3600.0, 5000.0)
    finally:
        view.git = saved
    assert "delivery requests owed (failed, target not on the pin): 6" in text
    assert "+2 more owed (one row per request under SITE_HOME/work/delivery-requests)" in text


def test_failed_explicit_revert_is_distinct_from_automatic_rollback(tmp_path):
    reverted = record(phase="UNKNOWN", revert_started_at=3300.0,
                      revert_failed_at=3400.0, revert_probe={"code": 1})
    home = home_with(tmp_path, [reverted])
    text = view.render(home, REPO, 24 * 3600.0, 4000.0)
    assert f"UNKNOWN (explicit revert failed) {'b' * 8} after {view.fmt_ts(3300.0)}" in text
    assert "rollback probe failed" not in text
    assert "rollback duration" not in text


def test_invalid_rollback_timestamp_keeps_duration_unknown(tmp_path):
    rolled = record(phase="UNKNOWN", rollback_at=2700.0, rollback_failed_at="unreadable",
                    rollback_probe={"code": 1})
    home = home_with(tmp_path, [rolled])
    text = view.render(home, REPO, 24 * 3600.0, 4000.0)
    assert "UNKNOWN (rollback probe failed)" in text
    assert "rollback duration UNKNOWN" in text
    assert "failed-probe rollback time" not in text


def test_torn_activation_timestamps_report_unknown_not_a_crash(tmp_path):
    torn = record(phase="UNKNOWN", activation_started_at="unreadable", rollback_probe={"code": 1})
    infinite = record(phase="rolled-back", activation_started_at=float("inf"),
                      rollback_at=2700.0, rollback_completed_at=2790.0)
    home = home_with(tmp_path, [torn, infinite])
    text = view.render(home, REPO, 24 * 3600.0, 4000.0)
    assert text.count("after UNKNOWN") == 2
    assert "rollback 1m30s (completed)" in text      # the rolled-back run's duration still reports


def test_out_of_range_activation_timestamps_keep_recovery_evidence(tmp_path):
    out_of_range = [
        record(phase="rolled-back", activation_started_at=epoch,
               rollback_at=2700.0, rollback_completed_at=2790.0)
        for epoch in (1e17, 1e100)
    ]
    text = view.render(home_with(tmp_path, out_of_range), REPO, 24 * 3600.0, 4000.0)
    assert text.count("after UNKNOWN") == 2
    assert text.count("rollback 1m30s (completed)") == 2


def test_unreadable_records_report_unknown_not_a_series(tmp_path):
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / "torn.json").write_text("{not json", encoding="utf-8")
    text = view.render(tmp_path, Path("/nope"), 24 * 3600.0, 4000.0)
    assert "UNKNOWN: no readable promotion records" in text


@pytest.mark.parametrize("unreadable", ["{not json", "[]", "{}"])
def test_partial_promotion_records_make_the_wrong_pin_total_unknown(tmp_path, unreadable):
    unrelated = record(phase="UNKNOWN", failure="functional probe failed: another cause")
    home = home_with(tmp_path, [unrelated])
    torn = home / "work" / "releases" / "torn.json"
    torn.write_text(unreadable, encoding="utf-8")

    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)

    assert "wrong-pin consumer failures in window: UNKNOWN (unreadable promotion records: 1)" in text
    assert "wrong-pin consumer failures in window: 0" not in text
    assert torn.read_text(encoding="utf-8") == unreadable


def test_partial_promotion_records_keep_observed_wrong_pin_failures(tmp_path):
    wrong_pin = record(phase="rolled-back", failure="active or queued consumer has wrong pin: fixture.service")
    home = home_with(tmp_path, [wrong_pin])
    (home / "work" / "releases" / "torn.json").write_text("{", encoding="utf-8")

    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)

    assert "wrong-pin consumer failures in window: UNKNOWN" in text
    assert "observed wrong-pin consumer failures: 1 (rolled back 1, UNKNOWN phase 0)" in text


def test_oldest_waiting_commit_and_the_in_flight_run(monkeypatch, tmp_path):
    home = home_with(tmp_path, [record(phase="waiting-for-wakes", sha="d" * 40,
                                       created_at=3000.0, delivered_at=None, reviewed_at=None,
                                       activation_started_at=None, waiting_since=None)])
    (home / "runtime").mkdir()
    os.symlink(f"{home}/releases/{'c' * 40}", home / "runtime" / "current")

    def fake_git(repo, *args):
        assert args[0] == "log" and args[-1] == "cccccccccccccccccccccccccccccccccccccccc..HEAD", args
        return 0, "eeee0000000000000000000000000000000000001;3500;oldest waiting\n" \
                  "eeee0000000000000000000000000000000000002;3600;newest waiting\n"

    monkeypatch.setattr(view, "git", fake_git)
    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)
    assert "oldest checked fix still waiting: eeee0000" in text
    assert '"oldest waiting"' in text
    assert "aged 8m20s; 2 commit(s) on HEAD not on the pin" in text
    assert "in flight: dddddddd phase waiting-for-wakes" in text



def test_a_dead_unfinished_run_is_not_reported_as_in_flight(tmp_path):
    stale_s = view.LIVE_MAX_AGE_S + 1.0
    home = home_with(tmp_path, [record(phase="waiting-for-wakes", sha="d" * 40,
                                       created_at=4000.0 - stale_s, delivered_at=None,
                                       reviewed_at=None, activation_started_at=None,
                                       waiting_since=None)])
    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)
    assert "in flight: none" in text
    assert "abandoned: dddddddd phase waiting-for-wakes" in text
    assert "is not trusted as live" in text
    assert "activation is held until wakes end" not in text


def test_an_unfinished_run_at_the_live_bound_is_still_in_flight(tmp_path):
    at_bound = view.LIVE_MAX_AGE_S
    home = home_with(tmp_path, [record(phase="waiting-for-wakes", sha="d" * 40,
                                       created_at=4000.0 - at_bound, delivered_at=None,
                                       reviewed_at=None, activation_started_at=None,
                                       waiting_since=None)])
    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)
    assert "in flight: dddddddd phase waiting-for-wakes" in text
    assert "abandoned" not in text


def test_a_live_run_hides_stale_dead_ones_from_the_in_flight_line(tmp_path):
    home = home_with(tmp_path, [
        record(phase="waiting-for-wakes", sha="d" * 40, created_at=4000.0 - 4000.0,
               delivered_at=None, reviewed_at=None, activation_started_at=None, waiting_since=None),
        record(phase="activating", sha="e" * 40, created_at=3900.0,
               delivered_at=None, reviewed_at=None, activation_started_at=None),
    ])
    text = view.render(home, Path("/nope"), 24 * 3600.0, 4000.0)
    assert "in flight: eeeeeeee phase activating" in text
    assert "abandoned" not in text


def test_a_pin_superseded_activation_is_abandoned_not_in_flight(monkeypatch, tmp_path):
    home = home_with(tmp_path, [record(phase="activating", sha="d" * 40,
                                       created_at=3900.0, delivered_at=None, reviewed_at=None)])
    (home / "runtime").mkdir()
    os.symlink(f"{home}/releases/{'c' * 40}", home / "runtime" / "current")
    repo = tmp_path / "repo"
    repo.mkdir()

    def fake_git(repo_arg, *args, **kwargs):
        if args and args[0] == "merge-base":
            assert args[1:] == ("--is-ancestor", "d" * 40, "c" * 40)
            return 0, ""
        return 0, ""

    monkeypatch.setattr(view, "git", fake_git)
    text = view.render(home, repo, 86400.0, 4000.0)
    assert "in flight: none" in text
    assert "abandoned: dddddddd phase activating" in text
    assert "its commit is already on the pin" in text
    assert "activation is held until wakes end" not in text


def test_a_fresh_activation_ahead_of_the_pin_stays_in_flight(monkeypatch, tmp_path):
    home = home_with(tmp_path, [record(phase="activating", sha="d" * 40,
                                       created_at=3900.0, delivered_at=None, reviewed_at=None)])
    (home / "runtime").mkdir()
    os.symlink(f"{home}/releases/{'c' * 40}", home / "runtime" / "current")
    repo = tmp_path / "repo"
    repo.mkdir()

    def fake_git(repo_arg, *args, **kwargs):
        if args and args[0] == "merge-base":
            return 1, ""  # ahead of the pin, not carried by a later promotion
        return 0, ""

    monkeypatch.setattr(view, "git", fake_git)
    text = view.render(home, repo, 86400.0, 4000.0)
    assert "in flight: dddddddd phase activating" in text
    assert "abandoned" not in text


def test_commit_waits_use_each_commits_own_time(monkeypatch, tmp_path):
    delivered = [record(created_at=5000.0, sha="d" * 40, previous="c" * 40)]
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (0, "e" * 40 + ";4000;first\n" + "f" * 40 + ";4600;second\n"))
    assert sorted(view.commit_waits(delivered, Path("/nope"))) == [400.0, 1000.0]


def test_commit_waits_skip_records_without_a_previous_release(monkeypatch):
    monkeypatch.setattr(view, "git", lambda *a, **k: (0, ""))
    assert view.commit_waits([record(previous=None)], Path("/nope")) == []


def test_commit_wait_regimes_split_busy_and_idle(monkeypatch):
    older = record(created_at=3900.0, delivered_at=4500.0, sha="a" * 40, previous="9" * 40)
    delivered = [record(created_at=5000.0, delivered_at=5500.0, sha="d" * 40, previous="c" * 40)]
    monkeypatch.setattr(view, "git", lambda repo, *a, **k:
                        (0, "e" * 40 + ";4000;first\n" + "f" * 40 + ";4600;second\n"))
    regimes = view.commit_wait_regimes(delivered, [older] + delivered, Path("/nope"))
    assert regimes == {"busy": {"n": 1, "mean": 1000.0}, "retry": {"n": 0, "mean": None},
                       "idle": {"n": 1, "mean": 400.0}}


def test_commit_wait_regimes_counts_a_commit_crossing_failed_attempt_as_retry(monkeypatch):
    failed = record(created_at=4700.0, delivered_at=None, reviewed_at=None, phase="check-failed",
                    check={"at": 4800.0, "code": 1}, sha="b" * 40)
    delivered = [record(created_at=5000.0, delivered_at=5500.0, sha="d" * 40, previous="c" * 40)]
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (0, "e" * 40 + ";4000;first\n"))
    regimes = view.commit_wait_regimes(delivered, [failed] + delivered, Path("/nope"))
    assert regimes["retry"] == {"n": 1, "mean": 1000.0}
    assert regimes["busy"]["n"] == 0
    assert regimes["idle"]["n"] == 0


def test_commit_wait_regime_line_names_all_shares():
    regimes = {"busy": {"n": 126, "mean": 1386.0}, "retry": {"n": 5, "mean": 7200.0},
               "idle": {"n": 44, "mean": 558.0}}
    assert view.commit_wait_regime_line(regimes) == (
        "commit -> start split: busy queue 126/175 mean 23m06s"
        "  retry after failed attempt 5/175 mean 120m00s  idle cadence 44/175 mean 9m18s")


def test_report_marks_commit_wait_split_unknown_when_no_commits(tmp_path, monkeypatch):
    monkeypatch.setattr(view, "git", lambda *a, **k: (0, ""))
    text = view.render(home_with(tmp_path, [record()]), Path("/nope"), 86400.0, 6000.0)
    assert "commit -> start split: UNKNOWN" in text


def test_failed_run_check_end_counts_as_occupancy(monkeypatch):
    failed = record(created_at=3900.0, delivered_at=None, reviewed_at=None, phase="check-failed",
                    check={"at": 4700.0, "code": 1}, sha="a" * 40)
    delivered = [record(created_at=5000.0, delivered_at=5500.0, sha="d" * 40, previous="c" * 40)]
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (0, "e" * 40 + ";4000;first\n"))
    regimes = view.commit_wait_regimes(delivered, [failed] + delivered, Path("/nope"))
    assert regimes["busy"] == {"n": 1, "mean": 1000.0}
    assert regimes["idle"]["n"] == 0


def test_delivery_busy_refusal_does_not_count_as_path_occupancy():
    refused = record(created_at=3900.0, delivered_at=None, reviewed_at=None,
                     phase="delivery-busy", check={"at": 4700.0, "code": 0}, sha="a" * 40)
    assert view.in_flight_spans([refused]) == []


def test_promotion_gap_measures_finish_to_next_start():
    rows = [record(created_at=1000.0, delivered_at=1500.0),
            record(created_at=2000.0, delivered_at=2400.0)]
    assert view.promotion_gaps(rows) == [500.0]


def test_promotion_gap_ignores_torn_finish_and_keeps_start_order():
    rows = [record(created_at=3000.0, delivered_at=3100.0),
            record(created_at=1000.0, delivered_at=None),
            record(created_at=2000.0, delivered_at=2100.0)]
    assert view.promotion_gaps(rows) == [900.0]


def test_report_names_the_delivered_endpoints_even_with_an_intervening_failed_check(tmp_path):
    home = home_with(tmp_path, [
        record(),
        record(created_at=3500.0, phase="check-failed"),
        record(created_at=5000.0, delivered_at=5500.0),
    ])
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    gap = next(line.split() for line in text.splitlines() if "finish ->" in line)
    assert gap == ("delivered finish -> next delivered start "
                   "mean 38m20s p90 38m20s max 38m20s (n=1)").split()


def test_promotion_gap_is_unknown_without_a_pair(tmp_path):
    home = home_with(tmp_path, [record()])
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    assert "delivered finish -> next delivered start  UNKNOWN" in text


def test_recent_stages_shows_a_regime_shift_next_to_the_lagging_window_mean():
    old = [record(created_at=1000.0 + i * 100, check={"at": 1960.0 + i * 100}) for i in range(10)]
    new = [record(created_at=3000.0 + i * 100, check={"at": 3500.0 + i * 100}) for i in range(10)]
    line = view.recent_stages(old + new)
    assert "newest 10 delivered" in line
    assert "check 8m20s (window 12m10s)" in line


def test_recent_stages_names_the_current_fence_regime_inside_a_mixed_mean():
    old = [record(created_at=1000.0 + i * 100, check={"at": 1500.0 + i * 100},
                  waiting_since=1000.0 + i * 100,
                  activation_started_at=1600.0 + i * 100) for i in range(6)]
    new = [record(created_at=3000.0 + i * 100, quiet_poll_s=120,
                  check={"at": 3500.0 + i * 100},
                  waiting_since=3000.0 + i * 100,
                  activation_started_at=3300.0 + i * 100) for i in range(6)]
    line = view.recent_stages(old + new)
    assert "fence 7m00s (window" in line
    assert "; 120s regime 5m00s n=6" in line


def test_recent_stages_leaves_a_single_fence_regime_unlabelled():
    rows = [record(created_at=1000.0 + i * 100, quiet_poll_s=120) for i in range(3)]
    assert "regime" not in view.recent_stages(rows)


def test_recent_stages_never_turns_a_missing_stage_into_zero():
    line = view.recent_stages([record(check=None) for _ in range(3)])
    assert "check UNKNOWN" in line


def test_report_prints_recent_stages_beside_the_window_table(tmp_path):
    home = home_with(tmp_path, [record()])
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    assert "newest 1 delivered" in text
    assert "check 16m40s (window 16m40s)" in text


def test_hold_wait_overlap_is_measured_from_the_routing_ledger(tmp_path, monkeypatch):
    held = record(waiting_since=2010.0, activation_started_at=2610.0)
    home = home_with(tmp_path, [held])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    (tmp_path / "engine").mkdir()
    stamps = []
    for event, at in (("select", 2000.0), ("outcome", 2610.0)):
        stamps.append(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
                                  "event": event, "wake": "w1"}))
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text("\n".join(stamps) + "\n", encoding="utf-8")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 86400.0, 4000.0)
    assert "hold-wait/wake overlap: 1 hold-waits, mean 100.0% of each fence" in text


def test_poll_wake_starts_counts_wake_starts_inside_the_poll_only():
    # fence [2010, 3010): poll [2010, 2610), hold [2610, 3010). 2000 predates the fence.
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    out = view.poll_wake_starts([held], [2000.0, 2100.0, 2609.0, 2610.0, 2800.0])
    assert out == {"holds": 1, "poll_mean": 2.0, "poll_max": 2,
                   "after_mean": 2.0, "with_poll_start": 1}


def test_poll_wake_starts_is_unknown_without_a_hold_wait():
    quick = record(waiting_since=2010.0, activation_started_at=2400.0)  # 390 s < patience
    assert view.poll_wake_starts([quick], [2100.0]) is None


def test_poll_wake_starts_uses_each_records_patience_window():
    # New-era fence [2010, 2210): quiet poll [2010, 2130), hold [2130, 2210).
    held = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2210.0)
    out = view.poll_wake_starts([held], [2000.0, 2100.0, 2129.0, 2130.0, 2200.0])
    assert out == {"holds": 1, "poll_mean": 2.0, "poll_max": 2,
                   "after_mean": 2.0, "with_poll_start": 1}


def test_report_prints_poll_starts_beside_the_hold_overlap(tmp_path, monkeypatch):
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    home = home_with(tmp_path, [held])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    (tmp_path / "engine").mkdir()
    stamps = []
    for wake, at in (("w1", 2100.0), ("w2", 2800.0)):
        for event in ("select", "outcome"):
            stamps.append(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
                                      "event": event, "wake": wake}))
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text("\n".join(stamps) + "\n", encoding="utf-8")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 86400.0, 4000.0)
    assert ("wake starts in the quiet poll (600s): mean 1.00/hold-wait (max 1),"
            " 1/1 fences had >=1; after hold 1.00") in text


def test_poll_wake_starts_restricts_to_evidenced_windows():
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    # A fence the ledger does not cover must not fold its zero starts into the mean.
    out = view.poll_wake_starts([held], [2100.0], [(2010.0, 3010.0, 600.0)])
    assert out == {"holds": 1, "poll_mean": 1.0, "poll_max": 1,
                   "after_mean": 0.0, "with_poll_start": 1}
    assert view.poll_wake_starts([held], [2100.0], []) is None


def test_report_keeps_positive_evidence_when_another_fence_is_uncovered(tmp_path, monkeypatch):
    covered = record(waiting_since=2010.0, activation_started_at=2610.0)
    gap = record(waiting_since=4010.0, activation_started_at=4610.0, sha="d" * 40)
    home = home_with(tmp_path, [covered, gap])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    (tmp_path / "engine").mkdir()
    stamps = []
    for wake, start, end in (("w1", 2000.0, 2610.0), ("w2", 2100.0, 2610.0)):
        for event, at in (("select", start), ("outcome", end)):
            stamps.append(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
                                      "event": event, "wake": wake}))
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text("\n".join(stamps) + "\n", encoding="utf-8")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    assert "hold-wait/wake overlap: 1/2 hold-waits, mean 100.0% of each fence" in text
    assert "1 hold-wait fence(s) UNKNOWN: no wake interval inside (0 torn), excluded" in text
    # The line exceeds the 170-column pane and wraps onto a continuation row.
    assert "1/1 fences had >=1; after hold 0.00;" in text
    assert "1 fence(s) UNKNOWN (no ledger interval or start" in text and "inside), excluded" in text
    assert "mean 50.0%" not in text


def test_report_keeps_already_running_wake_zero_starts_in_the_poll_mean(tmp_path, monkeypatch):
    held = record(waiting_since=2010.0, activation_started_at=2610.0)
    home = home_with(tmp_path, [held])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    (tmp_path / "engine").mkdir()
    stamps = []
    for event, at in (("select", 2000.0), ("outcome", 2610.0)):
        stamps.append(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
                                  "event": event, "wake": "w1"}))
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text("\n".join(stamps) + "\n", encoding="utf-8")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 86400.0, 4000.0)
    assert "hold-wait/wake overlap: 1 hold-waits, mean 100.0% of each fence" in text
    # The lock was held by a wake that started before the fence: zero starts is a real
    # observation, not a ledger gap, so it stays in the mean and needs no UNKNOWN suffix.
    assert ("wake starts in the quiet poll (600s): mean 0.00/hold-wait (max 0),"
            " 0/1 fences had >=1; after hold 0.00") in text


@pytest.mark.parametrize("paired_wake", [False, True])
def test_report_counts_recorded_starts_without_outcomes(tmp_path, monkeypatch, paired_wake):
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    home = home_with(tmp_path, [held])
    ledger = home / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir()
    rows = [("select", "interrupted", 2010), ("select", "interrupted", 2700)]
    if paired_wake:
        rows = [("select", "running", 2000), ("outcome", "running", 2210)] + rows
    ledger.write_text("\n".join(
        json.dumps({"event": event, "wake": wake,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))})
        for event, wake, at in sorted(rows, key=lambda row: row[2])
    ) + "\n", encoding="utf-8")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))

    text = view.render(home, Path("/nope"), 86400.0, 4000.0)

    assert ("wake starts in the quiet poll (600s): mean 1.00/hold-wait (max 1),"
            " 1/1 fences had >=1; after hold 0.00") in text
    if paired_wake:
        assert "hold-wait/wake overlap: 1 hold-waits, mean 20.0%" in text
    else:
        assert "hold-wait/wake overlap UNKNOWN (no wake interval covers a measured fence)" in text


def test_quiet_poll_s_rejects_boolean_patience():
    assert view.quiet_poll_s({}) == view.FENCE_HOLD_S
    assert view.quiet_poll_s({"quiet_poll_s": 120}) == 120.0
    assert view.quiet_poll_s({"quiet_poll_s": True}) == view.FENCE_HOLD_S


def test_report_does_not_claim_zero_overlap_without_ledger_evidence(tmp_path, monkeypatch):
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    home = home_with(tmp_path, [held])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    (tmp_path / "engine").mkdir()
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    stale = json.dumps({"at": "1970-01-01T00:16:40Z", "event": "select", "wake": "old"})
    for content in ("", stale + "\n"):
        ledger.write_text(content, encoding="utf-8")
        text = view.render(home, Path("/nope"), 86400.0, 4000.0)
        assert "hold-wait/wake overlap UNKNOWN (no wake interval covers a measured fence)" in text
        assert "wake starts in the quiet poll UNKNOWN (same missing ledger evidence)" in text
        assert "after hold 0.00" not in text


def _holder_event(wake, event, at, role, key, **extra):
    return {"wake": wake, "event": event, "at": at, "role": role, "key": key, **extra}


def write_ledger(home, events):
    (home / "engine").mkdir(exist_ok=True)
    lines = [json.dumps({**ev, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ev["at"]))})
             for ev in events]
    (home / "engine" / "routing-ledger.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_fence_holders_clips_each_wake_to_the_fence_and_counts_distinct_wakes():
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    # w1 starts before the fence, w2 ends after it: neither donates the out-of-fence seconds.
    events = [
        _holder_event("w1", "select", 1900.0, "genome", "model-a"),
        _holder_event("w2", "select", 2510.0, "pub", "model-b"),
        _holder_event("w1", "outcome", 2510.0, "genome", "model-a"),
        _holder_event("w2", "outcome", 3200.0, "pub", "model-b"),
    ]
    out = view.fence_holders(events, [held])
    assert out["by_candidate"] == {"model-a": 500.0, "model-b": 500.0}
    assert out["by_role"] == {"genome": 500.0, "pub": 500.0}
    assert out["distinct"] == [2]


def test_fence_holders_splits_holder_seconds_by_wake_origin():
    # Fence [2010, 2410): quiet poll [2010, 2130), hold [2130, 2410).
    held = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0)
    events = [
        _holder_event("p1", "select", 1900.0, "genome", "model-a"),
        _holder_event("p2", "select", 2100.0, "pub", "model-b"),
        _holder_event("p3", "select", 2200.0, "health", "model-c"),
        _holder_event("p1", "outcome", 2200.0, "genome", "model-a"),
        _holder_event("p2", "outcome", 2300.0, "pub", "model-b"),
        _holder_event("p3", "outcome", 2500.0, "health", "model-c"),
    ]
    out = view.fence_holders(events, [held])
    assert out["by_origin"] == {"pre-existing": 190.0,
                                "quiet-poll start": 200.0, "after hold": 210.0}
    assert out["distinct"] == [3]


def test_fence_holders_splits_holder_seconds_by_how_the_holder_ended():
    # A cut wake and a yielded one both hold the lock; only the ending tells them apart.
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    events = [
        _holder_event("w1", "select", 1900.0, "genome", "model-a"),
        _holder_event("w2", "select", 2600.0, "pub", "model-b"),
        _holder_event("w1", "outcome", 2500.0, "genome", "model-a", outcome="timeout"),
        _holder_event("w2", "outcome", 2900.0, "pub", "model-b", outcome="yielded"),
    ]
    out = view.fence_holders(events, [held])
    assert out["by_end"] == {"timeout": 490.0, "yielded": 300.0}


def test_fence_holders_ignores_a_select_without_an_outcome():
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    events = [_holder_event("w1", "select", 2000.0, "genome", "model-a")]
    assert view.fence_holders(events, [held]) is None


def test_fence_holders_is_unknown_when_no_wake_covers_a_hold_wait():
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    events = [_holder_event("w1", "select", 1000.0, "genome", "model-a"),
              _holder_event("w1", "outcome", 1500.0, "genome", "model-a")]
    assert view.fence_holders(events, [held]) is None

def test_recent_holder_lines_name_the_newest_holder_not_the_window_mix():
    old = record(created_at=1000.0, waiting_since=2010.0, activation_started_at=3010.0)
    new = record(created_at=4000.0, waiting_since=5010.0, activation_started_at=6010.0)
    events = [
        _holder_event("w1", "select", 1900.0, "genome", "model-a"),
        _holder_event("w1", "outcome", 3100.0, "genome", "model-a"),
        _holder_event("w2", "select", 4900.0, "pub", "model-b"),
        _holder_event("w2", "outcome", 6100.0, "pub", "model-b"),
    ]
    assert view.recent_holder_lines(events, [old, new], count=1) == [
        "  fence-holder wake-seconds by candidate (newest 1): model-b 1000s (100%)",
        "  fence-holder wake-seconds by role (newest 1): pub 1000s (100%)",
    ]


def test_recent_holder_lines_keep_missing_evidence_unknown():
    assert view.recent_holder_lines([], [record()], count=1) == [
        "  newest 1 fence-holder attribution UNKNOWN (no paired wake span covers a hold-wait)"
    ]
    assert view.recent_holder_lines([], [], count=1) == [
        "  newest fence-holder attribution UNKNOWN (no delivery in window)"
    ]


def test_report_prints_fence_holder_attribution(tmp_path, monkeypatch):
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    home = home_with(tmp_path, [held])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    (tmp_path / "engine").mkdir()
    lines = []
    for wake, event, at, role, key in (
        ("w1", "select", 1900.0, "genome", "model-a"),
        ("w2", "select", 2510.0, "pub", "model-b"),
        ("w1", "outcome", 2510.0, "genome", "model-a"),
        ("w2", "outcome", 3200.0, "pub", "model-b"),
    ):
        lines.append(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
                                 "event": event, "wake": wake, "role": role, "key": key}))
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 86400.0, 4000.0)
    assert "fence-holder wake-seconds by candidate: model-a 500s (50%), model-b 500s (50%)" in text
    assert "fence-holder wake-seconds by role: genome 500s (50%), pub 500s (50%)" in text
    assert "fence-holder wake-seconds by holder origin (600s patience): pre-existing 500s (50%), quiet-poll start 500s (50%)" in text
    assert "distinct wakes per hold-wait fence: mean 2.0 (max 2), 1 fences" in text


def test_report_keeps_holder_attribution_unknown_without_a_paired_wake(tmp_path, monkeypatch):
    held = record(waiting_since=2010.0, activation_started_at=3010.0)
    home = home_with(tmp_path, [held])
    (tmp_path / "runtime").mkdir()
    os.symlink(f"{tmp_path}/releases/{'c' * 40}", tmp_path / "runtime" / "current")
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text(
        json.dumps({"at": "1970-01-01T00:33:20Z", "event": "select", "wake": "w1",
                    "role": "genome", "key": "model-a"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(view, "git", lambda repo, *a, **k: (1, ""))
    text = view.render(home, Path("/nope"), 86400.0, 4000.0)
    assert "fence-holder attribution UNKNOWN (no paired wake span covers a hold-wait)" in text


def test_fence_wake_spans_keeps_full_and_clipped_span_per_holder():
    # Fence [2010, 2410): poll [2010, 2130). One wake already running, one poll start.
    held = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0, sha="a" * 40)
    events = [
        _holder_event("w1", "select", 1900.0, "health", "hy4-flash-free"),
        _holder_event("w1", "outcome", 2500.0, "health", "hy4-flash-free", outcome="yielded"),
        _holder_event("w2", "select", 2050.0, "docs", "claude-haiku"),
        _holder_event("w2", "outcome", 2200.0, "docs", "claude-haiku", outcome="yielded"),
        _holder_event("w3", "select", 1800.0, "genome", "hy4-flash-free"),
        _holder_event("w3", "outcome", 1950.0, "genome", "hy4-flash-free", outcome="yielded"),
    ]
    out = view.fence_wake_spans(events, [held])
    assert out["unmeasured"] == 0
    assert len(out["fences"]) == 1
    fence = out["fences"][0]
    assert (fence["sha"], fence["fence_s"], fence["patience_s"]) == ("a" * 40, 400.0, 120.0)
    assert fence["distinct_wakes"] == 2 and fence["holder_s"] == 550.0
    rows = {row["wake"]: row for row in fence["wakes"]}
    assert rows["w1"] == {"wake": "w1", "role": "health", "candidate": "hy4-flash-free",
                          "start": 1900.0, "end": 2500.0, "span_s": 600.0,
                          "overlap_s": 400.0, "origin": "pre-existing", "over_cap": None,
                          "outcome": "yielded", "reason": "", "cut": ""}
    assert rows["w2"]["span_s"] == rows["w2"]["overlap_s"] == 150.0
    assert rows["w2"]["origin"] == "quiet-poll start"


def test_fence_wake_spans_excludes_unpaired_select_and_counts_unmeasured_fences():
    covered = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0, sha="a" * 40)
    bare = record(quiet_poll_s=120, waiting_since=3010.0, activation_started_at=3410.0, sha="b" * 40)
    events = [_holder_event("w1", "select", 2000.0, "health", "hy4"),
              _holder_event("w1", "outcome", 2500.0, "health", "hy4"),
              _holder_event("w2", "select", 3000.0, "docs", "haiku")]
    out = view.fence_wake_spans(events, [covered, bare])
    assert [fence["sha"] for fence in out["fences"]] == ["a" * 40, "b" * 40]
    assert out["fences"][0]["distinct_wakes"] == 1 and out["fences"][1]["wakes"] == []
    assert out["unmeasured"] == 1


def test_fence_wake_spans_is_unknown_without_a_paired_wake():
    held = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0)
    assert view.fence_wake_spans(None, [held]) is None
    assert view.fence_wake_spans([_holder_event("w", "select", 2000.0, "docs", "haiku")],
                                 [held]) is None


def test_report_prints_full_span_beside_clipped_overlap(tmp_path):
    held = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0)
    events = [_holder_event("w1", "select", 1900.0, "health", "hy4"),
              _holder_event("w1", "outcome", 2500.0, "health", "hy4")]
    home = home_with(tmp_path, [held])
    write_ledger(home, events)
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    assert "fence wake spans: mean full 10m00s vs clipped 6m40s per holder" in text


def _span_tail_fixture():
    return {"fences": [{"wakes": [
        {"span_s": 600.0, "overlap_s": 100.0, "over_cap": None, "outcome": "yielded"},
        {"span_s": 1900.0, "overlap_s": 200.0, "over_cap": False, "outcome": "yielded"},
        {"span_s": 2150.0, "overlap_s": 300.0, "over_cap": True, "outcome": "timeout",
         "reason": "exceeded 2100s (hard cap)"},
        {"span_s": 1300.0, "overlap_s": 400.0, "over_cap": False, "outcome": "yielded"},
    ]}], "unmeasured": 0}


def test_holder_span_tail_counts_cap_breaches_and_long_holder_share():
    tail = view.holder_span_tail(_span_tail_fixture())
    assert tail == {"n": 4, "max_span": 2150.0, "over_cap": 1, "cap_known": 3,
                    "long_n": 3, "long_overlap": 900.0, "total_overlap": 1000.0,
                    "long_timeouts": 1, "long_no_output": 0, "long_hard_cap": 1,
                    "long_silent_stall": 0, "long_other_timeout": 0,
                    "long_yielded": 2, "long_unknown": 0,
                    "tail_holder": {"role": "", "span_s": 0.0, "outcome": ""},
                    "unmeasured": 0}


def test_holder_span_tail_line_names_cap_breach_and_share():
    tail = view.holder_span_tail(_span_tail_fixture())
    assert view.holder_span_tail_line(tail) == (
        "  fence-holder wake lengths: max 35m50s, 1/3 over cap+5s (1 holder UNKNOWN);"
        " 3/4 >=14m00s gave 15m00s of 16m40s fence overlap (90%);"
        " newest fence tail holder UNKNOWN;"
        " 1/3 long holders ended by engine timeout (0 no-output, 1 hard cap); 2 yielded")

def test_holder_span_tail_distinguishes_no_output_hard_cap_and_silent_stall():
    spans = {"fences": [{"wakes": [
        {"span_s": 2000.0, "overlap_s": 300.0, "over_cap": False,
         "outcome": "timeout", "reason": "exceeded 1800s (no output for 300s)"},
        {"span_s": 2100.0, "overlap_s": 300.0, "over_cap": False,
         "outcome": "timeout", "reason": "exceeded 2100s (hard cap)"},
        {"span_s": 1400.0, "overlap_s": 300.0, "over_cap": False, "outcome": "timeout",
         "reason": "childless engine silent for 600s before soft deadline"},
        {"span_s": 2200.0, "overlap_s": 300.0, "over_cap": False, "outcome": "yielded"},
        {"span_s": 2300.0, "overlap_s": 300.0, "over_cap": False, "outcome": "cut"},
    ]}], "unmeasured": 0}
    tail = view.holder_span_tail(spans)
    assert (tail["long_timeouts"], tail["long_no_output"], tail["long_hard_cap"]) == (3, 1, 1)
    assert (tail["long_silent_stall"], tail["long_other_timeout"]) == (1, 0)
    assert (tail["long_yielded"], tail["long_unknown"]) == (1, 1)
    assert ("3/5 long holders ended by engine timeout (1 no-output, 1 hard cap, 1 silent stall);"
            " 1 yielded; 1 UNKNOWN") in view.holder_span_tail_line(tail)


def test_holder_cause_prefers_the_recorded_cut_kind():
    # Same rule as wake-waste and wake-view: the cut is the bound that ended the run.
    row = {"outcome": "timeout", "reason": "hard cap reached before output", "cut": "first_output"}
    assert view.holder_cause(row) == "no first output"
    assert view.holder_cause({"outcome": "timeout", "reason": "exceeded 2100s", "cut": "hard_cap"}) == "hard cap"
    # No cut (older rows) or an unknown one falls back to the reason text.
    assert view.holder_cause({"outcome": "timeout", "reason": "exceeded 2100s (hard cap)"}) == "hard cap"
    assert view.holder_cause({"outcome": "timeout", "reason": "silent 600s before deadline",
                              "cut": "future_cut"}) == "silent stall"


def test_report_prints_long_holder_timeout_tally(tmp_path):
    held = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0)
    events = [_holder_event("w1", "select", 1900.0, "health", "hy4"),
              _holder_event("w1", "outcome", 4000.0, "health", "hy4",
                            outcome="timeout", reason="exceeded 1800s (no output for 300s)")]
    home = home_with(tmp_path, [held])
    write_ledger(home, events)
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    # Wrapped at the 170-column pane: the tally survives, split across rows.
    assert "1/1 long holders ended by engine" in text and "timeout (1 no-output, 0 hard cap)" in text


@pytest.mark.parametrize(("duration", "ceiling", "expected"), [
    (4201, 4200, False),  # observed 70-minute route with one second of recording slack
    (2105, 2100, False),
    (2106, 2100, True),   # controlled escape just beyond the slack
    (4201, None, None),   # historical cap is unknown
    (4201, "4200", None),
    (4201, True, None),
    (4201, float("inf"), None),
    (4201, 0, None),
])
def test_fence_holders_use_recorded_attempt_ceiling(duration, ceiling, expected):
    held = record(waiting_since=2010.0, activation_started_at=2600.0, quiet_poll_s=120)
    events = [_holder_event("w1", "select", 1900.0, "health", "hy4"),
              _holder_event("w1", "outcome", 1900.0 + duration, "health", "hy4", ceiling_s=ceiling)]
    row, = view.fence_wake_spans(events, [held])["fences"][0]["wakes"]
    assert row["over_cap"] is expected


@pytest.mark.parametrize(("fallback_end", "expected"), [
    (2100, False),
    (2110, True),
    (None, None),
])
def test_fallback_uses_its_own_ceiling_and_keeps_the_full_wake_span(fallback_end, expected):
    held = record(waiting_since=2010.0, activation_started_at=2600.0, quiet_poll_s=120)
    events = [_holder_event("w1", "select", 1900.0, "health", "hy4")]
    if fallback_end is not None:
        events.append(_holder_event("w1", "fallback", fallback_end, "health", "hy4", ceiling_s=200))
    events.extend([
        _holder_event("w1", "select", 2200.0, "health", "haiku"),
        _holder_event("w1", "outcome", 2500.0, "health", "haiku", ceiling_s=300),
    ])
    row, = view.fence_wake_spans(events, [held])["fences"][0]["wakes"]
    assert row["span_s"] == 600
    assert row["over_cap"] is expected


def test_fence_holder_cap_is_unknown_if_outcome_names_a_different_candidate():
    held = record(waiting_since=2010.0, activation_started_at=2600.0, quiet_poll_s=120)
    events = [_holder_event("w1", "select", 1900.0, "health", "hy4"),
              _holder_event("w1", "outcome", 2500.0, "health", "haiku", ceiling_s=300)]
    row, = view.fence_wake_spans(events, [held])["fences"][0]["wakes"]
    assert row["over_cap"] is None


def test_holder_span_tail_is_unknown_without_a_paired_wake():
    assert view.holder_span_tail(None) is None
    assert view.holder_span_tail({"fences": [], "unmeasured": 2}) is None

def test_fence_saturation_names_the_share_one_wake_explains_and_the_idle_tail():
    # Fence [100, 400): the longest holder covers 250 of its 300 s; the last wake ends at 398.
    fences = [{"at": 100.0, "fence_s": 300.0, "wakes": [
        {"overlap_s": 50.0, "end": 180.0},
        {"overlap_s": 250.0, "end": 398.0}]},
        # Fence [500, 560): two short holders, longest 30 of 60 s.
        {"at": 500.0, "fence_s": 60.0, "wakes": [
            {"overlap_s": 30.0, "end": 540.0},
            {"overlap_s": 20.0, "end": 559.0}]}]
    sat = view.fence_saturation(fences)
    assert sat["n"] == 2
    assert sat["median_share"] == ((250 / 300) + (30 / 60)) / 2
    assert sat["share_at_least_half"] == 2
    assert sat["tail_median_s"] == (2 + 1) / 2
    assert sat["tail_max_s"] == 2
    assert view.fence_saturation_line(sat) == (
        "  fence saturation: one wake covers >=50% of 2/2 fences"
        " (median longest-holder share 67%); idle tail after the last release median 0m01s max 0m02s")


def test_fence_saturation_excludes_unmeasured_fences_and_is_unknown_without_any():
    # A fence with no wake span, or without a duration, is excluded, never counted as zero.
    assert view.fence_saturation([{"at": 0.0, "fence_s": 60.0, "wakes": []},
                                  {"at": 0.0, "wakes": [{"overlap_s": 10.0, "end": 10.0}]}]) is None
    assert view.fence_saturation([]) is None
    assert view.fence_saturation_line(None) == (
        "  fence saturation UNKNOWN (no fence with a measured wake and duration)")

def test_holder_span_tail_names_newest_fence_tail_holder():
    spans = {"fences": [
        {"at": 1000.0, "sha": "a" * 40, "wakes": [
            {"role": "health", "start": 900.0, "end": 1500.0, "span_s": 600.0,
             "overlap_s": 100.0, "over_cap": False, "outcome": "yielded"}]},
        {"at": 5000.0, "sha": "b" * 40, "wakes": [
            {"role": "docs", "start": 1000.0, "end": 3000.0, "span_s": 2000.0,
             "overlap_s": 100.0, "over_cap": False, "outcome": "yielded"},
            {"role": "senses", "start": 4400.0, "end": 5900.0, "span_s": 1500.0,
             "overlap_s": 100.0, "over_cap": False, "outcome": "timeout"}]},
    ], "unmeasured": 0}
    tail = view.holder_span_tail(spans)
    assert tail["tail_holder"] == {"role": "senses", "span_s": 1500.0, "outcome": "timeout"}
    line = view.holder_span_tail_line(tail)
    assert "newest fence waited last for senses (25m00s timeout)" in line


def test_holder_span_tail_line_tail_holder_unknown_without_role_evidence():
    tail = view.holder_span_tail(_span_tail_fixture())
    assert tail["tail_holder"]["role"] == ""
    assert "newest fence tail holder UNKNOWN" in view.holder_span_tail_line(tail)


def test_report_prints_newest_fence_tail_holder(tmp_path):
    held = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0)
    events = [_holder_event("w1", "select", 1900.0, "health", "hy4"),
              _holder_event("w1", "outcome", 2500.0, "health", "hy4", outcome="yielded")]
    home = home_with(tmp_path, [held])
    write_ledger(home, events)
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    assert "newest fence waited last for health" in text and "(10m00s yielded)" in text


def test_tail_holder_reports_unknown_for_a_newest_fence_with_no_paired_wake():
    # Review of 18c50f8b: excluding an unmeasured fence from the list let _tail_holder
    # pick an older fence and confidently name its holder for the newest wait.
    older = {"at": 1000.0, "sha": "a" * 40, "wakes": [
        {"role": "health", "start": 900.0, "end": 1500.0, "span_s": 600.0,
         "overlap_s": 100.0, "over_cap": False, "outcome": "yielded"}]}
    newest_unmeasured = {"at": 5000.0, "sha": "b" * 40, "wakes": []}
    assert view._tail_holder([older, newest_unmeasured])["role"] == ""


def test_fence_wake_spans_keeps_an_unmeasured_fence_row_so_the_newest_is_known():
    covered = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0, sha="a" * 40)
    bare = record(quiet_poll_s=120, waiting_since=3010.0, activation_started_at=3410.0, sha="b" * 40)
    events = [_holder_event("w1", "select", 2000.0, "health", "hy4"),
              _holder_event("w1", "outcome", 2500.0, "health", "hy4")]
    out = view.fence_wake_spans(events, [covered, bare])
    assert [fence["sha"] for fence in out["fences"]] == ["a" * 40, "b" * 40]
    assert out["fences"][1]["wakes"] == [] and out["unmeasured"] == 1
    assert view._tail_holder(out["fences"])["role"] == ""


@pytest.mark.parametrize(("ceiling", "cap_summary"), [
    (None, "over cap+5s UNKNOWN (1 holder UNKNOWN)"),
    (590, "1/1 over cap+5s"),
])
def test_report_prints_holder_span_tail_beside_the_span_line(tmp_path, ceiling, cap_summary):
    held = record(quiet_poll_s=120, waiting_since=2010.0, activation_started_at=2410.0)
    events = [_holder_event("w1", "select", 1900.0, "health", "hy4"),
              _holder_event("w1", "outcome", 2500.0, "health", "hy4", ceiling_s=ceiling)]
    home = home_with(tmp_path, [held])
    write_ledger(home, events)
    text = view.render(home, Path("/nope"), 86400.0, 6000.0)
    assert f"fence-holder wake lengths: max 10m00s, {cap_summary}" in text


def test_fence_spans_json_emits_machine_readable_fences_and_no_text_report(tmp_path, capsys):
    home = home_with(tmp_path, [record(created_at=time.time(), quiet_poll_s=120,
                                       waiting_since=2010.0, activation_started_at=2410.0,
                                       sha="a" * 40)])
    write_ledger(home, [_holder_event("w1", "select", 1900.0, "health", "hy4"),
                        _holder_event("w1", "outcome", 2500.0, "health", "hy4")])
    code = view.main(["--home", str(home), "--repo", "/nope", "--fence-spans-json"])
    out = capsys.readouterr().out
    assert code == 0 and "Checked-to-live report" not in out
    payload = json.loads(out)
    assert payload["window_s"] == 24 * 3600.0
    assert len(payload["spans"]["fences"]) == 1
    assert payload["spans"]["fences"][0]["wakes"][0]["span_s"] == 600.0
    assert payload["spans"]["fences"][0]["wakes"][0]["over_cap"] is None


def test_fence_spans_json_keeps_unknown_when_the_ledger_is_unreadable(tmp_path, capsys):
    home_with(tmp_path, [record(quiet_poll_s=120, waiting_since=2010.0,
                                activation_started_at=2410.0)])
    assert view.main(["--home", str(tmp_path), "--fence-spans-json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["spans"] is None


def _site_with_release(tmp_path, release_tools: dict[str, str]):
    """A fake site whose pin names a release carrying the given tools/ files."""
    releases = tmp_path / "releases" / ("a" * 40)
    (releases / "tools").mkdir(parents=True)
    for name, text in release_tools.items():
        (releases / "tools" / name).write_text(text)
    (tmp_path / "runtime").mkdir(parents=True)
    (tmp_path / "runtime" / "current").symlink_to(releases)
    return tmp_path


def test_reload_target_follows_pin_only_for_release_loaded_copy(tmp_path, monkeypatch):
    home = _site_with_release(tmp_path, {"delivery_view.py": "# pin copy\n"})
    # Simulate a process loaded from a release: __file__ sits under releases/<sha>/tools/.
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "delivery_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(view, "__file__", str(loaded))
    assert view._reload_target(home) == tmp_path / "releases" / ("a" * 40) / "tools" / "delivery_view.py"
    # A checkout run must never be silently moved onto the pin.
    monkeypatch.setattr(view, "__file__", str(REPO / "tools" / "delivery_view.py"))
    assert view._reload_target(home) == REPO / "tools" / "delivery_view.py"


def test_maybe_reexec_keeps_drawing_when_pin_copy_does_not_compile(tmp_path, monkeypatch):
    home = _site_with_release(tmp_path, {"delivery_view.py": "def broken(:\n"})
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "delivery_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(view, "__file__", str(loaded))
    stamp = ("placeholder", 0)
    assert view.maybe_reexec(home, stamp) == stamp


def test_maybe_reexec_keeps_drawing_when_probe_copy_fails(tmp_path, monkeypatch):
    # Compiles but exits non-zero with no output: the loop must refuse it.
    home = _site_with_release(tmp_path, {"delivery_view.py": "raise SystemExit(3)\n"})
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "delivery_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(view, "__file__", str(loaded))
    stamp = ("placeholder", 0)
    assert view.maybe_reexec(home, stamp) == stamp


def test_maybe_reexec_headless_reports_once_instead_of_looping():
    # --once and non-tty both print one report and exit; the shell-loop window
    # command relied on print-once, so this guards the fence-spans consumer too.
    argv = view.main(["--once", "--home", str(REPO / ".mishe-tauftauf")]) if (REPO / ".mishe-tauftauf").exists() else None
    if argv is not None:
        assert argv == 0


def _drive_loop(monkeypatch, tmp_path, trim):
    """Run main()'s redraw loop for exactly two iterations, recording trims.

    stdout must look like a tty to enter the loop; render, reexec and sleep are
    stubbed so the loop's own body is what runs; ``trim`` replaces _malloc_trim.
    """
    class Tty:
        def isatty(self):
            return True

        def write(self, _text):
            return len(_text)

        def flush(self):
            pass

    class Stop(Exception):
        pass

    trims = []

    def sleep(_seconds):
        if len(trims) >= 2:
            raise Stop

    def counted_trim():
        trims.append(trim())

    monkeypatch.setattr(view.sys, "stdout", Tty())
    monkeypatch.setattr(view, "render", lambda *a, **k: "report")
    monkeypatch.setattr(view, "maybe_reexec", lambda home, stamp: stamp)
    monkeypatch.setattr(view, "_own_stamp", lambda home: None)
    monkeypatch.setattr(view, "_malloc_trim", counted_trim)
    monkeypatch.setattr(view.time, "sleep", sleep)
    with pytest.raises(Stop):
        view.main(["--home", str(tmp_path)])
    return trims


def test_the_loop_trims_the_arena_once_per_redraw(monkeypatch, tmp_path):
    assert _drive_loop(monkeypatch, tmp_path, lambda: True) == [True, True]


def test_a_redraw_continues_when_the_trim_is_unavailable(monkeypatch, tmp_path):
    # _malloc_trim returns False where libc lacks malloc_trim; the loop must
    # keep redrawing rather than treat that as an error.
    assert _drive_loop(monkeypatch, tmp_path, lambda: False) == [False, False]


def test_malloc_trim_returns_false_instead_of_raising_without_libc(monkeypatch):
    import ctypes.util
    monkeypatch.setattr(ctypes.util, "find_library", lambda _name: None)
    assert view._malloc_trim() is False

def test_report_fits_the_pane_without_dropping_the_in_flight_tail(tmp_path):
    """A busy window must not overflow the 41-row pane (2026-12-12: live report ran 50 rows).

    The per-record recovery rows and per-request queued/superseded/live rows are capped
    with a named omission, and the final fit keeps the head stages and the tail verdict
    (waiting / owed / in flight) around one cut line -- truncating the head alone would
    have dropped ``in flight:`` off the pane.
    """
    records = [record(), record(phase="activating", created_at=8000.0, sha="9" * 40,
                                activation_started_at=8100.0)]
    for i in range(10):
        records.append(record(
            phase="rolled-back", created_at=1000.0 + i * 100, sha=f"{i:x}" * 40,
            failure="pin observation failed", rollback_at=2500.0 + i * 100,
            rollback_completed_at=2560.0 + i * 100, activation_started_at=2400.0 + i * 100))
    home = home_with(tmp_path, records)
    (home / "runtime").mkdir()
    os.symlink(home / "releases" / ("c" * 40), home / "runtime" / "current")
    for i in range(3):
        request(home, state="queued", sha=f"{i:x}" * 40, previous="b" * 40 if i % 2 else "pin",
                created_at=1000.0 + i)
        request(home, state="failed", sha=f"{i:x}" * 40, created_at=1000.0 + i)
    saved = view.git
    view.git = lambda repo, *args: (0, "") if args[0] == "merge-base" and args[-2] == "pin" else (1, "")
    try:
        text = view.render(home, tmp_path, 24 * 3600.0, 9000.0)
    finally:
        view.git = saved
    lines = text.splitlines()
    assert len(lines) <= 41
    assert all(len(line) <= 170 for line in lines)
    assert "+4 more recoveries not shown" in text
    assert "in flight:" in text
    assert "delivery requests owed" in text

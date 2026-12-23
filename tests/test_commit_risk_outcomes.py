import pytest

from mishe_tauftauf import commit_risk_outcomes as cro
from mishe_tauftauf import commit_risk_text as crt

H = 3600
NOW = 1_000_000 * H


def _commit(sha, ct, subject, paths):
    return {"sha": sha, "ct": ct, "subject": subject, "paths": set(paths)}


def test_parse_git_log_reads_subject_and_paths():
    text = (
        "COMMIT\x00aaa\x00100\x00fix: thing\n"
        "src/a.py\n"
        "\n"
        "COMMIT\x00bbb\x00200\x00docs\n"
        "README.md\n"
    )
    commits = crt.parse_git_log(text)
    assert [c["sha"] for c in commits] == ["aaa", "bbb"]
    assert commits[0]["paths"] == {"src/a.py"}
    assert commits[1]["subject"] == "docs"


def test_parse_git_log_unions_a_merge_seen_once_per_parent():
    # `git log -m` repeats a merge's marker for each parent; the second marker must
    # add to the first entry, not reset its paths or duplicate the commit.
    text = (
        "COMMIT\x00mmm\x00100\x00merge: x\n"
        "src/first.py\n"
        "COMMIT\x00mmm\x00100\x00merge: x\n"
        "src/second.py\n"
        "COMMIT\x00bbb\x00200\x00docs\n"
        "README.md\n"
    )
    commits = crt.parse_git_log(text)
    assert [c["sha"] for c in commits] == ["mmm", "bbb"]
    assert commits[0]["paths"] == {"src/first.py", "src/second.py"}


def test_row_without_commit_is_missing_not_clean():
    results = cro.follow_ups([{"sha": "zzz", "at": NOW}], [], NOW)
    assert results[0]["status"] == "missing"
    state, _ = cro.summary(results)
    assert state == "UNKNOWN"


def test_young_commit_is_pending_and_keeps_state_unknown():
    commits = [_commit("a", NOW - 2 * H, "feat", ["src/x.py"])]
    results = cro.follow_ups([{"sha": "a"}], commits, NOW)
    assert results[0]["status"] == "pending"
    assert cro.summary(results)[0] == "UNKNOWN"


def test_aged_commit_with_no_fix_is_clean():
    commits = [_commit("a", NOW - 100 * H, "feat", ["src/x.py"])]
    results = cro.follow_ups([{"sha": "a"}], commits, NOW)
    assert results[0]["status"] == "clean"
    state, line = cro.summary(results)
    assert state == "MEASURED"
    assert "0 of 1" in line


def test_fix_on_same_path_within_window_marks_followed():
    commits = [
        _commit("a", NOW - 100 * H, "feat", ["src/x.py"]),
        _commit("f", NOW - 100 * H + 10 * H, "fix: x", ["src/x.py"]),
    ]
    results = cro.follow_ups([{"sha": "a"}], commits, NOW)
    assert results[0]["status"] == "followed"
    assert results[0]["fix"] == "f"


def test_fix_on_other_path_or_outside_window_does_not_count():
    commits = [
        _commit("a", NOW - 200 * H, "feat", ["src/x.py"]),
        _commit("late", NOW - 200 * H + 100 * H, "fix: late", ["src/x.py"]),
        _commit("other", NOW - 200 * H + 10 * H, "fix: other", ["src/y.py"]),
    ]
    results = cro.follow_ups([{"sha": "a"}], commits, NOW)
    assert results[0]["status"] == "clean"


def test_area_prefixed_fix_counts_but_a_bare_area_does_not():
    # `health: fix ...` repairs a path just as `fix: ...` does; `health: ...` alone is not a fix.
    commits = [
        _commit("a", NOW - 200 * H, "feat", ["src/x.py"]),
        _commit("b", NOW - 200 * H, "feat2", ["src/z.py"]),
        _commit("f", NOW - 200 * H + 10 * H, "health: fix session-watch false RED", ["src/x.py"]),
        _commit("g", NOW - 200 * H + 10 * H, "health: raise probe budget", ["src/z.py"]),
    ]
    results = cro.follow_ups([{"sha": "a"}, {"sha": "b"}], commits, NOW)
    assert [r["status"] for r in results] == ["followed", "clean"]
    assert results[0]["fix"] == "f"


def test_revert_counts_as_follow_up_and_mixed_rows_report_both():
    commits = [
        _commit("a", NOW - 200 * H, "feat", ["src/x.py"]),
        _commit("b", NOW - 200 * H, "feat2", ["src/z.py"]),
        _commit("r", NOW - 200 * H + 5 * H, 'Revert "feat"', ["src/x.py"]),
    ]
    results = cro.follow_ups([{"sha": "a"}, {"sha": "b"}], commits, NOW)
    assert [r["status"] for r in results] == ["followed", "clean"]
    state, line = cro.summary(results)
    assert state == "MEASURED"
    assert "1 of 2" in line


def test_missing_row_beside_measured_rows_stays_unknown():
    commits = [_commit("a", NOW - 200 * H, "feat", ["src/x.py"])]
    results = cro.follow_ups([{"sha": "a"}, {"sha": "gone"}], commits, NOW)
    assert cro.summary(results)[0] == "UNKNOWN"


def test_pathless_merge_is_unscored_while_young_and_clean_once_aged():
    young = [_commit("m", NOW - 2 * H, "merge: x", [])]
    results = cro.follow_ups([{"sha": "m"}], young, NOW)
    assert results[0]["status"] == "unscored"
    assert cro.summary(results)[0] == "UNKNOWN"
    # An aged commit with no changed path introduced nothing a fix could touch, so it
    # scores clean instead of staying null (and rewritten by every later fill) forever.
    aged = [_commit("m", NOW - 200 * H, "merge: x", [])]
    results = cro.follow_ups([{"sha": "m"}], aged, NOW)
    assert results[0]["status"] == "clean"
    state, line = cro.summary(results)
    assert state == "MEASURED" and "0 of 1" in line


def test_fill_outcomes_pairs_only_scored_rows_without_mutating_input():
    rows = [
        {"sha": "a", "outcome": None, "source": "system1", "confidence": 0.8},
        {"sha": "b", "outcome": None},
        {"sha": "c", "outcome": None},
        {"sha": "d", "outcome": None},
    ]
    results = [
        {"sha": "a", "status": "followed", "fix": "f"},
        {"sha": "b", "status": "missing", "fix": None},
        {"sha": "c", "status": "pending", "fix": None},
        {"sha": "d", "status": "unscored", "fix": None},
    ]
    filled, count = cro.fill_outcomes(rows, results)
    assert count == 1
    assert [r["sha"] for r in filled] == ["a", "b", "c", "d"]
    assert filled[0]["outcome"] == "followed"
    assert filled[0]["outcome_basis"] == cro.OUTCOME_BASIS
    assert filled[0]["source"] == "system1" and filled[0]["confidence"] == 0.8
    assert all(r["outcome"] is None for r in filled[1:])
    assert rows[0]["outcome"] is None


def test_fill_outcomes_is_idempotent():
    rows = [{"sha": "a", "outcome": None}]
    results = [{"sha": "a", "status": "clean", "fix": None}]
    filled, count = cro.fill_outcomes(rows, results)
    assert count == 1
    again, second = cro.fill_outcomes(filled, results)
    assert second == 0 and again == filled


def test_fill_outcomes_records_the_fix_and_its_paths_once():
    # A followed row names the later commit that followed it and its paths, so a reader
    # can see one incident behind many rows; a clean row carries neither.
    rows = [{"sha": "a", "outcome": None}, {"sha": "b", "outcome": None}]
    results = [{"sha": "a", "status": "followed", "fix": "f", "fix_paths": ["docs/x.md"]},
               {"sha": "b", "status": "clean", "fix": None, "fix_paths": []}]
    filled, count = cro.fill_outcomes(rows, results)
    assert count == 2
    assert filled[0]["outcome_fix"] == "f" and filled[0]["outcome_fix_paths"] == ["docs/x.md"]
    assert filled[1]["outcome_fix"] is None and filled[1]["outcome_fix_paths"] == []
    again, second = cro.fill_outcomes(filled, results)
    assert second == 0 and again == filled


def test_fill_outcomes_rewrites_a_row_whose_stored_fix_is_stale():
    # Rows filled before the match was stored, or whose match now names another fix,
    # are corrected once rather than left with an unrecorded fix forever.
    rows = [{"sha": "a", "outcome": "followed", "outcome_basis": cro.OUTCOME_BASIS}]
    results = [{"sha": "a", "status": "followed", "fix": "f", "fix_paths": ["src/x.py"]}]
    filled, count = cro.fill_outcomes(rows, results)
    assert count == 1 and filled[0]["outcome_fix"] == "f"
    assert rows[0].get("outcome_fix") is None


def test_write_outcomes_writes_only_when_a_row_scores(tmp_path):
    ledger = tmp_path / "commit-risk.jsonl"
    before = '{"sha": "a", "outcome": null}\n{"sha": "b", "outcome": null}\n'
    ledger.write_text(before, encoding="utf-8")
    assert cro.write_outcomes(ledger, [{"sha": "a", "status": "pending"}]) == 0
    assert ledger.read_text(encoding="utf-8") == before
    assert not (tmp_path / ".commit-risk.jsonl.lock").exists()
    assert cro.write_outcomes(ledger, [{"sha": "a", "status": "clean"}]) == 1
    rows = crt.load_rows(ledger)
    assert rows[0]["outcome"] == "clean" and rows[1]["outcome"] is None
    assert not (tmp_path / "commit-risk.jsonl.tmp").exists()


def test_write_outcomes_replaces_without_fsync(tmp_path, monkeypatch):
    # Outcome rows are derived from git and refilled on the next pass, so the rewrite
    # must not fsync while holding the ledger lock that final_label writes also wait on.
    import os
    ledger = tmp_path / "commit-risk.jsonl"
    ledger.write_text('{"sha": "a", "outcome": null}\n', encoding="utf-8")
    synced = []
    monkeypatch.setattr(os, "fsync", lambda fd: synced.append(fd))
    assert cro.write_outcomes(ledger, [{"sha": "a", "status": "clean"}]) == 1
    assert synced == []


def test_write_failure_leaves_the_ledger_unchanged(tmp_path, monkeypatch):
    import os
    ledger = tmp_path / "commit-risk.jsonl"
    before = '{"sha": "a", "outcome": null}\n'
    ledger.write_text(before, encoding="utf-8")

    def fail_replace(source, target):
        raise OSError("simulated disk full")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated disk full"):
        cro.write_outcomes(ledger, [{"sha": "a", "status": "clean"}])
    assert ledger.read_text(encoding="utf-8") == before


def test_fill_outcomes_does_not_overwrite_a_stronger_outcome():
    rows = [{"sha": "a", "outcome": "clean", "outcome_basis": "human-review"}]
    results = [{"sha": "a", "status": "followed", "fix": "f"}]
    filled, count = cro.fill_outcomes(rows, results)
    assert count == 0 and filled == rows


def test_touch_control_counts_non_fix_follow_up_that_fix_ignores():
    commits = [
        _commit("a", NOW - 200 * H, "feat", ["src/x.py"]),
        _commit("later", NOW - 200 * H + 10 * H, "docs: x", ["src/x.py"]),
    ]
    rows = [{"sha": "a"}]
    assert cro.follow_ups(rows, commits, NOW)[0]["status"] == "clean"
    control = cro.same_commit_measure(rows, commits, NOW)
    assert control[0]["status"] == "touched"
    assert control[0]["touch"] == "later"


def test_touch_control_excludes_the_commit_itself_and_the_window():
    commits = [
        _commit("a", NOW - 200 * H, "feat", ["src/x.py"]),
        _commit("late", NOW - 200 * H + 100 * H, "feat", ["src/x.py"]),
        _commit("other", NOW - 200 * H + 10 * H, "docs", ["src/y.py"]),
    ]
    control = cro.same_commit_measure([{"sha": "a"}], commits, NOW)
    assert control[0]["status"] == "untouched"


def test_touch_control_keeps_missing_pending_and_merge_unknown():
    commits = [
        _commit("young", NOW - 2 * H, "feat", ["src/x.py"]),
        _commit("merge", NOW - 200 * H, "merge: x", []),
    ]
    rows = [{"sha": "young"}, {"sha": "merge"}, {"sha": "gone"}]
    assert [r["status"] for r in cro.same_commit_measure(rows, commits, NOW)] == [
        "pending",
        "unscored",
        "missing",
    ]

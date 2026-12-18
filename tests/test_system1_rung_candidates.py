"""Controlled-failure tests for checks/system1-rung-candidates.py (stdlib only)."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "system1-rung-candidates.py"
spec = importlib.util.spec_from_file_location("system1_rung_candidates", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def _rows(*triples):
    """(sha, label, paths) triples as decided ledger rows."""
    return [{"sha": sha, "source": "system1", "label": label} for sha, label, _ in triples]


def _paths(monkeypatch, triples, *, subject="", shape=(1, 0)):
    table = {sha: paths for sha, _, paths in triples}

    def changed_paths(repo, sha):
        return subject, table[sha]

    def git_commits(repo):
        return [{"sha": sha, "subject": subject, "paths": set(paths)}
                for sha, paths in table.items()]

    monkeypatch.setattr(check.text, "changed_paths", changed_paths)
    monkeypatch.setattr(check.text, "git_commits", git_commits)
    monkeypatch.setattr(check, "diff_shapes",
                        lambda repo, shas: {sha: {path: shape for path in table[sha]} for sha in shas})


def test_three_consistent_uncovered_rows_are_a_candidate(monkeypatch):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    report = check.replay(_rows(*triples), Path("."))
    assert report["candidates"] == [{"path": "tools/new_tool.py", "label": "ordinary", "rows": 3,
                                     "newly_settled": 3, "disagreements": 0}]
    assert report["decided"] == 3 and not report["missing"]


def test_evaluate_reports_zero_settlements_with_uncovered_companions(monkeypatch, tmp_path):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py", f"tools/companion_{i}.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, _rows(*triples))), encoding="utf-8")

    status, reason = check.evaluate(tmp_path, ledger)

    assert status == 0
    assert "tools/new_tool.py=ordinary (3 votes, 0 newly settled, 0 disagreements)" in reason


@pytest.mark.parametrize(("label", "subject", "disagreements"), [
    ("ordinary", "fixture", 0),
    ("routine", "fixture", 3),
    ("routine", "delivery: fixture", 0),
])
def test_settlement_respects_companion_and_subject_rules(monkeypatch, label, subject, disagreements):
    triples = [(f"s{i}", label, ["tools/new_tool.py", "src/mishe_tauftauf/wake.py"]) for i in range(3)]
    _paths(monkeypatch, triples, subject=subject)

    assert check.replay(_rows(*triples), Path("."))["candidates"] == [
        {"path": "tools/new_tool.py", "label": label, "rows": 3,
         "newly_settled": 0, "disagreements": disagreements}
    ]


def test_two_rows_stay_below_the_bar(monkeypatch):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(2)]
    _paths(monkeypatch, triples)
    assert check.replay(_rows(*triples), Path("."))["candidates"] == []


def test_disagreement_is_not_a_candidate(monkeypatch):
    triples = [("s1", "ordinary", ["tools/new_tool.py"]),
               ("s2", "delivery-path", ["tools/new_tool.py"]),
               ("s3", "ordinary", ["tools/new_tool.py"])]
    _paths(monkeypatch, triples)
    assert check.replay(_rows(*triples), Path("."))["candidates"] == []


def test_a_ruled_path_is_already_settled(monkeypatch):
    triples = [(f"s{i}", "delivery-path", ["src/mishe_tauftauf/release_promotion.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    assert check.replay(_rows(*triples), Path("."))["candidates"] == []


def test_escalations_and_merges_do_not_count(monkeypatch):
    _paths(monkeypatch, [("s1", "ordinary", [])])
    rows = [{"sha": "s1", "source": "escalate", "label": None},
            {"sha": "missing", "source": "escalate", "label": None},
            {"sha": "s1", "source": "system1", "label": None}]
    report = check.replay(rows, Path("."))
    assert report["decided"] == 0 and report["merges"] == 0 and not report["missing"]


def test_merge_with_no_paths_is_counted_not_a_candidate(monkeypatch):
    triples = [(f"s{i}", "ordinary", []) for i in range(3)]
    _paths(monkeypatch, triples)
    report = check.replay(_rows(*triples), Path("."))
    assert report["merges"] == 3 and report["candidates"] == []


def test_missing_commit_is_reported_not_dropped(monkeypatch):
    def missing(repo, sha):
        raise subprocess.CalledProcessError(128, "git show")

    monkeypatch.setattr(check.text, "changed_paths", missing)
    rows = [{"sha": "gone", "source": "system1", "label": "ordinary"}]
    report = check.replay(rows, Path("."))
    assert report["missing"] == ["gone"] and report["candidates"] == []


def test_evaluate_is_unknown_when_a_decided_sha_is_missing(monkeypatch, tmp_path):
    def missing(repo, sha):
        raise subprocess.CalledProcessError(128, "git show")

    monkeypatch.setattr(check.text, "changed_paths", missing)
    ledger = tmp_path / "decision-log" / "commit-risk.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"sha":"gone","source":"system1","label":"ordinary"}\n', encoding="utf-8")
    (tmp_path / "src").mkdir()
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 2 and "gone" in reason


def test_evaluate_done_with_no_candidate(monkeypatch, tmp_path):
    _paths(monkeypatch, [("s", "ordinary", ["src/mishe_tauftauf/release_promotion.py"])])
    ledger = tmp_path / "decision-log" / "commit-risk.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"sha":"s","source":"system1","label":"routine"}\n', encoding="utf-8")
    (tmp_path / "src").mkdir()
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0 and "0 uncovered" in reason


@pytest.mark.parametrize("reason", ["repo", "ledger", "empty"])
def test_evaluate_unknown_on_unreadable_or_empty_inputs(tmp_path, reason):
    ledger = tmp_path / "decision-log" / "commit-risk.jsonl"
    if reason != "ledger":
        ledger.parent.mkdir(parents=True)
        ledger.write_text("" if reason == "empty" else '{"sha":"s"}\n', encoding="utf-8")
    repo = tmp_path if reason != "repo" else tmp_path / "missing"
    assert check.evaluate(repo, ledger)[0] == 2


def test_main_exit_codes_and_reasons(tmp_path, monkeypatch, capsys):
    _paths(monkeypatch, [("s", "routine", ["src/mishe_tauftauf/release_promotion.py"])])
    home = tmp_path / "home"
    ledger = home / "decision-log" / "commit-risk.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"sha":"s","source":"system1","label":"routine"}\n', encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    assert check.main(["--repo", str(repo), "--home", str(home)]) == 0
    assert "DONE" in capsys.readouterr().out
    assert check.main(["--repo", str(repo), "--home", str(tmp_path / "none")]) == 2
    assert "UNKNOWN" in capsys.readouterr().out


def test_full_ledger_audit_counts_a_subject_rule_flip():
    commits = {"s": ("delivery: fixture", ["tools/new_tool.py", "docs/notes.md"])}
    rows = [{"sha": "s", "source": "system0", "label": "delivery-path"}]
    effect = check.full_ledger_effect(rows, commits, "tools/new_tool.py", "ordinary")
    assert effect == {"system0_flips": 1, "escalations_settled": 0, "escape_settled": 0,
                      "proposal_conflicts": 0, "stale_system0": 0, "stale_elsewhere": 0, "missing": 0}


def test_full_ledger_audit_counts_newly_settled_escalation():
    commits = {"s": ("fixture", ["tools/new_tool.py"])}
    rows = [{"sha": "s", "source": "escalate", "label": None}]
    effect = check.full_ledger_effect(rows, commits, "tools/new_tool.py", "ordinary")
    assert effect["escalations_settled"] == 1 and effect["system0_flips"] == 0


def test_full_ledger_audit_separates_escape_choices_from_settlements():
    commits = {"escape": ("fixture", ["tools/new_tool.py"]),
               "low": ("fixture", ["tools/new_tool.py"])}
    rows = [
        {"sha": "escape", "source": "escalate", "label": None,
         "reason": "model chose the escape option"},
        {"sha": "low", "source": "escalate", "label": None,
         "reason": "confidence 0.4 below threshold 0.70; escalate to a mind"},
    ]
    effect = check.full_ledger_effect(rows, commits, "tools/new_tool.py", "ordinary")
    assert effect["escalations_settled"] == 2 and effect["escape_settled"] == 1


def test_evaluate_reports_escape_choices_separately(monkeypatch, tmp_path):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    rows = _rows(*triples) + [dict(row, source="escalate", label=None,
                                  reason="model chose the escape option") for row in _rows(*triples)]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "3 escalations settled, 0 stale, 0 missing, 3 model escape choices" in reason
    assert "0 below-threshold proposal conflicts" in reason


def test_evaluate_excludes_candidate_when_escape_refusals_would_be_settled(monkeypatch, tmp_path):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    rows = _rows(*triples) + [dict(row, source="escalate", label=None,
                                  reason="model chose the escape option") for row in _rows(*triples)]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "EXCLUDED: escape refusals are not agreement" in reason
    assert "0 without refusals or conflicts, 1 excluded" in reason


def test_full_ledger_audit_counts_a_below_threshold_proposal_that_conflicts():
    commits = {"s": ("fixture", ["tools/new_tool.py"])}
    rows = [{"sha": "s", "source": "escalate", "label": None, "proposed_label": "delivery-path",
             "reason": "confidence 0.66 below threshold 0.70; escalate to a mind"}]
    effect = check.full_ledger_effect(rows, commits, "tools/new_tool.py", "ordinary")
    assert effect["escalations_settled"] == 1
    assert effect["proposal_conflicts"] == 1
    assert effect["escape_settled"] == 0


def test_full_ledger_audit_does_not_count_an_agreeing_proposal():
    commits = {"s": ("fixture", ["tools/new_tool.py"])}
    rows = [{"sha": "s", "source": "escalate", "label": None, "proposed_label": "ordinary",
             "reason": "confidence 0.66 below threshold 0.70; escalate to a mind"}]
    effect = check.full_ledger_effect(rows, commits, "tools/new_tool.py", "ordinary")
    assert effect["proposal_conflicts"] == 0


def test_evaluate_excludes_candidate_when_a_below_threshold_proposal_conflicts(monkeypatch, tmp_path):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    triples += [("esc", None, ["tools/new_tool.py"])]
    _paths(monkeypatch, triples)
    rows = _rows(*triples[:3]) + [dict(sha="esc", source="escalate", label=None,
                                  proposed_label="dispatch-path",
                                  reason="confidence 0.66 below threshold 0.70; escalate to a mind")]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "1 below-threshold proposal conflicts" in reason
    # The per-candidate reason must name the conflict, not only the escape case.
    assert "EXCLUDED: below-threshold proposals conflict" in reason
    assert "0 without refusals or conflicts, 1 excluded" in reason


def test_evaluate_marks_a_clean_candidate_without_exclusion(monkeypatch, tmp_path):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, _rows(*triples))), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "no escape refusals" in reason
    assert "1 without refusals or conflicts, 0 excluded" in reason


def test_evaluate_excludes_candidate_when_a_vote_diff_is_not_additive(monkeypatch, tmp_path):
    """A removal on the path is not agreement for a rule that would label it routine."""
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples, shape=(1, 1))
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, _rows(*triples))), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "3 non-additive diff votes" in reason
    assert "EXCLUDED: non-additive diffs are not agreement (s0, s1, s2)" in reason
    assert "0 without refusals or conflicts, 1 excluded" in reason



def test_evaluate_excludes_candidate_when_a_system0_row_is_stale(monkeypatch, tmp_path):
    """A rule cannot be certified on a ledger whose System 0 labels no longer replay."""
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    rows = _rows(*triples) + [{"sha": "s0", "source": "system0", "label": "delivery-path"}]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "1 stale" in reason
    assert "EXCLUDED: stale System 0 rows" in reason
    assert "0 without refusals or conflicts, 1 excluded" in reason


def test_evaluate_does_not_exclude_on_a_stale_row_off_the_candidate_path(monkeypatch, tmp_path):
    """A ledger-wide stale count is absorbing: it would veto every future candidate.

    ``record_new`` never reclassifies a SHA, so each rule addition strands the rows its
    own rule now relabels, and those rows touch other paths. 2026-12-18: 9 such rows
    (telegram-bot-alive, units-after-trip, voice-clone-ready) touched none of the 15
    candidate paths, so the veto excluded all 15 on a count saying nothing about them.
    """
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    stale_sha, stale_label, stale_paths = "s9", "routine", ["checks/telegram-bot-alive.py"]
    _paths(monkeypatch, triples + [(stale_sha, stale_label, stale_paths)])
    rows = _rows(*triples) + [{"sha": stale_sha, "source": "system0", "label": stale_label}]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "0 stale, 0 missing" in reason
    assert "1 stale System 0 row(s) touch no candidate path and do not exclude one" in reason
    assert "1 without refusals or conflicts, 0 excluded" in reason


def test_diff_shapes_reads_numstat_per_sha_and_marks_a_missing_path_absent(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)
    (repo / "ci.yml").write_text("a\nb\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "add"], check=True)
    (repo / "ci.yml").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "narrow"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=True).stdout.strip()
    shapes = check.diff_shapes(repo, [sha])
    assert shapes[sha]["ci.yml"] == (0, 1)
    assert "other.yml" not in shapes[sha]
    assert check.diff_shapes(repo, ["0" * 40]) == {}
    assert check.diff_shapes(repo, []) == {}


def test_full_ledger_audit_separates_stale_labels_from_flips():
    commits = {"s": ("fixture", ["docs/old.md"])}
    rows = [{"sha": "s", "source": "system0", "label": "delivery-path"}]
    effect = check.full_ledger_effect(rows, commits, "tools/new_tool.py", "ordinary")
    assert effect["stale_elsewhere"] == 1 and effect["stale_system0"] == 0
    assert effect["system0_flips"] == 0


def test_full_ledger_audit_counts_a_stale_row_on_the_path_as_this_paths_evidence():
    """A stale row touching the candidate path does bear on the candidate."""
    commits = {"s": ("fixture", ["tools/new_tool.py"])}
    rows = [{"sha": "s", "source": "system0", "label": "delivery-path"}]
    effect = check.full_ledger_effect(rows, commits, "tools/new_tool.py", "ordinary")
    assert effect["stale_system0"] == 1 and effect["stale_elsewhere"] == 0
    assert effect["system0_flips"] == 1


def test_full_ledger_audit_reports_missing_and_malformed_rows():
    rows = [{"sha": "gone", "source": "escalate", "label": None}, {"source": "escalate"}]
    effect = check.full_ledger_effect(rows, {}, "tools/new_tool.py", "ordinary")
    assert effect["missing"] == 2


def test_evaluate_reports_full_ledger_effect(monkeypatch, tmp_path):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    rows = _rows(*triples) + [dict(row, source="escalate", label=None) for row in _rows(*triples)]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "full ledger: 0 System 0 flips, 3 escalations settled, 0 stale, 0 missing" in reason


def _git_repo(path: Path) -> None:
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)


def test_evaluate_skips_a_candidate_path_retired_from_head(monkeypatch, tmp_path):
    """A path deleted from HEAD cannot receive future commits, so it is not a candidate."""
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    _git_repo(repo)
    (repo / "tools" / "retired_tool.py").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "add tool"], check=True)
    (repo / "tools" / "retired_tool.py").unlink()
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "retire tool"], check=True)

    triples = [(f"s{i}", "ordinary", ["tools/retired_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, _rows(*triples))), encoding="utf-8")

    status, reason = check.evaluate(repo, ledger)

    assert status == 0
    assert "0 uncovered single-label candidate(s)" in reason
    assert "1 retired path(s) skipped (not in the HEAD tree): tools/retired_tool.py" in reason


def test_evaluate_keeps_candidates_when_the_head_tree_is_unreadable(monkeypatch, tmp_path):
    """Without a readable HEAD tree the check reports every candidate, not a filtered list."""
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, _rows(*triples))), encoding="utf-8")

    status, reason = check.evaluate(tmp_path, ledger)

    assert status == 0
    assert "1 uncovered single-label candidate(s)" in reason
    assert "HEAD tree unreadable, no retired path was skipped" in reason
    assert "tools/new_tool.py=ordinary" in reason


def test_evaluate_reports_every_candidate_not_just_the_first_five(monkeypatch, tmp_path):
    triples = []
    for index in range(6):
        triples.extend((f"s{index}_{vote}", "ordinary", [f"tools/candidate_{index}.py"])
                       for vote in range(3))
    _paths(monkeypatch, triples)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, _rows(*triples))), encoding="utf-8")

    status, reason = check.evaluate(tmp_path, ledger)

    assert status == 0 and "6 uncovered" in reason
    assert "tools/candidate_5.py=ordinary (3 votes, 3 newly settled, 0 disagreements)" in reason
    assert "tools/candidate_0.py=ordinary" in reason


def test_full_ledger_audit_reads_a_rewound_commit_by_sha(monkeypatch, tmp_path):
    """A commit rewound out of refs is still auditable when its object is present."""
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    table = {sha: paths for sha, _, paths in triples}

    def changed_paths(repo, sha):
        return "fixture", table[sha]

    def git_commits(repo):
        return [{"sha": sha, "subject": "fixture", "paths": set(paths)}
                for sha, paths in list(table.items())[1:]]

    monkeypatch.setattr(check.text, "changed_paths", changed_paths)
    monkeypatch.setattr(check.text, "git_commits", git_commits)
    rows = _rows(*triples) + [dict(row, source="escalate", label=None) for row in _rows(*triples)]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 0
    assert "full ledger: 0 System 0 flips, 3 escalations settled, 0 stale, 0 missing" in reason


def test_full_ledger_audit_stays_unknown_when_rewound_commit_is_unreadable(monkeypatch, tmp_path):
    """A rewound commit whose object is gone leaves the audit UNKNOWN, not certified."""
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in (1, 2)]
    table = {sha: paths for sha, _, paths in triples}

    def changed_paths(repo, sha):
        if sha == "s0":
            raise subprocess.CalledProcessError(128, "git show")
        return "fixture", table[sha]

    def git_commits(repo):
        return [{"sha": sha, "subject": "fixture", "paths": set(paths)}
                for sha, paths in table.items()]

    monkeypatch.setattr(check.text, "changed_paths", changed_paths)
    monkeypatch.setattr(check.text, "git_commits", git_commits)
    rows = _rows(*triples) + [{"sha": "s0", "source": "escalate", "label": None}]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger, min_rows=2)
    assert status == 2 and "full-ledger audit" in reason and "1 missing" in reason


def test_evaluate_is_unknown_when_full_ledger_audit_has_a_missing_row(monkeypatch, tmp_path):
    triples = [(f"s{i}", "ordinary", ["tools/new_tool.py"]) for i in range(3)]
    _paths(monkeypatch, triples)
    rows = _rows(*triples) + [dict(row, source="escalate", label=None) for row in _rows(*triples)]
    rows.append({"sha": "gone", "source": "escalate", "label": None})
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    status, reason = check.evaluate(tmp_path, ledger)
    assert status == 2 and "full-ledger audit" in reason and "1 missing" in reason


def test_escalation_replay_counts_settled_rows_and_their_outcomes():
    commits = {"a": ("fixture", ["tools/network_view.py"]),
               "b": ("fixture", ["tools/network_view.py"]),
               "c": ("fixture", ["tools/unruled.py"])}
    rows = [{"sha": "a", "source": "escalate", "label": None, "outcome": "followed"},
            {"sha": "b", "source": "escalate", "label": None, "outcome": "clean"},
            {"sha": "c", "source": "escalate", "label": None, "outcome": "followed"},
            {"sha": "a", "source": "system1", "label": "ordinary"}]
    counts = check.escalation_replay(rows, commits)
    # The residual row's outcome is counted too: without it a rule looks better
    # than it is by dropping the hard escalations it still leaves to a mind.
    assert counts == {"settled": 2, "followed": 1, "scored": 2, "residual": 1, "missing": 0,
                      "residual_scored": 1, "residual_followed": 1,
                      "paired": 0, "agree": 0, "invalid_pairs": 0}


def test_escalation_replay_counts_mind_paired_agreement():
    commits = {"a": ("fixture", ["tools/unruled.py"]), "b": ("fixture", ["tools/unruled.py"])}
    rows = [{"sha": "a", "source": "escalate", "label": None,
             "proposed_label": "ordinary", "final_label": "ordinary"},
            {"sha": "b", "source": "escalate", "label": None,
             "proposed_label": "routine", "final_label": "dispatch-path"},
            {"sha": "a", "source": "escalate", "label": None}]
    counts = check.escalation_replay(rows, commits)
    assert (counts["paired"], counts["agree"], counts["residual"]) == (2, 1, 3)


def test_escalation_replay_ignores_malformed_unpaired_labels():
    rows = [
        {"sha": "a", "source": "escalate", "label": None,
         "proposed_label": "ordinary", "final_label": "ordinary"},
        {"sha": "b", "source": "escalate", "label": None,
         "proposed_label": "routine", "final_label": "  "},
        {"sha": "c", "source": "escalate", "label": None, "final_label": "ordinary"},
    ]
    counts = check.escalation_replay(rows, {sha: ("fixture", ["tools/unruled.py"])
                                            for sha in ("a", "b", "c")})
    assert (counts["paired"], counts["agree"], counts["invalid_pairs"]) == (1, 1, 2)


def test_escalation_replay_counts_an_unreadable_commit_as_missing():
    rows = [{"sha": "gone", "source": "escalate", "label": None}]
    assert check.escalation_replay(rows, {})["missing"] == 1

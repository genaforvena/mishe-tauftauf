"""The novice round's two readings and its boundary: what the score says, and when it says nothing.

The round itself is exercised by running it (``mishe novice round``); these tests pin the
verdict logic a wrong reading would mislead with: a regression, a streak that is not two in a
row, a reworded task set (a new baseline, never progress), a fix that was never retested, and
an answer the boundary cannot decode (a finding, never a run).
"""
import json

import pytest

from mishe_tauftauf import novice, novice_text


def _set(tmp_path, *tasks, goals=("do it",)):
    tasks = tasks or ({"id": "T01", "goal": goals[0], "done_when": "done",
                       "steps": [{"run": "true", "timeout": 5}]},)
    home = tmp_path / "site"
    (home / "novice").mkdir(parents=True)
    (home / "novice" / "set.json").write_text(json.dumps({"tasks": list(tasks)}), encoding="utf-8")
    return home


def _round(home, results, *, set_version=None, number=None, at=1000.0):
    path = home / "novice" / "rounds.jsonl"
    version = set_version or novice.set_version(novice.load_set(home))
    row = {"round": number or len(novice.rounds(home)) + 1, "at": at, "set": version,
           "sandbox": {"state": "ready"}, "results": results, "brief": "novice/round-001/brief.md"}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")
    return row


def _result(verdict, *, stuck=None, after_fix=False):
    return {"verdict": verdict, "stuck": stuck, "after_fix": after_fix, "steps": []}


def test_two_passes_in_a_row_read_green_and_one_reads_unknown(tmp_path):
    home = _set(tmp_path)
    _round(home, {"T01": _result("PASS")})
    assert novice.unaided_read(home, now=1000.0)["verdict"] == "UNKNOWN"
    _round(home, {"T01": _result("PASS")})
    assert novice.unaided_read(home, now=1000.0)["verdict"] == "GREEN"


def test_a_task_that_passed_and_now_fails_reads_red_with_the_stuck_step(tmp_path):
    home = _set(tmp_path)
    for _ in range(2):
        _round(home, {"T01": _result("PASS")})
    _round(home, {"T01": _result("STUCK", stuck="step 1 (mishe view): expected exit 0, got 2")})
    read = novice.unaided_read(home, now=1000.0)
    assert read["verdict"] == "RED"
    assert "T01 passed and now fails" in read["why"] and "got 2" in read["why"]


def test_a_round_after_the_fix_does_not_count_as_unaided(tmp_path):
    """A retest may show a fix works; it does not show the book teaches the way."""
    home = _set(tmp_path)
    _round(home, {"T01": _result("PASS")})
    _round(home, {"T01": _result("PASS", after_fix=True)})
    read = novice.unaided_read(home, now=1000.0)
    assert read["verdict"] == "UNKNOWN" and "T01" in read["why"]


def test_a_reworded_task_set_is_a_new_baseline_not_progress(tmp_path):
    home = _set(tmp_path)
    for _ in range(2):
        _round(home, {"T01": _result("PASS")})
    data = novice.load_set(home)
    data["tasks"][0]["goal"] = "do it differently"
    (home / "novice" / "set.json").write_text(json.dumps(data), encoding="utf-8")
    read = novice.unaided_read(home, now=1000.0)
    assert read["verdict"] == "UNKNOWN" and "no round recorded" in read["why"]


def test_a_task_still_to_do_keeps_the_score_unknown(tmp_path):
    home = _set(tmp_path, {"id": "T01", "goal": "a", "done_when": "a", "steps": [{"run": "true", "timeout": 5}]},
                {"id": "T02", "goal": "b", "done_when": "b", "steps": [{"run": "true", "timeout": 5}]})
    for _ in range(2):
        _round(home, {"T01": _result("PASS")})
    read = novice.unaided_read(home, now=1000.0)
    assert read["verdict"] == "UNKNOWN" and "still to do: T02" in read["why"]


def test_a_fix_with_no_retest_reads_red_and_a_retested_one_reads_green(tmp_path):
    home = _set(tmp_path)
    row = novice.add_finding(home, kind="docs", text="T02: the page never says which file to edit", now=1000.0)
    assert novice.findings_read(home, now=1000.0)["verdict"] == "GREEN"  # open, within its date
    with (home / "novice" / "findings.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(row, status="fixed", fixed_commit="abc1234")) + "\n")
    read = novice.findings_read(home, now=1000.0)
    assert read["verdict"] == "RED" and "never retested" in read["why"] and row["id"] in read["why"]
    with (home / "novice" / "findings.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(row, status="retested", retested_at=1100.0)) + "\n")
    assert novice.findings_read(home, now=1100.0)["verdict"] == "GREEN"


def test_an_open_finding_past_its_stated_date_reads_red(tmp_path):
    home = _set(tmp_path)
    novice.add_finding(home, kind="program", text="T04: check refuses a program after --", now=1000.0)
    read = novice.findings_read(home, now=1000.0 + novice.CHECK_BY_DAYS * 86400 + 1)
    assert read["verdict"] == "RED" and "open past its stated date" in read["why"]


def test_a_later_finding_row_keeps_the_id_and_its_date(tmp_path):
    home = _set(tmp_path)
    row = novice.add_finding(home, kind="program", task="T04", text="check refuses a program after --", now=1000.0)
    fixed = novice.add_finding(home, finding=row["id"], status="fixed", commit="abc1234", now=1100.0)
    assert fixed["id"] == row["id"] and fixed["kind"] == "program" and fixed["task"] == "T04"
    assert fixed["check_by"] == row["check_by"] and fixed["text"] == row["text"]
    assert len(novice.latest_findings(home)) == 1
    read = novice.findings_read(home, now=1100.0)
    assert read["verdict"] == "RED" and "never retested" in read["why"] and row["id"] in read["why"]
    retested = novice.add_finding(home, finding=row["id"], status="retested", now=1200.0)
    assert retested["id"] == row["id"]
    assert novice.findings_read(home, now=1200.0)["verdict"] == "GREEN"


def test_a_later_row_needs_an_existing_finding_and_a_status(tmp_path):
    home = _set(tmp_path)
    with pytest.raises(ValueError):
        novice.add_finding(home, finding="f-999", status="fixed", text="x")
    row = novice.add_finding(home, kind="docs", text="x", now=1000.0)
    with pytest.raises(ValueError):
        novice.add_finding(home, finding=row["id"], now=1000.0)


def test_no_record_is_unknown_never_a_pass(tmp_path):
    home = _set(tmp_path)
    assert novice.unaided_read(home, now=1.0)["verdict"] == "UNKNOWN"
    assert novice.findings_read(home, now=1.0)["verdict"] == "UNKNOWN"
    assert novice.unaided_read(tmp_path / "empty", now=1.0)["verdict"] == "UNKNOWN"


def test_a_set_that_cannot_run_is_named_not_silently_skipped(tmp_path):
    home = _set(tmp_path, {"id": "T1", "goal": "a", "done_when": "a", "steps": []})
    problems = novice.validate_set(novice.load_set(home))
    assert any("not T01..T99" in problem for problem in problems)


def test_an_unreadable_command_is_a_finding_not_an_execution():
    assert novice_text.decode_command("") is None
    assert novice_text.decode_command("mishe view 'gardener") is None
    assert novice_text.decode_command("./bin/mishe view gardener") == ["./bin/mishe", "view", "gardener"]


def test_run_round_marks_the_first_round_after_a_fix_in_the_row_it_persists(tmp_path, monkeypatch):
    """The round after a task's own fix must be marked in the stored row, or it counts as unaided.

    Runs ``run_round`` itself (sandbox and task runner stubbed), so the persisted row and the
    streak reader are what the duty reads, not hand-written rows.
    """
    home = _set(tmp_path)
    novice._append(home, novice.FINDINGS, {"id": "F001", "at": 1.0, "task": "T01", "step": 1,
                                           "kind": "docs", "status": "fixed",
                                           "set": novice.set_version(novice.load_set(home))})
    clone, site = tmp_path / "clone", tmp_path / "site-run"
    clone.mkdir()
    site.mkdir()
    monkeypatch.setattr(novice, "sandbox", lambda *a, **k: {"state": "ready", "head": "h", "steps": [],
                                                           "clone": clone, "site": site})
    monkeypatch.setattr(novice, "_run_task", lambda task, c, s: _result("PASS"))
    record = novice.run_round(home, now=2000.0, workspace_dir=tmp_path, refresh=True)
    assert record["results"]["T01"]["after_fix"] is True
    stored = novice.rounds(home)[-1]
    assert stored["results"]["T01"]["after_fix"] is True
    assert "first round after a fix" in (home / stored["brief"]).read_text(encoding="utf-8")
    read = novice.unaided_read(home, now=2000.0)
    assert read["verdict"] == "UNKNOWN"


def test_a_round_that_stops_running_does_not_leave_its_green_standing(tmp_path):
    """Measured 2026-12-19: with no age bound, two PASS rounds read GREEN forever after the round stopped."""
    home = _set(tmp_path)
    for _ in range(2):
        _round(home, {"T01": _result("PASS")})
    assert novice.unaided_read(home, now=1000.0)["verdict"] == "GREEN"
    stale = novice.unaided_read(home, now=1000.0 + novice.MAX_AGE + 1)
    assert stale["verdict"] == "UNKNOWN" and "is not evidence" in stale["why"]

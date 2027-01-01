"""The novice round's two readings and its boundary: what the score says, and when it says nothing.

The round itself is exercised by running it (``mishe novice round``); these tests pin the
verdict logic a wrong reading would mislead with: a regression, a streak that is not two in a
row, a reworded task set (a new baseline, never progress), a fix that was never retested, and
an answer the boundary cannot decode (a finding, never a run).
"""
import json

import pytest

from mishe_tauftauf import novice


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


def test_a_fix_awaiting_its_round_reads_green_until_the_round_fails_or_the_grace_runs_out(tmp_path):
    """A fresh fix is not stale: RED at the moment of fixing woke docs before any round could retest
    f-033 (fixed 2026-12-26 07:10Z, docs woken 07:20Z, next round after the fix had not run)."""
    home = _set(tmp_path)
    row = novice.add_finding(home, kind="docs", task="T01", text="T02: the page never says which file to edit", now=1000.0)
    assert novice.findings_read(home, now=1000.0)["verdict"] == "GREEN"  # open, within its date
    fixed = novice.add_finding(home, finding=row["id"], status="fixed", commit="abc1234", now=1000.0)
    read = novice.findings_read(home, now=1000.0 + 600)
    assert read["verdict"] == "GREEN" and "awaiting its next same-version round" in read["why"]
    # No same-version round within the grace: overdue and RED.
    read = novice.findings_read(home, now=1000.0 + novice.RETEST_GRACE + 1)
    assert read["verdict"] == "RED" and "never retested" in read["why"] and row["id"] in read["why"]
    assert "no same-version round" in read["why"]
    # A same-version round that ran the task and did not pass is RED at once.
    _round(home, {"T01": _result("STUCK")}, at=1000.0 + 1200)
    read = novice.findings_read(home, now=1000.0 + 1200)
    assert read["verdict"] == "RED" and "did not pass" in read["why"]
    # A same-version passing round retests it (``_retest``) and the reading is GREEN.
    novice._retest(home, {"T01": {"verdict": "PASS"}}, fixed["set"], 1000.0 + 1800)
    assert novice.findings_read(home, now=1000.0 + 1800)["verdict"] == "GREEN"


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
    read = novice.findings_read(home, now=1100.0 + novice.RETEST_GRACE + 1)
    assert read["verdict"] == "RED" and "never retested" in read["why"] and row["id"] in read["why"]
    retested = novice.add_finding(home, finding=row["id"], status="retested", now=1200.0)
    assert retested["id"] == row["id"]
    assert novice.findings_read(home, now=1200.0)["verdict"] == "GREEN"


def test_a_new_finding_cannot_be_created_already_fixed_without_a_task(tmp_path):
    """Measured 2026-12-26 08:05Z: novice wake 1798272221611800873 omitted --id and --task while
    marking f-033 fixed, so f-036 was created already fixed with no task and novice-findings went
    RED for docs at once ('no same-version round can match it')."""
    home = _set(tmp_path)
    with pytest.raises(ValueError, match="needs --task"):
        novice.add_finding(home, kind="docs", status="fixed", commit="abc1234",
                           text="page now says ...", now=1000.0)
    assert novice.latest_findings(home) == {}
    # A new finding with a task is still allowed and awaits its round.
    row = novice.add_finding(home, kind="docs", status="fixed", task="T01", commit="abc1234",
                             text="page now says ...", now=1000.0)
    assert novice.findings_read(home, now=1000.0)["verdict"] == "GREEN"
    assert row["task"] == "T01"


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


def test_a_validated_run_step_keeps_its_command():
    """A repair once dropped out["run"], and every step ran as a bare condition (round 4)."""
    step = novice.validate_step({"run": "./bin/mishe view gardener", "timeout": 60, "view_role": "gardener"}, "s1")
    assert step["run"] == "./bin/mishe view gardener" and step["expect"]["exit"] == 0


def test_a_misspelt_condition_is_refused_instead_of_silently_dropped():
    """A 'contians' typo once left a step passing on its exit code alone (review 2026-12-19)."""
    with pytest.raises(ValueError, match="contians"):
        novice.validate_step({"run": "true", "timeout": 5, "contians": "x"}, "s1")


def test_a_check_report_names_the_childs_exit_so_a_check_that_never_ran_is_stuck():
    step = novice.validate_step({"run": "./bin/mishe check x y", "timeout": 60, "check_exit": 2}, "s1")
    ran = "check: x y\nlaunch: ok\nexit: 2\n"
    never = "check: x y\nlaunch: failed\nexit: 127\n"
    assert novice.check(step["expect"], args=0, output=ran, root="/tmp", what="s1") == (True, "")
    ok, why = novice.check(step["expect"], args=0, output=never, root="/tmp", what="s1")
    assert not ok and "127" in why


def test_wake_would_reads_the_plans_field_not_any_held_in_the_text():
    step = novice.validate_step({"run": "mishe wake r --dry-run", "timeout": 60, "wake_would": "held"}, "s1")
    plan = '{\n  "held": null,\n  "would": "run"\n}\n'
    assert novice.check(step["expect"], args=0, output=plan, root="/tmp", what="s1")[0] is False


def test_an_unreadable_task_set_reads_unknown_and_show_does_not_crash(tmp_path):
    home = tmp_path / "site"
    (home / "novice").mkdir(parents=True)
    (home / "novice" / "set.json").write_bytes(b'\xff\xfe{"tasks": []}')
    assert novice.unaided_read(home, now=1.0)["verdict"] == "UNKNOWN"
    assert "UNKNOWN" in novice.summary(home, now=1.0)


def test_an_open_finding_with_no_date_reads_red(tmp_path):
    home = _set(tmp_path)
    path = home / "novice" / "findings.jsonl"
    path.write_text(json.dumps({"id": "f-001", "at": 1000.0, "kind": "docs", "status": "open",
                                "resolver": "docs", "text": "undated"}) + "\n", encoding="utf-8")
    read = novice.findings_read(home, now=1001.0)
    assert read["verdict"] == "RED" and "no check_by date" in read["why"]


def test_a_retest_on_a_reworded_set_does_not_close_the_fix(tmp_path):
    """A pass on a new version answers a different question than the fix it was made for.

    The fix is bound to the version current when it was recorded; a reworded set is a new
    version, and a pass there leaves the fix ``fixed`` (and the reading RED) until its own
    version passes, so a reworded task cannot quietly close it.
    """
    home = _set(tmp_path)
    old_version = novice.set_version(novice.load_set(home))
    row = novice.add_finding(home, kind="docs", task="T01", text="old wording", now=1000.0)
    fixed = novice.add_finding(home, finding=row["id"], status="fixed", commit="abc", now=1001.0)
    assert fixed["set"] == old_version
    data = novice.load_set(home)
    data["tasks"][0]["goal"] = "reworded"
    (home / "novice" / "set.json").write_text(json.dumps(data), encoding="utf-8")
    new_version = novice.set_version(data)
    assert new_version != old_version
    novice._retest(home, {"T01": {"verdict": "PASS"}}, new_version, 1100.0)
    assert novice.latest_findings(home)[row["id"]]["status"] == "fixed"
    assert novice.findings_read(home, now=1001.0 + novice.RETEST_GRACE + 1)["verdict"] == "RED"
    novice._retest(home, {"T01": {"verdict": "PASS"}}, old_version, 1001.0 + novice.RETEST_GRACE + 2)
    assert novice.latest_findings(home)[row["id"]]["status"] == "retested"


@pytest.mark.parametrize("sequence,expected", [
    (["STUCK", "PASS"], "UNKNOWN"),      # one pass after a failure is not two in a row
    (["STUCK", "PASS", "PASS"], "GREEN"),
    (["PASS", "PASS"], "GREEN"),
    (["STUCK", "STUCK"], "RED"),
    (["PASS", "STUCK"], "RED"),
])
def test_the_unaided_streak_is_a_trailing_run_of_passes(tmp_path, sequence, expected):
    home = _set(tmp_path)
    version = novice.set_version(novice.load_set(home))
    for number, verdict in enumerate(sequence, 1):
        novice._append(home, novice.ROUNDS, {"round": number, "at": 1000.0, "set": version,
                                             "sandbox": {"state": "ready"},
                                             "results": {"T01": _result(verdict, stuck="step 1")}})
    assert novice.unaided_read(home, now=1000.0)["verdict"] == expected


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


def test_a_retested_finding_does_not_mark_later_rounds_after_fix(tmp_path, monkeypatch):
    """f-030: after a finding reaches retested, the next round counts as unaided again."""
    home = _set(tmp_path)
    version = novice.set_version(novice.load_set(home))
    _round(home, {"T01": _result("PASS")})
    novice._append(home, novice.FINDINGS, {"id": "F001", "at": 1.0, "task": "T01", "step": 1,
                                           "kind": "program", "status": "fixed", "set": version})
    novice._append(home, novice.FINDINGS, {"id": "F001", "at": 2.0, "task": "T01", "step": 1,
                                           "kind": "program", "status": "retested", "set": version,
                                           "retested_on": version, "retested_at": 2.0})
    clone, site = tmp_path / "clone", tmp_path / "site-run"
    clone.mkdir()
    site.mkdir()
    monkeypatch.setattr(novice, "sandbox", lambda *a, **k: {"state": "ready", "head": "h", "steps": [],
                                                           "clone": clone, "site": site})
    monkeypatch.setattr(novice, "_run_task", lambda task, c, s: _result("PASS"))
    record = novice.run_round(home, now=2000.0, workspace_dir=tmp_path, refresh=True)
    assert record["results"]["T01"]["after_fix"] is False
    stored = novice.rounds(home)[-1]
    assert stored["results"]["T01"]["after_fix"] is False
    assert novice.unaided_read(home, now=2000.0)["verdict"] == "GREEN"


def test_a_round_that_stops_running_does_not_leave_its_green_standing(tmp_path):
    """Measured 2026-12-19: with no age bound, two PASS rounds read GREEN forever after the round stopped."""
    home = _set(tmp_path)
    for _ in range(2):
        _round(home, {"T01": _result("PASS")})
    assert novice.unaided_read(home, now=1000.0)["verdict"] == "GREEN"
    stale = novice.unaided_read(home, now=1000.0 + novice.MAX_AGE + 1)
    assert stale["verdict"] == "UNKNOWN" and "is not evidence" in stale["why"]


def test_the_sandbox_path_reaches_the_users_cargo_bin_after_the_system_path(tmp_path, monkeypatch):
    # round 8 (2026-12-19): a service PATH without ~/.cargo/bin made the sandbox's rust install
    # report "cargo not found" although rustup was installed under the user's home.
    cargo_bin = tmp_path / ".cargo" / "bin"
    cargo_bin.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    parts = novice._env(tmp_path / "site")["PATH"].split(":")
    assert parts[:2] == ["/usr/bin", "/bin"]
    assert parts[-1] == str(cargo_bin)


def test_the_sandbox_rust_build_gets_its_own_timeout_floor(tmp_path, monkeypatch):
    # round 128 (2027-01-01): the first pin carrying mishe-records' serde dependency rebuilt from
    # a fresh clone and was killed at the 180 s task-step timeout after installing 8 of 9 crates.
    home = tmp_path / "site"
    (home / "runtime" / "current").mkdir(parents=True)
    workspace = tmp_path / "work"

    class Done:
        stdout = "abc1234\n"

    monkeypatch.setattr(novice, "_git", lambda args, cwd, **kw: Done())
    seen = []

    def fake_exec(argv, *, cwd, site, timeout, shell=False):
        seen.append((argv[0], timeout))
        return 0, "ok"

    monkeypatch.setattr(novice, "_exec", fake_exec)
    made = novice.sandbox(home, workspace, timeout=30.0)
    assert made["state"] == "ready"
    assert len(seen) == 4
    build = [t for prog, t in seen if prog.endswith("install-rust-binaries.sh")]
    others = [t for prog, t in seen if not prog.endswith("install-rust-binaries.sh")]
    assert build == [novice.SANDBOX_BUILD_TIMEOUT]
    assert others == [30.0, 30.0, 30.0]

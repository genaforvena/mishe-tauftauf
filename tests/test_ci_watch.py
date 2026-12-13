import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from mishe_tauftauf import ci_watch
from mishe_tauftauf.feed import Feed


def test_failure_transition_addresses_genome_once_and_records_recovery():
    with TemporaryDirectory() as directory:
        home = Path(directory)
        failing = {"state": "fail", "sha": "a" * 40, "run": "42", "url": "https://example.test/42",
                   "detail": "completed/failure"}
        recovered = {"state": "pass", "sha": "b" * 40, "run": "43", "url": "https://example.test/43",
                     "detail": "completed/success"}
        with patch.object(ci_watch, "read", side_effect=[failing, failing, recovered]):
            ci_watch.tick(home)
            ci_watch.tick(home)
            ci_watch.tick(home)
        bodies = [entry.body for entry in Feed(home).entries()]
        assert len(bodies) == 3
        assert bodies[0].startswith("[ci] state=fail sha=" + "a" * 40)
        assert bodies[1].startswith("[dm] to=genome\nObserved CI failure")
        assert not any(body.startswith("[task]") for body in bodies)
        assert bodies[2].startswith("[ci] state=pass sha=" + "b" * 40)
        assert ci_watch.line(home).startswith("CI: PASS")


def test_queries_runs_for_exact_origin_commit_and_preserves_unavailable_state(tmp_path):
    sha = "a" * 40
    rows = [{"headSha": sha, "workflowName": "CI", "databaseId": 11, "status": "completed",
             "conclusion": "success", "url": "https://example.test/11"}]
    answers = [json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}}),
               sha, json.dumps(rows)]
    with patch.object(ci_watch, "_command", side_effect=answers) as command:
        result = ci_watch.read(tmp_path / "site")
    assert result["state"] == "pass"
    run_query = command.call_args_list[2].args
    assert run_query[:4] == ("gh", "run", "list", "--repo")
    assert run_query[4:6] == ("o/r", "--commit")
    assert run_query[6] == sha
    assert "--branch" not in run_query

    with patch.object(ci_watch, "_command", side_effect=[
            json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}}),
            sha, RuntimeError("GitHub unavailable")]):
        unavailable = ci_watch.read(tmp_path / "site")
    assert unavailable["state"] == "unknown"
    assert unavailable["detail"] == "GitHub unavailable"

    with patch.object(ci_watch, "_command", side_effect=[
            json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}}),
            sha, json.dumps([])]):
        not_started = ci_watch.read(tmp_path / "site")
    assert not_started["state"] == "pending"
    assert "no Actions run registered yet" in not_started["detail"]


def test_latest_run_per_workflow_supersedes_failed_attempt(tmp_path):
    sha = "a" * 40
    rows = [
        {"headSha": sha, "workflowName": "CI", "databaseId": 10, "status": "completed",
         "conclusion": "failure", "url": "https://example.test/10"},
        {"headSha": sha, "workflowName": "CI", "databaseId": 11, "status": "completed",
         "conclusion": "success", "url": "https://example.test/11"},
    ]
    answers = [json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}}),
               sha, json.dumps(rows)]
    with patch.object(ci_watch, "_command", side_effect=answers):
        assert ci_watch.read(tmp_path / "site")["state"] == "pass"
    rows.append({"headSha": sha, "workflowName": "Security", "databaseId": 12,
                 "status": "completed", "conclusion": "failure", "url": "https://example.test/12"})
    with patch.object(ci_watch, "_command", side_effect=[answers[0], sha, json.dumps(rows)]):
        result = ci_watch.read(tmp_path / "site")
        assert result["state"] == "fail"
        assert result["run"] == "12"


def test_candidate_ci_requires_named_push_workflow_and_exact_origin(tmp_path):
    sha = "a" * 40
    metadata = json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}})
    rows = [dict(headSha=sha, workflowName="CI", databaseId=10, status="completed",
                 conclusion="failure", url="https://example.test/10", event="push", headBranch="candidate"),
            dict(headSha=sha, workflowName="CI", databaseId=11, status="completed",
                 conclusion="success", url="https://example.test/11", event="pull_request", headBranch="candidate")]
    with patch.object(ci_watch, "_command", side_effect=[metadata, json.dumps(rows)]) as command:
        result = ci_watch.read(tmp_path / "site", workspace=tmp_path, sha=sha, branch="candidate",
                              repository="https://github.com/o/r.git", required_workflows=("CI",))
    assert result["state"] == "fail"
    assert command.call_args_list[0].args[3] == "https://github.com/o/r.git"
    assert "push" in command.call_args_list[1].args
    rows[0]["workflowName"] = "Other"
    rows[0]["conclusion"] = "success"
    with patch.object(ci_watch, "_command", side_effect=[metadata, json.dumps(rows)]):
        result = ci_watch.read(tmp_path / "site", workspace=tmp_path, sha=sha, branch="candidate",
                              required_workflows=("CI",))
    assert result["state"] == "unknown"


def test_tick_never_runs_obsolete_delivery_scheduler(tmp_path):
    from mishe_tauftauf import delivery
    result = dict(state="pass", sha="a" * 40, run="1", url="https://example.test/1", detail="completed/success")
    with patch.object(ci_watch, "read", return_value=result), patch.object(delivery, "check_all") as maintenance:
        ci_watch.tick(tmp_path, check_deliveries=False)
        maintenance.assert_not_called()
        assert ci_watch.latest(tmp_path)["state"] == "pass"
        assert len(Feed(tmp_path).entries()) == 1
        ci_watch.tick(tmp_path)
        maintenance.assert_not_called()
        assert len(Feed(tmp_path).entries()) == 1


def test_command_retries_one_transient_transport_failure(monkeypatch):
    attempts = []

    def flaky(argv, **kwargs):
        attempts.append(argv)
        if len(attempts) == 1:
            raise OSError("connection reset by peer")
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(ci_watch.subprocess, "run", flaky)
    monkeypatch.setattr(ci_watch.time, "sleep", lambda _seconds: None)
    assert ci_watch._command("gh", "repo", "view") == "ok"
    assert len(attempts) == 2


def test_command_retries_nonzero_gh_transport_exit(monkeypatch):
    attempts = []

    def flaky(argv, **kwargs):
        attempts.append(argv)
        if len(attempts) == 1:
            return subprocess.CompletedProcess(
                argv, 1, stdout="", stderr='Post "https://api.github.com/graphql": EOF')
        return subprocess.CompletedProcess(argv, 0, stdout='{"nameWithOwner": "o/r"}\n', stderr="")

    monkeypatch.setattr(ci_watch.subprocess, "run", flaky)
    monkeypatch.setattr(ci_watch.time, "sleep", lambda _seconds: None)
    assert ci_watch._command("gh", "repo", "view") == '{"nameWithOwner": "o/r"}'
    assert len(attempts) == 2


def test_command_gives_up_after_bounded_attempts(monkeypatch):
    attempts = []

    def dead(argv, **kwargs):
        attempts.append(argv)
        raise OSError("network is unreachable")

    monkeypatch.setattr(ci_watch.subprocess, "run", dead)
    monkeypatch.setattr(ci_watch.time, "sleep", lambda _seconds: None)
    with pytest.raises(OSError):
        ci_watch._command("gh", "run", "list")
    assert len(attempts) == ci_watch._COMMAND_ATTEMPTS


def test_read_still_reports_unknown_when_transport_stays_down(tmp_path, monkeypatch):
    def dead(argv, **kwargs):
        raise OSError("network is unreachable")

    monkeypatch.setattr(ci_watch.subprocess, "run", dead)
    monkeypatch.setattr(ci_watch.time, "sleep", lambda _seconds: None)
    result = ci_watch.read(tmp_path / "site")
    assert result["state"] == "unknown"
    assert result["detail"] == "network is unreachable"


def _run(sha, workflow, database, status, conclusion, branch="main", event="push"):
    return {"headSha": sha, "workflowName": workflow, "databaseId": database, "status": status,
            "conclusion": conclusion, "url": f"https://example.test/{database}", "event": event,
            "headBranch": branch}


def test_read_completed_answers_for_the_newest_commit_whose_runs_all_finished(tmp_path):
    metadata = json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}})
    rows = [
        # newest commit: one workflow still going, one already green
        _run("b" * 40, "CI", 20, "in_progress", None),
        _run("b" * 40, "Security", 21, "completed", "success"),
        # previous commit: finished, its newest CI attempt green after an older failure, Security red
        _run("a" * 40, "CI", 9, "completed", "failure"),
        _run("a" * 40, "CI", 10, "completed", "success"),
        _run("a" * 40, "Security", 11, "completed", "failure"),
    ]
    with patch.object(ci_watch, "_command", side_effect=[metadata, json.dumps(rows)]) as command:
        result = ci_watch.read_completed(tmp_path / "site")
    assert result["state"] == "fail"
    assert result["sha"] == "a" * 40
    assert result["run"] == "11"
    run_query = command.call_args_list[1].args
    assert run_query[:3] == ("gh", "run", "list")
    assert "--commit" not in run_query
    assert run_query[run_query.index("--branch") + 1] == "main"
    assert run_query[run_query.index("--event") + 1] == "push"
    # The rows the reader keeps must be fields this query actually asks for.
    assert "databaseId" in run_query[run_query.index("--json") + 1].split(",")

    # Same rows with Security green: the newest finished commit is a pass.
    rows[-1]["conclusion"] = "success"
    with patch.object(ci_watch, "_command", side_effect=[metadata, json.dumps(rows)]):
        assert ci_watch.read_completed(tmp_path / "site")["state"] == "pass"


def test_read_completed_is_pending_while_every_run_on_the_branch_is_unfinished(tmp_path):
    metadata = json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}})
    rows = [_run("b" * 40, "CI", 20, "in_progress", None), _run("b" * 40, "Security", 21, "queued", None)]
    with patch.object(ci_watch, "_command", side_effect=[metadata, json.dumps(rows)]):
        result = ci_watch.read_completed(tmp_path / "site")
    assert result["state"] == "pending"
    assert result["detail"] == "no completed push run on main"


def test_read_completed_ignores_finished_runs_that_are_not_branch_pushes(tmp_path):
    metadata = json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}})
    rows = [
        _run("b" * 40, "CI", 20, "in_progress", None),
        # a finished pull_request run on the branch is not the branch's push result
        _run("b" * 40, "CI", 22, "completed", "failure", event="pull_request"),
        # nor is a finished push run of another branch
        _run("c" * 40, "CI", 30, "completed", "failure", branch="candidate"),
    ]
    with patch.object(ci_watch, "_command", side_effect=[metadata, json.dumps(rows)]):
        assert ci_watch.read_completed(tmp_path / "site")["state"] == "pending"

def test_cancelled_runs_are_no_verdict_not_failures():
    sha = "a" * 40
    # All cancelled (superseded by a newer push): pending, never a failure or a pass.
    cancelled = [_run(sha, "CI", 10, "completed", "cancelled")]
    assert ci_watch._state_for(cancelled, sha)["state"] == "pending"
    # A cancelled verdict beside a real pass does not block the pass.
    mixed = [_run(sha, "CI", 10, "completed", "cancelled"),
             _run(sha, "Security", 11, "completed", "success")]
    assert ci_watch._state_for(mixed, sha)["state"] == "pass"
    # A real failure beside a cancelled run still fails.
    failing = [_run(sha, "CI", 12, "completed", "cancelled"),
               _run(sha, "Security", 13, "completed", "failure")]
    assert ci_watch._state_for(failing, sha)["state"] == "fail"


def test_read_completed_skips_a_commit_whose_runs_were_all_cancelled(tmp_path):
    metadata = json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}})
    rows = [
        # newest commit: superseded, every run cancelled by the concurrency group
        _run("b" * 40, "CI", 20, "completed", "cancelled"),
        # previous commit: finished green
        _run("a" * 40, "CI", 11, "completed", "success"),
    ]
    with patch.object(ci_watch, "_command", side_effect=[metadata, json.dumps(rows)]):
        result = ci_watch.read_completed(tmp_path / "site")
    assert result["state"] == "pass"
    assert result["sha"] == "a" * 40
    # With nothing but cancelled runs on the branch, read_completed stays pending:
    # no verdict exists yet, so the caller keeps its standing value (no flapping RED).
    only_cancelled = [_run("b" * 40, "CI", 20, "completed", "cancelled")]
    with patch.object(ci_watch, "_command", side_effect=[metadata, json.dumps(only_cancelled)]):
        assert ci_watch.read_completed(tmp_path / "site")["state"] == "pending"


def test_cause_line_names_only_a_different_commit_as_the_newer_run():
    failed = {"state": "fail", "sha": "c" * 40, "run": "10", "url": "https://example/run/10"}
    # The same commit still going is not "superseded": that would name a repair that does not exist.
    same = {"state": "pending", "sha": "c" * 40, "run": "11"}
    assert "newer" not in ci_watch.cause_line(failed, superseded_by=same)
    # A pending reading for a later commit is what makes the failure superseded.
    later = {"state": "pending", "sha": "d" * 40, "run": "11"}
    line = ci_watch.cause_line(failed, superseded_by=later)
    assert "run 10 fail for " + "c" * 40 in line
    assert "newer run 11 for " + "d" * 40 + " is still going" in line
    # The line stays inside one window width, so the suffix cannot push it past the bound.
    long = dict(failed, url="https://example/" + "u" * 400)
    assert len(ci_watch.cause_line(long, superseded_by=later)) <= ci_watch.CAUSE_MAX
    assert ci_watch.cause_line(long, superseded_by=later).endswith("is still going")


def test_failed_step_names_the_broken_check_and_stays_bounded():
    jobs = {"jobs": [{"name": "core (3.12)", "conclusion": "failure", "steps": [
        {"name": "Set up job", "conclusion": "success"},
        {"name": "Lint and type ratchets", "conclusion": "failure"}]}]}
    with patch.object(ci_watch, "_command", return_value=json.dumps(jobs)) as command:
        step = ci_watch.failed_step({"run": "42", "repository": "o/r"})
    assert step == "core (3.12): Lint and type ratchets"
    assert command.call_args.args[:4] == ("gh", "run", "view", "42")
    assert command.call_args.args[-2:] == ("--json", "jobs")
    assert command.call_args.kwargs == {"attempts": 1, "timeout": 8}
    # Injected/internal readings cannot reach the network; a transport failure names nothing.
    with patch.object(ci_watch, "_command", side_effect=AssertionError("network")):
        assert ci_watch.failed_step({"run": "42"}) == ""
    with patch.object(ci_watch, "_command", side_effect=RuntimeError("gh: EOF")):
        assert ci_watch.failed_step({"run": "42", "repository": "o/r"}) == ""


def test_cause_line_keeps_the_failing_check_and_the_superseded_suffix():
    failed = {"state": "fail", "sha": "c" * 40, "run": "10", "url": "https://example/run/10",
              "step": "core (3.12): Lint and type ratchets"}
    later = {"state": "pending", "sha": "d" * 40, "run": "11"}
    line = ci_watch.cause_line(failed, superseded_by=later)
    assert "failing check: core (3.12): Lint and type ratchets" in line
    assert "newer run 11 for " + "d" * 40 + " is still going" in line
    assert len(line) <= ci_watch.CAUSE_MAX

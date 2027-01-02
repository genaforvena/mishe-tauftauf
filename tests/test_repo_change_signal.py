"""The repo-change producer reads git once, keeps per-subscriber cursors and never loses a commit."""
import json
import subprocess
from pathlib import Path

import pytest

from mishe_tauftauf import repo_change_signal as rcs
from mishe_tauftauf import signal_store as store


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def _commit(repo: Path, path: str, subject: str) -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(subject + "\n", encoding="utf-8")
    _git(repo, "add", path)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(root, "README.md", "readme")
    _commit(root, "docs/README.md", "docs readme")
    _commit(root, "src/mishe_tauftauf/alpha.py", "add alpha")
    return root


def test_area_for_maps_known_prefixes_and_marks_unknown_as_other():
    assert rcs.area_for(["src/x.py", "docs/a.md", "weird/z"]) == ["docs", "other", "src"]


def test_is_noise_drops_chore_but_keeps_behaviour_docs_change():
    assert rcs.is_noise({"subject": "chore: bump", "areas": ["src"]})
    assert not rcs.is_noise({"subject": "docs: name the path", "areas": ["docs"]})
    assert rcs.is_noise({"subject": "fix thing", "areas": ["other"]})


def test_is_noise_does_not_take_pin_prefixed_checks_for_pin_bumps():
    # `pin\b` matched the word `pin` at the start of `pin-lag:`/`pin-delivery:`, so a
    # checks-only commit to a live detector was filed internal-only and left pub's and
    # docs' detail views without its docs answer (2026-12-19 2aa0e7886).
    assert not rcs.is_noise({"subject": "pin-lag: name the gate a waiting lag waits on",
                            "areas": ["docs", "tests", "tools"]})
    assert rcs.is_noise({"subject": "pin: bump the runtime", "areas": ["other"]})


def test_parse_log_drops_torn_records_and_reads_trailers():
    sha = "a" * 40
    text = (f"\x1e{sha}\x1ffix: thing\x1fbody\n\nMishe-Role: system1\x1d\n"
            "\nsrc/a.py\ndocs/b.md\n"
            "\x1etorn-without-sha\x1fsubject\x1f\n\ndocs/c.md\n")
    commits = rcs.parse_log(text)
    assert [c["sha"] for c in commits] == [sha]
    assert commits[0]["paths"] == ["src/a.py", "docs/b.md"]
    assert commits[0]["trailers"] == {"Mishe-Role": "system1"}


def test_rev_range_starts_at_oldest_cursor_so_pub_is_not_starved(repo):
    first = _git(repo, "rev-parse", "HEAD")
    second = _commit(repo, "src/mishe_tauftauf/beta.py", "add beta")
    # pub is behind (first), docs is ahead (second): the range must include the commit after first.
    assert rcs.rev_range(repo, [first, second], 50) == [f"{first}..HEAD"]
    assert rcs.rev_range(repo, [second, first], 50) == [f"{first}..HEAD"]
    assert rcs.rev_range(repo, [None, second], 50) == ["HEAD", "--max-count=50"]


def test_pub_cursor_behind_docs_still_sees_the_commits_it_missed(repo):
    pub_cursor = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "src/mishe_tauftauf/beta.py", "add beta")
    docs_cursor = _commit(repo, "docs/recovery.md", "docs: add recovery note")
    commits = rcs.read_log(repo, rcs.rev_range(repo, [pub_cursor, docs_cursor], 50))
    report = rcs.build_report(commits, {"pub": pub_cursor, "docs": docs_cursor}, docs_cursor,
                              repo_root=repo)
    assert report["subscribers"]["pub"]["count"] == 2   # beta and the docs note
    assert report["subscribers"]["docs"]["count"] == 0  # docs consumed up to its own cursor


def test_produce_publishes_head_and_advances_only_the_named_cursor(tmp_path, repo):
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    report = rcs.produce(home, repo, now=1_000_000.0)
    assert report["summary"]["commits"] == 3   # the fixture's three commits, no cursor yet
    detail = json.loads((home / "signals" / "repo-change.detail").read_text(encoding="utf-8"))
    assert detail["head"] == report["head"]
    cursors = rcs.read_cursors(home)
    assert cursors == {}  # nothing consumed yet: a fresh subscriber sees the tail
    rcs.produce(home, repo, wake="docs", now=1_000_001.0)
    assert rcs.read_cursors(home) == {"docs": report["head"]}
    assert (home / "signals" / "repo-change-cursors.json").exists()


def test_registered_ack_command_advances_the_subscriber_cursor(tmp_path, repo):
    import shlex
    from mishe_tauftauf import signal_store
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    rcs.produce(home, repo, now=1_000_000.0)
    ack = signal_store.registry(home)["repo-change"]["ack"]
    command = (ack.replace("{home}", str(home)).replace("{repo}", str(repo)).replace("{role}", "docs"))
    # Run exactly the command the dossier gives the subscriber: no separate hand-written call.
    assert rcs.main(shlex.split(command)[5:]) == 0
    assert rcs.read_cursors(home) == {"docs": rcs.head_sha(repo)}


def test_ack_keeps_the_delta_the_reader_was_woken_for(tmp_path, repo):
    """The ack runs before the reader opens the detail; it must not rewrite that delta as consumed.

    2026-12-19 02:33Z the reading said ``docs_new 3``; the 02:34Z ack of the same commits said 0
    in both the detail and the reason, so the woken reader saw an empty delta.
    """
    from mishe_tauftauf import signal_store
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    rcs.write_cursors(home, {"docs": _git(repo, "rev-parse", "HEAD")})
    _commit(repo, "src/mishe_tauftauf/beta.py", "add beta")
    _commit(repo, "docs/recovery.md", "docs: add recovery note")
    rcs.produce(home, repo, now=1_000_000.0)
    before = signal_store.recorded(home, rcs.SIGNAL)["reason"]
    assert before["docs_new"] == 2
    rcs.produce(home, repo, wake="docs", now=1_000_060.0)
    detail = json.loads((home / "signals" / "repo-change.detail").read_text(encoding="utf-8"))
    assert [c["subject"] for c in detail["subscribers"]["docs"]["new"]] == [
        "add beta", "docs: add recovery note"]
    assert signal_store.recorded(home, rcs.SIGNAL)["reason"]["docs_new"] == 2
    rcs.produce(home, repo, now=1_000_120.0)                        # consumed: the next delta is empty
    detail = json.loads((home / "signals" / "repo-change.detail").read_text(encoding="utf-8"))
    assert detail["summary"]["docs_new"] == 0

def test_resolver_ack_exits_cleanly_and_moves_no_cursor(tmp_path, repo):
    """A declared resolver (system1) receives the same ack command; it must not fail or move a cursor."""
    import shlex
    from mishe_tauftauf import signal_store
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    rcs.produce(home, repo, now=1_000_000.0)
    ack = signal_store.registry(home)["repo-change"]["ack"]
    command = ack.replace("{home}", str(home)).replace("{repo}", str(repo)).replace("{role}", "system1")
    assert rcs.main(shlex.split(command)[5:]) == 0
    assert "system1" not in rcs.read_cursors(home)


def test_ack_registration_preserves_the_duty_policy(repo):
    from mishe_tauftauf import arm, duties, owed, producers, signal_store

    home = repo / ".site"
    store.register(home, "budget", max_age=10 ** 9, subscribers=[])
    store.observe(home, "budget", "GREEN", now=1_000_000.0, source="t")
    source = Path(__file__).resolve().parents[1]
    duty = next(item for item in duties.declared(repo, home, source=source)
                if item["name"] == rcs.SIGNAL)
    producers.load(home, python="python3", declared=[duty])
    declared = signal_store.registry(home)[rcs.SIGNAL]
    now = 1_000_000.0
    producers.repo_change(home, now=now)
    registered = signal_store.registry(home)[rcs.SIGNAL]
    assert registered["ack"]
    assert registered == {**declared, "ack": registered["ack"]}

    now += duty["every"]
    producers.repo_change(home, now=now)
    assert signal_store.registry(home)[rcs.SIGNAL] == registered
    role = "docs"      # the repo-change resolver since 2026-11-21 (system1 wakes on repo-change-system1)
    owed.advance(home, role, owed.check(home, role, now=now))

    deadline = now + declared["max_age"]
    assert signal_store.read(home, rcs.SIGNAL, now=deadline).state == "OK"
    assert signal_store.read(home, rcs.SIGNAL, now=deadline + 1).state == "UNKNOWN"
    assert owed.check(home, role, now=deadline + 1).reasons == []
    started = []

    def start(role_name):
        started.append(role_name)
        return True

    assert arm.due(home, now=deadline + 1, scheduler=lambda _: None, roles=[role],
                   starter=start) == [rcs.SIGNAL]
    assert signal_store.recorded(home, rcs.SIGNAL)["state"] == "UNKNOWN"
    assert started == [role]
    assert owed.check(home, role, now=deadline + 1).reasons == [f"signal:{rcs.SIGNAL}"]

def test_unreadable_repo_raises_so_the_caller_can_observe_unknown(tmp_path):
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    with pytest.raises(Exception):
        rcs.produce(home, tmp_path / "not-a-repo", now=1.0)


def test_produce_refuses_nonexistent_home_without_creating_it(tmp_path, repo):
    """A mistyped --home must not become a stray site home: refuse before mkdir."""
    home = tmp_path / "typo-home"
    with pytest.raises(FileNotFoundError):
        rcs.produce(home, repo, now=1.0)
    assert not home.exists()


def test_main_nonexistent_home_exits_3_without_creating_it(tmp_path, repo, capsys):
    home = tmp_path / "typo-home"
    assert rcs.main(["--home", str(home), "--repo", str(repo)]) == 3
    assert not home.exists()
    assert "UNKNOWN" in capsys.readouterr().err


def test_builtin_on_a_non_repo_observes_unknown_not_green(tmp_path, monkeypatch):
    from mishe_tauftauf import producers, signal_store

    site = tmp_path / "not-a-checkout" / ".site"
    (site / "signals").mkdir(parents=True)
    seen = []
    monkeypatch.setattr(signal_store, "observe_unknown",
                        lambda home, name, **kw: seen.append((name, kw["reason"])))
    monkeypatch.setattr(signal_store, "observe",
                        lambda *a, **kw: pytest.fail("a failed read must never observe a value"))
    assert producers.repo_change(site, now=1.0) is None
    assert seen and seen[0][0] == "repo-change"
    assert seen[0][1]  # the reason names the failing git call


def test_named_path_covers_behaviour_paths_outside_src():
    # duties.json and tools/checks changed behaviour in c5d47a63/e5b7a219 but got no doc naming
    # when only src/*.py was checked; README-style docs and tests are not behaviour paths.
    assert rcs.named_path("src/mishe_tauftauf/budget_producer.py")
    assert rcs.named_path("duties.json")
    assert rcs.named_path("tools/delivery_view.py")
    assert rcs.named_path("checks/wake-waste.py")
    assert not rcs.named_path("docs/outer-windows.md")
    assert not rcs.named_path("tests/test_duties.py")


def test_pub_signal_wakes_only_on_reader_meaningful_commits(tmp_path, repo):
    """Controlled drill: an internal-only commit must not wake pub; a reader-meaningful one must."""
    from mishe_tauftauf import signal_store
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    rcs.produce(home, repo, now=1_000_000.0)
    rcs.produce(home, repo, wake="pub", now=1_000_001.0)        # pub reads; nothing meaningful owed
    rev_before = signal_store.rev(home, rcs.PUB_SIGNAL)
    value_before = signal_store.recorded(home, rcs.PUB_SIGNAL)["value"]
    assert signal_store.registry(home)[rcs.PUB_SIGNAL]["subscribers"] == ["pub"]

    _commit(repo, "tools/bump.py", "chore: bump the tool")       # internal-only noise
    report = rcs.produce(home, repo, now=1_000_002.0)
    assert report["subscribers"]["pub"]["count"] == 1
    assert signal_store.rev(home, rcs.PUB_SIGNAL) == rev_before
    assert signal_store.recorded(home, rcs.PUB_SIGNAL)["value"] == value_before
    assert signal_store.rev(home, rcs.SIGNAL) > 0                  # the raw signal still moved for docs

    meaningful = _commit(repo, "src/mishe_tauftauf/beta.py", "fix: beta reads the cursor")
    rcs.produce(home, repo, now=1_000_003.0)
    assert signal_store.rev(home, rcs.PUB_SIGNAL) == rev_before + 1
    assert signal_store.recorded(home, rcs.PUB_SIGNAL)["value"] == meaningful[:12]


def test_pub_signal_turns_unknown_when_git_cannot_be_read(tmp_path, repo):
    from mishe_tauftauf import signal_store
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    rcs.produce(home, repo, now=1_000_000.0)
    # Ack pub so the only commits are already seen; then add an internal-only commit so the
    # next produce has no reader-meaningful verdict.
    rcs.produce(home, repo, wake="pub", now=1_000_001.0)
    _commit(repo, "tools/bump.py", "chore: bump tool")
    report = rcs.produce(home, repo, now=1_000_002.0)
    assert rcs.pub_verdict(report) is None
    rcs.observe_unknown_all(home, "git unreadable", now=1_000_003.0)
    assert signal_store.read(home, rcs.PUB_SIGNAL, now=1_000_003.0).state == "UNKNOWN"
    assert signal_store.read(home, rcs.SIGNAL, now=1_000_003.0).state == "UNKNOWN"

    # Recovery: git readable again but no new reader-meaningful commit. The signal must become a
    # well-formed OK reading ("none", not malformed OK+None). Recovery is an edge (UNKNOWN->OK),
    # not a meaningful-commit verdict.
    rcs.produce(home, repo, now=1_000_004.0)
    rec = signal_store.recorded(home, rcs.PUB_SIGNAL)
    assert rec["state"] == "OK"
    assert rec["value"] == "none"
    assert rec["reason"]["pub_meaningful"] is False



def test_docs_only_commits_do_not_wake_pub_but_stay_in_its_detail(repo):
    pub_cursor = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/recovery.md", "docs: add recovery note")
    only_docs = _git(repo, "rev-parse", "HEAD")
    commits = rcs.read_log(repo, rcs.rev_range(repo, [pub_cursor], 50))
    report = rcs.build_report(commits, {"pub": pub_cursor}, only_docs, repo_root=repo)
    assert report["subscribers"]["pub"]["count"] == 1                   # visible in the detail view
    assert rcs.pub_verdict(report) is None                              # but pub owes no read
    code = _commit(repo, "src/mishe_tauftauf/gamma.py", "add gamma")
    commits = rcs.read_log(repo, rcs.rev_range(repo, [pub_cursor], 50))
    report = rcs.build_report(commits, {"pub": pub_cursor}, code, repo_root=repo)
    assert rcs.pub_verdict(report) == code                              # a code commit still wakes it
    mixed = {"sha": "m", "subject": "add thing", "areas": ["docs", "src"], "internal_only": False}
    assert rcs.docs_only(mixed) is False and rcs.docs_only({"areas": ["docs"]}) is True and rcs.docs_only({"areas": []}) is False


def test_system1_wakes_only_for_code_commits_and_the_value_holds_on_docs_only_commits(tmp_path, repo):
    from mishe_tauftauf import signal_store
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    code = _commit(repo, "src/mishe_tauftauf/delta.py", "add delta")
    rcs.produce(home, repo, now=1_000_000.0)
    first = signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)
    assert first["value"] == code[:12] and signal_store.registry(home)[rcs.SYSTEM1_SIGNAL]["subscribers"] == ["system1"]
    _commit(repo, "docs/note.md", "docs: add a note")
    _commit(repo, "tests/test_only.py", "add a test")
    rcs.produce(home, repo, now=1_000_100.0)
    again = signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)
    assert again["value"] == first["value"] and again.get("event") == first.get("event")   # no new value, no edge
    newer = _commit(repo, "tools/new_tool.py", "add tool")
    rcs.produce(home, repo, now=1_000_200.0)
    assert signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)["value"] == newer[:12]


def test_system1_verdict_picks_the_newest_code_commit_and_none_without_one():
    commits = [{"sha": "a" * 40, "areas": ["src"], "internal_only": False},
               {"sha": "b" * 40, "areas": ["docs"], "internal_only": False},
               {"sha": "c" * 40, "areas": ["tests"], "internal_only": False},
               {"sha": "d" * 40, "areas": ["duties"], "internal_only": True}]
    assert rcs.system1_verdict({"commits": commits}) == "a" * 40
    assert rcs.system1_verdict({"commits": commits[1:3]}) is None


def test_system1_verdict_skips_a_detector_or_test_only_commit():
    # checks/ is the tools area, so area alone would wake system1 for a detector edit.
    detector = {"sha": "e" * 40, "areas": ["tools"], "internal_only": False,
                "paths": ["checks/inotify-headroom.py", "tests/test_inotify_headroom.py"]}
    mixed = {"sha": "f" * 40, "areas": ["tools"], "internal_only": False,
             "paths": ["checks/inotify-headroom.py", "tools/house_view.py"]}
    no_paths = {"sha": "g" * 40, "areas": ["tools"], "internal_only": False}
    documented = {"sha": "h" * 40, "areas": ["tools", "docs", "tests"], "internal_only": False,
                  "paths": ["checks/system1-rung-candidates.py", "tests/test_rung.py", "docs/decision-rungs.md"]}
    assert rcs.system1_verdict({"commits": [detector]}) is None
    assert rcs.system1_verdict({"commits": [documented]}) is None
    assert rcs.system1_verdict({"commits": [detector, mixed]}) == "f" * 40
    assert rcs.system1_verdict({"commits": [no_paths]}) == "g" * 40


def test_system1_signal_is_held_while_decision_rung_is_unfunded_and_publishes_on_funding(tmp_path, repo):
    from mishe_tauftauf import signal_store
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)

    def budget(balance, observed_at, state="FRESH"):
        path = home / "engine" / "budget.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"routerai": {"decision": {
            "balance": balance, "state": state, "observed_at": observed_at}}}), encoding="utf-8")

    now = 1_000_000.0
    budget(1.0, now)
    first = _commit(repo, "src/mishe_tauftauf/delta.py", "add delta")
    rcs.produce(home, repo, now=now)
    assert signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)["value"] == first[:12]

    budget(-0.00084, now + 600)
    _commit(repo, "src/mishe_tauftauf/epsilon.py", "add epsilon")
    rcs.produce(home, repo, now=now + 600)
    reading = signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)
    assert reading["value"] == first[:12] and reading["event"] == first   # no edge for the held commit
    # .seen was not refreshed by the held run, so the reading ages out to UNKNOWN.
    assert signal_store.read(home, rcs.SYSTEM1_SIGNAL,
                             now=now + rcs.MAX_AGE_S + 1).state == signal_store.UNKNOWN

    third = _commit(repo, "tools/new_tool.py", "add tool")
    rcs.produce(home, repo, now=now + 700)
    assert signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)["value"] == first[:12]

    budget(1.0, now + 800)
    rcs.produce(home, repo, now=now + 800)
    funded = signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)
    assert funded["value"] == third[:12] and funded["event"] == third   # newest accumulated commit
    assert signal_store.read(home, rcs.SYSTEM1_SIGNAL, now=now + 800).state == signal_store.OK


def test_decision_rung_gate_fails_open_on_stale_or_unreadable_budget(tmp_path, repo):
    from mishe_tauftauf import signal_store
    home = tmp_path / "home"
    (home / "signals").mkdir(parents=True)
    path = home / "engine" / "budget.json"
    path.parent.mkdir(parents=True, exist_ok=True)

    now = 1_000_000.0
    first = _commit(repo, "src/mishe_tauftauf/zeta.py", "add zeta")
    path.write_text(json.dumps({"routerai": {"decision": {
        "balance": -0.00084, "state": "FRESH", "observed_at": now - 3600}}}), encoding="utf-8")
    assert rcs.decision_rung_unfunded(home, now=now) is False          # stale evidence
    rcs.produce(home, repo, now=now)
    assert signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)["value"] == first[:12]

    second = _commit(repo, "src/mishe_tauftauf/eta.py", "add eta")
    path.write_text(json.dumps({"routerai": {"decision": {
        "balance": -0.00084, "state": "STALE", "observed_at": now}}}), encoding="utf-8")
    assert rcs.decision_rung_unfunded(home, now=now) is False          # non-FRESH
    rcs.produce(home, repo, now=now + 1)
    assert signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)["value"] == second[:12]

    third = _commit(repo, "src/mishe_tauftauf/theta.py", "add theta")
    path.write_text("{not json", encoding="utf-8")
    assert rcs.decision_rung_unfunded(home, now=now) is False
    rcs.produce(home, repo, now=now + 2)
    assert signal_store.recorded(home, rcs.SYSTEM1_SIGNAL)["value"] == third[:12]


def test_decision_rung_unfunded_uses_the_router_balance_threshold(tmp_path):
    home = tmp_path / "home"
    path = home / "engine" / "budget.json"
    path.parent.mkdir(parents=True)
    now = 1_000_000.0

    def check(row):
        path.write_text(json.dumps({"routerai": {"decision": row}}), encoding="utf-8")
        return rcs.decision_rung_unfunded(home, now=now)

    assert check({"balance": -0.00084, "state": "FRESH", "observed_at": now}) is True
    assert check({"balance": 0.099, "state": "FRESH", "observed_at": now}) is True
    assert check({"balance": 0.1, "state": "FRESH", "observed_at": now}) is False
    assert check({"balance": True, "state": "FRESH", "observed_at": now}) is False
    assert check({"balance": -1, "state": "FRESH", "observed_at": None}) is False


def test_checks_and_tests_only_commits_do_not_wake_pub_either():
    assert rcs.docs_only({"paths": ["checks/a.py", "docs/b.md", "tests/test_a.py"], "areas": ["tools", "docs", "tests"]}) is True
    assert rcs.docs_only({"paths": ["checks/a.py", "tools/house_view.py"], "areas": ["tools"]}) is False   # a view is reader-facing
    assert rcs.docs_only({"paths": ["src/mishe_tauftauf/x.py", "docs/b.md"], "areas": ["src", "docs"]}) is False
    assert rcs.docs_only({"areas": ["docs"]}) is True and rcs.docs_only({"areas": ["tools"]}) is False

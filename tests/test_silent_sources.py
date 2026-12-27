"""silent-sources: no declared source stays forgotten while it is silent.

Ilya 2026-12-10: the Note3 body app stopped on 2026-10-14, a duty went RED, and
nobody acted for 56 days. These cases pin the escalation this check adds on top
of signal-coverage: a source past its bound names its owner; a RED or UNKNOWN
unanswered for three days with no disposition is a stand-alone cause; past seven
days the operator is named; a site-only unit script and a never-woken resolver
are listed; and an unreadable registry is UNKNOWN, never GREEN.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "silent_sources", Path(__file__).parent.parent / "checks" / "silent-sources.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 10_000_000.0
MAX_AGE = 1800.0
DAY = 24 * 3600


def site(tmp_path, registry=None, *, with_registry=True):
    sigdir = tmp_path / "signals"
    sigdir.mkdir(parents=True, exist_ok=True)
    if with_registry:
        (sigdir / "registry.json").write_text(json.dumps(registry or {}))
    return tmp_path, sigdir


def entry(max_age=MAX_AGE, subscribers=("steward",), registered_at=NOW - 3600, wake_on="change"):
    return {"max_age": max_age, "subscribers": list(subscribers),
            "registered_at": registered_at, "wake_on": wake_on}


def observed(sigdir, name, value="GREEN", *, at=NOW - 60, state="OK", seen=None):
    (sigdir / f"{name}.json").write_text(json.dumps(
        {"event": None, "observed_at": at, "reason": "", "rev": 1, "source": "test",
         "state": state, "value": value}))
    stamp = seen if seen is not None else at
    (sigdir / f"{name}.seen").touch()
    os.utime(sigdir / f"{name}.seen", (stamp, stamp))


def no_units(monkeypatch, tmp_path):
    """A readable systemctl with no failed units, and an empty unit directory."""
    monkeypatch.setenv("MISHE_SYSTEMCTL_BIN", "/bin/true")
    unit_dir = tmp_path / "units"
    unit_dir.mkdir(exist_ok=True)
    return unit_dir


def repo_with(tmp_path, duties):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "duties.json").write_text(json.dumps({"duties": duties}))
    return repo


def run(home, sigdir, repo, unit_dir):
    return mod.run(home, NOW, repo=repo, sigdir=sigdir, unit_dir=unit_dir)


def test_unreadable_registry_is_unknown_never_green(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, with_registry=False)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert code == 3 and report["verdict"] == "UNKNOWN"


def test_controlled_stale_source_is_red_with_age_and_owner(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"body-stream": entry(max_age=3600, subscribers=("senses",))})
    observed(sigdir, "body-stream", value="UNKNOWN", state="UNKNOWN",
             at=NOW - 2 * DAY, seen=NOW - 2 * DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert code == 2
    cause = next(c for c in report["causes"] if c.startswith("silent: body-stream"))
    assert "48.0 h ago" in cause and "bound 1.0 h" in cause and "owner senses" in cause


def test_fresh_source_is_green(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"body-stream": entry()})
    observed(sigdir, "body-stream")
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert code == 0 and report["verdict"] == "GREEN"
    assert report["counts"]["ok"] == 1


def test_never_observed_past_grace_is_silent(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"orphan": entry(registered_at=NOW - 10 * MAX_AGE)})
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert code == 2
    assert any(c.startswith("silent: orphan never observed") for c in report["causes"])


def test_detail_newer_than_seen_says_the_producer_runs(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"body-stream": entry()})
    observed(sigdir, "body-stream", value="UNKNOWN", state="UNKNOWN",
             at=NOW - 2 * DAY, seen=NOW - 2 * DAY)
    (sigdir / "body-stream.detail").write_text("ran")
    os.utime(sigdir / "body-stream.detail", (NOW - 60, NOW - 60))
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    cause = next(c for c in report["causes"] if c.startswith("silent: body-stream"))
    assert "producer runs and the input is missing" in cause

def test_unreadable_reading_with_fresh_stamp_is_never_ok(tmp_path, monkeypatch):
    # A fresh .seen over a NAME.json that does not parse must not count as a healthy
    # source: the check cannot see its state, so the verdict is RED, not GREEN.
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"body-stream": entry()})
    (sigdir / "body-stream.json").write_text("{not json")
    (sigdir / "body-stream.seen").touch()
    os.utime(sigdir / "body-stream.seen", (NOW - 60, NOW - 60))
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert code == 2
    assert report["counts"]["ok"] == 0
    assert report["counts"]["unreadable"] == 1
    assert any(c.startswith("unreadable: body-stream") for c in report["causes"])


def _dispose(home, name, *, created, ttl=10 * DAY, kind="known"):
    from mishe_tauftauf import dispositions
    return dispositions.set_disposition(home, name, kind, "senses", "test evidence",
                                        ttl=ttl, now=created)


def test_red_unanswered_three_days_without_disposition_is_a_cause(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=DAY)})
    observed(sigdir, "camera", value="RED", at=NOW - 3.5 * DAY, seen=NOW - 60)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    cause = next(c for c in report["causes"] if c.startswith("unanswered: camera"))
    assert "3.5 d unanswered" in cause and "owner steward" in cause
    assert "operator" not in cause


def test_red_unanswered_seven_days_escalates_to_the_operator_once(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=DAY)})
    observed(sigdir, "camera", value="RED", at=NOW - 8 * DAY, seen=NOW - 60)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    causes = [c for c in report["causes"] if c.startswith("unanswered: camera")]
    assert len(causes) == 1 and "escalate to the operator" in causes[0]
    assert report["counts"]["operator"] == 1


def test_disposition_answers_an_old_red(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=DAY)})
    observed(sigdir, "camera", value="RED", at=NOW - 3.5 * DAY, seen=NOW - 60)
    _dispose(home, "camera", created=NOW - DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert not any(c.startswith("unanswered: camera") for c in report["causes"])


def test_disposition_older_than_the_turn_does_not_answer(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=DAY)})
    observed(sigdir, "camera", value="RED", at=NOW - 3.5 * DAY, seen=NOW - 60)
    _dispose(home, "camera", created=NOW - 4 * DAY, ttl=20 * DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert any(c.startswith("unanswered: camera") for c in report["causes"])


def test_ordinary_ignored_bound_belongs_to_signal_coverage(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=MAX_AGE)})
    observed(sigdir, "camera", value="RED", at=NOW - 2 * DAY, seen=NOW - 60)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert not any(c.startswith("unanswered: camera") for c in report["causes"])
    assert any(n.startswith("camera:") for n in report["detail"].splitlines())


def test_disposition_younger_than_three_days_is_not_called_missing(tmp_path, monkeypatch):
    """A live answer under the 3-day escalation must not be reported as no disposition.

    disk-budget, 2026-12-14: its RED turn was 12-12 05:40Z, health answered it at 08:44Z
    until 14:44Z, yet the note said "56.1 h unanswered, no disposition" because the
    2*max_age branch did not test the answer.
    """
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=MAX_AGE)})
    observed(sigdir, "camera", value="RED", at=NOW - 2 * DAY, seen=NOW - 60)
    _dispose(home, "camera", created=NOW - DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert not any(n.startswith("camera:") and "no disposition" in n
                   for n in report["detail"].splitlines())



def test_verdict_coverage_answers_a_same_word_red_after_a_new_turn(tmp_path, monkeypatch):
    """A coverage=verdict answer older than the RED turn still answers a repeated word.

    Live 2026-12-19 21:33Z: large-load-gate had an active 12:05Z verdict-coverage
    answer, but silent-sources compared its original turn and printed "no disposition".
    """
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=MAX_AGE, wake_on="state")})
    observed(sigdir, "camera", value="RED", at=NOW - 2 * DAY, seen=NOW - 60)
    from mishe_tauftauf import dispositions
    dispositions.set_disposition(home, "camera", "known", "senses", "repeat RED",
                                 ttl=10 * DAY, now=NOW - 3 * DAY, coverage="verdict")
    (home / "cursors").mkdir()
    (home / "cursors" / "senses.json").write_text(json.dumps(
        {"owed_at": {"camera": [NOW - 4 * DAY, "RED", "old reason"]}}))
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    lines = report["detail"].splitlines()
    assert not any(n.startswith("camera:") and "no disposition" in n for n in lines)
    # Past the three-day unanswered bound the same active answer is named instead of the RED cause.
    observed(sigdir, "camera", value="RED", at=NOW - 4 * DAY, seen=NOW - 60)
    dispositions.set_disposition(home, "camera", "known", "senses", "repeat RED",
                                 ttl=10 * DAY, now=NOW - 5 * DAY, coverage="verdict")
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert not any(c.startswith("unanswered: camera") for c in report["causes"])
    assert any(n.startswith("camera: RED dispositioned known by senses until")
               for n in report["detail"].splitlines())


def test_verdict_coverage_does_not_answer_a_new_verdict_word(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=MAX_AGE, wake_on="state")})
    observed(sigdir, "camera", value="UNKNOWN", state="UNKNOWN", at=NOW - 2 * DAY, seen=NOW - 60)
    from mishe_tauftauf import dispositions
    dispositions.set_disposition(home, "camera", "known", "senses", "answered RED",
                                 ttl=10 * DAY, now=NOW - 3 * DAY, coverage="verdict")
    (home / "cursors").mkdir()
    (home / "cursors" / "senses.json").write_text(json.dumps(
        {"owed_at": {"camera": [NOW - 4 * DAY, "RED", "old reason"]}}))
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    lines = report["detail"].splitlines()
    assert any(n.startswith("camera: UNKNOWN") and "no disposition" in n for n in lines)


def test_dispositioned_silent_source_stays_a_cause_with_its_answer_named(tmp_path, monkeypatch):
    """Silence is a delivery fact: an answer annotates the silent cause, never suppresses it.

    Live 2026-12-14: budget-claude/budget-opencode-go/household-phones/rssi-motion were
    all dispositioned yet printed as bare silent causes, while signal-coverage already
    suppressed its own bound for them — demoting here would have flipped this check
    GREEN over 70-267 h unobserved sources.
    """
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=MAX_AGE)})
    observed(sigdir, "camera", value="UNKNOWN", at=NOW - 2 * DAY, seen=NOW - 2 * DAY)
    _dispose(home, "camera", created=NOW - DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert code == 2
    cause = next(c for c in report["causes"] if c.startswith("silent: camera"))
    assert "dispositioned known by senses" in cause and "still silent" in cause
    assert report["counts"]["silent"] == 1


def test_disposition_before_the_last_observation_does_not_annotate_silence(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=MAX_AGE)})
    observed(sigdir, "camera", value="UNKNOWN", at=NOW - 2 * DAY, seen=NOW - 2 * DAY)
    _dispose(home, "camera", created=NOW - 4 * DAY, ttl=20 * DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    cause = next(c for c in report["causes"] if c.startswith("silent: camera"))
    assert "dispositioned" not in cause


def edges(sigdir, name, rows):
    """Append (at, value, state) history rows; the reading itself is what `observed` stored."""
    with open(sigdir / "edges.jsonl", "a", encoding="utf-8") as handle:
        for at, value, state in rows:
            handle.write(json.dumps({"name": name, "at": at, "value": value, "state": state}) + "\n")


def test_disposition_after_the_turn_but_before_the_newest_edge_annotates_silence(tmp_path, monkeypatch):
    """The silence is answered against the incident's turn, not the newest repeated edge.

    Live 2026-12-18 23:57Z: household-phones' answer (18:34Z) landed after its UNKNOWN
    incident's turn (16 Dec 19:12Z) but before the newest repeated-UNKNOWN edge (19:58Z),
    so the cause named no owner answer while a source with an older observation was
    annotated. turn_at already returns the run's oldest UNKNOWN; the silent branch
    passed the raw observation instead.
    """
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"camera": entry(max_age=MAX_AGE)})
    observed(sigdir, "camera", value="UNKNOWN", state="UNKNOWN",
             at=NOW - 2 * DAY, seen=NOW - 2 * DAY)
    edges(sigdir, "camera", [(NOW - 10 * DAY, "GREEN", "OK"),
                             (NOW - 5 * DAY, "UNKNOWN", "UNKNOWN"),
                             (NOW - 2 * DAY, "UNKNOWN", "UNKNOWN")])
    _dispose(home, "camera", created=NOW - 3 * DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    cause = next(c for c in report["causes"] if c.startswith("silent: camera"))
    assert "dispositioned known by senses" in cause



def test_declared_unknown_ages_by_its_reading_not_its_stamp(tmp_path, monkeypatch):
    """A producer that declares its input UNKNOWN leaves .seen alone; that is not silence.

    Live 2026-12-17: household-phones read UNKNOWN with observed_at 10 h old while its
    stamp was 35 h old, and the cause said "last observed 35.0 h ago" — overstating the
    silence by 25 h and pointing a reader at the wrong failure.
    """
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"phones": entry(max_age=3600)})
    observed(sigdir, "phones", value="UNKNOWN", state="UNKNOWN", at=NOW - 3600, seen=NOW - 2 * DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert not any(c.startswith("silent: phones") for c in report["causes"])
    assert report["counts"]["silent"] == 0
    assert any("stamp is 48.0 h old but its reading was observed 1.0 h ago" in n
               for n in report["detail"].splitlines())


def test_declared_unknown_past_its_own_age_is_still_silent(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"phones": entry(max_age=3600)})
    observed(sigdir, "phones", value="UNKNOWN", state="UNKNOWN", at=NOW - 2 * DAY, seen=NOW - 3 * DAY)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    cause = next(c for c in report["causes"] if c.startswith("silent: phones"))
    assert "48.0 h ago" in cause and "72.0 h old" in cause

def test_site_only_unit_script_is_listed(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"body-stream": entry()})
    observed(sigdir, "body-stream")
    script = home / "spatial" / "work" / "sampler.py"
    script.parent.mkdir(parents=True)
    script.write_text("")
    (unit_dir / "mishe-sampler.service").write_text(
        f"[Service]\nExecStart=/usr/bin/python3 {script} --interval 60\n")
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert f"mishe-sampler.service runs {script}" in report["detail"]


def test_never_woken_resolver_is_a_cause(tmp_path, monkeypatch):
    unit_dir = no_units(monkeypatch, tmp_path)
    home, sigdir = site(tmp_path, {"body-stream": entry()})
    observed(sigdir, "body-stream")
    wakes = home / "wakes"
    wakes.mkdir()
    (wakes / "wake-senses-1794292138860000000.prompt.md").write_text("")
    code, report = run(home, sigdir,
                       repo_with(tmp_path, [{"name": "a", "resolver": "senses"},
                                             {"name": "b", "resolver": "nobody"}]), unit_dir)
    assert any(c.startswith("never-woken: duty b registers resolver nobody") for c in report["causes"])
    assert not any("resolver senses" in c for c in report["causes"])


def test_failed_unit_of_this_plant_is_silent(tmp_path, monkeypatch):
    home, sigdir = site(tmp_path, {"body-stream": entry()})
    observed(sigdir, "body-stream")
    unit_dir = tmp_path / "units"
    unit_dir.mkdir()
    fake = tmp_path / "systemctl"
    fake.write_text("#!/bin/sh\necho 'mishe-producer-body.service loaded failed failed x'\n"
                    "echo 'tgft-producer-body.service loaded failed failed x'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("MISHE_SYSTEMCTL_BIN", str(fake))
    monkeypatch.setattr(mod, "_unit_last_activity", lambda unit, now: NOW - 3600)
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    units = [c for c in report["causes"] if c.startswith("silent: mishe-producer-body.service")]
    assert len(units) == 1
    assert not any("tgft" in c for c in report["causes"])


def test_unreadable_systemctl_is_a_note_not_assumed_empty(tmp_path, monkeypatch):
    unit_dir = tmp_path / "units"
    unit_dir.mkdir()
    monkeypatch.setenv("MISHE_SYSTEMCTL_BIN", "/nonexistent-systemctl")
    home, sigdir = site(tmp_path, {"body-stream": entry()})
    observed(sigdir, "body-stream")
    code, report = run(home, sigdir, repo_with(tmp_path, []), unit_dir)
    assert "unit state unmeasured" in report["detail"]

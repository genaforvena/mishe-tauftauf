"""The tracked delivery cadence: its timing gate starts one promotion, and it never starts one from inside a wake."""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "delivery-cadence.py"

spec = importlib.util.spec_from_file_location("delivery_cadence", CHECK)
cadence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cadence)

PIN = "a" * 40
HEAD = "b" * 40


def test_starts_when_the_pin_trails_a_settled_head():
    start, reason = cadence.should_start(PIN, HEAD, newest_at=1000.0, last=None, now=2000.0)
    assert start and reason == "deliver"


def test_waits_while_the_newest_commit_is_fresh():
    start, reason = cadence.should_start(PIN, HEAD, newest_at=9990.0, last=None, now=10000.0)
    assert not start and "< 60s" in reason


def test_does_nothing_when_the_pin_is_head():
    start, reason = cadence.should_start(HEAD, HEAD, newest_at=0.0, last=None, now=10000.0)
    assert not start and "pin is HEAD" in reason


def test_pin_is_head_still_starts_when_a_dead_retry_authorizes_it():
    # 2026-12-15 f4a4e1f9: the promotion of HEAD flipped the pin, then died
    # before confirming activation. pin == HEAD must not latch forever when
    # run() proved that newest promotion dead.
    start, reason = cadence.should_start(HEAD, HEAD, newest_at=0.0, last=(HEAD, 1000.0),
                                         now=10000.0, refused=True)
    assert start and reason == "deliver"


def test_does_not_retry_an_attempted_head_before_the_retry_bound():
    last = (HEAD, 9900.0)
    start, reason = cadence.should_start(PIN, HEAD, newest_at=0.0, last=last, now=10000.0)
    assert not start and "wait for HEAD to move" in reason
    start, _ = cadence.should_start(PIN, HEAD, newest_at=0.0, last=(PIN, 9900.0), now=10000.0)
    assert start, "a different sha than the one attempted is not blocked"
    start, _ = cadence.should_start(PIN, HEAD, newest_at=0.0, last=last, now=9900.0 + cadence.RETRY_S + 1)
    assert start, "an old attempt past the retry bound is retried"

def test_retries_a_head_whose_promotion_was_refused_without_effect():
    last = (HEAD, 9900.0)
    start, reason = cadence.should_start(PIN, HEAD, newest_at=0.0, last=last,
                                         now=10000.0, refused=True)
    assert start and reason == "deliver"


def test_newest_promotion_refused_reads_only_the_newest_record(tmp_path):
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    old = releases / f"{HEAD}-1.json"
    old.write_text(json.dumps({"sha": HEAD, "phase": "delivery-busy", "created_at": 9901.0}))
    assert cadence._newest_promotion_refused(tmp_path, HEAD, 9900.0, 10000.0) is True
    new = releases / f"{HEAD}-2.json"
    new.write_text(json.dumps({"sha": HEAD, "phase": "checking", "created_at": 9999.0}))
    os.utime(new, (2_000_000_000, 2_000_000_000))
    assert cadence._newest_promotion_refused(tmp_path, HEAD, 9900.0, 10000.0) is False
    new.write_text("[]")
    os.utime(new, (2_000_000_000, 2_000_000_000))
    assert cadence._newest_promotion_refused(tmp_path, HEAD, 9900.0, 10000.0) is False


def test_latch_aborted_promotion_of_head_authorizes_retry_when_latch_clears(tmp_path):
    # 2026-12-26 a46bf349c: containment latch at 01:55Z made the probe condition-skipped and the
    # restore fail (phase UNKNOWN), and the cadence parked the pin for RETRY_S after the latch cleared.
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    record = releases / f"{HEAD}-1.json"
    record.write_text(json.dumps({
        "sha": HEAD, "phase": "UNKNOWN", "created_at": 9900.0,
        "failure": "root-fs probe mishe-dual-probe.service condition-skipped held by the host containment latch 'tripped'",
        "rollback_error": "arm consumer start was condition-skipped: the host containment guard is latched",
    }))
    assert cadence._newest_promotion_latch_aborted(
        tmp_path, HEAD, 9800.0, 10000.0, retry=30, latched=lambda: False) is True
    assert cadence._newest_promotion_latch_aborted(
        tmp_path, HEAD, 9800.0, 9910.0, retry=30, latched=lambda: False) is False, "settle bound"
    assert cadence._newest_promotion_latch_aborted(
        tmp_path, HEAD, 9901.0, 10000.0, retry=30, latched=lambda: False) is False, "predates the attempt"
    assert cadence._newest_promotion_latch_aborted(
        tmp_path, HEAD, 9800.0, 10000.0, retry=30, latched=lambda: True) is False, "latch still set"
    record.write_text(json.dumps({
        "sha": HEAD, "phase": "UNKNOWN", "created_at": 9900.0,
        "failure": "functional probe failed: bad sample",
    }))
    assert cadence._newest_promotion_latch_aborted(
        tmp_path, HEAD, 9800.0, 10000.0, retry=30, latched=lambda: False) is False, "not a condition skip"


def test_newest_promotion_dead_past_bound_authorizes_retry(tmp_path):
    # 2026-12-13 d326a898: reboot left a RUNNING record; RETRY_S parked the pin 3h.
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / f"{HEAD}-1.json").write_text(json.dumps(
        {"sha": HEAD, "phase": "waiting-for-wakes", "created_at": 1000.0,
         "waiting_since": 1000.0, "activation_hold_s": 3600.0}))
    assert cadence._newest_promotion_dead(tmp_path, HEAD, 900.0, 10000.0,
                                          promote_is_live=lambda r: False) is True
    assert cadence._newest_promotion_dead(tmp_path, HEAD, 900.0, 10000.0,
                                          promote_is_live=lambda r: True) is False
    assert cadence._newest_promotion_dead(tmp_path, HEAD, 900.0, 10000.0,
                                          promote_is_live=lambda r: None) is False
    assert cadence._newest_promotion_dead(tmp_path, HEAD, 900.0, 2000.0,
                                          promote_is_live=lambda r: False) is False


def test_check_failed_promotion_of_head_authorizes_a_retry_only_after_the_bound(tmp_path):
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    record = releases / f"{HEAD}-1.json"
    record.write_text(json.dumps({"sha": HEAD, "phase": "check-failed", "created_at": 9900.0}))
    # Inside the retry bound the whole suite is not re-run every tick.
    assert cadence._newest_promotion_check_failed(tmp_path, HEAD, 9800.0, 9999.0, retry=300) is False
    assert cadence._newest_promotion_check_failed(tmp_path, HEAD, 9800.0, 10000.0, retry=100) is True
    # A different sha's failure, or a failure predating the attempt, is not this launch's.
    assert cadence._newest_promotion_check_failed(tmp_path, "c" * 40, 9800.0, 20000.0, retry=300) is False
    assert cadence._newest_promotion_check_failed(tmp_path, HEAD, 9901.0, 20000.0, retry=300) is False
    # A later attempt supersedes the failure.
    later = releases / f"{HEAD}-2.json"
    later.write_text(json.dumps({"sha": HEAD, "phase": "delivered", "created_at": 10001.0}))
    os.utime(later, (2_000_000_000, 2_000_000_000))
    assert cadence._newest_promotion_check_failed(tmp_path, HEAD, 9800.0, 20000.0, retry=300) is False


def test_check_failed_retry_stops_after_the_attempt_budget(tmp_path):
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    first = releases / f"{HEAD}-1.json"
    first.write_text(json.dumps({"sha": HEAD, "phase": "check-failed", "created_at": 9800.0}))
    # The default budget allows one re-check after the failure is old enough.
    assert cadence.CHECK_FAILED_ATTEMPTS == 1
    assert cadence._newest_promotion_check_failed(tmp_path, HEAD, 9700.0, 10100.0,
                                                  retry=100) is True

    # A second failed check is deterministic, so the default budget leaves it.
    second = releases / f"{HEAD}-2.json"
    second.write_text(json.dumps({"sha": HEAD, "phase": "check-failed", "created_at": 9900.0}))
    assert cadence._newest_promotion_check_failed(tmp_path, HEAD, 9700.0, 10100.0,
                                                  retry=100) is False

    # A deliberately larger budget still has the documented count semantics.
    assert cadence._newest_promotion_check_failed(tmp_path, HEAD, 9700.0, 10100.0,
                                                  retry=100, attempts=2) is True


def test_run_retries_a_check_failed_head_after_the_bound(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [])
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0, "started", ""))
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / f"{HEAD}-1.json").write_text(json.dumps({
        "sha": HEAD, "phase": "check-failed", "created_at": 9900.0,
    }))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 9800 started\n")
    # Inside the shorter check-failed bound: the failed sha is not retried.
    assert cadence.run(tmp_path, tmp_path, now=9900 + 60) == 0
    assert launched == []
    assert "wait for HEAD to move" in capsys.readouterr().out
    # Past it: one fresh promotion of the same sha.
    assert cadence.run(tmp_path, tmp_path, now=9900 + cadence.CHECK_FAILED_RETRY_S) == 0
    assert len(launched) == 1


def test_run_repromotes_head_when_its_activation_died_unconfirmed(monkeypatch, tmp_path, capsys):
    # 2026-12-15 f4a4e1f9: pin == HEAD, newest record activating/activated
    # False, process dead past its bound. The cadence must relaunch HEAD
    # itself (TARGET_SHA == pin), not wait for HEAD to move.
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: HEAD)
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [])
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_pin_lag", lambda: type("L", (), {"promote_is_live": staticmethod(lambda r: False)})())
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": HEAD, "rev-list": "0"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    def fake_run(*a, **k):
        launched.append((a, k))
        return subprocess.CompletedProcess(a, 0, "started", "")
    monkeypatch.setattr(cadence.subprocess, "run", fake_run)
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / f"{HEAD}-1.json").write_text(json.dumps({
        "sha": HEAD, "phase": "activating", "activated": False,
        "created_at": 1000.0, "activation_started_at": 1100.0, "activation_hold_s": 3600.0,
    }))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 900 started\n")
    assert cadence.run(tmp_path, tmp_path, now=10000.0) == 0
    assert len(launched) == 1, "a dead unconfirmed activation at HEAD must relaunch, not latch"
    assert launched[0][1]["env"]["TARGET_SHA"] == HEAD


def test_run_skips_inside_a_wake_without_anything(monkeypatch):
    called = []
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-1")
    monkeypatch.setattr(cadence, "gate_running", lambda home: called.append("gate") or "")
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: called.append("run"))
    assert cadence.run(Path("."), Path("."), now=0.0) == 0
    assert called == [], "nothing is inspected or started from inside a wake"


def test_run_does_not_start_a_promotion_when_the_pin_is_head(monkeypatch):
    def fake_git(repo, *args):
        out = HEAD + "\n" if args[:1] == ("rev-parse",) else "0\n"
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: HEAD)
    monkeypatch.setattr(cadence, "_git", fake_git)
    started = []
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: started.append(a))
    assert cadence.run(Path("."), Path("."), now=0.0) == 0
    assert started == [], "the installed promotion is not started when the pin already names HEAD"


def test_missing_delivery_launcher_reports_unknown_and_does_not_suppress_retry(monkeypatch, tmp_path):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    assert cadence.run(tmp_path, tmp_path, now=10000) == 3
    assert not (tmp_path / "delivery-cadence.last").exists()


def test_failed_delivery_launcher_reports_unknown(monkeypatch, tmp_path):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "launch failed"))
    assert cadence.run(tmp_path, tmp_path, now=10000) == 3


def test_uncertain_launch_remains_unknown_during_retry_bound(monkeypatch, tmp_path):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "launch failed"))
    assert cadence.run(tmp_path, tmp_path, now=10000) == 3
    assert cadence.run(tmp_path, tmp_path, now=10001) == 3


def test_timed_out_launcher_preserves_uncertain_attempt(monkeypatch, tmp_path):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 120)
    monkeypatch.setattr(cadence.subprocess, "run", timeout)
    assert cadence.run(tmp_path, tmp_path, now=10000) == 3
    assert cadence._read_state(tmp_path) == (HEAD, 10000, "unknown")
    assert cadence.run(tmp_path, tmp_path, now=10001) == 3


def test_successful_launcher_records_started_attempt(monkeypatch, tmp_path):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "started", ""))
    assert cadence.run(tmp_path, tmp_path, now=10000) == 0
    assert cadence._read_state(tmp_path) == (HEAD, 10000, "started")


def test_launcher_is_handed_the_checked_head_as_target(monkeypatch, tmp_path):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    seen = {}
    def fake_run(argv, **kwargs):
        seen["env"] = kwargs["env"]
        return subprocess.CompletedProcess(argv, 0, "started", "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    monkeypatch.setattr(cadence.subprocess, "run", fake_run)
    assert cadence.run(tmp_path, tmp_path, now=10000) == 0
    assert seen["env"]["TARGET_SHA"] == HEAD

@pytest.mark.parametrize("launcher_exit", [0, 1])
def test_run_retries_a_delivery_busy_refusal_only_once(monkeypatch, tmp_path, capsys, launcher_exit):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [])
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launcher = tmp_path / "bin" / "mishe-deliver"
    launcher.parent.mkdir()
    launcher.write_text(f"#!/bin/sh\necho 'launcher called'\nexit {launcher_exit}\n")
    launcher.chmod(0o755)
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / f"{HEAD}-123.json").write_text(json.dumps({
        "sha": HEAD, "phase": "delivery-busy", "created_at": 9950.0,
    }))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 9900 started\n")
    expected_code = 0 if launcher_exit == 0 else 3
    expected_status = "started" if launcher_exit == 0 else "unknown"
    assert cadence.run(tmp_path, tmp_path, now=10000) == expected_code
    assert "launcher called" in capsys.readouterr().out
    assert cadence._read_state(tmp_path) == (HEAD, 10000, expected_status)

    assert cadence.run(tmp_path, tmp_path, now=10001) == expected_code
    output = capsys.readouterr().out
    assert "launcher called" not in output
    assert "wait for HEAD to move" in output
    if launcher_exit:
        assert "previous launch outcome remains unknown" in output
    assert cadence._read_state(tmp_path) == (HEAD, 10000, expected_status)


def test_gate_sees_a_delivery_request_holding_admission(monkeypatch, tmp_path):
    """A consumed request runs its suite in the consumer's own process with admission held.

    The 2026-11-18 06:13:55Z promotion (record 56262f54-1794982435362421925) was started
    by mishe-wake@genome.service, so no argv or moving-pin-delivery unit named it; only
    work/delivery-admission.json existed for its whole check stage.
    """
    monkeypatch.setattr(cadence, "_units_running", lambda: "")
    monkeypatch.setattr(cadence, "_running", lambda cmd: False)
    assert cadence.gate_running(tmp_path) == "", "no admission and no unit: the cadence may start"
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "delivery-admission.json").write_text("{}")
    assert "delivery request holds admission" in cadence.gate_running(tmp_path), \
        "the cadence would start a second promotion beside a live one, and the reason names the request"


def test_gate_sees_a_release_advance_started_outside_its_unit(monkeypatch, tmp_path):
    """`mishe-promote`'s promote-head.sh execs release advance, so a hand-run one is seen."""
    monkeypatch.setattr(cadence, "_units_running", lambda: "")
    proc = subprocess.Popen(
        ["bash", "-c", 'exec -a "python -m mishe_tauftauf release advance" sleep 30'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            if cadence.gate_running(tmp_path):
                break
            time.sleep(0.05)
        assert "release advance" in cadence.gate_running(tmp_path), \
            "the cadence would start a second promotion beside a live one, and the reason names the process"
    finally:
        proc.kill()
        proc.wait()


def test_gate_names_the_sibling_target_and_sha_from_the_release_advance_argv(monkeypatch, tmp_path):
    """A held gate names which plant and commit the matching process is promoting.

    2026-12-26: main's pre-promotion wait reached 42 min behind a sibling's
    ``release advance`` while the journal said only "a process matches ...",
    so the wait could not be attributed to the sibling from the cadence line.
    """
    proc_argv = ("/usr/bin/python3 -m mishe_tauftauf release advance --repo /r "
                 "--sync-repo /home/example/bssh --sha 626fecc41d1a9996")
    monkeypatch.setattr(cadence, "_units_running", lambda: "")
    monkeypatch.setattr(cadence, "_running", lambda cmd: "release advance" in " ".join(cmd))
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, proc_argv + "\n", ""))
    reason = cadence.gate_running(tmp_path)
    assert "release advance" in reason
    assert "target /home/example/bssh" in reason
    assert "sha 626fecc4" in reason


def test_gate_sees_a_sibling_plant_delivery_unit(monkeypatch, tmp_path):
    """tgft's prefixed transient unit must block main's cadence (and vice versa).

    2026-12-12: main `moving-pin-delivery-231127` and tgft
    `tgft-moving-pin-delivery-231203` ran their whole-suite check stages at
    once, pushing memory PSI some avg60 to ~61. Both plants share one user
    manager, so the gate pattern must match a sibling plant's prefixed unit,
    not only this plant's unprefixed name.
    """
    seen = []

    def fake_units_running():
        seen.append(cadence.RUNNING_UNITS)
        return "tgft-moving-pin-delivery-123"

    monkeypatch.setattr(cadence, "_admission_held", lambda home: False)
    monkeypatch.setattr(cadence, "_running", lambda cmd: False)
    monkeypatch.setattr(cadence, "_units_running", fake_units_running)
    assert "*-moving-pin-delivery-*" in cadence.RUNNING_UNITS
    assert "tgft-moving-pin-delivery-123" in cadence.gate_running(tmp_path), \
        "a sibling plant's running delivery must block this cadence, named in the reason"


def test_gate_without_pgrep_says_it_could_not_check(monkeypatch, tmp_path):
    """A missing pgrep must read as "could not rule out", never as a free gate.

    ``_running`` returns False both when no process matches and when the command
    could not start, so without ``shutil.which`` a host with no pgrep would skip
    every tick silently while the cadence signal stayed GREEN.
    """
    monkeypatch.setattr(cadence, "_admission_held", lambda home: False)
    monkeypatch.setattr(cadence, "_running", lambda cmd: False)
    monkeypatch.setattr(cadence, "_units_running", lambda: "")
    monkeypatch.setattr(cadence.shutil, "which", lambda name: None)
    assert "could not rule out a running promotion" in cadence.gate_running(tmp_path)
    monkeypatch.setattr(cadence.shutil, "which", lambda name: "/usr/bin/pgrep")
    assert cadence.gate_running(tmp_path) == "", "pgrep present and nothing running: the gate is free"

def test_should_defer_only_to_an_earlier_served_sibling():
    """Longest-waiting fairness: yield only when a sibling was served strictly earlier."""
    assert cadence.should_defer(2000.0, [1000.0]) == 1000.0
    assert cadence.should_defer(1000.0, [2000.0]) is None
    assert cadence.should_defer(1000.0, [1000.0]) is None, "equal stamps never both defer"
    assert cadence.should_defer(None, [1000.0]) is None, "never served is longest-waiting"
    assert cadence.should_defer(2000.0, []) is None, "no sibling evidence, no deferral"
    assert cadence.should_defer(3000.0, [2000.0, 1000.0]) == 1000.0

def test_sibling_last_served_counts_a_served_sibling_trailing_its_head(tmp_path, monkeypatch):
    """A served sibling's pin IS its last-served sha; trailing is pin vs HEAD.

    2026-12-13: tgft launched 11:29/11:51/12:13Z while main (served 10:45Z)
    waited, because `_sibling_last_served` required pin != last-served sha --
    impossible after a successful serve, so fairness never fired.
    """
    sibling = tmp_path / "sibling"
    (sibling / "runtime").mkdir(parents=True)
    (sibling / "bin").mkdir(parents=True)
    (sibling / "bin" / "mishe-deliver").write_text("#!/bin/sh\nexec /home/mesh-home/mishe-tauftauf/.mishe-tauftauf/bin/mishe-deliver \"$@\"\n")
    (sibling / "bin" / "mishe-deliver").chmod(0o755)
    (sibling / "runtime" / "current").symlink_to(sibling / f"releases/{PIN}")
    (sibling / "delivery-cadence.last").write_text(f"{PIN} 1111.0 started\n")
    repo = tmp_path / "repo"
    monkeypatch.setattr(cadence, "_sibling_cadences", lambda: [(sibling.resolve(), repo)])
    monkeypatch.setattr(cadence, "_git", lambda r, *a: subprocess.CompletedProcess(
        a, 0, HEAD if a[:2] == ("rev-parse", "HEAD") else "0", ""))
    assert cadence._sibling_last_served(tmp_path) == [1111.0], "pin trails HEAD: sibling is waiting"
    # At HEAD the sibling is not waiting and must not be deferred to.
    monkeypatch.setattr(cadence, "_git", lambda r, *a: subprocess.CompletedProcess(
        a, 0, PIN if a[:2] == ("rev-parse", "HEAD") else "0", ""))
    assert cadence._sibling_last_served(tmp_path) == []
    # Own home is never its own sibling, however spelled.
    monkeypatch.setattr(cadence, "_git", lambda r, *a: subprocess.CompletedProcess(
        a, 0, HEAD if a[:2] == ("rev-parse", "HEAD") else "0", ""))
    assert cadence._sibling_last_served(sibling) == []
    assert cadence._sibling_last_served(sibling.resolve()) == []


def test_sibling_last_served_treats_never_served_trailing_sibling_as_due(tmp_path, monkeypatch):
    """A sibling trailing HEAD with no cadence state is longest-waiting (epoch 0).

    2026-12-25: four sibling plants had no delivery-cadence.last; main promoted
    near-continuously and the old filter returned no stamp for them, so fairness
    never fired and their pins stayed 10d stale.
    """
    sibling = tmp_path / "sibling"
    (sibling / "runtime").mkdir(parents=True)
    (sibling / "runtime" / "current").symlink_to(sibling / f"releases/{PIN}")
    (sibling / "bin").mkdir(parents=True)
    (sibling / "bin" / "mishe-deliver").write_text("#!/bin/sh\nexec /home/mesh-home/mishe-tauftauf/.mishe-tauftauf/bin/mishe-deliver \"$@\"\n")
    (sibling / "bin" / "mishe-deliver").chmod(0o755)
    repo = tmp_path / "repo"
    monkeypatch.setattr(cadence, "_sibling_cadences", lambda: [(sibling.resolve(), repo)])
    monkeypatch.setattr(cadence, "_git", lambda r, *a: subprocess.CompletedProcess(
        a, 0, HEAD if a[:2] == ("rev-parse", "HEAD") else "0", ""))
    assert cadence._sibling_last_served(tmp_path) == [0.0], "never-served trailing sibling is due"
    # A state file that exists but is not a usable started record is the same case.
    (sibling / "delivery-cadence.last").write_text("garbage\n")
    assert cadence._sibling_last_served(tmp_path) == [0.0]
    # Once the sibling is at HEAD it is not waiting, even with no state.
    monkeypatch.setattr(cadence, "_git", lambda r, *a: subprocess.CompletedProcess(
        a, 0, PIN if a[:2] == ("rev-parse", "HEAD") else "0", ""))
    assert cadence._sibling_last_served(tmp_path) == []

def test_run_defers_one_tick_to_a_longer_waiting_sibling(monkeypatch, tmp_path, capsys):
    """tgft served earlier and still trailing: main defers once, then proceeds."""
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [900.0])
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0, "started", ""))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 1000 started\n")
    assert cadence.run(tmp_path, tmp_path, now=20000) == 0
    assert launched == [], "the recently served plant yields the free slot"
    assert "deferring one tick" in capsys.readouterr().out
    assert cadence.run(tmp_path, tmp_path, now=20600) == 0
    assert len(launched) == 1, "the deferral is spent: next tick proceeds (no wedge)"
def test_run_defers_past_a_spent_earliest_sibling_to_the_next_waiting_one(monkeypatch, tmp_path, capsys):
    """A spent earliest stamp must not mask a different sibling served earlier than us.

    2026-12-26: gbt's marker named bssh's stale 11:00Z stamp forever, so gbt relaunched
    at 12:37Z ahead of main's 11:31Z serve; gbt's next tick never considered main.
    """
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [900.0, 950.0, 975.0])
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0, "started", ""))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 1000 started\n")
    (tmp_path / cadence.FAIR_STATE).write_text("900.0\n", encoding="utf-8")
    for tick, expected in ((20000, 0), (20600, 0), (21200, 1)):
        assert cadence.run(tmp_path, tmp_path, now=tick) == 0
        assert len(launched) == expected, "each earlier sibling gets one deferral tick"
    spent, _ = cadence._fair_state(tmp_path)
    assert spent == {900.0, 950.0, 975.0}, "spent stamps accumulate instead of ping-ponging"


def test_fair_state_prunes_spent_stamps_no_longer_live(monkeypatch, tmp_path, capsys):
    """Stamps that no longer name a waiting sibling are dropped; the set stays bounded."""
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [900.0])
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0, "started", ""))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 1000 started\n")
    (tmp_path / cadence.FAIR_STATE).write_text('{"spent": [1.0, 2.0, 3.0], "never_claim_at": null}\n',
                                               encoding="utf-8")
    assert cadence.run(tmp_path, tmp_path, now=20000) == 0
    assert launched == []
    spent, _ = cadence._fair_state(tmp_path)
    assert spent == {900.0}, "stale stamps are pruned, only the live sibling's stamp remains"
    assert cadence.run(tmp_path, tmp_path, now=20600) == 0
    assert len(launched) == 1, "the one live stamp is spent after one deferral tick"
    spent, _ = cadence._fair_state(tmp_path)
    assert spent == {900.0}


def test_fair_state_fails_open_on_wrong_shaped_json(tmp_path):
    """Corrupt state must not raise out of run() and wedge promotions.

    A dict with a scalar `spent` (e.g. {"spent": 900}) used to raise TypeError
    on every due tick; booleans inside lists must not become 1.0 stamps.
    """
    for raw in ('{"spent": 900}', '{"spent": true}', '{"spent": "x"}',
                '{"spent": [true, "x", null]}', "true", '"str"'):
        (tmp_path / cadence.FAIR_STATE).write_text(raw + "\n", encoding="utf-8")
        spent, claim = cadence._fair_state(tmp_path)
        assert spent == set() and claim is None, raw
    (tmp_path / cadence.FAIR_STATE).write_text('{"spent": [900.0, true], "never_claim_at": 10}\n',
                                               encoding="utf-8")
    assert cadence._fair_state(tmp_path) == ({900.0}, 10.0)


def test_sibling_last_served_skips_a_sibling_without_a_launcher(tmp_path, monkeypatch):
    """A trailing sibling with no bin/mishe-deliver cannot take the slot: not waiting.

    2026-12-25: bssh trails HEAD but has no mishe-deliver; main deferred every tick
    to it and bssh's pin stayed stale. Skipping it lets main keep delivering.
    """
    sibling = tmp_path / "sibling"
    (sibling / "runtime").mkdir(parents=True)
    (sibling / "runtime" / "current").symlink_to(sibling / f"releases/{PIN}")
    repo = tmp_path / "repo"
    monkeypatch.setattr(cadence, "_sibling_cadences", lambda: [(sibling.resolve(), repo)])
    monkeypatch.setattr(cadence, "_git", lambda r, *a: subprocess.CompletedProcess(
        a, 0, HEAD if a[:2] == ("rev-parse", "HEAD") else "0", ""))
    assert cadence._sibling_last_served(tmp_path) == [], "no launcher: sibling is not waiting"


def test_run_defers_to_never_served_trailing_sibling(monkeypatch, tmp_path, capsys):
    """A trailing sibling with no cadence state is longest-waiting: bounded repeated claim."""
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [0.0])
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0, "started", ""))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 1000 started\n")
    assert cadence.run(tmp_path, tmp_path, now=20000) == 0
    assert launched == [], "a never-served sibling trailing HEAD must not be starved"
    assert "deferring one tick" in capsys.readouterr().out
    assert cadence.run(tmp_path, tmp_path, now=20600) == 0
    assert len(launched) == 1, "within the claim window this plant may proceed"
    assert cadence.run(tmp_path, tmp_path, now=21210) == 0
    assert len(launched) == 1, "after the window the never-served sibling gets another claim"


def test_run_proceeds_when_no_sibling_is_due(monkeypatch, tmp_path):
    """Unreadable sibling evidence must never wedge this plant's promotion."""
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [])
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0, "started", ""))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 1000 started\n")
    assert cadence.run(tmp_path, tmp_path, now=20000) == 0
    assert len(launched) == 1

def test_run_proceeds_when_this_plant_waited_longer_than_the_sibling(monkeypatch, tmp_path):
    """Longest-waiting wins: a plant served before the sibling must not defer to it.

    2026-12-13: main's last promotion started 11:05:32Z and tgft's at 12:13:32Z,
    yet the one-tick deferral was keyed only on the sibling being served more
    recently, so main yielded the next slot to the plant that had just been
    served. Only a sibling served strictly earlier than this plant defers it.
    """
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [18000.0])
    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0, "started", ""))
    (tmp_path / "delivery-cadence.last").write_text(f"{HEAD} 1000 started\n")
    assert cadence.run(tmp_path, tmp_path, now=20000) == 0
    assert len(launched) == 1, "this plant waited longer than the sibling: it takes the slot"
    assert not (tmp_path / cadence.FAIR_STATE).exists()


def _git_with_origin_main(rc):
    def fake_git(repo, *args):
        if args[:1] == ("rev-parse",):
            return subprocess.CompletedProcess(args, 0, HEAD + "\n", "")
        if args[:1] == ("merge-base",) and "origin/main" in args:
            return subprocess.CompletedProcess(args, rc, "", "")
        return subprocess.CompletedProcess(args, 0, "0\n", "")

    return fake_git


PUSHED = "c" * 40


def _git_with_unpushed_head(pushed):
    def fake_git(repo, *args):
        if args[:1] == ("rev-parse",):
            out = pushed if args[1:] == ("origin/main",) else HEAD
            return subprocess.CompletedProcess(args, 0, out + "\n", "")
        if args[:1] == ("merge-base",):
            return subprocess.CompletedProcess(args, 1 if "origin/main" in args else 0, "", "")
        if args[:1] == ("log",):
            return subprocess.CompletedProcess(args, 0, "0\n", "")
        if args[:1] == ("rev-list",):
            return subprocess.CompletedProcess(args, 0, "2\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    return fake_git


def test_unpushed_head_promotes_the_newest_pushed_tip(monkeypatch, tmp_path):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_git", _git_with_unpushed_head(PUSHED))
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    seen = {}

    def fake_run(argv, **kwargs):
        seen["env"] = kwargs["env"]
        return subprocess.CompletedProcess(argv, 0, "started", "")

    monkeypatch.setattr(cadence.subprocess, "run", fake_run)
    assert cadence.run(tmp_path, tmp_path, now=10000) == 0
    assert seen["env"]["TARGET_SHA"] == PUSHED, "the unpushed HEAD is never the promotion target"
    assert cadence._read_state(tmp_path) == (PUSHED, 10000, "started")


def test_unpushed_head_with_nothing_newer_pushed_does_not_launch(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_git", _git_with_unpushed_head(PIN))
    started = []
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: started.append(a))
    assert cadence.run(tmp_path, tmp_path, now=10000) == 0
    assert started == []
    assert "nothing newer is pushed" in capsys.readouterr().out


def _git_with_pushed_behind_pin(rc=0, out="0\n"):
    base = _git_with_unpushed_head(PUSHED)

    def fake_git(repo, *args):
        if args[:1] == ("rev-list",):
            return subprocess.CompletedProcess(args, rc, out, "")
        return base(repo, *args)

    return fake_git


def test_unpushed_head_behind_pin_does_not_launch(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_git", _git_with_pushed_behind_pin())
    started = []
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: started.append(a))
    assert cadence.run(tmp_path, tmp_path, now=10000) == 0
    assert started == []
    assert cadence._read_state(tmp_path) is None
    assert "holds no commit beyond pin" in capsys.readouterr().out


def test_unpushed_head_with_unreadable_ahead_count_is_unknown(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_git", _git_with_pushed_behind_pin(rc=128, out=""))
    started = []
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: started.append(a))
    assert cadence.run(tmp_path, tmp_path, now=10000) == 3
    assert started == []
    assert "promotion outcome unknown" in capsys.readouterr().out


def test_run_reports_unknown_when_origin_main_is_unreadable(monkeypatch):
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_git", _git_with_origin_main(128))
    started = []
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: started.append(a))
    assert cadence.run(Path("."), Path("."), now=0.0) == 3
    assert started == []


def test_source_repo_override_names_the_sha_checkout(tmp_path):
    # tgft: pin SHAs live in main, site checkout is finest-tunes. The cadence
    # takes the SHA repo explicitly (--source-repo); with no override it is
    # the repo argument itself (the main site's single-repo behaviour).
    site = tmp_path / "finest"; site.mkdir()
    main = tmp_path / "main"; main.mkdir()
    home = tmp_path / "home"; home.mkdir()
    assert cadence.source_repo(home, site, main) == main
    assert cadence.source_repo(home, site) == site

def test_run_refuses_a_pin_foreign_to_the_source_clone(monkeypatch, tmp_path, capsys):
    # tgft 19:13Z: pin 95773640 is a main-repo commit, site clone is finest-tunes.
    # Without a derivation the cadence promoted finest-tunes HEAD fa5f0784 and the
    # promoter died on an invalid reference. It must refuse (UNKNOWN), never launch.
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "source_repo", lambda home, repo, override=None: repo)
    def fake_git(repo, *args):
        if args[:2] == ("cat-file", "-e"):
            return subprocess.CompletedProcess(args, 128, "", "not a commit")
        return subprocess.CompletedProcess(args, 0, HEAD + "\n", "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run", lambda *a, **k: launched.append(a))
    assert cadence.run(tmp_path, tmp_path, now=10000) == 3
    assert launched == []
    assert "is not a commit" in capsys.readouterr().out


def test_source_repo_derives_the_pin_clone_from_its_common_dir(monkeypatch, tmp_path):
    # A pin that is not in the site clone: the pin worktree's --git-common-dir
    # names the repository that holds it (tgft pin is a worktree of main).
    site = tmp_path / "finest"; site.mkdir()
    main_git = tmp_path / "main" / ".git"; main_git.mkdir(parents=True)
    home = tmp_path / "home"; home.mkdir()
    monkeypatch.setattr(cadence, "pin_sha", lambda h: PIN)
    def fake_git(repo, *args):
        if args[:2] == ("cat-file", "-e"):
            return subprocess.CompletedProcess(args, 128, "", "")
        if "--git-common-dir" in args:
            return subprocess.CompletedProcess(args, 0, str(main_git) + "\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(cadence, "_git", fake_git)
    assert cadence.source_repo(home, site) == tmp_path / "main"


def test_replay_backlog_names_fresh_entries_and_ignores_stale_or_unreadable(tmp_path):
    now = 10000.0
    assert cadence.replay_backlog(tmp_path, now) == "", "no ledger: nothing pending"
    (tmp_path / cadence.REPLAY_LEDGER).write_text("not json")
    assert cadence.replay_backlog(tmp_path, now) == "", "corrupt ledger never wedges delivery"
    (tmp_path / cadence.REPLAY_LEDGER).write_text("[]")
    assert cadence.replay_backlog(tmp_path, now) == ""
    (tmp_path / cadence.REPLAY_LEDGER).write_text(json.dumps({
        "docs": now - 30, "health": now - 5, "stale-role": now - cadence.REPLAY_DRAIN_MAX_S - 1,
        "flag": True, "text": "yesterday",
    }))
    reason = cadence.replay_backlog(tmp_path, now, live_roles=set())
    assert "2 wake replay(s) pending" in reason
    assert "docs" in reason and "health" in reason
    assert "stale-role" not in reason, "an entry past the cap is stale and must not block delivery"
    assert "flag" not in reason and "text" not in reason, "non-numeric stamps are ignored"


def test_aged_replay_still_blocks_while_its_wake_unit_is_live(tmp_path):
    """2026-12-18 02:55Z: the 1200 s cap expired on five roles queued behind five saturated
    slots (1272 s old), so the cadence launched another hold that fenced them again."""
    now = 10000.0
    (tmp_path / cadence.REPLAY_LEDGER).write_text(json.dumps({
        "docs": now - cadence.REPLAY_DRAIN_MAX_S - 72,
        "health": now - 5,
        "ghost": now - cadence.REPLAY_DRAIN_MAX_S - 500,
    }))
    reason = cadence.replay_backlog(tmp_path, now, live_roles={"docs"})
    assert "2 wake replay(s) pending" in reason
    assert "docs" in reason and "health" in reason
    assert "ghost" not in reason, "an aged entry with no live unit is stale"
    reason = cadence.replay_backlog(tmp_path, now, live_roles={"ghost"})
    assert "2 wake replay(s) pending" in reason
    assert "ghost" in reason and "docs" not in reason


def test_live_wake_roles_counts_only_units_with_a_live_start_job(monkeypatch, tmp_path):
    """2026-12-18 04:40Z: ActiveState alone kept three aged replays "live" while each unit's
    process had ended waiting (no routed model) and no start job remained, so the entries
    aged to the wake-starvation RED bound and the cadence kept skipping. The start job is
    the state that ends with the trigger."""
    jobs = "\n".join([
        "101 mishe-wake@docs.service start running",
        "102 mishe-wake@health.service start waiting",
        "103 mishe-wake@restarting.service restart running",
        "104 mishe-wake@stopping.service stop running",
        "105 mishe-producer-delivery-cadence.service start running",
    ])
    calls = []

    def fake_run(argv, *a, **k):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, jobs, "")

    monkeypatch.setattr(cadence.subprocess, "run", fake_run)
    assert cadence._live_wake_roles(tmp_path) == {"docs", "health", "restarting"}
    assert "list-jobs" in calls[0]
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "boom"))
    assert cadence._live_wake_roles(tmp_path) == set(), "unreadable systemd fails open"


def test_live_wake_roles_uses_the_sibling_site_prefix_not_the_main_plant(monkeypatch, tmp_path):
    """2026-12-18 review of fa27f45d0: the replay gate hardcoded ``mishe-wake@``, so on the
    tgft plant an aged replay queued in ``tgft-wake@docs.service`` read as stale (another
    hold fences it), and a same-named main-plant unit wrongly kept it pending."""
    (tmp_path / "plant.json").write_text(json.dumps({"prefix": "tgft"}))
    jobs = "\n".join([
        "101 tgft-wake@docs.service start running",
        "102 tgft-wake@health.service start running",
        "103 mishe-wake@docs.service start running",
        "104 mishe-wake@genome.service start running",
    ])
    calls = []

    def fake_run(argv, *a, **k):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, jobs, "")

    monkeypatch.setattr(cadence.subprocess, "run", fake_run)
    assert cadence._live_wake_roles(tmp_path) == {"docs", "health"}
    assert calls[0][-1] == "--no-ask-password" and "list-jobs" in calls[0]
    # The gate decision itself: an aged tgft replay still queued keeps blocking delivery.
    now = 10000.0
    (tmp_path / cadence.REPLAY_LEDGER).write_text(json.dumps({
        "docs": now - cadence.REPLAY_DRAIN_MAX_S - 72,
        "genome": now - cadence.REPLAY_DRAIN_MAX_S - 72,
    }))
    reason = cadence.replay_backlog(tmp_path, now)
    assert "docs" in reason and "genome" not in reason


def test_run_waits_for_a_pending_replay_backlog_then_delivers(monkeypatch, tmp_path, capsys):
    """2026-12-18: the 120 s cadence relaunched a promotion as soon as the previous one
    ended, while the wakes it fenced were still pending replay, so the replay burst was
    fenced again and the plant skipped endlessly. Let the backlog drain first."""
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(cadence, "gate_running", lambda home: "")
    monkeypatch.setattr(cadence, "pin_sha", lambda home: PIN)
    monkeypatch.setattr(cadence, "_remote_ci", lambda *args: "unknown")
    monkeypatch.setattr(cadence, "_sibling_last_served", lambda home: [])

    def fake_git(repo, *args):
        if args[:1] == ("cat-file",):
            return subprocess.CompletedProcess(args, 0, "", "")
        out = {"rev-parse": HEAD, "log": "0", "merge-base": PIN, "rev-list": "1"}[args[0]]
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(cadence, "_git", fake_git)
    launched = []
    monkeypatch.setattr(cadence.subprocess, "run",
                        lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0, "started", ""))
    monkeypatch.setattr(cadence, "_live_wake_roles", lambda home: set())
    now = 10000.0
    (tmp_path / cadence.REPLAY_LEDGER).write_text(json.dumps({"docs": now - 20}))
    assert cadence.run(tmp_path, tmp_path, now=now) == 0
    assert launched == [], "a promotion while replays are pending would fence them again"
    assert "wake replay backlog" in capsys.readouterr().out
    # Once the replayed wakes clear their entries, the next tick delivers.
    (tmp_path / cadence.REPLAY_LEDGER).write_text("{}")
    assert cadence.run(tmp_path, tmp_path, now=now + 120) == 0
    assert len(launched) == 1
    # An aged entry whose wake unit is still live keeps blocking (queued replay, not lost).
    (tmp_path / cadence.REPLAY_LEDGER).write_text(
        json.dumps({"ghost": now + 120 - cadence.REPLAY_DRAIN_MAX_S - 1}))
    monkeypatch.setattr(cadence, "_live_wake_roles", lambda home: {"ghost"})
    assert cadence.run(tmp_path, tmp_path, now=now + 180) == 0
    assert len(launched) == 1
    assert "ghost" in capsys.readouterr().out
    # A stuck entry older than the cap whose wake unit is gone must not wedge delivery forever.
    monkeypatch.setattr(cadence, "_live_wake_roles", lambda home: set())
    (tmp_path / "delivery-cadence.last").unlink(missing_ok=True)
    assert cadence.run(tmp_path, tmp_path, now=now + 240) == 0
    assert len(launched) == 2


def test_gate_flag_is_a_read_only_single_flight_probe_for_manual_launchers(monkeypatch, tmp_path, capsys):
    """A hand-run launcher asks the same gate the cadence uses instead of keeping its own glob copy.

    The site-local mishe-promote wrapper carried only 'moving-pin-delivery-*' and started a
    main promotion beside bssh's bssh-moving-pin-delivery-110042 on 2026-12-26 11:05Z.
    """
    monkeypatch.setattr(cadence, "_admission_held", lambda home: False)
    monkeypatch.setattr(cadence, "_running", lambda cmd: False)
    monkeypatch.setattr(cadence, "_units_running", lambda: "")
    argv = ["--home", str(tmp_path), "--repo", str(tmp_path), "--gate"]
    assert cadence.main(argv) == 0
    assert capsys.readouterr().out == ""
    monkeypatch.setattr(cadence, "_units_running", lambda: "bssh-moving-pin-delivery-110042")
    assert cadence.main(argv) == 1
    assert "bssh-moving-pin-delivery-110042" in capsys.readouterr().out
    # Nothing is launched or written by the probe.
    assert list(tmp_path.iterdir()) == []

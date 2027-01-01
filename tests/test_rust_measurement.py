"""The rust-measurement duty: a deterministic fold reading, not a hand-written GREEN.

The verdict is GREEN only when every role was measured under both triggers and
the installed bytes match the release source; RED when a trigger or binary drift
is hit, and UNKNOWN when the host guard, the fold, or unreadable installed-byte
provenance prevents a reading. These tests drive the real checker against an
empty site home so they stay fast and do not load the live tape.
"""
import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.records_binary import pin_records_binary
from tests.tape_binary import pin_tape_binary

CHECK = Path(__file__).resolve().parents[1] / "checks" / "rust-measurement.py"
REPO = CHECK.parents[1]


@pytest.fixture(scope="session", autouse=True)
def _head_snapshot(tmp_path_factory):
    """Point REPO at a committed copy of HEAD, not the shared live checkout.

    Release identity is UNKNOWN while `src` has uncommitted changes, so binding
    these tests to the one shared checkout made five of them fail on a peer's
    in-progress edit (03:17Z, `owed.py`) and pass again after that peer
    committed. A snapshot of HEAD is the tree under test: exported and committed
    fresh, so a peer's working edit cannot reach it.
    """
    global REPO
    repo = tmp_path_factory.mktemp("head") / "release"
    repo.mkdir()
    archive = subprocess.run(["git", "-C", str(REPO), "archive", "HEAD",
                              "src", "rust", "duties.json"],
                             capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", str(repo)], input=archive.stdout, check=True)
    # The fold child imports this snapshot and writes bytecode beside it; the
    # live checkout's .gitignore is not part of the export, so without this the
    # __pycache__ files count as untracked changes and identity reads UNKNOWN.
    (repo / ".gitignore").write_text("__pycache__/\n")
    for command in (["init", "-q"],
                    ["add", "-A"],
                    ["-c", "user.email=t@example.invalid",
                     "-c", "user.name=t", "commit", "-qm", "HEAD snapshot"]):
        subprocess.run(["git", "-C", str(repo), *command], check=True,
                       capture_output=True)
    REPO = repo


def run(home: Path, *extra: str) -> subprocess.CompletedProcess:
    # Generous pressure bars: these tests drive the verdict and child-fold paths.
    # The host guard's own bars are exercised by test_busy_host_is_unknown_not_green
    # and test_pressure_guard_is_unknown_not_green.
    return subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(REPO),
         "--roles", "senses", "--no-artifact", "--quiet-wait-s", "0",
         "--max-cpu-pressure", "100000", "--max-mem-pressure", "100000", "--max-io-pressure", "100000",
         "--max-slice-cpu-full", "100000",
         "--min-free-kb", "0", *extra],
        capture_output=True, text=True, timeout=120)


def check_module():
    spec = importlib.util.spec_from_file_location("rust_measurement_check", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _calm_pair_row(when, pin, user, *, decisions=None, cpu=1.0, io=1.0,
                   system=1.0, digest=None, child="mishe-records",
                   elapsed=None, fold=None):
    reading = {
        "role": "genome",
        "record_decisions": decisions if decisions is not None else {"V": 2, "N": 1, "S": 0},
        "cpu_pressure_some_avg10_before": cpu,
        "cpu_pressure_some_avg10_after": cpu,
        "io_pressure_some_avg10_before": io,
        "io_pressure_some_avg10_after": io,
        "child_cpu_split_by_exe": {
            child: {"user": user, "system": system},
        },
    }
    if elapsed is not None:
        reading["elapsed_s"] = elapsed
    if fold is not None:
        reading["fold_cpu_s"] = fold
    row = {
        "measured_at": when,
        "release": {"commit": pin},
        "readings": [reading],
    }
    if digest is not None:
        row["binaries"] = {"digests": {child: digest}}
    return row


def test_calm_pair_opens_only_above_the_user_time_gap_bar():
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.0),
            _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 1.251)]
    state = mod.calm_pair_state(rows)
    assert state["state"] == "open"
    assert state["max_user_gap"] > 0.20


def test_pair_verdict_reports_maximum_pressure_across_comparable_pair():
    mod = check_module()
    first = _calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.0, cpu=1.0, io=2.0)
    second = _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 1.1, cpu=3.0, io=4.0)
    second["readings"][0]["cpu_pressure_some_avg10_after"] = 5.0
    state = mod.calm_pair_state([first, second])
    assert state["max_psi"] == {"cpu": 5.0, "io": 4.0}
    assert "max pair cpu/io psi 5/4" in state["reason"]


def test_digest_pair_compares_across_pins_under_one_installed_binary():
    # Plan 10.80: the same-pin rule is blind while pins churn, so the digest key
    # compares the bytes that actually ran. Two different pins, one digest.
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "pin-a", 1.0, digest="d1"),
            _calm_pair_row("2026-11-01T01:00:00Z", "pin-b", 1.251, digest="d1")]
    digest = mod.digest_pair_state(rows)
    assert digest["state"] == "open"
    assert digest["pairs"] == 1
    assert digest["max_user_gap"] > 0.20
    # The published same-pin verdict stays unchanged: the pins differ.
    assert mod.calm_pair_state(rows)["state"] == "unknown"


def test_digest_pair_does_not_compare_different_installed_binaries():
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "pin-a", 1.0, digest="d1"),
            _calm_pair_row("2026-11-01T01:00:00Z", "pin-b", 2.0, digest="d2")]
    state = mod.digest_pair_state(rows)
    assert state["state"] == "unknown"
    assert state["pairs"] == 0
    assert state["max_psi"] is None


def test_calm_pair_at_the_gap_bar_is_closed():
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.0),
            _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 1.25)]
    assert mod.calm_pair_state(rows)["state"] == "closed"

def test_pair_speedup_over_the_bar_does_not_open_the_verdict():
    # Plan 10.183: a later-faster pair over the bar is a speedup, not a
    # regression. The absolute gap stays published; only slower opens.
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.4),
            _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 1.0)]
    state = mod.calm_pair_state(rows)
    assert state["state"] == "closed"
    assert state["max_user_gap"] == pytest.approx(0.4 / 1.4)
    assert state["max_faster_user_gap"] == pytest.approx(0.4 / 1.4)
    assert state["max_slower_user_gap"] == pytest.approx(-0.4 / 1.4)
    assert "slower gap is -28.6%" in state["reason"]


def test_pair_slower_over_the_bar_opens_and_names_direction():
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "pin-a", 1.0, digest="d1"),
            _calm_pair_row("2026-11-01T01:00:00Z", "pin-b", 1.4, digest="d1")]
    state = mod.digest_pair_state(rows)
    assert state["state"] == "open"
    assert state["max_slower_user_gap"] == pytest.approx(0.4 / 1.4)
    assert state["max_faster_user_gap"] == pytest.approx(-0.4 / 1.4)
    entry = state["by_digest"]["mishe-records:d1"]
    assert entry["state"] == "open"
    assert entry["max_slower_user_gap"] == pytest.approx(0.4 / 1.4)


def test_pair_state_reports_the_median_gap_so_one_outlier_is_visible():
    # Plan 10.100: the digest verdict is the largest of 8 pairs, so the median
    # has to travel with it or a single outlier reads as the whole result.
    mod = check_module()
    users = [2.0, 2.2, 2.4, 3.2]
    rows = [_calm_pair_row(f"2026-11-01T0{hour}:00:00Z", "same-pin", user)
            for hour, user in enumerate(users)]
    state = mod.calm_pair_state(rows)
    gaps = sorted(1 - first / second for first, second in zip(users, users[1:]))
    assert state["state"] == "open"
    assert state["max_user_gap"] == pytest.approx(gaps[-1])
    assert state["median_user_gap"] == pytest.approx(gaps[1])



def test_pair_verdict_publishes_the_off_cpu_wait_it_hid():
    # Plan 10.187: a pair won on CPU-s while its wall clock stalled 28.6 s.
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.0,
                           elapsed=6.0, fold=1.5),
            _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 1.1,
                           elapsed=30.0, fold=1.4)]
    state = mod.calm_pair_state(rows)
    assert state["max_wait_s"] == pytest.approx(28.6)
    assert state["median_wait_s"] == pytest.approx((4.5 + 28.6) / 2)
    assert "max wait 28.6s off-CPU" in state["reason"]


def test_off_cpu_wait_never_changes_the_verdict():
    # The wait is evidence beside the CPU-time verdict, not a second verdict:
    # a speedup under a huge stall stays closed, a slower gap without any
    # elapsed time still opens.
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.4,
                           elapsed=60.0, fold=2.0),
            _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 1.0,
                           elapsed=90.0, fold=2.0)]
    assert mod.calm_pair_state(rows)["state"] == "closed"
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.0),
            _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 1.3)]
    state = mod.calm_pair_state(rows)
    assert state["state"] == "open"
    assert state["max_wait_s"] is None


def test_wait_of_refuses_missing_and_negative_inputs():
    mod = check_module()
    assert mod._wait_of({}) is None
    assert mod._wait_of({"elapsed_s": 1.0}) is None
    assert mod._wait_of({"elapsed_s": 1.0, "fold_cpu_s": 2.0}) is None
    assert mod._wait_of({"elapsed_s": 3.0, "fold_cpu_s": 1.0}) == pytest.approx(2.0)


def test_digest_pair_names_the_installed_binaries_it_compared():
    mod = check_module()
    rows = [_calm_pair_row("2026-11-01T00:00:00Z", "pin-a", 1.0, digest="d1"),
            _calm_pair_row("2026-11-01T01:00:00Z", "pin-b", 1.1, digest="d2")]
    state = mod.digest_pair_state(rows)
    assert state["digests"] == ["d1", "d2"]

def test_digest_pair_follows_the_fold_child_that_actually_ran():
    # Plan 10.152: the forced fold moved from mishe-records into
    # mishe-role-view, but the pair diagnostic still read mishe-records, so no
    # pair could form under the shipped bytes. The group key and the user time
    # must follow the forced-fold child.
    mod = check_module()
    rows = [_calm_pair_row("2026-12-12T00:00:00Z", "pin-a", 1.0,
                           digest="rv1", child="mishe-role-view"),
            _calm_pair_row("2026-12-12T01:00:00Z", "pin-b", 1.251,
                           digest="rv1", child="mishe-role-view")]
    state = mod.digest_pair_state(rows)
    assert state["state"] == "open"
    assert state["pairs"] == 1
    assert state["max_user_gap"] > 0.20
    assert state["digests"] == ["rv1"]


def test_pairs_never_compare_across_fold_child_eras():
    # A records-era row and a role-view-era row are not comparable even under
    # one pin: different children ran the fold.
    mod = check_module()
    rows = [_calm_pair_row("2026-12-09T00:00:00Z", "same-pin", 1.0),
            _calm_pair_row("2026-12-12T00:00:00Z", "same-pin", 2.0,
                           child="mishe-role-view")]
    assert mod.calm_pair_state(rows)["state"] == "unknown"
    assert mod.digest_pair_state(rows)["pairs"] == 0

def test_digest_pair_by_digest_keeps_an_open_era_from_masking_a_closed_one():
    # Plan 10.156: the pooled digest verdict unions every era, so the
    # records-era 29.4% gap keeps the headline open forever and a calm
    # role-view pair under the bar cannot move it. by_digest carries each
    # child:digest group's own verdict; the pooled fields are unchanged.
    mod = check_module()
    rows = [
        _calm_pair_row("2026-11-30T00:00:00Z", "pin-a", 1.0, digest="rec1"),
        _calm_pair_row("2026-11-30T01:00:00Z", "pin-b", 1.4, digest="rec1"),
        _calm_pair_row("2026-12-12T11:00:00Z", "pin-c", 1.0,
                       digest="rv1", child="mishe-role-view"),
        _calm_pair_row("2026-12-12T12:00:00Z", "pin-d", 1.1,
                       digest="rv1", child="mishe-role-view"),
        _calm_pair_row("2026-12-12T13:00:00Z", "pin-e", 1.0,
                       digest="rv2", child="mishe-role-view"),
    ]
    state = mod.digest_pair_state(rows)
    assert state["state"] == "open"  # pooled headline unchanged
    assert state["pairs"] == 2
    by_digest = state["by_digest"]
    assert set(by_digest) == {"mishe-records:rec1",
                              "mishe-role-view:rv1", "mishe-role-view:rv2"}
    assert by_digest["mishe-records:rec1"]["state"] == "open"
    assert by_digest["mishe-records:rec1"]["pairs"] == 1
    assert by_digest["mishe-records:rec1"]["max_user_gap"] == pytest.approx(0.4 / 1.4)
    assert by_digest["mishe-role-view:rv1"]["state"] == "closed"
    assert by_digest["mishe-role-view:rv1"]["pairs"] == 1
    assert by_digest["mishe-role-view:rv1"]["max_user_gap"] == pytest.approx(0.1 / 1.1)
    assert by_digest["mishe-role-view:rv1"]["max_psi"] == {"cpu": 1.0, "io": 1.0}
    # A digest with no qualifying pair is unknown with an empty verdict,
    # not omitted: its absence would read as "not measured yet".
    assert by_digest["mishe-role-view:rv2"]["state"] == "unknown"
    assert by_digest["mishe-role-view:rv2"]["pairs"] == 0
    assert by_digest["mishe-role-view:rv2"]["max_user_gap"] is None
    assert by_digest["mishe-role-view:rv2"]["max_psi"] is None



def test_digest_pair_by_digest_carries_the_off_cpu_wait():
    # Plan 10.187: the pooled wait is the max over every digest group, so the
    # group that stalled must say so itself, or a reader of one era sees the
    # gap without the stall that produced it.
    mod = check_module()
    rows = [
        _calm_pair_row("2026-12-12T11:00:00Z", "pin-a", 1.0, digest="rv1",
                       child="mishe-role-view", elapsed=2.0, fold=1.5),
        _calm_pair_row("2026-12-12T12:00:00Z", "pin-b", 1.1, digest="rv1",
                       child="mishe-role-view", elapsed=30.0, fold=1.4),
    ]
    state = mod.digest_pair_state(rows)
    entry = state["by_digest"]["mishe-role-view:rv1"]
    assert entry["max_wait_s"] == pytest.approx(28.6)
    assert "max wait 28.6s off-CPU" in entry["reason"]
    assert state["max_wait_s"] == pytest.approx(28.6)


def test_by_digest_names_why_adjacent_pairs_were_refused():
    # Plan 10.157: an unknown/0 era must name its binding constraint. In the
    # retained role-view history every refused adjacent pair is not_calm
    # (cpu PSI >= 10 on a before/after side); comparability never binds.
    # blocked counts each adjacent role reading once, in _calm_pair_gaps order.
    far = {"V": 100000, "N": 50, "S": 0}
    mod = check_module()
    rows = [
        _calm_pair_row("2026-12-12T11:00:00Z", "pin-a", 1.0,
                       digest="rv1", child="mishe-role-view"),
        _calm_pair_row("2026-12-12T12:00:00Z", "pin-b", 1.1, cpu=99.0,
                       digest="rv1", child="mishe-role-view"),
        _calm_pair_row("2026-12-12T13:00:00Z", "pin-c", 1.0,
                       digest="rv1", child="mishe-role-view"),
        _calm_pair_row("2026-12-12T14:00:00Z", "pin-d", 1.0, decisions=far,
                       digest="rv1", child="mishe-role-view"),
        _calm_pair_row("2026-12-12T15:00:00Z", "pin-e", 1.1, decisions=far,
                       digest="rv1", child="mishe-role-view"),
    ]
    state = mod.digest_pair_state(rows)
    entry = state["by_digest"]["mishe-role-view:rv1"]
    assert entry["adjacent_considered"] == 8  # 4 adjacent pairs x 2 roles
    # Genome-only fixture: senses is missing_reading on all 4 pairs; genome
    # pairs are not_calm, not_calm, incomparable, qualified in that order.
    assert entry["pairs"] == 1
    assert entry["blocked"] == {"missing_reading": 4, "not_calm": 2, "incomparable": 1}
    assert sum(entry["blocked"].values()) + entry["pairs"] == entry["adjacent_considered"]


def test_pair_compares_role_view_samples_across_small_tape_growth():
    # Plan 10.153: the role-view fold counts one decision per framed tape
    # entry, so V/N/S move on every hourly sample as the tape appends; exact
    # equality paired 0 of 33 role-view rows. Small growth within the bar is
    # the same workload and must pair.
    mod = check_module()
    rows = [_calm_pair_row("2026-12-12T11:00:00Z", "pin-a", 1.0,
                           decisions={"V": 198439, "N": 0, "S": 114218},
                           digest="rv1", child="mishe-role-view"),
            _calm_pair_row("2026-12-12T12:00:00Z", "pin-b", 1.3,
                           decisions={"V": 198445, "N": 1, "S": 114240},
                           digest="rv1", child="mishe-role-view")]
    state = mod.digest_pair_state(rows)
    assert state["state"] == "open"
    assert state["pairs"] == 1
    assert state["max_user_gap"] == pytest.approx(0.3 / 1.3)


def test_pair_refuses_a_store_rebuild_jump():
    # Plan 10.153: N 17 -> 10916 (2026-12-03, senses user 1.183 -> 2.413 s) is
    # a rebuilt store, a different workload. Total growth alone is ~0 because
    # V falls as N rises, so N must be bounded itself.
    mod = check_module()
    rows = [_calm_pair_row("2026-12-03T15:00:00Z", "same-pin", 1.183,
                           decisions={"V": 197805, "N": 17, "S": 0}),
            _calm_pair_row("2026-12-03T17:00:00Z", "same-pin", 2.413,
                           decisions={"V": 186909, "N": 10916, "S": 0})]
    assert mod.calm_pair_state(rows)["state"] == "unknown"
    assert mod.calm_pair_state(rows)["pairs"] == 0


def test_pair_refuses_growth_past_the_bar():
    # Plan 10.153: growth past DECISION_GROWTH_BAR of the earlier total is a
    # different tape size, not noise around the same one.
    mod = check_module()
    rows = [_calm_pair_row("2026-12-12T11:00:00Z", "same-pin", 1.0,
                           decisions={"V": 1000, "N": 0, "S": 1000}),
            _calm_pair_row("2026-12-12T12:00:00Z", "same-pin", 2.0,
                           decisions={"V": 1000, "N": 0, "S": 1100})]
    assert mod.calm_pair_state(rows)["state"] == "unknown"


@pytest.mark.parametrize("rows", [
    [_calm_pair_row("2026-11-01T00:00:00Z", "pin-a", 1.0),
     _calm_pair_row("2026-11-01T01:00:00Z", "pin-b", 2.0)],
    [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.0),
     _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 2.0,
                    decisions={"V": 1, "N": 1, "S": 0})],
    [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.0),
     _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 2.0, io=10.0)],
    [_calm_pair_row("2026-11-01T00:00:00Z", "same-pin", 1.0),
     _calm_pair_row("2026-11-01T01:00:00Z", "same-pin", 2.0, io=None)],
])
def test_non_comparable_or_non_calm_samples_are_unknown(rows):
    assert check_module().calm_pair_state(rows)["state"] == "unknown"


def test_unreadable_or_malformed_history_is_unknown(tmp_path):
    mod = check_module()
    home = tmp_path / "site"
    home.mkdir()
    rows, error = mod._history_rows(home)
    assert rows == [] and error
    history = home / mod.ARTIFACT_DIR / "rust-measurement-history.jsonl"
    history.parent.mkdir(parents=True)
    history.write_text('{"measured_at":\n')
    rows, error = mod._history_rows(home)
    assert rows == [] and error
    assert mod.calm_pair_state(rows, history_error=error)["state"] == "unknown"


def test_missing_home_is_unknown(tmp_path):
    proc = run(tmp_path / "absent")
    assert proc.returncode == 3
    assert "UNKNOWN" in proc.stderr


def test_busy_host_is_unknown_not_green(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    proc = run(home, "--max-load", "-1")
    assert proc.returncode == 3
    assert "skipped, host busy" in proc.stderr


def test_pressure_guard_is_unknown_not_green(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    proc = run(home, "--max-load", "100000", "--max-cpu-pressure", "-1")
    assert proc.returncode == 3
    assert "cpu pressure" in proc.stderr


def test_io_pressure_guard_is_unknown_not_green(tmp_path):
    # 2026-12-10: the senses forced fold timed out at 240 s with IO `some avg10`
    # 16.97 and CPU 1.06. The guard passed it because it never read IO pressure.
    home = tmp_path / "site"
    home.mkdir()
    proc = run(home, "--max-load", "100000", "--max-cpu-pressure", "100",
               "--max-mem-pressure", "100", "--max-io-pressure", "-1")
    assert proc.returncode == 3
    assert "io pressure" in proc.stderr

def test_slice_cpu_full_guard_is_unknown_not_green(monkeypatch):
    # The slice's own cpu.pressure full is the judged CPU fact (plan 10.180):
    # a bar of -1 must skip even when every host bar admits. The slice is
    # injected as present: a host that exposes none (a runner) admits by design,
    # so the default reader cannot exercise this bar there.
    mod = check_module()
    monkeypatch.setattr(mod, "pressure_some_avg10", lambda _p: 0.0)
    monkeypatch.setattr(mod, "plant_slice_pressure", lambda: (True, 0.0))
    skip, _ = mod.host_guard(None, 0, 100.0, 100.0, 100.0, max_slice_cpu_full=-1.0)
    assert skip is not None and "slice cpu pressure full" in skip

def test_neighbour_memory_stall_admits_when_slice_is_quiet(monkeypatch):
    # 2026-12-14: host memory some avg10 37.6 (gk.slice stalled) while
    # mishe-plants.slice read 0.00; the guard skipped the hourly run forever.
    # The judged memory fact is the slice's own stall, host PSI is recorded.
    mod = check_module()
    monkeypatch.setattr(mod, "pressure_some_avg10",
                        lambda p: 37.6 if "memory" in str(p) else 0.0)
    skip, facts = mod.host_guard(None, 0, 100.0, 10.0, 100.0,
                                 slice_pressure=lambda: (True, 0.0),
                                 slice_memory_pressure=lambda: (True, 0.0))
    assert skip is None
    assert facts["memory_pressure_some_avg10"] == 37.6
    assert facts["slice_memory_some_avg10"] == 0.0


def test_own_slice_memory_stall_skips_even_when_host_is_quiet(monkeypatch):
    mod = check_module()
    monkeypatch.setattr(mod, "pressure_some_avg10", lambda _p: 0.0)
    skip, _ = mod.host_guard(None, 0, 100.0, 10.0, 100.0,
                             slice_pressure=lambda: (True, 0.0),
                             slice_memory_pressure=lambda: (True, 50.0))
    assert skip is not None and "slice memory pressure some" in skip
    # Absent slice (a runner): the host bar still judges, as before.
    monkeypatch.setattr(mod, "pressure_some_avg10",
                        lambda p: 37.6 if "memory" in str(p) else 0.0)
    skip, facts = mod.host_guard(None, 0, 100.0, 10.0, 100.0,
                                 slice_pressure=lambda: (False, None),
                                 slice_memory_pressure=lambda: (False, None))
    assert skip is not None and "memory pressure some avg10 37.6" in skip
    assert facts["slice_memory_some_avg10"] is None

def test_neighbour_io_stall_admits_when_slice_is_quiet(monkeypatch):
    # Plan 10.186: host IO some avg10 16.52 while mishe-plants.slice read
    # 11.81 (both over the 10 bar); IO was the binding hourly skip (25 of
    # 137 skips). The judged IO fact is the slice's own stall, host recorded.
    mod = check_module()
    monkeypatch.setattr(mod, "pressure_some_avg10",
                        lambda p: 16.52 if "io" in str(p) else 0.0)
    skip, facts = mod.host_guard(None, 0, 100.0, 10.0, 10.0,
                                 slice_pressure=lambda: (True, 0.0),
                                 slice_memory_pressure=lambda: (True, 0.0),
                                 slice_io_pressure=lambda: (True, 0.0))
    assert skip is None
    assert facts["io_pressure_some_avg10"] == 16.52
    assert facts["slice_io_some_avg10"] == 0.0


def test_own_slice_io_stall_skips_even_when_host_is_quiet(monkeypatch):
    mod = check_module()
    monkeypatch.setattr(mod, "pressure_some_avg10", lambda _p: 0.0)
    skip, _ = mod.host_guard(None, 0, 100.0, 10.0, 10.0,
                             slice_pressure=lambda: (True, 0.0),
                             slice_memory_pressure=lambda: (True, 0.0),
                             slice_io_pressure=lambda: (True, 50.0))
    assert skip is not None and "slice io pressure some" in skip
    # Absent slice (a runner): the host bar still judges, as before.
    monkeypatch.setattr(mod, "pressure_some_avg10",
                        lambda p: 16.52 if "io" in str(p) else 0.0)
    skip, facts = mod.host_guard(None, 0, 100.0, 10.0, 10.0,
                                 slice_pressure=lambda: (False, None),
                                 slice_memory_pressure=lambda: (False, None),
                                 slice_io_pressure=lambda: (False, None))
    assert skip is not None and "io pressure some avg10 16.52" in skip
    assert facts["slice_io_some_avg10"] is None


def test_default_load_bar_never_skips_on_host_load(tmp_path, monkeypatch):
    # Host loadavg counts tasks outside the 4.5-CPU slice; the default guard
    # records it but must not skip on it (plan 10.180). Only a caller-supplied
    # --max-load judges load.
    mod = check_module()
    monkeypatch.setattr(mod, "_slice_cpu_pressure_full", lambda: (True, 0.0))
    monkeypatch.setattr(mod, "pressure_some_avg10", lambda _p: 0.0)
    home = tmp_path / "site"
    home.mkdir()
    facts = {}
    skip, facts = mod.host_guard(None, 0, 100.0, 100.0, 100.0)
    assert skip is None
    assert facts["load_bar"] == mod.DEFAULT_MAX_LOAD_FRAC * facts["online_cpus"]
    assert facts["slice_cpu_full_avg10"] == 0.0
    skip, _ = mod.host_guard(-1.0, 0, 100.0, 100.0, 100.0)
    assert skip is not None and "loadavg" in skip
    skip, facts = mod.host_guard(None, 0, 100.0, 100.0, 100.0, max_slice_cpu_full=-1.0)
    assert skip is not None and "slice cpu pressure full" in skip


def test_absent_slice_admits_but_present_unreadable_skips(monkeypatch):
    # A GitHub runner hosts no mishe-plants slice (CI 49262087155, 19 failures):
    # absence is environmental and admits with the reason recorded, while a
    # present-but-unreadable pressure file still skips (never GREEN on a
    # reading we failed to take from a slice that exists).
    mod = check_module()
    monkeypatch.setattr(mod, "pressure_some_avg10", lambda _p: 0.0)
    skip, facts = mod.host_guard(None, 0, 100.0, 100.0, 100.0, slice_pressure=lambda: (False, None))
    assert skip is None
    assert facts["slice_cpu_full_avg10"] is None
    assert "no mishe-plants slice" in facts["slice_cpu_unavailable_reason"]
    skip, _ = mod.host_guard(None, 0, 100.0, 100.0, 100.0, slice_pressure=lambda: (True, None))
    assert skip is not None and "slice cpu pressure unreadable" in skip
    # The default reader collapses a present-but-unreadable file to absence: the
    # guard must still decide on a host whose cgroup root hides the slice.
    monkeypatch.setattr(mod, "_slice_cpu_pressure_full", lambda: (True, None))
    assert mod.plant_slice_pressure() == (False, None)


def test_default_cpu_pressure_bar_admits_the_measured_busy_host():
    # A live pin run skipped at `some avg10` 32.85 with load1 1.17; forced at 39.56
    # the fold still measured 4.161 CPU-s, 17% under the 5.0 trigger. A bar at or
    # below that pressure turns ordinary host activity into UNKNOWN without
    # protecting the verdict (plan 10.45).
    assert check_module().DEFAULT_MAX_CPU_PRESSURE > 40.0


def test_pressure_some_avg10_reads_the_psi_layout(tmp_path):
    mod = check_module()
    psi = tmp_path / "cpu.pressure"
    psi.write_text("some avg10=3.50 avg60=1.25 avg300=0.40 total=1234\n"
                   "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    assert mod.pressure_some_avg10(psi) == 3.5
    assert mod.pressure_some_avg10(tmp_path / "absent") is None


def test_cpu_budget_caps_affinity_by_the_smallest_cgroup_quota(tmp_path, monkeypatch):
    # The plant slice is 4.5 CPUs on a 16-CPU cpuset (plan 10.143), and the
    # post-reboot timer storms ran at load 8-15: a bar over the cpuset alone
    # called that calm. The budget is the cpuset capped by every finite quota
    # on the way up, the root's `max` being no limit.
    mod = check_module()
    root = tmp_path / "cgroup"
    leaf = root / "user.slice" / "plant.slice"
    leaf.mkdir(parents=True)
    (root / "cpu.max").write_text("max 100000\n")
    (root / "user.slice" / "cpu.max").write_text("800000 100000\n")
    (leaf / "cpu.max").write_text("450000 100000\n")
    monkeypatch.setattr(mod, "Path", lambda p: tmp_path / "cgroup" if str(p) == "/sys/fs/cgroup" else Path(p))
    monkeypatch.setattr("builtins.open", lambda p, *a, **k: open(str(p), *a, **k)
                        if str(p) != "/proc/self/cgroup"
                        else io.StringIO("0::/user.slice/plant.slice\n"))
    monkeypatch.setattr(mod.os, "sched_getaffinity", lambda _pid: set(range(16)))
    assert mod.cgroup_cpu_quota() == 4.5
    assert mod.cpu_budget() == 4.5
    (leaf / "cpu.max").write_text("max 100000\n")
    assert mod.cgroup_cpu_quota() == 8.0
    (root / "user.slice" / "cpu.max").write_text("max 100000\n")
    assert mod.cgroup_cpu_quota() is None
    assert mod.cpu_budget() == 16.0


def test_under_triggers_is_green(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    _install_all(home, REPO)
    proc = run(home, "--cpu-trigger", "1000", "--rss-trigger-kb", "10000000",
               "--max-load", "100000")
    assert proc.returncode == 0, proc.stderr
    assert "GREEN" in proc.stdout and "senses" in proc.stdout, proc.stdout
    # The summary must carry both halves of the fold, not just the reader.
    assert "reader" in proc.stdout and "children" in proc.stdout
    assert "= " in proc.stdout and "CPU-s" in proc.stdout


def test_trigger_hit_is_red(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    _install_all(home, REPO)
    proc = run(home, "--cpu-trigger", "-1", "--max-load", "100000")
    assert proc.returncode == 2
    assert "RED" in proc.stderr and "senses reader cpu" in proc.stderr
    # A trigger must carry the quiet-host discriminators, so the signal alone
    # distinguishes contention from a regression without opening the history.
    assert "[context:" in proc.stderr, proc.stderr
    assert "fold " in proc.stderr and "s load1 " in proc.stderr, proc.stderr
    assert all(label in proc.stderr for label in ("cpu psi ", "io psi ", "mem psi ")), proc.stderr
    assert "V/N/S " in proc.stderr, proc.stderr


def test_warm_fold_child_user_trigger_bounds_the_rust_child():
    # Plan 10.308: post-fix warm rows (N<=300) read mishe-role-view user
    # 0.451-0.549 CPU-s. The 0.80 bar sits ~1.45x above that maximum, so the
    # dominant Rust child gets a RED trigger the 5 CPU-s reader bar cannot see.
    mod = check_module()
    def reading(role, n, user):
        return {"role": role,
                "record_decisions": {"V": 198000, "N": n, "S": 118700},
                "child_cpu_split_by_exe": {"mishe-role-view": {"user": user,
                                                               "system": 0.46}}}
    assert mod.warm_child_over([reading("senses", 0, 0.55)], 0.80) == []
    assert mod.warm_child_over([reading("senses", 260, 0.549)], 0.80) == []
    hits = mod.warm_child_over([reading("genome", 50, 1.10)], 0.80)
    assert len(hits) == 1
    assert "genome warm fold child mishe-role-view user 1.1 CPU-s > 0.8" in hits[0]
    assert "N=50" in hits[0]
    # A cold due-cohort burst is priced by the slope rule, not this bar.
    assert mod.warm_child_over([reading("senses", 6836, 1.10)], 0.80) == []
    # Missing decisions or child time stay silent, never a fabricated hit.
    assert mod.warm_child_over([{"role": "senses", "record_decisions": None,
                                 "child_cpu_split_by_exe": {}}], 0.80) == []
    assert mod.warm_child_over([reading("senses", 10, 0.0)], 0.80) == []
    assert mod.DEFAULT_WARM_CHILD_USER_TRIGGER_S == 0.80
    assert mod.WARM_N_MAX == 300


def test_install_records_missing_is_unknown_not_green(tmp_path):
    # A CPU reading of a path whose installed bytes nobody verified cannot be GREEN
    # on its own; the verdict is the site's state, not just the fold number.
    home = tmp_path / "site"
    (home / "bin").mkdir(parents=True)
    proc = run(home, "--cpu-trigger", "1000", "--rss-trigger-kb", "10000000",
               "--max-load", "100000")
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "UNKNOWN" in proc.stderr and "with no install record" in proc.stderr
    assert "GREEN" not in proc.stdout


def test_unresolvable_install_commit_is_unknown_not_green(tmp_path):
    # A record whose commit git cannot resolve leaves those bytes unverified: the
    # checker must not fall back to the CPU verdict and call it GREEN.
    home = tmp_path / "site"
    home.mkdir()
    _install_all(home, REPO)
    record_path = home / "bin" / "mishe-tape.install.json"
    record = json.loads(record_path.read_text())
    record["source_commit"] = "0" * 40
    record_path.write_text(json.dumps(record))
    proc = run(home, "--cpu-trigger", "1000", "--rss-trigger-kb", "10000000",
               "--max-load", "100000")
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "UNKNOWN" in proc.stderr and "mishe-tape" in proc.stderr
    assert "GREEN" not in proc.stdout


def test_artifact_records_the_reading(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    _install_all(home, REPO)
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(REPO),
         "--roles", "senses", "--cpu-trigger", "1000", "--rss-trigger-kb", "10000000",
         "--max-load", "100000", "--max-cpu-pressure", "100000",
         "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"],
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    data = json.loads((home / "artifacts" / "rust-plan-20261107"
                       / "rust-measurement-latest.json").read_text())
    assert data["readings"][0]["role"] == "senses"
    # A fold reading that claims to bound the fold must name all of its cost.
    reading = data["readings"][0]
    assert reading["children_cpu_s"] is not None
    # fold_cpu_s is the sum of the rounded self and children costs (rounding slack 0.002).
    assert reading["fold_cpu_s"] == pytest.approx(
        reading["cpu_s"] + reading["children_cpu_s"], abs=0.002)
    assert reading["record_decisions"] is None
    assert reading["checkpoint_rebuilt"] is None
    assert reading["live"]["record_decisions"] is None
    assert reading["live"]["child_cpu_by_exe"] == {}
    assert reading["live"]["child_cpu_split_by_exe"] == {}
    assert data["triggers"]["cpu_s"] == 1000.0
    assert data["over"] == [], data["over"]
    # The reading is only auditable if the guard facts it was taken under are kept.
    assert data["guard"]["online_cpus"] >= 1
    assert "cpu_pressure_some_avg10" in data["guard"]


def test_fold_reports_its_own_peak_not_the_launchers(tmp_path):
    # Plan 10.57: across fork+exec Linux carries the launcher's resident set into
    # the child's ru_maxrss. A caller that had loaded the tape in-process (a wake
    # engine at ~350 MB) made the same fold read 3x larger and would have tripped
    # the RSS bar on a fold that never grew. The reading must be the child's own
    # VmHWM, so a 300 MB launcher cannot move it.
    mod = check_module()
    home = tmp_path / "site"
    home.mkdir()
    ballast = bytearray(300 * 1024 * 1024)
    for offset in range(0, len(ballast), 4096):  # touch every page: real RSS, not reserved
        ballast[offset] = 1
    launcher_kb = _vmhwm_kb()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    proc = subprocess.run(
        [sys.executable, "-c", mod.CHILD, str(home), "senses"],
        capture_output=True, text=True, timeout=120, env=env)
    del ballast
    assert proc.returncode == 0, proc.stderr
    assert launcher_kb > 250_000, "ballast did not become resident; the test would be vacuous"
    reading = json.loads(proc.stdout.strip().splitlines()[-1])
    assert reading["maxrss_kb"] < 200_000, reading


def _vmhwm_kb() -> int:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    raise AssertionError("/proc/self/status has no VmHWM")


def test_duty_declares_host_busy_exit_as_unknown():
    # The checker exits 3 when the host guard skips it. Without declaring 3 as unknown,
    # the producer treats it as a crash, the unit fails, and the failed-service signal goes RED.
    duties = json.loads((Path(__file__).resolve().parents[1] / "duties.json").read_text())["duties"]
    duty = next(d for d in duties if d["name"] == "rust-measurement")
    assert duty.get("unknown_codes") == [3]


def test_duty_measures_release_source_not_editable_checkout(tmp_path):
    from mishe_tauftauf import duties

    checkout = tmp_path / "checkout"
    release = tmp_path / "release"
    home = tmp_path / "site"
    home.mkdir()
    for tree, count in ((checkout, 7), (release, 3)):
        package = tree / "src" / "mishe_tauftauf"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (package / "feed.py").write_text(
            "class Feed:\n"
            "    def __init__(self, home): pass\n"
            f"    def role_entries(self, role, _force_full=False): return [None] * {count}\n"
        )
    (release / "duties.json").write_text((REPO / "duties.json").read_text())
    # The duty compares the installed bytes with the release commit, so the release
    # needs a commit and the site a matching install record set.
    subprocess.run(["git", "-C", str(release), "init", "-q"], check=True)
    _commit(release, "release")
    _install_all(home, release)
    duty = next(d for d in duties.declared(checkout, home, source=release)
                if d["name"] == "rust-measurement")
    # The checker itself is the real one; only its target source trees differ.
    command = duty["command"]
    command[1] = str(CHECK)
    proc = subprocess.run(command + ["--roles", "senses", "--max-load", "100000",
                                     "--max-cpu-pressure", "100000",
                                     "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0",
                                     "--no-artifact"], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert "3 entries" in proc.stdout


def test_history_appends_a_completed_sample_with_its_guard(tmp_path):
    # 10.45's 60 bar rests on one measured point; the history is where the next
    # calibration gets a curve, so a sample must keep both the reading and the
    # pressure it was taken under.
    home = tmp_path / "site"
    home.mkdir()
    _install_all(home, REPO)
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(REPO),
         "--roles", "senses", "--cpu-trigger", "1000", "--rss-trigger-kb", "10000000",
         "--max-load", "100000", "--max-cpu-pressure", "100000",
         "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"],
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    lines = (home / "artifacts" / "rust-plan-20261107"
             / "rust-measurement-history.jsonl").read_text().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["verdict"] == "green" and record["readings"][0]["role"] == "senses"
    assert "cpu_pressure_some_avg10" in record["guard"]


def test_history_records_a_guard_skip_with_the_facts_it_saw(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(REPO),
         "--roles", "senses", "--max-load", "-1", "--quiet-wait-s", "0"],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 3 and "skipped, host busy" in proc.stderr
    record = json.loads((home / "artifacts" / "rust-plan-20261107"
                         / "rust-measurement-history.jsonl").read_text().splitlines()[0])
    assert record["verdict"] == "skipped" and "loadavg" in record["skip"]
    # The facts recorded are the ones the guard refused on: load above the -1 bar.
    assert record["guard"]["load_bar"] == -1.0
    assert record["guard"]["load1"] > record["guard"]["load_bar"]


def test_history_is_bounded_to_the_newest_lines(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    mod = check_module()
    path = home / mod.ARTIFACT_DIR / "rust-measurement-history.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join('{"n":%d}\n' % i for i in range(5)))
    mod.append_history(home, {"n": 5}, max_lines=3)
    assert path.read_text().splitlines() == ['{"n":3}', '{"n":4}', '{"n":5}']


def _commit(repo: Path, message: str) -> str:
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.invalid",
                    "-c", "user.name=t", "commit", "-qm", message], check=True)
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _rust_release(tmp_path: Path) -> Path:
    """A release worktree: one crate, and the package the fold child imports."""
    repo = tmp_path / "release"
    (repo / "rust" / "mishe-tape" / "src").mkdir(parents=True)
    (repo / "rust" / "mishe-tape" / "Cargo.toml").write_text("[package]\nname='mishe-tape'\n")
    (repo / "rust" / "mishe-tape" / "src" / "main.rs").write_text("fn main() {}\n")
    package = repo / "src" / "mishe_tauftauf"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "feed.py").write_text(
        "class Feed:\n"
        "    def __init__(self, home): pass\n"
         "    def role_entries(self, role, _force_full=False): return [None] * 3\n")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    _commit(repo, "release with the installed bytes")
    return repo


def _install(home: Path, repo: Path) -> Path:
    """An install record whose sha256 matches the bytes and whose commit is HEAD."""
    import hashlib

    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    body = bin_dir / "mishe-tape"
    body.write_bytes(b"frame the tape\n")
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
    (bin_dir / "mishe-tape.install.json").write_text(json.dumps({
        "binary": "mishe-tape",
        "sha256": hashlib.sha256(body.read_bytes()).hexdigest(),
        "source_commit": commit,
    }))
    return body


def _install_all(home: Path, repo: Path) -> None:
    """A record for every crate the checker knows, all built from repo's HEAD.

    The checker will not report GREEN unless it could verify the installed bytes,
    so a test that drives the CPU verdict needs a complete install set.
    """
    import hashlib

    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
    for binary in check_module().CRATES:
        body = bin_dir / binary
        body.write_bytes(b"built bytes for " + binary.encode() + b"\n")
        (bin_dir / f"{binary}.install.json").write_text(json.dumps({
            "binary": binary,
            "sha256": hashlib.sha256(body.read_bytes()).hexdigest(),
            "source_commit": commit,
        }))


def test_binary_provenance_is_clean_when_the_crates_match_the_installed_bytes(tmp_path):
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    facts = mod.binary_provenance(home, repo)
    assert facts["checked"] == len(mod.CRATES)
    assert facts["drift"] == [] and facts["broken"] == []
    assert facts["ahead"] == []  # an install at the release commit is not "newer"
    assert facts["unknown"] is None


def test_promoted_component_provenance_uses_its_pointer_not_runtime_pin(tmp_path):
    import hashlib

    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    body = home / "bin" / "mishe-tape"
    install_record = json.loads((home / "bin" / "mishe-tape.install.json").read_text())
    source_commit = install_record["source_commit"]
    release = home / "components" / "mishe-tape" / "releases" / source_commit
    (release / "bin").mkdir(parents=True)
    digest = hashlib.sha256(body.read_bytes()).hexdigest()
    (release / "bin" / "mishe-tape").write_bytes(body.read_bytes())
    (release / "manifest.json").write_text(json.dumps({
        "name": "mishe-tape", "sha": source_commit, "bin_sha256": digest,
    }))
    (release.parent.parent / "current").symlink_to(release)

    # The runtime pin moves and carries different crate source; the installed
    # binary remains the verified bytes selected by the component pointer.
    (repo / "rust" / "mishe-tape" / "src" / "main.rs").write_text("fn main() { }\n")
    _commit(repo, "runtime release with different component source")
    facts = mod.binary_provenance(home, repo)
    assert facts["drift"] == [] and facts["broken"] == [] and facts["unknown"] is None

    # The component pointer remains authoritative: claiming a different source
    # commit in the install record is still RED even if the bytes hash correctly.
    install_record["source_commit"] = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    (home / "bin" / "mishe-tape.install.json").write_text(json.dumps(install_record))
    facts = mod.binary_provenance(home, repo)
    assert len(facts["drift"]) == 1 and "promoted component" in facts["drift"][0]


@pytest.mark.parametrize("manifest_text", ["null", "[]", '"mishe-tape"'])
def test_non_object_component_manifest_reads_unknown_instead_of_crashing(tmp_path, manifest_text):
    # A manifest that decodes to null or an array has no .get: before the guard this
    # raised AttributeError out of binary_provenance, which the caller's except tuple
    # does not catch, so the whole check crashed instead of reporting UNKNOWN.

    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    body = home / "bin" / "mishe-tape"
    source_commit = json.loads((home / "bin" / "mishe-tape.install.json").read_text())["source_commit"]
    release = home / "components" / "mishe-tape" / "releases" / source_commit
    (release / "bin").mkdir(parents=True)
    (release / "bin" / "mishe-tape").write_bytes(body.read_bytes())
    (release / "manifest.json").write_text(manifest_text)
    (release.parent.parent / "current").symlink_to(release)

    facts = mod.binary_provenance(home, repo)
    assert facts["checked"] == len(mod.CRATES)
    assert facts["drift"] == [] and facts["broken"] == []
    assert "mishe-tape: promoted component provenance unreadable" in facts["unknown"]
    assert "not an object" in facts["unknown"]

def test_binary_provenance_flags_crate_source_newer_than_the_installed_bytes(tmp_path):
    # The plan's 10.46 gap: $SITE/bin is not refreshed by a pin move, so a release
    # can carry crate source newer than the bytes the consumer execs.
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    (repo / "rust" / "mishe-tape" / "src" / "main.rs").write_text("fn main() { }\n")
    _commit(repo, "newer crate source")
    facts = mod.binary_provenance(home, repo)
    assert facts["checked"] == len(mod.CRATES)
    assert len(facts["drift"]) == 1 and "mishe-tape" in facts["drift"][0]
    assert facts["broken"] == []


def test_binary_provenance_examples_change_is_not_drift(tmp_path):
    # 2026-12-13: the records differential harnesses added under
    # rust/mishe-records/examples/ made the hourly duty read RED against
    # install 5014c639 even though no compiled input changed. Cargo builds
    # examples as separate targets never linked into the installed binary,
    # so the drift pathspec covers only src/ plus the manifest files; a
    # real src/ change after the install must still flag.
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    (repo / "rust" / "mishe-tape" / "examples").mkdir(parents=True)
    (repo / "rust" / "mishe-tape" / "examples" / "harness.rs").write_text("fn main() {}\n")
    (repo / "rust" / "mishe-tape" / "CONTRACT.md").write_text("# contract\n")
    _commit(repo, "example harness and contract after the install")
    facts = mod.binary_provenance(home, repo)
    assert facts["drift"] == [] and facts["broken"] == []
    (repo / "rust" / "mishe-tape" / "src" / "main.rs").write_text("fn main() { }\n")
    _commit(repo, "compiled source after the install")
    facts = mod.binary_provenance(home, repo)
    assert len(facts["drift"]) == 1 and "mishe-tape" in facts["drift"][0]

def test_binary_provenance_toolchain_change_is_drift(tmp_path):
    # A rust-toolchain.toml bump changes the compiler that built the bytes,
    # so it must flag even with src/ untouched; the examples/ exemption must
    # not swallow it (2026-12-13 follow-up to 416da65d2).
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    (repo / "rust" / "mishe-tape" / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "9.99.0"\n')
    _commit(repo, "toolchain bump after the install")
    facts = mod.binary_provenance(home, repo)
    assert len(facts["drift"]) == 1 and "mishe-tape" in facts["drift"][0]

def test_binary_provenance_covers_the_role_view_the_verified_read_execs(tmp_path):
    # Plan 10.141: the role-view fold is most of a verified role read, and it
    # was missing from the provenance map, so a drifted or broken role-view
    # install would not have been reported at all.
    mod = check_module()
    repo = _rust_release(tmp_path)
    (repo / "rust" / "mishe-role-view" / "src").mkdir(parents=True)
    (repo / "rust" / "mishe-role-view" / "src" / "main.rs").write_text("fn main() {}\n")
    _commit(repo, "role-view crate")
    home = tmp_path / "site"
    _install_all(home, repo)
    facts = mod.binary_provenance(home, repo)
    assert "mishe-role-view" in facts["digests"]
    assert facts["drift"] == [] and facts["broken"] == []
    record_path = home / "bin" / "mishe-role-view.install.json"
    record = json.loads(record_path.read_text())
    record["source_commit"] = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD~1"], text=True).strip()
    record_path.write_text(json.dumps(record))
    facts = mod.binary_provenance(home, repo)
    assert len(facts["drift"]) == 1 and "mishe-role-view" in facts["drift"][0]


def test_binary_provenance_follows_a_crate_path_dependency(tmp_path):
    # role-view links ../mishe-records, so a records edit changes role-view's
    # compiled bytes while rust/mishe-role-view itself is untouched. Comparing
    # only the crate's own directory would report that install as clean.
    mod = check_module()
    repo = _rust_release(tmp_path)
    for crate, manifest in (
            ("mishe-records", "[package]\nname='mishe-records'\n"),
            ("mishe-role-view",
             "[package]\nname='mishe-role-view'\n"
             "[dependencies]\nmishe-records = { path = \"../mishe-records\" }\n")):
        (repo / "rust" / crate / "src").mkdir(parents=True)
        (repo / "rust" / crate / "Cargo.toml").write_text(manifest)
        (repo / "rust" / crate / "src" / "main.rs").write_text("fn main() {}\n")
    _commit(repo, "role-view links records")
    home = tmp_path / "site"
    _install_all(home, repo)
    assert mod.binary_provenance(home, repo)["drift"] == []

    (repo / "rust" / "mishe-records" / "src" / "lib.rs").write_text("pub fn f() {}\n")
    _commit(repo, "records source after the install")
    facts = mod.binary_provenance(home, repo)
    role_view = [line for line in facts["drift"] if line.startswith("mishe-role-view:")]
    assert len(role_view) == 1 and "mishe-records" in role_view[0]


def test_binary_provenance_built_ahead_of_release_is_not_drift(tmp_path):
    # 2026-11-25: the network mind installed 0.2.0 from 79c137c4, which is newer than the
    # served release 1257eb25. The release carries nothing those bytes lack, so it is named,
    # not flagged RED as drift.
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    (repo / "rust" / "mishe-tape" / "src" / "main.rs").write_text("fn main() { }\n")
    _commit(repo, "crate source the install is built from")
    _install_all(home, repo)
    subprocess.run(["git", "-C", str(repo), "reset", "--hard", "-q", "HEAD~1"], check=True)
    facts = mod.binary_provenance(home, repo)
    assert facts["checked"] == len(mod.CRATES)
    assert facts["drift"] == [] and facts["broken"] == [] and facts["unknown"] is None
    assert len(facts["ahead"]) == len(mod.CRATES) and "mishe-tape" in " ".join(facts["ahead"])


def test_binary_provenance_flags_bytes_that_no_longer_match_their_record(tmp_path):
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    (home / "bin" / "mishe-tape").write_bytes(b"not the built bytes\n")
    facts = mod.binary_provenance(home, repo)
    assert facts["checked"] == len(mod.CRATES) and facts["drift"] == []
    assert len(facts["broken"]) == 1 and "sha256" in facts["broken"][0]


def test_binary_provenance_names_a_crate_with_no_install_record(tmp_path):
    # A crate the resolver would refuse must not be silently dropped from the count
    # that the GREEN line advertises.
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    (home / "bin" / "mishe-records.install.json").unlink()
    facts = mod.binary_provenance(home, repo)
    assert facts["checked"] == len(mod.CRATES) - 1
    assert facts["unknown"] is not None and "mishe-records" in facts["unknown"]


def test_unreadable_provenance_names_every_crate_not_only_the_last(tmp_path):
    # Two independent gaps must both appear: a missing record used to overwrite
    # the earlier "cannot compare" reason, leaving a person with half the story.
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    (home / "bin" / "mishe-records.install.json").write_text(json.dumps({
        "binary": "mishe-records",
        "sha256": "0" * 64,
        "source_commit": "0" * 40,
    }))
    (home / "bin" / "mishe-unit-paths.install.json").unlink()
    facts = mod.binary_provenance(home, repo)
    assert "mishe-records" in facts["unknown"]
    assert "mishe-unit-paths" in facts["unknown"]


def test_installed_binary_drift_is_red_not_green(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    repo = _rust_release(tmp_path)
    _install(home, repo)
    (repo / "rust" / "mishe-tape" / "src" / "main.rs").write_text("fn main() { }\n")
    _commit(repo, "newer crate source")
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(repo),
         "--roles", "senses", "--cpu-trigger", "1000", "--rss-trigger-kb", "10000000",
         "--max-load", "100000", "--max-cpu-pressure", "100000",
         "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "RED installed Rust bytes" in proc.stderr and "mishe-tape" in proc.stderr
    record = json.loads((home / "artifacts" / "rust-plan-20261107"
                         / "rust-measurement-history.jsonl").read_text().splitlines()[0])
    assert record["verdict"] == "red" and record["binaries"]["drift"]


def test_installed_binary_from_dirty_source_is_red(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    repo = _rust_release(tmp_path)
    _install(home, repo)
    record_path = home / "bin" / "mishe-tape.install.json"
    record = json.loads(record_path.read_text())
    record["source_dirty"] = True
    record_path.write_text(json.dumps(record))
    facts = check_module().binary_provenance(home, repo)
    assert len(facts["dirty"]) == 1 and "mishe-tape" in facts["dirty"][0]
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(repo),
         "--roles", "senses", "--cpu-trigger", "1000", "--rss-trigger-kb", "10000000",
         "--max-load", "100000", "--max-cpu-pressure", "100000",
         "--max-mem-pressure", "100000", "--max-io-pressure", "100000",
         "--max-slice-cpu-full", "100000", "--min-free-kb", "0", "--no-artifact"],
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "built from uncommitted source" in proc.stderr and "mishe-tape" in proc.stderr


def test_sample_records_verified_release_and_imported_feed(tmp_path):
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(repo),
         "--roles", "senses", "--max-load", "100000", "--max-cpu-pressure", "100000",
         "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    artifact = json.loads((home / "artifacts" / "rust-plan-20261107" /
                           "rust-measurement-latest.json").read_text())
    commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    assert artifact["release"] == {"path": str(repo.resolve()), "commit": commit}
    assert artifact["readings"][0]["feed_path"] == str((repo / "src/mishe_tauftauf/feed.py").resolve())
    history = json.loads((home / "artifacts" / "rust-plan-20261107" /
                          "rust-measurement-history.jsonl").read_text())
    assert history["release"] == artifact["release"]


def test_changed_release_during_fold_is_unknown(tmp_path, monkeypatch, capsys):
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    original = mod.fold_role
    def change_then_fold(*args):
        reading = original(*args)
        # A comment keeps the release importable for the live variant's child,
        # while the dirty source is what release_identity must catch.
        path = repo / "src" / "mishe_tauftauf" / "feed.py"
        path.write_text(path.read_text() + "# release moved\n")
        return reading
    monkeypatch.setattr(mod, "fold_role", change_then_fold)
    assert mod.main(["--home", str(home), "--repo", str(repo), "--roles", "senses",
                     "--max-load", "100000", "--max-cpu-pressure", "100000",
                     "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"]) == 3
    assert "UNKNOWN" in capsys.readouterr().err
    record = json.loads((home / mod.ARTIFACT_DIR / "rust-measurement-history.jsonl").read_text())
    assert record["verdict"] == "unknown"


def test_binary_changed_during_fold_is_unknown(tmp_path, monkeypatch, capsys):
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    original = mod.fold_role
    def change_then_fold(*args):
        reading = original(*args)
        (home / "bin/mishe-tape").write_bytes(b"different executable")
        return reading
    monkeypatch.setattr(mod, "fold_role", change_then_fold)
    assert mod.main(["--home", str(home), "--repo", str(repo), "--roles", "senses",
                     "--max-load", "100000", "--max-cpu-pressure", "100000",
                     "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"]) == 3
    assert "installed binary provenance changed" in capsys.readouterr().err


def test_wrong_import_path_is_unknown(tmp_path, monkeypatch, capsys):
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    original = mod.fold_role
    def wrong_import(repo, home, role, timeout, variant="forced"):
        reading = original(repo, home, role, timeout, variant)
        if variant == "live":
            reading["feed_path"] = "/other/feed.py"
        return reading
    monkeypatch.setattr(mod, "fold_role", wrong_import)
    assert mod.main(["--home", str(home), "--repo", str(repo), "--roles", "senses",
                     "--max-load", "100000", "--max-cpu-pressure", "100000",
                     "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"]) == 3
    assert "fold imported feed from outside" in capsys.readouterr().err


def test_simultaneous_provenance_failures_remain_in_diagnostics(tmp_path, monkeypatch, capsys):
    mod = check_module()
    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    _install_all(home, repo)
    (repo / "src/untracked.py").write_text("# dirty source\n")
    original = mod.fold_role

    def change_during_fold(*args):
        reading = original(*args)
        (home / "bin/mishe-tape").write_bytes(b"different executable")
        reading["feed_path"] = "/other/feed.py"
        return reading

    monkeypatch.setattr(mod, "fold_role", change_during_fold)
    assert mod.main(["--home", str(home), "--repo", str(repo), "--roles", "senses",
                     "--max-load", "100000", "--max-cpu-pressure", "100000",
                     "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"]) == 3
    stderr = capsys.readouterr().err
    artifact = json.loads((home / mod.ARTIFACT_DIR / "rust-measurement-latest.json").read_text())
    history = json.loads((home / mod.ARTIFACT_DIR / "rust-measurement-history.jsonl").read_text())
    assert history["verdict"] == "unknown"
    for reason in ("release source has uncommitted or untracked changes",
                   "installed binary provenance changed during sampling",
                   "fold imported feed from outside the release"):
        assert reason in stderr
        assert reason in artifact["provenance_error"]
        assert reason in history["provenance_error"]


def test_fold_uses_release_source_despite_stale_bytecode(tmp_path):
    import py_compile

    repo = _rust_release(tmp_path)
    home = tmp_path / "site"
    (repo / ".gitignore").write_text("__pycache__/\n")
    _commit(repo, "ignore Python caches")
    feed = repo / "src/mishe_tauftauf/feed.py"
    source = feed.read_text()
    altered = source.replace("* 3", "* 9")
    assert len(source) == len(altered) and source != altered
    stamp = 1700000000
    feed.write_text(altered)
    os.utime(feed, (stamp, stamp))
    py_compile.compile(str(feed), doraise=True)
    feed.write_text(source)
    os.utime(feed, (stamp, stamp))
    assert not subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain", "--", "src"], text=True)

    reading = check_module().fold_role(repo, home, "senses", 30)
    assert reading["entries"] == 3


def _child_reading(tmp_path, feed_source):
    mod = check_module()
    pkg = tmp_path / "mishe_tauftauf"
    pkg.mkdir(exist_ok=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "feed.py").write_text(feed_source)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(tmp_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", mod.CHILD, str(tmp_path), "probe", "live"],
        capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_child_cpu_is_attributed_to_each_executable(tmp_path):
    # Popen's waitpid discards rusage; wait4 returns it. A fold launching two
    # children must name both, and their sum must equal the aggregate
    # children_cpu_s — otherwise the breakdown is a label with no measurement.
    source = (
        "import subprocess, sys\n"
        "class Feed:\n"
        "    def __init__(self, home): pass\n"
        "    def role_entries(self, role, _force_full=False):\n"
        "        subprocess.run([sys.executable, '-c', 'sum(range(200000))'], check=True)\n"
        "        subprocess.run(['/bin/sh', '-c',\n"
        "                        'i=0; while [ $i -lt 20000 ]; do i=$((i+1)); done'], check=True)\n"
        "        return [1, 2]\n"
    )
    reading = _child_reading(tmp_path, source)
    by_exe = reading["child_cpu_by_exe"]
    assert set(by_exe) == {os.path.basename(sys.executable), "sh"}, by_exe
    assert any(secs > 0 for secs in by_exe.values()), by_exe
    assert abs(sum(by_exe.values()) - reading["children_cpu_s"]) < 0.05, reading
    split = reading["child_cpu_split_by_exe"]
    assert set(split) == set(by_exe), split
    for name, parts in split.items():
        assert parts["user"] >= 0 and parts["system"] >= 0, parts
        assert abs(parts["user"] + parts["system"] - by_exe[name]) < 0.01, (name, parts, by_exe)
    assert abs(sum(p["user"] + p["system"] for p in split.values())
               - reading["children_cpu_s"]) < 0.05, reading
    assert reading["cpu_pressure_some_avg10_before"] is not None
    assert reading["cpu_pressure_some_avg10_after"] is not None
    assert reading["io_pressure_some_avg10_before"] is not None
    assert reading["io_pressure_some_avg10_after"] is not None


@pytest.mark.parametrize("cache_result, expected", [(object(), False), (None, True)])
def test_live_child_observes_the_persisted_role_cache_result(tmp_path, cache_result, expected):
    # This fake isolates the observer contract: only an actual cache-loader
    # call can establish hit/miss; a result outside that branch stays UNKNOWN.
    source = (
        "class Feed:\n"
        "    def __init__(self, home): pass\n"
        "    def _load_role_cache(self, *args): return CACHE_RESULT\n"
        "    def role_entries(self, role, _force_full=False):\n"
        "        if not _force_full: self._load_role_cache(None, role, None)\n"
        "        return [1]\n"
    ).replace("CACHE_RESULT", "None" if cache_result is None else "object()")
    reading = _child_reading(tmp_path, source)
    assert reading["role_cache_miss"] is expected


def test_live_child_leaves_cache_state_unknown_when_cache_branch_is_not_reached(tmp_path):
    source = (
        "class Feed:\n"
        "    def __init__(self, home): pass\n"
        "    def _load_role_cache(self, *args): raise AssertionError('not called')\n"
        "    def role_entries(self, role, _force_full=False): return [1]\n"
    )
    reading = _child_reading(tmp_path, source)
    assert reading["role_cache_miss"] is None


def test_fold_context_publishes_io_and_memory_pressure_separately():
    # The 10.77 calm-host bar needs IO pressure. A context that prints memory
    # PSI under the `io psi` label hides contention and is not a detector.
    mod = check_module()
    reading = {
        "role": "senses", "elapsed_s": 12.5,
        "cpu_pressure_some_avg10_before": 1.0, "cpu_pressure_some_avg10_after": 2.0,
        "io_pressure_some_avg10_before": 3.0, "io_pressure_some_avg10_after": 4.0,
        "memory_pressure_some_avg10_before": 5.0, "memory_pressure_some_avg10_after": 6.0,
        "record_decisions": {"V": 7, "N": 0, "S": 0},
    }
    text = mod._fold_context([reading], {"load1": 2.5})
    assert "cpu psi 1->2 io psi 3->4 mem psi 5->6" in text, text
    assert "load1 2.5" in text and "V/N/S 7/0/0" in text, text

def test_fold_context_names_the_held_entry_count():
    # The peak-RSS band (plan 10.177) is only attributable to retention when the
    # fold line's held-entry count is published beside the RSS; a reading with
    # no fold line stays UNKNOWN rather than reading as zero.
    mod = check_module()
    reading = {"role": "senses", "elapsed_s": 1.5,
               "record_decisions": {"V": 7, "N": 0, "S": 0},
               "view_counts": {"view": 2166, "control": 2081, "inbox": 12,
                               "recent": 12, "sources": 65, "yield": 1}}
    assert "view 2166" in mod._fold_context([reading], {"load1": 1.0})
    reading["view_counts"] = None
    assert "view UNKNOWN" in mod._fold_context([reading], {"load1": 1.0})


def test_child_publishes_the_fold_lines_projection_counts(tmp_path):
    # The held-entry count is what the peak-RSS band (plan 10.177) is compared
    # against; without a fold line it stays UNKNOWN rather than a zero.
    source = (
        "class Feed:\n"
        "    def __init__(self, home): pass\n"
        "    def role_entries(self, role, _force_full=False): return [1]\n"
    )
    assert _child_reading(tmp_path, source)["view_counts"] is None


def test_child_cpu_breakdown_is_empty_when_no_child_ran(tmp_path):
    source = (
        "class Feed:\n"
        "    def __init__(self, home): pass\n"
         "    def role_entries(self, role, _force_full=False):\n"
        "        return [1]\n"
    )
    reading = _child_reading(tmp_path, source)
    assert reading["child_cpu_by_exe"] == {}
    assert reading["children_cpu_s"] == 0.0
    assert reading["child_cpu_split_by_exe"] == {}


@pytest.mark.usefixtures("pin_records_binary", "pin_tape_binary")
def test_fold_reports_verifier_decisions_and_checkpoint_rebuild(tmp_path):
    from mishe_tauftauf.feed import Feed, _encode_entry
    from mishe_tauftauf.records import prepare

    mod = check_module()
    feed = Feed(tmp_path)
    missing = mod.fold_role(REPO, tmp_path, "senses", 30)
    assert missing["record_decisions"] is None
    assert missing["checkpoint_rebuilt"] is None

    reference = prepare(tmp_path, {"fixture": True}, kind="event")
    feed.path.write_bytes(_encode_entry(1, "2026-11-21T16:00:00Z", "senses",
                                        f"Measurement fixture\n{reference}"))
    cold = mod.fold_role(REPO, tmp_path, "senses", 30)
    warm = mod.fold_role(REPO, tmp_path, "senses", 30)

    # The forced-fold child counts the exact V/N/S lines read by the existing
    # production drain. Missing tape/reference evidence remains UNKNOWN above.
    for reading in (cold, warm):
        decisions = reading["record_decisions"]
        assert isinstance(decisions, dict), reading
        assert set(decisions) == {"V", "N", "S"}, decisions
        assert sum(decisions.values()) >= 1, decisions
    assert cold["checkpoint_rebuilt"] is None
    assert warm["checkpoint_rebuilt"] is None
    assert cold["entries"] == warm["entries"]
    _install_all(tmp_path, REPO)
    green = run(tmp_path, "--max-load", "100000")
    assert green.returncode == 0, green.stderr
    assert "child cpu:" in green.stdout and "u/" in green.stdout, green.stdout

    record, = (tmp_path / "records").glob("*.json")
    record.unlink()
    failed = run(tmp_path, "--max-load", "100000")
    assert failed.returncode == 3
    assert "UNKNOWN fold failed" in failed.stderr and "record unavailable" in failed.stderr
    assert "GREEN" not in failed.stdout


@pytest.mark.usefixtures("pin_tape_binary")
def test_live_variant_observes_a_missing_cache_before_the_rebuild(tmp_path):
    from mishe_tauftauf.feed import Feed

    feed = Feed(tmp_path)
    feed.append("operator", "[dm] to=senses\nMeasurement fixture")
    feed.role_entries("senses")
    feed._role_cache_path("senses").unlink()
    _install_all(tmp_path, REPO)

    cold = run(tmp_path, "--max-load", "100000")
    assert cold.returncode == 0, cold.stderr
    assert "view equal, cache MISS" in cold.stdout

    warm = run(tmp_path, "--max-load", "100000")
    assert warm.returncode == 0, warm.stderr
    assert "view equal, cache hit" in warm.stdout


def test_cached_view_disagreeing_with_the_rebuild_is_red(tmp_path):
    # A role cache that serves fewer rows than the tape holds would hand a wake a
    # stale dossier. The digest comparison must name it and fail RED, not GREEN.
    repo = _rust_release(tmp_path)
    (repo / "src" / "mishe_tauftauf" / "feed.py").write_text(
        "class Feed:\n"
        "    def __init__(self, home): pass\n"
         "    def role_entries(self, role, _force_full=False):\n"
        "        return [1, 2, 3] if _force_full else [1, 2]\n")
    _commit(repo, "feed serving a stale cached view")
    home = tmp_path / "site"
    home.mkdir()
    _install_all(home, repo)
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(repo),
         "--roles", "senses", "--no-artifact", "--max-load", "100000",
         "--max-cpu-pressure", "100000", "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"],
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 2, (proc.returncode, proc.stderr)
    assert "cached role view" in proc.stderr and "senses" in proc.stderr


def test_cached_view_mismatch_on_a_moving_tape_is_unknown_not_red(tmp_path):
    # The tape grows between the cached read and the rebuild, so the two views
    # were built from different bytes. That is a sampling race: UNKNOWN (exit 3),
    # not a cache fault, and it must not be recorded as RED.
    repo = _rust_release(tmp_path)
    (repo / "src" / "mishe_tauftauf" / "feed.py").write_text(
        "class Feed:\n"
        "    def __init__(self, home): self.home = str(home)\n"
         "    def role_entries(self, role, _force_full=False):\n"
        "        with open(self.home + '/chat.log', 'a') as tape: tape.write('x')\n"
        "        return [1, 2, 3] if _force_full else [1, 2]\n")
    _commit(repo, "feed growing the tape during the pair")
    home = tmp_path / "site"
    home.mkdir()
    (home / "chat.log").write_text("")
    _install_all(home, repo)
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(home), "--repo", str(repo),
         "--roles", "senses", "--no-artifact", "--max-load", "100000",
         "--max-cpu-pressure", "100000", "--max-mem-pressure", "100000", "--max-io-pressure", "100000", "--max-slice-cpu-full", "100000", "--min-free-kb", "0"],
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 3, (proc.returncode, proc.stderr)
    assert "UNKNOWN the tape moved" in proc.stderr and "RED" not in proc.stderr


def test_cache_state_none_is_unknown_not_hit():
    # No tape: the feed never sets role_cache_miss, so the child emits null.
    # Null must not print as a cache hit.
    check = check_module()
    assert check._cache_state(None) == "UNKNOWN"
    assert check._cache_state(True) == "MISS"
    assert check._cache_state(False) == "hit"


def test_shallow_clone_hides_ancestry_instead_of_inventing_drift(tmp_path):
    # The live clone is shallow (.git/shallow grafts at the Nov 10 boundary), so an
    # install whose commit sits beyond that boundary reports no merge-base even
    # though it shares history with the pin. The diff that followed compared
    # unrelated branches and named drift (2026-12-12: tape-facts install
    # 0c0d7e6e against pin a256ce7b0, where the crate was already retired).
    # A real drift the clone can see must still be reported through the same path.
    mod = check_module()
    origin = tmp_path / "origin"
    crate = origin / "rust" / "mishe-tape"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text("[package]\nname='mishe-tape'\n")
    (crate / "src" / "main.rs").write_text("fn main() {}\n")
    subprocess.run(["git", "-C", str(origin), "init", "-q", "-b", "main"], check=True)
    _commit(origin, "base")
    subprocess.run(["git", "-C", str(origin), "checkout", "-qb", "install"], check=True)
    (crate / "src" / "main.rs").write_text("fn main() { installed() }\n")
    install = _commit(origin, "install source")
    subprocess.run(["git", "-C", str(origin), "checkout", "-q", "main"], check=True)
    (crate / "src" / "main.rs").write_text("fn main() { later() }\n")
    pin = _commit(origin, "pin source")
    clone = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", "--no-single-branch",
                    origin.as_uri(), str(clone)], check=True)
    assert subprocess.run(["git", "-C", str(clone), "merge-base", pin, install],
                          capture_output=True).returncode != 0  # the graft hides the base

    drift, why = mod._source_drift(clone, pin, install, "mishe-tape")
    assert drift is False and why is not None and "shallow" in why, (drift, why)

    # The guard must not swallow a drift it can actually see: with the full
    # history present, the same install still reports the changed source.
    drift, why = mod._source_drift(origin, pin, install, "mishe-tape")
    assert drift is True and "mishe-tape source differs" in why, (drift, why)


def test_busy_host_is_repolled_before_the_skip(monkeypatch, tmp_path, capsys):
    # 2026-12-15T18:21Z..2026-12-16T16:43Z the hourly run skipped 11 of 22 times
    # on one point-in-time PSI sample. A busy host is now re-polled for the quiet
    # wait, and only a host still busy after it is skipped (exit 3, UNKNOWN).
    mod = check_module()
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    (repo / "src" / "mishe_tauftauf").mkdir(parents=True)
    (repo / "src" / "mishe_tauftauf" / "feed.py").write_text("")
    polls = []
    monkeypatch.setattr(mod, "host_guard",
                        lambda *a, **k: (polls.append(1) or
                                         ("slice cpu pressure full avg10 21.2 above the 10 bar", {})))
    slept = []
    monkeypatch.setattr(mod.time, "sleep", lambda s: slept.append(s))
    rc = mod.main(["--home", str(home), "--repo", str(repo), "--no-artifact",
                   "--quiet-wait-s", "30"])
    assert rc == 3
    assert len(polls) == 3  # first sample plus two re-polls inside a 30 s wait
    assert slept == [mod.DEFAULT_QUIET_POLL_S, mod.DEFAULT_QUIET_POLL_S]
    assert "skipped, host busy" in capsys.readouterr().err


def test_refresh_dependents_turns_the_drift_detector_green_after_pin_move(tmp_path):
    from mishe_tauftauf import site_binaries
    mod = check_module()
    repo = _rust_release(tmp_path)
    for crate, manifest in (
            ("mishe-records", "[package]\nname='mishe-records'\n"),
            ("mishe-role-view", "[package]\nname='mishe-role-view'\n"
             "[dependencies]\nmishe-records = { path = \"../mishe-records\" }\n")):
        (repo / "rust" / crate / "src").mkdir(parents=True)
        (repo / "rust" / crate / "Cargo.toml").write_text(manifest)
        (repo / "rust" / crate / "src" / "main.rs").write_text("fn main() {}\n")
    _commit(repo, "two crates at the installed commit")
    home = tmp_path / "site"
    stale_home = tmp_path / "site-missing-cache"
    _install_all(home, repo)
    _install_all(stale_home, repo)
    (repo / "rust" / "mishe-records" / "src" / "lib.rs").write_text("pub fn f() {}\n")
    pin = _commit(repo, "records source after the install")

    # Controlled failure: with the refresh skipped, the unchanged detector names the drift.
    facts = mod.binary_provenance(home, repo)
    role_view = [line for line in facts["drift"] if line.startswith("mishe-role-view:")]
    assert len(role_view) == 1 and "mishe-records" in role_view[0]
    assert len([line for line in facts["drift"] if line.startswith("mishe-records:")]) == 1

    cache = tmp_path / "cache"
    for crate, binary in (("mishe-records", "mishe-records"), ("mishe-role-view", "mishe-role-view")):
        built = cache / crate / "release" / binary
        built.parent.mkdir(parents=True)
        built.write_bytes(b"\x7fELF" + binary.encode())
    entries = site_binaries.refresh_dependents(home, repo, pin, cache=cache)
    assert {e["binary"] for e in entries} == {"mishe-records", "mishe-role-view"}

    facts = mod.binary_provenance(home, repo)
    assert facts["checked"] == len(mod.CRATES)
    assert facts["drift"] == [] and facts["broken"] == [] and facts["unknown"] is None

    # Missing cache stays a fail-closed failure and the detector stays RED.
    with pytest.raises(ValueError, match="did not build"):
        site_binaries.refresh_dependents(stale_home, repo, pin, cache=tmp_path / "empty-cache")
    stale_facts = mod.binary_provenance(stale_home, repo)
    assert any(line.startswith("mishe-role-view:") for line in stale_facts["drift"])

"""The running floor of a wake or producer, read from its own cgroup leaf."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "wake-memory-floor.py"
FLOOR = 1610612736


def load():
    spec = importlib.util.spec_from_file_location("wake_memory_floor_check", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def check(monkeypatch):
    module = load()
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    return module


def leaf(tmp_path: Path, name: str, high) -> Path:
    directory = tmp_path / name
    directory.mkdir()
    (directory / "memory.high").write_text("max" if high is None else str(high), encoding="utf-8")
    return directory


def run(check, monkeypatch, leaves, capsys, floor=FLOOR):
    monkeypatch.setattr(check, "guarded_leaves", lambda root=check.PROC: leaves)
    code = check.main(["--home", "/nonexistent", "--floor", str(floor), "--persist", "0"])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def test_leaves_at_the_floor_are_green(check, monkeypatch, capsys, tmp_path):
    code, text = run(check, monkeypatch,
                     {"mishe-wake@health.service": leaf(tmp_path, "w", FLOOR),
                      "mishe-producer-ci.service": leaf(tmp_path, "p", FLOOR + 1)}, capsys)
    assert code == 0
    assert "GREEN 2 guarded unit(s)" in text


def test_a_leaf_below_the_floor_is_red_and_names_it(check, monkeypatch, capsys, tmp_path):
    code, text = run(check, monkeypatch,
                     {"mishe-wake@rust-plan.service": leaf(tmp_path, "w", 1073741824)}, capsys)
    assert code == 2
    assert "mishe-wake@rust-plan.service" in text
    assert "1073741824" in text and str(FLOOR) in text


def test_a_role_exception_leaf_at_the_shared_floor_is_red(check, tmp_path):
    """A declared role floor above the shared floor is red at the shared floor.
    Exercises inspect() role-floor mechanism (discover 1792M was reverted 2026-12-25)."""

    disc = leaf(tmp_path, "disc", FLOOR)
    op = leaf(tmp_path, "op", FLOOR)
    rows = check.inspect({"mishe-wake@discover.service": disc},
                         FLOOR, {"mishe-wake@discover.service": 1879048192})
    assert rows[0]["below"] is True
    assert rows[0]["floor"] == 1879048192
    rows = check.inspect({"mishe-wake@operator.service": op},
                         FLOOR, {"mishe-wake@discover.service": 1879048192})
    assert rows[0]["below"] is False


def test_a_low_reading_that_recovers_is_a_repair_not_a_fault(check, monkeypatch, capsys, tmp_path):
    directory = leaf(tmp_path, "w", 1073741824)

    def repair_during_the_window(seconds):
        (directory / "memory.high").write_text(str(FLOOR), encoding="utf-8")  # the guard's write

    monkeypatch.setattr(check.time, "sleep", repair_during_the_window)
    monkeypatch.setattr(check, "guarded_leaves",
                        lambda root=check.PROC: {"mishe-wake@health.service": directory})
    code = check.main(["--home", "/nonexistent", "--floor", str(FLOOR), "--persist", "3"])
    text = capsys.readouterr().out
    assert code == 0
    assert "GREEN" in text


def test_a_low_reading_that_becomes_unreadable_is_unknown(check, monkeypatch, capsys, tmp_path):
    directory = leaf(tmp_path, "w", 1073741824)
    monkeypatch.setattr(check.time, "sleep", lambda seconds: (directory / "memory.high").unlink())
    monkeypatch.setattr(check, "guarded_leaves",
                        lambda root=check.PROC: {"mishe-producer-ci.service": directory})
    code = check.main(["--floor", str(FLOOR), "--persist", "3"])
    captured = capsys.readouterr()
    assert code == 3
    assert "unreadable" in captured.err


def test_a_vanished_oneshot_cgroup_is_skipped_not_unknown(check, monkeypatch, capsys, tmp_path):
    directory = tmp_path / "gone"  # enumerated from /proc, cgroup removed before the read
    code, text = run(check, monkeypatch, {"mishe-producer-ci.service": directory}, capsys)
    assert code == 0
    assert "GREEN 0 guarded unit(s)" in text


def test_present_cgroup_with_missing_memory_high_is_unknown(check, monkeypatch, capsys, tmp_path):
    directory = tmp_path / "present"
    directory.mkdir()
    code, text = run(check, monkeypatch, {"mishe-producer-ci.service": directory}, capsys)
    assert code == 3
    assert "unreadable" in text


def test_oneshot_exiting_during_the_read_is_finished_not_unknown(check, monkeypatch, capsys, tmp_path):
    """Observed 2026-11-29 12:21Z: the host-capacity oneshot was enumerated, its cgroup
    lost memory.high mid-check, and the unit left /proc. Finished, so GREEN, not UNKNOWN."""
    directory = tmp_path / "exiting"
    directory.mkdir()  # present, but its memory.high is already gone
    calls = {"n": 0}

    def shrinking(root=check.PROC):
        calls["n"] += 1
        return {"mishe-producer-host-capacity.service": directory} if calls["n"] == 1 else {}

    monkeypatch.setattr(check, "guarded_leaves", shrinking)
    code = check.main(["--floor", str(FLOOR), "--persist", "0"])
    captured = capsys.readouterr()
    assert code == 0
    assert "GREEN 0 guarded unit(s)" in captured.out


def test_missing_file_with_unstatable_cgroup_is_unknown(check, monkeypatch, capsys, tmp_path):
    directory = tmp_path / "present"
    directory.mkdir()
    original_stat = Path.stat

    def denied(path, *args, **kwargs):
        if path == directory:
            raise PermissionError(13, "Permission denied", str(path))
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)
    code, text = run(check, monkeypatch, {"mishe-producer-ci.service": directory}, capsys)
    assert code == 3
    assert "unreadable" in text


def test_a_genuinely_unreadable_floor_is_unknown(check, monkeypatch, capsys, tmp_path):
    directory = leaf(tmp_path, "p", FLOOR)
    (directory / "memory.high").unlink()
    (directory / "memory.high").mkdir()  # EISDIR: present but unreadable, not vanished
    code, text = run(check, monkeypatch, {"mishe-producer-ci.service": directory}, capsys)
    assert code == 3
    assert "unreadable" in text


def test_a_vanished_oneshot_does_not_hide_a_real_low_floor(check, monkeypatch, capsys, tmp_path):
    gone = tmp_path / "gone"  # oneshot enumerated, then removed before the read
    low = leaf(tmp_path, "w", 1073741824)
    code, text = run(check, monkeypatch,
                     {"mishe-producer-ci.service": gone, "mishe-wake@health.service": low}, capsys)
    assert code == 2
    assert "mishe-wake@health.service" in text
    assert "mishe-producer-ci.service" not in text


def test_failed_unreadable_rescan_preserves_confirmed_low_floor(check, monkeypatch, capsys, tmp_path):
    low_unit = "mishe-wake@health.service"
    unreadable = tmp_path / "unreadable"
    unreadable.mkdir()
    leaves = {
        low_unit: leaf(tmp_path, "low", 1073741824),
        "mishe-producer-ci.service": unreadable,
    }
    scans = iter((leaves, leaves))

    def guarded_leaves(root=check.PROC):
        snapshot = next(scans, None)
        if snapshot is None:
            raise check.Undecidable("cannot enumerate /proc: simulated")
        return snapshot

    monkeypatch.setattr(check, "guarded_leaves", guarded_leaves)
    code = check.main(["--floor", str(FLOOR), "--persist", "0"])
    captured = capsys.readouterr()
    assert code == 2
    assert f"RED {low_unit} memory.high=1073741824" in captured.err


def test_a_below_floor_oneshot_that_finishes_is_not_a_fault(check, monkeypatch, capsys, tmp_path):
    """A producer sampled below floor whose process exits during the confirmation
    window must not page health: its cgroup is gone, so no floor was violated. A
    still-running low unit keeps UNKNOWN/RED (7e87b07f, 8ad00645)."""
    directory = leaf(tmp_path, "w", 1073741824)

    def leaves_shrink(root=check.PROC):
        if leaves_shrink.calls == 0:
            leaves_shrink.calls += 1
            return {"mishe-producer-ci.service": directory}
        return {}  # the oneshot's last process exited during the window

    leaves_shrink.calls = 0

    def remove_cgroup(seconds):
        (directory / "memory.high").unlink()
        directory.rmdir()

    monkeypatch.setattr(check.time, "sleep", remove_cgroup)
    monkeypatch.setattr(check, "guarded_leaves", leaves_shrink)
    code = check.main(["--floor", str(FLOOR), "--persist", "3"])
    captured = capsys.readouterr()
    assert code == 0
    assert "GREEN" in captured.out


def test_confirmation_enumeration_failure_keeps_the_unknown_contract(check, monkeypatch, capsys, tmp_path):
    """Undecidable at the confirmation re-read must still be UNKNOWN (exit 3),
    not an uncaught traceback (exit 1). Review finding on 9c22272d."""
    unit = "mishe-wake@health.service"
    directory = leaf(tmp_path, "w", 1073741824)

    def leaves_fail_on_confirmation(root=check.PROC):
        if leaves_fail_on_confirmation.calls == 0:
            leaves_fail_on_confirmation.calls += 1
            return {unit: directory}
        raise check.Undecidable("cannot enumerate /proc: simulated")

    leaves_fail_on_confirmation.calls = 0
    monkeypatch.setattr(check, "guarded_leaves", leaves_fail_on_confirmation)
    code = check.main(["--floor", str(FLOOR), "--persist", "3"])
    captured = capsys.readouterr()
    assert code == 3
    assert "cannot enumerate /proc: simulated" in captured.err

def test_a_non_numeric_memory_high_is_unknown(check, monkeypatch, capsys, tmp_path):
    code, text = run(check, monkeypatch,
                     {"mishe-producer-ci.service": leaf(tmp_path, "p", None)}, capsys)
    assert code == 3
    assert "unreadable" in text


def test_only_guarded_leaves_of_the_plant_slice_are_collected(tmp_path, monkeypatch):
    module = load()
    proc = tmp_path / "proc"
    proc.mkdir()
    mount = tmp_path / "cgroup"

    def proc_row(pid: str, path: str):
        d = proc / pid
        d.mkdir()
        (d / "cgroup").write_text(f"0::/user.slice/x.service/mishe-plants.slice/{path}\n", encoding="utf-8")

    proc_row("41", "mishe-wake@health.service")
    proc_row("42", "mishe-wake@health.service")           # same leaf, two processes
    proc_row("43", "mishe-producer-ci.service")
    proc_row("44", "android-body-perception.service")     # plant slice, not guarded
    proc_row("45", "mishe-wake@health.service/sub")       # nested, judged by its leaf
    other = proc / "46"
    other.mkdir()
    (other / "cgroup").write_text("0::/user.slice/other.slice/x.service\n", encoding="utf-8")
    monkeypatch.setattr(module, "cgroup_root", lambda: mount)

    leaves = module.guarded_leaves(proc)
    assert sorted(leaves) == ["mishe-producer-ci.service", "mishe-wake@health.service"]
    assert leaves["mishe-wake@health.service"] == mount / "user.slice/x.service/mishe-plants.slice/mishe-wake@health.service"


def test_a_nested_process_alone_still_maps_to_its_leaf(tmp_path, monkeypatch):
    """The nested row must not become the entry, in any /proc enumeration order.

    With only the nested process present there is no later leaf row to overwrite it,
    so a reader that stores the process's own path fails regardless of directory order
    (the promotion of a4a6e517 failed exactly that way under a different temp filesystem).
    """
    module = load()
    proc = tmp_path / "proc"
    (proc / "45").mkdir(parents=True)
    (proc / "45" / "cgroup").write_text(
        "0::/user.slice/x.service/mishe-plants.slice/mishe-wake@health.service/sub\n", encoding="utf-8")
    mount = tmp_path / "cgroup"
    monkeypatch.setattr(module, "cgroup_root", lambda: mount)

    leaves = module.guarded_leaves(proc)
    assert leaves == {"mishe-wake@health.service":
                      mount / "user.slice/x.service/mishe-plants.slice/mishe-wake@health.service"}


def test_unreadable_process_cgroup_makes_monitor_unknown(tmp_path, monkeypatch, capsys):
    module = load()
    proc = tmp_path / "proc"
    (proc / "123").mkdir(parents=True)
    target = proc / "123" / "cgroup"
    original = Path.read_text

    def denied(path, *args, **kwargs):
        if path == target:
            raise PermissionError(13, "Permission denied", str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", denied)
    monkeypatch.setattr(module, "cgroup_root", lambda: tmp_path / "cgroup")
    original_leaves = module.guarded_leaves
    monkeypatch.setattr(module, "guarded_leaves", lambda: original_leaves(proc))
    assert module.main(["--floor", str(FLOOR), "--persist", "0"]) == 3
    assert "123" in capsys.readouterr().err


def test_process_disappearing_during_enumeration_is_ignored(tmp_path, monkeypatch):
    module = load()
    proc = tmp_path / "proc"
    (proc / "123").mkdir(parents=True)
    monkeypatch.setattr(module, "cgroup_root", lambda: tmp_path / "cgroup")
    assert module.guarded_leaves(proc) == {}


def test_the_default_window_outlasts_the_guard_tick(check, monkeypatch, capsys, tmp_path):
    """The 3 s default equalled one guard tick plus a read, and 2026-12-15 01:52Z went RED
    on a health wake whose guard record shows every revert repaired. The window must
    cover a full tick, so it is strictly longer than wake_memory's poll interval."""
    from mishe_tauftauf import wake_memory

    assert check.PERSIST_DEFAULT > wake_memory.FLOOR_POLL_SECONDS


def test_a_repair_landing_late_in_the_window_is_not_red(check, monkeypatch, capsys, tmp_path):
    """A reload writes 1G back and the guard repairs it one tick later: the confirmation
    read must not see the un-repaired value and report a fault."""
    directory = leaf(tmp_path, "w", 1073741824)
    seen = {"n": 0}

    def repair_on_the_confirmation_read(root=check.PROC):
        seen["n"] += 1
        if seen["n"] == 2:  # the guard's write lands just before the re-read
            (directory / "memory.high").write_text(str(FLOOR), encoding="utf-8")
        return {"mishe-wake@health.service": directory}

    monkeypatch.setattr(check.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(check, "guarded_leaves", repair_on_the_confirmation_read)
    code = check.main(["--home", "/nonexistent", "--floor", str(FLOOR), "--persist", "5"])
    text = capsys.readouterr().out
    assert code == 0
    assert "GREEN" in text


def evidence(home: Path, name: str, unit: str, gap, *, directory: str = "wakes") -> Path:
    folder = home / directory
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.memory.json"
    events = [{"at": 100.0, "before": 1073741824, "after": FLOOR, "repaired": True}]
    if gap is not None:
        events[0]["gap"] = gap
    path.write_text(__import__("json").dumps(
        {"guard": {"unit": unit, "reverts": 1, "repaired": 1, "failed": 0, "events": events}}
    ), encoding="utf-8")
    return path


def test_a_recent_stalled_guard_event_is_found_across_wakes_and_signals(check, tmp_path):
    import os
    old = evidence(tmp_path, "old", "mishe-wake@old.service", 44.5)
    os.utime(old, (1.0, 1.0))
    evidence(tmp_path, "plain", "mishe-wake@plain.service", 2.0)
    evidence(tmp_path, "missing", "mishe-wake@missing.service", None)
    evidence(tmp_path, "prod", "mishe-producer-x.service", 44.5, directory="signals")
    found = check.stalled_guards(tmp_path, now=__import__("time").time(), window=300.0)
    assert [(row["unit"], round(row["gap"], 1)) for row in found] == [
        ("mishe-producer-x.service", 44.5)]


def test_recent_stalled_guard_evidence_reads_red_without_live_units(check, monkeypatch, capsys, tmp_path):
    evidence(tmp_path, "genome", "mishe-wake@genome.service", 44.5)
    monkeypatch.setattr(check, "guarded_leaves", lambda root=check.PROC: {})
    code = check.main(["--home", str(tmp_path), "--floor", str(FLOOR), "--persist", "0"])
    captured = capsys.readouterr()
    assert code == 2
    assert "mishe-wake@genome.service" in captured.err
    assert "44.5" in captured.err


def test_normal_guard_gap_and_missing_evidence_stay_green(check, monkeypatch, capsys, tmp_path):
    evidence(tmp_path, "plain", "mishe-wake@plain.service", 2.0)
    monkeypatch.setattr(check, "guarded_leaves", lambda root=check.PROC: {})
    code = check.main(["--home", str(tmp_path), "--floor", str(FLOOR), "--persist", "0"])
    assert code == 0

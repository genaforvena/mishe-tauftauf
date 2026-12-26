"""A wake restores its own memory floor when a protected host drop-in shadows it.

The generated unit declares ``MemoryHigh=1536M``; a protected host drop-in
declares ``MemoryHigh=1G`` and wins per systemd's drop-in precedence. At the
host's throttle the engine stalls and the wake runs out its budget instead of
working (2026-11-10: five MiniMax wakes timed out at 1800 s; the steward
unit's cgroup read ``memory.events high 588``). The floor is raised by writing
the unit's own cgroup ``memory.high``, which — unlike ``set-property --runtime``
— leaves no ``NeedDaemonReload`` mark (2026-11-15: a timer-started producer's
mark failed the moving-pin observation of 5d608cd9).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
import pytest

from mishe_tauftauf import early_floor, wake_memory

FLOOR = wake_memory.WAKE_MEMORY_HIGH_BYTES


class FakeCgroup:
    """A stand-in for one unit's cgroup directory holding memory.high/memory.max."""

    def __init__(self, tmp_path, *, memory_high, memory_max="max"):
        self.dir = Path(tmp_path)
        (self.dir / "memory.high").write_text(memory_high, encoding="utf-8")
        (self.dir / "memory.max").write_text(memory_max, encoding="utf-8")

    def high(self) -> str:
        return (self.dir / "memory.high").read_text(encoding="utf-8")


def install(monkeypatch, fake):
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda unit: fake.dir)


def test_own_cgroup_is_resolved_without_a_systemd_lookup(monkeypatch, tmp_path):
    """A reload burst can hold `systemctl show` for seconds; the own cgroup is local.

    Three delivery reloads at 2026-11-30 11:41:17-28Z rewrote two producers' 1G and
    wake-memory-floor saw it for 3 s while their guards had a systemd lookup to make.
    """
    unit = "mishe-producer-devto-article-duplication.service"
    relative = f"/mishe.slice/mishe-plants.slice/{unit}"
    control = tmp_path / relative.lstrip("/")
    control.mkdir(parents=True)
    (control / "memory.high").write_text(str(FLOOR), encoding="utf-8")
    monkeypatch.setattr(early_floor, "CGROUP_ROOT", str(tmp_path))
    monkeypatch.setattr(early_floor, "_own_cgroup", lambda: (unit, relative))
    monkeypatch.setattr(wake_memory.work_boundary, "unit_properties",
                        lambda *args, **kwargs: pytest.fail("systemd lookup in the guard path"))
    assert wake_memory.memory_high_path(unit) == control


def test_own_unguarded_unit_is_resolved_without_a_systemd_lookup(monkeypatch, tmp_path):
    """A delivery unit is outside early_floor's guarded prefixes but still resolves its own cgroup.

    Inside the rtail delivery unit the delivery-check tests monkeypatch ``subprocess.run``;
    a systemctl lookup there raised AttributeError and failed six script tests, blocking
    the promotion of the commit that added the guard.
    """
    from mishe_tauftauf import proc_table

    unit = "rtail-moving-pin-delivery-225035.service"
    control = tmp_path / "cgroup"
    control.mkdir()
    monkeypatch.setattr(early_floor, "_own_cgroup", lambda: None)
    monkeypatch.setattr(proc_table, "cgroup_unit_name", lambda pid: unit)
    monkeypatch.setattr(proc_table, "cgroup_dir", lambda pid: control)
    monkeypatch.setattr(wake_memory.work_boundary, "unit_properties",
                        lambda *args, **kwargs: pytest.fail("systemd lookup in the guard path"))
    assert wake_memory.memory_high_path(unit) == control


def test_another_unit_still_uses_the_systemd_main_pid(monkeypatch, tmp_path):
    from mishe_tauftauf import proc_table

    relative = "/mishe.slice/mishe-plants.slice/mishe-producer-other.service"
    control = tmp_path / relative.lstrip("/")
    monkeypatch.setattr(early_floor, "_own_cgroup",
                        lambda: ("mishe-producer-devto-article-duplication.service", relative))
    monkeypatch.setattr(wake_memory.work_boundary, "unit_properties",
                        lambda unit, *names: {"MainPID": "4242"})
    monkeypatch.setattr(proc_table, "cgroup_dir", lambda pid: control)
    assert wake_memory.memory_high_path("mishe-producer-other.service") == control


def test_a_throttled_unit_is_raised_to_the_floor(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high="1073741824")
    install(monkeypatch, fake)
    record = wake_memory.ensure_wake_memory_high("mishe-wake@health.service")
    assert record["applied"] is True
    assert record["before"] == 1073741824
    assert record["after"] >= FLOOR
    assert fake.high() == str(FLOOR)


def test_a_unit_already_above_the_floor_is_left_alone(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high="2147483648")
    install(monkeypatch, fake)
    record = wake_memory.ensure_wake_memory_high("mishe-wake@health.service")
    assert record["applied"] is False
    assert record["before"] == 2147483648
    assert fake.high() == "2147483648"


def test_an_unreadable_limit_never_claims_a_raise(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high="max")
    install(monkeypatch, fake)
    record = wake_memory.ensure_wake_memory_high("mishe-wake@health.service")
    assert record["applied"] is False
    assert record["before"] is None


def test_a_hard_ceiling_below_the_floor_is_reported_not_overridden(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high="1073741824", memory_max="1073741824")
    install(monkeypatch, fake)
    record = wake_memory.ensure_wake_memory_high("mishe-wake@health.service")
    assert record["applied"] is False
    assert "MemoryMax" in record["reason"]
    assert fake.high() == "1073741824"


def test_a_refused_write_is_not_reported_as_applied(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high="1073741824")
    install(monkeypatch, fake)
    monkeypatch.setattr(wake_memory, "_write_memory_high", lambda control_file, value: False)
    record = wake_memory.ensure_wake_memory_high("mishe-wake@health.service")
    assert record["applied"] is False
    assert record["after"] == 1073741824


def test_the_floor_is_never_above_the_hard_ceiling(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high="1073741824", memory_max=str(FLOOR))
    install(monkeypatch, fake)
    record = wake_memory.ensure_wake_memory_high("mishe-wake@health.service")
    assert record["applied"] is True


def test_an_unreadable_cgroup_is_recorded_not_raised(monkeypatch):
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda unit: None)
    record = wake_memory.ensure_wake_memory_high("mishe-wake@health.service")
    assert record["applied"] is False
    assert record["before"] is None
    assert "cgroup" in record["reason"]


def test_a_reload_that_lowers_the_floor_is_repaired(monkeypatch, tmp_path):
    """One `daemon-reload` writes the host's 1G back; the guard must put the floor back."""
    fake = FakeCgroup(tmp_path, memory_high=str(FLOOR))
    install(monkeypatch, fake)
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service")
    guard.check()                       # at the floor already: nothing to do
    assert (guard.reverts, guard.repaired) == (0, 0)
    (fake.dir / "memory.high").write_text("1073741824", encoding="utf-8")
    guard.check()                       # the reload's write arrives after the start
    assert guard.reverts == 1
    assert guard.repaired == 1
    assert guard.failed == 0
    assert guard.last_revert_at is not None
    assert fake.high() == str(FLOOR)


def test_a_guard_above_the_floor_counts_no_revert(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high=str(FLOOR))
    install(monkeypatch, fake)
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service")
    guard.check()
    assert (guard.reverts, guard.repaired, guard.failed) == (0, 0, 0)
    assert fake.high() == str(FLOOR)


def test_a_revert_the_guard_cannot_repair_is_counted(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high="1073741824")
    install(monkeypatch, fake)
    monkeypatch.setattr(wake_memory, "_write_memory_high", lambda control_file, value: False)
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service")
    guard.check()
    assert (guard.reverts, guard.repaired, guard.failed) == (1, 0, 1)
    assert fake.high() == "1073741824"
    assert guard.events == [{"at": guard.last_revert_at, "gap": None, "before": 1073741824,
                             "after": 1073741824, "repaired": False}]


def test_each_repaired_revert_records_its_time_and_value(monkeypatch, tmp_path):
    """Counts alone could not tell a late repair from an early one (2026-12-26 09:57Z)."""
    fake = FakeCgroup(tmp_path, memory_high=str(FLOOR))
    install(monkeypatch, fake)
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service")
    (fake.dir / "memory.high").write_text("1073741824", encoding="utf-8")
    guard.check()
    assert len(guard.events) == 1
    event = guard.events[0]
    assert event == {"at": guard.last_revert_at, "gap": None, "before": 1073741824,
                     "after": FLOOR, "repaired": True}
    assert guard.record()["events"] == guard.events


def test_the_guard_records_its_tick_count_and_longest_gap(monkeypatch, tmp_path):
    """A late repair must show whether the guard thread kept ticking or was not scheduled."""
    fake = FakeCgroup(tmp_path, memory_high=str(FLOOR))
    install(monkeypatch, fake)
    clock = iter([100.0, 100.5, 145.0])
    monkeypatch.setattr(wake_memory.time, "time", lambda: next(clock))
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service")
    guard.check()
    assert guard.record()["max_check_gap"] is None
    guard.check()
    guard.check()
    record = guard.record()
    assert record["ticks"] == 3
    assert record["last_check_at"] == 145.0
    assert record["max_check_gap"] == 44.5


def test_the_revert_event_records_the_tick_gap_before_the_repair(monkeypatch, tmp_path):
    """A starved guard thread shows its stall in the event's own gap (2026-12-26 09:57Z)."""
    fake = FakeCgroup(tmp_path, memory_high=str(FLOOR))
    install(monkeypatch, fake)
    clock = iter([100.0, 144.5])
    monkeypatch.setattr(wake_memory.time, "time", lambda: next(clock))
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service")
    guard.check()
    (fake.dir / "memory.high").write_text("1073741824", encoding="utf-8")
    guard.check()
    assert guard.events[0]["gap"] == 44.5


def test_the_revert_event_history_is_bounded(monkeypatch, tmp_path):
    fake = FakeCgroup(tmp_path, memory_high=str(FLOOR))
    install(monkeypatch, fake)
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service")
    for _ in range(wake_memory.REVERT_EVENTS_MAX + 4):
        (fake.dir / "memory.high").write_text("1073741824", encoding="utf-8")
        guard.check()
    assert len(guard.events) == wake_memory.REVERT_EVENTS_MAX
    assert guard.reverts == wake_memory.REVERT_EVENTS_MAX + 4
    assert guard.events[-1]["at"] == guard.last_revert_at


def test_the_guard_repairs_while_the_unit_runs(monkeypatch, tmp_path):
    """The thread, not just `check`, has to see a reload's write and undo it."""
    fake = FakeCgroup(tmp_path, memory_high=str(FLOOR))
    install(monkeypatch, fake)
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service", interval=0.01).start()
    try:
        (fake.dir / "memory.high").write_text("1073741824", encoding="utf-8")
        deadline = time.monotonic() + 5.0
        while fake.high() != str(FLOOR) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert fake.high() == str(FLOOR)
    finally:
        guard.stop()
    assert guard.repaired >= 1

def test_the_guard_repairs_a_revert_that_predates_its_start(monkeypatch, tmp_path):
    """A reload landing just before `start` must not wait out the first poll.

    The detector's persistence window (3 s) is only just above the guard's
    poll (2 s); a revert present before the thread starts would otherwise sit
    unrepaired for a full interval and trip the detector (2026-12-12 18:44Z).
    """
    fake = FakeCgroup(tmp_path, memory_high="1073741824")
    install(monkeypatch, fake)
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service", interval=60.0).start()
    try:
        assert fake.high() == str(FLOOR)
        assert (guard.reverts, guard.repaired, guard.failed) == (1, 1, 0)
    finally:
        guard.stop()


def test_the_guard_record_is_added_to_the_evidence_not_replacing_it(tmp_path):
    path = tmp_path / "wake.memory.json"
    path.write_text('{"unit": "mishe-wake@health.service", "applied": true}', encoding="utf-8")
    guard = wake_memory.MemoryFloorGuard("mishe-wake@health.service")
    wake_memory.record_guard(path, guard)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["applied"] is True
    assert record["guard"]["unit"] == "mishe-wake@health.service"
    assert record["guard"]["reverts"] == 0


def test_a_failed_dossier_write_still_stops_the_guard(tmp_path, monkeypatch):
    """The guard is started before the engine; a failure after it must still stop the thread.

    A dossier build or prompt write can raise before the engine runs. Started outside the
    try, the guard would keep re-writing the unit's ``memory.high`` until the process exits.
    """
    import pytest

    from mishe_tauftauf import wake
    from mishe_tauftauf.owed import Snapshot

    stopped: list[bool] = []

    class Guard:
        def stop(self):
            stopped.append(True)

        def record(self):
            return {"unit": "mishe-wake@genome.service", "reverts": 0, "repaired": 0, "failed": 0}

    monkeypatch.setattr(wake, "_restore_memory_floor",
                        lambda home, role, key: {"unit": "mishe-wake@genome.service"})
    monkeypatch.setattr(wake, "_start_memory_guard", lambda record, floor=None: Guard())
    monkeypatch.setattr(wake.dossier, "build", lambda *args, **kwargs: (_ for _ in ()).throw(
        RuntimeError("dossier build failed")))

    with pytest.raises(RuntimeError, match="dossier build failed"):
        wake._execute_engine(tmp_path, "genome", "wake-genome-fail", engine=None, now=1000.0,
                             snap=Snapshot(reasons=["inbox"], signal_revs={}), mail=[],
                             reconcile_of=None, repo=tmp_path, timeout=1)
    assert stopped == [True]

"""The pre-import floor raise closes the producer/wake startup throttle window."""
from __future__ import annotations

from mishe_tauftauf import early_floor, units

FLOOR = early_floor.FLOOR_BYTES
LOW = 1073741824


def plant(monkeypatch, tmp_path, *, unit="mishe-producer-restore-readiness.service",
          high=str(LOW), maximum="max", slice="/mishe-plants.slice"):
    root = tmp_path / "cgroup"
    leaf = root / slice.strip("/") / unit
    leaf.mkdir(parents=True)
    (leaf / "memory.high").write_text(high + "\n")
    (leaf / "memory.max").write_text(maximum + "\n")
    proc = tmp_path / "self.cgroup"
    proc.write_text(f"0::{slice}/{unit}\n")
    monkeypatch.setattr(early_floor, "CGROUP_ROOT", str(root))
    monkeypatch.setattr(early_floor, "CGROUP_FILE", str(proc))
    return leaf


def test_a_throttled_startup_unit_is_raised(monkeypatch, tmp_path):
    leaf = plant(monkeypatch, tmp_path)
    record = early_floor.raise_own_floor()
    assert record["unit"] == "mishe-producer-restore-readiness.service"
    assert record["before"] == LOW
    assert record["after"] == FLOOR
    assert record["applied"] is True
    assert leaf.joinpath("memory.high").read_text().strip() == str(FLOOR)


def test_a_floor_already_held_is_left_alone(monkeypatch, tmp_path):
    leaf = plant(monkeypatch, tmp_path, high=str(FLOOR))
    record = early_floor.raise_own_floor()
    assert record["applied"] is False
    assert leaf.joinpath("memory.high").read_text().strip() == str(FLOOR)


def test_an_unguarded_unit_is_not_touched(monkeypatch, tmp_path):
    leaf = plant(monkeypatch, tmp_path, unit="unrelated.service")
    record = early_floor.raise_own_floor()
    assert record["unit"] is None
    assert record["applied"] is False
    assert leaf.joinpath("memory.high").read_text().strip() == str(LOW)


def test_a_foreign_slice_is_not_touched(monkeypatch, tmp_path):
    leaf = plant(monkeypatch, tmp_path, slice="/other.slice")
    record = early_floor.raise_own_floor()
    assert record["unit"] is None
    assert record["applied"] is False
    assert leaf.joinpath("memory.high").read_text().strip() == str(LOW)


def test_a_hard_ceiling_below_the_floor_is_not_overridden(monkeypatch, tmp_path):
    leaf = plant(monkeypatch, tmp_path, maximum=str(LOW))
    record = early_floor.raise_own_floor()
    assert record["applied"] is False
    assert "ceiling" in record["reason"]
    assert leaf.joinpath("memory.high").read_text().strip() == str(LOW)


def test_an_unreadable_high_is_reported_not_written(monkeypatch, tmp_path):
    leaf = plant(monkeypatch, tmp_path, high="max")
    record = early_floor.raise_own_floor()
    assert record["applied"] is False
    assert record["before"] is None
    assert leaf.joinpath("memory.high").read_text() == "max\n"


def test_a_missing_cgroup_is_silent(monkeypatch, tmp_path):
    monkeypatch.setattr(early_floor, "CGROUP_FILE", str(tmp_path / "absent"))
    record = early_floor.raise_own_floor()
    assert record["unit"] is None
    assert record["applied"] is False


def test_declared_floors_share_the_early_value():
    assert units.WAKE_MEMORY_HIGH_BYTES == FLOOR
    assert units.PRODUCER_MEMORY_HIGH_BYTES == FLOOR

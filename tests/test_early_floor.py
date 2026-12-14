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


def test_discover_wake_floor_is_its_own_higher_value(monkeypatch, tmp_path):
    assert early_floor.floor_for_unit("mishe-wake@discover.service") == 1792 * 1024 * 1024
    assert early_floor.floor_for_unit("mishe-wake@operator.service") == FLOOR
    assert early_floor.floor_for_unit("mishe-producer-devto.service") == FLOOR
    leaf = plant(monkeypatch, tmp_path, unit="mishe-wake@discover.service", high=str(FLOOR))
    record = early_floor.raise_own_floor()
    assert record["applied"] is True
    assert record["after"] == 1792 * 1024 * 1024
    assert leaf.joinpath("memory.high").read_text().strip() == str(1792 * 1024 * 1024)


def test_declared_role_floors_agree_between_early_and_units():
    for role, declared in units.WAKE_MEMORY_HIGH_BY_ROLE.items():
        expected = int(declared.rstrip("M")) * 1024 * 1024
        assert units.wake_memory_high_bytes(role) == expected
        assert early_floor.WAKE_FLOOR_BYTES_BY_ROLE[role] == expected
        assert early_floor.floor_for_unit(f"mishe-wake@{role}.service") == expected


def test_temp_moves_to_the_spare_drive(monkeypatch, tmp_path):
    monkeypatch.setattr(early_floor, "SPARE_TMP", str(tmp_path))
    monkeypatch.setattr(early_floor.os.path, "ismount", lambda path: str(path) == str(tmp_path))
    monkeypatch.delenv("TMPDIR", raising=False)
    assert early_floor.point_temp_at_spare_drive() == str(tmp_path)
    assert early_floor.os.environ["TMPDIR"] == str(tmp_path)


def test_an_explicit_tmpdir_is_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(early_floor, "SPARE_TMP", str(tmp_path))
    monkeypatch.setattr(early_floor.os.path, "ismount", lambda path: True)
    monkeypatch.setenv("TMPDIR", "/somewhere/else")
    assert early_floor.point_temp_at_spare_drive() is None
    assert early_floor.os.environ["TMPDIR"] == "/somewhere/else"


def test_temp_stays_default_without_a_separate_spare_drive(monkeypatch):
    monkeypatch.setattr(early_floor.os.path, "ismount", lambda path: False)
    monkeypatch.delenv("TMPDIR", raising=False)
    assert early_floor.point_temp_at_spare_drive() is None
    assert "TMPDIR" not in early_floor.os.environ

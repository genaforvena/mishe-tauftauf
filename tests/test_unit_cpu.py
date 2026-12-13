import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mishe_tauftauf import unit_cpu


def _write_cpu(path: Path, usage: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "cpu.stat").write_text(f"usage_usec {usage}\nuser_usec 0\nsystem_usec 0\n", encoding="utf-8")


def test_verdict_attributes_units_and_reconciles_within_tolerance() -> None:
    before = (1_000_000, {"a.service": 100_000, "b.scope": 200_000})
    after = (2_000_000, {"a.service": 600_000, "b.scope": 380_000})
    # Root delta 1.0 s over a 1.0 s window is 100% of one core; units sum to 0.68 s, a 32% gap.
    reading = unit_cpu.unit_cpu_verdict([before, after], 1.0)
    assert reading["state"] == "drift"
    assert reading["unit_sum_usec"] == 680_000
    assert reading["root_usec"] == 1_000_000

    # Unit deltas 500 ms + 490 ms = 990 ms against a 1000 ms root delta: a 1% gap, within tolerance.
    ok_after = (2_000_000, {"a.service": 600_000, "b.scope": 690_000})
    reading = unit_cpu.unit_cpu_verdict([before, ok_after], 1.0)
    assert reading["state"] == "verified"
    assert round(reading["reconcile_gap"], 3) == 0.01
    assert reading["units"][0] == {"unit": "a.service", "usec": 500_000, "rate": 50.0}
    assert reading["sample"].startswith("mishe-plants.slice root=100.0% of one core units=99.0%")


def test_unit_born_in_window_is_attributed_in_full_and_exited_unit_is_named() -> None:
    before = (0, {"gone.scope": 50_000, "steady.service": 0})
    # The slice counter also holds the 50 ms the exited scope used, so it reads 550 ms.
    after = (550_000, {"steady.service": 400_000, "new.scope": 100_000})
    reading = unit_cpu.unit_cpu_verdict([before, after], 0.55)
    assert {row["unit"]: row["usec"] for row in reading["units"]} == {"steady.service": 400_000,
                                                                       "new.scope": 100_000}
    assert reading["exited_in_window"] == ["gone.scope"]
    # 50 ms of 550 ms is unattributed (9.1%), beyond tolerance: drift, not a quiet attribution.
    assert reading["state"] == "drift"
    assert round(reading["reconcile_gap"], 3) == 0.091


def test_recycled_name_with_a_lower_counter_is_not_counted() -> None:
    before = (0, {"x.scope": 900_000})
    after = (100_000, {"x.scope": 10_000})
    reading = unit_cpu.unit_cpu_verdict([before, after], 0.1)
    assert reading["unit_sum_usec"] == 0
    assert reading["units"] == []


def test_zero_root_delta_with_zero_units_is_idle_and_verified() -> None:
    reading = unit_cpu.unit_cpu_verdict([(5, {"a.service": 1}), (5, {"a.service": 1})], 1.0)
    assert reading["state"] == "verified"
    assert reading["reconcile_gap"] == 0.0


def test_backwards_root_counter_and_bad_window_are_unknown() -> None:
    assert unit_cpu.unit_cpu_verdict([(10, {}), (5, {})], 1.0)["state"] == "unknown"
    assert unit_cpu.unit_cpu_verdict([(0, {}), (0, {})], 0.0)["state"] == "unknown"


def test_transient_unit_seen_in_middle_snapshot_is_attributed() -> None:
    # A unit born after the first snapshot and gone by the last, but present across a
    # middle sub-window boundary, contributes both sub-window deltas. A 2-snapshot
    # verdict would miss it entirely and drift.
    reading = unit_cpu.unit_cpu_verdict([
        (0, {}),
        (200_000, {"short.service": 200_000}),
        (400_000, {"short.service": 400_000}),
        (600_000, {"a.service": 200_000}),
    ], 0.6)
    assert reading["state"] == "verified"
    assert reading["unit_sum_usec"] == 600_000
    assert reading["exited_in_window"] == ["short.service"]


def test_read_unit_cpu_samples_a_fake_slice_across_the_window(tmp_path: Path) -> None:
    slice_path = tmp_path / unit_cpu.SLICE
    _write_cpu(slice_path, 1_000)
    _write_cpu(slice_path / "tmux-spawn-a.scope", 100)
    _write_cpu(slice_path / "mishe-senses.service", 200)
    (slice_path / "not-a-unit").mkdir()

    def advance(_seconds: float) -> None:
        _write_cpu(slice_path, 1_000 + 300_000)
        _write_cpu(slice_path / "tmux-spawn-a.scope", 100 + 200_000)
        _write_cpu(slice_path / "mishe-senses.service", 200 + 100_000)

    # Patch the module's ``time`` name, not the process-global ``time.sleep``: the suite leaves
    # other threads running, and one of their sleeps would otherwise run ``advance`` early,
    # writing the after values before the baseline snapshot (2026-11-17: unit_sum 0 with root
    # 300000 failed the delivery check for 8594e897).
    module_time = SimpleNamespace(sleep=advance, monotonic=time.monotonic)
    with patch("mishe_tauftauf.unit_cpu.time", module_time):
        time.sleep(0.0)  # a stray sleep elsewhere in the process must not advance the fake slice
        assert (slice_path / "cpu.stat").read_text(encoding="utf-8").startswith("usage_usec 1000")
        reading = unit_cpu.read_unit_cpu(cgroup_root=tmp_path, sample_seconds=0.3)
    assert reading["id"] == unit_cpu.SENSE_ID
    assert reading["root_usec"] == 300_000
    assert reading["unit_sum_usec"] == 300_000
    assert reading["state"] == "verified"


def test_read_unit_cpu_is_unknown_when_the_slice_is_unreadable(tmp_path: Path) -> None:
    # Patch the module's ``time`` name, not the process-global ``time.sleep``: other threads in
    # the suite keep sleeping while this test runs, and their sleeps must not be rewritten.
    with patch("mishe_tauftauf.unit_cpu.time",
               SimpleNamespace(sleep=lambda seconds: None, monotonic=time.monotonic)):
        reading = unit_cpu.read_unit_cpu(cgroup_root=tmp_path)
    assert reading["state"] == "unknown"
    assert "not measured, not calm" in reading["sample"]


def test_sub_slice_child_is_attributed(tmp_path: Path) -> None:
    slice_path = tmp_path / unit_cpu.SLICE
    _write_cpu(slice_path, 1_000)
    _write_cpu(slice_path / "mishe-plants-android.slice", 100)
    _write_cpu(slice_path / "a.service", 200)

    def advance(_seconds: float) -> None:
        _write_cpu(slice_path, 1_000 + 300_000)
        _write_cpu(slice_path / "mishe-plants-android.slice", 100 + 180_000)
        _write_cpu(slice_path / "a.service", 200 + 120_000)

    module_time = SimpleNamespace(sleep=advance, monotonic=time.monotonic)
    with patch("mishe_tauftauf.unit_cpu.time", module_time):
        reading = unit_cpu.read_unit_cpu(cgroup_root=tmp_path, sample_seconds=0.3)
    assert reading["state"] == "verified"
    assert reading["unit_sum_usec"] == 300_000
    assert {row["unit"] for row in reading["units"]} == {"mishe-plants-android.slice", "a.service"}


def test_snapshot_brackets_the_root_read(tmp_path: Path) -> None:
    # The root counter advances during the unit listing (a fake slice whose root file is
    # rewritten between the two root reads): the snapshot must use the mean of the two
    # root reads, not the first. The verdict reconciles because the bracketed delta
    # matches the unit sum; an unbracketed first-read root would overstate the delta.
    slice_path = tmp_path / unit_cpu.SLICE
    _write_cpu(slice_path, 1_000)
    _write_cpu(slice_path / "a.service", 100)
    reads = {"n": 0}

    def advancing_usage(path: Path) -> int | None:
        if path == slice_path:
            reads["n"] += 1
            return 1_000 + (reads["n"] - 1) * 10_000
        return 100

    with patch("mishe_tauftauf.unit_cpu._usage", advancing_usage):
        snapshot = unit_cpu._snapshot(slice_path)
    assert snapshot is not None
    root, units = snapshot
    assert root == 6_000  # mean of 1_000 (first) and 11_000 (second)
    assert units == {"a.service": 100}


def test_snapshot_reads_every_unit_and_drops_only_unreadable_ones(tmp_path: Path) -> None:
    # The listing decodes bodies in one batch call: every direct unit is read
    # exactly once, non-units never, and a unit whose cpu.stat is missing or
    # faulting is dropped rather than silently counted as zero.
    slice_path = tmp_path / unit_cpu.SLICE
    _write_cpu(slice_path, 1_000)
    names = [f"unit-{index}.service" for index in range(12)] + ["z.scope"]
    for index, name in enumerate(names):
        _write_cpu(slice_path / name, 100 + index)
    (slice_path / "broken.service").mkdir()
    (slice_path / "faulty.service").mkdir()
    (slice_path / "faulty.service" / "cpu.stat").write_text(
        "usage_usec nope\n", encoding="utf-8")
    (slice_path / "not-a-unit").mkdir()
    reads: list[str] = []
    real_read = unit_cpu.read_cpu_stat_file

    def counting_read(path: Path) -> str | None:
        if path.parent.parent == slice_path:
            reads.append(path.parent.name)
        return real_read(path)

    with patch("mishe_tauftauf.unit_cpu.read_cpu_stat_file", counting_read):
        snapshot = unit_cpu._snapshot(slice_path)
    assert snapshot is not None
    _, units = snapshot
    assert units == {name: 100 + index for index, name in enumerate(names)}
    assert sorted(reads) == sorted([*names, "broken.service", "faulty.service"]), \
        "each unit read once, non-units never"

def test_snapshot_is_none_when_every_listed_unit_fails_to_decode(tmp_path: Path) -> None:
    # A whole-batch decoder failure returns all-None; converting that to an empty
    # unit map would let an unchanged root counter reconcile to verified idle on
    # attribution that was never measured. The snapshot must fail instead, while
    # a genuinely unit-less slice still returns an empty map.
    slice_path = tmp_path / unit_cpu.SLICE
    _write_cpu(slice_path, 1_000)
    _write_cpu(slice_path / "a.service", 100)
    _write_cpu(slice_path / "b.service", 200)
    with patch("mishe_tauftauf.unit_cpu.parse_cpu_stat_batch", return_value=[None, None]):
        assert unit_cpu._snapshot(slice_path) is None
    with patch("mishe_tauftauf.unit_cpu.parse_cpu_stat_batch", return_value=[]):
        assert unit_cpu._snapshot(slice_path) is None
    bare = tmp_path / "bare.slice"
    _write_cpu(bare, 1_000)
    assert unit_cpu._snapshot(bare) == (1_000, {})

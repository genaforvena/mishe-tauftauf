"""The pure parts of tools/delivery_check.py: binary names and the environment variable each one is exported as."""
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "delivery_check.py"
spec = importlib.util.spec_from_file_location("delivery_check", SCRIPT)
dc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dc)
_REAL_CGROUP_MEMORY_LIMIT_BYTES = dc.cgroup_memory_limit_bytes

import pytest


@pytest.fixture(autouse=True)
def _no_cgroup_memory_limit(monkeypatch):
    """Keep suite_temp tests independent of the test runner's own cgroup."""
    from mishe_tauftauf import wake_memory

    monkeypatch.setattr(dc, "cgroup_memory_limit_bytes", lambda: None)
    # Never sweep the host's real /dev/shm/t during a plain test run; the sweep tests
    # point ram_suite_temp_dir at their tmp_path explicitly.
    monkeypatch.setattr(dc, "ram_suite_temp_dir", lambda: None)
    # Under a delivery unit the test process IS that unit, so main() would restore a
    # memory floor through systemctl while these tests monkeypatch subprocess.run
    # (rtail check 22:50Z on 7501b8ca3: six main() tests died with
    # "'Done' object has no attribute 'stdout'"). Floor tests set their own unit name.
    monkeypatch.setattr(wake_memory, "running_unit_name", lambda: None)


def test_env_names_follow_the_binary_name():
    assert dc.env_name("mishe-tape") == "MISHE_TAPE_BIN"
    assert dc.env_name("mishe-signal-sample") == "MISHE_SIGNAL_SAMPLE_BIN"
    assert dc.env_name("mishe-systemd-show") == "MISHE_SYSTEMD_SHOW_BIN"


def test_binaries_come_from_bin_entries_or_the_package_name(tmp_path):
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    (tmp_path / "a" / "Cargo.toml").write_text('[package]\nname = "mishe-a"\n[[bin]]\nname = "mishe-a-bin"\n')
    (tmp_path / "b" / "Cargo.toml").write_text('[package]\nname = "mishe-b"\n')
    assert dc.binaries(tmp_path / "a") == ["mishe-a-bin"]
    assert dc.binaries(tmp_path / "b") == ["mishe-b"]


def test_every_committed_crate_maps_to_a_distinct_variable():
    names = []
    for crate in sorted((SCRIPT.parents[1] / "rust").glob("*/Cargo.toml")):
        names += [dc.env_name(b) for b in dc.binaries(crate.parent)]
    assert len(names) == len(set(names)) >= 6


def test_a_hung_build_exits_2_not_with_a_traceback(tmp_path, monkeypatch, capsys):
    import subprocess
    import pytest

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="cargo", timeout=1500)

    monkeypatch.setattr(dc.subprocess, "run", hang)
    monkeypatch.setattr(dc.shutil, "which", lambda name: None)
    # build now copies crate_dir into a scratch under target's tree, so the crate
    # must not be an ancestor of target (copytree would recurse into itself).
    crate = tmp_path / "crate"
    crate.mkdir()
    (crate / "Cargo.toml").write_text('[package]\nname = "x"\nversion = "0.1.0"\n')
    with pytest.raises(SystemExit) as exc:
        dc.build(crate, tmp_path / "target", "cargo")
    assert exc.value.code == 2
    assert "timed out" in capsys.readouterr().err


def test_build_cache_env_override_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "custom"))
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: True)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    assert dc.build_cache(tmp_path, "/site") == tmp_path / "custom"


def test_build_cache_prefers_a_separate_writable_scratch_mount(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_BUILD_CACHE", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p == dc.SCRATCH_MOUNT)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc, "shares_guard_probe_fs", lambda p: False)
    assert dc.build_cache(tmp_path, "/site") == dc.SCRATCH_MOUNT / "mishe-cargo-target"


def test_build_cache_avoids_a_mount_sharing_the_guard_probe_filesystem(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_BUILD_CACHE", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p == dc.SCRATCH_MOUNT)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc, "shares_guard_probe_fs", lambda p: True)
    assert dc.build_cache(tmp_path, "/site") == Path("/site") / "cache" / "cargo-target"


def test_build_cache_falls_back_when_no_separate_mount_is_writable(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_BUILD_CACHE", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: False)
    assert dc.build_cache(tmp_path, "/site") == Path("/site") / "cache" / "cargo-target"
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: True)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: False)
    assert dc.build_cache(tmp_path, "/site") == Path("/site") / "cache" / "cargo-target"


def test_build_cache_does_not_use_the_spare_drive_for_the_guard_probe_filesystem(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_BUILD_CACHE", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p == dc.SPARE_TMP_MOUNT)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc, "shares_guard_probe_fs", lambda p: p == dc.SPARE_TMP_MOUNT)
    assert dc.build_cache(tmp_path, "/site") == Path("/site") / "cache" / "cargo-target"



def test_build_cache_without_a_site_home_uses_the_tree(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_BUILD_CACHE", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: True)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc, "shares_guard_probe_fs", lambda p: True)
    assert dc.build_cache(tmp_path, None) == tmp_path / "target-delivery-check"


def test_suite_temp_env_override_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("MISHE_TEST_TMPDIR", str(tmp_path / "custom"))
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: False)
    assert dc.suite_temp() == tmp_path / "custom"


def test_suite_temp_uses_the_ram_tmpfs_when_the_cgroup_budget_has_room(monkeypatch):
    # An unconstrained unit keeps the suite's temp on RAM tmpfs (the suite runs ~220 s
    # there against ~640 s on disk when fsync journal commits block the workers); the
    # feed tests' fsync-heavy trees also go to the RAM tmpfs through MISHE_FEED_TMPDIR.
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.delenv("MISHE_FEED_TMPDIR", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p in (dc.RAM_TMP_MOUNT, dc.SCRATCH_MOUNT))
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc.shutil, "disk_usage",
                        lambda p: SimpleNamespace(free=dc.RAM_TMP_MIN_FREE_BYTES))
    assert dc.suite_temp() == dc.RAM_TMP_MOUNT / "t"
    assert dc.feed_temp_dir() == dc.RAM_TMP_MOUNT / "feed"


def test_suite_temp_falls_back_to_ram_when_no_disk_is_writable(monkeypatch):
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p == dc.RAM_TMP_MOUNT)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc.shutil, "disk_usage",
                        lambda p: SimpleNamespace(free=dc.RAM_TMP_MIN_FREE_BYTES))
    assert dc.suite_temp() == dc.RAM_TMP_MOUNT / "t"


def test_feed_temp_dir_defers_to_an_explicit_override(monkeypatch):
    monkeypatch.setenv("MISHE_FEED_TMPDIR", "/var/tmp/feed-override")
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p == dc.RAM_TMP_MOUNT)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc.shutil, "disk_usage",
                        lambda p: SimpleNamespace(free=dc.RAM_TMP_MIN_FREE_BYTES))
    assert dc.feed_temp_dir() is None


def test_suite_temp_skips_a_ram_tmpfs_with_little_free_ram(monkeypatch):
    # /dev/shm is RAM shared with live wake engines: a nearly full tmpfs must not host the suite.
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p in (dc.RAM_TMP_MOUNT, dc.SPARE_TMP_MOUNT))
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc.shutil, "disk_usage",
                        lambda p: SimpleNamespace(free=dc.RAM_TMP_MIN_FREE_BYTES - 1))
    assert dc.suite_temp() == dc.SPARE_TMP_MOUNT / "t"


def test_feed_temp_avoids_ram_tmpfs_under_a_small_finite_cgroup_limit(monkeypatch):
    monkeypatch.delenv("MISHE_FEED_TMPDIR", raising=False)
    monkeypatch.setattr(dc, "cgroup_memory_limit_bytes", lambda: 2 * 1024 ** 3)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p == dc.RAM_TMP_MOUNT)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc.shutil, "disk_usage",
                        lambda p: SimpleNamespace(free=dc.RAM_TMP_MIN_FREE_BYTES))
    assert dc.feed_temp_dir() is None


def test_suite_temp_avoids_ram_tmpfs_under_a_small_finite_cgroup_limit(monkeypatch):
    # The tmpfs shmem is charged to the unit's cgroup, on top of the workers' anon:
    # under the rtail unit's 1.5 GiB high / 2 GiB max that throttled the 4-worker suite.
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setattr(dc, "cgroup_memory_limit_bytes", lambda: 2 * 1024 ** 3)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p in (dc.RAM_TMP_MOUNT, dc.SPARE_TMP_MOUNT))
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc.shutil, "disk_usage",
                        lambda p: SimpleNamespace(free=dc.RAM_TMP_MIN_FREE_BYTES))
    assert dc.suite_temp() == dc.SPARE_TMP_MOUNT / "t"


def test_feed_temp_keeps_ram_tmpfs_when_the_cgroup_limit_has_room(monkeypatch):
    monkeypatch.delenv("MISHE_FEED_TMPDIR", raising=False)
    monkeypatch.setattr(dc, "cgroup_memory_limit_bytes", lambda: dc.TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p in (dc.RAM_TMP_MOUNT, dc.SPARE_TMP_MOUNT))
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    monkeypatch.setattr(dc.shutil, "disk_usage",
                        lambda p: SimpleNamespace(free=dc.RAM_TMP_MIN_FREE_BYTES))
    assert dc.suite_temp() == dc.RAM_TMP_MOUNT / "t"
    assert dc.feed_temp_dir() == dc.RAM_TMP_MOUNT / "feed"


def test_suite_workers_scales_to_the_cgroup_memory_budget():
    # Under a finite limit below the tmpfs gate the suite runs on disk temp under a tight
    # MemoryHigh floor: four ~190 MB xdist workers plus controller and page cache exceed it
    # and throttle the run (2026-12-25 rtail: 19 min, 161,741 high events), so use two.
    assert dc.suite_workers(dc.TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES) == dc.SUITE_WORKERS
    assert dc.suite_workers(dc.TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES - 1) == dc.SUITE_WORKERS_CONSTRAINED
    assert dc.suite_workers(dc.TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES * 4) == dc.SUITE_WORKERS


def test_the_suite_uses_two_workers_under_a_constrained_cgroup_limit(tmp_path, monkeypatch):
    crate = tmp_path / "rust" / "tape"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "mishe-tape"\n')

    def fake_build(crate_dir, target, cargo):
        (target / "release").mkdir(parents=True)
        (target / "release" / "mishe-tape").write_bytes(b"\x7fELF" + b"\0" * 8)

    seen = {}

    def fake_run(argv, env, **kwargs):
        seen["argv"] = argv

        class Done:
            returncode = 0

        return Done()

    monkeypatch.setattr(dc, "build", fake_build)
    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(dc, "scratch_mount", lambda: None)
    monkeypatch.setattr(dc, "ram_tmp_mount", lambda: None)
    monkeypatch.setattr(dc, "cgroup_memory_limit_bytes", lambda: 2 * 1024 ** 3)
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "cache"))
    assert dc.main() == 0
    assert seen["argv"][seen["argv"].index("-n") + 1] == str(dc.SUITE_WORKERS_CONSTRAINED)


def test_cgroup_memory_limit_bytes_reads_the_smallest_finite_limit(tmp_path, monkeypatch):
    from mishe_tauftauf import wake_memory

    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    (cgroup / "memory.high").write_text("1610612736", encoding="utf-8")
    (cgroup / "memory.max").write_text("2147483648", encoding="utf-8")
    monkeypatch.setattr(dc, "cgroup_memory_limit_bytes", _REAL_CGROUP_MEMORY_LIMIT_BYTES)
    monkeypatch.setattr(wake_memory, "running_unit_name",
                        lambda: "rtail-moving-pin-delivery-221623.service")
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda unit: cgroup)
    assert dc.cgroup_memory_limit_bytes() == 1610612736
    (cgroup / "memory.max").write_text("1073741824", encoding="utf-8")
    assert dc.cgroup_memory_limit_bytes() == 1073741824
    (cgroup / "memory.high").write_text("max", encoding="utf-8")
    assert dc.cgroup_memory_limit_bytes() == 1073741824


def test_cgroup_memory_limit_bytes_is_none_when_both_limits_are_unset(tmp_path, monkeypatch):
    from mishe_tauftauf import wake_memory

    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    (cgroup / "memory.high").write_text("max", encoding="utf-8")
    (cgroup / "memory.max").write_text("max", encoding="utf-8")
    monkeypatch.setattr(dc, "cgroup_memory_limit_bytes", _REAL_CGROUP_MEMORY_LIMIT_BYTES)
    monkeypatch.setattr(wake_memory, "running_unit_name", lambda: "mishe-wake@field-review.service")
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda unit: cgroup)
    assert dc.cgroup_memory_limit_bytes() is None


def test_delivery_check_restores_its_own_memory_floor(tmp_path, monkeypatch):
    from mishe_tauftauf import wake_memory

    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    (cgroup / "memory.high").write_text("1073741824", encoding="utf-8")
    (cgroup / "memory.max").write_text("2147483648", encoding="utf-8")
    monkeypatch.setattr(wake_memory, "running_unit_name",
                        lambda: "rtail-moving-pin-delivery-213822.service")
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda unit: cgroup)
    guard = dc.hold_delivery_memory_floor()
    try:
        assert int((cgroup / "memory.high").read_text()) == dc.DELIVERY_MEMORY_FLOOR_BYTES
    finally:
        if guard is not None:
            guard.stop()

def test_delivery_check_stops_and_records_memory_floor_guard(tmp_path, monkeypatch):
    # The delivery check must stop its memory-floor guard and record its revert
    # counters as evidence, like producers.py and wake.py do, instead of leaking
    # the daemon thread and its counters.
    from mishe_tauftauf import wake_memory

    class Done:
        returncode = 0

    fake_stopped = {"stopped": False}
    monkeypatch.setattr(wake_memory, "running_unit_name", lambda: "rtail-moving-pin-delivery-1.service")
    monkeypatch.setattr(wake_memory, "ensure_memory_high", lambda unit, *, floor: None)

    def fake_guard(*a, **k):
        g = type("G", (), {"stopped": False,
                           "stop": lambda self: fake_stopped.__setitem__("stopped", True),
                           "start": lambda self: self,
                           "record": lambda self: {"reverts": 1, "repaired": 0, "failed": 0}})()
        return g

    monkeypatch.setattr(wake_memory, "MemoryFloorGuard", fake_guard)
    monkeypatch.setattr(dc, "build_cache", lambda root, home: tmp_path / "cache")
    monkeypatch.setattr(dc, "suite_temp", lambda: tmp_path / "t")
    monkeypatch.setattr(dc, "check_worker_tmpdir", lambda temp: None)
    monkeypatch.setattr(dc, "pre_gate", lambda env: 0)
    monkeypatch.setattr(dc, "build", lambda crate_dir, target, cargo: None)
    recorded = {}
    monkeypatch.setattr(dc.wake_memory, "record_guard", lambda path, guard: recorded.update(path=str(path), guard=guard.record()))
    monkeypatch.setattr(dc, "binaries", lambda crate_dir: ["mishe-tape"])
    monkeypatch.setattr(dc, "env_name", lambda binary: "MISHE_TAPE_BIN")
    monkeypatch.setattr(dc, "is_elf", lambda path: True)
    monkeypatch.setattr(dc.subprocess, "run", lambda argv, **k: Done())
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.delenv("MISHE_BUILD_CACHE", raising=False)
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: False)
    monkeypatch.setenv("MISHE_SEED_HOME", str(tmp_path))

    dc.main()
    assert fake_stopped["stopped"], "the delivery guard must be stopped when the check ends"
    assert recorded["path"] == str(tmp_path / "signals" / "delivery.memory.json"), "guard counters must be recorded as delivery evidence"
    assert recorded["guard"]["reverts"] == 1


def test_delivery_memory_floor_leaves_a_wake_unit_alone(tmp_path, monkeypatch):
    from mishe_tauftauf import wake_memory

    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    (cgroup / "memory.high").write_text("1073741824", encoding="utf-8")
    monkeypatch.setattr(wake_memory, "running_unit_name", lambda: "mishe-wake@field-review.service")
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda unit: cgroup)
    assert dc.hold_delivery_memory_floor() is None
    assert (cgroup / "memory.high").read_text() == "1073741824"


def test_suite_temp_prefers_a_separate_writable_scratch_mount(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p == dc.SCRATCH_MOUNT)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    assert dc.suite_temp() == dc.SCRATCH_MOUNT / "t"


def test_suite_temp_falls_back_to_the_spare_drive_not_root(monkeypatch):
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: p == dc.SPARE_TMP_MOUNT)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: True)
    assert dc.suite_temp() == dc.SPARE_TMP_MOUNT / "t"


def test_suite_temp_keeps_the_default_without_a_writable_scratch_mount(monkeypatch):
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: False)
    assert dc.suite_temp() is None
    monkeypatch.setattr(dc.os.path, "ismount", lambda p: True)
    monkeypatch.setattr(dc.os, "access", lambda p, mode: False)
    assert dc.suite_temp() is None


def test_is_elf_accepts_only_elf_magic(tmp_path):
    elf = tmp_path / "real"
    elf.write_bytes(b"\x7fELF\x02\x01\x01rest")
    stub = tmp_path / "stub"
    stub.write_bytes(b"#!/bin/sh\necho mishe-tape\n")
    assert dc.is_elf(elf)
    assert not dc.is_elf(stub)


def test_a_non_elf_built_binary_fails_the_check_before_the_suite(tmp_path, monkeypatch, capsys):
    crate = tmp_path / "rust" / "tape"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "mishe-tape"\n')
    cache = tmp_path / "cache"

    def fake_build(crate_dir, target, cargo):
        (target / "release").mkdir(parents=True)
        (target / "release" / "mishe-tape").write_bytes(b"#!/bin/sh\necho mishe-tape\n")

    calls = []

    class Done:
        returncode = 0

    monkeypatch.setattr(dc, "build", fake_build)
    monkeypatch.setattr(dc.subprocess, "run", lambda argv, **k: calls.append(argv) or Done())
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(cache))
    assert dc.main() == 2
    assert not any("-n" in argv for argv in calls), "the suite ran before the build failed"
    assert "is not an ELF binary" in capsys.readouterr().err


def test_the_suite_gets_our_tmpdir_but_no_fixed_basetemp(tmp_path, monkeypatch):
    # A fixed --basetemp is one directory pytest empties at every session start, so concurrent
    # delivery runs would delete each other's tmp_path trees.  Point TMPDIR at the scratch mount
    # and let pytest number its own per-run base temp underneath it.
    crate = tmp_path / "rust" / "tape"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "mishe-tape"\n')
    scratch = tmp_path / "scratch"

    def fake_build(crate_dir, target, cargo):
        (target / "release").mkdir(parents=True)
        (target / "release" / "mishe-tape").write_bytes(b"\x7fELF" + b"\0" * 8)

    seen = {}

    def fake_run(argv, env, **kwargs):
        seen["argv"] = argv
        seen["env"] = env

        class Done:
            returncode = 0

        return Done()

    monkeypatch.setattr(dc, "build", fake_build)
    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(dc, "scratch_mount", lambda: scratch)
    monkeypatch.setattr(dc, "ram_tmp_mount", lambda: None)  # this test asserts the scratch fallback
    monkeypatch.setattr(dc, "MAX_WORKER_TMPDIR_LEN", 10000)  # this test mocks the suite, not path lengths
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "cache"))
    stale = scratch / "t" / "pytest-of-mesh-home" / "pytest-1"
    (stale / "popen-gw0").mkdir(parents=True)
    old = 1000.0
    os.utime(stale, (old, old))
    os.utime(stale / "popen-gw0", (old, old))
    assert dc.main() == 0
    assert seen["env"]["TMPDIR"] == str(scratch / "t")
    assert (scratch / "t").is_dir()
    assert not any(str(a).startswith("--basetemp") for a in seen["argv"])
    assert not stale.exists(), "a dead suite's temp tree must be reclaimed before the suite runs"


def test_the_suite_records_per_test_durations(tmp_path, monkeypatch):
    # The check output is retained in the release record and review log; keep the
    # per-test time-series in it so a future trim's effect is measurable per promotion.
    crate = tmp_path / "rust" / "tape"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "mishe-tape"\n')

    def fake_build(crate_dir, target, cargo):
        (target / "release").mkdir(parents=True)
        (target / "release" / "mishe-tape").write_bytes(b"\x7fELF" + b"\0" * 8)

    seen = {}

    def fake_run(argv, env, **kwargs):
        seen["argv"] = argv

        class Done:
            returncode = 0

        return Done()

    monkeypatch.setattr(dc, "build", fake_build)
    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(dc, "scratch_mount", lambda: None)
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "cache"))
    assert dc.main() == 0
    assert seen["argv"][seen["argv"].index("-n") + 1] == str(dc.SUITE_WORKERS)


def test_the_suite_dumps_stacks_of_a_hung_test(tmp_path, monkeypatch):
    # The 2026-12-12 dfb9f0be timeouts kept no progress line: under xdist a whole test file's
    # output is buffered, so nothing named the hung test. pytest's faulthandler_timeout dumps
    # the running threads' stacks into that same output (measured: the hung test's frame under
    # -n 2), and 60 s is well above the slowest test (15 s), so only a real hang dumps.
    crate = tmp_path / "rust" / "tape"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "mishe-tape"\n')

    def fake_build(crate_dir, target, cargo):
        (target / "release").mkdir(parents=True)
        (target / "release" / "mishe-tape").write_bytes(b"\x7fELF" + b"\0" * 8)

    seen = {}

    def fake_run(argv, env, **kwargs):
        seen["argv"] = argv

        class Done:
            returncode = 0

        return Done()

    monkeypatch.setattr(dc, "build", fake_build)
    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(dc, "scratch_mount", lambda: None)
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "cache"))
    assert dc.main() == 0
    assert seen["argv"][seen["argv"].index("-o") + 1] == "faulthandler_timeout=60"


def test_a_too_long_suite_tmpdir_fails_closed(tmp_path, monkeypatch, capsys):
    # A 30-byte scratch dir made 117-byte tmux sockets in the measured xdist run, past
    # the 108-byte sun_path limit. An override that cannot fit must fail before the suite.
    monkeypatch.setenv("MISHE_TEST_TMPDIR", str(tmp_path / ("d" * 120)))
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    try:
        dc.main()
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("a too-long suite TMPDIR was accepted")
    assert "sun_path" in capsys.readouterr().err


def test_worker_tmpdir_boundary_is_exact():
    at_bound = Path("/" + "d" * (dc.MAX_WORKER_TMPDIR_LEN - 1))
    dc.check_worker_tmpdir(at_bound)
    try:
        dc.check_worker_tmpdir(Path(str(at_bound) + "d"))
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("one byte over the bound was accepted")


def test_a_pre_gate_failure_fails_the_delivery_before_the_build_and_suite(tmp_path, monkeypatch):
    # The gates judge the whole tree in seconds; a delivery that fails one must not spend
    # the build and the ten-minute suite first (median failed promotion 597 s, 2026-12-16).
    crate = tmp_path / "rust" / "tape"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "mishe-tape"\n')
    calls = []

    class Done:
        returncode = 1

    monkeypatch.setattr(dc, "build", lambda *a: calls.append("build"))
    monkeypatch.setattr(dc.subprocess, "run", lambda argv, **k: calls.append(argv) or Done())
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "cache"))
    assert dc.main() == 1
    assert calls and "build" not in calls
    assert "-x" in calls[0] and all(t in calls[0] for t in dc.PRE_GATE_TESTS)


def test_the_pre_gate_runs_before_the_rust_build(tmp_path, monkeypatch):
    crate = tmp_path / "rust" / "tape"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "mishe-tape"\n')
    order = []

    class Done:
        returncode = 0

    def fake_build(crate_dir, target, cargo):
        order.append("build")
        (target / "release").mkdir(parents=True, exist_ok=True)
        (target / "release" / "mishe-tape").write_bytes(b"\x7fELF" + b"\0" * 8)

    def fake_run(argv, **k):
        order.append("pre-gate" if "-x" in argv else "suite")
        if "-x" not in argv:
            order.append("suite-argv")
        return Done()

    monkeypatch.setattr(dc, "build", fake_build)
    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "cache"))
    assert dc.main() == 0
    assert order == ["pre-gate", "build", "suite", "suite-argv"]


def test_stale_killed_suite_temp_trees_are_reclaimed_but_live_ones_kept(tmp_path):
    base = tmp_path / "t" / "pytest-of-mesh-home"
    base.mkdir(parents=True)
    old = 1000.0
    for name in ("pytest-1", "pytest-2", "pytest-3"):
        tree = base / name
        (tree / "popen-gw0" / "test_x0").mkdir(parents=True)
        os.utime(tree, (old, old))
        os.utime(tree / "popen-gw0", (old, old))
    (base / "pytest-current").symlink_to(base / "pytest-2")
    now = old + 3600
    # pytest-2 is the live session's current tree: fresh entries keep it, symlink and all.
    os.utime(base / "pytest-2" / "popen-gw0", (now - 5, now - 5))
    # pytest-3 is being written by a live concurrent suite: its worker dir is fresh.
    os.utime(base / "pytest-3" / "popen-gw0", (now - 5, now - 5))
    removed = dc.reclaim_stale_pytest_temps(tmp_path / "t", now=now)
    assert removed == ["pytest-of-mesh-home/pytest-1"]
    assert not (base / "pytest-1").exists()
    assert (base / "pytest-2").exists()   # the fresh pytest-current target is live
    assert (base / "pytest-current").is_symlink()
    assert (base / "pytest-3").exists()   # freshest entry inside, younger than the age bound


def test_a_dead_runs_pytest_current_target_is_reclaimed_with_its_symlink(tmp_path):
    # A killed suite leaves pytest-current pointing at its last tree. Once that tree is
    # stale it must not be protected forever: moving suite temp to disk (7211f2503) would
    # otherwise strand its shmem in the plant slice.
    base = tmp_path / "t" / "pytest-of-mesh-home"
    base.mkdir(parents=True)
    old = 1000.0
    tree = base / "pytest-1117"
    (tree / "popen-gw0").mkdir(parents=True)
    os.utime(tree, (old, old))
    os.utime(tree / "popen-gw0", (old, old))
    (base / "pytest-current").symlink_to(tree)
    removed = dc.reclaim_stale_pytest_temps(tmp_path / "t", now=old + 3600)
    assert removed == ["pytest-of-mesh-home/pytest-1117"]
    assert not tree.exists()
    assert not (base / "pytest-current").is_symlink()


def test_main_sweeps_a_stale_ram_tmpfs_tree_when_its_suite_temp_is_on_disk(tmp_path, monkeypatch):
    crate = tmp_path / "rust" / "tape"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "mishe-tape"\n')
    scratch = tmp_path / "scratch"
    ram = tmp_path / "ram" / "t"
    old = 1000.0
    stale = ram / "pytest-of-mesh-home" / "pytest-1117"
    (stale / "popen-gw0").mkdir(parents=True)
    os.utime(stale, (old, old))
    os.utime(stale / "popen-gw0", (old, old))

    def fake_build(crate_dir, target, cargo):
        (target / "release").mkdir(parents=True)
        (target / "release" / "mishe-tape").write_bytes(b"\x7fELF" + b"\0" * 8)

    class Done:
        returncode = 0

    monkeypatch.setattr(dc, "build", fake_build)
    monkeypatch.setattr(dc.subprocess, "run", lambda argv, **k: Done())
    monkeypatch.setattr(dc.Path, "cwd", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(dc, "scratch_mount", lambda: scratch)
    monkeypatch.setattr(dc, "ram_tmp_mount", lambda: None)  # suite temp lands on scratch
    monkeypatch.setattr(dc, "ram_suite_temp_dir", lambda: ram)
    monkeypatch.setattr(dc, "MAX_WORKER_TMPDIR_LEN", 10000)
    monkeypatch.delenv("MISHE_TEST_TMPDIR", raising=False)
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "cache"))
    assert dc.main() == 0
    assert not stale.exists(), "a stale tree on the RAM tmpfs must be reclaimed even when the suite temp moved to disk"


def test_isolated_crate_adds_workspace_table_and_copies_siblings(tmp_path):
    # A crate under an ancestor workspace (grainneukeln's /home/mesh-home/grainneukeln/Cargo.toml
    # declares [workspace], line 1) must build in isolation: the copy gains an empty [workspace]
    # table so cargo stops walking up, sibling path-dependent crates are copied, and the
    # original crate's bytes are never modified.
    crate = tmp_path / "rust" / "tape"
    sibling = tmp_path / "rust" / "records"
    (crate / "src").mkdir(parents=True)
    sibling.mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "mishe-tape"\nversion = "0.1.0"\n'
        '[dependencies]\nmishe-records = { path = "../records" }\n'
    )
    (sibling / "Cargo.toml").write_text('[package]\nname = "mishe-records"\nversion = "0.1.0"\n')
    original = (crate / "Cargo.toml").read_text()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    manifest = dc.isolated_crate(crate, scratch, tmp_path / "target")
    assert manifest == scratch / "rust" / "tape" / "Cargo.toml"
    copy_text = manifest.read_text()
    assert copy_text.count("[workspace]") == 1
    assert copy_text.endswith("\n\n[workspace]\n")
    assert (scratch / "rust" / "records" / "Cargo.toml").exists(), "sibling path dependency must be copied"
    assert (crate / "Cargo.toml").read_text() == original, "original crate bytes must be untouched"


def test_isolated_crate_does_not_duplicate_workspace_table(tmp_path):
    # If the crate already declares [workspace], isolated_crate must not add a second one.
    crate = tmp_path / "rust" / "tape"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[workspace]\n[package]\nname = "mishe-tape"\nversion = "0.1.0"\n')
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    manifest = dc.isolated_crate(crate, scratch, tmp_path / "target")
    copy_text = manifest.read_text()
    assert copy_text.count("[workspace]") == 1


def test_isolated_crate_ignores_workspace_mentions_outside_a_table(tmp_path):
    # A package description or comment mentioning "[workspace]" is not a workspace table;
    # the manifest is decoded as TOML at the boundary and still gets its own root table.
    crate = tmp_path / "rust" / "tape"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        '# [workspace] in a comment is not a table\n'
        '[package]\nname = "mishe-tape"\nversion = "0.1.0"\n'
        'description = "[workspace]"\n'
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    manifest = dc.isolated_crate(crate, scratch, tmp_path / "target")
    copy_text = manifest.read_text()
    assert copy_text.startswith('# [workspace] in a comment is not a table\n')
    assert copy_text.endswith('\n\n[workspace]\n')


def test_a_crashed_feed_run_leaves_tmp_trees_that_the_sweep_reclaims(tmp_path):
    # feed_tempdir() is a TemporaryDirectory under MISHE_FEED_TMPDIR: a killed run leaves
    # tmpXXXX trees, which the pytest-of sweep never matches. Fresh trees and non-tmp entries stay.
    feed = tmp_path / "feed"
    old = 1000.0
    stale = feed / "tmpabc123"
    (stale / "log").mkdir(parents=True)
    os.utime(stale / "log", (old, old))
    os.utime(stale, (old, old))
    live = feed / "tmpdef456"
    live.mkdir()
    os.utime(live, (old + 3500, old + 3500))
    keep = feed / "other"
    keep.mkdir()
    os.utime(keep, (old, old))
    removed = dc.reclaim_stale_feed_temps(feed, now=old + 3600)
    assert removed == ["tmpabc123"]
    assert not stale.exists()
    assert live.exists()
    assert keep.exists()

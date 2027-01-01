#!/usr/bin/env python3
"""The deterministic delivery check: run the repository-wide gates, build every Rust binary from this tree, then run the whole test suite on it.

The gates in ``PRE_GATE_TESTS`` run first (serially, ``-x``) because they judge the whole committed
tree in seconds; a failed delivery is then known before the build and the ten-minute suite.

Run with the release tree as the working directory (``mishe release advance`` does).  Each crate under
``rust/`` is built from its committed bytes (locked, offline, capped in memory and priority) and exported to
the tests as ``MISHE_<BINARY>_BIN``: the binary name without its ``mishe-`` prefix, upper-cased, dashes to
underscores (mishe-tape -> MISHE_TAPE_BIN, mishe-signal-sample -> MISHE_SIGNAL_SAMPLE_BIN).  A crate that
does not build fails the check: the suite must never run against a stale or missing binary.

Builds go to a shared target directory so an unchanged crate is reused between deliveries.  The
release build is fsync-heavy and blocks root fsync for seconds while it runs
(``checks/root-fs-stall.py``), so the target dir lives off the root filesystem when the scratch mount
is a separate writable filesystem (the same convention as ``operator/dual_probe.py``): the scratch
overriding both.  The suite's own temp follows the same rule (``suite_temp``): it is exported as
``TMPDIR``, so pytest's per-run numbered base temp (``pytest-of-<user>/pytest-N``, with its own
retention) lands on a writable tmpfs's short ``t`` directory when there is one (``/dev/shm``), else the
scratch mount or spare drive, else the environment default, with ``MISHE_TEST_TMPDIR`` overriding.  The
suite runs with ``suite_workers()`` xdist workers (four, or two when the unit's finite memory
limit is below the tmpfs gate); the temp must stay short
enough for a worker's tmux socket (``check_worker_tmpdir``).  Exit status is the suite's, or 2
when a build or the temp bound fails.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "src"))
from mishe_tauftauf import release_boundary, units, wake_memory  # noqa: E402

SCRATCH_MOUNT = Path("/mnt/mishe-scratch")
GUARD_PROBE_MOUNT = Path("/var/tmp")
# The spare drive (its own filesystem on this host). Used for the suite's temp when the scratch mount is
# absent, so pytest's tmp_path churn stays off the root filesystem (2026-11-26 health: a delivery run filled
# /tmp/pytest-of-mesh-home on root while root free fell toward the guard's 10 GiB trip).
SPARE_TMP_MOUNT = Path("/var/tmp")
RAM_TMP_MOUNT = Path("/dev/shm")
"""The tmpfs the suite's temp is preferred on when it is a writable tmpfs.

Measured 2026-12-12: the feed tests append ~400 1 KB entries, and every append fsyncs the tape,
the identity sqlite and the index file plus its directory. 400 appends took 40.4 s on the
spare drive (101 ms each) and 0.68 s on tmpfs (1.7 ms each); ``tests/test_feed.py`` took
222 s with ``TMPDIR`` on the spare drive and 6 s on tmpfs, both green. The suite's temp is
one run's tree (pytest keeps its own numbered retention), a few hundred MB on a 16 GB tmpfs.
"""
RAM_TMP_MIN_FREE_BYTES = 4 * 1024 ** 3
"""Free space a tmpfs must keep for the suite's temp to be placed on it.

The suite tree is a few hundred MB, but /dev/shm is RAM: it shares the host with live wake
engines, and a delivery run that filled it would fail other processes, not only itself.
Measured 2026-12-13: 16 GB shm, 107 MB used, 21 GB available of 31 GB RAM. Below this bound
the suite temp falls back to the scratch mount or spare drive, which only costs time.
"""
TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES = 3 * 1024 ** 3
"""Smallest finite cgroup memory limit that leaves room for the suite's tmpfs tree.

The suite tree on tmpfs grows to ~600-700 MB by the end of a run, charged as shmem to the
same cgroup as the xdist workers (~1 GB anonymous). In the sibling plant's
``rtail-moving-pin-delivery`` unit (MemoryHigh 1536 MiB after ``hold_delivery_memory_floor``,
MemoryMax 2 GiB) 4 workers reached 1.73 GiB and 98,000 high events with the tmpfs tree
(2026-12-25); disk temp is slower (feed tests 222 s vs 6 s) but keeps the cgroup under its
finite ceiling.
"""

SUITE_WORKERS = 4
"""Delivery-suite workers: CPUs are shared with live wake engines, so not ``-n auto``.

Measured on this host (2026-11-22, full suite, both green, 6230 passed / 14 skipped):
``-n 2`` 505.3 s wall, ``-n 4`` 373.9 s wall (load ~9 on 16 CPUs, 31 GB RAM).
Live check stage was mean 9m48s with two workers (63 promotions in 48 h to
2026-11-24), so four workers target ~7m15s. Revert is ``SUITE_WORKERS = 2``.
By 2026-12-15 the suite stood at ~9050 tests and ``-n 4`` promotions measured
~630 s (30.8 min total for fae77e23d: 10.9 min check + 18.6 min dispatch-lock
wait); an ``-n 8`` re-timing started 2026-12-15T01:40Z did not finish inside
900 s under live wake load (load 18-23 on 16 CPUs), so ``-n 8`` is unproven
and ``-n 4`` stands. The larger promotion term was the lock wait (4-19 min).
"""
SUITE_WORKERS_CONSTRAINED = 2
"""Suite workers on a unit whose finite cgroup limit sits below ``TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES``.

Measured 2026-12-25: on rtail's contained delivery unit (MemoryHigh 1.5 GiB after the floor
guard, MemoryMax 2 GiB) four xdist workers (~190 MB anon each) plus the pytest controller,
page cache and cargo pinned ``memory.current`` at 1.5 GiB for 19 minutes (161,741 high
events) and produced two faulthandler 60 s timeouts; the same suite on main's 16 GiB slice
took 4 minutes with four workers. Two workers keep the suite under the constrained unit's
floor without changing the protected host-containment limits.
"""

MAX_WORKER_TMPDIR_LEN = 108 - 1 - 87
"""Longest TMPDIR that fits an xdist worker's tmux socket in Linux ``sun_path``.

The measured worker socket is 87 bytes longer than TMPDIR
(``/pytest-of-<user>/pytest-NNN/popen-gwN/<test>/tmux-<uid>/default``); the limit is 108
including the terminator, leaving 20 bytes. A longer override fails closed before a
ten-minute suite starts instead of breaking two tmux tests late in a promotion.
"""
SUITE_DURATIONS = 25
"""Report the 25 slowest tests in the retained check output.

The check's output is stored in the release record (``check.output``) and copied to the
review log, so every promotion carries a comparable per-test time-series without a
separate measurement run. The promotion-level check-stage timestamp is too coarse to
resolve individual test trims (see analysis/check-stage-durations-20261119.md).
"""

PRE_GATE_TESTS = (
    "tests/test_parsing_guard.py::test_repository_obeys_recorded_boundary_and_legacy_budget",
    "tests/test_rust_lock_drift.py::test_this_repository_has_no_lock_drift",
    "tests/test_shipped_book_paths.py::test_the_committed_tree_of_this_repository_has_no_missing_reference",
    "tests/test_shipped_book_links.py::test_the_committed_tree_of_this_repository_has_no_dangling_link",
    "tests/test_shipped_book_commands.py::test_this_repository_satisfies_the_check_it_ships",
    "tests/test_shipped_book_program_paths.py::test_this_repository_satisfies_the_check_it_ships",
)
"""Repository-wide consistency tests run first, alone, before the build and the suite.

These six are cheap and each judges the whole committed tree, so they fail for exactly
the class of mistake a delivery must never promote. Of the 115 retained failed promotions
with a FAILED line (2026-12-16), 37 were one of these gates, and each burned the full suite
first -- median 597 s, max 974 s; two more on 2026-12-19 (6f32a4ae, 921aaf0f) burned about
210 s of suite each on the program-paths gate before it was added here. Run first with
``-x``: a gate failure fails the delivery in seconds and names the gate; the full suite still
runs (and still owns every other failure) when they pass.
"""


def pre_gate(env: dict) -> int:
    """Run PRE_GATE_TESTS serially; return the first nonzero exit code, else 0."""
    argv = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
            *PRE_GATE_TESTS]
    return subprocess.run(argv, env=env).returncode

def scratch_mount() -> Path | None:
    """The scratch mount when it is a separate, writable filesystem, else None."""
    if os.path.ismount(SCRATCH_MOUNT) and os.access(SCRATCH_MOUNT, os.W_OK):
        return SCRATCH_MOUNT
    return None


def spare_tmp_mount() -> Path | None:
    """The spare drive's temp mount when it is a separate, writable filesystem, else None."""
    if os.path.ismount(SPARE_TMP_MOUNT) and os.access(SPARE_TMP_MOUNT, os.W_OK):
        return SPARE_TMP_MOUNT
    return None


def ram_tmp_mount() -> Path | None:
    """The RAM-backed temp mount when it is a writable tmpfs with RAM to spare, else None."""
    if not (os.path.ismount(RAM_TMP_MOUNT) and os.access(RAM_TMP_MOUNT, os.W_OK)):
        return None
    try:
        free = shutil.disk_usage(RAM_TMP_MOUNT).free
    except OSError:
        return None
    return RAM_TMP_MOUNT if free >= RAM_TMP_MIN_FREE_BYTES else None


def binaries(crate_dir: Path) -> list[str]:
    return release_boundary.crate_binaries((crate_dir / "Cargo.toml").read_text(encoding="utf-8"))


def env_name(binary: str) -> str:
    return release_boundary.binary_env_name(binary)


def isolated_crate(crate_dir: Path, scratch: Path, target: Path) -> Path:
    """Copy ``crate_dir``'s sibling tree into ``scratch`` and make the crate its own workspace root.

    Crates under ``rust/`` use relative path dependencies (mishe-role-view ->
    ``../mishe-records``), so copying only one crate breaks the build. Copy the
    whole parent directory (normally ``rust/``) and skip the build ``target``
    directory so a synthetic crate whose parent also holds the target does not
    recurse. Cargo resolves a package's workspace by walking up every ancestor
    directory. A release tree lives under ``SITE_HOME/releases/<sha>/rust/<crate>``,
    so when the plant home above it is itself a cargo workspace (grainneukeln's
    ``/home/mesh-home/grainneukeln/Cargo.toml``, 2026-12-17) a standalone crate
    with ``--locked`` fails with "current package believes it's in a workspace
    when it's not" on bytes that are fine. The copied crate's manifest gains only
    an empty ``[workspace]`` table so cargo stops searching above the copy; the
    original committed bytes are never modified.
    """
    scratch = scratch.resolve()
    target = target.resolve()
    parent = crate_dir.parent.resolve()
    copy_parent = scratch / parent.name

    def ignore(directory: str, names: list[str]) -> set[str]:
        ignored = set()
        for name in names:
            child = (Path(directory) / name).resolve()
            if child == target or child == scratch:
                ignored.add(name)
        return ignored

    shutil.copytree(parent, copy_parent, ignore=ignore)
    manifest = copy_parent / crate_dir.name / "Cargo.toml"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(release_boundary.with_workspace_table(text), encoding="utf-8")
    return manifest


def build(crate_dir: Path, target: Path, cargo: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{crate_dir.name}-src-", dir=target.parent) as scratch:
        manifest = isolated_crate(crate_dir, Path(scratch), target)
        command = [cargo, "build", "--release", "--locked", "--offline", "--jobs", "2",
                   "--manifest-path", str(manifest), "--target-dir", str(target)]
        if shutil.which("systemd-run"):
            command = ["systemd-run", "--user", "--quiet", "--scope", "-p", "MemoryMax=2G", "nice", "-n", "19", *command]
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=1500)
        except subprocess.TimeoutExpired:
            sys.stderr.write(f"build of {crate_dir.name} timed out after 1500 s\n")
            raise SystemExit(2)
        if done.returncode != 0:
            sys.stderr.write(f"build of {crate_dir.name} failed ({done.returncode}):\n{done.stderr[-2000:]}\n")
            raise SystemExit(2)


def is_elf(path: Path) -> bool:
    with path.open("rb") as fh:
        return fh.read(4) == b"\x7fELF"


def shares_guard_probe_fs(path: Path) -> bool:
    """Whether ``path`` is on the filesystem carrying the guard's /var/tmp probe.

    A cargo build on that filesystem stalls the guard's tiny fsync probe for
    seconds (observed 2026-12-17: scratch and /var/tmp share /dev/nvme1n1p1),
    which trips containment while a delivery check is still running.
    """
    try:
        return os.stat(path).st_dev == os.stat(GUARD_PROBE_MOUNT).st_dev
    except OSError:
        return True


def build_cache(root: Path, home: str | None) -> Path:
    """Where the shared cargo target dirs live.

    ``MISHE_BUILD_CACHE`` wins; otherwise a mount that is a separate, writable filesystem
    from the guard's probe filesystem: the scratch mount, else the spare drive; otherwise
    the site cache, or ``root/target-delivery-check`` when the site home is unset. A
    scratch or spare mount on the same device as /var/tmp is not eligible: the build's
    fsync-heavy writes would stall the guard probe and trip containment mid-check.
    """
    override = os.environ.get("MISHE_BUILD_CACHE")
    if override:
        return Path(override)
    separate = scratch_mount() or spare_tmp_mount()
    if separate is not None and not shares_guard_probe_fs(separate):
        return separate / "mishe-cargo-target"
    if home is None:
        return root / "target-delivery-check"
    return Path(home) / "cache" / "cargo-target"


def suite_temp() -> Path | None:
    """Where the delivery test run's temp files live, or None to keep the default.

    One suite run builds tens of thousands of ``tmp_path`` entries.  By default
    they land in the root filesystem's temp directory, where that churn joins the
    root-fsync pressure ``checks/root-fs-stall.py`` surfaces and, because the
    suite runs are concurrent enough that pytest's own retention never fires,
    it accumulates (2026-11-16: every multi-second stall that day landed inside a
    moving-pin delivery, and ``/tmp`` held 14 GB of stale pytest runs).  Point
    ``TMPDIR`` at a writable tmpfs when there is one (the feed tests' per-append
    fsyncs dominate otherwise: 222 s versus 6 s for ``tests/test_feed.py``,
    measured 2026-12-12), else the scratch mount or spare drive, the same
    convention as the build cache; the default is kept when neither is writable.
    A finite cgroup memory limit below ``TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES``
    skips the RAM tmpfs, since its shmem is charged to the same cgroup as the
    xdist workers (see that constant).

    With xdist the temp path is part of every worker's tmux socket name, so the
    directory is deliberately one character (``t``): a 30-byte directory produced 117-byte
    sockets and broke two tmux tests at the 108-byte ``sun_path`` limit.
    The caller must set ``TMPDIR`` only and must *not* pass ``--basetemp``: an
    explicit base temp is a single directory pytest empties at every session
    start (``_pytest.tmpdir`` ``rm_rf``), so concurrent delivery runs would
    delete each other's ``tmp_path`` trees mid-run.  Without it pytest numbers a
    fresh one per run under ``TMPDIR`` and keeps its own retention.
    """
    override = os.environ.get("MISHE_TEST_TMPDIR")
    if override:
        return Path(override)
    limit = cgroup_memory_limit_bytes()
    ram_ok = limit is None or limit >= TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES
    # A unit with a cgroup memory budget >= TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES keeps the
    # suite temp on the RAM tmpfs when it has free RAM: measured on the main plant
    # (16 GiB limit, 2027-01-01) moving the suite's general temp to disk took the suite
    # from ~220 s to ~640 s (FS journal commits), tripling every delivery's check stage.
    # A constrained unit (< 3 GiB, e.g. rtail's 1.5 GiB high / 2 GiB max) cannot afford
    # the shmem and uses disk (scratch, then spare drive). RAM is tried first when the limit allows.
    mount = (ram_tmp_mount() if ram_ok else None) or scratch_mount() or spare_tmp_mount()
    return mount / "t" if mount is not None else None


def reclaim_stale_feed_temps(temp: Path, *, now: float | None = None,
                             age: float | None = None) -> list[str]:
    """Remove stale ``tmp*`` trees that tests/test_feed.py left in the feed tmpfs dir.

    feed_tempdir() uses TemporaryDirectory, so a run killed at its cap leaves ``tmpXXXX``
    directories, not ``pytest-N`` trees: reclaim_stale_pytest_temps would never see them.
    """
    now = time.time() if now is None else now
    age = STALE_PYTEST_TEMP_AGE_S if age is None else age
    removed: list[str] = []
    try:
        children = [p for p in Path(temp).iterdir() if p.name[:3] == "tmp"]
    except OSError:
        return removed
    for tree in children:
        if tree.is_symlink() or not tree.is_dir():
            continue
        try:
            newest = tree.stat().st_mtime
            for child in tree.iterdir():
                try:
                    if child.is_dir() and not child.is_symlink():
                        newest = max(newest, child.stat().st_mtime)
                except OSError:
                    pass
        except OSError:
            continue
        if now - newest < age:
            continue
        shutil.rmtree(tree, ignore_errors=True)
        if not tree.exists():
            removed.append(tree.name)
    return removed


def feed_temp_dir() -> Path | None:
    """The RAM tmpfs directory for the feed tests' per-append fsync-heavy temp trees, else None.

    Measured 2026-12-12: tests/test_feed.py takes 222 s with its temp on disk and 6 s on tmpfs.
    """
    if os.environ.get("MISHE_FEED_TMPDIR"):
        return None
    limit = cgroup_memory_limit_bytes()
    if limit is not None and limit < TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES:
        return None
    mount = ram_tmp_mount()
    return mount / "feed" if mount is not None else None


def suite_workers(limit_bytes: int | None = None) -> int:
    """The suite's xdist worker count for this unit's memory budget.

    A finite cgroup limit below ``TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES`` means the suite runs
    on disk temp under a tight MemoryHigh floor: four workers' anonymous memory plus the
    controller and page cache exceed that floor and throttle the run (measured 2026-12-25
    on rtail's 1.5 GiB high / 2 GiB max containment unit: 19 minutes, 161,741 high events,
    faulthandler timeouts, against 4 minutes on main's 16 GiB slice). Two workers fit the
    constrained unit. ``limit_bytes`` is the smallest finite memory.high/memory.max, read
    from the running unit's cgroup when omitted.
    """
    if limit_bytes is None:
        limit_bytes = cgroup_memory_limit_bytes()
    if limit_bytes is not None and limit_bytes < TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES:
        return SUITE_WORKERS_CONSTRAINED
    return SUITE_WORKERS


def cgroup_memory_limit_bytes() -> int | None:
    """The smallest finite memory.high / memory.max on this unit's cgroup, or None."""
    unit = wake_memory.running_unit_name()
    if not unit:
        return None
    path = wake_memory.memory_high_path(unit)
    if path is None:
        return None
    finite = []
    for name in ("memory.high", "memory.max"):
        try:
            text = (path / name).read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            finite.append(int(text))
        except ValueError:
            continue
    return min(finite) if finite else None


STALE_PYTEST_TEMP_AGE_S = 600.0
"""Age a pytest base temp tree must reach before a delivery check reclaims it.

A suite killed at the hard cap never runs pytest's own session cleanup, so its tmpfs
tree stays charged to the dead delivery cgroup and then reparents to the plant slice.
A live suite keeps touching entries under its tree every test, so a tree whose tree and
direct children are all older than this is a dead run's. The ``pytest-current`` symlink
keeps its target only while that target is fresh: a killed run leaves the symlink
pointing at its last tree, which would otherwise stay charged to the plant slice forever
once the suite's temp moved off that tmpfs (2026-12-25: ``/dev/shm/t/pytest-of-mesh-home/
pytest-1117``, 627 MiB, after 7211f2503 moved the rtail suite to the scratch mount).
"""


def reclaim_stale_pytest_temps(temp: Path, *, now: float | None = None,
                               age: float = STALE_PYTEST_TEMP_AGE_S) -> list[str]:
    """Remove dead pytest base temp trees under ``temp``; return their names.

    On tmpfs, pages left by a delivery check killed at the 1500 s cap keep the plant
    slice above its memory.high after the cgroup dies (charges reparent), so every later
    process in the slice throttles in mem_cgroup_handle_over_high and the next check
    crawls to another timeout (2026-12-25: rtail-plants.slice at 3.33G of 3G high, PSI
    ~78%, five leftover ``pytest-N`` trees 2.5G, four consecutive 1500 s timeouts).
    """
    now = time.time() if now is None else now
    removed: list[str] = []

    def freshest(tree: Path) -> float:
        newest = tree.stat().st_mtime
        try:
            for child in tree.iterdir():
                try:
                    if child.is_dir() and not child.is_symlink():
                        newest = max(newest, child.stat().st_mtime)
                except OSError:
                    pass
        except OSError:
            pass
        return newest

    try:
        bases = [p for p in Path(temp).glob("pytest-of-*")
                 if p.is_dir() and not p.is_symlink()]
    except OSError:
        return removed
    for base in bases:
        current_link = base / "pytest-current"
        try:
            current = current_link.resolve()
        except OSError:
            current = None
        for tree in base.glob("pytest-*"):
            if tree.is_symlink() or not tree.is_dir() or tree.name == "pytest-current":
                continue
            try:
                if now - freshest(tree) < age:
                    continue
                is_current = current is not None and tree.resolve() == current
            except OSError:
                continue
            shutil.rmtree(tree, ignore_errors=True)
            if tree.exists():
                continue
            removed.append(f"{base.name}/{tree.name}")
            if is_current:
                try:
                    current_link.unlink()
                except OSError:
                    pass
    return removed


DELIVERY_MEMORY_FLOOR_BYTES = units.PRODUCER_MEMORY_HIGH_BYTES
"""MemoryHigh floor the delivery check restores on its own transient unit.

The sibling plant's transient ``rtail-moving-pin-delivery-*.service`` matches the protected
``rtail-.service.d`` host-containment drop-in, which sets ``MemoryHigh=1G``. Four xdist
workers plus the tmpfs suite tree exceeded 1G on 2026-12-25 (27,915 high events, workers
blocked in ``mem_cgroup_handle_over_high``). Wakes and producers already restore this
floor from inside their own cgroup; the delivery check needs the same floor.
"""


def hold_delivery_memory_floor():
    """Raise this delivery unit's MemoryHigh floor and keep it across daemon reloads."""
    unit = wake_memory.running_unit_name()
    if not unit or "delivery" not in unit:
        return None
    wake_memory.ensure_memory_high(unit, floor=DELIVERY_MEMORY_FLOOR_BYTES)
    return wake_memory.MemoryFloorGuard(unit, floor=DELIVERY_MEMORY_FLOOR_BYTES).start()


def ram_suite_temp_dir() -> Path | None:
    """The RAM tmpfs suite temp root when mounted and present, else None.

    Independent of ``ram_tmp_mount``'s free-space check: a nearly full tmpfs is exactly
    when its stale suite trees must still be reclaimed.
    """
    if not os.path.ismount(RAM_TMP_MOUNT):
        return None
    candidate = RAM_TMP_MOUNT / "t"
    return candidate if candidate.is_dir() else None


def check_worker_tmpdir(temp: Path | None) -> None:
    """Refuse a TMPDIR too long for xdist worker tmux sockets before building or testing."""
    if temp is not None and len(str(temp)) > MAX_WORKER_TMPDIR_LEN:
        length = len(str(temp))
        sys.stderr.write(
            f"suite TMPDIR {temp} is {length} bytes; xdist worker tmux sockets need at most "
            f"{MAX_WORKER_TMPDIR_LEN} bytes of TMPDIR (Linux sun_path is 108 bytes including "
            "the terminator). Use a short path on the scratch mount or unset MISHE_TEST_TMPDIR.\n"
        )
        raise SystemExit(2)


def main() -> int:
    root = Path.cwd()
    home = os.environ.get("MISHE_SEED_HOME")
    guard = hold_delivery_memory_floor()
    try:
        cache = build_cache(root, home)
        temp = suite_temp()
        check_worker_tmpdir(temp)
        cargo = os.environ.get("CARGO") or shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / "cargo")
        env = dict(os.environ, PYTHONPATH="src")
        stale_roots: list[Path] = []
        if temp is not None:
            temp.mkdir(parents=True, exist_ok=True)
            env["TMPDIR"] = str(temp)
            stale_roots.append(temp)
        feed_temp = feed_temp_dir()
        if feed_temp is not None:
            feed_temp.mkdir(parents=True, exist_ok=True)
            env["MISHE_FEED_TMPDIR"] = str(feed_temp)
        ram_temp = ram_suite_temp_dir()
        if ram_temp is not None and ram_temp != temp:
            stale_roots.append(ram_temp)
        for stale_root in stale_roots:
            for name in reclaim_stale_pytest_temps(stale_root):
                sys.stderr.write(f"reclaimed stale pytest temp tree {name}\n")
        if feed_temp is not None:
            for name in reclaim_stale_feed_temps(feed_temp):
                sys.stderr.write(f"reclaimed stale feed temp tree {name}\n")
        # The repository-wide gates first: a failure here fails the delivery in seconds instead of
        # after the build and the full suite (see PRE_GATE_TESTS).
        code = pre_gate(env)
        if code != 0:
            return code
        for crate in sorted((root / "rust").glob("*/Cargo.toml")):
            crate_dir = crate.parent
            target = cache / crate_dir.name
            build(crate_dir, target, cargo)
            for binary in binaries(crate_dir):
                built = target / "release" / binary
                if not built.is_file():
                    sys.stderr.write(f"{crate_dir.name} built no {binary} at {built}\n")
                    return 2
                if not is_elf(built):
                    # A cargo build that reports success can leave a text stub in place when cargo's fingerprint
                    # is fresh (2026-11-16: a shell stub in the shared cache poisoned the 08547645 check). Fail closed.
                    sys.stderr.write(f"{built} is not an ELF binary; refusing to test against it\n")
                    return 2
                env[env_name(binary)] = str(built)
        # faulthandler names the stage a timed-out run was in: the timeout kill keeps the
        # partial output (release_promotion.run), but an xdist run buffers whole test files,
        # so a hung file showed no progress line (dfb9f0be, 2026-12-12, twice at 1500 s).
        # pytest's own faulthandler_timeout dumps every thread's stack into that output; the
        # env-var form (PYTHONFAULTHANDLER_TIMEOUT) was tested and prints nothing on 3.12,
        # while ``-o faulthandler_timeout=60`` printed the hung test's stack under ``-n 2``.
        # 60 s is far above the slowest test (15 s), so only a real hang dumps.
        argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                "-o", "faulthandler_timeout=60",
                "-n", str(suite_workers()), "--durations", str(SUITE_DURATIONS), "tests"]
        return subprocess.run(argv, env=env).returncode
    finally:
        if guard is not None:
            guard.stop()
            if home is not None:
                wake_memory.record_guard(Path(home) / "signals" / "delivery.memory.json", guard)



if __name__ == "__main__":
    sys.exit(main())

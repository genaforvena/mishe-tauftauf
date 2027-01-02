"""Every integration test uses a disposable tmux socket, never the live plant."""
import os
import subprocess
from pathlib import Path

import pytest

LIFELINE_SLICE = "mishe-lifeline.slice"
# Test temp trees go to the spare /var/tmp drive, not the root drive whose fsync band
# the observer watches. A full run left about 2.2 GB under /tmp/pytest-of-* on root on
# 2026-12-07, and root-fs-band rose only during the suite. Per-pid dirs let concurrent
# runs coexist; a passing run removes its own tree, a failing one keeps it for reading.
# A killed run never reaches pytest_sessionfinish at all, so its tree would stay forever:
# 1080 trees, 11 GB, dated back to 2026-12-07 by 2026-12-13. Each run therefore reclaims
# trees whose pid is gone and older than STALE_TEMP_AGE first.
SPARE_TEMP_ROOT = Path("/var/tmp")
STALE_TEMP_AGE = 24 * 60 * 60
MAX_STALE_TEMPS_PER_RUN = 8


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _process_started_at(pid: int) -> float | None:
    """Return Linux process start time, or None when procfs cannot establish it."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        fields = stat[stat.rfind(")") + 2:].split()
        start_ticks = int(fields[19])  # field 22; the suffix starts at field 3
        boot_time = next(
            int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
            if line.startswith("btime ")
        )
        return boot_time + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def reclaim_stale_temps(root: Path, uid: int, now: float, age: float = STALE_TEMP_AGE,
                        limit: int = MAX_STALE_TEMPS_PER_RUN) -> list[str]:
    """Remove this user's old pytest trees whose owning pid is gone; return their names.

    A live run keeps its tree however old (a slow suite is not stale), and a tree younger
    than ``age`` is kept because its pid may not be visible yet or is being handed off.
    """
    import shutil
    prefix = f"mishe-pytest-{uid}-"
    removed = []
    for entry in Path(root).iterdir():
        if len(removed) >= limit:
            break
        name = entry.name
        if not name.startswith(prefix) or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            pid = int(name[len(prefix):])
            mtime = entry.stat().st_mtime
        except (ValueError, OSError):
            continue
        if now - mtime < age:
            continue
        if _pid_alive(pid):
            started_at = _process_started_at(pid)
            # A reused pid started after this old tree was created. Unknown procfs
            # evidence remains conservative and keeps the tree for a later run.
            if started_at is None or started_at <= mtime + 2:
                continue
        shutil.rmtree(entry, ignore_errors=True)
        removed.append(name)
    return removed


def pytest_configure(config):
    config.addinivalue_line("markers", "closed_budget: the budget signal is UNKNOWN at test start")
    config.addinivalue_line("markers", "no_budget_signal: the budget signal is never registered")
    # An explicit TMPDIR wins: delivery_check points it at tmpfs so the full suite
    # does not write its temp trees to the same /var/tmp partition the containment
    # guard probes with a five-second fsync timeout.  With no TMPDIR, keep the old
    # spare-drive default off the root filesystem.
    if (config.option.basetemp is None and not os.environ.get("TMPDIR")
            and SPARE_TEMP_ROOT.is_dir() and os.access(SPARE_TEMP_ROOT, os.W_OK)):
        import time
        import warnings
        # Bound startup cleanup work; later runs continue through any backlog.
        config._mishe_reclaimed_temps = reclaim_stale_temps(
            SPARE_TEMP_ROOT, os.getuid(), time.time())
        if config._mishe_reclaimed_temps:
            warnings.warn(
                pytest.PytestWarning(
                    f"reclaimed {len(config._mishe_reclaimed_temps)} stale pytest temp tree(s) "
                    "from /var/tmp"
                ),
                stacklevel=2,
            )
        config.option.basetemp = str(SPARE_TEMP_ROOT / f"mishe-pytest-{os.getuid()}-{os.getpid()}")


def pytest_sessionfinish(session, exitstatus):
    base = session.config.option.basetemp
    if exitstatus == 0 and base and os.path.basename(base).startswith(f"mishe-pytest-{os.getuid()}-"):
        import shutil
        shutil.rmtree(base, ignore_errors=True)


def lifeline_refusal(cgroup_text):
    """Return a refusal message when a process cgroup sits in the lifeline slice.

    A pytest run inherits its cgroup, and so does every tmux server and pain-watch
    worker it forks. A run started from life-support placed ~12 workers and a test
    tmux server inside mishe-lifeline.slice (memory.max 3 GiB) and tripped the
    guard by cgroup OOM on 2026-11-02. The session therefore refuses to start there
    before any fixture forks, so the test tree can only land in a non-lifeline slice.
    Returns None when the cgroup text names no lifeline slice.
    """
    for line in str(cgroup_text).splitlines():
        if not line.startswith("0::"):
            continue
        if LIFELINE_SLICE in line[3:].split("/"):
            return ("UNKNOWN test session started inside " + LIFELINE_SLICE
                    + "; refusing before forking tmux or workers. Run pytest from a"
                    " non-lifeline shell.")
    return None


def refuse_lifeline_run():
    """Stop the session before any fixture forks tmux or a worker."""
    try:
        cgroup_text = Path("/proc/self/cgroup").read_text()
    except OSError:
        return
    message = lifeline_refusal(cgroup_text)
    if message is not None:
        pytest.exit(message, returncode=3)


@pytest.fixture(autouse=True)
def restore_site_binding_env():
    """Undo MISHE_SEED_HOME writes made by in-process CLI calls.

    ``cli.main`` binds ``MISHE_SEED_HOME`` with ``os.environ.setdefault`` when a
    test runs it in-process. Nothing restored that, so a later case in the same
    session was refused by ``observations.validate_home_binding`` (CI core 3.10,
    run 41259521270: 591 failed, 1620 "does not match" refusals). Each case
    starts and ends with the binding as the session fixture left it.
    """
    saved = os.environ.get("MISHE_SEED_HOME")
    saved_slot = os.environ.get("MISHE_DELIVERY_CHECK_SLOT_DIR")
    # Disposable promotions in tests must neither wait behind a live delivery's host-wide
    # check slot nor space each other out; the slot itself is exercised with a tmp dir.
    if saved_slot is None:
        os.environ["MISHE_DELIVERY_CHECK_SLOT_DIR"] = "off"
    yield
    if saved is None:
        os.environ.pop("MISHE_SEED_HOME", None)
    else:
        os.environ["MISHE_SEED_HOME"] = saved
    if saved_slot is None:
        os.environ.pop("MISHE_DELIVERY_CHECK_SLOT_DIR", None)




@pytest.fixture(scope="session", autouse=True)
def private_tmux_server(tmp_path_factory):
    refuse_lifeline_run()
    root = tmp_path_factory.mktemp("mishe-test-tmux")
    patch = pytest.MonkeyPatch()
    patch.delenv("TMUX", raising=False)
    patch.setenv("TMUX_TMPDIR", str(root))
    # Live systemd keepers belong to the plant; ordinary tests need none.
    patch.setenv("MISHE_SESSION_RUNNER", "")
    # A mind shell exports MISHE_SEED_HOME, and the CLI and the validated library
    # writers refuse an explicit --home naming a different site
    # (observations.validate_home_binding). Cases that build disposable tmp_path
    # sites therefore failed 426 of 2367 whenever the suite ran inside a mind,
    # while CI — which has no ambient binding — stayed green. An in-mind run has
    # to describe the tree under test exactly as CI does; the binding itself is
    # covered where it lives, in tests/test_site_home.py.
    # Clearing the binding also hides the site-local mishe-tape framer that
    # feed._tape_binary resolves from it, so pin the verified framer first when
    # a site is present; CI has no site and keeps its existing behaviour.
    site_tape = os.path.join(os.environ.get("MISHE_SEED_HOME") or "", "bin", "mishe-tape")
    if os.environ.get("MISHE_SEED_HOME") and not os.environ.get("MISHE_TAPE_BIN") \
            and os.path.isfile(site_tape) and os.access(site_tape, os.X_OK):
        patch.setenv("MISHE_TAPE_BIN", site_tape)
    # The same holds for the record verifier: feed reads fail closed (RecordsUnknown)
    # without a binding, so pin the site mishe-records that passes its install sha256.
    from tests.records_binary import resolve_records_binary
    records_bin, _records_reason = resolve_records_binary()
    if records_bin and not os.environ.get("MISHE_RECORDS_BIN"):
        patch.setenv("MISHE_RECORDS_BIN", records_bin)
    # And for the role fold: the full role read runs mishe-role-view and fails
    # closed (RoleViewUnknown) without a binding, so pin the site install that
    # passes its sha256. A checkout without the binary keeps the fail-closed
    # behavior, and role-reading tests skip with the reason.
    from tests.role_view_binary import resolve_role_view_binary
    role_view_bin, _role_view_reason = resolve_role_view_binary()
    if role_view_bin and not os.environ.get("MISHE_ROLE_VIEW_BIN"):
        patch.setenv("MISHE_ROLE_VIEW_BIN", role_view_bin)
    # And the one-pass snapshot reader: the classifying snapshot read runs it,
    # so pin the site install that passes its sha256.
    from tests.snapshot_binary import resolve_snapshot_binary
    snapshot_bin, _snapshot_reason = resolve_snapshot_binary()
    if snapshot_bin and not os.environ.get("MISHE_SNAPSHOT_BIN"):
        patch.setenv("MISHE_SNAPSHOT_BIN", snapshot_bin)
    # The release-ledger hold scan runs mishe-release-records and fails closed
    # (ReleaseRecordsUnknown) without an override or a verified site install.
    from mishe_tauftauf.release_records import site_install as release_records_install
    site_home = os.environ.get("MISHE_SEED_HOME") or ""
    release_bin = release_records_install(site_home) if site_home else None
    if release_bin and not os.environ.get("MISHE_RELEASE_RECORDS_BIN"):
        patch.setenv("MISHE_RELEASE_RECORDS_BIN", str(release_bin))
    patch.delenv("MISHE_SEED_HOME", raising=False)
    # A mind shell also exports MISHE_WAKE_KEY, and `mishe doctor` now publishes its meta-signal
    # only outside a wake (a wake's own doctor is a diagnostic, not the liveness probe). CI has no
    # ambient key, so an in-mind run has to describe that context exactly as CI does; cases that
    # exercise publishing set the key themselves.
    patch.delenv("MISHE_WAKE_KEY", raising=False)
    # Record-kind index lives in the user cache; a suite run must not write there.
    patch.setenv("XDG_CACHE_HOME", str(root / "xdg-cache"))
    try:
        yield root
    finally:
        # Explicit socket even if a test failed to restore its environment.
        socket = root / ("tmux-" + str(os.getuid())) / "default"
        subprocess.run(["tmux", "-S", str(socket), "kill-server"],
                       capture_output=True, timeout=5)
        patch.undo()


@pytest.fixture(autouse=True)
def host_guard_untripped(monkeypatch, tmp_path):
    """Tests read the host guard as untripped, independent of the live host.

    Two readers must be isolated. ``failure.report`` reads ``plant_boot.TRIPPED_STATE``
    when no caller injects ``guard_tripped``, and suppresses the resolver notice while it
    exists. ``doctor`` reads the latch through ``release_promotion.containment_latch()``
    (``release_promotion.CONTAINMENT_STATE``) to name the latch instead of a dead probe.
    A trip during a run (2026-12-16 10:53Z: release 9dc1d17df's check failed 15 tests;
    2026-12-16 22:50Z: 6d30371e's check failed 14 tests, the doctor RED with "held by
    the host containment latch 'tripped'") therefore turned the suite red for the
    host's state, and the same tests pass in the same order once the latch is gone.
    A test that wants a trip injects ``guard_tripped=True`` or patches the module itself.
    """
    from mishe_tauftauf import plant_boot, release_promotion
    monkeypatch.setattr(plant_boot, "TRIPPED_STATE", tmp_path / "no-latch")
    monkeypatch.setattr(release_promotion, "CONTAINMENT_STATE", tmp_path / "no-latch-state")

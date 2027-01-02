"""Committed ordinary delivery, with functional probes and automatic recovery.

The mechanism and all scheduler/protocol changes require the strong path.
No legacy delivery_verified flag is minted here. A promotion affects only
future consumers, under the same lock held across a running wake.
"""
from __future__ import annotations
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import time
from . import hold_text, host_containment, page_paths_text, patch_text, release_boundary, release_records, site_binaries, units, work_boundary as boundary, wall_patch, proc_table
from . import argv_text
from .claude_error_text import is_oversize_review_error, is_payment_error, reset_at as claude_reset_at
from .git_base_text import commit_intent_text
from .state_files import read_json, write_json, write_text_atomic


# Everything outside the admitted leaf/docs list defaults to strong. The
# live list lives in work_boundary; this module only delegates to it.
def classification(paths):
    return boundary.release_classification(paths)


def advance_candidates(repo, pin, head=None):
    """Commits on the default branch after ``pin``, oldest first."""
    return boundary.commits_after(repo, pin, head)


def advance_target(repo, pin, *, commits=None, head=None):
    """The commit ``mishe release advance`` points the pin at: the newest commit after ``pin``.

    Delivery builds that commit fresh from git, runs the whole suite on it and observes the live
    consumers, so neither the remote CI result nor a path classification decides what may advance.
    Returns ``(sha, reason)``; ``sha`` is ``None`` with ``reason`` ``pin-is-head`` when nothing is newer.
    """
    commits = advance_candidates(repo, pin, head) if commits is None else list(commits)
    return (commits[-1], None) if commits else (None, "pin-is-head")


def current_link(home):
    """The one stable runtime path: every generated unit, the wrapper and plant units name this, never a sha."""
    return Path(home) / "runtime" / "current"


def pin_revision(home):
    """The release directory ``runtime/current`` names, or "" when the pointer is missing.

    The same reading as ``checks/pin-delivery.py``: the link's target name is the release id.
    """
    link = current_link(home)
    return Path(os.path.realpath(link)).name if os.path.islink(link) else ""


def point(home, source):
    """Rename runtime/current to point at ``source`` and return its monotonic cutoff in microseconds.

    Advancing and rolling back a release are this one operation, so nothing generated embeds a sha and
    nothing drifts: units are rewritten only when the unit set itself changes.
    """
    link = current_link(home)
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(f".{link.name}.{os.getpid()}.tmp")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    source = Path(source).resolve()
    os.symlink(source, tmp)
    os.replace(tmp, link)
    flip_us = time.monotonic_ns() // 1000
    _mirror_pin_record(home, source)
    return flip_us


def _release_sha(home, source):
    """The commit a release directory names.

    The directory under ``releases/`` is named for its sha; a legacy hand-composed sibling
    pin has no ``.git``, so git walks up to the sibling checkout and reports that repo's
    HEAD instead of the main sha the pin names.
    """
    release = Path(home).resolve() / "releases"
    target = Path(source).resolve()
    if target.parent == release and len(target.name) == 40 and all(c in "0123456789abcdef" for c in target.name):
        return target.name
    return boundary.head(source)


def _mirror_pin_record(home, source):
    """Write ``health/runtime-release.json`` from the pointer that was just moved.

    The pin sensor, pin readers and release readiness still read this record, so
    every pointer move (advance, rollback, revert) refreshes it. Nothing else
    writes it; a hand-edited record would drift from ``runtime/current``.
    """
    sha = _release_sha(home, source)
    path = Path(home) / "health" / "runtime-release.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"version": 1, "source": str(source), "sha": sha,
                                     "session": "mishe-self-development-current"}) + "\n")
    temporary.replace(path)


def _rollback_release(home, repo, previous, sync_repo=None):
    """The tree a failed activation rolls back to: the running release when it is intact.

    A sibling pin hand-composed on 2026-12-16 has no ``.git`` and no worktree registration;
    ``materialize`` refuses it (git walks up to the sibling checkout and answers that repo's
    HEAD), yet its own bytes are the exact previous running state rollback must restore.
    """
    old = Path(home) / "releases" / previous
    if old.is_dir():
        try:
            intact = boundary.head(old) == previous and boundary.clean_tree(old)
        except ValueError:
            intact = False
        if intact:
            return old
        if sync_repo is not None and Path(sync_repo).resolve() != Path(repo).resolve() and not (old / ".git").exists():
            return old
    return materialize(home, repo, previous)


def materialize(home, repo, sha):
    boundary.full_sha(repo, sha)
    source = Path(home) / "releases" / sha
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        boundary.git(repo, "worktree", "add", "--detach", str(source), sha)
    if boundary.head(source) != sha or not boundary.clean_tree(source):
        raise ValueError("release tree is not clean exact committed bytes")
    return source


def _rematerialize(home, sha):
    """The exact released tree for ``sha``, rebuilt as a git worktree when the
    disk-budget prune removed it (2026-12-01).

    ``review()`` reads a delivered release's own tree from ``record["source"]``.
    A spent review-retry ladder no longer protects that tree from the prune, so
    a manual re-run (``mishe release review --id …``) finds the directory gone
    while the commit is still in the shared checkout. The released worktrees
    were themselves worktrees of that checkout, so their registration still
    names the missing path and a plain ``worktree add`` is refused; ``--force``
    replaces the stale registration and checks out the same SHA to the same
    path, which is the inverse of the prune's documented ``worktree remove``.
    """
    repo = _review_repository(home)
    boundary.full_sha(repo, sha)
    source = Path(home) / "releases" / sha
    if not source.is_dir():
        source.parent.mkdir(parents=True, exist_ok=True)
        boundary.git(repo, "worktree", "add", "--force", "--detach", str(source), sha)
    if boundary.head(source) != sha or not boundary.clean_tree(source):
        raise ValueError("release tree is not clean exact committed bytes")
    return source


def _review_repository(home):
    """The shared Git checkout that holds every released SHA.

    The delivery path carries it explicitly; ``review`` runs later, possibly
    from a systemd unit whose environment may not name it, so resolve it the
    same way the rest of the runtime does: the site home's parent.
    """
    return Path(home).resolve().parent


def bind_reviewed_source(source, record):
    # Git preserves content and executable status, not checkout read/write bits.
    # Runtime replacement/recovery still binds complete snapshots separately.
    def git_snapshot(value):
        return None if value is None else (value["bytes"], bool(value["mode"] & 0o111))
    for name, values in record["files"].items():
        if git_snapshot(wall_patch.snapshot(Path(source)/name)) != git_snapshot(values["after"]):
            raise ValueError(f"committed release differs from reviewed bytes: {name}")


CHECK_TIMEOUT_S = 1500
"""The delivery check is the whole suite on the release tree: 1,078 promotion records to
2026-12-13 measure a median of 578 s, p99 994 s, and a 1,500 s maximum twice hit (dfb9f0be,
2026-12-12, under host load). The timeout is the hang net, not a target; raise it only with a
new measurement of the tail."""
OBSERVE_TIMEOUT_S = wall_patch.OBSERVE_TIMEOUT_S
"""The observe probe composes two bounded drains, a re-arm and fixed checks (pin_observation.observe).
The observer now enforces wall_patch.OBSERVE_BUDGET_S with one end-to-end deadline; this kill is only
a hang net above that budget, so it never records a slow-but-correct pin as failed (review #303025)."""


ACTIVATION_HOLD_S = 2400
"""Fallback bound for the activation hold when the site's route table cannot be read.

A promotion waits for every running wake to release the dispatch lock. The wait
must outlast the longest wake the site itself permits, or a passing suite is
thrown away while a legal wake still runs (35 ``delivery-busy`` records through
2026-12-06; the 2026-12-06 23:03Z one gave up at 2400 s while a health wake
whose own hard cap was 3300 s still held the lock). This fallback is only used
when the route table is missing or unreadable; with a readable table the bound
comes from it.
"""


QUIET_POLL_S = 120
"""Seconds to look for a dispatch-lock gap before holding new wakes (2026-11-20).

At 600 s, 25/30 hold-wait fences had a wake start inside the poll (mean 2.90):
each start took the shared lock and extended the fence the poll waited on. 120 s
keeps the six shortest observed gaps free of a hold while suppressing 74/85 of
those fence-extending starts. The value is recorded on each promotion so the
delivery view can classify old and new fences by the rule in force at the time.
"""

WAKE_LOCK_OVERHEAD_S = 300
"""Startup, teardown and poll overrun a wake can spend inside the shared dispatch lock.

The supervisor takes the shared dispatch lock before the routing ``select`` row and
releases it after the ``outcome`` row and settlement, so the lock hold outlasts the
engine ceiling by the wake's setup and teardown. Measured over 7 days of paired
ledger rows (2,770 pairs, 52 above ceiling): the largest overrun was
wake-genome-1798215526610395801, 2,326 s span against a 2,100 s ceiling (+226 s;
cut at 16:55:23Z, work record ended 16:57:34Z), the next largest 82 s. A promotion's
check stage normally runs for minutes before the hold clock starts and hides this,
but the route table permits short checks and wakes have started late inside a hold,
so the bound itself must cover the whole observed lock hold.
"""

QUIET_POLL_SKIP_HOLDERS = 1
"""First-refusal holder count at or above which the quiet poll is skipped (2026-12-12, narrowed 2026-12-15).

Measured on the 132 busy promotions of 2026-12-09..12 (median 5 holders at first
refusal, last 30 all >= 3): none found a gap in 120 s, so the poll is pure cost at
current concurrency (~2 m per busy promotion). The 2026-12-15 re-measurement over
all 176 timed lock waits in the retained records extended that to every holder
count (0 busy-then-gap acquisitions; at 1 holder the median wait was 27.1 min and
at 2 holders 17.9 min, both far past the 120 s poll), so the threshold is now any
known holder. The poll still runs when the holder probe is unavailable, since
absence of evidence is not evidence of a holder. At this count the promotion
fences at once instead, recording ``quiet_poll_skipped`` and the holder count in
its lock_wait timings. ``quiet_poll_s`` on the record stays the patience in
force, so the delivery view's regime split is unaffected.
"""


def activation_hold_s(home):
    """Seconds a promotion may hold new wakes waiting for the dispatch lock.

    The route table bounds how long a running wake can legally hold the lock
    shared: each candidate is cut at ``min(site hard_timeout_s, its own
    hard_timeout_s)`` when above the soft deadline (``engine_router.wake_runtime_bound``),
    not at the site-wide horizon alone. The site horizon (4200 s here) is only
    an upper limit on candidate caps; the live candidates carry 2100 s (35 min)
    ceilings, so a longer hold fences every new wake start past the 1800 s
    starvation bound while no legal wake can still be running. The activation
    hold must outlast the longest legal wake, plus the quiet poll and the
    startup/teardown the wake spends inside the shared dispatch lock
    (``WAKE_LOCK_OVERHEAD_S``). An unreadable or invalid route table falls back
    to ``ACTIVATION_HOLD_S`` (2400 s): the behaviour is unchanged for a site
    whose table cannot be read.
    """
    from . import engine_router, wake
    try:
        routes = engine_router.load_routes(Path(home))
    except (OSError, ValueError):
        routes = None
    if not isinstance(routes, dict):
        return float(ACTIVATION_HOLD_S)
    bound = engine_router.wake_runtime_bound(routes, wake.DEFAULT_TIMEOUT)
    return float(bound) + QUIET_POLL_S + WAKE_LOCK_OVERHEAD_S


def run(argv, *, cwd, env, timeout=900):
    try:
        result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        return dict(argv=argv, code=result.returncode, output=result.stdout + result.stderr, at=time.time())
    except subprocess.TimeoutExpired as exc:
        # A timed-out check needs its progress most: TimeoutExpired carries the stdout/stderr
        # captured so far as bytes even under text=True. Keeping only str(exc) made the two
        # 2026-12-12 dfb9f0be timeouts name the outer kill and nothing else; keep a bounded
        # tail of the partial output ahead of the timeout line, which stays greppable and
        # remains the last line failing_line reports when no FAILED/Error line exists.
        def _text(value):
            return patch_text.decode_lossy(value) if isinstance(value, bytes) else (value or "")
        partial = (_text(exc.output) + _text(exc.stderr))[-20000:]
        output = (partial + "\n" if partial else "") + str(exc)
        return dict(argv=argv, code=None, timed_out=True, timeout_s=timeout, output=output, at=time.time())
    except (OSError, subprocess.SubprocessError) as exc:
        return dict(argv=argv, code=None, output=str(exc), at=time.time())


def closure(source, env):
    check = source / "checks/promotion-import-closure.py"
    if not check.is_file(): raise ValueError("committed import closure checker missing")
    result = run([sys.executable, str(check), "--home", env["MISHE_SEED_HOME"], "--repo", str(source)], cwd=source, env=env)
    if result["code"] != 0: raise ValueError("committed import closure failed: " + result["output"])


HOST_CHECK_SPACING_S = 300.0
"""Quiet seconds after one plant's delivery check ends before the next plant's check starts.

All plants on this host share the user manager and the 16G ``memory.high`` slice, and each
promotion's check runs the whole suite in a clean worktree (~2.1-2.3G peak, 7-13 min). The
cadence skips while a sibling promotion unit is live, but a sibling tick landing seconds after
one finished launched at once: on 2027-01-01 14:22-15:14Z four plants' deliveries ran
back-to-back with gaps of 39/10/105 s, holding memory FULL PSI avg60 at 26.9-30.7 and
dragging a genome wake's full-suite pytest to its 35-min hard cap. This spacing lets the
previous peak's memory be reclaimed before the next check allocates its own.
"""


def _host_check_slot_dir() -> Path | None:
    """Directory holding the host-wide delivery-check lock and stamp, or None when disabled.

    ``MISHE_DELIVERY_CHECK_SLOT_DIR=off`` disables the slot (tests set it so disposable
    promotions neither wait on a live delivery nor delay each other); any other value
    overrides the directory. Default is the caller's user runtime dir, where every plant
    of this user on this host meets.
    """
    override = os.environ.get("MISHE_DELIVERY_CHECK_SLOT_DIR")
    if override == "off":
        return None
    if override:
        return Path(override)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime)
    getuid = getattr(os, "getuid", None)
    return Path(f"/run/user/{getuid()}") if getuid is not None else None


def host_check_wait(last_end: float | None, now: float, spacing: float) -> float:
    """Seconds a delivery check must wait before starting after the last check ended.

    Clamped to ``[0, spacing]``: an absent or unreadable stamp waits nothing, and a stamp
    ahead of this clock (skew) cannot postpone a check past one spacing interval.
    """
    if not isinstance(last_end, (int, float)) or isinstance(last_end, bool) or last_end <= 0:
        return 0.0
    return max(0.0, min(spacing, last_end + spacing - now))


@contextmanager
def host_delivery_check_slot(spacing: float | None = None):
    """Serialise and space delivery checks across sibling plants on this host.

    An exclusive flock over the check stage means two plants never run their suites at
    once, and the last-end stamp written under the same lock holds the next check off for
    ``spacing`` seconds after the previous one ended. Fail-open on an unusable directory:
    a missing slot must never wedge delivery.
    """
    directory = _host_check_slot_dir()
    if directory is None:
        yield
        return
    gap = HOST_CHECK_SPACING_S if spacing is None else spacing
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handle = (directory / "delivery-check.lock").open("a+")
    except OSError:
        yield
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        stamp = directory / "delivery-check.last"
        try:
            last = float(stamp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            last = None
        delay = host_check_wait(last, time.time(), gap)
        if delay > 0:
            time.sleep(delay)
        try:
            yield
        finally:
            try:
                stamp.write_text(f"{time.time():.3f}\n", encoding="utf-8")
            except OSError:
                pass
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


@contextmanager
def delivery_lock(home, *, shared=False):
    """Exclusive by default; ``shared`` joins the readers instead of excluding them.

    A wake runner holds the same file *shared* for its whole run
    (``core.supervisor``: delivery waits for every running wake to end), so an
    exclusive taker is refused whenever any role is awake. A caller that only
    needs to exclude the exclusive writers -- delivery, activation, a review
    merge -- takes it shared and still runs during wakes. Two shared takers can
    overlap, so such a caller needs its own serialisation.
    """
    from .core.state import DispatchStore
    from .delivery_requests import check_admission
    mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    check_admission(home)
    path = DispatchStore(Path(home) / "dispatch").lock_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try: fcntl.flock(handle.fileno(), mode | fcntl.LOCK_NB)
        except OSError: raise DeliveryBusy("running wake or promotion holds dispatch lock; promote after wake settles") from None
        check_admission(home)
        try: yield
        finally: fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class DeliveryBusy(ValueError):
    """No effect: the existing dispatch exclusion is owned elsewhere."""


def _lock_holder_info(home, *, runner=subprocess.run, clock=None, proc=Path("/proc"), open_pids=None):
    """Best-effort pid+argv+age of whoever holds the dispatch lock, for the give-up record.

    Diagnostic only: it never raises and never touches the lock. A missing ``ps``,
    a nonzero exit or an empty holder set is recorded as such instead of breaking the promotion.
    ``runner`` is injectable so the shape is testable without a real lock holder.

    Holders come from ``/proc/<pid>/fd`` (``proc_table.open_file_pids``), not ``lsof``: on this
    host lsof took 21-25 s for the dispatch lock (536 processes), past its own 15 s bound, so
    every sample read "lsof unavailable" and no long wait could name its holder. The scan
    reads the same kernel table in about 0.01 s.

    ``elapsed_s`` is how long the holder's process has run at the sample (its /proc start
    time against ``clock``), so a long wait can be split into one long wake or several
    sequential ones: without it a holder list is a snapshot with no duration. Unreadable
    procfs is None (UNKNOWN), never an age guessed from the pid.

    The holder pid is the wake's supervisor CLI process (the unit process that takes
    the quiet lock), and its start precedes the pre-lock wait (promotion hold wait plus
    dispatch slot queue), so ``elapsed_s`` is not engine runtime and overstates how long
    the wake ran. ``held_s`` is the age of the role's STARTED dispatch record: written at
    lock acquisition and rewritten when the engine starts, so it is the engine run age.
    Measured 2026-12-23 17:35Z: process age 5513 s with a 945 s engine run; the wake soft
    deadline bounds the engine, never process age.
    """
    clock = time.time if clock is None else clock
    from .core.state import DispatchStore
    lock = DispatchStore(Path(home) / "dispatch").lock_path
    pids = (open_pids or (lambda path, proc_root: proc_table.open_file_pids(path, proc_root=proc_root)))(lock, proc)
    if pids is None:
        return dict(available=False, reason="procfs unreadable")
    if not pids:
        return dict(available=True, holders=[])
    elapsed = {}
    try:
        btime = (Path(proc) / "stat").read_text()
        ticks = os.sysconf("SC_CLK_TCK")
        for pid in pids:
            # One unreadable holder (gone between the scan and the read) is UNKNOWN for
            # that pid only; it must not blind the ages of the others.
            try:
                started = proc_table.process_start_seconds((Path(proc) / pid / "stat").read_text(), btime, ticks)
            except OSError:
                started = None
            # The start time is kept across exec, so this is the holder process's age.
            elapsed[pid] = None if started is None else max(0.0, round(clock() - started, 1))
    except (OSError, ValueError, AttributeError):
        elapsed = {}
    argv_by_pid = {}
    try:
        detail = runner(["ps", "-o", "pid=,args=", "-p", ",".join(pids)],
                        capture_output=True, text=True, timeout=15, check=False)
        if detail.returncode == 0:
            argv_by_pid = proc_table.ps_argv_by_pid(detail.stdout)
    except (OSError, subprocess.SubprocessError) as exc:
        return dict(available=True, holders=[dict(pid=p, argv=None, elapsed_s=elapsed.get(p)) for p in pids],
                    reason=f"ps unavailable: {type(exc).__name__}")
    held = {}
    for pid, argv in argv_by_pid.items():
        role = argv_text.wake_role_from_argv(argv)
        if role is None:
            continue
        path = Path(home) / "dispatch" / f"{role}.json"
        try:
            record = read_json(path)
            mtime = path.stat().st_mtime
        except (OSError, ValueError):
            continue
        if (isinstance(record, dict) and str(record.get("state") or "").lower() == "started"):
            held[pid] = max(0.0, round(clock() - mtime, 1))
    holders = [dict(pid=p, argv=argv_by_pid.get(p), elapsed_s=elapsed.get(p)) for p in pids]
    for holder in holders:
        if holder["pid"] in held:
            holder["held_s"] = held[holder["pid"]]
    return dict(available=True, holders=holders)


HOLD_TEXT = hold_text.PROMOTION_PREFIX


def write_promotion_hold(home):
    """Fence new wakes at promotion start, before the release check runs.

    Returns ``(text, started_at)`` when this call created the hold, else
    ``(None, None)``. The create is exclusive: an existing manual, boot or
    other promotion's hold is never overwritten, and only the exact bytes
    written here are removed by ``release_promotion_hold`` (or adopted and
    removed by ``held_delivery_lock``).
    """
    hold = Path(home) / "hold"
    hold.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    candidate = f"{HOLD_TEXT}\npid={os.getpid()} started={int(now)}\n"
    try:
        fd = os.open(hold, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return None, None
    with os.fdopen(fd, "w") as fh:
        fh.write(candidate)
    return candidate, now


def release_promotion_hold(home, text):
    """Remove this promotion's early hold when it still carries exactly our bytes.

    Returns whether the hold was removed; owed wakes resume only when it was ours.
    """
    if text is None:
        return False
    hold = Path(home) / "hold"
    try:
        still_ours = hold.read_text() == text
    except FileNotFoundError:
        return False
    if not still_ours:
        return False
    hold.unlink(missing_ok=True)
    from . import wake
    from .roles import declared
    wake.resume_owed(home, declared(home), now=time.time())
    return True


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _dispatch_lock_free(home):
    from .core.state import DispatchStore
    path = DispatchStore(Path(home) / "dispatch").lock_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return True


def clear_stale_hold(home, *, pid_alive=_pid_alive, now=time.time, legacy_max_age_s=3600):
    """Remove a ``hold`` left behind by a promotion that died inside its activation window.

    Only promotion holds (``HOLD_TEXT`` prefix) are eligible. A hold written by ``held_delivery_lock`` carries the
    writer's pid (``pid=N``) and is stale when that pid is gone and the dispatch lock is free. A legacy promotion hold
    without a pid is stale only when older than ``legacy_max_age_s``. A manual ``mishe hold on`` hold carries no prefix
    and is never cleared here: it lasts until ``mishe hold off``. Returns True when the hold was removed. Never removes
    a hold whose writer is alive, or while a running wake or promotion holds the dispatch lock.
    """
    hold = Path(home) / "hold"
    try:
        text = hold.read_text()
        mtime = hold.stat().st_mtime
    except FileNotFoundError:
        return False
    if not hold_text.is_promotion_hold(text):
        return False  # an opaque manual hold is indefinite, irrespective of age or pid-looking text
    fields = hold_text.fields(text)
    if "pid" in fields and fields["pid"].isdigit():
        if pid_alive(int(fields["pid"])):
            return False
    elif now() - mtime < legacy_max_age_s:
        return False
    if not _dispatch_lock_free(home):
        return False
    try:
        if hold.read_text() != text:
            return False  # a new promotion rewrote it while we looked: leave the live hold alone
    except FileNotFoundError:
        return False
    hold.unlink(missing_ok=True)
    return True

def _adoptable_promotion_hold(home, seen_text):
    """The dead-writer promotion hold this fence already saw, if it is still there.

    ``held_delivery_lock`` calls this when a promotion is about to fence: if a
    previous promotion died inside its activation window (2026-12-14 07:48Z,
    ca31eafa pid 3319204), its hold stays and this promotion would fence on it
    without owning it -- ``held=True`` but ``held_text=None`` -- so nothing
    releases it when this promotion ends, and no wake can start meanwhile to
    clear it. Adopting means this call records the exact bytes as its own and
    releases them on exit, the same as a hold it wrote itself.

    ``seen_text`` is the hold read in the busy poll that led here, and adoption
    requires the file to still carry exactly those bytes: a hold that appeared
    between the poll and this point belongs to its writer, and the exclusive
    create below must leave it alone. A live writer's hold and a legacy
    (pid-less) hold are never adopted: the first belongs to a running
    promotion, the second cannot prove its writer is gone.
    """
    if seen_text is None or not hold_text.is_promotion_hold(seen_text):
        return None
    pid = hold_text.fields(seen_text).get("pid", "")
    if not pid.isdigit() or _pid_alive(int(pid)):
        return None
    try:
        if (Path(home) / "hold").read_text() != seen_text:
            return None
    except FileNotFoundError:
        return None
    return seen_text


@contextmanager
def held_delivery_lock(home, wait_s, *, sleep=time.sleep, patience_s=QUIET_POLL_S, clock=time.monotonic, holder_probe=None, timings=None, sample_every_s=300, max_samples=12, preheld=None, preheld_at=None):
    """The dispatch lock: first a quiet gap without holding anything, then (``wait_s`` > 0) under a short hold of new wakes.

    Wakes are short but a gap found after ``patience_s`` is not free: a wake that starts inside the
    poll takes the shared lock and extends the fence waiting for it (25/30 hold-waits measured).
    For ``patience_s`` seconds the lock is tried every second WITHOUT touching the hold, so a quick
    gap costs no wake any delay. Only when no gap appears does the site's ``hold`` file stop new
    wakes, the running ones settle, and the lock is taken; the hold is released (owed wakes resume)
    when the block ends, whatever happened inside it. Only a hold this call wrote is released: a
    manual ``mishe hold on``, plant_boot's boot-guard hold, or one rewritten while the delivery
    held, stays with its owner and fires no resume. ``wait_s`` 0 takes the lock at once or raises
    DeliveryBusy.

    ``timings`` (optional dict) is filled with the wait's shape so a slow promotion can be split
    into "a wake held the lock" versus "the poll interval": ``first_busy_at`` and ``first_holders``
    (who held the lock at the first refusal, sampled once), ``hold_started_at`` (when new wakes
    were fenced, None when a gap appeared inside the patience), ``holder_samples`` (at most
    ``max_samples`` holder probes, one every ``sample_every_s`` while the hold waits, each
    ``{"at", "holders"}``, so a long wait names who held it late and not only at first refusal),
    ``acquired_at`` and ``waited_s``.

    Holder probes cost a ``/proc/<pid>/fd`` scan plus ``ps`` (``ps`` bounded 15 s), so they
    are sampled sparsely, never on every 5 s poll.
    """
    if timings is None:
        timings = {}
    timings.update(hold_started_at=None, first_busy_at=None, first_holders=None,
                   quiet_poll_skipped=False, quiet_poll_skip_holders=None)
    timings.update(holder_samples=[])
    wait_started = time.time()
    hold = Path(home) / "hold"
    if not wait_s:
        pre_text = None
        if preheld:
            try:
                if hold.read_text() == preheld:
                    pre_text = preheld
                    timings["hold_started_at"] = preheld_at if preheld_at is not None else time.time()
            except FileNotFoundError:
                pass
        lock_cm = delivery_lock(home)
        lock_cm.__enter__()
        released_hold = False
        try:
            timings["acquired_at"] = time.time()
            timings["waited_s"] = 0.0
            yield
        finally:
            if pre_text is not None:
                try:
                    if hold.read_text() == pre_text:
                        hold.unlink(missing_ok=True)
                        released_hold = True
                except FileNotFoundError:
                    pass
            lock_cm.__exit__(None, None, None)
            if released_hold:
                from . import wake
                from .roles import declared
                wake.resume_owed(home, declared(home), now=time.time())
        return
    stack = ExitStack()
    held = False
    held_text = None      # the exact bytes this call wrote or adopted, so it removes only its own hold
    seen_hold = None      # the hold read in this busy poll; adoption never claims one it did not see
    if preheld:
        try:
            if hold.read_text() == preheld:
                held = True
                held_text = preheld
                timings["hold_started_at"] = preheld_at if preheld_at is not None else time.time()
        except FileNotFoundError:
            pass
    # Only a promotion hold with a dead writer is stale; a manual hold is not eligible.
    if clear_stale_hold(home):
        from . import wake
        from .roles import declared
        wake.resume_owed(home, declared(home), now=time.time())
    try:
        patience_until = clock() + patience_s
        deadline = clock() + wait_s if held else None
        while True:
            try:
                stack.enter_context(delivery_lock(home))
                break
            except DeliveryBusy:
                try:
                    seen_hold = hold.read_text()
                except FileNotFoundError:
                    seen_hold = None
                if timings["first_busy_at"] is None:
                    timings["first_busy_at"] = time.time()
                    try:
                        timings["first_holders"] = (holder_probe or _lock_holder_info)(home)
                    except Exception as exc:  # diagnostic only: never break the wait
                        timings["first_holders"] = {"unavailable": type(exc).__name__}
                    first = timings["first_holders"]
                    holders = first.get("holders") if isinstance(first, dict) else None
                    if (isinstance(holders, list)
                            and len(holders) >= QUIET_POLL_SKIP_HOLDERS):
                        # 0/132 busy promotions at >=3 holders found a gap in the
                        # poll (2026-12-09..12): fence now, keep the evidence.
                        timings["quiet_poll_skipped"] = True
                        timings["quiet_poll_skip_holders"] = len(holders)
                        patience_until = clock()
                if not held and clock() >= patience_until:
                    # An existing hold already stops wake starts. Overwriting it would destroy
                    # a hold its owner still wants (a manual `mishe hold on`, or plant_boot's
                    # boot-guard hold that must outlive the boot), and unlinking it on the way
                    # out would resume wakes under that owner.
                    # Exclusive create, not exists()+write_text: a manual `mishe hold on`
                    # written in that window would otherwise be overwritten and unlinked
                    # on the way out. On FileExistsError the hold belongs to its owner.
                    # A promotion hold whose writer is dead is nobody's live hold:
                    # adopt those exact bytes so this call releases them on exit
                    # (2026-12-14: ca31eafa's orphan fenced a96c771c for 18 min
                    # and outlived it, since held=True with held_text=None never
                    # released anything). A live promotion's hold, a manual hold
                    # and the boot guard are never adopted or overwritten.
                    adopted = _adoptable_promotion_hold(home, seen_hold)
                    if adopted is not None:
                        held_text = adopted
                        timings["adopted_stale_hold"] = True
                    elif not hold.exists():
                        candidate = f"{HOLD_TEXT}\npid={os.getpid()} started={int(time.time())}\n"
                        try:
                            fd = os.open(hold, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                        except FileExistsError:
                            pass
                        else:
                            with os.fdopen(fd, "w") as fh:
                                fh.write(candidate)
                            held_text = candidate
                    held = True
                    timings["hold_started_at"] = time.time()
                    deadline = clock() + wait_s
                if held and clock() >= deadline:
                    exc = DeliveryBusy("running wake or promotion held the dispatch lock through the activation hold")
                    exc.holders = (holder_probe or _lock_holder_info)(home)
                    raise exc
                if held and (timings["hold_started_at"] is not None
                             and (not timings["holder_samples"]
                                  or clock() - timings["holder_samples"][-1]["clock"] >= sample_every_s)
                             and len(timings["holder_samples"]) < max_samples):
                    try:
                        holders = (holder_probe or _lock_holder_info)(home)
                    except Exception as exc:  # diagnostic only: never break the wait
                        holders = {"unavailable": type(exc).__name__}
                    timings["holder_samples"].append({"at": time.time(), "clock": clock(), "holders": holders})
                sleep(1 if not held else 5)
        timings["acquired_at"] = time.time()
        timings["waited_s"] = round(timings["acquired_at"] - wait_started, 3)
        yield
    finally:
        released_hold = False
        if held_text is not None:
            try:
                still_ours = hold.read_text() == held_text
            except FileNotFoundError:
                still_ours = False
            if still_ours:
                # Drop the hold before releasing the dispatch lock: wakes queued behind this
                # exclusive lock check for the hold as soon as they acquire it, and releasing
                # the lock first made every queued wake observe the just-finished promotion's
                # hold and skip (2026-12-18 00:58:41Z: 9 roles skipped together, each spending
                # a start slot and a later replay start).
                hold.unlink(missing_ok=True)
                released_hold = True
        stack.close()
        if released_hold:
            from . import wake
            from .roles import declared
            wake.resume_owed(home, declared(home), now=time.time())


def config_paths(home):
    unit_dir = Path.home() / ".config/systemd/user"
    from .release_boundary import owned_runtime_units
    # A shared filename prefix does not grant ownership of host or peer units.
    return [Path(home)/"bin/mishe", Path(home)/"bin/mishe-tauftauf", Path(home)/"coordination-mode.json", Path(home)/"units-installed",
            Path(home)/"resolvers.generated.json",
            *owned_runtime_units(home, unit_dir)]


MARKER_TEXT = "units installed and enabled by mishe sync\n"
"""The claim ``units.sync`` writes for an enabling sync (units.py)."""


def _owned_trigger_enabled(home):
    """True when any trigger unit this site owns is enabled in user systemd.

    Best-effort: a failed probe reads as not-enabled, so the caller keeps the
    absent-marker state instead of inventing an install claim.
    """
    for path in config_paths(home):
        if path.suffix not in (".timer", ".path"):
            continue
        try:
            done = subprocess.run(["systemctl", "--user", "is-enabled", "--quiet", path.name],
                                  capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
        if done is not None and getattr(done, "returncode", None) == 0:
            return True
    return False

def reload_units(timeout=30):
    """daemon-reload; the observer passes the budget left, so 30 s is only the standalone ceiling."""
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, capture_output=True, timeout=timeout)


DUAL_PROBE = "mishe-dual-probe.service"


def dual_probe_unit(prefix="mishe"):
    """Each plant installs its own ``<prefix>-dual-probe.service``; plants share one user manager."""
    return f"{prefix}-dual-probe.service" if prefix != "mishe" else DUAL_PROBE

def revive_timer_unit(prefix="mishe"):
    """Each plant installs its own ``plant-<prefix>-revive.timer``; plants share one user manager."""
    return f"plant-{prefix}-revive.timer"


def _probe_fields(timeout=30, prefix="mishe"):
    """Dual-probe show; the observer passes the budget left, so 30 s is only the standalone ceiling."""
    out = subprocess.check_output(["systemctl", "--user", "show", dual_probe_unit(prefix),
                                   "-p", "FragmentPath", "-p", "ActiveState", "-p", "ConditionResult"],
                                  text=True, timeout=timeout)
    return release_boundary.unit_fields(out)


def ensure_dual_probe(home, unit_dir=None, prefix=None):
    """The root-fs stall probe runs as the installed unit when one exists, otherwise as the transient it was before.

    systemd loads a transient unit (/run/user/...) ahead of an installed file of the same name, so while the
    transient runs the installed unit is never the fragment. Stop the transient, reload, then enable and start
    the installed unit. Without an installed unit (revert), start the transient again so the probe never lapses.
    """
    unit_dir = Path(unit_dir) if unit_dir else Path.home() / ".config/systemd/user"
    # The plant's own probe unit: a plant must never start or stop another plant's probe (a bssh promotion
    # started the main plant's mishe-dual-probe.service, 2026-12-10). Default: the plant's bound prefix.
    if prefix is None:
        from .plant_lock import site_prefix
        prefix = site_prefix(Path(home)) or "mishe"
    unit = dual_probe_unit(prefix)
    durable = unit_dir / unit
    if durable.is_file():
        fields = _probe_fields(prefix=prefix)
        if fields.get("FragmentPath") != str(durable):
            if not release_boundary.is_transient_fragment(fields.get("FragmentPath", "")):
                raise RuntimeError(f"root-fs probe fragment UNKNOWN: {fields}")
            subprocess.run(["systemctl", "--user", "stop", unit], check=True, capture_output=True, timeout=60)
            reload_units()
        subprocess.run(["systemctl", "--user", "enable", unit], check=True, capture_output=True, timeout=30)
        subprocess.run(["systemctl", "--user", "start", unit], check=True, capture_output=True, timeout=60)
        # `systemctl start` returns when the job is queued, and the probe's first
        # sample takes seconds, so an immediate re-read saw activating/seconds
        # ago and failed the promotion (deliver-run-014834, 2026-12-13). Wait
        # for the installed fragment to become active within a bound.
        # A containment trip adds ConditionPathExists=!/var/lib/mishe-containment/tripped
        # (host drop-in): while latched, start is condition-skipped and no wait inside this
        # promotion can clear it — revive rearms and the probe's own timer restarts it.
        # _promote refuses to activate while the latch exists; if it appeared after that check,
        # fail now and let the caller roll back. Returning "condition-held" let the caller
        # continue into observation, which rejects the skipped probe and the skipped arm
        # consumer, so no promotion could ever succeed while held.
        deadline = time.monotonic() + 90
        while True:
            fields = _probe_fields(prefix=prefix)
            if fields.get("FragmentPath") == str(durable) and fields.get("ActiveState") == "active":
                break
            if fields.get("ConditionResult") == "no" and fields.get("ActiveState") in ("inactive", "failed"):
                latch = containment_latch()
                held = f" held by the host containment latch {latch['name']!r}" if latch else ""
                raise RuntimeError(f"root-fs probe {unit} condition-skipped{held}: {fields}")
            if time.monotonic() >= deadline:
                raise RuntimeError(f"root-fs probe not running from its installed unit: {fields}")
            time.sleep(2)
        return "installed"
    if _probe_fields(prefix=prefix).get("ActiveState") != "active":
        script = Path(home) / "operator" / "dual_probe.py"
        subprocess.run(["systemd-run", "--user", "--collect", f"--unit={unit}", "--slice=mishe-plants.slice",
                        "--property=Restart=always", "--property=RestartSec=60",
                        f"--working-directory={Path(home) / 'operator'}", "--setenv=MISHE_WORKLOAD_SLICE=mishe-plants.slice",
                        "/usr/bin/python3", str(script)], check=True, capture_output=True, timeout=60)
    return "transient"


PROBE_STALE_S = 300


CONTAINMENT_STATE = Path("/var/lib/mishe-containment")


def containment_latch(state=None):
    """The active host-guard latch ({reason, at, name}) or None; tolerant, a doctor must not exit on it.

    ``host_containment.latches_present`` is the strict reader the guard's own rearm uses (it exits on a
    malformed latch); a doctor that exits tells the operator nothing about the plant it was checking.
    """
    state = CONTAINMENT_STATE if state is None else Path(state)
    for name in ("tripped", "emergency"):
        row = host_containment.latch_summary(state / name)
        if row is None:
            continue
        return {"name": name, **row}
    return None


def probe_problems(home, unit_dir=None, *, now=None, fields=None, deadline=None, prefix="mishe"):
    """Doctor reasons the root-fs probe is not live from its installed unit with fresh samples; [] when healthy.

    ``prefix`` names the plant's own probe unit: a plant doctor must not read the main plant's probe as its own.
    """
    unit_dir = Path(unit_dir) if unit_dir else Path.home() / ".config/systemd/user"
    unit = dual_probe_unit(prefix)
    durable = unit_dir / unit
    problems = []
    if not durable.is_file():
        problems.append(f"root-fs probe: installed unit {durable} missing")
    try:
        fields = _probe_fields(timeout=boundary.deadline_left(deadline, 30, "root-fs probe"), prefix=prefix) if fields is None else fields
    except (OSError, subprocess.SubprocessError) as exc:
        return problems + [f"root-fs probe: systemctl unreadable ({type(exc).__name__})"]
    latch = containment_latch()
    latched = (f"held by the host containment latch {latch['name']!r} (reason {latch['reason']!r}"
               + (f", latched {time.strftime('%H:%M:%SZ', time.gmtime(latch['at']))}" if latch["at"] is not None else "")
               + "); the plant is stopped on purpose and revive rearms it, so the probe is down and writes no sample by design"
               if latch else None)
    if fields.get("ActiveState") != "active":
        problems.append(f"root-fs probe: {unit} ActiveState={fields.get('ActiveState', 'UNKNOWN')}")
    if fields.get("ConditionResult") == "no" and fields.get("ActiveState") in ("inactive", "failed"):
        # systemd never retries a unit its condition skipped, even with Restart=always: the containment
        # condition held it at boot and nothing restarted it after the latch cleared (2026-12-11: the tgft,
        # rtail and nginx2root probes stayed dead from 10:43Z, so their doctors ran RED for hours).
        # While the latch is present the skip is the guard working, and "never restarted" sent 2026-12-16
        # 13:12Z to hunt a dead probe instead of the watchdog trip that stopped the plant: name the latch.
        problems.append(latched or f"root-fs probe: {unit} skipped by its condition and never restarted")
    if durable.is_file() and fields.get("FragmentPath") != str(durable):
        problems.append(f"root-fs probe: loaded fragment {fields.get('FragmentPath', 'UNKNOWN')!r} is not the installed unit")
    now = time.time() if now is None else now
    newest = release_boundary.newest_sample_at(Path(home) / "operator" / "dual-probe.jsonl")
    if newest is None:
        problems.append("root-fs probe: no readable sample in operator/dual-probe.jsonl")
    elif now - newest > PROBE_STALE_S:
        problems.append(f"root-fs probe: newest sample {now - newest:.0f}s old (limit {PROBE_STALE_S}s)")
    if latched:
        problems.append(latched)
    return problems


def restore_configuration(home, before):
    """Remove newly created triggers before restoring the prior exact files."""
    from .plant_lock import prefix_for
    from .release_boundary import trigger_unit
    operator_wrappers = {str(Path(home)/"bin"/name) for name in ("mishe", "mishe-tauftauf")}
    for path in config_paths(home):
        if str(path) not in before:
            # A new installed root-fs probe is stopped and disabled before its file goes; ensure_dual_probe restarts the transient.
            if trigger_unit(path) or path.name == dual_probe_unit(prefix_for(Path(home), Path.home() / ".config/systemd/user") or "mishe"):
                subprocess.run(["systemctl", "--user", "disable", "--now", path.name],
                               check=True, capture_output=True, timeout=30)
            # A wrapper names the stable runtime/current path, not the pin, so it stays valid
            # after revert. A snapshot taken before the wrapper was tracked does not list it;
            # deleting it then broke the operator CLI (0d210604 revert, 23:45Z).
            if str(path) not in operator_wrappers:
                wall_patch.restore(path, None)
    for name, value in before.items():
        wall_patch.restore(Path(name), value)
    reload_units()
    ensure_dual_probe(home)


def _activate_default(home, repo, source, sha, sync_repo=None):
    """The module-level ``activate`` as ``_promote`` calls it, resolved at call time
    so a test patching ``activate`` still intercepts. A patched legacy four-arg
    activate predates ``sync_repo`` and is called without it."""
    fn = globals()["activate"]
    try:
        return fn(home, repo, source, sha, sync_repo=sync_repo)
    except TypeError:
        return fn(home, repo, source, sha)

def activate(home, repo, source, sha, sync_repo=None):
    """Point the pin at ``source`` and sync units for this site.

    ``repo`` names the checkout whose git holds ``sha`` (materialize/classify);
    ``sync_repo`` is the site checkout the generated units name as MISHE_REPO and
    WorkingDirectory. They differ for a plant whose pin is a main-repo commit
    while its own checkout is a different repository (tgft: SHAs from main,
    units name finest-tunes). ``sync_repo`` defaults to ``repo``; callers that
    promote across that split pass the site checkout explicitly.
    """
    import argparse
    from .runtime_cli import run_units
    # Preserve existing trigger state; a newly declared owned trigger must
    # actually start. Recovery removes it and stops it if activation fails.
    previous_paths = set(config_paths(home))
    marker = wall_patch.snapshot(Path(home) / "units-installed")
    flip_us = point(home, source)
    stable = current_link(home)
    # no_enable=True: the sync installs unit files and reloads systemd but enables NO existing trigger, so a
    # trigger that was disabled before activation stays disabled here and in revert. Only triggers newly
    # declared by this release are enabled below, and restore_configuration disables exactly those.
    from .plant_lock import prefix_for
    prefix = prefix_for(Path(home), Path.home() / ".config/systemd/user") or "mishe"
    # A sibling plant's duties and checks live in its own checkout, not in the main release
    # tree the pin carries: sync must read the sibling's manifest from there (its units run
    # its own scripts by site path, with main's code on PYTHONPATH from the pin).
    site = Path(sync_repo).resolve() if sync_repo is not None and Path(sync_repo).resolve() != Path(repo).resolve() else None
    args = argparse.Namespace(command="sync", repo=sync_repo or repo, source_repo=site or source, pythonpath=str(stable/"src"),
        unit_dir=Path.home()/".config/systemd/user", prefix=prefix, no_slices=False,
        no_systemctl=False, no_enable=True, uninstall=False,
        preserve_marker=marker is not None)
    synced = False
    try:
        run_units(args, Path(home), time.time())
        synced = True
        # sync --no-enable must not unlink the marker while existing triggers stay enabled: a
        # next-due-armed sample landing in the unlinked window (2026-12-17 23:30Z) read RED.
        # restore the snapshot immediately, before the enable loop and dual probe can take seconds.
        if marker is not None:
            wall_patch.restore(Path(home) / "units-installed", marker)
        from .release_boundary import trigger_unit
        for path in config_paths(home):
            if path not in previous_paths and trigger_unit(path):
                subprocess.run(["systemctl", "--user", "enable", "--now", path.name],
                               check=True, capture_output=True, timeout=30)
        ensure_dual_probe(home)              # the root-fs probe must run from its installed unit before consumers are observed
    finally:
        # sync --no-enable unlinks the units-installed marker; restore it even when a step above raises,
        # or the marker stays gone (observed 2026-11-28: marker absent after a promotion).
        # A snapshot taken while the marker was already absent (the 2026-12-13 outage) must not
        # latch the loss: after a *successful* sync, an enabled owned trigger proves the install
        # claim, so rewrite the marker instead of restoring absent. On a raising sync the prior
        # absent state is restored unchanged.
        if synced and marker is None and not (home / "units-installed").exists() and _owned_trigger_enabled(home):
            (home / "units-installed").write_text(MARKER_TEXT, encoding="utf-8")
        else:
            wall_patch.restore(Path(home) / "units-installed", marker)
    # No shell interpolation of paths: shlex is used only for the installed POSIX wrapper. Both operator wrapper names name the stable
    # path (the doctor checks bin/mishe-tauftauf; a stale pin there kept it RED after every earlier delivery).
    from .release_boundary import wrapper_text
    for name in ("mishe", "mishe-tauftauf"):
        wrapper = Path(home)/"bin"/name
        wrapper.write_text(wrapper_text(stable, sys.executable, home=home)); wrapper.chmod(0o755)
    config = read_json(Path(home)/"coordination-mode.json") or {}
    config["runtime"] = str(source)
    write_json(Path(home)/"coordination-mode.json", config)
    # Something else (a sync by another mind, a trigger enabled above) can touch a unit file after the sync's own reload:
    # end the activation with one more reload so the loaded configuration matches the files the observation will compare.
    reload_units()
    return flip_us


OUTCOME_SIGNAL = "moving-pin-delivery"


def outcome_detail(record):
    """The one line a subscriber reads when the promotion did not deliver, or "" when it did.

    The woken reviewer on ``moving-pin-delivery`` gets no check of its own: the signal carries the
    bare token FAILED unless the failing sha, phase and diagnostic are written beside it. This is
    the ``signals/NAME.detail`` a producer writes on a non-GREEN run, and reads back the same way —
    ``checks/pin-delivery.py`` chooses for genome's ``pin-delivery`` signal, mirrored here so the two
    signals name the same reason for the same failure.
    """
    sha = str(record.get("sha", ""))[:8]
    phase = record.get("phase")
    if phase == "delivered":
        return ""
    reason = (record.get("failure")
              or release_boundary.failing_line((record.get("check") or {}).get("output"))
              or record.get("rollback_error") or "no reason recorded")
    return f"{OUTCOME_SIGNAL}: {sha} {phase}: {reason}"


def publish_outcome(home, record):
    """Publish the promotion outcome as the ``moving-pin-delivery`` signal: VERIFIED when delivered, FAILED otherwise.

    The sha is the event, so a second delivery with the same reading is still an edge and wakes its subscribers
    (field-review reviews every pin move). A missing registration or write error is recorded on the record, never raised.
    """
    from . import signal_store
    phase = record.get("phase")
    value = "VERIFIED" if phase == "delivered" else "FAILED"
    detail = Path(home) / "signals" / f"{OUTCOME_SIGNAL}.detail"
    line = outcome_detail(record)
    try:
        # The cause rides the reading itself, not only the detail file beside it: the dashboard
        # prints Signal.reason, so an empty reason read as "no cause was recorded" while .detail
        # held the FAILED line (witness DM 313916, 2026-12-15). A changed reason alone is not an
        # edge, so this never wakes a subscriber by itself.
        signal_store.observe(home, OUTCOME_SIGNAL, value, now=time.time(), source="release_promotion",
                             event=f"{record.get('sha', '')}:{phase}", reason=line)
        # Beside the reading, the reason a reviewer reads: the failing sha, phase and diagnostic.
        # A delivered promotion removes any stale failure so it is not shown against a fresh VERIFIED.
        if line:
            write_text_atomic(detail, line + "\n")
        else:
            detail.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        record["signal_error"] = f"{type(exc).__name__}: {exc}"
    return record


def _save_signal_error(home, record, *, sleep=time.sleep, attempts=40, delay=0.05):
    """Persist ``publish_outcome``'s ``signal_error`` without overwriting a merged review.

    ``_promote`` saved the complete record while it held the delivery lock; the only
    new field here is the one ``publish_outcome`` writes when the signal store fails.
    A review poll can merge its verdict between the two writes, so this updates the
    record found on disk under ``review_records_lock`` rather than rewriting it from
    this (possibly stale) copy.
    """
    path = Path(home) / "work/releases" / f"{record['id']}.json"
    for attempt in range(attempts):
        try:
            with review_records_lock(home):
                current = read_json(path) or dict(record)
                current["signal_error"] = record["signal_error"]
                write_json(path, current)
            return
        except DeliveryBusy:
            if attempt + 1 >= attempts:
                # The delivery itself is complete and the failure line is also in the
                # signal detail; a wedged scan must not turn this into a failed promotion.
                return
            sleep(delay)


def promote(home, repo, sha, **kwargs):
    """Promote ``sha`` as the one pin (see ``_promote``) and publish the outcome signal."""
    record = _promote(home, repo, sha, **kwargs)
    publish_outcome(Path(home), record)
    if "signal_error" in record:
        _save_signal_error(Path(home), record)
    return record


def _review_pythonpath(home):
    """The tree a review process runs: the current pin, not the reviewed release.

    A review unit both asks the reviewer and merges the answer, and the merge
    applies the live classification and notice policy. Naming the reviewed
    release's own tree made a retry re-apply code the pin had already replaced:
    d4297d91's retry fired at 06:35 on 2026-11-18, after the pin moved to
    56262f54, and still recorded an ``unknown``-only review as ``action-needed``
    because its own pre-fix tree has no ``merged_review_state``. The release
    under review stays the data source (``record["source"]`` and
    ``record["previous"]``), never the interpreter.
    """
    return str(Path(home)/"runtime"/"current"/"src")


def _review_path(home):
    """PATH for a review unit: the site bin, the standard user install, then the inherited PATH.

    Transient ``systemd-run`` review units inherit the user manager's bare
    PATH, which lacks ``~/.local/bin`` where claude/codex are installed, so a
    bare-name lookup died with ``/home/mesh-home/codex`` (measured
    2026-12-13). Name it explicitly, the way generated producer units do.
    """
    prefix = os.pathsep.join([str(Path(home) / "bin"), str(Path.home() / ".local" / "bin")])
    inherited = os.environ.get("PATH", "")
    return prefix + (os.pathsep + inherited if inherited else "")


def _site_prefix(home):
    """The plant prefix bound to ``site home`` (``plant.json``, else the live registry), default ``mishe``."""
    from .plant_lock import prefix_for
    return prefix_for(Path(home), Path.home() / ".config" / "systemd" / "user") or "mishe"


def _review_unit_prefix(home):
    """This site's transient review unit prefix: ``<prefix>-release-review-``.

    Each plant's units share the one user manager, so a sibling site's review
    must not run as ``mishe-release-review-*``: its host drop-in
    (``<prefix>-.service.d/zzzz-own-slice.conf``) only matches ``<prefix>-*``
    units, and an explicit ``--slice=mishe-plants.slice`` put sibling review
    work in the main plant's budget (measured 2026-12-26: 43 sibling review
    starts in 24h, drift-across-sites named them at 06:31Z).
    """
    return f"{_site_prefix(home)}-release-review-"


def _review_slice(home):
    """The site's own plants slice, derived from the same bound prefix."""
    return f"{_site_prefix(home)}-plants.slice"


def enqueue_review(home, record):
    root = Path(home)/"work/reviews"; root.mkdir(parents=True, exist_ok=True)
    path = review_queue_path(home, record)
    if path.exists():
        queue = read_json(path)
        identities = queue.get("release_ids", [queue["release_id"]])
        if record["id"] not in identities:
            identities.append(record["id"])
        write_json(path, dict(queue, release_ids=identities))
        if "review" in queue.get("result", {}):
            write_json(root/f"{record['id']}.result.json", dict(id=record["id"], result=queue["result"], merged=False))
        return
    write_json(path, dict(sha=record["sha"], release_id=record["id"], release_ids=[record["id"]], state="pending"))
    unit_key = record["sha"][:12] + ("-" + record["previous"][:12] if record.get("previous") else "")
    pythonpath = _review_pythonpath(home)
    review_path = _review_path(home)
    subprocess.run(["systemd-run", "--user", "--collect",
                    f"--unit={_review_unit_prefix(home)}{unit_key}",
                    f"--slice={_review_slice(home)}",
                    "--setenv=PYTHONPATH=" + pythonpath,
                    "--setenv=PATH=" + review_path,
                    "--setenv=MISHE_SEED_HOME=" + str(home),
                    sys.executable, "-m", "mishe_tauftauf", "--home", str(home), "release", "review", "--id", record["id"]],
                   env=dict(os.environ, PYTHONPATH=pythonpath, PATH=review_path), capture_output=True, timeout=15, check=True)


REVIEW_RETRY_BASE_S = 1800
"""First delay before a failed asynchronous review is re-run."""

REVIEW_RETRY_SPREAD_S = 7200
"""Deterministic per-release stagger added to a retry rung (0..this many seconds).

A batch re-arm (the work poll's rearm_lost_review_retries scan, or a merge poll)
computed the same ``now + delay`` for every record, so 72 retries were armed for
the same second and 71 started within four seconds at 2026-12-17 19:55:11Z.
Their concurrent reviewer processes wrote on the root filesystem and stalled its
fsync (11.39 s), which timed out the host containment probe and tripped the guard,
killing every user unit (the retries and mishe-producer-view-readability with
signal 9). A hash of the release identity spreads one batch across the window
without any random state.

The 30-minute window was still too narrow once the provider quota reset at
2026-12-23 03:00Z released 100 rungs (3-7 starts per minute): the plants slice's
4.5-core quota stayed 92-100% throttled, mishe-producer-review-backlog hit its
45 s budget (49.7 s), and the containment sentinel went stale and tripped at
03:17:29Z, killing every user unit including pin-delivery and a genome wake.
Doubling the window to two hours cuts the same batch to about one start per
minute; each rung's latency grows by at most 90 minutes, against a 30-minute
base wait and a provider outage measured in hours.
"""


def _retry_spread(identity):
    """Deterministic offset in [0, REVIEW_RETRY_SPREAD_S] for one release's retry."""
    raw = hashlib.sha256(str(identity).encode("utf-8")).digest()
    return int.from_bytes(raw[:4], "big") % (REVIEW_RETRY_SPREAD_S + 1)


REVIEW_RETRY_MAX_ATTEMPTS = 8
"""How many failed reviews a release re-runs before it stops trying."""

REVIEW_EXHAUSTED_DUE_S = 21600
"""How long an owner has to answer a spent review-retry ladder before the intention returns."""

REVIEW_RETRY_REARM_GRACE_S = 900
REVIEW_FIRST_STRAND_S = 7200
"""How old a delivery must be before an unarmed, result-less first review counts as lost.

The first review runs as one transient unit that leaves only a queue file with
``state: pending``. A stop/collect cycle or host restart can remove that unit
before it writes a result, leaving no failed-attempt archive and no
``review_error``, so the record looks like a first review still in flight for
good (measured 2026-12-23: 8726520d1159 delivered 2026-12-21 19:07Z had been
pending 37 h and review-backlog named it stranded). Two hours is well beyond a
normal review's model call, and a live review unit is checked before this
threshold re-arms anything.
"""
REVIEW_RETRY_DUE_MAX_S = 31 * 86400
"""A retry due farther out than this is a misarmed rung, not a patient wait.

The quota-reset parser used to advance a stale past date ("resets Dec 16, 3am")
to the same date next year, and the ladder armed 76 live calendar timers for
2027-12-16 (measured 2026-12-16). A provider quota window is at most about a
week; a rung beyond a month is treated as lost and re-armed on the next poll.
"""
REVIEW_PAYMENT_PROBE_S = 6 * 3600
REVIEW_OVERSIZE_PROBE_S = 600
"""Delay before re-probing a blocked: oversize review after its request builder changed.

``blocked: oversize`` was terminal on the assumption that the same request is
rebuilt on every retry. The builder is not static: release 75eb9f4a failed at
11:47Z 2026-12-16, da1f59f65 blanked duplicated after_text eight minutes later,
and measured 2026-12-20 under the current builder both 02b2645dcd06
(1,671,760 bytes) and 75eb9f4aa5e4 (1,650,788) fit inside the 1,750,000-byte
budget. A fingerprint of the builder sources lets a delivered builder change
re-probe blocked records once; an unchanged builder arms nothing.
"""

REVIEW_REQUEST_BUILDER_FILES = ("wall_patch.py", "release_promotion.py",
                                "page_paths_text.py", "patch_text.py")
"""Sources whose bytes decide a review request's size and trimming order."""


def review_request_builder_fingerprint():
    """Identity of the code that builds and shrinks a review request."""
    root = Path(__file__).resolve().parent
    hasher = hashlib.sha256()
    for name in REVIEW_REQUEST_BUILDER_FILES:
        hasher.update(name.encode("utf-8"))
        hasher.update(b"\0")
        try:
            hasher.update((root / name).read_bytes())
        except OSError:
            hasher.update(b"unreadable")
        hasher.update(b"\0")
    return hasher.hexdigest()[:16]


REVIEW_QUOTA_RESET_GRACE_S = 60
"""How long past its due time a recorded retry may stay silent before it is armed again.

The retry is a transient ``systemd-run --on-calendar`` unit, and a transient timer
does not survive a stop/start cycle: the root-migration flip's quiesce stops every
unit that names a moved tree and ``--collect`` removes the stopped unit, so the
restore cannot start that name again (``restart failed:
mishe-release-review-retry-...``, 2026-11-17). The attempt count cannot see the
loss -- the retry ladder only advances when a retry actually *runs* and archives a
failed attempt -- so the record would keep ``review_pending`` true and the armed
state forever. A record whose due time is this far past is therefore treated as
lost and armed again; the grace keeps a review that is merely running late from
being duplicated.
"""


def _archive_time(path, identity):
    """Epoch seconds a failed-attempt archive was written, from its ``<ns>`` name part."""
    suffix = ".failed-attempt.json"
    stem = path.name
    if stem[len(identity):len(identity) + 1] != "-" or stem[-len(suffix):] != suffix:
        return 0.0
    stamp = stem[len(identity) + 1:-len(suffix)]
    return int(stamp) / 1e9 if stamp.isdigit() else 0.0


def _review_attempts(home, identity, since=0.0):
    """Number of failed reviews archived for one release, the retry ladder's rung.

    ``since`` counts only the archives written at or after it, so a fresh ladder
    started after a quota reset does not inherit the rungs of the spent one.
    """
    return sum(1 for path in (Path(home)/"work/reviews").glob(f"{identity}-*.failed-attempt.json")
               if _archive_time(path, identity) >= since)


def _ladder_since(current):
    """Epoch seconds the record's current retry ladder started; 0 for the original ladder."""
    value = current.get("review_ladder_since")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _spent_before_quota_reset(home, current, now):
    """True when a spent ladder's last failure was a quota refusal whose reset has passed.

    Eight rungs can be spent while the reviewer's session quota refuses every call
    (2026-12-05: the 5-hour limit reset 16:50Z, and eight releases stayed exhausted
    after it). The reset named after the last failure is the first moment a new
    ladder can succeed. A refusal with no parsable reset, or a reset still ahead,
    is not re-armed.
    """
    times = [_archive_time(path, current["id"])
             for path in (Path(home)/"work/reviews").glob(f"{current['id']}-*.failed-attempt.json")]
    if not times:
        return False
    reset = claude_reset_at({"result": current.get("review_error")}, now=max(times))
    return reset is not None and reset <= now


def _merged_failed_attempt(home, identity):
    """True when the newest archived failed attempt was merged but never recorded.

    A retry archives the predecessor's failed result, re-runs the reviewer and
    merges a second failure: both raise the archive count by one while the record
    names the count at arming time. ``merge_review`` normally rewrites the record
    in that same pass, but a write lost to an earlier race leaves the count
    behind with the result already ``merged``. Nothing revisits a merged result,
    so the scan must treat this state as a lost rung rather than an in-flight
    merge (measured 2026-11-17: five delivered records with
    ``review_retry_attempts`` 0-1 against 1-2 archives, no unit and a due time
    hours past). A merged *successful* review is not a retry rung and stays out.
    """
    queued = read_json(Path(home)/"work/reviews"/f"{identity}.result.json")
    return (isinstance(queued, dict) and queued.get("merged") is True
            and "review_error" in (queued.get("result") or {}))


def _accepted_attempt(recorded, attempts, failed_merged):
    """Whether the scan may arm a rung the record has not counted yet.

    The count names the rung scheduled for the newest *recorded* attempt, so an
    equal count is the normal armed case. A larger archive count is only a lost
    rung when its result is already merged; an unmerged one still belongs to
    ``merge_review``, which arms the next rung itself and would otherwise be
    duplicated by this scan.
    """
    return recorded == attempts or (attempts > recorded and failed_merged)


def _review_retry_lost(current, now, live_units=frozenset(), timer_shas=frozenset(), home=None):
    """True when a recorded retry rung must be armed again.

    A transient unit cannot be started again once a stop/collect cycle removed
    it, and it leaves no result, so the record itself has to notice the loss. A
    rung is lost when

    * its unit is not among ``live_units`` and a recorded ``review_retry_due`` is
      more than ``REVIEW_RETRY_REARM_GRACE_S`` past -- the unit should have fired
      by now; the grace keeps a review that is merely running late from being
      duplicated, or
    * it is live only as a ``.timer`` (its sha is in ``timer_shas``) and that due
      time is this far past: a timer whose deadline came and went without firing
      was postponed, not merely late. A user-manager ``daemon-reload`` gave every
      pending ``--on-active`` retry a new base and pushed sixteen of them to
      reload+delay (2026-11-17), so the deadline the record names is the truth.
      A live ``.service`` is a review running now and is never duplicated, or
    * the record is legacy, naming only ``scheduled in ...`` from before the due
      time was recorded (2026-11-17). Its unit may still exist; ``live_units``
      answers that exactly, where the record cannot, or
    * the record names no retry at all but already carries a ``review_error``:
      the review finished with an error before the ladder existed, and a merged
      record is never revisited, so it is as lost as a destroyed unit, or
    * the record was never armed and names no ``review_error``, but its
      delivery is older than ``REVIEW_FIRST_STRAND_S``: the first review's
      transient unit vanished without writing a result. A live unit for its
      sha was excluded by ``live_units`` above, so a review still running is
      never duplicated.

    A fresh record with neither a due time, a recorded retry state nor a
    ``review_error`` is left alone: its first review is still running.
    """
    sha = (current.get("sha") or "")[:12]
    due = current.get("review_retry_due")
    # An oversize request is blocked while the builder that refused it is the
    # code that would rebuild it ("blocked: oversize"). The builder is not
    # static, so a changed fingerprint (or a legacy blocked record with none
    # recorded) is a lost lane the scan must re-probe; an armed probe whose
    # unit vanished past its due time is re-armed here too.
    if current.get("review_retry_state") == "blocked: oversize":
        if current.get("review_request_builder") != review_request_builder_fingerprint():
            return True
        return isinstance(due, (int, float)) and now >= due + REVIEW_RETRY_REARM_GRACE_S
    overdue = isinstance(due, (int, float)) and now >= due + REVIEW_RETRY_REARM_GRACE_S
    # A rung armed months or a year out is misarmed (a stale dated reset advanced
    # to next year), so it is re-armed now rather than left to never fire.
    if isinstance(due, (int, float)) and due > now + REVIEW_RETRY_DUE_MAX_S:
        return True
    if sha in live_units:
        return overdue and sha in timer_shas
    if isinstance(due, (int, float)):
        return overdue
    # Legacy records (2026-11-17, before the due time was recorded) carry only
    # the state line. Key presence separates an armed record from one never
    # armed; "exhausted" is this module's own value for a spent ladder and is
    # written after a scheduling attempt, never before one.
    if "review_retry_state" in current:
        if current["review_retry_state"] == "exhausted":
            # Spent only until the quota that refused it resets; then it is lost, so it is re-armed.
            return home is not None and _spent_before_quota_reset(home, current, now)
        return True
    # Nothing was ever armed. A record whose review already reported an error is
    # not a first review still running: its result is merged and no other path
    # revisits a merged record, so it would keep review_pending true for good
    # (2026-11-17: two delivered records with merged: true, a reviewer error,
    # no attempts and no retry state). A fresh record has no review_error and is
    # still left alone; once its delivery is older than REVIEW_FIRST_STRAND_S the
    # first review's transient unit was collected without a result, so the scan
    # must arm a retry or the release stays stranded (8726520d1159, 2026-12-23).
    if "review_error" in current:
        return True
    delivered = current.get("delivered_at") or current.get("created_at")
    return isinstance(delivered, (int, float)) and now - delivered >= REVIEW_FIRST_STRAND_S


def review_retry_delay(home, identity, base=REVIEW_RETRY_BASE_S, attempts_max=REVIEW_RETRY_MAX_ATTEMPTS,
                       since=0.0):
    """Seconds to wait before re-running a failed review, or None when spent.

    A reviewer outage used to strand a release's asynchronous review for good:
    ``enqueue_review`` starts exactly one unit and nothing invoked it again
    (2026-11-17: the Claude account's weekly quota was spent, the reviewer exited
    non-zero and the record kept ``review_pending`` true with no retry). Every
    failed attempt already leaves a ``<identity>-<ns>.failed-attempt.json``
    archive, so the number of archives counts the attempts without new state.
    The delay doubles up to eight times the base — roughly 30m, 1h, 2h, 4h then
    8h each — which spans about forty hours of outage before giving up.
    """
    done = _review_attempts(home, identity, since)
    if done >= attempts_max:
        return None
    return base * (2 ** min(done, 4))


def _calendar_time(due):
    """The ``systemd-run --on-calendar`` argument for an epoch deadline."""
    return datetime.fromtimestamp(due, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def schedule_review_retry(home, record, *, due, runner=None):
    """Start one unit that re-runs this release's failed review at ``due`` (epoch seconds).

    The timer names an absolute calendar time, not ``--on-active``: a
    user-manager ``daemon-reload`` — every activation does one — recomputes a
    monotonic timer's base from the reload, so a pending retry is pushed back
    to reload+delay and can be starved for good while reloads keep arriving.
    Measured 2026-11-17: sixteen retries due 16:05–16:32 all moved to
    16:26:47+delay after one reload, and none had fired. A calendar deadline
    keeps its time across reloads (same measurement).

    Returns the deadline the timer was armed for: at least one second ahead,
    because a calendar time already past never fires.
    """
    run = subprocess.run if runner is None else runner
    at = max(int(due), int(time.time()) + 1)
    unit = f"{_review_unit_prefix(home)}retry-{record['sha'][:12]}-{at}"
    pythonpath = _review_pythonpath(home)
    review_path = _review_path(home)
    run(["systemd-run", "--user", "--collect", f"--unit={unit}",
         f"--on-calendar={_calendar_time(at)}",
         f"--slice={_review_slice(home)}",
         "--setenv=PYTHONPATH=" + pythonpath,
         "--setenv=PATH=" + review_path,
         "--setenv=MISHE_SEED_HOME=" + str(home),
         sys.executable, "-m", "mishe_tauftauf", "--home", str(home),
         "release", "review", "--id", record["id"]],
        env=dict(os.environ, PYTHONPATH=pythonpath, PATH=review_path),
        capture_output=True, timeout=15, check=True)
    return at

def _announce_exhausted_review_retry(home, current):
    """Make a spent review-retry ladder an obligation instead of silence.

    ``_review_retry_lost`` answers False for "exhausted", so no later scan arms
    the record again and its next failed attempt never merges: before this, eight
    failed reviews ended as a record that kept ``review_pending`` true with no due
    time, no intention and no message (2026-11-17). Every other non-clear outcome
    of ``merge_review`` raises an intention; the terminal one did not. The
    intention id is keyed on the sha, so a repeated call overwrites rather than
    accumulating obligations.
    """
    from . import intentions
    from .failure import default_notify
    owner = current.get("owner")
    if not isinstance(owner, str) or not owner:
        owner = "genome"                    # the attribution fallback of a delivered record
    path = record_path(home, current["id"])
    try:
        intentions.add(home, owner, "review-exhausted-" + (current.get("sha") or "")[:12],
                       note=(f"Independent review of {current['id']} is still pending after "
                             f"{REVIEW_RETRY_MAX_ATTEMPTS} failed retries; the ladder is spent and no unit "
                             f"is armed. Re-run the review by hand or accept the release without one. "
                             f"Record: {path}"),
                       due=time.time() + REVIEW_EXHAUSTED_DUE_S)
        default_notify(home, owner,
                       f"Release {current['id']}: independent review still unavailable after "
                       f"{REVIEW_RETRY_MAX_ATTEMPTS} retries; review_pending stays true and no further retry "
                       f"is armed. Record: {path}")
    except (OSError, RuntimeError, ValueError) as exc:
        # A broken intentions directory or uninstalled chat tape must not abort
        # the exhaustion write: record why the owner was not told instead.
        current["review_retry_notice_error"] = str(exc)


def schedule_review_retry_if_needed(home, current):
    """Record one delayed re-run for ``current``'s newest unanswered review error.

    Both merge paths reach a review error: ``review()`` merging its own result and
    the work-watch poll merging a result a wake deferred behind the dispatch lock.
    Before this only ``review()`` scheduled the retry, so a deferred merge recorded
    ``review_error`` and left ``review_pending`` true with no retry unit
    (2026-11-17), stranding the release exactly as the in-process path used to.

    The retry is recorded once per failed attempt, keyed on the number of
    failed-attempt archives already written: a wake that merges the same result
    twice (or reviews and the poll racing) schedules only one unit, while the
    next failed attempt raises the count and schedules the next rung of
    ``review_retry_delay``. Gating on ``review_retry_state`` alone latched after
    the first retry and left the ladder's eight attempts unreachable
    (2026-11-17). The caller holds the delivery lock and writes ``current``
    afterwards.

    The scheduled time is recorded as ``review_retry_due`` so a retry unit that a
    stop/collect cycle removed is armed again once that time is
    ``REVIEW_RETRY_REARM_GRACE_S`` past, instead of stranding the review for good.

    A payment refusal is not a slow lane: the same call cannot succeed until the
    human pays, so arming another rung only spends attempts on a dead provider
    (measured 2026-12-01: 11 of 35 pending releases carried "payment is past due"
    and kept re-arming 3600s rungs for it). Such a record is marked
    ``blocked: payment`` and left ``review_pending``: the backlog check still
    reports it, and the exhaustion announcement is not spent on the provider's
    outage. It arms one probe ``REVIEW_PAYMENT_PROBE_S`` ahead (no ladder rung):
    nothing else re-runs a review, so the probe is what finds out that payment
    was restored. A probe that is refused again arms the next one; one that
    succeeds merges and re-arms the ladder normally.

    Returns True only when a unit was armed by this call. A caller that stops a
    superseded timer must require it: when the ladder is spent or the start
    failed, the old unit is the only pending attempt and stopping it loses the
    last review.
    """
    if current.get("review_pending") is False:
        return False
    if is_oversize_review_error(current.get("review_error")):
        # The request itself is over the checker's input budget. Unlike payment
        # there is no external restore, but the builder that decides whether a
        # request fits is code, not a constant: record its fingerprint and stay
        # blocked while the builder is unchanged. A changed fingerprint (or a
        # legacy blocked record with none stored) arms one delayed probe; the
        # review unit rebuilds the request and either fits now or fails locally
        # before any model call and re-records the new fingerprint.
        fingerprint = review_request_builder_fingerprint()
        recorded = current.get("review_request_builder")
        current["review_retry_state"] = "blocked: oversize"
        now = time.time()
        since = _ladder_since(current)
        attempts = _review_attempts(home, current["id"], since)
        if recorded == fingerprint:
            # A probe that ran and failed again wrote a new failed-attempt
            # archive: settle the lane and drop the spent due. Otherwise a due
            # still ahead is a probe in flight, and one past its grace is a lost
            # probe the scan must re-arm.
            if current.get("review_retry_attempts") != attempts:
                current["review_retry_attempts"] = attempts
                current.pop("review_retry_due", None)
                return False
            due = current.get("review_retry_due")
            if not (isinstance(due, (int, float)) and now >= due + REVIEW_RETRY_REARM_GRACE_S):
                return False
        else:
            # New baseline: the probe's own failure is the next archive.
            current["review_ladder_since"] = now
            current["review_retry_attempts"] = attempts
        current["review_request_builder"] = fingerprint
        try:
            current["review_retry_due"] = schedule_review_retry(
                home, current, due=now + REVIEW_OVERSIZE_PROBE_S + _retry_spread(current["id"]))
        except (OSError, subprocess.SubprocessError) as exc:
            if recorded is None:
                current.pop("review_request_builder", None)
            else:
                current["review_request_builder"] = recorded
            current.pop("review_retry_due", None)
            current["review_retry_state"] = f"scheduling failed: {exc}"
            return False
        return True
    if is_payment_error(current.get("review_error")):
        # One slow probe, not a rung: the review re-runs after payment is restored
        # (a probe that is still refused arms the next one). A probe already pending
        # is kept, so a repeated merge of the same refusal arms nothing new.
        now = time.time()
        due = current.get("review_retry_due")
        current["review_retry_state"] = "blocked: payment"
        if isinstance(due, (int, float)) and now < due:
            return False
        # Probe refusals must not spend a later ladder: start its count after this one.
        # The recorded attempt count belongs to the old ladder too; keeping it would make
        # the re-arm scan's _accepted_attempt gate compare a stale count against archives
        # since this new start and skip a destroyed probe.
        current["review_ladder_since"] = now
        current["review_retry_attempts"] = _review_attempts(home, current["id"], now)
        try:
            current["review_retry_due"] = schedule_review_retry(
                home, current, due=now + REVIEW_PAYMENT_PROBE_S + _retry_spread(current["id"]))
        except (OSError, subprocess.SubprocessError) as exc:
            current.pop("review_retry_due", None)
            current["review_retry_state"] = f"scheduling failed: {exc}"
            return False
        return True
    fresh_ladder = False
    if current.get("review_retry_state") == "exhausted" and _spent_before_quota_reset(home, current, time.time()):
        # The refusing quota has reset since the spent ladder's last failure: start a
        # fresh ladder that counts only failures from now on, with no quota wait (the
        # reset already passed, and the time-only parser would name tomorrow's).
        current["review_ladder_since"] = time.time()
        fresh_ladder = True
    since = _ladder_since(current)
    attempts = _review_attempts(home, current["id"], since)
    if current.get("review_retry_attempts") == attempts:
        # The recorded rung was already scheduled. Arm it again only when the
        # unit is gone: due long past with no archive since, or a legacy record
        # whose due time was never recorded. Both are a retry a stop/collect
        # cycle removed (a flip, a unit reset), not one waiting to fire.
        if not _review_retry_lost(current, time.time(), home=home):
            return False
    delay = review_retry_delay(home, current["id"], since=since)
    try:
        if delay is None:
            current["review_retry_state"] = "exhausted"
            current.pop("review_retry_due", None)
            _announce_exhausted_review_retry(home, current)
        else:
            now = time.time()
            # Claude's newer refusal text can name a time-only quota reset. A
            # normal exponential rung may precede it, repeatedly spending an
            # attempt against an account that cannot recover yet.
            quota_reset = None if fresh_ladder else claude_reset_at({"result": current.get("review_error")}, now=now)
            if quota_reset is not None:
                delay = max(delay, quota_reset - now + REVIEW_QUOTA_RESET_GRACE_S)
            requested_delay = delay
            armed = schedule_review_retry(home, current, due=now + delay + _retry_spread(current["id"]))
            current["review_retry_state"] = f"scheduled in {int(requested_delay)}s"
            current["review_retry_due"] = armed
    except (OSError, subprocess.SubprocessError) as exc:
        # Leave the attempt uncounted so a later merge retries the scheduling.
        current["review_retry_state"] = f"scheduling failed: {exc}"
        return False
    current["review_retry_attempts"] = attempts
    return delay is not None


def _identity(record):
    """The review identity a record names, or ``None`` when it names none.

    A partially written or malformed record must not fail the whole work poll
    (review note on 3a2379dd, 2026-11-17): this scan can only act on a record
    that names its identity, so it skips the rest and leaves their repair to
    whoever owns that record.
    """
    identity = record.get("id")
    return identity if isinstance(identity, str) and identity else None


def reviewable(record):
    """Whether ``review()`` can act on this record: a committed delivery or observation."""
    return (record.get("phase") in ("delivered", "reverting", "reverted")
            or record.get("observed") is True)


def _postponed_retry_timers(record, live):
    """The live ``.timer`` units for ``record``'s sha."""
    return list(live.get((record.get("sha") or "")[:12], {}).get("timers", ()))


@contextmanager
def review_records_lock(home):
    """Serialise the read-modify-write of ``work/releases`` review records.

    The re-arm scan and ``merge_review`` each read a record, decide, and write it
    back; a delivery or activation writes records too but takes ``delivery_lock``
    exclusively, which both callers still take *shared*. This lock orders the two
    shared readers against each other, which ``delivery_lock`` cannot do: it is
    held shared by every running wake, so making either caller exclusive there
    starves it exactly while any role is awake (measured 2026-11-17: all sixteen
    overdue retries and seventy queued review results were refused).

    Non-blocking: a busy record write is this poll's skip and the next poll's
    turn. The scan holds it for one pass and a merge for one result.
    """
    path = Path(home)/"work"/".review-records.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise DeliveryBusy("another scan or merge holds the review records") from None
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def rearm_lost_review_retries(home, *, clock=time.time, live_units=None, stop=None, skipped=None):
    """Re-arm the retries whose transient unit a stop/collect cycle removed or postponed.

    ``merge_review`` only reaches a record when a result arrives, and a destroyed
    retry unit never produces one, so the loss needs a scan: ``work poll`` runs
    every couple of minutes over the whole home. ``_review_retry_lost`` decides
    which records are affected; a record whose retry unit is still live and whose
    deadline has not been missed is left untouched, as is one running a review
    now. The scan takes ``delivery_lock`` *shared*, so it runs while a wake holds
    the same lock shared and is still refused while a delivery or activation holds
    it exclusively (measured 2026-11-17: an exclusive scan was refused exactly
    while any role was awake, so all sixteen overdue records were skipped and the
    re-arm never happened). ``review_records_lock`` serialises the scan against
    ``merge_review``, which now shares the same two locks; two polls cannot arm
    the same rung twice, and ``skipped`` collects the identities a delivery or
    activation held off so the poll line shows the starvation. A
    live timer whose recorded deadline is long past is replaced: the calendar
    rung is armed first and the postponed timer is then stopped, so only one rung
    is pending.

    ``live_units`` is the ``units.live_review_retry_units()`` answer; it is
    computed once per scan so the whole home costs one manager query and every
    record sees the same snapshot.

    Returns the identities re-armed, for the poll's log line.
    """
    try:
        with review_records_lock(home):
            return _rearm_scan(home, clock=clock, live_units=live_units, stop=stop, skipped=skipped)
    except DeliveryBusy:
        # A merge is writing a result; this poll leaves the record to the next one.
        return []


def _rearm_scan(home, *, clock, live_units, stop, skipped):
    """The single scanned pass: called only while ``review_records_lock`` is held."""
    live = units.live_review_retry_units(_review_unit_prefix(home)) if live_units is None else live_units
    live_shas = frozenset(live)
    timer_shas = frozenset(sha for sha, groups in live.items() if groups.get("timers"))
    stop = _stop_timers if stop is None else stop
    armed = []
    records_dir = Path(home)/"work/releases"
    for row in release_records.records(home, records_dir):
        if "error" in row:
            # A record being rewritten or malformed keeps its evidence; the next
            # poll re-reads it. A malformed record is not this scan's to repair,
            # and must not fail the whole poll.
            continue
        path = records_dir / row["file"]
        try:
            current = row["fields"]
            if not current or current.get("review_pending") is not True:
                continue
            if not reviewable(current):
                # review() refuses any phase but delivered/reverting/reverted (or an
                # observed record), so a rung armed here could only start a unit that
                # exits 2 without a model call -- and the scan would re-arm it every
                # poll forever. Measured 2026-12-23: 136 of 188 unique retry starts in
                # two hours landed on check-failed/delivery-busy/activating/...
                # records with no result file, each one refused. Retire any rung an
                # earlier scan already armed for such a record (2026-12-23 11:37Z:
                # 213 still had a future due): its timer would fire once, exit 2
                # without a model call, and clear nothing. The due is dropped with
                # the timer; if the record is delivered again the scan's
                # first-strand path (or merge_review) arms a fresh rung.
                try:
                    with delivery_lock(home, shared=True):
                        fresh = read_json(path)
                        if (not fresh or fresh.get("review_pending") is not True
                                or reviewable(fresh)):
                            continue
                        current = fresh
                        timers = _postponed_retry_timers(current, live)
                        if timers:
                            stop(timers)
                        if "review_retry_due" in current:
                            current.pop("review_retry_due", None)
                            write_json(path, current)
                except DeliveryBusy:
                    if skipped is not None:
                        identity = _identity(current)
                        if identity is not None:
                            skipped.append(identity)
                continue
            identity = _identity(current)
            if identity is None:
                continue
            if not _accepted_attempt(current.get("review_retry_attempts") or 0,
                                     _review_attempts(home, identity, _ladder_since(current)),
                                     _merged_failed_attempt(home, identity)):
                continue
            if not _review_retry_lost(current, clock(), live_shas, timer_shas, home=home):
                continue
            try:
                with delivery_lock(home, shared=True):
                    current = read_json(path)
                    if not current or current.get("review_pending") is not True:
                        continue
                    identity = _identity(current)
                    if identity is None:
                        continue
                    if not _accepted_attempt(current.get("review_retry_attempts") or 0,
                                             _review_attempts(home, identity, _ladder_since(current)),
                                             _merged_failed_attempt(home, identity)):
                        continue
                    if not _review_retry_lost(current, clock(), live_shas, timer_shas, home=home):
                        continue
                    if schedule_review_retry_if_needed(home, current):
                        # The replacement is armed; the postponed timer must not fire
                        # a second review. When the ladder is spent or the start
                        # failed nothing replaced it, and the old unit is left to run
                        # its one attempted review rather than be lost to a
                        # scheduling decision.
                        stop(_postponed_retry_timers(current, live))
                    write_json(path, current)
            except DeliveryBusy:
                # A delivery or activation holds the lock exclusively; this poll
                # cannot read-modify-write safely. Count it so the skip is visible
                # instead of looking like nothing was overdue.
                if skipped is not None:
                    skipped.append(identity)
                continue
        except (OSError, ValueError, subprocess.SubprocessError):
            # A transient start failure or a record being rewritten keeps its
            # evidence; the next poll re-reads it. A malformed record is not
            # this scan's to repair, and must not fail the whole poll.
            continue
        armed.append(identity)
    return armed


REVIEW_FINDING_REOFFER_S = 24 * 3600
"""How long an open review finding waits before the owner is reminded again.

``merge_review`` adds one ``review-<sha12>`` intention when a finding merges, and
``owed.advance`` deletes an intention when a wake consumes it whether or not a
disposition was recorded. An owner that yielded without deciding left the finding
with no future reminder: measured 2026-12-25, 152 merged findings had no live
decision (oldest 39 days) and only one review intention existed. Re-arm one
daily ``review-findings`` intention per owner until every finding has a live
disposition.
"""


def _review_alleges_defect(review: dict) -> bool:
    """Whether the stored review rows name a concrete defect.

    Mirrors ``checks/review-backlog.py``: a record whose rows carry no
    ``suspicious`` verdict alleged nothing and owes missing evidence, not a
    fix-or-revert decision. A record with no readable rows keeps its finding.
    """
    rows = (((review or {}).get("response") or {}).get("results")) or []
    if not any(isinstance(row, dict) for row in rows):
        return True
    return any(isinstance(row, dict) and row.get("verdict") == "suspicious" for row in rows)


def reoffer_open_review_findings(home, *, clock=time.time):
    """Re-arm one daily reminder per owner for merged findings with no decision.

    Returns the owners re-armed, for the poll's log line. An owner with a live
    ``review-*`` intention is left alone (the fresh six-hour notice or a previous
    reminder is already pending); a finding with a live disposition on
    ``review-<sha12>`` is settled. A reminder or fresh notice armed before the
    owner recorded its disposition is removed here, so a settled finding does
    not wake the owner when that stale intention comes due.
    """
    from . import dispositions, intentions

    now = clock()
    try:
        rows = release_records.records(home, Path(home) / "work" / "releases")
    except release_records.ReleaseRecordsUnknown:
        return []
    open_by_owner: dict[str, list[dict]] = {}
    finding_owners: set[str] = set()
    decided_keys: list[tuple[str, str]] = []
    for row in rows:
        if "error" in row:
            continue
        current = row.get("fields") or {}
        if current.get("phase") != "delivered" or current.get("review_state") != "action-needed":
            continue
        if not _review_alleges_defect(current.get("review")):
            continue
        sha = current.get("sha")
        owner = current.get("owner")
        if (not isinstance(sha, str) or len(sha) < 12
                or not isinstance(owner, str)
                or not set(owner) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")
                or owner[0] in "-"):
            continue
        finding_owners.add(owner)
        if dispositions.active(home, "review-" + sha[:12], now=now) is not None:
            decided_keys.append((owner, "review-" + sha[:12]))
            continue
        open_by_owner.setdefault(owner, []).append(current)
    for owner, key in decided_keys:
        intentions.remove(home, owner, key)
    for owner in sorted(finding_owners):
        if owner not in open_by_owner:
            intentions.remove(home, owner, "review-findings")
    reminded = []
    for owner, findings in sorted(open_by_owner.items()):
        if any(str(item.get("id", ""))[:7] == "review-" for item in intentions.list_(home, owner)):
            continue
        oldest = min(findings, key=lambda r: r.get("reviewed_at") or r.get("delivered_at") or r.get("created_at") or 0)
        sha12 = str(oldest.get("sha"))[:12]
        intentions.add(
            home, owner, "review-findings",
            note=(f"{len(findings)} release review finding(s) still have no recorded fix-or-revert decision "
                  f"(oldest review-{sha12}); decide each and record the disposition on review-<sha12>"),
            due=now + REVIEW_FINDING_REOFFER_S)
        reminded.append(owner)
    return reminded


INCONCLUSIVE_RERUN_MAX_PER_POLL = 3
"""Inconclusive re-runs one ``work poll`` may arm."""

INCONCLUSIVE_RERUN_MAX_ATTEMPTS = 3
"""Re-runs one inconclusive record receives before it stops being scheduled."""

INCONCLUSIVE_RERUN_PAUSE_UNKNOWN = 2
"""Consecutive unknown re-run answers that pause the scan."""

INCONCLUSIVE_RERUN_PAUSE_S = 24 * 3600
"""How long two consecutive unknown answers pause inconclusive re-runs.

A refusal that names its quota reset pauses the scan until that reset plus
``REVIEW_QUOTA_RESET_GRACE_S`` instead, when that is later: measured 2026-12-21,
three probes all refused with "resets Dec 23, 3am (UTC)", but the pause from the
previous two unknown answers ran out Dec 22 03:44Z, nearly a day early, and the
next probes would have met the same refusal.
"""

INCONCLUSIVE_RERUN_RELEASE_GRACE_S = REVIEW_RETRY_REARM_GRACE_S
"""How long past its arm time a re-run claim with no live unit may age before it is released.

The claim is written before a one-second retry unit is started; if that unit is
stopped, collected or never fires, nothing writes the result that clears the
claim, and the scan skips a claimed record forever (measured 2026-12-13: 72
claims 12.7-13.5 h old, none with a live unit). The retry ladder treats the same
silence as a lost rung after this grace (``REVIEW_RETRY_REARM_GRACE_S``), so the
claim uses the same rule.
"""


def _inconclusive_rerun_ledger(home):
    """The durable attempt ledger for scheduled inconclusive re-runs.

    Merged inconclusive records carry no retry state, so the scan needs its
    own bounded memory or a later poll would burn the same record again.
    Missing or malformed content reads as an empty ledger; the consequence is
    at most one extra bounded attempt, never an unbounded loop here.
    """
    path = Path(home) / "work" / "reviews" / "inconclusive-reruns.json"
    body = read_json(path)
    ledger = {"attempts": {}, "unknown_streak": 0, "paused_until": 0.0, "paused_builder": None,
              "paused_reason": None, "quota_paused_until": 0.0}
    if isinstance(body, dict):
        if isinstance(body.get("attempts"), dict):
            ledger["attempts"] = {str(k): int(v) for k, v in body["attempts"].items()
                                  if isinstance(v, (int, float)) and v > 0}
        if isinstance(body.get("unknown_streak"), (int, float)):
            ledger["unknown_streak"] = int(body["unknown_streak"])
        if isinstance(body.get("paused_until"), (int, float)):
            ledger["paused_until"] = float(body["paused_until"])
        if isinstance(body.get("paused_builder"), str):
            ledger["paused_builder"] = body["paused_builder"]
        if body.get("paused_reason") in ("quota", "unknown"):
            ledger["paused_reason"] = body["paused_reason"]
        if isinstance(body.get("quota_paused_until"), (int, float)):
            ledger["quota_paused_until"] = float(body["quota_paused_until"])
    return ledger


def _save_inconclusive_rerun_ledger(home, ledger):
    path = Path(home) / "work" / "reviews" / "inconclusive-reruns.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, ledger)


def _record_inconclusive_rerun_outcome(home, identity, verdict, *, error=None, clock=None):
    """Count one scheduled inconclusive re-run answer in the ledger.

    An unknown answer advances the consecutive-unknown streak; reaching
    ``INCONCLUSIVE_RERUN_PAUSE_UNKNOWN`` pauses the scan so a population
    that keeps answering unknown is not re-burned every poll. Any settling
    verdict (clear or action-needed) resets the streak.

    When the answer named a quota reset, the pause lasts at least until that
    reset plus ``REVIEW_QUOTA_RESET_GRACE_S``: re-arming before the provider's
    own window reopens only buys the same refusal (2026-12-21: the fixed day
    pause ended Dec 22 03:44Z, before the Dec 23 03:00Z reset the refusals
    named). ``error`` is the refusal text of the answer being recorded, or
    None when the answer was not an error. Only that fresh text can name a
    reset: a returned verdict has no refusal, and the error left on the record
    on disk by an earlier probe is stale text that must not extend the pause.
    The ledger records ``paused_reason``: a quota-reset pause is not bound to
    the request builder (a builder change must not lift it), while an
    unknown-streak pause stores ``paused_builder`` so a delivered builder
    change can re-arm one probe.

    ``clock`` defaults to ``time.time`` resolved at call time, not in the
    signature: a default argument binds the function once at import, so a
    caller (or test) that patches ``time.time`` after import would be ignored
    and the pause would be computed from the real clock (measured 2026-12-22:
    the promotion test's paused_until was now+24h from the wall clock instead
    of the named reset plus grace).
    """
    if clock is None:
        clock = time.time
    ledger = _inconclusive_rerun_ledger(home)
    ledger["attempts"][identity] = ledger["attempts"].get(identity, 0) + 1
    if verdict == "inconclusive":
        ledger["unknown_streak"] += 1
        if ledger["unknown_streak"] >= INCONCLUSIVE_RERUN_PAUSE_UNKNOWN:
            now = clock()
            pause = now + INCONCLUSIVE_RERUN_PAUSE_S
            reset = claude_reset_at({"result": error}, now=now)
            quota_until = ledger["quota_paused_until"]
            if reset is not None:
                quota_until = max(quota_until, reset + REVIEW_QUOTA_RESET_GRACE_S)
            ledger["quota_paused_until"] = quota_until
            if max(pause, quota_until) > ledger["paused_until"]:
                ledger["paused_until"] = max(pause, quota_until)
                if quota_until >= pause:
                    ledger["paused_reason"] = "quota"
                    ledger["paused_builder"] = None
                else:
                    ledger["paused_reason"] = "unknown"
                    ledger["paused_builder"] = review_request_builder_fingerprint()
            ledger["unknown_streak"] = 0
    else:
        ledger["unknown_streak"] = 0
    _save_inconclusive_rerun_ledger(home, ledger)
    return ledger["attempts"][identity]


def _commits_present(home, record):
    """Whether both reviewed commits still exist in the shared checkout.

    ``review()`` re-materializes missing trees from Git, so commit presence
    is the re-runnability criterion the backlog check reports.
    """
    repo = _review_repository(home)
    for sha in (record.get("sha"), record.get("previous")):
        if not isinstance(sha, str) or not sha:
            return False
        try:
            result = subprocess.run(["git", "-C", str(repo), "cat-file", "-e", sha + "^{commit}"],
                                    capture_output=True)
        except OSError:
            return False
        if result is None or result.returncode != 0:
            return False
    return True


def _rerun_claim_live(record, now, live_units):
    """True while a record's re-run claim still names work that can answer it.

    The claim exists so the scan does not arm a second run for a record. Its unit
    is a transient one-shot, so a stop/collect cycle or a missed deadline leaves
    the claim with nothing to produce the result that clears it, and a claim that
    is trusted forever strands the record (measured 2026-12-13: 72 claims
    12.7-13.5 h old, none with a live unit). A live service is a review running
    now and holds the claim; otherwise it holds only within
    ``INCONCLUSIVE_RERUN_RELEASE_GRACE_S`` of when it was armed, the same grace
    ``_review_retry_lost`` gives a retry unit that went silent. A claim with no
    readable arm time is stale: the record keeps its verdict and the ledger
    bounds how often it can be claimed again.
    """
    claim = record.get("review_rerun")
    if not isinstance(claim, dict):
        return False
    groups = live_units.get((record.get("sha") or "")[:12]) or {}
    if groups.get("services"):
        return True
    armed = claim.get("scheduled_at")
    if not isinstance(armed, (int, float)):
        return False
    return now < armed + INCONCLUSIVE_RERUN_RELEASE_GRACE_S


def schedule_inconclusive_reruns(home, *, clock=time.time,
                                 per_poll=INCONCLUSIVE_RERUN_MAX_PER_POLL,
                                 max_attempts=INCONCLUSIVE_RERUN_MAX_ATTEMPTS,
                                 live_units=None, skipped=None):
    """Arm a bounded number of inconclusive re-runs, oldest first.

    An inconclusive verdict merged with ``review_pending`` false, so the
    retry ladder never revisits it and nothing scheduled a re-run (measured
    2026-12-12: 158 re-runnable records, backlog RED on them alone). This
    scan is that consumer: ``work poll`` calls it every couple of minutes.
    It arms at most ``per_poll`` runs due immediately, each record at most
    ``max_attempts`` scheduled runs in total, skips a record whose retry unit is
    live, and stops entirely while the ledger's pause (two consecutive unknown
    answers) is in force, so a reviewer that keeps lacking evidence is not paid
    for repeatedly. A claim whose unit is gone is released after
    ``INCONCLUSIVE_RERUN_RELEASE_GRACE_S`` (see ``_rerun_claim_live``), which is
    what lets the scan claim the record again instead of skipping it forever.
    An answer that named the request budget is skipped only while the request
    builder that produced it is unchanged (``review_rerun_builder``): a
    delivered builder change (``7e04b533d`` shared caller windows) re-arms one
    probe under the new builder, as ``blocked: oversize`` does, even when the
    record already spent its attempt cap on the old builder.

    Returns the identities armed. ``skipped`` collects identities a busy
    delivery lock held off, mirroring ``rearm_lost_review_retries``.
    """
    try:
        with review_records_lock(home):
            return _schedule_inconclusive_reruns(home, clock=clock, per_poll=per_poll,
                                                  max_attempts=max_attempts,
                                                  live_units=live_units, skipped=skipped)
    except DeliveryBusy:
        return []


def _schedule_inconclusive_reruns(home, *, clock, per_poll, max_attempts, live_units, skipped):
    ledger = _inconclusive_rerun_ledger(home)
    builder = review_request_builder_fingerprint()
    now = clock()
    if now < ledger["paused_until"]:
        # A pause from two consecutive unknown answers was measured on the
        # builder that produced those requests. A delivered builder change
        # (different request bytes) is the one reason to probe again, and only
        # when the pause explicitly records that builder-bound reason: a named
        # provider quota-reset pause is not builder-bound, and a legacy ledger
        # pause with no recorded reason holds to its recorded horizon.
        if (ledger.get("paused_reason") == "unknown"
                and isinstance(ledger.get("paused_builder"), str)
                and ledger["paused_builder"] != builder):
            ledger["unknown_streak"] = 0
            ledger["paused_builder"] = None
            quota_until = ledger.get("quota_paused_until", 0.0)
            ledger["paused_until"] = quota_until if quota_until > now else 0.0
            ledger["paused_reason"] = "quota" if quota_until > now else None
            _save_inconclusive_rerun_ledger(home, ledger)
        if now < ledger["paused_until"]:
            return []
    live = units.live_review_retry_units(_review_unit_prefix(home)) if live_units is None else live_units
    candidates = []
    for path in sorted((Path(home) / "work" / "releases").glob("*.json")):
        try:
            record = read_json(path)
        except (OSError, ValueError):
            continue
        if not record or record.get("phase") != "delivered":
            continue
        if record.get("review_pending") is not False or record.get("review_state") != "inconclusive":
            continue
        identity = _identity(record)
        if identity is None:
            continue
        if _rerun_claim_live(record, clock(), live):
            continue
        budget_named = _answer_named_budget(home, identity)
        if budget_named and record.get("review_rerun_builder") == builder:
            continue
        # A budget-named answer from an earlier builder is re-opened for one
        # probe even when the attempt cap is spent: those attempts went to the
        # old request, and the builder-change rule replaces the cap for that
        # case. A non-budget answer keeps the total-attempt cap.
        if not budget_named and ledger["attempts"].get(identity, 0) >= max_attempts:
            continue
        if (record.get("sha") or "")[:12] in live:
            continue
        if not _commits_present(home, record):
            continue
        when = record.get("delivered_at") or record.get("created_at") or 0
        candidates.append((when if isinstance(when, (int, float)) else 0,
                           record.get("sha") or "", path, identity))
    # Oldest delivery first, so the longest-waiting record is armed first. The per-poll
    # cap can defer a record whose claim was just released to a later poll: this ordering
    # does not prioritize it. The ledger's attempt cap and the grace in _rerun_claim_live
    # bound how often each record is retried either way.
    candidates.sort(key=lambda item: (item[0], item[1]))
    armed = []
    for _when, _sha, path, identity in candidates[:per_poll]:
        try:
            with delivery_lock(home, shared=True):
                current = read_json(path)
                if not current or current.get("review_state") != "inconclusive":
                    continue
                if isinstance(current.get("review_rerun"), dict) and \
                        _rerun_claim_live(current, clock(), live):
                    continue
                current_budget = _answer_named_budget(home, identity)
                if current_budget and current.get("review_rerun_builder") == builder:
                    continue
                if not current_budget and ledger["attempts"].get(identity, 0) >= max_attempts:
                    continue
                current = dict(current)
                current["review_rerun_builder"] = builder
                current["review_rerun"] = {"scheduled_at": clock(),
                                           "attempt": ledger["attempts"].get(identity, 0) + 1}
                schedule_review_retry(home, current, due=clock() + 1)
                write_json(path, current)
        except DeliveryBusy:
            if skipped is not None:
                skipped.append(identity)
            continue
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        armed.append(identity)
    return armed


_BUDGET_EVIDENCE = ("context_complete", "omitted_over_limit", "truncat")
"""Words in a reviewer's unknown reason that name the request budget itself.

The same markers ``checks/review-backlog.py`` reads to split re-runnable
answers: ``context_complete`` false, ``omitted_over_limit`` or a truncation.
"""


def _answer_named_budget(home, identity):
    """Whether the stored review answer says the request budget dropped context.

    A re-run rebuilds the same request, so an answer that names context the
    budget dropped cannot change on another attempt: only a wider request
    builder can settle it. Measured 2026-12-19 by ``review-backlog``: 99 of
    the 285 re-armable inconclusive records named the budget, and the scan
    kept paying for them (at most 3 per poll) until two unknown answers
    paused it for a day. The caller pairs this with the stored
    ``review_rerun_builder`` fingerprint: a changed builder (whose request
    bytes differ) re-opens the record for one probe, because the old answer
    describes the old request. An unreadable answer is not evidence: it
    returns False and the record keeps its ordinary retry.
    """
    try:
        body = read_json(Path(home) / "work" / "reviews" / f"{identity}.result.json")
    except (OSError, ValueError):
        return False
    if not isinstance(body, dict):
        return False
    rows = (((body.get("result") or {}).get("review") or {}).get("response") or {}).get("results") or []
    reasons = [str(row.get("reason") or "").lower() for row in rows
               if isinstance(row, dict) and row.get("verdict") == "unknown"]
    return any(word in reason for reason in reasons for word in _BUDGET_EVIDENCE)


def _stop_timers(names):
    """Stop the named transient timers; already-elapsed ones make this a no-op."""
    if names:
        subprocess.run(["systemctl", "--user", "stop", *names],
                       capture_output=True, text=True, timeout=30)


def _stop_review_retry_timers(home, record):
    """Stop a pending review-retry timer for a record whose verdict just merged.

    Best-effort: the verdict is already the record's answer, so a manager that
    cannot answer must not undo it. Without the stop, a rung armed by an earlier
    error fires once and its review() returns immediately for the merged record.
    """
    try:
        live = units.live_review_retry_units(_review_unit_prefix(home))
        _stop_timers(_postponed_retry_timers(record, live))
    except (OSError, subprocess.SubprocessError):
        pass


def review_queue_path(home, record):
    # The same SHA from a different base has a different scoped diff to read.
    key = record["sha"] + ("-" + record["previous"] if record.get("previous") else "")
    return Path(home)/"work/reviews"/f"{key}.json"


def _commit_at(repo, sha):
    """The SHA's commit timestamp, or ``None``: a measurement must never fail a promotion."""
    try:
        return float(boundary.commit_time(repo, sha))
    except (ValueError, TypeError, OSError):
        return None


def _promote(home, repo, sha, *, check, observe, previous, activate=None, probe=run,
            reviewer=None, closure=closure, strong_patch=None, request_id=None, wait_s=0, sync_repo=None):
    home, repo = Path(home), Path(repo)
    # wait_s 0 means "no hold at all" to held_delivery_lock, so the derived bound is used
    # only when the caller asks for a hold without naming its length.
    if wait_s is None:
        wait_s = activation_hold_s(home)
    boundary.full_sha(repo, sha); boundary.full_sha(repo, previous)
    paths = boundary.changed_paths(repo, previous, sha)
    kind = classification(paths)
    if kind == "strong":
        if not strong_patch: raise ValueError("high-impact change requires strong reviewed recovery evidence")
        strong = wall_patch.status(home, strong_patch)
        if not wall_patch.verified_delivery(strong): raise ValueError("strong patch has not passed recovery exercise")
        for path in paths:
            if path not in strong["files"]: raise ValueError(f"strong review does not cover {path}")
    with ExitStack() as stack:
        if activate is None:
            from .runtime_cli import default_pythonpath
            if Path(default_pythonpath()).resolve() != (home/"releases"/previous/"src").resolve():
                raise ValueError("previous SHA does not match installed wake consumer pin")
        source = materialize(home, repo, sha)
        if kind == "strong":
            bind_reviewed_source(source, strong)
        identity = sha + "-" + str(time.time_ns())
        record = dict(version=1, id=identity, sha=sha, previous=previous, source=str(source), paths=paths,
                      request_id=request_id,
                      commit_at=_commit_at(repo, sha),
                      created_at=time.time(),
                      classification=kind, phase="checking", tests_passed=False, activated=False, observed=False,
                      rollback_available=False, review_pending=kind=="ordinary", events=[])
        path = home/"work/releases"/f"{identity}.json"
        def save(): write_json(path, record)
        save()
        # Fence new wakes from promotion start rather than only after the check stage. The check
        # (the whole suite) runs before the dispatch lock is taken, so a wake starting inside it
        # used to take a slot and become the longest holder the later activation hold had to
        # drain (measured 2026-12-21: 14 of 53 waits ended on a check-window starter, projected
        # 3.9 h saved over the window by fencing at promotion start). The hold is created
        # exclusively, so a manual/boot/other promotion hold is left untouched; the callback
        # releases only our exact bytes if the promotion ends before held_delivery_lock adopts it.
        early_hold = {"text": None}
        def release_early_hold():
            if early_hold["text"] is not None:
                release_promotion_hold(home, early_hold["text"])
        stack.callback(release_early_hold)
        # The check stage waits in the host-wide slot before the wake fence is written, so a
        # promotion queued behind a sibling plant's check does not fence new wakes while it
        # waits, and every launcher (cadence, wake-consumed request, manual) is spaced.
        with host_delivery_check_slot():
            record["check_started_at"] = time.time()
            early_hold["text"], early_hold_at = write_promotion_hold(home)
            env = dict(os.environ, PYTHONPATH=str(source/"src"), MISHE_SEED_HOME=str(home))
            # check and observe run with cwd=source, so relative argv binds to the release tree.
            commands = wall_patch.command_artifacts(home, [check, observe], cwd=source)
            record["command_artifacts"] = commands
            record["observe_argv"] = observe
            from .roles import declared
            attributed_owner = boundary.commit_role(repo, sha)
            record["owner"] = attributed_owner if attributed_owner in declared(home) else "genome"
            record["check"] = run(check, cwd=source, env=env, timeout=CHECK_TIMEOUT_S)
            if record["check"]["code"] != 0:
                record["phase"]="check-failed"; save(); return record
            try:
                closure(source, env)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                # The committed import closure is part of the check stage; a release whose tree cannot
                # import must publish FAILED like any other check failure, not stay "checking".
                record["phase"]="check-failed"; record["failure"]=str(exc)
                publish_outcome(home, record); save(); raise
            if not boundary.clean_tree(source) or boundary.head(source) != sha:
                record["phase"]="check-mutated-source"; record["failure"]="committed source changed during checks"
                publish_outcome(home, record); save(); raise ValueError(record["failure"])
            if commands != wall_patch.command_artifacts(home, [check, observe], cwd=source):
                record["phase"]="check-mutated-command"; record["failure"]="command changed during check"
                publish_outcome(home, record); save(); raise ValueError(record["failure"])
            record["tests_passed"]=True
        # New wakes were fenced from promotion start (above); the check ran the whole suite
        # without taking the dispatch lock so running wakes could settle meanwhile.
        # waiting_since lets checks/pin-delivery.py age this phase from its own start: a healthy
        # wait spans QUIET_POLL_S (120s) plus the activation hold (the longest candidate wake
        # ceiling in the route table plus the poll), and the check stage before it may take
        # CHECK_TIMEOUT_S=1500s, so created_at
        # exceeds --stuck-min 60 for a promotion doing exactly what it was told.
        record["phase"]="waiting-for-wakes"; record["waiting_since"]=time.time()
        record["quiet_poll_s"]=QUIET_POLL_S
        record["activation_hold_s"] = wait_s
        save()
        from .delivery_requests import DeliveryOwned
        lock_timings = record["lock_wait"] = {}
        wait_started = time.time()
        try:
            stack.enter_context(held_delivery_lock(home, wait_s, timings=lock_timings,
                                                   preheld=early_hold["text"], preheld_at=early_hold_at))
        except (DeliveryBusy, DeliveryOwned) as exc:
            # delivery-busy is a DEAD run for checks/pin-delivery.py. An admission refusal
            # raised here used to escape (it is a ValueError, not DeliveryBusy), leaving the
            # record saved one line above as "waiting-for-wakes" and read GREEN for a process
            # that was already gone (2026-11-18 06:13Z, sha 0148ab3e).
            record["held_delivery_lock_holder"] = getattr(exc, "holders", None)
            record["phase"] = "delivery-busy"
            record["failure"] = (str(exc) if isinstance(exc, DeliveryOwned) else
                                 f"dispatch lock still held after a {int(wait_s)}s activation hold"
                                 if wait_s else "dispatch lock busy")
            # waiting_since is stamped before the wait starts and nothing else says how long the
            # wait lasted: wait_s 0 gives up at the first busy poll, and a hold-wait records its
            # shape only in lock_wait. checks/pin-delivery.py ages this phase from waiting_since,
            # so a refusal read as a healthy in-flight wait for up to --stuck-min after its
            # process was gone (field-review 2026-12-11, sha 240cacfe: hold_s 0).
            record["wait_elapsed_s"] = round(time.time() - wait_started, 3)
            publish_outcome(home, record); save()
            raise
        moved = pin_revision(home)
        if moved and moved != previous:
            # Two promotions can run their check stages at once: the check deliberately runs
            # without the delivery lock (a request consumed by a wake and the cadence promotion can
            # overlap), so the pin may have moved before this one reaches activation. Activating
            # here would point consumers at an older sha, and a failed probe would roll the pin
            # back past a delivery that already succeeded. Refuse before any effect.
            record["phase"] = "delivery-busy"
            record["failure"] = (f"the pin moved to {moved[:8]} while this promotion checked; "
                                 f"refusing to activate {sha[:8]} from previous {previous[:8]}")
            save(); return record
        latch = containment_latch()
        if latch:
            record["phase"] = "delivery-busy"
            record["failure"] = (f"the host guard latch {latch['name']!r} is set; refusing to activate "
                                 f"{sha[:8]} until it is cleared")
            publish_outcome(home, record); save(); return record
        record["phase"]="activating"; save()
        configs = {str(p):wall_patch.snapshot(p) for p in config_paths(home)} if activate is None else {}
        record["config_before"]=configs; record["rollback_available"]=True; save()
        switch = activate or (lambda root, target: _activate_default(home, repo, root, target, sync_repo=sync_repo))
        try:
            record["activation_started_at"] = time.time(); save()
            # The check built every crate from this release tree; install the
            # non-component installs whose compiled source drifted so the probe
            # and future consumers run release bytes (plan 10.358/10.360).
            record["binaries_refreshed"] = site_binaries.refresh_dependents(home, source, sha)
            record["provenance"] = site_binaries.provenance_snapshot(home, source, sha)
            save()
            flip_us = switch(source,sha); record["activated"]=True; record["events"].append("activated"); save()
            # the probe drains consumer invocations that started before the pin flipped (pin_observation).
            # A consumer starting during the pin mirror write or unit sync already resolves the new pin.
            # A later cutoff would put it in the 420 s drain even if it can legitimately run 35 minutes.
            env = dict(env, MISHE_PIN_CUTOFF_US=str(flip_us or time.monotonic_ns() // 1000))
            if activate is None:
                record["consumer_invocation"] = boundary.invoke_arm_consumer(source/"src")
            record["observe"] = probe(observe,cwd=source,env=env,timeout=OBSERVE_TIMEOUT_S)
            if record["observe"]["code"] != 0:
                # The probe's own line is the cause a subscriber needs (2026-11-17: the detail read
                # only "functional probe failed" while the record held the unit that vanished).
                diagnostic = release_boundary.failing_line(record["observe"].get("output"))
                raise ValueError("functional probe failed" + (f": {diagnostic}" if diagnostic else ""))
            record["config_after"] = {str(p):wall_patch.snapshot(p) for p in config_paths(home)} if activate is None else {}
            record.update(observed=True,phase="delivered",delivered_at=time.time()); save()
        except Exception as exc:
            # Broad by necessity, not convenience: activation can raise RuntimeError (ensure_dual_probe's
            # "root-fs probe not running from its installed unit", 2026-12-15 fa80f1d3 and cf567b0d1), which the
            # old (OSError, ValueError, SubprocessError) handler missed — the pin had already flipped, no rollback
            # ran, the record stayed "activating" forever and the CLI turned the escape into exit 2. Any failure
            # after the flip must reach the rollback below and be named in the record.
            record["failure"] = str(exc); record["events"].append("rollback-started"); save()
            record["rollback_at"] = time.time()
            try:
                old = _rollback_release(home, repo, previous, sync_repo)
                try:
                    site_binaries.restore_binaries(home, record.get("binaries_refreshed") or [])
                except Exception as restore_error:
                    record["rollback_error"] = "; ".join(
                        part for part in (record.get("rollback_error"), f"binaries: {restore_error}") if part)
                if activate is not None:
                    rollback_flip_us = switch(old, previous)
                else:
                    # The pin move must not depend on the unit restore: a failed restore used to
                    # skip point() and leave the pin on the release whose observation failed
                    # (reproduced 2026-12-10 by field-review: restore raises, pin stays on sha).
                    try:
                        restore_configuration(home, configs)
                    except Exception as restore_error:
                        record["rollback_error"] = "; ".join(
                            part for part in (record.get("rollback_error"), str(restore_error)) if part)
                    rollback_flip_us = point(home, old)
                    record["restored_consumer_invocation"] = boundary.invoke_arm_consumer(old/"src")
                # the probe code is the NEW source (an older release may not carry it); cwd names the release being observed
                rollback_env = dict(env, MISHE_PIN_CUTOFF_US=str(rollback_flip_us or time.monotonic_ns() // 1000))
                record["rollback_probe"] = probe(observe,cwd=old,env=rollback_env,timeout=OBSERVE_TIMEOUT_S)
                # A restore error keeps the outcome UNKNOWN even when the pin's probe passes:
                # the units may still name the failed release while the pointer is old.
                clean = record["rollback_probe"]["code"]==0 and "rollback_error" not in record
                record["phase"]="rolled-back" if clean else "UNKNOWN"
                record["rollback_completed_at" if clean else "rollback_failed_at"] = time.time()
            except Exception as restore_error:
                record.update(phase="UNKNOWN",rollback_error=str(restore_error),rollback_failed_at=time.time())
            save(); return record
        if kind == "ordinary":
            try: (reviewer or (lambda r:enqueue_review(home,r)))(record)
            except (OSError,ValueError,subprocess.SubprocessError) as exc: record["review_error"]=str(exc)
            save()
        return record



def record_path(home, identity):
    from .observations import validate_slug
    validate_slug(identity)
    return Path(home)/"work/releases"/f"{identity}.json"


def revert(home, identity):
    path = record_path(home, identity)
    with delivery_lock(home):
        record = read_json(path)
        if not record or record["phase"] != "delivered": raise ValueError("revert needs a delivered release")
        if {str(p) for p in config_paths(home)} != set(record.get("config_after", {})):
            raise ValueError("consumer configuration inventory changed since promotion; reconcile later owned additions before revert")
        for name, value in record.get("config_after", {}).items():
            if wall_patch.snapshot(Path(name)) != value: raise ValueError("consumer configuration changed since promotion")
        site_binaries.check_revertable(home, record.get("binaries_refreshed") or [])
        record.update(phase="reverting", revert_started_at=time.time())
        write_json(path, record)
        try:
            restore_configuration(home, record["config_before"])
            site_binaries.restore_binaries(home, record.get("binaries_refreshed") or [])
            old = Path(home)/"releases"/record["previous"]
            point(home, old)
            record["restored_consumer_invocation"] = boundary.invoke_arm_consumer(old/"src")
            record["revert_probe"] = run(record["observe_argv"], cwd=old,
                env=dict(os.environ, PYTHONPATH=str(old/"src"), MISHE_SEED_HOME=str(home)), timeout=OBSERVE_TIMEOUT_S)
            record["phase"] = "reverted" if record["revert_probe"]["code"] == 0 else "UNKNOWN"
            record["reverted_at" if record["phase"] == "reverted" else "revert_failed_at"] = time.time()
        except (OSError,ValueError,subprocess.SubprocessError) as exc:
            record.update(phase="UNKNOWN",revert_error=str(exc),revert_failed_at=time.time())
        write_json(path,record)
        return record


def _release_intent(source, previous, sha, paths, repo=None):
    """The commit messages of the window that touch the reviewed ``paths``.

    The messages are the author's own statement of what changed and why; a
    reviewer reading only the diff cannot always recover that intent. A window
    can hold commits whose files this review does not carry: release 7fd9252b
    reviewed only docs/operating.md, yet its window held the silent-tool-loop
    commits, and the reviewer judged that claim unverifiable without the source
    diff (unknown). Only commits that touch a reviewed path join the intent, so
    every claim the reviewer reads has its bytes in the request. The pathspec
    filters inside git, so no text parsing is needed here.
    The shared checkout is preferred: a reviewed worktree is pruned once its
    release is delivered, and a pruned tree used to yield no rationale at all,
    which is why a re-run could not recover the context its reviewer asked for.
    Falls back to the release tree, then to "" rather than failing the review.
    """
    scoped = list(paths)
    if not scoped:
        return ""
    for base in ((repo,) if repo else ()) + (source,):
        try:
            raw = boundary.git(base, "log", "--format=%h %s%n%b", f"{previous}..{sha}", "--", *scoped)
        except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
            # AttributeError covers tests that stub the shared subprocess module; this
            # helper must never fail a review, so any git trouble yields no intent.
            continue
        text = commit_intent_text(raw)
        if text:
            return text
    return ""

_DESCRIBED_MAX_BYTES = 256_000
_DESCRIBED_TOTAL_BYTES = 320_000
"""Total bounded addition: half ``wall_patch``'s own ``CONTEXT_TOTAL_BYTES``.

The byte budgets are the only bound on described files; there is no count cap.
"""


def _described_rank(token):
    """Order for a described token: code before prose, a module file before a package.

    Measured 2026-12-09 on the 21 live release trees: 16 hit the old hard cap of
    12, while a tree names ~74 tokens on average (1253 py, 225 md, 78 other), so
    the cap kept whatever a page spelled first. A reviewer's own complaints
    (unknown verdicts citing a missing module: 31 bare module names, 24 py
    paths, 10 json, 6 docs) are dominated by code, and a full run costs
    0.02-0.05 s, so order by what a reviewer traces rules to, and let the byte
    budgets stop the addition instead of an arbitrary count.
    """
    suffix = PurePosixPath(token).suffix
    if suffix == ".py":
        return 0
    if suffix in (".md", ".txt"):
        return 2
    return 1


def _described_paths(source, paths, included):
    """Repo files a changed file names, which the reviewer would otherwise never see.

    A review supplies the bytes of ``record["paths"]`` and bounded caller/import
    excerpts from the reviewed tree (``wall_patch.symbol_context``). A changed page
    that names a source file it does not change used to reach the reviewer without
    that implementation, so the documented rules could not be traced to code:
    measured on the docs releases 19fb7646 and c87cd884, where
    ``docs/network-view.md`` describes ``checks/network-care.py``'s RED/UNKNOWN
    arms and the reviewer answered "unknown" for want of that file. This helper is
    the fix: it returns those files as unchanged review entries so the rules can
    be traced to their source.

    ``page_paths_text`` decodes the path tokens a file spells; here they are
    resolved against the release tree and returned as unchanged review entries;
    a token that escapes that tree is dropped, never read or handed over. Every
    changed UTF-8 file is a source, not only a Markdown page: on release
    a5504a5f ``tools/wake_view.py`` said its outcome classes match
    ``checks/wake-waste.py``, which the reviewer could not see and reported as
    insufficient context. A non-page source must itself be UTF-8 text, because
    code and data files carry no page suffix to mark them readable.
    Deterministic: code first, then other data, then prose (``_described_rank``),
    first-appearance order within a rank; bounded by the byte budgets only.
    An over-size file is skipped, never truncated, and a file whose bytes are
    not UTF-8 is skipped too, because ``wall_patch.review`` decodes every entry
    as UTF-8 and one undecodable described file would otherwise lose the whole
    review as a ``review_error``.
    Tokens are collected first, then ranked (``_described_rank``) and added
    until the byte budgets stop them.
    """
    found, seen, total = [], set(included), 0
    source_root = source.resolve()
    tokens = []
    for name in paths:
        file = source / name
        if not file.is_file() or file.is_symlink() or file.stat().st_size > _DESCRIBED_MAX_BYTES:
            continue
        if not page_paths_text.is_page(name) and not patch_text.is_utf8(file.read_bytes()):
            continue
        text = file.read_text(errors="replace")
        # A bare page name (``claude-quota.md``) and a dotted module
        # (``mishe_tauftauf.wall_patch``) are the two spellings a page uses most
        # for code it does not change; the path-token rule sees neither. Measured
        # 2026-12-08 on the owed reviews: 1848 bare page names and 50 resolvable
        # dotted modules. A bare name joins only when exactly one file in the tree
        # carries it, so an ambiguous name is dropped rather than guessed.
        tokens += page_paths_text.referenced_paths(text)
        for group in page_paths_text.referenced_modules(text):
            tokens.append(next((c for c in group if (source / c).is_file()), ""))
    for token in sorted(dict.fromkeys(t for t in tokens if t), key=_described_rank):
        if token in seen or token in paths:
            continue
        candidate = source / token
        if not candidate.is_file() and "/" not in token:
            matches = [_ for _ in source_root.rglob(token) if _.is_file()]
            if len(matches) != 1:
                continue
            candidate = matches[0]
            token = candidate.relative_to(source_root).as_posix()
            if token in seen or token in paths:
                continue
        if not candidate.resolve().is_relative_to(source_root):
            continue
        if not candidate.is_file() or candidate.is_symlink():
            continue
        size = candidate.stat().st_size
        if size > _DESCRIBED_MAX_BYTES or total + size > _DESCRIBED_TOTAL_BYTES:
            continue
        if not patch_text.is_utf8(candidate.read_bytes()):
            continue
        seen.add(token); found.append(token); total += size
    return found


def review(home, identity):
    path = record_path(home,identity); record=read_json(path)
    if not record or (record["phase"] not in ("delivered", "reverting", "reverted") and record.get("observed") is not True):
        raise ValueError("review needs a delivered or reverted committed release")
    # An inconclusive review (the reviewer answered `unknown`) is re-runnable: its
    # merged answer settled nothing, and 141 delivered records carried it with no
    # path back (2026-12-08). Any other merged state is final.
    rerun = record.get("review_pending") is False and record.get("review_state") == "inconclusive"
    if record.get("review_pending") is False and not rerun:
        return dict(phase="reviewed", id=identity)
    queued = Path(home)/"work/reviews"/f"{identity}.result.json"
    if queued.exists():
        prior = read_json(queued)
        if "review_error" in prior.get("result", {}):
            # An explicit retry is a new attempt; retain the unavailable result.
            # A wake can defer this error's merge, so an unmerged failed result
            # also belongs here: merging it would only record the error and
            # return without re-running the model.
            archive = queued.parent/f"{identity}-{time.time_ns()}.failed-attempt.json"
            write_json(archive, prior)
        elif not (rerun and prior.get("merged") is True):
            # A merged answer is already in the record; on a re-run it is
            # replaced, not merged again (merge_review never revisits it).
            merge_review(home, queued)
            current = read_json(path)
            return dict(phase="reviewed" if current.get("review_pending") is False else "review-pending", id=identity)
    source=Path(record["source"])
    if not source.is_dir():
        # The release worktree was pruned (disk budget reclaim); the commit is
        # still in Git, so re-materialise the exact reviewed tree instead of
        # failing every retry with "reviewed tree is missing" (2026-12-01).
        # The record's own directory was itself a git worktree of the shared
        # checkout, so the worktree registration still names it as missing;
        # ``add --force`` replaces it, and a plain ``add`` fails with
        # "already registered worktree".
        source=_rematerialize(Path(home),record["sha"])
    # The disk-budget prune reclaims old release worktrees too. A missing
    # previous tree made every file an unchanged entry carrying its full
    # after_text, and the reviewer request for 15a8b159 grew to 2,159,780 bytes
    # (844,328 with the real before bytes) past the 1,750,000 budget. Rebuild it
    # from Git so the diff carries the before bytes.
    old=Path(home)/"releases"/record["previous"]
    if not old.is_dir():
        old=_rematerialize(Path(home),record["previous"])
    patch=dict(runtime=str(old),sha=record["sha"],tree=str(source),phase="ordinary-delivered-awaiting-review",test=record["check"],files={})
    log=Path(home)/"work/reviews"/f"{record['sha']}.test.txt"; log.parent.mkdir(parents=True,exist_ok=True)
    log.write_text(record["check"]["output"]); patch["test"]=dict(record["check"],log=str(log))
    for name in record["paths"]:
        before=wall_patch.snapshot(old/name); after=wall_patch.snapshot(source/name)
        patch["files"][name]=dict(before=before,runtime_before=before,after=after)
    # A changed page that describes a source file it does not change would
    # otherwise reach the reviewer without the code it documents. Hand those
    # files over as unchanged entries (an empty diff still carries full
    # after_text), so the documented rules can be traced to their source.
    patch["described_paths"] = _described_paths(source, record["paths"], patch["files"])
    for name in patch["described_paths"]:
        same=wall_patch.snapshot(source/name)
        patch["files"][name]=dict(before=same,runtime_before=same,after=same)
    # Reviewer understanding depends on the author's stated intent (Bacchelli
    # §VI.B: rationale determines what a reviewer can judge). The generic
    # "probe succeeded" line cannot explain a design choice in the diff, and a
    # reviewer measured on ac94997b could not confirm the intent behind a
    # pre-existing comment. Supply the release window's own commit messages.
    intent=_release_intent(record["source"],record["previous"],record["sha"],record["paths"],_review_repository(home))
    patch["rationale"]=("Asynchronous ordinary scoped release review. Tests passed and actual caller probe succeeded. Review for concrete source defects; recovery configuration and probe evidence are retained."
        + (f"\n\nAuthor intent — the commits in this release:\n{intent}" if intent else ""))
    patch["review_kind"]="ordinary-post-delivery"
    # The review question asks about the release's recovery path, so supply the
    # retained evidence it names rather than only asserting it is retained: the
    # previous release, the observation argv actually run, the automatic rollback
    # flag and the explicit revert command that restores config, re-points the pin
    # and re-runs the probe.
    patch["recovery"]=dict(
        previous=record["previous"],
        rollback_available=record.get("rollback_available"),
        observation_argv=record.get("observe_argv"),
        observation_code=(record.get("observe") or {}).get("code"),
        # The reviewer asked whether the observed consumer state was checked;
        # the output the probe printed is that evidence. Bounded so a noisy probe
        # cannot blow the reviewer request budget.
        observation_output=str(((record.get("observe") or {}).get("output") or ""))[-20000:],
        revert_argv=[sys.executable,"-m","mishe_tauftauf","--home",str(home),"release","revert","--id",identity],
    )
    try:
        result = dict(review=wall_patch.review(Path(home),patch))
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        result = dict(review_error=str(exc))
    # Persist before trying the shared lock. Never lose a completed model call
    # because a delivery is running, and never write a stale delivery transition.
    write_json(queued, dict(id=identity, result=result, merged=False))
    # merge_review records the error and its retry state; when a delivery or
    # activation holds the lock exclusively it defers both, and the work-watch
    # poll's later merge does the same.
    merge_review(home, queued)
    current = read_json(path)
    return dict(phase="reviewed" if current.get("review_pending") is False else "review-pending", id=identity)


REVIEW_MERGE_RETRY_S = 30
"""Per-result fallback lock wait when merge_review is called directly."""

REVIEW_MERGE_BUDGET_S = 20
"""Total lock-wait time one work poll spends across all review merges.

The work-watch producer gives `work poll` 60s (duties.json timeout 60). A
per-result 30s retry times out the whole poll once a few results are pending
behind an exclusive delivery or activation hold, flapping
failed-mishe-producer-work-watch-service RED. Bound the batch instead: a busy
merge still retries within it, and pending results are retried on the next poll.
"""


def merged_review_state(review):
    """``clear``, ``action-needed`` or ``inconclusive`` for one merged review result.

    The reviewer protocol answers each question ``clear`` (no concrete defect),
    ``suspicious`` (a concrete defect) or ``unknown`` (essential evidence was
    missing), and ``wall_patch.review`` collapses that to one boolean. Treating
    every non-clear answer as ``action-needed`` therefore asked owners for a
    fix or a revert when the reviewer had alleged nothing — three times by
    2026-11-18 (``4290a757``, ``2e2d080d``, ``e232e4f0``), each answered by
    reading the record and finding no defect to repair. An inconclusive review
    is missing evidence, which stays visible as its own state; only a
    ``suspicious`` row raises the fix/revert obligation.
    """
    rows = (review.get("response") or {}).get("results") or []
    if review.get("clear"):
        return "clear"
    if any(isinstance(row, dict) and row.get("verdict") == "suspicious" for row in rows):
        return "action-needed"
    return "inconclusive"


_VERDICT_RANK = {"inconclusive": 0, "clear": 1, "action-needed": 2}
"""How much a review verdict settles: a re-run may only move a record up.

An inconclusive answer is missing evidence, a clear one is a checked answer and
a finding names a concrete defect. A re-run that ranks lower (a clear review
re-run into ``unknown``, or a finding re-run into a clear) is a worse answer to
the same question, so the record keeps the better one.
"""


def merge_review(home, queued, *, sleep=time.sleep, clock=time.monotonic,
                 retry_s=REVIEW_MERGE_RETRY_S, deadline=None):
    outcome = read_json(queued)
    if not outcome or outcome.get("merged"):
        return
    if deadline is None:
        deadline = clock() + retry_s
    try:
        while True:
            try:
                stop_retry = None
                with review_records_lock(home), delivery_lock(home, shared=True):
                    path = record_path(home, outcome["id"])
                    current = read_json(path)
                    if not current:
                        raise ValueError("review target record disappeared")
                    result = outcome["result"]
                    # An inconclusive review (the reviewer lacked evidence) is the one
                    # merged state a re-run may improve: a later verdict is adopted only
                    # when it ranks no lower (see _VERDICT_RANK), so a re-run that is
                    # still inconclusive or worse cannot erase a clear or a finding.
                    if ("review" in result and (current.get("review_pending") is not False
                                               or (current.get("review_state") == "inconclusive"
                                                   and _VERDICT_RANK[merged_review_state(result["review"])]
                                                   > _VERDICT_RANK["inconclusive"]))):
                        current.update(result, review_pending=False)
                        # A verdict answers the question the earlier error failed to:
                        # keeping the old text made a reviewed release read as failed,
                        # and the oversize/payment classifiers act on it (2026-12-19).
                        current.pop("review_error", None)
                        # The error's retry rung is moot once a verdict merged; left
                        # armed, its timer fired a unit whose review() returned early
                        # (2026-12-23: 434 reviewed records kept a past retry_due and
                        # read as still scheduled). Clear it and stop the live timer.
                        if "review_retry_due" in current or "review_retry_state" in current:
                            stop_retry = dict(sha=current.get("sha"))
                            current.pop("review_retry_due", None)
                            current.pop("review_retry_state", None)
                        current["reviewed_at"] = time.time()
                        review_state = merged_review_state(result["review"])
                        current["review_state"] = review_state
                        if review_state == "action-needed" and current["phase"] == "delivered":
                            # Telling the owner must not be able to lose the finding: a broken
                            # intentions directory or an unavailable chat tape raised here, before
                            # the record write below, so the verdict stayed unwritten with
                            # review_pending true and every later poll re-raised (2026-11-18).
                            try:
                                from . import intentions
                                from .failure import default_notify
                                intentions.add(home, current["owner"], "review-" + current["sha"][:12],
                                               note="Decide a concrete fix or revert for independent release finding", due=time.time()+21600)
                                default_notify(home, current["owner"], f"Release {outcome['id']}: review finding; decide fix/revert within six hours. Evidence: {path}")
                            except (OSError, RuntimeError, ValueError) as exc:
                                current["review_notice_error"] = str(exc)
                        if isinstance(current.get("review_rerun"), dict):
                            _record_inconclusive_rerun_outcome(home, outcome["id"], review_state)
                            current.pop("review_rerun", None)
                    elif "review_error" in result:
                        current["review_error"] = result["review_error"]
                        if isinstance(current.get("review_rerun"), dict):
                            # The re-run answered with an error, not a verdict:
                            # count it as an unknown answer so a refusing
                            # provider pauses the scan instead of being paid for
                            # once per record and poll (2026-12-12: nine armed
                            # re-runs all hit the spent weekly quota and left the
                            # ledger empty, so no pause ever engaged). The claim
                            # is released; the retry ladder owns the next
                            # attempt and the scan skips a record whose retry
                            # unit is live, so no review is duplicated.
                            current.pop("review_rerun", None)
                            _record_inconclusive_rerun_outcome(
                                home, outcome["id"], "inconclusive", error=result["review_error"])
                        schedule_review_retry_if_needed(home, current)
                    elif "review" in result and isinstance(current.get("review_rerun"), dict):
                        # A scheduled inconclusive re-run that did not improve
                        # the verdict: consume the claim (the scan arms the
                        # next bounded attempt, if any) and count the answer.
                        current.pop("review_rerun", None)
                        _record_inconclusive_rerun_outcome(
                            home, outcome["id"], merged_review_state(result["review"]))
                    write_json(path, current)
                    shared_path = review_queue_path(home, current)
                    shared = read_json(shared_path)
                    if shared is not None:
                        shared.update(result=result, state="reviewed" if "review" in result else "unavailable")
                        write_json(shared_path, shared)
                        for identity in shared.get("release_ids", [shared["release_id"]]):
                            target = shared_path.parent/f"{identity}.result.json"
                            if identity != outcome["id"] and not target.exists():
                                write_json(target, dict(id=identity, result=result, merged=False))
                    write_json(queued, dict(outcome, merged=True))
                if stop_retry is not None:
                    _stop_review_retry_timers(home, stop_retry)
                return
            except DeliveryBusy:
                remaining = deadline - clock()
                if remaining <= 0:
                    raise
                sleep(min(0.5, remaining))
    except ValueError as exc:
        # Busy dispatch is an expected pending result; malformed evidence stays
        # visible in the retained queue and the next poll retries the merge.
        write_json(queued, dict(outcome, merge_error=str(exc)))


def merge_reviews(home, **kwargs):
    clock = kwargs.pop("clock", time.monotonic)
    budget_s = kwargs.pop("budget_s", REVIEW_MERGE_BUDGET_S)
    deadline = clock() + budget_s
    for queued in sorted((Path(home)/"work/reviews").glob("*.result.json")):
        merge_review(home, queued, clock=clock, deadline=deadline, **kwargs)

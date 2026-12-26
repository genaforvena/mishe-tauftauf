"""The single scheduler: one timer armed to the earliest thing that is due.

Due things are intention ``due`` times and signal expiry (``seen + max_age``).
Whoever changes either calls ``arm``. When the timer fires, ``due`` expires
silent signals (an edge subscribers are woken by) and arms the next one.
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
import time
import uuid
from datetime import datetime, timezone

from . import intentions, lock_text, signal_store, units
from .timestamp_text import decode_listed_timer_instants

# Only a home-less arm has no site to name: its base stays in the main namespace so the
# pending glob cannot match - and stop - another plant's tagged timer.
UNTAGGED_BASE = "mishe-next-due-local"
# A wedged holder used to block every arming producer until systemd's 60 s start timeout killed it
# (2026-11-30 13:07Z: vpn, wifi, probe-shape, device-reach and singbox-stream all Result=timeout
# after their probes had finished GREEN). Wait long enough for a normal replacement, then fail with
# a diagnostic; a dead holder must not look like a slow network or a hung producer.
# 2026-12-26 02:24Z/04:23Z: a burst of producer arms queued while the user manager ran
# systemctl stop/start in ~6-13 s each. At 02:24Z one holder stayed inside the arm for ~35 s
# (total 71.9s) and four waiters failed at the old 3 s retry bound; at 04:23Z waiters queued
# ~34 s from process start to the timer appearing and six producers failed RED. A 60 s first
# wait covers the observed manager stalls, then one 20 s retry for a peer finishing just after.
LOCK_WAIT_SECONDS = 60.0
LOCK_POLL_SECONDS = 0.05
# A peer that acquired the lock just before this waiter's deadline has not created its timer yet
# when the timeout's recheck runs (2026-12-25 18:25:56Z: the arm held the lock ~1 s and the producer
# gave up 1 s after it acquired it). One retry lets the finishing arm's timer appear; a lock still
# held after the grace fails visibly as before. Capped by LOCK_WAIT_SECONDS so a narrowed wait in
# tests or another caller stays proportionally fast.
LOCK_RETRY_SECONDS = 20.0


def timer_base(home: str | Path | None) -> str:
    """Unit base shared by the scheduler and the detector for the resolved site home.

    The base is named with the SITE's unit prefix (``mishe`` here, ``tgft`` at
    finest-tunes), never a module constant: a plant's scheduler units are its own, and a
    constant base kept tgft arming ``mishe-next-due-*`` in our slice even after the
    prefix was resolved elsewhere (doctor, 2026-12-12). An unreadable prefix keeps the
    main plant's name.
    """
    if home is None:
        return UNTAGGED_BASE
    from .plant_lock import prefix_for
    prefix = prefix_for(Path(home)) or "mishe"
    tag = hashlib.sha256(str(Path(home).resolve()).encode()).hexdigest()[:8]
    return f"{prefix}-next-due-{tag}"


def _command_home(command: list[str]) -> str | None:
    try:
        return command[command.index("--home") + 1]
    except (ValueError, IndexError):
        return None


# An already-overdue target (after an outage, or while wakes are blocked) is retried on a backoff. Re-arming it
# for now+1 s made the due handler fire every second and ask for a wake each time; the host start limit
# (3 per 300 s) then refused them, left the wake units failed and the owed minds unwakeable.
OVERDUE_RETRY_SECONDS = 120.0


def target(home) -> float | None:
    times = [t for t in (intentions.next_due(home), signal_store.next_expiry(home)) if t is not None]
    return min(times) if times else None


def _pending_timers(base: str) -> list[str]:
    """Names of this plant's earlier next-due timers (stopping a timer leaves a running service alone).

    Includes the legacy ``mishe-``-prefixed base for the same home tag when this plant's prefix
    differs: timers armed by a pin that predates per-plant naming would otherwise keep firing
    (and re-arming) old code under the main plant's namespace beside this plant's own timer
    (tgft 2026-12-12: a ``mishe-next-due-<tgft-tag>-*`` timer pending on the old pin failed the
    tgft promotion's future-consumer check and outlived every tgft-prefix re-arm).
    """
    bases = {base}
    legacy = units.legacy_next_due_base(base)
    if legacy:
        bases.add(legacy)
    names = set()
    for b in bases:
        names.update(units.user_timer_names(f"{b}-*.timer"))
        names.add(f"{b}.timer")
    return sorted(names)


@contextmanager
def replacement_lock(lock: Path | None, *, timeout: float | None = None):
    """Serialise the stop-then-start replacement across processes, with a bounded wait.

    Without it two arms interleave: A starts its fresh transient timer (the start job is
    pending, so ``systemctl list-units --type=timer --all`` already shows it) and B's
    ``systemctl stop`` cancels A's pending start job, so A's ``systemd-run`` returns rc=1
    and the producer that armed fails (2026-11-11 00:52:46Z delivery-requests, 01:50:07Z
    household-daylight). ``None`` keeps callers that never touch systemd lock-free.

    A holder that never returns used to block every arming producer until systemd killed it
    (2026-11-30 13:07Z). After ``timeout`` seconds the wait raises TimeoutError with the lock
    path: the producer fails visibly instead of looking hung, and the detector reports
    UNKNOWN because it takes the same lock. ``timeout=None`` reads LOCK_WAIT_SECONDS at call
    time so the live wait can be narrowed in tests.
    """
    if lock is None:
        yield
        return
    wait = LOCK_WAIT_SECONDS if timeout is None else timeout
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as handle:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    holder = _lock_holder_record(lock)
                    raise TimeoutError(f"next-due lock {lock} held after {wait:.1f}s; arming skipped"
                                       + (f" (holder {holder})" if holder else ""))
                time.sleep(LOCK_POLL_SECONDS)
        # Name the holder for the next waiter: a timeout then says who held the lock, not just that it did.
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid={os.getpid()} since={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} "
                     f"argv={' '.join(sys.argv)[:200]}\n")
        handle.flush()
        yield


def _lock_holder_record(lock: Path) -> str:
    """The holder line the current lock owner wrote, or '' when unreadable (diagnostic only)."""
    try:
        return lock_text.holder_line(lock.read_text(errors="replace"))
    except OSError:
        return ""


def _pending_next_instant(base: str, pending: list[str] | None = None) -> float | None:
    """The instant the earliest of this plant's pending next-due timers fires, or None.

    Read from each timer's ``NextElapseUSecRealtime`` in one batched show over the timers
    already listed, instead of a separate ``list-timers`` round-trip: under host load each
    systemctl call cost 0.2-1.3 s and the arm check runs twice per arm (2026-12-15). An
    unparseable or empty value is skipped, so the caller falls back to replacing the timer.
    """
    names = pending if pending is not None else _pending_timers(base)
    if not names:
        return None
    blocks = units._show_properties(names, "Id,NextElapseUSecRealtime")
    instants = [nxt.timestamp() for nxt in decode_listed_timer_instants(
        [b.get("NextElapseUSecRealtime", "") for b in blocks.values()])]
    return min(instants) if instants else None


def _source_root() -> str:
    return str(Path(__file__).resolve().parent.parent)


def _armed_by_this_release(timers: list[str], root: str) -> bool:
    """True when every pending next-due timer's service runs ``root``.

    A timer keeps the PYTHONPATH of the release that armed it until it fires, so after a pin move
    an old-release timer would run old code. A retry in the window is only kept when it is ours.
    """
    return units.timers_run_release(timers, root)

def _already_armed(base: str, pending: list[str], when: float | None, root: str) -> bool:
    """True when a pending timer of this plant already fires no later than ``when``.

    The no-op decision of :func:`systemd_scheduler`, also its answer after a lock timeout: a peer's
    arm is as good as this one, so a waiter that lost the lock changed nothing if this holds.
    ``pending`` is the caller's listing so the decision costs no extra systemctl query.
    """
    if when is None or not pending:
        return False
    earliest = _pending_next_instant(base, pending)
    return earliest is not None and earliest <= when + 1.0 and _armed_by_this_release(pending, root)


def pin_source(home) -> str:
    """The source a new timer must run: the pin's, never the calling release's.

    A due handler re-arms at exit with the release it is running, so a handler that outlived an
    activation was the last writer and left a timer naming the replaced release (2026-11-18 08:06Z
    rollout of f8004457: "active or queued consumer has wrong pin: mishe-next-due-..."). Draining
    cannot cover a handler systemd starts from a stopped timer after the cutoff, so naming the pin
    here makes every writer - old handler, new handler, producer - agree and ordering stops deciding.
    """
    candidate = Path(home) / "runtime" / "current" / "src"
    try:
        if (candidate / "mishe_tauftauf").is_dir():
            return str(candidate.resolve())
    except OSError:  # a pointer mid-replacement is not a release to arm
        pass
    return _source_root()


def _arm_target(epoch: float | None, now: float) -> float | None:
    """The instant an arm of ``epoch`` at ``now`` asks the timer to fire.

    A genuinely upcoming time keeps its precision (at least a second out); one that is already
    overdue backs off to ``now + OVERDUE_RETRY_SECONDS``.
    """
    if epoch is None:
        return None
    return max(epoch, now + 1) if epoch > now else now + OVERDUE_RETRY_SECONDS


def systemd_scheduler(epoch: float | None, *, command: list[str],
                      lock: Path | None = None, source=None) -> None:
    """Replace the transient next-due timer. ``None`` just removes it.

    ``source`` is the tree the timer's service must run; callers pass ``pin_source(home)`` so an arm
    from an old-release process still names the pin. It defaults to this process's release."""
    root = str(Path(source).resolve()) if source else _source_root()
    base = timer_base(_command_home(command))
    when = _arm_target(epoch, time.time())
    # A pending timer that already fires no later than the target stays. Every producer signal write
    # arms, and replacing the timer each time restarted it every few seconds with the same or a later
    # NEXT (measured 2026-11-18: unit name changed every 5 s sample, ~17 replacements/min), so the
    # journal and systemd only saw churn. Only a timer armed by this release is kept: an old-pin
    # timer must be replaced (c14bac1f move observe failure). The same rule keeps an overdue retry
    # inside the backoff window instead of pushing it out again (2026-11-14 churn).
    # This read-only decision runs before taking the lock: it is the common case in a burst of
    # concurrent signal writes, and four systemctl queries inside the critical section made the
    # waiters time out at LOCK_WAIT_SECONDS (17 "arming skipped" in 24 h on 2026-12-07). The lock
    # still serialises the mutations and the decision is rechecked under it.
    pending = _pending_timers(base)
    if _already_armed(base, pending, when, root):
        return
    for attempt in range(2):
        # The first attempt waits the normal lock bound. After a timeout whose recheck saw no
        # covering timer, one short retry lets an arm that just acquired the lock finish creating
        # its timer (2026-12-25 18:25Z; see LOCK_RETRY_SECONDS). A second timeout still fails.
        wait = None if attempt == 0 else min(LOCK_RETRY_SECONDS, LOCK_WAIT_SECONDS)
        try:
            with replacement_lock(lock, timeout=wait):
                # Recompute the target now that the lock is held: an overdue backoff target moves
                # with the clock, and a peer that armed while this arm waited set its timer from a
                # later `now`. Comparing that timer against this caller's stale entry `when` made
                # every queued arm look uncovered and replace the peer's timer, cascading
                # replacements for the whole wait (2026-12-24 08:47-08:48Z: 11 timers in 19 s, 3
                # producers timed out).
                when = _arm_target(epoch, time.time())
                pending = _pending_timers(base)
                # Rechecked under the lock: a peer may have armed while this arm waited.
                if _already_armed(base, pending, when, root):
                    return
                for timer in pending:
                    subprocess.run(["systemctl", "--user", "stop", timer],
                                   check=False, capture_output=True)
                if when is None:
                    return
                moment = datetime.fromtimestamp(when, timezone.utc)
                # A fresh name lets the due service re-arm while its own unit is still running.
                unit = f"{base}-{uuid.uuid4().hex[:12]}"
                # The due handler starts owed roles through wake.systemd_starter, which names the
                # unit from MISHE_SEED_HOME. Without it the transient unit inherited no site home
                # and resolved the main plant's prefix: gk/bssh/gbt/tgft due timers started
                # mishe-wake@ROLE for their own roles, recording pending replays for roles this
                # site never declares (2026-12-20 02:33-03:59Z wake-starvation RED). Export the
                # home the command itself names so the handler always addresses its own plant's units.
                command_home = _command_home(command)
                env_args = [f"--setenv=MISHE_SEED_HOME={command_home}"] if command_home else []
                # oneshot, not systemd-run's default simple: the consumer fence fails closed on
                # any active non-oneshot consumer, and a due handler caught mid-run rolled back
                # the 2026-11-16 04:36Z promotion ("unbounded pinned consumer: mishe-next-due-...").
                result = subprocess.run(["systemd-run", "--user", f"--unit={unit}",
                                         "--service-type=oneshot",
                                         "--slice=mishe-plants.slice",
                                         "--setenv=PYTHONPATH=" + root, *env_args,
                                         f"--on-calendar={moment:%Y-%m-%d %H:%M:%S} UTC",
                                         "--timer-property=AccuracySec=1s", "--collect", *command],
                                        capture_output=True)
                # The manager error text is the only way to diagnose a refused arm (DM 299366):
                # without it a failed arm looks like a generic producer failure.
                if result.returncode != 0:
                    raise RuntimeError(f"systemd-run rc={result.returncode} unit={unit}: {units.manager_error(result)}")
            return
        except TimeoutError:
            # 2026-12-12 18:44Z: two producers failed with "next-due lock held after 20.0s" while
            # ordinary arms (produce ci, signal run local-engine-probe/omp-db/view-window-coverage)
            # handed the lock to each other; no single holder was wedged. The signal was already
            # written, so only this re-arm failed. A peer's arm is as good as this one: when a
            # pending timer already fires no later than the target, the timeout changed nothing.
            # Otherwise it is a real failure and stays visible. Recompute `when` for the same
            # reason: the peer's overdue retry timer was armed from a later `now` than this
            # caller's entry `when`, so the stale comparison falsely reported it uncovered.
            if _already_armed(base, _pending_timers(base), _arm_target(epoch, time.time()), root):
                return
            if attempt:
                raise


def arm(home, *, scheduler) -> float | None:
    when = target(home)
    scheduler(when)
    return when


def due(home, *, now: float, scheduler, roles=(), starter=None) -> list[str]:
    """Timer handler: expire silent signals, wake an owed role, re-arm."""
    from . import work_state
    from pathlib import Path
    work_state.sweep(home, repo=Path(home).parent, now=now)
    changed = signal_store.expire(home, now=now)
    if starter is not None:
        from . import owed, wake
        for role in roles:
            if owed.check(home, role, now=now).reasons:
                # Start through the shared ledger, not the raw starter: this handler is the timer that
                # fires every OVERDUE_RETRY_SECONDS (120 s, under the 150 s spacing). A raw start here
                # bypassed the spacing and, when a role stays owed, restarted it faster than the spacing
                # so a path-triggered debounce waiting on the same spacing never won the slot and was
                # killed at its TimeoutStartSec (RED failed-mishe-wake-debounce-genome-service,
                # 2026-11-15 22:19Z). The role stays owed when the spacing forbids the start.
                if wake._ledger_start(home, role, starter) == "start":
                    break
    arm(home, scheduler=scheduler)
    return changed

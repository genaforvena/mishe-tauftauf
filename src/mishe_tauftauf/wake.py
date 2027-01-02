"""``mishe wake ROLE``: one short-lived, bounded turn for a persistent identity.

The deterministic owed check runs first, so a spurious trigger costs nothing.
Dispatch bookkeeping is the kept ``core`` supervisor: one dispatch at a time,
a durable record, an unknown effect never replayed. A wake that does not yield
leaves its dispatch open; the next wake of that role reconciles it first.
"""
from __future__ import annotations

import inspect
import math
import os
import shlex
import shutil
import sys
import time
import subprocess
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from . import arm, claude_error_text, delivery_requests, dossier, engine_boundary, engines, feed, hold_text, intentions, lock_text, owed, signal_store, units, wake_gate_log, wake_memory, work_receipts, yielding
from .roles import INTERACTIVE as INTERACTIVE_ROLES
from .router_text import retry_after_ms
from .engine_errors import (EngineAuthDead as EngineAuthDead, EngineExhausted as EngineExhausted,
                            EngineNotStarted as EngineNotStarted,
                            EngineRateLimited as EngineRateLimited,
                            EngineRejected as EngineRejected,
                            EngineTimeout as EngineTimeout,
                            EngineUnavailable as EngineUnavailable)
from .wall import addressed
from .core.dispatch_record import process_alive
from .core.interfaces import RECONCILED, STARTED, UNKNOWN, WorkerResult
from .core.registry import StaticRoleRegistry
from .core.state import DispatchRecord, DispatchStore
from .core.supervisor import DispatchBusy, Supervisor, SupervisorError, describe_exception
from .plant_lock import prefix_for
from .runtime_cli import default_home
from .state_files import read_json, write_json, write_text_atomic

DEFAULT_TIMEOUT = 1800.0
# Headroom kept under the unit's TimeoutStartSec for settlement, the guard stop and systemd
# teardown; waiting for a queue slot or a promotion hold must never spend it.
WAKE_TEARDOWN_MARGIN_S = 60.0
# A start that waited this long in the dispatch queue refreshes its wall clock before it
# evaluates owed work and builds the dossier; the clock read at request time otherwise
# misstates the wake start by the whole queue wait.
CLOCK_REFRESH_AFTER_S = 1.0
# Minimum gap between two starts of the same role from resume_owed. 150 s keeps two starts in any
# 300 s window, under the protected host StartLimitBurst of 3, with one start of headroom for path units.
START_SPACING_SECONDS = 150.0
# A pending replay is started oldest first (see resume_owed). A start requested while the
# site's hold or a delivery admission fences it is skipped by the wake unit's own
# ConditionPathExists without running anything, so no start is requested then (see
# _ledger_start): the role stays owed and the next arm after release starts it.
# Interactive roles (the room speaker) keep their own short spacing lane: the
# debounce window already coalesces a burst of calls, so a second call arrives
# with its own wake without waiting out the 150 s background spacing.
INTERACTIVE_START_SPACING_SECONDS = 5.0
# Host-pressure signals.  When any registered one is not a fresh GREEN reading, wake
# concurrency is capped to one and starts across roles are spaced by this gap, so a
# recovery does not start every owed role at once and starve the host guard's probe.
PRESSURE_SIGNALS = ("plant-cpu-throttle", "host-load-headroom")
PRESSURE_START_SPACING_SECONDS = 30.0
# After pressure clears, keep starts spaced and concurrency low for this long so a GREEN
# reading cannot release every owed wake together onto the still-warm slice (2026-12-17:
# 15:58Z GREEN released five starts at once and drove plant-cpu-throttle RED again at 16:03Z).
# The window is anchored to the latest of: the GREEN reading's own edge (when pressure cleared),
# the last start made under a non-GREEN reading, and the completion of a wake whose run overlapped
# pressure; it is not anchored to a start alone, because a wake can hold the single pressure slot
# past the window and release a queued burst, and a RED episode with no start would leave no
# marker at all. A start made *inside* recovery does not move the anchor: with continuous role
# starts spaced 30 s apart it would keep the window alive forever on a healthy host.
PRESSURE_RECOVERY_SECONDS = 180.0
PRESSURE_GATE_KEY = "_pressure_gate"
# Last start made while a pressure reading was itself non-GREEN. Used both to anchor the
# recovery window and to tell whether a completing wake overlapped real pressure.
PRESSURE_LAST_KEY = "_pressure_last"
# Last slot release that extended the recovery window for a wake that overlapped real pressure.
# Kept apart from PRESSURE_LAST_KEY: a completion time treated as a pressure-mode start let a
# wake started on a GREEN host extend recovery whenever it began before an earlier release and
# outlived the window, chaining pressure mode across healthy minutes (2026-12-20 10:54-11:08Z,
# 12:47-13:00Z: wake-pressure-stuck RED while both signals were GREEN).
PRESSURE_HOLD_KEY = "_pressure_hold_last"
# Bound on the debounce's spacing retry (see debounced_start). The unit's TimeoutStartSec is 600 s and
# the coalescing window is 120 s, so this leaves room for the window, the admission check and the
# start request while still ending the wait well inside the timeout.
DEBOUNCE_SPACING_WAIT_SECONDS = 300.0
# Interactive roles (speaker) debounce for only 5 s and start wakes 5 s apart, so a busy stream of room
# calls started the short-lived debounce unit 4+ times per 5 min and tripped the host's protected
# 3-per-5-min StartLimitBurst (2026-12-20 18:30, 18:51, 19:36 and 20:02Z start-limit-hit, RED
# failed-mishe-wake-debounce-speaker-service). The unit lingers this long after its debounce/arm work,
# absorbing path triggers while active (the live speaker wake session delivers new mail itself), so
# successive debounce starts are at least this far apart and stay inside the 3/300 s host budget.
INTERACTIVE_DEBOUNCE_LINGER_SECONDS = 160.0
START_LEDGER = "wake-start-ledger.json"
# Latest wake-start time per role that then skipped without running any work (a hold or
# delivery admission arrived while it waited). Start spacing must still see the start, so
# it lives beside the start ledger; overdue-intention reads it to refuse false service.
UNSERVED_LEDGER = "wake-skip-ledger.json"
# Skipped starts whose trigger must still be replayed after delivery admission clears, keyed by
# role with the skipped start timestamp. Deliberately separate from UNSERVED_LEDGER, whose flat
# role -> start mapping is read by checks/overdue-intention.py to refuse false service.
REPLAY_LEDGER = "wake-replay-ledger.json"
MODEL_WAIT_ID = "engine-wait"
MODEL_WAIT_DETAIL = "no routed model available"
HOLD_DEFERRED_DETAIL = "hold arrived after this start queued; slot handed back"
# Recheck after the normal per-role start spacing. A running candidate can free a slot sooner, but
# the next path/producer edge still performs the same read-only admission check.
MODEL_WAIT_SECONDS = START_SPACING_SECONDS
# Ceiling of a provider-stated quota reset, one day: the same bound the router trusts cooling to.
QUOTA_WAIT_MAX_SECONDS = 86400.0
QUOTA_WAIT_FALLBACK_SECONDS = 1800.0
# Bound on one start request, enforced by a `timeout -s KILL` wrapper. The wrapper is a separate process,
# so it can still end the client if the calling wake dies. This bounds the CLIENT only: a job that systemd
# already queued may be accepted after its client is killed (not established either way; see the wall).
START_REQUEST_TIMEOUT_SECONDS = 60.0
# Allowance for the wrapper's own launch latency after request_at is recorded (not measured; a guess).
START_LAUNCH_SLACK_SECONDS = 30.0
# The write-ahead record covers the bound, the launch slack and the spacing (see _start_once).
START_WRITE_AHEAD_SECONDS = START_REQUEST_TIMEOUT_SECONDS + START_LAUNCH_SLACK_SECONDS + START_SPACING_SECONDS


def start_spacing_seconds(role: str) -> float:
    """Minimum gap between two start requests of one role."""
    return INTERACTIVE_START_SPACING_SECONDS if role in INTERACTIVE_ROLES else START_SPACING_SECONDS


def start_write_ahead_seconds(role: str) -> float:
    """The write-ahead reservation kept when a start's outcome is not yet settled."""
    return START_REQUEST_TIMEOUT_SECONDS + START_LAUNCH_SLACK_SECONDS + start_spacing_seconds(role)
# Bound on one wait for the shared start ledger. The lock is held across a systemctl start request
# (up to START_REQUEST_TIMEOUT_SECONDS) and, from the standing-start path, an engine admission check,
# so a burst of producers queues behind it: 2026-12-08 03:36Z SIGTERMed ~20 units inside an unbounded
# flock wait. A caller that cannot take the lock in this time fails visibly; the role stays owed.
LEDGER_LOCK_WAIT_SECONDS = 30.0
# Name of the ripgrep config written for each wake engine. The site home holds transcripts, release
# snapshots and work trees (tens of GB, over a million files): one `rg <pattern> .mishe-tauftauf`
# walks all of it, because ripgrep searches an explicitly named directory even when it is hidden or
# ignored. That starved a wake engine into its hard timeout (wake-senses-1794824873283298988,
# 2026-11-16). The config is a deterministic guard that does not depend on a mind reading its
# dossier warning.
RIPGREP_CONFIG_NAME = "ripgreprc"
# Directory under the site home holding the per-wake GNU grep shim. GNU grep (and `rtk grep`,
# which spawns `grep` from PATH) ignores RIPGREP_CONFIG_PATH, so on 2026-12-22 01:37Z two wakes
# ran `rtk grep -rn ... .` from the checkout root and walked the 59k-file, 2.8 GiB site home,
# driving host-load-headroom RED. The shim prepends --exclude-dir=<site-home basename> and
# refuses a directory operand inside the site home (see _grep_guard).
GREP_GUARD_DIR_NAME = "grep-guard"
# Directory under the site home holding the per-wake ``systemctl`` shim. A wake is a
# process inside a systemd unit, so it can stop a peer's unit and kill a productive queued
# or running wake (2026-12-26 16:28:28Z: ``wake-health-1798301168827869864`` ran
# ``systemctl --user stop mishe-wake@steward.service`` to free a slot and killed a steward
# wake that was 3 s from yielding). The shim refuses stop/kill/restart of any wake unit
# (any ``*-wake@`` template, not a hardcoded ``mishe-``, so a sibling plant's wakes are
# guarded too) from inside a wake; status and show pass through.
SYSTEMCTL_GUARD_DIR_NAME = "systemctl-guard"


@dataclass
class WakeResult:
    outcome: str      # skipped completed reconciled unknown failed blocked busy held waiting
    detail: str = ""


def _arm_model_wait(home, role: str, *, now: float, due: float | None = None,
                    preserve_earlier: bool = True) -> None:
    """Keep one durable retry for owed work, without moving an earlier retry later."""
    due = now + MODEL_WAIT_SECONDS if due is None else due
    if preserve_earlier:
        for item in intentions.list_(home, role):
            if item.get("id") == MODEL_WAIT_ID and isinstance(item.get("due"), (int, float)):
                if item["due"] > now:
                    due = min(due, float(item["due"]))
    intentions.add(home, role, MODEL_WAIT_ID,
                   note="waiting for any routed model; owed work stays open", due=due)


def _arm_quota_wait(home, role: str, *, now: float, error: BaseException) -> None:
    """Wait for a provider's stated quota reset, bounded when the text is absent or extreme."""
    parsed = retry_after_ms(str(error))
    if parsed is not None:
        due = now + min(parsed / 1000.0, QUOTA_WAIT_MAX_SECONDS)
    else:
        reset = claude_error_text.reset_at({"result": str(error)}, now=now)
        due = now + QUOTA_WAIT_FALLBACK_SECONDS
        if reset is not None:
            due = min(reset, now + QUOTA_WAIT_MAX_SECONDS)
    _arm_model_wait(home, role, now=now, due=due, preserve_earlier=False)


def _arm_rate_wait(home, role: str, *, now: float, error: BaseException) -> None:
    """Hold a legacy (non-routed) engine for the provider's stated retry-after.

    A legacy site has no router state, so nothing else remembers a 429. Without this wait the
    timer re-spawns the same refused model every few minutes (finest-tunes trainer, 2026-12-24:
    starts at 23:15, 23:18 and 23:21 each failed with retry-after 2669-2332 s, all ending at 00:00:30Z).
    """
    parsed = retry_after_ms(str(error))
    if parsed is None:
        _arm_model_wait(home, role, now=now, preserve_earlier=False)
        return
    due = now + min(parsed / 1000.0, QUOTA_WAIT_MAX_SECONDS)
    _arm_model_wait(home, role, now=now, due=due, preserve_earlier=False)


def _defer_unavailable_engine(home, role: str, engine, *, now: float,
                              spontaneous_only: bool = False) -> WakeResult | None:
    """Return a waiting result when no routed candidate is admitted, else None.

    When every candidate is out only because of cooling that ends at a provider-stated
    reset (a quota window, not the short self-computed backoff), the wait is armed to that
    reset: the role is not started again every few minutes just to fail on a spent account.
    A legacy (non-routed) engine has no admission to consult, but an already-armed
    not-yet-due ``engine-wait`` (e.g. from a quota refusal) is honoured: returning
    ``waiting`` here keeps ``run_wake`` from deleting the intention and calling the
    spent engine on every trigger. The due intention is cleared by the caller as before.
    """
    if not getattr(engine, "routed", False):
        for item in intentions.list_(home, role):
            if item.get("id") == MODEL_WAIT_ID:
                due = item.get("due")
                if isinstance(due, (int, float)) and due > now:
                    return WakeResult("waiting", MODEL_WAIT_DETAIL)
                break
        return None
    decision = engine.admission(now=now, spontaneous_only=spontaneous_only)
    if decision["candidate"] is not None:
        return None
    reset = _cooling_reset(engine, now=now)
    if reset is not None:
        _arm_model_wait(home, role, now=now, due=reset, preserve_earlier=False)
    else:
        _arm_model_wait(home, role, now=now)
    return WakeResult("waiting", MODEL_WAIT_DETAIL)

def _cooling_reset(engine, *, now: float) -> float | None:
    """The provider-stated cooling reset to wait for, bounded, or None.

    Reads through the routed engine, which owns the routing state; wake
    stays import-free of the router (a module-level import would cycle,
    and a function-level one runs under the dispatch lock). Bounded by
    QUOTA_WAIT_MAX_SECONDS here, where the wait itself is armed.
    """
    reset = getattr(engine, "cooling_reset", None)
    if reset is None:
        return None
    try:
        latest = reset(now=now)
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(latest, (int, float)):
        return None
    return min(float(latest), now + QUOTA_WAIT_MAX_SECONDS)




def _model_wait_pending(home, roles) -> bool:
    return any(item.get("id") == MODEL_WAIT_ID
               for role in roles for item in intentions.list_(home, role))



def _key(role: str, now_ns: int) -> str:
    return f"wake-{role}-{now_ns}"



def _hold_blocks_role(home: Path, role: str) -> bool:
    """Whether the site's ``hold`` file stops ``role`` from starting.

    A promotion's activation hold stops every role, including the interactive
    room speaker. A speaker wake is a full mind turn that can run near the wake
    timeout (measured 2026-12-20: 28-33 min turns), so letting one start during
    the hold adds a new shared-lock holder while the promotion waits to drain
    and extends the fence and wake starvation by that turn. The hold's purpose
    is that no new holder appears; manual, boot and root-migration holds stop
    every role too.
    """
    hold = Path(home) / "hold"
    try:
        hold.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except OSError:
        return True                                  # unreadable hold fails closed
    return True


def _held(home: Path, role: str) -> bool:
    """Whether a hold or delivery admission blocks ``role`` at a wake boundary."""
    return _hold_blocks_role(home, role) or delivery_requests.admission_path(home).exists()


def _promotion_hold_pending(home: Path, *, wait_s) -> bool:
    """Whether a live promotion hold fences every role and is worth waiting out.

    A start re-reads the hold at every admission attempt, so leaving the queue
    when this is true keeps it from occupying a slot through the hold. Only a
    promotion hold with a live (or unnamed) writer counts: a manual or boot hold
    has no known end, and a dead writer's hold is the doctor's stale hold to clear.
    ``wait_s`` <= 0 keeps the old immediate skip.
    """
    if wait_s <= 0:
        return False
    try:
        text = (Path(home) / "hold").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return False
    if not hold_text.is_promotion_hold(text):
        return False
    pid = hold_text.owner_pid(text)
    return pid is None or process_alive(pid)


HOLD_WAIT_POLL_S = 1.0


def _wait_for_promotion_hold(home: Path, *, wait_s, sleep=None, clock=None) -> bool:
    """Wait out a live promotion activation hold at wake start instead of skipping.

    A promotion hold fences every new wake start while the promotion drains running
    wakes, up to the activation hold bound (measured p50 17 min, up to 35 min). A
    start that lands during the fence used to skip at once, record an unserved skip
    and a pending replay, and be started again by ``resume_owed``; that repeated a
    trigger the wake never evaluated and filled the skip ledger (2026-12-21: one
    13-min hold produced 10 skips and a wake-starvation RED). This keeps the start
    process waiting without any dispatch lock until the hold clears (or ``wait_s``
    runs out), then the caller re-checks admission and runs the same trigger.

    Only a promotion hold with a live (or unnamed) writer is waited out: a manual
    or boot hold has no known end, and a promotion hold whose writer is dead is the
    doctor's stale hold to clear, not something to wait on. Returns whether it slept.
    """
    if wait_s <= 0:
        return False
    sleep = time.sleep if sleep is None else sleep
    clock = time.monotonic if clock is None else clock
    path = Path(home) / "hold"
    deadline = clock() + wait_s
    waited = False
    while True:
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return waited
        except (OSError, UnicodeDecodeError):
            return waited
        if not hold_text.is_promotion_hold(text):
            return waited
        pid = hold_text.owner_pid(text)
        if pid is not None and not process_alive(pid):
            return waited
        remaining = deadline - clock()
        if remaining <= 0:
            return waited
        waited = True
        sleep(min(HOLD_WAIT_POLL_S, remaining))


def preview(home, role: str, *, engine, now: float, repo: Path | None = None) -> dict:
    """What the next wake of ``role`` would do, read without recording or starting anything.

    Answers the one question a person or a program asks after writing
    ``engines/ROLE.json``: which engine, model and argv would the next wake launch?
    It reads what ``run_wake`` reads before dispatch (hold, owed snapshot, engine
    selection) and never writes a ledger row, a dispatch record, an intention or a
    prompt. ``owed`` is empty when the wake would skip ("nothing owed"); ``engine``
    is the selection's own report, so a routed role shows the candidate chosen now
    and a legacy role shows its configured engine file.
    """
    home = Path(home)
    result: dict = {"role": role, "home": str(home), "owed": [], "held": None, "engine": None,
              "would": "skip", "detail": "nothing owed"}
    if _hold_blocks_role(home, role):
        result.update(held="hold file present", would="held", detail="the plant is held")
        return result
    snap = owed.check(home, role, now=now, prune=False)
    result["owed"] = list(snap.reasons)
    if not snap.reasons:
        return result
    try:
        # The same selection run_wake makes: a routed role's admission, or the legacy
        # engine file's own argv. spontaneous_only follows the snapshot so a
        # budget-free role is previewed against the roster it would actually get.
        report = (engine.preview(cwd=Path(repo) if repo else home, spontaneous_only=snap.spontaneous_only)
                  if getattr(engine, "routed", False) else engine.preview(cwd=Path(repo) if repo else home))
    except EngineUnavailable as exc:
        result.update(would="wait", detail=str(exc))
        return result
    result.update(would="run", detail=f"owed: {', '.join(snap.reasons)}", engine=report)
    return result


def wake_prefix(home=None) -> str:
    """The unit prefix of the site whose wake this is: its bound prefix, else the main plant's.

    ``plant_lock.prefix_for`` reads the site's ``plant.json`` (else the live registry);
    a site with no binding keeps the ``mishe`` default the generated units assume.
    """
    if home is None:
        home = default_home()
    return prefix_for(Path(home), Path.home() / ".config" / "systemd" / "user") or "mishe"


def systemd_starter(role: str, home=None) -> bool | None:
    """Ask systemd to start this site's wake unit; False when systemd refused (e.g. start-limit-hit).

    The unit is named with the SITE's prefix (``mishe-wake@`` here, ``tgft-wake@`` at
    finest-tunes): a constant ``mishe-`` name made a sibling fork of this runtime start
    OUR wakes (doctor, 2026-12-12). ``home`` is the site the caller resolved (its
    ``--home``); when omitted it falls back to $MISHE_SEED_HOME (or
    $MISHE_TAUFTAUF_HOME), which every plant's generated units export.

    A refused start is reported on stderr (the journal of the calling unit) instead of being discarded,
    so a debounce that could not start its wake is a visible failure, and the caller does not record it.
    """
    unit = f"{wake_prefix(home)}-wake@{role}.service"
    # The request runs under coreutils `timeout` in a process that is not this caller's child-wait, so the
    # client is ended at START_REQUEST_TIMEOUT_SECONDS if this caller dies. The Python timeout is a belt only.
    argv = ["timeout", "-s", "KILL", str(int(START_REQUEST_TIMEOUT_SECONDS)),
            "systemctl", "--user", "start", "--no-block", unit]
    try:
        result = subprocess.run(argv, check=False, capture_output=True, text=True,
                                timeout=START_REQUEST_TIMEOUT_SECONDS + 5)
    except subprocess.TimeoutExpired:
        # The outer timeout can end the client without its pipes closing (a descendant still
        # holds them), so subprocess.run raises instead of returning -9 or 124/137. The request
        # is unresolved, not refused, exactly as for the timeout return codes below.
        # On 2026-12-25 05:09Z this escaped through release_promotion_hold while a sibling
        # promotion was releasing its early hold, masking the promotion's own check-failed result.
        sys.stderr.write(f"wake start for {role} unresolved after {START_REQUEST_TIMEOUT_SECONDS:.0f} s; "
                         f"spacing kept\n")
        return None
    # `timeout -s KILL` also signals its own process group, so the caller observes -9 (a signal death),
    # not 124/137. Every signal death or timeout exit is unresolved, never refused.
    if result.returncode in (124, 137) or result.returncode < 0:
        # The request was ended at its bound (or by a signal): acceptance is unresolved, not refused. The
        # caller keeps the spacing record at the post-request clock (conservative); the role stays owed.
        sys.stderr.write(f"wake start for {role} unresolved after {START_REQUEST_TIMEOUT_SECONDS:.0f} s; "
                         f"spacing kept\n")
        return None
    if result.returncode != 0:
        sys.stderr.write(f"wake start refused for {role} (exit {result.returncode}): {result.stderr}\n")
        return False
    return True


def starter_for(home):
    """Starter bound to ``home`` so the unit prefix comes from the caller's site, not ambient env.

    Callers and tests may replace ``systemd_starter`` with a one-argument function; pass the
    home keyword only when the installed function accepts it.
    """
    def start(role: str):
        try:
            accepts_home = "home" in inspect.signature(systemd_starter).parameters
        except (TypeError, ValueError):
            accepts_home = False
        return systemd_starter(role, home=home) if accepts_home else systemd_starter(role)
    return start


def _start_outcome(starter, role: str) -> str:
    # systemd_starter: True accepted, False refused, None unresolved (timeout or signal death). An
    # unresolved request may still be accepted later, so it is never treated as a refusal or as an
    # acceptance at the post-request clock (field review of 9f1c9c1e: 1001 replaced the 1240 record).
    result = starter(role)
    if result is False:
        return "refused"
    if result is None:
        return "unresolved"
    return "accepted"


def default_mail_reader(home, role: str, after: int) -> list:
    entries = feed.Feed(Path(home)).role_entries(role)
    return [(e.sequence, e.body) for e in entries if e.sequence > after and addressed(e, role)]


def _read_mail(home, role: str, key: str, reader) -> list:
    after = owed.tape_cursor(home, role)
    if reader is not default_mail_reader:
        return reader(home, role, after)
    with wake_gate_log.observe_mail_read(home, role, key, fold=None, feed_source=feed.__file__):
        return reader(home, role, after)


def next_role(home, roles, *, now: float, exclude: str | None = None) -> str | None:
    """Reconcile open effects first; rotate owed work after the last settled role."""
    store = DispatchStore(Path(home) / "dispatch")
    for record in store.stale_open_records():       # a running role's open record is not stale
        if record.role != exclude:
            return record.role
    ordered = list(roles)
    if exclude in ordered:
        offset = ordered.index(exclude) + 1
        ordered = ordered[offset:] + ordered[:offset]
    for role in ordered:
        if role != exclude and owed.check(home, role, now=now).reasons:
            return role
    return None


def _lock_holder(lock) -> str:
    """The holder line the current lock owner wrote, or '' when unreadable (diagnostic only)."""
    try:
        position = lock.tell()
        lock.seek(0)
        text = lock.read()
        lock.seek(position)
    except (OSError, ValueError):
        return ""
    return lock_text.holder_line(text)


def _ledger_update(home, change=None, *, timeout: float | None = None, name: str = START_LEDGER) -> dict:
    """Read, optionally change, and write the shared start ledger under one lock.

    Path-triggered debounce units, resume_owed and run_wake all write it, so the read-modify-write
    is serialised with an exclusive flock on a sibling lock file (DM 300359: unlocked writers could
    drop each other's starts).

    The wait is bounded (LEDGER_LOCK_WAIT_SECONDS): many producers contend for the ledger in a
    burst, and a start request no longer runs inside it (see _settle_start). A caller that cannot
    take the lock in time raises TimeoutError instead of being SIGTERMed by its unit with no trace
    (2026-12-08 burst); the role stays owed.

    The holder writes ``pid/since/argv`` on acquisition, as ``arm.replacement_lock`` does for the
    next-due lock, so a timeout says WHO held the ledger and for how long, not just that it was
    held: on 2026-12-11 06:49-06:58Z and 09:02Z producer starts were killed at ``TimeoutStartSec``
    after ``start ledger lock ... held after 30.0s``, and there was no way to tell a long section
    from a stalled writeback. The record is diagnostic only; every waiter overwrites it.
    """
    import fcntl
    path = Path(home) / name
    wait = LEDGER_LOCK_WAIT_SECONDS if timeout is None else timeout
    with open(path.with_suffix(".lock"), "a+") as lock:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    holder = _lock_holder(lock)
                    raise TimeoutError(f"start ledger lock {lock} held after {wait:.1f}s"
                                       + (f" (holder {holder})" if holder else ""))
                time.sleep(0.05)
        try:
            lock.seek(0)
            lock.truncate()
            lock.write(f"pid={os.getpid()} since={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} "
                       f"argv={' '.join(sys.argv)[:200]}\n")
            lock.flush()
            ledger = read_json(path) or {}
            if change is not None:
                # Persist even when the change raises: a start accepted before the failure is real
                # evidence and must not be lost (review of 906a146e: a later exception dropped it).
                # Unsynced on purpose: the fsync can block for the whole root-filesystem stall while
                # every peer waits on this lock (2026-12-10 15:44-15:46Z, 21.6 s stalls, 54 timeouts).
                # The rename is atomic; only a power loss could drop the last record, and the ledger
                # is spacing state a later pass rewrites, not accepted evidence.
                try:
                    change(ledger)
                finally:
                    write_json(path, ledger, fsync=False)
            return ledger
        finally:
            # Clear the holder record before letting go: a free lock must not name a holder that
            # has exited. 2027-01-01: the ledger lock text still said "pid=2896899 since=10:35Z"
            # for hours after that process died, and a timeout would have blamed it.
            lock.seek(0)
            lock.truncate()
            lock.flush()
            fcntl.flock(lock, fcntl.LOCK_UN)


def record_wake_start(home, role: str, *, now: float) -> None:
    """Record that a wake for ``role`` has started, whatever triggered it.

    Path-triggered starts (the debounced units) never pass through ``resume_owed``, so without this
    record a resume could start a fourth unit inside the host's 300 s start limit (DM 300352).
    """
    def _record(ledger: dict) -> None:
        # Only forward: a delayed record carrying an older `now` must not move the clock back below a
        # start already accepted (review of e77d2c1a: 200 accepted, then 100 recorded, next start at 250).
        last = ledger.get(role)
        if last is None or float(last) < now:
            ledger[role] = now

    _ledger_update(home, _record)


def record_wake_unserved(home, role: str, *, now: float) -> None:
    """Record that a started wake for ``role`` skipped without running (hold/admission).

    ``now`` is the start timestamp written to START_LEDGER for this wake, so a reader can
    tell whether the latest recorded start actually served any owed intention. The same
    timestamp is stored as a pending replay: a skipped trigger whose role was waiting on
    an inbox/signal edge (so ``owed.check`` may later be empty) must not be dropped when
    admission clears.
    """
    def _pending(ledger: dict) -> None:
        last = ledger.get(role)
        if last is None or float(last) < now:
            ledger[role] = now

    # Record the replay first: if the second write times out, the trigger is still retained
    # and the next resume_owed retries it rather than losing the event.
    _ledger_update(home, _pending, name=REPLAY_LEDGER)

    def _record(ledger: dict) -> None:
        last = ledger.get(role)
        if last is None or float(last) < now:
            ledger[role] = now

    _ledger_update(home, _record, name=UNSERVED_LEDGER)


def _pending_replay_stamps(home) -> dict[str, float]:
    """Role -> skip stamp for pending replays; unreadable data yields none."""
    try:
        data = read_json(Path(home) / REPLAY_LEDGER)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    stamps: dict[str, float] = {}
    for role, stamp in data.items():
        if not isinstance(role, str) or isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            continue
        try:
            value = float(stamp)
        except (OverflowError, ValueError):
            continue
        if math.isfinite(value):
            stamps[role] = value
    return stamps


def pending_replays(home) -> set[str]:
    """Roles with a skipped start awaiting replay. Unreadable data yields no replays.

    A replay is not owed work; it only re-evaluates a trigger that admission already
    started. Failing closed here would turn a corrupt state file into restarts, so an
    unreadable ledger is ignored until the next skip rewrites it.
    """
    return set(_pending_replay_stamps(home))


def clear_wake_pending_replay(home, role: str, *, up_to: float | None = None) -> None:
    """Drop the pending replay for ``role`` once a wake has evaluated or begun work.

    ``up_to`` keeps a newer skip (a concurrent unit that started later and was refused by a
    new hold) pending: only a replay no newer than the wake that just ran is cleared.
    """
    try:
        data = read_json(Path(home) / REPLAY_LEDGER)
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(data, dict) or role not in data:
        return
    stamp = data.get(role)
    if up_to is not None and isinstance(stamp, (int, float)) and float(stamp) > up_to:
        return

    def _clear(ledger: dict) -> None:
        current = ledger.get(role)
        if current is None:
            return
        if up_to is not None and isinstance(current, (int, float)) and float(current) > up_to:
            return
        ledger.pop(role, None)

    _ledger_update(home, _clear, name=REPLAY_LEDGER)


# Delay before a follow-up trigger's debounce runs. The running wake unit exits within a moment of
# arming this timer; 2 s leaves the unit inactive so a fresh activation is not merged by systemd.
FOLLOWUP_DELAY_SECONDS = 2.0
# The follow-up runs the ordinary debounce path, whose bounded spacing retry can sleep up to 300 s.
FOLLOWUP_SERVICE_TIMEOUT_SECONDS = 600


def _new_trip_reasons(home, role: str, *, now: float) -> list[str]:
    """Trigger reasons (inbox or a subscribed signal) newly owed after this wake settled.

    A path trigger that lands while ``mishe-wake@ROLE`` is activating is merged by systemd into
    the running oneshot, so the debounce's ``systemctl start`` reports success and records a start
    but no second invocation ever runs after the first exits (speaker room calls at 14:22:50 and
    14:23:46 on 2026-12-20 waited for the running wake, with no new wake started by their
    debounce). ``yielding.settle`` advanced the cursor to the snapshot this wake read, so any
    inbox touch or subscribed-signal revision newer than that cursor arrived during the wake and
    still owes a wake. Intentions are excluded: a due or unconsumed intention has its own retry
    and must not arm again on every exit.
    """
    try:
        snap = owed.check(home, role, now=now, prune=False)
    except (OSError, ValueError, TypeError, KeyError):
        return []
    triggers = {"inbox"} | {f"signal:{name}" for name in snap.signal_revs}
    return [reason for reason in snap.reasons if reason in triggers]


def _arm_followup(home, role: str, *, clock=time.time, runner=None) -> str | None:
    """Arm one transient calendar timer that evaluates a follow-up wake after this unit exits.

    The timer runs ``wake-debounce ROLE --window 0`` rather than a raw systemctl start, so the
    ordinary start ledger, spacing and engine admission checks still apply. PYTHONPATH names the
    site's ``runtime/current/src`` link, not a resolved release: a timer that outlives an
    activation then imports the new pin and the promotion's future-consumer check sees it on the
    expected pin. Returns the unit base name, or None when systemd-run was not accepted (the
    caller has already reported the refuser's stderr).
    """
    run = subprocess.run if runner is None else runner
    at = int(clock() + FOLLOWUP_DELAY_SECONDS)
    when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(at))
    unit = f"{wake_prefix(home)}-wake-followup-{role}-{at}-{os.getpid()}"
    current = Path(home) / "runtime" / "current" / "src"
    pythonpath = str(current) if current.is_dir() else arm.pin_source(home)
    argv = ["systemd-run", "--user", "--collect", f"--unit={unit}",
            f"--on-calendar={when}", "--service-type=oneshot",
            "--slice=mishe-plants.slice", "--timer-property=AccuracySec=1s",
            f"--property=TimeoutStartSec={FOLLOWUP_SERVICE_TIMEOUT_SECONDS}",
            "--setenv=PYTHONPATH=" + pythonpath,
            "--setenv=MISHE_SEED_HOME=" + str(home),
            sys.executable, "-m", "mishe_tauftauf", "--home", str(home),
            "wake-debounce", role, "--window", "0"]
    result = run(argv, capture_output=True, text=True, timeout=15)
    if result.returncode != 0:
        detail = (result.stderr or "")[:300]
        raise RuntimeError(f"systemd-run rc={result.returncode} unit={unit}: {detail}")
    return unit


def _pressure_reading(home, now: float) -> tuple[bool, float | None]:
    """``(under_pressure, green_turn)`` from the registered host-pressure signals.

    Missing/unregistered signals do not gate (plants that publish none keep their
    configured concurrency); a registered reading that is missing, stale, UNKNOWN,
    RED or any value other than GREEN fails closed as pressure. When every registered
    signal is GREEN, ``green_turn`` is the newest stored edge time at which one of them
    turned GREEN: the moment pressure actually cleared, which stays available even when
    no wake start happened during the RED episode.
    """
    green_turn = None
    try:
        registry = signal_store.registry(home)
        for name in PRESSURE_SIGNALS:
            if name not in registry:
                continue
            reading = signal_store.read(home, name, now=now)
            if reading.state != "OK" or reading.value != "GREEN":
                return True, None
            # signal_store.read reports the .seen freshness stamp as observed_at for an OK
            # reading, and observe() touches .seen on every successful sample. Using that as
            # the turn would restart the recovery window on each GREEN refresh and hold
            # pressure mode forever. The stored reading is rewritten only on an edge, so its
            # observed_at is the moment the signal turned GREEN.
            recorded = signal_store.recorded(home, name)
            if not isinstance(recorded, dict) or recorded.get("state") != "OK" \
                    or recorded.get("value") != "GREEN":
                return True, None
            observed = recorded.get("observed_at")
            if not isinstance(observed, (int, float)) or isinstance(observed, bool):
                return True, None
            green_turn = observed if green_turn is None else max(green_turn, observed)
    except (OSError, ValueError, KeyError, TypeError):
        return True, None
    return False, green_turn


def _load_pressure(home, now: float) -> bool:
    """Whether a registered host-pressure signal says the host is under pressure."""
    return _pressure_reading(home, now)[0]


def _recent_clear(green_turn: float | None, now: float) -> bool:
    return (green_turn is not None
            and now - float(green_turn) < PRESSURE_RECOVERY_SECONDS)


def _pressure_marker(ledger: dict) -> float | None:
    """Newest recovery anchor in the start ledger: a non-GREEN start or a hold extension."""
    times = [float(ledger[key]) for key in (PRESSURE_LAST_KEY, PRESSURE_HOLD_KEY)
             if isinstance(ledger.get(key), (int, float))
             and not isinstance(ledger.get(key), bool)]
    return max(times) if times else None


def _pressure_in_effect(home, now: float) -> bool:
    """Whether starts still need pressure spacing and the low concurrency cap.

    Includes the recovery window after a pressure reading clears: measured from the GREEN
    reading's own edge, the last start made while the reading was itself non-GREEN, or a
    completing wake's slot release (see _finish_pressure_hold). A missing marker means no
    recorded pressure; an unreadable or malformed ledger fails closed as pressure.
    """
    pressure, green_turn = _pressure_reading(home, now)
    if pressure:
        return True
    try:
        ledger = read_json(Path(home) / START_LEDGER)
    except (OSError, ValueError, TypeError):
        return True
    if ledger is None:
        return _recent_clear(green_turn, now)
    if not isinstance(ledger, dict):
        return True
    if _recent_clear(green_turn, now):
        return True
    last = _pressure_marker(ledger)
    return last is not None and now - last < PRESSURE_RECOVERY_SECONDS


def _finish_pressure_hold(home, *, started: float, finished: float,
                          under_pressure: bool) -> bool:
    """Mark the recovery window from ``finished`` when this wake's run overlapped pressure.

    Called after the wake released its dispatch slot. A wake admitted under pressure
    (``started`` is the slot-admission time, not the unit process entry) can hold
    the single pressure-mode slot past the 180 s window; anchoring only to its admission lets the
    queued roles burst as soon as the slot frees. Only a release with the recovery window
    already lapsed is extended: starts inside recovery do not refresh it (so a steady
    stream of role starts cannot pin pressure mode on a healthy host), and extending on
    every short wake (including skipped ones) would hold pressure mode forever. Overlap
    is true when the reading was itself non-GREEN at admission (``under_pressure``, not merely
    recovery-in-effect) or a pressure-mode start was recorded during the run.
    A unit that entered while pressure was non-GREEN but waited for its slot until the
    host was GREEN is admitted on a healthy host and must not extend recovery. A wake that
    merely ran across the pressure episode was not admitted under the pressure cap; its
    release must not reopen a new recovery window 10 minutes after the host cleared
    (measured 2026-12-20: field-review, started 23:59, released 00:17:50, extended the
    00:08:19 GREEN edge to 00:20:50 and made the 00:19-00:20 hold-release starts cap to
    slot 0 while pub ran, 6 min before four started together). Errors here never fail
    the wake's exit.
    """
    try:
        pressure, green_turn = _pressure_reading(home, finished)
        if pressure or _recent_clear(green_turn, finished):
            return False
        ledger = read_json(Path(home) / START_LEDGER)
        if not isinstance(ledger, dict):
            return False
        last_marker = _pressure_marker(ledger)
        if last_marker is not None and finished - last_marker < PRESSURE_RECOVERY_SECONDS:
            return False
        # Overlap means this wake was admitted while the reading was non-GREEN or a
        # pressure-mode start was recorded during its run. A previous wake's completion
        # marker (PRESSURE_HOLD_KEY) is not a pressure-mode start and must not let a wake
        # that started on a GREEN host extend the window again.
        last_start = ledger.get(PRESSURE_LAST_KEY)
        overlap = under_pressure or (
            isinstance(last_start, (int, float)) and not isinstance(last_start, bool)
            and float(last_start) >= started)
        if not overlap:
            return False

        def _mark(ledger: dict) -> None:
            previous = _pressure_marker(ledger)
            if previous is None or previous <= finished:
                ledger[PRESSURE_HOLD_KEY] = finished

        _ledger_update(home, _mark)
        return True
    except (OSError, ValueError, TypeError, TimeoutError):
        return False


def _start_once(home, ledger: dict, role: str, starter, clock) -> tuple[str, float | None]:
    """Check the spacing and reserve the start under the held ledger lock.

    Returns ("start", write_ahead) to request the start after the lock is released, ("wait", seconds_left)
    or nothing. The record is written AHEAD of the request, so a process that dies inside the starter
    (review of e77d2c1a: os._exit in the second starter) still leaves a spacing record. That
    write-ahead value is request_at + START_WRITE_AHEAD_SECONDS (request + 60 s bound + 150 s
    spacing). The request is killed by its detached `timeout` wrapper no later than request_at + 60,
    so any acceptance happens at or before request_at + 60 even if the caller dies; the next request
    therefore waits to at least acceptance + 150 (review of 5716e061: a record of request_at + 150 let
    a delayed acceptance at +290 be followed by a request at +300, 10 s after it).
    """
    last = ledger.get(role)
    request_at = clock()
    spacing = start_spacing_seconds(role)
    if spacing and last is not None and request_at - float(last) < spacing:
        return "wait", spacing - (request_at - float(last))
    pressure, green_turn = _pressure_reading(home, request_at)
    if pressure:
        ledger[PRESSURE_LAST_KEY] = request_at
    else:
        last_pressure = _pressure_marker(ledger)
        recent_clear = _recent_clear(green_turn, request_at)
        if recent_clear or (
                last_pressure is not None
                and request_at - last_pressure < PRESSURE_RECOVERY_SECONDS):
            pressure = True
    if pressure and role not in INTERACTIVE_ROLES:
        gate = ledger.get(PRESSURE_GATE_KEY)
        if isinstance(gate, (int, float)) and not isinstance(gate, bool) and request_at < float(gate):
            return "wait", float(gate) - request_at
        # A start inside the recovery window does NOT refresh PRESSURE_LAST_KEY: that marker
        # is the last start made while the reading was itself non-GREEN. Refreshing it here
        # meant any steady stream of role starts spaced 30 s apart kept the 180 s window
        # alive forever, pinning the single-slot cap on a healthy host (observed 2026-12-17
        # 19:55Z: _pressure_last moved every 30 s while both pressure signals were GREEN).
    ledger[role] = request_at + start_write_ahead_seconds(role)
    if pressure:
        ledger[PRESSURE_GATE_KEY] = request_at + PRESSURE_START_SPACING_SECONDS
    write_json(Path(home) / START_LEDGER, ledger, fsync=False)  # see _ledger_update
    return "start", ledger[role]


def _settle_start(home, role: str, starter, clock, *, request_at: float, last,
                  lock_timeout: float | None = None) -> tuple[str, float | None]:
    """Request the start with the ledger lock RELEASED, then settle the record under one short update.

    2026-12-08 03:36Z: ~20 producer units were SIGTERMed while queued behind one caller's systemctl
    request (and, from the standing-start path, a full engine admission check) inside the shared
    ledger lock. The write-ahead record persisted before the release is what a peer spaces against,
    so the request needs no lock. After acceptance the record moves to the post-acceptance time,
    which is exact; a refusal restores the previous record, so a refused start is not recorded.

    A settle that cannot take the ledger in time is reported, not raised: the request already went
    out, so its caller must not fail the unit as if nothing started. The write-ahead record stays
    (the next start spaces against it), and the outcome is still "start".
    """
    outcome = _start_outcome(starter, role)
    ahead = start_write_ahead_seconds(role)
    if outcome == "unresolved":
        # Keep the forward write-ahead record: a late acceptance must still be inside the spacing.
        return "start", request_at + ahead
    if outcome == "accepted":
        recorded = max(clock(), request_at)

        def _accept(current: dict) -> None:
            # Our own write-ahead value (request_at + ahead) is settled to the exact time; a record a
            # peer wrote meanwhile (later than it) is kept, never moved back.
            mine = request_at + ahead
            current[role] = recorded if float(current.get(role) or 0) <= mine else max(
                recorded, float(current[role]))
        try:
            _ledger_update(home, _accept, timeout=lock_timeout)
        except TimeoutError as exc:
            # 2026-12-12 17:43-17:45Z: 18 producer units died with status=2 after
            # "start ledger lock ... held after 30.0s", each already having asked systemd to start
            # its wake. The start is real; only its exact record is late. Leave the write-ahead.
            print(f"mishe: ledger settle after start of {role} skipped: {exc}", file=sys.stderr)
        return "start", recorded

    def _restore(current: dict) -> None:
        mine = request_at + ahead
        # Forward only: a peer may have reserved this role while the request ran, and that reservation
        # must not be moved back. Only this caller's own write-ahead value is undone.
        if float(current.get(role) or 0) <= mine:
            if last is None:
                current.pop(role, None)
            else:
                current[role] = last
    try:
        _ledger_update(home, _restore, timeout=lock_timeout)
    except TimeoutError as exc:
        # Same burst as the accepted settle above: the refusal is real, only the
        # restore of our own write-ahead record is late; a peer still spaces
        # against it, which errs toward waiting, never toward a double start.
        print(f"mishe: ledger restore after refused start of {role} skipped: {exc}", file=sys.stderr)
    return "refused", None


def _start(home, role: str, starter, clock, *, lock_timeout: float | None = None) -> tuple[str, float | None]:
    """Reserve under the ledger lock, request outside it, settle under it. See _start_once.

    ``lock_timeout`` bounds each ledger wait (default LEDGER_LOCK_WAIT_SECONDS); a caller that
    must fit inside one unit timeout passes the time it has left. A reserve that cannot take
    the lock reports "wait" and never requests a start it could not reserve. While the site's
    hold or a delivery admission fences the role, the wake unit's ConditionPathExists would
    skip the start without running anything while the request still spent the role's spacing
    and the host start budget (2026-12-22: 68 condition skips in 80 min across two promotion
    holds), so this reports "held" and requests nothing: the role stays owed for the next arm.
    """
    if _held(Path(home), role):
        return "held", None
    seen: dict = {}

    def _reserve(ledger: dict) -> None:
        seen["last"] = ledger.get(role)
        seen["result"] = _start_once(home, ledger, role, starter, clock)
    try:
        _ledger_update(home, _reserve, timeout=lock_timeout)
    except TimeoutError as exc:
        # 2026-12-13 08:02Z: ~24 producer units died status=2 after their check had
        # completed, in the arm tail's resume_owed -> _ledger_start -> this reserve.
        # No reservation happened, so the role stays owed and the next arm retries;
        # report as spacing, never kill a unit that already observed its signal.
        print(f"mishe: ledger reserve for {role} deferred: {exc}", file=sys.stderr)
        return "wait", start_spacing_seconds(role)
    kind, value = seen["result"]
    if kind != "start":
        return kind, value
    # Settle against the request time read under the lock (review of 16da59c5: a contended lock made
    # the settle miss its own record), recovered from the write-ahead value _start_once returns.
    request_at = value - start_write_ahead_seconds(role)
    return _settle_start(home, role, starter, clock, request_at=request_at, last=seen["last"],
                         lock_timeout=lock_timeout)


def _ledger_start(home, role: str, starter, *, clock=time.time, lock_timeout: float | None = None,
                  snap=None) -> str:
    """Start ``role`` only through the shared ledger: admission, spacing, write-ahead, record.

    No admitted routed candidate leaves the role owed and records a durable retry instead of
    requesting a wake unit. A start inside the spacing is also not sent. Returns "start",
    "wait" or "refused". ``snap`` reuses the owed snapshot the caller just computed, so
    resume_owed does not run a full owed check twice per role in every producer arm tail.
    """

    engine = engines.for_role(home, role)
    if snap is None:
        snap = owed.check(home, role, now=clock())
    now = clock()
    if _defer_unavailable_engine(home, role, engine, now=now,
                                 spontaneous_only=getattr(snap, "spontaneous_only", False)) is not None:
        # This start served the replay it was resumed for: it only deferred to routing, and
        # the engine-wait intention retries it. Leaving the entry pending let every arm
        # re-stamp it, so its age never reached the original skip and the role kept
        # re-entering the start path with no model (2026-12-20 18:28-19:10Z: genome and
        # health replays stayed pending through repeated wait renewals). A replay newer
        # than this check stays pending, as in run_wake.
        try:
            clear_wake_pending_replay(home, role, up_to=now)
        except (TimeoutError, OSError) as exc:
            print(f"mishe: replay ledger clear of {role} deferred: {exc}", file=sys.stderr)
        return "wait"
    return _start(home, role, starter or starter_for(home), clock, lock_timeout=lock_timeout)[0]


def _wake_unit_active(home, role: str) -> bool:
    """Whether the role's wake unit is already active (its live session delivers new mail itself)."""
    return units.unit_is_active(f"{wake_prefix(home)}-wake@{role}.service")


def debounced_start(home, role: str, window: float, *, clock=time.time, sleep=time.sleep,
                    starter=None, wake_active=None) -> float | None:
    """Wait out the coalescing window, then the start spacing, then start the wake.

    The spacing check and the reservation happen in ONE locked ledger step, and the recorded time is
    read AFTER systemd accepted the request. A recorded time is therefore never earlier than the real
    request, so the next check (reading the clock before its own request) guarantees the real gap
    between two requests is at least START_SPACING_SECONDS (review of 906a146e: a clock read before a
    slow starter let a start land 148 s after the recorded time). Only the sleeps and the request run
    outside the lock. A refused start is NOT recorded, and this raises so the debounce unit fails
    visibly; the role stays owed and the next resume_owed or arm retries it. Returns the time
    recorded for the accepted start, or None.

    The spacing retry is bounded by DEBOUNCE_SPACING_WAIT_SECONDS: another path that records this role
    every arm while it stays owed (arm.due's timer, a resume) keeps renewing the 150 s spacing, and the
    unbounded retry then slept past the unit's TimeoutStartSec (2026-12-11 06:50 and 11:20 pub were
    killed at 600 s while the pub wake ran about 20 min). Past the bound it starts through
    ``_ledger_start``: a start still inside the spacing is skipped and the role stays owed for the next
    arm, and no admitted engine leaves it owed too, instead of failing the unit.
    """
    starter = starter_for(home) if starter is None else starter
    if wake_active is None and role in INTERACTIVE_ROLES:
        wake_active = lambda r: _wake_unit_active(home, r)
    sleep(window)
    if wake_active is not None and wake_active(role):
        # The live session delivers mail that arrives while it runs; a systemctl start here was a
        # no-op that still recorded a start and burned the debounce unit's start budget.
        return None

    engine = engines.for_role(home, role)
    if _defer_unavailable_engine(home, role, engine, now=clock(),
                                 spontaneous_only=getattr(owed.check(home, role, now=clock()),
                                                          "spontaneous_only", False)) is not None:
        return None
    deadline = clock() + DEBOUNCE_SPACING_WAIT_SECONDS
    while True:
        kind, value = _start(home, role, starter, clock)
        if kind == "start":
            return value
        if kind == "held":
            # The unit would be condition-skipped: the trigger stays with the role's owed
            # state (or its pending replay) and the next arm after release starts it.
            return None
        if kind == "refused":
            raise RuntimeError(f"systemd refused the wake start for {role}; it stays owed for the next arm")
        if clock() + value >= deadline:
            _ledger_start(home, role, starter, clock=clock)
            return None
        sleep(value)


def resume_owed(home, roles, *, now: float, clock=time.time, starter=None) -> list[str]:
    """Start a wake unit for every role that is owed work, not just the first.

    A wake that fired while the plant was held exits without running, so nothing
    else re-fires it when the hold is released; every resume path calls this so each
    owed role gets its own start. Starts are non-blocking; the wake lock queues them.
    ``now`` decides which roles are owed; the spacing uses ``clock`` read inside the lock, per role,
    and the recorded time is read after systemd accepted that role's request (see debounced_start).

    The ledger waits of the whole loop share one LEDGER_LOCK_WAIT_SECONDS budget: a caller that
    starts several owed roles inside one unit (the arm tail of every producer, or dispatch) must
    fit that unit's TimeoutStartSec, and ``UNIT_START_SLACK_S`` budgets exactly one such wait. Each
    role gets what is left, and a role that cannot take the lock within it is deferred to the next
    arm (reported, role stays owed), never dropped and never given an unbounded wait.
    """
    starter = starter_for(home) if starter is None else starter
    store = DispatchStore(Path(home) / "dispatch")
    stale = []
    for record in store.stale_open_records():
        if record.role not in stale:
            stale.append(record.role)
    replay_stamps = _pending_replay_stamps(home)
    replays = set(replay_stamps)
    # Pending replays are triggers skipped by an earlier hold or admission fence. Start
    # them first, oldest stamp first, so they take the lowest dispatch queue tickets
    # ahead of fresher triggers and clear inside the 1800 s starvation bound. 2026-12-20
    # 16:29-17:10Z: a hold released 11 starts at once into 5 slots; replay roles
    # system1/health entered behind fresh wakes and waited ~20 min, aging 38-41 min.
    # Start request order is not the ticket order: run_wake also marks pending-replay
    # starts in the supervisor's ticket queue so startup races cannot invert them.
    # A start requested while the site is held is skipped by the wake unit's own
    # ConditionPathExists, so _ledger_start requests none then and each role stays owed
    # (see there); the next arm after release starts them, replays first.
    ordered = sorted(roles, key=lambda role: (0, replay_stamps[role]) if role in replay_stamps else (1, 0.0))
    candidates = [role for role in ordered if role in replays]
    candidates += [role for role in stale if role not in replays]
    candidates += [role for role in ordered if role not in replays and role not in stale]
    started: list[str] = []
    snaps: dict = {}
    for role in candidates:
        if role in stale:
            started.append(role)
            continue
        if role in started:
            continue
        snap = owed.check(home, role, now=now)
        # A role whose wake skipped on delivery admission can owe nothing at replay
        # time yet still hold a lost trigger (the deterministic check runs in the
        # replayed wake and clears it only when it actually sees nothing owed).
        if snap.reasons or role in replays:
            started.append(role)
            snaps[role] = snap
    # Every arm calls this, and a producer finishing arms; without spacing one owed role is started
    # on each finish and the host start limit (3 per 300 s, protected) refuses the rest, leaving the
    # wake failed and the role owed again (2026-11-11 genome loop). A throttled role is retried by the
    # next arm after the spacing, so a start is delayed, never dropped while the role stays owed.
    # One locked step per role: each role's accepted start is persisted before the next role's request,
    # so a failure or exit inside a later starter cannot erase an earlier accepted start. The shared
    # deadline keeps the sum of the ledger waits at one unit's worst case (see the docstring).
    deadline = time.monotonic() + LEDGER_LOCK_WAIT_SECONDS
    requested: list[str] = []
    for role in started:
        # A held start is not requested: report the role as not started so the caller's
        # list stays what actually went out (the role stays owed in its own ledgers).
        if _ledger_start(home, role, starter, clock=clock,
                         lock_timeout=max(0.0, deadline - time.monotonic()),
                         snap=snaps.get(role)) != "held":
            requested.append(role)
    return requested


def _restore_memory_floor(home, role, key) -> dict:
    """Restore this wake's own memory floor and record what the unit ran under.

    A protected host drop-in shadows the generated unit's ``MemoryHigh`` with a
    lower value, and at that throttle the engine stalls until it runs out its
    budget (2026-11-10: five MiniMax wakes timed out at 1800 s; the steward
    unit's cgroup read ``memory.events high 588``). The floor is applied to the
    running unit from inside the wake, so the protected drop-in is not edited.

    The reading is written next to the wake's other evidence so a later failure
    can be told apart from a plain slow engine.
    """
    unit = wake_memory.own_unit_name(role)
    record = wake_memory.ensure_wake_memory_high(unit, floor=units.wake_memory_high_bytes(role))
    path = wake_memory.memory_high_path(unit)
    throttle = None
    if path is not None:
        try:
            throttle = (path / "memory.high").read_text(encoding="utf-8")
        except OSError:
            throttle = None
    record["memory_high"] = throttle
    write_json(Path(home) / "wakes" / f"{key}.memory.json", record)
    return record


def _start_memory_guard(record, *, floor: int | None = None) -> wake_memory.MemoryFloorGuard | None:
    """Keep re-asserting the floor of the unit ``record`` names, or None when it has none."""
    unit = record.get("unit")
    if not unit:
        return None
    return wake_memory.MemoryFloorGuard(unit, floor=floor).start() if floor else wake_memory.MemoryFloorGuard(unit).start()


def _finish_memory_guard(home, key, guard) -> None:
    """Stop the guard and add its revert counters to the wake's memory evidence."""
    guard.stop()
    wake_memory.record_guard(Path(home) / "wakes" / f"{key}.memory.json", guard)


def _execute(home, role, key, *, engine, now, snap, mail, reconcile_of, repo, timeout, on_start=None,
             requested_at=None):
    """Write the wake's files, run the engine, report whether it yielded.

    The shadow wake-gate log (wake_gate_log) records one start row and one end row around the
    run. It never raises and never changes the outcome returned here.
    """
    wake_gate_log.record_start(home, role, key, snap=snap, mail=mail, now=now)
    try:
        state, detail = _execute_engine(home, role, key, engine=engine, now=now, snap=snap, mail=mail,
                                        reconcile_of=reconcile_of, repo=repo, timeout=timeout,
                                        on_start=on_start, requested_at=requested_at)
    except BaseException as exc:
        # Close the shadow pair on every exit, then let the wake see the same exception.
        # A raised engine's effect is unknown, not absent, matching the supervisor's UNKNOWN.
        wake_gate_log.record_end(home, role, key, state="unknown", detail=describe_exception(exc))
        raise
    wake_gate_log.record_end(home, role, key, state=state, detail=detail)
    return state, detail


def _ripgrep_guard(home) -> Path:
    """Write and return a ripgrep config that excludes the site home from every search.

    ``RIPGREP_CONFIG_PATH`` applies to each ripgrep invocation, including one that names an
    ignored or hidden directory on the command line, which a plain ``.ignore`` file does not
    cover. The site home's own basename is used, so a renamed home keeps the guard. The config
    is replaced atomically: a concurrent wake's ripgrep never reads a half-written config with
    no exclusions.
    """
    # `Path(".").name` is empty, so a relative home (`mishe wake ROLE --home .`) would make the
    # body `--glob=!/**`, which excludes the whole search tree and makes ripgrep return nothing
    # at all. Fall back to the resolved directory's name, and emit no glob when there is no name
    # (a filesystem root) rather than a pattern that matches everything.
    name = Path(home).name or Path(home).resolve().name
    body = f"--glob=!{name}/**\n--glob=!**/{name}/**\n" if name else ""
    path = Path(home) / RIPGREP_CONFIG_NAME
    write_text_atomic(path, body)
    return path


def _real_grep(home) -> Path | None:
    """The executable ``grep`` to shim, or None; never the shim itself."""
    found = shutil.which("grep")
    if found is None:
        return None
    guard_dir = (Path(home) / GREP_GUARD_DIR_NAME).resolve()
    try:
        if Path(found).resolve().parent == guard_dir:
            found = shutil.which("grep", path="/usr/local/bin:/usr/bin:/bin")
    except OSError:
        return None
    if found is None:
        return None
    path = Path(found)
    return path if path.is_file() and os.access(path, os.X_OK) else None


def _grep_guard(home) -> Path | None:
    """Write and return a directory whose ``grep`` shim excludes the site home from searches.

    GNU grep ignores ``RIPGREP_CONFIG_PATH``; ``rtk grep`` forwards to it via PATH. The
    engine PATH has this directory prepended, so a recursive grep from the checkout root
    skips the site home's directory while ordinary searches behave as before. GNU grep
    does not apply ``--exclude-dir`` to a directory named on its own command line
    (2026-12-26: four wakes ran ``grep --exclude-dir=.mishe-tauftauf ... .mishe-tauftauf/...``
    and walked 1.4-4.6 GiB of the site home each time, driving host-load-headroom RED and
    the 17:29Z /var/tmp stall), so the shim also refuses a directory operand that resolves
    inside the site home. An explicitly named file stays searchable. Returns None when the
    site home has no usable name or no real grep is reachable, so a broken shim can never
    shadow grep.
    """
    name = Path(home).name or Path(home).resolve().name
    real = _real_grep(home)
    if not name or real is None:
        return None
    site = Path(home).resolve()
    directory = Path(home) / GREP_GUARD_DIR_NAME
    path = directory / "grep"
    body = ("#!/bin/sh\n"
            "# Mishe per-wake guard: keep recursive grep out of the site home.\n"
            f"SITE={shlex.quote(str(site))}\n"
            "check_operand() {\n"
            "    case \"$1\" in\n"
            "        /*) p=$1 ;;\n"
            "        *) p=$PWD/$1 ;;\n"
            "    esac\n"
            "    rp=$(readlink -f -- \"$p\" 2>/dev/null) || return 0\n"
            "    case \"$rp\" in\n"
            "        \"$SITE\"|\"$SITE\"/*)\n"
            "            if [ -d \"$rp\" ]; then\n"
            "                printf '%s\\n' \"grep: mishe per-wake guard: refusing directory"
            " operand inside the site home: $1 (resolved $rp)\" >&2\n"
            "                exit 2\n"
            "            fi ;;\n"
            "    esac\n"
            "}\n"
            "have_pattern=0\n"
            "skip_next=0\n"
            "after_dd=0\n"
            "for arg in \"$@\"; do\n"
            "    if [ \"$skip_next\" = 1 ]; then\n"
            "        skip_next=0\n"
            "        continue\n"
            "    fi\n"
            "    if [ \"$after_dd\" = 1 ]; then\n"
            "        if [ \"$have_pattern\" = 0 ]; then have_pattern=1; else check_operand \"$arg\"; fi\n"
            "        continue\n"
            "    fi\n"
            "    case \"$arg\" in\n"
            "        --) after_dd=1 ;;\n"
            "        --regexp|--file) have_pattern=1; skip_next=1 ;;\n"
            "        --regexp=*|--file=*) have_pattern=1 ;;\n"
            "        --max-count|--after-context|--before-context|--context|--directories|"
            "--devices|--include|--exclude|--exclude-dir|--exclude-from|--label|"
            "--binary-files|--group-separator) skip_next=1 ;;\n"
            "        --*=*|--*) ;;\n"
            "        -e|-f) have_pattern=1; skip_next=1 ;;\n"
            "        -e*|-f*) have_pattern=1 ;;\n"
            "        -*) case \"$arg\" in\n"
            "                *e*|*f*) have_pattern=1; skip_next=1 ;;\n"
            "                *[mABCDX]*|*d*) skip_next=1 ;;\n"
            "            esac ;;\n"
            "        *) if [ \"$have_pattern\" = 0 ]; then have_pattern=1; else check_operand \"$arg\"; fi ;;\n"
            "    esac\n"
            "done\n"
            f"exec {shlex.quote(str(real))} --exclude-dir={shlex.quote(name)} \"$@\"\n")
    write_text_atomic(path, body)
    if not os.access(path, os.X_OK):
        path.chmod(0o755)
    return directory


def _real_systemctl(home) -> Path | None:
    """The executable ``systemctl`` to shim, or None; never the shim itself."""
    found = shutil.which("systemctl")
    if found is None:
        return None
    guard_dir = (Path(home) / SYSTEMCTL_GUARD_DIR_NAME).resolve()
    try:
        if Path(found).resolve().parent == guard_dir:
            found = shutil.which("systemctl", path="/usr/local/bin:/usr/bin:/bin")
    except OSError:
        return None
    if found is None:
        return None
    path = Path(found)
    return path if path.is_file() and os.access(path, os.X_OK) else None


def _systemctl_guard(home) -> Path | None:
    """Write and return a directory whose ``systemctl`` shim refuses wake-unit stops.

    A wake runs inside its own systemd unit and can signal peers with
    ``systemctl --user stop <prefix>-wake@ROLE.service``. On 2026-12-26 16:28:28Z the health
    wake did exactly that to free a dispatch slot and killed the steward wake mid-run (it
    had queued 25 min, then run normally and was 3 s from yielding). The engine PATH leads
    with this directory, so stop/kill/restart of any wake unit from inside a wake exits 2
    without signalling it; status/show and non-wake units pass through. Any ``*-wake@``
    template matches, not a hardcoded ``mishe-``, so a sibling plant's wake units are
    guarded too.
    Returns None when no real systemctl is reachable, so a broken shim can never shadow it.
    """
    real = _real_systemctl(home)
    if real is None:
        return None
    directory = Path(home) / SYSTEMCTL_GUARD_DIR_NAME
    path = directory / "systemctl"
    body = ("#!/bin/sh\n"
            "# Mishe per-wake guard: never stop or signal a wake unit from inside a wake.\n"
            "block=0\n"
            "for arg in \"$@\"; do\n"
            "    case \"$arg\" in\n"
            "        stop|kill|restart|try-restart|reload-or-restart|try-reload-or-restart)"
            " block=1 ;;\n"
            "    esac\n"
            "done\n"
            "if [ \"$block\" = 1 ]; then\n"
            "    for arg in \"$@\"; do\n"
            "        unit=${arg##*/}\n"
            "        case \"$unit\" in\n"
            "            *-wake@*)\n"
            "                printf '%s\\n' \"systemctl: mishe per-wake guard: refusing to"
            " stop or signal a wake unit from inside a wake: $arg (report a stuck wake to"
            " its steward; the engine hard cap already bounds it)\" >&2\n"
            "                exit 2 ;;\n"
            "        esac\n"
            "    done\n"
            "fi\n"
            f"exec {shlex.quote(str(real))} \"$@\"\n")
    write_text_atomic(path, body)
    if not os.access(path, os.X_OK):
        path.chmod(0o755)
    return directory


# Bash imports exported functions from the environment (``BASH_FUNC_grep%%``). The omp bash
# tool ships uutils as shell builtins, and a builtin wins over PATH: the grep-guard shim was
# inert in every wake (2026-12-22 07:54Z health wake: ``type grep`` -> shell builtin, recursive
# grep still walked a site-home-shaped dir). A function beats the builtin in real bash, but
# the omp shell strips BASH_FUNC_* before its commands run (2026-12-22 10:20Z health wake:
# omp environ carried the export, yet tool shell reported ``type grep`` = builtin and a bash
# child saw no BASH_FUNC vars). ``PI_DISABLE_UUTILS_BUILTINS=1`` makes omp drop its uutils
# builtins entirely (omp shell config: ``hasShellBuiltins: !uZl(...)``), so grep resolves
# through PATH to the guard shim. Keep the function export for engines that do use real bash.
GREP_FUNCTION_ENV = "BASH_FUNC_grep%%"
UUTILS_BUILTINS_ENV = "PI_DISABLE_UUTILS_BUILTINS"


def _execute_engine(home, role, key, *, engine, now, snap, mail, reconcile_of, repo, timeout, on_start=None,
                    requested_at=None):
    snap.tape_seq = max([owed.tape_cursor(home, role)] + [seq for seq, _ in mail])
    routed = bool(getattr(engine, "routed", False))
    prompt = yielding.wakes_dir(home) / f"{key}.prompt.md"
    records_started = False

    def begin_records(candidate=None):
        nonlocal records_started
        if records_started:
            return
        if candidate is not None:
            engine_name, model = candidate.get("engine"), candidate.get("model")
        else:
            engine_name, model = getattr(engine, "name", None), getattr(engine, "model", None)
        write_json(yielding.snapshot_path(home, key), {
            "role": role, "engine": engine_name, "model": model, "routed": routed,
            "snapshot": snap.to_json(),
        })
        write_json(yielding.wakes_dir(home) / f"{key}.work-start.json",
                   work_receipts.begin(repo, role=role, key=key, now=now, home=home,
                                       requested_at=requested_at))
        prompt.write_text(dossier.build(home, role, snap, key=key, now=now, mail=mail,
                                        reconcile_of=reconcile_of, repo=repo, timeout=timeout), encoding="utf-8")
        records_started = True
        try:
            clear_wake_pending_replay(home, role, up_to=now)
        except (TimeoutError, OSError) as exc:
            print(f"mishe: replay ledger clear of {role} deferred: {exc}", file=sys.stderr)

    floor = _restore_memory_floor(home, role, key)
    guard = _start_memory_guard(floor, floor=units.wake_memory_high_bytes(role))
    # Everything after the guard starts is inside the try: a dossier build or prompt write that
    # fails before the engine runs must still stop the guard thread, or it keeps re-writing the
    # unit's memory.high until the process exits. The non-routed dossier build moved here in
    # 9e146a51f; the routed path calls begin_records from engine.run's on_select, inside the try.
    engine_started: float | None = None
    try:
        if not routed:
            begin_records()
        env = dict(os.environ, MISHE_SEED_HOME=str(home), MISHE_ROLE=role, MISHE_WAKE_KEY=key,
                   RIPGREP_CONFIG_PATH=str(_ripgrep_guard(home)))
        grep_guard = _grep_guard(home)
        systemctl_guard = _systemctl_guard(home)
        guard_dirs = [str(d) for d in (grep_guard, systemctl_guard) if d is not None]
        if guard_dirs:
            env["PATH"] = os.pathsep.join(
                part for part in (*guard_dirs, env.get("PATH", "")) if part)
            # A shell builtin beats PATH, so the shim alone is not enough: shadow grep with a
            # function that runs the shim (real bash) and turn off omp's uutils builtins so its
            # shell resolves grep through PATH to the shim.
            env[UUTILS_BUILTINS_ENV] = "1"
        if grep_guard is not None:
            env[GREP_FUNCTION_ENV] = (
                f"() {{ {shlex.quote(str(grep_guard / 'grep'))} \"$@\"; }}")
        engine_started = time.monotonic()
        cut = {"kind": "none", "at": None}
        try:
            options = {"on_select": begin_records} if routed else {}
            if snap.spontaneous_only and reconcile_of is None:
                if getattr(engine, "routed", False):  # engine_router imports wake: duck-type, no import cycle
                    options["spontaneous_only"] = True
                elif not owed._budget_green(home, time.time(), role):
                    raise EngineNotStarted("spontaneous work has no routed free engine or paid budget")
            code = engine.run(prompt, env=env, cwd=repo or Path(home), timeout=timeout, on_start=on_start,
                              **options)
        except EngineExhausted as exc:
            _arm_quota_wait(home, role, now=now, error=exc)
            return "skipped", MODEL_WAIT_DETAIL
        except EngineUnavailable:
            _arm_model_wait(home, role, now=now)
            return "skipped", MODEL_WAIT_DETAIL
        except EngineRateLimited as exc:
            # A refused rate limit has no effect: hold the role for the stated retry-after instead of
            # failing it into the next timer start (legacy engines have no router cool-off).
            _arm_rate_wait(home, role, now=now, error=exc)
            return "skipped", MODEL_WAIT_DETAIL
        except EngineNotStarted as exc:
            return "failed", f"engine did not start: {exc}"
        except EngineTimeout as exc:
            cut = {"kind": exc.cut or "unknown", "at": exc.cut_at}
            if exc.detail:
                cut["detail"] = exc.detail
            if yielding.receipt_path(home, key).exists():
                return "yielded", f"engine timed out: {exc}"
            return "unknown", f"engine timed out: {exc}"
        if yielding.receipt_path(home, key).exists():
            return "yielded", f"engine exit {code}"
        detail = f"engine exit {code} without a yield"
        left = engine_boundary.background_left_running(yielding.wakes_dir(home) / f"{key}.prompt.out.jsonl")
        if left:
            detail += f" (background job {left} left running)"
        return "unknown", detail
    finally:
        if engine_started is not None:
            work_receipts.complete(home, key, now=time.time(),
                                   engine_seconds=time.monotonic() - engine_started, cut=cut)
        if guard is not None:
            _finish_memory_guard(home, key, guard)


class _Worker:
    def __init__(self, home, engine, now, mail_reader, repo, timeout, requested_at=None):
        self.home, self.engine, self.now = home, engine, now
        self.requested_at = now if requested_at is None else requested_at
        self.mail_reader, self.repo, self.timeout = mail_reader, repo, timeout

    def run(self, dispatch):
        role, key = dispatch.role, dispatch.key
        if _held(Path(self.home), role):
            # This start holds a slot and the hold arrived after it entered the queue
            # (2026-12-22 06:03Z/06:39Z: 15 starts skipped in an hour, one per role).
            # It must not keep the slot: a slot holder holds the promotion's shared
            # dispatch lock, and the promotion is draining exactly those holders, so
            # waiting here would extend the hold. For a live promotion hold, hand the
            # slot back as a provably effect-free poll (the record is restored, nothing
            # is dispatched) and let run_wake wait the hold out without a slot or
            # ticket, then retry the same trigger; nothing ran, so no unserved skip is
            # recorded. A delivery admission or a manual/boot/stale hold has no known
            # end, so it keeps the old skip and its replay.
            if _promotion_hold_pending(self.home, wait_s=self.timeout):
                return WorkerResult("skipped", HOLD_DEFERRED_DETAIL)
            try:
                record_wake_unserved(self.home, role, now=self.now)
            except TimeoutError as exc:
                print(f"mishe: skip ledger record of {role} deferred: {exc}", file=sys.stderr)
            return WorkerResult("skipped", "delivery admission or hold arrived while waiting")
        snap = owed.check(self.home, role, now=self.now)
        if not snap.reasons:
            try:
                clear_wake_pending_replay(self.home, role, up_to=self.now)
            except (TimeoutError, OSError) as exc:
                print(f"mishe: replay ledger clear of {role} deferred: {exc}", file=sys.stderr)
            return WorkerResult("skipped", "nothing owed")
        try:
            mail = _read_mail(self.home, role, key, self.mail_reader)
        except BaseException as exc:
            # The mail read precedes _execute's rows, and a raised read ends the wake in the
            # supervisor's UNKNOWN settlement. Record the start/end pair first so the wake is
            # visible to the wake-gate ledger's readers, `mishe history` included (DM 312970).
            wake_gate_log.record_aborted(self.home, role, key, snap=snap, mail=None, now=self.now,
                                        detail=f"mail read raised: {describe_exception(exc)}")
            raise
        state, detail = _execute(self.home, role, key, engine=self.engine, now=self.now, snap=snap,
                                 mail=mail, reconcile_of=None, repo=self.repo, timeout=self.timeout,
                                 on_start=dispatch.payload.get("publish_pid"),
                                 requested_at=self.requested_at)
        return WorkerResult({"yielded": "completed"}.get(state, state), detail)


def run_wake(home, role: str, *, roles, engine, now: float, mail_reader=default_mail_reader,
             starter=None, repo: Path | None = None, timeout: float = DEFAULT_TIMEOUT,
             lock_wait: float = 0.0, wall_clock=time.time) -> WakeResult:
    """``lock_wait`` bounds how long this wake waits for a live wake to release the lock.

    The default refuses at once (``busy``). The units pass the wake timeout so a path
    trigger that lands during another wake waits for it and then gets its own turn,
    instead of exiting 0 with the owed wake dropped.
    """
    home = Path(home)
    # The request clock is the caller's start clock (CLI startup); ``now`` is refreshed
    # after a real hold or dispatch-slot wait and is the admission clock the key names.
    # Keep the original so the work record can report request-to-admission wait.
    requested_at = now
    if role not in set(roles):
        # A unit for a role this site never declared (a misrouted sibling plant's start)
        # must not record a start, startup memory or pending replay in this site's ledger.
        return WakeResult("blocked", f"role {role!r} is not declared for this supervisor")
    starter = starter_for(home) if starter is None else starter
    unit = wake_memory.own_unit_name(role)
    # A fresh unit cgroup inherits the protected host drop-in's 1G memory.high. Dispatch can
    # wait ~50 s for a slot, and a wake-memory-floor sample inside that window is a real
    # throttle (2026-11-18 rust-plan RED). Raise before any lock wait, and keep a guard
    # running until _execute's own guard takes over: a delivery reload can land after the
    # early raise and before _execute's restore, and nothing else re-asserts the floor in
    # that gap (2026-11-19 03:03:48Z senses RED).
    wake_memory.ensure_wake_memory_high(unit, floor=units.wake_memory_high_bytes(role))
    guard = wake_memory.MemoryFloorGuard(unit, floor=units.wake_memory_high_bytes(role)).start()
    entered_mono = time.monotonic()
    # systemd's TimeoutStartSec runs from unit start, including any wait for a slot or out
    # a promotion hold. Waiting can chain holds indefinitely (2026-12-23 pub: 76 min before
    # the prompt was written), and when it outran the unit budget systemd killed the wake
    # mid-run and fired the failure signal. Stop waiting cleanly ("held", replay recorded)
    # once the wait budget is spent, always leaving the engine its ceiling and teardown room.
    try:
        engine_budget = max(float(timeout), dossier.engine_ceiling(home, role, timeout))
    except (OSError, ValueError):
        engine_budget = float(timeout)
    wait_deadline = entered_mono + max(0.0, units.WAKE_START_TIMEOUT - WAKE_TEARDOWN_MARGIN_S - engine_budget)
    try:
        # Recorded before the held return: a start that only returns "held" still spends the host's
        # start-limit budget, so resume_owed must see it (DM 300359).
        try:
            record_wake_start(home, role, now=now)
        except TimeoutError as exc:
            # A burst queue is not a reason to fail a wake that has not run yet: the
            # start already spent its start-limit budget, and resume_owed's next
            # pass rewrites the record. Report and continue (2026-12-13 08:02Z burst).
            print(f"mishe: ledger record of {role} start deferred: {exc}", file=sys.stderr)
        if _held(home, role):
            # A start that lands while a promotion drains running wakes waits in place:
            # it holds no dispatch lock, so the drain finishes, and the trigger it was
            # started for is evaluated then instead of skipped and replayed.
            if _wait_for_promotion_hold(home, wait_s=min(lock_wait, max(0.0, wait_deadline - time.monotonic()))):
                now = wall_clock()
            if _held(home, role):
                try:
                    record_wake_unserved(home, role, now=now)
                except TimeoutError as exc:
                    print(f"mishe: skip ledger record of {role} deferred: {exc}", file=sys.stderr)
                return WakeResult("held", "hold or delivery admission present")
        store = DispatchStore(home / "dispatch")
        mine = store.read(role)
        my_open = mine is not None and mine.state in (UNKNOWN, STARTED)
        # Only an open key this role already used bars its start: a key names one
        # piece of work, so it is never replayed, whoever wrote the record. This
        # role's own open record is its reconcile-first wake just below, and
        # another role's unreconciled effect is that role's to reconcile, so it no
        # longer freezes the plant (2026-12-12: one open record consumed 56 of 83
        # wake starts in two hours).
        opened = next((record for record in store.stale_open_records()
                       if record.role != role and record.key in store.used_keys(role)), None)
        if opened is not None:
            _ledger_start(home, opened.role, starter)
            wake_gate_log.record_blocked(home, role, opened.role, now=now)
            return WakeResult("blocked", f"{opened.role} has an open dispatch to reconcile first")
        snap = owed.check(home, role, now=now)
        needs_engine = bool(snap.reasons) or my_open
        if needs_engine:
            waited = _defer_unavailable_engine(home, role, engine, now=now,
                                               spontaneous_only=snap.spontaneous_only)
            if waited is not None:
                # This unit served the replay: it evaluated the trigger and left the work
                # owed plus a durable model-wait retry. Keeping the entry pending made the
                # replay self-renewing (each waiting start re-stamps it) and woke
                # wake-starvation's pending-age arm on work already handed to the retry
                # (2026-12-18 04:34Z: docs/system1/witness entries 20-24 min old, units
                # inactive, nothing queued). A replay newer than this start stays pending.
                if waited.outcome == "waiting":
                    try:
                        clear_wake_pending_replay(home, role, up_to=now)
                    except (TimeoutError, OSError) as exc:
                        print(f"mishe: replay ledger clear of {role} deferred: {exc}", file=sys.stderr)
                return waited
        intentions.remove(home, role, MODEL_WAIT_ID)
        pressure_cap_at: float | None = None
        pressure_cap_limit = 8

        def limit_cap() -> int:
            # A queued start polls every 20 ms; _pressure_in_effect reads the
            # signal registry and ledger, so refresh its cap at most four times
            # per second instead of repeating that read on every poll.
            nonlocal pressure_cap_at, pressure_cap_limit
            now_mono = time.monotonic()
            if pressure_cap_at is None or now_mono - pressure_cap_at >= 0.25:
                pressure_cap_limit = 1 if _pressure_in_effect(home, time.time()) else 8
                pressure_cap_at = now_mono
            return pressure_cap_limit

        worker = _Worker(home, engine, now, mail_reader, repo, timeout, requested_at=requested_at)
        supervisor = Supervisor(store=store, registry=StaticRoleRegistry(roles),
                                worker=worker,
                                lock_timeout=lock_wait,
                                limit_cap=limit_cap,
                                priority_roles=INTERACTIVE_ROLES)
        # Slot-admission time and raw pressure reading (not recovery-in-effect), captured
        # when the dispatch slot is actually held, not when the unit process entered: a
        # unit that queued 10-20 min during a pressure episode is admitted on a healthy
        # host and must not extend recovery on release (2026-12-31 08:39-08:48Z: queued
        # units admitted on GREEN re-opened 180 s windows at every finish, chaining
        # pressure mode and firing wake-pressure-stuck RED). A wake admitted under pressure
        # that outlives the window still extends it, and a pressure-mode start recorded
        # during the run still counts (started=admitted_at below).
        admitted_at: float | None = None
        admitted_pressure = False
        try:
            # One acquisition covers waiting for this role's own live wake, the
            # free slot, the reconcile/dispatch decision and the dispatch run.
            # Exiting a separate barrier released the slot and dropped its queue
            # ticket before dispatch re-acquired: under saturated slots an older
            # waiter requeued behind younger starts and could wait tens of
            # minutes (2026-12-19 11:26-11:57 docs: 31 min while younger starts
            # selected).
            replay_start = role in pending_replays(home)
            # A start that meets a promotion hold (at entry, in the slot queue or after
            # it takes a slot) leaves the queue and waits the hold out here, without a
            # slot or ticket: the promotion is draining running wakes, and a new holder
            # of the shared dispatch lock would extend the drain. The queue gets the
            # usual budget, and time spent waiting out a hold is on top of it, but both
            # stay under wait_deadline so the engine keeps its ceiling inside the unit's
            # TimeoutStartSec. Without a relevant hold the old result stands: busy for a
            # saturated queue, held for a hold or delivery admission.
            queue_deadline = min(time.monotonic() + lock_wait, wait_deadline)
            overall_deadline = min(queue_deadline + lock_wait, wait_deadline)
            while True:
                budget = max(0.0, queue_deadline - time.monotonic())
                supervisor.lock_timeout = budget
                replay_start = role in pending_replays(home)
                admission = (supervisor.running(role, replay=True) if replay_start
                             else supervisor.running(role))
                try:
                    with admission as release_claim:      # role lock and a free slot
                        if admitted_at is None:
                            admitted_at = time.time()
                            admitted_pressure = _load_pressure(home, admitted_at)
                        # ``now`` was read when the start was requested; a start that queued for
                        # the slot (2026-12-23 health wake: 17 min) would otherwise build its
                        # dossier, evaluate owed work and stamp the engine run with the queue
                        # arrival time, misstating the wake clock and signal ages after a real
                        # wait. Small waits (tests, immediate admission) keep the caller's clock.
                        if time.monotonic() - entered_mono >= CLOCK_REFRESH_AFTER_S:
                            refreshed = wall_clock()
                            if refreshed > now:
                                now = refreshed
                                worker.now = refreshed
                        current = store.read(role)
                        if current is not None and current.state in (UNKNOWN, STARTED):
                            result = _reconcile(home, role, current, supervisor, engine, now,
                                                mail_reader, repo, timeout, release_claim=release_claim,
                                                requested_at=requested_at)
                        else:
                            record = supervisor.dispatch(role, _key(role, int(now * 1e9) + os.getpid()),
                                                         discard_skipped_poll=True, slot=release_claim)
                            result = WakeResult(record.state.name, record.detail)
                    if result.outcome == "skipped" and result.detail == HOLD_DEFERRED_DETAIL:
                        # The worker took a slot, saw the hold and handed the slot back
                        # without recording a skip: wait the hold out below and retry.
                        result = WakeResult("held", "hold or delivery admission present")
                    if result.outcome not in ("held",):
                        break
                except DispatchBusy as exc:
                    result = WakeResult("busy", str(exc) or "another wake is running")
                left = min(overall_deadline - time.monotonic(), wait_deadline - time.monotonic())
                if not _promotion_hold_pending(home, wait_s=left):
                    if result.outcome == "held" and time.monotonic() >= wait_deadline:
                        try:
                            record_wake_unserved(home, role, now=now)
                        except TimeoutError as exc:
                            print(f"mishe: skip ledger record of {role} deferred: {exc}", file=sys.stderr)
                        return WakeResult("held", "start budget spent waiting for the queue or a hold")
                    return result
                if _wait_for_promotion_hold(home, wait_s=left):
                    now = wall_clock()
                if _held(home, role):
                    try:
                        record_wake_unserved(home, role, now=now)
                    except TimeoutError as exc:
                        print(f"mishe: skip ledger record of {role} deferred: {exc}", file=sys.stderr)
                    return WakeResult("held", "hold or delivery admission present")
                # A new queue window and a new start budget for the next round, capped by
                # wait_deadline so chained holds cannot outrun the unit's TimeoutStartSec.
                queue_deadline = min(time.monotonic() + lock_wait, wait_deadline)
                overall_deadline = min(queue_deadline + lock_wait, wait_deadline)
        except DispatchBusy as exc:
            return WakeResult("busy", str(exc) or "another wake is running")
        except SupervisorError as exc:
            return WakeResult("blocked", str(exc))
        # The slot is released now (dispatch/reconcile returned): if this wake ran under
        # pressure, start the recovery window here so queued roles drain spaced instead of
        # bursting when a wake longer than PRESSURE_RECOVERY_SECONDS frees the slot.
        if admitted_at is not None:
            _finish_pressure_hold(home, started=admitted_at, finished=time.time(),
                                  under_pressure=admitted_pressure)
        if result.outcome == "skipped" and result.detail == MODEL_WAIT_DETAIL:
            result = WakeResult("waiting", result.detail)
        # The engine has exited and the supervisor has persisted settlement and
        # released its lock. A delivery requested by this wake can now acquire it.
        if result.outcome in ("completed", "reconciled"):
            delivery_requests.consume(home)
        if result.outcome != "skipped":
            following = next_role(home, roles, now=now, exclude=role)
            if following:
                _ledger_start(home, following, starter)
        # A trigger that landed while this wake's oneshot unit was activating was merged by
        # systemd and cannot start a second invocation after this process exits. The cursor now
        # holds what this wake read; an inbox touch or subscribed-signal edge newer than it is
        # still owed, so arm one picked-up follow-up instead of losing the trigger.
        if result.outcome in ("completed", "reconciled") and not _held(home, role):
            finished_at = now + max(0.0, time.monotonic() - entered_mono)
            if _new_trip_reasons(home, role, now=finished_at):
                try:
                    followup = _arm_followup(home, role)
                    print(f"mishe: wake follow-up armed for {role} as {followup}", file=sys.stderr)
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    print(f"mishe: wake follow-up arm for {role} failed: {exc}", file=sys.stderr)
        return result
    finally:
        guard.stop()
        wake_memory.record_guard(Path(home) / "wakes" / f"{role}.startup-memory.json", guard)


def _reconcile(home, role, record, sup, engine, now, mail_reader, repo, timeout,
               *, release_claim=None, requested_at=None) -> WakeResult:
    store = sup.store
    if release_claim is None:
        admission = (sup.running(role, replay=True) if role in pending_replays(home)
                     else sup.running(role))
    else:
        admission = nullcontext(release_claim)
    with admission as release_claim:
        release_claim()
        if _held(Path(home), role):
            try:
                record_wake_unserved(home, role, now=now)
            except TimeoutError as exc:
                print(f"mishe: skip ledger record of {role} deferred: {exc}", file=sys.stderr)
            return WakeResult("held", "hold or delivery admission arrived while waiting")
        if record.pid is not None and process_alive(record.pid):
            return WakeResult("blocked", f"worker pid {record.pid} still alive")
        snap = owed.check(home, role, now=now)
        key = _key(role, int(now * 1e9) + os.getpid())
        try:
            mail = _read_mail(home, role, key, mail_reader)
        except BaseException as exc:
            wake_gate_log.record_aborted(home, role, key, snap=snap, mail=None, now=now,
                                        detail=f"mail read raised: {describe_exception(exc)}")
            raise
        state, detail = _execute(home, role, key, engine=engine, now=now, snap=snap, mail=mail,
                                 reconcile_of=record, repo=repo, timeout=timeout,
                                 requested_at=requested_at,
                                 on_start=lambda pid: store.write(DispatchRecord(
                                     role=role, key=record.key, state=record.state,
                                     detail=record.detail, pid=pid, attempt=record.attempt)))
        if state == "skipped" and detail == MODEL_WAIT_DETAIL:
            return WakeResult("waiting", detail)
        if state == "yielded":
            store.write(DispatchRecord(role=role, key=record.key, state=RECONCILED,
                                       detail=f"reconciled by {key}", pid=record.pid, attempt=record.attempt + 1))
            return WakeResult("reconciled", f"reconciled by {key}")
        # Cap the appended tail: a role whose engine stays unavailable (e.g. a quota window
        # longer than the bounded wait) reconciles on every trigger, and an uncapped
        # append grew one dispatch detail to 110 KB over 577 attempts (tgft trainer,
        # 2026-12-12). Keep the original effect plus the latest reconcile outcome.
        detail = f"{record.detail}; reconcile wake {key}: {detail}"[-2000:]
        store.write(DispatchRecord(role=role, key=record.key, state=UNKNOWN,
                                   detail=detail,
                                   pid=None, attempt=record.attempt + 1))
        return WakeResult("unknown", detail)

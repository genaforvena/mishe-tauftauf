"""Producers: the only polling. Each run observes one thing, writes its signal, exits.

``run`` adapts any exit-code check script: 0 is GREEN, a declared red code
(default 2, this repo's check contract) is RED, and anything else — a crash, the
checks' own "cannot tell" 3, a missing binary, a timeout — leaves the signal
untouched so it ages to UNKNOWN. A declared RED carries the check's own output as the
signal's cause, so a subscriber woken by the edge — and the verdict line — reads why
without opening the detail. The runner fails then, which is what routes it to a resolver; it never
turns a broken check into GREEN or into a quieter RED.

A duty may declare ``unknown_codes``: exit codes the check uses to say "the input is stale or missing,
UNKNOWN" rather than "I broke". Those leave the signal untouched like any other unobserved run, but the
unit succeeds, so a routine stale sample does not mark the producer failed.
"""
from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
import subprocess
import sys
import time
from pathlib import Path

from . import coverage_event, signal_store, units, wake_gate_log, wake_memory
from .core.dispatch_record import process_alive, process_is_role_wake, wake_key_opened_at
from .core.state import DispatchStore
from .engine_process import run_bounded
from .state_files import detail_brief, read_json, write_json
from .engine_errors import EngineNotStarted, EngineTimeout

DECLARED_REOFFER_SECONDS = 3600

DETAIL_BYTES = 4000
REASON_MAX = 1200  # keep multi-group causes readable while keeping signal state bounded


def _utc(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _restore_memory_floor(home, name: str) -> dict:
    """Restore this producer's own memory floor and record what the unit ran under.

    A protected host drop-in shadows the generated unit's ``MemoryHigh`` with a
    lower value, and at that throttle the producer stalls instead of finishing
    (2026-11-13/14: 15 slow readings runs peaked at exactly 1.0G, 8 of them
    EngineTimeout, each blocked on I/O at cpu/elapsed 0.03). The floor is applied
    to the running unit from inside the producer, so the protected drop-in is not
    edited and no systemd reload is needed.
    """
    unit = wake_memory.running_unit_name()
    if unit is None:
        record = {"unit": None, "before": None, "after": None, "applied": False,
                  "reason": "not running in a named unit"}
    else:
        record = wake_memory.ensure_memory_high(unit, floor=units.PRODUCER_MEMORY_HIGH_BYTES)
        path = wake_memory.memory_high_path(unit)
        throttle = None
        if path is not None:
            try:
                throttle = (path / "memory.high").read_text(encoding="utf-8")
            except OSError:
                throttle = None
        record["memory_high"] = throttle
    write_json(Path(home) / "signals" / f"{name}.memory.json", record)
    return record


def cause_key(text: str) -> str:
    """A reason with its numbers removed: the same cause at a later age or count compares equal.

    A number is an optional sign and one or more digit runs, so "age 9m" and "age 12m" compare
    equal, and so do "-0.0" and "0.1": the sign is part of the number, not of the cause. Leaving
    it behind made household-phones alternate between "accel [-#.#, ...]" and "accel [#.#, ...]"
    on every sample whose sign flipped, so a by-design UNKNOWN kept rewriting its signal and
    waking every subscriber, and no disposition of it could answer the current reading.

    Public so a check that records its own UNKNOWN edge (``checks/household-mouth.py``) can apply
    the same rule the producer runner applies before writing a second edge for the same cause.
    """
    out, in_number = [], False
    pending_sign = None
    for ch in text:
        if ch.isdigit():
            if not in_number:
                out.append("#")
            in_number, pending_sign = True, None
        elif ch in "+-" and not in_number:
            # held until a digit follows: a sign in front of a number is part of it
            if pending_sign is not None:
                out.append(pending_sign)
            pending_sign = ch
        else:
            if pending_sign is not None:
                out.append(pending_sign)
                pending_sign = None
            out.append(ch)
            in_number = False
    if pending_sign is not None:
        out.append(pending_sign)
    return "".join(out)


@contextmanager
def _floor_held(home, name: str):
    """Hold this producer's memory floor for its whole life, including the tail after its check.

    A delivery's ``daemon-reload`` rewrites the protected drop-in's 1G onto every running unit
    (2026-11-28 06:29:04Z, during main-publication and pin-delivery). A guard stopped when the
    check exits leaves the tail -- signal write, journal, exit -- unguarded: both units then
    sat at memory.high=1G for ~24 s and ``wake-memory-floor`` reported RED. The floor is
    restored and re-asserted until the process itself is gone.
    """
    floor = _restore_memory_floor(home, name)
    guard = (wake_memory.MemoryFloorGuard(floor["unit"]).start()
             if floor.get("unit") else None)
    try:
        yield floor
    finally:
        if guard is not None:
            guard.stop()
            wake_memory.record_guard(Path(home) / "signals" / f"{name}.memory.json", guard)


def run(home, name: str, command: list, *, now: float, timeout: float, red_codes=(2,), unknown_codes=(),
        green_codes=(), after=None) -> int:
    # The "ran" line is printed before the tail (heartbeat, detail write, observation, guard stop, exit).
    # Under load that tail took 12-43 s on producers whose check took 3-43 s, and systemd's start timeout
    # then killed a run that had already reported exit=0. This line times the whole call so the tail is measured.
    # ``after`` runs inside the floor guard: the caller's post-run arm (next-due timer) can wait on
    # locks for tens of seconds, and a delivery reload in that window rewrote 1G onto the still-live
    # unit with nobody to repair it (2026-12-14 17:46Z: inotify-headroom sat at 1G through three
    # reloads in its 14 s arm tail and tripped wake-memory-floor).
    clock = time.monotonic()
    try:
        with _floor_held(home, name):
            code = _run(home, name, command, now=now, timeout=timeout,
                        red_codes=red_codes, unknown_codes=unknown_codes, green_codes=green_codes)
            if after is not None:
                after()
            return code
    finally:
        print(f"mishe: {name}: done total={time.monotonic() - clock:.1f}s at={_utc(time.time())}", file=sys.stderr)


from . import arm as _arm, wake as _wake

ARM_LOCK_WORST_SECONDS = _arm.LOCK_WAIT_SECONDS + min(_arm.LOCK_RETRY_SECONDS, _arm.LOCK_WAIT_SECONDS)
UNIT_START_SLACK_S = int(10 + 4 + 16 + _wake.LEDGER_LOCK_WAIT_SECONDS + ARM_LOCK_WORST_SECONDS)
"""Seconds systemd gets beyond a producer's check budget: 10 s for a ``systemctl show``/cgroup
write, 4 s for the floor guard's join (two 2 s poll intervals), 16 s for a slow interpreter and
package import under load (0.7-1.6 s measured quiet), plus the two bounded lock waits the arm path
after the check can enter: the shared start ledger (``wake.LEDGER_LOCK_WAIT_SECONDS``) and the
next-due timer replacement (``arm.LOCK_WAIT_SECONDS`` plus its one bounded retry
``min(arm.LOCK_RETRY_SECONDS, arm.LOCK_WAIT_SECONDS)``; see ``arm.systemd_scheduler``). The sum of
each part's worst case, not a round number that happens to cover them on a quiet host (see
:func:`unit_start_timeout`)."""


def unit_start_timeout(timeout: float) -> float:
    """systemd's ``TimeoutStartSec`` for a producer whose check gets ``timeout`` seconds.

    The check budget bounds only the check. Before it, the process starts (interpreter and
    package import) and writes its memory floor (a cgroup write and a ``systemctl show``);
    after it, the tail writes the signal, the journal and stops the floor guard, which joins
    its thread for up to two poll intervals, and then ``signal run`` arms the next-due timer
    (``runtime_cli``), which can wait for the start-ledger lock and the timer-replacement lock.
    On 2026-12-11 06:45-06:52Z under host load, plant-cpu-throttle was killed at 30 s having
    logged ``done total=26.0s``/``34.1s`` with a 0.2-3.4 s check, and audio-listener-coverage
    at 15 s having logged ``done total=15.3s`` with a 0.3 s check: the overhead had spent the
    check's seconds and both were recorded as unit timeouts. In the 06:40-06:59Z burst 94 of
    108 killed units had already logged ``done total``, and their stacks were in the arm path
    (``engine_router.admission`` from ``wake._ledger_start``, and ``wake._ledger_update`` waiting
    on the ledger lock). A controlled run with the ledger lock held spent 30 s after its check
    and printed ``start ledger lock ... held after 30.0s``. The slack is the worst case of that
    overhead (``UNIT_START_SLACK_S``); it still does not let the check itself overrun, because
    the in-process ``run_bounded`` timeout kills it first and records a failed observation
    rather than a RED.
    """
    return timeout + UNIT_START_SLACK_S


def _run(home, name: str, command: list, *, now: float, timeout: float, red_codes=(2,), unknown_codes=(),
         green_codes=()) -> int:
    detail = Path(home) / "signals" / f"{name}.detail"
    detail.parent.mkdir(parents=True, exist_ok=True)
    # A timer run and an explicit/manual run can overlap. A shared scratch path lets either
    # invocation replace the other's stdout before it has consumed it.
    fd, scratch_name = tempfile.mkstemp(prefix=f"{name}.", suffix=".detail.tmp", dir=detail.parent)
    os.close(fd)
    scratch = Path(scratch_name)
    started, clock = time.time(), time.monotonic()

    def ran(outcome: str) -> None:
        # One line per run, whatever the outcome, so an overrun or a kill can be attributed to its run.
        print(f"mishe: {name}: ran start={_utc(started)} end={_utc(time.time())} "
              f"elapsed={time.monotonic() - clock:.1f}s limit={timeout:g}s outcome={outcome}", file=sys.stderr)

    marker = Path(home) / "signals" / f"{name}.declared-unknown"

    try:
        code = run_bounded(command, env=dict(os.environ), cwd=Path(home), timeout=timeout, stdout_to=scratch)
    except (EngineNotStarted, EngineTimeout) as exc:
        scratch.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        ran(type(exc).__name__)
        # Not-started (fork/exec failure) and timeout otherwise leave no trace in the journal.
        print(f"mishe: {name}: not run: {type(exc).__name__}: {exc}", file=sys.stderr)
        signal_store.observe_unknown(home, name, now=now, source=f"run:{command[0]}",
                                     reason=f"not run: {type(exc).__name__}")
        return 2
    except BaseException:
        scratch.unlink(missing_ok=True)
        raise
    ran(f"exit={code}")
    if code in green_codes:
        # A declared live state that is not a fault (dispatch-wait AMBER: a promotion waiting 15-45 min). The check
        # ran and said so: observe GREEN and let the unit succeed. The detail keeps the state for a reader.
        # Without this an AMBER exit was treated as a crash, the unit failed and OnFailure raised a RED signal.
        code = 0
    # Cadence heartbeat: the producer completed a run. A declared unknown exit leaves the
    # reading untouched, so without this the freshness stamp ages and coverage reports a missed cadence
    # for a producer that ran on time and said its input is stale.
    (Path(home) / "signals" / f"{name}.ran").touch()
    try:
        os.replace(scratch, detail)
    except BaseException:
        scratch.unlink(missing_ok=True)
        raise
    # The expiry sweep may quote this detail as an UNKNOWN cause only when the run that wrote it
    # declared its input unknown. A GREEN/RED detail also sits beside a fresh beat, so record the
    # declared-unknown verdict beside it; a later ordinary run clears the marker.
    if code in unknown_codes:
        marker.touch()
    else:
        marker.unlink(missing_ok=True)
    if code == 0:
        # The detail file is overwritten by the next run, so a GREEN run that explains itself (a skip such as
        # "pin is HEAD: nothing to do") would leave no journal trace. One bounded line keeps that reason attributable.
        brief = detail_brief(detail, REASON_MAX)
        if brief:
            print(f"mishe: {name}: exit=0 {brief}", file=sys.stderr)
    if code != 0:
        # The detail file is overwritten by the next run, so the journal carries the check's output for every
        # non-GREEN exit — declared RED included — whose reason would otherwise survive only until that overwrite.
        output = detail.read_bytes()[:DETAIL_BYTES]
        # An empty capture is itself the evidence: the check exited without writing to stdout or stderr.
        shown = repr(output) if output else "(no output on stdout or stderr)"
        label = "unknown" if code in unknown_codes else "exit"
        print(f"mishe: {name}: {label}={code} detail={shown}", file=sys.stderr)
    if code in unknown_codes:
        # A declared "stale or missing input": not observed, so a fresh GREEN still ages to UNKNOWN as declared.
        # A signal already UNKNOWN keeps its stale reason ("expired after ...") unless the check says why now.
        current = signal_store.recorded(home, name)
        if current and current.get("state") == signal_store.UNKNOWN:
            # Some checks record their own UNKNOWN cause while they run (checks/novice-unaided.py,
            # checks/household-mouth.py). A reading written after this run started is theirs; the
            # printed detail adds a label ("UNKNOWN <name>: ...") that would otherwise read as a
            # new cause and store a second UNKNOWN edge for the same observation (2026-12-21:
            # novice-unaided logged two edges per stale round).
            own = (isinstance(current.get("observed_at"), (int, float))
                   and current["observed_at"] >= started)
            reason = detail_brief(detail, REASON_MAX) or f"check exit {code}"
            # Numbers (ages, counters) change every run; only a change in the cause itself is an edge.
            if not own and cause_key(reason) != cause_key(str(current.get("reason") or "")):
                signal_store.observe_unknown(home, name, now=now, source=f"run:{command[0]}", reason=reason)
        return 0
    if code != 0 and code not in red_codes:
        # A crash or "cannot tell" (1, 3, 127, a signal) is not an observation, and the last GREEN must not stand for it.
        # A child killed by a signal it sent itself or by its own timeout path is a crash; a child terminated
        # from outside (negative returncode, no output) is not this check's fault: the runner already recorded
        # UNKNOWN above, and failing the unit would mint a spurious failed-*-service RED on a one-off external
        # SIGTERM (2026-12-16: devto-watch SIGTERMed at 14 s, no sender in journal, manual rerun exit=0).
        signal_store.observe_unknown(home, name, now=now, source=f"run:{command[0]}",
                                     reason=f"check exit {code}")
        return 0 if (code < 0 and not output) else 2
    # A declared RED carries the check's own cause. The detail is the only place the duty wrote it
    # and the next run overwrites it, so a subscriber woken by the edge must be able to read why
    # here; without it the verdict line records no cause for the very state that needs one.
    reason = detail_brief(detail, REASON_MAX) if code != 0 else ""
    detail_text = reason  # decoded cause text before any declared event line is removed
    # A check may declare its RED's identity (checks/signal-coverage.py: a set of stable causes, no ages).
    # A new identity under the same RED is an edge, so subscribers wake on a new cause, not on age.
    event = coverage_event.declared_event(name, detail) if code != 0 else None
    if event:
        reason = coverage_event.without_event(reason, event)
    if code != 0 and not reason:
        # A silent RED (or one whose only output was the declared event line) must still say why it
        # is RED in the verdict line; an empty reason read as "no cause recorded" there. The text is
        # stable per exit code, so it is not a new cause on the next identical run.
        reason = f"check exited {code}" if detail_text else f"check exited {code} with no output"
    signal_store.observe(home, name, "GREEN" if code == 0 else "RED", now=now,
                         source=f"run:{command[0]}", event=event, reason=reason)
    return 0


DISPATCH_OPEN_GRACE_S = 300.0
"""Slack past the engine hard cap before an open dispatch counts as stuck."""


def dispatch_open_bound(home) -> float:
    """Longest a dispatch may stay open before it counts as stuck: the engine's real runtime ceiling plus grace.

    The engine's ceiling is ``RoutedEngine.hard_cap``: the route hard cap only applies when it is
    above the soft deadline (units.WAKE_TIMEOUT); otherwise the wake is cut at the soft deadline.
    And a candidate's effective cap is ``min(site global hard_timeout_s, its own hard_timeout_s)``:
    the site global (4200 s in the live routes) is that upper limit, not the ceiling every candidate
    runs to (the live candidates all carry 2100 s). ``wake_runtime_bound`` computes the longest any
    candidate in the route table can legally reach; reading the site global directly made the bound
    4500 s instead of 2400 s and let a dead run read "process still running" for an extra 35 min
    (health wake wake-health-1798189253566883751, 2026-12-25). A record open past that ceiling
    means the engine bound itself failed, which is what this detector must still catch.
    """
    from . import units
    from .engine_router import load_routes, wake_runtime_bound
    routes = load_routes(home) or {}
    return wake_runtime_bound(routes, float(units.WAKE_TIMEOUT)) + DISPATCH_OPEN_GRACE_S


def _process_started_at(pid) -> float | None:
    """Epoch seconds when ``pid`` started, or None when procfs cannot tell."""
    from . import proc_table
    try:
        ticks = os.sysconf("SC_CLK_TCK")
        stat = Path(f"/proc/{pid}/stat").read_text()
        btime = Path("/proc/stat").read_text()
    except (OSError, ValueError):
        return None
    return proc_table.process_start_seconds(stat, btime, ticks)


def _role_wake_alive(record, alive=process_alive) -> bool:
    """Whether ``record.pid`` is a live wake engine of ``record.role``.

    The record's pid is the engine child (``engine_process.run_bounded`` publishes it
    via ``on_start``). After the engine dies the kernel can reuse that pid for an
    unrelated process (checks/dispatch-wait.py fixed the same misattribution for its
    holder list on 2026-12-20). Only a live engine whose environment names the
    record's role counts; the wake key is not compared because a reconcile wake
    publishes its own engine pid while keeping the open record's older key.
    """
    if not alive(record.pid):
        return False
    return process_is_role_wake(record.pid, record.role)


def dispatch(home, *, now: float, max_open: float | None = None,
             alive=None, started=None) -> tuple[str, str]:
    """RED when any dispatch has stayed open longer than ``max_open`` seconds (default: the hard-cap bound).

    An open dispatch is aged from when its episode began, not from the record
    file's mtime: every reconcile rewrites the record (a new UNKNOWN detail, a
    fresh mtime) while the same unreconciled effect stays open, so an mtime age
    resets on each attempt and can hide a record open for days (finest-tunes
    trainer, 2026-12-11: open since Dec 9, rewritten every few minutes, signal
    GREEN). The wake key's timestamp is durable across those rewrites; a key
    that carries no time (a legacy key) still falls back to the mtime.

    The cause names whether the record's own process still runs (``alive``
    checks its pid, and a live pid must be a wake engine of the record's
    role): past the bound with a live one is an engine-bound failure;
    with none it is a dead run whose effect is UNKNOWN until that role's next
    wake reconciles it, which is a different recovery and must not read the same.
    A live reconcile engine that started after the episode opened is judged from
    its own start (``started``; default reads procfs), because the episode age
    includes the queue wait before it ran; it is RED once its own runtime passes
    the bound.
    """
    if max_open is None:
        max_open = dispatch_open_bound(home)
    store = DispatchStore(Path(home) / "dispatch")
    for record in store.open_records():
        path = store.path_for(record.role)
        opened = wake_key_opened_at(record.key)
        if opened is None:
            opened = path.stat().st_mtime
        age = now - opened
        if age > max_open:
            live = _role_wake_alive(record) if alive is None else alive(record.pid)
            engine_age = None
            if live:
                engine_started = (_process_started_at(record.pid) if started is None
                                  else started(record.pid))
                # A reconcile wake publishes its own engine pid while keeping the failed
                # wake's key, so the episode age includes the queue wait before it ran.
                # When that live engine started after the episode opened, the engine bound
                # applies to its own runtime; a hung engine, a dead run, or an unreadable
                # start still age from the episode key.
                if engine_started is not None and opened < engine_started <= now:
                    engine_age = now - engine_started
                    if engine_age <= max_open:
                        continue
            holder = "process still running" if live else "no live process: dead run, next wake reconciles"
            aged = age if engine_age is None else engine_age
            return "RED", (f"{record.role} dispatch {record.key} {record.state.name} for {aged:.0f}s "
                           f"(bound {max_open:.0f}s; {holder})")
    return "GREEN", ""



def blocked_starts(home, *, now: float, window: float = 2 * 3600) -> tuple[str, str]:
    """RED when a stale open record has barred peers' wake starts by key clash, naming the owner.

    Since 2026-12-12 an open record bars only its own role's next dispatch and any
    start reusing its key (``wake.run_wake``); other roles proceed. The record's own
    age is already covered by the ``dispatch`` producer; what that cannot see is the
    cost of repeated key clashes: starts that were consumed and did no work. The
    count comes from ``decision-log/wake-gate.jsonl`` (``blocked`` rows), which the
    wake writes before anything else. A role that failed to start on a spent account
    keeps its record open; before 2026-12-12 that froze every peer, now only starts
    reusing its key are lost (finest-tunes trainer, 2026-12-12).
    """
    store = DispatchStore(Path(home) / "dispatch")
    owners = {record.role for record in store.stale_open_records()}
    if not owners:
        return "GREEN", ""
    counts: dict[str, int] = {}
    try:
        rows = wake_gate_log.blocked_rows(home)
    except OSError:
        return "UNKNOWN", "decision-log/wake-gate.jsonl unreadable; cannot count blocked starts"
    for row in rows:
        ts, owner = row.get("ts"), row.get("owner")
        if isinstance(ts, (int, float)) and now - ts <= window and owner in owners:
            counts[owner] = counts.get(owner, 0) + 1
    if not counts:
        return "GREEN", ""
    owner, n = max(counts.items(), key=lambda kv: kv[1])
    return "RED", f"{owner} has an open dispatch and blocked {n} peer wake start(s) in the last {window / 3600:g} h"


class ObservationFailed(RuntimeError):
    """The source could not tell; the signal is left to age to UNKNOWN."""


def _ci_cause(reading: dict, *, superseded_by: dict | None = None) -> str:
    """Name the Actions run behind a ci reading, so a woken resolver need not re-query GitHub.

    The reader already carries the run's id, commit, url and detail; the signal used to store only
    "RED", so every wake spent calls on ``gh run list`` to learn which commit failed and why. When
    the reader also knows the repository, ask the boundary for the failed job/step before formatting,
    so the cause names the check that broke. Formatting stays in the ci boundary.
    """
    from .ci_watch import cause_line, failed_step
    enriched = dict(reading)
    step = failed_step(enriched)
    if step:
        enriched["step"] = step
    return cause_line(enriched, superseded_by=superseded_by)


def ci(home, *, now: float, read=None, completed=None) -> "str | tuple[str, str] | None":
    """GitHub Actions for the current remote commit: pass GREEN, fail RED, pending falls back to the newest finished run, unknown fails.

    A RED is returned with its cause (``(value, reason)``). A direct pass GREEN carries none, like
    every other producer; a fallback GREEN also carries its cause, because "GREEN" alone does not
    say the pass belongs to an older commit whose successor is still running (2026-12-15: ci read
    GREEN for 2031b14b3 while nine newer commits had no verdict, and nothing recorded that).
    """
    if read is None:
        from .ci_watch import read
    if completed is None:
        from .ci_watch import read_completed as completed
    reading = read(home)
    state = reading["state"]
    if state == "pending":
        # The newest commit has no finished run yet — a run takes ~11 min and pushes land every
        # ~2 min, so this is the normal reading. The monitor did read the world, so publishing the
        # newest *finished* result on the branch beats keeping the standing value fresh: an older
        # RED would otherwise outlive the green run that already superseded it.
        finished = completed(home)
        if finished["state"] == "pass":
            return "GREEN", _ci_cause(finished, superseded_by=reading)
        if finished["state"] == "fail":
            return "RED", _ci_cause(finished, superseded_by=reading)
        # Nothing on the branch has finished (a young branch), or GitHub could not be read: keep the
        # standing result fresh instead of aging to a false UNKNOWN.
        signal_store.refresh(home, "ci", now=now)
        return None
    if state not in ("pass", "fail"):
        # The reader's detail (gh/git error text, or the missing/unfinished run) is the only cause on record.
        raise ObservationFailed(f"CI state {state!r}: {reading.get('detail', 'no detail')}")
    return "GREEN" if state == "pass" else ("RED", _ci_cause(reading))


def tape_lock(home, *, now: float, attempts: int = 5, pause: float = 1.0) -> str:
    """RED only if the plant-wide tape lock stays unobtainable across every attempt.

    A holder is normal and brief; a lock that cannot be taken for the whole
    window is a stuck writer, which blocks every wall, task and tape write.
    """
    import fcntl
    import time
    path = Path(home) / ".seed.lock"
    for attempt in range(attempts):
        with path.open("a+") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return "GREEN"
            except OSError:
                pass
        if attempt + 1 < attempts:
            time.sleep(pause)
    return "RED"


def delivery_requests(home, *, now: float) -> str:
    """RED while a delivery admission outlives its owner or a request is UNKNOWN; GREEN otherwise.

    Without this producer the consumer's heartbeat, which runs only at consume time, lets the
    signal age to UNKNOWN between wakes and re-wakes its resolver on every expiry.
    """
    from . import delivery_requests as requests
    return "RED" if requests.standing_problem(home, now) else "GREEN"


def repo_change(home, *, now: float, **_):
    """System 0 repo-change producer: the site's checkout is its parent directory.

    The producer observes the signal itself (value = newest commit, detail = per-subscriber delta),
    so it returns None here; a failed read observes UNKNOWN with its cause, never GREEN.
    """
    from . import repo_change_signal
    try:
        repo_change_signal.produce(home, Path(home).parent, now=now)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        repo_change_signal.observe_unknown_all(home, str(exc), now=now)
    return None


PLANTS_TMUX_SCOPE = "mishe-tmux-server-plants.scope"


def memory_samples(home, *, now: float, **_) -> str:
    """Append one row per memory reading it can take to the signal sample store.

    The rows are memory PSI avg10, anon memory, charged memory (Cached + Slab, so the
    footprint reads anon beside charged) and the plants tmux scope's current and peak memory.
    Gaps stay gaps: a reading that cannot be taken writes no row for it, and a missing store
    binary raises (the unit fails, the signal ages to UNKNOWN). Nothing is filled or carried.
    """
    from . import memory_reading, signal_samples
    ts_ms = int(now * 1000)
    rows = []
    psi, anon = memory_reading.read_memory()
    charged = memory_reading.read_charged()
    if psi is not None:
        rows.append(signal_samples.format_record(ts_ms, "memory.psi.avg10", "ok", f"{psi:.2f}", "memory-samples"))
    if anon is not None:
        rows.append(signal_samples.format_record(ts_ms, "memory.anon.kib", "ok", str(anon), "memory-samples"))
    if charged is not None:
        rows.append(signal_samples.format_record(ts_ms, "memory.charged.kib", "ok", str(charged), "memory-samples"))
    # PSI says the host is stalling; the largest RSS process says who holds the memory, so a spike is attributable.
    top = memory_reading.top_process_rss()
    if top is not None:
        rows.append(signal_samples.format_record(ts_ms, "memory.rss.top.kib", "ok", str(top[0]), top[1]))
    # The inner plants tmux scope has a hard MemoryMax; sampling its current and peak over time is how a spike gets attributed.
    cur, peak = memory_reading.read_scope_memory(PLANTS_TMUX_SCOPE)
    if cur is not None:
        rows.append(signal_samples.format_record(ts_ms, "memory.scope.plants.current.kib", "ok", str(cur // 1024), "memory-samples"))
    if peak is not None:
        rows.append(signal_samples.format_record(ts_ms, "memory.scope.plants.peak.kib", "ok", str(peak // 1024), "memory-samples"))
    if not rows:
        # No reading at all is no sample: the unit fails and the signal reads UNKNOWN, never a GREEN with nothing taken.
        raise signal_samples.SignalSampleUnknown("no memory reading could be taken: /proc pressure and meminfo unreadable")
    written = signal_samples.append_samples(Path(home) / "samples" / "memory", rows)
    return f"samples={written}"


def footprint(home, *, now: float, **_) -> str:
    """Honest footprint: latest anon and charged memory and PSI avg10 beside each other.

    Reads the sample store over the last 15 minutes. Any of the three missing means no reading: it raises, the unit
    fails and the signal ages to UNKNOWN. Nothing is carried forward from an older sample.
    The value carries no sample age: an age in the text changes every second and rewrites the signal on every run
    (and path-triggers health). Freshness is the signal's observed_at, and a new sample changes the value.
    """
    from . import signal_samples
    since = int((now - 900) * 1000)
    result = signal_samples.read_samples(Path(home) / "samples" / "memory", since_ms=since)
    latest = result.latest_ok(("memory.anon.kib", "memory.charged.kib", "memory.psi.avg10"))
    missing = [n for n in ("memory.anon.kib", "memory.charged.kib", "memory.psi.avg10") if n not in latest]
    if missing:
        raise signal_samples.SignalSampleUnknown(f"no recent sample for {', '.join(missing)}")
    anon_gib = int(latest["memory.anon.kib"][1]) / (1024 * 1024)
    charged_gib = int(latest["memory.charged.kib"][1]) / (1024 * 1024)
    psi = latest["memory.psi.avg10"][1]
    return f"anon={anon_gib:.2f}GiB charged={charged_gib:.2f}GiB psi_avg10={psi}"


def disk_budget(home, *, now: float, **_):
    """GREEN while the disks Mishe needs have room and what it owns is within its limits.

    Every run reclaims unreferenced release worktrees beyond the live set plus the newest eight;
    the 2 GiB tree ceiling is an alarm, not the trigger. An unreadable disk or size raises, so
    the signal ages to UNKNOWN, never GREEN.
    """
    from . import disk_budget as budget
    return budget.run(home, now=now)


BUILTIN = {"disk-budget": disk_budget, "dispatch": dispatch, "blocked-starts": blocked_starts, "ci": ci,
           "tape-lock": tape_lock, "delivery-requests": delivery_requests,
           "memory-samples": memory_samples, "footprint": footprint, "repo-change": repo_change}


def produce(home, name: str, *, now: float, after=None, **kw) -> str | None:
    """Run one builtin and store its reading; return the value.

    A builtin may return ``(value, reason)`` so that a not-OK reading carries its cause: the signal
    stores it, the dossier prints it, and a resolver woken by the edge reads why without re-deriving
    it.

    Builtins run in this process under the same protected host drop-in as declared producers, so
    restore the floor and keep it applied while the builtin works, exactly as :func:`run` does for a
    bounded command. Without it a builtin that outlives the detector's persist window sits at the
    drop-in's 1G and trips `wake-memory-floor` (2026-11-18, delivery-requests). The guard is held
    through the signal write and the caller's ``after`` (post-run arm) for the same reload reason
    as :func:`run` (2026-12-14 17:46Z).
    """
    with _floor_held(home, name):
        result = BUILTIN[name](home, now=now, **kw)
        value, reason = result if isinstance(result, tuple) else (result, "")
        if value is not None:
            signal_store.observe(home, name, value, now=now, source=f"builtin:{name}", reason=reason)
        if after is not None:
            after()
    return value


def load(home, *, python: str, declared=None, register: bool = True) -> list:
    """Declared producers (``producers.json`` unless given); registers their signals.

    ``register=False`` builds the same list without touching the site's registry: an observer
    (``doctor``) must not add watches for a manifest it did not install, or its own next reading
    finds drift it created (2026-11-17: a registry entry for a duty the release did not carry put a
    ``PathChanged`` line into the expected unit while the installed unit had none).
    """
    if declared is None:
        declared = read_json(Path(home) / "producers.json") or []
    found = []
    base = [python, "-m", "mishe_tauftauf", "--home", str(home)]
    for item in declared:
        name = item["name"]
        spec = item.get("signal", {})
        # A declared signal that stays RED or UNKNOWN is re-offered to its subscriber at this interval; without
        # reoffer a standing fault woke its resolver once and then nothing returned it (yielding.py re-offers only
        # signals registered with reoffer).
        if register:
            signal_store.register(home, name, max_age=spec["max_age"], subscribers=spec.get("subscribers", []),
                                  reoffer=spec.get("reoffer", DECLARED_REOFFER_SECONDS),
                                  wake_on=spec.get("wake_on", "change"))
        timeout = item.get("timeout", 120)
        red = ",".join(str(c) for c in item.get("red_codes", [2])) or "none"
        unknown = ",".join(str(c) for c in item.get("unknown_codes", [])) or "none"
        green = ",".join(str(c) for c in item.get("green_codes", [])) or "none"
        if item.get("builtin"):
            command = base + ["produce", name]
        else:
            command = base + ["signal", "run", name, "--timeout", str(timeout), "--red-codes", red,
                              "--unknown-codes", unknown, "--green-codes", green, "--"] + list(item["command"])
        found.append(units.Producer(name=name, command=command, every_seconds=item["every"],
                                    timeout=unit_start_timeout(timeout)))
    return found

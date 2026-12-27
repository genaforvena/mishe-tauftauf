"""Run an engine command to completion within a wall-clock bound.

The engine gets its own process group; on timeout the whole group is killed, so
no descendant outlives the wake. A command that cannot be executed never
started and has no effect; a timeout leaves the effect unknown.

A run may also carry a *progress-aware deadline*: when the soft deadline is
reached and the output file is still growing, the deadline is extended in steps
up to a hard cap, so a wake that is carrying on is not cut mid-work (operator
DM 298902, 2026-11-09). An idle engine (no growth within the idle gap) or the
hard cap ends the run exactly as the plain deadline does. With no hard cap the
behaviour is unchanged.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from . import cgroup_self_text, engine_boundary, proc_table
from .core.dispatch_record import process_group_members
from .engine_errors import EngineNotStarted, EngineTimeout

IDLE_GAP_S = 300.0
"""How long the output may stay unchanged, past the soft deadline, before the run is cut.

Raised from 180 s on 2026-11-28: the inkling-local pub wake wake-pub-1795828299484870481 was cut at
01:49:16Z, 3 s before its auto-compaction summary arrived. The proxy log shows that request sent at
01:46:14Z (104 messages, tool_choice set) and answered at 01:49:13Z with a 13,990-character summary,
about 179 s of silent generation at the normal ~20 tokens/s. Normal turns of ~400 characters take 8-20 s.
A summary larger than about 5k tokens would still exceed 300 s; watch wake-waste for that case.
"""
LOOP_STALL_GAP_S = 120.0
"""Silence allowed once the engine's tool calls are flagged as a loop (``engine_boundary``).

A looping run stops counting as progress when the loop flag is set, so its silence clock is
already running against it. The 600 s ``STALL_GAP_S`` then keeps a repeated call alive for ten
more minutes. 2026-12-19 rust-plan (inkling-2-mini): the same ``sed -i`` ran 134 times from
19:24Z, flagged, and was cut at 19:36:46Z after the 600 s grace. 120 s still outlasts a normal
slow provider turn (the 2026-11-28 summary took ~179 s, but that was not a loop).
"""
STALL_GAP_S = 600.0
"""How long an engine may stay silent *before* the soft deadline before the run is cut.

Past the deadline ``IDLE_GAP_S`` ends a run; before it, a silent engine was tolerated to the
deadline, so a hung engine held the whole soft timeout and released nothing (rust-plan
2026-11-16: last output 19:00:15Z, cut at the 19:26:57Z deadline after the wake had already
finished and verified its work). This bound is deliberately looser than the idle gap: measured
over 22 wake streams on 2026-11-16, the longest silent stretch between counted progress lines
was 20 s median and 178 s worst, against 1602 s for that stall, so a stall is separable from a
slow turn — for an engine that writes its own turns.

Progress here is the same as the idle reader's (heartbeats and thinking deltas do not count),
and a live tool child still defers the cut, because ``_awaiting_tools`` follows parent-pid
links. A wake waiting on an in-process subagent is neither: the omp ``task`` tool is not an OS
child, and its ``tool_execution_update`` lines are heartbeats. So a parent whose scout is still
working — senses 2026-11-17 02:44Z (scout at 80 tool calls), genome 2026-11-17 03:47Z (reviewer
``DutyReview`` at 74 tool calls, 53 requests, 148k tokens, cut at 600 s and its review discarded)
— used to read as silent and be cut at this gap.

A heartbeat now counts as progress when the async job it reports has advanced its counters
(``toolCount``, ``requests``, ``tokens``: ``engine_boundary.job_advanced``), not when the line
merely repeats. Keying on the counters matters: the 2026-11-13 docs wake wrote the same stuck
wait for an hour and was cut at the 3600 s cap, and a frozen job must keep reading as silence —
``durationMs`` and byte growth from a frozen job both advance without work.
"""
TOOL_WAIT_GRACE_S = 600.0
"""How far past the soft deadline a silent wait on a live child may defer the idle cut.

Beyond this a child-wait that prints nothing is cut as idle; the hard cap still bounds all runs.
The grace clock starts at the first post-soft idle check (``idle_cut``), so on the 1800 s soft /
2100 s hard ceiling it cannot fire before the hard cap (1800 + 600 > 2100): a live job or child
wait at the soft deadline reaches the cap first. Measured 2026-12-18..24 in the routing ledger:
0 ``tool_wait_grace`` outcomes in 2,353, and the two high-idle hard caps were both real long
commands the wait was correctly waiting on (discover 14:23 ``timeout 1100``; genome 18:30 full
pytest). Do not shrink the grace to force a cut on those routes; the cap is the intended bound
there (SITE_HOME/analysis/20261224-field-review-hard-caps.md).
"""
POLL_S = 5.0
"""How often a running engine is checked for output growth."""
CGROUP_ROOT = Path("/sys/fs/cgroup")
"""Where the cgroup v2 filesystem is mounted (the wake's own group is found by ``/proc/self/cgroup``)."""


def _kill_group(process: subprocess.Popen) -> None:
    """TERM the whole group, then KILL it if any member is still live.

    The leader exiting does not mean the group is empty: a descendant that
    ignores SIGTERM (or is slow to be scheduled) would survive a wait keyed
    only on the leader, and write its marker after the cut. Poll the
    group's live members from procfs; KILL as soon as grace expires with
    anyone left, return early when group empties.
    """
    for sig, grace in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        if not Path("/proc").is_dir():
            try:
                process.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                pass
            else:
                if sig == signal.SIGTERM:
                    continue
                return
            continue
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            try:
                process.wait(timeout=0)
            except subprocess.TimeoutExpired:
                pass
            if not process_group_members(process.pid):
                return
            time.sleep(0.05)


def _descendants(root: int) -> set[int] | None:
    """Live descendants of ``root`` by parent-pid links, regardless of session; None if unread.

    A child that calls ``setsid`` leaves the engine's process group, so a group
    kill alone does not reach it; its parent link still does. Collect these
    while the root is alive: once the root dies, orphans reparent away.
    An unreadable table yields None, never an empty set.
    """
    children = proc_table.children_by_parent()
    if children is None:
        return None
    found: set[int] = set()
    frontier = [root]
    while frontier:
        for child in children.get(frontier.pop(), []):
            if child not in found:
                found.add(child)
                frontier.append(child)
    return found


# OMP's per-engine worker daemon (``omp __omp_worker_daemon_broker``) and its children start
# lazily (an ``eval`` tool call is enough) and stay alive for the engine's lifetime; they are
# not pending tool calls. Counting one as a live tool child deferred the pre-deadline loop
# stall cut and the post-deadline idle cut for the rest of the wake: the discover wake of
# 2026-12-19 21:21-21:56Z looped 125 identical calls (flagged by engine_boundary), ran to the
# 2100 s hard cap, and its cut detail showed idle_s 297.4, procs 1 (the broker) and
# awaiting_tools true while rust-plan's broker-less stall cut at 600 s worked.
_PERSISTENT_OMP_WORKER = proc_table.persistent_omp_worker


def _awaiting_tools(process: subprocess.Popen) -> bool | None:
    """Whether the engine has a live child, e.g. a background shell job it is waiting on.

    A mind that waits for a tool it started prints nothing meanwhile; that silence is not a
    stall. The hard cap still bounds such a wait, so this only defers the idle cut. Persistent
    OMP infrastructure workers (``__omp_worker_*`` daemons that host no tool, e.g. lsp_mux) and
    their descendants are pruned: they are engine infrastructure, not a tool wait, and would
    otherwise defer every cut until the hard cap. A worker that hosts tools (the daemon broker's
    bash jobs, the js_eval worker's eval calls) is not infrastructure: its children still count
    as a tool wait.

    None when the process table cannot be read: unknown is not "childless". Cutting on an
    unreadable table discarded a live wake's work (genome 2026-11-17 19:04Z: cut at 600 s of
    silence while its bash job was still reported running), so only a confirmed empty tree
    can end a run.
    """
    found = _descendants(process.pid)
    if found is None:
        # One retry: a single failed table read is not evidence of a childless engine, and the
        # read is one cheap `ps`.
        found = _descendants(process.pid)
    if found is None:
        return None
    workers = {pid for pid in found if _PERSISTENT_OMP_WORKER(pid)}
    if not workers:
        return bool(found)
    # A worker is infrastructure only when it cannot be running a tool: the broker hosts bash
    # jobs and the eval worker hosts eval calls, so their children are live tool waits (the
    # lsp_mux worker and its server stay pruned). Review 2026-12-20; live eval child same day.
    infra_roots = {pid for pid in workers if not _hosts_tool(pid)}
    for pid in found:
        if pid in workers:
            continue
        current, seen, infrastructure = pid, set(), False
        while current not in seen:
            seen.add(current)
            parent = proc_table.stat_ppid(current)
            if parent is None:
                break
            if parent in infra_roots:
                infrastructure = True
                break
            if parent == process.pid or parent <= 1:
                break
            current = parent
        if not infrastructure:
            return True
    return False


def _hosts_tool(pid: int) -> bool:
    """Whether an OMP worker's children can be tool work (the broker, the eval worker)."""
    argv = proc_table.cmdline_argv(pid) or []
    return any(name in argv for name in (b"__omp_worker_daemon_broker", b"__omp_worker_js_eval_process"))


def _memory_state(process: subprocess.Popen) -> dict:
    """This run's own cgroup memory and engine-tree size, for a cut's detail.

    A first-output or hard-cap cut names the bound, but not what the wake was holding when
    it fired: on 2026-12-15 the plants slice sat at 15 GiB of its 16 GiB high watermark while
    individual wakes peaked below 1.6 GiB of their 2 GiB cap, so it was unknown whether a
    cut wake was squeezed by shared pressure or was simply idle. Recorded at the cut so the
    next incident carries the measurement.

    ``memory.current``/``memory.peak``/``memory.max`` come from the wake's own cgroup
    (``/proc/self/cgroup``, the unit the engine runs in) and ``procs`` from the same
    parent-pid walk the cut already uses. Every field is best-effort: a missing cgroup file
    or an unreadable process table is omitted, never written as a measured zero.
    """
    detail: dict = {}
    rel = _own_cgroup()
    if rel is not None:
        for field, name in (("mem_mib", "memory.current"), ("mem_peak_mib", "memory.peak"),
                            ("mem_max_mib", "memory.max")):
            text = _read_cgroup_file(rel, name)
            if text is not None and text.isdigit():
                detail[field] = round(int(text) / 1048576, 1)
    tree = _descendants(process.pid)
    if tree is not None:
        detail["procs"] = len(tree)
    return detail


PROC_SELF_CGROUP = Path("/proc/self/cgroup")
"""The running process's cgroup membership; patched in tests, never a deployment setting."""


def _own_cgroup() -> str | None:
    """The cgroup v2 path this process runs in, or None when it cannot be read."""
    try:
        text = PROC_SELF_CGROUP.read_text()
    except OSError:
        return None
    return cgroup_self_text.parse_own_cgroup(text)


def _read_cgroup_file(rel: str, name: str) -> str | None:
    """One field of this process's cgroup, stripped; None when the file is absent or unreadable."""
    try:
        return cgroup_self_text.strip_counter_text(
            (CGROUP_ROOT / cgroup_self_text.relative_cgroup_path(rel) / name).read_text())
    except OSError:
        return None


def _kill_pids(pids: set[int]) -> None:
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            continue


class _ProgressReader:
    """Cumulative bytes of engine output that is progress, read incrementally from the output file.

    Heartbeat lines (see ``HEARTBEAT_PREFIX``) are left out: a mind stuck in a wait on a
    subagent that never returns keeps writing them, and counting them kept the run alive to the
    hard cap (docs wake 2026-11-13, cut at 3600 s). The exception is a heartbeat whose async job
    advanced its own counters (``toolCount``/``requests``/``tokens``): that wait is on a subagent
    that is working, not frozen (genome wake 2026-11-17 03:47Z, cut at 600 s of silence while its
    reviewer was on its 74th tool call). Only complete lines are counted, so a half-written line
    is picked up on the next sample. ``poll`` returns None when there is no file to watch or it
    cannot be read, as the plain size check did.
    """

    def __init__(self, path: Path | None):
        self.path = path
        self.offset = 0
        self.progress = 0
        self.jobs: dict = {}
        self.job_states: dict = {}
        self.job_beats: dict = {}
        self.repeat: dict = {}

    def poll(self) -> int | None:
        if self.path is None:
            return None
        try:
            with open(self.path, "rb") as handle:
                handle.seek(self.offset)
                data = handle.read()
        except OSError:
            return None
        fresh: dict = {}
        progress, consumed = engine_boundary.progress_bytes(data, self.jobs, fresh, self.repeat)
        for job, status in fresh.items():
            self.job_states[job] = status
            if status == 'running':
                self.job_beats[job] = time.monotonic()
        self.offset += consumed
        self.progress += progress
        return self.progress

    def awaiting_job(self, now: float, grace: float) -> bool:
        """Whether any launched job reported running within ``grace`` seconds.

        A wait tool's ``details.jobs`` status is authoritative at the boundary even when the
        job is not an OS descendant of the engine (a harness-backgrounded bash job). Only a new
        heartbeat refreshes a job's beat, so ordinary output cannot pin a finished job; the hard
        cap still bounds a genuinely hung one.
        """
        return any(status == 'running' and now - self.job_beats.get(job, 0) < grace
                   for job, status in self.job_states.items())


def run_bounded(command: list[str], *, env: dict, cwd: Path, timeout: float,
                stdin_from: Path | None = None, stdout_to: Path | None = None, on_start=None,
                hard_timeout: float | None = None, idle_gap: float = IDLE_GAP_S,
                stall_gap: float | None = None,
                first_output_s: float | None = None, first_event: Callable[[], bool] | None = None,
                on_first_output: Callable[[float], None] | None = None,
                stderr_to: Path | None = None) -> int:
    """Run ``command`` under a deadline.

    ``timeout`` is the soft deadline. With ``hard_timeout`` (a total runtime cap) the run may
    continue past it while the output file keeps growing: an engine that is carrying on is not
    cut mid-work. The run ends as a timeout when the output has not grown for ``idle_gap``
    seconds, when it falls silent for ``stall_gap`` seconds before the deadline, or when the
    hard cap is reached. Without ``hard_timeout`` the run is cut exactly at the soft deadline,
    as before.

    ``first_output_s`` bounds the wait for the first output: an engine that has not produced it
    by then is cut as a timeout, so a model that emits nothing cannot hold the wake for the whole
    soft deadline. ``first_event`` is an optional predicate the caller supplies to recognise the
    first meaningful event when byte growth alone is not enough (a stalled provider can write a
    few bytes and then go quiet); without it, any output growth counts.
    The bound is enforced on the progress path (with ``hard_timeout``), which is the wake path;
    A run that asks for the first-output bound goes through the progress loop even when its
    hard cap does not exceed the soft deadline (a candidate capped at or below the soft
    deadline, e.g. novice's 1500s under an 1800s deadline): the plain wait never polls the
    event, so the latency was never recorded and a silent provider held the whole deadline
    (2026-12-14: four yielded novice rows on subq-savant carried no latency while the same
    candidate recorded it on the progress path). With no hard cap above the soft deadline
    the progress loop is given the soft deadline itself as the hard cap, so the run is still
    cut exactly there; callers that pass none of the first-output arguments keep the plain
    fixed-deadline wait unchanged.
    stderr joins stdout by default. ``stderr_to`` retains it in its own file instead, for an
    engine whose stdout is one JSON document that stderr noise would make unreadable.
    """
    stdin = open(stdin_from, "rb") if stdin_from else subprocess.DEVNULL
    stdout = open(stdout_to, "wb") if stdout_to else subprocess.DEVNULL
    stderr = open(stderr_to, "wb") if stderr_to else subprocess.STDOUT
    try:
        try:
            process = subprocess.Popen(command, env=env, cwd=cwd, stdin=stdin, stdout=stdout,
                                       stderr=stderr, start_new_session=True)
        except OSError as exc:
            raise EngineNotStarted(f"{command[0]}: {exc}") from exc
        if on_start is not None:
            on_start(process.pid)
        return wait_bounded(
            process, timeout=timeout, watched=stdout_to, hard_timeout=hard_timeout,
            idle_gap=idle_gap, stall_gap=stall_gap, first_output_s=first_output_s,
            first_event=first_event, on_first_output=on_first_output)
    finally:
        for handle in (stdin, stdout, stderr):
            if hasattr(handle, "close"):
                handle.close()


def wait_bounded(process: subprocess.Popen, *, timeout: float, watched: Path | None = None,
                 hard_timeout: float | None = None, idle_gap: float = IDLE_GAP_S,
                 stall_gap: float | None = None,
                 first_output_s: float | None = None, first_event: Callable[[], bool] | None = None,
                 on_first_output: Callable[[float], None] | None = None) -> int:
    """Wait for an already-started engine process under ``run_bounded``'s deadlines.

    Interactive engines own their stdio and command loop, so they spawn the process
    themselves and call this for the same progress-aware cut, first-output bound and
    process-group cleanup. ``watched`` is the file the owner appends engine events to.
    """
    try:
        wants_first = first_output_s is not None or first_event is not None or on_first_output is not None
        if (hard_timeout is None or hard_timeout <= timeout) and not wants_first:
            try:
                return process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                raise _cut("soft_deadline", f"exceeded {timeout:g}s") from exc
        effective_hard = hard_timeout if (hard_timeout is not None and hard_timeout > timeout) else timeout
        return _run_with_progress(process, timeout=timeout, hard_timeout=effective_hard,
                                  watched=watched, idle_gap=idle_gap,
                                  stall_gap=stall_gap if stall_gap is not None else STALL_GAP_S,
                                  first_output_s=first_output_s, first_event=first_event,
                                  on_first_output=on_first_output)
    except EngineTimeout:
        escaped = _descendants(process.pid)
        _kill_group(process)
        if escaped is not None:      # None: the table was unreadable, nothing to attribute
            _kill_pids(escaped)
        raise
    finally:
        _kill_group(process) if process.poll() is None else None


def _cut(kind: str, message: str, **detail) -> EngineTimeout:
    """The timeout for a run cut at ``kind`` (none is recorded for a clean finish), stamped at the cut.

    ``detail`` is the state that decided the cut, recorded so a later reader can tell why the
    bound that fired was the one that fired.
    """
    return EngineTimeout(message, cut=kind, cut_at=time.time(), detail=detail or None)


def _run_with_progress(process: subprocess.Popen, *, timeout: float, hard_timeout: float,
                       watched: Path | None, idle_gap: float, stall_gap: float = STALL_GAP_S,
                       first_output_s: float | None = None, first_event: Callable[[], bool] | None = None,
                       on_first_output: Callable[[float], None] | None = None) -> int:
    """Wait for the engine, extending the deadline while its output still grows.

    After the soft deadline the engine may continue only while its output grows: it is cut
    when the output has not grown for ``idle_gap`` seconds (``LOOP_STALL_GAP_S`` once the
    tool calls are flagged as a loop, before and after the deadline alike), and never past
    ``hard_timeout``.
    Before it, a run that has produced output is cut after ``stall_gap`` seconds of silence,
    so a hung engine cannot hold the whole soft timeout; a run that has produced no output at
    all is still left to the soft deadline. An idle engine and the hard cap both end the run
    as a timeout.

    With ``first_output_s`` the wait for the first output is bounded too: an engine that has
    not produced it by then is cut as a timeout even before the soft deadline, so a model that
    emits nothing cannot hold the wake for the whole soft timeout.

    The output is sampled every ``POLL_S`` so the last growth is known to within one
    sample, but each bound is enforced at its own moment rather than at the next sample:
    the wait ends exactly at the hard cap, and an idle engine is cut exactly one idle gap
    after its last output. A poll that only decides "still running" can no longer carry
    the run past either bound.
    """
    start = time.monotonic()
    soft_at = start + timeout
    hard_at = start + hard_timeout
    # A cap at or below the soft deadline is not a cap: hard_at is then the deadline itself.
    hard_cap = hard_timeout > timeout
    first_at = start + first_output_s if first_output_s is not None else None
    first_seen = False
    reader = _ProgressReader(watched)
    last_size = reader.poll()
    last_growth = start
    # A silent live child defers the idle cut only TOOL_WAIT_GRACE_S past the moment that
    # wait was first seen, not past the soft deadline: the clock starts when the wait starts.
    # wait_growth is the output position at that moment; any later growth is a different
    # silence, so the next wait starts its own grace instead of inheriting this one.
    wait_start: float | None = None
    wait_growth = 0.0


    def saw_first(size: int | None) -> bool:
        nonlocal first_seen
        if not first_seen:
            first_seen = first_event() if first_event is not None else (size is not None and size > 0)
            if first_seen:
                # Detection time, not provider emission time (the stream carries no timestamp
                # on the provider event): the latency series measures from the engine start
                # this loop already holds, so serial-dispatch queue time never enters it.
                if on_first_output is not None:
                    # Guarded: a consumer's bookkeeping must never fault the run itself.
                    try:
                        on_first_output(round(time.monotonic() - start, 1))
                    except Exception:
                        pass
        return first_seen

    def idle_cut(size: int | None, now: float) -> EngineTimeout | None:
        nonlocal wait_start, wait_growth
        # A silent run with no live child or job wait is an idle_gap cut at once. A live wait
        # defers it only TOOL_WAIT_GRACE_S past its own start; after that it is cut as
        # tool_wait_grace, so the record does not label a wait that was still running as a
        # silent run (witness 2026-12-08 14:50Z: a 326 s wait with live jobs was recorded as
        # idle_gap "no output"). The grace is keyed to the wait's start, not to the soft
        # deadline: a wait that began late in the wake gets its whole grace, and one that has
        # been running since before the deadline does not get 600 s more (2026-12-20: the two
        # retained tool_wait_grace rows were a silent model turn and a 1020 s bash job the wait
        # was correctly waiting on, both cut soft + 600 s).
        awaiting_tools = _awaiting_tools(process)
        awaiting_job = reader.awaiting_job(now, stall_gap)
        looping = bool(reader.repeat.get('looping'))
        state = dict(idle_s=round(now - last_growth, 1), awaiting_tools=awaiting_tools,
                     awaiting_job=awaiting_job, jobs=dict(reader.job_states),
                     looping=looping, **_memory_state(process))
        # A flagged loop's silence is named: its output no longer counts as progress, so the
        # reader can tell a silent loop from a silent engine without opening the stream.
        looped = " (tool loop)" if looping else ""
        if size is None or (awaiting_tools is False and not awaiting_job):
            return _cut("idle_gap", f"exceeded {timeout:g}s (no output for {idle_gap:g}s){looped}",
                        **state)
        if wait_start is None or last_growth > wait_growth:
            wait_start, wait_growth = now, last_growth
        if now >= wait_start + TOOL_WAIT_GRACE_S:
            return _cut("tool_wait_grace", f"exceeded {timeout:g}s (a tool wait ran past its "
                        f"{TOOL_WAIT_GRACE_S:g}s grace; no output growth for {idle_gap:g}s)", **state)
        return None

    def cap_cut(now: float) -> EngineTimeout:
        # The bound at hard_at is a real cap only when one sits above the soft deadline;
        # otherwise hard_at is the deadline, and the run is cut there by the deadline.
        if hard_cap:
            return _cut("hard_cap", f"exceeded {hard_timeout:g}s (hard cap)",
                        idle_s=round(now - last_growth, 1),
                        awaiting_tools=_awaiting_tools(process),
                        awaiting_job=reader.awaiting_job(now, stall_gap),
                        jobs=dict(reader.job_states), **_memory_state(process))
        # The deadline cut records the same state as the cap: the ledger copies these fields,
        # and a row without idle_s cannot tell a wake cut while still producing from one cut
        # after a long silence (all four soft_deadline rows in the live ledger carried none,
        # 2026-12-19, so the biggest slot-seconds consumer could not be read from the ledger).
        return _cut("soft_deadline", f"exceeded {timeout:g}s",
                    idle_s=round(now - last_growth, 1),
                    awaiting_tools=_awaiting_tools(process),
                    awaiting_job=reader.awaiting_job(now, stall_gap),
                    jobs=dict(reader.job_states), **_memory_state(process))


    while True:
        now = time.monotonic()
        if now >= hard_at:
            raise cap_cut(now)
        size = reader.poll()
        if size is not None and last_size is not None and size > last_size:
            last_size = size
            last_growth = now
        if first_at is not None and not first_seen and now < first_at:
            saw_first(size)
        if first_at is not None and now >= first_at and not saw_first(size):
            raise _cut("first_output", f"no first output within {first_output_s:g}s",
                       elapsed_s=round(now - start, 1), stream_bytes=size,
                       awaiting_tools=_awaiting_tools(process), **_memory_state(process))
        if now < soft_at:
            # A run that has produced output and then falls silent is stalled even before the soft
            # deadline. Cut it ``stall_gap`` seconds after its last growth rather than at the
            # deadline: a hung engine otherwise holds the dispatch slot for the whole soft timeout
            # invisible (rust-plan 2026-11-16: last output 19:00:15Z, cut at the 19:26:57Z soft
            # deadline after the wake had already finished and verified its own work). A live tool
            # child still defers the cut, exactly as it does past the deadline, so a mind that is
            # silently waiting on a background job is not cut; and a run with no output at all is
            # left to the first-output bound and the soft deadline, unchanged.
            # Only a confirmed childless tree ends the run: an unreadable process table is
            # UNKNOWN, and acting on it cut a live wake at 600 s of silence (genome 2026-11-17
            # 19:04Z) while its bash job was still reported running. The soft deadline and the
            # hard cap still bound an engine whose children cannot be read.
            # A wait tool's job state defers the cut too: a backgrounded bash job is not an OS
            # descendant, so _awaiting_tools alone cannot see it (genome 2026-11-17 19:04Z).
            # A flagged tool loop gets the shorter LOOP_STALL_GAP_S: its output no longer counts
            # as progress, so the silence it accrues is not a slow turn to wait out.
            gap = min(stall_gap, LOOP_STALL_GAP_S) if reader.repeat.get('looping') else stall_gap
            # Output already on disk at the first poll was produced before the loop's first
            # timestamp (last_growth stays == start), and must still count as "has produced
            # output": otherwise a child that speaks and then hangs is left to the soft
            # deadline instead of being cut at stall_gap (release 50d0d75f check failure).
            produced = last_growth > start or (last_size or 0) > 0
            if produced and now - last_growth >= gap:
                awaiting = _awaiting_tools(process) is True or reader.awaiting_job(now, stall_gap)
                if not awaiting and _awaiting_tools(process) is False:
                    code = process.poll()
                    if code is not None:
                        return code
                    looped = " (tool loop)" if gap < stall_gap else ""
                    raise _cut("stall", f"silent {gap:g}s before the {timeout:g}s deadline (no live child){looped}",
                               idle_s=round(now - last_growth, 1), **_memory_state(process))
                # The wait was first seen before the deadline: start its grace clock now, not
                # when the soft deadline first reaches idle_cut(). Otherwise a wait that began
                # early gets the whole grace after the deadline and runs to the hard cap when
                # that sits less than the grace above the deadline (witness 2026-12-27 08:33Z:
                # a running release advance, wait_start never set until 08:56Z, cut at the
                # 09:02Z hard cap instead of the 08:56Z soft deadline).
                if wait_start is None or last_growth > wait_growth:
                    wait_start, wait_growth = now, last_growth
                boundary = now + POLL_S
            elif produced:
                boundary = last_growth + gap
            else:
                boundary = soft_at
        else:
            # A flagged tool loop past the deadline gets the same short gap as before it: at the
            # plain IDLE_GAP_S it keeps a dispatch slot 300 s on silence that no longer counts as
            # progress (measured 2026-12-20 from the retained streams: all 7 flagged cuts of the
            # last 7 days, 2 hard_cap and 5 stall, had zero counted progress after the flag, and
            # one hard cap held promotion 2108aec064ee's fence for 35 min).
            gap = min(idle_gap, LOOP_STALL_GAP_S) if reader.repeat.get('looping') else idle_gap
            if size is None or now - last_growth >= gap:
                cut = idle_cut(size, now)
                if cut is not None:
                    raise cut
                # No cut: a live wait is deferring it. The silence clock keeps running (a reset
                # here made every post-deadline cap report idle_s under one idle gap: discover
                # 2026-12-19 21:56Z, 29+ minutes of a flagged loop, idle_s 297.4, read by
                # checks/wake-waste.py as "busy at cutoff"); only the recheck moves forward.
                boundary = now + gap
            else:
                boundary = last_growth + gap
        if first_at is not None and not first_seen:
            boundary = min(boundary, first_at)
        target = min(boundary, hard_at)
        # Wake at the earlier of the next boundary and the next sample, so growth is seen
        # promptly and no bound is passed unnoticed.
        wait = min(POLL_S, target - now)
        if wait > 0:
            try:
                return process.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                pass
        else:
            code = process.poll()
            if code is not None:
                return code
        now = time.monotonic()
        size = reader.poll()
        if size is not None and last_size is not None and size > last_size:
            last_size = size
            last_growth = now
        if first_at is not None and not first_seen:
            saw_first(size)
        if now >= hard_at:
            raise cap_cut(now)
        if first_at is not None and now >= first_at and not saw_first(size):
            raise _cut("first_output", f"no first output within {first_output_s:g}s",
                       elapsed_s=round(now - start, 1), stream_bytes=size,
                       awaiting_tools=_awaiting_tools(process), **_memory_state(process))
        if now >= soft_at:
            tail_gap = min(idle_gap, LOOP_STALL_GAP_S) if reader.repeat.get('looping') else idle_gap
            if size is None or now - last_growth >= tail_gap:
                cut = idle_cut(size, now)
                if cut is not None:
                    raise cut
                # Same as above: a deferred check must not stop the silence clock.
                boundary = now + tail_gap

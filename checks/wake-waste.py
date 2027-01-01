#!/usr/bin/env python3
"""Detector: wakes discarded by a timeout or missing yield.

A wake that ends by timeout or without a yield loses its recorded hand-back and may leave work to
reconcile. This reports the retained two-hour history; it does not assert that later reconciliation is
still owed. It reads the engine routing ledger and retained streams. A timeout, a megabyte of output
without a yield, or a short OMP or Codex stream showing a completed tool without a yield can make the
check RED. The message rolls these cases up per engine/model/account. Known terminal OpenCode Go errors,
a withdrawn-model dead start (``omp`` wrote no events at all), and a spent Codex quota label
no-yield cases.
For each candidate the message also carries every distinct router cool-off scope, duration and
repeat count recorded in the window when the ledger has them: a reader can tell whether a bad
candidate was cooled for every role or only for the roles that failed, and a newest global cool
does not hide earlier role-only cools in the same window (2026-12-15: two role-scoped hard caps
followed by one global no-yield cool read as ``cooled all roles`` alone).
A hard cap is named with the background job its last ``wait`` heartbeat still
reported running, when the retained stream shows one: that cap is the bound
working over a live job, not a hung engine, and a reader does not have to open
the transcript to tell them apart. When that job's own command label is a
``mishe yield`` invocation, the cap is named as a backgrounded yield instead:
the bash tool moved the wake's hand-back into the background and the engine was
cut while the model polled ``wait`` for it (2026-12-21 00:26Z rust-plan), so the
yield receipt never settled and the cap is a lost hand-back, not live work.
A guard or cgroup kill ends a wake before it writes an outcome row, so the ledger
holds only its select start. Such a select-only start older than 40 min is RED,
named with its role and guard archive reason when present
(2026-12-17: 78 starts survived only as select rows through the guard trip), and
stays counted for 24 h so a kill does not silently age out to GREEN at 2 h
(2026-12-23 03:17Z: the guard killed four wakes; RED at 03:44-05:12Z, GREEN at
05:22Z with the last start still unreconciled).
A start whose role still runs (an open dispatch record, or a held role run lock)
is not a kill and is skipped: a wake cut at the 4200 s hard cap has no outcome row
for up to 70 minutes (2026-12-22 15:40Z: a genome wake named killed while running).
The declared event names the newest arrival, not the whole window: an older discard aging out leaves
the event alone while the reading stays RED, so expiry does not wake a subscriber on its own.

Exit: 0 GREEN, 2 RED (a timeout, or a discarded wake), 3 UNKNOWN (missing or malformed ledger or stream evidence).
"""
import argparse
import calendar
import hashlib
import json
import fcntl
import os
import re
import stat
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import units as unit_text
from mishe_tauftauf.coverage_event import EVENT_MARK
from mishe_tauftauf.engine_boundary import background_left_running, tool_loop_summary
from mishe_tauftauf.codex_text import raw_auth_error
from mishe_tauftauf.engine_codex import AUTH_MARKERS, EFFECT_ITEM_TYPES, spent_quota_after_effect
from mishe_tauftauf.engine_process import POLL_S
from mishe_tauftauf.router_text import (opencode_go_terminal_error, stream_events,
                                       terminal_error_label, unresolved_model_error)


WINDOW_S = 2 * 3600
MIN_STREAM_BYTES = 1_000_000
BUSY_IDLE_S = 6 * POLL_S
"""At or above this idle_s a cut counts as quiet at the bound, not still producing.

Output is sampled every ``POLL_S`` (5 s), and ``idle_s`` records seconds since the output last grew.
Six samples (30 s) cover the normal gap between counted progress lines (median 20 s in the
2026-11-16 measurement, see ``engine_process.STALL_GAP_S``), so below it the wake was still turning
over when the bound hit; at or above it the output had stopped before the ceiling. A cap cut at
idle 84.2 s (pub tokenrouter 2026-12-20 09:41:21Z, no live process) or 297.4 s is not "busy at
cutoff": the old 300 s boundary treated everything under the watchdog's idle gap as busy and hid
that split (analysis/hard-cap-busy-20261220.md: 11 of 48 hard caps had 31.5-298.4 s idle).
A soft deadline records idle_s too (engine_process.cap_cut), so the same threshold reads the
deadline's shape: witness 2026-12-19 05:14Z was cut at its 1800 s deadline with idle 9.8 s, still
producing, while a deadline reached after minutes of silence is a quiet engine out of time.
"""

SELECT_ONLY_MIN_S = 40 * 60
"""A selected wake older than this with no outcome row was killed before it could report.

The engine hard cap is 2100 s and the wake horizon is 35 min, so a selected wake this old
without a yield or an outcome row cannot be a live run; a guard or cgroup kill suppresses both."""

RECURRENCE_S = 24 * 3600
"""The repeat window named beside a candidate in the 2 h message.

The 2 h window keeps one incident at a time (that is what an arrival edge is), but it cannot
tell a candidate that lost one wake from one that has lost eight in a day: on 2026-12-13 the
muse-ember free candidate had 8 first-output cuts across 7 roles in 24 h and every row read
"repeat 1", because the router's timeout count is cleared by the next successful yield. Counted
from the same ledger rows over a longer window, so it adds context and never changes the RED.
"""

SELECT_ONLY_MAX_S = 24 * 3600
"""How long a receiptless select-only start stays counted after its select.

A guard kill leaves no outcome row, so nothing ever resolves a select-only start: the 2 h
window expiry was a silent GREEN. 2026-12-23 03:17:28Z the containment guard killed four live
wakes (pub, speaker, witness, genome) with "external sentinel missing/stale/failed"; wake-waste
named them RED from 03:44Z to 05:12Z, then at 05:22Z the last start aged past 2 h and the check
read GREEN while the same four kills were still unreconciled. Retention matches the 24 h
recurrence window so a killed wake stays visible for a day; past that the historical backlog
(which predates this detector) would hold the check RED forever."""

RETRIED_AFTER_TIMEOUT_S = 60
"""How soon after a timeout row a receipt can exist and still be the timeout's own.

Measured 2026-12-22: senses' first-output timeout at 10:40:54Z was retried on another
candidate and settled at 11:01:12Z (20 min later), system1's at 10:41:55Z (1 min) and
docs' at 10:45:56Z (5 min). A receipt stamped after the row is the retry's settled
wake under the same key, so the row is a timeout that was recovered, not a hand-back
lost after the wake had already yielded; only a receipt at or before the row (plus
this slack for clock order between the two writes) is the runner's settle of that run.
A later ``yielded`` outcome row under the same wake decides it too: a first-output
fallthrough can yield inside the slack (2027-01-01 19:36Z senses: 50 s), and that
receipt is the retry's (``retried_timeouts``).
"""


def decode(line):
    try:
        ev = json.loads(line)
        at = calendar.timegm(time.strptime(ev["at"], "%Y-%m-%dT%H:%M:%SZ"))
        return {"event": ev["event"], "outcome": str(ev.get("outcome", "")), "reason": str(ev.get("reason", "")),
                "cut": ev.get("cut"),
                "role": ev.get("role", "?"), "key": ev.get("key", "?"), "wake": ev.get("wake", ""), "at": at,
                "scope": ev.get("scope"), "cool_off_s": ev.get("cool_off_s"), "repeats": ev.get("repeats"),
                "first_output_s": ev.get("first_output_s"), "idle_s": ev.get("idle_s"),
                "local_startup": ev.get("local_startup") is True}
    except (ValueError, KeyError, TypeError):
        return None


def recovery_note(ev):
    """Router cool-off recorded with a discard: scope, duration, repeat count and end time, or empty."""
    if ev.get("local_startup") is True:
        return "local startup (no cool-off)"
    scope = ev.get("scope")
    off = ev.get("cool_off_s")
    if scope not in ("role", "all", "account") or isinstance(off, bool) or not isinstance(off, (int, float)) or off <= 0:
        return ""
    who = "all roles" if scope == "all" else f"role {ev.get('role', '?')}" if scope == "role" else "account"
    note = f"cooled {who} for {off:g}s"
    repeats = ev.get("repeats")
    if isinstance(repeats, int) and not isinstance(repeats, bool) and repeats > 0:
        note += f" (repeat {repeats})"
    at = ev.get("at")
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        # The outcome row's cool_off_s is the span persisted from that moment, so the reader can
        # tell whether the route is still cooling or already eligible without opening routing-state.
        note += f" until {time.strftime('%H:%MZ', time.gmtime(at + off))}"
    return note


def _is_loss(ev, home):
    """Whether one non-yielded outcome row is a loss under evaluate's test.

    A timeout always counts. A no-yield counts only with work evidence: a stream at
    least MIN_STREAM_BYTES, or a shorter one with a completed tool (``short_stream_work``).
    A short no-yield stream without work, or with incomplete evidence, is not a loss
    (evaluate ignores it or reports it UNKNOWN-unclassified); counting it beside the
    2 h window would inflate the recurrence beside the count it qualifies.
    """
    if ev["outcome"].startswith(("timeout", "terminated")):
        return True, None, 0
    try:
        stream, size = stream_size(home, ev["wake"])
    except OSError:
        return False, None, 0
    if size >= MIN_STREAM_BYTES:
        return True, stream, size
    try:
        worked = short_stream_work(stream, ev["key"])
    except OSError:
        worked = None
    return bool(worked), (stream if worked else None), size


def recurrence_note(events, key, now, home):
    """Losses on ``key`` over RECURRENCE_S beside the 2 h count, or empty when there is one.

    Same rows and the same loss test as the 2 h window (``_is_loss``), only a longer
    window: a timeout, or a no-yield with work evidence, counts. It names how many
    roles they hit, how many outcomes the losses are out of, and the breakdown by
    cause class (``classify``), the classes a reader compares against the 2 h
    cool-off scope. The outcome total is what tells a burst from a bad candidate:
    on 2026-12-14 muse-ember read "11 losses" with no basis beside it while 600
    wakes in the same day yielded on it, so the reading looked like a dead route
    rather than a 2% start-stall rate. The class breakdown tells a repeating
    single cause (2026-12-15: 29 losses collapsed into one line per candidate,
    the distinct classes invisible) from a scatter of unrelated cuts.
    ``home`` is needed for the short-stream work test, so the recurrence cannot
    be read from ledger rows alone. Classes are the ledger-only ``classify``
    reading; stream-refined causes (schema-rejected, backgrounded) are not
    re-derived over 24 h.
    """
    losses, roles, outcomes = 0, set(), 0
    classes = defaultdict(int)
    for ev in events:
        if ev is None or ev["event"] != "outcome" or ev["key"] != key:
            continue
        if not 0 <= now - ev["at"] <= RECURRENCE_S:
            continue
        outcomes += 1
        if ev["outcome"] == "yielded":
            continue
        is_loss, _, _ = _is_loss(ev, home)
        if not is_loss:
            continue
        losses += 1
        roles.add(ev["role"])
        classes[classify(ev)] += 1
    if losses < 2:
        return ""
    note = (f"; {losses} loss(es) of {outcomes} outcome(s) in {RECURRENCE_S // 3600} h "
            f"across {len(roles)} role(s)")
    breakdown = ", ".join(f"{n}x {c}" for c, n in
                          sorted(classes.items(), key=lambda kv: (-kv[1], kv[0])))
    return f"{note}; classes: {breakdown}"


TAIL_BYTES = 2 * 1024 * 1024


def ended_without_yield(stream):
    """Whether the stream's last event is the engine's own end-of-run marker.

    A wake can lose its receipt in two unrelated ways: the engine was cut mid-run (a
    timeout, a crash, a provider error), or the engine finished its turn normally and
    the model simply never called yield. Only the first is an execution fault; the
    second is a turn-completion failure, and 2026-12-11 both muse-ember no-yield
    wakes (steward 01:57Z, docs 00:44Z) ended in ``agent_end`` with the last
    assistant ``stopReason: stop`` after a normal checkpoint message. The stream is
    tens of megabytes, so only a bounded tail is read: a last event outside it stays
    unlabelled rather than guessed.
    """
    with stream.open("rb") as handle:
        end = handle.seek(0, 2)
        start = max(0, end - TAIL_BYTES)
        handle.seek(start - 1 if start else 0)
        starts_inside_line = start and handle.read(1) != b"\n"
        tail = handle.read(end - start)
    lines = tail.split(b"\n")
    if starts_inside_line:
        lines = lines[1:]
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        return event.get("type") in ("agent_end", "turn.completed")
    return None


CONTAINMENT_STATE = Path("/var/lib/mishe-containment")
"""The host containment guard's state directory (trip and emergency archives).

Read-only and optional: on a host without the guard the directory is absent and
no discard is attributed to it."""
HORIZON_S = 4200
"""The site's outer wake horizon, the attempt window when the wake carries no smaller bound."""
GUARD_SLACK_S = 120
"""Settling slack around a trip time, the same grace running_candidates allows a select."""


def containment_stop(home, wake, at, *, state=None, ended=None):
    """The guard stop that killed this wake, or None.

    ``host_containment.stop`` writes ``1`` to mishe-plants.slice's ``cgroup.kill``: every unit in the
    slice dies at once with SIGKILL, so the wake can never record an outcome row or a yield receipt.
    The guard archives the reason in ``tripped-<ns>.json`` (and ``emergency`` for its independent
    latch) when it trips. 2026-12-13: the Dec 12 06:28:51 and Dec 13 02:05:20 mass kills are the
    guard tripping on a timed-out /var/tmp filesystem probe ("host filesystem probe unavailable"),
    and 80 of 99 never-closed selects have a trip inside their lifetime.

    A trip is attributed only when its own timestamp falls inside this wake's attempt window,
    ``[work start - grace, ended + grace]``. For a select-only start with no outcome row the window
    runs to the site's outer horizon, ``work start + horizon + grace``. When the wake already wrote
    an outcome row (``ended`` is that time), a trip after the outcome cannot have caused it: the
    2026-12-26 06:23 sentinel-restart trip fell 66 min after the docs 05:17 no-yield outcome but
    still inside its 4200 s horizon, overwriting the recorded malformed-tool-call cause. Missing or
    unreadable archives return None: the discard keeps its unclassified cause rather than being
    attributed on a guess.
    """
    if not isinstance(wake, str) or not wake or Path(wake).name != wake:
        return None
    wakes = Path(home) / "wakes"
    start = None
    try:
        record = json.loads((wakes / f"{wake}.work-start.json").read_text())
        start = record.get("started_at") if isinstance(record, dict) else None
    except (OSError, ValueError):
        start = None
    if not isinstance(start, (int, float)) or isinstance(start, bool):
        start = at
    window = HORIZON_S
    upper = ended if isinstance(ended, (int, float)) and not isinstance(ended, bool) else start + window
    state = CONTAINMENT_STATE if state is None else state
    for path in sorted(state.glob("tripped-*.json")) + ([state / "emergency"] if (state / "emergency").exists() else []):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        when = record.get("at") if isinstance(record, dict) else None
        if not isinstance(when, (int, float)) or isinstance(when, bool):
            continue
        if start - GUARD_SLACK_S <= when <= upper + GUARD_SLACK_S:
            reason = record.get("reason") if isinstance(record, dict) else None
            return reason if isinstance(reason, str) and reason else "guard tripped"
    return None


UNIT_TIMEOUT_MARK = "start operation timed out"
RECONCILED_MARK = "reconciled (reconciled by "


def reconciled_after(role, key, at, now, *, run=None, wakes=None):
    """The later wake whose journal line says it reconciled this select-only start, or None.

    A lost wake's effect is written reconciled only into the dispatch record, which the next
    wake of the role overwrites; the routing ledger never gets an outcome row for the lost
    key, so a select-only start stayed RED for the full 24 h after the role's next wake had
    already reconciled it (2026-12-23 pub: killed by TimeoutStartSec at 17:38Z, reconciled at
    18:05Z by wake-pub-1798048328681006088). The unit journal keeps ``wake <role>:
    reconciled (reconciled by <key>)`` and that wake's prompt names the earlier key under
    ``## RECONCILE FIRST``; both must agree. Any missing or unreadable journal/prompt
    evidence leaves the start counted (fail closed, not GREEN on a guess).
    """
    if not isinstance(role, str) or not role or role == "?":
        return None
    unit = f"mishe-wake@{role}.service"
    runner = run if run is not None else run_journal
    try:
        result = runner(["-u", unit, "--since", f"@{int(at)}", "--until", f"@{int(now)}",
                         "-o", "short-unix", "--no-pager"])
    except (OSError, ValueError, TypeError):
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    root = Path(wakes) if wakes is not None else None
    mark = f"wake {role}: {RECONCILED_MARK}"
    for line in (result.stdout or "").splitlines():
        if mark not in line:
            continue
        try:
            when = float(line.split(None, 1)[0])
        except (ValueError, IndexError):
            continue
        if not at <= when <= now:
            continue
        reconciler = line.split(mark, 1)[1].split(")", 1)[0].strip()
        if not reconciler or root is None:
            continue
        try:
            with (root / f"{reconciler}.prompt.md").open("r", errors="replace") as handle:
                head = handle.read(65536)
        except OSError:
            continue
        if f"An earlier wake ({key}," in head:
            return reconciler
    return None


def reconcile_attempt_reconciled(role, key, at, now, *, run=None, wakes=None):
    """Whether a killed reconcile attempt's open record was reconciled by a later wake.

    A wake started while the role's dispatch record is still STARTED/UNKNOWN is a
    reconciliation attempt for that record's earlier key. It writes its own wake files and
    gate start row under a fresh key, which never enters the dispatch record (``_reconcile``
    keeps the old key), so no later prompt names the attempt's key; the next wake's journal
    and prompt name the original key. Without this, a guard-killed attempt (2026-12-26 02:24Z
    senses/rust-plan/genome after the 01:55Z trip) stayed a select-only RED for the 24 h
    retention even though the 02:57-03:09Z wakes reconciled its open record. Fail closed:
    both the attempt's RECONCILE FIRST prompt naming the earlier key and that earlier key's
    later reconciliation evidence are required.
    """
    if not isinstance(role, str) or not role or role == "?":
        return None
    root = Path(wakes) if wakes is not None else None
    if root is None:
        return None
    try:
        with (root / f"{key}.prompt.md").open("r", errors="replace") as handle:
            head = handle.read(65536)
    except OSError:
        return None
    if "## RECONCILE FIRST" not in head:
        return None
    match = re.search(r"An earlier wake \(([^,\s]+),", head)
    if match is None:
        return None
    return reconciled_after(role, match.group(1), at, now, run=run, wakes=wakes)


def run_journal(args):
    return subprocess.run(["journalctl", "--user", *args], capture_output=True, text=True,
                          errors="replace", timeout=30)


def unit_timeout(role, at, *, run=None):
    """The systemd start timeout that killed this wake's unit, or None.

    A wake whose start waited in the dispatch queue or out a chain of promotion holds
    spends the unit's ``TimeoutStartSec`` from the unit start, not from its ledger
    ``select``: 2026-12-23 pub started at 16:03:19Z, selected at 17:19:23Z and systemd
    logged "mishe-wake@pub.service: start operation timed out. Terminating." at 17:38:20Z
    (95 min = ``units.WAKE_START_TIMEOUT``), killing it mid-wake with no outcome row.
    The guard archive is absent for such a kill, so without this evidence the start is
    named "killed before reporting; guard archive absent or unreadable", which invites a
    hunt for a guard trip that never happened.

    Only a timeout line inside ``[at - slack, at + WAKE_START_TIMEOUT + slack]`` is
    attributed, so a later unit's timeout is never borrowed. ``run`` is the journal
    runner (args -> CompletedProcess), injectable for tests.
    """
    if not isinstance(role, str) or not role or role == "?":
        return None
    unit = f"mishe-wake@{role}.service"
    runner = run if run is not None else run_journal
    try:
        result = runner(["-u", unit, "--since", f"@{int(at - GUARD_SLACK_S)}",
                         "--until", f"@{int(at + unit_text.WAKE_START_TIMEOUT + GUARD_SLACK_S)}",
                         "-o", "short-unix", "--no-pager"])
    except (OSError, ValueError, TypeError):
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    for line in (result.stdout or "").splitlines():
        if UNIT_TIMEOUT_MARK not in line:
            continue
        try:
            when = float(line.split(None, 1)[0])
        except (ValueError, IndexError):
            continue
        if at - GUARD_SLACK_S <= when <= at + unit_text.WAKE_START_TIMEOUT + GUARD_SLACK_S:
            return f"unit {unit} hit TimeoutStartSec ({unit_text.WAKE_START_TIMEOUT // 60} min) and was terminated"
    return None



def wake_still_running(home, role, *, key=None, dispatch_dir=None) -> bool:
    """Whether a wake of ``role`` still runs: an open dispatch record, or its role run lock held.

    The dispatch record of a role that is running right now is ``started`` (or ``unknown`` after
    an engine exception), and the process holds ``.dispatch.run-<role>`` for the whole run. An
    unreadable record or lock is not evidence of a kill either: fail toward "may be running" and
    let the outcome row or the guard archive decide, rather than naming a live wake killed
    (2026-12-22 15:40Z: a 53-min genome wake was named killed with "guard archive absent").

    When ``key`` names the receiptless wake being examined, a started record for a different
    wake key shows another wake of the role runs, not this one: it must not hide this kill
    (2026-12-23: a stale pub select-only start oscillated 4<->5 depending on whether the next
    pub wake happened to be running). The caller also bounds the wait by the wake's own ceiling.
    """
    if not isinstance(role, str) or not role or role == "?":
        return False
    root = Path(dispatch_dir) if dispatch_dir is not None else Path(home) / "dispatch"
    try:
        record = json.loads((root / f"{role}.json").read_text())
    except (OSError, ValueError):
        record = None
    if isinstance(record, dict) and record.get("state") in ("started", "unknown"):
        rec_key = record.get("key")
        if key is not None and isinstance(rec_key, str) and rec_key and rec_key != key:
            return False
        return True
    try:
        handle = (root / f".dispatch.run-{role}").open("a+")
    except FileNotFoundError:
        # No dispatch directory (or no run-lock parent) means no wake holds a run lock here.
        return False
    except OSError:
        # An existing lock path that cannot be opened is unreadable evidence, not a kill.
        return True
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        handle.close()


def select_only_starts(home, events, now, *, state=None, journal=None):
    """Select-only starts 40 min to 24 h old, newest first, or None unreadable.

    A guard or cgroup kill suppresses the outcome row as well as the yield receipt, so the wake
    exists only as a ``work-start`` file and a ledger ``select`` event (2026-12-17: 78 such starts
    through the guard trip were invisible to this check). A selected wake with an outcome row is
    that row's business; one with a yield receipt is closed; one that wrote its ``work`` record
    reported and exited without yielding (e.g. "waiting (no routed model available)"), so it was
    not killed mid-run (2026-12-20: eleven provider-429 waits named as guard-less kills); one
    younger than 40 min may still run, and so may one whose role still holds its dispatch or run
    lock (``wake_still_running``): a wake cut at the 4200 s hard cap has no outcome row for 70 min.
    That role-running skip is bounded by the wake's own ``ceiling_s`` (select row, else
    ``HORIZON_S``) plus settle slack: past its attempt ceiling a wake cannot still be running,
    and the role's dispatch record or run lock may belong to a later wake of the same role.

    The age is the time since the ledger's ``select``, not since the work-start ``started_at``:
    that field is the admission clock the wake key was minted from (work_receipts.begin);
    historical records kept the CLI-startup request clock there, read before a start may queue for
    a dispatch slot, so it can precede the run by half an hour (2026-12-22 15:25Z genome:
    started_at 14:56:54Z, select 15:25:15Z) and age a live wake past the bound (DM #317004).
    A start whose unit hit its ``TimeoutStartSec`` (``unit_timeout``) is named with that
    instead of a guard-less kill: on 2026-12-23 pub spent 76 min queued for a slot and was
    terminated by systemd mid-wake, with no guard archive because no guard trip happened.
    """
    wakes = Path(home) / "wakes"
    if not wakes.is_dir():
        return []
    selected, ended = {}, set()
    for ev in events:
        if ev is None:
            continue
        wake = ev.get("wake")
        if not isinstance(wake, str) or not wake:
            continue
        if ev["event"] == "select":
            at = ev.get("at")
            if isinstance(at, (int, float)) and not isinstance(at, bool):
                ceiling = ev.get("ceiling_s")
                if not isinstance(ceiling, (int, float)) or isinstance(ceiling, bool) or ceiling <= 0:
                    ceiling = None
                prior = selected.get(wake)
                if prior is None or prior[0] is None or at < prior[0]:
                    selected[wake] = (at, ceiling)
                elif at == prior[0] and prior[1] is None:
                    selected[wake] = (at, ceiling)
            else:
                selected.setdefault(wake, (None, None))
        elif ev["event"] == "outcome":
            ended.add(wake)
    found = []
    try:
        entries = list(os.scandir(wakes))
    except OSError:
        return None
    for entry in entries:
        name = entry.name
        if not name.endswith(".work-start.json"):
            continue
        key = name[:-len(".work-start.json")]
        if key not in selected or key in ended:
            continue
        if (wakes / f"{key}.yield.json").is_file():
            continue
        if (wakes / f"{key}.work.json").is_file():
            continue
        try:
            record = json.loads((wakes / name).read_text())
        except (OSError, ValueError):
            record = None
        start, ceiling = selected[key]
        if start is None:
            start = record.get("started_at") if isinstance(record, dict) else None
        if not isinstance(start, (int, float)) or isinstance(start, bool):
            try:
                start = entry.stat().st_mtime
            except OSError:
                continue
        age = now - start
        if not SELECT_ONLY_MIN_S <= age <= SELECT_ONLY_MAX_S:
            continue
        role = record.get("role") if isinstance(record, dict) else None
        if not isinstance(role, str) or not role:
            role = "?"
        stopped = containment_stop(home, key, start, state=state)
        # A wake cannot still be running past its own attempt ceiling plus settle slack. The
        # role-wide dispatch record or run lock may belong to a later wake of the same role;
        # using it past that bound hid an old receiptless start whenever the role happened to
        # be busy again (2026-12-23 pub select-only start read 4 or 5 depending on the next
        # pub wake), and a stale "started" record hid a kill for the full 24 h retention.
        ceiling_s = ceiling if ceiling is not None else HORIZON_S
        may_still_run = age <= ceiling_s + GUARD_SLACK_S
        if not stopped and may_still_run and wake_still_running(home, role, key=key):
            continue
        if reconciled_after(role, key, start, now, run=journal, wakes=wakes):
            # The role's next wake already reconciled this lost effect; it is not owed.
            # This applies to guard-stopped starts too: the guard explains the kill, not
            # whether the next wake has since recovered the unknown effect.
            continue
        if reconcile_attempt_reconciled(role, key, start, now, run=journal, wakes=wakes):
            # This start was itself a reconciliation attempt for an earlier open record;
            # its own key never entered dispatch, and the next wake reconciled that record.
            continue
        timed_out = None if stopped else unit_timeout(role, start, run=journal)
        cause = (f"stopped by the containment guard ({stopped})" if stopped
                 else timed_out if timed_out
                 else "no outcome row (killed before reporting; guard archive absent or unreadable)")
        found.append({"wake": key, "role": role, "start": start, "age": age, "cause": cause})
    found.sort(key=lambda c: c["start"], reverse=True)
    return found


def classify(ev):
    """Short cause class for a retained timeout or discarded wake."""
    if ev.get("yield_receipt"):
        return "timeout after yield receipt"
    # Timeout rows now carry the exact EngineTimeout boundary. Keep reason parsing below for
    # historical rows and unknown future cut values.
    cut_classes = {
        "hard_cap": "hard cap",
        "stall": "silent stall",
        "idle_gap": "no output",
        "first_output": "no first output",
        "tool_wait_grace": "tool wait past grace",
        "soft_deadline": "soft deadline",
    }
    cut = ev.get("cut")
    cut_class = cut_classes.get(cut) if isinstance(cut, str) else None
    if cut_class:
        return cut_class
    reason = ev["reason"]
    if "no first output" in reason:
        # The provider never emitted a first event within FIRST_OUTPUT_S (120 s, engine_omp):
        # a dead/slow start, not a run that burned its soft or hard deadline making progress.
        # 12 such cuts in the 48 h to 2026-12-13 04:00Z (incl. system1 03:47Z) all read as the
        # generic timeout class; name the boundary so a reader can tell start latency from a burn.
        return "no first output"
    if "hard cap" in reason:
        return "hard cap"
    if "tool wait ran past" in reason:
        # The engine cut a run whose tool wait (a live job or child) outlived its grace. Output
        # was not flowing, but the work was live, not a provider that went silent (witness
        # 2026-12-08 14:50Z: a 326 s wait with live jobs read as "no output").
        return "tool wait past grace"
    if "no output" in reason:
        return "no output"
    if "silent" in reason and "deadline" in reason:
        # The wrapper cuts a childless engine that has been quiet for 600 s before its soft deadline,
        # while a hard cap and the post-deadline no-output watchdog run to a different boundary.
        # Naming that class in the signal lets a reader see the cause without opening the transcript
        # (docs wake 2026-11-30 01:22Z: inkling-2-mini discarded after a 30-minute slot).
        return "silent stall"
    if "context overflow" in reason or "exceeds the available context" in reason:
        return "context overflow"
    if ev["outcome"].startswith("terminated"):
        return "unit stopped (SIGTERM)"
    if ev["outcome"].startswith("timeout"):
        return "timeout"
    return "no yield"


TOOL_CALL_TEXT_RE = re.compile(
    r"\b(?:read|bash|grep|write|edit|glob|task|eval|wait)\b[^\n]{0,40}"
    r"\{\s*\"(?:path|command|pattern|old_string|new_string)\"\s*:"
)
"""A tool call the model wrote as prose instead of calling.

2026-12-03 22:46Z: the health wake wake-health-1796337591893010380 ended with the assistant
text block ``read ayant{"path": ".../walls/health.md", "i": "..."}`` — the tool invocation
serialized into prose instead of a toolCall. The engine saw a completed turn, the wake had
already run twelve tools, and nothing was left to yield: the discard was classed as a bare
"no yield" with no cause. The shape is a distinct engineering failure, so it gets its own
cause class rather than hiding inside the generic one.
"""


def tool_call_as_text(stream):
    """The assistant prose that spells a tool call as text, or None.

    Only assistant text blocks are read: a real toolCall is a structured block and never
    matches. A quoted JSON fragment in ordinary prose (a model explaining a command) does
    match the pattern only when a tool name sits just before it, so the reading stays narrow.
    """
    for event in stream_events(stream):
        if event.get("type") != "message_end":
            continue
        message = event.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text")
            if isinstance(text, str) and TOOL_CALL_TEXT_RE.search(text):
                return " ".join(text.split())[:120]
    return None


VALIDATION_FAILED_RE = re.compile(r"^Validation failed for tool \"[^\"]+\":")
MIN_REJECTED_RUN = 3
"""Consecutive schema-rejected calls that name a stuck loop rather than a slip.

Measured 2026-12-15 over the 300 most recent retained streams: the longest run of
consecutive calls the tool layer rejected for a schema error (its result starts
"Validation failed for tool") was 6, in the novice wake
wake-novice-1797375507209378586 that ended without a yield: it passed a heredoc as
the bash ``i`` field and retried the same shape six times, then ended its turn. The
only other stream with any such run had one, recovered from. Ordinary wakes have
none, and the steward's four rejected edits (stale hash anchors, not schema) are a
different class. A run of 3 leaves margin above a one-off slip.
"""


def rejected_call_run(stream):
    """The trailing run of consecutive schema-rejected tool calls, or None.

    Only calls whose result text starts with the tool layer's own validation
    message count: a tool that ran and failed (a traceback, a stale edit anchor, a
    nonzero exit) is ordinary work the model can correct from its output. A call is
    matched to its ``toolCall`` by id, so a rejection of an earlier call cannot be
    attributed to a later one. The run is the one at the end of the stream, because
    that is the state the turn ended in: a long run the model recovered from and
    then yielded normally is not a stuck turn. Returns None when the stream is
    unreadable.
    """
    pending = set()
    run = 0
    try:
        for event in stream_events(stream):
            kind = event.get("type")
            if kind == "message_end":
                message = event.get("message")
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    continue
                for block in message.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "toolCall" and block.get("id"):
                        pending.add(block["id"])
            elif kind == "tool_execution_end" and event.get("toolCallId") in pending:
                pending.discard(event["toolCallId"])
                result = event.get("result")
                text = ""
                if isinstance(result, dict) and isinstance(result.get("content"), list):
                    first = result["content"][0] if result["content"] else None
                    if isinstance(first, dict) and isinstance(first.get("text"), str):
                        text = first["text"]
                run = run + 1 if event.get("isError") and VALIDATION_FAILED_RE.match(text) else 0
    except OSError:
        return None
    return run


def has_yield_receipt(home, wake, at=None):
    """Whether a retained wake key has the receipt the runner uses to settle dispatch.

    ``at`` is the timeout row's own time: a receipt stamped later than that is the
    retry's settle under the same key (RETRIED_AFTER_TIMEOUT_S says why), so it is not
    evidence about this run. An unreadable receipt falls back to its existence.
    """
    if not isinstance(wake, str) or not wake or Path(wake).name != wake:
        return False
    path = Path(home) / "wakes" / f"{wake}.yield.json"
    try:
        if not path.is_file():
            return False
        if at is None:
            return True
        settled = json.loads(path.read_text()).get("settled_at")
    except (OSError, ValueError, AttributeError):
        return path.is_file()
    if not isinstance(settled, (int, float)) or isinstance(settled, bool):
        return True
    return settled <= at + RETRIED_AFTER_TIMEOUT_S


def live_job_at_cut(stream):
    """(job id, command label or None) for the job still ``running`` at the last report, or None.

    A hard cap over a live job is the bound working (the engine was polling a
    backgrounded command), not a hung engine: the retained stream's job entries
    say which job held it. Only the newest status of a job counts: a job heartbeat
    several times while it runs and its completion arrives as one later entry, so
    remembering any earlier ``running`` line names a job that had already finished.
    A completion is also an entry: the ``async-result`` notice that delivers a
    finished job's output carries it under ``details.jobs[].jobId`` (not ``id``), and
    it may be the only one the stream ever records. On the 2026-12-15 21:31Z
    rust-plan cap bg_2's last wait snapshot was ``running`` while its notice had
    already arrived 172 s earlier (durationMs 219736 s after a snapshot taken
    47 s in), so bg_2 was a finished job too and the cap's shape was the idle
    one, not a live wait. An unreadable stream is None, and a stream with no
    job entry keeps the plain class. The label is taken from the same newest
    entry so a caller can see whether the live job was the wake's own yield.

    A live job also does not prove the hand-back was safe: on 2026-12-24
    13:48-14:23Z discover (nemotron free) backgrounded bg_4 =
    ``timeout 1100 python3 research/body/clock_bound.py ...`` at 14:07:04Z,
    ~960 s before its 2100 s ceiling, then polled ``wait`` (1717 empty
    updates, 4.4 MB) while engine progress stayed flat (idle_s 960.5). The
    bash notice says not to poll, the job's own ``timeout 1100`` could not
    settle before the cap, and the model had already checkpointed its wall.
    The bound was working over a live job and the wake still lost its
    hand-back: this class names what held the cap, not whether waiting on
    it was productive.
    """
    if stream is None:
        return None
    status = {}
    seen = 0
    try:
        for event in stream_events(stream):
            kind = event.get("type")
            if kind == "tool_execution_update":
                partial = event.get("partialResult")
                details = partial.get("details") if isinstance(partial, dict) else None
            elif kind == "tool_execution_end":
                result = event.get("result")
                details = result.get("details") if isinstance(result, dict) else None
            elif kind == "message_end":
                message = event.get("message")
                if not isinstance(message, dict) or message.get("customType") != "async-result":
                    continue
                details = message.get("details")
                seen += 1
                for job in details.get("jobs") or () if isinstance(details, dict) else ():
                    if isinstance(job, dict) and job.get("jobId"):
                        status[str(job["jobId"])] = (seen, "completed", None)
                continue
            else:
                continue
            seen += 1
            for job in details.get("jobs") or () if isinstance(details, dict) else ():
                if isinstance(job, dict) and job.get("id"):
                    # (position of the newest report, status, label): a later entry replaces all.
                    label = job.get("label")
                    status[str(job["id"])] = (seen, job.get("status"),
                                              label if isinstance(label, str) else None)
    except OSError:
        return None
    running = [(pos, job) for job, (pos, state, _label) in status.items() if state == "running"]
    if not running:
        return None
    job = max(running)[1]
    return job, status[job][2]


def tool_in_flight_at_cut(stream):
    """Tool name of an engine tool call still open at stream end, or None.

    A cap hit while a tool call is open has a stream that stopped growing because the
    tool has not returned, not because the engine went silent. OMP writes
    ``tool_execution_start`` when it dispatches a tool and ``tool_execution_end`` when
    it returns; the latest unmatched start names the call. On 2026-12-27 01:45Z genome
    was 70.5 s into a bash test run at its 2100 s cap while host memory pressure made
    ``ps`` time out, so the ledger cut detail could only record idle_s and the
    ledger-only shape called the cap "after 70.5s of silence".
    """
    if stream is None:
        return None
    open_calls = {}
    try:
        for event in stream_events(stream):
            kind = event.get("type")
            if kind == "tool_execution_start":
                call_id = event.get("toolCallId")
                name = event.get("toolName")
                if isinstance(call_id, str) and isinstance(name, str) and name:
                    open_calls[call_id] = name
            elif kind == "tool_execution_end":
                call_id = event.get("toolCallId")
                if isinstance(call_id, str):
                    open_calls.pop(call_id, None)
    except OSError:
        return None
    if not open_calls:
        return None
    return list(open_calls.values())[-1]


def model_turn_at_cut(stream) -> bool:
    """Whether the retained stream ended inside a model turn (``turn_start`` with no tool yet).

    A cap at idle 42.1 s on 2027-01-01 09:01Z rust-plan (slow tokenrouter free model, turns
    20-40 s+) read "hard cap after 42.1s of silence" while the stream showed three successful
    edit calls in the previous turn and a new ``turn_start`` as its last structural event: the
    engine was waiting for the provider's next response, not stopped long before the ceiling.
    Naming the turn is a description of the evidence (the same way an open tool call is); it
    does not claim whether the provider was slow or stalled, and idle_s stays printed. A stream
    ending at ``turn_end`` or at a closed tool call keeps the silence shape.
    """
    if stream is None:
        return False
    last = None
    try:
        for event in stream_events(stream):
            kind = event.get("type")
            if kind in ("turn_start", "turn_end", "tool_execution_start", "tool_execution_end",
                        "agent_end"):
                last = kind
    except OSError:
        return False
    return last == "turn_start"


BACKGROUNDED_YIELD = re.compile(r"(?:^|[\s/])mishe\s+yield(?:\s|$)")
"""A background job whose command line runs the wake's own ``mishe yield``."""


def stream_size(home, wake):
    """Locate the wake's retained engine output and measure its size."""
    if not isinstance(wake, str) or not wake or Path(wake).name != wake:
        raise FileNotFoundError("missing or invalid wake key")
    wakes = Path(home) / "wakes"
    for suffix in (".jsonl", ".json"):
        stream = wakes / f"{wake}.prompt.out{suffix}"
        try:
            info = stream.stat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            return stream, info.st_size
    raise FileNotFoundError("no retained engine output")


def short_stream_work(stream, key):
    """True for a completed tool, None for incomplete evidence on a supported engine."""
    if not isinstance(key, str) or not key.startswith(("omp:", "codex:")):
        return False
    omp = key.startswith("omp:")
    terminal_events = ("agent_end",) if omp else ("turn.completed", "turn.failed")
    ended = False
    malformed = []
    for event in stream_events(stream, malformed=malformed):
        kind = event.get("type")
        if omp and kind == "tool_execution_end":
            return True
        if not omp and kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and isinstance(item.get("type"), str) and item["type"] in EFFECT_ITEM_TYPES:
                return True
        if kind in terminal_events:
            ended = True
    return False if ended and not malformed else None


def known_terminal_no_yield(home, ev):
    """Whether a no-yield row ended on a known provider, model or quota stop.

    The 24 h fleet tally counts every ``no yield`` row without a work filter; a raw
    provider 404, a withdrawn model or a spent quota is cooled by the router and is not
    an unexplained lost hand-back. ``evaluate`` names those on the 2 h detail, but rows
    outside its window reach the fleet line unlabeled. Read the same stream tail here
    (2026-12-24: the fleet line read ``6x no-yield`` while all six were terminal: two
    tokenrouter 404s, two codex quota spends, two withdrawn-model dead starts).
    """
    outcome = ev.get("outcome") or ""
    if "quota spent after acting" in outcome or "rate limited after acting" in outcome:
        return True
    key = ev.get("key")
    if home is None or not isinstance(key, str) or not key.startswith(("omp:", "codex:")):
        return False
    try:
        stream, _ = stream_size(home, ev.get("wake"))
    except OSError:
        return False
    try:
        if key.startswith("omp:"):
            if opencode_go_terminal_error(stream):
                return True
            if unresolved_model_error(stream):
                return True
        if ended_without_yield(stream) and terminal_error_label(stream):
            return True
    except OSError:
        return False
    return False


def fleet_day_note(events, now, home=None, run=None, wakes=None):
    """Every timeout and no-yield outcome in 24 h across all candidates, or empty.

    The RED line is per candidate: ``recurrence_note`` names a key only when it has two
    losses, so ~20 timeouts spread over several keys never reach one line (2026-12-19:
    the check read "3 losses of 8 outcome(s)" while the ledger held 20 timeouts and 3
    quota-spent no-yields in 24 h). This adds the fleet total by cut class. It is output
    only and does not change the exit code.

    Timeout rows are also split by whether a yield receipt settles them: a cut that still
    handed its work back is a different cost from one that lost it. ``home`` is needed for
    rows older than the incident window, which evaluate never annotated; without it only
    its annotations are used. A timeout whose wake key has a later ``yielded`` row was
    retried and settled, so it counts apart from the lost ones (see ``retried_timeouts``).
    No-yield rows are split into known terminal provider/model/quota stops and the rest,
    so the class total no longer reads as an unexplained loss count.

    A timeout cut with no receipt can still have had its unknown effect established by
    the next wake of the same role under ``## RECONCILE FIRST`` (journal ``reconciled
    by <key>`` naming the later wake whose prompt names this key). Those are counted
    apart from unreceipted cuts no later wake reconciled (2026-12-31 09:23Z genome
    hard cap, reconciled 09:41Z by wake-genome-1798709053582137306): the hand-back
    was lost, but nothing was left unknown. Without ``home`` the journal check cannot
    run and the cut stays in the stricter ``not`` count.
    """
    cuts = defaultdict(int)
    receipted = unreceipted = resettled = reconciled = 0
    terminal_no_yield = other_no_yield = 0
    retried = retried_timeouts(events)
    for ev in events:
        if ev is None or ev["event"] != "outcome" or ev["outcome"] == "yielded":
            continue
        if not 0 <= now - ev["at"] <= RECURRENCE_S:
            continue
        if ev["outcome"].startswith(("timeout", "terminated")):
            cut = ev.get("cut") or ("terminated" if ev["outcome"].startswith("terminated") else "timeout")
            cuts[cut] += 1
            settled = ev.get("yield_receipt")
            if settled is None and home is not None:
                settled = has_yield_receipt(home, ev["wake"], ev["at"])
            if settled and (ev["wake"], ev["at"]) not in retried:
                receipted += 1
            elif (ev["wake"], ev["at"]) in retried:
                resettled += 1
            elif home is not None and reconciled_after(
                    ev.get("role"), ev["wake"], ev["at"], now, run=run,
                    wakes=wakes if wakes is not None else Path(home) / "wakes"):
                reconciled += 1
            else:
                unreceipted += 1
        elif ev["outcome"].startswith("no yield"):
            cuts["no-yield"] += 1
            if known_terminal_no_yield(home, ev):
                terminal_no_yield += 1
            else:
                other_no_yield += 1
    if not cuts:
        return ""
    parts = ", ".join(f"{n}x {c}" for c, n in sorted(cuts.items(), key=lambda kv: (-kv[1], kv[0])))
    if cuts.get("no-yield"):
        parts += f"; no-yield: {terminal_no_yield} known terminal, {other_no_yield} other"
    handback = ""
    if receipted or unreceipted or resettled or reconciled:
        handback = f"; hand-back: {receipted} receipted, {unreceipted} not"
        if resettled:
            handback += f", {resettled} retried and settled"
        if reconciled:
            handback += f", {reconciled} reconciled by a later wake"
    return (f"; fleet 24 h: {sum(cuts.values())} timeout/no-yield row(s) across all candidates "
            f"({parts}{handback})")


def retried_timeouts(events):
    """{(wake, at)} of timeout rows whose wake key has a later ``yielded`` outcome row.

    A timeout row is one attempt; the router may retry the same wake key on another
    candidate, and that retry's ``yielded`` row settles the wake. The receipt is
    stamped by the retry (``RETRIED_AFTER_TIMEOUT_S``), so ``has_yield_receipt``
    rightly refuses it for this row, but the work WAS handed back and a reader had
    nothing to reconcile: 2026-12-23 the 24 h line read "0 receipted, 6 not" while
    ``wake-novice-1798019049766408611`` timed out at 09:46:13Z, was retried and
    yielded at 09:48:27Z. Ledger rows alone decide this; no work record is read.
    """
    rows = defaultdict(list)
    for ev in events:
        if ev is not None:
            rows[ev.get("wake")].append(ev)
    out = set()
    for wake, wake_rows in rows.items():
        for ev in wake_rows:
            if not str(ev.get("outcome") or "").startswith(("timeout", "terminated")):
                continue
            if any(later.get("at", 0) > ev.get("at", 0) and later.get("outcome") == "yielded"
                   for later in wake_rows):
                out.add((wake, ev.get("at")))
    return out


def evaluate(events, home, now):
    """Return (exit_code, message, stable incident digest) for decoded ledger events."""
    per_key = defaultdict(lambda: {"count": 0, "classes": defaultdict(int), "roles": set(),
                                   "bytes": 0, "newest_at": 0.0, "recoveries": []})
    incidents = {}
    unavailable = []
    malformed = 0
    retried = retried_timeouts(events)
    for ev in events:
        if ev is None:
            # A rejected ledger row has no trusted timestamp or outcome to rule it out.
            malformed += 1
            continue
        if ev["event"] != "outcome" or ev["outcome"] == "yielded" or not 0 <= now - ev["at"] <= WINDOW_S:
            continue
        timed_out = ev["outcome"].startswith(("timeout", "terminated"))
        if timed_out:
            # A later ``yielded`` row for the same wake is the router's retry under that key;
            # its receipt is not this cut's, even when it lands inside the clock-order slack
            # (2027-01-01 19:35:38Z senses first-output cut, retried on claude, yielded 50 s
            # later: read as "timeout after yield receipt").
            ev["yield_receipt"] = (has_yield_receipt(home, ev["wake"], ev["at"])
                                   and (ev["wake"], ev["at"]) not in retried)
        key = ev["key"]
        try:
            stream, size = stream_size(home, ev["wake"])
        except OSError:
            if not timed_out:
                unavailable.append(f"{ev['role']} {ev['wake']}: stream unavailable")
                continue
            stream, size = None, 0
        if not timed_out and size < MIN_STREAM_BYTES:
            try:
                worked = short_stream_work(stream, key)
            except OSError:
                worked = None
            if worked is None:
                # A stream with no events at all is a dead start, not incomplete evidence:
                # omp printed its "Model ... not found" line and emitted no JSON, so no tool or
                # completion marker can ever appear in it. Name the model rather than leaving a
                # reader to open the 116-byte file (2026-11-30 hungerg-free, three wakes).
                dead = None
                if isinstance(key, str) and key.startswith("omp:"):
                    try:
                        dead = unresolved_model_error(stream)
                    except OSError:
                        dead = None
                if dead is None and isinstance(key, str) and key.startswith("codex:"):
                    # 2026-12-31/01-01: codex-a's login lapsed and each routed codex start wrote a
                    # plain-text "Not logged in" line (147 bytes, no JSON). engine_codex already raises
                    # EngineAuthDead on it; this row named nothing, so the reader saw "lacks readable
                    # evidence" for a dead account rather than an auth failure.
                    try:
                        auth = raw_auth_error(stream, AUTH_MARKERS)
                    except OSError:
                        auth = None
                    if auth:
                        dead = f"codex not authenticated ({auth.strip()[:80]})"
                if dead:
                    unavailable.append(f"{ev['role']} {ev['wake']}: dead start, {dead}")
                else:
                    unavailable.append(f"{ev['role']} {ev['wake']}: short stream lacks readable tool or completion evidence")
            if not worked:
                continue
        cause = classify(ev)
        if cause == "silent stall" and "(tool loop)" in ev.get("reason", ""):
            # engine_process names a flagged loop's silence "(tool loop)" in the ledger reason
            # because its output no longer counts as progress and LOOP_STALL_GAP_S ends it at
            # 120 s; classify() keeps the base class so wake_view/delivery_view stay aligned, but
            # the signal must not read like a provider hang (2026-12-24 10:53/11:03Z inkling-2-mini
            # genome + field-review: 20+ identical bash calls, then cut; a reader saw "silent stall").
            # Replay the loop detector over the retained stream so the reader also sees the loop's
            # size and flag point (2026-12-26 21:18Z genome: 108 calls, 61 copies of one sed, flagged
            # at call 70) without opening the transcript.
            cause = "silent stall (tool loop)"
            if stream is not None:
                try:
                    summary = tool_loop_summary(stream)
                except OSError:
                    summary = None
                if summary:
                    calls, repeated, flagged_at = summary
                    detail = f"{calls} calls, {repeated}x one call"
                    if flagged_at is not None:
                        detail += f", flagged at call {flagged_at}"
                    cause += f": {detail}"
        if cause in ("hard cap", "soft deadline"):
            bound = "hard cap" if cause == "hard cap" else "deadline"
            held = live_job_at_cut(stream)
            if held:
                job, label = held
                if label and BACKGROUNDED_YIELD.search(label):
                    cause = (f"{cause} over a backgrounded yield "
                             f"({job} still running; the yield never settled)")
                else:
                    cause = f"{cause} over a live job ({job} still running)"
            elif isinstance(ev.get("idle_s"), (int, float)) and not isinstance(ev.get("idle_s"), bool):
                # The router records idle_s (seconds since the output last grew) on a cap and
                # on the deadline, so the cut's shape is in the ledger even when the stream is
                # gone: a cut hit while the engine was still producing is a busy wake out of
                # time, while one hit long after the last growth is a silent engine (2026-12-15
                # 17:41Z genome: idle_s 24.8, jobs {}; 2026-12-12 rust-plan: idle_s 0 with five
                # jobs running; 2026-12-19 05:14Z witness: a 1800 s soft deadline at idle 9.8 s,
                # which read as a bare "soft deadline" with no way to tell it from a hang).
                # The busy threshold is six poll samples (BUSY_IDLE_S): below it the output was
                # still growing at a normal turn gap when the bound hit; at or above it the output
                # had stopped before the ceiling, however short of the 300 s idle gap that is.
                shape = (f"{bound} busy at cutoff" if ev["idle_s"] < BUSY_IDLE_S
                         else f"{bound} after {ev['idle_s']:g}s of silence")
                if ev["idle_s"] >= BUSY_IDLE_S:
                    open_tool = tool_in_flight_at_cut(stream)
                    if open_tool:
                        shape = f"{bound} over an open {open_tool} call"
                    elif model_turn_at_cut(stream):
                        # 2027-01-01 09:01Z rust-plan: 42.1 s gap on the slow free model was
                        # one turn, not a stopped engine; name the turn instead of "silence".
                        shape = f"{bound} waiting on a model turn"
                cause = f"{shape} (idle {ev['idle_s']:g}s)"
                # Named only when a measurement exists; a row without it keeps the plain class.
        if cause == "no yield" and stream is not None and isinstance(key, str) and key.startswith("omp:"):
            try:
                spoken = tool_call_as_text(stream)
            except OSError:
                spoken = None
                unavailable.append(f"{ev['role']} {ev['wake']}: tool-call-as-text detail unavailable")
            if spoken:
                cause = f"no yield: tool call written as prose ({spoken})"
        if cause == "no yield" and isinstance(key, str) and key.startswith("omp:"):
            try:
                provider_error = opencode_go_terminal_error(stream)
                # An error followed by another turn is not terminal; only a stream that
                # ended on agent_end can take the shared terminal-error label. This names
                # raw refusals outside opencode-go (tokenrouter HTTP 404, 2026-12-23) that
                # would otherwise fall through to the clean-turn-completion label.
                if not provider_error and ended_without_yield(stream):
                    provider_error = terminal_error_label(stream)
            except OSError:
                provider_error = None
                unavailable.append(f"{ev['role']} {ev['wake']}: provider detail unavailable")
            if provider_error:
                cause = f"{cause}: {provider_error}"
            else:
                # No assistant error event can exist on a dead start: omp printed only its
                # "Model ... not found" line and emitted no JSON, so the cause would
                # otherwise read as a bare "no yield" with no model in it.
                unresolved = unresolved_model_error(stream)
                if unresolved:
                    cause = f"{cause}: {unresolved}"
        if cause == "no yield" and isinstance(key, str) and key.startswith("codex:"):
            try:
                quota_error = spent_quota_after_effect(stream)
            except OSError:
                quota_error = None
                unavailable.append(f"{ev['role']} {ev['wake']}: quota detail unavailable")
            if quota_error:
                cause = f"{cause}: codex quota spent"
        if cause == "no yield" and stream is not None:
            clean_end = None
            rejected = None
            try:
                clean_end = ended_without_yield(stream)
                if clean_end:
                    rejected = rejected_call_run(stream)
            except OSError:
                unavailable.append(f"{ev['role']} {ev['wake']}: stream tail unavailable")
            if clean_end and rejected is not None and rejected >= MIN_REJECTED_RUN:
                # The model ended its turn after the same rejected call shape kept coming
                # back: the plain turn-completion label would blame it for never yielding,
                # when it was stuck on a tool schema it could not satisfy (2026-12-15 22:58Z
                # novice: six bash calls with the heredoc in the wrong field, each answered
                # "command must be a string (was missing)").
                cause = (f"no yield: engine ended its turn cleanly after {rejected} consecutive "
                         "schema-rejected tool calls")
            elif clean_end:
                cause = "no yield: engine ended its turn cleanly, model never yielded"
        if cause.startswith("no yield") and stream is not None:
            # A command the bash tool backgrounded is lost when the one-shot engine exits on the
            # notice, so a yield issued that way leaves no receipt: genome 2026-12-11 07:16Z ran
            # `rtk mishe yield ...`, got "Backgrounded as job bg_1", wrote a closing sentence and
            # ended. That is not the model declining to yield.
            try:
                left = background_left_running(stream)
            except OSError:
                left = None
                unavailable.append(f"{ev['role']} {ev['wake']}: background detail unavailable")
            if left:
                cause = f"no yield: ended on a backgrounded command (job {left}), lost at engine exit"
        if cause.startswith("no yield"):
            # The host containment guard stops mishe-plants.slice with cgroup.kill, so the wake
            # dies before it can yield or even write an outcome row (2026-12-13: Dec 12 06:28:51
            # and Dec 13 02:05:20, both on a timed-out /var/tmp filesystem probe). The model did
            # not decline to yield; the host stopped the plant. A guard archive that is absent or
            # unreadable leaves the cause unclassified rather than guessed.
            try:
                stopped = containment_stop(home, ev["wake"], ev["at"], ended=ev["at"])
            except OSError:
                stopped = None
                unavailable.append(f"{ev['role']} {ev['wake']}: guard archive unavailable")
            if stopped:
                cause = f"no yield: plant stopped by the containment guard ({stopped})"
        slot = per_key[key]
        slot["count"] += 1
        slot["classes"][cause] += 1
        slot["roles"].add(ev["role"])
        slot["bytes"] += size
        note = recovery_note(ev)
        if note and note not in slot["recoveries"]:
            slot["recoveries"].append(note)
        slot["newest_at"] = max(slot["newest_at"], ev["at"])
        row = json.dumps([ev["role"], ev["wake"], ev["at"], ev["key"], ev["outcome"]],
                         separators=(",", ":"))
        incidents[row] = ev["at"]
    if malformed:
        unavailable.insert(0, f"malformed routing ledger records in retained tail: {malformed}")
    select_only = select_only_starts(home, events, now)
    if select_only is None:
        unavailable.append("wake-start directory unreadable")
        select_only = []
    select_note = ""
    if select_only:
        details = "; ".join(f"{c['role']} {c['wake']} ({c['age'] / 60:.0f} min): {c['cause']}"
                            for c in select_only)
        select_note = f"{len(select_only)} select-only start(s) with no outcome row after 40 min -> {details}"
    missing_detail = "; unclassified: " + "; ".join(unavailable) if unavailable else ""
    if not per_key:
        if select_only:
            arrivals = [f"select-only:{c['wake']}" for c in select_only]
            event = hashlib.sha256("\n".join(sorted(arrivals)).encode("utf-8")).hexdigest()[:16]
            return 2, (f"wake-waste: {select_note}" + fleet_day_note(events, now, home) + missing_detail), event
        if unavailable:
            return 3, "wake-waste: UNKNOWN" + missing_detail, None
        return 0, "wake-waste: GREEN no timeout or no-yield wake with work evidence in the last 2 h", None
    ranked = sorted(per_key.items(), key=lambda kv: kv[1]["count"], reverse=True)
    parts = []
    for key, slot in ranked:
        classes = ", ".join(f"{n}x {c}" for c, n in sorted(slot["classes"].items(), key=lambda x: -x[1]))
        parts.append(f"{key}: {slot['count']} incident(s) ({classes}) for {','.join(sorted(slot['roles']))}, "
                     f"{slot['bytes'] / 1e6:.1f} MB, most recent {(now - slot['newest_at']) / 60:.0f} min ago"
                     + (f"; recovery: {'; '.join(slot['recoveries'])}" if slot["recoveries"] else "")
                     + recurrence_note(events, key, now, home))
    total = sum(s["count"] for _, s in ranked) + len(select_only)
    if select_only:
        parts.append(select_note)
    if incidents:
        # A new discard has a later timestamp; expirations of older rows leave the newest untouched.
        newest_at = max(incidents.values())
        arrivals = [row for row, at in incidents.items() if at == newest_at]
        arrivals.extend(f"select-only:{c['wake']}" for c in select_only)
        event = hashlib.sha256("\n".join(sorted(arrivals)).encode("utf-8")).hexdigest()[:16]
    else:
        event = None
    return 2, (f"wake-waste: {total} timeout/discard incident(s) in the last 2 h -> " + "; ".join(parts)
               + fleet_day_note(events, now, home) + missing_detail), event


LEDGER_TAIL_LINES = 4000
"""First read of the routing ledger; grown until it reaches back past the select-only bound.

A select-only start is retained for SELECT_ONLY_MAX_S, so its ``select`` row must stay inside the
lines read. The former fixed 4000-line tail covered about 85 h at the measured rate, but a busier
ledger would cut a receiptless select out of view and read it GREEN (review of 0a7d0db0).
"""


def ledger_tail(ledger, now):
    """Last lines of the ledger, enough to reach back to ``now - SELECT_ONLY_MAX_S``."""
    with open(ledger, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        want = LEDGER_TAIL_LINES
        while True:
            # Read a window from the end sized by the wanted line count (~512 B per row, doubled).
            chunk = min(size, max(want * 1024, 1 << 20))
            fh.seek(size - chunk)
            data = fh.read(chunk).decode("utf-8", errors="replace")
            lines = data.splitlines()
            if chunk < size:
                lines = lines[1:]  # the first line may be cut mid-row
            if chunk >= size:
                return lines
            oldest = None
            for line in lines:
                ev = decode(line)
                if ev is not None:
                    oldest = ev["at"]
                    break
            if oldest is not None and oldest <= now - SELECT_ONLY_MAX_S:
                return lines
            want *= 2


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", type=Path, required=True)
    a = ap.parse_args(argv)
    ledger = a.home / "engine" / "routing-ledger.jsonl"
    if not ledger.is_file():
        print("wake-waste: no routing ledger; cannot tell", file=sys.stderr)
        return 3
    try:
        lines = ledger_tail(ledger, time.time())
        events = [decode(line) for line in lines]
    except (OSError, UnicodeError) as exc:
        print(f"wake-waste: ledger unreadable: {exc}", file=sys.stderr)
        return 3
    code, message, event = evaluate(events, a.home, time.time())
    if event:
        message += f"\n{EVENT_MARK}{event}"
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())

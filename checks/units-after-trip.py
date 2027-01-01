#!/usr/bin/env python3
"""Detector and bounded action: enabled Mishe units left dead after a containment trip.

Observed 2026-11-13: the host guard stopped mishe-containment.service at 06:53:15Z and killed the sensor units
mishe-audio-listener, mishe-note3-sampler and mishe-unit-psi-sampler in the same second. Their Restart policy
then re-tried them, but the protected containment drop-in adds ConditionPathExists=!tripped to every mishe-*
unit, so each retry was skipped as an unmet condition and systemd did not try again. The units stayed dead for
3.7 h after the latch cleared and no signal said so (operator DM 300608).

For every enabled service in the containment's stopped subtrees (mishe-plants.slice and its
children — the cgroups the guard kills on a trip; light-cycle-monitor.service sits there but is
not mishe-*, so a name-pattern watch never saw its 2026-12-13 death), while the latch is absent:
  * systemd has no unit file for it (LoadState=not-found: the unit dir lost the generated
    file): RED, named every run, never started (a start cannot succeed before a sync);
  * active: not dead (nothing to do);
  * DELIBERATE units (mishe-host-guard, stopped by design): never started by this check;
  * inactive or failed, and the unit was stopped by the trip — its last journal start event is an
    unmet-condition latch skip, or it start-limit-failed after the guard's kill sweep took its
    restarts down one by one (Started -> KILL within a second, x5, then start-limit), or its latest
    kill timestamp falls in a recorded trip's sweep window (a generic condition-skip line, or a
    Restart=on-failure/always unit the stop transaction settled inactive with Result=signal and no
    skip line): dead after trip. Its time dead is measured from the first run that saw it dead
    (state file).
  * Restart=no one-shots are not restarted by systemd after a kill: a failed one with
    Result=signal whose latest journal Started->KILL falls inside a recorded trip's sweep
    window (60 s before to 30 s after the archive stamp) is dead after trip too. Observed
    2026-12-16 09:34Z: code-health-lint and linked-sites were killed mid-run by the sweep and
    stayed failed; only signal-coverage named them. An unrelated SIGKILL (OOM, manual kill)
    is outside the window and is left alone.
  * a dead unit that has been dead for at least --grace seconds is revived once per dead episode
    when --act is given: ``reset-failed`` then ``start`` for a start-limit-failed unit (a plain
    start is refused), plain ``start`` for an inactive one. The episode ends when the unit is
    seen active again.

While the latch is present, the units are held by design: GREEN, and every episode is cleared.
Every run also names the most recent containment trip (reason and age, from the latch and its archives
in the guard's state directory) so a trip is not invisible once its latch is cleared. A generic
sentinel-stale trip within the last day also states whether mishe-containment-check.service hit start
timeouts in the system journal around it (a host stall starved the check and the 20 s sentinel aged
out), or that the journal rotated past the window. A trip is a fact to read, not a fault this check
judges: it does not change the exit code.

Every run also reports the sentinel's pre-trip margin from the last hour: the current status age,
the longest gap between sentinel loop samples (the status write interval, whose age the check
compares with MAX_AGE = 20 s), and the number of mishe-containment-check.service start timeouts.
A check-unit start timeout or a loop gap at or above 15 s inside the last 10 minutes — with no
containment trip in that same window — is the documented precursor of the 2026-12-23 03:17Z trip
(host stall starved the sentinel past 20 s and four live wakes were killed): RED naming the margin,
so its resolver sees the shrinking margin before the next trip. The margin line is printed every
run; an unreadable margin is reported UNKNOWN and never alerts.

Only stdlib is used, so the check runs from committed HEAD bytes without importing the pinned release.

Exit status:
  0  no enabled mishe unit is dead after a trip (or the latch is present)
  2  at least one unit is dead after a trip, or enabled but unloadable (RED; the detail lists them)
  3  undecidable: systemctl or journalctl could not be read (UNKNOWN)
"""
from __future__ import annotations

import argparse
import json
import subprocess
import os
import sys
import time
from pathlib import Path

LATCH = Path("/var/lib/mishe-containment/tripped")
SKIP_MARK = "unmet condition check"
# Only the containment latch's own condition counts as a trip skip. Any other unmet condition (a device, a consent
# or off-file gate) is not a containment effect and must never be reported or started by this check.
LATCH_CONDITION = "ConditionPathExists=!"
START_MARK = "Started "
LATCH_NAME = "tripped"
KILL_MARK = "code=killed, status=9/KILL"
# The stopped subtrees: the cgroups the containment guard kills on a trip
# (/etc/mishe-containment.json stop_cgroups). A unit is watched when its slice is one of these
# or lives under one (mishe-plants-android.slice sits in mishe-plants.slice).
STOPPED_SLICE = "mishe-plants.slice"
STOPPED_SLICE_CHILD = "mishe-repair.slice"
FAIL_FAST_REPEATS = 3
# The host guard is stopped by design. The audio listener is not excluded: Ilya's 2026-11-15
# "enable" grant and the 2026-11-20 restart disposition cover restarting the already-enabled unit.
DELIBERATE = frozenset({"mishe-host-guard.service"})
STATE_NAME = "units-after-trip.json"
GUARD_STATE = Path(os.environ.get("MISHE_CONTAINMENT_STATE", "/var/lib/mishe-containment"))
"""The host guard's state directory: the live latches now, one archive per past trip."""
LATCH_NAMES = ("tripped", "emergency")
GRACE_SECONDS = 120
# A Restart=no one-shot killed mid-run by the guard's stop sweep fails with Result=signal and never
# restarts (observed 2026-12-16 09:34Z: code-health-lint and linked-sites stayed failed). Correlate
# its kill timestamp with a recorded trip: the sweep lands seconds before the archive is written.
TRIP_KILL_BEFORE_SECONDS = 60
TRIP_KILL_AFTER_SECONDS = 30
CHECK_UNIT = "mishe-containment-check.service"
SENTINEL_UNIT = "mishe-containment.service"
CHECK_TIMEOUT_MARK = "start operation timed out"
SENTINEL_TRIP_REASON = "external sentinel missing/stale/failed"
# Pre-trip sentinel margin. MAX_STATUS_AGE mirrors host_containment.MAX_AGE in the root-owned guard:
# the check trips when /run/mishe-containment/status.json is older than this. The sentinel writes
# it once per loop; the journal's runuser session-open lines place each loop sample in time, so
# the longest gap between them is the largest status age a check could have observed.
MAX_STATUS_AGE_SECONDS = 20.0
SENTINEL_STATUS = Path("/run/mishe-containment/status.json")
MARGIN_WINDOW_SECONDS = 3600
# 2026-12-23 03:17Z: the tripping stall's loop gaps were 10.8 s, 12.3 s, 18.4 s; a gap of 15 s
# leaves under 5 s of margin, and a check-unit start timeout means the check hung past 5 s.
MARGIN_ALERT_GAP_SECONDS = 15.0
MARGIN_ALERT_SECONDS = 600
# The check runs every few seconds; when a host stall starves it past its start timeout the
# 20 s sentinel ages out, so its timeouts precede the archive stamp by up to a few minutes.
STALL_BEFORE_SECONDS = 300
STALL_AFTER_SECONDS = 60
ATTRIBUTION_MAX_AGE = 86400


def run_systemctl(args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=30)


def run_journal(args):
    # A journal line that is not valid UTF-8 must not make the unit undecidable: decode it leniently.
    return subprocess.run(["journalctl", "--user", *args], capture_output=True, text=True, errors="replace",
                          timeout=30)


def run_system_journal(args):
    """Read the system journal: the containment check is a system unit, not a user unit."""
    return subprocess.run(["journalctl", *args], capture_output=True, text=True, errors="replace", timeout=30)


def enabled_units(run):
    """Enabled .service names from the user unit-file listing, all plants."""
    res = run(["list-unit-files", "*.service", "--no-legend", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"list-unit-files failed: {res.stderr.strip()}")
    names = []
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(".service") and parts[1] == "enabled":
            names.append(parts[0])
    return names


def unit_props(run, name):
    res = run(["show", name, "-p", "ActiveState,Result,Restart,Slice,Slices,LoadState,ExecMainExitTimestamp",
               "--timestamp=unix"])
    if res.returncode != 0:
        raise RuntimeError(f"show {name} failed: {res.stderr.strip()}")
    return dict(line.split("=", 1) for line in res.stdout.splitlines() if "=" in line)


def parse_unix_timestamp(value):
    """Unix seconds from ``systemctl show --timestamp=unix`` (``@1797347198``), or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.startswith("@"):
        text = text[1:]
    try:
        return float(text)
    except ValueError:
        return None


def journal_empty(runj, name):
    """True when the journal has no entries for the unit (rotated past its last start, or never ran)."""
    res = runj(["-u", name, "-n", "1", "-o", "cat", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"journalctl {name} failed: {res.stderr.strip()}")
    return not res.stdout.strip()


def trip_intervals(state: Path, now: float) -> list[tuple[float, float]]:
    """(start, cleared) intervals for recorded trips: a unit exiting with the latch held died in a sweep."""
    rows = []
    try:
        paths = sorted(state.glob("tripped-*.json"))
    except OSError:
        return rows
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        at = record.get("at") if isinstance(record, dict) else None
        if not isinstance(at, (int, float)) or isinstance(at, bool) or at > now:
            continue
        cleared = now
        stem = path.stem
        if stem.startswith("tripped-"):
            try:
                cleared = float(stem.split("-", 1)[1]) / 1e9
            except ValueError:
                continue
        rows.append((float(at), min(float(cleared), now)))
    return rows


def in_stopped_subtree(props: dict, name: str) -> bool:
    """True when the unit's slice is a stopped slice or lives under one.

    Membership is by slice name, not substring: ``mishe-plants.slice`` is
    not a substring of ``mishe-plants-android.slice``, yet the android
    slice's cgroup sits inside ``mishe-plants.slice`` and the guard kills
    the whole subtree. The ancestor slices systemd reports in ``Slices``
    carry the membership; a unit whose Slice/Slices fields carry neither
    the stopped slice nor a descendant of it is outside. Falls back to
    the unit's own slice name when no ancestors are reported.
    """
    slices = {s for s in ((props.get("Slice") or "").split() + (props.get("Slices") or "").split()) if s}
    for stopped in (STOPPED_SLICE, STOPPED_SLICE_CHILD):
        if stopped in slices:
            return True
        # A descendant slice such as mishe-plants-android.slice sits under
        # the stopped slice in the cgroup tree even though its own name
        # does not contain the stopped name as a substring.
        if any(s.startswith(stopped[:-len(".slice")] + "-") for s in slices):
            return True
    return False


def last_event_is_skip(runj, name):
    """True when the unit's most recent start-or-skip journal event is an unmet-condition skip."""
    res = runj(["-u", name, "-n", "20", "-o", "cat", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"journalctl {name} failed: {res.stderr.strip()}")
    for line in reversed(res.stdout.splitlines()):
        if SKIP_MARK in line:
            return LATCH_CONDITION in line and LATCH_NAME in line
        if START_MARK in line:
            return False
    return False


def last_event_is_generic_skip(runj, name):
    """True when the latest start-or-skip journal event is systemd's generic condition-skip line.

    Observed 2026-12-16 19:56Z: for every latch-skipped unit systemd printed
    "Condition check resulted in <unit> ... being skipped." without naming the condition, so
    last_event_is_skip() returned False and a killed continuous unit (audio listener, Note3
    sampler, unit PSI sampler) stayed dead after the latch cleared. The wording alone cannot
    prove the containment latch (a device or consent condition prints the same line); the
    caller must corroborate it with a kill inside a recorded trip sweep window.
    """
    res = runj(["-u", name, "-n", "20", "-o", "cat", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"journalctl {name} failed: {res.stderr.strip()}")
    for line in reversed(res.stdout.splitlines()):
        if SKIP_MARK in line or START_MARK in line:
            return False
        if "Condition check resulted in" in line and "being skipped." in line:
            return True
    return False


def died_to_trip_sweep(runj, name):
    """True when the journal shows repeated Started->KILL restarts ending at the start limit.

    The guard's stop sweep kills a restarting unit's processes within a second of each start;
    after StartLimitBurst the unit stays failed and no failure report ran (its reporter was
    latch-skipped). Timestamp-free: the episode state carries the dead-since time."""
    res = runj(["-u", name, "-n", "60", "-o", "cat", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"journalctl {name} failed: {res.stderr.strip()}")
    repeats = 0
    for line in res.stdout.splitlines():
        if START_MARK in line:
            repeats = 0
        elif KILL_MARK in line:
            repeats += 1
        elif repeats and "Start request repeated too quickly" in line:
            return True
    return repeats >= FAIL_FAST_REPEATS


def refused_after_kills(runj, name):
    """True when the journal's latest start ladder ended in systemd's start-limit refusal after kills.

    systemd keeps the killed run's ``Result=signal`` when the *start request* is later refused, so
    ``Result`` alone does not say a unit hit its start limit: observed 2026-12-23 03:20Z,
    light-cycle-monitor was killed 6 times by the trip sweep (03:17-03:20Z), the next start was
    refused with "Start request repeated too quickly" and Result stayed ``signal``. units-after-trip
    only consulted the sweep evidence when Result was ``start-limit-hit``, so the unit stayed failed
    for 70 min until a mind reset it. The refusal line next to the kills is the evidence; a unit
    killed repeatedly without it (an OOM loop) is not this case, and the revive stays bounded to
    one per episode.
    """
    res = runj(["-u", name, "-n", "60", "-o", "cat", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"journalctl {name} failed: {res.stderr.strip()}")
    repeats = 0
    for line in res.stdout.splitlines():
        if START_MARK in line:
            repeats = 0
        elif KILL_MARK in line:
            repeats += 1
        elif repeats and "Start request repeated too quickly" in line:
            return True
    return False


def last_kill_time(runj, name):
    """Unix time of the unit's latest Started->KILL event when it is still the last start event, else None.

    Reads timestamped journal lines; a KILL older than a later Started event is not the current failure.
    Unparseable or timestamp-free output is undecidable (None), never guessed from proximity.
    """
    res = runj(["-u", name, "-n", "60", "-o", "short-unix", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"journalctl {name} failed: {res.stderr.strip()}")
    for line in reversed(res.stdout.splitlines()):
        if START_MARK in line:
            return None
        if KILL_MARK in line:
            try:
                return float(line.split()[0])
            except (IndexError, ValueError):
                return None
    return None


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True))
    tmp.replace(path)




def trip_records(state: Path, now: float) -> list[tuple[float, str]]:
    """Readable (stamp, reason) pair for every containment trip record at or before now."""
    rows = []
    try:
        paths = sorted(state.glob("tripped-*.json"))
        paths += [state / name for name in LATCH_NAMES if (state / name).is_file()]
    except OSError:
        return rows
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        at = record.get("at") if isinstance(record, dict) else None
        if isinstance(at, (int, float)) and not isinstance(at, bool) and at <= now:
            reason = record.get("reason")
            rows.append((float(at), reason if isinstance(reason, str) and reason else "guard tripped"))
    return rows


def journal_covered(run_sysj, since: int) -> bool:
    """True when the journal still holds entries at or before ``since``, so an empty read means quiet.

    An empty window alone is ambiguous: no entries can mean a quiet host or a journal that
    rotated past the window (review of ab7c549a, 2026-12-23). journalctl's empty-window notice
    is only a convention of some output formats (`-o cat` prints nothing at all), so presence is
    decided by content: the newest entry at or before the window start. Rotation removes the
    oldest entries first, so if anything at or before ``since`` survives, nothing in the window
    was rotated away; if nothing does, the window cannot be vouched for. The probe is bounded to
    one line (``--until @since -n 1``), so it reads a few KiB whatever the window.
    """
    cover = run_sysj(["--until", f"@{since}", "-n", "1", "-o", "short-unix", "--no-pager"])
    if cover.returncode != 0:
        raise RuntimeError(f"system journal coverage failed: {cover.stderr.strip()}")
    lines = cover.stdout.strip().splitlines()
    stamp = _line_timestamp(lines[-1]) if lines else None
    return stamp is not None and stamp <= since


def check_service_timeouts(run_sysj, at: float) -> tuple[int, bool]:
    """(timeout count, journal covered the window) for the containment check around a trip stamp.

    Observed 2026-12-23 03:17Z: a host stall starved mishe-containment-check.service past its
    start timeout twice in 40 s, the 20 s sentinel status aged out, and the next successful
    check tripped with the generic reason "external sentinel missing/stale/failed". The reason
    alone cannot tell a starved sentinel from a dead guard, so read the check unit's own system
    journal lines in the window before the archive stamp. A journal that rotated past the
    window is reported as uncovered, never as "no timeout".
    """
    since, until = int(at - STALL_BEFORE_SECONDS), int(at + STALL_AFTER_SECONDS)
    res = run_sysj(["-u", CHECK_UNIT, "--since", f"@{since}", "--until", f"@{until}",
                    "-o", "short-unix", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"system journal {CHECK_UNIT} failed: {res.stderr.strip()}")
    count = sum(1 for line in res.stdout.splitlines() if CHECK_TIMEOUT_MARK in line)
    return count, journal_covered(run_sysj, since)


def latest_trip(state: Path, now: float, run_sysj=None) -> str | None:
    """Reason and age of the most recent trip record, or None when none is readable.

    Read-only and optional: a missing directory or an unreadable record is skipped, never guessed.
    The live latch carries its own reason; an archive keeps the original record unchanged.
    When ``run_sysj`` is given, a generic sentinel-stale trip within the last day also carries
    what the containment check's own system journal says about start timeouts around it.
    """
    rows = trip_records(state, now)
    if not rows:
        return None
    at, reason = max(rows)
    note = f"latest containment trip {(now - at) / 60:.1f} min ago: {reason}"
    if run_sysj is not None and reason == SENTINEL_TRIP_REASON and now - at <= ATTRIBUTION_MAX_AGE:
        try:
            count, covered = check_service_timeouts(run_sysj, at)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return note + f"; {CHECK_UNIT} timeout evidence unreadable"
        if count:
            note += (f"; {CHECK_UNIT} start timed out {count}x in the {STALL_BEFORE_SECONDS}s before the trip"
                     " (host stall starved the check and the 20 s sentinel aged out)")
        elif covered:
            note += f"; no {CHECK_UNIT} start timeout in the journal around the trip"
        else:
            note += f"; {CHECK_UNIT} timeout evidence unavailable (journal rotated past the trip)"
        try:
            gap = sentinel_loop_gap_around(run_sysj, at)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            gap = None
        if gap is not None and gap >= MAX_STATUS_AGE_SECONDS:
            note += (f"; sentinel loop gap {gap:.1f}s across the trip"
                     f" (status aged past MAX_AGE {MAX_STATUS_AGE_SECONDS:g}s)")
    return note


def sentinel_loop_gap_around(run_sysj, at: float) -> float | None:
    """Longest sentinel loop spacing in the trip attribution window, or None.

    The sentinel opens a runuser session for its io probe once per loop tick, so the
    spacing of those journal lines is the loop period. A gap at or above MAX_AGE
    means the sentinel itself went silent while holding its transition lock, not
    that the independent check was starved: the check still runs every 3 s.
    """
    since, until = int(at - STALL_BEFORE_SECONDS), int(at + STALL_AFTER_SECONDS)
    res = run_sysj(["-u", SENTINEL_UNIT, "--since", f"@{since}", "--until", f"@{until}",
                    "-o", "short-unix", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"system journal {SENTINEL_UNIT} failed: {res.stderr.strip()}")
    opened = [t for line in res.stdout.splitlines() if "session opened for user" in line
              and (t := _line_timestamp(line)) is not None]
    return max((opened[i] - opened[i - 1] for i in range(1, len(opened))), default=None)


def _line_timestamp(line: str) -> float | None:
    """Leading unix timestamp of a `journalctl -o short-unix` line, or None."""
    parts = line.split()
    if not parts:
        return None
    try:
        return float(parts[0])
    except ValueError:
        return None


def sentinel_loop_gaps(run_sysj, now: float) -> list[tuple[float, float]]:
    """(at, gap) for each gap between sentinel loop samples inside the margin window.

    Each sentinel loop iteration runs `runuser` for its user probes, so the journal's
    "session opened for user" lines place every sample in time and their spacing is the
    status write interval. The first line after the window boundary has no predecessor
    inside the window and is not counted as a gap.
    """
    since = int(now - MARGIN_WINDOW_SECONDS)
    res = run_sysj(["-u", SENTINEL_UNIT, "--since", f"@{since}", "-o", "short-unix", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"system journal {SENTINEL_UNIT} failed: {res.stderr.strip()}")
    opened = [at for line in res.stdout.splitlines() if "session opened for user" in line
              and (at := _line_timestamp(line)) is not None]
    return [(opened[i], opened[i] - opened[i - 1]) for i in range(1, len(opened))]


def check_unit_timeout_times(run_sysj, now: float) -> list[float]:
    """Timestamps of mishe-containment-check.service start timeouts inside the margin window."""
    since = int(now - MARGIN_WINDOW_SECONDS)
    res = run_sysj(["-u", CHECK_UNIT, "--since", f"@{since}", "-o", "short-unix", "--no-pager"])
    if res.returncode != 0:
        raise RuntimeError(f"system journal {CHECK_UNIT} failed: {res.stderr.strip()}")
    return [at for line in res.stdout.splitlines() if CHECK_TIMEOUT_MARK in line
            and (at := _line_timestamp(line)) is not None]


def sentinel_status_age(status_path: Path, now: float) -> float | None:
    """Seconds since the sentinel last wrote its status, or None when absent/future/unreadable."""
    try:
        record = json.loads(Path(status_path).read_text(encoding="utf-8"))
        at = record.get("at") if isinstance(record, dict) else None
        if not isinstance(at, (int, float)) or isinstance(at, bool):
            return None
        age = now - float(at)
    except (OSError, ValueError):
        return None
    return age if age >= 0 else None


def sentinel_margin(now: float, run_sysj, *, status_path: Path = SENTINEL_STATUS,
                    trip_stamps=()) -> tuple[bool, str]:
    """Return (at_risk, line) for the sentinel's pre-trip margin.

    Read-only. ``at_risk`` is True when a check-unit start timeout or a loop gap at or above
    MARGIN_ALERT_GAP_SECONDS occurred inside the last MARGIN_ALERT_SECONDS and no recorded
    containment trip sits in that same window (a trip already explains the stall). Unreadable
    margin evidence is reported UNKNOWN and never alerts.
    """
    try:
        gaps = sentinel_loop_gaps(run_sysj, now)
        timeouts = check_unit_timeout_times(run_sysj, now)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return False, f"sentinel margin UNKNOWN: {exc}"
    age = sentinel_status_age(status_path, now)
    age_text = "UNKNOWN" if age is None else f"{age:.1f}s"
    if gaps:
        at, gap = max(gaps, key=lambda row: row[1])
        gap_text = f"{gap:.1f}s against MAX_AGE {MAX_STATUS_AGE_SECONDS:g}s (margin {MAX_STATUS_AGE_SECONDS - gap:.1f}s)"
    else:
        gap_text = f"none against MAX_AGE {MAX_STATUS_AGE_SECONDS:g}s"
    minutes = MARGIN_WINDOW_SECONDS // 60
    line = (f"sentinel margin: status age {age_text} now; max loop gap {gap_text} in the last {minutes} min; "
            f"check-unit start timeouts {len(timeouts)} in the last {minutes} min")
    recent_trip = any(at >= now - MARGIN_ALERT_SECONDS for at in trip_stamps)
    recent_gap = any(at >= now - MARGIN_ALERT_SECONDS and gap >= MARGIN_ALERT_GAP_SECONDS for at, gap in gaps)
    recent_timeout = any(at >= now - MARGIN_ALERT_SECONDS for at in timeouts)
    return ((recent_gap or recent_timeout) and not recent_trip), line


def evaluate(state: dict, *, now: float, latch_present: bool, run, runj, act: bool, grace: float, persist=None,
             trip_stamps=(), trip_intervals=()):
    """Return (exit_code, lines, new_state). Pure except for the injected run/runj/persist calls.

    ``trip_stamps`` are the recorded containment trip times: a Restart=no unit killed by the sweep
    is attributed only when its kill falls in the window around one of them.
    ``persist(new_state)`` is called before each start, so the started flag is on disk before the start can
    happen. If it raises OSError the start is skipped (no start without a recorded flag).
    """
    if latch_present:
        return 0, ["latch present: units are held by design; no episodes"], {}
    lines, dead_names, vanished_names, new_state, errors = [], [], [], {}, []
    names = enabled_units(run)
    visited = set()
    for name in names:
        visited.add(name)
        if name in DELIBERATE:
            continue
        # A failure on one unit must not lose the episodes already recorded for the others.
        try:
            props = unit_props(run, name)
            if props.get("LoadState", "loaded") == "not-found":
                # Enabled in the unit-file listing but systemd has no unit file for it (a wiped
                # unit dir: 2026-12-10 02:27Z, 152 units gone, every wake start refused for
                # ~10 min with only a journal line). ActiveState is "inactive" then, so the
                # dead-after-trip branch below never saw it. No episode state: a start cannot
                # succeed until a sync reinstalls the file, and it is reported every run.
                vanished_names.append(name)
                continue
            if props.get("ActiveState") == "active":
                continue
            if props.get("Restart", "no") == "no":
                # A one-shot running during the trip is killed mid-run: failed with
                # Result=signal and no Restart policy, so the skip and start-limit branches
                # never see it. Revive it only when its kill timestamp sits in a recorded
                # trip's sweep window; an unrelated SIGKILL (OOM, manual kill) stays out.
                if props.get("Result") != "signal" or not in_stopped_subtree(props, name):
                    continue
                killed = last_kill_time(runj, name)
                if killed is None or not any(
                        at - TRIP_KILL_BEFORE_SECONDS <= killed <= at + TRIP_KILL_AFTER_SECONDS
                        for at in trip_stamps):
                    continue
            elif not in_stopped_subtree(props, name):
                continue
            start_limit = props.get("Result") == "start-limit-hit"
            refused = start_limit
            if props.get("Restart", "no") != "no":
                skip = last_event_is_skip(runj, name)
                if not skip and last_event_is_generic_skip(runj, name):
                    # The generic wording does not name the condition; corroborate it with a kill
                    # inside a recorded containment trip sweep window.
                    killed = last_kill_time(runj, name)
                    skip = killed is not None and any(
                        at - TRIP_KILL_BEFORE_SECONDS <= killed <= at + TRIP_KILL_AFTER_SECONDS
                        for at in trip_stamps)
                if not skip and props.get("Result") == "signal":
                    # A Restart=on-failure/always unit the guard's stop transaction settled after the
                    # trip kill reads Result=signal, inactive, with "Stopped" as the last event and
                    # no latch-skip line (2026-12-16 19:41Z android-body services). Corroborate the
                    # stop with a kill timestamp inside a recorded trip sweep window.
                    killed = last_kill_time(runj, name)
                    skip = killed is not None and any(
                        at - TRIP_KILL_BEFORE_SECONDS <= killed <= at + TRIP_KILL_AFTER_SECONDS
                        for at in trip_stamps)
                if not skip and journal_empty(runj, name):
                    # The journal rotated past this unit's last start/skip (2026-12-22: light-cycle-monitor
                    # died at 15:06Z inside the 15:04-15:23Z trip, restart skipped by the latch, journal
                    # then rotated and the check read it as clean). The unit's own exit timestamp still
                    # places the death inside a recorded trip interval, between latch write and clear.
                    exit_ts = parse_unix_timestamp(props.get("ExecMainExitTimestamp"))
                    skip = exit_ts is not None and any(
                        start <= exit_ts <= cleared for start, cleared in trip_intervals)
                refused = start_limit or (props.get("Result") == "signal"
                                          and refused_after_kills(runj, name))
                if not (skip or (refused and died_to_trip_sweep(runj, name))):
                    continue
            episode = state.get(name, {"dead_since": now, "started": False})
            age = now - float(episode["dead_since"])
            new_state[name] = episode
            dead_names.append(name)
            line = f"{name} dead {age / 60:.1f} min after trip"
            if act and age >= grace and not episode.get("started"):
                # Mark the episode started and persist it before the calls: a failing, raising or killed
                # start is still one start, and a run killed between them cannot repeat it.
                episode["started"] = True
                episode["started_at"] = now
                if persist is not None:
                    # Units not visited yet keep their saved episodes, so a kill after this save cannot forget them.
                    carried = {k: state[k] for k in names if k not in visited and k in state}
                    try:
                        persist({**carried, **new_state})
                    except OSError as exc:
                        episode["started"] = False
                        episode.pop("started_at", None)
                        lines.append(f"{name} dead {age / 60:.1f} min after trip; not started: state not saved ({exc})")
                        continue
                detail = ""
                if refused:
                    # A plain start is refused until the start limit resets; reset-failed clears it.
                    res = run(["reset-failed", name])
                    detail += f"reset-failed exit {res.returncode}; "
                res = run(["start", name])
                line += f"; {detail}started once (exit {res.returncode})"
            lines.append(line)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(f"{name}: {exc}")
            if name in state and name not in new_state:
                new_state[name] = state[name]
    if errors:
        return 3, [f"cannot observe {len(errors)} unit(s): " + "; ".join(errors)] + lines, new_state
    if vanished_names:
        head = f"enabled units systemd cannot load: {len(vanished_names)}"
        return 2, [head] + [f"{name}: enabled but no unit file (run `mishe sync`)" for name in vanished_names] + lines, new_state
    if dead_names:
        head = f"dead after trip: {len(dead_names)}"
        return 2, [head] + lines, new_state
    return 0, ["dead after trip: 0"], {}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--home", required=True, help="site home (state file lives here)")
    parser.add_argument("--act", action="store_true", help="start a unit dead past --grace, once per episode")
    parser.add_argument("--grace", type=float, default=GRACE_SECONDS)
    args = parser.parse_args(argv)
    state_path = Path(args.home) / STATE_NAME
    now = time.time()
    try:
        code, lines, new_state = evaluate(load_state(state_path), now=now, latch_present=LATCH.exists(),
                                          run=run_systemctl, runj=run_journal, act=args.act, grace=args.grace,
                                          persist=lambda st: save_state(state_path, st),
                                          trip_stamps=[at for at, _ in trip_records(GUARD_STATE, now)],
                                          trip_intervals=trip_intervals(GUARD_STATE, now))
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"units-after-trip: cannot observe: {exc}")
        return 3
    # Saved even when some unit could not be read, so a start already made is never repeated.
    try:
        save_state(state_path, new_state)
    except OSError as exc:
        # A start may already have happened; say so instead of crashing with a traceback.
        print("\n".join(lines))
        print(f"units-after-trip: cannot save state, a start may not be recorded: {exc}")
        return 3
    # The unit enumeration can take seconds; read the margin against a fresh clock so the
    # continuously rewritten status file is not mistaken for a future stamp.
    margin_now = time.time()
    trip = latest_trip(GUARD_STATE, margin_now, run_sysj=run_system_journal)
    at_risk, margin = sentinel_margin(
        margin_now, run_system_journal,
        trip_stamps=[at for at, _ in trip_records(GUARD_STATE, margin_now)])
    if LATCH.exists():
        # While the latch is held the units are contained by design; the margin is read-only.
        at_risk = False
    if code == 0 and at_risk:
        print("\n".join([f"sentinel at risk: {margin}"] + lines + ([trip] if trip else [])))
        return 2
    print("\n".join(lines + ([trip] if trip else []) + [margin]))
    return code


if __name__ == "__main__":
    sys.exit(main())

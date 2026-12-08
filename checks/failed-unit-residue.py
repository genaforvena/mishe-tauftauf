#!/usr/bin/env python3
"""Detector: user units left in the failed state long after they failed.

Observed 2026-12-08: during the 03:36-03:38Z CPU starvation the failure reporters themselves
(mishe-failed@mishe-producer-*.service.service) hit TimeoutStartSec, so the producers' failures were
never reported as signals. Those units stayed failed for hours and the producer signals read GREEN,
so nothing named the residue. This check lists the user units systemd reports as failed and turns
lost failure report cannot stay invisible.

A repeating failure is residue too, even when each failure is fresh. Observed 2026-12-08:
``bssh-human-typed-relay.service`` runs from a 5-minute timer and fails every run (its ExecStart named
a check file absent from its release), so it re-entered failed 17 times in one hour and was never
older than --max-age at a sample: the age test alone said GREEN while the unit had been failing
continuously for days, had no OnFailure signal, and was not in unit-restart-churn's watched set. A
unit whose current failure is not older than --max-age is therefore RED when the journal shows its
identical failure line at least --min-repeats times inside --repeat-window seconds.

It reads only ``systemctl --user list-units --state=failed``, each unit's
``InactiveEnterTimestampMonotonic`` (the time it entered the failed state, on the monotonic clock
measured against /proc/uptime), and, for units that are not old, the journal's repeated failure
lines. It does not reset anything: a reset would erase the state the operator and the journal still
need. Journal evidence is the record.

Exit status:
  0  no failed user unit is older than --max-age, or repeating (GREEN)
  2  at least one failed user unit is older than --max-age or repeating (RED), names in the line
  3  undecidable: systemctl or /proc/uptime unreadable, or a failed unit has no timestamp (UNKNOWN)
"""

from __future__ import annotations

import argparse
import subprocess
import sys

REPEAT_WINDOW_SECONDS = 900
MIN_REPEATS = 3
#: The journal's own phrasing for a unit's run ending badly; counted per unit over the window.
FAILURE_MARK = ": Failed with result"
MAX_AGE_SECONDS = 3600
UNIT_SUFFIXES = (".service", ".socket", ".timer", ".path", ".mount")


def read_uptime(path: str = "/proc/uptime") -> float | None:
    try:
        with open(path) as handle:
            return float(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def failed_units(run) -> list[str] | None:
    """Names of failed user units, or None when systemctl cannot be read."""
    res = run(["systemctl", "--user", "list-units", "--state=failed", "--no-legend", "--plain"])
    if res.returncode != 0:
        return None
    names = []
    for line in res.stdout.splitlines():
        for token in line.split():
            if token.endswith(UNIT_SUFFIXES):
                names.append(token)
                break
    return names


def failed_since_monotonic(run, unit: str) -> float | None:
    """Seconds since boot at which the unit entered the failed state, or None when unknown."""
    res = run(["systemctl", "--user", "show", unit, "-p", "InactiveEnterTimestampMonotonic", "--value"])
    if res.returncode != 0:
        return None
    raw = res.stdout.strip()
    try:
        return int(raw) / 1_000_000
    except ValueError:
        return None


def failure_repeats(run, units: list[str], window: float) -> dict[str, int] | None:
    """How many times each unit failed inside ``window`` seconds, or None when the journal is unreadable.

    A unit that re-enters failed from a timer is never old at a sample, so the age test alone cannot
    see it. The journal's per-unit ``Failed with result`` line is the record of each run ending badly;
    counting it is the only evidence on disk that the failure is continuous rather than fresh.
    """
    res = run(["journalctl", "--user", "--since", f"-{int(window)}s", "--no-pager", "-o", "cat"])
    if res.returncode != 0:
        return None
    counts = {name: 0 for name in units}
    for line in res.stdout.splitlines():
        if FAILURE_MARK not in line:
            continue
        name = line.partition(FAILURE_MARK)[0].strip()   # "unit.service: Failed with result ..."
        if name in counts:
            counts[name] += 1
    return counts


def classify(units: dict[str, float | None], uptime: float, max_age: float,
             repeats: dict[str, int | None] | None = None,
             min_repeats: int = MIN_REPEATS) -> tuple[int, str]:
    """Return (exit code, line) for failed units mapped to the boot-relative second they failed at.

    ``repeats`` maps a failed unit to how often it failed inside the repeat window (None when the
    journal could not be read). A unit younger than ``max_age`` is still RED when it repeated at
    least ``min_repeats`` times: a timer-driven unit that fails every run never ages.
    """
    if not units:
        return 0, "GREEN: no failed user unit"
    unknown = [name for name, since in units.items() if since is None]
    ages = {name: uptime - since for name, since in units.items() if since is not None}
    old = sorted(((age, name) for name, age in ages.items() if age > max_age), reverse=True)
    repeats = repeats or {}
    repeating = sorted(((count, name) for name, count in repeats.items()
                        if isinstance(count, int) and count >= min_repeats
                        and (name not in ages or ages[name] <= max_age)), reverse=True)
    causes = []
    if old:
        shown = ", ".join(f"{name} {age / 60:.0f} min" for age, name in old[:12])
        more = f" (+{len(old) - 12} more)" if len(old) > 12 else ""
        causes.append(f"{len(old)} failed user unit(s) older than {max_age / 60:.0f} min not reset: "
                      f"{shown}{more}; the failure reports for these were lost or never ran")
    if repeating:
        shown = ", ".join(f"{name} x{count}" for count, name in repeating[:12])
        causes.append(f"{len(repeating)} failed user unit(s) repeating (each failure younger than "
                      f"{max_age / 60:.0f} min, so the age test alone called them fresh): {shown}")
    if causes:
        return 2, "RED: " + "; ".join(causes)
    if unknown:
        return 3, f"UNKNOWN: failed user unit(s) without a failure timestamp: {', '.join(unknown)}"
    unmeasured = sorted(name for name, count in repeats.items() if count is None)
    if unmeasured:
        return 3, (f"UNKNOWN: {len(units)} failed user unit(s) younger than {max_age / 60:.0f} min, "
                   f"but the journal is unreadable so a repeating failure cannot be ruled out: "
                   f"{', '.join(unmeasured)}")
    return 0, (f"GREEN: {len(units)} failed user unit(s), all newer than {max_age / 60:.0f} min "
               "and not repeating")


def sample(run, uptime: float | None, max_age: float,
           repeat_window: float = REPEAT_WINDOW_SECONDS,
           min_repeats: int = MIN_REPEATS) -> tuple[int, str]:
    if uptime is None:
        return 3, "UNKNOWN: /proc/uptime is unreadable"
    names = failed_units(run)
    if names is None:
        return 3, "UNKNOWN: systemctl --user list-units --state=failed could not be read"
    units = {name: failed_since_monotonic(run, name) for name in names}
    # Only units the age test would call fresh need the journal: an old unit is RED anyway.
    fresh = [name for name, since in units.items() if since is not None and uptime - since <= max_age]
    repeats: dict[str, int | None] | None = None
    if fresh:
        counts = failure_repeats(run, fresh, repeat_window)
        repeats = {name: None for name in fresh} if counts is None else counts
    return classify(units, uptime, max_age, repeats, min_repeats)


def _run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=30)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-age", type=float, default=MAX_AGE_SECONDS,
                        help="seconds a failed unit may stay failed before it is RED (default 3600)")
    parser.add_argument("--repeat-window", type=float, default=REPEAT_WINDOW_SECONDS,
                        help="seconds of journal searched for repeated failures (default 900)")
    parser.add_argument("--min-repeats", type=int, default=MIN_REPEATS,
                        help="failures of one unit inside the window that make it RED (default 3)")
    args = parser.parse_args(argv)
    try:
        code, line = sample(_run, read_uptime(), args.max_age, args.repeat_window,
                            args.min_repeats)
    except (OSError, subprocess.SubprocessError) as error:
        code, line = 3, f"UNKNOWN: {error}"
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

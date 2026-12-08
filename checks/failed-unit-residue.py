#!/usr/bin/env python3
"""Detector: user units left in the failed state long after they failed.

Observed 2026-12-08: during the 03:36-03:38Z CPU starvation the failure reporters themselves
(mishe-failed@mishe-producer-*.service.service) hit TimeoutStartSec, so the producers' failures were
never reported as signals. Those units stayed failed for hours and the producer signals read GREEN,
so nothing named the residue. This check lists the user units systemd reports as failed and turns
the ones that failed longer ago than --max-age seconds into a RED with their names, so a starved or
lost failure report cannot stay invisible.

It reads only ``systemctl --user list-units --state=failed`` and each unit's
``InactiveEnterTimestampMonotonic`` (the time it entered the failed state, on the monotonic clock
measured against /proc/uptime). It does not reset anything: a reset would erase the state the
operator and the journal still need. Journal evidence is the record.

Exit status:
  0  no failed user unit is older than --max-age (GREEN)
  2  at least one failed user unit is older than --max-age (RED), names and ages in the line
  3  undecidable: systemctl or /proc/uptime unreadable, or a failed unit has no timestamp (UNKNOWN)
"""
from __future__ import annotations

import argparse
import subprocess
import sys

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


def classify(units: dict[str, float | None], uptime: float, max_age: float) -> tuple[int, str]:
    """Return (exit code, line) for failed units mapped to the boot-relative second they failed at."""
    if not units:
        return 0, "GREEN: no failed user unit"
    unknown = [name for name, since in units.items() if since is None]
    ages = {name: uptime - since for name, since in units.items() if since is not None}
    old = sorted(((age, name) for name, age in ages.items() if age > max_age), reverse=True)
    if old:
        shown = ", ".join(f"{name} {age / 60:.0f} min" for age, name in old[:12])
        more = f" (+{len(old) - 12} more)" if len(old) > 12 else ""
        return 2, (f"RED: {len(old)} failed user unit(s) older than {max_age / 60:.0f} min not reset: "
                   f"{shown}{more}; the failure reports for these were lost or never ran")
    if unknown:
        return 3, f"UNKNOWN: failed user unit(s) without a failure timestamp: {', '.join(unknown)}"
    return 0, f"GREEN: {len(units)} failed user unit(s), all newer than {max_age / 60:.0f} min"


def sample(run, uptime: float | None, max_age: float) -> tuple[int, str]:
    if uptime is None:
        return 3, "UNKNOWN: /proc/uptime is unreadable"
    names = failed_units(run)
    if names is None:
        return 3, "UNKNOWN: systemctl --user list-units --state=failed could not be read"
    units = {name: failed_since_monotonic(run, name) for name in names}
    return classify(units, uptime, max_age)


def _run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=30)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-age", type=float, default=MAX_AGE_SECONDS,
                        help="seconds a failed unit may stay failed before it is RED (default 3600)")
    args = parser.parse_args(argv)
    try:
        code, line = sample(_run, read_uptime(), args.max_age)
    except (OSError, subprocess.SubprocessError) as error:
        code, line = 3, f"UNKNOWN: {error}"
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

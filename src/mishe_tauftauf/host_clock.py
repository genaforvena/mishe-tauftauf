"""Decode whether this host's wall clock is NTP-synchronized.

Every freshness and delayed-at-receipt verdict compares a phone's clock with
this host's clock. ``timedatectl`` is the only local source that says whether
that clock is disciplined. This adapter runs it once, with a bound, and decodes
its ``key=value`` lines so the consumer gets named fields instead of raw text.

Boundaries: a missing tool, a timeout, a non-zero exit or an absent field
yields an empty mapping, which the consumer reports as UNKNOWN. Nothing here
sets or repairs the clock.
"""

from __future__ import annotations

import subprocess
from subprocess import TimeoutExpired

TIMEDATECTL_FIELDS = ("NTPSynchronized", "NTP")


def parse_timedatectl(text: str) -> dict[str, str]:
    """Return the ``key=value`` pairs of ``timedatectl show`` output."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def read_ntp_fields(timeout_s: float = 5.0) -> dict[str, str]:
    """Return the NTP fields from ``timedatectl``, or an empty mapping."""
    command = ["timedatectl", "show"]
    for name in TIMEDATECTL_FIELDS:
        command += ["-p", name]
    try:
        completed = subprocess.run(command, capture_output=True, text=True,
                                   timeout=timeout_s, check=False)
    except (OSError, TimeoutExpired):
        return {}
    if completed.returncode != 0:
        return {}
    return parse_timedatectl(completed.stdout)

"""Literal boundary for dispatch queue ticket filenames.

``Supervisor`` writes tickets named ``.dispatch.ticket-NNNNNNNN`` in the
dispatch root and reads the queue number back from existing filenames to
order waiting starts. This module owns that filename form; the supervisor
consumes the decoded integer, or ``None`` when the name carries no number.
"""
from __future__ import annotations

PREFIX = ".dispatch.ticket-"
REPLAY_SUFFIX = ".replay"
"""Sidecar suffix on a ticket name for a start whose role has a pending replay."""


def ticket_number(name: str) -> int | None:
    """The queue number in a ticket filename, or ``None`` without one."""
    if not name.startswith(PREFIX):
        return None
    try:
        return int(name.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return None


def replay_marker_name(ticket_name: str) -> str:
    """Sidecar filename marking ``ticket_name`` as a pending-replay start."""
    return ticket_name + REPLAY_SUFFIX

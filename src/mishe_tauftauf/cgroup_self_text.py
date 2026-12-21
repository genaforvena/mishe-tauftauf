"""Boundary adapter: decodes this process's cgroup v2 membership and counter text.

``/proc/self/cgroup`` lines (``0::/path``) and single-value cgroup counter
files are external representations, so they are decoded here and nowhere else.
Consumers act on the decoded relative path and stripped counter text.
"""
from __future__ import annotations


def parse_own_cgroup(text: str) -> str | None:
    """The cgroup v2 path from a ``/proc/self/cgroup`` body, or None when absent."""
    for line in text.splitlines():
        if line.startswith("0::"):
            return line.split("::", 1)[1]
    return None


def relative_cgroup_path(rel: str) -> str:
    """``rel`` without its leading slash, for joining under a cgroup root."""
    return rel.lstrip("/")


def strip_counter_text(text: str) -> str:
    """A single-value cgroup file body, stripped."""
    return text.strip()


def parse_memory_events(text: str) -> dict[str, int | None]:
    """The ``memory.events`` counters as ``{name: count}``; a non-integer count is None.

    ``memory.events`` lines are ``<event> <count>`` (``high N``, ``max N``, ...). A malformed
    or unreadable value stays None so a caller can tell missing evidence from a measured zero.
    """
    events: dict[str, int | None] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        value = parts[1]
        events[parts[0]] = int(value) if value.isdigit() else None
    return events

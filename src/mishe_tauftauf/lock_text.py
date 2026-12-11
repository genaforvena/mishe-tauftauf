"""Literal boundary for the diagnostic holder record a lock owner writes.

Both the start-ledger lock (``wake._ledger_update``) and the next-due lock
(``arm.replacement_lock``) write one line on acquisition --
``pid=<pid> since=<UTC> argv=<command>`` -- so a waiter that times out can say
who held the lock and for how long instead of only that it was held. This module
owns the record's text form; callers consume the decoded line.

The record is diagnostic evidence, never authority: a missing or malformed line
decodes to whatever it contains, and no caller trusts it to decide liveness.
"""
from __future__ import annotations

HOLDER_LIMIT = 300


def holder_line(text: str) -> str:
    """The holder record as one bounded line, or '' when the record is empty."""
    return " ".join(text.split())[:HOLDER_LIMIT]

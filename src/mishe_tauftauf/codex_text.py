"""Literal boundary for the codex CLI's external text: rollout files and the ``--json`` stream.

The codex CLI writes two kinds of text this engine reads: its session rollouts under
``~/.codex/sessions`` (``rate_limits`` readings, the only account evidence used) and the
JSONL event stream of one ``codex exec`` run (the effects, the errors). Both are external
protocol text, so every decode, split, timestamp and JSON read lives here. The callers
(``codex_usage`` and ``engine_codex``) judge windows, effects and errors; they never parse.

A malformed line yields None and is skipped by the caller. Nothing here trusts the text.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone


def parse_timestamp(stamp) -> float | None:
    """Epoch seconds of an ISO-8601 stamp such as ``2026-11-08T10:00:00Z``, or None."""
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except ValueError:
        return None


def stamp(epoch) -> str:
    """The UTC ``HH:MMZ`` form a person reads for an epoch, or ``?`` for a value that is not a number."""
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool):
        return "?"
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%H:%MZ")


def until_stamp(epoch, now: float | None = None) -> str:
    """``that window resets HH:MMZ`` for a reset later today, else a UTC date: ``that window resets 22 Dec 18:10Z``.

    A bare ``HH:MMZ`` reads as the next occurrence of that clock time, and codex's window resets
    are a day or more ahead (5 h and 7 d windows), so the refusal reason said "resets 18:10Z" for
    a reset 20 h away and every reader took it for the past (steward, 2026-12-21).
    """
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool):
        return "that window resets ?"
    at = datetime.fromtimestamp(epoch, timezone.utc)
    today = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).date()
    clock = at.strftime("%H:%MZ")
    when = clock if at.date() == today else f"{at:%d %b} {clock}"
    return f"that window resets {when}"


def tail_lines(data: bytes, *, cut: bool) -> list[str]:
    """Lines of a byte tail; when ``cut`` the first line may be a fragment and is dropped."""
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if cut else lines


def json_line(line: str) -> dict | None:
    """The JSON object on one stream line, or None for a non-object, malformed or blank line."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def event_type(event: dict) -> str:
    value = event.get("type")
    return value if isinstance(value, str) else ""


def is_item_event(event: dict) -> bool:
    """True for an ``item.*`` event; the caller checks the item kind."""
    return event_type(event).startswith("item.")


def error_message(event: dict) -> str | None:
    """The provider text of an ``error``/``turn.failed`` event, or None for any other event.

    The CLI reports a refusal in two shapes (measured 2026-12-13): a top-level
    ``error`` event carrying ``message``, and ``turn.failed`` carrying
    ``error: {message}``. Both are external protocol text, so the shape read
    lives here; the caller decides what the text means.
    """
    if event_type(event) not in ("error", "turn.failed"):
        return None
    error = event.get("error")
    text = error.get("message") if isinstance(error, dict) else error
    if not isinstance(text, str) or not text:
        text = event.get("message")
    return text if isinstance(text, str) and text else None

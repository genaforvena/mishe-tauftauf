"""Literal boundary for a RouterAI chat-completion body.

The text-to-text model on RouterAI answers ``POST /api/v1/chat/completions`` with
one document per run: a list of choices, each with a message whose ``content`` is
the text to read out, plus a ``usage`` object that carries the credits spent.

A reasoning model fills ``message.reasoning`` first and only then ``content``, so
a run cut by ``max_tokens`` returns ``content: ""`` with ``finish_reason``
``length``: observed 2026-12-18 on a 20-token probe. That shape is reported as a
truncated answer, never as an empty one, so the caller does not blame the model
for a budget the caller set.
"""
from __future__ import annotations

import json

FINISH_LENGTH = "length"


def reply(body: bytes) -> str:
    """The assistant text of one chat-completion body, or "" when the body carries none.

    A body that is not JSON, not an object, or has no message is no text: the caller reports
    a failure with its own words instead of an exception class standing in for a reason."""
    try:
        document = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(document, dict):
        return ""
    choices = document.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return ""
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    return content if isinstance(content, str) else ""


def truncated(body: bytes) -> bool:
    """True when the run stopped on the output budget rather than at the end of an answer."""
    try:
        choices = json.loads(body).get("choices")
    except (ValueError, AttributeError):
        return False
    return (isinstance(choices, list) and bool(choices) and isinstance(choices[0], dict)
            and choices[0].get("finish_reason") == FINISH_LENGTH)


def cost(body: bytes) -> float | None:
    """Credits the body reports for the call, else None; a missing usage is unknown, not zero."""
    try:
        usage = json.loads(body).get("usage")
    except (ValueError, AttributeError):
        return None
    if not isinstance(usage, dict):
        return None
    value = usage.get("cost")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)

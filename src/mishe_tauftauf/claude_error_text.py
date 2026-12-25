"""Literal boundary for the Claude CLI's result document.

``claude -p --output-format json`` writes one JSON object per run: the session's
usage, the model's turns and, when the provider refused, the API error and the
message the user saw. Every decode, split and date reading lives here, so the
engine judges plain values and never parses the CLI's text itself.

The recorded refusal of 2026-11-17 (a weekly limit spent) is the shape this
module reads: ``is_error`` true, ``api_error`` ``usage_limit_reached``,
``api_error_status`` 429, ``api_error_origin`` ``first_party``, zero tokens and
``duration_api_ms`` zero, with the text "You've hit your weekly limit · resets
Nov 18, 3am (UTC)". A run that shows inference (tokens, turns or API time) had
already acted, so its effect is unknown rather than absent.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

RESET_HORIZON_S = 31 * 86400
"""Farthest ahead a named quota reset may be before it is treated as stale text."""

MONTHS = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
          "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}

# The provider's own words for an account that cannot pay for another call: a spent weekly
# window, a spent plan, an empty balance. The first-party usage limit is named by the API
# field, the others by the message the user saw.
QUOTA_MARKERS = ("usage_limit_reached", "weekly limit", "usage limit", "insufficient_balance",
                 "credit balance is too low", "quota exceeded", "out of credits")

# A provider that answers a rate limit is not out of quota: the same request may succeed
# minutes later, so the router falls through at once and cools only that role.
RATE_LIMIT_MARKERS = ("rate_limit_error", "rate limit", "too many requests", "429 rate limit")

RESET = re.compile(r"resets\s+(?:(?P<month>[A-Z][a-z]{2})\s+(?P<day>\d{1,2}),\s*)?"
                    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<period>am|pm)\s*\(UTC\)")
# Codex's ChatGPT-account refusal names the date with a year and a comma and no zone:
# "... or try again at Dec 24th, 2026 6:22 PM." (measured 2026-12-23 pub/senses streams).
# Read separately from RESET so the Claude message's form stays unaffected.
RESET_DATED = re.compile(r"try again at\s+(?P<month>[A-Z][a-z]{2})\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,\s*"
                        r"(?P<year>\d{4})\s+(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<period>[AaPp][Mm])")


def load(path: Path) -> dict | None:
    """The run's result document, or None when it is missing, unreadable or not an object."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def inferred(document) -> bool:
    """True when the document shows the model actually answered.

    A tool call needs a model turn, and a model turn needs inference, so zero tokens with
    zero turns and zero API time means nothing ran: the refusal came before any effect.
    """
    if not isinstance(document, dict):
        return False
    usage = document.get("usage")
    if isinstance(usage, dict):
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                    "cache_creation_input_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return True
    turns = document.get("num_turns")
    if isinstance(turns, int) and not isinstance(turns, bool) and turns > 1:
        return True
    duration = _number(document.get("duration_api_ms"))
    return duration is not None and duration > 0


def refusal(document) -> str | None:
    """The provider's refusal text for a failed run, else None.

    The API field names the error and the result text names what the user saw; the first
    part is what classifies, the second carries the reset time.
    """
    if not isinstance(document, dict) or document.get("is_error") is not True:
        return None
    parts = [part for part in (document.get("api_error"), document.get("result"))
             if isinstance(part, str) and part.strip()]
    return " ".join(parts)[:300] if parts else None


def is_quota_error(text: str | None) -> bool:
    """True when the refusal says the account is out of quota rather than merely slow."""
    if not text:
        return False
    low = text.lower()
    return any(marker in low for marker in QUOTA_MARKERS)


def api_status(document) -> int | None:
    """The HTTP status of a failed run's API error, or None when the document names none.

    Read for a short cause class in a summary (``fleet_budget``'s no-yield split), where
    the refusal text would split one cause into a row per sample.
    """
    if not isinstance(document, dict):
        return None
    status = document.get("api_error_status")
    if isinstance(status, bool) or not isinstance(status, int):
        return None
    return status


def is_rate_limit_error(text: str | None) -> bool:
    """True when the refusal says the provider is rate limiting the request."""
    if not text:
        return False
    low = text.lower()
    return any(marker in low for marker in RATE_LIMIT_MARKERS)


# A CLI login that can no longer authenticate at all (expired or past its time limit).
# Measured 2026-12-25 19:36-20:23Z: 139 wakes selected the Claude safety net, got
# "Failed to authenticate: this login reached its time limit and cannot be renewed"
# before any tool call, and ended api_error with no yield; the router kept re-selecting
# it because the safety net was never cooled. Distinct from a per-model refusal: every
# role on the login fails the same way until a human renews it.
AUTH_DEAD_MARKERS = ("failed to authenticate", "login reached its time limit",
                     "cannot be renewed")


def is_dead_login(text: str | None) -> bool:
    """True when the refusal says the CLI login itself can no longer authenticate."""
    if not text:
        return False
    low = text.lower()
    return any(marker in low for marker in AUTH_DEAD_MARKERS)


# An account that cannot pay for another call is distinct from a spent quota window:
# the same request never succeeds until the human pays, so a retry ladder spends
# attempts on a lane that is dead rather than slow (measured 2026-12-01: 11 of 35
# unreviewed releases carried this refusal and kept arming 3600s rungs for it).
PAYMENT_MARKERS = ("payment is past due", "claude subscription",
                   # The same dead lane worded by the provider's other messages: an account that
                   # cannot pay for another call. These markers also appear in QUOTA_MARKERS,
                   # where engine_claude reads them for fallback and cooling; the review ladder
                   # must not spend a rung on them here (checked on the 446 review errors
                   # recorded in the live site: none of these wordings appear, so nothing
                   # already behaviour changes).
                   "insufficient_balance", "credit balance is too low")


def is_payment_error(text: str | None) -> bool:
    """True when the refusal says the subscription cannot pay for another call."""
    if not text:
        return False
    low = text.lower()
    return any(marker in low for marker in PAYMENT_MARKERS)


# A review request larger than the checker's input budget can never fit on a
# retry: the identical request is rebuilt and refused again. Detected by the
# size guard's own words ("exceeds N-byte budget", "over the CLI turn limit",
# "exceeds checker input budget"), not by any one budget number, so a budget
# raise still stops the same futile ladder. Measured 2026-12-14: release
# 97373defe6f4 carried "complete review request exceeds 1750000-byte budget
# after optional context removal; split the release" with a rung armed
# 28800s out: eight rungs of certain refusal.
OVERSIZE_MARKERS = ("byte budget", "exceeds checker input budget",
                    "over the cli turn limit", "no truncation permitted",
                    "no optional context left to drop")


def is_oversize_review_error(text: str | None) -> bool:
    """True when the review failed because its request exceeds the input budget."""
    if not text:
        return False
    low = text.lower()
    return any(marker in low for marker in OVERSIZE_MARKERS)


def _dated_reset(text: str, now: float) -> float | None:
    """The year-dated Codex reset ("try again at Dec 24th, 2026 6:22 PM"), if any."""
    dated = RESET_DATED.search(text)
    if dated is None:
        return None
    # A year-dated reset is exact: no year inference and no daily roll-over, so a
    # date already past is stale text, not tomorrow.
    parts = dated.groupdict()
    month = MONTHS.get(parts["month"])
    hour, minute = int(parts["hour"]), int(parts["minute"])
    if month is None or hour > 12 or minute > 59:
        return None
    period = parts["period"].lower()
    if period == "pm" and hour != 12:
        hour += 12
    elif period == "am" and hour == 12:
        hour = 0
    try:
        exact = datetime(int(parts["year"]), month, int(parts["day"]), hour, minute,
                         tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
    return exact if now < exact <= now + RESET_HORIZON_S else None


def _relative_reset(text: str, now: float) -> float | None:
    """The Claude reset ("resets Nov 18, 3am (UTC)" / "resets 1:10am (UTC)"), if any."""
    match = RESET.search(text)
    if match is None:
        return None
    parts = match.groupdict()
    # Session resets are rolling five-hour windows, so a time-only refusal can
    # be mapped to its next daily clock occurrence. Weekly resets are tied to a
    # fixed weekday; without that date, scheduling tomorrow could run days early.
    if not parts["month"] and not any(marker in text.lower() for marker in
                                       ("5-hour limit", "five-hour limit", "session limit")):
        return None
    month = MONTHS.get(parts["month"]) if parts["month"] else None
    if parts["month"] and month is None:
        return None
    hour = int(parts["hour"])
    minute = int(parts["minute"] or 0)
    if hour > 12 or minute > 59:
        return None
    if parts["period"] == "pm" and hour != 12:
        hour += 12
    elif parts["period"] == "am" and hour == 12:
        hour = 0
    stamp = datetime.fromtimestamp(now, timezone.utc)
    try:
        when = (datetime(stamp.year, month, int(parts["day"]), hour, minute, tzinfo=timezone.utc)
                if month is not None else
                datetime(stamp.year, stamp.month, stamp.day, hour, minute, tzinfo=timezone.utc))
    except ValueError:
        return None
    if when.timestamp() <= now:
        when = when.replace(year=stamp.year + 1) if month is not None else when + timedelta(days=1)
    # A dated weekly reset named after it already passed is stale text (the CLI
    # repeated a window that closed before the refusal was recorded). Advancing
    # it a full year turned a 30m retry rung into a 2027-12-16 timer (measured
    # 2026-12-16: 76 pending reviews armed for next year). Provider quota
    # windows are at most about a week, so anything beyond a month is not a
    # reset the provider can mean.
    if when.timestamp() - now > RESET_HORIZON_S:
        return None
    return when.timestamp()


def reset_at(document, *, now: float) -> float | None:
    """The epoch seconds of the earliest reset the providers named, else None.

    The message may name a day and time in UTC without a year, or only a time. Dated resets
    advance to the next year when already past, but only when that occurrence is within
    RESET_HORIZON_S; a past date that would land a year out is stale refusal text and
    yields None. Time-only resets advance to tomorrow. This keeps a fresh quota refusal
    from scheduling a retry before its stated reset without arming a rung a year away.

    A review error can carry two providers' refusals: Claude's time-only 5-hour reset
    followed by Codex's year-dated usage reset. The retry ladder tries the providers in
    order, so the earliest named reset is when a retry can next succeed. Returning the
    first matching form (the year-dated Codex line) armed a rung weeks away while the
    Claude window reopened hours later (measured 2026-12-24: two records dated
    2027-01-17 15:08Z from a "resets 1:10am (UTC)" refusal).
    """
    if not isinstance(document, dict):
        return None
    text = document.get("result")
    if not isinstance(text, str):
        return None
    candidates = [when for when in (_dated_reset(text, now), _relative_reset(text, now))
                  if when is not None]
    return min(candidates) if candidates else None

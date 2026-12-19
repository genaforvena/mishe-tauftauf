"""Literal boundary for the novice harness: its task set and the CLI text its steps assert on.

The novice round runs the steps a committed task set declares (``novice/set.json``) and decides
each result from what the plant's own commands printed. Decoding the set and the few lines the
steps assert on (a view header, a signal line, a check report's exit, a dry-run plan) is text
interpretation, so it lives here: callers get plain values (an exit code, a decoded set, a field)
and act on them. A task set that does not decode is refused by ``decode_set`` with its reason,
so a malformed set never runs as an empty one.
"""
from __future__ import annotations

import json
import re

# ``mishe view ROLE`` opens with ``ROLE — model MODEL (configured, ENGINE engine; ...) — ...``.
_HEADER = re.compile(r"^(?P<role>[a-z0-9][a-z0-9-]{0,63}) — model (?P<model>.+?) \((?P<how>[^)]*)\)")
_UNREAD = re.compile(r"^Unread mail for (?P<role>[a-z0-9-]+): (?P<count>[0-9]+)")
_SIGNAL_LINE = re.compile(r"^(?P<name>[a-z0-9][a-z0-9-_]*) — (?P<state>RED|UNKNOWN|STALE|GREEN)\b")
_TASK_ID = re.compile(r"T[0-9]{2}")


#: A ``mishe check`` observation report carries the child's exit on a ``exit: N`` line.
_REPORT_EXIT = re.compile(r"^exit:\s*(?P<code>-?[0-9]+)\s*$")
#: ``mishe wake ROLE --dry-run`` prints a JSON plan; ``would`` is what the wake would do.
_PLAN_WOULD = re.compile(r'^\s*"would":\s*"(?P<would>[a-z]+)"', re.MULTILINE)
_API_KEY = re.compile(r"^[A-Z0-9_]+_API_KEY$")


def report_exit(text: str) -> int | None:
    """The child's exit code from a ``mishe check`` report's text, or None when it printed none.

    A check that could not launch writes ``launch: failed`` and still carries its exit, so the
    caller can tell "the check said RED" from "the check never ran".
    """
    for line in (text or "").splitlines():
        match = _REPORT_EXIT.match(line.strip())
        if match:
            return int(match.group("code"))
    return None


def plan_would(text: str) -> str | None:
    """The ``would`` value of a ``mishe wake --dry-run`` plan (``run``, ``skip``, ``wait``, ``held``)."""
    match = _PLAN_WOULD.search(text or "")
    return match.group("would") if match else None


def credential_variables(names) -> frozenset:
    """Every provider API-key variable name in a provider map (``{provider: VAR}``), plus the vendors.

    Derived from the engine's own map so the sandbox's scrub cannot drift from the list the engine
    reads; an unreadable map leaves the caller with what it already had.
    """
    out = {name for name in (names or {}).values() if isinstance(name, str) and _API_KEY.match(name)}
    return frozenset(out)

def task_id_ok(value) -> bool:
    """Whether ``value`` is a task id (``T01`` .. ``T99``)."""
    return isinstance(value, str) and bool(_TASK_ID.fullmatch(value))


def text_ok(value) -> bool:
    """Whether ``value`` is non-empty text once surrounding space is removed."""
    return isinstance(value, str) and bool(value.strip())


def decode_set(text: str) -> dict | None:
    """The committed task set, or None when the text is absent or not a JSON record."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def view_header(text: str) -> dict | None:
    """``{"role", "model", "how"}`` from a view's first role header line, or None."""
    for line in (text or "").splitlines():
        match = _HEADER.match(line.strip())
        if match:
            return {"role": match.group("role"), "model": match.group("model").strip(),
                    "how": match.group("how").strip()}
    return None


def unread_count(text: str) -> int | None:
    """The ``Unread mail for ROLE: N`` count a view printed, or None when it printed none."""
    for line in (text or "").splitlines():
        match = _UNREAD.match(line.strip())
        if match:
            return int(match.group("count"))
    return None


def signal_states(text: str) -> dict:
    """``{name: state}`` from a view's signal lines (``NAME — RED — ...``)."""
    out = {}
    for line in (text or "").splitlines():
        match = _SIGNAL_LINE.match(line.strip())
        if match:
            out[match.group("name")] = match.group("state")
    return out


def signal_condition(value: str) -> tuple[str, str]:
    """``NAME=STATE`` split into its two words (either side may carry spaces)."""
    name, _, state = value.partition("=")
    return name.strip(), state.strip()


def doctor_problems(text: str) -> list[str]:
    """The indented problem lines a doctor run printed under its verdict, in order."""
    out, seen_verdict = [], False
    for line in (text or "").splitlines():
        if line in ("GREEN", "RED", "UNKNOWN"):
            seen_verdict = True
            continue
        if seen_verdict and line.startswith("  ") and line.strip():
            out.append(line.strip())
    return out


def head_sha(text: str) -> str:
    """The one sha ``git rev-parse HEAD`` printed, or "" when it printed none."""
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def kept(text: str, limit: int) -> str:
    """A command's output for a record's evidence: the first and last halves of ``limit`` characters.

    The head carries the command's own first lines (a verdict, a header) and the tail its last
    lines (the failure); the middle of a long dump is not evidence.
    """
    text = text or ""
    if len(text) <= limit:
        return text.strip()
    half = limit // 2
    return text[:half].rstrip() + "\n[…]\n" + text[-half:].lstrip()



def plant_variable(key: str) -> bool:
    """Whether an environment variable name is one of the live plant's (``MISHE_*``)."""
    return key.startswith("MISHE_")



def document(parts: list[str]) -> str:
    """A written page from lines the caller already separated, with one final newline and no trailing blanks."""
    return "\n".join(parts).rstrip() + "\n"


def kept_lines(text: str, limit: int) -> list[str]:
    """The last ``limit`` lines of a command's output, for a brief's evidence block."""
    return (text or "").splitlines()[-limit:]
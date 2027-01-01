"""Codex account windows read from the codex CLI's own rollout files (read-only).

The codex CLI writes ``rate_limits`` into each ``token_count`` event of its session
rollouts under ``~/.codex/sessions``. Those readings are the only account evidence used:
no credential is read, copied or refreshed here. A window is FRESH only when the newest
reading is recent and its reset is still ahead (the producer's one freshness rule), so a
codex account that has not run lately is STALE and the router skips it.

While an allowance window is spent the provider refuses the call and the CLI then stamps
``rate_limits`` with no windows at all (measured 2026-12-18 04:27Z and 12:52Z: ``limit_id``
changes to ``premium``, ``primary``/``secondary`` are null, the session ends with "You've
hit your usage limit"). Such an event is a refusal, not a measurement: the last measured
windows are kept, the account carries a ``reason`` naming the refusal, and no probe is paid
for while a measured window's reset is still ahead.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import budget_producer, codex_text
from .state_files import read_json, write_json

CODEX_ALIAS = "codex-a"
"""The registry alias of the one ChatGPT login the codex CLI holds."""
SESSIONS = Path.home() / ".codex" / "sessions"
RECENT_FILES = 40          # newest rollouts scanned for a rate_limits reading
TAIL_BYTES = 2 * 1024 * 1024  # bytes read from the end of each rollout (readings are near the end)
LIMIT_ID = "codex"


def codex_executable() -> str:
    """Absolute codex CLI path, PATH first then the standard user install.

    Transient review-retry units run under the user manager without
    ``~/.local/bin`` on PATH, so a bare ``codex`` died with
    ``No such file or directory: '/home/mesh-home/codex'`` (measured
    2026-12-13) while the same probe matched the installed CLI. Mirror
    ``wall_review.reviewer_executable`` for claude; fall back to the bare
    name so the OS reports a genuinely missing CLI.
    """
    found = shutil.which("codex")
    if found:
        return found
    installed = Path.home() / ".local" / "bin" / "codex"
    if installed.is_file():
        return str(installed)
    return "codex"


def _tail_lines(path: Path) -> list[str]:
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - TAIL_BYTES))
        data = fh.read()
    return codex_text.tail_lines(data, cut=size > TAIL_BYTES)  # the first line may be cut mid-record


def _events(sessions: Path, limit: int) -> list[dict]:
    """Every ``rate_limits`` event of the newest ``limit`` rollouts."""
    if not sessions.is_dir():
        return []
    files = sorted(sessions.rglob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    events = []
    for path in files:
        try:
            lines = _tail_lines(path)
        except OSError:
            continue
        for line in lines:
            if "rate_limits" not in line:
                continue
            event = codex_text.json_line(line)
            if event is None:
                continue
            payload = event.get("payload")
            limits = payload.get("rate_limits") if isinstance(payload, dict) else None
            if not isinstance(limits, dict):
                continue
            at = codex_text.parse_timestamp(event.get("timestamp"))
            if at is not None:
                events.append({"at": at, "rate_limits": limits})
    return events


def _has_windows(limits: dict) -> bool:
    return any(isinstance(limits.get(key), dict) for key in ("primary", "secondary"))


def readings(sessions: Path = SESSIONS, *, limit: int = RECENT_FILES) -> dict | None:
    """The newest windowed reading and, when a later event has no windows, that refusal.

    ``{"reading": {"at", "rate_limits"} | None, "refusal": {"at"} | None}``, or None when no
    ``rate_limits`` event exists at all. Only a ``LIMIT_ID`` event carrying windows measures the
    account; a windowless one is the provider refusing a spent account (module docstring) and is
    never read as a measurement, whatever ``limit_id`` it carries. Only a windowless event is a
    refusal: a newer event that carries windows for another ``limit_id`` says nothing about this
    account, so it neither refuses it nor holds its probe (review finding on release 75e203dba,
    2026-12-18; no such event measured in the 40 newest rollouts that day, all 16 non-codex
    events windowless ``premium`` ones).
    """
    events = _events(sessions, limit)
    if not events:
        return None
    windowed = [e for e in events
                if e["rate_limits"].get("limit_id") == LIMIT_ID and _has_windows(e["rate_limits"])]
    reading = max(windowed, key=lambda e: e["at"]) if windowed else None
    refusal = None
    for event in events:
        if _has_windows(event["rate_limits"]):
            continue
        if (refusal is None or event["at"] > refusal["at"]) and (reading is None or event["at"] > reading["at"]):
            refusal = event
    return {"reading": reading, "refusal": {"at": refusal["at"]} if refusal is not None else None}


def latest_reading(sessions: Path = SESSIONS, *, limit: int = RECENT_FILES) -> dict | None:
    """The newest ``rate_limits`` reading that carries windows, as ``{"at", "rate_limits"}``, or None."""
    found = readings(sessions, limit=limit)
    return found["reading"] if found else None


def _label(minutes) -> str | None:
    if not budget_producer._num(minutes) or minutes <= 0:
        return None
    if minutes == 300:
        return "5h"
    if minutes == 10080:
        return "7d"
    return f"{int(minutes)}m"


def _windows(reading: dict, now: float) -> dict:
    windows = {}
    for key in ("primary", "secondary"):
        w = reading["rate_limits"].get(key)
        if not isinstance(w, dict):
            continue
        label = _label(w.get("window_minutes"))
        used, reset_at = w.get("used_percent"), w.get("resets_at")
        if label is None or not budget_producer._num(used) or not budget_producer._num(reset_at):
            continue
        observed = reading["at"]
        windows[label] = {
            "remaining": 1 - used / 100,
            "reset_at": reset_at,
            "observed_at": observed,
            "state": "FRESH" if budget_producer.window_fresh_at(observed, reset_at, now) else "STALE",
        }
    return windows


def _refused_window(found: dict, now: float) -> dict | None:
    """The earliest measured window whose reset is still ahead of both a refusal newer than its reading and now.

    That window is the one the provider refused on: the account is known out of quota until its
    reset. None when there is no newer refusal or every measured window has already reset. A reset
    that has passed clears the refusal: otherwise a spent account stays STALE for ever, because the
    probe that would write a new reading is itself blocked by the same refusal (2027-01-01: codex-a
    still STALE 5 min after its 08:02:55Z reset).
    """
    reading, refusal = found["reading"], found["refusal"]
    if reading is None or refusal is None or refusal["at"] <= reading["at"]:
        return None
    floor = max(refusal["at"], now)
    ahead = [w for w in _windows(reading, floor).values() if w["reset_at"] > floor]
    return min(ahead, key=lambda w: w["reset_at"]) if ahead else None


def account_row(now: float, sessions: Path = SESSIONS) -> dict | None:
    """The engine-status account row for codex-a (budget producer shape), or None when no reading exists.

    A refusal newer than the last measured reading keeps the account STALE and names the cause in
    ``reason`` (budget-codex prints it), so a spent account reads "refused until <reset>", not the
    bare "unmeasured" of a missing probe.
    """
    found = readings(sessions)
    if found is None or found["reading"] is None:
        return None
    reading = found["reading"]
    windows = _windows(reading, now)
    if not windows:
        return None
    state = "FRESH" if all(v["state"] == "FRESH" for v in windows.values()) else "STALE"
    row = {"provider": "openai-codex", "state": state, "observed_at": reading["at"], "windows": windows}
    refused = _refused_window(found, now)
    if refused is not None:
        row["state"] = "STALE"
        row["blocked_until"] = datetime.fromtimestamp(refused["reset_at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        row["reason"] = (f"provider refused at {codex_text.stamp(found['refusal']['at'])} (usage limit), "
                         f"measured {codex_text.stamp(reading['at'])}; "
                         f"{codex_text.until_stamp(refused['reset_at'])}")
    return row


PROBE_MODEL = "gpt-6-luna"
PROBE_AFTER_S = 120.0      # a reading older than this is refreshed at the next producer tick
#                           The router re-ages windows at every wake outcome, so freshness (900 s in
#                           budget_producer.MAX_AGE_S) must survive until the tick after the first one
#                           that could probe: a reading read mid-cycle is first seen at up to this age,
#                           then the next tick is up to 725 s later (600 s period + 120 s jitter + 5 s
#                           accuracy), so the trigger must satisfy 120 + 725 < 900. At 720 s the same
#                           arithmetic left codex-a STALE between ticks (2026-12-13 05:21 reading,
#                           STALE from 05:36:40Z, reprobe due only at the 05:44 tick).
PROBE_TIMEOUT_S = 90
PROBE_COOLDOWN_S = 1800.0
"""How long a probe that produced no reading blocks the next probe.

The probe is a real model call on the codex-a account. Without a cooldown a probe
that cannot produce a reading is repeated on every producer tick, so the account pays
for calls that yield nothing (review finding on release 751ce3d2, 2026-11-15: a
probe that produces no reading must not be retried on the next tick). The cooldown
applies only to a probe that produced no reading: a probe that did produce one is
governed by the freshness rule alone, so a working account is never held back.
"""
PROBE_STATE = "engine/codex-probe.json"
"""Where the last probe attempt is remembered, so the cooldown survives the producer's exit."""


def _probe_state_path(home: Path) -> Path:
    return Path(home) / PROBE_STATE


def _last_failed_probe(home: Path) -> float | None:
    """When the last probe that produced no reading ran, or None when there was none."""
    try:
        value = read_json(_probe_state_path(home))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict) or value.get("reading") is not False:
        return None
    at = value.get("at")
    return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None


def _remember_probe(home: Path, now: float, *, reading: bool) -> None:
    """Record the probe attempt so the cooldown applies to the next producer tick."""
    path = _probe_state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {"at": float(now), "reading": bool(reading)})


def refresh(now: float, sessions: Path = SESSIONS, *, run=subprocess.run, home: Path | None = None) -> bool:
    """Write a fresh rate_limits reading by one tiny ``codex exec`` when the newest one is old.

    The router skips an account whose window is not FRESH, so without a reader an idle codex-a would stay
    STALE for ever and no codex wake could start. The probe sends one word, uses a read-only sandbox in an
    empty directory and lets the CLI write its own rollout; no credential is read or copied. Returns True when
    a probe ran. A missing CLI or a failed probe changes nothing: the account then stays STALE, never FRESH.

    A probe that produced no reading starts a cooldown, so a probe that keeps failing cannot become a
    stream of model calls. The cooldown is remembered in the site home, because the producer exits after
    each tick and the next tick is a new process.

    A refusal newer than the last reading whose window has not reset also blocks the probe: the
    provider just answered "usage limit", so another call now is a refused call paid for nothing
    (measured 2026-12-18: one refused probe every 30-minute cooldown through a spent 5h window).
    """
    found = readings(sessions)
    reading = found["reading"] if found else None
    if reading is not None and now - reading["at"] < PROBE_AFTER_S:
        return False
    if found is not None and _refused_window(found, now) is not None:
        return False
    if home is not None:
        last_failed = _last_failed_probe(home)
        if last_failed is not None and now - last_failed < PROBE_COOLDOWN_S:
            return False
    cli = codex_executable() if (shutil.which("codex") or (Path.home() / ".local" / "bin" / "codex").is_file()) else None
    if cli is None:
        return False
    with tempfile.TemporaryDirectory(prefix="codex-probe-") as empty:
        try:
            run([cli, "exec", "--skip-git-repo-check", "-s", "read-only", "-m", PROBE_MODEL, "--json", "-C", empty, "-"],
                input="Reply with the single word ok.", text=True, capture_output=True, timeout=PROBE_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError):
            if home is not None:
                _remember_probe(home, now, reading=False)
            return False
    produced = latest_reading(sessions)
    got_reading = produced is not None and (reading is None or produced["at"] > reading["at"])
    if home is not None:
        _remember_probe(home, now, reading=got_reading)
    return True

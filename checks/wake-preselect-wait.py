#!/usr/bin/env python3
"""Detector: wakes spend a long time before their first engine is selected.

A wake's key is minted in ``wake.py:708`` from the ``now`` the CLI read at
startup (``runtime_cli.py:263``). From there the wake claims a supervisor
slot (at most ``max`` concurrent wakes, ``wake-concurrency.json``) and only
then does the router select a candidate and write the first ``select`` row
to ``engine/routing-ledger.jsonl``. The gap between the key epoch and that
first select is therefore the pre-select wait: slot contention plus
candidate capacity, before any engine time is spent.

Measured 2026-12-12 over the most recent 800 wakes that both selected and
reported an outcome (31.8 h): p50 59 s, p90 514 s, max 1577 s; 181 of 800
waited at least 300 s before select and 13 at least 900 s, spread across all
roles. Their first-select trails named at-capacity candidates most often.
Select-to-outcome minus measured engine time was about zero, so this gap --
not post-select overhead -- is where queueing hides. Raising the slot count
or a per-model cap is high-impact scheduler territory (fresh review plus
revert/reapply); this detector only keeps the tail visible so that decision
stays evidence-based.

Verdicts, over paired wakes (a first ``select`` or ``none`` with a matching
``outcome``) whose select falls in the last 24 hours. The thresholds trip on
worsening past the 2026-12-12 baseline (above), not on the baseline itself:
the baseline tail is a standing condition awaiting a scheduler decision, and
re-waking its resolver hourly for it would hide a real worsening.

* GREEN (0): p90 under 300 s, under a quarter of the last 100 paired wakes
  waited at least 300 s, and none waited at least 900 s.
* AMBER (1): p90 reaches 300 s, or at least a quarter of the last 100 paired
  wakes waited at least 300 s, or any paired wake waited at least 900 s --
  the measured baseline reads here.
* RED (2): p90 reaches 900 s, or at least a tenth of the last 100 paired
  wakes waited at least 900 s, or any paired wake waited at least 1800 s.
* UNKNOWN (3): the ledger cannot be read, or fewer than 20 paired wakes
  fall in the window.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

WINDOW_S = 24 * 3600.0
TAIL_BYTES = 8_000_000
MIN_PAIRED = 20
RECENT_N = 100
LONG_S = 300.0
RED_S = 900.0
RED_MAX_S = 1800.0
RED_SHARE = 0.10
AMBER_SHARE = 0.25
KEY_RE = re.compile(r"^wake-(.+)-(\d+)$")


def _tail_lines(path: Path) -> list[str]:
    """The last TAIL_BYTES of the ledger as lines, without reading it all."""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - TAIL_BYTES))
        raw = fh.read(TAIL_BYTES)
    lines = raw.decode("utf-8", "replace").splitlines()
    # The first line may be cut mid-row by the tail bound.
    return lines[1:] if size > TAIL_BYTES and lines else lines


def _epoch(wake: str) -> tuple[str, float] | None:
    """(role, key epoch seconds) for a wake key, or None if it does not parse."""
    match = KEY_RE.match(wake)
    if not match:
        return None
    return match.group(1), int(match.group(2)) / 1e9


def _at_seconds(row: dict) -> float | None:
    """The ledger row's ``at`` timestamp as epoch seconds, or None."""
    at = row.get("at")
    if isinstance(at, (int, float)):
        return float(at) / 1000.0 if at > 1e12 else float(at)
    if isinstance(at, str):
        try:
            parsed = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None
        return parsed.replace(tzinfo=timezone.utc).timestamp()
    return None


def paired_waits(events: list[dict], now: float, window_s: float = WINDOW_S) -> list[tuple[str, float]]:
    """(role, pre-select wait seconds) for paired wakes in the window.

    A wake pairs when its first ``select``/``none`` row and an ``outcome``
    row share its key; the wait is first-select time minus the key epoch.
    Negative waits (clock skew of a second or two) clamp to zero.
    """
    first: dict[str, tuple[str, float]] = {}
    outcome_wakes: set[str] = set()
    for row in events:
        if not isinstance(row, dict):
            continue
        wake = row.get("wake")
        if not isinstance(wake, str):
            continue
        event = row.get("event")
        if event == "outcome":
            outcome_wakes.add(wake)
        elif event in ("select", "none") and wake not in first:
            parsed = _epoch(wake)
            at = _at_seconds(row)
            if parsed is not None and at is not None:
                first[wake] = (parsed[0], at)
    waits = []
    for wake, (role, at) in first.items():
        if wake not in outcome_wakes:
            continue
        if at <= now - window_s:
            continue
        key_epoch = _epoch(wake)[1]
        waits.append((role, max(0.0, at - key_epoch), at))
    waits.sort(key=lambda item: item[2])
    return [(role, wait) for role, wait, _at in waits]


def _percentile(sorted_waits: list[float], q: float) -> float:
    if not sorted_waits:
        return 0.0
    index = min(len(sorted_waits) - 1, int(q * len(sorted_waits)))
    return sorted_waits[index]


def evaluate(home: Path, now: float) -> tuple[int, list[str]]:
    """Return (exit_code, message lines) for the ledger under ``home``."""
    ledger = home / "engine" / "routing-ledger.jsonl"
    try:
        lines = _tail_lines(ledger)
    except OSError as exc:
        return 3, [f"cannot read routing ledger {ledger}: {exc}"]
    events = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            events.append(row)
    paired = paired_waits(events, now)
    if len(paired) < MIN_PAIRED:
        return 3, [
            f"wake-preselect-wait UNKNOWN: only {len(paired)} paired wake(s) in the last 24 h "
            f"(need {MIN_PAIRED}); ledger tail had {len(events)} usable row(s)"
        ]
    waits = sorted(wait for _role, wait in paired)
    recent = paired[-RECENT_N:]
    recent_waits = [wait for _role, wait in recent]
    long_recent = sum(1 for wait in recent_waits if wait >= LONG_S)
    red_recent = sum(1 for wait in recent_waits if wait >= RED_S)
    worst_role, worst_wait = max(paired, key=lambda item: item[1])
    share = long_recent / len(recent_waits) if recent_waits else 0.0
    red_share = red_recent / len(recent_waits) if recent_waits else 0.0
    p90 = _percentile(waits, 0.9)
    detail = [
        f"paired wakes in last 24 h: {len(paired)}",
        f"pre-select wait p50 {_percentile(waits, 0.5):.0f} s, "
        f"p90 {p90:.0f} s, max {waits[-1]:.0f} s ({worst_role})",
        f"last {len(recent_waits)} paired: {long_recent} waited >= {LONG_S:.0f} s ({share:.0%}), "
        f"{red_recent} waited >= {RED_S:.0f} s ({red_share:.0%})",
    ]
    if waits[-1] >= RED_MAX_S or p90 >= RED_S or red_share >= RED_SHARE:
        return 2, ["wake-preselect-wait RED: pre-select waits worsened past the 2026-12-12 baseline"] + detail
    if waits[-1] >= RED_S or p90 >= LONG_S or share >= AMBER_SHARE:
        return 1, ["wake-preselect-wait AMBER: pre-select tail at or past the measured baseline"] + detail
    return 0, ["wake-preselect-wait GREEN: pre-select waits are short"] + detail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", "--home", dest="site", type=Path,
                        default=Path(__file__).resolve().parent.parent / ".mishe-tauftauf",
                        help="site home (--home is the name the scheduler coverage check passes)")
    args = parser.parse_args(argv)
    code, lines = evaluate(args.site, time.time())
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

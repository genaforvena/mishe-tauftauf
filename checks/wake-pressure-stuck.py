#!/usr/bin/env python3
"""Detector: pressure mode is kept in effect while both pressure signals read fresh GREEN.

Wake pressure mode caps concurrency to one and spaces cross-role starts by 30 s while a
registered host-pressure signal (``wake.PRESSURE_SIGNALS``: plant-cpu-throttle,
host-load-headroom) is not a fresh GREEN reading, plus a 180 s recovery window after it
clears. 2026-12-17 20:26Z..2026-12-18 02:19Z a chained wake that started inside recovery
extended that window at every finish (commit 854647c4d): wakes ran strictly serially at a
five-slot cap for six hours while both signals read GREEN, pre-select waits reached 1061 s,
and no signal turned RED because both pressure signals were GREEN and wake-preselect-wait's
AMBER reads GREEN. The fix is tested; this detector keeps a recurrence visible.

A single legitimate recovery window lasts at most ``PRESSURE_RECOVERY_SECONDS`` (180 s)
after a wake that overlapped pressure finishes. This check samples on each run and flags
only when the state persists across ``STUCK_AFTER_S`` seconds (2 x recovery) while both
registered pressure signals are fresh OK GREEN and their stored GREEN edge is older than
that same span. A transient window never reaches the threshold.

Exit: 0 GREEN (no pressure mode, or it is justified by a non-GREEN/stale signal, or a fresh
             recovery window still within the bound; state cleared)
      2 RED (pressure mode persists past the recovery bound while every pressure signal is
             fresh GREEN: stuck pressure gate; resolver genome)
      3 UNKNOWN (the dispatch start ledger or signal registry cannot be read)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import signal_store, wake  # noqa: E402

STUCK_AFTER_S = wake.PRESSURE_RECOVERY_SECONDS * 2.0
STATE_NAME = "wake-pressure-stuck.json"


def _state_path(home: Path) -> Path:
    return Path(home) / "checks" / STATE_NAME


def _read_since(home: Path) -> float | None:
    try:
        data = json.loads(_state_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    since = data.get("since") if isinstance(data, dict) else None
    if isinstance(since, (int, float)) and not isinstance(since, bool):
        return float(since)
    return None


def _write_since(home: Path, since: float | None) -> None:
    path = _state_path(home)
    if since is None:
        try:
            path.unlink()
        except OSError:
            pass
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"since": since}), encoding="utf-8")
    except OSError:
        pass


def evaluate(home, now: float) -> tuple[int, str]:
    """(exit code, detail) for the current sample at ``now``."""
    home = Path(home)
    try:
        registered = signal_store.registry(home)
    except (OSError, ValueError, TypeError) as exc:
        return 3, f"wake-pressure-stuck UNKNOWN: signal registry unreadable: {exc}"
    names = [name for name in wake.PRESSURE_SIGNALS if name in registered]
    if not names:
        _write_since(home, None)
        return 0, "wake-pressure-stuck GREEN: no pressure signal registered"
    try:
        pressure, green_turn = wake._pressure_reading(home, now)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return 3, f"wake-pressure-stuck UNKNOWN: pressure readings unreadable: {exc}"
    if pressure:
        _write_since(home, None)
        return 0, "wake-pressure-stuck GREEN: a pressure signal is not a fresh GREEN reading; pressure mode is justified"
    try:
        in_effect = wake._pressure_in_effect(home, now)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return 3, f"wake-pressure-stuck UNKNOWN: start ledger unreadable: {exc}"
    edge_age = None if green_turn is None else now - float(green_turn)
    if not in_effect or edge_age is None or edge_age < STUCK_AFTER_S:
        _write_since(home, None)
        return 0, (f"wake-pressure-stuck GREEN: pressure mode not stuck (signals {', '.join(names)} fresh GREEN, "
                   f"GREEN edge age {'unknown' if edge_age is None else f'{edge_age:.0f}s'}, pressure_in_effect={in_effect})")
    since = _read_since(home)
    if since is None or since > now:
        since = now
    _write_since(home, since)
    persisted = now - since
    if persisted >= STUCK_AFTER_S:
        return 2, (f"wake-pressure-stuck RED: pressure mode has stayed in effect {persisted:.0f}s while "
                   f"{', '.join(names)} read fresh GREEN (GREEN edge age {edge_age:.0f}s); "
                   f"wake-concurrency cap is 1 and starts are spaced 30s despite a healthy host")
    return 0, (f"wake-pressure-stuck GREEN: pressure mode in effect with fresh GREEN signals for "
               f"{persisted:.0f}s (under the {STUCK_AFTER_S:.0f}s recovery bound; suspected window, not yet RED)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Detect a stuck wake pressure gate on a GREEN host")
    ap.add_argument("--home", required=True)
    ap.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)
    now = time.time() if args.now is None else args.now
    code, text = evaluate(args.home, now)
    print(text, flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

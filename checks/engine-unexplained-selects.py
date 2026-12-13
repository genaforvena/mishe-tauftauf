#!/usr/bin/env python3
"""Detector: expired open selects whose wake wrote no later row at all.

``engine_router.unexplained_opens`` lists them; ``mishe engine router unexplained``
prints them. Nothing keyed on outcome rows can see a wake that died before writing
one (2026-12-13: 96 of 100 expired selects had no later row; every detector —
``wake-waste``, ``route-burn``, ``wake-preselect-wait`` — keys on outcomes). This
check makes that list a signal: RED while any unexplained expired select is in the
bounded ledger tail, GREEN when none is, UNKNOWN when the ledger or routes cannot
be read.

Mirrors ``unexplained_opens`` with the same semantics: a select is explained by any
later row of its wake (retry select, fallback, late outcome); expiry is the select's
own ``ceiling_s`` when present, else the site horizon, plus 120 s grace. Bounded to
the newest 2,000 ledger rows, the same tail the router scans: an expired select
older than that tail is out of the observation window, not explained.

Exit: 0 GREEN, 2 RED, 3 UNKNOWN.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
LEDGER_RELATIVE = Path("engine/routing-ledger.jsonl")
ROUTES_RELATIVE = Path("engine/routes.json")
TAIL_ROWS = 2000
GRACE_S = 120.0
DEFAULT_HORIZON_S = 4200.0
MAX_REPORTED = 5


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _at_s(value):
    """Epoch seconds for a ledger ``at`` stamp (ISO-8601), or None when unusable."""
    if _num(value):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def evaluate(home: Path, now_s: float) -> tuple[int, str]:
    """(exit code, line) for expired unexplained selects in the ledger tail."""
    routes_path = home / ROUTES_RELATIVE
    ledger_path = home / LEDGER_RELATIVE
    try:
        routes = json.loads(routes_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return UNKNOWN, (f"engine-unexplained-selects: routes unreadable "
                         f"({type(exc).__name__}: {exc}); UNKNOWN")
    horizon = routes.get("hard_timeout_s") if isinstance(routes, dict) else None
    if not _num(horizon) or not horizon > 0:
        horizon = DEFAULT_HORIZON_S
    try:
        lines = ledger_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return UNKNOWN, (f"engine-unexplained-selects: ledger unreadable "
                         f"({type(exc).__name__}: {exc}); UNKNOWN")
    rows = []
    for line in lines[-TAIL_ROWS:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    latest_row_at: dict = {}
    opens: dict = {}
    for event in rows:
        wake = event.get("wake")
        at = _at_s(event.get("at"))
        if not isinstance(wake, str) or at is None:
            continue
        latest_row_at[wake] = max(latest_row_at.get(wake, at), at)
        if event.get("event") == "select":
            opens[(wake, event.get("key"))] = (at, event.get("ceiling_s"), event.get("role"))
        elif event.get("event") in ("outcome", "fallback"):
            opens.pop((wake, event.get("key")), None)
    found = []
    for (wake, key), (at, ceiling_s, role) in opens.items():
        bound = ceiling_s if _num(ceiling_s) and ceiling_s > 0 else horizon
        if now_s - at <= bound + GRACE_S:
            continue
        if latest_row_at.get(wake, at) > at:
            continue
        found.append((at, role, key, wake))
    found.sort(key=lambda row: row[0], reverse=True)
    if not found:
        return GREEN, (f"engine-unexplained-selects: GREEN no expired open select "
                       f"in the newest {TAIL_ROWS} ledger rows lacks a later wake row")
    shown = "; ".join(
        f"{datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} "
        f"role={role} key={key} wake={wake}"
        for at, role, key, wake in found[:MAX_REPORTED])
    return RED, (f"engine-unexplained-selects: RED {len(found)} expired open "
                 f"select(s) with no later wake row (wakes died with no outcome): {shown}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--now", type=float, default=None,
                        help="epoch seconds override, for tests")
    args = parser.parse_args(argv)
    now_s = args.now if args.now is not None else time.time()
    code, line = evaluate(args.home, now_s)
    print(line, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

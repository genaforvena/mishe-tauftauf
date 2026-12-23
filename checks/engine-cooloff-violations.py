#!/usr/bin/env python3
"""Detector: a select of a candidate while its own cool-off should have blocked it.

The router cools a candidate after a fallback or loss outcome (``scope`` role,
account or all, for ``cool_off_s`` seconds) and must skip it while that window
runs.  A select that lands inside a cool-off its own scope covers is a routing
defect, not demand noise: on 2026-11-28 (19:13Z, senses) one select followed a
no-yield outcome one minute before no-yield cool-off recording was fixed, and
the role-scoped 429 cooling on 2026-12-21 let every role re-enter the same
shared-account hazard until it was made account-scoped.

A ``role`` cool-off blocks only the role that recorded it; ``account`` and
``all`` block every role.  The window runs from the fallback/outcome row's
``at`` to ``at + cool_off_s``: a select recorded after that row in ledger order
and at the start second is inside the window, the end is exclusive (ledger
``at`` stamps have one-second resolution, so the row order resolves a select in
the same second).  Selects are read from the newest 2,000 ledger rows, the same
tail the router scans; a violation older than that tail is out of the
observation window.  Cool-off rows are read further back than the tail, by
time, because a persisted window lasts up to the router's ceiling (``MAX_QUOTA_COOL_OFF_S``)
while 2,000 rows cover hours: a cool-off row that left the tail would otherwise hide a select
still inside its window (2026-12-23: the longest window in the ledger spanned 1,757 rows and
one 24 h stretch held 1,826 rows, so a burst pushes a day-long window out of a 2,000-row tail).
The lookback reads the router's own ceiling, so a raised ceiling moves the detector with it
instead of silently narrowing the window it observes.

Exit: 0 GREEN, 2 RED, 3 UNKNOWN.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
LEDGER_RELATIVE = Path("engine/routing-ledger.jsonl")
TAIL_ROWS = 2000
MAX_REPORTED = 5
SCOPES = ("role", "all", "account")
EVENTS = ("outcome", "fallback")


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _at_s(value):
    """Epoch seconds for a ledger ``at`` stamp (ISO-8601), or None when unusable."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _tail_rows(path: Path, max_rows: int) -> list:
    """The newest decoded ledger rows, read backwards by the shared literal boundary."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf.router_text import ledger_tail_events
    return ledger_tail_events(path, max_rows)


def _rows_since(path: Path, since_s: float) -> list:
    """The decoded ledger rows that can be stamped at or after ``since_s``, oldest first."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf.router_text import ledger_events
    return list(ledger_events(path, since_ms=since_s * 1000))


def _lookback_s() -> float:
    """Longest persisted cool-off window, read from the router's own ceiling."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf.engine_router import MAX_QUOTA_COOL_OFF_S
    return float(MAX_QUOTA_COOL_OFF_S)


def _oldest_select_s(rows: list):
    """The earliest select ``at`` in ``rows`` as epoch seconds, or None when no select has one."""
    stamps = [_at_s(row.get("at")) for row in rows
              if isinstance(row, dict) and row.get("event") == "select"]
    stamps = [stamp for stamp in stamps if stamp is not None]
    return min(stamps) if stamps else None


def violations(rows: list, select_from: int = 0) -> list[tuple]:
    """(cool-off row, select row) pairs where the select falls inside the cool-off.

    ``select_from`` is the index of the first row whose selects are reported: rows
    before it are cool-off context read back past the observation window, and a
    select among them was already dispositioned as out of the tail.
    """
    cools = []
    selects = []
    for pos, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        at = _at_s(row.get("at"))
        key = row.get("key")
        if not isinstance(key, str) or at is None:
            continue
        if row.get("event") == "select":
            selects.append((pos, at, key, row))
        elif row.get("event") in EVENTS:
            scope = row.get("scope")
            off = row.get("cool_off_s")
            if scope not in SCOPES or not _num(off) or off <= 0:
                continue
            cooled = [key]
            extra = row.get("cooled_key")
            if isinstance(extra, str) and extra and extra not in cooled:
                cooled.append(extra)
            cools.append((pos, at, at + float(off), scope, row.get("role"), cooled, row))
    hits = []
    for cpos, start, end, scope, role, keys, crow in cools:
        # Every cool-off row counts on its own: the router keeps the later window, so a
        # shorter row written after a longer one was still a real window for its full span
        # (2026-12-22: the 1677 s account row at 19:09:16Z was overwritten by 1317 s at
        # 19:09:17Z and the selects at 19:35:23Z landed inside the first).
        for spos, at, key, srow in selects:
            if spos < select_from or spos <= cpos or not (start <= at < end) or key not in keys:
                continue
            if scope == "role" and srow.get("role") != role:
                continue
            hits.append((crow, srow))
    unique = {}
    for crow, srow in hits:
        unique.setdefault((id(crow), id(srow)), (crow, srow))
    hits = list(unique.values())
    hits.sort(key=lambda pair: (pair[1].get("at") or "", pair[0].get("at") or ""))
    return hits


def evaluate(home: Path, now_s: float | None = None) -> tuple[int, str]:
    """(exit code, line) for selects inside their own active cool-off in the tail."""
    path = home / LEDGER_RELATIVE
    try:
        rows = _tail_rows(path, TAIL_ROWS)
        oldest = _oldest_select_s(rows)
        if oldest is not None:
            rows = _rows_since(path, oldest - _lookback_s())
    except (OSError, ValueError, ImportError) as exc:
        return UNKNOWN, (f"engine-cooloff-violations: ledger unreadable "
                         f"({type(exc).__name__}: {exc}); UNKNOWN")
    select_from = max(0, len(rows) - TAIL_ROWS)
    hits = violations(rows, select_from)
    if hits:
        shown = "; ".join(
            f"{srow.get('at')} {srow.get('role')} selected {srow.get('key')} inside "
            f"{crow.get('scope')} cool-off from {crow.get('at')} ({crow.get('cool_off_s')}s)"
            for crow, srow in hits[:MAX_REPORTED])
        more = f" (+{len(hits) - MAX_REPORTED} more)" if len(hits) > MAX_REPORTED else ""
        return RED, (f"engine-cooloff-violations: RED {len(hits)} select(s) ran inside "
                     f"a cool-off their own scope covers: {shown}{more}")
    cools = sum(1 for r in rows if isinstance(r, dict) and r.get("event") in EVENTS
                and r.get("scope") in SCOPES and _num(r.get("cool_off_s")) and r["cool_off_s"] > 0)
    selects = sum(1 for r in rows[select_from:] if isinstance(r, dict) and r.get("event") == "select")
    return GREEN, (f"engine-cooloff-violations: GREEN no select inside a same-scope cool-off "
                   f"in the newest {len(rows) - select_from} ledger row(s) "
                   f"({cools} cool-off row(s) over {len(rows)} row(s), {selects} select(s))")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=Path, required=True, help="the site home")
    args = parser.parse_args(argv)
    code, line = evaluate(args.home)
    print(line, file=sys.stdout if code == GREEN else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

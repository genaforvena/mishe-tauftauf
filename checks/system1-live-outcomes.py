#!/usr/bin/env python3
"""Acceptance check: System One initiatives count only on real, live outcomes.

A caller in the source tree proves wiring, not use. These checks read the ledgers a live path writes:

``decision``   the commit-risk ledger (SITE/decision-log/commit-risk.jsonl) has a System One answer that
               was actually decided (not escalated or escaped), the newest one within 24 h, and the
               decision budget ledger (XDG state, ``decision-routerai-budget.json``) records credits spent
               on decisions. A shadow or unrun caller never passes.
``shadow``     the P0 shadow log has >= 50 wake starts carrying a System One answer (decision.choice);
               a row count alone never passes, because starts written with ``decision: null`` are not answers.
               The per-start producer was retired 2026-11-16 (see wake_gate_log.py), so a count met only by
               rows older than 24 h reads RETIRED, not DONE: the milestone was met, but nothing live answers now.
``wake-gate``  a wake gate that acts is live: SITE/decision-log/wake-gate-live.jsonl has a row with
               ``gate == "live"`` and ``action`` in {"skip", "wake"} within 24 h. The shadow log
               (wake-gate.jsonl, ``decision`` null, no action) never counts. The gate was declined
               and nothing writes its live log, so an absent file is RETIRED (exit 0): not a result,
               but not open work either. A present file is still judged OPEN, DONE or UNKNOWN.

Exit 0 DONE or RETIRED, 1 OPEN (no live outcome yet), 3 UNKNOWN (a ledger is unreadable or
invalid). A missing wake-gate live log is RETIRED because the gate it tests was declined; a
missing commit-risk ledger is OPEN, because that duty runs; a corrupt ledger is UNKNOWN, never GREEN.
"""
import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

DONE, OPEN, UNKNOWN, RETIRED = 0, 1, 3, 4  # RETIRED is reported by name and exits 0
WINDOW_S = 24 * 3600
DECISION_LOG = "decision-log/commit-risk.jsonl"
WAKE_GATE_LIVE_LOG = "decision-log/wake-gate-live.jsonl"
BUDGET_NAME = "decision-routerai-budget.json"
SHADOW_LOG = "decision-log/wake-gate.jsonl"
SHADOW_MIN = 50


def _reject_constant(name):
    # Python's json accepts NaN/Infinity by default; they are not evidence, so the ledger is corrupt.
    raise ValueError(f"non-finite JSON constant {name}")


def _rows(path):
    """Parsed JSON rows, [] when the file is missing; raises ValueError when it is corrupt."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line, parse_constant=_reject_constant)
        except ValueError as exc:
            raise ValueError(f"{path.name} line {number} is not finite JSON") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path.name} line {number} is not an object")
        rows.append(row)
    return rows


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _stamp(row, what):
    """The row's ``at`` stamp; a relevant row whose stamp is missing, non-numeric or non-finite is malformed."""
    at = row.get("at")
    if not _number(at):
        raise ValueError(f"{what} row has a missing, non-numeric or non-finite stamp ({at!r})")
    return at


def _age(at, now):
    """Seconds since evidence stamped `at`. A stamp in the future is malformed evidence: ValueError."""
    age = now - at
    if age < 0:
        raise ValueError(f"evidence stamped in the future ({at!r} is after now)")
    return age


def decision_check(home, now, budget_path):
    """(code, detail) for the first System One live decision."""
    rows = _rows(home / DECISION_LOG)
    decided = [r for r in rows if r.get("source") == "system1" and r.get("reason") == "decided"]
    if not decided:
        return OPEN, "no decided System One answer in the commit-risk ledger"
    # Every decided row must carry a finite stamp in the past; one bad stamp makes the ledger untrustworthy,
    # even when other rows are valid (a silently dropped row would hide it).
    ages = [_age(_stamp(r, "decided commit-risk"), now) for r in decided]
    newest_age = min(ages)
    if newest_age > WINDOW_S:
        return OPEN, f"newest decided answer is {newest_age / 3600:.1f} h old"
    try:
        budget_raw = json.loads(Path(budget_path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return OPEN, "no decision budget ledger; nothing has been spent"
    except (OSError, ValueError):
        return UNKNOWN, "decision budget ledger is unreadable"
    spent = budget_raw.get("spent") if isinstance(budget_raw, dict) else None
    if not _number(spent):
        return UNKNOWN, "decision budget ledger has no numeric spent"
    if spent <= 0:
        return OPEN, "decision budget shows no spend"
    return DONE, f"{len(decided)} decided System One answers, newest {newest_age / 3600:.1f} h old, spent {spent:.4f}"


def wake_gate_check(home, now):
    """(code, detail) for a wake gate that has acted live, or RETIRED when nothing ever wrote its log."""
    path = home / WAKE_GATE_LIVE_LOG
    if not path.exists():
        return RETIRED, ("no wake-gate live log: the gate was declined and has no producer "
                         "(docs/decision-rungs.md, Retired System 1 entries)")
    rows = _rows(path)
    candidates = [r for r in rows if r.get("gate") == "live" and r.get("action") in ("skip", "wake")]
    live = [r for r in candidates if _age(_stamp(r, "live wake-gate"), now) <= WINDOW_S]
    if not live:
        return OPEN, "no live wake-gate action in the last 24 h (the shadow log does not count)"
    return DONE, f"{len(live)} live wake-gate actions in the last 24 h"


def _ts_stamp(row):
    """A shadow row's ``ts`` stamp; a decided or escalated row without a finite one is malformed."""
    ts = row.get("ts")
    if not _number(ts):
        raise ValueError(f"shadow row has a missing, non-numeric or non-finite stamp ({ts!r})")
    return ts


def shadow_check(home, now):
    """(code, detail) for the P0 shadow log: 50 wake starts that carry a System One answer.

    A row count alone is not evidence: start rows written before any model answer exist have
    ``decision: null`` and must not count. Only a start row whose ``decision`` is an object with a
    non-empty ``choice`` string is a shadow answer. Decided and escalated rows must carry a finite
    past ``ts`` stamp, or the ledger is UNKNOWN, never DONE. The producer was retired on
    2026-11-16, so a milestone met only by rows older than WINDOW_S is RETIRED (exit 0 via main),
    not DONE: it proves the shadow path answered then, not that anything answers now.
    """
    rows = _rows(home / SHADOW_LOG)
    starts = [r for r in rows if r.get("kind") == "start"]
    # An escalated shadow row keeps its argmax as choice (for later calibration) but is not a decided
    # answer, so it must not count toward the 50 that prove the shadow path answers.
    answered = [r for r in starts if isinstance(r.get("decision"), dict)
                and isinstance(r["decision"].get("choice"), str) and r["decision"]["choice"]
                and r["decision"].get("escalated") is not True]
    escalated = [r for r in starts if isinstance(r.get("decision"), dict)
                 and r["decision"].get("escalated") is True]
    for r in answered + escalated:
        _age(_ts_stamp(r), now)
    detail = (f"{len(answered)} decided of {len(starts)} wake starts carry a System One answer "
              f"({len(escalated)} escalated, not counted; need 50)")
    if len(answered) >= SHADOW_MIN:
        newest_age = min((_age(_ts_stamp(r), now) for r in answered), default=None)
        if newest_age is not None and newest_age > WINDOW_S:
            return RETIRED, (f"{detail}; newest decided answer is {newest_age / 3600:.1f} h old: "
                             "the per-start producer was retired 2026-11-16 and writes decision: null")
        return DONE, detail
    return OPEN, detail


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", type=Path, required=True)
    ap.add_argument("--check", choices=("decision", "wake-gate", "shadow"), required=True)
    ap.add_argument("--budget", type=Path, default=None,
                    help="decision budget ledger (default: XDG state dir, decision-routerai-budget.json)")
    ap.add_argument("--now", type=float, default=None)
    a = ap.parse_args(argv)
    now = time.time() if a.now is None else a.now
    try:
        if a.check == "decision":
            state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
            budget = a.budget or state / "mishe-tauftauf" / BUDGET_NAME
            code, detail = decision_check(a.home, now, budget)
        elif a.check == "shadow":
            code, detail = shadow_check(a.home, now)
        else:
            code, detail = wake_gate_check(a.home, now)
    except (OSError, ValueError) as exc:
        print(f"system1-live[{a.check}]: UNKNOWN {exc}", file=sys.stderr)
        return UNKNOWN
    label = "RETIRED" if code == RETIRED else "DONE" if code == DONE else "OPEN"
    print(f"system1-live[{a.check}]: {label} {detail}",
          file=sys.stderr if code not in (DONE, RETIRED) else sys.stdout)
    return 0 if code == RETIRED else code


if __name__ == "__main__":
    sys.exit(main())

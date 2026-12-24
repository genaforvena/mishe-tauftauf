#!/usr/bin/env python3
"""Detector: the opencode-go allowance windows (go-a)
are measured, safe, and counted beside the ledger that selects them.

engine/budget.json is the one budget source (docs/budget-json-contract.md, produced by
``budget-produce`` every budget tick); its go-a account carries the provider's own
windows (5h, 7d weekly, monthly) with remaining/used, burn_h and eta_s. This check
rechecks snapshot and window freshness at run time. It reports LOW on a spent window
(used > 0.9) and RUNS OUT BEFORE RESET when the burn ETA lands inside the window. The
weekly (7d) window is the allowance Ilya named, so an unmeasured 7d is UNKNOWN, never
admitted. Selection counts come from the routing ledger tail (go-a candidates only);
tokens per wake stay unattributed (state buckets are keyed provider|model, TOKEN_NOTE
in budget_producer) and are reported as such, not guessed.

Verdict is a state word for the producer machinery: exit 0 GREEN, 2 RED, 3 UNKNOWN.
AMBER is a grade inside the detail line (7d used at or past the operator's count-above
line of 50%), not a signal state, because producers observe only GREEN/RED/UNKNOWN.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import budget_producer, state_files
from mishe_tauftauf import quota_history_text

GREEN, RED, UNKNOWN = 0, 2, 3
ACCOUNT = "go-a"
PROVIDER_PREFIX = "omp:opencode-go/"
LEDGER_TAIL_BYTES = 1024 * 1024
USED_LOW = 0.9            # spent window (provider_budget's LOW rule)
BURN_MIN_USED = 0.05      # a forecast from a near-empty window is not actionable overburn
QUANT_STEP = 0.01         # quota history stores remaining at 1% resolution (0.86, 0.87, ...)
AMBER_USED = 0.5          # the operator's free-up-to-50% weekly line (standing approvals)
USD_FILE = "engine/go-a-weekly-usd"   # site-local allowance in USD; fractions only when absent
QUOTA_HISTORY = "operator/budget/quota-history.jsonl"  # rows {at, q: {"acct/window": [remaining, reset]}}
CONTINUITY_BOUND_S = 7 * 86400 / 12    # 14 h: a tenth of the weekly window, the unit that drained unwatched


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def continuity(home: Path, now: float, account: str = ACCOUNT) -> tuple[float | None, int]:
    """(largest observation gap in seconds, how many gaps exceeded the bound) for ``account``.

    Reads the quota history's ``account/*`` rows. A reading is only evidence if the series
    that produced it never went dark: the go-a windows drained from 1.0 to 0.72 across
    2026-12-08..12-17 while the series had no row at all for ten days, and every per-tick
    check stayed GREEN because the ticks that did sample a row saw a fresh one. The gap
    is measured between consecutive rows that both carry the account; the tail to ``now``
    counts too, so a series that stops mid-wake is named on the next tick.
    """
    rows = quota_history_text.read_jsonl_rows(home / QUOTA_HISTORY)
    stamps = []
    for row in rows:
        q = row.get("q")
        at = row.get("at")
        if not isinstance(q, dict) or not _num(at):
            continue
        if any(quota_history_text.split_quota_label(label)[0] == account for label in q):
            stamps.append(float(at))
    if not stamps:
        return None, 0
    stamps.sort()
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    tail = now - stamps[-1]
    gaps.append(tail if tail > 0 else 0.0)
    return max(gaps), sum(1 for gap in gaps if gap > CONTINUITY_BOUND_S)


def conservative_burn(home: Path, now: float, window: str, reset_at: float,
                      account: str = ACCOUNT) -> float | None:
    """Burn per hour with one quantization step subtracted from the observed delta.

    quota history stores ``remaining`` rounded to 1%, so the delta between two readings
    carries up to ``QUANT_STEP`` of rounding error. On 2026-12-21 23:24Z one step crossing
    the 6 h burn window moved go-a 7d burn 0.00694 -> 0.00502/h and eta 124 -> 171 h across
    a 145 h reset with no usage change (remaining 0.86 since 21:52Z). A forecast that only
    runs out before reset at the optimistic edge of the rounding is not evidence of
    overburn. None when there is no honest history reading (same span/reset rules as the
    producer's recent_burn)."""
    burn = budget_producer.load_burn_history(home, now)
    pts = sorted((at, used) for at, used, reset in burn.get((account, window), [])
                 if abs(reset - reset_at) < budget_producer.BURN_RESET_TOL_S)
    if len(pts) < 2 or pts[-1][0] - pts[0][0] < budget_producer.BURN_MIN_SPAN_S:
        return None
    span_h = (pts[-1][0] - pts[0][0]) / 3600.0
    return max(pts[-1][1] - pts[0][1] - QUANT_STEP, 0.0) / span_h


def _fresh_window(window, now: float) -> bool:
    return (isinstance(window, dict) and window.get("state") == "FRESH"
            and budget_producer.window_fresh_at(window.get("observed_at"), window.get("reset_at"), now))


TIMED_WINDOWS_S = {"5h": 5 * 3600.0, "7d": 7 * 86400.0}
DEFAULT_RESERVE_PCT = 0.15  # engine_policy.decide's reserve when a candidate names none


def _go_a_pace(home: Path) -> dict:
    """How the router's pace and reserve gates bound go-a, read from engine/routes.json.

    Every go-a candidate the router can select carries ``pace: true`` (admission is
    held while the window's remaining fraction is at or below the time left in the
    window) and a positive ``reserve_pct`` (admission is held below the reserve).
    While both gates cover every go-a candidate, a burn forecast that lands before
    reset describes a burn the router will not let happen; it is reported as
    pace-bounded instead of RED (2026-12-24: 7d forecast 50.8 h vs reset 92.8 h while
    the select trail already read "go-a 7d pace: 51.0% quota remaining, 55.2% of
    window left" and no go-a selection had run since 23:26Z). Any missing, unreadable
    or unpaced route returns evidence that does not bound the forecast, so the
    forecast stays RED.
    """
    try:
        routes = state_files.read_json(home / "engine" / "routes.json")
    except (OSError, ValueError) as exc:
        return {"error": f"routes.json unreadable: {str(exc)[:100]}"}
    roles = routes.get("roles") if isinstance(routes, dict) else None
    if not isinstance(roles, dict):
        return {"error": "routes.json has no roles"}
    total = paced = 0
    reserves = []
    for candidates in roles.values():
        if not isinstance(candidates, list):
            continue
        for cand in candidates:
            if not isinstance(cand, dict) or cand.get("account") != ACCOUNT:
                continue
            total += 1
            if cand.get("pace") is True:
                paced += 1
            reserve = cand.get("reserve_pct")
            reserves.append(DEFAULT_RESERVE_PCT if reserve is None else reserve)
    if not total:
        return {"error": f"routes.json has no {ACCOUNT} candidates"}
    valid = [r for r in reserves if _num(r)]
    return {"paced": paced, "total": total,
            "min_reserve": min(valid) if valid else None,
            "reserve_ok": len(valid) == len(reserves) and all(r > 0 for r in valid)}


def _pace_bounded(pace: dict | None, name: str, w: dict, now: float) -> str | None:
    """Note when pace/reserve gate a long-window runs-out forecast; None when not bounded."""
    if not isinstance(pace, dict) or pace.get("error"):
        return None
    if not (pace.get("total") and pace.get("paced") == pace.get("total") and pace.get("reserve_ok")):
        return None
    duration = TIMED_WINDOWS_S.get(name)
    reset = w.get("reset_at")
    if duration is None or duration < 24 * 3600.0 or not _num(reset):
        return None
    floor = max(0.0, min((reset - now) / duration, 1.0))
    remaining = 1 - w["used"]
    return (f"{ACCOUNT} {name} burn forecast eta {w['eta_s'] / 3600:.1f}h is pace-bounded: "
            f"router paces all {pace['total']} {ACCOUNT} candidate(s) (remaining {remaining:.0%}, "
            f"reserve >= {pace['min_reserve']:.0%}); pace holds spend when remaining <= "
            f"{floor:.1%} of window left")


def _window_verdict(w: dict, now: float, name: str,
                    conservative_h: float | None = None, pace: dict | None = None) -> tuple[str, str] | None:
    """(verdict, cause) for one FRESH window, or None when the window is malformed.
    The cause names the window (5h or 7d): a 100%-used weekly reads differently from a spent 5h.
    A runs-out forecast must survive one quantization step of the history delta: when the
    conservative burn does not exhaust before reset, the window is ok and the note says why."""
    used, reset, eta = w.get("used"), w.get("reset_at"), w.get("eta_s")
    if not _num(used) or not _num(reset):
        return None
    if used > USED_LOW:
        cause = f"{ACCOUNT} {name} window used {used * 100:.0f}% (LOW)"
        if _num(eta) and _num(reset):
            cause += (f"; eta {eta / 60:.0f}m to depletion"
                      f"; reset in {(reset - now) / 3600:.1f}h")
        return "low", cause
    if _num(eta) and used >= BURN_MIN_USED and now + eta < reset:
        if conservative_h is not None:
            cons_eta = (1 - used) / conservative_h * 3600.0 if conservative_h > 0 else None
            if cons_eta is None or now + cons_eta >= reset:
                return "ok", (f"{ACCOUNT} {name} burn forecast eta {eta / 3600:.1f}h not robust "
                              f"to 1% quantization (conservative eta "
                              f"{'none' if cons_eta is None else f'{cons_eta / 3600:.1f}h'})")
        bounded = _pace_bounded(pace, name, w, now)
        if bounded:
            return "ok", bounded
        return "runs-out", (f"{ACCOUNT} {name} window burns out in {eta / 3600:.1f} h "
                            f"before reset in {(reset - now) / 3600:.1f} h (RUNS OUT BEFORE RESET)")
    return "ok", ""


def _fmt_window(w: dict) -> str:
    used = w.get("used")
    if not _num(used):
        return "unmeasured"
    parts = [f"used {used * 100:.0f}%"]
    if _num(w.get("burn_h")):
        parts.append(f"burn {w['burn_h'] * 100:.2f}%/h")
    if _num(w.get("eta_s")):
        parts.append(f"eta {w['eta_s'] / 3600:.0f}h")
    if _num(w.get("reset_at")):
        parts.append(f"reset {datetime.fromtimestamp(w['reset_at'], timezone.utc):%m-%d %H:%MZ}")
    return ", ".join(parts)


def _ledger_selections(path: Path, now: float) -> dict:
    """go-a selection counts from the ledger tail. The tail is a bounded read; when its
    earliest complete row is younger than the window, the count is a lower bound and the
    coverage instant is reported so the reader can see it."""
    out = {"1h": 0, "24h": 0, "models": {}, "coverage_s": None, "complete": True}
    if not path.exists():
        out["complete"] = False
        return out
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - LEDGER_TAIL_BYTES))
        blob = handle.read()
    lines = blob.split(b"\n")
    lines = lines[1:] if size > LEDGER_TAIL_BYTES else lines  # first fragment may be cut
    oldest = None
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if row.get("event") != "select":
            continue
        key = row.get("key")
        if not isinstance(key, str) or not key.startswith(PROVIDER_PREFIX):
            continue
        try:
            at = datetime.strptime(row["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        age = now - at.timestamp()
        if age < 0:
            age = 0.0
        oldest = age if oldest is None else max(oldest, age)
        out["24h"] += 1 if age <= 86400 else 0
        out["1h"] += 1 if age <= 3600 else 0
        model = key.split("/", 1)[1].split(":")[0] if "/" in key else key
        out["models"][model] = out["models"].get(model, 0) + 1
    if oldest is not None and oldest < 86400:
        out["complete"] = False
        out["coverage_s"] = int(oldest)
    return out


def _grade(windows: dict) -> str:
    used = (windows.get("7d") or {}).get("used")
    if _num(used):
        return "AMBER" if used >= AMBER_USED else "GREEN"
    return "UNKNOWN"


def _not_fresh_line(budget: dict) -> str | None:
    """Cause line when the go-a account itself is not FRESH, else None.

    Named before the publication-age check so an unchanged account keeps one
    cause: the file aging past MAX_AGE_S must not swap the account's own
    state (and its producer reason) for a bare publication complaint.
    """
    accounts = budget.get("accounts")
    account = accounts.get(ACCOUNT) if isinstance(accounts, dict) else None
    if not isinstance(account, dict) or account.get("state") == "FRESH":
        return None
    line = f"{ACCOUNT} account state {account.get('state')!r}, not FRESH (unmeasured)"
    reason = account.get("reason")
    if isinstance(reason, str) and reason:
        line += f": {reason}"
    return line


def evaluate(budget: dict, ledger: dict, now: float, weekly_usd=None,
             conservative_burn_h: dict | None = None, pace: dict | None = None) -> tuple[int, str]:
    """Pure verdict over the decoded budget payload; the ledger never changes the state,
    it only rides along so the subscriber reads the demand beside the window."""
    accounts = budget.get("accounts")
    if not isinstance(accounts, dict) or ACCOUNT not in accounts:
        return UNKNOWN, f"{ACCOUNT} account absent from engine budget (unmeasured)"
    account = accounts[ACCOUNT]
    if not isinstance(account, dict):
        return UNKNOWN, f"{ACCOUNT} account row malformed (unmeasured)"
    not_fresh = _not_fresh_line(budget)
    if not_fresh is not None:
        return UNKNOWN, not_fresh
    windows = account.get("windows")
    if not isinstance(windows, dict) or not windows:
        return UNKNOWN, f"{ACCOUNT} carries no windows (unmeasured)"
    weekly = windows.get("7d")
    weekly_state = weekly.get("state") if isinstance(weekly, dict) else "absent"
    if weekly_state != "FRESH":
        return UNKNOWN, f"{ACCOUNT} 7d weekly window unmeasured (state {weekly_state!r})"
    if not _fresh_window(weekly, now):
        return UNKNOWN, f"{ACCOUNT} 7d weekly observation or reset expired or invalid"
    parts = [f"{ACCOUNT} 7d {_fmt_window(weekly)}"]
    for name in ("5h", "monthly"):
        w = windows.get(name)
        if _fresh_window(w, now):
            parts.append(f"{name} {_fmt_window(w)}")
    used = weekly.get("used")
    if weekly_usd and _num(used):
        parts.append(f"≈ ${weekly_usd * used:.0f} of ${weekly_usd:.0f} weekly allowance used")
    sel = ledger["24h"]
    note = f"selections 24h={sel}" + ("" if ledger["complete"] else "+ (lower bound, partial tail)")
    note += f" 1h={ledger['1h']}"
    if ledger["models"]:
        top = max(ledger["models"].items(), key=lambda kv: kv[1])
        note += f" top={top[0]} x{top[1]}"
    note += "; tokens-per-wake unattributed (state buckets keyed provider|model)"
    cause = ""
    # The judged set is the policy's own: routing admission and provider_budget both gate on
    # 5h/7d only. The monthly window rides along as context because its early-window burn
    # extrapolation is the same unactionable-overburn class the 2026-11-18 budget-claude
    # false RED came from (used 0.01 gave eta ~52 h against a ~161 h reset).
    for name in ("5h", "7d"):
        w = windows.get(name)
        if not _fresh_window(w, now):
            continue
        verdict, why = _window_verdict(w, now, name, (conservative_burn_h or {}).get(name), pace)
        if verdict is None:
            return UNKNOWN, f"{ACCOUNT} {name} window malformed (unmeasured)"
        if verdict != "ok":
            return RED, why
        if why:
            parts.append(why)
    return GREEN, "; ".join(parts) + f"; {note}; grade {_grade(windows)}"


def _weekly_usd(home: Path):
    path = home / USD_FILE
    try:
        return float(path.read_text().strip())
    except (OSError, ValueError):
        return None


def run(home: Path, now: float, path: Path | None = None) -> tuple[int, dict]:
    budget_path = path or home / "engine" / "budget.json"
    try:
        budget = state_files.read_json(budget_path)
    except (OSError, ValueError) as exc:
        return UNKNOWN, {"verdict": "UNKNOWN", "cause": f"engine budget unreadable: {exc}"}
    if not isinstance(budget, dict):
        return UNKNOWN, {"verdict": "UNKNOWN", "cause": "engine budget unreadable: missing or not an object"}
    not_fresh = _not_fresh_line(budget)
    if not_fresh is not None:
        return UNKNOWN, {"verdict": "UNKNOWN", "cause": not_fresh}
    produced_at = budget.get("produced_at")
    if not _num(produced_at) or not now - budget_producer.MAX_AGE_S <= produced_at <= now + 5:
        return UNKNOWN, {"verdict": "UNKNOWN", "cause": "engine budget publication time expired or invalid"}
    ledger = _ledger_selections(home / "engine" / "routing-ledger.jsonl", now)
    cons: dict = {}
    accounts = budget.get("accounts")
    account_row = accounts.get(ACCOUNT) if isinstance(accounts, dict) else None
    windows = account_row.get("windows") if isinstance(account_row, dict) else None
    if isinstance(windows, dict):
        for name in ("5h", "7d"):
            w = windows.get(name)
            if isinstance(w, dict) and w.get("state") == "FRESH" and _num(w.get("reset_at")):
                burned = conservative_burn(home, now, name, float(w["reset_at"]))
                if burned is not None:
                    cons[name] = burned
    code, line = evaluate(budget, ledger, now, weekly_usd=_weekly_usd(home), conservative_burn_h=cons,
                          pace=_go_a_pace(home))
    gap, over = continuity(home, now)
    # Evidence for the reader, not a verdict: the window judged above is FRESH either way,
    # and a continuity RED would double-count the overburn path that already fires here.
    if gap is None:
        line += f"; history: no {ACCOUNT} rows (continuity unmeasured)"
    else:
        line += (f"; history: longest {ACCOUNT} observation gap {gap / 3600:.1f} h"
                 + (f", {over} over the {CONTINUITY_BOUND_S / 3600:.0f} h bound" if over else ""))
    state = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[code]
    return code, {"verdict": state, "account": ACCOUNT, "cause": line if code != GREEN else "",
                  "detail": line, "selections": ledger,
                  "continuity": {"gap_s": gap, "over_bound": over}}


def main(argv: list[str] | None = None) -> int:
    here = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", default=here, required=here is None, help="site home")
    parser.add_argument("--budget", default=None, help="budget.json path (default HOME/engine/budget.json)")
    parser.add_argument("--now", type=float, default=None, help="test override for the epoch clock")
    args = parser.parse_args(argv)
    home = Path(args.home)
    now = args.now if args.now is not None else datetime.now(timezone.utc).timestamp()
    code, report = run(home, now, Path(args.budget) if args.budget else None)
    print(f"budget-opencode-go: {report['verdict']}"
          + (f": {report['cause']}" if report.get("cause") else ""))
    # The labelled line already carries a RED/UNKNOWN cause verbatim. Printing the identical
    # detail again made producers.detail_brief() store the diagnosis twice, wasting half the
    # human verdict line. GREEN has no cause there, so its window reading still goes out raw.
    detail = report.get("detail") or ""
    if detail and detail != report.get("cause"):
        print(detail)
    return code


if __name__ == "__main__":
    sys.exit(main())

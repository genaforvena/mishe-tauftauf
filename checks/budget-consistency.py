#!/usr/bin/env python3
"""Detector: budget accounts and spontaneous wake routing fail closed.

Contract: docs/budget-json-contract.md, "budget-consistency check". Live ledger reconciliation
and router exhaustion are outside this check and appear in the output as not_checked.

Checks (RED when any fails):
  - a window marked FRESH whose observed_at is older than --max-age, or whose reset_at is not in
    the future, judged at the file's own produced_at (the number is old but shown FRESH: contract
    rule 4). The file is a snapshot the producer labelled at its own now; a window whose reset
    merely passes while the file ages is not a producer fault, because every consumer re-ages the
    window itself (yielding.spare_budget, engine_router.live_status, provider_budget) and the
    file is separately rejected as UNKNOWN once produced_at is older than --max-age.
  - a window with a non-numeric used/remaining/reset_at/observed_at field
  - an account whose state disagrees with its windows (FRESH needs every window FRESH and at
    least one window; UNREADABLE needs no windows or a malformed window; otherwise STALE)
  - an account marked FRESH with no windows
  - an account carrying a source diagnosis (reason) and no FRESH window whose source_observed_at
    is older than --max-age at the file's produced_at: the source stopped speaking while the file
    still looks current (the reason alone cannot tell a re-observed failure from hours of silence)
  - decision level (live file only): the pinned scheduler's admission (yielding.spare_budget, run in a fresh
    interpreter from runtime/current/src) disagrees with the admission rule recomputed from raw fields (FRESH account
    and windows, age 0..900 s and within 3600 s, reset ahead, floor met). No pin, or a pin that cannot be run, is UNKNOWN.
  - a pinned wake with only a due spontaneous intention under RED runs a paid candidate, or fails to
    choose an available free candidate when one is in its own roster. Synthetic delegates record
    selection and fallback without invoking a provider.
  - pinned routing admits a paced candidate below its weekly pace, holds an unpaced candidate
    for the same reading, or applies the weekly pace to the short window.
  - the pinned budget producer drops a fresh Codex observation after an unrelated collector row,
    or records a duplicate, older observation, or stale reading in the synthetic history.

Exit status:
  0  GREEN: every account row matches its windows and, at the file's own produced_at, no window is
     shown FRESH past its age or ahead of its reset
  2  RED: one of the checks above fails
  3  UNKNOWN: file missing, unreadable, not schema 1, produced_at older than --max-age, or no runnable pinned
     scheduler (a stale file or an unobserved decision cannot prove anything)

Usage: budget-consistency.py --home SITE_HOME [--max-age 900] [--now EPOCH] [--file PATH]
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
# A window carries the producer's full state set (budget_producer.SOURCE_STATES plus FRESH/STALE):
# the engine's own label is carried through, so UNKNOWN/UNATTRIBUTED/UNREADABLE are legitimate
# non-admitting states, never malformed. Only FRESH is judged against the age and reset rules.
WINDOW_STATES = {"FRESH", "STALE", "UNKNOWN", "UNATTRIBUTED", "UNREADABLE"}
# Account rows are produced as FRESH, STALE or UNREADABLE only (budget_producer.build_accounts).
ACCOUNT_STATES = {"FRESH", "STALE", "UNREADABLE"}
NOT_CHECKED = ["ledger select rows (rule 1)", "cooling/routing exhaustion (rules 2-3)"]
IDLE_ROUTING_EXPECTED = {
    "other-role-free": [[], "skipped"],
    "paid-first": [["free"], "completed"],
    "free-refuses": [["free"], "waiting"],
}
PACED_ROUTING_EXPECTED = {
    "behind-pace": "claude",
    "unpaced": "codex",
    "ahead-of-pace": "codex",
    "weekly-absent": "claude",
}
CODEX_HISTORY_EXPECTED = {"interleaved-provider": [1800, 90]}


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _iso_epoch(value) -> float | None:
    """Epoch seconds of a ``YYYY-MM-DDTHH:MM:SSZ`` blocked_until, or None when malformed."""
    if not isinstance(value, str) or len(value) != 20:
        return None
    if value[4] != "-" or value[7] != "-" or value[10] != "T" or value[13] != ":" or value[16] != ":" or value[19] != "Z":
        return None
    try:
        dt = datetime(int(value[0:4]), int(value[5:7]), int(value[8:10]),
                      int(value[11:13]), int(value[14:16]), int(value[17:19]), tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, OverflowError):
        return None


def check_window(account: str, name: str, w, produced_at: float, max_age: float, problems: list) -> str | None:
    """Return the window's state as shown in the file, or None when the window is malformed.

    The FRESH label is judged at the file's own ``produced_at`` (the clock the producer labels with),
    not at the read time: a window that was fresh when the file was written and whose reset merely
    passes afterwards is not a fault. Consumers re-age the window against their own clock."""
    if not isinstance(w, dict):
        problems.append(f"{account}.{name}: window is not an object")
        return None
    fields = ("used", "remaining", "reset_at", "observed_at")
    if not all(_num(w.get(f)) for f in fields):
        problems.append(f"{account}.{name}: non-numeric field among {fields}")
        return None
    shown = w.get("state")
    if shown not in WINDOW_STATES:
        problems.append(f"{account}.{name}: state {shown!r} is not a window state the producer writes")
        return None
    observed_at, reset_at = w["observed_at"], w["reset_at"]
    really_fresh = produced_at - max_age <= observed_at <= produced_at + 5 and reset_at > produced_at
    if shown == "FRESH" and not really_fresh:
        problems.append(
            f"{account}.{name}: shown FRESH but at produced_at age {produced_at - observed_at:.0f}s "
            f"(max {max_age:.0f}s) or reset_at {reset_at:.0f} not ahead"
        )
    return shown


def check_accounts(data: dict, produced_at: float, max_age: float) -> tuple[list, list, dict]:
    problems: list[str] = []
    exhausted: list[str] = []
    summary: dict[str, str] = {}
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        problems.append("accounts section missing or not an object")
        return problems, exhausted, summary
    for account, row in accounts.items():
        if not isinstance(row, dict):
            problems.append(f"{account}: row is not an object")
            continue
        state = row.get("state")
        if state not in ACCOUNT_STATES:
            problems.append(f"{account}: state {state!r} is not FRESH, STALE or UNREADABLE")
            continue
        windows = row.get("windows")
        if not isinstance(windows, dict):
            problems.append(f"{account}: windows missing or not an object")
            continue
        shown = []
        for name, w in windows.items():
            s = check_window(account, name, w, produced_at, max_age, problems)
            if s is not None:
                shown.append(s)
            if isinstance(w, dict) and _num(w.get("used")) and _num(w.get("remaining")):
                if w["used"] >= 0.99 or w["remaining"] <= 0:
                    exhausted.append(f"{account}.{name}")
        if len(shown) != len(windows):
            # a malformed window already reported; the account cannot be judged fully
            summary[account] = "MALFORMED"
            continue
        if not windows or row.get("malformed"):
            # the producer marks an account with a malformed window UNREADABLE even when other
            # windows read fine (budget_producer.build_budget): non-admitting, never FRESH
            expect = "UNREADABLE"
        # A source diagnosis can describe a window it could not publish at all. In that case
        # the remaining windows may all be FRESH while the account correctly remains STALE.
        elif isinstance(row.get("reason"), str) and row["reason"].strip():
            expect = "STALE"
        elif all(s == "FRESH" for s in shown):
            expect = "FRESH"
        else:
            expect = "STALE"
        if state == "FRESH" and not windows:
            problems.append(f"{account}: FRESH with no windows")
        elif state != expect:
            problems.append(f"{account}: state {state} but its windows say {expect}")
        seen = row.get("source_observed_at")
        # A spent window is a MEASUREMENT, not silence: used 100% (or nothing remaining) with its
        # reset still ahead explains a non-FRESH account on its own, and no successful reading can
        # exist until that reset (2026-12-19: codex-a refused at 01:31Z with its 43200m window 100%
        # used and resetting 17 Jan, so source_observed_at could never age below the bound and the
        # account read "source silent" at every tick — RED forever, re-offered hourly, though the
        # spent state was measured, reported and dispositioned). Only an account with no such
        # window falls through to the silent-source test below.
        spent_until_reset = any(
            isinstance(w, dict) and _num(w.get("reset_at")) and w["reset_at"] > produced_at
            and _num(w.get("used")) and _num(w.get("remaining"))
            and (w["used"] >= 0.99 or w["remaining"] <= 0)
            for w in windows.values())
        # A structured future blocked_until (a provider refusal, e.g. a codex usage limit at 98%
        # used, that will not be re-measured until its reset) is a known block, not a silent source.
        blocked_epoch = _iso_epoch(row.get("blocked_until"))
        known_blocked = blocked_epoch is not None and blocked_epoch > produced_at
        if (isinstance(row.get("reason"), str) and row["reason"].strip() and not spent_until_reset
                and not known_blocked
                and not any(s == "FRESH" for s in shown) and _num(seen)):
            # The account is unmeasured AND its source has said nothing for a full cadence. A reason
            # refreshed every tick (the native tap rewriting an upstream shape change) is not a
            # fault in itself, but an account nobody has read for hours must not masquerade as a
            # live failure. Judged at produced_at so a file written an hour ago is judged by its
            # own clock, matching the FRESH-window rule above.
            age = produced_at - seen
            if age > max_age:
                problems.append(
                    f"{account}: unmeasured with reason, but its source last observed "
                    f"{age:.0f}s ago (max {max_age:.0f}s) — source silent, not merely failing")
        summary[account] = state
    return problems, exhausted, summary


# Decision-level rule, written again here from the raw fields (not from budget_producer.window_fresh_at),
# so a regression in the shared freshness helper or in the scheduler's spare_budget cannot agree with
# itself. The scheduler applies two independent age bounds: its own evidence limit (BUDGET_MAX_AGE, 3600 s)
# and the producer's freshness rule (window_fresh_at, MAX_AGE_S, 900 s). Both are mirrored here and both
# must hold, so a window aged 901..3600 s is not admitted (DM 300163).
ADMIT_MAX_AGE_S = 3600.0
PRODUCER_MAX_AGE_S = 900.0
ADMIT_FLOORS = {"5h": 0.10, "7d": 0.05}   # mirrors yielding.SPARE_5H, SPARE_7D (2026-11-21), kept apart on purpose


def raw_admission(data: dict, now: float) -> bool:
    """True when some account has FRESH state and both 5h and 7d windows FRESH, recent (0..900 s old, and
    within the 3600 s evidence limit), not yet reset and above the spare floor. Computed from raw fields only."""
    for acct in (data.get("accounts") or {}).values():
        if not isinstance(acct, dict) or acct.get("state") != "FRESH" or not isinstance(acct.get("windows"), dict):
            continue
        ok = True
        for name, floor in ADMIT_FLOORS.items():
            w = acct["windows"].get(name)
            if not isinstance(w, dict) or w.get("state") != "FRESH" or not all(_num(w.get(f)) for f in ("remaining", "reset_at", "observed_at")):
                ok = False
                break
            age = now - w["observed_at"]
            ok = (
                0 <= age <= ADMIT_MAX_AGE_S
                and age <= PRODUCER_MAX_AGE_S
                and w["reset_at"] > now
                and w["remaining"] >= floor
            )
            if not ok:
                break
        if ok:
            return True
    return False


# Run in a fresh interpreter (-I: no PYTHONPATH, no cwd on sys.path) so no cached module can stand in for the
# pinned bytes. The child prints the file it actually imported and the decision it actually made.
_PROBE = r"""
import json, sys
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

src, home, now = sys.argv[1], sys.argv[2], float(sys.argv[3])
sys.path.insert(0, src)
from mishe_tauftauf import budget_producer, engine_router, engines, intentions, signal_store, wake, yielding
from mishe_tauftauf.state_files import write_json

role = "idle-budget-probe"
paid = {"engine": "claude", "model": "claude-haiku-5-5", "account": None}
free = {"engine": "omp", "model": "fixture/free", "account": None, "free": True}

def exercise(site, roster, refuse=False):
    clock = time.time()
    write_json(site / "engine" / "routes.json", {"version": 1, "roles": {
        role: roster, "other-role": [free],
    }})
    write_json(site / "engine" / "budget.json", {"schema": 1, "produced_at": clock, "accounts": {},
        "free_models": {engine_router.candidate_key(free): {
            "free": True, "in_routes": True, "verdict": "FREE", "observed_at": clock,
        }},
    })
    signal_store.register(site, "budget", max_age=900, now=clock)
    signal_store.observe(site, "budget", "RED", now=clock, source="budget-consistency")
    intentions.add(site, role, "idle-initiative", note="Synthetic idle wake", due=clock, spontaneous=True)
    engine = engines.for_role(site, role)
    attempts = []

    class Delegate:
        def __init__(self, candidate):
            self.free = candidate.get("free") is True

        def run(self, prompt, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            attempts.append("free" if self.free else "paid")
            if self.free and refuse:
                raise wake.EngineRejected("synthetic refusal before tools")
            yielding.settle(site, role, env["MISHE_WAKE_KEY"], text="Synthetic yield", result="verified",
                            now=clock, wall_writer=lambda *_: None)
            return 0

    with patch.object(wake.wake_memory, "memory_high_path", return_value=None), patch.object(
        engine, "_build", Delegate
    ), patch.object(engine_router, "credential_available", return_value=True):
        result = wake.run_wake(site, role, roles=[role], engine=engine, now=clock,
                               starter=lambda *_: None, mail_reader=lambda *_: [])
    return [attempts, result.outcome]

def exercise_pacing(site, clock):
    codex = {"engine": "codex", "model": "gpt-6.2-sol", "account": "codex-a"}
    cases = {
        "behind-pace": [True, 0.18],
        "unpaced": [False, 0.18],
        "ahead-of-pace": [True, 0.60],
        "weekly-absent": [True, None],
    }
    write_json(site / "engine" / "routes.json", {"version": 1, "roles": {
        case: [dict(codex, pace=paced), paid] for case, (paced, _) in cases.items()
    }})
    routes = engine_router.load_routes(site)["roles"]
    choices = {}
    for case, (_, weekly_remaining) in cases.items():
        windows = {"5h": {"remaining": 0.20, "reset_at": clock + 3600}}
        if weekly_remaining is not None:
            windows["7d"] = {"remaining": weekly_remaining, "reset_at": clock + 3 * 86400}
        write_json(site / "engine" / "budget.json", {"schema": 1, "produced_at": clock, "accounts": {
            "codex-a": {"provider": "openai-codex", "state": "FRESH", "windows": {
                name: dict(window, observed_at=clock, state="FRESH") for name, window in windows.items()
            }},
        }})
        choice = engine_router.choose(case, routes[case], engine_router.live_status(site), {}, clock * 1000)
        choices[case] = (choice["candidate"] or {}).get("engine")
    return choices

def exercise_codex_history(site, clock):
    reset = clock + 3 * 86400
    path = site / "operator" / "budget" / budget_producer.ENGINE_HISTORY
    path.parent.mkdir(parents=True)
    prior = {"at": clock - 1800, "q": {"codex-a/7d": [0.13, reset]}}
    other = {"at": clock, "q": {"go-a/7d": [0.0, reset]}}
    path.write_text(json.dumps(prior) + "\n" + json.dumps(other) + "\n")

    def record(observed_at, remaining, state="FRESH"):
        budget_producer.append_codex_history(site, clock, {"state": state, "windows": {"7d": {
            "remaining": remaining, "reset_at": reset, "observed_at": observed_at, "state": state,
        }}})

    record(clock - 90, 0.09)
    with path.open("a") as history:
        history.write(json.dumps(other) + "\n")
    record(clock - 90, 0.09)
    record(clock - 1800, 0.13)
    record(clock - 30, 0.08, state="STALE")
    points = budget_producer.load_burn_history(site, clock).get(("codex-a", "7d"), [])
    return {"interleaved-provider": [clock - at for at, _, _ in points]}

with TemporaryDirectory(prefix="idle-budget-", dir=Path(home) / "engine") as path:
    base = Path(path)
    idle_routing = {
        "other-role-free": exercise(base / "other", [paid]),
        "paid-first": exercise(base / "rank", [paid, free]),
        "free-refuses": exercise(base / "refusal", [free, paid], refuse=True),
    }
    paced_routing = exercise_pacing(base / "pace", time.time())
    codex_history = exercise_codex_history(base / "history", int(now))
print(json.dumps({"file": yielding.__file__, "decided": bool(yielding.spare_budget(home, now)),
                  "idle_routing": idle_routing, "paced_routing": paced_routing,
                  "codex_history": codex_history}))
"""


def check_admission(home: Path, data: dict, now: float) -> tuple[list, dict]:
    """Compare the scheduler's admission decision (yielding.spare_budget, which reads home/engine/budget.json)
    with raw_admission on the same data. Only the pinned release (home/runtime/current/src) is judged: with no
    pin, or with a pinned scheduler that cannot be imported or run, the decision is not observed and the result
    is UNKNOWN. A disagreement is RED. The checkout src is never used as a stand-in for the pin."""
    home = Path(home).resolve()
    pinned_src = home / "runtime" / "current" / "src"
    if not pinned_src.is_dir():
        return [], {"available": False, "reason": f"no pinned scheduler at {pinned_src} (runtime/current/src missing)"}
    src = pinned_src.resolve()
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _PROBE, str(src), str(home), repr(float(now))],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], {"available": False, "reason": f"pinned scheduler probe did not run: {exc}", "scheduler_src": str(src)}
    # The probe writes its scratch trees under engine/; the child's own cleanup runs only if it
    # reaches its end, so a killed or timed-out probe leaves them behind. Remove them here.
    for leftover in (home / "engine").glob("idle-budget-*"):
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-1:] or [""]
        return [], {"available": False, "reason": f"pinned scheduler not importable or raised: {tail[0]}", "scheduler_src": str(src)}
    try:
        probe = json.loads(proc.stdout)
        imported = Path(probe["file"]).resolve()
        decided = probe["decided"]
        routing = probe["idle_routing"]
        paced = probe["paced_routing"]
        history = probe["codex_history"]
    except (ValueError, KeyError, TypeError):
        return [], {"available": False, "reason": "pinned scheduler probe printed no decision", "scheduler_src": str(src)}
    if not imported.is_relative_to(src) or not isinstance(decided, bool):
        return [], {"available": False, "reason": f"imported {imported}, not under the pin {src}", "scheduler_src": str(src)}
    if not isinstance(routing, dict) or routing.keys() != IDLE_ROUTING_EXPECTED.keys() or any(
        not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], list)
        or not isinstance(row[1], str) for row in routing.values()
    ):
        return [], {"available": False, "reason": "pinned scheduler probe printed no idle routing evidence",
                    "scheduler_src": str(src)}
    if not isinstance(paced, dict) or paced.keys() != PACED_ROUTING_EXPECTED.keys():
        return [], {"available": False, "reason": "pinned scheduler probe printed no paced routing evidence",
                    "scheduler_src": str(src)}
    if not isinstance(history, dict) or not isinstance(history.get("interleaved-provider"), list):
        return [], {"available": False, "reason": "pinned producer probe printed no Codex history evidence",
                    "scheduler_src": str(src)}
    raw = raw_admission(data, now)
    summary = {"available": True, "decided": decided, "raw": raw, "scheduler_src": str(src),
               "scheduler_file": str(imported), "idle_routing": routing, "paced_routing": paced,
               "codex_history": history}
    problems = []
    if decided != raw:
        problems.append(f"admission disagrees: scheduler spare_budget={decided}, raw fields={raw}")
    for case, expected in IDLE_ROUTING_EXPECTED.items():
        if routing[case] != expected:
            problems.append(f"RED-budget idle routing {case}: observed {routing[case]!r}, expected {expected!r}")
    for case, expected in PACED_ROUTING_EXPECTED.items():
        if paced[case] != expected:
            problems.append(f"weekly quota routing {case}: observed {paced[case]!r}, expected {expected!r}")
    if history != CODEX_HISTORY_EXPECTED:
        problems.append(f"Codex quota history: observed sample ages {history!r}, expected {CODEX_HISTORY_EXPECTED!r}")
    return problems, summary


def run(home: Path, max_age: float, now: float, path: Path | None) -> tuple[int, dict]:
    target = path or home / "engine" / "budget.json"
    result: dict = {"file": str(target), "now": now, "max_age": max_age, "not_checked": NOT_CHECKED}
    try:
        data = json.loads(target.read_text())
    except FileNotFoundError:
        return UNKNOWN, {**result, "verdict": "UNKNOWN", "reason": "engine/budget.json does not exist"}
    except (OSError, ValueError) as exc:
        return UNKNOWN, {**result, "verdict": "UNKNOWN", "reason": f"unreadable: {exc}"}
    if not isinstance(data, dict) or data.get("schema") != 1:
        return UNKNOWN, {**result, "verdict": "UNKNOWN", "reason": "not a schema 1 budget file"}
    produced_at = data.get("produced_at")
    if not _num(produced_at):
        return UNKNOWN, {**result, "verdict": "UNKNOWN", "reason": "produced_at missing"}
    if now - produced_at > max_age:
        return UNKNOWN, {
            **result,
            "verdict": "UNKNOWN",
            "reason": f"file is {now - produced_at:.0f}s old, older than max_age {max_age:.0f}s",
        }
    problems, exhausted, summary = check_accounts(data, produced_at, max_age)
    if path is None:
        # The scheduler reads home/engine/budget.json itself, so the decision is only comparable for the live file.
        adm_problems, admission = check_admission(home, data, now)
        problems = problems + adm_problems
        result["admission"] = admission
        if not admission.get("available"):
            result.update({"accounts": summary, "exhausted_windows": exhausted, "problems": problems})
            return UNKNOWN, {**result, "verdict": "UNKNOWN", "reason": admission["reason"]}
    result.update({"accounts": summary, "exhausted_windows": exhausted, "problems": problems})
    if problems:
        return RED, {**result, "verdict": "RED"}
    return GREEN, {**result, "verdict": "GREEN"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", required=True, type=Path, help="site home holding engine/budget.json")
    parser.add_argument("--max-age", type=float, default=900.0)
    parser.add_argument("--now", type=float, default=None, help="epoch seconds (default: current time)")
    parser.add_argument("--file", type=Path, default=None, help="check this file instead of engine/budget.json")
    args = parser.parse_args(argv)
    now = args.now if args.now is not None else time.time()
    code, result = run(args.home, args.max_age, now, args.file)
    print(json.dumps(result, sort_keys=True, indent=1))
    return code


if __name__ == "__main__":
    sys.exit(main())

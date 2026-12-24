#!/usr/bin/env python3
"""Detector: a live ``select`` row's ``ceiling_s`` is the cut the run can actually reach.

``engine_router._admit`` stamps each select with ``max(limit, cap)`` where ``limit`` is the
soft deadline (``units.WAKE_TIMEOUT``) capped by any candidate ``timeout_s``, and ``cap`` is
``min(candidate hard_timeout_s, site horizon)``. A candidate cap below the soft deadline does
not shorten the run — ``RoutedEngine.hard_cap`` only applies a cap above the deadline — so
stamping the raw cap (the pre-f6ded5719 behaviour) expired the select early and dropped a
still-running wake from ``max_parallel`` (2026-12-13: every novice route carried a 1500 s cap
under the 1800 s deadline).

The stamp fix is commit ``f6ded5719``; this check judges rows written since that fix was
first *delivered* (the earliest delivered record whose sha descends from it, forming the
current unbroken run of fix-containing deliveries), and only *discriminating* rows: a select
whose chosen candidate's cap is below its limit, where the old and new formulas disagree. The
era is deliberately not bounded by the newest pin: pins move every hour or two while the only
discriminating route (novice, 1500 s caps) selects every ~40-180 min, so a newest-pin era
re-blanked the signal to UNKNOWN on almost every move even though correct discriminating
stamps were arriving all day (2026-12-14: eleven correct 1800 s novice stamps, the newest
42 min before the then-current pin delivered, yet UNKNOWN). Every later delivery is checked
to contain the fix; a newest delivery that does not (a rollback) leaves the era unbounded
and reads UNKNOWN, never a guessed floor. A correct newest discriminating stamp is GREEN; one
stamped exactly the old raw cap is RED (the delivered code is not the code that ran, or ran old
bytes). A select row records no cap, so a stamp matching neither formula cannot be judged
against today's routes: a routes.json edit since the row (a lowered cap) is UNKNOWN, named as
drift, rather than a RED that would blame the running code. The line also reports the newest
row's age and the era totals (discriminating selects and mismatches) judged against current
routes, so a stale sole row or an older wrong stamp is visible rather than hidden behind the
newest verdict. No discriminating row in the era yet is UNKNOWN — the case has not occurred
live, and that is not success; era selects whose candidate has since left ``routes.json``
cannot be judged, so the UNKNOWN line counts them as unjudged rather than letting the line say
the case never occurred. A candidate in routes.json's ``retired`` list is never selected
again, so an era select naming one judges only pre-retirement bytes — skipped from the newest
verdict and the era mismatch count, but counted and named when it is the newest discriminating
row, so a retired-only era reads UNKNOWN with the key, never GREEN. Unreadable routes, ledger,
delivered records or repository is UNKNOWN, never GREEN.

Exit status: 0 GREEN, 2 RED, 3 UNKNOWN.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
LEDGER_RELATIVE = Path("engine/routing-ledger.jsonl")
ROUTES_RELATIVE = Path("engine/routes.json")
RELEASES_RELATIVE = Path("work/releases")
# The commit that changed ``engine_router._admit`` to stamp the reachable cut. A select is
# judgeable only once a delivered pin contained this commit; see the module docstring.
STAMP_FIX = "f6ded571993d86fafb905d64a44fa53e2eb5da33"


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)

def _age_label(seconds: float) -> str:
    """Age at the size a reader judges: minutes, then hours, then days (as route-burn)."""
    seconds = max(0.0, float(seconds))
    if seconds < 90 * 60:
        return f"{seconds / 60:.0f} min ago"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h ago"
    return f"{seconds / 86400:.1f}d ago"


def candidate_key(cand: dict) -> str:
    """The ledger key for a candidate, mirroring ``engine_router.candidate_key``."""
    return f"{cand.get('engine')}:{cand.get('model')}:{cand.get('account') or '-'}"


def expected_stamp(cand: dict, horizon: float, soft_s: float) -> float:
    """The stamp ``_admit`` writes for ``cand`` under the delivered formula."""
    timeout_s = cand.get("timeout_s")
    limit = min(soft_s, float(timeout_s)) if _num(timeout_s) and timeout_s else float(soft_s)
    ceiling = cand.get("hard_timeout_s")
    cap = min(float(ceiling), float(horizon)) if _num(ceiling) and ceiling > 0 else float(horizon)
    return max(float(limit), cap)


def old_stamp(cand: dict, horizon: float) -> float:
    """The pre-fix stamp: the raw candidate cap, horizon when there is none."""
    ceiling = cand.get("hard_timeout_s")
    return min(float(ceiling), float(horizon)) if _num(ceiling) and ceiling > 0 else float(horizon)


def _parse_at(value):
    """Epoch seconds for a ledger ``at`` stamp (ISO-8601), or None when unusable."""
    if _num(value):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool | None:
    """True/False when git can answer, None when the repository cannot be read."""
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", ancestor, descendant],
            capture_output=True, text=True, timeout=30,
            env={"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                 "PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 0:
        return True
    if done.returncode == 1:
        return False
    return None

def _fix_descendants_under_head(repo: Path) -> set[str] | None:
    """Delivered-era shas that descend from ``STAMP_FIX`` and are ancestors of HEAD.

    ``git rev-list --ancestry-path STAMP_FIX..HEAD`` answers the ancestry question for every
    delivered sha descending from the fix in one call. Delivered shas outside the set (a
    rollback pin, a commit not reachable from HEAD) fall back to ``_is_ancestor``. None when
    git cannot answer (the repository is unreadable).
    """
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "rev-list", "--ancestry-path", f"{STAMP_FIX}..HEAD"],
            capture_output=True, text=True, timeout=30,
            env={"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                 "PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return set(done.stdout.split())


def _commit_time(repo: Path, sha: str) -> float | None:
    """Committer time (epoch seconds) of ``sha``, or None when git cannot answer."""
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "show", "-s", "--format=%ct", sha],
            capture_output=True, text=True, timeout=30,
            env={"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                 "PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    try:
        return float(done.stdout.strip())
    except ValueError:
        return None


def _git_ok(repo: Path, *args: str) -> bool:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, timeout=30,
            env={"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                 "PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _source_repo(home: Path) -> Path:
    """The clone holding the delivered shas: the site checkout when it has the stamp fix,
    otherwise this check's own repository (``{repo}/checks/...`` in the duty command),
    otherwise the pin's own worktree (via ``--git-common-dir``) for a cross-repo pin."""
    candidates = [home.parent, Path(__file__).resolve().parents[1]]
    for repo in candidates:
        if _git_ok(repo, "cat-file", "-e", f"{STAMP_FIX}^{{commit}}"):
            return repo
    try:
        done = subprocess.run(
            ["git", "-C", str(home / "runtime" / "current"), "rev-parse",
             "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, timeout=30,
            env={"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                 "PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
    except (OSError, subprocess.SubprocessError):
        return candidates[0]
    common = done.stdout.strip() if done.returncode == 0 else ""
    return Path(common).parent if common else candidates[0]


def era_start(home: Path) -> float | None:
    """When the stamp fix was first delivered, bounding the judgeable era from below.

    The earliest delivered record whose sha descends from ``STAMP_FIX``, provided every
    later delivered record also contains the fix (an unbroken run): a rollback delivery
    without the fix would make rows after it judgeable by a stamp the running code never
    wrote, so the run must reach the newest delivery. None when no delivered record can
    be read, ancestry cannot be answered, or the run is broken: without the bound, rows
    written by pre-fix code would be judged against the new formula.
    """
    directory = home / RELEASES_RELATIVE
    delivered: list[tuple[float, str]] = []
    try:
        for path in directory.glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            if (isinstance(record, dict) and record.get("phase") == "delivered"
                    and _num(record.get("delivered_at"))
                    and isinstance(record.get("sha"), str) and record["sha"]):
                delivered.append((float(record["delivered_at"]), record["sha"]))
    except (OSError, ValueError):
        return None
    if not delivered:
        return None
    delivered.sort()
    repo = _source_repo(home)
    fix_at = _commit_time(repo, STAMP_FIX)
    if fix_at is None:
        return None
    # A delivery before the fix commit existed cannot contain it; only the deliveries
    # since are ancestry-checked, so the scan stays the size of the unbroken run.
    era_records = [(at, sha) for at, sha in delivered if at >= fix_at]
    descendants = _fix_descendants_under_head(repo) if era_records else set()
    if descendants is None:
        return None
    floor = None
    for at, sha in era_records:
        # One rev-list answers ancestry for every fix-containing delivered sha reachable
        # from HEAD; only a rollback pin or a sha outside HEAD needs a per-sha git call.
        contains = True if sha in descendants else _is_ancestor(repo, STAMP_FIX, sha)
        if contains is None:
            return None
        if contains:
            if floor is None:
                floor = at
        elif floor is not None:
            return None  # a delivery after the fix lacks it: the run is broken
    return floor


def retired_keys(routes) -> frozenset:
    """Candidate keys in ``routes.json``'s ``retired`` list: the router never selects them.

    Raises ValueError on a malformed retired list so the caller answers UNKNOWN rather than
    silently treating a retired candidate as live (or vice versa), as route-burn does.
    """
    if not isinstance(routes, dict) or not isinstance(routes.get("retired"), list):
        raise ValueError("routes has no retired list")
    keys = set()
    for cand in routes["retired"]:
        if (not isinstance(cand, dict) or not isinstance(cand.get("engine"), str)
                or not isinstance(cand.get("model"), str)):
            raise ValueError(f"invalid retired candidate: {cand!r}")
        account = cand.get("account")
        if account is not None and not isinstance(account, str):
            raise ValueError(f"invalid retired candidate: {cand!r}")
        keys.add(f"{cand['engine']}:{cand['model']}:{account or '-'}")
    return frozenset(keys)


def evaluate(home: Path, soft_s: float) -> tuple[int, str]:
    """(exit code, line) for the newest discriminating select since the stamp fix delivered."""
    routes_path = home / ROUTES_RELATIVE
    ledger_path = home / LEDGER_RELATIVE
    try:
        routes = json.loads(routes_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return UNKNOWN, f"engine-select-ceiling: routes unreadable ({type(exc).__name__}: {exc}); UNKNOWN"
    roles = routes.get("roles") if isinstance(routes, dict) else None
    horizon = routes.get("hard_timeout_s") if isinstance(routes, dict) else None
    if not isinstance(roles, dict) or not _num(horizon):
        return UNKNOWN, "engine-select-ceiling: routes carry no roles map or site horizon; UNKNOWN"
    try:
        retired = retired_keys(routes)
    except ValueError as exc:
        return UNKNOWN, f"engine-select-ceiling: routes retired list unreadable ({exc}); UNKNOWN"
    # The same candidate key carries a different cap per role (novice subq is 1500 s, every
    # other role's subq is 2100 s), so the cap must be read from the row's own role.
    by_role_key: dict[tuple[str, str], dict] = {}
    for role, cands in roles.items():
        if not isinstance(cands, list):
            continue
        for cand in cands:
            if isinstance(cand, dict) and cand.get("engine") and cand.get("model"):
                by_role_key[(role, candidate_key(cand))] = cand
    start = era_start(home)
    if start is None:
        return UNKNOWN, "engine-select-ceiling: no delivered stamp-fix record to bound the era; UNKNOWN"
    # Only rows stamped at or after the era start can judge; a backward block read of
    # that window avoids re-reading the whole append-only ledger (the same fs-stall
    # class that bounded route-burn and wake-wait-stall). A block whose timestamps
    # cannot be placed falls back to the whole file inside ledger_events.
    if not ledger_path.is_file():
        return UNKNOWN, "engine-select-ceiling: ledger unreadable (ledger file missing); UNKNOWN"
    try:
        from mishe_tauftauf.router_text import ledger_events
        rows = list(ledger_events(ledger_path, since_ms=start * 1000))
    except (OSError, UnicodeError) as exc:
        return UNKNOWN, f"engine-select-ceiling: ledger unreadable ({type(exc).__name__}: {exc}); UNKNOWN"
    newest = None
    unjudged = 0
    retired_newest = None
    retired_total = 0
    era_total = 0
    era_mismatch = 0
    for row in reversed(rows):
        if row.get("event") != "select" or not _num(row.get("ceiling_s")):
            continue
        at = _parse_at(row.get("at"))
        if at is None or at < start:
            continue
        cand = by_role_key.get((row.get("role") or "", row.get("key") or ""))
        if cand is None:
            unjudged += 1
            continue
        want, old = expected_stamp(cand, float(horizon), soft_s), old_stamp(cand, float(horizon))
        if want == old:
            continue  # non-discriminating: both formulas stamp the same value
        if (row.get("key") or "") in retired:
            # Pre-retirement bytes only: the router never selects a retired candidate again,
            # so its stamp cannot judge the running code. Count it (and name the newest) so a
            # retired-only era reads UNKNOWN below, never a silent "never occurred".
            retired_total += 1
            if retired_newest is None:
                retired_newest = row
            continue
        era_total += 1
        got = float(row["ceiling_s"])
        if got != want:
            era_mismatch += 1
        if newest is None:
            # A mismatch is only the stale-code fingerprint when the stamp is exactly the old
            # formula's. Any other value fits a routes.json edit since the row was written (the
            # row records no cap): a lowered minimax cap turned a correct 3300 stamp into a
            # "mismatch" on 2026-12-14, so RED for it would falsely blame the running code.
            newest = (row, cand, want, old, "drift" if got != old else "stale")
    stamp = datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if newest is None:
        tail = (f"; {unjudged} select(s) in the era name a candidate no longer in routes, unjudged"
                if unjudged else "")
        retired_tail = ""
        if retired_total:
            where = (f"{retired_newest.get('at')} role={retired_newest.get('role')} "
                     f"key={retired_newest.get('key')}")
            retired_tail = (f"; {retired_total} discriminating select(s) in era name a retired "
                            f"candidate, unjudged (newest {where})")
        return UNKNOWN, (f"engine-select-ceiling: no discriminating select since the stamp fix delivered "
                         f"{stamp} (no chosen candidate with a cap below the {soft_s:g}s soft deadline); "
                         f"the live case has not occurred{tail}{retired_tail}, UNKNOWN")
    row, cand, want, old, verdict = newest
    got = float(row["ceiling_s"])
    at = _parse_at(row.get("at"))
    age = f", {_age_label(time.time() - at)}" if at is not None else ""
    where = f"{row.get('at')} role={row.get('role')} key={row.get('key')}{age}"
    era = f"; {era_total} discriminating select(s) in era, {era_mismatch} mismatched"
    if retired_total:
        era += f", {retired_total} retired-candidate select(s) in era, unjudged"
    if got == want:
        return GREEN, (f"engine-select-ceiling: GREEN newest discriminating select {where} stamped "
                       f"{got:g}s as delivered ({cand.get('model')} cap {cand.get('hard_timeout_s')}s "
                       f"under the {soft_s:g}s soft deadline; old formula would stamp {old:g}s){era})")
    if verdict == "drift":
        return UNKNOWN, (f"engine-select-ceiling: drift, newest discriminating select {where} stamped "
                         f"{got:g}s, neither formula's value now: delivered stamps {want:g}s, old "
                         f"{old:g}s ({cand.get('model')} cap {cand.get('hard_timeout_s')}s; routes.json "
                         f"changed since the row was written, so this cannot judge the running code){era}, UNKNOWN")
    return RED, (f"engine-select-ceiling: RED newest discriminating select {where} stamped {got:g}s, "
                 f"the old raw-cap formula exactly: delivered formula stamps {want:g}s "
                 f"({cand.get('model')} cap {cand.get('hard_timeout_s')}s under the {soft_s:g}s soft "
                 f"deadline); the running code is not the pinned code{era}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--now", type=float, default=None, help="unused; kept for producer parity")
    args = parser.parse_args(argv)
    try:
        from mishe_tauftauf.units import WAKE_TIMEOUT
        soft_s = float(WAKE_TIMEOUT)
    except Exception:  # the pinned package is the observation runtime; without it, do not guess
        print("engine-select-ceiling: pinned units.WAKE_TIMEOUT unavailable; UNKNOWN", file=sys.stderr)
        return UNKNOWN
    code, line = evaluate(args.home, soft_s)
    print(line, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

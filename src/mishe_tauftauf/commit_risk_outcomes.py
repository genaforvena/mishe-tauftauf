"""Ground truth for commit-risk rows: did a later fix or revert touch the same paths?

By default a read-only measurement. It reads the commit-risk ledger and the git
history of the checkout and reports, for every ledger row whose commit is at least
``WINDOW`` old, whether a later commit within that window was a fix or a revert on one
of the same paths. With ``--write`` it also fills ``outcome`` on those scored rows,
pairing each decision answer with a later observation; missing, pending and unscored
rows stay null so an unknown outcome is never turned into a pass. It never gates
delivery.

The proxy is weak on purpose: a fix-up is a sign that a commit needed follow-up work,
not proof that it was risky. Every written row carries ``outcome_basis`` so a later
calibration can tell this proxy from a stronger outcome. A row whose commit is missing
from git, or a window that has not yet elapsed, is counted as missing or pending, never
as clean. With no aged row the state is UNKNOWN.

Parsing (ledger JSON, ``git log`` output, command-line flags) lives in
``commit_risk_text``; this module works on plain values and owns the ledger rewrite.
"""

from __future__ import annotations

import json
import pathlib
import sys
import time

from mishe_tauftauf import commit_risk_text as text
from mishe_tauftauf import state_files

WINDOW = 72 * 3600


SCORED = ("clean", "followed")
OUTCOME_BASIS = "fix-or-revert-on-same-paths-within-72h"

def follow_ups(rows: list[dict], commits: list[dict], now: float, *, window: int = WINDOW) -> list[dict]:
    """Classify each ledger row as ``missing``, ``pending``, ``clean``, ``followed`` or ``unscored``.

    A followed row also carries ``fix_paths``, the matched fix's changed paths: one later
    fix can follow many earlier commits, so the paths say which file carried the churn
    the outcome is measuring (2026-12-19: ``tools/map_tiles.py`` carried 65 of the 147
    followed ``system0`` ``ordinary`` rows, and the rung comparison flips to z -0.34 from
    -3.98 once those rows are kept apart).
    """
    by_sha = {c["sha"]: c for c in commits}
    fixes = [c for c in commits if text.is_fix(c["subject"])]
    results: list[dict] = []
    for row in rows:
        sha = row.get("sha")
        commit = by_sha.get(sha)
        if commit is None:
            results.append({"sha": sha, "status": "missing", "fix": None, "fix_paths": []})
            continue
        if not commit["paths"]:
            if now - commit["ct"] < window:
                # a merge (no per-path diff in git log) cannot be matched to a fix on its paths,
                # and a young one is not aged either
                results.append({"sha": sha, "status": "unscored", "fix": None, "fix_paths": []})
            else:
                # An aged commit with no changed path introduced nothing a later fix could touch,
                # so it is clean, not unscored: leaving it null forever made every later fill
                # rewrite it and kept the summary understating its aged total (2026-12-14).
                results.append({"sha": sha, "status": "clean", "fix": None, "fix_paths": []})
            continue
        if now - commit["ct"] < window:
            results.append({"sha": sha, "status": "pending", "fix": None, "fix_paths": []})
            continue
        hit = None
        for fix in fixes:
            if fix["sha"] == sha or not (commit["ct"] < fix["ct"] <= commit["ct"] + window):
                continue
            if commit["paths"] & fix["paths"]:
                hit = fix
                break
        results.append({"sha": sha, "status": "followed" if hit else "clean",
                        "fix": hit["sha"] if hit else None,
                        "fix_paths": sorted(hit["paths"]) if hit else []})
    return results

def same_commit_measure(rows: list[dict], commits: list[dict], now: float, *, window: int = WINDOW) -> list[dict]:
    """The weaker control for ``follow_ups``: did *any* later commit touch the same paths?

    A fix or revert is only evidence if shared-path follow-up is not universal. This
    counts any later commit in the window, whatever its subject, so comparing the two
    rates shows how much of ``followed`` a label can actually explain.
    """
    by_sha = {c["sha"]: c for c in commits}
    later = sorted(commits, key=lambda c: c["ct"])
    results = []
    for row in rows:
        commit = by_sha.get(row.get("sha"))
        if commit is None:
            results.append({"sha": row.get("sha"), "status": "missing", "touch": None})
            continue
        if not commit["paths"]:
            results.append({"sha": commit["sha"], "status": "unscored", "touch": None})
            continue
        if now - commit["ct"] < window:
            results.append({"sha": commit["sha"], "status": "pending", "touch": None})
            continue
        hit = None
        for other in later:
            if other["sha"] == commit["sha"] or not (commit["ct"] < other["ct"] <= commit["ct"] + window):
                continue
            if commit["paths"] & other["paths"]:
                hit = other["sha"]
                break
        results.append({"sha": commit["sha"], "status": "touched" if hit else "untouched", "touch": hit})
    return results

def fill_outcomes(rows: list[dict], results: list[dict]) -> tuple[list[dict], int]:
    """Pair decisions with scored outcomes; leave missing, pending and unscored rows alone.

    Pure and idempotent: a second fill of the same rows changes nothing. A row that
    already carries a stronger outcome's basis is left alone. Order and every other
    field are preserved so the rewrite cannot rewrite history, with one recorded
    exception: a followed row also carries ``outcome_fix`` and ``outcome_fix_paths``,
    the later commit that followed it and the paths it changed, so a reader can tell
    one incident (a fix that follows forty rows) from forty independent ones without
    recomputing the match. A row written before those fields existed, or whose match
    now names a different fix, is rewritten to the current match and counted once.
    """
    by_sha = {r["sha"]: r for r in results if r["status"] in SCORED}
    filled = []
    count = 0
    for row in rows:
        result = by_sha.get(row.get("sha"))
        if row.get("outcome_basis") not in (None, OUTCOME_BASIS):
            filled.append(row)
            continue
        if result is None:
            filled.append(row)
            continue
        status = result["status"]
        fix, fix_paths = ((result.get("fix"), list(result.get("fix_paths") or []))
                          if status == "followed" else (None, []))
        if (row.get("outcome") == status and row.get("outcome_basis") == OUTCOME_BASIS
                and row.get("outcome_fix") == fix and row.get("outcome_fix_paths") == fix_paths):
            filled.append(row)
            continue
        row = dict(row, outcome=status, outcome_basis=OUTCOME_BASIS,
                   outcome_fix=fix, outcome_fix_paths=fix_paths)
        count += 1
        filled.append(row)
    return filled, count


def write_outcomes(ledger: pathlib.Path, results: list[dict]) -> int:
    """Re-read the ledger, fill scored outcomes and replace it atomically.

    Returns the number of rows changed. Nothing is written when no row scores, so a
    read-only run cannot alter the ledger or create its lock file: the unlocked
    pre-check returns 0 before taking any lock, and a concurrent write that makes a
    row score is filled by the next pass. A scored run re-reads under the exclusive
    lock and replaces the ledger without fsync: outcomes are recomputed from git on
    every pass, so a crash after the atomic rename is simply refilled, and skipping
    the sync keeps a root-filesystem fsync stall out of the lock that a mind's
    ``final_label`` rewrite also waits on.
    """
    _, count = fill_outcomes(text.load_rows(ledger), results)
    if not count:
        return 0
    with state_files.exclusive_lock(ledger):
        rows = text.load_rows(ledger)
        filled, count = fill_outcomes(rows, results)
        if not count:
            return 0
        payload = "".join(json.dumps(row, sort_keys=True) + "\n" for row in filled)
        state_files.write_text_atomic(ledger, payload, fsync=False)
        return count


def summary(results: list[dict]) -> tuple[str, str]:
    """Return (state, one line). UNKNOWN when no row is aged or any row lacks its commit."""
    total = len(results)
    missing = sum(1 for r in results if r["status"] == "missing")
    aged = [r for r in results if r["status"] in ("clean", "followed")]
    followed = sum(1 for r in aged if r["status"] == "followed")
    unscored = sum(1 for r in results if r["status"] == "unscored")
    if missing:
        return "UNKNOWN", f"{missing} of {total} ledger rows name a commit missing from git"
    if not aged:
        return "UNKNOWN", f"0 of {total} ledger rows are {WINDOW // 3600} h old; no ground truth yet"
    note = f" ({unscored} merge rows unscored)" if unscored else ""
    return "MEASURED", f"{followed} of {len(aged)} rows aged {WINDOW // 3600} h had a later fix or revert on their paths{note}"


def main(argv=None) -> int:
    args = text.outcome_args(argv)
    now = time.time() if args.now is None else args.now
    results = follow_ups(text.load_rows(args.ledger), text.git_commits(args.repo), now)
    state, line = summary(results)
    print(f"commit-risk-outcomes: {state} {line}")
    if args.write:
        try:
            count = write_outcomes(args.ledger, results)
        except OSError as exc:
            print(f"commit-risk-outcomes: write failed, ledger unchanged: {exc}", file=sys.stderr)
            return 1
        print(f"commit-risk-outcomes: filled {count} of {len(results)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())

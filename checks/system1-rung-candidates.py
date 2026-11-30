#!/usr/bin/env python3
"""System 0 replay of decided commit-risk answers, looking for a new path rule.

A wake used to answer "is there a path a System 0 rule could newly settle?" by
hand: replay the decision ledger against git history, tally model labels per
changed path, and look for an uncovered path with at least MIN_ROWS answers,
one label and no disagreement. This does that replay deterministically, calls
no model and gates no wake. Its output is evidence for a rule change in
``commit_risk_text.RULES``, which stays the authority for coverage. For each
candidate, replay the whole commit with one proposed exact-path rule to count
new decisions that agree or disagree with the historical model label.

Only decided System One rows count. Escalations have no label, and a commit
with no per-path diff (a merge) has no paths to tally. A row whose commit is
missing from git is reported and makes the replay UNKNOWN: a partial replay
cannot say there is no candidate.

Exit 0: replay complete; the candidate count (including zero) is a result.
Exit 2: the ledger, the rules or git history cannot be read; stay UNKNOWN.
"""
import argparse
import collections
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mishe_tauftauf import commit_risk_text as text  # noqa: E402
from mishe_tauftauf.commit_risk import system0  # noqa: E402

MIN_ROWS = 3


def estimate_settlement(samples, path, label):
    def proposed_label(changed_path):
        return label if changed_path == path else text.path_label(changed_path)

    decisions = collections.Counter(
        system0(paths, label_path=proposed_label)
        for _, subject, paths in samples
        if text.subject_label(subject) is None
    )
    decisions.pop(None, None)
    newly_settled = decisions.pop(label, 0)
    return newly_settled, decisions.total()


def replay(rows, repo, *, min_rows=MIN_ROWS):
    """Return evidence for the replay. Pure apart from reading git in ``changed_paths``.

    ``rows`` is a list of ledger dicts; ``repo`` a checkout path. Missing SHAs
    are collected, never dropped silently. No exception escapes for one bad row.
    """
    samples_by_path = collections.defaultdict(list)
    missing = []
    decided = 0
    merges = 0
    for row in rows:
        if not isinstance(row, dict) or row.get("source") != "system1" or not row.get("label"):
            continue
        decided += 1
        sha = row.get("sha")
        if not isinstance(sha, str) or not sha:
            missing.append(repr(sha))
            continue
        try:
            subject, paths = text.changed_paths(repo, sha)
        except (subprocess.CalledProcessError, OSError, UnicodeError):
            missing.append(sha)
            continue
        if not paths:
            merges += 1
            continue
        for path in paths:
            samples_by_path[path].append((row["label"], subject, paths))

    candidates = []
    for path, samples in samples_by_path.items():
        if len(samples) < min_rows or text.path_label(path) is not None:
            continue
        labels = {label for label, _, _ in samples}
        if len(labels) != 1:
            continue
        label = labels.pop()
        newly_settled, disagreements = estimate_settlement(samples, path, label)
        candidates.append({"path": path, "label": label, "rows": len(samples),
                           "newly_settled": newly_settled, "disagreements": disagreements})
    candidates.sort(key=lambda item: (-item["rows"], item["path"]))
    return {"decided": decided, "paths": len(samples_by_path), "merges": merges, "missing": missing,
            "candidates": candidates}


def evaluate(repo, ledger, *, min_rows=MIN_ROWS):
    """(0 | 2, reason) for a checkout and a ledger; never raises."""
    try:
        if not repo.is_dir():
            return 2, f"repo missing: {repo}"
        if not ledger.is_file():
            return 2, f"ledger missing: {ledger}"
        rows = text.load_rows(ledger)
        if not rows:
            return 2, "ledger empty: cannot replay"
        report = replay(rows, repo, min_rows=min_rows)
        if report["missing"]:
            return 2, f"git missing {len(report['missing'])} decided SHA(s): " + ", ".join(report["missing"][:3])
        found = report["candidates"]
        detail = (f"{report['decided']} decided rows over {report['paths']} paths, "
                  f"{len(found)} uncovered single-label candidate(s) at >= {min_rows} rows")
        if found:
            detail += ": " + ", ".join(
                f"{c['path']}={c['label']} ({c['rows']} votes, {c['newly_settled']} newly settled, "
                f"{c['disagreements']} disagreements)"
                for c in found[:5]
            )
        return 0, detail
    except (OSError, ValueError, UnicodeError) as exc:
        return 2, f"cannot replay: {exc}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--min-rows", type=int, default=MIN_ROWS)
    args = parser.parse_args(argv)
    status, reason = evaluate(args.repo, args.home / "decision-log" / "commit-risk.jsonl",
                              min_rows=args.min_rows)
    print(f"{'DONE' if status == 0 else 'UNKNOWN'}: {reason}")
    return status


if __name__ == "__main__":
    sys.exit(main())

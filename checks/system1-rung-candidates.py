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

Only decided System One rows count toward candidates. Escalations have no
label, and a commit with no per-path diff (a merge) has no paths to tally.
A row whose commit is missing from git makes the replay UNKNOWN: a partial
replay cannot say there is no candidate. Candidate discovery alone cannot
show a rule is safe, so a second pass replays every ledger row with the
proposed rule: it counts System 0 labels the rule would flip, escalations it
would settle, and System 0 rows whose recorded label differs from today's
rules. An escalation the model *refused* is counted apart, because a rule
cannot claim agreement from a refusal; so is an escalation the model answered
below threshold whose kept proposal contradicts the rule, which is a second,
differently-shaped way of disagreeing. A third shape is the diff itself: a
path rule sees which files changed, never how, so a candidate whose votes are
all additive diffs is excluded too, because the same rule would also label a
future removal routine (the model has answered a removal on ``ci.yml`` with the
escape option, and delivery waits on that workflow). An unreadable diff counts
as non-additive. This is a structural limit, not a bug to relax: path rules
decide by path, so any non-additive vote on the path excludes it. On
2026-12-11 the three remaining candidates each had one such vote
(``ci.yml``, ``commit_risk.py``, ``retention_text.py``), and no path with only
two agreeing votes earned a prefix-majority shortcut either (third vote agreed
9 of 15 times, the same 0.6 as any two-vote prefix). Re-measured 2026-12-15 on
the 4,264-row ledger: the third vote agreed 126 of 143 times after two
unanimous votes (0.88; 493 of 535 over every unanimous prefix), but a shuffle
null of labels within each path's sequence gives p 0.83, so that agreement is
the paths' label mix, not evidence for a two-vote bar. The other stronger basis
measured the same day also carries nothing: on paths with at least two votes
and more than one label, same-path vote pairs whose hunks overlap agreed
295 of 482 times (0.612) against 3,533 of 6,478 disjoint pairs (0.545), an
effect of 0.067 that a within-path label shuffle reproduces with p 0.20, so
hunk overlap does not predict agreement either; no basis replaces the three
unanimous, additive, unconflicted votes. A candidate carrying any
of the three is excluded, not adopted, and so is one whose replay shows a stale
System 0 row touching its own path (a recorded label today's rules no longer give),
since that row cannot certify a new rule for that path. A stale row on another path
is counted and reported, never used to exclude: rows are never reclassified, so a
ledger-wide veto would grow with every rule added and certify nothing after the
first one. A missing commit in that pass also
leaves the replay UNKNOWN.

Exit 0: replay complete; the candidate count (including zero) is a result.
Exit 2: the ledger, the rules or git history cannot be read; stay UNKNOWN.
"""
import argparse
import collections
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mishe_tauftauf import commit_risk_text as text  # noqa: E402
from mishe_tauftauf.commit_risk import system0  # noqa: E402

MIN_ROWS = 3
_SHA = re.compile(r"[0-9a-f]{40}")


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


def decided_label(subject, paths, *, label_path=None):
    """The production label: a path rule first, then the subject rule."""
    label = system0(paths) if label_path is None else system0(paths, label_path=label_path)
    return label if label is not None else text.subject_label(subject)


def full_ledger_effect(rows, commits, path, label):

    """Effect of adding one exact-path rule across every ledger row.

    ``commits`` maps a SHA to ``(subject, changed paths)`` from one git log.
    System 0 labels are compared before and after the rule, so a rule added
    since a row was recorded does not look like a flip; stale rows are counted
    separately. An escalation that becomes decided is a saving, not a flip;
    ones where the model chose the escape option are counted apart, because a
    rule cannot claim the model agreed with that decision.

    A stale row vetoes this candidate only when it touches ``path``. Measured
    2026-12-18: the ledger held 9 stale System 0 rows (5 ``telegram-bot-alive``,
    3 ``units-after-trip``, 1 ``voice-clone-ready``, all recorded ``routine``
    before their exact rules), and none of them touches any of the 15 candidate
    paths. A ledger-wide veto is absorbing: ``record_new`` never reclassifies a
    SHA, so every rule addition strands the rows its own rule now relabels, and
    after ``e85c8e248`` the check could never certify a candidate again. The
    rows off ``path`` are still counted, as ``stale_elsewhere``, so the number
    stays visible without pretending it bears on this path's decision.
    """
    def proposed_label(changed_path):
        return label if changed_path == path else text.path_label(changed_path)

    counts = {"system0_flips": 0, "escalations_settled": 0, "escape_settled": 0,
              "proposal_conflicts": 0, "stale_system0": 0, "stale_elsewhere": 0, "missing": 0}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("sha"), str):
            counts["missing"] += 1
            continue
        entry = commits.get(row["sha"])
        if entry is None:
            counts["missing"] += 1
            continue
        subject, paths = entry
        before = decided_label(subject, paths)
        after = decided_label(subject, paths, label_path=proposed_label)
        source = row.get("source")
        if source == "system0":
            if before != row.get("label"):
                counts["stale_system0" if path in paths else "stale_elsewhere"] += 1
            if after != before:
                counts["system0_flips"] += 1
        elif source == "escalate" and before is None and after is not None:
            counts["escalations_settled"] += 1
            if "escape" in str(row.get("reason") or "").lower():
                counts["escape_settled"] += 1
            # A below-threshold answer keeps the label the model did offer, and
            # that label can contradict the rule this replay is measuring. The
            # escape refusal above is not the only way a model refuses to agree.
            proposed = row.get("proposed_label")
            if isinstance(proposed, str) and proposed != after:
                counts["proposal_conflicts"] += 1
    return counts
def escalation_replay(rows, commits):
    """Historical escalations today's path rules would now settle, and their outcomes.

    A rule added after a commit was escalated settles it on replay, so this counts
    the delayed saving of the rule rung that the candidate pass cannot see (those
    rows carry no model label). ``followed`` counts rows whose later outcome was a
    fix or revert on the same paths, so a reviewer can compare the settled rate with
    the residual escalations' rate instead of assuming rules only take easy commits:
    ``residual_scored``/``residual_followed`` are that rate's denominator and
    numerator, counted exactly as the settled ones are.
    Read the settled/followed rates with the index's reach in mind: ``commits``
    typically comes from ``git log --all --reflog``, which misses a commit whose
    object survives with no ref and no reflog entry; such a row counts here as
    ``missing``, never silently dropped (``_audit_index`` reads those by SHA for
    the candidate pass, and ``evaluate`` calls this only on that augmented index,
    so a ``missing`` here means the object itself is gone). The residual count is
    likewise an upper bound on today's rules: every residual row's commit is in
    the index, but a commit the index missed would have been counted residual
    had it been read, so the true residual share is never higher than reported.
    """
    counts = {"settled": 0, "followed": 0, "scored": 0, "residual": 0, "missing": 0,
              "residual_scored": 0, "residual_followed": 0,
              "paired": 0, "agree": 0, "invalid_pairs": 0}
    for row in rows:
        if not isinstance(row, dict) or row.get("source") != "escalate":
            continue
        entry = commits.get(row.get("sha")) if isinstance(row.get("sha"), str) else None
        if entry is None:
            counts["missing"] += 1
            continue
        final = row.get("final_label")
        proposed = row.get("proposed_label")
        if final is not None and (
            not isinstance(final, str) or not final.strip()
            or not isinstance(proposed, str) or not proposed.strip()
        ):
            counts["invalid_pairs"] += 1
        elif isinstance(final, str) and final.strip() and isinstance(proposed, str) and proposed.strip():
            counts["paired"] += 1
            counts["agree"] += final == proposed
        subject, paths = entry
        scored = row.get("outcome") in ("clean", "followed")
        followed = row.get("outcome") == "followed"
        if decided_label(subject, paths) is None:
            counts["residual"] += 1
            counts["residual_scored"] += scored
            counts["residual_followed"] += followed
            continue
        counts["settled"] += 1
        counts["scored"] += scored
        counts["followed"] += followed
    return counts


def diff_shapes(repo: Path, shas) -> dict[str, dict[str, tuple[int, int] | None]]:
    """Per SHA, per changed path, ``(added, deleted)``; None when the count is not numeric.

    One ``git log --numstat`` reads every vote's diff, not one process per
    commit. A path rule sees which files changed, never how: a workflow or config
    file that only gains lines is not the same decision as one that loses them,
    and the model has answered a removal on ``ci.yml`` with the escape option, so
    a candidate whose votes include a removal is not agreement for a rule that
    would also label a future removal. A rename (``-z`` numstat spells it as an
    empty path field, then the old and new path) is recorded as None: it is not
    a shape a path rule can judge. An unreadable log is an empty mapping, and
    every vote then counts as unmeasured.
    """
    shas = sorted(set(shas))
    if not shas:
        return {}
    proc = subprocess.run(["git", "-C", str(repo), "log", "--no-walk", "--numstat", "--format=%H", "-z", *shas],
                          capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return {}
    shapes: dict[str, dict[str, tuple[int, int] | None]] = {}
    current = None
    index = 0
    fields = proc.stdout.split("\0")
    while index < len(fields):
        field = fields[index].lstrip("\n")
        index += 1
        if not field:
            continue
        if _SHA.match(field):
            current = field
            shapes[current] = {}
            continue
        parts = field.split("\t")
        if len(parts) != 3 or current is None:
            continue
        added, deleted, changed = parts
        if changed == "":
            index += 2  # a rename: old and new path follow as separate fields
            continue
        shapes[current][changed] = ((int(added), int(deleted))
                                    if added.isdigit() and deleted.isdigit() else None)
    return shapes


def non_additive_votes(repo: Path, rows, path: str, commits) -> list[str]:
    """SHAs of decisions touching ``path`` whose diff is not purely additive.

    ``commits`` maps a SHA to ``(subject, changed paths)`` from one git log, as
    in ``full_ledger_effect``, so this pass starts no git process per row. A
    missing or unreadable diff counts as non-additive: an unmeasured diff must
    not certify a rule as safe.
    """
    touching = []
    for row in rows:
        if not isinstance(row, dict) or row.get("source") != "system1" or not row.get("label"):
            continue
        sha = row.get("sha")
        if not isinstance(sha, str) or not sha or sha not in commits:
            continue
        if path in commits[sha][1]:
            touching.append(sha)
    shapes = diff_shapes(repo, touching)
    found = []
    for sha in touching:
        shape = shapes.get(sha, {}).get(path)
        if shape is None or shape[1] > 0:
            found.append(sha)
    return found


def head_paths(repo: Path) -> set[str] | None:
    """Paths in the checkout's HEAD tree, or None when HEAD cannot be read.

    A path that no longer exists in the checkout cannot receive future
    commits, so an exact-path rule for it settles nothing. The retirement
    commit is still in history, so its model votes stay in the replay.
    """
    proc = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", "--name-only", "-z", "HEAD"],
                          capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return None
    return {path for path in proc.stdout.split("\0") if path}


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

def _audit_index(repo, rows, commits):
    """Add ledger commits outside every ref but still readable by SHA.

    A rollback rewind leaves a commit behind HEAD, so ``git log --all`` no longer
    lists it even though its object and changed paths remain. Read those directly
    instead of calling the full-ledger replay UNKNOWN. An absent or unreadable
    object stays missing: a partial audit must not certify a rule as safe.
    """
    for row in rows:
        if not isinstance(row, dict):
            continue
        sha = row.get("sha")
        if not isinstance(sha, str) or not sha or sha in commits:
            continue
        try:
            subject, paths = text.changed_paths(repo, sha)
        except (subprocess.CalledProcessError, OSError, UnicodeError, ValueError, KeyError, TypeError):
            continue
        commits[sha] = (subject, sorted(paths))
    return commits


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
        live = head_paths(repo)
        if live is None:
            # An unreadable HEAD tree must not hide a candidate: keep the full list.
            retired = []
        else:
            retired = [c for c in found if c["path"] not in live]
            found = [c for c in found if c["path"] in live]
        detail = (f"{report['decided']} decided rows over {report['paths']} paths, "
                  f"{len(found)} uncovered single-label candidate(s) at >= {min_rows} rows")
        if retired:
            detail += (f"; {len(retired)} retired path(s) skipped (not in the HEAD tree): "
                       + ", ".join(c["path"] for c in retired))
        elif live is None:
            detail += "; HEAD tree unreadable, no retired path was skipped"
        if found:
            commits = _audit_index(repo, rows, {c["sha"]: (c["subject"], sorted(c["paths"]))
                                                for c in text.git_commits(repo)})
            effects = [full_ledger_effect(rows, commits, c["path"], c["label"]) for c in found]
            shapes = [non_additive_votes(repo, rows, c["path"], commits) for c in found]
            missing_full = sum(effect["missing"] for effect in effects)
            # One line per candidate: a single joined line overflows a display's
            # line cap and hides the tail candidates' reasons.
            detail += ":\n" + "\n".join(
                f"- {c['path']}={c['label']} ({c['rows']} votes, {c['newly_settled']} newly settled, "
                f"{c['disagreements']} disagreements) [full ledger: "
                f"{e['system0_flips']} System 0 flips, {e['escalations_settled']} escalations settled, "
                f"{e['stale_system0']} stale, {e['missing']} missing, "
                f"{e['escape_settled']} model escape choices, "
                f"{e['proposal_conflicts']} below-threshold proposal conflicts, "
                f"{len(shape)} non-additive diff votes] "
                + ("EXCLUDED: " + ", ".join(
                    reason + (f" ({', '.join(sha[:9] for sha in shape)})" if reason.startswith("non-additive") else "")
                    for reason, count in (("escape refusals are not agreement", e["escape_settled"]),
                                          ("below-threshold proposals conflict", e["proposal_conflicts"]),
                                          ("non-additive diffs are not agreement", len(shape)),
                                          ("stale System 0 rows", e["stale_system0"]))
                    if count) if e["escape_settled"] or e["proposal_conflicts"] or shape or e["stale_system0"] else "no escape refusals")
                for c, e, shape in zip(found, effects, shapes)
            )
            excluded = sum(1 for e, shape in zip(effects, shapes)
                           if e["escape_settled"] > 0 or e["proposal_conflicts"] > 0 or shape or e["stale_system0"] > 0)
            detail += f"; {len(found) - excluded} without refusals or conflicts, {excluded} excluded"
            elsewhere = max((e["stale_elsewhere"] for e in effects), default=0)
            if elsewhere:
                detail += (f"; {elsewhere} stale System 0 row(s) touch no candidate path and do not exclude one")
            if missing_full:
                return 2, f"git missing {missing_full} ledger row(s) in full-ledger audit: {detail}"
            settled = escalation_replay(rows, commits)
            if settled["missing"]:
                return 2, f"git missing {settled['missing']} escalation row(s) in replay: {detail}"
            detail += (f"; escalations replayed: {settled['settled']} now settled by today's rules "
                       f"({settled['followed']} of {settled['scored']} scored followed), "
                       f"{settled['residual']} still residual "
                       f"({settled['residual_followed']} of {settled['residual_scored']} scored followed), "
                       f"{settled['agree']} of {settled['paired']} mind-paired rows agree with the offer, "
                       f"{settled['invalid_pairs']} invalid pairing row(s)")
        return 0, detail
    except (OSError, ValueError, UnicodeError, subprocess.CalledProcessError) as exc:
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

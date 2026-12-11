#!/usr/bin/env python3
"""Detector: every live commit-risk escalation keeps its model evidence.

Since release 8078708e (delivered 2026-11-30T03:34:10Z), an escalation row in
SITE/decision-log/commit-risk.jsonl keeps ``label: null`` and records the
offered answer as ``proposed_label`` with its ``probabilities``. That evidence
is the only way to calibrate the 0.7 threshold later. Earlier rows lack it and
are not a fault; a commit the provider did not answer is not logged at all, so
an empty post-cutoff set means the contract has not been exercised, not that it
holds.

Exit status:
  0  every post-cutoff escalation row carries the evidence
  2  a post-cutoff escalation row lost it, or answers a mind instead of
     leaving ``label: null``
  3  undecidable: no post-cutoff escalation row, or a missing, corrupt or
     unstamped ledger
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import sys
from pathlib import Path

LEDGER = "decision-log/commit-risk.jsonl"
# Release 8078708e delivered 1796009650.3255117 (2026-11-30T03:34:10Z), the
# first running bytes with proposed-label logging. Fixed because symlink mtime
# moves at every later pin; source: SITE/work/releases/8078708e-...json.
SINCE = 1796009650.3255117
OK, FAIL, UNKNOWN = 0, 2, 3


def _reject_constant(name):
    raise ValueError(f"non-finite JSON constant {name}")


def _rows(path):
    """Parsed JSON rows; ValueError on a missing, corrupt or non-object line."""
    if not path.is_file():
        raise ValueError(f"{path} missing")
    rows = []
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line, parse_constant=_reject_constant)
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{number}: row is not an object")
            rows.append(row)
    return rows


def _time(row, path):
    at = row.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        raise ValueError(f"{path}: escalation row has no finite 'at': {row.get('sha')!r}")
    return at


def _chance_agreement(proposed: list[str], finals: list[str]) -> tuple[float, float]:
    """(expected agreements, one-sided p) if ``finals`` were shuffled across rows.

    Exact permutation null: every assignment of the final-label multiset to the
    paired rows is equally likely. The DP walks the rows carrying the remaining
    label counts and, per state, the number of assignments by agreement count.
    The p-value is P(agreements >= observed), so a small value is what would
    argue the model's offer separates from the paired minds' labels. Nothing
    decides from these numbers; they are the calibration evidence.
    """
    observed = sum(1 for p, f in zip(proposed, finals) if p == f)
    remaining = collections.Counter(finals)
    labels = sorted(remaining)
    # state -> polynomial: index k is the number of assignments with k agreements
    states: dict[tuple[int, ...], list[int]] = {tuple(remaining[l] for l in labels): [1]}
    for offer in proposed:
        nxt: dict[tuple[int, ...], list[int]] = {}
        for counts, ways in states.items():
            for i, label in enumerate(labels):
                if not counts[i]:
                    continue
                hit = 1 if label == offer else 0
                left = list(counts)
                left[i] -= 1
                key = tuple(left)
                target = nxt.setdefault(key, [0] * (len(ways) + 1))
                for k, w in enumerate(ways):
                    target[k + hit] += w
        states = nxt
    ways = next(iter(states.values()))
    total = sum(ways)
    expected = sum(k * w for k, w in enumerate(ways)) / total
    tail = sum(w for k, w in enumerate(ways) if k >= observed)
    return expected, tail / total

def evaluate(home: Path, since: float = SINCE) -> tuple[int, str]:
    """(code, verdict) for the logging contract, without raising."""
    path = home / LEDGER
    try:
        selected = []
        for row in _rows(path):
            if row.get("source") != "escalate":
                continue
            at = _time(row, path)
            if at >= since:
                selected.append((row, at))
    except (OSError, ValueError) as exc:
        return UNKNOWN, f"{exc}; cannot decide the escalation-evidence contract"
    calibrated = agree = 0
    disagreements: list[float] = []
    proposed_labels: list[str] = []
    final_labels: list[str] = []

    if not selected:
        return UNKNOWN, (f"no escalation row stamped after {since:.3f} in {path}; "
                         f"the proposed-label contract has not been exercised")

    for row, _ in selected:
        sha = str(row.get("sha", "<no sha>"))
        if row.get("label") is not None:
            return FAIL, f"{sha}: escalation row answers label={row['label']!r}; a mind must still decide it"
        proposed = row.get("proposed_label")
        if not isinstance(proposed, str) or not proposed.strip():
            return FAIL, f"{sha}: escalation row has no proposed_label string; threshold calibration loses this answer"
        probabilities = row.get("probabilities")
        if not isinstance(probabilities, dict) or not probabilities:
            return FAIL, f"{sha}: escalation row has no probabilities record; threshold calibration loses this answer"
        final_label = row.get("final_label")
        if final_label is not None:
            if not isinstance(final_label, str) or not final_label.strip():
                return FAIL, f"{sha}: final_label is not a label string; calibration loses this outcome"
            calibrated += 1
            proposed_labels.append(proposed)
            final_labels.append(final_label)
            if final_label == proposed:
                agree += 1
            else:
                # A disagreement at high offered confidence is what would move the
                # threshold up; at low confidence it argues the band is already
                # escalated correctly. The numbers, not a verdict, are the output.
                confidence = row.get("confidence")
                if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
                    disagreements.append(float(confidence))

    newest = max(at for _, at in selected)
    detail = (f"{len(selected)} post-cutoff escalation row(s) keep label: null with proposed_label "
              f"and probabilities; {calibrated} paired with a mind's final label")
    if calibrated:
        expected, p_value = _chance_agreement(proposed_labels, final_labels)
        shown = (f"p={p_value:.2f}" if p_value >= 0.01 else
                 "p<0.001" if p_value < 0.001 else "p<0.01")
        detail += (f" ({agree} agree with the offer, {calibrated - agree} disagree, "
                   f"{expected:.1f} expected by chance, one-sided {shown}")
        if disagreements:
            detail += f"; disagree at offered confidence {', '.join(f'{c:.2f}' for c in sorted(disagreements))}"
        detail += ")"
        # The permutation null asks whether the offer knows *which* row is which.
        # A constant answer to the most common final label scores the same when the
        # offer mostly repeats that label, so the majority baseline is reported
        # beside it: agreement above chance is not evidence of skill above a constant.
        counts = collections.Counter(final_labels)
        majority_label, majority_hits = counts.most_common(1)[0]
        detail += (f"; a constant {majority_label!r} would agree {majority_hits} "
                   f"({majority_hits / calibrated:.2f})")
    return OK, f"{detail}; newest {newest:.3f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    parser.add_argument("--since", type=float, default=SINCE,
                        help="cutoff epoch for rows that must carry the evidence")
    args = parser.parse_args(argv)
    code, detail = evaluate(Path(args.home), args.since)
    print(f"{'OK' if code == OK else 'FAIL' if code == FAIL else 'UNKNOWN'}: {detail}")
    return code


if __name__ == "__main__":
    sys.exit(main())

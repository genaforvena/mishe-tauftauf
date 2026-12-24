#!/usr/bin/env python3
"""Signal: the commit-risk ordinary-gate decision rule has fired.

``docs/decision-rungs.md`` states the rule that would move
``commit_risk.ORDINARY_THRESHOLD`` from 0.50 toward 0.70: raise it when paired
agreement in the decided 0.5-0.7 band falls clearly below 80% (the printed
lower binomial tail ``P(X<=A)`` at a true 0.8 is at most 0.01 under repeated
reading), or when matured band outcomes follow clearly more than the aged rows
above the 0.7 gate (the printed one-sided hypergeometric p is at most 0.01
under repeated reading). Until this signal existed the trigger lived only in
a research-methods wall and a timer, so a true drop below 80% could go
unnoticed for days while the gate kept deciding low-confidence rows.

The row selection, tail helpers and the live gate cuts come from
``checks/commit-risk-escalation-evidence.py``; this script imports them rather
than re-deriving the sample, so the evidence reading and the trigger cannot
drift apart.

Verdicts:
- GREEN (0): neither tail is at or below the trigger.
- RED (2): at least one is; the verdict names which and prints the counts.
- UNKNOWN (3): the ledger is missing/corrupt, or the decided band has no
  paired row yet so agreement cannot be read.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "commit_risk_escalation_evidence",
    Path(__file__).parent / "commit-risk-escalation-evidence.py")
_evidence = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_evidence)

# docs/decision-rungs.md: "clearly" under repeated reading is 0.01 for both
# tails; the agreement line is the 80% hypothesis about the low gate.
AGREEMENT_LINE = 0.8
TAIL = 0.01


def evaluate(home: Path, since: float | None = None, tail: float = TAIL) -> tuple[int, str]:
    """(code, verdict) for the decision-rule trigger, without raising."""
    cutoff = _evidence.SINCE if since is None else since
    try:
        paired, _scored, aged = _evidence.band_evidence(home, cutoff)
    except (OSError, ValueError) as exc:
        return 3, f"UNKNOWN: cannot read the commit-risk ledger: {exc}"
    if not paired:
        return 3, ("UNKNOWN: the decided ordinary 0.5-0.7 band has no paired row yet; "
                   "the agreement tail cannot be read")
    agree = sum(1 for row in paired if _evidence.effective_label(row) == row["proposed_label"])
    agreement_tail = _evidence._tail_at(agree, len(paired), AGREEMENT_LINE)
    band = [hit for value, hit in aged
            if _evidence.ORDINARY_CUT <= value < _evidence.GATE_CUT]
    gate = [hit for value, hit in aged if value >= _evidence.GATE_CUT]
    outcome_tail = _evidence._upper_tail(sum(band), len(band), sum(gate), len(gate))
    detail = (f"band {len(paired)} paired, {agree} agree, "
              f"P(X<={agree} | 0.8)={agreement_tail:.3f}; outcomes "
              f"{sum(band)} of {len(band)} in band followed vs {sum(gate)} of {len(gate)} "
              f"at the 0.7 gate, one-sided p={outcome_tail:.3f}")
    fired = []
    if agreement_tail <= tail:
        fired.append("paired agreement lower tail")
    if outcome_tail <= tail:
        fired.append("band-follows-more outcome control")
    if fired:
        return 2, (f"RED: {', '.join(fired)} at or below {tail:g} under repeated "
                   f"reading: {detail}")
    return 0, f"GREEN: neither tail is at or below {tail:g}: {detail}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", "--site", dest="site", type=Path, required=True,
                        help="SITE_HOME holding decision-log/commit-risk.jsonl")
    parser.add_argument("--since", type=float, default=None,
                        help="cutoff stamp for counted rows (default: the ledger cutoff)")
    parser.add_argument("--tail", type=float, default=TAIL,
                        help="trigger tail under repeated reading (default 0.01)")
    args = parser.parse_args(argv)
    code, verdict = evaluate(args.site, since=args.since, tail=args.tail)
    print(f"commit-risk-gate-trigger: {verdict}",
          file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

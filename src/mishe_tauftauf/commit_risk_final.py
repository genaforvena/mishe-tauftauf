#!/usr/bin/env python3
"""Record the mind's final label for a commit-risk escalation.

A mind that settles an escalation runs this once with the commit SHA and the label
it actually chose. It pairs the decision service's ``proposed_label`` with a real
outcome in the same ledger row, so the confidence threshold can later be calibrated
from evidence. It never changes the model's label, the probabilities or delivery.
"""
import sys

from mishe_tauftauf import commit_risk, commit_risk_text as text


def main(argv: list[str] | None = None) -> int:
    args = text.final_label_args(argv)
    try:
        if args.independent_reader is not None:
            changed = commit_risk.record_independent_read(
                args.home, args.sha, args.label,
                reader=args.independent_reader, reason=args.reason)
        else:
            changed = commit_risk.record_final_label(args.home, args.sha, args.label)
    except (OSError, ValueError) as exc:
        print(f"mishe: commit-risk-final: FAIL: {exc}")
        return 2
    state = "recorded" if changed else "already recorded"
    kind = " independent read" if args.independent_reader is not None else ""
    print(f"mishe: commit-risk-final:{kind} {state} {args.sha} {args.label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

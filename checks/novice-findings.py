#!/usr/bin/env python3
"""Detector: a fix a novice round got stuck on was never retested, or an open finding aged out.

``checks/novice-unaided.py`` asks whether the newcomer tasks still pass. This one asks the
other question: did every place the round got stuck end with an answer that was checked?

The novice round records one finding per step it got stuck on (``novice.py``, kind ``docs``
for words and ``program`` for a command, with a resolver for each). The finding moves
``open -> sent -> fixed -> retested``; ``disputed`` ends one an owner rejected with evidence.
``mishe novice finding add --status fixed --commit SHA`` records a fix, and the next round that
passes that task on the same task-set version retests it automatically.

GREEN    every finding is retested, disputed, still open within its stated ``check_by`` date, or
         fixed within ``novice.RETEST_GRACE`` and awaiting the next same-version round
RED      a finding marked ``fixed`` whose same-version round ran the task and failed, or did not
         arrive within the grace (the book or the program claims a fix that nobody has shown
         works), or an open/sent finding past its ``check_by`` date. The cause names the finding,
         its task and the resolver that owes the answer.
UNKNOWN  no finding has been recorded yet (a new site, or a round that has not run).

Exit status: 0 GREEN, 2 RED, 3 UNKNOWN.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import novice  # noqa: E402

GREEN, RED, UNKNOWN = 0, 2, 3
SIGNAL = "novice-findings"
EVERY, TIMEOUT, MAX_AGE = 3600, 60, 4 * 3600
SUBSCRIBERS = tuple(sorted(set(novice.RESOLVERS.values())))


def publish(home: Path, result: dict, now: float) -> None:
    from mishe_tauftauf import signal_store

    signal_store.register(home, SIGNAL, max_age=float(MAX_AGE), subscribers=SUBSCRIBERS,
                          wake_on="state", now=now)
    if result["verdict"] == "UNKNOWN":
        signal_store.observe_unknown(home, SIGNAL, now=now, source="checks/novice-findings.py",
                                     reason=result["why"])
        signal_store.refresh(home, SIGNAL, now=now)
    else:
        value = "GREEN" if result["verdict"] == "GREEN" else "RED"
        signal_store.observe(home, SIGNAL, value, now=now, source="checks/novice-findings.py",
                             reason="" if value == "GREEN" else result["why"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", type=Path, default=None, help="site home; defaults to MISHE_SEED_HOME")
    args = parser.parse_args(argv)
    raw = args.home or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not raw:
        print("UNKNOWN novice-findings: no site home", file=sys.stderr)
        return UNKNOWN
    home, now = Path(raw), time.time()
    result = novice.findings_read(home, now=now)
    publish(home, result, now)
    print(f"{result['verdict']} {SIGNAL}: {result['why']}")
    return {"GREEN": GREEN, "RED": RED, "UNKNOWN": UNKNOWN}[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())

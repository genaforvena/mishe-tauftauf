#!/usr/bin/env python3
"""Detector: can a deliberately naive user still do the newcomer tasks from the book alone?

The ``novice`` role is a small model that knows Mishe only from ``README.md`` and ``docs/``.
Its round (``mishe novice round``, ``novice.py``) clones the live pin into a sandbox, runs the
committed task set's own steps there, and checks each step's result with the plant's own
commands, so the score is not the model's self-report. This duty reads that record:

GREEN    every task on the current task-set version passed unaided in its last ``RUNS`` rounds
         (a round that followed the task's own fix does not count: a retest may show a fix
         works, it does not show the book teaches the way).
RED      a task that passed in the recent streak now fails, or a task has failed the last
         ``RUNS`` rounds in a row. The cause names the task, the step and what it expected.
UNKNOWN  a task is still to do on this version, the set has no version, or no round is
         recorded yet. A sandbox that could not be made reads RED: the round ran nothing, so
         the score would otherwise silently stand still.

The task set is versioned by a hash of its tasks, so a reworded task starts a new baseline
instead of looking like progress. Readings older than 3 h read UNKNOWN: the duty runs every
30 min, so a missing record is silence, never a pass.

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
SIGNAL = "novice-unaided"
EVERY, TIMEOUT, MAX_AGE = 1800, 60, int(novice.MAX_AGE)


def reading(home: Path, *, now: float) -> dict:
    """The verdict, plus a sandbox that could not be made as its own cause."""
    row = novice.latest_round(home)
    if row is not None and row.get("sandbox", {}).get("state") not in (None, "ready"):
        why = row.get("sandbox", {}).get("why") or "the sandbox could not be made"
        return {"verdict": "RED", "value": "the round ran nothing",
                "why": f"round {row.get('round')} could not make its sandbox: {why}"[:1200]}
    return novice.unaided_read(home, now=now)


def publish(home: Path, result: dict, now: float) -> None:
    from mishe_tauftauf import signal_store

    signal_store.register(home, SIGNAL, max_age=float(MAX_AGE), subscribers=(novice.ROLE,),
                          wake_on="state", now=now)
    if result["verdict"] == "UNKNOWN":
        signal_store.observe_unknown(home, SIGNAL, now=now, source="checks/novice-unaided.py",
                                     reason=result["why"])
        signal_store.refresh(home, SIGNAL, now=now)
    else:
        value = "GREEN" if result["verdict"] == "GREEN" else "RED"
        signal_store.observe(home, SIGNAL, value, now=now, source="checks/novice-unaided.py",
                             reason="" if value == "GREEN" else result["why"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", type=Path, default=None, help="site home; defaults to MISHE_SEED_HOME")
    args = parser.parse_args(argv)
    raw = args.home or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not raw:
        print("UNKNOWN novice-unaided: no site home", file=sys.stderr)
        return UNKNOWN
    home, now = Path(raw), time.time()
    result = reading(home, now=now)
    publish(home, result, now)
    print(f"{result['verdict']} {SIGNAL}: {result['why']}")
    return {"GREEN": GREEN, "RED": RED, "UNKNOWN": UNKNOWN}[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())

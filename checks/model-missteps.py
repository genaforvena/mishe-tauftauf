#!/usr/bin/env python3
"""Which models stumble on which tool, read from the last day's wake streams.

A wake can yield and still have spent many calls on small mistakes, which wake-waste never
sees and which weigh most on weaker models. For each model and tool this counts calls the
harness rejected (bad arguments) and, for tools other than the shell and eval, calls that
ran and failed: a non-zero shell exit is often an ordinary answer. A call the harness
skipped because a queued background completion arrived first (``wait``) is neither. It reads
OMP streams only, so Claude and Codex wakes are not covered, and it cannot see a wrong
conclusion.

Decide by 2027-01-15: keep if a RED here led to a fix that lowered the rate, else delete.

Usage: model-missteps.py HOME
Exit 0 GREEN, 1 RED, 2 UNKNOWN (no recent OMP tool call to read).
"""
import argparse
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf.engine_boundary import tool_call_outcomes

WINDOW_S = 86400
# (minimum calls of that tool by that model, share that is RED)
LIMITS = {"rejected": (50, 0.03), "failed": (20, 0.15)}
EXIT_IS_AN_ANSWER = ("bash", "eval")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("home", type=Path)
    home = parser.parse_args().home
    since = time.time() - WINDOW_S
    calls, bad, example = Counter(), Counter(), {}
    try:
        for stream in sorted((home / "wakes").glob("*.prompt.out.jsonl")):
            if stream.stat().st_mtime < since:
                continue
            for model, tool, outcome in tool_call_outcomes(stream):
                calls[model, tool] += 1
                if outcome in ("rejected", "failed"):
                    bad[model, tool, outcome] += 1
                    example[model, tool, outcome] = stream.name.removesuffix(".prompt.out.jsonl")
    except OSError as error:
        print(f"UNKNOWN model-missteps: cannot read wake streams: {error}")
        return 2
    if not calls:
        print("UNKNOWN model-missteps: no OMP tool call in the last 24 h of wake streams")
        return 2
    over = []
    for (model, tool, kind), count in bad.most_common():
        floor, share = LIMITS[kind]
        total = calls[model, tool]
        if kind == "failed" and tool in EXIT_IS_AN_ANSWER:
            continue
        if total >= floor and count / total >= share:
            over.append(f"{model} {tool} {kind} {count}/{total} (e.g. {example[model, tool, kind]})")
    if over:
        print("RED model-missteps (24 h): " + "; ".join(over))
        return 1
    print(f"GREEN model-missteps: {sum(calls.values())} tool calls in 24 h, no model over a limit")
    return 0


if __name__ == "__main__":
    sys.exit(main())

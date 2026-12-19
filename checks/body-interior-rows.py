#!/usr/bin/env python3
"""Detector: no interior gaps in the delivered journal of a node's queue.

An interior gap is a run of delivered rows whose host receipt is missing from
the journal - the batch was appended to the queue but never journalled. The
delivered lane therefore carries rows that no receipt sums to. This check reads
the live queue lane and the host's writes journal through
``research/body/clock_bound.py`` and exits 2 when the pairing reports any
interior rows, 0 when the lane is clean, and 3 when the queue or journal is
unreadable.

The head rows (host-written rows before the first receipt) are expected and
are not counted here; only the interior gaps are.

Exit codes: 0 GREEN, 2 RED, 3 UNKNOWN.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "research" / "body" / "clock_bound.py"
SPEC = importlib.util.spec_from_file_location("clock_bound", TOOL)
assert SPEC and SPEC.loader
clock_bound = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = clock_bound
SPEC.loader.exec_module(clock_bound)

DEFAULT_HOME = "/home/mesh-home/android-body/.mishe-tauftauf"
ANDROID_SESSION = "android-body"


def resolve_body_home(home: Path) -> tuple[Path | None, str]:
    """Return the android-body site home: this home if it holds body/queues, else its linked site."""
    if (home / "body" / "queues").is_dir():
        return home, ""
    registry_path = home / "health" / "linked-sites.json"
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
    except OSError as error:
        return None, f"cannot read linked-site registry {registry_path}: {error}"
    if (not isinstance(registry, dict) or registry.get("version") != 1
            or not isinstance(registry.get("sites"), list)):
        return None, f"invalid linked-site registry at {registry_path}"
    sites = [site for site in registry["sites"]
             if isinstance(site, dict) and site.get("session") == ANDROID_SESSION]
    if len(sites) != 1:
        return None, (f"linked-site registry at {registry_path} names "
                      f"{len(sites)} {ANDROID_SESSION} sites")
    body_home = sites[0].get("home")
    if not isinstance(body_home, str) or not Path(body_home).is_absolute():
        return None, f"invalid {ANDROID_SESSION} home in {registry_path}"
    return Path(body_home), ""


def evaluate(home: Path, node: str) -> tuple[int, str]:
    body_home, error = resolve_body_home(home)
    if body_home is None:
        return 3, f"UNKNOWN: cannot resolve android-body home: {error}"
    queues = body_home / "body" / "queues"
    rows_path = queues / f"{node}.observations.log"
    writes_path = queues / "writes.jsonl"
    try:
        with rows_path.open(encoding="utf-8", errors="replace") as rows_file:
            rows = clock_bound.parse_row_lines(rows_file)
        writes_text = writes_path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return 3, f"UNKNOWN: cannot read the delivered lane: {error}"

    receipts = [r for r in clock_bound.parse_receipts(writes_text)
                if r.node == node and r.kind == "observations"]
    pairing = clock_bound.pair_lane(rows, receipts)
    interior = pairing.interior_rows
    if interior > 0:
        return 2, (f"RED: {interior} interior rows unpaired in lane for {node} "
                   f"({pairing.head_rows} host-written head rows, expected)")
    return 0, (f"GREEN: {node} lane fully paired "
               f"({len(pairing.chunks)} receipts, {pairing.head_rows} head rows)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", default=DEFAULT_HOME,
                        help="site home with health/linked-sites.json, or the "
                             "android-body site home holding body/queues/")
    parser.add_argument("--node", default="note3")
    args = parser.parse_args(argv)
    code, line = evaluate(Path(args.home), args.node)
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

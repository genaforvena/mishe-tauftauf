#!/usr/bin/env python3
"""Detector: no interior gaps in the delivered journal of a node's queue.

An interior gap is a run of delivered rows whose host receipt is missing from
the journal - the batch was appended to the queue but never journalled. The
delivered lane therefore carries rows that no receipt sums to. This check reads
the live queue lane and the host's writes journal through
``research/body/clock_bound.py`` and exits 2 when the pairing reports any
interior rows, 0 when the lane is clean, and 3 when the queue or journal is
unreadable or the two reads contradict each other.

The host appends a batch's rows and its receipt as two separate writes, so a
reader that opens the lane and then the journal can catch the journal one
receipt ahead of its row snapshot.  That shifted tail fails the byte witness
throughout and would otherwise look like a clean pairing with zero interior
rows; GREEN therefore requires the witness to agree, and a contradictory read
is retried before the check reports UNKNOWN.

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


ATTEMPTS = 3
# A repair the byte witness proved: rows placed where the bytes say they
# belong (a lost receipt's rows left unpaired, or two concurrent POSTs whose
# journal lines landed in the opposite order to their lane rows).
RESOLVED_REPAIRS = {"realigned", "reordered"}


def read_pairing(rows_path: Path, writes_path: Path,
                 node: str) -> tuple[object | None, str]:
    try:
        with rows_path.open(encoding="utf-8", errors="replace") as rows_file:
            rows = clock_bound.parse_row_lines(rows_file)
        writes_text = writes_path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return None, f"cannot read the delivered lane: {error}"
    receipts = [r for r in clock_bound.parse_receipts(writes_text)
                if r.node == node and r.kind == "observations"]
    return clock_bound.pair_lane(rows, receipts), ""


def evaluate(home: Path, node: str) -> tuple[int, str]:
    body_home, error = resolve_body_home(home)
    if body_home is None:
        return 3, f"UNKNOWN: cannot resolve android-body home: {error}"
    queues = body_home / "body" / "queues"
    rows_path = queues / f"{node}.observations.log"
    writes_path = queues / "writes.jsonl"

    pairing = None
    for _ in range(ATTEMPTS):
        pairing, error = read_pairing(rows_path, writes_path, node)
        if pairing is None:
            return 3, f"UNKNOWN: {error}"
        unresolved = [r for r in pairing.repairs
                      if r.get("resolution") not in RESOLVED_REPAIRS]
        if not unresolved and pairing.interior_rows > 0:
            return 2, (f"RED: {pairing.interior_rows} interior rows unpaired in "
                       f"lane for {node} ({pairing.head_rows} host-written head "
                       f"rows, expected)")
        if not pairing.repairs and pairing.interior_rows == 0:
            return 0, (f"GREEN: {node} lane fully paired "
                       f"({len(pairing.chunks)} receipts, "
                       f"{pairing.head_rows} head rows)")
        # The two files did not describe one snapshot (or the witness could
        # not place a receipt): re-read before deciding anything.

    unresolved = [r for r in pairing.repairs
                  if r.get("resolution") not in RESOLVED_REPAIRS]
    return 3, (f"UNKNOWN: lane snapshot still contradicts its journal after "
               f"{ATTEMPTS} reads for {node} ({len(unresolved)} unresolved and "
               f"{len(pairing.repairs) - len(unresolved)} realigned repairs, "
               f"{pairing.interior_rows} interior rows); not GREEN")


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

#!/usr/bin/env python3
"""Detector: android-body's space.json carries the Redmi10 typed clock_bound field.

The Redmi10 has no adb clock read from this host, so its clock domain is
``unavailable`` and only a one-sided bound can be published (research/body/
clock_bound.py emits the typed field).  Two hops inside android-body's
body/runtime/watch.py rebuild the node field and drop ``clock_bound``, so
``SITE_HOME/body/space.json`` (a symlink to android-body's file) still has no
bound.  This check watches for that field arriving or regressing.

Exit codes: 0 GREEN (field present and well-formed), 2 RED (field present but
malformed), 3 UNKNOWN (file/node/field absent or unreadable).  UNKNOWN is
declared as an unknown code by the duty, so it never fails the producer unit
and keeps the last diagnostic detail beside the beat.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

NODE = "redmi10"
FIELD = "clock_bound"


def evaluate(space: Path, node: str = NODE) -> tuple[int, str]:
    try:
        data = json.loads(space.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return 3, f"UNKNOWN: space.json unreadable: {error}"
    nodes = data.get("nodes") if isinstance(data, dict) else None
    entry = next((n for n in nodes or [] if isinstance(n, dict) and n.get("node") == node), None)
    if entry is None:
        return 3, f"UNKNOWN: no {node} node in space.json"
    clock = entry.get("clock_domain")
    if not isinstance(clock, dict):
        return 3, f"UNKNOWN: no {node} clock_domain"
    bound = clock.get(FIELD)
    if not isinstance(bound, dict):
        return 3, f"UNKNOWN: {FIELD} absent: the snapshot hop still drops it"
    if bound.get("version") != 1 or not isinstance(bound.get("published"), bool):
        return 2, f"RED: {FIELD} malformed: {json.dumps(bound)[:200]}"
    return 0, f"GREEN: {FIELD} carried: {json.dumps(bound)[:200]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, help="site home containing body/space.json")
    parser.add_argument("--node", default=NODE)
    args = parser.parse_args(argv)
    code, line = evaluate(Path(args.home) / "body" / "space.json", args.node)
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

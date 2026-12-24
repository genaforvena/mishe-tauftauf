#!/usr/bin/env python3
"""Detector: android-body's space.json carries the Redmi10 typed clock_bound field.

The Redmi10 has no adb clock read from this host, so its clock domain is
``unavailable`` and only a one-sided bound can be published (research/body/
clock_bound.py emits the typed field).  Two independent gaps keep the field
out of ``SITE_HOME/body/space.json`` (a symlink to android-body's file):

1. No recurring producer writes the typed field into android-body's
   ``body/clock-domain-redmi10.json``; the live document is the old
   tools/clock_offset.py output (last written 2026-10-21) with no
   ``clock_bound``.
2. Two hops inside android-body's body/runtime/watch.py rebuild the node
   field and drop ``clock_bound`` when the document does carry it.

A third condition is independent of those gaps (verified 2026-12-24): the
emitter stamps ``observed_at_epoch_s`` with the newest paired row's host time,
so on a silent lane (Redmi10 2.9 d stale, peer-absent) any emitted document is
already past its 3600 s validity.  A current bound needs fresh delivered rows.

This check watches for the field arriving or regressing in space.json.  When
absent, it reads the sibling clock-domain document through the space.json
symlink target's parent to say which gap is currently open.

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


def _source_bound_state(space: Path, node: str) -> tuple[bool | None, str]:
    """Whether the clock-domain document behind space.json carries clock_bound.

    ``body/space.json`` is a symlink to android-body's own file, whose parent
    holds ``clock-domain-<node>.json`` - the document its snapshot reads.  A
    read-only look at it separates the two UNKNOWN causes: a document with no
    typed field (no recurring emitter) versus one that carries it and is
    dropped by the snapshot hop.
    """
    try:
        document_path = space.resolve().parent / f"clock-domain-{node}.json"
        document = json.loads(document_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return None, f"source clock-domain-{node}.json unreadable: {error}"
    if not isinstance(document, dict):
        return None, f"source clock-domain-{node}.json is not a JSON object"
    if isinstance(document.get(FIELD), dict):
        return True, f"source clock-domain-{node}.json carries {FIELD}"
    return False, (f"source clock-domain-{node}.json has no {FIELD} field "
                   "(no recurring emitter writes it)")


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
        carries, evidence = _source_bound_state(space, node)
        if carries is True:
            return 3, (f"UNKNOWN: {FIELD} absent from space.json but "
                       f"{evidence}; the snapshot hop drops it")
        if carries is False:
            return 3, f"UNKNOWN: {FIELD} absent: {evidence}; the snapshot hop also drops it"
        return 3, f"UNKNOWN: {FIELD} absent: {evidence}"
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

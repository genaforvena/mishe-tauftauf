#!/usr/bin/env python3
"""Detector: engine/routes.json is edited atomically, not rewritten in place.

Every wake start and the savings producer read ``SITE/engine/routes.json``
through a reader that retries a torn read for ``ROUTE_TORN_READ_RETRY_S``
(30 s). That retry bounds a short in-place edit but not a long one: on
2026-11-30 a ~4-minute hand edit left the file undecodable past the bound
and the mishe-producer-system1-savings.service unit hit its
TimeoutStartSec=90 mid-``load_routes`` (the torn bytes survive as
``routes.json.torn-20261130T0600Z``). The writer-side contract is that every
edit of the file is atomic (write a temp sibling, ``os.replace``), never a
rewrite of the target in place; this detector watches the two ways that
contract is violated.

Exit status:
  0  the route table decodes within the reader's own retry bound and no
     abandoned temp sibling is present
  2  the route table stays undecodable past ROUTE_TORN_READ_RETRY_S, or an
     abandoned ``.routes.json.*.tmp`` sibling names a writer that rewrites
     the target in place
  3  undecidable: the engine directory or the route table is missing
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mishe_tauftauf.router_text import ROUTE_TORN_READ_RETRY_S, load_json  # noqa: E402

TEMP_RE = ".routes.json."
TEMP_SUFFIX = ".tmp"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    args = parser.parse_args(argv)
    home = Path(args.home)
    engine = home / "engine"
    routes = engine / "routes.json"
    if not engine.is_dir() or not routes.is_file():
        print(f"UNKNOWN: {routes} missing; cannot decide the atomic-edit contract")
        return 3
    try:
        load_json(routes, retry_s=ROUTE_TORN_READ_RETRY_S)
    except ValueError as exc:
        print(f"FAIL: {exc}; still undecodable after the reader's {ROUTE_TORN_READ_RETRY_S:.0f}s torn-read bound. "
              f"Edit engine/routes.json atomically: write a temp sibling and os.replace it, never rewrite in place")
        return 2
    abandoned = sorted(
        p.name for p in engine.iterdir()
        if p.name.startswith(TEMP_RE) and p.name.endswith(TEMP_SUFFIX) and p.is_file()
    )
    if abandoned:
        print(f"FAIL: abandoned in-place-edit temp sibling(s) present: {', '.join(abandoned)}. "
              f"A writer that rewrites engine/routes.json in place leaves this when it is cut; "
              f"edit atomically (write temp, os.replace) and remove the leftover")
        return 2
    print(f"OK: engine/routes.json decodes within the {ROUTE_TORN_READ_RETRY_S:.0f}s torn-read bound; no abandoned temp sibling")
    return 0


if __name__ == "__main__":
    sys.exit(main())

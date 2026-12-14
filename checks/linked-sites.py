#!/usr/bin/env python3
"""Detector: every linked peer site reciprocates this site in its registry.

A cross-plant DM (``wall dm --source <site>/<role>``) is accepted only when
``<site>`` appears in the *target* site's ``health/linked-sites.json``
(``mishe_tauftauf.cli._require_linked_site``). On 2026-12-14 a DM from this
plant to the finest-tunes trainer was silently lost: it errored at the
target CLI and never reached the target tape, because finest-tunes had no
registry entry for this site. A mind on the sending side sees only a failed
command, if it looks.

This detector closes the loop from the side that can observe it: for each
peer named in this site's own ``health/linked-sites.json``, the peer's
registry must contain an entry whose ``home`` resolves to this site's home.
A missing or non-reciprocal peer is RED and names the peer home and the
registry path to seed. A peer home that cannot be read at all is also RED
with that distinction: the registry may be fine, the peer path is wrong.

Exit status:
  0  every peer reciprocates (or this site links no peers)
  2  a peer does not reciprocate, or its registry cannot be read
  3  this site's own registry is missing or invalid (UNKNOWN, never GREEN)

Usage: linked-sites.py --home SITE_HOME
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3


def _load_registry(home: Path) -> tuple[list[dict] | None, str]:
    """Return (sites, "") or (None, reason) for an unreadable/invalid registry."""
    path = home / "health" / "linked-sites.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"no registry at {path}"
    except (OSError, ValueError) as exc:
        return None, f"unreadable registry {path}: {exc}"
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("sites"), list):
        return None, f"invalid registry shape at {path} (want version 1 with a sites list)"
    sites = [s for s in raw["sites"] if isinstance(s, dict) and isinstance(s.get("home"), str)]
    if len(sites) != len(raw["sites"]):
        return None, f"registry at {path} has site entries without a home path"
    return sites, ""


def _same_home(a: str, b: Path) -> bool:
    try:
        return Path(a).resolve() == b.resolve()
    except (OSError, RuntimeError):
        return False


def check(home: Path) -> tuple[int, str]:
    own, reason = _load_registry(home)
    if own is None:
        return UNKNOWN, f"UNKNOWN linked-sites: {reason}; cannot judge reciprocity"
    gaps: list[str] = []
    for peer in own:
        peer_home = Path(peer["home"])
        peer_sites, peer_reason = _load_registry(peer_home)
        if peer_sites is None:
            gaps.append(f"{peer_home}: {peer_reason}")
        elif not any(_same_home(s["home"], home) for s in peer_sites):
            gaps.append(
                f"{peer_home}: registry {peer_home / 'health' / 'linked-sites.json'} "
                f"has no entry for {home.resolve()}"
            )
    if gaps:
        return RED, "RED linked-sites not reciprocal: " + "; ".join(gaps)
    return GREEN, f"GREEN linked-sites: {len(own)} peer(s) reciprocate {home.resolve()}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, help="this site's home directory")
    args = parser.parse_args(argv)
    code, message = check(Path(args.home))
    print(message)
    return code


if __name__ == "__main__":
    sys.exit(main())

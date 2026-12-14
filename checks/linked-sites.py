#!/usr/bin/env python3
"""Detector: a linked peer and this site both name each other in their registries.

A cross-plant DM (``wall dm --source <site>/<role>``) is accepted only when
``<site>`` appears in the *target* site's ``health/linked-sites.json``
(``mishe_tauftauf.cli._require_linked_site``). On 2026-12-14 a DM from this
plant to the finest-tunes trainer was silently lost: it errored at the
target CLI and never reached the target tape, because finest-tunes had no
registry entry for this site. A mind on the sending side sees only a failed
command, if it looks.

Reciprocity is checked in both directions, because a DM can travel either way:
for each peer named in this site's own ``health/linked-sites.json``, the peer's
registry must name this site's home back (else our outbound DMs to it are
refused); and for each peer that names this site in *its* registry, this site
must name that peer (else the peer's inbound DMs to us are refused at our CLI).
Only peers in the same host directory (the site's grandparent) are scanned for
the inbound half, so an unrelated site elsewhere on disk is never judged.
A missing or non-reciprocal entry is RED and names the site home and the
registry path to seed. A peer home that cannot be read at all is also RED
with that distinction: the registry may be fine, the peer path is wrong.

Exit status:
  0  every peer reciprocates in both directions (or this site links no peers)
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


def _registry_path(home: Path) -> Path:
    return home / "health" / "linked-sites.json"


def _neighbours(home: Path) -> list[Path]:
    """Other site homes beside this one on the same host, identified by their own pin."""
    try:
        site = home.resolve()
        host = site.parent.parent            # <host>/<plant>/<SITE_DIR> -> <host>
        return sorted(p / site.name for p in host.iterdir()
                      if p.is_dir() and p != site.parent
                      and (p / site.name / "runtime" / "current").is_symlink())
    except OSError:
        return []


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
                f"{peer_home}: registry {_registry_path(peer_home)} "
                f"has no entry for {home.resolve()} (our DMs to it are refused)"
            )
    for neighbour in _neighbours(home):
        peer_sites, _ = _load_registry(neighbour)
        if peer_sites is None or not any(_same_home(s["home"], home) for s in peer_sites):
            continue                         # it does not name us; nothing arrives from it
        if not any(_same_home(s["home"], neighbour) for s in own):
            gaps.append(
                f"{neighbour}: names {home.resolve()} in {_registry_path(neighbour)} but "
                f"this registry {_registry_path(home)} has no entry for it (its DMs to us are refused)"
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

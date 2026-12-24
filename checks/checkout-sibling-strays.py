#!/usr/bin/env python3
"""Detector: a near-miss sibling of the checkout lets a mistyped path succeed.

Observed 2026-12-24 21:35Z (senses wake 1798145993964669300, a 2100 s hard cap with
10.5 MB of output and no yield): the model ran 241 ``cd /home/mesh-home/mishe-tauptauf``
commands (missing the first ``f``). That directory existed: at 06:06Z a genome wall write
had used the same typo and created ``/home/mesh-home/mishe-tauptauf/.mishe-tauptauf/``.
Because ``cd`` succeeded, ``git status`` said "not a git repository" and the model
concluded the filesystem was flaky instead of checking its path, burning the wake.

``checks/repo-root-strays.py`` and ``sense.site.ghost-homes`` scan the checkout root, so
a typo tree *beside* the checkout is outside both. This check reads the checkout's parent
for a non-hidden sibling directory whose name is within two edits of the checkout
directory's name -- ``mishe-tauptauf``, ``mishe-tuftauf``, ``mishe-tauftauft`` -- and names
any ``.mishe-*`` entry it holds as detail. A sibling the owner deliberately named
(``<checkout>-example``) is beyond two edits, so it does not fire. The rule reads only the
immediate parent and does not walk sibling trees; a directory holding a copied site home
under an unrelated name is out of scope here (the plant has several scratch copies) and
would be a different, ambiguous signal. Hits are printed one per line; the observer runner
routes the changed problem set to the health resolver.

Exit status:
  0  no suspicious sibling of the checkout
  2  one or more suspicious siblings (names printed)
  3  the parent or a sibling directory cannot be listed

Revert: remove this file and its INVENTORY row in
``checks-runner/observer-checks.py``.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

SITE_HOME_PREFIX = ".mishe-"
MAX_EDITS = 2


def _distance_at_most(a: str, b: str, limit: int) -> int | None:
    """Levenshtein distance of ``a`` and ``b`` when <= ``limit``, else None."""
    if abs(len(a) - len(b)) > limit:
        return None
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            row_min = min(row_min, cur[j])
        if row_min > limit:
            return None
        prev = cur
    dist = prev[-1]
    return dist if dist <= limit else None


def _site_home_literals(path: Path, cap: int = 5) -> list[str]:
    """Immediate ``.mishe-*`` children of a sibling directory (capped, detail only)."""
    names: list[str] = []
    try:
        with os.scandir(path) as scan:
            for item in scan:
                if item.name.startswith(SITE_HOME_PREFIX):
                    names.append(item.name)
                    if len(names) >= cap:
                        break
    except OSError:
        return []
    return sorted(names)


def siblings(repo: Path) -> tuple[int, list[str]]:
    """``(exit code, verdict lines)`` for the checkout's sibling directories."""
    repo = repo.resolve()
    parent = repo.parent
    try:
        names = sorted(entry.name for entry in parent.iterdir())
    except OSError as exc:
        return 3, [f"checkout parent unreadable: {exc}"]
    hits: list[str] = []
    for name in names:
        if name == repo.name or name.startswith("."):
            continue
        path = parent / name
        if not path.is_dir():
            continue
        dist = _distance_at_most(name, repo.name, MAX_EDITS)
        if dist is not None and dist > 0:
            literals = _site_home_literals(path)
            extra = f" holding {', '.join(literals)}" if literals else ""
            hits.append(f"sibling directory {name} is a typo of {repo.name} "
                        f"(edit distance {dist}){extra}")
    if hits:
        return 2, hits
    return 0, [f"no suspicious sibling among {len(names)} checkout-parent entries"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--home", type=Path, help="site home; unused, accepted for the runner")
    args = parser.parse_args(argv)
    code, lines = siblings(args.repo)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

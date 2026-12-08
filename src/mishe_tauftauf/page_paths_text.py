"""Decode the repository paths a documentation page names.

A release supplies its reviewer only the bytes of the files it changes. A page
that documents a rule implemented elsewhere therefore arrives without the code
it describes, and the documented rules cannot be traced to code: measured on the
docs releases 19fb7646 and c87cd884, where ``docs/network-view.md`` describes
``checks/network-care.py``'s RED/UNKNOWN arms and the reviewer answered
"unknown" for want of that file (see ``docs/protocol-boundaries.md``).

This adapter owns that one textual interpretation. It reads only the Markdown
page directory it names and returns the repo-relative path tokens a page spells;
whether a token exists, and whether it joins a review, is the caller's decision.
Prose that merely resembles a path stays a token like any other — the caller
resolves it against the release tree and drops what does not exist.

A page also names code by dotted module: ``mishe_tauftauf.wall_patch`` is
``src/mishe_tauftauf/wall_patch.py``. Measured 2026-12-08 on the 140 owed
reviews: of 66 dotted tokens a page spelled, 50 named a module file under
``src/`` and the path-token rule could not see any of them, so the reviewer was
asked to judge prose about code it was never given.
"""
from __future__ import annotations

import re

SUFFIX = ".md"
"""The only page suffix this adapter reads."""

REFERENCE = re.compile(r"[\w][\w./-]*\.(?:py|md|json|sh|rs|toml)")
"""A repo-relative path token: a word character, then a run of name characters,
ending in a suffix a repository file carries. Leading ``./`` cannot match, so a
token is already relative and needs no trimming."""


def is_page(name: str) -> bool:
    """Whether ``name`` is a page this adapter reads."""
    return name.endswith(SUFFIX)


def referenced_paths(text: str) -> list[str]:
    """The repo-relative path tokens ``text`` spells, in first-appearance order."""
    return REFERENCE.findall(text)


MODULE = re.compile(r"\bmishe_tauftauf(?:\.[A-Za-z_]\w*)+")
"""A dotted name of this package: ``mishe_tauftauf`` then one or more parts."""


def referenced_modules(text: str) -> list[tuple[str, ...]]:
    """One candidate group per dotted module name ``text`` spells, in first-appearance order.

    Each group lists ``src/`` paths longest name first (the module file, then
    its package ``__init__``, then the parent module, and so on), because a page
    writes a function as ``mishe_tauftauf.wall_patch.review``: the reviewer
    wants ``wall_patch.py``, not a nonexistent ``wall_patch/review.py``. The
    caller keeps the first candidate that exists, so existence stays its
    decision and this adapter stays pure text.
    """
    groups, seen = [], set()
    for name in MODULE.findall(text):
        if name in seen:
            continue
        seen.add(name)
        parts = name.split(".")
        candidates = []
        for end in range(len(parts), 1, -1):
            stem = "src/" + "/".join(parts[:end])
            candidates += [stem + ".py", stem + "/__init__.py"]
        groups.append(tuple(candidates))
    return groups

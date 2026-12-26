"""Read-only detector for sibling plants whose pinned release would collide with ours.

The 2026-11-20 03:54Z collision was a source-level fork error before it was a
unit-level drift: nginx2root's pinned release had its own generated marker but
its promotion still hardcoded ``prefix="mishe"``, so it rewrote 179 of our units
with foreign bytes. ``units.doctor`` then saw the effect within minutes; this
module reads the sibling's pinned source so the cause is visible before its next
promotion. No sibling state is written and no foreign code is imported: only
module-level string assignments and string constants are decoded with ``ast``.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

SITE_DIR = ".mishe-tauftauf"


def _tree(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError, ValueError):
        return None


def _assignment(tree: ast.Module, name: str) -> str | None:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    return None


def _promotion_prefix(tree: ast.Module) -> str | None:
    """The ``prefix=`` literal of the Namespace activation uses, or None if undecidable."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "Namespace":
            for keyword in node.keywords:
                if keyword.arg == "prefix" and isinstance(keyword.value, ast.Constant):
                    if isinstance(keyword.value.value, str):
                        return keyword.value.value
    return None


def _start_prefixes(tree: ast.Module, *, unit: bool, timer: bool) -> set[str]:
    """Unit/timer prefixes a release asks systemd to start, from the values it builds them from.

    Only names the code constructs are read: an f-string template (``f"{prefix}-wake@…"``) or
    the element of a command list that spells the unit. A bare constant such as the legacy
    ``TIMER_UNIT = "mishe-next-due"`` names nothing by itself -- tgft's pin had that constant
    while its scheduler already armed ``tgft-next-due-…``, and scanning every string made the
    detector report a start that never happened (doctor, 2026-12-12).
    """
    found = set()
    for node in ast.walk(tree):
        if unit:
            if isinstance(node, ast.JoinedStr):
                text = "".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{}"
                               for v in node.values)
                # A unit template continues with a placeholder or a unit-name character. A shell
                # ``case`` glob such as ``mishe-wake@*)`` in an embedded guard script is not a
                # systemd start (doctor 2026-12-26: the wake systemctl shim triggered this).
                match = re.search(r"([A-Za-z0-9_-]+)-wake@(?:\{\}|[A-Za-z0-9_.-]+)", text)
                if match:
                    found.add(match.group(1))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = re.fullmatch(r"([A-Za-z0-9_-]+)-wake@[A-Za-z0-9_.@{}-]+", node.value)
                if match:
                    found.add(match.group(1))
        if timer and isinstance(node, ast.JoinedStr):
            text = "".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{}"
                           for v in node.values)
            match = re.search(r"([A-Za-z0-9_-]+)-next-due", text)
            if match:
                found.add(match.group(1))
    return found


def _siblings(home: Path, only: str | None = None) -> list[tuple[str, Path]]:
    """Other plants beside this site home, identified by their own pointer.

    ``only`` keeps one sibling by name, so a caller that already knows which plant it
    is writing into (the fleet view mirrors a fixed list) judges just that plant
    instead of every neighbour.
    """
    try:
        site = home.resolve()
        root = site.parent.parent          # <plant>/<SITE_DIR> -> <host>/<plant> -> <host>
        return sorted((p.name, p) for p in root.iterdir()
                      if p.is_dir() and p != site.parent and (only is None or p.name == only)
                      and (p / SITE_DIR / "runtime" / "current").is_symlink())
    except OSError:
        return []


def release_problems(home: Path, *, our_prefix: str, our_marker: str,
                     only: str | None = None) -> list[str]:
    """Every sibling release whose source would write or start our units.

    Returns [] when a sibling cannot be read or does not carry this runtime's
    source layout: an unknown fork is not claimed to be safe. Only the two
    collision-causing facts are judged — the unit prefix used at promotion and
    the names passed to systemd on start. A sibling's duty manifest is its own
    plant policy (fork change 2) and is deliberately out of scope here.
    ``only`` judges one named sibling, for a caller that mirrors a fixed list.
    """
    problems = []
    for name, root in _siblings(home, only):
        try:
            release = (root / SITE_DIR / "runtime" / "current").resolve()
        except OSError:
            continue
        pkg = release / "src" / "mishe_tauftauf"
        promotion = _tree(pkg / "release_promotion.py")
        units = _tree(pkg / "units.py")
        wake = _tree(pkg / "wake.py")
        arm = _tree(pkg / "arm.py")
        if promotion is None or units is None:
            continue                      # not our runtime's layout; no claim
        prefix = _promotion_prefix(promotion)
        marker = _assignment(units, "MARKER")
        if prefix == our_prefix:
            owner = (marker or "an unknown marker").split("-generated:", 1)[0].strip("# ")
            problems.append(f"{name}: pinned release promotes {prefix}-named units ({owner}); "
                            "its next promotion will rewrite our units")
        started = set()
        if wake is not None:
            started |= _start_prefixes(wake, unit=True, timer=False)
        if arm is not None:
            started |= _start_prefixes(arm, unit=False, timer=True)
        foreign = sorted(p for p in started if p == our_prefix)
        if foreign:
            problems.append(f"{name}: pinned release starts our {' and '.join(f'{p}-*' for p in foreign)} units; "
                            "restore its own plant prefix")
    return problems

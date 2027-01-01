#!/usr/bin/env python3
"""Detector: a reader page must not name a repository file the shipped tree does not contain.

``checks/shipped-book-links.py`` covers a Markdown *link* that leaves the tree,
and ``checks/shipped-book-paths.py`` covers a *directive* ("read ``docs/x.md``")
whose file the repository excludes.  Neither covers the third shape: a page
that names a repository path in plain backticks -- ``checks/work_balance.py``,
``tools/gate.sh`` -- where the file was renamed, deleted, or never existed.  A
newcomer reads that as a real file, looks for it, and does not find it.

The 2026-01-01 measurement (Docs wake 0798792588752929802, commit 68cff76c8 tree):
40 backticked repository-top paths in the committed book did not resolve at HEAD.
Most sit in the rust plan pages, some in ``docs/speaker-bridge-requirements.md``
and ``docs/operating.md``.  Several are deliberately *planned* paths; the
disposition of each is recorded on the Docs wall, not decided here.

The check reads committed bytes (``git archive HEAD``) so an untracked file in
a working tree can never satisfy a reference.  Only spans whose first segment
is a top-level directory of the tracked tree, or a top-level tracked file, are
read; site-relative runtime names (``engine/budget.json``, ``SITE/health/...``)
are not repository paths and are not reported.  Placeholder shapes are skipped:
an uppercase template segment (``NAME``, ``ROLE``), ``<...>``, ``*``, ``{...}``.
Fenced code blocks are skipped: they show commands and output, not references.

Exit status:
  0  every repository-path span in the committed book resolves at HEAD
  2  at least one span names a repository path the tree lacks (each is listed)
  3  the question cannot be decided: no repository, no git, or unreadable tree
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

GIT = "/usr/bin/git"

SPAN = re.compile(r"`([A-Za-z0-9_.][A-Za-z0-9_./-]*\.[A-Za-z0-9]+)`")
FENCE = re.compile(r"```.*?```", re.DOTALL)
TEMPLATE_SEGMENT = re.compile(r"[A-Z]{2,}")
# A span counts as a file only with a known file extension: ``household_intent.classify``
# is a function, not a path.
FILE_EXTENSIONS = {"py", "sh", "md", "json", "jsonl", "rs", "toml", "yml", "yaml", "txt",
                   "swift", "go", "service", "cfg", "ini", "html", "js", "ts", "lock",
                   "csv", "timer", "socket", "conf"}
# Lines that say the path is retired, or that name another repository, are
# describing that path, not promising it in this tree.
RETIRED_OR_OTHER_REPO = re.compile(r"\bretired\b|\bremoved\b|\bdeleted\b|\bgbt\b|\bgoluboytooth\b", re.IGNORECASE)


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run([GIT, "-C", str(repo), *args], check=True,
                          capture_output=True).stdout


def committed_paths(repo: Path) -> set[str]:
    listing = _git(repo, "ls-tree", "-r", "-z", "--name-only", "HEAD")
    return {p for p in listing.decode("utf-8").split("\0") if p}


def reader_pages(tracked: set[str]) -> list[str]:
    return sorted(p for p in tracked
                  if p == "README.md" or (p.startswith("docs/") and p.endswith(".md")))


def _blank_keeping_lines(match: re.Match) -> str:
    """Remove a fenced block but keep its newlines, so line numbers stay true."""
    return "\n" * match.group(0).count("\n")


def is_template(ref: str) -> bool:
    if any(mark in ref for mark in ("<", ">", "*", "{", "}")):
        return True
    return any(TEMPLATE_SEGMENT.fullmatch(segment.split(".")[0])
               for segment in ref.split("/"))


def missing_references(pages: dict[str, str], tracked: set[str]) -> list[dict]:
    """Every repository-path span in ``pages`` that the tracked tree does not contain."""
    top_dirs = {p.split("/")[0] for p in tracked if "/" in p}
    top_files = {p for p in tracked if "/" not in p}
    found: list[dict] = []
    for page, text in sorted(pages.items()):
        prose = FENCE.sub(_blank_keeping_lines, text)
        for match in SPAN.finditer(prose):
            ref = match.group(1)
            if ref.rsplit(".", 1)[-1] not in FILE_EXTENSIONS:
                continue
            line_start = prose.rfind("\n", 0, match.start()) + 1
            line_end = prose.find("\n", match.end())
            line_text = prose[line_start:line_end if line_end >= 0 else None]
            if RETIRED_OR_OTHER_REPO.search(line_text):
                continue
            if "/" in ref:
                if ref.split("/")[0] not in top_dirs:
                    continue
            elif ref not in top_files:
                continue
            if is_template(ref) or ref in tracked:
                continue
            line = prose.count("\n", 0, match.start()) + 1
            found.append({"path": page, "line": line, "name": ref})
    return found


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", type=Path, required=True,
                        help="site home (kept for the observer-checks runner contract)")
    parser.add_argument("--repo", type=Path, required=True,
                        help="reviewed repository; the committed bytes of HEAD are read")
    args = parser.parse_args(argv)
    try:
        tracked = committed_paths(args.repo)
        if not tracked:
            raise ValueError("HEAD has no tracked files")
        pages: dict[str, str] = {}
        for page in reader_pages(tracked):
            pages[page] = _git(args.repo, "show", f"HEAD:{page}").decode("utf-8")
        if not pages:
            raise ValueError("HEAD has no reader pages")
    except (OSError, subprocess.CalledProcessError, UnicodeError, ValueError) as exc:
        print(f"UNKNOWN — shipped-book stale-path check unavailable: {exc}")
        return 3
    found = missing_references(pages, tracked)
    print(f"book pages={len(pages)}")
    for item in found:
        print(f"  MISSING PATH  {item['path']}:{item['line']} -> {item['name']}")
    if not found:
        print("OK every repository path the reader book names exists at HEAD")
        return 0
    print(f"FAIL {len(found)} repository path(s) named in the book are absent at HEAD; "
          "a reader looking for them finds nothing")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

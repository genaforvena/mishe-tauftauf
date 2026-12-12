#!/usr/bin/env python3
"""Detector: a shipped prose line that a reader view cuts must be wrapped.

The reader's top pane shows a wall through ``plant_view._wall_block``: each
line is ``cut`` to ``LINE = 150`` characters and the tail is dropped, with only
a "long lines shortened" note standing in for it.  The same applies to a page
read in that pane.  A paragraph written as one very long line is therefore
partly invisible to the reader even though the file is complete on disk, and
nothing in CI notices: the link resolves, the path exists, the command is
named, and the page's claims are true of the bytes -- just not of the bytes the
reader sees.

Measured on this plant (Docs wake 2026-12-09): 257 prose lines across 16
tracked pages exceeded the reader's 150 characters, so a reader lost their
tails while this check -- then measuring 768 UTF-8 bytes -- said OK.

What counts as a finding:

* a line over the cap (``CAP_CHARS``) in a tracked Markdown file of the
  reader corpus (``README.md`` and ``docs/**/*.md``), outside fenced code and
  not a table row.

Why those exclusions:

* Fenced code is reproduced verbatim -- a command or a log line cannot be
  rewrapped without changing what it means.
* A Markdown table row is one record: wrapping it breaks the table, so the
  table's own width is a rendering question, not a prose-formatting one.

Scope and limits:

* The corpus is the **committed** tree (``git ls-files``), so an untracked
  local page is not a reader's problem here.
* A line is measured in characters, the unit ``plant_view.cut`` counts; the
  pane is about 170 columns wide, so 150 leaves room for a prefix.
* The check does not judge prose quality or sentence length; a long line that
  the reader view happens to fit (a wider pane) is still a finding, because the
  cap is the reader's documented default, not the widest terminal.

Exit status:
  0  no shipped prose line exceeds the reader cap
  2  at least one shipped prose line is cut by the reader view
  3  the question cannot be decided: no git, or no Markdown files found
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

GIT = "/usr/bin/git"
CAP_CHARS = 150  # plant_view.LINE: the reader drops a line's tail beyond this

# A link's target is not prose the reader reads: the rendered text is the label,
# and a badge or a long URL cannot be wrapped without breaking the link.  The
# width is therefore measured on the line with each target replaced by "".
LINK_TARGET = re.compile(r"\]\([^)]*\)")

CORPUS = ("README.md", "docs")


def _tracked_markdown(repo: Path) -> list[str]:
    listing = subprocess.run([GIT, "-C", str(repo), "ls-files", "--", *CORPUS],
                             capture_output=True, text=True)
    if listing.returncode:
        raise ValueError(listing.stderr.strip() or "git ls-files failed")
    files = [name for name in listing.stdout.splitlines() if name.endswith(".md")]
    if not files:
        raise ValueError(f"no Markdown files tracked under {', '.join(CORPUS)}")
    return sorted(files)


def _pages(repo: Path, staged: bool) -> list[tuple[str, str]]:
    """``(name, text)`` for each reader-corpus page, from the index or the working tree.

    ``staged`` reads what ``git commit`` is about to record (``git ls-files --stage``
    and ``git cat-file``), so a pre-commit gate judges the commit and not the tree:
    a long line already wrapped but not yet re-added is still refused, and a
    peer's unstaged edit is not.
    """
    if not staged:
        out = []
        for name in _tracked_markdown(repo):
            try:
                out.append((name, (repo / name).read_text(encoding="utf-8")))
            except (OSError, UnicodeError) as exc:
                raise ValueError(f"cannot read {name}: {exc}") from exc
        return out
    listing = subprocess.run([GIT, "-C", str(repo), "ls-files", "--stage", "-z", "--", *CORPUS],
                             capture_output=True, text=True)
    if listing.returncode:
        raise ValueError(listing.stderr.strip() or "git ls-files --stage failed")
    out = []
    for entry in listing.stdout.split("\0"):
        if not entry:
            continue
        meta, name = entry.split("\t", 1)
        mode, blob, _stage = meta.split()
        if not name.endswith(".md") or mode == "160000":  # a submodule is no page
            continue
        if blob.strip("0"):  # an all-zero id is a not-yet-populated entry
            shown = subprocess.run([GIT, "-C", str(repo), "cat-file", "blob", blob],
                                   capture_output=True)
            if shown.returncode:
                raise ValueError(f"cannot read staged {name}: "
                                 f"{shown.stderr.decode('utf-8', 'replace').strip()}")
            try:
                out.append((name, shown.stdout.decode("utf-8")))
            except UnicodeError as exc:
                raise ValueError(f"cannot read staged {name}: {exc}") from exc
        elif (repo / name).exists():  # intent-to-add: the content is the working file
            try:
                out.append((name, (repo / name).read_text(encoding="utf-8")))
            except (OSError, UnicodeError) as exc:
                raise ValueError(f"cannot read {name}: {exc}") from exc
    if not out:
        raise ValueError(f"no Markdown files staged under {', '.join(CORPUS)}")
    return sorted(out)


def audit(repo: Path, staged: bool = False) -> dict:
    """Find prose lines over the cap in the committed (or staged) reader corpus."""
    findings: list[dict] = []
    pages = _pages(repo, staged)
    for name, text in pages:
        in_fence = False
        for number, line in enumerate(text.splitlines(), 1):
            stripped = line.lstrip()
            if stripped.startswith(("```", "~~~")):
                in_fence = not in_fence
                continue
            if in_fence or stripped.startswith("|"):
                continue
            width = len(LINK_TARGET.sub("]()", line))
            if width > CAP_CHARS:
                findings.append({"file": name, "line": number, "chars": width})
    return {"markdown_files": len(pages), "cap": CAP_CHARS, "findings": findings}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", type=Path, required=True,
                        help="site home (kept for the observer-checks runner contract)")
    parser.add_argument("--repo", type=Path, default=None,
                        help="reviewed repository; its tracked pages are read")
    parser.add_argument("--staged", action="store_true",
                        help="read the git index (what a commit records), not the working tree")
    args = parser.parse_args(argv)
    repo = (args.repo or Path(".")).resolve()

    try:
        result = audit(repo, staged=args.staged)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"UNKNOWN -- shipped-book line cap unavailable: {exc}")
        return 3
    print(f"repo={repo} markdown files={result['markdown_files']} cap={result['cap']} characters")
    for item in result["findings"]:
        print(f"  CUT LINE  {item['file']}:{item['line']} ({item['chars']} characters)")
    if not result["findings"]:
        print("OK every shipped prose line fits the reader view")
        return 0
    print("FAIL the reader view drops the tail of these prose lines; "
          "wrap them at about 100 columns (fenced code and table rows are exempt)")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

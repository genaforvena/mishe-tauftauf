#!/usr/bin/env python3
"""Reject reader passages that name a duty `duties.json` does not register.

The reader book names duties in two shapes: ``duty `NAME` `` and
`` `NAME` duty ``. A renamed or never-existed duty reads like a real check to a
newcomer and sends them to a `duties.json` entry that is not there (the
2026-12-10 `pub-article-duplication` passage did exactly that; the registered
name is `devto-article-duplication`).

Only those two explicit shapes are read, because a bare backticked word near
"duties.json" is often a file, field or producer unit, not a duty. Placeholder
names with a ``<...>`` part (``egress-<client>``) and per-owner templates
(``initiatives-ROLE``, instantiated once per role) are template text, not stale
claims, and are skipped. A name listed under ``retired`` also counts as
registered: the book may explain what replaced it.

The corpus is the committed pages, read through ``git archive`` like
``tools/check_docs_command_names.py``, so a page the clone never receives is
not the reader's problem. Run from the checkout root:
``python3 tools/check_docs_duty_names.py``; it exits 1 with each stale span.
"""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DUTIES = ROOT / "duties.json"
SHAPE = re.compile(r"duty\s+`([^`\n]+)`|`([^`\n]+)`\s+duty")
TEMPLATE_NAME = re.compile(r"^initiatives-[A-Z]+$")


def registered(duties_file: Path) -> set[str]:
    data = json.loads(duties_file.read_text(encoding="utf-8"))
    names = {duty["name"] for duty in data["duties"]}
    for entry in data.get("retired") or []:
        if isinstance(entry, dict):
            # duties.json records a retirement by the units it removed (``units``),
            # and sometimes only by a ``name``; both mean a book may explain it.
            if entry.get("name"):
                names.add(entry["name"])
            names.update(entry.get("units") or [])
        elif isinstance(entry, str):
            names.add(entry)
    return names


def reader_corpus(root: Path) -> dict[str, str]:
    """Committed README.md and docs/*.md, as a clone of the repository receives them."""
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "-r", "-z", "--name-only", "HEAD"],
        check=True, capture_output=True,
    ).stdout.decode("utf-8")
    wanted = [
        path for path in listing.split("\0")
        if path and (path == "README.md" or (path.startswith("docs/") and path.endswith(".md")))
    ]
    if not wanted:
        return {}
    archive = subprocess.run(
        ["git", "-C", str(root), "archive", "--format=tar", "HEAD", *wanted],
        check=True, capture_output=True,
    ).stdout
    corpus: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            if not member.isfile():
                continue
            handle = tar.extractfile(member)
            if handle is not None:
                corpus[member.name] = handle.read().decode("utf-8", "surrogateescape")
    return corpus


def stale_names(corpus: dict[str, str], known: set[str]) -> list[dict]:
    findings = []
    for page in sorted(corpus):
        for number, line in enumerate(corpus[page].splitlines(), 1):
            for match in SHAPE.finditer(line):
                name = match.group(1) or match.group(2)
                if name in known or TEMPLATE_NAME.match(name) or "<" in name:
                    continue
                findings.append({"path": page, "line": number, "name": name})
    return findings


def main() -> int:
    findings = stale_names(reader_corpus(ROOT), registered(DUTIES))
    for finding in findings:
        print(f"{finding['path']}:{finding['line']}: no duty `{finding['name']}` in duties.json")
    print(f"docs duty names: {len(findings)} stale")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())

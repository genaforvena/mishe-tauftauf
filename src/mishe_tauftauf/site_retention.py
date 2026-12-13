"""Retention of one class of plant-local output files.

A class is a directory of generated output (for example the moving-pin delivery
outputs under an operator plan, or past gate outputs).  A file in the class is a
*candidate* only when all of these hold:

* it is a regular file, not a symlink, and not a script (``.sh``/``.py``) that a
  unit may execute;
* its mtime is at least ``min_age_s`` seconds old;
* its basename does not appear anywhere in the evidence corpus (the text of the
  evidence files a record or a signal detail uses: patches, release records,
  signals and signal details).  The test is set membership over basenames
  extracted from the corpus, so it errs toward keeping a file.

``plan_class`` only plans and deletes nothing.  ``apply_plan`` is the removal
step: it archives every candidate, verifies each archived member's size against
the source, and only then unlinks.  A file that fails verification is kept, so a
partial archive never loses bytes.  ``summary``/``apply_plan``'s return give the
before/after counts a duty reports.

The decoded text this module needs (corpus text, filenames) is read at the
``retention_text`` boundary; here only decoded values are used.
"""
from __future__ import annotations

import os
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Iterable

from .retention_text import basenames, is_id_protected, is_protected_name, prefixed_ids


def _walk_sorted(root: Path) -> Iterator[Path]:
    """Yield every entry under ``root`` depth-first, entries name-sorted per directory.

    Streams instead of ``sorted(root.rglob("*"))``: a class can hold ~10^6
    entries, and materialising it as Path objects costs >1 GiB RSS before
    classification even starts.  Per-directory name order keeps the walk
    deterministic without holding the whole tree.  Symlinked directories are
    not followed (``rglob`` did not follow them either).
    """
    stack: list[DirEntry] = []
    try:
        with os.scandir(root) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return
    for entry in reversed(entries):
        stack.append(entry)
    while stack:
        entry = stack.pop()
        yield Path(entry.path)
        try:
            if entry.is_dir(follow_symlinks=False):
                with os.scandir(entry.path) as it:
                    children = sorted(it, key=lambda e: e.name)
            else:
                continue
        except OSError:
            continue
        for child in reversed(children):
            stack.append(child)


DirEntry = os.DirEntry


@dataclass
class Plan:
    """Classification of one class directory.

    The lists hold paths only when ``plan_class`` was asked to collect them
    (the ``--apply`` path needs candidate paths to archive).  Counts and
    candidate bytes are always accumulated during the streamed walk, so a
    read-only plan retains no per-file objects.
    """

    candidates: list[Path] = field(default_factory=list)
    kept_referenced: list[Path] = field(default_factory=list)
    kept_young: list[Path] = field(default_factory=list)
    kept_protected: list[Path] = field(default_factory=list)
    n_candidates: int = 0
    candidate_bytes_total: int = 0
    n_referenced: int = 0
    n_young: int = 0
    n_protected: int = 0

    def summary(self) -> dict[str, int]:
        return {
            "candidates": self.n_candidates or len(self.candidates),
            "candidate_bytes": self.candidate_bytes_total or sum(_size(p) for p in self.candidates),
            "kept_referenced": self.n_referenced or len(self.kept_referenced),
            "kept_young": self.n_young or len(self.kept_young),
            "kept_protected": self.n_protected or len(self.kept_protected),
        }


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def corpus_basenames(corpus_dirs: Iterable[Path], suffixes: tuple[str, ...]) -> set[str]:
    """Extract all cited basenames from corpus files, streaming to cap memory.

    Each corpus file is read once, its text scanned for basename-like tokens
    (filenames with known suffixes), and those tokens are added to the result
    set.  The function never holds more than one file's text in memory at a
    time, and the final set is bounded by the number of unique basenames.
    """
    basename_set: set[str] = set()
    for root in corpus_dirs:
        if not root.is_dir():
            continue
        for path in _walk_sorted(root):
            if not path.is_file() or path.is_symlink():
                continue
            if path.suffix not in suffixes:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            basename_set.update(basenames(text))
    return basename_set


def cited_ids(corpus_dirs: Iterable[Path], suffixes: tuple[str, ...], prefix: str) -> set[str]:
    """Return the cited record ids that start with ``prefix`` (e.g. ``wake-``).

    Bare ids (a signal cites ``wake-rust-plan-1796859820783645600``, not a file
    name) never match a basename, so a class holding per-id files needs this
    second protection.  Tokens are maximal runs of name characters; trailing dots
    are stripped so a sentence-final period does not change the id.
    """
    found: set[str] = set()
    for root in corpus_dirs:
        if not root.is_dir():
            continue
        for path in _walk_sorted(root):
            if not path.is_file() or path.is_symlink() or path.suffix not in suffixes:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            found.update(prefixed_ids(text, prefix))
    return found


def extract_basenames(text: str) -> set[str]:
    """Extract cited basenames from a pre-joined corpus text (tests)."""
    return set(basenames(text))


def corpus_text(corpus_dirs: Iterable[Path], suffixes: tuple[str, ...]) -> str:
    """Join the text of every corpus file whose suffix is listed.

    Unreadable files are skipped; a skipped file can only make the corpus
    smaller, so the rule would then keep less, never more.

    .. deprecated:: Use ``corpus_basenames`` for memory-efficient streaming.
       This function is kept for backward compatibility with tests.
    """
    chunks: list[str] = []
    for root in corpus_dirs:
        if not root.is_dir():
            continue
        for path in _walk_sorted(root):
            if not path.is_file() or path.is_symlink():
                continue
            if path.suffix not in suffixes:
                continue
            try:
                chunks.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return "\n".join(chunks)


def plan_class(
    class_dir: Path,
    corpus: str | set[str],
    *,
    now: float,
    min_age_s: float,
    cited: set[str] | None = None,
    collect: bool = True,
) -> Plan:
    """Return the retention plan for one class directory (no side effects).

    ``corpus`` may be either a set of basenames (from ``corpus_basenames``) or
    a pre-joined corpus text string (deprecated, for backward compatibility).
    If a string is given, basenames are extracted from it on the fly.

    The walk streams (see ``_walk_sorted``); with ``collect=False`` only the
    counts and candidate byte total are kept, so a read-only plan over ~10^6
    files retains no per-file objects.  ``apply_plan`` needs the candidate
    paths, so it calls with ``collect=True`` (the default).
    """
    if isinstance(corpus, str):
        corpus_set = extract_basenames(corpus)
    else:
        corpus_set = corpus

    result = Plan()
    if not class_dir.is_dir():
        return result
    for path in _walk_sorted(class_dir):
        if path.is_symlink() or not path.is_file():
            continue
        if is_protected_name(path.name) or (cited and is_id_protected(path.name, cited)):
            result.n_protected += 1
            if collect:
                result.kept_protected.append(path)
            continue
        try:
            st = path.stat()
        except OSError:
            result.n_young += 1
            if collect:
                result.kept_young.append(path)
            continue
        if now - st.st_mtime < min_age_s:
            result.n_young += 1
            if collect:
                result.kept_young.append(path)
            continue
        if path.name in corpus_set:
            result.n_referenced += 1
            if collect:
                result.kept_referenced.append(path)
            continue
        result.n_candidates += 1
        result.candidate_bytes_total += st.st_size
        if collect:
            result.candidates.append(path)
    return result


def apply_plan(plan: Plan, class_dir: Path, archive_path: Path) -> dict[str, int]:
    """Archive the plan's candidates, verify sizes, then remove them.

    Every candidate is written to ``archive_path`` (a ``.tar.gz``), stored under
    its path relative to ``class_dir``.  Each member's size is then compared
    with the source file: a file is unlinked only when the archived member size
    equals the source size.  A file that fails is left in place and counted in
    ``kept_unverified``.  An empty candidate list writes no archive.
    """
    result = {
        "candidates": len(plan.candidates),
        "candidate_bytes": sum(_size(p) for p in plan.candidates),
        "archived": 0,
        "removed": 0,
        "removed_bytes": 0,
        "kept_unverified": 0,
        "archive_bytes": 0,
    }
    if not plan.candidates:
        return result

    planned_sizes = {path: _size(path) for path in plan.candidates}
    with tarfile.open(archive_path, "w:gz") as tar:
        for path in plan.candidates:
            tar.add(path, arcname=path.relative_to(class_dir).as_posix())
    result["archived"] = len(plan.candidates)
    result["archive_bytes"] = _size(archive_path)

    with tarfile.open(archive_path) as tar:
        archived_sizes = {member.name: member.size for member in tar.getmembers() if member.isfile()}

    for path in plan.candidates:
        rel = path.relative_to(class_dir).as_posix()
        if archived_sizes.get(rel) != planned_sizes[path]:
            result["kept_unverified"] += 1
            continue
        try:
            path.unlink()
        except OSError:
            result["kept_unverified"] += 1
            continue
        result["removed"] += 1
        result["removed_bytes"] += planned_sizes[path]
    return result

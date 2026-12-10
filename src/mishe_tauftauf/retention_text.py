"""Decode the plant-local text the retention rule reads (named boundary).

The retention rule decides whether a generated output file is still cited by the
evidence corpus.  Two things it reads are *text*: the corpus files (patches,
release records, signal details) from which it extracts cited basenames, and a
candidate's own filename, which it checks for an executable suffix.  Both live
here so ``site_retention`` acts only on decoded values (``tools/check_parsing.py``).

The basename pattern errs toward a large set: any token that looks like a
filename with one of the known output suffixes is treated as a citation, so an
ambiguous corpus keeps a file rather than deleting it.
"""
from __future__ import annotations

PROTECTED_SUFFIXES = (".sh", ".py")
"""Scripts are live code: never retention candidates, whatever their age."""

_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
_OUTPUT_SUFFIXES = (".json", ".detail", ".out", ".log", ".sh", ".py", ".txt", ".superseded", ".jsonl")


def basenames(text: str) -> list[str]:
    """Return the basename-like tokens in one corpus text.

    A linear scan over maximal runs of name characters: each run is tried against
    the output suffixes.  A regex ``[name chars]+\\.(suffix)`` backtracks over every
    split of a long run and is quadratic (32k chars took 1.6 s), which never
    finishes on a real corpus.
    """
    found: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        if text[start] not in _NAME_CHARS:
            start += 1
            continue
        end = start + 1
        while end < n and text[end] in _NAME_CHARS:
            end += 1
        run = text[start:end]
        for suffix in _OUTPUT_SUFFIXES:
            cut = len(run) - len(suffix)
            if cut > 0 and run.endswith(suffix):
                found.append(run[:cut] + suffix)
                break
        start = end
    return found


def is_protected_name(name: str) -> bool:
    """True for a name a unit may execute; such a file is never a candidate."""
    return name.endswith(PROTECTED_SUFFIXES)


def prefixed_ids(text: str, prefix: str) -> list[str]:
    """Return the cited record ids in ``text`` that start with ``prefix``.

    Tokens are maximal runs of name characters; trailing dots are stripped so a
    sentence-final period does not change the id.
    """
    tokens: list[str] = []
    start = None
    for i, ch in enumerate(text + " "):
        if ch.isalnum() or ch in "_.-":
            if start is None:
                start = i
        elif start is not None:
            tokens.append(text[start:i].rstrip("."))
            start = None
    return [t for t in tokens if t and t.startswith(prefix)]


def is_id_protected(name: str, cited: set[str]) -> bool:
    """True when ``name`` is ``<cited id>`` or ``<cited id>.<anything>``."""
    for c in cited:
        if name == c or name.startswith(c + "."):
            return True
    return False

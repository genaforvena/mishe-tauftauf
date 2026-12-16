"""Committed-bytes reader for a base ref: the approved adapter for git tree text.

A wall patch whose working tree already equals HEAD needs the bytes a file had
at a base ref as its "before". Reading that means parsing ``git ls-tree`` output
(mode, object kind) and turning a blob into the patch record's encoded form.
That parsing lives here as a boundary, and ``wall_patch`` acts on the plain
record it returns.
"""
from __future__ import annotations

import base64
import subprocess


def committed_snapshot(root, base, name):
    """Return ``{"bytes": base64, "mode": int}`` for ``name`` at ``base``, or None if absent.

    Raises ``ValueError`` for an unreadable ref, a non-file path, or an unsafe ref name.
    """
    if base.startswith("-"):
        raise ValueError(f"invalid base ref: {base}")
    listing = subprocess.run(["git", "-C", str(root), "ls-tree", base, "--", name],
                             capture_output=True, text=True)
    if listing.returncode:
        raise ValueError(f"base ref not readable: {base}")
    if not listing.stdout.strip():
        return None
    mode, kind, _ = listing.stdout.split(None, 2)
    if kind != "blob":
        raise ValueError(f"base path is not a file: {name}")
    data = subprocess.run(["git", "-C", str(root), "show", f"{base}:{name}"],
                          capture_output=True, check=True).stdout
    return {"bytes": base64.b64encode(data).decode(), "mode": int(mode, 8) & 0o777}


_TRAILER_PREFIXES = ("Mishe-Wake:", "Mishe-Role:", "Co-Authored-By:")


def commit_intent_text(raw):
    """A git ``log --format`` body with its attribution trailer block dropped.

    A reviewer judging a release needs the author's own statement of what changed
    and why; the trailers are provenance, not intent. Parsing git text lives here
    as a boundary, and ``release_promotion`` acts on the plain string returned.
    """
    keep = [line for line in raw.splitlines() if not line.startswith(_TRAILER_PREFIXES)]
    return "\n".join(keep).strip()


def first_line(text):
    """The first non-empty line of command output, stripped, or "".

    ``git rev-parse HEAD`` answers one sha plus a newline; callers compare it to
    a pin, so the trailing newline must not make an equal sha unequal. Parsing
    git text lives here as a boundary, and ``fleet_budget`` acts on the sha.
    """
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def unix_times(text):
    """The integer Unix timestamps in ``git log --format=%ct`` output, ascending.

    Non-numeric and empty lines are dropped rather than raising: a partial read
    yields the times it did show, and a caller with none treats the read as
    unreadable. Parsing git text lives here as a boundary, and ``fleet_budget``
    acts on the list returned.
    """
    return sorted(int(token) for token in (text or "").split() if token.isdigit())

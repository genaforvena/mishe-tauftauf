"""Boundary for the runtime's small JSON state files (signals, intentions, cursors).

The only place these files are decoded or encoded. Callers get decoded values;
a file that is absent is None, a file that is present but not JSON raises
ValueError so callers keep the evidence instead of treating it as empty.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
from pathlib import Path


@contextlib.contextmanager
def exclusive_lock(path: Path):
    """Serialize a read-modify-write cycle on ``path`` across processes.

    Flocks a sibling ``.<name>.lock`` file, so two minds sweeping the same
    ledger cannot each load a copy, edit one row and overwrite the other's
    change (or erase an append that landed in between). The lock is released
    when the block exits.
    """
    lock = path.with_name("." + path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def read_json(path: Path):
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeError as exc:
        raise ValueError(f"{path.name} is not text: {exc}") from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{path.name} is not valid JSON: {exc}") from exc


def read_json_lines(path: Path) -> list:
    """Decoded rows of an append-only JSONL file; absent is empty.

    A torn or non-JSON line is skipped so it cannot hide the rows after it.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows

def read_json_lines_named(path: Path, names) -> list:
    """Decoded rows of an append-only JSONL file whose decoded ``name`` is in ``names``.

    Only lines carrying a quoted ``"name": "<wanted>"`` are decoded; the
    decoded ``name`` still decides, so a decoy (that text inside another
    field, or a longer name sharing a prefix) is rejected after parsing.
    Yield settlement answers a handful of known dispositions from the
    12 MB edges log before it writes its receipt; decoding every row made
    that pass the settle's dominant cost under plant-cpu-throttle, and a
    wake lost at engine exit leaves no receipt at all.
    """
    wanted = {name for name in names if isinstance(name, str)}
    if not wanted:
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    import re
    pattern = re.compile(r'"name": "(?:' + "|".join(re.escape(name) for name in sorted(wanted)) + r')"')
    rows = []
    for match in pattern.finditer(text):
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.start())
        line = text[start:] if end == -1 else text[start:end]
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("name") in wanted:
            rows.append(row)
    return rows


def write_json(path: Path, payload, *, fsync: bool = True) -> None:
    """Replace ``path`` atomically; a crash leaves the old or the new file.

    ``fsync=False`` skips the file and directory sync for state a later pass rewrites or
    reads tolerantly (the wake start ledger): each sync can block for the whole
    root-filesystem stall, and a caller inside a shared lock pays that stall for every peer
    (2026-12-10 15:44-15:46Z: 21.6 s fsync stalls and 54 processes timing out on the ledger
    lock in three minutes). The rename stays atomic.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False)
    try:
        with handle:
            json.dump(payload, handle, sort_keys=True)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def write_text_atomic(path: Path, text: str, *, fsync: bool = True) -> None:
    """Atomic text replacement; an identical rewrite changes nothing.

    ``fsync=False`` skips the file and directory sync for derived state a later pass
    rewrites from source, keeping a root-filesystem stall out of a caller's lock; the
    rename stays atomic. The rationale is ``write_json``'s.
    """
    data = text.encode("utf-8")
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        os.replace(temporary, path)
        if fsync:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def detail_brief(path: Path, limit: int) -> str:
    """A signal's detail file as one bounded, whitespace-collapsed line.

    A producer's non-GREEN run writes the check's own cause to this file; the cause is carried in
    the signal so a subscriber woken by the edge reads why without opening the detail. Empty when
    the file is absent, unreadable or blank. No interpretation of the text.
    """
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return " ".join(text.split())[:limit]


def read_detail_lines(path: Path, limit: int) -> list[str]:
    """The raw lines of a signal's detail file, bounded to its last ``limit`` characters.

    Empty when the file is absent, unreadable or blank. A cut tail is marked so a reader sees it was shortened.
    """
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return []
    if not text:
        return []
    if len(text) > limit:
        text = "...(truncated)\n" + text[-limit:]
    return text.splitlines()

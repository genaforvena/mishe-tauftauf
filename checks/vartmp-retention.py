#!/usr/bin/env python3
"""Bounded retention for /var/tmp, the containment guard's probe filesystem.

Every unit's TMPDIR points at /var/tmp (early_floor.point_temp_at_spare_drive) and
nothing removes the temp files those units create. A directory with 12 k entries
forces each create to scan a multi-MB inode, so create-dominant stalls of 9-10 s
recur while the guard's own 5 s io probe times out on the same metadata wait and
trips mishe-plants.slice. This check prunes stale entries under a per-run batch
and deadline so one run's IO stays small beside the guard's io_pressure gate.

Protected prefixes (live runtime state of other services) are never removed:
systemd-private-*, bssh-*, omp-shell-*. Entries another user owns in a sticky
directory (such as root-owned leftovers in /var/tmp) cannot be unlinked and are
counted and skipped, never retried or counted against the cap.

Exit status:
  0  bounded retention applied and no candidate remains
  2  at least one candidate remains (batch or deadline reached, or a removal failed)
  3  /var/tmp is unreadable
"""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

# A protected entry is never removed even when it is old: its owner is another
# live service, not a unit's disposable temp file.
PROTECTED_PREFIXES = ("systemd-private-", "bssh-", "omp-shell-")

DEFAULT_DIR = "/var/tmp"
TTL_S = 7 * 86400.0
"""Entries older than this are stale and eligible for removal."""
MAX_ENTRIES = 2000
"""Beyond this many entries the directory is pruned oldest-first regardless of age."""
BATCH = 2000
"""Removals per run. Measured 2,000 file removals take 0.03 s at idle IO priority;
the deadline, not this cents-level cap, bounds a run with large directory trees."""
DEADLINE_S = 20.0
"""Seconds one run may spend before starting another removal.

DEADLINE_S + RM_TIMEOUT_S = 50 s stays below the 60 s duty timeout in
``duties.json``: the producer runner kills the check at that timeout, so a
removal started just under the deadline can still time out and the check must
still write its partial-removal FAIL line before the runner kills it.
"""
RM_TIMEOUT_S = 30.0
"""Timeout for one directory-tree removal, sized for the largest /var/tmp trees."""


def _is_protected(name: str) -> bool:
    return any(name.startswith(prefix) for prefix in PROTECTED_PREFIXES)


def _can_unlink(entry_st: os.stat_result, dir_st: os.stat_result, euid: int) -> bool:
    """Whether ``euid`` may unlink an entry with ``entry_st`` from the directory.

    /var/tmp is a root-owned sticky directory: another user's entry (such as a
    root-owned leftover) cannot be removed by a non-root caller. Treating such
    entries as candidates would retry them every run and, because they sort at the
    oldest end, consume the candidate budget ahead of removable excess.
    """
    if euid == 0 or entry_st.st_uid == euid:
        return True
    if not (dir_st.st_mode & stat.S_ISVTX):
        return True
    return dir_st.st_uid == euid


def _list_entries(directory: Path) -> tuple[list[tuple[float, Path]], int] | None:
    """(mtime, path) for every non-protected removable entry, newest first, plus
    the count of non-protected entries this uid cannot unlink.

    Returns None when the directory is missing or unreadable; an empty list when it
    is readable but holds no removable entries.
    """
    try:
        dir_st = directory.stat()
        names = os.listdir(directory)
    except OSError:
        return None
    euid = os.geteuid()
    found: list[tuple[float, Path]] = []
    unremovable = 0
    for name in names:
        if _is_protected(name):
            continue
        path = directory / name
        try:
            st = path.lstat()
        except OSError:
            continue
        if not _can_unlink(st, dir_st, euid):
            unremovable += 1
            continue
        found.append((st.st_mtime, path))
    found.sort(key=lambda item: item[0], reverse=True)
    return found, unremovable


def _remove(path: Path) -> bool:
    """Remove a file or directory tree at idle IO priority; True on success."""
    try:
        if path.is_dir() and not path.is_symlink():
            started = time.monotonic()
            # Directory trees can contain read-only directories (Go module caches
            # and other build caches chmod their trees 0500/0400). rm -rf cannot
            # unlink entries from a directory it cannot write, so make the tree
            # user-writable first. Both steps share RM_TIMEOUT_S so one removal
            # stays bounded.
            subprocess.run(
                ["nice", "-n", "19", "ionice", "-c", "3", "chmod", "-R", "u+w", str(path)],
                capture_output=True,
                text=True,
                timeout=RM_TIMEOUT_S,
            )
            remaining = RM_TIMEOUT_S - (time.monotonic() - started)
            if remaining <= 0:
                return False
            done = subprocess.run(
                ["nice", "-n", "19", "ionice", "-c", "3", "rm", "-rf", str(path)],
                capture_output=True,
                text=True,
                timeout=remaining,
            )
            # A non-zero rm exit leaves entries behind: report it as not removed,
            # never count a failed removal as pruned.
            return done.returncode == 0
        else:
            path.unlink()
        return True
    except FileNotFoundError:
        # Already gone (a concurrent remover finished it): the entry is removed.
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def prune(
    directory: Path = Path(DEFAULT_DIR),
    *,
    now: float | None = None,
    batch: int = BATCH,
    deadline_s: float = DEADLINE_S,
    ttl_s: float = TTL_S,
    max_entries: int = MAX_ENTRIES,
    remove=None,
) -> tuple[int, list[str]]:
    """Boundedly prune stale entries from ``directory``.

    Returns (code, lines) with the same exit-code contract as main().
    Entries are removed oldest first, capped at ``batch`` removals and
    ``deadline_s`` seconds per run. Returns code 2 whenever any candidate is not
    removed (the cap or deadline stopped the run, or a removal failed), never 0
    while stale or over-cap entries remain.
    """
    now = time.time() if now is None else now
    lines: list[str] = []
    listed = _list_entries(directory)
    if listed is None:
        return 3, [f"{directory}: unreadable"]
    entries, unremovable = listed
    suffix = f"; skipped {unremovable} not removable" if unremovable else ""
    if not entries:
        if unremovable:
            return 0, [f"{directory}: 0 removable entries{suffix}"]
        return 0, [f"{directory}: 0 entries, nothing stale"]

    cutoff = now - ttl_s
    stale = [p for at, p in entries if at < cutoff]
    over_cap = len(entries) > max_entries
    # Remove every stale entry plus, when over the cap, the oldest excess entries
    # beyond max_entries. Stale entries and the oldest excess are both prefixes of
    # the oldest-first order, so their union is that prefix of length
    # max(stale count, excess) -- never more removals than reaching the cap needs.
    excess = max(0, len(entries) - max_entries)
    target = max(len(stale), excess)
    # Oldest first: entries is newest-first, so reverse.
    ordered = [p for _, p in reversed(entries)][:target]

    removed = 0
    started = time.monotonic()
    do_remove = remove if remove is not None else _remove
    for path in ordered:
        if removed >= batch or time.monotonic() - started > deadline_s:
            break
        if do_remove(path):
            removed += 1
    remaining = len(_list_entries(directory)[0])

    if over_cap:
        lines.append(
            f"{directory}: {len(entries)} entries > {max_entries}, "
            f"pruned {removed}, {remaining} remain{suffix}"
        )
    elif stale:
        lines.append(
            f"{directory}: pruned {removed} stale entr"
            f"ies older than {ttl_s / 86400:.0f}d, {remaining} remain{suffix}"
        )
    else:
        lines.append(f"{directory}: {len(entries)} entries, nothing stale{suffix}")

    # Any candidate not removed (batch/deadline hit, or removal failed) is work
    # remaining: never report OK while stale or over-cap entries are still there.
    if len(ordered) - removed > 0:
        return 2, lines
    return 0, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", default=DEFAULT_DIR)
    parser.add_argument("--batch", type=int, default=BATCH)
    parser.add_argument("--deadline", type=float, default=DEADLINE_S)
    parser.add_argument("--ttl", type=float, default=TTL_S)
    parser.add_argument("--max-entries", type=int, default=MAX_ENTRIES)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    directory = Path(args.dir)

    if not directory.is_dir():
        print(f"UNKNOWN: {directory} is not readable")
        return 3

    def guarded(path: Path) -> bool:
        if args.dry_run:
            print(f"dry-run: would remove {path}")
            return True
        return _remove(path)

    code, lines = prune(
        directory,
        now=time.time(),
        batch=args.batch,
        deadline_s=args.deadline,
        ttl_s=args.ttl,
        max_entries=args.max_entries,
        remove=guarded,
    )
    print({0: "OK", 2: "FAIL", 3: "UNKNOWN"}[code] + ": " + "; ".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

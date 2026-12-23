"""Disk budget: observe the disks Mishe needs and keep what Mishe owns bounded.

Mishe needs two things from disk: free space on the root filesystem (the host guard trips
below 10 GiB and re-arms only at 12 GiB, so a plant that lets free space fall that far is
stopped by the host, 2026-11-24 16:14Z) and free space where its own probe and scratch
files live (``/var/tmp``). It also owns bytes: the checkout with the site home, of which
``releases/`` grows by one git worktree per delivered commit.

``read`` reports facts and limits; ``prune_releases`` is the one deterministic reclaim for
unreferenced release worktrees beyond the newest ``RELEASES_KEEP``. Every run reclaims that
set; the 2 GiB byte ceiling is an alarm, not the trigger, because the detector reads drift
at keep=8 long before the tree reaches it (2026-11-29). Every other owner is only observed.
The budget is a detector with teeth for releases and an alarm for the rest: nothing else is
deleted.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time

from pathlib import Path

from . import release_records
from .claude_error_text import is_oversize_review_error
from .state_files import read_json, write_json

GIB = 2 ** 30

ROOT_FREE_FLOOR = 30 * GIB
"""Alarm well above the guard's 10 GiB trip so a resolver has hours, not minutes."""

SCRATCH_FREE_FLOOR = 10 * GIB
OWNED_LIMIT = 64 * GIB
"""Ceiling for the checkout plus site home (51 GiB on 2026-11-24)."""

RELEASES_LIMIT = 2 * GIB
RELEASES_KEEP = 8
"""Unreferenced release worktrees kept beyond the live set; every name is a commit on main."""

PRUNE_BATCH = 40
"""Removals per run, so one run's IO stays small beside the guard's io_pressure gate."""

PRUNE_DEADLINE = 300
"""Seconds one run may spend trying removals; the duty timeout is 600 s."""

SCAN_TTL = 1800
"""A size scan walks millions of files; it is cached this long and run at idle IO priority."""

SCAN_TIMEOUT = 280


def _tree_bytes(path: Path, timeout: int = SCAN_TIMEOUT) -> int:
    """Allocated bytes of one tree on one filesystem (st_blocks, never following links).

    Raises ``OSError`` past the deadline or when the root is unreadable, so the caller reads UNKNOWN.
    Unreadable entries below the root are skipped, as ``du`` does; they cannot be owned bytes.
    """
    deadline = time.monotonic() + timeout
    root_dev = os.lstat(path).st_dev
    total = 0
    stack = [str(path)]
    while stack:
        if time.monotonic() > deadline:
            raise OSError(f"size scan of {path} passed {timeout}s")
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_dev != root_dev:
                        continue
                    total += st.st_blocks * 512
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
        except OSError:
            continue
    return total


def _scan(home: Path, now: float) -> dict:
    """Owned sizes, from the cache file when it is fresh."""
    cache = home / "samples" / "disk-budget.json"
    try:
        cached = read_json(cache)
    except ValueError:
        cached = None  # a corrupt cache is rescanned, never trusted
    if isinstance(cached, dict) and isinstance(cached.get("at"), (int, float)) and 0 <= now - cached["at"] < SCAN_TTL:
        return cached
    repo = home.parent
    fresh = {"at": now, "owned": _tree_bytes(repo), "releases": _tree_bytes(home / "releases")
             if (home / "releases").is_dir() else 0}
    write_json(cache, fresh)
    return fresh


def _same_filesystem(a: str, b: str) -> bool:
    """True when both paths live on one filesystem, so their free-space readings are one pool.

    /var/tmp and /mnt/mishe-scratch are both nvme1n1p1 here (2026-12-23: 8 GiB free read
    twice), and an unreadable path is reported as separate rather than guessed.
    """
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def read(home, *, now: float, scratch: str = "/var/tmp") -> tuple[str, str]:
    """(GREEN|RED, reason). Raises when a reading cannot be taken, so the signal reads UNKNOWN."""
    home = Path(home)
    root_free = shutil.disk_usage("/").free
    scratch_free = shutil.disk_usage(scratch).free
    sizes = _scan(home, now)
    problems = []
    if root_free < ROOT_FREE_FLOOR:
        problems.append(f"root free {root_free / GIB:.0f} GiB < {ROOT_FREE_FLOOR // GIB} GiB "
                        f"(host guard trips at 10, re-arms at 12)")
    if scratch_free < SCRATCH_FREE_FLOOR:
        problems.append(f"{scratch} free {scratch_free / GIB:.0f} GiB < {SCRATCH_FREE_FLOOR // GIB} GiB")
    if sizes["owned"] > OWNED_LIMIT:
        problems.append(f"owned {sizes['owned'] / GIB:.0f} GiB > {OWNED_LIMIT // GIB} GiB")
    if sizes["releases"] > RELEASES_LIMIT:
        spare, dirty = spare_releases(home)
        parts = []
        if dirty:
            oldest = min(dirty, key=lambda p: p.stat().st_mtime)
            age_d = max(0, int((now - oldest.stat().st_mtime) // 86400))
            parts.append(f"{len(dirty)} dirty spare release(s) beyond keep={RELEASES_KEEP}; "
                         f"oldest {oldest.name[:8]} dirty {age_d}d — disposition: land or discard its patch in analysis/health/dirty-spares-*, then prune")
        held = held_release_names(home)
        if held:
            parts.append(f"{len(held)} release(s) held for an asynchronous review (a scheduled retry rung, not a missing patch) — disposition: the review's own resolver settles or exhausts it; a spent ladder frees the tree")
        if not parts:
            parts.append(f"pruned beyond keep={RELEASES_KEEP}")
        problems.append(f"releases {sizes['releases'] / GIB:.1f} GiB > "
                        f"{RELEASES_LIMIT // GIB} GiB ({'; '.join(parts)})")
    detail = (f"root_free={root_free // GIB}GiB scratch_free={scratch_free // GIB}GiB "
              f"owned={sizes['owned'] // GIB}GiB releases={sizes['releases'] // GIB}GiB"
              + (f" ({scratch} shares the root filesystem: the two free readings are one pool)"
                 if _same_filesystem(scratch, "/") else ""))
    return ("RED", "; ".join(problems) + " | " + detail) if problems else ("GREEN", detail)

def spare_releases(home) -> tuple[list[Path], list[Path]]:
    """(unreferenced beyond keep, dirty subset) — the prune candidates and why they refuse.

    Mirrors prune_releases' protected set so read() can name a dirty block instead of
    claiming the tree was pruned beyond keep when every spare refuses removal.
    """
    from . import release_retention
    home = Path(home)
    protect = set()
    try:
        protect.add(Path(os.path.realpath(home / "runtime" / "current")).name)
    except OSError:
        pass
    try:
        registry = read_json(home / "health" / "linked-sites.json")
    except (OSError, ValueError):
        return [], []
    if not isinstance(registry, dict) or registry.get("version") != 1 or not isinstance(registry.get("sites"), list):
        return [], []
    rows = [site for site in registry["sites"] if isinstance(site, dict)]
    protect |= _pending_review_release_names(home)
    candidates = release_retention.reclaimable_releases(home, protect=protect, registry_rows=rows)
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    spare = list(reversed(candidates[RELEASES_KEEP:]))
    dirty = []
    for path in spare:
        try:
            out = subprocess.run(["git", "-C", str(path), "status", "--porcelain"],
                                 capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        if out:
            dirty.append(path)
    return spare, dirty

def held_release_names(home) -> set[str]:
    """Release directories kept live only for an asynchronous review.

    ``spare_releases`` protects these too, so a tree over the ceiling can have no dirty spare
    and still refuse every prune. Naming the hold separately keeps the RED reason pointing at
    the review that owns it: a retry rung scheduled days out is a wait, not a missing patch.
    An unreadable review ledger returns an empty set, as the prune protects nothing partially.
    """
    home = Path(home)
    try:
        protect = _pending_review_release_names(home)
    except (OSError, ValueError, TypeError):
        return set()
    return {name for name in protect if (home / "releases" / name).is_dir()}


def prune_releases(home, *, keep: int = RELEASES_KEEP, batch: int = PRUNE_BATCH, remove=None) -> list[str]:
    """Remove unreferenced release worktrees beyond the newest ``keep``; return the names removed.

    A reference is a live process environment, an installed unit, the site pin, the target of
    ``runtime/current`` (the moving pin), or a source tree for an unfinished review. Review
    workers read that exact tree after delivery, so it remains live until review settles.
    ``git worktree remove`` without --force is the final authority and refuses a dirty or
    unregistered tree. Reversible exactly with ``git worktree add --detach releases/<sha> <sha>``.
    """
    from . import release_retention
    home = Path(home)
    protect = set()
    try:
        protect.add(Path(os.path.realpath(home / "runtime" / "current")).name)
    except OSError:
        pass
    # Linked-site registry rows name the releases those sites pin (sha, observed_sha, home).
    # Without them a release a linked site still uses is invisible here, so an unreadable
    # registry reclaims nothing rather than a partial protected set.
    try:
        registry = read_json(home / "health" / "linked-sites.json")
    except (OSError, ValueError):
        return []
    if not isinstance(registry, dict) or registry.get("version") != 1 or not isinstance(registry.get("sites"), list):
        return []
    rows = [site for site in registry["sites"] if isinstance(site, dict)]
    review_names = _pending_review_release_names(home)
    protect |= review_names
    candidates = release_retention.reclaimable_releases(home, protect=protect, registry_rows=rows)
    if not candidates or (home / "runtime" / "current").exists() is False:
        # No readable moving pin means the protected set is incomplete: reclaim nothing.
        return []
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    # Oldest first. A refusal (a dirty worktree) is skipped, not retried: it used to fill the
    # oldest-40 slice every run, so the reclaim stalled at about 29 per batch. Stop after
    # ``batch`` removals or PRUNE_DEADLINE seconds, whichever comes first.
    spare = list(reversed(candidates[keep:]))
    removed = []
    started = time.monotonic()
    for path in spare:
        if len(removed) >= batch or time.monotonic() - started > PRUNE_DEADLINE:
            break
        if remove is not None:
            ok = remove(path)
        else:
            ok = subprocess.run(["nice", "-n", "19", "ionice", "-c", "3", "git", "-C", str(home.parent),
                                 "worktree", "remove", str(path)],
                                capture_output=True, text=True, timeout=120).returncode == 0
        if ok:
            removed.append(path.name)
    return removed


def _pending_review_release_names(home: Path) -> set[str]:
    """Return release directories still needed by asynchronous reviews.

    A source commit remains in Git after worktree pruning, but the review worker
    reads its exact source tree from the directory in this record. Keep a
    reviewable delivered/reverted tree live until review settles — except one
    whose retry ladder is spent (``review_retry_state == "exhausted"``): no unit
    is armed or will be, so the tree can never be read again and holding it only
    strands the reclaim (15 delivered releases sat exhausted with pruned trees,
    2026-12-01). A ``blocked: payment`` record is likewise dead weight for the
    tree: no retry rung is armed while the provider refuses payment, so the
    review worker can never run against this tree again until a later merge
    re-arms it — and that merge re-reads the record, not this held directory
    (66 delivered releases sat payment-blocked holding 58 trees, ~2.3 GiB,
    2026-12-03; the disk-budget RED recurred on them). ``blocked: oversize`` is
    the same dead lane: the identical request is rebuilt and refused on every
    rung, and only a smaller release settles it, as a new commit (87 trees held
    3.5 GiB by scheduled reviews on 2026-12-15, two of them oversize). An
    oversize error not yet marked by the retry scheduler is treated the same,
    so the hold never waits on which pass marked it.
    Unknown or malformed reviewable records still fail visibly.
    """
    records = Path(home) / "work" / "releases"
    if not records.exists():
        return set()
    release_root = os.path.abspath(Path(home) / "releases")
    protected: set[str] = set()
    try:
        rows = release_records.records(Path(home), records)
    except release_records.ReleaseRecordsUnknown as exc:
        raise ValueError(f"pending-review ledger unreadable: {exc}") from None
    for row in rows:
        name = row["file"]
        if "error" in row:
            if row["error"] == "not-object":
                raise ValueError(f"pending-review ledger is not an object: {name}")
            raise ValueError(f"pending-review ledger unreadable: {name}")
        record = row["fields"]
        if record.get("review_pending") is not True:
            continue
        phase = record.get("phase")
        if phase in {"delivered", "reverting", "reverted"} and (
                record.get("review_retry_state") in {"exhausted", "blocked: payment", "blocked: oversize"}
                or is_oversize_review_error(record.get("review_error"))):
            continue
        reviewable = phase in {"delivered", "reverting", "reverted"} or record.get("observed") is True
        if not reviewable:
            if phase in {"UNKNOWN", "activating", "check-failed", "check-mutated-command",
                         "checking", "delivery-busy", "rolled-back", "waiting-for-wakes"}:
                continue
            raise ValueError(f"pending-review phase is unknown: {name}")
        source = record.get("source")
        if not isinstance(source, str) or not Path(source).is_absolute():
            raise ValueError(f"pending-review source is missing or not absolute: {name}")
        normalized = os.path.abspath(source)
        if os.path.dirname(normalized) != release_root:
            raise ValueError(f"pending-review source is outside the release store: {name}")
        protected.add(os.path.basename(normalized))
    return protected


def run(home, *, now: float | None = None) -> tuple[str, str]:
    """Producer body: reclaim releases past the keep on every run, then report the budget."""
    now = time.time() if now is None else now
    home = Path(home)
    gone = prune_releases(home)
    note = ""
    if gone:
        cache = home / "samples" / "disk-budget.json"
        cache.unlink(missing_ok=True)  # the next scan sees the smaller tree
        note = f"pruned {len(gone)} releases | "
    value, reason = read(home, now=now)
    return value, note + reason

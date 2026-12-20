"""Dispatch occupancy read from the engine routing ledger.

A wake's first ``select`` row starts its span and its ``outcome`` row ends it; a
selected wake with no outcome row has no known end and is counted as unknown,
never as running. Two detectors report the same occupancy from these spans: how
full the dispatch slots were while wakes waited (``wake-preselect-wait``) and
how full they were when a replay sat unserved (``wake-starvation``). The whole-
second rule lives here once so the two readings cannot drift apart.
"""
from __future__ import annotations

import heapq
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf.roles import INTERACTIVE as PRIORITY_ROLES  # noqa: E402

KEY_RE = re.compile(r"^wake-(.+)-(\d+)$")

TAIL_BYTES = 8_000_000
"""How much of the ledger tail the detectors read; older spans are not needed."""

DEFAULT_WINDOW_S = 24 * 3600.0
"""Spans with no overlap inside this window are not paired; both detectors read a day of ledger."""

WAKE_HARD_CAP_S = 4200.0
"""Fallback life of a select row without ``ceiling_s`` (route caps here reach 4200 s)."""


def tail_lines(path: Path, limit: int = TAIL_BYTES) -> list[str]:
    """The last ``limit`` bytes of the ledger as lines, without reading it all."""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - limit))
        raw = fh.read(limit)
    lines = raw.decode("utf-8", "replace").splitlines()
    # The first line may be cut mid-row by the tail bound.
    return lines[1:] if size > limit and lines else lines


def epoch(wake: str) -> tuple[str, float] | None:
    """(role, key epoch seconds) for a wake key, or None if it does not parse."""
    match = KEY_RE.match(wake)
    if not match:
        return None
    return match.group(1), int(match.group(2)) / 1e9


def at_seconds(row: dict) -> float | None:
    """The ledger row's ``at`` timestamp as epoch seconds, or None."""
    at = row.get("at")
    if isinstance(at, (int, float)):
        return float(at) / 1000.0 if at > 1e12 else float(at)
    if isinstance(at, str):
        try:
            parsed = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None
        return parsed.replace(tzinfo=timezone.utc).timestamp()
    return None


def read_events(path: Path, limit: int = TAIL_BYTES) -> list[dict]:
    """Parsed ledger rows from the tail; a malformed line is dropped, not fatal."""
    try:
        lines = tail_lines(path, limit)
    except OSError:
        return []
    rows = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def slot_max(home: Path) -> int:
    """Supervisor slot cap from ``wake-concurrency.json``; absent/malformed reads 5.

    Mirrors ``DispatchStore.max_concurrent``'s range (1..8) but defaults to the
    measured site value (5 on 2026-12-12) rather than the store's fail-closed 1:
    this is a reporting split of an observed tail, not an admission decision, so
    a missing file should not reclassify every wait as crowded.
    """
    try:
        value = json.loads((Path(home) / "wake-concurrency.json").read_text(encoding="utf-8")).get("max")
    except (OSError, ValueError, AttributeError):
        return 5
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 8 else 5


def select_spans(events: list[dict], now: float, window_s: float = DEFAULT_WINDOW_S) -> tuple[
        list[tuple[str, float, float]], int]:
    """(closed select spans, count of selected wakes with unknown ends) overlapping the window.

    A closed span is (role, first select, outcome); a selected wake whose outcome
    row is missing, malformed by time ordering, or still in the future has no
    known end and is reported only as a count. Its end is UNKNOWN, not ``now``:
    folding it into an occupancy peak turns missing receipts into phantom load.

    A span is kept when it overlaps the window: either its select is inside it or
    its outcome is after the window's start. Dropping a wake selected just before
    the boundary read 0 for the minutes it still held a slot inside the window.
    A select before the window with no usable outcome counts open-ended only
    while the cut it can reach (its ``ceiling_s``, else ``WAKE_HARD_CAP_S``)
    could still extend past the window's start.
    """
    first: dict[str, tuple[str, float, float | None]] = {}
    outcome_at: dict[str, float] = {}
    for row in events:
        if not isinstance(row, dict):
            continue
        wake = row.get("wake")
        if not isinstance(wake, str):
            continue
        at = at_seconds(row)
        if at is None:
            continue
        event = row.get("event")
        if event == "outcome":
            outcome_at.setdefault(wake, at)
        elif event == "select" and wake not in first:
            parsed = epoch(wake)
            role = parsed[0] if parsed is not None else str(row.get("role") or "?")
            ceiling = row.get("ceiling_s")
            if not (isinstance(ceiling, (int, float)) and not isinstance(ceiling, bool) and ceiling > 0):
                ceiling = None
            first[wake] = (role, at, float(ceiling) if ceiling is not None else None)
    cutoff = now - window_s
    closed, open_ended = [], 0
    for wake, (role, at, ceiling) in first.items():
        end = outcome_at.get(wake)
        if end is not None and at <= end <= now:
            if end > cutoff:
                closed.append((role, at, end))
        elif at > cutoff or at + (ceiling if ceiling is not None else WAKE_HARD_CAP_S) > cutoff:
            open_ended += 1
    return closed, open_ended


def slot_spans(spans: list[tuple[str, float, float]]) -> list[tuple[str, float, float]]:
    """Selected spans that occupy one of the shared dispatch slots.

    Interactive roles have a dedicated priority lane outside the shared cap
    (``roles.INTERACTIVE``; supervisor.py claims ``priority_slot_lock_path``
    instead of a ``slot_lock_path``), so a speaker wake running beside a full
    shared set is legal, not a cap breach.
    """
    return [span for span in spans if span[0] not in PRIORITY_ROLES]


def occupancy_at(seconds: list[float], spans: list[tuple[str, float, float]]) -> list[int]:
    """Selected wakes provably running at each instant in ``seconds`` (closed spans only).

    A span counts at a whole second only when its select is at or before it and
    its outcome after it, so a missing end is UNKNOWN and never counted. This is
    a lower bound: a running wake whose outcome row is missing does not show.
    """
    valid = sorted((start, end) for _role, start, end in spans if end > start)
    if not valid or not seconds:
        return []
    lo, hi = int(min(seconds)), int(max(seconds))
    # sweep the spans once over the whole queried range instead of per instant
    counts: dict[int, int] = {}
    pending = 0
    active: list[float] = []
    for second in range(lo, hi + 1):
        while pending < len(valid) and valid[pending][0] <= second:
            heapq.heappush(active, valid[pending][1])
            pending += 1
        while active and active[0] < second + 1:
            heapq.heappop(active)
        counts[second] = len(active)
    return [counts[int(at)] for at in seconds]

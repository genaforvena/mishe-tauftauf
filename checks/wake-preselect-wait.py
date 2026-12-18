#!/usr/bin/env python3
"""Detector: wakes spend a long time before their first engine is selected.

A wake key's epoch comes from the ``now`` read at CLI startup
(``runtime_cli.py``). The supervisor later claims a slot, then the router
selects a candidate and writes the first ``select`` row to
``engine/routing-ledger.jsonl``. The key-to-select gap is pre-select time;
the ledger has no event that splits slot admission from routing delay.

Measured 2026-12-12 over the most recent 800 wakes that both selected and
reported an outcome (31.8 h): p50 59 s, p90 514 s, max 1577 s; 181 of 800
waited at least 300 s before select and 13 at least 900 s, spread across all
roles. Their first-select trails named at-capacity candidates most often.
In that sample, select-to-outcome minus measured engine time was about
zero. This point-in-time result does not establish that post-select delay
is generally negligible; the 2026-12-18 sample below shows long post-select
spans too. Raising the slot count
or a per-model cap is high-impact scheduler territory (fresh review plus
revert/reapply); this detector only keeps the tail visible so that decision
stays evidence-based.

Verdicts, over paired wakes (a first ``select`` or ``none`` with a matching
``outcome``) whose select falls in the last 24 hours. The thresholds trip on
worsening past the 2026-12-12 baseline (above), not on the baseline itself:
the baseline tail is a standing condition awaiting a scheduler decision, and
re-waking its resolver hourly for it would hide a real worsening.

The detail also splits the tail by concurrent key-span count at the wake's
key epoch, compared with ``wake-concurrency.json`` max. A key span begins before
the supervisor claims a slot, so this is not a slot-full/slot-free split.
Measurements from 2026-12-12 and 2026-12-13 reported that count under the old
slot-full label; those historical counts do not establish slot occupancy or
causation. Because the key span mixes queued starts with running ones, the
detail also splits the wait by the count of OTHER wakes between their select
and outcome at this wake's select: those are the wakes actually holding slots
(this wake holds one itself, so ``slot_max - 1`` others means every other slot
is busy). At 2026-12-18 09:58Z (278 paired) pre-select p50 was 223 s with four
or more others running (81 wakes) against 2 s below that (197 wakes); 32 and 36
waited at least 300 s, so the running band is a strong but not a complete
explanation of the tail. That count excludes starts not yet selected and
wakes whose outcome row is missing, so it is a lower bound on holders. The
split is reporting only and does not change any verdict threshold.

* GREEN (0): p90 under 300 s, under a quarter of the last 100 paired wakes
  waited at least 300 s, and none waited at least 900 s.
* AMBER (1): p90 reaches 300 s, or at least a quarter of the last 100 paired
  wakes waited at least 300 s, or any paired wake waited at least 900 s --
  the measured baseline reads here.
* RED (2): p90 reaches 900 s, or at least a tenth of the last 100 paired
  wakes waited at least 900 s, or any paired wake waited at least 1800 s.
* UNKNOWN (3): the ledger cannot be read, or fewer than 20 paired wakes
  fall in the window.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

WINDOW_S = 24 * 3600.0
WAKE_HARD_CAP_S = 30 * 60
TAIL_BYTES = 8_000_000
MIN_PAIRED = 20
RECENT_N = 100
LONG_S = 300.0
RED_S = 900.0
RED_MAX_S = 1800.0
RED_SHARE = 0.10
AMBER_SHARE = 0.25
KEY_RE = re.compile(r"^wake-(.+)-(\d+)$")


def _tail_lines(path: Path) -> list[str]:
    """The last TAIL_BYTES of the ledger as lines, without reading it all."""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - TAIL_BYTES))
        raw = fh.read(TAIL_BYTES)
    lines = raw.decode("utf-8", "replace").splitlines()
    # The first line may be cut mid-row by the tail bound.
    return lines[1:] if size > TAIL_BYTES and lines else lines


def _epoch(wake: str) -> tuple[str, float] | None:
    """(role, key epoch seconds) for a wake key, or None if it does not parse."""
    match = KEY_RE.match(wake)
    if not match:
        return None
    return match.group(1), int(match.group(2)) / 1e9


def _at_seconds(row: dict) -> float | None:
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


def _peak_concurrent(spans: list[tuple[float, float]]) -> int:
    """Most spans covering one instant (a slot is held by one wake at a time)."""
    points = sorted([(start, 1) for start, _end in spans] + [(end, -1) for _start, end in spans])
    running = peak = 0
    for _at, delta in points:
        running += delta
        peak = max(peak, running)
    return peak


def paired_waits(events: list[dict], now: float, window_s: float = WINDOW_S) -> list[tuple[str, float]]:
    """(role, pre-select wait seconds) for paired wakes in the window.

    Kept for callers that need only the aggregate; see ``paired_waits_detailed``.
    """
    return [(role, wait) for role, wait, _kept, _at, _alive, _dur in paired_waits_detailed(events, now, window_s)]


def paired_waits_detailed(
    events: list[dict], now: float, window_s: float = WINDOW_S
) -> list[tuple[str, float, float, float, float, float]]:
    """(role, wait, key_spans_at_key, select_at, other_key_spans, post_select_duration_s).

    A wake pairs when its first ``select``/``none`` row and an ``outcome``
    row share its key; the wait is first-select time minus the key epoch.
    Negative waits (clock skew of a second or two) clamp to zero.

    ``key_spans_at_key`` counts paired wakes whose [key epoch, outcome) span
    covers this wake's key epoch. This is concurrent-start context, not a
    slot-holder count: the key epoch comes from CLI startup time, before
    ``Supervisor._running`` claims a slot, so a queued start is counted before
    it holds one. Paired wakes also omit starts without a matching outcome.

    ``other_key_spans`` counts the same paired wakes, but by [first select,
    outcome) spans active at this wake's first select: a span only starts when
    its wake has been selected, so a start still queued at that instant is not
    counted. Neither span set bounds actual slot occupancy throughout the
    wait.

    The span end is the outcome row, which a ledger can lose (a wake killed
    before it reports), and the start is the key epoch, before the wake has a
    slot. The set therefore counts observed starts, including starts still
    waiting. Measured 2026-12-18 on the site ledger it peaked at 13 against a
    cap of 5, while the select-to-outcome spans of the same wakes peaked at
    exactly 5, and at the key-span peak only 5 starts had selected and 8 were
    not yet selected. So the peak is observed pre-select demand (inflated by
    queued starts and limited by missing history), not a count of running minds;
    ``evaluate`` reports it next to the cap for that reading.

    ``post_select_duration_s`` is outcome minus first select. The band is
    other paired selected spans above the slot cap at this wake's first select
    against the rest. It is not a slot-occupancy band. At 2026-12-18
    09:04Z (260 paired) pre-select p50 was 369 s in the crowded band against
    3 s outside it, and post-select p50 550 s against 357 s. The band does not
    explain the post-select tail: outside it, wakes with no other start alive
    at their key still had post-select p50 337 s. Because the band counts only
    paired wakes, it is a lower bound on how many were alive. The earlier
    2026-12-13 reading that post-select stays flat while pre-select rises is
    not repeated here, and this sample does not establish which cause the
    difference. The evaluate() detail reports the split so a change stays
    visible; it is reporting only and changes no verdict.
    """
    first: dict[str, tuple[str, float]] = {}
    outcome_at: dict[str, float] = {}
    key_epoch: dict[str, float] = {}
    for row in events:
        if not isinstance(row, dict):
            continue
        wake = row.get("wake")
        if not isinstance(wake, str):
            continue
        event = row.get("event")
        at = _at_seconds(row)
        if event == "outcome":
            if at is not None and wake not in outcome_at:
                outcome_at[wake] = at
        elif event in ("select", "none") and wake not in first:
            parsed = _epoch(wake)
            if parsed is not None and at is not None:
                first[wake] = (parsed[0], at)
                key_epoch[wake] = parsed[1]
    paired = []
    for wake, (role, at) in first.items():
        if wake not in outcome_at:
            continue
        if at <= now - window_s:
            continue
        epoch = key_epoch[wake]
        paired.append((wake, role, max(0.0, at - epoch), epoch, at, outcome_at[wake]))
    key_lives = [(wake, epoch, outcome) for wake, _role, _wait, epoch, _at, outcome in paired]
    lives = [(wake, at, outcome) for wake, _role, _wait, _epoch, at, outcome in paired]
    detailed = []
    for wake, role, wait, epoch, at, outcome in paired:
        # holders spans the paired [key epoch, outcome) set; alive spans the
        # [first select, outcome) set. Both leave out this wake itself, and a
        # span that starts at the same instant did not make it wait.
        key_others = [(start, end) for other, start, end in key_lives if other != wake]
        others = [(start, end) for other, start, end in lives if other != wake and start != at]
        holders = sum(1 for start, end in key_others if start <= epoch < end)
        alive = sum(1 for start, end in others if start <= at < end)
        detailed.append((role, wait, float(holders), at, float(alive), max(0.0, outcome - at)))
    detailed.sort(key=lambda item: item[3])
    return detailed

def _slot_max(home: Path) -> int:
    """Supervisor slot cap from ``wake-concurrency.json``; absent/malformed reads 5.

    Mirrors ``DispatchStore.max_concurrent``'s range (1..8) but defaults to the
    measured site value (5 on 2026-12-12) rather than the store's fail-closed 1:
    this is a reporting split of an observed tail, not an admission decision, so
    a missing file should not reclassify every wait as crowded.
    """
    try:
        value = json.loads((home / "wake-concurrency.json").read_text(encoding="utf-8")).get("max")
    except (OSError, ValueError, AttributeError):
        return 5
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 8 else 5


def _percentile(sorted_waits: list[float], q: float) -> float:
    if not sorted_waits:
        return 0.0
    index = min(len(sorted_waits) - 1, int(q * len(sorted_waits)))
    return sorted_waits[index]


def _wake_spans(events: list[dict], now: float, window_s: float = WINDOW_S) -> list[tuple[float, float]]:
    """Observed [key epoch, outcome] spans, used as concurrent-start context.

    These are not slot occupancy spans. The key epoch comes from CLI startup
    time; ``Supervisor._running`` claims a slot later, so queued starts count
    before they hold one. Starts with no first select are absent; starts without an outcome
    are included only up to the engine's 30-minute hard cap. The result
    describes observed concurrent-start context, not running minds or slot use.
    """
    first: dict[str, float] = {}
    outcome_at: dict[str, float] = {}
    for row in events:
        if not isinstance(row, dict):
            continue
        wake = row.get("wake")
        event = row.get("event")
        at = _at_seconds(row)
        parsed = _epoch(wake) if isinstance(wake, str) else None
        if parsed is None or at is None:
            continue
        if event == "outcome":
            outcome_at.setdefault(wake, at)
        elif event in ("select", "none"):
            first.setdefault(wake, parsed[1])
    spans = []
    window_start = now - window_s
    for wake, start in first.items():
        outcome = outcome_at.get(wake)
        if outcome is None and now - start > WAKE_HARD_CAP_S:
            continue
        end = min(outcome if outcome is not None else now, now)
        clipped_start = max(start, window_start)
        if end > clipped_start:
            spans.append((clipped_start, end))
    return spans


def _mean_concurrent(spans: list[tuple[float, float]], now: float,
                     window_s: float = WINDOW_S) -> float:
    """Mean observed concurrent key spans over the whole window."""
    return sum(end - start for start, end in spans) / window_s


def _key_span_at_or_above_cap_share(spans: list[tuple[float, float]], now: float, slot_max: int,
                                    window_s: float = WINDOW_S) -> float:
    """Fraction of the window with at least ``slot_max`` observed key spans."""
    start = now - window_s
    points = sorted((at, delta) for left, right in spans
                    for at, delta in ((left, 1), (right, -1)))
    full = 0.0
    last = start
    running = 0
    index = 0
    while index < len(points):
        event_at = points[index][0]
        at = min(max(event_at, start), now)
        if running >= slot_max:
            full += at - last
        delta = 0
        while index < len(points) and points[index][0] == event_at:
            delta += points[index][1]
            index += 1
        running += delta
        last = at
    if last < now:
        if running >= slot_max:
            full += now - last
    return full / window_s


def evaluate(home: Path, now: float) -> tuple[int, list[str]]:
    """Return (exit_code, message lines) for the ledger under ``home``."""
    ledger = home / "engine" / "routing-ledger.jsonl"
    try:
        lines = _tail_lines(ledger)
    except OSError as exc:
        return 3, [f"cannot read routing ledger {ledger}: {exc}"]
    events = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            events.append(row)
    paired = paired_waits_detailed(events, now)
    if len(paired) < MIN_PAIRED:
        return 3, [
            f"wake-preselect-wait UNKNOWN: only {len(paired)} paired wake(s) in the last 24 h "
            f"(need {MIN_PAIRED}); ledger tail had {len(events)} usable row(s)"
        ]
    waits = sorted(wait for _role, wait, _holders, _at, _alive, _dur in paired)
    recent = paired[-RECENT_N:]
    recent_waits = [wait for _role, wait, _holders, _at, _alive, _dur in recent]
    long_recent = sum(1 for wait in recent_waits if wait >= LONG_S)
    red_recent = sum(1 for wait in recent_waits if wait >= RED_S)
    worst_role = max(paired, key=lambda item: item[1])[0]
    share = long_recent / len(recent_waits) if recent_waits else 0.0
    red_share = red_recent / len(recent_waits) if recent_waits else 0.0
    p90 = _percentile(waits, 0.9)
    slot_max = _slot_max(home)
    full = [wait for _role, wait, holders, _at, _alive, _dur in paired if holders >= slot_max]
    free = [wait for _role, wait, holders, _at, _alive, _dur in paired if holders < slot_max]
    crowded = [wait for _role, wait, _holders, _at, alive, _dur in paired if alive >= slot_max + 1]
    uncrowded = [wait for _role, wait, _holders, _at, alive, _dur in paired if alive < slot_max + 1]
    crowded_dur = sorted(dur for _role, _wait, _holders, _at, alive, dur in paired if alive >= slot_max + 1)
    uncrowded_dur = sorted(dur for _role, _wait, _holders, _at, alive, dur in paired if alive < slot_max + 1)
    # This wake holds one slot at its own select, so "all other slots busy" is
    # slot_max - 1 others; slot_max others would mean the cap was exceeded.
    holding = sorted(wait for _role, wait, _holders, _at, alive, _dur in paired if alive >= slot_max - 1)
    not_holding = sorted(wait for _role, wait, _holders, _at, alive, _dur in paired if alive < slot_max - 1)
    spans = _wake_spans(events, now)
    busy = _key_span_at_or_above_cap_share(spans, now, slot_max)
    detail = [
        f"paired wakes in last 24 h: {len(paired)}",
        f"pre-select wait p50 {_percentile(waits, 0.5):.0f} s, "
        f"p90 {p90:.0f} s, max {waits[-1]:.0f} s ({worst_role})",
        f"last {len(recent_waits)} paired: {long_recent} waited >= {LONG_S:.0f} s ({share:.0%}), "
        f"{red_recent} waited >= {RED_S:.0f} s ({red_share:.0%})",
        f"key-span count at least {slot_max} at key: {len(full)} wake(s), "
        f"{sum(1 for w in full if w >= LONG_S)} waited >= {LONG_S:.0f} s; "
        f"below {slot_max}: {len(free)} wake(s), "
        f"{sum(1 for w in free if w >= LONG_S)} waited >= {LONG_S:.0f} s",
        f"selected spans at first select (> {slot_max}): {len(crowded)} wake(s), "
        f"p50 {_percentile(sorted(crowded), 0.5):.0f} s, "
        f"{sum(1 for w in crowded if w >= LONG_S)} waited >= {LONG_S:.0f} s; "
        f"<= {slot_max}: {len(uncrowded)} wake(s), "
        f"p50 {_percentile(sorted(uncrowded), 0.5):.0f} s, "
        f"{sum(1 for w in uncrowded if w >= LONG_S)} waited >= {LONG_S:.0f} s",
        f"post-select duration p50 by selected spans at first select: <= {slot_max} "
        f"{_percentile(uncrowded_dur, 0.5):.0f} s ({len(uncrowded_dur)} wake(s)); "
        f"> {slot_max} {_percentile(crowded_dur, 0.5):.0f} s ({len(crowded_dur)} wake(s))",
        f"pre-select wait p50 by other selected spans at first select (running, not queued): "
        f">= {slot_max - 1} {_percentile(holding, 0.5):.0f} s ({len(holding)} wake(s)), "
        f"{sum(1 for w in holding if w >= LONG_S)} waited >= {LONG_S:.0f} s; "
        f"< {slot_max - 1} {_percentile(not_holding, 0.5):.0f} s ({len(not_holding)} wake(s)), "
        f"{sum(1 for w in not_holding if w >= LONG_S)} waited >= {LONG_S:.0f} s",
        f"key-span count >= {slot_max} for {busy:.0%} of the window "
        f"(mean {_mean_concurrent(spans, now):.1f} observed concurrent key spans; "
        f"not a slot occupancy measure)",
        f"peak concurrent key spans: {_peak_concurrent(spans)} "
        f"(slot cap {slot_max}; includes starts not yet selected, so this is not a running-wake count)",
    ]
    if waits[-1] >= RED_MAX_S or p90 >= RED_S or red_share >= RED_SHARE:
        return 2, ["wake-preselect-wait RED: pre-select waits worsened past the 2026-12-12 baseline"] + detail
    if waits[-1] >= RED_S or p90 >= LONG_S or share >= AMBER_SHARE:
        return 1, ["wake-preselect-wait AMBER: pre-select tail at or past the measured baseline"] + detail
    return 0, ["wake-preselect-wait GREEN: pre-select waits are short"] + detail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", "--home", dest="site", type=Path,
                        default=Path(__file__).resolve().parent.parent / ".mishe-tauftauf",
                        help="site home (--home is the name the scheduler coverage check passes)")
    args = parser.parse_args(argv)
    code, lines = evaluate(args.site, time.time())
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

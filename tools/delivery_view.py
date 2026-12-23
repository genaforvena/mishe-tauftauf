#!/usr/bin/env python3
"""Checked-to-live report: how long a checked change waits before it is live on the pin.

Reads the single promote path's records (SITE/work/releases/*.json, read-only) plus local git.
For each delivered promotion in the window it measures the stages separately where the record
permits:

  commit -> created_at              a checked change waits before a promotion starts
  the same wait is split by whether another promotion held the single path when the commit
  landed: a busy queue waits for that run; a commit that then crosses a failed or refused
  attempt waits for delivery retry; an idle queue waits only for the next cadence tick

  created_at -> check.at            the whole-suite check stage (no intra-check timestamps recorded)
  waiting_since -> activation_started_at   the pin fence holding activation until wakes end
  activation_started_at -> delivered_at     consumer drain + functional observation
  delivered_at -> reviewed_at       independent review after the pin moved
  delivered_at -> review result file update  time until an asynchronous result is merged

Between delivered promotions it measures the previous finish to the next start.
The interval can include time before a commit and time spent on unsuccessful attempts.

A rolled-back run shows the failure reason and the recorded rollback duration if available.
A failed recovery stays UNKNOWN and identifies the stage when the record carries that evidence.
Missing or unreadable evidence prints as UNKNOWN and never becomes a zero. This is a report,
not a detector: it always exits 0 unless it cannot run. ``--fence-spans-json`` emits the
per-fence, per-wake spans behind the hold-wait lines for a retained series.

Run on a tty with no ``--once`` it redraws in place every 60 s and follows the
pin: when ``runtime/current`` moves, the new copy is probed (prints one report)
and this process re-execs onto it from the pinned release root, so the pane
never sits on a superseded release until someone respawns it by hand. A copy
run from a checkout instead follows its own file. A new copy that would not
start is refused: the running pane keeps drawing. Non-tty and
``--fence-spans-json`` runs print once and exit, as before.
"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
import importlib.util
import json
import os
import subprocess
import sys
import time
import textwrap
from pathlib import Path

DEFAULT_HOME = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME")
                   or ".mishe-tauftauf")
DEFAULT_WINDOW_S = 24 * 3600.0
MAX_ROWS, MAX_COLS = 41, 170
LIVE_MAX_AGE_S = 3 * 3600.0
"""An unfinished record older than this is not trusted as live: a promote that died without
finishing leaves its phase behind (2026-11-18 06:13Z dispatch race left 0148ab3e reading
``waiting-for-wakes`` for good). Measured checked-to-live max is under 1 h, so 3 h bounds any
legitimate run; pin-lag (checks/pin-lag.py) already uses the same red-age bound."""

FENCE_QUIET_S = 1.0
"""A fence under one second is a quiet-gap acquisition, not a wake wait.

``held_delivery_lock`` retries the dispatch lock on a 1 s sleep while no hold is written
(``release_promotion.py``), so a promotion that found a gap on its first try crosses
``waiting_since`` to ``activation_started_at`` in only the two record saves (~20 ms measured).
An exact-zero test never fires and hides that the quiet-gap path works; one second separates
a first-try acquisition from even a single retry.
"""

FENCE_HOLD_S = 600.0
"""Legacy patience for promotions written before ``quiet_poll_s`` (release_promotion.py).

Promotions now record the patience they actually used (120 s since 2026-11-20). Records with no
such field keep the old 600 s rule, so a regime change does not silently reclassify history.
"""

CAP_RECORDING_SLACK_S = 5.0
"""Wakes stopped at the cap often record an outcome one second after the deadline.

Selection-to-finish timestamps include routing and teardown overhead. Allow this much
slack before flagging an overrun.
"""

LONG_HOLDER_S = 14 * 60.0
"""A fence holder at or above this is long enough to impose a near-cap fence on a promotion.

Set at the measured p90 wake length, not at the cap: the routing ledger's 19,637 paired
select->outcome spans (2026-12-16) run median 109 s, p90 834 s, 5.7% past 1200 s and 2.5% past
1800 s. At 20 min a 15 min wake that sets most fences counted as short, and the long-holder
share was measured against a length the holders rarely reach.
"""


def holder_cause(row: dict) -> str:
    """Boundary that ended a long fence holder, split the way the wake checks split it.

    A plain "timeout" count pooled the pre-deadline silent stall with the hard cap and the
    post-deadline no-output watchdog, so the delivery line disagreed with wake-waste and
    wake-view on the same ledger row (2026-12-08). The recorded ``cut`` kind is the bound that
    ended the run, so it decides the class first; the reason text is only the fallback for
    older rows and unknown future cut values (wake-waste made the same move).
    """
    if row.get("outcome") != "timeout":
        return str(row.get("outcome") or "UNKNOWN")
    cut_classes = {
        "hard_cap": "hard cap",
        "stall": "silent stall",
        "idle_gap": "no output",
        "first_output": "no first output",
        "tool_wait_grace": "tool wait past grace",
        "soft_deadline": "soft deadline",
    }
    cut = row.get("cut")
    if isinstance(cut, str) and cut in cut_classes:
        return cut_classes[cut]
    reason = str(row.get("reason") or "").lower()
    if "no first output" in reason:
        return "no first output"
    if "hard cap" in reason:
        return "hard cap"
    if "tool wait ran past" in reason:
        return "tool wait past grace"
    if "no output" in reason:
        return "no output"
    if "silent" in reason and "deadline" in reason:
        return "silent stall"
    return "timeout"


def quiet_poll_s(record: dict) -> float:
    """The quiet-poll patience in force when this promotion waited for the dispatch lock."""
    value = record.get("quiet_poll_s")
    return value if type(value) in (int, float) and value > 0 else FENCE_HOLD_S


def effective_patience_s(record: dict) -> float:
    """Patience this fence actually used: 0 when the poll was skipped at >=3 holders
    (``lock_wait.quiet_poll_skipped``, 2026-12-12), else ``quiet_poll_s``. A skipped
    fence that drains in 60 s is a hold-wait, not a polled gap."""
    lock_wait = record.get("lock_wait")
    if isinstance(lock_wait, dict) and lock_wait.get("quiet_poll_skipped") is True:
        return 0.0
    return quiet_poll_s(record)

RECENT_N = 10
"""How many newest delivered promotions get a stage mean beside the window's mean.

A 24 h window mixes regimes: on 2026-11-20 the check stage fell from about 16 min to
about 8.5 min when the suite began running with two xdist workers, while the window
mean stayed near 14 min. A reader asking where delivery time goes now must see both,
or the lagging window figure sends the next investigation at an already-fixed stage.
"""


def recent_stages(delivered: list[dict], count: int = RECENT_N) -> str:
    """Stage means of the newest deliveries, each beside the whole window's mean.

    A newest-N fence mean can still mix the legacy hold patience with a newer, shorter
    one. Name the current regime beside it so a reader does not chase a fence the
    newest deliveries have already shortened.
    """
    newest = sorted(delivered, key=lambda r: r["created_at"])[-count:]
    if not newest:
        return "newest delivered promotions: UNKNOWN (none in the window)"
    recent, whole = summarize(newest), summarize(delivered)
    patience = quiet_poll_s(newest[-1])
    same_regime = [r for r in newest if quiet_poll_s(r) == patience]
    regime_fence = (summarize(same_regime).get("wake_wait_s", {})
                    if 1 <= len(same_regime) < len(newest) else {})
    parts = []
    for key, label in (("check_s", "check"), ("wake_wait_s", "fence"),
                       ("checked_to_live_s", "total")):
        row, window_row = recent.get(key, {}), whole.get(key, {})
        value = fmt_s(row["mean"]) if row else "UNKNOWN"
        before = f" (window {fmt_s(window_row['mean'])})" if window_row else ""
        if key == "wake_wait_s" and regime_fence:
            before += f"; {patience:g}s regime {fmt_s(regime_fence['mean'])} n={len(same_regime)}"
        parts.append(f"{label} {value}{before}")
    return (f"newest {len(newest)} delivered (since {fmt_ts(newest[0]['created_at'])}): "
            + "  ".join(parts))



def _wake_boundary():
    """Load the ledger decoder beside this script, by path: unit tests import us by path too."""
    path = Path(__file__).resolve().with_name("wake_view.py")
    spec = importlib.util.spec_from_file_location("wake_view_boundary", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str, timeout: float = 30.0) -> tuple[int, str]:
    """Run git read-only; ``(1, "")`` on any failure so a caller can print UNKNOWN, not crash."""
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                              timeout=timeout, env={"GIT_OPTIONAL_LOCKS": "0", "PATH": "/usr/bin:/bin",
                                                    "HOME": str(Path.home())})
        return done.returncode, done.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def load_records(home: Path) -> tuple[list[dict], int]:
    """Orderable promotion records, and how many files could not be read as one.

    ``work/releases`` also holds reviewer findings written as ``{"kind":
    "review-observation", ...}`` with ``recorded_at`` and no ``created_at``. A record
    that declares a non-promotion ``kind`` is skipped by what it says it is, the same
    rule ``checks/pin-delivery.py`` follows: counting it unreadable made the wrong-pin
    failure line read UNKNOWN for a healthy record set (2026-12-11). A promotion
    record with no usable creation time stays unreadable.
    """
    records = []
    unreadable = 0
    for path in sorted((home / "work" / "releases").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable += 1
            continue
        if not isinstance(record, dict):
            unreadable += 1
            continue
        kind = record.get("kind")
        if isinstance(kind, str) and kind and kind != "promotion":
            continue
        created_at = record.get("created_at")
        if (type(created_at) not in (int, float)
                or not -sys.float_info.max <= created_at <= sys.float_info.max):
            unreadable += 1
            continue
        records.append(record)
    return records, unreadable


def stages(record: dict) -> dict:
    """Per-stage seconds of one promotion, ``None`` where the record does not permit the measure.

    ``check.at`` is the stage's end; the check stage subsumes any queue wait before the run
    started; that split is not recorded.
    """
    def span(start: float | None, end: float | None) -> float | None:
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            return None
        return end - start

    return {
        "check_s": span(record.get("created_at"), _check_at(record)),
        "wake_wait_s": span(record.get("waiting_since"), record.get("activation_started_at")),
        "drain_observe_s": span(record.get("activation_started_at"), record.get("delivered_at")),
        "review_s": span(record.get("delivered_at"), record.get("reviewed_at")),
        "checked_to_live_s": span(record.get("created_at"), record.get("delivered_at")),
    }


def fence_modes(delivered: list[dict]) -> dict[str, list[float]]:
    """Fence seconds split by how the dispatch lock was acquired, from record timestamps alone.

    ``quiet`` (<1 s): the first poll found a gap. ``polled``: a gap appeared within that
    promotion's quiet poll. ``hold``: no gap appeared, the hold was written, and the promotion
    waited for running wakes to release the shared lock. The patience comes from each record
    (``quiet_poll_s``; 600 s for legacy records), not one constant across regimes. Unmeasured
    runs are absent, never zero.
    """
    out: dict[str, list[float]] = {"quiet": [], "polled": [], "hold": []}
    for record in delivered:
        seconds = stages(record)["wake_wait_s"]
        if seconds is None:
            continue
        if seconds < FENCE_QUIET_S:
            out["quiet"].append(seconds)
        elif seconds < effective_patience_s(record):
            out["polled"].append(seconds)
        else:
            out["hold"].append(seconds)
    return out


def poll_wake_starts(delivered: list[dict], starts: list[float],
                     windows: list[tuple[float, float, float]] | None = None) -> dict | None:
    """Wake starts inside each hold-wait fence's quiet poll versus after the hold.

    Only fences at or beyond their own patience are counted: a quiet or polled fence never wrote
    a hold, so a start inside it is not a poll-start. ``starts`` are wake start epochs from the
    routing ledger. A start during the poll grabs the shared dispatch lock and can extend the
    fence; the hold blocks new starts only after that promotion's poll expires. ``windows``, when
    given, restricts the count to hold-wait fences with a recorded start or positive overlap.
    Returns None when no such fence is measured.
    """
    if windows is None:
        holds = []
        for record in delivered:
            seconds = stages(record)["wake_wait_s"]
            if seconds is None:
                continue
            patience = effective_patience_s(record)
            if seconds < patience:
                continue
            ws, ac = record.get("waiting_since"), record.get("activation_started_at")
            if isinstance(ws, (int, float)) and isinstance(ac, (int, float)):
                holds.append((ws, ac, patience))
    else:
        holds = list(windows)
    if not holds:
        return None
    poll = [sum(1 for s in starts if ws <= s < ws + patience) for ws, _, patience in holds]
    after = [sum(1 for s in starts if ws + patience <= s < ac) for ws, ac, patience in holds]
    return {
        "holds": len(holds),
        "poll_mean": sum(poll) / len(poll),
        "poll_max": max(poll),
        "after_mean": sum(after) / len(after),
        "with_poll_start": sum(1 for n in poll if n >= 1),
    }


def _paired_wake_spans(events: list[dict] | None) -> list[tuple[str, str, str, float, float]]:
    """(wake, role, candidate, first select, last outcome) for wakes with both ends.

    A bare select is a start, not evidence that the wake held the dispatch lock. A
    retained ledger tail can begin mid-wake, so an outcome without a select stays
    UNKNOWN, never a zero-length span.
    """
    if not events:
        return []
    first: dict[str, tuple[str, str, float]] = {}
    ended: dict[str, float] = {}
    for ev in events:
        wake, at = ev.get("wake"), ev.get("at")
        if not wake or type(at) not in (int, float):
            continue
        if ev.get("event") == "select":
            meta = (str(ev.get("role") or "?"), str(ev.get("key") or "?"), at)
            if wake not in first or at < first[wake][2]:
                first[wake] = meta
        elif ev.get("event") == "outcome" and (wake not in ended or at > ended[wake]):
            ended[wake] = at
    return [(wake, role, key, at, ended[wake]) for wake, (role, key, at) in first.items()
            if wake in ended and ended[wake] >= at]


def fence_holders(events: list[dict] | None, delivered: list[dict]) -> dict[str, dict[str, float]] | None:
    """Attribute hold-wait fence coverage to the wakes that supplied it, by candidate, role, origin and end.

    Only a wake with a paired select/outcome span counts: a bare select is a start, not evidence
    that the wake held the lock for any interval. Each overlap is clipped to one fence, so a
    wake that ran before or after a fence does not donate those seconds. An uncovered fence
    contributes nothing and never becomes a fabricated zero. ``by_origin`` splits the same
    seconds by when the holder started relative to this fence's own quiet poll: ``pre-existing``
    wakes were already running when the wait began (the exclusive lock must drain them under
    today's gate), ``quiet-poll start`` wakes grabbed the shared lock during the poll and extended
    it (what the 120 s patience suppresses), and ``after hold`` should be empty while the hold
    stands. ``by_end`` splits them by how the holder ended (``yielded``, ``timeout``, or the
    recorded outcome verbatim), so the share that was an engine cut rather than completed work
    stays visible. Returns None when no hold-wait fence has a measured holder, so a broken
    ledger stays UNKNOWN instead of reading as an empty distribution.
    """
    spans = _paired_wake_spans(events)
    if not spans:
        return None
    outcomes = _wake_outcomes(events)
    by_candidate: dict[str, float] = {}
    by_role: dict[str, float] = {}
    by_origin: dict[str, float] = {}
    by_end: dict[str, float] = {}
    distinct: list[int] = []
    for rec in delivered:
        fence = stages(rec)["wake_wait_s"]
        if fence is None or fence < effective_patience_s(rec):
            continue
        ws, ac = rec.get("waiting_since"), rec.get("activation_started_at")
        if not (isinstance(ws, (int, float)) and isinstance(ac, (int, float)) and ac > ws):
            continue
        holders: set[str] = set()
        poll_end = ws + effective_patience_s(rec)
        for wake, role, key, a, b in spans:
            overlap = min(ac, b) - max(ws, a)
            if overlap <= 0:
                continue
            holders.add(wake)
            by_candidate[key] = by_candidate.get(key, 0.0) + overlap
            by_role[role] = by_role.get(role, 0.0) + overlap
            origin = ("pre-existing" if a < ws else
                      "quiet-poll start" if a < poll_end else "after hold")
            by_origin[origin] = by_origin.get(origin, 0.0) + overlap
            end = outcomes.get(wake, {}).get("outcome") or "UNKNOWN"
            by_end[end] = by_end.get(end, 0.0) + overlap
        if holders:
            distinct.append(len(holders))
    if not by_candidate:
        return None
    return {"by_candidate": by_candidate, "by_role": by_role, "by_end": by_end,
            "by_origin": by_origin, "distinct": distinct}



def _wake_outcomes(events: list[dict] | None) -> dict[str, dict[str, str]]:
    """Last recorded outcome, reason and cut kind of each wake, so spans can name engine timeouts."""
    latest: dict[str, tuple[float, str, str, str]] = {}
    for ev in events or []:
        wake, at = ev.get("wake"), ev.get("at")
        if ev.get("event") != "outcome" or not wake or type(at) not in (int, float):
            continue
        if wake not in latest or at >= latest[wake][0]:
            latest[wake] = (at, str(ev.get("outcome") or ""), str(ev.get("reason") or ""),
                            str(ev.get("cut") or ""))
    return {wake: {"outcome": outcome, "reason": reason, "cut": cut}
            for wake, (_, outcome, reason, cut) in latest.items()}


def fence_wake_spans(events: list[dict] | None, delivered: list[dict]) -> dict | None:
    """Per-fence wake spans: separate how many wakes arrived from how long each ran.

    Each hold-wait fence carries the promotion sha, its seconds and patience, plus one
    row per paired wake with the full select->outcome ``span_s`` and the ``overlap_s``
    clipped to this fence. ``origin`` classifies the wake's start against this fence's
    own quiet poll. ``over_cap`` comes from the wake's individual attempts and is None
    when their evidence is incomplete and no overrun is confirmed. Unpaired wakes are
    excluded; a fence with no paired wake is kept as a row with no ``wakes`` (so the newest
    fence is still known to ``_tail_holder``) and counted in ``unmeasured``. Returns None
    when the ledger has no paired wake at all.
    """
    spans = _paired_wake_spans(events)
    if not spans:
        return None
    breaches = _attempt_cap_breaches(events)
    outcomes = _wake_outcomes(events)
    fences: list[dict] = []
    unmeasured = 0
    for rec in delivered:
        fence = stages(rec)["wake_wait_s"]
        if fence is None or fence < effective_patience_s(rec):
            continue
        ws, ac = rec.get("waiting_since"), rec.get("activation_started_at")
        if not (isinstance(ws, (int, float)) and isinstance(ac, (int, float)) and ac > ws):
            continue
        patience = effective_patience_s(rec)
        poll_end = ws + patience
        rows: list[dict] = []
        for wake, role, key, a, b in spans:
            overlap = min(ac, b) - max(ws, a)
            if overlap <= 0:
                continue
            end = outcomes.get(wake, {"outcome": "", "reason": "", "cut": ""})
            rows.append({"wake": wake, "role": role, "candidate": key,
                         "start": a, "end": b, "span_s": b - a, "overlap_s": overlap,
                         "over_cap": breaches.get(wake),
                         "outcome": end["outcome"], "reason": end["reason"], "cut": end["cut"],
                         "origin": ("pre-existing" if a < ws else
                                    "quiet-poll start" if a < poll_end else "after hold")})
        if not rows:
            unmeasured += 1
            fences.append({"sha": str(rec.get("sha") or "?"), "at": ws,
                           "fence_s": ac - ws, "patience_s": patience,
                           "distinct_wakes": 0, "holder_s": 0.0, "wakes": []})
            continue
        rows.sort(key=lambda row: (row["start"], row["wake"]))
        fences.append({"sha": str(rec.get("sha") or "?"), "at": ws,
                       "fence_s": ac - ws, "patience_s": patience,
                       "distinct_wakes": len(rows),
                       "holder_s": sum(row["overlap_s"] for row in rows),
                       "wakes": rows})
    fences.sort(key=lambda item: (item["at"], item["sha"]))
    return {"fences": fences, "unmeasured": unmeasured}


def _attempt_cap_breaches(events: list[dict] | None) -> dict[str, bool | None]:
    """Check each selection against its own fallback or outcome and recorded ceiling.

    Ledger append order is preserved even when two events share a timestamp. A confirmed
    overrun survives incomplete evidence for other attempts in the wake.
    """
    pending: dict[str, dict] = {}
    measured: set[str] = set()
    incomplete: set[str] = set()
    over_cap: set[str] = set()
    for event in events or []:
        wake, at, kind = event.get("wake"), event.get("at"), event.get("event")
        if not wake or type(at) not in (int, float):
            continue
        if kind == "select":
            if wake in pending:
                incomplete.add(wake)
            pending[wake] = event
        elif kind in ("fallback", "outcome"):
            selection = pending.pop(wake, None)
            key, ceiling = event.get("key"), event.get("ceiling_s")
            if (selection is None or not isinstance(key, str) or key in ("", "?")
                    or key != selection.get("key") or event.get("role") != selection.get("role")
                    or at < selection["at"] or type(ceiling) not in (int, float)
                    or not 0 < ceiling <= sys.float_info.max):
                incomplete.add(wake)
                continue
            measured.add(wake)
            if at - selection["at"] > ceiling + CAP_RECORDING_SLACK_S:
                over_cap.add(wake)
    incomplete.update(pending)
    verdicts = dict.fromkeys(incomplete)
    verdicts.update(dict.fromkeys(measured - incomplete, False))
    verdicts.update(dict.fromkeys(over_cap, True))
    return verdicts


def _tail_holder(fences: list[dict]) -> dict:
    """Last-ending wake of the newest fence, as {role, span_s, outcome}; empty when unmeasured.

    The tail holder is who the fence actually waited for last, which neither the
    longest-span holder nor the by-role seconds name: a long wake that ended
    mid-fence did not set this fence's length, the one still running at
    activation did. Rows without role/end (older synthetic spans) yield empty.
    """
    if not fences:
        return {"role": "", "span_s": 0.0, "outcome": ""}
    newest = max(fences, key=lambda f: (f.get("at") or 0.0, f.get("sha") or ""))
    wakes = [w for w in newest.get("wakes") or [] if w.get("role")]
    if not wakes:
        return {"role": "", "span_s": 0.0, "outcome": ""}
    tail = max(wakes, key=lambda w: (w.get("end") or 0.0, w.get("start") or 0.0))
    return {"role": str(tail["role"]), "span_s": float(tail.get("span_s") or 0.0),
            "outcome": str(tail.get("outcome") or "")}


def fence_saturation(fences: list[dict]) -> dict:
    """How much of each fence one wake explains: shares of the longest holder, and idle tail.

    A fence ends when the last holder releases the shared lock, so the longest-overlap
    holder sets its length when one wake outlives the others. The share is
    ``max(overlap_s) / fence_s``; the idle tail is ``fence_s - (last wake end - fence
    start)``, the seconds between the last release and acquisition (a nonzero tail means
    the delay is not a wake at all). Fences without a measured wake are excluded, never
    counted as zero, and an empty list returns None so a broken ledger stays UNKNOWN.
    """
    shares, tails = [], []
    for fence in fences:
        wakes = fence.get("wakes") or []
        fence_s = fence.get("fence_s")
        if not wakes or not isinstance(fence_s, (int, float)) or fence_s <= 0:
            continue
        shares.append(max(w["overlap_s"] for w in wakes) / fence_s)
        tails.append(fence_s - (max(w["end"] for w in wakes) - fence["at"]))
    if not shares:
        return None
    shares.sort()
    tails.sort()

    def median(values: list[float]) -> float:
        middle = len(values) // 2
        return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2

    return {"n": len(shares),
            "median_share": median(shares),
            "share_at_least_half": sum(1 for s in shares if s >= 0.5),
            "tail_median_s": median(tails),
            "tail_max_s": tails[-1]}


def fence_saturation_line(sat: dict | None) -> str:
    """One bounded line: how often one wake explains a fence, and the idle tail."""
    if sat is None:
        return "  fence saturation UNKNOWN (no fence with a measured wake and duration)"
    return (f"  fence saturation: one wake covers >=50% of {sat['share_at_least_half']}/{sat['n']}"
            f" fences (median longest-holder share {100 * sat['median_share']:.0f}%);"
            f" idle tail after the last release median {fmt_s(sat['tail_median_s'])}"
            f" max {fmt_s(sat['tail_max_s'])}")


def holder_span_tail(spans: dict | None, long_s: float = LONG_HOLDER_S) -> dict | None:
    """Summarize cap verdicts and the fence seconds occupied by long holders."""
    if not spans or not spans.get("fences"):
        return None
    rows = [row for fence in spans["fences"] for row in fence["wakes"]]
    if not rows:
        return None
    long_rows = [row for row in rows if row["span_s"] >= long_s]
    timeouts = [row for row in long_rows if row.get("outcome") == "timeout"]
    causes = Counter(holder_cause(row) for row in timeouts)
    yielded = sum(row.get("outcome") == "yielded" for row in long_rows)
    return {"n": len(rows), "max_span": max(row["span_s"] for row in rows),
            "over_cap": sum(row.get("over_cap") is True for row in rows),
            "cap_known": sum(row.get("over_cap") is not None for row in rows),
            "long_n": len(long_rows),
            "long_overlap": sum(row["overlap_s"] for row in long_rows),
            "total_overlap": sum(row["overlap_s"] for row in rows),
            "long_timeouts": len(timeouts),
            "long_no_output": causes["no output"],
            "long_hard_cap": causes["hard cap"],
            "long_silent_stall": causes["silent stall"],
            "long_other_timeout": causes["timeout"],
            "long_yielded": yielded,
            "long_unknown": len(long_rows) - len(timeouts) - yielded,
            "tail_holder": _tail_holder(spans["fences"]),
            "unmeasured": spans.get("unmeasured", 0)}


def holder_span_tail_line(tail: dict, long_s: float = LONG_HOLDER_S) -> str:
    """One bounded line: real cap escapes (beyond recording slack) and the long-holder share."""
    share = (f"{100 * tail['long_overlap'] / tail['total_overlap']:.0f}%"
             if tail["total_overlap"] > 0 else "UNKNOWN")
    unknown = (f"; {tail['unmeasured']} fence(s) UNKNOWN" if tail["unmeasured"] else "")
    cap_label = f"over cap+{CAP_RECORDING_SLACK_S:g}s"
    known = tail["cap_known"]
    cap = f"{tail['over_cap']}/{known} {cap_label}" if known else f"{cap_label} UNKNOWN"
    missing = tail["n"] - known
    if missing:
        cap += f" ({missing} holder{'s' if missing != 1 else ''} UNKNOWN)"
    base = (f"  fence-holder wake lengths: max {fmt_s(tail['max_span'])}, {cap};"
            f" {tail['long_n']}/{tail['n']} >={fmt_s(long_s)} gave"
            f" {fmt_s(tail['long_overlap'])} of {fmt_s(tail['total_overlap'])}"
            f" fence overlap ({share}){unknown}")
    _th = tail.get("tail_holder") or {}
    if _th.get("role"):
        _oc = f" {_th['outcome']}" if _th.get("outcome") else ""
        base += f"; newest fence waited last for {_th['role']} ({fmt_s(_th.get('span_s') or 0)}{_oc})"
    else:
        base += "; newest fence tail holder UNKNOWN"
    if not tail.get("long_n"):
        return base
    parts = [f"{tail['long_no_output']} no-output", f"{tail['long_hard_cap']} hard cap"]
    for count, label in ((tail.get("long_silent_stall"), "silent stall"),
                         (tail.get("long_other_timeout"), "other timeout")):
        if count:
            parts.append(f"{count} {label}")
    causes = (f"; {tail['long_timeouts']}/{tail['long_n']} long holders ended by engine timeout"
              f" ({', '.join(parts)})")
    if tail.get("long_yielded"):
        causes += f"; {tail['long_yielded']} yielded"
    if tail.get("long_unknown"):
        causes += f"; {tail['long_unknown']} UNKNOWN"
    return base + causes


def _holder_line(label: str, values: dict[str, float], limit: int = 4) -> str:
    """One bounded, descending line of holder seconds with each holder's share."""
    total = sum(values.values())
    top = sorted(values.items(), key=lambda item: (-item[1], item[0]))[:limit]
    parts = [f"{name} {int(seconds)}s ({100 * seconds / total:.0f}%)" for name, seconds in top]
    if len(values) > limit:
        parts.append(f"+{len(values) - limit} more")
    return f"  fence-holder wake-seconds by {label}: " + ", ".join(parts)

def recent_holder_lines(events: list[dict] | None, delivered: list[dict],
                        count: int = RECENT_N) -> list[str]:
    """Attribute fence holders of the newest deliveries, beside the whole-window figures.

    A window mean hides a changed regime: the whole-window holder mix stayed near one
    candidate while the newest fences were twice as long. Keep the same bounded lines
    for the newest deliveries so the next reader sees the current holder without
    replaying the ledger by hand. Missing paired spans stay UNKNOWN, never an empty mix.
    """
    newest = sorted(delivered, key=lambda r: r["created_at"])[-count:]
    if not newest:
        return ["  newest fence-holder attribution UNKNOWN (no delivery in window)"]
    holders = fence_holders(events, newest)
    if holders is None:
        return [f"  newest {len(newest)} fence-holder attribution UNKNOWN"
                " (no paired wake span covers a hold-wait)"]
    label = f"newest {len(newest)}"
    return [_holder_line(f"candidate ({label})", holders["by_candidate"]),
            _holder_line(f"role ({label})", holders["by_role"])]



def _check_at(record: dict) -> float | None:
    check = record.get("check")
    at = check.get("at") if isinstance(check, dict) else None
    return at if isinstance(at, (int, float)) else None


def summarize(rows: list[dict]) -> dict[str, dict[str, float]]:
    """Mean / p90 (nearest-rank) / max per stage over the window's rows; a stage with no sample is {}."""
    out: dict[str, dict[str, float]] = {}
    for key in ("check_s", "wake_wait_s", "drain_observe_s", "review_s", "checked_to_live_s"):
        values = sorted(v for v in (stages(r).get(key) for r in rows) if v is not None)
        if not values:
            out[key] = {}
            continue
        p90 = values[min(len(values) - 1, max(0, round(0.9 * len(values)) - 1))]
        out[key] = {"mean": sum(values) / len(values), "p90": p90, "max": values[-1], "n": float(len(values))}
    return out


def review_result_spans(home: Path, rows: list[dict]) -> list[tuple[float, str]]:
    """Seconds from delivery until a merged review result is retained, including errors.

    The release record's ``reviewed_at`` exists only for a merged reviewer verdict. The
    result file is written after the reviewer returns and again when its merge completes,
    so its mtime records successful and failed outcomes. Pending, malformed, mismatched,
    unreadable, or pre-delivery files remain UNKNOWN and never become zero.
    """
    spans = []
    for record in rows:
        identity = record.get("id")
        delivered = record.get("delivered_at")
        if (not isinstance(identity, str) or not identity
                or type(delivered) not in (int, float)):
            continue
        path = home / "work" / "reviews" / f"{identity}.result.json"
        try:
            result_file = json.loads(path.read_text(encoding="utf-8"))
            updated = path.stat().st_mtime
        except (OSError, ValueError):
            continue
        body = result_file.get("result") if isinstance(result_file, dict) else None
        if (not isinstance(result_file, dict) or result_file.get("id") != identity
                or result_file.get("merged") is not True or not isinstance(body, dict)):
            continue
        if "review" in body:
            kind = "review"
        elif "review_error" in body:
            kind = "error"
        else:
            continue
        if updated >= delivered:
            spans.append((updated - delivered, kind))
    return spans


def summarize_review_results(home: Path, rows: list[dict]) -> dict:
    spans = review_result_spans(home, rows)
    out = {}
    for kind in ("review", "error"):
        values = sorted(seconds for seconds, row_kind in spans if row_kind == kind)
        if not values:
            continue
        p90 = values[min(len(values) - 1, max(0, round(0.9 * len(values)) - 1))]
        out[kind] = {"mean": sum(values) / len(values), "p90": p90,
                     "max": values[-1], "n": len(values)}
    return out


def commit_log(repo: Path, revision_range: str) -> list[tuple[str, float, str]]:
    """(sha, commit_time, subject) of the range's commits, oldest first; empty when git cannot read."""
    code, out = git(repo, "log", "--reverse", "--format=%H;%ct;%s", revision_range)
    if code != 0:
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split(";", 2)
        if len(parts) == 3:
            try:
                rows.append((parts[0], float(parts[1]), parts[2]))
            except ValueError:
                continue
    return rows


def commit_waits(records: list[dict], repo: Path) -> list[float]:
    """Seconds each delivered promotion's commits waited from commit time to promotion start."""
    waits = []
    for record in records:
        previous = record.get("previous")
        if not previous or record.get("phase") != "delivered":
            continue
        for _sha, committed, _subject in commit_log(repo, f"{previous}..{record.get('sha')}"):
            waits.append(record["created_at"] - committed)
    return [w for w in waits if w >= 0]


def promotion_end(record: dict) -> float | None:
    """Best recorded end of a promotion's occupancy of the single path.

    Delivered and rolled-back runs carry their own end; runs that failed at check or during
    admission carry only ``check.at``, which is a lower bound on the release time. A run
    ending there may still have held the path after that stamp, so the split is conservative:
    it can read idle for a commit landing after a failed run's check, never busy for one
    landing outside every recorded span. A ``delivery-busy`` record is an admission refusal:
    it never acquired the path, and its check timestamp is not an occupancy end.
    """
    if record.get("phase") == "delivery-busy":
        return None
    for key in ("delivered_at", "rollback_completed_at", "rollback_failed_at", "reviewed_at"):
        value = record.get(key)
        if type(value) in (int, float) and value > 0:
            return value
    check = record.get("check")
    if isinstance(check, dict) and type(check.get("at")) in (int, float):
        return check["at"]
    return None


def in_flight_spans(records: list[dict]) -> list[tuple[float, float]]:
    """Creation-to-end spans of promotions that occupied the single promote path.

    A run with no usable end timestamp contributes no span, so a commit after its creation
    can read idle; the report's in-flight line names such runs separately.
    """
    spans = []
    for record in records:
        start, end = record.get("created_at"), promotion_end(record)
        if type(start) in (int, float) and type(end) in (int, float) and 0 < start <= end:
            spans.append((start, end))
    return spans


def commit_wait_regimes(delivered: list[dict], records: list[dict], repo: Path) -> dict | None:
    """Per-commit wait split by what the single promote path was doing when the commit landed.

    A commit that arrives while the single promote path is occupied cannot join that
    promotion's snapshot; it waits for the run to finish and then for the next cadence
    tick. A commit landing with no run in flight whose delivery start comes after a failed
    or refused attempt waits for delivery retry, not for the tick: the 2026-12-17 retry
    gap left commits read as an idle cadence for hours when check failures kept ending the
    occupancy spans. A commit that crosses neither waits only for the tick and the settle
    bound. ``records`` is the whole readable history, so a run that began before the
    reporting window still counts as occupying the path. Returns None when no commit
    wait can be measured, never a zero share.
    """
    spans = in_flight_spans(records)
    attempts = sorted(
        record["created_at"] for record in records
        if isinstance(record, dict) and record.get("phase") != "delivered"
        and type(record.get("created_at")) in (int, float)
    )
    buckets: dict[str, list[float]] = {"busy": [], "retry": [], "idle": []}
    for record in delivered:
        previous = record.get("previous")
        if not previous or record.get("phase") != "delivered":
            continue
        for _sha, committed, _subject in commit_log(repo, f"{previous}..{record.get('sha')}"):
            wait = record["created_at"] - committed
            if wait < 0:
                continue
            if any(start < committed < end for start, end in spans):
                key = "busy"
            elif (index := bisect_right(attempts, committed)) < len(attempts) \
                    and attempts[index] < record["created_at"]:
                key = "retry"
            else:
                key = "idle"
            buckets[key].append(wait)
    if not any(buckets.values()):
        return None
    return {key: {"n": len(values), "mean": sum(values) / len(values) if values else None}
            for key, values in buckets.items()}


def commit_wait_regime_line(regimes: dict) -> str:
    """One readable line naming all three shares; a bucket with no samples reads UNKNOWN."""
    total = sum(bucket["n"] for bucket in regimes.values())
    parts = []
    for key, label in (("busy", "busy queue"), ("retry", "retry after failed attempt"),
                       ("idle", "idle cadence")):
        bucket = regimes[key]
        mean = fmt_s(bucket["mean"]) if bucket["mean"] is not None else "UNKNOWN"
        parts.append(f"{label} {bucket['n']}/{total} mean {mean}")
    return "commit -> start split: " + "  ".join(parts)



def promotion_gaps(records: list[dict]) -> list[float]:
    """Seconds from one delivered promotion's finish to the next promotion's start.

    Pair delivered records in start order. Any intervening attempts fall inside the
    interval. A torn finish timestamp contributes no sample.
    """
    delivered = sorted((r for r in records if r.get("phase") == "delivered"),
                       key=lambda r: r["created_at"])
    gaps = []
    for before, after in zip(delivered, delivered[1:]):
        end = before.get("delivered_at")
        if not isinstance(end, (int, float)) or isinstance(end, bool):
            continue
        gap = after["created_at"] - end
        if gap >= 0:
            gaps.append(gap)
    return gaps


def pin_sha(home: Path) -> str | None:
    try:
        target = Path(os.readlink(home / "runtime" / "current"))
        return target.name
    except OSError:
        return None


def commit_on_pin(repo: Path, sha: object, pin: str | None) -> bool:
    """Whether a promotion's commit is already contained in the pin.

    An activation whose commit is on the pin cannot still be running: a later
    promotion carried that commit to the pin while this record kept its
    non-terminal phase (2026-11-30: a 23:14:34Z `activating` record for 5a91b210
    read as live two hours after the pin moved to b4197cab). Git failure or no
    pin reads False, so unavailable ancestry never turns a live run into an
    abandoned one. A missing checkout is the ordinary unit-test stand-in and
    takes the same conservative path.
    """
    if not isinstance(sha, str) or not sha or not pin or not repo.exists():
        return False
    code, _ = git(repo, "merge-base", "--is-ancestor", sha, pin)
    return code == 0


def fmt_s(seconds: float | None) -> str:
    if seconds is None:
        return "UNKNOWN"
    return f"{int(seconds // 60)}m{int(seconds % 60):02d}s"


def fmt_ts(epoch: float | None) -> str:
    """Format a record timestamp, with UNKNOWN for invalid or unrepresentable epochs."""
    if type(epoch) not in (int, float) or not 0 < epoch < float("inf"):
        return "UNKNOWN"
    try:
        utc = time.gmtime(epoch)
    except (OverflowError, OSError):
        return "UNKNOWN"
    return time.strftime("%m-%d %H:%M:%SZ", utc)


def windowed(records: list[dict], window_s: float, now: float) -> list[dict]:
    """Promotion records created inside the window; both output modes share this filter."""
    return [r for r in records if now - r["created_at"] <= window_s]


def load_requests(home: Path) -> tuple[list[dict], int]:
    """Delivery request rows, and how many request files could not be read.

    The queue writes ``work/delivery-requests/<id>.json``; a torn or malformed file counts
    as unreadable, never as absent.
    """
    rows, unreadable = [], 0
    for path in sorted((home / "work" / "delivery-requests").glob("*.json")):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable += 1
            continue
        if not isinstance(row, dict) or not isinstance(row.get("spec"), dict) \
                or not isinstance(row.get("state"), str):
            unreadable += 1
            continue
        rows.append(row)
    return rows, unreadable


def owed_requests(rows: list[dict], repo: Path, pin: str | None) -> dict[str, list[dict]] | None:
    """Failed requests whose target commit is not contained in the pin, plus queued ones.

    A request is bound to the pin its wake started from, so a promotion that moved the pin
    before admission refuses it with a stale-previous error. Most such refusals are
    harmless: the change is already live as an ancestor of the installed pin. The rest are
    real backlog, and a still-queued request is a pending effect, not backlog -- but only
    while its ``previous`` is the installed pin, since the consumer refuses any other
    binding as stale. A queued row bound elsewhere is split by the same ancestry test:
    ``live`` when its target is already contained in the pin (nothing left to do), else
    ``superseded`` (never admitted; its owner must re-enqueue over the current pin). A row
    that carries a ``reconciliation`` was already dispositioned by a named resolver; its
    failure is preserved evidence, not owed work.

    Ancestry is the only test: a change whose content reached main by another commit
    (a re-applied or squashed history) reads as owed here even when it is live. Over-
    reporting is the safe direction; the row's sha and subject are the evidence to check.

    None when there is no pin or the checkout cannot answer ancestry: without a pin every
    refusal would look owed, so it stays UNKNOWN.
    """
    if not pin or not repo.exists():
        return None
    out: dict[str, list[dict]] = {"owed": [], "queued": [], "superseded": [], "live": []}
    for row in rows:
        sha = row["spec"].get("sha")
        if row["state"] == "queued":
            # The consumer admits a request only while ``previous`` is the installed pin
            # (delivery_requests._StalePrevious). A queued row bound to another pin will
            # never be admitted; ancestry decides whether anything is still owed.
            if row["spec"].get("previous") == pin:
                out["queued"].append(row)
            elif not isinstance(sha, str) or not sha:
                out["superseded"].append(row)
            else:
                code, _ = git(repo, "merge-base", "--is-ancestor", sha, pin)
                if code == 0:
                    out["live"].append(row)
                elif code == 1:
                    out["superseded"].append(row)
                else:
                    return None
        elif row["state"] == "failed" and not row.get("reconciliation"):
            if not isinstance(sha, str) or not sha:
                continue
            code, _ = git(repo, "merge-base", "--is-ancestor", sha, pin)
            if code == 1:
                out["owed"].append(row)
            elif code != 0:
                return None
    return out


def owed_owner_line(backlog: list[dict], now: float, limit: int = 4) -> str | None:
    """Owed requests grouped by role, oldest first, with each owner's count and oldest wait.

    The backlog is per-owner work: only that role can re-enqueue over the current pin, so a
    reader needs to know who is owed and for how long, not just one sha-sorted sample. A row
    with no ``created_at`` contributes a count but no wait, and the line says how many waits
    are UNKNOWN rather than printing a zero. None when nothing is owed.
    """
    groups: dict[str, list[float | None]] = {}
    for row in backlog:
        at = row.get("created_at")
        groups.setdefault(str(row.get("role") or "?"), []).append(
            at if type(at) in (int, float) else None)
    if not groups:
        return None
    ranked = []
    for role, stamps in groups.items():
        known = [s for s in stamps if s is not None]
        ranked.append((role, len(stamps), min(known) if known else None,
                       len(stamps) - len(known)))
    ranked.sort(key=lambda item: (item[2] is None, item[2] or 0.0, item[0]))
    parts = []
    for role, count, oldest, unknown in ranked[:limit]:
        age = f"oldest {fmt_s(now - oldest)}" if oldest is not None else "oldest UNKNOWN"
        parts.append(f"{role} {count} ({age})")
    if len(ranked) > limit:
        parts.append(f"+{len(ranked) - limit} more roles")
    missing = sum(item[3] for item in ranked)
    return ("  owed by owner: " + ", ".join(parts)
            + (f"; {missing} row(s) UNKNOWN age" if missing else ""))

def rebind_spans(backlog: list[dict], repo: Path, pin: str | None) -> dict | None:
    """How far each owed target is from the pin, so a reader knows a rebind is not one commit.

    A request is bound to the pin its wake started from; re-enqueuing over the current pin
    therefore delivers a tree that is ``ahead`` commits newer than the pin but ``behind``
    every commit the pin gained since. A target one commit ahead is a trivial rebind; one
    thousands ahead carries thousands of unrelated commits, and its owner must decide
    whether to re-enqueue it, re-do only its paths, or reconcile it as superseded.
    Counts are per distinct target sha, deduplicated across request rows. A target with no
    merge-base with the pin is counted ``unrelated`` instead: its whole history would
    otherwise read as "ahead" commits, which is not rebind work.

    None when there is no pin, the backlog is empty, or git cannot answer for one related
    target: a partial distribution would look complete.
    """
    if not pin or not backlog:
        return None
    shas = sorted({row["spec"].get("sha") for row in backlog
                   if isinstance(row["spec"].get("sha"), str) and row["spec"]["sha"]})
    if not shas:
        return None
    aheads, behinds, unrelated = [], [], 0
    for sha in shas:
        # A shallow or squashed checkout can leave a target with no common ancestor at
        # all. `rev-list pin..sha` then counts the target's whole history as "ahead",
        # which reads like a normal rebind backlog. Count it apart instead.
        base = git(repo, "merge-base", pin, sha)[0]
        if base == 1:
            unrelated += 1
            continue
        if base != 0:
            return None
        code, ahead = git(repo, "rev-list", "--count", f"{pin}..{sha}")
        if code != 0 or not ahead.strip().isdigit():
            return None
        code, behind = git(repo, "rev-list", "--count", f"{sha}..{pin}")
        if code != 0 or not behind.strip().isdigit():
            return None
        aheads.append(int(ahead))
        behinds.append(int(behind))
    if not aheads:
        return {"targets": len(shas), "unrelated": unrelated}
    return {"targets": len(shas), "unrelated": unrelated,
            "ahead_min": min(aheads), "ahead_max": max(aheads),
            "behind_min": min(behinds), "behind_max": max(behinds),
            "trivial": sum(1 for a in aheads if a <= 1)}


def rebind_span_line(spans: dict) -> str:
    """One line: the smallest and largest target spans and how many are a one-commit rebind.

    A target with no merge-base is named apart: its "ahead" count would be its whole
    history, not rebind work, so it never enters the range.
    """
    unrelated = spans.get("unrelated", 0)
    apart = f"; {unrelated} unrelated to the pin (no merge-base, not a rebind)" if unrelated else ""
    if "ahead_min" not in spans:
        return f"  owed targets vs pin: {spans['targets']} distinct{apart}"
    ahead = (f"{spans['ahead_min']}" if spans["ahead_min"] == spans["ahead_max"]
             else f"{spans['ahead_min']}-{spans['ahead_max']}")
    behind = (f"{spans['behind_min']}" if spans["behind_min"] == spans["behind_max"]
              else f"{spans['behind_min']}-{spans['behind_max']}")
    return (f"  owed targets vs pin: {spans['targets']} distinct, ahead {ahead} commit(s),"
            f" behind {behind}; {spans['trivial']} within one commit of the pin{apart}")



def wrong_pin_failures(recoveries: list[dict]) -> dict[str, int] | None:
    """Wrong-pin consumer failures by recorded phase, independent of rollback-probe outcome.

    The same cause is recorded ``rolled-back`` when its rollback probe succeeds and
    ``UNKNOWN`` when that probe fails. Counting by cause keeps both visible, so the
    gate redesign's revert criterion can be falsified. None with no recoveries keeps
    absence of failures UNKNOWN instead of a confident zero.
    """
    if not recoveries:
        return None
    rows = [r for r in recoveries if "wrong pin" in str(r.get("failure") or "").lower()]
    return {"total": len(rows),
            "rolled-back": sum(1 for r in rows if r.get("phase") == "rolled-back"),
            "unknown-phase": sum(1 for r in rows if r.get("phase") != "rolled-back")}


def render(home: Path, repo: Path, window_s: float, now: float, *, max_rows: int = MAX_ROWS) -> str:
    records, unreadable = load_records(home)
    lines = [f"Checked-to-live report  {time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime(now))}",
             f"window: last {int(window_s // 3600)} h of promotions; pin: {pin_sha(home) or 'UNKNOWN'}"]
    if not records:
        lines.append("UNKNOWN: no readable promotion records under work/releases")
        return "\n".join(lines)
    window = windowed(records, window_s, now)
    delivered = [r for r in window if r.get("phase") == "delivered"]
    recoveries = [r for r in window if r.get("phase") in ("UNKNOWN", "rolled-back")]
    busy = [r for r in window if r.get("phase") == "delivery-busy"]
    lines.append(f"promotions in window: {len(window)} delivered {len(delivered)} "
                 f"rolled-back/UNKNOWN {len(recoveries)} delivery-busy {len(busy)}")
    s = summarize(delivered)
    for key, label in (("commit_wait_s", "commit -> promotion start"),
                       ("check_s", "check stage (created -> check done)"),
                       ("wake_wait_s", "waiting for wakes (fence)"),
                       ("drain_observe_s", "drain + functional observation"),
                       ("review_s", "review after delivery"),
                       ("checked_to_live_s", "checked-to-live total (created -> delivered)")):
        if key == "commit_wait_s":
            waits = commit_waits(delivered, repo)
            row = {"mean": sum(waits) / len(waits), "p90": sorted(waits)[max(0, round(0.9 * len(waits)) - 1)],
                   "max": max(waits), "n": float(len(waits))} if waits else {}
        else:
            row = s.get(key, {})
        if row:
            lines.append(f"  {label:36s} mean {fmt_s(row['mean']):>9s}  p90 {fmt_s(row['p90']):>9s}"
                         f"  max {fmt_s(row['max']):>9s}  (n={int(row['n'])})")
        else:
            lines.append(f"  {label:36s} UNKNOWN (no record in the window carries both timestamps)")
        if key == "review_s":
            result_rows = summarize_review_results(home, delivered)
            for kind, label in (("review", "successful review result"),
                                ("error", "review error result")):
                result_row = result_rows.get(kind)
                if result_row:
                    lines.append(f"  {label:36s} mean {fmt_s(result_row['mean']):>9s}"
                                 f"  p90 {fmt_s(result_row['p90']):>9s}  max {fmt_s(result_row['max']):>9s}"
                                 f"  (n={result_row['n']}; latest recorded result)")
                else:
                    lines.append(f"  {label:36s} UNKNOWN (no paired merged {kind} result)")
    lines.append("  " + recent_stages(delivered))
    regimes = commit_wait_regimes(delivered, records, repo)
    lines.append("  " + (commit_wait_regime_line(regimes) if regimes else
                         "commit -> start split: UNKNOWN (no measurable commit wait)"))
    gaps = promotion_gaps(delivered)
    gap_label = "delivered finish -> next delivered start"
    if gaps:
        ordered = sorted(gaps)
        p90 = ordered[min(len(ordered) - 1, max(0, round(0.9 * len(ordered)) - 1))]
        lines.append(f"  {gap_label} mean {fmt_s(sum(gaps) / len(gaps)):>9s}"
                     f"  p90 {fmt_s(p90):>9s}  max {fmt_s(ordered[-1]):>9s}  (n={len(gaps)})")
    else:
        lines.append(f"  {gap_label}  UNKNOWN (no paired delivered records)")
    modes = fence_modes(delivered)
    measured = sum(len(v) for v in modes.values())
    if measured:
        quiet, polled, hold = modes["quiet"], modes["polled"], modes["hold"]
        polled_mean = f" mean {fmt_s(sum(polled) / len(polled))}" if polled else ""
        hold_stats = (f" mean {fmt_s(sum(hold) / len(hold))} max {fmt_s(max(hold))}"
                      if hold else "")
        patiences = sorted({quiet_poll_s(r) for r in delivered
                            if stages(r)["wake_wait_s"] is not None})
        patience_text = (f"{patiences[0]:g}s" if len(patiences) == 1
                         else f"{patiences[0]:g}-{patiences[-1]:g}s")
        lines.append(f"  fence modes: {len(quiet)}/{measured} quiet gaps (<1s),"
                     f" {len(polled)} polled (gap inside quiet poll{polled_mean}),"
                     f" {len(hold)} hold-waits (hold written{hold_stats})")
        lines.append(f"  quiet poll patience {patience_text} from promotion records;"
                     " hold-waits then wait for a running wake to release the shared dispatch lock")
        boundary = _wake_boundary()
        events = boundary.load_events(home)
        if events is None:
            lines.append("  hold-wait/wake overlap UNKNOWN (routing ledger unreadable)")
        else:
            intervals = boundary.wake_intervals(events)
            starts = list(boundary.first_wake_starts(events).values())
            # A fence with no interval inside it cannot show zero wake overlap: the ledger may
            # simply have stopped recording before that fence. Require positive per-fence
            # evidence for coverage, and expose fences we cannot measure instead of folding
            # them in as zero. A recorded select establishes a start even without an outcome.
            hold_windows: list[tuple[float, float]] = []
            ledger_evidenced: list[tuple[float, float, float]] = []
            overlap: list[float] = []
            uncovered = torn = 0
            for rec in delivered:
                fence = stages(rec)["wake_wait_s"]
                if fence is None:
                    continue
                patience = effective_patience_s(rec)
                if fence < patience:
                    continue
                ws, ac = rec.get("waiting_since"), rec.get("activation_started_at")
                if not (isinstance(ws, (int, float)) and isinstance(ac, (int, float))):
                    continue
                hold_windows.append((ws, ac))
                value = boundary.interval_coverage(intervals, ws, ac)
                has_overlap = value is not None and value > 0
                if value is None:
                    torn += 1
                elif has_overlap:
                    overlap.append(value)
                else:
                    uncovered += 1
                if has_overlap or any(ws <= start < ac for start in starts):
                    ledger_evidenced.append((ws, ac, patience))
            unevidenced = uncovered + torn
            if not hold_windows:
                lines.append("  hold-wait/wake overlap UNKNOWN (no paired wake intervals)")
            elif not overlap:
                lines.append("  hold-wait/wake overlap UNKNOWN (no wake interval covers a measured fence)")
                lines.append(f"  {unevidenced} of {len(hold_windows)} hold-wait fences had no ledger"
                             f" interval inside ({torn} torn); excluded, not read as zero")
            else:
                count = f"{len(overlap)}/{len(hold_windows)}" if unevidenced else str(len(overlap))
                lines.append(f"  hold-wait/wake overlap: {count} hold-waits,"
                             f" mean {100 * sum(overlap) / len(overlap):.1f}% of each fence"
                             " covered by a running wake")
                if unevidenced:
                    lines.append(f"  {unevidenced} hold-wait fence(s) UNKNOWN: no wake interval inside"
                                 f" ({torn} torn), excluded from the overlap mean")
            no_ledger = len(hold_windows) - len(ledger_evidenced)
            poll = poll_wake_starts(delivered, starts, ledger_evidenced)
            if poll is not None:
                suffix = (f"; {no_ledger} fence(s) UNKNOWN (no ledger interval or start inside), excluded"
                          if no_ledger else "")
                lines.append(f"  recorded wake starts in the quiet poll ({patience_text}):"
                             f" mean {poll['poll_mean']:.2f}/hold-wait (max {poll['poll_max']}),"
                             f" {poll['with_poll_start']}/{poll['holds']} fences had >=1;"
                             f" after hold {poll['after_mean']:.2f}{suffix}")
            elif hold_windows:
                lines.append("  wake starts in the quiet poll UNKNOWN (same missing ledger evidence)")
            holders = fence_holders(events, delivered)
            if holders is None:
                lines.append("  fence-holder attribution UNKNOWN (no paired wake span covers a hold-wait)")
            else:
                lines.append(_holder_line("candidate", holders["by_candidate"]))
                lines.append(_holder_line("role", holders["by_role"]))
                lines.append(_holder_line(f"holder origin ({patience_text} patience)",
                                          holders["by_origin"], limit=3))
                lines.append(_holder_line("holder end", holders["by_end"], limit=3))
                d = holders["distinct"]
                lines.append(f"  distinct wakes per hold-wait fence: mean {sum(d) / len(d):.1f}"
                             f" (max {max(d)}), {len(d)} fences")
            lines.extend(recent_holder_lines(events, delivered))
            spans = fence_wake_spans(events, delivered)
            if spans is not None and spans["fences"]:
                rows = [row for fence in spans["fences"] for row in fence["wakes"]]
                unknown = (f"; {spans['unmeasured']} fence(s) UNKNOWN (no paired wake span)"
                           if spans["unmeasured"] else "")
                if rows:
                    full = sum(row["span_s"] for row in rows) / len(rows)
                    clipped = sum(row["overlap_s"] for row in rows) / len(rows)
                    lines.append(f"  fence wake spans: mean full {fmt_s(full)} vs clipped"
                                 f" {fmt_s(clipped)} per holder, {len(rows)} holders in"
                                 f" {len(spans['fences'])} fences{unknown}")
                tail = holder_span_tail(spans)
                if tail is not None:
                    lines.append(holder_span_tail_line(tail))
                lines.append(fence_saturation_line(fence_saturation(spans["fences"])))
    # Recoveries are per-record rows; cap them (newest first) and name the omission, so a
    # bad window cannot push the waiting/owed/in-flight tail below the pane. The summary
    # counts below still cover every recovery.
    rollback_done, rollback_probe_failed = [], []
    shown_ids = {id(r) for r in sorted(recoveries, key=lambda r: r.get("created_at") or 0.0, reverse=True)[:6]}
    for record in recoveries:
        sha = record.get("sha", "?")[:8]
        completed = record.get("phase") == "rolled-back"
        revert_started = record.get("revert_started_at")
        show = id(record) in shown_ids
        if not completed and type(revert_started) in (int, float) and 0 < revert_started < float("inf"):
            if show:
                detail = str(record.get("revert_error") or "")[:160]
                line = f"  UNKNOWN (explicit revert failed) {sha} after {fmt_ts(revert_started)}"
                lines.append(f"{line} — {detail}" if detail else line)
            continue

        probe = record.get("rollback_probe")
        probe_code = probe.get("code") if isinstance(probe, dict) else None
        detail = record.get("failure") or "UNKNOWN"
        samples = None
        if completed:
            label, outcome = "rolled back", "completed"
            samples = rollback_done
        elif record.get("rollback_error"):
            label, outcome = "UNKNOWN (rollback restore failed)", "restore failed"
            detail = record["rollback_error"]
        elif type(probe_code) is int and probe_code != 0:
            label, outcome = "UNKNOWN (rollback probe failed)", "probe failed"
            samples = rollback_probe_failed
        else:
            label, outcome = "UNKNOWN (recovery stage unrecorded)", "failed"
        activated = fmt_ts(record.get("activation_started_at"))
        if show:
            lines.append(f"  {label} {sha} after {activated} — {str(detail)[:160]}")
        start = record.get("rollback_at")
        end = record.get("rollback_completed_at" if completed else "rollback_failed_at")
        if type(start) in (int, float) and type(end) in (int, float) and 0 < start <= end < float("inf"):
            elapsed = end - start
            if show:
                lines.append(f"    rollback {fmt_s(elapsed)} ({outcome})")
            if samples is not None:
                samples.append(elapsed)
        elif show:
            lines.append("    rollback duration UNKNOWN (missing or invalid timestamps)")
    if len(recoveries) > 6:
        lines.append(f"  +{len(recoveries) - 6} more recoveries not shown (newest 6 above)")
    wrong = wrong_pin_failures(recoveries)
    if unreadable:
        lines.append("  wrong-pin consumer failures in window: UNKNOWN"
                     f" (unreadable promotion records: {unreadable})")
    if wrong is not None and (not unreadable or wrong["total"]):
        label = "    observed wrong-pin consumer failures" if unreadable else "  wrong-pin consumer failures in window"
        lines.append(f"{label}: {wrong['total']}"
                     f" (rolled back {wrong['rolled-back']}, UNKNOWN phase {wrong['unknown-phase']})")
    for label, times in (("completed rollback", rollback_done),
                         ("failed-probe rollback", rollback_probe_failed)):
        if times:
            lines.append(f"  {label} time mean {fmt_s(sum(times) / len(times))}"
                         f" max {fmt_s(max(times))}  (n={len(times)})")
    if busy:
        newest_busy = max(busy, key=lambda r: r["created_at"])
        lines.append(f"  no-effect delivery-busy refusal (newest): {str(newest_busy.get('sha', '?'))[:8]}"
                     f" launched {fmt_ts(newest_busy.get('created_at'))}"
                     " — admission was held, no pin byte switched")
    pin = pin_sha(home)
    if pin:
        waiting = commit_log(repo, f"{pin}..HEAD")

    else:
        waiting = []
    if pin is None:
        lines.append("UNKNOWN: no pin to measure the waiting commits against")
    elif waiting:
        oldest = waiting[0]
        lines.append(f"oldest checked fix still waiting: {oldest[0][:8]} \"{oldest[2]}\" committed"
                     f" {fmt_ts(oldest[1])}, aged {fmt_s(now - oldest[1])}; {len(waiting)} commit(s) on HEAD"
                     " not on the pin")
    else:
        lines.append("no checked fix is waiting: the pin is at HEAD")
    requests, unreadable_requests = load_requests(home)
    owed = owed_requests(requests, repo, pin)
    if unreadable_requests:
        lines.append("  delivery requests: UNKNOWN"
                     f" (unreadable request files: {unreadable_requests})")
    if owed is None:
        lines.append("  delivery requests owed: UNKNOWN (no pin or checkout to check ancestry)")
    else:
        backlog = sorted(owed["owed"], key=lambda r: r["spec"].get("sha") or "")
        lines.append(f"  delivery requests owed (failed, target not on the pin): {len(backlog)}"
                     + ("" if backlog else "  every failed request's change is already live"))
        by_owner = owed_owner_line(backlog, now)
        if by_owner:
            lines.append(by_owner)
        spans = rebind_spans(backlog, repo, pin)
        if spans:
            lines.append(rebind_span_line(spans))
        # The count is the backlog; the rows are a bounded sample, so say what is cut.
        shown = backlog[:4]
        for row in shown:
            lines.append(f"    {str(row['spec'].get('sha', '?'))[:8]} {row.get('role') or '?'}"
                         f" prev {str(row['spec'].get('previous', '?'))[:8]}"
                         f" {str(row.get('error') or '')[:80]}")
        if len(backlog) > len(shown):
            lines.append(f"    +{len(backlog) - len(shown)} more owed"
                         " (one row per request under SITE_HOME/work/delivery-requests)")
        # Per-request rows are capped like the owed sample above: the counts stay exact,
        # and the omission line names what was cut, instead of the tail falling off-pane.
        queued = sorted(owed["queued"], key=lambda r: r.get("created_at") or 0.0)
        for row in queued[:3]:
            lines.append(f"  delivery request queued: {str(row['spec'].get('sha', '?'))[:8]}"
                         f" {row.get('role') or '?'} since {fmt_ts(row.get('created_at'))}")
        if len(queued) > 3:
            lines.append(f"  +{len(queued) - 3} more queued (first 3 above)")
        superseded = sorted(owed["superseded"], key=lambda r: r.get("created_at") or 0.0)
        for row in superseded[:3]:
            lines.append(f"  delivery request superseded (queued over another pin, never admitted;"
                         f" target not on the pin):"
                         f" {str(row['spec'].get('sha', '?'))[:8]} {row.get('role') or '?'}"
                         f" prev {str(row['spec'].get('previous', '?'))[:8]}"
                         f" since {fmt_ts(row.get('created_at'))}")
        if len(superseded) > 3:
            lines.append(f"  +{len(superseded) - 3} more superseded (first 3 above)")
        live_rows = sorted(owed["live"], key=lambda r: r.get("created_at") or 0.0)
        for row in live_rows[:3]:
            lines.append(f"  delivery request queued over another pin but already live"
                         f" (target on the pin):"
                         f" {str(row['spec'].get('sha', '?'))[:8]} {row.get('role') or '?'}"
                         f" since {fmt_ts(row.get('created_at'))}")
        if len(live_rows) > 3:
            lines.append(f"  +{len(live_rows) - 3} more already live (first 3 above)")
    in_flight = [r for r in records if r.get("phase") in ("checking", "waiting-for-wakes", "activating",
                                                          "review", "applying")]
    if in_flight:
        live = [r for r in in_flight
                if now - r["created_at"] <= LIVE_MAX_AGE_S
                and not commit_on_pin(repo, r.get("sha"), pin)]
        if live:
            newest = max(live, key=lambda r: r["created_at"])
            lines.append(f"in flight: {newest.get('sha', '?')[:8]} phase {newest['phase']}"
                         f" since {fmt_ts(newest.get('created_at'))} for this promotion"
                         f" (activation is held until wakes end)")
        else:
            newest = max(in_flight, key=lambda r: r["created_at"])
            sha = str(newest.get("sha", "?"))[:8]
            lines.append("in flight: none")
            if commit_on_pin(repo, newest.get("sha"), pin):
                lines.append(f"  abandoned: {sha} phase {newest['phase']}"
                             f" since {fmt_ts(newest.get('created_at'))}; its commit is already on"
                             " the pin, so a later promotion carried it and this record never finished")
            else:
                lines.append(f"  abandoned: {sha} phase {newest['phase']}"
                             f" since {fmt_ts(newest.get('created_at'))}, older than"
                             f" {int(LIVE_MAX_AGE_S // 60)} min — a promote that died without finishing"
                             " is not trusted as live")
    return fit(lines, max_rows)


def fit(lines: list[str], max_rows: int = MAX_ROWS) -> str:
    """Join report lines inside the pane: at most ``max_rows`` rows by ``MAX_COLS``.

    The tail carries the waiting/owed/in-flight verdict and is never the line that
    silently falls off (2026-12-12: the live report ran 50 rows, and a head-only cut
    would have dropped ``in flight:``). When the report overflows, keep the head and
    the tail around one line naming how many middle lines were cut -- the fence and
    holder diagnostics in between. Widths are clipped like ``house_view``.
    """
    # Wrap long diagnostics onto continuation rows instead of clipping them: a clipped
    # holder line can cut its verdict mid-sentence. Short lines stay untouched.
    rows: list[str] = []
    for row in lines:
        if len(row) <= MAX_COLS:
            rows.append(row)
        else:
            rows.extend(textwrap.wrap(row, width=MAX_COLS, subsequent_indent="    ",
                                      break_long_words=False, break_on_hyphens=False))
    if len(rows) <= max_rows:
        return "\n".join(rows)
    tail_n = min(10, max_rows - 2)
    head_n = max_rows - 1 - tail_n
    cut = len(rows) - head_n - tail_n
    note = f"  ... {cut} more lines cut to fit the pane (fence/holder diagnostics above;"
    note += " waiting, owed and in-flight lines are below)"
    kept = rows[:head_n] + [note[:MAX_COLS]] + rows[-tail_n:]
    return "\n".join(kept)


REDRAW_EVERY_S = 60  # matches the old window-command sleep; the loop redraws in place


def _malloc_trim() -> bool:
    """Hand the allocator's retained arena back after a redraw.

    One render peaks at ~750 MB and glibc keeps ~700 MB of it resident with
    no Python object holding it (gc plateaued over ten renders; malloc_trim(0)
    dropped RSS to 221 MB). The pane idles between redraws inside
    mishe-plants.slice, so that retained arena counts against the wakes'
    shared high mark for nothing. Returns whether a trim ran; never raises,
    because a redraw must not die over an optional cleanup.
    """
    try:
        import ctypes
        import ctypes.util
        path = ctypes.util.find_library("c")
        if not path:
            return False
        libc = ctypes.CDLL(path)
        trim = libc.malloc_trim
    except (AttributeError, ImportError, OSError):
        return False
    try:
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def report(args) -> int:
    """Print one report and return its exit code. The loop and the print-once
    paths share this so a probe copy proves exactly what the loop runs."""
    if args.fence_spans_json:
        now = time.time()
        records, _ = load_records(args.home)
        delivered = [r for r in windowed(records, args.window, now)
                     if r.get("phase") == "delivered"]
        spans = fence_wake_spans(_wake_boundary().load_events(args.home), delivered)
        print(json.dumps({"generated_at": now, "window_s": args.window,
                          "pin": pin_sha(args.home), "spans": spans}, sort_keys=True))
        return 0
    print(render(args.home, args.repo, args.window, time.time()))
    return 0


def _loaded_release_root(home: Path) -> Path | None:
    """The site release this process was loaded from, or None for a checkout run."""
    try:
        releases = (home / "releases").resolve()
        rel = Path(__file__).resolve().relative_to(releases)
    except (OSError, RuntimeError, ValueError):
        return None
    parts = rel.parts
    if len(parts) >= 3 and parts[1] == "tools":
        return releases / parts[0]
    return None


def _pin_release_dir(home: Path) -> Path | None:
    """The release `runtime/current` names under the site, or None when unreadable."""
    try:
        pin = (home / "runtime" / "current").resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return pin if pin.is_dir() else None


def _reload_target(home: Path) -> Path:
    """The copy this pane must stay current with: the pin copy for a
    release-loaded pane, its own file for a checkout run (a manual run is
    never silently moved onto the pin)."""
    if _loaded_release_root(home) is not None:
        pin = _pin_release_dir(home)
        if pin is not None:
            return pin / "tools" / "delivery_view.py"
    return Path(__file__).resolve()


def _own_stamp(home: Path) -> tuple | None:
    """Identity of the watched file; the path is part of it so a pin move onto
    a byte-identical copy still reads as a change."""
    target = _reload_target(home)
    try:
        return (str(target), target.stat().st_mtime_ns)
    except OSError:
        return None


def maybe_reexec(home: Path, stamp: tuple | None) -> tuple | None:
    """Re-run the current copy in place when the pin moved, after the new copy
    proves it starts; otherwise keep drawing and retry on the next redraw.

    Same rule as tools/wake_view.py and tools/map_view.py: a stale pane must
    heal itself instead of waiting for a mind to respawn it. The old shell-loop
    window command re-ran the same relative path from the pane's old cwd, so a
    delivery pane could sit on a superseded release until hand-respawned
    (2026-12-14 outer-pane-code RED). The exec chdirs to the copy's release
    root first, so the pane's cwd names the code it runs."""
    target = _reload_target(home)
    now = _own_stamp(home)
    if now is None or stamp is None or now == stamp:
        return stamp
    try:
        compile(target.read_text(), str(target), "exec")
    except (OSError, SyntaxError, ValueError):
        return stamp
    try:
        # Started the way the exec starts it — no arguments, stdout a pipe, so
        # the copy prints one report and exits instead of entering the loop.
        probe = subprocess.run(
            [sys.executable, str(target)],
            capture_output=True, text=True, timeout=60, cwd=str(target.parent.parent),
            env={**os.environ, "MISHE_TAUFTAUF_HOME": str(home)})
    except (OSError, subprocess.SubprocessError):
        return stamp
    if probe.returncode != 0 or not (probe.stdout.strip() or probe.stderr.strip()):
        return stamp
    sys.stdout.flush()
    try:
        os.chdir(target.parent.parent)
    except OSError:
        return stamp
    os.execv(sys.executable, [sys.executable, str(target), *sys.argv[1:]])
    return stamp  # unreachable; execv replaces this process


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=Path, default=DEFAULT_HOME, help="site home (default: env or .mishe-tauftauf)")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--window", type=float, default=DEFAULT_WINDOW_S, help="window in seconds")
    parser.add_argument("--fence-spans-json", action="store_true",
                        help="emit per-fence wake spans as JSON instead of the text report")
    parser.add_argument("--once", action="store_true",
                        help="print one report and exit (the default when stdout is not a tty)")
    args = parser.parse_args(argv)
    if args.once or args.fence_spans_json or not sys.stdout.isatty():
        return report(args)
    stamp = _own_stamp(args.home)
    while True:
        stamp = maybe_reexec(args.home, stamp)
        text = render(args.home, args.repo, args.window, time.time())
        sys.stdout.write("\x1b[2J\x1b[H" + text + "\n")
        sys.stdout.flush()
        del text
        _malloc_trim()
        time.sleep(REDRAW_EVERY_S)


if __name__ == "__main__":
    sys.exit(main())

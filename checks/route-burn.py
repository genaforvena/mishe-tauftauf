#!/usr/bin/env python3
"""Detector: one routing candidate repeatedly occupying whole engine slots without yielding.

``wake-waste`` reports the highest-ranked candidate in a rolling two-hour window, which reads the
plant's waste one incident at a time. A candidate that is cut at the engine's hard cap once every
few hours, over and over, looks like an unrelated stream of fortuitous discards to that window: the
12th hard cap on one candidate reads exactly like the 1st, and each one is alone in its window
while the ones before it have aged out.

Observed 2026-12-02 17:44Z, steward wake: ``omp:inkling-local/inkling-2-mini`` has 45 non-yield
outcomes across 109 wakes (41%). Every non-yield since 2026-11-30 09:18Z ended at the 4200 s hard
cap, roughly one every three hours, across every role (senses, pub, docs, system1, rust-plan,
steward, genome, operator). The 17:31:54Z rust-plan wake ran the full 4200 s, produced no commits
and no yield, and its stream tail shows seven ``handoff`` compactions and no length stop. That is
evidence of repeated context handoffs, not proof that the wake made no progress between them. Each
burn costs 2.4-6.3 MB of retained stream and a free ``max_parallel: 1`` slot that no other role can
use while it is held.

Reads the routing ledger and reports, per candidate, how many wakes were cut with no yield
compared with how many yielded, over ``--window`` (default 24 h). A candidate whose cut-to-yield
ratio exceeds ``--ratio`` and whose cut count reaches ``--min-cuts`` is that window's waste.

It also reports assistant prose and handoffs in readable cut-wake streams, plus claimed results,
artifacts, attributed commits and checks in readable per-wake work records. These are separate
observations: missing prose or work records do not establish that the wake made no progress, and
shared observed commits are not attributed results. The added detail does not change the RED decision.

A full-span count must use the same cut definition as the detector (:func:`is_cut`): an outcome
whose recorded ``cut`` is ``hard_cap``, ``soft_deadline`` or ``idle_gap`` (each spends the whole
wake slot at its ceiling), or, for older rows without that field, a reason containing ``hard cap``. In the retained ledger from 2026-11-26 through 2026-12-02, the candidate
had 112 outcomes: 29 hard-cap cuts, 56 yields, and 27 other outcomes. The earlier count of 56 cuts
misclassified the 56 yields. All 29 cut streams were readable; 28 wrote no assistant prose (median
**0** text characters per cut wake, with 48 assistant turns per wake at the median). All 56 yielded
streams wrote prose (median 1058 text characters and 46 assistant turns per wake). This is an
association between cut outcomes and absent assistant prose, not evidence that the cuts were
tool-only or made no progress. The RED reports recurring engine-slot burn; its cause remains unknown.

Exit: 0 GREEN, 2 RED (a candidate is burning slots), 3 UNKNOWN (the ledger or routes could not be read).

A candidate in ``routes.json``'s ``retired`` list is never selected (``engine_router.choose``
skips it), so its historical rows cannot recur: it is excluded from RED and named in the GREEN
text instead of holding the signal RED until its rows age out of the window. Unreadable or
invalid routes are UNKNOWN, never GREEN.

A candidate at half the ratio or more but below it is named in a ``near the cut-share threshold``
note: still GREEN (the ratio is the decision), but a route cut every couple of hours no longer reads
as if no candidate were burning. 2026-12-18: sensenova had 12 hard caps of 42 wakes (29% count,
39% of engine time) in 24 h and no signal named it. The timeout rule names the same half-ratio
band (``near the timeout-share threshold``) once the candidate clears the timeout minimum and the
outcome floor: without it, inkling-2-mini's 5 timeouts of 17 wakes (29%) were silent in route-burn
while wake-waste woke on each incident.
"""
from __future__ import annotations

import argparse
import calendar
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path


DEFAULT_WINDOW_S = 24 * 3600
DEFAULT_RATIO = 0.5
DEFAULT_MIN_CUTS = 3
DEFAULT_TIMEOUT_WINDOW_S = 7 * 24 * 3600
DEFAULT_TIMEOUT_MIN_OUTCOMES = 10
DEFAULT_TIMEOUT_MIN_TIMEOUTS = 5
TAIL_LINES = 30000
DEFAULT_TAIL_LINES = 8000
HARD_CAP_REASON = "hard cap"
#: Recorded cut kinds that spent the whole wake slot without a yield: the engine hard cap, the
#: soft deadline when no cap sits above it (engine_process cuts those as soft_deadline), and an
#: idle gap, which only fires past the soft deadline (idle_cut is called under now >= soft_at).
FULL_SLOT_CUTS = frozenset({"hard_cap", "soft_deadline", "idle_gap"})
STREAM_SUFFIX = ".prompt.out.jsonl"
TAIL_BYTES = 4_000_000
# A handoff is a threshold compaction that carries the wake's goal into a fresh context. Repeated
# handoffs with no prose describe a stream shape; they do not establish whether the wake made
# progress between handoffs.
HANDOFF_RE = re.compile(r'^\{"type":"auto_compaction_start".*"action":"handoff"')


def _tail_text(path):
    """A stream's tail as text: a burn costs 2.4-6.3 MB and the whole turn shape is at the end."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > TAIL_BYTES:
            fh.seek(size - TAIL_BYTES)
            raw = fh.read(TAIL_BYTES)
            first = raw.find(b"\n")
            raw = raw[first + 1:] if first >= 0 else b""
        else:
            raw = fh.read(TAIL_BYTES)
    return raw.decode("utf-8", "replace")


def decode_event(ev):
    """One parsed routing-ledger row in the check's shape, or None without a trusted timestamp."""
    try:
        at = calendar.timegm(time.strptime(ev["at"], "%Y-%m-%dT%H:%M:%SZ"))
        return {"event": ev["event"], "outcome": str(ev.get("outcome", "")), "reason": str(ev.get("reason", "")),
                "cut": ev.get("cut"), "role": ev.get("role", "?"), "key": ev.get("key", "?"),
                "wake": ev.get("wake", ""), "at": at,
                "local_startup": ev.get("local_startup") is True}
    except (ValueError, KeyError, TypeError):
        return None


def decode(line):
    """One routing-ledger outcome row, or None for a row with no trusted timestamp."""
    try:
        ev = json.loads(line)
        at = calendar.timegm(time.strptime(ev["at"], "%Y-%m-%dT%H:%M:%SZ"))
        return {"event": ev["event"], "outcome": str(ev.get("outcome", "")), "reason": str(ev.get("reason", "")),
                "cut": ev.get("cut"), "role": ev.get("role", "?"), "key": ev.get("key", "?"),
                "wake": ev.get("wake", ""), "at": at,
                "local_startup": ev.get("local_startup") is True}
    except (ValueError, KeyError, TypeError):
        return None


def is_cut(ev):
    """Whether one outcome row is a cut at the engine ceiling: a full slot spent without a yield.

    The ledger's ``cut`` field names the bound that ended the run, so it is the direct evidence.
    ``hard_cap``, ``soft_deadline`` and ``idle_gap`` spent the whole wake slot: a cap at or below
    the soft deadline is labelled the deadline cut (engine_process 22bf168f1), and an idle gap
    only fires past the soft deadline (engine_process: idle_cut is called under ``now >= soft_at``),
    so excluding them would drop full-deadline burns such as sensenova's 8 soft_deadline rows of
    2026-12-19 and the two 1800 s tokenrouter idle_gap rows of 2026-12-20 from the tally.
    Early cuts (first_output, stall, tool_wait_grace) are not slot burns. Rows written
    before the router recorded the field carry only free text; their reason containing the
    hard-cap literal is the fallback.
    """
    cut = ev.get("cut")
    return cut in FULL_SLOT_CUTS if cut else HARD_CAP_REASON in ev["reason"]

def _age_label(seconds):
    """Newest-burn age at the size a reader judges: minutes, then hours, then days.

    The timeout rule spans 7 days, so minute rendering reaches five digits
    (``10080 min ago``) and hides that a cluster is stale rather than live.
    Display only; no decision reads this label.
    """
    if seconds < 90 * 60:
        return f"{seconds / 60:.0f} min ago"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.1f}h ago"
    return f"{seconds / 86400:.1f}d ago"

def timeout_bound(ev):
    """Classify one timeout row by the bound that ended it.

    The ledger's ``cut`` field names the bound exactly when the row carries it (the router
    records ``EngineTimeout.cut``); historical rows keep the prose test below.
    ``first-output``: the engine saw no output at all before its first-output bound (the
    ledger says ``no first output``). ``hard-cap``: the run was cut at the engine ceiling.
    ``stall``: output had started but stopped growing (silent / no-output / tool-wait
    grace). ``other``: a timeout with no recognised bound, kept rather than guessed into a
    sharper class.
    """
    cut = ev.get("cut")
    if cut == "first_output":
        return "first-output"
    if cut == "hard_cap":
        return "hard-cap"
    if cut in ("stall", "idle_gap", "tool_wait_grace"):
        return "stall"
    reason = ev["reason"]
    if "no first output" in reason:
        return "first-output"
    if is_cut(ev):
        return "hard-cap"
    # ``silent 600s before the 1800s deadline (no live child)`` is the pre-deadline stall cut
    # (engine_process: _cut("stall", ...)); without this it read as an unrecognised bound.
    if "no output" in reason or "tool wait" in reason or ("silent" in reason and "deadline" in reason):
        return "stall"
    return "other"


# Grouping windows per bound, measured from the retained ledger (2026-12):
# stall ends from a common cut coincide within 4 s (2026-12-12 14:33Z), and
# the next cross-candidate stall gap in all history is 1467 s, so 60 s keeps
# the observed incident and closes the false groupings a 600 s window made.
# First-output ends spread over minutes as selects stagger (2026-12-12
# 14:27-14:35Z chains at 100-123 s gaps across four candidates), so that
# bound keeps 600 s; 300 s would keep the same observed grouping, 120 s none.
SHARED_TIMEOUT_CLUSTER_S_BY_BOUND = {"first-output": 600, "stall": 60}


def shared_timeout_rows(events, now, window):
    """Ids of timeouts that belong to a multi-candidate incident.

    A provider or host outage times out every candidate selected in the same minutes, so one
    candidate's share then counts another's failure as its own. A timeout grouped within
    its bound's window in ``SHARED_TIMEOUT_CLUSTER_S_BY_BOUND`` of another timeout on a
    different candidate is shared, grouped per bound class: first-output rows cluster by
    their bound, and stall rows cluster by their end: a stall's duration varies (the
    retained ledger's 74 stall rows have 61 distinct
    durations), so ends coinciding within seconds across candidates (2026-12-12 14:33Z: four
    stall rows on two candidates ending within 4 s) is the signature of a common cut, not of
    coincident caps. A hard cap is not grouped: its duration tracks the recorded ceiling
    (2100 s ceiling ends at 2100-2102 s, 3300 at 3300-3302, 4200 at 4201-4202; whole-second
    timestamps), so simultaneous starts make ends coincide by construction, and with up to
    five wakes running at once coincidence there would be weak evidence.
    """
    shared = set()
    for bound, cluster_s in SHARED_TIMEOUT_CLUSTER_S_BY_BOUND.items():
        rows = [ev for ev in events
                if ev is not None and ev["event"] == "outcome" and ev["outcome"] == "timeout"
                and timeout_bound(ev) == bound and 0 <= now - ev["at"] <= window]
        rows.sort(key=lambda ev: ev["at"])
        cluster = []
        for ev in rows:
            if cluster and ev["at"] - cluster[-1]["at"] > cluster_s:
                if len({row["key"] for row in cluster}) > 1:
                    shared.update(id(row) for row in cluster)
                cluster = []
            cluster.append(ev)
        if len({row["key"] for row in cluster}) > 1:
            shared.update(id(row) for row in cluster)
    return shared


def own_timeout_share(slot):
    """The candidate's timeout share with the shared rows taken out, or None.

    The reported share is an upper bound when some of its timeouts belong to a
    multi-candidate incident (see :func:`shared_timeout_rows`). Removing exactly those rows
    keeps the yields, so a candidate whose whole burn was shared falls back toward its normal
    rate while one with its own hard caps stays high. Context for the reader; it does not
    change the RED decision.
    """
    if not slot["shared"]:
        return None
    timeouts = slot["timeouts"] - slot["shared"]
    total = timeouts + slot["yielded"]
    return timeouts, total, timeouts / total if total else 0.0


def _timeout_label(key, slot, share, now):
    """One timeout row as a reader sees it: share, roles, newest, bound mix, shared, other."""
    bounds = ",".join(f"{name} {count}" for name, count in
                      sorted(slot["bounds"].items(), key=lambda item: (-item[1], item[0])))
    if slot["local_startup"]:
        bounds += f" ({slot['local_startup']} local-startup)"
    own = own_timeout_share(slot)
    return (f"{key}: {slot['timeouts']} timeout(s) of {slot['timeouts'] + slot['yielded']} wake(s) "
            f"({share:.0%}) for {','.join(sorted(slot['roles']))}"
            + (f", newest {_age_label(now - slot['newest'])}" if slot["newest"] else "")
            + (f"; bounds {bounds}" if bounds else "")
            + (f"; {slot['shared']} in a multi-candidate incident"
               + (f", {own[0]} of {own[1]} ({own[2]:.0%}) of its own" if own else "")
               if slot["shared"] else "")
            + (f"; {slot['other']} other outcome(s)" if slot["other"] else ""))


def tally_timeouts(events, now, window):
    """Return {candidate: {"timeouts": n, "yielded": n, "other": n, "roles": set(),
    "newest": float, "bounds": {class: n}, "shared": n}}.

    Separate from the hard-cap tally: a candidate chosen a few times a day that times out on
    most selections never reaches the hard-cap thresholds above, yet every selection is a
    wasted wake. Any ``timeout`` outcome counts here, whatever bound ended it (first-output,
    no-output or hard cap); the share is timeouts / (timeouts + yielded). Each timeout is also
    counted under its bound class so a reader can tell a model that never starts from one
    that starts and stalls. ``shared`` counts the timeouts that belong to a
    multi-candidate incident (see :func:`shared_timeout_rows`); it is context for the reader,
    not a correction to the share.
    """
    shared = shared_timeout_rows(events, now, window)
    stats = defaultdict(lambda: {"timeouts": 0, "yielded": 0, "other": 0, "roles": set(),
                                 "newest": 0.0, "bounds": defaultdict(int), "shared": 0,
                                 "local_startup": 0})
    for ev in events:
        if ev is None or ev["event"] != "outcome" or not 0 <= now - ev["at"] <= window:
            continue
        slot = stats[ev["key"]]
        if ev["outcome"] == "yielded":
            slot["yielded"] += 1
        elif ev["outcome"] == "timeout":
            slot["timeouts"] += 1
            slot["bounds"][timeout_bound(ev)] += 1
            if ev.get("local_startup") is True:
                slot["local_startup"] += 1
            if id(ev) in shared:
                slot["shared"] += 1
            slot["roles"].add(ev["role"])
            slot["newest"] = max(slot["newest"], ev["at"])
        else:
            slot["other"] += 1
    return stats


def tally(events, now, window):
    """Return {candidate: {"cuts": n, "yielded": n, "roles": set(), "newest": epoch}}.

    Only a cut counts as a burn. A ``no yield`` without a recorded reason may be a quota exit, a
    dead start or an aborted request, none of which necessarily cost the whole slot, so those stay
    out of the cut count and are reported separately as context.

    Engine time is paired from the candidate's ``select`` event to its outcome. A cut normally
    occupies the whole slot while a yield can be short, so wake count alone understates a
    candidate that repeatedly spends full slots without answering. The time share is reported
    only when every cut and yield has a measured duration and their total is positive; incomplete
    or zero-second timing stays out of the decision basis rather than biasing the share. Ledger
    timestamps have whole-second precision, so short events can round to zero.
    """
    stats = defaultdict(lambda: {"cuts": 0, "yielded": 0, "other": 0, "roles": set(), "newest": 0.0,
                                 "cut_wakes": [], "cut_seconds": 0.0, "yield_seconds": 0.0,
                                 "timed_cuts": 0, "timed_yields": 0})
    selected_at = {}
    for ev in events:
        if ev is None:
            continue
        if ev["event"] == "select":
            selected_at[(ev["key"], ev["role"], ev["wake"])] = ev["at"]
            continue
        if ev["event"] != "outcome" or not 0 <= now - ev["at"] <= window:
            continue
        slot = stats[ev["key"]]
        started = selected_at.get((ev["key"], ev["role"], ev["wake"]))
        duration = ev["at"] - started if started is not None and ev["at"] >= started else None
        if ev["outcome"] == "yielded":
            slot["yielded"] += 1
            if duration is not None:
                slot["yield_seconds"] += duration
                slot["timed_yields"] += 1
        elif is_cut(ev):
            # A cut at the engine's ceiling: a full slot elapsed without a recorded yield.
            slot["cuts"] += 1
            slot["roles"].add(ev["role"])
            slot["newest"] = max(slot["newest"], ev["at"])
            slot["cut_wakes"].append(ev["wake"])
            if duration is not None:
                slot["cut_seconds"] += duration
                slot["timed_cuts"] += 1
        else:
            slot["other"] += 1
    return stats


def diagnose_cut_wakes(home, wakes):
    """Summarise what the cut wakes' streams show, or None when none can be read.

    This measures assistant text, not the inventory of content blocks. A stream with no assistant
    text may contain thinking or other blocks, so report it as no-prose evidence rather than a
    literal tool-only loop. Count it separately from a wake that wrote prose and was still writing
    when the cap landed.

    Handoff counts add context when a wake passes its goal into fresh contexts without a prose turn.
    They describe stream shape and do not establish whether useful work happened between handoffs.
    """
    read = 0
    no_prose = 0
    turns = 0
    handoffs = 0
    max_hops = 0
    compact_only = 0
    tool_calls = 0
    tool_results = 0
    tool_errors = 0
    for wake in dict.fromkeys(wakes):
        path = Path(home) / "wakes" / f"{wake}{STREAM_SUFFIX}"
        if not path.is_file():
            continue
        text = 0
        n = 0
        hops = 0
        prose_turns = 0
        for line in _tail_text(path).splitlines():
            if HANDOFF_RE.match(line):
                hops += 1
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "tool_execution_start":
                tool_calls += 1
                continue
            if isinstance(ev, dict) and ev.get("type") == "tool_execution_end":
                tool_results += 1
                if ev.get("isError") is True:
                    tool_errors += 1
                continue
            if not isinstance(ev, dict) or ev.get("type") != "message_end":
                continue
            message = ev.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            n += 1
            chars = sum(len(block.get("text", "")) for block in content
                        if isinstance(block, dict) and isinstance(block.get("text"), str))
            text += chars
            if chars:
                prose_turns += 1
        if not n:
            continue
        read += 1
        turns += n
        handoffs += hops
        max_hops = max(max_hops, hops)
        if hops >= 2 and prose_turns == 0:
            compact_only += 1
        if text == 0:
            no_prose += 1
    if not read:
        return None
    return {"read": read, "no_prose": no_prose, "turns": turns,
            "handoffs": handoffs, "max_hops": max_hops, "compact_only": compact_only,
            "tool_calls": tool_calls, "tool_results": tool_results, "tool_errors": tool_errors}


def diagnose_cut_work(home, wakes):
    """Summarise wake-local work records without treating shared commits as progress.

    A missing or malformed record is not an empty result. Counts describe only readable records
    and cannot establish that a cut wake made no progress between checkpoints.
    """
    records = 0
    claimed = 0
    artifacts = 0
    attributed = 0
    checks = 0
    commit_observed = 0
    for wake in dict.fromkeys(wakes):
        path = Path(home) / "wakes" / f"{wake}.work.json"
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if not all(name in record for name in
                   ("claimed_result", "artifacts", "commits_attributed", "check_latencies", "classification")):
            continue
        if (not isinstance(record["artifacts"], list)
                or not isinstance(record["commits_attributed"], list)
                or not isinstance(record["check_latencies"], list)):
            continue
        records += 1
        claimed += record["claimed_result"] is not None
        artifacts += len(record["artifacts"])
        attributed += len(record["commits_attributed"])
        checks += len(record["check_latencies"])
        commit_observed += record["classification"] == "commit-observed"
    return {"read": records, "total": len(set(wakes)), "claimed": claimed,
            "artifacts": artifacts, "attributed": attributed, "checks": checks,
            "commit_observed": commit_observed}


def retired_keys(home):
    """Candidate keys in ``routes.json``'s ``retired`` list: the router never selects them.

    Raises ValueError on unreadable/invalid routes so the caller answers UNKNOWN rather than
    silently treating a retired burner as live (or vice versa).
    """
    path = Path(home) / "engine" / "routes.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"routes unreadable: {exc}") from exc
    if not isinstance(value, dict) or not isinstance(value.get("retired"), list):
        raise ValueError("routes has no retired list")
    keys = set()
    for cand in value["retired"]:
        if (not isinstance(cand, dict) or not isinstance(cand.get("engine"), str)
                or not isinstance(cand.get("model"), str)):
            raise ValueError(f"invalid retired candidate: {cand!r}")
        account = cand.get("account")
        if account is not None and not isinstance(account, str):
            raise ValueError(f"invalid retired candidate: {cand!r}")
        keys.add(f"{cand['engine']}:{cand['model']}:{account or '-'}")
    return frozenset(keys)


def _cut_label(key, slot, share, now):
    """One hard-cap row as a reader sees it: share, roles, time share, newest, other outcomes."""
    timing = ""
    if slot.get("time_share") is not None:
        timing = (f"; {slot['time_share']:.0%} of measured engine time "
                  f"({slot['cut_seconds']:.0f}s cut, {slot['yield_seconds']:.0f}s yielded)")
    return (f"{key}: {slot['cuts']} cut(s) of {slot['cuts'] + slot['yielded']} wake(s) "
            f"({slot.get('count_share', share):.0%}) for {','.join(sorted(slot['roles']))}"
            + timing
            + (f", newest {_age_label(now - slot['newest'])}" if slot["newest"] else "")
            + (f"; {slot['other']} non-cap no-yield outcome(s)" if slot["other"] else ""))

def evaluate(events, now, window, ratio=DEFAULT_RATIO, min_cuts=DEFAULT_MIN_CUTS, home=None,
             timeout_window=DEFAULT_TIMEOUT_WINDOW_S,
             timeout_min_outcomes=DEFAULT_TIMEOUT_MIN_OUTCOMES,
             timeout_min_timeouts=DEFAULT_TIMEOUT_MIN_TIMEOUTS,
             retired=frozenset()):
    """Return (exit_code, message, stable incident digest)."""
    rows = []
    retired_rows = []
    below_ratio = []
    malformed = sum(event is None for event in events)
    for key, slot in tally(events, now, window).items():
        total = slot["cuts"] + slot["yielded"]
        if total == 0 or slot["cuts"] < min_cuts:
            continue
        count_share = slot["cuts"] / total
        timed = (slot["timed_cuts"] == slot["cuts"]
                 and slot["timed_yields"] == slot["yielded"]
                 and slot["timed_cuts"] and slot["timed_yields"])
        measured_seconds = slot["cut_seconds"] + slot["yield_seconds"]
        time_share = slot["cut_seconds"] / measured_seconds if timed and measured_seconds > 0 else None
        share = max(count_share, time_share) if time_share is not None else count_share
        slot["count_share"] = count_share
        slot["time_share"] = time_share
        if share < ratio:
            if key not in retired:
                below_ratio.append((key, slot, share))
            continue
        if key in retired:
            retired_rows.append((key, slot, share))
        else:
            rows.append((key, slot, share))
    hard_cap_keys = {key for key, _, _ in rows}
    timeout_rows = []
    floored_timeouts = []
    below_share_timeouts = []
    for key, slot in tally_timeouts(events, now, timeout_window).items():
        total = slot["timeouts"] + slot["yielded"]
        if slot["timeouts"] < timeout_min_timeouts:
            continue
        share = slot["timeouts"] / total if total else 0.0
        if key in hard_cap_keys:
            continue
        if share < ratio:
            # Half the ratio or more with a full sample is worth naming while still GREEN, as
            # the cut-share rule does; a thin sample stays silent until it reaches the floor.
            if share >= ratio / 2 and total >= timeout_min_outcomes and key not in retired:
                below_share_timeouts.append((key, slot, share))
            continue
        if total < timeout_min_outcomes:
            # Clears the timeout minimum and the share but not the outcome floor (6 timeouts
            # of 9 wakes is 67%). Dropping it silently would let the GREEN message claim no
            # candidate is timeout-dominant when one nearly is.
            if key not in retired:
                floored_timeouts.append((key, slot, share))
            else:
                retired_rows.append((key, slot, share))
            continue
        if key in retired:
            retired_rows.append((key, slot, share))
            continue
        timeout_rows.append((key, slot, share))
    retired_note = ""
    if retired_rows:
        retired_note = ("; retired candidate(s) with historical burn, not selectable: "
                        + ", ".join(sorted({key for key, _, _ in retired_rows})))
    below_parts = []
    for key, slot, share in sorted(below_ratio, key=lambda row: (-row[2], -row[1]["cuts"])):
        if share >= ratio / 2:
            below_parts.append(_cut_label(key, slot, share, now)
                               + f" below the {ratio:.0%} threshold")
    below_note = ("; near the cut-share threshold -> " + "; ".join(below_parts)
                  if below_parts else "")
    timeout_below_parts = []
    for key, slot, share in sorted(below_share_timeouts, key=lambda row: (-row[2], -row[1]["timeouts"])):
        timeout_below_parts.append(_timeout_label(key, slot, share, now)
                                   + f" below the {ratio:.0%} timeout-share threshold")
    timeout_below_note = ("; near the timeout-share threshold -> " + "; ".join(timeout_below_parts)
                          if timeout_below_parts else "")
    if not rows and not timeout_rows and not floored_timeouts:
        if malformed:
            return 3, (f"route-burn: UNKNOWN {malformed} malformed routing ledger record(s) "
                       "in retained tail; cannot tell whether a candidate is burning slots"), None
        return 0, (f"route-burn: GREEN no candidate was cut at the engine hard cap "
                   f"more than {min_cuts} times with a {ratio:.0%}+ cut share in the last "
                   f"{window // 3600} h, and no candidate timed out on at least "
                   f"{ratio:.0%} of its wakes in the last {timeout_window // 86400} d"
                   + retired_note + below_note + timeout_below_note), None
    rows.sort(key=lambda row: (-row[2], -row[1]["cuts"]))
    parts = []
    causes = []
    work_causes = []
    for key, slot, share in rows:
        parts.append(_cut_label(key, slot, share, now))
        if home is not None:
            found = diagnose_cut_wakes(home, slot["cut_wakes"])
            if found:
                cause = (f"{found['no_prose']} of {found['read']} cut wake stream(s) with a "
                         f"readable turn wrote no prose across {found['turns']} assistant turn(s)")
                if found["handoffs"]:
                    cause += (f", {found['handoffs']} handoff compaction(s) carried the goal into a "
                              f"fresh context, {found['max_hops']} on one wake "
                              f"({found['compact_only']} wake(s) with no prose turn "
                              f"in the read stream tail)")
                if found["tool_calls"] or found["tool_results"]:
                    cause += (f"; stream tail tool executions: {found['tool_calls']} tool call(s), "
                              f"{found['tool_results']} result(s), {found['tool_errors']} error(s)")
                cause += (" — all readable cut streams had no assistant prose; content-block types "
                          "are not distinguished by this measurement"
                          if found["no_prose"] == found["read"] else "")
                causes.append(cause)
            work = diagnose_cut_work(home, slot["cut_wakes"])
            work_causes.append(
                f"{work['read']}/{work['total']} readable work record(s); "
                f"{work['claimed']} claimed task result(s), {work['artifacts']} artifact(s), "
                f"{work['attributed']} attributed commit(s), {work['checks']} check record(s); "
                f"{work['commit_observed']} commit-observed record(s)"
            )
    timeout_parts = []
    for key, slot, share in sorted(timeout_rows, key=lambda row: (-row[2], -row[1]["timeouts"])):
        timeout_parts.append(_timeout_label(key, slot, share, now))
    near_parts = []
    for key, slot, share in sorted(floored_timeouts, key=lambda row: (-row[2], -row[1]["timeouts"])):
        near_parts.append(_timeout_label(key, slot, share, now)
                          + f" below the {timeout_min_outcomes}-outcome floor")
    # Identity of the worst row alone, so a second candidate joining the list is still an edge.
    if rows or timeout_rows:
        worst = rows[0] if rows else timeout_rows[0]
        worst_count = worst[1]["cuts"] if rows else worst[1]["timeouts"]
        digest = json.dumps([worst[0], worst_count], separators=(",", ":"))
    else:
        digest = None
    uncertainty = f"; {malformed} malformed routing ledger record(s)" if malformed else ""
    body = "; ".join(parts) + uncertainty
    if timeout_parts:
        body += ("; " if parts else "") + "timeout-dominant -> " + "; ".join(timeout_parts)
    if near_parts:
        body += ("; " if parts or timeout_parts else "") + "near timeout-dominant -> " + "; ".join(near_parts)
    if causes:
        body += "; cause from cut streams -> " + " | ".join(causes)
    if work_causes:
        body += "; work evidence from cut wakes -> " + " | ".join(work_causes)
    body += retired_note + below_note + timeout_below_note
    total_bad = len(rows) + len(timeout_rows)
    if total_bad:
        return 2, (f"route-burn: {total_bad} candidate(s) burning engine slots -> "
                   + body), digest
    return 0, (f"route-burn: GREEN no candidate met the timeout rule; {len(near_parts)} "
               f"candidate(s) with at least {timeout_min_timeouts} timeouts sit below the "
               f"{timeout_min_outcomes}-outcome floor -> " + body), None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", type=Path, required=True)
    ap.add_argument("--window", type=float, default=DEFAULT_WINDOW_S,
                    help="seconds of ledger history to weigh (default 24 h)")
    ap.add_argument("--ratio", type=float, default=DEFAULT_RATIO,
                    help="minimum cut/(cut+yielded) share to report (default 0.5)")
    ap.add_argument("--min-cuts", type=int, default=DEFAULT_MIN_CUTS,
                    help="minimum cuts before a candidate is reported (default 3)")
    ap.add_argument("--timeout-window", type=float, default=DEFAULT_TIMEOUT_WINDOW_S,
                    help="seconds of ledger history for the timeout-dominant rule (default 7 d)")
    ap.add_argument("--timeout-min-outcomes", type=int, default=DEFAULT_TIMEOUT_MIN_OUTCOMES,
                    help="minimum timeout+yielded outcomes for the timeout rule (default 10)")
    ap.add_argument("--timeout-min-timeouts", type=int, default=DEFAULT_TIMEOUT_MIN_TIMEOUTS,
                    help="minimum timeouts for the timeout rule (default 5)")
    a = ap.parse_args(argv)
    ledger = a.home / "engine" / "routing-ledger.jsonl"
    if not ledger.is_file():
        print("route-burn: no routing ledger; cannot tell", file=sys.stderr)
        return 3
    try:
        if str(Path(__file__).resolve().parents[1] / "src") not in sys.path:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from mishe_tauftauf.router_text import ledger_tail_events
        rows = ledger_tail_events(ledger, TAIL_LINES)
    except (OSError, UnicodeError) as exc:
        print(f"route-burn: ledger unreadable: {exc}", file=sys.stderr)
        return 3
    events = [event for ev in rows if (event := decode_event(ev)) is not None]
    try:
        retired = retired_keys(a.home)
    except ValueError as exc:
        print(f"route-burn: routes unreadable: {exc}", file=sys.stderr)
        return 3
    code, message, _digest = evaluate(events, time.time(), a.window, a.ratio, a.min_cuts,
                                      home=a.home, timeout_window=a.timeout_window,
                                      timeout_min_outcomes=a.timeout_min_outcomes,
                                      timeout_min_timeouts=a.timeout_min_timeouts,
                                      retired=retired)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())

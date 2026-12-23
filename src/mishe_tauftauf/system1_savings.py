"""System One savings signal (P4): what the wake path costs and what a gate would save.

A System 0 producer. It reads only the ledgers the wake path already keeps and calls no
provider, so a missing decision service cannot stop it:

- ``decision-log/wake-gate.jsonl``: one ``start`` row per wake (trigger class, its ``signal:``
  reasons, the System 0 ``same_dossier_as_last`` verdict) and one ``end`` row (yielded result).
- ``decision-log/wake-gate-live.jsonl``: rows a live gate wrote (``action`` skip or wake).
  Absent means no gate is live, so avoided wakes are 0 and the gate reads ``off``.
- ``decision-log/commit-risk.jsonl``: each commit's deciding source (``system0`` path or
  subject rule, ``system1`` model, ``escalate`` to a mind), for the measured rule saving.
- ``engine/budget.json`` under ``routerai.decision``: calls and spend of the decision budget.

Over the trailing 24 h it reports wake starts per day by trigger class, wakes avoided by a
live gate, the projected skip of same-dossier starts (what a gate would skip, not what it
skipped), the changed-rate of those projected skips against the changed-rate of all wakes,
and the lost rate (changed or blocked) of the wakes a gate could actually skip, since a
skipped blocking wake loses work too, plus the decision calls and spend. Exit 0 measured (GREEN), 3 UNKNOWN when a ledger or
the budget is unusable. The wake-gate ledger needs a readable start row, even when
none of its starts fall inside the window.

It also reports per-signal changed rates (from each start's ``signal:`` reasons) with the
verified count beside the changed one, so a low rate can be read as "mostly verified" or
"wasted", and flags signals with at least ``MIN_SIGNAL_ENDED`` ended wakes and a changed
rate below ``MAX_SIGNAL_CHANGED_RATE`` as ``retirement_candidates``. This is a detector
only: the flag never skips a wake. The volume floor exempts rare-event detectors, whose low
changed rate is their purpose, not waste.

For clean yields whose only reason was one signal, the report also counts recorded artifacts
and attributed commits from the corresponding work receipts. Unknown receipts stay visible.

``repo_change_classes`` splits settled repo-change wakes by the path class (code, docs, other) of
the exact commit each start recorded in its ``signal_readings`` snapshot, so a wake is attributed
to the commit it saw rather than the newest commit at wake-start time (wake intervals overlap).
A start without that field, an unsettled reading, or a commit git cannot read counts once under
``unattributed`` with its end result: UNKNOWN is shown, never guessed. With ``--repo`` omitted
every repo-change wake is unattributed. ``by_role`` repeats the split per waking role, because
the pool mixes docs, pub and system1 readers whose rates differ widely (2026-12-14: code 0.67
pooled, system1 0.41, docs role 0.87).

It also measures what the deterministic rung already took off the model and the mind: the
trailing-window count of commit-risk rows decided by a path or subject rule, against model
answers and escalations. A missing commit-risk ledger reports null counts, not a zero saving.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from . import repo_change_signal as rcs, state_files, yielding

GREEN, UNKNOWN = 0, 3
WINDOW_S = 24 * 3600
BUDGET_STALE_S = 6 * 3600
WAKE_LOG = "decision-log/wake-gate.jsonl"
LIVE_LOG = "decision-log/wake-gate-live.jsonl"
MIN_SIGNAL_ENDED = 20
#: The rate divides by ``yielded`` (settled) wakes, so the flag waits for that many too:
#: 20 ended with only a handful settled is an unstable ratio, not evidence of waste.
MIN_SIGNAL_SETTLED = 20
MAX_SIGNAL_CHANGED_RATE = 0.15
COMMIT_LOG = "decision-log/commit-risk.jsonl"
#: The outcomes ``commit_risk_outcomes`` scores: a later fix or revert on the same paths, or none.
OUTCOMES = ("clean", "followed")
OUTCOME_BASIS = "fix-or-revert-on-same-paths-within-72h"
#: Path-count cap of the (path count, label) stratum: this many changed paths and above share a bucket.
STRATA_MAX_PATHS = 8
#: Offered labels that survived paired agreement above every other offer; the split
#: ``_offer_strata`` tests. A reading, not a gate: nothing decides from it.
RELIABLE_OFFERS = ("ordinary", "dispatch-path")
#: Fixed resample count and seed of ``_clustered_ci``, so one ledger gives one interval.
CLUSTER_RESAMPLES = 2000
CLUSTER_SEED = 0


def _trigger_class(trigger) -> str:
    """Bucket a trigger by its prefix (signal, intention, inbox, ...) so cardinality stays bounded."""
    text = str(trigger or "none")
    return text.split(":", 1)[0] or "none"


def _signal_names(start) -> set[str]:
    """Signal names a start woke on, from its reasons. A wake co-firing on several
    signals counts once per name; this is a detector, never a gate."""
    names = set()
    reasons = start.get("reasons")
    if isinstance(reasons, list):
        for reason in reasons:
            if isinstance(reason, str) and reason.startswith("signal:"):
                name = reason.split(":", 1)[1]
                if name:
                    names.add(name)
    return names


def _path_class(paths) -> str | None:
    """Which kind of wake a commit's paths could justify: code, docs-only, or neither class.

    ``code`` is a commit that touches a path a rung or risk decision can depend on (the
    repo-change producer's own ``CODE_AREAS``, minus the docs/tests/checks-only rule it also
    applies), ``docs`` a commit whose paths are all docs, tests or checks, and ``other``
    anything else. None when there is no usable path list, so a missing commit stays UNKNOWN
    rather than counting as ``other``.
    """
    if not isinstance(paths, list) or not paths:
        return None
    if any(not isinstance(p, str) or not p for p in paths):
        return None
    commit = {"paths": paths, "areas": rcs.area_for(paths)}
    if rcs.CODE_AREAS & set(commit["areas"]) and not rcs.detector_docs_or_tests_only(commit):
        return "code"
    if all(p.startswith(("docs/", "tests/", "checks/")) for p in paths):
        return "docs"
    return "other"


REPO_CHANGE_SIGNALS = ("repo-change", "repo-change-pub", "repo-change-system1")


def _repo_change_classes(ended, *, repo: Path | None) -> dict:
    """Settled repo-change wakes split by the path class of the exact commit their start recorded.

    Each start's ``signal_readings`` holds the repo-change signal's value (event = full SHA) as it
    was at wake start, so the class is read from that commit, not from the newest commit at the
    time -- wake intervals overlap and that inference is not deterministic attribution. A start
    without the field (older rows), with an unsettled reading, without an event SHA, whose
    repo-change readings name two different commits, or whose commit cannot be read is counted
    once under ``unattributed`` with its end result, never guessed. ``changed_rate`` is per class
    over settled ends only.

    ``by_role`` repeats the same split per waking role: the pool is every repo-change reader
    (docs, pub and system1 among them), and on 2026-12-14 the pooled code class read 0.67 while
    system1's own code wakes read 0.40 and the docs role's 0.84, so the pooled rate describes
    none of them. A role appears only with its settled ends.
    """
    counts: dict[str, Counter] = defaultdict(Counter)
    role_counts: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    classes: dict[str, str | None] = {}
    for start, end in ended:
        names = _signal_names(start) & set(REPO_CHANGE_SIGNALS)
        if not names:
            continue
        klass = None
        result = end.get("result")
        settled = end.get("state") == "yielded" and result in yielding.RESULTS
        snapshot = start.get("signal_readings")
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        readings = snapshot.get("readings")
        readings = readings if isinstance(readings, dict) else {}
        unsettled = set(snapshot.get("unsettled") or ())
        events = {n: readings[n].get("event") for n in names
                  if n not in unsettled and isinstance(readings.get(n), dict)}
        sha = None
        if len(events) == len(names) and len(set(events.values())) == 1:
            sha = next(iter(events.values()))
        if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) and repo is not None:
            if sha not in classes:
                classes[sha] = _path_class(_commit_paths(repo, sha))
            klass = classes[sha]
        label = klass or "unattributed"
        counts[label]["ended"] += 1
        if settled:
            counts[label][result] += 1
            role_counts[str(start.get("role") or "none")][label][result] += 1
    out = {}
    for klass in ("code", "docs", "other", "unattributed"):
        c = counts[klass]
        settled = sum(c[r] for r in yielding.RESULTS)
        out[klass] = {"ended": c["ended"], "settled": settled, "changed": c["changed"],
                      "changed_rate": _rate(c["changed"], settled)}
    out["by_role"] = {
        role: {klass: {"settled": sum(c[r] for r in yielding.RESULTS), "changed": c["changed"],
                       "changed_rate": _rate(c["changed"], sum(c[r] for r in yielding.RESULTS))}
               for klass, c in sorted(by_class.items())
               if klass != "unattributed"}
        for role, by_class in sorted(role_counts.items())
    }
    return out


def _commit_paths(repo: Path, sha: str) -> list | None:
    """The paths one commit touched, or None when git cannot answer (missing, shallow, not a commit)."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "--no-pager", "show", "--format=", "--name-only", sha],
            capture_output=True, text=True, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return [line.strip() for line in out.stdout.splitlines() if line.strip()]


def _cofired(start, name) -> bool:
    """True when a start carries another wake reason that would wake the role on its own.

    An ``inbox`` (human DM), an ``intention:`` or a second named ``signal:`` reason each
    wakes the role independently, so a changed wake carrying one would have happened
    without this signal. Only the exact own token is excluded: a duplicate of it, a
    malformed empty ``signal:`` token and non-string entries are not independent wake work.
    """
    own = f"signal:{name}"
    reasons = start.get("reasons")
    if not isinstance(reasons, list):
        return False
    for reason in reasons:
        if not isinstance(reason, str) or reason == own:
            continue
        if reason == "inbox" or reason.startswith("intention:") or (
            reason.startswith("signal:") and reason[len("signal:"):]
        ):
            return True
    return False


def _rate(num: int, den: int):
    return None if den == 0 else round(num / den, 4)


TREND_BANDS_S = (86400, 7 * 86400)   # last day, the week before it, everything older


def _trigger_trend(history: list, *, now: float) -> dict:
    """Changed rate per trigger class over three trailing bands: day, prior week, older.

    A lifetime rate is a composition of populations that have changed: on 2026-12-11 the
    repo-change-system1 wakes of system1 read 0.10 changed for wakes older than a week,
    0.25 for the week before the last day and 0.72 for the last day, so the one lifetime
    number 0.31 described none of them and would have argued a skip rule that the recent
    population contradicts. Bands are measured from ``now``, not from the newest row, so a
    stale ledger does not silently relabel old wakes as recent. ``changed`` counts a
    settled yield of changed only; ``ended`` keeps every end row, as ``changed_by_trigger``
    does, so an unsettled wake stays visible in the denominator it inflates.

    ``changed_rate`` divides ``changed`` by ``settled``, not by ``ended``: an end row that
    never settled (state not yielded, or no known result) could not have done work, and
    ``changed_by_trigger`` already excludes it from its own denominator. Read 2026-12-11 on
    the live ledger over the 90 days to now, the signal class was day 234 of 354 settled (0.66,
    358 ended), week 1017 of 2204 (0.46, 2246), older 1750 of 5167 (0.34, 5395): the
    unsettled share is small but the two denominators differ, and a reader pairing a rate with
    ``ended`` would divide by the wrong sample.
    """
    day, week = TREND_BANDS_S
    counts: dict[str, dict[str, list[int]]] = {}
    for start, end in history:
        if end is None:
            continue
        timestamp = start.get("ts")
        if not isinstance(timestamp, (int, float)) or isinstance(timestamp, bool):
            continue
        age = now - timestamp
        band = "day" if age <= day else "week" if age <= week else "older"
        counts.setdefault(_trigger_class(start.get("trigger")), {}).setdefault(band, [0, 0, 0])
        row = counts[_trigger_class(start.get("trigger"))][band]
        row[0] += 1
        if end.get("state") == "yielded" and end.get("result") in yielding.RESULTS:
            row[2] += 1
            if end.get("result") == "changed":
                row[1] += 1
    out = {}
    for trigger, bands in sorted(counts.items()):
        out[trigger] = {
            band: {"ended": bands[band][0], "settled": bands[band][2],
                   "changed": bands[band][1],
                   "changed_rate": _rate(bands[band][1], bands[band][2])}
            for band in ("day", "week", "older") if band in bands
        }
    return out


ROLE_IDLE_S = 3 * 3600
RECENT_S = 7 * 86400   # a per-role deep-run rate is dated: this is the recent split


def _projected_skip(history: list, *, since: float) -> tuple[list, int, int]:
    """Same-dossier ended wakes a gate with the documented escapes would skip, and those forced.

    ``docs/decision-rungs.md`` requires a future gate to force a wake when a role has had
    none for more than three hours, so a same-dossier wake of a role idle that long is not
    skip-eligible and is counted as forced. ``history`` is every readable start of the role in
    ledger order with its end, not only the ones in the window, so a role's idle time is
    measured from its real previous wake. The returned list is therefore over the whole
    ledger, not the trailing window: a caller that reports a windowed saving filters it by
    the start timestamp (``skip_eligible_in_window``) and the forced count by
    ``forced_in_window``. This is a projection over recorded starts, not a gate: nothing
    here skips a wake.
    """
    last_by_role: dict[str, Any] = {}
    eligible, forced = [], []
    for start, end in sorted(history, key=lambda pair: pair[0].get("ts", 0)):
        role = start.get("role")
        previous = last_by_role.get(role)
        if start.get("same_dossier_as_last") is True and end is not None:
            if previous is None or start["ts"] - previous > ROLE_IDLE_S:
                forced.append(start)
            else:
                eligible.append((start, end))
        last_by_role[role] = start["ts"]
    return eligible, len(forced), sum(1 for s in forced if s.get("ts", 0) >= since)


DEEP_RUN = 6   # repeat band where a wake's dossier has been identical for the 6th+ time


def _unchanged_runs(history: list, *, now: float) -> dict:
    """Skip-eligible same-dossier wakes grouped by how many consecutive wakes shared the dossier.

    A run of length N means this wake and the N-1 before it of the same role had one dossier
    hash; run 2 is the first repeat. ``changed`` counts wakes that yielded changed or blocked,
    so the rate is what a skip at that run length would have lost. The measured baseline on the
    ledger is ~0.44 changed for a wake whose dossier differs, so a run-length band is only
    worth gating when its rate is near zero, not merely below the same-dossier average. This
    is evidence for a gate rule, not a gate: nothing here skips a wake.

    ``settled_runs`` pools every run at or past ``DEEP_RUN`` that its role actually settled
    (``yielded`` with a recorded result), and ``settled`` counts the changed or blocked ones.
    A deep run is not evidence of a wasted wake when its end row is missing or the engine
    never settled: only a settled wake could have done work, so the rate is changed over
    settled, and the unsettled count stays visible as ``unsettled``. ``by_trigger`` splits the
    same settled wakes by trigger class, and ``by_reason`` by which intentions the wake carried
    (``again_only``, ``idle_only``, ``both``, ``other``): a signal-triggered deep run, an
    ``again`` timer run and an idle-initiative run are different questions and must not be
    pooled into one decision. ``by_role`` splits the same settled deep wakes by role: the
    pooled rate hides a bimodal population, where a role whose plate is empty keeps re-waking
    verified while a role with open work changes or blocks, so a rule is judged per role, never
    on the pool. ``by_role_recent`` and ``by_reason_recent`` are the same splits over only the
    last ``RECENT_S``: a rate moves as a plate fills or empties, so an undated number is a
    composition that may have changed, and a rule decision needs the recent one, not the
    lifetime pool.
    """
    state: dict[str, dict[str, Any]] = {}
    bands: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0])
    settled: list[Any] = [0, 0, Counter()]
    by_role: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0])
    recent: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_reason: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0])
    reason_recent: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0])
    for start, end in sorted(history, key=lambda pair: pair[0].get("ts", 0)):
        role = start.get("role")
        previous = state.get(role)
        run = 1
        if previous is not None and start.get("dossier_hash") == previous["hash"]:
            run = previous["run"] + 1
        if (start.get("same_dossier_as_last") is True and end is not None
                and previous is not None and start["ts"] - previous["ts"] <= ROLE_IDLE_S):
            band = f"run{DEEP_RUN}+" if run >= DEEP_RUN else f"run{run}"
            bands[band][0] += 1
            bands[band][1] += end.get("result") in ("changed", "blocked")
        if (previous is not None and run >= DEEP_RUN
                and start["ts"] - previous["ts"] <= ROLE_IDLE_S):
            if end is not None and end.get("state") == "yielded" and end.get("result") in yielding.RESULTS:
                lost = end.get("result") in ("changed", "blocked")
                settled[0] += 1
                settled[1] += lost
                settled[2][_trigger_class(start.get("trigger"))] += 1
                reason = _reason_class(start)
                by_role[str(role)][0] += 1
                by_role[str(role)][1] += lost
                by_reason[reason][0] += 1
                by_reason[reason][1] += lost
                if start["ts"] >= now - RECENT_S:
                    recent[str(role)][0] += 1
                    recent[str(role)][1] += lost
                    reason_recent[reason][0] += 1
                    reason_recent[reason][1] += lost
            else:
                settled[2]["unsettled"] += 1
        state[role] = {"ts": start["ts"], "hash": start.get("dossier_hash"), "run": run}
    return {
        "bands": {band: {"n": n, "changed": c, "changed_rate": _rate(c, n)}
                  for band, (n, c) in sorted(bands.items())},
        "settled_runs": {
            f"run{DEEP_RUN}+": {
                "settled": settled[0],
                "changed": settled[1],
                "changed_rate": _rate(settled[1], settled[0]),
                "unsettled": settled[2]["unsettled"],
                "by_trigger": dict(sorted((k, v) for k, v in settled[2].items() if k != "unsettled")),
                "by_role": _rates(by_role),
                "by_role_recent": _rates(recent),
                "by_reason": _rates(by_reason),
                "by_reason_recent": _rates(reason_recent),
            },
        },
    }


def _reason_class(start) -> str:
    """Which intentions a wake carried: the ``again`` timer, idle initiative, both, or neither."""
    reasons = set(start.get("reasons") or [])
    again = "intention:again" in reasons
    idle = "intention:idle-initiative" in reasons
    return "both" if again and idle else "again_only" if again else "idle_only" if idle else "other"


def _rates(counts: dict) -> dict:
    return {name: {"settled": n, "changed": c, "changed_rate": _rate(c, n)}
            for name, (n, c) in sorted(counts.items())}


def _receipt_output(home: Path, start: dict, result: str) -> tuple[bool, bool] | None:
    """Read factual output from the exact wake receipt. None means evidence is unknown."""
    key = start["key"]
    role = start.get("role")
    if Path(key).name != key or not isinstance(role, str) or not role:
        return None
    path = home / "wakes" / f"{key}.work.json"
    try:
        receipt = state_files.read_json(path) if not path.is_symlink() and path.is_file() else None
    except (OSError, ValueError):
        return None
    if not isinstance(receipt, dict) or (
        receipt.get("version") != 1 or receipt.get("evidence_state") != "KNOWN"
        or receipt.get("wake_key") != key or receipt.get("role") != role
        or receipt.get("claimed_result") != result
    ):
        return None
    commits = receipt.get("commits_attributed")
    artifacts = receipt.get("artifacts")
    if not isinstance(commits, list) or not isinstance(artifacts, list):
        return None
    if any(not isinstance(sha, str) or len(sha) not in (40, 64) for sha in commits):
        return None
    if any(not isinstance(ref, dict) or not isinstance(ref.get("path"), str) or not ref["path"]
           or type(ref.get("size")) is not int or ref["size"] <= 0
           or not isinstance(ref.get("sha256"), str) or len(ref["sha256"]) != 64
           for ref in artifacts):
        return None
    return bool(commits), bool(artifacts)


def measure(home, *, now: float, window_s: float = WINDOW_S, repo: Path | None = None) -> dict:
    """The savings numbers for the trailing ``window_s``. Raises ValueError when a ledger is unusable.

    The default is the 24 h report; a caller re-reads the same ledger over a longer trailing
    window (``window_h`` in the output names it) to see whether a rate is stable or a small
    sample's swing, without editing the module constant.
    ``repo`` is the checkout the repo-change commits are read from; without it
    ``repo_change_classes`` counts every repo-change wake as unattributed.
    """
    home = Path(home)
    wake_path = home / WAKE_LOG
    if not wake_path.exists():
        raise ValueError("wake-gate ledger missing: nothing measured yet")
    rows = state_files.read_json_lines(wake_path)
    since = now - window_s
    starts = {}
    ends = {}
    history = {}
    saw_start = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("key")
        if not isinstance(key, str) or not key:
            continue
        if row.get("kind") == "start":
            timestamp = row.get("ts")
            if isinstance(timestamp, bool):
                continue
            try:
                started_at = float(timestamp)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(started_at):
                continue
            saw_start = True
            if started_at >= since:
                starts[key] = row
            history[key] = row
        elif row.get("kind") == "end":
            ends[key] = row
    if not saw_start:
        raise ValueError("wake-gate ledger has no readable start rows")

    by_trigger = Counter(_trigger_class(r.get("trigger")) for r in starts.values())
    ended = [(s, ends[k]) for k, s in starts.items() if k in ends]
    history = [(s, ends.get(k)) for k, s in history.items()]
    ended_by_trigger = Counter()
    yielded_by_trigger = Counter()
    changed_by_trigger = Counter()
    for start, end in ended:
        trigger = _trigger_class(start.get("trigger"))
        ended_by_trigger[trigger] += 1
        result = end.get("result")
        if end.get("state") == "yielded" and result in yielding.RESULTS:
            yielded_by_trigger[trigger] += 1
            if result == "changed":
                changed_by_trigger[trigger] += 1
    trigger_rates = {
        trigger: {
            "ended": ended_by_trigger[trigger],
            "yielded": yielded_by_trigger[trigger],
            "changed": changed_by_trigger[trigger],
            "changed_rate": _rate(changed_by_trigger[trigger], yielded_by_trigger[trigger]),
        }
        for trigger in sorted(by_trigger)
    }

    signal_ended: Counter[str] = Counter()
    signal_yielded: Counter[str] = Counter()
    signal_changed: Counter[str] = Counter()
    signal_changed_cofired: Counter[str] = Counter()
    signal_verified: Counter[str] = Counter()
    signal_receipts: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for start, end in ended:
        names = _signal_names(start)
        if not names:
            continue
        result = end.get("result")
        clean = end.get("state") == "yielded" and result in yielding.RESULTS
        changed = clean and result == "changed"
        for name in names:
            signal_ended[name] += 1
            if not clean:
                continue
            signal_yielded[name] += 1
            if result == "verified":
                signal_verified[name] += 1
            if changed:
                signal_changed[name] += 1
                if _cofired(start, name):
                    signal_changed_cofired[name] += 1
            if start.get("reasons") != [f"signal:{name}"]:
                continue
            output = _receipt_output(home, start, result)
            counts = signal_receipts[name]
            if output is None:
                counts["unknown"] += 1
            else:
                committed, registered = output
                counts["known"] += 1
                counts["with_attributed_commit"] += committed
                counts["with_registered_artifact"] += registered
    signal_rates = {
        name: {
            "ended": signal_ended[name],
            "yielded": signal_yielded[name],
            "changed": signal_changed[name],
            "verified": signal_verified[name],
            "changed_rate": _rate(signal_changed[name], signal_yielded[name]),
        }
        for name in sorted(signal_ended)
    }
    retirement_candidates = [
        name
        for name, stats in signal_rates.items()
        if stats["ended"] >= MIN_SIGNAL_ENDED
        and stats["yielded"] >= MIN_SIGNAL_SETTLED
        and stats["changed_rate"] is not None
        and stats["changed_rate"] < MAX_SIGNAL_CHANGED_RATE
    ]
    # For each flagged signal, the co-firing evidence the retirement review needs:
    # a changed wake that also carried a DM/intention/other-signal reason would have
    # happened without this signal, so only such wakes count toward a safe retirement.
    retirement_review = {
        name: {
            "changed": signal_changed[name],
            "changed_cofired": signal_changed_cofired[name],
            "changed_all_cofired": signal_changed[name] > 0
            and signal_changed_cofired[name] == signal_changed[name],
        }
        for name in retirement_candidates
    }
    results = Counter(e.get("result") or "none" for _, e in ended)
    same = [(s, e) for s, e in ended if s.get("same_dossier_as_last") is True]
    skip_eligible, skip_forced, skip_forced_in_window = _projected_skip(history, since=since)
    changed_all = sum(1 for _, e in ended if e.get("result") == "changed")
    changed_same = sum(1 for _, e in same if e.get("result") == "changed")
    # A skip-eligible end that never settled (state not yielded, or no known result)
    # can still carry result="changed" -- an UNKNOWN end keeps the receipt it wrote
    # (test_deep_run_settled_rate_excludes_unsettled_and_splits_by_trigger). No settled
    # wake could have done that work, so it is excluded here rather than counted in
    # the numerator and subtracted again from the denominator by a reader.
    settled = [(s, e) for s, e in skip_eligible
               if e.get("state") == "yielded" and e.get("result") in yielding.RESULTS]
    changed_eligible = sum(1 for _, e in settled if e.get("result") == "changed")
    # A skipped wake that would have blocked also loses work: blocked is a yielded result
    # with real evidence behind it, and a gate that reads only changed would skip it.
    lost_eligible = sum(1 for _, e in settled if e.get("result") in ("changed", "blocked"))
    settled_eligible_in_window = [(s, e) for s, e in settled if s.get("ts", 0) >= since]

    live_path = home / LIVE_LOG
    live_rows = state_files.read_json_lines(live_path) if live_path.exists() else []
    live = [r for r in live_rows if isinstance(r, dict) and float(r.get("ts", 0)) >= since]
    skipped = sum(1 for r in live if r.get("action") == "skip")

    budget = _budget(home, now)
    return {
        "window_h": window_s // 3600,
        "starts": len(starts),
        "starts_by_trigger": dict(sorted(by_trigger.items())),
        "ended": len(ended),
        "changed_by_trigger": trigger_rates,
        "trigger_trend": _trigger_trend(history, now=now),
        "changed_by_signal": signal_rates,
        "sole_signal_receipts": {
            name: {field: counts[field] for field in (
                "known", "unknown", "with_attributed_commit", "with_registered_artifact",
            )}
            for name, counts in sorted(signal_receipts.items())
        },
        "retirement_candidates": retirement_candidates,
        "retirement_review": retirement_review,
        "results": dict(sorted(results.items())),
        "gate": "live" if live_path.exists() else "off",
        "avoided": skipped,
        "projected_skip": len(same),
        "changed_rate_all": _rate(changed_all, len(ended)),
        "changed_rate_projected_skip": _rate(changed_same, len(same)),
        "skip_eligible": len(skip_eligible),
        "skip_eligible_in_window": sum(1 for s, _ in skip_eligible if s.get("ts", 0) >= since),
        "skip_forced": skip_forced,
        "skip_forced_in_window": skip_forced_in_window,
        "changed_rate_skip_eligible": _rate(changed_eligible, len(skip_eligible)),
        "lost_rate_skip_eligible": _rate(lost_eligible, len(skip_eligible)),
        # The denominators above count every eligible start (skip_eligible is lifetime,
        # skip_eligible_in_window the window), and the numerators count settled ends only,
        # so a rate is over settled work and never credits an unsettled receipt. These
        # window rates re-read the same thing restricted to the window, and are None when
        # it has no settled eligible wake, so an empty sample stays visibly empty instead
        # of reading as a zero rate. Read them against skip_eligible_settled_in_window,
        # not skip_eligible_in_window: the two differ by the window's unsettled ends.
        "skip_eligible_settled_in_window": len(settled_eligible_in_window),
        "settled_changed_rate_skip_eligible_in_window": _rate(
            sum(1 for s, e in settled_eligible_in_window if e.get("result") == "changed"),
            len(settled_eligible_in_window),
        ),
        "settled_lost_rate_skip_eligible_in_window": _rate(
            sum(1 for _, e in settled_eligible_in_window if e.get("result") in ("changed", "blocked")),
            len(settled_eligible_in_window),
        ),
        # An end row that never settled (state not yielded, or no known result) counts against
        # the rates above, although no settled wake could have done work: expose it so a rate
        # can be re-read over settled wakes without trusting the raw denominator.
        "skip_eligible_unsettled": sum(
            1 for _, e in skip_eligible
            if e.get("state") != "yielded" or e.get("result") not in yielding.RESULTS
        ),
        "unchanged_runs": _unchanged_runs(history, now=now),
        "repo_change_classes": _repo_change_classes(ended, repo=repo),
        "rules": _rules(home, now, window_s),
        "decision": budget,
    }


_TORN = object()  # a line that is not JSON, kept so _rules can count it as malformed


def _json_lines_with_torn(path: Path) -> list:
    """Decoded rows of a JSONL ledger, with each torn line kept as ``_TORN``.

    ``state_files.read_json_lines`` skips a torn line so it cannot hide later rows,
    which also means a torn row is invisible to a caller that wants to count it.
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
            rows.append(_TORN)
    return rows



def _mantel_haenszel(groups, flagged: str, flagged_followed: str) -> dict:
    """Rows and pooled z over ``groups``, each ``{"rows", <flagged>, <flagged_followed>, "followed"}``.

    A stratum with fewer than two rows, or with every row on one side of the flag
    or of the outcome, adds no variance, so it is skipped rather than divided by
    zero. ``None`` z when no stratum contributes variance: unmeasured, not zero.
    """
    num = var = 0.0
    for key in sorted(groups):
        group = groups[key]
        n = group["rows"]
        if n < 2:
            continue
        flagged_rows, followed = group[flagged], group["followed"]
        num += group[flagged_followed] - flagged_rows * followed / n
        var += flagged_rows * (n - flagged_rows) * followed * (n - followed) / (n * n * (n - 1))
    rows = sum(group["rows"] for group in groups.values())
    if var <= 0:
        return {"rows": rows, "z": None}
    return {"rows": rows, "z": round(num / math.sqrt(var), 2)}


def _clustered_ci(rows: list[tuple[str, Any, bool, bool]], resamples: int = CLUSTER_RESAMPLES,
                  seed: int = CLUSTER_SEED) -> dict | None:
    """Percentile interval of the pooled rung z, resampling one later fix as one unit.

    The hypergeometric variance in ``_mantel_haenszel`` treats every row as an
    independent observation, but a followed row is one the *same* later fix touched:
    667 followed rows rest on 54 fixes, and a fix follows every earlier commit sharing
    one of its paths, so rows sharing a fix are not independent. ``rows`` is one
    ``(unit, stratum, is_system1, is_followed)`` per scored row; the unit is the
    matched fix for a followed row and the row itself otherwise. Each resample draws
    the units with replacement, rebuilds the strata from their rows and recomputes the
    pooled z, so a fix carrying many rows counts once. The seed and the count are
    fixed: the same ledger gives the same interval. ``None`` when no resample has a
    variance: unmeasured, not zero.
    """
    units: dict[Any, list[tuple[Any, bool, bool]]] = {}
    for unit, key, is_system1, is_followed in rows:
        units.setdefault(unit, []).append((key, is_system1, is_followed))
    if not units:
        return None
    rng = random.Random(seed)
    names = list(units)
    zs: list[float] = []
    for _ in range(resamples):
        totals: dict[Any, list[int]] = {}
        for name in rng.choices(names, k=len(names)):
            for key, is_system1, is_followed in units[name]:
                bucket = totals.setdefault(key, [0, 0, 0, 0])
                bucket[0] += 1
                bucket[1] += is_system1
                bucket[2] += is_system1 and is_followed
                bucket[3] += is_followed
        num = var = 0.0
        for n, flagged_rows, flagged_followed, followed in totals.values():
            if n < 2:
                continue
            num += flagged_followed - flagged_rows * followed / n
            var += flagged_rows * (n - flagged_rows) * followed * (n - followed) / (n * n * (n - 1))
        if var > 0:
            zs.append(num / math.sqrt(var))
    if not zs:
        return None
    zs.sort()
    low, high = zs[int(0.025 * (len(zs) - 1))], zs[int(0.975 * (len(zs) - 1))]
    return {"units": len(units), "resamples": len(zs),
            "ci95": [round(low, 2), round(high, 2)],
            "share_negative": round(sum(1 for z in zs if z <= 0) / len(zs), 2)}


def _rung_strata(groups: dict, units: list | None = None) -> dict:
    """Pooled ``system1`` versus ``system0`` follow rate, within each path-count *and* label stratum.

    The fix/revert proxy needs a later fix on the same paths, so a commit touching more
    paths is likelier to be followed whatever decided it, and the model only sees the
    mixed-path residual: the raw rates of the two rungs are a composition of their path
    counts, not a comparison. Path count alone does not remove that composition either:
    the two rungs do not take the same mix of work (measured 2026-12-19 on the live
    ledger, pooled over all path counts: ``ordinary`` z -3.84 over 991 rows against
    ``routine`` -1.51 over 2626, ``dispatch-path`` -0.17 and ``delivery-path`` +0.40),
    so a label a rule answers and the model also answers would still be summed across
    strata. The stratum is therefore (path count, label): the Mantel-Haenszel statistic
    sums (observed - expected) and its hypergeometric variance within them, so a
    negative z means the model's rows were followed less than a path rule's rows of the
    same path count *and* label. Counts are bucketed at ``STRATA_MAX_PATHS`` and above
    so thin high-count strata stay populated. A row without a label is unbucketed: it
    is not one stratum with the unlabelled rest. Escalations are excluded: they carry
    no label of their own. ``None`` z when no stratum has both a row of each rung with
    a mixed outcome.

    ``clusters`` is the resampling interval of that same z by later fix (see
    ``_clustered_ci``): the pooled z assumes every row is an independent observation,
    and hundreds of followed rows resting on a few dozen fixes are not. Measured on
    the live ledger 2026-12-19 (`CLUSTER_RESAMPLES` 2,000, seed 0), the pooled z near
    -3.5 resamples to an interval straddling zero (-7 .. +0.3), negative in 96% of
    resamples, so the direction holds and the pooled z's size does not. The exact
    bounds move as the ledger grows; read them from the report, not here. ``None``
    without ``units``.
    """
    strata = _mantel_haenszel(groups, "system1", "system1_followed")
    strata["clusters"] = _clustered_ci(units) if units else None
    return strata


def _offer_strata(groups: dict) -> dict:
    """Scored escalation rows offered a ``RELIABLE_OFFERS`` label versus the rest, by path count and offer.

    Per-offer agreement says the ``routine`` and ``delivery-path`` offers are
    over-called; whether that matters is a question about consequences, so this
    reads the fix/revert outcome instead. The path-count-and-offer strata keep the
    proxy's own composition out of the answer (see ``_rung_strata``): a positive
    ``z`` means the reliable offers' rows were followed *more* than other offers'
    rows of the same path count and offer, a negative one less. ``None`` z when no
    stratum has both a reliable and another row with a mixed outcome.
    """
    return _mantel_haenszel(groups, "reliable", "reliable_followed")


def _top_fix(counts: Counter[str]) -> dict | None:
    """The later commit that followed the most scored rows, with its row count.

    ``unrecorded`` rows are counted separately: a ledger filled before the match was
    stored says how much is still unmeasured rather than naming a fix.
    """
    named = [(n, sha) for sha, n in counts.items() if sha != "unrecorded"]
    if not named:
        return None
    n, sha = max(named)
    return {"sha": sha, "rows": n, "unrecorded": counts["unrecorded"]}

def _rules(home: Path, now: float, window_s: float = WINDOW_S) -> dict:
    """Decisions the deterministic rung took in the trailing window, from the advisory ledger.

    A missing ledger is UNKNOWN (null counts), never an empty success: a saving cannot be
    claimed without its evidence. Torn or non-object rows are counted as malformed; a row
    outside the window, or stamped in the future, is simply not counted. A commit a rule
    answered is one the model and the mind did not take, so ``system0`` is the measured
    saving and ``escalate`` is the residual a mind still reads.

    ``outcomes`` is grouped over the whole retained ledger, not the window, because the
    fix-or-revert outcome is only filled once its 72 h window has elapsed, so a 24 h window
    would almost always be empty. It groups scored rows by deciding source and label as
    ``source:label`` and counts how many were followed, so a rung's follow-up rate is
    readable beside its count: the same label is offered by a path rule and by the model,
    and pooling them would hide which rung's answer the outcome tracks. An escalated row
    has no label of its own, so its group names the label a mind settled it with, or
    ``unsettled`` while none has: pairing a settled escalation with the bare
    ``escalate:unlabelled`` pool would hide the consequence of the label a mind chose.
    An unscored row is left out, never counted as clean. ``rung_strata`` pools the same
    scored rows of the two deciding rungs by changed-path count *and* label, because the
    raw rates are not comparable across rungs and path count alone leaves the two rungs'
    different work mixes in the sum (see ``_rung_strata``). ``offer_strata`` tests the
    same scored escalation rows by the label the model *offered* rather than the one a
    mind settled: per-offer agreement says which offer minds reject, and this says
    whether the rejected offers' commits were followed more or less (see ``_offer_strata``).

    ``outcome_fixes`` counts the distinct later commits the scored rows were followed by:
    the proxy marks every earlier commit sharing a path with one fix, so 606 followed
    rows can rest on 53 later commits, and a rate read without that count treats one
    incident as many independent observations. ``outcome_fix`` names the most frequent
    of those fixes with the rows it followed, which is where the composition sits: on
    2026-12-19 one file, ``tools/map_tiles.py``, carried 65 of the 147 followed
    ``system0`` ``ordinary`` rows.
    """
    path = home / COMMIT_LOG
    if not path.exists():
        return {"ledger": "missing", "system0": None, "path_rule": None,
                "subject_rule": None, "system1": None, "escalate": None,
                "rule_share": None, "outcomes": None, "outcome_bases": None,
                "rung_strata": None, "offer_strata": None, "outcome_fixes": None,
                "outcome_fix": None, "malformed": None}
    counts: Counter[str] = Counter()
    outcomes: dict[str, dict[str, int]] = {}
    outcome_bases: Counter[str] = Counter()
    outcome_fixes: Counter[str] = Counter()
    strata: dict[tuple[int, str], dict[str, int]] = {}
    #: One ``(unit, stratum, is_system1, is_followed)`` per scored rule/model row, so the
    #: resampled interval counts a later fix once however many rows it followed (see
    #: ``_clustered_ci``). A followed row's unit is ``("fix", sha)``, a clean row's its position.
    rung_units: list[tuple[Any, tuple[int, str], bool, bool]] = []
    offer_strata: dict[tuple[int, str], dict[str, int]] = {}
    malformed = 0
    since = now - window_s
    for row in _json_lines_with_torn(path):
        if row is _TORN:
            malformed += 1
            continue
        if not isinstance(row, dict):
            malformed += 1
            continue
        # Outcomes age in after the window, so group them before the window cut.
        # A label is not one rung: `dispatch-path` comes from a path rule and from the
        # model, so the group is keyed by the deciding source too and a rung's own
        # follow rate stays readable instead of being pooled with another's.
        outcome = row.get("outcome")
        if outcome in OUTCOMES:
            basis = row.get("outcome_basis")
            if isinstance(basis, str) and basis:
                outcome_bases[basis] += 1
            else:
                outcome_bases["missing-or-invalid"] += 1
            # Keep future or legacy outcome definitions visible, but do not pool them
            # into the same-path proxy's comparisons without an explicit interpretation.
            if basis != OUTCOME_BASIS:
                outcome = None
        if outcome in OUTCOMES:
            source = row.get("source") or "unknown-source"
            if source == "escalate":
                label = row.get("final_label") or "unsettled"
            else:
                label = row.get("label") or "unlabelled"
            group = outcomes.setdefault(f"{source}:{label}",
                                        {"rows": 0, "followed": 0})
            group["rows"] += 1
            group["followed"] += outcome == "followed"
            fix = row.get("outcome_fix") if outcome == "followed" else None
            fix = fix if isinstance(fix, str) and fix else None
            if outcome == "followed":
                outcome_fixes[fix or "unrecorded"] += 1
            # A settled escalation keeps the label the model offered beside the one a
            # mind chose: per-offer agreement says which offer minds reject, but only
            # the outcome says whether rejecting it mattered, so the offer is tallied
            # by the same path strata rather than by the mind's final label.
            offered = row.get("proposed_label")
            paths = row.get("n_paths")
            if (source == "escalate" and isinstance(offered, str)
                    and isinstance(paths, int) and not isinstance(paths, bool) and paths >= 0):
                key = (min(paths, STRATA_MAX_PATHS), offered)
                bucket = offer_strata.setdefault(key,
                                                 {"rows": 0, "reliable": 0, "reliable_followed": 0,
                                                  "followed": 0})
                reliable = offered in RELIABLE_OFFERS
                bucket["rows"] += 1
                bucket["reliable"] += reliable
                bucket["reliable_followed"] += reliable and outcome == "followed"
                bucket["followed"] += outcome == "followed"
            if source in ("system0", "system1"):
                paths = row.get("n_paths")
                if isinstance(paths, int) and not isinstance(paths, bool) and paths >= 0:
                    key = (min(paths, STRATA_MAX_PATHS), row.get("label") or "unlabelled")
                    bucket = strata.setdefault(key,
                                               {"rows": 0, "system1": 0, "system1_followed": 0,
                                                "followed": 0})
                    bucket["rows"] += 1
                    bucket["system1"] += source == "system1"
                    bucket["system1_followed"] += source == "system1" and outcome == "followed"
                    bucket["followed"] += outcome == "followed"
                    # A followed row's unit is its matched fix; a clean row is its own, and
                    # its position in ``rung_units`` is unique to it. The two namespaces are
                    # distinct, so a fix sha equal to another row's own sha cannot merge units.
                    unit = (("fix", fix) if fix is not None
                            else ("row", len(rung_units)))
                    rung_units.append((unit, key, source == "system1", outcome == "followed"))
        at = row.get("at")
        if isinstance(at, bool):
            malformed += 1
            continue
        try:
            at = float(at)
        except (TypeError, ValueError, OverflowError):
            malformed += 1
            continue
        if not math.isfinite(at) or at < since or at > now + 5:
            continue
        source = row.get("source")
        if source not in ("system0", "system1", "escalate"):
            malformed += 1
            continue
        counts[source] += 1
        if source == "system0":
            reason = row.get("reason")
            if reason == "path rule":
                counts["path_rule"] += 1
            elif reason == "subject rule":
                counts["subject_rule"] += 1
    total = sum(counts[source] for source in ("system0", "system1", "escalate"))
    return {
        "ledger": "ok",
        "system0": counts["system0"],
        "path_rule": counts["path_rule"],
        "subject_rule": counts["subject_rule"],
        "system1": counts["system1"],
        "escalate": counts["escalate"],
        "rule_share": _rate(counts["system0"], total),
        "outcomes": outcomes,
        "outcome_bases": dict(sorted(outcome_bases.items())),
        "rung_strata": _rung_strata(strata, rung_units),
        "outcome_fixes": len([sha for sha in outcome_fixes if sha != "unrecorded"]),
        "outcome_fix": _top_fix(outcome_fixes),
        "offer_strata": _offer_strata(offer_strata),
        "malformed": malformed,
    }


def _budget(home: Path, now: float) -> dict:
    budget = state_files.read_json(home / "engine" / "budget.json")
    if not isinstance(budget, dict):
        raise ValueError("engine/budget.json missing or not an object")
    decision = (budget.get("routerai") or {}).get("decision")
    if not isinstance(decision, dict):
        raise ValueError("routerai.decision missing from engine/budget.json")
    observed = float(decision.get("observed_at") or 0)
    if observed <= 0 or now - observed > BUDGET_STALE_S:
        raise ValueError("decision budget is stale or unobserved")
    return {
        "calls_today": decision.get("calls_today"),
        "daily_cap": decision.get("daily_cap"),
        "spent": decision.get("spent"),
        "spend_limit": decision.get("spend_limit"),
    }


def duty(home, *, now: float | None = None, window_s: float = WINDOW_S,
         repo: Path | None = None) -> tuple[int, str]:
    """The duty verdict: exit code and one line. Never raises."""
    now = time.time() if now is None else now
    try:
        numbers = measure(home, now=now, window_s=window_s, repo=repo)
    except (ValueError, OSError) as exc:
        return UNKNOWN, f"UNKNOWN: {exc}"
    return GREEN, "GREEN: " + json.dumps(numbers, sort_keys=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", required=True)
    parser.add_argument("--repo", default=None,
                        help="checkout the repo-change commits are read from; without it every "
                             "repo-change wake is reported unattributed")
    parser.add_argument(
        "--window-s", type=int, default=WINDOW_S,
        help="trailing window in seconds (default the 24 h report); a longer one "
             "re-reads the same ledger to tell a stable rate from a small sample's swing")
    args = parser.parse_args(argv)
    if args.window_s <= 0:
        parser.error("--window-s must be positive")
    code, line = duty(args.home, window_s=args.window_s,
                      repo=Path(args.repo) if args.repo else None)
    print(f"mishe: system1-savings: {line}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())

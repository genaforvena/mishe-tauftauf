"""Commit risk class: System 0 path and subject rules first, a decision model only for the residual.

Labels: ``routine`` (docs, tests, observation code only), ``delivery-path`` (release,
promotion, pin, delivery, heal, rollback), ``dispatch-path`` (wake admission, scheduling,
locking, authorization, dispatch, failure routing), and ``ordinary`` (product code with no
such effect; exact-file path rules settle it where the ledger supports them, and the model
keeps the rest). Before ``ordinary`` existed, most
ordinary code escaped to ``unclear`` (replay 2026-11-15: 21 of 27 answers). Docs, tests and
checks are supporting paths: a commit whose remaining paths fall in one rule gets that label
from code with source ``system0``. A residual commit whose subject names its area with a
``delivery``/``release`` token is settled from code too (the cautious label). Everything
else is the residual: the decision provider picks one label from the criteria, or the escape
option, and the answer is kept only if its confidence clears the threshold.

The class is advisory. Answered commits are written to a ledger for later ground truth
(``outcome`` is computed read-only from git history by ``commit_risk_outcomes.py`` and paired in
the same hourly duty pass); it never gates delivery, review or promotion. ``classify`` returns
the label ``None`` with source ``escalate`` when no decision service answers, so a mind reads the
commit instead. ``record_new`` does not write that unanswerable row: a later pass asks again.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import time
from collections.abc import Callable
from typing import Any
from . import decision_provider as dp
from . import commit_risk_outcomes as outcomes
from . import state_files
from . import commit_risk_text as text
from .commit_risk_text import changed_paths, path_label  # changed_paths is re-exported for callers

QUESTION = "commit-risk-class"
THRESHOLD = 0.7
# Per-label gate (2026-12-15): an `ordinary` offer at confidence >= 0.50 decides
# instead of escalating. On the 139 paired escalations in the ledger
# (checks/commit-risk-escalation-evidence.py), ordinary offers at 0.50-0.70
# agreed with the mind's final label 47 of 49 times (13 of 15 under the
# 2026-12-12 criteria text), against a constant-ordinary base rate of 96 of
# 139; every other offer stays at the 0.70 gate (dispatch-path 14 of 24 in
# that band, routine and delivery-path far lower). Advisory only: commit-risk
# never gates delivery.
ORDINARY_THRESHOLD = 0.5
INSTRUCTIONS = ("Classify a git commit by the risk class of the code it changes. Pick exactly one label "
                "from the criteria. The state gives the commit subject and the changed paths only.")
CRITERIA = {
    # Text measured 2026-12-12 on the 19 paired rows that offered routine or delivery-path
    # (artifacts in SITE_HOME): naming docs/tests/checks as the whole of routine, and saying
    # delivery-path is the behaviour and not a view of it, moved 6 offers toward the minds'
    # labels and 1 away, where the previous text agreed on 3 of 19 and the new text on 8.
    "routine": "every changed path is under docs/, tests/, checks/ or is a static baseline or "
               "config file; nothing else changes behaviour, so there is no dispatch, delivery or locking effect",
    "delivery-path": "changes release, promotion, pin, delivery, heal or rollback behaviour itself, "
                     "not a view or report of it",
    "dispatch-path": "changes wake admission, scheduling, locking, authorization or failure routing",
    "ordinary": "changes product code, helpers, tools or configuration outside docs, tests and checks "
                "with no effect on dispatch, delivery or locking",
}
MAX_STATE_CHARS = 2000


def system0(paths: list[str], *, label_path: Callable[[str], str | None] = path_label) -> str | None:
    """The deterministic rule. Docs/tests/checks support code, so a non-routine rule decides.

    Every path must fall under a rule. Only routine paths means ``routine``; two different
    non-routine rules, or any unmatched path, is the residual for the model.
    A replay can supply a proposed lookup to measure its effect on the full path set.
    """
    if not paths:
        return None
    labels = set()
    for path in paths:
        hit = label_path(path)
        if hit is None:
            return None
        if hit != "routine":
            labels.add(hit)
    if len(labels) > 1:
        return None
    return labels.pop() if labels else "routine"


def classify(subject: str, paths: list[str], provider: dp.Provider | None, *, post=None,
             threshold: float = THRESHOLD, ordinary_threshold: float = ORDINARY_THRESHOLD) -> dict:
    """One commit's class. ``source`` is ``system0``, ``system1`` or ``escalate``."""
    label = system0(paths)
    if label is not None:
        return {"label": label, "source": "system0", "confidence": 1.0, "reason": "path rule"}
    label = text.subject_label(subject)
    if label is not None:
        return {"label": label, "source": "system0", "confidence": 1.0, "reason": "subject rule"}
    if provider is None:
        return {"label": None, "source": "escalate", "confidence": None, "reason": "no decision provider"}
    state = f"commit subject: {subject}\nchanged paths:\n" + "\n".join(paths)
    state = state[:MAX_STATE_CHARS]
    # One call at the lower gate; the choice between deciding and escalating is
    # made here from the offered label, not by asking the provider twice.
    gate = min(threshold, ordinary_threshold)
    decision = dp.decide(provider, QUESTION, INSTRUCTIONS, state, CRITERIA, threshold=gate, post=post)
    # At the lower gate an accepted offer carries no `proposed`; the candidate
    # label is whichever field the provider filled.
    offered = decision.proposed if decision.proposed is not None else decision.choice
    if offered == "ordinary" and decision.confidence is not None and decision.confidence >= ordinary_threshold:
        return {"label": "ordinary", "source": "system1", "confidence": decision.confidence,
                "reason": decision.reason, "proposed_label": offered,
                "probabilities": dict(decision.probabilities)}
    if decision.decided and decision.confidence is not None and decision.confidence >= threshold:
        return {"label": decision.choice, "source": "system1", "confidence": decision.confidence,
                "reason": decision.reason, "proposed_label": offered,
                "probabilities": dict(decision.probabilities)}
    result: dict[str, Any] = {"label": None, "source": "escalate", "confidence": decision.confidence,
              "reason": decision.reason}
    if offered is not None:
        # Evidence for threshold calibration only: the commit still goes to a mind.
        result["proposed_label"] = offered
        result["probabilities"] = dict(decision.probabilities)
        if decision.decided:
            # Accepted at the lower gate but held by this label's gate.
            result["reason"] = (f"confidence {decision.confidence:.2f} below threshold {threshold:.2f}; "
                                "escalate to a mind")
    return result


def record(home: pathlib.Path, sha: str, result: dict, *, now: float | None = None) -> bool:
    """Append one answer to the ledger unless the sha already has a row. ``outcome`` stays null
    until a later observation fills it.

    The check and the append share the ledger lock: two advisory passes that both read the
    ledger before either appended used to write two rows for one sha (probe: 8 rows, 4 shas),
    and a duplicate makes ``record_final_label`` refuse both rows. Returns whether a row was
    written.
    """
    ledger = pathlib.Path(home) / "decision-log" / "commit-risk.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    row = dict(sha=sha, at=time.time() if now is None else now, outcome=None, **result)
    line = json.dumps(row, sort_keys=True) + "\n"
    with state_files.exclusive_lock(ledger):
        if sha in text.ledger_shas(ledger):
            return False
        with ledger.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return True


def record_final_label(home: pathlib.Path, sha: str, label: str, *, now: float | None = None) -> bool:
    """Pair a mind's final label with the model proposal kept on its row.

    A pairable row is an escalation with ``label: null``, or a row the model
    itself decided (``source: system1``) that kept its ``proposed_label``: the
    rows a gate actually decided are its own calibration sample, and excluding
    them would leave the gate unmeasurable. Returns True when a row was
    changed, False when the same label was already recorded. A missing row,
    missing proposal or a conflicting label raises ValueError instead of
    overwriting evidence. The rewrite preserves every other field and row order.
    """
    if label not in CRITERIA and label != dp.UNCLEAR:
        raise ValueError(f"unknown commit-risk label {label!r}")
    ledger = pathlib.Path(home) / "decision-log" / "commit-risk.jsonl"
    with state_files.exclusive_lock(ledger):
        rows = text.load_rows(ledger)
        matches = [index for index, row in enumerate(rows) if row.get("sha") == sha]
        if not matches:
            raise ValueError(f"no commit-risk row for {sha}")
        if len(matches) != 1:
            raise ValueError(f"duplicate commit-risk rows for {sha}")
        index = matches[0]
        row = rows[index]
        pairable = (row.get("source") == "escalate" and row.get("label") is None) or \
            row.get("source") == "system1"
        if not pairable or not isinstance(row.get("proposed_label"), str):
            raise ValueError(f"{sha} carries no pairable model proposal")
        prior = row.get("final_label")
        if prior is not None:
            if prior == label:
                return False
            raise ValueError(f"{sha} already carries final_label {prior!r}")
        rows[index] = dict(row, final_label=label, final_label_at=time.time() if now is None else now)
        state_files.write_text_atomic(ledger, "".join(json.dumps(item, sort_keys=True) + "\n" for item in rows))
    return True


def record_independent_read(home: pathlib.Path, sha: str, label: str, *,
                            reader: str, reason: str, now: float | None = None) -> bool:
    """Record a post-pairing independent label read beside the first pairing.

    ``record_final_label`` is write-once, so a later independent read (usually from
    the diff at that commit, as ``docs/decision-rungs.md`` asks for a band near the
    80% line) could not enter the sample the gate check and trigger read. This keeps
    the original ``final_label`` as evidence and adds ``independent_label`` with the
    reader, reason and stamp; both calibers read the independent label when present.
    Refuses a conflicting second read and a row with no recorded ``final_label``.
    Returns True when a row was changed, False when the same label was already read.
    """
    if label not in CRITERIA and label != dp.UNCLEAR:
        raise ValueError(f"unknown commit-risk label {label!r}")
    reader = text.checked_text(reader, "reader")
    reason = text.checked_text(reason, "reason")
    ledger = pathlib.Path(home) / "decision-log" / "commit-risk.jsonl"
    with state_files.exclusive_lock(ledger):
        rows = text.load_rows(ledger)
        matches = [index for index, row in enumerate(rows) if row.get("sha") == sha]
        if not matches:
            raise ValueError(f"no commit-risk row for {sha}")
        if len(matches) != 1:
            raise ValueError(f"duplicate commit-risk rows for {sha}")
        index = matches[0]
        row = rows[index]
        pairable = (row.get("source") == "escalate" and row.get("label") is None) or \
            row.get("source") == "system1"
        if not pairable or not isinstance(row.get("proposed_label"), str):
            raise ValueError(f"{sha} carries no pairable model proposal")
        if not text.has_text(row, "final_label"):
            raise ValueError(f"{sha} carries no recorded final_label to read independently")
        prior = row.get("independent_label")
        if prior is not None:
            if prior == label:
                return False
            raise ValueError(f"{sha} already carries independent_label {prior!r}")
        rows[index] = dict(row, independent_label=label, independent_reader=reader,
                           independent_reason=reason,
                           independent_at=time.time() if now is None else now)
        state_files.write_text_atomic(ledger, "".join(json.dumps(item, sort_keys=True) + "\n" for item in rows))
    return True


def recorded_shas(home: pathlib.Path) -> set[str]:
    """SHAs already answered in the ledger, so a pass never classifies one twice."""
    return text.ledger_shas(pathlib.Path(home) / "decision-log" / "commit-risk.jsonl")


def record_new(repo: pathlib.Path, home: pathlib.Path, provider: dp.Provider | None, *, count: int = 50,
               post=None, failures: dict[str, str] | None = None) -> list[dict]:
    """Advisory pass: classify each recent commit not yet in the ledger and append its row.

    Runs outside delivery and never gates it. A commit that needs the model is left unrecorded
    when no decision service is configured, and a commit the service did not answer (refused, failed)
    is left unrecorded too, so a later pass asks again. When ``failures`` is supplied, every
    unrecorded sha's provider reason is written there so the duty line can say why it stayed
    unanswered instead of hiding a failing service behind a count.
    """
    done = recorded_shas(home)
    rows = []
    for sha in text.recent_shas(repo, count):
        if sha in done:
            continue
        subject, paths = changed_paths(repo, sha)
        result = dict(classify(subject, paths, provider, post=post), subject=subject, n_paths=len(paths))
        if result["confidence"] is None:
            if failures is not None:
                failures[sha] = str(result.get("reason") or "no reason given")
            continue  # the service gave no answer (refused, failed or unconfigured): ask again on a later pass
        if record(home, sha, result):
            rows.append(dict(result, sha=sha))
    return rows



def pair_outcomes(repo: pathlib.Path, home: pathlib.Path, *, now: float | None = None) -> int | None:
    """Pair aged answers with later outcomes in the ledger the duty already owns.

    Returns rows changed, or None when there is no ledger yet. This reuses the hourly
    advisory pass instead of adding a producer or changing duty registration. A failed
    write is reported by the caller in the detail line and never changes the verdict.
    """
    ledger = pathlib.Path(home) / "decision-log" / "commit-risk.jsonl"
    if not ledger.exists():
        return None
    clock = time.time() if now is None else now
    results = outcomes.follow_ups(text.load_rows(ledger), text.git_commits(repo), clock)
    return outcomes.write_outcomes(ledger, results)


def pairing_debt(home: pathlib.Path, *, now: float | None = None) -> tuple[int, float | None]:
    """Pairable rows still owed a mind's label, and the age in hours of the oldest.

    A row is pairable when it kept a ``proposed_label`` and no mind has recorded a
    ``final_label``: an escalation or a row the model decided. Legacy rows written before
    proposal retention cannot be paired and are not debt. Only a mind supplies a
    ``final_label``, so this is the calibration input still owed, reported as a fact in
    the duty line instead of left for a mind to subtract from the ledger.
    """
    ledger = pathlib.Path(home) / "decision-log" / "commit-risk.jsonl"
    ages = text.pairing_owed(text.load_rows(ledger), time.time() if now is None else now)
    return len(ages), (max(ages) / 3600 if ages else None)


def unanswered(repo: pathlib.Path, home: pathlib.Path, provider: dp.Provider | None, *, count: int = 50) -> list[str]:
    """Recent commits the ledger still lacks and that no rule settles (the model's residual)."""
    done = recorded_shas(home)
    pending = []
    for sha in text.recent_shas(repo, count):
        if sha in done:
            continue
        subject, paths = changed_paths(repo, sha)
        if system0(paths) is None and text.subject_label(subject) is None:
            pending.append(sha)
    return pending


def advisory_duty(repo: pathlib.Path, home: pathlib.Path, *, now: float | None = None) -> tuple[int, str]:
    """The duty's observation: (exit code, one-line reason). GREEN 0, UNKNOWN 3.

    UNKNOWN when the decision provider is not configured or unreadable, or when residual commits stay
    unanswered while the day's cap has room (the service is failing). Unanswered commits with the cap
    spent are GREEN: the cap is the declared limit, not a fault. Advisory only; nothing gates on it.

    While fresh ``engine/budget.json`` evidence shows the RouterAI decision rung unfunded
    (the same predicate as ``repo_change_signal.decision_rung_unfunded``), the pass still
    records the System 0 rules but does not call the model, and its UNKNOWN carries one
    stable cause instead of the per-hour failure SHAs and call counts. Those numbers made
    the producer write a new UNKNOWN edge every hour, each waking system1 only to re-record
    HTTP 402 (2027-01-01: three blocked wakes in the 07:35-10:48Z window). Missing, stale or
    unreadable budget evidence fails open and calls the model normally.
    """
    import datetime as _dt
    from .budget_producer import DECISION_CONFIG, DECISION_PROVIDER
    from .repo_change_signal import decision_rung_unfunded
    try:
        provider = dp.select(dp.load_providers(pathlib.Path(home) / DECISION_CONFIG), DECISION_PROVIDER)
    except Exception as exc:  # no key material in the reason: the class name is enough
        return 3, f"UNKNOWN: decision provider not usable ({type(exc).__name__})"
    failures: dict[str, str] = {}
    clock = time.time() if now is None else now
    unfunded = decision_rung_unfunded(home, now=clock)
    try:
        rows = record_new(pathlib.Path(repo), pathlib.Path(home), None if unfunded else provider,
                          failures=failures)
        pending = unanswered(pathlib.Path(repo), pathlib.Path(home), provider)
        day = _dt.datetime.fromtimestamp(clock, _dt.timezone.utc).date().isoformat()
        calls = dp.calls_today(provider, day)
    except Exception as exc:
        return 3, f"UNKNOWN: advisory pass failed ({type(exc).__name__})"
    if pending and calls < provider.daily_cap:
        if unfunded:
            return 3, ("UNKNOWN: decision rung unfunded (RouterAI balance below "
                       "ROUTERAI_MIN_BALANCE); residual commits stay unanswered until funded")
        why = ""
        if failures:
            shown = "; ".join(f"{sha[:12]} {reason}" for sha, reason in list(failures.items())[:3])
            why = f" ({shown})"
        return 3, f"UNKNOWN: {len(pending)} residual commits unanswered with {calls} of {provider.daily_cap} calls used{why}"
    # With the cap spent, the remaining commits are ones the service did not answer
    # (refused or failed; `record_new` leaves those unrecorded). Not a fault, but the
    # line must not read "0 classified this pass" as if the residual were settled.
    unanswered_note = f", {len(pending)} unanswered by the service" if pending else ""
    return 0, f"GREEN: {len(rows)} classified this pass{unanswered_note}"


def main(argv=None) -> int:
    args = text.duty_args(argv)
    code, reason = advisory_duty(args.repo, args.home)
    try:
        filled = pair_outcomes(args.repo, args.home)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        reason += f", outcome pairing unavailable ({type(exc).__name__})"
    else:
        if filled:
            reason += f", {filled} outcomes paired"
    try:
        owed, oldest_h = pairing_debt(args.home)
    except (OSError, ValueError) as exc:
        reason += f", pairing debt unavailable ({type(exc).__name__})"
    else:
        if owed:
            reason += f", {owed} row(s) still unpaired, oldest {oldest_h:.0f} h"
    print(f"mishe: commit-risk: {reason}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Detector: delivered releases whose asynchronous review has not merged.

A review is asynchronous: the promotion delivers, then a reviewer unit runs and
its answer merges into the record. When the reviewer is unavailable the record
keeps ``review_pending`` true and a retry ladder re-runs it
(``schedule_review_retry_if_needed``, base 30 min doubling, eight attempts). That
ladder makes an outage survivable, but nothing published the *outage*: on
2026-11-17 thirty delivered releases sat unreviewed on a spent weekly quota and
every signal on the dashboard read GREEN, so the only way to see it was to read
``work/releases/*.json`` by hand.

This reads those records (no writes) and reports the queue:

  GREEN    every delivered record's review merged clear, or a merged finding
           carries a live decision (a disposition on ``review-<sha12>``)
  RED      delivered records owe a review. While the retry ladder is carrying
           them the detail names the count, the next rung and the newest failure
           reason (the quota message, verbatim); a record that cannot recover on
           its own — ladder exhausted, no rung and none due after ``--grace``, or
           a rung that far overdue and never fired — is named with its state, so
           an operator or a fix must re-arm it. A retry rung left armed on a release whose verdict has
           already merged is named apart and keeps the check RED: the rung would fire one unit
           whose review() returns early (release_promotion.merge_review clears and stops it since
           2026-12-23; a past due left on 434 reviewed records is inert history, not RED). A reviewer that cannot pay for
           another call is named apart from those: the ladder has already
           declined to arm a rung for it (``release_promotion`` marks it
           "blocked: payment"), so it needs a human payment rather than a re-arm.
           An inconclusive verdict (merged, ``unknown``) is owed too; the detail
           splits it by whether Git can still rebuild its trees, and for the
           re-runnable ones by what the answer itself said it lacked: one that
           names the request budget (truncation, or context_complete false /
           omitted_over_limit) is re-opened by the scan only for a changed
           request builder, with truncation counted apart; one that names absent
           context without a budget word is reported apart because the answer
           cannot say which side lacked it. A merged ``action-needed`` verdict is a *finding*: the
           review arrived, so it is not counted as review debt, but the merge
           opened a six-hour fix-or-revert duty and nothing writes the decision
           back to the record. Findings with no live disposition are named in
           their own line with owner counts and the oldest date, and keep the
           check RED. Measured 2026-12-19, 230 records carried such a verdict
           and the check counted every one as merged, so a queue of named
           defects read as done; and 24 of those carried only ``unknown`` rows,
           because the merge that wrote them collapsed every non-clear answer
           into ``action-needed`` before 2026-11-18. Those alleged nothing, so
           they are counted as missing evidence (``inconclusive``), the debt
           they actually owe, not as a fix-or-revert duty on an owner.
  UNKNOWN  there is no ``work/releases`` directory, or it holds no delivered
           record at all (nothing to judge is not GREEN)

Exit status: 0 GREEN, 2 RED, 3 UNKNOWN.

There is no intermediate exit code. The producer contract (``producers.run``)
treats a non-zero code that is neither declared red nor declared unknown as an
unreadable observation: the signal becomes UNKNOWN with the reason "check exit
N" — losing this check's own words — and the producer unit exits 2, which the
failure hook reports as a broken producer. So a backlog still inside the
ladder's care is RED, not a fourth code: the review is owed evidence, the ladder
is a retry rather than a resolution, and the detail says when the next attempt
fires. Measured 2026-11-17 22:29Z in a scratch home: exit 1 published
``state: UNKNOWN, value: null, reason: "check exit 1"`` for the 31-record queue.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import release_promotion, release_records
from mishe_tauftauf.claude_error_text import is_oversize_review_error, is_payment_error, reset_at  # noqa: E402

RECORDS = Path("work/releases")
REVIEWS = Path("work/reviews")
GRACE_S = 1800.0  # a rung this far past due that never advanced is lost
SUMMARY_S = 400


_RECORD_FIELDS = frozenset((
    "id", "sha", "previous", "phase", "owner",
    "review_pending", "review_state", "review_retry_state", "review_error",
    "review_retry_due", "reviewed_at", "delivered_at", "created_at",
    "review", "review_rerun", "review_rerun_builder", "paths",
))

def _records(site: Path) -> list[dict]:
    # A delivered record carries config_before and config_after (~0.5 MB each:
    # 860 MB of the 902 MB work/releases). Keeping every field for all 1380
    # records held 1.1 GB resident; during a delivery's full check (2.8 GB
    # memory peak) memory PSI reached 30%, the producer stalled 49 s on 4 s of
    # CPU with 62 MB swapped and hit its 45 s EngineTimeout (2026-12-24
    # 22:18Z). The streaming mishe-release-records binary validates and skips
    # the four large blobs (check, config_before, config_after, command_artifacts)
    # without allocating them, so this producer no longer traverses ~1GB of
    # payload per scan; fall back to the field-filtering json.loads read for
    # sites without a verified binary install. Add a field here when evaluate()
    # starts reading a new one.
    try:
        rows = release_records.records(site, site / RECORDS)
    except release_records.ReleaseRecordsUnknown:
        # Only a site with no verified binary install (a fresh clone before
        # tools/install-rust-binaries.sh) uses the field-filtering legacy read.
        # When a binary is installed or MISHE_RELEASE_RECORDS_BIN is set, a
        # failure is an unreadable ledger: falling back to the ~1 GB Python
        # scan would reintroduce the slow path on the very sites that have the
        # streaming reader, so let evaluate() report UNKNOWN instead.
        if (os.environ.get(release_records.ENV_OVERRIDE)
                or release_records.site_install(site) is not None):
            raise
        return _records_legacy(site)
    found = []
    for row in rows:
        if "error" in row or not isinstance(row.get("fields"), dict):
            continue
        fields = row["fields"]
        if isinstance(fields.get("sha"), str):
            found.append({key: fields[key] for key in _RECORD_FIELDS if key in fields})
    return found


def _records_legacy(site: Path) -> list[dict]:
    """Field-filtering json.loads read for sites without a verified binary."""
    found = []
    for path in sorted((site / RECORDS).glob("*.json")):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            found.append({key: record[key] for key in _RECORD_FIELDS if key in record})
    return found


def classify(record: dict, now: float, grace: float = GRACE_S) -> str:
    """One of merged, finding, inconclusive, payment, oversize, rung, overdue, stranded or exhausted.

    ``inconclusive`` is a review that merged with an ``unknown`` verdict: the reviewer
    lacked the evidence to clear the patch (2026-12-06: 116 delivered records). It is
    not a clear review, so it stays owed; the ladder does not retry it because the
    answer was received, so only a re-run with the missing evidence can settle it.

    ``finding`` is a merged ``action-needed`` verdict whose reviewer rows name a
    concrete defect (``_alleges_defect``): the merge opened a six-hour
    fix-or-revert intention on the owner. Counting it as ``merged`` hid it:
    measured 2026-12-19, 230 delivered records carried ``action-needed`` and
    only 4 had a disposition, so an owner who decided one had nowhere to record
    the decision and this check never named it.

    An ``action-needed`` record whose rows allege no defect is not a finding:
    the merge that wrote it collapsed a ``unknown`` answer into the same state
    (``merged_review_state`` before 2026-11-18), so it is missing evidence and
    settles the way any inconclusive verdict does (measured 2026-12-19: 24 of
    230).
    """
    if record.get("review_pending") is not True:
        if record.get("review_state") == "inconclusive":
            return "inconclusive"
        if record.get("review_state") != "action-needed":
            return "merged"
        return "finding" if _alleges_defect(record) else "inconclusive"
    if record.get("review_retry_state") == "exhausted":
        return "exhausted"
    # A past-due subscription is a dead lane, not a lost rung: the ladder has
    # already declined to arm another attempt (release_promotion marks it
    # "blocked: payment"), so no re-arm or code fix recovers it. Name it apart
    # from "stranded", which tells an operator to re-arm what can be re-armed.
    if record.get("review_retry_state") == "blocked: payment" or is_payment_error(
            record.get("review_error")):
        return "payment"
    # An over-budget review request is marked "blocked: oversize" for the
    # builder that refused it, which arms nothing until a delivered builder
    # change re-probes it once (release_promotion.REVIEW_OVERSIZE_PROBE_S).
    # Still name it apart from a lost rung: it is blocked on request size, not
    # on a vanished retry unit.
    if record.get("review_retry_state") == "blocked: oversize" or is_oversize_review_error(
            record.get("review_error")):
        return "oversize"
    due = record.get("review_retry_due")
    if isinstance(due, (int, float)):
        return "overdue" if now >= due + grace else "rung"
    # No rung recorded. A review may still be in flight right after delivery, so
    # only call it stranded once that window has passed.
    delivered = record.get("delivered_at") or record.get("created_at") or 0
    return "stranded" if isinstance(delivered, (int, float)) and now - delivered >= grace else "rung"


def _rematerializable(site: Path, records: list[dict]) -> list[bool]:
    """Whether each re-run can rebuild the reviewed trees instead of failing on a prune.

    ``review()`` reads the release's own tree and its ``previous`` tree. A
    missing tree is not fatal: it re-materializes each from Git
    (``release_promotion._rematerialize``), so the criterion is the commit, not
    the directory. Testing only ``source`` existence undercounted the
    re-runnable debt: measured 2026-12-08 all 136 inconclusive records still
    named both commits in the shared checkout (131 had no tree on disk), while
    the split called those 131 final. The repository is the site's parent,
    resolved the same way the review path resolves it.
    """
    # The live queue can contain hundreds of inconclusive records. Starting a
    # Git process for each of their two commits made this otherwise read-only
    # producer take longer than its 45s unit bound under CPU pressure. Feed all
    # valid object names to one cat-file process and preserve the old rule that
    # both commits must be present. The strict hash check also keeps malformed
    # record fields out of cat-file's line protocol.
    repo = site.resolve().parent
    object_names: list[str] = []
    record_names: list[tuple[str | None, str | None]] = []
    for record in records:
        names = tuple(
            value if isinstance(value, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value)
            else None
            for value in (record.get("sha"), record.get("previous"))
        )
        record_names.append(names)
        object_names.extend(f"{name}^{{commit}}" for name in names if name is not None)

    present: dict[str, bool] = {}
    if object_names:
        try:
            result = subprocess.run(
                ["git", "-C", str(repo), "cat-file", "--batch-check=%(objecttype)"],
                input="\n".join(object_names) + "\n", text=True, capture_output=True, check=True,
            )
            for object_name, object_type in zip(object_names, result.stdout.splitlines()):
                present[object_name] = object_type == "commit"
        except (OSError, subprocess.CalledProcessError):
            pass
    return [all(name is not None and present.get(f"{name}^{{commit}}", False) for name in names)
            for names in record_names]


def _when(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def _decided(site: Path, record: dict, now: float) -> bool:
    """Whether an owner recorded a decision for this merged finding.

    ``dispositions.active`` is the same reader ``owed.check`` uses to damp the
    re-offer of the duty, so a decision counted here is one the duty already
    honours: the record's state stays the reviewer's verdict (history is kept),
    and the answer lives on the key the duty carries, ``review-<sha12>``.
    """
    from mishe_tauftauf import dispositions
    return dispositions.active(site, "review-" + str(record.get("sha"))[:12], now=now) is not None


_UNFIXED_CLAIM = re.compile(
    r"\b(?:still present|no fix yet|still fails|still broken|not fixed|unfixed)\b", re.I)
_NEGATED_CLAIM = re.compile(
    r"\b(?:not|no longer|never|fixed|resolved|retract\w*|supersed\w*|closed|obsolete)\b", re.I)


def _claims_unfixed(evidence: object) -> bool:
    """Whether a disposition's own words still assert the finding is present.

    A disposition that says the defect is fixed needs no path check: the owner
    already recorded the repair. The stale claims observed 2026-12-25 were
    batches written as "Still present at HEAD; no fix yet" against old release
    trees, then accepted as live decisions after HEAD had moved. Split into
    clauses so "fixed, not still present" is not read as a claim.
    """
    if not isinstance(evidence, str):
        return False
    for clause in re.split(r"[.;\n]+", evidence):
        if _UNFIXED_CLAIM.search(clause) and not _NEGATED_CLAIM.search(clause):
            return True
    return False


def _stale_unfixed_dispositions(site: Path, delivered: list[dict], now: float) -> list[tuple[str, str | None, list[str]]]:
    """Live ``review-*`` dispositions that claim unfixed on paths changed since their release.

    The reviewer saw only the release's before/after tree. A finding recorded
    against an old commit can name a defect already fixed on main (measured
    2026-12-26: 7 of 12 batch dispositions asserted "Still present at HEAD; no
    fix yet" after HEAD fixed them). Compare the release commit with HEAD on
    the paths that release touched; any change means the claim needs a fresh
    look at HEAD, not blind trust in the disposition.
    """
    from mishe_tauftauf import dispositions
    by_sha: dict[str, dict] = {}
    for rec in delivered:
        sha = rec.get("sha")
        if isinstance(sha, str) and sha:
            by_sha.setdefault(sha[:12], rec)
    repo = site.resolve().parent
    stale: list[tuple[str, str | None, list[str]]] = []
    for disp in dispositions.listing(site, now=now):
        key = disp.get("key")
        if disp.get("expired") or not isinstance(key, str) or not key.startswith("review-"):
            continue
        if not _claims_unfixed(disp.get("evidence")):
            continue
        rec = by_sha.get(key[len("review-"):])
        if rec is None:
            continue
        sha = rec.get("sha")
        paths = [p for p in (rec.get("paths") or []) if isinstance(p, str) and p]
        if not isinstance(sha, str) or not paths:
            continue
        try:
            out = subprocess.run(
                ["git", "-C", str(repo), "diff", "--name-only", sha, "HEAD", "--", *paths],
                capture_output=True, text=True, check=True,
            )
        except (OSError, subprocess.CalledProcessError):
            stale.append((key, None, []))
            continue
        changed = [line for line in out.stdout.splitlines() if line.strip()]
        if changed:
            stale.append((key, sha, changed))
    return stale


def _alleges_defect(record: dict) -> bool:
    """Whether the reviewer's own rows name a concrete defect, re-read from the stored body.

    ``review_state`` is the merge's word, and the merge that wrote most of these
    records collapsed every non-clear answer into ``action-needed`` before
    ``merged_review_state`` was fixed to raise that state only on a
    ``suspicious`` row (2026-11-18). The stored rows are still the reviewer's
    answer, so a record whose rows carry no ``suspicious`` verdict alleged
    nothing and owes missing evidence, not a fix or a revert. Measured
    2026-12-19: 24 of 230 merged ``action-needed`` records carried only
    ``unknown`` rows, all reviewed 2026-11-15..18, and were counted as named
    defects. A record with no readable body keeps its merge word: an absent
    answer must not settle a finding.
    """
    rows = (((record.get("review") or {}).get("response") or {}).get("results")) or []
    if not any(isinstance(row, dict) for row in rows):
        return True
    return any(isinstance(row, dict) and row.get("verdict") == "suspicious" for row in rows)


def _quota_window(records: list[dict], now: float) -> tuple[int, float | None, int]:
    """How many records name a spent provider window, the earliest reset still ahead, and how many name one already past.

    An inconclusive record's error is where the provider's refusal survived:
    measured 2026-12-13, 105 of 158 carried the claude weekly limit with "resets
    Dec 16, 3am (UTC)". The reset is read by ``reset_at`` (the same boundary the
    review ladder uses), never re-parsed here, and a past or unreadable reset is
    not reported as a wait: a window already open is not a reason to wait. It is
    still counted apart, because the record's text is the only witness of the
    window and a reader who sees "no future reset named" otherwise cannot tell a
    spent window that has since reset from one that never named a date at all
    (measured 2026-12-21: all 155 inconclusive records carry a reset, every one
    already past, the newest "resets Dec 23, 3am (UTC)" from a Dec 21 refusal).
    Each record is read at its own review time, not today: the boundary advances
    a dated reset that is already past to the next year, so reading a 2026
    record at a 2027 clock names 2027-12-16 for a Dec 16 window the provider
    meant as 2026. A record with no review time is read at ``now``, where the
    advancement is exactly the next window and stays honest.
    """
    named, stale = [], 0
    for record in records:
        text = str(record.get("review_error") or "")
        at = record.get("reviewed_at")
        stamp = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else now
        when = reset_at({"result": text}, now=stamp)
        if when is None:
            continue
        if when > now:
            named.append(when)
        else:
            stale += 1
    count = sum(1 for r in records if any(m in str(r.get("review_error") or "").lower() for m in
                                          ("usage limit", "weekly limit", "rate limit", "quota")))
    return count, (min(named) if named else None), stale


def _reason(record: dict) -> str:
    """The failure sentence, not the traceback that precedes it."""
    # No recorded error is normal for a review still in flight right after delivery; say so
    # rather than reading as a fault ("no reason recorded" sounded like a broken record).
    text = " ".join(str(record.get("review_error") or "no failure recorded yet; the review may be in flight").split())
    if "RuntimeError:" in text:
        text = text.split("RuntimeError:")[-1].strip()
    # The message was built from a repr, so its quotes and newlines arrive escaped.
    for escaped, plain in (("\\n", " "), ("\\'", "'"), ('\\"', '"')):
        text = text.replace(escaped, plain)
    return text[-SUMMARY_S:]


_MISSING_EVIDENCE = ("not in the supplied context", "not in context", "cannot be checked",
                     "insufficient context", "missing context")
_BUDGET_EVIDENCE = ("context_complete", "omitted_over_limit", "truncat")


def _missing_evidence(record: dict) -> str:
    """What the reviewer's own answer says it lacked: why it could not settle.

    The verdict is the reviewer's answer, so its reason is the only evidence of
    why an inconclusive record cannot settle from the record itself. Measured
    2026-12-19 on 258 delivered inconclusive records: 191 carry an ``unknown``
    row whose reason names absent context ("not in the supplied context" for a
    page that documented ``engine_router`` without handing over its module),
    64 have an empty response body (historical, no evidence at all) and 3 name
    another reason. A record whose reason is unreadable is ``none``, never
    guessed as missing: the split must not read an absent answer as a defect.

    Of the 191, 93 name the request budget itself (``context_complete`` false,
    ``omitted_over_limit`` or truncation): the builder sent a truncated or
    omitted context, so only a wider request can settle them. ``truncated`` is
    returned apart from ``budget`` because it names a truncated excerpt rather
    than context omitted to fit. The rest name something the record did not
    supply without a budget word (the commonest groups are rationale plus test
    plus recovery path, then rationale plus test), which may be a builder gap
    or a genuine evidence gap; the answer alone cannot tell which, so they are
    reported as ``missing`` without the budget claim.
    """
    identity = record.get("id")
    if not isinstance(identity, str) or not identity:
        return "none"
    body = release_promotion.read_json(Path(record.get("_reviews") or "") / f"{identity}.result.json")
    if not isinstance(body, dict):
        return "none"
    rows = (((body.get("result") or {}).get("review") or {}).get("response") or {}).get("results") or []
    reasons = [str(row.get("reason") or "").lower() for row in rows
               if isinstance(row, dict) and row.get("verdict") == "unknown"]
    if not reasons:
        return "none"
    if not any(marker in reason for reason in reasons for marker in _MISSING_EVIDENCE):
        return "other"
    joined = " ".join(reasons)
    if any(word in joined for word in _BUDGET_EVIDENCE):
        return "truncated" if "truncat" in joined else "budget"
    return "missing"


def evaluate(site: Path, now: float, grace: float = GRACE_S) -> tuple[int, list[str]]:
    if not (site / RECORDS).is_dir():
        return 3, [f"no {RECORDS} directory under {site}; review state cannot be read"]
    try:
        records = _records(site)
    except release_records.ReleaseRecordsUnknown as exc:
        return 3, [f"release ledger unreadable: {exc}"]
    delivered = [r for r in records if r.get("phase") == "delivered"]
    for record in delivered:
        record["_reviews"] = str(site / REVIEWS)
    if not delivered:
        return 3, ["no delivered release record; nothing to judge"]

    pending, broken, payment, oversize, inconclusive, findings = [], [], [], [], [], []
    # A record whose verdict merged but which still carries a future
    # review_retry_due has a retry rung standing that can fire for nothing:
    # release_promotion.merge_review stopped leaving this behind on 2026-12-23
    # (434 already-reviewed records carried a past due; the past ones are
    # inert history, a future one is still armed). Name it apart from review
    # debt so a regression of that clear-and-stop step reads RED again.
    stale_armed = [r for r in delivered
                   if r.get("review_pending") is not True
                   and isinstance(r.get("review_retry_due"), (int, float))
                   and r["review_retry_due"] > now]
    for record in delivered:
        state = classify(record, now, grace)
        if state == "merged":
            continue
        if state == "finding":
            # Not a review debt: the review merged and named a concrete defect. It
            # stays apart so the count below keeps meaning "no verdict yet", and
            # still reaches the verdict line because nobody recorded a decision.
            findings.append(record)
            continue
        pending.append(record)
        if state == "inconclusive":
            inconclusive.append(record)
        elif state == "payment":
            # Its reason is the provider's own sentence: name the release and let
            # the reader see that only a human payment moves this lane.
            payment.append(record)
        elif state == "oversize":
            # Its request exceeds the checker budget: no retry can fit it, so
            # name the release apart from a lost rung (measured 2026-12-14:
            # 97373defe6f4 waited out an 8h rung for a request that never fits).
            oversize.append(record)
        elif state in ("overdue", "stranded", "exhausted"):
            broken.append((state, record))

    # A sha can carry more than one delivered record (a retry after a failed
    # observation); the count is of releases, so one pending record for one
    # release reads "1 of 1" rather than "2 of 2".
    pending_shas = {r.get("sha") for r in pending}
    delivered_shas = {r.get("sha") for r in delivered}
    lines = [f"{len(pending_shas)} of {len(delivered_shas)} delivered release(s) owe a review"]
    # A merged verdict that named a concrete defect is not a review debt (the
    # answer arrived) and not settled either: the merge opened a six-hour
    # fix-or-revert intention on the owner, and nothing writes a decision back
    # to the record. The one durable record of a decision is a disposition on
    # the duty's own key, ``review-<sha12>`` (measured 2026-12-19: 7 of 230 had
    # one; the other 223 were counted as merged and named nowhere).
    decided = [r for r in findings if _decided(site, r, now)]
    open_findings = [r for r in findings if r not in decided]
    if open_findings:
        owners = Counter(str(r.get("owner")) for r in open_findings)
        oldest = min(r.get("delivered_at") or r.get("created_at") or now for r in open_findings)
        lines.append(
            f"review named a concrete defect, no decision recorded ({len(open_findings)} release(s),"
            f" oldest {_when(oldest)}): "
            + ", ".join(f"{owner} {count}" for owner, count in owners.most_common())
            + "; record the fix-or-revert as a disposition on review-<sha12>, the key the duty carries")
    # The newest failure reason describes a failed call; an inconclusive record's
    # error is stale (its call succeeded), so it is named in its own line below.
    unmerged = [r for r in pending if r not in inconclusive]
    newest = max(unmerged, key=lambda r: r.get("delivered_at") or r.get("created_at") or 0) if unmerged else None
    if newest is not None:
        lines.append(f"newest unreviewed release {str(newest.get('sha'))[:12]}: {_reason(newest)}")
    armed = [r for r in unmerged if r not in oversize]
    dues = [r["review_retry_due"] for r in armed if isinstance(r.get("review_retry_due"), (int, float))]
    dues = [d for d in dues if d > now]
    if dues:
        lines.append(f"next rung {_when(min(dues))}, {len(dues)} rung(s) armed")
    if inconclusive:
        shas = ", ".join(f"{str(r.get('sha'))[:12]}" for r in inconclusive[:8])
        lines.append(f"reviewer returned no clear verdict ({len(inconclusive)} release(s), missing evidence): {shas}")
        # Why most of these cannot settle: the provider window is spent. The
        # reset is the date a reader would otherwise look up in the error text
        # of each record.
        windowed, reset, stale = _quota_window(inconclusive, now)
        if windowed:
            lines.append(f"{windowed} release(s) name a spent provider window"
                         + (f"; earliest reset {_when(reset)}" if reset is not None else
                            "; no future reset named, so a re-run may meet the same refusal")
                         + (f"; {stale} name a reset that already passed, so only a fresh refusal can date the next window"
                            if stale else ""))
        # An inconclusive verdict can only be settled by a re-run with the
        # missing evidence, and that needs the reviewed trees. Split the debt by
        # whether Git can still rebuild them: a verdict whose commits are gone
        # is final, preserved evidence (still owed, still RED, named as evidence
        # debt); one whose trees the review path can re-materialize could be
        # re-run.
        rematerializable = _rematerializable(site, inconclusive)
        rerunnable = [r for r, available in zip(inconclusive, rematerializable) if available]
        final = [r for r in inconclusive if r not in rerunnable]
        if final:
            lines.append(f"evidence debt, verdict final: {len(final)} release(s) have no commit left to rebuild their trees, so no re-run can settle them")
        if rerunnable:
            # The review path accepts a re-run (release_promotion.review), but
            # nothing schedules one: measured 2026-12-09 the count had only
            # grown (147 -> 148) and an explicit re-run of 7fd9252b, with the
            # same request, answered unknown again. "re-runnable now" read as
            # "being retried", so the line says what is actually missing.
            # A scheduled re-run (`work poll` arms capped inconclusive
            # re-runs via `schedule_inconclusive_reruns`): name the claim so
            # "unscheduled" never describes a record already in flight.
            claimed = [r for r in rerunnable if isinstance(r.get("review_rerun"), dict)]
            if claimed:
                lines.append(f"re-run scheduled: {len(claimed)} release(s) have an inconclusive re-run claimed by the work poll")
            # Whether the scan is running now is the ledger's fact, read by its
            # owner rather than re-derived here: a paused scan armed nothing,
            # and "scheduled by work poll" read as progress while it waited.
            # The attempt cap is the ledger's per-record limit, so a record at
            # it will never be armed again however long the scan runs: naming
            # only the total read as a queue that would drain. Measured
            # 2026-12-19: 258 re-runnable, 4 at the cap, 248 never attempted.
            ledger = release_promotion._inconclusive_rerun_ledger(site)
            pause = ledger["paused_until"]
            cap = release_promotion.INCONCLUSIVE_RERUN_MAX_ATTEMPTS
            builder = release_promotion.review_request_builder_fingerprint()
            # A pause from two consecutive unknown answers is bound to the
            # builder that produced those requests; the work poll lifts it on
            # its next run once the builder fingerprint changes (observed
            # 2026-12-31: the ledger still held paused_until 2027-01-01 08:04Z
            # with paused_builder 07ce1539 while the live builder was
            # f877075e, so the raw horizon read as "nothing runs until
            # tomorrow" when the next poll would arm records). Name that state
            # instead of the raw horizon; a quota or legacy pause keeps its
            # recorded horizon.
            if pause <= now:
                scan = "the scan is not paused"
            elif (ledger.get("paused_reason") == "unknown"
                  and isinstance(ledger.get("paused_builder"), str)
                  and ledger["paused_builder"] != builder):
                scan = (f"the scan pause lifts on the next work poll (builder changed since the "
                        f"unknown answers; recorded horizon {_when(pause)})")
            else:
                scan = f"the scan is paused until {_when(pause)} after two consecutive unknown answers"
            used = sum(1 for r in rerunnable if ledger["attempts"].get(release_promotion._identity(r), 0))
            capped = sum(1 for r in rerunnable
                         if ledger["attempts"].get(release_promotion._identity(r), 0) >= cap
                         and not (release_promotion._answer_named_budget(site, release_promotion._identity(r))
                                  and r.get("review_rerun_builder") != builder))
            head = len(rerunnable) - capped
            lines.append(f"re-runnable, capped re-run scheduled by work poll: {head} release(s) still re-armable,"
                         f" {capped} at the {cap}-attempt cap; at most 3 per poll; {scan};"
                         f" {used} of them have used at least one re-run attempt")
        # Re-runnable is not the same as likely to settle. The reviewer's own
        # answer says what it lacked: when it names the request budget
        # (truncation, context_complete false or omitted_over_limit), re-sending
        # the same request asks the same question; the scan arms one probe per
        # request builder fingerprint so a wider builder can settle it. A reason
        # naming absent context without a budget word is reported apart: the
        # answer cannot say whether the builder or the record lacked it.
        lacking = {id(r): _missing_evidence(r) for r in rerunnable}
        starved = [r for r in rerunnable if lacking[id(r)] in ("budget", "truncated")]
        if starved:
            truncated = sum(1 for r in starved if lacking[id(r)] == "truncated")
            lines.append(f"of those, {len(starved)} release(s) answered unknown naming the request budget"
                         f" ({truncated} name truncation; the rest name context_complete false or omitted_over_limit);"
                         f" a re-run with the same builder sends the same request, so the scan arms one probe per builder fingerprint")
        vague = [r for r in rerunnable if lacking[id(r)] == "missing"]
        if vague:
            lines.append(f"and {len(vague)} release(s) answered unknown naming absent context without a budget word; the answer does not say whether the builder or the record lacked it, so read one before re-running")
    if payment:
        shas = ", ".join(f"{str(r.get('sha'))[:12]}" for r in payment[:8])
        lines.append(f"reviewer cannot pay for another call ({len(payment)} release(s)): {shas}")
    if oversize:
        probe = [r for r in oversize
                 if isinstance(r.get("review_retry_due"), (int, float))
                 and r["review_retry_due"] > now]
        terminal = [r for r in oversize if r not in probe]
        if probe:
            shas = ", ".join(f"{str(r.get('sha'))[:12]}" for r in probe[:8])
            earliest = _when(min(r["review_retry_due"] for r in probe))
            lines.append(f"review request exceeds the checker budget under the current builder; "
                         f"builder-change probe armed for {earliest} ({len(probe)} release(s)): {shas}")
        if terminal:
            shas = ", ".join(f"{str(r.get('sha'))[:12]}" for r in terminal[:8])
            lines.append(f"review request exceeds the checker budget, no retry can fit it "
                         f"({len(terminal)} release(s)): {shas}")
    if stale_armed:
        shas = ", ".join(f"{str(r.get('sha'))[:12]}" for r in stale_armed[:8])
        lines.append(f"retry rung still armed for already-reviewed release(s) ({len(stale_armed)}): {shas}; "
                     f"the verdict merged but its retry rung stands and would fire one unit for nothing")
    if broken:
        shas = ", ".join(f"{str(r.get('sha'))[:12]} ({state})" for state, r in broken[:8])
        lines.append(f"cannot recover without a fix or an operator: {shas}")
    stale_unfixed = _stale_unfixed_dispositions(site, delivered, now)
    if stale_unfixed:
        for key, _sha, changed in stale_unfixed[:8]:
            if changed is None:
                lines.append(f"disposition {key} claims the finding is unfixed, but its release paths could not be compared with HEAD; re-verify at HEAD before trusting it")
            else:
                lines.append(f"disposition {key} claims the finding is unfixed, but {len(changed)} path(s) changed between its reviewed release and HEAD (e.g. {', '.join(changed[:4])}); re-verify at HEAD before trusting it")
        if len(stale_unfixed) > 8:
            lines.append(f"and {len(stale_unfixed) - 8} more stale unfixed-review disposition(s)")
    # An open finding is a named defect with no recorded decision: not a review
    # debt, so it does not enter the count above, but not evidence anyone
    # answered either. It keeps the check RED so the queue cannot read green
    # while 223 named defects sit undecided (measured 2026-12-19).
    return (2 if pending or open_findings or stale_armed or stale_unfixed else 0), lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", "--home", dest="site", type=Path,
                        default=Path(__file__).resolve().parent.parent / ".mishe-tauftauf",
                        help="site home (--home is the name the scheduler coverage check passes)")
    parser.add_argument("--grace", type=float, default=GRACE_S,
                        help="seconds a rung may be past due, or a review absent, before it is lost")
    args = parser.parse_args(argv)
    code, lines = evaluate(args.site, time.time(), args.grace)
    state = {0: "GREEN", 2: "RED", 3: "UNKNOWN"}[code]
    print(f"review-backlog {state}")
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

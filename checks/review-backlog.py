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

  GREEN    every delivered record's review merged
  RED      delivered records owe a review. While the retry ladder is carrying
           them the detail names the count, the next rung and the newest failure
           reason (the quota message, verbatim); a record that cannot recover on
           its own — ladder exhausted, no rung and none due after ``--grace``, or
           a rung that far overdue and never fired — is named with its state, so
           an operator or a fix must re-arm it. A reviewer that cannot pay for
           another call is named apart from those: the ladder has already
           declined to arm a rung for it (``release_promotion`` marks it
           "blocked: payment"), so it needs a human payment rather than a re-arm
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
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf.claude_error_text import is_payment_error  # noqa: E402

RECORDS = Path("work/releases")
GRACE_S = 1800.0  # a rung this far past due that never advanced is lost
SUMMARY_S = 400


def _records(site: Path) -> list[dict]:
    found = []
    for path in sorted((site / RECORDS).glob("*.json")):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            found.append(record)
    return found


def classify(record: dict, now: float, grace: float = GRACE_S) -> str:
    """One of merged, inconclusive, payment, rung, overdue, stranded or exhausted for a delivered record.

    ``inconclusive`` is a review that merged with an ``unknown`` verdict: the reviewer
    lacked the evidence to clear the patch (2026-12-06: 116 delivered records). It is
    not a clear review, so it stays owed; the ladder does not retry it because the
    answer was received, so only a re-run with the missing evidence can settle it.
    """
    if record.get("review_pending") is not True:
        return "inconclusive" if record.get("review_state") == "inconclusive" else "merged"
    if record.get("review_retry_state") == "exhausted":
        return "exhausted"
    # A past-due subscription is a dead lane, not a lost rung: the ladder has
    # already declined to arm another attempt (release_promotion marks it
    # "blocked: payment"), so no re-arm or code fix recovers it. Name it apart
    # from "stranded", which tells an operator to re-arm what can be re-armed.
    if record.get("review_retry_state") == "blocked: payment" or is_payment_error(
            record.get("review_error")):
        return "payment"
    due = record.get("review_retry_due")
    if isinstance(due, (int, float)):
        return "overdue" if now >= due + grace else "rung"
    # No rung recorded. A review may still be in flight right after delivery, so
    # only call it stranded once that window has passed.
    delivered = record.get("delivered_at") or record.get("created_at") or 0
    return "stranded" if isinstance(delivered, (int, float)) and now - delivered >= grace else "rung"


def _tree_exists(site: Path, record: dict) -> bool:
    """Whether the reviewed release tree is still on disk (the record's own ``source``).

    ``releases/<sha>`` was assumed, but a record's tree is whatever its
    ``source`` names, and the reclaim and the manual re-run both key on that
    path. A record whose source was pruned read as re-runnable here while every
    re-run failed with "reviewed tree is missing" (measured 2026-12-08: 8 of
    the 10 exhausted records named a missing tree under releases/<sha>).
    """
    source = record.get("source")
    return isinstance(source, str) and bool(source) and Path(source).is_dir()


def _when(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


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


def evaluate(site: Path, now: float, grace: float = GRACE_S) -> tuple[int, list[str]]:
    if not (site / RECORDS).is_dir():
        return 3, [f"no {RECORDS} directory under {site}; review state cannot be read"]
    delivered = [r for r in _records(site) if r.get("phase") == "delivered"]
    if not delivered:
        return 3, ["no delivered release record; nothing to judge"]

    pending, broken, payment, inconclusive = [], [], [], []
    for record in delivered:
        state = classify(record, now, grace)
        if state == "merged":
            continue
        pending.append(record)
        if state == "inconclusive":
            inconclusive.append(record)
        elif state == "payment":
            # Its reason is the provider's own sentence: name the release and let
            # the reader see that only a human payment moves this lane.
            payment.append(record)
        elif state in ("overdue", "stranded", "exhausted"):
            broken.append((state, record))

    # A sha can carry more than one delivered record (a retry after a failed
    # observation); the count is of releases, so one pending record for one
    # release reads "1 of 1" rather than "2 of 2".
    pending_shas = {r.get("sha") for r in pending}
    delivered_shas = {r.get("sha") for r in delivered}
    lines = [f"{len(pending_shas)} of {len(delivered_shas)} delivered release(s) owe a review"]
    # The newest failure reason describes a failed call; an inconclusive record's
    # error is stale (its call succeeded), so it is named in its own line below.
    unmerged = [r for r in pending if r not in inconclusive]
    newest = max(unmerged, key=lambda r: r.get("delivered_at") or r.get("created_at") or 0) if unmerged else None
    if newest is not None:
        lines.append(f"newest unreviewed release {str(newest.get('sha'))[:12]}: {_reason(newest)}")
    dues = [r["review_retry_due"] for r in unmerged if isinstance(r.get("review_retry_due"), (int, float))]
    dues = [d for d in dues if d > now]
    if dues:
        lines.append(f"next rung {_when(min(dues))}, {len(dues)} rung(s) armed")
    if inconclusive:
        shas = ", ".join(f"{str(r.get('sha'))[:12]}" for r in inconclusive[:8])
        lines.append(f"reviewer returned no clear verdict ({len(inconclusive)} release(s), missing evidence): {shas}")
        # An inconclusive verdict can only be settled by a re-run with the missing
        # evidence, and that needs the reviewed release tree. Split the debt by whether
        # the tree still exists: a pruned tree is a final, preserved verdict (still owed,
        # still RED, named as evidence debt), a live tree is re-runnable now.
        rerunnable = [r for r in inconclusive if _tree_exists(site, r)]
        final = [r for r in inconclusive if r not in rerunnable]
        if final:
            lines.append(f"evidence debt, verdict final: {len(final)} release(s) have no release tree left, so no re-run can settle them")
        if rerunnable:
            lines.append(f"re-runnable now: {len(rerunnable)} release(s) still have a release tree")
    if payment:
        shas = ", ".join(f"{str(r.get('sha'))[:12]}" for r in payment[:8])
        lines.append(f"reviewer cannot pay for another call ({len(payment)} release(s)): {shas}")
    if broken:
        shas = ", ".join(f"{str(r.get('sha'))[:12]} ({state})" for state, r in broken[:8])
        lines.append(f"cannot recover without a fix or an operator: {shas}")
    return (2 if pending else 0), lines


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

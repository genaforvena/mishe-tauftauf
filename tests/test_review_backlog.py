"""checks/review-backlog.py: a delivered release whose review has not merged is visible, and stranded differs from waiting.

Measured 2026-11-17: thirty delivered releases awaited review on a spent weekly quota and every
dashboard signal read GREEN, because the retry ladder (which keeps the outage survivable) had no
published state. These tests pin the verdict boundaries: an owed review is RED whether the ladder
still carries it or it is stranded, a review inside its delivery grace is RED without being called
stranded, and no records is UNKNOWN rather than GREEN. A fourth exit code is not available: the
producer contract reads an undeclared non-zero code as UNKNOWN with the reason "check exit N" and
fails the producer unit (measured 22:29Z), so exit 1 must never come back.
"""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('review_backlog', REPO / 'checks/review-backlog.py')
backlog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backlog)

NOW = 1_800_000_000.0
SHA = 'c0ffee1234567890abcdef'


def record(home, *, sha=SHA, phase='delivered', pending=True, due=None, state=None,
           delivered_at=None, error=None, created_at=None, name=None):
    root = home / 'work' / 'releases'
    root.mkdir(parents=True, exist_ok=True)
    body = {'version': 1, 'id': f'{sha}-1', 'sha': sha, 'phase': phase,
            'review_pending': pending,
            'delivered_at': NOW if delivered_at is None else delivered_at,
            'created_at': NOW if created_at is None else created_at}
    if due is not None:
        body['review_retry_due'] = due
    if state is not None:
        body['review_retry_state'] = state
    if error is not None:
        body['review_error'] = error
    (root / (name or f'{sha}-1.json')).write_text(json.dumps(body))
    return home


def test_no_records_is_unknown_not_green(tmp_path):
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 3
    assert 'no work/releases' in lines[0]


def test_no_delivered_record_is_unknown(tmp_path):
    record(tmp_path, phase='check-failed')
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 3
    assert 'nothing to judge' in lines[0]


def test_merged_review_is_green(tmp_path):
    record(tmp_path, pending=False)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 0
    assert '0 of 1' in lines[0]


def test_inconclusive_review_is_owed_not_merged(tmp_path):
    """An unknown verdict merged the review but cleared nothing: RED, named apart, not a stale failure."""
    record(tmp_path, pending=False, error='old quota failure')
    path = tmp_path / 'work' / 'releases' / f'{SHA}-1.json'
    body = json.loads(path.read_text())
    body['review_state'] = 'inconclusive'
    body['review_retry_state'] = 'scheduled in 83485s'
    path.write_text(json.dumps(body))
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    assert '1 of 1' in lines[0] and 'owe a review' in lines[0]
    assert any('no clear verdict (1 release' in line and SHA[:12] in line for line in lines)
    assert not any('newest unreviewed' in line for line in lines)


def test_clear_review_is_still_green(tmp_path):
    record(tmp_path, pending=False)
    path = tmp_path / 'work' / 'releases' / f'{SHA}-1.json'
    body = json.loads(path.read_text())
    body['review_state'] = 'clear'
    path.write_text(json.dumps(body))
    code, _ = backlog.evaluate(tmp_path, NOW)
    assert code == 0


def test_live_rung_is_red_and_names_the_reason_and_next_rung(tmp_path):
    record(tmp_path, due=NOW + 3600, state='scheduled in 3600s',
           error="Command '['python', '-m', 'mishe_tauftauf.wall_review']' returned non-zero exit "
                 "status 1. stderr tail: 'File \"wall_review.py\", line 191\\nRuntimeError: patch "
                 "reader failed: reviewer exited 1; stdout tail \"You\\'ve hit your weekly limit\"'")
    code, lines = backlog.evaluate(tmp_path, NOW)
    text = '\n'.join(lines)
    assert code == 2
    assert '1 of 1' in text
    # The failure sentence, not the traceback that precedes it.
    assert "You've hit your weekly limit" in text
    assert 'line 191' not in text
    assert 'next rung' in text
    # The ladder carries it, so it is not reported as one no fix can recover.
    assert 'cannot recover' not in text


def test_review_inside_the_delivery_grace_is_red_but_not_stranded(tmp_path):
    record(tmp_path, due=None, delivered_at=NOW - 60)
    code, lines = backlog.evaluate(tmp_path, NOW, grace=1800)
    assert code == 2
    assert 'stranded' not in '\n'.join(lines)


def test_rungless_review_past_the_grace_is_red(tmp_path):
    record(tmp_path, due=None, delivered_at=NOW - 7200)
    code, lines = backlog.evaluate(tmp_path, NOW, grace=1800)
    assert code == 2
    assert 'stranded' in '\n'.join(lines)


def test_rung_that_never_fired_is_red_once_overdue(tmp_path):
    record(tmp_path, due=NOW - 3600, state='scheduled in 3600s')
    code, lines = backlog.evaluate(tmp_path, NOW, grace=1800)
    assert code == 2
    assert 'overdue' in '\n'.join(lines)


def test_exhausted_ladder_is_red(tmp_path):
    record(tmp_path, state='exhausted')
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    assert 'exhausted' in '\n'.join(lines)


def test_past_due_reviewer_is_named_apart_from_a_lost_rung(tmp_path):
    # 22 of the live site's delivered records sit on a reviewer that cannot pay
    # for another call; the ladder already declined to re-arm them. Calling them
    # "stranded" tells an operator to re-arm a lane no re-arm can move.
    record(tmp_path, due=None, delivered_at=NOW - 7200, state='blocked: payment',
           error="RuntimeError: patch reader failed: reviewer exited 1; stdout tail "
                 "\"Claude Code can't use your Claude subscription, usually because a "
                 "payment is past due\"")
    code, lines = backlog.evaluate(tmp_path, NOW, grace=1800)
    text = '\n'.join(lines)
    assert code == 2
    assert 'cannot pay for another call (1 release(s))' in text
    assert 'stranded' not in text and 'exhausted' not in text
    assert 'cannot recover' not in text


def test_payment_state_without_a_recorded_error_is_still_a_dead_lane(tmp_path):
    # The ladder's own classification is authoritative even if the reason text is
    # gone from the record.
    record(tmp_path, due=None, delivered_at=NOW - 7200, state='blocked: payment')
    code, lines = backlog.evaluate(tmp_path, NOW, grace=1800)
    text = '\n'.join(lines)
    assert code == 2
    assert 'cannot pay for another call' in text


def test_spent_weekly_quota_is_not_a_payment_refusal(tmp_path):
    # A quota outage is still the ladder's to survive; only an account that
    # cannot pay belongs to the payment lane.
    record(tmp_path, due=NOW + 3600, state='scheduled in 3600s',
           error="You've hit your weekly limit · resets Dec 4, 3am (UTC)")
    code, lines = backlog.evaluate(tmp_path, NOW)
    text = '\n'.join(lines)
    assert code == 2
    assert 'cannot pay for another call' not in text
    assert 'next rung' in text


def test_double_delivered_sha_counts_once_as_a_release(tmp_path):
    # A sha can be delivered twice (a retry after a failed observation), and the
    # live site already holds one such pair. The count is of releases, so one
    # pending record for one release reads "1 of 1", not "2 of 2".
    record(tmp_path, pending=False, name='first.json')
    record(tmp_path, pending=True, name='second.json', due=NOW + 3600)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    assert '1 of 1' in lines[0]


def test_unreadable_record_is_skipped_not_fatal(tmp_path):
    record(tmp_path, pending=False)
    (tmp_path / 'work' / 'releases' / 'broken.json').write_text('{not json')
    code, _ = backlog.evaluate(tmp_path, NOW)
    assert code == 0


def test_inflight_review_without_error_is_not_described_as_a_fault(tmp_path):
    home = record(tmp_path, pending=True, delivered_at=NOW - 20)
    code, lines = backlog.evaluate(home, NOW)
    assert code == 2
    detail = ' '.join(lines)
    assert 'may be in flight' in detail
    assert 'no reason recorded' not in detail


def test_inconclusive_split_names_pruned_tree_as_final_debt(tmp_path):
    """Pruned tree = final verdict (evidence debt, still RED); live tree = re-runnable now. Verdict unchanged."""
    live_sha = 'a1b2c3d4e5f60718293a4b5c6d7e8f9011223344'
    record(tmp_path, sha=SHA, pending=False)
    record(tmp_path, sha=live_sha, pending=False, name=f'{live_sha}-1.json')
    for sha in (SHA, live_sha):
        path = tmp_path / 'work' / 'releases' / f'{sha}-1.json'
        body = json.loads(path.read_text())
        body['review_state'] = 'inconclusive'
        body['review_retry_state'] = 'scheduled in 83485s'
        body['source'] = str(tmp_path / 'releases' / sha)
        path.write_text(json.dumps(body))
    (tmp_path / 'releases' / live_sha).mkdir(parents=True)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    assert any('evidence debt, verdict final: 1 release(s)' in line for line in lines)
    assert any('re-runnable now: 1 release(s)' in line for line in lines)


def test_re_rummable_reads_the_records_own_source_not_a_sha_directory(tmp_path):
    """A tree under a source path other than releases/<sha> is re-runnable; a pruned one is not.

    The split used to test releases/<sha>, so a record whose source had been
    pruned still read as re-runnable while every re-run failed with
    "reviewed tree is missing" (2026-12-08).
    """
    kept_sha = 'b' * 40
    gone_sha = 'c' * 40
    record(tmp_path, sha=kept_sha, pending=False)
    record(tmp_path, sha=gone_sha, pending=False, name=f'{gone_sha}-1.json')
    kept_tree = tmp_path / 'custom-store' / kept_sha
    kept_tree.mkdir(parents=True)
    for sha, source in ((kept_sha, kept_tree), (gone_sha, tmp_path / 'releases' / gone_sha)):
        path = tmp_path / 'work' / 'releases' / f'{sha}-1.json'
        body = json.loads(path.read_text())
        body['review_state'] = 'inconclusive'
        body['source'] = str(source)
        path.write_text(json.dumps(body))
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    assert any('re-runnable now: 1 release(s)' in line for line in lines)
    assert any('evidence debt, verdict final: 1 release(s)' in line for line in lines)

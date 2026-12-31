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
import subprocess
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


def test_records_drop_unused_delivery_payloads(tmp_path):
    record(tmp_path, pending=False)
    path = tmp_path / 'work' / 'releases' / f'{SHA}-1.json'
    body = json.loads(path.read_text())
    body['config_before'] = 'x' * 1024
    body['config_after'] = 'y' * 1024
    body['check'] = {'stdout': 'z' * 1024}
    body['command_artifacts'] = {'src': 'w' * 4096}
    path.write_text(json.dumps(body))
    kept = backlog._records(tmp_path)
    assert len(kept) == 1
    assert kept[0]['sha'] == SHA and kept[0]['review_pending'] is False
    for heavy in ('config_before', 'config_after', 'check', 'command_artifacts'):
        assert heavy not in kept[0]


def test_failing_configured_binary_is_unknown_not_a_slow_fallback(tmp_path, monkeypatch):
    """Once a binary is configured, its failure must not fall back to the ~1 GB Python scan."""
    record(tmp_path, pending=False)
    binary = tmp_path / 'failing-records'
    binary.write_text('#!/bin/sh\nexit 1\n')
    binary.chmod(0o755)
    monkeypatch.setenv(backlog.release_records.ENV_OVERRIDE, str(binary))
    try:
        backlog._records(tmp_path)
    except backlog.release_records.ReleaseRecordsUnknown:
        pass
    else:
        raise AssertionError('_records fell back to the legacy read despite a configured binary')
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 3
    assert lines[0].startswith('release ledger unreadable:'), lines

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


def test_a_reviewed_record_with_a_future_retry_rung_is_named_and_red(tmp_path):
    """merge_review clears and stops a retry rung on verdict merge (2026-12-23); a future due left behind is still armed."""
    record(tmp_path, pending=False, due=NOW + 3600)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    assert any('retry rung still armed for already-reviewed release(s) (1)' in line
               and SHA[:12] in line for line in lines)


def test_a_past_retry_due_left_on_a_reviewed_record_is_inert_history(tmp_path):
    record(tmp_path, pending=False, due=NOW - 3600)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 0
    assert not any('retry rung still armed' in line for line in lines)



def _finding(home, *, owner='docs'):
    """A merged review that named a concrete defect, as release_promotion writes it."""
    record(home, pending=False, name=f'{SHA}-1.json')
    path = home / 'work' / 'releases' / f'{SHA}-1.json'
    body = json.loads(path.read_text())
    body['review_state'] = 'action-needed'
    body['owner'] = owner
    body['delivered_at'] = NOW - 7 * 86400
    path.write_text(json.dumps(body))


def _disposition(home, *, recheck_at):
    root = home / 'dispositions'
    root.mkdir(parents=True, exist_ok=True)
    (root / f'review-{SHA[:12]}.json').write_text(json.dumps({
        'key': f'review-{SHA[:12]}', 'kind': 'known', 'owner': 'docs',
        'evidence': 'fixed in abc1234, no revert needed', 'created': NOW - 60,
        'recheck_at': recheck_at}))


def test_undecided_finding_is_named_and_red_not_counted_as_merged(tmp_path):
    """Measured 2026-12-19: 230 merged action-needed verdicts were counted as merged, so the queue read as done."""
    _finding(tmp_path)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    # The review arrived, so it is not review debt: the count keeps meaning "no verdict yet".
    assert '0 of 1' in lines[0]
    named = next(line for line in lines if 'no decision recorded' in line)
    assert '(1 release(s)' in named and 'docs 1' in named
    assert '2027-01-08 08:00:00Z' in named  # NOW minus the seven days _finding sets
    assert not any('newest unreviewed' in line for line in lines)


def test_finding_whose_rows_allege_no_defect_is_missing_evidence_not_a_duty(tmp_path):
    """Measured 2026-12-19: 24 of 230 merged action-needed records carried only `unknown` rows.

    The merge collapsed every non-clear answer into action-needed before
    `merged_review_state` raised that state only on a `suspicious` row
    (2026-11-18). Those records alleged nothing, so they owe the missing
    evidence an inconclusive verdict owes, never a fix or a revert.
    """
    _finding(tmp_path)
    path = tmp_path / 'work' / 'releases' / f'{SHA}-1.json'
    body = json.loads(path.read_text())
    body['review'] = {'clear': False, 'response': {'results': [
        {'id': 'PATCH', 'verdict': 'unknown', 'reason': 'context absent'}]}}
    path.write_text(json.dumps(body))
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    assert not any('no decision recorded' in line for line in lines), lines
    assert any('no clear verdict (1 release' in line and SHA[:12] in line for line in lines), lines


def test_finding_whose_body_is_unreadable_keeps_its_merge_word(tmp_path):
    """An absent answer must not settle a finding: no rows means the merge's word stands."""
    _finding(tmp_path)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert any('no decision recorded (1 release(s)' in line for line in lines), lines


def test_finding_with_a_live_disposition_is_not_named(tmp_path):
    _finding(tmp_path)
    _disposition(tmp_path, recheck_at=NOW + 3600)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 0, lines
    assert not any('no decision recorded' in line for line in lines)


def test_finding_whose_disposition_expired_is_named_again(tmp_path):
    """A decision expires like any disposition: a stale judgement must not hide the finding."""
    _finding(tmp_path)
    _disposition(tmp_path, recheck_at=NOW - 1)
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert code == 2
    assert any('no decision recorded (1 release(s)' in line for line in lines)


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


def test_oversize_review_request_is_named_apart_from_a_lost_rung(tmp_path):
    # Measured 2026-12-14: 97373defe6f4 carried "complete review request
    # exceeds 1750000-byte budget ... split the release" with an 8h rung armed.
    # The identical request can never fit, so it is a dead lane like payment,
    # not a rung to wait out.
    record(tmp_path, due=None, delivered_at=NOW - 7200, state='blocked: oversize',
           error="complete review request exceeds 1750000-byte budget after "
                 "optional context removal; split the release")
    code, lines = backlog.evaluate(tmp_path, NOW, grace=1800)
    text = '\n'.join(lines)
    assert code == 2
    assert 'exceeds the checker budget' in text
    assert 'stranded' not in text and 'next rung' not in text
    assert 'cannot recover' not in text


def test_oversize_record_with_armed_builder_probe_is_not_called_terminal(tmp_path):
    # A delivered builder change re-arms blocked: oversize once; while that
    # probe is pending the record is waiting on a scheduled attempt, not on a
    # request no retry can fit.
    record(tmp_path, due=NOW + 600, delivered_at=NOW - 7200, state='blocked: oversize',
           error="complete review request exceeds 1750000-byte budget after "
                 "optional context removal; split the release")
    code, lines = backlog.evaluate(tmp_path, NOW, grace=1800)
    text = '\n'.join(lines)
    assert code == 2
    assert 'builder-change probe armed' in text
    assert 'no retry can fit it' not in text
    assert 'stranded' not in text


def test_oversize_error_text_without_the_state_is_still_the_oversize_lane(tmp_path):
    record(tmp_path, due=NOW + 3600, delivered_at=NOW - 7200,
           state='scheduled in 28800s',
           error="complete review request exceeds 1750000-byte budget after "
                 "optional context removal; split the release")
    code, lines = backlog.evaluate(tmp_path, NOW, grace=1800)
    text = '\n'.join(lines)
    assert code == 2
    assert 'exceeds the checker budget' in text
    assert 'next rung' not in text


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


def test_inconclusive_split_reads_commit_presence_not_the_tree(tmp_path):
    """Both release trees gone but both commits in Git = re-runnable; the review path rebuilds them.

    Measured 2026-12-08: all 136 inconclusive records named both commits in the
    shared checkout (131 with no tree on disk), so the source-existence split
    called 131 settleable verdicts final. The repository is the site home's
    parent, so the fixture makes the site a child of a real checkout; a record
    whose own commit was garbage-collected stays final.

    Measured 2026-12-09: nothing re-runs the re-runnable ones (the count grew
    147 -> 148 and an explicit re-run answered unknown again), so the line names
    that missing consumer instead of reading as a retry in progress.
    """
    repo = tmp_path / 'repo'
    repo.mkdir()
    def run(*argv):
        return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=x', '-c', 'user.email=x@x', *argv],
                              capture_output=True, text=True, check=True)
    run('init', '-q')
    run('commit', '-q', '--allow-empty', '-m', 'base')
    base = run('rev-parse', 'HEAD').stdout.strip()
    home = repo / '.site'
    home.mkdir()
    kept_sha, gone_sha = base, 'e' * 40
    record(home, sha=kept_sha, pending=False)
    record(home, sha=gone_sha, pending=False, name=f'{gone_sha}-1.json')
    for sha in (kept_sha, gone_sha):
        path = home / 'work' / 'releases' / f'{sha}-1.json'
        body = json.loads(path.read_text())
        body['review_state'] = 'inconclusive'
        body['previous'] = base
        body['source'] = str(home / 'releases' / sha)
        path.write_text(json.dumps(body))
    code, lines = backlog.evaluate(home, NOW)
    assert code == 2
    assert any('re-runnable, capped re-run scheduled by work poll: 1 release(s) still re-armable, 0 at the 3-attempt cap'
               in line for line in lines), lines
    assert any('the scan is not paused' in line for line in lines), lines
    assert any('evidence debt, verdict final: 1 release(s)' in line for line in lines), lines
    # The scan's pause is the ledger's fact: a paused scan arms nothing, so the
    # line must not read as a re-run in progress (measured 2026-12-13: paused
    # until 21:21Z with 1 unknown answer, while the wall read "paused" as a rule).
    ledger = home / 'work' / 'reviews' / 'inconclusive-reruns.json'
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({'attempts': {f'{kept_sha}-1': 1}, 'unknown_streak': 1, 'paused_until': NOW + 3600}))
    code, lines = backlog.evaluate(home, NOW)
    assert code == 2
    assert any('the scan is paused until 2027-01-15 09:00:00Z' in line for line in lines), lines
    assert any('1 of them have used at least one re-run attempt' in line for line in lines), lines
    # A pause bound to an older builder is lifted by the next work poll; the
    # line must not present its raw horizon as the time the scan resumes.
    ledger.write_text(json.dumps({'attempts': {f'{kept_sha}-1': 1}, 'unknown_streak': 2,
                                  'paused_until': NOW + 3600, 'paused_reason': 'unknown',
                                  'paused_builder': 'old-builder'}))
    code, lines = backlog.evaluate(home, NOW)
    assert any('the scan pause lifts on the next work poll (builder changed since the unknown answers; '
               'recorded horizon 2027-01-15 09:00:00Z)' in line for line in lines), lines
    # Bound to the live builder, the pause holds to its recorded horizon.
    current_builder = backlog.release_promotion.review_request_builder_fingerprint()
    ledger.write_text(json.dumps({'attempts': {f'{kept_sha}-1': 1}, 'unknown_streak': 2,
                                  'paused_until': NOW + 3600, 'paused_reason': 'unknown',
                                  'paused_builder': current_builder}))
    code, lines = backlog.evaluate(home, NOW)
    assert any('the scan is paused until 2027-01-15 09:00:00Z' in line for line in lines), lines
    # A record at the attempt cap will never be armed again; the line must not
    # count it as queue that can drain (measured 2026-12-19: 4 of 258).
    ledger.write_text(json.dumps({'attempts': {f'{kept_sha}-1': 3}, 'unknown_streak': 0, 'paused_until': 0}))
    code, lines = backlog.evaluate(home, NOW)
    assert any('0 release(s) still re-armable, 1 at the 3-attempt cap' in line for line in lines), lines


def test_inconclusive_records_name_the_spent_window_and_its_reset(tmp_path):
    """The dominant cause is a line of the detail, not a lookup in each record's error.

    Measured 2026-12-13: 158 inconclusive records, 105 of them refused by the
    claude weekly limit; the detail named only the count. The reset is the
    provider's own sentence, read by the same boundary the ladder uses.
    """
    for i, error in enumerate(("patch reader failed: stdout tail \"You've hit your weekly limit · resets Dec 16, 3am (UTC)\"",
                               "patch reader failed: stdout tail \"You've hit your weekly limit · resets Dec 17, 4am (UTC)\"",
                               "reviewed tree is missing: /nowhere")):
        name = f'{SHA}-{i}.json'
        record(tmp_path, pending=False, error=error, name=name)
        path = tmp_path / 'work' / 'releases' / name
        body = json.loads(path.read_text())
        body['review_state'] = 'inconclusive'
        body['reviewed_at'] = 1797000000.0  # 2026-12-11, when the refusals were recorded
        path.write_text(json.dumps(body))
    # A dated reset already past its own review time is advanced to the next year
    # by the boundary, so a far-future clock must not report "2027-12-16" for a
    # window the provider meant as 2026: the records are read at their own review
    # time and no dated reset is named, and the line says so.
    code, lines = backlog.evaluate(tmp_path, 1800000000.0)  # 2027-01-15
    assert code == 2
    assert any('no future reset named' in line for line in lines), lines
    code, lines = backlog.evaluate(tmp_path, 1797000000.0)  # 2026-12-11
    assert code == 2
    assert any('2 release(s) name a spent provider window; earliest reset 2026-12-16 03:00:00Z' in line
               for line in lines), lines

def test_a_past_reset_is_named_apart_from_no_reset(tmp_path):
    """A window that has since reset reads differently from one that never named a date.

    Measured 2026-12-21: every one of the 155 inconclusive records carried a
    reset and every one was already past, so "no future reset named" was true
    and uninformative. The count of past resets tells a reader the record's
    own text dates the window (only a fresh refusal can date the next one).
    """
    record(tmp_path, pending=False,
           error="patch reader failed: stdout tail \"You've hit your weekly limit · resets Dec 16, 3am (UTC)\"",
           name=f'{SHA}-1.json')
    path = tmp_path / 'work' / 'releases' / f'{SHA}-1.json'
    body = json.loads(path.read_text())
    body['review_state'] = 'inconclusive'
    body['reviewed_at'] = 1797000000.0
    path.write_text(json.dumps(body))
    code, lines = backlog.evaluate(tmp_path, NOW)  # 2027-01-15
    assert code == 2
    assert any('no future reset named' in line and '1 name a reset that already passed' in line
               for line in lines), lines
    record(tmp_path, pending=False, error='reviewed tree is missing: /nowhere', name=f'{SHA}-2.json')
    path = tmp_path / 'work' / 'releases' / f'{SHA}-2.json'
    body = json.loads(path.read_text())
    body['review_state'] = 'inconclusive'
    path.write_text(json.dumps(body))
    code, lines = backlog.evaluate(tmp_path, NOW)
    assert any(line.endswith('1 name a reset that already passed, so only a fresh refusal can date the next window')
               for line in lines), lines


def test_inconclusive_commit_presence_uses_one_batched_git_call(monkeypatch, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    def git(*args):
        return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=x', '-c', 'user.email=x@x', *args],
                              capture_output=True, text=True, check=True)
    git('init', '-q')
    git('commit', '-q', '--allow-empty', '-m', 'base')
    sha = git('rev-parse', 'HEAD').stdout.strip()
    real_run = subprocess.run
    calls = []

    def counted_run(*args, **kwargs):
        calls.append(args[0])
        return real_run(*args, **kwargs)

    monkeypatch.setattr(backlog.subprocess, 'run', counted_run)
    records = [{'sha': sha, 'previous': sha} for _ in range(158)]
    assert backlog._rematerializable(repo / '.site', records) == [True] * 158
    assert len(calls) == 1
    assert calls[0][4] == '--batch-check=%(objecttype)'


def test_rerunnable_split_names_the_answers_that_lacked_context(tmp_path):
    """A re-runnable verdict whose answer names absent context is split by whether it names the budget.

    Measured 2026-12-19: of 258 delivered inconclusive records, 191 carry an
    unknown row whose reason names context that was never supplied; 93 of those
    name the request budget (context_complete false, omitted_over_limit or
    truncation) and the rest do not, so only the first group can be called a
    wider-request problem from the answer alone. A record with no answer body is
    neither group.
    """
    repo = tmp_path / 'repo'
    repo.mkdir()
    def run(*argv):
        return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=x', '-c', 'user.email=x@x', *argv],
                              capture_output=True, text=True, check=True)
    run('init', '-q')
    # Every inconclusive record needs both commits in the checkout to stay re-runnable:
    # the split only reports on those, so each sha here is a real commit.
    shas = []
    for _ in range(4):
        run('commit', '-q', '--allow-empty', '-m', 'base')
        shas.append(run('rev-parse', 'HEAD').stdout.strip())
    base, vague, blank, truncated = shas
    home = repo / '.site'
    home.mkdir()
    reviews = home / 'work' / 'reviews'
    reviews.mkdir(parents=True)
    cases = ((base, 'context_complete is false and the caller module is not in the supplied context'),
             (vague, 'the rationale for the recovery path is not in the supplied context'),
             (blank, None),
             (truncated, 'context_complete is false and the caller module excerpt is truncated and not in the supplied context'))
    for sha, reason in cases:
        record(home, sha=sha, pending=False, name=f'{sha}-1.json')
        path = home / 'work' / 'releases' / f'{sha}-1.json'
        body = json.loads(path.read_text())
        body['review_state'] = 'inconclusive'
        body['previous'] = base
        path.write_text(json.dumps(body))
        if reason is not None:
            answer = {'id': body['id'], 'merged': True,
                      'result': {'review': {'response': {'results': [
                          {'id': 'q1', 'verdict': 'unknown', 'reason': reason, 'evidence': ''}]}}}}
            (reviews / f"{body['id']}.result.json").write_text(json.dumps(answer))
    code, lines = backlog.evaluate(home, NOW)
    assert code == 2
    assert any('4 release(s) still re-armable, 0 at the 3-attempt cap' in line for line in lines), lines
    assert any("of those, 2 release(s) answered unknown naming the request budget"
               " (1 name truncation; the rest name context_complete false or omitted_over_limit)" in line
               for line in lines), lines
    assert any('and 1 release(s) answered unknown naming absent context without a budget word' in line
               for line in lines), lines


def test_capped_budget_answer_from_an_earlier_builder_stays_re_armable(tmp_path):
    """A budget-named record at the attempt cap is re-probed once by a changed builder.

    Measured 2026-12-21 live: 2 of the 5 capped inconclusive records
    (eae8fc1fcd6c, 76d39461180a) answered unknown naming the budget in
    November, so the builder change re-opens them for one probe and the
    detail must not count them as permanently capped.
    """
    repo = tmp_path / 'repo'
    repo.mkdir()
    def run(*argv):
        return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=x', '-c', 'user.email=x@x', *argv],
                              capture_output=True, text=True, check=True)
    run('init', '-q')
    run('commit', '-q', '--allow-empty', '-m', 'base')
    base = run('rev-parse', 'HEAD').stdout.strip()
    home = repo / '.site'
    home.mkdir()
    reviews = home / 'work' / 'reviews'
    reviews.mkdir(parents=True)
    record(home, sha=base, pending=False, name=f'{base}-1.json')
    path = home / 'work' / 'releases' / f'{base}-1.json'
    body = json.loads(path.read_text())
    body['review_state'] = 'inconclusive'
    body['previous'] = base
    path.write_text(json.dumps(body))
    answer = {'id': body['id'], 'merged': True,
              'result': {'review': {'response': {'results': [
                  {'id': 'q1', 'verdict': 'unknown',
                   'reason': 'context_complete is false and the caller module is not in the supplied context'}]}}}}
    (reviews / f"{body['id']}.result.json").write_text(json.dumps(answer))
    ledger = reviews / 'inconclusive-reruns.json'
    # Budget answer at the cap, no builder stamped (from an earlier builder):
    # one probe under the current builder is still owed.
    ledger.write_text(json.dumps({'attempts': {body['id']: 3}, 'unknown_streak': 0, 'paused_until': 0}))
    code, lines = backlog.evaluate(home, NOW)
    assert code == 2
    assert any('1 release(s) still re-armable, 0 at the 3-attempt cap' in line for line in lines), lines
    # Stamped with the current builder, the same answer is capped again.
    body['review_rerun_builder'] = backlog.release_promotion.review_request_builder_fingerprint()
    path.write_text(json.dumps(body))
    code, lines = backlog.evaluate(home, NOW)
    assert any('0 release(s) still re-armable, 1 at the 3-attempt cap' in line for line in lines), lines


def test_unfixed_review_disposition_on_changed_paths_is_flagged_for_reverify(tmp_path):
    """A "still present at HEAD" disposition is stale once the release paths changed.

    Measured 2026-12-26: a batch of 12 senses dispositions written 2026-12-25
    17:10Z asserted "Still present at HEAD; no fix yet" against old release
    trees, and 7 of them named defects already fixed on main (e.g. review-
    0de807405983's household_view lower bound, fixed in 386fe785a). The live
    disposition damps the finding, so the check must name it for re-verify.
    """
    repo = tmp_path / 'repo'
    repo.mkdir()
    def run(*argv):
        return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=x', '-c', 'user.email=x@x', *argv],
                              capture_output=True, text=True, check=True)
    run('init', '-q')
    (repo / 'a.txt').write_text('before\n')
    run('add', 'a.txt')
    run('commit', '-q', '-m', 'release')
    sha = run('rev-parse', 'HEAD').stdout.strip()
    (repo / 'a.txt').write_text('fixed\n')
    run('commit', '-q', '-am', 'fix on main')
    home = repo / '.site'
    record(home, sha=sha, pending=False, name=f'{sha}-1.json')
    path = home / 'work' / 'releases' / f'{sha}-1.json'
    body = json.loads(path.read_text())
    body['paths'] = ['a.txt']
    body['review_state'] = 'action-needed'
    body['review'] = {'response': {'results': [{'id': 'PATCH', 'verdict': 'suspicious',
                                                'reason': 'still broken', 'evidence': ''}]}}
    path.write_text(json.dumps(body))
    disp_dir = home / 'dispositions'
    disp_dir.mkdir(parents=True)
    key = f'review-{sha[:12]}'
    disp = {'key': key, 'kind': 'known', 'owner': 'senses',
            'evidence': 'Still present at HEAD; no fix yet. Keep known.',
            'created': NOW - 100, 'recheck_at': NOW + 100}
    (disp_dir / f'{key}.json').write_text(json.dumps(disp))
    code, lines = backlog.evaluate(home, NOW)
    assert code == 2, lines
    assert any(key in line and 'claims the finding is unfixed' in line and 'a.txt' in line
               for line in lines), lines
    # A disposition that records the repair is not stale evidence, even though
    # the same paths changed since the reviewed release.
    disp['evidence'] = 'Re-verified: fixed, not still present; a.txt matches HEAD.'
    (disp_dir / f'{key}.json').write_text(json.dumps(disp))
    code, lines = backlog.evaluate(home, NOW)
    assert not any('claims the finding is unfixed' in line for line in lines), lines

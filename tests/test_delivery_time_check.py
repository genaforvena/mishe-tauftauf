"""checks/delivery-time.py: the stage split of delivered promotions and its RED bound.

The split is the evidence for genome's standing question (where does delivery
time go), so the tests pin the stage boundaries to the fields
``release_promotion.promote`` actually writes, and pin the verdicts so a quiet
window or a thin population cannot read GREEN.
"""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('delivery_time', REPO / 'checks/delivery-time.py')
dt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dt)

NOW = 1_797_736_000.0


def delivered(created, *, sha='0123456789abcdef', check=200.0, wait=800.0, activation=30.0):
    """A delivered record shaped like release_promotion.promote writes it."""
    delivered_at = created + check + wait + activation
    return {
        'version': 1,
        'id': f'{sha}-{int(created)}',
        'phase': 'delivered',
        'sha': sha,
        'created_at': created,
        'check': {'at': created + check},
        'lock_wait': {'first_busy_at': created + check, 'acquired_at': created + check + wait},
        'activation_started_at': delivered_at - activation,
        'delivered_at': delivered_at,
    }


def site(tmp_path, records, raw=()):
    root = tmp_path / 'work' / 'releases'
    root.mkdir(parents=True)
    for index, record in enumerate(records):
        (root / f'rec-{index}.json').write_text(json.dumps(record))
    for name, text in raw:
        (root / name).write_text(text)
    return root


def run(root, *args, now=NOW):
    return dt.main(['--home', str(root.parent.parent), '--now', str(now), *args])


def test_stage_boundaries_come_from_the_record_fields(tmp_path):
    record = delivered(NOW - 3600, check=220.0, wait=770.0, activation=31.0)
    (tmp_path / 'one.json').write_text(json.dumps(record))
    rows, newest, unreadable = dt.read_delivered(tmp_path, NOW, 86400.0)
    assert unreadable == []
    assert newest['total'] == 1021.0
    assert (newest['slot_wait'], newest['check'], newest['wait'], newest['activation']) == (
        None, 220.0, 770.0, 31.0)
    assert len(rows) == 1


def test_slot_wait_and_check_are_split_and_residual_is_unchanged(tmp_path):
    # check_started_at after the host-wide slot wait: slot wait and suite time are
    # separate, and the wait+gap residual stays total - (slot_wait + check + activation).
    record = delivered(NOW - 3600, check=250.0, wait=700.0, activation=30.0)
    record['commit_at'] = record['created_at'] - 20.0
    record['check_started_at'] = record['created_at'] + 90.0
    record['check']['at'] = record['check_started_at'] + 160.0
    record['lock_wait']['first_busy_at'] = record['check']['at']
    record['lock_wait']['acquired_at'] = record['check']['at'] + 700.0
    record['activation_started_at'] = record['lock_wait']['acquired_at']
    record['delivered_at'] = record['activation_started_at'] + 30.0
    (tmp_path / 'one.json').write_text(json.dumps(record))
    rows, newest, unreadable = dt.read_delivered(tmp_path, NOW, 86400.0)
    assert unreadable == [] and len(rows) == 1
    assert newest['slot_wait'] == 90.0
    assert newest['check'] == 160.0
    assert newest['wait'] == 700.0
    assert newest['residual'] == 700.0, "slot wait must not leak into the wait+gap residual"


def test_a_record_without_a_stage_boundary_contributes_to_the_stages_it_has(tmp_path):
    record = delivered(NOW - 600)
    record['lock_wait'] = {}
    (tmp_path / 'partial.json').write_text(json.dumps(record))
    rows, _, _ = dt.read_delivered(tmp_path, NOW, 86400.0)
    assert rows[0]['wait'] is None
    assert rows[0]['check'] == 200.0 and rows[0]['activation'] == 30.0


def test_records_outside_the_window_are_not_judged_but_still_describe_the_newest(tmp_path):
    root = site(tmp_path, [delivered(NOW - 5 * 86400.0 - index, sha=f'old{index}') for index in range(3)])
    assert run(root) == 3
    assert run(root, '--window', str(6 * 86400.0)) == 0


def test_fewer_deliveries_than_the_minimum_is_unknown_not_green(tmp_path):
    root = site(tmp_path, [delivered(NOW - 600), delivered(NOW - 300)])
    assert run(root) == 3
    assert run(root, '--min-count', '2') == 0


def test_a_slow_population_is_red_and_names_both_bounds(tmp_path):
    root = site(tmp_path, [delivered(NOW - 600, wait=3000.0) for _ in range(4)])
    assert run(root) == 2
    assert run(root, '--max-p50-s', '5000', '--max-p90-s', '5000') == 0


def test_a_missing_release_directory_is_unknown(tmp_path):
    assert run(tmp_path / 'work' / 'releases') == 3


def test_an_unreadable_record_is_named_and_does_not_abort_the_split(tmp_path):
    root = site(tmp_path, [delivered(NOW - 600) for _ in range(4)],
                raw=[('torn.json', '{"phase": "deliv')])
    assert run(root) == 0
    rows, _, unreadable = dt.read_delivered(root, NOW, 86400.0)
    assert unreadable == ['torn.json'] and len(rows) == 4


def test_green_detail_names_the_stage_that_dominates(tmp_path):
    root = site(tmp_path, [delivered(NOW - 600, check=220.0, wait=1700.0, activation=30.0) for _ in range(3)])
    code, verdict, detail = dt.evaluate(dt.read_delivered(root, NOW, 86400.0)[0])
    assert code == 0 and verdict == 'GREEN' and 'p50 32 min' in detail
    text = dt.summarise(dt.read_delivered(root, NOW, 86400.0)[0], None, 86400.0, NOW)
    assert 'wait n=3 p50 28 min' in text and 'check n=3 p50 4 min' in text


def test_percentiles_interpolate_between_samples():
    assert dt._percentile([10, 20, 30, 40], 0.5) == 25
    assert dt._percentile([], 0.9) is None
    assert dt._span(45) == '45 s' and dt._span(600) == '10 min' and dt._span(5400) == '1.5 h'


def test_newest_delivery_names_the_oldest_holder_in_the_wait(tmp_path):
    root = site(tmp_path, [])
    record = delivered(NOW - 600, wait=1765.0)
    record['lock_wait']['first_holders'] = {
        'available': True,
        'holders': [{'argv': '/venv/bin/python -m mishe_tauftauf wake steward --timeout 1800',
                     'elapsed_s': 315.0, 'pid': '1'}],
    }
    record['lock_wait']['holder_samples'] = [
        {'at': NOW - 500.0, 'holders': {
            'available': True,
            'holders': [{'argv': '/venv/bin/python -m mishe_tauftauf wake discover --timeout 1800',
                         'elapsed_s': 1758.6, 'pid': '2'}]}},
        {'at': NOW - 200.0, 'holders': {'available': True, 'holders': []}},
    ]
    (root / 'rec.json').write_text(json.dumps(record))
    rows, newest, unreadable = dt.read_delivered(root, NOW, 86400.0)
    assert unreadable == []
    assert newest['longest_holder'] == ('discover', 1758.6)
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'oldest holder discover process age 29 min' in text


def test_summary_reports_lock_age_separately_from_process_age(tmp_path):
    root = site(tmp_path, [])
    record = delivered(NOW - 600, sha='held0')
    record['lock_wait']['first_holders'] = {'available': True, 'holders': [
        {'argv': '/venv/bin/python -m mishe_tauftauf wake steward --timeout 1800',
         'elapsed_s': 2500.0, 'held_s': 2000.0, 'pid': '1'}]}
    (root / 'held.json').write_text(json.dumps(record))
    rows, newest, _ = dt.read_delivered(root, NOW, 86400.0)
    assert newest['longest_held'] == ('steward', 2000.0)
    assert dt.longest_held({}) is None
    assert dt.longest_held({'first_holders': {'available': True, 'holders': [
        {'argv': 'not a wake', 'held_s': 100.0}]}}) is None
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'wait oldest holder wake run age n=1/1 p50 33 min' in text
    assert 'at or past the 30 min wake soft deadline: 1 of 1' in text
    assert 'wait oldest holder process age n=1/1 p50 42 min' in text
    assert 'includes pre-lock hold/queue wait, not engine runtime' in text
    assert 'oldest holder steward wake run 33 min' in text
    assert 'oldest holder steward process age 42 min (pre-lock wait included)' in text


def test_summary_counts_waits_held_past_the_soft_deadline(tmp_path):
    """Soft-deadline overruns are judged on wake run age, not process age with queue wait."""
    root = site(tmp_path, [])
    records = []
    # record 0: long queue/hold wait (process age 2500 s) but engine ran only 600 s.
    # record 1: short process age but engine ran 2100 s, past the 1800 s soft deadline.
    for index, (elapsed, held) in enumerate(((2500.0, 600.0), (2400.0, 2100.0))):
        record = delivered(NOW - 600 - index, sha=f'holder{index}')
        record['lock_wait']['first_holders'] = {
            'available': True,
            'holders': [{'argv': '/venv/bin/python -m mishe_tauftauf wake discover --timeout 1800',
                         'elapsed_s': elapsed, 'held_s': held, 'pid': str(index + 1)}],
        }
        records.append(record)
        (root / f'rec-{index}.json').write_text(json.dumps(record))
    rows, newest, _ = dt.read_delivered(root, NOW, 86400.0)
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'wait oldest holder process age n=2/2' in text
    assert 'wait oldest holder wake run age n=2/2' in text
    assert 'at or past the 30 min wake soft deadline: 1 of 2' in text
    assert '0 of 2' in dt.summarise(rows, newest, 86400.0, NOW, soft_deadline=3000.0)


def test_summary_names_holders_at_first_refusal(tmp_path):
    root = site(tmp_path, [])
    for index, count in enumerate((5, 5, 1)):
        record = delivered(NOW - 600 - index, sha=f'count{index}')
        record['lock_wait']['first_holders'] = {
            'available': True,
            'holders': [{'argv': '/venv/bin/python -m mishe_tauftauf wake discover --timeout 1800',
                         'elapsed_s': 60.0, 'pid': str(index * 10 + slot)}
                        for slot in range(count)],
        }
        (root / f'rec-{index}.json').write_text(json.dumps(record))
    rows, newest, _ = dt.read_delivered(root, NOW, 86400.0)
    assert sorted(row['holders_at_refusal'] for row in rows) == [1, 5, 5]
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'wait holders at first refusal n=3/3 p50 5 max 5; 5 or more: 2' in text
    assert '5 holder(s) at first refusal' in text


def test_soft_deadline_follows_the_installed_wake_timeout():
    """The 1800 s default is the wake unit's own ``--timeout``; a copied literal could drift."""
    from mishe_tauftauf import units
    assert dt.DEFAULT_SOFT_DEADLINE_S == float(units.WAKE_TIMEOUT)


def test_unreadable_holder_probe_leaves_the_role_unnamed():
    assert dt.longest_holder({'first_holders': {'available': False}}) is None
    assert dt.longest_holder({'holder_samples': [
        {'holders': {'available': True, 'holders': [{'argv': 'not a wake', 'elapsed_s': 100.0}]}}]}) is None


def test_tail_holder_names_who_ended_the_drain(tmp_path):
    root = site(tmp_path, [])
    for index, roles in enumerate((("speaker",), ("speaker", "docs"), ())):
        record = delivered(NOW - 600 - index, sha=f'tail{index}')
        record['lock_wait']['holder_samples'] = [
            {'at': NOW - 500.0 - index, 'holders': {'available': True, 'holders': [
                {'argv': '/venv/bin/python -m mishe_tauftauf wake discover --timeout 1800',
                 'elapsed_s': 100.0, 'pid': '9'}]}},
            {'at': NOW - 200.0 - index, 'holders': {'available': True, 'holders': [
                {'argv': f'/venv/bin/python -m mishe_tauftauf wake {role} --timeout 1800',
                 'elapsed_s': 200.0, 'pid': str(i + 1)} for i, role in enumerate(roles)]}},
        ]
        (root / f'rec-{index}.json').write_text(json.dumps(record))
    rows, newest, _ = dt.read_delivered(root, NOW, 86400.0)
    assert ('speaker',) in [row['tail_holders'] for row in rows]
    assert () in [row['tail_holders'] for row in rows]
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'wait tail holder from last sample n=3/3: speaker 2, docs 1' in text
    assert 'tail holder speaker' in text
    assert dt.tail_holders({}) is None
    assert dt.tail_holders({'holder_samples': [{'holders': {'available': False}}]}) is None


def test_late_starter_names_a_holder_that_began_after_the_hold(tmp_path):
    root = site(tmp_path, [])
    record = delivered(NOW - 600)
    busy = record['lock_wait']['first_busy_at']
    record['lock_wait']['hold_started_at'] = busy - 60.0
    record['lock_wait']['first_holders'] = {'available': True, 'holders': [
        {'argv': '/venv/bin/python -m mishe_tauftauf wake genome --timeout 1800',
         'elapsed_s': 300.0, 'pid': '1'},
        {'argv': '/venv/bin/python -m mishe_tauftauf wake speaker --timeout 1800',
         'elapsed_s': 10.0, 'pid': '2'}]}
    (root / 'rec.json').write_text(json.dumps(record))
    rows, newest, _ = dt.read_delivered(root, NOW, 86400.0)
    assert newest['late_starters'] == ('speaker',)
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'wait started after its hold n=1/1: 1 wait(s) with a late starter (last role started: speaker 1)' in text
    assert 'newest late-starter hold 8 min ago' in text
    assert 'started after hold: speaker' in text
    assert dt.late_starters({'first_busy_at': busy, 'first_holders': {'available': True, 'holders': []}}) is None
    assert dt.late_starters({}) is None


def test_late_starter_count_keeps_the_age_of_the_newest_one(tmp_path):
    """A later clean wait does not make an old late starter look current."""
    old = delivered(NOW - 7200.0)
    old['lock_wait']['hold_started_at'] = old['lock_wait']['first_busy_at'] - 60.0
    old['lock_wait']['first_holders'] = {'available': True, 'holders': [
        {'argv': '/venv/bin/python -m mishe_tauftauf wake speaker --timeout 1800',
         'elapsed_s': 10.0, 'pid': '1'}]}
    clean = delivered(NOW - 600.0, sha='clean')
    clean['lock_wait']['hold_started_at'] = clean['lock_wait']['first_busy_at']
    clean['lock_wait']['first_holders'] = {'available': True, 'holders': [
        {'argv': '/venv/bin/python -m mishe_tauftauf wake genome --timeout 1800',
         'elapsed_s': 60.0, 'pid': '2'}]}
    root = site(tmp_path, [old, clean])
    rows, newest, _ = dt.read_delivered(root, NOW, 86400.0)
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'wait started after its hold n=2/2: 1 wait(s) with a late starter (last role started: speaker 1)' in text
    assert 'newest late-starter hold 2.0 h ago' in text
    assert 'oldest holder genome process age 60 s' in text


def test_check_window_starter_counts_a_wake_that_started_before_the_hold_and_ended_the_drain(tmp_path):
    root = site(tmp_path, [])
    record = delivered(NOW - 3600, check=220.0, wait=800.0, activation=30.0)
    created = record['created_at']
    acquired = record['lock_wait']['acquired_at']
    record['lock_wait']['hold_started_at'] = created + 220.0
    (root / 'rec.json').write_text(json.dumps(record))
    wakes = tmp_path / 'wakes'
    wakes.mkdir()
    def wake(role, started, ended):
        (wakes / f'wake-{role}-{int(started * 1e9)}.work.json').write_text(json.dumps(
            {'role': role, 'started_at': started, 'ended_at': ended}))
    wake('genome', created - 300.0, created + 100.0)
    wake('docs', created + 100.0, acquired)
    rows, _, _ = dt.read_delivered(root, NOW, 86400.0)
    loaded = dt.read_wakes(tmp_path, rows[0]['created_at'] - 3600.0)
    assert len(loaded) == 2
    affected, with_starter, projected, total = dt.check_window_starters(rows, loaded)
    assert (affected, with_starter, total) == (1, 1, 1)
    assert projected == acquired - (created + 220.0)
    assert dt.check_window_starters(rows, None) is None


def test_check_window_starter_ignores_a_wake_that_did_not_end_the_drain(tmp_path):
    root = site(tmp_path, [])
    record = delivered(NOW - 3600, check=220.0, wait=800.0, activation=30.0)
    created = record['created_at']
    record['lock_wait']['hold_started_at'] = created + 220.0
    (root / 'rec.json').write_text(json.dumps(record))
    rows, _, _ = dt.read_delivered(root, NOW, 86400.0)
    wakes = [
        {'role': 'genome', 'started_at': created - 300.0, 'ended_at': created + 900.0},
        {'role': 'docs', 'started_at': created + 100.0, 'ended_at': created + 300.0},
    ]
    affected, with_starter, projected, total = dt.check_window_starters(rows, wakes)
    assert with_starter == 1 and affected == 0 and projected == 0.0


def test_fence_regime_splits_early_hold_from_legacy_and_reports_wait_and_starters(tmp_path):
    root = site(tmp_path, [])
    legacy = delivered(NOW - 7200, sha='aaaa', check=220.0, wait=800.0)
    legacy['lock_wait']['hold_started_at'] = legacy['check']['at']
    early = delivered(NOW - 3600, sha='bbbb', check=220.0, wait=500.0)
    early['lock_wait']['hold_started_at'] = early['created_at']
    uncovered = delivered(NOW - 1800, sha='cccc', check=220.0, wait=500.0)
    (root / 'legacy.json').write_text(json.dumps(legacy))
    (root / 'early.json').write_text(json.dumps(early))
    (root / 'gap.json').write_text(json.dumps(uncovered))
    rows, _, _ = dt.read_delivered(root, NOW, 86400.0)
    early_rows, legacy_rows = dt.fence_regimes(rows)
    assert [row['sha'] for row in early_rows] == ['bbbb']
    assert [row['sha'] for row in legacy_rows] == ['aaaa']
    wakes = [
        {'role': 'docs', 'started_at': legacy['created_at'] + 100.0,
         'ended_at': legacy['lock_wait']['acquired_at']},
    ]
    line = dt.fence_regime_line(rows, wakes)
    assert 'fence regime: 1 of 2 record(s) hold written before the check' in line
    assert 'early-fenced n=1 wait p50' in line and 'pre-fence starters 0' in line
    assert 'legacy n=1' in line and 'pre-fence starters 1' in line
    assert dt.fence_regime_line([], wakes) == ''


def test_main_prints_the_fence_regime_line(tmp_path, capsys):
    root = site(tmp_path, [
        delivered(NOW - 3600, sha='aaaa', check=220.0, wait=500.0),
    ])
    record = json.loads((root / 'rec-0.json').read_text())
    record['lock_wait']['hold_started_at'] = record['created_at']
    (root / 'rec-0.json').write_text(json.dumps(record))
    code = dt.main(['--home', str(root.parent.parent), '--now', str(NOW),
                    '--min-count', '1'])
    assert code == 0
    assert 'fence regime: 1 of 1 record(s) hold written before the check' in capsys.readouterr().out


def test_drain_attribution_measures_the_running_wake_not_the_poll(tmp_path):
    """The hold ends with the last running wake, so the remaining run is the drain."""
    root = site(tmp_path, [])
    record = delivered(NOW - 3600, check=220.0, wait=800.0, activation=30.0)
    hold = record['lock_wait']['hold_started_at'] = record['created_at'] + 220.0
    acquired = record['lock_wait']['acquired_at']
    (root / 'rec.json').write_text(json.dumps(record))
    rows, _, _ = dt.read_delivered(root, NOW, 86400.0)
    wakes = [{'role': 'genome', 'started_at': hold - 900.0, 'ended_at': acquired - 3.0}]
    measured, at_end, rem_p50, rem_p90, hold_p50 = dt.drain_attribution(rows, wakes)
    assert (measured, at_end) == (1, 1)
    assert rem_p50 == rem_p90 == acquired - 3.0 - hold
    assert hold_p50 == acquired - hold
    # A wake that started after the hold is not a holder the drain waited for.
    late = [{'role': 'docs', 'started_at': hold + 60.0, 'ended_at': acquired}]
    assert dt.drain_attribution(rows, late)[:2] == (0, 0)
    assert dt.drain_attribution(rows, None) is None


def test_drain_attribution_anchors_an_early_hold_at_check_end(tmp_path):
    """A hold written at promotion start includes the check; the drain starts at check end."""
    root = site(tmp_path, [])
    record = delivered(NOW - 3600, check=220.0, wait=283.0, activation=30.0)
    created = record['created_at']
    record['lock_wait']['hold_started_at'] = created
    acquired = record['lock_wait']['acquired_at']
    (root / 'rec.json').write_text(json.dumps(record))
    rows, _, _ = dt.read_delivered(root, NOW, 86400.0)
    wakes = [{'role': 'genome', 'started_at': created - 900.0, 'ended_at': acquired - 3.0}]
    measured, at_end, rem_p50, rem_p90, hold_p50 = dt.drain_attribution(rows, wakes)
    assert (measured, at_end) == (1, 1)
    assert rem_p50 == rem_p90 == acquired - 3.0 - (created + 220.0)
    assert hold_p50 == acquired - (created + 220.0)


def test_drain_cuts_name_the_releasing_wakes_cut_kind(tmp_path):
    """A wait released by a hard-cap wake reports that, not a silent yield."""
    root = site(tmp_path, [])
    record = delivered(NOW - 3600, check=220.0, wait=500.0, activation=30.0)
    hold = record['lock_wait']['hold_started_at'] = record['created_at'] + 220.0
    acquired = record['lock_wait']['acquired_at']
    (root / 'rec.json').write_text(json.dumps(record))
    rows, _, _ = dt.read_delivered(root, NOW, 86400.0)
    hard = {'role': 'health', 'started_at': hold - 900.0, 'ended_at': acquired - 3.0,
            'cut_kind': 'hard_cap'}
    assert dt.drain_cuts(rows, [hard]) == {'hard_cap': 1}
    yielded = {'role': 'health', 'started_at': hold - 900.0, 'ended_at': acquired - 3.0,
               'cut_kind': 'none'}
    assert dt.drain_cuts(rows, [yielded]) == {'no cut': 1}
    assert dt.drain_cuts(rows, [{**yielded, 'cut_kind': None}]) == {'no cut': 1}
    # A wake that did not release the hold is not counted.
    late = {'role': 'docs', 'started_at': hold + 60.0, 'ended_at': acquired, 'cut_kind': None}
    assert dt.drain_cuts(rows, [late]) == {}
    assert dt.drain_cuts(rows, None) is None


def test_commit_at_extends_the_split_to_the_end_to_end_latency(tmp_path):
    record = delivered(NOW - 3600, check=220.0, wait=770.0, activation=31.0)
    record['commit_at'] = record['created_at'] - 480.0
    (tmp_path / 'one.json').write_text(json.dumps(record))
    rows, newest, unreadable = dt.read_delivered(tmp_path, NOW, 86400.0)
    assert unreadable == []
    assert newest['pre'] == 480.0
    assert newest['end_to_end'] == 1021.0 + 480.0
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'pre n=1 p50 8 min' in text
    assert 'end_to_end n=1 p50 25 min' in text
    assert 'commit-to-delivered 25 min' in text


def test_old_records_without_commit_at_omit_the_end_to_end_lines(tmp_path):
    record = delivered(NOW - 3600)
    (tmp_path / 'old.json').write_text(json.dumps(record))
    rows, newest, _ = dt.read_delivered(tmp_path, NOW, 86400.0)
    assert rows[0]['pre'] is None and rows[0]['end_to_end'] is None
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'pre n=' not in text and 'commit-to-delivered' not in text


def test_residual_is_per_row_wait_plus_gap_and_never_marginal_quantiles(tmp_path):
    record = delivered(NOW - 600, check=200.0, wait=800.0, activation=30.0)
    record['commit_at'] = record['created_at'] - 100.0
    (tmp_path / 'one.json').write_text(json.dumps(record))
    rows, newest, _ = dt.read_delivered(tmp_path, NOW, 86400.0)
    # total = 1030 s, check = 200 s, activation = 30 s -> residual = 800 s
    assert newest['residual'] == 800.0
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'residual (wait+gap; regression guard, not a promise) n=1 p50 13 min p90 13 min max 13 min' in text


def test_a_stage_with_thin_coverage_prints_insufficient_not_a_green_p90(tmp_path):
    root = site(tmp_path, [delivered(NOW - 600) for _ in range(4)])
    records = [json.loads((root / f'rec-{i}.json').read_text()) for i in range(4)]
    records[0]['lock_wait'] = {}
    for i, record in enumerate(records):
        (root / f'rec-{i}.json').write_text(json.dumps(record))
    rows, newest, _ = dt.read_delivered(root, NOW, 86400.0)
    text = dt.summarise(rows, newest, 86400.0, NOW)
    assert 'wait insufficient (n=3 of 4; needs 4)' in text
    assert 'wait n=3' not in text
    assert 'check n=4 p50' in text

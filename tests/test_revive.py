"""revive: restores only inside the guard's gates, never loops, never hides a failed action."""
import json

import pytest

from mishe_tauftauf import revive
from mishe_tauftauf.revive import STATE, GUARD

NOW = 2_000_000.0
LATCH = {'at': NOW - 1200, 'reason': 'cgroup OOM'}
READY = {'stability_satisfied': True, 'continuous_healthy_seconds': 500.0, 'detail': 'ok'}
UNITS = ('mishe-wake-health.path loaded inactive dead Mishe wake triggers\n'
         'mishe-wake-genome.path loaded active waiting Mishe wake triggers\n'
         'mishe-producer-dispatch.service loaded failed failed Mishe producer dispatch\n'
         'mishe-wake@genome.service loaded failed failed Mishe wake genome\n'
         'mishe-failed@mishe-wake@docs.service.service loaded failed failed Mishe failure report for mishe-wake@docs.service\n'
         'run-r1.scope loaded failed failed /x/python -m mishe_tauftauf.plant_boot inner\n')


class Fake(revive.Host):
    def __init__(self, tmp_path, *, latch=LATCH, emergency=False, ready=READY, inside=False, restores=(), mv_ok=True, corrupt_archive=False,
                 units=UNITS, views=False, io=0, restore_works=True, hold=False, life=None,
                 inventory=(), archives=(), start_fails=(), enabled=True, windows=None, shown=None, conditions=None,
                 active_timers=(), revive_units=None):
        super().__init__(tmp_path / 'site', tmp_path / 'repo')
        self.active_timers = set(active_timers)
        self.shown = shown
        self.conditions = conditions or {}
        self.t = NOW
        self.files, self.calls, self.inside, self.restores = {}, [], inside, list(restores)
        self.archives, self.start_fails, self.enabled, self.started = list(archives), set(start_fails), enabled, set()
        if inventory:
            self.files[str(revive.INVENTORY)] = json.dumps({'units': list(inventory)})
        self.latched = latch is not None
        if latch is not None:
            self.files[str(STATE / 'tripped')] = json.dumps(latch)
        self.mv_ok, self.corrupt_archive = mv_ok, corrupt_archive
        if emergency is True:
            emergency = {'at': NOW - 60, 'reason': 'external sentinel missing/stale/failed; transition lock wedged'}
        if emergency:
            self.files[str(revive.EMERGENCY)] = emergency if isinstance(emergency, str) else json.dumps(emergency)
        if hold:
            self.files[str(self.home / 'hold')] = 'maintenance'
        self.ready, self.units, self.views, self.io, self.restore_works, self.life = ready, units, views, io, restore_works, life
        self.windows = windows
        if windows is not None:
            self.files[str(self.home / 'presentation.json')] = json.dumps(
                {'active': ['genome', 'health'], 'resting': [], 'session': 'mishe'})
        self.normal = not self.latched
        self.healthy = 'NORMAL'
        self.revive_units = ('plant-tgft-revive.service', 'plant-bssh-revive.service',
                             'plant-gk-revive.service', 'plant-rtail-revive.service',
                             'plant-mishe-revive.service') if revive_units is None else tuple(revive_units)

    def now(self): return self.t
    def sleep(self, seconds): self.t += seconds
    def read(self, path): return self.files.get(str(path))
    def exists(self, path): return str(path) in self.files
    def write(self, path, text): self.files[str(path)] = text
    def append(self, path, text): self.files[str(path)] = self.files.get(str(path), '') + text
    def archived_restores(self): return self.restores
    def latch_archive_times(self): return list(self.archives)
    def inside_mishe(self): return self.inside

    def sha256(self, path):
        import hashlib
        text = self.files.get(str(path))
        return hashlib.sha256(text.encode()).hexdigest() if text is not None else None

    def run(self, argv, timeout=60, env=None):
        argv = list(argv)
        self.calls.append(argv)
        if argv[:2] == ['python3', GUARD] and argv[2] == 'status':
            state = (self.healthy if self.normal else 'TRIPPED')
            return 0, json.dumps({'status': {'state': state, 'life_support': self.life}}), ''
        if argv[:2] == ['python3', GUARD] and argv[2] == 'io-probe':
            return self.io, '', ''
        if argv[-1] == '--json':
            return 0, json.dumps(self.ready) if self.ready is not None else 'garbage', ''
        if argv[:3] == ['sudo', '-n', 'mv']:
            if not self.mv_ok:
                return 1, '', 'mv failed'
            self.files[argv[4]] = ('corrupted' if self.corrupt_archive else self.files.pop(argv[3]))
            return 0, '', ''
        if argv[:3] == ['sudo', '-n', 'python3']:
            self.verb = argv[-1]
            if self.restore_works:
                self.files.pop(str(STATE / 'tripped'), None)
                self.normal = True
                return 0, '', ''
            return 1, '', 'restore evidence must name exactly the latches it clears'
        if argv[:3] == ['systemctl', '--user', 'list-units']:
            names = argv[argv.index('--no-legend') + 1:]
            rows = ''.join(f'{u} loaded active running x\n' for u in sorted(self.started) if not names or u in names)
            return 0, self.units + rows, ''
        if argv[:3] == ['systemctl', '--user', 'list-unit-files']:
            return 0, ''.join(f'{u} enabled\n' for u in self.revive_units), ''
        if argv[:3] == ['systemctl', '--user', 'start']:
            args = argv[3:]
            if args and args[0] == '--no-block':
                args = args[1:]
            if args and args[0] in self.start_fails:
                return 1, '', 'Failed to start'
            if args:
                self.started.add(args[0])
            return 0, '', ''
        if argv[:3] == ['systemctl', '--user', 'is-active']:
            return 0, ('active' if argv[3] in self.active_timers else 'inactive'), ''
        if argv[:3] == ['systemctl', '--user', 'is-enabled']:
            return 0, ('enabled' if self.enabled else 'disabled'), ''
        if argv[:3] == ['systemctl', '--user', 'show']:
            shown = self.shown if self.shown is not None else ''.join(
                f'Id={name}\nConditionResult=yes\n\n' for name in argv[argv.index('ConditionResult') + 1:]
            )
            return 0, shown, ''
        if argv[0] == 'busctl' and 'GetUnit' in argv:
            return 0, json.dumps({'type': 'o', 'data': [f'/units/{argv[-1]}']}), ''
        if argv[0] == 'busctl' and 'get-property' in argv:
            return 0, self.conditions.get(argv[-3], ''), ''
        if argv[0] == 'tmux' and 'list-windows' in argv:
            return 0, '\n'.join(self.windows or []) + '\n', ''
        if argv[0] == 'tmux':
            return (0, 'mishe\n', '') if self.views else (1, '', 'no server')
        return 0, '', ''


def acted(h):
    return [c for c in h.calls if c[:2] == ['systemctl', '--user'] and c[2] in ('start', 'reset-failed', 'restart')]


def test_a_healthy_plant_is_left_alone(tmp_path):
    h = Fake(tmp_path, latch=None, units='mishe-wake-genome.path loaded active waiting x\n', views=True)
    r = revive.run(h)
    assert r.code == 0 and 'alive: nothing to revive' in r.lines[-1] and not acted(h)


def test_a_trip_is_restored_then_the_plant_is_revived(tmp_path):
    h = Fake(tmp_path)
    r = revive.run(h, diagnosis='tmux scrollback')
    assert r.code == 0 and 'latch cleared' in ' '.join(r.lines)
    assert h.verb == 'rearm' and not any('--evidence' in c for c in h.calls)   # no life support configured
    assert ['systemctl', '--user', 'start', 'mishe-wake-health.path'] in h.calls
    assert ['systemctl', '--user', 'reset-failed', 'mishe-wake@genome.service'] in h.calls
    assert ['systemctl', '--user', 'reset-failed', 'mishe-producer-dispatch.service'] not in h.calls   # detector failures stay
    # A killed failure report carries no verdict: it is reset like a wake, not kept as evidence.
    assert ['systemctl', '--user', 'reset-failed', 'mishe-failed@mishe-wake@docs.service.service'] in h.calls
    assert ['systemctl', '--user', 'restart', 'plant-mishe-ui.service'] in h.calls
    evidence = next(v for k, v in h.files.items() if k.endswith('-revive.json'))
    doc = json.loads(evidence)
    assert doc['clears'] == {'tripped': LATCH} and doc['verification'] and 'tmux scrollback' in evidence
    log = h.files[str(h.home / 'operator/guard-actions.jsonl')]
    assert 'revive-rearm' in log and 'revive-units' in log and 'mishe-wake@genome.service' in log


@pytest.mark.parametrize('kw, why', [
    (dict(emergency={'at': NOW - 60, 'reason': 'configuration unavailable'}), 'emergency latch'),
    (dict(emergency={'at': NOW - 60, 'reason': 'state directory unavailable'}), 'emergency latch'),
    (dict(emergency={'reason': 'no timestamp'}), 'emergency latch'),
    (dict(emergency='{}'), 'emergency latch'),
    (dict(emergency='not json'), 'unreadable emergency latch'),
    (dict(emergency={'at': True, 'reason': 'transition lock wedged'}), 'emergency latch'),
    (dict(inside=True), 'inside /mishe.slice'),
    (dict(ready=dict(READY, stability_satisfied=False, detail='only 30 s healthy')), 'readiness gate is not satisfied'),
    (dict(ready=None), 'readiness gate is not satisfied'),
    (dict(restores=[(NOW - 100 * i, 'cgroup OOM') for i in range(24)]), '24 restores in 3 h'),
    (dict(life={'state': 'DEAD'}), 'life support'),
])
def test_every_gate_refuses_and_changes_nothing(tmp_path, kw, why):
    h = Fake(tmp_path, **kw)
    r = revive.run(h)
    assert r.code == 2 and why in ' '.join(r.lines)
    assert not any(c[:3] == ['sudo', '-n', 'python3'] for c in h.calls) and not acted(h)
    assert str(STATE / 'tripped') in h.files

def test_ignore_cap_skips_only_the_cap(tmp_path):
    h = Fake(tmp_path, restores=[(NOW - 100 * i, 'cgroup OOM') for i in range(24)])
    r = revive.run(h, ignore_cap=True)
    assert r.code == 0 and any('skipped by an explicit --ignore-cap' in l for l in r.lines)
    h = Fake(tmp_path, restores=[(NOW - 100 * i, 'cgroup OOM') for i in range(24)], inside=True)
    assert revive.run(h, ignore_cap=True).code == 2


def test_restore_backoff_grows_then_caps_at_one_hour():
    assert revive.restore_backoff_seconds(23) == 0
    assert revive.restore_backoff_seconds(24) == 300
    assert revive.restore_backoff_seconds(25) == 600
    assert revive.restore_backoff_seconds(27) == 2400
    assert revive.restore_backoff_seconds(28) == 3600
    assert revive.restore_backoff_seconds(40) == 3600


def test_backoff_for_one_reason_does_not_block_a_new_reason(tmp_path):
    h = Fake(tmp_path, restores=[(NOW - 100 * i, 'host filesystem probe unavailable') for i in range(24)])
    r = revive.run(h, auto=True)
    assert r.code == 0 and str(STATE / 'tripped') not in h.files


def test_auto_revival_is_not_permanently_stopped_by_the_restore_budget(tmp_path):
    # After many restores in a day the next automatic attempt waits out the bounded
    # backoff, then rearms without a human; the previous hard cap left the plant dead.
    inside = [(NOW - 3500 - 60 * i, 'cgroup OOM') for i in range(30)]
    h = Fake(tmp_path, restores=inside)
    r = revive.run(h, auto=True)
    assert r.code == 2 and 'backs off 100 s more' in ' '.join(r.lines)
    assert not any(c[:3] == ['sudo', '-n', 'python3'] for c in h.calls)
    assert str(STATE / 'tripped') in h.files

    enough = [(NOW - 3700 - 60 * i, 'cgroup OOM') for i in range(30)]
    h = Fake(tmp_path, restores=enough)
    r = revive.run(h, auto=True)
    assert r.code == 0 and str(STATE / 'tripped') not in h.files
    assert 'restore backoff after 30 restores in 3 h has elapsed' in ' '.join(r.lines)
    assert any(c[:3] == ['sudo', '-n', 'python3'] for c in h.calls)

EMERGENCY_WEDGE = {'at': NOW - 60, 'reason': 'external sentinel missing/stale/failed; transition lock wedged'}


def test_a_wedged_emergency_is_archived_unchanged_and_the_plant_revives(tmp_path):
    h = Fake(tmp_path, emergency=EMERGENCY_WEDGE)
    before = h.files[str(revive.EMERGENCY)]
    r = revive.run(h, auto=True, diagnosis='sentinel starved under disk stall')
    assert r.code == 0 and str(revive.EMERGENCY) not in h.files
    archived = [v for k, v in h.files.items() if 'emergency-dispositioned-' in k]
    assert archived == [before]  # bytes preserved exactly, as the manual disposition keeps them
    assert any('archived unchanged' in line for line in r.lines)
    assert 'revive-emergency-disposition' in h.files[str(h.home / 'operator/guard-actions.jsonl')]
    assert h.verb == 'rearm'


def test_a_wedged_emergency_without_a_trip_still_revives(tmp_path):
    h = Fake(tmp_path, latch=None, emergency=EMERGENCY_WEDGE, units='mishe-wake-genome.path loaded active waiting x\n', views=True)
    r = revive.run(h, auto=True)
    assert r.code == 0 and str(revive.EMERGENCY) not in h.files and h.verb == 'rearm'


def test_a_wedge_is_never_archived_before_the_budget_gate(tmp_path):
    h = Fake(tmp_path, emergency=EMERGENCY_WEDGE, restores=[(NOW - 100 * i, 'cgroup OOM') for i in range(24)])
    r = revive.run(h)
    assert r.code == 2 and '24 restores in 3 h' in ' '.join(r.lines)
    assert str(revive.EMERGENCY) in h.files and not any(c[:3] == ['sudo', '-n', 'mv'] for c in h.calls)


def test_a_wedge_is_never_archived_before_the_readiness_gate(tmp_path):
    h = Fake(tmp_path, emergency=EMERGENCY_WEDGE, ready=dict(READY, stability_satisfied=False, detail='only 30 s healthy'))
    r = revive.run(h)
    assert r.code == 2 and 'readiness gate is not satisfied' in ' '.join(r.lines)
    assert str(revive.EMERGENCY) in h.files and not any(c[:3] == ['sudo', '-n', 'mv'] for c in h.calls)


def test_a_failed_archive_or_a_changed_record_stays_latched_for_a_human(tmp_path):
    failed = Fake(tmp_path, emergency=EMERGENCY_WEDGE, mv_ok=False)
    r = revive.run(failed)
    assert r.code == 3 and str(revive.EMERGENCY) in failed.files and str(STATE / 'tripped') in failed.files
    assert not any(c[:3] == ['sudo', '-n', 'python3'] for c in failed.calls)
    changed = Fake(tmp_path, emergency=EMERGENCY_WEDGE, corrupt_archive=True)
    r = revive.run(changed)
    assert r.code == 3 and 'does not match' in ' '.join(r.lines)
    assert not any(c[:3] == ['sudo', '-n', 'python3'] for c in changed.calls)


def test_a_dry_run_plans_the_archive_and_changes_nothing(tmp_path):
    h = Fake(tmp_path, emergency=EMERGENCY_WEDGE)
    r = revive.run(h, dry_run=True)
    assert r.code == 0 and 'would archive the emergency latch' in ' '.join(r.lines)
    assert str(revive.EMERGENCY) in h.files and not any(c[:3] == ['sudo'] for c in h.calls)


def test_with_life_support_configured_the_evidence_restore_is_used(tmp_path):
    h = Fake(tmp_path, life={'state': 'PANES_LIVE'})
    assert revive.run(h).code == 0 and h.verb == 'restore'
    assert any(c[-3:-1] == ['--evidence', next(k for k in h.files if k.endswith('-revive.json'))] for c in h.calls)


def test_ready_is_a_healthy_guard_state_and_an_odd_state_is_left_alone(tmp_path):
    h = Fake(tmp_path)
    h.healthy = 'READY'
    assert revive.run(h).code == 0
    settling = Fake(tmp_path, latch=None)
    settling.healthy = 'RESTORING'
    r = revive.run(settling)
    assert 'waiting for it to settle' in ' '.join(r.lines) and not acted(settling)


@pytest.mark.parametrize('repeats', [0, 1, 3, 9])
def test_a_young_trip_revives_on_readiness_alone_but_repeats_are_reported(tmp_path, repeats):
    # Crash-only (2026-12-11): no trip-age cooldown. A 1 s-old trip whose
    # readiness gate passes revives unattended; repeats are reported, and
    # the daily restore budget (not age) is what stops a loop.
    restores = [(NOW - 1000 * (i + 1), 'cgroup OOM') for i in range(repeats)]
    h = Fake(tmp_path, latch=dict(LATCH, at=NOW - 1), restores=restores)
    r = revive.run(h, auto=True)
    assert r.code == 0 and str(STATE / 'tripped') not in h.files
    assert (f'{repeats} restore(s) for this reason' in ' '.join(r.lines)) is bool(repeats)


def test_auto_pass_waits_out_the_remaining_stability_window(tmp_path):
    # 2026-12-16 17:31Z: the timer fired at 111 s of the required 120 s and
    # refused, leaving the plant down until the next five-minute tick. An
    # automatic pass must wait the nine seconds instead.
    class NearlyReady(Fake):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.checks = 0

        def run(self, argv, timeout=60, env=None):
            argv = list(argv)
            if argv[-1] == '--json':
                self.calls.append(argv)
                self.checks += 1
                if self.checks == 1:
                    return 0, json.dumps({
                        'stability_satisfied': False, 'blocking_fields': [],
                        'continuous_healthy_seconds': 111.0, 'stability_required_seconds': 120,
                        'detail': 'latched, and the continuous healthy interval is 111s of the required 120s'}), ''
            return super().run(argv, timeout, env)

    h = NearlyReady(tmp_path)
    r = revive.run(h, auto=True)
    assert r.code == 0 and str(STATE / 'tripped') not in h.files
    assert h.checks == 2 and h.t >= NOW + 10
    assert 'waiting in this pass' in ' '.join(r.lines)


def test_only_an_automatic_stability_shortfall_waits(tmp_path):
    # A pressure/probe block is not a countdown and must refuse at once.
    pressure = {'stability_satisfied': False, 'blocking_fields': ['io_pressure 24.28 >= 10'],
                'continuous_healthy_seconds': 111.0, 'stability_required_seconds': 120,
                'detail': 'latched, and the restore gate is failing: io_pressure 24.28 >= 10'}
    h = Fake(tmp_path, ready=pressure)
    r = revive.run(h, auto=True)
    assert r.code == 2 and h.t == NOW and 'readiness gate is not satisfied' in ' '.join(r.lines)
    # A manual pass keeps its immediate refusal even when only the interval is short.
    manual = Fake(tmp_path, ready={'stability_satisfied': False, 'blocking_fields': [],
                                   'continuous_healthy_seconds': 111.0, 'stability_required_seconds': 120,
                                   'detail': 'latched, and the continuous healthy interval is 111s of the required 120s'})
    r = revive.run(manual)
    assert r.code == 2 and manual.t == NOW
    assert not any('waiting in this pass' in line for line in r.lines)


def test_a_failed_restore_is_reported_not_hidden(tmp_path):
    h = Fake(tmp_path, restore_works=False)
    r = revive.run(h)
    assert r.code == 3 and 'STILL PRESENT' in ' '.join(r.lines) and not acted(h)
    assert '"exit": 1' in h.files[str(h.home / 'operator/guard-actions.jsonl')]


def test_unreadable_guard_or_filesystem_probe_is_undecidable(tmp_path):
    assert revive.run(Fake(tmp_path, io=1)).code == 3
    class Blind(Fake):
        def run(self, argv, timeout=60, env=None):
            return (1, '', 'boom') if argv[:2] == ['python3', GUARD] else super().run(argv, timeout, env)
    assert revive.run(Blind(tmp_path)).code == 3


def test_dry_run_changes_nothing_and_a_hold_is_respected(tmp_path):
    h = Fake(tmp_path)
    assert revive.run(h, dry_run=True).code == 0
    assert not any(c[:1] == ['sudo'] for c in h.calls) and not acted(h) and str(STATE / 'tripped') in h.files
    held = Fake(tmp_path, latch=None, hold=True)
    r = revive.run(held)
    assert 'HELD' in ' '.join(r.lines) and str(held.home / 'hold') in held.files


def test_boundary_decoders_never_trust_malformed_input():
    from mishe_tauftauf import revive_boundary as b
    assert b.decode_json('{bad') is None and b.decode_json(None) is None
    assert b.jsonl('{"a":1}\nnot json\n[1]\n') == [{'a': 1}]
    assert b.restore_archive('tripped-1500000000000000000.json', '{"reason": "x"}') == (1.5e9, 'x')
    assert b.restore_archive('tripped-latest.json', '{"reason": "x"}') is None
    assert b.unit_kind('mishe-wake-docs.path') == 'wake-path' and b.unit_kind('run-x.scope') == 'other'
    assert b.unit_kind('mishe-wake@docs.service') == 'wake-service' and b.unit_kind('mishe-producer-x.service') == 'service'
    assert b.unit_kind('mishe-failed@mishe-wake@docs.service.service') == 'failure-report'
    assert b.unit_rows('a.service loaded failed failed Some thing\nshort\n') == [('a.service', 'failed', 'failed', 'Some thing')]
    assert b.unit_condition_results('Id=a.service\nConditionResult=no\nId=b.service\nConditionResult=yes\n') == {
        'a.service': False, 'b.service': True,
    }


PHONE = ('light-cycle-monitor.service', 'android-body-rendezvous.service')
PHONE_UP = ''.join(f'{u} loaded active running x\n' for u in PHONE)


def test_a_healthy_pass_samples_the_running_inventory_and_starts_nothing(tmp_path):
    h = Fake(tmp_path, latch=None, inventory=PHONE, units=PHONE_UP, views=True)
    r = revive.run(h)
    doc = json.loads(h.files[str(h.home / revive.RUNNING)])
    assert doc['active'] == sorted(PHONE) and doc['checked'] == NOW and 'owed' not in doc
    assert not acted(h) and r.code == 0 and 'alive: nothing to revive' in r.lines[-1]


def test_units_running_before_a_trip_come_back_after_rearm(tmp_path):
    h = Fake(tmp_path, inventory=PHONE)           # latched: the guard stopped the phone units
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': list(PHONE), 'checked': NOW - 600})
    r = revive.run(h)
    assert r.code == 0 and h.verb == 'rearm'
    assert set(PHONE) <= h.started
    doc = json.loads(h.files[str(h.home / revive.RUNNING)])
    assert doc['owed'] == [] and set(PHONE) <= set(doc['active'])
    assert 'restarted after rearm' in ' '.join(r.lines)


def test_units_revived_by_a_rearm_are_owed_again_after_another_trip(tmp_path):
    """A trip between the revive and the next healthy sample must not forget the revived units."""
    h = Fake(tmp_path, inventory=PHONE)
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': list(PHONE), 'checked': NOW - 600})
    assert revive.run(h).code == 0
    doc = json.loads(h.files[str(h.home / revive.RUNNING)])
    assert set(PHONE) <= set(doc['active']), 'revive must record the units it started as active'

    # Another trip stops them before any healthy pass could sample them, then the guard rearms.
    h.started.clear()
    h.archives.append(NOW - 10)
    h.t = NOW + 300
    h.files[str(STATE / 'tripped')] = json.dumps({'at': NOW - 10, 'reason': 'host filesystem probe unavailable'})
    h.latched = True
    h.normal = False
    r = revive.run(h)
    assert r.code == 0 and set(PHONE) <= h.started, r.lines
    assert 'restarted after rearm' in ' '.join(r.lines)


def test_a_rearm_seen_only_in_the_archive_still_owes_the_pre_trip_set(tmp_path):
    h = Fake(tmp_path, latch=None, inventory=PHONE, archives=(NOW - 100,))   # trip and rearm between two passes
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': list(PHONE), 'checked': NOW - 600})
    r = revive.run(h)
    assert r.code == 0 and set(PHONE) <= h.started, r.lines


def test_a_unit_that_stays_down_is_unknown_and_retried_not_silent(tmp_path):
    h = Fake(tmp_path, inventory=PHONE, start_fails=('light-cycle-monitor.service',))
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': list(PHONE), 'checked': NOW - 600})
    r = revive.run(h)
    text = ' '.join(r.lines)
    assert r.code == 3 and 'UNKNOWN' in text and 'light-cycle-monitor.service' in text
    doc = json.loads(h.files[str(h.home / revive.RUNNING)])
    assert doc['owed'] == ['light-cycle-monitor.service'] and doc['attempts'] == {'light-cycle-monitor.service': 1}
    assert 'light-cycle-monitor.service' not in doc['active'] and 'android-body-rendezvous.service' in doc['active']


def test_owed_unit_gives_up_after_the_bounded_attempts(tmp_path):
    h = Fake(tmp_path, latch=None, inventory=PHONE, start_fails=PHONE)
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': [], 'owed': list(PHONE), 'checked': NOW,
                                                         'attempts': {u: revive.MAX_OWED_ATTEMPTS - 1 for u in PHONE}})
    r = revive.run(h)
    assert r.code == 3 and 'gave up' in ' '.join(r.lines)
    assert json.loads(h.files[str(h.home / revive.RUNNING)])['owed'] == []


def test_a_disabled_owed_unit_is_reported_and_not_enabled_by_revive(tmp_path):
    h = Fake(tmp_path, latch=None, inventory=PHONE, enabled=False)
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': [], 'owed': [PHONE[0]], 'checked': NOW})
    r = revive.run(h)
    assert 'is not enabled' in ' '.join(r.lines)
    assert not any(c[:3] == ['systemctl', '--user', 'enable'] for c in h.calls)


def test_dry_run_samples_nothing_and_starts_nothing(tmp_path):
    h = Fake(tmp_path, inventory=PHONE)
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': list(PHONE), 'checked': NOW - 600})
    before = h.files[str(h.home / revive.RUNNING)]
    revive.run(h, dry_run=True)
    assert h.files[str(h.home / revive.RUNNING)] == before and not h.started


def test_a_given_up_unit_stays_unknown_on_every_pass_until_it_is_back(tmp_path):
    h = Fake(tmp_path, latch=None, inventory=PHONE, start_fails=PHONE)
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': [], 'owed': list(PHONE), 'checked': NOW,
                                                         'attempts': {u: revive.MAX_OWED_ATTEMPTS - 1 for u in PHONE}})
    first = revive.run(h)
    assert first.code == 3 and 'gave up after 12 attempts' in ' '.join(first.lines)
    starts = lambda: [c[3] for c in h.calls if c[:3] == ['systemctl', '--user', 'start'] and c[3] in PHONE]
    starts_after_give_up = len(starts())
    second = revive.run(h)                       # no change in the world: the record must still say UNKNOWN
    assert second.code == 3 and all(u in ' '.join(second.lines) for u in PHONE)
    assert starts_after_give_up == 2 and len(starts()) == 2   # one attempt per unit on pass 1, none on pass 2
    doc = json.loads(h.files[str(h.home / revive.RUNNING)])
    assert doc['owed'] == [] and doc['unknown'] == {u: revive.MAX_OWED_ATTEMPTS for u in PHONE}


def test_a_given_up_unit_that_comes_back_clears_its_record(tmp_path):
    h = Fake(tmp_path, latch=None, inventory=PHONE, units=PHONE_UP)
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': [], 'owed': [], 'checked': NOW,
                                                         'unknown': {PHONE[0]: revive.MAX_OWED_ATTEMPTS}})
    r = revive.run(h)
    assert r.code == 0 and 'back up after giving up' in ' '.join(r.lines)
    assert json.loads(h.files[str(h.home / revive.RUNNING)])['unknown'] == {}


def test_a_new_trip_gives_a_newly_owed_unit_a_fresh_retry_budget(tmp_path):
    h = Fake(tmp_path, inventory=PHONE, start_fails=(PHONE[0],))     # latched: the guard stopped the units
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': [PHONE[0]], 'checked': NOW - 600,
                                                         'attempts': {PHONE[0]: revive.MAX_OWED_ATTEMPTS - 1}})
    r = revive.run(h)
    text = ' '.join(r.lines)
    doc = json.loads(h.files[str(h.home / revive.RUNNING)])
    assert 'gave up' not in text and 'still down after the rearm' in text
    assert doc['attempts'] == {PHONE[0]: 1} and doc.get('unknown', {}) == {}
    assert doc['owed'] == [PHONE[0]]


def test_an_owed_unit_already_back_on_its_own_is_cleared_from_owed(tmp_path):
    h = Fake(tmp_path, latch=None, inventory=PHONE)
    h.started = {PHONE[0]}                          # systemd already has it running; the record still says owed
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': [], 'owed': [PHONE[0]], 'checked': NOW})
    revive.run(h)
    assert json.loads(h.files[str(h.home / revive.RUNNING)])['owed'] == []
    assert not any(c[:3] == ['systemctl', '--user', 'start'] and c[3] == PHONE[0] for c in h.calls)


def test_a_dry_run_reports_a_persisting_unknown_record(tmp_path):
    h = Fake(tmp_path, latch=None, inventory=PHONE)
    h.files[str(h.home / revive.RUNNING)] = json.dumps({'active': [], 'checked': NOW,
                                                         'unknown': {PHONE[1]: revive.MAX_OWED_ATTEMPTS}})
    r = revive.run(h, dry_run=True)
    assert r.code == 3 and 'gave up after 12 attempts' in ' '.join(r.lines) and not acted(h)


FULL = ['genome', 'health', 'chat', 'git', 'wakes']
HEALTHY = 'mishe-wake-genome.path loaded active waiting x\n'


def test_a_session_missing_mind_windows_is_not_views_up_and_gets_rebuilt(tmp_path):
    h = Fake(tmp_path, latch=None, units=HEALTHY, views=True, windows=['chat', 'git', 'wakes'])
    r = revive.run(h)
    assert 'views DOWN (missing: genome, health)' in r.lines[0]
    assert ['systemctl', '--user', 'restart', 'plant-mishe-ui.service'] in h.calls


def test_a_complete_session_is_left_alone(tmp_path):
    h = Fake(tmp_path, latch=None, units=HEALTHY, views=True, windows=FULL)
    r = revive.run(h)
    assert 'views up' in r.lines[0] and 'alive: nothing to revive' in r.lines[-1] and not acted(h)


def test_without_a_readable_presentation_only_the_session_is_judged(tmp_path):
    h = Fake(tmp_path, latch=None, units=HEALTHY, views=True)
    assert 'alive: nothing to revive' in revive.run(h).lines[-1]


HOLD_OFF = [revive.sys.executable, '-m', 'mishe_tauftauf', 'hold', 'off']


def test_a_restored_trip_re_offers_the_wakes_it_skipped(tmp_path):
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL)
    r = revive.run(h, auto=True)
    assert HOLD_OFF in h.calls and 'mishe hold off (re-offer skipped wakes)' in r.actions


PRODUCER_DOWN = 'mishe-producer-footprint.service loaded inactive dead x\n'
PRODUCER_SKIPPED = 'Id=mishe-producer-footprint.service\nConditionResult=no\n\nId=mishe-producer-dispatch.service\nConditionResult=yes\n'
GUARD_SKIP = ['ConditionPathExists', False, True, str(STATE / 'tripped'), -1]


def condition_result(*rows):
    return json.dumps({'type': 'a(sbbsi)', 'data': list(rows)})


def test_a_rearm_starts_the_producers_the_trip_skipped_and_not_the_others(tmp_path):
    foreign = 'm2shell-producer-footprint.service'
    unrelated = 'mishe-producer-household-activity.service'
    units = UNITS + PRODUCER_DOWN + ''.join(f'{name} loaded inactive dead x\n' for name in (foreign, unrelated))
    shown = PRODUCER_SKIPPED + ''.join(f'\nId={name}\nConditionResult=no\n' for name in (foreign, unrelated))
    conditions = {
        '/units/mishe-producer-footprint.service': condition_result(GUARD_SKIP),
        f'/units/{foreign}': condition_result(GUARD_SKIP),
        f'/units/{unrelated}': condition_result(['ConditionPathExists', False, False, '/other-gate', -1]),
    }
    h = Fake(tmp_path, units=units, shown=shown, views=True, windows=FULL, conditions=conditions)
    r = revive.run(h, auto=True)
    assert r.code == 0
    assert [action for action in r.actions if action.startswith('start ') and '-producer-' in action] == [
        'start mishe-producer-footprint.service',
    ]


def test_a_trip_skipped_producer_with_an_active_timer_is_left_to_its_timer(tmp_path):
    # 2026-12-09: a rearm start on top of a live timer used the 4th start in the 5-min budget and was refused.
    h = Fake(tmp_path, units=UNITS + PRODUCER_DOWN, shown=PRODUCER_SKIPPED, views=True, windows=FULL,
             conditions={'/units/mishe-producer-footprint.service': condition_result(GUARD_SKIP)},
             active_timers=('mishe-producer-footprint.timer',))
    r = revive.run(h, auto=True)
    assert r.code == 0
    assert 'start mishe-producer-footprint.service' not in r.actions
    assert any('left to its timer' in line and 'mishe-producer-footprint.service' in line for line in r.lines)


def test_unreadable_skip_evidence_is_unknown_and_starts_nothing(tmp_path):
    h = Fake(tmp_path, units=UNITS + PRODUCER_DOWN, shown=PRODUCER_SKIPPED, views=True, windows=FULL,
             conditions={'/units/mishe-producer-footprint.service': '{broken'})
    r = revive.run(h, auto=True)
    assert r.code == 3
    assert any('mishe-producer-footprint.service' in line and 'UNDECIDABLE' in line for line in r.lines)
    assert 'start mishe-producer-footprint.service' not in r.actions


def test_a_dry_run_that_rearms_nothing_starts_no_producer(tmp_path):
    h = Fake(tmp_path, units=UNITS + PRODUCER_DOWN, shown=PRODUCER_SKIPPED, views=True, windows=FULL)
    r = revive.run(h, auto=True, dry_run=True)
    assert not [c for c in h.calls if c[:3] == ['systemctl', '--user', 'start'] and 'footprint' in c[3]]
    assert not any('producers the trip skipped' in line for line in r.lines)


def test_a_healthy_plant_with_no_trip_starts_no_producer(tmp_path):
    h = Fake(tmp_path, latch=None, units=UNITS + PRODUCER_DOWN, shown=PRODUCER_SKIPPED, views=True, windows=FULL)
    revive.run(h)
    assert not [c for c in h.calls if c[:3] == ['systemctl', '--user', 'show']]


def test_a_held_plant_or_a_dry_run_never_gets_hold_off(tmp_path):
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL, hold=True)
    revive.run(h, auto=True)
    assert HOLD_OFF not in h.calls
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL)
    revive.run(h, auto=True, dry_run=True)
    assert HOLD_OFF not in h.calls


def test_a_healthy_plant_with_no_trip_is_not_re_offered(tmp_path):
    h = Fake(tmp_path, latch=None, units=HEALTHY, views=True, windows=FULL)
    revive.run(h)
    assert HOLD_OFF not in h.calls

def test_a_rearm_resets_the_trip_oneshots_failed_state(tmp_path):
    # 2026-12-16: the trip oneshot exits 1 by design, so systemd kept it failed 109 min after
    # the rearm and failed-unit-residue read that as a lost failure report. The reset clears
    # only systemd's failed state; the journal keeps the trip's record.
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL)
    r = revive.run(h, auto=True)
    assert r.code == 0, r.lines
    assert ['sudo', '-n', 'systemctl', 'reset-failed', revive.TRIP_UNIT] in h.calls
    assert f'reset-failed {revive.TRIP_UNIT}' in r.actions
    assert f'reset failed state of {revive.TRIP_UNIT}' in ' '.join(r.lines)


def test_a_healthy_pass_without_a_rearm_leaves_the_trip_unit_alone(tmp_path):
    h = Fake(tmp_path, latch=None, units=HEALTHY, views=True, windows=FULL)
    revive.run(h)
    assert not any(revive.TRIP_UNIT in c for c in h.calls)


def test_a_dry_run_rearm_does_not_reset_the_trip_unit(tmp_path):
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL)
    revive.run(h, auto=True, dry_run=True)
    assert not any(revive.TRIP_UNIT in c for c in h.calls)


def test_a_failed_trip_unit_reset_is_reported_not_hidden(tmp_path):
    class ResetFails(Fake):
        def run(self, argv, timeout=60, env=None):
            argv = list(argv)
            if argv == ['sudo', '-n', 'systemctl', 'reset-failed', revive.TRIP_UNIT]:
                self.calls.append(argv)
                return 1, '', 'Failed to reset failed state: Access denied'
            return super().run(argv, timeout, env)
    h = ResetFails(tmp_path, units=HEALTHY, views=True, windows=FULL)
    r = revive.run(h, auto=True)
    assert r.code == 3
    assert f'reset-failed {revive.TRIP_UNIT} failed: Failed to reset failed state: Access denied' in ' '.join(r.lines)
    assert f'reset-failed {revive.TRIP_UNIT}' not in r.actions


def test_main_rearm_kicks_other_plant_revives(tmp_path):
    # The kick list is discovered from installed units, so a plant bound after the
    # hardcoded tuple was written (gbt, 2026-12-16) is kicked without a code change,
    # and a parked plant with no revive unit (nginx2root) is simply absent.
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL,
             revive_units=('plant-gbt-revive.service', 'plant-tgft-revive.service',
                           'plant-mishe-revive.service'))
    r = revive.run(h, auto=True)
    assert 'start plant-gbt-revive.service' in r.actions, r.actions
    assert 'start plant-tgft-revive.service' in r.actions, r.actions
    assert 'start plant-mishe-revive.service' not in r.actions, r.actions
    # Sibling revives are queued without waiting for their own exit status.
    assert ['systemctl', '--user', 'start', '--no-block', 'plant-gbt-revive.service'] in h.calls
    assert ['systemctl', '--user', 'start', '--no-block', 'plant-tgft-revive.service'] in h.calls


def test_main_rearm_starts_the_dual_probe_before_its_timer(tmp_path):
    # 2026-12-26 06:25Z: a rearm left mishe-dual-probe skipped by the latch condition; doctor ran
    # 9 s after the rearm and reported RED until the probe timer fired four minutes later.
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL)
    r = revive.run(h, auto=True)
    assert 'start mishe-dual-probe.service' in r.actions, r.actions
    assert r.code == 0, r.lines


def test_dual_probe_start_failure_after_rearm_is_reported(tmp_path):
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL,
             start_fails=('mishe-dual-probe.service',))
    r = revive.run(h, auto=True)
    assert r.code == 3
    assert any('start mishe-dual-probe.service failed after rearm' in line for line in r.lines), r.lines


def test_main_rearm_with_no_other_revive_units_is_clean(tmp_path):
    h = Fake(tmp_path, units=HEALTHY, views=True, windows=FULL, revive_units=())
    r = revive.run(h, auto=True)
    assert r.code == 0, r.lines
    assert not any('revive' in a for a in r.actions), r.actions


def test_non_main_plant_does_not_kick_others(tmp_path):
    h = Fake(tmp_path, units='tgft-wake-trainer.path loaded active waiting x\n', views=True)
    h.prefix = 'tgft'
    r = revive.run(h, auto=True)
    assert not any(a.startswith('start plant-') and 'revive' in a for a in r.actions)


def test_prefix_probe_lists_only_that_plant(tmp_path):
    units = 'tgft-wake-trainer.path loaded inactive dead x\nmishe-wake-genome.path loaded inactive dead x\n'
    h = Fake(tmp_path, latch=None, units=units, views=True)
    h.prefix = 'tgft'
    p = revive.probe(h)
    assert p.needs_start == ['tgft-wake-trainer.path']


def test_main_accepts_the_flags_the_unit_passes():
    # 2026-12-15: plant-mishe-revive.service failed 3x in 10 min with
    # AttributeError: 'Namespace' object has no attribute 'diagnosis' after
    # 2c45a9273 replaced the --diagnosis flag with --prefix. main() must accept
    # exactly what the unit's ExecStart passes.
    from mishe_tauftauf import revive_boundary as b
    argv = ['--auto', '--home', '/h', '--repo', '/r']
    args = b.arguments(argv)
    assert args.auto and args.prefix == 'mishe' and str(args.home) == '/h'
    assert b.arguments(argv + ['--prefix', 'tgft']).prefix == 'tgft'

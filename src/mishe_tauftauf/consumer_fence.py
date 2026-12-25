"""Bounded observation of owned in-memory consumers across a pin transition.

Local systemd/cgroup adapter. No service is stopped or restarted here.
A oneshot caught mid-start (activating, cgroup or invocation not yet visible)
is transient evidence: drain retries it until the same deadline and fails
closed with the last error if it is still UNKNOWN then.
"""
import json
import os
from pathlib import Path
import subprocess
import time

PROPERTIES = 'Id,Type,ActiveState,SubState,MainPID,ControlGroup,InvocationID,ExecMainStartTimestampMonotonic,Environment,FragmentPath,ExecStart,KillMode'
TRANSIENT_UNKNOWN = ('active cgroup evidence UNKNOWN', 'invocation evidence UNKNOWN', 'active unit properties UNKNOWN')
RETRY_INTERVAL_S = 2
# A pinned oneshot consumer started just before the cutoff may run to its own TimeoutStartSec, which is the
# producer's engine --timeout + 30 (producers.load): readings 600 s -> 630 s. The drain window must cover that
# plus a margin; 150 s cut a legitimately running 300 s consumer (2026-11-13 moving-pin ca3952a6 revert).
CONSUMER_MAX_RUN_S = 630
# A wake is a pinned consumer too (mishe-wake@ROLE). A productive wake runs to the engine's hard cap
# (engine_router.DEFAULT_HARD_TIMEOUT_S = 3600 s) plus the stall slack (discovery.LOOP_STALL_SLACK_SECONDS
# = 300 s). A 420 s drain cut four old-pin wakes still running (moving-pin-235105 rolled back 2026-11-29
# with rollback_failed_at set), so the drain must cover the longest legitimate wake. Constants are
# literal here to keep this low-level module free of the engine import; test_consumer_fence pins them.
WAKE_MAX_RUN_S = 3600 + 300
DRAIN_MARGIN_S = 90
DRAIN_TIMEOUT_S = max(CONSUMER_MAX_RUN_S, WAKE_MAX_RUN_S) + DRAIN_MARGIN_S


def is_transient(error):
    """True when a pending_old error is mid-start evidence a drain may retry, not a failure."""
    return str(error).split(':')[0] in TRANSIENT_UNKNOWN


USER_BUS_READ_RETRIES = 2
"""Extra attempts for a read-only ``systemctl --user`` query: a user-bus disconnect is transient.

2026-11-21 run 005235 rolled back ffa5725d on ``Failed to get properties: Message recipient
disconnected from message bus without replying`` from one ``show``; the same query succeeded
seconds later. A read-only query is safe to repeat; a failure still raises after the last try.
"""


def command(argv, timeout=10, deadline=None, sleep=time.sleep):
    retries = USER_BUS_READ_RETRIES if list(argv[:2]) == ['systemctl', '--user'] else 0
    for attempt in range(retries + 1):
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("consumer inventory budget exhausted")
            attempt_timeout = min(timeout, remaining)
        else:
            attempt_timeout = timeout
        try:
            return subprocess.check_output(argv, text=True, timeout=attempt_timeout)
        except subprocess.CalledProcessError:
            if attempt == retries:
                raise
            if deadline is not None:
                sleep(max(0.0, min(1.0, deadline - time.monotonic())))
            else:
                sleep(1.0)


def _cmd(argv, deadline=None):
    """Call the command adapter without a new keyword when there is no budget to enforce."""
    return command(argv, deadline=deadline) if deadline is not None else command(argv)


def properties(unit, deadline=None):
    text = _cmd(['systemctl', '--user', 'show', unit, '-p', PROPERTIES], deadline=deadline)
    result = dict(line.split('=', 1) for line in text.splitlines() if '=' in line)
    if result.get('Id') != unit: raise ValueError('unit identity missing: ' + unit)
    return result


RELEASE_SCOPED_ARGV = ("release", "review")
"""Command words of a release-scoped unit: one release's record is its data."""


def pin_independent(row):
    """True for a unit scoped to a single release, which the pin fence must not judge.

    ``mishe release review`` and its delayed retries read one release's record and
    tree as data while running the code of the ``runtime/current/src`` symlink
    (``enqueue_review``, ``schedule_review_retry``). The verdict is evidence after
    the pin has moved, never a functional consumer whose bytes the probe must
    match: a queued retry is armed for up to about forty hours, and counting it as
    a consumer with a "wrong pin" failed the functional probe of every promotion
    while one was armed (2026-11-17, a3b07b2a rolled back).
    """
    argv = row.get("ExecStart", "").split()
    return all(word in argv for word in RELEASE_SCOPED_ARGV)


def inventory(home, previous=None, deadline=None):
    from mishe_tauftauf import release_promotion as rp
    previous = previous or {}
    from mishe_tauftauf.plant_lock import prefix_for
    prefix = prefix_for(Path(home)) or 'mishe'
    owned = {str(p) for p in rp.config_paths(home) if p.suffix == '.service'}
    rows = json.loads(_cmd(['systemctl', '--user', 'list-units', f'{prefix}-*.service', '--all', '--output=json', '--no-pager'], deadline=deadline))
    timers = json.loads(_cmd(['systemctl', '--user', 'list-units', f'{prefix}-*.timer', '--state=active', '--output=json', '--no-pager'], deadline=deadline))
    pending = set()
    for timer in timers:
        pending.update(_cmd(['systemctl', '--user', 'show', timer['unit'], '-p', 'Triggers', '--value'], deadline=deadline).split())
    names = {row['unit'] for row in rows} | pending | set(previous)
    result = {}
    for name in sorted(names):
        row = properties(name, deadline=deadline) if deadline is not None else properties(name)
        if pin_independent(row): continue
        # A sibling promoter running another plant's stable pin (its MISHE_REPO) serves this home
        # as data; it is not a consumer of this site's pin and must not fail this promotion.
        from mishe_tauftauf import release_boundary
        if release_boundary.cross_pin_environment(row.get('Environment', ''), home): continue
        exec_start = row.get('ExecStart', '')
        explicit_site = '--home ' + str(home) + ' ' in exec_start
        if row.get('FragmentPath') not in owned and not explicit_site and name not in previous: continue
        pending_timer = name in pending
        # Any relevant *module* consumer, queued or active, is expected to carry the pin:
        # `-m mishe_tauftauf` resolves its code through PYTHONPATH. Blank Environment evidence
        # must fail closed in verify_future (`not pins`) instead of silently dropping a
        # wrong/unknown pin (field-review inventory-blank and active-blank repros, 2026-11-19).
        # Direct-script services (e.g. human-inbound-relay, run via `python3 -I <script>`) are
        # legitimately unpinned and stay skipped; so are non-relevant rows.
        module_consumer = '-m mishe_tauftauf' in exec_start
        if ('PYTHONPATH=' not in row.get('Environment', '') and name not in previous
                and not module_consumer): continue
        row['pending_timer'] = pending_timer
        result[name] = row
    return result


CGROUP_ROOT = Path('/sys/fs/cgroup')


def cgroup_pids(group, root=CGROUP_ROOT):
    if not group: return []
    path = Path(root) / group.lstrip('/')
    if not path.resolve().is_relative_to(Path(root).resolve()): raise ValueError('cgroup path escapes')
    if not path.exists(): return []  # kernel removes a cgroup only once it has no processes
    files = list(path.rglob('cgroup.procs'))
    if not files:
        # A oneshot consumer can exit between the check above and this scan, and the kernel then
        # deletes the whole group in one step. Re-read it: a group that is gone holds no process to
        # drain, while one that is still there with no cgroup.procs (every live group has one) is a
        # real enumeration failure. This race rolled back a good release on 2026-11-17 20:34Z.
        if not path.exists(): return []
        raise ValueError('cgroup enumeration missing: ' + group)
    pids = []
    for file in files:
        try: pids.extend(int(v) for v in file.read_text().split())
        except FileNotFoundError: pass  # a removed child group has no remaining processes
    return sorted(set(pids))


def record_transition(home, directory, label, before):
    record = dict(label=label, cutoff_us=time.monotonic_ns() // 1000, before=before,
                  at=time.time(), after=inventory(home, before))
    path = directory / ('consumer-transition-' + label + '-' + str(time.time_ns()) + '.json')
    path.write_text(json.dumps(record, sort_keys=True))
    (directory / ('consumer-transition-' + label + '-latest.json')).write_text(json.dumps(dict(path=str(path))))
    return record


def pending_old(record, rows):
    pending = []
    for name, row in rows.items():
        group = row.get('ControlGroup') or record['before'].get(name, {}).get('ControlGroup', '')
        if row.get('ActiveState') in ('activating', 'active', 'deactivating', 'reloading') and (not group or not (Path('/sys/fs/cgroup') / group.lstrip('/')).exists()):
            raise ValueError('active cgroup evidence UNKNOWN: ' + name)
        pids = cgroup_pids(group)
        if not pids and row.get('ActiveState') not in ('activating', 'active', 'deactivating', 'reloading'): continue
        # A non-atomic systemctl read during a queued start can return blank properties: that is UNKNOWN (retried), not unbounded.
        if row.get('ActiveState') in ('activating', 'reloading') and not (row.get('Type') and row.get('KillMode')):
            raise ValueError('active unit properties UNKNOWN: ' + name)
        if row.get('Type') != 'oneshot' or row.get('KillMode') != 'control-group':
            raise ValueError('unbounded pinned consumer: ' + name)
        stamp = row.get('ExecMainStartTimestampMonotonic', '')
        if not stamp.isdecimal() or int(stamp) <= 0 or not row.get('InvocationID'):
            raise ValueError('invocation evidence UNKNOWN: ' + name)
        if int(stamp) <= record['cutoff_us']:
            pending.append(dict(unit=name, invocation=row['InvocationID'], start_us=int(stamp), pids=pids))
    return pending


def drain(home, directory, label, timeout=DRAIN_TIMEOUT_S, sleep=time.sleep):
    pointer = json.loads((directory / ('consumer-transition-' + label + '-latest.json')).read_text())
    evidence = Path(pointer['path']).resolve()
    if not evidence.is_relative_to(directory.resolve()): raise ValueError('transition evidence escapes owned directory')
    record = json.loads(evidence.read_text())
    if (record.get('label') != label or type(record.get('cutoff_us')) is not int
            or not 0 < record['cutoff_us'] <= time.monotonic_ns() // 1000
            or not isinstance(record.get('before'), dict) or not isinstance(record.get('after'), dict)):
        raise ValueError('transition observation UNKNOWN')
    until = time.monotonic() + timeout
    self_id = os.environ.get('INVOCATION_ID', '')
    samples = []
    try:
        while True:
            rows = inventory(home, {**record['before'], **record['after']})
            try:
                pending = pending_old(record, rows)
            except ValueError as exc:
                # Transient mid-start evidence: retry until the same deadline, then fail closed with the last error.
                if is_transient(exc) and time.monotonic() < until:
                    samples.append(dict(at=time.time(), transient=str(exc), invocations=rows))
                    sleep(RETRY_INTERVAL_S)
                    continue
                # Fail closed, but keep the rows that failed: the drain file is written in `finally`.
                samples.append(dict(at=time.time(), error=str(exc), invocations=rows))
                raise
            samples.append(dict(at=time.time(), pending=pending, invocations=rows))
            # The caller drains from inside its own invocation; that invocation cannot exit until drain returns.
            pending = [p for p in pending if not (self_id and p['invocation'] == self_id)]
            if not pending: return record
            if time.monotonic() >= until: raise ValueError('old invocations remain: ' + repr(pending))
            sleep(RETRY_INTERVAL_S)
    finally:
        (directory / ('consumer-drain-' + label + '-' + str(time.time_ns()) + '.json')).write_text(json.dumps(dict(transition=pointer, samples=samples), sort_keys=True))


class ActiveWrongPin(ValueError):
    """An active, unqueued consumer has not yet finished on its earlier pin."""


def verify_future(home, expected, previous, deadline=None):
    from mishe_tauftauf.work_boundary import pythonpath_entries
    rows = inventory(home, previous, deadline=deadline) if deadline is not None else inventory(home, previous)
    checked = []
    wrong_active = None
    for name, row in rows.items():
        if not row.get('pending_timer') and row.get('ActiveState') not in ('activating', 'active', 'deactivating', 'reloading'): continue
        pins = pythonpath_entries(row.get('Environment', ''))
        if not pins or any(Path(pin).resolve() != Path(expected).resolve() for pin in pins):
            error = 'active or queued consumer has wrong pin: ' + name
            # A queued wrong-pin timer can fire between polls while an active row masks it;
            # reject it immediately, before deferring any active mismatch for a retry.
            if row.get('pending_timer'):
                raise ValueError(error)
            if wrong_active is None:
                wrong_active = error
            continue
        checked.append(dict(unit=name, invocation=row.get('InvocationID'), pending_timer=row.get('pending_timer'), pins=pins))
    if wrong_active is not None:
        raise ActiveWrongPin(wrong_active)
    return checked

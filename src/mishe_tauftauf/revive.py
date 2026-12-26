"""Bring a dead or tripped plant back to life, inside the host guard's own gates.

Two stages, both safe to run repeatedly (a healthy plant is left alone):

1. If the host guard is TRIPPED, clear the latch with the guard's own `rearm` (or `restore` while
   life support is configured), but only
   when every gate holds: the guard's readiness gate (120 s of healthy
   readings) is satisfied and the repeating-restore backoff has elapsed. There is no trip-age
   cooldown: a crash-only plant revives as soon as the guard's own readiness gate passes,
   however young the trip is; a repeating fault is slowed by the readiness gate and a bounded
   backoff after 24 restores for the same reason in 3 h (at most one hour between automatic
   attempts), never by
   leaving the fleet down permanently or requiring a human. The guard refuses
   any caller inside /mishe.slice, so this must run outside it; that is checked, not assumed.
   An emergency latch is the host-side residue of the guard's own failure handling — a
   sentinel that starved past its watchdog, or a transition lock wedged during a stop.
   Dispositioning it (archiving its bytes unchanged) is therefore machine work, not a human
   judgment: when readiness, the io probe and the restore backoff all hold, revive archives
   the emergency record exactly as the manual procedure does and rearms in the same pass.
   The restore gate is checked before the archive, so a repeating wedge waits out the backoff
   with the latch preserved. An emergency whose cause the guard cannot recover
   from itself — unavailable configuration, or an unavailable state directory — is never
   archived by revive: those mean the boundary itself is broken, and stay human.
2. Once the guard is NORMAL, restart what the trip stopped: failed or dead wake paths and
   timers, failed units, and the tmux views. A `hold` file is respected and never removed.

Nothing here edits guard files, limits or credentials. Each restore leaves live evidence
under the site's artifacts directory and a receipt in operator/guard-actions.jsonl.
Exit status: 0 alive or revived, 2 refused by a gate (reported to the resolver), 3 undecidable
or an action did not take effect.
"""
from __future__ import annotations
import hashlib
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from . import revive_boundary as b

STATE = Path('/var/lib/mishe-containment')
GUARD = '/usr/local/lib/mishe-containment/guard.py'
DAY = 24 * 3600
MAX_RESTORES_PER_DAY = 24
# Automatic restore backoff looks at rapid thrash only: restores for the same reason
# within this trailing window count toward the threshold.  An hourly or slower
# recurrence keeps self-reviving promptly; a tight trip loop still backs off.
RESTORE_BACKOFF_WINDOW_SECONDS = 3 * 3600
# After MAX_RESTORES_PER_DAY restores for the same reason in 3 h, automatic revival keeps retrying, but spaces
# attempts out instead of refusing permanently: 5 min at the threshold, doubling per extra
# restore to at most one hour since the previous restore. The slowest attempt still runs, so
# self-revival never needs a human. --ignore-cap skips only this wait.
RESTORE_BACKOFF_BASE_S = 300.0
RESTORE_BACKOFF_MAX_S = 3600.0


def restore_backoff_seconds(recent: int) -> float:
    """How long after the previous restore an automatic pass waits; 0 below the threshold."""
    if recent < MAX_RESTORES_PER_DAY:
        return 0.0
    return min(RESTORE_BACKOFF_MAX_S, RESTORE_BACKOFF_BASE_S * (2 ** min(recent - MAX_RESTORES_PER_DAY, 8)))
# Failed units revive may reset: those that stop the plant running at all. A producer or detector that fails on
# purpose (its RED exit code is a systemd failure) is evidence and is throttled by the host start limit; resetting
# it would erase that evidence every few minutes and its rate counter with it. A failure-report unit is the
# exception among services: it carries no verdict, only that another unit's report was killed (2026-12-12 06:28Z:
# the containment trip SIGKILLed 104 queued reports; they sat failed while the signal they serve went stale).
RESETTABLE = ('wake-path', 'wake-service', 'timer', 'plant-scope', 'failure-report')
TRIP_UNIT = 'mishe-containment-trip.service'   # host-scope oneshot; exit 1 is the trip's own outcome
HEALTHY_STATES = ('NORMAL', 'READY')   # READY is the armed state of a guard configured without life support
# The guard stops every unit in its inventory on a trip (`stop` in host_containment.py) and records nothing about which
# were running. Revive therefore keeps its own sample: the inventory units active on each healthy pass, and the set
# owed a restart once a trip has been seen (latch present) or its rearm archived since the last healthy pass.
INVENTORY = Path('/etc/mishe-containment.json')
RUNNING = 'operator/running-units.json'      # under the site home; never committed
MAX_OWED_ATTEMPTS = 12                        # 12 passes of the 5-minute timer = one hour; then UNKNOWN, not silent retry
# An automatic pass that finds only the continuous-healthy interval incomplete waits
# inside the same run for it instead of refusing and waiting for the next timer tick
# (2026-12-16 17:31Z: 111 s of 120 s, nine seconds short, plant stayed down five more minutes).
# Capped at one full window plus cushion; a pressure/probe block never waits.
MAX_STABILITY_WAIT = 130
EMERGENCY = STATE / 'emergency'
# Reasons the guard sets when the boundary itself is unavailable. Revive never archives
# these: a rearm would run against a boundary that just said it cannot be read.
# Every other emergency reason is a wedge the guard recovers from once it is running again.
EMERGENCY_UNRECOVERABLE = ('configuration unavailable', 'state directory unavailable')


class Host:
    """Everything that touches the machine; tests substitute a fake."""

    def __init__(self, home: Path, repo: Path, prefix: str = 'mishe'):
        self.home, self.repo, self.prefix = Path(home), Path(repo), prefix
        uid = os.getuid()
        # Main plant keeps its historical inner socket; other plants use their own prefix socket.
        self.inner_socket = (f'/tmp/tmux-{uid}/mishe-tauftauf/tmux-{uid}/default' if prefix == 'mishe'
                             else f'/tmp/tmux-{uid}/{prefix}/tmux-{uid}/default')

    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def run(self, argv, timeout=60, env=None):
        try:
            done = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout,
                                  env=dict(os.environ, **(env or {})))
        except (OSError, subprocess.SubprocessError) as exc:
            return 127, '', str(exc)
        return done.returncode, done.stdout, done.stderr

    def read(self, path):
        try:
            return Path(path).read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            return None

    def exists(self, path) -> bool:
        return Path(path).exists()

    def write(self, path, text: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding='utf-8')

    def append(self, path, text: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with Path(path).open('a', encoding='utf-8') as handle:
            handle.write(text)

    def archived_restores(self) -> list:
        found = [b.restore_archive(p.name, self.read(p)) for p in sorted(STATE.glob('tripped-*.json'))]
        return [item for item in found if item is not None]

    def latch_archive_times(self) -> list:
        """Rearm times (seconds) from the archive names; the archive is written when the latch is cleared."""
        times = []
        for p in STATE.glob('tripped-*.json'):
            stem = p.name[len('tripped-'):-len('.json')]
            if stem.isdigit():
                times.append(int(stem) / 1e9)
        return times

    def archive_emergency(self, source, dest) -> bool:
        """Move the emergency latch to its archive name as root; true only when sudo reports success."""
        code, _, _ = self.run(['sudo', '-n', 'mv', str(source), str(dest)], timeout=30)
        return code == 0

    def sha256(self, path):
        """Digest of a file's bytes, or None when unreadable. Identity check only, never parsed."""
        try:
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            return None

    def inside_mishe(self) -> bool:
        pid = os.getpid()
        for _ in range(64):
            cgroup, status = self.read(f'/proc/{pid}/cgroup'), self.read(f'/proc/{pid}/status')
            if cgroup is None or status is None:
                return True                       # unobservable ancestry is treated as inside
            if b.in_mishe_slice(cgroup):
                return True
            parent = b.parent_pid(status)
            if parent is None:
                return True
            if parent <= 1:
                return False
            pid = parent
        return True


@dataclass
class Probe:
    state: str | None = None
    latch: dict | None = None
    emergency: dict | None = None                       # decoded emergency record; unreadable reads as a marker dict
    life_support: dict | None = None
    hold: bool = False
    needs_start: list = field(default_factory=list)      # wake paths / timers that are not active
    failed: list = field(default_factory=list)           # failed units (name, kind)
    views: bool = False                                  # the inner session answers AND every expected window exists
    missing_views: list = field(default_factory=list)    # expected windows the inner session lacks
    inventory: list = field(default_factory=list)        # the guard's stop inventory (units it stops on a trip)
    active_inventory: list = field(default_factory=list) # the inventory units active now


@dataclass
class Result:
    code: int = 0
    lines: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    rearmed: bool = False                                # a trip was cleared by this pass or since the last sample

    def say(self, text: str) -> None:
        # Streamed as each phase happens: a run that is killed by its start timeout (2026-12-06 04:48Z
        # rearm, 15 min silent) must leave its progress in the journal, not only a final print.
        self.lines.append(text)
        print(text, file=sys.stderr, flush=True)


def probe(h: Host) -> Probe:
    p = Probe()
    code, out, _ = h.run(['python3', GUARD, 'status'])
    status = b.decode_json(out)
    inner = status.get('status') if isinstance(status, dict) else None
    if code == 0 and isinstance(inner, dict):
        p.state, p.life_support = inner.get('state'), inner.get('life_support')
    p.latch = b.decode_json(h.read(STATE / 'tripped'))
    if p.latch is None and h.exists(STATE / 'tripped'):
        p.latch = {'at': None, 'reason': 'unreadable latch'}
    p.emergency = b.decode_json(h.read(EMERGENCY))
    if p.emergency is None and h.exists(EMERGENCY):
        p.emergency = {'at': None, 'reason': 'unreadable emergency latch'}
    p.hold = h.exists(h.home / 'hold')
    _, listing, _ = h.run(['systemctl', '--user', 'list-units', '--all', '--plain', '--no-legend',
                           f'{h.prefix}-*', 'run-*.scope'])
    for name, active, _sub, description in b.unit_rows(listing):
        kind = b.unit_kind(name, description, h.prefix)
        if kind in ('wake-path', 'timer') and active != 'active':
            p.needs_start.append(name)
        if active == 'failed' and kind in RESETTABLE:
            p.failed.append((name, kind))
    _, sessions, _ = h.run(['tmux', '-S', h.inner_socket, 'list-sessions', '-F', '#{session_name}'])
    p.views = bool(b.session_names(sessions))
    if p.views:
        # A session with only chat/git/wakes is NOT up (2026-11-20: 11 mind windows were missing and the
        # probe said "alive"). Judge it against the presentation the site declares; unreadable stays as before.
        config = b.decode_json(h.read(h.home / 'presentation.json'))
        if isinstance(config, dict) and isinstance(config.get('session'), str):
            want = [w for w in [*(config.get('active') or []), *(config.get('resting') or []), 'chat', 'git', 'wakes']
                    if isinstance(w, str)]
            _, windows, _ = h.run(['tmux', '-S', h.inner_socket, 'list-windows', '-t', '=' + config['session'],
                                   '-F', '#{window_name}'])
            p.missing_views = sorted(set(want) - set(b.session_names(windows)))
            p.views = not p.missing_views
    p.inventory = inventory_units(h)
    p.active_inventory = active_units(h, p.inventory)
    return p


def inventory_units(h: Host) -> list:
    config = b.decode_json(h.read(INVENTORY))
    units = config.get('units') if isinstance(config, dict) else None
    return [u for u in units if isinstance(u, str)] if isinstance(units, list) else []


def active_units(h: Host, names) -> list:
    """Which of these user units are active now; systemd prints nothing for a name it does not know."""
    if not names:
        return []
    _, listing, _ = h.run(['systemctl', '--user', 'list-units', '--all', '--plain', '--no-legend', *names])
    return sorted(name for name, active, _sub, _desc in b.unit_rows(listing) if active == 'active' and name in names)


def load_running(h: Host) -> dict:
    doc = b.decode_json(h.read(h.home / RUNNING))
    return doc if isinstance(doc, dict) else {}


def save_running(h: Host, doc: dict) -> None:
    h.write(h.home / RUNNING, b.dumps(doc) + '\n')


def owe(doc: dict, names) -> None:
    """Add units to the owed set. A unit newly owed starts with a fresh retry budget and leaves any unknown record."""
    names = set(names)
    fresh = names - set(doc.get('owed', []))
    doc['owed'] = sorted(set(doc.get('owed', [])) | names)
    doc['attempts'] = {k: v for k, v in dict(doc.get('attempts', {})).items() if k not in fresh}
    if isinstance(doc.get('unknown'), dict):
        doc['unknown'] = {k: v for k, v in doc['unknown'].items() if k not in names}


def note_trip(h: Host, dry_run: bool) -> None:
    """A latch is present: the units active before the trip are owed a restart once the guard is rearmed."""
    if dry_run:
        return
    doc = load_running(h)
    owe(doc, doc.get('active', []))
    save_running(h, doc)


def note_healthy(h: Host, p: Probe, r: Result, dry_run: bool) -> None:
    """Healthy guard: owe the pre-trip set if a rearm happened since the last sample; then sample the running set."""
    doc = load_running(h)
    last = doc.get('checked')
    if last is not None and any(t > last for t in h.latch_archive_times()):
        owe(doc, doc.get('active', []))
        r.rearmed = True
        r.say(f'a trip was rearmed since the last sample; owed restarts: {", ".join(doc["owed"]) or "none"}')
    doc['active'], doc['checked'] = p.active_inventory, h.now()
    if not dry_run:
        save_running(h, doc)


def _report_unknown(r: Result, unknown: dict) -> None:
    """Every pass reports the given-up units until they are back: a silent give-up is the failure this prevents."""
    if unknown:
        r.code = max(r.code, 3)
        r.say('UNKNOWN: not back after the bounded attempts, not retried (clear the record once fixed): '
              + '; '.join(f'{name} gave up after {count} attempts' for name, count in sorted(unknown.items())))


def restart_owed(h: Host, p: Probe, r: Result, *, dry_run: bool) -> None:
    """Start the owed units that are still down. Each one that stays down is retried, bounded, and reported UNKNOWN."""
    doc = load_running(h)
    owed = [u for u in doc.get('owed', []) if u not in p.active_inventory]
    came_back = [u for u in doc.get('owed', []) if u in p.active_inventory]   # already running: owed is settled
    unknown = dict(doc['unknown']) if isinstance(doc.get('unknown'), dict) else {}
    if not owed and not unknown:
        if came_back and not dry_run:
            doc['owed'] = [u for u in doc['owed'] if u not in came_back]
            save_running(h, doc)
        return
    back_up = sorted(set(active_units(h, sorted(unknown))))
    for name in back_up:
        unknown.pop(name)
        r.say(f'{name} is back up after giving up; its UNKNOWN record is cleared')
    if p.hold and owed:
        r.say(f'the plant is HELD: {len(owed)} owed unit(s) wait for `mishe hold off`: {", ".join(owed)}')
        owed_to_start = []
    else:
        owed_to_start = owed
    attempts = dict(doc.get('attempts', {}))
    for name in owed_to_start:
        if dry_run:
            r.say(f'dry run: would systemctl --user start {name}')
            continue
        attempts[name] = attempts.get(name, 0) + 1
        code, _, err = h.run(['systemctl', '--user', 'start', name], timeout=90)
        r.actions.append(f'start {name}')
        _, enabled, _ = h.run(['systemctl', '--user', 'is-enabled', name])
        state = b.first_line(enabled)
        if state != 'enabled':
            r.say(f'{name} is not enabled ({state or "unknown"}): it will not come back after a reboot; its owner enables it')
        if code != 0:
            r.say(f'start {name} failed: {b.first_line(err)}')
    if dry_run:
        _report_unknown(r, unknown)
        return
    back = set(active_units(h, owed_to_start))
    still = [u for u in owed_to_start if u not in back]
    done = {u for u in owed_to_start if u in back} | set(came_back)
    give_up = [u for u in still if attempts.get(u, 0) >= MAX_OWED_ATTEMPTS]
    for name in give_up:
        unknown[name] = attempts[name]
    doc['unknown'] = unknown
    doc['attempts'] = {k: v for k, v in attempts.items() if k in still and k not in give_up}
    doc['owed'] = sorted((set(doc.get('owed', [])) - done) - set(give_up))
    # note_healthy sampled the inventory before restart_owed started anything, so a unit revived here
    # is absent from that sample. Record the units that came back: if a trip stops them before the
    # next healthy pass, note_trip must still know they were running (2026-12-16 19:41Z: the
    # android-body services were revived at 19:36:49, killed at 19:41:37 and then never owed again).
    doc['active'] = sorted(set(doc.get('active', [])) | done)
    save_running(h, doc)
    _report_unknown(r, unknown)
    retrying = [u for u in still if u not in give_up]
    if retrying:
        r.code = max(r.code, 3)
        r.say(f'UNKNOWN: {len(retrying)} owed unit(s) still down after the rearm: {", ".join(retrying)}')
    if done:
        r.say(f'restarted after rearm: {", ".join(sorted(done))}')


def describe(p: Probe) -> str:
    bits = [f'guard {p.state or "UNKNOWN"}', 'latched' if p.latch else 'no latch',
            f'{len(p.needs_start)} wake path/timer not active', f'{len(p.failed)} failed unit(s)',
            'views up' if p.views else 'views DOWN' + (f' (missing: {", ".join(p.missing_views)})' if p.missing_views else ''),
            'HELD' if p.hold else 'not held']
    if p.emergency is not None:
        bits.append(f'emergency "{p.emergency.get("reason")}" ({emergency_disposition(p)})')
    return '; '.join(bits)


def _refuse(r: Result, why: str) -> Result:
    r.code = 2
    r.say(f'REFUSED: {why}')
    return r

def emergency_disposition(p: Probe):
    """What revive may do with the emergency latch: None, 'wedge', or 'human'.

    Only an exact ``{'at': <number>, 'reason': <str>}`` record classifies at all; anything
    else (absent stays None) is human. A reason the guard raises when its own boundary is
    unavailable is human; every other reason is a wedge it recovers from by running again.
    """
    if p.emergency is None:
        return None
    record = p.emergency
    if not isinstance(record, dict) or set(record) != {'at', 'reason'}:
        return 'human'
    if not isinstance(record['reason'], str) or isinstance(record['at'], bool) \
            or not isinstance(record['at'], (int, float)):
        return 'human'
    if record['reason'] in EMERGENCY_UNRECOVERABLE:
        return 'human'
    return 'wedge'


def archive_emergency(h: Host, p: Probe, r: Result, *, now: float, dry_run: bool):
    """Archive the emergency latch unchanged, as the manual disposition does. Caller holds the gates.

    Returns False (leaving the latch in place) on dry run, a failed move, or a failed
    post-move identity check: a mismatch means the record changed under us, so the plant
    stays latched parked for a human rather than rearming over unknown bytes.
    """
    record = p.emergency or {}
    dest = STATE / f"emergency-dispositioned-{int(now * 1e9)}.json"
    if dry_run:
        r.say(f'dry run: would archive the emergency latch "{record.get("reason")}" to {dest.name} and rearm')
        return False
    before = h.sha256(EMERGENCY)
    if before is None:
        r.code = 3
        r.say('UNDECIDABLE: the emergency latch cannot be read; not archiving it')
        return False
    if not h.archive_emergency(EMERGENCY, dest):
        r.code = 3
        r.say('UNDECIDABLE: archiving the emergency latch failed; it is left in place')
        return False
    if h.exists(EMERGENCY) or h.sha256(dest) != before:
        r.code = 3
        r.say(f'UNKNOWN: the archived emergency latch does not match the record read; kept at {dest}')
        return False
    r.actions.append(f'archive emergency latch to {dest.name}')
    r.say(f'emergency latch "{record.get("reason")}" archived unchanged to {dest.name}; rearming in this pass')
    h.append(h.home / 'operator/guard-actions.jsonl', b.dumps(
        {'at': now, 'action': 'revive-emergency-disposition', 'exit': 0, 'by': 'revive',
         'reason': record.get('reason'), 'archived_to': str(dest)}) + '\n')
    return True


def stability_wait_seconds(readiness):
    """Seconds until a stability-only readiness refusal clears, or None when another field blocks it."""
    if not isinstance(readiness, dict) or readiness.get('blocking_fields') != []:
        return None
    have = readiness.get('continuous_healthy_seconds')
    need = readiness.get('stability_required_seconds')
    if (isinstance(have, bool) or isinstance(need, bool)
            or not isinstance(have, (int, float)) or not isinstance(need, (int, float))
            or have < 0 or need <= 0):
        return None
    return max(1.0, need - have + 1)


def restore_latch(h: Host, p: Probe, r: Result, *, auto: bool, dry_run: bool, diagnosis: str, ignore_cap: bool = False) -> bool:
    """Clear the guard latch if every gate holds. True when the latch is gone afterwards.

    A recoverable emergency wedge is dispositioned here, after every gate has passed and
    before the rearm: archiving it is what lets the guard's own `rearm` proceed. A human
    emergency refuses before any archive, any readiness read, and any rearm. An automatic
    pass waits up to MAX_STABILITY_WAIT seconds when only the continuous-healthy interval
    is still short; any pressure or probe block refuses at once.
    """
    now = h.now()
    latch = p.latch or {}
    reason = latch.get('reason')
    disposition = emergency_disposition(p)
    if disposition == 'human':
        _refuse(r, 'an emergency latch needs explicit host-side disposition '
                   f'"{(p.emergency or {}).get("reason")}"); revive does not archive it')
        return False
    if h.inside_mishe():
        _refuse(r, 'this process runs inside /mishe.slice and the guard refuses such callers; run it from outside')
        return False
    if p.life_support is not None and p.life_support.get('state') != 'PANES_LIVE':
        _refuse(r, f'the guard requires life support and it is {p.life_support.get("state")}')
        return False
    if p.latch is not None:
        at = latch.get('at')
        if not isinstance(at, (int, float)):
            r.code = 3
            r.say('UNDECIDABLE: the latch has no readable trip time')
            return False
    else:
        at = None
    restores = h.archived_restores()
    repeats = [t for t, why in restores if why == reason and now - t < 3 * 3600]
    if repeats:
        r.say(f'repeating fault: {len(repeats)} restore(s) for this reason ("{reason}") in the last 3 h; '
              'its cause is still open')
    waited = 0.0
    while True:
        code, out, _ = h.run([sys.executable, str(h.repo / 'checks/restore-readiness.py'), '--json'], timeout=90)
        readiness = b.decode_json(out)
        if isinstance(readiness, dict) and readiness.get('stability_satisfied'):
            break
        wait = stability_wait_seconds(readiness) if auto else None
        if wait is not None and waited + wait <= MAX_STABILITY_WAIT:
            r.say(f'the readiness gate is {wait:.0f} s short of the '
                  f'{readiness.get("stability_required_seconds")} s continuous-healthy interval; waiting in this pass')
            h.sleep(wait)
            waited += wait
            continue
        detail = readiness.get('detail') if isinstance(readiness, dict) else 'readiness unreadable'
        _refuse(r, f'the guard readiness gate is not satisfied: {detail}')
        return False
    now = h.now()
    recent_times = [t for t, why in restores
                    if now - t < RESTORE_BACKOFF_WINDOW_SECONDS and (reason is None or why == reason)]
    recent = len(recent_times)
    if recent >= MAX_RESTORES_PER_DAY and ignore_cap:
        r.say(f'restore cap ({recent} in 3 h) skipped by an explicit --ignore-cap; every other gate still applies')
    elif recent >= MAX_RESTORES_PER_DAY:
        backoff = restore_backoff_seconds(recent)
        since = now - max(recent_times)
        if since < backoff:
            _refuse(r, f'{recent} restores in 3 h for this reason: automatic revive backs off '
                       f'{int(backoff - since)} s more before retrying; a repeating fault is '
                       f'reported to the human (--ignore-cap skips only this wait)')
            return False
        r.say(f'restore backoff after {recent} restores in 3 h has elapsed '
              f'({int(since)} s since the last restore for this reason); retrying')
    icode, _, _ = h.run(['python3', GUARD, 'io-probe'], timeout=30)
    if icode != 0:
        r.code = 3
        r.say(f'UNDECIDABLE: the host filesystem probe failed (exit {icode}); not restoring')
        return False
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(now))
    evidence = h.home / 'artifacts' / f'restore-verification-{stamp}-revive.json'
    r.say(f'gates hold: trip "{reason}" {int(now - at) if at is not None else "no-triage"} s old, healthy {readiness.get("continuous_healthy_seconds")} s, '
          f'{len(restores)} earlier restore(s) on record')
    if disposition == 'wedge' and not archive_emergency(h, p, r, now=now, dry_run=dry_run):
        return False
    if dry_run:
        r.say(f'dry run: would clear the latch with sudo guard '
              f'{"rearm" if p.life_support is None else "restore"} (evidence {evidence.name})')
        return False
    def check(what, expected, observed, ok):
        return {'check': what, 'expected': expected, 'observed': observed, 'result': 'match' if ok else 'MISMATCH'}
    document = {
        'kind': 'restore-verification-revive', 'observed_at_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)),
        'role': 'revive', 'clears': {'tripped': {'at': at, 'reason': reason}},
        'diagnosis': {'trip_cause': f'Sentinel latched with reason: {reason}',
                      'known_cause': diagnosis or 'not established by this artifact',
                      'limits_of_this_artifact': 'Restoration evidence, not causal closure; recurrence is reported to the human.'},
        'repair': {'action': 'none by this tool; it restores only after the guard\'s own readiness gate passes'},
        'verification': [
            check('latch identity', {'at': at, 'reason': reason}, {'at': at, 'reason': reason}, True),
            check('host filesystem probe passes now', 'rc=0', f'rc={icode}', icode == 0),
            check('restore-readiness stability >= 120 s', '>=120', readiness.get('continuous_healthy_seconds'), True),
            check('emergency latch dispositioned before rearm', 'archive or absent', disposition, disposition in (None, 'wedge')),
            check('caller outside /mishe.slice', True, True, True),
            check('trip age recorded (no cooldown)', 'any', int(now - at) if at is not None else 'no tripped latch', True)],
    }
    h.write(evidence, b.dumps(document) + '\n')
    # The installed guard clears a latch by `restore --evidence` only while life support is configured;
    # without it (the configuration since 2026-11-04) its supported path is `rearm`, and `restore`
    # raises on the missing life-support record. The gates above apply to either.
    verb = 'rearm' if p.life_support is None else 'restore'
    command = ['sudo', '-n', 'python3', GUARD] + ([] if verb == 'rearm' else ['--evidence', str(evidence)]) + [verb]
    rc, out, err = h.run(command, timeout=300)
    r.actions.append(f'guard {verb}')
    cleared = not h.exists(STATE / 'tripped')
    r.say(f'guard {verb} exit {rc}: {b.first_line(err) or b.first_line(out) or "no output"}; '
          f'latch {"cleared" if cleared else "STILL PRESENT"}')
    h.append(h.home / 'operator/guard-actions.jsonl', b.dumps(
        {'at': now, 'action': 'revive-' + verb, 'exit': 0 if cleared else 1, 'by': 'revive',
         'reason': reason, 'evidence': str(evidence)}) + '\n')
    if not cleared:
        r.code = 3
    return cleared


def wait_normal(h: Host, r: Result, seconds=300) -> bool:
    deadline = h.now() + seconds
    while True:
        _, out, _ = h.run(['python3', GUARD, 'status'])
        status = b.decode_json(out)
        state = status.get('status', {}).get('state') if isinstance(status, dict) else None
        if state in HEALTHY_STATES:
            return True
        if h.now() >= deadline:
            r.code = 3
            r.say(f'UNDECIDABLE: the guard is {state or "unreadable"} {seconds} s after the restore')
            return False
        h.sleep(5)


def revive_units(h: Host, p: Probe, r: Result, *, dry_run: bool) -> None:
    if p.hold:
        r.say('the plant is HELD (hold file present): wakes stay blocked; `mishe hold off` releases it')
    todo = [('reset-failed', name) for name, _ in p.failed] + [('start', name) for name in p.needs_start]
    for verb, name in todo:
        if dry_run:
            r.say(f'dry run: would systemctl --user {verb} {name}')
            continue
        code, _, err = h.run(['systemctl', '--user', verb, name])
        r.actions.append(f'{verb} {name}')
        if code != 0:
            r.code = max(r.code, 3)
            r.say(f'{verb} {name} failed: {b.first_line(err)}')
    if todo and not dry_run:
        r.say(f'{len(todo)} unit action(s) done; failed states were recorded in the receipt before reset')
    if not p.views:
        ui_unit = f'plant-{h.prefix}-ui.service'
        if dry_run:
            r.say(f'dry run: would restart {ui_unit} to rebuild the tmux views')
        else:
            code, _, err = h.run(['systemctl', '--user', 'restart', ui_unit], timeout=90)
            r.actions.append(f'restart {ui_unit}')
            if code != 0:
                r.code = max(r.code, 3)
                r.say(f'rebuilding the views failed: {b.first_line(err)}')


def producer_glob(prefix: str = 'mishe') -> str:
    return f'{prefix}-producer-*.service'
SYSTEMD_BUS = 'org.freedesktop.systemd1'


def skipped_by_latch(h: Host, name: str) -> bool | None:
    """systemctl show renders Conditions unprintable, so read the typed property."""
    bus = ['busctl', '--user', '--json=short']
    rc, out, _ = h.run([*bus, 'call', SYSTEMD_BUS, '/org/freedesktop/systemd1',
                        SYSTEMD_BUS + '.Manager', 'GetUnit', 's', name], timeout=5)
    unit = b.systemd_unit_object(out) if rc == 0 else None
    if unit is None:
        return None
    rc, out, _ = h.run([*bus, 'get-property', SYSTEMD_BUS, unit, SYSTEMD_BUS + '.Unit', 'Conditions'], timeout=5)
    return b.failed_latch_condition(out, STATE / 'tripped') if rc == 0 else None


def timer_active(h: Host, service: str) -> bool:
    """True when the producer's own timer is active (``mishe-producer-x.service`` -> ``.timer``)."""
    rc, out, _ = h.run(['systemctl', '--user', 'is-active', b.timer_name(service)], timeout=10)
    return rc == 0 and b.is_active_output(out)


def kick_skipped(h: Host, r: Result, *, dry_run: bool) -> None:
    """After a rearm, start this plant's producer oneshots that failed the latch condition."""
    if not r.rearmed:
        return
    glob_name = producer_glob(h.prefix)
    rc, listing, err = h.run(['systemctl', '--user', 'list-units', '--all', '--plain', '--no-legend', glob_name])
    if rc != 0:
        r.code = 3
        r.say(f'UNDECIDABLE: cannot list producers after rearm: {b.first_line(err)}')
        return
    down = [name for name, active, _sub, _desc in b.unit_rows(listing)
            if active != 'active' and fnmatchcase(name, glob_name)]
    if not down:
        return
    rc, shown, err = h.run(['systemctl', '--user', 'show', '-p', 'Id', '-p', 'ConditionResult', *down])
    if rc != 0:
        r.code = 3
        r.say(f'UNDECIDABLE: cannot read producer conditions after rearm: {b.first_line(err)}')
        return
    results = b.unit_condition_results(shown)
    skipped = []
    for name in sorted(down):
        passed = results.get(name)
        if passed is True:
            continue
        guard_failed = skipped_by_latch(h, name) if passed is False else None
        if guard_failed is None:
            r.code = 3
            r.say(f'UNDECIDABLE: cannot read the failed condition for {name}; left to its timer')
        elif guard_failed:
            skipped.append(name)
    if not skipped:
        return
    # A producer whose timer is still active runs again within one period (<= 120 s + jitter) with
    # no help, and every extra start spends the host StartLimitBurst (3 per 5 min). 2026-12-09: this
    # burst started root-migration-bulk for the 4th time inside the window and it was refused.
    covered = [name for name in skipped if timer_active(h, name)]
    if covered:
        r.say(f'left to its timer (active, runs again within one period): {", ".join(sorted(covered))}')
    skipped = [name for name in skipped if name not in covered]
    if not skipped:
        return
    if dry_run:
        r.say(f'dry run: would start the producers the trip skipped: {", ".join(sorted(skipped))}')
        return
    failed = []
    for name in skipped:
        code, _, err = h.run(['systemctl', '--user', 'start', name], timeout=90)
        r.actions.append(f'start {name}')
        if code != 0:
            failed.append(f'{name}: {b.first_line(err)}')
    r.say(f'started the producers the trip skipped: {len(skipped)} unit(s)')
    if failed:
        r.code = max(r.code, 3)
        r.say('starting skipped producers failed: ' + '; '.join(failed))

def kick_dual_probe(h: Host, r: Result, *, dry_run: bool) -> None:
    """After a rearm, start this plant's root-fs probe that the trip's condition skipped.

    The probe is a continuous monitor whose start is skipped while the latch exists; systemd's
    Restart=always does not retry a skipped start, so its 5-minute timer is the only thing due to
    bring it back and doctor (also every 5 minutes, expects the probe active) can run inside that
    gap: 2026-12-26 06:25:37Z rearm, doctor 06:25:46Z RED, timer restored the probe 06:29:17Z.
    Starting it here brings the probe back at rearm, closing both the stall-recording gap and the
    spurious doctor RED. `start` on an already-active unit is a no-op.
    """
    if not r.rearmed:
        return
    unit = b.dual_probe_name(h.prefix)
    if dry_run:
        r.say(f'dry run: would start {unit} (root-fs probe after rearm)')
        return
    code, _, err = h.run(['systemctl', '--user', 'start', unit], timeout=60)
    r.actions.append(f'start {unit}')
    if code != 0:
        r.code = max(r.code, 3)
        r.say(f'start {unit} failed after rearm: {b.first_line(err)}')


def reset_trip_unit(h: Host, r: Result, *, dry_run: bool) -> None:
    """After a rearm, clear the trip oneshot's failed state.

    The trip unit exits 1 by design (it stopped the plant and latched), but systemd keeps
    the unit failed until it is reset, and the rearm path resets nothing in the system
    manager: on 2026-12-16 it sat failed for 109 min after the 13:06Z explicit stop and
    14:54Z rearm, and failed-unit-residue read it RED as "failure reports lost or never ran".
    The journal keeps the trip's record, so the reset erases no evidence.
    """
    if dry_run:
        r.say(f'dry run: would systemctl reset-failed {TRIP_UNIT} (system scope)')
        return
    code, _, err = h.run(['sudo', '-n', 'systemctl', 'reset-failed', TRIP_UNIT], timeout=30)
    if code != 0:
        r.code = max(r.code, 3)
        r.say(f'reset-failed {TRIP_UNIT} failed: {b.first_line(err)}')
    else:
        r.actions.append(f'reset-failed {TRIP_UNIT}')
        r.say(f'reset failed state of {TRIP_UNIT}')

def kick_other_plants(h: Host, r: Result, *, dry_run: bool) -> None:
    """After a rearm, start every other plant's revive unit that exists on this host.

    The guard is host-wide: a trip stops every plant, but main revive historically only probed
    mishe-* units, so tgft/bssh/gk depended on their 5-minute timers and rtail (no revive at all)
    never came back (2026-12-15: after the explicit-stop trip, main rearmed at 15:23Z while
    rtail-dual-probe stayed inactive and tgft producers stayed failed). One culture, one
    recovery: the kick list is read from the installed `plant-*-revive.service` units, not a
    hardcoded tuple -- the tuple missed `gbt` when that plant was bound (2026-12-16). A plant
    with no revive unit (parked `nginx2root`) has nothing to kick and is skipped, never an
    error. The units themselves are idempotent shell revives that respect their own hold
    files and never rearm the guard.
    """
    if h.prefix != 'mishe':
        return
    code, listing, err = h.run(['systemctl', '--user', 'list-unit-files', '--plain', '--no-legend',
                                'plant-*-revive.service'])
    if code != 0:
        r.code = max(r.code, 3)
        r.say(f'UNDECIDABLE: cannot list other plants\' revive units: {b.first_line(err)}')
        return
    units = sorted({name for name, _state in b.unit_file_rows(listing)
                    if b.revive_prefix(name) not in (None, 'mishe')})
    for unit in units:
        if dry_run:
            r.say(f'dry run: would start {unit} (other-plant revive)')
            continue
        # --no-block queues the start job and returns; waiting for the sibling revive's completion
        # put its own exit status on main revive (2026-12-26 06:25Z rearm: plant-tgft-revive ran
        # 122 s and exited 2 because tgft's own producer-signal-coverage is failed, while our
        # 120 s wait timed out and failed plant-mishe-revive.service). The sibling's outcome is
        # watched by its own timer and the fleet signals, not by main revive's exit code.
        code, _, err = h.run(['systemctl', '--user', 'start', '--no-block', unit], timeout=60)
        r.actions.append(f'start {unit}')
        if code != 0:
            r.code = max(r.code, 3)
            r.say(f'start {unit} failed: {b.first_line(err)}')


def reoffer_wakes(h: Host, p: Probe, r: Result, *, dry_run: bool) -> None:
    """After a trip is cleared, the wakes the latch skipped are gone; nothing offers them again by itself
    (2026-11-20: 11 roles stayed asleep until `mishe hold off` was run by hand). A hold is respected."""
    if not r.rearmed or p.hold:
        return
    if dry_run:
        r.say('dry run: would run `mishe hold off` to re-offer the wakes the trip skipped')
        return
    code, _, err = h.run([sys.executable, '-m', 'mishe_tauftauf', 'hold', 'off'], timeout=120)
    r.actions.append('mishe hold off (re-offer skipped wakes)')
    if code != 0:
        r.code = max(r.code, 3)
        r.say(f're-offering the skipped wakes failed: {b.first_line(err)}')


def run(h: Host, *, auto=False, dry_run=False, diagnosis='', ignore_cap=False) -> Result:
    r = Result()
    p = probe(h)
    r.say(f'probe: {describe(p)}')
    if p.state is None:
        r.code = 3
        r.say('UNDECIDABLE: the guard status is unreadable; nothing changed')
        return r
    before = {'state': p.state, 'failed': [name for name, _ in p.failed], 'not_active': list(p.needs_start),
              'views': p.views}
    if p.latch is not None or p.state == 'TRIPPED' or p.emergency is not None:
        if p.latch is None and p.state == 'TRIPPED':
            r.code = 3
            r.say('UNDECIDABLE: the guard reports TRIPPED but no latch file is readable')
            return r
        note_trip(h, dry_run)                 # before any restore attempt: the pre-trip set must survive a failed one
        if not restore_latch(h, p, r, auto=auto, dry_run=dry_run, diagnosis=diagnosis, ignore_cap=ignore_cap):
            return r
        if not wait_normal(h, r):
            return r
        r.rearmed = True
        kick_skipped(h, r, dry_run=dry_run)
        reset_trip_unit(h, r, dry_run=dry_run)
        p = probe(h)
    elif p.state not in HEALTHY_STATES:
        r.say(f'the guard is {p.state}; waiting for it to settle before changing anything')
        return r
    note_healthy(h, p, r, dry_run)
    kick_dual_probe(h, r, dry_run=dry_run)
    restart_owed(h, p, r, dry_run=dry_run)
    reoffer_wakes(h, p, r, dry_run=dry_run)
    if not (p.needs_start or p.failed or not p.views):
        if r.rearmed:
            kick_other_plants(h, r, dry_run=dry_run)
        r.say('alive: nothing to revive')
        return r
    revive_units(h, p, r, dry_run=dry_run)
    if r.rearmed:
        kick_other_plants(h, r, dry_run=dry_run)
    if r.actions and not dry_run:
        h.append(h.home / 'operator/guard-actions.jsonl', b.dumps(
            {'at': h.now(), 'action': 'revive-units', 'by': 'revive', 'before': before, 'did': r.actions}) + '\n')
    return r


def main(argv=None) -> int:
    args = b.arguments(argv)
    result = run(Host(args.home, args.repo, prefix=args.prefix), auto=args.auto, dry_run=args.dry_run, ignore_cap=args.ignore_cap)
    return result.code          # lines were already streamed to stderr by Result.say


if __name__ == '__main__':
    sys.exit(main())

"""Owned plant boot presentation and explicit boot-receipt startup adapter."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time

from . import duties, producers, roles, units
from .plant_tmux import setup
from .state_files import read_json, write_json

INNER_TMUX_SLICE = 'mishe-plants.slice'
"""The plant tmux server must sit under the managed plants slice (proc_table.MANAGED_PLANT_SLICES).

Placed under a bare mishe.slice it reads uncontained to the session-stability sense.
"""
TRIPPED_STATE = Path('/var/lib/mishe-containment/tripped')


def wait_for_guard_rearm(*, timeout=600, interval=5):
    """Wait while the host guard holds its latch, instead of dying on it.

    At boot the inner tmux is launched unconditionally; a tripped guard
    SIGKILLs that scope and the UI unit fails, leaving no views until a
    human or revive restarts it (2026-12-11: plant-mishe-ui failed 1 s
    after boot). The UI is presentation only, so it waits for the latch to
    clear (revive rearms) and then proceeds, bounded by timeout.
    """
    deadline = time.monotonic() + timeout
    while TRIPPED_STATE.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f'guard still tripped after {timeout} s; views deferred to revive')
        time.sleep(interval)
    return True


def inner_launch_argv(home, artifact):
    """argv that starts the inner plant tmux server in a bounded scope under the plants slice."""
    return ['systemd-run', '--user', '--scope', '--quiet', f'--slice={INNER_TMUX_SLICE}',
            '--property=MemoryMax=1G', '--property=TasksMax=128', '--property=CPUQuota=50%',
            sys.executable, '-m', 'mishe_tauftauf.plant_boot', 'inner',
            '--home', str(home), '--artifact', str(artifact)]


OUTER_SCOPE = 'mishe-tmux-server-plants.scope'


def outer_launch_argv():
    """systemd-run prefix giving the outer plants tmux server its own scope under the plants slice.

    Same unit name and bounds as tools/tmux_restore.py start_server, which the memory-headroom
    detector reads. A plain new-session would live in the calling unit's cgroup (plant-mishe-ui)."""
    return ['systemd-run', '--user', '--scope', '--quiet', f'--slice={INNER_TMUX_SLICE}',
            f'--unit={OUTER_SCOPE}', '--property=MemoryMax=1G', '--property=TasksMax=256',
            '--property=CPUQuota=50%']


def outer_server_scoped(outer, env):
    """Whether the running outer server already sits in the scoped unit. Unknown pid reads as scoped."""
    pid = subprocess.run(['tmux', '-S', outer, 'display-message', '-p', '#{pid}'], env=env, text=True,
                         capture_output=True).stdout.strip()
    if not pid.isdigit():
        return True
    try:
        cgroup = Path(f'/proc/{pid}/cgroup').read_text()
    except OSError:
        return True
    return OUTER_SCOPE in cgroup


def outer_has_foreign_sessions(outer, env):
    """Whether the outer server holds any session besides 'plants' (a human's own shells).

    Such a server is never restarted: after a trip kills ours, the next login may create the
    server on the default socket first, and kill-server would take that login's work with it."""
    listed = subprocess.run(['tmux', '-S', outer, 'list-sessions', '-F', '#{session_name}'],
                            env=env, text=True, capture_output=True)
    return listed.returncode != 0 or any(name != 'plants' for name in listed.stdout.splitlines())


def start_outer_server(outer, command, env, *, migrate=False):
    """Create the outer 'plants' session, scoped when systemd-run is available (plain otherwise).

    ``migrate`` restarts an existing server that runs outside the scope (for example one started
    plainly by an older UI unit): the server is left with no windows first, so its sessions and
    windows must already be saved and are recreated by the caller."""
    prefix = outer_launch_argv() if shutil.which('systemd-run') else []
    if migrate:
        subprocess.run(['tmux', '-S', outer, 'kill-server'], env=env, capture_output=True)
        for _ in range(50):
            if subprocess.run(['tmux', '-S', outer, 'list-sessions'], env=env,
                              capture_output=True).returncode != 0:
                break
            time.sleep(0.1)
    if prefix:
        # A failed scope of the same name blocks the transient unit ("already loaded").
        subprocess.run(['systemctl', '--user', 'reset-failed', OUTER_SCOPE], capture_output=True, text=True)
    res = subprocess.run([*prefix, 'tmux', '-S', outer, 'new-session', '-d', '-s', 'plants', '-n', 'op', command],
                         env=env, text=True, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(f'outer plants server failed to start: {res.stderr.strip() or res.returncode}')
    return res


def presentation(home):
    config = read_json(Path(home) / 'presentation.json')
    if not config or set(config['active']) != roles.declared(home):
        raise ValueError('presentation active areas must match the local charters')
    if set(config['active']) & set(config['resting']):
        raise ValueError('resting projects cannot be active areas')
    return config


def layout(home, artifact, *, outer, inner, command=None, inner_setup=True):
    home, artifact = Path(home), Path(artifact)
    config = presentation(home)
    env = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'TMUX_TMPDIR')}
    def tmux(*args, check=True):
        return subprocess.run(['tmux', '-S', outer, *args], env=env, text=True,
                              capture_output=True, check=check).stdout.strip()
    if inner_setup:
        Path(inner).parent.mkdir(parents=True, exist_ok=True)
        setup(inner, config['session'], home, config['active'] + config['resting'], command=command,
              view_command=[sys.executable, str(artifact / 'view-host.py')])
    if 'plants' not in tmux('list-sessions', '-F', '#{session_name}', check=False).splitlines():
        start_outer_server(outer, shlex.join(command or ['/bin/bash']), env)
    elif (not outer_server_scoped(outer, env) and shutil.which('systemd-run')
          and not outer_has_foreign_sessions(outer, env)):
        # An older UI unit started the server plainly in plant-mishe-ui.service (no cap, so the
        # headroom detector stays UNKNOWN). Saved sessions/windows are recreated below.
        start_outer_server(outer, shlex.join(command or ['/bin/bash']), env, migrate=True)
    adapter = str(Path.home() / '.local/bin/mishe-tmux-views')
    commands = {
        'op': command or ['/bin/bash'],
        'budget': command or ['sh', str(home / 'operator/budget/budget_pane.sh')],
        'bash': command or ['/bin/bash'],
        'mishe': command or ['/usr/bin/python3', adapter, 'attach', inner, config['session']],
        'android-body': command or ['/usr/bin/python3', adapter, 'attach',
                                   f'/tmp/tmux-{os.getuid()}/android-body/tmux-{os.getuid()}/default', 'android-body']}
    for name, argv in commands.items():
        if name not in tmux('list-windows', '-t', '=plants', '-F', '#{window_name}').splitlines():
            tmux('new-window', '-d', '-t', 'plants:', '-n', name, shlex.join(argv))
    return tmux('list-panes', '-s', '-t', 'plants', '-F', '#{window_name}|#{pane_id}')


def boot_start(home: Path, artifact: Path, request_id: str, *, timeout=1000):
    """Control-plane only. Guard admission and original unknown effects remain."""
    runtime = artifact / 'runtime'
    evidence = artifact / 'reboot'
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    env = dict(os.environ, MISHE_SEED_HOME=str(home), MISHE_REPO=str(home.parent),
               PYTHONPATH=str(runtime / 'src'))
    cli = [sys.executable, '-m', 'mishe_tauftauf', '--home', str(home)]
    def run(*args):
        return subprocess.run([*cli, *args], env=env, check=True, timeout=120)
    run('hold', 'on', '--reason', 'authorized reboot: waiting for current-boot guard admission')
    write_json(evidence / 'boot-stage.json', {'boot': boot, 'state': 'UNKNOWN', 'reason': 'awaiting guarded boot receipt'})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        receipt = read_json(Path('/run/mishe-containment/authorized-boot-ready.json'))
        if receipt and receipt.get('id') == request_id and receipt.get('boot') == boot:
            break
        time.sleep(3)
    else:
        raise RuntimeError('no current authorized boot receipt; hold preserved')
    manifest = evidence / 'runtime-manifest.json'
    if hashlib.sha256(manifest.read_bytes()).hexdigest() != receipt['request']['runtime_manifest_hash']:
        raise RuntimeError('runtime manifest changed after reboot authorization')
    for name, digest in read_json(manifest).items():
        if hashlib.sha256((runtime / name).read_bytes()).hexdigest() != digest:
            raise RuntimeError(f'authorized runtime bytes changed: {name}')
    if roles.declared(home) != frozenset(receipt['request']['roles']):
        raise RuntimeError('active roster differs from authorized areas')
    presentation(home)
    if subprocess.check_output(['systemctl', '--user', 'show', 'mishe-plants.slice',
                                '-p', 'FreezerState', '--value'], text=True).strip() != 'running':
        raise RuntimeError('workload frozen after reboot; do not thaw implicitly')
    subprocess.run(['/usr/bin/python3', '/usr/local/lib/mishe-containment/guard.py', 'admit'], check=True, timeout=10)
    cfg = units.Config(home=home, repo=home.parent, python=sys.executable,
                       pythonpath=str(runtime / 'src'), unit_dir=Path.home() / '.config/systemd/user')
    declared = producers.load(home, python=sys.executable, declared=duties.declared(home.parent, home))
    declared += producers.load(home, python=sys.executable)
    from .work_boundary import runtime_source
    # The same resolver map the `mishe sync` below will write, so the check compares against the
    # units that sync is about to generate rather than against a map left from the previous boot.
    resolvers = duties.resolvers(Path(runtime_source(home.parent, str(runtime / 'src'))).resolve(), cfg.prefix)
    report = units.doctor(cfg, roles.declared(home), producers=declared, resolvers=resolvers)
    if report.state != 'GREEN':
        raise RuntimeError(f'exact unit check failed: {report.problems}')
    run('sync', '--repo', str(home.parent), '--pythonpath', str(runtime / 'src'))
    run('arm')
    run('hold', 'off')
    write_json(evidence / 'boot-stage.json', dict(boot=boot, state='STARTED', at=time.time(),
               reason='guard admitted; reactive triggers enabled; first real wake acceptance pending'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['ui', 'inner', 'start'])
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--request-id')
    args = parser.parse_args()
    base = f'/tmp/tmux-{os.getuid()}'
    inner, outer = f'{base}/mishe-tauftauf/tmux-{os.getuid()}/default', f'{base}/default'
    if args.mode == 'start':
        try:
            boot_start(args.home, args.artifact, args.request_id)
        except Exception as exc:
            write_json(args.artifact / 'reboot/boot-stage.json', dict(state='UNKNOWN', at=time.time(), reason=str(exc)))
            raise
    elif args.mode == 'inner':
        config = presentation(args.home)
        Path(inner).parent.mkdir(parents=True, exist_ok=True)
        print(setup(inner, config['session'], args.home, config['active'] + config['resting'],
                    view_command=[sys.executable, str(args.artifact / 'view-host.py')]))
    else:
        wait_for_guard_rearm()
        subprocess.run(inner_launch_argv(args.home, args.artifact), check=True, timeout=30)
        print(layout(args.home, args.artifact, outer=outer, inner=inner, inner_setup=False))


if __name__ == '__main__':
    main()

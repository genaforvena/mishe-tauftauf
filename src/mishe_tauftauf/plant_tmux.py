"""Idempotent presentation on an explicitly supplied plant socket; no models.

Existing panes are never respawned. Conflicting layouts refuse mutation rather
than killing human activity. The caller chooses the owned socket and session.
"""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

from .core.dispatch_record import valid_role
from .roles import INTERACTIVE

# Format for `tmux list-windows -a` probes: session, window name, pane count.
WINDOW_FORMAT = "#{session_name}\t#{window_name}\t#{window_panes}"


def parse_list_windows(text: str) -> list[dict[str, object]] | None:
    """Parse ``tmux list-windows -a -F WINDOW_FORMAT`` output.

    Returns None when any line is malformed: a line that does not split into
    exactly three fields, or a non-integer pane count, is evidence of a broken
    probe, not a window to count.
    """
    windows: list[dict[str, object]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 3 or not fields[2].isdigit():
            return None
        windows.append({"session": fields[0], "window": fields[1], "panes": int(fields[2])})
    return windows


def parse_session_pids(text: str) -> dict[str, str] | None:
    """Parse ``#{session_name}\\t#{pid}`` lines into name -> pid; None when malformed."""
    sessions: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        name, sep, pid = line.rpartition("\t")
        if not sep or not name or not pid.isdigit():
            return None
        sessions[name] = pid
    return sessions


def parse_session_births(output: str) -> list[tuple[str, float]] | None:
    """Parse ``#{session_name}\\t#{session_created}`` lines; None when malformed."""
    births: list[tuple[str, float]] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 2 or not parts[0] or not parts[1].strip().isdigit():
            return None
        births.append((parts[0], float(parts[1])))
    return births


def parse_pane_dead_flags(text: str) -> dict[str, list[bool]]:
    """Decode ``#{window_name}\\t#{pane_index}\\t#{pane_dead}`` rows.

    Preserve tmux's row order and reject malformed field counts rather than
    treating an unreadable observation as an empty session.
    """
    windows: dict[str, list[bool]] = {}
    for line in text.splitlines():
        name, _index, dead = line.split("\t")
        windows.setdefault(name, []).append(dead == "1")
    return windows


def parse_pane_rows(text: str) -> dict[str, list[tuple[bool, int]]]:
    """Decode ``#{window_name}\\t#{pane_index}\\t#{pane_dead}\\t#{pane_pid}`` rows.

    Returns window name -> [(dead, pid)] in tmux's row order. Malformed field counts or
    non-numeric pids raise ValueError, like ``parse_pane_dead_flags``.
    """
    windows: dict[str, list[tuple[bool, int]]] = {}
    for line in text.splitlines():
        name, _index, dead, pid = line.split("\t")
        windows.setdefault(name, []).append((dead == "1", int(pid)))
    return windows


def restore_arguments(argv=None):
    """Decode the standalone registry restorer's command-line options."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--registry")
    return parser.parse_args(argv)


def view_argv(view_command=None, home=None):
    """Program prefix for a view pane, with PYTHONPATH and the site home pinned.

    The pane must not inherit PYTHONPATH from the tmux server environment, which can
    point at an old release (observed 2026-11-08: plant_view ran an April-era runtime/src).
    It must also not inherit a missing or foreign site home: feed resolution needs
    MISHE_SEED_HOME (or MISHE_TAPE_BIN) to find this plant's mishe-tape, and a pane
    started plainly (auto rtail rebuild, 2026-12-11) rendered UNKNOWN for lack of it.
    """
    program = list(view_command) if view_command else [sys.executable, '-m', 'mishe_tauftauf.plant_view']
    assignments = ['PYTHONPATH=' + str(Path(__file__).resolve().parents[1])]
    if home is not None:
        assignments.append('MISHE_SEED_HOME=' + str(Path(home).resolve()))
        assignments.append('MISHE_TAPE_BIN=' + str(Path(home).resolve() / 'bin' / 'mishe-tape'))
    return ['env', *assignments, *program]


def role_view_argv(role: str, home, view_command=None):
    """Base argv for one role's top pane; the interactive voice gets a one-second clock tick."""
    base = [*view_argv(view_command, home), '--home', str(Path(home).resolve()), '--role', role, '--follow']
    if role in INTERACTIVE:
        base += ['--interval', '1']
    return base


def setup(socket: str, session: str, home: Path, roles, *, command=None, view_command=None):
    if not roles or any(not valid_role(r) or r in ('chat', 'git', 'wakes') for r in roles) or len(set(roles)) != len(roles):
        raise ValueError('distinct valid view roles required')
    env = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'TMUX_TMPDIR')}
    def tmux(*args, check=True):
        return subprocess.run(['tmux', '-S', socket, *args], env=env, text=True,
                              capture_output=True, check=check).stdout.rstrip('\n')
    if tmux('has-session', '-t', '=' + session, check=False) == '':
        # has-session has no stdout even on success; inspect sessions explicitly.
        sessions = tmux('list-sessions', '-F', '#{session_name}', check=False).splitlines()
        if session not in sessions:
            tmux('new-session', '-d', '-s', session, '-n', roles[0], '/bin/cat')
            tmux('set-option', '-w', '-t', session + ':' + roles[0], '@mishe-view', 'bootstrap')
    tmux('set-option', '-t', session, 'prefix', 'C-a')
    tmux('set-option', '-t', session, 'history-limit', '3000')   # measured 4.8 KB per full line: 9 panes x 10000 = 432 MB OOMed the 512M scope
    for role in [*roles, 'chat', 'git', 'wakes']:
        target = session + ':' + role
        exists = role in tmux('list-windows', '-t', '=' + session, '-F', '#{window_name}').splitlines()
        marker = tmux('show-options', '-wqv', '-t', target, '@mishe-view', check=False) if exists else ''
        # chat/git/wakes are pure views of the canonical tapes. A hand-made one without our marker (an
        # operator restoring the session by hand after a boot trip, 2026-11-20) is adopted by respawning
        # its single pane; an unmarked window of any other name is still refused, never touched.
        adopt = (exists and marker == '' and role in ('chat', 'git', 'wakes')
                 and len(tmux('list-panes', '-t', target, '-F', '#{pane_id}').splitlines()) == 1)
        if exists and marker not in (role, 'bootstrap') and not adopt:
            raise ValueError(f'window {target} is not an owned view; reconcile it explicitly')
        base = command or role_view_argv(role, home, view_command)
        chat = ['tail', '-n', '100', '-F', '--', str(home.resolve() / 'chat.log')]
        tape = command or ['env', 'PYTHONPATH=' + str(Path(__file__).resolve().parents[1]),
                           'MISHE_SEED_HOME=' + str(home.resolve()),
                           'MISHE_TAPE_BIN=' + str(home.resolve() / 'bin' / 'mishe-tape'),
                           sys.executable, '-m', 'mishe_tauftauf.plant_tape',
                           '--home', str(home.resolve()), '--tape', role, '--follow']
        top = shlex.join(chat if role == 'chat' else tape if role in ('git', 'wakes') else base)
        if not exists:
            tmux('new-window', '-d', '-t', session + ':', '-n', role, top)
        elif marker == 'bootstrap' or adopt:
            tmux('respawn-pane', '-k', '-t', target, top)  # our newly created cat, or an unmarked tape view
        tmux('set-option', '-w', '-t', target, '@mishe-view', role)
        panes = tmux('list-panes', '-t', target, '-F', '#{pane_id}').splitlines()
        expected = 1 if role in ('chat', 'git', 'wakes') else 2
        if len(panes) == 1 and expected == 2:
            tmux('split-window', '-d', '-v', '-t', panes[0], shlex.join([*base, '--output', '--log'] if not command else base))
        elif len(panes) != expected:
            raise ValueError(f'{target}: unexpected pane count; preserve and reconcile')
        tmux('set-option', '-w', '-t', target, 'automatic-rename', 'off')
        if role in ('git', 'wakes'):
            tmux('set-option', '-w', '-t', target, 'remain-on-exit', 'on')
        if expected == 2:
            # The top pane is the human-readable view (wall, signals, mail); an even split left it
            # 11 rows and cut it to "[view excerpt]". Give the top pane the larger share.
            tmux('set-option', '-w', '-t', target, 'main-pane-height', '65%')
            tmux('select-layout', '-t', target, 'main-horizontal')
    return tmux('list-panes', '-s', '-t', session, '-F', '#{window_name}|#{pane_id}')

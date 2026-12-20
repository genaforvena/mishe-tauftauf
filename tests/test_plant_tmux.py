import os
import subprocess

import pytest

from mishe_tauftauf.plant_tmux import setup


def test_real_scratch_layout_is_idempotent_and_preserves_foreign_windows(tmp_path):
    socket = str(tmp_path / 'tmux.sock')
    env = {k: v for k, v in os.environ.items() if k != 'TMUX'}
    def tmux(*args):
        return subprocess.check_output(['tmux', '-S', socket, *args], env=env, text=True).strip()
    try:
        tmux('new-session', '-d', '-s', 'test', '-n', 'foreign')
        tmux('bind-key', '-T', 'prefix', 'C-a', 'display-message', 'foreign-binding')
        original_binding = tmux('list-keys', '-T', 'prefix', 'C-a')
        foreign = tmux('display-message', '-p', '-t', 'test:foreign', '#{pane_id}')
        setup(socket, 'test', tmp_path, ['genome', 'health'], command=['/bin/cat'])
        assert tmux('list-keys', '-T', 'prefix', 'C-a') == original_binding
        first = tmux('list-panes', '-a', '-F', '#{window_name}|#{pane_id}')
        setup(socket, 'test', tmp_path, ['genome', 'health'], command=['/bin/cat'])
        assert first == tmux('list-panes', '-a', '-F', '#{window_name}|#{pane_id}')
        assert tmux('display-message', '-p', '-t', 'test:foreign', '#{pane_id}') == foreign
        assert tmux('list-panes', '-t', 'test:genome', '-F', '#{pane_id}').count('\n') == 1
        assert '\n' not in tmux('list-panes', '-t', 'test:chat', '-F', '#{pane_id}')
        for name in ('git', 'wakes'):
            assert tmux('show-options', '-wqv', '-t', 'test:' + name, '@mishe-view') == name
            assert '\n' not in tmux('list-panes', '-t', 'test:' + name, '-F', '#{pane_id}')
        assert tmux('show-options', '-v', '-t', 'test', 'prefix') == 'C-a'
        tmux('resize-window', '-t', 'test:genome', '-x', '100', '-y', '40')
        assert tmux('display-message', '-p', '-t', 'test:genome', '#{window_width}') == '100'
    finally:
        subprocess.run(['tmux', '-S', socket, 'kill-server'], env=env, capture_output=True)


def test_view_pane_pins_pythonpath_instead_of_inheriting_server_environment(monkeypatch, tmp_path):
    from pathlib import Path
    from mishe_tauftauf import plant_tmux
    monkeypatch.setenv('PYTHONPATH', '/stale/release/src')
    checkout_src = str(Path(plant_tmux.__file__).resolve().parents[1])
    default = plant_tmux.view_argv()
    assert default[:2] == ['env', 'PYTHONPATH=' + checkout_src]
    assert default[-2:] == ['-m', 'mishe_tauftauf.plant_view']
    assert '/stale/release/src' not in ' '.join(default)
    assert plant_tmux.view_argv(['/usr/bin/python3', 'view-host.py'])[-2:] == ['/usr/bin/python3', 'view-host.py']
    assert plant_tmux.view_argv(['/usr/bin/python3', 'view-host.py'])[:2] == ['env', 'PYTHONPATH=' + checkout_src]


def test_role_window_panes_run_plant_view_directly_with_the_log_bottom(tmp_path):
    socket = str(tmp_path / 'tmux.sock')
    env = {k: v for k, v in os.environ.items() if k != 'TMUX'}
    def tmux(*args):
        return subprocess.check_output(['tmux', '-S', socket, *args], env=env, text=True).strip()
    try:
        setup(socket, 'test', tmp_path, ['speaker'])
        starts = [row.split('|', 1) for row in tmux('list-panes', '-t', 'test:speaker', '-F', '#{pane_index}|#{pane_start_command}').splitlines()]
        assert [index for index, _ in starts] == ['0', '1']
        top, bottom = starts[0][1], starts[1][1]
        assert 'mishe_tauftauf.plant_view' in top and '--follow' in top and '--interval 1' in top
        assert 'mishe_tauftauf.plant_view' in bottom and '--output' in bottom and '--log' in bottom
        assert '--interval 1' in bottom and 'view-host' not in top + bottom
    finally:
        subprocess.run(['tmux', '-S', socket, 'kill-server'], env=env, capture_output=True)


def test_interactive_role_view_ticks_every_second_and_others_keep_the_default(tmp_path):
    from mishe_tauftauf.plant_tmux import role_view_argv
    speaker = role_view_argv('speaker', tmp_path)
    genome = role_view_argv('genome', tmp_path)
    assert speaker[-2:] == ['--interval', '1']
    assert '--interval' not in genome
    assert speaker[speaker.index('-m') + 1] == 'mishe_tauftauf.plant_view'
    assert speaker[speaker.index('--role') + 1] == 'speaker' and '--follow' in speaker
    assert 'view-host' not in ' '.join(speaker + genome)

def test_view_pane_pins_site_home_and_tape_binary_when_a_home_is_given(tmp_path):
    from mishe_tauftauf import plant_tmux
    argv = plant_tmux.view_argv(home=tmp_path)
    home = str(tmp_path.resolve())
    assert f'MISHE_SEED_HOME={home}' in argv
    assert f'MISHE_TAPE_BIN={home}/bin/mishe-tape' in argv
    assert argv.index(f'MISHE_SEED_HOME={home}') < argv.index('-m')
    assert not any(a.startswith('MISHE_') for a in plant_tmux.view_argv())


def test_parse_session_pids_maps_names_and_rejects_malformed_lines():
    from mishe_tauftauf.plant_tmux import parse_session_pids
    assert parse_session_pids("genome\t101\n\nhealth\t202\n") == {"genome": "101", "health": "202"}
    assert parse_session_pids("") == {}
    assert parse_session_pids("no-tab-here\n") is None
    assert parse_session_pids("bad\tpid\n") is None


def test_parse_pane_dead_flags_preserves_windows_and_pane_order():
    from mishe_tauftauf.plant_tmux import parse_pane_dead_flags
    assert parse_pane_dead_flags(
        "health\t0\t0\nhealth\t1\t1\nbudget\t0\t0\n"
    ) == {"health": [False, True], "budget": [False]}
    assert parse_pane_dead_flags("") == {}


@pytest.mark.parametrize("text", ["health\t0\n", "health\t0\t1\textra\n", "\n"])
def test_parse_pane_dead_flags_rejects_malformed_observations(text):
    from mishe_tauftauf.plant_tmux import parse_pane_dead_flags
    with pytest.raises(ValueError):
        parse_pane_dead_flags(text)


def test_unmarked_hand_made_tape_views_are_adopted_but_unmarked_role_windows_are_refused(tmp_path):
    socket = str(tmp_path / 'tmux.sock')
    env = {k: v for k, v in os.environ.items() if k != 'TMUX'}
    def tmux(*args):
        return subprocess.check_output(['tmux', '-S', socket, *args], env=env, text=True).strip()
    try:
        tmux('new-session', '-d', '-s', 'test', '-n', 'chat', '/bin/cat')       # hand-made, no @mishe-view marker
        tmux('new-window', '-d', '-t', 'test:', '-n', 'git', '/bin/cat')
        setup(socket, 'test', tmp_path, ['genome'], command=['/bin/cat'])
        for name in ('chat', 'git', 'wakes', 'genome'):
            assert tmux('show-options', '-wqv', '-t', 'test:' + name, '@mishe-view') == name
        tmux('new-window', '-d', '-t', 'test:', '-n', 'health', '/bin/cat')     # unmarked ROLE window: never adopted
        with pytest.raises(ValueError, match='not an owned view'):
            setup(socket, 'test', tmp_path, ['genome', 'health'], command=['/bin/cat'])
    finally:
        subprocess.run(['tmux', '-S', socket, 'kill-server'], env=env, capture_output=True)

import os
import subprocess

def test_presentation_refuses_a_charter_without_a_window_and_accepts_it_after(tmp_path):
    # 2026-12-10: charters/novice.md existed but presentation.json did not list it, so the
    # view rebuild failed with "presentation active areas must match the local charters".
    import json
    import pytest
    from mishe_tauftauf import plant_boot
    (tmp_path / 'charters').mkdir()
    for role in ('genome', 'novice'):
        (tmp_path / 'charters' / f'{role}.md').write_text('owned area')
    config = tmp_path / 'presentation.json'
    config.write_text(json.dumps({'active': ['genome'], 'resting': [], 'session': 'inner'}))
    with pytest.raises(ValueError, match='presentation active areas must match'):
        plant_boot.presentation(tmp_path)
    config.write_text(json.dumps({'active': ['genome', 'novice'], 'resting': [], 'session': 'inner'}))
    assert plant_boot.presentation(tmp_path)['active'] == ['genome', 'novice']

from mishe_tauftauf.plant_boot import layout, boot_start


def test_boot_reconstructs_views_without_models_and_preserves_existing_humans(tmp_path, monkeypatch):
    from mishe_tauftauf import plant_boot
    from mishe_tauftauf.state_files import write_json
    # This server is not in the real scope; migrating it here would collide with the live one.
    monkeypatch.setattr(plant_boot, 'outer_server_scoped', lambda *a: True)
    (tmp_path / 'charters').mkdir()
    (tmp_path / 'charters/genome.md').write_text('owned area')
    write_json(tmp_path / 'presentation.json', {'active': ['genome'], 'resting': [], 'session': 'inner'})
    outer, inner = str(tmp_path / 'outer.sock'), str(tmp_path / 'inner.sock')
    env = {k: v for k, v in os.environ.items() if k != 'TMUX'}
    def tmux(*args):
        return subprocess.check_output(['tmux', '-S', outer, *args], env=env, text=True).strip()
    try:
        tmux('new-session', '-d', '-s', 'plants', '-n', 'op', '/bin/cat')
        pane = tmux('display-message', '-p', '-t', 'plants:op', '#{pane_id}')
        layout(tmp_path, tmp_path, outer=outer, inner=inner, command=['/bin/cat'])
        first = tmux('list-panes', '-a', '-F', '#{window_name}|#{pane_id}')
        layout(tmp_path, tmp_path, outer=outer, inner=inner, command=['/bin/cat'])
        assert first == tmux('list-panes', '-a', '-F', '#{window_name}|#{pane_id}')
        assert tmux('display-message', '-p', '-t', 'plants:op', '#{pane_id}') == pane
        assert set(tmux('list-windows', '-t', 'plants', '-F', '#{window_name}').splitlines()) == {
            'op', 'budget', 'bash', 'mishe', 'android-body'}
        assert tmux('show-options', '-gv', 'prefix') == 'C-b'
    finally:
        for socket in (outer, inner):
            subprocess.run(['tmux', '-S', socket, 'kill-server'], env=env, capture_output=True)


def test_no_boot_receipt_keeps_hold_and_never_enables_models(tmp_path, monkeypatch):
    import pytest
    from mishe_tauftauf import plant_boot
    calls = []
    monkeypatch.setattr(plant_boot.subprocess, 'run', lambda args, **kw: calls.append(args))
    with pytest.raises(RuntimeError, match='no current authorized boot receipt'):
        boot_start(tmp_path, tmp_path, 'requested', timeout=0)
    assert len(calls) == 1 and calls[0][-4:] == ['hold', 'on', '--reason',
        'authorized reboot: waiting for current-boot guard admission']


def test_inner_tmux_server_launches_under_managed_plants_slice(tmp_path):
    # Regression: the inner server was started in mishe.slice, which the session-stability
    # sense reads as uncontained (drift). It must launch under the managed plants slice,
    # keeping its own finite MemoryMax bound.
    from mishe_tauftauf import plant_boot
    from mishe_tauftauf.proc_table import MANAGED_PLANT_SLICES

    argv = plant_boot.inner_launch_argv(tmp_path / 'home', tmp_path / 'artifact')
    assert f'--slice={plant_boot.INNER_TMUX_SLICE}' in argv
    assert plant_boot.INNER_TMUX_SLICE in MANAGED_PLANT_SLICES
    assert '--property=MemoryMax=1G' in argv
    assert not any(a == '--slice=mishe.slice' for a in argv)


def test_outer_plants_server_launches_in_its_own_scope():
    from mishe_tauftauf.plant_boot import outer_launch_argv, OUTER_SCOPE
    argv = outer_launch_argv()
    assert argv[0] == 'systemd-run' and '--scope' in argv
    assert f'--unit={OUTER_SCOPE}' == '--unit=mishe-tmux-server-plants.scope'
    assert '--slice=mishe-plants.slice' in argv


def test_start_outer_server_migrates_only_an_unscoped_server(tmp_path, monkeypatch):
    from mishe_tauftauf import plant_boot
    from mishe_tauftauf.state_files import write_json
    (tmp_path / 'charters').mkdir()
    (tmp_path / 'charters/genome.md').write_text('owned area')
    write_json(tmp_path / 'presentation.json', {'active': ['genome'], 'resting': [], 'session': 'inner'})
    outer = str(tmp_path / 'outer.sock')
    env = {k: v for k, v in os.environ.items() if k != 'TMUX'}
    subprocess.run(['tmux', '-S', outer, 'new-session', '-d', '-s', 'plants', '-n', 'op', '/bin/cat'],
                   env=env, check=True)
    before = subprocess.check_output(['tmux', '-S', outer, 'display-message', '-p', '#{pid}'],
                                     env=env, text=True).strip()
    monkeypatch.setattr(plant_boot.shutil, 'which', lambda name: None)
    try:
        # A server already running outside the scope is restarted, even without systemd-run.
        assert plant_boot.outer_server_scoped(outer, env) is False
        plant_boot.start_outer_server(outer, '/bin/cat', env, migrate=True)
        after = subprocess.check_output(['tmux', '-S', outer, 'display-message', '-p', '#{pid}'],
                                        env=env, text=True).strip()
        assert after != before
        # layout migrates too: an unscoped server is restarted on the next layout. Recorded, not
        # run: a real scoped launch would collide with the live server's scope.
        calls = []
        monkeypatch.setattr(plant_boot.shutil, 'which', lambda name: '/usr/bin/systemd-run')
        monkeypatch.setattr(plant_boot, 'start_outer_server', lambda *a, **k: calls.append(k))
        plant_boot.layout(tmp_path, tmp_path, outer=outer, inner=str(tmp_path / 'inner.sock'),
                          command=['/bin/cat'], inner_setup=False)
        assert calls == [{'migrate': True}]
        # A scoped server is left alone: layout keeps the operator's panes.
        monkeypatch.setattr(plant_boot, 'outer_server_scoped', lambda *a: True)
        calls.clear()
        plant_boot.layout(tmp_path, tmp_path, outer=outer, inner=str(tmp_path / 'inner.sock'),
                          command=['/bin/cat'], inner_setup=False)
        assert calls == []
    finally:
        subprocess.run(['tmux', '-S', outer, 'kill-server'], env=env, capture_output=True)


def test_layout_never_kills_an_outer_server_that_holds_a_human_session(tmp_path, monkeypatch):
    # 2026-12-16 03:05Z: a guard trip killed the plants server, the human's own `op` session
    # created the next server on the default socket, and revive added `plants` to it. That
    # server is outside the scope, so the next layout would have kill-server'd it.
    from mishe_tauftauf import plant_boot
    from mishe_tauftauf.state_files import write_json
    (tmp_path / 'charters').mkdir()
    (tmp_path / 'charters/genome.md').write_text('owned area')
    write_json(tmp_path / 'presentation.json', {'active': ['genome'], 'resting': [], 'session': 'inner'})
    outer = str(tmp_path / 'outer.sock')
    env = {k: v for k, v in os.environ.items() if k != 'TMUX'}
    for name in ('op-0', 'plants'):
        subprocess.run(['tmux', '-S', outer, 'new-session', '-d', '-s', name, '-n', 'op', '/bin/cat'],
                       env=env, check=True)
    calls = []
    monkeypatch.setattr(plant_boot, 'start_outer_server', lambda *a, **k: calls.append(k))
    monkeypatch.setattr(plant_boot.shutil, 'which', lambda name: '/usr/bin/systemd-run')
    monkeypatch.setattr(plant_boot, 'outer_server_scoped', lambda *a: False)
    try:
        plant_boot.layout(tmp_path, tmp_path, outer=outer, inner=str(tmp_path / 'inner.sock'),
                          command=['/bin/cat'], inner_setup=False)
        assert calls == []
    finally:
        subprocess.run(['tmux', '-S', outer, 'kill-server'], env=env, capture_output=True)

"""checks/view-readability.py: RED on machine syntax in a pane, UNKNOWN when it cannot judge."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from mishe_tauftauf import plant_view
from mishe_tauftauf.core.dispatch_record import valid_role
from mishe_tauftauf.plant_view_boundary import machine_syntax

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('view_readability', REPO / 'checks/view-readability.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def home_with_walls(tmp_path, *roles):
    (tmp_path / 'walls').mkdir(exist_ok=True)
    for role in roles:
        (tmp_path / 'walls' / f'{role}.md').write_text(f'# {role}\nplain prose\n')
    (tmp_path / 'presentation.json').write_text(json.dumps({'active': list(roles), 'resting': []}))
    return tmp_path


def run(home, render):
    return check.evaluate(home, 100.0, render, machine_syntax, valid_role)


def test_real_panes_of_a_fresh_site_are_green(tmp_path):
    code, lines = run(home_with_walls(tmp_path, 'genome', 'health'), plant_view.render)
    assert code == 0 and '2 roles x 2 panes' in lines[0]


def test_controlled_failure_a_pane_that_dumps_json_is_red_and_names_the_line(tmp_path):
    def leaky(home, role, *, now, output):
        return 'fine\n{"ttft_ms": 3701,\n"type": "result"}' if role == 'health' and output else 'fine'
    code, lines = run(home_with_walls(tmp_path, 'genome', 'health'), leaky)
    assert code == 2 and any('health bottom' in line and 'ttft_ms' in line for line in lines)


def test_a_finding_past_column_eighty_keeps_its_whole_line(tmp_path):
    # Live 2026-11-17 07:13Z: health top/bottom line 1 (the generated title) was blamed for "a quoted key" that the
    # 80-character message never showed. The log must hold the tail, or the next occurrence is undiagnosable again.
    title = 'health — model m — view at 07:13Z — Verdict: RED — ' + 'x' * 40 + " 'cause': value"
    def leaky(home, role, *, now, output):
        return title if role == 'health' and not output else 'fine'
    code, lines = run(home_with_walls(tmp_path, 'genome', 'health'), leaky)
    assert code == 2 and any('whole lines in' in line for line in lines)
    kept = (tmp_path / 'views' / 'view-readability-findings.log').read_text()
    assert "'cause': value" in kept and 'Verdict: RED' in kept
    assert len(kept.strip().splitlines()) == 1  # top only: the bottom pane is clean


def test_unrenderable_view_and_missing_walls_never_read_green(tmp_path):
    def broken(home, role, *, now, output):
        raise ValueError('boom')
    assert run(home_with_walls(tmp_path, 'genome'), broken)[0] == 3
    assert run(tmp_path / 'nowhere', plant_view.render)[0] == 3


def test_machine_syntax_beats_an_unrenderable_sibling(tmp_path):
    def mixed(home, role, *, now, output):
        if role == 'docs':
            raise OSError('gone')
        return '"a": 1'
    assert run(home_with_walls(tmp_path, 'docs', 'genome'), mixed)[0] == 2


def test_cli_exit_codes(tmp_path):
    home = home_with_walls(tmp_path, 'genome')
    ok = subprocess.run([sys.executable, str(REPO / 'checks/view-readability.py'), '--home', str(home),
                         '--repo', str(REPO)], capture_output=True, text=True)
    assert ok.returncode == 0 and 'human-readable' in ok.stdout
    empty = subprocess.run([sys.executable, str(REPO / 'checks/view-readability.py'), '--home', str(tmp_path / 'none'),
                            '--repo', str(REPO)], capture_output=True, text=True)
    assert empty.returncode == 3


def test_check_imports_its_own_release_not_the_repo_checkout(tmp_path):
    # Live 2026-12-23 18:50Z: the producer ran from runtime/current with --repo pointing at
    # the checkout while a peer's feed.py edit was mid-write (SyntaxError); the check's
    # sys.path.insert(args.repo/src) imported the broken working tree and exited 1. The
    # check must import the tree it lives in, not the checkout under --repo.
    repo = tmp_path / 'checkout'
    pkg = repo / 'src' / 'mishe_tauftauf'
    pkg.mkdir(parents=True)
    (pkg / '__init__.py').write_text('def broken(:\n')
    home = home_with_walls(tmp_path, 'genome')
    done = subprocess.run([sys.executable, str(REPO / 'checks/view-readability.py'), '--home', str(home),
                           '--repo', str(repo)], capture_output=True, text=True)
    assert done.returncode == 0 and 'human-readable' in done.stdout


def test_stale_staging_notes_in_walls_are_not_roles(tmp_path):
    # Found on the live site: walls/ holds notes like 117736-health-notes.md whose old prose has epochs and paths.
    home = home_with_walls(tmp_path, 'genome')
    (home / 'walls' / '117736-health-notes.md').write_text('- Guard: latch 1793304344 preserved\n')
    seen = []
    def render(h, role, *, now, output):
        seen.append(role)
        return 'fine'
    code, _ = run(home, render)
    assert code == 0 and set(seen) == {'genome'}

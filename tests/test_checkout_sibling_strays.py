"""checks/checkout-sibling-strays.py: a typo-named sibling of the checkout is RED.

Incident 2026-12-24: /home/mesh-home/mishe-tauptauf existed (created by a genome wall write
using the typo path) and a senses wake ran 241 ``cd`` commands into it, then read git's
"not a git repository" as filesystem flakiness and burned a 2100 s hard cap.
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "checkout-sibling-strays.py"

spec = importlib.util.spec_from_file_location("checkout_sibling_strays", CHECK)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _layout(tmp_path: Path):
    parent = tmp_path / "home"
    repo = parent / "mishe-tauftauf"
    repo.mkdir(parents=True)
    return parent, repo


def test_flags_a_near_miss_sibling_holding_a_site_home(tmp_path):
    parent, repo = _layout(tmp_path)
    stray = parent / "mishe-tauptauf"
    (stray / ".mishe-tauptauf" / "walls").mkdir(parents=True)
    code, lines = mod.siblings(repo)
    assert code == 2
    assert any("mishe-tauptauf" in line and "edit distance" in line for line in lines)
    assert any(".mishe-tauptauf" in line for line in lines)


def test_flags_other_single_edit_typos(tmp_path):
    parent, repo = _layout(tmp_path)
    (parent / "mishe-tuftauf").mkdir()
    (parent / "mishe-tauftauft").mkdir()
    code, lines = mod.siblings(repo)
    assert code == 2
    assert len(lines) == 2


def test_ignores_unrelated_sibling_holding_a_copied_site_home(tmp_path):
    """Several plant scratch copies hold a .mishe-* tree; only a near-miss name is a typo."""
    parent, repo = _layout(tmp_path)
    (parent / "scratch" / ".mishe-tauftauf").mkdir(parents=True)
    (parent / ".mishe-tauftauf").mkdir()
    code, lines = mod.siblings(repo)
    assert code == 0


def test_flags_a_near_miss_without_a_site_home(tmp_path):
    parent, repo = _layout(tmp_path)
    (parent / "mishe-tauptauf").mkdir()
    code, lines = mod.siblings(repo)
    assert code == 2
    assert "mishe-tauptauf" in lines[0]


def test_allows_checkout_itself_and_ordinary_siblings(tmp_path):
    parent, repo = _layout(tmp_path)
    (parent / "mishe-tauftauf-example").mkdir()
    (parent / "mishe-tauftauf2shell").mkdir()
    (parent / "notes.txt").write_text("x")
    code, lines = mod.siblings(repo)
    assert code == 0
    assert lines == ["no suspicious sibling among 4 checkout-parent entries"]


def test_ignores_regular_files_with_typo_names(tmp_path):
    parent, repo = _layout(tmp_path)
    (parent / "mishe-tauptauf").write_text("not a directory")
    code, lines = mod.siblings(repo)
    assert code == 0


def test_undecidable_when_parent_cannot_be_listed(tmp_path):
    missing = tmp_path / "absent" / "checkout"
    code, lines = mod.siblings(missing)
    assert code == 3
    assert "unreadable" in lines[0]


def test_cli_accepts_home_and_repo(tmp_path):
    parent, repo = _layout(tmp_path)
    (parent / "mishe-tauptauf").mkdir()
    result = subprocess.run(
        [sys.executable, str(CHECK), "--home", str(repo / ".mishe-tauftauf"),
         "--repo", str(repo)],
        capture_output=True, text=True)
    assert result.returncode == 2
    assert "mishe-tauptauf" in result.stdout

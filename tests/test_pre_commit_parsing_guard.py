"""The pre-commit hook must refuse a staged parse site outside parsing boundaries.

The hook exports the staged index to a scratch tree and runs
tools/check_parsing.py there, mirroring CI. These tests build a tiny repo with one
approved adapter, stage a change that adds a parse site outside it, and drive a
real `git commit` through the hook. The scan judges the index only, so an
untracked peer file in the shared checkout is not judged.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "tools" / "pre-commit.sh"
CHECKER = REPO / "tools" / "check_parsing.py"


def make_tree(tmp: Path) -> Path:
    (tmp / "src").mkdir(parents=True)
    (tmp / "tools").mkdir()
    (tmp / "src" / "mod.py").write_text("x: int = 1\n", encoding="utf-8")
    (tmp / "src" / "adapter.py").write_text("y = raw.split(':')\n", encoding="utf-8")
    (tmp / "tools" / "check_parsing.py").write_bytes(CHECKER.read_bytes())
    (tmp / "parsing-policy.json").write_text(
        '{"version": 1, "boundaries": ["src/adapter.py", "tools/check_parsing.py"],'
        ' "legacy": {}}\n', encoding="utf-8")
    hook = tmp / ".githooks" / "pre-commit"
    hook.parent.mkdir()
    hook.write_bytes(HOOK.read_bytes())
    hook.chmod(0o755)
    for command in (["init", "-q"], ["config", "core.hooksPath", ".githooks"],
                    ["add", "-A"]):
        subprocess.run(["git", "-C", str(tmp), *command], check=True, capture_output=True)
    return tmp


def commit(tree: Path) -> subprocess.CompletedProcess:
    env = {**os.environ}
    env.pop("MISHE_PRECOMMIT_TOOLS_PYTHON", None)
    return subprocess.run(
        ["git", "-C", str(tree), "-c", "user.email=a@b", "-c", "user.name=t",
         "commit", "-m", "x"],
        capture_output=True, text=True, env=env, timeout=120,
    )


def stage(tree: Path, *paths: str) -> None:
    subprocess.run(["git", "-C", str(tree), "add", *paths], check=True, capture_output=True)


def test_a_clean_staged_change_commits(tmp_path):
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("x: int = 1\ny: int = 2\n", encoding="utf-8")
    stage(tree, "src/mod.py")
    result = commit(tree)
    assert result.returncode == 0, result.stderr


def test_the_hook_refuses_a_staged_parse_site_outside_a_boundary(tmp_path):
    """A split() added outside an approved adapter is refused at commit time."""
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("x = 'a:b'.split(':')\n", encoding="utf-8")
    stage(tree, "src/mod.py")
    refused = commit(tree)
    assert refused.returncode != 0
    assert "parsing" in refused.stderr.lower()
    assert "split" in refused.stderr
    assert "src/mod.py" in refused.stderr


def test_an_untracked_peer_violation_does_not_block_the_commit(tmp_path):
    """The hook judges the index only: a peer's untracked file is not in the export."""
    tree = make_tree(tmp_path)
    (tree / "src" / "peer.py").write_text("z = raw.split(':')\n", encoding="utf-8")
    (tree / "src" / "mod.py").write_text("x: int = 1\ny: int = 2\n", encoding="utf-8")
    stage(tree, "src/mod.py")
    result = commit(tree)
    assert result.returncode == 0, result.stderr


def test_an_unstaged_bad_edit_does_not_block_the_commit(tmp_path):
    """The staged copy is clean even though the working tree holds a violating edit."""
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("x = 'a:b'.split(':')\n", encoding="utf-8")
    # Not staged: the index still holds the clean baseline.
    result = commit(tree)
    assert result.returncode == 0, result.stderr


def test_an_undecidable_policy_warns_and_lets_the_commit_through(tmp_path):
    """A broken detector must not stop all work: warn, commit, CI still gates."""
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("x = 'a:b'.split(':')\n", encoding="utf-8")
    (tree / "parsing-policy.json").write_text('{"version": 1}\n', encoding="utf-8")
    stage(tree, "src/mod.py", "parsing-policy.json")
    result = commit(tree)
    assert result.returncode == 0, result.stderr
    assert "committing anyway" in result.stderr
    assert "UNKNOWN" in result.stderr

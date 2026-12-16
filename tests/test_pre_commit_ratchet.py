"""The pre-commit hook must refuse a staged lint/type ratchet rise in seconds.

The hook exports the staged index to a scratch tree and runs
checks/code-health.py --only lint --only types there. These tests build a tiny
repo with a one-file baseline (any finding rises above it), stage a change that
raises one count, and drive a real `git commit` through the hook. Skipped when
no tools python with ruff+mypy is available: the hook then warns and lets the
commit through, which is the undecided case exercised separately below.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "tools" / "pre-commit.sh"
PYPROJECT = REPO / "pyproject.toml"


def tools_python() -> str | None:
    site = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    candidates = []
    if site:
        candidates.append(Path(site) / "code-health-venv" / "bin" / "python")
    candidates.append(Path(sys.executable))
    for candidate in candidates:
        if candidate.exists() and shutil.which("ruff", path=str(candidate.parent)):
            return str(candidate)
        if candidate.exists():
            probe = subprocess.run(
                [str(candidate), "-m", "ruff", "--version"],
                capture_output=True, text=True,
            )
            if probe.returncode == 0:
                probe_m = subprocess.run(
                    [str(candidate), "-m", "mypy", "--version"],
                    capture_output=True, text=True,
                )
                if probe_m.returncode == 0:
                    return str(candidate)
    return None


TOOLS = tools_python()
needs_tools = pytest.mark.skipif(TOOLS is None, reason="no ruff+mypy tools python available")


def make_tree(tmp: Path) -> Path:
    (tmp / "src").mkdir(parents=True)
    (tmp / "checks").mkdir()
    (tmp / "src" / "mod.py").write_text("x: int = 1\n", encoding="utf-8")
    (tmp / "checks" / "code-health.py").write_bytes((REPO / "checks" / "code-health.py").read_bytes())
    (tmp / "code-health-baseline.json").write_text(
        '{"lint": {}, "types": {"errors": 0}}\n', encoding="utf-8")
    (tmp / "pyproject.toml").write_bytes(PYPROJECT.read_bytes())
    hook = tmp / ".githooks" / "pre-commit"
    hook.parent.mkdir()
    hook.write_bytes(HOOK.read_bytes())
    hook.chmod(0o755)
    for command in (["init", "-q"], ["config", "core.hooksPath", ".githooks"],
                    ["add", "-A"]):
        subprocess.run(["git", "-C", str(tmp), *command], check=True, capture_output=True)
    return tmp


def commit(tree: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ}
    if TOOLS is not None:
        env["MISHE_PRECOMMIT_TOOLS_PYTHON"] = TOOLS
    env.update(extra_env or {})
    return subprocess.run(
        ["git", "-C", str(tree), "-c", "user.email=a@b", "-c", "user.name=t",
         "commit", "-m", "x"],
        capture_output=True, text=True, env=env, timeout=600,
    )


def stage(tree: Path, *paths: str) -> None:
    subprocess.run(["git", "-C", str(tree), "add", *paths], check=True, capture_output=True)


@needs_tools
def test_a_clean_staged_change_commits(tmp_path):
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("x: int = 1\ny: int = 2\n", encoding="utf-8")
    stage(tree, "src/mod.py")
    result = commit(tree)
    assert result.returncode == 0, result.stderr


@needs_tools
def test_the_hook_refuses_a_staged_lint_rise(tmp_path):
    """An unused import raises F401 above the baseline: the commit is refused."""
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("import os\n\nx: int = 1\n", encoding="utf-8")
    stage(tree, "src/mod.py")
    refused = commit(tree)
    assert refused.returncode != 0
    assert "ratchet" in refused.stderr.lower()
    assert "F401" in refused.stderr


@needs_tools
def test_the_hook_refuses_a_staged_type_rise(tmp_path):
    """A bad annotation raises the mypy total above the baseline: refused."""
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("x: int = 'no'\n", encoding="utf-8")
    stage(tree, "src/mod.py")
    refused = commit(tree)
    assert refused.returncode != 0
    assert "errors" in refused.stderr


@needs_tools
def test_an_unstaged_bad_edit_does_not_block_the_commit(tmp_path):
    """The hook judges the index only: a peer's unstaged rise is not punished."""
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("import os\n\nx: int = 1\n", encoding="utf-8")
    # Not staged: the index still holds the clean version.
    result = commit(tree, {"MISHE_PRECOMMIT_TOOLS_PYTHON": TOOLS or ""})
    # The initial commit itself stages everything via `add -A` in make_tree, but
    # this working-tree edit was never added, so the commit carries the clean file.
    assert result.returncode == 0, result.stderr


def test_an_unusable_tools_python_warns_and_lets_the_commit_through(tmp_path):
    """A broken detector must not stop all work: warn, commit, CI still gates."""
    tree = make_tree(tmp_path)
    (tree / "src" / "mod.py").write_text("import os\n\nx: int = 1\n", encoding="utf-8")
    stage(tree, "src/mod.py")
    result = commit(tree, {"MISHE_PRECOMMIT_TOOLS_PYTHON": "/nonexistent/python"})
    assert result.returncode == 0, result.stderr
    assert "committing anyway" in result.stderr or "committing anyway" in result.stdout

"""The amend guard refuses rewriting a commit that is already on origin/main.

The post-commit push hook publishes HEAD in the background. On 2026-12-27 05:03Z a
docs wake amended a commit 49s after it was pushed, which rewrote local main and
diverged it from origin. The prepare-commit-msg hook refuses that amend while
still allowing amends of unpublished commits and ordinary new commits.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "tools" / "prepare-commit-msg-amend-guard.sh"


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=check,
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(work))
    git(work, "config", "user.email", "test@example.com")
    git(work, "config", "user.name", "Test")
    (work / "f.txt").write_text("one\n", encoding="utf-8")
    git(work, "add", "f.txt")
    git(work, "commit", "-q", "-m", "first")
    hooks = work / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "prepare-commit-msg").symlink_to(HOOK)
    return work


def test_amend_published_head_is_refused(repo: Path) -> None:
    git(repo, "push", "-q", "origin", "HEAD:main")
    git(repo, "fetch", "-q", "origin")
    result = git(repo, "commit", "--amend", "-m", "rewritten", check=False)
    assert result.returncode != 0
    assert "already on origin/main" in result.stderr


def test_amend_unpublished_head_is_allowed(repo: Path) -> None:
    result = git(repo, "commit", "--amend", "-m", "still local", check=False)
    assert result.returncode == 0, result.stderr


def test_new_commit_after_publish_is_allowed(repo: Path) -> None:
    git(repo, "push", "-q", "origin", "HEAD:main")
    git(repo, "fetch", "-q", "origin")
    (repo / "f.txt").write_text("two\n", encoding="utf-8")
    git(repo, "add", "f.txt")
    result = git(repo, "commit", "-m", "second", check=False)
    assert result.returncode == 0, result.stderr

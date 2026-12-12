"""The reader line-cap detector must catch a cut paragraph and leave a sound page.

The reader's pane shows each line up to 150 characters and drops the tail
(``plant_view._wall_block`` cuts to ``LINE``).  A page can therefore be complete
on disk and still be partly invisible to the reader, and every other shipped-book
gate passes it: the link resolves, the path exists, the command is named.

Measured on this plant (Docs wake 2026-12-09): 257 prose lines across 16
tracked pages exceeded the reader's 150 characters.

These tests exercise the detector against synthetic trees, so a regression is
caught without depending on the plant's own history, and they assert the CI
wiring, so removing the step fails the suite rather than silently re-opening
the hole.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECK = REPO / "checks" / "shipped-book-line-cap.py"
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
HOOK = REPO / "tools" / "pre-commit-line-cap.sh"

LONG = "word " * 200  # 1000 characters, well over the 150-character cap


def make_tree(tmp: Path, pages: dict[str, str]) -> Path:
    for name, body in pages.items():
        path = tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return tmp


def git_init(tree: Path) -> Path:
    for command in (["init", "-q"],
                    ["add", "-A"],
                    ["-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "t"]):
        subprocess.run(["git", "-C", str(tree), *command], check=True,
                       capture_output=True)
    return tree


def run_check(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), "--home", str(REPO),
                           "--repo", str(repo)], capture_output=True, text=True)


def test_the_gate_rejects_a_prose_line_the_reader_cuts(tmp_path):
    tree = git_init(make_tree(tmp_path, {"docs/page.md": f"# Page\n\n{LONG}\n"}))
    result = run_check(tree)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "CUT LINE  docs/page.md:3" in result.stdout


def test_the_gate_exempts_fenced_code_and_table_rows(tmp_path):
    """A command and a table record cannot be rewrapped without changing meaning."""
    tree = git_init(make_tree(tmp_path, {
        "docs/page.md": f"```\n{LONG}\n```\n\n| a | b |\n| {LONG} | x |\n",
    }))
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_the_gate_leaves_a_wrapped_page_alone(tmp_path):
    tree = git_init(make_tree(tmp_path, {"README.md": "short line\n" * 5}))
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_gate_exempts_a_link_target_beyond_the_cap(tmp_path):
    """A badge or long URL is a target the reader never reads as prose."""
    target = "https://example.invalid/" + "x" * 300
    tree = git_init(make_tree(tmp_path, {"README.md": f"[label]({target}) and short prose\n"}))
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_gate_is_wired_into_ci_before_the_suite():
    lines = [line.strip() for line in WORKFLOW.read_text(encoding="utf-8").splitlines()]
    gate_index = next(i for i, line in enumerate(lines)
                      if "checks/shipped-book-line-cap.py" in line
                      and not line.startswith("#"))
    pytest_index = next(i for i, line in enumerate(lines)
                        if "-m pytest" in line and not line.startswith("#"))
    assert gate_index < pytest_index, (
        "the shipped-book line-cap gate must run before the test suite")


def stage(tree: Path, *commands: list[str]) -> None:
    for command in commands:
        subprocess.run(["git", "-C", str(tree), *command], check=True, capture_output=True)


def run_check_staged(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), "--home", str(REPO),
                           "--repo", str(repo), "--staged"], capture_output=True, text=True)


def test_staged_mode_judges_the_index_not_the_working_tree(tmp_path):
    """A long line wrapped but not re-added is still refused; a peer's unstaged line is not."""
    tree = git_init(make_tree(tmp_path, {"docs/page.md": "short\n"}))
    (tree / "docs/page.md").write_text(f"short\n{LONG}\n", encoding="utf-8")
    assert run_check_staged(tree).returncode == 0  # the long line is not staged yet
    stage(tree, ["add", "docs/page.md"])
    result = run_check_staged(tree)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "CUT LINE  docs/page.md:2" in result.stdout
    # Wrap the working tree without staging: the index still carries the cut line.
    (tree / "docs/page.md").write_text("short\nwrapped\n", encoding="utf-8")
    assert run_check_staged(tree).returncode == 2
    stage(tree, ["add", "docs/page.md"])
    assert run_check_staged(tree).returncode == 0


def test_staged_mode_is_undecided_when_the_index_has_no_pages(tmp_path):
    tree = make_tree(tmp_path, {"docs/page.md": "short\n"})  # untracked: nothing in the index
    stage(tree, ["init", "-q"])
    result = run_check_staged(tree)
    assert result.returncode == 3, result.stdout + result.stderr
    assert "UNKNOWN" in result.stdout


def test_the_pre_commit_hook_refuses_a_cut_staged_line(tmp_path):
    """The hook is the local gate: exit 1 with the finding on a cut line, 0 otherwise."""
    tree = git_init(make_tree(tmp_path, {"docs/page.md": "short\n", "README.md": "short\n"}))
    (tree / "checks").mkdir()
    (tree / "checks/shipped-book-line-cap.py").write_bytes(CHECK.read_bytes())
    hook = tree / ".githooks/pre-commit"
    hook.parent.mkdir()
    hook.write_bytes(HOOK.read_bytes())
    hook.chmod(0o755)
    stage(tree, ["config", "core.hooksPath", ".githooks"])
    (tree / "docs/page.md").write_text(f"{LONG}\n", encoding="utf-8")
    stage(tree, ["add", "docs/page.md"])
    refused = subprocess.run(["git", "-C", str(tree), "-c", "user.email=a@b",
                              "-c", "user.name=t", "commit", "-m", "x"],
                             capture_output=True, text=True)
    assert refused.returncode != 0
    assert "CUT LINE" in refused.stderr
    (tree / "docs/page.md").write_text("wrapped\n", encoding="utf-8")
    stage(tree, ["add", "docs/page.md"])
    accepted = subprocess.run(["git", "-C", str(tree), "-c", "user.email=a@b",
                               "-c", "user.name=t", "commit", "-m", "x"],
                              capture_output=True, text=True)
    assert accepted.returncode == 0, accepted.stderr

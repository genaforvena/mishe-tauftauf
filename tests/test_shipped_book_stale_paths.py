"""The stale-path detector must catch a repository path a reader cannot find, and leave sound prose alone.

``checks/shipped-book-links.py`` covers a Markdown link that leaves the tree and
``checks/shipped-book-paths.py`` covers a directive to read an excluded file.
Neither covers a plain backticked repository path whose file was renamed or
deleted: ``checks/work_balance.py`` named in a page after the file moved.  The
measured backlog at commit 68cff76c8 was 40 such spans; these tests pin the
detector's behaviour on synthetic trees and the shapes that must not cry wolf.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECK = REPO / "checks" / "shipped-book-stale-paths.py"


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    for relative, text in files.items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-qm", "fixture"], check=True)
    return repo


def _run(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), "--home", str(REPO),
                           "--repo", str(repo)], capture_output=True, text=True)


def test_a_renamed_repository_path_in_the_book_is_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "README.md": "# Book\n",
        "checks/work_balance_v2.py": "print('ok')\n",
        "docs/plan.md": "# Plan\n\nThe check is `checks/work_balance.py`.\n",
    })
    result = _run(repo)
    assert result.returncode == 2, result.stdout
    assert "docs/plan.md:3 -> checks/work_balance.py" in result.stdout


def test_a_present_path_and_a_fenced_command_are_not_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "README.md": "# Book\n\nRun `checks/real.py` first.\n\n"
                     "```\nPYTHONPATH=src python3 checks/gone.py\n```\n",
        "checks/real.py": "print('ok')\n",
    })
    result = _run(repo)
    assert result.returncode == 0, result.stdout
    assert "OK every repository path" in result.stdout


def test_templates_site_relative_names_and_bare_words_are_not_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "README.md": "# Book\n\n"
                     "Per role `bin/NAME.install.json`; one per `egress-<client>`.\n"
                     "The site keeps `engine/budget.json` and `SITE/health/x.json`.\n"
                     "Flags like `--repo` and a word `config.yaml` are not paths.\n",
        "src/mod.py": "x = 1\n",
    })
    result = _run(repo)
    assert result.returncode == 0, result.stdout


def test_the_committed_book_is_read_not_the_working_tree(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "docs/a.md": "See `checks/local_only.py`.\n",
        "checks/other.py": "x = 1\n",
    })
    # A file that exists on disk but is not committed must not satisfy the reference.
    (repo / "checks" / "local_only.py").write_text("x = 2\n", encoding="utf-8")
    result = _run(repo)
    assert result.returncode == 2, result.stdout
    assert "checks/local_only.py" in result.stdout


def test_an_unreadable_repository_is_unknown_not_green(tmp_path: Path) -> None:
    result = _run(tmp_path / "missing")
    assert result.returncode == 3, result.stdout
    assert result.stdout.startswith("UNKNOWN")


def test_a_path_the_line_calls_retired_or_another_repositorys_is_not_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "README.md": "# Book\n\n"
                     "`tools/old_gate.py` is retired with the trial.\n"
                     "Add rows in gbt's `docs/acceptance.md`.\n",
        "src/mod.py": "x = 1\n",
    })
    result = _run(repo)
    assert result.returncode == 0, result.stdout


def test_a_dotted_name_without_a_file_extension_is_not_a_path(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "docs/a.md": "Call `tools/household_intent.classify` to test it.\n",
        "tools/other.py": "x = 1\n",
    })
    result = _run(repo)
    assert result.returncode == 0, result.stdout


def test_the_reported_line_is_the_true_line_after_a_fenced_block(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "docs/a.md": "# A\n\n```\nline\nline\nline\n```\n\nSee `checks/gone.py` here.\n",
        "checks/other.py": "x = 1\n",
    })
    result = _run(repo)
    assert result.returncode == 2, result.stdout
    assert "docs/a.md:9 -> checks/gone.py" in result.stdout

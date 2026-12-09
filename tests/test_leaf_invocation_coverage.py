"""The reader-command coverage checker audits the served release, never a
stale or invented tree.

The one-off probes that produced the book's standing rule — name the command,
not only the practice — hardcoded a release path, so a committed copy would
have kept auditing a retired release's argparse tree while the pin moved. The
checker now resolves the audited tree from the site's served-release record
and refuses anything else. These tests pin that contract on fixtures: a
matching ``--src`` is accepted and named, a non-served ``--src`` is refused,
and a missing or malformed record reads UNKNOWN instead of silently auditing
the checkout tree the test happens to run beside.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_CHECKOUT_ROOT = Path(__file__).resolve().parent.parent
_CHECKER = _CHECKOUT_ROOT / "tools" / "check_leaf_invocation_coverage.py"
_SHA = "0" * 39 + "1"


def _load_checker():
    """The checker module itself, so a reason is read from the table, not echoed."""
    spec = importlib.util.spec_from_file_location("_leaf_coverage_checker", _CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MODULE = _load_checker()

_FAKE_CLI = '''\
import argparse


def parser():
    p = argparse.ArgumentParser(prog="mishe-tauftauf")
    sub = p.add_subparsers()
    alpha = sub.add_parser("alpha")
    alpha_sub = alpha.add_subparsers()
    alpha_sub.add_parser("one")
    alpha_sub.add_parser("two")
    sub.add_parser("beta")
    return p
'''


def _release(tmp: Path) -> Path:
    src = tmp / "releases" / _SHA / "src" / "mishe_tauftauf"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "cli.py").write_text(_FAKE_CLI, encoding="utf-8")
    return tmp / "releases" / _SHA


def _home(tmp: Path, release: Path, sha: str = _SHA) -> Path:
    home = tmp / "site"
    (home / "health").mkdir(parents=True)
    (home / "health" / "runtime-release.json").write_text(
        json.dumps({"version": 1, "source": str(release), "sha": sha}),
        encoding="utf-8")
    return home


def _corpus(tmp: Path) -> Path:
    root = tmp / "book"
    (root / "docs").mkdir(parents=True)
    (root / "README.md").write_text("run alpha one for the first command\n",
                                    encoding="utf-8")
    (root / "docs" / "guide.md").write_text("beta is the bare top\n",
                                            encoding="utf-8")
    return root


def _run(home: Path, root: Path, out: Path, src: Path | None = None
         ) -> subprocess.CompletedProcess[str]:
    # The fixture book is a plain directory, not a repository, so it is
    # audited through ``--tree``: the checker reads the *committed* bytes of a
    # repository, and a fixture tree is the explicit alternative to that.
    argv = [sys.executable, str(_CHECKER), "--home", str(home),
            "--root", str(root), "--tree", str(root), "--out", str(out)]
    if src is not None:
        argv += ["--src", str(src)]
    return subprocess.run(argv, capture_output=True, text=True, timeout=120,
                          cwd=str(_CHECKOUT_ROOT))


def test_audits_the_release_the_record_names(tmp_path: Path) -> None:
    release = _release(tmp_path)
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 0, done.stderr
    assert _SHA in done.stdout
    # 3 leaf invocations; 'alpha one' and 'beta' named, 'alpha two' not
    assert "leaf invocations 3 " in done.stdout
    assert "named 2; uncovered 1" in done.stdout
    assert "coverage rows, not failures" in done.stdout
    assert "alpha two" in done.stdout
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["served_sha"] == _SHA
    assert record["invocations_covered"] == 2
    assert record["strict_zero"] == ["alpha two"]


def test_a_src_that_is_the_served_release_is_accepted_and_named(
        tmp_path: Path) -> None:
    release = _release(tmp_path)
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out, src=release / "src")

    assert done.returncode == 0, done.stderr
    assert f"is the served release {_SHA}" in done.stdout


def test_refuses_a_src_that_is_not_the_served_release(tmp_path: Path) -> None:
    release = _release(tmp_path)
    other = _release(tmp_path / "elsewhere")
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out, src=other / "src")

    assert done.returncode == 2
    assert "REFUSED" in done.stderr
    assert str(other / "src") in done.stderr
    assert _SHA in done.stderr
    assert not out.exists()
    assert "leaf invocations" not in done.stdout


def test_a_missing_record_reads_unknown_not_the_checkout(tmp_path: Path) -> None:
    home = tmp_path / "site"
    home.mkdir()
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 2
    assert "UNKNOWN" in done.stderr
    assert not out.exists()
    assert "leaf invocations" not in done.stdout


def test_an_uncovered_leaf_with_no_disposition_stays_a_gap(tmp_path: Path) -> None:
    """'alpha two' is uncovered and carries no recorded reason yet."""
    release = _release(tmp_path)
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 0, done.stderr
    assert "no disposition" in done.stdout
    assert "alpha two" in done.stdout
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["undispositioned"] == ["alpha two"]
    assert record["dispositioned"] == {}


def test_a_dispositioned_leaf_reports_its_recorded_reason(tmp_path: Path) -> None:
    """A retired leaf is printed with the reason no page names it."""
    release = tmp_path / "releases" / _SHA
    src = release / "src" / "mishe_tauftauf"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "cli.py").write_text('''\
import argparse


def parser():
    p = argparse.ArgumentParser(prog="mishe-tauftauf")
    sub = p.add_subparsers()
    delivery = sub.add_parser("delivery").add_subparsers()
    delivery.add_parser("show")
    alpha = sub.add_parser("alpha").add_subparsers()
    alpha.add_parser("one")
    return p
''', encoding="utf-8")
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 0, done.stderr
    reason = _MODULE.DISPOSITIONS["delivery show"]
    assert reason in done.stdout
    # the reason is not reported as an undispositioned gap
    assert "delivery show" not in done.stdout.split("no disposition")[1]
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["undispositioned"] == []
    assert record["dispositioned"] == {"delivery show": reason}
    assert record["strict_zero"] == ["delivery show"]


def test_every_uncovered_leaf_of_the_served_plant_is_dispositioned(
        tmp_path: Path) -> None:
    """The real audit leaves no silent gap: every uncovered leaf has a reason."""
    home = _CHECKOUT_ROOT / ".mishe-tauftauf"
    if not (home / "health" / "runtime-release.json").is_file():
        pytest.skip("no served-release record beside this checkout")
    # The report goes to a temporary path, not to the site's artifact: the
    # site's own report path is bound as write-once evidence by an outcome,
    # so a write there fails and the test would then assert against frozen
    # November bytes — passing while auditing nothing.
    out = tmp_path / "coverage.json"

    # The real plant is audited from its committed bytes, not from the
    # working tree: five reader pages are gitignored and checkout-local, so a
    # clone receives fewer pages than this checkout holds.  Without ``--tree``
    # the audit reads HEAD.
    argv = [sys.executable, str(_CHECKER), "--home", str(home),
            "--root", str(_CHECKOUT_ROOT), "--out", str(out)]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=300,
                          cwd=str(_CHECKOUT_ROOT))

    assert done.returncode == 0, done.stderr
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["corpus_source"].startswith("committed bytes")
    assert record["undispositioned"] == []


def test_an_invalid_record_reads_unknown(tmp_path: Path) -> None:
    release = _release(tmp_path)
    home = _home(tmp_path, release, sha="deadbeef")
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 2
    assert "UNKNOWN" in done.stderr
    assert "deadbeef" in done.stderr
    assert not out.exists()


def test_a_bare_top_with_no_disposition_is_reported_as_a_gap(
        tmp_path: Path) -> None:
    """A bare top is a leaf too: 'gamma' is never named and has no reason."""
    release = tmp_path / "releases" / _SHA
    src = release / "src" / "mishe_tauftauf"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "cli.py").write_text('''\
import argparse


def parser():
    p = argparse.ArgumentParser(prog="mishe-tauftauf")
    sub = p.add_subparsers()
    sub.add_parser("gamma")
    return p
''', encoding="utf-8")
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 0, done.stderr
    assert "gamma (bare top)" in done.stdout
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["bare_tops_strict_zero"] == ["gamma"]
    assert record["bare_tops_undispositioned"] == ["gamma"]


def test_a_dispositioned_bare_top_is_not_a_gap(tmp_path: Path) -> None:
    """`dispatch-receipt` is a bare top whose reason is recorded by name."""
    release = tmp_path / "releases" / _SHA
    src = release / "src" / "mishe_tauftauf"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "cli.py").write_text('''\
import argparse


def parser():
    p = argparse.ArgumentParser(prog="mishe-tauftauf")
    sub = p.add_subparsers()
    sub.add_parser("dispatch-receipt")
    return p
''', encoding="utf-8")
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 0, done.stderr
    assert "dispatch-receipt (bare top)" not in done.stdout
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["bare_tops_strict_zero"] == ["dispatch-receipt"]
    assert record["bare_tops_undispositioned"] == []


def _repo_book(tmp: Path) -> Path:
    """A repository whose committed book names ``alpha one`` only."""
    repo = tmp / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "README.md").write_text("run alpha one for the first command\n",
                                    encoding="utf-8")
    (repo / "docs" / "guide.md").write_text("beta is the bare top\n",
                                            encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True,
                   capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True,
                   capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.com",
                    "-c", "user.name=Test", "commit", "-qm", "book"],
                   check=True, capture_output=True)
    return repo


def _run_repo(home: Path, repo: Path, out: Path
              ) -> subprocess.CompletedProcess[str]:
    argv = [sys.executable, str(_CHECKER), "--home", str(home),
            "--repo", str(repo), "--out", str(out)]
    return subprocess.run(argv, capture_output=True, text=True, timeout=120,
                          cwd=str(_CHECKOUT_ROOT))


def test_a_gitignored_page_does_not_satisfy_the_clones_book(tmp_path: Path
                                                             ) -> None:
    """A page a clone never receives cannot name a command for a reader.

    This is the class that made the working-tree reading wrong: seven reader
    pages are gitignored since commit 237db71f, and they satisfied the corpus
    while the clone's book named 19 fewer commands.
    """
    release = _release(tmp_path)
    home = _home(tmp_path, release)
    repo = _repo_book(tmp_path)
    # A page the repository does not track, naming a command the committed
    # book never mentions.
    (repo / "docs" / "local.md").write_text("alpha two is the local page\n",
                                            encoding="utf-8")
    (repo / ".gitignore").write_text("docs/local.md\n", encoding="utf-8")
    out = tmp_path / "coverage.json"

    done = _run_repo(home, repo, out)

    assert done.returncode == 0, done.stderr
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["corpus_source"].startswith("committed bytes")
    # The committed book does not name 'alpha two', so it is uncovered ...
    assert "alpha two" in record["strict_zero"]
    # ... and the untracked page is reported as naming it for the working
    # tree only, which is the measurement the two readings exist to make.
    assert record["named_only_by_untracked_pages"] == ["alpha two"]
    assert record["invocations_covered"] < 3


def test_a_page_the_clone_receives_names_the_command(tmp_path: Path) -> None:
    """The gate flips: a committed page that names the leaf covers it."""
    release = _release(tmp_path)
    home = _home(tmp_path, release)
    repo = _repo_book(tmp_path)
    (repo / "docs" / "guide.md").write_text("beta is the bare top\n"
                                            "alpha two is named here\n",
                                            encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True,
                   capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.com",
                    "-c", "user.name=Test", "commit", "-qm", "name it"],
                   check=True, capture_output=True)
    out = tmp_path / "coverage.json"

    done = _run_repo(home, repo, out)

    assert done.returncode == 0, done.stderr
    record = json.loads(out.read_text(encoding="utf-8"))
    assert "alpha two" not in record["strict_zero"]
    assert record["named_only_by_untracked_pages"] == []


def test_a_command_wrapped_across_a_line_break_is_still_named(
        tmp_path: Path) -> None:
    """A code span that wraps names the command it names.

    A reader sees ``mishe engine router`` and the next line's ``choose ROLE``
    as one command. Matching raw bytes would call that leaf unnamed while the
    book names it, so the audit would report a naming gap the book does not
    have.
    """
    release = _release(tmp_path)
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    # 'alpha one' is written across a line break inside its code span, and
    # nowhere else: the README's own mention is replaced so that only the
    # wrapped form can cover the leaf.
    (root / "README.md").write_text("the first command is described below\n",
                                    encoding="utf-8")
    (root / "docs" / "guide.md").write_text(
        "beta is the bare top\n"
        "run `alpha\none` for the first command\n", encoding="utf-8")
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 0, done.stderr
    record = json.loads(out.read_text(encoding="utf-8"))
    assert "alpha one" not in record["strict_zero"]
    assert record["invocations_covered"] == 2


def test_prose_that_breaks_between_two_words_names_nothing(
        tmp_path: Path) -> None:
    """A line break in ordinary prose does not name a command.

    Flattening the whole document would let the word 'alpha' at the end of a
    line and 'one' at the start of the next cover the leaf, so the audit
    would shrink its gap list without the book naming anything. Only a code
    span is a command name.
    """
    release = _release(tmp_path)
    home = _home(tmp_path, release)
    root = _corpus(tmp_path)
    (root / "README.md").write_text("the first command is described below\n",
                                    encoding="utf-8")
    (root / "docs" / "guide.md").write_text(
        "beta is the bare top\n"
        "the alpha\none command is described in prose\n", encoding="utf-8")
    out = tmp_path / "coverage.json"

    done = _run(home, root, out)

    assert done.returncode == 0, done.stderr
    record = json.loads(out.read_text(encoding="utf-8"))
    assert "alpha one" in record["strict_zero"]
    assert record["invocations_covered"] == 1


def test_a_repository_without_a_readable_book_reads_unknown(tmp_path: Path
                                                             ) -> None:
    """An empty corpus is UNKNOWN, never a clean audit of nothing."""
    release = _release(tmp_path)
    home = _home(tmp_path, release)
    out = tmp_path / "coverage.json"

    # A directory that is not a repository: the committed bytes cannot be
    # read, so the clone's book cannot be audited.
    done = _run_repo(home, tmp_path / "not-a-repo", out)

    assert done.returncode == 2
    assert "UNKNOWN" in done.stderr
    assert not out.exists()

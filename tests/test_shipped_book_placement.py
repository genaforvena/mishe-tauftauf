"""The shipped-book placement detector must catch a stale rule and leave a sound book alone.

The detector reads a shipped page's stated rule about **where the plant's
site home may live**, and compares it with what the **committed tree** does
when the real ``init`` command runs against that placement.

What these tests pin:

* a page that says the site lives outside the repository fails when the tree
  refuses to plant there (the defect measured on 2026-11-01, Docs wake
  152920);
* a page that says the site lives inside the worktree passes when the tree
  accepts it there;
* a negated statement ("the state is never outside the checkout") is read as
  the placement it states, not as the bare phrase it contains;
* the tree is exercised, so a page that states nothing cannot pass by
  accident, and a tree that cannot be exercised reads UNKNOWN rather than a
  pass;
* this repository's own shipped book satisfies the check it ships;
* CI runs the gate over the committed bytes, before the test suite.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECK = REPO / "checks" / "shipped-book-placement.py"
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"

# The rule the committed tree applies, and the page that stated the opposite
# before Docs wake 152920 corrected it.
STALE_PAGE = """# Mesh

Each plant keeps its local state outside the shared source repository.
"""

CURRENT_PAGE = """# Mesh

Each plant keeps its local state in an ignored site directory inside the
shared source repository — tracked code and local state stay separate, but
the state is never outside the checkout.
"""

# A page that names both forms, with one of them negated.  The detector must
# read the negation, or it reports the page's own correction as the defect.
NEGATED_PAGE = """# Mesh

The site lives inside the worktree; its state is never outside the checkout.
"""


def run_check(tree: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), "--home", str(REPO),
                           "--tree", str(tree)],
                          capture_output=True, text=True)


def make_tree(tmp: Path, pages: dict[str, str]) -> Path:
    """A tree with pages and the plant package the check exercises.

    The check *runs* the tree's own code -- it plants a site and executes
    ``init`` -- so the tree needs a package that actually runs.  The
    repository's own ``src/`` is copied in, so the tree behaves like a clone
    of this repository with different pages.
    """
    package = tmp / "src" / "mishe_tauftauf"
    package.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO / "src" / "mishe_tauftauf", package,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    for name, body in pages.items():
        path = tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return tmp


def test_the_gate_rejects_a_page_that_states_a_stale_rule(tmp_path):
    """A page claiming the site lives outside the repository must fail."""
    tree = make_tree(tmp_path, {"docs/mesh.md": STALE_PAGE})
    result = run_check(tree)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "STALE PLACEMENT RULE" in result.stdout
    assert "docs/mesh.md" in result.stdout


def test_the_gate_accepts_a_page_that_states_the_current_rule(tmp_path):
    """The same page, corrected, passes."""
    tree = make_tree(tmp_path, {"docs/mesh.md": CURRENT_PAGE})
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_a_negated_statement_is_read_as_the_placement_it_states(tmp_path):
    """"never outside the checkout" states inside, and must not read as outside."""
    tree = make_tree(tmp_path, {"docs/mesh.md": NEGATED_PAGE})
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr


# A sentence whose only subject word ("checkout") arrives *inside* the
# placement phrase.  It states where a command ran, not where the site
# home lives, and the page must not be failed for it.
HARNESS_PAGE = """# Bench

The benchmark lives outside the checkout.
"""


def test_a_phrase_that_only_names_its_own_subject_is_not_a_claim(tmp_path):
    """The phrase's own nouns are not evidence the sentence is about the site."""
    tree = make_tree(tmp_path, {"docs/bench.md": HARNESS_PAGE})
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "statements=0" in result.stdout, result.stdout


def test_a_real_placement_named_with_the_phrase_noun_is_still_caught(tmp_path):
    """The subject gate must not hide a claim that does place the site."""
    page = "# Mesh\n\nThe site lives outside the checkout.\n"
    tree = make_tree(tmp_path, {"docs/mesh.md": page})
    result = run_check(tree)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "STALE PLACEMENT RULE" in result.stdout


# The adjective "live" is not the verb "lives".  A paragraph that says "the
# live plant" or "a live consumer" and also records where a harness ran
# ("from outside the checkout") states no placement; the gate must not read
# the adjective as its placement verb (rust-plan §10.24 tripped this on
# 2026-11-11, failing CI's gate on a correct page).
ADJECTIVE_LIVE_PAGE = """# Bench

One cold `discovery.sample($SITE)` run on the live plant from outside the
checkout.
"""


def test_the_adjective_live_is_not_read_as_a_placement_verb(tmp_path):
    """Only the verb "lives" names a placement; "live" is an adjective."""
    tree = make_tree(tmp_path, {"docs/bench.md": ADJECTIVE_LIVE_PAGE})
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "statements=0" in result.stdout, result.stdout


# A harness claim whose subject word arrives only inside an inline code span
# and whose placement verb arrives in a later sentence.  This is the shape
# rust-plan §10.200 shipped on 2026-12-20 ("copy/point the build outside the
# checkout ... `home.new` ... Keep only if ..."), and it failed CI's gate
# although the page states no placement.
QUOTED_VALUE_PAGE = """# Bench

Safe trigger: apply the candidate diff and copy/point the build outside the
checkout, then compare against the `home.new` pair. Keep only if `view_digest`
stays the same.
"""


def test_a_subject_word_inside_an_inline_code_span_is_not_a_claim(tmp_path):
    """A quoted file name is a value, not evidence the sentence places the site."""
    tree = make_tree(tmp_path, {"docs/bench.md": QUOTED_VALUE_PAGE})
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "statements=0" in result.stdout, result.stdout


def test_a_placement_inside_an_inline_code_span_is_not_read_as_a_claim(tmp_path):
    """The masking rule cuts both ways: a quoted phrase is not prose either."""
    page = "# Mesh\n\nThe site lives `outside the checkout`.\n"
    tree = make_tree(tmp_path, {"docs/mesh.md": page})
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "statements=0" in result.stdout, result.stdout


def test_the_gate_observes_the_tree_rather_than_asserting_a_result(tmp_path):
    """The observed outcome is read from the tree and reported."""
    tree = make_tree(tmp_path, {"docs/mesh.md": CURRENT_PAGE})
    result = run_check(tree)
    assert "observed inside=accepted" in result.stdout, result.stdout
    assert "outside=refused" in result.stdout, result.stdout


def test_a_page_that_states_nothing_is_not_a_finding(tmp_path):
    """A page about something else is not evidence about this rule."""
    tree = make_tree(tmp_path, {"docs/other.md": "# Other\n\nThe plant is local.\n"})
    result = run_check(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "statements=0" in result.stdout, result.stdout


def test_a_tree_that_cannot_be_exercised_reads_unknown(tmp_path):
    """A tree the command cannot run in reads UNKNOWN, never a pass."""
    tree = tmp_path / "empty"
    tree.mkdir()
    result = run_check(tree)
    assert result.returncode == 3, result.stdout + result.stderr
    assert "UNKNOWN" in result.stdout


def test_the_committed_tree_of_this_repository_runs_what_it_documents():
    """This repository's own shipped book must satisfy the check it ships."""
    result = subprocess.run([sys.executable, str(CHECK), "--home", str(REPO),
                              "--repo", str(REPO)],
                             capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_ci_runs_the_shipped_book_placement_gate():
    """CI must invoke the detector over the committed bytes."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "checks/shipped-book-placement.py" in text, (
        "the shipped-book placement detector is not wired into CI")
    gate_lines = [line for line in text.splitlines()
                  if "checks/shipped-book-placement.py" in line
                  and not line.strip().startswith("#")]
    assert gate_lines, "the placement gate must be an executed step, not a comment"
    gate = " ".join(gate_lines)
    assert "--repo" in gate, (
        "the placement gate must test the committed bytes (--repo), not the "
        "working tree")


def test_ci_gate_runs_before_the_test_suite():
    """The gate must be able to fail the build before anything promotes it."""
    lines = [line.strip()
             for line in WORKFLOW.read_text(encoding="utf-8").splitlines()]
    gate_index = next(i for i, line in enumerate(lines)
                      if "checks/shipped-book-placement.py" in line
                      and not line.startswith("#"))
    suite_index = next(i for i, line in enumerate(lines)
                       if "-m pytest" in line and not line.startswith("#"))
    assert gate_index < suite_index, (
        "the shipped-book placement gate must run before the test suite")

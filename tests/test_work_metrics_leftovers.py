"""Cut wakes hand their uncommitted edits to the shared checkout (work_metrics.cut_leftovers).

A cut wake commits nothing, so ``commits_attributed`` stays empty and its work reads as idle.
A peer that commits the same bytes under its own ``Mishe-Wake`` trailer takes the credit, and a
path nobody commits simply vanishes. The metric names both outcomes from the exact working-tree
digest in ``dirty_end``, which is the only place the cut wake's bytes are recorded.
"""
import hashlib
import os
import subprocess

from mishe_tauftauf import work_metrics as m
from mishe_tauftauf.state_files import write_json

# Fixed dates: the metric compares commit dates, so wall-clock fixtures would race.
BASE, CUT, LATER = 1_700_000_000, 1_700_000_100, 1_700_000_200
EDIT = "cut-wake edit\n"


def _git(repo, *args, when=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e"}
    if when is not None:
        env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True,
                          capture_output=True, text=True).stdout


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("base\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base", when=f"@{BASE} +0000")
    home = repo / "site"
    home.mkdir()
    return repo, home


def _cut_wake(home, key, dirty, kind="hard_cap", ended=CUT):
    write_json(home / "wakes" / f"{key}.work-start.json", dict(wake_key=key, started_at=BASE))
    write_json(home / "wakes" / f"{key}.work.json",
               dict(wake_key=key, role="docs", started_at=BASE, ended_at=ended, evidence_state="KNOWN",
                    cut=dict(kind=kind), dirty_end=dirty))


def _dirty(text=EDIT):
    return {"src/a.py": dict(working=hashlib.sha256(text.encode()).hexdigest())}


def test_peer_commit_of_the_same_bytes_counts_as_kept(tmp_path):
    repo, home = _repo(tmp_path)
    _cut_wake(home, "wake-docs-1", _dirty())
    (repo / "src" / "a.py").write_text(EDIT)
    _git(repo, "commit", "-qam", "peer: land it\n\nMishe-Wake: wake-peer-2\n", when=f"@{LATER} +0000")
    assert m.report(home, start=0, end=LATER + 1000)["cut_leftovers"] == dict(kept=1, lost=[], unknown=[])


def test_edit_no_commit_contains_is_named_lost(tmp_path):
    repo, home = _repo(tmp_path)
    _cut_wake(home, "wake-docs-1", _dirty())
    (repo / "src" / "a.py").write_text("someone else's later rewrite\n")
    _git(repo, "commit", "-qam", "peer: unrelated rewrite\n\nMishe-Wake: wake-peer-2\n", when=f"@{LATER} +0000")
    left = m.report(home, start=0, end=LATER + 1000)["cut_leftovers"]
    assert left["kept"] == 0
    assert [(x["wake_key"], x["path"], x["state"]) for x in left["lost"]] == [
        ("wake-docs-1", "src/a.py", "rewritten-uncommitted")]


def test_uncut_wakes_and_malformed_digests_are_not_counted(tmp_path):
    repo, home = _repo(tmp_path)
    _cut_wake(home, "wake-docs-1", {"src/a.py": dict(working="x" * 64)})
    _cut_wake(home, "wake-docs-2", {"src/a.py": dict(working="short")})
    _cut_wake(home, "wake-docs-3", _dirty(), kind="none")
    # docs-1's digest is well-formed but no commit ever held it: that is a real leftover.
    assert m.report(home, start=0, end=LATER + 1000)["cut_leftovers"] == dict(
        kept=0, lost=[dict(wake_key="wake-docs-1", role="docs", cut="hard_cap", path="src/a.py",
                           state="no-later-commit")], unknown=[])

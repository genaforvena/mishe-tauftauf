"""Bounded retention for /var/tmp keeps the containment guard's probe filesystem small."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "vartmp_retention", Path(__file__).parent.parent / "checks" / "vartmp-retention.py"
)
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 1_798_335_064.0


def entry(path: Path, name: str, mtime: float, protected: bool = False) -> None:
    """Create a file with a given mtime; protected prefixes are never pruned."""
    p = path / name
    p.write_text("x")
    os.utime(p, (mtime, mtime))


def test_nothing_stale_is_ok(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    entry(d, "fresh", NOW - 3600)
    code, lines = mod.prune(d, now=NOW)
    assert code == 0
    assert "nothing stale" in lines[0]


def test_stale_entries_pruned_oldest_first(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    entry(d, "old-a", NOW - 8 * 86400)
    entry(d, "old-b", NOW - 9 * 86400)
    entry(d, "fresh", NOW - 3600)
    code, lines = mod.prune(d, now=NOW, batch=10, deadline_s=60)
    assert code == 0
    assert not (d / "old-a").exists()
    assert not (d / "old-b").exists()
    assert (d / "fresh").exists()
    assert "pruned 2 stale entries" in lines[0]


def test_protected_prefixes_never_removed(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    entry(d, "systemd-private-abc", NOW - 40 * 86400)
    entry(d, "bssh-sessions-1000", NOW - 40 * 86400)
    entry(d, "omp-shell-snapshots-1000", NOW - 40 * 86400)
    entry(d, "stale", NOW - 40 * 86400)
    code, lines = mod.prune(d, now=NOW, batch=10, deadline_s=60)
    assert code == 0
    assert (d / "systemd-private-abc").exists()
    assert (d / "bssh-sessions-1000").exists()
    assert (d / "omp-shell-snapshots-1000").exists()
    assert not (d / "stale").exists()


def test_over_cap_prunes_oldest_regardless_of_age(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    # more than MAX_ENTRIES total, all fresh; distinct mtimes make the oldest known
    for i in range(mod.MAX_ENTRIES + 5):
        entry(d, f"f{i:05d}", NOW - 3600 - i)
    code, lines = mod.prune(d, now=NOW, batch=100, deadline_s=60)
    assert code == 0  # the 5 excess entries were removed; the cap is met
    assert "pruned 5, 2000 remain" in lines[0]
    remaining = [p for p in os.listdir(d) if not p.startswith(".")]
    assert len(remaining) == mod.MAX_ENTRIES
    # only the oldest 5 were removed, not extra fresh entries
    assert not (d / "f02004").exists()
    assert (d / "f00000").exists()


def test_over_cap_batch_cap_returns_2_with_excess_remaining(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    for i in range(mod.MAX_ENTRIES + 5):
        entry(d, f"f{i:05d}", NOW - 3600 - i)
    code, lines = mod.prune(d, now=NOW, batch=3, deadline_s=60)
    assert code == 2  # 5 excess, only 3 removed
    assert "pruned 3, 2002 remain" in lines[0]


def test_batch_and_deadline_cap_return_code_2(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    for i in range(50):
        entry(d, f"stale{i:03d}", NOW - 8 * 86400)
    code, lines = mod.prune(d, now=NOW, batch=10, deadline_s=60)
    assert code == 2
    assert "pruned 10 stale entries" in lines[0]


def test_unreadable_dir_is_unknown(tmp_path):
    missing = tmp_path / "does-not-exist"
    code, lines = mod.prune(missing, now=NOW)
    assert code == 3
    assert "unreadable" in lines[0]


def test_deadline_and_rm_timeout_stay_inside_duty_timeout():
    duties = json.loads((Path(__file__).parent.parent / "duties.json").read_text())
    duty = next(d for d in duties["duties"] if d["name"] == "vartmp-retention")
    # A removal can start just under the deadline and still run for RM_TIMEOUT_S;
    # the worst-case run must finish before the producer timeout kills it.
    assert mod.DEADLINE_S + mod.RM_TIMEOUT_S < duty["timeout"]


def test_deadline_before_first_removal_is_red_not_ok(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    for i in range(3):
        entry(d, f"stale{i}", NOW - 8 * 86400)
    code, lines = mod.prune(d, now=NOW, batch=5, deadline_s=0, max_entries=1)
    assert code == 2
    assert "pruned 0, 3 remain" in lines[0]


def test_failed_removals_are_red_not_ok(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    for i in range(3):
        entry(d, f"stale{i}", NOW - 8 * 86400)
    code, lines = mod.prune(
        d, now=NOW, batch=5, deadline_s=45, max_entries=1, remove=lambda path: False
    )
    assert code == 2
    assert "pruned 0, 3 remain" in lines[0]


def test_vanished_file_counts_as_removed(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    gone = d / "gone"
    assert mod._remove(gone) is True


def test_directory_rm_nonzero_exit_is_not_counted_pruned(tmp_path, monkeypatch):
    d = tmp_path / "tmp"
    d.mkdir()
    victim = d / "tree"
    victim.mkdir()
    (victim / "f").write_text("x")
    os.utime(victim, (NOW - 8 * 86400, NOW - 8 * 86400))

    class Failed:
        returncode = 1

    monkeypatch.setattr(mod.subprocess, "run", lambda *args, **kwargs: Failed())
    code, lines = mod.prune(d, now=NOW, batch=5, deadline_s=45, max_entries=0)
    assert code == 2
    assert "pruned 0, 1 remain" in lines[0]
    assert victim.exists()

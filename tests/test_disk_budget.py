"""disk-budget: observe root/scratch free space and owned bytes; reclaim only unreferenced releases."""
import json
import os
from collections import namedtuple
from types import SimpleNamespace

import pytest

from mishe_tauftauf import disk_budget, release_retention

Usage = namedtuple("Usage", "total used free")
GIB = disk_budget.GIB


def _setup(monkeypatch, tmp_path, root_free=100, scratch_free=100, owned=10, releases=1):
    monkeypatch.setattr(disk_budget.shutil, "disk_usage",
                        lambda p: Usage(0, 0, (root_free if p == "/" else scratch_free) * GIB))
    home = tmp_path / "repo" / "site"
    home.mkdir(parents=True)
    sizes = {str(home.parent): owned * GIB, str(home / "releases"): releases * GIB}
    (home / "releases").mkdir()
    monkeypatch.setattr(disk_budget, "_tree_bytes", lambda path, timeout=0: sizes[str(path)])
    return home


def test_green_within_limits(tmp_path, monkeypatch):
    home = _setup(monkeypatch, tmp_path)
    value, reason = disk_budget.read(home, now=1000.0)
    assert value == "GREEN" and "root_free=100GiB" in reason



def test_one_pool_is_named_when_scratch_shares_root(tmp_path, monkeypatch):
    home = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(disk_budget, "_same_filesystem", lambda a, b: True)
    value, reason = disk_budget.read(home, now=1000.0)
    assert value == "GREEN" and "shares the root filesystem" in reason


def test_same_filesystem_reads_devices_not_names(tmp_path):
    child = tmp_path / "child"
    child.mkdir()
    assert disk_budget._same_filesystem(str(tmp_path), str(child))
    assert not disk_budget._same_filesystem(str(tmp_path), "/nonexistent-path")



@pytest.mark.parametrize("kw,needle", [
    ({"root_free": 25}, "root free 25 GiB"),
    ({"scratch_free": 5}, "free 5 GiB"),
    ({"owned": 70}, "owned 70 GiB"),
    ({"releases": 3}, "releases 3.0 GiB"),
])
def test_red_names_the_limit_crossed(tmp_path, monkeypatch, kw, needle):
    home = _setup(monkeypatch, tmp_path, **kw)
    value, reason = disk_budget.read(home, now=1000.0)
    assert value == "RED" and needle in reason


def test_unreadable_size_raises_not_green(tmp_path, monkeypatch):
    home = _setup(monkeypatch, tmp_path)
    def boom(path, timeout=0):
        raise OSError("du failed")
    monkeypatch.setattr(disk_budget, "_tree_bytes", boom)
    with pytest.raises(OSError):
        disk_budget.read(home, now=1000.0)


def test_scan_is_cached(tmp_path, monkeypatch):
    home = _setup(monkeypatch, tmp_path)
    disk_budget.read(home, now=1000.0)
    monkeypatch.setattr(disk_budget, "_tree_bytes", lambda *a, **k: pytest.fail("rescanned inside ttl"))
    disk_budget.read(home, now=1000.0 + 60)


def test_prune_keeps_live_current_and_newest(tmp_path, monkeypatch):
    home = tmp_path / "site"
    names = [f"{i:040x}" for i in range(1, 13)]
    for i, name in enumerate(names):
        wt = home / "releases" / name
        wt.mkdir(parents=True)
        (wt / ".git").write_text("gitdir: x")
        os.utime(wt, (1000 + i, 1000 + i))
    (home / "runtime").mkdir()
    (home / "runtime" / "current").symlink_to(home / "releases" / names[0])  # oldest, pinned by the symlink
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: {names[1]})
    gone = []
    removed = disk_budget.prune_releases(home, keep=3, remove=lambda p: gone.append(p.name) or True)
    assert names[0] not in removed and names[1] not in removed
    assert not set(names[-3:]) & set(removed)  # newest 3 kept
    assert sorted(removed) == sorted(names[2:9])


def test_prune_does_nothing_without_a_readable_moving_pin(tmp_path, monkeypatch):
    home = tmp_path / "site"
    wt = home / "releases" / ("a" * 40)
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: x")
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())
    assert disk_budget.prune_releases(home, keep=0, remove=lambda p: True) == []


def _unreferenced_site(tmp_path):
    home = tmp_path / "site"
    names = [f"{i:040x}" for i in range(1, 6)]
    for i, name in enumerate(names):
        wt = home / "releases" / name
        wt.mkdir(parents=True)
        (wt / ".git").write_text("gitdir: x")
        os.utime(wt, (1000 + i, 1000 + i))
    (home / "runtime").mkdir()
    (home / "runtime" / "current").symlink_to(home / "releases" / names[-1])
    return home, names


def test_prune_reclaims_nothing_without_a_readable_linked_site_registry(tmp_path, monkeypatch):
    home, names = _unreferenced_site(tmp_path)
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())
    assert disk_budget.prune_releases(home, keep=0, remove=lambda p: True) == []
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text("{not json")
    assert disk_budget.prune_releases(home, keep=0, remove=lambda p: True) == []
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 2, "sites": []}))
    assert disk_budget.prune_releases(home, keep=0, remove=lambda p: True) == []


def test_prune_passes_linked_site_rows_so_their_pins_stay_protected(tmp_path, monkeypatch):
    home, names = _unreferenced_site(tmp_path)
    (home / "health").mkdir()
    rows = [{"session": "other", "home": str(home), "sha": names[0], "observed_sha": names[1]}]
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": rows}))
    seen = {}

    def live(h, **k):
        seen.update(k)
        return set()

    monkeypatch.setattr(release_retention, "live_release_names", live)
    removed = disk_budget.prune_releases(home, keep=0, remove=lambda p: True)
    assert seen["registry_rows"] == rows
    assert removed  # the registry being readable does not stop the reclaim itself


def test_prune_keeps_release_trees_with_pending_reviews(tmp_path, monkeypatch):
    home, names = _unreferenced_site(tmp_path)
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    reviews = home / "work" / "releases"
    reviews.mkdir(parents=True)
    (reviews / "pending.json").write_text(json.dumps({
        "sha": names[0], "source": str(home / "releases" / names[0]),
        "phase": "delivered", "review_pending": True,
    }))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())

    removed = disk_budget.prune_releases(home, keep=0, remove=lambda p: True)

    assert names[0] not in removed


def test_prune_reclaims_a_spent_review_ladder_source(tmp_path, monkeypatch):
    # A delivered release whose retry ladder is exhausted keeps review_pending
    # true with no unit armed; holding its worktree forever only strands the
    # reclaim (15 such releases sat unreviewable after their trees were pruned,
    # 2026-12-01), so the prune must not protect it.
    home, names = _unreferenced_site(tmp_path)
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    reviews = home / "work" / "releases"
    reviews.mkdir(parents=True)
    (reviews / "spent.json").write_text(json.dumps({
        "sha": names[0], "source": str(home / "releases" / names[0]),
        "phase": "delivered", "review_pending": True, "review_retry_state": "exhausted",
    }))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())

    removed = disk_budget.prune_releases(home, keep=0, remove=lambda p: True)

    assert names[0] in removed


def test_prune_reclaims_a_payment_blocked_review_source(tmp_path, monkeypatch):
    # A delivered release blocked on payment has no retry rung armed, so its
    # worktree can never be read again until a later merge re-arms it (which
    # re-reads the record, not the held tree); holding it only strands the
    # reclaim (66 such releases held 58 trees, ~2.3 GiB, 2026-12-03).
    home, names = _unreferenced_site(tmp_path)
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    reviews = home / "work" / "releases"
    reviews.mkdir(parents=True)
    (reviews / "blocked.json").write_text(json.dumps({
        "sha": names[0], "source": str(home / "releases" / names[0]),
        "phase": "delivered", "review_pending": True, "review_retry_state": "blocked: payment",
    }))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())

    removed = disk_budget.prune_releases(home, keep=0, remove=lambda p: True)

    assert names[0] in removed


@pytest.mark.parametrize("extra", [
    {"review_retry_state": "blocked: oversize"},
    {"review_error": "complete review request exceeds 1750000-byte budget "
                     "after optional context removal; split the release"},
])
def test_prune_reclaims_an_oversize_review_source(tmp_path, monkeypatch, extra):
    # An over-budget review request fails identically on every rung; the retry
    # scheduler marks it "blocked: oversize" and arms nothing, so its worktree
    # can never be read again (2026-12-15: 87 trees held 3.5 GiB, two oversize).
    # An error not yet marked must not strand the reclaim either.
    home, names = _unreferenced_site(tmp_path)
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    reviews = home / "work" / "releases"
    reviews.mkdir(parents=True)
    (reviews / "oversize.json").write_text(json.dumps({
        "sha": names[0], "source": str(home / "releases" / names[0]),
        "phase": "delivered", "review_pending": True, **extra,
    }))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())

    removed = disk_budget.prune_releases(home, keep=0, remove=lambda p: True)

    assert names[0] in removed


def test_prune_fails_closed_on_pending_review_without_source(tmp_path, monkeypatch):
    home, _ = _unreferenced_site(tmp_path)
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    reviews = home / "work" / "releases"
    reviews.mkdir(parents=True)
    (reviews / "pending.json").write_text(json.dumps({"phase": "delivered", "review_pending": True}))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())

    with pytest.raises(ValueError, match="pending-review source is missing"):
        disk_budget.prune_releases(home, keep=0, remove=lambda p: True)


def test_prune_does_not_retain_a_failed_pre_delivery_check(tmp_path, monkeypatch):
    home, names = _unreferenced_site(tmp_path)
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    reviews = home / "work" / "releases"
    reviews.mkdir(parents=True)
    (reviews / "failed-check.json").write_text(json.dumps({
        "sha": names[0], "source": str(home / "releases" / names[0]),
        "phase": "check-failed", "review_pending": True,
    }))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())

    removed = disk_budget.prune_releases(home, keep=0, remove=lambda p: True)

    assert names[0] in removed


def test_prune_skips_refused_dirty_worktrees_and_still_reaches_the_batch(tmp_path, monkeypatch):
    # Regression 2026-11-24: refused (dirty) worktrees sat in the oldest-40 slice every run, so
    # the reclaim stalled near 29 per batch. Refusals are skipped and the batch is filled past them.
    home = tmp_path / "site"
    names = [f"{i:040x}" for i in range(1, 25)]
    for i, name in enumerate(names):
        wt = home / "releases" / name
        wt.mkdir(parents=True)
        (wt / ".git").write_text("gitdir: x")
        os.utime(wt, (1000 + i, 1000 + i))
    (home / "runtime").mkdir()
    (home / "runtime" / "current").symlink_to(home / "releases" / names[-1])
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())
    dirty = set(names[:5])  # the five oldest refuse removal
    removed = disk_budget.prune_releases(home, keep=2, batch=6,
                                         remove=lambda p: p.name not in dirty)
    assert len(removed) == 6
    assert not set(removed) & dirty
    assert removed == names[5:11]  # oldest clean ones, oldest first


def test_run_prunes_below_byte_ceiling_and_rescans_once(tmp_path, monkeypatch):
    home = _setup(monkeypatch, tmp_path, releases=1)  # 1 GiB, below the 2 GiB alarm
    names = [f"{i:040x}" for i in range(1, 13)]
    for i, name in enumerate(names):
        wt = home / "releases" / name
        wt.mkdir(parents=True)
        (wt / ".git").write_text("gitdir: x")
        os.utime(wt, (1000 + i, 1000 + i))
    (home / "runtime").mkdir()
    (home / "runtime" / "current").symlink_to(home / "releases" / names[0])  # pinned, oldest
    (home / "health").mkdir()
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: {names[1]})
    removed = []
    monkeypatch.setattr(disk_budget.subprocess, "run",
                        lambda *a, **k: removed.append(a[0][-1]) or SimpleNamespace(returncode=0))
    scans = []
    sized = disk_budget._tree_bytes
    monkeypatch.setattr(disk_budget, "_tree_bytes",
                        lambda p, timeout=0: scans.append(str(p)) or sized(p, timeout))
    value, reason = disk_budget.run(home, now=1000.0)
    assert value == "GREEN" and "pruned 2 releases" in reason
    assert removed == [str(home / "releases" / n) for n in names[2:4]]
    assert len(scans) == 2  # one fresh scan after the prune, not scan-prune-rescan
    assert json.loads((home / "samples" / "disk-budget.json").read_text())["at"] == 1000.0

def test_red_names_dirty_spares_when_prune_cannot_remove_them(tmp_path, monkeypatch):
    # All spare releases dirty (2026-12-12: 13/13 spares refused, RED claimed
    # "pruned beyond keep=8" so the disposition kept renewing blind). read()
    # must name the dirty block, not the prune that never happened.
    home, names = _unreferenced_site(tmp_path)
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())
    (home / "health").mkdir(exist_ok=True)
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    dirty = names[0]
    monkeypatch.setattr(disk_budget, "spare_releases",
                         lambda h: ([home / "releases" / dirty], [home / "releases" / dirty]))
    monkeypatch.setattr(disk_budget.shutil, "disk_usage",
                        lambda p: Usage(total=0, used=0, free=100 * GIB))
    (home / "samples").mkdir(exist_ok=True)
    (home / "samples" / "disk-budget.json").write_text(
        json.dumps({"at": 1000.0, "owned": 10 * GIB, "releases": 3 * GIB}))
    value, reason = disk_budget.read(home, now=1000.0)
    assert value == "RED"
    assert "1 dirty spare release(s) beyond keep=8" in reason

def test_red_names_review_held_releases_when_no_spare_is_dirty(tmp_path, monkeypatch):
    # 2026-12-12: releases sat over the 2 GiB alarm with every spare discardable but
    # 44 trees held for pending reviews whose retry rungs were days out. read() said
    # "pruned beyond keep=8" as if nothing blocked the reclaim, so the RED reason
    # pointed at no owner. It must name the review hold.
    home, names = _unreferenced_site(tmp_path)
    monkeypatch.setattr(release_retention, "live_release_names", lambda h, **k: set())
    (home / "health").mkdir(exist_ok=True)
    (home / "health" / "linked-sites.json").write_text(json.dumps({"version": 1, "sites": []}))
    reviews = home / "work" / "releases"
    reviews.mkdir(parents=True)
    (reviews / "held.json").write_text(json.dumps({
        "sha": names[0], "source": str(home / "releases" / names[0]),
        "phase": "delivered", "review_pending": True,
    }))
    monkeypatch.setattr(disk_budget, "spare_releases", lambda h: ([], []))
    monkeypatch.setattr(disk_budget.shutil, "disk_usage",
                        lambda p: Usage(total=0, used=0, free=100 * GIB))
    (home / "samples").mkdir(exist_ok=True)
    (home / "samples" / "disk-budget.json").write_text(
        json.dumps({"at": 1000.0, "owned": 10 * GIB, "releases": 3 * GIB}))
    value, reason = disk_budget.read(home, now=1000.0)
    assert value == "RED"
    assert "1 release(s) held for an asynchronous review" in reason
    assert "pruned beyond keep=8" not in reason


def test_held_release_names_is_empty_when_the_ledger_is_unreadable(tmp_path):
    # The prune protects nothing from a partial ledger; the reason must not claim a hold either.
    home, _ = _unreferenced_site(tmp_path)
    (home / "work" / "releases").mkdir(parents=True)
    (home / "work" / "releases" / "torn.json").write_text("{not json")
    assert disk_budget.held_release_names(home) == set()

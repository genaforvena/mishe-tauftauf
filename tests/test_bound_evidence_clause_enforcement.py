"""The write-once clause must be present and must survive a replacement.

A bound file the clause made read-only is replaced by the plant's own
atomic-write path, so the mode is gone and the digest no longer matches.
This suite measures the three answers the check must give without a second
decoder.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CHECK = REPO / "checks" / "bound-evidence-clause-enforcement.py"
PACKAGE = "mishe_tauftauf"

# Reuse the real wall.py bytes so a synthetic root can actually publish.
WALL_SOURCE = (REPO / "src" / PACKAGE / "wall.py").read_text(encoding="utf-8")
# The publication's own chmod is replaced, not every chmod in the module: the
# store chmods its copy and that is not the clause.
NO_CLAUSE_WALL = WALL_SOURCE.replace(
    "        os.chmod(evidence, original_mode & ~0o222)\n", "        pass\n").replace(
    "                os.chmod(evidence, original_mode)\n", "                pass\n")
# A writer that still chmods the evidence but no longer keeps the bytes it binds.
NO_STORE_WALL = WALL_SOURCE.replace(
    "        _preserve_bound_bytes(home, digest, data)\n", "")
assert "os.chmod(evidence, original_mode" not in NO_CLAUSE_WALL
assert "_preserve_bound_bytes(home, digest, data)" not in NO_STORE_WALL


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_root(base: Path, name: str, wall_source: str) -> Path:
    root = base / name
    (root / PACKAGE).mkdir(parents=True, exist_ok=True)
    # Copy the whole real package, subpackages included: the wall import chain
    # reaches core/ (via discovery -> replacement_readings -> plant_tmux), and a
    # pinned release root always carries it.
    for item in (REPO / "src" / PACKAGE).rglob("*.py"):
        if "__pycache__" in item.parts:
            continue
        target = root / PACKAGE / item.relative_to(REPO / "src" / PACKAGE)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(item, target)
    # Overwrite wall.py with the desired variant.
    (root / PACKAGE / "wall.py").write_text(wall_source, encoding="utf-8")
    return root


def _make_site(base: Path, pin: Path | None = None, cli: Path | None = None,
               declared: dict[Path, str] | None = None) -> Path:
    home = base / "site"
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(exist_ok=True)
    (home / "health").mkdir(exist_ok=True)
    (home / "minds").mkdir(exist_ok=True)
    (home / "bin").mkdir(exist_ok=True)
    (home / "charters").mkdir(exist_ok=True)
    (home / "chat.log").write_text("", encoding="utf-8")
    (home / "coordination-mode.json").write_text(json.dumps({"mode": "wall"}), encoding="utf-8")
    if pin is not None:
        (home / "health" / "runtime-release.json").write_text(
            json.dumps({"source": str(pin)}), encoding="utf-8")
    if declared is not None:
        units = {unit: {"root": str(root)} for root, unit in declared.items()}
        (home / "health" / "declared-roots.json").write_text(
            json.dumps({"units": units}), encoding="utf-8")
    if cli is not None:
        script = home / "bin" / "mishe-tauftauf"
        script.write_text('#!/bin/sh\nexport PYTHONPATH="%s"\nexec python3 "$@"\n' % cli, encoding="utf-8")
        script.chmod(0o755)
    return home


def _write_record(home: Path, name: str, target: Path, sha: str) -> None:
    record = {
        "version": 1,
        "kind": "wall-outcome",
        "payload": {
            "role": "inference-research",
            "kind": "accepted",
            "text": "a contribution",
            "evidence": {"path": str(target), "sha256": sha},
        },
    }
    (home / "records" / name).write_text(json.dumps(record), encoding="utf-8")


def _run(home: Path, repo: Path | None = None, *extra: str) -> subprocess.CompletedProcess:
    args = [sys.executable, str(CHECK), "--home", str(home)]
    if repo is not None:
        args += ["--repo", str(repo)]
    return subprocess.run(args, capture_output=True, text=True, timeout=180)


def test_carries_clause_reads_text_not_import(tmp_path):
    """The measurement survives a refactored helper signature."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("clause_check", str(CHECK))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[attr-defined]
    good = tmp_path / "good"
    bad = tmp_path / "bad"
    _make_root(tmp_path, "good", WALL_SOURCE)
    _make_root(tmp_path, "bad", NO_CLAUSE_WALL)
    assert mod.carries_clause(good) is True
    assert mod.carries_clause(bad) is False
    # The store's own chmod is not the clause: with the publication's chmod
    # removed, the module still contains os.chmod in the store helper.
    assert "os.chmod" in NO_CLAUSE_WALL
    # Must not import the plant.
    assert "import mishe_tauftauf" not in CHECK.read_text(encoding="utf-8")


def test_standing_loss_splits_defeated_from_never_applied(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("clause_check2", str(CHECK))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[attr-defined]
    home = tmp_path / "home"
    home.mkdir()
    (home / "records").mkdir()
    # Intact row
    intact = home / "artifacts" / "intact.md"
    intact.parent.mkdir(parents=True)
    intact.write_text("same\n", encoding="utf-8")
    os.chmod(intact, 0o444)
    _write_record(home, "a.json", intact, _digest(intact))
    # Lost writable (never chmod'd)
    writable = home / "writable.md"
    writable.write_text("original\n", encoding="utf-8")
    os.chmod(writable, 0o664)
    _write_record(home, "b.json", writable, hashlib.sha256(b"original\n").hexdigest())
    writable.write_text("changed\n", encoding="utf-8")
    os.chmod(writable, 0o664)
    # Lost read-only (clause defeated: file is 0444 yet digest differs)
    defeated = home / "defeated.md"
    defeated.write_text("original\n", encoding="utf-8")
    os.chmod(defeated, 0o444)
    _write_record(home, "c.json", defeated, hashlib.sha256(b"original\n").hexdigest())
    # Re-create as new inode with same 0444 mode but different bytes (chmod reapplied)
    defeated.unlink()
    defeated.write_text("replaced\n", encoding="utf-8")
    os.chmod(defeated, 0o444)
    # Missing
    _write_record(home, "d.json", home / "missing.md", "0" * 64)
    loss = mod.standing_loss(home, since=None)
    assert loss["decided"] is True
    assert loss["total"] == 3  # intact + 2 lost existing
    assert loss["lost_writable"] == 1
    assert loss["lost_readonly"] == 1
    assert loss["missing"] == 1


def test_standing_loss_says_whether_the_store_still_holds_the_bytes(tmp_path):
    """A lost row is drift over held bytes only when the store has its digest."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("clause_check_held", str(CHECK))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[attr-defined]
    home = tmp_path / "home"
    (home / "records").mkdir(parents=True)
    (home / "bound-bytes").mkdir()

    def store(digest: str, data: bytes) -> None:
        (home / "bound-bytes" / digest).write_bytes(data)

    original = b"original\n"
    bound = hashlib.sha256(original).hexdigest()
    store(bound, original)

    # Lost writable, its bytes held by the store.
    writable = home / "writable.md"
    writable.write_text("changed\n", encoding="utf-8")
    os.chmod(writable, 0o664)
    _write_record(home, "a.json", writable, bound)
    # Lost read-only, no copy and no store entry.
    defeated = home / "defeated.md"
    defeated.write_text("replaced\n", encoding="utf-8")
    os.chmod(defeated, 0o444)
    _write_record(home, "b.json", defeated, hashlib.sha256(b"never kept\n").hexdigest())
    # Missing path, its bytes held by the store.
    _write_record(home, "c.json", home / "missing.md", bound)

    loss = mod.standing_loss(home, since=None, copy_since=0)
    assert loss["decided"] is True
    assert (loss["lost_writable"], loss["lost_readonly"], loss["missing"]) == (1, 1, 1)
    assert loss["held"] == 2
    assert loss["unheld_after_store"] == 1
    assert loss["unheld_pre_store"] == 0
    # The same rows read as UNKNOWN when they predate the store.
    early = mod.standing_loss(home, since=None, copy_since=time.time() + 3600)
    assert early["held"] == 2
    assert early["unheld_pre_store"] == 1
    assert early["unheld_after_store"] == 0


def test_probe_shows_clause_defeated_by_replace(tmp_path):
    """Publish through a real root, then replace — the mode is gone, the copy held."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("clause_check3", str(CHECK))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[attr-defined]
    # Use a copy of the real package so _publish can run.
    root = _make_root(tmp_path, "probe-root", WALL_SOURCE)
    result = mod.probe_root(root)
    assert result.get("decided") is True, result
    assert result["clause_applied"] is True
    assert result["read_only_survived"] is False
    assert result["bytes_survived"] is False
    # The clause strips the write bits from whatever mode the writer gave (umask-dependent).
    assert result["mode_after_publish"] == result["mode_before"] & ~0o222
    # Replacement creates a fresh inode with the writer's default mode
    # (umask-dependent: 0o644 with 022, 0o664 with 002). The invariant
    # is that the read-only mode does not survive, not the exact bits.
    assert result["mode_after_replace"] & 0o222 != 0, oct(result["mode_after_replace"])
    # The mode is not a property of the bytes, but the bytes are held: the store
    # keeps one copy per digest at publication, so the loss is recoverable.
    assert result["bytes_kept"] is True


def test_absent_root_is_a_failure(tmp_path):
    home = _make_site(tmp_path, pin=_make_root(tmp_path, "pin-good", WALL_SOURCE),
                      cli=_make_root(tmp_path, "cli-bad", NO_CLAUSE_WALL))
    # Declare an old overlay that lacks the clause — live set includes it.
    bad = tmp_path / "bad-overlay" / PACKAGE
    bad_root = _make_root(tmp_path, "bad-overlay", NO_CLAUSE_WALL)
    # Wire it as declared via site file.
    (home / "health" / "declared-roots.json").write_text(
        json.dumps({"units": {"mishe-self-development-current-initiative-watch.service": {"root": str(bad_root)}}}),
        encoding="utf-8")
    result = _run(home, REPO)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "DOES NOT CARRY the clause" in result.stdout
    assert str(bad_root) in result.stdout


def test_standing_loss_is_decided_when_the_clause_commit_is_unreadable(tmp_path):
    """A fresh clone has no 3c22087 (unreachable from every ref): the recorded date decides."""
    pin = _make_root(tmp_path, "pin-date", WALL_SOURCE)
    home = _make_site(tmp_path, pin=pin, cli=pin)
    target = home / "artifacts" / "kept.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("kept\n", encoding="utf-8")
    _write_record(home, "r.json", target, _digest(target))
    not_a_repo = tmp_path / "not-a-repo"
    not_a_repo.mkdir()
    # The fallback is about Git evidence, not another plant's host-wide process
    # table. Drive the real subprocess with only this fixture's live root so a
    # delivery worker cannot starve every probe of its tape binaries.
    driver = tmp_path / "check_date_fallback.py"
    driver.write_text(
        "import importlib.util\n"
        "import sys\n"
        "spec = importlib.util.spec_from_file_location('clause_check_date_fallback', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "mod.live_roots = lambda: {mod.Path(sys.argv[2]): 1}\n"
        "sys.exit(mod.main(['--home', sys.argv[3], '--repo', sys.argv[4]]))\n",
        encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(driver), str(CHECK), str(pin), str(home), str(not_a_repo)],
        capture_output=True, text=True, timeout=180)
    output = result.stdout
    assert result.returncode == 0, output + result.stderr
    assert "standing loss since the clause" in output
    assert "clause commit 3c22087 could not be read" not in output
    assert "recorded 2026-10-06T16:22:11Z" in output


def test_recorded_clause_date_matches_the_commit_when_readable():
    """The literal is the frozen commit date, not a second guess."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("clause_check_date", str(CHECK))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[attr-defined]
    actual = mod.commit_time(REPO, mod.CLAUSE_COMMIT)
    if actual is None:
        pytest.skip("3c22087 is absent from this clone, as it is in CI")
    assert actual == mod.CLAUSE_DATE


def test_mode_loss_alone_is_not_a_failure_when_the_bytes_are_kept(tmp_path):
    # The mode does not survive a replace (a design fact), but a root that keeps
    # the bound bytes answers the question the clause rests on.
    pin = _make_root(tmp_path, "pin-good2", WALL_SOURCE)
    home = _make_site(tmp_path, pin=pin, cli=pin)
    result = _run(home, REPO)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "the mode does not survive" in result.stdout
    assert "bytes kept     : yes" in result.stdout


def test_a_publication_root_that_keeps_no_bytes_is_a_failure(tmp_path):
    """A pin root whose writer drops the store cannot answer for its own bindings."""
    pin = _make_root(tmp_path, "pin-no-store", NO_STORE_WALL)
    home = _make_site(tmp_path, pin=pin, cli=pin)
    result = _run(home, REPO)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "predates the store" in result.stdout
    assert "bytes kept     : no" in result.stdout


def test_check_reads_published_artifacts_only(tmp_path):
    source = CHECK.read_text(encoding="utf-8")
    assert "import mishe_tauftauf" not in source
    assert "from mishe_tauftauf" not in source
    # The only chat.log in the check is the transient disposable-home probe
    # fixture in /tmp, never the site home's tape. Keep the site-home
    # reader limited to records.
    assert source.count("chat.log") <= 2
    assert "records" in source


def test_check_writes_nothing_into_the_site(tmp_path):
    pin = _make_root(tmp_path, "pin-write", WALL_SOURCE)
    home = _make_site(tmp_path, pin=pin, cli=pin)
    # One intact record so standing_loss has something to read.
    target = home / "artifacts" / "note.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("hello\n", encoding="utf-8")
    os.chmod(target, 0o444)
    _write_record(home, "r.json", target, _digest(target))
    before = sorted(str(p.relative_to(home)) for p in home.rglob("*"))
    _run(home, REPO)
    after = sorted(str(p.relative_to(home)) for p in home.rglob("*"))
    assert before == after


def test_no_publishable_root_is_unknown(tmp_path, monkeypatch):
    """UNKNOWN when nothing can publish — isolated from the host's live roots."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("clause_check_unknown", str(CHECK))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[attr-defined]
    # Host has live roots, so subprocess would never be UNKNOWN. Patch
    # live_roots so candidate_roots is empty for an empty site.
    monkeypatch.setattr(mod, "live_roots", lambda: {})
    home = tmp_path / "empty-site"
    home.mkdir()
    (home / "records").mkdir()
    assert mod.candidate_roots(home) == {}
    rc = mod.main(["--home", str(home), "--repo", str(REPO)])
    assert rc == 3


def _load_check():
    import importlib.util
    spec = importlib.util.spec_from_file_location("bound_check_under_test", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_record_scan_cache_follows_record_changes(tmp_path, monkeypatch):
    """The cached scan reads a record again only when its size or mtime changes."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    home = tmp_path / "site"
    (home / "records").mkdir(parents=True)
    target = tmp_path / "bound.txt"
    target.write_text("bytes", encoding="utf-8")
    _write_record(home, "a.json", target, _digest(target))
    (home / "records" / "b.json").write_text(json.dumps({"kind": "other"}), encoding="utf-8")
    check = _load_check()
    first = check._wall_outcome_rows(home, home / "records")
    assert [(p, d) for _, p, d in first] == [(str(target), _digest(target))]
    assert check._record_cache_path(home).is_file()
    # A changed record is read again and its new digest is seen. The digest
    # swap keeps the size, so the mtime is moved explicitly: two writes within
    # one filesystem timestamp tick would otherwise share a cache signature.
    record = home / "records" / "a.json"
    before = record.stat().st_mtime_ns
    _write_record(home, "a.json", target, "0" * 64)
    os.utime(record, ns=(before + 2_000_000_000, before + 2_000_000_000))
    second = check._wall_outcome_rows(home, home / "records")
    assert [(p, d) for _, p, d in second] == [(str(target), "0" * 64)]
    # A corrupt cache is ignored, not trusted.
    check._record_cache_path(home).write_text("not json", encoding="utf-8")
    third = check._wall_outcome_rows(home, home / "records")
    assert [(p, d) for _, p, d in third] == [(str(target), "0" * 64)]


def test_store_live_time_is_the_first_delivered_release_not_the_commit(tmp_path):
    """Rows published before the pin moved to the store are not lost bytes."""
    mod = _load_check()
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
            check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-qm", "base")
    base_sha = git("rev-parse", "HEAD")
    (repo / "a.txt").write_text("store\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-qm", "store")
    store_sha = git("rev-parse", "HEAD")
    (repo / "a.txt").write_text("after\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-qm", "after")
    after_sha = git("rev-parse", "HEAD")
    commit_ts = mod.commit_time(repo, store_sha)
    assert commit_ts is not None
    home = tmp_path / "home"
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    # A record before the store landed is not its live time, and one whose
    # commit does not contain the store is not either.
    for sha, stamp, delivered in (
            (after_sha, commit_ts - 3600, commit_ts - 1800),
            (base_sha, commit_ts + 60, commit_ts + 600),
            (after_sha, commit_ts + 120, commit_ts + 3600)):
        (releases / ("%s-%d.json" % (sha, int(stamp * 1e9)))).write_text(
            json.dumps({"sha": sha, "delivered_at": delivered}), encoding="utf-8")
    assert mod.store_live_time(home, repo, store_sha) == commit_ts + 3600
    # No delivered record can date the store: UNKNOWN, never the commit time.
    empty = tmp_path / "empty-home"
    (empty / "work" / "releases").mkdir(parents=True)
    assert mod.store_live_time(empty, repo, store_sha) is None

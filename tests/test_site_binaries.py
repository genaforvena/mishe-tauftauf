"""Tests for refreshing non-component Rust installs on pin delivery (plan 10.360)."""
import hashlib
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

from mishe_tauftauf import site_binaries


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo), *args], check=check,
                          capture_output=True, text=True).stdout.strip()


def _init_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@example.invalid")
    return repo


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(repo, message):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _linked_tree(tmp_path):
    """A repo where mishe-role-view path-depends on mishe-records; A before a records edit, B after."""
    repo = _init_repo(tmp_path)
    _write(repo / "rust" / "mishe-records" / "Cargo.toml", '[package]\nname = "mishe-records"\n')
    _write(repo / "rust" / "mishe-records" / "src" / "lib.rs", "pub fn f() {}\n")
    _write(repo / "rust" / "mishe-role-view" / "Cargo.toml",
           '[package]\nname = "mishe-role-view"\n'
           '[dependencies]\nmishe-records = { path = "../mishe-records" }\n')
    _write(repo / "rust" / "mishe-role-view" / "src" / "main.rs", "fn main() {}\n")
    _write(repo / "docs" / "page.md", "a\n")
    old = _commit(repo, "A")
    _write(repo / "rust" / "mishe-records" / "src" / "lib.rs", "pub fn g() {}\n")
    new = _commit(repo, "B records change")
    return repo, old, new


def _install(home, binary, source_commit, body):
    bindir = home / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    (bindir / binary).write_bytes(body)
    (bindir / f"{binary}.install.json").write_text(json.dumps({
        "binary": binary,
        "sha256": _sha(body),
        "source_commit": source_commit,
        "source_dirty": False,
        "installed_by": "tools/install-rust-binaries.sh",
    }), encoding="utf-8")


def _cache_binary(cache, crate, binary, body=None):
    path = cache / crate / "release" / binary
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body if body is not None else b"\x7fELF" + binary.encode() + b"-release")
    return path


def test_changed_path_dependency_refreshes_install_atomically_with_backups(tmp_path):
    repo, old, new = _linked_tree(tmp_path)
    site = tmp_path / "site"
    cache = tmp_path / "cache"
    old_bytes = b"\x7fELF-old-role-view"
    _install(site, "mishe-role-view", old, old_bytes)
    new_bytes = b"\x7fELF-new-role-view"
    _cache_binary(cache, "mishe-role-view", "mishe-role-view", new_bytes)

    entries = site_binaries.refresh_dependents(site, repo, new, cache=cache)

    assert [e["binary"] for e in entries] == ["mishe-role-view"]
    entry = entries[0]
    assert entry["installed_commit"] == old
    assert entry["before_sha256"] == _sha(old_bytes)
    assert entry["after_sha256"] == _sha(new_bytes)
    assert (site / "bin" / "mishe-role-view").read_bytes() == new_bytes
    record = json.loads((site / "bin" / "mishe-role-view.install.json").read_text())
    assert record["binary"] == "mishe-role-view"
    assert record["sha256"] == _sha(new_bytes)
    assert record["source_commit"] == new
    assert record["source_dirty"] is False
    assert record["installed_by"] == "release promote"
    assert (site / "bin" / entry["backup"]).read_bytes() == old_bytes
    assert entry["backup"].startswith("mishe-role-view.prev-")
    assert entry["record_backup"].startswith("mishe-role-view.install.json.prev-")
    assert json.loads((site / "bin" / entry["record_backup"]).read_text())["source_commit"] == old


def test_unchanged_source_and_missing_records_are_skipped(tmp_path):
    repo, old, new = _linked_tree(tmp_path)
    site = tmp_path / "site"
    cache = tmp_path / "cache"
    _cache_binary(cache, "mishe-role-view", "mishe-role-view")
    _cache_binary(cache, "mishe-records", "mishe-records")

    # No install records at all: nothing to refresh and no bin dir needed.
    assert site_binaries.refresh_dependents(site, repo, new, cache=cache) == []

    # Installed at the release commit: no refresh.
    _install(site, "mishe-role-view", new, b"\x7fELF-already")
    assert site_binaries.refresh_dependents(site, repo, new, cache=cache) == []

    # Installed at an older commit, but only unrelated paths changed since.
    _write(repo / "docs" / "page.md", "b\n")
    docs_only = _commit(repo, "docs only")
    site2 = tmp_path / "site2"
    _install(site2, "mishe-role-view", new, b"\x7fELF-old")
    # new -> docs_only changes no crate source, so no drift.
    assert site_binaries.refresh_dependents(site2, repo, docs_only, cache=cache) == []


def test_provenance_snapshot_names_unchanged_older_install_not_ahead(tmp_path):
    repo, old, new = _linked_tree(tmp_path)
    _write(repo / "docs" / "page.md", "b\n")
    docs_only = _commit(repo, "docs only")
    site = tmp_path / "site"
    _install(site, "mishe-role-view", new, b"\x7fELF-role-view")

    assert site_binaries.provenance_snapshot(site, repo, new)["mishe-role-view"]["source"] == "release"

    older = site_binaries.provenance_snapshot(site, repo, docs_only)["mishe-role-view"]
    assert older["source"].startswith("unchanged: install ")
    assert "newer" not in older["source"]

    ahead = site_binaries.provenance_snapshot(site, repo, old)["mishe-role-view"]
    assert ahead["source"].startswith("ahead: install ")

    site_old = tmp_path / "site-old"
    _install(site_old, "mishe-role-view", old, b"\x7fELF-old")
    drift = site_binaries.provenance_snapshot(site_old, repo, new)["mishe-role-view"]
    assert drift["source"].startswith("drift: ")


def test_component_managed_install_is_never_refreshed(tmp_path):
    repo, old, new = _linked_tree(tmp_path)
    site = tmp_path / "site"
    cache = tmp_path / "cache"
    _install(site, "mishe-role-view", old, b"\x7fELF-old")
    _cache_binary(cache, "mishe-role-view", "mishe-role-view")
    current = site / "components" / "mishe-role-view" / "current"
    current.parent.mkdir(parents=True)
    current.symlink_to("releases/does-not-exist")

    assert site_binaries.refresh_dependents(site, repo, new, cache=cache) == []
    assert (site / "bin" / "mishe-role-view").read_bytes() == b"\x7fELF-old"


def test_missing_or_non_elf_cache_binary_fails_closed_before_any_write(tmp_path):
    repo, old, new = _linked_tree(tmp_path)
    site = tmp_path / "site"
    _install(site, "mishe-role-view", old, b"\x7fELF-old")
    _install(site, "mishe-records", old, b"\x7fELF-old-records")
    cache = tmp_path / "cache"
    # Both crates drifted; only one cache binary exists, so neither install may change.
    _cache_binary(cache, "mishe-records", "mishe-records")

    with pytest.raises(ValueError, match="did not build"):
        site_binaries.refresh_dependents(site, repo, new, cache=cache)
    assert (site / "bin" / "mishe-records").read_bytes() == b"\x7fELF-old-records"
    assert not list((site / "bin").glob("*.prev-*"))

    _cache_binary(cache, "mishe-role-view", "mishe-role-view", b"#!/bin/sh\n")
    with pytest.raises(ValueError, match="not an ELF"):
        site_binaries.refresh_dependents(site, repo, new, cache=cache)
    assert (site / "bin" / "mishe-role-view").read_bytes() == b"\x7fELF-old"


def test_unreadable_record_or_unknown_git_comparison_fails_closed(tmp_path):
    repo, old, new = _linked_tree(tmp_path)
    site = tmp_path / "site"
    cache = tmp_path / "cache"
    _cache_binary(cache, "mishe-role-view", "mishe-role-view")
    _install(site, "mishe-role-view", old, b"\x7fELF-old")
    record_path = site / "bin" / "mishe-role-view.install.json"
    original = record_path.read_text()

    record_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="unreadable install record"):
        site_binaries.refresh_dependents(site, repo, new, cache=cache)

    record = json.loads(original)
    record["source_commit"] = "0" * 40
    record_path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="cannot decide whether mishe-role-view needs a refresh"):
        site_binaries.refresh_dependents(site, repo, new, cache=cache)


def test_mid_install_failure_restores_already_refreshed_entries(tmp_path, monkeypatch):
    repo, old, new = _linked_tree(tmp_path)
    site = tmp_path / "site"
    cache = tmp_path / "cache"
    for binary in ("mishe-records", "mishe-role-view"):
        _install(site, binary, old, b"\x7fELF-old-" + binary.encode())
        _cache_binary(cache, binary, binary)
    old_record = (site / "bin" / "mishe-records.install.json").read_text()

    real = site_binaries._apply_one
    calls = []

    def flaky(home, bindir, entry, built):
        calls.append(entry["binary"])
        if len(calls) == 2:
            raise OSError("disk full")
        return real(home, bindir, entry, built)

    monkeypatch.setattr(site_binaries, "_apply_one", flaky)
    with pytest.raises(OSError, match="disk full"):
        site_binaries.refresh_dependents(site, repo, new, cache=cache)
    assert len(calls) == 2
    assert (site / "bin" / "mishe-records").read_bytes() == b"\x7fELF-old-mishe-records"
    assert (site / "bin" / "mishe-records.install.json").read_text() == old_record


def test_revertable_check_and_restore_put_the_previous_bytes_back(tmp_path):
    repo, old, new = _linked_tree(tmp_path)
    site = tmp_path / "site"
    cache = tmp_path / "cache"
    old_bytes = b"\x7fELF-old-role-view"
    _install(site, "mishe-role-view", old, old_bytes)
    old_record = (site / "bin" / "mishe-role-view.install.json").read_text()
    _cache_binary(cache, "mishe-role-view", "mishe-role-view")
    entries = site_binaries.refresh_dependents(site, repo, new, cache=cache)

    site_binaries.check_revertable(site, entries)
    target = site / "bin" / "mishe-role-view"
    record_path = site / "bin" / "mishe-role-view.install.json"
    refreshed_bytes = target.read_bytes()
    refreshed_record = record_path.read_text()

    target.write_bytes(b"\x7fELF-someone-else")
    with pytest.raises(ValueError, match="changed since promotion"):
        site_binaries.check_revertable(site, entries)
    target.write_bytes(refreshed_bytes)

    changed = json.loads(refreshed_record)
    changed["source_commit"] = old
    record_path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="install record for mishe-role-view changed"):
        site_binaries.check_revertable(site, entries)
    record_path.write_text(refreshed_record, encoding="utf-8")

    site_binaries.restore_binaries(site, entries)
    assert target.read_bytes() == old_bytes
    assert record_path.read_text() == old_record


def test_build_cache_agrees_with_the_delivery_check(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "tools" / "delivery_check.py"
    spec = importlib.util.spec_from_file_location("delivery_check_parity", script)
    dc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dc)

    monkeypatch.setenv("MISHE_BUILD_CACHE", str(tmp_path / "custom"))
    assert site_binaries.build_cache(tmp_path, "/site") == dc.build_cache(tmp_path, "/site")
    monkeypatch.delenv("MISHE_BUILD_CACHE", raising=False)

    scenarios = [
        (True, False, tmp_path / "scratch-mount", tmp_path / "spare-mount"),
        (True, True, tmp_path / "scratch-mount", tmp_path / "spare-mount"),
        (False, False, tmp_path / "scratch-mount", tmp_path / "spare-mount"),
        (False, False, None, None),
    ]
    for scratch_ok, scratch_shared, scratch, spare in scenarios:
        monkeypatch.setattr(dc, "scratch_mount", lambda: scratch if scratch_ok else None)
        monkeypatch.setattr(dc, "spare_tmp_mount", lambda: spare)
        monkeypatch.setattr(dc, "shares_guard_probe_fs", lambda path: scratch_shared)
        monkeypatch.setattr(site_binaries, "_writable_mount",
                            lambda path: scratch if scratch_ok and path == site_binaries.SCRATCH_MOUNT
                            else spare if not scratch_ok and path == site_binaries.SPARE_TMP_MOUNT else None)
        monkeypatch.setattr(site_binaries, "_shares_guard_probe_fs", lambda path: scratch_shared)
        assert site_binaries.build_cache(tmp_path, "/site") == dc.build_cache(tmp_path, "/site")
    assert site_binaries.build_cache(tmp_path, None) == dc.build_cache(tmp_path, None)


def test_detector_map_legacy_script_and_manifests_agree():
    root = Path(__file__).resolve().parents[1]
    script_text = (root / "tools" / "install-rust-binaries.sh").read_text(encoding="utf-8")
    legacy = {}
    for line in script_text.splitlines():
        match = re.fullmatch(
            r'(?:components=")?(mishe-[a-z0-9-]+):(mishe-[a-z0-9-]+)"?', line.strip())
        if match:
            legacy[match.group(1)] = match.group(2)
    manifest = {crate: binary for crate, binary in site_binaries.crate_pairs(root)}
    assert manifest
    spec = importlib.util.spec_from_file_location(
        "rust_measurement_consistency", root / "checks" / "rust-measurement.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for crate, binary in legacy.items():
        assert manifest[crate] == binary
    for binary, crate in mod.CRATES.items():
        assert manifest[crate] == binary
    covered = set(legacy) | set(mod.CRATES.values())
    assert set(manifest) == covered
    assert legacy["mishe-signal-samples"] == "mishe-signal-sample"

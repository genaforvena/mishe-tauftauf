"""Refresh non-component Rust binaries in ``$SITE/bin`` when a release pin moves.

The delivery check builds every crate from the released tree into the shared
cargo cache but installs nothing; without this step a pin move that edits a
crate another crate path-depends on leaves the dependent install serving bytes
built from older source (plan 10.358/10.360).  ``refresh_dependents`` runs
inside the promotion's delivery lock after a GREEN check and before the observe
probe, consuming the binaries that check just built.  The independent
``rust-measurement`` producer still compares install provenance with the pin;
this module never relaxes that detector.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import release_boundary, site_binaries_text

SCRATCH_MOUNT = Path("/mnt/mishe-scratch")
GUARD_PROBE_MOUNT = Path("/var/tmp")
SPARE_TMP_MOUNT = Path("/var/tmp")
SOURCE_NAMES = ("Cargo.toml", "Cargo.lock", "build.rs", "rust-toolchain.toml")


def _writable_mount(path: Path) -> Path | None:
    if os.path.ismount(path) and os.access(path, os.W_OK):
        return path
    return None


def _shares_guard_probe_fs(path: Path) -> bool:
    try:
        return os.stat(path).st_dev == os.stat(GUARD_PROBE_MOUNT).st_dev
    except OSError:
        return True


def build_cache(root, home):
    """Where the delivery check's shared cargo target dirs live.

    Mirrors ``tools/delivery_check.py::build_cache``: ``MISHE_BUILD_CACHE`` wins,
    then a writable separate-filesystem scratch or spare mount that does not
    share the guard probe filesystem, then the site cache (or the tree's own
    target dir when the site home is unset).
    """
    override = os.environ.get("MISHE_BUILD_CACHE")
    if override:
        return Path(override)
    separate = _writable_mount(SCRATCH_MOUNT) or _writable_mount(SPARE_TMP_MOUNT)
    if separate is not None and not _shares_guard_probe_fs(separate):
        return separate / "mishe-cargo-target"
    if home is None:
        return Path(root) / "target-delivery-check"
    return Path(home) / "cache" / "cargo-target"


def is_elf(path: Path) -> bool:
    with Path(path).open("rb") as fh:
        return fh.read(4) == b"\x7fELF"


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def crate_pairs(source) -> list[tuple[str, str]]:
    """``(crate directory, binary)`` pairs under the release tree's ``rust/``."""
    rust = Path(source) / "rust"
    if not rust.is_dir():
        return []
    pairs = []
    for manifest in sorted(rust.glob("*/Cargo.toml")):
        crate = manifest.parent.name
        try:
            text = manifest.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"crate manifest unreadable: {manifest}: {exc}") from exc
        for binary in release_boundary.crate_binaries(text):
            pairs.append((crate, binary))
    return pairs


def _git(repo, *args) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(repo), *args],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(["git", *args], 127, "", str(exc))


def _crate_pathspec(crate: str) -> tuple[str, ...]:
    """Every path in one crate whose change alters its compiled bytes."""
    return (f":(glob)rust/{crate}/src/**/*.rs",
            f":(glob)rust/{crate}/src/*.rs",
            *(f"rust/{crate}/{name}" for name in SOURCE_NAMES))


def crate_source_roots(source, crate: str) -> list[str]:
    """The crate's own tree plus every sibling it path-depends on, transitively."""
    roots: list[str] = []
    pending = [crate]
    seen = {crate}
    while pending:
        name = pending.pop()
        if name not in roots:
            roots.append(name)
        manifest = Path(source) / "rust" / name / "Cargo.toml"
        try:
            text = manifest.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"crate manifest unreadable: {manifest}: {exc}") from exc
        for raw in site_binaries_text.path_dependencies(text):
            resolved = os.path.normpath(f"rust/{name}/{raw}")
            if not site_binaries_text.is_rust_tree(resolved):
                continue
            dependency = resolved[len("rust/"):]
            if dependency not in seen:
                seen.add(dependency)
                pending.append(dependency)
    return roots


def source_drift(source, release: str, installed: str, crate: str) -> tuple[bool, str | None]:
    """Whether an installed crate commit lacks compiled source the release carries.

    Same semantics as ``checks/rust-measurement.py::_source_drift``: own crate
    plus transitive ``path =`` dependencies, examples and contracts excluded,
    and an install built ahead of the release is not drift.  Returns
    ``(drift, reason)`` where a non-None reason is an unknown comparison the
    caller must fail closed on.
    """
    if installed == release:
        return False, None
    ahead = _git(source, "merge-base", "--is-ancestor", release, installed)
    if ahead.returncode == 0:
        return False, None
    roots = crate_source_roots(source, crate)
    diff = _git(source, "diff", "--quiet", installed, release, "--",
                *(path for root in roots for path in _crate_pathspec(root)))
    if diff.returncode == 1:
        return True, (f"{'/'.join(roots)} source differs between install "
                      f"{installed[:8]} and release {release[:8]}")
    if diff.returncode != 0:
        return False, (f"cannot compare {installed[:8]}..{release[:8]}: "
                       f"{site_binaries_text.output_head(diff.stderr or diff.stdout)}")
    return False, None


def _free_stamp(bindir: Path, name: str) -> int:
    stamp = int(time.time())
    while any(p.exists() or p.is_symlink() for p in (
            bindir / f"{name}.prev-{stamp}",
            bindir / f"{name}.install.json.prev-{stamp}")):
        stamp += 1
    return stamp


def _read_install_record(path: Path, binary: str) -> dict:
    try:
        record = site_binaries_text.install_record(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"unreadable install record for {binary}: {path}: {exc}") from exc
    if not isinstance(record, dict):
        raise ValueError(f"unreadable install record for {binary}: {path} is not an object")
    installed = record.get("source_commit")
    if not isinstance(installed, str) or not installed:
        raise ValueError(f"unreadable install record for {binary}: source_commit is missing or empty")
    return record


def refresh_dependents(home, source, sha: str, cache=None) -> list[dict]:
    """Install the release-build bytes of drifted non-component crates into ``$SITE/bin``.

    Every planned install is validated before any write: unreadable install
    records, undecidable git comparisons, and missing or non-ELF cache binaries
    raise ``ValueError`` (the promotion fails closed).  Returns one entry per
    refreshed binary with the before/after digests and the backup names needed
    to restore it; a mid-install failure restores the entries already applied.
    """
    home, source = Path(home), Path(source)
    bindir = home / "bin"
    cache = Path(cache) if cache is not None else build_cache(source, home)
    plans: list[dict] = []
    for crate, binary in crate_pairs(source):
        component = home / "components" / binary / "current"
        if component.exists() or component.is_symlink():
            continue
        record_path = bindir / f"{binary}.install.json"
        if not record_path.exists():
            continue
        record = _read_install_record(record_path, binary)
        installed = record["source_commit"]
        if installed == sha:
            continue
        drift, why = source_drift(source, sha, installed, crate)
        if not drift and why is not None:
            raise ValueError(f"cannot decide whether {binary} needs a refresh: {why}")
        if not drift:
            continue
        built = cache / crate / "release" / binary
        if not built.is_file():
            raise ValueError(f"refreshing {binary} needs {built}, which the delivery check did not build")
        try:
            if not is_elf(built):
                raise ValueError(f"{built} is not an ELF binary; refusing to install it")
            digest = _sha256(built)
        except OSError as exc:
            raise ValueError(f"release build for {binary} unreadable: {built}: {exc}") from exc
        target = bindir / binary
        plans.append({"crate": crate, "binary": binary, "installed_commit": installed,
                      "built": built, "after_sha256": digest,
                      "before_sha256": _sha256(target) if target.exists() else None,
                      "old_exists": target.exists()})
    entries: list[dict] = []
    try:
        for plan in plans:
            entry = _prepare_one(home, bindir, plan, sha)
            entries.append(entry)
            _apply_one(home, bindir, entry, plan["built"])
    except Exception as exc:
        try:
            restore_binaries(home, entries)
        except Exception as restore_error:
            raise ValueError(f"{exc}; restoring already refreshed binaries also failed: {restore_error}") from exc
        raise
    return entries


def _prepare_one(home, bindir: Path, plan: dict, sha: str) -> dict:
    name = plan["binary"]
    record_path = bindir / f"{name}.install.json"
    stamp = _free_stamp(bindir, name)
    backup = bindir / f"{name}.prev-{stamp}" if plan["old_exists"] else None
    record_backup = bindir / f"{name}.install.json.prev-{stamp}" if record_path.is_file() else None
    entry = {"crate": plan["crate"], "binary": name, "installed_commit": plan["installed_commit"],
             "before_sha256": plan["before_sha256"], "after_sha256": plan["after_sha256"],
             "release_commit": sha,
             "backup": backup.name if backup else None,
             "record_backup": record_backup.name if record_backup else None}
    if backup is not None:
        shutil.copy2(bindir / name, backup)
    if record_backup is not None:
        shutil.copy2(record_path, record_backup)
    return entry


def _apply_one(home, bindir: Path, entry: dict, built: Path) -> None:
    name = entry["binary"]
    tmp = bindir / f".{name}.release-{os.getpid()}-{time.time_ns()}"
    rtmp = bindir / f".{name}.install.json.release-{os.getpid()}-{time.time_ns()}"
    try:
        shutil.copy2(built, tmp)
        tmp.chmod(0o755)
        os.replace(tmp, bindir / name)
        digest = _sha256(bindir / name)
        if digest != entry["after_sha256"]:
            raise ValueError(f"installed bytes for {name} do not match the release build")
        new_record = {
            "binary": name,
            "sha256": digest,
            "source_commit": entry["release_commit"],
            "source_dirty": False,
            "built": "delivery check release build",
            "installed_by": "release promote",
            "note": (f"refreshed by pin delivery after the release check built it; "
                     f"prior install kept beside it as {name}.prev-*"),
        }
        rtmp.write_text(json.dumps(new_record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(rtmp, bindir / f"{name}.install.json")
    finally:
        for leftover in (tmp, rtmp):
            if leftover.exists():
                leftover.unlink()


def _paths(home, entry: dict) -> tuple[Path, Path]:
    bindir = Path(home) / "bin"
    name = entry["binary"]
    return bindir / name, bindir / f"{name}.install.json"


def check_revertable(home, entries) -> None:
    """Refuse a revert when a refreshed binary or its record changed since delivery."""
    for entry in entries or []:
        target, record_path = _paths(home, entry)
        binary = entry["binary"]
        try:
            digest = _sha256(target)
        except OSError as exc:
            raise ValueError(f"refreshed binary {binary} is unreadable before revert: {exc}") from exc
        if digest != entry["after_sha256"]:
            raise ValueError(f"refreshed binary {binary} changed since promotion: "
                             f"sha256 {digest[:12]} != recorded {entry['after_sha256'][:12]}")
        record = _read_install_record(record_path, binary)
        if (record.get("sha256") != entry["after_sha256"]
                or record["source_commit"] != entry["release_commit"]):
            raise ValueError(f"install record for {binary} changed since promotion")


def restore_binaries(home, entries) -> None:
    """Put back the bytes and install records captured before a refresh."""
    bindir = Path(home) / "bin"
    errors: list[str] = []
    for entry in entries or []:
        name = entry["binary"]
        target = bindir / name
        record_path = bindir / f"{name}.install.json"
        try:
            backup = bindir / entry["backup"] if entry.get("backup") else None
            if backup is not None:
                if not backup.is_file():
                    raise FileNotFoundError(f"backup {backup} is missing")
                tmp = bindir / f".{name}.restore-{os.getpid()}-{time.time_ns()}"
                shutil.copy2(backup, tmp)
                tmp.chmod(0o755)
                os.replace(tmp, target)
            elif target.exists() or target.is_symlink():
                target.unlink()
            record_backup = bindir / entry["record_backup"] if entry.get("record_backup") else None
            if record_backup is not None:
                if not record_backup.is_file():
                    raise FileNotFoundError(f"record backup {record_backup} is missing")
                rtmp = bindir / f".{name}.install.json.restore-{os.getpid()}-{time.time_ns()}"
                shutil.copy2(record_backup, rtmp)
                os.replace(rtmp, record_path)
            elif record_path.exists() or record_path.is_symlink():
                record_path.unlink()
        except OSError as exc:
            errors.append(f"{name}: {exc}")
    if errors:
        raise ValueError("restoring refreshed binaries failed: " + "; ".join(errors))


def provenance_snapshot(home, source, sha: str) -> dict:
    """Install-record summary of every crate binary after a refresh, for the release record.

    Never raises: an unreadable record or source comparison is named as UNKNOWN
    evidence so a delivery that refreshed nothing (or could not tell) is visible.
    """
    home, source = Path(home), Path(source)
    facts: dict[str, dict] = {}
    for crate, binary in crate_pairs(source):
        row: dict = {"crate": crate}
        component = home / "components" / binary / "current"
        if component.exists() or component.is_symlink():
            row["source"] = "component-managed"
            facts[binary] = row
            continue
        record_path = home / "bin" / f"{binary}.install.json"
        if not record_path.is_file():
            row["source"] = "no install record"
            facts[binary] = row
            continue
        try:
            record = _read_install_record(record_path, binary)
            installed = record["source_commit"]
            row["source_commit"] = installed
            row["sha256"] = str(record.get("sha256", ""))
        except ValueError as exc:
            row["source"] = f"unreadable: {exc}"
            facts[binary] = row
            continue
        if installed == sha:
            row["source"] = "release"
        else:
            ahead = _git(source, "merge-base", "--is-ancestor", sha, installed)
            if ahead.returncode == 0:
                row["source"] = f"ahead: install {installed[:8]} newer than release {sha[:8]}"
            else:
                try:
                    drift, why = source_drift(source, sha, installed, crate)
                except ValueError as exc:
                    drift, why = False, str(exc)
                if drift:
                    row["source"] = f"drift: {why}"
                elif why:
                    row["source"] = f"unknown: {why}"
                else:
                    row["source"] = (
                        f"unchanged: install {installed[:8]} has the same crate "
                        f"source as release {sha[:8]}")
        facts[binary] = row
    return facts

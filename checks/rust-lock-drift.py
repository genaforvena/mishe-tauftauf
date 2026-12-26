#!/usr/bin/env python3
"""Catch a stale Cargo.lock before CI's ``cargo build --locked`` does.

Every CI cargo step builds with ``--locked``: a lock file that no longer matches
its manifest makes cargo refuse to update it and the job fails (run 50219612542,
2026-12-18: 994837ce2 bumped rust/mishe-records to 0.6.0 and left the dependent
rust/mishe-role-view lock at 0.5.0; run 52024968427, 2026-12-26: fbf2b5d98 dropped
memchr from mishe-records and left the dependent mishe-snapshot lock still naming
it). The drift is local, cheap to see and needs no toolchain: for each crate with
a lock, every in-repo package entry (the crate itself and its path dependencies)
must name the version its Cargo.toml declares and the same set of direct
dependencies.

For path dependencies the version and the direct dependency names are compared;
registry versions and transitive entries are cargo's business. A missing or
extra direct dependency is drift.

Exit: 0 when every lock agrees, 1 on drift (named per crate), 3 when nothing
could be read (an unreadable input is UNKNOWN, never GREEN).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10: tomllib arrived in 3.11 (pyproject declares tomli for it)
    import tomli as tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RUST = REPO / "rust"

# [[package]] blocks in a Cargo.lock: name, version and optional path-less source.
_PACKAGE = re.compile(r"^\[\[package\]\]$", re.MULTILINE)


def _lock_packages(path: Path) -> dict[str, dict] | None:
    """name -> {"version": str, "dependencies": set[str]} for every package block."""
    try:
        doc = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    packages = doc.get("package")
    if not isinstance(packages, list):
        return None
    entries: dict[str, dict] = {}
    for entry in packages:
        if not (isinstance(entry, dict) and isinstance(entry.get("name"), str)
                and isinstance(entry.get("version"), str)):
            continue
        raw = entry.get("dependencies", [])
        deps = {str(item).split()[0] for item in raw if isinstance(item, str) and item} \
            if isinstance(raw, list) else set()
        entries[entry["name"]] = {"version": entry["version"], "dependencies": deps}
    return entries


def _manifest_deps(manifest: dict) -> tuple[dict[str, str], list[tuple[str, Path]]]:
    """Direct dependency package names, and in-repo path deps as (lock name, path)."""
    direct: dict[str, str] = {}
    sections = [manifest.get(s) for s in
                ("dependencies", "dev-dependencies", "build-dependencies")]
    targets = manifest.get("target")
    if isinstance(targets, dict):
        for platform in targets.values():
            if isinstance(platform, dict):
                sections += [platform.get(s) for s in
                             ("dependencies", "dev-dependencies", "build-dependencies")]
    paths: list[tuple[str, Path]] = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        for key, spec in section.items():
            package = spec["package"] if isinstance(spec, dict) \
                and isinstance(spec.get("package"), str) else key
            direct[package] = key
            if isinstance(spec, dict) and "path" in spec:
                paths.append((package, Path(str(spec["path"]))))
    return direct, paths


def drift(crate: Path, packages: dict[str, dict]) -> list[str]:
    """Path dependencies whose declared version or direct deps differ from the lock."""
    try:
        manifest = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [f"{crate.name}: Cargo.toml is unreadable"]
    want_deps, paths = _manifest_deps(manifest)

    def check_package(label: str, name: str, declared: dict, declared_deps: dict[str, str]) -> list[str]:
        problems: list[str] = []
        pkg = packages.get(name)
        if pkg is None:
            return [f"{label}: lock has no package entry for {name}"]
        want = declared.get("package", {}).get("version") if isinstance(
            declared.get("package"), dict) else None
        want = want or declared.get("version")
        if not isinstance(want, str):
            problems.append(f"{label}: {name} declares no version")
        elif pkg["version"] != want:
            problems.append(
                f"{label}: lock has {name} {pkg['version']}, {name} declares {want}")
        declared_names = set(declared_deps)
        locked_names = pkg["dependencies"]
        missing = sorted(declared_names - locked_names)
        extra = sorted(locked_names - declared_names)
        if missing:
            problems.append(f"{label}: lock entry for {name} is missing dependencies {missing}")
        if extra:
            problems.append(f"{label}: lock entry for {name} has extra dependencies {extra}")
        return problems

    problems = check_package(crate.name, crate.name, manifest, want_deps)
    for name, rel in paths:
        target = (crate / rel).resolve()
        if RUST.resolve() not in target.parents and target != RUST:
            continue  # a path dependency outside this repository is not ours to read
        try:
            declared = tomllib.loads((target / "Cargo.toml").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            problems.append(f"{crate.name}: cannot read {target.name}/Cargo.toml for {name}")
            continue
        dep_deps, _ = _manifest_deps(declared)
        problems += check_package(crate.name, name, declared, dep_deps)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args(argv)

    locks = sorted(RUST.glob("*/Cargo.lock"))
    if not locks:
        print("no Cargo.lock under rust/", file=sys.stderr)
        return 3
    report: dict[str, object] = {}
    failed = False
    unreadable = False
    for lock in locks:
        crate = lock.parent.name
        packages = _lock_packages(lock)
        if packages is None:
            report[crate] = {"state": "UNKNOWN", "problems": [f"{crate}: lock unreadable"]}
            unreadable = True
            continue
        problems = drift(lock.parent, packages)
        report[crate] = {"state": "RED" if problems else "GREEN", "problems": problems}
        failed = failed or bool(problems)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for crate, entry in sorted(report.items()):
            assert isinstance(entry, dict)
            problems = entry["problems"]
            if problems:
                for problem in problems:
                    print(f"{entry['state']}: {problem}")
            else:
                print(f"GREEN: {crate} lock matches its package entries")
    if failed:
        print("a stale Cargo.lock fails `cargo build --locked` in CI; "
              "regenerate it offline: cargo build --offline --manifest-path <crate>/Cargo.toml",
              file=sys.stderr)
        return 1
    return 3 if unreadable else 0


if __name__ == "__main__":
    sys.exit(main())

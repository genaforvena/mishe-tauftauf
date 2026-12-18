#!/usr/bin/env python3
"""Catch a stale Cargo.lock before CI's ``cargo build --locked`` does.

Every CI cargo step builds with ``--locked``: a lock file that no longer matches
its manifest makes cargo refuse to update it and the job fails (run 50219612542,
2026-12-18: 994837ce2 bumped rust/mishe-records to 0.6.0 and left the dependent
rust/mishe-role-view lock at 0.5.0, so the role-view fold failed on both core
jobs). The drift is local, cheap to see and needs no toolchain: for each crate
with a lock, a path dependency inside this repo must be named in that lock at
the version its own Cargo.toml declares.

Only the version of a path dependency is compared. Registry pins are cargo's
business, and a lock may legitimately carry extra entries; a missing path
dependency or a different version is drift.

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


def _lock_versions(path: Path) -> dict[str, str] | None:
    """name -> version for every package block in a lock file, or None if unreadable."""
    try:
        doc = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    packages = doc.get("package")
    if not isinstance(packages, list):
        return None
    versions: dict[str, str] = {}
    for entry in packages:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) \
                and isinstance(entry.get("version"), str):
            versions[entry["name"]] = entry["version"]
    return versions


def drift(crate: Path, versions: dict[str, str]) -> list[str]:
    """Path dependencies whose declared version differs from the lock's entry."""
    try:
        manifest = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [f"{crate.name}: Cargo.toml is unreadable"]
    problems: list[str] = []
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        deps = manifest.get(section)
        if not isinstance(deps, dict):
            continue
        for name, spec in deps.items():
            if not isinstance(spec, dict) or "path" not in spec:
                continue
            target = (crate / str(spec["path"])).resolve()
            if RUST.resolve() not in target.parents and target != RUST:
                continue  # a path dependency outside this repository is not ours to read
            try:
                declared = tomllib.loads((target / "Cargo.toml").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                problems.append(f"{crate.name}: cannot read {target.name}/Cargo.toml for {name}")
                continue
            want = declared.get("package", {}).get("version") if isinstance(
                declared.get("package"), dict) else None
            want = want or declared.get("version")
            if not isinstance(want, str):
                problems.append(f"{crate.name}: {target.name} declares no version")
                continue
            got = versions.get(name)
            if got != want:
                problems.append(
                    f"{crate.name}: lock has {name} {got or 'missing'}, "
                    f"{target.name} declares {want}")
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
        versions = _lock_versions(lock)
        if versions is None:
            report[crate] = {"state": "UNKNOWN", "problems": [f"{crate}: lock unreadable"]}
            unreadable = True
            continue
        problems = drift(lock.parent, versions)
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
                print(f"GREEN: {crate} lock matches its path dependencies")
    if failed:
        print("a stale Cargo.lock fails `cargo build --locked` in CI; "
              "regenerate it offline: cargo build --offline --manifest-path <crate>/Cargo.toml",
              file=sys.stderr)
        return 1
    return 3 if unreadable else 0


if __name__ == "__main__":
    sys.exit(main())

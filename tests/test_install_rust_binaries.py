"""The bootstrap builds each crate off the root filesystem and from its own dir.

A stub cargo records cwd and argv and writes the expected binary under the
--target-dir it is given, so the script is exercised end to end without a real build.
"""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "tools" / "install-rust-binaries.sh"

STUB = r'''#!/usr/bin/env bash
set -euo pipefail
log="$STUB_LOG"
printf 'cwd=%s argv=%s\n' "$PWD" "$*" >> "$log"
target=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--target-dir" ]; then target="$arg"; fi
  prev="$arg"
done
[ -n "$target" ] || { echo "stub: no --target-dir" >&2; exit 2; }
mkdir -p "$target/release"
# every installed binary name (the bin name can differ from the crate dir, e.g. signal-samples)
for bin in mishe-tape mishe-records mishe-systemd-show mishe-unit-paths mishe-signal-sample mishe-snapshot mishe-cgroup-counters mishe-role-view mishe-release-records; do
  printf '#!/bin/sh\necho %s\n' "$bin" > "$target/release/$bin"
  chmod 0755 "$target/release/$bin"
done
'''


@pytest.fixture
def stub_env(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("bash required")
    stub = tmp_path / "cargo"
    stub.write_text(STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    site = tmp_path / "site"
    site.mkdir()
    cache = tmp_path / "cache"
    env = dict(os.environ)
    env.update(
        MISHE_CARGO=str(stub),
        MISHE_BUILD_CACHE=str(cache),
        STUB_LOG=str(tmp_path / "stub.log"),
    )
    return env, site, cache, tmp_path / "stub.log"


def run_script(env, site, cwd):
    return subprocess.run(
        ["bash", str(SCRIPT), str(site)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_builds_into_cache_from_crate_dir_and_installs(stub_env):
    env, site, cache, log = stub_env
    result = run_script(env, site, cwd=REPO)
    assert result.returncode == 0, result.stderr
    lines = log.read_text().splitlines()
    assert len(lines) == 9
    for line in lines:
        cwd, argv = line.split(" argv=")
        crate = Path(cwd.removeprefix("cwd=")).name
        assert Path(cwd.removeprefix("cwd=")).parent == REPO / "rust"
        assert argv == f"build --release --locked --jobs 2 --target-dir {cache / crate}"
    for binary in ["mishe-tape", "mishe-records", "mishe-signal-sample", "mishe-snapshot", "mishe-cgroup-counters", "mishe-role-view", "mishe-release-records"]:
        assert (site / "bin" / binary).exists()
        assert (site / "bin" / f"{binary}.install.json").exists()
    # the build output lands in the cache, not in the crate's own target dir
    assert (cache / "mishe-tape" / "release" / "mishe-tape").exists()


def test_component_managed_name_is_not_overwritten(stub_env):
    """A promoted component's $SITE/bin bytes and install record stay with the promotion.

    Only components.NAME.current decides the served bytes (docs/component-deploy.md
    rule 1); a HEAD build installed over them is drift the components duty reports RED.
    """
    env, site, cache, log = stub_env
    promoted = b"#!/bin/sh\necho promoted\n"
    for name in ("mishe-records", "mishe-tape"):
        (site / "components" / name / "releases" / "cc071b625049f1770778a5529a2bbd03d63169ef").mkdir(parents=True)
        (site / "components" / name / "current").symlink_to(Path("releases") / "cc071b625049f1770778a5529a2bbd03d63169ef")
        (site / "bin").mkdir(parents=True, exist_ok=True)
        (site / "bin" / name).write_bytes(promoted)
        (site / "bin" / f"{name}.install.json").write_text('{"binary":"%s","sha256":"promoted"}\n' % name)
    result = run_script(env, site, cwd=REPO)
    assert result.returncode == 0, result.stderr
    for name in ("mishe-records", "mishe-tape"):
        assert (site / "bin" / name).read_bytes() == promoted
        assert "promoted" in (site / "bin" / f"{name}.install.json").read_text()
    assert (site / "bin" / "mishe-systemd-show").exists()


def test_relative_cargo_resolves_from_caller_cwd(stub_env, tmp_path):
    env, site, cache, log = stub_env
    stub = Path(env["MISHE_CARGO"])
    rel_dir = tmp_path / "bin"
    rel_dir.mkdir()
    shutil.move(str(stub), rel_dir / "cargo")
    env["MISHE_CARGO"] = "./cargo"
    result = run_script(env, site, cwd=rel_dir)
    assert result.returncode == 0, result.stderr
    assert len(log.read_text().splitlines()) == 9


def test_install_record_marks_dirty_crate_source(stub_env, tmp_path):
    env, site, cache, log = stub_env
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    shutil.copy2(SCRIPT, repo / "tools" / "install-rust-binaries.sh")
    script = repo / "tools" / "install-rust-binaries.sh"
    crates = ["mishe-tape", "mishe-records", "mishe-systemd-show", "mishe-unit-paths",
              "mishe-signal-samples", "mishe-role-view", "mishe-snapshot",
              "mishe-cgroup-counters", "mishe-release-records"]
    for crate in crates:
        (repo / "rust" / crate).mkdir(parents=True)
        (repo / "rust" / crate / "src.rs").write_text("clean\n")
    git = ["git", "-c", "user.email=a@b", "-c", "user.name=a"]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(git + ["add", "."], cwd=repo, check=True)
    subprocess.run(git + ["commit", "-q", "-m", "init"], cwd=repo, check=True)

    def run():
        return subprocess.run(["bash", str(script), str(site)], cwd=repo, env=env,
                              capture_output=True, text=True, timeout=60)

    def records():
        return {p.name: json.loads((site / "bin" / p.name).read_text())
                for p in (site / "bin").glob("*.install.json")}

    result = run()
    assert result.returncode == 0, result.stderr
    assert all(r["source_dirty"] is False for r in records().values())

    (repo / "rust" / "mishe-tape" / "src.rs").write_text("dirty\n")
    (repo / "rust" / "mishe-records" / "extra.rs").write_text("untracked\n")
    result = run()
    assert result.returncode == 0, result.stderr
    got = {name: rec["source_dirty"] for name, rec in records().items()}
    assert len(got) == len(crates)
    assert got == {name: name in {"mishe-tape.install.json", "mishe-records.install.json"}
                   for name in got}


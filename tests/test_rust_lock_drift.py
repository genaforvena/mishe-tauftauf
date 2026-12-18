"""The Cargo.lock drift check: RED on a stale path-dependency version, GREEN when it agrees.

Run 50219612542 (2026-12-18) failed both CI core jobs because mishe-records was bumped
to 0.6.0 while the dependent mishe-role-view lock still said 0.5.0; ``cargo build
--locked`` refuses to update a lock, so the drift must be visible before CI.
"""
import json
import subprocess
import sys
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "rust-lock-drift.py"
PY = sys.executable


def _crate(root: Path, name: str, version: str, deps: dict[str, tuple[str, str]]) -> None:
    crate = root / "rust" / name
    crate.mkdir(parents=True)
    lines = ["[package]", f'name = "{name}"', f'version = "{version}"',
             'edition = "2021"', "", "[dependencies]"]
    lock = ["version = 4", ""]
    for dep, (dep_version, rel) in deps.items():
        lines.append(f'{dep} = {{ path = "{rel}" }}')
        lock += ["[[package]]", f'name = "{dep}"', f'version = "{dep_version}"', ""]
    lock += ["[[package]]", f'name = "{name}"', f'version = "{version}"', ""]
    (crate / "Cargo.toml").write_text("\n".join(lines) + "\n")
    (crate / "Cargo.lock").write_text("\n".join(lock))


def run(repo: Path, *extra: str) -> subprocess.CompletedProcess:
    # The check locates rust/ from its own path, so run the copy inside the fixture repo.
    script = repo / "checks" / "rust-lock-drift.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(CHECK.read_text())
    return subprocess.run([PY, str(script), *extra], capture_output=True, text=True, timeout=30)


def test_a_lock_that_agrees_is_green(tmp_path):
    _crate(tmp_path, "core", "1.0.0", {})
    _crate(tmp_path, "app", "0.1.0", {"core": ("1.0.0", "../core")})
    result = run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "GREEN: app" in result.stdout


def test_a_stale_path_dependency_is_red_and_names_both_versions(tmp_path):
    """The exact shape of the 2026-12-18 failure: lock 0.5.0, manifest 0.6.0."""
    _crate(tmp_path, "core", "1.0.0", {})
    _crate(tmp_path, "app", "0.1.0", {"core": ("1.0.0", "../core")})
    (tmp_path / "rust/core/Cargo.toml").write_text(
        '[package]\nname = "core"\nversion = "0.6.0"\nedition = "2021"\n')
    result = run(tmp_path)
    assert result.returncode == 1
    assert "app: lock has core 1.0.0, core declares 0.6.0" in result.stdout


def test_a_path_outside_the_repository_is_not_read(tmp_path):
    """A sibling checkout's version is not this repository's business."""
    outside = tmp_path / "elsewhere" / "shared"
    outside.mkdir(parents=True)
    (outside / "Cargo.toml").write_text('[package]\nname = "shared"\nversion = "9.9.9"\n')
    _crate(tmp_path / "repo", "app", "0.1.0", {"shared": ("0.0.1", "../../elsewhere/shared")})
    result = run(tmp_path / "repo")
    assert result.returncode == 0, result.stdout + result.stderr


def test_json_report_is_the_failure_evidence(tmp_path):
    _crate(tmp_path, "core", "1.0.0", {})
    _crate(tmp_path, "app", "0.1.0", {"core": ("0.9.0", "../core")})
    result = run(tmp_path, "--json")
    report = json.loads(result.stdout)
    assert report["app"]["state"] == "RED"
    assert report["core"]["state"] == "GREEN"
    assert result.returncode == 1


def test_an_unreadable_lock_is_unknown_not_green(tmp_path):
    _crate(tmp_path, "core", "1.0.0", {})
    (tmp_path / "rust/core/Cargo.lock").write_text("not a lock")
    result = run(tmp_path)
    assert result.returncode == 3
    assert "core: lock unreadable" in result.stdout


def test_no_lock_at_all_is_unknown(tmp_path):
    (tmp_path / "rust").mkdir()
    result = run(tmp_path)
    assert result.returncode == 3

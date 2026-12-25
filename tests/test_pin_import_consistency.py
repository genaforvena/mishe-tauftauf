"""A process must not mix modules from two releases when the pin moves under it.

Units name ``runtime/current/src`` on PYTHONPATH.  Each later import therefore
opens whichever release the symlink names at that moment, while modules already
imported came from the old release.  On 2026-12-25 05:16Z the debounce-health
unit slept through a pin flip and its lazy import of ``plant_boot`` loaded the
new ``producers`` against the old ``core.dispatch_record``, failing with
``ImportError: cannot import name 'process_is_role_wake'``.

The package resolves its own directory when it is imported, so a submodule
imported after the flip still comes from the release that started the process.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_INIT = _ROOT / "src" / "mishe_tauftauf" / "__init__.py"

# Runs under PYTHONPATH=<tmp>/current/src.  Imports the package and one
# submodule, flips the pin symlink, then imports another submodule: before the
# fix the second import came from the other release and the two values differ.
_PROBE = """
import os, sys, pathlib
import mishe_tauftauf
import mishe_tauftauf.core as core
tmp = pathlib.Path(sys.argv[1])
current = tmp / "current"
current.unlink()
current.symlink_to(tmp / "b")
import mishe_tauftauf.lazy as lazy
print(core.RELEASE, lazy.RELEASE)
assert core.RELEASE == "a", core.RELEASE
assert lazy.RELEASE == "a", lazy.RELEASE
"""


def _release(root: Path, name: str) -> Path:
    """A miniature release of the package with the real ``__init__.py``."""
    package = root / name / "src" / "mishe_tauftauf"
    package.mkdir(parents=True)
    shutil.copy(_INIT, package / "__init__.py")
    for module in ("core", "lazy"):
        (package / f"{module}.py").write_text(f"RELEASE = {name!r}\n")
    return package


def test_imports_after_a_pin_move_stay_on_the_starting_release(tmp_path: Path) -> None:
    _release(tmp_path, "a")
    _release(tmp_path, "b")
    (tmp_path / "current").symlink_to(tmp_path / "a")
    environment = {
        "PYTHONPATH": str(tmp_path / "current" / "src"),
        "PATH": "/usr/bin:/bin",
        "HOME": str(Path.home()),
    }
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(tmp_path)],
        capture_output=True, text=True, env=environment, cwd=tmp_path, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "a a"

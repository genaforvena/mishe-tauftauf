"""Running yielding.py as a module must not silently succeed without a receipt.

2026-12-27 12:34Z, docs wake wake-docs-1798374876052521593 on the iceman trial
route guessed `python3 -m mishe_tauftauf.yielding --result verified` instead of
`mishe yield`; the library module exited 0 with no output and wrote no receipt,
so the router recorded `no yield (exit 0)` and cooled iceman for all roles for
30 min. The canonical CLI stays the only yield entrypoint; the module refuses.
"""
import os
import subprocess
import sys
from pathlib import Path


def test_yielding_module_refuses_instead_of_exiting_zero():
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    proc = subprocess.run(
        [sys.executable, "-m", "mishe_tauftauf.yielding", "--result", "verified"],
        input="wall text", text=True, capture_output=True, env=env,
    )
    assert proc.returncode != 0
    assert "mishe yield" in proc.stderr
    assert "library module" in proc.stderr

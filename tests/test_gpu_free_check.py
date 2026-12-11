"""checks/gpu-free.py: a missing or failing nvidia-smi is UNKNOWN, never GREEN.

The Qwen4 gate needs 10 GiB free before loading, so a check that cannot read the
card must not report headroom it did not measure. The fake nvidia-smi is a shell
script, so the check's subprocess path is exercised as on the host.
"""
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gpu_free", REPO / "checks/gpu-free.py")
gpu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gpu)


def fake_smi(tmp_path, body: str) -> str:
    script = tmp_path / "nvidia-smi"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    return str(script)


def test_free_memory_below_gate_is_red(tmp_path, capsys):
    smi = fake_smi(tmp_path, 'echo 7103')
    assert gpu.main(["--smi", smi]) == gpu.RED
    assert "7103 MiB" in capsys.readouterr().out


def test_free_memory_at_gate_is_green(tmp_path, capsys):
    smi = fake_smi(tmp_path, 'echo 10240')
    assert gpu.main(["--smi", smi]) == gpu.GREEN
    assert "10240 MiB" in capsys.readouterr().out


def test_failing_nvidia_smi_is_unknown(tmp_path, capsys):
    smi = fake_smi(tmp_path, 'echo driver lost >&2; exit 9')
    assert gpu.main(["--smi", smi]) == gpu.UNKNOWN
    assert "UNKNOWN" in capsys.readouterr().out


def test_missing_nvidia_smi_is_unknown(tmp_path, capsys):
    assert gpu.main(["--smi", str(tmp_path / "absent")]) == gpu.UNKNOWN
    assert "UNKNOWN" in capsys.readouterr().out


def test_non_numeric_output_is_unknown(tmp_path, capsys):
    smi = fake_smi(tmp_path, 'echo "[N/A]"')
    assert gpu.main(["--smi", smi]) == gpu.UNKNOWN


def test_red_names_the_largest_holder(tmp_path, capsys):
    smi = fake_smi(
        tmp_path,
        'case "$1" in\n'
        '  --query-gpu*) echo 7103 ;;\n'
        '  *) printf "11, 200 MiB\\n22, 4800 MiB\\n" ;;\n'
        'esac',
    )
    assert gpu.main(["--smi", smi]) == gpu.RED
    out = capsys.readouterr().out
    assert "pid 22" in out and "4800 MiB" in out


def test_real_nvidia_smi_answers_on_this_host():
    """The real command is the one the duty runs; skip only where there is no card."""
    if subprocess.run(["which", "nvidia-smi"], capture_output=True).returncode != 0:
        pytest.skip("no nvidia-smi on this host")
    if not os.path.isdir("/proc/driver/nvidia"):
        # The binary exists but the kernel driver is not loaded (nvidia-smi exits 9
        # "couldn't communicate with the driver"). That is a host fact the duty reports
        # as UNKNOWN (exit 3); it must not fail the delivery check.
        pytest.skip("NVIDIA kernel driver not loaded on this host; duty reports UNKNOWN")
    assert gpu.free_mib("nvidia-smi") is not None

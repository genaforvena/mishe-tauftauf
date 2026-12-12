"""checks/large-load-gate.py: the Qwen4 load gate as one combined reading.

The gate is GREEN only when gpu-free and host-load-interval are both GREEN
in the same run and the host-guard trip latch is absent. A RED component or
a tripped guard is RED; an UNKNOWN component with no RED is UNKNOWN, never
GREEN. Thresholds stay with the component checks; these tests pin only the
combination and that the components are loaded, not copied.
"""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "large_load_gate", REPO / "checks" / "large-load-gate.py")
gate_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate_mod)

NOW = 1_800_000_000.0
GOOD = {"available_kb": 20 * 1024 * 1024, "io_avg10": 2.0, "mem_avg10": 0.2}


def good_samples(path: Path) -> str:
    rows = []
    for index in range(31):
        rows.append({"at": NOW - (30 - index) * 60, **GOOD})
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return str(path)


def fake_smi(tmp_path, body: str) -> str:
    script = tmp_path / "nvidia-smi"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return str(script)


def run_gate(tmp_path, smi_body="echo 11908", samples=None, tripped=False, capsys=None):
    latch = tmp_path / "tripped"
    if tripped:
        latch.touch()
    argv = ["--samples", samples or good_samples(tmp_path / "samples.jsonl"),
            "--smi", fake_smi(tmp_path, smi_body),
            "--tripped", str(latch), "--now", str(NOW)]
    code = gate_mod.main(argv)
    out = capsys.readouterr().out if capsys else ""
    return code, out


def test_both_components_green_and_guard_clear_is_green(tmp_path, capsys):
    code, out = run_gate(tmp_path, capsys=capsys)
    assert code == gate_mod.GREEN
    assert "GREEN" in out and "gpu-free GREEN" in out and "host-load-interval GREEN" in out


def test_gpu_below_gate_is_red_even_when_interval_green(tmp_path, capsys):
    code, out = run_gate(tmp_path, smi_body="echo 9769", capsys=capsys)
    assert code == gate_mod.RED
    assert "gpu-free RED" in out and "9769" in out


def test_interval_red_is_red_even_when_gpu_green(tmp_path, capsys):
    sample_file = tmp_path / "samples.jsonl"
    rows = [{"at": NOW - (30 - i) * 60, **GOOD} for i in range(31)]
    for row in rows:
        row["mem_avg10"] = 20.0
    sample_file.write_text("".join(json.dumps(r) + "\n" for r in rows))
    code, out = run_gate(tmp_path, samples=str(sample_file), capsys=capsys)
    assert code == gate_mod.RED
    assert "host-load-interval RED" in out


def test_tripped_guard_is_red_and_named_first(tmp_path, capsys):
    code, out = run_gate(tmp_path, smi_body="echo 9769", tripped=True, capsys=capsys)
    assert code == gate_mod.RED
    assert "host guard tripped" in out


def test_unreadable_gpu_is_unknown_never_green(tmp_path, capsys):
    code, out = run_gate(tmp_path, smi_body="exit 9", capsys=capsys)
    assert code == gate_mod.UNKNOWN
    assert "gpu-free UNKNOWN" in out


def test_missing_samples_is_unknown_never_green(tmp_path, capsys):
    code, out = run_gate(tmp_path, samples=str(tmp_path / "absent.jsonl"), capsys=capsys)
    assert code == gate_mod.UNKNOWN
    assert "host-load-interval UNKNOWN" in out


def test_red_outranks_unknown(tmp_path, capsys):
    # GPU below gate (RED) with no samples (UNKNOWN): the colder, actionable
    # verdict wins, matching the component duties' own precedence.
    code, out = run_gate(tmp_path, smi_body="echo 7103",
                         samples=str(tmp_path / "absent.jsonl"), capsys=capsys)
    assert code == gate_mod.RED
    assert "gpu-free RED" in out


@pytest.mark.parametrize("gpu_code,interval_code,tripped,expected", [
    (gate_mod.GREEN, gate_mod.GREEN, False, gate_mod.GREEN),
    (gate_mod.RED, gate_mod.GREEN, False, gate_mod.RED),
    (gate_mod.GREEN, gate_mod.RED, False, gate_mod.RED),
    (gate_mod.GREEN, gate_mod.GREEN, True, gate_mod.RED),
    (gate_mod.UNKNOWN, gate_mod.GREEN, False, gate_mod.UNKNOWN),
    (gate_mod.GREEN, gate_mod.UNKNOWN, False, gate_mod.UNKNOWN),
    (gate_mod.UNKNOWN, gate_mod.RED, False, gate_mod.RED),
    (gate_mod.RED, gate_mod.UNKNOWN, False, gate_mod.RED),
])
def test_combination_table(gpu_code, interval_code, tripped, expected):
    code, _ = gate_mod.gate(gpu_code, "g", interval_code, "i", tripped)
    assert code == expected


def test_components_are_the_sibling_checks_not_copies():
    gpu, interval = gate_mod.components()
    assert gpu.__name__ == "large_load_gate_gpu_free"
    assert gpu.GATE_MIB == 10 * 1024
    assert interval.__name__ == "large_load_gate_host_load_interval"
    assert interval.OK == 0 and interval.RED == 2 and interval.UNKNOWN == 3


def test_real_host_reads_a_verdict(capsys):
    """The duty's own invocation shape against the live host samples, when present."""
    samples = REPO / ".mishe-tauftauf" / "health" / "host-load-samples.jsonl"
    if not samples.exists():
        pytest.skip("no retained host-load samples on this host")
    code = gate_mod.main(["--samples", str(samples)])
    assert code in (gate_mod.GREEN, gate_mod.RED, gate_mod.UNKNOWN)
    assert "large-load-gate:" in capsys.readouterr().out

import importlib.util
import subprocess
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "plants-scope-memory-headroom.py"
spec = importlib.util.spec_from_file_location("plants_scope_memory_headroom", CHECK)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

MIB = 1024 * 1024


def fake_run(text, returncode=0, stderr=""):
    def run(args):
        return subprocess.CompletedProcess(args, returncode, stdout=text, stderr=stderr)
    return run


def props(state="active", cap=512 * MIB, peak=100 * MIB, current=10 * MIB):
    return (f"ActiveState={state}\nMemoryMax={cap}\nMemoryPeak={peak}\nMemoryCurrent={current}\n")


def test_below_ratio_is_green(capsys):
    assert mod.main([], run=fake_run(props(peak=100 * MIB))) == 0
    assert "GREEN" in capsys.readouterr().out


def test_peak_at_observed_level_is_red(capsys):
    # 2026-12-06 04:52Z reading: peak 521744384 B against a 512 MiB cap.
    text = props(peak=521744384, cap=536870912)
    assert mod.main([], run=fake_run(text)) == 2
    out = capsys.readouterr().out
    assert "RED" in out and "97%" in out


def test_exactly_at_ratio_is_red():
    code, _ = mod.evaluate(
        {"ActiveState": "active", "MemoryMax": str(100), "MemoryPeak": "90", "MemoryCurrent": "0"}, 0.9)
    assert code == 2


def test_inactive_scope_is_unknown_not_green(capsys):
    assert mod.main([], run=fake_run(props(state="failed"))) == 3
    out = capsys.readouterr().out
    assert "UNKNOWN" in out and "/proc/<pid>/cgroup" in out


def test_unlimited_cap_is_unknown():
    code, line = mod.evaluate(
        {"ActiveState": "active", "MemoryMax": "infinity", "MemoryPeak": "5", "MemoryCurrent": "0"}, 0.9)
    assert code == 3 and "no MemoryMax" in line


def test_unreadable_systemctl_is_unknown(capsys):
    assert mod.main([], run=fake_run("", returncode=1, stderr="no bus")) == 3
    assert "unreadable" in capsys.readouterr().err


def test_missing_property_is_unknown(capsys):
    assert mod.main([], run=fake_run("ActiveState=active\nMemoryMax=5\n")) == 3


def test_scope_and_ratio_are_arguments(capsys):
    assert mod.main(["--ratio", "0.99"], run=fake_run(props(peak=500 * MIB, cap=512 * MIB))) == 0

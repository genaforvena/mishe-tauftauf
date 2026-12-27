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

def test_a_single_failed_query_is_retried_within_the_bounded_window(tmp_path, monkeypatch):
    # Measured 2026-12-11: three delivery suites failed the real nvidia-smi assertion while
    # the card answered every direct query. One transient miss must not fail a promotion.
    counter = tmp_path / "calls"
    smi = fake_smi(tmp_path, f'n=$(cat {counter} 2>/dev/null || echo 0); echo $((n+1)) > {counter}; '
                            '[ "$n" -ge 1 ] && echo 11912')
    monkeypatch.setattr(gpu, "RETRY_S", 0.5)
    assert gpu.free_mib(smi) == 11912
    assert counter.read_text().strip() == "2"


def test_a_card_that_never_answers_stays_unknown_after_the_window(tmp_path, monkeypatch, capsys):
    smi = fake_smi(tmp_path, 'exit 9')
    monkeypatch.setattr(gpu, "RETRY_S", 0.3)
    assert gpu.free_mib(smi) is None
    assert gpu.main(["--smi", smi]) == gpu.UNKNOWN
    assert "UNKNOWN" in capsys.readouterr().out


def test_a_successful_empty_answer_is_not_retried(tmp_path, monkeypatch):
    # No compute apps is a real answer: retrying it would only slow the RED path.
    counter = tmp_path / "calls"
    smi = fake_smi(tmp_path, f'echo x >> {counter}; true')
    monkeypatch.setattr(gpu, "RETRY_S", 0.5)
    assert gpu.top_holder(smi) == ""
    assert len(counter.read_text().splitlines()) == 1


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

def test_red_names_the_holders_unit(tmp_path, capsys):
    # The socket-activated voice daemon churns pids (2026-12-14); the RED must
    # name its stable unit so a load decision judges the cause, not a dead pid.
    proc = tmp_path / "proc" / "22"
    proc.mkdir(parents=True)
    (proc / "cgroup").write_text(
        "0::/user.slice/user-1000.slice/user@1000.service/app.slice/mesh-voice-clone.service\n")
    inner = tmp_path / "proc"
    smi = fake_smi(
        tmp_path,
        'case "$1" in\n'
        '  --query-gpu*) echo 9769 ;;\n'
        '  *) printf "22, 2134 MiB\\n" ;;\n'
        'esac',
    )
    assert gpu.top_holder(smi, proc_root=str(inner)) == (
        "; top holder pid 22 using 2134 MiB (mesh-voice-clone.service)"
        " [outside mishe-plants.slice]")


def test_neighbour_holder_below_gate_stays_red(tmp_path, capsys, monkeypatch):
    # 2026-12-19: finest-tunes' tgft-wake@evaluator.service held ~3.9 GiB and left
    # ~8 GiB free; a 10 GiB load still does not fit, so the gate word must stay RED
    # (only the wake noise is damped by the gpu-free disposition, never the verdict).
    smi = fake_smi(tmp_path, 'echo 7983')
    monkeypatch.setattr(
        gpu, "top_holder",
        lambda path, proc_root="/proc":
            "; top holder pid 894692 using 3912 MiB"
            " (tgft-wake@evaluator.service) [neighbour plant]")
    assert gpu.main(["--smi", smi]) == gpu.RED
    out = capsys.readouterr().out
    assert "7983 MiB" in out and "[neighbour plant]" in out


def test_holder_unit_is_empty_when_unreadable(tmp_path):
    assert gpu.holder_unit("424242", proc_root=str(tmp_path / "proc")) == ""
    bad = tmp_path / "proc" / "7"
    bad.mkdir(parents=True)
    (bad / "cgroup").write_text("0::/user.slice/user-1000.slice/session.scope\n")
    assert gpu.holder_unit("7", proc_root=str(tmp_path / "proc")) == ""


def test_neighbour_plant_holder_is_tagged(tmp_path):
    # 2026-12-16: finest-tunes holds the shared card under tgft-plants.slice;
    # the RED must name it a neighbour plant so the resolver does not
    # re-investigate a sibling's workload as our own.
    proc = tmp_path / "proc" / "894692"
    proc.mkdir(parents=True)
    (proc / "cgroup").write_text(
        "0::/user.slice/user-1000.slice/user@1000.service/tgft.slice/"
        "tgft-plants.slice/tgft-row37-w50-topic.service\n")
    assert gpu.holder_is_neighbour("894692", proc_root=str(tmp_path / "proc")) is True
    smi = fake_smi(
        tmp_path,
        'case "$1" in\n'
        '  --query-gpu*) echo 5361 ;;\n'
        '  *) printf "894692, 6534 MiB\\n" ;;\n'
        'esac',
    )
    assert gpu.top_holder(smi, proc_root=str(tmp_path / "proc")) == (
        "; top holder pid 894692 using 6534 MiB "
        "(tgft-row37-w50-topic.service) [neighbour plant]")


def test_our_own_plants_holder_is_not_tagged_neighbour(tmp_path):
    proc = tmp_path / "proc" / "22"
    proc.mkdir(parents=True)
    (proc / "cgroup").write_text(
        "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
        "mishe-plants.slice/mesh-voice-clone.service\n")
    assert gpu.holder_is_neighbour("22", proc_root=str(tmp_path / "proc")) is False
    assert gpu.holder_origin("22", proc_root=str(tmp_path / "proc")) == ""
    assert gpu.holder_is_neighbour("424242", proc_root=str(tmp_path / "proc")) is False


def test_plain_transient_outside_our_slice_is_tagged_without_calling_it_neighbour(tmp_path):
    # 2026-12-17 16:01Z: finest-tunes' private scratch evaluation started
    # row37-w50-short-seed1.service with plain systemd-run --user; it ran in
    # app.slice, so the *-plants.slice test missed it (the RED named only the unit).
    proc = tmp_path / "proc" / "805322"
    proc.mkdir(parents=True)
    (proc / "cgroup").write_text(
        "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
        "row37-w50-short-seed1.service\n")
    assert gpu.holder_is_neighbour("805322", proc_root=str(tmp_path / "proc")) is False
    assert gpu.holder_origin("805322", proc_root=str(tmp_path / "proc")) == (
        " [outside mishe-plants.slice]")
    smi = fake_smi(
        tmp_path,
        'case "$1" in\n'
        '  --query-gpu*) echo 4621 ;;\n'
        '  *) printf "805322, 7274 MiB\\n" ;;\n'
        'esac',
    )
    assert gpu.top_holder(smi, proc_root=str(tmp_path / "proc")) == (
        "; top holder pid 805322 using 7274 MiB "
        "(row37-w50-short-seed1.service) [outside mishe-plants.slice]")


def test_holder_age_is_elapsed_from_proc_stat(tmp_path, monkeypatch):
    # 2026-12-27: two ~5 min gpu-free REDs from mesh-voice-clone.service, a
    # 300 s-idle holder; the RED should carry the process age so a resolver
    # can tell a fresh synth from one stuck past its idle exit.
    proc = tmp_path / "proc"
    (proc / "22").mkdir(parents=True)
    (proc / "stat").write_text("cpu  0 0 0\nbtime 100\n")
    # starttime field 22 = (1000 - 252 - 100) * 100 = 64800 ticks at 100 Hz
    (proc / "22" / "stat").write_text("22 (voice daemon) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 64800 20\n")
    monkeypatch.setattr(gpu.os, "sysconf", lambda _: 100)
    assert gpu.holder_age("22", proc_root=str(proc), now=1000.0) == ", age 252s"


def test_holder_age_is_empty_when_unreadable(tmp_path):
    assert gpu.holder_age("424242", proc_root=str(tmp_path / "proc")) == ""


def test_red_names_the_holders_age(tmp_path, monkeypatch):
    proc = tmp_path / "proc" / "22"
    proc.mkdir(parents=True)
    (proc / "cgroup").write_text(
        "0::/user.slice/user-1000.slice/user@1000.service/app.slice/mesh-voice-clone.service\n")
    (tmp_path / "proc" / "stat").write_text("btime 100\n")
    (proc / "stat").write_text("22 (voice) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 64800 20\n")
    monkeypatch.setattr(gpu.os, "sysconf", lambda _: 100)
    monkeypatch.setattr(gpu.time, "time", lambda: 1000.0)
    smi = fake_smi(
        tmp_path,
        'case "$1" in\n'
        '  --query-gpu*) echo 9769 ;;\n'
        '  *) printf "22, 2134 MiB\\n" ;;\n'
        'esac',
    )
    assert gpu.top_holder(smi, proc_root=str(tmp_path / "proc")) == (
        "; top holder pid 22 using 2134 MiB (mesh-voice-clone.service), age 252s"
        " [outside mishe-plants.slice]")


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

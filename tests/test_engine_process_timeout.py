"""A timed-out engine must not leave descendants alive, including new-session ones."""
import os
import time
from pathlib import Path

import pytest

from mishe_tauftauf.engine_process import run_bounded
from mishe_tauftauf.wake import EngineTimeout


def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            return handle.read().decode("ascii", "replace").rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


@pytest.mark.parametrize("spawn", ["sleep 600 &", "setsid sleep 600 &"],
                         ids=["same-group", "new-session"])
def test_timeout_reaps_grandchildren(tmp_path: Path, spawn: str):
    pidfile = tmp_path / "child.pid"
    script = f"{spawn} echo $! > {pidfile}; wait"
    with pytest.raises(EngineTimeout):
        run_bounded(["/bin/sh", "-c", script], env=dict(os.environ), cwd=tmp_path, timeout=2)
    deadline = time.monotonic() + 5
    pid = int(pidfile.read_text().strip())
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(pid), f"grandchild {pid} survived the timeout kill ({spawn})"


def test_a_cut_records_the_wake_memory_state_and_tree_size(tmp_path: Path):
    """The cut detail carries the measurement the 2026-12-15 first-output question lacked.

    A reader of the work record must be able to tell a squeezed wake (memory near its cap,
    many engine processes) from an idle one without a steward awake at the cut.

    The real cgroup is read, but its ``memory.max`` may legitimately be ``max``: the
    promotion cadence (``app.slice``) has no memory cap, and a test run inherits whatever
    group it is started in. An uncapped group must still report ``mem_mib``, ``mem_peak_mib``
    and ``procs``; only ``mem_max_mib`` is a cap and is absent when there is none. Pinning
    the cap here instead would make this test depend on the launcher's cgroup.
    """
    # No output at all: the first-output bound fires deterministically within a second.
    with pytest.raises(EngineTimeout) as caught:
        run_bounded(["/bin/sh", "-c", "sleep 600 & wait"], env=dict(os.environ), cwd=tmp_path,
                    timeout=10, first_output_s=1)
    assert caught.value.cut == "first_output"
    detail = caught.value.detail
    assert detail["mem_mib"] > 0
    assert detail["mem_peak_mib"] >= detail["mem_mib"]
    assert "mem_max_mib" not in detail or detail["mem_max_mib"] >= detail["mem_mib"]
    assert detail["procs"] >= 1, "the engine tree is counted at the cut, not read as empty"


def test_a_stall_cut_records_the_wake_memory_state_too(tmp_path: Path):
    """The stall cut is the most common silent cut, so it carries the same measurement.

    The engine prints one line and then sleeps in-process with no child: the progress loop
    is entered via ``first_output_s`` (a long bound that does not fire), sees growth, then
    cuts at ``stall_gap`` of silence. Before this, only first-output/hard-cap/idle cuts
    recorded memory, and the ledger's most frequent silent-cut reason was left unmeasured.
    """
    code = "import time; print('started', flush=True); time.sleep(600)"
    import sys
    with pytest.raises(EngineTimeout) as caught:
        run_bounded([sys.executable, "-c", code], env=dict(os.environ), cwd=tmp_path,
                    timeout=20, stall_gap=1, first_output_s=10,
                    stdout_to=tmp_path / "out.log")
    assert caught.value.cut == "stall"
    detail = caught.value.detail
    assert detail["idle_s"] >= 1
    assert detail["mem_mib"] > 0
    assert detail["mem_peak_mib"] >= detail["mem_mib"]
    assert "mem_max_mib" not in detail or detail["mem_max_mib"] >= detail["mem_mib"]
    assert "procs" in detail, "the engine tree is counted at the cut, not read as empty"


class _Process:
    """Just the one attribute _memory_state reads from the engine process."""
    pid = 1000


def test_memory_state_omits_what_it_cannot_read(monkeypatch):
    """An unreadable source is omitted from the detail, never written as a measured zero."""
    from mishe_tauftauf import engine_process

    monkeypatch.setattr(engine_process, "PROC_SELF_CGROUP", Path("/nonexistent/cgroup"))
    monkeypatch.setattr(engine_process, "_descendants", lambda pid: None)
    assert engine_process._memory_state(_Process()) == {}


def test_memory_state_reads_the_named_cgroup_fields(tmp_path, monkeypatch):
    """Each cgroup field is decoded from the wake's own group, and a missing one is skipped."""
    from mishe_tauftauf import engine_process

    group = tmp_path / "group"
    group.mkdir()
    (group / "memory.current").write_text("314572800\n")
    (group / "memory.max").write_text("2147483648\n")
    # no memory.peak written: that field must be absent, not zero
    cgroup_file = tmp_path / "cgroup"
    cgroup_file.write_text("0::/group\n")
    monkeypatch.setattr(engine_process, "PROC_SELF_CGROUP", cgroup_file)
    monkeypatch.setattr(engine_process, "CGROUP_ROOT", tmp_path)
    monkeypatch.setattr(engine_process, "_descendants", lambda pid: {pid, pid + 1})
    assert engine_process._memory_state(_Process()) == {
        "mem_mib": 300.0, "mem_max_mib": 2048.0, "procs": 2}

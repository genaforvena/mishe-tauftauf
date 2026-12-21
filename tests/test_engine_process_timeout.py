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


def test_a_stall_cut_records_the_wake_memory_state_too(tmp_path: Path, monkeypatch):
    """The stall cut is the most common silent cut, so it carries the same measurement.

    The engine prints one line and then sleeps in-process with no child: the progress loop
    is entered via ``first_output_s`` (a long bound that does not fire), sees growth, then
    cuts at ``stall_gap`` of silence. Before this, only first-output/hard-cap/idle cuts
    recorded memory, and the ledger's most frequent silent-cut reason was left unmeasured.
    """
    from mishe_tauftauf import engine_process

    monkeypatch.setattr(engine_process, "POLL_S", 0.2)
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


def test_persistent_omp_worker_daemon_is_not_a_tool_wait(monkeypatch):
    """An OMP worker daemon and its children must not defer stall/idle cuts as a tool child.

    2026-12-19 discover wake: an eval call started ``omp __omp_worker_daemon_broker``, which
    stayed alive for the engine; _awaiting_tools stayed true and the flagged loop ran to the
    2100 s hard cap instead of the 120 s loop-stall cut.
    """
    from mishe_tauftauf import engine_process, proc_table

    cmdlines = {
        2001: [b"/home/mesh-home/.local/bin/omp", b"__omp_worker_daemon_broker"],
        2002: [b"/bin/bash", b"-c", b"true"],
        2003: [b"node", b"/usr/lib/server.js"],
        2004: [b"/home/mesh-home/.local/bin/omp", b"__omp_worker_lsp_mux"],
        2005: [b"/home/mesh-home/.local/bin/omp", b"__omp_worker_js_eval_process"],
        2006: [b"/usr/bin/sleep", b"20"],
    }
    # 2002 is a bash job the broker spawned; 2004 is the lsp_mux worker under the broker, and
    # 2003 is a language server under lsp_mux.
    parents = {2001: 1000, 2002: 2001, 2003: 2004, 2004: 2001}
    parents[2005] = 1000  # the eval worker hangs off the engine itself, as observed live
    parents[2006] = 2005  # 2006 is the eval call's own child while it runs
    monkeypatch.setattr(proc_table, "cmdline_argv", cmdlines.get)
    monkeypatch.setattr(proc_table, "stat_ppid", parents.get)

    monkeypatch.setattr(engine_process, "_descendants", lambda pid: {2001})
    assert engine_process._awaiting_tools(_Process()) is False

    monkeypatch.setattr(engine_process, "_descendants", lambda pid: {2001, 2004, 2003})
    assert engine_process._awaiting_tools(_Process()) is False, "lsp_mux and its server are infrastructure"

    monkeypatch.setattr(engine_process, "_descendants", lambda pid: {2001, 2002})
    assert engine_process._awaiting_tools(_Process()) is True, "a bash job under the broker is a tool wait"

    monkeypatch.setattr(engine_process, "_descendants", lambda pid: {2001, 2004, 2002})
    assert engine_process._awaiting_tools(_Process()) is True, "a tool wait beside infrastructure still defers"

    # 2026-12-20 health wake, observed live: an eval call ran ``sleep`` under
    # ``__omp_worker_js_eval_process`` (ppid 3507521). The worker persists after the call, but
    # its children while it runs are the eval tool's own work, not infrastructure to prune.
    monkeypatch.setattr(engine_process, "_descendants", lambda pid: {2005, 2006})
    assert engine_process._awaiting_tools(_Process()) is True, "an eval child under js_eval_process is a tool wait"


def test_unknown_child_cmdline_stays_a_tool_wait(monkeypatch):
    """An unreadable child identity is treated as a live tool, never silently pruned."""
    from mishe_tauftauf import engine_process, proc_table

    monkeypatch.setattr(proc_table, "cmdline_argv", lambda pid: None)
    monkeypatch.setattr(engine_process, "_descendants", lambda pid: {3001})
    assert engine_process._awaiting_tools(_Process()) is True


def test_a_flagged_tool_loop_is_cut_after_the_loop_stall_gap(tmp_path: Path, monkeypatch):
    """A repeated tool call that has been flagged as a loop is cut at LOOP_STALL_GAP_S of silence.

    2026-12-19 rust-plan (inkling-2-mini): the same sed ran 134 times, flagged, then waited the
    full 600 s stall gap before the cut. The engine prints one identical call per line (more
    than the loop window), then sleeps with no child; with the loop gap shortened the cut must
    come in seconds, not at the 30 s ordinary stall gap used here.
    """
    import sys
    import time
    from mishe_tauftauf import engine_boundary, engine_process

    monkeypatch.setattr(engine_process, "LOOP_STALL_GAP_S", 2.0)
    monkeypatch.setattr(engine_process, "POLL_S", 0.2)
    line = ('{"type":"tool_execution_start","toolCallId":"%s","toolName":"bash",'
            '"args":{"command":"sed -n 1p x"}}')
    code = (
        "import sys, time\n"
        f"for i in range({engine_boundary.REPEAT_WINDOW + 5}):\n"
        f"    print({line!r} % ('c%d' % i), flush=True)\n"
        "time.sleep(600)\n"
    )
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        engine_process.run_bounded([sys.executable, "-c", code], env=dict(os.environ), cwd=tmp_path,
                                   timeout=40, stall_gap=30, first_output_s=10,
                                   stdout_to=tmp_path / "out.log")
    assert caught.value.cut == "stall"
    assert "(tool loop)" in str(caught.value)
    assert time.monotonic() - started < 20, "the loop gap cut, not the 30 s ordinary stall gap"


def test_a_flagged_loop_past_the_deadline_is_cut_at_the_loop_gap(tmp_path: Path, monkeypatch):
    """A flagged loop past the soft deadline is cut at LOOP_STALL_GAP_S, not the plain idle gap.

    Measured 2026-12-20 from the retained streams: all 7 cut wakes of the last 7 days whose
    tool loop was still flagged had zero counted progress after the flag (2 hard caps, 5
    stalls), and one hard cap held promotion 2108aec064ee's fence for 35 min. The pre-deadline
    cut already used the short loop gap; the post-deadline idle cut used IDLE_GAP_S, so a
    flagged loop kept its dispatch slot 300 s on silence that never counted as progress.
    """
    import sys
    import time
    from mishe_tauftauf import engine_boundary, engine_process

    # The engine must cross the deadline with counted progress first: the same repeated call
    # BEFORE the deadline would be cut by the pre-deadline loop gap instead (the test above).
    monkeypatch.setattr(engine_process, "LOOP_STALL_GAP_S", 2.0)
    monkeypatch.setattr(engine_process, "POLL_S", 0.2)
    line = ('{"type":"tool_execution_start","toolCallId":"%s","toolName":"bash",'
            '"args":{"command":"sed -n 1p x"}}')
    code = (
        "import sys, time\n"
        "for i in range(4):\n"
        "    print('working %d' % i, flush=True)\n"
        "    time.sleep(0.8)\n"
        f"for i in range({engine_boundary.REPEAT_WINDOW + 5}):\n"
        f"    print({line!r} % ('c%d' % i), flush=True)\n"
        "time.sleep(600)\n"
    )
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        engine_process.run_bounded([sys.executable, "-c", code], env=dict(os.environ),
                                   cwd=tmp_path, timeout=2, stall_gap=600,
                                   hard_timeout=60, idle_gap=30,
                                   stdout_to=tmp_path / "out.log")
    assert caught.value.cut == "idle_gap", "the post-deadline idle cut fired"
    assert "(tool loop)" in str(caught.value)
    assert caught.value.detail["looping"] is True
    assert time.monotonic() - started < 15, "the loop gap cut, not the 30 s idle gap"


def test_a_deferred_idle_check_keeps_the_silence_clock(tmp_path: Path, monkeypatch):
    """A hard cap after deferred idle checks must report the real silence, not one idle gap.

    2026-12-19 discover: a flagged loop ran 29+ minutes with the OMP worker daemon as a live
    child, every post-deadline idle check deferred, and the hard-cap record carried idle_s 297.4
    because each deferred check reset the growth clock. checks/wake-waste.py reads a cap under
    one idle gap as "busy at cutoff", so the ledger could not tell this from a producing wake.
    """
    import sys
    import time
    from mishe_tauftauf import engine_process

    monkeypatch.setattr(engine_process, "POLL_S", 0.2)
    code = (
        "import subprocess, time\n"
        "print('real output', flush=True)\n"
        "subprocess.Popen(['sleep', '60'])\n"
        "time.sleep(60)\n"
    )
    idle_gap = 1.0
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        engine_process.run_bounded([sys.executable, "-c", code], env=dict(os.environ),
                                    cwd=tmp_path, timeout=1, stall_gap=600,
                                    hard_timeout=5, idle_gap=idle_gap,
                                    stdout_to=tmp_path / "out.log")
    assert caught.value.cut == "hard_cap"
    detail = caught.value.detail
    assert detail["awaiting_tools"] is True, "the live child deferred the idle cut in this run"
    silence = time.monotonic() - started
    assert detail["idle_s"] > idle_gap + 1, (
        f"idle_s {detail['idle_s']} is one idle gap, not the {silence:.1f}s of silence")


def test_a_deferred_idle_wait_sleeps_instead_of_spinning(tmp_path: Path, monkeypatch):
    """A deferred idle check must wait for its next recheck, not poll the process table flat out.

    The silence clock is kept (the test above), so the recheck boundary has to come from the
    check time; deriving it from the unchanged growth clock put it in the past and the loop
    spun on process.poll() until the hard cap.
    """
    import sys
    from mishe_tauftauf import engine_process

    monkeypatch.setattr(engine_process, "POLL_S", 0.2)
    calls = []
    real = engine_process._awaiting_tools

    def counted(process):
        calls.append(1)
        return real(process)

    monkeypatch.setattr(engine_process, "_awaiting_tools", counted)
    code = (
        "import subprocess, time\n"
        "print('real output', flush=True)\n"
        "subprocess.Popen(['sleep', '60'])\n"
        "time.sleep(60)\n"
    )
    with pytest.raises(EngineTimeout) as caught:
        engine_process.run_bounded([sys.executable, "-c", code], env=dict(os.environ),
                                    cwd=tmp_path, timeout=1, stall_gap=600,
                                    hard_timeout=3, idle_gap=1.0,
                                    stdout_to=tmp_path / "out.log")
    assert caught.value.cut == "hard_cap"
    assert len(calls) < 100, f"{len(calls)} tree reads in 3 s: the deferred wait spun"

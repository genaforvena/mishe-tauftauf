"""Wait-tool heartbeats are not progress (docs wake 2026-11-13, cut at the 3600 s hard cap).

A mind stuck in a wait on a subagent that never returns keeps writing ``tool_execution_update``
heartbeat lines while a live child is alive. Those lines must not extend the run past the soft
deadline, and a silent child-wait is cut once the bounded grace after the soft deadline ends.

The exception is a heartbeat whose async job advanced its own counters: that wait is on a
subagent that is working. Genome wake 2026-11-17 03:47Z was cut at 600 s of silence while its
review subagent was on its 74th tool call, and the review was discarded.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mishe_tauftauf import engine_process as proc
from mishe_tauftauf.wake import EngineTimeout

HEARTBEAT = '{"type":"tool_execution_update","toolName":"wait"}'
HEARTBEATS_FOREVER = (
    "import time\n"
    f"for i in range(300):\n    print({HEARTBEAT!r}, flush=True)\n    time.sleep(0.2)\n"
)
HEARTBEATS_WHILE_CHILD_WAITS = (
    "import subprocess, sys, time\n"
    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    f"for i in range(300):\n    print({HEARTBEAT!r}, flush=True)\n    time.sleep(0.2)\n"
)

# An engine that first says something real, then only reports its async job. With advancing
# counters it is working and must survive; with frozen ones it must read as silence.
JOB_SCRIPT = (
    "import json, time\n"
    "print(json.dumps({{'type': 'tool_execution_start', 'toolName': 'task'}}, separators=(',', ':')))\n"
    "for i in range({rounds}):\n"
    "    count = {step}\n"
    "    row = {{'type': 'tool_execution_update', 'toolName': 'task', 'partialResult':\n"
    "           {{'details': {{'progress': [{{'id': 'DutyReview', 'status': 'running',\n"
    "            'toolCount': count, 'requests': count, 'tokens': count * 1000}}]}}}}}}\n"
    "    print(json.dumps(row, separators=(',', ':')), flush=True)\n"
    "    time.sleep(0.2)\n"
)
ADVANCING_JOB = JOB_SCRIPT.format(rounds=8, step="i + 1")
FROZEN_JOB = JOB_SCRIPT.format(rounds=300, step="1")


def job_heartbeat(tool_count: int, *, job: str = "DutyReview") -> str:
    row = {"type": "tool_execution_update", "toolName": "task", "partialResult": {"details": {
        "progress": [{"id": job, "status": "running", "toolCount": tool_count,
                      "requests": tool_count, "tokens": tool_count * 1000}]}}}
    return json.dumps(row, separators=(",", ":")) + "\n"


def wait_heartbeat(duration_ms: int) -> str:
    row = {"type": "tool_execution_update", "toolName": "wait", "partialResult": {"details": {
        "op": "wait", "jobs": [{"id": "DutyReview", "status": "running",
                                "durationMs": duration_ms}]}}}
    return json.dumps(row, separators=(",", ":")) + "\n"


def test_the_reader_counts_real_output_and_not_heartbeats(tmp_path: Path):
    out = tmp_path / "stream"
    reader = proc._ProgressReader(out)
    assert reader.poll() is None  # file not created yet: no output to watch
    out.write_bytes((HEARTBEAT + "\n").encode() * 3)
    assert reader.poll() == 0
    out.write_bytes((HEARTBEAT + "\n").encode() * 3 + b"real output\n")
    assert reader.poll() == len(b"real output\n")


def test_a_repeated_job_heartbeat_is_silence_but_an_advancing_one_is_progress(tmp_path: Path):
    out = tmp_path / "stream"
    reader = proc._ProgressReader(out)
    first = job_heartbeat(11)
    out.write_bytes(first.encode())
    assert reader.poll() == 0, "the first sighting of a job only records its counters"
    out.write_bytes((first * 2).encode())
    assert reader.poll() == 0, "a repeated running job advanced nothing"
    advancing = job_heartbeat(12)
    out.write_bytes((first * 2 + advancing).encode())
    assert reader.poll() == len(advancing), "a job on its next tool call is progress"


@pytest.mark.parametrize("partial", ["oops", 7, [1, 2], {"details": "scalar"}])
def test_a_malformed_heartbeat_partial_result_is_silence_not_an_exception(tmp_path: Path, partial):
    # The independent finding on e517ca20: a truthy non-object partialResult made .get('details')
    # raise AttributeError out of progress_bytes and _ProgressReader.poll, so the wake failed with
    # unknown effect instead of a bounded EngineTimeout. Fixed in 894e1f1b; that code-only fix
    # had no regression test. The scalar-details case also locks in the existing details guard.
    line = (json.dumps({"type": "tool_execution_update", "toolName": "task",
                        "partialResult": partial}, separators=(",", ":")) + "\n").encode()
    jobs: dict = {}
    states: dict = {}
    progress, consumed = proc.engine_boundary.progress_bytes(line, jobs, states)
    assert (progress, consumed) == (0, len(line))
    assert jobs == {} and states == {}
    out = tmp_path / "stream"
    out.write_bytes(line)
    reader = proc._ProgressReader(out)
    assert reader.poll() == 0, "a malformed heartbeat must not count as progress"
    assert reader.jobs == {} and reader.job_states == {}


def test_a_wait_ping_whose_durations_advance_is_still_silence(tmp_path: Path):
    out = tmp_path / "stream"
    reader = proc._ProgressReader(out)
    first = wait_heartbeat(5000)
    out.write_bytes((first + wait_heartbeat(5000)).encode())
    assert reader.poll() == 0
    out.write_bytes((first + wait_heartbeat(5000) + wait_heartbeat(500000)).encode())
    assert reader.poll() == 0, "wall-clock durations of a frozen wait are not work"


def test_a_working_subagent_heartbeat_holds_the_engine(tmp_path: Path):
    out = tmp_path / "stream"
    started = time.monotonic()
    code = proc.run_bounded([sys.executable, "-c", ADVANCING_JOB], env=dict(os.environ),
                            cwd=tmp_path, timeout=1, stdout_to=out, hard_timeout=30,
                            idle_gap=1.0, stall_gap=1.0)
    elapsed = time.monotonic() - started
    assert code == 0, "advancing job counters must not be cut as a stall"
    assert elapsed >= 1.2, "the run must outlive the soft deadline on its job's progress"


def test_a_frozen_subagent_heartbeat_is_cut_as_silence(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", FROZEN_JOB], env=dict(os.environ),
                         cwd=tmp_path, timeout=30, stdout_to=out, hard_timeout=60,
                         idle_gap=1.0, stall_gap=1.0)
    elapsed = time.monotonic() - started
    assert "silent 1s" in str(caught.value)
    assert elapsed < 12, f"a frozen job was tolerated {elapsed:.1f}s"


def test_output_already_on_disk_at_the_first_poll_is_still_cut_as_stall(tmp_path: Path, monkeypatch):
    """A child that speaks before wait_bounded's first poll and then hangs is cut at stall_gap.

    The 50d0d75f delivery check caught the race: when the child wrote its real line before the
    runner took its initial progress reading, last_growth stayed at start, so the pre-deadline
    stall branch read the run as never having produced output and waited out the soft deadline.
    """
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    out = tmp_path / "stream"
    with open(out, "wb") as handle:
        process = subprocess.Popen([sys.executable, "-c", FROZEN_JOB], env=dict(os.environ),
                                   cwd=tmp_path, stdin=subprocess.DEVNULL, stdout=handle,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    try:
        deadline = time.monotonic() + 5
        while out.stat().st_size == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert out.stat().st_size > 0, "the child never wrote its first line"
        started = time.monotonic()
        with pytest.raises(EngineTimeout) as caught:
            proc.wait_bounded(process, timeout=30, watched=out, hard_timeout=60,
                              idle_gap=1.0, stall_gap=1.0)
        elapsed = time.monotonic() - started
    finally:
        if process.poll() is None:
            proc._kill_group(process)
    assert "silent 1s" in str(caught.value)
    assert elapsed < 12, f"a frozen job whose output arrived early was tolerated {elapsed:.1f}s"


def test_the_reader_waits_for_a_complete_line(tmp_path: Path):
    out = tmp_path / "stream"
    reader = proc._ProgressReader(out)
    out.write_bytes(b"partial")
    assert reader.poll() == 0
    out.write_bytes(b"partial line\n")
    assert reader.poll() == len(b"partial line\n")


def test_heartbeats_alone_do_not_hold_an_engine_past_the_soft_deadline(tmp_path: Path):
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", HEARTBEATS_FOREVER], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, hard_timeout=30, idle_gap=1.0)
    assert "hard cap" not in str(caught.value)
    assert time.monotonic() - started < 10, "heartbeats kept the engine running"


def test_a_silent_child_wait_is_cut_after_the_bounded_grace(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    monkeypatch.setattr(proc, "TOOL_WAIT_GRACE_S", 0.6)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", HEARTBEATS_WHILE_CHILD_WAITS], env=dict(os.environ),
                         cwd=tmp_path, timeout=0.5, stdout_to=out, hard_timeout=60, idle_gap=0.5)
    elapsed = time.monotonic() - started
    assert "hard cap" not in str(caught.value), "the stuck wait ran to the hard cap"
    assert 1.0 <= elapsed < 8, f"the stuck wait was cut {elapsed:.1f}s in, not at soft + grace"
    assert caught.value.cut == "tool_wait_grace", "a live wait past grace must not be labelled a silent idle"


# A live child from the start, real output for a while, then silence. The grace must run
# from when the wait was first seen, not from the soft deadline: keyed to the deadline, a
# wait first observed late in the wake gets no grace at all (2026-12-20: the two retained
# tool_wait_grace rows were cut at soft + 600 s, one a silent model turn and one a 1020 s
# bash job the wait was correctly waiting on).
LATE_WAIT = (
    "import subprocess, sys, time\n"
    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "for i in range(5):\n"
    "    print('working %d' % i, flush=True)\n"
    "    time.sleep(0.2)\n"
    "time.sleep(60)\n"
)


def test_the_grace_runs_from_when_the_wait_was_seen(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "POLL_S", 0.1)
    monkeypatch.setattr(proc, "TOOL_WAIT_GRACE_S", 1.0)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", LATE_WAIT], env=dict(os.environ),
                         cwd=tmp_path, timeout=0.5, stdout_to=out, hard_timeout=30,
                         idle_gap=0.4, stall_gap=10)
    elapsed = time.monotonic() - started
    assert caught.value.cut == "tool_wait_grace"
    # The wait is first seen about 1.4 s in (last real output at 1.0 s, idle gap 0.4 s),
    # so the grace ends near 2.4 s. Keyed to the deadline (0.5 + 1.0) it ended near 1.8 s.
    assert elapsed >= 2.2, f"the wait was cut {elapsed:.1f}s in, before its own grace ran out"


# A live child, real output, silence, then another real output burst, then silence again.
# The second silence must get its own grace, not inherit the first wait's near-expired one.
TWO_SILENCES = (
    "import subprocess, sys, time\n"
    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "print('first', flush=True)\n"
    "time.sleep(1.2)\n"
    "print('second', flush=True)\n"
    "time.sleep(60)\n"
)


def test_each_silence_starts_its_own_grace(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "POLL_S", 0.1)
    monkeypatch.setattr(proc, "TOOL_WAIT_GRACE_S", 1.0)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", TWO_SILENCES], env=dict(os.environ),
                         cwd=tmp_path, timeout=0.5, stdout_to=out, hard_timeout=30,
                         idle_gap=0.4, stall_gap=10)
    elapsed = time.monotonic() - started
    assert caught.value.cut == "tool_wait_grace"
    # The second silence starts about 1.2 s in, so its grace ends near 2.2 s. Inheriting
    # the first wait's clock (started about 0.4 s in) would have cut near 1.4 s.
    assert elapsed >= 2.0, f"the second silence inherited the first grace ({elapsed:.1f}s)"


# A table that cannot be read is UNKNOWN, not "no children": the stall cut that acts on it
# discarded a live wake at 600 s of silence (genome 2026-11-17 19:04Z, its bash job still
# reported running). Only a confirmed empty tree may end a silent run early.
OUTPUT_THEN_SILENT = (
    "import time\n"
    "print('real output', flush=True)\n"
    "time.sleep(60)\n"
)


def test_an_unreadable_process_table_does_not_cut_a_silent_engine_early(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc.proc_table, "children_by_parent", lambda: None)
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    monkeypatch.setattr(proc, "TOOL_WAIT_GRACE_S", 0.6)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", OUTPUT_THEN_SILENT], env=dict(os.environ),
                         cwd=tmp_path, timeout=1, stdout_to=out, hard_timeout=60,
                         idle_gap=0.5, stall_gap=1.0)
    elapsed = time.monotonic() - started
    assert "silent" not in str(caught.value), "an unknown child table was read as childless"
    assert "exceeded 1s" in str(caught.value)
    assert elapsed >= 1.5, f"the run was cut {elapsed:.1f}s in, before its soft deadline"


def test_a_confirmed_childless_engine_is_still_cut_at_the_stall_gap(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc.proc_table, "children_by_parent", lambda: {})
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", OUTPUT_THEN_SILENT], env=dict(os.environ),
                         cwd=tmp_path, timeout=30, stdout_to=out, hard_timeout=60,
                         idle_gap=1.0, stall_gap=1.0)
    elapsed = time.monotonic() - started
    assert str(caught.value) == "silent 1s before the 30s deadline (no live child)"
    assert elapsed < 12, f"a childless silent engine was tolerated {elapsed:.1f}s"


# A backgrounded bash job reports status=running in the wait tool's details.jobs but is not an
# OS descendant of the engine, so _awaiting_tools cannot see it. Its wall-clock durationMs still
# advances, which is why counters-only progress accounting ignored it (genome 2026-11-17 19:04Z).
RUNNING_JOB_WAIT = (
    "import json, time\n"
    "print('real output', flush=True)\n"
    "for i in range(120):\n"
    "    row = {'type':'tool_execution_update','toolName':'wait','partialResult':"
    "{'details':{'op':'wait','jobs':[{'id':'bg_1','type':'bash','status':'running',"
    "'durationMs':i*1000}]}}}\n"
    "    print(json.dumps(row, separators=(',',':')), flush=True)\n"
    "    time.sleep(0.05)\n"
)
BRIEF_JOB_WAIT = (
    "import json, time\n"
    "print('real output', flush=True)\n"
    "for i in range(4):\n"
    "    row = {'type':'tool_execution_update','toolName':'wait','partialResult':"
    "{'details':{'op':'wait','jobs':[{'id':'bg_1','type':'bash','status':'running',"
    "'durationMs':i*1000}]}}}\n"
    "    print(json.dumps(row, separators=(',',':')), flush=True)\n"
    "    time.sleep(0.05)\n"
    "time.sleep(10)\n"
)


def test_a_wait_heartbeat_decodes_its_running_job_state(tmp_path: Path):
    states: dict = {}
    proc.engine_boundary.progress_bytes(wait_heartbeat(9000).encode(), {}, states)
    assert states == {"DutyReview": "running"}


def test_a_running_job_with_an_empty_child_table_defers_the_stall_cut(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    monkeypatch.setattr(proc.proc_table, "children_by_parent", lambda: {})
    monkeypatch.setattr(proc, "TOOL_WAIT_GRACE_S", 0.6)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", RUNNING_JOB_WAIT], env=dict(os.environ),
                         cwd=tmp_path, timeout=1, stdout_to=out, hard_timeout=5,
                         idle_gap=0.5, stall_gap=0.5)
    elapsed = time.monotonic() - started
    assert "silent" not in str(caught.value), "a running wait job was cut as an early stall"
    assert caught.value.cut == "tool_wait_grace"
    assert elapsed >= 1.0, f"the running job did not defer the cut past the soft deadline ({elapsed:.1f}s)"


def test_a_wait_seen_before_the_soft_deadline_is_cut_at_the_soft_deadline_not_the_hard_cap(
        tmp_path: Path, monkeypatch):
    """Witness 2026-12-27 08:33Z: wait_start was only set inside idle_cut() at the soft deadline,
    so its 600 s grace ran from there and the 300 s softer hard cap fired first (cut hard_cap
    at 35 min instead of tool_wait_grace at 30 min)."""
    monkeypatch.setattr(proc, "POLL_S", 0.1)
    monkeypatch.setattr(proc.proc_table, "children_by_parent", lambda: {})
    monkeypatch.setattr(proc, "TOOL_WAIT_GRACE_S", 0.5)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", RUNNING_JOB_WAIT], env=dict(os.environ),
                         cwd=tmp_path, timeout=0.8, stdout_to=out, hard_timeout=1.1,
                         idle_gap=0.3, stall_gap=0.3)
    elapsed = time.monotonic() - started
    assert caught.value.cut == "tool_wait_grace", (
        f"a wait first seen before the deadline ran to {caught.value.cut} at {elapsed:.2f}s")
    assert elapsed < 1.05, f"the wait outlived the soft deadline plus its grace ({elapsed:.2f}s)"


def test_a_job_that_stops_heartbeating_expires_and_the_stall_cut_fires(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    monkeypatch.setattr(proc.proc_table, "children_by_parent", lambda: {})
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", BRIEF_JOB_WAIT], env=dict(os.environ),
                         cwd=tmp_path, timeout=30, stdout_to=out, hard_timeout=60,
                         idle_gap=1.0, stall_gap=1.0)
    elapsed = time.monotonic() - started
    assert "silent 1s" in str(caught.value), "a stale running job blocked the stall cut"
    assert elapsed < 8, f"a stopped job held the engine {elapsed:.1f}s"


# One running-job heartbeat, then only reasoning deltas (not progress, no job state). Ordinary
# output must not refresh the job's claim, or the docs 2026-11-13 hard-cap class returns.
STALE_JOB_WITH_THINKING = (
    "import json, time\n"
    "print('real output', flush=True)\n"
    "print(json.dumps({'type':'tool_execution_update','toolName':'wait','partialResult':"
    "{'details':{'jobs':[{'id':'bg_1','status':'running'}]}}},separators=(',',':')), flush=True)\n"
    "for i in range(200):\n"
    "    print(json.dumps({'type':'message_update','assistantMessageEvent':"
    "{'type':'thinking_delta'}},separators=(',',':')), flush=True)\n"
    "    time.sleep(0.05)\n"
)


def test_ordinary_output_does_not_refresh_a_stale_running_job(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    monkeypatch.setattr(proc.proc_table, "children_by_parent", lambda: {})
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", STALE_JOB_WITH_THINKING], env=dict(os.environ),
                         cwd=tmp_path, timeout=30, stdout_to=out, hard_timeout=60,
                         idle_gap=1.0, stall_gap=0.5)
    elapsed = time.monotonic() - started
    assert "silent 0.5s" in str(caught.value), "non-heartbeat output kept a stale job alive"
    assert elapsed < 8, f"a stale job held the engine {elapsed:.1f}s"


def wait_end(jobs) -> str:
    row = {"type": "tool_execution_end", "toolName": "wait",
           "result": {"details": {"jobs": jobs}}}
    return json.dumps(row, separators=(",", ":")) + "\n"


def async_notice(job_id: str) -> str:
    row = {"type": "message_end", "message": {"role": "custom",
           "customType": "async-result",
           "details": {"jobs": [{"jobId": job_id, "type": "bash"}]}}}
    return json.dumps(row, separators=(",", ":")) + "\n"


def test_a_wait_end_snapshot_clears_a_running_job(tmp_path: Path):
    # rust-plan 2026-12-15 bg_5: its wait heartbeat said running, then the
    # tool_execution_end snapshot said completed. The stale running claim must
    # not keep deferring a silent-engine cut once the snapshot has landed.
    states: dict = {}
    data = (wait_heartbeat(1000)
            + wait_end([{"id": "bg_5", "status": "completed"},
                        {"id": "bg_6", "status": "running"}])).encode()
    proc.engine_boundary.progress_bytes(data, {}, states)
    assert states == {"DutyReview": "running", "bg_5": "completed", "bg_6": "running"}
    out = tmp_path / "stream"
    out.write_bytes(data)
    reader = proc._ProgressReader(out)
    reader.poll()
    assert reader.job_states["bg_5"] == "completed"
    assert reader.awaiting_job(time.monotonic(), 3600) is True  # bg_6: genuinely running


def test_an_async_result_notice_clears_a_running_job(tmp_path: Path):
    # genome 2026-12-15 bg_5: the async-result notice (jobId, no status) was the
    # only completion its stream recorded; it must clear the running claim.
    states: dict = {}
    data = (wait_heartbeat(1000) + async_notice("DutyReview")).encode()
    proc.engine_boundary.progress_bytes(data, {}, states)
    assert states == {"DutyReview": "completed"}
    out = tmp_path / "stream"
    out.write_bytes(data)
    reader = proc._ProgressReader(out)
    reader.poll()
    assert reader.awaiting_job(time.monotonic(), 3600) is False


def test_completion_lines_still_count_as_progress(tmp_path: Path):
    end = wait_end([{"id": "bg_5", "status": "completed"}]).encode()
    notice = async_notice("bg_5").encode()
    progress, consumed = proc.engine_boundary.progress_bytes(end + notice, {}, {})
    assert (progress, consumed) == (len(end) + len(notice), len(end) + len(notice))
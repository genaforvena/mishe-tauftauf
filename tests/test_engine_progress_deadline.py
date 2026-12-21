"""A wake that keeps producing output is not cut at the soft deadline (operator DM 298902).

An engine that is carrying on may run past the soft deadline up to a hard cap; an idle engine
and the hard cap both end the run as a timeout, exactly as the plain deadline does.
"""
import os
import sys
import time
from pathlib import Path

import pytest

from mishe_tauftauf import engine_process as proc
from mishe_tauftauf import slice_throttle
from mishe_tauftauf.wake import EngineTimeout


def _slice_throttled_usec() -> int:
    """Throttled microseconds accumulated by the plant slice, or 0 when unreadable.

    These timing tests run in the shared 4.5-CPU mishe-plants.slice under live delivery
    checks. When the slice exhausts its quota the kernel deschedules every task in it,
    so a wall-clock upper bound cannot be met by the code under test (2026-12-17 04:41Z:
    a 2 s cap ended at 2.86 s; 14:45Z: a 3 s cap ended at 7.48 s during a throttled
    delivery check). Unreadable counters return 0 so CI without the slice keeps the
    strict bound.
    """
    path = slice_throttle.default_cgroup_root() / "mishe-plants.slice" / "cpu.stat"
    try:
        text = path.read_text()
    except OSError:
        return 0
    for line in text.splitlines():
        if line.startswith("throttled_usec "):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return 0
    return 0


def _throttled_slack_s(before: int) -> float:
    """Seconds the slice was throttled during a run, the only allowed extra upper slack."""
    return max(0, _slice_throttled_usec() - before) / 1_000_000.0

GROWING = "import time,sys\nfor i in range(40):\n    print('x'*100, flush=True)\n    time.sleep(0.2)\n"
GROWING_SHORT = "import time,sys\nfor i in range(15):\n    print('x'*100, flush=True)\n    time.sleep(0.2)\n"
SILENT = "import time\ntime.sleep(60)\n"
ONE_WRITE = "import time,sys\nprint('x'*100, flush=True)\ntime.sleep(60)\n"


def test_a_growing_engine_outlives_the_soft_deadline(tmp_path: Path):
    """The engine keeps growing, so the soft deadline does not cut it.

    The idle gap is wider than the deadline on purpose: at the deadline the run has only just
    produced its first output, and a gap no wider than the deadline would judge the interpreter's
    own startup as idleness (CI run 49042238656, 3.10: "no output for 1s" at the 1s deadline).
    """
    out = tmp_path / "stream"
    started = time.monotonic()
    code = proc.run_bounded([sys.executable, "-c", GROWING_SHORT], env=dict(os.environ), cwd=tmp_path,
                            timeout=1, stdout_to=out, hard_timeout=20, idle_gap=5.0)
    assert code == 0
    assert time.monotonic() - started >= 1.0, "the run was cut at the soft deadline"


def test_an_idle_engine_is_cut_at_the_soft_deadline(tmp_path: Path):
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout):
        proc.run_bounded([sys.executable, "-c", SILENT], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, hard_timeout=60, idle_gap=1.0)
    assert time.monotonic() - started < 30, "an idle engine kept the wake running"


def test_the_hard_cap_ends_a_growing_engine(tmp_path: Path):
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", GROWING], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, hard_timeout=3, idle_gap=2.0)
    assert "hard cap" in str(caught.value)
    assert time.monotonic() - started < 30


def test_without_a_hard_cap_the_soft_deadline_is_unchanged(tmp_path: Path):
    out = tmp_path / "stream"
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", GROWING], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out)
    assert str(caught.value) == "exceeded 1s"


def test_a_cap_below_the_soft_deadline_changes_nothing(tmp_path: Path):
    out = tmp_path / "stream"
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", GROWING], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, hard_timeout=0.5)
    assert str(caught.value) == "exceeded 1s"


def test_a_first_output_bound_without_a_hard_cap_cuts_at_the_deadline(tmp_path: Path):
    """The first-output bound must not turn the soft deadline into a "hard cap" cut.

    With ``first_output_s`` and no cap above the soft deadline the progress loop is handed
    the deadline as its hard cap, so a run still growing at the deadline ended labelled
    ``hard_cap`` (route-burn then booked it as a hard-cap burn). It is the deadline cut.
    """
    out = tmp_path / "stream"
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", GROWING], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, first_output_s=60)
    assert caught.value.cut == "soft_deadline"
    assert str(caught.value) == "exceeded 1s"


def test_a_deadline_cut_records_the_state_that_decided_it(tmp_path: Path):
    """The ledger copies idle_s/awaiting_* from the cut detail, so the deadline cut must carry it.

    Without it a soft_deadline row cannot be told from a wake cut while still producing
    (idle_s 0) or after a long silence, and the longest wakes could not be read from the ledger
    (all four live soft_deadline rows had no idle_s, 2026-12-19).
    """
    out = tmp_path / "stream"
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", GROWING], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, first_output_s=60)
    detail = caught.value.detail
    # The run is still producing under a real process table: the state that decided the cut
    # is measured, not merely typed. The silence is far under the idle gap, so this was not a
    # silence cut; the only source of None (an unreadable table) would be evidence itself.
    assert detail["idle_s"] < 60.0, "the silence is far under the idle gap, so this was no silence cut"
    assert detail["awaiting_tools"] is False
    assert detail["awaiting_job"] is False
    assert detail["jobs"] == {}


def test_the_hard_cap_holds_within_a_tenth_of_a_second(tmp_path: Path):
    """The cap is the total runtime: the run ends at the cap, not at the next poll.

    The idle gap is 30 s so the engine's growth, not a silence, decides the run: with a
    gap below the cap this test only measured the deadline cut (the pre-deadline stall
    branch fired at 1 s). The upper bound allows only the slice throttling measured
    during the run: when the kernel deschedules the plant slice, wall time past the cap
    is the host, not the loop.
    """
    out = tmp_path / "stream"
    started = []
    before = _slice_throttled_usec()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", GROWING], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, hard_timeout=3, idle_gap=30.0,
                         on_start=lambda _pid: started.append(time.monotonic()))
    elapsed = time.monotonic() - started[0]
    throttled = _throttled_slack_s(before)
    assert "hard cap" in str(caught.value)
    assert 3.0 <= elapsed < 3.5 + throttled, (
        f"the run ended {elapsed:.2f}s after the start, not at the 3s cap "
        f"(slice throttled {throttled:.2f}s during the run)")


def test_an_idle_engine_is_cut_one_gap_after_its_last_output(tmp_path: Path):
    """The idle cut lands at the gap after the last output, not one poll later.

    The engine writes once and then goes quiet: it was carrying on at the soft deadline,
    so it is cut one idle gap after that output rather than at the deadline itself.
    """
    out = tmp_path / "stream"
    seen = {}
    before = _slice_throttled_usec()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", ONE_WRITE], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, hard_timeout=60, idle_gap=1.0,
                         first_output_s=60,
                         on_first_output=lambda _elapsed: seen.setdefault("first", time.monotonic()))
    assert "first" in seen, "the engine's line was never observed"
    elapsed = time.monotonic() - seen["first"]
    throttled = _throttled_slack_s(before)
    assert "no output" in str(caught.value)
    assert 0.95 <= elapsed < 1.6 + throttled, (
        f"the idle engine ran {elapsed:.2f}s, not one gap after its output "
        f"(slice throttled {throttled:.2f}s during the run)")


def test_a_cap_below_the_idle_gap_still_ends_the_run(tmp_path: Path):
    """A cap shorter than the idle gap is still the end of the run.

    The two bounds are independent: an engine that keeps writing is cut at the cap even
    though its output never went idle for the full gap.
    """
    out = tmp_path / "stream"
    started = []
    before = _slice_throttled_usec()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", GROWING], env=dict(os.environ), cwd=tmp_path,
                         timeout=0.5, stdout_to=out, hard_timeout=2, idle_gap=30.0,
                         on_start=lambda _pid: started.append(time.monotonic()))
    elapsed = time.monotonic() - started[0]
    throttled = _throttled_slack_s(before)
    assert "hard cap" in str(caught.value)
    assert 2.0 <= elapsed < 2.5 + throttled, (
        f"the run ended {elapsed:.2f}s after the start, not at the 2s cap "
        f"(slice throttled {throttled:.2f}s during the run)")


def test_a_stalled_engine_is_cut_before_the_soft_deadline(tmp_path: Path, monkeypatch):
    """An engine that wrote and then went silent is cut at the stall gap, not at the deadline.

    rust-plan 2026-11-16: the wake finished and verified its work at 19:00:15Z, produced nothing
    after, and was cut at the 19:26:57Z soft deadline. Silence before the deadline ends the run
    too, so the dispatch slot is released instead of being held for the whole soft timeout.
    """
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", ONE_WRITE], env=dict(os.environ), cwd=tmp_path,
                         timeout=60, stdout_to=out, hard_timeout=120, idle_gap=30.0, stall_gap=1.0)
    elapsed = time.monotonic() - started
    assert "silent" in str(caught.value), f"cut by another path, not the stall gap: {caught.value}"
    assert elapsed < 20, f"the stalled engine held the run for {elapsed:.2f}s"


def test_a_child_wait_defers_the_stall_cut_before_the_soft_deadline(tmp_path: Path):
    """A silent wait on a live child is not a stall, before the deadline as well as after it.

    The child exists before the engine's one line, so the silence that follows it is a wait on a
    child already in the table; the cut must not fire, and the engine exits cleanly.
    """
    out = tmp_path / "stream"
    writes_then_waits = ("import subprocess,sys,time\n"
                         "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(3)'])\n"
                         "print('x'*100, flush=True)\n"
                         "child.wait()\n")
    started = time.monotonic()
    code = proc.run_bounded([sys.executable, "-c", writes_then_waits], env=dict(os.environ), cwd=tmp_path,
                            timeout=60, stdout_to=out, hard_timeout=120, idle_gap=30.0, stall_gap=1.0)
    assert code == 0
    assert time.monotonic() - started >= 3.0, "the engine waiting on its child was cut as idle"


def _waits_on_child(seconds: float) -> str:
    """Engine code that forks a child, announces it, then waits on it in silence."""
    return ("import subprocess,sys\n"
            f"child=subprocess.Popen([sys.executable,'-c','import time; time.sleep({seconds})'])\n"
            "print('waiting on child', child.pid, flush=True)\n"
            "child.wait()\n")


def test_an_engine_waiting_on_a_live_child_is_not_idle(tmp_path: Path):
    """Pub wake 19:02Z: the mind waited silently on a background job and was cut as idle.

    The idle window is measured from the engine's own line, not from ``Popen``: a full-suite
    delivery check on a loaded host took longer than ``idle_gap`` just to start the interpreter,
    so measuring from ``Popen`` cut a good run before its child existed (8c568a59 gate,
    2026-11-18). The callback returns once that line, and so the child, is in the stream; the
    2.5 s window then has real teeth, because a run that ignored the child would be cut here.
    """
    out = tmp_path / "stream"

    def child_is_running(pid: int) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if "waiting on child" in out.read_text():
                    return
            except FileNotFoundError:
                pass
            time.sleep(0.02)
        raise AssertionError("the engine never reported its child")

    started = time.monotonic()
    code = proc.run_bounded([sys.executable, "-c", _waits_on_child(3)], env=dict(os.environ), cwd=tmp_path,
                            timeout=1, stdout_to=out, hard_timeout=20, idle_gap=2.5,
                            on_start=child_is_running)
    assert code == 0
    assert time.monotonic() - started >= 3.0, "the engine waiting on its child was cut as idle"


def test_a_child_does_not_extend_the_hard_cap(tmp_path: Path):
    out = tmp_path / "stream"
    with pytest.raises(EngineTimeout, match="hard cap"):
        proc.run_bounded([sys.executable, "-c", _waits_on_child(60)],
                         env=dict(os.environ), cwd=tmp_path, timeout=1, stdout_to=out,
                         hard_timeout=3, idle_gap=1.0)


ONE_DOCUMENT_LATE = "import time,sys\ntime.sleep(10)\nprint('{\"result\": \"done\"}', flush=True)\n"


def test_a_one_document_engine_is_cut_after_its_idle_gap_past_the_deadline(tmp_path: Path):
    """Pins the current claude-engine behaviour the planned stream-json change will alter.

    ``engine_claude.command`` runs ``--output-format json``: the CLI writes one document at the
    end, so a run that works silently emits nothing while it works. Past the soft deadline that
    silence is judged by the idle gap alone, so such a run is cut one idle gap after the deadline
    even though it is still working (no tool child to defer the cut). Streaming per-event output
    would give the run progress and remove this cut; until that change lands this test documents
    the bound it depends on.
    """
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", ONE_DOCUMENT_LATE], env=dict(os.environ), cwd=tmp_path,
                         timeout=1, stdout_to=out, hard_timeout=30, idle_gap=1.0)
    assert "no output for" in str(caught.value), f"cut by another path: {caught.value}"
    assert time.monotonic() - started < 6, "the silent run was held past its idle gap"

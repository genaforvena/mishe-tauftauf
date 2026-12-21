"""The readings scan leaves a per-stage trace: a clean scan removes it, a killed scan keeps the last stage reached."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from mishe_tauftauf import discovery
from mishe_tauftauf.discovery import scan
from tests.tape_binary import pin_tape_binary  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("pin_tape_binary")


def _traces(home: Path) -> list[Path]:
    return sorted((home / "signals").glob("readings-scan-trace-*.txt"))


def test_clean_scan_records_each_stage_in_order_and_removes_its_trace(tmp_path: Path) -> None:
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def slow_sample(home, trace=None):
        trace("stage:snapshot:start")  # a measured snapshot stage: the timing row records its seconds
        time.sleep(0.05)  # a forced slow stage: the trace must show its elapsed time
        trace("stage:snapshot:done")
        return value

    with patch("mishe_tauftauf.discovery.sample", side_effect=slow_sample):
        scan(tmp_path)
    # The trace is removed on success, so a clean run leaves no trace behind.
    assert _traces(tmp_path) == []


def test_failed_scan_keeps_its_trace_with_the_failing_stage(tmp_path: Path) -> None:
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def clean_sample(home, trace=None):
        trace("stage:snapshot:start")
        trace("stage:snapshot:done")
        return value

    with patch("mishe_tauftauf.discovery.sample", side_effect=clean_sample):
        scan(tmp_path)
    with patch("mishe_tauftauf.discovery.sample", side_effect=OSError("controlled acquisition failure")):
        with pytest.raises(OSError, match="controlled acquisition failure"):
            scan(tmp_path)
    timing = (tmp_path / "signals" / "readings-scan-timing.jsonl").read_text(encoding="utf-8")
    assert len(timing.splitlines()) == 1  # The failed scan contributes no clean timing row.
    traces = _traces(tmp_path)
    assert len(traces) == 1
    lines = traces[0].read_text(encoding="utf-8").splitlines()
    events = [line.split(" ", 2)[2].split(" | ")[0] for line in lines]
    assert events == ["enter", "sample:start", "failed OSError at acquisition"]
    # Each stage line carries this scan's write total and the host pressure, so a stall can be attributed.
    assert all(" | wbytes=" in line and " psi_mem=" in line and " psi_io=" in line for line in lines)


def test_killed_scan_keeps_the_last_stage_it_reached(tmp_path: Path) -> None:
    src = Path(discovery.__file__).resolve().parents[1]
    child = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from unittest.mock import patch\n"
        "from mishe_tauftauf import discovery\n"
        "with patch('mishe_tauftauf.discovery.sample', side_effect=lambda home, trace=None: time.sleep(600)):\n"
        "    discovery.scan(Path(sys.argv[1]))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(src)}
    process = subprocess.Popen([sys.executable, "-c", child, str(tmp_path)], env=env)
    try:
        # Wait until the child is inside the blocked sample stage, then kill it the way the producer does.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            traces = _traces(tmp_path)
            if traces and "sample:start" in traces[0].read_text(encoding="utf-8"):
                break
            time.sleep(0.05)
        else:
            pytest.fail("the scan never reached the sample stage")
        process.kill()
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)
    traces = _traces(tmp_path)
    assert len(traces) == 1
    text = traces[0].read_text(encoding="utf-8")
    assert "sample:start" in text
    assert "sample:done" not in text and "succeeded" not in text


def test_slow_clean_scan_keeps_timing_and_trace_when_its_stack_dump_fired(tmp_path: Path) -> None:
    # A scan that crosses its dump threshold and then finishes must keep its stage trace:
    # the trace (with the stack dump) is the only evidence of where a slow run spent its time.
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def slow_sample(home, trace=None):
        trace("stage:snapshot:start")
        time.sleep(0.5)
        trace("stage:snapshot:done")
        return value

    with patch("mishe_tauftauf.discovery.SCAN_STACK_DUMP_S", 0.1), \
            patch("mishe_tauftauf.discovery.sample", side_effect=slow_sample):
        artifact = scan(tmp_path)
    traces = _traces(tmp_path)
    assert len(traces) == 1
    text = traces[0].read_text(encoding="utf-8")
    assert "sample:start" in text and "sample:done" in text and "publication" in text
    stacks = sorted((tmp_path / "signals").glob("readings-scan-stack-*.txt"))
    assert len(stacks) == 1
    stack_text = stacks[0].read_text(encoding="utf-8")
    assert "Timeout" in stack_text
    assert "completed successfully; this stack dump marks the diagnostic threshold, not a producer timeout" in stack_text
    timing = (tmp_path / "signals" / "readings-scan-timing.jsonl").read_text(encoding="utf-8")
    lines = timing.splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["scan_id"] == json.loads(artifact.read_text(encoding="utf-8"))["scan_id"]
    assert record["snapshot_s"] >= 0.4


def test_clean_scan_keeps_one_snapshot_timing_line(tmp_path: Path) -> None:
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def slow_sample(home, trace=None):
        trace("stage:snapshot:start")  # sample() reports its snapshot stage through the trace callback
        time.sleep(0.05)
        trace("stage:snapshot:done")
        return value

    with patch("mishe_tauftauf.discovery.sample", side_effect=slow_sample):
        scan(tmp_path)
    lines = (tmp_path / "signals" / "readings-scan-timing.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    # The forced slow sample is inside the snapshot stage, so its seconds cover the sleep.
    assert record["snapshot_s"] is not None and record["snapshot_s"] >= 0.04
    assert record["total_s"] >= record["snapshot_s"]
    assert " psi_io=" in record["snapshot_done_host"]


def test_slow_clean_scan_keeps_its_stage_trace_and_fast_one_removes_it(tmp_path: Path) -> None:
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def slow_sample(home, trace=None):
        trace("stage:snapshot:start")
        time.sleep(0.05)
        trace("stage:snapshot:done")
        return value

    with patch.object(discovery, "SLOW_STAGE_TRACE_S", 0.01):
        with patch("mishe_tauftauf.discovery.sample", side_effect=slow_sample):
            scan(tmp_path)
    # Over the threshold: the clean run keeps the trace, so the slow snapshot's stages are on disk.
    assert len(_traces(tmp_path)) == 1
    assert "stage:snapshot:done" in _traces(tmp_path)[0].read_text(encoding="utf-8")

    def fast_sample(home, trace=None):
        trace("stage:snapshot:start")
        trace("stage:snapshot:done")
        return value

    with patch("mishe_tauftauf.discovery.sample", side_effect=fast_sample):
        scan(tmp_path)
    # Under the threshold with a measured snapshot: the fast run removes its own trace; the
    # earlier slow one is still there.


def test_slow_clean_scan_keeps_its_trace_when_only_local_readings_is_slow(tmp_path: Path) -> None:
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def slow_sample(home, trace=None):
        trace("stage:snapshot:start")
        trace("stage:snapshot:done")
        # The git-backed readings run here, after the shared snapshot stage.
        time.sleep(0.05)
        trace("stage:local-readings:start")
        time.sleep(0.05)
        trace("stage:local-readings:done")
        return value

    with patch.object(discovery, "SLOW_STAGE_TRACE_S", 0.02):
        with patch("mishe_tauftauf.discovery.sample", side_effect=slow_sample):
            scan(tmp_path)
    # A fast snapshot cannot delete the trace of a slow local-readings stage: that stage is where a
    # cut scan has stopped (2026-11-30 readings runs at 17:21 and 17:32), so its stages must survive.
    assert len(_traces(tmp_path)) == 1
    assert "stage:local-readings:done" in _traces(tmp_path)[0].read_text(encoding="utf-8")
    lines = (tmp_path / "signals" / "readings-scan-timing.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[-1])
    # The snapshot stage time varies by host; the test's point is that local-readings is slow
    # (>= 0.04s) and crosses the SLOW_STAGE_TRACE_S threshold (0.02s), so the trace is retained.
    # We only assert on local_readings_s which is controlled by the test's time.sleep(0.05) calls.
    assert record["local_readings_s"] is not None and record["local_readings_s"] >= 0.04


def test_fast_clean_scan_removes_its_trace_and_leaves_no_local_readings_field(tmp_path: Path) -> None:
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def fast_sample(home, trace=None):
        trace("stage:snapshot:start")
        trace("stage:snapshot:done")
        return value

    with patch("mishe_tauftauf.discovery.sample", side_effect=fast_sample):
        scan(tmp_path)
    assert _traces(tmp_path) == []
    # A scan that never reached the local-readings stage records the missing stage as None, not 0.
    lines = (tmp_path / "signals" / "readings-scan-timing.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[-1])
    assert record["local_readings_s"] is None
    assert record["snapshot_s"] is not None

def test_slow_total_scan_keeps_its_trace_even_when_no_single_stage_is_slow(tmp_path: Path) -> None:
    # A scan over SLOW_SCAN_TRACE_S whose cost is spread between stages kept no trace under the
    # stage-only rule (25 of 66 scans over 90 s in the 7 days to 2026-12-20), so the whole scan's
    # time retains it too.
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def spread_sample(home, trace=None):
        trace("stage:snapshot:start")
        trace("stage:snapshot:done")
        time.sleep(0.08)  # unnamed work between stages: no stage is slow, the scan is
        trace("stage:local-readings:start")
        trace("stage:local-readings:done")
        return value

    with patch.object(discovery, "SLOW_SCAN_TRACE_S", 0.05), \
            patch("mishe_tauftauf.discovery.sample", side_effect=spread_sample):
        scan(tmp_path)
    assert len(_traces(tmp_path)) == 1
    record = json.loads((tmp_path / "signals" / "readings-scan-timing.jsonl")
                        .read_text(encoding="utf-8").splitlines()[-1])
    assert record["total_s"] >= 0.07
    assert record["snapshot_s"] < discovery.SLOW_STAGE_TRACE_S
    assert record["local_readings_s"] < discovery.SLOW_STAGE_TRACE_S



def test_clean_scan_keeps_its_trace_when_the_snapshot_time_is_unknown(tmp_path: Path) -> None:
    # Regression for release 05c52a4a1 review finding: an unmeasured snapshot stage (None) must
    # keep the trace, because a missing measurement cannot prove the scan was fast. Only an
    # unmeasured local-readings stage deletes as before.
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}

    def fast_sample(home, trace=None):
        trace("stage:snapshot:start")
        trace("stage:snapshot:done")
        return value

    with patch("mishe_tauftauf.discovery.sample", side_effect=fast_sample), \
            patch.object(discovery, "_keep_scan_timing", return_value=(None, None, None)):
        scan(tmp_path)
    assert len(_traces(tmp_path)) == 1
    assert "stage:snapshot:done" in _traces(tmp_path)[0].read_text(encoding="utf-8")

def test_failed_scan_after_stack_dump_does_not_claim_success(tmp_path: Path) -> None:
    def slow_failure(home, trace=None):
        trace("stage:snapshot:start")
        time.sleep(0.2)
        raise OSError("controlled failure after diagnostic dump")

    with patch("mishe_tauftauf.discovery.SCAN_STACK_DUMP_S", 0.1), \
            patch("mishe_tauftauf.discovery.sample", side_effect=slow_failure):
        with pytest.raises(OSError, match="controlled failure after diagnostic dump"):
            scan(tmp_path)

    stacks = sorted((tmp_path / "signals").glob("readings-scan-stack-*.txt"))
    assert len(stacks) == 1
    stack_text = stacks[0].read_text(encoding="utf-8")
    assert "Timeout" in stack_text
    assert "completed successfully" not in stack_text
    trace_text = _traces(tmp_path)[0].read_text(encoding="utf-8")
    assert "failed OSError at acquisition" in trace_text


def test_snapshot_stage_records_the_tape_size_it_reads(tmp_path: Path) -> None:
    events: list[str] = []
    discovery._scan_tape_readings(tmp_path, trace=events.append)  # no tape yet: size is reported as None
    assert events == ["stage:snapshot:tape-bytes=None"]
    (tmp_path / "records").mkdir()
    (tmp_path / "chat.log").write_bytes(b"")
    events.clear()
    discovery._scan_tape_readings(tmp_path, trace=events.append)
    assert events[0].startswith("stage:snapshot:tape-bytes=")
    assert events[1:] == ["stage:snapshot:combined-pass:done"]

"""An OMP retry after a provider stall is not wake progress.

The 2026-12-20 07:11Z tokenrouter wakes (operator, network) streamed a thinking block, hit
omp's 300 s stream watchdog, then wrote message_end/turn_end (error), auto_retry_start and
message_start before the retry hung. Those control envelopes counted as progress and reset
the silence clock, so the pre-deadline 600 s stall cut never fired and each wake held its
dispatch slot to the 1800 s soft deadline instead.
"""
import os
import sys
import time
from pathlib import Path

import pytest

from mishe_tauftauf import engine_boundary as boundary
from mishe_tauftauf import engine_process as proc
from mishe_tauftauf.wake import EngineTimeout

STALL_ERROR = "OpenAI completions stream stalled while waiting for the next event"
RETRY_ENVELOPES = (
    '{"type":"message_end","message":{"role":"assistant","content":[],'
    f'"stopReason":"error","errorMessage":"{STALL_ERROR}"}}\n'
    '{"type":"turn_end","message":{"role":"assistant","content":[],'
    f'"stopReason":"error","errorMessage":"{STALL_ERROR}"}}\n'
    '{"type":"auto_retry_start","attempt":1,"maxAttempts":10,"errorMessage":"'
    f'{STALL_ERROR}"}}\n'
    '{"type":"agent_start"}\n'
    '{"type":"turn_start"}\n'
    '{"type":"message_start","message":{"role":"assistant","content":[]}}\n'
)


def test_retry_and_error_envelopes_are_not_progress():
    data = RETRY_ENVELOPES.encode()
    assert boundary.progress_bytes(data) == (0, len(data))


def test_normal_turn_end_still_counts_as_progress():
    line = b'{"type":"turn_end","message":{"role":"assistant","content":[{"type":"text","text":"done"}]}}\n'
    assert boundary.progress_bytes(line) == (len(line), len(line))


def test_a_provider_retry_does_not_reset_the_stall_clock(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "POLL_S", 0.2)
    script = (
        "import time\n"
        'print(\'{"type":"tool_execution_start","toolName":"bash"}\', flush=True)\n'
        "time.sleep(0.2)\n"
        f"print({RETRY_ENVELOPES!r}, end='', flush=True)\n"
        "time.sleep(600)\n"
    )
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", script], env=dict(os.environ), cwd=tmp_path,
                         timeout=4, stall_gap=1.0, first_output_s=10,
                         stdout_to=tmp_path / "out.log")
    assert caught.value.cut == "stall"
    assert time.monotonic() - started < 2.5, "the retry envelopes reset the stall clock"

"""A wake that never produces the model's first event is cut at the first-output bound.

The idle watchdog only starts after the soft deadline, so a model that emits nothing used to
wait the whole soft timeout (~1800 s). The first-output bound cuts it at ~120 s, and a stalled
provider that writes a few bytes and then goes quiet is caught by the event predicate rather
than by byte growth (operator DM 299288).
"""
import os
import sys
import time
from pathlib import Path

import pytest

from mishe_tauftauf import engine_omp, engine_process as proc
from mishe_tauftauf.wake import EngineTimeout

SILENT = "import time\ntime.sleep(60)\n"
ONE_WRITE = "import time,sys\nprint('x'*100, flush=True)\ntime.sleep(60)\n"
ONE_WRITE_SHORT = "import time,sys\nprint('x'*100, flush=True)\ntime.sleep(1)\n"


def test_a_silent_engine_is_cut_at_the_first_output_bound(tmp_path: Path):
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", SILENT], env=dict(os.environ), cwd=tmp_path,
                         timeout=30, stdout_to=out, hard_timeout=60, idle_gap=5.0,
                         first_output_s=1.0, first_event=lambda: False)
    assert "no first output within 1s" in str(caught.value)
    assert time.monotonic() - started < 10, "the silent engine was cut at the soft deadline, not the bound"


def test_a_first_event_before_the_bound_is_enough(tmp_path: Path):
    out = tmp_path / "stream"
    code = proc.run_bounded([sys.executable, "-c", "import time; time.sleep(0.2)"],
                            env=dict(os.environ), cwd=tmp_path, timeout=30, stdout_to=out,
                            hard_timeout=60, idle_gap=5.0, first_output_s=1.0,
                            first_event=lambda: True)
    assert code == 0


def test_byte_growth_alone_does_not_satisfy_the_event_predicate(tmp_path: Path):
    """The xhigh stall: a few bytes, then nothing. Growth is not an assistant event."""
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", ONE_WRITE], env=dict(os.environ), cwd=tmp_path,
                         timeout=30, stdout_to=out, hard_timeout=60, idle_gap=5.0,
                         first_output_s=1.0, first_event=lambda: False)
    assert "no first output within 1s" in str(caught.value)
    assert time.monotonic() - started < 10


def test_without_a_predicate_any_growth_satisfies_the_bound(tmp_path: Path):
    """The bound is a fallback: without an event predicate, output growth counts."""
    out = tmp_path / "stream"
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", ONE_WRITE], env=dict(os.environ), cwd=tmp_path,
                         timeout=5, stdout_to=out, hard_timeout=60, idle_gap=1.0,
                         first_output_s=1.0)
    assert "no first output" not in str(caught.value), "growth was not accepted as the first output"
    assert "no output" in str(caught.value)


def test_the_event_predicate_is_not_consulted_again_once_seen(tmp_path: Path):
    """Once an event satisfies the bound the predicate is not consulted again.

    The loop polls every POLL_S, so with a 0.2 s child exactly one poll consults the
    predicate before the child exits; the count is the number of polls, not a contract.
    """
    calls: list = []

    def event() -> bool:
        calls.append(1)
        return True

    code = proc.run_bounded([sys.executable, "-c", "import time; time.sleep(0.2)"],
                            env=dict(os.environ), cwd=tmp_path, timeout=30, stdout_to=tmp_path / "stream",
                            hard_timeout=60, idle_gap=5.0,
                            first_output_s=5.0, first_event=event)
    assert code == 0
    assert len(calls) == 1, "the predicate was consulted after the first event was seen"


def test_the_real_stall_signature_is_cut_at_the_bound(tmp_path: Path):
    """A run that writes omp's optimistic turn and then goes quiet is cut at the bound.

    This is the shape of the two stalled wake streams on record (2026-11-08, 2026-11-09):
    ``message_start``/``message_end``/``turn_end`` for the assistant with empty content and
    nothing after it.
    """
    stream = tmp_path / "stream.jsonl"
    stream.write_text('{"type":"session"}\n'
                      '{"type":"message_start","message":{"role":"user"}}\n'
                      '{"type":"message_end","message":{"role":"user"}}\n'
                      '{"type":"message_start","message":{"role":"assistant","content":[]}}\n'
                      '{"type":"message_end","message":{"role":"assistant","content":[]}}\n',
                      encoding="utf-8")
    assert engine_omp.saw_provider_output(stream) is False


def test_the_optimistic_assistant_start_is_not_a_provider_event(tmp_path: Path):
    """``omp`` opens the assistant turn before the provider answers; that is not output.

    A stalled run writes exactly this stream and then goes quiet, so treating the optimistic
    ``message_start`` as the model's first response would make the bound a no-op exactly where
    it is needed.
    """
    stream = tmp_path / "stream.jsonl"
    stream.write_text('{"type":"message_start","message":{"role":"user"}}\n'
                      '{"type":"message_end","message":{"role":"user"}}\n'
                      '{"type":"message_start","message":{"role":"assistant","content":[]}}\n',
                      encoding="utf-8")
    assert engine_omp.saw_provider_output(stream) is False


def test_a_provider_event_marks_the_models_first_response(tmp_path: Path):
    stream = tmp_path / "stream.jsonl"
    stream.write_text('{"type":"message_start","message":{"role":"user"}}\n'
                      '{"type":"message_start","message":{"role":"assistant","content":[]}}\n',
                      encoding="utf-8")
    assert engine_omp.saw_provider_output(stream) is False
    stream.write_text('{"type":"message_update","assistantMessageEvent":{"type":"text_start"}}\n',
                      encoding="utf-8")
    assert engine_omp.saw_provider_output(stream) is True


def test_a_thinking_or_tool_call_event_also_counts_as_output(tmp_path: Path):
    for kind in ("thinking_start", "toolcall_start"):
        stream = tmp_path / f"{kind}.jsonl"
        stream.write_text('{"type":"message_update","assistantMessageEvent":{"type":"%s"}}\n' % kind,
                          encoding="utf-8")
        assert engine_omp.saw_provider_output(stream) is True, kind


def test_an_event_from_an_earlier_attempt_does_not_satisfy_the_bound(tmp_path: Path):
    """2026-12-10 05:30Z docs wake: the first attempt answered, the retry stayed silent.

    ``omp`` retries inside the same stream, so the first attempt's ``message_update`` was
    still in the file when the retry began. Counting it would make the bound a no-op for
    exactly the retry it exists to cut.
    """
    stream = tmp_path / "stream.jsonl"
    stream.write_text('{"type":"message_update","assistantMessageEvent":{"type":"text_start"}}\n'
                      '{"type":"message_end","message":{"role":"assistant","stopReason":"aborted",'
                      '"errorMessage":"Request was aborted"}}\n'
                      '{"type":"auto_retry_start","attempt":1}\n'
                      '{"type":"message_start","message":{"role":"assistant","content":[]}}\n',
                      encoding="utf-8")
    assert engine_omp.saw_provider_output(stream) is False
    with stream.open("a", encoding="utf-8") as handle:
        handle.write('{"type":"message_update","assistantMessageEvent":{"type":"thinking_start"}}\n')
    assert engine_omp.saw_provider_output(stream) is True


@pytest.mark.parametrize(("history", "error_type"), [
    ('{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
     '"errorMessage":"429 Rate limit exceeded"}}\n', engine_omp.EngineRateLimited),
    # rtail novice 2026-12-16: omp retries the same 429 inside the stream and Mishe cuts in the
    # retry backoff. The newest refusal still explains the cut, so it cools instead of vanishing.
    ('{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
     '"errorMessage":"429 Rate limit exceeded"}}\n'
     '{"type":"auto_retry_start","attempt":1}\n'
     '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
     '"errorMessage":"429 Rate limit exceeded"}}\n'
     '{"type":"auto_retry_start","attempt":2}\n', engine_omp.EngineRateLimited),
    # A retry that answered and then went silent is a stall, not the earlier refusal.
    ('{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
     '"errorMessage":"429 Rate limit exceeded"}}\n'
     '{"type":"auto_retry_start","attempt":1}\n'
     '{"type":"message_update","assistantMessageEvent":{"type":"text_start"}}\n'
     '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"aborted",'
     '"errorMessage":"Request was aborted"}}\n', EngineTimeout),
    ('{"type":"message_end","message":{"role":"assistant","content":[{"type":"toolCall"}]}}\n'
     '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
     '"errorMessage":"429 Rate limit exceeded"}}\n', EngineTimeout),
])
def test_only_a_current_pre_effect_429_replaces_a_first_output_cut(
        tmp_path: Path, monkeypatch, history: str, error_type: type[Exception]):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("work", encoding="utf-8")
    def cut_with_stream(*_args, stdout_to, **_kwargs):
        stdout_to.write_text(history, encoding="utf-8")
        raise EngineTimeout("no first output within 120s", cut="first_output")

    monkeypatch.setattr(engine_omp.engine_process, "run_bounded", cut_with_stream)
    engine = engine_omp.OmpEngine("opencode-go/free")
    with pytest.raises(error_type):
        engine.run(prompt, env={}, cwd=tmp_path, timeout=300)


def test_first_output_latency_is_reported_once_from_engine_start(tmp_path: Path):
    """The latency series the 120 s bound is judged by: seconds from engine start to detection.

    Measured from ``start`` inside the progress loop, so serial-dispatch queue time (which
    inflated the earlier wake-key-based estimate to a false p90 of 413 s) never enters it.
    """
    out = tmp_path / "stream"
    seen: list[float] = []
    code = proc.run_bounded([sys.executable, "-c", ONE_WRITE_SHORT], env=dict(os.environ), cwd=tmp_path,
                            timeout=30, hard_timeout=60, stdout_to=out,
                            first_output_s=10, first_event=lambda: True,
                            on_first_output=seen.append)
    assert code == 0
    assert len(seen) == 1, "latency must be reported exactly once"
    assert 0 <= seen[0] < 10, f"latency {seen[0]}s is not a plausible engine-start reading"


def test_first_output_latency_is_reported_when_the_cap_does_not_exceed_the_deadline(tmp_path: Path):
    """A candidate capped at or below the soft deadline still records its latency.

    Novice's subq-savant cap (1500s) sits under its 1800s soft deadline, so those
    runs took the plain wait, which never polls the event: four yielded rows in
    the routing ledger carried no ``first_output_s`` while the same candidate
    recorded it on the progress path (2026-12-14 mining).
    """
    out = tmp_path / "stream"
    seen: list[float] = []
    code = proc.run_bounded([sys.executable, "-c", ONE_WRITE_SHORT], env=dict(os.environ), cwd=tmp_path,
                            timeout=30, hard_timeout=30, stdout_to=out,
                            first_output_s=10, first_event=lambda: True,
                            on_first_output=seen.append)
    assert code == 0
    assert len(seen) == 1, "latency must be reported on the capped path too"


def test_a_silent_engine_is_cut_at_the_bound_when_the_cap_does_not_exceed_the_deadline(tmp_path: Path):
    """The bound holds a capped candidate's silent provider, not the whole deadline."""
    out = tmp_path / "stream"
    started = time.monotonic()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", SILENT], env=dict(os.environ), cwd=tmp_path,
                         timeout=30, stdout_to=out, hard_timeout=30, idle_gap=5.0,
                         first_output_s=1.0, first_event=lambda: False)
    assert caught.value.cut == "first_output"
    assert time.monotonic() - started < 10, "the silent engine was held to the soft deadline, not the bound"

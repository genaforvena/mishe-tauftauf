"""A wake that never produces the model's first event is cut at the first-output bound.

The idle watchdog only starts after the soft deadline, so a model that emits nothing used to
wait the whole soft timeout (~1800 s). The first-output bound cuts it at ~120 s, and a stalled
provider that writes a few bytes and then goes quiet is caught by the event predicate rather
than by byte growth (operator DM 299288).
"""
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mishe_tauftauf import engine_omp, engine_process as proc, engine_router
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


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def test_omp_startup_timing_measures_spawn_to_provider_request(tmp_path: Path):
    """The 03:00Z burst cut was local startup (127 s to provider request), not provider silence.

    The stream names its per-process omp log and carries the session timestamp; the log
    carries the first line and ``provider proxy resolved`` (the last local step before
    the request). Seconds are measured from engine spawn.
    """
    spawned = 1797476439.0  # 2026-12-17T03:00:39Z
    logs = tmp_path / "logs"
    logs.mkdir()
    log = logs / "omp.2026-12-17.4242.log"
    rows = [
        {"timestamp": _iso(spawned + 16.7), "level": "debug", "message": "global proxy fetch not installed"},
        {"timestamp": _iso(spawned + 127.0), "level": "debug", "message": "provider proxy resolved",
         "provider": "opencode-go"},
        {"timestamp": _iso(spawned + 147.9), "level": "warn", "message": "Session exit recorded"},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    stream = tmp_path / "wake.prompt.out.jsonl"
    stream.write_text(
        "Still starting after 46s — phase: processFileArguments\n"
        f"  logs: {log}\n"
        "Still starting after 99s — phase: processFileArguments\n"
        + json.dumps({"type": "session", "timestamp": _iso(spawned + 25.8)}) + "\n",
        encoding="utf-8")
    timing = engine_omp.startup_timing(stream, 4242, spawned)
    assert timing["startup_s"] == 127.0
    assert timing["omp_log_first_s"] == 16.7
    assert timing["omp_log_last_s"] == 127.0
    assert timing["session_s"] == 25.8
    assert timing["startup_phase_s"] == 99
    assert timing["startup_phase"] == "processFileArguments"


def test_omp_startup_timing_keeps_last_log_line_when_killed_before_resolution(tmp_path: Path):
    """A 120 s first-output cut can kill omp before ``provider proxy resolved`` is logged.

    Real shape of the 2026-12-17 03:00Z docs run: resolve came 127 s after spawn, so a cut at
    the 120 s bound leaves first-log 16.8 s, session 26.0 s and stall notice 46 s — all below
    the 60 s half-bound — and no ``startup_s``. The log's last line was written 119 s after
    spawn, while local startup was still running, and that is the marker that survives.
    """
    spawned = 1797476439.0
    logs = tmp_path / "logs"
    logs.mkdir()
    log = logs / "omp.2026-12-17.4243.log"
    rows = [
        {"timestamp": _iso(spawned + 16.8), "level": "debug", "message": "global proxy fetch not installed"},
        {"timestamp": _iso(spawned + 119.0), "level": "debug", "message": "TTSR rule registered"},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    stream = tmp_path / "wake.prompt.out.jsonl"
    stream.write_text("Still starting after 46s — phase: processFileArguments\n"
                      f"  logs: {log}\n"
                      + json.dumps({"type": "session", "timestamp": _iso(spawned + 26.0)}) + "\n",
                      encoding="utf-8")
    timing = engine_omp.startup_timing(stream, 4243, spawned)
    assert "startup_s" not in timing
    assert timing["omp_log_last_s"] == 119.0
    assert timing["omp_log_first_s"] == 16.8 and timing["session_s"] == 26.0
    assert timing["startup_phase_s"] == 46
    assert engine_router.first_output_local_startup(timing) is True
    # An early last line is not evidence local startup ran past the half bound.
    assert engine_router.first_output_local_startup({**timing, "omp_log_last_s": 20.0}) is False


def test_omp_startup_timing_leaves_missing_log_unknown(tmp_path: Path):
    """No readable omp log: session time is kept, startup_s is absent, never 0."""
    spawned = 1797476439.0
    stream = tmp_path / "wake.prompt.out.jsonl"
    stream.write_text(json.dumps({"type": "session", "timestamp": _iso(spawned + 9.0)}) + "\n",
                      encoding="utf-8")
    timing = engine_omp.startup_timing(stream, 999999, spawned, log_dir=tmp_path / "nologs")
    assert timing == {"session_s": 9.0}


def test_omp_startup_timing_ignores_startup_text_quoted_in_wake_prompt(tmp_path: Path):
    """A wake prompt quoting another wake's omp startup lines is not local startup evidence.

    The 2026-12-17 17:07Z system1 stream started with its session event and carried field-review's
    earlier quoted 'Still starting after 99s — phase: processFileArguments' inside the user prompt;
    scanning raw stream bytes recorded startup_phase_s=99 on a normal ~5s start, which would make
    first_output_local_startup skip cooling a genuinely silent provider.
    """
    spawned = 1797527264.0
    decoy_logs = tmp_path / "logs"
    decoy_logs.mkdir()
    decoy = decoy_logs / "omp.2026-12-17.999.log"
    decoy.write_text(json.dumps({"timestamp": _iso(spawned + 100.0),
                                 "message": "provider proxy resolved"}) + "\n", encoding="utf-8")
    quoted = ("recent evidence: Still starting after 99s — phase: processFileArguments\n"
              f"  logs: {decoy}\n")
    stream = tmp_path / "wake.prompt.out.jsonl"
    events = [
        {"type": "session", "timestamp": _iso(spawned + 1.8)},
        {"type": "message_start", "message": {"role": "user", "content": [{"type": "text", "text": quoted}]}},
    ]
    stream.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    timing = engine_omp.startup_timing(stream, 999999, spawned, log_dir=tmp_path / "nologs")
    assert timing == {"session_s": 1.8}


def test_a_first_output_cut_records_omp_startup_timing(tmp_path: Path, monkeypatch):
    """OmpEngine attaches startup timing to the first-output cut detail (work record + ledger)."""
    logs = tmp_path / "logs"
    logs.mkdir()
    log = logs / "omp.2026-12-17.777.log"
    prompt = tmp_path / "wake.prompt.md"
    prompt.write_text("work", encoding="utf-8")
    stream = prompt.with_suffix(".out.jsonl")

    def cut_bounded(command, **kw):
        kw["on_start"](777)
        base = time.time()
        log.write_text(json.dumps({"timestamp": _iso(base + 16.7), "message": "first"}) + "\n"
                       + json.dumps({"timestamp": _iso(base + 127.0),
                                     "message": "provider proxy resolved"}) + "\n", encoding="utf-8")
        stream.write_text("Still starting after 99s — phase: processFileArguments\n"
                          f"  logs: {log}\n" + json.dumps({"type": "session", "timestamp": _iso(base + 25.8)}) + "\n",
                          encoding="utf-8")
        raise EngineTimeout("no first output within 120s", cut="first_output", cut_at=base + 120,
                            detail={"elapsed_s": 120.0, "stream_bytes": 0})

    monkeypatch.setattr(engine_omp.engine_process, "run_bounded", cut_bounded)
    engine = engine_omp.OmpEngine("opencode-go/subq-savant-1.4-free")
    with pytest.raises(EngineTimeout) as caught:
        engine.run(prompt, env={}, cwd=tmp_path, timeout=1800, hard_timeout=2100)
    detail = caught.value.detail
    assert abs(detail["startup_s"] - 127.0) < 0.05 and abs(detail["session_s"] - 25.8) < 0.05
    assert detail["startup_phase_s"] == 99 and detail["startup_phase"] == "processFileArguments"
    assert detail["elapsed_s"] == 120.0 and detail["stream_bytes"] == 0

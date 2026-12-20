import importlib.util
import json
import os
import pathlib
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("silent_tool_loop", ROOT / "checks" / "silent-tool-loop.py")
stl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stl)


def _assistant(blocks):
    return {"type": "message_end", "message": {"role": "assistant", "content": blocks}}


def _call():
    return {"type": "toolCall", "name": "bash", "arguments": {"command": "true"}}


def _text(text="working"):
    return {"type": "text", "text": text}


def _identified(call_id):
    return {"type": "toolCall", "id": call_id, "name": "bash", "arguments": {"command": "true"}}


def test_one_tool_call_repeated_across_records_counts_once(tmp_path):
    # OMP writes the same block (same id) in message_start, message_end and
    # turn_end. A real 42-call wake read 126 before this; the threshold must see 42.
    p = tmp_path / "s.jsonl"
    records = []
    for n in range(42):
        block = _identified(f"call_{n}")
        for kind in ("message_start", "message_end", "turn_end"):
            records.append({"type": kind, "message": {"role": "assistant", "content": [block]}})
    _write(p, records)
    calls, _, _, _ = stl.trailing_loop(str(p))
    assert calls == 42


def test_a_call_without_an_id_still_counts(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_assistant([_call()]) for _ in range(3)])
    calls, _, _, _ = stl.trailing_loop(str(p))
    assert calls == 3


def _write(path, records):
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")


def test_trailing_loop_counts_calls_since_last_prose(tmp_path):
    p = tmp_path / "s.jsonl"
    records = [_assistant([_call()]) for _ in range(3)]
    records.append(_assistant([_text("conclusion")]))
    records += [_assistant([_call()]) for _ in range(5)]
    _write(p, records)
    calls, quiet_s, _, _ = stl.trailing_loop(str(p))
    assert calls == 5
    assert quiet_s is None  # no timestamps in this fixture


def test_prose_resets_the_loop(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_assistant([_call()]) for _ in range(70)] + [_assistant([_text()])])
    calls, _, _, _ = stl.trailing_loop(str(p))
    assert calls == 0


def _home_with_stream(tmp_path, n_calls, *, yielded=False, prose=False):
    home = tmp_path / "home"
    wakes = home / "wakes"
    wakes.mkdir(parents=True)
    records = [_assistant([_call()]) for _ in range(n_calls)]
    if prose:
        records.append(_assistant([_text()]))
    name = "wake-field-review-1"
    _write(wakes / f"{name}.prompt.out.jsonl", records)
    if yielded:
        (wakes / f"{name}.yield.json").write_text("{}")
    return home


def test_red_for_long_silent_loop_without_yield(tmp_path):
    home = _home_with_stream(tmp_path, 126)
    state, findings, _ = stl.scan(str(home), now=time.time())
    assert state == "RED"
    assert findings[0]["calls"] == 126


def test_green_when_wake_wrote_prose(tmp_path):
    home = _home_with_stream(tmp_path, 126, prose=True)
    state, _, _ = stl.scan(str(home), now=time.time())
    assert state == "GREEN"


def test_green_when_wake_yielded(tmp_path):
    home = _home_with_stream(tmp_path, 126, yielded=True)
    state, _, _ = stl.scan(str(home), now=time.time())
    assert state == "GREEN"


def test_green_when_cut_wake_settled_with_work_record(tmp_path):
    # 2026-12-20 genome wake 1797741891763800122: engine cut the loop at 04:59:49Z and
    # wrote work.json (no yield.json); the fresh stream still read RED as "in flight" and
    # woke health for a loop that had already ended.
    home = _home_with_stream(tmp_path, 126)
    (home / "wakes" / "wake-field-review-1.work.json").write_text("{}")
    state, findings, _ = stl.scan(str(home), now=time.time())
    assert state == "GREEN"
    assert findings == []


def test_green_when_trailing_call_is_the_yield_itself(tmp_path):
    # No receipt yet: the wake is between issuing `mishe yield` inside a bash
    # heredoc and the receipt landing. The run must end at that call, not
    # read RED while it yields (measured 2026-12-12: 1 of 2900 receipts).
    home = tmp_path / "home"
    wakes = home / "wakes"
    wakes.mkdir(parents=True)
    records = [_assistant([_call()]) for _ in range(126)]
    records.append(_assistant([{
        "type": "toolCall", "id": "yield-1", "name": "bash",
        "arguments": {"command": "cat > /tmp/wall.md <<'EOF'\ndone\nEOF\nmishe yield --result changed < /tmp/wall.md"},
    }]))
    _write(wakes / "wake-field-review-1.prompt.out.jsonl", records)
    state, _, _ = stl.scan(str(home), now=time.time())
    assert state == "GREEN"


def test_prompt_mentioning_yield_does_not_end_the_run(tmp_path):
    # Raw text must never count: every wake prompt contains `mishe yield`.
    home = tmp_path / "home"
    wakes = home / "wakes"
    wakes.mkdir(parents=True)
    records = [{"type": "message_end", "message": {"role": "user",
                "content": [{"type": "text", "text": "run mishe yield --result changed"}]}}]
    records += [_assistant([_call()]) for _ in range(126)]
    _write(wakes / "wake-field-review-1.prompt.out.jsonl", records)
    state, _, _ = stl.scan(str(home), now=time.time())
    assert state == "RED"


def test_short_loop_stays_green(tmp_path):
    home = _home_with_stream(tmp_path, 10)
    state, _, _ = stl.scan(str(home), now=time.time())
    assert state == "GREEN"


def test_stale_stream_outside_window_is_ignored(tmp_path):
    home = _home_with_stream(tmp_path, 126)
    path = home / "wakes" / "wake-field-review-1.prompt.out.jsonl"
    old = time.time() - 10 * 3600
    os.utime(path, (old, old))
    state, _, _ = stl.scan(str(home), now=time.time())
    assert state == "GREEN"


def test_cut_stream_untouched_for_minutes_is_not_in_flight(tmp_path):
    home = _home_with_stream(tmp_path, 126)
    path = home / "wakes" / "wake-field-review-1.prompt.out.jsonl"
    old = time.time() - 20 * 60
    os.utime(path, (old, old))
    state, _, _ = stl.scan(str(home), now=time.time())
    assert state == "GREEN"


def test_file_mode_missing_stream_is_unknown_not_red(tmp_path):
    """The --file contract: 2 is UNKNOWN (cannot read), 1 is RED (loop found)."""
    assert stl.main(["home", "--file", str(tmp_path / "absent.jsonl")]) == 2


def test_file_mode_reads_a_stream(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [_assistant([_call()]) for _ in range(70)])
    assert stl.main(["home", "--file", str(p)]) == 1
    _write(p, [_assistant([_text()])])
    assert stl.main(["home", "--file", str(p)]) == 0


def _distinct_calls(n):
    return [_assistant([{"type": "toolCall", "id": f"c{i}", "name": "bash",
                         "arguments": {"command": f"echo {i}"}}]) for i in range(n)]


def test_a_repeated_call_is_a_loop_even_below_the_call_threshold(tmp_path):
    # Measured 2026-12-12: real loops repeat one exact call (`true` x100); the
    # call count alone missed them when they were short or interleaved with
    # other work. 25 calls, 20 of them identical, must read RED.
    p = tmp_path / "s.jsonl"

    def _loop(n):
        # A loop reissues the same command under a fresh id each time.
        return _assistant([{"type": "toolCall", "id": f"loop-{n}", "name": "bash",
                            "arguments": {"command": "true"}}])

    _write(p, _distinct_calls(5) + [_loop(n) for n in range(20)])
    calls, _, max_repeat, _ = stl.trailing_loop(str(p))
    assert calls == 25
    assert max_repeat == 20
    assert stl.main(["home", "--file", str(p)]) == 1


def test_many_distinct_calls_are_not_a_loop(tmp_path):
    # A long wake doing real work is many calls, each once. Measured
    # 2026-12-12 over 3521 retained streams: 286 yielded wakes had >=60
    # distinct calls silent >=600 s (pub 112 calls/1048 s published and
    # yielded); the old count+quiet rule fired on all of them. Distinct
    # silent work must stay GREEN; only a repeated call is a loop.
    p = tmp_path / "s.jsonl"
    _write(p, _distinct_calls(200))
    calls, _, max_repeat, _ = stl.trailing_loop(str(p))
    assert calls == 200
    assert max_repeat == 1
    assert stl.main(["home", "--file", str(p)]) == 0


def test_prose_resets_the_repeat_count(tmp_path):
    p = tmp_path / "s.jsonl"
    loop = _assistant([{"type": "toolCall", "id": "loop", "name": "bash",
                        "arguments": {"command": "true"}}])
    _write(p, [loop for _ in range(30)] + [_assistant([_text("done")])])
    calls, _, max_repeat, _ = stl.trailing_loop(str(p))
    assert calls == 0
    assert max_repeat == 0


def _placeholder_call(call_id):
    return {"type": "message_start", "message": {"role": "assistant", "content": [
        {"type": "toolCall", "id": call_id, "name": "bash", "arguments": {"i": ""}}]}}


def _full_call(call_id, arguments):
    return {"type": "message_end", "message": {"role": "assistant", "content": [
        {"type": "toolCall", "id": call_id, "name": "bash", "arguments": arguments}]}}


def test_placeholder_message_start_does_not_collapse_distinct_calls(tmp_path):
    # qwen4-35b-a3b (health wake 1797694975304153881) wrote message_start tool
    # blocks as a stub {"i": ""} under the same id message_end carried the real
    # arguments. Keeping the first block collapsed every bash call onto one
    # key and reported 176 repeats for a stream whose real max was 43.
    p = tmp_path / "s.jsonl"
    records = []
    for n in range(25):
        records.append(_placeholder_call(f"c{n}"))
        records.append(_full_call(f"c{n}", {"i": f"step {n}", "command": f"echo {n}"}))
    _write(p, records)
    calls, _, max_repeat, _ = stl.trailing_loop(str(p))
    assert calls == 25
    assert max_repeat == 1
    assert stl.main(["home", "--file", str(p)]) == 0


def test_real_repeat_survives_a_placeholder_message_start(tmp_path):
    p = tmp_path / "s.jsonl"
    records = []
    for n in range(25):
        records.append(_placeholder_call(f"c{n}"))
        records.append(_full_call(f"c{n}", {"i": "poll", "command": "true"}))
    _write(p, records)
    calls, _, max_repeat, _ = stl.trailing_loop(str(p))
    assert calls == 25
    assert max_repeat == 25
    assert stl.main(["home", "--file", str(p)]) == 1


def _timed(block, ts):
    return {"type": "message_end", "message": {"role": "assistant", "content": [block],
                                              "timestamp": ts}}


def test_quiet_span_is_the_trailing_run_not_the_whole_wake(tmp_path):
    """The 2026-12-19 health hard cap: 43x one call over ~21 min inside a 34 min wake.

    Earlier distinct work in the same silent run must not inflate the reported span: the
    detector fires on the repeat, so the time it reports is the time that repeat took.
    """
    p = tmp_path / "s.jsonl"
    base = 1_797_694_985_199
    records = [_timed({"type": "toolCall", "id": f"w{n}", "name": "bash",
                       "arguments": {"command": f"work {n}"}}, base + n * 1000)
               for n in range(30)]
    records += [_timed({"type": "toolCall", "id": f"r{n}", "name": "bash",
                        "arguments": {"command": "true"}}, base + 30_000 + n * 30_000)
                for n in range(20)]
    _write(p, records)
    calls, quiet_s, max_repeat, _ = stl.trailing_loop(str(p))
    assert calls == 50
    assert max_repeat == 20
    assert quiet_s == 19 * 30.0


def test_quiet_span_resets_with_prose(tmp_path):
    p = tmp_path / "s.jsonl"
    records = [_timed(_call(), 1000), _timed(_call(), 2000),
               _timed(_text("conclusion"), 2000),
               _timed(_call(), 5000), _timed(_call(), 6000)]
    _write(p, records)
    _, quiet_s, _, _ = stl.trailing_loop(str(p))
    # The pre-prose calls are dropped: the span is the post-prose run (5000 -> 6000).
    assert quiet_s == 1000.0

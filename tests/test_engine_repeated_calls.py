"""A tool-call loop is not wake progress (docs wake wake-docs-1795832242184929454, 2026-11-28).

That wake alternated two bash calls for most of its run and its output kept growing, so the idle
gap never cut it. A full window of recent calls using few distinct calls is a loop; its output is
not progress until a new kind of call breaks the window.
"""
import json

from mishe_tauftauf import engine_boundary as boundary
from mishe_tauftauf import engine_process as proc

WINDOW = boundary.REPEAT_WINDOW


def call(command: str, call_id: str) -> bytes:
    return (f'{{"type":"tool_execution_start","toolCallId":"{call_id}","toolName":"bash",'
            f'"args":{{"command":"{command}"}}}}\n').encode()


def result(call_id: str) -> bytes:
    return f'{{"type":"tool_execution_end","toolCallId":"{call_id}","toolName":"bash"}}\n'.encode()


def test_a_short_run_of_identical_calls_still_counts_as_progress():
    repeat: dict = {}
    data = b"".join(call("git status", f"c{i}") + result(f"c{i}")
                    for i in range(boundary.REPEAT_RUN - 1))
    assert boundary.progress_bytes(data, repeat=repeat) == (len(data), len(data))
    assert repeat.get("looping") is None


def test_an_exact_run_flags_before_the_full_window():
    """An exact run of REPEAT_RUN identical calls is already a loop; it must not wait for 60 calls.

    Two single-call loops (2026-12-19 rust-plan 134x, 2026-12-20 genome 56x)
    waited out the full window before the loop-stall cut began.  The run rule
    flags at REPEAT_RUN, stops counting its output as progress immediately,
    and a different call breaks it and counts again.
    """
    repeat: dict = {}
    line = call("git status", "c0")
    data = b"".join(line for _ in range(boundary.REPEAT_RUN - 1))
    assert boundary.progress_bytes(data, repeat=repeat) == (len(data), len(data))
    assert repeat.get("looping") is None

    flagged = boundary.progress_bytes(line, repeat=repeat)
    assert repeat["looping"] is True
    assert repeat["loop_keys"] == (boundary._loop_key(json.loads(line)),)
    assert flagged == (0, len(line))

    more = boundary.progress_bytes(line, repeat=repeat)
    assert more == (0, len(line))

    fresh = call("git log -1", "z0")
    assert boundary.progress_bytes(fresh, repeat=repeat) == (len(fresh), len(fresh))
    assert repeat.get("looping") is False


def test_a_loop_of_identical_calls_is_not_progress():
    repeat: dict = {}
    data = b"".join(call("grep -rn x docs/", f"c{i}") + result(f"c{i}") for i in range(WINDOW + 200))
    progress, consumed = boundary.progress_bytes(data, repeat=repeat)
    assert consumed == len(data)
    assert progress < (WINDOW + 2) * len(call("grep -rn x docs/", "c0") + result("c0"))


def test_an_alternating_loop_is_not_progress():
    # The failed docs wake alternated two commands: a per-call-identical check missed it.
    repeat: dict = {}
    data = b"".join(call("git status" if i % 2 else "grep x docs/", f"c{i}") + result(f"c{i}")
                    for i in range(WINDOW + 200))
    progress, consumed = boundary.progress_bytes(data, repeat=repeat)
    assert consumed == len(data)
    assert progress < len(data) // 2


def test_a_near_repeat_loop_with_six_variants_is_not_progress():
    """The 2026-12-19 health hard cap drifted between 6 variants of 2 polling commands.

    Its last 60 calls held 6 distinct keys (a signal read, with and without a trailing ``ls``,
    beside clock-varying ``find``) for ~15 calls before dropping to 3, so the 3-distinct rule
    flagged it late. Six variants of one probe is still a loop, not varied work.
    """
    repeat: dict = {}
    variants = [f"mishe signal show x 2>&1; echo ---; ls -la f.{i}" for i in range(6)]
    data = b"".join(call(variants[i % 6], f"c{i}") for i in range(WINDOW))
    progress, _ = boundary.progress_bytes(data, repeat=repeat)
    assert repeat["looping"] is True
    assert progress < len(data)


def test_varied_work_is_progress_even_with_many_calls():
    repeat: dict = {}
    data = b"".join(call(f"step {i}", f"c{i}") + result(f"c{i}") for i in range(WINDOW * 3))
    assert boundary.progress_bytes(data, repeat=repeat) == (len(data), len(data))


def test_a_new_kind_of_call_breaks_the_loop():
    repeat: dict = {}
    loop = b"".join(call("git status", f"a{i}") for i in range(WINDOW + 10))
    assert boundary.progress_bytes(loop, repeat=repeat)[0] < len(loop)
    varied = b"".join(call(f"work {i}", f"z{i}") for i in range(WINDOW))
    # The old loop stays in the window until enough new calls push it out, so the first few count late.
    progress = boundary.progress_bytes(varied, repeat=repeat)[0]
    assert progress >= len(varied) - 10 * len(call("work 0", "z0"))


def test_the_reader_keeps_the_loop_state_across_reads(tmp_path):
    path = tmp_path / "stream"
    reader = proc._ProgressReader(path)
    path.write_bytes(b"".join(call("ls", f"a{i}") for i in range(WINDOW)))
    first = reader.poll()
    path.write_bytes(path.read_bytes() + b"".join(call("ls", f"b{i}") for i in range(100)))
    second = reader.poll()
    assert second == first, "a loop continued across reads still counted as progress"


def test_without_repeat_state_the_counting_is_unchanged():
    data = b"".join(call("git status", f"c{i}") for i in range(WINDOW + 100))
    assert boundary.progress_bytes(data) == (len(data), len(data))


def test_heartbeats_are_still_not_progress_inside_a_loop():
    repeat: dict = {}
    heartbeat = b'{"type":"tool_execution_update","partialResult":{}}\n'
    data = b"".join(call("ls", f"c{i}") for i in range(WINDOW + 5)) + heartbeat
    progress, _ = boundary.progress_bytes(data, repeat=repeat)
    assert progress < len(data) - len(heartbeat)



def test_a_full_cycle_window_is_a_loop():
    repeat: dict = {}
    pattern = ["sed -n 1,5p f", "grep a f", "sed -n 1,5p f", "grep a f"]
    data = b"".join(call(pattern[i % 4], f"c{i}") for i in range(WINDOW))
    boundary.progress_bytes(data, repeat=repeat)
    assert repeat["looping"] is True


def test_a_loop_stays_a_loop_through_one_more_variation():
    # After the loop, a single new command must not hand the whole run back its progress: the
    # latch clears only on a call outside the repeating pattern.
    repeat: dict = {}
    loop = b"".join(call("sed -n 1,5p f" if i % 2 else "grep a f", f"c{i}") for i in range(WINDOW))
    boundary.progress_bytes(loop, repeat=repeat)
    assert repeat["looping"] is True
    one_off = call("git status", "zz")
    boundary.progress_bytes(one_off, repeat=repeat)
    assert repeat["looping"] is False
    # ... and the calls after it count again.
    after = call("git log -1", "yy")
    assert boundary.progress_bytes(after, repeat=repeat)[0] == len(after)


def _compact_call(command: str, call_id: str) -> bytes:
    row = {"type": "tool_execution_start", "toolCallId": call_id, "toolName": "bash",
           "args": {"command": command}}
    return (json.dumps(row, separators=(",", ":")) + "\n").encode()


def test_clock_varying_polling_loop_is_not_progress():
    """The 2026-12-19 health hard cap polled with the current minute in the command.

    75 ``find ... -newermt "<date HH:MM>"`` calls each had a fresh exact key, so the strict key
    saw varied work. With clock tokens redacted the last window has three distinct calls but no
    short repeating cycle (30 find-minute variants, then two signal reads), so the distinct-key
    rule must flag it as a loop too.
    """
    repeat: dict = {}
    find = 'find .mishe-tauftauf -name "*wait-stall*" -newermt "2026-12-19 16:{:02d}"'
    signal = "mishe signal show signal-coverage"
    lines = ([_compact_call(find.format(57 + i), f"f{i}") for i in range(30)]
             + [_compact_call(signal, f"a{i}") for i in range(15)]
             + [_compact_call(signal + "; ls -la *.json", f"b{i}") for i in range(15)]
             + [_compact_call(find.format(10 + i), f"g{i}") for i in range(10)])
    data = b"".join(lines)
    progress, consumed = boundary.progress_bytes(data, repeat=repeat)
    assert consumed == len(data)
    assert repeat["looping"] is True
    assert progress <= len(b"".join(lines[:boundary.REPEAT_WINDOW - 1]))


def test_a_few_distinct_calls_without_a_short_cycle_are_still_a_loop():
    repeat: dict = {}
    pattern = ["sed -n 1,5p f", "grep a f", "sed -n 1,5p f", "grep b f"]
    data = b"".join(_compact_call(pattern[i % 4], f"c{i}")
                    for i in range(boundary.REPEAT_WINDOW))
    boundary.progress_bytes(data, repeat=repeat)
    assert repeat["looping"] is True


def test_varied_work_with_timestamps_stays_distinct():
    repeat: dict = {}
    data = b"".join(_compact_call(f"run {i} at 2026-12-19 16:{i:02d}", f"c{i}")
                    for i in range(boundary.REPEAT_WINDOW * 2))
    progress, consumed = boundary.progress_bytes(data, repeat=repeat)
    assert consumed == len(data)
    assert progress == len(data)
    assert repeat.get("looping") is None


def test_an_exact_run_after_a_full_window_still_flags():
    """An exact run of REPEAT_RUN identical calls after the 60-call window is full must still flag.

    The 2026-12-20 16:47Z genome wake (wake-genome-1797785249222579794) issued 27
    consecutive identical bash calls after 70 varied calls; the run check was only
    evaluated while the window was filling, so the loop went unflagged and the wake
    burned to its 2100 s hard cap.
    """
    repeat: dict = {}
    varied = b"".join(call(f"work {i}", f"v{i}") for i in range(WINDOW))
    assert boundary.progress_bytes(varied, repeat=repeat) == (len(varied), len(varied))
    assert repeat.get("looping") is None

    line = call("git status", "r0")
    run = b"".join(line for _ in range(boundary.REPEAT_RUN - 1))
    assert boundary.progress_bytes(run, repeat=repeat) == (len(run), len(run))
    assert repeat.get("looping") is None

    flagged = boundary.progress_bytes(line, repeat=repeat)
    assert repeat["looping"] is True
    assert repeat.get("loop_keys") == (boundary._loop_key(json.loads(line)),)
    assert flagged == (0, len(line))

    fresh = call("git log -1", "z0")
    assert boundary.progress_bytes(fresh, repeat=repeat) == (len(fresh), len(fresh))
    assert repeat.get("looping") is False


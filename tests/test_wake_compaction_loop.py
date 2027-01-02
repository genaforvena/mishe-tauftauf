"""wake-compaction-loop: RED stays on running overflows; finished overflows are observed on GREEN."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "wake-compaction-loop.py"
NOW = 1_795_900_000.0

COMPACT = '{"type":"auto_compaction_start","action":"context-full"}\n'
LENGTH = '{"type":"turn_end","stopReason":"length"}\n'
YIELD = '{"type":"tool_call","command":"mishe yield --result changed"}\n'


def load():
    spec = importlib.util.spec_from_file_location("wake_compaction_loop_check", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_wake(wakes: Path, key: str, role: str, body: str, age_s: float) -> Path:
    path = wakes / f"wake-{role}-{key}.prompt.out.jsonl"
    path.write_text(body, encoding="utf-8")
    os.utime(path, (NOW - age_s, NOW - age_s))
    return path


def write_completion(path: Path, *, result: str | None, cut: str | None = None) -> Path:
    key = path.name.removesuffix(".prompt.out.jsonl")
    receipt = path.with_name(f"{key}.work.json")
    record = {"wake_key": key, "ended_at": path.stat().st_mtime, "claimed_result": result}
    if cut is not None:
        record["cut"] = {"at": path.stat().st_mtime, "kind": cut}
    receipt.write_text(json.dumps(record), encoding="utf-8")
    return receipt


@pytest.fixture()
def wakes(tmp_path):
    directory = tmp_path / "wakes"
    directory.mkdir()
    return directory


def test_finished_overflowing_wake_is_observed_not_red(wakes):
    module = load()
    path = write_wake(wakes, "111", "senses", COMPACT * 3 + YIELD, age_s=module.ACTIVE_S + 600)
    write_completion(path, result="changed")
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "GREEN" in message
    assert "overflow history" in message
    assert "senses wake-senses-111" in message
    assert "3 context-full compaction(s)" in message


def test_finished_overflow_without_yield_is_not_reported_as_a_yield(wakes):
    module = load()
    path = write_wake(wakes, "666", "pub", COMPACT * 3 + LENGTH, age_s=module.ACTIVE_S + 600)
    write_completion(path, result=None)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "overflow history" in message
    assert "pub wake-pub-666" in message
    assert "exited without a yield" in message
    assert "yielded" not in message


def test_history_names_the_hard_cap_that_ended_a_wake(wakes):
    # 92 of 129 hard caps in the site's retained records show no overflow in their stream tail
    # (a busy wake cut at the 70-min route cap), so without the cut kind a GREEN history line
    # reads as a finished wake and hides the cap that ended it.
    module = load()
    path = write_wake(wakes, "668", "steward", COMPACT * 3 + LENGTH, age_s=module.ACTIVE_S + 600)
    write_completion(path, result=None, cut="hard_cap")
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "steward wake-steward-668" in message
    assert "exited without a yield, cut hard_cap" in message


def test_fresh_completed_overflow_is_history_even_if_a_yield_was_attempted(wakes):
    module = load()
    path = write_wake(wakes, "667", "field-review", COMPACT * 3 + YIELD, age_s=60)
    write_completion(path, result=None)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "field-review wake-field-review-667" in message
    assert "exited without a yield" in message


def test_fresh_completed_overflow_uses_recorded_yield_outside_stream_tail(wakes):
    module = load()
    path = write_wake(wakes, "668", "pub", COMPACT * 3, age_s=60)
    write_completion(path, result="verified")
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "3 context-full compaction(s)" in message
    assert "yielded" in message


def test_fresh_completed_overflow_without_yield_does_not_route_red(wakes):
    module = load()
    path = write_wake(wakes, "669", "docs", COMPACT * 3, age_s=60)
    write_completion(path, result=None)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "exited without a yield" in message


@pytest.mark.parametrize("bad_receipt", ["{", "null", '{"wake_key":"wake-docs-other"}'])
def test_broken_completion_receipt_leaves_lifecycle_unknown(wakes, bad_receipt):
    module = load()
    path = write_wake(wakes, "670", "docs", COMPACT * 3, age_s=60)
    receipt = write_completion(path, result=None)
    receipt.write_text(bad_receipt, encoding="utf-8")
    code, message = module.evaluate(wakes, NOW)
    assert code == 3
    assert "UNKNOWN" in message
    assert receipt.name in message


def test_running_overflow_without_yield_is_still_red(wakes):
    module = load()
    write_wake(wakes, "222", "pub", COMPACT + LENGTH, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "RED" in message
    assert "pub wake-pub-222" in message


def test_long_active_wake_without_yield_is_warned_before_hard_cap(wakes):
    module = load()
    started_ns = str(int((NOW - 46 * 60) * 1_000_000_000))
    write_wake(wakes, started_ns, "health", '{"type":"tool_execution_start"}\n', age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "long-running wake" in message
    assert "46 min old" in message
    # Length alone does not distinguish a busy wake from a loop, and prose is the measured
    # separator: 594 of 597 yielding wakes of 20+ turns wrote prose, 50 of 70 hard-cap cuts wrote
    # none. A silent long wake is the hit; the counts let a reader check the tail itself.
    assert "0 assistant turn(s), 0 prose char(s), 0 repeated tool call(s)" in message


def test_silent_wake_at_26_min_is_not_warned(wakes):
    """2026-12-14 rust-plan wake: 26 min, 58 turns, 0 prose, then yielded `changed`
    with an attributed commit. Silent-at-25 yielded 169:65 no-yield over 30 d of
    receipts (subq-savant 97:12), so the long-silent gate moved to 45 min."""
    module = load()
    started_ns = str(int((NOW - 26 * 60) * 1_000_000_000))
    write_wake(wakes, started_ns, "rust-plan", '{"type":"tool_execution_start"}\n', age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "long-running wake" not in message


def test_long_active_wake_that_writes_prose_is_not_warned(wakes):
    """The 03:30Z health wake: 131 turns, all with prose, flagged only for being long-running."""
    module = load()
    started_ns = str(int((NOW - 46 * 60) * 1_000_000_000))
    turn = ('{"type":"message_end","message":{"role":"assistant","content":'
            '[{"type":"text","text":"Reading the check."}]}}\n')
    write_wake(wakes, started_ns, "health", turn * 3, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "long-running wake" not in message


def test_long_wake_with_stale_stream_is_not_claimed_active(wakes):
    module = load()
    started_ns = str(int((NOW - 50 * 60) * 1_000_000_000))
    write_wake(wakes, started_ns, "health", '{"type":"tool_execution_start"}\n',
               age_s=module.ACTIVE_S + 1)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "long-running wake" not in message


def test_long_wake_with_yield_command_is_not_warned(wakes):
    module = load()
    started_ns = str(int((NOW - 46 * 60) * 1_000_000_000))
    write_wake(wakes, started_ns, "health", YIELD, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "long-running wake" not in message


def test_older_overflow_without_completion_is_reported_with_unknown_lifecycle(wakes):
    module = load()
    write_wake(wakes, "223", "pub", COMPACT + LENGTH, age_s=module.ACTIVE_S + 60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "no yield command seen, completion unconfirmed" in message


def test_missing_wake_directory_is_unknown(tmp_path):
    code, message = load().evaluate(tmp_path / "wakes", NOW)
    assert code == 3
    assert "UNKNOWN" in message


def test_running_wake_with_yield_is_not_reported_as_finished(wakes):
    module = load()
    write_wake(wakes, "333", "health", COMPACT * 2 + YIELD, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "overflow history" not in message


def test_finished_wake_outside_window_is_ignored(wakes):
    module = load()
    write_wake(wakes, "444", "senses", COMPACT * 5 + YIELD, age_s=module.WINDOW_S + 60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "overflow history" not in message


def test_finished_wake_below_threshold_is_ignored(wakes):
    module = load()
    write_wake(wakes, "555", "steward", COMPACT + YIELD, age_s=module.ACTIVE_S + 600)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "overflow history" not in message


HANDOFF = '{"type":"auto_compaction_start","reason":"threshold","action":"handoff"}\n'


def _prose_turn(text: str = "checked the next file and recorded the result") -> str:
    return json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [
        {"type": "text", "text": text}]}}, separators=(",", ":")) + "\n"


def test_running_handoff_loop_without_yield_is_red(wakes):
    # 2026-11-28 docs wake 1795902391380412621: four threshold handoffs, no length turn, no context-full.
    module = load()
    write_wake(wakes, "777", "docs", HANDOFF * 4, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "docs wake-docs-777" in message
    assert "4 handoff(s)" in message


def test_routine_threshold_handoffs_with_work_between_are_not_a_loop(wakes):
    # 2027-01-02 senses wake 1798866241325179900: 5 threshold handoffs over 75 assistant turns
    # with prose, yielded `changed`; the raw count fired RED at 12, 18 and 24 min under the 60k
    # overlay (8b3a56bbc).
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    body = "".join(_prose_turn() * 15 + HANDOFF for _ in range(5))
    write_wake(wakes, started_ns, "senses", body, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "GREEN" in message


def test_repeated_handoffs_after_a_long_work_run_are_still_a_loop(wakes):
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    body = _prose_turn() * 20 + HANDOFF * 4
    write_wake(wakes, started_ns, "docs", body, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "4 handoff(s)" in message


def test_running_inkling_tool_only_loop_is_red_before_handoff_threshold(wakes):
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    turn = ('{"type":"message_end","message":{"role":"assistant","content":'
            '[{"type":"tool_use","name":"bash","input":{}}]}}\n')
    write_wake(wakes, started_ns, "genome", ASSISTANT + turn * module.TOOL_ONLY_TURNS, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "20 assistant turns without prose" in message
    assert "inkling-local/inkling-2-mini" in message


def test_running_mistral_tool_only_loop_is_red(wakes):
    """The 2026-12-02 cut streams show the shape on every engine, not only Inkling."""
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    head = ('{"type":"message_start","message":{"role":"assistant",'
            '"provider":"nvidia","model":"mistralai/mistral-large-4-1t-a52b"}}\n')
    turn = ('{"type":"message_end","message":{"role":"assistant","content":'
            '[{"type":"tool_use","name":"bash","input":{}}]}}\n')
    write_wake(wakes, started_ns, "genome", head + turn * module.TOOL_ONLY_TURNS, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "20 assistant turns without prose" in message
    assert "nvidia/mistralai/mistral-large-4-1t-a52b" in message


def test_a_tool_only_stream_without_an_engine_name_is_not_red(wakes):
    """A stream with no assistant engine line cannot be attributed to a candidate: not a loop hit."""
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    turn = ('{"type":"message_end","message":{"role":"assistant","content":'
            '[{"type":"tool_use","name":"bash","input":{}}]}}\n')
    write_wake(wakes, started_ns, "genome", turn * (module.TOOL_ONLY_TURNS + 5), age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code != 2
    assert "without prose" not in message


def test_running_inkling_with_visible_prose_is_not_tool_only_red(wakes):
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    turn = ('{"type":"message_end","message":{"role":"assistant","content":'
            '[{"type":"text","text":"Checking the result."}]}}\n')
    write_wake(wakes, started_ns, "genome", ASSISTANT + turn * module.TOOL_ONLY_TURNS, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "without prose" not in message


def test_a_busy_tool_only_wake_with_distinct_calls_is_not_a_loop(wakes):
    """2026-12-08 field-review: 67 distinct calls in 68 turns, then a yield of `changed`.

    The turn count alone called this a loop while it was doing real work; a loop repeats itself.
    """
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    turns = "".join(
        f'{{"type":"message_end","message":{{"role":"assistant","content":'
        f'[{{"type":"toolCall","name":"bash","arguments":{{"command":"step {n}"}}}}]}}}}\n'
        for n in range(module.TOOL_ONLY_TURNS + 5))
    write_wake(wakes, started_ns, "field-review", ASSISTANT + turns, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "without prose" not in message


def test_a_tool_only_wake_repeating_its_calls_is_red(wakes):
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    turn = ('{"type":"message_end","message":{"role":"assistant","content":'
            '[{"type":"toolCall","name":"bash","arguments":{"command":"cat same"}}]}}\n')
    write_wake(wakes, started_ns, "genome", ASSISTANT + turn * module.TOOL_ONLY_TURNS, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "repeated tool call(s)" in message


def _tool_turn(command: str) -> str:
    return json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [
        {"type": "toolCall", "name": "bash", "arguments": {"command": command}}]}},
        separators=(",", ":")) + "\n"


def test_a_no_prose_interleaved_tail_concentration_is_red_before_whole_wake_share(wakes):
    """2026-12-20 07:20Z discover wake: 85 calls, 0 prose, 11x git-log and 14x signal poll.

    Whole-wake repeats (27/86) crossed 30% only on turn 85 and RED fired 30 s before the hard
    cap. Eight identical calls in the last 20 must be enough without waiting for the cumulative
    share, even though 7 of 55 turns here is below REPEAT_FRACTION.
    """
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    prefix = "".join(_tool_turn(f"work {n}") for n in range(35))
    tail = ("".join(_tool_turn(f"tail {n}") for n in range(12))
            + "".join(_tool_turn("git log -1") for _ in range(module.RECENT_REPEAT)))
    write_wake(wakes, started_ns, "discover", ASSISTANT + prefix + tail, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "55 assistant turns without prose" in message
    assert "8 of last 20 identical" in message


def test_seven_identical_calls_in_last_twenty_stay_below_the_recent_rule(wakes):
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    prefix = "".join(_tool_turn(f"work {n}") for n in range(35))
    tail = ("".join(_tool_turn(f"tail {n}") for n in range(13))
            + "".join(_tool_turn("git log -1") for _ in range(module.RECENT_REPEAT - 1)))
    write_wake(wakes, started_ns, "discover", ASSISTANT + prefix + tail, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "without prose" not in message


def _turns(repeats: int, distinct: int) -> str:
    """A no-prose stream: one repeated call `repeats` times, then `distinct` unique calls."""
    same = ('{"type":"message_end","message":{"role":"assistant","content":'
            '[{"type":"toolCall","name":"bash","arguments":{"command":"cat same"}}]}}\n')
    unique = "".join(
        f'{{"type":"message_end","message":{{"role":"assistant","content":'
        f'[{{"type":"toolCall","name":"bash","arguments":{{"command":"step {n}"}}}}]}}}}\n'
        for n in range(distinct))
    return same * repeats + unique


def test_a_repeating_wake_below_half_still_reads_as_a_loop(wakes):
    """2026-12-08 genome hard-cap: 151 turns, 65 repeated calls (0.43), cut with no yield.

    At REPEAT_FRACTION 0.5 that stream was GREEN, so the measured worst loops went unflagged.
    """
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    write_wake(wakes, started_ns, "genome", ASSISTANT + _turns(65, 86), age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "64 repeated tool call(s)" in message


def test_a_lightly_repeating_wake_that_yields_is_not_a_loop(wakes):
    """2026-12-08 genome overflow: 37 turns, 6 repeated calls (0.16), yielded `blocked`."""
    module = load()
    started_ns = str(int((NOW - 12 * 60) * 1_000_000_000))
    path = write_wake(wakes, started_ns, "genome", ASSISTANT + _turns(6, 31), age_s=60)
    write_completion(path, result="blocked")
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "without prose" not in message


WAKE_START_NS = str(int((NOW - 43 * 60) * 1_000_000_000))
ASSISTANT = ('{"type":"message_start","message":{"role":"assistant","provider":"inkling-local",'
             '"model":"inkling-2-mini"}}\n')


def test_running_overflow_names_age_and_engine(wakes):
    # 2026-11-30 senses wake 1796038932785759792: RED at 12:25Z, hard cap at 12:52Z on this model.
    module = load()
    write_wake(wakes, WAKE_START_NS, "senses", ASSISTANT + HANDOFF * 3, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert f"senses wake-senses-{WAKE_START_NS}, 43 min old, inkling-local/inkling-2-mini" in message


def test_finished_overflow_keeps_age_and_engine_in_history(wakes):
    module = load()
    path = write_wake(wakes, WAKE_START_NS, "senses", ASSISTANT + HANDOFF * 3, age_s=43 * 60)
    write_completion(path, result=None)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert f"senses wake-senses-{WAKE_START_NS}, 43 min old, inkling-local/inkling-2-mini" in message


def test_running_two_handoffs_without_yield_is_not_red(wakes):
    module = load()
    started_ns = str(int((NOW - 60) * 1_000_000_000))
    write_wake(wakes, started_ns, "docs", HANDOFF * 2, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0


def test_active_nonoverflow_with_invalid_start_time_is_unknown(wakes):
    write_wake(wakes, "bad-start", "docs", '{"type":"tool_execution_start"}\n', age_s=60)
    code, message = load().evaluate(wakes, NOW)
    assert code == 3
    assert "UNKNOWN" in message
    assert "start time is missing or invalid" in message


def test_finished_handoff_loop_is_observed_with_handoff_count(wakes):
    module = load()
    path = write_wake(wakes, "779", "docs", HANDOFF * 4, age_s=module.ACTIVE_S + 600)
    write_completion(path, result=None)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "overflow history" in message
    assert "4 handoff(s)" in message
    assert "exited without a yield" in message


GAVE_UP = ('{"type":"notice","level":"error","message":"Length-stop recovery gave up after 3 consecutive '
           '`length` responses from inkling-local/inkling-2-mini with no text or tool call."}\n')


def test_running_length_recovery_give_up_without_yield_is_red(wakes):
    # 2026-11-27 senses 1795891504 / 1795889740: the give-up notice follows length turns, no yield.
    module = load()
    write_wake(wakes, "780", "senses", GAVE_UP, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "senses wake-senses-780" in message
    assert "1 length-recovery give-up(s)" in message


def test_yield_hidden_in_a_bash_tool_call_counts_as_a_yield(wakes):
    # Real wakes run the yield inside a bash call's arguments (a wall heredoc then the command),
    # not as a top-level "command" field. Measured 2026-12-12: 1254 streams carried a yield
    # receipt that the strict field form never matched, so a running wake read as unyielded.
    module = load()
    started_ns = str(int((NOW - 46 * 60) * 1_000_000_000))
    command = ("cat > /tmp/w.md <<'EOF'\nwall text\nEOF\n"
               "mishe wall write --owner health --file /tmp/w.md && "
               "mishe yield --result changed --again 1h < /tmp/w.md")
    call = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [
        {"type": "toolCall", "name": "bash", "arguments": {"command": command}}]}},
        separators=(",", ":")) + "\n"
    write_wake(wakes, started_ns, "health", call, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "long-running wake" not in message


def test_the_yield_text_inside_an_edit_argument_is_not_a_yield(wakes):
    # Review finding on the 7dcc9751 release: every argument was serialized together, so an
    # edit or search whose old_string/pattern was the literal `mishe yield --result changed`
    # read as a yield and suppressed RED for a long silent wake with no receipt.
    module = load()
    started_ns = str(int((NOW - 46 * 60) * 1_000_000_000))
    edit = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [
        {"type": "toolCall", "name": "edit",
         "arguments": {"path": "checks/x.py", "old_string": "mishe yield --result changed"}}]}},
        separators=(",", ":")) + "\n"
    write_wake(wakes, started_ns, "health", edit, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "long-running wake" in message


def test_wake_prompt_mentioning_yield_is_not_a_yield(wakes):
    # The prompt itself instructs `mishe yield`; only a tool call's parsed arguments count, so a
    # long silent wake that merely re-read its instructions is still warned.
    module = load()
    started_ns = str(int((NOW - 46 * 60) * 1_000_000_000))
    read = ('{"type":"message_end","message":{"role":"assistant","content":'
            '[{"type":"toolCall","name":"read","arguments":{"path":"prompt.md"}}]}}\n')
    write_wake(wakes, started_ns, "health", read, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "long-running wake" in message


def test_finished_length_recovery_give_up_is_observed_not_red(wakes):
    module = load()
    path = write_wake(wakes, "781", "senses", GAVE_UP, age_s=module.ACTIVE_S + 600)
    write_completion(path, result=None)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "overflow history" in message
    assert "1 length-recovery give-up(s)" in message

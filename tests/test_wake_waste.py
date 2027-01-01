"""wake-waste: discarded wakes go RED, rolled up per candidate; a quiet window is GREEN, an unreadable ledger UNKNOWN."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import fcntl
from time import gmtime, strftime

import pytest

SPEC = importlib.util.spec_from_file_location("wake_waste", Path(__file__).parent.parent / "checks" / "wake-waste.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 10_000_000.0
HARD = "omp:minimax-code/MiniMax-M3.1-Flash:minimax-a"
DEAD = "omp:nvidia/nvidia/nemotron-3-ultra-550b-a55b:-"
GO = "omp:opencode-go/hy4-flash-free:-"


def ev(key=HARD, role="pub", outcome="timeout", reason="exceeded 2100s (hard cap)", at=NOW - 60, wake="w1", **extra):
    return {"event": "outcome", "outcome": outcome, "reason": reason, "role": role, "key": key, "wake": wake, "at": at,
            **extra}


def test_empty_window_is_green(tmp_path):
    assert mod.evaluate([], tmp_path, NOW)[0] == 0


def test_yielded_wake_is_ignored(tmp_path):
    assert mod.evaluate([ev(outcome="yielded", reason="")], tmp_path, NOW)[0] == 0


def test_old_loss_is_ignored(tmp_path):
    assert mod.evaluate([ev(at=NOW - mod.WINDOW_S - 1)], tmp_path, NOW)[0] == 0


def test_hard_cap_timeout_is_red_and_names_candidate(tmp_path):
    code, msg, _ = mod.evaluate([ev()], tmp_path, NOW)
    assert code == 2 and HARD in msg and "hard cap" in msg


def test_timeout_with_yield_receipt_is_separately_classified(tmp_path):
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "settled.yield.json").write_text(
        json.dumps({"result": "changed", "settled_at": NOW - 120}))

    code, msg, _ = mod.evaluate([ev(wake="settled"), ev(wake="unsettled")], tmp_path, NOW)

    assert code == 2
    assert "1x timeout after yield receipt" in msg
    assert "1x hard cap" in msg


def test_a_receipt_from_the_retry_after_a_timeout_is_not_the_row_s_hand_back(tmp_path):
    # 2026-12-22 10:40Z: senses/docs/system1 timed out on no first output, were retried on
    # another candidate, and settled under the same key 20/5/1 min later. The receipt is
    # the retry's, so the row is an ordinary first-output cut, not a lost hand-back.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "retried.yield.json").write_text(
        json.dumps({"result": "verified", "settled_at": NOW + 1200}))

    code, msg, _ = mod.evaluate(
        [ev(wake="retried", reason="engine timed out: no first output within 120s")], tmp_path, NOW)

    assert code == 2
    assert "timeout after yield receipt" not in msg
    assert "1x no first output" in msg


def test_a_retry_settling_inside_the_slack_is_not_the_timeout_s_own_receipt(tmp_path):
    # 2027-01-01 19:35:38Z senses: first-output cut on the tokenrouter free candidate, retried
    # on the claude safety net and yielded 50 s later under the same wake key. The receipt fell
    # inside the 60 s clock-order slack, so the row read "timeout after yield receipt".
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "retried.yield.json").write_text(
        json.dumps({"result": "verified", "settled_at": NOW - 50}))
    events = [ev(wake="retried", cut="first_output", reason="no first output within 120s", at=NOW - 100),
              ev(wake="retried", outcome="yielded", reason="", at=NOW - 45)]

    code, msg, _ = mod.evaluate(events, tmp_path, NOW)
    assert code == 2
    assert "1x no first output" in msg
    assert "timeout after yield receipt" not in msg

    # The fleet 24 h line counts it as retried-and-settled, not receipted by the cut itself.
    note = mod.fleet_day_note(events, NOW, tmp_path)
    assert "1x first_output" in note or "1x no first output" in note
    assert "1 receipted" not in note
    assert "1 retried and settled" in note


def test_a_live_tool_wait_past_grace_is_not_named_no_output(tmp_path):
    # The witness wake 2026-12-08 14:50Z was cut at the tool-wait grace bound with live jobs; that is
    # a separate class from a provider that went silent.
    reason = "engine timed out: exceeded 1800s (a tool wait ran past its 600s grace; no output growth for 300s)"
    _, msg, _ = mod.evaluate([ev(wake="grace", reason=reason)], tmp_path, NOW)
    assert "tool wait past grace" in msg and "no output" not in msg

def test_no_first_output_is_named_distinctly(tmp_path):
    # 2026-12-13: system1 03:47Z and 11 other wakes in 48 h were cut at the 120 s first-output
    # bound (provider never started) and all read as the generic timeout class in wake-waste.
    reason = "engine timed out: no first output within 120s"
    code, msg, _ = mod.evaluate([ev(wake="slowstart", reason=reason)], tmp_path, NOW)
    assert code == 2 and "1x no first output" in msg
    _, hard_msg, _ = mod.evaluate([ev(wake="hard")], tmp_path, NOW)
    assert "no first output" not in hard_msg


@pytest.mark.parametrize(("cut", "cause"), [
    ("hard_cap", "hard cap"),
    ("stall", "silent stall"),
    ("idle_gap", "no output"),
    ("first_output", "no first output"),
    ("tool_wait_grace", "tool wait past grace"),
    ("soft_deadline", "soft deadline"),
])
def test_timeout_cut_field_is_the_primary_classification(cut, cause):
    assert mod.classify(ev(cut=cut, reason="legacy or misleading reason")) == cause


def test_missing_or_unknown_cut_falls_back_to_reason_text():
    assert mod.classify(ev(reason="exceeded 2100s (hard cap)")) == "hard cap"
    assert mod.classify(ev(cut="future_cut", reason="no first output within 120s")) == "no first output"


def test_recurrence_first_output_count_uses_cut_with_reason_fallback(tmp_path):
    events = [ev(at=NOW - 30, wake="a", cut="first_output", reason="opaque"),
              ev(at=NOW - 20, wake="b", reason="no first output within 120s")]
    note = mod.recurrence_note(events, HARD, NOW, tmp_path)
    assert "2 loss(es) of 2 outcome(s)" in note and "2x no first output" in note

def test_recurrence_breakdown_names_distinct_classes(tmp_path):
    # 2026-12-15 wall: 29 losses collapsed into one line per candidate; the
    # repeating class was invisible beside the total. Mixed classes must each
    # be named, largest first.
    events = [
        ev(at=NOW - 30, wake="a", cut="hard_cap", reason="opaque"),
        ev(at=NOW - 20, wake="b", cut="hard_cap", reason="opaque"),
        ev(at=NOW - 10, wake="c", reason="no first output within 120s"),
    ]
    note = mod.recurrence_note(events, HARD, NOW, tmp_path)
    assert "3 loss(es) of 3 outcome(s) in 24 h across 1 role(s)" in note
    assert "classes: 2x hard cap, 1x no first output" in note


def test_decode_preserves_cut_field():
    row = {"event": "outcome", "outcome": "timeout", "reason": "exceeded 2100s",
           "at": "2026-12-14T05:00:00Z", "cut": "hard_cap"}
    assert mod.decode(json.dumps(row))['cut'] == "hard_cap"

def test_decode_preserves_first_output_latency():
    # The latency series the 120 s bound is judged by: 393 ledger rows carry it, so the
    # detector's view of a row must not drop it.
    row = {"event": "outcome", "outcome": "yielded", "reason": "", "at": "2026-12-14T18:57:49Z",
           "first_output_s": 15.0}
    assert mod.decode(json.dumps(row))['first_output_s'] == 15.0
    assert mod.decode(json.dumps({**row, "first_output_s": None}))['first_output_s'] is None


def test_decode_preserves_idle_seconds():
    # idle_s is what tells a hard cap hit while the engine was still producing from one hit
    # after it went quiet; the detector's view of a row must not drop it.
    row = {"event": "outcome", "outcome": "timeout", "reason": "exceeded 2100s (hard cap)",
           "at": "2026-12-15T17:41:47Z", "cut": "hard_cap", "idle_s": 24.8}
    assert mod.decode(json.dumps(row))['idle_s'] == 24.8
    assert mod.decode(json.dumps({k: v for k, v in row.items() if k != "idle_s"}))['idle_s'] is None


def test_hard_cap_shape_is_named_from_the_recorded_idle_seconds(tmp_path):
    # 2026-12-15 17:41Z genome: idle_s 24.8 after its last output; 2026-12-12 rust-plan:
    # idle_s 0 while five jobs ran. Without the stream the ledger still tells the two apart.
    # The busy threshold is six poll samples (30 s), covering a normal gap between progress
    # lines (median 20 s): below it the wake was still turning over when the cap hit; at or
    # above it the output had stopped. idle_s stays printed so the reader sees the exact gap.
    _, busy, _ = mod.evaluate([ev(wake="busy", idle_s=24.8)], tmp_path, NOW)
    assert "1x hard cap busy at cutoff (idle 24.8s)" in busy
    _, edge, _ = mod.evaluate([ev(wake="edge", idle_s=30)], tmp_path, NOW)
    assert "1x hard cap after 30s of silence (idle 30s)" in edge
    _, quiet, _ = mod.evaluate([ev(wake="quiet", idle_s=400)], tmp_path, NOW)
    assert "1x hard cap after 400s of silence (idle 400s)" in quiet
    _, unmeasured, _ = mod.evaluate([ev(wake="plain")], tmp_path, NOW)
    assert "1x hard cap" in unmeasured and "idle" not in unmeasured

    # 2026-12-20 pub tokenrouter 09:41:21Z recorded idle 84.2 s with no live process, and
    # discover inkling 07:59:54Z idle 189.9 s: both had stopped output well before the ceiling
    # and must not read "busy at cutoff" (the old 300 s boundary did).
    _, pub, _ = mod.evaluate([ev(wake="pub", idle_s=84.2)], tmp_path, NOW)
    assert "1x hard cap after 84.2s of silence (idle 84.2s)" in pub
    assert "busy at cutoff" not in pub
    _, stopped, _ = mod.evaluate([ev(wake="stopped", idle_s=189.9)], tmp_path, NOW)
    assert "1x hard cap after 189.9s of silence (idle 189.9s)" in stopped


def test_a_live_job_outranks_the_idle_shape(tmp_path):
    # A cap over a running job is the bound working, whatever the idle figure says.
    (tmp_path / "wakes").mkdir()
    heartbeat = {"type": "tool_execution_update", "toolCallId": "call-1", "toolName": "wait", "args": {},
                 "partialResult": {"details": {"jobs": [{"id": "bg_7", "type": "bash", "status": "running"}]}}}
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text(json.dumps(heartbeat) + "\n")
    _, msg, _ = mod.evaluate([ev(cut="hard_cap", idle_s=120.0)], tmp_path, NOW)
    assert "hard cap over a live job (bg_7 still running)" in msg and "of silence" not in msg


def test_a_cap_while_a_tool_call_is_open_is_not_named_silence(tmp_path):
    # 2026-12-27 01:45Z genome: 70.5 s at the 2100 s cap with its last bash call started and
    # never answered (host pressure timed out the cap's ps read, so cut detail had only idle_s).
    # An open tool call is not a silent model; a returned call keeps the silence shape.
    (tmp_path / "wakes").mkdir()
    start = {"type": "tool_execution_start", "toolCallId": "call-1", "toolName": "bash", "args": {}}
    (tmp_path / "wakes" / "open.prompt.out.jsonl").write_text(json.dumps(start) + "\n")
    _, msg, _ = mod.evaluate([ev(wake="open", cut="hard_cap", idle_s=70.5)], tmp_path, NOW)
    assert "1x hard cap over an open bash call (idle 70.5s)" in msg
    assert "of silence" not in msg

    end = {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash", "result": {}}
    (tmp_path / "wakes" / "closed.prompt.out.jsonl").write_text(
        json.dumps(start) + "\n" + json.dumps(end) + "\n")
    _, closed, _ = mod.evaluate([ev(wake="closed", cut="hard_cap", idle_s=70.5)], tmp_path, NOW)
    assert "1x hard cap after 70.5s of silence (idle 70.5s)" in closed


def test_a_cap_during_a_model_turn_is_named_as_a_turn_not_silence(tmp_path):
    # 2027-01-01 09:01Z rust-plan: 42.1 s idle at the 2100 s cap on the slow tokenrouter free
    # model (turns 20-40 s+) whose stream ended with a new turn_start after three successful
    # edit calls. The gap was a model turn, not a stopped engine; a stream ending at turn_end
    # or a closed tool keeps the silence shape (that closed case is asserted above).
    (tmp_path / "wakes").mkdir()
    events = [
        {"type": "tool_execution_start", "toolCallId": "call-1", "toolName": "edit", "args": {}},
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "edit", "result": {}},
        {"type": "turn_end"},
        {"type": "turn_start"},
    ]
    (tmp_path / "wakes" / "turn.prompt.out.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n")
    _, msg, _ = mod.evaluate([ev(wake="turn", cut="hard_cap", idle_s=42.1)], tmp_path, NOW)
    assert "1x hard cap waiting on a model turn (idle 42.1s)" in msg
    assert "of silence" not in msg

    (tmp_path / "wakes" / "ended.prompt.out.jsonl").write_text(
        json.dumps(events[0]) + "\n" + json.dumps(events[1]) + "\n" + json.dumps(events[2]) + "\n")
    _, ended, _ = mod.evaluate([ev(wake="ended", cut="hard_cap", idle_s=42.1)], tmp_path, NOW)
    assert "1x hard cap after 42.1s of silence (idle 42.1s)" in ended
    assert "model turn" not in ended


def test_soft_deadline_shape_is_named_from_the_recorded_idle_seconds(tmp_path):
    # 2026-12-19 05:14Z witness: cut at its 1800 s soft deadline with idle 9.8 s (still producing;
    # first output at 10 s), and 04:32Z health: the same cut at idle 19.9 s. Both are under the
    # 30 s busy threshold and read as producing; a long quiet tail reads as silence.
    _, busy, _ = mod.evaluate([ev(cut="soft_deadline", reason="exceeded 1800s", idle_s=9.8)], tmp_path, NOW)
    assert "1x deadline busy at cutoff (idle 9.8s)" in busy
    _, slow, _ = mod.evaluate([ev(cut="soft_deadline", reason="exceeded 1800s", idle_s=19.9)], tmp_path, NOW)
    assert "1x deadline busy at cutoff (idle 19.9s)" in slow
    _, quiet, _ = mod.evaluate([ev(cut="soft_deadline", reason="exceeded 1800s", idle_s=400)], tmp_path, NOW)
    assert "1x deadline after 400s of silence (idle 400s)" in quiet
    _, unmeasured, _ = mod.evaluate([ev(cut="soft_deadline", reason="exceeded 1800s")], tmp_path, NOW)
    assert "1x soft deadline" in unmeasured and "idle" not in unmeasured


def test_a_flagged_tool_loop_stall_is_named_apart_from_a_provider_hang(tmp_path):
    # 2026-12-24 10:53/11:03Z genome + field-review on inkling-2-mini: 20+ identical bash calls
    # flagged the loop and the engine cut 120s later. The ledger reason carries "(tool loop)"
    # (engine_process), but classify() dropped it and the signal read like a provider hang.
    loop = "silent 120s before the 1800s deadline (no live child) (tool loop)"
    hang = "silent 120s before the 1800s deadline (no live child)"
    _, msg, _ = mod.evaluate([ev(wake="loop", cut="stall", reason=loop)], tmp_path, NOW)
    assert "1x silent stall (tool loop)" in msg
    _, plain, _ = mod.evaluate([ev(wake="hang", cut="stall", reason=hang)], tmp_path, NOW)
    assert "1x silent stall" in plain and "(tool loop)" not in plain
    # The base class is unchanged so wake_view/delivery_view keep agreeing with wake-waste.
    assert mod.classify(ev(cut="stall", reason=loop)) == "silent stall"


def test_a_tool_loop_cut_names_its_size_and_flag_point_from_the_stream(tmp_path):
    # 2026-12-26 21:18Z genome on inkling-2-mini: 108 calls, 61 copies of one sed, loop flagged
    # at call 70, cut 120s later. The signal should say that shape without opening the stream.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "loop.prompt.out.jsonl").write_text("".join(
        json.dumps({"type": "tool_execution_start", "toolCallId": f"c{i}", "toolName": "bash",
                    "args": {"command": "sed -n 1,20p tests/test_wake_gate_log.py"}},
                   separators=(",", ":")) + "\n"
        for i in range(10)))
    loop = "silent 120s before the 1800s deadline (no live child) (tool loop)"
    _, msg, _ = mod.evaluate([ev(wake="loop", cut="stall", reason=loop)], tmp_path, NOW)
    assert "1x silent stall (tool loop): 10 calls, 10x one call, flagged at call 8" in msg


def test_pre_deadline_silent_stall_is_named_distinctly(tmp_path):
    # A 2026-11-30 docs wake lost its slot to a silent engine; the generic timeout class hid the cut boundary.
    reason = "engine timed out: silent 600s before the 1800s deadline (no live child)"
    code, msg, _ = mod.evaluate([ev(wake="stall", reason=reason)], tmp_path, NOW)
    assert code == 2 and "silent stall" in msg
    _, hard_msg, _ = mod.evaluate([ev(wake="hard")], tmp_path, NOW)
    assert "silent stall" not in hard_msg

def test_context_overflow_is_named_distinctly(tmp_path):
    # 2026-11-30: inkling-2-mini wakes discarded when the prompt exceeds its context window
    # (commit 2840ac6b) were classified as generic no-yield; name the cause.
    reason = "engine timed out: prompt exceeds the available context (106724 > 96000 estimated tokens)"
    code, msg, _ = mod.evaluate([ev(wake="overflow", reason=reason)], tmp_path, NOW)
    assert code == 2 and "context overflow" in msg
    _, plain_msg, _ = mod.evaluate([ev(wake="plain")], tmp_path, NOW)
    assert "context overflow" not in plain_msg

def test_repeat_cool_off_names_recovery_scope_after_two_losses(tmp_path):
    # 2026-11-30: a docs silent stall cooled only its role; genome reused the candidate 2.5 min later.
    first = ev(wake="stall", at=NOW - 600, reason="silent 600s before the 1800s deadline (no live child)",
               scope="role", cool_off_s=1800, repeats=1)
    second = ev(wake="watchdog", at=NOW - 60, role="genome", reason="exceeded 1800s (no output for 300s)",
                scope="all", cool_off_s=3600, repeats=2)
    code, msg, _ = mod.evaluate([first, second], tmp_path, NOW)
    assert code == 2 and "silent stall" in msg and "no output" in msg
    assert "cooled role pub for 1800s (repeat 1)" in msg and "cooled all roles for 3600s (repeat 2)" in msg


def test_hard_cap_over_a_live_job_names_the_job(tmp_path):
    # genome 2026-12-14 13:12Z: cut at the 2100s cap while its wait tool still
    # reported bg_7 running (an 18-iteration gh run list poll). The bound worked;
    # without the job name a reader cannot tell this from a hung engine.
    (tmp_path / "wakes").mkdir()
    heartbeat = {"type": "tool_execution_update", "toolCallId": "call-1", "toolName": "wait", "args": {},
                 "partialResult": {"details": {"jobs": [{"id": "bg_7", "type": "bash", "status": "running"}]}}}
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text(json.dumps(heartbeat) + "\n")
    code, msg, _ = mod.evaluate([ev(cut="hard_cap")], tmp_path, NOW)
    assert code == 2
    assert "hard cap over a live job (bg_7 still running)" in msg


def test_hard_cap_over_a_backgrounded_yield_is_not_called_live_work(tmp_path):
    # rust-plan 2026-12-21 00:26:51Z: the model backgrounded its own final
    # `bin/mishe wall write && bin/mishe yield` as bg_12, then polled wait until the
    # 2100 s hard cap. The job was still running, but it was the hand-back itself:
    # "over a live job" reads as the bound working over live work, hiding a lost yield.
    (tmp_path / "wakes").mkdir()
    heartbeat = {"type": "tool_execution_update", "toolCallId": "call-1", "toolName": "wait", "args": {},
                 "partialResult": {"details": {"jobs": [{
                     "id": "bg_12", "type": "bash", "status": "running",
                     "label": "(bin/mishe wall write --owner rust-plan --file /var/tmp/rp-wall-final.md"
                              " && bin/mishe yield --result changed < /var/tmp/rp-wal..."}]}}}
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text(json.dumps(heartbeat) + "\n")
    code, msg, _ = mod.evaluate([ev(cut="hard_cap", idle_s=143.6)], tmp_path, NOW)
    assert code == 2
    assert "hard cap over a backgrounded yield (bg_12 still running; the yield never settled)" in msg
    assert "over a live job" not in msg


def test_hard_cap_over_a_non_yield_live_job_still_reads_live_job(tmp_path):
    # Only a job whose command line runs mishe yield is a lost hand-back; a test
    # command with a label stays the bound working over live work.
    (tmp_path / "wakes").mkdir()
    heartbeat = {"type": "tool_execution_update", "toolCallId": "call-1", "toolName": "wait", "args": {},
                 "partialResult": {"details": {"jobs": [{
                     "id": "bg_3", "type": "bash", "status": "running",
                     "label": "cargo test --workspace"}]}}}
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text(json.dumps(heartbeat) + "\n")
    code, msg, _ = mod.evaluate([ev(cut="hard_cap")], tmp_path, NOW)
    assert code == 2
    assert "hard cap over a live job (bg_3 still running)" in msg
    assert "backgrounded yield" not in msg


def test_hard_cap_without_a_running_job_keeps_the_plain_class(tmp_path):
    # The earlier minimax flash cap had no live job: the plain class must stay.
    (tmp_path / "wakes").mkdir()
    heartbeat = {"type": "tool_execution_update", "toolCallId": "call-1", "toolName": "wait", "args": {},
                 "partialResult": {"details": {"jobs": [{"id": "bg_1", "type": "bash", "status": "finished"}]}}}
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text(json.dumps(heartbeat) + "\n")
    code, msg, _ = mod.evaluate([ev(cut="hard_cap")], tmp_path, NOW)
    assert code == 2 and "1x hard cap" in msg and "live job" not in msg


def test_hard_cap_with_no_stream_keeps_the_plain_class(tmp_path):
    code, msg, _ = mod.evaluate([ev(cut="hard_cap")], tmp_path, NOW)
    assert code == 2 and "1x hard cap" in msg and "live job" not in msg


def test_a_job_finished_after_its_last_heartbeat_is_not_named(tmp_path):
    # rust-plan 2026-12-15 21:31Z: bg_5 heartbeated running and then completed 121 s
    # before the cut, while bg_2's last snapshot was still running. The old scan kept
    # every running line and named bg_5, a finished job, as the one holding the cap.
    (tmp_path / "wakes").mkdir()
    def update(jobs):
        return {"type": "tool_execution_update", "toolCallId": "call-1", "toolName": "wait", "args": {},
                "partialResult": {"details": {"jobs": jobs}}}
    events = [
        update([{"id": "bg_5", "type": "bash", "status": "running"},
                {"id": "bg_2", "type": "bash", "status": "running"}]),
        update([{"id": "bg_5", "type": "bash", "status": "running"},
                {"id": "bg_2", "type": "bash", "status": "running"}]),
        update([{"id": "bg_5", "type": "bash", "status": "completed"},
                {"id": "bg_2", "type": "bash", "status": "running"}]),
    ]
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    code, msg, _ = mod.evaluate([ev(cut="hard_cap")], tmp_path, NOW)
    assert code == 2
    assert "hard cap over a live job (bg_2 still running)" in msg
    assert "bg_5" not in msg


def test_a_job_finished_by_its_delivery_notice_is_not_named(tmp_path):
    # rust-plan 2026-12-15 21:31Z, the same cap: bg_2's last wait snapshot was running,
    # but the async-result notice delivering its output had already arrived. The notice
    # names the job as ``jobId`` under details.jobs, not ``id``: read as a snapshot it
    # left bg_2 forever running, and the cap's idle shape (2.2 s) was hidden by a
    # "live job" claim. With no job left running the recorded idle_s names the shape.
    (tmp_path / "wakes").mkdir()
    heartbeat = {"type": "tool_execution_update", "toolCallId": "call-1", "toolName": "wait", "args": {},
                 "partialResult": {"details": {"jobs": [{"id": "bg_2", "type": "bash", "status": "running"}]}}}
    notice = {"type": "message_end", "message": {
        "role": "custom", "customType": "async-result", "content": "<system-notice>\nBackground job bg_2 has completed.",
        "details": {"meta": {"source": {"type": "report", "value": "background job delivery"}},
                    "jobs": [{"jobId": "bg_2", "type": "bash", "durationMs": 219736}]}}}
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text(
        json.dumps(heartbeat) + "\n" + json.dumps(notice) + "\n")
    code, msg, _ = mod.evaluate([ev(cut="hard_cap", idle_s=2.2)], tmp_path, NOW)
    assert code == 2
    assert "bg_2" not in msg
    assert "hard cap busy at cutoff (idle 2.2s)" in msg

@pytest.mark.parametrize("bad", [
    {"type": "message_end", "message": "not-a-dict"},
    {"type": "message_end", "message": {"customType": "async-result", "details": "not-a-dict"}},
    {"type": "tool_execution_update", "partialResult": "not-a-dict"},
    {"type": "tool_execution_end", "result": "not-a-dict"},
    {"type": "tool_execution_update", "partialResult": {"details": "not-a-dict"}},
])
def test_malformed_job_fields_do_not_crash_the_detector(tmp_path, bad):
    # Review of e9eabfc39: a truthy non-dict message/details/partialResult raised
    # AttributeError out of live_job_at_cut (only OSError caught), crashing evaluate.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text(json.dumps(bad) + "\n")
    code, msg, _ = mod.evaluate([ev(cut="hard_cap")], tmp_path, NOW)
    assert code == 2 and "1x hard cap" in msg and "live job" not in msg


def test_first_role_scoped_cool_off_is_named(tmp_path):
    loss = ev(scope="role", role="docs", cool_off_s=1800, repeats=1)
    _, msg, _ = mod.evaluate([loss], tmp_path, NOW)
    assert "recovery: cooled role docs for 1800s (repeat 1) until 18:15Z" in msg
    assert "cooled all" not in msg


def test_cool_off_end_time_comes_from_the_row_timestamp(tmp_path):
    # 2026-12-26 21:11Z docs hard cap: cooled all roles 3600s until 22:11Z. The end time lets a
    # reader tell whether recovery has elapsed without opening engine/routing-state.json.
    loss = ev(at=NOW - 300, scope="all", cool_off_s=3600, repeats=2)
    _, msg, _ = mod.evaluate([loss], tmp_path, NOW)
    assert "recovery: cooled all roles for 3600s (repeat 2) until 18:41Z" in msg

def test_local_startup_cut_names_why_no_cool_off_was_recorded(tmp_path):
    # The router skips cool-off when a first-output cut's own timing shows local startup used
    # half the bound; without a note the row reads like missing cool-off metadata.
    loss = ev(cut="first_output", reason="no first output within 120s", local_startup=True)
    code, msg, _ = mod.evaluate([loss], tmp_path, NOW)
    assert code == 2
    assert "recovery: local startup (no cool-off)" in msg


def test_mixed_role_and_global_cools_are_both_named(tmp_path):
    # 2026-12-15 09:00-09:59Z on subq-savant: system1 and genome hard-capped with role-scoped
    # cools, then network ended without yielding and cooled every role. Naming only the newest
    # recovery read as ``cooled all roles`` for the whole window and hid the role-only cools.
    events = [
        ev(wake="cap1", role="system1", at=NOW - 3600, cut="hard_cap", scope="role", cool_off_s=1800, repeats=1),
        ev(wake="cap2", role="genome", at=NOW - 1800, cut="hard_cap", scope="role", cool_off_s=1800, repeats=1),
        ev(wake="noyield", role="network", at=NOW - 60, outcome="no yield (exit 0)", reason="", scope="all", cool_off_s=1800, repeats=1),
    ]
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "noyield.prompt.out.jsonl").write_bytes(b"x" * (mod.MIN_STREAM_BYTES + 1))
    code, msg, _ = mod.evaluate(events, tmp_path, NOW)
    assert code == 2
    assert "cooled role system1 for 1800s (repeat 1)" in msg
    assert "cooled role genome for 1800s (repeat 1)" in msg
    assert "cooled all roles for 1800s (repeat 1)" in msg


def test_invalid_cool_off_fields_do_not_add_a_recovery_claim(tmp_path):
    loss = {**ev(), "scope": "all", "cool_off_s": "unknown", "repeats": None}
    _, msg, _ = mod.evaluate([loss], tmp_path, NOW)
    assert "recovery:" not in msg



def test_losses_are_rolled_up_per_candidate_and_ranked(tmp_path):
    events = [ev(), ev(wake="w2"), ev(key=DEAD, role="docs", reason="exceeded 1800s (no output for 180s)")]
    code, msg, _ = mod.evaluate(events, tmp_path, NOW)
    assert code == 2 and msg.index(HARD) < msg.index(DEAD)
    assert "no output" in msg


def test_large_stream_without_yield_counts_even_without_timeout(tmp_path):
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "big.prompt.out.jsonl").write_bytes(b"x" * (mod.MIN_STREAM_BYTES + 1))
    code, msg, _ = mod.evaluate([ev(outcome="no yield (exit 0)", reason="", wake="big")], tmp_path, NOW)
    assert code == 2 and "no yield" in msg


def test_small_stream_without_yield_is_ignored(tmp_path):
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "tiny.prompt.out.jsonl").write_text(
        json.dumps({"type": "message_end", "message": {"content": [{"type": "toolCall"}]}}) + "\n"
        + json.dumps({"type": "agent_end"}) + "\n"
    )
    assert mod.evaluate([ev(outcome="no yield (exit 0)", reason="", wake="tiny")], tmp_path, NOW)[0] == 0


@pytest.mark.parametrize(("key", "tool_event"), [
    (HARD, {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"}),
    ("codex:gpt-5.5:-", {"type": "item.completed", "item": {"type": "command_execution"}}),
])
def test_short_stream_with_completed_tool_and_no_yield_is_red(tmp_path, key, tool_event):
    (tmp_path / "wakes").mkdir()
    path = tmp_path / "wakes" / "w1.prompt.out.jsonl"
    path.write_text(json.dumps(tool_event) + "\n")
    code, message, _ = mod.evaluate([ev(key=key, outcome="no yield (exit 0)", reason="")], tmp_path, NOW)
    assert code == 2 and key in message and "no yield" in message


@pytest.mark.parametrize("contents", [
    '{"type":"agent_start"}\n',
    '{"type":\n{"type":"agent_end"}\n',
])
def test_short_omp_stream_with_incomplete_evidence_is_unknown(tmp_path, contents):
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text(contents)
    code, message, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 1)", reason="")], tmp_path, NOW)
    assert code == 3 and "UNKNOWN" in message and "w1" in message


def test_unreadable_ledger_is_unknown(tmp_path):
    assert mod.main(["--home", str(tmp_path)]) == 3


@pytest.mark.parametrize("confirmed", [False, True])
def test_malformed_ledger_cannot_clear_the_window(tmp_path, monkeypatch, capsys, confirmed):
    (tmp_path / "engine").mkdir()
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    at = strftime("%Y-%m-%dT%H:%M:%SZ", gmtime(NOW - 60))
    outcome = dict(ev(outcome="timeout" if confirmed else "yielded"), at=at)
    ledger.write_text(json.dumps(outcome) + '\n{"event":"outcome","outcome":"timeout"')
    monkeypatch.setattr(mod.time, "time", lambda: NOW)

    assert mod.main(["--home", str(tmp_path)]) == (2 if confirmed else 3)
    detail = capsys.readouterr().err
    assert "malformed routing ledger" in detail
    assert ("hard cap" in detail) == confirmed


@pytest.mark.parametrize(("error", "label"), [
    ("No API key for provider: opencode-go", "OpenCode Go API key missing"),
    ("403 An active OpenCode Go subscription is required to use OpenCode Go models.",
     "OpenCode Go subscription required"),
    ("429 Rate limit exceeded. Please try again later. retry-after-ms=11494000", "HTTP 429"),
    # novice 2026-12-14 18:55Z: three 503 retries, then agent_end with stopReason error;
    # the stream is well over the short-stream bound, so only the tail label can name it.
    ("503 Upstream request failed: Endpoint is unavailable. retry-after-ms=5000\n"
     "Upstream request failed: Endpoint is unavailable. (type=server_error)",
     "upstream HTTP 503 (retry-after 5000)"),
])
def test_opencode_loss_names_the_terminal_provider_error(tmp_path, error, label):
    (tmp_path / "wakes").mkdir()
    path = tmp_path / "wakes" / "w1.prompt.out.jsonl"
    event = {"type": "message_end", "message": {
        "role": "assistant", "stopReason": "error", "errorMessage": error,
    }}
    path.write_bytes(b"x" * (3 * 1024 * 1024) + b"\n" + json.dumps(event).encode() + b"\n")
    code, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 1)", reason="")], tmp_path, NOW)
    assert code == 2
    assert f"1x no yield: {label}" in msg


def test_no_yield_on_a_raw_provider_error_is_not_blamed_on_the_model(tmp_path):
    # 2026-12-23 14:39Z: steward and research-methods died when tokenrouter answered the
    # model request with a raw HTTP 404. The stream still ended on ``agent_end``, so the
    # clean-turn label blamed the model that never yielded; the provider error is the cause.
    (tmp_path / "wakes").mkdir()
    err = {"role": "assistant", "content": [], "stopReason": "error", "errorStatus": 404,
           "errorMessage": "404 Not found.\nNot found. (type=bad_response_status_code param=bad_response_status_code)"}
    events = [
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
        {"type": "message_end", "message": err},
        {"type": "agent_end", "messages": [err], "isTerminal": True},
    ]
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_bytes(
        b"x" * (2 * 1024 * 1024) + b"\n" + "\n".join(map(json.dumps, events)).encode() + b"\n")
    code, msg, _ = mod.evaluate(
        [ev(key="omp:tokenrouter/deepseek/deepseek-v4.1-flash-1214-free:-",
            outcome="no yield (exit 3)", reason="", wake="w1")], tmp_path, NOW)
    assert code == 2
    assert "no yield: HTTP 404: 404 Not found." in msg
    assert "model never yielded" not in msg


def test_no_yield_names_a_tool_call_written_as_prose(tmp_path):
    # 2026-12-03 22:46Z: the health wake ended with "read ayant{"path": ...}" as assistant text.
    # The engine saw a completed turn, the wake had already run twelve tools and could not
    # yield; the discard read as a bare "no yield" with no cause at all.
    (tmp_path / "wakes").mkdir()
    path = tmp_path / "wakes" / "w1.prompt.out.jsonl"
    events = [
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
        {"type": "message_end", "message": {"role": "assistant", "content": [
            {"type": "text", "text": 'read ayant{"path": "/tmp/walls/health.md", "i": "Read wall"}'}]}},
        {"type": "agent_end"},
    ]
    path.write_text("\n".join(map(json.dumps, events)) + "\n")
    code, msg, _ = mod.evaluate([ev(key=DEAD, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert code == 2
    assert "tool call written as prose" in msg


def test_structured_tool_call_is_not_read_as_prose(tmp_path):
    (tmp_path / "wakes").mkdir()
    path = tmp_path / "wakes" / "w1.prompt.out.jsonl"
    events = [
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
        {"type": "message_end", "message": {"role": "assistant", "content": [
            {"type": "toolCall", "name": "read", "arguments": {"path": "/tmp/walls/health.md"}}]}},
        {"type": "agent_end"},
    ]
    path.write_text("\n".join(map(json.dumps, events)) + "\n")
    code, msg, _ = mod.evaluate([ev(key=DEAD, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert code == 2
    assert "tool call written as prose" not in msg


def test_codex_no_yield_names_spent_quota(tmp_path):
    (tmp_path / "wakes").mkdir()
    path = tmp_path / "wakes" / "w1.prompt.out.jsonl"
    events = [
        {"type": "item.completed", "item": {"type": "command_execution", "command": "date"}},
        {"type": "error", "message": "You've hit your usage limit. Try again at 2:56 AM."},
        {"type": "turn.failed", "error": {"message": "You've hit your usage limit. Try again at 2:56 AM."}},
    ]
    path.write_text("\n".join(map(json.dumps, events)) + "\n")
    code, msg, _ = mod.evaluate(
        [ev(key="codex:gpt-6.2-sol:codex-a", outcome="no yield (exit 0)", reason="")], tmp_path, NOW)
    assert code == 2 and "1x no yield: codex quota spent" in msg


def test_codex_no_yield_without_quota_error_keeps_plain_class(tmp_path):
    (tmp_path / "wakes").mkdir()
    path = tmp_path / "wakes" / "w1.prompt.out.jsonl"
    events = [
        {"type": "item.completed", "item": {"type": "command_execution", "command": "date"}},
        {"type": "turn.failed", "error": {
            "message": "model is not supported when using codex with a chatgpt account"}},
    ]
    path.write_text("\n".join(map(json.dumps, events)) + "\n")
    code, msg, _ = mod.evaluate(
        [ev(key="codex:gpt-6.2-sol:codex-a", outcome="no yield (exit 0)", reason="")], tmp_path, NOW)
    assert code == 2 and "(1x no yield)" in msg and "quota" not in msg


def test_non_opencode_omp_loss_names_terminal_429(tmp_path):
    (tmp_path / "wakes").mkdir()
    path = tmp_path / "wakes" / "w1.prompt.out.jsonl"
    event = {"type": "message_end", "message": {
        "role": "assistant", "stopReason": "error",
        "errorMessage": '429 {"status":429,"title":"Too Many Requests"}',
    }}
    path.write_text("x" * mod.MIN_STREAM_BYTES + "\n" + json.dumps(event) + "\n")
    code, msg, _ = mod.evaluate([ev(key=DEAD, outcome="no yield (exit 1)", reason="")], tmp_path, NOW)
    assert code == 2 and "1x no yield: HTTP 429" in msg


def test_opencode_loss_ignores_tool_output_and_errors_followed_by_another_turn(tmp_path):
    (tmp_path / "wakes").mkdir()
    path = tmp_path / "wakes" / "w1.prompt.out.jsonl"
    error = {"stopReason": "error", "errorMessage": "429 Rate limit exceeded"}
    events = [
        {"type": "message_end", "message": {"role": "assistant", **error}},
        {"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse"}},
        {"type": "message_end", "message": {"role": "toolResult", **error}},
    ]
    path.write_text("x" * mod.MIN_STREAM_BYTES + "\n" + "\n".join(map(json.dumps, events)) + "\n")
    code, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 1)", reason="")], tmp_path, NOW)
    assert code == 2
    assert "(1x no yield)" in msg


def test_no_yield_with_missing_stream_is_unknown(tmp_path):
    missing = ev(key=GO, outcome="no yield (exit 1)", reason="", wake="missing")
    code, msg, _ = mod.evaluate([missing], tmp_path, NOW)
    assert code == 3 and "UNKNOWN" in msg and "missing" in msg
    code, msg, _ = mod.evaluate([ev(), missing], tmp_path, NOW)
    assert code == 2 and "missing" in msg


def test_large_json_stream_without_yield_counts(tmp_path):
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "w1.prompt.out.json").write_bytes(b"x" * mod.MIN_STREAM_BYTES)
    code, _, _ = mod.evaluate([ev(key="claude:claude-haiku-5-5:-", outcome="no yield (exit 1)", reason="")],
                              tmp_path, NOW)
    assert code == 2


def test_rollup_names_age_of_most_recent_loss(tmp_path):
    _, msg, _ = mod.evaluate([ev(at=NOW - 180), ev(at=NOW - 60, wake="w2")], tmp_path, NOW)
    assert "most recent 1 min ago" in msg


def test_incident_event_is_stable_across_age_and_ledger_order(tmp_path):
    events = [ev(), ev(wake="w2", role="docs")]
    code, _, event = mod.evaluate(events, tmp_path, NOW)
    later_code, later_message, later_event = mod.evaluate(list(reversed(events)), tmp_path, NOW + 120)
    assert code == later_code == 2
    assert event and later_event == event
    assert "most recent" in later_message


def test_new_discard_changes_event_while_red_stays_red(tmp_path):
    first = mod.evaluate([ev()], tmp_path, NOW)
    second = mod.evaluate([ev(), ev(wake="w2", role="docs")], tmp_path, NOW)
    assert first[0] == second[0] == 2
    assert first[2] and second[2] != first[2]


def test_older_discard_expiry_keeps_event_while_red_drops_count(tmp_path):
    events = [ev(at=NOW), ev(wake="w2", role="docs", at=NOW - mod.WINDOW_S)]
    first = mod.evaluate(events, tmp_path, NOW)
    later = mod.evaluate(events, tmp_path, NOW + 0.01)
    assert first[0] == later[0] == 2
    assert "2 incident(s)" in first[1] and "1 incident(s)" in later[1]
    assert first[2] and later[2] == first[2]


def test_new_arrival_after_expiry_changes_event(tmp_path):
    old = ev(at=NOW - mod.WINDOW_S)
    fresh = ev(wake="w2", role="docs", at=NOW)
    before = mod.evaluate([old], tmp_path, NOW)
    arrived = mod.evaluate([old, fresh], tmp_path, NOW)
    after_expiry = mod.evaluate([fresh], tmp_path, NOW + 0.01)
    assert before[0] == arrived[0] == after_expiry[0] == 2
    assert arrived[2] != before[2] and after_expiry[2] == arrived[2]


def test_last_discard_expiry_is_green_without_event(tmp_path):
    events = [ev(at=NOW)]
    assert mod.evaluate(events, tmp_path, NOW)[0] == 2
    code, _, event = mod.evaluate(events, tmp_path, NOW + mod.WINDOW_S + 1)
    assert code == 0 and event is None


def test_green_and_unknown_have_no_incident_event(tmp_path):
    assert mod.evaluate([], tmp_path, NOW)[2] is None
    missing = ev(key=GO, outcome="no yield (exit 1)", reason="", wake="missing")
    assert mod.evaluate([missing], tmp_path, NOW)[2] is None


def test_surrogate_in_incident_identity_does_not_crash_digest(tmp_path):
    code, _, event = mod.evaluate([ev(key="omp:fixture\\ud800")], tmp_path, NOW)
    assert code == 2 and event


def test_withdrawn_model_dead_start_is_named_not_an_anonymous_no_yield(tmp_path):
    # A withdrawn model is not a refusal: omp prints only its "Model ... not found" line and
    # emits no JSON, so no tool or completion marker can appear in the stream. 2026-11-30
    # hungerg-free burned three wakes (field-review 20:14Z, system1 and rust-plan 21:34Z) on
    # 116-byte streams like this one and the check said only "no yield".
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    (wakes / "w1.prompt.out.jsonl").write_text(
        'Model "opencode-go/hungerg-free" not found\n\nRun `omp models find <pattern>` to search.\n',
        encoding="utf-8")
    events = [ev(key=GO, outcome="no yield (exit 1)", reason="", wake="w1", at=NOW - 60)]
    code, msg, _ = mod.evaluate(events, tmp_path, NOW)
    assert code == 3
    assert "dead start" in msg and "hungerg-free not found" in msg
    assert "lacks readable tool" not in msg


def test_codex_login_lapse_start_is_named_as_dead_start_not_unreadable(tmp_path):
    # 2026-01-01 17:55Z: steward, health and field-review codex-a starts each wrote a 147-byte
    # plain-text "Not logged in" line and no JSON; the row read "lacks readable tool or completion
    # evidence" and hid the dead account. The dead-start branch must name the auth failure.
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    (wakes / "w1.prompt.out.jsonl").write_text(
        "Warning: -c/--config for model_reasoning_effort is deprecated.\n"
        "Error: Not logged in. Run `codex login` or set CODEX_API_KEY.\n",
        encoding="utf-8")
    key = "codex:gpt-6-luna:codex-a"
    events = [ev(key=key, role="health", outcome="no yield (exit 1)", reason="", wake="w1", at=NOW - 60)]
    code, msg, _ = mod.evaluate(events, tmp_path, NOW)
    assert code == 3
    assert "dead start, codex not authenticated" in msg and "Not logged in" in msg
    assert "lacks readable tool" not in msg


def test_no_yield_after_a_clean_agent_end_is_named_as_a_turn_completion_gap(tmp_path):
    # 2026-12-11: the steward 01:57Z and docs 00:44Z muse-ember wakes both ended with
    # ``agent_end`` after a normal assistant ``stopReason: stop`` and simply never called yield.
    # That is not an execution fault, and the bare "no yield" class hid the difference.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("\n".join(map(json.dumps, [
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
        {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                          "content": [{"type": "text", "text": "Checkpoint wall written."}]}},
        {"type": "agent_end"},
    ])) + "\n")
    code, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert code == 2
    assert "engine ended its turn cleanly, model never yielded" in msg


def _schema_rejected_stream(tmp_path, rejections, *, after=()):
    """Write a stream with ``rejections`` consecutive validation-failed bash calls."""
    (tmp_path / "wakes").mkdir(exist_ok=True)
    rows = []
    for n in range(rejections):
        rows.append({"type": "message_end", "message": {"role": "assistant", "content": [
            {"type": "toolCall", "id": f"call-{n}", "name": "bash", "arguments": {"i": "yield"}}]}})
        rows.append({"type": "tool_execution_end", "toolCallId": f"call-{n}", "toolName": "bash",
                     "isError": True, "result": {"content": [{"type": "text", "text":
                     "Validation failed for tool \"bash\":\n  - command: command must be a string (was missing)"}]}})
    rows.extend(after)
    rows.append({"type": "agent_end"})
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("\n".join(map(json.dumps, rows)) + "\n")


def test_no_yield_after_repeated_schema_rejections_names_the_stuck_tool(tmp_path):
    # 2026-12-15 22:58Z novice: six bash calls with the heredoc in the wrong field, each
    # answered "command must be a string (was missing)", then the turn ended without a yield.
    _schema_rejected_stream(tmp_path, mod.MIN_REJECTED_RUN)
    code, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert code == 2
    assert f"cleanly after {mod.MIN_REJECTED_RUN} consecutive schema-rejected tool calls" in msg
    assert "model never yielded" not in msg


def test_one_schema_rejection_recovered_from_keeps_the_turn_completion_label(tmp_path):
    _schema_rejected_stream(tmp_path, 1, after=[
        {"type": "tool_execution_end", "toolCallId": "call-ok", "toolName": "bash",
         "result": {"content": [{"type": "text", "text": "done"}]}}])
    _, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert "engine ended its turn cleanly, model never yielded" in msg
    assert "schema-rejected" not in msg


def test_ordinary_tool_failures_are_not_schema_rejections(tmp_path):
    # A tool that ran and failed (traceback, nonzero exit) is work the model can correct
    # from its output, unlike a call the tool layer never accepted.
    (tmp_path / "wakes").mkdir()
    rows = []
    for n in range(mod.MIN_REJECTED_RUN + 2):
        rows.append({"type": "message_end", "message": {"role": "assistant", "content": [
            {"type": "toolCall", "id": f"call-{n}", "name": "bash", "arguments": {"command": "false"}}]}})
        rows.append({"type": "tool_execution_end", "toolCallId": f"call-{n}", "toolName": "bash",
                     "isError": True, "result": {"content": [{"type": "text", "text": "Traceback (most recent call last):\nNameError"}]}})
    rows.append({"type": "agent_end"})
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("\n".join(map(json.dumps, rows)) + "\n")
    _, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert "engine ended its turn cleanly, model never yielded" in msg
    assert "schema-rejected" not in msg


def test_no_yield_on_a_backgrounded_command_is_not_blamed_on_the_model(tmp_path):
    # 2026-12-11 07:16Z genome: the model ran `mishe yield`, the bash tool answered
    # "Backgrounded as job bg_1", the model wrote a closing sentence and the engine exited, so
    # the one-shot run killed the job and no receipt was written. The cause must name that.
    (tmp_path / "wakes").mkdir()
    # omp writes compact JSON, which is the prefix the stream helpers read.
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("\n".join(
        json.dumps(row, separators=(",", ":")) for row in [
            {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
            {"type": "message_end", "message": {"role": "toolResult", "content": [
                {"type": "text", "text": "Backgrounded as job bg_1; its output is injected as a follow-up."}]}},
            {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                              "content": [{"type": "text", "text": "Yielding now."}]}},
            {"type": "agent_end"},
        ]) + "\n")
    code, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert code == 2
    assert "ended on a backgrounded command (job bg_1)" in msg
    assert "model never yielded" not in msg


def test_no_yield_at_a_cut_stream_keeps_the_plain_class(tmp_path):
    # A stream that stops mid-turn is an execution fault, not a completion gap: it must not
    # borrow the clean-end label.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("\n".join(map(json.dumps, [
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
        {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                          "content": [{"type": "text", "text": "Reading the next file."}]}},
    ])) + "\n")
    _, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert "(1x no yield)" in msg
    assert "ended its turn cleanly" not in msg


def test_no_yield_at_a_guard_stop_names_the_containment_guard(tmp_path, monkeypatch):
    # 2026-12-13: the Dec 12 06:28:51 and Dec 13 02:05:20 mass kills were host_containment.stop()
    # writing cgroup.kill into mishe-plants.slice after a timed-out /var/tmp filesystem probe. The
    # wake dies before it can yield, so the cause must name the guard, not the model.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("\n".join(map(json.dumps, [
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Hmm"}},
    ])) + "\n")
    (tmp_path / "wakes" / "w1.work-start.json").write_text(json.dumps({"started_at": NOW - 30}))
    guard = tmp_path / "containment"
    guard.mkdir()
    monkeypatch.setattr(mod, "CONTAINMENT_STATE", guard)
    (guard / "tripped-1.json").write_text(json.dumps(
        {"at": NOW - 20, "reason": "host filesystem probe unavailable"}))
    code, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert code == 2
    assert "plant stopped by the containment guard (host filesystem probe unavailable)" in msg


def test_a_guard_trip_outside_the_wakes_lifetime_is_not_borrowed(tmp_path, monkeypatch):
    # The trip archive is long-lived: only a trip inside the wake's own attempt window may be
    # attributed, otherwise every older discard would inherit the newest trip's reason.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("\n".join(map(json.dumps, [
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
    ])) + "\n")
    (tmp_path / "wakes" / "w1.work-start.json").write_text(json.dumps({"started_at": NOW - 30}))
    guard = tmp_path / "containment"
    guard.mkdir()
    monkeypatch.setattr(mod, "CONTAINMENT_STATE", guard)
    (guard / "tripped-1.json").write_text(json.dumps(
        {"at": NOW - 7200, "reason": "cgroup OOM"}))
    _, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 0)", reason="", wake="w1")], tmp_path, NOW)
    assert "containment guard" not in msg


def test_a_guard_trip_after_the_outcome_row_is_not_borrowed(tmp_path, monkeypatch):
    # 2026-12-26: the docs 05:17Z no-yield outcome (DeepSeek malformed tool call) was re-labelled as
    # a containment guard stop by the 06:23Z sentinel-restart trip, which sat 66 min after the
    # outcome but inside the wake's 4200 s horizon. A wake that already wrote its outcome ended
    # then; a later trip did not stop it.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "w1.prompt.out.jsonl").write_text("\n".join(map(json.dumps, [
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash"},
    ])) + "\n")
    (tmp_path / "wakes" / "w1.work-start.json").write_text(json.dumps({"started_at": NOW - 3600}))
    guard = tmp_path / "containment"
    guard.mkdir()
    monkeypatch.setattr(mod, "CONTAINMENT_STATE", guard)
    (guard / "tripped-1.json").write_text(json.dumps(
        {"at": NOW - 3000, "reason": "sentinel started/restarted: explicit rearm required"}))
    code, msg, _ = mod.evaluate([ev(key=GO, outcome="no yield (exit 1)", reason="",
                                    wake="w1", at=NOW - 3400)], tmp_path, NOW)
    assert code == 2
    assert "(1x no yield)" in msg
    assert "containment guard" not in msg


def test_a_candidate_lost_across_roles_names_its_24h_recurrence(tmp_path):
    # 2026-12-13: the muse-ember free candidate lost 8 first-output wakes across 7 roles in a
    # day, each cooled role-only with "repeat 1": the 2 h window showed one incident at a time.
    reason = "engine timed out: no first output within 120s"
    events = [ev(key=GO, role=role, reason=reason, at=NOW - 1800 * (i + 1), wake=f"w{i}")
              for i, role in enumerate(["senses", "steward", "pub", "genome"])]
    _, msg, _ = mod.evaluate(events, tmp_path, NOW)
    assert "4 loss(es) of 4 outcome(s) in 24 h across 4 role(s); classes: 4x no first output" in msg


def test_recurrence_outcome_total_names_the_basis_beside_the_losses(tmp_path):
    # 2026-12-14: muse-ember read "11 losses" with no basis beside it while 600 wakes that day
    # yielded on it. The total counts every outcome on the key in the window, so the reading
    # shows a 2% start-stall rate rather than a dead route.
    losses = [ev(key=GO, at=NOW - 1800 * (i + 1), wake=f"w{i}",
                 reason="engine timed out: no first output within 120s") for i in range(2)]
    wins = [ev(key=GO, outcome="yielded", reason="", at=NOW - 1800 * (i + 20), wake=f"y{i}")
            for i in range(6)]
    note = mod.recurrence_note(wins + losses, GO, NOW, tmp_path)
    assert note.startswith("; 2 loss(es) of 8 outcome(s) in 24 h across 1 role(s)")
    # The 2 h RED itself is unchanged: only the recurrence context grows.
    code, msg, _ = mod.evaluate(wins + losses, tmp_path, NOW)
    assert code == 2 and "2 loss(es) of 8 outcome(s)" in msg


def test_one_loss_names_no_recurrence_and_an_old_loss_is_outside_24h(tmp_path):
    _, msg, _ = mod.evaluate([ev(key=GO)], tmp_path, NOW)
    assert "loss(es)" not in msg
    old = ev(key=GO, at=NOW - mod.RECURRENCE_S - 60, wake="old")
    _, msg, _ = mod.evaluate([old, ev(key=GO)], tmp_path, NOW)
    assert "loss(es)" not in msg

def test_short_no_yield_without_work_is_not_a_recurrence_loss(tmp_path):
    # Review of f9f4cb187: one timeout plus one short no-yield stream with no
    # completed tool reads as 1 incident in the 2 h window (evaluate excludes
    # the second); the 24 h recurrence beside it must not report 2 losses.
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "tiny.prompt.out.jsonl").write_text(
        json.dumps({"type": "message_end", "message": {"content": [{"type": "text", "text": "hi"}]}}) + "\n"
        + json.dumps({"type": "agent_end"}) + "\n"
    )
    events = [
        ev(key=GO, wake="w0", at=NOW - 3600),
        ev(key=GO, outcome="no yield (exit 0)", reason="", wake="tiny", at=NOW - 60),
    ]
    code, msg, _ = mod.evaluate(events, tmp_path, NOW)
    assert code == 2 and "1 incident(s)" in msg
    assert "loss(es) in 24 h" not in msg
    # A short no-yield stream WITH a completed tool is a loss in both windows.
    (tmp_path / "wakes" / "worked.prompt.out.jsonl").write_text(
        json.dumps({"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash"}) + "\n"
    )
    events[1] = ev(key=GO, outcome="no yield (exit 0)", reason="", wake="worked", at=NOW - 60)
    code, msg, _ = mod.evaluate(events, tmp_path, NOW)
    assert code == 2 and "2 incident(s)" in msg
    assert "2 loss(es) of 2 outcome(s) in 24 h across 1 role(s); classes: 1x hard cap, 1x no yield" in msg


def test_fleet_day_line_counts_timeouts_across_candidates_and_keeps_exit(tmp_path):
    # Two candidates with one loss each: the per-candidate note stays silent, but the fleet
    # line in 24 h counts both, and the exit code stays the 2 h incident reading.
    rows = [ev(key=HARD, wake="a"), ev(key=DEAD, wake="b", outcome="timeout", reason="exceeded 1800s",
                                       cut="soft_deadline", at=NOW - 3 * 3600),
            ev(key=GO, wake="c", outcome="no yield (exit 1), quota spent after acting", reason="", at=NOW - 5 * 3600)]
    code, msg, _ = mod.evaluate(rows, tmp_path, NOW)
    assert code == 2
    assert "fleet 24 h: 3 timeout/no-yield row(s) across all candidates" in msg
    assert mod.fleet_day_note([], NOW) == ""


def test_fleet_day_line_splits_timeouts_by_hand_back(tmp_path):
    # 2026-12-23: five hard caps in 24 h, none with a receipt, though the repo gained their
    # commits. The fleet line states whether each timeout handed its work back, reading the
    # receipt for rows evaluate never annotated (outside the 2 h incident window).
    (tmp_path / "wakes").mkdir()
    (tmp_path / "wakes" / "settled.yield.json").write_text(
        json.dumps({"result": "changed", "settled_at": NOW - 3 * 3600}))
    rows = [ev(wake="settled", cut="hard_cap", at=NOW - 3 * 3600 - 60),
            ev(wake="lost-1", cut="hard_cap", at=NOW - 4 * 3600),
            ev(wake="lost-2", cut="stall", at=NOW - 5 * 3600)]
    note = mod.fleet_day_note(rows, NOW, tmp_path)
    assert "3 timeout/no-yield row(s)" in note
    assert "hand-back: 1 receipted, 2 not" in note
    # No home: only the annotations evaluate made are available, and a 2 h row is annotated.
    annotated = ev(wake="settled", cut="hard_cap", yield_receipt=True)
    assert "hand-back: 1 receipted, 0 not" in mod.fleet_day_note([annotated], NOW)


def test_fleet_day_line_splits_known_terminal_no_yields_from_other(tmp_path):
    # 2026-12-24: the fleet line read "6x no-yield" while every one was a terminal stop
    # (two tokenrouter 404s, two codex quota spends, two withdrawn-model dead starts).
    # The split must name them apart from an unexplained lost hand-back.
    (tmp_path / "wakes").mkdir()
    err = {"role": "assistant", "content": [], "stopReason": "error", "errorStatus": 404,
           "errorMessage": "404 Not found. (type=bad_response_status_code)"}
    (tmp_path / "wakes" / "e404.prompt.out.jsonl").write_text("\n".join(map(json.dumps, [
        {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash"},
        {"type": "message_end", "message": err},
        {"type": "agent_end", "messages": [err]},
    ])) + "\n")
    (tmp_path / "wakes" / "nomodel.prompt.out.jsonl").write_text(
        'Model "opencode-go/subq-savant-1.4-free" not found\n')
    (tmp_path / "wakes" / "quiet.prompt.out.jsonl").write_text("\n".join(map(json.dumps, [
        {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash"},
        {"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "stop"}},
        {"type": "agent_end", "messages": []},
    ])) + "\n")
    rows = [
        ev(wake="quota", key="codex:gpt-6-luna:codex-a", at=NOW - 5 * 3600,
           outcome="no yield (exit 1), quota spent after acting", reason=""),
        ev(wake="e404", key="omp:tokenrouter/deepseek/deepseek-v4.1-flash-1214-free:-",
           at=NOW - 5 * 3600 + 1, outcome="no yield (exit 1)", reason=""),
        ev(wake="nomodel", key="omp:opencode-go/subq-savant-1.4-free:-",
           at=NOW - 5 * 3600 + 2, outcome="no yield (exit 1)", reason=""),
        ev(wake="quiet", key="omp:nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b:-",
           at=NOW - 5 * 3600 + 3, outcome="no yield (exit 1)", reason=""),
    ]
    note = mod.fleet_day_note(rows, NOW, tmp_path)
    assert "4x no-yield" in note
    assert "no-yield: 3 known terminal, 1 other" in note


def test_fleet_day_line_counts_a_retried_and_settled_timeout_apart():
    # 2026-12-23: wake-novice-1798019049766408611 timed out at 09:46:13Z and its retry on
    # another candidate yielded at 09:48:27Z. The receipt is the retry's (128 s later), so
    # has_yield_receipt refuses it for the timeout row, yet nothing was lost. A later
    # yielded row under the same wake key is that evidence; the lost rows stay counted.
    rows = [ev(wake="retried", at=NOW - 900),
            ev(wake="retried", outcome="yielded", cut=None, at=NOW - 800),
            ev(wake="lost", at=NOW - 4 * 3600)]
    note = mod.fleet_day_note(rows, NOW)
    assert "hand-back: 0 receipted, 1 not, 1 retried and settled" in note
    # A yielded row BEFORE the timeout (an earlier attempt's) does not settle this one.
    earlier = [ev(wake="same", outcome="yielded", cut=None, at=NOW - 1000), ev(wake="same", at=NOW - 900)]
    assert "retried and settled" not in mod.fleet_day_note(earlier, NOW)


def test_fleet_day_line_counts_a_reconciled_timeout_apart_from_unreceipted(tmp_path, monkeypatch):
    # 2026-12-31 genome hard cap at 09:23Z (wake-genome-1798706879153008082): no yield
    # receipt was written, but the next genome wake carried RECONCILE FIRST for that key
    # and the journal records "wake genome: reconciled (reconciled by ...)" at 09:41Z.
    # The fleet line must name it apart from a timeout no later wake reconciled.
    wake, reconciler = "wake-genome-1798706879153008082", "wake-genome-1798709053582137306"
    root = tmp_path / "wakes"
    root.mkdir()
    (root / f"{reconciler}.prompt.md").write_text(
        f"## RECONCILE FIRST\n\nAn earlier wake ({wake}, attempt 3398) ended unknown.\n")
    lines = [f"{int(NOW - 3400)} host python[1]: wake genome: reconciled (reconciled by {reconciler})"]
    monkeypatch.setattr(mod, "run_journal", lambda args: _Journal(lines))
    rows = [ev(wake=wake, role="genome", cut="hard_cap", at=NOW - 3600),
            ev(wake="lost", role="pub", cut="hard_cap", at=NOW - 4 * 3600)]
    note = mod.fleet_day_note(rows, NOW, tmp_path)
    assert "hand-back: 0 receipted, 1 not, 1 reconciled by a later wake" in note
    # Without home there is no journal/prompt evidence; the cut stays counted as not receipted.
    assert "reconciled by a later wake" not in mod.fleet_day_note(rows, NOW)


def sel(wake="wake-pub-1000", role="pub", at=NOW - 3000, ceiling_s=None):
    row = {"event": "select", "outcome": "", "reason": "", "cut": None, "role": role,
           "key": HARD, "wake": wake, "at": at, "scope": None, "cool_off_s": None,
           "repeats": None, "first_output_s": None, "idle_s": None, "local_startup": False}
    if ceiling_s is not None:
        row["ceiling_s"] = ceiling_s
    return row


def work_start(tmp_path, wake="wake-pub-1000", role="pub", at=NOW - 3000, with_yield=False):
    wakes = tmp_path / "wakes"
    wakes.mkdir(exist_ok=True)
    (wakes / f"{wake}.work-start.json").write_text(
        json.dumps({"role": role, "started_at": at, "wake_key": wake}))
    if with_yield:
        (wakes / f"{wake}.yield.json").write_text('{"result":"changed"}')
    return wakes


def test_select_only_start_is_red_and_names_wake_and_role(tmp_path):
    # A guard/cgroup kill writes no outcome row: the wake survives only as work-start plus select.
    wake = "wake-pub-1000"
    work_start(tmp_path, wake=wake)
    code, msg, event = mod.evaluate([sel(wake=wake)], tmp_path, NOW)
    assert code == 2 and event is not None
    assert "1 select-only start(s)" in msg
    assert wake in msg and "pub" in msg
    assert "no outcome row" in msg

def test_select_only_ages_from_the_select_not_a_stale_started_at(tmp_path):
    # 2026-12-22 15:40Z: work_receipts.begin stamps the CLI-start clock, read before the start
    # queued for a dispatch slot, so started_at was 28 min before the select; aging by it
    # named a live 15-min wake killed (DM #317004). The select time is the run's start.
    wake = "wake-genome-1000"
    work_start(tmp_path, wake=wake, role="genome", at=NOW - 2640)
    code, msg, _ = mod.evaluate([sel(wake=wake, role="genome", at=NOW - 900)], tmp_path, NOW)
    assert code == 0 and "GREEN" in msg
    # Without a usable select time the record's own clock is the fallback.
    code, msg, _ = mod.evaluate([{"event": "select", "wake": wake, "role": "genome", "at": None}],
                               tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg


def test_select_only_guard_trip_is_attributed(tmp_path, monkeypatch):
    wake = "wake-pub-2000"
    work_start(tmp_path, wake=wake, at=NOW - 3600)
    state = tmp_path / "containment"
    state.mkdir()
    (state / "tripped-1.json").write_text(json.dumps(
        {"at": NOW - 3500, "reason": "host filesystem probe unavailable"}))
    monkeypatch.setattr(mod, "CONTAINMENT_STATE", state)
    code, msg, _ = mod.evaluate([sel(wake=wake, at=NOW - 3600)], tmp_path, NOW)
    assert code == 2
    assert "stopped by the containment guard (host filesystem probe unavailable)" in msg


class _Journal:
    def __init__(self, lines, returncode=0):
        self.stdout = "\n".join(lines)
        self.returncode = returncode


def test_select_only_unit_timeout_is_named_not_a_guard_less_kill(tmp_path, monkeypatch):
    # 2026-12-23 pub: started 16:03, selected 17:19, systemd terminated the unit at
    # TimeoutStartSec (95 min) with no outcome row; the guard archive it never had read as
    # a mystery. The unit's own journal line is the cause.
    wake = "wake-pub-1798046361851160272"
    work_start(tmp_path, wake=wake, at=NOW - 3000)
    calls = []

    def journal(args):
        calls.append(args)
        return _Journal([f"{int(NOW - 2900)} host systemd[1]: mishe-wake@pub.service: start operation timed out. Terminating."])

    monkeypatch.setattr(mod, "run_journal", journal)
    code, msg, _ = mod.evaluate([sel(wake=wake)], tmp_path, NOW)
    assert code == 2
    assert "unit mishe-wake@pub.service hit TimeoutStartSec" in msg
    assert "guard archive absent" not in msg
    assert calls and calls[0][:2] == ["-u", "mishe-wake@pub.service"]


def test_select_only_start_reconciled_by_the_next_wake_is_not_counted(tmp_path, monkeypatch):
    # 2026-12-23 pub: the 17:19Z select-only start was killed by TimeoutStartSec at 17:38Z,
    # but the next pub wake reconciled it at 18:05Z ("wake pub: reconciled (reconciled by ...)").
    # The ledger never gets an outcome row for the lost key, so the detector held the already
    # reconciled start RED for the full 24 h retention and woke steward on it.
    wake = "wake-pub-1798046361851160272"
    reconciler = "wake-pub-1798048328681006088"
    wakes = work_start(tmp_path, wake=wake, at=NOW - 3000)
    (wakes / f"{reconciler}.prompt.md").write_text(
        f"## RECONCILE FIRST\n\nAn earlier wake ({wake}, attempt 1807) ended started "
        "with no yield: no detail.\n")
    lines = [
        f"{int(NOW - 2900)} host systemd[1]: mishe-wake@pub.service: start operation timed out. Terminating.",
        f"{int(NOW - 2400)} host python[1]: wake pub: reconciled (reconciled by {reconciler})",
    ]
    monkeypatch.setattr(mod, "run_journal", lambda args: _Journal(lines))
    code, msg, _ = mod.evaluate([sel(wake=wake)], tmp_path, NOW)
    assert code == 0 and "GREEN" in msg


def test_select_only_guard_stopped_start_reconciled_by_next_wake_is_not_counted(tmp_path, monkeypatch):
    # 2026-12-25 06:34Z pub: containment guard stopped the wake, then the 06:50Z pub wake
    # reconciled it ("wake pub: reconciled (reconciled by ...)") and its prompt named the
    # lost key. The guard cause was already identified, but the stopped short-circuit skipped
    # reconciliation and kept the recovered start RED for its 24 h retention.
    wake = "wake-pub-1798179462287830814"
    reconciler = "wake-pub-1798180622061378240"
    wakes = work_start(tmp_path, wake=wake, at=NOW - 3600)
    state = tmp_path / "containment"
    state.mkdir()
    (state / "tripped-1.json").write_text(json.dumps(
        {"at": NOW - 3500, "reason": "sentinel started/restarted: explicit rearm required"}))
    monkeypatch.setattr(mod, "CONTAINMENT_STATE", state)
    (wakes / f"{reconciler}.prompt.md").write_text(
        f"## RECONCILE FIRST\n\nAn earlier wake ({wake}, attempt 1860) ended started "
        "with no yield: no detail.\n")
    lines = [f"{int(NOW - 3300)} host python[1]: wake pub: reconciled (reconciled by {reconciler})"]
    monkeypatch.setattr(mod, "run_journal", lambda args: _Journal(lines))
    code, msg, _ = mod.evaluate([sel(wake=wake, at=NOW - 3600)], tmp_path, NOW)
    assert code == 0 and "GREEN" in msg


def test_select_only_killed_reconcile_attempt_whose_open_record_was_reconciled(tmp_path, monkeypatch):
    # 2026-12-26 02:24Z senses/rust-plan/genome: their 01:55Z-killed wakes left STARTED
    # dispatch records, so the 02:24Z wake was a reconciliation attempt (its own key never
    # entered dispatch, _reconcile kept the earlier key). The guard killed that attempt at
    # 02:29Z; the 02:57-03:09Z wake then reconciled the earlier key. A later prompt names the
    # earlier key, never the attempt's key, so the attempt stayed select-only RED.
    earlier = "wake-senses-1798248941631865580"
    attempt = "wake-senses-1798251852877394444"
    reconciler = "wake-senses-1798253847907216329"
    wakes = work_start(tmp_path, wake=attempt, role="senses", at=NOW - 3600)
    state = tmp_path / "containment"
    state.mkdir()
    (state / "tripped-1.json").write_text(json.dumps(
        {"at": NOW - 3500, "reason": "host filesystem probe unavailable"}))
    monkeypatch.setattr(mod, "CONTAINMENT_STATE", state)
    (wakes / f"{attempt}.prompt.md").write_text(
        f"## RECONCILE FIRST\n\nAn earlier wake ({earlier}, attempt 2925) ended started "
        "with no yield: no detail.\n")
    (wakes / f"{reconciler}.prompt.md").write_text(
        f"## RECONCILE FIRST\n\nAn earlier wake ({earlier}, attempt 2925) ended started "
        "with no yield: no detail.\n")
    lines = [f"{int(NOW - 3300)} host python[1]: wake senses: reconciled (reconciled by {reconciler})"]
    monkeypatch.setattr(mod, "run_journal", lambda args: _Journal(lines))
    code, msg, _ = mod.evaluate([sel(wake=attempt, at=NOW - 3600)], tmp_path, NOW)
    assert code == 0 and "GREEN" in msg


def test_select_only_killed_plain_wake_is_not_cleared_by_another_keys_reconcile(tmp_path, monkeypatch):
    # Without RECONCILE FIRST in the lost start's own prompt, a later reconcile naming some
    # other earlier key must not clear it.
    earlier = "wake-senses-1798248941631865580"
    wake = "wake-senses-1798251852877394444"
    reconciler = "wake-senses-1798253847907216329"
    wakes = work_start(tmp_path, wake=wake, role="senses", at=NOW - 3600)
    (wakes / f"{reconciler}.prompt.md").write_text(
        f"## RECONCILE FIRST\n\nAn earlier wake ({earlier}, attempt 2925) ended started "
        "with no yield: no detail.\n")
    lines = [f"{int(NOW - 3300)} host python[1]: wake senses: reconciled (reconciled by {reconciler})"]
    monkeypatch.setattr(mod, "run_journal", lambda args: _Journal(lines))
    code, msg, _ = mod.evaluate([sel(wake=wake, at=NOW - 3600)], tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg and wake in msg


def test_select_only_reconcile_line_must_name_this_start_in_the_prompt(tmp_path, monkeypatch):
    # A journal reconcile line for the role is not enough: the reconciling wake's prompt must
    # name THIS lost key, or another lost start's reconciliation would clear it.
    wake = "wake-pub-1798046361851160272"
    reconciler = "wake-pub-1798048328681006088"
    wakes = work_start(tmp_path, wake=wake, at=NOW - 3000)
    (wakes / f"{reconciler}.prompt.md").write_text(
        "## RECONCILE FIRST\n\nAn earlier wake (wake-pub-someone-else, attempt 1) ended "
        "unknown with no yield: detail.\n")
    lines = [
        f"{int(NOW - 2900)} host systemd[1]: mishe-wake@pub.service: start operation timed out. Terminating.",
        f"{int(NOW - 2400)} host python[1]: wake pub: reconciled (reconciled by {reconciler})",
    ]
    monkeypatch.setattr(mod, "run_journal", lambda args: _Journal(lines))
    code, msg, _ = mod.evaluate([sel(wake=wake)], tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg and wake in msg
    # A missing prompt file is unreadable evidence, not proof of reconciliation.
    (wakes / f"{reconciler}.prompt.md").unlink()
    code, msg, _ = mod.evaluate([sel(wake=wake)], tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg


def test_select_only_reconcile_line_outside_this_start_is_not_borrowed(tmp_path, monkeypatch):
    # A reconcile line older than the select cannot be this start's reconciliation.
    wake = "wake-pub-1000"
    reconciler = "wake-pub-earlier"
    wakes = work_start(tmp_path, wake=wake, at=NOW - 3000)
    (wakes / f"{reconciler}.prompt.md").write_text(
        f"## RECONCILE FIRST\n\nAn earlier wake ({wake}, attempt 1) ended started with no yield: no detail.\n")
    lines = [
        f"{int(NOW - 5000)} host python[1]: wake pub: reconciled (reconciled by {reconciler})",
    ]
    monkeypatch.setattr(mod, "run_journal", lambda args: _Journal(lines))
    code, msg, _ = mod.evaluate([sel(wake=wake)], tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg


def test_select_only_timeout_outside_the_attempt_window_is_not_borrowed(tmp_path, monkeypatch):
    # A later unit's timeout must not be attributed to this start: only lines inside
    # [select - slack, select + WAKE_START_TIMEOUT + slack] count.
    wake = "wake-genome-1000"
    work_start(tmp_path, wake=wake, role="genome", at=NOW - 5000)
    monkeypatch.setattr(mod, "run_journal",
                        lambda args: _Journal([f"{int(NOW + 2000)} mishe-wake@genome.service: start operation timed out"]))
    code, msg, _ = mod.evaluate([sel(wake=wake, role="genome", at=NOW - 5000)], tmp_path, NOW)
    assert code == 2 and "no outcome row" in msg
    assert "TimeoutStartSec" not in msg


def test_select_only_unreadable_journal_keeps_the_plain_cause(tmp_path, monkeypatch):
    # journalctl failing is unreadable evidence, not a kill: the start keeps its
    # unclassified cause rather than being attributed on a guess.
    wake = "wake-pub-1000"
    work_start(tmp_path, wake=wake)

    def journal(args):
        raise OSError("journal unavailable")

    monkeypatch.setattr(mod, "run_journal", journal)
    code, msg, _ = mod.evaluate([sel(wake=wake)], tmp_path, NOW)
    assert code == 2 and "no outcome row" in msg


def test_select_only_ignores_running_old_yielded_and_ended_wakes(tmp_path):
    work_start(tmp_path, wake="wake-recent-1", at=NOW - 1000)      # still inside 40 min
    work_start(tmp_path, wake="wake-old-2", at=NOW - mod.SELECT_ONLY_MAX_S - 60)
    work_start(tmp_path, wake="wake-yielded-3", at=NOW - 3000, with_yield=True)
    work_start(tmp_path, wake="wake-ended-4", at=NOW - 3000)
    rows = [
        sel(wake="wake-recent-1", at=NOW - 1000),
        sel(wake="wake-old-2", at=NOW - mod.SELECT_ONLY_MAX_S - 60),
        sel(wake="wake-yielded-3", at=NOW - 3000),
        sel(wake="wake-ended-4", at=NOW - 3000),
        ev(wake="wake-ended-4", outcome="yielded", reason="", at=NOW - 2900),
    ]
    code, msg, _ = mod.evaluate(rows, tmp_path, NOW)
    assert code == 0 and "GREEN" in msg


def test_select_only_retains_a_receiptless_start_past_the_two_hour_window(tmp_path):
    # 2026-12-23 03:17Z: guard killed four wakes; at 05:22Z the newest start aged past the
    # 2 h window and wake-waste read GREEN with the kills still unreconciled. Retention is 24 h.
    wake = "wake-genome-1797994668697823245"
    at = NOW - 3 * 3600
    work_start(tmp_path, wake=wake, role="genome", at=at)
    code, msg, event = mod.evaluate([sel(wake=wake, role="genome", at=at)], tmp_path, NOW)
    assert code == 2 and event is not None
    assert "1 select-only start(s)" in msg and wake in msg
    # Beyond the 24 h retention it ages out: the historical backlog is not a permanent RED.
    old = NOW - mod.SELECT_ONLY_MAX_S - 60
    work_start(tmp_path, wake="wake-ancient-1", role="pub", at=old)
    code, msg, _ = mod.evaluate([sel(wake="wake-ancient-1", role="pub", at=old)], tmp_path, NOW)
    assert code == 0 and "GREEN" in msg


def test_select_only_old_start_not_hidden_by_a_running_role_or_stale_started_record(tmp_path):
    # 2026-12-23: pub's 17:19Z select-only start (TimeoutStartSec kill at 17:38Z) vanished from
    # the count (5 -> 4) while the next pub wake ran and returned (4 -> 5) when it completed,
    # because wake_still_running skipped any start of a role that currently runs. A wake cannot
    # still be running past its select ceiling plus settle slack, and a started record for
    # another wake key is a later wake, not this one.
    wake = "wake-genome-old"
    at = NOW - 3 * 3600
    work_start(tmp_path, wake=wake, role="genome", at=at)
    dispatch = tmp_path / "dispatch"
    dispatch.mkdir()
    (dispatch / "genome.json").write_text(json.dumps(
        {"role": "genome", "state": "started", "key": "wake-genome-later"}))
    code, msg, _ = mod.evaluate([sel(wake=wake, role="genome", at=at, ceiling_s=2100)], tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg and wake in msg
    # Even a still-started record naming this wake cannot hide it past its ceiling.
    (dispatch / "genome.json").write_text(json.dumps(
        {"role": "genome", "state": "started", "key": wake}))
    code, msg, _ = mod.evaluate([sel(wake=wake, role="genome", at=at, ceiling_s=2100)], tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg and wake in msg


def test_select_only_another_wakes_started_record_does_not_hide_this_start(tmp_path):
    wake = "wake-pub-killed"
    at = NOW - 3000
    work_start(tmp_path, wake=wake, role="pub", at=at)
    dispatch = tmp_path / "dispatch"
    dispatch.mkdir()
    (dispatch / "pub.json").write_text(json.dumps(
        {"role": "pub", "state": "started", "key": "wake-pub-other"}))
    code, msg, _ = mod.evaluate([sel(wake=wake, role="pub", at=at, ceiling_s=2100)], tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg and wake in msg


def test_select_only_skips_a_wake_that_recorded_its_work(tmp_path):
    # 2026-12-20: eleven waiting wakes (nvidia 429 -> "waiting (no routed model available)") wrote
    # .work.json and no yield receipt; they exited, not a guard/cgroup kill, so they are not select-only.
    wake = "wake-system1-1000"
    wakes = work_start(tmp_path, wake=wake)
    (wakes / f"{wake}.work.json").write_text('{"classification": "bookkeeping"}')
    code, msg, _ = mod.evaluate([sel(wake=wake)], tmp_path, NOW)
    assert code == 0 and "GREEN" in msg


def test_select_only_is_counted_with_outcome_incidents(tmp_path):
    wake = "wake-pub-3000"
    work_start(tmp_path, wake=wake)
    rows = [ev(wake="wout"), sel(wake=wake)]
    code, msg, _ = mod.evaluate(rows, tmp_path, NOW)
    assert code == 2
    assert "2 timeout/discard incident(s)" in msg
    assert "hard cap" in msg and "1 select-only start(s)" in msg



def test_select_only_skips_a_start_whose_role_is_still_running(tmp_path):
    # 2026-12-22 15:40Z: a 53-min genome wake (a 4200 s hard cap plus queue) has no outcome row
    # yet; it was named killed with "guard archive absent". The role's run lock is the evidence.
    wake = "wake-genome-1000"
    work_start(tmp_path, wake=wake, role="genome")
    dispatch = tmp_path / "dispatch"
    dispatch.mkdir()
    (dispatch / "genome.json").write_text(json.dumps({"role": "genome", "state": "started"}))
    code, msg, _ = mod.evaluate([sel(wake=wake, role="genome")], tmp_path, NOW)
    assert code == 0 and "GREEN" in msg
    # A held role run lock alone (record already settled) is the same evidence.
    (dispatch / "genome.json").write_text(json.dumps({"role": "genome", "state": "completed"}))
    with (dispatch / ".dispatch.run-genome").open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            code, msg, _ = mod.evaluate([sel(wake=wake, role="genome")], tmp_path, NOW)
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    assert code == 0 and "GREEN" in msg
    # Once the role is neither open nor locked, the same start is the kill it looks like.
    code, msg, _ = mod.evaluate([sel(wake=wake, role="genome")], tmp_path, NOW)
    assert code == 2 and "1 select-only start(s)" in msg


def test_unreadable_run_lock_counts_as_may_be_running(tmp_path):
    # A lock path that cannot be opened (here it is a directory, raising EISDIR) is
    # unreadable evidence, not proof the role is idle: fail toward may-be-running
    # instead of naming the start killed.
    wake = "wake-genome-2000"
    work_start(tmp_path, wake=wake, role="genome")
    dispatch = tmp_path / "dispatch"
    dispatch.mkdir()
    (dispatch / ".dispatch.run-genome").mkdir()
    assert mod.wake_still_running(tmp_path, "genome") is True
    code, msg, _ = mod.evaluate([sel(wake=wake, role="genome")], tmp_path, NOW)
    assert code == 0 and "GREEN" in msg

def test_ledger_tail_reaches_back_past_the_select_only_bound(tmp_path):
    # Review of 0a7d0db0: a fixed 4000-line tail could cut a receiptless select older than the
    # 24 h retention out of view and read GREEN. The reader must grow until it covers the bound.
    ledger = tmp_path / "routing-ledger.jsonl"
    old_at = NOW - mod.SELECT_ONLY_MAX_S + 600
    rows = [json.dumps({"at": strftime("%Y-%m-%dT%H:%M:%SZ", gmtime(old_at)), "event": "select",
                        "wake": "wake-old-1", "role": "genome", "key": "k"})]
    filler = json.dumps({"at": strftime("%Y-%m-%dT%H:%M:%SZ", gmtime(NOW - 60)), "event": "note",
                         "wake": "", "role": "x", "key": "y"})
    rows += [filler] * 9000
    ledger.write_text("\n".join(rows) + "\n")
    lines = mod.ledger_tail(ledger, NOW)
    events = [mod.decode(line) for line in lines]
    assert any(ev and ev["event"] == "select" and ev["wake"] == "wake-old-1" for ev in events)
    assert len(lines) > mod.LEDGER_TAIL_LINES


def test_terminated_unit_stop_outcome_is_a_loss_and_classed(tmp_path):
    row = ev(outcome="terminated", reason="SIGTERM 15 before outcome (unit stopped)")
    assert mod._is_loss(row, tmp_path) == (True, None, 0)
    assert mod.classify(row) == "unit stopped (SIGTERM)"
    code, msg, _ = mod.evaluate([row], tmp_path, NOW)
    assert code == 2 and "unit stopped (SIGTERM)" in msg

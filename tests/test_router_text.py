import json
import threading

import pytest

from mishe_tauftauf import router_text
from mishe_tauftauf.router_text import load_json, stream_events, unresolved_model_error


def test_stream_events_yields_decoded_objects_in_order(tmp_path):
    stream = tmp_path / "wake.out.jsonl"
    stream.write_text('\n'.join([
        json.dumps({"type": "agent_start"}),
        json.dumps({"type": "message_end", "message": {"role": "assistant"}}),
    ]) + '\n')
    assert [event["type"] for event in stream_events(stream)] == ["agent_start", "message_end"]


def test_stream_events_skips_undecodable_and_non_object_lines(tmp_path):
    stream = tmp_path / "wake.out.jsonl"
    stream.write_text('\n'.join([
        '{"type":"agent_start"}',
        'not json at all',
        '',
        '["a list, not an event"]',
        '"a string, not an event"',
        '{"type":"agent_end"}',
    ]) + '\n')
    assert [event["type"] for event in stream_events(stream)] == ["agent_start", "agent_end"]


def test_stream_events_of_missing_file_is_empty(tmp_path):
    assert list(stream_events(tmp_path / "missing.out.jsonl")) == []


def test_stream_events_does_not_read_the_whole_file_before_the_first_event(tmp_path):
    # An engine stream runs to tens of megabytes: a caller that stops at the
    # first tool call must not pay for the rest of the file.
    stream = tmp_path / "wake.out.jsonl"
    with stream.open("w", encoding="utf-8") as lines:
        lines.write(json.dumps({"type": "agent_start"}) + '\n')
        lines.write(json.dumps({"type": "tool_execution_start"}) + '\n')
        for _ in range(20000):
            lines.write(json.dumps({"type": "message_update", "padding": "x" * 200}) + '\n')
    events = stream_events(stream)
    assert next(events)["type"] == "agent_start"
    assert next(events)["type"] == "tool_execution_start"


def test_load_json_names_the_file_when_a_write_is_torn(tmp_path):
    path = tmp_path / "routes.json"
    path.write_text('{"roles": {,}}', encoding="utf-8")
    with pytest.raises(ValueError, match=r"routes\.json is not valid JSON"):
        load_json(path)


def test_load_json_waits_out_a_torn_then_completed_write(tmp_path, capsys):
    path = tmp_path / "routes.json"
    path.write_text('{"roles": {,}}', encoding="utf-8")
    complete = '{"roles": {"genome": []}}\n'
    timer = threading.Timer(0.05, path.write_text, args=(complete,), kwargs={"encoding": "utf-8"})
    timer.start()
    try:
        assert load_json(path, retry_s=2.0) == {"roles": {"genome": []}}
        assert "routes.json decoded after" in capsys.readouterr().err
    finally:
        timer.join()


def test_load_json_names_the_file_if_deadline_expires_before_sleep(tmp_path, monkeypatch):
    path = tmp_path / "routes.json"
    path.write_text('{"roles": {,}}', encoding="utf-8")
    readings = iter((10.0, 10.5, 11.1))
    monkeypatch.setattr(router_text.time, "monotonic", lambda: next(readings))
    with pytest.raises(ValueError, match=r"routes\.json is not valid JSON"):
        load_json(path, retry_s=1.0)


def test_load_json_still_names_a_file_that_stays_torn(tmp_path):
    path = tmp_path / "routes.json"
    path.write_text('{"roles": {,}}', encoding="utf-8")
    with pytest.raises(ValueError, match=r"routes\.json is not valid JSON"):
        load_json(path, retry_s=0.2)


def test_load_json_does_not_warn_on_a_clean_read(tmp_path, capsys):
    path = tmp_path / "routes.json"
    path.write_text('{"roles": {"genome": []}}', encoding="utf-8")
    assert load_json(path, retry_s=2.0) == {"roles": {"genome": []}}
    assert capsys.readouterr().err == ""


def test_unresolved_model_error_names_the_model_omp_could_not_resolve(tmp_path):
    # The 2026-11-30 hungerg-free wake's actual stream: 116 bytes, no JSON at all.
    path = tmp_path / "wake-rust-plan-1796074484378275641.prompt.out.jsonl"
    path.write_text('Model "opencode-go/hungerg-free" not found\n\nRun `omp models find '
                    '<pattern>` to search, or `omp models` to list all.\n', encoding="utf-8")
    assert unresolved_model_error(path) == (
        "model opencode-go/hungerg-free not found (withdrawn or misspelled; omp wrote no events)")


def test_unresolved_model_error_is_none_for_a_stream_that_ran_the_engine(tmp_path):
    # An ordinary wake emits events, so it is not the dead-start class even if some
    # other line happens to mention "not found".
    path = tmp_path / "wake.out.jsonl"
    path.write_text('{"type": "message_end", "message": {"role": "assistant"}}\n'
                    'some note about not found\n', encoding="utf-8")
    assert unresolved_model_error(path) is None


def test_unresolved_model_error_is_none_for_event_after_model_diagnostic(tmp_path):
    path = tmp_path / "wake.out.jsonl"
    path.write_text('Model "opencode-go/retired" not found\n{"type": "message_end"}\n',
                    encoding="utf-8")
    assert unresolved_model_error(path) is None


def test_unresolved_model_error_does_not_label_a_large_stream_with_later_events(tmp_path):
    path = tmp_path / "wake.out.jsonl"
    path.write_text('Model "opencode-go/retired" not found\n' + "x" * (64 * 1024) +
                    '\n{"type": "message_end"}\n', encoding="utf-8")
    assert unresolved_model_error(path) is None


def test_unresolved_model_error_is_none_for_an_unmatcheed_stream(tmp_path):
    path = tmp_path / "wake.out.jsonl"
    path.write_text("the engine crashed for an unrelated reason\n", encoding="utf-8")
    assert unresolved_model_error(path) is None


def test_unresolved_model_error_is_none_for_a_missing_file(tmp_path):
    assert unresolved_model_error(tmp_path / "absent.jsonl") is None


def test_codex_turn_failed_is_a_terminal_provider_error_with_its_text(tmp_path):
    # rtail, 2026-12-19: its spent codex window wrote the CLI's own error/turn.failed
    # events; the OMP-only terminal rule read that tail as no error, so fleet-budget's
    # 76 wasted wakes stayed bare "errored" with no cause.
    stream = tmp_path / "wake.out.jsonl"
    stream.write_text("\n".join([
        json.dumps({"type": "thread.started", "thread_id": "t"}),
        json.dumps({"type": "turn.started"}),
        json.dumps({"type": "error", "message": "You've hit your usage limit. Try again at 3:08 PM."}),
        json.dumps({"type": "turn.failed", "error": {"message": "You've hit your usage limit. Try again at 3:08 PM."}}),
    ]) + "\n")
    assert router_text.ends_on_provider_error(stream) is True
    assert router_text.terminal_error_label(stream) == "You've hit your usage limit. Try again at 3:08 PM."
    assert router_text.provider_class(stream) == "You've hit your usage limit. Try again at 3:08 PM."[:60]


def test_codex_completed_turn_is_not_a_terminal_provider_error(tmp_path):
    stream = tmp_path / "wake.out.jsonl"
    stream.write_text("\n".join([
        json.dumps({"type": "thread.started", "thread_id": "t"}),
        json.dumps({"type": "turn.completed"}),
    ]) + "\n")
    assert router_text.ends_on_provider_error(stream) is False
    assert router_text.terminal_error_label(stream) is None


def test_retried_then_aborted_tail_keeps_the_refusal_that_caused_the_retry(tmp_path):
    # 2026-12-21: 29 no-yield wakes ended on the harness cutting a 429 retry
    # ("Request was aborted"), and the last-record rule labelled them all bare
    # "errored". The refusal is still in the tail, one retry earlier.
    stream = tmp_path / "wake.out.jsonl"
    refusal = {"role": "assistant", "content": [], "stopReason": "error",
               "errorStatus": 429, "errorMessage": '429 {"status":429,"title":"Too Many Requests"}'}
    aborted = {"role": "assistant", "content": [], "stopReason": "aborted",
               "errorMessage": "Request was aborted"}
    stream.write_text("\n".join([
        json.dumps({"type": "turn_end", "message": refusal}),
        json.dumps({"type": "auto_retry_start", "attempt": 1,
                    "errorMessage": refusal["errorMessage"]}),
        json.dumps({"type": "turn_end", "message": aborted}),
        json.dumps({"type": "agent_end", "messages": [aborted]}),
    ]) + "\n")
    assert router_text.ends_on_provider_error(stream) is True
    assert router_text.terminal_error_label(stream) == (
        'HTTP 429: 429 {"status":429,"title":"Too Many Requests"}')
    assert router_text.provider_class(stream) == "HTTP 429"


def test_aborted_message_without_an_error_field_is_not_terminal(tmp_path):
    # A user-cancelled turn is not a provider error: no label, no terminal claim.
    stream = tmp_path / "wake.out.jsonl"
    stream.write_text(json.dumps(
        {"type": "agent_end", "messages": [{"role": "assistant", "stopReason": "aborted"}]}) + "\n")
    assert router_text.ends_on_provider_error(stream) is False
    assert router_text.terminal_error_label(stream) is None


def _iso(epoch_s: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch_s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_ledger_events_window_reads_only_the_relevant_tail(tmp_path):
    """A windowed read skips the old ledger body but keeps an out-of-order row in the window."""
    path = tmp_path / "routing-ledger.jsonl"
    now = 1_800_000_000.0
    now_ms = now * 1000.0
    rows = []
    for index in range(1500):
        rows.append({"at": _iso(now - 30 * 86400 + index), "event": "outcome",
                     "key": "ancient", "wake": f"old-{index}", "reason": "x" * 500})
    # A row stamped inside the inversion margin sits before a newer row (append-order inversion).
    rows.append({"at": _iso(now - 120), "event": "outcome", "key": "too-old", "wake": "b1"})
    rows.append({"at": _iso(now + 10), "event": "outcome", "key": "newer", "wake": "b2"})
    rows.append({"at": _iso(now - 5), "event": "outcome", "key": "inverted", "wake": "b3"})
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    events = list(router_text.ledger_events(path, since_ms=now_ms))
    keys = {event["wake"] for event in events}
    assert {"b2", "b3"} <= keys, "newer and inverted rows in the window are returned"
    assert "old-0" not in keys, "the ancient body of the ledger must not be decoded"
    assert len(events) < 500, "only the tail and the crossing block are read, not the 1500-row body"
    # every row inside the requested window survives, including the inverted one
    assert {event["wake"] for event in events if event.get("at", "") >= _iso(now - 60)} >= {"b2", "b3"}


def test_ledger_tail_events_reads_only_the_newest_rows(tmp_path, monkeypatch):
    path = tmp_path / "routing-ledger.jsonl"
    rows = [{"at": _iso(1_800_000_000 + i), "event": "outcome", "key": "k", "wake": f"w{i}",
             "reason": "x" * 500} for i in range(3000)]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    calls = []
    original = router_text._ledger_line

    def counting(raw):
        calls.append(raw)
        return original(raw)

    monkeypatch.setattr(router_text, "_ledger_line", counting)
    events = router_text.ledger_tail_events(path, 10)
    assert [event["wake"] for event in events] == [f"w{i}" for i in range(2990, 3000)]
    assert len(calls) < 200, "the 1.5 MB body before the newest blocks must not be decoded"


def test_ledger_tail_events_skips_malformed_lines_and_missing_file_raises(tmp_path):
    path = tmp_path / "routing-ledger.jsonl"
    path.write_text('{"wake": "a"}\nnot json\n{"wake": "b"}\n', encoding="utf-8")
    assert [event["wake"] for event in router_text.ledger_tail_events(path, 2)] == ["a", "b"]
    try:
        router_text.ledger_tail_events(tmp_path / "absent.jsonl", 2)
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("a missing ledger must raise OSError, not read as empty")


def test_ledger_tail_lines_preserves_malformed_rows_and_drops_the_file_newline(tmp_path):
    path = tmp_path / "routing-ledger.jsonl"
    rows = [json.dumps({"wake": f"w{i}"}) for i in range(3000)]
    rows.insert(2995, "not json")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    lines = router_text.ledger_tail_lines(path, 10)
    assert len(lines) == 10
    assert lines[0] == '{"wake": "w2991"}'
    assert lines[4] == "not json"
    assert lines[-1] == '{"wake": "w2999"}'
    assert router_text.ledger_tail_lines(path, 0) == []



def test_ledger_events_window_reports_each_bad_row_once(tmp_path):
    # Blocks are read backwards and split at arbitrary byte offsets, so the first line of a
    # block is a fragment completed by the older block. Only whole lines are rows: a fragment
    # or the empty element after the final newline must not be counted as a skipped row.
    path = tmp_path / "routing-ledger.jsonl"
    good = json.dumps({"at": _iso(1_800_000_000), "event": "outcome", "key": "k"})
    path.write_text(good + "\n{truncated\n[1, 2]\n" + good + "\n", encoding="utf-8")
    skipped = []
    events = list(router_text.ledger_events(path, skipped, since_ms=1_799_999_000_000.0))
    assert len(events) == 2
    assert len(skipped) == 2


def test_ledger_scan_reads_only_new_complete_lines_and_leaves_a_partial_tail(tmp_path):
    path = tmp_path / "routing-ledger.jsonl"
    path.write_text('{"wake":"a"}\nnot json\n{"wake":"b"}\n{"wake":"c"', encoding="utf-8")
    events, skipped, end, line = router_text.ledger_scan(path)
    assert [event["wake"] for event in events] == ["a", "b"]
    assert skipped == [2] and line == 3
    assert end == len('{"wake":"a"}\nnot json\n{"wake":"b"}\n'.encode())
    # The trailing partial row is not consumed; once the writer completes it, the next scan reads it alone.
    with path.open("a", encoding="utf-8") as handle:
        handle.write('}\n')
    events, skipped, end2, line2 = router_text.ledger_scan(path, end, line)
    assert [event["wake"] for event in events] == ["c"] and skipped == []
    assert line2 == 4 and end2 == path.stat().st_size
    with pytest.raises(OSError):
        router_text.ledger_scan(tmp_path / "absent")


def test_ledger_fingerprint_detects_rewrite_and_short_file(tmp_path):
    path = tmp_path / "routing-ledger.jsonl"
    path.write_text('{"a":1}\n{"b":2}\n', encoding="utf-8")
    offset = path.stat().st_size
    first = router_text.ledger_fingerprint(path, offset)
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"c":3}\n')
    assert router_text.ledger_fingerprint(path, offset) == first, "appended bytes leave the prefix unchanged"
    path.write_text('{"x":1}\n{"b":2}\n{"c":3}\n', encoding="utf-8")
    assert router_text.ledger_fingerprint(path, offset) != first
    assert router_text.ledger_fingerprint(path, 10_000) is None


def test_ledger_events_window_falls_back_to_full_read_without_timestamps(tmp_path):
    path = tmp_path / "routing-ledger.jsonl"
    path.write_text('{"event":"outcome","key":"a"}\n{"event":"outcome","key":"b"}\n', encoding="utf-8")
    events = list(router_text.ledger_events(path, since_ms=1_800_000_000_000.0))
    assert [event["key"] for event in events] == ["a", "b"]

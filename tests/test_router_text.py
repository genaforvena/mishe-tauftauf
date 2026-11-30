import json
import threading

import pytest

from mishe_tauftauf.router_text import load_json, stream_events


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

"""wakes-view-engines: the newest output of each engine model renders readably; a failure is RED, never silent."""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("wakes_view_engines", REPO / "checks" / "wakes-view-engines.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


def omp_lines(model, *events):
    out = []
    for kind, body in events:
        out.append(json.dumps({"type": kind, **body}))
    return "\n".join(out) + "\n"


def clean_events(model):
    return [
        ("agent_start", {}),
        ("turn_start", {}),
        ("message_end", {"message": {"role": "assistant", "content": [{"type": "text", "text": "done"}],
                                     "model": model, "stopReason": "stop"}}),
        ("turn_end", {}),
        ("agent_end", {}),
    ]


def write_out(wakes: Path, key: str, model: str, body: str, suffix=".prompt.out.jsonl"):
    path = wakes / f"{key}{suffix}"
    path.write_text(body, encoding="utf-8")
    # Retained samples are settled (quiet past the detector's bound) unless a test says otherwise.
    settled = check.SETTLED_QUIET_S + 60
    os.utime(path, (settled, settled))
    return path


def site(tmp_path, models):
    """A site whose engines use `models` (role -> model) and whose wakes/ hold one output per model."""
    home = tmp_path / "site"
    (home / "wakes").mkdir(parents=True)
    (home / "engines").mkdir()
    for role, model in models.items():
        (home / "engines" / f"{role}.json").write_text(json.dumps({"engine": "omp", "model": model}))
    return home


def test_clean_output_passes_in_both_modes(tmp_path):
    home = site(tmp_path, {"genome": "gpt-6.1-terra"})
    body = omp_lines("gpt-6.1-terra", *clean_events("gpt-6.1-terra"))
    write_out(home / "wakes", "wake-genome-1", "gpt-6.1-terra", body)
    code, lines = check.evaluate(home, REPO, 50, False)
    assert code == 0, lines


def test_unknown_event_for_known_type_fails(tmp_path):
    problems = check.lint('UNKNOWN event message_end; raw: {"type":"message_end"}\n')
    assert any("UNKNOWN event for known type message_end" in p for p in problems)


def test_unknown_event_for_new_type_is_not_a_failure(tmp_path):
    assert check.lint('UNKNOWN event brand_new_kind; raw: {"type":"brand_new_kind"}\n') == []


def test_unknown_stream_record_for_known_type_fails():
    problems = check.lint('UNKNOWN stream record: event envelope missing; raw: {"type":"turn_end","x":1}')
    assert any("UNKNOWN stream record for known type turn_end" in p for p in problems)


def test_bookkeeping_line_fails():
    assert any("bookkeeping" in p for p in check.lint("[assistant] hi\nturn_start\n"))
    assert any("bookkeeping" in p for p in check.lint("UNKNOWN event message_start; raw: x"))


def test_filename_beginning_with_event_word_is_not_bookkeeping():
    # A glob tool listed a file called session-runner-shim.log (2026-11-17 observer-checks RED).
    # The old \b ended the session alternative before '-', so this tool content minted a false RED.
    content = '[tool output] # .mishe-tauftauf/\nchat.log\nsession-runner-shim.log\n'
    assert check.lint(content) == []
    # A tail cut can drop the label and leave the content line at column 0: still content, not chrome.
    assert check.lint('session-runner-shim.log\n') == []
    # Genuine bookkeeping tokens still fail, in every form the rule names.
    assert any('bookkeeping' in p for p in check.lint('session\n'))
    assert any('bookkeeping' in p for p in check.lint('[session]\n'))
    assert any('bookkeeping' in p for p in check.lint('UNKNOWN event message_start; raw: x\n'))


def test_bracketed_tool_output_labels_do_not_end_tool_content():
    # Browser command output can contain its own labels; they are content inside the tool result.
    content = ('[tool output] [text failed] Page.inner_text: Timeout\n'
               '[eval] ref: <Node>\n'
               '[act ok] eval document.querySelector("#comments")\n'
               '[session saved -> /tmp/browser-state.json (0600)]\n'
               '[assistant] done\n')
    assert check.lint(content) == []


def test_equal_output_from_different_calls_is_not_a_renderer_repeat():
    # The renderer groups by call id, so equal text from *different* calls is different work:
    # wake-health-1797268516046439821 ran two greps that both printed nothing, and
    # wake-steward-1796839456128293644 ran several scans that each printed 41. Only an id
    # whose finished result the stream carries twice is a repeat the renderer should have counted.
    silent = ('[tool bash] cp -a /tmp/a /tmp/b\n[tool output] [no output]\n'
              '[tool bash] sed -i /x/d /tmp/b/u.json\n[tool output] [no output]\n')
    assert check.lint(silent) == []
    same = '[tool output] 41\n[tool bash] grep -rn x\n[tool output] 41\n'
    assert check.lint(same) == []
    assert any('tool result repeated for one call' in p
               for p in check.lint(same, frozenset({'call-b'})))


def test_repeated_calls_reads_finished_results_by_call_id(tmp_path):
    stream = ('{"type": "tool_execution_end", "toolCallId": "call-a", "result": {}}\n'
              '{"type": "tool_execution_end", "toolCallId": "call-b", "result": {}}\n'
              '{"type": "tool_execution_update", "toolCallId": "call-a", "partialResult": {}}\n'
              '{"type": "tool_execution_end", "toolCallId": "call-a", "result": {}}\n'
              '{"type": "tool_execution_end", "toolCallId": "call-c", "result": {}}\n')
    path = tmp_path / 'wake-x.prompt.out.jsonl'
    path.write_text(stream, encoding='utf-8')
    # call-a finished twice; its update and the other calls' single results do not count.
    assert check.repeated_calls(path) == frozenset({'call-a'})


def test_identical_output_after_the_mind_spoke_is_not_a_renderer_repeat():
    # wake-genome-1794943237051468667: the mind read one file three times, so the pane printed the same
    # result again with the agent's own words between. Text alone never proves a repeat; the raw call id does.
    text = ('[tool output] [src/mishe_tauftauf/yielding.py#5A92]\n1:"""doc"""\n'
            '[assistant] You have received this identical output 3 times.\n'
            '[tool read] path: /x/yielding.py\n'
            '[tool output] [src/mishe_tauftauf/yielding.py#5A92]\n1:"""doc"""\n')
    assert check.lint(text) == []


def test_raw_envelope_and_json_lines_fail_but_tool_content_does_not():
    leaked = '{"type":"message_end","message":{}}'
    assert any("raw JSON object line" in p for p in check.lint(leaked))
    envelope = '"assistantMessageEvent": {"type": "text_delta"}'
    assert any("raw event envelope key" in p for p in check.lint(envelope))
    # The same text printed by a command is content the mind read, not a renderer leak.
    quoted = "[tool output] sed of the renderer\n" + envelope + "\n"
    assert check.lint(quoted) == []


def test_json_array_opener_inside_tool_output_keeps_the_quote_and_real_leaks_still_fail():
    envelope = '"modelUsage":{"claude-haiku-5-5":{"inputTokens":10}}'
    # A JSON array opener such as "[" is tool content, not a renderer label: the quoted block stays open.
    quoted = "[tool output]\n[\n  {\"x\": 1}\n]\n" + envelope + "\n"
    assert check.lint(quoted) == []
    # A real leaked envelope after an assistant label is still a leak, even right after a tool block.
    leaked = "[tool output]\nprint(1)\n[assistant] said\n" + envelope + "\n"
    assert any("raw event envelope key" in p for p in check.lint(leaked))
    # Multi-line tool call arguments (a script the mind ran that prints envelope keys) are content, not a leak.
    call = "[tool bash] python3 -c 'print(1)'\nprint('\"modelUsage\":{}')\n" + envelope + "\n"
    assert check.lint(call) == []


def test_renderer_exception_is_a_violation(tmp_path):
    def boom(path, limit=0, final=False):
        raise KeyError("missing field")

    problems, key = check.render_problems(tmp_path / "wake-x-1.prompt.out.jsonl", lambda t: [], boom)
    assert key == "wake-x-1"
    assert problems and all("render exception" in p for p in problems)


def test_failing_render_exits_two_with_sample_key(tmp_path):
    home = site(tmp_path, {"genome": "gpt-6.1-terra"})
    # A known event whose payload is malformed: the renderer reports it as an UNKNOWN stream record.
    body = ('{"type":"message_end","message":"not-an-object","model":"gpt-6.1-terra"}\n')
    write_out(home / "wakes", "wake-genome-2", "gpt-6.1-terra", body)
    code, lines = check.evaluate(home, REPO, 50, False)
    assert code == 2
    assert any("sample=wake-genome-2" in line for line in lines)


def test_configured_model_without_output_is_unknown(tmp_path):
    home = site(tmp_path, {"genome": "gpt-6.1-terra", "senses": "claude-haiku-5-5"})
    write_out(home / "wakes", "wake-genome-3", "gpt-6.1-terra", omp_lines("gpt-6.1-terra", *clean_events("x")))
    code, lines = check.evaluate(home, REPO, 50, False)
    assert code == 3
    assert any("role senses: model claude-haiku-5-5" in line and "UNKNOWN" in line for line in lines)


def test_configured_model_that_rendered_before_the_window_is_not_unknown(tmp_path):
    # A model that stopped being routed must not read as never-run just because its
    # newest output aged past the newest `limit` files: existence, not recency.
    home = site(tmp_path, {"genome": "gpt-6.1-terra", "senses": "MiniMax-M3.1-Flash"})
    older = write_out(home / "wakes", "wake-senses-1", "MiniMax-M3.1-Flash",
                      omp_lines("MiniMax-M3.1-Flash", *clean_events("MiniMax-M3.1-Flash")))
    newer = write_out(home / "wakes", "wake-genome-1", "gpt-6.1-terra",
                      omp_lines("gpt-6.1-terra", *clean_events("gpt-6.1-terra")))
    os.utime(older, (1, 1))
    os.utime(newer, (2, 2))
    code, lines = check.evaluate(home, REPO, 1, False)
    assert code == 0, lines
    assert not any("no retained wake output yet" in line for line in lines)


def test_no_outputs_is_undecidable(tmp_path):
    home = site(tmp_path, {"genome": "gpt-6.1-terra"})
    code, _ = check.evaluate(home, REPO, 50, False)
    assert code == 3


def test_model_name_read_from_claude_envelope(tmp_path):
    path = tmp_path / "wake-senses-9.prompt.out.json"
    path.write_text(json.dumps({"result": "ok", "modelUsage": {"claude-haiku-5-5": {}}}))
    assert check.model_name(path) == "claude-haiku-5-5"


def test_route_sends_once_per_distinct_failure(tmp_path, monkeypatch):
    home = tmp_path / "site"
    (home / "bin").mkdir(parents=True)
    cli = home / "bin" / "mishe-tauftauf"
    sent = tmp_path / "sent.txt"
    cli.write_text(f'#!/bin/sh\ncat >> "{sent}"\necho "--- end" >> "{sent}"\n')
    cli.chmod(0o755)
    failures = [("gpt-6.1-terra", "wake-genome-2", "HEAD", "UNKNOWN event for known type turn_end")]
    check.route(home, failures)
    check.route(home, failures)
    assert sent.read_text().count("[dm] to=genome") == 1
    # The live pin keeps rendering the same violation until the fix is delivered:
    # that is the same failure for the renderer owner, not a new one.
    check.route(home, [("gpt-6.1-terra", "wake-genome-2", "live pin 0123456789",
                        "UNKNOWN event for known type turn_end")])
    assert sent.read_text().count("[dm] to=genome") == 1
    check.route(home, [("gpt-6.1-terra", "wake-genome-5", "HEAD", "UNKNOWN event for known type turn_end")])
    assert sent.read_text().count("[dm] to=genome") == 2


def test_failed_send_is_reported_and_not_remembered(tmp_path):
    home = tmp_path / "site"
    (home / "bin").mkdir(parents=True)
    cli = home / "bin" / "mishe-tauftauf"
    cli.write_text("#!/bin/sh\necho 'site home mismatch' >&2\nexit 2\n")
    cli.chmod(0o755)
    outcome = check.route(home, [("gpt-6.1-terra", "wake-genome-7", "HEAD",
                                  "UNKNOWN stream record for known type message_end")])
    assert outcome.startswith("route UNKNOWN: genome not told") and "site home mismatch" in outcome
    assert not (home / "checks" / "wakes-view-engines-route.json").exists()


def test_render_modes_follow_the_targets_own_signature():
    def old(path, limit=0):
        return None, ""

    def new(path, limit=0, final=False):
        return None, ""

    assert check.render_modes(old) == (False,)
    assert check.render_modes(new) == (False, True)


def test_live_pin_is_judged_as_well_as_head(tmp_path):
    home = site(tmp_path, {"genome": "gpt-6.1-terra"})
    pin = tmp_path / "pin"
    (pin / "src").mkdir(parents=True)
    (home / "runtime").mkdir()
    (home / "runtime" / "current").symlink_to(pin)
    labels = [label for label, _ in check.targets(home, REPO)]
    assert labels[0] == "HEAD" and labels[1].startswith("live pin")


def test_target_renderers_are_isolated_from_existing_package_and_each_other(tmp_path):
    import mishe_tauftauf.wall as wall

    original = sys.modules["mishe_tauftauf.wall"]
    for name, rendered in (("head", "HEAD"), ("pin", "PIN")):
        target = tmp_path / name / "src" / "mishe_tauftauf"
        target.mkdir(parents=True)
        (target / "plant_view_boundary.py").write_text(
            f"def machine_syntax(text): return []\n"
            f"def output_view(path, limit=0): return None, {rendered!r}\n"
        )
    _, head = check.load_renderer(tmp_path / "head")
    _, pin = check.load_renderer(tmp_path / "pin")
    assert head(tmp_path)[1] == "HEAD"
    assert pin(tmp_path)[1] == "PIN"
    assert sys.modules["mishe_tauftauf.wall"] is original is wall
    with pytest.raises(FileNotFoundError):
        check.load_renderer(tmp_path / "missing")
    assert sys.modules["mishe_tauftauf.wall"] is original


def test_output_removed_between_listing_and_cache_loop_is_skipped(tmp_path, monkeypatch):
    # The sort stats each file once; the cache loop stats again. A file removed in between
    # must not raise out of models_ever_seen (it was tolerated before the cache existed).
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    gone = wakes / "wake-1.prompt.out.json"
    kept = wakes / "wake-2.prompt.out.json"
    for p in (gone, kept):
        p.write_text(json.dumps({"modelUsage": {"m-kept": {}}}), encoding="utf-8")
    calls = {"gone": 0}
    real_stat = Path.stat

    def flaky_stat(self, *args, **kwargs):
        if self.name == gone.name:
            calls["gone"] += 1
            if calls["gone"] >= 2:
                raise FileNotFoundError(str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)
    seen = check.models_ever_seen(wakes, 0, tmp_path / "cache.json")
    assert "m-kept" in seen
    assert calls["gone"] >= 2


def test_output_removed_before_sort_does_not_raise(tmp_path, monkeypatch):
    # The newest-first sort stats every listed output. A file removed between the glob and
    # that stat must be dropped from both newest_per_model and models_ever_seen, not raised.
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    gone = wakes / "wake-1.prompt.out.json"
    kept = wakes / "wake-2.prompt.out.json"
    for p in (gone, kept):
        p.write_text(json.dumps({"modelUsage": {"m-kept": {}}}), encoding="utf-8")
        _age(p, check.SETTLED_QUIET_S + 60)
    real_stat = Path.stat

    def vanished_stat(self, *args, **kwargs):
        if self.name == gone.name:
            raise FileNotFoundError(str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", vanished_stat)
    newest = check.newest_per_model(wakes, 10)
    assert newest.get("m-kept") == kept
    seen = check.models_ever_seen(wakes, 0, tmp_path / "cache.json")
    assert "m-kept" in seen


@pytest.mark.parametrize("payload", ["[1, 2]", '"text"', "42", "null"])
def test_non_object_cache_file_is_a_miss_not_an_error(tmp_path, payload):
    # A hand-edited cache that parses as JSON but is not an object must read as an empty cache.
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    kept = wakes / "wake-2.prompt.out.json"
    kept.write_text(json.dumps({"modelUsage": {"m-kept": {}}}), encoding="utf-8")
    cache = tmp_path / "cache.json"
    cache.write_text(payload, encoding="utf-8")
    seen = check.models_ever_seen(wakes, 0, cache)
    assert "m-kept" in seen


def test_jsonl_output_removed_before_it_is_read_does_not_raise(tmp_path, monkeypatch):
    # model_name opens .jsonl outputs with no guard. A file removed between the listing and
    # the open must read as "no model", not raise out of the sort or the cache loop.
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    gone = wakes / "wake-1.prompt.out.jsonl"
    kept = wakes / "wake-2.prompt.out.json"
    gone.write_text('{"model": "m-gone"}\n', encoding="utf-8")
    kept.write_text(json.dumps({"modelUsage": {"m-kept": {}}}), encoding="utf-8")
    real_open = Path.open

    def vanished_open(self, *args, **kwargs):
        if self.name == gone.name:
            raise FileNotFoundError(str(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", vanished_open)
    assert check.model_name(gone) is None
    seen = check.models_ever_seen(wakes, 0, tmp_path / "cache.json")
    assert "m-kept" in seen


def test_codex_output_without_a_model_field_is_named_by_its_snapshot(tmp_path):
    # Codex JSONL records (thread/turn/item) carry no "model" field, so the output alone read as
    # never-run and every role configured for gpt-6-luna reported UNKNOWN forever (2026-12-11).
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    path = wakes / "wake-health-1.prompt.out.jsonl"
    path.write_text('{"type":"thread.started"}\n{"type":"turn.started"}\n', encoding="utf-8")
    (wakes / "wake-health-1.snapshot.json").write_text(
        json.dumps({"engine": "codex", "model": "openai/gpt-6-luna", "role": "health"}), encoding="utf-8")
    assert check.model_name(path) == "gpt-6-luna"


def test_snapshot_is_a_fallback_not_a_guess_for_a_stream_that_names_its_model(tmp_path):
    # A stream that names its model is read from the stream; the snapshot never overrides it.
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    path = wakes / "wake-senses-1.prompt.out.jsonl"
    path.write_text('{"type":"message_end","model":"subq-savant-1.4-free"}\n', encoding="utf-8")
    (wakes / "wake-senses-1.snapshot.json").write_text(
        json.dumps({"engine": "omp", "model": "claude-haiku-5-5"}), encoding="utf-8")
    assert check.model_name(path) == "subq-savant-1.4-free"


def test_output_without_stream_model_or_snapshot_is_still_none(tmp_path):
    path = tmp_path / "wake-x-1.prompt.out.jsonl"
    path.write_text('{"type":"thread.started"}\n', encoding="utf-8")
    assert check.model_name(path) is None


def test_cache_from_an_older_model_reading_is_discarded(tmp_path):
    # A cache hit is [size, model] keyed only by size, so an entry written before the snapshot
    # fallback existed would keep a Codex output reading as "no model". The version key retires it.
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    path = wakes / "wake-health-1.prompt.out.jsonl"
    path.write_text('{"type":"thread.started"}\n', encoding="utf-8")
    (wakes / "wake-health-1.snapshot.json").write_text(
        json.dumps({"engine": "codex", "model": "gpt-6-luna"}), encoding="utf-8")
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({path.name: [path.stat().st_size, None]}), encoding="utf-8")
    assert "gpt-6-luna" in check.models_ever_seen(wakes, 0, cache)
    stored = json.loads(cache.read_text(encoding="utf-8"))
    assert stored[check.CACHE_VERSION_KEY] == check.MODEL_CACHE_VERSION
    assert stored["models"][path.name][1] == "gpt-6-luna"


def test_only_role_json_files_count_as_configured_models(tmp_path):
    # engines/ keeps retired copies beside the live configs; a model named only by a copy
    # (a fallback or a pre-switch snapshot) is not configured for any role and no wake is
    # ever routed to it, so counting it kept the check UNKNOWN forever (2026-12-11).
    home = site(tmp_path, {"genome": "gpt-6.1-terra"})
    (home / "engines" / "senses.json.pre-20261130T174113Z.json").write_text(
        json.dumps({"engine": "omp", "model": "MiniMax-M3.1-Flash"}), encoding="utf-8")
    (home / "engines" / "docs.json.haiku-fallback").write_text(
        json.dumps({"engine": "claude", "model": "claude-haiku-5-5"}), encoding="utf-8")
    assert check.configured_models(home) == {"genome": ("omp", "gpt-6.1-terra")}


def _age(path: Path, seconds_ago: int) -> Path:
    import time
    at = time.time() - seconds_ago
    os.utime(path, (at, at))
    return path


def test_live_partial_output_is_skipped_for_next_settled_sample(tmp_path):
    # Producer 11:44:42Z sampled wake-system1-…2057589602688 while it was still being
    # written (until 11:46:41Z); its mid-line tail rendered as an UNKNOWN stream record
    # for a known type and minted a false RED. A still-live output is skipped.
    home = site(tmp_path, {"genome": "gpt-6.1-terra"})
    settled = write_out(home / "wakes", "wake-genome-1", "gpt-6.1-terra",
                        omp_lines("gpt-6.1-terra", *clean_events("gpt-6.1-terra")))
    live = home / "wakes" / "wake-genome-2.prompt.out.jsonl"
    live.write_text('{"type":"message_end","message":{"role":"assistant","model":"gpt-6.1-terra","content":[{"type":"text","text":"par', encoding="utf-8")
    _age(live, 10)
    assert check.newest_per_model(home / "wakes", 50)["gpt-6.1-terra"] == settled
    code, lines = check.evaluate(home, REPO, 50, False)
    assert code == 0, lines
    assert any("sample wake-genome-1" in line for line in lines)


def test_settled_corrupt_output_still_fails_after_aging(tmp_path):
    # retained-failure evidence and still exits 2. The body is long enough that the
    # renderer's bounded excerpt carries an envelope key (toolCallId), as in the
    # 2026-12-13 sample, whose excerpt tripped the envelope-key rule.
    home = site(tmp_path, {"genome": "gpt-6.1-terra"})
    bad = write_out(home / "wakes", "wake-genome-3", "gpt-6.1-terra",
                    '{"type":"tool_execution_update","toolCallId":"call_x","toolName":"bash","model":"gpt-6.1-terra","args":{"command":"' + "y" * 400)
    assert check.newest_per_model(home / "wakes", 50)["gpt-6.1-terra"] == bad
    code, lines = check.evaluate(home, REPO, 50, False)
    assert code == 2, lines

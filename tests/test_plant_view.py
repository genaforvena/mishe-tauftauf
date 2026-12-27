import json

import pytest

from mishe_tauftauf import plant_view as view, signal_store
from mishe_tauftauf.feed import Feed, FeedError
from mishe_tauftauf.state_files import write_json


def bytes_(home):
    return {str(p.relative_to(home)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in home.rglob('*') if p.is_file()}


def test_missing_view_never_creates_state(tmp_path):
    before = bytes_(tmp_path)
    text = view.render(tmp_path, 'genome', now=100)
    assert 'UNKNOWN' in text
    assert bytes_(tmp_path) == before


def test_held_unknown_signals_unread_and_literal_prose_are_read_only(tmp_path):
    home = tmp_path
    (home / 'hold').write_text('maintenance')
    (home / 'walls').mkdir()
    (home / 'walls/genome.md').write_text('question $(touch SHOULD_NOT_EXIST)\x1b[31m')
    signal_store.register(home, 'fault', max_age=10, subscribers=['genome'])
    signal_store.observe(home, 'fault', 'GREEN', now=0, source='fixture')
    feed = Feed(home)
    feed.append('health', '[dm] to=genome\ncheck the failure')
    before = bytes_(home)
    text = view.render(home, 'genome', now=100)
    assert 'HELD' in text and 'UNKNOWN' in text and 'check the failure' in text
    assert '$(touch SHOULD_NOT_EXIST)' in text and '\x1b' not in text
    assert bytes_(home) == before


def test_read_only_mail_refuses_stale_checkpoint(tmp_path):
    feed = Feed(tmp_path)
    feed.append('health', '[dm] to=genome\ncheck')
    assert feed.view_entries(start=1)[0].body.endswith('check')
    feed.index_path.unlink()
    before = bytes_(tmp_path)
    with pytest.raises(FeedError):
        feed.view_entries(start=1)
    assert bytes_(tmp_path) == before


def test_large_wall_and_mail_do_not_drown_current_view(tmp_path):
    (tmp_path / 'walls').mkdir()
    (tmp_path / 'walls/genome.md').write_text('current question\n' + 'evidence\n' * 1000)
    for n in range(20):
        Feed(tmp_path).append('health', '[dm] to=genome\n' + 'literal text\n' * 100)
    text = view.render(tmp_path, 'genome', now=100)
    assert 'current question' in text and 'omitted' in text
    assert len(text.splitlines()) < 20


def test_one_shot_view_shows_every_unread_message_not_only_the_latest_two(tmp_path):
    # 2026-12-13 gardener T07: docs/getting-started.md sends a reader to
    # `mishe view gardener` for "what it would be told", but the pane bound hid
    # unread #1 (the task question) behind "earlier omitted". The one-shot
    # read expands all unread; the refreshing pane keeps its screen bound.
    (tmp_path / 'walls').mkdir()
    (tmp_path / 'walls/genome.md').write_text('current question\n')
    for n in range(4):
        Feed(tmp_path).append('health', f'[dm] to=genome\nmessage {n} unique-{n}')
    pane = view.render(tmp_path, 'genome', now=100)
    assert 'message 0 unique-0' not in pane and 'latest 2 shown' in pane
    full = view.render(tmp_path, 'genome', now=100, all_mail=True)
    assert all(f'message {n} unique-{n}' in full for n in range(4))
    assert 'latest 2 shown' not in full and 'Unread mail for genome: 4' in full


@pytest.mark.parametrize('state', ['started', 'unknown', 'completed', 'failed'])
def test_bottom_keeps_actual_output_and_lifecycle(tmp_path, state):
    write_json(tmp_path / 'dispatch/genome.json', dict(role='genome', key='wake-genome-1', state=state))
    out = tmp_path / 'wakes/wake-genome-1.prompt.out.json'
    out.parent.mkdir()
    out.write_text('{partial stderr and json')
    before = bytes_(tmp_path)
    text = view.render(tmp_path, 'genome', now=100, output=True)
    assert state.upper() in text and 'partial stderr' in text and 'UNKNOWN' in text
    out.write_text(json.dumps({'result': 'actual final text'}))
    text = view.render(tmp_path, 'genome', now=100, output=True)
    assert 'actual final text' in text
    write_json(tmp_path / 'wakes/wake-genome-1.yield.json',
               {'role': 'genome', 'key': 'wake-genome-1', 'result': 'changed', 'settled_at': 100})
    assert 'YIELDED' in view.render(tmp_path, 'genome', now=100, output=True)


def test_malformed_yield_receipt_is_unknown_not_settled(tmp_path):
    write_json(tmp_path / 'dispatch/genome.json', dict(role='genome', key='wake-genome-1', state='unknown'))
    write_json(tmp_path / 'wakes/wake-genome-1.yield.json', 'not a receipt')
    text = view.render(tmp_path, 'genome', now=100, output=True)
    assert 'YIELDED' not in text and 'Yield UNKNOWN' in text


def test_bottom_streams_assistant_and_tools_before_engine_exits(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / "wake.prompt.out.jsonl"
    events = [
        {"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "private scratch"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Checking readings"}},
        {"type": "tool_execution_start", "toolName": "bash", "args": {"command": "mishe signal show ci"}},
        {"type": "tool_execution_update", "toolName": "bash", "partialResult": {"content": [{"type": "text", "text": "GREEN"}]}},
    ]
    out.write_text('\n'.join(json.dumps(e) for e in events)+'\n')
    text = output_text(out)
    assert "Checking readings" in text and "mishe signal show ci" in text and "GREEN" in text
    assert "private scratch" not in text
    assert "assistantMessageEvent" not in text
    with out.open('a') as handle:
        handle.write('{incomplete')
    assert "UNKNOWN" in output_text(out) and '{incomplete' in output_text(out)


def test_stream_finished_message_and_unknown_event_are_visible(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / "out.jsonl"
    out.write_text(json.dumps({"type":"message_end", "message":{"role":"assistant", "content":[{"type":"text","text":"Done"}]}})+'\n'+json.dumps({"type":"future_event"})+'\n')
    text = output_text(out)
    assert "Done" in text and "UNKNOWN" in text and "future_event" in text


def test_stream_tail_keeps_new_events_after_large_output(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / "out.jsonl"
    out.write_text(json.dumps({"type":"tool_execution_end", "result":{"content":[{"type":"text","text":"EARLIEST"+'x'*20000}]}})+'\n'+json.dumps({"type":"message_update", "assistantMessageEvent":{"type":"text_delta","delta":"LATEST LIVE OUTPUT"}})+'\n')
    text = output_text(out)
    assert "LATEST LIVE OUTPUT" in text and "EARLIEST" not in text
    assert "rendered tail" in text


def test_large_terminal_envelope_keeps_preceding_readable_output(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / "out.jsonl"
    out.write_text(json.dumps({"type":"message_end", "message":{"role":"assistant","content":[{"type":"text","text":"PUBLIC FINAL ANSWER"}]}})+'\n'+json.dumps({"type":"agent_end","messages":[{"large":"z"*70000}]})+'\n')
    text = output_text(out)
    assert "PUBLIC FINAL ANSWER" in text
    assert len(text) < 17000 and '"large"' not in text


def test_oversized_stream_window_marks_loss_without_raw_flood(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / "out.jsonl"
    out.write_text(json.dumps({"type":"agent_end","messages":[{"large":"z"*(1024*1024+100)}]})+'\n'+json.dumps({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"LATEST"}})+'\n')
    text = output_text(out)
    assert "UNKNOWN leading stream event truncated" in text and "LATEST" in text
    assert len(text)<1000

def test_truncated_agent_end_does_not_flood_or_unlabel_the_final_pane(tmp_path):
    # Wake-docs sample (2026-12-13): a truncated agent_end repeating a whole
    # conversation is one corrupt 257 KB line. stream_text cited it whole as an
    # UNKNOWN raw record; final_answer included that fault line in the answer
    # (its break list omitted UNKNOWN), and stream_tail cut inside it, dropping
    # the UNKNOWN label so the fragment read as renderer prose (stopReason etc.).
    from mishe_tauftauf.plant_view_boundary import machine_syntax, output_view
    out = tmp_path / "out.jsonl"
    corrupt = '{"type":"agent_end","messages":[{"role":"user","content":[{"type":"text","text":"' + 'y' * 60000
    body = '\n'.join([
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Yield settled: changed. Real final words."}], "model": "muse-ember-1.1-free", "stopReason": "stop"}}),
        corrupt,
    ]) + '\n'
    out.write_text(body)
    _, text = output_view(out, limit=4000, final=True)
    pane = '── final output ──\n' + text
    assert 'Real final words' in text
    assert 'yyyy' not in text
    assert machine_syntax(pane) == [], machine_syntax(pane)


def test_unknown_raw_excerpt_is_bounded_but_knowledge_of_type_survives():
    # The checker reads the cited type out of an UNKNOWN line; a bounded excerpt
    # must still carry it (and the failure stays visible, not silently dropped).
    from mishe_tauftauf.plant_view_boundary import stream_text
    line = '{"type":"agent_end","messages":[{"x":"' + 'z' * 5000
    out = stream_text(line)
    assert out.startswith('UNKNOWN stream record:')
    assert '"type":"agent_end"' in out
    assert len(out) < 1000

def test_final_answer_keeps_assistant_prose_after_an_unknown_line():
    # Review of release dc356d209 (defect in 97a77cbbb): final_answer broke on
    # ANY line starting UNKNOWN, so a multiline assistant answer containing
    # 'UNKNOWN: probe unavailable' lost everything after it. Only the
    # renderer's generated fault shapes ('UNKNOWN event …', 'UNKNOWN stream
    # record: …') end an answer; the mind's own UNKNOWN prose does not.
    from mishe_tauftauf.plant_view_boundary import final_answer, stream_text
    body = '\n'.join([
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Summary:\nUNKNOWN: probe unavailable\nRetry tomorrow"}]}}),
        json.dumps({"type": "turn.completed"}),
    ]) + '\n'
    answer = final_answer(stream_text(body))
    assert 'UNKNOWN: probe unavailable' in answer
    assert 'Retry tomorrow' in answer
    # A generated fault line still ends the answer (the corrupt-record case).
    faulted = '[assistant] Real final words.\nUNKNOWN stream record: bad; raw: {"type":"agent_end"}'
    assert 'agent_end' not in final_answer(faulted)
    assert 'Real final words' in final_answer(faulted)


def test_not_yet_dispatched_role_has_explanatory_unknown_read_only_view(tmp_path):
    (tmp_path / 'dispatch').mkdir()
    before = bytes_(tmp_path)
    text = view.render(tmp_path, 'steward', now=100, output=True)
    assert 'no dispatch recorded' in text and 'UNKNOWN' in text
    assert 'No such file' not in text
    assert bytes_(tmp_path) == before


def test_missing_record_with_retained_output_does_not_infer_first_wake(tmp_path):
    (tmp_path / 'dispatch').mkdir()
    (tmp_path / 'wakes').mkdir()
    (tmp_path / 'wakes/wake-steward-1.prompt.out.json').write_text('{"result":"prior effect"}')
    text = view.render(tmp_path, 'steward', now=100, output=True)
    assert 'UNKNOWN' in text and 'prior effect' in text
    assert 'never ran' not in text


def test_corrupt_dispatch_remains_unknown(tmp_path):
    (tmp_path / 'dispatch').mkdir()
    (tmp_path / 'dispatch/steward.json').write_text('{broken')
    text = view.render(tmp_path, 'steward', now=100, output=True)
    assert 'UNKNOWN' in text and 'not JSON' in text


# --- human-readable panes: model, wake summary, what the wake changed -----------

import os
import subprocess
import time as _time

from mishe_tauftauf import intentions, yielding
from mishe_tauftauf.plant_view_boundary import RAW_CLOSE, RAW_OPEN, machine_syntax

T0 = 1_800_000_000


def envelope(**over):
    base = {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 5,
            'duration_ms': 24000, 'total_cost_usd': 0.0073, 'stop_reason': 'end_turn',
            'result': 'First finding.\n\n- second finding with `code`',
            'usage': {'input_tokens': 8, 'cache_creation_input_tokens': 2000,
                      'cache_read_input_tokens': 100000, 'output_tokens': 3693},
            'modelUsage': {'claude-haiku-5-5': {'costUSD': 0.007}}, 'permission_denials': []}
    base.update(over)
    return base


def settled_wake(home, role='genome', key='wake-genome-1', *, body=None, start=T0, end=T0 + 30, state='completed'):
    write_json(home / f'dispatch/{role}.json', dict(role=role, key=key, state=state, detail='engine exit 0'))
    write_json(yielding.snapshot_path(home, key), {'role': role, 'snapshot': {}})
    os.utime(yielding.snapshot_path(home, key), (start, start))
    out = home / f'wakes/{key}.prompt.out.json'
    out.write_text(json.dumps(body if body is not None else envelope()))
    os.utime(out, (end, end))
    write_json(yielding.receipt_path(home, key),
               {'role': role, 'key': key, 'result': 'blocked', 'continue': False, 'settled_at': end})


def test_stream_tail_keeps_the_label_of_the_block_that_holds_the_cut():
    # A live pane cut a tool output's JSON dump at a character offset; the '[tool output]' line fell
    # above the cut, so the dumped record read as the renderer's prose (25 machine-syntax lines in
    # the live view-readability signal, 2026-11-11). The bound now takes the block's own label with it.
    from mishe_tauftauf.plant_view_boundary import stream_tail
    stream = ('[tool output] {\n' + '\n'.join(f'  {{"id": "e{n}", "state": "OK"}},' for n in range(600))
              + '\n}\n[assistant] read 600 entries; all OK')
    pane = lambda body: '── final output of the newest wake (out) ──\n' + body
    assert len(machine_syntax(pane('[rendered tail]\n' + stream[-4000:]))) > 1   # the cut this replaced
    kept = stream_tail(stream, 4000)
    assert kept.startswith('[tool output]') and 'e599' in kept and len(kept) <= 4000 + len('[tool output]')
    assert machine_syntax(pane('[rendered tail]\n' + kept)) == []


def test_stream_tail_reopens_a_block_at_its_label_not_a_sentence_starting_with_unknown():
    # Live 2026-12-14 (wake-pub-1797287887868399953): the tail cut landed inside a bash tool output
    # whose first line was prose from the article it printed, starting with the word UNKNOWN.
    # _block_token returned that whole sentence as the block's "label", so the '[tool output]' line
    # was lost and the dumped record after the cut read as renderer prose. A line that merely
    # starts with UNKNOWN is not a renderer label.
    from mishe_tauftauf.plant_view_boundary import stream_tail
    prose = 'UNKNOWN is still the honest verdict for the units in a failed chunk.'
    dump = '\n'.join(json.dumps({'id': n, 'state': 'OK'}) for n in range(200))
    # the prose is its own line inside the tool output, which is how a printed article reads
    stream = '[tool output] ---\n' + prose + '\n' + dump + '\n[tool bash] echo'
    pane = lambda body: '── final output of the newest wake (out) ──\n' + body
    raw = stream[len(stream) - 3000:]
    assert prose not in raw and raw.count('\n{') > 10
    assert machine_syntax(pane(prose + '\n' + raw)) != []       # the cut this fixes: no label kept
    kept = stream_tail(stream, 3000)
    assert kept.startswith('[tool output]\n'), kept.splitlines()[:1]
    assert machine_syntax(pane(kept)) == []


def test_bottom_pane_does_not_read_a_truncated_dump_as_prose(tmp_path):
    dump = '\n'.join(f'  {{"id": "e{n}", "state": "OK"}},' for n in range(600))
    events = [{"type": "tool_execution_end", "result": {"content": [{"type": "text", "text": '{"entries": [\n' + dump + '\n]}'}]}},
              {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "read 600 entries; all OK"}]}}]
    (tmp_path / 'wakes').mkdir()
    (tmp_path / 'wakes/wake-genome-1.prompt.out.jsonl').write_text('\n'.join(json.dumps(e) for e in events) + '\n')
    text = view.render(tmp_path, 'genome', now=T0, output=True)
    assert 'read 600 entries; all OK' in text and '[rendered tail]' in text
    assert machine_syntax(text) == [], [line for line in machine_syntax(text)]


def test_a_tool_calls_own_arguments_read_as_content_in_the_pane(tmp_path):
    """A call is printed as typed; an edit's bytes or a heredoc body are content, not renderer chrome.

    2026-11-11, live: the pane linter read a multi-line `[tool edit]` of a Rust file as 'a line that opens or
    closes a JSON structure' (a `}` on its own line) and the view-readability signal flapped RED while that
    window was in view, minting a spurious re-offer wake. checks/wakes-view-engines.py already treats a tool
    call's arguments as content; these pin the same rule on the pane linter.
    """
    edit = {"type": "tool_execution_start", "toolName": "edit",
            "args": {"path": "/repo/src/main.rs",
                     "old_string": '            "--offsets" => {\n                offsets_only = true;\n            }',
                     "new_string": '            "--offsets" => {\n                offsets_only = true;\n            }\n            _ => return usage(),'}}
    result = {"type": "tool_execution_end", "toolName": "edit",
              "result": {"content": [{"type": "text", "text": "Edited /repo/src/main.rs"}]}}
    done = {"type": "message_end",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Offsets flag added."}]}}
    (tmp_path / 'wakes').mkdir()
    (tmp_path / 'wakes/wake-genome-1.prompt.out.jsonl').write_text(
        '\n'.join(json.dumps(e) for e in (edit, result, done)) + '\n')
    text = view.render(tmp_path, 'genome', now=T0, output=True)
    assert '[tool edit] path: /repo/src/main.rs; old_string:' in text     # the call is still shown as typed
    assert 'Offsets flag added.' in text
    assert machine_syntax(text) == [], [line for line in machine_syntax(text)]


def test_a_dumped_record_after_a_tool_block_is_still_flagged(tmp_path):
    """The exemption ends at the call: a record the renderer prints afterwards is still machine syntax."""
    from mishe_tauftauf.plant_view_boundary import machine_syntax as lints
    call = {"type": "tool_execution_start", "toolName": "bash", "args": {"command": "ls -l"}}
    leak = {"type": "message_end",
            "message": {"role": "assistant", "content": [{"type": "text", "text": 'Saved.\n{\n  "state": "OK",\n  "epoch": 1794380411\n}'}]}}
    (tmp_path / 'wakes').mkdir()
    (tmp_path / 'wakes/wake-genome-1.prompt.out.jsonl').write_text(
        '\n'.join(json.dumps(e) for e in (call, leak)) + '\n')
    text = view.render(tmp_path, 'genome', now=T0, output=True)
    assert lints(text) != []


def test_bottom_leads_with_model_and_summary_and_shows_the_result_as_text(tmp_path):
    settled_wake(tmp_path)
    text = view.render(tmp_path, 'genome', now=T0 + 60, output=True)
    first, second = text.splitlines()[:2]
    assert 'model claude-haiku-5-5' in first
    assert '5 turns' in second and '$0.0073' in second and '24 s' in second
    assert 'tokens 102,008 in / 3,693 out' in second
    assert 'First finding.\n\n- second finding with `code`' in text
    assert 'modelUsage' not in text and 'ttft' not in text and machine_syntax(text) == []


def test_model_that_differs_from_configuration_is_stated(tmp_path):
    settled_wake(tmp_path)
    write_json(tmp_path / 'engines/genome.json', {'engine': 'claude', 'model': 'claude-sonnet-5-5'})
    first = view.render(tmp_path, 'genome', now=T0 + 60, output=True).splitlines()[0]
    assert 'model claude-haiku-5-5 (configured claude-sonnet-5-5; differs)' in first


def test_model_is_known_before_a_running_wake_has_output(tmp_path):
    write_json(tmp_path / 'engines/genome.json', {'engine': 'claude', 'model': 'claude-sonnet-5-5'})
    write_json(tmp_path / 'dispatch/genome.json', dict(role='genome', key='wake-genome-2', state='started', detail=''))
    for output in (False, True):
        text = view.render(tmp_path, 'genome', now=T0, output=output)
        assert 'model claude-sonnet-5-5 (configured' in text.splitlines()[0]


def test_unrecognised_json_is_one_unknown_line_not_a_dump(tmp_path):
    settled_wake(tmp_path, body={'surprise': {'nested': [1, 2, 3]}})
    text = view.render(tmp_path, 'genome', now=T0 + 60, output=True)
    assert 'UNKNOWN: the engine JSON has an unrecognised shape' in text
    assert 'nested' not in text and machine_syntax(text) == []


def test_malformed_output_keeps_a_delimited_raw_tail_as_failure_evidence(tmp_path):
    settled_wake(tmp_path)
    (tmp_path / 'wakes/wake-genome-1.prompt.out.json').write_text('{"half": "written')
    text = view.render(tmp_path, 'genome', now=T0 + 60, output=True)
    assert RAW_OPEN in text and RAW_CLOSE in text and '"half": "written' in text
    assert machine_syntax(text) == []          # deliberate, labelled evidence is exempt


def git(repo, *args, when=None):
    env = dict(os.environ, GIT_AUTHOR_NAME='mind', GIT_AUTHOR_EMAIL='m@x', GIT_COMMITTER_NAME='mind',
               GIT_COMMITTER_EMAIL='m@x', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null')
    if when is not None:
        env.update(GIT_AUTHOR_DATE=f'{when} +0000', GIT_COMMITTER_DATE=f'{when} +0000')
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, env=env)


def test_a_wake_reports_the_lines_it_changed_and_where(tmp_path):
    repo, home = tmp_path / 'repo', tmp_path / 'repo/site'
    (repo / 'src').mkdir(parents=True)
    git(repo, 'init', '-q')
    (repo / 'src/a.py').write_text('1\n2\n3\n4\n')
    git(repo, 'add', 'src/a.py')
    git(repo, 'commit', '-qm', 'before the wake', when=T0 - 500)
    (repo / 'src/a.py').write_text('1\n2\nX\n')                      # +1 −2
    (repo / 'src/b.py').write_text('x\ny\nz\n')                      # +3
    git(repo, 'add', 'src')
    git(repo, 'commit', '-qm', 'Fix the thing in the wake', when=T0 + 10)
    (repo / 'src/c.py').write_text('later\n')
    git(repo, 'add', 'src/c.py')
    git(repo, 'commit', '-qm', 'after the wake', when=T0 + 500)
    settled_wake(home)                                                # wake window T0 .. T0+30
    top = view.render(home, 'genome', now=T0 + 60)
    bottom = view.render(home, 'genome', now=T0 + 60, output=True)
    assert 'Changed +4 −2 lines in 2 files, 1 commit' in top and 'src/b.py +3 −0' in top
    assert 'git +4 −2 in 2 file(s), 1 commit(s)' in bottom.splitlines()[1]
    assert 'Fix the thing in the wake' in bottom and '+3 −0  src/b.py' in bottom and '+1 −2  src/a.py' in bottom
    assert 'before the wake' not in bottom and 'after the wake' not in bottom


def test_a_wake_with_no_commits_says_so_and_outside_git_stays_unknown(tmp_path):
    settled_wake(tmp_path)                                            # tmp_path is not a git checkout
    assert 'Changes UNKNOWN' in view.render(tmp_path, 'genome', now=T0 + 60)
    repo = tmp_path / 'r'
    (repo / 'site').mkdir(parents=True)
    git(repo, 'init', '-q')
    (repo / 'f').write_text('x')
    git(repo, 'add', 'f')
    git(repo, 'commit', '-qm', 'old', when=T0 - 5000)
    settled_wake(repo / 'site')
    assert 'Made no commits' in view.render(repo / 'site', 'genome', now=T0 + 60)


def test_top_pane_is_human_text_and_fits_a_screen(tmp_path):
    home = tmp_path
    settled_wake(home)
    (home / 'walls').mkdir()
    (home / 'walls/genome.md').write_text('# genome\n\n## Plate\n' + ''.join(f'{n}. item {n}\n' for n in range(30)))
    for name in ('failed-a', 'failed-b', 'failed-c', 'ok-one'):
        signal_store.register(home, name, max_age=900, subscribers=['genome'])
    for name in ('failed-a', 'failed-b', 'failed-c'):
        signal_store.observe(home, name, 'RED', now=T0, source='run:/x/.venv/bin/python')
    signal_store.observe(home, 'ok-one', 'GREEN', now=T0, source='fixture')
    intentions.add(home, 'genome', 'again', note='scheduled return', due=T0 + 3600)
    for n in range(4):
        Feed(home).append('health', f'[dm] to=genome\nmessage {n}')
    text = view.render(home, 'genome', now=T0 + 60)
    assert machine_syntax(text) == [], text
    assert "{'" not in text and 'None' not in text and '.venv' not in text
    assert 'YIELDED blocked at' in text and 'Signals RED (3): failed-a' in text and '+1 more' in text
    assert 'Next due: ' in text and 'in 59 min' in text and 'latest 2 shown' in text
    assert len(text.splitlines()) <= 18


def test_the_linter_flags_the_old_machine_output():
    old = ["genome — read-only view — sampled 1793818396",
           "YIELDED {'continue': False, 'key': 'wake-genome-1', 'result': 'blocked'} — transport receipt",
           "Signal ci: OK GREEN source=run:/home/x/.venv/bin/python observed=1793818367.33 max_age=900.0s",
           '"ttft_ms": 3701,', '}', 'text with literal \\n escapes', '{"a": 1}']
    found = machine_syntax('\n'.join(old))
    assert len(found) == len(old)


def test_the_linter_exempts_only_labelled_evidence_and_leaves_prose_alone():
    text = '\n'.join(['UNKNOWN stream record: bad; raw: {"a": 1}', RAW_OPEN, '{"b": 2}', RAW_CLOSE,
                      'Plain prose, a list [1] and a call f(x) are fine; so is 296474.'])
    assert machine_syntax(text) == []
    assert machine_syntax(text + '\n{"leaked": true}') != []


def test_stream_tool_arguments_read_as_words_not_json(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / 'o.jsonl'
    out.write_text(json.dumps({'type': 'tool_execution_start', 'toolName': 'read', 'args': {'path': '/a/b.md', 'limit': 5}}) + '\n')
    text = output_text(out)
    assert '[tool read] path: /a/b.md; limit: 5' in text and '{' not in text


def test_repeated_identical_tool_errors_print_once_with_a_count(tmp_path):
    from mishe_tauftauf.plant_view_boundary import stream_text
    err = 'Validation failed for tool "bash":\n  - command: command must be a string (was missing)'
    events = []
    for i in range(3):
        events.append({'type': 'tool_execution_start', 'toolName': 'bash', 'args': {}})
        events.append({'type': 'tool_execution_end', 'toolName': 'bash', 'isError': True,
                       'result': {'content': [{'type': 'text', 'text': err}]}})
    events.append({'type': 'tool_execution_start', 'toolName': 'bash', 'args': {'command': 'ls'}})
    events.append({'type': 'tool_execution_end', 'toolName': 'bash',
                   'result': {'content': [{'type': 'text', 'text': 'ok'}]}})
    text = stream_text('\n'.join(json.dumps(e) for e in events))
    assert text.count('[tool error] Validation failed') == 1
    assert '(repeated 3 times)' in text
    assert text.count('[tool output] ok') == 1
    # A different result between two identical ones starts a new count; the raw file keeps every record.
    mixed = [events[1], {'type': 'tool_execution_end', 'toolName': 'bash', 'result': {'content': [{'type': 'text', 'text': 'x'}]}}, events[1]]
    again = stream_text('\n'.join(json.dumps(e) for e in mixed))
    assert again.count('[tool error] Validation failed') == 2 and '(repeated' not in again


def test_a_streamed_result_repeats_by_its_finished_text_not_its_updates(tmp_path):
    """An engine's partial update differs from the result it ends with, so the repeat is decided at the end."""
    from mishe_tauftauf.plant_view_boundary import stream_text
    partial = '\n\n\n\n\n\n\n\n'
    finished = '\n\n\n\n\n\n\n\n\n\nWall time: 0.02 seconds'
    events = []
    for command in ('tmux capture-pane -p | tail -8', 'tmux capture-pane -p | tail -8 | cut -c1-200'):
        events.append({'type': 'tool_execution_start', 'toolName': 'bash', 'args': {'command': command}})
        events.append({'type': 'tool_execution_update', 'toolName': 'bash',
                       'partialResult': {'content': [{'type': 'text', 'text': partial}]}})
        events.append({'type': 'tool_execution_end', 'toolName': 'bash',
                       'result': {'content': [{'type': 'text', 'text': finished}]}})
    text = stream_text('\n'.join(json.dumps(e) for e in events))
    assert text.count('[tool output]') == 1
    assert '(repeated 2 times)' in text
    assert text.count('[tool bash]') == 2          # each call stays visible; only its result is counted
    different = events[:3] + [{'type': 'tool_execution_start', 'toolName': 'bash', 'args': {'command': 'ls'}},
                              {**events[2], 'result': {'content': [{'type': 'text', 'text': 'other'}]}}]
    again = stream_text('\n'.join(json.dumps(e) for e in different))
    assert again.count('[tool output]') == 2 and '(repeated' not in again



def test_parallel_calls_with_equal_output_are_not_counted_as_one_repeat():
    # wake-pub-1797049103339836830: two parallel scans of different drafts both printed GREEN, and the
    # collapse hid the second behind "(repeated 2 times)" as if one call had printed twice.
    from mishe_tauftauf.plant_view_boundary import stream_text

    def start(call_id, command):
        return {'type': 'tool_execution_start', 'toolCallId': call_id, 'toolName': 'bash', 'args': {'command': command}}

    def end(call_id, body):
        return {'type': 'tool_execution_end', 'toolCallId': call_id, 'toolName': 'bash',
                'result': {'content': [{'type': 'text', 'text': body}]}}

    events = [start('a', 'scan draft-a'), start('b', 'scan draft-b'), end('a', 'GREEN'), end('b', 'GREEN')]
    text = stream_text('\n'.join(json.dumps(e) for e in events))
    assert text.count('[tool output] GREEN') == 2 and '(repeated' not in text
    # The same call finishing twice with the same text is still one result printed twice, even with
    # another parallel call's output in between.
    events = [start('a', 'scan draft-a'), start('b', 'scan draft-b'), end('a', 'GREEN'), end('b', 'GREEN'), end('a', 'GREEN')]
    text = stream_text('\n'.join(json.dumps(e) for e in events))
    assert text.count('[tool output] GREEN') == 2 and '(repeated 2 times)' in text


def test_one_call_with_different_finished_texts_keeps_both_results():
    # A background call finishes at launch ("Task launched") and again with its outcome
    # ("Task failed"); different texts are different work, never one result printed twice.
    from mishe_tauftauf.plant_view_boundary import stream_text
    events = [
        {'type': 'tool_execution_start', 'toolCallId': 'bg', 'toolName': 'bash', 'args': {'command': 'run'}},
        {'type': 'tool_execution_end', 'toolCallId': 'bg', 'toolName': 'bash',
         'result': {'content': [{'type': 'text', 'text': 'Task launched'}]}},
        {'type': 'tool_execution_end', 'toolCallId': 'bg', 'toolName': 'bash',
         'result': {'content': [{'type': 'text', 'text': 'Task failed'}]}},
    ]
    text = stream_text('\n'.join(json.dumps(e) for e in events))
    assert text.count('[tool output] Task launched') == 1
    assert text.count('[tool output] Task failed') == 1
    assert '(repeated' not in text


def test_live_pane_stamps_seconds_and_exact_ages(tmp_path):
    # The refresh loop used minute-resolution text; a fresh pane looked stale until the next minute.
    import time
    settled_wake(tmp_path)
    signal_store.register(tmp_path, 'failed-a', max_age=900, subscribers=['genome'])
    signal_store.observe(tmp_path, 'failed-a', 'RED', now=T0 + 18, source='fixture')

    def clock(epoch):
        return time.strftime('%H:%M:%SZ', time.gmtime(epoch))

    first = view.render(tmp_path, 'genome', now=T0 + 40)
    later = view.render(tmp_path, 'genome', now=T0 + 45)
    assert first != later                                  # the clock and exact ages advance
    assert f'view at {clock(T0 + 40)}' in first and f'view at {clock(T0 + 45)}' in later
    assert f'started {clock(T0)} (40 s ago)' in first and f'started {clock(T0)} (45 s ago)' in later
    assert f'YIELDED blocked at {clock(T0 + 30)} (10 s ago)' in first
    assert 'Signals RED (1): failed-a' in first and 'Signals RED (1): failed-a' in later

    home = tmp_path / 'running'
    write_json(home / 'dispatch/genome.json', dict(role='genome', key='wake-genome-run', state='started', detail=''))
    write_json(yielding.snapshot_path(home, 'wake-genome-run'), {'role': 'genome', 'snapshot': {}})
    os.utime(yielding.snapshot_path(home, 'wake-genome-run'), (T0, T0))
    running = view.render(home, 'genome', now=T0 + 45)
    assert f'Wake STARTED — started {clock(T0)} (45 s ago)' in running


def test_running_wake_commit_summary_is_reused_until_head_moves(tmp_path, monkeypatch):
    repo, home = tmp_path / 'repo', tmp_path / 'repo/site'
    (repo / 'src').mkdir(parents=True)
    git(repo, 'init', '-q')
    (repo / 'src/a.py').write_text('x\n')
    git(repo, 'add', 'src/a.py')
    git(repo, 'commit', '-qm', 'during the wake', when=T0 + 10)
    write_json(home / 'dispatch/genome.json', dict(role='genome', key='wake-genome-run', state='started', detail=''))
    write_json(yielding.snapshot_path(home, 'wake-genome-run'), {'role': 'genome', 'snapshot': {}})
    os.utime(yielding.snapshot_path(home, 'wake-genome-run'), (T0, T0))
    calls = []
    real = view.wake_commits
    def counting(*a, **k):
        calls.append(a)
        return real(*a, **k)
    monkeypatch.setattr(view, 'wake_commits', counting)
    first = view.render(home, 'genome', now=T0 + 60)
    second = view.render(home, 'genome', now=T0 + 61)
    assert 'Changed +1 −0 lines in 1 file, 1 commit' in first
    assert 'Changed +1 −0 lines in 1 file, 1 commit' in second
    assert len(calls) == 1
    (repo / 'src/b.py').write_text('y\n')
    git(repo, 'add', 'src/b.py')
    git(repo, 'commit', '-qm', 'another during the wake', when=T0 + 20)
    third = view.render(home, 'genome', now=T0 + 62)
    assert '2 commits' in third and len(calls) == 2


def test_pane_fit_wraps_and_names_what_it_omits():
    text = '\n'.join(f'line {n} AAA' for n in range(30))
    top = view.fit_pane(text, output=False, columns=40, rows=10).splitlines()
    assert len(top) == 9 and top[-1] == '[view excerpt; resize or read canonical records for more]'
    bottom = view.fit_pane(text, output=True, columns=40, rows=10).splitlines()
    assert bottom[0] == 'line 0 AAA' and bottom[2] == '[retained output tail; full records on disk]'
    assert bottom[-1] == 'line 29 AAA'
    wrapped = view.fit_pane('x' * 100, output=False, columns=21, rows=10).splitlines()
    assert all(len(line) <= 20 for line in wrapped)


def test_wait_for_change_returns_early_on_a_file_change_and_expires_on_the_interval(tmp_path, monkeypatch):
    (tmp_path / 'walls').mkdir()
    wall = tmp_path / 'walls/genome.md'
    wall.write_text('one\n')
    watcher = view._PaneWatcher(tmp_path, 'genome')
    clock = [0.0]
    monkeypatch.setattr(view.time, 'monotonic', lambda: clock[0])
    def sleep(seconds):
        clock[0] += seconds
    monkeypatch.setattr(view.time, 'sleep', sleep)
    signature = watcher.signature()
    assert view._wait_for_change(watcher, signature, interval=1.0) is False
    assert 0.9 <= clock[0] <= 1.1
    signature = watcher.signature()
    calls = []
    def change_on_first_sleep(seconds):
        clock[0] += seconds
        calls.append(seconds)
        if len(calls) == 1:
            wall.write_text('two changed\n')   # different length so the stat signature changes on coarse mtime ticks
    monkeypatch.setattr(view.time, 'sleep', change_on_first_sleep)
    start = clock[0]
    assert view._wait_for_change(watcher, signature, interval=5.0) is True
    assert clock[0] - start <= view.WATCH_POLL_S + 1e-6
    size = [(80, 24)]
    monkeypatch.setattr(view, '_terminal_size', lambda: size[0])
    signature = watcher.signature()
    def resize_on_first_sleep(seconds):
        clock[0] += seconds
        size[0] = (100, 30)
    monkeypatch.setattr(view.time, 'sleep', resize_on_first_sleep)
    start = clock[0]
    assert view._wait_for_change(watcher, signature, interval=5.0, size=(80, 24)) is True
    assert clock[0] - start <= view.WATCH_POLL_S + 1e-6


def test_follow_redraws_when_a_watched_wall_changes(tmp_path, monkeypatch, capsys):
    import sys
    (tmp_path / 'walls').mkdir()
    (tmp_path / 'walls/genome.md').write_text('first wall text\n')
    monkeypatch.setattr(sys, 'argv', ['plant_view', '--home', str(tmp_path), '--role', 'genome',
                                      '--follow', '--interval', '5'])
    calls = []
    def tick(seconds):
        calls.append(seconds)
        if len(calls) == 1:
            (tmp_path / 'walls/genome.md').write_text('second wall text\n')
            return
        raise KeyboardInterrupt
    monkeypatch.setattr(view.time, 'sleep', tick)
    with pytest.raises(KeyboardInterrupt):
        view.main()
    out = capsys.readouterr().out
    assert out.count('\033[H\033[2J\033[3J') == 2
    assert 'first wall text' in out and 'second wall text' in out


def test_every_redraw_clears_tmux_scrollback(capsys, tmp_path, monkeypatch):
    import sys
    monkeypatch.setattr(sys, 'argv', ['plant_view', '--home', str(tmp_path), '--role', 'genome', '--follow'])
    def stop(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(view.time, 'sleep', stop)
    with pytest.raises(KeyboardInterrupt):
        view.main()
    assert capsys.readouterr().out.startswith('\033[H\033[2J\033[3J')


# --- bottom pane as an append-only log of every wake -----------------------------------------

def wake_file(home, key, *, start, end, text, role='genome', yielded=True, model='claude-haiku-5-5'):
    write_json(yielding.snapshot_path(home, key), {
        'role': role, 'engine': 'claude', 'model': model, 'routed': False, 'snapshot': {},
    })
    os.utime(yielding.snapshot_path(home, key), (start, start))
    out = home / f'wakes/{key}.prompt.out.json'
    out.write_text(json.dumps(envelope(result=text)))
    os.utime(out, (end, end))
    if yielded:
        write_json(yielding.receipt_path(home, key), {'role': role, 'key': key, 'result': 'changed', 'continue': False, 'settled_at': end})


def dispatch_state(home, key, state, role='genome'):
    write_json(home / f'dispatch/{role}.json', dict(role=role, key=key, state=state, detail=''))


def test_log_prints_each_wake_once_and_never_repaints(tmp_path):
    for n in range(5):
        wake_file(tmp_path, f'wake-genome-{n}', start=T0 + 100 * n, end=T0 + 100 * n + 30, text=f'answer number {n}')
    dispatch_state(tmp_path, 'wake-genome-4', 'completed')
    first = '\n'.join(view.log_step(tmp_path, 'genome', T0 + 1000))
    assert 'answer number 4' in first and 'answer number 2' in first and 'answer number 1' not in first
    assert 'model claude-haiku-5-5' in first and first.count('══') >= 6      # one header per wake, model in each
    assert view.log_step(tmp_path, 'genome', T0 + 1005) == []                 # nothing new: nothing printed
    wake_file(tmp_path, 'wake-genome-5', start=T0 + 600, end=T0 + 630, text='answer number 5')
    dispatch_state(tmp_path, 'wake-genome-5', 'completed')
    more = '\n'.join(view.log_step(tmp_path, 'genome', T0 + 1010))
    assert 'answer number 5' in more and 'answer number 4' not in more
    log = (tmp_path / 'pane-logs/genome.log').read_text()
    assert all(f'answer number {n}' in log for n in (2, 3, 4, 5)) and machine_syntax(log) == []


def test_running_wake_is_announced_once_then_printed_when_it_settles(tmp_path):
    wake_file(tmp_path, 'wake-genome-1', start=T0, end=T0 + 30, text='old answer')
    dispatch_state(tmp_path, 'wake-genome-1', 'completed')
    view.log_step(tmp_path, 'genome', T0 + 100)
    wake_file(tmp_path, 'wake-genome-2', start=T0 + 200, end=T0 + 210, text='half written', yielded=False)
    dispatch_state(tmp_path, 'wake-genome-2', 'started')
    started = view.log_step(tmp_path, 'genome', T0 + 205)
    assert len(started) == 1 and '▶ wake started' in started[0] and 'half written' not in started[0]
    assert view.log_step(tmp_path, 'genome', T0 + 210) == []
    wake_file(tmp_path, 'wake-genome-2', start=T0 + 200, end=T0 + 240, text='final answer')
    dispatch_state(tmp_path, 'wake-genome-2', 'completed')
    done = '\n'.join(view.log_step(tmp_path, 'genome', T0 + 250))
    assert 'final answer' in done and 'half written' not in done


def test_an_idle_log_poll_rescans_the_wake_directory_only_when_it_changes(tmp_path):
    # 37k retained wakes x 70 panes: a full scan per idle 5 s poll was the plant's largest idle CPU user.
    from mishe_tauftauf import plant_view_boundary as boundary
    for n in range(3):
        wake_file(tmp_path, f'wake-genome-{n}', start=T0 + 100 * n, end=T0 + 100 * n + 30, text=f'answer {n}')
    scans = []
    real = boundary.os.scandir
    def counting(path):
        scans.append(boundary.Path(path))
        return real(path)
    boundary.os.scandir = counting
    try:
        view.log_step(tmp_path, 'genome', T0 + 400)
        first = scans.count(tmp_path / 'wakes')
        assert first >= 1                                       # the first poll reads the directory
        assert view.log_step(tmp_path, 'genome', T0 + 405) == []
        assert scans.count(tmp_path / 'wakes') == first         # an unchanged directory: no second scan
        wake_file(tmp_path, 'wake-genome-3', start=T0 + 500, end=T0 + 530, text='answer 3')
        dispatch_state(tmp_path, 'wake-genome-3', 'completed')
        assert 'answer 3' in '\n'.join(view.log_step(tmp_path, 'genome', T0 + 600))
        assert scans.count(tmp_path / 'wakes') > first          # a new wake is never masked by the memo
    finally:
        boundary.os.scandir = real



def test_running_wake_waits_for_its_own_model_before_announcement(tmp_path):
    import json
    view.log_step(tmp_path, 'genome', T0)
    key = 'wake-genome-current'
    write_json(tmp_path / 'engines/genome.json', {'engine': 'omp'})
    write_json(yielding.snapshot_path(tmp_path, key), {'role': 'genome', 'snapshot': {}})
    dispatch_state(tmp_path, key, 'started')
    (tmp_path / 'engine').mkdir()
    ledger = tmp_path / 'engine/routing-ledger.jsonl'
    ledger.write_text(json.dumps({
        'event': 'select', 'role': 'genome', 'key': 'omp:provider/previous:-', 'wake': 'wake-genome-previous',
    }) + '\n')

    assert view.log_step(tmp_path, 'genome', T0 + 1) == []

    with ledger.open('a') as handle:
        handle.write(json.dumps({
            'event': 'select', 'role': 'genome', 'key': 'omp:provider/current:-', 'wake': key,
        }) + '\n')
    announced = view.log_step(tmp_path, 'genome', T0 + 2)

    assert len(announced) == 1 and '▶ wake started' in announced[0]
    assert 'model provider/current' in announced[0] and 'provider/previous' not in announced[0]


def test_a_restarted_pane_replays_its_log_tail_and_carries_on(tmp_path):
    for n in range(3):
        wake_file(tmp_path, f'wake-genome-{n}', start=T0 + 100 * n, end=T0 + 100 * n + 30, text=f'answer number {n}')
    dispatch_state(tmp_path, 'wake-genome-2', 'completed')
    view.log_step(tmp_path, 'genome', T0 + 400)
    replay = '\n'.join(view.log_step(tmp_path, 'genome', T0 + 500, replay=True))     # new tmux, same site
    assert 'answer number 0' in replay and 'answer number 2' in replay
    assert view.log_step(tmp_path, 'genome', T0 + 505) == []


def test_an_unreadable_log_and_a_missing_site_stay_visible_not_silent(tmp_path):
    wake_file(tmp_path, 'wake-genome-1', start=T0, end=T0 + 30, text='x')
    dispatch_state(tmp_path, 'wake-genome-1', 'completed')
    view.log_step(tmp_path, 'genome', T0 + 100)
    (tmp_path / 'pane-logs/genome.log').unlink()
    assert 'log UNKNOWN' in '\n'.join(view.log_step(tmp_path, 'genome', T0 + 110, replay=True))
    missing = tmp_path / 'nowhere'
    assert 'does not exist; nothing was written' in '\n'.join(view.log_step(missing, 'steward', T0))
    assert not missing.exists()                                  # no stray site tree is ever created


def test_log_rotates_and_history_limit_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(view, 'LOG_MAX_BYTES', 100)
    wake_file(tmp_path, 'wake-genome-1', start=T0, end=T0 + 30, text='a' * 300)
    dispatch_state(tmp_path, 'wake-genome-1', 'completed')
    view.log_step(tmp_path, 'genome', T0 + 100)
    wake_file(tmp_path, 'wake-genome-2', start=T0 + 200, end=T0 + 230, text='b' * 300)
    dispatch_state(tmp_path, 'wake-genome-2', 'completed')
    view.log_step(tmp_path, 'genome', T0 + 300)
    assert (tmp_path / 'pane-logs/genome.log.1').exists() and 'b' * 300 in (tmp_path / 'pane-logs/genome.log').read_text()
    from mishe_tauftauf import plant_tmux
    import inspect
    assert "'history-limit', '3000'" in inspect.getsource(plant_tmux.setup)


def test_forgetting_old_printed_wakes_never_reprints_them(tmp_path, monkeypatch):
    # Reviewer finding: trimming the printed set made trimmed wakes look new, so they were appended again.
    monkeypatch.setattr(view, 'LOG_KEEP_KEYS', 3)
    for n in range(8):
        wake_file(tmp_path, f'wake-genome-{n:03d}', start=T0 + 100 * n, end=T0 + 100 * n + 30, text=f'answer number {n}')
    dispatch_state(tmp_path, 'wake-genome-007', 'completed')
    view.log_step(tmp_path, 'genome', T0 + 2000)
    for n in range(8, 14):
        wake_file(tmp_path, f'wake-genome-{n:03d}', start=T0 + 100 * n, end=T0 + 100 * n + 30, text=f'answer number {n}')
        dispatch_state(tmp_path, f'wake-genome-{n:03d}', 'completed')
        step = '\n'.join(view.log_step(tmp_path, 'genome', T0 + 2000 + 100 * n))
        assert f'answer number {n}' in step and step.count('══ model') == 1
        assert view.log_step(tmp_path, 'genome', T0 + 2001 + 100 * n) == []
    log = (tmp_path / 'pane-logs/genome.log').read_text()
    assert all(log.count(f'answer number {n}\n') == 1 for n in range(5, 14))      # each exactly once


def test_plain_text_output_is_bounded_like_every_other_shape(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / 'wake.prompt.out.txt'
    out.write_text('line of plain output\n' * 200000)
    text = output_text(out)
    assert len(text) < 17000 and 'truncated to its last 16000 characters' in text


def test_wall_excerpt_is_never_labelled_whole_when_something_was_cut(tmp_path):
    # Reviewer finding: a long single-line or very large wall must not be presented as the whole wall.
    (tmp_path / 'walls').mkdir()
    wall = tmp_path / 'walls/genome.md'
    wall.write_text('short wall\nsecond line\n')
    assert 'whole wall' in view.render(tmp_path, 'genome', now=T0)
    wall.write_text('x' * 400 + '\n')
    text = view.render(tmp_path, 'genome', now=T0)
    assert 'whole wall' not in text and 'long lines shortened' in text
    wall.write_text('word ' * 10000)
    text = view.render(tmp_path, 'genome', now=T0)
    assert 'whole wall' not in text and 'only the first 20000 characters were read' in text


def test_an_idle_role_says_so_once_not_on_every_poll(tmp_path):
    # Reviewer finding: with no retained output the IDLE line was appended again every 5 seconds.
    first = view.log_step(tmp_path, 'steward', T0)
    assert any('IDLE / UNKNOWN' in c for c in first)
    for n in range(1, 6):
        assert view.log_step(tmp_path, 'steward', T0 + 5 * n) == []
    assert (tmp_path / 'pane-logs/steward.log').read_text().count('IDLE / UNKNOWN') == 1
    restarted = '\n'.join(view.log_step(tmp_path, 'steward', T0 + 100, replay=True))      # a new pane starts from the log
    assert restarted.count('IDLE / UNKNOWN') >= 1


def test_failures_in_the_log_follower_are_reported_once_not_every_poll(tmp_path, monkeypatch, capsys):
    wake_file(tmp_path, 'wake-genome-1', start=T0, end=T0 + 30, text='x')
    dispatch_state(tmp_path, 'wake-genome-1', 'completed')
    out = tmp_path / 'wakes/wake-genome-1.prompt.out.json'
    real = view.output_view
    def broken(path, *a, **k):
        raise OSError('disk gremlin')
    monkeypatch.setattr(view, 'output_view', broken)
    first = '\n'.join(view.log_step(tmp_path, 'genome', T0 + 100))
    assert first.count('disk gremlin') == 1
    assert view.log_step(tmp_path, 'genome', T0 + 105) == []                      # marked printed: not repeated
    # the loop's own failures: the same fault prints once until it changes or clears
    import sys
    monkeypatch.setattr(sys, 'argv', ['plant_view', '--home', str(tmp_path), '--role', 'genome', '--log', '--follow'])
    calls = []
    def failing(*a, **k):
        raise ValueError('same fault')
    monkeypatch.setattr(view, 'log_step', failing)
    def tick(_):
        calls.append(1)
        if len(calls) >= 4:
            raise KeyboardInterrupt
    monkeypatch.setattr(view.time, 'sleep', tick)
    with pytest.raises(KeyboardInterrupt):
        view.main()
    assert capsys.readouterr().out.count('View UNKNOWN: ValueError: same fault') == 1


def test_hostile_envelopes_degrade_to_unknown_and_never_kill_the_follower(tmp_path, capsys, monkeypatch):
    # Reviewer finding: an integer too large for a float (and deeply nested JSON) raised out of the pane process.
    from mishe_tauftauf.plant_view_boundary import output_text
    settled_wake(tmp_path, body={'result': 'still shown', 'duration_ms': 10 ** 400, 'total_cost_usd': 10 ** 400,
                                 'num_turns': -10 ** 400, 'usage': {'output_tokens': 10 ** 400}})
    text = view.render(tmp_path, 'genome', now=T0 + 60, output=True)
    assert 'still shown' in text and machine_syntax(text) == []
    deep = tmp_path / 'wakes/wake-genome-2.prompt.out.json'
    deep.write_text('[' * 200000 + ']' * 200000)
    assert 'UNKNOWN' in output_text(deep)
    import sys
    monkeypatch.setattr(sys, 'argv', ['plant_view', '--home', str(tmp_path), '--role', 'genome', '--log', '--follow'])
    def explode(*a, **k):
        raise RecursionError('maximum recursion depth exceeded')
    monkeypatch.setattr(view, 'log_step', explode)
    ticks = []
    def tick(_):
        ticks.append(1)
        if len(ticks) >= 3:
            raise KeyboardInterrupt
    monkeypatch.setattr(view.time, 'sleep', tick)
    with pytest.raises(KeyboardInterrupt):
        view.main()
    assert capsys.readouterr().out.count('RecursionError') == 1          # reported, once; the loop kept running


def test_log_mode_renders_a_multi_event_jsonl_stream_as_readable_text(tmp_path):
    # Reviewer claim: .jsonl was handled as one JSON document. It goes through stream_text; this proves it end to end.
    key = 'wake-genome-9'
    write_json(yielding.snapshot_path(tmp_path, key), {'role': 'genome', 'snapshot': {}})
    os.utime(yielding.snapshot_path(tmp_path, key), (T0, T0))
    events = [{'type': 'agent_start'},
              {'type': 'message_update', 'assistantMessageEvent': {'type': 'text_delta', 'delta': 'Reading the signals'}},
              {'type': 'tool_execution_start', 'toolName': 'bash', 'args': {'command': 'mishe signal show ci'}},
              {'type': 'tool_execution_end', 'result': {'content': [{'type': 'text', 'text': 'GREEN'}]}},
              {'type': 'message_end', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'CI is green; nothing to do.'}]}}]
    out = tmp_path / f'wakes/{key}.prompt.out.jsonl'
    out.write_text('\n'.join(json.dumps(e) for e in events) + '\n')
    os.utime(out, (T0 + 30, T0 + 30))
    write_json(yielding.receipt_path(tmp_path, key), {'role': 'genome', 'key': key, 'result': 'changed', 'continue': False, 'settled_at': T0 + 30})
    dispatch_state(tmp_path, key, 'completed')
    text = '\n'.join(view.log_step(tmp_path, 'genome', T0 + 100))
    # A settled OMP wake reads like a Claude wake: the final message, with a count of the tool calls behind it.
    for expected in ('CI is green; nothing to do.', '(1 tool calls)'):
        assert expected in text
    assert '[tool output] GREEN' not in text
    assert 'malformed' not in text and 'UNKNOWN stream' not in text and 'raw tail' not in text   # not the single-document path
    assert 'assistantMessageEvent' not in text and machine_syntax(text) == []
    assert 'model' in text.splitlines()[1]          # the header still says which model (configured, as a stream has none)


def test_implausible_file_times_render_as_unknown_not_a_crash(tmp_path):
    # Reviewer finding: a finite but absurd timestamp (1e300) reached time.gmtime and raised OverflowError.
    settled_wake(tmp_path)
    write_json(yielding.receipt_path(tmp_path, 'wake-genome-1'),
               {'role': 'genome', 'key': 'wake-genome-1', 'result': 'changed', 'continue': False, 'settled_at': 1e300})
    intentions.add(tmp_path, 'genome', 'far', note='absurd due', due=1e300)
    intentions.add(tmp_path, 'genome', 'neg', note='absurd negative', due=-1e300)
    for output in (False, True):
        text = view.render(tmp_path, 'genome', now=T0 + 60, output=output)
        assert 'Traceback' not in text and machine_syntax(text) == []
    top = view.render(tmp_path, 'genome', now=T0 + 60)
    assert 'time UNKNOWN' in top and 'Next due:' in top


def test_a_mind_quoting_json_in_its_answer_is_prose_but_the_chrome_stays_strict(tmp_path):
    # Found by the delivery observer: a mind explained a bug by quoting a process's JSON argument inline.
    quote = 'The daemon argv carried a JSON object ({"label":"claude","pid":187610}) which is the cause.'
    settled_wake(tmp_path, body=envelope(result=quote))
    for output in (False, True):
        text = view.render(tmp_path, 'genome', now=T0 + 60, output=output)
        assert machine_syntax(text) == []
    chrome = '══ model claude-haiku-5-5 ══\n' + quote + '\nChanges in git during this wake:\n{"label":"claude"}\n'
    flagged = machine_syntax(chrome)
    assert len(flagged) == 1 and 'line 4' in flagged[0]                      # the same snippet outside the answer
    structure = '══ model x ══\nline one\n{\n  "a": 1\n}\n'
    assert len(machine_syntax(structure)) >= 2                                # structure lines are never prose
    prose = '══ model x ══\nrun .venv/bin/python at 1793818396 with {"k": 1} inline\nMade no commits\n'
    assert machine_syntax(prose) == []                                   # a mind may cite commands, times, snippets
    chrome_epoch = '══ model x ══\nanswer\nMade no commits\nsampled 1793818396 via .venv/bin/python\n'
    assert len(machine_syntax(chrome_epoch)) == 1                         # the renderer's own lines may not


def test_file_stem_is_the_dispatch_key_produced_by_the_real_generator(tmp_path):
    # Reviewer concern: file names and dispatch keys might not be the same string. Tie them to wake._key itself.
    from mishe_tauftauf import wake
    from mishe_tauftauf.plant_view_boundary import wake_key
    key = wake._key('genome', 1793818293409683255)
    assert key == 'wake-genome-1793818293409683255'
    assert wake_key(tmp_path / f'{key}.prompt.out.json') == key == wake_key(tmp_path / f'{key}.prompt.out.jsonl')
    assert yielding.snapshot_path(tmp_path, key).name == f'{key}.snapshot.json'
    assert yielding.receipt_path(tmp_path, key).name == f'{key}.yield.json'
    # end to end: the wake the dispatch record says is running is held back, then printed once it settles
    write_json(yielding.snapshot_path(tmp_path, key), {
        'role': 'genome', 'engine': 'claude', 'model': 'claude-haiku-5-5', 'snapshot': {},
    })
    os.utime(yielding.snapshot_path(tmp_path, key), (T0, T0))
    out = tmp_path / f'wakes/{key}.prompt.out.json'
    out.write_text('{"half": "writ')
    dispatch_state(tmp_path, key, 'started')
    held = '\n'.join(view.log_step(tmp_path, 'genome', T0 + 10))
    assert 'writ' not in held and 'wake started' in held
    out.write_text(json.dumps(envelope(result='the settled answer')))
    write_json(yielding.receipt_path(tmp_path, key), {'role': 'genome', 'key': key, 'result': 'changed', 'continue': False, 'settled_at': T0 + 30})
    dispatch_state(tmp_path, key, 'completed')
    assert 'the settled answer' in '\n'.join(view.log_step(tmp_path, 'genome', T0 + 40))


def test_wall_excerpt_and_mail_are_the_minds_prose_but_signal_lines_are_chrome():
    # Found live: the Docs wall cites `.venv/bin/python` in a command; that is prose, not a rendering defect.
    top = '\n'.join([
        'docs — model claude-haiku-5-5 (configured) — view at 22:46Z',
        'Wall (first 5 of 12 lines; the full wall is canonical):',
        '- run `.venv/bin/python -m x` at 1793818396 and read {"a": 1}',
        'Signals RED (1): failed-x (3 min ago)',
        'Next due: 23:00Z (in 14 min) — note',
        'Unread mail for docs: 1',
        '#296500 see .venv/bin/python and 1793818396'])
    assert machine_syntax(top) == []
    leaked = top.replace('Signals RED (1): failed-x (3 min ago)', 'Signals RED (1): source=run:/x/.venv/bin/python observed=1793818396')
    assert len(machine_syntax(leaked)) == 1                               # chrome between the prose blocks is still strict
    dump = top.replace('- run `.venv/bin/python -m x`', '{\n  "a": 1\n}')
    assert len(machine_syntax(dump)) >= 1                                 # a dumped record is flagged even inside the wall


def test_pain_read_of_a_role_shows_the_plant_view_not_the_deleted_renderer_chain(tmp_path):
    # 2026-11-06: `pain read genome --launcher dashboard` printed 'No module named mishe_tauftauf.wall_view' and stale blocks (legacy
    # top-pains launchers); a mind's pane is plant_view, for the dashboard and for `pain read` alike.
    import subprocess, sys
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    home = tmp_path / ".mishe-tauftauf"
    assert subprocess.run([sys.executable, "-m", "mishe_tauftauf", "--home", str(home), "init"], capture_output=True, text=True).returncode == 0
    done = subprocess.run([sys.executable, "-m", "mishe_tauftauf", "--home", str(home), "pain", "read", "genome", "--launcher", "dashboard"],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("genome \u2014 model ") and "wall_view" not in done.stdout + done.stderr and "renderer exit" not in done.stdout
    assert "Wall UNKNOWN" in done.stdout or "Wall (" in done.stdout            # a missing wall is UNKNOWN, never a renderer failure


def test_pain_read_unknown_role_reports_unknown_role_not_a_stale_frame(tmp_path):
    # 2026-12-15: `pain read cadence` (no charter, no top-pains/cadence) printed a stale global
    # HEADLINE plus a missing-renderer frame and exited 1 — indistinguishable from a typo, and the
    # headline borrowed another mind's liveness. An undeclared slug with no live pane renderer now
    # gets the same unknown-role answer as `view`: stderr, exit 2, nothing on stdout.
    import subprocess, sys
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    home = tmp_path / ".mishe-tauftauf"
    assert subprocess.run([sys.executable, "-m", "mishe_tauftauf", "--home", str(home), "init"], capture_output=True, text=True).returncode == 0
    for argv in (["pain", "read", "cadence", "--launcher", "dashboard"], ["pain", "render", "cadence"]):
        done = subprocess.run([sys.executable, "-m", "mishe_tauftauf", "--home", str(home), *argv],
                              capture_output=True, text=True)
        assert done.returncode == 2, (argv, done.returncode, done.stdout, done.stderr)
        assert done.stdout == "", done.stdout
        assert "unknown role 'cadence'" in done.stderr
        assert str(home / "charters" / "cadence.md") in done.stderr and "mishe sync" in done.stderr
        assert "HEADLINE" not in done.stdout + done.stderr


def test_omp_tool_updates_replace_their_own_line_and_bookkeeping_is_quiet(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / "wake.prompt.out.jsonl"
    tool = lambda kind, text: {"type": kind, "toolName": "bash", "result": {"content": [{"type": "text", "text": text}]},
                               "partialResult": {"content": [{"type": "text", "text": text}]}}
    events = [{"type": "turn_start"}, {"type": "message_start"},
              {"type": "tool_execution_start", "toolName": "bash", "args": {"command": "echo hi"}},
              tool("tool_execution_update", "hi"), tool("tool_execution_end", "hi\nhi done"),
              {"type": "turn_end"}]
    out.write_text('\n'.join(json.dumps(e) for e in events) + '\n')
    text = output_text(out)
    assert text.count("[tool output]") == 1 and "hi done" in text
    assert "turn_start" not in text and "message_start" not in text and "turn_end" not in text


def test_omp_interleaved_tool_updates_survive_in_the_running_pane(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text

    def start(call_id, name):
        return {"type": "tool_execution_start", "toolCallId": call_id, "toolName": name}

    def output(call_id, body, *, finished=False):
        kind, key = ("end", "result") if finished else ("update", "partialResult")
        return {"type": f"tool_execution_{kind}", "toolCallId": call_id,
                key: {"content": [{"type": "text", "text": body}]}}

    path = tmp_path / "wake.prompt.out.jsonl"
    events = [
        start("task", "task"),
        output("task", "Task launched", finished=True),
        output("task", "Task running"),
        start("one", "bash"),
        output("one", "First command progress"),
        output("task", "Task running"),
        start("two", "read"),
        output("two", "Other call finished", finished=True),
        output("task", "Task running"),
    ]
    path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
    assert output_text(path).splitlines() == [
        "[tool task] (no arguments)",
        "[tool output] Task launched",
        "[tool output] Task running",
        "[tool bash] (no arguments)",
        "[tool output] First command progress",
        "[tool read] (no arguments)",
        "[tool output] Other call finished",
    ]

    with path.open("a") as handle:
        handle.write(json.dumps(output("one", "First command finished", finished=True)) + "\n")
    assert output_text(path).splitlines()[-3:] == [
        "[tool output] First command finished",
        "[tool read] (no arguments)",
        "[tool output] Other call finished",
    ]


def test_running_wake_shows_a_progress_block_per_bucket(tmp_path):
    import os, time
    from mishe_tauftauf import plant_tape
    root = tmp_path / "wakes"; root.mkdir()
    (root / "wake-x-1.work-start.json").write_text(json.dumps({"role": "x"}))
    (root / "wake-x-1.prompt.out.jsonl").write_text(json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "still working"}}) + '\n')
    old = time.time() - 3 * plant_tape.PROGRESS_SECONDS
    os.utime(root / "wake-x-1.work-start.json", (old, old))
    cursor, text = plant_tape.wakes_step(tmp_path, None)
    assert "RUNNING x" in text and "still working" in text
    cursor2, text2 = plant_tape.wakes_step(tmp_path, cursor)
    assert "RUNNING" not in text2


def test_finished_omp_wake_reads_like_a_claude_wake(tmp_path):
    from mishe_tauftauf import plant_tape
    root = tmp_path / "wakes"; root.mkdir()
    (root / "wake-x-1.work.json").write_text(json.dumps({"role": "x"}))
    (root / "wake-x-1.yield.json").write_text(json.dumps({"role": "x", "result": "changed"}))
    ev = [{"type": "tool_execution_start", "toolName": "bash", "args": {"command": "ls"}},
          {"type": "tool_execution_end", "result": {"content": [{"type": "text", "text": "NOISE"}]}},
          {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Final summary here"}]}},
          {"type": "agent_end"}]
    (root / "wake-x-1.prompt.out.jsonl").write_text('\n'.join(json.dumps(e) for e in ev) + '\n')
    _, text = plant_tape.wakes_step(tmp_path, None)
    assert "Final summary here" in text and "(1 tool calls)" in text and "NOISE" not in text


def test_provider_retry_events_are_read_not_unknown(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_text
    out = tmp_path / "w.prompt.out.jsonl"
    ev = [{"type": "auto_retry_start", "attempt": 1, "errorMessage": "429 limit"},
          {"type": "auto_retry_end", "success": False, "finalError": "429 Go usage limit exceeded\nmore"}]
    out.write_text('\n'.join(json.dumps(e) for e in ev) + '\n')
    text = output_text(out)
    assert "UNKNOWN" not in text and "[provider error] 429 Go usage limit exceeded" in text


def test_running_claude_wake_progress_says_running_not_unknown(tmp_path):
    import os, time
    from mishe_tauftauf import plant_tape
    root = tmp_path / "wakes"; root.mkdir()
    (root / "wake-x-2.work-start.json").write_text(json.dumps({"role": "x"}))
    (root / "wake-x-2.prompt.out.json").write_text('')
    old = time.time() - 3 * plant_tape.PROGRESS_SECONDS
    os.utime(root / "wake-x-2.work-start.json", (old, old))
    _, text = plant_tape.wakes_step(tmp_path, None)
    # The running wake's output must not read UNKNOWN; the header's model field may: no select event yet.
    assert "RUNNING x" in text and "Output UNKNOWN" not in text


def test_stale_unsettled_wake_record_is_not_shown_as_running(tmp_path):
    import os, time
    from mishe_tauftauf import plant_tape
    root = tmp_path / "wakes"; root.mkdir()
    (root / "wake-x-3.work-start.json").write_text(json.dumps({"role": "x"}))
    (root / "wake-x-3.prompt.out.json").write_text('')
    old = time.time() - 3 * plant_tape.PROGRESS_MAX_AGE
    os.utime(root / "wake-x-3.work-start.json", (old, old))
    _, text = plant_tape.wakes_step(tmp_path, None)
    assert "RUNNING" not in text


def test_progress_block_hides_the_retention_preamble(tmp_path):
    import os, time
    from mishe_tauftauf import plant_tape
    root = tmp_path / "wakes"; root.mkdir()
    (root / "wake-x-4.work-start.json").write_text(json.dumps({"role": "x"}))
    big = json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "x" * 2000}}) + '\n'
    (root / "wake-x-4.prompt.out.jsonl").write_text(big * 1200 + json.dumps({"type": "tool_execution_start", "toolName": "bash", "args": {"command": "ls"}}) + '\n')
    old = time.time() - 3 * plant_tape.PROGRESS_SECONDS
    os.utime(root / "wake-x-4.work-start.json", (old, old))
    _, text = plant_tape.wakes_step(tmp_path, None)
    assert "RUNNING x" in text and "[tool bash] ls" in text and "retained tail" not in text and "UNKNOWN leading" not in text


def test_wake_without_a_final_message_shows_the_failure_not_the_stream(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_view
    out = tmp_path / "w.prompt.out.jsonl"
    ev = [{"type": "tool_execution_start", "toolName": "read", "args": {"path": "a.py"}},
          {"type": "tool_execution_end", "result": {"content": [{"type": "text", "text": "SOURCE LISTING\n" * 50}]}},
          {"type": "auto_retry_end", "success": False, "finalError": "usage_limit_reached"},
          {"type": "agent_end"}]
    out.write_text('\n'.join(json.dumps(e) for e in ev) + '\n')
    _, text = output_view(out, final=True)
    assert "SOURCE LISTING" not in text and "usage_limit_reached" in text and "without a final message" in text


def test_progress_shows_words_and_last_call_not_tool_output(tmp_path):
    import os, time
    from mishe_tauftauf import plant_tape
    root = tmp_path / "wakes"; root.mkdir()
    (root / "wake-x-5.work-start.json").write_text(json.dumps({"role": "x"}))
    ev = [{"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Checking the router commit"}]}},
          {"type": "tool_execution_start", "toolName": "bash", "args": {"command": "git show --stat HEAD"}},
          {"type": "tool_execution_end", "result": {"content": [{"type": "text", "text": "Wall time: 0.03 seconds\nNOISE LISTING"}]}}]
    (root / "wake-x-5.prompt.out.jsonl").write_text('\n'.join(json.dumps(e) for e in ev) + '\n')
    old = time.time() - 3 * plant_tape.PROGRESS_SECONDS
    os.utime(root / "wake-x-5.work-start.json", (old, old))
    _, text = plant_tape.wakes_step(tmp_path, None)
    assert "says: Checking the router commit" in text and "last call: [tool bash] git show --stat HEAD" in text
    assert "NOISE LISTING" not in text and "Wall time" not in text


def test_terse_closing_line_is_shown_with_what_came_before(tmp_path):
    from mishe_tauftauf.plant_view_boundary import output_view
    out = tmp_path / "w.prompt.out.jsonl"
    msg = lambda t: {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}}
    out.write_text('\n'.join(json.dumps(e) for e in [msg("Found the stale probe and cleared it, evidence in the wall."), {"type": "tool_execution_start", "toolName": "bash", "args": {"command": "x"}}, msg("Yielded verified."), {"type": "agent_end"}]) + '\n')
    _, text = output_view(out, final=True)
    assert "Found the stale probe" in text and "Yielded verified." in text


def test_a_timed_out_wake_shows_its_last_words_not_the_tool_output_after_them():
    from mishe_tauftauf import plant_view_boundary as b
    text = ("[assistant] I will check the unit.\n[tool bash] ls\n[tool output] file-a\nfile-b\n"
            "[assistant] The pin is behind; deliver next.\n[tool bash] cat x\n[tool output] BIG\nDUMP\nDUMP\n")
    out = b.final_answer(text)
    assert "The pin is behind" in out and "BIG" not in out and "DUMP" not in out
    assert "did not finish" in out
    done = b.final_answer(text + "[agent_end]\n")
    assert "did not finish" not in done and "DUMP" not in done


def test_model_label_comes_from_the_router_ledger_when_the_run_reports_none(tmp_path):
    import json, time
    from mishe_tauftauf import plant_view
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text(
        json.dumps({"event": "select", "role": "health", "key": "omp:longcat-2.5-free:-"}) + "\n" +
        json.dumps({"event": "outcome", "role": "health", "key": "omp:longcat-2.5-free:-", "wake": "wake-health-1", "outcome": "yielded"}) + "\n")
    facts = plant_view._with_routed(tmp_path, None, "wake-health-1", "health", False)
    assert facts["models"] == ["longcat-2.5-free"]
    assert plant_view._with_routed(tmp_path, None, "wake-health-2", "health", False) is None
    assert plant_view._with_routed(tmp_path, None, "wake-health-2", "health", True)["models"] == ["longcat-2.5-free"]
    write_json(yielding.snapshot_path(tmp_path, "wake-health-3"), {
        "role": "health", "engine": "claude", "model": "recorded-model", "routed": False,
    })
    assert plant_view._with_routed(tmp_path, None, "wake-health-3", "health", False)["models"] == ["recorded-model"]


def test_falsy_models_fact_does_not_duplicate_the_routed_keyword(tmp_path):
    import json
    from mishe_tauftauf import plant_view
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text(
        json.dumps({"event": "select", "role": "steward", "key": "omp:longcat-2.5-free:-", "wake": "wake-steward-1"}) + "\n")
    for empty in ([], None):
        facts = plant_view._with_routed(tmp_path, {"models": empty, "text": "hi"}, "wake-steward-1", "steward", False)
        assert facts["models"] == ["longcat-2.5-free"]
        assert facts["text"] == "hi"
        assert facts["routed"] is True


def test_a_running_wake_and_the_top_header_name_the_engine_the_router_selected(tmp_path):
    import json
    from mishe_tauftauf import plant_view
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "routing-ledger.jsonl").write_text(
        json.dumps({"event": "select", "role": "docs", "key": "omp:longcat-2.5-free:-", "wake": "wake-docs-9"}) + "\n")
    assert plant_view._with_routed(tmp_path, None, "wake-docs-9", "docs", False)["models"] == ["longcat-2.5-free"]
    assert plant_view._with_routed(tmp_path, None, None, "docs", True)["models"] == ["longcat-2.5-free"]


def test_wakes_tape_shows_an_unsettled_jsonl_output_as_its_last_words(tmp_path):
    import json
    from mishe_tauftauf import plant_tape
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    key = "wake-docs-1"
    (wakes / f"{key}.work.json").write_text(json.dumps({"role": "docs"}))
    events = [{"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Checking the pin."}]}},
              {"type": "tool_execution_start", "toolName": "bash", "args": {"command": "cat big"}},
              {"type": "tool_execution_end", "toolName": "bash", "result": {"content": [{"type": "text", "text": "DUMP\n" * 300}]}}]
    (wakes / f"{key}.prompt.out.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")
    _, text = plant_tape.wakes_step(tmp_path, None)
    assert "Settlement UNKNOWN" in text
    assert text.count("DUMP") < 5, text[:400]


def test_header_says_what_the_router_ran_not_the_configured_model(tmp_path):
    write_json(tmp_path / 'engines/genome.json', {'engine': 'claude', 'model': 'claude-haiku-5-5'})
    write_json(tmp_path / 'dispatch/genome.json', dict(role='genome', key='wake-genome-9', state='completed', detail='engine exit 0'))
    (tmp_path / 'engine').mkdir()
    (tmp_path / 'engine/routing-ledger.jsonl').write_text(
        json.dumps({'event': 'select', 'key': 'omp:routerai/z-ai/glm-5.3-flash:-', 'role': 'genome', 'wake': 'wake-genome-8'}) + '\n')
    first = view.render(tmp_path, 'genome', now=T0, output=False).splitlines()[0]
    assert 'model routerai/z-ai/glm-5.3-flash' in first and 'claude-haiku' not in first
    (tmp_path / 'engine/routing-ledger.jsonl').write_text('')
    first = view.render(tmp_path, 'genome', now=T0, output=False).splitlines()[0]
    assert 'model claude-haiku-5-5 (configured' in first      # no ledger row: say it is only configured


def test_operator_top_pane_shows_both_conversations_and_how_to_write(tmp_path, monkeypatch):
    mesh = tmp_path / 'mesh'
    mesh.mkdir()
    (mesh / 'voice-in.log').write_text('t1  TEXT  hello from ilya\n', encoding='utf-8')
    (mesh / 'tg-strangers.log').write_text('t2  from=140230022  "please send the phrase lists"\n', encoding='utf-8')
    monkeypatch.setenv('MISHE_HUMAN_DIALOGUE_DIR', str(mesh))
    lines = view._dialogue_block(tmp_path)
    text = '\n'.join(lines)
    assert 'hello from ilya' in text
    assert 'please send the phrase lists' in text and 'tg-strangers.log' in text
    assert 'mesh-tg-roz' in text and 'roz-in.log not readable' in text   # missing log is UNKNOWN


# --- a producer's machine detail in a signal reason must not redden the pane ----------------

def test_readable_detail_keeps_the_words_and_drops_the_dict():
    from mishe_tauftauf.plant_view_boundary import readable_detail
    detail = readable_detail('host-capacity exit=2 guard={"checked_at": 1795175639.5, "state": "FRESH"}', 90)
    assert 'host-capacity exit=2' in detail and 'machine detail omitted' in detail
    assert 'checked_at' not in detail
    assert machine_syntax('Verdict: RED — host-capacity: ' + detail) == []
    assert readable_detail('a plain human cause') == 'a plain human cause'
    assert machine_syntax(readable_detail('{"only": "a dict"}')) == []


def test_a_producer_dict_in_a_signal_reason_cannot_redden_the_pane(tmp_path):
    # 2026-11-20 11:55Z: health's host-capacity reason carried guard={"checked_at": …}
    # and the shared verdict line put it on every role's top and bottom line 1.
    home = tmp_path
    settled_wake(home)
    (home / 'walls').mkdir(exist_ok=True)
    (home / 'walls/genome.md').write_text('# genome\nplain prose\n')
    signal_store.register(home, 'host-capacity', max_age=900, subscribers=['genome'])
    signal_store.observe(home, 'host-capacity', 'RED', now=T0, source='fixture',
                         reason='host-capacity exit=2 guard={"checked_at": 1795175639.5, "state": "FRESH"}')
    top = view.render(home, 'genome', now=T0 + 60)
    assert machine_syntax(top) == [], top
    assert 'host-capacity exit=2' in top and 'machine detail omitted' in top


def test_a_machine_detail_in_a_dispatch_record_cannot_redden_the_wake_line(tmp_path):
    # The "Wake ..." line is renderer chrome, outside the prose exemption, so a
    # structured wake detail must not reach the linter verbatim — the same class
    # of defect as the signal reason fixed on the verdict line.
    home = tmp_path
    settled_wake(home)
    write_json(home / 'dispatch/genome.json',
               dict(role='genome', key='wake-genome-1', state='completed',
                    detail='wake handed off result={"ok": true, "n": 1795175639}'))
    top = view.render(home, 'genome', now=T0 + 60)
    assert machine_syntax(top) == [], top
    assert 'wake handed off result' in top and 'machine detail omitted' in top


def test_structured_wake_failure_points_to_the_retained_dispatch_record(tmp_path):
    settled_wake(tmp_path)
    record = tmp_path / 'dispatch/genome.json'
    write_json(record, dict(role='genome', key='wake-genome-1', state='failed',
                            detail='{"exit_code": 42}'))
    original = record.read_bytes()

    top = view.render(tmp_path, 'genome', now=T0 + 60)

    line = next(line for line in top.splitlines() if line.startswith('Wake FAILED'))
    assert 'dispatch/genome.json' in line, line
    assert machine_syntax(top) == [], top
    assert record.read_bytes() == original


def test_routing_ledger_is_reparsed_only_when_it_changes(tmp_path, monkeypatch):
    # Every pane re-read the 9.8 MB append-only ledger once per wake and once for its header, every
    # poll. A cached answer must still follow an appended line, or a pane shows a stale model.
    from mishe_tauftauf import plant_view_boundary as boundary
    ledger = tmp_path / 'routing-ledger.jsonl'
    body = ''
    def append(wake, model):
        nonlocal body
        body += json.dumps({'key': f'wake:{model}:1', 'event': 'outcome', 'wake': wake}) + '\n'
        ledger.write_text(body)
    append('wake-genome-1', 'model-a')
    reads = []
    original = type(ledger).read_text
    monkeypatch.setattr(type(ledger), 'read_text',
                        lambda self, *a, **k: reads.append(self) or original(self, *a, **k))
    assert boundary.routed_models(ledger)[0]['wake-genome-1'] == 'model-a'
    assert boundary.routed_models(ledger)[0]['wake-genome-1'] == 'model-a'
    assert len(reads) == 1                                    # second call served from the cache
    append('wake-genome-2', 'model-b')                       # a new identity is a new parse
    by_wake, _ = boundary.routed_models(ledger)
    assert by_wake['wake-genome-2'] == 'model-b' and len(reads) == 2


# --- a producer's structured detail must still name its body and cause -----------------------

def test_readable_structured_detail_quotes_a_bodys_problem_before_its_ok_ones():
    # 2026-12-18: household-phones' reason is its whole JSON detail, so readable_detail
    # found a key at character 0 and the verdict line read only "(see the signal ...)".
    from mishe_tauftauf.plant_view_boundary import readable_structured_detail
    detail = ('{"note3": {"status": "ok", "body_app": {"status": "live"}}, '
              '"redmi10": {"status": "stale", "reason": "row 40 h old; reader requires <=2 min", "age_s": 146289.0}}')
    shown = readable_structured_detail(detail, 120)
    assert shown.startswith('redmi10 stale; reason row 40 h old'), shown
    assert 'age_s' not in shown and '146289' not in shown
    assert machine_syntax('Verdict: UNKNOWN — household-phones: ' + shown) == []


def test_readable_structured_detail_falls_back_instead_of_showing_machine_text():
    from mishe_tauftauf.plant_view_boundary import readable_structured_detail
    assert readable_structured_detail('{"age_s": 12, "t": 1797594635.3}') == '(see the signal for machine detail)'
    assert readable_structured_detail('[1, 2, 3]') == '(see the signal for machine detail)'
    assert readable_structured_detail('a plain human cause') == 'a plain human cause'
    assert readable_structured_detail('not json {') == 'not json {'


def test_readable_structured_detail_drops_ok_statuses_beside_a_problem():
    # 2026-12-18: at the verdict's 90-char budget the phones detail ended "…; live; ok",
    # naming the healthy Note3 body app where the reader needed the stale cause.
    from mishe_tauftauf.plant_view_boundary import readable_structured_detail
    detail = ('{"note3": {"status": "ok", "body_app": {"status": "live"}}, '
              '"redmi10": {"status": "stale", "reason": "row 46 h old"}}')
    assert readable_structured_detail(detail, 300) == 'redmi10 stale; reason row 46 h old'
    # An ok status alone is still all there is to say.
    assert readable_structured_detail('{"note3": {"status": "ok", "body_app": {"status": "live"}}}') == 'live; ok'


def test_verdict_keeps_the_cause_a_person_needs_before_the_excerpt(tmp_path):
    # 2026-12-18 live: the 90-char detail cut the verdict at "(46.2 h ago; row 46 h old … [excerpt]",
    # dropping "reader requires <=2 min". The line budget (2 x LINE) must carry that clause.
    from mishe_tauftauf.plant_view_boundary import machine_syntax
    home = tmp_path
    signal_store.register(home, 'household-phones', max_age=900, subscribers=['senses'])
    # A never-observed signal reads "no readable observation", so the fixture goes GREEN then
    # UNKNOWN, the live shape: an UNKNOWN reading has no freshness stamp of its own.
    signal_store.observe(home, 'household-phones', 'GREEN', now=T0, source='fixture')
    signal_store.observe_unknown(home, 'household-phones', now=T0 + 60, source='fixture', reason=json.dumps({
        'note3': {'status': 'ok', 'body_app': {'status': 'live'}},
        'redmi10': {'status': 'stale',
                    'reason': ('Redmi10 phone last sent a row at 19:06:01Z (46.2 h ago; row 46 h old, '
                               'reader requires <=2 min, stale beyond 15 min)')}}))
    line = view._verdict(home, 'senses', T0 + 120)
    assert 'reader requires <=2 min' in line, line
    assert 'live; ok' not in line and 'excerpt' not in line, line
    assert len(line) <= 2 * view.LINE and machine_syntax(line) == [], line


def test_verdict_truncates_a_long_cause_with_the_details_own_marker(tmp_path):
    # A cause longer than the room left after the prefix must end with the detail's marker,
    # never a mid-word slice from cut(): "… row 46 h old, reader req…" hides what was left out.
    home = tmp_path
    signal_store.register(home, 'household-phones', max_age=900, subscribers=['senses'])
    signal_store.observe(home, 'household-phones', 'GREEN', now=T0, source='fixture')
    signal_store.observe_unknown(home, 'household-phones', now=T0 + 60, source='fixture', reason=json.dumps({
        'redmi10': {'status': 'stale',
                    'reason': 'Redmi10 phone last sent a row at 19:06:01Z (46.2 h ago; row 46 h old, '
                              'reader requires <=2 min, stale beyond 15 min); ' + 'x' * 300}}))
    line = view._verdict(home, 'senses', T0 + 120)
    assert len(line) <= 2 * view.LINE, line
    assert '[excerpt]' in line or line.endswith('…'), line
    # A mid-word slice would cut inside the padding with no marker at all.
    assert not line.rstrip('…').endswith('x'), line

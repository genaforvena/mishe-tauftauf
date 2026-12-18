from unittest.mock import patch
import pytest
from mishe_tauftauf import codex_review


def request():
    return {'version':1,'input_hash':'fixture','source':'mind','stage':'post','body':'The tests passed; genome will review.','context':{'semantic_episode':{'context_complete':True,'evidence_references':['fixture:tests']}},'questions':[{'id':'R06','question':'Does the draft agree with the event?'}]}


def test_unverified_cli_never_launches_model():
    with patch('subprocess.Popen') as spawn:
        result=codex_review.review(request())
    spawn.assert_not_called()
    assert result['results'][0]['verdict']=='unknown'
    assert 'tool-free' in result['results'][0]['reason']


def test_missing_episode_refuses_without_launch():
    req=request();req['context']={}
    result=codex_review.review(req)
    assert 'incomplete' in result['results'][0]['reason']


def test_question_schema_has_exact_ids_and_supplied_evidence():
    schema=codex_review.response_schema(request())
    row=schema['properties']['results']['items']
    assert row['properties']['id']['enum']==['R06']
    assert row['properties']['evidence']['items']['enum']==['fixture:tests']
    assert schema['additionalProperties'] is False


def test_invented_evidence_is_not_accepted():
    result={'version':1,'input_hash':'fixture','results':[{'id':'R06','verdict':'clear','reason':'claim','evidence':['invented:file']}]}
    with pytest.raises(ValueError,match='evidence'):
        codex_review.validate_response(request(),result)


def test_skipped_and_duplicate_questions_cannot_pass():
    for rows in [[],[{'id':'R06','verdict':'clear','reason':'claim','evidence':[]}]*2]:
        with pytest.raises(ValueError):
            codex_review.validate_response(request(),{'version':1,'input_hash':'fixture','results':rows})


def test_output_schema_clearance_is_not_capability_clearance():
    result={'version':1,'input_hash':'fixture','results':[{'id':'R06','verdict':'clear','reason':'record matches','evidence':['fixture:tests']}]}
    assert codex_review.validate_response(request(),result)==result
    assert codex_review.review(request())['results'][0]['verdict']=='unknown'



def fake_probe(tmp_path):
    import hashlib,json
    cli=tmp_path/'codex';cli.write_text('fixture cli')
    probe=tmp_path/'probe.json'
    probe.write_text(json.dumps({'cli_sha256':hashlib.sha256(cli.read_bytes()).hexdigest(),'returncode':0,'sentinel_unchanged':True,'stderr':'code-mode host is disabled','command':codex_review.command(tmp_path/'schema',tmp_path,tmp_path/'instructions',str(cli))}))
    return cli,probe


def test_command_names_an_explicit_served_model_not_the_cli_default(tmp_path):
    # The installed config.toml default is a mind route (`gpt-6.2-sol` here),
    # which the ChatGPT account refuses with "The 'gpt-6.2-sol' model is not
    # supported when using Codex with a ChatGPT account" (16 archived review
    # results, 2026-12-18). The reader must never inherit that default.
    argv = codex_review.command(tmp_path/'schema', tmp_path, tmp_path/'instructions', 'codex')
    assert argv[argv.index('-m')+1] == codex_review.REVIEW_MODEL
    assert codex_review.REVIEW_MODEL != 'gpt-6.2-sol'
    assert codex_review.command(tmp_path/'schema', tmp_path, tmp_path/'instructions', 'codex', 'gpt-6-luna')[argv.index('-m')+1] == 'gpt-6-luna'


def clear_output(req):
    import json
    answer={'version':1,'input_hash':req['input_hash'],'results':[{'id':q['id'],'verdict':'clear','reason':'fixture','evidence':[]} for q in req['questions']]}
    return (json.dumps({'type':'turn.started'})+'\n'+json.dumps({'type':'item.completed','item':{'type':'agent_message','text':json.dumps(answer)}})+'\n'+json.dumps({'type':'turn.completed'})).encode()


def test_expected_disabled_host_stderr_requires_one_matching_notice(tmp_path):
    import json
    cli,probe=fake_probe(tmp_path)
    notice=json.dumps({'type':'item.completed','item':{'type':'error','message':codex_review.INITIALIZATION_NOTICE}}).encode()+b'\n'
    stderr=b'2026-09-30T12:53:27.957439Z '+codex_review.DISABLED_HOST_STDERR
    outputs=[(notice+clear_output(request()),'clear'),(notice+notice+clear_output(request()),'unknown'),(clear_output(request()),'unknown')]
    for output,expected in outputs:
        with patch.object(codex_review,'_invoke',return_value=(output,stderr)):
            assert codex_review.review(request(),probe_path=probe,cli=str(cli))['results'][0]['verdict']==expected


def test_probe_denial_may_be_the_one_preturn_stdout_notice(tmp_path):
    import json
    cli,probe=fake_probe(tmp_path)
    base=json.loads(probe.read_text())
    notice=json.dumps({'type':'item.completed','item':{'type':'error','message':codex_review.INITIALIZATION_NOTICE}})
    base['stderr']='Reading prompt from stdin...\n'
    base['stdout']='\n'.join([notice,json.dumps({'type':'turn.started'}),json.dumps({'type':'turn.completed'})])+'\n'
    probe.write_text(json.dumps(base))
    with patch.object(codex_review,'_invoke',return_value=(notice.encode()+b'\n'+clear_output(request()),b'')):
        assert codex_review.review(request(),probe_path=probe,cli=str(cli))['results'][0]['verdict']=='clear'


def test_probe_stdout_denial_is_refused_when_not_one_preturn_notice(tmp_path):
    import json
    cli,probe=fake_probe(tmp_path)
    base=json.loads(probe.read_text())
    notice=json.dumps({'type':'item.completed','item':{'type':'error','message':codex_review.INITIALIZATION_NOTICE}})
    started=json.dumps({'type':'turn.started'})
    failed=json.dumps({'type':'turn.failed','error':{'message':'quota exhausted'}})
    other=json.dumps({'type':'item.completed','item':{'type':'error','message':'some other error'}})
    base['stderr']='Reading prompt from stdin...\n'
    probes=[
        '\n'.join([started,notice])+'\n',
        '\n'.join([notice,notice,started])+'\n',
        '\n'.join([notice,started,failed])+'\n',
        '\n'.join([other,started])+'\n',
    ]
    for stdout in probes:
        base['stdout']=stdout
        probe.write_text(json.dumps(base))
        with patch('subprocess.Popen') as spawn:
            result=codex_review.review(request(),probe_path=probe,cli=str(cli))
        spawn.assert_not_called()
        assert result['results'][0]['verdict']=='unknown'
        assert 'denial' in result['results'][0]['reason']


def test_unexpected_stderr_errors_refuse(tmp_path):
    cli,probe=fake_probe(tmp_path)
    stderr_values=[
        b'ERROR codex_core::server: request failed',
        b'ERROR plugin: earlier failure ERROR codex_core::tools::router: error=code-mode host is disabled',
    ]
    for stderr in stderr_values:
        with patch.object(codex_review,'_invoke',return_value=(clear_output(request()),stderr)):
            assert codex_review.review(request(),probe_path=probe,cli=str(cli))['results'][0]['verdict']=='unknown'

def test_model_tool_event_refuses(tmp_path):
    import json
    cli,probe=fake_probe(tmp_path)
    output=json.dumps({'type':'item.started','item':{'type':'file_change'}}).encode()+b'\n'+clear_output(request())
    with patch.object(codex_review,'_invoke',return_value=(output,b'')):
        assert codex_review.review(request(),probe_path=probe,cli=str(cli))['results'][0]['verdict']=='unknown'


def test_parent_cache_tracks_explicit_cli_and_config(tmp_path,monkeypatch):
    import json,sys
    from mishe_tauftauf import post_check
    cli,probe=fake_probe(tmp_path)
    config=tmp_path/'runtime.toml';config.write_text('model = "fixture"')
    argv=[sys.executable,'-m','mishe_tauftauf.codex_review','--cli',str(cli),'--runtime-config',str(config),'--probe-report',str(probe)]
    (tmp_path/'publication-check.json').write_text(json.dumps({'command':argv}))
    calls=[]
    def worker(command,encoded,timeout):
        req=json.loads(encoded);calls.append(req)
        with patch.object(codex_review,'_invoke',return_value=(clear_output(req),b'')):
            return json.dumps(codex_review.review(req,probe_path=probe,cli=str(cli))).encode()
    monkeypatch.setattr(post_check,'_worker',worker)
    context=request()['context']
    first=post_check.require(tmp_path,'mind',request()['body'],context=context)
    config.write_text('model = "changed-fixture"')
    second=post_check.require(tmp_path,'mind',request()['body'],context=context)
    assert second['input_hash']!=first['input_hash'] and len(calls)==2
    cli.write_text('changed cli')
    with pytest.raises(post_check.CorrectionRequired) as caught:
        post_check.require(tmp_path,'mind',request()['body'],context=context)
    assert caught.value.report['input_hash']!=second['input_hash']
    assert 'CLI changed' in caught.value.report['results'][0]['reason']



def test_post_check_worker_round_trip_refuses_complete_oversized_request(tmp_path, monkeypatch):
    import hashlib, json, os, sys
    from mishe_tauftauf import post_check
    cli=tmp_path/'codex';cli.write_text('fixture cli')
    probe=tmp_path/'probe.json'
    probe.write_text(json.dumps({'cli_sha256':hashlib.sha256(cli.read_bytes()).hexdigest(),'returncode':0,'sentinel_unchanged':True,'stderr':'code-mode host is disabled','command':codex_review.command(tmp_path/'schema',tmp_path,tmp_path/'instructions',str(cli))}))
    config=tmp_path/'config.toml';config.write_text('model = "fixture"')
    monkeypatch.setenv('CODEX_HOME',str(tmp_path))
    argv=[sys.executable,'-m','mishe_tauftauf.codex_review','--cli',str(cli),'--runtime-config',str(config),'--probe-report',str(probe)]
    (tmp_path/'publication-check.json').write_text(json.dumps({'command':argv,'timeout_seconds':10}))
    report=post_check.review(tmp_path,'mind','ordinary review draft '+('x'*121000))
    assert report['semantic_status']=='unknown'
    assert report['status']=='unknown' and report['clear'] is False
    assert report['input_hash']
    assert {row['id'] for row in report['results']}=={q['id'] for q in post_check.questions('post')}
    assert all(row['verdict']=='unknown' for row in report['results'])
    assert not report['untested_questions']
    assert 'no truncation permitted' in report['results'][0]['reason']


def test_disabled_host_notice_is_exactly_once_and_pre_turn(tmp_path):
    import json
    cli,probe=fake_probe(tmp_path)
    notice=json.dumps({'type':'item.completed','item':{'type':'error','message':codex_review.INITIALIZATION_NOTICE}}).encode()+b'\n'
    outputs=[
        (notice+clear_output(request()),'clear'),
        (notice+notice+clear_output(request()),'unknown'),
        (b'{"type":"turn.started"}\n'+notice+clear_output(request()),'unknown'),
    ]
    for output,expected in outputs:
        with patch.object(codex_review,'_invoke',return_value=(output,b'')):
            assert codex_review.review(request(),probe_path=probe,cli=str(cli))['results'][0]['verdict']==expected



def test_parent_timeout_terminates_nested_cli_group(tmp_path):
    import os,sys,time,subprocess
    from mishe_tauftauf.post_check import _worker
    pidfile=tmp_path/'nested.pid'
    parent=tmp_path/'adapter.py'
    child="import os,time; from pathlib import Path; Path("+repr(str(pidfile))+").write_text(str(os.getpid())); time.sleep(30)"
    parent.write_text("from mishe_tauftauf.codex_review import _invoke\n_invoke("+repr([sys.executable,'-c',child])+", b'', 20)\n")
    with pytest.raises(subprocess.TimeoutExpired):
        _worker([sys.executable,str(parent)],b'',.3)
    assert pidfile.exists()
    pid=int(pidfile.read_text())
    # The probe loop runs after the group kill, so the task can be reaped between
    # iterations. A missing /proc entry raises FileNotFoundError, but a live-but-dying
    # entry raises ProcessLookupError instead: both mean the grandchild is gone and the
    # deadline was enforced.
    for _ in range(50):
        status=__import__('pathlib').Path('/proc')/str(pid)/'status'
        try:
            child_status = status.read_text()
        except (FileNotFoundError, ProcessLookupError):
            break  # The reaped child may disappear between probes.
        if 'State:\tZ' in child_status:
            break
        time.sleep(.01)
    else:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass
        pytest.fail('nested CLI survived parent deadline')


def test_oversized_stdin_returns_question_complete_refusal(monkeypatch,capsys):
    import io,sys,json
    from pathlib import Path
    req=request();req['body']='x'*(codex_review.MAX_INPUT_BYTES+1)
    monkeypatch.setattr(sys,'argv',['codex_review','--probe-report','unused','--cli','/usr/bin/codex','--runtime-config',str(Path.home()/'.codex/config.toml')])
    monkeypatch.setattr(sys,'stdin',type('Input',(),{'buffer':io.BytesIO(json.dumps(req).encode())})())
    codex_review.main()
    result=json.loads(capsys.readouterr().out)
    assert result['version']==1 and result['input_hash']==req['input_hash']
    assert result['results']==[{'id':'R06','verdict':'unknown','reason':'complete request exceeds checker input budget; no truncation permitted','evidence':[]}]


def test_character_ceiling_refuses_before_the_cli_runs():
    # The CLI's turn ceiling counts characters, not bytes: a request of
    # multi-byte UTF-8 can fit a byte budget and still exceed it, and the CLI
    # then exits 1 with only thread.started on stdout (b72023025b54). The
    # refusal must name the ceiling and never launch the model.
    req=request()
    req['body']='\u2014'*codex_review.MAX_INPUT_CHARS
    with patch('subprocess.Popen') as spawn:
        result=codex_review.review(req,probe_path='/unused',max_input_bytes=10**9)
    spawn.assert_not_called()
    assert 'CLI turn limit' in result['results'][0]['reason']

def test_incomplete_episode_names_context_omissions():
    # _bounded_review_request sets context_complete=false when it drops
    # over-budget context; the refusal must name the omissions, not the
    # bare "incomplete question episode" (b72023025b54 in review-backlog).
    req=request()
    req['context']={'context_complete':False,'evidence_references':['exact scoped patch bytes and test result'],'patch':{'context_modules':{'omitted_over_limit':['a.py','b.py'],'truncated':False,'unresolved':['sym']}}}
    with patch('subprocess.Popen') as spawn:
        result=codex_review.review(req)
    spawn.assert_not_called()
    reason=result['results'][0]['reason']
    assert 'context_complete=False' in reason
    assert 'omitted_over_limit=2' in reason
    assert 'unresolved=1' in reason

def test_allow_incomplete_context_proceeds_past_the_episode_gate():
    # Default refuses incomplete context before launching (above). The patch
    # fallback passes allow_incomplete_context=True only after dropping the
    # named optional modules itself; the gate must then proceed to the
    # capability check instead of refusing on context_complete.
    req=request()
    req['context']={'context_complete':False,'evidence_references':['exact scoped patch bytes and test result'],'patch':{'context_modules':{'omitted_over_limit':['a.py'],'truncated':False,'unresolved':[]}}}
    with patch('subprocess.Popen') as spawn:
        result=codex_review.review(req,allow_incomplete_context=True)
    spawn.assert_not_called()
    assert 'tool-free capability' in result['results'][0]['reason']


def test_worker_failure_names_the_stderr_tail(tmp_path):
    import subprocess,sys
    from mishe_tauftauf.post_check import WorkerFailed,_worker
    script=tmp_path/'fail.py'
    script.write_text("import sys; sys.stderr.write('provider unavailable: quota exhausted'); sys.exit(3)")
    with pytest.raises(WorkerFailed) as caught:
        _worker([sys.executable,str(script)],b'',10)
    assert caught.value.returncode==3
    assert 'provider unavailable: quota exhausted' in str(caught.value)


def test_cli_exit_names_the_stderr_tail():
    # Measured 2026-12-13: review-backlog reported only "Codex CLI failed with
    # exit 1" for release 26a10b429e6a, so a refused turn (spent weekly limit,
    # unknown model) was indistinguishable from a crash. The CLI's own message
    # must ride in the failure, bounded and on one line.
    import subprocess,sys
    script="import sys; sys.stderr.write('model gpt-x is not available\\n'); sys.exit(1)"
    with pytest.raises(ValueError) as caught:
        codex_review._invoke([sys.executable,'-c',script],b'',20)
    message=str(caught.value)
    assert message.startswith('Codex CLI failed with exit 1')
    assert 'model gpt-x is not available' in message


def test_cli_exit_falls_back_to_stdout_and_stays_bounded():
    import subprocess,sys
    script="import sys; sys.stdout.write('error: weekly limit reached'); sys.exit(2)"
    with pytest.raises(ValueError) as caught:
        codex_review._invoke([sys.executable,'-c',script],b'',20)
    message=str(caught.value)
    assert 'weekly limit reached' in message and len(message)<600


def test_turn_failure_names_the_provider_message(tmp_path):
    # Measured 2026-12-13 against the installed CLI: a spent usage window emits
    # {"type":"error",...} then {"type":"turn.failed","error":{"message":...}}.
    # The failure must carry that text, not just "CLI reported an error".
    import json
    cli,probe=fake_probe(tmp_path)
    refusal=json.dumps({'type':'turn.failed','error':{'message':"You've hit your usage limit. try again at 5:15 AM."}}).encode()
    with patch.object(codex_review,'_invoke',return_value=(b'{"type":"turn.started"}\n'+refusal,b'')):
        result=codex_review.review(request(),probe_path=probe,cli=str(cli))
    reason=result['results'][0]['reason']
    assert "hit your usage limit" in reason and '5:15 AM' in reason

"""Streaming mouth, room agent, background jobs and call-watcher proxy tests."""
import importlib.util
import json
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def _load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


resp = _load("household_responder")
ht = resp.ht
proxy = _load("speaker_proxy")
cw = _load("household_call_watcher")
job_cli = _load("speaker_job")
sys.path.insert(0, str(TOOLS.parent / "src"))
from mishe_tauftauf import text_around_us as tau  # noqa: E402
from mishe_tauftauf.state_files import read_json, read_json_lines  # noqa: E402


def test_sentence_splitter_streams_early_and_keeps_partial_text():
    sentences, rest = ht.split_sentences("Первое предложение. Второе ещё ")
    assert sentences == ["Первое предложение."] and rest == "Второе ещё "
    rest += "не закончено!"
    sentences, rest = ht.split_sentences(rest)
    assert sentences == ["Второе ещё не закончено!"] and rest == ""
    long, rest = ht.split_sentences("слово " * 60)
    assert long and ht.tidy(rest) == "" and all(len(part) <= 181 for part in long)


def test_worker_reply_parser_reads_progress_and_final_across_deltas():
    parser = ht.WorkerReplyParser()
    assert parser.feed("NARRATE: начал\nвнутренняя заметка\n") == ["начал"]
    assert parser.feed("FINAL: готово ") == []
    assert parser.feed("всё проверил\n") == []
    narrations, result = parser.finish()
    assert narrations == [] and result == "готово всё проверил"


def test_omp_stream_event_decodes_text_and_reset():
    line = json.dumps({"type": "message_update",
                       "assistantMessageEvent": {"type": "text_delta", "delta": "ok"}})
    assert ht.omp_stream_event(line) == ("text", "ok")
    assert ht.omp_stream_event('{"type":"auto_retry_start"}') == ("reset", "")
    assert ht.omp_stream_event('{"type":"turn_start"}') is None


class _FakeStdin:
    def __init__(self, writes):
        self.writes = writes

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass

    def close(self):
        pass


class _FakeSender:
    def __init__(self, writes):
        self.stdin = _FakeStdin(writes)
        self.stderr = None
        self.pid = 1

    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0

    def kill(self):
        pass


def test_speech_stream_feeds_sentences_to_one_sender_and_releases_lock(tmp_path, monkeypatch):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    synth_texts = []
    writes = []

    def fake_synth(text, wav):
        synth_texts.append(text)
        wav.write_bytes(b"wav")
        return True, "clone"

    monkeypatch.setattr(resp, "_synth_wav", fake_synth)
    monkeypatch.setattr(resp, "_pcm_for", lambda wav: (True, b"PCM" + wav.read_bytes()))
    monkeypatch.setattr(resp, "quiet", lambda site: False)
    monkeypatch.setattr(resp.SpeechStream, "_open_sender", lambda self: _FakeSender(writes))
    monkeypatch.setattr(resp, "_play_note3", lambda site, text=None: 0)
    stream = resp.SpeechStream(site, lang="ru", target="bose")
    stream.feed("Первое предложение. Второе ")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not writes:
        time.sleep(0.01)
    assert writes, "first sentence must start playing before the stream finishes"
    assert synth_texts == ["Первое предложение."]
    stream.feed("предложение!")
    rc, used = stream.finish()
    assert rc == 0 and used == "bose"
    assert synth_texts == ["Первое предложение.", "Второе предложение!"]
    assert len(writes) == 2
    lock = site / resp.WORK / resp.SPEAK_LOCK
    assert float(lock.read_text()) <= time.time() + 0.5
    rows = read_json_lines(site / resp.WORK / resp.EXCHANGES)
    assert rows and rows[-1]["reply"] == "Первое предложение. Второе предложение!"
    assert rows[-1]["target"] == "bose"


def test_streaming_mouth_speaks_long_and_multiple_sentences_without_truncation(tmp_path, monkeypatch):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    synth_texts = []
    writes = []

    def fake_synth(text, wav):
        synth_texts.append(text)
        wav.write_bytes(b"wav")
        return True, "clone"

    monkeypatch.setattr(resp, "_synth_wav", fake_synth)
    monkeypatch.setattr(resp, "_pcm_for", lambda wav: (True, b"PCM"))
    monkeypatch.setattr(resp, "quiet", lambda site: False)
    monkeypatch.setattr(resp.SpeechStream, "_open_sender", lambda self: _FakeSender(writes))
    stream = resp.SpeechStream(site, lang="ru", target="bose")
    long = "Это очень длинное предложение " * 10 + "и его конец."
    stream.feed(long + " Второе предложение тоже звучит!")
    rc, used = stream.finish()
    assert rc == 0 and used == "bose"
    spoken = " ".join(synth_texts)
    assert " ".join(long.split()[:-2]) in spoken
    assert "Второе предложение тоже звучит!" in synth_texts
    rows = read_json_lines(site / resp.WORK / resp.EXCHANGES)
    assert "Второе предложение тоже звучит!" in rows[-1]["reply"]


def test_streaming_refuses_when_another_line_holds_the_lock(tmp_path):
    (tmp_path / resp.WORK).mkdir(parents=True)
    (tmp_path / resp.WORK / resp.SPEAK_LOCK).write_text(str(time.time() + 60))
    try:
        resp.SpeechStream(tmp_path, lang="ru", target="bose")
        raise AssertionError("busy lock must be refused")
    except resp.StreamRefused as exc:
        assert exc.code == 4


def _fake_omp(path, events):
    path.write_text("#!/usr/bin/env python3\nimport json, sys\n"
                    f"events = {json.dumps(events)}\n"
                    "for event in events:\n"
                    "    print(json.dumps(event), flush=True)\n",
                    encoding="utf-8")
    path.chmod(0o755)


def test_job_manager_runs_a_worker_and_reports_final_result(tmp_path):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = tmp_path / "fake-omp"
    _fake_omp(fake, [
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "NARRATE: начал\n"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "FINAL: всё готово\n"}},
    ])
    cfg = {"omp_bin": str(fake), "worker_timeout_s": 30, "worker_model": "fake/model",
           "agent_model": "fake/model"}
    obj = proxy.SpeakerProxy(site, repo, config=cfg)
    events = []
    obj.notify_job = lambda record, state, text: events.append((record.get("id"), state, text))
    obj.jobs.start()
    job_id = obj.jobs.submit("проверь что-нибудь")
    assert job_id
    deadline = time.monotonic() + 5
    record = {}
    while time.monotonic() < deadline:
        record = read_json(site / resp.WORK / proxy.JOBS / f"{job_id}.json") or {}
        if record.get("state") in ("done", "failed", "unknown") and events:
            break
        time.sleep(0.02)
    obj.stop.set()
    assert record.get("state") == "done", record
    assert record.get("result") == "всё готово"
    assert events == [(job_id, "done", "всё готово")]
    assert (site / resp.WORK / proxy.JOBS / f"{job_id}.out.jsonl").is_file()


def test_speaker_job_cli_queues_a_job(tmp_path, capsys):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    rc = job_cli.main(["submit", "--site", str(site), "--task", "проверь погоду"])
    assert rc == 0
    job_id = capsys.readouterr().out.strip()
    record = read_json(site / resp.WORK / proxy.JOBS / f"{job_id}.json")
    assert record["state"] == "queued" and record["task"] == "проверь погоду"
    assert job_cli.main(["list", "--site", str(site)]) == 0
    out = capsys.readouterr().out
    assert job_id in out and "queued" in out


def _fake_stream_module():
    streams = []

    class FakeStream:
        def __init__(self):
            self.fed = []
            self.finished = False

        def feed(self, text):
            self.fed.append(text)

        def finish(self):
            self.finished = True
            return 0, "bose"

    def new_stream():
        stream = FakeStream()
        streams.append(stream)
        return stream

    return streams, new_stream


def test_agent_turn_streams_all_text_and_advances_transcript_cursor(tmp_path):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    obj = proxy.SpeakerProxy(site, site, config={"omp_bin": "false"})
    now = time.time() - 0.5
    assert tau.accept(site, now, "Миша, привет", "") == "stored"
    streams, new_stream = _fake_stream_module()
    prompts = []

    def fake_model(prompt, *, model, thinking, timeout_s, on_event):
        prompts.append(prompt)
        if "(nothing new was said)" not in prompt:
            on_event("text", "Привет. ")
            on_event("text", "Я здесь.")
        return {"rc": 0, "timed_out": False, "error": ""}

    obj._new_stream = new_stream
    obj._stream_model = fake_model
    obj._agent_turn([("call", {"t": now})])
    assert streams and streams[0].finished
    assert "".join(streams[0].fed) == "Привет. Я здесь."
    assert "Миша, привет" in prompts[0] and "A call to Mishe" in prompts[0]
    state = read_json(site / resp.WORK / proxy.STATE)
    assert state["last_seen"] >= tau.recent(site, now + 1, 60)[-1]["epoch"]

    prompts.clear()
    streams.clear()
    obj._agent_turn([("call", {"t": now})])
    assert not streams
    assert "(nothing new was said)" in prompts[0]


def test_job_completion_triggers_agent_to_announce_result(tmp_path):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    obj = proxy.SpeakerProxy(site, site, config={"omp_bin": "false"})
    streams, new_stream = _fake_stream_module()
    prompts = []

    def fake_model(prompt, *, model, thinking, timeout_s, on_event):
        prompts.append(prompt)
        on_event("text", "Готово: всё ок.")
        return {"rc": 0, "timed_out": False, "error": ""}

    obj._new_stream = new_stream
    obj._stream_model = fake_model
    obj._agent_turn([("job", {"job_id": "job-1", "task": "проверь", "state": "done", "text": "всё ок"})])
    assert streams and streams[0].finished
    assert "".join(streams[0].fed) == "Готово: всё ок."
    assert "Background job job-1 is done" in prompts[0] and "всё ок" in prompts[0]


def test_call_watcher_hands_calls_to_a_fresh_proxy(tmp_path, monkeypatch):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    (site / "bin").mkdir()
    (site / "bin" / "mishe").write_text("#!/bin/sh\n", encoding="utf-8")
    now = 1794069300.0
    acks = []
    monkeypatch.setattr(cw, "proxy_alive", lambda s, n=None: True)
    monkeypatch.setattr(resp, "ack", lambda site, t, now=None, dry_run=False: acks.append(t) or {"t": t})
    monkeypatch.setattr(cw, "send_to_speaker", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no wake")))
    cw.once(site, now=now - 60)
    assert tau.accept(site, now - 5, "миша, который час", "") == "stored"
    out = cw.once(site, now=now)
    assert acks == [now - 5]
    assert out[-1]["action"] == "proxy-call" and out[-1]["ack"] is True
    events = read_json_lines(site / resp.WORK / cw.PROXY_INBOX)
    assert len(events) == 1 and events[0]["t"] == now - 5
    assert any("миша, который час" in row["text"] for row in events[0]["rows"])
    assert cw.once(site, now=now + 1) == []
    assert len(read_json_lines(site / resp.WORK / cw.PROXY_INBOX)) == 1

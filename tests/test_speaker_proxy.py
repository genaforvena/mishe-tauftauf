"""Streaming mouth, room-voice parser and background-worker proxy tests."""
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


def test_proxy_reply_parser_handles_say_job_and_plain_text_across_deltas():
    parser = ht.ProxyReplyParser()
    speech, jobs = parser.feed("SAY: При")
    assert speech == "При" and jobs == []
    speech, jobs = parser.feed("вет. \nJOB: проверить ")
    assert speech == "вет.  " and jobs == []
    speech, jobs = parser.feed("погоду\n")
    assert speech == "" and jobs == ["проверить погоду"]
    speech, jobs = parser.finish()
    assert speech == "" and jobs == []
    plain = ht.ProxyReplyParser()
    speech, jobs = plain.feed("Просто ответ без префикса.")
    assert speech == "Просто ответ без префикса." and jobs == []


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


def test_streaming_mouth_enforces_sentence_and_character_limits(tmp_path, monkeypatch):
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
    stream = resp.SpeechStream(site, lang="ru", target="bose", max_chars=30, max_sentences=1)
    stream.feed("Первое длинное предложение, которое следует обрезать. Второе не говорить!")
    rc, used = stream.finish()
    assert rc == 0 and used == "bose"
    assert len(synth_texts) == 1 and len(synth_texts[0]) <= 31
    rows = read_json_lines(site / resp.WORK / resp.EXCHANGES)
    assert rows[-1]["reply"] == synth_texts[0]
    assert "Второе" not in rows[-1]["reply"]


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


def test_job_manager_runs_a_worker_and_emits_narration_events(tmp_path):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = tmp_path / "fake-omp"
    _fake_omp(fake, [
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "NARRATE: начал\n"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "FINAL: всё готово\n"}},
    ])
    cfg = {"omp_bin": str(fake), "worker_timeout_s": 30, "narrate_progress_s": 0,
           "progress_min_age_s": 0, "worker_model": "fake/model", "proxy_model": "fake/model"}
    obj = proxy.SpeakerProxy(site, repo, config=cfg)
    events = []
    obj.enqueue_narration = lambda record, kind, text: events.append((record.get("id"), kind, text))
    obj.jobs.start()
    job_id = obj.jobs.submit("проверь что-нибудь")
    assert job_id
    deadline = time.monotonic() + 5
    record = {}
    while time.monotonic() < deadline:
        record = read_json(site / resp.WORK / proxy.JOBS / f"{job_id}.json") or {}
        if record.get("state") in ("done", "failed", "unknown"):
            break
        time.sleep(0.02)
    obj.stop.set()
    assert record.get("state") == "done", record
    assert record.get("result") == "всё готово"
    assert [e[1] for e in events] == ["progress", "done"]
    assert events[0][2] == "начал" and events[1][2] == "всё готово"
    assert (site / resp.WORK / proxy.JOBS / f"{job_id}.out.jsonl").is_file()


def test_call_handler_streams_speech_and_submits_job(tmp_path):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    obj = proxy.SpeakerProxy(site, site, config={"omp_bin": "false"})
    streams = []
    submitted = []

    class FakeStream:
        def __init__(self):
            self.fed = []
            self.finished = False

        def feed(self, text):
            self.fed.append(text)

        def finish(self):
            self.finished = True
            return 0, "bose"

    def new_stream(**_kw):
        stream = FakeStream()
        streams.append(stream)
        return stream

    def fake_model(prompt, *, model, thinking, tools, timeout_s, on_event):
        assert tools is False
        on_event("text", "SAY: Привет. \n")
        on_event("text", "JOB: проверить ")
        on_event("text", "погоду\n")
        return {"rc": 0, "timed_out": False, "error": ""}

    obj._new_stream = new_stream
    obj._stream_model = fake_model
    obj.jobs.submit = lambda task: submitted.append(task) or "job-1"
    obj._handle_call({"t": time.time(), "rows": [{"t": time.time(), "text": "миша привет"}]})
    assert submitted == ["проверить погоду"]
    assert streams and streams[0].finished
    assert "Привет." in "".join(streams[0].fed)


def test_worker_narration_goes_through_the_proxy_model(tmp_path):
    site = tmp_path
    (site / resp.WORK).mkdir(parents=True)
    obj = proxy.SpeakerProxy(site, site, config={"omp_bin": "false"})
    streams = []
    seen_prompts = []

    class FakeStream:
        def __init__(self):
            self.fed = []
            self.finished = False

        def feed(self, text):
            self.fed.append(text)

        def finish(self):
            self.finished = True
            return 0, "bose"

    def new_stream(**_kw):
        stream = FakeStream()
        streams.append(stream)
        return stream

    def fake_model(prompt, *, model, thinking, tools, timeout_s, on_event):
        seen_prompts.append(prompt)
        on_event("text", "SAY: Задача готова.\n")
        return {"rc": 0, "timed_out": False, "error": ""}

    obj._new_stream = new_stream
    obj._stream_model = fake_model
    obj._handle_narration({"job_id": "job-1", "task": "проверь", "kind": "done", "text": "всё ок"})
    assert streams and streams[0].finished
    assert "Задача готова." in "".join(streams[0].fed)
    assert "Task: проверь" in seen_prompts[0] and "Update: всё ок" in seen_prompts[0]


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

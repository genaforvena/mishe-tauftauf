"""Interactive omp RPC wakes: selected-engine session, live text updates, yield ending."""
from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path


from mishe_tauftauf import engine_boundary, engine_omp_rpc, feed as feed_mod, owed, text_around_us as tau
from mishe_tauftauf.state_files import read_json, read_json_lines, write_json


def _fake_rpc(tmp_path: Path, *, body: str) -> tuple[Path, Path]:
    log = tmp_path / "rpc.log"
    script = tmp_path / "fake-omp.py"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"log = open({str(log)!r}, 'a', encoding='utf-8')\n"
        "def send(obj):\n"
        "    print(json.dumps(obj), flush=True)\n"
        "def record(obj):\n"
        "    log.write(json.dumps(obj, ensure_ascii=False) + '\\n')\n"
        "    log.flush()\n"
        "send({'type': 'ready', 'protocolVersion': 1, 'supportedProtocolVersions': [1, 2]})\n"
        "for line in sys.stdin:\n"
        "    if not line.strip():\n"
        "        continue\n"
        "    cmd = json.loads(line)\n"
        "    record(cmd)\n"
        "    kind = cmd.get('type')\n"
        f"{body}"
        "    if kind in ('steer', 'follow_up'):\n"
        "        send({'id': cmd.get('id'), 'type': 'response', 'command': kind, 'success': True})\n"
        "        send({'type': 'message_update', 'assistantMessageEvent': {'type': 'text_delta', 'delta': 'heard'}})\n"
        "        send({'type': 'agent_end', 'messages': [], 'isTerminal': True})\n"
        "log.close()\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script, log


_BASE_HANDLERS = (
    "    if kind == 'negotiate_protocol':\n"
    "        send({'id': cmd.get('id'), 'type': 'response', 'command': 'negotiate_protocol',\n"
    "              'success': True, 'data': {'protocolVersion': 2}})\n"
    "    elif kind == 'prompt':\n"
    "        send({'id': cmd.get('id'), 'type': 'response', 'command': 'prompt', 'success': True})\n"
    "        send({'type': 'agent_start'})\n"
    "        send({'type': 'message_update', 'assistantMessageEvent': {'type': 'text_delta', 'delta': 'ok'}})\n"
)


def _site(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    site.mkdir()
    return site


def test_rpc_frame_decoder_reassembles_v2_chunks():
    frame = {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "x" * 1_100_000}}
    data = json.dumps(frame).encode("utf-8")
    chunks = [data[i:i + 256 * 1024] for i in range(0, len(data), 256 * 1024)]
    decoder = engine_boundary.RpcFrameDecoder()
    for index, chunk in enumerate(chunks):
        out = decoder.push(json.dumps({
            "type": "rpc_chunk", "chunkId": "c1", "index": index, "count": len(chunks),
            "byteLength": len(data), "data": base64.b64encode(chunk).decode("ascii"),
        }))
        if index < len(chunks) - 1:
            assert out is None
    assert out == frame
    assert decoder.push("not json") is None
    assert decoder.push(json.dumps({"type": "ready"})) == {"type": "ready"}


def test_session_steers_live_talk_and_mail_then_ends_on_agent_end(tmp_path, monkeypatch):
    site = _site(tmp_path)
    script, log = _fake_rpc(tmp_path, body=_BASE_HANDLERS)
    prompt = tmp_path / "wake.prompt.md"
    prompt.write_text("DOSSIER BODY", encoding="utf-8")
    old = time.time() - 10.0
    os.utime(prompt, (old, old))
    now = time.time()
    assert tau.accept(site, now - 1.0, "Миша, который час", "") == "stored"
    entry = feed_mod.FeedEntry(1, "2026-12-20T16:00:00Z", "household-talk",
                               "[dm] to=speaker\nМаша спрашивает про погоду")
    monkeypatch.setattr(feed_mod.Feed, "role_entries", lambda self, role: [entry])
    (site / "inbox").mkdir(exist_ok=True)
    owed.touch_inbox(site, "speaker")
    write_json(site / "wakes" / "key-1.snapshot.json", {
        "role": "speaker", "key": "key-1",
        "snapshot": {"reasons": ["inbox"], "inbox_ns": 0, "signal_revs": {}, "consumed": [],
                     "tape_seq": 0, "spontaneous_only": False},
    })
    stream = tmp_path / "wake.prompt.out.jsonl"
    code = engine_omp_rpc.run_session(
        [sys.executable, str(script)], prompt_file=prompt, stream=stream,
        env=dict(os.environ), cwd=site, timeout=8, hard_timeout=None,
        first_output_s=5.0, home=site, role="speaker", wake_key="key-1")
    assert code == 0
    commands = read_json_lines(log)
    assert commands[0]["type"] == "negotiate_protocol"
    assert commands[1]["type"] == "prompt" and "DOSSIER BODY" in commands[1]["message"]
    steers = [c for c in commands if c["type"] == "steer"]
    assert len(steers) == 1
    assert "Миша, который час" in steers[0]["message"]
    assert "Маша спрашивает про погоду" in steers[0]["message"]
    snap = read_json(site / "wakes" / "key-1.snapshot.json")["snapshot"]
    assert snap["tape_seq"] >= entry.sequence and snap["inbox_ns"] > 0
    events = read_json_lines(stream)
    assert any(e.get("type") == "agent_end" for e in events)
    assert stream.read_text(encoding="utf-8").startswith('{"type":"agent_start"}')


def test_room_talk_without_a_call_queues_as_follow_up(tmp_path, monkeypatch):
    site = _site(tmp_path)
    script, log = _fake_rpc(tmp_path, body=_BASE_HANDLERS)
    prompt = tmp_path / "wake.prompt.md"
    prompt.write_text("DOSSIER BODY", encoding="utf-8")
    old = time.time() - 10.0
    os.utime(prompt, (old, old))
    assert tau.accept(site, time.time() - 1.0, "просто разговор", "") == "stored"
    monkeypatch.setattr(feed_mod.Feed, "role_entries", lambda self, role: [])
    write_json(site / "wakes" / "key-talk.snapshot.json", {
        "role": "speaker", "key": "key-talk",
        "snapshot": {"reasons": ["inbox"], "inbox_ns": 0, "signal_revs": {}, "consumed": [],
                     "tape_seq": 0, "spontaneous_only": False},
    })
    code = engine_omp_rpc.run_session(
        [sys.executable, str(script)], prompt_file=prompt, stream=tmp_path / "out.jsonl",
        env=dict(os.environ), cwd=site, timeout=8, hard_timeout=None,
        first_output_s=5.0, home=site, role="speaker", wake_key="key-talk")
    assert code == 0
    commands = read_json_lines(log)
    updates = [c for c in commands if c["type"] in ("steer", "follow_up")]
    assert len(updates) == 1 and updates[0]["type"] == "follow_up"
    assert "просто разговор" in updates[0]["message"]


def test_session_with_yield_receipt_does_not_consume_later_text(tmp_path):
    site = _site(tmp_path)
    script, log = _fake_rpc(
        tmp_path,
        body=_BASE_HANDLERS + "        send({'type': 'agent_end', 'messages': [], 'isTerminal': True})\n",
    )
    prompt = tmp_path / "wake.prompt.md"
    prompt.write_text("DOSSIER BODY", encoding="utf-8")
    old = time.time() - 10.0
    os.utime(prompt, (old, old))
    assert tau.accept(site, time.time(), "лишний текст", "") == "stored"
    write_json(site / "wakes" / "key-2.yield.json", {"role": "speaker", "key": "key-2", "result": "verified"})
    write_json(site / "wakes" / "key-2.snapshot.json", {
        "role": "speaker", "key": "key-2",
        "snapshot": {"reasons": ["inbox"], "inbox_ns": 0, "signal_revs": {}, "consumed": [],
                     "tape_seq": 0, "spontaneous_only": False},
    })
    code = engine_omp_rpc.run_session(
        [sys.executable, str(script)], prompt_file=prompt, stream=tmp_path / "out.jsonl",
        env=dict(os.environ), cwd=site, timeout=8, hard_timeout=None,
        first_output_s=5.0, home=site, role="speaker", wake_key="key-2")
    assert code == 0
    commands = read_json_lines(log)
    assert any(c["type"] == "prompt" for c in commands)
    assert not [c for c in commands if c["type"] == "steer"]
    snap = read_json(site / "wakes" / "key-2.snapshot.json")["snapshot"]
    assert snap["tape_seq"] == 0


def test_interactive_selection_marks_only_speaker_omp_interactively(tmp_path):
    from mishe_tauftauf import engine_omp, engine_router
    routes = {
        "version": 1, "cool_off_s": 60, "account_cool_off_s": 60, "hard_timeout_s": 60,
        "roles": {"speaker": [{"engine": "omp", "model": "m", "free": True}],
                  "docs": [{"engine": "omp", "model": "m", "free": True}]},
    }
    speaker = engine_router.RoutedEngine(tmp_path, "speaker", routes)._build(routes["roles"]["speaker"][0])
    docs = engine_router.RoutedEngine(tmp_path, "docs", routes)._build(routes["roles"]["docs"][0])
    assert isinstance(speaker, engine_omp.OmpEngine) and speaker.interactive is True
    assert isinstance(docs, engine_omp.OmpEngine) and docs.interactive is False
    assert "--mode" in engine_omp.rpc_command("m", tmp_path)
    argv = engine_omp.rpc_command("m", tmp_path)
    assert argv[argv.index("--mode") + 1] == "rpc"
    assert "--print" not in argv and "--no-session" in argv


def test_speaker_dossier_carries_recent_room_talk_and_mouth_rule(tmp_path):
    from mishe_tauftauf import dossier
    assert tau.accept(tmp_path, 100.0, "Миша, привет", "") == "stored"
    out = dossier.build(tmp_path, "speaker", owed.Snapshot(), key="k", now=110.0, mail=[])
    assert "## Room talk" in out and "Миша, привет" in out
    assert "household_responder.py speak" in out
    assert "interactive engine session" in out
    docs = dossier.build(tmp_path, "docs", owed.Snapshot(), key="k", now=110.0, mail=[])
    assert "## Room talk" not in docs

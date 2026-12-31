"""The mouth never speaks while any quiet flag exists, and routes the Bose speaker with the Note3 only as fallback."""
import importlib.util
import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
if "household_responder" in sys.modules:
    resp = sys.modules["household_responder"]
else:
    spec = importlib.util.spec_from_file_location("household_responder", TOOLS / "household_responder.py")
    resp = importlib.util.module_from_spec(spec)
    sys.modules["household_responder"] = resp
    spec.loader.exec_module(resp)


def _site(tmp_path):
    work = tmp_path / resp.WORK
    work.mkdir(parents=True)
    return tmp_path, work


def _links(tmp_path, monkeypatch, word):
    """Point the speaker's link word at a tmp file holding `word` (None: the file does not exist)."""
    path = tmp_path / "link-status"
    if word is not None:
        path.write_text(word + "\n", encoding="utf-8")
    monkeypatch.setattr(resp, "BOSE_LINK_STATUS", path)


def _bridge_status(tmp_path, monkeypatch, doc):
    """Point the mouth at a tmp gbt stream-status file (None: the file does not exist)."""
    path = tmp_path / "stream-status"
    if doc is not None:
        path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(resp, "GBT_STREAM_STATUS", path)
    return path


class Done:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _binaries(tmp_path, monkeypatch):
    """The synth and send binaries live under the operator's home and are absent on a CI runner."""
    monkeypatch.setattr(resp, "GBT_STREAM_STATUS", tmp_path / "stream-status")
    tts = tmp_path / "tiny-voca-ru-speak"
    tts.touch()
    model = tmp_path / "tiny-voca-model"
    model.mkdir()
    monkeypatch.setattr(resp, "TTS_SAY", tts)
    monkeypatch.setattr(resp, "TTS_MODEL", model)
    monkeypatch.setattr(resp, "BOSE_SEND", tmp_path / "netaudio")
    (tmp_path / "netaudio").touch()


def _bose_runner(calls, send_rc=0):
    def fake_run(cmd, **k):
        calls.append((cmd, k))
        if str(cmd[0]) == str(resp.TTS_SAY):
            Path(cmd[cmd.index("--output") + 1]).write_bytes(b"RIFF")
            return Done()
        if cmd[0] == "ffmpeg":
            if "s16le" in cmd:
                return Done(stdout=b"\x00\x01pcm")
            Path(cmd[-1]).write_bytes(b"MP3")
            return Done()
        if str(cmd[0]) == str(resp.BOSE_SEND):
            return Done(send_rc)
        if cmd[0] == resp.ADB:
            if "shell" in cmd:
                return Done(stdout="Starting: Intent")
            return Done()
        return Done()
    return fake_run


def _log(site):
    path = site / resp.WORK / resp.EXCHANGES
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_human_quiet_flag_blocks_speech(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, "connected")  # these assert the gate's answer, not target selection
    assert resp.quiet(site) is False
    (work / "speech-quiet.json").write_text("{}\n")
    assert resp.quiet(site) is True
    called = []
    monkeypatch.setattr(resp.subprocess, "run", lambda *a, **k: called.append(a))
    rc, target = resp.speak("hello", "en", site)
    assert rc == 3 and target == "bose" and not called


def test_a_connected_speaker_is_the_mouth(tmp_path, monkeypatch):
    """Ilya 2026-12-19: talk through the speaker; the Note3 is only the fallback."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    calls = []
    monkeypatch.setattr(resp.subprocess, "run", _bose_runner(calls))
    assert resp.speak("привет", "ru", site) == (0, "bose")
    profile = [c[0] for c in calls if c[0][0] == resp.PACTL]
    assert profile == [[resp.PACTL, "set-card-profile", resp.BOSE_CARD, resp.BOSE_PLAY_PROFILE]]
    rest = [c for c in calls if c[0][0] != resp.PACTL]
    assert str(rest[0][0][0]) == str(resp.TTS_SAY)
    assert "--text=привет" in rest[0][0] and rest[0][0][rest[0][0].index("--voice") + 1] == "F"
    ffmpeg = rest[1][0]
    assert ffmpeg[0] == "ffmpeg" and ffmpeg[ffmpeg.index("-ar") + 1] == "48000" and "s16le" in ffmpeg
    assert rest[2][0] == [str(resp.BOSE_SEND), "send", resp.BOSE_HOST, resp.BOSE_PORT]
    assert rest[2][1]["input"] == b"\x00\x01pcm"
    assert [r["target"] for r in _log(site)] == ["bose"]
    assert "profile_why" not in _log(site)[0]


def test_the_spoken_row_names_its_synth_engine_and_timings(tmp_path, monkeypatch):
    """A 128 s line (2026-12-21 19:10Z) left no trace of which engine ran or where the time went."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    monkeypatch.setattr(resp.subprocess, "run", _bose_runner([]))
    assert resp.speak("привет", "ru", site) == (0, "bose")
    row = _log(site)[0]
    assert row["tts"] == "tiny-voca"
    for field in ("tts_s", "pcm_s", "synth_s", "send_s"):
        assert isinstance(row[field], float) and row[field] >= 0, field

def test_a_failed_profile_switch_keeps_its_cause_on_the_row(tmp_path, monkeypatch):
    """A narrowband line still plays, but the row says the wideband profile was never set.

    2026-12-21 10:41Z: the bridge status read linked and flowing while the card had no A2DP
    endpoint and the Bose mic was silent; the stderr line was the only trace, and nothing
    kept it. The row must carry it.
    """
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    calls = []
    runner = _bose_runner(calls)

    def fake_run(cmd, **k):
        if cmd[0] == resp.PACTL:
            return Done(1, stderr="Failure: No such entity")
        return runner(cmd, **k)

    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    assert resp.speak("привет", "ru", site) == (0, "bose")
    rows = _log(site)
    assert [r["target"] for r in rows] == ["bose"]
    assert "No such entity" in rows[0]["profile_why"]


def test_a_missing_profile_tool_does_not_block_speech(tmp_path, monkeypatch):
    """pactl absent is UNKNOWN about the card: the line still goes out, with the cause kept."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    calls = []
    runner = _bose_runner(calls)

    def fake_run(cmd, **k):
        if cmd[0] == resp.PACTL:
            raise FileNotFoundError("pactl")
        return runner(cmd, **k)

    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    assert resp.speak("привет", "ru", site) == (0, "bose")
    rows = _log(site)
    assert [r["target"] for r in rows] == ["bose"]
    assert "pactl" in rows[0]["profile_why"]


def test_a_disconnected_speaker_falls_back_to_the_note3(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "disconnected")
    calls = []
    monkeypatch.setattr(resp.subprocess, "run", _bose_runner(calls))
    assert resp.speak("привет", "ru", site) == (0, "note3")
    assert str(calls[0][0][0]) == str(resp.TTS_SAY)
    adb = [c[0] for c in calls if c[0][0] == resp.ADB]
    assert adb and adb[0][3] == "push" and adb[-1][3] == "shell"
    assert [r["target"] for r in _log(site)] == ["note3"]


def test_an_unreadable_link_word_is_unknown_and_falls_back(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, None)
    calls = []
    monkeypatch.setattr(resp.subprocess, "run", _bose_runner(calls))
    assert resp.speak("привет", "ru", site) == (0, "note3")
    assert any(c[0][0] == resp.ADB for c in calls)


def test_a_failed_speaker_send_is_retried_on_the_note3(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    calls = []
    fake = _bose_runner(calls, send_rc=1)
    monkeypatch.setattr(resp.subprocess, "run", fake)
    assert resp.speak("привет", "ru", site) == (0, "note3")
    assert any(c[0][0] == resp.ADB for c in calls)
    assert [r["target"] for r in _log(site)] == ["note3"]


def test_a_line_that_plays_nowhere_is_logged_spoken_failed(tmp_path, monkeypatch):
    """A failed fallback must not leave a row that claims the room heard Mishe."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    runner = _bose_runner([], send_rc=1)

    def fake_run(cmd, **k):
        if cmd[0] == resp.ADB:
            return Done(1, stderr="adb: device '4d00553d61ab90b7' not found")
        return runner(cmd, **k)

    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    assert resp.speak("привет", "ru", site) == (5, "note3")
    row = _log(site)[0]
    assert row["kind"] == "spoken-failed" and row["target"] == "note3" and row["rc"] == 5
    assert "send rc=1" in row["bose_why"]
    assert "adb push failed" in row["note3_why"] and "not found" in row["note3_why"]


def test_an_adb_error_on_stdout_is_kept_in_the_note3_why(tmp_path, monkeypatch):
    """adb 1.0.41 writes 'failed to get feature set' to stdout; dropping it hides the cause."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    runner = _bose_runner([], send_rc=1)

    def fake_run(cmd, **k):
        if cmd[0] == resp.ADB:
            return Done(1, stdout="adb: error: failed to get feature set: device '4d00553d61ab90b7' not found")
        return runner(cmd, **k)

    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    assert resp.speak("привет", "ru", site) == (5, "note3")
    row = _log(site)[0]
    assert row["kind"] == "spoken-failed"
    assert "adb push failed" in row["note3_why"] and "not found" in row["note3_why"]


def test_an_explicit_target_is_honoured(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    calls = []
    monkeypatch.setattr(resp.subprocess, "run", _bose_runner(calls))
    assert resp.speak("привет", "ru", site, target="note3") == (0, "note3")
    assert any(c[0][0] == resp.ADB for c in calls)


def test_speak_respects_quiet_and_lock(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, "connected")
    played = []
    monkeypatch.setattr(resp, "_play", lambda used, text: played.append(text) or 0)
    (work / "quiet.flag").write_text("1\n")
    assert resp.speak("hello", "en", site) == (3, "bose") and not played
    (work / "quiet.flag").unlink()

    monkeypatch.setattr(resp.subprocess, "run",
                        lambda *a, **k: Done(stdout="python tools/household_responder.py speak\n"))
    (work / resp.SPEAK_LOCK).write_text(str(resp.time.time() + 30))
    assert resp.speak("hello", "en", site) == (4, "bose") and not played


def test_the_listener_is_deaf_only_while_the_line_plays(tmp_path, monkeypatch):
    """The speaking lock is the listener's deaf window: it must end with the line."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    monkeypatch.setattr(resp.subprocess, "run", _bose_runner([]))
    assert resp.speak("привет", "ru", site) == (0, "bose")
    until = float((work / resp.SPEAK_LOCK).read_text())
    assert until <= resp.time.time() + 1  # released as soon as the line ended


def test_the_ack_clip_plays_on_the_speaker(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    (work / resp.ACK_CLIP).write_bytes(b"ID3")
    calls = []
    monkeypatch.setattr(resp.subprocess, "run", _bose_runner(calls))
    out = resp.ack(site, 1000.0, now=1000.0)
    assert out["action"] == "ack" and out["target"] == "bose"
    assert calls[0][0] == [resp.PACTL, "set-card-profile", resp.BOSE_CARD, resp.BOSE_PLAY_PROFILE]
    assert calls[1][0][:3] == ["ffmpeg", "-nostdin", "-v"]
    assert calls[2][0] == [str(resp.BOSE_SEND), "send", resp.BOSE_HOST, resp.BOSE_PORT]
    assert [(r["kind"], r["target"]) for r in _log(site)] == [("ack", "bose")]


def test_the_ack_clip_holds_the_speaking_lock_while_it_plays(tmp_path, monkeypatch):
    """The listener is deaf while the "Yes" plays, so the clip never comes out narrowband."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    (work / resp.ACK_CLIP).write_bytes(b"ID3")
    held = []
    runner = _bose_runner([])

    def fake_run(cmd, **k):
        if str(cmd[0]) == str(resp.BOSE_SEND):
            held.append(float((work / resp.SPEAK_LOCK).read_text()) > 1000.0)
        return runner(cmd, **k)

    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    assert resp.ack(site, 1000.0, now=1000.0)["action"] == "ack"
    assert held == [True]
    assert float((work / resp.SPEAK_LOCK).read_text()) <= resp.time.time() + 1


def test_the_ack_clip_falls_back_to_the_note3(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    (work / resp.ACK_CLIP).write_bytes(b"ID3")
    pushed = []

    def fake_run(cmd, **k):
        if cmd[0] == "ffmpeg":
            return Done(stdout=b"\x00\x01pcm")
        if cmd[0] == resp.PACTL:
            return Done()
        pushed.append(cmd)
        if "am start" in " ".join(cmd):
            return Done(stdout="Starting: Intent")
        return Done()

    monkeypatch.setattr(resp, "BOSE_SEND", tmp_path / "missing-netaudio")
    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    out = resp.ack(site, 1000.0, now=1000.0)
    assert out["action"] == "ack" and out["target"] == "note3"
    assert pushed[0][:2] == ["adb", "-s"]
    assert [(r["kind"], r["target"]) for r in _log(site)] == [("ack", "note3")]


def test_a_failed_ack_logs_its_rc_and_causes(tmp_path, monkeypatch):
    """A failed ack names why: the speaker fallback cause and the Note3 cause, with rc."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    (work / resp.ACK_CLIP).write_bytes(b"ID3")

    def fake_run(cmd, **k):
        if cmd[0] == resp.PACTL:
            return Done()
        if cmd[0] == "adb":
            return Done(returncode=1, stderr="adb: device '4d00553d61ab90b7' not found")
        return Done()

    monkeypatch.setattr(resp, "BOSE_SEND", tmp_path / "missing-netaudio")
    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    out = resp.ack(site, 1000.0, now=1000.0)
    assert out["action"] == "ack-failed" and out["target"] == "note3"
    row = _log(site)[-1]
    assert row["kind"] == "ack-failed" and row["target"] == "note3" and row["rc"] == 5
    assert "send missing" in row["bose_why"]
    assert "adb push failed" in row["note3_why"] and "not found" in row["note3_why"]


def test_the_speak_command_speaks_the_text_it_is_given(tmp_path, monkeypatch):
    """`speak --text X` speaks X itself; no model or template stands in for it."""
    site, _work = _site(tmp_path)
    spoken = []
    monkeypatch.setattr(resp, "speak",
                        lambda text, lang, s, target=None: spoken.append((text, lang, target)) or (0, "bose"))
    assert resp.main(["speak", "--site", str(site), "--text", "проверка"]) == 0
    assert spoken == [("проверка", "ru", None)]


def test_the_link_word_is_decoded_by_the_household_boundary(tmp_path, monkeypatch):
    """gbt's link-status is a textual boundary: household_text reads it, the mouth only routes."""
    assert resp.ht.link_state(" connected\n") == resp.ht.GBL_CONNECTED
    assert resp.ht.link_state("disconnected\n") == resp.ht.GBL_DISCONNECTED
    assert resp.ht.link_state("not-connected\n") == resp.ht.GBL_DISCONNECTED
    for junk in ("", "\n", "connecting", "CONNECT\n"):
        assert resp.ht.link_state(junk) == "unknown"
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, "connected")
    assert resp.speak_target() == "bose"
    _links(tmp_path, monkeypatch, "connecting")
    assert resp.speak_target() == "note3"


def test_the_bridge_status_reader_decodes_capture_state():
    """stream-status is a textual boundary: malformed or partial bodies stay UNKNOWN."""
    assert resp.ht.bridge_stream_status(json.dumps({"written": 10, "capture_flowing": True, "capture_device": "7"})) == (10.0, True)
    assert resp.ht.bridge_stream_status(json.dumps({"written": 10, "capture_flowing": False, "capture_device": None})) == (10.0, False)
    assert resp.ht.bridge_stream_status(json.dumps({"written": 10, "capture_flowing": False, "capture_device": "7"})) == (10.0, True)
    assert resp.ht.bridge_stream_status(json.dumps({"written": 10, "capture_flowing": False})) == (10.0, None)
    assert resp.ht.bridge_stream_status("not json") == (None, None)
    assert resp.ht.bridge_stream_status("[]") == (None, None)
    assert resp.ht.bridge_stream_linked(json.dumps({"written": 10, "linked": True})) is True
    assert resp.ht.bridge_stream_linked(json.dumps({"written": 10, "linked": False})) is False
    assert resp.ht.bridge_stream_linked(json.dumps({"written": 10})) is None
    assert resp.ht.bridge_stream_linked("not json") is None


def test_speech_waits_for_the_bridge_to_drop_capture_before_playing(tmp_path, monkeypatch):
    """Playback after HFP capture must wait for a2dp-sink restore; stale status never blocks."""
    now = resp.time.time()
    path = _bridge_status(tmp_path, monkeypatch, {"written": now, "capture_flowing": True, "capture_device": "7"})
    started = resp.time.monotonic()
    resp.wait_capture_released(timeout=0.25)
    assert resp.time.monotonic() - started >= 0.2  # gave the bridge the chance to restore
    path.write_text(json.dumps({"written": resp.time.time(), "capture_flowing": False, "capture_device": None}))
    started = resp.time.monotonic()
    resp.wait_capture_released(timeout=1.0)
    assert resp.time.monotonic() - started < 0.2  # idle capture releases speech at once
    _bridge_status(tmp_path, monkeypatch, {"written": now - 60, "capture_flowing": True, "capture_device": "7"})
    started = resp.time.monotonic()
    resp.wait_capture_released(timeout=1.0)
    assert resp.time.monotonic() - started < 0.2  # stale status is UNKNOWN, not a gate
    _bridge_status(tmp_path, monkeypatch, None)
    started = resp.time.monotonic()
    resp.wait_capture_released(timeout=1.0)
    assert resp.time.monotonic() - started < 0.2  # missing status is UNKNOWN


def test_a_line_waits_until_the_play_route_is_live_before_it_starts(tmp_path, monkeypatch):
    """pactl returns before the profile switch: the line must not start on the HFP sink."""
    now = resp.time.time()
    path = _bridge_status(tmp_path, monkeypatch,
                          {"written": now, "capture_flowing": False, "capture_device": None, "linked": False})
    started = resp.time.monotonic()
    resp.wait_play_route(timeout=0.25)
    assert resp.time.monotonic() - started >= 0.2  # waited for the stream to reach the speaker
    path.write_text(json.dumps({"written": resp.time.time(), "capture_flowing": False,
                                "capture_device": None, "linked": True}))
    started = resp.time.monotonic()
    resp.wait_play_route(timeout=1.0)
    assert resp.time.monotonic() - started < 0.2  # a live route releases speech at once
    path.write_text(json.dumps({"written": now - 60, "capture_flowing": False,
                                "capture_device": None, "linked": False}))
    started = resp.time.monotonic()
    resp.wait_play_route(timeout=1.0)
    assert resp.time.monotonic() - started < 0.2  # stale status is UNKNOWN, not a gate


def test_the_fallback_can_be_pinned_on_purpose(tmp_path, monkeypatch):
    _links(tmp_path, monkeypatch, "connected")
    monkeypatch.setenv("MESH_SPEAK_TARGET", "note3")
    assert resp.speak_target() == "note3"


def test_piper_fallback_prefers_the_female_voice(tmp_path, monkeypatch):
    voices = tmp_path / "voices"
    voices.mkdir()
    for name in ("ru_RU-ruslan-medium.onnx", "ru_RU-irina-medium.onnx"):
        (voices / name).write_bytes(b"x")
    monkeypatch.setattr(resp, "PIPER_VOICES", voices)
    monkeypatch.delenv("MESH_PIPER_VOICE", raising=False)
    assert resp._piper_voice().name == "ru_RU-irina-medium.onnx"


def test_fast_tts_failure_falls_back_to_piper(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **k):
        calls.append((cmd, k))
        if str(cmd[0]) == str(resp.PIPER):
            Path(cmd[cmd.index("-f") + 1]).write_bytes(b"RIFF")
            return Done()
        return Done(returncode=1, stderr="boom")

    monkeypatch.setattr(resp, "TTS_SAY", tmp_path / "missing-tts")
    monkeypatch.setattr(resp, "PIPER", tmp_path / "piper")
    (tmp_path / "piper").touch()
    voices = tmp_path / "voices"
    voices.mkdir()
    (voices / "ru_RU-irina-medium.onnx").write_bytes(b"x")
    monkeypatch.setattr(resp, "PIPER_VOICES", voices)
    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    wav = tmp_path / "out.wav"
    assert resp._synth_wav("привет", wav) == (True, "piper")
    assert str(calls[0][0][0]) == str(resp.PIPER) and calls[0][1]["input"] == "привет\n"


def test_the_fast_tts_budget_is_its_own_setting(tmp_path, monkeypatch):
    """A loaded host needs more than the old fixed 30 s; the budget is configurable, not hardcoded."""
    seen = {}

    def fake_run(cmd, **k):
        seen["timeout"] = k.get("timeout")
        Path(cmd[cmd.index("--output") + 1]).write_bytes(b"RIFF")
        return Done()

    tts = tmp_path / "tiny-voca-ru-speak"
    tts.touch()
    model = tmp_path / "model"
    model.mkdir()
    monkeypatch.setattr(resp, "TTS_SAY", tts)
    monkeypatch.setattr(resp, "TTS_MODEL", model)
    monkeypatch.setattr(resp, "TTS_TIMEOUT_S", 75.0)
    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    assert resp._synth_wav("привет", tmp_path / "out.wav") == (True, "tiny-voca")
    assert seen["timeout"] == 75.0


DEAD_PID = 2 ** 22 + 7  # above the kernel's pid_max on this host: no such process


def test_a_dead_writers_lock_does_not_refuse_the_next_line(tmp_path, monkeypatch):
    """A responder killed mid-line leaves its stamp up to 60 s ahead; nothing is in flight then."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    monkeypatch.setattr(resp, "_play", lambda used, text: 0)
    (work / resp.SPEAK_LOCK).write_text(str(resp.time.time() + 45))
    (work / (resp.SPEAK_LOCK + ".pid")).write_text(str(DEAD_PID))
    assert resp.speak("привет", "ru", site) == (0, "bose")


def test_a_living_writers_lock_still_refuses_a_second_line(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    played = []
    monkeypatch.setattr(resp, "_play", lambda used, text: played.append(text) or 0)
    (work / resp.SPEAK_LOCK).write_text(str(resp.time.time() + 45))
    (work / (resp.SPEAK_LOCK + ".pid")).write_text(str(__import__("os").getpid()))
    assert resp.speak("привет", "ru", site) == (4, "bose") and not played


def test_a_lock_without_a_pid_is_honoured(tmp_path, monkeypatch):
    """UNKNOWN who wrote it: never let two lines overlap on a guess."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    played = []
    monkeypatch.setattr(resp, "_play", lambda used, text: played.append(text) or 0)
    (work / resp.SPEAK_LOCK).write_text(str(resp.time.time() + 45))
    assert resp.speak("привет", "ru", site) == (4, "bose") and not played


def test_no_ack_flag_skips_the_yes_clip_without_muting_speech(tmp_path, monkeypatch):
    """The household asked to remove the beep: no-ack.flag silences only the clip."""
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    (work / resp.ACK_CLIP).write_bytes(b"ID3")
    monkeypatch.setattr(resp.subprocess, "run", _bose_runner([]))
    (work / resp.NO_ACK_FLAG).write_text("asked 2026-12-31 16:26Z\n")
    now = resp.time.time()
    assert resp.ack(site, now - 1, now=now) is None
    assert not (work / resp.EXCHANGES).exists()
    played = []
    monkeypatch.setattr(resp, "_play", lambda used, text: played.append(used) or 0)
    assert resp.speak("привет", "ru", site) == (0, "bose")
    assert played == ["bose"]


def test_a_dead_writers_lock_does_not_refuse_the_yes_clip(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    (work / resp.ACK_CLIP).write_bytes(b"MP3")
    (work / resp.SPEAK_LOCK).write_text(str(resp.time.time() + 45))
    (work / (resp.SPEAK_LOCK + ".pid")).write_text(str(DEAD_PID))
    assert resp._ack_refusal(site, resp.time.time() - 1, resp.time.time()) is None

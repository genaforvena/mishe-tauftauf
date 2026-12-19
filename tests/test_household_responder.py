"""The responder never speaks while any quiet flag exists, and plays through the Note3 script."""
import importlib.util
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


def test_human_quiet_flag_blocks_speech(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    assert resp.quiet(site) is False
    (work / "speech-quiet.json").write_text("{}\n")
    assert resp.quiet(site) is True
    called = []
    monkeypatch.setattr(resp.subprocess, "run", lambda *a, **k: called.append(a))
    assert resp.speak("hello", "en", site) == 3 and not called


def test_speak_plays_through_note3_and_logs(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    seen = []

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(resp.subprocess, "run", lambda cmd, **k: seen.append(cmd) or Done())
    assert resp.speak("привет", "ru", site) == 0
    assert str(resp.NOTE3_SAY) == seen[0][0] and seen[0][1] == "привет"
    assert (work / "responder.jsonl").exists()


def test_bose_target_streams_raw_pcm_through_hub(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    calls = []
    # The synth and send binaries live under the operator's home on the plant and
    # are absent on a CI runner, so point both at tmp files the fake run handles.
    monkeypatch.setattr(resp, "VOICE_SAY", tmp_path / "mesh-voice-say")
    (tmp_path / "mesh-voice-say").touch()
    monkeypatch.setattr(resp, "BOSE_SEND", tmp_path / "netaudio")
    (tmp_path / "netaudio").touch()

    class Done:
        def __init__(self, returncode=0, stdout=b"", stderr=b""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def fake_run(cmd, **k):
        calls.append((cmd, k))
        if str(cmd[0]) == str(resp.VOICE_SAY):
            Path(cmd[2]).write_bytes(b"RIFF")
            return Done()
        if cmd[0] == "ffmpeg":
            return Done(stdout=b"\x00\x01pcm")
        return Done()

    monkeypatch.setattr(resp.subprocess, "run", fake_run)
    assert resp.speak("привет", "ru", site, target="bose") == 0
    assert str(calls[0][0][0]) == str(resp.VOICE_SAY)
    assert str(calls[0][0][1]) == "привет"
    ffmpeg = calls[1][0]
    assert ffmpeg[0] == "ffmpeg" and "-ar" in ffmpeg and ffmpeg[ffmpeg.index("-ar") + 1] == "48000"
    assert "s16le" in ffmpeg
    send_cmd = calls[2][0]
    assert send_cmd == [str(resp.BOSE_SEND), "send", resp.BOSE_HOST, resp.BOSE_PORT]
    assert calls[2][1]["input"] == b"\x00\x01pcm"
    assert (work / "responder.jsonl").exists()


def test_bose_target_respects_quiet_and_lock(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    called = []
    monkeypatch.setattr(resp.subprocess, "run", lambda *a, **k: called.append(a))
    (work / "quiet.flag").write_text("1\n")
    assert resp.speak("hello", "en", site, target="bose") == 3 and not called
    (work / "quiet.flag").unlink()
    (work / resp.SPEAK_LOCK).write_text(str(resp.time.time() + 30))
    assert resp.speak("hello", "en", site, target="bose") == 4 and not called


def test_the_speak_command_speaks_the_text_it_is_given(tmp_path, monkeypatch):
    """`speak --text X` speaks X; it must not answer X through the model first.

    Measured 2026-12-19 with --target bose: the command returned 0 and logged a model
    fallback line ("Повтори, пожалуйста"), so the requested line was never the one played.
    """
    site, _work = _site(tmp_path)
    spoken = []
    monkeypatch.setattr(resp, "speak",
                        lambda text, lang, s, target="note3": spoken.append((text, target)) or 0)
    monkeypatch.setattr(resp, "reply", lambda text, lang, s: "a model answer")
    assert resp.main(["speak", "--site", str(site), "--text", "проверка", "--target", "bose"]) == 0
    assert spoken == [("проверка", "bose")]

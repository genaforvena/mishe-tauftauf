"""The responder never speaks while any quiet flag exists, and its mouth is the Bose speaker with the Note3 only as fallback."""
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


class Done:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _binaries(tmp_path, monkeypatch):
    """The synth and send binaries live under the operator's home and are absent on a CI runner."""
    monkeypatch.setattr(resp, "VOICE_SAY", tmp_path / "mesh-voice-say")
    (tmp_path / "mesh-voice-say").touch()
    monkeypatch.setattr(resp, "BOSE_SEND", tmp_path / "netaudio")
    (tmp_path / "netaudio").touch()


def _bose_runner(calls, send_rc=0):
    def fake_run(cmd, **k):
        calls.append((cmd, k))
        if str(cmd[0]) == str(resp.VOICE_SAY):
            Path(cmd[2]).write_bytes(b"RIFF")
            return Done()
        if cmd[0] == "ffmpeg":
            return Done(stdout=b"\x00\x01pcm")
        if str(cmd[0]) == str(resp.BOSE_SEND):
            return Done(send_rc)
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
    assert str(calls[0][0][0]) == str(resp.VOICE_SAY)
    assert calls[0][0][1] == "привет"
    ffmpeg = calls[1][0]
    assert ffmpeg[0] == "ffmpeg" and ffmpeg[ffmpeg.index("-ar") + 1] == "48000" and "s16le" in ffmpeg
    assert calls[2][0] == [str(resp.BOSE_SEND), "send", resp.BOSE_HOST, resp.BOSE_PORT]
    assert calls[2][1]["input"] == b"\x00\x01pcm"
    assert [r["target"] for r in _log(site)] == ["bose"]


def test_a_disconnected_speaker_falls_back_to_the_note3(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, "disconnected")
    seen = []
    monkeypatch.setattr(resp.subprocess, "run", lambda cmd, **k: seen.append(cmd) or Done())
    assert resp.speak("привет", "ru", site) == (0, "note3")
    assert str(resp.NOTE3_SAY) == seen[0][0] and seen[0][1] == "привет"
    assert [r["target"] for r in _log(site)] == ["note3"]


def test_an_unreadable_link_word_is_unknown_and_falls_back(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, None)
    seen = []
    monkeypatch.setattr(resp.subprocess, "run", lambda cmd, **k: seen.append(cmd) or Done())
    assert resp.speak("привет", "ru", site) == (0, "note3")
    assert str(resp.NOTE3_SAY) == seen[0][0]


def test_a_failed_speaker_send_is_retried_on_the_note3(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _binaries(tmp_path, monkeypatch)
    _links(tmp_path, monkeypatch, "connected")
    calls = []
    fake = _bose_runner(calls, send_rc=1)
    monkeypatch.setattr(resp.subprocess, "run", fake)
    assert resp.speak("привет", "ru", site) == (0, "note3")
    assert str(calls[-1][0][0]) == str(resp.NOTE3_SAY)
    assert [r["target"] for r in _log(site)] == ["note3"]


def test_an_explicit_target_is_honoured(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, "connected")
    seen = []
    monkeypatch.setattr(resp.subprocess, "run", lambda cmd, **k: seen.append(cmd) or Done())
    assert resp.speak("привет", "ru", site, target="note3") == (0, "note3")
    assert str(resp.NOTE3_SAY) == seen[0][0]


def test_speak_respects_quiet_and_lock(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, "connected")
    called = []
    monkeypatch.setattr(resp.subprocess, "run", lambda *a, **k: called.append(a))
    (work / "quiet.flag").write_text("1\n")
    assert resp.speak("hello", "en", site) == (3, "bose") and not called
    (work / "quiet.flag").unlink()
    (work / resp.SPEAK_LOCK).write_text(str(resp.time.time() + 30))
    assert resp.speak("hello", "en", site) == (4, "bose") and not called


def test_the_listener_is_deaf_only_while_the_line_plays(tmp_path, monkeypatch):
    """The speaking lock is the listener's deaf window: it must end with the line.

    It used to hold for FOLLOWUP_S (20 s) after the line, so the person's next sentence was
    never recorded and Mishe answered as if the conversation had stopped.
    """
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
    assert calls[0][0][:3] == ["ffmpeg", "-nostdin", "-v"]
    assert calls[1][0] == [str(resp.BOSE_SEND), "send", resp.BOSE_HOST, resp.BOSE_PORT]
    assert [(r["kind"], r["target"]) for r in _log(site)] == [("ack", "bose")]


def test_the_ack_clip_falls_back_to_the_note3(tmp_path, monkeypatch):
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, "connected")
    (work / resp.ACK_CLIP).write_bytes(b"ID3")
    pushed = []

    def fake_run(cmd, **k):
        if cmd[0] == "ffmpeg":
            return Done(stdout=b"\x00\x01pcm")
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


def test_the_speak_command_speaks_the_text_it_is_given(tmp_path, monkeypatch):
    """`speak --text X` speaks X; it must not answer X through the model first.

    Measured 2026-12-19 with --target bose: the command returned 0 and logged a model
    fallback line ("Повтори, пожалуйста"), so the requested line was never the one played.
    """
    site, _work = _site(tmp_path)
    spoken = []
    monkeypatch.setattr(resp, "speak",
                        lambda text, lang, s, target=None: spoken.append((text, target)) or (0, "bose"))
    monkeypatch.setattr(resp, "reply", lambda text, lang, s: "a model answer")
    assert resp.main(["speak", "--site", str(site), "--text", "проверка"]) == 0
    assert spoken == [("проверка", None)]


def test_the_link_word_is_decoded_by_the_household_boundary(tmp_path, monkeypatch):
    """gbt's link-status is a textual boundary: household_text reads it, the responder only routes."""
    assert resp.ht.link_state(" connected\n") == resp.ht.GBL_CONNECTED
    assert resp.ht.link_state("disconnected\n") == resp.ht.GBL_DISCONNECTED
    for junk in ("", "\n", "connecting", "CONNECT\n"):
        assert resp.ht.link_state(junk) == "unknown"
    site, work = _site(tmp_path)
    _links(tmp_path, monkeypatch, "connected")
    assert resp.speak_target() == "bose"
    _links(tmp_path, monkeypatch, "connecting")
    assert resp.speak_target() == "note3"


def test_the_fallback_can_be_pinned_on_purpose(tmp_path, monkeypatch):
    _links(tmp_path, monkeypatch, "connected")
    monkeypatch.setenv("MESH_SPEAK_TARGET", "note3")
    assert resp.speak_target() == "note3"


def _volume_bin(tmp_path, monkeypatch, level=40, fail=False):
    """A fake netaudio: `volume` prints the level, `volume N` records N and returns it."""
    path = tmp_path / "netaudio"
    state = tmp_path / "volume"
    state.write_text(str(level), encoding="utf-8")
    set_levels = []

    def run(cmd, **k):
        if cmd[1:] == ["volume"]:
            return Done(0, state.read_text(encoding="utf-8") + "\n")
        if cmd[1] == "volume" and len(cmd) == 3:
            if fail:
                return Done(2)
            set_levels.append(int(cmd[2]))
            state.write_text(cmd[2], encoding="utf-8")
            return Done(0, cmd[2] + "\n")
        raise AssertionError(cmd)

    monkeypatch.setattr(resp, "VOLUME_BIN", path)
    monkeypatch.setattr(resp.subprocess, "run", run)
    return set_levels


def test_a_spoken_request_sets_the_speaker_volume(tmp_path, monkeypatch):
    site, _work = _site(tmp_path)
    levels = _volume_bin(tmp_path, monkeypatch, level=40)
    assert resp.reply("громкость на 30", "ru", site) == "Громкость 30 процентов."
    assert levels == [30]
    assert resp.reply("сделай потише", "ru", site) == "Громкость 10 процентов."
    assert resp.reply("громче", "ru", site) == "Громкость 30 процентов."
    assert levels == [30, 10, 30]
    assert resp.reply("volume 30", "en", site) == "Speaker volume 30 percent."


def test_a_volume_request_stays_between_the_floor_and_half(tmp_path, monkeypatch):
    """Voice never silences the speaker and never goes above half: 100 is far too loud here."""
    site, _work = _site(tmp_path)
    levels = _volume_bin(tmp_path, monkeypatch, level=10)
    assert resp.reply("громкость на 0", "ru", site) == "Громкость 5 процентов."
    assert resp.reply("громкость на 90", "ru", site) == "Громкость 50 процентов."
    assert resp.reply("громкость на 100", "ru", site) == "Громкость 50 процентов."
    assert levels == [5, 50, 50]


def test_a_dry_run_says_the_level_and_changes_nothing(tmp_path, monkeypatch):
    site, _work = _site(tmp_path)
    levels = _volume_bin(tmp_path, monkeypatch, level=40)
    assert resp.reply("громкость на 30", "ru", site, dry_run=True) == "Громкость будет 30 процентов."
    assert levels == []


def test_an_unwritable_volume_is_refused_honestly(tmp_path, monkeypatch):
    site, _work = _site(tmp_path)
    _volume_bin(tmp_path, monkeypatch, fail=True)
    assert resp.reply("громкость на 30", "ru", site) == "Не смогла изменить громкость."


def test_volume_phrases_are_read_by_the_household_boundary():
    assert resp.ht.asks_volume("сделай потише") and not resp.ht.asks_volume("который час")
    assert resp.ht.volume_level("громкость на 30") == 30
    assert resp.ht.volume_level("сделай потише") is None
    assert resp.ht.volume_level("20 минут") is None


def test_a_hearing_check_gets_a_template_yes(tmp_path):
    # 2026-12-19 20:50Z: "вы меня слышите или нет" went to the model and came back "Да, слышу вас хорошо"
    for said in ("вы меня слышите или нет", "ты меня слышишь?", "Can you hear me"):
        assert resp.ht.hearing_check(resp.ht.tidy(said)), said
    assert not resp.ht.hearing_check("ты не слышала")
    assert not resp.ht.hearing_check("ты не слышишь меня, я же говорю")
    assert resp.reply("вы меня слышите или нет", "ru", tmp_path, now=1797713440.0,
                      context=[], dry_run=True) == "Да, слышу вас."

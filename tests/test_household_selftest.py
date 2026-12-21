"""Quiet-room self-test: gate, comparison, calibration row and auto trigger (no audio, no devices)."""
import importlib.util
import json
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def _load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


hs = _load("household_selftest")
hr = _load("household_responder")
ah = _load("audio_hint")


def _write_status(site, state="LISTENING", now=None, error=None):
    now = time.time() if now is None else now
    (site / hs.WORK).mkdir(parents=True, exist_ok=True)
    (site / hs.WORK / hs.STATUS_NAME).write_text(json.dumps(
        {"t": now, "state": state, "capture_error": error, "coverage_state": "GREEN"}), encoding="utf-8")


def _append_rows(site, rows):
    p = site / hs.WORK / hs.AUDIO_LOG
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def _quiet_room(site, now=None):
    now = time.time() if now is None else now
    _write_status(site, now=now)
    _append_rows(site, [{"t": now - 28 + i * 7, "status": "NO_SPEECH", "rms": 80 + i * 5,
                         "engine": "gigaam", "words": 0} for i in range(4)])
    return now


def test_quiet_report_refuses_loud_tv_without_transcribed_words(tmp_path):
    now = time.time()
    _write_status(tmp_path, now=now)
    _append_rows(tmp_path, [{"t": now - 20, "status": "NO_SPEECH", "rms": 900},
                            {"t": now - 13, "status": "NO_SPEECH", "rms": 1100},
                            {"t": now - 6, "status": "NO_SPEECH", "rms": 950}])
    out = hs.quiet_report(tmp_path, now)
    assert out["quiet"] is False and "above" in out["reason"]


def test_quiet_report_refuses_speech_flags_lock_and_missing_evidence(tmp_path):
    now = time.time()
    _write_status(tmp_path, now=now)
    _append_rows(tmp_path, [{"t": now - 20, "status": "NO_SPEECH", "rms": 80},
                            {"t": now - 13, "status": "NO_SPEECH", "rms": 90},
                            {"t": now - 6, "status": "NO_HINT", "rms": 120, "words": 2}])
    assert hs.quiet_report(tmp_path, now)["quiet"] is False
    # no fewer than two rows is UNKNOWN, not quiet
    other = tmp_path / "short"
    _write_status(other, now=now)
    _append_rows(other, [{"t": now - 6, "status": "NO_SPEECH", "rms": 80}])
    assert hs.quiet_report(other, now)["quiet"] is False
    # stale status is UNKNOWN
    stale = tmp_path / "stale"
    _write_status(stale, now=now - 300)
    _append_rows(stale, [{"t": now - 20, "status": "NO_SPEECH", "rms": 80},
                         {"t": now - 13, "status": "NO_SPEECH", "rms": 80}])
    assert hs.quiet_report(stale, now)["quiet"] is False
    # a quiet flag refuses immediately
    (tmp_path / hs.WORK / "quiet.flag").write_text("1")
    assert hs.quiet_report(tmp_path, now)["reason"] == "quiet flag present"
    (tmp_path / hs.WORK / "quiet.flag").unlink()
    # a line in flight refuses
    (tmp_path / hs.WORK / hr.SPEAK_LOCK).write_text(str(now + 30))
    assert hs.quiet_report(tmp_path, now)["quiet"] is False


def test_quiet_report_accepts_a_proven_quiet_room(tmp_path):
    now = _quiet_room(tmp_path)
    out = hs.quiet_report(tmp_path, now)
    assert out["quiet"] is True and out["rows"] == 4 and out["noise_floor_rms"] == 87.5


def test_selftest_rows_are_not_room_speech(tmp_path):
    now = _quiet_room(tmp_path)
    _append_rows(tmp_path, [{"t": now - 3, "status": "SELFTEST", "rms": 900,
                             "words": 7, "stored": "selftest"}])
    assert hs.quiet_report(tmp_path, now)["quiet"] is True
    assert hs._last_speech_time(tmp_path, now) is None


def test_compare_word_accuracy_and_character_similarity():
    exact = hs.compare("Проверка слуха: раз, два, три!", "проверка слуха раз два три")
    assert exact["word_accuracy"] == 1.0 and exact["char_similarity"] == 1.0
    partial = hs.compare("раз два три четыре пять", "раз два пять")
    assert 0.5 <= partial["word_accuracy"] < 1.0
    assert hs.compare("раз два три", "")["word_accuracy"] == 0.0


def test_run_plays_a_known_phrase_and_records_calibration(tmp_path, monkeypatch):
    now = _quiet_room(tmp_path)
    played = []

    def fake_play(text):
        played.append(text)
        doc = json.loads((tmp_path / hs.WORK / hs.WINDOW_NAME).read_text())
        with (tmp_path / hs.WORK / hs.CAPTURE_NAME).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": time.time(), "id": doc["id"],
                                 "text": text}) + "\n")
        return 0

    monkeypatch.setattr(hs, "play_note3", fake_play)
    monkeypatch.setattr(hs, "PLAYERS", {"note3": fake_play, "bose": lambda t: 1})
    monkeypatch.setattr(hs.time, "sleep", lambda s: None)
    out = hs.run(tmp_path, via="note3", timeout=0.2, settle_s=0, now=now)
    assert out["ok"] is True and out["ran"] is True
    assert out["tests"][0]["word_accuracy"] == 1.0  # "проверка слуха раз два три четыре пять"
    assert played == [hs.TEST_PHRASE]
    saved = json.loads((tmp_path / hs.WORK / hs.RESULT_NAME).read_text())
    assert saved["ok"] is True and saved["tests"][0]["via"] == "note3"
    assert saved["calibrated_listener_gate_rms"] == 131.2  # 1.5 * quiet floor 87.5
    history = [json.loads(x) for x in (tmp_path / hs.WORK / hs.HISTORY_NAME).read_text().splitlines()]
    assert len(history) == 1 and history[0]["ok"] is True


def test_run_refuses_a_loud_room_and_does_not_speak(tmp_path, monkeypatch):
    now = time.time()
    _write_status(tmp_path, now=now)
    _append_rows(tmp_path, [{"t": now - 20, "status": "NO_SPEECH", "rms": 1200},
                            {"t": now - 13, "status": "NO_SPEECH", "rms": 1000}])
    monkeypatch.setattr(hs, "PLAYERS", {"note3": lambda t: played.append(t)})
    played = []
    out = hs.run(tmp_path, now=now)
    assert out["ran"] is False and out["status"] == "not-quiet" and played == []
    assert not (tmp_path / hs.WORK / hs.HISTORY_NAME).exists()


def test_both_outputs_are_tested_in_one_run(tmp_path, monkeypatch):
    now = _quiet_room(tmp_path)
    monkeypatch.setattr(hs.time, "sleep", lambda s: None)
    seen = []

    def fake(device):
        def play(text):
            seen.append(device)
            doc = json.loads((tmp_path / hs.WORK / hs.WINDOW_NAME).read_text())
            with (tmp_path / hs.WORK / hs.CAPTURE_NAME).open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"t": time.time(), "id": doc["id"], "text": text}) + "\n")
            return 0
        return play

    monkeypatch.setattr(hs, "PLAYERS", {"note3": fake("note3"), "bose": fake("bose")})
    out = hs.run(tmp_path, via="both", timeout=0.2, settle_s=0, now=now)
    assert seen == ["note3", "bose"] and len(out["tests"]) == 2 and out["ok"] is True


def test_auto_due_requires_recent_speech_a_quiet_room_and_cooldown(tmp_path):
    now = _quiet_room(tmp_path)
    assert hs.auto_due(tmp_path, now)[0] is False  # no speech heard recently: not an active room
    _append_rows(tmp_path, [{"t": now - 3600, "status": "NO_HINT", "rms": 700, "words": 3}])
    assert hs.auto_due(tmp_path, now)[0] is True
    (tmp_path / hs.WORK / hs.RESULT_NAME).write_text(json.dumps({"t": now - 60, "ok": True}))
    assert hs.auto_due(tmp_path, now)[0] is False  # cooldown after a recent test
    (tmp_path / hs.WORK / hs.RESULT_NAME).unlink()
    (tmp_path / hs.WORK / hs.AUTO_NAME).write_text(json.dumps({"t": now - 60}))
    assert hs.auto_due(tmp_path, now)[0] is False  # throttle between attempt starts


def test_the_selftest_window_silences_the_mouth_and_ack(tmp_path):
    now = time.time()
    (tmp_path / hs.WORK).mkdir(parents=True)
    (tmp_path / hs.WORK / hs.WINDOW_NAME).write_text(
        json.dumps({"id": "w1", "since": now - 1, "until": now + 30}), encoding="utf-8")
    rc, target = hr.speak("привет", "ru", tmp_path)
    assert rc == 3 and target in hr.SPEAK_TARGETS
    assert hr.ack(tmp_path, now, now) is None

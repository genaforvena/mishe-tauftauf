"""Pure hint matching for tools/audio_hint.py (no audio, no devices, no site data)."""
import importlib.util
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def load():
    spec = importlib.util.spec_from_file_location("audio_hint", TOOLS / "audio_hint.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["audio_hint"] = mod
    spec.loader.exec_module(mod)
    return mod


VOCAB_RAW = {
    "hint_words": ["mishe", "миша", "мише", "мишка"],
    "stop_words": ["стоп", "stop"],
    "stop_phrases": ["хватит слушать", "stop listening"],
}


def vocab(ah):
    v = {
        "prompt": "x",
        "hint_words": {ah.tok(w) for w in VOCAB_RAW["hint_words"]},
        "stop_words": [ah.tok(w) for w in VOCAB_RAW["stop_words"]],
        "stop_phrases": [tuple(ah.tokens(p)) for p in VOCAB_RAW["stop_phrases"]],
    }
    return v


def test_hint_word_exact_only_not_fuzz():
    ah = load()
    v = vocab(ah)
    assert ah.find_hint("Миша, включи свет", v)[1] == 0
    assert ah.find_hint("Мишка слушай", v) is not None
    # one-letter fuzz is rejected for hint words (the Маша case)
    assert ah.find_hint("Маша, включи свет", v) is None


def test_hint_returns_text_from_hint_word():
    ah = load()
    v = vocab(ah)
    idx, offset, toks = ah.find_hint("привет, Мише, как дела", v)
    assert "привет, Мише, как дела"[offset:].startswith("Мише")


def test_stop_phrases_exact_and_stop_word_fuzz_first_word_only():
    ah = load()
    v = vocab(ah)
    assert ah.is_stop(["хватит", "слушать"], v)
    assert ah.is_stop(["stop", "listening"], v)
    assert ah.is_stop(["стоп"], v)
    assert ah.is_stop(["стоб"], v)  # one letter of fuzz on a stop word
    assert not ah.is_stop(["с", "тобой"], v)  # 'с тобой' is not a stop
    assert not ah.is_stop(["хватит"], v)  # half of a phrase is not a stop
    assert not ah.is_stop(["расскажи", "стоп"], v)  # stop word must lead


def test_edit_distance():
    ah = load()
    assert ah.edit_distance("стоп", "стоб") == 1
    assert ah.edit_distance("стоп", "стоп") == 0
    assert ah.edit_distance("стоп", "с тобой") > 1


def test_vocabulary_loader_fails_closed(tmp_path):
    ah = load()
    d = tmp_path / "spatial" / "work" / "household"
    d.mkdir(parents=True)
    try:
        ah.load_vocabulary(tmp_path)
        raise AssertionError("missing vocabulary must fail")
    except OSError:
        pass
    (d / "hint_vocabulary.json").write_text('{"prompt": "x"}')
    try:
        ah.load_vocabulary(tmp_path)
        raise AssertionError("partial vocabulary must fail")
    except ValueError:
        pass


def test_transcribe_refuses_auto_language():
    # base on real English collapsed to Chinese under -l auto (98.9% error): language must be pinned.
    import pytest
    with pytest.raises(ValueError):
        load().transcribe(Path("unused.wav"), "prompt", "auto")


def test_prompt_file_overrides_json_prompt(tmp_path):
    ah = load()
    d = tmp_path / "spatial" / "work" / "household"
    d.mkdir(parents=True)
    full = {
        "prompt": "old json prompt",
        "hint_words": ["mishe"],
        "stop_words": ["stop"],
        "stop_phrases": ["stop listening"],
    }
    import json as _json
    (d / "hint_vocabulary.json").write_text(_json.dumps(full))
    assert ah.load_vocabulary(tmp_path)["prompt"] == "old json prompt"
    (d / "whisper-vocab.txt").write_text("Розалия, Rozalia, Роза\n")
    assert ah.load_vocabulary(tmp_path)["prompt"] == "Розалия, Rozalia, Роза"
    (d / "whisper-vocab.txt").write_text("\n")
    try:
        ah.load_vocabulary(tmp_path)
        raise AssertionError("empty prompt file must fail closed")
    except ValueError:
        pass


def test_short_call_is_one_clause_after_the_wake_word():
    ah = load()
    # a call: the wake word, then one short clause
    assert ah.is_short_call("Миша, включи свет")
    assert ah.is_short_call("Миша, добрый день")
    assert ah.is_short_call("Миша")
    # talk about the room is not a call, and its text is not kept
    assert not ah.is_short_call("Миша, добрый день, мы смотрим футбол")
    assert not ah.is_short_call("Миша расскажи мне про все что было в прошлую субботу вечером у нас дома")


def test_wake_word_inside_talk_is_not_a_hint_at_utterance_start():
    ah = load()
    v = vocab(ah)
    # the call decision in classify requires the hint word to open the utterance
    found = ah.find_hint("ага ну и Миша сказал что придёт", v)
    assert found is not None and found[0] != 0
    found = ah.find_hint("Миша включи свет", v)
    assert found is not None and found[0] == 0


def test_window_chains_one_detached_call_watcher_pass(tmp_path, monkeypatch):
    ah = load()
    site = tmp_path
    (site / "spatial" / "work" / "household").mkdir(parents=True)
    launched = []

    class FakePopen:
        def __init__(self, argv, **kw):
            launched.append((argv, kw))

    monkeypatch.setattr(ah.subprocess, "Popen", FakePopen)
    ah.chain_call_watcher(site)
    assert len(launched) == 1
    argv, kw = launched[0]
    assert argv[1].endswith("household_call_watcher.py") and argv[2:] == ["once", "--site", str(site)]
    assert kw["start_new_session"] is True and kw["stdin"] is not None

def test_chain_prefers_current_pin_over_pruned_release(tmp_path, monkeypatch):
    # regression (Dec 2026): a resident listener in a pruned release chained passes that died
    # opening the dead release's watcher; the chain must resolve via runtime/current.
    ah = load()
    site = tmp_path
    (site / "spatial" / "work" / "household").mkdir(parents=True)
    pinned = site / "runtime" / "current" / "tools"
    pinned.mkdir(parents=True)
    (pinned / "household_call_watcher.py").write_text("# pinned\n")
    launched = []

    class FakePopen:
        def __init__(self, argv, **kw):
            launched.append(argv)

    monkeypatch.setattr(ah.subprocess, "Popen", FakePopen)
    ah.chain_call_watcher(site)
    assert launched[0][1] == str(pinned / "household_call_watcher.py")


def test_watcher_script_falls_back_to_sibling(tmp_path):
    ah = load()
    assert ah.watcher_script(tmp_path).name == "household_call_watcher.py"
    assert ah.watcher_script(tmp_path).is_file()


def test_chain_failure_never_raises_into_the_listener(tmp_path, monkeypatch, capsys):
    ah = load()
    site = tmp_path
    (site / "spatial" / "work" / "household").mkdir(parents=True)

    def boom(*a, **k):
        raise OSError("no such interpreter")

    monkeypatch.setattr(ah.subprocess, "Popen", boom)
    ah.chain_call_watcher(site)  # must not raise
    assert "call-watcher not started" in capsys.readouterr().err


def test_transcribe_does_not_stack_nice_on_the_unit_nice(tmp_path, monkeypatch):
    # The listener unit already runs at Nice=10; a second nice here made whisper nice 19.
    ah = load()
    seen = {}

    class Done:
        returncode = 0

        def communicate(self, timeout=None):
            return "ok", ""

    def fake_popen(argv, **kw):
        seen["argv"] = argv
        seen["session"] = kw.get("start_new_session")
        return Done()

    monkeypatch.setattr(ah.subprocess, "Popen", fake_popen)
    assert ah.transcribe(tmp_path / "a.wav", "vocab", "ru") == "ok"
    assert seen["argv"][0] != "nice"
    assert "nice" not in seen["argv"]
    assert seen["session"] is True


def test_transcribe_caps_whisper_threads(tmp_path, monkeypatch):
    # whisper.cpp defaults to 4 threads; the tiny model costs more CPU that way
    # (2.41 vs 1.65 CPU-s measured), and this host is shared and throttled.
    ah = load()
    seen = {}

    class Done:
        returncode = 0

        def communicate(self, timeout=None):
            return "ok", ""

    def fake_popen(argv, **kw):
        seen["argv"] = argv
        return Done()

    monkeypatch.setattr(ah.subprocess, "Popen", fake_popen)
    ah.transcribe(tmp_path / "a.wav", "vocab", "ru")
    assert seen["argv"][-2:] == ["-t", ah.WHISPER_THREADS]


def test_transcribe_timeout_kills_the_whole_group_and_leaves_no_orphan(tmp_path, monkeypatch):
    # Regression: subprocess.run(timeout=) killed only the wrapper; its flock
    # waiter survived and later ran whisper for nobody.
    ah = load()
    pidfile = tmp_path / "child.pid"
    fake = tmp_path / "fake-whisper"
    fake.write_text(
        "#!/bin/sh\n"
        f"sleep 300 & echo $! > {pidfile}\n"
        "wait\n")
    fake.chmod(0o755)
    monkeypatch.setattr(ah, "WHISPER", str(fake))
    monkeypatch.setattr(ah, "WHISPER_TIMEOUT_S", 1)
    import pytest
    with pytest.raises(ah.subprocess.TimeoutExpired):
        ah.transcribe(tmp_path / "a.wav", "vocab", "ru")
    child = int(pidfile.read_text())
    import os, time
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("background child survived the timeout")


def test_emit_trims_the_log_to_the_newest_whole_lines(tmp_path, monkeypatch):
    import json
    ah = load()
    monkeypatch.setattr(ah, "AUDIO_KEEP_BYTES", 200)
    site = tmp_path
    path = ah.out_dir(site) / "audio.jsonl"
    emitted = []
    for i in range(40):
        ah.emit(site, {"t": float(i), "status": "NO_SPEECH"})
        emitted.append(len(json.dumps({"t": float(i), "status": "NO_SPEECH"}, sort_keys=True)) + 1)
        # trimmed at 2x the bound: one row past it before the next emit trims again
        assert path.stat().st_size < 2 * ah.AUDIO_KEEP_BYTES + emitted[-1]
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert 0 < len(rows) < 40 and rows[-1]["t"] == 39.0  # whole lines, newest kept


def test_trim_drops_a_torn_line_instead_of_keeping_it(tmp_path, monkeypatch):
    import json
    ah = load()
    monkeypatch.setattr(ah, "AUDIO_KEEP_BYTES", 200)
    path = tmp_path / "audio.jsonl"
    good = [json.dumps({"t": float(i), "status": "NO_SPEECH"}, sort_keys=True) for i in range(20)]
    # A corrupted write: NUL padding with one real record inside, no line of its own.
    torn = b"\x00" * 500 + good[5].encode() + b"\x00" * 300
    path.write_bytes(b"\n".join(g.encode() for g in good[:10]) + b"\n" + torn + b"\n"
                     + b"\n".join(g.encode() for g in good[10:]) + b"\n")
    ah.trim(path)
    lines = path.read_bytes().split(b"\n")[:-1]
    assert lines, "the trim kept the good rows"
    for line in lines:
        assert b"\x00" not in line
        assert isinstance(json.loads(line), dict)
    assert json.loads(lines[-1])["t"] == 19.0  # newest row kept


def _wav(path, samples, rate=16000):
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(int(x).to_bytes(2, "little", signed=True) for x in samples))
    return path


def test_gate_wav_is_local_and_matches_the_energy_thresholds(tmp_path, monkeypatch):
    ah = load()
    monkeypatch.setenv("MWF_ENERGY", "300")
    loud = _wav(tmp_path / "loud.wav", [900] * 16000)
    quiet = _wav(tmp_path / "quiet.wav", [180] * 16000)
    short = _wav(tmp_path / "short.wav", [900] * 1000)
    assert ah.gate_wav(loud) == "PASS"
    assert ah.gate_wav(quiet) == "DROP energy: silence (RMS 180 < threshold 300)"
    assert ah.gate_wav(short) == "DROP energy: too-short (1000 samples < 3200)"
    assert ah.gate_wav(tmp_path / "missing.wav").startswith("DROP energy: wav-read-error")


def test_selftest_window_matches_segments_overlapping_its_interval(tmp_path):
    ah = load()
    (ah.out_dir(tmp_path) / ah.SELFTEST_WINDOW).write_text(
        '{"id":"w1","since":1000,"until":1020}\n', encoding="utf-8")
    assert ah.selftest_window(tmp_path, 1010)["id"] == "w1"
    assert ah.selftest_window(tmp_path, 1028)["id"] == "w1"  # 8 s segment starting at 1020
    assert ah.selftest_window(tmp_path, 999) is None
    assert ah.selftest_window(tmp_path, 1029) is None
    (ah.out_dir(tmp_path) / ah.SELFTEST_WINDOW).write_text('{"id":"","since":1,"until":2}')
    assert ah.selftest_window(tmp_path, 2) is None


def test_chain_if_confirm_pending_chains_only_while_the_confirmation_is_fresh(tmp_path, monkeypatch):
    import os
    import time
    ah = load()
    site = tmp_path
    launched = []
    monkeypatch.setattr(ah, "chain_call_watcher", lambda s: launched.append(s))
    pending = ah.out_dir(site) / "pending-confirm.json"
    now = time.time()
    assert ah.chain_if_confirm_pending(site, now=now) is False
    pending.write_text("{}\n", encoding="utf-8")
    os.utime(pending, (now - 10, now - 10))
    assert ah.chain_if_confirm_pending(site, now=now) is True
    assert launched == [site]
    os.utime(pending, (now - 181, now - 181))
    assert ah.chain_if_confirm_pending(site, now=now) is False
    assert launched == [site]

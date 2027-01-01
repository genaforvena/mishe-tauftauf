"""The call watcher: a spoken name in the text-around-us stream wakes the speaker mind, once."""
import importlib.util
import sys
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
cw = _load("household_call_watcher")
sys.path.insert(0, str(TOOLS.parent / "src"))
from mishe_tauftauf import text_around_us as tau  # noqa: E402

NOW = 1794069300.0


class Done:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _site(tmp_path, monkeypatch):
    """A temp site whose speaker wake is recorded instead of run, and whose ack is silent."""
    (tmp_path / resp.WORK).mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "mishe").write_text("#!/bin/sh\n", encoding="utf-8")
    calls = []
    acks = []

    def fake_run(cmd, **k):
        calls.append((cmd, k))
        return Done(0, "42\n", "")

    monkeypatch.setattr(cw.subprocess, "run", fake_run)
    monkeypatch.setattr(resp, "ack", lambda site, t, now=None, dry_run=False: acks.append((t, dry_run)) or {"t": t})
    # Default router state in these tests: System 1 unavailable -> today's full wake.
    monkeypatch.setattr(cw.hi, "_claude_runner", lambda prompt, timeout=9.0: (1, "", 0.0))
    return tmp_path, calls, acks


def _cursor(site):
    return cw.load_cursor(site)


def test_first_pass_starts_from_now_and_never_replays_history(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    assert tau.accept(site, NOW - 30, "миша, привет", "") == "stored"
    out = cw.once(site, now=NOW)
    assert out == [{"action": "start", "cursor": NOW - 30}]  # newest row on disk, not a wake
    assert calls == [] and acks == []


def test_a_named_call_says_yes_and_sends_the_stream_to_the_speaker(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)  # empty first pass: cursor starts before the call
    assert tau.accept(site, NOW - 20, "мы смотрим футбол", "") == "stored"
    assert tau.accept(site, NOW - 5, "миша, который час", "") == "stored"
    out = cw.once(site, now=NOW)
    assert acks == [(NOW - 5, False)]
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd[0] == str(site / "bin" / "mishe")
    assert cmd[1:] == ["append", "--source", "household-talk"]
    message = kwargs["input"]
    assert message.startswith("[dm] to=speaker\n")
    assert "Mishe was called" in message
    assert "миша, который час" in message and "мы смотрим футбол" in message
    assert "private/text-around-us" in message
    assert out[-1]["action"] == "wake-speaker" and out[-1]["ack"] is True
    assert _cursor(site) == NOW - 5
    # the same call is not sent twice
    assert cw.once(site, now=NOW + 1) == []
    assert len(calls) == 1 and len(acks) == 1


def test_unaddressed_talk_only_advances_the_cursor(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    assert tau.accept(site, NOW - 10, "мы смотрим телевизор", "") == "stored"
    assert cw.once(site, now=NOW) == []
    assert calls == [] and acks == [] and _cursor(site) == NOW - 10


def test_quiet_consumes_a_call_without_ack_or_wake(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    (site / resp.WORK / "quiet.flag").write_text("1\n", encoding="utf-8")
    tau.accept(site, NOW - 5, "миша, привет", "")
    out = cw.once(site, now=NOW)
    assert out[-1] == {"t": NOW - 5, "action": "skip", "reason": "quiet"}
    assert calls == [] and acks == [] and _cursor(site) == NOW - 5


def test_an_ack_clip_row_does_not_mask_the_call_that_triggered_it(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    # a played ack sits just after the call row; it must not make the call look like own voice
    resp.log_exchange(site, {"t": NOW - 4.0, "heard": NOW - 5, "kind": "ack", "target": "bose"}, NOW)
    tau.accept(site, NOW - 5, "миша, слышишь", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "wake-speaker" and len(calls) == 1


def test_mishe_own_spoken_voice_does_not_wake_it(tmp_path, monkeypatch):
    """A transcript row cut while Mishe itself spoke (it contains the name) must not wake it."""
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    resp.log_exchange(site, {"t": NOW - 10, "end": NOW - 6, "kind": "spoken", "target": "bose",
                             "lang": "ru", "reply": "Я Миша."}, NOW)
    tau.accept(site, NOW - 8, "я миша", "")
    assert cw.once(site, now=NOW) == []
    assert calls == [] and acks == []


def test_a_failed_send_leaves_the_call_for_the_next_pass(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    tau.accept(site, NOW - 5, "миша, помоги", "")
    monkeypatch.setattr(cw.subprocess, "run", lambda cmd, **k: Done(1, "", "boom"))
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "failed"
    assert _cursor(site) == NOW - 60
    # next pass succeeds and wakes the speaker once
    monkeypatch.setattr(cw.subprocess, "run", lambda cmd, **k: calls.append((cmd, k)) or Done(0, "43\n", ""))
    out = cw.once(site, now=NOW + 1)
    assert out[-1]["action"] == "wake-speaker" and len(calls) == 1


def test_dry_run_wakes_and_acks_nothing(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    tau.accept(site, NOW - 5, "миша, который час", "")
    out = cw.once(site, dry_run=True, now=NOW)
    assert out[-1]["action"] == "dry-run" and "миша, который час" in out[-1]["message"]
    assert calls == [] and _cursor(site) == NOW - 60


def test_wake_words_cover_heard_variants_not_masha():
    for said in ("миша", "Мише", "mishe", "mishy", "meshie", "скажи мише"):
        assert resp.ht.names_mishe(said), said
    for said in ("Маша пришла", "мы смотрим футбол"):
        assert not resp.ht.names_mishe(said), said


def test_fused_call_wakes_and_lookalikes_do_not():
    """The transcriber fuses the call into the previous word ("даамиша"); a surname holding
    the short hint ("Мишин") and English "misery" (contains "mishe") must not wake the mind."""
    assert resp.ht.names_mishe("прикольно даамиша а у меня к тебе вопрос")
    assert resp.ht.names_mishe("даамиша")
    assert not resp.ht.names_mishe("Мишин сегодня приедет")
    assert not resp.ht.names_mishe("misery is real")
    # Regression (release 0d757d8d): Cyrillic hints inside longer ordinary words must not wake.
    for said in ("мишура на елке", "мишки в лесу", "мишаня пришёл", "у мишени стрелы"):
        assert not resp.ht.names_mishe(said), said


def test_the_rooms_own_name_forms_wake_it_but_lookalike_words_do_not():
    """Heard calls "мускис"/"муски" and the dialogue name "Муся" wake it, word-exact.

    From the 14-day transcript: "эй мускис мускис" (2026-12-23 04:27Z) and "муски" right
    after "миша сделайте потише", and "Муся, как называется..." addressing Mishe. The same
    corpus holds "мускулы"/"мускулатура" (muscles) and "осуществляющемуся", which contain
    the variants as substrings and must not wake it.
    """
    for said in ("эй мускис мускис", "муски", "Муся, как называется по-английски"):
        assert resp.ht.names_mishe(said), said
    for said in ("как накачивать мускулы", "его мускулатура состоит из людей",
                 "объясняется осуществляющемуся в них действию"):
        assert not resp.ht.names_mishe(said), said


def test_a_later_call_sends_only_the_talk_heard_since_the_last_answer(tmp_path, monkeypatch):
    """Being called again must not re-send (and so re-answer) the exchange already answered."""
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 120)
    tau.accept(site, NOW - 60, "миша, который час", "")
    tau.accept(site, NOW - 50, "уже четыре", "")
    assert cw.once(site, now=NOW - 40)[-1]["action"] == "wake-speaker"
    tau.accept(site, NOW - 10, "миша, а теперь про погоду", "")
    out = cw.once(site, now=NOW)
    message = calls[-1][1]["input"]
    assert out[-1]["action"] == "wake-speaker"
    assert "про погоду" in message
    assert "который час" not in message and "уже четыре" not in message


def test_two_calls_in_one_pass_both_wake_and_get_their_own_context(tmp_path, monkeypatch):
    """A transcript backlog can deliver several calls together; none is consumed unseen."""
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 120)
    tau.accept(site, NOW - 60, "миша, первый вопрос", "")
    tau.accept(site, NOW - 55, "ответ на первый", "")
    tau.accept(site, NOW - 20, "миша, второй вопрос", "")
    tau.accept(site, NOW - 15, "ответ на второй", "")
    out = cw.once(site, now=NOW)
    wakes = [d for d in out if d["action"] == "wake-speaker"]
    assert len(wakes) == 2 and [d["t"] for d in wakes] == [NOW - 60, NOW - 20]
    assert acks == [(NOW - 60, False), (NOW - 20, False)]
    assert len(calls) == 2
    first, second = calls[0][1]["input"], calls[1][1]["input"]
    assert "первый вопрос" in first and "ответ на первый" in first and "второй" not in first
    assert "второй вопрос" in second and "ответ на второй" in second and "первый" not in second
    assert _cursor(site) == NOW - 15
    assert cw.once(site, now=NOW + 1) == []


def test_a_failed_second_call_is_retried_without_resending_the_first(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 120)
    tau.accept(site, NOW - 60, "миша, первый", "")
    tau.accept(site, NOW - 20, "миша, второй", "")
    attempts = {"n": 0}

    def flaky(cmd, **k):
        attempts["n"] += 1
        calls.append((cmd, k))
        return Done(1, "", "boom") if attempts["n"] == 2 else Done(0, "43\n", "")

    monkeypatch.setattr(cw.subprocess, "run", flaky)
    out = cw.once(site, now=NOW)
    assert [d["action"] for d in out] == ["wake-speaker", "failed"]
    assert _cursor(site) == NOW - 60  # first call consumed, second stays fresh
    out = cw.once(site, now=NOW + 1)
    assert [d["action"] for d in out] == ["wake-speaker"]
    assert attempts["n"] == 3
    assert "второй" in calls[-1][1]["input"] and "первый" not in calls[-1][1]["input"]


def test_the_dm_header_names_the_rows_it_carries_not_a_fixed_window(tmp_path, monkeypatch):
    """A context longer than the row cap is labelled with its real span and a cut notice."""
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 7200)
    # 100 rows inside the lookback hour, then the call 5 s ago: the cap carries the newest 80.
    for i in range(100):  # 10 s apart: inside the stream's 8 s duplicate window none merges
        tau.accept(site, NOW - 3500 + 10 * i, f"болтовня номер {i}", "")
    tau.accept(site, NOW - 5, "миша, ты здесь", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "wake-speaker"
    message = calls[-1][1]["input"]
    head = message.splitlines()[2]
    assert "80 rows, 21 rows not shown" in head
    assert "болтовня номер 21" in message and "болтовня номер 20" not in message
    assert "миша, ты здесь" in message
    assert "last 3 min" not in message


def test_a_call_after_a_long_quiet_stretch_carries_the_talk_before_the_last_hour(tmp_path, monkeypatch):
    """The lookback follows the last answer, not a fixed hour: 80 min of talk is still sent."""
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 7200)
    tau.accept(site, NOW - 5400, "миша, первый вопрос", "")
    assert cw.once(site, now=NOW - 5000)[-1]["action"] == "wake-speaker"
    tau.accept(site, NOW - 4800, "мы обсуждали поездку", "")
    # 80 min later, with no room talk in between: that row is older than an hour at the
    # next call but newer than the last answer, so it must reach the next call's DM.
    tau.accept(site, NOW - 5, "миша, ты помнишь", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "wake-speaker"
    message = calls[-1][1]["input"]
    assert "миша, ты помнишь" in message
    assert "не показано" not in message and "not shown" not in message
    assert "мы обсуждали поездку" in message
    assert "первый вопрос" not in message  # already answered


def test_talk_beyond_the_lookback_cap_is_named_not_dropped(tmp_path, monkeypatch):
    """With the last answer over a day back, the DM says the unread span instead of hiding it."""
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 7200)
    tau.accept(site, NOW - 60, "миша, ты здесь", "")
    assert cw.once(site, now=NOW - 50)[-1]["action"] == "wake-speaker"
    cw.save_state(site, NOW - 50, answered=NOW - 26 * 3600)
    tau.accept(site, NOW - 5, "миша, снова", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "wake-speaker"
    head = calls[-1][1]["input"].splitlines()[2]
    assert "talk since the last answer" in head and "not shown" in head


def _pin(site, loaded, pinned):
    """A site whose pin names `pinned` bytes while this process loaded `loaded`."""
    rel = site / "releases" / "older" / "tools"
    rel.mkdir(parents=True)
    (rel / "household_call_watcher.py").write_text(loaded)
    cur = site / "runtime" / "current"
    cur.parent.mkdir(exist_ok=True)
    (cur / "tools").mkdir(parents=True)
    (cur / "tools" / "household_call_watcher.py").write_text(pinned)
    return cur / "tools" / "household_call_watcher.py"


def test_the_loop_follows_the_pin_only_when_the_watcher_bytes_change(tmp_path, monkeypatch):
    """A pin move that changes this file re-execs the loop; identical bytes keep it (no restart)."""
    _pin(tmp_path, "old", "old")
    monkeypatch.setattr(cw, "LOADED_FILE",
                        tmp_path / "releases" / "older" / "tools" / "household_call_watcher.py")
    monkeypatch.setattr(cw, "LOADED_BYTES", b"old")
    assert cw.loaded_release(tmp_path) == "older"
    assert cw.pin_reload_due(tmp_path) is None  # same bytes under the pin: nothing superseded
    (tmp_path / "runtime" / "current" / "tools" / "household_call_watcher.py").write_text("new")
    assert cw.pin_reload_due(tmp_path) == (
        tmp_path / "runtime" / "current" / "tools" / "household_call_watcher.py")
    # An unreadable pinned copy or no import bytes is no evidence: no reload.
    (tmp_path / "runtime" / "current" / "tools" / "household_call_watcher.py").unlink()
    assert cw.pin_reload_due(tmp_path) is None


def test_a_checkout_run_never_reloads_onto_the_pin(tmp_path, monkeypatch):
    monkeypatch.setattr(cw, "LOADED_FILE", tmp_path / "repo" / "tools" / "household_call_watcher.py")
    monkeypatch.setattr(cw, "LOADED_BYTES", b"checkout")
    _pin(tmp_path, "old", "new")
    assert cw.loaded_release(tmp_path) is None
    assert cw.pin_reload_due(tmp_path) is None


def test_the_loop_follows_a_helper_module_change_under_an_identical_watcher(tmp_path, monkeypatch):
    """2026-12-23: a pin changed household_text.py only; the loop must still reload onto it.

    The wake-name rule lives in household_text, imported once at start, so comparing only
    this script's bytes kept the old rule running after the pin moved.
    """
    pinned = _pin(tmp_path, "same", "same")
    cur = pinned.parent
    monkeypatch.setattr(cw, "LOADED_FILE",
                        tmp_path / "releases" / "older" / "tools" / "household_call_watcher.py")
    monkeypatch.setattr(cw, "LOADED_BYTES", b"same")
    monkeypatch.setattr(cw, "LOADED_HELPERS", {"household_text.py": b"old rule"})
    (cur / "household_text.py").write_bytes(b"old rule")
    assert cw.pin_reload_due(tmp_path) is None  # helper matches: nothing superseded
    (cur / "household_text.py").write_bytes(b"new rule")
    assert cw.pin_reload_due(tmp_path) == pinned
    # A missing pinned helper is no evidence: no reload on a guess.
    (cur / "household_text.py").unlink()
    assert cw.pin_reload_due(tmp_path) is None


def test_the_loop_reexecs_after_the_pass_and_releases_the_lock_first(tmp_path, monkeypatch):
    """main()'s loop follows the pin after a pass; a refused exec keeps the lock and the loop."""
    site, calls, acks = _site(tmp_path, monkeypatch)
    pinned = _pin(site, "old", "new")
    monkeypatch.setattr(cw, "LOADED_FILE", site / "releases" / "older" / "tools" / "household_call_watcher.py")
    monkeypatch.setattr(cw, "LOADED_BYTES", b"old")
    order = []

    def fake_once(site_, dry_run, now):
        order.append(("pass", fcntl_flock_held(site_)))
        return []

    def fcntl_flock_held(site_):
        import fcntl
        with (site_ / cw.WORK / cw.LOCK).open("a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(fh, fcntl.LOCK_UN)
            return False

    def fake_exec(script, argv):
        order.append(("exec", str(script), list(argv)))
        raise SystemExit(0)

    def fake_sleep(_s):
        order.append(("sleep",))

    monkeypatch.setattr(cw, "_once", fake_once)
    monkeypatch.setattr(cw, "exec_pinned", fake_exec)
    monkeypatch.setattr(cw.time, "sleep", fake_sleep)
    try:
        cw.main(["loop", "--site", str(site), "--interval", "0"])
    except SystemExit:
        pass
    assert order[0] == ("pass", True)  # the pass runs under the lock
    assert order[1][0] == "exec" and order[1][1] == str(pinned)
    assert order[1][2] == ["loop", "--site", str(site), "--interval", "0"]  # argv replayed


def _intent_rows(site):
    import json
    p = site / cw.hi.LOG_PATH
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_system0_device_phrase_sets_volume_without_a_model_or_wake(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    model_called = []
    monkeypatch.setattr(cw.hi, "_claude_runner", lambda p, timeout=9.0: model_called.append(1) or (1, "", 0.0))
    tau.accept(site, NOW - 5, "миша, громкость 65", "")
    out = cw.once(site, now=NOW)
    assert model_called == [] and acks == []
    assert out[-1]["action"] == "device" and out[-1]["detail"] == "volume=65"
    cmds = [c[0] for c in calls]
    assert all(c[0] == str(cw.hi.NEAUDIO) for c in cmds)
    assert cmds[-1][1:] == ["volume", "65"]
    rows = _intent_rows(site)
    assert rows[-1]["intent"] == "device" and rows[-1]["action"] == "device"
    assert rows[-1]["model"] is None and rows[-1]["latency_s"] == 0.0
    assert _cursor(site) == NOW - 5


def test_device_stop_sets_quiet_flag_and_failed_device_falls_back_to_wake(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    tau.accept(site, NOW - 20, "миша, тихо", "")
    out = cw.once(site, now=NOW - 10)
    assert out[-1]["action"] == "device" and out[-1]["detail"] == "quiet.flag"
    assert (site / resp.WORK / resp.QUIET_FLAG).exists()
    assert acks == [] and calls == []
    (site / resp.WORK / resp.QUIET_FLAG).unlink()
    monkeypatch.setattr(cw.subprocess, "run",
                        lambda cmd, **k: Done(1, "", "no bridge") if "volume" in cmd
                        else Done(0, "42\n", ""))
    tau.accept(site, NOW - 5, "миша, громкость 55", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "wake-speaker" and acks == [(NOW - 5, False)]
    assert _intent_rows(site)[-1]["intent"] == "unsure"
    assert _intent_rows(site)[-1]["action"] == "wake"


def test_chat_intent_speaks_a_reply_without_ack_or_wake(tmp_path, monkeypatch):
    import json
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    said = []
    monkeypatch.setattr(resp, "speak",
                        lambda text, lang, site_, target=None: said.append((text, lang)) or (0, "bose"))
    reply = json.dumps({"intent": "chat", "reply": "Всё хорошо, спасибо.", "confidence": 0.9})
    monkeypatch.setattr(cw.hi, "_claude_runner", lambda p, timeout=9.0: (0, reply, 1.3))
    tau.accept(site, NOW - 5, "миша, как дела", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "speak" and out[-1]["intent"] == "chat"
    assert said == [("Всё хорошо, спасибо.", "ru")]
    assert acks == [] and calls == [] and _cursor(site) == NOW - 5
    row = _intent_rows(site)[-1]
    assert row["intent"] == "chat" and row["action"] == "speak"
    assert row["model"] == cw.hi.MODEL and row["latency_s"] == 1.3


def test_nothing_intent_stays_silent_and_consumes_the_call(tmp_path, monkeypatch):
    import json
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    called = []
    out_json = json.dumps({"intent": "nothing", "confidence": 0.9})
    monkeypatch.setattr(cw.hi, "_claude_runner",
                        lambda p, timeout=9.0: called.append(1) or (0, out_json, 0.8))
    tau.accept(site, NOW - 5, "миша по телевизору говорил", "")
    out = cw.once(site, now=NOW)
    assert out[-1] == {"t": NOW - 5, "action": "silent", "intent": "nothing"}
    assert acks == [] and calls == [] and len(called) == 1
    assert _cursor(site) == NOW - 5 and cw.once(site, now=NOW + 1) == []
    assert _intent_rows(site)[-1]["action"] == "silent"


def test_task_intent_wakes_the_mind_with_the_stated_task(tmp_path, monkeypatch):
    import json
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    out_json = json.dumps({"intent": "task", "task": "проверить почту", "reply": "", "confidence": 0.8})
    monkeypatch.setattr(cw.hi, "_claude_runner", lambda p, timeout=9.0: (0, out_json, 1.1))
    tau.accept(site, NOW - 5, "миша, проверь почту", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "wake-speaker" and acks == [(NOW - 5, False)]
    message = calls[-1][1]["input"]
    assert message.startswith("[dm] to=speaker\n")
    assert "System 1 intent: task — проверить почту." in message
    assert "миша, проверь почту" in message


def test_long_lived_asks_aloud_then_wakes_only_after_a_spoken_yes(tmp_path, monkeypatch):
    import json
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    said = []
    monkeypatch.setattr(resp, "speak",
                        lambda text, lang, site_, target=None: said.append(text) or (0, "bose"))
    out_json = json.dumps({"intent": "long_lived", "task": "новая Mishe-plant в гараже",
                           "reply": "Понял: новая Mishe-plant в гараже. Запускать?", "confidence": 0.8})
    model_calls = []
    monkeypatch.setattr(cw.hi, "_claude_runner",
                        lambda p, timeout=9.0: model_calls.append(1) or (0, out_json, 1.2))
    tau.accept(site, NOW - 5, "миша, давай вырастим новый росток", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "confirm" and out[-1]["intent"] == "long_lived"
    assert said == ["Понял: новая Mishe-plant в гараже. Запускать?"]
    assert acks == [] and calls == []
    assert (site / cw.hi.PENDING_PATH).exists()
    # next call is the spoken yes: deterministic, no model, ack + wake with the task
    tau.accept(site, NOW + 10, "миша, да", "")
    out = cw.once(site, now=NOW + 20)
    assert out[-1]["action"] == "wake-speaker" and acks == [(NOW + 10, False)]
    assert len(model_calls) == 1
    message = calls[-1][1]["input"]
    assert "the room confirmed aloud" in message and "новая Mishe-plant в гараже" in message
    assert "owner and a date" in message
    assert not (site / cw.hi.PENDING_PATH).exists()


def test_intent_off_switch_restores_the_full_wake_without_the_model(tmp_path, monkeypatch):
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    (site / cw.hi.OFF_FLAG).write_text("off\n", encoding="utf-8")
    called = []
    monkeypatch.setattr(cw.hi, "_claude_runner", lambda p, timeout=9.0: called.append(1) or (0, "{}", 0.0))
    tau.accept(site, NOW - 5, "миша, привет", "")
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "wake-speaker" and acks == [(NOW - 5, False)]
    assert called == [] and len(calls) == 1
    assert not (site / cw.hi.LOG_PATH).exists()


def test_a_bare_spoken_yes_after_long_lived_confirmation_resolves_the_pending_task(tmp_path, monkeypatch):
    """The room often answers just "да" without the wake name; the pending task must still wake."""
    import json
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    said = []
    monkeypatch.setattr(resp, "speak",
                        lambda text, lang, site_, target=None: said.append(text) or (0, "bose"))
    out_json = json.dumps({"intent": "long_lived", "task": "новая Mishe-plant в гараже",
                           "reply": "Понял: новая Mishe-plant в гараже. Запускать?", "confidence": 0.8})
    model_calls = []
    monkeypatch.setattr(cw.hi, "_claude_runner",
                        lambda p, timeout=9.0: model_calls.append(1) or (0, out_json, 1.2))
    tau.accept(site, NOW - 5, "миша, давай вырастим новый росток", "")
    assert cw.once(site, now=NOW)[-1]["action"] == "confirm"
    assert (site / cw.hi.PENDING_PATH).exists()
    tau.accept(site, NOW + 10, "да", "")
    out = cw.once(site, now=NOW + 20)
    assert out[-1]["action"] == "wake-speaker" and acks == [(NOW + 10, False)]
    assert len(model_calls) == 1
    message = calls[-1][1]["input"]
    assert "the room confirmed aloud" in message and "новая Mishe-plant в гараже" in message
    assert not (site / cw.hi.PENDING_PATH).exists()


def test_a_bare_spoken_no_after_long_lived_confirmation_declines_without_a_model(tmp_path, monkeypatch):
    import json
    site, calls, acks = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    monkeypatch.setattr(resp, "speak", lambda text, lang, site_, target=None: (0, "bose"))
    out_json = json.dumps({"intent": "long_lived", "task": "новая Mishe-plant в гараже",
                           "reply": "Понял: новая Mishe-plant в гараже. Запускать?", "confidence": 0.8})
    model_calls = []
    monkeypatch.setattr(cw.hi, "_claude_runner",
                        lambda p, timeout=9.0: model_calls.append(1) or (0, out_json, 1.2))
    tau.accept(site, NOW - 5, "миша, давай вырастим новый росток", "")
    assert cw.once(site, now=NOW)[-1]["action"] == "confirm"
    tau.accept(site, NOW + 10, "нет", "")
    out = cw.once(site, now=NOW + 20)
    assert out[-1] == {"t": NOW + 10, "action": "silent", "intent": "nothing"}
    assert calls == [] and len(model_calls) == 1
    assert not (site / cw.hi.PENDING_PATH).exists()
    rows = [json.loads(x) for x in (site / cw.hi.LOG_PATH).read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["why"] == "declined long_lived" and rows[-1]["call_t"] == round(NOW + 10, 3)

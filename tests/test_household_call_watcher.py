"""The call watcher answers only recent, answerable calls, once, and never bypasses the responder's gates."""
import importlib.util
import json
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
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def woken(monkeypatch):
    """No test starts a real unit or model; tests read what would have been woken."""
    calls = []
    monkeypatch.setattr(cw.vm, "launch", lambda site, t, rest, lang, now=None: calls.append(rest) or "launched")
    return calls

NOW = 1794069300.0


def _site(tmp_path):
    (tmp_path / resp.WORK).mkdir(parents=True)
    return tmp_path


def _write_rows(site, rows):
    (site / resp.WORK / "audio.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")


def _hint(t, text, lang="ru"):
    return {"status": "HINT", "t": t, "hint": text, "text": text, "lang": lang, "room": "livingroom"}


def test_strip_hint_and_intent():
    assert cw.strip_hint("Миша, который час?") == ("который час?", True)
    assert cw.strip_hint("Mishe, what time is it?") == ("what time is it?", True)
    assert cw.intent(cw.strip_hint("Миша, который час?")[0]) == "time"
    assert cw.intent(cw.strip_hint("Миша, мы смотрим футбол.")[0]) is None
    assert cw.intent("сделай потише") == "volume"
    assert cw.intent("громкость на 30 процентов") == "volume"


def test_media_conversation_is_left_to_the_mind_which_may_stay_silent(tmp_path, monkeypatch, woken):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 5, "Миша, мы с тобой смотрим футбол.")])
    spoke = []
    monkeypatch.setattr(resp, "speak", lambda *a, **k: spoke.append(a) or (0, "bose"))
    out = cw.once(site, now=NOW)
    assert spoke == [] and out == [{"t": NOW - 5, "action": "mind", "result": "launched"}]
    assert woken == ["мы с тобой смотрим футбол."]
    assert cw.once(site, now=NOW) == []  # one wake per call


def test_answerable_call_speaks_once(tmp_path, monkeypatch):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 5, "Миша, который час?")])
    spoke = []
    monkeypatch.setattr(resp, "speak", lambda text, lang, s: spoke.append((text, lang)) or (0, "bose"))
    cw.once(site, now=NOW)
    cw.once(site, now=NOW + 1)  # same row again: must not repeat
    assert len(spoke) == 1 and spoke[0][1] == "ru" and "Сейчас" in spoke[0][0]


def test_stale_call_is_dropped(tmp_path, monkeypatch):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - cw.CALL_MAX_AGE_S - 30, "Миша, который час?")])
    spoke = []
    monkeypatch.setattr(resp, "speak", lambda *a, **k: spoke.append(a) or (0, "bose"))
    assert cw.once(site, now=NOW) == []
    assert spoke == []


def test_quiet_flag_refuses_and_is_not_retried(tmp_path, monkeypatch):
    site = _site(tmp_path)
    (site / resp.WORK / "speech-quiet.json").write_text("{}\n")
    _write_rows(site, [_hint(NOW - 5, "Миша, который час?")])
    called = []
    monkeypatch.setattr(resp.subprocess, "run", lambda *a, **k: called.append(a))
    out = cw.once(site, now=NOW)
    assert called == [] and out[0]["action"] == "refused" and out[0]["rc"] == 3
    assert cw.once(site, now=NOW + 1) == []  # handled, no retry


def test_busy_lock_keeps_call_for_retry(tmp_path, monkeypatch):
    site = _site(tmp_path)
    (site / resp.WORK / "speaking.lock").write_text(str(NOW + 50))
    _write_rows(site, [_hint(NOW - 5, "Миша, который час?")])
    monkeypatch.setattr(resp, "speak", lambda *a, **k: (4, "bose"))
    out = cw.once(site, now=NOW)
    assert out[0]["rc"] == 4
    assert cw.load_state(site)["handled"] == []


def test_dry_run_speaks_nothing_and_keeps_state(tmp_path, monkeypatch):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 5, "Миша, который час?")])
    monkeypatch.setattr(resp, "speak", lambda *a, **k: (_ for _ in ()).throw(AssertionError("spoke")))
    out = cw.once(site, dry_run=True, now=NOW)
    assert out[0]["action"] == "dry-run" and "Сейчас" in out[0]["reply"]
    assert not (site / resp.WORK / cw.STATE).exists()


def test_a_bare_name_gets_no_mind_and_dry_run_wakes_none(tmp_path, woken):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 5, "Миша.")])
    out = cw.once(site, now=NOW)
    assert out[-1]["action"] == "followup" and out[-1]["reason"] == "listening for the request"
    assert woken == []
    _write_rows(site, [_hint(NOW - 4, "Миша, почему небо синее?")])
    assert cw.once(site, dry_run=True, now=NOW)[-1]["intent"] == "mind"
    assert woken == []


def _day(site, rows):
    tau.ensure_private_dir(site)
    path = tau._day_path(site, tau.day_of(NOW))
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def _row(epoch, text):
    return {"epoch": epoch, "t": tau.hhmmss(epoch), "text": text}


def test_the_sentence_after_a_bare_name_is_answered_without_a_second_ack(tmp_path, monkeypatch, woken):
    """Миша [Yes] ... с тобой можно сейчас поговорить? — the request in the next window is the call.

    The exchange then stays open for the rest of the conversation, so a further sentence in
    the window is answered too and only a quiet window closes it.
    """
    site = _site(tmp_path)
    # hint at NOW-10; ack plays at NOW; the next transcript window ends at NOW+7
    _write_rows(site, [_hint(NOW - 10, "Мише")])
    _day(site, [_row(NOW + 7, "с тобой можно сейчас поговорить или нет")])
    monkeypatch.setattr(resp, "ack", lambda *a, **k: {"t": NOW - 10, "action": "ack", "target": "bose"})
    spoke = []
    monkeypatch.setattr(resp, "speak", lambda *a, **k: spoke.append(a) or (0, "bose"))
    cw.once(site, now=NOW)
    assert woken == []
    cw.once(site, now=NOW + 8)
    assert woken == ["с тобой можно сейчас поговорить или нет"]
    assert [c["t"] for c in cw.load_state(site)["open"]] == [NOW - 10]
    _day(site, [_row(NOW + 7, "с тобой можно сейчас поговорить или нет"), _row(NOW + 15, "а еще который час")])
    cw.once(site, now=NOW + 16)
    assert len(spoke) == 1 and "Сейчас" in spoke[0][0]
    cw.once(site, now=NOW + 16 + cw.FOLLOWUP_CALL_S + 1)
    assert cw.load_state(site)["open"] == []


def test_a_bare_name_with_nothing_after_is_closed_as_name_only(tmp_path, monkeypatch):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 30, "Миша")])
    monkeypatch.setattr(resp, "ack", lambda *a, **k: {"t": NOW - 30, "action": "ack", "target": "bose"})
    cw.once(site, now=NOW - 29)
    out = cw.once(site, now=NOW + 1 + cw.FOLLOWUP_CALL_S)  # the conversation window has closed
    assert out[-1]["action"] == "skip" and "no follow-up" in out[-1]["reason"]
    rows = resp._exchanges(site)
    assert [r["kind"] for r in rows if r["kind"] != "ack"] == ["name-only"]
    assert cw.load_state(site)["open"] == []


def test_the_follow_up_does_not_take_mishe_own_voice_for_a_request(tmp_path, monkeypatch, woken):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 10, "Миша")])
    _day(site, [_row(NOW + 1, "да я вас слышу")])  # inside the ack clip's span
    monkeypatch.setattr(resp, "ack", lambda *a, **k: resp.log_exchange(
        site, {"t": round(NOW, 1), "heard": NOW - 10, "kind": "ack", "target": "bose", "end": round(NOW + 2, 1)}, NOW) or None)
    cw.once(site, now=NOW)
    cw.once(site, now=NOW + 8)
    assert woken == []


def test_a_new_named_call_supersedes_an_open_bare_name(tmp_path, monkeypatch, woken):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 10, "Миша"), _hint(NOW - 2, "Миша, почему небо синее?")])
    _day(site, [_row(NOW + 1, "почему небо синее")])
    monkeypatch.setattr(resp, "ack", lambda *a, **k: None)
    cw.once(site, now=NOW)
    assert woken == ["почему небо синее?"]
    assert [c["t"] for c in cw.load_state(site)["open"]] == [NOW - 2]  # only the new call stays open


def test_greeting_plus_room_talk_is_not_a_call():
    # collision guard: a greeting followed by talk about the room is not addressed to Mishe
    rest, had = cw.strip_hint("Миша, Добрый день, мы смотрим футбол.")
    assert had and cw.intent(rest) is None
    assert cw.intent(cw.strip_hint("Миша, добрый день.")[0]) == "greet"


def test_stop_word_sets_room_quiet_and_answers_nothing(tmp_path, monkeypatch):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 3, "Миша, стоп.")])
    spoke = []
    monkeypatch.setattr(resp, "speak", lambda *a, **k: spoke.append(a) or (0, "bose"))
    out = cw.once(site, now=NOW)
    flag = site / resp.WORK / "speech-quiet.json"
    assert spoke == [] and flag.exists() and out[0]["action"] == "quiet"
    assert resp.quiet(site) is True
    flag.unlink()


def test_halt_words_are_stops_too():
    """The household says "остановитесь"/"перестань", not only "стоп" (missed live 2026-12-19)."""
    assert cw.is_stop("остановитесь")
    assert cw.is_stop("перестаньте, пожалуйста")
    assert cw.is_stop("Миша, замолчи")
    assert cw.is_stop("стоп")
    assert not cw.is_stop("что случилось")


def test_an_exchange_is_bounded_so_room_talk_cannot_keep_it_open(tmp_path, monkeypatch):
    """One call, then endless room talk: the exchange ends at the turn cap, not never."""
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 5, "Миша, который час?")])
    monkeypatch.setattr(resp, "speak", lambda *a, **k: (0, "bose"))
    monkeypatch.setattr(cw, "_conversation_signal", lambda *a: None)
    cw.once(site, now=NOW)
    t = NOW
    for _ in range(cw.MAX_TURNS + 2):
        t += 10
        _day(site, [_row(t, "мы смотрим футбол")])
        cw.once(site, now=t + 1)
    assert cw.load_state(site)["open"] == []


def test_dry_run_writes_no_quiet_flag(tmp_path):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 3, "Миша, стоп.")])
    cw.once(site, dry_run=True, now=NOW)
    assert not (site / resp.WORK / "speech-quiet.json").exists()


def test_quiet_flag_is_respected_by_a_chained_pass(tmp_path, monkeypatch):
    # a HINT row appended after a window, one pass, and the humans' quiet flag: nothing is spoken
    site = _site(tmp_path)
    (site / resp.WORK / "speech-quiet.json").write_text('{"by": "test"}\n')
    _write_rows(site, [_hint(NOW - 2, "Миша, который час?")])
    spoke = []
    monkeypatch.setattr(resp.subprocess, "run", lambda *a, **k: spoke.append(a) or (0, "bose"))
    out = cw.once(site, now=NOW)
    assert spoke == [] and out[0]["action"] == "refused"


def test_overlapping_pass_is_skipped_while_lock_is_held(tmp_path, monkeypatch):
    import fcntl
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 5, "Миша, который час?")])
    spoke = []
    monkeypatch.setattr(resp, "speak", lambda *a, **k: spoke.append(a) or (0, "bose"))
    held = (site / resp.WORK / cw.LOCK).open("a")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert cw.once(site, now=NOW) == []
    finally:
        fcntl.flock(held, fcntl.LOCK_UN)
        held.close()
    assert spoke == []
    # the lock is released afterwards: the same call is answered by the next pass
    assert cw.once(site, now=NOW)[0]["action"] == "spoke"


def test_latin_transcriber_variants_are_hint_words():
    assert cw.strip_hint("Meshe, what time is it?") == ("what time is it?", True)
    assert cw.strip_hint("Mishy, where is Ilya") == ("where is Ilya", True)
    assert cw.strip_hint("Mishi, what time is it?") == ("what time is it?", True)
    # one edit only, Latin only, five letters or more: no false hints
    assert cw.is_hint_word("mise") is False
    assert cw.is_hint_word("mishes") is True  # one insertion from mishe: a transcriber variant
    assert cw.is_hint_word("mishaps") is False  # two edits from misha
    assert cw.is_hint_word("маша") is False
    assert cw.strip_hint("Маша, который час?") == ("Маша, который час?", False)
    assert cw.strip_hint("Миша, который час?") == ("который час?", True)


def test_replay_judges_invented_text_without_state(tmp_path, monkeypatch):
    # the replay path: invented text enters as a fresh call; the handled state is never written
    site = _site(tmp_path)
    spoke = []
    monkeypatch.setattr(resp, "speak", lambda text, lang, s: spoke.append((text, lang)) or (0, "bose"))
    out = cw.replay_text(site, "Миша, который час?", now=NOW)
    assert out[0]["action"] == "spoke" and spoke[0][1] == "ru" and "Сейчас" in spoke[0][0]
    assert not (site / resp.WORK / cw.STATE).exists()
    # a second replay is judged again: nothing was retired by the first
    assert cw.replay_text(site, "Миша, который час?", now=NOW + 1)[0]["action"] == "spoke"
    assert len(spoke) == 2


def test_replay_dry_run_writes_and_speaks_nothing(tmp_path, monkeypatch):
    site = _site(tmp_path)
    monkeypatch.setattr(resp, "speak", lambda *a, **k: (_ for _ in ()).throw(AssertionError("spoke")))
    out = cw.replay_text(site, "Миша, который час?", now=NOW, dry_run=True)
    assert out[0]["action"] == "dry-run" and "Сейчас" in out[0]["reply"]
    assert not (site / resp.WORK / cw.STATE).exists()


def test_replay_quiet_flag_refuses_like_a_live_call(tmp_path, monkeypatch):
    site = _site(tmp_path)
    (site / resp.WORK / "speech-quiet.json").write_text("{}\n")
    called = []
    monkeypatch.setattr(resp.subprocess, "run", lambda *a, **k: called.append(a))
    out = cw.replay_text(site, "Миша, который час?", now=NOW)
    assert called == [] and out[0]["action"] == "refused" and out[0]["rc"] == 3


def test_replay_stop_word_sets_quiet_unless_dry_run(tmp_path):
    site = _site(tmp_path)
    out = cw.replay_text(site, "Миша, стоп.", now=NOW, dry_run=True)
    assert out[0]["action"] == "quiet" and not (site / resp.WORK / "speech-quiet.json").exists()
    cw.replay_text(site, "Миша, стоп.", now=NOW)
    assert (site / resp.WORK / "speech-quiet.json").exists()


def test_replay_skips_non_calls_and_counts_context(tmp_path, monkeypatch):
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 30, "обычный разговор")])
    monkeypatch.setattr(resp, "speak", lambda *a, **k: (_ for _ in ()).throw(AssertionError("spoke")))
    out = cw.replay_text(site, "Миша, мы смотрим футбол.", now=NOW)
    assert out[0]["action"] == "mind"
    # the context is the real transcript inside the window, and it was not answered
    assert out[0]["context_rows"] == 0  # audio.jsonl is not the transcript store
    tau.ensure_private_dir(site)
    tau._day_path(site, tau.day_of(NOW)).write_text(
        json.dumps({"epoch": NOW - 20, "t": tau.hhmmss(NOW - 20), "text": "we were talking"}) + "\n",
        encoding="utf-8")
    assert cw.replay_text(site, "Миша, мы смотрим футбол.", now=NOW)[0]["context_rows"] == 1


def test_rows_reads_only_the_tail_of_a_growing_log(tmp_path, monkeypatch):
    site = _site(tmp_path)
    old = [json.dumps({"status": "HINT", "t": 1.0, "text": "Миша, который час?"})]
    _write_rows(site, [json.loads(old[0])])
    newest = _hint(NOW - 5, "Миша, который час?")
    path = site / resp.WORK / "audio.jsonl"
    filler = "".join(json.dumps({"status": "NO_SPEECH", "t": float(i), "rms": 10.0}) + "\n" for i in range(20000))
    path.write_text(filler + json.dumps(newest) + "\n")
    monkeypatch.setattr(cw, "TAIL_BYTES", 4096)
    got = cw.rows(site)
    assert got[-1] == newest and len(got) < 20000
    # a file smaller than the bound is read whole
    monkeypatch.setattr(cw, "TAIL_BYTES", 1 << 20)
    assert cw.rows(site)[0]["t"] == 0.0

def test_contextual_invitation_quotes_recent_transcript(tmp_path, monkeypatch):
    # talk-to-mishe v1: an explicit asks-about call gets a brief answer from the
    # last 15 minutes, quoting its time and asking who said that; no speaker invented.
    site = _site(tmp_path)
    tau.ensure_private_dir(site)
    tau._day_path(site, tau.day_of(NOW)).write_text(
        json.dumps({"epoch": NOW - 60, "t": tau.hhmmss(NOW - 60), "text": "мы смотрели футбол вчера"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    spoke = []
    monkeypatch.setattr(resp, "speak", lambda text, lang, s: spoke.append((text, lang)) or (0, "bose"))
    out = cw.replay_text(site, "Миша, а что это было про футбол?", now=NOW)
    assert out[0]["intent"] == "context" and out[0]["action"] == "spoke"
    assert "футбол" in spoke[0][0] and "кто это сказал" in spoke[0][0]
    assert out[0]["context_rows"] == 1
    # without context supplied to intent (old callers), the same words stay a skip
    assert cw.intent("а что это было про футбол?") is None
    assert cw.intent("а что это было про футбол?", []) == "context"


def test_contextual_empty_context_asks_who_said_that(tmp_path, monkeypatch):
    site = _site(tmp_path)
    out = cw.replay_text(site, "Миша, кто это сказал?", now=NOW, dry_run=True)
    assert out[0]["intent"] == "context" and "кто это сказал" in out[0]["reply"]


def test_room_talk_and_multi_clause_get_no_template_answer(tmp_path, monkeypatch):
    site = _site(tmp_path)
    tau.ensure_private_dir(site)
    tau._day_path(site, tau.day_of(NOW)).write_text(
        json.dumps({"epoch": NOW - 60, "t": tau.hhmmss(NOW - 60), "text": "мы смотрели футбол"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(resp, "speak", lambda *a, **k: (_ for _ in ()).throw(AssertionError("spoke")))
    # plain room talk naming the topic is not a call, even with context present
    assert cw.replay_text(site, "Миша, мы смотрим футбол.", now=NOW)[0]["action"] == "mind"
    # greeting + room talk stays a collision-guard skip
    assert cw.replay_text(site, "Миша, добрый день, а что это было?", now=NOW)[0]["action"] == "mind"


def _ack_site(tmp_path, monkeypatch):
    """A site with the pre-recorded clip; every external command and spoken line is recorded in order."""
    site = _site(tmp_path)
    (site / resp.WORK / resp.ACK_CLIP).write_bytes(b"mp3")
    events = []

    def run(cmd, **kwargs):
        events.append(("adb", cmd[3]))
        return resp.subprocess.CompletedProcess(cmd, 0, "Starting: Intent", "")

    monkeypatch.setattr(resp.subprocess, "run", run)
    monkeypatch.setattr(resp, "speak", lambda text, lang, s: events.append(("speak", text)) or (0, "bose"))
    # no speaker in this fixture: the ack takes the Note3 fallback through the recorded adb calls
    links = tmp_path / "link-status"
    links.write_text("disconnected\n", encoding="utf-8")
    monkeypatch.setattr(resp, "BOSE_LINK_STATUS", links)
    return site, events


def test_name_is_acknowledged_from_the_clip_before_the_transcript_is_judged(tmp_path, monkeypatch):
    site, events = _ack_site(tmp_path, monkeypatch)
    _write_rows(site, [_hint(NOW - 5, "Миша, который час?")])
    cw.once(site, now=NOW)
    cw.once(site, now=NOW + 1)
    assert [e[:2] for e in events[:2]] == [("adb", "push"), ("adb", "shell")]
    assert [e[0] for e in events] == ["adb", "adb", "speak"]


def test_bare_name_and_ordinary_talk_are_acknowledged_without_an_answer(tmp_path, monkeypatch):
    for n, text in enumerate(("Миша", "Миша, мы с тобой смотрим футбол.")):
        site, events = _ack_site(tmp_path / str(n), monkeypatch)
        _write_rows(site, [_hint(NOW - 5, text)])
        cw.once(site, now=NOW)
        assert [e[0] for e in events] == ["adb", "adb"]


def test_no_acknowledgement_for_stop_or_quiet(tmp_path, monkeypatch):
    site, events = _ack_site(tmp_path, monkeypatch)
    _write_rows(site, [_hint(NOW - 9, "Миша, стоп"), _hint(NOW - 1, "Миша")])
    cw.once(site, now=NOW)
    assert events == []


def test_one_utterance_in_two_overlapping_segments_is_acknowledged_once(tmp_path, monkeypatch):
    site, events = _ack_site(tmp_path, monkeypatch)
    _write_rows(site, [_hint(NOW - 12, "Миша"), _hint(NOW - 5, "Миша")])
    cw.once(site, now=NOW)
    assert [e[0] for e in events] == ["adb", "adb"]


def test_own_spoken_line_is_not_acknowledged(tmp_path, monkeypatch):
    site, events = _ack_site(tmp_path, monkeypatch)
    resp.log_exchange(site, {"t": NOW - 20, "end": NOW - 10, "kind": "spoken"}, NOW)
    _write_rows(site, [_hint(NOW - 8, "Миша это сказала")])
    cw.once(site, now=NOW)
    assert events == []


def test_replay_dry_run_reports_the_acknowledgement_without_sound(tmp_path, monkeypatch, capsys):
    site, events = _ack_site(tmp_path, monkeypatch)
    cw.replay_text(site, "Миша", now=NOW, dry_run=True)
    assert events == [] and '"action": "ack"' in capsys.readouterr().out


def test_volume_request_with_asr_comma_is_a_volume_intent():
    # ASR adds commas to a plain request; the volume word in the first clause still decides
    assert cw.intent("тише, пожалуйста", []) == "volume"
    assert cw.intent("можешь сделать потише, колонку все равно очень громко", []) == "volume"
    # talk after a greeting, with no volume word, stays unanswered
    assert cw.intent("добрый день, мы смотрим футбол", []) is None


def test_a_free_form_request_leaves_an_open_exchange_that_records_its_end(tmp_path, monkeypatch, woken):
    # the mind answers a free-form request later; the exchange must still close with a conversation-ended record
    site = _site(tmp_path)
    _write_rows(site, [_hint(NOW - 5, "Миша, мы с тобой смотрим футбол.")])
    ended = []
    monkeypatch.setattr(cw, "_conversation_signal", lambda site, call, now, why, mins: ended.append(why))
    cw.once(site, now=NOW)
    assert woken == ["мы с тобой смотрим футбол."] and ended == []
    cw.once(site, now=NOW + 1 + cw.FOLLOWUP_CALL_S)  # the window closes with no new sentence
    assert ended == ["no new sentence in the window"]

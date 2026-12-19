"""The voice mind answers one free-form call: read-only, bounded, loud about failure, silent when quiet."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path


import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from mishe_tauftauf import decision_provider as dp  # noqa: E402
from mishe_tauftauf import text_around_us as tau  # noqa: E402


def _load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


resp = _load("household_responder")
vm = _load("household_voice_mind")

NOW = 1794069300.0


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A site with no real model, speaker, unit manager or signal store behind it."""
    (tmp_path / resp.WORK).mkdir(parents=True)
    seen = {"model": [], "spoke": [], "signal": [], "units": [], "fallback": []}
    state = {"rc": 0, "out": "В девять утра кто-то сказал про молоко.", "speak_rc": 0, "unit_rc": 0,
             # the paid fallback lane: a body, or an exception standing for a refused key/host
             "fallback": {"choices": [{"finish_reason": "stop",
                                       "message": {"content": "Да, могу.", "reasoning": None}}],
                          "usage": {"cost": 0.02}}}

    def run(cmd, **kw):
        if str(cmd[0]) == str(tmp_path / "bin" / "mishe") and cmd[1] == "append":
            # the feedback path appends to the operator tape through the site's own CLI
            seen.setdefault("tape", []).append(cmd)
            return subprocess.CompletedProcess(cmd, state.get("tape_rc", 0), "", "")
        if cmd[0] == "systemd-run":
            seen["units"].append(cmd)
            return subprocess.CompletedProcess(cmd, state["unit_rc"], "", "")
        if "signal" in cmd:
            seen["signal"].append(cmd[cmd.index("observe") + 2])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        seen["model"].append((cmd, kw))
        if state["rc"] == "timeout":
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return subprocess.CompletedProcess(cmd, state["rc"], state["out"], state.get("err", ""))

    monkeypatch.setattr(vm.subprocess, "run", run)
    monkeypatch.setattr(resp, "speak",
                        lambda text, lang, site: seen["spoke"].append(text) or (state["speak_rc"], "bose"))
    def post(url, key_file, body, timeout):
        seen["fallback"].append(json.loads(body))
        answer = state["fallback"]
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer).encode("utf-8")

    monkeypatch.setattr(dp, "post", post)
    return tmp_path, seen, state


def _records(site):
    path = site / vm.TALK / "exchanges.jsonl"
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]


def _ask(site, **kw):
    assert vm.launch(site, NOW, "напомни, что мы говорили про молоко?", "ru", now=NOW) == "launched"
    return vm.answer(site, NOW, now=NOW + 3, **kw)


def test_answer_is_spoken_and_recorded_as_unjudged(world):
    site, seen, _ = world
    _ask(site)
    assert seen["spoke"] == ["В девять утра кто-то сказал про молоко."]
    assert seen["signal"] == ["GREEN"]
    [rec] = _records(site)
    assert rec["outcome"] == "answered" and rec["reaction"] == "unknown"
    assert rec["heard"] == "напомни, что мы говорили про молоко?"
    assert not list((site / vm.TALK).glob("pending-*"))


def test_model_is_read_only_confined_and_gets_the_request_on_stdin(world):
    site, seen, _ = world
    _ask(site)
    [(cmd, kw)] = seen["model"]
    assert cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob"
    for flag in ("--safe-mode", "--restricted", "--strict-mcp-config"):
        assert flag in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert "молоко" not in " ".join(cmd) and "молоко" in kw["input"]
    assert Path(kw["cwd"]) == site / "private" / "text-around-us"
    assert kw["timeout"] == vm.ANSWER_LIMIT_S


@pytest.mark.parametrize("failure", [{"rc": 1}, {"rc": "timeout"}, {"out": "  \n"}])
def test_a_cut_off_mind_says_it_did_not_work_and_goes_red(world, failure):
    site, seen, state = world
    state.update(failure)
    state["fallback"] = RuntimeError("routerai refused")
    _ask(site)
    assert seen["spoke"] == ["Не получилось."]
    assert seen["signal"] == ["RED"]
    assert _records(site)[0]["outcome"] == "failed"


def test_a_spent_subscription_window_is_answered_by_the_paid_fallback(world):
    """The case people hit at 13:31Z: claude exits 1 on a spent 5-hour window.

    The same prompt goes to RouterAI and the household hears a real answer, so the call is
    not lost and the signal stays GREEN."""
    site, seen, state = world
    state.update({"rc": 1, "out": "You've hit your 5-hour limit · resets 3:10pm (UTC)\n"})
    _ask(site)
    assert seen["spoke"] == ["Да, могу."]
    assert seen["signal"] == ["GREEN"]
    [rec] = _records(site)
    assert rec["outcome"] == "answered" and rec["why"] == "" and rec["said"] == "Да, могу."
    [body] = seen["fallback"]
    assert body["model"] == vm.ROUTERAI_MODEL and body["max_tokens"] == vm.ROUTERAI_MAX_TOKENS
    assert "молоко" in body["messages"][1]["content"]
    assert body["messages"][0]["role"] == "system" and vm.NO_FILES in body["messages"][0]["content"]


def test_the_fallback_reads_no_files_and_reports_what_it_spent(world):
    site, _, _ = world
    vm._routerai(site, "Said to you just now, after your name: который час?", "ru")
    vm._routerai(site, "Said to you just now, after your name: а теперь?", "ru")
    spend = json.loads((site / vm.SPEND).read_text(encoding="utf-8"))
    assert round(spend["credits"], 6) == 0.04


def test_a_spent_limit_is_named_when_both_lanes_fail(world):
    """The RED reason says which limit is spent and when it resets, and names the other lane."""
    site, seen, state = world
    state.update({"rc": 1, "out": "You've hit your 5-hour limit · resets 3:10pm (UTC)\n",
                  "fallback": TimeoutError("slow")})
    _ask(site)
    assert seen["signal"] == ["RED"]
    [rec] = _records(site)
    assert rec["outcome"] == "failed"
    assert rec["why"] == ("claude: the model's 5-hour limit is reached until 3:10pm (UTC); "
                          "routerai: the fallback model failed: TimeoutError")


@pytest.mark.parametrize("out,why", [
    ("", "the model exited 1"),
    ("some other error\n", "the model exited 1"),
    ("You've hit your 5-hour limit\n", "the model's 5-hour limit is reached"),
])
def test_other_failures_keep_the_exit_code_reason(world, out, why):
    site, _, state = world
    state.update({"rc": 1, "out": out, "fallback": RuntimeError("routerai refused")})
    _ask(site)
    [rec] = _records(site)
    assert rec["why"].startswith(f"claude: {why}; routerai: ")


def test_a_nonzero_exit_names_the_last_stderr_line(world):
    site, _, state = world
    state.update({"rc": 1, "out": "", "err": "warn\nInvalid API key · please login\n",
                  "fallback": RuntimeError("routerai refused")})
    _ask(site)
    [rec] = _records(site)
    assert rec["why"].startswith("claude: the model exited 1: Invalid API key · please login; ")


@pytest.mark.parametrize("answer,why", [
    ({"choices": [{"finish_reason": "length", "message": {"content": "", "reasoning": "..."}}]},
     "routerai: the answer was cut off at the length limit"),
    ({"choices": [{"finish_reason": "stop", "message": {"content": ""}}]},
     "routerai: the model returned nothing"),
])
def test_a_fallback_answer_with_no_text_is_a_failure_not_a_guess(world, answer, why):
    site, seen, state = world
    state.update({"rc": 1, "out": "You've hit your 5-hour limit\n", "fallback": answer})
    _ask(site)
    assert seen["spoke"] == ["Не получилось."] and seen["signal"] == ["RED"]
    assert _records(site)[0]["why"].endswith(why)


def test_a_working_subscription_never_spends_the_paid_lane(world):
    site, seen, _ = world
    _ask(site)
    assert seen["fallback"] == [] and not (site / vm.SPEND).exists()


def test_talk_not_addressed_to_mishe_stays_silent(world):
    site, seen, state = world
    state["out"] = "SILENCE\n"
    _ask(site)
    assert seen["spoke"] == []
    assert _records(site)[0]["outcome"] == "silent"


def test_quiet_means_no_model_and_no_sound(world):
    site, seen, _ = world
    (site / resp.WORK / "speech-quiet.json").write_text("{}")
    _ask(site)
    assert seen["model"] == [] and seen["spoke"] == []
    assert _records(site)[0]["outcome"] == "quiet"


def test_one_answer_at_a_time_and_a_dead_one_is_reported(world):
    site, seen, _ = world
    assert vm.launch(site, NOW, "почему небо синее", "ru", now=NOW) == "launched"
    assert vm.launch(site, NOW + 10, "а почему", "ru", now=NOW + 10) == "busy"
    assert len(seen["units"]) == 1 and seen["signal"] == []
    later = NOW + vm.STALE_S + 1
    assert vm.launch(site, later, "ещё раз", "ru", now=later) == "launched"
    assert seen["signal"] == ["RED"]


def test_hourly_cap_stops_a_television_from_spending(world):
    site, seen, _ = world
    for i in range(vm.HOURLY_CAP):
        t = NOW + i * 100
        assert vm.launch(site, t, "что это", "ru", now=t) == "launched"
        vm.answer(site, t, now=t + 1)
    t = NOW + vm.HOURLY_CAP * 100
    assert vm.launch(site, t, "что это", "ru", now=t) == "capped"


def test_a_unit_that_will_not_start_is_a_failure(world):
    site, seen, state = world
    state["unit_rc"] = 1
    assert vm.launch(site, NOW, "почему", "ru", now=NOW) == "failed"
    assert seen["spoke"] == ["Не получилось."] and seen["signal"] == ["RED"]
    assert not list((site / vm.TALK).glob("pending-*"))


def test_dry_run_answers_without_sound_signal_or_record(world, capsys):
    site, seen, _ = world
    out = vm.try_answer(site, "почему небо синее", "ru", now=NOW)
    assert out == "В девять утра кто-то сказал про молоко."
    assert seen["spoke"] == [] and seen["signal"] == []
    assert not (site / vm.TALK).exists()


def _exchange(site, t, said, reaction="unknown", outcome="answered"):
    path = site / vm.TALK / "exchanges.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"t": t, "lang": "ru", "heard": "который час", "said": said, "delay_s": 3.0,
           "outcome": outcome, "why": "", "reaction": reaction}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _rows(site, base, texts):
    """Write transcript rows just after `base`, one second apart: inside that exchange's window."""
    d = site / "private" / "text-around-us"
    d.mkdir(parents=True, exist_ok=True)
    for i, text in enumerate(texts):
        t = base + 10 + i
        day = tau.day_of(t)
        with (d / f"{day}.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"epoch": t, "t": tau.hhmmss(t), "text": text}, ensure_ascii=False) + "\n")


@pytest.mark.parametrize("texts,expected", [
    (["нет, я про другое"], "corrected"),
    (["ты не слышала, что я сказала"], "brushed_off"),
    (["Миша, а ещё когда"], "took_up"),
    (["телевизор говорит сам с собой"], "unknown"),
    (["нет, не так", "Миша, повтори"], "unknown"),
])
def test_reaction_is_judged_only_from_one_sided_talk(world, texts, expected):
    site, _, _ = world
    now = NOW + 300
    _exchange(site, NOW, "Сейчас девять.")
    _rows(site, NOW, texts)
    judged = vm.score(site, now=now)
    assert [r["reaction"] for r in judged] == ([expected] if expected != "unknown" else [])
    assert _records(site)[0]["reaction"] == expected


def test_a_silent_or_uncovered_reaction_stays_unknown_and_is_never_success(world):
    site, _, _ = world
    _exchange(site, NOW, None)  # nothing was said: silence cannot prove uptake
    _exchange(site, NOW + 1, "Сейчас девять.")
    assert vm.score(site, now=NOW + 2) == []  # window not passed yet
    _rows(site, NOW + 1, ["нет, не так"])
    assert [r["t"] for r in vm.score(site, now=NOW + 500)] == [NOW + 1]
    assert [r["reaction"] for r in _records(site)] == ["unknown", "corrected"]


def test_a_judged_exchange_is_not_changed_by_a_later_pass(world):
    site, _, _ = world
    now = NOW + 300
    _exchange(site, NOW, "Сейчас девять.", reaction="took_up")
    _rows(site, NOW, ["нет, не так"])
    assert vm.score(site, now=now) == []
    assert _records(site)[0]["reaction"] == "took_up"


@pytest.mark.parametrize("outcome,said", [("failed", "Не получилось."), ("silent", None)])
def test_no_reaction_is_judged_when_nothing_was_answered(world, outcome, said):
    site, _, _ = world
    _exchange(site, NOW, said, outcome=outcome)
    _rows(site, NOW, ["Миша, а что такое не получилось?"])
    assert vm.score(site, now=NOW + 300) == []
    assert _records(site)[0]["reaction"] == "unknown"


def _tape(site):
    """The site's own CLI, as a stub that only records what the feedback path appends."""
    path = site / "bin" / "mishe"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    return path


def test_an_explicit_feedback_request_is_carried_to_the_operator_tape(world):
    """Ilya, 2026-12-19: feedback given by talking to Mishe must reach the human owner."""
    site, seen, _ = world
    _tape(site)
    assert vm.launch(site, NOW, "передай Илье: колонка тихая, а ответ идёт с телефона", "ru", now=NOW) == "launched"
    assert vm.answer(site, NOW, now=NOW + 3) == "answered"
    [cmd] = seen["tape"]
    assert cmd[1:4] == ["append", "--source", "household-talk"]
    assert cmd[4].startswith("[dm] to=operator\n") and "колонка тихая" in cmd[4]
    [rec] = _records(site)
    assert rec["feedback"] == "feedback" and rec["feedback_carried"] == "forwarded"
    assert rec["said"] == "Записала." and rec["target"] == "bose"


def test_a_failed_tape_append_is_a_loud_failure_not_delivered(world):
    site, seen, state = world
    _tape(site)
    state["tape_rc"] = 1
    vm.launch(site, NOW, "передай Илье: всё хорошо", "ru", now=NOW)
    assert vm.answer(site, NOW, now=NOW + 3) == "failed"
    assert seen["spoke"] == ["Не получилось."] and seen["signal"] == ["RED"]
    assert _records(site)[0]["feedback_carried"] == "failed"


def test_a_correction_after_an_answer_is_feedback_and_is_answered(world):
    site, seen, state = world
    _tape(site)
    _ask(site)  # an answer, anchored for corrections
    state["out"] = "Понял, ответила не то. Скажи, пожалуйста, ещё раз."
    later = NOW + 60
    vm.launch(site, later, "не то, ты не слышала", "ru", now=later)
    assert vm.answer(site, later, now=later + 3) == "answered"
    [rec] = _records(site)[1:]
    assert rec["feedback"] == "correction" and rec["feedback_carried"] == "forwarded"
    assert rec["said"].startswith("Понял, ответила не то.")
    assert "В девять утра кто-то сказал про молоко." in rec["said"]  # what it was correcting
    prompt = seen["model"][-1][1]["input"]
    assert "В девять утра кто-то сказал про молоко." in prompt and "не то, ты не слышала" in prompt
    assert len(seen["tape"]) == 1


def test_a_correction_long_after_an_answer_is_ordinary_talk(world):
    site, seen, state = world
    _tape(site)
    _ask(site)
    late = NOW + vm.FEEDBACK_AFTER_S + 1
    vm.launch(site, late, "не то, ты не слышала", "ru", now=late)
    vm.answer(site, late, now=late + 3)
    assert "feedback" not in _records(site)[1] and not seen.get("tape")


def test_the_exchange_names_the_output_it_reached(world):
    site, seen, state = world
    state["speak_rc"] = 5  # a failed playback, not the busy retry (which waits out 12 x 5 s)
    _ask(site)
    assert _records(site)[0]["outcome"] == "unspoken" and _records(site)[0]["target"] == "bose"

"""The voice mind answers one free-form call: read-only, bounded, loud about failure, silent when quiet."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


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
    seen = {"model": [], "spoke": [], "signal": [], "units": []}
    state = {"rc": 0, "out": "В девять утра кто-то сказал про молоко.", "speak_rc": 0, "unit_rc": 0}

    def run(cmd, **kw):
        if cmd[0] == "systemd-run":
            seen["units"].append(cmd)
            return subprocess.CompletedProcess(cmd, state["unit_rc"], "", "")
        if "signal" in cmd:
            seen["signal"].append(cmd[cmd.index("observe") + 2])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        seen["model"].append((cmd, kw))
        if state["rc"] == "timeout":
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return subprocess.CompletedProcess(cmd, state["rc"], state["out"], "")

    monkeypatch.setattr(vm.subprocess, "run", run)
    monkeypatch.setattr(resp, "speak", lambda text, lang, site: seen["spoke"].append(text) or state["speak_rc"])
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
    _ask(site)
    assert seen["spoke"] == ["Не получилось."]
    assert seen["signal"] == ["RED"]
    assert _records(site)[0]["outcome"] == "failed"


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

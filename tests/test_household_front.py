"""System One front reply: a fast first answer on a call, which only ever adds to the speaker path."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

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
front = _load("household_front")
ht = resp.ht
NOW = 1794069300.0
ROWS = [{"epoch": NOW - 7, "text": "мише"}, {"epoch": NOW, "text": "мише слышите меня"}]


@pytest.fixture
def site(tmp_path):
    (tmp_path / resp.WORK).mkdir(parents=True)
    (tmp_path / front.ON_FLAG_PATH).touch()
    return tmp_path


def _fake(monkeypatch, out="", rc=0, raises=None):
    seen = {"spoken": [], "prompts": []}

    def run(cmd, **k):
        seen["prompts"].append(k.get("input"))
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, rc, out, "")

    monkeypatch.setattr(front.subprocess, "run", run)
    monkeypatch.setattr(front.subprocess, "Popen", lambda cmd, **k: seen["spoken"].append(cmd))
    return seen


def _log(site):
    return [json.loads(l) for l in (site / front.LOG_PATH).read_text().splitlines()]


@pytest.mark.parametrize("line,want", [
    ("SAY: Да, слышу.", ("SAY", "Да, слышу.")),
    ("ASK: Что именно?", ("ASK", "Что именно?")),
    ("TASK: Передаю.", ("TASK", "Передаю.")),
    ("SILENT", ("SILENT", "")),
    ("SAY:", None),
    ("I think SAY: yes", None),
    ("SAY: раз\nTASK: два", None),
    ("", None),
])
def test_verdict_is_one_labelled_line_or_nothing(line, want):
    assert ht.front_verdict(line) == want


def test_say_is_spoken_and_reported_to_the_speaker(site, monkeypatch):
    seen = _fake(monkeypatch, "SAY: Да, слышу вас.\n")
    note = front.respond(site, NOW, ROWS, NOW)
    assert seen["spoken"][0][-4:] == ["--text", "Да, слышу вас.", "--lang", "ru"]
    assert "Да, слышу вас." in note and "Do not repeat" in note
    assert "мише слышите меня" in seen["prompts"][0]
    row = _log(site)[-1]
    assert row["verdict"] == "SAY" and row["model"] == front.MODEL and row["latency_s"] >= 0


def test_own_recent_replies_are_in_the_prompt(site, monkeypatch):
    resp.log_exchange(site, {"t": NOW - 60, "kind": "spoken", "reply": "Свой DNS не заменит VPN."}, NOW)
    seen = _fake(monkeypatch, "SILENT\n")
    front.respond(site, NOW, ROWS, NOW)
    assert "Свой DNS не заменит VPN." in seen["prompts"][0]


def test_silent_says_nothing(site, monkeypatch):
    seen = _fake(monkeypatch, "SILENT\n")
    assert front.respond(site, NOW, ROWS, NOW) == ""
    assert seen["spoken"] == []


@pytest.mark.parametrize("kw", [
    {"out": "привет"},
    {"rc": 1, "out": "SAY: x"},
    {"raises": subprocess.TimeoutExpired("claude", 9)},
    {"raises": FileNotFoundError("claude")},
])
def test_every_failure_adds_nothing_and_is_logged(site, monkeypatch, kw):
    seen = _fake(monkeypatch, **kw)
    assert front.respond(site, NOW, ROWS, NOW) == ""
    assert seen["spoken"] == []
    assert _log(site)[-1]["verdict"] == "UNKNOWN"


def test_off_without_the_flag(tmp_path, monkeypatch):
    (tmp_path / resp.WORK).mkdir(parents=True)
    seen = _fake(monkeypatch, "SAY: x")
    assert front.respond(tmp_path, NOW, ROWS, NOW) == ""
    assert seen["prompts"] == []

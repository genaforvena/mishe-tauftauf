"""Per-model record of how household calls were answered."""
import importlib.util
import json
import os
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


_load("household_responder")
sm = _load("speaker_models")
NOW = 1_800_000_000.0


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _wake(site, t, model):
    path = site / "wakes" / f"wake-speaker-{int(t * 1e9)}.prompt.out.jsonl"
    _write(path, [{"type": "x"}, {"message": {"model": model}}])
    os.utime(path, (t + 100, t + 100))


def test_table_counts_speech_delay_and_repeat_calls_per_model(tmp_path):
    work = tmp_path / sm.hr.WORK
    _wake(tmp_path, NOW, "a-model")
    _wake(tmp_path, NOW + 1000, "b-model")
    _write(work / "responder.jsonl", [{"t": NOW + 40, "kind": "spoken", "reply": "да"}])
    _write(work / "call-watcher.log", [{"t": NOW - 5, "action": "wake-speaker"}, {"t": NOW + 70, "action": "wake-speaker"}])
    _write(work / "intent.jsonl", [{"t": NOW, "model": "haiku", "latency_s": 3.0, "right": True},
                                    {"t": NOW + 1, "model": "haiku", "latency_s": 9.0},
                                    {"t": NOW + 2, "model": None, "latency_s": 0.0},
                                    {"t": NOW + 3, "model": "haiku", "latency_s": 5.0, "right": False}])
    wakes, front = sm.table(tmp_path, since=NOW - 60)
    assert wakes["a-model"] == {"wakes": 1, "spoke": 1, "lines": 1, "first_line_s": [45], "called_again": 1}
    assert wakes["b-model"]["spoke"] == 0 and wakes["b-model"]["first_line_s"] == []
    assert front["haiku"]["verdicts"] == {"right": 1, "unjudged": 1, "wrong": 1}
    assert front["haiku"]["latency_s"] == [3.0, 9.0, 5.0]


def test_missing_logs_give_an_empty_table_not_an_error(tmp_path):
    assert sm.table(tmp_path, since=0) == ({}, {})
    assert "no speaker wakes" in sm.render({}, {})

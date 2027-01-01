"""System 1 call-intent decisions: System 0 device phrases, model parsing, fallback, log."""
import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import household_intent as hi  # noqa: E402

NOW = 1_800_000_000.0


def test_system0_settles_fixed_device_phrases_without_a_model(tmp_path):
    assert hi.system0("Миша, громкость 65")["action"] == "volume_set"
    assert hi.system0("Миша, громкость 200")["value"] == 100
    assert hi.system0("Миша, сделай тише")["action"] == "volume_down"
    assert hi.system0("Mishe, louder")["action"] == "volume_up"
    assert hi.system0("Миша, замолчи")["action"] == "stop"
    assert hi.system0("Миша, расскажи про Марс") is None
    called = []
    d = hi.classify(tmp_path, NOW, [{"epoch": NOW, "text": "Миша, громче"}], NOW,
                    runner=lambda p: called.append(1) or (0, "", 0.0))
    assert called == [] and d["intent"] == "device" and d["model"] is None


def test_model_json_is_parsed_for_each_intent_and_fenced_output():
    for intent in ("nothing", "chat", "task", "long_lived", "unsure"):
        out = '```json\n{"intent": "%s", "reply": "сейчас", "task": "починить", "confidence": 0.9}\n```' % intent
        assert hi.parse_decision(out)["intent"] == intent
    assert hi.parse_decision("no json here") is None
    assert hi.parse_decision('{"intent": "made_up"}') is None


def test_failure_timeout_and_garbage_all_fall_back_to_waking_the_mind(tmp_path):
    # The router failed: today's path, wake the mind, never silence a call.
    for response in [(1, "", 0.2), (124, "", 9.0), (0, "sorry, no json", 1.0)]:
        d = hi.classify(tmp_path, NOW, [{"epoch": NOW, "text": "Миша, помоги"}], NOW,
                        runner=lambda p, r=response: r)
        assert d["intent"] == "unsure" and d["action"] == "wake"
    d = hi.classify(tmp_path, NOW, [{"epoch": NOW, "text": "Миша, помоги"}], NOW,
                    runner=lambda p: (_ for _ in ()).throw(OSError("no claude")))
    assert d["intent"] == "unsure" and d["action"] == "wake"


def test_a_chat_call_is_a_spoken_reply_not_a_wake_and_is_logged(tmp_path):
    out = json.dumps({"intent": "chat", "reply": "Всё хорошо, спасибо.", "task": "", "confidence": 0.8})
    d = hi.classify(tmp_path, NOW, [{"epoch": NOW, "text": "Миша, как дела?"}], NOW,
                    runner=lambda p: (0, out, 1.4))
    assert d["intent"] == "chat" and d["action"] == "speak" and d["reply"]
    rows = [json.loads(line) for line in (tmp_path / hi.LOG_PATH).read_text().splitlines()]
    assert rows[-1]["intent"] == "chat" and rows[-1]["model"] == hi.MODEL
    assert rows[-1]["latency_s"] == 1.4 and rows[-1]["action"] == "speak"
    assert rows[-1]["confidence"] == 0.8


def test_a_task_wakes_with_the_stated_task_and_long_lived_confirms(tmp_path):
    out = json.dumps({"intent": "task", "task": "позвонить в сервис", "reply": "", "confidence": 0.7})
    d = hi.classify(tmp_path, NOW, [{"epoch": NOW, "text": "Миша, запиши дело"}], NOW,
                    runner=lambda p: (0, out, 2.0))
    assert d["intent"] == "task" and d["action"] == "wake" and d["task"] == "позвонить в сервис"
    out = json.dumps({"intent": "long_lived", "reply": "Понял: новый проект. Запускать?", "task": "новый проект"})
    d = hi.classify(tmp_path, NOW, [{"epoch": NOW, "text": "Миша, давай новый проект"}], NOW,
                    runner=lambda p: (0, out, 2.0))
    assert d["intent"] == "long_lived" and d["action"] == "confirm"


def test_a_verdict_is_recorded_for_the_twenty_call_review(tmp_path):
    hi.record_verdict(tmp_path, NOW, True, "ответили верно", now=NOW + 60)
    row = json.loads((tmp_path / hi.LOG_PATH).read_text().splitlines()[-1])
    assert row["verdict_for"] == NOW and row["right"] is True


def test_classify_keeps_the_system0_device_action_and_value(tmp_path):
    d = hi.classify(tmp_path, NOW, [{"epoch": NOW, "text": "Миша, громкость 65"}], NOW)
    assert d["intent"] == "device" and d["action"] == "device"
    assert d["device"] == {"action": "volume_set", "value": 65}


def test_run_device_sets_reads_and_steps_volume_with_netaudio(tmp_path, monkeypatch):
    calls = []

    class Done:
        def __init__(self, rc, out=""):
            self.returncode, self.stdout, self.stderr = rc, out, ""

    monkeypatch.setattr(hi.subprocess, "run",
                        lambda cmd, **k: calls.append(cmd) or Done(0, "40\n"))
    ok, detail = hi.run_device(tmp_path, {"device": {"action": "volume_set", "value": 65}}, NOW)
    assert ok and detail == "volume=65"
    ok, detail = hi.run_device(tmp_path, {"device": {"action": "volume_up", "value": None}}, NOW)
    assert ok and detail == "volume=50"
    ok, detail = hi.run_device(tmp_path, {"device": {"action": "volume_set", "value": 500}}, NOW)
    assert ok and detail == "volume=100"
    assert [c[1:] for c in calls] == [["volume", "65"], ["volume"], ["volume", "50"],
                                      ["volume", "100"]]
    ok, detail = hi.run_device(tmp_path, {"device": {"action": "drop_table"}}, NOW)
    assert not ok


def test_yes_no_is_deterministic_for_clear_confirmations_only():
    assert hi.yes_no("Миша, да") is True
    assert hi.yes_no("давай, запускай") is True
    assert hi.yes_no("Миша, нет") is False
    assert hi.yes_no("не надо") is False
    assert hi.yes_no("Миша, наверное не знаю") is None
    assert hi.yes_no("да нет наверное") is None


def test_pending_confirmation_is_cleared_when_stale(tmp_path):
    hi.save_pending(tmp_path, NOW, "новый проект", "Запускать?", NOW)
    assert hi.load_pending(tmp_path, NOW + 30)["task"] == "новый проект"
    assert hi.load_pending(tmp_path, NOW + hi.PENDING_TTL_S + 1) is None
    hi.clear_pending(tmp_path)
    assert hi.load_pending(tmp_path, NOW) is None


def test_a_verdict_updates_the_call_row_in_place(tmp_path):
    out = json.dumps({"intent": "chat", "reply": "Да.", "confidence": 0.9})
    hi.classify(tmp_path, NOW, [{"epoch": NOW, "text": "Миша, ты тут?"}], NOW,
                runner=lambda p: (0, out, 1.0))
    row = hi.record_verdict(tmp_path, NOW, False, "мимо: спрашивали про время", now=NOW + 60)
    assert row["right"] is False and row["verdict_note"].startswith("мимо")
    rows = [json.loads(x) for x in (tmp_path / hi.LOG_PATH).read_text().splitlines() if x.strip()]
    assert len(rows) == 1 and rows[0]["intent"] == "chat" and rows[0]["right"] is False

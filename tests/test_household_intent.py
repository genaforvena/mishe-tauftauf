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

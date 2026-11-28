"""wake-compaction-loop: RED stays on running overflows; finished overflows are observed on GREEN."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "wake-compaction-loop.py"
NOW = 1_795_900_000.0

COMPACT = '{"type":"auto_compaction_start","action":"context-full"}\n'
LENGTH = '{"type":"turn_end","stopReason":"length"}\n'
YIELD = '{"type":"tool_call","command":"mishe yield --result changed"}\n'


def load():
    spec = importlib.util.spec_from_file_location("wake_compaction_loop_check", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_wake(wakes: Path, key: str, role: str, body: str, age_s: float) -> Path:
    path = wakes / f"wake-{role}-{key}.prompt.out.jsonl"
    path.write_text(body, encoding="utf-8")
    os.utime(path, (NOW - age_s, NOW - age_s))
    return path


@pytest.fixture()
def wakes(tmp_path):
    directory = tmp_path / "wakes"
    directory.mkdir()
    return directory


def test_finished_overflowing_wake_is_observed_not_red(wakes):
    module = load()
    write_wake(wakes, "111", "senses", COMPACT * 3 + YIELD, age_s=module.ACTIVE_S + 600)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "GREEN" in message
    assert "observed, not RED" in message
    assert "senses wake-senses-111" in message
    assert "3 context-full compaction(s)" in message


def test_finished_overflow_without_yield_is_not_reported_as_a_yield(wakes):
    module = load()
    write_wake(wakes, "666", "pub", COMPACT * 3 + LENGTH, age_s=module.ACTIVE_S + 600)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "observed, not RED" in message
    assert "pub wake-pub-666" in message
    assert "exited without a yield" in message
    assert "yielded" not in message


def test_running_overflow_without_yield_is_still_red(wakes):
    module = load()
    write_wake(wakes, "222", "pub", COMPACT + LENGTH, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "RED" in message
    assert "pub wake-pub-222" in message


def test_running_wake_with_yield_is_not_reported_as_finished(wakes):
    module = load()
    write_wake(wakes, "333", "health", COMPACT * 2 + YIELD, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "observed, not RED" not in message


def test_finished_wake_outside_window_is_ignored(wakes):
    module = load()
    write_wake(wakes, "444", "senses", COMPACT * 5 + YIELD, age_s=module.WINDOW_S + 60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "observed, not RED" not in message


def test_finished_wake_below_threshold_is_ignored(wakes):
    module = load()
    write_wake(wakes, "555", "steward", COMPACT + YIELD, age_s=module.ACTIVE_S + 600)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "observed, not RED" not in message


HANDOFF = '{"type":"auto_compaction_start","reason":"threshold","action":"handoff"}\n'


def test_running_handoff_loop_without_yield_is_red(wakes):
    # 2026-11-28 docs wake 1795902391380412621: four threshold handoffs, no length turn, no context-full.
    module = load()
    write_wake(wakes, "777", "docs", HANDOFF * 4, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "docs wake-docs-777" in message
    assert "4 handoff(s)" in message


def test_running_two_handoffs_without_yield_is_not_red(wakes):
    module = load()
    write_wake(wakes, "778", "docs", HANDOFF * 2, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0


def test_finished_handoff_loop_is_observed_with_handoff_count(wakes):
    module = load()
    write_wake(wakes, "779", "docs", HANDOFF * 4, age_s=module.ACTIVE_S + 600)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "observed, not RED" in message
    assert "4 handoff(s)" in message
    assert "exited without a yield" in message


GAVE_UP = ('{"type":"notice","level":"error","message":"Length-stop recovery gave up after 3 consecutive '
           '`length` responses from inkling-local/inkling-2-mini with no text or tool call."}\n')


def test_running_length_recovery_give_up_without_yield_is_red(wakes):
    # 2026-11-27 senses 1795891504 / 1795889740: the give-up notice follows length turns, no yield.
    module = load()
    write_wake(wakes, "780", "senses", GAVE_UP, age_s=60)
    code, message = module.evaluate(wakes, NOW)
    assert code == 2
    assert "senses wake-senses-780" in message
    assert "1 length-recovery give-up(s)" in message


def test_finished_length_recovery_give_up_is_observed_not_red(wakes):
    module = load()
    write_wake(wakes, "781", "senses", GAVE_UP, age_s=module.ACTIVE_S + 600)
    code, message = module.evaluate(wakes, NOW)
    assert code == 0
    assert "observed, not RED" in message
    assert "1 length-recovery give-up(s)" in message

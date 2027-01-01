"""Voice marks tell voices of one conversation apart and forget them when it ends."""
import importlib.util
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
spec = importlib.util.spec_from_file_location(
    "gigaam_worker", Path(__file__).resolve().parents[1] / "tools" / "gigaam_worker.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


def _voice(value, seconds=2):
    return np.full(seconds * worker.RATE, value, dtype=np.float32)


def test_letters_follow_the_voice_and_reset_after_a_long_gap():
    now = [1000.0]
    voices = worker.Voices(lambda w: [1.0, 0.0] if w[0] > 0 else [0.0, 1.0], clock=lambda: now[0])
    assert voices.mark(_voice(0.1))[0] == "A"
    assert voices.mark(_voice(-0.1))[0] == "B"
    assert voices.mark(np.concatenate([_voice(0.1), _voice(-0.1)]))[0] == "A+B"
    now[0] += worker.VOICE_GAP_S + 1
    assert voices.mark(_voice(-0.1))[0] == "A"

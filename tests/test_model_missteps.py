"""checks/model-missteps.py: failed tool calls per model, read from retained wake streams."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "model-missteps.py"


def stream(home: Path, name: str, model: str, tool: str, ok: int, failed: int = 0,
           rejected: int = 0, skipped: int = 0, age_s: float = 0) -> None:
    events = []
    results = ([(False, "fine")] * ok + [(True, "could not apply")] * failed
               + [(True, 'Validation failed for tool "x":')] * rejected
               + [(True, "Skipped due to a queued background completion (job or supervised process).")] * skipped)
    for n, (is_error, text) in enumerate(results):
        events.append({"type": "message_end", "message": {"role": "assistant", "model": model}})
        events.append({"type": "tool_execution_end", "toolCallId": str(n), "toolName": tool,
                       "isError": is_error, "result": {"content": [{"type": "text", "text": text}]}})
    wakes = home / "wakes"
    wakes.mkdir(parents=True, exist_ok=True)
    path = wakes / f"{name}.prompt.out.jsonl"
    path.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in events))
    then = time.time() - age_s
    os.utime(path, (then, then))


def run(home: Path):
    return subprocess.run([sys.executable, str(CHECK), str(home)], capture_output=True, text=True)


def test_rejected_calls_over_the_limit_are_red_and_name_model_and_example(tmp_path):
    stream(tmp_path, "wake-a-1", "weak", "bash", ok=90, rejected=10)
    result = run(tmp_path)
    assert result.returncode == 1, result.stdout
    assert "weak bash rejected 10/100" in result.stdout
    assert "wake-a-1" in result.stdout


def test_ordinary_nonzero_shell_exits_are_not_missteps(tmp_path):
    stream(tmp_path, "wake-a-1", "weak", "bash", ok=50, failed=50)
    assert run(tmp_path).returncode == 0


def test_failing_edits_are_red(tmp_path):
    stream(tmp_path, "wake-a-1", "weak", "edit", ok=15, failed=5)
    result = run(tmp_path)
    assert result.returncode == 1, result.stdout
    assert "weak edit failed 5/20" in result.stdout


def test_a_wait_skipped_for_a_queued_completion_is_not_a_misstep(tmp_path):
    # Real case 2027-01-01: deepseek wait 10/36 "failed" were all harness skips, not model errors.
    stream(tmp_path, "wake-a-1", "deepseek", "wait", ok=26, skipped=10)
    result = run(tmp_path)
    assert result.returncode == 0, result.stdout


def test_too_few_calls_say_nothing_about_a_model(tmp_path):
    stream(tmp_path, "wake-a-1", "weak", "edit", ok=1, failed=5)
    assert run(tmp_path).returncode == 0


def test_no_recent_streams_is_unknown(tmp_path):
    stream(tmp_path, "wake-a-1", "weak", "bash", ok=30, age_s=3 * 86400)
    assert run(tmp_path).returncode == 2


def test_missing_site_is_unknown(tmp_path):
    assert run(tmp_path / "nowhere").returncode == 2

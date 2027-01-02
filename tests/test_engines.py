import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mishe_tauftauf import engine_claude, engine_codex, engine_omp, engine_qwen, engine_process as proc, engines, wake


def test_missing_binary_is_not_started():
    with pytest.raises(wake.EngineNotStarted):
        proc.run_bounded(["/nonexistent/engine-binary"], env={}, cwd=Path("."), timeout=5)


def test_exit_code_is_returned(tmp_path):
    out = tmp_path / "out"
    code = proc.run_bounded([sys.executable, "-c", "import sys; sys.exit(3)"],
                            env=dict(os.environ), cwd=tmp_path, timeout=10, stdout_to=out)
    assert code == 3


def test_timeout_kills_the_whole_process_group(tmp_path):
    # Both parent and grandchild ignore SIGTERM, so only the KILL sweep of a
    # member-checked group kill can stop them; the grandchild's long timer
    # leaves a wide window, so a survivor would write the marker long after
    # the cut instead of racing a 1.5s timer (2026-12-12: delivery failed
    # here when the leader-keyed TERM wait left a slow grandchild alive).
    marker = tmp_path / "child-alive"
    child = tmp_path / "child.py"
    child.write_text(
        "import signal, time, pathlib\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "time.sleep(30)\n"
        f"pathlib.Path({str(marker)!r}).write_text('x')\n"
    )
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"subprocess.Popen([sys.executable, {str(child)!r}])\n"
        "time.sleep(60)\n"
    )
    with pytest.raises(wake.EngineTimeout):
        proc.run_bounded([sys.executable, str(parent)], env=dict(os.environ), cwd=tmp_path,
                         timeout=0.5, stdout_to=tmp_path / "out")
    time.sleep(1.0)
    assert not marker.exists()          # grandchild died with the group (KILL sweep)


def test_claude_command_is_headless_bounded_and_unpersisted(tmp_path):
    cmd = engine_claude.command("claude-haiku-5-5")
    assert cmd[:2] == ["claude", "-p"]
    assert "--no-session-persistence" in cmd and "--permission-mode" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5"
    assert "Bash" in cmd and "Read" in cmd


def test_omp_command_is_print_no_session(tmp_path):
    cmd = engine_omp.command("m", tmp_path, tmp_path / "p.md")
    assert cmd[cmd.index("--print"):cmd.index("--print") + 3] == ["--print", "--no-session", "--no-extensions"]
    assert cmd[-1] == f"@{tmp_path / 'p.md'}"


@pytest.mark.parametrize("model", ["ollama/local"])
def test_local_omp_provider_needs_no_credential(monkeypatch, model):
    monkeypatch.setattr(engine_omp.engine_boundary, "credential_store",
                        lambda _directory: pytest.fail("local provider read credential store"))
    assert engine_omp.credential_available(model)


@pytest.mark.parametrize(("provider", "stored_provider", "disabled", "available"), [
    ("openrouter", "openrouter", False, True),
    ("openrouter", "openrouter", True, False),
    ("nvidia", "nvidia", False, True),
    ("openrouter", "nvidia", False, False),
])
def test_omp_credential_availability_reads_only_active_metadata(monkeypatch, provider, stored_provider,
                                                                 disabled, available):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    calls = []

    def store(directory):
        calls.append(directory)
        return {1: {"provider": stored_provider, "type": "api_key", "disabled": disabled}}, {}

    monkeypatch.setattr(engine_omp.engine_boundary, "credential_store", store)

    assert engine_omp.credential_available(f"{provider}/model") is available
    assert len(calls) == 1


@pytest.mark.parametrize(("provider", "variable"), [("openrouter", "OPENROUTER_API_KEY"),
                                                   ("subq", "SUBQ_API_KEY"),
                                                   ("sensenova", "SENSENOVA_API_KEY"),
                                                   ("runcomputer", "RUNCOMPUTER_API_KEY"),
                                                   ("tokenrouter", "TOKENROUTER_API_KEY"),
                                                   ("routerai", "ROUTERAI_API_KEY")])
def test_omp_provider_api_key_environment_is_available_without_store(monkeypatch, provider, variable):
    monkeypatch.setenv(variable, "fixture")
    monkeypatch.setattr(engine_omp.engine_boundary, "credential_store",
                        lambda _directory: pytest.fail("environment credential read store"))
    assert engine_omp.credential_available(f"{provider}/free")


def test_unreadable_omp_credential_store_is_unavailable(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    def broken(_directory):
        raise ValueError("credential store unreadable")

    monkeypatch.setattr(engine_omp.engine_boundary, "credential_store", broken)
    assert not engine_omp.credential_available("openrouter/free")


def test_engine_choice_defaults_and_rejects_unsupported(tmp_path):
    assert engines.for_role(tmp_path, "genome").name == "claude"
    (tmp_path / "engines").mkdir()
    (tmp_path / "engines" / "genome.json").write_text('{"engine":"omp","model":"x"}')
    assert engines.for_role(tmp_path, "genome").name == "omp"
    (tmp_path / "engines" / "genome.json").write_text('{"engine":"qwen","model":"x"}')
    assert engines.for_role(tmp_path, "genome").name == "qwen"
    (tmp_path / "engines" / "genome.json").write_text('{"engine":"bogus"}')
    with pytest.raises(ValueError):
        engines.for_role(tmp_path, "genome")


def test_a_codex_role_without_a_model_gets_a_usable_model(tmp_path):
    """A config of {"engine":"codex"} used to build a ``-m None`` argv.

    ``subprocess.Popen`` raises TypeError for it (not OSError), so the crash escaped the
    wake instead of being recorded as a failure: review finding on release bcd536a3.
    """
    (tmp_path / "engines").mkdir()
    (tmp_path / "engines" / "p.json").write_text('{"engine":"codex"}')
    engine = engines.for_role(tmp_path, "p")
    assert engine.name == "codex"
    assert engine.model == engines.DEFAULT_CODEX_MODEL
    argv = engine_codex.command(engine.model, tmp_path)
    assert argv[argv.index("-m") + 1] == engines.DEFAULT_CODEX_MODEL
    assert all(isinstance(part, str) for part in argv)


def test_claude_tools_can_be_narrowed_per_role(tmp_path):
    assert engine_claude.command("m", tools=("Bash(mishe yield:*)",))[-1] != "Bash(mishe yield:*)"
    cmd = engine_claude.command("m", tools=("Bash(mishe yield:*)",))
    allowed = cmd[cmd.index("--allowedTools") + 1]
    assert allowed == "Bash(mishe yield:*)" and "Read" not in cmd
    (tmp_path / "engines").mkdir()
    (tmp_path / "engines" / "p.json").write_text('{"engine":"claude","tools":["Read"]}')
    assert engines.for_role(tmp_path, "p").tools == ("Read",)


def test_omp_streams_events_before_completion(tmp_path, monkeypatch):
    seen = {}
    def run(command, **kw):
        seen.update(command=command, **kw)
        return 0
    monkeypatch.setattr(proc, "run_bounded", run)
    prompt = tmp_path / "wake.prompt.md"
    assert engine_omp.OmpEngine("m").run(prompt, env={}, cwd=tmp_path, timeout=10) == 0
    assert seen["command"][seen["command"].index("--mode") + 1] == "json"
    assert seen["stdout_to"] == tmp_path / "wake.prompt.out.jsonl"


def test_omp_wakes_use_the_default_first_output_window(tmp_path, monkeypatch):
    seen = {}

    def run(command, **kw):
        seen.update(kw)
        return 0

    monkeypatch.setattr(proc, "run_bounded", run)
    prompt = tmp_path / "wake.prompt.md"
    engine_omp.OmpEngine("opencode-go/hy4-flash-free").run(prompt, env={}, cwd=tmp_path, timeout=10)
    assert seen["first_output_s"] == engine_omp.FIRST_OUTPUT_S
    assert "idle_gap" not in seen and "stall_gap" not in seen


def test_claude_dead_login_refusal_raises_auth_dead(tmp_path, monkeypatch):
    # Measured 2026-12-25: the CLI login reached its time limit and the refusal before any
    # tool call must be classified as a dead login, not a per-model refusal, so the router
    # blocks the candidate instead of re-selecting it on every wake.
    message = ("Failed to authenticate: this login reached its time limit and cannot be renewed. "
               "Run `claude auth login` to sign in again")
    def run(command, **kw):
        Path(kw["stdout_to"]).write_text(json.dumps({
            "is_error": True, "api_error": message,
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "num_turns": 1, "duration_api_ms": 0}), encoding="utf-8")
        return 1
    monkeypatch.setattr(proc, "run_bounded", run)
    prompt = tmp_path / "wake.prompt.md"
    prompt.write_text("work")
    eng = engine_claude.ClaudeEngine("claude-haiku-5-5")
    with pytest.raises(wake.EngineAuthDead):
        eng.run(prompt, env={}, cwd=tmp_path, timeout=10)


def test_omp_pre_effect_quota_refusal_records_the_reset_it_names(tmp_path, monkeypatch):
    # A quota refusal before any tool call raises EngineExhausted; the router cools the account
    # for that error, so the named window must be recorded like the after-effect path does.
    when = (datetime.now(timezone.utc) + timedelta(hours=6)).replace(second=0, microsecond=0)
    day = when.day
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    hour12 = when.hour % 12 or 12
    stamp = (f"{when.strftime('%b')} {day}{suffix}, {when.year} "
             f"{hour12}:{when.minute:02d} {'AM' if when.hour < 12 else 'PM'}")
    message = (f"You\u2019ve hit your usage limit. Upgrade to Plus to continue using Codex, "
               f"or try again at {stamp}.")
    rows = json.dumps({"type": "message_end", "message": {
        "role": "assistant", "content": [], "stopReason": "error", "errorMessage": message}}) + "\n"
    def run(command, **kw):
        Path(kw["stdout_to"]).write_text(rows)
        return 1
    monkeypatch.setattr(proc, "run_bounded", run)
    prompt = tmp_path / "wake.prompt.md"
    prompt.write_text("work")
    eng = engine_omp.OmpEngine("opencode-go/subq-savant-1.4-free")
    with pytest.raises(wake.EngineExhausted):
        eng.run(prompt, env={}, cwd=tmp_path, timeout=10)
    assert eng.reset_at == when.timestamp()

def test_codex_wakes_use_the_default_first_output_window(tmp_path, monkeypatch):
    seen = {}

    def run(command, **kw):
        seen.update(kw)
        return 0

    monkeypatch.setattr(proc, "run_bounded", run)
    prompt = tmp_path / "wake.prompt.md"
    engine_codex.CodexEngine("gpt-6-luna").run(prompt, env={}, cwd=tmp_path, timeout=10)
    assert seen["first_output_s"] == engine_codex.FIRST_OUTPUT_S
    assert seen["first_event"]() is False
    stream = prompt.with_suffix(".out.jsonl")
    stream.write_text(
        '{"type": "thread.started"}\n{"type": "turn.started"}\n'
        '{"type": "item.completed", "item": {"type": "agent_message"}}\n')
    assert seen["first_event"]() is True


def test_omp_wakes_bound_thinking_and_honour_a_configured_level(tmp_path):
    cmd = engine_omp.command("m", tmp_path, tmp_path / "p.md")
    assert cmd[cmd.index("--thinking") + 1] == "low"
    cmd = engine_omp.command("m", tmp_path, tmp_path / "p.md", "minimal")
    assert cmd[cmd.index("--thinking") + 1] == "minimal"
    cmd = engine_omp.command("m", tmp_path, tmp_path / "p.md", "bogus")
    assert cmd[cmd.index("--thinking") + 1] == "low"



def test_omp_wakes_cap_subagents_through_their_own_overlay(tmp_path):
    """The cap must reach omp as a per-run overlay, never through the shared user config."""
    cmd = engine_omp.command("m", tmp_path, tmp_path / "p.md")
    overlay = Path(cmd[cmd.index("--config") + 1])
    assert overlay == engine_omp.overlay_file() and overlay.is_file()
    # No yaml dependency in the promotion venv: the shipped overlay is two scalars, read them directly.
    text = overlay.read_text(encoding="utf-8")
    assert "task:" in text and f"maxConcurrency: {engine_omp.SUBAGENT_CAP}" in text


def test_interactive_speaker_uses_the_same_overlay_as_a_normal_wake(tmp_path):
    """The room talks to an ordinary Mishe mind, with no speaker-specific persona setting."""
    normal = engine_omp.command("m", tmp_path, tmp_path / "p.md")
    rpc = engine_omp.rpc_command("m", tmp_path)
    assert Path(rpc[rpc.index("--config") + 1]) == Path(normal[normal.index("--config") + 1])
    assert Path(rpc[rpc.index("--config") + 1]) == engine_omp.overlay_file()
    text = engine_omp.overlay_file().read_text(encoding="utf-8")
    assert "personality" not in text


def test_qwen_command_is_headless_bounded_and_unpersisted():
    cmd = engine_qwen.command("qmodel_latest")
    assert cmd[:2] == ["qwen", "-p"]
    assert "--no-session-persistence" in cmd and "--permission-mode" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "dont_ask"
    assert cmd[cmd.index("--model") + 1] == "qmodel_latest"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert "Bash" in cmd and "Read" in cmd


def test_a_qwen_role_without_a_model_gets_a_usable_model(tmp_path):
    (tmp_path / "engines").mkdir()
    (tmp_path / "engines" / "p.json").write_text('{"engine":"qwen"}')
    engine = engines.for_role(tmp_path, "p")
    assert engine.name == "qwen"
    assert engine.model == engines.DEFAULT_QWEN_MODEL
    argv = engine_qwen.command(engine.model, engine.tools)
    assert argv[argv.index("--model") + 1] == engines.DEFAULT_QWEN_MODEL
    assert all(isinstance(part, str) for part in argv)


def test_qwen_tools_can_be_narrowed_per_role(tmp_path):
    (tmp_path / "engines").mkdir()
    (tmp_path / "engines" / "p.json").write_text('{"engine":"qwen","tools":["Read"]}')
    engine = engines.for_role(tmp_path, "p")
    assert engine.tools == ("Read",)
    cmd = engine_qwen.command(engine.model, engine.tools)
    assert cmd.count("--allowed-tools") == 1
    assert cmd[cmd.index("--allowed-tools") + 1] == "Read" and "Bash" not in cmd


def test_qwen_wake_retains_the_claude_shaped_envelope(tmp_path, monkeypatch):
    seen = {}
    def run(command, **kw):
        seen.update(command=command, **kw)
        return 0
    monkeypatch.setattr(proc, "run_bounded", run)
    prompt = tmp_path / "wake.prompt.md"
    assert engine_qwen.QwenEngine("qmodel_latest").run(prompt, env={}, cwd=tmp_path, timeout=10) == 0
    assert seen["stdin_from"] == prompt
    assert seen["stdout_to"] == tmp_path / "wake.prompt.out.json"
    assert seen["stderr_to"] == tmp_path / "wake.prompt.err"


def test_stderr_to_keeps_the_stdout_document_clean(tmp_path):
    out, err = tmp_path / "out.json", tmp_path / "err"
    code = proc.run_bounded(
        [sys.executable, "-c", "import sys; sys.stdout.write('{\"a\":1}'); sys.stderr.write('noise')"],
        env=dict(os.environ), cwd=tmp_path, timeout=10, stdout_to=out, stderr_to=err)
    assert code == 0
    assert out.read_text() == '{"a":1}'
    assert err.read_text() == "noise"


def test_stderr_joins_stdout_by_default(tmp_path):
    out = tmp_path / "out"
    code = proc.run_bounded(
        [sys.executable, "-c", "import sys; sys.stdout.write('a'); sys.stderr.write('b')"],
        env=dict(os.environ), cwd=tmp_path, timeout=10, stdout_to=out)
    assert code == 0
    assert out.read_text() == "ab"


def test_omp_wake_overlay_turns_off_the_intent_label():
    # With the injected `i` field, some models send the label and the arguments as two
    # calls; the label-only one is rejected as having no arguments (2027-01-01, iceman).
    overlay = engine_omp.overlay_file().read_text(encoding="utf-8")
    assert "tools:\n  intentTracing: false\n" in overlay


def test_omp_wake_overlay_sets_a_fixed_compaction_threshold():
    # The legacy threshold is contextWindow - reserve; routed models have 1M windows, so no
    # wake compacted across 559 long streams (2027-01-02). Fixed 60k makes long wakes compact.
    overlay = engine_omp.overlay_file().read_text(encoding="utf-8")
    assert "compaction:\n  thresholdTokens: 60000\n" in overlay

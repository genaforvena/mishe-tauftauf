import json
from pathlib import Path

import pytest

from mishe_tauftauf import codex_review, wall_review


REQUEST = {"version": 1, "input_hash": "h1", "questions": [{"id": "PATCH", "question": "q"}],
           "context": {"context_complete": True, "evidence_references": ["ref"]}}
FAILURE = RuntimeError("patch reader failed: reviewer exited 1")


def test_no_probe_configured_reraises_claude_failure(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_WALL_CODEX_PROBE", raising=False)
    with pytest.raises(RuntimeError) as caught:
        wall_review.codex_fallback(REQUEST, tmp_path, FAILURE)
    assert caught.value is FAILURE


def test_codex_clear_answer_is_returned_with_probe_from_config(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_WALL_CODEX_PROBE", raising=False)
    (tmp_path / "patch-review.json").write_text(json.dumps({"codex_probe_report": "/p/probe.json"}))
    seen = {}

    def fake_review(request, probe_path=None, instruction_text=None, **_):
        seen.update(probe=probe_path, instructions=instruction_text)
        return {"version": 1, "input_hash": "h1", "results": [{"id": "PATCH", "verdict": "clear", "reason": "ok", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    answer = wall_review.codex_fallback(REQUEST, tmp_path, FAILURE)
    assert answer["results"][0]["verdict"] == "clear"
    assert seen["probe"] == Path("/p/probe.json")
    assert seen["instructions"] == wall_review.PATCH_INSTRUCTIONS


def test_codex_unknown_fails_closed_and_keeps_claude_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")

    def fake_review(request, **_):
        return {"version": 1, "input_hash": "h1", "results": [{"id": "PATCH", "verdict": "unknown", "reason": "Checker unavailable.", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    with pytest.raises(RuntimeError) as caught:
        wall_review.codex_fallback(REQUEST, tmp_path, FAILURE)
    assert "reviewer exited 1" in str(caught.value)
    assert "Checker unavailable." in str(caught.value)


def test_claude_prompt_text_is_unchanged_prefix():
    assert wall_review.PATCH_INSTRUCTIONS.startswith("You independently review a scoped software patch.")
    assert "Return only JSON with version=1" in wall_review.PATCH_INSTRUCTIONS


def test_oversize_request_fails_closed_with_budget_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    called = []
    monkeypatch.setattr(codex_review, "review", lambda *a, **k: called.append(1))
    big = dict(REQUEST, context={"context_complete": True, "evidence_references": ["x" * 130_000]})
    with pytest.raises(RuntimeError) as caught:
        wall_review.codex_fallback(big, tmp_path, FAILURE)
    assert called == []
    assert "codex input budget" in str(caught.value)
    assert caught.value.__cause__ is FAILURE

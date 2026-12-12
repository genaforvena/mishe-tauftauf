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
    from mishe_tauftauf.wall_patch import MAX_REVIEW_REQUEST_BYTES
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    called = []
    monkeypatch.setattr(codex_review, "review", lambda *a, **k: called.append(1))
    big = dict(REQUEST, context={"context_complete": True, "evidence_references": ["x" * (MAX_REVIEW_REQUEST_BYTES + 1)]})
    with pytest.raises(RuntimeError) as caught:
        wall_review.codex_fallback(big, tmp_path, FAILURE)
    assert called == []
    assert "codex input budget" in str(caught.value)
    assert caught.value.__cause__ is FAILURE


def test_patch_sized_request_reaches_codex_with_review_budget(tmp_path, monkeypatch):
    """A request over the 120 KB draft-checker cap but under the review-request
    bound must reach the codex reader with that bound, not fail closed here.
    Measured 2026-12-12: the newest release's 6 KB diff rode in a 976 KB
    request, so the fallback was unreachable for ordinary patches."""
    from mishe_tauftauf.wall_patch import MAX_REVIEW_REQUEST_BYTES
    monkeypatch.delenv("MISHE_WALL_CODEX_PROBE", raising=False)
    (tmp_path / "patch-review.json").write_text(json.dumps({"codex_probe_report": "/p/probe.json"}))
    seen = {}

    def fake_review(request, probe_path=None, instruction_text=None, max_input_bytes=None, **_):
        seen.update(probe=probe_path, max_input_bytes=max_input_bytes)
        return {"version": 1, "input_hash": "h1", "results": [{"id": "PATCH", "verdict": "clear", "reason": "ok", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    big = dict(REQUEST, context={"context_complete": True, "evidence_references": ["x" * 200_000]})
    answer = wall_review.codex_fallback(big, tmp_path, FAILURE)
    assert answer["results"][0]["verdict"] == "clear"
    assert seen["max_input_bytes"] == MAX_REVIEW_REQUEST_BYTES
    assert seen["probe"] == Path("/p/probe.json")


def test_request_over_the_turn_limit_fails_closed_before_codex(tmp_path, monkeypatch):
    """Inside the 1.75 MB byte budget but over the CLI's 1,048,576-character turn
    limit: the CLI refuses after a turn starts (thread.started only), so the
    fallback must name the ceiling instead of spending the call.

    The byte budget is the looser ceiling (1,750,000 > 1,048,576), so plain
    ASCII of 1.1 MB fits the transport and still exceeds the turn limit; this is
    the ordinary shape, since multi-byte text only lowers the character count
    for the same bytes.
    """
    from mishe_tauftauf.codex_review import MAX_INPUT_CHARS
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    called = []
    monkeypatch.setattr(codex_review, "review", lambda *a, **k: called.append(1))
    request = dict(REQUEST, context={"context_complete": True, "evidence_references": ["x" * 1_100_000]})
    with pytest.raises(RuntimeError) as caught:
        wall_review.codex_fallback(request, tmp_path, FAILURE)
    assert called == []
    assert f"over the CLI turn limit of {MAX_INPUT_CHARS}" in str(caught.value)
    assert caught.value.__cause__ is FAILURE

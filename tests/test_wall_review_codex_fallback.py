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

def test_codex_fallback_names_the_installed_cli_when_path_lacks_it(tmp_path, monkeypatch):
    """A retry unit runs with the user manager's PATH, which has no ~/.local/bin.
    The fallback must still name the installed CLI absolutely instead of letting
    codex_review fail with FileNotFoundError (measured 2026-12-13)."""
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    monkeypatch.setattr(wall_review.shutil, "which", lambda name: None)
    fake_home = tmp_path / "home"
    installed = fake_home / ".local" / "bin" / "codex"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    monkeypatch.setenv("HOME", str(fake_home))
    seen = {}

    def fake_review(request, probe_path=None, instruction_text=None, **_):
        seen.update(kwargs=_)
        return {"version": 1, "input_hash": "h1", "results": [{"id": "PATCH", "verdict": "clear", "reason": "ok", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    wall_review.codex_fallback(REQUEST, tmp_path, FAILURE)
    assert seen["kwargs"]["cli"] == str(installed)


def test_codex_fallback_names_its_model_never_the_cli_default(tmp_path, monkeypatch):
    """The installed codex default (`gpt-6.2-sol`) is refused by the ChatGPT
    account, so the fallback must pass an explicit served model: the shipped
    default, or the site's `codex_model`, or `MISHE_WALL_CODEX_MODEL`."""
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    monkeypatch.delenv("MISHE_WALL_CODEX_MODEL", raising=False)
    seen = []

    def fake_review(request, **_):
        seen.append(_.get("model"))
        return {"version": 1, "input_hash": "h1", "results": [{"id": "PATCH", "verdict": "clear", "reason": "ok", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    wall_review.codex_fallback(REQUEST, tmp_path, FAILURE)
    (tmp_path / "patch-review.json").write_text(json.dumps({"codex_model": " gpt-6-luna \n"}))
    wall_review.codex_fallback(REQUEST, tmp_path, FAILURE)
    monkeypatch.setenv("MISHE_WALL_CODEX_MODEL", " codex-auto-review \n")
    wall_review.codex_fallback(REQUEST, tmp_path, FAILURE)
    assert seen == [codex_review.REVIEW_MODEL, "gpt-6-luna", "codex-auto-review"]
    assert codex_review.REVIEW_MODEL != "gpt-6.2-sol"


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


def _patch_shaped_request(module_chars):
    """A wall_patch-shaped request: mandatory patch evidence plus optional
    context modules the fallback may drop to fit the CLI turn limit."""
    return {"version": 1, "input_hash": "h1",
            "questions": [{"id": "PATCH", "question": "q"}],
            "context": {"context_complete": True,
                        "evidence_references": ["exact scoped patch bytes and test result"],
                        "patch": {"files": {"a.py": {"source_diff": "diff"}},
                                  "context_modules": {"modules": {"mod.py": "x" * module_chars},
                                                      "omitted_over_limit": [], "truncated": False,
                                                      "unresolved": [], "budget": {"mod.py": module_chars}}}}}


def test_request_over_the_turn_limit_fails_closed_before_codex(tmp_path, monkeypatch):
    """Over the CLI turn limit with nothing optional left to drop: the CLI
    refuses after a turn starts (thread.started only), so the fallback must
    name the ceiling instead of spending the call.

    The byte budget is the looser ceiling (1,750,000 > 1,048,576), so plain
    ASCII of 1.1 MB fits the transport and still exceeds the turn limit; this
    is the ordinary shape, since multi-byte text only lowers the character count
    for the same bytes. Mandatory evidence (here the reference list) is never
    dropped to fit.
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
    assert "no optional context left to drop" in str(caught.value)
    assert caught.value.__cause__ is FAILURE


def test_over_limit_request_shrinks_optional_context_and_reaches_codex(tmp_path, monkeypatch):
    """Measured 2026-12-12: release 1c0811d07958 rode in a 1,727,779-char
    request over the 1,048,576 turn limit but inside the 1.75 MB byte
    budget, so every codex fallback failed closed. The fallback now drops
    optional context modules (naming them, context_complete=false,
    input_hash recomputed) and reaches the reader; a clear answer counts.
    """
    from mishe_tauftauf.codex_review import MAX_INPUT_CHARS
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    seen = {}

    def fake_review(request, probe_path=None, instruction_text=None, max_input_bytes=None,
                    allow_incomplete_context=False, **_):
        seen.update(request=request, allow=allow_incomplete_context,
                    chars=len(json.dumps(request, ensure_ascii=False)))
        return {"version": 1, "input_hash": request["input_hash"],
                "results": [{"id": "PATCH", "verdict": "clear", "reason": "ok", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    request = _patch_shaped_request(1_100_000)
    assert len(json.dumps(request)) > MAX_INPUT_CHARS
    answer = wall_review.codex_fallback(request, tmp_path, FAILURE)
    assert answer["results"][0]["verdict"] == "clear"
    assert seen["chars"] <= MAX_INPUT_CHARS
    assert seen["allow"] is True
    shrunk = seen["request"]
    assert shrunk["context"]["context_complete"] is False
    modules = shrunk["context"]["patch"]["context_modules"]
    assert modules["modules"] == {}
    assert modules["omitted_over_limit"] == ["mod.py"]
    assert shrunk["context"]["patch"]["files"] == {"a.py": {"source_diff": "diff"}}
    assert shrunk["input_hash"] != "h1"
    # The caller's request is not mutated.
    assert request["context"]["patch"]["context_modules"]["modules"] != {}


def test_shrunk_request_unknown_verdict_still_fails_closed(tmp_path, monkeypatch):
    """Shrinking must not manufacture clearance: a reader that answers
    unknown on the shrunk context re-raises the claude failure."""
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")

    def fake_review(request, **_):
        return {"version": 1, "input_hash": request["input_hash"],
                "results": [{"id": "PATCH", "verdict": "unknown",
                             "reason": "insufficient context to assess deeper defects", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    with pytest.raises(RuntimeError) as caught:
        wall_review.codex_fallback(_patch_shaped_request(1_100_000), tmp_path, FAILURE)
    assert "codex fallback unknown" in str(caught.value)
    assert "insufficient context" in str(caught.value)
    assert caught.value.__cause__ is FAILURE


def _modules_insufficient_request(described_chars):
    """Modules cannot fit it alone: the mandatory files plus one described-path
    entry exceed the turn limit, so only dropping that entry reaches the limit."""
    files = {"changed.py": {"source_diff": "d" * 950_000}}
    files.update({f"described{i}.py": {"source_diff": "", "after_text": "x" * described_chars}
                  for i in range(2)})
    return {"version": 1, "input_hash": "h1",
            "questions": [{"id": "PATCH", "question": "q"}],
            "context": {"context_complete": True,
                        "evidence_references": ["exact scoped patch bytes and test result"],
                        "patch": {"files": files,
                                  "context_modules": {"modules": {"mod.py": "m" * 40_000},
                                                      "omitted_over_limit": [], "truncated": False,
                                                      "unresolved": [], "budget": {"mod.py": 40_000}}}}}


def test_described_path_entries_are_dropped_when_modules_alone_cannot_fit(tmp_path, monkeypatch):
    """Measured 2026-12-12: release 301f5ba493d8's request was 1,744,337 chars
    and its mandatory floor with every module dropped was still 1,065,065,
    over the 1,048,576 turn limit; its 11 described-path entries (182,492
    chars) were the next optional weight. Dropping them reached codex at
    882,185 chars with a concrete suspicious verdict, so the fallback must
    try them instead of failing closed while they remain.
    """
    from mishe_tauftauf.codex_review import MAX_INPUT_CHARS
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    seen = {}

    def fake_review(request, probe_path=None, instruction_text=None, max_input_bytes=None,
                    allow_incomplete_context=False, **_):
        seen.update(request=request, chars=len(json.dumps(request, ensure_ascii=False)),
                    allow=allow_incomplete_context)
        return {"version": 1, "input_hash": request["input_hash"],
                "results": [{"id": "PATCH", "verdict": "suspicious", "reason": "concrete", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    request = _modules_insufficient_request(60_000)
    assert len(json.dumps(request)) > MAX_INPUT_CHARS
    answer = wall_review.codex_fallback(request, tmp_path, FAILURE)
    assert answer["results"][0]["verdict"] == "suspicious"
    assert seen["chars"] <= MAX_INPUT_CHARS
    assert seen["allow"] is True
    patch = seen["request"]["context"]["patch"]
    # The changed file's diff is mandatory and stays.
    assert "changed.py" in patch["files"]
    omitted = patch["context_modules"]["omitted_over_limit"]
    assert "mod.py" in omitted
    assert [p for p in omitted if p.startswith("described")]
    for path in (p for p in omitted if p.startswith("described")):
        assert path not in patch["files"]
    assert seen["request"]["input_hash"] != "h1"


def test_request_over_the_limit_after_described_paths_fails_closed(tmp_path, monkeypatch):
    """When even the changed-file evidence alone is over the limit, the
    fallback still fails closed naming the ceiling instead of calling codex."""
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    called = []
    monkeypatch.setattr(codex_review, "review", lambda *a, **k: called.append(1))
    big = dict(REQUEST, context={"context_complete": True, "evidence_references": ["x" * 1_100_000]})
    with pytest.raises(RuntimeError) as caught:
        wall_review.codex_fallback(big, tmp_path, FAILURE)
    assert called == []
    assert "no optional context left to drop" in str(caught.value)


def _after_text_insufficient_request(after_chars):
    """Modules and described paths are gone and it still does not fit: only
    blanking a changed file's duplicate after_text reaches the limit."""
    files = {"changed.py": {"source_diff": "d" * 100_000, "after_text": "x" * after_chars},
             "described.py": {"source_diff": "", "after_text": "y" * 60_000}}
    return {"version": 1, "input_hash": "h1",
            "questions": [{"id": "PATCH", "question": "q"}],
            "context": {"context_complete": True,
                        "evidence_references": ["exact scoped patch bytes and test result"],
                        "patch": {"files": files,
                                  "context_modules": {"modules": {"mod.py": "m" * 40_000},
                                                      "omitted_over_limit": [], "truncated": False,
                                                      "unresolved": [], "budget": {"mod.py": 40_000}}}}}


def test_changed_after_text_is_blanked_when_modules_and_described_paths_cannot_fit(tmp_path, monkeypatch):
    """Measured 2026-12-12 on release 0f3bf3732: after modules and described
    paths were dropped the request floor was 1,360,678 chars, of which
    changed-file after_text was 1,056,248 against 108,597 chars of diffs.
    That after_text duplicates the diff's new bytes on files the builder
    sent whole because they are small, so the fallback blanks it (named
    after_text:<path>) instead of failing closed; the diff stays mandatory.
    """
    from mishe_tauftauf.codex_review import MAX_INPUT_CHARS
    monkeypatch.setenv("MISHE_WALL_CODEX_PROBE", "/p/probe.json")
    seen = {}

    def fake_review(request, probe_path=None, instruction_text=None, max_input_bytes=None,
                    allow_incomplete_context=False, **_):
        seen.update(request=request, chars=len(json.dumps(request, ensure_ascii=False)),
                    allow=allow_incomplete_context)
        return {"version": 1, "input_hash": request["input_hash"],
                "results": [{"id": "PATCH", "verdict": "clear", "reason": "ok", "evidence": []}]}

    monkeypatch.setattr(codex_review, "review", fake_review)
    request = _after_text_insufficient_request(950_000)
    assert len(json.dumps(request)) > MAX_INPUT_CHARS
    answer = wall_review.codex_fallback(request, tmp_path, FAILURE)
    assert answer["results"][0]["verdict"] == "clear"
    assert seen["chars"] <= MAX_INPUT_CHARS
    assert seen["allow"] is True
    patch = seen["request"]["context"]["patch"]
    assert "after_text:changed.py" in patch["context_modules"]["omitted_over_limit"]
    assert patch["files"]["changed.py"]["after_text"] == ""
    assert len(patch["files"]["changed.py"]["source_diff"]) == 100_000
    assert "described.py" not in patch["files"]
    # The caller's request is not mutated.
    assert len(request["context"]["patch"]["files"]["changed.py"]["after_text"]) == 950_000

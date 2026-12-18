"""Verdicts for checks/pub-reply-duplication.py: our own reply said twice."""
import importlib.util
import json
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "checks" / "pub-reply-duplication.py"

LONG = ("A reply long enough to count: the same paragraph posted twice in one "
        "thread is what a reader sees twice.")


def _module():
    spec = importlib.util.spec_from_file_location("pub_reply_duplication", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _comment(code, author, body, children=None, at="2026-12-11T00:00:00Z"):
    return {"id_code": code, "created_at": at, "body_html": "<p>%s</p>" % body,
            "user": {"username": author}, "children": children or []}


def _report(threads):
    return {"state": "KNOWN", "threads": threads}


def test_same_author_repeated_reply_in_one_thread_is_a_finding():
    mod = _module()
    nested = _comment("b", "us", LONG)
    report = _report([{"id": 1, "title": "T", "comments": [
        _comment("a", "us", LONG, [nested])]}])
    findings = mod.find_repeats(report)
    assert len(findings) == 1
    assert findings[0]["codes"] == ["a", "b"]


def test_markup_and_whitespace_do_not_hide_the_repeat():
    mod = _module()
    report = _report([{"id": 1, "title": "T", "comments": [
        _comment("a", "us", LONG),
        {"id_code": "b", "created_at": "2", "user": {"username": "us"},
         "body_html": "<p>%s\n</p>" % "  ".join(LONG.upper().split())}]}])
    assert len(mod.find_repeats(report)) == 1


def test_courtesy_another_author_and_another_thread_are_not_findings():
    mod = _module()
    report = _report([
        {"id": 1, "title": "T", "comments": [
            _comment("a", "us", "Thanks!"),
            _comment("b", "us", "Thanks!"),
            _comment("c", "them", LONG),
            _comment("d", "us", LONG)]},
        {"id": 2, "title": "U", "comments": [_comment("e", "us", LONG)]},
    ])
    assert mod.find_repeats(report) == []


def test_live_report_reads_red_and_exit_two(tmp_path):
    mod = _module()
    path = tmp_path / "comments.json"
    path.write_text(json.dumps(_report([{"id": 1, "title": "T", "comments": [
        _comment("a", "us", LONG), _comment("b", "us", LONG)]}])))
    assert mod.main(["--comments", str(path)]) == 2


def test_unreadable_report_is_unknown(tmp_path):
    mod = _module()
    path = tmp_path / "comments.json"
    path.write_text("{not json")
    assert mod.main(["--comments", str(path)]) == 3


def test_null_threads_is_unknown_not_green(tmp_path):
    # A report with "threads": null carries no evidence; reading it as an empty
    # list would print GREEN for a detector that saw nothing.
    mod = _module()
    path = tmp_path / "comments.json"
    path.write_text('{"threads": null}')
    assert mod.main(["--comments", str(path)]) == 3


def test_self_test_catches_its_controlled_repeat():
    assert _module()._self_test() == 0


def test_same_id_code_seen_twice_is_one_reply_not_a_repeat():
    # Thread 5273466 (2026-12-16): devto-watch page recovery appended 3pgfl
    # inside 3pg2b's fetched subtree and again as 3pg2b's own child. The same
    # comment twice in the retained report is one reply, not our saying it twice.
    mod = _module()
    dup = _comment("3pgfl", "us", LONG, at="2026-12-16T02:56:18Z")
    report = _report([{"id": 5273466, "title": "T", "comments": [
        _comment("3pg2b", "them", "a reader reply long enough to count here",
                 [dup, _comment("3pgfl", "us", LONG, at="2026-12-16T02:56:18Z")])]}])
    assert mod.find_repeats(report) == []

"""The same-title copy detector reads RED on a copy and GREEN on a revision."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "pub_title_duplication", ROOT / "checks" / "pub-title-duplication.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

BODY = "A paragraph of ordinary prose that stands on its own in the post."


def test_identical_copy_under_one_title_is_found():
    found = check.find_duplicates([
        {"id": 1, "title": "T", "body_markdown": BODY},
        {"id": 2, "title": "T", "body_markdown": BODY},
    ])
    assert [f["class"] for f in found] == ["identical"]
    assert found[0]["ids"] == ["1", "2"]


def test_truncated_copy_is_found_once():
    found = check.find_duplicates([
        {"id": 3, "title": "U", "body_markdown": BODY + "\n\nA closing note."},
        {"id": 4, "title": "U", "body_markdown": BODY},
    ])
    assert [f["class"] for f in found] == ["truncated"]
    assert found[0]["ids"] == ["4", "3"]


def test_revision_and_distinct_titles_are_not_copies():
    assert check.find_duplicates([
        {"id": 5, "title": "V", "body_markdown": "Revised post."},
        {"id": 6, "title": "V", "body_markdown": "A different, revised post."},
        {"id": 7, "title": "W", "body_markdown": BODY},
    ]) == []


def test_correction_notice_does_not_hide_a_copy():
    found = check.find_duplicates([
        {"id": 8, "title": "X", "body_markdown": "*Correction: see below.\n\n" + BODY},
        {"id": 9, "title": "X", "body_markdown": BODY},
    ])
    assert [f["class"] for f in found] == ["identical"]


def test_self_test_passes():
    assert check._self_test() == 0

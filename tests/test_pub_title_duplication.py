"""The same-title copy detector reads RED on a copy and GREEN on a revision."""
import importlib.util
import json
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

def test_truncated_copy_is_found_when_the_short_body_starts_on_a_blank_line():
    # The live shape (2026-12-08): the short copy led with a blank line, so the
    # untrimmed prefix test called it a revision and the pair stayed GREEN.
    found = check.find_duplicates([
        {"id": 10, "title": "Y", "body_markdown": "\n" + BODY + "\n"},
        {"id": 11, "title": "Y", "body_markdown": BODY + "\n\nA closing note."},
    ])
    assert [f["class"] for f in found] == ["truncated"]
    assert found[0]["ids"] == ["10", "11"]


def test_identical_copies_differing_only_in_edge_whitespace_are_found():
    # Reviewer finding on release e244c71a: 'X' and '\nX\n' were neither
    # identical (raw bodies differ) nor truncated (equal lengths), so they escaped.
    found = check.find_duplicates([
        {"id": 15, "title": "S", "body_markdown": BODY},
        {"id": 16, "title": "S", "body_markdown": "\n" + BODY + "\n"},
    ])
    assert [f["class"] for f in found] == ["identical"]
    assert found[0]["ids"] == ["15", "16"]


def test_revision_and_distinct_titles_are_not_copies():
    assert check.find_duplicates([
        {"id": 5, "title": "V", "body_markdown": "Revised post."},
        {"id": 6, "title": "V", "body_markdown": "A different, revised post."},
        {"id": 7, "title": "W", "body_markdown": BODY},
    ]) == []

def test_an_identical_pair_is_reported_once_and_a_longer_copy_separately():
    found = check.find_duplicates([
        {"id": 12, "title": "Z", "body_markdown": BODY},
        {"id": 13, "title": "Z", "body_markdown": BODY},
        {"id": 14, "title": "Z", "body_markdown": BODY + "\n\nA closing note."},
    ])
    pairs = sorted((f["class"], tuple(f["ids"])) for f in found)
    assert pairs == [("identical", ("12", "13")),
                     ("truncated", ("12", "14")),
                     ("truncated", ("13", "14"))]


def test_correction_notice_does_not_hide_a_copy():
    found = check.find_duplicates([
        {"id": 8, "title": "X", "body_markdown": "*Correction: see below.\n\n" + BODY},
        {"id": 9, "title": "X", "body_markdown": BODY},
    ])
    assert [f["class"] for f in found] == ["identical"]


def test_self_test_passes():
    assert check._self_test() == 0


class _Reply:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data


def _opener_for(pages):
    """A fake opener that serves pages[n-1] for page n and records the URLs asked."""
    asked = []

    def opener(request, timeout=None):
        url = request.full_url
        asked.append(url)
        page = int(url.rsplit("page=", 1)[1])
        return _Reply(pages[page - 1])

    return opener, asked


def _articles(count):
    return [{"title": "t%d" % i, "body_markdown": BODY} for i in range(count)]


def test_a_full_page_is_followed_to_the_short_page():
    pages = [_articles(check.PER_PAGE), _articles(3)]
    opener, asked = _opener_for(pages)
    got = check._fetch_published("https://dev.test", "k", opener=opener)
    assert len(got) == check.PER_PAGE + 3
    assert len(asked) == 2 and asked[1].endswith("page=2")


def test_a_read_that_never_ends_is_an_error_not_a_partial_list():
    import pytest
    pages = [_articles(check.PER_PAGE)] * check.MAX_PAGES
    opener, _ = _opener_for(pages)
    with pytest.raises(ValueError, match="partial"):
        check._fetch_published("https://dev.test", "k", opener=opener)

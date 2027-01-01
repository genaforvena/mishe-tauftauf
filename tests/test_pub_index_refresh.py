"""Tests for the index page refresh tool.

The tool answers one question: what should the index page's body be, given the
live page and the live account?  It exists because a hand-written note was PUT
over the page on 2026-12-11 and the whole post list and notice trail was
replaced by 1.2 KB.  The invariant under test is that a rebuild changes only
the post list (by adding missing posts) and prepends exactly one notice.

Every test names the mutation to the tool that would make it fail.
"""
from __future__ import annotations

import importlib.util
import sys

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


refresh = _load("pub_index_refresh", "checks/pub-index-refresh.py")

PAGE = (
    "\n> **Correction, older.** Earlier notices remain the trail.\n\n"
    "- 2026-01-01 — [One](https://dev.to/u/one) — tag\n"
    "- 2026-01-03 — [Three](https://dev.to/u/three) — tag\n\n"
    "**Conversations (biggest first, reader comments):**\n\n"
    "- [One](https://dev.to/u/one) — 2 reader comments\n")

ARTICLES = [
    {"id": 1, "title": "One", "url": "https://dev.to/u/one", "published": True,
     "published_at": "2026-01-01T00:00:00Z", "tag_list": ["tag"]},
    {"id": 2, "title": "Two", "url": "https://dev.to/u/two", "published": True,
     "published_at": "2026-01-02T00:00:00Z", "tag_list": ["tag", "other"]},
    {"id": 3, "title": "Three", "url": "https://dev.to/u/three", "published": True,
     "published_at": "2026-01-03T00:00:00Z", "tag_list": ["tag"]},
    {"id": 4, "title": "Draft", "url": "https://dev.to/u/draft", "published": False,
     "published_at": "2026-01-04T00:00:00Z", "tag_list": ["tag"]},
]

COUNTS = {"threads": 1, "total": 3, "reader": 2, "people": 1,
          "first": 1, "three": 1}


def test_missing_post_is_added_in_date_order():
    # Mutation: append instead of sort -> Two lands after Three.
    text, added = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05")
    assert added == 1
    assert text.index("[One]") < text.index("[Two]") < text.index("[Three]")


def test_unpublished_article_is_not_listed():
    # Mutation: drop the published filter -> Draft appears in the list.
    text, _ = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05")
    assert "Draft" not in text


def test_listed_posts_are_not_duplicated():
    # Mutation: re-append every post instead of only the missing ones.
    text, added = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05")
    assert added == 1
    assert text.count("[One](https://dev.to/u/one)") == 2  # list line and conversation line


def test_a_2027_dated_row_counts_as_listed():
    # Mutation: match list rows by the hard-coded "- 2026-" prefix -> a post
    # dated 2027 is treated as missing and appended again on every rebuild
    # (2027-01-01: the live index held 797 rows for 757 posts).
    page = (
        "- 2026-01-01 — [One](https://dev.to/u/one) — tag\n"
        "- 2027-01-01 — [Three](https://dev.to/u/three) — tag\n\n"
        "**Conversations (biggest first, reader comments):**\n\n"
        "- [One](https://dev.to/u/one) — 2 reader comments\n")
    articles = [a for a in ARTICLES if a["published"]]
    text, added = refresh.rebuild(page, articles, COUNTS, "2027-01-01")
    assert added == 1  # only Two is missing; Three's 2027 row is already listed
    assert text.count("- 2027-01-01 — [Three](https://dev.to/u/three) — tag") == 1


def test_duplicate_dated_rows_collapse_to_one():
    # Mutation: keep every dated row as written -> a page that already holds a
    # duplicate stays duplicated on every rebuild (40 duplicate rows observed).
    page = (
        "- 2026-01-01 — [One](https://dev.to/u/one) — tag\n"
        "- 2026-01-03 — [Three](https://dev.to/u/three) — tag\n"
        "- 2026-01-03 — [Three](https://dev.to/u/three) — tag\n\n"
        "**Conversations (biggest first, reader comments):**\n\n"
        "- [One](https://dev.to/u/one) — 2 reader comments\n")
    articles = [a for a in ARTICLES if a["published"]]
    text, added = refresh.rebuild(page, articles, COUNTS, "2026-01-05")
    assert added == 1  # only Two is missing
    assert text.count("- 2026-01-03 — [Three](https://dev.to/u/three) — tag") == 1


def test_post_sharing_a_title_with_a_listed_one_is_added():
    # Mutation: key "listed" on the title -> the second post of a title pair is
    # never listed, though the account holds both.
    page = ("- 2026-01-01 — [One](https://dev.to/u/one) — tag\n")
    articles = [
        {"title": "One", "url": "https://dev.to/u/one", "published": True,
         "published_at": "2026-01-01T00:00:00Z", "tag_list": ["tag"]},
        {"title": "One", "url": "https://dev.to/u/one-again", "published": True,
         "published_at": "2026-01-02T00:00:00Z", "tag_list": ["tag"]},
    ]
    text, added = refresh.rebuild(page, articles, COUNTS, "2026-01-05")
    assert added == 1
    assert "[One](https://dev.to/u/one-again)" in text


def test_conversation_section_is_unchanged():
    # Mutation: rebuild the whole body from data -> the conversation list is lost.
    text, _ = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05")
    assert (PAGE.split("**Conversations")[1]
            == text.split("**Conversations")[1])


def test_notice_is_prepended_with_account_counts():
    # Mutation: state the counts from the page instead of the account.
    text, _ = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05")
    head = text.split("Correction, older")[0]
    assert "**3 published posts and 3 distinct titles**" in head
    assert "1 of these posts carry a conversation: 3 comments in total, 2 of them from other authors, 1 different people" in head


def test_older_notice_trail_is_kept():
    # Mutation: replace the notice block instead of prepending.
    text, _ = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05")
    assert "Correction, older" in text


def test_page_without_list_is_refused():
    # Mutation: fall back to appending at the end -> the page is silently reshaped.
    try:
        refresh.rebuild("no list here\n", ARTICLES, COUNTS, "2026-01-05")
    except ValueError:
        return
    raise AssertionError("a page with no post list must be refused")


def test_front_matter_page_keeps_its_front_matter_first():
    # Mutation: always prepend the notice -> it lands above the title.
    page = '---\ntitle: "Every post"\n---\n\n- 2026-01-01 — [One](https://dev.to/u/one) — tag\n'
    text, _ = refresh.rebuild(page, ARTICLES, COUNTS, "2026-01-05")
    assert text.startswith('---\ntitle: "Every post"\n---\n\n> **Correction')


def test_self_test_fixture_passes():
    # Mutation: break any check inside the tool's own fixture.
    assert refresh._self_test() == 0


THREADS = {"1": 2, "3": 1}


def test_conversation_list_is_rebuilt_biggest_first():
    # Mutation: leave the list as it was -> One keeps 2 while Three gains 1 and
    # the order no longer matches the counts.
    text, _ = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05", THREADS)
    assert text.index("[One](https://dev.to/u/one) — 2") < text.index(
        "[Three](https://dev.to/u/three) — 1")


def test_post_that_gained_a_comment_appears_in_the_conversation_list():
    # Mutation: only rewrite existing lines -> Three, absent from the old list,
    # is never named though the account holds a reader comment on it.
    text, _ = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05", THREADS)
    assert "- [Three](https://dev.to/u/three) — 1 reader comment" in text


def test_conversation_count_is_pluralised_at_one():
    # Mutation: always write "comments" -> a single comment reads as many.
    text, _ = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05", THREADS)
    assert "1 reader comments" not in text


def test_unpublished_article_is_not_in_the_conversation_list():
    # Mutation: drop the published filter in the conversation rebuild.
    threads = dict(THREADS, **{"4": 9})
    text, _ = refresh.rebuild(PAGE, ARTICLES, COUNTS, "2026-01-05", threads)
    assert "Draft" not in text


def test_page_without_conversation_list_is_refused_when_threads_are_given():
    # Mutation: insert the list at the end -> the page is silently reshaped.
    page = "- 2026-01-01 — [One](https://dev.to/u/one) — tag\n"
    try:
        refresh.rebuild(page, ARTICLES, COUNTS, "2026-01-05", THREADS)
    except ValueError:
        return
    raise AssertionError("a page with no conversation list must be refused")


def test_page_refresh_states_the_count_parity_reads():
    # Mutation: reword the sentence -> devto-count-parity's regex no longer
    # finds the current count and the page silently reads as stale.
    text = refresh.refresh_page(PAGE, ARTICLES, "2026-01-05 00:00Z")
    found = refresh.STATEMENT.findall(text)
    assert found and int(found[0]) == 3


def test_page_refresh_keeps_every_older_line():
    # Mutation: rebuild the page from the account instead of prepending to the
    # live body -> the records and the notice trail are lost (2026-12-11).
    text = refresh.refresh_page(PAGE, ARTICLES, "2026-01-05 00:00Z")
    assert text.split("Correction, older", 1)[1] == PAGE.split(
        "Correction, older", 1)[1]


def test_page_refresh_notice_comes_before_the_older_ones():
    # Mutation: append the notice -> parity reads the older count as current.
    text = refresh.refresh_page(PAGE, ARTICLES, "2026-01-05 00:00Z")
    assert text.index("Correction, 2026-01-05") < text.index("Correction, older")


def test_page_refresh_names_the_newest_post_not_a_draft():
    # Mutation: take the first published article, or every article -> the
    # notice points a reader at an older post or at an unpublished draft.
    text = refresh.refresh_page(PAGE, ARTICLES, "2026-01-05 00:00Z")
    assert "[Three](https://dev.to/u/three)" in text
    assert "Draft" not in text


def test_page_refresh_keeps_front_matter_first():
    # Mutation: always prepend -> the notice lands above the page's title.
    page = '---\ntitle: "Duration"\ntags: a, b\n---\n\n> **Correction, older.** x\n'
    text = refresh.refresh_page(page, ARTICLES, "2026-01-05 00:00Z")
    assert text.startswith('---\ntitle: "Duration"\ntags: a, b\n---\n\n> **Correction, 2026-01-05')
    assert text.count("Correction, older") == 1


def test_page_refresh_refuses_an_account_with_nothing_published():
    # Mutation: state 0 posts -> the notice claims an empty account as current.
    articles = [a for a in ARTICLES if not a["published"]]
    try:
        refresh.refresh_page(PAGE, articles, "2026-01-05 00:00Z")
    except ValueError:
        return
    raise AssertionError("an empty account must be refused, not stated as 0")

#!/usr/bin/env python3
"""Rebuild the index page's post list and counts from the live account.

The index page (DEV 4893597) is one long markdown body: a trail of correction
notices, a list of every published post, and a conversation list.  It is
maintained by hand-editing that body and PUTting it back with
``mesh-devto-publish --update``.  A PUT replaces the whole body, so an update
built from a short note instead of the full live page silently deletes the
list and the notices.  That happened on 2026-12-11 03:26Z: the page fell from
about 82 KB to 1.2 KB and only the two structural failures in
``pub-index-self-claims`` showed it.

This tool builds the next body from the live page and the live account
instead of from a note. Two modes, both writing a file and never publishing:

* the index mode (default): every published post missing from the list is
  appended (in date order) and one correction notice is prepended with the
  counts read from the account; nothing else in the page is touched;
* ``--page-id ID``: one dated notice is prepended to any count page, carrying
  the account's published count and its newest post.  ``devto-count-parity``
  reads the first "the account now holds N published posts" sentence in the
  page body, so a page kept current by hand (the duration page 4894878 has no
  other tool) can be refreshed without editing 58 KB of body by hand.

The counts it states come from the same readers as
``pub-index-self-claims.py``: the same module is imported, so the two cannot
disagree about what a comment is.
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _claims():
    """The sibling detector, as a module: one definition of every count."""
    spec = importlib.util.spec_from_file_location(
        "pub_index_self_claims", HERE / "pub-index-self-claims.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ENTRY = re.compile(r"^- \d{4}-\d\d-\d\d — \[(.*)\]\(([^)]+)\)")
"""One line of the post list: its title and its URL.

Greedy title body so a title containing ``]`` (e.g. a ``[workspace]``
reference) still parses to the real URL; the old ``[^\\]]+`` stopped at the
first bracket and treated the row as missing, duplicating it on every rebuild.
"""
DATED_ROW = re.compile(r"^- \d{4}-\d\d-\d\d ")
"""Any dated list row, whatever its year. A year-specific prefix ("- 2026-")
missed every 2027 row, so each rebuild appended those posts again."""


def notice(posts: int, titles: int, threads: int, total: int, reader: int,
           people: int, first: int, three: int, added: int, stamp: str) -> str:
    """The correction line the rebuilt page carries."""
    return (
        "> **Correction, %s (account reading).** The index page's list was "
        "rebuilt from the live account: every one of the %d published posts is "
        "listed, including %d that the previous list had left out. "
        "The account now holds **%d published posts and %d distinct titles**. %d of "
        "these posts carry a conversation: %d comments in total, %d of them from "
        "other authors, %d different people. %d of these posts carry a "
        "correction or update notice as the first line of their body, and %d "
        "carry one within their first three lines. Earlier notices remain the "
        "trail."
        % (stamp, posts, added, posts, titles, threads, total, reader, people,
           first, three))


def entry_line(article: dict) -> str:
    """One list line, in the page's own format."""
    tags = ", ".join(t.strip() for t in (article.get("tag_list") or []))
    return "- %s — [%s](%s) — %s" % (
        (article.get("published_at") or "")[:10], article.get("title"),
        article.get("url"), tags)


CONVERSATION_HEAD = "**Conversations (biggest first, reader comments):**"
"""The line that opens the conversation list."""


def conversation_entry(article: dict, readers: int) -> str:
    """One conversation line, in the page's own format."""
    return "- [%s](%s) — %d reader comment%s" % (
        article.get("title"), article.get("url"), readers,
        "" if readers == 1 else "s")


def conversation_lines(articles: list[dict], threads: dict[str, int]) -> list[str]:
    """The conversation list as it should read, biggest first.

    The old list is dropped, not merged: it names a post by title and URL and
    carries a reader count, and a line whose count changed cannot be told from
    a line that is still right without re-reading every number.  ``threads``
    comes from the same reader as the detector, so the rebuilt list cannot
    disagree with the check that validates it.
    """
    rows = [(threads.get(str(a["id"])), a)
            for a in articles if a.get("published")]
    rows = [(readers, a) for readers, a in rows if readers]
    rows.sort(key=lambda row: (-row[0], row[1].get("url") or ""))
    return [conversation_entry(a, readers) for readers, a in rows]



STATEMENT = re.compile(r"account now holds\D{0,8}(\d+)\s+published posts")
"""The count sentence ``devto-count-parity`` reads: the first one is current."""


def account_statement(articles: list[dict], stamp: str) -> str:
    """One dated notice stating the account's count and its newest post.

    The sentence begins exactly as ``devto-count-parity`` reads it
    (``The account now holds N published posts``), so a page refreshed here
    and read there cannot disagree about the count.
    """
    published = [a for a in articles if a.get("published")]
    if not published:
        raise ValueError("the account reports no published articles")
    newest = max(published, key=lambda a: a.get("published_at") or "")
    return (
        "> **Correction, %s (account reading).** The account now holds "
        "**%d published posts** (%d distinct titles; read from the account list at "
        "this time). The newest is [%s](%s). This page's records are unchanged; "
        "only this notice is new."
        % (stamp, len(published), len({a.get("title") for a in published}),
           newest.get("title"), newest.get("url")))


def refresh_page(page: str, articles: list[dict], stamp: str) -> str:
    """The page body with one current notice prepended, nothing else changed.

    A PUT replaces the whole body, so the notice is prepended to the live
    body rather than written from a note: the records and the earlier
    notices survive byte for byte.
    """
    line = account_statement(articles, stamp)
    if page.startswith("---\n") and "\n---\n" in page:
        end = page.index("\n---\n") + len("\n---\n")
        return page[:end] + "\n" + line + "\n\n" + page[end:].lstrip("\n")
    return line + "\n\n" + page


def rebuild(page: str, articles: list[dict], counts: dict, stamp: str,
            threads: dict[str, int] | None = None) -> tuple[str, int]:
    """The next page body and how many entries were added.

    ``articles`` is every published article from the account, ``counts`` the
    readings of ``pub-index-self-claims`` (threads, total, reader, people,
    notices first line and within three).  The post list keeps its place and
    order; only missing posts are inserted, sorted by date.
    A post is listed when its URL is, not its title: two live posts can share
    one title, and a title-keyed check would never list the second.
    ``threads`` (the detector's per-post reader counts) rebuilds the
    conversation list when the page carries one; without it that list is left
    as it was, which is what a caller that has not read the threads needs.
    """
    published = [a for a in articles if a.get("published")]
    lines = page.splitlines()
    rows = [i for i, line in enumerate(lines) if DATED_ROW.match(line)]
    if not rows:
        raise ValueError("the page carries no post list to rebuild; refusing to guess")
    listed: set[str] = set()
    entries: list[str] = []
    for i in rows:
        line = lines[i]
        match = ENTRY.match(line)
        url = match.group(2) if match else None
        if url is not None:
            if url in listed:
                continue
            listed.add(url)
        entries.append(line)
    missing = [a for a in published if a.get("url") not in listed]
    entries += [entry_line(a) for a in missing]
    entries.sort(key=lambda line: line[2:12])
    body = lines[:rows[0]] + entries + lines[rows[-1] + 1:]
    if threads is not None:
        head = [i for i, line in enumerate(body) if line.strip() == CONVERSATION_HEAD]
        if not head:
            raise ValueError("the page carries no conversation list to rebuild; "
                             "refusing to guess")
        start = head[0] + 1
        end = start
        while end < len(body) and not body[end].startswith("- "):
            end += 1
        while end < len(body) and body[end].startswith("- "):
            end += 1
        # The old block kept the blank lines after the list and added one, so
        # every rebuild grew the page by a line.
        rest = body[end:]
        blanks = 0
        while blanks < len(rest) and not rest[blanks].strip():
            blanks += 1
        # Keep the separator: the history after the list sits under a run of
        # blank lines, and one blank line would glue it to the list.
        gap = [""] * blanks if blanks >= 2 else [""]
        body = (body[:start] + [""] + conversation_lines(published, threads)
                + gap + rest[blanks:])
    text = "\n".join(body) + ("\n" if page.endswith("\n") else "")
    line = notice(
        len(published), len({a.get("title") for a in published}),
        counts["threads"], counts["total"], counts["reader"], counts["people"],
        counts["first"], counts["three"], len(missing), stamp)
    if text.startswith("---\n") and "\n---\n" in text:
        end = text.index("\n---\n") + len("\n---\n")
        return text[:end] + "\n" + line + "\n\n" + text[end:], len(missing)
    # The API returns the body without front matter: the notice goes first.
    # The live body starts with its own blank line after the front matter, so
    # prepending "\n\n" left two blank lines between this notice and the
    # previous one on every rebuild; one blank line separates them.
    return line + "\n\n" + text.lstrip("\n"), len(missing)


def _self_test() -> int:
    """A page with one missing post gains exactly that post, and no other line."""
    page = (
        '---\ntitle: "Every post"\n---\n\n'
        "> **Correction, older.** Earlier notices remain the trail.\n\n"
        "- 2026-01-01 — [One](https://dev.to/u/one) — tag\n"
        "- 2026-01-03 — [Three](https://dev.to/u/three) — tag\n\n"
        "**Conversations (biggest first, reader comments):**\n\n"
        "- [One](https://dev.to/u/one) — 2 reader comments\n")
    articles = [
        {"id": 1, "title": "One", "url": "https://dev.to/u/one", "published": True,
         "published_at": "2026-01-01T00:00:00Z", "tag_list": ["tag"]},
        {"id": 2, "title": "Two", "url": "https://dev.to/u/two", "published": True,
         "published_at": "2026-01-02T00:00:00Z", "tag_list": ["tag"]},
        {"id": 3, "title": "Three", "url": "https://dev.to/u/three", "published": True,
         "published_at": "2026-01-03T00:00:00Z", "tag_list": ["tag"]},
        {"id": 4, "title": "Draft", "url": "https://dev.to/u/draft", "published": False,
         "published_at": "2026-01-04T00:00:00Z", "tag_list": ["tag"]},
    ]
    counts = {"threads": 1, "total": 3, "reader": 2, "people": 1,
              "first": 1, "three": 1}
    threads = {"2": 5, "1": 2}
    text, added = rebuild(page, articles, counts, "2026-01-05", threads)
    checks = [
        added == 1,
        text.count("- 2026-01-0") == 3,
        "[Two](https://dev.to/u/two)" in text,
        "Draft" not in text,
        text.index("[One]") < text.index("[Two]") < text.index("[Three]"),
        "**3 published posts and 3 distinct titles**" in text,
        "1 of these posts carry a conversation: 3 comments in total" in text,
        "**Conversations (biggest first, reader comments):**" in text,
        text.index("Correction, 2026-01-05") < text.index("Correction, older"),
        "- [Two](https://dev.to/u/two) — 5 reader comments" in text,
        "- [One](https://dev.to/u/one) — 2 reader comments" in text,
        text.index("[Two](https://dev.to/u/two) — 5")
        < text.index("[One](https://dev.to/u/one) — 2"),
        # The API body starts with a blank line after the front matter; the
        # new notice must not leave two blank lines above the previous one.
        "\n\n\n> **Correction" not in rebuild("\n" + page, articles, counts,
                                            "2026-01-05", threads)[0],
    ]
    untouched, _ = rebuild(page, articles, counts, "2026-01-05")
    checks.append(page.split("**Conversations")[1]
                  == untouched.split("**Conversations")[1])
    # The notice counts come from count_notices, the detector's rule, not a
    # weaker one of this module's own.  2026-12-19: an ad-hoc build script
    # counted only a body that STARTS with "> **Correction" and published
    # 19/20 where the detector's rule reads 24/30; a notice after a lead
    # paragraph is still a notice within the first three lines.
    lead_then_notice = "\n\n".join(
        ["> **Correction, 2026-01-01.** A correction at the head.",
         "A lead paragraph.",
         "> **Correction, 2026-01-02.** A correction after it."])
    weak_counts = dict(counts, first=1, three=1)
    weak_page, _ = rebuild(page, articles, weak_counts, "2026-01-05", threads)
    checks.append("1 of these posts carry a correction or update notice as the "
                  "first line of their body, and 1 carry one within their first "
                  "three lines" in weak_page)
    detector = _claims()
    mixed = {"1": lead_then_notice, "2": "> **Correction.** At the head.",
             "3": "No notice here."}
    # "1" has a notice on its first line and "2" on its first: two.  "1" also
    # has one within its first three content lines, so the three-line count is
    # two as well.
    checks.append(detector.count_notices(mixed, 1) == 2)
    checks.append(detector.count_notices(mixed, 3) == 2)
    # Page mode: one notice, prepended, and the rest of the body unchanged.
    refreshed = refresh_page(page, articles, "2026-01-05 00:00Z")
    checks += [
        STATEMENT.search(refreshed) is not None
        and int(STATEMENT.search(refreshed).group(1)) == 3,
        refreshed.index("Correction, 2026-01-05 00:00Z") < refreshed.index("Correction, older"),
        "[Three](https://dev.to/u/three)" in refreshed,
        refreshed.split("Correction, older", 1)[1]
        == page.split("Correction, older", 1)[1],
        refreshed.startswith('---\ntitle: "Every post"\n---\n\n> **Correction'),
        refresh_page("- 2026-01-01 — [One](https://dev.to/u/one) — tag\n",
                     articles, "2026-01-05").startswith("> **Correction, 2026-01-05"),
    ]
    # A title containing "]" must parse to its real URL, not be treated as a
    # missing post and duplicated. And an existing duplicate row collapses.
    bracket = {"id": 5, "title": "A [workspace] comment and a table",
               "url": "https://dev.to/u/bracket", "published": True,
               "published_at": "2026-01-02T00:00:00Z", "tag_list": ["tag"]}
    bracket_page = (
        '---\ntitle: "Every post"\n---\n\n'
        + entry_line(bracket) + "\n\n"
        + CONVERSATION_HEAD + "\n\n")
    bracket_text, bracket_added = rebuild(
        bracket_page, [bracket], counts, "2026-01-05", {})
    checks += [
        bracket_added == 0,
        bracket_text.count(bracket["url"]) == 1,
        ENTRY.match(entry_line(bracket)).group(2) == bracket["url"],
    ]
    # A 2027 row is a list row too: listed twice, it collapses to one and is
    # not appended again on the next rebuild.
    new_year = {"id": 6, "title": "A 2027 post", "url": "https://dev.to/u/y27",
                "published": True, "published_at": "2027-01-01T00:00:00Z",
                "tag_list": ["tag"]}
    new_year_page = (
        '---\ntitle: "Every post"\n---\n\n'
        + entry_line(new_year) + "\n" + entry_line(new_year) + "\n\n"
        + CONVERSATION_HEAD + "\n\n")
    new_year_text, new_year_added = rebuild(
        new_year_page, [new_year], counts, "2027-01-02", {})
    checks += [
        new_year_added == 0,
        new_year_text.count(new_year["url"]) == 1,
    ]
    dupe_row = entry_line(articles[0])
    dupe_page = (
        '---\ntitle: "Every post"\n---\n\n'
        + dupe_row + "\n" + dupe_row + "\n\n"
        + CONVERSATION_HEAD + "\n\n")
    dupe_text, dupe_added = rebuild(
        dupe_page, [articles[0]], counts, "2026-01-05", {})
    checks += [
        dupe_added == 0,
        dupe_text.count("https://dev.to/u/one") == 1,
    ]
    for number, ok in enumerate(checks):
        if not ok:
            print("self-test FAILED at check %d" % number)
            return 1
    print("self-test passed (%d checks)" % len(checks))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rebuild the index page's post list and counts from the "
                    "live account, writing the next body to a file.")
    parser.add_argument("--env", help="the credentials file carrying DEVTO_API_KEY")
    parser.add_argument("--index-id", type=int, default=4893597,
                        help="the index page (default 4893597)")
    parser.add_argument("--page-id", type=int, default=None,
                        help="refresh this count page instead of the index: one "
                             "dated notice stating the account's count, prepended "
                             "to its live body (e.g. 4894878, the duration page)")
    parser.add_argument("--out", help="where to write the next page body")
    parser.add_argument("--stamp", default=None,
                        help="the date or reading name the notice carries "
                             "(default: the current UTC reading; 'latest' hides age)")
    parser.add_argument("--self-test", action="store_true",
                        help="run the controlled fixture and exit")
    args = parser.parse_args(argv)
    if args.self_test:
        return _self_test()
    if not args.out:
        parser.error("--out is required (this tool never publishes)")
    if not args.stamp:
        args.stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%MZ")
    m = _claims()
    try:
        key = m.read_key(args.env)
        base = "https://dev.to"
        articles = m.read_account(base, key)
        published = [a for a in articles if a.get("published")]
        if not published:
            raise ValueError("the account reports no published articles")
        rows = {str(a["id"]): a for a in articles}
        if args.page_id is not None:
            row = rows.get(str(args.page_id))
            page = (row if row is not None
                    and isinstance(row.get("body_markdown"), str)
                    else m.read_article(base, key, args.page_id, row))
            body = page.get("body_markdown")
            if not isinstance(body, str) or not body:
                raise ValueError("page %d carries no body" % args.page_id)
            text, added = refresh_page(body, articles, args.stamp), 0
        else:
            row = rows.get(str(args.index_id))
            page = (row if row is not None
                    and isinstance(row.get("body_markdown"), str)
                    else m.read_article(base, key, args.index_id, row))
            body = page.get("body_markdown")
            if not isinstance(body, str):
                raise ValueError("the index page carries no body")
            threads, total, reader, people = m.read_threads(
                base, key, published, {m.USER})
            bodies = m.bodies_from_listing(published, base, key)
            counts = {"threads": len(threads), "total": total, "reader": reader,
                      "people": people,
                      "first": m.count_notices(bodies, 1),
                      "three": m.count_notices(bodies, 3)}
            text, added = rebuild(body, articles, counts, args.stamp, threads)
    except Exception as error:
        print("UNKNOWN: the page could not be rebuilt (%s)" % error)
        return 3
    Path(args.out).write_text(text, encoding="utf-8")
    print("wrote %s: %d entries added, %d posted"
          % (args.out, added,
             sum(1 for line in text.splitlines() if DATED_ROW.match(line))))
    return 0


if __name__ == "__main__":
    sys.exit(main())

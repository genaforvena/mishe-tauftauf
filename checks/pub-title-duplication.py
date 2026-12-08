#!/usr/bin/env python3
"""Detector: no two published DEV.to articles share a title with a copy of each other.

The gap this closes.  The paragraph detector (``pub-article-duplication.py``)
answers one question: does a body repeat a paragraph inside itself.  It does
not answer whether the same post was published twice.  On 2026-12-07 the live
account carried two same-title pairs (4452492 / 4632861 and 4398586 / 4629793)
and no signal read RED on them: the title-level audit lived only in the site's
``devto_dupes.py`` and its output reached a comments file, not a signal.

The rule, the same as ``devto_dupes.find_duplicates`` in the site:

* ``identical`` -- two published articles with the same title and the same
  body (after this plant's own leading correction notice is stripped);
* ``truncated`` -- two articles with the same title where one body is the
  other body minus its trailing block (the same post republished with its
  closing note dropped), after each body's edge whitespace is trimmed.

A revision is a different post and is not reported: only an exact copy or a
prefix of the same post is a duplicate.

Modes:

* ``--live --env FILE`` -- every published article on the DEV account, read
  through the account API.  This is the standing observation.
* ``--articles FILE`` -- a JSON list of article records (``id``, ``title``,
  ``body_markdown``), for a read taken elsewhere.
* ``--self-test`` -- a controlled failure: a fabricated same-title identical
  pair and a truncated pair must read RED; a same-title revision and two
  distinct titles must read GREEN.  A detector that cannot fail on a known
  copy cannot be trusted to fail on one.

Exit status: 0 no duplicate, 2 one or more found, 3 the question could not be
answered (UNKNOWN).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import itertools
from collections import defaultdict
from pathlib import Path

GREEN, RED, UNKNOWN = "GREEN", "RED", "UNKNOWN"
CORRECTION_PREFIX = "*Correction:"


def core(body: str) -> str:
    """The post's own text, without this plant's leading correction notice."""
    body = body or ""
    if body.startswith(CORRECTION_PREFIX):
        _head, sep, rest = body.partition("\n\n")
        if sep:
            return rest
    return body


def find_duplicates(articles: list[dict]) -> list[dict]:
    """Same-title copies: identical bodies, or one body a prefix of another."""
    by_title: dict[str, list[dict]] = defaultdict(list)
    for article in articles:
        by_title[article.get("title") or ""].append(article)

    findings: list[dict] = []
    for title, group in by_title.items():
        if len(group) < 2 or not title:
            continue
        bodies = [core(a.get("body_markdown") or "") for a in group]
        by_key: dict[str, list[int]] = defaultdict(list)
        for index, body in enumerate(bodies):
            by_key[body].append(index)
        # A pair already reported as identical is not reported again as a
        # truncation of itself (equal bodies are not a strict prefix, but a
        # group of three where two are equal and one is longer would otherwise
        # yield both classes for the same text).
        identical: set[frozenset[int]] = set()
        for body, indexes in by_key.items():
            if len(indexes) > 1:
                findings.append({
                    "class": "identical",
                    "title": title,
                    "ids": sorted(str(group[i].get("id")) for i in indexes),
                })
                identical.update(frozenset(pair) for pair in itertools.combinations(indexes, 2))
        for short_i, short in enumerate(bodies):
            for long_i, long_ in enumerate(bodies):
                # A strict prefix is the same post with its tail dropped; only
                # the longer side can be the prefixed one, so each pair is seen once.
                # Edge whitespace is trimmed: a body starting with a blank line,
                # or a prefix that ends on one, is still the same post. Measured
                # 2026-12-08: 4221092 is 4218940's text minus the closing note and
                # began with a blank line, so the untrimmed test read it as a
                # revision and the signal kept the pair GREEN.
                short_core, long_core = short.strip(), long_.strip()
                if short_core and len(short_core) < len(long_core) and long_core.startswith(short_core):
                    findings.append({
                        "class": "truncated",
                        "title": title,
                        "ids": [str(group[short_i].get("id")), str(group[long_i].get("id"))],
                        "dropped_characters": len(long_core) - len(short_core),
                    })
    return findings


def _verdict(findings: list[dict], total: int) -> int:
    for finding in findings:
        print("SAME-TITLE COPY (%s): %r articles %s"
              % (finding["class"], finding["title"][:120], ", ".join(finding["ids"])))
    print("VERDICT: %s — %s"
          % (RED if findings else GREEN,
             "%d same-title copy set(s) among %d published articles" % (len(findings), total)
             if findings else "no same-title copy among %d published articles" % total))
    return 2 if findings else 0


def _live_articles(env_file: str) -> list[dict]:
    """Every published article record on the DEV account.

    The key comes from the credentials file, never from an argument.  A read
    that fails is an error, not an empty account: "no duplicate" from a partial
    read would be the false negative this detector exists to prevent.
    """
    key = os.environ.get("DEVTO_API_KEY", "")
    if not key and env_file:
        try:
            for line in Path(env_file).read_text(encoding="utf-8").splitlines():
                if line.startswith("DEVTO_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip("\"'")
                    break
        except OSError as error:
            raise ValueError("credentials unreadable: %s" % error)
    if not key:
        raise ValueError("no DEVTO_API_KEY in %s" % (env_file or "the environment"))
    base = os.environ.get("MESH_DEVTO_API", "https://dev.to")
    return _fetch_published(base, key)


PER_PAGE = 1000
MAX_PAGES = 50


def _fetch_published(base: str, key: str, opener=urllib.request.urlopen) -> list[dict]:
    """Page through the DEV published list until a short page ends it.

    A full page means more may follow, so the read continues; hitting MAX_PAGES
    with a full last page is a partial read and raises, never a GREEN verdict.
    """
    articles: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        request = urllib.request.Request(
            "%s/api/articles/me/published?per_page=%d&page=%d" % (base, PER_PAGE, page),
            headers={"api-key": key, "User-Agent": "mesh-pub/1.0"})
        payload = json.load(opener(request, timeout=30))
        if not isinstance(payload, list):
            raise ValueError("the API did not answer with a list of articles")
        for article in payload:
            if not isinstance(article, dict) or not isinstance(article.get("body_markdown"), str):
                raise ValueError("an API article carries no body")
        articles.extend(payload)
        if len(payload) < PER_PAGE:
            return articles
    raise ValueError("more than %d pages of published articles; the read is partial" % MAX_PAGES)


def _self_test() -> int:
    body = "A paragraph of ordinary prose that stands on its own in the post."
    controlled = [
        {"id": 1, "title": "T", "body_markdown": body},
        {"id": 2, "title": "T", "body_markdown": body},
        {"id": 3, "title": "U", "body_markdown": body + "\n\nA closing note."},
        {"id": 4, "title": "U", "body_markdown": body},
        {"id": 5, "title": "V", "body_markdown": "Revised post."},
        {"id": 6, "title": "V", "body_markdown": "A different, revised post."},
        {"id": 7, "title": "W", "body_markdown": body},
    ]
    found = find_duplicates(controlled)
    classes = sorted(f["class"] for f in found)
    if classes != ["identical", "truncated"]:
        print("VERDICT: %s — the controlled same-title copies did not read RED (found %r)"
              % (RED, classes))
        return 1
    ids_in_findings = {tuple(f["ids"]) for f in found}
    if ("5", "6") in ids_in_findings or any("7" in f["ids"] for f in found):
        print("VERDICT: %s — a revision or a distinct title was reported as a copy" % RED)
        return 1
    print("VERDICT: GREEN — the controlled copies were caught; revisions and distinct titles were not")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true",
                        help="read every published article on the DEV account")
    parser.add_argument("--env", default="",
                        help="the credentials file carrying DEVTO_API_KEY")
    parser.add_argument("--articles", default="",
                        help="a JSON list of article records")
    parser.add_argument("--self-test", action="store_true",
                        help="run the controlled failure and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()
    if bool(args.live) + bool(args.articles) != 1:
        print("UNKNOWN: exactly one of --live or --articles is required")
        return 3
    try:
        if args.live:
            articles = _live_articles(args.env)
        else:
            articles = json.loads(Path(args.articles).read_text(encoding="utf-8"))
            if not isinstance(articles, list):
                raise ValueError("the capture is not a list of articles")
    except (OSError, ValueError, urllib.error.URLError) as error:
        print("UNKNOWN: the articles could not be read: %s" % error)
        return 3
    return _verdict(find_duplicates(articles), len(articles))


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Detector: one thread must not carry the same reply twice from the same voice.

The gap this closes.  On 2026-12-11 the thread under article 5229951 carried
two of our own replies with the same paragraph: ``3okoo`` at 03:05:42Z as a
top-level reply and ``3okpc`` at 03:13:59Z nested under the reader's answer.
A reader following the thread reads the same sentences twice.  The article
and title detectors compare posts, and ``devto-watch`` reports comment counts,
but nothing compared our replies with each other.

The rule.  Flatten every thread (a comment and all of its descendants), keep
the author and the text, strip the HTML, normalise whitespace and case, and
report every text of at least ``MIN_REPLY_CHARS`` characters that occurs more
than once in the same thread under the same author.  Two different people
saying the same short courtesy is not a defect, and the same sentence in two
different threads is not a repeat a reader of either thread sees.

The input is the retained observation ``pub/comments.json`` written by
``devto-watch``; this check never reads the network and never writes the
account.  A report that cannot be read is UNKNOWN, never a pass.

Modes:

* ``--comments FILE`` -- the retained ``comments.json`` report.
* ``--self-test`` -- a controlled failure: a fabricated report with one
  repeated reply must read RED, while a repeated courtesy, the same text from
  two authors and the same text in two threads must read GREEN.

Exit status: 0 no repeated reply, 2 one or more found, 3 the report could not
be read (UNKNOWN).
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from collections import defaultdict

GREEN, RED, UNKNOWN = "GREEN", "RED", "UNKNOWN"

MIN_REPLY_CHARS = 40
"""The shortest reply text that counts as a repeated sentence.

Measured on the 2026-12-11 report: the defect is a 344-character paragraph,
while the shortest deliberate repetition ("Thanks!") is far below 40.
"""

_TAG = re.compile(r"<[^>]+>")


def normalise(body_html: str) -> str:
    """The reader-visible text, whitespace and case folded."""
    text = html.unescape(_TAG.sub(" ", body_html or ""))
    return re.sub(r"\s+", " ", text).strip().casefold()


def flatten(comment: dict):
    """A comment and all of its descendants, depth first."""
    yield comment
    for child in comment.get("children") or []:
        yield from flatten(child)


def find_repeats(report: dict) -> list[dict]:
    """Every text repeated by the same author inside one thread.

    Identity is by ``id_code``: the watcher can recover the same comment
    twice (once inside a fetched parent's subtree, once as its own page
    node — thread 5273466, 2026-12-16, where ``3pgfl`` landed twice as a
    sibling of itself). One comment seen twice is one reply, not a repeat;
    only two distinct comments carrying the same text count.
    """
    findings: list[dict] = []
    for thread in report.get("threads") or []:
        seen: dict[tuple[str, str], list[dict]] = defaultdict(list)
        seen_codes: set[str] = set()
        for top in thread.get("comments") or []:
            for comment in flatten(top):
                code = comment.get("id_code")
                if code:
                    if code in seen_codes:
                        continue
                    seen_codes.add(code)
                author = (comment.get("user") or {}).get("username") or ""
                text = normalise(comment.get("body_html") or "")
                if author and len(text) >= MIN_REPLY_CHARS:
                    seen[(author, text)].append(comment)
        for (author, text), comments in seen.items():
            if len(comments) > 1:
                findings.append({
                    "thread": thread.get("id"),
                    "title": thread.get("title"),
                    "author": author,
                    "codes": [c.get("id_code") for c in comments],
                    "at": [c.get("created_at") for c in comments],
                    "text": text[:160],
                })
    return findings

def _verdict(findings: list[dict]) -> int:
    for finding in findings:
        print("REPEATED REPLY: thread %s by %s: %s"
              % (finding["thread"], finding["author"],
                 ", ".join("%s at %s" % (code, at) for code, at
                           in zip(finding["codes"], finding["at"]))))
        print("  %r" % finding["text"])
    print("VERDICT: %s" % (RED if findings else GREEN))
    return 2 if findings else 0


def _self_test() -> int:
    """One controlled repeat must read RED; four near misses must not."""
    long_text = ("A reply long enough to count: the same paragraph posted twice "
                 "in one thread is what a reader sees twice.")
    short = "Thanks!"
    report = {"threads": [
        {"id": 1, "title": "T", "comments": [
            {"id_code": "a", "created_at": "1", "body_html": "<p>%s</p>" % long_text,
             "user": {"username": "us"}, "children": [
                 {"id_code": "b", "created_at": "2",
                  "body_html": "<p>%s</p>" % long_text, "user": {"username": "us"}}]},
            {"id_code": "c", "created_at": "3", "body_html": "<p>%s</p>" % short,
             "user": {"username": "us"}},
            {"id_code": "d", "created_at": "4", "body_html": "<p>%s</p>" % short,
             "user": {"username": "us"}},
            {"id_code": "e", "created_at": "5", "body_html": "<p>%s</p>" % long_text,
             "user": {"username": "them"}}]},
        {"id": 2, "title": "U", "comments": [
            {"id_code": "f", "created_at": "6", "body_html": "<p>%s</p>" % long_text,
             "user": {"username": "us"}}]},
    ]}
    findings = find_repeats(report)
    if len(findings) != 1 or findings[0]["codes"] != ["a", "b"]:
        print("VERDICT: %s — expected exactly the a/b repeat, got %r"
              % (RED, [f["codes"] for f in findings]))
        return 1
    print("VERDICT: GREEN — the controlled repeat was caught; courtesy, "
          "another author and another thread were not")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--comments", default="",
                        help="the retained comments.json report")
    parser.add_argument("--self-test", action="store_true",
                        help="run the controlled failure and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()
    if not args.comments:
        parser.error("--comments is required (or --self-test)")
    try:
        report = json.loads(open(args.comments, encoding="utf-8").read())
        if not isinstance(report, dict) or not isinstance(report.get("threads"), list):
            raise ValueError("the report carries no threads")
    except (OSError, ValueError) as error:
        print("UNKNOWN: the comments report could not be read (%s)" % error)
        return 3
    return _verdict(find_repeats(report))


if __name__ == "__main__":
    sys.exit(main())

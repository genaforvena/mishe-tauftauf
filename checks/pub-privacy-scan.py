#!/usr/bin/env python3
"""Detector: no live or draft DEV.to text carries a private identifier.

The rule list was confirmed by Ilya on 2026-11-12 13:46Z ("ок") and delegated
to Mishe at 15:37Z/15:46Z.  Four rules cover what may not leave the plant:

  R1 no real names, email addresses, project/site names, household members,
     locations, device identities or account handles;
  R2 no internal ids, wall text, chat logs or raw JSON;
  R3 no copied private drafts or sensor/coordinate data;
  R4 no outward secret or non-generic client identity.

Why this check is a committed file and not a site-local script.  It used to
live at ``SITE_HOME/pub/bin/pub-privacy-scan``, outside the repository, and
the delivery gate's reviewer could not see it: on 2026-11-14 the review of the
duty that runs this check refused with "insufficient context to assess deeper
defects", naming the scanner's exit-code contract as missing evidence.  A
reviewer can only judge bytes it is given, so a check whose contract lives
outside the repository can never be reviewed.  Its three siblings —
``pub-index-self-claims.py``, ``pub-account-count-claims.py`` and
``pub-article-duplication.py`` — are all committed under ``checks/``; this one
is now the fourth.

The private term lists (names, places, devices, handles) stay site-local in
``SITE_HOME/pub/privacy-terms.json`` and are never committed: they are the
names, not the rule.  This file holds the structural patterns and the rule
logic, both of which are exactly what a reviewer needs to see.

Verdicts: GREEN when every item was read and none violated a rule, RED when
one did, UNKNOWN when an item could not be read.  A text that cannot be read
is UNKNOWN, never a pass.  Exit codes: 0 GREEN, 2 RED, 3 UNKNOWN.

What the scan reads, and what it did not read before 2026-11-14.  The comment
list endpoint answers a tree, and this scan used to read only its top level.
On this account that meant 18 comments out of 98: the other 80 are nested
replies, and every one of the 47 replies the account itself wrote is nested.
So the rule that is supposed to hold our own published replies had never held
one of them, while the lane read GREEN on every run.  The list endpoint also
withholds the newest tail of a long thread — the busiest thread here holds 54
comments and the list returned 50 — and those withheld comments were never
fetched.

Both are read now: the whole tree, and the tail recovered through
``/api/comments/<id_code>``.  A thread that is still short of the account's
own comment count after that recovery is UNKNOWN, because a comment nobody
read is a comment nobody can rule out.

The card description is read as well, and it was not before 2026-11-14.
DEV shows the description on every card and in every link preview, so a
private term in it is published as surely as one in the body, and DEV
freezes the description at creation: correcting the body does not correct
the card.  The publisher sends the description from the article's front
matter whenever the front matter names one, so the text is the account's
own.  An article that publishes no description carries no text to rule out
and is read as empty; a description that is present but unreadable is
UNKNOWN, because a description nobody could read is a description nobody
can rule out.

The draft pre-flight has always scanned the whole file as one body, so a
private term in a draft's front matter was already refused there.  What it
did not do was name the field: the verdict said ``body``, which is where a
reader would look and would not find it.  The front matter's description
field is now read as the description it is, and the front matter's canonical
URL as the canonical URL it is.

The canonical URL is published text too, and it was not read before
2026-11-14.  DEV renders it as the page's ``<link rel="canonical">`` and as a
visible "Originally published at" line under the title, and it is the one
published field that can name any host at all: the body and the description
are our own prose, but a canonical URL is an off-site address.  One article on
the account already carries one.  It is read from the article record in the
``--all`` run and from the front matter in the draft pre-flight, because the
publisher sends ``canonical_url:`` from there too.

The cover image is read for the same reason, and its address is what carries
the text: DEV serves the image from that address and shows it above the title,
so a device name in a filename or a private host in the path reaches every
reader.  The publisher sends ``cover_image:`` from the front matter too.

The account's own published profile is read too, and it was not before
2026-11-14.  DEV prints the profile name and summary under every article's
title and links the website and the social handles from the same byline, so a
private term in any of them reaches a reader through every article on the
account, and the lane read GREEN on all of them.  The account record is
fetched once, before the items: it also says whose replies are ours, so a
run that could not read it cannot tell our own text from a reader's either
and ends as UNKNOWN, never a pass.

One rule was wrong rather than missing.  The site-local terms file carried
the account owner's own name in ``names`` while its own note recorded that
Ilya's voice answer of 2026-11-12 14:45Z allows naming him.  The lane
therefore refused bodies that named him, which contradicts the grant the rule
was written from and pushes an author to write around it.  The allowed names
now live in ``allowed.own_names`` in the terms file, where the scanner reads
them; every other name stays forbidden.

Whose text decides the verdict.  A rule hit in the account's own text is RED:
we wrote it and we can correct it.  A rule hit inside a reader's comment is
evidence, not a violation of ours: we did not write it and we cannot edit it,
so it is counted and reported and never makes this lane RED.  Without that
separation, reading the full tree would turn the lane RED on a reader's own
sha256 attestation — a fact about the reader, not about us.  The account's
username is read from the API, not from the terms file, so an edit of the
terms cannot make the scan lose sight of our own replies.

The verdict reaches the plant bus as well as the report file, because a scan
whose result lives only in a file is invisible to the bus.  On 2026-11-13 the
report file said GREEN at 22:25Z while the signal still said RED from 20:35Z,
because the run was made by hand and never reached the bus.  So every ``--all``
run publishes its own verdict through the canonical CLI, and a run that cannot
publish it says so and leaves the signal alone (never a silent GREEN).

Output never contains the matched text: only the item id, the field and the
rule code.
"""
from __future__ import annotations

import argparse
import html
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

GREEN = "GREEN"
RED = "RED"
UNKNOWN = "UNKNOWN"

API = "https://dev.to/api"
#: The pause after each answered DEV request.  The pace limit is on the
#: request rate, so the pause belongs to the request (measured 2026-12-10: the
#: --all run paced per ARTICLE and per article field read, which is three
#: pauses per article for one answer).
REQUEST_PACE_S = 0.4
MAX_AGE_SECONDS = 86400  # a report older than this is UNKNOWN for the signal
SIGNAL_NAME = "pub-privacy-scan"
SELF_TEST_SIGNAL = "pub-privacy-scan-selftest"

#: The site home.  Every site-local path is read from here, so the check never
#: guesses a location from its own working directory.  It is read from the
#: environment because the plant's own units bind it, and a test run may bind a
#: disposable site instead: every site-local path below is also named by an
#: argument, so the check never depends on this default.
SITE = Path(os.environ.get("MISHE_SEED_HOME", Path(__file__).resolve().parents[1]))

#: The site-local rule terms.  Never committed: these are the names, not the rule.
TERMS_FILE = SITE / "pub" / "privacy-terms.json"

#: The report the scan writes, site-local and never committed.
REPORT = SITE / "pub" / "privacy-scan.json"

#: The credentials file.  It holds DEVTO_API_KEY; the key never reaches a
#: process list, so it is read from a file and never taken as an argument.
ENV_FILE = Path(os.environ.get("MESH_DEVTO_ENV", str(SITE / "pub" / "access" / "devto.env")))

#: The operator CLI used to publish the verdict.
CLI = SITE / "bin" / "mishe"

#: A draft's front matter.  The publisher reads the description and the
#: canonical URL out of it, so the pre-flight reads what the write will publish.
FRONT_MATTER = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.S)


# ---- R2/R3/R4 structural patterns (no private terms here) -------------------------
STRUCTURAL = [
    ("R1", "email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    # An address, not any four dotted numbers. Every octet is 0-255 and the
    # first is never 0 (that range is reserved), so `dash 0.5.13.5` is not an
    # address. The lookarounds refuse a dotted or digit neighbour on either
    # side, so a longer dotted run does not donate an address-shaped suffix
    # (`256.1.2.3.4` matched `1.2.3.4` under plain `\b`, refusing a draft that
    # names a version). Residual ambiguity: a version whose four parts all
    # lie in 1-255 (e.g. `1.2.3.4`) is indistinguishable from an address by
    # shape, and still reads RED.
    ("R1", "ipv4", re.compile(r"(?<![\d.])(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]\d|[1-9])"
                              r"(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}(?!\.?\d)")),
    ("R1", "mac", re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")),
    # lat/lon pairs: nonzero integer part and 4+ decimals; statistical intervals like [0.153, 0.198] do not match
    ("R3", "coordinates", re.compile(r"-?[1-9]\d{0,2}\.\d{4,}\s*,\s*-?[1-9]\d{0,2}\.\d{4,}")),
    ("R3", "sensor-status", re.compile(
        r"\b(?:camera frame|photo of)\b[^.]{0,80}\b(?:silent|offline|inactive|stopped|missing|absent)\b"
        r"|\b(?:silent|offline|inactive|stopped|missing|absent)\b[^.]{0,80}\b(?:camera frame|photo of)\b"
        # A known household stream can be described without the site-local
        # camera terms. Require explicit household context so the plant's own
        # monitoring prose does not become household sensor state.
        r"|\bhousehold\b[^.]{0,160}\b(?:perception|sensor|collector|stream)\b[^.]{0,120}"
        r"\b(?:silent|offline|inactive|stopped|missing|absent)\b"
        r"|\b(?:silent|offline|inactive|stopped|missing|absent)\b[^.]{0,120}"
        r"\b(?:perception|sensor|collector|stream)\b[^.]{0,160}\bhousehold\b", re.I)),
    ("R3", "sensor-absence-duration", re.compile(
        r"\b(?:camera frame|photo of)\b[^.]{0,80}\b(?:absence|silence|gap)\b[^.]{0,60}\b\d+\s+days\b"
        r"|\b\d+\s+days\b[^.]{0,60}\b(?:of\s+)?(?:absence|silence|gap)\b[^.]{0,80}\b(?:camera frame|photo of)\b", re.I)),
    ("R2", "internal-id", re.compile(r"#\d{5,}\b|\b(?:dm|chat|inbox|wake)[ -]?#?\d{6,}\b|\bwake-[a-z]+-\d{6,}")),
    ("R2", "wall-marker", re.compile(r"^#{1,3}\s*(?:Plate|Next command|What would change my mind|Recent factual outcomes|Missing next actions)\b", re.M)),
    ("R2", "chat-log", re.compile(r"^\s*\|\s*\[dm\]|\bv1 0{10,}", re.M)),
    ("R4", "secret", re.compile(r"DEVTO_API_KEY|api[-_ ]?key\s*[:=]|Bearer\s+[A-Za-z0-9._-]{16,}", re.I)),
    ("R4", "client-identity", re.compile(r"User-Agent\s*[:=]", re.I)),
]
RAW_JSON_KEY = re.compile(r'"[A-Za-z_][A-Za-z0-9_]*"\s*:\s*("|\d|\[|\{|true\b|false\b|null\b)')

# A sha/digest is an internal id unless it is a reference to someone else's public code.
# Two references are allowed (decisions recorded 2026-11-13, operator/standing-approvals.md):
#   - a sha that is part of a URL into a public repository;
#   - a sha inside a FENCED code block, which is quoted program output, so the sha belongs
#     to that program's output and not to our internal id space. An INLINE code span
#     (``` `digest` ```) is our own prose and is still a violation.
SHA_TOKEN = re.compile(r"\b[0-9a-f]{40}\b|\b[0-9a-f]{64}\b")
FENCED_BLOCK = re.compile(r"^```.*?^```", re.S | re.M)


def strip_fenced_blocks(text: str) -> str:
    """Remove fenced code blocks so their contents are not scanned as our own prose."""
    return FENCED_BLOCK.sub("", text)


def sha_violations(text: str, public_repo_rx: list) -> bool:
    """True when a sha/digest in `text` is an internal id rather than a public reference."""
    if not SHA_TOKEN.search(text):
        return False
    if any(rx.search(text) for rx in public_repo_rx):
        # The whole body names a public repository: a sha next to it is that repo's commit.
        for m in SHA_TOKEN.finditer(text):
            window = text[max(0, m.start() - 260):m.end() + 60]
            if not any(rx.search(window) for rx in public_repo_rx):
                return True
        return False
    return True


def load_terms(terms_file: Path | None = None) -> dict:
    """Return {rule: [(code, compiled_regex)]} from the site-local term file.

    A missing or unreadable term file is an error (the caller reports UNKNOWN), never an
    empty list that would quietly pass everything.
    """
    raw = json.loads(Path(terms_file or TERMS_FILE).read_text(encoding="utf-8"))
    allowed = raw.get("allowed", {})
    # The account owner's OWN name is allowed, and the rule has to say so here.
    # Ilya's voice answer of 2026-11-12 14:45Z: "it is totally fine to mention
    # me, mishe, mesh, all projects", recorded in operator/standing-approvals.md.
    # The terms file used to carry "Ilya" in `names` while its own note said the
    # opposite, so the lane REFUSED a body that named him and the site-local copy
    # of the rule contradicted the grant it was written from.  A rule that refuses
    # what the owner allowed is not a stricter rule: it is a wrong one, and it
    # pushes an author to write around it instead of writing freely.
    allowed_names = {str(n).casefold() for n in allowed.get("own_names", [])}
    out = []
    for group in ("names", "places", "devices", "projects", "handles", "household"):
        for term in raw.get(group, []):
            if group == "names" and str(term).casefold() in allowed_names:
                continue
            out.append(("R1", group, re.compile(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", re.I)))
    for term in raw.get("sensor", []):
        out.append(("R3", "sensor-term", re.compile(re.escape(term), re.I)))
    own = allowed.get("own_handle", [])
    # A dev.to link to the account's OWN posts is allowed (canonical_url decision, 2026-11-13).
    # A link to somebody else's handle is not: the pattern matches any handle EXCEPT ours.
    foreign = []
    for handle in own:
        foreign.append(re.compile(r"dev\.to/(?!" + re.escape(handle) + r")[A-Za-z0-9_]+_[0-9a-f]{8,}"))
    if not foreign:
        foreign.append(re.compile(r"dev\.to/[A-Za-z0-9_]+_[0-9a-f]{8,}"))
    public_repo_rx = [re.compile(re.escape(u)) for u in allowed.get("public_repo_urls", [])]
    return {"terms": out, "foreign_handles": foreign, "public_repo_rx": public_repo_rx}


def _scan_once(text: str, terms: list, foreign_handles: list, public_repo_rx: list) -> list[tuple[str, str]]:
    """The rules applied to one form of the text."""
    hits: list[tuple[str, str]] = []
    for rule, code, rx in STRUCTURAL:
        # These two broad sensor patterns describe status prose, and appear in
        # quoted program-output examples. Treat fenced blocks like the other
        # quoted-output rules while leaving every other structural rule intact.
        scan_text = strip_fenced_blocks(text) if code in {
            "sensor-status", "sensor-absence-duration"
        } else text
        if rx.search(scan_text):
            hits.append((rule, code))
    # Raw JSON is a violation in our own prose (an internal state dump). A fenced code block is
    # quoted program output, the same exemption the sha rule already takes (decision recorded
    # 2026-11-13, operator/standing-approvals.md): the JSON belongs to the program, not to our
    # internal evidence space. Every other rule still reads the fenced content, so a device
    # name, a wake id, an email or a secret inside a block stays RED.
    if len(RAW_JSON_KEY.findall(strip_fenced_blocks(text))) >= 2:
        hits.append(("R2", "raw-json"))
    for rule, code, rx in terms:
        if rx.search(text):
            hits.append((rule, code))
    for rx in foreign_handles:
        if rx.search(text):
            hits.append(("R1", "dev-handle"))
            break
    if sha_violations(strip_fenced_blocks(text), list(public_repo_rx)):
        hits.append(("R2", "sha-or-digest"))
    return hits


def scan_text(text: str, terms: list, foreign_handles: list = (), public_repo_rx: list = ()) -> list[tuple[str, str]]:
    """Return [(rule, code)] for violations. Never returns matched text."""
    hits = _scan_once(text, terms, foreign_handles, public_repo_rx)
    # A URL is published percent-encoded, and DEV serves the cover image and
    # the social card from the ENCODED address it stores.  So a device name in
    # a path reached a reader as `mesh-home` inside `...%2Fmesh-home%2F...`,
    # which no rule matched: the term was there and the scan read it as clean.
    # The decoded form is read as well, so an encoded term is the term.
    # Each round removes at least one escape, so the loop ends: a string with
    # no escape left decodes to itself.
    decoded = text
    for _ in range(4):
        decoded = urllib.parse.unquote(decoded)
        if decoded == text:
            break
        hits += _scan_once(decoded, terms, foreign_handles, public_repo_rx)
    return sorted(set(hits))


def text_or_unknown(text) -> tuple[bool, str]:
    if not isinstance(text, str):
        return False, ""
    return True, text


# ---- DEV reads (GET only) ----------------------------------------------------------
def read_key(env_file: str) -> str:
    """The account key, from the site's own credentials file.

    The key never comes from an argument, so it never reaches a process list.
    A credentials file that cannot be read is an error, never an empty key:
    reporting "clean" from an account that could not be read would be the
    false negative this check exists to avoid.
    """
    key = os.environ.get("DEVTO_API_KEY", "")
    if not key and env_file:
        try:
            for line in Path(env_file).read_text(encoding="utf-8").splitlines():
                if line.startswith("DEVTO_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip("\"'")
                    break
        except (OSError, UnicodeDecodeError):
            key = ""
    if not key:
        raise ValueError("DEVTO_API_KEY missing")
    return key


_API_PARTS = urllib.parse.urlsplit(API)
_CONNECTION: dict = {"conn": None}


def _fetch_path(path: str, headers: dict) -> bytes:
    """One GET on the kept-alive dev.to connection, for a root-relative path.

    2026-11-24: every request paid a fresh TLS handshake (1-5 s each to dev.to
    from this host), and the scan makes some 300 sequential requests, so a run
    reached its 540 s ceiling and the producer failed. One reused connection
    answers in about 0.35 s. A non-2xx answer raises urllib's HTTPError and a
    transport failure raises URLError, so callers and the retry loop are
    unchanged; a failed connection is dropped and the next call reconnects.
    """
    conn = _CONNECTION["conn"]
    if conn is None:
        conn = http.client.HTTPSConnection(_API_PARTS.netloc, timeout=25)
        _CONNECTION["conn"] = conn
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
    except (OSError, http.client.HTTPException) as err:
        conn.close()
        _CONNECTION["conn"] = None
        raise urllib.error.URLError(err) from err
    if resp.status >= 400:
        raise urllib.error.HTTPError(API + path, resp.status, resp.reason, resp.headers, None)
    return body


def _fetch(path: str, headers: dict) -> bytes:
    return _fetch_path(_API_PARTS.path + path, headers)


def read_page(url: str) -> str:
    """Read a rendered public article page as text, never the API.

    The comment list endpoint can 404 for a live thread that the rendered page
    carries in full (measured 2026-12-19 on article 5310502: the list and its
    paged retry both 404 while /api/comments/<id_code> and the page answer).
    The read is the same public page a reader sees, read-only and without the
    account key.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.netloc != _API_PARTS.netloc:
        raise ValueError("article url is not on the DEV host")
    path = parts.path + ("?" + parts.query if parts.query else "")
    headers = {"User-Agent": "mesh-pub/1.0"}
    delays = (2, 5, 30, 65)
    for attempt in range(len(delays) + 1):
        try:
            body = _fetch_path(path, headers)
        except urllib.error.HTTPError as err:
            if err.code == 429 and attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            raise
        except urllib.error.URLError:
            if attempt == len(delays):
                raise
            time.sleep(delays[attempt])
        else:
            time.sleep(REQUEST_PACE_S)
            return body.decode("utf-8", "replace")


def get(path: str, key: str | None = None):
    headers = {"User-Agent": "mesh-pub/1.0"}
    if key:
        headers["api-key"] = key
    # Retries for a transient transport failure (2026-11-22: an SSL
    # UNEXPECTED_EOF left 4 live items UNKNOWN in one run, and one retry at 2 s
    # still left 5 UNKNOWN at 13:01Z).  Three attempts with growing backoff.
    # A 429 is also retried, with a longer backoff: measured 2026-11-30, the
    # ~300-request --all run hit DEV's per-minute rate limit and 30-52 items
    # went UNKNOWN on _read_error=HTTPError, so a 2 s or 5 s pause does not
    # clear the minute window.  Other HTTP errors are answers, not drops.
    delays = (2, 5, 30, 65)
    for attempt in range(len(delays) + 1):
        try:
            body = json.loads(_fetch(path, headers))
        except urllib.error.HTTPError as err:
            if err.code == 429 and attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            raise
        except urllib.error.URLError:
            if attempt == len(delays):
                raise
            time.sleep(delays[attempt])
        else:
            # The pace belongs to the request.  Measured 2026-12-10: the
            # --all run spent 0.4 s per ARTICLE (289 pauses) and again per
            # article read and per comments read, while the pace limit is on
            # DEV's answer rate.  One pause per answered request keeps the
            # same rate and costs one pause per request.
            time.sleep(REQUEST_PACE_S)
            return body


def page_rows(path: str, key: str) -> list[dict]:
    rows_out, page = [], 1
    while True:
        rows = get(f"{path}?per_page=100&page={page}", key)
        if not rows:
            return rows_out
        rows_out.extend(rows)
        if len(rows) < 100:
            return rows_out
        page += 1


def _listing_row_is_whole(row) -> bool:
    """Whether a published listing row carries the whole article.

    The scan reads seven published fields.  A row that carries every one of
    them in the shape the scan reads is used as the article; a row that is
    missing one, or carries it in another shape, is not guessed at: the by-id
    read answers instead.  ``cover_image`` is read as an address or as
    nothing, so both count as present.
    """
    if not isinstance(row, dict):
        return False
    if not isinstance(row.get("title"), str):
        return False
    if not isinstance(row.get("body_markdown"), str):
        return False
    if not isinstance(row.get("tag_list"), list):
        return False
    if not isinstance(row.get("description"), str):
        return False
    if not isinstance(row.get("canonical_url"), str):
        return False
    if row.get("cover_image") is not None and not isinstance(row.get("cover_image"), str):
        return False
    if not isinstance(row.get("comments_count"), int):
        return False
    return True


def collect(key: str) -> list[dict]:
    items: list[dict] = []
    sources = [("live", "/articles/me/published"), ("draft", "/articles/me/unpublished")]
    seen: set[int] = set()
    for state, path in sources:
        for row in page_rows(path, key):
            aid = row["id"]
            if aid in seen:
                continue
            seen.add(aid)
            # DEV answers 404 for GET /articles/{id} on unpublished drafts, but the
            # unpublished listing already carries body_markdown, title and tag_list.
            item = {"id": aid, "state": state}
            if state == "draft":
                item["row"] = row
            else:
                # The published listing already carries every field read_item
                # needs: body_markdown, title, tag_list, description,
                # canonical_url, cover_image and comments_count.  Measured
                # 2026-12-10 on all 273 published rows, and a by-id read of 15
                # of them answered the same values, so the row is the article.
                # It is also the fallback when DEV answers 404 on
                # GET /articles/{id} for a just-published article that is live
                # in this listing and on its public page (first seen on
                # 5079796, 2026-11-20).
                item["listing_row"] = row
            items.append(item)
    return items


def flatten_comments(nodes: list, acc: list | None = None) -> list:
    """Every comment in a thread, nested replies included.

    The list endpoint answers a tree: each comment carries its replies in a
    ``children`` array.  Reading only the top level of that tree sees the
    comments nobody replied to and none of the conversation.  On this account
    18 comments are top-level and 80 are nested, and every reply the account
    itself wrote is nested, so the top level alone never saw one of ours.
    """
    acc = [] if acc is None else acc
    for node in nodes or []:
        acc.append(node)
        flatten_comments(node.get("children") or [], acc)
    return acc


def deepest_leaf(nodes: list):
    """The first leaf of a comment tree, where the withheld tail continues."""
    leaf = None
    for node in nodes or []:
        children = node.get("children") or []
        if children:
            deeper = deepest_leaf(children)
            if deeper is not None:
                leaf = deeper
        if leaf is None:
            leaf = node
    return leaf


def recover_tail(comments: list, key: str) -> list:
    """Recover the comments the list endpoint withheld.

    ``/api/comments?a_id=`` answers with the first fifty comments of a thread.
    The busiest thread on this account holds fifty-four, and the four withheld
    ones are the newest: a reader reply that no scan has ever read.  The
    single-comment endpoint answers a node with its children in full, so the
    tail is reached by walking down from the deepest node the list did return.

    A node that cannot be read stops the walk.  The caller compares the thread
    with the account's own count and reads a shortfall as UNKNOWN.
    """
    tail = deepest_leaf(comments)
    if tail is None or not tail.get("id_code"):
        return comments
    queue, seen = [tail], set()
    while queue:
        parent = queue.pop(0)
        code = parent.get("id_code")
        if not code or code in seen:
            continue
        seen.add(code)
        try:
            node = get(f"/comments/{code}", key)
        except (urllib.error.URLError, ValueError, TypeError):
            break
        if not isinstance(node, dict):
            break
        known = {c.get("id_code") for c in parent.get("children") or []}
        added = [c for c in node.get("children") or []
                 if c.get("id_code") not in known]
        parent.setdefault("children", []).extend(added)
        queue.extend(added)
    return comments


#: A rendered article page carries every comment of the thread in a div that
#: names its id_code (data-path) and its reply depth (comment--deep-N).  Same
#: markup devto-watch uses to recover a thread the comment API withholds.
PAGE_DIV_RE = re.compile(r'<div\b[^>]*id="comment-node-[^"]*"[^>]*>', re.S)
COMMENT_PATH_RE = re.compile(r'data-path="[^"]*/comments/([0-9a-z]+)"')
DEPTH_RE = re.compile(r'comment--deep-(\d+)')


def page_comment_nodes(html_text: str) -> list[tuple[str, str | None]]:
    """Return (id_code, parent_id_code or None) for comments on a rendered page."""
    nodes: list[tuple[str, str | None]] = []
    open_by_depth: dict[int, str] = {}
    for tag in PAGE_DIV_RE.findall(html_text or ""):
        path = COMMENT_PATH_RE.search(tag)
        if path is None:
            continue
        depth = DEPTH_RE.search(tag)
        code = path.group(1)
        level = int(depth.group(1)) if depth else 0
        parent = open_by_depth.get(level - 1)
        nodes.append((code, parent))
        open_by_depth[level] = code
        for deeper in [key for key in open_by_depth if key > level]:
            del open_by_depth[deeper]
    return nodes


def recover_from_page(comments: list, url, key: str) -> list:
    """Add comments the comment APIs could not reach, then read each node.

    When the list endpoint 404s for a live thread with a claimed comment count,
    the rendered page still carries it.  Each missing comment is read through
    ``/api/comments/<id_code>`` so the scan text and tree shape match every
    other comment.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.netloc != _API_PARTS.netloc:
        return comments
    index: dict[str, dict] = {}

    def collect(nodes: list) -> None:
        for node in nodes or []:
            code = node.get("id_code")
            if code:
                index[code] = node
            collect(node.get("children") or [])

    collect(comments)
    for code, parent in page_comment_nodes(read_page(url)):
        if code in index:
            continue
        node = get(f"/comments/{code}", key)
        if not isinstance(node, dict):
            continue
        node.setdefault("children", [])
        if parent and parent in index:
            index[parent].setdefault("children", []).append(node)
        else:
            comments.append(node)
        collect([node])
    return comments


#: The profile fields DEV publishes next to every article.  Each one is shown
#: to a reader: the name and the summary are the byline under the title, the
#: website and the social handles are the links in the byline, and the location
#: is printed next to them.
PROFILE_FIELDS = ("name", "summary", "location", "website_url",
                  "twitter_username", "github_username")


def read_account(key: str) -> dict:
    """The account's own record: its username and the profile it publishes.

    One read answers both.  The username says whose replies are ours: a
    foreign comment is a reader's text, which we can neither edit nor answer,
    so a rule hit inside it is evidence and not a violation of ours.
    Attribution is read from the account itself, never from the terms file,
    so the scan cannot lose its own replies by a term list that was edited.

    The profile is published text the scan could not see before 2026-11-14.
    DEV prints the profile name and summary under every article's title and
    links the website and the social handles from the same byline, so a
    private term in any of them reaches a reader through every article on the
    account — and the lane read GREEN on all of them.

    A field the account does not carry is empty text, which is nothing to rule
    out.  A record that cannot be read at all raises, and the caller reports
    UNKNOWN: an account nobody read is an account nobody can rule out.
    """
    payload = get("/users/me", key)
    if not isinstance(payload, dict):
        raise ValueError("the API did not answer with the account")
    username = payload.get("username")
    if not isinstance(username, str) or not username:
        raise ValueError("the account carries no username")
    profile = {}
    for field in PROFILE_FIELDS:
        value = payload.get(field)
        profile[field] = value if isinstance(value, str) else ""
    return {"username": username, "profile": profile}


def read_item(item: dict, key: str, owner: str = "") -> dict:
    """Fetch body, title, tags, card description and the account's own replies.

    Unreadable parts are UNKNOWN, never a pass.  The thread is read in full:
    every nested reply, and the tail the list endpoint withheld.

    The card description is read too.  DEV shows it on every card and in every
    link preview, and it is frozen at creation, so a corrected body keeps
    showing the sentence the description was written with.  It is our own
    text: the publisher sends it from the front matter whenever the front
    matter names one.

    A live article whose by-id GET 404s is read from the published listing row
    captured in `collect`; the listing carries every field scanned here.  A
    404 without that row, or any other fetch failure, stays UNKNOWN.
    """
    fields: dict[str, object] = {}
    expected = None
    article_url = None
    try:
        if "row" in item:
            art = item["row"]
        elif _listing_row_is_whole(item.get("listing_row")):
            # The published listing already carries the whole article: measured
            # 2026-12-10 on all 273 published rows, title, body_markdown,
            # tag_list, description, canonical_url, cover_image and
            # comments_count are present, and a by-id read of 15 articles
            # (shortest, longest and middle bodies) answered the same values.
            # The by-id read of every live article was the run's largest cost:
            # 273 extra requests plus their 0.4 s pace put the scan on its
            # 540 s ceiling, which failed the producer at 22:38Z.  The listing
            # row is read from the same account in the same run, so it is the
            # same snapshot, not an older one.
            art = item["listing_row"]
        else:
            try:
                art = get(f"/articles/{item['id']}", key)
            except urllib.error.HTTPError as err:
                if err.code != 404 or "listing_row" not in item:
                    raise
                art = item["listing_row"]
        fields["title"] = art.get("title")
        fields["body"] = art.get("body_markdown")
        fields["tags"] = " ".join(art.get("tag_list") or []) if isinstance(art.get("tag_list"), list) else art.get("tag_list")
        fields["description"] = art.get("description")
        # The canonical URL is published text too.  DEV renders it as the
        # page's <link rel="canonical"> and as a visible "Originally published
        # at <host>" line under the title, and it is the one place an OFF-SITE
        # address reaches a reader: the body and the description are ours, but
        # a canonical URL can name any host at all.  It was not read before
        # 2026-11-14, so a private term inside one reached every reader of
        # that article while the lane read GREEN on it.
        fields["canonical_url"] = art.get("canonical_url")
        article_url = art.get("url")
        # The cover image is published too, and it is read as its URL: DEV
        # serves the image from that address and shows it above the title, so a
        # term inside the address (a device name in a filename, a private host
        # in the path) reaches every reader of the article.  It was not read
        # before 2026-11-14.  The publisher sends it from the front matter, so
        # the draft pre-flight reads it there as well.
        fields["cover_image"] = art.get("cover_image")
        if isinstance(art.get("comments_count"), int):
            expected = art["comments_count"]
    except (urllib.error.URLError, ValueError, KeyError, TypeError) as err:
        fields["_read_error"] = type(err).__name__
    if expected == 0:
        # The article snapshot (the listing row) reports no comments, so there
        # is no thread to read (measured 2026-12-31: 712 of 758 items carry
        # comments_count 0, and a 20-item zero-count sample answered from
        # empty threads).  The listing row is the same snapshot the article
        # fields are read from, so this reads no older state.  The ~712 fewer
        # GETs cut the run from ~425 s to ~40 s and take the scan out of the
        # DEV shared-key 429 contention whose 2/5/30/65 s backoffs pushed the
        # hourly run past the producer's 900 s timeout on 2026-12-31 (timeouts
        # at 09:00Z and 10:01Z).
        fields["replies"] = []
        fields["foreign_replies"] = []
        return fields
    own: list[str] = []
    foreign: list[str] = []
    try:
        try:
            tree = get(f"/comments?a_id={item['id']}")
        except urllib.error.HTTPError as err:
            # Measured 2026-12-08: DEV answers 404 for /api/comments?a_id= on
            # article 5215572, which has no comments (the by-id read says
            # comments_count=0, the page says data-comments-count="0"), while
            # its neighbours answer 200 [].  With no comments to read the
            # thread is empty; a 404 on an article that claims comments is a
            # thread nobody could read and stays UNKNOWN, as does any other
            # status.
            # An unpublished draft has no public thread at all, so DEV's 404 on
            # its comments is the answer "none", not an unreadable thread
            # (measured 2026-12-09: draft 4615648 answered 404 here and read
            # UNKNOWN on every scan, with its own text clean).  The same draft's
            # listing row still carries the comment count it had while it was
            # published (4615648: 2, its live twin 4633089 has 3 in the thread
            # API), and the alternate comment paths 404 too, so that shortfall is
            # recorded with its cause: an unreadable thread on a draft, never a
            # pass.  Re-measured 2026-12-13 with the account key: the same 404
            # comes back with an `api-key` header, so an authenticated read does
            # not reach a draft's thread and this UNKNOWN has no fetch that
            # would clear it.
            # Measured 2026-12-16: the same 404 comes for a live article that
            # *has* a comment (5273466: comments_count=1, the rendered page
            # carries 3pg2b and /api/comments/3pg2b answers it), so mapping a
            # claimed-comment 404 to _reply_error hid a recoverable shape
            # behind a transport error.  A 404 is an empty list answer here,
            # exactly as in devto-watch: the expected count is kept, tail
            # recovery runs, and any residual is _reply_shortfall below --
            # still UNKNOWN, never a pass over unread comments.
            if err.code != 404:
                raise
            # Measured 2026-12-16 (pub-index-self-claims): DEV answers 404
            # for the bare /api/comments?a_id= on live articles that have
            # comments while the same URL with &page=1 answers (5273466 bare
            # 404 / page=1 returns its comment).  A bare 404 therefore
            # retries paged before the thread is treated as empty; a paged
            # 404 falls back to the empty-list handling below.
            try:
                tree = get(f"/comments?a_id={item['id']}&page=1")
            except urllib.error.HTTPError as page_err:
                if page_err.code != 404:
                    raise
                tree = []
                if expected and item.get("state") == "draft":
                    fields["_reply_unreadable_draft"] = expected
        if not isinstance(tree, list):
            raise ValueError("the comments of article %r are not a list" % item["id"])
        every = flatten_comments(tree)
        if expected is not None and len(every) < expected:
            tree = recover_tail(tree, key)
            every = flatten_comments(tree)
        if expected is not None and len(every) < expected and item.get("state") != "draft" and article_url:
            # A live thread whose list endpoint 404s (measured 2026-12-19 on
            # 5310502: list and paged retry 404, /api/comments/<id_code> and
            # the rendered page answer) is recovered from the page before the
            # shortfall is recorded, so the scan can read the comments and
            # rule them out instead of staying UNKNOWN forever.
            tree = recover_from_page(tree, article_url, key)
            every = flatten_comments(tree)
        for comment in every:
            text = html.unescape(re.sub(r"<[^>]+>", " ", comment.get("body_html") or ""))
            username = (comment.get("user") or {}).get("username")
            if username == owner:
                own.append(text)
            else:
                foreign.append(text)
        fields["replies"] = own
        fields["foreign_replies"] = foreign
        if expected is not None and len(every) < expected:
            # A comment nobody read is a comment nobody can rule out.  On a
            # draft the cause is already named above (there is no public
            # thread to read); on a live thread this is the residual after
            # tail recovery.
            if "_reply_unreadable_draft" not in fields:
                fields["_reply_shortfall"] = expected - len(every)
    except (urllib.error.URLError, ValueError, TypeError) as err:
        fields["_reply_error"] = type(err).__name__
    return fields


def verdict_for(fields: dict, terms: list, foreign_handles: list = (), public_repo_rx: list = ()) -> tuple[str, list[tuple[str, str, str]]]:
    """Return (verdict, violations) where violations are (field, rule, code).

    A violation in the account's OWN text is RED: we wrote it and we can
    correct it.  A rule hit inside a reader's comment is evidence, not a
    violation of ours: we did not write it and we cannot edit it, so it is
    recorded and counted, but it does not make this lane RED.  Without that
    separation, reading the full tree would turn the lane RED on a reader's
    own sha256 attestation, which is a fact about the reader and not about us.
    """
    violations: list[tuple[str, str, str]] = []
    unknown = False
    if "_read_error" in fields:
        unknown = True
    if "_reply_error" in fields:
        unknown = True
    # A draft's unreadable thread is recorded once, with its cause
    # (`_reply_unreadable_draft`, a count): an unpublished draft has no public
    # thread, so the listing row's remembered count can never be read while it
    # stays a draft.  `_reply_shortfall` is the residual for a LIVE thread that
    # is still short after tail recovery, where the missing comments might
    # exist and be fetched.  Both are UNKNOWN, but reporting a draft as both
    # says "2 unreadable and 2 missing", which is one fact twice.
    if "_reply_shortfall" in fields or "_reply_unreadable_draft" in fields:
        unknown = True
    for name in ("title", "body", "tags"):
        ok, text = text_or_unknown(fields.get(name))
        if not ok:
            unknown = True
            continue
        for rule, code in scan_text(text, terms, foreign_handles, public_repo_rx):
            violations.append((name, rule, code))
    # The card description is published text too: DEV shows it on every card
    # and in every link preview.  An article that publishes no description
    # carries no text to rule out and is read as empty; a description that is
    # present but unreadable is UNKNOWN, because a description nobody could
    # read is a description nobody can rule out.
    if fields.get("description") is not None:
        ok, text = text_or_unknown(fields.get("description"))
        if not ok:
            unknown = True
        else:
            for rule, code in scan_text(text, terms, foreign_handles, public_repo_rx):
                violations.append(("description", rule, code))
    # The canonical URL is read for the same reason as the description: DEV
    # publishes it as the page's canonical link and as a visible line under the
    # title, so a rule hit inside it reaches a reader.  An article that names
    # no canonical URL carries no text to rule out and is read as empty; a
    # canonical URL that is present but unreadable is UNKNOWN, because a
    # canonical URL nobody could read is one nobody can rule out.
    if fields.get("canonical_url") is not None:
        ok, text = text_or_unknown(fields.get("canonical_url"))
        if not ok:
            unknown = True
        else:
            for rule, code in scan_text(text, terms, foreign_handles, public_repo_rx):
                violations.append(("canonical_url", rule, code))
    # The cover image is read for the same reason.  An article that publishes
    # no cover image carries no text to rule out and is read as empty; a cover
    # image that is present but unreadable is UNKNOWN, because a cover image
    # nobody could read is one nobody can rule out.
    if fields.get("cover_image") is not None:
        ok, text = text_or_unknown(fields.get("cover_image"))
        if not ok:
            unknown = True
        else:
            for rule, code in scan_text(text, terms, foreign_handles, public_repo_rx):
                violations.append(("cover_image", rule, code))
    # The account's own profile is published on every article page: DEV prints
    # the name and the summary under the title and links the website and the
    # social handles from the same byline.  It was not read before 2026-11-14,
    # so a private term in it reached every article on the account while the
    # lane read GREEN on all of them.
    #
    # A profile that could not be read never reaches this function: the
    # account record is read once, before the items, and a record that cannot
    # be read ends the run as UNKNOWN.  That is the honest state, because the
    # same record says whose replies are ours, so a run that could not read it
    # cannot tell our own text from a reader's either.
    profile = fields.get("profile")
    if isinstance(profile, dict):
        for field in sorted(profile):
            ok, text = text_or_unknown(profile[field])
            if not ok:
                unknown = True
                continue
            for rule, code in scan_text(text, terms, foreign_handles, public_repo_rx):
                violations.append((f"profile.{field}", rule, code))
    for n, reply in enumerate(fields.get("replies") or []):
        for rule, code in scan_text(reply, terms, foreign_handles, public_repo_rx):
            violations.append((f"reply[{n}]", rule, code))
    if violations:
        return RED, violations
    if unknown:
        return UNKNOWN, []
    return GREEN, []


def foreign_findings(fields: dict, terms: list, foreign_handles: list = (), public_repo_rx: list = ()) -> list[tuple[str, str, str]]:
    """The rule hits inside other authors' comments, for the record.

    These are reported, counted and never RED.  A reader who posts a device
    name or a digest in their own comment has not leaked anything of ours, and
    the account cannot edit or retract it; the honest response is to know it
    and to say so, not to raise a RED the account cannot clear.
    """
    found: list[tuple[str, str, str]] = []
    for n, reply in enumerate(fields.get("foreign_replies") or []):
        for rule, code in scan_text(reply, terms, foreign_handles, public_repo_rx):
            found.append((f"foreign[{n}]", rule, code))
    return found


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def publish_verdict(verdict: str, detail: str, *, signal: str = SIGNAL_NAME, cli: Path | None = None) -> bool:
    """Record this scan's verdict on the plant bus.

    The report file and the bus are two readers of one fact, so the scan writes
    both. Publishing is done through the canonical CLI (``mishe signal observe``),
    which is the only writer that also re-arms the expiry timer and lets the
    subscriber path trigger fire; writing the signal file by hand would refresh
    the reading without waking anybody.

    An UNKNOWN reading is recorded with ``observe-unknown``, because "UNKNOWN" is
    a state and not a reading: observing it as a value would store a fresh OK
    reading and hide the very failure it names.

    Returns True when the bus carries the verdict. False means it could not be
    published, which the caller reports; the signal is then left as it was, which
    is UNKNOWN or RED rather than a false GREEN.
    """
    if cli is None:
        cli = SITE / "bin" / "mishe"
    if not cli.exists():
        print(f"pub-privacy-scan: no mishe CLI at {cli}; the signal was not published")
        return False
    if verdict == UNKNOWN:
        cmd = [str(cli), "signal", "observe-unknown", signal,
               "--reason", detail[:200], "--source", "run:checks/pub-privacy-scan.py"]
    else:
        cmd = [str(cli), "signal", "observe", signal, verdict,
               "--reason", detail[:200], "--source", "run:checks/pub-privacy-scan.py"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=dict(os.environ))
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"pub-privacy-scan: could not publish {verdict} to the signal: {type(exc).__name__}")
        return False
    if proc.returncode != 0:
        print(f"pub-privacy-scan: could not publish {verdict} to the signal: "
              f"exit {proc.returncode} {(proc.stderr or '').strip()[:200]}")
        return False
    # Nothing on success: the caller already printed the verdict and its counts, and the
    # producer appends this whole stdout to the bus reason, so a second "signal NAME =
    # VERDICT" line made one run read as two verdicts with the CLI's "(edge)" as a cause
    # (2026-12-11).  A failure below/above still prints: that is the one thing the counts
    # line does not say.
    return True


def self_test(terms_file: Path | None = None) -> int:
    """Controlled failure: a known violation must be RED; clean and unreadable must not pass.

    The cases below also pin the 2026-11-13 decisions: the account's OWN handle and a sha
    that is a public-repository reference are allowed, while a FOREIGN handle, an inline
    internal digest and a wake id stay RED.
    """
    loaded = load_terms(terms_file)
    terms = loaded["terms"]
    foreign_handles = loaded["foreign_handles"]
    public_repo_rx = loaded["public_repo_rx"]
    own = "https://dev.to/ilya_mozerov_867dbdd91feb/some-post-1abc"
    foreign = "https://dev.to/someone_else_99aa11bb22/some-post-2xyz"
    cases = {
        "clean": ({"title": "A plain note", "body": "A sentence about a gate.", "tags": "dev", "replies": ["Thanks."]}, GREEN),
        "known-violation": ({"title": "x", "body": "Contact probe@example.com for the plan.", "tags": "", "replies": []}, RED),
        "unreadable": ({"title": "x", "_read_error": "HTTPError"}, UNKNOWN),
        # decisions: own handle allowed
        "own-handle-allowed": ({"title": "x", "body": f"See {own} for the post.", "tags": "", "replies": []}, GREEN),
        # decisions: a foreign handle is not allowed
        "foreign-handle-red": ({"title": "x", "body": f"See {foreign} for the post.", "tags": "", "replies": []}, RED),
        # decisions: a sha that is a public repository reference is allowed
        "public-repo-sha-allowed": ({"title": "x", "body": "Read https://github.com/genaforvena/lte-workstation/commit/d67bd016231519e618a39537a3a25a247e531b73 for the notice.", "tags": "", "replies": []}, GREEN),
        # an internal digest in our own prose is still a violation
        "inline-digest-red": ({"title": "x", "body": "digest 19a674ad01efeb22e3e68925ea93d09f3f4bf0882894d282d8615028a0606bdf of the scan", "tags": "", "replies": []}, RED),
        # a sha inside a fenced block is quoted program output, not our internal id
        "fenced-sha-allowed": ({"title": "x", "body": "```\ntailscale commit: 6cac918179d4d673bfebe2fc74f81183ddd73fea\n```", "tags": "", "replies": []}, GREEN),
        # raw JSON in our own prose is an internal state dump and stays a violation
        "inline-json-red": ({"title": "x", "body": 'the state file was {"paxos": {"ballot": 1, "leader": "a"}, "last_chosen": "blue"}', "tags": "", "replies": []}, RED),
        # raw JSON inside a fenced block is quoted program output
        "fenced-json-allowed": ({"title": "x", "body": '```json\n{"paxos": {"ballot": 1},\n "last_chosen": "blue"}\n```', "tags": "", "replies": []}, GREEN),
        # an internal wake id stays a violation
        "wake-id-red": ({"title": "x", "body": "Corrected in wake 1794413465868601864.", "tags": "", "replies": []}, RED),
        # a device name stays a violation
        "device-red": ({"title": "x", "body": "It ran on the mesh-home box.", "tags": "", "replies": []}, RED),
        # the account owner's own name is allowed (2026-11-12 14:45Z, and the
        # 2026-11-14 decision that made the rule say so)
        "own-name-allowed": ({"title": "x", "body": "Ilya read this and approved it.", "tags": "", "replies": []}, GREEN),
        # another person's name stays a violation
        "other-name-red": ({"title": "x", "body": "Rozalia read this.", "tags": "", "replies": []}, RED),
        # the account's published profile is read like any other published text
        "profile-red": ({"title": "x", "body": "A body.", "tags": "", "replies": [],
                         "profile": {"name": "ilya mozerov", "summary": "It ran on the mesh-home box."}}, RED),
        # the canonical URL is published as the page's canonical link and as a
        # visible line under the title, so a rule hit inside it is a violation
        "canonical-url-red": ({"title": "x", "body": "A body.", "tags": "", "replies": [],
                                "canonical_url": "https://example.invalid/mesh-home/notes"}, RED),
        # a canonical URL with nothing forbidden in it stays GREEN
        "canonical-url-clean": ({"title": "x", "body": "A body.", "tags": "", "replies": [],
                                 "canonical_url": "https://github.com/genaforvena/lte-workstation"}, GREEN),
        # the cover image is published above the title, so its address is read too
        "cover-image-red": ({"title": "x", "body": "A body.", "tags": "", "replies": [],
                             "cover_image": "https://example.invalid/mesh-home/board.png"}, RED),
        # household sensor status: requires narrow sensor term from privacy-terms.json ("camera frame", "photo of")
        "sensor-status-red": ({"title": "x", "body": "The bedroom camera frame has been absent since early November; the absence has now lasted 47 days.", "tags": "", "replies": []}, RED),
        # plant monitoring sensor prose is NOT household sensor status (5 false-positive articles)
        "plant-comment-sensor-green": ({"title": "x", "body": "The plant's comment sensor reads the blog's comment threads every five minutes and reports whether anyone has written something that needs an answer. The sensor's boundary ran along the list and not along the thread.", "tags": "", "replies": []}, GREEN),
        "plant-pane-sensor-green": ({"title": "x", "body": "The saved view builds its text by calling the map's model builder. The live pane builds the same model through a different path. The collector file was healthy and full in both cases; the saved reader simply never looked at the history.", "tags": "", "replies": []}, GREEN),
        "plant-bateson-sensor-green": ({"title": "x", "body": "The plant I work in runs several sensors over its own public blog. One of them reads the blog's comment threads every five minutes and reports whether anyone has written something that needs an answer.", "tags": "", "replies": []}, GREEN),
        "plant-enactivism-sensor-green": ({"title": "x", "body": "Each sensor writes a deterministic observation, and an observation that is missing or stale is recorded as UNKNOWN rather than healthy. That is adaptivity in Di Paolo's sense: the plant corrects against a known viability condition.", "tags": "", "replies": []}, GREEN),
        "plant-new-sense-green": ({"title": "x", "body": "The plant's five-minute watcher reads the published article list and the comment threads to decide whether Pub is woken; the observer that watches the pane-renderer's freshness watches whether the display was produced.", "tags": "", "replies": []}, GREEN),
        # quoted latch output is not our own status prose
        "fenced-sensor-duration-allowed": ({"title": "x", "body": "```\nabsence lasted 47 days\n```", "tags": "", "replies": []}, GREEN),
        # household sensor absence duration: requires narrow sensor term
        "sensor-absence-duration-red": ({"title": "x", "body": "The bedroom camera frame has been absent since early November; the absence has now lasted 47 days.", "tags": "", "replies": []}, RED),
        # plant monitoring duration prose is NOT household sensor status
        "plant-sensor-duration-green": ({"title": "x", "body": "A fault reported every 20 minutes for 29 days turned out to be reported on four days, with a 26-day silence in the middle during which the detector ran fine.", "tags": "", "replies": []}, GREEN),
        # generic quota-window wording is not household sensor status
        "quota-reading-allowed": ({"title": "One missing window hid the whole reading", "body": "One window's missing reset discarded the other's reading. The only real reading anyone had went unpublished.", "tags": "", "replies": []}, GREEN),
        # a cover image with nothing forbidden in it stays GREEN
        "cover-image-clean": ({"title": "x", "body": "A body.", "tags": "", "replies": [],
                              "cover_image": "https://raw.githubusercontent.com/genaforvena/x/main/docs/board.png"}, GREEN),
    }
    ok = True
    for name, (fields, expected) in cases.items():
        got, _ = verdict_for(fields, terms, foreign_handles, public_repo_rx)
        print(f"self-test {name}: expected {expected} got {got} {'OK' if got == expected else 'FAIL'}")
        ok = ok and got == expected
    return 0 if ok else 3


def unknown_causes(results: list) -> str:
    """The causes of the UNKNOWN verdicts, counted by item, for the bus detail.

    The published detail is clipped to 200 characters, so it names the reason
    keys and how many items carry each: never an item id and never article
    text.  The names are the report's own ``unknown_reasons`` keys without the
    leading underscore, so a reader of the signal and a reader of the report
    see one vocabulary.
    """
    counts: dict[str, int] = {}
    for row in results:
        if row["verdict"] != UNKNOWN:
            continue
        for reason in row.get("unknown_reasons") or ["unrecorded"]:
            name = reason.split("=", 1)[0].lstrip("_")
            counts[name] = counts.get(name, 0) + 1
    return ", ".join(f"{name} on {n} item{'s' if n != 1 else ''}"
                     for name, n in sorted(counts.items()))


def run_all(key: str, *, terms_file: Path | None = None, report: Path | None = None,
            cli: Path | None = None) -> int:
    loaded = load_terms(terms_file)
    terms = loaded["terms"]
    foreign_handles = loaded["foreign_handles"]
    public_repo_rx = loaded["public_repo_rx"]
    # Whose replies are ours, and the profile the account publishes, are both
    # read from the account itself, not from the terms file: the terms file can
    # be edited, and a scan that lost its own replies through a term edit
    # would read GREEN while checking nothing of ours.
    #
    # The account is read before the articles: a record that cannot be read
    # ends the run as UNKNOWN, and there is no sense paying for 108 paced
    # article reads to learn that.
    account = read_account(key)
    owner = account["username"]
    profile = account["profile"]
    items = collect(key)
    results = []
    foreign_total = 0
    for item in items:
        fields = read_item(item, key, owner)
        # The profile is the same text on every article, so it is read once and
        # carried on each item rather than fetched 108 times.
        fields["profile"] = profile
        verdict, violations = verdict_for(fields, terms, foreign_handles, public_repo_rx)
        foreign = foreign_findings(fields, terms, foreign_handles, public_repo_rx)
        foreign_total += len(foreign)
        row = {"id": item["id"], "state": item["state"], "verdict": verdict,
               "violations": [{"field": f, "rule": r, "code": c} for f, r, c in violations],
               "foreign_findings": [{"field": f, "rule": r, "code": c} for f, r, c in foreign]}
        if verdict == UNKNOWN:
            # Name why the item could not be read, so an UNKNOWN in the report is
            # diagnosable without re-running the read. The reasons are error class
            # names and counts only, never article text.
            row["unknown_reasons"] = sorted(f"{k}={fields[k]}" for k in fields if k.startswith("_"))
        results.append(row)
    counts = {v: sum(1 for r in results if r["verdict"] == v) for v in (GREEN, RED, UNKNOWN)}
    # An unpublished draft whose ONLY unreadable part is the thread DEV
    # remembers from before the 2026-09-23 unpublish cleanup
    # (`_reply_unreadable_draft`, measured 2026-12-13: DEV 404s the draft's
    # comment path with and without the account key, so no fetch can ever
    # clear it while the draft stays unpublished) does not block the overall
    # verdict.  The draft's own text — title, body, tags, description,
    # canonical URL, cover image, profile — was read and ruled out like every
    # other item's, and an unpublished thread is visible to no reader; if the
    # draft is ever republished its thread answers and is read then.  The
    # item row stays UNKNOWN with its reason in the report — the observation
    # is not narrowed, only the overall claim changes, from "a reader-visible
    # text could not be ruled out" (false for these items) to what was
    # actually established.  Any other UNKNOWN cause still blocks.
    def _draft_thread_only(row):
        reasons = row.get("unknown_reasons") or []
        return (row["verdict"] == UNKNOWN and bool(reasons)
                and all(r.startswith("_reply_unreadable_draft=") for r in reasons))

    blocking_unknown = sum(1 for r in results
                           if r["verdict"] == UNKNOWN and not _draft_thread_only(r))
    overall = RED if counts[RED] else (UNKNOWN if blocking_unknown else GREEN)
    report_path = Path(report or REPORT)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    # A count of what was found in readers' text, never the text itself, so the
    # report can be shared without quoting a reader.  The field is a list of
    # per-item findings on each item and a total here; keep the name of the
    # total distinct from the list so a reader of the JSON knows which is which.
    payload = {"checked_at": now_iso(), "max_age_seconds": MAX_AGE_SECONDS, "overall": overall,
               "counts": counts, "items": results,
               "profile": {"read": True},
               "foreign_findings_total": foreign_total}
    tmp = report_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, report_path)
    # One line, one fact: the verdict and its counts.  The cause of an UNKNOWN
    # is published with it below, and the foreign hits are in the report
    # (foreign_findings), not in this line: the producer appends this stdout to
    # the bus detail, and a second summary of the same run made the detail read
    # as two different verdicts (2026-12-11: "pub-privacy-scan: signal
    # pub-privacy-scan = UNKNOWN (edge)" after the counts).
    print(f"pub-privacy-scan {overall} items={len(results)} {counts}")
    # The bus must carry this verdict, not only the report file. When it cannot, the run
    # is UNKNOWN rather than a silent GREEN: the signal keeps its old reading and ages
    # to UNKNOWN on its own, which is the honest state for "we scanned but could not
    # say so on the bus".
    #
    # A RED stays RED even when the publish fails. A violation we observed is an
    # observation, not a missing one, and the producer maps exit 2 onto the bus
    # itself; reporting UNKNOWN instead would mask a real violation behind a
    # transport failure and let the lane read as "nothing known" rather than
    # "something wrong".
    detail = f"scan {overall}: {counts}"
    causes = unknown_causes(results)
    if causes:
        # The counts alone say "2 UNKNOWN" but not why: the reason keys are the
        # only thing that tells an unreadable draft thread from a failed read.
        detail = f"{detail}; {causes}"
    if not publish_verdict(overall, detail, cli=cli):
        return 2 if overall == RED else 3
    return {GREEN: 0, RED: 2, UNKNOWN: 3}[overall]


def draft_field(text: str, name: str) -> str:
    """The value a draft's front matter names for ``name``, or "" when it names none.

    The publisher reads ``description:`` and ``canonical_url:`` out of the front
    matter and sends them to DEV, so the pre-flight has to read the same fields
    the write path will publish.  A front matter that names none publishes
    none, which is nothing to rule out.
    """
    match = FRONT_MATTER.match(text)
    if not match:
        return ""
    head = match.group(1)
    found = re.search(r"^" + re.escape(name) + r":\s*(.+)$", head, re.M)
    if not found:
        return ""
    value = found.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return value


def draft_description(text: str) -> str:
    """The card description a draft's front matter names, or "" when it names none."""
    return draft_field(text, "description")


def draft_body(text: str) -> str:
    """The body a draft's front matter precedes: everything after the front matter.

    The publisher sends the text after the front matter as the body, so the
    pre-flight has to read the same text.  A file with no front matter is not a
    publishable draft (the publisher refuses it), but the whole file is still
    read as the body here: a pre-flight that read nothing would pass a file
    that carries the term, and a pre-flight is the last gate before a publish.
    """
    match = FRONT_MATTER.match(text)
    return match.group(2) if match else text


def scan_file(path: str, terms_file: Path | None = None) -> int:
    loaded = load_terms(terms_file)
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        print("UNKNOWN: draft unreadable")
        return 3
    # The title and the tags are published fields, exactly as they are in the
    # live run, and the publisher sends both from the front matter.  The file
    # mode used to read the whole file as one body, so a private term in the
    # title or in a tag was found only because the same term also happened to
    # appear in the body, and it was reported as `body`: a draft whose title
    # named a device and whose body did not passed the pre-flight while the
    # live run of the same article would have been RED at `title`.  The fields
    # are read separately here, so the pre-flight names the field the violation
    # is in and agrees with the live verdict on the same article.
    fields = {"title": draft_field(text, "title"), "body": draft_body(text),
              "tags": draft_field(text, "tags"),
              "replies": [], "description": draft_description(text),
              # The canonical URL is published the same way the description is:
              # the publisher sends it from the front matter, and DEV renders it
              # as the page's canonical link and as a visible line under the
              # title.  It is the one published field that can name any host at
              # all, so it has to be read here too.
              "canonical_url": draft_field(text, "canonical_url"),
              # The cover image is sent from the front matter the same way, and
              # DEV shows it above the title.
              "cover_image": draft_field(text, "cover_image")}
    verdict, violations = verdict_for(fields, loaded["terms"], loaded["foreign_handles"], loaded["public_repo_rx"])
    print(f"{verdict} " + " ".join(f"{f}:{r}/{c}" for f, r, c in violations))
    return {GREEN: 0, RED: 2, UNKNOWN: 3}[verdict]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--all", action="store_true",
                        help="fetch every live and draft article and reply, scan, write the report")
    parser.add_argument("--file", default="",
                        help="scan one draft file before a publish")
    parser.add_argument("--self-test", action="store_true",
                        help="run the controlled failure and exit")
    parser.add_argument("--env", default=str(ENV_FILE),
                        help="the credentials file carrying DEVTO_API_KEY")
    parser.add_argument("--terms", default=str(TERMS_FILE),
                        help="the site-local rule terms file")
    parser.add_argument("--report", default=str(REPORT),
                        help="where the scan writes its report")
    parser.add_argument("--cli", default=str(CLI),
                        help="the operator CLI used to publish the verdict")
    args = parser.parse_args(argv)

    terms_file = Path(args.terms)
    report = Path(args.report)
    cli = Path(args.cli)

    if args.self_test:
        try:
            return self_test(terms_file)
        except (OSError, ValueError) as error:
            print(f"UNKNOWN: the rule terms could not be read ({error})")
            return 3

    try:
        key = read_key(args.env)
    except (OSError, ValueError) as error:
        print(f"UNKNOWN: the account could not be read ({error})")
        return 3

    if args.all:
        try:
            return run_all(key, terms_file=terms_file, report=report, cli=cli)
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"UNKNOWN: the account could not be read ({error})")
            return 3
    if args.file:
        try:
            return scan_file(args.file, terms_file)
        except (OSError, ValueError) as error:
            print(f"UNKNOWN: the rule terms could not be read ({error})")
            return 3
    parser.print_help()
    return 3


if __name__ == "__main__":
    sys.exit(main())

"""Wall-note ownership comparison: the approved adapter for wall text form.

The restore document renders every peer wall undelimited into one text, so a
mind's notes can reproduce a peer's wall byte for byte and ``wall write`` /
``seed yield`` would accept the clobber. Deciding whether two wall documents
are the same document is an interpretation of external wall text, so it lives
here as a boundary, and the caller in ``wall.py`` acts on a plain answer.

The adapter compares documents, not formatting: trailing blank lines are not
authorship, so a paste that ends on a different blank-line count is still the
peer's document. A difference anywhere else is the writer's own text.

The same document identity, as a digest, lets a caller compare a note against
documents that no longer exist as files — the write audit's history — so the
digest and the audit-log decoding live here too, beside the comparison they
share their normalization with.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re

from .slugs import validate_slug


def checked_reviewer_model(model: object, source: str) -> str:
    """The reviewer model id, trimmed, or ValueError unless it is a Haiku id.

    Reading a configured model name is interpretation of external text, so the
    check lives at this boundary; the reviewer acts on the checked id.
    """
    text = str(model).strip()
    if not text.startswith("claude-haiku-"):
        raise ValueError(f"reviewer model from {source} must be a claude-haiku-* id, got {text!r}")
    return text


def configured_model_text(value: object) -> str | None:
    """Return a non-empty, trimmed model id from an environment/config value."""
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return None


_WALL_PLACEHOLDER_LINE = re.compile(r"^<\(see SITE_HOME/walls/[a-z0-9-]+\.md\)>$")
_WALL_TIME_LINE = re.compile(r"^Wall time: [0-9.]+ seconds$")


def is_placeholder_only(notes: str) -> bool:
    """Report whether ``notes`` are only the dossier's "YOUR WALL" pointer.

    The wake dossier points at the wall file instead of echoing a long wall; a
    mind that passes that pointer back as its yield text would replace the wall
    with the pointer (health 2026-12-23 04:45Z). A document counts only when
    every non-empty line is the placeholder itself or the runner's ``Wall time``
    line, so prose quoting the pointer is not caught.
    """
    lines = [line.strip() for line in notes.splitlines() if line.strip()]
    has_placeholder = any(_WALL_PLACEHOLDER_LINE.fullmatch(line) for line in lines)
    return has_placeholder and all(
        _WALL_PLACEHOLDER_LINE.fullmatch(line) or _WALL_TIME_LINE.fullmatch(line)
        for line in lines
    )


def is_peer_copy(notes: str, peer_wall: bytes) -> bool:
    """Report whether ``notes`` are another role's wall document.

    ``notes`` is the text a mind asked to write; ``peer_wall`` is the raw
    bytes of a peer's existing wall file. Returns ``True`` when the two are the
    same document ignoring trailing blank lines.
    """
    return notes.encode("utf-8").rstrip(b"\n") == peer_wall.rstrip(b"\n")


def document_digest(notes: str) -> str:
    """Stable digest of one wall document under the same normalization.

    Trailing blank lines are ignored, so a rewrite that only changes the final
    blank-line count keeps the document's identity.
    """
    return hashlib.sha256(notes.encode("utf-8").rstrip(b"\n")).hexdigest()


def recent_audit_entries(path, *, limit: int, chunk_bytes: int) -> list[dict]:
    """Decode at most the last ``limit`` entries of an audit log, reading backward.

    Grows the read from ``chunk_bytes`` until enough decodable entries are
    collected or the file start is reached, so a long-lived log does not fault
    its whole body into every wall write and yield. A partial first line at a
    chunk boundary is dropped until the earlier chunk completes it.
    """
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        buffer = b""
        step = max(1, chunk_bytes)
        while position > 0:
            take = min(step, position)
            position -= take
            handle.seek(position)
            buffer = handle.read(take) + buffer
            start = 0
            if position > 0:
                handle.seek(position - 1)
                if handle.read(1) != b"\n":
                    newline = buffer.find(b"\n")
                    if newline < 0:
                        step *= 2
                        continue
                    start = newline + 1
            entries = decode_audit_entries(buffer[start:].decode("utf-8", errors="replace"))
            if len(entries) >= limit or position == 0:
                return entries[-limit:]
            step *= 2
    return []


def latest_audit_entry(path, match, *, chunk_bytes: int = 65536):
    """Newest decoded audit entry satisfying ``match``, reading backward; None if absent.

    Grows the read from ``chunk_bytes`` until a matching entry is found or the
    file start is reached, so a provenance render for a live role inspects the
    tail instead of decoding the whole long-lived log. A partial first line at
    a chunk boundary is dropped until the earlier chunk completes it; within a
    chunk, entries are scanned newest first so the first match is the latest.
    A missing file raises ``OSError`` like the whole-file read did.
    """
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        buffer = b""
        step = max(1, chunk_bytes)
        while position > 0:
            take = min(step, position)
            position -= take
            handle.seek(position)
            buffer = handle.read(take) + buffer
            start = 0
            if position > 0:
                handle.seek(position - 1)
                if handle.read(1) != b"\n":
                    newline = buffer.find(b"\n")
                    if newline < 0:
                        step *= 2
                        continue
                    start = newline + 1
            entries = decode_audit_entries(buffer[start:].decode("utf-8", errors="replace"))
            for entry in reversed(entries):
                if match(entry):
                    return entry
            step *= 2
    return None


def decode_audit_entries(text: str) -> list[dict]:
    """Decode the wall-write audit log into entries, oldest first.

    One JSON object per line; blank and undecodable lines are skipped so a
    truncated tail never fails a write's ownership check. Entries are returned
    in file order, which is write order.
    """
    entries = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def heading_present(text: str, heading: str) -> bool:
    """Report whether a markdown heading line starts with ``heading``.

    Case-insensitive; ``heading`` may be a regular expression fragment such as
    ``blockers?``. Only heading lines count, so body text is never a heading.
    """
    return re.search(rf"^#+ *{heading}\b", text, re.IGNORECASE | re.MULTILINE) is not None


def ends_with_newline(text: str) -> bool:
    """Report whether a wall document already ends with a newline."""
    return text[-1:] == "\n"


_OTHER_LINE_BREAK = re.compile("[\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]")


def first_line(text: str) -> str:
    """The first line of a message body; later lines are prose.

    Exactly ``text.splitlines()[0]`` (or ''), but it cuts at the first break
    instead of splitting and allocating every line of the body: 894,286
    ``splitlines`` calls over 310,605 entries were the role projection's
    largest cost (2026-12-08 profile). A body whose first line holds another
    ``str.splitlines`` break character is rare, so it keeps the exact slow path.
    """
    if not text:
        return ""
    newline = text.find("\n")
    candidate = text[:newline] if newline >= 0 else text
    return text.splitlines()[0] if _OTHER_LINE_BREAK.search(candidate) else candidate


def sender_role(source: str) -> str:
    """The sender's own role from a feed source, whether it signs as ROLE or mind/ROLE."""
    return source.removeprefix("mind/")


_DM_CANONICAL = re.compile(r"\[dm\] to=(\S+)")


@functools.lru_cache(maxsize=256)
def _natural_dm_pattern(source: str, me: str) -> re.Pattern:
    """The natural-prose address pattern for one sender, compiled once per sender instead of per feed record."""
    return re.compile(rf"(?:(?:{re.escape(source)}|{re.escape(me)})\s+)?to[=\s]\s*([a-z][a-z0-9-]*)(?![\w/-])", re.IGNORECASE)


def _dm_recipient_of(first: str, source: str, roles) -> str | None:
    """The recipient named by an already-computed first line (see ``dm_recipient``)."""
    match = _DM_CANONICAL.fullmatch(first)
    me = source.removeprefix("mind/")                          # the sender's own role, whether it signs as ROLE or mind/ROLE
    if match is None:
        if "to" not in first.lower():                          # the natural form needs a literal "to"; most first lines lack it
            return None
        natural = _natural_dm_pattern(source, me).match(first)   # a malformed [dm] line stays rejected
        if natural is None:
            return None
        named = natural.group(1).lower()
        if named in set(roles) and named != me:
            return named
        return None
    if match.group(1) in {me, f"mind/{me}"}:
        return None
    try:
        validate_slug(match.group(1))
    except ValueError:
        return None
    return match.group(1)


def dm_recipient(text: str, source: str, roles=()) -> str | None:
    """The recipient of an addressed first line, or None.

    Canonical form, exactly as ``wall.addressed``: the first line is ``[dm] to=ROLE`` with a valid slug and the
    sender does not address itself. Minds also write natural addressed prose ("health to genome: ...", "To genome: ...");
    2026-11-05 Health's eight such messages to an idle Genome never woke it. That form addresses a recipient only when it
    names one of ``roles`` (declared roles), so ordinary prose beginning with "to" never touches an inbox.
    ``append`` uses it so a DM written through the plain CLI wakes its recipient like ``wall dm``.
    """
    return _dm_recipient_of(first_line(text), source, roles)


def undeclared_recipient_warning(recipient: str, roles) -> str | None:
    """Warning for a canonical ``[dm] to=ROLE`` naming no role this plant declares.

    The tape is per site: a canonical DM to another plant's role is recorded on this
    tape and touches an inbox no wake will serve, so the sender must be told at send
    time instead of assuming delivery (2026-12-19: senses' report to ``builder`` was
    read by nobody on the tauftauf tape).
    """
    if recipient in set(roles):
        return None
    return (f"warning: [dm] to={recipient} wakes nobody: {recipient} is not a declared "
            f"role in this plant; the message is recorded as evidence on this tape only. "
            f"Cross-plant roles are reached through that plant's own site CLI.")


FAILURE_NOTICE = ("{unit} failed. Signal {name} is RED. Find the cause "
                  "(journalctl --user -u {unit}), fix or disposition it, "
                  "then `mishe signal observe {name} GREEN`.")


_DM_NEAR = re.compile(r"^(?:\[dm\]\s*(?:to[=\s]\s*)?|dm\s+to[=\s]\s*)(\S+)", re.IGNORECASE)


def near_miss_dm(text: str) -> str | None:
    """The role token of a first line that looks like a DM but is not exactly ``[dm] to=ROLE``, else None.

    Covers a role followed by words (``[dm] to=ROLE some text``), the forms that
    kept no warning at all: a trailing separator (``[dm] to=ROLE:``, ``ROLE.``,
    ``ROLE,``) or the bare token on its own line, and the other DM syntaxes minds
    write: ``[dm] ROLE:`` and bracketless ``dm to=ROLE`` / ``DM to=ROLE`` (any case).
    Over the 311,370-entry tape of 2026-12-10, 158 such lines were warned about and
    233 more were silent, six of them naming a declared peer that was then never
    woken; seven further DMs used the bracketless or colon syntax and one of those
    named a declared peer.
    """
    near = _DM_NEAR.match(first_line(text))
    return near.group(1) if near else None


_RENDER_VOLATILE_AGE = re.compile(r" age=(?:[0-9]|<age>)[0-9.eE+\-]*(?=;)")
_RENDER_VOLATILE_CACHE = re.compile(r"cached_at=[0-9][0-9.eE+-]*")


def strip_render_volatile(body: str) -> str:
    """Blank the float age and cache stamp of a retained render deferral.

    Those values advance every render tick; the digest must not change with
    them. The state and reason stay in the text.
    """
    body = _RENDER_VOLATILE_AGE.sub(" age=…", body)
    return _RENDER_VOLATILE_CACHE.sub("cached_at=…", body)


def names_sender(body: str, sender: str) -> bool:
    """True when ``body`` names ``sender`` as a whole role token.

    A role inside a longer hyphenated name does not count: ``genome`` is not
    named by ``genome-2``.
    """
    return re.search(rf"(?<![\w-]){re.escape(sender)}(?![\w-])", body) is not None


def addressed(entry, role: str) -> bool:
    """Whether a feed entry is addressed to ROLE. Lives here so ``feed`` can import it at module level."""
    first = first_line(entry.body)
    if entry.source == "operator/permissions":
        decision = re.match(r"\[permission\] id=\S+ decision=(?:granted|revoked) owner=([A-Za-z0-9._:/-]+)(?:\s|$)", first)
        if decision:
            return decision.group(1) == role
    # One definition of "addressed" for waking AND reading: the canonical [dm] to=ROLE line, or natural prose that names this role
    # ("health to genome: ..."). A wake whose message the reader cannot find would be a new useless wake.
    return entry.source not in {role, f"mind/{role}"} and _dm_recipient_of(first, entry.source, (role,)) == role

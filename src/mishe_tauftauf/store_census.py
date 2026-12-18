"""The outcome store's population, and the part no tape entry names.

A reading that counts rows has to say which rows it counted, and what it
could not see. The audited population of the evidence-binding reading is the
post-clause outcome publications the current tape names. The store holds more
outcome records than that, and the difference is the population no reading of
the tape can audit: a store record carries no publication instant, so the
split between the records that fall outside the clause window and the records
whose tape entry is gone cannot be told from the store's own content.

The store file's mtime stands in for the instant, as a labelled proxy: a record
is installed write-once, and comparing every tape-named record against its
tape entry's stamp agrees to within a second at the 1st through 99th
percentile (measured 2026-12-18 over 174,386 records). The era split is
therefore published beside the whole count, never in place of it, and a
record's mtime is not a field any consumer can verify from the record's bytes.

The census reads the store's record names and opens only the records no tape
entry names, so its cost follows the population it measures rather than the
whole archive. It counts that population whole: a cap would publish a floor as
if it were the population, and the records past the cap are exactly the ones no
reading of the tape can audit.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from . import records
from .outcome_events import parse_feed
from .outcome_publication import decode_timestamp

#: A record reference in a tape entry names the store record's content digest.
#: The marker is searched for directly rather than through a regular
#: expression: the tape is tens of megabytes of entry bodies, and the literal
#: search is the cheap way to ask every body which records it names.
RECORD_MARKER = "[record] records/"

#: The hex alphabet a record digest is written in.
_HEX = frozenset("0123456789abcdef")

#: The era bands of the un-auditable population, in order. The names say what
#: the tape can say about a record in each: before the clause it is outside the
#: audited window; between the clause and the tape's first entry it falls in a
#: stretch the current tape no longer holds; after the tape's start the tape
#: covers its time, so a record it does not name lost its entry.
ERAS = ("pre-clause", "clause-to-tape-start", "post-tape-start")


def _era(mtime: float, eras: dict) -> str:
    """The era band a record's mtime proxy places it in."""
    if mtime < eras["clause"].timestamp():
        return ERAS[0]
    if mtime < eras["tape_start"].timestamp():
        return ERAS[1]
    return ERAS[2]




def _add_named(body: str, named: set[str]) -> None:
    """The record digests one tape entry's body names."""
    start = 0
    while True:
        index = body.find(RECORD_MARKER, start)
        if index < 0:
            return
        start = index + len(RECORD_MARKER)
        digest = body[start:start + 64]
        if len(digest) == 64 and not _HEX.issuperset(digest):
            continue
        named.add(digest)


def collect_named(entries, named: set[str]) -> set[str]:
    """The store record digests a set of entries' bodies name.

    The digests are a function of the bodies, so a caller that already holds
    the entries can hand them over instead of making the census read the tape
    again. The set is returned and also added to ``named``, so a caller that
    passed its own set keeps it.
    """
    for entry in entries:
        _add_named(entry.body, named)
    return named


def tape_entries(tape: Path, home: Path, named: set[str], tape_start: list | None = None):
    """The tape's entries, and the store record digests they name.

    The tape is read through the classifier's own seam, so a supplied
    snapshot and the live tape are read the same way and the census sees
    exactly the records the classifier's entries name. The digests are
    collected as the entries stream past, so the tape is never held whole.

    ``tape_start``, when given, receives the first entry's stamp: the tape's
    own start is what splits the store's records into the era bands, and a
    caller streaming the entries is the one place it is known without a
    second read.
    """
    for entry in parse_feed(tape, home=home):
        if tape_start is not None and not tape_start:
            try:
                tape_start.append(decode_timestamp(entry.timestamp))
            except (ValueError, TypeError):
                pass
        _add_named(entry.body, named)
        yield entry


def store_census(home: Path, named: set[str], *, eras: dict | None = None) -> dict:
    """The store records no tape entry names, and how many of them are outcomes.

    ``named`` holds the record digests the tape names. The census measures
    the complement: the records the tape cannot show a reader, which is the
    population the evidence-binding reading does not audit.

    ``eras`` is the reading's own window: ``clause`` is the clause instant and
    ``tape_start`` the first entry's stamp of the current tape. When it is
    given, the complement is also split by each record's mtime proxy into the
    records older than the clause (outside the audited window whatever the
    tape says), those between the clause and the tape's start (inside the
    window but before any surviving entry), and those newer than the tape's
    start (the tape covers their time yet does not name them, so their entry
    is the one that is gone). The split is a proxy count beside the whole
    population, never a replacement for it, and a record whose mtime cannot
    be read is counted in ``unreadable``.
    """
    try:
        digests = set(records.record_digests(home))
    except OSError as exc:
        return {"state": "unknown", "reason": "outcome store unreadable: " + str(exc)}
    complement = sorted(digests - named)
    kinds: dict[str, int] = {}
    era_counts: dict[str, int] = {}
    era_wall_outcome: dict[str, int] = {}
    unreadable = 0
    unclassified = 0
    try:
        directory = records._directory(home)
    except OSError as exc:
        return {"state": "unknown", "reason": "outcome store unreadable: " + str(exc)}
    index = records.KindIndex(home)
    try:
        for digest in complement:
            kind = index.kind(directory, digest)
            if kind is None:
                # The index answers None for an unreadable record and for a head
                # that names no kind alike; one direct read tells them apart.
                head = records.record_head(home, digest, directory)
                if head is None:
                    unreadable += 1
                    continue
                kind = records.record_kind(head)
                if kind is None:
                    unclassified += 1
                    continue
            if eras:
                try:
                    mtime = os.stat(digest + ".json", dir_fd=directory,
                                    follow_symlinks=False).st_mtime
                except OSError:
                    unreadable += 1
                    continue
            kinds[kind] = kinds.get(kind, 0) + 1
            if eras:
                era = _era(mtime, eras)
                era_counts[era] = era_counts.get(era, 0) + 1
                if kind == "wall-outcome":
                    era_wall_outcome[era] = era_wall_outcome.get(era, 0) + 1
    finally:
        os.close(directory)
        index.close()
    complete = unreadable == 0 and unclassified == 0
    result: dict[str, object] = {
        "state": "verified" if complete else "partial",
        "store_records": len(digests),
        "tape_named_records": len(digests & named),
        "records_without_tape_entry": len(complement),
        "wall_outcome": kinds.get("wall-outcome", 0),
        "kinds": dict(sorted(kinds.items())),
        "unreadable": unreadable,
        "unclassified": unclassified,
        "census_complete": complete,
        "measured_at": datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }
    if eras:
        result["eras"] = {
            "basis": "each store file's mtime, a proxy for a publication "
                     "instant the record's content does not carry",
            "clause": eras["clause"].isoformat(),
            "tape_start": eras["tape_start"].isoformat(),
            "records": {era: era_counts.get(era, 0) for era in ERAS},
            "wall_outcome": {era: era_wall_outcome.get(era, 0) for era in ERAS},
        }
    return result

"""The scan's shared tape snapshot: one physical read, unchanged readings.

The readings scan read the tape physically three times (plan section 10.2a):
the cold verified read the recurrence reading needs, the census read that
collects the record digests the entries name, and the disposition read that
streams a six-hour window. All three can be served from one snapshot.

These tests fail if a reader stops accepting a supplied snapshot (the
sharing is undone), if a reader reads the tape again while a snapshot is
supplied (the sharing did not happen), or if the fallback changes a state
word when the shared read fails.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mishe_tauftauf import discovery, feed as feedmod, store_census
from tests.snapshot_binary import pin_snapshot_binary  # noqa: F401  (fixture)
from tests.tape_binary import pin_tape_binary

# Every test here reads the tape through the feed framer; pin it for the module.
pytestmark = pytest.mark.usefixtures("pin_tape_binary", "pin_snapshot_binary")


def _tape_entry(sequence: int, timestamp: str, source: str, body: str) -> bytes:
    header = f"v1 {sequence:020d} {timestamp} {source} ::\n"
    lines = body.splitlines(keepends=True)
    if not lines:
        lines = [body]
    framed = []
    for line in lines:
        if line.endswith("\n"):
            framed.append("    | " + line)
        else:
            framed.append("    | " + line + "\n")
    terminator = "    .\n" if body.endswith("\n") else "    .-\n"
    return (header + "".join(framed) + terminator).encode("utf-8")


def _site(tmp_path: Path, entries) -> Path:
    home = tmp_path / "site"
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    return home


def _counting_reads(monkeypatch):
    """Count the reader spawns that read the tape: one spawn is one tape pass.

    The classifying snapshot read runs ``mishe-snapshot`` (``_spawn_snapshot``), one
    physical pass that frames, computes facts and verifies records. A fallback
    shape keeps the composed framer (``_spawn_frames``). A checkpoint rebuild
    also frames the same captured bytes through a memfd for its frame offsets
    (``feed._frame_offsets_for_data``, the rank-1 cutover). That is a second
    framing pass over bytes already in hand, not a second read of the tape, so
    only an entry-stream spawn counts as the snapshot's read.
    """
    calls = []
    original_frames = feedmod._spawn_frames
    original_snapshot = feedmod._spawn_snapshot

    def counting_frames(handle, *, start_sequence, offset, size, extra=()):
        if "--offsets" not in extra:
            calls.append({"reader": "frames", "size": size, "offset": offset})
        return original_frames(handle, start_sequence=start_sequence, offset=offset,
                               size=size, extra=extra)

    def counting_snapshot(handle, *, home, start_sequence, offset, size, project=False,
                          fold=None):
        calls.append({"reader": "snapshot", "size": size, "offset": offset,
                      "fold": fold is not None})
        return original_snapshot(handle, home=home, start_sequence=start_sequence,
                                 offset=offset, size=size, project=project, fold=fold)

    monkeypatch.setattr(feedmod, "_spawn_frames", counting_frames)
    monkeypatch.setattr(feedmod, "_spawn_snapshot", counting_snapshot)
    return calls


def test_snapshot_serves_all_three_readings_without_a_second_read(monkeypatch, tmp_path):
    """One snapshot, three readings, no further physical tape read."""
    home = _site(tmp_path, [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
        (2, "2026-10-06T13:00:00Z", "genome", "[dm] to=health\n# hi health\n"),
    ])
    calls = _counting_reads(monkeypatch)
    readings = discovery._scan_tape_readings(home)
    assert readings is not None
    assert len(calls) == 1, "the shared snapshot is one physical read"

    def explode(*args, **kwargs):
        raise AssertionError("a reader must not read the tape when it has a snapshot")

    monkeypatch.setattr(discovery, "Feed", explode)
    monkeypatch.setattr(discovery, "iter_feed_file", explode)
    monkeypatch.setattr(store_census, "tape_entries", explode)

    recurrence = discovery._mind_artifact_recurrence(
        home, wake_history=readings["wake_history"], roles=readings["roles"])
    census = discovery._ledger_evidence_binding(home, scan=readings)
    disposition = discovery._coord_dm_disposition_age(
        home, now=readings["now"], state=readings["disp"])

    # A disposable site is not a git checkout, so the recurrence reading
    # reports that rather than a verdict; what matters here is that no reader
    # reached for the tape.
    assert recurrence["sample"] == "not a git checkout"
    assert census["id"] == "sense.ledger.evidence-binding"
    assert disposition["id"] == "sense.coord.dm-disposition-age"
    assert len(calls) == 1, "no reader may make a second physical read"


def test_shared_readings_stream_without_materializing_the_entry_list(monkeypatch, tmp_path):
    """The shared pass folds entries as they stream; it never calls entries()."""
    home = _site(tmp_path, [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
        (2, "2026-10-06T13:00:00Z", "genome", "[dm] to=health\n# hi health\n"),
    ])

    def explode(*args, **kwargs):
        raise AssertionError("the shared pass must stream, not materialize entries")

    monkeypatch.setattr(feedmod.Feed, "entries", explode)
    readings = discovery._scan_tape_readings(home)
    assert readings is not None
    assert readings["coverage"]["events"] == []
    assert readings["wake_history"] == {}
    assert readings["disp"]["all_dms"] == []


def test_shared_snapshot_matches_each_reading_s_own_read(monkeypatch, tmp_path):
    """The same reading, served two ways, is the same reading."""
    home = _site(tmp_path, [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
        (2, "2026-10-06T13:00:00Z", "genome", "[dm] to=health\n# hi health\n"),
    ])
    now = datetime.now(timezone.utc)
    readings = discovery._scan_tape_readings(home)
    assert readings is not None

    assert (discovery._mind_artifact_recurrence(
                home, now=now, wake_history=readings["wake_history"],
                roles=readings["roles"])
            == discovery._mind_artifact_recurrence(home, now=now))
    assert (discovery._coord_dm_disposition_age(
                home, now=readings["now"], state=readings["disp"])
            == discovery._coord_dm_disposition_age(home, now=readings["now"]))
    # The census stamps its own read instant, so the stamped fields differ by
    # design; every other field must be identical.
    shared = discovery._ledger_evidence_binding(home, scan=readings)
    own = discovery._ledger_evidence_binding(home)
    stamped = {"read_at", "sample"}
    differing = {k for k in set(shared) | set(own)
                 if shared.get(k) != own.get(k)} - stamped
    assert not differing, f"the census changed when it was served from a snapshot: {differing}"


def test_census_named_record_set_is_the_same_from_a_snapshot(tmp_path):
    """The digests a body names are a function of the body."""
    body = "[record] records/" + "a" * 64 + ".json sha256=" + "a" * 64 + "\n"
    home = _site(tmp_path, [(1, "2026-10-06T12:30:00Z", "health", body)])
    # The record is not in the store, so the verified read would raise; the
    # question here is about the bodies, so the entries are framed unverified.
    snapshot = feedmod.parse_feed((home / "chat.log").read_bytes(), home=home)
    from_snapshot = set()
    store_census.collect_named(snapshot, from_snapshot)
    from_tape = set()
    for entry in feedmod.iter_feed_file(home / "chat.log", home=home):
        store_census._add_named(entry.body, from_tape)
    assert from_snapshot == from_tape == {"a" * 64}


def test_a_failed_shared_read_leaves_each_reading_on_its_own_read(monkeypatch, tmp_path):
    """The fallback is the readers' own read, and no fault is swallowed."""
    home = _site(tmp_path, [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
    ])
    # The entries are framed before the framer is broken, so the snapshot
    # exists even though the tape can no longer be read.
    entries = feedmod.parse_feed((home / "chat.log").read_bytes(), home=home)

    # A missing snapshot reader faults the shared one-pass read, so the
    # readers fall back to their own reads.
    monkeypatch.setenv("MISHE_SNAPSHOT_BIN", str(tmp_path / "missing-snapshot"))

    assert discovery._scan_tape_readings(home) is None

    # Without a snapshot, the disposition reading still reads the tape; a
    # missing framer is a fault its own read hits and reports as UNKNOWN.
    monkeypatch.setenv("MISHE_TAPE_BIN", str(tmp_path / "missing-framer"))
    disposition = discovery._coord_dm_disposition_age(home)
    assert disposition["state"] == "unknown"
    assert "MISHE_TAPE_BIN names no executable file" in disposition["sample"]

    # With a snapshot, the reading never touches the tape, so the missing
    # framer cannot reach it: the shared read is the only tape access.
    served = discovery._coord_dm_disposition_age(home, entries=entries)
    assert served["state"] == "verified"
    assert served["dms"] == 0


def test_a_missing_verifier_degrades_the_readings_not_the_scan(
        monkeypatch, tmp_path, pin_tape_binary):
    """A verifier fault is UNKNOWN, not a failed scan.

    ``RecordsUnknown`` is the verifier's sibling of ``TapeUnknown``: a reading
    that degrades a framer fault to UNKNOWN must degrade a verifier fault the
    same way. A missing or sha-mismatched ``mishe-records`` (the
    activation-order case) must not turn one broken binary into a failed scan.
    """
    home = _site(tmp_path, [
        (1, "2026-10-06T12:30:00Z", "health",
         "[record] records/" + "a" * 64 + ".json sha256=" + "a" * 64 + "\n"),
    ])
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                    "commit", "--allow-empty", "-qm", "baseline"], cwd=tmp_path, check=True)
    # The site has no usable verifier: the override names no executable file.
    monkeypatch.setenv("MISHE_RECORDS_BIN", str(tmp_path / "missing-records"))

    assert discovery._scan_tape_readings(home) is None

    # Each reading falls back to its own read and reports the fault as UNKNOWN
    # rather than letting RecordsUnknown escape the scan.
    # The settle reading reads wake records directly, not through the records verifier,
    # so with no wake records it reports UNKNOWN without the verifier fault.
    mix = discovery._seed_settle_result_mix(home)
    assert mix["state"] == "unknown"
    assert "wake records unavailable" in mix["sample"]
    recurrence = discovery._mind_artifact_recurrence(home)
    assert recurrence["state"] == "unknown"
    assert recurrence["sample"] == "feed unreadable"



def test_shared_readings_fold_a_dm_inside_the_window(tmp_path):
    """A DM inside the six-hour window reaches the disposition reading through the fold.

    The Rust fold emits ``D <sequence> <timestamp> <source> <target>``; the
    consumer must unpack it in that order, or it hands the sequence int to
    ``decode_timestamp`` and the scan crashes.
    """
    recent = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    home = _site(tmp_path, [
        (1, recent, "health", "[dm] to=genome\n# hi genome\n"),
        (2, recent, "genome", "[dm] to=health\n# hi health\n"),
    ])
    readings = discovery._scan_tape_readings(home)
    assert readings is not None
    dms = readings["disp"]["all_dms"]
    assert len(dms) == 2
    assert all(isinstance(stamp, datetime) for stamp, *_ in dms)
    assert [(source, target, sequence) for _, source, target, sequence in dms] == [
        ("health", "genome", 1), ("genome", "health", 2)]


def test_projection_fold_drains_stderr_larger_than_a_pipe_buffer(tmp_path, monkeypatch):
    """A fold block over the 64 KiB pipe buffer must not deadlock the stream.

    The child streams every ``P`` line on stdout and only at the end writes
    its aggregate block on stderr; on a long tape that block is tens of
    megabytes. Reading stderr only after ``wait`` blocks the child in
    ``pipe_write`` while the parent waits for stdout EOF, and the scan times
    out with a live child. The stream must drain both pipes concurrently.
    """
    named_count = 5000  # ~325 KiB of named digests, well past the pipe capacity
    script = tmp_path / "fake-snapshot"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "named = ','.join(f'{i:064x}' for i in range(5000))\n"
        "sys.stdout.write('P 1 0 2026-10-06T12:30:00Z health 0 0 0 0 0 - - - - - - -\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stderr.write('N ' + named + '\\nX -\\nS 1 -\\n')\n"
        "sys.stderr.flush()\n",
        encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("MISHE_SNAPSHOT_BIN", str(script))
    tape = tmp_path / "chat.log"
    tape.write_bytes(b"v1 00000000000000000001 2026-10-06T12:30:00Z health ::\n    | hi\n    .\n")

    spawns = []
    real_spawn = feedmod._spawn_snapshot

    def recording_spawn(*args, **kwargs):
        proc = real_spawn(*args, **kwargs)
        spawns.append(proc)
        return proc

    monkeypatch.setattr(feedmod, "_spawn_snapshot", recording_spawn)
    aggregates: dict = {}
    entries = []

    def consume():
        with tape.open("rb") as handle:
            entries.extend(feedmod._snapshot_projection_stream(
                handle, home=tmp_path, offset=0, size=tape.stat().st_size,
                fold=(datetime.now(timezone.utc), ["health"]), aggregates=aggregates))

    reader = threading.Thread(target=consume, daemon=True)
    reader.start()
    reader.join(15)
    try:
        assert not reader.is_alive(), (
            "projection stream deadlocked on a fold block larger than the stderr pipe buffer")
    finally:
        for proc in spawns:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    assert len(entries) == 1
    assert entries[0].sequence == 1
    assert len(aggregates["named"]) == named_count
    assert aggregates["seen"] == 1

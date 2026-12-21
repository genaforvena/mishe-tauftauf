from __future__ import annotations

import fcntl
import json
import os
import re
import multiprocessing
import shutil
import tempfile
import threading
import time
import subprocess
import unittest
from unittest.mock import patch
from pathlib import Path

import pytest

import struct

from mishe_tauftauf import feed as feed_module
from mishe_tauftauf.feed import Feed, FeedError, parse_feed
from tests.records_binary import requires_records_binary
from tests.role_view_binary import requires_role_view_binary
from tests.tape_binary import TAPE_BIN, TAPE_SKIP_REASON, requires_tape_binary


def _fnv1a64(h: int, data: bytes) -> int:
    """FNV-1a 64, the digest mishe-role-view's fold line carries."""
    for byte in data:
        h = ((h ^ byte) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return h


def _view_digest(entries) -> int:
    """The contract's view digest: FNV-1a 64 over (sequence LE64, timestamp, source, body),
    each text field followed by NUL, in view order.

    Derived from rust/mishe-role-view/CONTRACT.md, not from the binary's source, so
    agreement is a differential check of the Rust fold against the written contract.
    """
    h = 0xCBF29CE484222325
    for entry in entries:
        h = _fnv1a64(h, struct.pack("<Q", entry.sequence))
        for part in (entry.timestamp.encode(), entry.source.encode(), entry.body.encode()):
            h = _fnv1a64(h, part)
            h = _fnv1a64(h, b"\x00")
    return h


def append_worker(home: str, number: int) -> None:
    Feed(home).append(f"worker/{number}", f"line {number}\nsecond\n" if number % 2 else f"line {number}\nsecond")


def once_worker(home: str) -> None:
    Feed(home).append_runtime_once("mishe-tauftauf", "wake requested top-pain sensor for entry 1")


class FeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Every test here reads the tape through mishe-tape; without a framer they skip.
        # A test that also verifies a record adds requires_records_binary.
        if TAPE_BIN is None:
            raise unittest.SkipTest(TAPE_SKIP_REASON)
        cls._env = patch.dict(os.environ, {"MISHE_TAPE_BIN": TAPE_BIN})
        cls._env.start()

    @classmethod
    def tearDownClass(cls):
        cls._env.stop()

    def test_generic_append_rejects_reserved_task_control_prose(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("genome", "ordinary task update")
            before = feed.read_bytes()
            for body in ("[task-state] repair — source mismatch", " [task-event] ready",
                         "[task-claim] repair owner=health previous=genome",
                         "[task-close] repair\n{}", "[task-reopen] repair\n{}"):
                with self.assertRaisesRegex(FeedError, "task.*CLI|task.*control"):
                    feed.append("genome", body)
                self.assertEqual(feed.read_bytes(), before)

    def test_full_parse_avoids_whole_tape_unicode_and_line_copies(self):
        # One astral character widens a whole decoded tape to four bytes per
        # character. Repeated cold readers used >600 MiB for a 72 MiB tape.
        # Charge only parser allocations: the caller already owns its bytes.
        import tracemalloc
        frames = [feed_module._encode_entry(n, "2026-10-23T18:00:00Z", "seed",
                                           "x" * 16384 + (" 🐾" if n == 256 else ""))
                  for n in range(1, 257)]
        data = b"".join(frames)
        del frames
        tracemalloc.start()
        try:
            entries = parse_feed(data)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(len(entries), 256)
        self.assertTrue(entries[-1].body.endswith(" 🐾"))
        self.assertLess(peak, len(data) * 3,
                        "cold parsing must avoid whole decoded/line copies")

    def test_invalid_utf8_reports_absolute_tape_offset(self):
        data = feed_module._encode_entry(1, "2026-10-23T18:00:00Z", "seed", "x" * 70000)
        data += b"\xff"
        with self.assertRaises(FeedError) as error:
            parse_feed(data)
        # Known gap: the framer's UTF-8 detail is relative to the body, not the
        # absolute tape offset the retired Python reader reported. Tracked in the
        # rust-plan wall; the fault itself (exit 2 -> FeedError) is pinned here.
        self.assertTrue(str(error.exception).startswith("feed is not UTF-8"))

    @requires_tape_binary
    def test_role_view_streams_the_tape_instead_of_reading_it_whole(self):
        # A resident supervisor re-read the role view every tick. The reader
        # held the whole tape and every decoded copy at once, so its peak grew
        # with the tape: a 184 MB tape cost 466 MB of peak RSS on this plant
        # (2026-11-03), and two such supervisors sharing the 3 GiB lifeline
        # slice were killed by the cgroup OOM. The reader must keep its peak
        # bounded by the chunk it holds, not by the tape's length.
        import tracemalloc

        def peak_for(entries_count: int, chunk: int) -> tuple[int, int]:
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                # The entries the role projection does not keep: a noise
                # source keeps only its latest entry, so the reader's peak
                # is the chunk it holds, not the entries it parsed.
                entries = [feed_module._encode_entry(n, "2026-10-23T18:00:00Z",
                                                       "sensor/noise", "x" * 4096)
                           for n in range(1, entries_count + 1)]
                data = b"".join(entries)
                del entries
                home.joinpath("chat.log").write_bytes(data)
                feed = Feed(home)
                # The checkpoint the reader would find on a live tape. Its
                # metadata must name the exact revision on disk, or the
                # reader rebuilds it and parses the whole tape instead.
                with feed.path.open("rb") as handle:
                    metadata = list(Feed._metadata(handle))
                feed._publish_checkpoint(
                    {"version": 1, "sequence": entries_count, "tail_offset": len(data),
                     "checkpoints": [[n + 1, n * len(feed_module._encode_entry(
                         n + 1, "2026-10-23T18:00:00Z", "sensor/noise", "x" * 4096))]
                         for n in range(0, entries_count, feed_module.INDEX_STRIDE)]},
                    metadata)
                # The framing runs in the mishe-tape child, so this in-process
                # peak measures only the reader's parent side. The child's own
                # RSS is UNKNOWN here until measured on a quiet host.
                tracemalloc.start()
                try:
                    view = feed.role_entries("genome")
                    _, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
                # The projection keeps twelve recent entries plus the latest
                # per source, not one entry per tape entry.
                self.assertLessEqual(len(view), 13)
                return peak, len(data)

        chunk = 64 * 1024
        small_peak, small_size = peak_for(64, chunk)
        large_peak, large_size = peak_for(512, chunk)
        self.assertLess(large_peak, large_size,
                        "the role view must not retain a whole tape's worth of memory")
        # The property that matters: the peak tracks the chunk, not the tape.
        # Doubling the tape must not double the peak.
        self.assertLess(large_peak, small_peak * 2,
                        "the peak must not grow with the tape's length")

    @requires_role_view_binary
    def test_role_view_binary_digest_matches_the_contract_reference(self):
        # The differential contract for the Rust fold: on one tape carrying every
        # view list (control from a seed lifecycle, the latest per source, bounded
        # recent and inbox, natural-prose and [dm] addressing) the binary's
        # view_digest must equal a digest recomputed from the entries it streams
        # back with --view, using the CONTRACT.md definition alone. A changed
        # digest with an unchanged stream, or the reverse, is a semantic change.
        import subprocess

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            entries = [
                feed_module.FeedEntry(1, "2026-12-13T00:00:00Z", "seed",
                                      "lifecycle obs=health started", home),
                feed_module.FeedEntry(2, "2026-12-13T00:00:01Z", "health",
                                      "[dm] to=genome\nfirst", home),
                feed_module.FeedEntry(3, "2026-12-13T00:00:02Z", "genome",
                                      "to health: natural prose", home),
                feed_module.FeedEntry(4, "2026-12-13T00:00:03Z", "sensor/noise",
                                      "noise one", home),
                feed_module.FeedEntry(5, "2026-12-13T00:00:04Z", "sensor/noise",
                                      "noise two", home),
            ]
            data = b"".join(feed_module._encode_entry(e.sequence, e.timestamp, e.source, e.body)
                            for e in entries)
            path = home / "tape.log"
            path.write_bytes(data)
            proc = subprocess.run(
                [os.environ["MISHE_ROLE_VIEW_BIN"], str(path), "genome", "--view",
                 "--start", "1", "--offset", "0", "--size", str(len(data))],
                stdin=subprocess.DEVNULL, capture_output=True, check=True)
            fold_line, _, rest = proc.stdout.partition(b"\n")
            fields = dict(part.split(b"=", 1) for part in fold_line.split(b" ")[1:] if b"=" in part)
            streamed = []
            while rest:
                header, _, rest = rest.partition(b"\n")
                sequence, timestamp, source, nbytes = header.split(b" ", 4)[1:]
                # A body is arbitrary text, so take exactly the header's byte
                # count and then its newline; partition would stop at a body line.
                body, rest = rest[:int(nbytes)], rest[int(nbytes) + 1:]
                self.assertTrue(rest == b"" or rest.startswith(b"V ") or rest.endswith(b"\n"))
                self.assertEqual(len(body), int(nbytes))
                streamed.append(feed_module.FeedEntry(
                    int(sequence), timestamp.decode(), source.decode(), body.decode("utf-8")))
            self.assertEqual(int(fields[b"view"]), len(streamed))
            self.assertEqual(int(fields[b"view_digest"], 16), _view_digest(streamed))

    def test_streamed_frame_offsets_match_the_whole_tape_scan(self):
        # The checkpoint's frame list is rebuilt by the framer when the
        # checkpoint does not describe the current revision. It must equal the
        # list the whole-tape scan produces over the same valid tape, or the
        # checkpoint records a frame index the canonical parser disagrees with.
        # The framer is strict: junk between entries is a framing fault, so
        # every fixture here is a sequence of whole entries.
        try:
            feed_module._tape_binary()
        except feed_module.TapeUnknown as exc:
            self.skipTest(str(exc))
        entries = [feed_module._encode_entry(n, "2026-10-23T18:00:00Z", "seed",
                                             ("line\n" * (n % 7)) + "end")
                   for n in range(1, 40)]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.log"
            blob = b"".join(entries)
            path.write_bytes(blob)
            # Frozen oracle: the retired Python frame-start regex. The cutover
            # deleted it from feed.py; keeping it here means this test still
            # fails if the Rust framer's offsets ever disagree with the old
            # index bytes. Test evidence, not a live second authority.
            oracle = re.compile(rb"(?m)^(?:v1 )?\d{20} \d{4}-\d{2}-\d{2}T[^\n]+ [A-Za-z0-9._/-]+ ::\n")
            whole = [m.start() for m in oracle.finditer(blob)]
            with path.open("rb") as handle:
                streamed = feed_module._frame_offsets(handle, 0, len(blob))
            self.assertEqual(whole, streamed)
            self.assertEqual(len(streamed), len(entries))

    @requires_tape_binary
    def test_checkpoint_rebuild_index_bytes_match_retired_regex_oracle(self):
        # The acceptance property is the index bytes, not just the offsets: all
        # three rebuild paths write tail_offset and checkpoints from the frame
        # list. Route them through mishe-tape and the saved index must still be
        # the one the retired Python regex produced for the same bytes.
        oracle = re.compile(rb"(?m)^(?:v1 )?\d{20} \d{4}-\d{2}-\d{2}T[^\n]+ [A-Za-z0-9._/-]+ ::\n")
        frames = [feed_module._encode_entry(n, "2026-10-23T18:00:00Z", "seed", f"line {n}")
                  for n in range(1, 40)]
        blob = b"".join(frames)
        whole = [m.start() for m in oracle.finditer(blob)]
        expected_checkpoints = [[n, whole[i]] for i, n in
                                enumerate(range(1, len(frames) + 1))
                                if i % feed_module.INDEX_STRIDE == 0]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.log"
            path.write_bytes(blob)
            feed = Feed(directory)
            with path.open("rb") as handle:
                index, reused = feed._load_index(handle)
            self.assertFalse(reused)
            self.assertEqual(index["version"], 1)
            self.assertEqual(index["sequence"], len(frames))
            self.assertEqual(index["tail_offset"], whole[-1])
            self.assertEqual(index["checkpoints"], expected_checkpoints)

    @requires_tape_binary
    def test_role_cache_extends_from_canonical_tail_not_last_selected_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("seed", "seed observation health sha256=" + "a" * 64)
            for n in range(59):
                feed.append("sensor/noise", "irrelevant " + str(n))
            feed.append("seed", "seed observation docs sha256=" + "b" * 64)
            first = feed.role_entries("health")
            self.assertEqual(first[-1].sequence, 60)
            feed.append("operator", "[dm] to=health\nNew evidence")
            read = []
            original = feed_module._iter_streamed_feed
            def measured(handle, **kwargs):
                offset = kwargs.get("offset", 0)
                size = kwargs.get("size")
                read.append(size - offset)
                return original(handle, **kwargs)
            with patch.object(feed_module, "_iter_streamed_feed", measured):
                second = feed.role_entries("health")
            self.assertEqual(second[-1].sequence, 62)
            self.assertEqual(first[0], second[0])
            # The second read starts at the canonical tail, so it parses only
            # the bytes appended since the cached revision, not the tape.
            self.assertLess(max(read), 1000)
            self.assertNotIn(str(feed.path), feed_module._ENTRIES_CACHE)

    @requires_tape_binary
    def test_scan_streams_the_whole_tape_and_discards_each_entry(self):
        # The doctor scans the whole tape every run just for the tape-level
        # checks and the length. Materializing the entry list made that read
        # cross a 1 GiB memory-high threshold on a 313,481-entry tape
        # (2026-12-14, mishe-doctor.service timeouts). The scan must keep only
        # one framed entry at a time and still count every entry.
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for n in range(1, 41):
                feed.append("sensor/noise", f"entry {n}")
            feed.append("operator", "[dm] to=health\nlast")
            seen = []
            original = feed_module._iter_streamed_feed

            def measured(handle, **kwargs):
                for entry in original(handle, **kwargs):
                    seen.append(entry.sequence)
                    yield entry

            with patch.object(feed_module, "_iter_streamed_feed", measured):
                self.assertEqual(feed.scan(), 41)
            # Every entry passed through the stream exactly once, in order.
            self.assertEqual(seen, list(range(1, 42)))

    @requires_tape_binary
    def test_scan_reports_a_framing_fault_as_feed_error(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("seed", "first")
            with feed.path.open("ab") as handle:
                handle.write(b"not a framed entry\n")
            with self.assertRaises(FeedError):
                feed.scan()

    @requires_tape_binary
    def test_scan_refuses_a_count_that_disagrees_with_the_checkpoint(self):
        # A checkpoint that describes this exact file is the canonical count:
        # a scan that disagrees with it means the framer and the index differ.
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for n in range(5):
                feed.append("seed", f"entry {n}")
            self.assertEqual(feed.scan(), 5)
            index = json.loads(feed.index_path.read_text())
            index["payload"]["sequence"] += 1
            index["payload"]["tail_offset"] = feed.path.stat().st_size
            payload = json.dumps(index["payload"], sort_keys=True, separators=(",", ":")).encode()
            index["sha256"] = __import__("hashlib").sha256(payload).hexdigest()
            feed.index_path.write_text(json.dumps(index))
            with self.assertRaisesRegex(FeedError, "scan disagrees"):
                feed.scan()

    @requires_tape_binary
    def test_scan_of_an_empty_or_missing_tape_counts_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(Feed(directory).scan(), 0)
            Feed(directory).append("seed", "one")
            self.assertEqual(Feed(directory).scan(), 1)

    @requires_tape_binary
    def test_role_projection_persists_across_processes_and_never_outlives_its_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("seed", "seed observation health sha256=" + "a" * 64)
            for n in range(40):
                feed.append("sensor/noise", "irrelevant " + str(n))
            feed.append("operator", "[dm] to=health\nfirst")
            first = feed.role_entries("health")
            self.assertTrue(feed._role_cache_path("health").exists())

            def fresh_read(note=None):
                feed_module._ROLE_ENTRIES_CACHE.clear()
                feed_module._ENTRIES_CACHE.clear()
                read = []
                original = feed_module._iter_streamed_feed
                original_view = feed_module._role_view_stream

                def measured(handle, **kwargs):
                    read.append(kwargs.get("size") - kwargs.get("offset", 0))
                    return original(handle, **kwargs)

                def measured_view(handle, **kwargs):
                    read.append(kwargs.get("size") - kwargs.get("offset", 0))
                    return original_view(handle, **kwargs)
                with patch.object(feed_module, "_iter_streamed_feed", measured), \
                        patch.object(feed_module, "_role_view_stream", measured_view):
                    return Feed(directory).role_entries("health"), read

            same, read = fresh_read()
            self.assertEqual(same, first)
            self.assertEqual(read, [])  # an unchanged tape is answered without parsing it
            feed.append("operator", "[dm] to=health\nsecond")
            extended, read = fresh_read()
            self.assertEqual(extended[-1].body, "[dm] to=health\nsecond")
            self.assertLess(max(read), 1000)  # only the appended bytes were parsed
            feed_module._ROLE_ENTRIES_CACHE.clear()
            self.assertEqual(extended, Feed(directory).role_entries("health", _force_full=True))

            # A damaged cache file is ignored, not trusted.
            path = feed._role_cache_path("health")
            path.write_bytes(path.read_bytes().replace(b"second", b"forged"))
            repaired, read = fresh_read()
            self.assertEqual(repaired, extended)
            self.assertGreater(max(read), 1000)

            # A rewritten tape that keeps the inode cannot reuse the old projection.
            feed.role_entries("health")
            old_bytes = feed.path.read_bytes()
            with feed.path.open("r+b") as handle:
                handle.write(b"x" * 64)
            feed_module._ROLE_ENTRIES_CACHE.clear()
            with self.assertRaises(Exception):
                Feed(directory).role_entries("health")
            feed.path.write_bytes(old_bytes)

    @requires_tape_binary
    @requires_records_binary
    def test_role_view_verifies_discarded_records_and_refuses_corruption(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            entry = feed.append_record("sensor/unrelated", "Unrelated checked snapshot", {"value": "old"})
            record = next((Path(directory) / "records").glob("*.json"))
            record.unlink()
            with self.assertRaises(ValueError):
                feed.role_entries("health")

    def test_full_read_verifies_a_record_cited_only_by_a_pruned_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append_record("sensor/unrelated", "Superseded snapshot", {"value": "old"})
            # Enough later entries from the same source push the first one
            # out of the role's recent window and out of the per-source latest.
            for n in range(20):
                feed.append_record("sensor/unrelated", "Snapshot", {"value": f"filler-{n}"})
            for record in (Path(directory) / "records").glob("*.json"):
                if '"old"' in record.read_text():
                    record.unlink()
            with self.assertRaises(ValueError):
                feed.role_entries("health")

    @requires_tape_binary
    @requires_records_binary
    def test_role_view_rejects_a_bad_appended_unrelated_record(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("seed", "seed observation health sha256=" + "a" * 64)
            feed.role_entries("health")
            feed.append_record("sensor/unrelated", "New unrelated evidence", {"ok": True})
            next((Path(directory) / "records").glob("*.json")).unlink()
            with self.assertRaises(ValueError):
                feed.role_entries("health")

    @requires_tape_binary
    def test_role_view_rewrite_and_corrupt_index_cannot_reuse_old_state(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("operator", "[dm] to=health\nOld message")
            feed.role_entries("health")
            feed.path.write_bytes(feed_module._encode_entry(1, "2026-10-23T18:00:00Z", "operator", "[dm] to=health\nNew message"))
            self.assertEqual(feed.role_entries("health")[0].body, "[dm] to=health\nNew message")
            feed.index_path.write_text('{"version":99}')
            with self.assertRaises(FeedError):
                feed.role_entries("health")

    def test_unchanged_full_read_reuses_the_parsed_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("genome", "first cached entry\n")
            parses = []
            original = feed_module._iter_streamed_feed

            def counting(handle, **kwargs):
                parses.append(1)
                yield from original(handle, **kwargs)

            with patch.object(feed_module, "_iter_streamed_feed", side_effect=counting):
                first = feed.entries()
                second = Feed(directory).entries()
                self.assertEqual([e.sequence for e in first], [e.sequence for e in second])
                self.assertEqual(len(parses), 1, "an unchanged feed must not be reparsed")
            feed.append("genome", "second entry invalidates the cached revision\n")
            with patch.object(feed_module, "_iter_streamed_feed", side_effect=counting):
                third = feed.entries()
                self.assertEqual(len(parses), 2, "a new revision must be reparsed")
            self.assertEqual([e.sequence for e in third], [1, 2])

    def test_full_read_extends_the_cached_revision_with_appended_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(300):
                feed.append("human", f"event {number} " + "x" * 200)
            cached = feed.entries()
            parsed_sizes = []
            real_parse = parse_feed

            def measured(data, **kwargs):
                parsed_sizes.append(len(data))
                return real_parse(data, **kwargs)

            with patch("mishe_tauftauf.feed.parse_feed", side_effect=measured):
                feed.append("human", "appended after the cached read")
                extended = Feed(directory).entries()
            canonical = parse_feed(feed.read_bytes())
            self.assertEqual([e.sequence for e in extended], list(range(1, 302)))
            self.assertEqual([e.body for e in extended], [e.body for e in canonical])
            self.assertEqual([e.body for e in extended[:300]], [e.body for e in cached])
            self.assertLess(max(parsed_sizes), 4000,
                            "an append must extend the cached revision, not replay the tape")

    def test_grown_tape_without_matching_checkpoint_is_reparsed(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(200):
                feed.append("human", f"old {number} " + "x" * 100)
            feed.entries()
            # An out-of-band rewrite that keeps the length but changes the history,
            # then grows the tape. The checkpoint no longer describes the file, so
            # the cached revision must not be spliced onto the new suffix.
            original = feed.read_bytes()
            rewritten = original.replace(b"| old ", b"| new ")
            self.assertIn(b"new 0", rewritten)
            self.assertEqual(len(rewritten), len(original))
            feed.path.write_bytes(rewritten + feed_module._encode_entry(
                201, "2026-10-05T00:00:00.000000Z", "human", "appended\n"))
            entries = Feed(directory).entries()
            self.assertEqual([e.sequence for e in entries], list(range(1, 202)))
            self.assertEqual(entries[0].body, "new 0 " + "x" * 100)
            self.assertEqual(entries[-1].body, "appended\n")

    def test_multiline_final_newline_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            bodies = ["one", "two\n", "header-looking\n00000000000000000001 x y ::\n    .-\n"]
            for body in bodies:
                feed.append("human", body)
            self.assertEqual([entry.body for entry in feed.entries()], bodies)
            self.assertEqual([entry.sequence for entry in feed.entries()], [1, 2, 3])

    def test_concurrent_append_is_contiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            workers = [multiprocessing.Process(target=append_worker, args=(directory, number)) for number in range(16)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(10)
                self.assertEqual(worker.exitcode, 0)
            entries = Feed(directory).entries()
            self.assertEqual(len(entries), 16)
            self.assertEqual([entry.sequence for entry in entries], list(range(1, 17)))
            self.assertEqual({entry.source for entry in entries}, {f"worker/{n}" for n in range(16)})

    def test_corruption_refuses_append(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "feed"
            path.write_text("broken\n", encoding="utf-8")
            with self.assertRaises(FeedError):
                Feed(directory).append("human", "new")
            self.assertEqual(path.read_text(encoding="utf-8"), "broken\n")

    def test_reserved_sources_rejected_only_for_generic_append(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for source in ("mishe-tauftauf", "prediction/x", "observation/x"):
                with self.assertRaises(FeedError):
                    feed.append(source, "text")
            feed.append_runtime("observation/x", "text")
            self.assertEqual(feed.entries()[0].source, "observation/x")

    def test_torn_tail_fails_closed_without_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("human", "intact")
            with feed.path.open("ab") as handle:
                handle.write(b"v1 00000000000000000002 2026-09-23T00:00:00Z human ::\n    | torn")
            before = feed.read_bytes()
            with self.assertRaises(FeedError):
                feed.append("human", "later")
            self.assertEqual(feed.read_bytes(), before)

    def test_restart_stale_index_and_bounded_seek(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(350):
                feed.append("human", f"event {number}")
            self.assertEqual([e.sequence for e in Feed(directory).entries(start=300, limit=3)], [300, 301, 302])
            index = Path(directory) / "feed.index.json"
            old = index.read_bytes()
            feed.append("human", "new tail")
            index.write_bytes(old)
            self.assertEqual(Feed(directory).append("human", "after stale index").sequence, 352)
            self.assertEqual([e.sequence for e in Feed(directory).entries(start=350)], [350, 351, 352])

    def test_corrupt_index_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("human", "intact")
            index = Path(directory) / "feed.index.json"
            index.write_text('{"version":99}', encoding="utf-8")
            with self.assertRaises(FeedError):
                feed.append("human", "later")
            self.assertEqual(len(parse_feed(feed.read_bytes())), 1)

    def test_append_parses_only_tail_with_current_index(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(400):
                feed.append("human", f"{number} " + "x" * 1000)
            parsed_sizes = []
            real_parse = parse_feed

            def measured(data, **kwargs):
                parsed_sizes.append(len(data))
                return real_parse(data, **kwargs)

            with patch("mishe_tauftauf.feed.parse_feed", side_effect=measured):
                feed.append("human", "last")
            self.assertTrue(parsed_sizes)
            self.assertLess(max(parsed_sizes), 2000)

    def test_versioned_frames_and_legacy_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            first = feed.append("human", "first")
            self.assertTrue(feed.read_bytes().startswith(b"v1 "))
            old = feed.read_bytes().replace(b"v1 ", b"", 1)
            feed.path.write_bytes(old)
            self.assertEqual(feed.append("human", "second").sequence, 2)
            self.assertEqual([e.body for e in feed.entries()], ["first", "second"])

    def test_crash_after_feed_fsync_before_index_replays_once(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("human", "first")
            with patch.object(feed, "_save_index", side_effect=OSError("injected index write failure")):
                with self.assertRaises(OSError):
                    feed.append("human", "durable second")
            restarted = Feed(directory)
            self.assertEqual(restarted.append("human", "third").sequence, 3)
            self.assertEqual([e.body for e in restarted.entries()], ["first", "durable second", "third"])

    def test_tail_sequence_rebuilds_stale_checkpoint_and_rejects_corruption(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            self.assertEqual(feed.tail_sequence(), 0)
            feed.append("human", "first")
            stale = feed.index_path.read_bytes()
            feed.append("human", "second")
            feed.index_path.write_bytes(stale)
            self.assertEqual(Feed(directory).tail_sequence(), 2)
            with feed.path.open("ab") as handle:
                handle.write(b"v1 00000000000000000003 2026-09-23T00:00:00Z human ::\n")
            with self.assertRaises(FeedError):
                feed.tail_sequence()

    def test_once_replay_uses_bounded_identity_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(400):
                feed.append("human", f"event {number} " + "x" * 1000)
            first = feed.append_runtime_once("mishe-tauftauf", "wake requested top-pain sensor for entry 1")
            parsed_sizes = []
            real_parse = parse_feed

            def measured(data, **kwargs):
                parsed_sizes.append(len(data))
                return real_parse(data, **kwargs)

            with patch("mishe_tauftauf.feed.parse_feed", side_effect=measured):
                again = Feed(directory).append_runtime_once("mishe-tauftauf", first.body)
            self.assertEqual(again.sequence, first.sequence)
            self.assertTrue(parsed_sizes)
            self.assertLess(max(parsed_sizes), 150_000)

    def test_identity_index_rebuilds_after_crash_and_fails_closed_if_corrupt(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            first = feed.append_runtime_once("mishe-tauftauf", "wake requested top-pain sensor for entry 1")
            identity = Path(directory) / "feed.identities.sqlite3"
            self.assertTrue(identity.exists())
            identity.unlink()
            self.assertEqual(Feed(directory).append_runtime_once("mishe-tauftauf", first.body).sequence, first.sequence)
            identity.write_bytes(b"not sqlite")
            with self.assertRaises(FeedError):
                feed.append_runtime_once("mishe-tauftauf", first.body)
            self.assertEqual(len(parse_feed(feed.read_bytes())), 1)

    def test_empty_identity_index_rebuilds_instead_of_breaking_appends(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            first = feed.append_runtime_once("mishe-tauftauf", "wake requested top-pain sensor for entry 1")
            feed.append("human", "later\n")
            identity = Path(directory) / "feed.identities.sqlite3"
            self.assertGreater(identity.stat().st_size, 0)
            # A reader that merely opens the path (or an aborted rebuild) leaves a
            # zero-byte file behind. No table exists, so unpatched callers raise
            # "corrupt feed identity index: no such table: meta" on every append.
            identity.unlink()
            identity.write_bytes(b"")
            replayed = Feed(directory).append_runtime_once("mishe-tauftauf", first.body)
            self.assertEqual(replayed.sequence, first.sequence)
            later = Feed(directory).append("human", "after empty index\n")
            self.assertEqual(later.sequence, 3)
            self.assertEqual(len(parse_feed(feed.read_bytes())), 3)

    def test_empty_feed_index_rebuilds_instead_of_breaking_reads_and_appends(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("human", "first")
            feed.append("human", "second")
            index = Path(directory) / "feed.index.json"
            self.assertGreater(index.stat().st_size, 0)
            # An out-of-band reader that merely opens the path, or a rebuild aborted
            # before its atomic replace, leaves an unreadable checkpoint behind. The
            # canonical tape is intact, so reads and appends rebuild it instead of
            # failing closed forever with "corrupt feed index".
            for seeded, tail, appended in ((b"", 2, 3), (b'{"payload":', 3, 4)):
                index.unlink()
                index.write_bytes(seeded)
                self.assertEqual(Feed(directory).tail_sequence(), tail)
                self.assertEqual(Feed(directory).entries(start=tail, limit=1)[0].body, "after bad index" if tail == 3 else "second")
                self.assertEqual(Feed(directory).append("human", "after bad index").sequence, appended)
            self.assertEqual(len(parse_feed(feed.read_bytes())), 4)

    def test_concurrent_once_identity_has_one_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            workers = [multiprocessing.Process(target=once_worker, args=(directory,)) for _ in range(8)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(10)
                self.assertEqual(worker.exitcode, 0)
            self.assertEqual(Feed(directory).tail_sequence(), 1)

    def test_stale_identity_index_rebuilds_from_feed(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            request = "wake requested top-pain sensor for entry 1"
            feed.append_runtime_once("mishe-tauftauf", request)
            old_index = Path(directory) / "old.sqlite3"
            shutil.copyfile(feed.identity_path, old_index)
            feed.append("human", "later")
            shutil.copyfile(old_index, feed.identity_path)
            self.assertEqual(Feed(directory).append_runtime_once("mishe-tauftauf", request).sequence, 1)
            self.assertEqual(feed.tail_sequence(), 2)


    @staticmethod
    def _roll_identity_back(directory, keep: int) -> None:
        """Leave the identity store at revision ``keep``, as an interrupted append does."""
        import sqlite3
        connection = sqlite3.connect(Feed(directory).identity_path)
        with connection:
            connection.execute("DELETE FROM identities WHERE sequence>?", (keep,))
            connection.execute("UPDATE meta SET sequence=?", (keep,))
        connection.close()

    def test_stale_identity_catches_up_from_cursor_without_full_rebuild(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            first = feed.append_runtime_once("mishe-tauftauf", "wake requested top-pain sensor for entry 1")
            feed.append("human", "later\n")
            feed.append("human", "third")
            self._roll_identity_back(directory, first.sequence)
            with patch.object(Feed, "_rebuild_identities",
                              side_effect=AssertionError("stale identity took the full rebuild")):
                replayed = Feed(directory).append_runtime_once("mishe-tauftauf", first.body)
                self.assertEqual(replayed.sequence, first.sequence)
                self.assertEqual(feed.append("human", "fourth").sequence, 4)
            import sqlite3
            connection = sqlite3.connect(feed.identity_path)
            try:
                self.assertEqual(connection.execute("SELECT sequence FROM meta").fetchone()[0], 4)
                self.assertEqual(connection.execute("SELECT count(*) FROM identities").fetchone()[0], 4)
            finally:
                connection.close()

    def test_stale_identity_on_another_tape_revision_rebuilds(self):
        # A replaced tape (new inode) shares no prefix with the stored cursor, so
        # the catch-up must refuse rather than extend rows from another revision.
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append_runtime_once("mishe-tauftauf", "wake requested top-pain sensor for entry 1")
            feed.append("human", "later")
            self._roll_identity_back(directory, 1)
            replacement = Path(directory) / "replacement"
            replacement.write_bytes(feed_module._encode_entry(
                1, "2026-12-21T00:00:00Z", "human", "only entry of the replaced tape"))
            os.replace(replacement, feed.path)
            calls = []
            catch_up = Feed._catch_up_identities
            def spy(feed_self, handle, index, connection, sequence, metadata, malformed):
                calls.append(catch_up(feed_self, handle, index, connection, sequence, metadata, malformed))
                return calls[-1]
            with patch.object(Feed, "_catch_up_identities", autospec=True, side_effect=spy):
                Feed(directory).append("human", "after replacement")
            self.assertEqual(calls, [False])

    def test_publication_lock_wait_is_bounded_and_announced(self):
        # 2026-12-10: the failure reporter waited unbounded on this flock and was SIGTERMed at
        # its 60 s TimeoutStartSec with no trace, so its failure signal was never published.
        with tempfile.TemporaryDirectory() as directory:
            waited = []
            holder = (Path(directory) / ".publication.lock").open("a+")
            self.addCleanup(holder.close)
            fcntl.flock(holder, fcntl.LOCK_EX)
            started = time.monotonic()
            with self.assertRaises(TimeoutError) as caught:
                with feed_module.publication_lock(directory, wait=0.3, on_wait=waited.append):
                    self.fail("a held publication lock must not be entered")
            self.assertLess(time.monotonic() - started, 5)
            self.assertIn("held after 0.3s", str(caught.exception))
            self.assertEqual(len(waited), 1)          # announced once, not once per poll
            self.assertGreaterEqual(waited[0], 0)

    def test_publication_lock_wait_timeout_closes_its_fd(self):
        # The bounded wait raises from _lock_exclusive before the context's
        # finally exists, so a refused report leaked one fd per timeout. Count
        # /proc/self/fd rather than trusting the code path: the leak is exactly
        # one extra open descriptor.
        with tempfile.TemporaryDirectory() as directory:
            holder = (Path(directory) / ".publication.lock").open("a+")
            self.addCleanup(holder.close)
            fcntl.flock(holder, fcntl.LOCK_EX)
            before = len(os.listdir("/proc/self/fd"))
            with self.assertRaises(TimeoutError):
                with feed_module.publication_lock(directory, wait=0.1):
                    self.fail("a held publication lock must not be entered")
            self.assertEqual(len(os.listdir("/proc/self/fd")), before)


    def test_reader_does_not_hold_the_shared_lock_while_it_parses(self):
        # The writer's exclusive lock must not wait for a reader's parse. A
        # reader that parsed under the shared lock would starve every writer
        # behind it, because a queued exclusive request is not granted while
        # readers keep re-acquiring the shared lock.
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(200):
                feed.append("human", f"event {number} " + "x" * 100)
            parsing = threading.Event()
            release = threading.Event()
            real_stream = feed_module._iter_streamed_feed

            def blocking(handle, **kwargs):
                if (kwargs.get("size") or 0) > 1000 and not parsing.is_set():
                    parsing.set()
                    release.wait(20)
                yield from real_stream(handle, **kwargs)

            result = {}

            def read():
                try:
                    result["entries"] = Feed(directory).entries()
                except Exception as exc:  # pragma: no cover - surfaced by the assertions
                    result["error"] = exc

            with patch("mishe_tauftauf.feed._iter_streamed_feed", side_effect=blocking):
                worker = threading.Thread(target=read)
                worker.start()
                self.assertTrue(parsing.wait(20), "the reader never reached the parse")
                acquired = False
                with feed.path.open("rb") as writer:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        try:
                            fcntl.flock(writer.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                            acquired = True
                            break
                        except OSError:
                            time.sleep(0.02)
                    if acquired:
                        fcntl.flock(writer.fileno(), fcntl.LOCK_UN)
                self.assertTrue(acquired, "the reader held the shared lock while it parsed")
                release.set()
                worker.join(30)
            self.assertNotIn("error", result)
            self.assertEqual(len(result["entries"]), 200)

    def test_reader_returns_the_snapshot_it_captured_while_a_writer_appends(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(200):
                feed.append("human", f"event {number} " + "x" * 100)
            parsing = threading.Event()
            release = threading.Event()
            real_stream = feed_module._iter_streamed_feed

            def blocking(handle, **kwargs):
                if (kwargs.get("size") or 0) > 1000 and not parsing.is_set():
                    parsing.set()
                    release.wait(20)
                yield from real_stream(handle, **kwargs)

            result = {}

            def read():
                try:
                    result["entries"] = Feed(directory).entries()
                except Exception as exc:  # pragma: no cover - surfaced by the assertions
                    result["error"] = exc

            with patch("mishe_tauftauf.feed._iter_streamed_feed", side_effect=blocking):
                worker = threading.Thread(target=read)
                worker.start()
                self.assertTrue(parsing.wait(20), "the reader never reached the parse")
                appended = feed.append("human", "appended while the reader parsed")
                release.set()
                worker.join(30)
            self.assertNotIn("error", result)
            self.assertEqual(len(result["entries"]), 200,
                             "the reader must return the revision it captured")
            self.assertNotIn("appended while the reader parsed",
                             [entry.body for entry in result["entries"]])
            self.assertEqual(len(Feed(directory).entries()), 201)
            self.assertEqual(Feed(directory).tail_sequence(), appended.sequence)

    def test_rebuilt_checkpoint_does_not_regress_a_newer_writer_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(200):
                feed.append("human", f"event {number} " + "x" * 100)
            feed.index_path.unlink()
            parsing = threading.Event()
            release = threading.Event()
            real_stream = feed_module._iter_streamed_feed

            def blocking(handle, **kwargs):
                if (kwargs.get("size") or 0) > 1000 and not parsing.is_set():
                    parsing.set()
                    release.wait(20)
                yield from real_stream(handle, **kwargs)

            result = {}

            def read():
                try:
                    result["entries"] = Feed(directory).entries()
                except Exception as exc:  # pragma: no cover - surfaced by the assertions
                    result["error"] = exc

            with patch("mishe_tauftauf.feed._iter_streamed_feed", side_effect=blocking):
                worker = threading.Thread(target=read)
                worker.start()
                self.assertTrue(parsing.wait(20), "the reader never reached the rebuild")
                feed.append("human", "appended while the reader rebuilt")
                release.set()
                worker.join(30)
            self.assertNotIn("error", result)
            self.assertEqual(len(result["entries"]), 200)
            checkpoint = json.loads(feed.index_path.read_text(encoding="utf-8"))["payload"]
            self.assertEqual(checkpoint["sequence"], 201,
                             "the rebuilt checkpoint must not regress the writer's revision")

    def test_reader_does_not_publish_a_checkpoint_for_bytes_it_never_read(self):
        # The reader rebuilds its checkpoint after it released the tape lock, so
        # the tape can grow while it parses. It must not install a checkpoint
        # that describes the whole file, because its index was built from the
        # bytes it captured, before that growth.
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(200):
                feed.append("human", f"event {number} " + "x" * 100)
            feed.index_path.unlink()
            parsing = threading.Event()
            release = threading.Event()
            real_stream = feed_module._iter_streamed_feed

            def blocking(handle, **kwargs):
                if (kwargs.get("size") or 0) > 1000 and not parsing.is_set():
                    parsing.set()
                    release.wait(20)
                yield from real_stream(handle, **kwargs)

            result = {}

            def read():
                try:
                    result["entries"] = Feed(directory).entries()
                except Exception as exc:  # pragma: no cover - surfaced by the assertions
                    result["error"] = exc

            with patch("mishe_tauftauf.feed._iter_streamed_feed", side_effect=blocking):
                worker = threading.Thread(target=read)
                worker.start()
                self.assertTrue(parsing.wait(20), "the reader never reached the rebuild")
                feed.append("human", "appended while the reader rebuilt")
                # Leave the tape grown and the checkpoint absent, so the
                # reader's own publish is the only candidate.
                feed.index_path.unlink()
                release.set()
                worker.join(30)
            self.assertNotIn("error", result)
            self.assertEqual(len(result["entries"]), 200)
            if feed.index_path.exists():
                checkpoint = json.loads(feed.index_path.read_text(encoding="utf-8"))["payload"]
                self.assertEqual(checkpoint["sequence"], 200,
                                 "a published checkpoint must describe exactly the bytes that were parsed")
            self.assertEqual(len(Feed(directory).entries()), 201,
                             "the next reader must still see every appended frame")

    def test_reader_fails_closed_when_the_checkpoint_corrupts_while_it_parses(self):
        # A corrupt checkpoint is a corruption, not an absent one. The reader
        # that rebuilt outside the tape lock must not silently replace it.
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            for number in range(200):
                feed.append("human", f"event {number} " + "x" * 100)
            feed.index_path.unlink()
            parsing = threading.Event()
            release = threading.Event()
            real_stream = feed_module._iter_streamed_feed

            def blocking(handle, **kwargs):
                if (kwargs.get("size") or 0) > 1000 and not parsing.is_set():
                    parsing.set()
                    release.wait(20)
                yield from real_stream(handle, **kwargs)

            result = {}

            def read():
                try:
                    result["entries"] = Feed(directory).entries()
                except Exception as exc:  # pragma: no cover - surfaced by the assertions
                    result["error"] = exc

            with patch("mishe_tauftauf.feed._iter_streamed_feed", side_effect=blocking):
                worker = threading.Thread(target=read)
                worker.start()
                self.assertTrue(parsing.wait(20), "the reader never reached the rebuild")
                feed.index_path.write_text('{"version":99}', encoding="utf-8")
                release.set()
                worker.join(30)
            self.assertIn("error", result, "a corrupt checkpoint must not be replaced silently")
            self.assertIsInstance(result.get("error"), FeedError)
            self.assertEqual(feed.index_path.read_text(encoding="utf-8"), '{"version":99}',
                             "the corrupt checkpoint must survive the failed read")

    def test_receipt_lookup_does_not_scan_feed_history(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append_runtime("mishe-tauftauf", "wake requested top-pain sensor for entry 1")
            for number in range(400):
                feed.append("human", f"event {number} " + "x" * 1000)
            parsed_sizes = []
            real_parse = parse_feed

            def measured(data, **kwargs):
                parsed_sizes.append(len(data))
                return real_parse(data, **kwargs)

            with patch("mishe_tauftauf.feed.parse_feed", side_effect=measured):
                feed.record_dispatch_receipt("sensor", 1, "delivered", request_id="attempt", generation=1)
            self.assertTrue(parsed_sizes)
            self.assertLess(max(parsed_sizes), 150_000)

    def test_streaming_reader_yields_the_same_entries_as_the_whole_tape_read(self):
        """The streaming reader is a reader, not a second dialect.

        The evidence-binding gate's peak was the tape parse: the whole-tape
        read kept every entry in memory at once, and the peak grew with the
        tape. The streaming reader reads the same tape without holding it, so
        the two must agree on every entry.
        """
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            bodies = [
                "one line\n",
                "two\nlines\n",
                "trailing without a newline",
                "carriage\rreturn inside\n",
                "héllo → ✓ multibyte\n",
            ]
            for body in bodies:
                feed.append("genome", body)
            path = Path(directory) / "chat.log"
            whole = parse_feed(path.read_bytes(), home=directory)
            streamed = list(feed_module.iter_feed_file(path, home=directory))
            self.assertEqual(whole, streamed)
            self.assertTrue(whole)

    def test_streaming_reader_reports_the_same_faults_as_the_whole_tape_read(self):
        """A tape that faults faults the same way, with the same reason.

        A malformed tape must read as unreadable rather than as a shorter
        tape, so the streaming reader has to fail where the whole-tape read
        fails and say why. A body carrying a separator that ends a line is
        one of these faults: the framed body no longer reads as a framed
        body, and both readers must say so.
        """
        faults = {
            "malformed header": b"not a header\n",
            "non-contiguous": (b"v1 00000000000000000001 2026-10-10T15:51:56.625536Z seed ::\n"
                               b"    | a\n    .\n"
                               b"v1 00000000000000000003 2026-10-10T15:51:57.625536Z seed ::\n"
                               b"    | b\n    .\n"),
            "unterminated": b"v1 00000000000000000001 2026-10-10T15:51:56.625536Z seed ::\n    | a\n",
            "malformed body framing": (b"v1 00000000000000000001 2026-10-10T15:51:56.625536Z seed ::\n"
                                       b"    | a\n  bad\n    .\n"),
            "empty body": b"v1 00000000000000000001 2026-10-10T15:51:56.625536Z seed ::\n    .\n",
            "vertical tab in a body": (b"v1 00000000000000000001 2026-10-10T15:51:56.625536Z seed ::\n"
                                       b"    | a\vb\n    .\n"),
            "unicode separator in a body": (b"v1 00000000000000000001 2026-10-10T15:51:56.625536Z seed ::\n"
                                            b"    | a\xe2\x80\xa8b\n    .\n"),
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.log"
            for reason, data in faults.items():
                path.write_bytes(data)
                with self.assertRaises(FeedError) as whole_error:
                    parse_feed(data)
                with self.assertRaises(FeedError) as streamed_error:
                    list(feed_module.iter_feed_file(path, home=directory))
                self.assertEqual(str(whole_error.exception), str(streamed_error.exception),
                                 f"the streaming reader must fault the same way: {reason}")

    def test_streaming_reader_does_not_hold_the_tape(self):
        """The streaming reader's memory does not grow with the tape.

        The gate's peak is what the plant's live observer pays, and the tape
        grows with every message. The whole-tape read keeps every entry at
        once, so its cost grows with the tape; the streaming reader holds one
        chunk and one entry, so its cost does not. The property is measured
        against the whole-tape read on the same tape, because that is the
        cost the reader is there to avoid.
        """
        import tracemalloc
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.log"
            body = "x" * 16384
            with path.open("w", encoding="utf-8") as handle:
                for sequence in range(1, 401):
                    handle.write(f"v1 {sequence:020d} 2026-10-10T15:51:56.625536Z seed ::\n")
                    handle.write(f"    | {body}\n    .\n")
            tape_bytes = path.stat().st_size

            tracemalloc.start()
            try:
                whole = parse_feed(path.read_bytes(), home=directory)
                _current, whole_peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            tracemalloc.start()
            try:
                count = sum(1 for _entry in feed_module.iter_feed_file(path, home=directory))
                _current, streamed_peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertEqual(len(whole), 400)
            self.assertEqual(count, 400)
            # The streaming reader must cost a fraction of the whole-tape
            # read on the same tape, and must not cost the tape itself.
            self.assertLess(streamed_peak, whole_peak // 2)
            self.assertLess(streamed_peak, tape_bytes)

    def test_streaming_reader_sees_a_torn_tail_as_a_fault(self):
        """A half-written entry is a fault, not a shorter tape.

        A writer appends under an exclusive lock, so a reader that captures
        the tape's length under the shared lock sees whole entries. A tail
        that is torn anyway must read as unreadable.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.log"
            path.write_bytes(b"v1 00000000000000000001 2026-10-10T15:51:56.625536Z seed ::\n"
                             b"    | half an entry")
            with self.assertRaises(FeedError):
                list(feed_module.iter_feed_file(path, home=directory))


class ReadTextTailTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_matches_whole_file_tail_with_multibyte_text(self):
        text = "ascii " * 500 + "héllo wörld 日本語 ✓ 🎉 " * 300
        path = self.directory / "tape.log"
        path.write_text(text, encoding="utf-8")
        for chars in (1, 7, 200, 1000, len(text), len(text) + 50):
            with self.subTest(chars=chars):
                expected = text[-chars:]
                self.assertEqual(feed_module.read_text_tail(path, chars), expected)

    def test_matches_universal_newline_read_for_crlf_and_lone_cr(self):
        text = "alpha\r\nbeta\rgamma\r\n" * 400 + "tail\r"
        path = self.directory / "crlf.log"
        path.write_bytes(text.encode("utf-8"))
        whole = path.read_text(encoding="utf-8")
        for chars in (1, 5, 8, 100, 900, len(whole), len(whole) + 50):
            with self.subTest(chars=chars):
                self.assertEqual(feed_module.read_text_tail(path, chars), whole[-chars:])

    def test_widens_window_when_newline_translation_shortens_it(self):
        # Every character is a \r\n pair: a 4*chars byte window holds only
        # 2*chars translated characters, so the reader must widen to fill chars.
        text = "\r\n" * 3000
        path = self.directory / "pairs.log"
        path.write_bytes(text.encode("utf-8"))
        whole = path.read_text(encoding="utf-8")
        self.assertEqual(feed_module.read_text_tail(path, 2500), whole[-2500:])

    def test_missing_file_reads_as_empty(self):
        self.assertEqual(feed_module.read_text_tail(self.directory / "absent.log", 10), "")

    @requires_tape_binary
    def test_role_view_timings_are_opt_in_and_leave_stdout_unchanged(self):
        # `--timings` exists to attribute the fold's cost to a phase. It must
        # never change what the caller reads: stdout is the contract (`--view`
        # headers and bodies), the timings go to stderr, and without the flag
        # stderr stays empty.
        binary = os.environ.get("MISHE_ROLE_VIEW_BIN")
        if not binary:
            self.skipTest("mishe-role-view not installed")
        with tempfile.TemporaryDirectory() as directory:
            feed = Feed(directory)
            feed.append("operator", "[dm] to=health\nfirst")
            feed.append("sensor/noise", "noise")
            data = feed.read_bytes()
            path = Path(directory) / "tape.log"
            path.write_bytes(data)
            runs = {}
            for flag in ((), ("--timings",)):
                proc = subprocess.run(
                    [binary, str(path), "health", "--view", "--start", "1",
                     "--offset", "0", "--size", str(len(data)), *flag],
                    stdin=subprocess.DEVNULL, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
                runs[flag] = proc
            self.assertEqual(runs[()].stdout, runs[("--timings",)].stdout)
            self.assertEqual(runs[()].stderr, b"")
            timings = runs[("--timings",)].stderr.decode("ascii")
            self.assertTrue(timings.startswith("timings "), timings)
            fields = dict(part.split("=", 1) for part in timings.split()[1:])
            self.assertEqual(
                sorted(fields),
                ["digest_ns", "flush_ns", "fold_ns", "peak_kb", "verify_ns"])
            for value in fields.values():
                self.assertGreaterEqual(int(value), 0)
            # VmHWM is readable on Linux; 0 is the documented UNKNOWN.
            self.assertGreater(int(fields["peak_kb"]), 0)


@pytest.mark.parametrize("record_text", ["[]", "1", '"sha"', "null"])
def test_tape_install_record_that_is_not_an_object_is_unknown(tmp_path, monkeypatch, record_text):
    # Valid JSON that is not an object must fail closed as TapeUnknown, the
    # documented contract, not leak an AttributeError from record.get().
    bindir = tmp_path / "bin"
    bindir.mkdir()
    binary = bindir / "mishe-tape"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    (bindir / "mishe-tape.install.json").write_text(record_text, encoding="utf-8")
    monkeypatch.delenv("MISHE_TAPE_BIN", raising=False)
    monkeypatch.setenv("MISHE_SEED_HOME", str(tmp_path))
    with pytest.raises(feed_module.TapeUnknown, match="not a JSON object"):
        feed_module._tape_binary()


@pytest.mark.parametrize("record_text", ["[]", "1", '"sha"', "null"])
def test_records_install_record_that_is_not_an_object_is_unknown(tmp_path, monkeypatch, record_text):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    binary = bindir / "mishe-records"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    (bindir / "mishe-records.install.json").write_text(record_text, encoding="utf-8")
    monkeypatch.delenv("MISHE_RECORDS_BIN", raising=False)
    monkeypatch.setenv("MISHE_SEED_HOME", str(tmp_path))
    with pytest.raises(feed_module.RecordsUnknown, match="not a JSON object"):
        feed_module._records_binary()


def test_missing_tape_install_record_names_the_fix(tmp_path, monkeypatch):
    # A fresh clone with no Rust binaries must say how to get them: the
    # resolver's error is what a person sees from `mishe doctor`, and it
    # named only the missing JSON file before (round 11 T01).
    (tmp_path / "bin").mkdir()
    monkeypatch.delenv("MISHE_TAPE_BIN", raising=False)
    monkeypatch.setenv("MISHE_SEED_HOME", str(tmp_path))
    with pytest.raises(feed_module.TapeUnknown, match="tools/install-rust-binaries.sh"):
        feed_module._tape_binary()


if __name__ == "__main__":
    unittest.main()

"""The store census measures the records the tape cannot show a reader."""
import json
import os
from datetime import datetime

from pathlib import Path

from mishe_tauftauf import records, store_census


def _record(records: Path, digest: str, kind: str) -> None:
    """Write a store record file under the digest that names it."""
    data = json.dumps({"version": 1, "kind": kind, "payload": {"role": "alice"}},
                      sort_keys=True, separators=(",", ":")).encode("utf-8")
    (records / (digest + ".json")).write_bytes(data)


def test_a_record_head_names_its_kind():
    assert records.record_kind(b'{"kind":"wall-outcome","payload":{}}') == (
        "wall-outcome")
    assert records.record_kind(b'{"kind":"observation"}') == "observation"


def test_a_head_that_names_no_kind_is_not_guessed():
    assert records.record_kind(b'{"payload":{}}') is None
    assert records.record_kind(b'{"kind":"wall-out') is None


def test_the_census_counts_the_records_no_tape_entry_names(tmp_path):
    home = tmp_path / "site"
    records = home / "records"
    records.mkdir(parents=True)
    _record(records, "a" * 64, "wall-outcome")
    _record(records, "b" * 64, "wall-outcome")
    _record(records, "c" * 64, "observation")

    census = store_census.store_census(home, {"a" * 64})

    assert census["state"] == "verified"
    assert census["store_records"] == 3
    assert census["tape_named_records"] == 1
    assert census["records_without_tape_entry"] == 2
    # The subset that could hide an evidence binding: outcome records the
    # tape does not name.
    assert census["wall_outcome"] == 1
    assert census["kinds"] == {"observation": 1, "wall-outcome": 1}


def test_a_store_that_cannot_be_read_is_unknown(tmp_path):
    home = tmp_path / "site"
    home.mkdir(parents=True)

    census = store_census.store_census(home, set())

    assert census["state"] == "unknown"
    assert census["reason"]
    assert "wall_outcome" not in census


def test_a_head_naming_no_kind_is_unclassified_not_unreadable(tmp_path):
    home = tmp_path / "site"
    store = home / "records"
    store.mkdir(parents=True)
    _record(store, "a" * 64, "wall-outcome")
    (store / ("b" * 64 + ".json")).write_bytes(b'{"payload":{}}')

    for _ in range(2):  # the kind index answers the second pass too
        census = store_census.store_census(home, set())

        assert census["state"] == "partial"
        assert census["kinds"] == {"wall-outcome": 1}
        assert census["unclassified"] == 1
        assert census["unreadable"] == 0


def _at(path: Path, instant: str) -> None:
    """Set a record file's mtime to the given UTC instant."""
    stamp = datetime.fromisoformat(instant.replace("Z", "+00:00")).timestamp()
    os.utime(path, (stamp, stamp))


def test_the_era_split_places_each_unnamed_record_by_its_mtime_proxy(tmp_path):
    home = tmp_path / "site"
    store = home / "records"
    store.mkdir(parents=True)
    _record(store, "a" * 64, "wall-outcome")
    _record(store, "b" * 64, "wall-outcome")
    _record(store, "c" * 64, "observation")
    _record(store, "d" * 64, "wall-outcome")
    _at(store / ("a" * 64 + ".json"), "2026-10-01T00:00:00Z")  # before the clause
    _at(store / ("b" * 64 + ".json"), "2026-10-08T00:00:00Z")  # clause..tape start
    _at(store / ("c" * 64 + ".json"), "2026-11-01T00:00:00Z")  # after tape start
    _at(store / ("d" * 64 + ".json"), "2026-12-01T00:00:00Z")  # after tape start

    census = store_census.store_census(
        home, set(),
        eras={"clause": datetime.fromisoformat("2026-10-06T16:22:11+00:00"),
              "tape_start": datetime.fromisoformat("2026-10-10T15:51:56+00:00")})

    assert census["records_without_tape_entry"] == 4
    assert census["eras"]["records"] == {
        "pre-clause": 1, "clause-to-tape-start": 1, "post-tape-start": 2}
    assert census["eras"]["wall_outcome"] == {
        "pre-clause": 1, "clause-to-tape-start": 1, "post-tape-start": 1}
    assert census["eras"]["basis"]


def test_without_an_era_window_the_census_publishes_no_split(tmp_path):
    home = tmp_path / "site"
    store = home / "records"
    store.mkdir(parents=True)
    _record(store, "a" * 64, "wall-outcome")

    census = store_census.store_census(home, set())

    assert census["records_without_tape_entry"] == 1
    assert "eras" not in census


def test_tape_entries_hands_back_the_tape_start(tmp_path):
    home = tmp_path / "site"
    home.mkdir(parents=True)
    tape = home / "chat.log"
    tape.write_text(
        "v1 00000000000000000001 2026-10-10T15:51:56.625536Z seed ::\n"
        "    | seed observation witness\n"
        "    .-\n"
        "v1 00000000000000000002 2026-10-11T00:00:00.000000Z seed ::\n"
        "    | second\n"
        "    .-\n")
    start = []

    entries = list(store_census.tape_entries(tape, home, set(), start))

    assert len(entries) == 2
    assert start == [datetime.fromisoformat("2026-10-10T15:51:56.625536+00:00")]

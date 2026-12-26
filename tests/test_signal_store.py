import json
import os

import pytest

from mishe_tauftauf import signal_store as store
from mishe_tauftauf.live_signal import OK, UNKNOWN


@pytest.fixture
def home(tmp_path):
    store.register(tmp_path, "ci", max_age=60, subscribers=["genome"])
    return tmp_path


def test_missing_signal_file_reads_unknown(home):
    sig = store.read(home, "ci", now=1000.0)
    assert sig.state == UNKNOWN and sig.value is None


def test_unregistered_signal_cannot_be_observed(home):
    with pytest.raises(ValueError):
        store.observe(home, "nope", "GREEN", now=1.0, source="t")


def test_first_observation_is_an_edge_and_reads_ok(home):
    assert store.observe(home, "ci", "GREEN", now=1000.0, source="t") is True
    sig = store.read(home, "ci", now=1010.0)
    assert (sig.state, sig.value) == (OK, "GREEN")


def test_same_value_is_not_an_edge_but_refreshes_seen(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    path = home / "signals" / "ci.json"
    before = path.stat().st_mtime_ns
    assert store.observe(home, "ci", "GREEN", now=1050.0, source="t") is False
    assert path.stat().st_mtime_ns == before          # json untouched: no wake edge
    assert store.read(home, "ci", now=1100.0).state == OK  # seen refreshed to 1050


def test_changed_value_is_an_edge_and_bumps_rev(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    assert store.observe(home, "ci", "RED", now=1001.0, source="t") is True
    assert store.rev(home, "ci") == 2


def test_observe_records_the_reason_behind_a_not_ok_reading(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    assert store.observe(home, "ci", "RED", now=1001.0, source="t",
                         reason="unit drift: mishe-wake-genome.path") is True
    assert store.read(home, "ci", now=1002.0).reason == "unit drift: mishe-wake-genome.path"
    # A reason does not make an edge of its own: only the value that carries it does.
    json_before = (home / "signals" / "ci.json").read_text()
    assert store.observe(home, "ci", "RED", now=1003.0, source="t", reason="different cause") is False
    # The latest cause is shown, and the reading file (what path units watch) is untouched.
    assert store.read(home, "ci", now=1004.0).reason == "different cause"
    assert (home / "signals" / "ci.json").read_text() == json_before
    assert store.rev(home, "ci") == 2


def test_a_new_edge_replaces_a_refreshed_cause(home):
    store.observe(home, "ci", "RED", now=1000.0, source="t", reason="first")
    store.observe(home, "ci", "RED", now=1001.0, source="t", reason="second")
    assert store.read(home, "ci", now=1002.0).reason == "second"
    assert store.observe(home, "ci", "GREEN", now=1003.0, source="t", reason="") is True
    assert store.read(home, "ci", now=1004.0).reason == ""
    assert not (home / "signals" / "ci.cause").exists()

def test_cleared_cause_stays_cleared_on_reread(home):
    # A cleared cause ("") must not resurrect the stale stored reason: _cause()
    # returns "" (a str), which is falsy, so read() must treat "not None" as
    # present, not truthy (signal_store.read OK branch).
    store.observe(home, "ci", "GREEN", now=1000.0, source="t", reason="first cause")
    assert store.read(home, "ci", now=1001.0).reason == "first cause"
    # Same reading, cleared cause: not an edge, refreshes the .cause file only.
    assert store.observe(home, "ci", "GREEN", now=1002.0, source="t", reason="") is False
    assert store.read(home, "ci", now=1003.0).reason == ""

def test_observe_defaults_to_no_reason(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    assert store.read(home, "ci", now=1001.0).reason == ""


def test_non_empty_cause_after_clear_refreshes_the_sidecar(home):
    # review-8c2d8093285b: the stored empty cause must compare as a cause, not as absent,
    # or a later non-empty cause is mistaken for unchanged and never written.
    store.observe(home, "ci", "GREEN", now=1000.0, source="t", reason="first cause")
    assert store.observe(home, "ci", "GREEN", now=1001.0, source="t", reason="") is False
    assert store.read(home, "ci", now=1002.0).reason == ""
    assert store.observe(home, "ci", "GREEN", now=1003.0, source="t", reason="back again") is False
    assert store.read(home, "ci", now=1004.0).reason == "back again"


def test_silent_source_expires_to_unknown(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    sig = store.read(home, "ci", now=1061.0)
    assert sig.state == UNKNOWN and "expired" in sig.reason


def test_expire_turns_file_unknown_once_and_is_an_edge(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    assert store.expire(home, now=1030.0) == []
    assert store.expire(home, now=1061.0) == ["ci"]
    assert json.loads((home / "signals" / "ci.json").read_text())["state"] == UNKNOWN
    assert store.expire(home, now=1100.0) == []       # already UNKNOWN: no second edge


def test_expire_removes_orphaned_producer_scratch_and_keeps_a_live_one(home):
    signals = home / "signals"
    old = signals / "ci.abc123.detail.tmp"
    live = signals / "ci.def456.detail.tmp"
    kept = signals / "ci.detail"
    for path in (old, live, kept):
        path.write_text("captured")
    now = 100000.0
    os.utime(old, (now - store.SCRATCH_MAX_AGE_S - 1, now - store.SCRATCH_MAX_AGE_S - 1))
    os.utime(live, (now - 60, now - 60))
    store.expire(home, now=now)
    assert not old.exists()                 # no writer can still hold a scratch this old
    assert live.exists()                    # a run inside the longest producer timeout keeps its own
    assert kept.exists()                    # only the scratch suffix is swept
    assert store.expire(home, now=now) == []  # the sweep does not report signal changes


def test_recovery_after_expiry_is_an_edge(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.expire(home, now=1061.0)
    assert store.observe(home, "ci", "GREEN", now=1070.0, source="t") is True


def test_next_expiry_is_earliest_live_deadline(home):
    store.register(home, "psi", max_age=10, subscribers=[])
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.observe(home, "psi", 1, now=1005.0, source="t")
    assert store.next_expiry(home) == 1015.0
    store.expire(home, now=1016.0)
    assert store.next_expiry(home) == 1060.0


def test_corrupt_signal_file_reads_unknown_and_is_preserved(home):
    (home / "signals" / "ci.json").write_text("{not json")
    (home / "signals" / "ci.seen").touch()
    assert store.read(home, "ci", now=1.0).state == UNKNOWN
    assert (home / "signals" / "ci.json").read_text() == "{not json"


def test_observing_a_state_name_is_refused(home):
    # "UNKNOWN" is a state, not a reading: storing it as a successful observation makes an
    # expired signal fresh and OK, which re-arms its expiry and starts its subscriber again
    # (2026-11-10: the health wake drove itself into systemd's start limit this way).
    for reserved in ("OK", "UNKNOWN", "STALE"):
        with pytest.raises(ValueError, match="not a reading"):
            store.observe(home, "ci", reserved, now=1000.0, source="t")
    assert not (home / "signals" / "ci.json").exists()      # nothing was written


def test_a_refused_observation_leaves_an_expired_signal_expired(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.expire(home, now=1061.0)
    with pytest.raises(ValueError):
        store.observe(home, "ci", "UNKNOWN", now=1062.0, source="t")
    assert store.read(home, "ci", now=1062.0).state == UNKNOWN   # still not fresh and OK


def test_observe_unknown_records_the_failure_without_refreshing_freshness(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    seen = home / "signals" / "ci.seen"
    before = seen.stat().st_mtime_ns
    assert store.observe_unknown(home, "ci", now=1100.0, reason="no readable observation", source="t") is True
    assert seen.stat().st_mtime_ns == before          # a failure is not evidence of freshness
    sig = store.read(home, "ci", now=1100.0)
    assert sig.state == UNKNOWN and sig.value is None


def _edges(home):
    path = home / "signals" / "edges.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_each_stored_edge_is_appended_to_history_and_refresh_is_not(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t", event="a")
    store.observe(home, "ci", "GREEN", now=1050.0, source="t", event="a")   # refresh: no edge
    store.observe(home, "ci", "RED", now=1060.0, source="t")
    store.observe_unknown(home, "ci", now=1100.0, reason="no input", source="t")
    edges = _edges(home)
    assert [(e["state"], e["value"], e["at"], e["rev"]) for e in edges] == [
        (OK, "GREEN", 1000.0, 1), (OK, "RED", 1060.0, 2), (UNKNOWN, None, 1100.0, 3)]
    assert edges[0]["event"] == "a" and edges[0]["source"] == "t"

def test_turn_at_is_the_newest_edge_of_the_current_reading_not_the_oldest(home):
    # An older GREEN under the same reading must not win over the newest edge: turn_at
    # kept the first match while scanning backwards and returned 100 here (found
    # 2026-12-11: outer-pane-code's turn read 09:10:43 while its reading was GREEN at
    # 18:02:55, so signal-coverage called a recovered signal ignored for 9 h).
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.observe(home, "ci", "RED", now=1060.0, source="t")
    store.observe_unknown(home, "ci", now=1100.0, reason="no input", source="t")
    # UNKNOWN is not recovery: the RED still opened the run, so its first RED is the turn.
    assert store.turn_at(home, "ci", 1100.0) == 1060.0
    store.observe(home, "ci", "GREEN", now=1200.0, source="t")
    # After recovery the newest GREEN is the turn, not the oldest GREEN of the history.
    assert store.turn_at(home, "ci", 1200.0) == 1200.0


def test_turn_at_of_an_unmeasured_reading_is_the_start_of_its_run(home):
    # A disposition answers the incident, and an UNKNOWN that follows no RED is one run of
    # unmeasured readings, not a new incident at every re-observation (2026-12-12: rssi-motion's
    # 20:04Z answer looked older than its 22:53Z reading, so coverage called a live disposition
    # stale while the producer had simply failed twice).
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.observe_unknown(home, "ci", now=1060.0, reason="no input", source="t")
    store.observe_unknown(home, "ci", now=1120.0, reason="still no input", source="t")
    assert store.turn_at(home, "ci", 1120.0) == 1060.0

def test_turns_at_matches_turn_at_for_each_case(home):
    # Batched form must answer exactly what turn_at answers (yielding.settle's
    # one-pass path, 2026-12-15), including the UNKNOWN-run and recovery turns.
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.observe(home, "ci", "RED", now=1060.0, source="t")
    store.observe_unknown(home, "ci", now=1100.0, reason="no input", source="t")
    got = store.turns_at(home, [("ci", 1100.0), ("ci", 1060.0), ("ghost", 1100.0)])
    assert got["ci"] == store.turn_at(home, "ci", 1100.0) == 1060.0
    assert got["ghost"] == 1100.0  # no history: the stricter observed_at
    assert store.turns_at(home, []) == {}
    assert store.turns_at(home, [("ci", None)]) == {}



def test_named_edges_read_never_matches_a_decoy_or_a_longer_name(home):
    # The edges prefilter looks for quoted names before decoding; the decoded
    # name still decides. A reason quoting `"name": "ci"` and a `ci-foo`
    # edge must not be read as ci edges (yield settle's fast path, 2026-12-16).
    store.register(home, "ci-foo", max_age=60, subscribers=[])
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.observe(home, "ci-foo", "RED", now=1010.0, source="t", reason='saw "name": "ci" here')
    store.observe(home, "ci", "RED", now=1060.0, source="t")
    assert [e["at"] for e in store.history(home, ["ci"])["ci"]] == [1000.0, 1060.0]
    assert store.turn_at(home, "ci", 1060.0) == 1060.0
    assert store.turns_at(home, [("ci", 1060.0)])["ci"] == 1060.0
    assert [e["at"] for e in store.history(home, ["ci-foo"])["ci-foo"]] == [1010.0]

def test_retire_removes_registration_and_files_and_keeps_reason_in_history(home, tmp_path):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    # the caller warns the operator to sync when the retired name was watched
    assert store.retire(home, "ci", now=1100.0, reason="experiment closed") == ["genome"]
    assert "ci" not in store.registry(home)
    assert not (tmp_path / "signals" / "ci.json").exists()
    assert not (tmp_path / "signals" / "ci.seen").exists()
    history = (tmp_path / "signals" / "edges.jsonl").read_text().splitlines()
    last = json.loads(history[-1])
    assert last["name"] == "ci" and last["state"] == "RETIRED" and last["reason"] == "experiment closed"
    with pytest.raises(ValueError):
        store.observe(home, "ci", "GREEN", now=1200.0, source="t")


def test_retire_removes_the_unit_memory_record_not_only_the_reading(home, tmp_path):
    # 2026-12-12: after retiring gardener-weeds, ls still showed gardener-weeds.memory.json,
    # which no command accounts for; a newcomer had to guess whether to delete it.
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    (tmp_path / "signals" / "ci.memory.json").write_text('{"unit": "mishe-producer-ci.service"}')
    store.retire(home, "ci", now=1100.0, reason="experiment closed")
    assert not (tmp_path / "signals" / "ci.memory.json").exists()


def test_retire_keeps_the_reason_as_given(home, tmp_path):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.retire(home, "ci", now=1100.0, reason="  experiment closed\n")
    last = json.loads((tmp_path / "signals" / "edges.jsonl").read_text().splitlines()[-1])
    assert last["reason"] == "  experiment closed\n"


def test_retire_archives_the_failure_incident_so_a_recurrence_starts_fresh(home, tmp_path):
    # 2026-12-10: an orphan failed- producer signal kept its incident (count 1) after the record was retired;
    # a later failure of the same unit must not inherit that history as if it were one continuing incident.
    from mishe_tauftauf.state_files import write_json
    incident = tmp_path / "work" / "incidents" / "failed-mishe-producer-x-service.json"
    write_json(incident, {"unit": "mishe-producer-x.service", "count": 3, "first_seen": 900.0, "last_seen": 1000.0})
    store.register(home, "failed-mishe-producer-x-service", max_age=604800, subscribers=["health"])
    store.retire(home, "failed-mishe-producer-x-service", now=1100.0, reason="stale record")
    assert not incident.exists()
    archived = tmp_path / "work" / "incidents" / "retired" / "failed-mishe-producer-x-service.1100.json"
    assert json.loads(archived.read_text())["count"] == 3          # evidence kept, not deleted


def test_retire_without_an_incident_is_unchanged(home, tmp_path):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    store.retire(home, "ci", now=1100.0, reason="experiment closed")
    assert not (tmp_path / "work" / "incidents").exists()


def test_retire_needs_a_registered_name_and_a_reason(home):
    with pytest.raises(ValueError):
        store.retire(home, "nope", now=1.0, reason="closed")
    with pytest.raises(ValueError):
        store.retire(home, "ci", now=1.0, reason="  ")
    assert "ci" in store.registry(home)


def test_registered_ack_survives_a_refresh_without_one(home):
    store.register(home, "ci", max_age=60, subscribers=["genome"], ack="ack {role}")
    store.register(home, "ci", max_age=60, subscribers=["genome"])
    assert store.registry(home)["ci"]["ack"] == "ack {role}"


def test_registered_reoffer_survives_a_refresh_without_one(home):
    # A check refreshing its own registration does not pass the duty's reoffer; dropping it left
    # every known disposition with no recheck wake (household-mouth, 2026-12-20).
    store.register(home, "ci", max_age=60, subscribers=["genome"], reoffer=3600)
    store.register(home, "ci", max_age=60, subscribers=["genome"])
    assert store.registry(home)["ci"]["reoffer"] == 3600
    store.register(home, "ci", max_age=60, subscribers=["genome"], reoffer=60)
    assert store.registry(home)["ci"]["reoffer"] == 60


def test_registry_memo_never_serves_a_stale_registration(home):
    # A reader (a view frame) calls registry() many times on an unchanged file; a registration
    # made between two calls must be visible to the next one, not hidden by the parse memo.
    assert "ci" in store.registry(home)
    store.register(home, "later", max_age=60, subscribers=["genome"])
    assert "later" in store.registry(home)
    store.retire(home, "later", now=2000.0, reason="closed")
    assert "later" not in store.registry(home)


def test_registration_never_mutates_what_a_reader_already_holds(home):
    # registry() hands out the memo's entries (copying 293 entries per call cost more than
    # parsing did), so the writers must copy: a register() that edited them in place would
    # change a view frame's already-read entry and the next reader's.
    held = store.registry(home)
    subscribers, max_age = list(held["ci"]["subscribers"]), held["ci"]["max_age"]
    store.register(home, "ci", max_age=90, subscribers=["health"])
    store.register(home, "other", max_age=60, subscribers=["genome"])
    assert held["ci"]["subscribers"] == subscribers and held["ci"]["max_age"] == max_age
    assert store.registry(home)["ci"]["max_age"] == 90


def test_registry_memo_sees_a_same_size_replacement_when_mtime_does_not_advance(home):
    # tmpfs timestamps advance in coarse ticks, so two same-size atomic replacements inside
    # one tick can share mtime_ns and size; the new inode must still invalidate the memo.
    held = store.registry(home)
    assert held["ci"]["max_age"] == 60
    path = home / "signals" / "registry.json"
    before = path.stat()
    store.register(home, "ci", max_age=90, subscribers=["health"])
    after = path.stat()
    assert after.st_size == before.st_size and after.st_ino != before.st_ino
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert store.registry(home)["ci"]["max_age"] == 90

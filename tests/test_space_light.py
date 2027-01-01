from __future__ import annotations

import copy
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from mishe_tauftauf import discovery
from mishe_tauftauf import space_text
from mishe_tauftauf.feed import Feed
from tests.tape_binary import pin_tape_binary  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("pin_tape_binary")

NOW = 1791368000.0


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def boundary():
    return {"schema_version": 1, "producer": discovery.SPACE_PRODUCER.copy(),
            "generated_at_utc": stamp(NOW), "nodes": [{
                "node": "note3", "source": discovery.SPACE_SOURCE, "session": "session-a",
                "cursor": 12, "backlog_page_pending": False, "transport": "reachable",
                "last_error": None, "last_poll_utc": stamp(NOW), "last_light_transition": None,
                "light": {"status": "fresh-clock-conditional", "validity_seconds": 30,
                          "units": "lux", "delayed_at_receipt": False,
                          "sequence": 12, "lux": 14.431, "age_ms_at_phone_collection": 169,
                          "phone_sample_epoch_s": NOW - 20, "consumer_receipt_epoch_s": NOW - 2,
                          "phone_sample_utc": "2000-01-01T00:00:00Z",
                          "consumer_receipt_utc": "2000-01-01T00:00:00Z"}}]}


def event_data():
    data = boundary()
    node = data["nodes"][0]
    node["light"].update(sequence=14, lux=31, phone_sample_epoch_s=NOW - 1,
                          consumer_receipt_epoch_s=NOW)
    node["cursor"] = 14
    node["last_light_transition"] = {
        "event_id": "note3:session-a:14", "kind": "measured_light_bucket_transition",
        "source": node["source"], "session": node["session"], "validity_seconds": 30,
        "bucket_from": 3, "bucket_to": 5,
        "from": {"sequence": 13, "lux": 14.431, "phone_sample_epoch_s": NOW - 2,
                 "consumer_receipt_epoch_s": NOW - 1},
        "to": {"sequence": 14, "lux": 31, "phone_sample_epoch_s": NOW - 1,
               "consumer_receipt_epoch_s": NOW}}
    return data




def test_validated_epochs_not_independent_strings_are_visible():
    row = discovery._space_light(boundary(), NOW)
    assert row["current_lux"] == 14.431
    assert "2000-01-01" not in row["sample"]
    assert "fresh-clock-conditional" in row["sample"]
    assert stamp(NOW - 20) in row["sample"]

BOUND = ("phone/host clock skew <=23929ms behind host "
         "(acquisition span 23929-26622ms, n=32 retained); skew/latency split unknown")


def test_reader_carries_publisher_clock_bound_as_opaque_text():
    data = boundary()
    data["nodes"][0]["light"]["status_reason"] = BOUND
    row = discovery._space_light(data, NOW)
    assert row["state"] == "verified"
    assert row["clock_bound"] == BOUND
    assert row["clock_uncertainty"] == "phone/host clock agreement unverified"


def test_reader_treats_unreadable_bound_as_absence_not_zero():
    for bad in (None, "", "   ", 23929, ["skew"]):
        data = boundary()
        data["nodes"][0]["light"]["status_reason"] = bad
        row = discovery._space_light(data, NOW)
        assert row["state"] == "verified"
        assert row["clock_bound"] is None






@pytest.mark.parametrize("validity", [1, 0, -1, None, True, float("nan"), float("inf")])
def test_short_or_invalid_producer_validity_cannot_be_extended(validity):
    data = boundary()
    data["nodes"][0]["light"]["validity_seconds"] = validity
    row = discovery._space_light(data, NOW)
    assert row["state"] == "unknown"
    assert row["current_lux"] is None


def test_core_caps_longer_validity():
    data = boundary()
    data["nodes"][0]["light"]["validity_seconds"] = 300
    data["nodes"][0]["light"]["phone_sample_epoch_s"] = NOW - 45
    data["nodes"][0]["light"]["consumer_receipt_epoch_s"] = NOW - 25
    assert discovery._space_light(data, NOW + 10.001)["state"] == "unknown"


@pytest.mark.parametrize("mutation", [
    lambda d: d.update(nodes=[]),
    lambda d: d["nodes"].append(copy.deepcopy(d["nodes"][0])),
    lambda d: d.update(producer={}),
    lambda d: d["nodes"][0].update(source="http://other/node/note3"),
    lambda d: d["nodes"][0].update(session=None),
    lambda d: d["nodes"][0].update(backlog_page_pending=True),
    lambda d: d["nodes"][0].update(transport="unknown/consumer-not-refreshing"),
    lambda d: d["nodes"][0].update(last_error="failed"),
    lambda d: d["nodes"][0].update(last_poll_utc=stamp(NOW - 31)),
    lambda d: d.update(generated_at_utc=stamp(NOW - 31)),
    lambda d: d["nodes"][0]["light"].update(delayed_at_receipt=True),
    lambda d: d["nodes"][0]["light"].update(units="unknown"),
    lambda d: d["nodes"][0]["light"].update(lux=float("nan")),
    lambda d: d["nodes"][0]["light"].update(sequence=True),
    lambda d: d["nodes"][0].update(cursor=11),
    lambda d: d["nodes"][0]["light"].update(phone_sample_epoch_s=NOW + 1),
    lambda d: d["nodes"][0]["light"].update(age_ms_at_phone_collection=31000),
])
def test_invalid_or_uncovered_evidence_never_reports_current_lux(mutation):
    data = boundary()
    mutation(data)
    row = discovery._space_light(data, NOW)
    assert row["state"] == "unknown"
    assert row["current_lux"] is None
    assert row["event_id"] is None


@pytest.mark.parametrize("mutation, expected", [
    (lambda e: e.update(source="other"), "event-identity-mismatch"),
    (lambda e: e.update(session="other"), "event-identity-mismatch"),
    (lambda e: e.update(event_id="forged"), "event-identity-mismatch"),
    (lambda e: e["from"].update(sequence=14), "event-identity-mismatch"),
    (lambda e: e["to"].update(sequence=15), "event-identity-mismatch"),
    (lambda e: e["from"].update(consumer_receipt_epoch_s=NOW - 31),
     "event-receipt-before-phone"),
    (lambda e: e["to"].update(consumer_receipt_epoch_s=NOW + 1), "event-window-future"),
    (lambda e: e.update(bucket_from=5), "event-bucket-mismatch"),
    (lambda e: e.update(validity_seconds=0.5), "event-phone-span"),
    (lambda e: e["from"].update(consumer_receipt_epoch_s=NOW - 3),
     "event-receipt-before-phone"),
    # The end receipt precedes the start receipt while each endpoint still
    # follows its own phone stamp: the order class, not a negative span.
    (lambda e: (e["from"].update(consumer_receipt_epoch_s=NOW),
                e["to"].update(consumer_receipt_epoch_s=NOW - 1)),
     "event-receipt-order"),
    (lambda e: e.pop("from"), "event-malformed-shape"),
    # Both receipts older than the declared validity, each still behind its own
    # phone stamp: the routine expiry class, the one the corpus actually shows.
    (lambda e: (e["from"].update(phone_sample_epoch_s=NOW - 35,
                                 consumer_receipt_epoch_s=NOW - 31),
                e["to"].update(phone_sample_epoch_s=NOW - 30,
                               consumer_receipt_epoch_s=NOW - 28)),
     "event-window-expired"),
])
def test_bad_history_does_not_invalidate_current_light_or_emit_event(mutation, expected):
    """The refusal names the predicate that failed: routine receipt-window
    expiry must not read like an identity, span, order, clock or bucket
    contradiction."""
    data = event_data()
    mutation(data["nodes"][0]["last_light_transition"])
    row = discovery._space_light(data, NOW)
    assert row["current_lux"] == 31
    assert row["event_id"] is None
    assert row["event_reason"] == expected


def notify(home, current, previous=None, now=NOW):
    with patch("mishe_tauftauf.discovery.time.time", return_value=now):
        discovery._notify_scan(home, {"created": stamp(now), "node": "test",
                                     "observations": [current]},
                               {"observations": [previous]} if previous else None,
                               home / "sample.json")


def test_new_event_not_replayed_by_baseline_session_recovery_or_same_event(tmp_path: Path):
    baseline = discovery._space_light(boundary(), NOW)
    event = discovery._space_light(event_data(), NOW)
    notify(tmp_path, baseline)
    notify(tmp_path, event, baseline)
    assert "historical measured light change" in Feed(tmp_path).entries()[-1].body
    notify(tmp_path, event, event)
    assert len(Feed(tmp_path).entries()) == 2
    # Availability recovery must not replay retained transitions.
    offline = {**event, "state": "unknown", "reason": "transport-not-current"}
    notify(tmp_path, event, offline)
    assert "not a physical transition" in Feed(tmp_path).entries()[-1].body
    restarted = copy.deepcopy(event_data())
    restarted["nodes"][0]["session"] = "session-b"
    restarted["nodes"][0]["last_light_transition"].update(
        session="session-b", event_id="note3:session-b:14")
    notify(tmp_path, discovery._space_light(restarted, NOW), event)
    assert "not a physical transition" in Feed(tmp_path).entries()[-1].body
    # A baseline containing history is a baseline, not an event notification.
    initial = tmp_path / "initial"
    initial.mkdir()
    notify(initial, event)
    assert "Initial baseline" in Feed(initial).entries()[-1].body
    assert "historical measured light change" not in Feed(initial).entries()[-1].body


def test_notification_rechecks_original_expiry(tmp_path: Path):
    data = boundary()
    data["nodes"][0]["light"].update(consumer_receipt_epoch_s=NOW - 25,
                                      phone_sample_epoch_s=NOW - 45)
    row = discovery._space_light(data, NOW)
    expired = discovery._space_light(data, NOW + 10.001)
    notify(tmp_path, expired, row, NOW + 10.001)
    text = Feed(tmp_path).entries()[-1].body
    assert "stale-original-evidence" in text
    assert "14.431lux" not in text


def test_missing_and_corrupt_file_are_unknown(tmp_path: Path):
    assert discovery._space_light_read(tmp_path)["state"] == "unknown"
    (tmp_path / "body").mkdir()
    (tmp_path / "body" / "space.json").write_text("{broken")
    assert discovery._space_light_read(tmp_path)["reason"] == "boundary-absent-or-corrupt"


def test_stale_unknown_names_last_receipt_and_age():
    data = boundary()
    data["nodes"][0]["light"]["status"] = "stale"
    row = discovery._space_light(data, NOW + 7200)
    assert row["state"] == "unknown"
    assert row["reason"] == "light-not-current-or-delayed"
    assert "last-receipt=" in row["sample"] and stamp(NOW - 2) in row["sample"]
    assert "age=2h0m" in row["sample"]


def test_delayed_unknown_names_age():
    data = boundary()
    data["nodes"][0]["light"]["delayed_at_receipt"] = True
    data["nodes"][0]["light"]["acquisition_span_ms"] = 51638
    row = discovery._space_light(data, NOW + 5)
    assert row["reason"] == "light-not-current-or-delayed"
    assert "age=7s" in row["sample"]
    assert "delayed_at_receipt (receipt span 51.6s)" in row["sample"]
    assert "status=" not in row["sample"]
    assert "after subtracting" not in row["sample"]


def test_delayed_span_names_the_producer_clock_offset_it_contains():
    data = boundary()
    node = data["nodes"][0]
    node["light"].update(delayed_at_receipt=True, acquisition_span_ms=53741.1)
    node["clock_domain"] = clock_domain(
        offset_nominal_s=49.726, offset_min_s=49.226, offset_max_s=50.226)
    row = discovery._space_light(data, NOW + 5)
    # The producer's delayed verdict still keeps the reading UNKNOWN; the span
    # text only explains that the measured phone/host offset is most of it.
    assert row["state"] == "unknown"
    assert row["reason"] == "light-not-current-or-delayed"
    assert ("delayed_at_receipt (receipt span 53.7s; 4.0s after subtracting the measured "
            "49.7s host-minus-phone clock offset (range 3.5-4.5s))") in row["sample"]


@pytest.mark.parametrize("clock", [
    None,
    {"version": 2, "status": "ok"},
    lambda: clock_domain(observed_at_epoch_s=NOW - 3600.001),
    lambda: clock_domain(offset_nominal_s=25.3),
    lambda: clock_domain(offset_nominal_s=60.0, offset_min_s=59.0, offset_max_s=61.0),
])
def test_delayed_span_omits_an_unusable_or_negative_clock_offset(clock):
    data = boundary()
    node = data["nodes"][0]
    node["light"].update(delayed_at_receipt=True, acquisition_span_ms=53741.1)
    node["clock_domain"] = clock() if callable(clock) else clock
    row = discovery._space_light(data, NOW + 5)
    assert row["state"] == "unknown"
    assert "delayed_at_receipt (receipt span 53.7s)" in row["sample"]
    assert "after subtracting" not in row["sample"]


def test_stale_unknown_names_status_condition():
    data = boundary()
    data["nodes"][0]["light"]["status"] = "stale"
    row = discovery._space_light(data, NOW + 5)
    assert row["reason"] == "light-not-current-or-delayed"
    assert "producer: status=stale" in row["sample"]
    assert "delayed_at_receipt" not in row["sample"]


def test_expired_fresh_claim_names_age():
    data = boundary()
    row = discovery._space_light(data, NOW + 31)
    assert row["reason"] == "stale-original-evidence"
    assert "last-receipt=" in row["sample"] and stamp(NOW - 2) in row["sample"]


def clock_domain(**overrides):
    value = {"version": 1, "status": "ok", "offset_nominal_s": 24.7,
             "offset_min_s": 24.2, "offset_max_s": 25.2,
             "observed_at_epoch_s": NOW - 10, "validity_seconds": 3600,
             "samples": 3, "source": "tools/clock_offset.py",
             "reason": None, "jump": None}
    value.update(overrides)
    return value


def clock_boundary():
    data = boundary()
    data["nodes"][0]["clock_domain"] = clock_domain()
    data["nodes"].append({"node": "redmi10", "clock_domain": clock_domain(
        status="absent", offset_nominal_s=None, offset_min_s=None, offset_max_s=None,
        observed_at_epoch_s=None, validity_seconds=None, samples=0,
        source=None, reason="no-clock-domain-file")})
    return data


def test_all_node_clock_domains_preserve_absence_and_gate_stale_or_inconsistent():
    data = clock_boundary()
    rows = discovery._space_clock_domains(data, NOW)
    assert [row["id"] for row in rows] == [
        "sense.space.clock-domain.note3", "sense.space.clock-domain.redmi10"]
    assert rows[0]["state"] == "verified"
    assert "bounds=[+24.200,+25.200]s" in rows[0]["sample"]
    assert rows[1]["state"] == "unknown"
    assert rows[1]["reason"] == "no-clock-domain-file"

    data["nodes"][0]["clock_domain"]["observed_at_epoch_s"] = NOW - 3600.001
    assert discovery._space_clock_domains(data, NOW)[0]["reason"] == "clock-domain-expired"
    data["nodes"][0]["clock_domain"] = clock_domain(offset_nominal_s=25.3)
    assert discovery._space_clock_domains(data, NOW)[0]["reason"] == \
        "inconsistent-clock-domain-interval"


def test_all_node_clock_domain_malformed_or_missing_boundary_is_unknown():
    data = clock_boundary()
    data["nodes"][0]["clock_domain"]["samples"] = True
    assert discovery._space_clock_domains(data, NOW)[0]["reason"] == \
        "malformed-clock-domain"
    data["nodes"] = [data["nodes"][0]]
    assert discovery._space_clock_domains(data, NOW)[1]["reason"] == \
        "missing-or-duplicate-node"


def test_clock_domain_decoder_rejects_non_integer_version():
    assert space_text.decode_clock_domain(clock_domain(version=True)) is None


def test_oversized_clock_number_stays_unknown():
    data = clock_boundary()
    data["nodes"][0]["clock_domain"]["offset_nominal_s"] = 10 ** 1000
    row = discovery._space_clock_domains(data, NOW)[0]
    assert row["state"] == "unknown"


def test_clock_domain_reader_includes_additional_nodes():
    data = clock_boundary()
    data["nodes"].append({"node": "tablet", "clock_domain": clock_domain()})
    rows = discovery._space_clock_domains(data, NOW)
    assert rows[-1]["id"] == "sense.space.clock-domain.tablet"
    assert rows[-1]["state"] == "verified"




def test_space_boundary_decoder_rejects_unusable_node_identity():
    text = json.dumps({"schema_version": 1, "producer": discovery.SPACE_PRODUCER,
                       "nodes": [{"node": "bad node"}]})
    assert space_text.decode_space_boundary(text) is None

def test_unknown_without_valid_receipt_epoch_omits_age():
    data = boundary()
    data["nodes"][0]["light"].update(status="stale", consumer_receipt_epoch_s=None)
    row = discovery._space_light(data, NOW + 5)
    assert row["reason"] == "light-not-current-or-delayed"
    assert "last-receipt=" not in row["sample"]


def test_published_sample_without_lux_names_a_null_gap_not_a_corrupt_file():
    data = boundary()
    data["nodes"][0]["light"]["lux"] = None
    row = discovery._space_light(data, NOW)
    assert row["state"] == "unknown"
    assert row["reason"] == "light-null-gap"
    assert row["current_lux"] is None
    assert "last-receipt=" in row["sample"] and stamp(NOW - 2) in row["sample"]
    assert row["sample"].startswith("Note3 light UNKNOWN: light-null-gap")

def test_phone_clock_behind_host_does_not_trigger_false_stale():
    """Phone stamp runs behind host; skew <= 23.929s (producer retained-window min
    span, n=32, 2026-10-13; DM 34981's own spans: min 25.27s, n=75).

    A sample whose phone epoch is 28s behind the host but whose receipt
    arrived 2s ago is fresh: the host received it 2s ago. The old code
    checked ``now - phone`` against validity and reported false staleness
    on a healthy feed. The fix checks ``now - receipt`` instead.
    """
    data = boundary()
    data["nodes"][0]["light"]["phone_sample_epoch_s"] = NOW - 28
    data["nodes"][0]["light"]["consumer_receipt_epoch_s"] = NOW - 2
    # 3 seconds after the boundary was generated: phone age = 31s (over 30s
    # cap), receipt age = 5s (well under). Must read verified.
    row = discovery._space_light(data, NOW + 3)
    assert row["state"] == "verified"
    assert row["reason"] == "fresh-clock-conditional"
    assert row["current_lux"] == 14.431

def test_span_exceeding_validity_still_verifies_with_clock_bound():
    """Span (receipt - phone = latency + skew) exceeding the validity cap is not
    malformed evidence: skew is measured at ~25.5s and can grow, so a span-based
    bound would reject healthy samples. Staleness is checked against the receipt
    (host-side arrival) separately. A skew-behind phone clock must produce a
    clock verdict (clock_bound set), not malformed-boundary.
    """
    data = boundary()
    data["nodes"][0]["light"]["phone_sample_epoch_s"] = NOW - 40
    data["nodes"][0]["light"]["consumer_receipt_epoch_s"] = NOW - 2
    data["nodes"][0]["light"]["status_reason"] = "clock-skew-behind-host"
    row = discovery._space_light(data, NOW)
    assert row["state"] == "verified"
    assert row["reason"] == "fresh-clock-conditional"
    assert row["clock_bound"] == "clock-skew-behind-host"
    assert row["current_lux"] == 14.431


def test_event_with_skew_behind_phone_clock_still_verifies():
    """Event branch: phone stamps far behind host (now - phone > event_validity)
    but receipts fresh (now - receipt <= event_validity). The event window check
    uses receipt referent (host-side arrival), not phone stamps. A skew-behind
    phone clock must not refuse the transition.
    """
    data = event_data()
    event = data["nodes"][0]["last_light_transition"]
    event["from"]["phone_sample_epoch_s"] = NOW - 40
    event["to"]["phone_sample_epoch_s"] = NOW - 39
    event["from"]["consumer_receipt_epoch_s"] = NOW - 2
    event["to"]["consumer_receipt_epoch_s"] = NOW - 1
    row = discovery._space_light(data, NOW)
    assert row["state"] == "verified"
    assert row["event_id"] == "note3:session-a:14"
    assert row.get("event_reason") is None


def test_null_lux_gap_outranks_the_delayed_status_flag():
    data = boundary()
    data["nodes"][0]["light"].update(lux=None, status="stale", delayed_at_receipt=True)
    row = discovery._space_light(data, NOW)
    # A value the source published as absent is a coverage gap; naming it beats
    # letting the sample-age flag describe it, so a dropout reads as itself.
    assert row["reason"] == "light-null-gap"


def null_gap_fixture(home: Path, record: dict | None) -> Path:
    """A site whose boundary publishes a null lux sample under the reader."""
    data = boundary()
    data["nodes"][0]["light"].update(lux=None, status="stale")
    (home / "body").mkdir(parents=True, exist_ok=True)
    (home / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    if record is not None:
        (home / "discovery").mkdir(parents=True, exist_ok=True)
        (home / "discovery" / "space-light-stream.json").write_text(
            json.dumps(record), encoding="utf-8")
    return home


def null_record(**overrides) -> dict:
    record = {"session": "session-a", "cursor": 12, "sequence": 12,
              "reason": "light-null-gap", "read_epoch_s": time.time() - 120}
    record.update(overrides)
    return record


def test_null_sample_persisting_across_reads_is_named_a_frozen_stream(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    row = discovery._space_light_read(tmp_path)
    # Same session, cursor and sequence across reads long enough that a
    # seconds-wide dropout would have resolved: the producer stopped publishing.
    assert row["reason"] == "light-stream-frozen"
    assert row["sample"].startswith("Note3 light UNKNOWN: light-stream-frozen")
    # The gap's age detail survives the rename; a freeze still says how stale.
    assert "last-receipt=" in row["sample"] and "age=" in row["sample"]


def test_null_sample_first_seen_stays_a_single_read_gap(tmp_path):
    null_gap_fixture(tmp_path, None)
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-null-gap"
    # The observation is retained so the next read can judge the duration class.
    kept = json.loads((tmp_path / "discovery" / "space-light-stream.json").read_text())
    assert kept["reason"] == "light-null-gap" and kept["cursor"] == 12


def test_cursor_only_advance_keeps_one_null_streak(tmp_path):
    """The node cursor advances on any delivered record — a partial batch or a
    preserved malformed line — so it cannot tell a live light channel from a
    stopped one. A cursor-only advance with the light sequence unmoving must not
    re-arm the streak's origin."""
    record = null_record(cursor=11)
    null_gap_fixture(tmp_path, record)
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-stream-frozen"
    kept = json.loads((tmp_path / "discovery" / "space-light-stream.json").read_text())
    assert kept["read_epoch_s"] == record["read_epoch_s"]


def test_cursor_only_advance_between_reads_routes_one_onset(tmp_path):
    """Live defect (wake 39349): two preserved malformed lines advanced the node
    cursor 265954 -> 265956 with the light sequence unmoved, and one continuous
    freeze was named twice — two history lines, two routes. The streak identity
    is the light channel's, so the cursor-only advance must not re-arm the
    onset."""
    null_gap_fixture(tmp_path, None)
    assert discovery._space_light_read(tmp_path)["reason"] == "light-null-gap"
    record = json.loads((tmp_path / "discovery" / "space-light-stream.json").read_text())
    data = json.loads((tmp_path / "body" / "space.json").read_text())
    data["nodes"][0]["cursor"] = record["cursor"] + 2
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    aged = dict(record, read_epoch_s=time.time() - discovery.SPACE_FROZEN_MIN_SECONDS - 1)
    (tmp_path / "discovery" / "space-light-stream.json").write_text(
        json.dumps(aged), encoding="utf-8")
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    assert len(freeze_history(tmp_path)) == 1
    assert len(freeze_dms(tmp_path)) == 1


def test_new_absent_sample_between_reads_stays_a_dropout(tmp_path):
    null_gap_fixture(tmp_path, null_record(sequence=11))
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-null-gap"


def test_recent_previous_null_observation_does_not_name_a_freeze(tmp_path):
    null_gap_fixture(tmp_path, null_record(read_epoch_s=time.time() - 5))
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-null-gap"


def test_session_change_drops_the_duration_class(tmp_path):
    null_gap_fixture(tmp_path, null_record(session="session-other"))
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-null-gap"


def test_unreadable_retention_is_not_a_freeze(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    (tmp_path / "discovery" / "space-light-stream.json").write_text("{not json")
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-null-gap"


def declare_node_state(home: Path, **verdict) -> None:
    """Attach the producer's node-state verdict to the published boundary."""
    path = home / "body" / "space.json"
    data = json.loads(path.read_text())
    node_state = {"status": "ok", "mode": "ON_COLLECT_ONLY", "desired_on": True,
                  "collect_only": True, "observed_at_epoch_s": time.time() - 20,
                  "age_s": 20.0, "reason": None, "reasons": []}
    node_state.update(verdict)
    data["nodes"][0]["node_state"] = node_state
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("mode,expected", [
    ("ON_COLLECT_ONLY", "collect-only"),
    ("ON_NOT_RUNNING", "producer-not-running"),
    ("OFF", "producer-off"),
    ("ON_SENDING", None),
    ("UNKNOWN", None),
])
def test_decode_node_state_names_only_declared_not_sending_modes(mode, expected):
    assert space_text.decode_node_state({"status": "ok", "mode": mode}) == expected


@pytest.mark.parametrize("value", [
    None,
    [],
    "ON_COLLECT_ONLY",
    {"mode": "ON_COLLECT_ONLY"},
    {"status": "stale", "mode": "ON_COLLECT_ONLY"},
    {"status": "absent", "mode": "ON_COLLECT_ONLY"},
    {"status": "ok", "mode": None},
    {"status": "ok", "mode": ["ON_COLLECT_ONLY"]},
])
def test_decode_node_state_declares_nothing_without_a_fresh_verdict(value):
    """Absent, stale and malformed verdicts declare nothing: a reader that
    cannot read a declaration must keep its own name for the absent channel."""
    assert space_text.decode_node_state(value) is None


def test_producer_declared_collect_only_names_the_configured_silence(tmp_path):
    """A producer that declares it is deliberately not delivering is a
    configured silence, not a frozen light channel. The retained streak is old
    enough to name a freeze, so only the declaration can produce this reason."""
    null_gap_fixture(tmp_path, null_record())
    declare_node_state(tmp_path)
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "collect-only"
    assert row["sample"].startswith("Note3 light UNKNOWN: collect-only")
    # The declaration explains the silence, so nothing is named a freeze and no
    # onset is recorded or routed.
    assert not (tmp_path / "discovery" / "space-light-freeze.json").exists()
    assert freeze_history(tmp_path) == [] and freeze_dms(tmp_path) == []


def test_unreadable_node_state_declaration_keeps_the_freeze_name(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    declare_node_state(tmp_path, status="stale")
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-stream-frozen"


def test_sending_producer_with_absent_light_stays_a_frozen_light_stream(tmp_path):
    """A producer that declares ON_SENDING while the light sequence is unmoved
    is the case the duration class is for: the light channel itself stopped."""
    null_gap_fixture(tmp_path, null_record())
    declare_node_state(tmp_path, mode="ON_SENDING", collect_only=False)
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-stream-frozen"




def null_gap_now(home: Path) -> dict:
    """A site publishing a null lux sample now, plus the reader's first row.

    The notification re-read compares against the reader's own clock, so its
    boundary carries current timestamps rather than the shared fixture's.
    """
    data = boundary()
    now = time.time()
    data["generated_at_utc"] = stamp(now)
    data["nodes"][0]["last_poll_utc"] = stamp(now)
    data["nodes"][0]["light"].update(lux=None, status="stale",
                                     phone_sample_epoch_s=now - 20,
                                     consumer_receipt_epoch_s=now - 2)
    (home / "body").mkdir(parents=True, exist_ok=True)
    (home / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    return discovery._space_light_read(home)


def retain_null_streak(record_path: Path, **overrides) -> str:
    """Rewrite the retained null observation and return the stored bytes."""
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record.update(overrides)
    stored = json.dumps(record)
    record_path.write_text(stored, encoding="utf-8")
    return stored


def unknown_reading_line(body: str) -> str:
    """The feed line that carries the non-verified readings' samples."""
    return next(line for line in body.splitlines()
                if line.startswith("Unknown readings:"))


def test_notification_recheck_names_a_sustained_freeze(tmp_path):
    """The notification re-read is the second consumer of the duration class.
    It names a freeze, and it never renews the streak's origin: scan() notifies
    every few seconds, so a write here would hold the measured interval below
    the freeze threshold for the whole life of the stream."""
    row = null_gap_now(tmp_path)
    assert row["reason"] == "light-null-gap"
    record_path = tmp_path / "discovery" / "space-light-stream.json"
    stored = retain_null_streak(
        record_path, read_epoch_s=time.time() - discovery.SPACE_FROZEN_MIN_SECONDS - 1)
    notify(tmp_path, row, row, now=time.time())
    line = unknown_reading_line(Feed(tmp_path).entries()[-1].body)
    assert "light-stream-frozen" in line
    assert "light-null-gap" not in line
    # A freeze still says how old the gap is.
    assert "last-receipt=" in line and "age=" in line
    assert record_path.read_text(encoding="utf-8") == stored


def test_notification_recheck_names_a_cursor_only_advance_a_freeze(tmp_path):
    """A cursor-only advance with the light sequence unmoved names a freeze
    through the notification re-read as well, and does not re-arm the
    streak's origin."""
    row = null_gap_now(tmp_path)
    record_path = tmp_path / "discovery" / "space-light-stream.json"
    stored = retain_null_streak(
        record_path, read_epoch_s=time.time() - discovery.SPACE_FROZEN_MIN_SECONDS - 1)
    data = json.loads((tmp_path / "body" / "space.json").read_text())
    data["nodes"][0]["cursor"] = data["nodes"][0]["cursor"] + 2
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    notify(tmp_path, row, row, now=time.time())
    line = unknown_reading_line(Feed(tmp_path).entries()[-1].body)
    assert "light-stream-frozen" in line
    assert "light-null-gap" not in line
    assert record_path.read_text(encoding="utf-8") == stored


def test_gap_to_freeze_reports_a_duration_class_change(tmp_path):
    """The same absent coverage judged for longer is a duration class, not a
    light change and not an availability baseline."""
    row = null_gap_now(tmp_path)
    retain_null_streak(tmp_path / "discovery" / "space-light-stream.json",
                       read_epoch_s=time.time() - discovery.SPACE_FROZEN_MIN_SECONDS - 1)
    notify(tmp_path, row, row, now=time.time())
    assert ("sense.space.light gap duration class light-null-gap -> "
            "light-stream-frozen") in Feed(tmp_path).entries()[-1].body


def test_freeze_to_gap_reports_a_duration_class_change(tmp_path):
    """A resuming stream that still publishes no value narrows the duration
    class instead of shifting the baseline."""
    row = null_gap_now(tmp_path)
    frozen = {**row, "reason": "light-stream-frozen",
              "sample": "Note3 light UNKNOWN: light-stream-frozen last-phone=x age=1h31m"}
    notify(tmp_path, row, frozen, now=time.time())
    assert ("sense.space.light gap duration class light-stream-frozen -> "
            "light-null-gap") in Feed(tmp_path).entries()[-1].body


def test_declared_silence_is_not_reported_as_a_physical_transition(tmp_path):
    """A producer that starts declaring collect-only explains the same absent
    coverage; it is a baseline shift, never a light transition and never a
    duration class."""
    row = null_gap_now(tmp_path)
    declared = {**row, "reason": "collect-only",
                "sample": "Note3 light UNKNOWN: collect-only last-phone=x age=1h31m"}
    notify(tmp_path, row, declared, now=time.time())
    body = Feed(tmp_path).entries()[-1].body
    assert "sense.space.light availability/provenance baseline" in body
    assert "gap duration class" not in body


def freeze_record(home: Path) -> dict:
    """The reader's own freeze onset record."""
    return json.loads((home / "discovery" / "space-light-freeze.json").read_text())


def freeze_dms(home: Path) -> list:
    """The addressed onset events the reader routed for this site."""
    return [entry for entry in Feed(home).entries()
            if entry.source == "discover"
            and entry.body.splitlines()[0] == "[dm] to=research-methods"]


def freeze_history(home: Path) -> list[dict]:
    """The retained append-only onset log."""
    path = home / "discovery" / "space-light-freeze-history.jsonl"
    return space_text.decode_stream_log(
        path.read_text() if path.exists() else "")


def test_first_freeze_naming_records_the_onset_and_routes_one_event(tmp_path):
    record = null_record()
    null_gap_fixture(tmp_path, record)
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-stream-frozen"
    onset = freeze_record(tmp_path)
    assert onset["class"] == "light-stream-frozen"
    assert (onset["session"], onset["cursor"], onset["sequence"]) == ("session-a", 12, 12)
    # The onset is the streak's first read, retained before the freeze was named.
    assert onset["onset_epoch_s"] == record["read_epoch_s"]
    assert onset["named_epoch_s"] > onset["onset_epoch_s"]
    assert onset["last_read_epoch_s"] == onset["named_epoch_s"]
    assert "last-receipt=" in onset["age_token"] and "age=" in onset["age_token"]
    events = freeze_dms(tmp_path)
    assert len(events) == 1
    assert "light-stream-frozen onset" in events[0].body
    assert onset["age_token"] in events[0].body
    assert f"session={onset['session']}" in events[0].body


def write_queue_log(home: Path, rows: list[tuple[int, float, float]]) -> None:
    """A body-app queue log beside the boundary's resolved target."""
    queue = (home / "body" / "space.json").resolve().parent / "queues"
    queue.mkdir(parents=True, exist_ok=True)
    (queue / "note3.observations.log").write_text("".join(
        f"{sequence} {epoch:.0f} light lux={lux:g} accuracy=3\n"
        for sequence, epoch, lux in rows), encoding="utf-8")


def test_freeze_event_says_the_phone_stopped_when_the_queue_ends_at_the_delivered_sample(tmp_path):
    """The queue's newest light row is the delivered sample: the phone stopped."""
    delivered = NOW - 20
    null_gap_fixture(tmp_path, null_record())
    write_queue_log(tmp_path, [(11, delivered - 5, 0.0), (12, delivered, 0.0)])
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    body = freeze_dms(tmp_path)[0].body
    assert "-> measurement-stopped" in body
    assert f"newest-queued={discovery._space_stamp(delivered)}" in body


def test_freeze_event_says_delivery_stopped_when_the_queue_runs_ahead(tmp_path):
    """Samples past the delivered one are in the queue but not in the boundary."""
    delivered = NOW - 20
    null_gap_fixture(tmp_path, null_record())
    write_queue_log(tmp_path, [(12, delivered, 0.0),
                               (18, delivered + discovery.SPACE_LIGHT_PROBE_AHEAD_S + 5, 0.0)])
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    assert "-> delivery-stopped" in freeze_dms(tmp_path)[0].body


def test_freeze_event_names_an_absent_queue_log_instead_of_guessing(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    assert "queue-log-absent-or-no-light-rows" in freeze_dms(tmp_path)[0].body


def test_streak_namings_route_once_and_advance_the_last_read(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    first = freeze_record(tmp_path)
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    second = freeze_record(tmp_path)
    assert len(freeze_dms(tmp_path)) == 1
    assert second["onset_epoch_s"] == first["onset_epoch_s"]
    assert second["named_epoch_s"] == first["named_epoch_s"]
    assert second["last_read_epoch_s"] > first["last_read_epoch_s"]
    # The notification re-read names the same streak and still routes once.
    row = null_gap_now(tmp_path)
    notify(tmp_path, row, row, now=time.time())
    assert len(freeze_dms(tmp_path)) == 1
    assert freeze_record(tmp_path)["last_read_epoch_s"] >= second["last_read_epoch_s"]


def test_second_freeze_streak_re_arms_the_onset_route(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    first = freeze_record(tmp_path)
    # A later stoppage advances the stream identity: a new streak, not a longer one.
    data = json.loads((tmp_path / "body" / "space.json").read_text())
    data["nodes"][0]["light"]["sequence"] = 13
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    retain_null_streak(tmp_path / "discovery" / "space-light-stream.json",
                       sequence=13,
                       read_epoch_s=time.time() - discovery.SPACE_FROZEN_MIN_SECONDS - 1)
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    second = freeze_record(tmp_path)
    assert second["sequence"] == 13
    assert second["onset_epoch_s"] > first["onset_epoch_s"]
    assert len(freeze_dms(tmp_path)) == 2


def test_freeze_history_retains_every_onset_event(tmp_path):
    """The onset record is written in place, so naming a second streak replaces
    the first event's bytes. The append-only log keeps both onsets: each line is
    the onset record at its naming, and a replacing entry names the superseded
    record's last read so the earlier span survives its own record's removal."""
    null_gap_fixture(tmp_path, null_record())
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    first = freeze_record(tmp_path)
    first_last_read = first["last_read_epoch_s"]
    assert freeze_history(tmp_path) == [
        {"class": "light-stream-frozen", "session": "session-a", "cursor": 12,
         "sequence": 12, "onset_epoch_s": first["onset_epoch_s"],
         "named_epoch_s": first["named_epoch_s"],
         "last_read_epoch_s": first_last_read, "age_token": first["age_token"]}]
    data = json.loads((tmp_path / "body" / "space.json").read_text())
    data["nodes"][0]["light"]["sequence"] = 13
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    retain_null_streak(tmp_path / "discovery" / "space-light-stream.json",
                       sequence=13,
                       read_epoch_s=time.time() - discovery.SPACE_FROZEN_MIN_SECONDS - 1)
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    second = freeze_record(tmp_path)
    history = freeze_history(tmp_path)
    assert len(history) == 2
    # The overwritten record no longer names the first event; the log does.
    assert history[0]["sequence"] == 12
    assert history[1]["sequence"] == 13
    assert history[1]["onset_epoch_s"] == second["onset_epoch_s"]
    assert history[1]["superseded_last_read_epoch_s"] == first_last_read
    assert len(freeze_dms(tmp_path)) == 2


def test_freeze_history_holds_one_line_per_streak(tmp_path):
    """A continuing streak is named on every read; the log records the onset
    once, so a long streak cannot grow an entry per render."""
    null_gap_fixture(tmp_path, null_record())
    for _ in range(3):
        assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    history = freeze_history(tmp_path)
    assert len(history) == 1
    assert len(freeze_dms(tmp_path)) == 1
    # A re-naming advances the record's last read without a second entry.
    row = null_gap_now(tmp_path)
    notify(tmp_path, row, row, now=time.time())
    assert len(freeze_history(tmp_path)) == 1
    assert freeze_record(tmp_path)["last_read_epoch_s"] >= history[0]["last_read_epoch_s"]


def test_freeze_log_append_failure_keeps_the_reading_and_the_record(tmp_path):
    """The log is audit evidence, not a reading input: a filesystem that refuses
    the append still leaves the onset record, the reading and the route."""
    null_gap_fixture(tmp_path, null_record())
    real_open = Path.open

    def refuse_append(self, *args, **kwargs):
        if args and args[0] == "a":
            raise OSError("read-only directory")
        return real_open(self, *args, **kwargs)

    with patch.object(Path, "open", refuse_append):
        row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-stream-frozen"
    assert freeze_record(tmp_path)["session"] == "session-a"
    assert not (tmp_path / "discovery" / "space-light-freeze-history.jsonl").exists()
    assert len(freeze_dms(tmp_path)) == 1


def test_stream_log_decode_skips_unreadable_lines():
    """One torn line hides only that line; a log's value is the events it holds."""
    text = ('{"class": "light-stream-frozen", "sequence": 12}\n'
            "{not json\n"
            '"a string, not a record"\n'
            '{"class": "light-stream-frozen", "sequence": 13}\n')
    assert space_text.decode_stream_log(text) == [
        {"class": "light-stream-frozen", "sequence": 12},
        {"class": "light-stream-frozen", "sequence": 13}]
    assert space_text.decode_stream_log("") == []


def test_onset_record_still_routes_and_rewrites_when_history_absent(tmp_path):
    """A site that carried the record but never the log — every pre-log streak —
    gains the log at the next onset without re-routing the open streak."""
    null_gap_fixture(tmp_path, null_record())
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    open_record = freeze_record(tmp_path)
    history = tmp_path / "discovery" / "space-light-freeze-history.jsonl"
    history.unlink()
    row = null_gap_now(tmp_path)
    notify(tmp_path, row, row, now=time.time())
    assert not history.exists()
    assert len(freeze_dms(tmp_path)) == 1
    data = json.loads((tmp_path / "body" / "space.json").read_text())
    data["nodes"][0]["light"]["sequence"] = 14
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    retain_null_streak(tmp_path / "discovery" / "space-light-stream.json",
                       sequence=14,
                       read_epoch_s=time.time() - discovery.SPACE_FROZEN_MIN_SECONDS - 1)
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    entries = freeze_history(tmp_path)
    assert len(entries) == 1
    assert entries[0]["sequence"] == 14
    assert entries[0]["superseded_last_read_epoch_s"] >= open_record["last_read_epoch_s"]
    assert len(freeze_dms(tmp_path)) == 2


def test_unreadable_onset_record_routes_as_a_first_onset(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    (tmp_path / "discovery" / "space-light-freeze.json").write_text("{not json",
                                                                    encoding="utf-8")
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-stream-frozen"
    assert freeze_record(tmp_path)["session"] == "session-a"
    assert len(freeze_dms(tmp_path)) == 1


def test_onset_record_write_failure_keeps_the_reading_and_routes_nothing(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    with patch("mishe_tauftauf.discovery.os.replace", side_effect=OSError("read-only")):
        row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-stream-frozen"
    assert not (tmp_path / "discovery" / "space-light-freeze.json").exists()
    assert freeze_dms(tmp_path) == []


def test_onset_routing_failure_keeps_the_record_and_the_reading(tmp_path):
    null_gap_fixture(tmp_path, null_record())
    with patch("mishe_tauftauf.wall.message", side_effect=ValueError("feed closed")):
        row = discovery._space_light_read(tmp_path)
    # The record is written before the route, so a routing failure leaves the
    # onset as local evidence while the reading itself keeps naming the freeze.
    assert row["reason"] == "light-stream-frozen"
    assert freeze_record(tmp_path)["class"] == "light-stream-frozen"
    assert freeze_record(tmp_path)["named_epoch_s"] > 0
    assert freeze_dms(tmp_path) == []


def test_readable_non_freeze_record_does_not_suppress_the_onset_route(tmp_path):
    """A decoded dict carrying the identity but not the freeze class — the
    retention record's shape — is not a live onset for the streak."""
    null_gap_fixture(tmp_path, null_record())
    (tmp_path / "discovery" / "space-light-freeze.json").write_text(json.dumps(
        {"session": "session-a", "cursor": 12, "sequence": 12,
         "reason": "light-null-gap", "read_epoch_s": time.time() - 500}),
        encoding="utf-8")
    assert discovery._space_light_read(tmp_path)["reason"] == "light-stream-frozen"
    assert freeze_record(tmp_path)["class"] == "light-stream-frozen"
    assert len(freeze_dms(tmp_path)) == 1


def test_non_int_sequence_freeze_still_records_and_routes(tmp_path):
    """The retention rule compares sequences with plain equality, so a JSON
    number sequence must still record and route, not silently drop."""
    null_gap_fixture(tmp_path, null_record(sequence=12.0))
    data = json.loads((tmp_path / "body" / "space.json").read_text())
    data["nodes"][0]["light"]["sequence"] = 12.0
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    row = discovery._space_light_read(tmp_path)
    assert row["reason"] == "light-stream-frozen"
    assert freeze_record(tmp_path)["sequence"] == 12.0
    assert len(freeze_dms(tmp_path)) == 1




@pytest.fixture
def current_endpoint(monkeypatch):
    """A recent clock endpoint so the pane's freshness gate passes."""
    current = {"clock": "CLOCK_BOOTTIME", "bounds_ns": [20_000_000_000, 20_000_000_100],
               "boot_id": "12345678-1234-5678-1234-567812345678",
               "time_namespace": "time:[4026531834]",
               "offsets": {"monotonic": [0, 0], "boottime": [0, 0]},
               "utc_ns": 1_700_000_000_000_000_000}
    monkeypatch.setattr("mishe_tauftauf.seed_culture_views.scan_freshness.endpoint",
                        lambda: current)
    return current


def _write_scan(home: Path, observations: list[dict]) -> None:
    """Publish one recent snapshot and its succeeded attempt record."""
    snapshot = {"created": "2099-01-01T00:00:00Z", "scan_id": "sample-1", "node": "node",
                "observations": observations,
                "acquisition": {"start": _endpoint(10_000_000_000, 10_000_000_100),
                                "end": _endpoint(11_000_000_000, 11_000_000_100,
                                                 1_700_000_001_000_000_000)}}
    directory = home / "discovery"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "latest.json").write_text(json.dumps(snapshot), encoding="utf-8")
    (directory / "attempt.json").write_text(json.dumps(
        {"status": "succeeded", "stage": "notification", "scan_id": "sample-1",
         "created": "2023-11-14T22:13:20Z", "artifact": "sample-1.json"}), encoding="utf-8")


def _endpoint(first: int, last: int, utc_ns: int = 1_700_000_000_000_000_000) -> dict:
    return {"clock": "CLOCK_BOOTTIME", "bounds_ns": [first, last],
            "boot_id": "12345678-1234-5678-1234-567812345678",
            "time_namespace": "time:[4026531834]",
            "offsets": {"monotonic": [0, 0], "boottime": [0, 0]}, "utc_ns": utc_ns}






def _live_boundary(tmp_path: Path, event: dict | None) -> Path:
    """A site boundary whose light sample is fresh at render time, with an
    optional publisher transition, so the pane's event branch re-derives."""
    now = time.time()
    data = boundary() if event is None else event_data()
    data["generated_at_utc"] = stamp(now)
    node = data["nodes"][0]
    node["last_poll_utc"] = stamp(now)
    node["light"].update(phone_sample_epoch_s=now - 20, consumer_receipt_epoch_s=now - 2)
    (tmp_path / "body").mkdir(parents=True, exist_ok=True)
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    return tmp_path




def _transition_site(tmp_path: Path) -> Path:
    now = time.time()
    data = event_data()
    data["generated_at_utc"] = stamp(now)
    node = data["nodes"][0]
    node["last_poll_utc"] = stamp(now)
    node["light"].update(phone_sample_epoch_s=now - 1, consumer_receipt_epoch_s=now)
    transition = node["last_light_transition"]
    transition["from"].update(phone_sample_epoch_s=now - 2,
                              consumer_receipt_epoch_s=now - 1)
    transition["to"].update(phone_sample_epoch_s=now - 1, consumer_receipt_epoch_s=now)
    # A time-independent refusal: the declared bucket no longer matches the
    # endpoints' own lux, so the rejection does not depend on the render now.
    transition["bucket_from"] = 5
    (tmp_path / "body").mkdir(parents=True, exist_ok=True)
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    _write_scan(tmp_path, [])
    return tmp_path





def test_fresh_sample_is_not_retained_as_a_null_observation(tmp_path):
    data = boundary()
    now = time.time()
    data["generated_at_utc"] = stamp(now)
    data["nodes"][0]["last_poll_utc"] = stamp(now)
    data["nodes"][0]["light"].update(phone_sample_epoch_s=now - 20,
                                     consumer_receipt_epoch_s=now - 2)
    (tmp_path / "body").mkdir(parents=True, exist_ok=True)
    (tmp_path / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")
    row = discovery._space_light_read(tmp_path)
    assert row["state"] == "verified"
    assert not (tmp_path / "discovery" / "space-light-stream.json").exists()


def _sampler_home(tmp_path: Path, wall_ts, light=None) -> Path:
    folder = tmp_path / "spatial" / "work" / "household"
    folder.mkdir(parents=True)
    row = {"wall_ts": wall_ts, "sensors": {"light": light or {
        "status": "ok", "age_s": 0.1, "values": [0.0, 2300.0, 0.0]}}}
    (folder / "note3_samples_run_unit.jsonl").write_text(
        json.dumps({"wall_ts": 1.0}) + "\n" + json.dumps(row) + "\n")
    return tmp_path


def test_adb_sampler_fresh_row_in_band_is_calibrated_lux(tmp_path: Path):
    home = _sampler_home(tmp_path, NOW - 5,
                         light={"status": "ok", "values": [3.2, 2300.0, 0.0]})
    row = discovery._note3_adb_sampler_read(home, now=NOW)
    assert row["id"] == "sense.space.light.adb-sampler"
    assert row["state"] == "verified"
    assert row["reason"] == "ch0-calibrated-lux-0-14"
    assert row["current_lux"] == 3.2
    assert row["lux_error_bound"] == 0.2
    assert row["expires_epoch_s"] == NOW - 5 + discovery.NOTE3_SAMPLER_FRESH_S
    assert "3.2lux" in row["sample"] and "[3.2,2300,0]" in row["sample"]


def test_adb_sampler_band_edges_and_above_band(tmp_path: Path):
    dark = _sampler_home(tmp_path / "dark", NOW - 5)
    row = discovery._note3_adb_sampler_read(dark, now=NOW)
    assert row["state"] == "verified" and row["current_lux"] == 0.0
    edge = _sampler_home(tmp_path / "edge", NOW - 5,
                         light={"status": "ok", "values": [14.0, 4000.0, 0.0]})
    assert discovery._note3_adb_sampler_read(edge, now=NOW)["state"] == "verified"
    above = _sampler_home(tmp_path / "above", NOW - 5,
                          light={"status": "ok", "values": [14.1, 4100.0, 0.0]})
    row = discovery._note3_adb_sampler_read(above, now=NOW)
    assert row["state"] == "unknown"
    assert row["reason"] == "ch0-above-calibrated-band"
    assert "14.1" in row["sample"]
    negative = _sampler_home(tmp_path / "negative", NOW - 5,
                             light={"status": "ok", "values": [-0.5, 2300.0, 0.0]})
    row = discovery._note3_adb_sampler_read(negative, now=NOW)
    assert row["state"] == "unknown"
    assert row["reason"] == "ch0-below-calibrated-band"


def test_adb_sampler_stale_future_and_light_not_ok_stay_unknown(tmp_path: Path):
    stale = _sampler_home(tmp_path / "stale", NOW - 3600)
    assert discovery._note3_adb_sampler_read(stale, now=NOW)["reason"] == "sampler-stale"
    future = _sampler_home(tmp_path / "future", NOW + 3600)
    assert discovery._note3_adb_sampler_read(future, now=NOW)["reason"] == "sampler-clock-future"
    bad = _sampler_home(tmp_path / "bad", NOW - 5, light={"status": "unknown", "values": None})
    assert discovery._note3_adb_sampler_read(bad, now=NOW)["reason"] == "sampler-light-not-ok"


def test_adb_sampler_null_or_text_channel_is_malformed_not_a_crash(tmp_path: Path):
    for name, values in (("null", [0.0, None, 1.0]), ("text", [0.0, "bright", 1.0])):
        home = _sampler_home(tmp_path / name, NOW - 5,
                             light={"status": "ok", "values": values})
        row = discovery._note3_adb_sampler_read(home, now=NOW)
        assert row["state"] == "unknown"
        assert row["reason"] == "sampler-malformed"


def test_adb_sampler_self_reported_unknown_is_not_called_malformed(tmp_path: Path):
    folder = tmp_path / "spatial" / "work" / "household"
    folder.mkdir(parents=True)
    unknown = {"reason": "adb: adb rc=1: adb: device still authorizing",
               "status": "unknown", "wall_ts": NOW - 5}
    (folder / "note3_samples_run_unit.jsonl").write_text(json.dumps(unknown) + "\n")
    row = discovery._note3_adb_sampler_read(tmp_path, now=NOW)
    assert row["state"] == "unknown"
    assert row["reason"] == "sampler-unknown"
    assert "device still authorizing" in row["sample"]


def test_adb_sampler_non_object_last_line_is_malformed_not_a_crash(tmp_path: Path):
    for name, text in (("number", "42"), ("list", "[1, 2]"), ("string", '"ok"')):
        folder = tmp_path / name / "spatial" / "work" / "household"
        folder.mkdir(parents=True)
        (folder / "note3_samples_run_unit.jsonl").write_text(text + "\n")
        row = discovery._note3_adb_sampler_read(tmp_path / name, now=NOW)
        assert row["state"] == "unknown"
        assert row["reason"] == "sampler-malformed"


def test_adb_sampler_absent_and_malformed_are_unknown(tmp_path: Path):
    assert discovery._note3_adb_sampler_read(tmp_path, now=NOW)["reason"] == "sampler-absent"
    folder = tmp_path / "spatial" / "work" / "household"
    folder.mkdir(parents=True)
    (folder / "note3_samples_run_unit.jsonl").write_text("{not json\n")
    row = discovery._note3_adb_sampler_read(tmp_path, now=NOW)
    assert row["state"] == "unknown" and row["reason"] == "sampler-malformed"


def _write_body_space(home: Path, lux: float, receipt: float, *,
                      transition=None, phone: float | None = None) -> None:
    data = boundary()
    node = data["nodes"][0]
    node["light"].update(lux=lux, consumer_receipt_epoch_s=receipt,
                         phone_sample_epoch_s=receipt - 18 if phone is None else phone)
    node["last_light_transition"] = transition
    (home / "body").mkdir(parents=True, exist_ok=True)
    (home / "body" / "space.json").write_text(json.dumps(data), encoding="utf-8")


def test_adb_sampler_cross_check_agrees_with_fresh_host_paired_body_app(tmp_path: Path):
    home = _sampler_home(tmp_path, NOW - 5,
                         light={"status": "ok", "values": [3.0, 2300.0, 0.0]})
    # The phone stamp is far behind host receipt by design; pairing uses receipt.
    _write_body_space(home, 3.1, NOW - 4, phone=NOW - 34)
    row = discovery._note3_adb_sampler_read(home, now=NOW)
    assert row["state"] == "verified"
    assert row["reason"] == "ch0-calibrated-lux-0-14"
    assert row["lux_cross_check"] == "agrees"
    assert "cross-check agrees with body-app 3.1lux (delta 0.1lux)" in row["sample"]


@pytest.mark.parametrize("body_lux", [8.0, 31.0])
def test_adb_sampler_cross_check_disagreement_is_unknown_not_verified(tmp_path: Path, body_lux):
    home = _sampler_home(tmp_path, NOW - 5,
                         light={"status": "ok", "values": [3.0, 2300.0, 0.0]})
    _write_body_space(home, body_lux, NOW - 4)
    row = discovery._note3_adb_sampler_read(home, now=NOW)
    assert row["state"] == "unknown"
    assert row["reason"] == "ch0-body-app-disagreement"
    assert row["current_lux"] is None
    assert row["lux_body_app"] == body_lux
    assert f"body-app={body_lux:g}lux" in row["sample"]


def test_adb_sampler_cross_check_excludes_named_transition_pair(tmp_path: Path):
    home = _sampler_home(tmp_path, NOW - 4,
                         light={"status": "ok", "values": [3.0, 2300.0, 0.0]})
    transition = {"from": {"consumer_receipt_epoch_s": NOW - 5},
                  "to": {"consumer_receipt_epoch_s": NOW - 3}}
    _write_body_space(home, 9.0, NOW - 4, transition=transition)
    row = discovery._note3_adb_sampler_read(home, now=NOW)
    assert row["state"] == "verified"
    assert row["lux_cross_check"] == "transition-pair-excluded"
    assert "cross-check unavailable (transition-pair-excluded)" in row["sample"]


def test_adb_sampler_stale_or_unpaired_body_app_keeps_calibrated_reading(tmp_path: Path):
    # The sampler row exists to give lux when the body-app stream freezes, so a
    # stale body-app sample must not remove the historical-band reading.
    frozen = _sampler_home(tmp_path / "stale", NOW - 5,
                           light={"status": "ok", "values": [0.0, 2300.0, 0.0]})
    _write_body_space(frozen, 0.0, NOW - 100)
    row = discovery._note3_adb_sampler_read(frozen, now=NOW)
    assert row["state"] == "verified"
    assert row["reason"] == "ch0-calibrated-lux-0-14"
    assert row["lux_cross_check"] == "body-app-not-fresh"

    unpaired = _sampler_home(tmp_path / "unpaired", NOW - 5,
                             light={"status": "ok", "values": [0.0, 2300.0, 0.0]})
    _write_body_space(unpaired, 0.0, NOW - 11)
    row = discovery._note3_adb_sampler_read(unpaired, now=NOW)
    assert row["state"] == "verified"
    assert row["lux_cross_check"] == "body-app-outside-pair-window"


def _write_note3_light_log(home: Path, rows) -> None:
    queues = home / "body" / "queues"
    queues.mkdir(parents=True, exist_ok=True)
    lines = ["not-a-row"]
    for sequence, (epoch, lux) in enumerate(rows, start=1):
        lines.append(f"{sequence} {epoch:.0f} light lux={lux} accuracy=3 age_ms=100")
    (queues / "note3.observations.log").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_adb_sampler_cross_check_uses_retained_log_when_current_receipt_misses_window(tmp_path: Path):
    # Current receipt is 6s from the sampler wall (outside 5s), but the phone-stamped
    # observation log holds a light row 1s away once aligned by the measured offset.
    home = _sampler_home(tmp_path, NOW - 5,
                         light={"status": "ok", "values": [3.0, 2300.0, 0.0]})
    _write_body_space(home, 3.1, NOW - 11)  # phone stamp = receipt - 18 => offset 18s
    _write_note3_light_log(home, [(NOW - 24, 3.1)])  # host aligned NOW - 6
    row = discovery._note3_adb_sampler_read(home, now=NOW)
    assert row["state"] == "verified"
    assert row["lux_cross_check"] == "agrees"
    assert "cross-check agrees with body-app 3.1lux (delta 0.1lux)" in row["sample"]


def test_adb_sampler_retained_log_disagreement_is_unknown(tmp_path: Path):
    home = _sampler_home(tmp_path, NOW - 5,
                         light={"status": "ok", "values": [9.0, 3000.0, 0.0]})
    _write_body_space(home, 0.0, NOW - 11)
    _write_note3_light_log(home, [(NOW - 24, 0.0)])
    row = discovery._note3_adb_sampler_read(home, now=NOW)
    assert row["state"] == "unknown"
    assert row["reason"] == "ch0-body-app-disagreement"
    assert row["lux_body_app"] == 0.0


def test_adb_sampler_retained_log_pair_near_transition_is_excluded(tmp_path: Path):
    home = _sampler_home(tmp_path, NOW - 5,
                         light={"status": "ok", "values": [3.0, 2300.0, 0.0]})
    _write_body_space(home, 0.0, NOW - 11)
    # Host-aligned rows at NOW-7 (0 lux) and NOW-3 (3 lux): the pair straddles a step.
    _write_note3_light_log(home, [(NOW - 25, 0.0), (NOW - 21, 3.0)])
    row = discovery._note3_adb_sampler_read(home, now=NOW)
    assert row["state"] == "verified"
    assert row["lux_cross_check"] == "transition-pair-excluded"
    assert "cross-check unavailable (transition-pair-excluded)" in row["sample"]

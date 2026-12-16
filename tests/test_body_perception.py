from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mishe_tauftauf import body_perception


SOURCE = "http://127.0.0.1:8765/node/redmi10"
SESSION = "7afa3a15-50e1-4a1b-b32d-d0c46c3a11b7"


def _row(kind: str, sequence: int, now: float, fields: dict[str, str], *,
         age: float = 1.0, sample_age: float = 3.0) -> dict:
    return {
        "kind": kind,
        "sequence": sequence,
        "collected": now - sample_age,
        "received": now - age,
        "fields": fields,
        "backlog_page_pending_at_receipt": False,
    }


def _linked_state(tmp_path: Path, now: float) -> tuple[Path, Path, dict]:
    core = tmp_path / "core"
    android = tmp_path / "android-body"
    (core / "health").mkdir(parents=True)
    (core / "health" / "linked-sites.json").write_text(json.dumps({
        "version": 1,
        "sites": [{"home": str(android), "session": "android-body", "sha": "a" * 40}],
    }), encoding="utf-8")
    state = {
        "version": 1,
        "node": "redmi10",
        "source": SOURCE,
        "cursor": 3,
        "session": SESSION,
        "latest": {
            "battery": _row("battery", 1, now, {"level": "0.98", "charging": "true"},
                            age=2, sample_age=5),
            "light": _row("light", 2, now, {"lux": "101", "age_ms": "20"},
                          age=1.5, sample_age=4),
            "acceleration": _row("acceleration", 3, now, {
                "x": "3", "y": "4", "z": "12", "age_ms": "10",
            }),
            "wifi_link_rssi_dbm": _row("wifi_link_rssi_dbm", 4, now, {"reason": "disconnected"}),
            "ble_scan": _row("ble_scan", 5, now - 1000, {"reason": "SecurityException"}, age=1000),
        },
        "poll_at": now - 1,
        "has_more": False,
        "error": None,
    }
    state_path = android / "body" / "perception" / "redmi10.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    return core, state_path, state


def test_redmi_reader_exposes_fresh_samples_with_source_and_uncertainty(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, _path, _state = _linked_state(tmp_path, now)

    row = body_perception.read_redmi10(core, now)

    assert row["state"] == "verified"
    assert row["id"] == "sense.body.redmi10"
    assert row["source"] == SOURCE
    assert row["cursor"] == 3
    assert row["session"] == SESSION
    assert row["acceleration_phone_sample_epoch_s"] == now - 3
    assert row["acceleration_consumer_receipt_epoch_s"] == now - 1
    assert row["channel_provenance"]["battery"] == {
        "sequence": 1, "phone_sample_epoch_s": now - 5,
        "consumer_receipt_epoch_s": now - 2,
    }
    assert row["channel_provenance"]["light"] == {
        "sequence": 2, "phone_sample_epoch_s": now - 4,
        "consumer_receipt_epoch_s": now - 1.5,
    }
    assert row["channel_provenance"]["acceleration"]["sequence"] == 3
    assert "b=0.98+" in row["sample"]
    assert "L=101lux" in row["sample"]
    assert "|a|=13.00m/s² incl-g" in row["sample"]
    assert row["channels"] == {
        "battery": "fresh-clock-conditional",
        "light": "fresh-clock-conditional",
        "acceleration": "fresh-clock-conditional",
    }
    assert f"source={SOURCE} session={SESSION} cursor=3" in row["details"]
    assert "acceleration phone_sample=2027-01-15T07:59:57Z" in row["details"]
    assert "consumer_receipt=2027-01-15T07:59:59Z" in row["details"]
    assert "host-receipt freshness conditional" in row["details"]
    assert "Wi-Fi disconnected" in row["details"]
    assert "BLE last scan error SecurityException (stale)" in row["details"]
    assert "phone/host clock split unknown" in row["details"]
    assert "not person-movement evidence" in row["details"]






@pytest.mark.parametrize(("fault", "expected"), [
    ("missing-state", "UNKNOWN: consumer-state-missing"),
    ("malformed-state", "UNKNOWN: consumer-state-malformed"),
    ("stale-poll", "UNKNOWN: consumer-poll-stale"),
    ("stale-channel", "L=stale"),
    ("future-receipt", "b=unknown/clock-future"),
    ("backlog", "UNKNOWN: consumer-backlog-or-state-invalid"),
    ("missing-value", "b=unknown/value"),
    ("wrong-source", "UNKNOWN: consumer-state-invalid"),
])
def test_redmi_missing_or_untrustworthy_evidence_stays_unknown(
        tmp_path: Path, fault: str, expected: str) -> None:
    now = 1_800_000_000.0
    core, path, state = _linked_state(tmp_path, now)
    if fault == "missing-state":
        path.unlink()
    elif fault == "malformed-state":
        path.write_text("{", encoding="utf-8")
    elif fault == "stale-poll":
        state["poll_at"] = now - 31
        path.write_text(json.dumps(state), encoding="utf-8")
    elif fault == "stale-channel":
        state["latest"]["light"]["received"] = now - 31
        path.write_text(json.dumps(state), encoding="utf-8")
    elif fault == "future-receipt":
        state["latest"]["battery"]["received"] = now + 60
        path.write_text(json.dumps(state), encoding="utf-8")
    elif fault == "backlog":
        state["has_more"] = True
        path.write_text(json.dumps(state), encoding="utf-8")
    elif fault == "missing-value":
        del state["latest"]["battery"]["fields"]["level"]
        path.write_text(json.dumps(state), encoding="utf-8")
    elif fault == "wrong-source":
        state["source"] = "http://127.0.0.1:8765/node/note3"
        path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10(core, now)

    assert row["state"] == "unknown"
    assert expected in row["sample"]


def test_redmi_missing_link_registry_stays_unknown(tmp_path: Path) -> None:
    row = body_perception.read_redmi10(tmp_path / "core", now=1_800_000_000.0)

    assert row["state"] == "unknown"
    assert "linked-site-registry-missing" in row["reason"]


STABLE_TRANSITION = {
    "kind": "measured_light_bucket_transition",
    "bucket_from": 4,
    "bucket_to": 3,
    "claim": "historical-measured-light-change-only",
    "freshness_at_detection": "fresh-clock-conditional",
    "validity_seconds": 30,
    "from": {"sequence": 25455, "lux": 17.0},
    "to": {"sequence": 25459, "lux": 10.0},
}


def test_redmi_surfaces_measured_light_transition_as_adjacent_context(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, _path, state = _linked_state(tmp_path, now)
    state["last_light_transition"] = STABLE_TRANSITION
    (tmp_path / "android-body" / "body" / "perception" / "redmi10.json").write_text(
        json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10(core, now)

    assert row["light_transition"] == STABLE_TRANSITION
    assert "measured-light-transition=4->3 validity=30s freshness=fresh-clock-conditional;" in row["details"]
    assert "not person-movement evidence" in row["details"]
    assert row["state"] == "verified"


def test_redmi_does_not_surface_malformed_light_transition(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, _path, state = _linked_state(tmp_path, now)
    state["last_light_transition"] = {
        "kind": "measured_light_bucket_transition",
        "claim": "historical-measured-light-change-only",
    }
    (tmp_path / "android-body" / "body" / "perception" / "redmi10.json").write_text(
        json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10(core, now)

    assert row["light_transition"] is None
    assert "measured-light-transition=" not in row["details"]

def test_redmi_shows_motion_leg_absent_when_acceleration_stale(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, path, state = _linked_state(tmp_path, now)
    state["latest"]["acceleration"]["received"] = now - 31
    state["latest"]["acceleration"]["fields"]["reason"] = "stale"
    path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10(core, now)

    assert row["state"] == "unknown"
    assert "|a|=motion-leg-absent" in row["sample"]


def test_redmi_light_sense_stays_verified_when_acceleration_is_stale(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    state["latest"]["acceleration"]["received"] = now - 31
    state["latest"]["acceleration"]["fields"]["reason"] = "stale"
    state_path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10_light(core, now)

    assert row["id"] == body_perception.LIGHT_SENSE_ID
    assert row["state"] == "verified"
    assert row["channels"] == {"light": "fresh-clock-conditional"}
    assert "|a|=motion-leg-absent" in row["sample"]
    assert "L=101lux" in row["sample"]


def test_redmi_names_the_producer_s_own_reason_for_an_absent_motion_sample(
        tmp_path: Path) -> None:
    """A current acceleration row that carries no sample says so, by name.

    The phone publishes "acceleration unavailable reason=stale" when it has no
    current accelerometer sample, and the live reading reported that as
    "unknown/value" — a word that reads like this reader could not use a
    payload it had, with the producer's cause lost behind it. The plant's own
    dense baseline already counts such a row as a delivery and not as motion,
    so the reading names the cause: the motion leg is absent because the
    producer has no current sample, and the reason is the producer's.

    Measured over the live queue at 2026-10-22: 27,586 of 55,647 acceleration
    rows carry no sample, in 127 runs whose longest is 12,496 s. Half the
    carried body's rows have no motion data, and "the body did not move" is
    not what that says.
    """
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    state["latest"]["acceleration"]["fields"] = {"reason": "stale"}
    state_path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10(core, now)

    # The composite is still not a verified observation: one of its three
    # channels has no current sample, and that stays UNKNOWN.
    assert row["state"] == "unknown"
    assert row["channels"]["acceleration"] == "unavailable/stale"
    assert "|a|=unavailable/stale" in row["sample"]
    assert "acceleration unavailable reason=stale" in row["details"]
    # The verdict carries its cause, not a generic word.
    assert row["reason"] == "acceleration=unavailable/stale"
    # The light channel is current, so the light reading stays verified and
    # is given no cause of the acceleration channel's.
    light = body_perception.read_redmi10_light(core, now)
    assert light["state"] == "verified"
    assert light["reason"] == "fresh-clock-conditional"


def test_redmi_light_sense_becomes_unknown_when_light_is_not_current(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    state["latest"]["light"]["received"] = now - 31
    state_path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10_light(core, now)

    assert row["id"] == body_perception.LIGHT_SENSE_ID
    assert row["state"] == "unknown"


def test_redmi_light_sense_preserves_measured_light_transition(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    state["last_light_transition"] = STABLE_TRANSITION
    state_path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10_light(core, now)

    assert row["light_transition"] == STABLE_TRANSITION


def _linked_perception(tmp_path: Path) -> tuple[Path, Path]:
    core = tmp_path / "core"
    android = tmp_path / "android-body"
    (core / "health").mkdir(parents=True)
    (core / "health" / "linked-sites.json").write_text(json.dumps({
        "version": 1,
        "sites": [{"home": str(android), "session": "android-body", "sha": "a" * 40}],
    }), encoding="utf-8")
    perception = android / "body" / "perception"
    perception.mkdir(parents=True)
    return core, perception


def _stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _gap_line(detected: float, *, received: float, cursor: int = 10,
              host_stopped: object = False) -> str:
    return json.dumps({
        "kind": "class-c-delivery-gap", "detected_at": _stamp(detected), "cursor": cursor,
        "session": SESSION, "last_received_epoch_s": received, "window_seconds": 120.0,
        "reason": "delivery halted with polls succeeding; no code=2, no null-lux freeze",
        "host_stopped": host_stopped,
    })


def _excursion_line(span_min: float, span_max: float, *, node: str = "redmi10") -> str:
    return (f"excursion emitted={_stamp(1_700_000_000)} node={node} session={SESSION} "
            f"cursor_start=1 cursor_end=32 retained_count=32 window_truncated=true "
            f"phone_elapsed_ms=1,2 acquisition_span_ms={span_min},{span_max} "
            f"light_std=1.0 accel_guard=ok")


def test_delivery_gap_reader_counts_recent_halts_and_receipt_lag(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, perception = _linked_perception(tmp_path)
    # Newest first: the log is append-ordered in production, so the reader's own
    # ordering must be what makes the last record the most recent one.
    (perception / body_perception.GAP_LOG_NAME).write_text("\n".join([
        _gap_line(now - 600, received=now - 1000, cursor=200),
        _gap_line(now - 3600, received=now - 4000, cursor=100),
        _gap_line(now - 23 * 3600, received=now - 24 * 3600, cursor=75),
        _gap_line(now - 25 * 3600, received=now - 26 * 3600, cursor=60),
        _gap_line(now - 30 * 3600, received=now - 31 * 3600, cursor=50),
    ]) + "\n", encoding="utf-8")
    (perception / body_perception.EXCURSION_LOG_NAME).write_text("\n".join([
        _excursion_line(1000.0, 2000.0),
        # Another node's line is not this body's receipt lag, whatever it says.
        _excursion_line(500_000.0, 999_999.0, node="note3"),
        _excursion_line(5000.0, 9000.0),
    ]) + "\n", encoding="utf-8")

    row = body_perception.read_redmi10_delivery_gaps(core, now)

    assert row["id"] == body_perception.GAP_SENSE_ID
    assert row["state"] == "verified"
    assert row["reason"] == "gap-log-current"
    assert row["gaps_24h"] == 3
    assert row["gap_records"] == 5
    assert row["last_onset_epoch_s"] == now - 1000
    assert row["last_gap_cursor"] == 200
    assert row["host_stopped"] is False
    assert row["max_receipt_lag_s"] == 9.0
    expected_onset = datetime.fromtimestamp(now - 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert row["sample"] == (f"gaps-24h=3 last-onset={expected_onset} "
                             "host-stopped=false max-receipt-lag=9s")
    # A reading that is re-derived from the same source must not churn the
    # scan's change identity with a growing age.
    assert body_perception.read_redmi10_delivery_gaps(core, now)["sample"] == row["sample"]


def test_delivery_gap_reader_absent_log_is_unknown(tmp_path: Path) -> None:
    core, _perception = _linked_perception(tmp_path)

    row = body_perception.read_redmi10_delivery_gaps(core, 1_800_000_000.0)

    assert row["state"] == "unknown"
    assert row["reason"] == "gap-log-missing"
    assert "gap-log-missing" in row["sample"]


def test_delivery_gap_reader_empty_log_is_unknown(tmp_path: Path) -> None:
    core, perception = _linked_perception(tmp_path)
    (perception / body_perception.GAP_LOG_NAME).write_text("\n", encoding="utf-8")

    row = body_perception.read_redmi10_delivery_gaps(core, 1_800_000_000.0)

    assert row["state"] == "unknown"
    assert row["reason"] == "gap-log-empty"


def test_delivery_gap_reader_malformed_line_cannot_claim_a_count(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, perception = _linked_perception(tmp_path)
    (perception / body_perception.GAP_LOG_NAME).write_text("\n".join([
        _gap_line(now - 600, received=now - 1000),
        '{"kind": "class-c-delivery-gap", "detected_at": "2026-10-16T09:04:54+00:00"',
        _gap_line(now - 300, received=now - 700, cursor="77"),
        _gap_line(now - 300, received=now - 700, host_stopped="no"),
    ]) + "\n", encoding="utf-8")

    row = body_perception.read_redmi10_delivery_gaps(core, now)

    assert row["state"] == "unknown"
    assert row["reason"] == "gap-log-malformed"
    assert row["malformed"] == 3


def test_delivery_gap_reader_oversized_log_is_unknown_not_a_prefix_count(
        tmp_path: Path) -> None:
    """A truncated read cannot be parsed as if it were the whole log."""
    now = 1_800_000_000.0
    core, perception = _linked_perception(tmp_path)
    filler = _gap_line(now - 600, received=now - 1000) + "\n"
    (perception / body_perception.GAP_LOG_NAME).write_text(
        filler * 2 + "x" * body_perception.MAX_GAP_LOG_BYTES, encoding="utf-8")

    row = body_perception.read_redmi10_delivery_gaps(core, now)

    assert row["state"] == "unknown"
    assert row["reason"] == "gap-log-oversized"


def test_delivery_gap_reader_missing_excursion_log_keeps_the_halt_count(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, perception = _linked_perception(tmp_path)
    (perception / body_perception.GAP_LOG_NAME).write_text(
        _gap_line(now - 600, received=now - 1000) + "\n", encoding="utf-8")

    row = body_perception.read_redmi10_delivery_gaps(core, now)

    assert row["state"] == "verified"
    assert row["gaps_24h"] == 1
    assert row["max_receipt_lag_s"] is None
    assert "max-receipt-lag=unknown-missing" in row["sample"]


def test_delivery_gap_reader_rejects_a_future_detection_stamp(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, perception = _linked_perception(tmp_path)
    (perception / body_perception.GAP_LOG_NAME).write_text(
        _gap_line(now + 600, received=now - 1000) + "\n", encoding="utf-8")

    row = body_perception.read_redmi10_delivery_gaps(core, now)

    assert row["state"] == "unknown"
    assert row["reason"] == "gap-log-clock-future"

def test_dense_baseline_stays_out_of_the_render_time_body_rows() -> None:
    """The dense baseline only updates on the discovery-scan renewal, so the
    Senses pane has no render-time live read for it. Keeping its id out of
    ``BODY_SENSE_IDS`` makes the pane render the scan row under the scan
    freshness gate; adding it would filter the row out of the scan rows and
    append nothing, dropping the reading from the pane silently."""
    assert body_perception.DENSE_SENSE_ID not in body_perception.BODY_SENSE_IDS


def _dense_queue(tmp_path: Path, rows: list[str]) -> tuple[Path, float]:
    """A core site linked to an Android site carrying one dense queue."""
    core = tmp_path / "core"
    android = tmp_path / "android-body"
    (core / "health").mkdir(parents=True)
    (core / "health" / "linked-sites.json").write_text(json.dumps({
        "version": 1,
        "sites": [{"home": str(android), "session": "android-body", "sha": "a" * 40}],
    }), encoding="utf-8")
    queue = android / "body" / "queues" / body_perception.DENSE_QUEUE_NAME
    queue.parent.mkdir(parents=True)
    queue.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return core, 1_800_000_000.0


def test_dense_baseline_motion_coverage_counts_rows_carrying_values(
        tmp_path: Path) -> None:
    """An acceleration row without axis values is a delivery gap, not motion.

    Counting those rows as coverage made the reported rate describe the poll
    cadence, so a stream delivering only ``unavailable`` rows still read as a
    healthy fraction and hid the absent motion channel.
    """
    now = 1_800_000_000.0
    rows: list[str] = []
    for index in range(20):
        epoch = int(now) - 300 + index * 5
        rows.append(f"{index} {epoch} light lux=5.0 accuracy=3 age_ms=10")
        rows.append(f"{index} {epoch} acceleration unavailable reason=stale")
        rows.append(f"{index} {epoch} battery level=0.5 charging=true")
        rows.append(f"{index} {epoch} wifi_link_rssi_dbm unavailable reason=disconnected")
    epoch = int(now) - 100
    rows.append(f"live {epoch} light lux=6.0 accuracy=3 age_ms=10")
    rows.append(f"live {epoch} acceleration x=0.1 y=0.2 z=9.9 accuracy=3 age_ms=10")
    rows.append(f"live {epoch} battery level=0.5 charging=true")
    rows.append(f"live {epoch} wifi_link_rssi_dbm unavailable reason=disconnected")
    core, now = _dense_queue(tmp_path, rows)

    row = body_perception.read_redmi10_dense_baseline(core, now=now + 1)

    assert row["accel_count"] == 21
    assert row["motion_count"] == 1
    # 21 of 84 rows are acceleration rows: the delivery rate.
    assert row["accel_ratio"] == pytest.approx(21 / 84)
    # One of 84 rows carries motion values: the observation rate.
    assert row["motion_ratio"] == pytest.approx(1 / 84)
    assert "motion=1%" in row["sample"]
    # The rate is printed with its numerator and denominator, so a reader can
    # see how many delivered rows (all channels) sit under the percentage.
    assert "motion=1% (1/84 rows)" in row["sample"]
    assert "motion-coverage=1.2%" in row["details"]
    assert "delivery-coverage=25.0%" in row["details"]


def test_dense_baseline_corrects_a_live_phone_clock_lag(tmp_path: Path) -> None:
    """A phone whose stamps run 147 s behind the host is delivering now.

    The raw phone-stamp break crossed the 30 s gate, so the old reader called
    this healthy queue stale while the stream reader called the same log good.
    """
    import os

    now = 1_800_000_000.0
    rows: list[str] = []
    for index in range(6):
        stamp = int(now) - 147 - (5 - index) * 5
        rows.append(f"{index} {stamp} light lux=65.0 accuracy=3")
        rows.append(f"{index} {stamp} acceleration x=0.1 y=0.2 z=9.9")
        rows.append(f"{index} {stamp} battery level=0.87 charging=false")
    core, now = _dense_queue(tmp_path, rows)
    queue = core.parent / "android-body" / "body" / "queues" / body_perception.DENSE_QUEUE_NAME
    os.utime(queue, (now, now))

    row = body_perception.read_redmi10_dense_baseline(core, now=now)

    assert row["state"] == "verified"
    assert row["phone_stamp_lag_s"] == pytest.approx(147)
    assert row["raw_break_seconds"] == pytest.approx(147)
    assert row["break_seconds"] == pytest.approx(0)
    assert "phone stamp lag 147s; raw 147s" in row["sample"]
    assert "raw phone-stamp 147.0s, corrected by 147.0s" in row["details"]


def test_dense_baseline_keeps_a_stopped_queue_stale(tmp_path: Path) -> None:
    """A stopped log gets no clock correction: an old phone stamp stays stale."""
    import os

    now = 1_800_000_000.0
    rows: list[str] = []
    for index in range(6):
        stamp = int(now) - 147 - (5 - index) * 5
        rows.append(f"{index} {stamp} light lux=65.0 accuracy=3")
        rows.append(f"{index} {stamp} battery level=0.87 charging=false")
    core, now = _dense_queue(tmp_path, rows)
    queue = core.parent / "android-body" / "body" / "queues" / body_perception.DENSE_QUEUE_NAME
    os.utime(queue, (now - 600, now - 600))

    row = body_perception.read_redmi10_dense_baseline(core, now=now)

    assert row["state"] == "stale"
    assert row["phone_stamp_lag_s"] is None
    assert row["break_seconds"] == pytest.approx(147)
    assert "no accepted clock correction" in row["details"]


def test_dense_baseline_publishes_the_acceleration_run_structure(
        tmp_path: Path) -> None:
    """A coverage percentage describes one window; the run structure says
    whether the channel was present in pieces at all.

    A reader who saw ``motion=0%`` could not tell a momentary zero from a
    channel that never delivered in that window. The sample now says UNKNOWN
    when no values arrived; the run counts and longest runs describe any
    partial delivery and carry the window's placement with them.
    """
    now = 1_800_000_000.0
    rows: list[str] = []
    # Three value rows, then two stale rows, then two value rows again.
    pattern = ["value", "value", "value", "stale", "stale", "value", "value"]
    for index, kind in enumerate(pattern):
        epoch = int(now) - 300 + index * 5
        rows.append(f"{index} {epoch} light lux=5.0 accuracy=3 age_ms=10")
        if kind == "value":
            rows.append(f"{index} {epoch} acceleration x=0.1 y=0.2 z=9.9 "
                        "accuracy=3 age_ms=10")
        else:
            rows.append(f"{index} {epoch} acceleration unavailable reason=stale")
        rows.append(f"{index} {epoch} battery level=0.5 charging=true")
    core, now = _dense_queue(tmp_path, rows)

    row = body_perception.read_redmi10_dense_baseline(core, now=now + 1)

    # Two value runs (three rows and two rows) and one stale run (two rows).
    assert row["value_runs"] == 2
    assert row["stale_runs"] == 1
    # A run is timed from its first row to its last: three rows at a 5 s
    # cadence span 10 s, two rows span 5 s.
    assert row["longest_value_run_s"] == 10
    assert row["longest_stale_run_s"] == 5
    assert "runs=value:2/stale:1" in row["sample"]
    assert "longest=value:10s/stale:5s" in row["sample"]


def test_dense_baseline_run_structure_reports_a_channel_that_never_delivered(
        tmp_path: Path) -> None:
    """A window with no values at all is one long stale run, not a number
    without context."""
    now = 1_800_000_000.0
    rows: list[str] = []
    for index in range(6):
        epoch = int(now) - 300 + index * 5
        rows.append(f"{index} {epoch} light lux=5.0 accuracy=3 age_ms=10")
        rows.append(f"{index} {epoch} acceleration unavailable reason=stale")
    core, now = _dense_queue(tmp_path, rows)

    row = body_perception.read_redmi10_dense_baseline(core, now=now + 1)

    assert row["value_runs"] == 0
    assert row["stale_runs"] == 1
    assert row["longest_stale_run_s"] == 25
    assert "runs=value:0/stale:1" in row["sample"]


def test_dense_baseline_first_run_at_a_truncated_tail_is_a_lower_bound(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run still open at the window's first acceleration row may have
    begun before the tail: its span understates the silence (the senses
    blind-age pattern). In a file the tail read actually covers, the same
    first run is exact and carries no lower-bound wording.
    """
    now = 1_800_000_000.0
    rows: list[str] = []
    pattern = ["stale", "stale", "stale", "value", "value"]
    for index, kind in enumerate(pattern):
        epoch = int(now) - 300 + index * 5
        rows.append(f"{index} {epoch} light lux=5.0 accuracy=3 age_ms=10")
        if kind == "value":
            rows.append(f"{index} {epoch} acceleration x=0.1 y=0.2 z=9.9 "
                        "accuracy=3 age_ms=10")
        else:
            rows.append(f"{index} {epoch} acceleration unavailable reason=stale")
    core, now = _dense_queue(tmp_path, rows)

    # The whole file fits the tail: the first run is exact, unmarked.
    row = body_perception.read_redmi10_dense_baseline(core, now=now + 1)
    assert row["longest_stale_run_s"] == 10
    assert row["longest_stale_run_lower_bound"] is False
    assert "at least" not in row["details"]

    # The tail covers only part of the file: the first run's start is cut.
    # Size the tail to cut just before the second stale row, so the window
    # opens mid-stale-run: that run's measured span (one kept stale row,
    # 0 s) understates the silence, however long it ran before the tail.
    raw = (core.parent / "android-body" / "body" / "queues"
           / body_perception.DENSE_QUEUE_NAME).read_bytes()
    cut = raw.index(b"acceleration unavailable", raw.index(b"\n")) + 1
    monkeypatch.setattr(body_perception, "DENSE_TAIL_BYTES", len(raw) - cut)
    row = body_perception.read_redmi10_dense_baseline(core, now=now + 1)
    assert row["longest_stale_run_lower_bound"] is True
    assert "longest=value:" in row["sample"]
    assert "first stale run spans at least" in row["details"]


def test_dense_baseline_without_any_motion_values_reports_unknown(
        tmp_path: Path) -> None:
    """No valid acceleration values mean UNKNOWN, not measured stillness."""
    now = 1_800_000_000.0
    rows: list[str] = []
    for index in range(20):
        epoch = int(now) - 100 + index * 5
        rows.append(f"{index} {epoch} light lux=5.0 accuracy=3 age_ms=10")
        rows.append(f"{index} {epoch} acceleration unavailable reason=stale age_ms=45000")
        rows.append(f"{index} {epoch} battery level=0.5 charging=true")
        rows.append(f"{index} {epoch} wifi_link_rssi_dbm unavailable reason=disconnected")
    core, now = _dense_queue(tmp_path, rows)

    row = body_perception.read_redmi10_dense_baseline(core, now=now + 1)

    assert row["motion_count"] == 0
    assert row["motion_ratio"] == 0.0
    assert "motion=UNKNOWN (acceleration stale; 0/80 rows)" in row["sample"]
    assert "motion-coverage=UNKNOWN (acceleration stale)" in row["details"]
    assert "newest-acceleration-unavailable=stale phone_age_ms=45000" in row["details"]
    assert row["acceleration_unavailable_reason"] == "stale"
    assert row["acceleration_unavailable_age_ms"] == 45000
    assert "motion=0%" not in row["sample"]
    # The delivery rate stays visible: rows arrived, but none carried motion.
    assert row["accel_ratio"] == pytest.approx(20 / 80)


def test_dense_baseline_does_not_reuse_an_older_unavailable_reason(
        tmp_path: Path) -> None:
    """A newer row without a reason must not inherit the previous row's cause."""
    now = 1_800_000_000.0
    rows: list[str] = []
    for index in range(2):
        epoch = int(now) - 10 + index * 5
        rows.append(f"{index} {epoch} light lux=5.0 accuracy=3")
        reason = "reason=stale" if index == 0 else ""
        rows.append(f"{index} {epoch} acceleration unavailable {reason} age_ms=45000")
        rows.append(f"{index} {epoch} battery level=0.5 charging=true")
    core, now = _dense_queue(tmp_path, rows)

    row = body_perception.read_redmi10_dense_baseline(core, now=now + 1)

    assert "motion=UNKNOWN (no acceleration values; 0/6 rows)" in row["sample"]
    assert row["acceleration_unavailable_reason"] is None
    assert row["acceleration_unavailable_age_ms"] == 45000
    assert "newest-acceleration-unavailable=unknown phone_age_ms=45000" in row["details"]


def _peer_report(hostname: str = "Redmi 10", *, online: bool = True,
                 active: bool = True) -> dict:
    """A ``tailscale status --json`` report, keyed by node key as it really is."""
    return {
        "BackendState": "Running",
        "Self": {"HostName": "mesh-home"},
        "Peer": {
            "nodekey:0ee4c8c63b75f0978a7aa1c3adf53f83bf00ad113bd98fe6798f9f3a1367630f": {
                "HostName": hostname,
                "DNSName": "redmi-10.tail3e4555.ts.net.",
                "Online": online,
                "Active": active,
            },
        },
    }


def _with_cursor_advance(state: dict, when: float) -> dict:
    """A consumer state that last saw the delivery cursor advance at ``when``."""
    state[body_perception.CURSOR_ADVANCE_FIELD] = when
    return state


def test_peer_delivery_reads_delivering_when_the_cursor_advanced(
        tmp_path: Path) -> None:
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 5)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10_peer_delivery(core, now, peer=_peer_report())

    assert row["state"] == "verified"
    assert row["verdict"] == "delivering"
    assert row["reason"] == "cursor-advancing"
    assert row["peer_online"] is True
    assert row["cursor"] == 3
    assert row["delivery_age_seconds"] == pytest.approx(5)
    assert "verdict=delivering" in row["sample"]
    assert "delivery_age=5 s" in row["sample"]


def test_peer_delivery_uses_the_cursor_advance_not_the_poll_time(
        tmp_path: Path) -> None:
    """A consumer that keeps polling a silent phone has a fresh poll time and
    a frozen cursor. Gating on the poll time would report that as a healthy
    read; the delivery age has to come from the cursor's own advance time."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    # The poll is current, the cursor has not moved for an hour.
    state["poll_at"] = now - 1
    _with_cursor_advance(state, now - 3600)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10_peer_delivery(core, now, peer=_peer_report())

    assert row["verdict"] == "present-not-sending"
    assert row["reason"] == "cursor-frozen"
    assert row["delivery_age_seconds"] == pytest.approx(3600)
    # Human strings band in map units (60 min, not 3600s); the numeric field stays raw.
    assert "delivery_age=60 min" in row["sample"]
    assert "delivery_age=60 min" in row["details"]


def test_peer_delivery_separates_absent_from_present_but_silent(
        tmp_path: Path) -> None:
    """A phone that is not on the tailnet and a phone that is on it but not
    sending are different faults, and the consumer's own transport=reachable
    cannot tell them apart because it describes the host's own path."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 3600)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    silent = body_perception.read_redmi10_peer_delivery(
        core, now, peer=_peer_report(online=True, active=False))
    absent = body_perception.read_redmi10_peer_delivery(
        core, now, peer=_peer_report(online=False, active=False))

    assert silent["verdict"] == "present-not-sending"
    assert silent["peer_online"] is True
    assert absent["verdict"] == "peer-absent"
    assert absent["peer_online"] is False
    assert silent["state"] == absent["state"] == "verified"


def test_peer_delivery_does_not_claim_reachability_from_peer_flags(
        tmp_path: Path) -> None:
    """``Online`` and ``Active`` are control-plane presence and recent
    traffic, not proof that this host can reach the phone's data path, so the
    reading must not say the phone is reachable."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 3600)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10_peer_delivery(core, now, peer=_peer_report())

    assert row["verdict"] == "present-not-sending"
    assert "not proof that this host can reach the phone" in row["details"]
    assert "reachable and not sending" not in row["details"]


def test_peer_delivery_is_unknown_without_a_readable_peer_state(
        tmp_path: Path) -> None:
    """Without the peer report the reading cannot name the phone, so it stays
    UNKNOWN rather than inferring presence from the cursor alone."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 5)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    missing = body_perception.read_redmi10_peer_delivery(core, now, peer=None)
    absent = body_perception.read_redmi10_peer_delivery(
        core, now, peer={"BackendState": "Running", "Self": {}, "Peer": {}})

    assert missing["state"] == "unknown"
    assert missing["reason"] == "peer-state-unavailable"
    assert absent["state"] == "unknown"
    assert absent["reason"] == "peer-absent-from-tailnet"


def test_peer_delivery_carries_the_phone_spool_overflow_record(
        tmp_path: Path) -> None:
    """The app's dropped-rows record is the only phone-side loss evidence; it
    rides the peer reading so the map can show it, with its own time."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 3600)
    state["latest"]["spool"] = {
        "kind": "spool", "sequence": 9, "collected": now - 4000, "received": now - 3900,
        "fields": {"dropped": "777032", "policy": "oldest"},
    }
    state_path.write_text(json.dumps(state), encoding="utf-8")

    row = body_perception.read_redmi10_peer_delivery(core, now, peer=_peer_report())

    assert row["spool_overflow"] == {"dropped_rows": 777032,
                                     "collected_epoch_s": now - 4000,
                                     "policy": "oldest"}


def test_peer_delivery_has_no_spool_record_when_absent_or_malformed(
        tmp_path: Path) -> None:
    """No record is None, never a zero: a zero would read as "no loss"."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 5)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    assert body_perception.read_redmi10_peer_delivery(
        core, now, peer=_peer_report())["spool_overflow"] is None

    state["latest"]["spool"] = {"fields": {"dropped": "not-a-number"}, "collected": now}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    assert body_perception.read_redmi10_peer_delivery(
        core, now, peer=_peer_report())["spool_overflow"] is None


def test_peer_delivery_is_unknown_without_a_cursor_advance_time(
        tmp_path: Path) -> None:
    """A consumer state that has never seen a cursor advance cannot say how
    long delivery has been silent, so the reading stays UNKNOWN."""
    now = 1_800_000_000.0
    core, _path, _state = _linked_state(tmp_path, now)

    row = body_perception.read_redmi10_peer_delivery(core, now, peer=_peer_report())

    assert row["state"] == "unknown"
    assert row["reason"] == "cursor-advance-time-absent"


def test_peer_delivery_is_unknown_when_the_backend_is_not_running(
        tmp_path: Path) -> None:
    """A stopped backend leaves the report's peer map stale or partial, so a
    cached ``Online=true`` in it cannot say the phone is present now: the
    reading stays UNKNOWN instead of asserting "present, not sending"."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 3600)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    report = _peer_report(online=True, active=True)
    report["BackendState"] = "Stopped"
    row = body_perception.read_redmi10_peer_delivery(core, now, peer=report)

    assert row["state"] == "unknown"
    assert row["reason"] == "backend-state-Stopped"
    assert "verdict" not in row


def test_peer_delivery_is_unknown_without_self_in_the_report(
        tmp_path: Path) -> None:
    """A report without this node's own ``Self`` entry is not a current
    control-plane report, so the composite must not read presence from it."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 3600)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    report = _peer_report(online=True, active=True)
    del report["Self"]
    row = body_perception.read_redmi10_peer_delivery(core, now, peer=report)

    assert row["state"] == "unknown"
    assert row["reason"] == "self-missing"
    assert "verdict" not in row


def test_peer_delivery_is_unknown_for_an_offline_peer_in_an_unhealthy_report(
        tmp_path: Path) -> None:
    """The health gate is read before the peer content: an unhealthy report
    cannot even name the phone as absent, so the verdict stays UNKNOWN."""
    now = 1_800_000_000.0
    core, state_path, state = _linked_state(tmp_path, now)
    _with_cursor_advance(state, now - 5)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    report = _peer_report(online=False, active=False)
    report["BackendState"] = "NeedsLogin"
    row = body_perception.read_redmi10_peer_delivery(core, now, peer=report)

    assert row["state"] == "unknown"
    assert row["reason"] == "backend-state-NeedsLogin"
    assert "verdict" not in row


def test_consent_receipts_match_the_personal_carrying_flow_table() -> None:
    """Drift guard, no runtime behaviour: every BODY_INFORMATION_TYPES member
    has a receipt whose principle and recipients equal the personal-carrying
    row of _CI_FLOWS, and the receipt keys cover exactly the typed info set.
    Two hand-kept tables must agree; this fails when one is edited alone."""
    assert set(body_perception.PERSONAL_CONSENT_RECEIPTS) == set(
        body_perception.BODY_INFORMATION_TYPES)
    for info_type in sorted(body_perception.BODY_INFORMATION_TYPES):
        receipt = body_perception.PERSONAL_CONSENT_RECEIPTS[info_type]
        principle = receipt["principle"]
        assert principle == "human-consented-personal-analysis", info_type
        assert receipt["recipients"] == body_perception._CI_FLOWS[
            ("personal-carrying", principle)], info_type


def test_k_anonymity_passes_a_homogeneous_class_on_light_class() -> None:
    """Characterization of a blind spot, not a safety property. The dark class
    has two rows that share one sensitive value (asleep), so k=2 passes while
    that value is fully disclosed for the class. A future l-diversity check
    must change this assertion deliberately."""
    rows = [
        {"light_class": "dark", "activity": "asleep"},
        {"light_class": "dark", "activity": "asleep"},
        {"light_class": "bright", "activity": "awake"},
        {"light_class": "bright", "activity": "walking"},
    ]
    qi = body_perception.QI_DEFAULT_KEYS
    assert body_perception.k_anonymity_k(rows, qi) == 2
    assert body_perception.k_anonymity_is_k_anonymous(rows, qi, 2) is True
    assert body_perception.k_anonymity_suppressed_count(rows, qi, 2) == 0
    distinct = {
        row["light_class"]: {r["activity"] for r in rows
                             if r["light_class"] == row["light_class"]}
        for row in rows
    }
    assert len(distinct["dark"]) == 1
    assert len(distinct["bright"]) == 2

from __future__ import annotations

from mishe_tauftauf import discovery
from mishe_tauftauf.discovery import SPACE_PRODUCER

NOW = 1791368000.0


def _data(offset: float) -> dict:
    clock = {"version": 1, "status": "ok", "offset_nominal_s": offset,
             "offset_min_s": offset - 0.5, "offset_max_s": offset + 0.5,
             "observed_at_epoch_s": NOW - 10, "validity_seconds": 600,
             "samples": 4, "source": "test", "reason": None, "jump": None,
             "clock_bound": None}
    nodes = [{"node": "note3", "clock_domain": clock},
             {"node": "redmi10", "clock_domain": None}]
    return {"schema_version": 1, "producer": SPACE_PRODUCER, "nodes": nodes}


def _note3_sample(offset: float) -> str:
    rows = discovery._space_clock_domains(_data(offset), NOW)
    (row,) = [r for r in rows if r["id"] == "sense.space.clock-domain.note3"] or [None]
    return row["sample"]


def test_positive_offset_says_phone_behind_host():
    sample = _note3_sample(49.627)
    assert "offset=+49.627s (host minus phone: phone behind host)" in sample


def test_negative_offset_says_phone_ahead_of_host():
    sample = _note3_sample(-2.0)
    assert "offset=-2.000s (host minus phone: phone ahead of host)" in sample

"""Signal store routing for the three ways a reading becomes UNKNOWN.

Covers the paths the health probes exercise (never observed, observed then expired, and a failed
observation), so the probe subscriptions can be retired without losing this coverage.
"""

import pytest

from mishe_tauftauf import signal_store as store
from mishe_tauftauf.live_signal import OK, UNKNOWN

NOW = 1_800_000_000.0


@pytest.fixture
def home(tmp_path):
    store.register(tmp_path, "probe-sig", max_age=30, subscribers=["health"], now=NOW)
    return tmp_path


def test_never_observed_signal_reads_unknown_with_no_observation_reason(home):
    reading = store.read(home, "probe-sig", now=NOW)
    assert reading.state == UNKNOWN
    assert reading.value is None
    assert reading.reason == "no readable observation"


def test_green_observation_is_readable_within_max_age(home):
    store.observe(home, "probe-sig", "fresh", now=NOW, source="unit")
    reading = store.read(home, "probe-sig", now=NOW + 10)
    assert reading.state == OK
    assert reading.value == "fresh"


def test_observation_older_than_max_age_reads_unknown_as_expired(home):
    store.observe(home, "probe-sig", "stale", now=NOW, source="unit")
    reading = store.read(home, "probe-sig", now=NOW + 31)
    assert reading.state == UNKNOWN
    assert reading.value is None
    assert reading.reason.startswith("expired after 30s")


def test_expire_turns_a_stale_green_unknown_on_disk_once(home):
    store.observe(home, "probe-sig", "stale", now=NOW, source="unit")
    assert store.expire(home, now=NOW + 31) == ["probe-sig"]
    assert store.expire(home, now=NOW + 40) == []
    recorded = store.recorded(home, "probe-sig")
    assert recorded["state"] == UNKNOWN
    assert recorded["reason"] == "expired after 30s without observation"

def _declared_unknown(home, *, ran_at, detail_at=None):
    """A producer that ran at ``ran_at`` and declared its input unknown (detail written, .seen untouched)."""
    import os
    ran = home / "signals" / "probe-sig.ran"
    ran.touch()
    os.utime(ran, ns=(int(ran_at * 1e9), int(ran_at * 1e9)))
    marker = home / "signals" / "probe-sig.declared-unknown"
    marker.touch()
    os.utime(marker, ns=(int(ran_at * 1e9), int(ran_at * 1e9)))
    detail = home / "signals" / "probe-sig.detail"
    detail.write_text(
        '{"reading": "UNKNOWN", "reason": "listener alive, newest segment dropped as silence (RMS 280 < threshold 300)"}\n')
    written = ran_at if detail_at is None else detail_at
    os.utime(detail, ns=(int(written * 1e9), int(written * 1e9)))


def test_expiry_does_not_quote_an_ordinary_green_runs_detail(home):
    # gpu-free, 2026-12-16: the guard tripped, its producer was skipped, the GREEN reading aged
    # out, and the sweep quoted the last GREEN detail ("GREEN free 11903 MiB at or above the
    # 10240 MiB gate") as the UNKNOWN reason. A fresh beat and detail from an ordinary run are
    # not a declared-unknown cause.
    import os
    store.observe(home, "probe-sig", "GREEN", now=NOW, source="unit")
    for suffix, text in (("ran", ""), ("detail", "GREEN free 11903 MiB at or above the 10240 MiB gate\n")):
        path = home / "signals" / f"probe-sig.{suffix}"
        path.write_text(text)
        os.utime(path, ns=(int((NOW + 25) * 1e9), int((NOW + 25) * 1e9)))
    assert store.read(home, "probe-sig", now=NOW + 31).reason.startswith("expired after 30s")
    assert store.expire(home, now=NOW + 31) == ["probe-sig"]
    assert store.recorded(home, "probe-sig")["reason"] == "expired after 30s without observation"


def test_expiry_does_not_quote_a_detail_older_than_the_beat(home):
    # engine-routing 2026-12-14: .ran is also touched by a producer step that does not write this
    # signal's detail (the budget producer's routing re-observation), so a Dec 3 line about a
    # deleted check was stored as the 06:35Z UNKNOWN reason. A detail older than the beat is
    # residue from an earlier producer, and the plain expiry text is the truth.
    store.observe(home, "probe-sig", "GREEN", now=NOW, source="unit")
    _declared_unknown(home, ran_at=NOW + 25, detail_at=NOW - 11 * 86400)
    assert store.read(home, "probe-sig", now=NOW + 31).reason.startswith("expired after 30s")
    assert store.expire(home, now=NOW + 31) == ["probe-sig"]
    assert store.recorded(home, "probe-sig")["reason"] == "expired after 30s without observation"


def test_expiry_quotes_the_checks_cause_while_its_beat_is_fresh(home):
    # audio-hint-livingroom 2026-12-12: GREEN, then declared-unknown runs that leave .seen ageing;
    # the sweep must carry the check's own reason, not the generic expiry text.
    store.observe(home, "probe-sig", "GREEN", now=NOW, source="unit")
    _declared_unknown(home, ran_at=NOW + 25)
    assert store.read(home, "probe-sig", now=NOW + 31).reason.startswith('{"reading": "UNKNOWN"')
    assert store.expire(home, now=NOW + 31) == ["probe-sig"]
    assert "RMS 280" in store.recorded(home, "probe-sig")["reason"]


def test_expiry_keeps_the_plain_text_when_the_beat_is_stale(home):
    # A dead producer: its last beat is as old as the reading, so the plain expiry text is the truth.
    store.observe(home, "probe-sig", "GREEN", now=NOW, source="unit")
    _declared_unknown(home, ran_at=NOW)
    assert store.read(home, "probe-sig", now=NOW + 31).reason.startswith("expired after 30s")
    assert store.expire(home, now=NOW + 31) == ["probe-sig"]
    assert store.recorded(home, "probe-sig")["reason"] == "expired after 30s without observation"


def test_already_unknown_read_quotes_fresh_detail_without_rewriting(home):
    # household-phones 2026-12-12: UNKNOWN since 2026-12-03, producer every 180s, but the
    # recorded reason froze at the 06:46Z edge (59.0d / 212914s) while detail said 59.6d.
    # read() needs a .seen stamp to reach the stored reading (phones has one from its last GREEN).
    store.observe(home, "probe-sig", "was-fresh", now=NOW, source="unit")
    store.observe_unknown(home, "probe-sig", now=NOW, source="unit", reason="edge ages 44.2")
    before = (home / "signals" / "probe-sig.json").read_bytes()
    _declared_unknown(home, ran_at=NOW + 25)
    reading = store.read(home, "probe-sig", now=NOW + 31)
    assert reading.state == UNKNOWN
    assert "RMS 280" in reading.reason
    assert (home / "signals" / "probe-sig.json").read_bytes() == before
    assert store.recorded(home, "probe-sig")["reason"] == "edge ages 44.2"


def test_already_unknown_read_keeps_recorded_reason_when_beat_is_stale(home):
    store.observe(home, "probe-sig", "was-fresh", now=NOW, source="unit")
    store.observe_unknown(home, "probe-sig", now=NOW, source="unit", reason="edge ages 44.2")
    _declared_unknown(home, ran_at=NOW)
    assert store.read(home, "probe-sig", now=NOW + 31).reason == "edge ages 44.2"


def test_failed_observation_is_unknown_now_and_does_not_refresh_freshness(home):
    store.observe(home, "probe-sig", "was-fresh", now=NOW, source="unit")
    assert store.observe_unknown(home, "probe-sig", now=NOW + 5, reason="cannot run", source="unit")
    reading = store.read(home, "probe-sig", now=NOW + 6)
    assert reading.state == UNKNOWN
    assert reading.reason == "cannot run"
    # The failure did not extend freshness, so the old observation still expires on schedule.
    assert store.expire(home, now=NOW + 31) == []


def test_never_observed_signal_routes_one_unknown_edge_after_its_grace(home):
    # A missing monitor must wake its subscriber once, not stay silent forever.
    assert store.expire(home, now=NOW + 29) == []
    assert store.expire(home, now=NOW + 31) == ["probe-sig"]
    recorded = store.recorded(home, "probe-sig")
    assert recorded["state"] == UNKNOWN
    assert recorded["reason"] == "never observed within 30s of registration"
    assert store.expire(home, now=NOW + 60) == []


def test_next_expiry_includes_the_grace_deadline_of_a_never_observed_signal(home):
    assert store.next_expiry(home) == NOW + 30
    store.expire(home, now=NOW + 31)
    assert store.next_expiry(home) is None


def test_observation_before_the_grace_deadline_keeps_the_signal_out_of_the_missing_path(home):
    store.observe(home, "probe-sig", "alive", now=NOW + 20, source="unit")
    assert store.expire(home, now=NOW + 31) == []                 # still fresh: no grace edge
    assert store.read(home, "probe-sig", now=NOW + 31).state == OK
    assert store.expire(home, now=NOW + 51) == ["probe-sig"]      # ordinary expiry, not the grace path
    assert store.recorded(home, "probe-sig")["reason"] == "expired after 30s without observation"


def test_legacy_registry_entry_without_registered_at_is_stamped_then_graced(tmp_path):
    store.register(tmp_path, "legacy-sig", max_age=30, subscribers=["health"], now=NOW)
    entries = store.registry(tmp_path)
    del entries["legacy-sig"]["registered_at"]
    from mishe_tauftauf.state_files import write_json
    write_json(tmp_path / "signals" / "registry.json", entries)
    assert store.expire(tmp_path, now=NOW + 100) == []          # stamps the grace start
    assert store.registry(tmp_path)["legacy-sig"]["registered_at"] == NOW + 100
    assert store.expire(tmp_path, now=NOW + 131) == ["legacy-sig"]

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mishe_tauftauf import scan_freshness as freshness


_BOOT = "12345678-1234-1234-1234-123456789abc"
_NAMESPACE = "time:[4026531834]"


def _endpoint(first: int, last: int, utc: int = 1_000) -> dict:
    return {
        "clock": "CLOCK_BOOTTIME",
        "bounds_ns": [first, last],
        "boot_id": _BOOT,
        "time_namespace": _NAMESPACE,
        "offsets": {"monotonic": [-3, 999_999_999], "boottime": [0, 0]},
        "utc_ns": utc,
    }


def _snapshot() -> dict:
    return {
        "created": "2099-01-01T00:00:00Z",
        "acquisition": {"start": _endpoint(100, 110), "end": _endpoint(200, 210, 1_100)},
    }


def test_age_bounds_cover_full_acquisition_and_current_uncertainty() -> None:
    assert freshness.age_bounds(_snapshot(), _endpoint(300, 310)) == (90, 210)
    assert freshness.age_bounds(_snapshot(), _endpoint(210, 210)) == (0, 110)


@pytest.mark.parametrize("snapshot", [
    None, [], {}, {"created": "2099-01-01T00:00:00Z"},
    {"acquisition": None}, {"acquisition": {}},
    {"acquisition": {"start": _endpoint(100, 110)}},
    {"acquisition": {"end": _endpoint(200, 210)}},
    {"acquisition": {"start": None, "end": _endpoint(200, 210)}},
    {"acquisition": {"start": _endpoint(100, 110), "end": None}},
])
def test_missing_or_legacy_anchors_remain_unknown(snapshot) -> None:
    assert freshness.age_bounds(snapshot, _endpoint(300, 310)) is None
    assert freshness.utc_consistency(snapshot) == "unknown"


@pytest.mark.parametrize(("key", "value"), [
    ("clock", "CLOCK_MONOTONIC"),
    ("bounds_ns", [True, 110]),
    ("bounds_ns", [100, False]),
    ("bounds_ns", [100.0, 110]),
    ("bounds_ns", [-1, 110]),
    ("bounds_ns", [110, 100]),
    ("bounds_ns", [100]),
    ("bounds_ns", (100, 110)),
    ("boot_id", _BOOT.upper()),
    ("boot_id", "12345678123412341234123456789abc"),
    ("boot_id", None),
    ("time_namespace", "time:[04026531834]"),
    ("time_namespace", "time_for_children:[4026531834]"),
    ("time_namespace", "time:[-1]"),
    ("time_namespace", None),
    ("utc_ns", True),
    ("utc_ns", -1),
    ("utc_ns", 1_000.0),
    ("offsets", {"monotonic": [0, 0]}),
    ("offsets", {"monotonic": [0, 0], "boottime": [0, 0], "extra": [0, 0]}),
    ("offsets", {"monotonic": [True, 0], "boottime": [0, 0]}),
    ("offsets", {"monotonic": [0, True], "boottime": [0, 0]}),
    ("offsets", {"monotonic": [0, -1], "boottime": [0, 0]}),
    ("offsets", {"monotonic": [0, 1_000_000_000], "boottime": [0, 0]}),
    ("offsets", {"monotonic": [0.0, 0], "boottime": [0, 0]}),
    ("offsets", {"monotonic": [0, 0, 0], "boottime": [0, 0]}),
    ("offsets", {"monotonic": (0, 0), "boottime": [0, 0]}),
])
def test_malformed_endpoint_is_never_recency_evidence(key, value) -> None:
    for location in ("start", "end", "current"):
        snapshot = _snapshot()
        current = _endpoint(300, 310)
        target = current if location == "current" else snapshot["acquisition"][location]
        target[key] = deepcopy(value)
        assert freshness.age_bounds(snapshot, current) is None
        if location != "current":
            assert freshness.utc_consistency(snapshot) == "unknown"


@pytest.mark.parametrize("key", ["clock", "bounds_ns", "boot_id", "time_namespace", "offsets", "utc_ns"])
def test_incomplete_endpoint_cannot_supply_age_or_utc_evidence(key) -> None:
    snapshot = _snapshot()
    del snapshot["acquisition"]["start"][key]
    assert freshness.age_bounds(snapshot, _endpoint(300, 310)) is None
    assert freshness.utc_consistency(snapshot) == "unknown"


def test_unknown_endpoint_fields_do_not_silently_change_domain_contract() -> None:
    snapshot = _snapshot()
    snapshot["acquisition"]["start"]["other_clock"] = "CLOCK_MONOTONIC"
    assert freshness.age_bounds(snapshot, _endpoint(300, 310)) is None
    assert freshness.utc_consistency(snapshot) == "unknown"


@pytest.mark.parametrize(("key", "value"), [
    ("boot_id", "22345678-1234-1234-1234-123456789abc"),
    ("time_namespace", "time:[4026531835]"),
    ("offsets", {"monotonic": [-2, 999_999_999], "boottime": [0, 0]}),
    ("offsets", {"monotonic": [-3, 999_999_999], "boottime": [1, 0]}),
])
def test_each_domain_component_must_match_across_all_endpoints(key, value) -> None:
    for location in ("start", "end", "current"):
        snapshot = _snapshot()
        current = _endpoint(300, 310)
        target = current if location == "current" else snapshot["acquisition"][location]
        target[key] = deepcopy(value)
        assert freshness.age_bounds(snapshot, current) is None
        if location != "current":
            assert freshness.utc_consistency(snapshot) == "unknown"


@pytest.mark.parametrize("end_bounds", [[90, 95], [105, 210]])
def test_acquisition_time_reversal_or_overlapping_endpoint_reads_are_unknown(end_bounds) -> None:
    snapshot = _snapshot()
    snapshot["acquisition"]["end"]["bounds_ns"] = end_bounds
    assert freshness.age_bounds(snapshot, _endpoint(300, 310)) is None
    assert freshness.utc_consistency(snapshot) == "unknown"


def test_current_read_preceding_acquisition_end_is_unknown() -> None:
    assert freshness.age_bounds(_snapshot(), _endpoint(209, 310)) is None


def test_unavailable_current_clock_has_no_utc_fallback(monkeypatch) -> None:
    monkeypatch.setattr(freshness, "endpoint", lambda: None)
    assert freshness.age_bounds(_snapshot()) is None
    assert freshness.classify_age(None, 300) == "unknown"


@pytest.mark.parametrize(("bounds", "threshold", "expected"), [
    ((0, 0), 0, "recent"),
    ((0, 1), 0, "unknown"),
    ((1, 1), 0, "stale"),
    ((90, 210), 210e-9, "recent"),
    ((90, 210), 90e-9, "unknown"),
    ((90, 210), 89e-9, "stale"),
    ((300_000_000, 300_000_000), 0.3, "recent"),
    ((300_000_000, 300_000_001), 0.3, "unknown"),
    ((300_000_001, 300_000_001), 0.3, "stale"),
    ((1, 1), 1e-9, "recent"),
    ((1, 2), 1e-9, "unknown"),
    ((2, 2), 1e-9, "stale"),
    ((0, 1), 0.5e-9, "unknown"),
    ((1, 1), 0.5e-9, "stale"),
    (((2**60) * 1_000_000_000, (2**60) * 1_000_000_000), 2**60, "recent"),
    (((2**60) * 1_000_000_000 + 1, (2**60) * 1_000_000_000 + 1), 2**60, "stale"),
])
def test_classification_uses_inclusive_exact_nanosecond_boundaries(bounds, threshold, expected) -> None:
    assert freshness.classify_age(bounds, threshold) == expected


@pytest.mark.parametrize("bounds", [None, (), (1,), (2, 1), (-1, 0), (False, 1), (0, True), (0, 1.0)])
def test_invalid_age_bounds_are_unknown(bounds) -> None:
    assert freshness.classify_age(bounds, 300) == "unknown"


@pytest.mark.parametrize("threshold", [-1, True, None, "300", float("nan"), float("inf"), -float("inf")])
def test_invalid_threshold_is_unknown(threshold) -> None:
    assert freshness.classify_age((0, 1), threshold) == "unknown"


@pytest.mark.parametrize(("wall_delta", "expected"), [
    (90, "consistent"), (100, "consistent"), (110, "consistent"),
    (89, "anomaly"), (111, "anomaly"), (-1, "anomaly"),
])
def test_utc_delta_diagnostic_does_not_control_age(wall_delta, expected) -> None:
    snapshot = _snapshot()
    snapshot["acquisition"]["end"]["utc_ns"] = 1_000 + wall_delta
    assert freshness.utc_consistency(snapshot) == expected
    assert freshness.age_bounds(snapshot, _endpoint(300, 310, 0)) == (90, 210)


def _mock_endpoint_reads(monkeypatch, *, clocks=(300, 310), boot=_BOOT,
                         namespace=_NAMESPACE, offsets="monotonic -3 999999999\nboottime 0 0\n",
                         utc=1_200) -> None:
    values = iter(clocks)
    monkeypatch.setattr(freshness.time, "clock_gettime_ns", lambda clock: next(values))
    monkeypatch.setattr(freshness.time, "time_ns", lambda: utc)
    monkeypatch.setattr(freshness.os, "readlink", lambda path: namespace)

    def read_text(path: Path) -> str:
        if path == Path("/proc/sys/kernel/random/boot_id"):
            if isinstance(boot, Exception):
                raise boot
            return boot + "\n"
        return offsets

    monkeypatch.setattr(Path, "read_text", read_text)


def test_read_only_endpoint_provides_bounded_age_and_utc_evidence(monkeypatch) -> None:
    _mock_endpoint_reads(monkeypatch)
    current = freshness.endpoint()
    assert freshness.age_bounds(_snapshot(), current) == (90, 210)
    assert freshness.utc_consistency({"acquisition": {
        "start": _endpoint(100, 110), "end": current,
    }}) == "consistent"


@pytest.mark.parametrize("overrides", [
    {"clocks": (310, 300)}, {"clocks": (-1, 310)}, {"clocks": (True, 310)},
    {"boot": OSError("unavailable")}, {"boot": _BOOT.upper()},
    {"namespace": "time:[04026531834]"},
    {"offsets": "monotonic 0 0\n"},
    {"offsets": "monotonic 0 0\nmonotonic 0 0\nboottime 0 0\n"},
    {"offsets": "monotonic 0 0\nboottime 0 0\nother 0 0\n"},
    {"offsets": "monotonic 0 1000000000\nboottime 0 0\n"},
    {"offsets": "monotonic 0 -1\nboottime 0 0\n"},
    {"offsets": "monotonic invalid 0\nboottime 0 0\n"},
    {"utc": -1}, {"utc": True},
])
def test_unavailable_or_invalid_measured_endpoint_is_none(monkeypatch, overrides) -> None:
    _mock_endpoint_reads(monkeypatch, **overrides)
    assert freshness.endpoint() is None


def test_unavailable_boottime_clock_is_none(monkeypatch) -> None:
    def unavailable(clock):
        raise OSError("CLOCK_BOOTTIME unavailable")

    monkeypatch.setattr(freshness.time, "clock_gettime_ns", unavailable)
    assert freshness.endpoint() is None


def _stamps(start: datetime, gaps: list[float]) -> list[datetime]:
    out = [start]
    for gap in gaps:
        out.append(out[-1] + timedelta(seconds=gap))
    return out


def test_aoi_summary_warmup_is_unknown_not_fresh() -> None:
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    assert freshness.aoi_summary([t0], now=t0 + timedelta(seconds=5)) is None
    assert freshness.aoi_summary([], now=t0) is None


def test_aoi_summary_steady_publisher_reports_peak_and_current_age() -> None:
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    stamps = _stamps(t0, [10.0] * 5)
    summary = freshness.aoi_summary(stamps, now=stamps[-1] + timedelta(seconds=4))

    assert summary is not None
    assert summary["current"] == pytest.approx(4.0)
    assert summary["mean_peak"] == pytest.approx(10.0)
    assert summary["max"] == pytest.approx(10.0)
    assert summary["min"] == pytest.approx(10.0)
    assert summary["n"] == 5
    assert summary["window_seconds"] == pytest.approx(50.0)
    # Eq. 2 with Q = D^2/2: sum(D^2)/(2*sum(D)) = 500/(2*50) = 5.
    assert summary["mean_age"] == pytest.approx(5.0)


def test_aoi_summary_breathes_with_uneven_peaks() -> None:
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    stamps = _stamps(t0, [5.0, 5.0, 30.0])
    summary = freshness.aoi_summary(stamps, now=stamps[-1])

    assert summary is not None
    assert summary["max"] == pytest.approx(30.0)
    assert summary["min"] == pytest.approx(5.0)
    assert summary["mean_peak"] == pytest.approx(40.0 / 3)
    assert summary["mean_age"] > summary["mean_peak"] / 2


def test_aoi_summary_rejects_naive_non_monotonic_and_future_windows() -> None:
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    naive = [datetime(2026, 11, 1, 0, 0), datetime(2026, 11, 1, 0, 0, 10)]
    assert freshness.aoi_summary(naive, now=t0) is None

    repeated = [t0, t0]
    assert freshness.aoi_summary(repeated, now=t0 + timedelta(seconds=1)) is None

    stamps = _stamps(t0, [10.0])
    assert freshness.aoi_summary(stamps, now=t0) is None


def _receipt(home, name: str, created: datetime, started_ns: int | None) -> None:
    import json

    doc: dict = {"created": created.isoformat().replace("+00:00", "Z")}
    if started_ns is not None:
        doc["acquisition"] = {"start": {"utc_ns": started_ns}}
    directory = home / "discovery"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps(doc), encoding="utf-8")


def test_windowed_aoi_counts_from_acquisition_start_not_publish(tmp_path) -> None:
    from mishe_tauftauf import discovery

    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    # Each receipt's data was observed 40 s before its created (publish) stamp.
    for index in range(3):
        created = t0 + timedelta(seconds=300 * index)
        started_ns = int((created - timedelta(seconds=40)).timestamp() * 1_000_000_000)
        _receipt(tmp_path, f"scan-{index:03d}.json", created, started_ns)
    _receipt(tmp_path, "scan-legacy.json", t0 - timedelta(seconds=1), None)

    now = t0 + timedelta(seconds=900)
    aoi = discovery.scan_window_aoi(tmp_path, now=now)
    # Observation starts t0-40, t0+260, t0+560 -> current = now - (t0+560) = 340 s.
    assert aoi is not None
    assert aoi["current"] == pytest.approx(340.0)
    assert aoi["n"] == 2

    initial = discovery.scan_initial_age(tmp_path)
    assert initial == {"median": 40.0, "max": 40.0, "n": 3}


def test_windowed_aoi_warmup_and_legacy_receipts_stay_unknown(tmp_path) -> None:
    from mishe_tauftauf import discovery

    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    assert discovery.scan_window_aoi(tmp_path, now=t0) is None
    assert discovery.scan_initial_age(tmp_path) is None
    _receipt(tmp_path, "scan-000.json", t0, None)
    _receipt(tmp_path, "scan-001.json", t0 + timedelta(seconds=10), None)
    assert discovery.scan_window_aoi(tmp_path, now=t0 + timedelta(seconds=20)) is None
def test_aoi_summary_unfolds_transport_term_per_kaul_yates_eq4(tmp_path) -> None:
    """Kaul-Yates 2012 Eq.4: Q=X·T+X²/2. The folded mean underprices transport.

    Live receipts (n=100, median lag ~64 s) had folded 336.4 s vs unfolded
    412.3 s (gap 75.9 = Σ(X·T)/ΣX). This test pins the correction on a
    deterministic synthetic window so it survives receipt drift, plus a
    minimal 3-receipt integration through scan_window_aoi.
    """
    from mishe_tauftauf import discovery

    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    # Steady publisher: 100 intervals of 600 s, now 5 s after last stamp.
    stamps = [t0 + timedelta(seconds=600 * i) for i in range(101)]
    now = t0 + timedelta(seconds=600 * 100 + 5)

    folded = freshness.aoi_summary(stamps, now=now)
    assert folded is not None
    assert folded["mean_age"] == pytest.approx(300.0)
    assert "mean_age_unfolded" not in folded
    assert folded["current"] == pytest.approx(5.0)
    assert folded["mean_peak"] == pytest.approx(600.0)

    # Same stamps with T=0 gives zero transport gap; T=40 gives gap 40 s.
    lags0 = [0.0] * 101
    lags40 = [40.0] * 101
    unfolded0 = freshness.aoi_summary(stamps, now=now, lags=lags0)
    unfolded40 = freshness.aoi_summary(stamps, now=now, lags=lags40)
    assert unfolded0 is not None and unfolded40 is not None
    assert unfolded0["mean_age"] == pytest.approx(300.0)
    assert unfolded0["mean_age_unfolded"] == pytest.approx(300.0)
    assert unfolded0["mean_transport"] == pytest.approx(0.0)
    assert unfolded40["mean_age"] == pytest.approx(300.0)
    assert unfolded40["mean_age_unfolded"] == pytest.approx(340.0)
    assert unfolded40["mean_transport"] == pytest.approx(40.0)
    # Folded keys unchanged by unfolding.
    assert unfolded40["current"] == pytest.approx(folded["current"])
    assert unfolded40["mean_peak"] == pytest.approx(folded["mean_peak"])
    assert unfolded40["n"] == folded["n"]
    assert unfolded40["window_seconds"] == pytest.approx(folded["window_seconds"])
    # Pair form (stamp, T) is equivalent to lags form.
    pairs = list(zip(stamps, lags40))
    via_pairs = freshness.aoi_summary(pairs, now=now)  # type: ignore[arg-type]
    assert via_pairs is not None
    assert via_pairs["mean_age_unfolded"] == pytest.approx(340.0)
    # Ambiguous double source and invalid lags are unknown.
    assert freshness.aoi_summary(pairs, now=now, lags=lags40) is None  # type: ignore[arg-type]
    assert freshness.aoi_summary(stamps, now=now, lags=[0.0] * 100) is None
    assert freshness.aoi_summary(stamps, now=now, lags=[-1.0] * 101) is None
    assert freshness.aoi_summary(stamps, now=now, lags=[float("nan")] * 101) is None

    # Minimal scan_window_aoi integration: 3 receipts, each lag 40 s, gap 500 s.
    for index in range(3):
        created = t0 + timedelta(seconds=500 * index)
        started_ns = int((created - timedelta(seconds=40)).timestamp() * 1_000_000_000)
        _receipt(tmp_path, f"scan-u-{index:03d}.json", created, started_ns)
    aoi = discovery.scan_window_aoi(tmp_path, now=t0 + timedelta(seconds=1500))
    assert aoi is not None
    # Folded mean for two 500 s intervals is 250 s; unfolded adds T=40 s.
    assert aoi["mean_age"] == pytest.approx(250.0)
    assert aoi["mean_age_unfolded"] == pytest.approx(290.0)
    assert aoi["mean_transport"] == pytest.approx(40.0)
    assert aoi["t_median"] == pytest.approx(40.0)
    assert aoi["t_max"] == pytest.approx(40.0)
    assert aoi["t_min"] == pytest.approx(40.0)


def test_aoi_transport_pairs_each_interval_with_the_earlier_update() -> None:
    """Eq. 4 is Q_n = D_n·T_{n-1} + D_n²/2: the age at the earlier receipt.

    With constant lags every alignment agrees, so this uses varying ones.
    Intervals [100, 300] s, lags [10, 30, 50] s at stamps 0/1/2:
      correct Σ(X·T_{i-1}) = 100·10 + 300·30 = 10000, ΣX = 400 → 25 s
      shifted Σ(X·T_i)     = 100·30 + 300·50 = 18000 → 45 s
    """
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    stamps = [t0, t0 + timedelta(seconds=100), t0 + timedelta(seconds=400)]
    now = t0 + timedelta(seconds=405)
    summary = freshness.aoi_summary(stamps, now=now, lags=[10.0, 30.0, 50.0])
    assert summary is not None
    # Folded: ΣD²/(2ΣD) = (100² + 300²)/(2·400) = 125 s.
    assert summary["mean_age"] == pytest.approx(125.0)
    assert summary["mean_transport"] == pytest.approx(25.0)
    assert summary["mean_age_unfolded"] == pytest.approx(150.0)

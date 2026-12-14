"""Deterministic fixtures for the projection published by ``sense.disk.trend``.

A countdown to a disk floor is a statement about the future built from one
window's slope. These fixtures build a corpus whose windows disagree -- a disk
drained hard and then filling -- and one whose windows agree, so the published
projection can be checked against both.

The file is separate because the shared ``tests/test_discovery.py`` carries
other roles' uncommitted work.
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mishe_tauftauf import discovery


def _scan(home: Path, created: str, free_bytes: int) -> None:
    """Write a minimal scan file with one verified disk.free observation.

    The name has the published receipt shape ``scan-<UTC stamp>-<32 hex>.json``;
    a reader keeps only that shape as a receipt, so any other name is not corpus.
    The scan id is derived from the stamp, so each timestamp is one receipt.
    """
    root = home / "discovery"
    root.mkdir(exist_ok=True)
    stamp = created.replace(":", "").replace("-", "")
    scan_id = hashlib.sha256(created.encode("utf-8")).hexdigest()[:32]
    doc = {"created": created,
           "observations": [{"id": "sense.disk.free", "state": "verified",
                             "sample": free_bytes}]}
    (root / f"scan-{stamp}-{scan_id}.json").write_text(
        json.dumps(doc), encoding="utf-8")


def _corpus(home: Path, now: datetime, free_at) -> None:
    """Write one sample every 6 h over the last 21 days.

    ``free_at`` is the free space in GiB at a given age in days.
    """
    for step in range(85):
        age_days = step * 0.25
        stamp = now - timedelta(days=age_days)
        _scan(home, stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
              int(free_at(age_days) * 2**30))


def test_disk_trend_suppresses_a_countdown_when_the_windows_disagree(tmp_path):
    """A disk that drained for weeks and has been filling for days gives
    disagreeing windows. The countdown is not published from any one of them,
    and the robust reason still carries the verdict on its own."""
    home = tmp_path / "site"
    home.mkdir()
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=timezone.utc)

    def free_at(age_days: float) -> float:
        if age_days <= 3:
            return 8 + 4 * (3 - age_days)      # filling for the last 3 days
        return 8 + 5 * (age_days - 3)          # drained at 5 GiB/day before

    _corpus(home, now, free_at)

    result = discovery._disk_trend(home, now=now)

    assert result["state"] == "drift"
    assert "floor=not-robust" in result["sample"]
    assert "projected floor" not in result["sample"]
    assert "trailing-24h minimum" in result["sample"]
    assert result["projection_robust"] is False
    assert result["days_to_floor"] is None
    assert result["unrobust_days_to_floor"] is not None
    # The signs of every window are published, so the disagreement is visible
    # rather than hidden behind the one window the figure came from.
    assert "slopes=" in result["sample"]
    assert result["slope_windows"]["2d"] < 0
    assert result["slope_windows"]["7d"] > 0


def test_disk_trend_publishes_a_countdown_when_the_windows_agree(tmp_path):
    """A steady drain agrees across every window, so the countdown is
    published and can still carry a reason."""
    home = tmp_path / "site"
    home.mkdir()
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=timezone.utc)

    def free_at(age_days: float) -> float:
        return 27 + 3 * age_days               # steady 3 GiB/day drain

    _corpus(home, now, free_at)

    result = discovery._disk_trend(home, now=now)

    assert result["state"] == "drift"
    assert result["projection_robust"] is True
    assert "projected floor" in result["sample"]
    assert "floor=not-robust" not in result["sample"]
    assert result["days_to_floor"] is not None
    assert result["drain_window"] == "7d"
    assert result["drain_per_day"] == round(3 * 2**30, 1)


def test_disk_trend_withholds_a_countdown_while_the_last_two_hours_gain_space(tmp_path):
    """A steady multi-day drain with free space rising over the last 2 h is
    not draining toward a floor right now: the countdown is withheld, the
    trailing minimum and the measured drain still carry the verdict, and the
    recent deltas are published beside them."""
    home = tmp_path / "site"
    home.mkdir()
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=timezone.utc)

    def free_at(age_days: float) -> float:
        if age_days == 0:
            return 16                            # newest sample: up from 12.75
        return 12 + 3 * age_days                 # steady 3 GiB/day drain before

    _corpus(home, now, free_at)

    result = discovery._disk_trend(home, now=now)

    assert result["state"] == "drift"
    assert result["projection_robust"] is False
    assert result["days_to_floor"] is None
    assert "floor=not-robust" in result["sample"]
    assert "recent=2h:+" in result["sample"]
    assert result["recent_delta_gib"]["2h"] > 0
    assert result["drain_per_day"] > 0
    assert "trailing-24h minimum" in result["sample"]


def test_disk_trend_publishes_gross_legs_beside_the_net_rate(tmp_path):
    """A sawtooth corpus -- steady consumption with one large reclaim -- has a
    small net rate that hides the traffic behind it. The legs are published
    over the same window, so a reader can see that space was reclaimed rather
    than taken as evidence the disk is quiet."""
    home = tmp_path / "site"
    home.mkdir()
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=timezone.utc)

    def free_at(age_days: float) -> float:
        # 30 GiB/day consumed for 7 days; at age 3 days a 90 GiB reclaim.
        level = 300 - 30 * (7 - age_days) if age_days <= 7 else 300
        if age_days <= 3:
            level += 90
        return level

    _corpus(home, now, free_at)

    result = discovery._disk_trend(home, now=now)

    net = result["drain_per_day"]
    consume = result["consume_per_day"]
    reclaim = result["reclaim_per_day"]
    assert consume is not None and reclaim is not None
    # The legs are gross: the net is their difference, and each leg is the
    # larger magnitude on one side of it. A reader of the net alone cannot
    # tell a quiet disk from one whose traffic cancels.
    assert abs((consume - reclaim) - net) < 1
    assert consume > 0 and reclaim > 0
    assert "consume=" in result["sample"]
    assert "reclaim=" in result["sample"]
    assert f"consume={consume / 2**30:.1f}" in result["sample"]

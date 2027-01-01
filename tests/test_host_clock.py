from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from mishe_tauftauf import discovery, host_clock


def test_synchronized_host_clock_is_verified() -> None:
    fields = host_clock.parse_timedatectl("NTP=yes\nNTPSynchronized=yes\n")
    reading = discovery._host_clock_read(fields)
    assert reading["id"] == "sense.host.clock"
    assert reading["state"] == "verified"
    assert reading["sample"] == "NTPSynchronized=yes NTP=yes"


def test_unsynchronized_host_clock_is_drift() -> None:
    fields = host_clock.parse_timedatectl("NTP=no\nNTPSynchronized=no\n")
    reading = discovery._host_clock_read(fields)
    assert reading["state"] == "drift"
    assert reading["reason"] == "host-clock-unsynchronized"


def test_missing_field_stays_unknown() -> None:
    reading = discovery._host_clock_read(host_clock.parse_timedatectl("NTP=no\n"))
    assert reading["state"] == "unknown"
    assert reading["reason"] == "host-clock-state-unreadable"


def test_absent_timedatectl_stays_unknown() -> None:
    with patch("mishe_tauftauf.host_clock.subprocess.run", side_effect=OSError("no tool")):
        assert host_clock.read_ntp_fields() == {}
        assert discovery._host_clock_read()["state"] == "unknown"


def test_timedatectl_timeout_stays_unknown() -> None:
    err = subprocess.TimeoutExpired(cmd="timedatectl", timeout=5)
    with patch("mishe_tauftauf.host_clock.subprocess.run", side_effect=err):
        assert discovery._host_clock_read()["state"] == "unknown"


def test_scan_publishes_the_host_clock_sense(tmp_path: Path) -> None:
    artifact = discovery.scan(tmp_path / "site")
    snapshot = json.loads(artifact.read_text(encoding="utf-8"))
    observed = {row["id"]: row for row in snapshot["observations"]}
    assert observed["sense.host.clock"]["state"] in {"verified", "drift", "unknown"}
    assert observed["sense.host.clock"]["kind"] == "read"

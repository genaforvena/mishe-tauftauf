from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import pytest

from mishe_tauftauf.discovery import _cpu_busy, latest, renew_scan, scan, scan_age
from mishe_tauftauf import argv_text, discovery
from mishe_tauftauf import proc_table
from mishe_tauftauf.feed import Feed
from tests.tape_binary import pin_tape_binary  # noqa: F401  (fixture)


def _sample_fast(home, trace=None):
    """``discovery.sample`` with host-bound probes inert.

    ``sample`` takes about 10 s on this host, and about 5 s of that is ``_unit_import_roots``:
    a ``systemctl`` call the sample tests never assert on. Those rows stay host-independent
    here; the probes keep their own tests.
    The remaining CPU sampling sleeps and two journalctl acquisitions are also host timing,
    not the readings these callers assert; the sampling-rate and journal-window tests below
    keep the real waits. Patch the module's ``time`` name, never the process-global module
    (see _TimeShim).
    ``read_unit_cpu`` sleeps its 1.0 s window through ``unit_cpu``'s own ``time`` name, so
    the discovery shim alone leaves ~1.5 s of sleeps and snapshots per sample (measured
    2026-12-14: the io-pressure test's four samples took 6.4-8.8 s). Patch that module's
    ``time`` too, with the same no-sleep shim: the snapshots still read the live slice, so
    the row keeps its real shape, and ``tests/test_unit_cpu.py`` keeps the real window.
    """
    from mishe_tauftauf import unit_cpu
    no_sleep = _TimeShim(sleep=lambda _seconds: None)
    with patch.object(discovery, "_unit_import_roots", return_value={}), \
            patch.object(discovery, "_loaded_site_units", return_value=([], None)), \
            patch.object(discovery, "time", no_sleep), \
            patch.object(unit_cpu, "time", no_sleep), \
            patch.object(discovery, "_journal_command", return_value=b""):
        return discovery.sample(home, trace=trace)


class _TimeShim:
    """The ``time`` module with selected names replaced.

    ``discovery`` does ``import time``, so patching ``discovery.time.sleep`` or
    ``discovery.time.monotonic`` rewrites the process-global module and every other thread in
    the suite sees the fake (2026-11-17: a sleep patched that way let a stray thread write the
    after values into a fake slice, failing the delivery check for 8594e897). Patch the
    module's ``time`` name instead, so only ``discovery`` sees the replacements.
    """

    def __init__(self, **replacements):
        self.__dict__.update(replacements)

    def __getattr__(self, name: str):
        return getattr(time, name)


pytestmark = pytest.mark.usefixtures("pin_tape_binary")


@pytest.fixture(autouse=True)
def _decode_unit_paths_in_python(monkeypatch):
    """Caller tests mock ``systemctl show`` text, not the Rust decoder.

    These tests exercise the caller (spawn/drift judgement) from faked property
    text. The binary-backed reader is covered by test_unit_paths_reader.py and
    test_rust_unit_paths.py; here the decode boundary is the pre-existing Python
    decoder, so the mocked ``subprocess.run`` (whose stdout is str, not the
    binary's bytes) is never asked to answer as mishe-unit-paths.
    """
    from mishe_tauftauf import unit_paths
    from mishe_tauftauf.unit_properties import declared_paths as python_declared_paths

    monkeypatch.setattr(unit_paths, "declared_paths", python_declared_paths)


def test_scan_writes_real_bounded_local_evidence(tmp_path: Path) -> None:
    home = tmp_path / "site"
    artifact = scan(home)
    snapshot = json.loads(artifact.read_text())
    assert latest(home) == snapshot
    observed = {row["id"]: row for row in snapshot["observations"]}
    assert observed["sense.proc.loadavg"]["state"] in {"verified", "unknown"}
    assert observed["sense.input.keyboard-interrupt-count"]["kind"] == "counter"
    assert observed["command.git"]["state"] == "available"
    assert observed["sense.proc.memory-pressure"]["state"] in {"verified", "unknown"}
    if observed["sense.proc.memory-pressure"]["state"] == "verified":
        assert "some avg10=" in observed["sense.proc.memory-pressure"]["sample"]
        assert "total=" in observed["sense.proc.memory-pressure"]["sample"]


    assert all("/dev/input" not in str(row["sample"]) for row in observed.values())
    shown = subprocess.run([sys.executable, "-m", "mishe_tauftauf", "--home", str(home),
                            "discover", "show"], capture_output=True, text=True)
    assert shown.returncode == 0
    assert "sense.proc.loadavg" in shown.stdout

def test_memory_pressure_reports_unavailable_source_as_unknown(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    original_read = discovery._read

    def without_pressure(path: Path, limit: int = 65536) -> str | None:
        if path == Path("/proc/pressure/memory"):
            return None
        return original_read(path, limit)

    with patch("mishe_tauftauf.discovery._read", side_effect=without_pressure):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}

    assert observed["sense.proc.memory-pressure"] == {
        "id": "sense.proc.memory-pressure",
        "state": "unknown",
        "sample": "pressure data unavailable",
        "kind": "read",
    }


def test_memory_pressure_attribution_names_own_slice_and_hottest_sibling(tmp_path: Path) -> None:
    # On 2026-12-23 the global PSI read 25 % while mishe.slice read 0.00 and a sibling
    # plant's benchmark sat at its memory.high; the global row alone read like Mishe distress.
    from mishe_tauftauf import discovery

    root = tmp_path / "cgroups"
    rows = {"mishe.slice": "some avg10=0.00 avg60=0.10 avg300=0.00 total=1",
            "tgft.slice": "some avg10=29.86 avg60=34.32 avg300=37.59 total=2",
            "gbt.slice": "some avg10=0.00 avg60=0.00 avg300=0.00 total=3"}
    for name, text in rows.items():
        (root / name).mkdir(parents=True)
        (root / name / "memory.pressure").write_text(text + "\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=4\n")

    sample = discovery._memory_pressure_attribution(root)

    assert sample == "attribution: own(mishe.slice) avg60=0.10% hottest-sibling=tgft.slice:34.32%"


def test_memory_pressure_attribution_unreadable_slices_are_unavailable(tmp_path: Path) -> None:
    # An unread file must read as unavailable, never as 0 % calm pressure.
    from mishe_tauftauf import discovery

    root = tmp_path / "cgroups"
    (root / "mishe.slice").mkdir(parents=True)
    (root / "tgft.slice").mkdir()
    (root / "tgft.slice" / "memory.pressure").write_text(
        "some avg10=1.00 avg60=2.00 avg300=3.00 total=4\n")

    sample = discovery._memory_pressure_attribution(root)

    assert sample == "attribution: own(mishe.slice) avg60=unavailable hottest-sibling=tgft.slice:2.00%"
    assert discovery._memory_pressure_attribution(tmp_path / "absent") == \
        "attribution=unavailable (no per-slice memory.pressure readable)"


def test_memory_pressure_attribution_names_own_leaf_unit_when_own_elevated(tmp_path: Path) -> None:
    # 2026-12-24 13:55Z own(mishe.slice) avg60 read 47.09 %; root-fs-band showed
    # mishe-wake@discover.service at 1897 MiB of its 1792 MiB memory.high. A slice
    # aggregate alone cannot name that unit; the leaf read does.
    from mishe_tauftauf import discovery

    root = tmp_path / "cgroups"
    rows = {
        "mishe.slice": "some avg10=59.46 avg60=47.40 avg300=16.27 total=1",
        "mishe.slice/mishe-plants.slice/mishe-wake@discover.service":
            "some avg10=55.00 avg60=47.09 avg300=16.00 total=5",
        "mishe.slice/mishe-plants.slice/mishe-producer-readings.service":
            "some avg10=0.00 avg60=0.20 avg300=0.10 total=6",
        "mishe.slice/mishe-lifeline.slice/mishe-wake@genome.service":
            "some avg10=1.00 avg60=3.00 avg300=1.00 total=7",
        "app.slice": "some avg10=0.00 avg60=0.00 avg300=0.00 total=3",
    }
    for name, text in rows.items():
        (root / name).mkdir(parents=True)
        (root / name / "memory.pressure").write_text(text + "\n")

    sample = discovery._memory_pressure_attribution(root)

    assert sample == ("attribution: own(mishe.slice) avg60=47.40% hottest-sibling=app.slice:0.00% "
                      "own-top=mishe-plants.slice/mishe-wake@discover.service:47.09%")


def test_own_pressure_leaf_is_not_walked_when_own_is_calm(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    root = tmp_path / "cgroups"
    rows = {
        "mishe.slice": "some avg10=0.00 avg60=0.10 avg300=0.00 total=1",
        "mishe.slice/mishe-plants.slice/mishe-wake@discover.service":
            "some avg10=0.00 avg60=0.50 avg300=0.40 total=5",
        "app.slice": "some avg10=0.00 avg60=0.00 avg300=0.00 total=3",
    }
    for name, text in rows.items():
        (root / name).mkdir(parents=True)
        (root / name / "memory.pressure").write_text(text + "\n")

    sample = discovery._memory_pressure_attribution(root)

    assert sample == "attribution: own(mishe.slice) avg60=0.10% hottest-sibling=app.slice:0.00%"


def test_io_pressure_reports_unavailable_source_as_unknown(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    original_read = discovery._read

    def without_pressure(path: Path, limit: int = 65536) -> str | None:
        if path == Path("/proc/pressure/io"):
            return None
        return original_read(path, limit)

    with patch("mishe_tauftauf.discovery._read", side_effect=without_pressure):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}

    assert observed["sense.proc.io-pressure"] == {
        "id": "sense.proc.io-pressure",
        "state": "unknown",
        "sample": "pressure data unavailable",
        "kind": "read",
    }


def test_io_pressure_attribution_names_own_slice_and_hottest_sibling(tmp_path: Path) -> None:
    # On 2026-12-25 host io full avg60 4.52 while mishe-plants.slice carried 66 % of
    # the host's full-IO stall since boot; the global row alone could not say whose stall.
    from mishe_tauftauf import discovery

    root = tmp_path / "cgroups"
    rows = {"mishe.slice": "some avg10=2.51 avg60=5.35 avg300=4.00 total=1",
            "tgft.slice": "some avg10=1.00 avg60=1.20 avg300=1.50 total=2",
            "gbt.slice": "some avg10=0.00 avg60=0.30 avg300=0.00 total=3"}
    for name, text in rows.items():
        (root / name).mkdir(parents=True)
        (root / name / "io.pressure").write_text(text + "\nfull avg10=2.00 avg60=2.50 avg300=2.00 total=4\n")

    sample = discovery._io_pressure_attribution(root)

    assert sample == ("attribution: own(mishe.slice) avg60=5.35% "
                      "hottest-sibling=tgft.slice:1.20% own-top=none-readable")


def test_io_pressure_attribution_unreadable_slices_are_unavailable(tmp_path: Path) -> None:
    # An unread file must read as unavailable, never as 0 % calm pressure.
    from mishe_tauftauf import discovery

    root = tmp_path / "cgroups"
    (root / "mishe.slice").mkdir(parents=True)
    (root / "tgft.slice").mkdir()
    (root / "tgft.slice" / "io.pressure").write_text(
        "some avg10=1.00 avg60=2.00 avg300=3.00 total=4\n")

    sample = discovery._io_pressure_attribution(root)

    assert sample == "attribution: own(mishe.slice) avg60=unavailable hottest-sibling=tgft.slice:2.00%"
    assert discovery._io_pressure_attribution(tmp_path / "absent") == \
        "attribution=unavailable (no per-slice io.pressure readable)"


def test_io_pressure_sample_carries_attribution(tmp_path: Path) -> None:
    # The row itself must join the global PSI lines with the slice attribution.
    with patch("mishe_tauftauf.discovery._io_pressure_attribution",
               return_value="attribution: own(mishe.slice) avg60=0.10% hottest-sibling=none"):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}

    row = observed["sense.proc.io-pressure"]
    assert row["state"] == "verified"
    assert row["sample"].endswith("; attribution: own(mishe.slice) avg60=0.10% hottest-sibling=none")


def test_sample_brackets_each_mind_reading_with_stage_markers(tmp_path: Path) -> None:
    # A slow scan's largest_gap used to span the whole mind block (19.5 s in the 22:14Z scan),
    # so the timing row could not name which reading held the time.
    events: list[str] = []

    def reading(name):
        def run(_home):
            events.append(name)
            return {"id": name, "state": "verified", "sample": "test", "kind": "read"}
        return run

    with patch.object(discovery, "_mind_treadmill", side_effect=reading("treadmill")), \
            patch.object(discovery, "_mind_docs_treadmill", side_effect=reading("docs-treadmill")), \
            patch.object(discovery, "_mind_loop_stall", side_effect=reading("loop-stall")), \
            patch.object(discovery, "_mind_watch_wait", side_effect=reading("watch-wait")), \
            patch.object(discovery, "_seed_settle_result_mix",
                         side_effect=reading("seed-settle-result-mix")):
        _sample_fast(tmp_path, trace=events.append)
    start = events.index("stage:tape-readings:done")
    end = events.index("stage:patch-invariant:start")
    assert events[start:end + 1] == [
        "stage:tape-readings:done",
        "stage:mind-treadmill:start", "treadmill", "stage:mind-treadmill:done",
        "stage:mind-docs-treadmill:start", "docs-treadmill", "stage:mind-docs-treadmill:done",
        "stage:mind-loop-stall:start", "loop-stall", "stage:mind-loop-stall:done",
        "stage:mind-watch-wait:start", "watch-wait", "stage:mind-watch-wait:done",
        "stage:seed-settle-result-mix:start", "seed-settle-result-mix",
        "stage:seed-settle-result-mix:done",
        "stage:patch-invariant:start",
    ]


def test_unchanged_scan_updates_artifact_without_log_spam(tmp_path: Path) -> None:
    home = tmp_path / "site"
    first = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": [
        {"id": "sense.value", "state": "verified", "sample": 1, "kind": "read"},
        {"id": "sense.missing", "state": "unknown", "sample": "source unavailable", "kind": "read"},
    ]}
    second = {"created": "2026-01-01T00:00:01Z", "node": "node", "observations": [
        {"id": "sense.value", "state": "verified", "sample": 2, "kind": "read"},
        {"id": "sense.missing", "state": "unknown", "sample": "source unavailable", "kind": "read"},
    ]}
    with patch("mishe_tauftauf.discovery.sample", side_effect=[first, second]):
        scan(home)
        scan(home)
    assert len(Feed(home).entries()) == 1

def test_scan_recovers_from_malformed_previous_receipt(tmp_path: Path) -> None:
    root = tmp_path / "discovery"
    root.mkdir()
    damaged = {"observations": ["invalid previous row"]}
    (root / "latest.json").write_text(json.dumps(damaged))
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": [
        {"id": "sense.value", "kind": "read", "state": "future-state", "sample": [1, 2]},
    ]}
    with patch("mishe_tauftauf.discovery.sample", return_value=value):
        artifact = scan(tmp_path)
    assert discovery.scan_attempt(tmp_path)["status"] == "succeeded"
    assert latest(tmp_path)["observations"] == value["observations"]
    entry = Feed(tmp_path).entries()[-1]
    assert "Initial baseline." in entry.body
    assert "sense.value — [1, 2]" in entry.body
    assert artifact.exists()


def test_scan_includes_producer_provenance(tmp_path: Path) -> None:
    home = tmp_path / "site"
    artifact = scan(home)
    snapshot = json.loads(artifact.read_text())
    assert "producer" in snapshot
    producer = snapshot["producer"]
    # The producer names the package root and the git commit that produced it.
    expected_root = str(Path(discovery.__file__).resolve().parent)
    assert producer.startswith(expected_root + "@")
    sha = producer.rsplit("@", 1)[-1]
    assert sha == "unknown" or re.fullmatch(r"[0-9a-f]{40}", sha)

    # latest.json carries the same producer.
    assert latest(home)["producer"] == producer


def test_producer_label_names_the_root_against_the_pin(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "site"
    (home / "health").mkdir(parents=True)
    (home / "health" / "runtime-release.json").write_text(
        json.dumps({"version": 1, "source": str(tmp_path / "releases" / "abc"),
                    "sha": "a" * 40, "session": "s"}), encoding="utf-8")
    monkeypatch.setattr(discovery, "source_for", lambda _home, _default: tmp_path / "releases" / "abc")

    pinned = tmp_path / "releases" / "abc" / "src" / "mishe_tauftauf"
    assert discovery.producer_label(home, f"{pinned}@{'a' * 40}") == "pin@aaaaaaaaaaaa"
    checkout = tmp_path / "src" / "mishe_tauftauf"
    assert discovery.producer_label(home, f"{checkout}@{'b' * 40}") == "checkout@bbbbbbbbbbbb"
    assert discovery.producer_label(home, f"/elsewhere/src/mishe_tauftauf@{'c' * 40}") == "other@cccccccccccc"
    # No recorded producer and an unreadable pin both stay unevidenced, not "other".
    assert discovery.producer_label(home, None) == "unknown"
    assert discovery.producer_label(home, "no-separator") == "unknown"
    monkeypatch.setattr(discovery, "source_for",
                        lambda _home, _default: (_ for _ in ()).throw(ValueError("bad pin")))
    assert discovery.producer_label(home, f"{pinned}@{'a' * 40}") == "unknown@aaaaaaaaaaaa"




def test_discovery_notices_existing_cpu_class_crossings_not_numeric_drift(tmp_path: Path) -> None:
    home = tmp_path / "site"
    snapshots = [
        {"created": f"2026-01-01T00:00:0{second}Z", "node": "node", "observations": [
            {"id": "sense.proc.cpu-busy", "state": "verified", "sample": cpu, "kind": "read"},
            {"id": "sense.journal.kernel-error-count", "state": "verified",
             "sample": f"last-10min kernel-error-count={count}", "kind": "read"},
        ]}
        for second, cpu, count in [
            (0, "short-window=0.1s busy=57.0% idle=43.0%", 0),
            (1, "short-window=0.1s busy=58.0% idle=42.0%", 4),
            (2, "short-window=0.1s busy=95.0% idle=5.0% high", 4),
            (3, "short-window=0.1s busy=96.0% idle=4.0% high", 8),
        ]
    ]
    with patch("mishe_tauftauf.discovery.sample", side_effect=snapshots):
        artifacts = [scan(home) for _ in snapshots]

    entries = Feed(home).entries()
    assert len(entries) == 2
    assert "sense.proc.cpu-busy class not-high -> high" in entries[-1].body
    assert "short-window=0.1s busy=58.0% idle=42.0%" in entries[-1].body
    assert "kernel-error-count=8" in json.dumps(latest(home))
    assert all(path.exists() for path in artifacts)


def test_discovery_notices_state_availability_and_reason_transitions(tmp_path: Path) -> None:
    home = tmp_path / "site"
    snapshots = [
        {"created": f"2026-01-01T00:00:0{second}Z", "node": "node", "observations": [
            {"id": "sense.memory", "state": state, "sample": reason, "kind": "read"},
            {"id": "command.evtest", "state": command_state, "sample": command_sample,
             "kind": "declaration"},
        ]}
        for second, state, reason, command_state, command_sample in [
            (0, "verified", "12 kB", "available", "/usr/bin/evtest"),
            (1, "unknown", "memory source unreadable", "available", "/usr/bin/evtest"),
            (2, "unknown", "pressure file missing", "available", "/usr/bin/evtest"),
            (3, "unavailable", "no memory source on this host", "unavailable", "not on PATH"),
        ]
    ]
    with patch("mishe_tauftauf.discovery.sample", side_effect=snapshots):
        for _ in snapshots:
            scan(home)

    entries = Feed(home).entries()
    assert len(entries) == 4
    assert "sense.memory" in entries[1].body
    assert "memory source unreadable" in entries[1].body
    assert "pressure file missing" in entries[2].body
    assert "command.evtest" in entries[3].body
    assert "no memory source on this host" in entries[3].body


def test_thermal_identity_changes_notify_but_temperature_drift_does_not(tmp_path: Path) -> None:
    home = tmp_path / "site"
    snapshots = [
        {"created": f"2026-01-01T00:00:0{second}Z", "node": "node", "observations": [
            {"id": "sense.thermal.hwmon", "state": "verified",
             "sample": f"nvme:temp{index}({label})={value}C",
             "identity": [{"channel": f"nvme:temp{index}({label})", "parent": None}],
             "kind": "read"},
        ]}
        for second, index, label, value in [
            (0, "1", "Composite", "42.0"),
            (1, "1", "Composite", "43.0"),
            (2, "2", "Sensor", "43.0"),
        ]
    ]
    with patch("mishe_tauftauf.discovery.sample", side_effect=snapshots):
        for _ in snapshots:
            scan(home)

    entries = Feed(home).entries()
    assert len(entries) == 2
    assert "sense.thermal.hwmon" in entries[-1].body
    assert "nvme:temp2(Sensor)=43.0C" in entries[-1].body


def test_cpu_pressure_reports_valid_sample_and_unavailable_source(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    original_read = discovery._read

    def with_cpu_pressure(path: Path, limit: int = 65536) -> str | None:
        if path == Path("/proc/pressure/cpu"):
            return "some avg10=0.05 avg60=0.10 avg300=0.20 total=12345\n"
        if path == Path("/proc/pressure/memory"):
            return None
        return original_read(path, limit)

    with patch("mishe_tauftauf.discovery._read", side_effect=with_cpu_pressure):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}

    assert observed["sense.proc.cpu-pressure"] == {
        "id": "sense.proc.cpu-pressure",
        "state": "verified",
        "sample": "some avg10=0.05 avg60=0.10 avg300=0.20 total=12345",
        "kind": "read",
    }

    def malformed_cpu_pressure(path: Path, limit: int = 65536) -> str | None:
        if path == Path("/proc/pressure/cpu"):
            return "some avg10=bad avg60=0.10 avg300=0.20 total=12345\n"
        if path == Path("/proc/pressure/memory"):
            return None
        return original_read(path, limit)

    with patch("mishe_tauftauf.discovery._read", side_effect=malformed_cpu_pressure):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}

    assert observed["sense.proc.cpu-pressure"] == {
        "id": "sense.proc.cpu-pressure",
        "state": "unknown",
        "sample": "pressure data unavailable",
        "kind": "read",
    }
def test_cpu_pressure_reports_missing_source_as_unknown(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    original_read = discovery._read

    def without_cpu_pressure(path: Path, limit: int = 65536) -> str | None:
        if path == Path("/proc/pressure/cpu"):
            return None
        if path == Path("/proc/pressure/memory"):
            return None
        return original_read(path, limit)

    with patch("mishe_tauftauf.discovery._read", side_effect=without_cpu_pressure):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}

    assert observed["sense.proc.cpu-pressure"] == {
        "id": "sense.proc.cpu-pressure",
        "state": "unknown",
        "sample": "pressure data unavailable",
        "kind": "read",
    }


def test_io_pressure_requires_a_valid_some_row(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    original_read = discovery._read
    cases = (
        ("some avg10=0.05 avg60=0.10 avg300=0.20 total=12345\n"
         "full avg10=0.01 avg60=0.02 avg300=0.03 total=456\n", "verified"),
        ("some avg10=bad avg60=0.10 avg300=0.20 total=12345\n", "unknown"),
        ("full avg10=0.01 avg60=0.02 avg300=0.03 total=456\n", "unknown"),
        (None, "unknown"),
    )
    for io_sample, expected_state in cases:
        def with_io_pressure(path: Path, limit: int = 65536) -> str | None:
            if path == Path("/proc/pressure/io"):
                return io_sample
            return original_read(path, limit)

        with patch("mishe_tauftauf.discovery._read", side_effect=with_io_pressure):
            observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
        reading = observed["sense.proc.io-pressure"]
        assert reading["state"] == expected_state
        assert reading["kind"] == "read"
        if expected_state == "verified":
            assert "some avg10=0.05" in reading["sample"]
            assert "full avg10=0.01" in reading["sample"]
        else:
            assert reading["sample"] == "pressure data unavailable"


def test_inode_availability_uses_unprivileged_statvfs_count_and_fails_unknown(
        tmp_path: Path) -> None:
    from types import SimpleNamespace


    with patch("mishe_tauftauf.discovery.os.statvfs",
               return_value=SimpleNamespace(f_bavail=12, f_frsize=4096, f_favail=7)):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    assert observed["sense.disk.free"]["sample"] == 12 * 4096
    assert observed["sense.disk.inodes-available"] == {
        "id": "sense.disk.inodes-available",
        "state": "verified",
        "sample": 7,
        "kind": "read",
    }

    with patch("mishe_tauftauf.discovery.os.statvfs", side_effect=OSError):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    assert observed["sense.disk.inodes-available"] == {
        "id": "sense.disk.inodes-available",
        "state": "unknown",
        "sample": "statvfs unavailable",
        "kind": "read",
    }
    assert observed["sense.disk.free"]["state"] == "unknown"


def test_keyboard_counter_distinguishes_absent_source_from_unreadable_counter(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    original_read = discovery._read
    real_interrupts = original_read(Path("/proc/interrupts"), 65536)
    has_keyboard_line = any(re.search(r"i8042|atkbd|keyboard", line, re.IGNORECASE)
                            for line in (real_interrupts or "").splitlines())
    keyboard_line = "  12:        3        4   IR-IO-APIC    2-edge      atkbd\n"
    if has_keyboard_line:
        # This host really names a keyboard interrupt line. The verified
        # branch uses the fixture line, not the host's live counter, so the
        # expected sample of 7 holds on every runner.
        cases = {"verified": keyboard_line, "unknown": None}
    else:
        # The source is readable but names no keyboard, which must read as a
        # structural absence rather than a transient read failure.
        cases = {"unavailable": real_interrupts, "unknown": None}
    for expected_state, interrupts in cases.items():
        def with_interrupts(path: Path, limit: int = 65536) -> str | None:
            if path == Path("/proc/interrupts"):
                return interrupts
            return original_read(path, limit)

        with patch("mishe_tauftauf.discovery._read", side_effect=with_interrupts):
            observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
        reading = observed["sense.input.keyboard-interrupt-count"]
        if expected_state == "verified":
            assert reading["state"] == "verified"
            assert reading["sample"] == 7
        else:
            assert reading["state"] == expected_state
            assert isinstance(reading["sample"], str)
            assert reading["sample"] != ""
    # A named keyboard line must always be counted, on any host.
    if not has_keyboard_line:
        def with_keyboard_line(path: Path, limit: int = 65536) -> str | None:
            if path == Path("/proc/interrupts"):
                return keyboard_line
            return original_read(path, limit)

        with patch("mishe_tauftauf.discovery._read", side_effect=with_keyboard_line):
            observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
        assert observed["sense.input.keyboard-interrupt-count"] == {
            "id": "sense.input.keyboard-interrupt-count",
            "state": "verified",
            "sample": 7,
            "kind": "counter",
        }
    # The sample must never expose device paths or key content.
    with patch("mishe_tauftauf.discovery._read", side_effect=with_interrupts):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    assert "/dev/input" not in str(observed["sense.input.keyboard-interrupt-count"]["sample"])

def test_thermal_hwmon_is_deterministic_and_real_host_is_observational(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    chip = tmp_path / "chip"
    chip.mkdir()
    valid = chip / "temp1_input"
    malformed = chip / "temp2_input"
    valid.write_text("42500\n", encoding="utf-8")
    malformed.write_text("not-a-number\n", encoding="utf-8")
    (chip / "name").write_text("testchip\n", encoding="utf-8")
    with patch("mishe_tauftauf.discovery._thermal_slots", return_value=[valid, malformed]):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    assert observed["sense.thermal.hwmon"] == {
        "id": "sense.thermal.hwmon", "state": "verified",
        "sample": "testchip:temp1=42.5C",
        "identity": [{"channel": "testchip:temp1", "parent": None}], "kind": "read",
    }

    real = discovery._thermal_slots(Path("/sys/class/hwmon"))
    readable = [
        slot for slot in real
        if (value := discovery._read(slot, 64)) is not None
        and value.strip().lstrip("-").isdigit()
        and -273150 <= int(value.strip()) <= 200000
    ]
    if readable:
        with patch("mishe_tauftauf.discovery._thermal_slots", return_value=readable):
            observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
        assert observed["sense.thermal.hwmon"]["state"] == "verified"
    with patch("mishe_tauftauf.discovery._thermal_slots", return_value=[]):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    assert observed["sense.thermal.hwmon"]["state"] == "unknown"
    assert observed["sense.thermal.hwmon"]["sample"] == "no readable hwmon temperature sensor"


def test_thermal_hwmon_reports_chip_name_and_skips_malformed_sensor(tmp_path: Path) -> None:

    chip = tmp_path / "chip"
    chip.mkdir()
    synthetic = (chip / "temp1_input", chip / "temp2_input")
    for slot, value in zip(synthetic, ("42500\n", "not-a-number\n")):
        slot.write_text(value, encoding="utf-8")
    (chip / "name").write_text("testchip\n", encoding="utf-8")
    (chip / "temp1_label").write_text("Package id 0\n", encoding="utf-8")
    with patch("mishe_tauftauf.discovery._thermal_slots", return_value=list(synthetic)):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    reading = observed["sense.thermal.hwmon"]
    assert reading["state"] == "verified"
    assert reading["sample"] == "testchip:temp1(Package id 0)=42.5C"
    assert reading["identity"] == [
        {"channel": "testchip:temp1(Package id 0)", "parent": None}
    ]
    # A malformed sensor must not break the read or appear in it.
    assert "not-a-number" not in str(reading["sample"])


def test_thermal_parent_identity_distinguishes_same_named_channels(tmp_path: Path) -> None:

    slots = []
    parents = []
    for name in ("nvme-a", "nvme-b"):
        chip = tmp_path / name
        chip.mkdir()
        (chip / "name").write_text("nvme\n", encoding="utf-8")
        (chip / "temp1_input").write_text("42000\n", encoding="utf-8")
        (chip / "temp1_label").write_text("Composite\n", encoding="utf-8")
        target = tmp_path / f"device-{name}"
        target.mkdir()
        (chip / "device").symlink_to(target, target_is_directory=True)
        slots.append(chip / "temp1_input")
        parents.append(str(target.resolve()))

    with patch("mishe_tauftauf.discovery._thermal_slots", return_value=slots):
        reading = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}[
            "sense.thermal.hwmon"
        ]

    # The channel itself distinguishes the two drives; the parent records the
    # device it was read from so a name change can still be reported as a move.
    assert [identity["channel"] for identity in reading["identity"]] == [
        "nvme@device-nvme-a:temp1(Composite)", "nvme@device-nvme-b:temp1(Composite)"
    ]
    assert [identity["parent"] for identity in reading["identity"]] == parents
    assert reading["sample"] == (
        "nvme@device-nvme-a:temp1(Composite)=42.0C, nvme@device-nvme-b:temp1(Composite)=42.0C"
    )
    assert len({identity["channel"] for identity in reading["identity"]}) == 2


def test_thermal_leaves_a_sole_chip_unqualified(tmp_path: Path) -> None:

    # A qualifier costs bytes on a sample line the dashboard truncates, so a chip
    # whose name no other chip shares keeps the shorter form.
    chip = tmp_path / "nvme"
    chip.mkdir()
    (chip / "name").write_text("nvme\n", encoding="utf-8")
    (chip / "temp1_input").write_text("42000\n", encoding="utf-8")
    (chip / "temp1_label").write_text("Composite\n", encoding="utf-8")
    target = tmp_path / "device-nvme"
    target.mkdir()
    (chip / "device").symlink_to(target, target_is_directory=True)

    with patch("mishe_tauftauf.discovery._thermal_slots",
               return_value=[chip / "temp1_input"]):
        reading = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}[
            "sense.thermal.hwmon"
        ]

    assert reading["identity"] == [
        {"channel": "nvme:temp1(Composite)", "parent": str(target.resolve())}
    ]
    assert reading["sample"] == "nvme:temp1(Composite)=42.0C"


def test_thermal_qualifier_falls_back_when_parent_device_is_unresolvable(tmp_path: Path) -> None:

    # The collision still has to be reported even when neither chip resolves a
    # parent device, so the qualifier falls back to a label that separates them
    # on this host rather than collapsing the two readings into one name.
    slots = []
    for name in ("nvme-a", "nvme-b"):
        chip = tmp_path / name
        chip.mkdir()
        (chip / "name").write_text("nvme\n", encoding="utf-8")
        (chip / "temp1_input").write_text("42000\n", encoding="utf-8")
        (chip / "temp1_label").write_text("Composite\n", encoding="utf-8")
        (chip / "device").symlink_to(tmp_path / "gone", target_is_directory=True)
        slots.append(chip / "temp1_input")

    with patch("mishe_tauftauf.discovery._thermal_slots", return_value=slots):
        reading = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}[
            "sense.thermal.hwmon"
        ]

    assert [identity["channel"] for identity in reading["identity"]] == [
        "nvme@nvme-a:temp1(Composite)", "nvme@nvme-b:temp1(Composite)"
    ]


def test_thermal_hwmon_skips_out_of_range_sensor_values(tmp_path: Path) -> None:

    chip = tmp_path / "chip"
    chip.mkdir()
    (chip / "name").write_text("testchip\n", encoding="utf-8")
    cases = (("999000\n", 999000), ("-300000\n", -300000), ("\n", 0))
    for text, _ in cases:
        slot = chip / "temp1_input"
        slot.write_text(text, encoding="utf-8")
        with patch("mishe_tauftauf.discovery._thermal_slots",
                   return_value=[slot]):
            observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
        reading = observed["sense.thermal.hwmon"]
        assert reading["state"] == "unknown", text
        assert reading["sample"] == "no readable hwmon temperature sensor", text


def test_cpu_busy_uses_idle_subtraction_and_includes_steal(tmp_path: Path) -> None:
    from mishe_tauftauf import discovery

    stat = tmp_path / "stat"
    original_read = discovery._read
    cases = [
        (["cpu 60 0 0 40 0 0 0 0 0\n", "cpu 120 0 0 60 0 0 0 20 0\n"], 80.0),
        (["cpu 0 0 0 0 0 0 0 0 0\n", "cpu 0 0 0 100 0 0 0 0 0\n"], 0.0),
    ]
    for samples, expected_busy in cases:
        with patch("mishe_tauftauf.discovery._read",
                   side_effect=lambda path, limit=65536: samples.pop(0) if path == stat else original_read(path, limit)):
            reading = discovery._cpu_busy(path=stat, samples=2, interval=0)
        assert reading == {"busy": expected_busy, "idle": 100.0 - expected_busy}

    for samples in (
        ["", "cpu 10 0 0 20 0 0 0 0 0\n"],
        ["\n", "cpu 10 0 0 20 0 0 0 0 0\n"],
        ["cpu 10 0 0 10 0 0 0 0 0\n", "cpu 9 0 0 20 0 0 0 0 0\n"],
        ["cpu 10 0 0 10 0 0 0 0 0\n", "cpu 10 0 0 10 0 0 0 0 0\n"],
    ):
        with patch("mishe_tauftauf.discovery._read",
                   side_effect=lambda path, limit=65536: samples.pop(0) if path == stat else original_read(path, limit)):
            assert _cpu_busy(path=stat, samples=2, interval=0) == {}

def test_cpu_busy_sample_is_short_window_and_unreadable_is_unknown(tmp_path: Path) -> None:

    observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    reading = observed["sense.proc.cpu-busy"]
    assert reading["kind"] == "read"
    assert reading["state"] in {"verified", "unknown"}
    if reading["state"] == "verified":
        assert "short-window=0.1s" in str(reading["sample"])
        assert "busy=" in str(reading["sample"])
        assert "idle=" in str(reading["sample"])
    with patch("mishe_tauftauf.discovery._cpu_busy", return_value={"busy": 100.0, "idle": 0.0}):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    assert observed["sense.proc.cpu-busy"]["state"] == "verified"
    assert " high" in str(observed["sense.proc.cpu-busy"]["sample"])
    with patch("mishe_tauftauf.discovery._cpu_busy", return_value={}):
        observed = {row["id"]: row for row in _sample_fast(tmp_path)["observations"]}
    assert observed["sense.proc.cpu-busy"]["state"] == "unknown"
    assert observed["sense.proc.cpu-busy"]["sample"] == "/proc/stat cpu fields unavailable"
    assert observed["sense.proc.cpu-busy"]["kind"] == "read"


def _completed(stdout: str, returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")




_JOURNAL_BOOT = "a" * 32
_JOURNAL_NOW = datetime(2026, 10, 5, 12, tzinfo=timezone.utc)
_JOURNAL_UPPER = 1791201600000000


def _journal_fixture(monkeypatch, output, boots=None):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return _JOURNAL_NOW

    monkeypatch.setattr(discovery, "datetime", Clock)
    monkeypatch.setattr(discovery, "_journal_boot",
                        lambda: next(boots) if boots is not None else _JOURNAL_BOOT)
    monkeypatch.setattr(discovery, "_journal_command", lambda cmd: output)
    return discovery._journal_error_window()


def _journal_record(**fields):
    return {"__CURSOR": "cursor1", "__REALTIME_TIMESTAMP": str(_JOURNAL_UPPER),
            "_BOOT_ID": _JOURNAL_BOOT, "_TRANSPORT": "kernel", "PRIORITY": "3",
            **fields}


def _journal_bytes(*records):
    return b"".join((json.dumps(record) + "\n").encode() for record in records)


@pytest.mark.parametrize("message,expected", [
    (None, "unattributed"), ([0, 255], "unattributed"),
    ("unrelated error", "unrelated error"),
    ("Failed to resubmit video URB", "Failed to resubmit video URB"),
    ("first line\nsecond line", "first line")])
def test_journal_count_is_cursor_based_and_message_only_shapes_the_class(
        monkeypatch, message, expected):
    # A malformed message must not break the read or the count; it only decides
    # which class the entry is attributed to.
    row = _journal_record()
    if message is not None:
        row["MESSAGE"] = message
    result = _journal_fixture(monkeypatch, _journal_bytes(row))
    assert result["state"] == "verified"
    assert result["count"] == 1
    assert result["classes"] == {expected: 1}


def test_journal_groups_by_reporting_source_before_the_first_colon(monkeypatch):
    # A repeating driver message and a real fault in one window must be readable
    # apart, since the count alone is dominated by the driver.
    result = _journal_fixture(monkeypatch, _journal_bytes(
        _journal_record(__CURSOR="c1", MESSAGE="uvcvideo 1-6:1.1: Failed to resubmit video URB (-1)."),
        _journal_record(__CURSOR="c2", MESSAGE="uvcvideo 1-6:1.1: Failed to resubmit video URB (-1)."),
        _journal_record(__CURSOR="c3", MESSAGE="Memory cgroup out of memory: Killed process 101894 (mesh-capcheck)."),
        _journal_record(__CURSOR="c4", MESSAGE="Out of memory: Killed process 1 (python)."),
        _journal_record(__CURSOR="c5", MESSAGE="usb 1-6: 3:1: cannot get freq at ep 0x84")))
    assert result["state"] == "verified"
    assert result["count"] == 5
    assert result["classes"] == {"uvcvideo 1-6:1.1": 2, "Memory cgroup out of memory": 1,
                                 "Out of memory": 1, "usb 1-6": 1}
    assert sum(result["classes"].values()) == result["count"]
    # Largest first, so the dominant class leads the line a reader scans.
    assert result["sample"] == ("last-10min kernel-error-count=5 uvcvideo 1-6:1.1=2 "
                                "Memory cgroup out of memory=1 Out of memory=1 usb 1-6=1")


def test_journal_sample_names_the_largest_classes_and_folds_the_tail(monkeypatch):
    limit = discovery.KERNEL_SOURCE_LIMIT
    rows = [_journal_record(__CURSOR=f"c{index}", MESSAGE=f"source{index}: failed")
            for index in range(limit + 2)]
    result = _journal_fixture(monkeypatch, _journal_bytes(*rows))
    assert result["count"] == limit + 2
    assert len(result["classes"]) == limit + 2
    assert f"source{limit - 1}=1" in result["sample"]
    assert f"source{limit}=1" not in result["sample"]
    assert "other=2" in result["sample"]


@pytest.mark.parametrize("offset,verified", [
    (-600000001, False), (-600000000, True), (0, True), (1, False)])
def test_journal_window_validates_exact_microsecond_boundaries(monkeypatch, offset, verified):
    row = _journal_record(__REALTIME_TIMESTAMP=str(_JOURNAL_UPPER + offset))
    result = _journal_fixture(monkeypatch, _journal_bytes(row))
    assert result["state"] == ("verified" if verified else "unknown")
    if verified:
        assert result["count"] == 1


@pytest.mark.parametrize("fields", [
    {"_TRANSPORT": "syslog"}, {"_BOOT_ID": "b" * 32}, {"PRIORITY": "4"},
    {"PRIORITY": ["3"]}, {"__CURSOR": ""}, {"__CURSOR": ["x"]},
    {"__REALTIME_TIMESTAMP": ["1"]}, {"__REALTIME_TIMESTAMP": "-1"},
    {"_TRANSPORT": ["kernel"]}, {"_BOOT_ID": [_JOURNAL_BOOT]}])
def test_journal_invalid_scope_or_identity_is_unknown(monkeypatch, fields):
    result = _journal_fixture(monkeypatch, _journal_bytes(_journal_record(**fields)))
    assert result["state"] == "unknown"
    assert "count" not in result


@pytest.mark.parametrize("field", list(_journal_record()))
def test_journal_missing_metadata_is_unknown(monkeypatch, field):
    row = _journal_record()
    del row[field]
    assert _journal_fixture(monkeypatch, _journal_bytes(row))["state"] == "unknown"


@pytest.mark.parametrize("output", [None, b"{\n", b"[]\n", b"\xff\n",
                                   _journal_bytes(_journal_record(), _journal_record())])
def test_journal_failed_or_invalid_acquisition_never_verifies_zero(monkeypatch, output):
    result = _journal_fixture(monkeypatch, output)
    assert result["state"] == "unknown"
    assert "count" not in result


def test_journal_empty_complete_window_and_distinct_entries(monkeypatch):
    result = _journal_fixture(monkeypatch, b"")
    assert result["state"] == "verified"
    assert result["count"] == 0
    result = _journal_fixture(monkeypatch, _journal_bytes(
        _journal_record(), _journal_record(__CURSOR="cursor2", PRIORITY="0")))
    assert result["count"] == 2


@pytest.mark.parametrize("boots", [[None], [_JOURNAL_BOOT, "b" * 32],
                                   [_JOURNAL_BOOT, None]])
def test_journal_boot_loss_or_change_invalidates_even_empty_output(monkeypatch, boots):
    assert _journal_fixture(monkeypatch, b"", iter(boots))["state"] == "unknown"


def test_journal_monotonic_regression_invalidates_output(monkeypatch):
    clock = iter([20, 19])
    monkeypatch.setattr(discovery, "time", _TimeShim(monotonic_ns=lambda: next(clock)))
    assert _journal_fixture(monkeypatch, b"")["state"] == "unknown"


def test_journal_command_rejects_incomplete_and_over_cap_output() -> None:
    import sys
    with patch("mishe_tauftauf.discovery._JOURNAL_OUTPUT_CAP", 4):
        assert discovery._journal_command([sys.executable, "-c", "print('x')"]) == b"x\n"
        assert discovery._journal_command([sys.executable, "-c", "print('x', end='')"]) is None
        assert discovery._journal_command(
            [sys.executable, "-c", "import sys; sys.stdout.write('12345')"]) is None


def test_journal_cleanup_wait_uses_only_remaining_deadline() -> None:
    class Child:
        killed = False
        wait_timeout = None

        def poll(self):
            return None

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            self.wait_timeout = timeout
            raise subprocess.TimeoutExpired(["journalctl"], timeout)

    child = Child()
    with patch("mishe_tauftauf.discovery.time", _TimeShim(monotonic=lambda: 10.0)):
        discovery._kill_journal_process(child, 10.25)
    assert child.killed
    assert child.wait_timeout == 0.25


def _unit_failure_record(**fields):
    return {"__CURSOR": "cursor1", "__REALTIME_TIMESTAMP": str(_JOURNAL_UPPER),
            "_BOOT_ID": _JOURNAL_BOOT, "SYSLOG_IDENTIFIER": "systemd",
            "MESSAGE": "cron.service: Failed with result 'oom-kill'.", **fields}


_PLANT_UNIT = "mishe-wake@discover.service"       # a unit this runtime generated


def _unit_failure_fixture(monkeypatch, output, boots=None, restart_context=None):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return _JOURNAL_NOW

    monkeypatch.setattr(discovery, "datetime", Clock)
    monkeypatch.setattr(discovery, "_journal_boot",
                        lambda: next(boots) if boots is not None else _JOURNAL_BOOT)
    monkeypatch.setattr(discovery, "_journal_command", lambda cmd: output)
    monkeypatch.setattr(discovery, "_unit_restart_context",
                        lambda units: {u: restart_context[u] for u in units
                                       if restart_context and u in restart_context})
    return discovery._journal_unit_failure_window(Path("/nonexistent"))


def test_unit_failure_counts_plant_units_and_discloses_foreign(monkeypatch):
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(
            MESSAGE=f"{_PLANT_UNIT}: Failed with result 'oom-kill'."),
        _unit_failure_record(__CURSOR="cursor2",
                             MESSAGE="tmux-spawn-9f2c1.scope: Failed with result 'oom-kill'."),
        _unit_failure_record(__CURSOR="cursor3",
                             MESSAGE="mishe-cleaner-recovered.service: Failed with result 'oom-kill'."),
        _unit_failure_record(__CURSOR="cursor4",
                             MESSAGE="mesh-pull-t1.service: Failed with result 'exit-code'.")))
    assert result["state"] == "verified"
    # A foreign service that shares the ``mishe-`` prefix, and another node's
    # test transient, are disclosed, not counted as this plant's failures.
    assert result["count"] == 1
    assert result["classes"] == {"oom-kill": 1}
    assert result["units"] == {_PLANT_UNIT: 1}
    assert result["foreign_units"] == {"mishe-cleaner-recovered.service": 1,
                                       "mesh-pull-t1.service": 1, "tmux-spawn-9f2c1.scope": 1}
    assert result["sample"] == ("last-10min unit-failure-count=1 oom-kill=1 "
                                "foreign=mesh-pull-t1.service:1,mishe-cleaner-recovered.service:1,tmux-spawn-9f2c1.scope:1")


def test_unit_failure_counts_a_plant_unit_name_containing_a_colon(monkeypatch):
    # systemd.unit(5) allows ':' in a unit name prefix.
    unit = "mishe-producer-foo:bar.service"
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(MESSAGE=f"{unit}: Failed with result 'exit-code'.")))
    assert result["state"] == "verified"
    assert result["units"] == {unit: 1}
    assert result["classes"] == {"exit-code": 1}




def test_unit_failure_ignores_records_that_are_not_unit_failures(monkeypatch):
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(MESSAGE="Started Daily apt download activities."),
        _unit_failure_record(__CURSOR="cursor2", MESSAGE="Failed to start Foo.")))
    assert result["state"] == "verified"
    assert result["count"] == 0
    assert result["sample"] == "last-10min unit-failure-count=0"


def test_unit_failure_empty_complete_window_verifies_zero(monkeypatch):
    result = _unit_failure_fixture(monkeypatch, b"")
    assert result["state"] == "verified"
    assert result["count"] == 0


@pytest.mark.parametrize("fields", [
    {"_BOOT_ID": "b" * 32}, {"SYSLOG_IDENTIFIER": "kernel"}, {"__CURSOR": ""},
    {"__CURSOR": ["x"]}, {"__REALTIME_TIMESTAMP": ["1"]},
    {"__REALTIME_TIMESTAMP": "-1"}, {"SYSLOG_IDENTIFIER": ["systemd"]}])
def test_unit_failure_invalid_scope_or_identity_is_unknown(monkeypatch, fields):
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(**fields)))
    assert result["state"] == "unknown"
    assert "count" not in result


def test_unit_failure_duplicate_cursor_is_unknown(monkeypatch):
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(), _unit_failure_record()))
    assert result["state"] == "unknown"


def test_unit_failure_boot_loss_or_change_invalidates(monkeypatch):
    assert _unit_failure_fixture(monkeypatch, b"", iter([None]))["state"] == "unknown"
    assert _unit_failure_fixture(
        monkeypatch, b"", iter([_JOURNAL_BOOT, "b" * 32]))["state"] == "unknown"


def test_unit_failure_incomplete_output_is_unknown(monkeypatch):
    assert _unit_failure_fixture(monkeypatch, None)["state"] == "unknown"


@pytest.mark.parametrize("offset,verified", [
    (-600000001, False), (-600000000, True), (0, True), (1, False)])
def test_unit_failure_window_validates_exact_boundaries(monkeypatch, offset, verified):
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(__REALTIME_TIMESTAMP=str(_JOURNAL_UPPER + offset))))
    assert result["state"] == ("verified" if verified else "unknown")

def test_unit_failure_includes_restart_context_in_sample(monkeypatch):
    unit = _PLANT_UNIT + f""
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(MESSAGE=f"{unit}: Failed with result 'exit-code'.")),
        restart_context={unit: {"restarts": 1, "active": "running"}})
    assert result["state"] == "verified"
    assert result["unit_context"] == {unit: {"restarts": 1, "active": "running"}}
    assert f"{unit}:restarts=1,active=running" in result["sample"]


def test_unit_failure_omits_restart_context_when_unavailable(monkeypatch):
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(
            MESSAGE=f"{_PLANT_UNIT}: Failed with result 'exit-code'.")))
    assert result["state"] == "verified"
    assert result["unit_context"] == {}
    assert "restarts=" not in result["sample"]


def test_unit_failure_never_attaches_restart_context_to_a_foreign_unit(monkeypatch):
    # Restart context is looked up for plant-owned units only: a foreign
    # failure is disclosed, but must not gain a restarts= clause even when
    # systemctl would report one for it.
    unit = "mishe-cleaner-recovered.service"
    result = _unit_failure_fixture(monkeypatch, _journal_bytes(
        _unit_failure_record(MESSAGE=f"{unit}: Failed with result 'exit-code'.")),
        restart_context={unit: {"restarts": 114, "active": "running"}})
    assert result["state"] == "verified"
    assert result["unit_context"] == {}
    assert "restarts=" not in result["sample"]
    assert result["foreign_units"] == {unit: 1}


def test_unit_restart_context_queries_systemctl(monkeypatch):
    calls = []
    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        class Result:
            returncode = 0
            stdout = "Id=mesh-cleaner.service\nNRestarts=1\nActiveState=running\nLoadState=loaded\n\n"
        return Result()
    monkeypatch.setattr(discovery.subprocess, "run", fake_run)
    result = discovery._unit_restart_context(["mesh-cleaner.service"])
    assert result == {"mesh-cleaner.service": {"restarts": 1, "active": "running"}}
    assert calls[0][:3] == ["systemctl", "--user", "show"]


def test_unit_restart_context_falls_back_to_system_scope(monkeypatch):
    calls = []
    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        class Result:
            returncode = 0
            if "--user" in cmd:
                stdout = ("Id=cron.service\nNRestarts=0\nActiveState=inactive\n"
                          "LoadState=not-found\n\n")
            else:
                stdout = ("Id=cron.service\nNRestarts=0\nActiveState=active\n"
                          "LoadState=loaded\n\n")
        return Result()
    monkeypatch.setattr(discovery.subprocess, "run", fake_run)
    result = discovery._unit_restart_context(["cron.service"])
    assert result == {"cron.service": {"restarts": 0, "active": "active"}}
    assert len(calls) == 2
    assert "--user" in calls[0]
    assert "--user" not in calls[1]


def test_unit_restart_context_returns_empty_on_timeout(monkeypatch):
    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 5)
    monkeypatch.setattr(discovery.subprocess, "run", fake_run)
    result = discovery._unit_restart_context(["mesh-cleaner.service"])
    assert result == {}


def test_unit_restart_context_skips_nonzero_returncode(monkeypatch):
    def fake_run(cmd, **kwargs):
        class Result:
            returncode = 1
            stdout = ""
        return Result()
    monkeypatch.setattr(discovery.subprocess, "run", fake_run)
    result = discovery._unit_restart_context(["mesh-cleaner.service"])
    assert result == {}


def test_unit_restart_context_handles_invalid_nrestarts(monkeypatch):
    def fake_run(cmd, **kwargs):
        class Result:
            returncode = 0
            stdout = ("Id=mesh-cleaner.service\nNRestarts=abc\nActiveState=active\n"
                      "LoadState=loaded\n\n")
        return Result()
    monkeypatch.setattr(discovery.subprocess, "run", fake_run)
    result = discovery._unit_restart_context(["mesh-cleaner.service"])
    assert result == {"mesh-cleaner.service": {"restarts": 0, "active": "active"}}


def test_unit_restart_context_skips_block_without_id(monkeypatch):
    def fake_run(cmd, **kwargs):
        class Result:
            returncode = 0
            stdout = "NRestarts=0\nActiveState=active\nLoadState=loaded\n\n"
        return Result()
    monkeypatch.setattr(discovery.subprocess, "run", fake_run)
    result = discovery._unit_restart_context(["mesh-cleaner.service"])
    assert result == {}


def test_unit_restart_context_empty_units_returns_empty():
    result = discovery._unit_restart_context([])
    assert result == {}




def _write_patch(home: Path, name: str, record: object) -> None:
    store = home / "patches"
    store.mkdir(parents=True, exist_ok=True)
    (store / name).write_text(json.dumps(record) + "\n", encoding="utf-8")


def test_ledger_invariant_clean_store(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True})
    _write_patch(home, "b.json", {"phase": "reverted", "delivery_verified": False})
    _write_patch(home, "c.json", {"phase": "review-refused", "delivery_verified": False})
    _write_patch(home, "d.json", {"phase": "reviewed"})
    result = discovery._ledger_delivery_invariant(home)
    assert result["state"] == "verified"
    assert result["sample"] == "violations=0 records=4 bool_dv=3"
    assert result["violations"] == {}
    assert result["records"] == 4
    assert result["bool_dv"] == 3


def test_ledger_invariant_flags_phase_outside_set(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True})
    _write_patch(home, "b.json", {"phase": "reviewed", "delivery_verified": True})
    _write_patch(home, "c.json", {"phase": "prepared", "delivery_verified": False})
    result = discovery._ledger_delivery_invariant(home)
    assert result["state"] == "verified"
    assert result["sample"] == "violations=prepared:1 reviewed:1 records=3 bool_dv=3"
    assert result["violations"] == {"reviewed": 1, "prepared": 1}


def test_ledger_invariant_aggregates_same_phase(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "reviewed", "delivery_verified": True})
    _write_patch(home, "b.json", {"phase": "reviewed", "delivery_verified": False})
    result = discovery._ledger_delivery_invariant(home)
    assert result["sample"] == "violations=reviewed:2 records=2 bool_dv=2"
    assert result["violations"] == {"reviewed": 2}


def test_ledger_invariant_missing_store_is_unknown(tmp_path):
    result = discovery._ledger_delivery_invariant(tmp_path / "site")
    assert result["state"] == "unknown"
    assert result["sample"] == "patch store unavailable"
    assert result["records"] == 0
    assert result["bool_dv"] == 0


def test_ledger_invariant_empty_store_is_unknown(tmp_path):
    (tmp_path / "site" / "patches").mkdir(parents=True)
    result = discovery._ledger_delivery_invariant(tmp_path / "site")
    assert result["state"] == "unknown"
    assert result["sample"] == "records=0 bool_dv=0"


def test_ledger_invariant_unreadable_record_is_unknown(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True})
    (home / "patches" / "broken.json").write_text("not json\n", encoding="utf-8")
    result = discovery._ledger_delivery_invariant(home)
    assert result["state"] == "unknown"
    assert result["sample"] == "records=1 bool_dv=1 unreadable=broken.json"

def test_ledger_invariant_unreadable_record_keeps_detected_violation(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "reviewed", "delivery_verified": True})
    (home / "patches" / "broken.json").write_text("not json\n", encoding="utf-8")
    result = discovery._ledger_delivery_invariant(home)
    assert result["state"] == "unknown"
    assert result["sample"] == ("records=1 bool_dv=1 unreadable=broken.json "
                                "violations=reviewed:1")
    assert result["violations"] == {"reviewed": 1}


def test_ledger_invariant_non_boolean_dv_ignored(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "reviewed", "delivery_verified": "yes"})
    _write_patch(home, "b.json", {"phase": "reviewed", "delivery_verified": None})
    result = discovery._ledger_delivery_invariant(home)
    assert result["state"] == "verified"
    assert result["sample"] == "violations=0 records=2 bool_dv=0"


def test_ledger_invariant_review_refused_dv_accepted(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "culture-audit-repair.json",
                 {"phase": "review-refused", "delivery_verified": False})
    result = discovery._ledger_delivery_invariant(home)
    assert result["state"] == "verified"
    assert result["sample"] == "violations=0 records=1 bool_dv=1"


def test_ledger_invariant_missing_phase_counts_as_unknown(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"delivery_verified": True})
    result = discovery._ledger_delivery_invariant(home)
    assert result["state"] == "verified"
    assert result["sample"] == "violations=unknown:1 records=1 bool_dv=1"
    assert result["violations"] == {"unknown": 1}

def test_dv_binding_clean_store(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True,
                                  "verification": {"command": "x", "exit": 0}})
    _write_patch(home, "b.json", {"phase": "reverted", "delivery_verified": False})
    result = discovery._ledger_dv_binding(home)
    assert result["state"] == "verified"
    assert result["sample"] == "unbound=0 records=2 bool_dv=2"
    assert result["unbound"] == 0


def test_dv_binding_flags_unbound_true(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True,
                                  "verification": {"command": "x", "exit": 0}})
    _write_patch(home, "b.json", {"phase": "applied", "delivery_verified": True})
    result = discovery._ledger_dv_binding(home)
    assert result["state"] == "drift"
    assert result["sample"] == "unbound=applied records=2 bool_dv=2"
    assert result["unbound"] == 1


def test_dv_binding_false_without_verification_not_unbound(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "reverted", "delivery_verified": False})
    result = discovery._ledger_dv_binding(home)
    assert result["state"] == "verified"
    assert result["sample"] == "unbound=0 records=1 bool_dv=1"
    assert result["unbound"] == 0


def test_dv_binding_non_boolean_dv_ignored(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": "yes"})
    result = discovery._ledger_dv_binding(home)
    assert result["state"] == "verified"
    assert result["sample"] == "unbound=0 records=1 bool_dv=0"


def test_dv_binding_missing_store_is_unknown(tmp_path):
    result = discovery._ledger_dv_binding(tmp_path / "site")
    assert result["state"] == "unknown"
    assert result["sample"] == "patch store unavailable"


def test_dv_binding_empty_store_is_unknown(tmp_path):
    (tmp_path / "site" / "patches").mkdir(parents=True)
    result = discovery._ledger_dv_binding(tmp_path / "site")
    assert result["state"] == "unknown"
    assert result["sample"] == "records=0 bool_dv=0"


def test_dv_binding_unreadable_record_keeps_detected_unbound(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True})
    (home / "patches" / "broken.json").write_text("not json\n", encoding="utf-8")
    result = discovery._ledger_dv_binding(home)
    assert result["state"] == "unknown"
    assert result["sample"] == ("records=1 bool_dv=1 unreadable=broken.json "
                                "unbound=applied")
    assert result["unbound"] == 1


def test_ledger_readings_share_one_patch_store_read(tmp_path, monkeypatch):
    """sample() reads the patch store once: both ledger readings use the same projection."""
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True,
                                 "verification": {"command": "x", "exit": 0}})
    reads = []
    original = discovery._patch_records

    def counting(home_path):
        reads.append(home_path)
        return original(home_path)

    monkeypatch.setattr(discovery, "_patch_records", counting)
    shared = discovery._patch_records(home)
    invariant = discovery._ledger_delivery_invariant(home, shared)
    binding = discovery._ledger_dv_binding(home, shared)
    assert reads == [home]
    assert invariant["records"] == binding["records"] == 1
    assert invariant["bool_dv"] == binding["bool_dv"] == 1


def test_patch_records_projection_matches_full_read_and_caches_unchanged(tmp_path, monkeypatch):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True,
                                  "verification": {"command": "x", "exit": 0}})
    _write_patch(home, "b.json", {"phase": "reverted", "delivery_verified": False})
    (home / "patches" / "broken.json").write_text("not json\n", encoding="utf-8")
    (home / "patches" / "list.json").write_text("[1, 2]\n", encoding="utf-8")
    first = discovery._patch_records(home)
    assert first == (
        [{"phase": "applied", "delivery_verified": True, "verified_dict": True},
         {"phase": "reverted", "delivery_verified": False, "verified_dict": False}],
        ["broken.json", "list.json"],
    )
    assert (home / "patches.projection-cache.json").is_file()

    store = home / "patches"
    patch_reads = []
    writes = []
    real_read_text = Path.read_text
    real_write = discovery._write_state_json

    def counting_read(self, *args, **kwargs):
        if self.parent == store:
            patch_reads.append(self.name)
        return real_read_text(self, *args, **kwargs)

    def counting_write(path, payload, **kwargs):
        writes.append(path)
        return real_write(path, payload, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read)
    monkeypatch.setattr(discovery, "_write_state_json", counting_write)
    second = discovery._patch_records(home)
    assert second == first
    assert patch_reads == []
    assert writes == []


def test_patch_records_cache_rereads_changed_added_and_deleted_files(tmp_path, monkeypatch):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True})
    _write_patch(home, "b.json", {"phase": "reverted", "delivery_verified": False})
    discovery._patch_records(home)

    path = home / "patches" / "a.json"
    path.write_text(json.dumps({"phase": "reviewed", "delivery_verified": True}),
                    encoding="utf-8")
    before = path.stat().st_mtime_ns
    os.utime(path, ns=(before, before + 1_000_000))
    (home / "patches" / "b.json").unlink()
    _write_patch(home, "c.json", {"phase": "prepared", "delivery_verified": False})

    store = home / "patches"
    patch_reads = []
    real_read_text = Path.read_text

    def counting_read(self, *args, **kwargs):
        if self.parent == store:
            patch_reads.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read)
    records, unreadable = discovery._patch_records(home)
    assert sorted(patch_reads) == ["a.json", "c.json"]
    assert unreadable == []
    assert sorted(records, key=lambda row: row["phase"]) == [
        {"phase": "prepared", "delivery_verified": False, "verified_dict": False},
        {"phase": "reviewed", "delivery_verified": True, "verified_dict": False},
    ]


def test_patch_records_cache_ignores_malformed_cache_and_repairs(tmp_path):
    home = tmp_path / "site"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True})
    expected = discovery._patch_records(home)
    cache = home / "patches.projection-cache.json"
    cache.write_text("not json\n", encoding="utf-8")
    assert discovery._patch_records(home) == expected
    assert json.loads(cache.read_text(encoding="utf-8"))["version"] == 1
    cache.write_text(json.dumps({
        "version": 1,
        "files": {"a.json": {"mtime_ns": 1, "size": 1, "record": {"phase": "broken",
                                                                  "delivery_verified": True,
                                                                  "verified_dict": "yes"}}},
    }), encoding="utf-8")
    assert discovery._patch_records(home) == expected
    cache.write_text(json.dumps({"version": 2, "files": {}}), encoding="utf-8")
    assert discovery._patch_records(home) == expected


def test_patch_records_cache_keeps_unreadable_evidence_until_file_changes(tmp_path, monkeypatch):
    home = tmp_path / "site"
    (home / "patches").mkdir(parents=True)
    broken = home / "patches" / "broken.json"
    broken.write_text("not json\n", encoding="utf-8")
    assert discovery._patch_records(home) == ([], ["broken.json"])

    store = home / "patches"
    patch_reads = []
    real_read_text = Path.read_text

    def counting_read(self, *args, **kwargs):
        if self.parent == store:
            patch_reads.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read)
    assert discovery._patch_records(home) == ([], ["broken.json"])
    assert patch_reads == []

    monkeypatch.setattr(Path, "read_text", real_read_text)
    broken.write_text(json.dumps({"phase": "applied", "delivery_verified": False}),
                      encoding="utf-8")
    before = broken.stat().st_mtime_ns
    os.utime(broken, ns=(before, before + 1_000_000))
    assert discovery._patch_records(home) == (
        [{"phase": "applied", "delivery_verified": False, "verified_dict": False}], [])


def test_patch_records_cache_does_not_store_file_changed_during_read(tmp_path, monkeypatch):
    home = tmp_path / "site"
    path = home / "patches" / "a.json"
    _write_patch(home, "a.json", {"phase": "applied", "delivery_verified": True})
    real_read_text = Path.read_text

    def racing_read(self, *args, **kwargs):
        text = real_read_text(self, *args, **kwargs)
        if self == path:
            self.write_text(json.dumps({"phase": "reverted", "delivery_verified": True,
                                        "extra": 1}), encoding="utf-8")
        return text

    monkeypatch.setattr(Path, "read_text", racing_read)
    records, unreadable = discovery._patch_records(home)
    assert unreadable == []
    assert records == [{"phase": "applied", "delivery_verified": True, "verified_dict": False}]
    cache_path = home / "patches.projection-cache.json"
    cached = (json.loads(cache_path.read_text(encoding="utf-8"))
              if cache_path.is_file() else {"files": {}})
    assert "a.json" not in cached["files"]

    monkeypatch.setattr(Path, "read_text", real_read_text)
    assert discovery._patch_records(home) == (
        [{"phase": "reverted", "delivery_verified": True, "verified_dict": False}], [])


def _write_pin(home: Path, sha: str, *, source: object = "auto") -> None:
    """Write a runtime pin; ``source`` ``auto`` creates a present release dir,
    a string is written as named (existing or not), and ``None`` omits it."""
    (home / "health").mkdir(parents=True, exist_ok=True)
    record = {"version": 1, "sha": sha}
    if source == "auto":
        release = home / "releases"
        release.mkdir(parents=True, exist_ok=True)
        record["source"] = str(release)
    elif source is not None:
        record["source"] = source
    (home / "health" / "runtime-release.json").write_text(
        json.dumps(record), encoding="utf-8")


def _mock_pin_git(monkeypatch, head_sha: str, lag: int, oldest_time: str) -> None:
    class _FakeGit:
        TimeoutExpired = subprocess.TimeoutExpired

        def run(self, cmd, **kwargs):
            if cmd[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(cmd, 0, head_sha, "")
            if cmd[:3] == ["git", "merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:3] == ["git", "rev-list", "--count"]:
                return subprocess.CompletedProcess(cmd, 0, str(lag), "")
            if cmd[:3] == ["git", "log", "--format=%cI"]:
                return subprocess.CompletedProcess(cmd, 0, oldest_time, "")
            if cmd[:4] == ["git", "log", "--oneline", "-L"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected git command: {cmd}")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())

def _mock_staleness(monkeypatch, ids: list[str] | None = None,
                     err: str | None = None) -> None:
    """Mock ``_served_staleness`` so pin-lag tests don't invoke git log -L."""
    monkeypatch.setattr(
        discovery, "_served_staleness",
        lambda checkout, pin, head: (ids or [], err))


class _FakeEmitterGit:
    """Fake git for ``_served_staleness``: serves committed bytes and log -L."""

    def __init__(self, committed: dict[str, str], changed: set[str]):
        self.committed = committed      # rel path -> committed bytes
        self.changed = changed          # rel paths whose producing unit changed
        self.specs: list[str] = []

    def run(self, cmd, **kwargs):
        if cmd[:2] == ["git", "show"]:
            rel = cmd[2].split(":", 1)[1]
            if rel not in self.committed:
                return subprocess.CompletedProcess(cmd, 128, "", "fatal: missing")
            return subprocess.CompletedProcess(cmd, 0, self.committed[rel], "")
        if cmd[:4] == ["git", "log", "--oneline", "-L"]:
            self.specs.append(cmd[4])
            rel = cmd[4].split(":", 1)[1]
            body = "abc1234 touch producer\n" if rel in self.changed else ""
            return subprocess.CompletedProcess(cmd, 0, body, "")
        raise AssertionError(f"unexpected git command: {cmd}")


def test_served_staleness_names_module_level_sense_in_peer_emitter(tmp_path, monkeypatch):
    """A ``sense.*`` id defined as a module-level constant in a peer emitter is
    named when a function that references it changed after the pin.

    ``body_perception`` defines ``sense.body.redmi10``/``.light`` as module-level
    constants; the scan must attribute those to their referencing producers
    instead of skipping them for having no enclosing function.
    """
    body_src = (
        'SENSE_ID = "sense.body.redmi10"\n'
        '\n'
        '\n'
        'def read_redmi10():\n'
        '    return {"id": SENSE_ID}\n')
    git = _FakeEmitterGit(
        {"src/mishe_tauftauf/discovery.py": 'def sample():\n    return "sense.inline.only"\n',
         "src/mishe_tauftauf/body_perception.py": body_src},
        changed={"src/mishe_tauftauf/body_perception.py"})
    monkeypatch.setattr(discovery, "subprocess", git)

    ids, err = discovery._served_staleness(tmp_path, "a" * 40, "b" * 40)
    assert err is None
    assert ids == ["sense.body.redmi10"]
    assert any(s.endswith(":src/mishe_tauftauf/body_perception.py") for s in git.specs)


def test_served_staleness_uses_committed_bytes_not_dirty_worktree(tmp_path, monkeypatch):
    """Line numbers come from the committed emitter, so a dirty worktree cannot
    shift them and misattribute staleness to unrelated senses."""
    src = tmp_path / "src" / "mishe_tauftauf"
    src.mkdir(parents=True)
    # The worktree copy has 40 extra lines that would shift every later line.
    (src / "discovery.py").write_text(
        "# dirty local edit\n" * 40 + 'def sample():\n    return "sense.inline.only"\n',
        encoding="utf-8")
    git = _FakeEmitterGit(
        {"src/mishe_tauftauf/discovery.py": 'def sample():\n    return "sense.inline.only"\n',
         "src/mishe_tauftauf/body_perception.py": 'SENSE_ID = "sense.body.redmi10"\n'},
        changed={"src/mishe_tauftauf/discovery.py"})
    monkeypatch.setattr(discovery, "subprocess", git)

    ids, err = discovery._served_staleness(tmp_path, "a" * 40, "b" * 40)
    assert err is None
    assert ids == ["sense.inline.only"]
    # Traced range is the committed file's line 2, not the worktree's line 42.
    assert "2,2:src/mishe_tauftauf/discovery.py" in git.specs


def test_served_staleness_unreadable_emitter_is_unknown(tmp_path, monkeypatch):
    """An emitter that cannot be read at HEAD fails closed."""
    git = _FakeEmitterGit({}, changed=set())
    monkeypatch.setattr(discovery, "subprocess", git)
    ids, err = discovery._served_staleness(tmp_path, "a" * 40, "b" * 40)
    assert ids == []
    assert err == "emitter unreadable"


def test_served_staleness_undecodable_emitter_is_unknown(tmp_path, monkeypatch):
    """Non-UTF-8 emitter bytes fail closed instead of crashing the whole scan."""
    class _FakeGit:
        def run(self, cmd, **kwargs):
            if cmd[:2] == ["git", "show"]:
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
            raise AssertionError(f"unexpected git command: {cmd}")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())
    ids, err = discovery._served_staleness(tmp_path, "a" * 40, "b" * 40)
    assert ids == []
    assert err == "emitter unreadable"


def test_pin_lag_equal_to_head(tmp_path, monkeypatch):
    home = tmp_path / "site"
    sha = "a" * 40
    _write_pin(home, sha)
    _mock_pin_git(monkeypatch, sha, 0, "")
    result = discovery._runtime_pin_lag(home)
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={sha[:7]} head={sha[:7]} lag=0 stale_senses=0"
    assert result["lag"] == 0


def test_pin_lag_behind_head(tmp_path, monkeypatch):
    home = tmp_path / "site"
    pin = "a" * 40
    head = "b" * 40
    _write_pin(home, pin)
    oldest = "2026-10-06T16:00:00+00:00\n2026-10-06T17:00:00+00:00"
    _mock_pin_git(monkeypatch, head, 3, oldest)
    _mock_staleness(monkeypatch, [])
    now = datetime(2026, 10, 6, 18, 0, 0, tzinfo=timezone.utc)
    result = discovery._runtime_pin_lag(home, now=now)
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={pin[:7]} head={head[:7]} lag=3 age=1h00m stale_senses=0"
    assert result["lag"] == 3
    assert result["age"] == "1h00m"


def test_pin_lag_missing_pin_file(tmp_path):
    result = discovery._runtime_pin_lag(tmp_path / "site")
    assert result["state"] == "unknown"
    assert result["sample"] == "pin file unavailable"


def test_pin_lag_pin_not_ancestor(tmp_path, monkeypatch):
    home = tmp_path / "site"
    pin = "a" * 40
    head = "b" * 40
    _write_pin(home, pin)

    fork = "c" * 40

    class _FakeGit:
        def run(self, cmd, **kwargs):
            if cmd[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(cmd, 0, head, "")
            if cmd[:3] == ["git", "merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            if cmd[:2] == ["git", "merge-base"]:
                return subprocess.CompletedProcess(cmd, 0, fork + "\n", "")
            if cmd[:3] == ["git", "rev-list", "--count"]:
                rng = cmd[-1]
                return subprocess.CompletedProcess(cmd, 0, "1450\n" if rng.startswith(head) else "1098\n", "")
            raise AssertionError(f"unexpected git command: {cmd}")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())
    result = discovery._runtime_pin_lag(home)
    assert result["state"] == "unknown"
    assert result["sample"] == (f"pin not an ancestor of HEAD pin={pin[:7]} head={head[:7]} "
                                f"merge-base={fork[:7]} pin-only=1450 head-only=1098")
    assert result["merge_base"] == fork[:7]
    assert result["pin_only"] == 1450
    assert result["head_only"] == 1098


def test_pin_lag_divergence_names_unavailable_probes(tmp_path, monkeypatch):
    home = tmp_path / "site"
    pin = "a" * 40
    head = "b" * 40
    _write_pin(home, pin)

    class _FakeGit:
        def run(self, cmd, **kwargs):
            if cmd[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(cmd, 0, head, "")
            if cmd[:3] == ["git", "merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            if cmd[:2] == ["git", "merge-base"]:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            return subprocess.CompletedProcess(cmd, 128, "", "fatal")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())
    result = discovery._runtime_pin_lag(home)
    assert result["state"] == "unknown"
    assert result["sample"] == (f"pin not an ancestor of HEAD pin={pin[:7]} head={head[:7]} "
                                "merge-base=unavailable pin-only=unavailable head-only=unavailable")


def test_pin_lag_git_error(tmp_path, monkeypatch):
    home = tmp_path / "site"
    _write_pin(home, "a" * 40)

    class _FakeGit:
        def run(self, cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: not a git repository")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())
    result = discovery._runtime_pin_lag(home)
    assert result["state"] == "unknown"
    assert "git error" in result["sample"]


def test_pin_lag_release_source_missing_is_unknown(tmp_path, monkeypatch):
    """The pinned release directory is the bytes the services import: a stat
    miss is its own UNKNOWN even though the commit relation still computes."""
    home = tmp_path / "site"
    sha = "a" * 40
    missing = home / "releases" / sha
    _write_pin(home, sha, source=str(missing))
    _mock_pin_git(monkeypatch, sha, 0, "")
    result = discovery._runtime_pin_lag(home)
    assert result["state"] == "unknown"
    assert result["sample"] == f"pin={sha[:7]} release-source-missing path={missing}"
    assert result["source"] == str(missing)


def test_pin_lag_release_source_present_reads_the_lag(tmp_path, monkeypatch):
    home = tmp_path / "site"
    pin = "a" * 40
    head = "b" * 40
    present = tmp_path / "present-release"
    present.mkdir()
    _write_pin(home, pin, source=str(present))
    _mock_pin_git(monkeypatch, head, 3, "2026-10-06T16:00:00+00:00")
    _mock_staleness(monkeypatch, [])
    now = datetime(2026, 10, 6, 18, 0, 0, tzinfo=timezone.utc)
    result = discovery._runtime_pin_lag(home, now=now)
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={pin[:7]} head={head[:7]} lag=3 age=2h00m stale_senses=0"
    assert result["lag"] == 3


@pytest.mark.parametrize("marker", ["unnamed", "not-a-string", "empty"])
def test_pin_lag_unstatable_release_source_is_unknown(tmp_path, marker):
    """A pin record without a usable source string cannot be checked, so the
    reading says so rather than silently skipping the stat."""
    home = tmp_path / "site"
    sha = "a" * 40
    named = {"unnamed": None, "not-a-string": 42, "empty": ""}[marker]
    _write_pin(home, sha, source=named)
    result = discovery._runtime_pin_lag(home)
    assert result["state"] == "unknown"
    assert result["sample"] == "pin release source unnamed"
    assert result["pin"] == sha


def test_pin_lag_record_not_an_object_is_unknown(tmp_path):
    home = tmp_path / "site"
    (home / "health").mkdir(parents=True)
    (home / "health" / "runtime-release.json").write_text("null", encoding="utf-8")
    result = discovery._runtime_pin_lag(home)
    assert result["state"] == "unknown"
    assert result["sample"] == "pin record not an object"

def test_pin_lag_served_staleness_names_stale_senses(tmp_path, monkeypatch):
    """When _served_staleness finds pre-fix emitters, the sample names the count."""
    home = tmp_path / "site"
    pin = "a" * 40
    head = "b" * 40
    _write_pin(home, pin)
    oldest = "2026-10-06T16:00:00+00:00"
    _mock_pin_git(monkeypatch, head, 3, oldest)
    stale = ["sense.space.host-radio", "sense.coord.dm-disposition-age"]
    _mock_staleness(monkeypatch, stale)
    now = datetime(2026, 10, 6, 18, 0, 0, tzinfo=timezone.utc)
    result = discovery._runtime_pin_lag(home, now=now)
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={pin[:7]} head={head[:7]} lag=3 age=2h00m stale_senses=2"
    assert result["stale_senses"] == 2
    assert result["stale_sense_ids"] == stale


def test_pin_lag_served_staleness_error_reads_unknown(tmp_path, monkeypatch):
    """When the staleness check itself fails, the sample says so honestly."""
    home = tmp_path / "site"
    pin = "a" * 40
    head = "b" * 40
    _write_pin(home, pin)
    oldest = "2026-10-06T16:00:00+00:00"
    _mock_pin_git(monkeypatch, head, 3, oldest)
    _mock_staleness(monkeypatch, err="emitter unreadable: missing")
    now = datetime(2026, 10, 6, 18, 0, 0, tzinfo=timezone.utc)
    result = discovery._runtime_pin_lag(home, now=now)
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={pin[:7]} head={head[:7]} lag=3 age=2h00m stale_senses=unknown"
    assert result["stale_senses"] is None
    assert result["stale_sense_ids"] is None




def _stale_resident_home(tmp_path, pin_body="new", old_body="old"):
    home = tmp_path / "site"
    pin, old = "a" * 40, "b" * 40
    for sha, body in ((pin, pin_body), (old, old_body)):
        script = home / "releases" / sha / "tools" / "worker.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(body, encoding="utf-8")
    (home / "health").mkdir(parents=True, exist_ok=True)
    (home / "health" / "runtime-release.json").write_text(
        json.dumps({"version": 1, "sha": pin,
                    "source": str(home / "releases" / pin)}), encoding="utf-8")
    return home, pin, old


def test_stale_resident_code_names_a_changed_old_release_worker(tmp_path):
    home, pin, old = _stale_resident_home(tmp_path)
    result = discovery._runtime_stale_resident_code(
        home, cmdlines={42: f"python {home}/releases/{old}/tools/worker.py"})
    assert result["state"] == "drift"
    assert result["sample"] == f"pin={pin[:7]} stale=1 checked=1 pid=42 release={old[:7]} tools/worker.py"
    assert result["stale_count"] == 1


def test_stale_resident_code_same_bytes_and_pin_workers_are_verified(tmp_path):
    home, pin, old = _stale_resident_home(tmp_path, pin_body="same", old_body="same")
    result = discovery._runtime_stale_resident_code(home, cmdlines={
        42: f"python {home}/releases/{old}/tools/worker.py",
        43: f"python {home}/releases/{pin}/tools/worker.py",
        44: f"python {home}/runtime/current/tools/worker.py"})
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={pin[:7]} stale=0 checked=1"


def test_stale_resident_code_unreadable_old_release_is_unknown(tmp_path):
    home, pin, old = _stale_resident_home(tmp_path)
    (home / "releases" / old / "tools" / "worker.py").unlink()
    result = discovery._runtime_stale_resident_code(
        home, cmdlines={42: f"python {home}/releases/{old}/tools/worker.py"})
    assert result["state"] == "unknown"
    assert "unreadable=1" in result["sample"]

def test_stale_resident_code_foreign_site_resident_is_not_this_sites(tmp_path):
    """Another site's resident under a shared sha is not read against this site's files.

    On 2026-12-15 finest-tunes' delivery_check ran from its own release
    fa79110fa; this site never promoted that sha, so the lookup missed and
    the whole reading went UNKNOWN, masking this site's checked residents.
    """
    home, pin, old = _stale_resident_home(tmp_path)
    foreign = f"/other-site/releases/{old}/tools/worker.py"
    result = discovery._runtime_stale_resident_code(
        home, cmdlines={42: f"python {foreign}"})
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={pin[:7]} stale=0 checked=0"


def test_stale_resident_code_foreign_cwd_resident_is_not_this_sites(tmp_path):
    """A bare-script resident whose cwd is another site's old release names nothing here."""
    home, pin, old = _stale_resident_home(tmp_path)
    cwd = f"/other-site/releases/{old}/tools"
    result = discovery._runtime_stale_resident_code(
        home, cmdlines={42: "python tools/worker.py"}, cwds={42: cwd})
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={pin[:7]} stale=0 checked=0"


def test_stale_resident_code_missing_pin_is_unknown(tmp_path):
    result = discovery._runtime_stale_resident_code(tmp_path / "site", cmdlines={})
    assert result["state"] == "unknown"
    assert result["sample"] == "pin file unavailable"
def _stale_resident_cwd_home(tmp_path):
    """A pin release and a superseded one, and the old release's script dir as cwd."""
    home, pin, old = _stale_resident_home(tmp_path)
    old_dir = home / "releases" / old / "tools"
    return home, pin, old, str(old_dir)


def test_stale_resident_code_names_a_changed_old_release_by_cwd(tmp_path):
    """A resident that cd-ed into an old release and runs ``python tools/worker.py``
    names no release in argv; without the cwd it reads as no resident at all."""
    home, pin, old, cwd = _stale_resident_cwd_home(tmp_path)
    result = discovery._runtime_stale_resident_code(
        home, cmdlines={42: "python tools/worker.py"}, cwds={42: cwd})
    assert result["state"] == "drift"
    assert result["sample"] == f"pin={pin[:7]} stale=1 checked=1 pid=42 release={old[:7]} tools/worker.py"


def test_stale_resident_code_cwd_same_bytes_and_pin_names_nothing(tmp_path):
    home, pin, old, cwd = _stale_resident_cwd_home(tmp_path)
    (home / "releases" / old / "tools" / "worker.py").write_text("new", encoding="utf-8")
    result = discovery._runtime_stale_resident_code(
        home, cmdlines={42: "python tools/worker.py", 43: "python tools/worker.py"},
        cwds={42: cwd, 43: str(home / "releases" / pin / "tools")})
    assert result["state"] == "verified"
    assert result["sample"] == f"pin={pin[:7]} stale=0 checked=1"


def test_stale_resident_code_argv_and_cwd_agree_is_one_resident(tmp_path):
    """The same resident seen through both argv and cwd is counted once, not twice."""
    home, pin, old, cwd = _stale_resident_cwd_home(tmp_path)
    result = discovery._runtime_stale_resident_code(
        home, cmdlines={42: f"python {cwd}/worker.py"}, cwds={42: cwd})
    assert result["state"] == "drift"
    assert result["sample"] == f"pin={pin[:7]} stale=1 checked=1 pid=42 release={old[:7]} tools/worker.py"


def test_stale_resident_code_unreadable_cwd_of_a_script_is_counted(tmp_path):
    """A pid whose cwd cannot be read but that runs a bare script path is unreadable,
    never silently clean."""
    home, pin, old = _stale_resident_home(tmp_path)
    result = discovery._runtime_stale_resident_code(
        home, cmdlines={42: "python tools/worker.py"}, cwds={42: None})
    assert result["state"] == "unknown"
    assert "unreadable=1" in result["sample"]
def _reading_sample(result: dict) -> str:
    """The head-rewinds reading's own sample, without the reset-origin tail."""
    return result["sample"].split(" reset-origins-in-window=")[0]


def _rewind_git(monkeypatch, *, reflog: str, dropped: set[str], applies: dict) -> None:
    """Fake git for the head-rewind sense: reflog text, reachability, tree, paths, patches."""

    def mock_run(cmd, **kwargs):
        if cmd[:2] == ["git", "reflog"]:
            return subprocess.CompletedProcess(cmd, 0, reflog, "")
        if cmd[:2] == ["git", "rev-list"] and "--parents" in cmd:
            # Dropped commits map to a parent from applies["parents"]; absent means a root.
            parents = applies.get("parents", {})
            lines = [f"{sha} {parents[sha]}" if sha in parents else sha
                     for sha in cmd[cmd.index("--no-walk=unsorted") + 1:]]
            return subprocess.CompletedProcess(cmd, 0, "".join(f"{line}\n" for line in lines), "")
        if cmd[:2] == ["git", "rev-list"] and "^HEAD" in cmd:
            # Ancestry of the dropped tips off HEAD; absent means none.
            return subprocess.CompletedProcess(
                cmd, 0, "".join(f"{sha}\n" for sha in applies.get("ancestry", [])), "")
        if cmd[:2] == ["git", "rev-list"]:
            shas = [line.split()[0] for line in reflog.splitlines() if line.strip()]
            ancestors = [sha for sha in shas if sha not in dropped]
            return subprocess.CompletedProcess(
                cmd, 0, "".join(f"{sha}\n" for sha in ancestors), "")
        if cmd[:2] == ["git", "archive"]:
            return subprocess.CompletedProcess(cmd, 0, b"", "")
        if cmd[:2] == ["git", "diff-tree"]:
            return subprocess.CompletedProcess(cmd, 0, applies["paths"], "")
        if cmd[:2] == ["git", "show"]:
            return subprocess.CompletedProcess(cmd, 0, f"PATCH {cmd[-1]}", "")
        if cmd[:2] == ["git", "log"]:
            path = cmd[-1]
            later = applies.get("later", set())
            return subprocess.CompletedProcess(cmd, 0, "later\n" if path in later else "", "")
        if cmd[:2] == ["git", "ls-files"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["git", "check-ignore"]:
            return subprocess.CompletedProcess(cmd, 0 if applies.get("ignored") else 1, "", "")
        if cmd[:3] == ["git", "cat-file", "blob"]:
            path = cmd[-1].split(":", 1)[1]
            return subprocess.CompletedProcess(cmd, 0, f"PATCH {path}".encode(), "")
        if cmd[:2] == ["git", "cat-file"]:
            path = cmd[-1].split(":", 1)[1]
            present = path not in applies.get("absent_at_head", set())
            return subprocess.CompletedProcess(cmd, 0 if present else 128, "", "")
        raise AssertionError(f"unexpected git command: {cmd}")

    monkeypatch.setattr(discovery.subprocess, "run", mock_run)
    monkeypatch.setattr(discovery, "_patch_landed",
                        lambda root, dropped: applies.get("patch_landed", 0))
    monkeypatch.setattr(discovery.tarfile, "open", lambda **kwargs: _MockTar())
    monkeypatch.setattr(discovery, "_applies",
                        lambda tree, patch, *, reverse: applies["verdicts"][(patch, reverse)])


class _MockTar:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def extractall(self, path, filter=None):
        pass


def _git_repo(root: Path) -> Path:
    """A real scratch repo on main with one commit; returns the site dir inside it."""
    root.mkdir(parents=True)
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": os.environ["PATH"]}

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(root), *args], check=True, env=env,
                       capture_output=True, text=True)

    git("init", "-q", "-b", "main")
    (root / "base.txt").write_text("base\n")
    git("add", "base.txt")
    git("commit", "-q", "-m", "base")
    site = root / "site"
    site.mkdir()
    return site


def _git_commit(site: Path, name: str, text: str, message: str) -> None:
    root = site.parent
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": os.environ["PATH"]}
    (root / name).write_text(text)
    subprocess.run(["git", "-C", str(root), "add", name], check=True, env=env, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", message], check=True,
                   env=env, capture_output=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_head_rewinds_branch_switch_counts_as_dropped_commit(tmp_path):
    """Counting rule pin: a commit held only on another ref counts as dropped, with no loss.

    The count says a commit left HEAD; it does not say a reset happened and
    does not say bytes were lost. Here the commit is on feature and kept there.
    """
    site = _git_repo(tmp_path / "repo")
    root = site.parent
    subprocess.run(["git", "-C", str(root), "switch", "-q", "-c", "feature"], check=True,
                   capture_output=True)
    _git_commit(site, "feature.txt", "feature\n", "feature work")
    subprocess.run(["git", "-C", str(root), "switch", "-q", "main"], check=True,
                   capture_output=True)
    result = discovery._head_rewinds(site)
    assert result.get("dropped") == 1
    assert _reading_sample(result).startswith("dropped-commits=1 of last-200-reflog-entries ")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_head_rewinds_reset_that_drops_no_commit_counts_zero(tmp_path):
    """Counting rule pin: a reset to the current HEAD leaves no reflog SHA off HEAD."""
    site = _git_repo(tmp_path / "repo")
    subprocess.run(["git", "-C", str(site.parent), "reset", "-q", "--hard", "HEAD"], check=True,
                   capture_output=True)
    result = discovery._head_rewinds(site)
    assert result.get("dropped") == 0
    assert _reading_sample(result).startswith("dropped-commits=0 of last-200-reflog-entries ")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_head_rewinds_reset_that_leaves_commit_off_head_counts_one(tmp_path):
    """Counting rule pin: a reset that discards a commit counts it too; the count does not name resets."""
    site = _git_repo(tmp_path / "repo")
    _git_commit(site, "second.txt", "second\n", "second")
    subprocess.run(["git", "-C", str(site.parent), "reset", "-q", "--hard", "HEAD~1"], check=True,
                   capture_output=True)
    result = discovery._head_rewinds(site)
    assert result.get("dropped") == 1
    assert _reading_sample(result).startswith("dropped-commits=1 of last-200-reflog-entries ")


def test_head_rewinds_with_no_dropped_commit_reads_verified(tmp_path, monkeypatch):
    home = tmp_path / "site"
    home.mkdir()
    _rewind_git(monkeypatch, reflog=f"{'a' * 40} reset: moving to HEAD~1\n",
                dropped=set(), applies={"paths": "", "verdicts": {}})
    result = discovery._head_rewinds(home)
    assert result["state"] == "verified"
    assert _reading_sample(result) == ("dropped-commits=0 of last-200-reflog-entries "
                                 "classified-commits=0 dropped-ancestry-commits=0")
    assert result["dropped"] == 0
    assert result["dropped_ancestry_commits"] == 0


def test_head_rewinds_present_change_reads_lossless(tmp_path, monkeypatch):
    home = tmp_path / "site"
    home.mkdir()
    sha = "b" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/a.py\n",
                         "verdicts": {("PATCH src/a.py", True): True,
                                      ("PATCH src/a.py", False): False}})
    result = discovery._head_rewinds(home)
    assert result["state"] == "verified"
    assert _reading_sample(result) == ("dropped-commits=1 of last-200-reflog-entries "
                                 "classified-commits=1 unexamined-paths=0 lossless-paths=1 "
                                 "needs-review-paths=0 absent-paths=0 reverted-at-head-paths=0 preserved-untracked-paths=0 detracked-local-only-paths=0 superseded-paths=0 "
                                 "absent-at-head-paths=0 unexplained-paths=0 "
                                 "superseded-intact-paths=0 superseded-rewritten-paths=0 "
                                 "superseded-absent-lines=0/0 patch-landed-commits=0 rewrite-chain-unreachable-commits=0 rewrite-parent-reachable-commits=0 rewrite-root-commits=1 dropped-ancestry-commits=0")


def test_head_rewinds_absent_change_reads_drift(tmp_path, monkeypatch):
    home = tmp_path / "site"
    home.mkdir()
    sha = "b" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/a.py\n",
                         "verdicts": {("PATCH src/a.py", True): False,
                                      ("PATCH src/a.py", False): True}})
    result = discovery._head_rewinds(home)
    assert result["state"] == "drift"
    assert _reading_sample(result) == ("dropped-commits=1 of last-200-reflog-entries "
                                 "classified-commits=1 unexamined-paths=0 lossless-paths=0 "
                                 "needs-review-paths=0 absent-paths=1 reverted-at-head-paths=0 preserved-untracked-paths=0 detracked-local-only-paths=0 superseded-paths=0 "
                                 "absent-at-head-paths=0 unexplained-paths=0 "
                                 "superseded-intact-paths=0 superseded-rewritten-paths=0 "
                                 "superseded-absent-lines=0/0 patch-landed-commits=0 rewrite-chain-unreachable-commits=0 rewrite-parent-reachable-commits=0 rewrite-root-commits=1 dropped-ancestry-commits=0")


def _fake_revert_run(*, message: str, diffs: dict):
    """Fake git for the reverted-at-head helper: one HEAD log entry and per-SHA diffs."""

    def fake_run(*args, timeout=10, text=True):
        if args[0] == "log":
            return subprocess.CompletedProcess(args, 0, "9" * 40 + "\x00" + message + "\x01", "")
        if args[0] == "show":
            return subprocess.CompletedProcess(args, 0, diffs.get(args[2], ""), "")
        raise AssertionError(f"unexpected git command: {args}")

    return fake_run


def test_reverted_at_head_names_reachable_twin_with_same_diff(tmp_path):
    """A dropped pre-amend twin whose later revert names the HEAD-reachable amend reads as reverted."""
    dropped, twin = "7" * 40, "5" * 40
    message = "Revert \"test: restore\"\n\nThis reverts commit " + twin + ".\n"
    run = _fake_revert_run(message=message, diffs={dropped: "DIFF body\n", twin: "DIFF body\n"})
    assert discovery._reverted_at_head(dropped, "tests/t.py", {twin}, run) is True


def test_reverted_at_head_different_diff_stays_absent(tmp_path):
    """A revert naming a reachable commit whose diff for the path differs is not the same change."""
    dropped, twin = "7" * 40, "5" * 40
    message = "Revert x\n\nThis reverts commit " + twin + ".\n"
    run = _fake_revert_run(message=message, diffs={dropped: "DIFF a\n", twin: "DIFF b\n"})
    assert discovery._reverted_at_head(dropped, "tests/t.py", {twin}, run) is False


def test_reverted_at_head_unreachable_name_stays_absent(tmp_path):
    """A revert naming a commit that is not on HEAD cannot explain the absence."""
    dropped, twin = "7" * 40, "5" * 40
    message = "Revert x\n\nThis reverts commit " + twin + ".\n"
    run = _fake_revert_run(message=message, diffs={dropped: "DIFF\n", twin: "DIFF\n"})
    assert discovery._reverted_at_head(dropped, "tests/t.py", set(), run) is False


def test_reverted_at_head_hand_written_revert_stays_absent(tmp_path):
    """A revert that names no commit is not an explanation the classifier can check."""
    dropped = "7" * 40
    run = _fake_revert_run(message="Undo the test change\n", diffs={dropped: "DIFF\n"})
    assert discovery._reverted_at_head(dropped, "tests/t.py", {"5" * 40}, run) is False


def test_head_rewinds_recommitted_change_is_its_own_verdict(tmp_path, monkeypatch):
    """A path that applies neither way is needs-review, never folded into lossless."""
    home = tmp_path / "site"
    home.mkdir()
    sha = "b" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/a.py\nsrc/b.py\n",
                         "verdicts": {("PATCH src/a.py", True): False,
                                      ("PATCH src/a.py", False): False,
                                      ("PATCH src/b.py", True): True,
                                      ("PATCH src/b.py", False): False}})
    result = discovery._head_rewinds(home)
    assert result["state"] == "drift"
    assert _reading_sample(result) == ("dropped-commits=1 of last-200-reflog-entries "
                                 "classified-commits=1 unexamined-paths=0 lossless-paths=1 "
                                 "needs-review-paths=1 absent-paths=0 reverted-at-head-paths=0 preserved-untracked-paths=0 detracked-local-only-paths=0 superseded-paths=0 "
                                 "absent-at-head-paths=0 unexplained-paths=1 "
                                 "superseded-intact-paths=0 superseded-rewritten-paths=0 "
                                 "superseded-absent-lines=0/0 patch-landed-commits=0 rewrite-chain-unreachable-commits=0 rewrite-parent-reachable-commits=0 rewrite-root-commits=1 dropped-ancestry-commits=0")


def test_head_rewinds_same_patch_id_on_head_does_not_clear_lossless(tmp_path, monkeypatch):
    """A re-landed patch-id is no lossless authority; only the bytes on HEAD are.

    Regression: the dropped change re-landed (same patch-id), then a later commit
    reverted it. HEAD no longer holds the bytes, so the path must not read lossless.
    """
    home = tmp_path / "site"
    home.mkdir()
    sha, head = "b" * 40, "c" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/a.py\n", "patch_landed": 1,
                         "verdicts": {("PATCH src/a.py", True): False,
                                      ("PATCH src/a.py", False): False}})
    result = discovery._head_rewinds(home)
    assert result["state"] == "drift"
    assert result["lossless"] == 0
    assert result["needs_review"] == 1
    assert result["patch_landed_commits"] == 1
    assert "lossless-paths=0 needs-review-paths=1" in _reading_sample(result)
    assert _reading_sample(result).endswith("patch-landed-commits=1 rewrite-chain-unreachable-commits=0 rewrite-parent-reachable-commits=0 rewrite-root-commits=1 dropped-ancestry-commits=0")


def test_head_rewinds_different_patch_id_stays_needs_review(tmp_path, monkeypatch):
    """A HEAD commit touching the path with a different patch-id does not clear the path."""
    home = tmp_path / "site"
    home.mkdir()
    sha, head = "b" * 40, "c" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/a.py\n", "patch_landed": 0,
                         "verdicts": {("PATCH src/a.py", True): False,
                                      ("PATCH src/a.py", False): False}})
    result = discovery._head_rewinds(home)
    assert result["state"] == "drift"
    assert result["needs_review"] == 1
    assert result["lossless"] == 0
    assert result["patch_landed_commits"] == 0


def _preserved_case(tmp_path, monkeypatch, *, ignored: bool, on_disk: bytes):
    home = tmp_path / "site"
    home.mkdir()
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "a.py").write_bytes(on_disk)
    sha = "b" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/a.py\n", "ignored": ignored,
                         "verdicts": {("PATCH src/a.py", True): False,
                                      ("PATCH src/a.py", False): True}})
    return discovery._head_rewinds(home)


def test_head_rewinds_ignored_identical_absent_path_is_preserved_on_disk(tmp_path, monkeypatch):
    """Gitignored, untracked, bytes equal the dropped blob: named preserved, not absent."""
    result = _preserved_case(tmp_path, monkeypatch, ignored=True,
                             on_disk=b"PATCH src/a.py")
    assert result["absent"] == 0
    assert result["preserved_untracked"] == 1
    assert result["state"] == "verified"
    assert "absent-paths=0 reverted-at-head-paths=0 preserved-untracked-paths=1" in _reading_sample(result)


def test_head_rewinds_not_ignored_identical_absent_path_stays_absent(tmp_path, monkeypatch):
    result = _preserved_case(tmp_path, monkeypatch, ignored=False,
                             on_disk=b"PATCH src/a.py")
    assert result["absent"] == 1
    assert result["preserved_untracked"] == 0
    assert result["state"] == "drift"


def test_head_rewinds_ignored_divergent_absent_path_stays_absent(tmp_path, monkeypatch):
    result = _preserved_case(tmp_path, monkeypatch, ignored=True,
                             on_disk=b"redacted, different bytes")
    # Annotation, not a bucket: the path stays absent (its bucket is unchanged), and
    # is also named as local-only edits. Still drift; the label clears nothing.
    assert result["detracked_local_only"] == 1
    assert result["absent"] == 1
    assert result["needs_review"] == 0
    assert result["preserved_untracked"] == 0
    assert result["state"] == "drift"
    assert result["detracked_local_only_paths"] == [{"commit": "bbbbbbbbbbbb", "path": "src/a.py"}]
    assert "detracked-local-only-paths=1" in _reading_sample(result)
    assert "needs-review-paths=0 absent-paths=1" in _reading_sample(result)


def test_head_rewinds_identical_preserved_path_has_no_edited_count(tmp_path, monkeypatch):
    result = _preserved_case(tmp_path, monkeypatch, ignored=True, on_disk=b"PATCH src/a.py")
    assert result["detracked_local_only"] == 0
    assert "detracked-local-only-paths=0" in _reading_sample(result)


def test_preserved_on_disk_real_repo_conditions(tmp_path):
    """Synthetic repo: ignored+identical=preserved; not ignored or differing or tracked=not."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args, text=True):
        return subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=repo,
                              capture_output=True, text=text,
                              env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})

    git("init", "-q")
    (repo / "private").mkdir()
    (repo / "private" / "notes.txt").write_text("old\n")
    git("add", "private/notes.txt")
    git("commit", "-q", "-m", "track notes")
    dropped = git("rev-parse", "HEAD").stdout.strip()
    # HEAD de-tracks the file and ignores it; the bytes stay on disk.
    git("rm", "-q", "--cached", "private/notes.txt")
    (repo / ".gitignore").write_text("private/\n")
    git("add", ".gitignore")
    git("commit", "-q", "-m", "untrack notes")
    empty_tree = tmp_path / "head_tree"
    empty_tree.mkdir()

    def run(*args, text=True):
        return git(*args, text=text)

    state = discovery._detracked_disk_state
    assert state(repo, dropped, "private/notes.txt", empty_tree, run) == "preserved"
    (repo / ".gitignore").write_text("")
    assert state(repo, dropped, "private/notes.txt", empty_tree, run) == "other"
    (repo / ".gitignore").write_text("private/\n")
    (repo / "private" / "notes.txt").write_text("redacted\n")
    assert state(repo, dropped, "private/notes.txt", empty_tree, run) == "edited"
    (repo / "private" / "notes.txt").write_text("old\n")
    (empty_tree / "private").mkdir()
    (empty_tree / "private" / "notes.txt").write_text("old\n")
    assert state(repo, dropped, "private/notes.txt", empty_tree, run) == "other"


def _repo_git(repo, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    out = subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=repo, env=env,
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def test_patch_landed_matches_cherry_pick_and_reword_not_absent_change(tmp_path):
    """Real-git fixture: whole-commit patch-id matches a re-landed diff, not an absent one.

    X is cherry-picked onto HEAD (new hash, same diff). Z is reworded (amend: new
    hash, same diff). W is dropped with no HEAD copy. Only X and Z count as landed.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _repo_git(repo, "init", "-q")
    (repo / "base.txt").write_text("base\n")
    _repo_git(repo, "add", "base.txt")
    _repo_git(repo, "commit", "-q", "-m", "base")
    base = _repo_git(repo, "rev-parse", "HEAD")

    (repo / "b.txt").write_text("hello\n")
    _repo_git(repo, "add", "b.txt")
    _repo_git(repo, "commit", "-q", "-m", "x")
    dropped_x = _repo_git(repo, "rev-parse", "HEAD")
    _repo_git(repo, "reset", "-q", "--hard", base)
    _repo_git(repo, "cherry-pick", dropped_x)

    (repo / "c.txt").write_text("z\n")
    _repo_git(repo, "add", "c.txt")
    _repo_git(repo, "commit", "-q", "-m", "old message")
    dropped_z = _repo_git(repo, "rev-parse", "HEAD")
    _repo_git(repo, "commit", "-q", "--amend", "-m", "reworded message")

    (repo / "d.txt").write_text("w\n")
    _repo_git(repo, "add", "d.txt")
    _repo_git(repo, "commit", "-q", "-m", "w")
    dropped_w = _repo_git(repo, "rev-parse", "HEAD")
    _repo_git(repo, "reset", "-q", "--hard", "HEAD~1")

    assert discovery._patch_landed(repo, [dropped_x, dropped_z, dropped_w]) == 2
    assert discovery._patch_landed(repo, []) == 0


def test_head_rewinds_counts_rebuilt_line_ancestry_behind_one_tip(tmp_path, monkeypatch):
    # Fixture shape from the live blind spot: a rebuilt line of 10 commits leaves
    # one reflog tip. The tip is classified; its 10 ancestors off HEAD are counted
    # as ancestry, so the coverage gap is visible rather than read as "one rewind".
    home = tmp_path / "site"
    home.mkdir()
    tip = "c" * 40
    ancestors = [f"{i:040x}" for i in range(1, 11)]
    _rewind_git(monkeypatch, reflog=f"{tip} reset: moving to HEAD~1\n", dropped={tip},
                applies={"paths": "src/a.py\n", "ancestry": ancestors,
                         "verdicts": {("PATCH src/a.py", True): True,
                                      ("PATCH src/a.py", False): False}})
    result = discovery._head_rewinds(home)
    assert result["dropped"] == 1
    assert result["classified_commits"] == 1
    assert result["dropped_ancestry_commits"] == 10
    assert "dropped-ancestry-commits=10" in _reading_sample(result)
    # The tip is examined and the line's other ancestors are not: the reading
    # cannot claim verified coverage while counted ancestry is unclassified.
    assert result["state"] == "unknown"


def test_head_rewinds_unreadable_ancestry_reads_unknown(tmp_path, monkeypatch):
    home = tmp_path / "site"
    home.mkdir()
    sha = "d" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/a.py\n", "verdicts": {}})
    real_run = discovery.subprocess.run

    def failing(cmd, **kwargs):
        if cmd[:2] == ["git", "rev-list"] and "^HEAD" in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", "fatal")
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(discovery.subprocess, "run", failing)
    result = discovery._head_rewinds(home)
    assert result["state"] == "unknown"
    assert _reading_sample(result) == "dropped-ancestry unreadable"


def test_head_rewinds_unreadable_reflog_reads_unknown(tmp_path, monkeypatch):
    home = tmp_path / "site"
    home.mkdir()

    def mock_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "fatal: bad revision")

    monkeypatch.setattr(discovery.subprocess, "run", mock_run)
    result = discovery._head_rewinds(home)
    assert result["state"] == "unknown"
    assert _reading_sample(result) == "reflog unreadable"


def test_head_rewinds_splits_review_paths_by_later_history(tmp_path, monkeypatch):
    """Neither-applies paths are split: later-edited on HEAD, absent at HEAD, unexplained.

    The split explains the review count; it does not clear it, so the state stays drift.
    """
    home = tmp_path / "site"
    home.mkdir()
    sha = "b" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/later.py\nsrc/gone.py\nsrc/same.py\n",
                         "later": {"src/later.py"},
                         "absent_at_head": {"src/gone.py"},
                         "verdicts": {(f"PATCH {p}", r): False
                                      for p in ("src/later.py", "src/gone.py", "src/same.py")
                                      for r in (True, False)}})
    result = discovery._head_rewinds(home)
    assert result["state"] == "drift"
    assert result["needs_review"] == 3
    assert result["review_basis"] == {"superseded": 1, "absent-at-head": 1, "unexplained": 1}
    assert result["superseded_content"]["intact"] == 0
    assert result["superseded_content"]["rewritten"] == 1
    assert _reading_sample(result).endswith("needs-review-paths=3 absent-paths=0 reverted-at-head-paths=0 preserved-untracked-paths=0 detracked-local-only-paths=0 "
                                     "superseded-paths=1 absent-at-head-paths=1 "
                                     "unexplained-paths=1 superseded-intact-paths=0 "
                                     "superseded-rewritten-paths=1 superseded-absent-lines=0/0 patch-landed-commits=0 rewrite-chain-unreachable-commits=0 rewrite-parent-reachable-commits=0 rewrite-root-commits=1 dropped-ancestry-commits=0")


def test_content_presence_intact_when_every_added_line_survives(tmp_path):
    """A later edit that kept the dropped hunk's added lines reads intact."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "kept.py").write_text("def f():\n    return 1\nextra = 2\n")
    patch = "@@ -1 +1,2 @@\n+def f():\n+    return 1\n"
    assert discovery._content_presence(patch, tmp_path, "src/kept.py") == ("intact", 0, 2)


def test_content_presence_keeps_plus_plus_content_and_skips_file_header(tmp_path):
    """An added line ``++counter;`` shows as ``+++counter;`` in a hunk; it is content, not a header."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "inc.c").write_text("int n;\n++counter;\n")
    patch = ("diff --git a/src/inc.c b/src/inc.c\n"
             "index 1111111..2222222 100644\n"
             "--- a/src/inc.c\n"
             "+++ b/src/inc.c\n"
             "@@ -1 +1,2 @@\n"
             "+int n;\n"
             "+++counter;\n")
    assert discovery._content_presence(patch, tmp_path, "src/inc.c") == ("intact", 0, 2)


def test_content_presence_ignores_second_file_header_in_multi_file_patch(tmp_path):
    """A second file's ``+++ b/...`` header after a hunk is a header, not an added line."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n")
    (tmp_path / "src" / "b.py").write_text("y = 2\n")
    patch = ("diff --git a/src/a.py b/src/a.py\n"
             "--- a/src/a.py\n"
             "+++ b/src/a.py\n"
             "@@ -1 +1 @@\n"
             "+x = 1\n"
             "diff --git a/src/b.py b/src/b.py\n"
             "--- a/src/b.py\n"
             "+++ b/src/b.py\n"
             "@@ -1 +1 @@\n"
             "+y = 2\n")
    # Two added lines, one absent from a.py (b's content); b's header adds nothing.
    assert discovery._content_presence(patch, tmp_path, "src/a.py") == ("rewritten", 1, 2)


def test_content_presence_counts_absent_lines_of_a_rewritten_path(tmp_path):
    """One reworded added line reads rewritten, and the line counts show how much changed."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "edited.py").write_text("def f():\n    return 2\n")
    patch = "@@ -1 +1,2 @@\n+def f():\n+    return 1\n"
    assert discovery._content_presence(patch, tmp_path, "src/edited.py") == ("rewritten", 1, 2)


def test_content_presence_rewritten_when_file_gone_or_hunk_adds_nothing(tmp_path):
    """A deleted file or a deletion-only hunk has no surviving added content to confirm."""
    assert discovery._content_presence("+x = 1\n", tmp_path, "src/gone.py") == ("rewritten", 1, 1)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "any.py").write_text("x = 1\n")
    assert discovery._content_presence("-x = 1\n", tmp_path, "src/any.py") == ("rewritten", 0, 0)


def test_head_rewinds_unreadable_path_history_reads_unknown(tmp_path, monkeypatch):
    """A failed `git log` in the basis lookup must not read as a clean DRIFT count."""
    home = tmp_path / "site"
    home.mkdir()
    sha = "b" * 40
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "src/unknown.py\n", "later": set(),
                         "verdicts": {(f"PATCH src/unknown.py", r): False
                                      for r in (True, False)}})
    real_run = discovery.subprocess.run

    def failing_log(cmd, **kwargs):
        if cmd[:2] == ["git", "log"]:
            return subprocess.CompletedProcess(cmd, 128, "", "fatal")
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(discovery.subprocess, "run", failing_log)
    result = discovery._head_rewinds(home)
    assert result["state"] == "unknown"
    assert _reading_sample(result) == f"path history unreadable: {sha[:7]}"


def test_head_rewinds_bounds_dropped_commits_and_paths(tmp_path, monkeypatch):
    """The reflog window and per-commit path cap keep an unbounded rewind cheap."""
    home = tmp_path / "site"
    home.mkdir()
    shas = ["b" * 40, "c" * 40, "d" * 40, "e" * 40, "f" * 40]
    reflog = "".join(f"{sha} reset: moving to HEAD~1\n" for sha in shas)
    _rewind_git(monkeypatch, reflog=reflog, dropped=set(shas),
                applies={"paths": "".join(f"src/f{i}.py\n" for i in range(99)),
                         "verdicts": {(f"PATCH src/f{i}.py", True): False
                                      for i in range(99)} | {
                             (f"PATCH src/f{i}.py", False): False for i in range(99)}})
    result = discovery._head_rewinds(home)
    # Every dropped commit in the window is counted and adjudicated; the
    # per-commit path cap bounds each commit's work, and the sample names both
    # counts.
    assert result["dropped"] == len(shas)
    # A commit with paths past the cap is not fully classified: its unread
    # paths are counted as unexamined coverage, never as classified or lossless.
    unread = len(shas) * (99 - discovery._HEAD_REWIND_PATH_LIMIT)
    assert result["classified_commits"] == 0
    assert result["unexamined_paths"] == unread
    assert result["needs_review"] == len(shas) * discovery._HEAD_REWIND_PATH_LIMIT
    assert f"unexamined-paths={unread}" in _reading_sample(result)
    assert "classified-commits=0" in _reading_sample(result)
    assert "dropped-commits=5" in _reading_sample(result)


def test_head_rewinds_names_needs_review_and_absent_paths(tmp_path, monkeypatch):
    """The reading names the paths behind its needs-review and absent counts."""
    home = tmp_path / "site"
    home.mkdir()
    sha = "b" * 40
    paths = ["src/kept.py", "src/gone.py", "src/rewritten.py"]
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "".join(f"{p}\n" for p in paths),
                         "verdicts": {(f"PATCH src/kept.py", True): True,
                                      (f"PATCH src/gone.py", True): False,
                                      (f"PATCH src/gone.py", False): True,
                                      (f"PATCH src/rewritten.py", True): False,
                                      (f"PATCH src/rewritten.py", False): False}})
    result = discovery._head_rewinds(home)
    assert result["absent_paths"] == [{"commit": sha[:12], "path": "src/gone.py"}]
    assert result["needs_review_paths"] == [{"commit": sha[:12], "path": "src/rewritten.py"}]
    assert result["named_paths_omitted"] == 0
    assert result["absent"] == len(result["absent_paths"])
    assert result["needs_review"] == len(result["needs_review_paths"])


def test_head_rewinds_caps_named_paths_and_counts_the_rest(tmp_path, monkeypatch):
    """Names are bounded; every unnamed needs-review path is counted as omitted."""
    home = tmp_path / "site"
    home.mkdir()
    shas = ["b" * 40, "c" * 40, "d" * 40, "e" * 40, "f" * 40]
    reflog = "".join(f"{sha} reset: moving to HEAD~1\n" for sha in shas)
    paths = [f"src/f{i}.py" for i in range(discovery._HEAD_REWIND_PATH_LIMIT)]
    _rewind_git(monkeypatch, reflog=reflog, dropped=set(shas),
                applies={"paths": "".join(f"{p}\n" for p in paths),
                         "verdicts": {(f"PATCH {p}", r): False
                                      for p in paths for r in (True, False)}})
    result = discovery._head_rewinds(home)
    total = len(shas) * len(paths)
    assert result["needs_review"] == total
    assert len(result["needs_review_paths"]) == discovery._HEAD_REWIND_NAMED_PATH_LIMIT
    assert result["named_paths_omitted"] == total - discovery._HEAD_REWIND_NAMED_PATH_LIMIT
    assert len(result["absent_paths"]) == 0


def test_head_rewinds_unexamined_paths_without_drift_read_unknown(tmp_path, monkeypatch):
    """Lossless paths that fit the cap cannot verify a commit whose tail was never read."""
    home = tmp_path / "site"
    home.mkdir()
    sha = "b" * 40
    paths = [f"src/f{i}.py" for i in range(discovery._HEAD_REWIND_PATH_LIMIT + 1)]
    _rewind_git(monkeypatch, reflog=f"{sha} reset: moving to HEAD~1\n", dropped={sha},
                applies={"paths": "".join(f"{p}\n" for p in paths),
                         "verdicts": {(f"PATCH {p}", True): True for p in paths}
                                     | {(f"PATCH {p}", False): False for p in paths}})
    result = discovery._head_rewinds(home)
    assert result["state"] == "unknown"
    assert result["unexamined_paths"] == 1
    assert result["classified_commits"] == 0
    assert result["lossless"] == discovery._HEAD_REWIND_PATH_LIMIT
    assert "unexamined-paths=1" in result["sample"]

def _scan(home: Path, created: str, free_bytes: int) -> None:
    """Write a minimal scan file with one verified disk.free observation.

    The name has the published receipt shape ``scan-<UTC stamp>-<32 hex>.json``:
    a reader keeps only that shape as a receipt, so a differently named file is
    (correctly) not part of the corpus. The scan id is derived from the stamp, so
    one call per timestamp and no two calls share a receipt.
    """
    discovery = home / "discovery"
    discovery.mkdir(exist_ok=True)
    stamp = created.replace(":", "").replace("-", "")
    scan_id = hashlib.sha256(created.encode("utf-8")).hexdigest()[:32]
    doc = {"created": created,
           "observations": [{"id": "sense.disk.free", "state": "verified",
                             "sample": free_bytes}]}
    (discovery / f"scan-{stamp}-{scan_id}.json").write_text(
        json.dumps(doc), encoding="utf-8")


def test_disk_trend_no_corpus_reads_unknown(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    result = discovery._disk_trend(home)
    assert result["state"] == "unknown"
    assert result["sample"] == "discovery corpus unavailable"


def test_disk_trend_fewer_than_two_samples_reads_unknown(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    _scan(home, "2026-10-16T17:00:00Z", 70 * 2**30)
    result = discovery._disk_trend(home)
    assert result["state"] == "unknown"
    assert "fewer than 2" in result["sample"]


def test_disk_trend_short_span_reads_unknown(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    _scan(home, "2026-10-16T17:00:00Z", 70 * 2**30)
    _scan(home, "2026-10-16T17:05:00Z", 70 * 2**30)
    result = discovery._disk_trend(home)
    assert result["state"] == "unknown"
    assert "span" in result["sample"]


def test_disk_trend_stable_reads_verified(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    now = datetime(2026, 10, 16, 17, 0, 0, tzinfo=timezone.utc)
    for i in range(200):
        ts = (now - timedelta(minutes=10 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        _scan(home, ts, 70 * 2**30)
    result = discovery._disk_trend(home, now=now)
    assert result["state"] == "verified"
    assert "min24=" in result["sample"]
    assert result["samples"] == 200


def test_disk_trend_fast_drain_reads_drift(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    now = datetime(2026, 10, 16, 17, 0, 0, tzinfo=timezone.utc)
    for i in range(200):
        ts = (now - timedelta(minutes=10 * (199 - i))).strftime("%Y-%m-%dT%H:%M:%SZ")
        free = int((300 - i * 100 / 144) * 2**30)
        _scan(home, ts, free)
    result = discovery._disk_trend(home, now=now)
    assert result["state"] == "drift"
    assert "drain" in result["sample"]


def test_disk_trend_low_minimum_reads_drift(tmp_path):
    home = tmp_path / "site"
    home.mkdir()
    now = datetime(2026, 10, 16, 17, 0, 0, tzinfo=timezone.utc)
    for i in range(200):
        ts = (now - timedelta(minutes=10 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        _scan(home, ts, 15 * 2**30)
    result = discovery._disk_trend(home, now=now)
    assert result["state"] == "drift"
    assert "below" in result["sample"]


def test_disk_trend_countdown_starts_from_current_level_not_recovered_dip(tmp_path):
    """A recovered dip in the trailing 24 h must not anchor the floor countdown."""
    home = tmp_path / "site"
    home.mkdir()
    now = datetime(2026, 10, 16, 17, 0, 0, tzinfo=timezone.utc)
    hours = 14 * 24
    for i in range(hours + 1):
        t = now - timedelta(hours=hours - i)
        level = 300 - 200 * i / hours  # linear drain 300 -> 100 GiB
        if now - timedelta(hours=12) <= t <= now - timedelta(hours=6):
            level = 12  # a dip, since recovered
        _scan(home, t.strftime("%Y-%m-%dT%H:%M:%SZ"), int(level * 2**30))
    result = discovery._disk_trend(home, now=now)
    assert result["state"] == "drift"
    assert "min24=12.0GiB" in result["sample"]
    # drain ~14.3 GiB/day from 100 GiB now, floor 10 GiB: about 6.3 days, not 0.1.
    assert result["days_to_floor"] is not None
    assert 6.0 < result["days_to_floor"] < 6.6


def _fake_git_show(checkout: Path):
    """A ``git show <sha>:<rel>`` handler serving the worktree file under ``checkout``."""
    def _run(cmd):
        rel = cmd[2].split(":", 1)[1]
        path = checkout / rel
        if not path.exists():
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: missing")
        return subprocess.CompletedProcess(cmd, 0, path.read_text(encoding="utf-8"), "")
    return _run


def test_served_staleness_happy_path(tmp_path, monkeypatch):
    """_served_staleness parses the emitter and checks git log -L per unit."""
    checkout = tmp_path / "checkout"
    emitter = checkout / "src" / "mishe_tauftauf" / "discovery.py"
    emitter.parent.mkdir(parents=True)
    emitter.write_text(
        'def _foo():\n'
        '    return {"id": "sense.test.foo", "state": "verified"}\n'
        'def sample():\n'
        '    pass\n'
    )
    (emitter.parent / "body_perception.py").write_text('SENSE_ID = "sense.test.body"\n')
    pin = "a" * 40
    head = "b" * 40

    class _FakeGit:
        def run(self, cmd, **kwargs):
            if cmd[:2] == ["git", "show"]:
                return _fake_git_show(checkout)(cmd)
            if cmd[:4] == ["git", "log", "--oneline", "-L"]:
                return subprocess.CompletedProcess(cmd, 0, "abc1234 fix\n", "")
            raise AssertionError(f"unexpected git command: {cmd}")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())
    stale, err = discovery._served_staleness(checkout, pin, head)
    assert err is None
    assert stale == ["sense.test.foo"]


def test_served_staleness_emitter_unreadable(tmp_path):
    """A missing emitter file reads as an error, not an empty result."""
    checkout = tmp_path / "checkout"
    stale, err = discovery._served_staleness(checkout, "a" * 40, "b" * 40)
    assert stale == []
    assert err is not None
    assert "emitter unreadable" in err


def test_served_staleness_emitter_unparseable(tmp_path, monkeypatch):
    """A syntax-error emitter reads as an error, not a crash."""
    checkout = tmp_path / "checkout"
    emitter = checkout / "src" / "mishe_tauftauf" / "discovery.py"
    emitter.parent.mkdir(parents=True)
    emitter.write_text("def broken(:\n")

    class _FakeGit:
        def run(self, cmd, **kwargs):
            if cmd[:2] == ["git", "show"]:
                return _fake_git_show(checkout)(cmd)
            raise AssertionError(f"unexpected git command: {cmd}")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())
    stale, err = discovery._served_staleness(checkout, "a" * 40, "b" * 40)
    assert stale == []
    assert err is not None
    assert "emitter unparseable" in err


def test_served_staleness_git_error_returns_none_commits(tmp_path, monkeypatch):
    """A git log -L failure returns None commits, which reads as not stale."""
    checkout = tmp_path / "checkout"
    emitter = checkout / "src" / "mishe_tauftauf" / "discovery.py"
    emitter.parent.mkdir(parents=True)
    emitter.write_text(
        'def _foo():\n'
        '    return {"id": "sense.test.foo", "state": "verified"}\n'
    )
    (emitter.parent / "body_perception.py").write_text('SENSE_ID = "sense.test.body"\n')

    class _FakeGit:
        def run(self, cmd, **kwargs):
            if cmd[:2] == ["git", "show"]:
                return _fake_git_show(checkout)(cmd)
            if cmd[:4] == ["git", "log", "--oneline", "-L"]:
                return subprocess.CompletedProcess(cmd, 128, "", "fatal: bad revision")
            raise AssertionError(f"unexpected git command: {cmd}")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())
    stale, err = discovery._served_staleness(checkout, "a" * 40, "b" * 40)
    assert err is None
    assert stale == []


def test_served_staleness_no_stale_senses(tmp_path, monkeypatch):
    """When no emitter changed after the pin, the result is an empty list."""
    checkout = tmp_path / "checkout"
    emitter = checkout / "src" / "mishe_tauftauf" / "discovery.py"
    emitter.parent.mkdir(parents=True)
    emitter.write_text(
        'def _foo():\n'
        '    return {"id": "sense.test.foo", "state": "verified"}\n'
    )
    (emitter.parent / "body_perception.py").write_text('SENSE_ID = "sense.test.body"\n')

    class _FakeGit:
        def run(self, cmd, **kwargs):
            if cmd[:2] == ["git", "show"]:
                return _fake_git_show(checkout)(cmd)
            if cmd[:4] == ["git", "log", "--oneline", "-L"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected git command: {cmd}")
    monkeypatch.setattr(discovery, "subprocess", _FakeGit())
    stale, err = discovery._served_staleness(checkout, "a" * 40, "b" * 40)
    assert err is None
    assert stale == []


def _tape_entry(sequence: int, timestamp: str, source: str, body: str) -> bytes:
    header = f"v1 {sequence:020d} {timestamp} {source} ::\n"
    lines = body.splitlines(keepends=True)
    if not lines:
        lines = [body]
    framed = []
    for line in lines:
        if line.endswith("\n"):
            framed.append("    | " + line)
        else:
            framed.append("    | " + line + "\n")
    terminator = "    .\n" if body.endswith("\n") else "    .-\n"
    return (header + "".join(framed) + terminator).encode("utf-8")


def _write_outcome(home: Path, role: str) -> str:
    (home / "records").mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "kind": "wall-outcome",
               "payload": {"role": role, "kind": "accepted", "text": "outcome"}}
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    (home / "records" / f"{digest}.json").write_bytes(data)
    return digest


def _dm_now() -> datetime:
    return datetime(2026, 10, 6, 18, 0, 0, tzinfo=timezone.utc)


def _write_wake_start(home: Path, role: str, index: int, started: float) -> None:
    (home / "wakes").mkdir(parents=True, exist_ok=True)
    record = {"role": role, "started_at": started, "wake_key": f"wake-{role}-{index}"}
    (home / "wakes" / f"wake-{role}-{index}.work-start.json").write_text(
        json.dumps(record), encoding="utf-8")


def test_dm_disposition_age_replied_outcome_and_open(tmp_path):
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    witness_digest = _write_outcome(home, "witness")
    entries = [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
        (2, "2026-10-06T12:35:00Z", "genome", "[dm] to=health\n# hi health\n"),
        (3, "2026-10-06T13:00:00Z", "health", "[dm] to=witness\n# hi witness\n"),
        (4, "2026-10-06T13:30:00Z", "witness",
         f"[record] records/{witness_digest}.json sha256={witness_digest}\n"),
        (5, "2026-10-06T14:00:00Z", "health", "[dm] to=docs\n# hi docs\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 4
    # health->genome is credited by the reply edge; health->witness by the wall join.
    # genome->health is open: health's later DMs go to witness and docs, not genome.
    assert result["reply_edge"] == 1
    assert result["seq_credit"] == 0
    assert result["credit_only"] == 0
    assert result["wall_only"] == 1
    assert result["dispositioned"] == 2
    assert result["open"] == 2
    assert result["stall"] == 2
    assert result["p50_minutes"] == 18
    assert result["p90_minutes"] == 28
    assert result["oldest_open"] == "health:5h25m"
    assert result["sample"] == ("dms=4 reply_edge=1 seq_credit=0 credit_only=0 "
                                "wall_only=1 dispositioned=2 open=2 stall=2 "
                                "p50=18m p90=28m broadcast_excluded=0 "
                                "nonmind_excluded=0 "
                                "nonmind_sender_excluded=0 "
                                "sensor_excluded=0 wall_live=0 oldest_open=health:5h25m")


def test_dm_disposition_age_reply_to_third_party_does_not_disposition(tmp_path):
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
        (2, "2026-10-06T12:35:00Z", "genome", "[dm] to=witness\n# hi witness\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 2
    assert result["reply_edge"] == 0
    assert result["dispositioned"] == 0
    assert result["open"] == 2
    assert result["stall"] == 2
    assert result["oldest_open"] == "genome:5h30m"

def test_dm_disposition_age_one_reply_credits_one_dm(tmp_path):
    """Two requests between the same pair need two replies to both close.

    A single reply used to be credited to every earlier DM of the pair, so a
    second unanswered request read dispositioned and the stall hid it.
    """
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# first ask\n"),
        (2, "2026-10-06T12:45:00Z", "health", "[dm] to=genome\n# second ask\n"),
        (3, "2026-10-06T13:00:00Z", "genome", "[dm] to=health\n# one answer\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    # Three addressed DMs: the two asks and genome's answer to health.
    assert result["dms"] == 3
    assert result["reply_edge"] == 1
    # Only the first ask is answered; the second ask and genome's own DM to
    # health stay open. Before the fix the single answer also closed the
    # second ask (reply_edge=2).
    assert result["dispositioned"] == 1
    assert result["open"] == 2
    assert result["stall"] == 2
    assert result["oldest_open"] == "genome:5h15m"

def test_dm_disposition_age_one_outcome_credits_one_dm(tmp_path):
    """One wall outcome settles one turn, not every earlier DM to the target.

    wall_join used to credit a target's outcome to every earlier DM of that
    target, so two unanswered requests read dispositioned after one wall write
    and the stall hid them.
    """
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    digest = _write_outcome(home, "genome")
    entries = [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# first ask\n"),
        (2, "2026-10-06T12:45:00Z", "health", "[dm] to=genome\n# second ask\n"),
        (3, "2026-10-06T13:00:00Z", "genome",
         f"[record] records/{digest}.json sha256={digest}\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["wall_only"] == 1
    # The 13:00 outcome closes only the first ask; the second stays open.
    assert result["dispositioned"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["oldest_open"] == "genome:5h15m"



def test_dm_disposition_age_missing_tape(tmp_path):
    result = discovery._coord_dm_disposition_age(tmp_path / "site", now=_dm_now())
    assert result["state"] == "unknown"
    assert result["sample"] == "chat tape unavailable"


def test_dm_disposition_missing_framer_is_unknown_for_both_readings(tmp_path, monkeypatch):
    (tmp_path / "chat.log").write_bytes(b"")
    monkeypatch.setenv("MISHE_TAPE_BIN", str(tmp_path / "missing-framer"))
    disposition = discovery._coord_dm_disposition_age(tmp_path, now=_dm_now())
    assert disposition["state"] == "unknown"
    assert "MISHE_TAPE_BIN names no executable file" in disposition["sample"]
    gate = discovery._coord_gate_latency(tmp_path, now=_dm_now(), disposition=disposition)
    assert gate["state"] == "unknown"
    assert "MISHE_TAPE_BIN names no executable file" in gate["sample"]


def test_dm_disposition_age_missing_records(tmp_path):
    home = tmp_path / "site"
    home.mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "unknown"
    assert result["sample"] == "outcome store unavailable"


def test_dm_disposition_age_empty_window(tmp_path):
    home = tmp_path / "site"
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T10:00:00Z", "health", "[dm] to=genome\n# hi genome\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 0
    assert result["dispositioned"] == 0
    assert result["open"] == 0
    assert result["sample"] == ("dms=0 reply_edge=0 seq_credit=0 credit_only=0 "
                                "wall_only=0 dispositioned=0 open=0 stall=0 "
                                "broadcast_excluded=0 nonmind_excluded=0 "
                                "nonmind_sender_excluded=0 sensor_excluded=0 wall_live=0")

def test_dm_disposition_age_uses_earliest_outcome(tmp_path):
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    # Two outcomes for the same role at different times; the disposition age
    # must use the earliest, regardless of record filename (digest) order.
    early = _write_outcome(home, "genome")
    late = _write_outcome(home, "genome")
    entries = [
        (1, "2026-10-06T12:00:00Z", "health", "[dm] to=genome\n# hi genome\n"),
        (2, "2026-10-06T12:30:00Z", "genome",
         f"[record] records/{early}.json sha256={early}\n"),
        (3, "2026-10-06T13:00:00Z", "genome",
         f"[record] records/{late}.json sha256={late}\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    assert result["dispositioned"] == 1
    assert result["open"] == 0
    # The earliest outcome (12:30) dispositions the DM, not the later (13:00).
    assert result["p50_minutes"] == 30


def test_dm_disposition_age_seq_citation_dispositions(tmp_path):
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
        (2, "2026-10-06T13:00:00Z", "genome",
         "Wall outcome accepted by genome\n# genome — wake 2\n\nRead DM 1. Acked.\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    # The outcome body cites the DM's seq token: credited without a reply.
    assert result["reply_edge"] == 0
    assert result["seq_credit"] == 1
    assert result["credit_only"] == 1
    assert result["wall_only"] == 0
    assert result["dispositioned"] == 1
    assert result["open"] == 0
    assert result["p50_minutes"] == 30


def test_dm_disposition_age_stall_gate_excludes_young_open(tmp_path):
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T17:45:00Z", "health", "[dm] to=genome\n# hi genome\n"),
        (2, "2026-10-06T17:00:00Z", "witness", "[dm] to=docs\n# hi docs\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 2
    assert result["open"] == 2
    # The 17:45 DM is 15m old: right-censored, open but not a stall.
    assert result["stall"] == 1
    assert result["oldest_open"] == "docs:1h00m"
    # Nothing was dispositioned: the wait percentiles are unmeasured (None, printed "-"),
    # not 0m, which would read as an instant reply over an empty list.
    assert result["p50_minutes"] is None
    assert result["p90_minutes"] is None
    assert "p50=- p90=-" in result["sample"]


def test_dm_disposition_age_uses_role_wake_p95_maturity(tmp_path):
    """A healthy slow role gets its own p95 wake interval, floored at 30m.

    Live 2026-12-24: the fixed 30m bound sat below every role's median wake
    interval, so a DM landing right after a wake read as stalled before the
    target was due again. Genome wakes hourly here: a 40m-old DM is not yet a
    stall, a 70m-old DM is; a fast role with four intervals keeps the 30m floor.
    """
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    now = _dm_now().timestamp()
    # genome: seven hourly starts ending at now -> six 60m intervals, p95 60m.
    for i in range(7):
        _write_wake_start(home, "genome", i, now - (6 - i) * 3600)
    # docs: five starts -> four intervals, below the minimum of five.
    for i in range(5):
        _write_wake_start(home, "docs", i, now - (4 - i) * 3600)
    entries = [
        (1, "2026-10-06T17:20:00Z", "health", "[dm] to=genome\n# 40m old\n"),
        (2, "2026-10-06T16:50:00Z", "health", "[dm] to=genome\n# 70m old\n"),
        (3, "2026-10-06T17:20:00Z", "health", "[dm] to=docs\n# 40m old\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 3
    assert result["open"] == 3
    # genome 40m < 60m bound: not stalled; genome 70m >= 60m: stalled;
    # docs 40m with only four intervals: 30m floor applies, so stalled.
    assert result["stall"] == 2

def test_dm_disposition_age_excludes_broadcast_pseudo_targets(tmp_path):
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T12:00:00Z", "body-research", "[dm] to=chat\n# routine note\n"),
        (2, "2026-10-06T12:30:00Z", "body-research", "[dm] to=all\n# broadcast\n"),
        (3, "2026-10-06T13:00:00Z", "health", "[dm] to=genome\n# hi genome\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    # Only the health->genome DM is counted; chat and all are excluded.
    assert result["dms"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["broadcast_excluded"] == 2
    assert result["oldest_open"] == "genome:5h00m"


def test_dm_disposition_age_excludes_targets_with_no_seated_mind(tmp_path):
    """A watcher, feed or the human shell can never disposition a DM.

    The plant held its own internal check RED at stall=8 while every
    mind-to-mind request in the window was answered: four of the eight were
    DMs addressed to ``operator``, three were health's own answers posted to
    watcher targets (``operator-view``, ``session-watch``, ``silence-watch``),
    and one went to ``ci``. Those routings have no reply edge and no wall
    outcome, so counting them as resolver waits pinned the gate for the whole
    six-hour window. They are counted in ``nonmind_excluded`` — visible, out
    of the stall estimate.
    """
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T12:00:00Z", "health", "[dm] to=operator-view\n# recurrence\n"),
        (2, "2026-10-06T12:10:00Z", "health", "[dm] to=session-watch\n# cause\n"),
        (3, "2026-10-06T12:20:00Z", "witness", "[dm] to=ci\n# run stale\n"),
        (4, "2026-10-06T12:30:00Z", "docs", "[dm] to=operator\n# escalation\n"),
        (5, "2026-10-06T13:00:00Z", "health", "[dm] to=genome\n# hi genome\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["nonmind_excluded"] == 4
    assert result["broadcast_excluded"] == 0
    assert result["oldest_open"] == "genome:5h00m"
    assert "nonmind_excluded=4" in result["sample"]


def test_dm_disposition_age_counts_a_site_declared_seat(tmp_path):
    """A role the site actually declares counts as seated; an unnamed one does not.

    Seating is the site's own notion (charters/<slug>.md plus an executable
    minds/<slug>) and applies to both ends of the exchange: a declared
    sender's DM to a declared resident is a resolver wait, while a DM to (or
    from) a role with no charter stays excluded.
    """
    home = tmp_path / "site"
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    (home / "charters").mkdir()
    (home / "charters" / "researcher.md").write_text("# researcher\n", encoding="utf-8")
    (home / "charters" / "health.md").write_text("# health\n", encoding="utf-8")
    (home / "minds").mkdir()
    (home / "minds" / "researcher").write_text("#!/bin/sh\n", encoding="utf-8")
    (home / "minds" / "health").write_text("#!/bin/sh\n", encoding="utf-8")
    entries = [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=researcher\n# ask\n"),
        (2, "2026-10-06T12:35:00Z", "health", "[dm] to=stranger\n# ask\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["nonmind_excluded"] == 1
    assert result["oldest_open"] == "researcher:5h30m"

def test_dm_disposition_age_excludes_sensor_senders(tmp_path):
    """A sensor watcher can never reply, so its DMs cannot stall the gate.

    Live 2026-12-14: 16 ``sensor/pub-devto`` DMs to pub held gate-latency at
    stall=21 while only ~6 mind DMs were open (discover #313663). The watcher
    never sends a DM back and records no wall outcome, so at most one of its
    DMs per target wake could ever earn wall credit. Excluded as
    ``sensor_excluded`` — visible, out of stall — while a mind DM to the same
    target still counts.
    """
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T12:00:00Z", "sensor/pub-devto", "[dm] to=genome\n# digest a\n"),
        (2, "2026-10-06T12:10:00Z", "sensor/pub-devto", "[dm] to=genome\n# digest b\n"),
        (3, "2026-10-06T12:30:00Z", "health", "[dm] to=genome\n# hi genome\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["sensor_excluded"] == 2
    assert result["oldest_open"] == "genome:5h30m"
    assert "sensor_excluded=2" in result["sample"]


def test_dm_disposition_age_excludes_nonmind_senders(tmp_path):
    """One-way system/feed senders cannot answer, so their DMs cannot stall.

    Live 2026-12-21: ``mishe`` producer-failure notices and
    ``household-talk`` room calls made up 42 of the 48 counted DMs; none can
    be replied to as a mind or record a wall outcome. They are excluded as
    ``nonmind_sender_excluded`` while a similar DM from a seated mind to the
    same target still counts.
    """
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    entries = [
        (1, "2026-10-06T12:00:00Z", "mishe",
         "[dm] to=health\nmishe-producer-gpu-free.service failed.\n"),
        (2, "2026-10-06T12:10:00Z", "household-talk",
         "[dm] to=speaker\nMishe was called in the room at 12:10:00Z.\n"),
        (3, "2026-10-06T12:30:00Z", "genome", "[dm] to=health\n# ask\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["nonmind_sender_excluded"] == 2
    assert result["sensor_excluded"] == 0
    assert result["oldest_open"] == "health:5h30m"
    assert "nonmind_sender_excluded=2" in result["sample"]


def _settle_tape(home: Path, settlements: list[tuple[str, str, str]]) -> None:
    """Write one seed settle receipt per (timestamp, role, result)."""
    entries = []
    for seq, (ts, role, result) in enumerate(settlements, start=1):
        body = (f"seed yield {role} wake={seq}\n"
                f"Turn settled ({result}); wall and handoff at walls/{role}.md and "
                f"handoffs/{role}.md. This is a transport receipt, not proof of patch "
                f"acceptance.\n")
        entries.append(_tape_entry(seq, ts, "seed", body))
    (home / "chat.log").write_bytes(b"".join(entries))






def _write_evidenced_outcome(home: Path, role: str, evidence: Path,
                             digest: str | None = None,
                             supersedes: list[str] | None = None) -> str:
    (home / "records").mkdir(parents=True, exist_ok=True)
    if digest is None:
        digest = hashlib.sha256(evidence.read_bytes()).hexdigest()
    payload = {"version": 1, "kind": "wall-outcome",
               "payload": {"role": role, "kind": "accepted", "text": "outcome",
                           "evidence": {"path": str(evidence),
                                        "sha256": digest}}}
    if supersedes:
        payload["payload"]["supersedes"] = list(supersedes)
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
    record_digest = hashlib.sha256(data).hexdigest()
    (home / "records" / f"{record_digest}.json").write_bytes(data)
    return record_digest


def _binding_tape(home: Path, citations: list[tuple[int, str, str, str]]) -> None:
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src,
                            f"Wall outcome accepted by {src}\noutcome\n" + body)
                 for seq, ts, src, body in citations))


def test_evidence_binding_clean_store(tmp_path):
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    evidence_a = home / "artifacts" / "wake-a.md"
    evidence_a.write_text("write-once A\n")
    evidence_b = home / "artifacts" / "wake-b.md"
    evidence_b.write_text("write-once B\n")
    digest_a = _write_evidenced_outcome(home, "alice", evidence_a)
    digest_b = _write_evidenced_outcome(home, "bob", evidence_b)
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{digest_a}.json sha256={digest_a}\n"),
        (2, "2026-10-06T17:30:00Z", "bob",
         f"[record] records/{digest_b}.json sha256={digest_b}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    assert result["state"] == "verified"
    assert result["bound"] == 2
    assert result["latest_roles"] == 2
    assert result["latest_bad"] == 0
    assert result["all_bad"] == 0



def test_evidence_binding_allows_scan_and_dm_paths_but_reports_edit(tmp_path):
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True)
    (home / "dms").mkdir()
    scan = home / "discovery" / "scan-test.json"
    dm = home / "dms" / "DM-test.md"
    scan.write_text('{"scan":1}\n')
    dm.write_text("immutable DM\n")
    scan_digest = _write_evidenced_outcome(home, "alice", scan)
    dm_digest = _write_evidenced_outcome(home, "bob", dm)
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{scan_digest}.json sha256={scan_digest}\n"),
        (2, "2026-10-06T17:30:00Z", "bob",
         f"[record] records/{dm_digest}.json sha256={dm_digest}\n"),
    ])

    clean = discovery._ledger_evidence_binding(home)
    assert clean["state"] == "verified"
    assert clean["policy"] == "eligible-paths-v2"
    assert clean["all_bad"] == 0

    scan.write_text('{"scan":2}\n')
    drift = discovery._ledger_evidence_binding(home)
    assert drift["state"] == "drift"
    assert drift["all_bad"] == 1
    assert drift["latest_bad_roles"] == ["alice(B)"]
    assert any("scan-test.json(B)" in item for item in drift["violations"])
    assert not any("DM-test.md" in item for item in drift["violations"])
def test_notify_scan_labels_non_verified_readings_by_state(tmp_path):
    readings = [
        {"id": "sense.a", "kind": "read", "state": "verified", "sample": "ok"},
        {"id": "sense.b", "kind": "read", "state": "drift", "sample": "measured violation"},
        {"id": "sense.c", "kind": "read", "state": "unknown", "sample": "no source"},
        {"id": "sense.d", "kind": "read", "state": "unavailable", "sample": "absent source"},
        {"id": "command.x", "kind": "declaration", "state": "available",
         "sample": "declared"},
    ]
    discovery._notify_scan(tmp_path, {"created": "2026-10-10T12:00:00Z",
                                      "node": "test", "observations": readings},
                            None, tmp_path / "sample.json")
    body = Feed(tmp_path).entries()[-1].body
    assert "Verified readings: sense.a = ok." in body
    assert "Drift readings: sense.b — measured violation." in body
    assert "Unknown readings: sense.c — no source." in body
    assert "Unavailable readings: sense.d — absent source." in body
    # A measured violation is not printed on the line labelled unknown.
    unknown_line = next(line for line in body.splitlines()
                        if line.startswith("Unknown readings:"))
    assert "sense.b" not in unknown_line
    # The guidance line names every non-verified state shown, so a literal
    # reader cannot take a drift reading as needing no verification (witness
    # 64896).
    next_line = next(line for line in body.splitlines() if line.startswith("Next:"))
    for state in ("drift", "unknown", "unavailable"):
        assert state in next_line


def test_evidence_binding_flags_mutated_evidence(tmp_path):
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    evidence = home / "artifacts" / "wake-a.md"
    evidence.write_text("original bytes\n")
    digest = _write_evidenced_outcome(home, "alice", evidence)
    evidence.write_text("edited after record\n")
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{digest}.json sha256={digest}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    assert result["state"] == "drift"
    assert result["all_bad"] == 1
    assert result["latest_bad"] == 1
    assert "wake-a.md(B)" in result["sample"]


def test_evidence_binding_flags_deleted_evidence(tmp_path):
    """A bound file that has been deleted is absent (C), not a broken digest (B).

    Observed live 2026-10-10: a bound per-outcome evidence file was written,
    its outcome recorded, then deleted by the recording mind as a "scaffold"
    before settling (mechanism verified from that mind's own omp session log,
    witness wake 63338; reproduced by research-methods wake 63341), so the
    sense reported drift. Deletion is a distinct branch from a later edit:
    the file is absent (C), not edited (B), and the existence check must
    keep flagging it rather than dropping the row.
    """
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    evidence = home / "artifacts" / "wake-a.md"
    evidence.write_text("write-once bytes\n")
    digest = _write_evidenced_outcome(home, "alice", evidence)
    evidence.unlink()
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{digest}.json sha256={digest}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    assert result["state"] == "drift"
    assert result["bound"] == 1
    assert result["all_bad"] == 1
    assert result["latest_bad"] == 1
    assert "wake-a.md(C)" in result["sample"]

def test_evidence_binding_splits_owed_by_recoverable_bytes(tmp_path):
    """An owed row whose bound bytes the plant still holds is recoverable work.

    Three outcomes are owed after their files were rewritten: one whose bound
    bytes were preserved under ``bound-bytes/`` at publication, one with no
    copy whose file was rewritten, and one whose file was deleted. The gate's
    count alone cannot tell them apart; the split must.
    """
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    (home / "bound-bytes").mkdir()
    held = home / "artifacts" / "wake-held.md"
    held.write_text("held bytes\n")
    held_digest = _write_evidenced_outcome(home, "alice", held)
    (home / "bound-bytes" / hashlib.sha256(b"held bytes\n").hexdigest()).write_bytes(
        b"held bytes\n")
    held.write_text("rewritten\n")
    missing = home / "artifacts" / "wake-missing.md"
    missing.write_text("missing bytes\n")
    missing_digest = _write_evidenced_outcome(home, "bob", missing)
    missing.unlink()
    rewritten = home / "artifacts" / "wake-rewritten.md"
    rewritten.write_text("rewritten bytes\n")
    rewritten_digest = _write_evidenced_outcome(home, "carol", rewritten)
    rewritten.write_text("edited\n")
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{held_digest}.json sha256={held_digest}\n"),
        (2, "2026-10-06T17:10:00Z", "bob",
         f"[record] records/{missing_digest}.json sha256={missing_digest}\n"),
        (3, "2026-10-06T17:20:00Z", "carol",
         f"[record] records/{rewritten_digest}.json sha256={rewritten_digest}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    assert result["owed_rows"] == 3
    assert result["owed_recovery"] == {"held": 1, "lost": 1, "missing": 1}
    assert result["owed_recoverable"] == 1
    assert result["owed_permanent"] == 2
    by_role = {row["role"]: row["recovery"] for row in result["owed_detail"]}
    assert by_role == {"alice": "held", "bob": "missing", "carol": "lost"}
    assert (result["owed_recoverable"] + result["owed_permanent"]
            + result["owed_undecided"]) == result["owed_rows"]


def test_evidence_binding_does_not_call_a_row_lost_after_a_cut_search(
        tmp_path, monkeypatch):
    """A site search that stopped early cannot say a copy is absent.

    The walk is capped so a huge site stays bounded. When it is cut, an unheld
    row's ``lost``/``missing`` would claim the bytes are gone from a search
    that never finished; the row must stay ``unknown`` instead, and ``unknown``
    is counted in ``owed_undecided`` rather than in ``owed_permanent``.
    """
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    evidence = home / "artifacts" / "wake-rewritten.md"
    evidence.write_text("bound bytes\n")
    digest = _write_evidenced_outcome(home, "carol", evidence)
    evidence.write_text("edited\n")
    _binding_tape(home, [
        (1, "2026-10-06T17:20:00Z", "carol",
         f"[record] records/{digest}.json sha256={digest}\n"),
    ])
    # Fill the site past a one-entry cap so the walk is cut before finishing.
    (home / "artifacts" / "other.md").write_text("other\n")
    monkeypatch.setattr(discovery, "SITE_COPY_MAX_FILES", 1)
    result = discovery._ledger_evidence_binding(home)
    assert result["owed_recovery"] == {"unknown": 1}
    assert result["owed_permanent"] == 0
    assert result["owed_undecided"] == 1


def test_evidence_binding_counts_a_verified_copy_outside_the_store(tmp_path):
    """An owed row's bytes archived elsewhere on the site are recoverable too.

    The publication store is not the only place bound bytes can survive: a
    prune moved an old file under ``discovery/archive/`` unchanged. The row is
    owed because its path is gone, but the bytes are held, so the split must
    count it recoverable; a same-named file with different bytes must not be.
    """
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    (home / "bound-bytes").mkdir()
    archived = home / "discovery" / "archive" / "scan-pruned.json"
    archived.parent.mkdir(parents=True)
    archived.write_text("archived bytes\n")
    pruned = home / "discovery" / "scan-pruned.json"
    pruned.write_text("archived bytes\n")
    pruned_digest = _write_evidenced_outcome(home, "alice", pruned)
    pruned.unlink()
    decoy = home / "discovery" / "archive" / "old" / "scan-decoy.json"
    decoy.parent.mkdir(parents=True)
    decoy.write_text("different bytes\n")
    gone = home / "discovery" / "scan-decoy.json"
    gone.write_text("decoy bytes\n")
    gone_digest = _write_evidenced_outcome(home, "bob", gone)
    gone.unlink()
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{pruned_digest}.json sha256={pruned_digest}\n"),
        (2, "2026-10-06T17:10:00Z", "bob",
         f"[record] records/{gone_digest}.json sha256={gone_digest}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    by_role = {row["role"]: row["recovery"] for row in result["owed_detail"]}
    assert by_role == {"alice": "present", "bob": "missing"}
    assert result["owed_recoverable"] == 1
    assert result["owed_permanent"] == 1
    assert result["owed_recovery"] == {"missing": 1, "present": 1}

def test_evidence_binding_flags_outside_artifacts(tmp_path):
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    evidence = home / "walls" / "alice.md"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("wall file\n")
    digest = _write_evidenced_outcome(home, "alice", evidence)
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{digest}.json sha256={digest}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    # The row was bound before the allowlist amendment, so it is a policy
    # version: accounted for, nothing owed, and the verdict is settled.
    assert result["state"] == "settled"
    assert result["all_bad"] == 1
    assert result["policy_version_rows"] == 1
    assert "alice.md(A)" in result["sample"]


def test_evidence_binding_resolves_a_dot_dot_path_before_the_artifacts_test(tmp_path):
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "walls").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    evidence = home / "walls" / "discover.md"
    evidence.write_text("wall file\n")
    # Preserve content-addressed envelope integrity while testing the lexical
    # traversal: the evidence itself resolves outside artifacts.
    digest = _write_evidenced_outcome(
        home, "alice", home / "artifacts" / ".." / "walls" / "discover.md")
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{digest}.json sha256={digest}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    # A traversal path is never eligible, so the row is measured and permanent
    # rather than repairable debt: the verdict reads settled, and the row stays
    # published in the standing audit and in the sample.
    assert result["state"] == "settled"
    assert result["remediation_bands"]["permanent"] == 1
    assert "discover.md(A)" in result["sample"]


def test_evidence_binding_flags_reused_path(tmp_path):
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    evidence = home / "artifacts" / "shared.md"
    evidence.write_text("shared evidence\n")
    digest_a = _write_evidenced_outcome(home, "alice", evidence)
    digest_b = _write_evidenced_outcome(home, "bob", evidence)
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "alice",
         f"[record] records/{digest_a}.json sha256={digest_a}\n"),
        (2, "2026-10-06T17:30:00Z", "bob",
         f"[record] records/{digest_b}.json sha256={digest_b}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    # A path bound by two outcomes cannot be unbound from an append-only store,
    # so the rows are measured and permanent rather than repairable debt: the
    # verdict reads settled, and both rows stay published.
    assert result["state"] == "settled"
    assert result["remediation_bands"]["permanent"] == 2
    # Both outcomes cite one path: each violates the never-reused requirement.
    assert result["all_bad"] == 2
    assert result["latest_bad"] == 2
    assert "shared.md(D)" in result["sample"]


def test_evidence_binding_latest_window_clean_while_all_has_history(tmp_path):
    home = tmp_path / "site"
    (home / "artifacts").mkdir(parents=True)
    (home / "records").mkdir(parents=True)
    stale = home / "artifacts" / "stale.md"
    stale.write_text("original\n")
    stale_digest = _write_evidenced_outcome(home, "bob", stale)
    stale.write_text("edited after record\n")
    fresh = home / "artifacts" / "fresh.md"
    fresh.write_text("write-once\n")
    fresh_digest = _write_evidenced_outcome(home, "bob", fresh)
    _binding_tape(home, [
        (1, "2026-10-06T17:00:00Z", "bob",
         f"[record] records/{stale_digest}.json sha256={stale_digest}\n"),
        (2, "2026-10-06T17:30:00Z", "bob",
         f"[record] records/{fresh_digest}.json sha256={fresh_digest}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    # The verdict follows the standing audit: bob's latest outcome is clean,
    # so the live window is empty, but the audit keeps the amended row and the
    # ledger is damaged, so the reading says drift.
    assert result["state"] == "drift"
    assert result["all_bad"] == 1
    assert result["latest_bad"] == 0
    assert result["latest_roles"] == 1


def test_evidence_binding_missing_tape(tmp_path):
    result = discovery._ledger_evidence_binding(tmp_path / "site")
    assert result["state"] == "unknown"


def test_evidence_binding_no_post_clause_outcomes(tmp_path):
    home = tmp_path / "site"
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True)
    _binding_tape(home, [
        (1, "2026-10-06T15:00:00Z", "alice",
         f"[record] records/{'a' * 64}.json sha256={'a' * 64}\n"),
    ])
    result = discovery._ledger_evidence_binding(home)
    assert result["state"] == "unknown"






def _scan_endpoint(ns: int) -> dict:
    return {"clock": "CLOCK_BOOTTIME", "bounds_ns": [ns, ns],
            "boot_id": "12345678-1234-1234-1234-123456789abc",
            "time_namespace": "time:[1]",
            "offsets": {"monotonic": [0, 0], "boottime": [0, 0]},
            "utc_ns": ns}


def test_renew_scan_refreshes_expired_evidence_without_log_spam(tmp_path: Path, monkeypatch) -> None:
    from mishe_tauftauf import scan_freshness

    home = tmp_path / "site"
    now = 1_000_000_000
    monkeypatch.setattr(discovery, "endpoint", lambda: _scan_endpoint(now))
    monkeypatch.setattr(scan_freshness, "endpoint", lambda: _scan_endpoint(now))
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": [
        {"id": "sense.value", "state": "verified", "sample": 1, "kind": "read"},
    ]}
    with patch("mishe_tauftauf.discovery.sample", return_value=value):
        original = renew_scan(home)
        original_bytes = original.read_bytes()
        baseline = Feed(home).entries()
        now += 600_000_000_000
        assert scan_age(home) == 600
        assert renew_scan(home) is None
        assert (home / "discovery/latest.json").read_bytes() == original_bytes
        now += 1
        renewed = renew_scan(home)
        assert renewed != original
        assert original.read_bytes() == original_bytes
        assert scan_age(home) == 0
        assert renew_scan(home) is None
    assert Feed(home).entries() == baseline


@pytest.mark.parametrize("created", ["2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"])
def test_legacy_scan_renews_without_promoting_wall_timestamp(tmp_path: Path, created: str) -> None:
    root = tmp_path / "discovery"
    root.mkdir()
    legacy = {"created": created, "node": "node", "observations": []}
    (root / "latest.json").write_text(json.dumps(legacy))
    assert scan_age(tmp_path) is None
    with patch("mishe_tauftauf.discovery.sample", return_value=legacy):
        artifact = renew_scan(tmp_path)
    assert artifact is not None
    assert latest(tmp_path)["scan_id"]


def _capacity_row(home: Path, *, state: str, age: float) -> None:
    recovery = home / "recovery"
    recovery.mkdir(parents=True, exist_ok=True)
    (recovery / "host-capacity.json").write_text(json.dumps({
        "version": 1, "state": state, "limited": state != "NORMAL",
        "clear_since": None, "checked_at": time.time() - age,
    }))


def test_capacity_deferral_honors_guard_window_not_20s(tmp_path: Path) -> None:
    # The producer ticks every 120 s and GUARD_MAX_AGE is 300 s, so a 200 s-old
    # CRITICAL row is the normal inter-tick read, not staleness: it must defer
    # on state (CRITICAL, no clear), not slip through as "stale -> allow" via
    # the old 20 s check's error branch, and not defer as stale either.
    _capacity_row(tmp_path, state="CRITICAL", age=200)
    defer, reason = discovery.capacity_deferral(tmp_path)
    assert defer is True
    assert "CRITICAL" in reason
    assert "stale" not in reason
    _capacity_row(tmp_path, state="CRITICAL", age=310)
    defer, reason = discovery.capacity_deferral(tmp_path)
    assert defer is True
    assert "stale" in reason


def test_cli_discover_scan_defers_without_scanning(tmp_path: Path, capsys) -> None:
    from mishe_tauftauf.cli import cmd_discover

    _capacity_row(tmp_path, state="CRITICAL", age=10)
    args = SimpleNamespace(home=tmp_path, discover_command="scan")
    with patch("mishe_tauftauf.discovery.scan") as scan_mock:
        assert cmd_discover(args) == 0
    scan_mock.assert_not_called()
    out = capsys.readouterr().out
    assert "deferred" in out and "CRITICAL" in out


def test_cli_discover_scan_allows_when_normal(tmp_path: Path, capsys) -> None:
    from mishe_tauftauf.cli import cmd_discover

    _capacity_row(tmp_path, state="NORMAL", age=10)
    args = SimpleNamespace(home=tmp_path, discover_command="scan")
    sentinel = tmp_path / "scan.json"
    with patch("mishe_tauftauf.discovery.scan", return_value=sentinel) as scan_mock:
        assert cmd_discover(args) == 0
    scan_mock.assert_called_once_with(tmp_path)
    assert str(sentinel) in capsys.readouterr().out


def test_cli_discover_scan_renews_once_the_hold_outlives_the_snapshot(tmp_path: Path, capsys,
                                                                      monkeypatch) -> None:
    # A hold that lasts past readings' max_age turns the snapshot UNKNOWN: the
    # detector goes silent to save pressure. Once the retained scan is that old,
    # the scan runs even under CRITICAL, and only then.
    from mishe_tauftauf.cli import cmd_discover

    _capacity_row(tmp_path, state="CRITICAL", age=10)
    args = SimpleNamespace(home=tmp_path, discover_command="scan")
    sentinel = tmp_path / "scan.json"
    for age, runs in ((60.0, 0), (1321.0, 1)):
        monkeypatch.setattr(discovery, "renewal_overdue",
                            lambda home, max_age, age=age: age > max_age)
        with patch("mishe_tauftauf.discovery.scan", return_value=sentinel) as scan_mock:
            assert cmd_discover(args) == 0
        out = capsys.readouterr().out
        assert scan_mock.call_count == runs
        assert ("renewing" in out) is bool(runs)
        assert ("deferred" in out) is not bool(runs)


@pytest.mark.parametrize("stage", ["acquisition", "publication", "notification"])
def test_failed_scan_keeps_correct_receipt_and_visible_stage(tmp_path: Path, stage: str) -> None:
    value = {"created": "2026-01-01T00:00:00Z", "node": "node", "observations": []}
    with patch("mishe_tauftauf.discovery.sample", return_value=value):
        original = scan(tmp_path)
    before = original.read_bytes()
    changed = {**value, "observations": [
        {"id": "sense.value", "state": "unknown", "sample": "unreadable", "kind": "read"}]}
    original_replace = discovery.os.replace

    def fail_publication(source, destination):
        if Path(destination).name == "latest.json":
            raise OSError("controlled publication failure")
        return original_replace(source, destination)

    failure = (patch("mishe_tauftauf.discovery.sample", side_effect=OSError("controlled acquisition failure"))
               if stage == "acquisition" else
               patch("mishe_tauftauf.discovery.os.replace", side_effect=fail_publication)
               if stage == "publication" else
               patch("mishe_tauftauf.discovery.Feed.append", side_effect=OSError("controlled notification failure")))
    with patch("mishe_tauftauf.discovery.sample", return_value=changed), failure:
        with pytest.raises(OSError, match=f"controlled {stage} failure"):
            scan(tmp_path)
    assert original.read_bytes() == before
    attempt = discovery.scan_attempt(tmp_path)
    assert attempt["status"] == "failed"
    assert attempt["stage"] == stage
    if stage == "notification":
        assert latest(tmp_path)["scan_id"] == attempt["scan_id"]
        assert latest(tmp_path)["observations"] == changed["observations"]
        assert (tmp_path / "discovery" / attempt["artifact"]).read_bytes() == (tmp_path / "discovery/latest.json").read_bytes()
    else:
        assert (tmp_path / "discovery/latest.json").read_bytes() == before




def test_top_cpu_processes_ranks_by_sampled_rate_not_lifetime_average() -> None:
    from mishe_tauftauf import discovery

    # A long-lived pane at a high lifetime average that burns no tick in the
    # window must rank below a young process that is actually working now.
    stdout = "\n".join([
        "  42  1001  99.0  9000 /usr/bin/llama-server --port 7000",
        "   7     1 200.0     1 python3 worker.py  arg with   spaces",
        " 300    42  99.9     0 /home/user/.venv/bin/python -m long " + "x" * 400,
    ])
    jiffies = {42: [1000, 1000], 7: [1, 2], 300: [5, 10]}
    reads: list[int] = []

    def jreader(pid: int) -> int | None:
        # Two reads per pid: the baseline, then the value after the window.
        seen = reads.count(pid)
        reads.append(pid)
        return jiffies[pid][min(seen, len(jiffies[pid]) - 1)]

    with patch("mishe_tauftauf.discovery.subprocess.run",
               return_value=_completed(stdout)), \
            patch("mishe_tauftauf.discovery._cpu_jiffies", side_effect=jreader), \
            patch("mishe_tauftauf.discovery.time", _TimeShim(sleep=lambda seconds: None)):
        rows = discovery._top_cpu_processes(rows=2)
    # Five clock ticks in one second is 5% of a core, not 500%: a jiffy is 1/100 s.
    assert rows[0]["rate"] == 100.0 * 5 / discovery._CLOCK_TICK / discovery.TOP_CPU_SAMPLE_SECONDS
    assert rows[1]["rate"] == 100.0 / discovery._CLOCK_TICK / discovery.TOP_CPU_SAMPLE_SECONDS
    assert rows[0]["args"] == "/home/user/.venv/bin/python -m long " + "x" * 124
    assert len(rows[1]["args"]) == 33
    # etimes=0 ranks on its measured rate, not on an undefined lifetime division.
    assert rows[0]["etimes"] == 0 and rows[0]["pcpu"] == 99.9
    assert rows[0]["ppid"] == 42


def test_top_cpu_processes_breaks_rate_ties_on_the_lifetime_average() -> None:
    from mishe_tauftauf import discovery

    stdout = "\n".join([
        "  10  100  9.0  300 slower-lifetime",
        "  11   10  3.0   12 faster-lifetime",
    ])
    jiffies = {10: [0, 1], 11: [0, 1]}
    reads: list[int] = []

    def jreader(pid: int) -> int | None:
        seen = reads.count(pid)
        reads.append(pid)
        return jiffies[pid][min(seen, len(jiffies[pid]) - 1)]

    with patch("mishe_tauftauf.discovery.subprocess.run",
               return_value=_completed(stdout)), \
            patch("mishe_tauftauf.discovery._cpu_jiffies", side_effect=jreader), \
            patch("mishe_tauftauf.discovery.time", _TimeShim(sleep=lambda seconds: None)):
        # Both earn exactly one tick, so the tie falls to the lifetime average
        # rather than to whichever pid the dictionary happened to visit last.
        rows = discovery._top_cpu_processes()
    assert [row["pid"] for row in rows] == [10, 11]
    assert rows[0]["rate"] == rows[1]["rate"]


def test_top_cpu_processes_keeps_unmeasured_rows_below_measured_ones() -> None:
    from mishe_tauftauf import discovery

    # `ps` lines that cannot be parsed are skipped before any /proc read, so a
    # pid that never appears in the table cannot be retained by its jiffies.
    stdout = "\n".join([
        "  10    1  5.0  30 real-process",
        "not-a-pid  5.0  30 unparseable pid",
        "  11 abc  30 non-numeric pcpu",
        "  12   10  5.0  45 earns-two-ticks",
        "  13    1  2.0   9 unreadable-proc",
        "",
    ])
    # Two reads each: pid 10 earns no tick, pid 12 earns two, pid 13 has no
    # readable /proc entry on either read.
    jiffies = {10: [0, 0], 12: [45, 47], 13: [None, None]}
    reads: list[int] = []

    def jreader(pid: int) -> int | None:
        seen = reads.count(pid)
        reads.append(pid)
        return jiffies[pid][min(seen, len(jiffies[pid]) - 1)]

    with patch("mishe_tauftauf.discovery.subprocess.run",
               return_value=_completed(stdout)), \
            patch("mishe_tauftauf.discovery._cpu_jiffies", side_effect=jreader), \
            patch("mishe_tauftauf.discovery.time", _TimeShim(sleep=lambda seconds: None)):
        rows = discovery._top_cpu_processes()
    # The measured row leads; the idle row keeps its place so the retained
    # sample still names it; the unmeasurable row is retained below both.
    assert [row["pid"] for row in rows] == [12, 10, 13]
    assert rows[0]["rate"] == 100.0 * 2 / discovery._CLOCK_TICK / discovery.TOP_CPU_SAMPLE_SECONDS
    assert rows[1]["rate"] == 0.0
    assert rows[2].get("rate") is None


def test_top_cpu_processes_reports_unknown_when_ps_is_unavailable() -> None:
    from mishe_tauftauf import discovery

    original = discovery.subprocess.run
    for failing in (OSError("ps unavailable"),
                    _completed("", returncode=1),
                    subprocess.TimeoutExpired(cmd=["ps"], timeout=10)):
        def broken(*args, **kwargs):
            if isinstance(failing, BaseException):
                raise failing
            return failing
        with patch("mishe_tauftauf.discovery.subprocess.run", side_effect=broken):
            rows = discovery._top_cpu_processes()
            assert rows == []
            observed = {row["id"]: row for row in _sample_fast(Path("/nonexistent"))["observations"]}
        reading = observed["sense.proc.top-cpu"]
        assert reading["state"] == "unknown"
        assert reading["sample"] == "ps process sample unavailable"
        assert reading["kind"] == "read"
    assert discovery.subprocess.run is original


def test_sample_carries_a_bounded_top_cpu_read() -> None:

    stdout = "  42  1001  117.0  1500 /usr/bin/llama-server --port 7000\n"
    with patch("mishe_tauftauf.discovery.subprocess.run",
               return_value=_completed(stdout)), \
            patch("mishe_tauftauf.discovery._cpu_jiffies", side_effect=lambda pid: 100), \
            patch("mishe_tauftauf.discovery.time", _TimeShim(sleep=lambda seconds: None)):
        observed = {row["id"]: row for row in _sample_fast(Path("/nonexistent"))["observations"]}
    reading = observed["sense.proc.top-cpu"]
    assert reading["state"] == "verified"
    assert reading["kind"] == "read"
    assert reading["processes"] == [{"pid": 42, "ppid": 1001, "pcpu": 117.0,
                                     "etimes": 1500,
                                     "args": "/usr/bin/llama-server --port 7000",
                                     "rate": 0.0}]
    # No session was named, so the row carries no in_session key rather than
    # attributing the process to a session the scan never named.
    assert "in_session" not in reading["processes"][0]
    assert "pid=42 ppid=1001 rate=0.0% pcpu=117.0% etimes=1500s" in reading["sample"]
    assert reading["sample"].endswith(" key=delta-rate-over-1.0s")


def test_top_cpu_row_count_is_bounded_on_a_busy_host() -> None:
    from mishe_tauftauf import discovery

    stdout = "\n".join(f"  {pid}  {pid + 1}  {1.0 + pid / 10:.1f}  {pid} proc-{pid}" for pid in range(64))
    with patch("mishe_tauftauf.discovery.subprocess.run",
               return_value=_completed(stdout)), \
            patch("mishe_tauftauf.discovery._cpu_jiffies", side_effect=lambda pid: pid), \
            patch("mishe_tauftauf.discovery.time", _TimeShim(sleep=lambda seconds: None)):
        rows = discovery._top_cpu_processes()
    assert len(rows) == discovery.TOP_CPU_ROWS
    # Every process earns one tick, so the bound is reached by the row limit and
    # the tie order falls back to the lifetime average, highest first.
    rates = [row["rate"] for row in rows]
    assert rates == sorted(rates, reverse=True)
    pids = [row["pid"] for row in rows]
    assert pids == sorted(pids, reverse=True)










def test_descends_from_reports_unknown_rather_than_false_for_a_broken_chain() -> None:
    from mishe_tauftauf import discovery

    parents = {10: 11, 11: 12, 12: 0}
    # 13 exited before this snapshot, so its parent is unknown: descent is
    # undetermined, not absent, and must not be reported as outside the session.
    assert discovery._descends_from(10, parents, 12) is True
    assert discovery._descends_from(10, parents, 99) is False
    assert discovery._descends_from(13, parents, 12) is None
    assert discovery._descends_from(10, {}, 12) is None
    assert discovery._descends_from(10, {10: 11, 11: 10}, 12) is None








def _unit_block(ident: str, pythonpath: str) -> str:
    """One `systemctl --user show` record naming an effective PYTHONPATH."""
    return f"Id={ident}\nEnvironment=PYTHONPATH={pythonpath}\n"


def test_import_root_drops_a_trailing_src_component() -> None:
    from mishe_tauftauf import discovery

    assert discovery._import_root("/srv/releases/abc/src") == "/srv/releases/abc"
    assert discovery._import_root("/srv/checkout") == "/srv/checkout"
    assert discovery._import_root("") is None


def _root_with_sensors(root: Path, identifiers: list[str]) -> Path:
    """Write a release-shaped source root emitting the named sensor ids."""
    (root / "src" / "mishe_tauftauf").mkdir(parents=True, exist_ok=True)
    lines = ["def sample(home):", "    observed = []"]
    for identifier in identifiers:
        lines.append(f'    observed.append({{"id": "{identifier}", "kind": "read"}})')
    lines.append("    return observed")
    (root / "src" / "mishe_tauftauf" / "discovery.py").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")
    return root


def test_sensor_names_reads_the_ids_a_source_root_can_emit() -> None:
    from mishe_tauftauf import discovery

    root = _root_with_sensors(Path("/tmp") / f"sensor-names-{os.getpid()}", [
        "sense.proc.top-cpu", "sense.tmux.windows"])
    try:
        names, failure = discovery._sensor_names(str(root))
    finally:
        shutil.rmtree(root)
    assert failure is None
    assert names == {"sense.proc.top-cpu", "sense.tmux.windows"}


def test_sensor_names_reports_an_unparseable_release_instead_of_importing_it() -> None:
    from mishe_tauftauf import discovery

    root = _root_with_sensors(Path("/tmp") / f"sensor-broken-{os.getpid()}", [])
    (root / "src" / "mishe_tauftauf" / "discovery.py").write_text(
        "def broken(:\n", encoding="utf-8")
    try:
        names, failure = discovery._sensor_names(str(root))
    finally:
        shutil.rmtree(root)
    assert names == set()
    assert failure.startswith("module unparseable: invalid syntax")

def test_sensor_names_parses_each_content_once_and_edited_bytes_reparse(
        tmp_path: Path, monkeypatch) -> None:
    import ast

    from mishe_tauftauf import discovery

    class _CountingAst:
        """The ``ast`` module with a counting ``parse``; only ``discovery`` sees it."""

        def __init__(self) -> None:
            self.parse_calls = 0

        def __getattr__(self, name):
            return getattr(ast, name)

        def parse(self, source):
            self.parse_calls += 1
            return ast.parse(source)

    shim = _CountingAst()
    monkeypatch.setattr(discovery, "ast", shim)
    root = _root_with_sensors(tmp_path / "sensor-cache", ["sense.a.one"])
    first = discovery._sensor_names(str(root))
    second = discovery._sensor_names(str(root))
    assert first == ({"sense.a.one"}, None)
    assert second == first
    assert shim.parse_calls == 1

    # Edited bytes re-parse: the rewrite changes both content and size, so the
    # cache key cannot collide even on a coarse-mtime filesystem.
    _root_with_sensors(root, ["sense.aa.two-two"])
    third = discovery._sensor_names(str(root))
    assert third == ({"sense.aa.two-two"}, None)
    assert shim.parse_calls == 2

    # An unparseable root reports its failure and the failure itself is cached
    # only until the bytes change again.
    (root / "src" / "mishe_tauftauf" / "discovery.py").write_text(
        "def broken(:\n", encoding="utf-8")
    fourth = discovery._sensor_names(str(root))
    fifth = discovery._sensor_names(str(root))
    assert fourth[0] == set()
    assert fourth[1] is not None and fourth[1].startswith("module unparseable")
    assert fifth == fourth
    assert shim.parse_calls == 3

    _root_with_sensors(root, ["sense.aaa.three-three"])
    assert discovery._sensor_names(str(root)) == ({"sense.aaa.three-three"}, None)
    assert shim.parse_calls == 4


def test_sensor_coverage_names_a_sensor_the_pin_emits_but_a_service_dropped() -> None:
    from mishe_tauftauf import discovery

    pin = _root_with_sensors(Path("/tmp") / f"sensor-pin-{os.getpid()}", [
        "sense.proc.top-cpu", "sense.runtime.drift"])
    stale = _root_with_sensors(Path("/tmp") / f"sensor-stale-{os.getpid()}", [
        "sense.runtime.drift"])
    try:
        with patch("mishe_tauftauf.discovery._pinned_root",
                   return_value=(str(pin), None)):
            reading = discovery._sensor_coverage(Path("/tmp"), [str(stale)])
    finally:
        shutil.rmtree(pin)
        shutil.rmtree(stale)
    assert reading["state"] == "drift"
    assert reading["sample"] == f"{stale.name}=1 {stale.name} missing=sense.proc.top-cpu"
    assert reading["identity"]["missing"] == {str(stale): ["sense.proc.top-cpu"]}
    assert reading["identity"]["extra"] == {}


def test_sensor_coverage_reports_verified_when_a_service_emits_the_pins_set() -> None:
    from mishe_tauftauf import discovery

    pin = _root_with_sensors(Path("/tmp") / f"sensor-match-pin-{os.getpid()}", [
        "sense.proc.top-cpu", "sense.runtime.drift"])
    live = _root_with_sensors(Path("/tmp") / f"sensor-match-live-{os.getpid()}", [
        "sense.runtime.drift", "sense.proc.top-cpu"])
    try:
        with patch("mishe_tauftauf.discovery._pinned_root",
                   return_value=(str(pin), None)):
            reading = discovery._sensor_coverage(Path("/tmp"), [str(live)])
    finally:
        shutil.rmtree(pin)
        shutil.rmtree(live)
    assert reading["state"] == "verified"
    assert reading["sample"] == f"{live.name}=2"


def test_sensor_coverage_stays_unknown_without_an_imported_root() -> None:
    from mishe_tauftauf import discovery

    reading = discovery._sensor_coverage(Path("/tmp"), [])
    assert reading["state"] == "unknown"
    assert reading["sample"] == "no imported root to read"


def test_sensor_coverage_keeps_an_unreadable_pin_unknown_without_claiming_drift() -> None:
    from mishe_tauftauf import discovery

    live = _root_with_sensors(Path("/tmp") / f"sensor-weakpin-{os.getpid()}", [
        "sense.proc.top-cpu"])
    try:
        with patch("mishe_tauftauf.discovery._pinned_root",
                   return_value=(None, "pin invalid: not a clean worktree")):
            reading = discovery._sensor_coverage(Path("/tmp"), [str(live)])
    finally:
        shutil.rmtree(live)
    # The pin's own sensor set is unreadable, so the comparison has no ground
    # truth and the read stays unknown rather than naming every sensor missing.
    assert reading["state"] == "unknown"
    assert "pin sensor set unreadable: pin invalid: not a clean worktree" in reading["sample"]

def test_pinned_root_falls_back_to_pin_record_when_tree_is_dirty(tmp_path) -> None:
    # A dirty pinned release (an in-place pane update wrote a newer
    # tools/delivery_view.py into it, 2026-12-14) makes source_for refuse
    # the tree, but the sensor baseline only parses it: the record-named
    # directory must still serve, or coverage reads a false UNKNOWN.
    from mishe_tauftauf import discovery

    pin = _root_with_sensors(tmp_path / "pin", ["sense.proc.top-cpu"])
    home = tmp_path / "home"
    (home / "health").mkdir(parents=True)
    (home / "health" / "runtime-release.json").write_text(json.dumps(
        {"version": 1, "source": str(pin), "sha": "0" * 40}))
    root, failure = discovery._pinned_root(home, str(tmp_path))
    assert failure is None
    assert root == str(pin.resolve())

    live = _root_with_sensors(tmp_path / "live", [
        "sense.proc.top-cpu", "sense.tmux.windows"])
    try:
        reading = discovery._sensor_coverage(home, [str(live)])
    finally:
        shutil.rmtree(live.parent / "live", ignore_errors=True)
    # The named pin is the baseline, so the extra sensor reads drift,
    # not a false UNKNOWN from an unreadable baseline.
    assert reading["state"] == "drift"
    assert "added=sense.tmux.windows" in reading["sample"]


def test_sensor_coverage_names_a_sensor_a_service_added_that_the_pin_lacks() -> None:
    from mishe_tauftauf import discovery

    pin = _root_with_sensors(Path("/tmp") / f"sensor-extra-pin-{os.getpid()}", [
        "sense.runtime.drift"])
    live = _root_with_sensors(Path("/tmp") / f"sensor-extra-live-{os.getpid()}", [
        "sense.runtime.drift", "sense.tmux.windows"])
    try:
        with patch("mishe_tauftauf.discovery._pinned_root",
                   return_value=(str(pin), None)):
            reading = discovery._sensor_coverage(Path("/tmp"), [str(live)])
    finally:
        shutil.rmtree(pin)
        shutil.rmtree(live)
    assert reading["state"] == "drift"
    assert reading["sample"] == f"{live.name}=2 {live.name} added=sense.tmux.windows"

def test_sensor_coverage_exempts_the_declared_checkout_leading_the_pin() -> None:
    from mishe_tauftauf import discovery

    checkout = _root_with_sensors(Path("/tmp") / f"sensor-checkout-{os.getpid()}", [
        "sense.runtime.drift", "sense.tmux.windows"])
    home = checkout / "site"
    home.mkdir()
    pin = _root_with_sensors(Path("/tmp") / f"sensor-declared-pin-{os.getpid()}", [
        "sense.runtime.drift"])
    try:
        with patch("mishe_tauftauf.discovery._pinned_root",
                   return_value=(str(pin), None)):
            reading = discovery._sensor_coverage(home, [str(checkout)])
    finally:
        shutil.rmtree(checkout)
        shutil.rmtree(pin)
    # The coordinator is declared to import the development checkout, which may
    # lead the pin by a commit; an extra sensor there is expected, not drift.
    assert reading["state"] == "verified"
    assert reading["sample"] == f"{checkout.name}=2"
    assert reading["identity"]["extra"] == {}


def test_sensor_coverage_still_flags_a_sensor_the_declared_checkout_dropped() -> None:
    from mishe_tauftauf import discovery

    checkout = _root_with_sensors(Path("/tmp") / f"sensor-checkout-drop-{os.getpid()}", [
        "sense.runtime.drift"])
    home = checkout / "site"
    home.mkdir()
    pin = _root_with_sensors(Path("/tmp") / f"sensor-declared-pin-drop-{os.getpid()}", [
        "sense.runtime.drift", "sense.proc.top-cpu"])
    try:
        with patch("mishe_tauftauf.discovery._pinned_root",
                   return_value=(str(pin), None)):
            reading = discovery._sensor_coverage(home, [str(checkout)])
    finally:
        shutil.rmtree(checkout)
        shutil.rmtree(pin)
    # The exemption is one-directional: a sensor the checkout drops is the
    # 2026-10-04 frontier regression and must still read drift.
    assert reading["state"] == "drift"
    assert reading["sample"] == f"{checkout.name}=1 {checkout.name} missing=sense.proc.top-cpu"
    assert reading["identity"]["missing"] == {str(checkout): ["sense.proc.top-cpu"]}



def _top_pain(home: Path, slug: str, body: str) -> None:
    directory = home / "top-pains"
    directory.mkdir(exist_ok=True)
    path = directory / slug
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _renderer_root(root: Path, modules: dict[str, str]) -> Path:
    package = root / "src" / "mishe_tauftauf"
    package.mkdir(parents=True, exist_ok=True)
    for name, source in modules.items():
        (package / f"{name}.py").write_text(source, encoding="utf-8")
    return root


def test_top_pain_roots_expands_the_scripts_home_variable() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              "home=/srv/site\nexport PYTHONPATH=$home/artifacts/trial/runtime/src\n"
              "exec python -m mishe_tauftauf.wall_view --home \"$home\" --role senses\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert roots == [("/srv/site/artifacts/trial/runtime", "wall_view", "exported", "senses")]
    assert uncovered == []


def test_top_pain_roots_reads_every_entry_a_script_names() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "health",
              "export PYTHONPATH=/srv/snapshot/src\n"
              "python -m mishe_tauftauf.seed_culture_views --view health\n"
              "exec python -m mishe_tauftauf.wall_view --role health\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert roots == [("/srv/snapshot", "seed_culture_views", "exported", "health"),
                     ("/srv/snapshot", "wall_view", "exported", "health")]
    assert uncovered == []


def test_top_pain_roots_returns_an_inherited_renderer_with_marker() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "permissions",
              "exec python -m mishe_tauftauf.seed_culture_views --view permissions\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert roots == [("", "seed_culture_views", "inherited", "permissions")]
    assert uncovered == []


def test_top_pain_roots_reports_an_unresolvable_import_root() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              "export PYTHONPATH=$elsewhere/src\nexec python -m mishe_tauftauf.wall_view\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert roots == []
    assert uncovered == []
    assert failure == "top-pain senses import root unresolvable"


def test_top_pain_roots_reads_a_quoted_pythonpath() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              'export PYTHONPATH="/srv/snapshot/src"\n'
              "exec python -m mishe_tauftauf.wall_view\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert roots == [("/srv/snapshot", "wall_view", "exported", "senses")]
    assert uncovered == []


def test_top_pain_roots_leaves_a_longer_variable_unresolved() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              "home=/srv/site\nexport PYTHONPATH=$home_extra/src\n"
              "exec python -m mishe_tauftauf.wall_view\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert roots == []
    assert uncovered == []
    assert failure == "top-pain senses import root unresolvable"


def test_package_imports_reads_relative_and_absolute_forms() -> None:
    from mishe_tauftauf import discovery

    names = discovery._package_imports(
        "from . import seed_culture_views\n"
        "from .ci_watch import line\n"
        "from mishe_tauftauf import observations\n"
        "from mishe_tauftauf.feed import Feed\n"
        "import mishe_tauftauf.wall\n"
        "import os\n")
    assert names == {"seed_culture_views", "ci_watch", "observations", "feed", "wall"}















def _site_script(home: Path, name: str, source: str) -> None:
    (home / name).write_text(source, encoding="utf-8")


def test_site_script_chain_follows_one_level_of_site_scripts(tmp_path) -> None:
    from mishe_tauftauf import discovery

    (tmp_path / "plan_state.py").write_text(
        "from mishe_tauftauf.feed import Feed\n", encoding="utf-8")
    chain = discovery._site_script_chain(
        "from pathlib import Path\n"
        "from plan_state import main\n"
        "subprocess.run([sys.executable, str(site / 'auto_intake.py')])\n", tmp_path)
    # pathlib.py and auto_intake.py do not exist in the site home: only the
    # site script that does is followed, one level deep.
    assert chain == [("plan_state.py", "feed")]










def _pane_line(session: str, pid: str, home: Path, role: str) -> str:
    return (f"{session}|{pid}|env PYTHONPATH={home}/src python -m mishe_tauftauf "
            f"--home {home} pain watch {role} --interval 5|{home}")
























def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True,
                          text=True, timeout=15)


def _init_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    assert _git(root, "init", "--initial-branch=main").returncode == 0
    _git(root, "config", "user.email", "test@example.com")
    git_config = _git(root, "config", "user.name", "test")
    assert git_config.returncode == 0
    (root / "file.txt").write_text("one\n", encoding="utf-8")
    # The site home is plant-local, as .mishe-* is in the real checkout.
    (root / ".gitignore").write_text("site/\n", encoding="utf-8")
    _git(root, "add", "file.txt", ".gitignore")
    assert _git(root, "commit", "-m", "one").returncode == 0
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def _pushable_origin(root: Path, tmp_path: Path) -> None:
    origin = tmp_path / "origin.git"
    assert _git(root, "init", "--bare", str(origin)).returncode == 0
    _git(root, "remote", "add", "origin", str(origin))
    assert _git(root, "push", "origin", "main").returncode == 0


def _dangling_commit(root: Path) -> str:
    """A commit main cannot reach, on no branch."""
    assert _git(root, "checkout", "--detach", "main").returncode == 0
    (root / "side.txt").write_text("side\n", encoding="utf-8")
    _git(root, "add", "side.txt")
    assert _git(root, "commit", "-m", "side").returncode == 0
    sha = _git(root, "rev-parse", "HEAD").stdout.strip()
    assert _git(root, "checkout", "main").returncode == 0
    return sha


def _inventory_home(root: Path) -> Path:
    home = root / "site"
    home.mkdir(parents=True, exist_ok=True)
    return home


def test_branch_inventory_verified_when_main_is_the_sole_branch(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _pushable_origin(root, tmp_path)
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    assert reading["state"] == "verified"
    assert reading["sample"] == ("local=1 extra=none remote=1 extra_remote=none "
                                 "worktrees=1 nonmain=0 dirty=0 absent=0 strays=none "
                                 "nonmain_names=none dirty_names=none "
                                 "absent_names=none")


def test_branch_inventory_names_an_absent_worktree_instead_of_reading_unknown(tmp_path):
    """A registered worktree whose directory is gone is named, not swallowed.

    The live reading sat UNKNOWN with "worktree status unreadable:
    /tmp/disc-head" for a peer experiment's worktree that no longer exists.
    One dead path made the whole inventory opaque: the branch regime, the
    dirty bytes and the strays were all hidden behind it. The absence is a
    fact about the inventory and belongs in the reading, while a worktree
    that is present and still unreadable stays UNKNOWN.
    """
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _pushable_origin(root, tmp_path)
    gone = tmp_path / "gone-worktree"
    added = _git(root, "worktree", "add", "--detach", str(gone), "main")
    assert added.returncode == 0
    shutil.rmtree(gone)

    reading = discovery._repo_branch_inventory(_inventory_home(root))
    assert reading["state"] != "unknown"
    assert reading["absent"] == [str(gone)]
    assert "absent=1" in reading["sample"]
    assert str(gone) in reading["sample"]


def test_branch_inventory_drift_on_an_extra_local_branch(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _git(root, "branch", "revert-check")
    _pushable_origin(root, tmp_path)
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    assert reading["state"] == "drift"
    assert reading["extra"] == ["revert-check"]
    assert "extra=revert-check" in reading["sample"]


def test_branch_inventory_drift_on_an_extra_remote_ref(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _pushable_origin(root, tmp_path)
    assert _git(root, "push", "origin", "main:refs/heads/feature-x").returncode == 0
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    assert reading["state"] == "drift"
    assert reading["extra_remote"] == ["feature-x"]
    assert "extra_remote=feature-x" in reading["sample"]


def test_branch_inventory_drift_on_a_release_worktree_at_a_non_main_commit(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    side = _dangling_commit(root)
    _pushable_origin(root, tmp_path)
    release = root / "site" / "releases" / side[:7]
    release.parent.mkdir(parents=True, exist_ok=True)
    assert _git(root, "worktree", "add", "--detach", str(release), side).returncode == 0
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    # Releases are pinned from pushed main SHAs: a non-main commit there is a
    # delivery anomaly.
    assert reading["state"] == "drift"
    assert reading["nonmain"] == 1
    assert reading["nonmain_names"] == [f"releases/{side[:7]}"]
    assert reading["drift"] == [f"releases/{side[:7]}"]


def test_branch_inventory_reports_a_sanctioned_nonmain_worktree(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    side = _dangling_commit(root)
    _pushable_origin(root, tmp_path)
    sanctioned = root / "site" / "worktrees" / "cgroup-current"
    sanctioned.parent.mkdir(parents=True, exist_ok=True)
    assert _git(root, "worktree", "add", "--detach", str(sanctioned), side).returncode == 0
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    # The preservation area holds unique commits by design: reported, not drift.
    assert reading["state"] == "verified"
    assert reading["nonmain"] == 1
    assert reading["nonmain_names"] == ["worktrees/cgroup-current"]
    assert reading["drift"] == []


def _release(home: Path, sha: str, *, worktree: bool = True, age_days: float = 0.0) -> Path:
    """Create one ``releases/<sha>`` entry; a git worktree carries a ``.git`` file."""
    path = home / "releases" / sha
    path.mkdir(parents=True, exist_ok=True)
    if worktree:
        (path / ".git").write_text("gitdir: /nonexistent\n", encoding="utf-8")
    stamp = datetime.now(timezone.utc).timestamp() - age_days * 86400.0
    os.utime(path, (stamp, stamp))
    return path


def _bounded_bytes(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "_release_tree_bytes", lambda root, **_: 1024)


def test_release_retention_absent_releases_reads_unknown(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    _bounded_bytes(monkeypatch)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "unknown"
    assert reading["sample"] == "releases directory absent"


def test_release_retention_root_scan_failure_is_unknown(tmp_path, monkeypatch):
    home = tmp_path / "site"
    tree = _release(home, "a" * 40)
    original_scandir = os.scandir

    def fail_root(path):
        if Path(path) == tree:
            raise PermissionError(13, "controlled root failure", str(path))
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", fail_root)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "unknown"
    assert reading["bytes"] is None
    assert "bytes=unread" in reading["sample"]


def test_release_retention_unreadable_root_listing_is_unknown(tmp_path, monkeypatch):
    home = tmp_path / "site"
    releases = home / "releases"
    releases.mkdir(parents=True)
    original_iterdir = Path.iterdir

    def fail_listing(path):
        if path == releases:
            raise PermissionError(13, "controlled listing failure", str(path))
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", fail_listing)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "unknown"
    assert reading["sample"] == "releases directory unreadable"


def test_release_retention_unread_root_is_routed_in_discovery_notice(tmp_path, monkeypatch):
    home = tmp_path / "site"
    tree = _release(home, "a" * 40)
    original_scandir = os.scandir

    def fail_root(path):
        if Path(path) == tree:
            raise PermissionError(13, "controlled root failure", str(path))
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", fail_root)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    reading = discovery._repo_release_retention(home)
    snapshot = {"created": "2026-11-19T10:00:00Z", "node": "test", "observations": [reading]}
    discovery._notify_scan(home, snapshot, None, home / "discovery" / "sample.json")
    body = Feed(home).entries()[-1].body
    assert "Unknown readings: sense.repo.release-retention" in body
    assert "bytes=unread" in body
    assert "senses should verify" in body


def test_release_retention_unread_bytes_are_unknown(tmp_path, monkeypatch):
    home = tmp_path / "site"
    _release(home, "a" * 40)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    monkeypatch.setattr(discovery, "_release_tree_bytes", lambda root, **_: None)
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "unknown"
    assert "bytes=unread" in reading["sample"]


def test_release_tree_unreadable_descendant_is_unknown(tmp_path, monkeypatch):
    root = tmp_path / "releases"
    child = root / "child"
    child.mkdir(parents=True)
    (root / "visible").write_bytes(b"abc")
    original_scandir = os.scandir

    def fail_child(path):
        if Path(path) == child:
            raise PermissionError(13, "controlled child failure", str(path))
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", fail_child)
    assert discovery._release_tree_bytes(root) is None


def test_release_retention_unread_descendant_routes_unknown(tmp_path, monkeypatch):
    home = tmp_path / "site"
    child = _release(home, "b" * 40)
    (child / "large").write_bytes(b"hidden")
    original_scandir = os.scandir

    def fail_child(path):
        if Path(path) == child:
            raise PermissionError(13, "controlled child failure", str(path))
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", fail_child)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "unknown"
    assert reading["bytes"] is None
    snapshot = {"created": "2026-11-19T10:00:00Z", "node": "test", "observations": [reading]}
    discovery._notify_scan(home, snapshot, None, home / "discovery" / "sample.json")
    assert "Unknown readings: sense.repo.release-retention" in Feed(home).entries()[-1].body


def test_release_tree_unreadable_file_stat_is_unknown(tmp_path, monkeypatch):
    root = tmp_path / "releases"
    root.mkdir()
    hidden = root / "hidden"
    hidden.write_bytes(b"hidden")
    original_lstat = os.lstat

    def fail_file(path, *args, **kwargs):
        if Path(path) == hidden:
            raise PermissionError(13, "controlled stat failure", str(path))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", fail_file)
    assert discovery._release_tree_bytes(root) is None


def test_release_retention_keeps_known_drift_when_bytes_unread(tmp_path, monkeypatch):
    home = tmp_path / "site"
    for i in range(discovery._RELEASE_RETENTION_KEEP + 1):
        _release(home, f"{i + 1:040x}")
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    monkeypatch.setattr(discovery, "_release_tree_bytes", lambda root, **_: None)
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "drift"
    assert "bytes=unread" in reading["sample"]
    assert "beyond keep" in reading["sample"]


def test_release_retention_bounded_keeps_read_verified(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    live = "a" * 40
    _release(home, live, age_days=30)
    for i in range(4):
        _release(home, f"{i:040x}", age_days=30 - i)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: {live})
    _bounded_bytes(monkeypatch)
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "verified"
    assert reading["worktrees"] == 5
    assert reading["live"] == 1
    assert reading["reclaimable"] == 4
    assert reading["kept"] == 4
    assert reading["over"] == 0


def test_release_retention_over_keep_reads_drift(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    live = "b" * 40
    _release(home, live, age_days=30)
    for i in range(20):
        _release(home, f"{i + 1:040x}", age_days=30 - i)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: {live})
    _bounded_bytes(monkeypatch)
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "drift"
    assert reading["reclaimable"] == 20
    assert reading["over"] == 20 - discovery._RELEASE_RETENTION_KEEP
    assert "beyond keep" in reading["sample"]

def test_release_retention_pending_review_hold_is_not_reclaimable(tmp_path, monkeypatch):
    from mishe_tauftauf import disk_budget, discovery

    home = tmp_path / "site"
    home.mkdir()
    held_sha = "d" * 40
    _release(home, held_sha, age_days=30)
    for i in range(20):
        _release(home, f"{i + 1:040x}", age_days=30 - i)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    monkeypatch.setattr(disk_budget, "_pending_review_release_names", lambda h: {held_sha})
    _bounded_bytes(monkeypatch)
    reading = discovery._repo_release_retention(home)
    assert reading["held"] == 1
    assert reading["held_names"] == [held_sha]
    assert reading["reclaimable"] == 20
    assert reading["over"] == 20 - discovery._RELEASE_RETENTION_KEEP
    assert "held=1" in reading["sample"]


def test_release_retention_unreadable_review_ledger_reads_unknown(tmp_path, monkeypatch):
    from mishe_tauftauf import disk_budget, discovery

    home = tmp_path / "site"
    (home / "releases").mkdir(parents=True)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    monkeypatch.setattr(disk_budget, "_pending_review_release_names",
                        lambda h: (_ for _ in ()).throw(ValueError("ledger unreadable")))
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "unknown"
    assert "pending-review ledger unreadable" in reading["sample"]


def test_release_retention_byte_ceiling_reads_drift(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    live = "c" * 40
    _release(home, live, age_days=30)
    for i in range(2):
        _release(home, f"{i + 1:040x}", age_days=30 - i)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: {live})
    monkeypatch.setattr(discovery, "_release_tree_bytes", lambda root, **_: 3 * 2**30)
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "drift"
    assert reading["bytes"] == 6 * 2**30
    assert "GiB reclaimable exceeds" in reading["sample"]


def test_release_retention_held_bytes_do_not_exceed_the_ceiling(tmp_path, monkeypatch):
    from mishe_tauftauf import disk_budget, discovery

    home = tmp_path / "site"
    home.mkdir()
    held_sha = "d" * 40
    held_tree = _release(home, held_sha)
    _release(home, "e" * 40)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: set())
    monkeypatch.setattr(disk_budget, "_pending_review_release_names", lambda h: {held_sha})
    monkeypatch.setattr(discovery, "_release_tree_bytes",
                        lambda root, **_: 3 * 2**30 if Path(root) == held_tree else 1024)
    reading = discovery._repo_release_retention(home)
    assert reading["state"] == "verified"
    assert reading["bytes"] == 1024
    assert reading["held"] == 1
    assert "exceeds" not in reading["sample"]


def test_release_retention_legacy_copy_is_not_a_worktree(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    live = "d" * 40
    _release(home, live, age_days=30)
    legacy = home / "releases" / "0a95df6f"
    legacy.mkdir(parents=True, exist_ok=True)
    os.utime(legacy, (datetime.now(timezone.utc).timestamp() - 30 * 86400.0,) * 2)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: {live})
    _bounded_bytes(monkeypatch)
    reading = discovery._repo_release_retention(home)
    assert reading["legacy"] == 1
    assert reading["worktrees"] == 1
    assert reading["reclaimable"] == 0


def test_release_retention_reads_a_configured_unit_file_reference(tmp_path):
    from mishe_tauftauf import discovery

    unit_root = tmp_path / "units"
    unit_root.mkdir()
    sha = "e" * 40
    (unit_root / "mishe-x.service").write_text(
        f"Environment=PYTHONPATH=/home/u/.mishe-tauftauf/releases/{sha}/src\n",
        encoding="utf-8")
    assert sha in discovery._referenced_release_names(unit_root)


def test_release_retention_reports_oldest_age_and_recent_creations(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    live = "f" * 40
    _release(home, live, age_days=30)
    _release(home, f"{1:040x}", age_days=12)
    _release(home, f"{2:040x}", age_days=1)
    monkeypatch.setattr(discovery, "_referenced_release_names", lambda: {live})
    _bounded_bytes(monkeypatch)
    reading = discovery._repo_release_retention(home)
    assert reading["oldest_days"] > 11
    assert reading["created_recent"] == 1
    assert "created7d=1" in reading["sample"]


def test_branch_inventory_drift_on_an_external_nonmain_worktree(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    side = _dangling_commit(root)
    _pushable_origin(root, tmp_path)
    external = root / "external" / "draft"
    external.parent.mkdir(parents=True, exist_ok=True)
    assert _git(root, "worktree", "add", "--detach", str(external), side).returncode == 0
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    # Unique commits belong on main or in the preservation area.
    assert reading["state"] == "drift"
    assert reading["drift"] == [str(external)]


def test_branch_inventory_reports_dirty_worktree_bytes(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _pushable_origin(root, tmp_path)
    draft = root / "site" / "worktrees" / "draft"
    draft.parent.mkdir(parents=True, exist_ok=True)
    assert _git(root, "worktree", "add", "--detach", str(draft)).returncode == 0
    (draft / "draft.txt").write_text("uncommitted\n", encoding="utf-8")
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    assert reading["state"] == "verified"
    assert reading["dirty"] == 1
    assert reading["dirty_names"] == ["worktrees/draft"]


def test_branch_inventory_names_untracked_strays_in_the_shared_checkout(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _pushable_origin(root, tmp_path)
    (root / "notes").mkdir()
    (root / "notes" / "senses-1-wall.md").write_text("scratch\n", encoding="utf-8")
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    # A local note written against a repo-root-relative path is not ignored, so
    # a broad `git add` would commit it. `dirty` alone names only the worktree;
    # the reader must see which bytes, or the hazard stays anonymous.
    assert reading["strays"] == ["notes/"]
    assert "strays=notes/" in reading["sample"]
    # The pane truncates the sample at 120 chars, so the hazard must land before
    # the long nonmain/dirty name lists or the operator never sees it.
    assert reading["sample"].index("strays=") < 120
    assert reading["dirty"] == 1
    assert reading["state"] == "verified"


def test_branch_inventory_strays_exclude_ignored_and_tracked_entries(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _pushable_origin(root, tmp_path)
    (root / "site" / "notes").mkdir(parents=True)
    (root / "site" / "notes" / "kept.md").write_text("kept\n", encoding="utf-8")
    (root / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    _git(root, "add", "tracked.txt")
    assert _git(root, "commit", "-m", "tracked").returncode == 0
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    # The ignored site home and a committed file are not strays; the field must
    # not flag the site's own notes as checkout debris.
    assert reading["strays"] == []
    assert "strays=none" in reading["sample"]


def test_branch_inventory_stray_names_are_not_c_quoted(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _pushable_origin(root, tmp_path)
    (root / "my notes").mkdir()
    (root / "my notes" / "x.md").write_text("scratch\n", encoding="utf-8")
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    # git C-quotes a path with a space unless `-z` is passed, so without the
    # flag the reader would see an escaped string instead of the real path.
    assert reading["strays"] == ["my notes/"]
    assert '"my notes/"' not in reading["sample"]


def test_branch_inventory_unknown_when_not_a_git_repo(tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    reading = discovery._repo_branch_inventory(home)
    assert reading["state"] == "unknown"
    assert reading["sample"] == "not a git repo"


def test_branch_inventory_unknown_when_the_remote_is_unreadable(tmp_path):
    from mishe_tauftauf import discovery

    root = tmp_path / "checkout"
    _init_repo(root)
    _git(root, "remote", "add", "origin", str(tmp_path / "missing-origin.git"))
    reading = discovery._repo_branch_inventory(_inventory_home(root))
    assert reading["state"] == "unknown"
    assert reading["sample"] == "remote heads unreadable"


def _ghost_tree(root: Path, name: str, files: dict[str, str], mtime: float) -> None:
    ghost = root / name
    ghost.mkdir(parents=True, exist_ok=True)
    for relative, text in files.items():
        path = ghost / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (mtime, mtime))


def _ordered_checkout_scan(checkout: Path, ordered: list[SimpleNamespace]):
    """A ``scandir`` factory yielding ``ordered`` entries at the checkout root.

    A bound on inspected names is only meaningfully tested when the order of
    the checkout's own entries is fixed: the real directory yields them in
    filesystem order, so whether a reserved root sits before or behind an
    ordinary prefix is left to chance. Everything outside the checkout scan
    keeps the real directory, so only one reading path is shaped.
    """
    seen: list[str] = []
    real_scandir = os.scandir

    class OrderedScan:
        def __init__(self, entries):
            self._entries = iter(entries)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return self

        def __next__(self):
            item = next(self._entries)
            seen.append(item.name)
            return item

    def ordered_scandir(path):
        if os.fspath(path) == str(checkout):
            return OrderedScan(ordered)
        return real_scandir(path)

    return ordered_scandir, seen


def test_ghost_site_homes_verified_when_only_the_site_home_exists(tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / ".mishe-plant"
    home.mkdir(parents=True)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "verified"
    assert reading["sample"] == ("ghost-homes=0 files=0 holding=none nested=0 "
                                 "newest=none")
    assert reading["ghosts"] == []


def test_ghost_site_homes_drift_names_a_reserved_home_that_is_not_this_site(tmp_path):
    from mishe_tauftauf import discovery

    # The live shape: the site home is itself reserved-named, so the reader must
    # resolve paths rather than skip every `.mishe-*` entry by name.
    home = tmp_path / ".mishe-tauftauf"
    home.mkdir(parents=True)
    _ghost_tree(tmp_path, ".mishe-tauftauft", {"walls/senses.md": "ghost wall\n"}, 1_000.0)
    reading = discovery._ghost_site_homes(home, now=1_000.0 + 7_200)
    assert reading["state"] == "drift"
    assert reading["ghosts"] == [".mishe-tauftauft"]
    assert reading["holding"] == [".mishe-tauftauft"]
    assert reading["files"] == {".mishe-tauftauft": 1}
    assert reading["total"] == 1
    assert reading["nested"] == []
    assert reading["newest"][".mishe-tauftauft"]["age_s"] == 7_200
    assert "ghost-homes=1 files=1 holding=.mishe-tauftauft no-process=.mishe-tauftauft nested=0" in reading["sample"]
    assert "newest=.mishe-tauftauft age=2h0m" in reading["sample"]
    assert reading["files_at_least"] is False


def test_ghost_site_homes_no_process_excludes_a_ghost_a_running_process_names(monkeypatch, tmp_path):
    """A ghost a running process names drops out of the ``no-process`` list.

    The reference scan is process-only, so its miss is labelled ``no-process``,
    never ``stale``: a configured-but-not-running unit stays UNKNOWN. A hit must
    not be reported under that miss label.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / ".mishe-tauftauf"
    home.mkdir(parents=True)
    _ghost_tree(tmp_path, ".mishe-tauftauft", {"walls/senses.md": "ghost wall\n"}, 1_000.0)

    monkeypatch.setattr(discovery, "_home_referenced_by_process",
                        lambda path: Path(path).name == ".mishe-tauftauft")
    reading = discovery._ghost_site_homes(home)
    assert reading["ghosts"] == [".mishe-tauftauft"]
    assert reading["no_process"] == []
    assert "no-process=" not in reading["sample"]


def test_ghost_site_homes_counts_nested_ghost_directories(tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    _ghost_tree(tmp_path, ".mishe-tauftauft", {
        "walls/discover.md": "snapshot\n",
        ".mishe-tauftauf/research/note.md": "nested\n",
    }, 2_000.0)
    reading = discovery._ghost_site_homes(home, now=2_000.0 + 60)
    assert reading["state"] == "drift"
    assert reading["total"] == 2
    assert reading["nested"] == [".mishe-tauftauft/.mishe-tauftauf"]
    assert "nested=1" in reading["sample"]


def test_ghost_site_homes_reports_empty_ghost_directories_without_files(tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    (tmp_path / ".mishe-tauftauftau").mkdir()
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "drift"
    assert reading["ghosts"] == [".mishe-tauftauftau"]
    assert reading["empty"] == [".mishe-tauftauftau"]
    assert reading["holding"] == []
    assert reading["total"] == 0
    assert "holding=none empty=.mishe-tauftauftau" in reading["sample"]


def test_ghost_site_homes_dates_an_empty_ghost_root_by_its_own_mtime(tmp_path):
    """An empty ghost has no file to age, so the root's own time dates the stray.

    A reserved-root directory holding nothing is still a live typo: with no
    file to age, the reading had no temporal validity for the empty class, so a
    fresh stray could not be told from an ancient leftover.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    ghost = tmp_path / ".mishe-tauftaft"
    ghost.mkdir()
    os.utime(ghost, (1_000.0, 1_000.0))
    reading = discovery._ghost_site_homes(home, now=1_000.0 + 3_600)
    assert reading["state"] == "drift"
    assert reading["empty"] == [".mishe-tauftaft"]
    assert reading["total"] == 0
    assert reading["newest"][".mishe-tauftaft"]["age_s"] == 3_600
    assert "empty=.mishe-tauftaft" in reading["sample"]
    assert "newest=.mishe-tauftaft age=1h0m" in reading["sample"]


def test_ghost_site_homes_caps_the_enumeration_to_a_lower_bound(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_FILE_LIMIT", 2)
    _ghost_tree(tmp_path, ".mishe-tauftauft", {
        "a.md": "1\n", "b.md": "2\n", "c.md": "3\n"}, 3_000.0)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "drift"
    assert reading["files_at_least"] is True
    assert reading["files"] == {".mishe-tauftauft": 2}
    assert "files>=2" in reading["sample"]


def test_ghost_site_homes_caps_tree_count_and_marks_the_lower_bound(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_ROOT_LIMIT", 2)
    for index in range(6):
        _ghost_tree(tmp_path, f".mishe-ghost{index}", {"walls/a.md": "x\n"}, 1_000.0)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "drift"
    assert len(reading["ghosts"]) == 2  # identity holds at most the examined trees
    assert reading["total"] == 2  # no later tree was walked
    assert reading["roots_at_least"] is True
    assert reading["work_truncated"] is False
    assert "ghost-homes=2+" in reading["sample"]
    assert "files=2" in reading["sample"]


def test_ghost_site_homes_bounds_work_on_a_directory_only_tree(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_WORK_LIMIT", 8)
    tree = tmp_path / ".mishe-deep"
    # A tree of directories and no files: unbounded names, zero counted files.
    cursor = tree
    for level in range(30):
        cursor = cursor / f"level{level:02d}"
        cursor.mkdir(parents=True)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "drift"
    assert reading["work_truncated"] is True
    assert reading["roots_at_least"] is True
    assert reading["total"] == 0
    assert "names-truncated" in reading["sample"]
    assert "files>=0" in reading["sample"]  # a partial count still never reads clean
    assert "empty=.mishe-deep" in reading["sample"]  # the walked tree stays listed


def test_ghost_site_homes_caps_nested_identity_and_marks_the_lower_bound(tmp_path, monkeypatch):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_IDENTITY_LIMIT", 2)
    tree = tmp_path / ".mishe-tauftauft"
    tree.mkdir(parents=True)
    for index in range(5):
        (tree / f".mishe-lane{index}").mkdir()
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "drift"
    assert len(reading["nested"]) == 2  # identity is capped, not full
    assert reading["nested_truncated"] is True
    assert "nested=2+" in reading["sample"]
    assert reading["files_at_least"] is False
    assert "files=0" in reading["sample"]


def test_ghost_site_homes_stays_exact_under_every_cap(tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    _ghost_tree(tmp_path, ".mishe-tauftauft", {
        "walls/a.md": "1\n", ".mishe-other/b.md": "2\n"}, 4_000.0)
    reading = discovery._ghost_site_homes(home, now=4_000.0 + 60)
    assert reading["roots_at_least"] is False
    assert reading["nested_truncated"] is False
    assert reading["work_truncated"] is False
    assert reading["sample"].endswith("newest=.mishe-tauftauft age=1m0s")
    assert reading["nested"] == [".mishe-tauftauft/.mishe-other"]


def test_ghost_site_homes_unknown_when_a_ghost_tree_cannot_be_walked(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    (tmp_path / ".mishe-tauftauft").mkdir()

    real_scandir = os.scandir

    def refusing_scan(path):
        if Path(path).name == ".mishe-tauftauft":
            raise PermissionError(13, "Permission denied", "")
        return real_scandir(path)

    monkeypatch.setattr(discovery.os, "scandir", refusing_scan)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "unknown"
    assert "ghost home unreadable: .mishe-tauftauft" in reading["sample"]
    assert "count" not in reading


def test_ghost_site_homes_names_a_reserved_root_symlink_without_traversing_it(tmp_path):
    """A reserved root symlink is checkout-scope evidence, never a traversal.

    ``Path.is_dir()`` follows symlinks, so a reserved root pointing at a
    directory outside the checkout used to be walked: its names, file counts
    and newest-file ages were reported under a checkout name. The root name
    itself is in scope, so it is recorded as a ghost and its file count is
    left unmeasured rather than read as a clean zero.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / ".mishe-plant"
    home.mkdir(parents=True)
    # An external target reachable only by crossing the symlink: nothing under
    # it may be counted, named or dated by a checkout reading.
    outside = tmp_path.parent / f"ghost-outside-{tmp_path.name}"
    outside.mkdir()
    try:
        (outside / "external-file.md").write_text("external\n", encoding="utf-8")
        (outside / "external-dir").mkdir()
        os.symlink(outside, tmp_path / ".mishe-tauftauft")
        reading = discovery._ghost_site_homes(home)
    finally:
        shutil.rmtree(outside, ignore_errors=True)

    assert reading["state"] == "drift"
    assert reading["ghosts"] == [".mishe-tauftauft"]
    assert reading["symlinked"] == [".mishe-tauftauft"]
    assert reading["symlinked_truncated"] is False
    assert reading["files"] == {} and reading["total"] == 0
    assert reading["holding"] == [] and reading["empty"] == []
    assert reading["newest"] == {}
    assert "external-file" not in reading["sample"]
    assert "external-dir" not in reading["sample"]
    # One unmeasured root makes the file count a lower bound, not an exact 0.
    assert reading["files_at_least"] is True
    assert ("ghost-homes=1 files>=0 holding=none no-process=.mishe-tauftauft nested=0 symlink=.mishe-tauftauft"
            in reading["sample"])


def test_ghost_site_homes_counts_one_tree_once_through_two_names(tmp_path):
    """An in-checkout alias to another ghost tree is not a second tree.

    Following the alias would walk the same tree twice and report its files
    under both names, so the aliased root is recorded and never walked.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    _ghost_tree(tmp_path, ".mishe-tauftauft", {"walls/senses.md": "ghost\n"}, 6_000.0)
    os.symlink(tmp_path / ".mishe-tauftauft", tmp_path / ".mishe-tauftauftau")
    reading = discovery._ghost_site_homes(home, now=6_000.0 + 60)
    assert reading["state"] == "drift"
    assert reading["ghosts"] == [".mishe-tauftauft", ".mishe-tauftauftau"]
    assert reading["symlinked"] == [".mishe-tauftauftau"]
    assert reading["files"] == {".mishe-tauftauft": 1}
    assert reading["total"] == 1
    assert reading["files_at_least"] is True  # the alias's own count is unmeasured


def test_ghost_site_homes_skips_a_reserved_root_symlink_to_this_site_home(tmp_path):
    """An alias to this site's own home is this home, not a ghost.

    The reserved name resolves to the site home, so the reading keeps its
    clean zero instead of naming its own home as a second site directory.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / ".mishe-tauftauf"
    home.mkdir(parents=True)
    (home / "walls").mkdir()
    os.symlink(home, tmp_path / ".mishe-tauftauft")
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "verified"
    assert reading["ghosts"] == []
    assert reading["symlinked"] == []
    assert reading["sample"] == ("ghost-homes=0 files=0 holding=none nested=0 "
                                "newest=none")


def test_ghost_site_homes_caps_reserved_root_symlink_identity(tmp_path, monkeypatch):
    """Symlink names are retained under the shared identity budget.

    Every other identity class counts past its cap and marks the lower bound;
    symlinked roots must not lose that marker just because they are not walked.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    outside = tmp_path.parent / f"ghost-outside-{tmp_path.name}"
    outside.mkdir()
    try:
        monkeypatch.setattr(discovery, "GHOST_IDENTITY_LIMIT", 2)
        for index in range(5):
            os.symlink(outside, tmp_path / f".mishe-ghost{index}")
        reading = discovery._ghost_site_homes(home)
    finally:
        shutil.rmtree(outside, ignore_errors=True)

    assert reading["state"] == "drift"
    assert len(reading["symlinked"]) == 2
    assert reading["symlinked_truncated"] is True
    assert "symlink=.mishe-ghost0,.mishe-ghost1+" in reading["sample"]
    assert reading["files"] == {}


def test_ghost_site_homes_refuses_to_walk_a_symlinked_nested_directory(tmp_path):
    """Nested directory symlinks stay outside the file count and the age.

    A symlinked directory inside a walked tree resolves outside the checkout.
    Descending it was already refused; it also is no longer counted as a file
    or stat'ed, so an external object's mtime cannot become this reading's
    newest-file age.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    _ghost_tree(tmp_path, ".mishe-tauftauft", {"walls/keep.md": "ghost\n"}, 7_000.0)
    outside = tmp_path.parent / f"ghost-outside-{tmp_path.name}"
    outside.mkdir()
    try:
        (outside / "external-file.md").write_text("external\n", encoding="utf-8")
        # A future external mtime would read as a negative age if it leaked.
        os.utime(outside, (9_000.0, 9_000.0))
        os.symlink(outside, tmp_path / ".mishe-tauftauft" / "linked-out")
        reading = discovery._ghost_site_homes(home, now=7_000.0 + 60)
    finally:
        shutil.rmtree(outside, ignore_errors=True)

    assert reading["state"] == "drift"
    assert reading["files"] == {".mishe-tauftauft": 1}
    assert reading["total"] == 1
    assert reading["newest"][".mishe-tauftauft"]["age_s"] == 60
    assert reading["symlinked"] == []
    assert "external-file" not in reading["sample"]
    assert reading["files_at_least"] is False


def test_ghost_site_homes_carries_one_name_budget_across_every_tree(tmp_path, monkeypatch):
    """Aggregate name work is one scan-wide budget, not one per ghost tree.

    Per-tree budgets let a checkout with many modest ghost trees spend
    limit * trees names while each tree stays far under its own bound, so the
    scan-wide reading advertises a bound it never enforces.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_WORK_LIMIT", 10)
    for index in range(6):
        _ghost_tree(tmp_path, f".mishe-lane{index}", {
            f"d{level:02d}/keep.md": "x\n" for level in range(3)}, 1_000.0)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "drift"
    assert reading["work_truncated"] is True
    assert reading["roots_at_least"] is True
    assert "names-truncated" in reading["sample"]
    # No tree is walked to completion once the shared budget runs out, so the
    # file count is a lower bound rather than an exact total.
    assert reading["total"] < 6 * 6
    assert reading["files_at_least"] is True


def test_ghost_site_homes_stops_enumerating_the_checkout_at_the_root_cap(tmp_path, monkeypatch):
    """Checkout enumeration stops at the root cap instead of reading every entry.

    Reading every directory entry before applying the root cap leaves the
    scan unbounded in the checkout's own size; the bound must stop the
    enumeration itself and mark the count as a lower bound. The cap counts
    reserved roots: ordinary entries around them are covered by the separate
    total-name budget, so this bound must not be asserted over every name the
    checkout happens to yield.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_ROOT_LIMIT", 2)
    for index in range(6):
        _ghost_tree(tmp_path, f".mishe-ghost{index}", {"walls/a.md": "x\n"}, 1_000.0)
    # Fixed order: an ordinary name, three reserved roots, an ordinary name,
    # then the remaining reserved roots. The root cap counts reserved roots
    # only, so the scan stops on the first reserved root past the cap no
    # matter how many ordinary entries surround the reserved run.
    ordered = [SimpleNamespace(name="ordinary0", path=str(tmp_path / "ordinary0"))]
    ordered.extend(
        SimpleNamespace(name=f".mishe-ghost{index}",
                        path=str(tmp_path / f".mishe-ghost{index}"))
        for index in range(3)
    )
    ordered.append(SimpleNamespace(name="ordinary1", path=str(tmp_path / "ordinary1")))
    ordered.extend(
        SimpleNamespace(name=f".mishe-ghost{index}",
                        path=str(tmp_path / f".mishe-ghost{index}"))
        for index in range(3, 6)
    )
    ordered_scandir, seen = _ordered_checkout_scan(tmp_path, ordered)
    monkeypatch.setattr(discovery.os, "scandir", ordered_scandir)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "drift"
    assert reading["ghosts"] == [".mishe-ghost0", ".mishe-ghost1"]
    assert reading["roots_at_least"] is True
    assert "ghost-homes=2+" in reading["sample"]
    # Enumeration stopped once the cap was exceeded instead of reading every
    # directory entry: exactly one reserved root past the cap was inspected,
    # and the entries behind the stop point were never reached.
    reserved_seen = [name for name in seen if name.startswith(".mishe-")]
    assert len(reserved_seen) == discovery.GHOST_ROOT_LIMIT + 1
    assert "ordinary1" not in seen
    assert ".mishe-ghost3" not in seen


def test_ghost_site_homes_unknown_when_the_checkout_cannot_be_enumerated(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)

    class RefusingScan:
        def __enter__(self):
            raise PermissionError(13, "Permission denied", "")

        def __exit__(self, *exc):
            return False

    def refusing_scandir(path):
        return RefusingScan()

    monkeypatch.setattr(discovery.os, "scandir", refusing_scandir)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "unknown"
    assert "checkout root unreadable" in reading["sample"]
    assert "count" not in reading


def test_ghost_site_homes_caps_total_checkout_names_inspected(tmp_path, monkeypatch):
    """Total checkout-root names inspected are bounded, reserved or not.

    Charging only reserved names leaves the scan unbounded in the checkout's
    own size: arbitrarily many ordinary entries before the reserved ones are
    still inspected, and the reading never marks the truncation. The budget
    must cover every inspected name and stop the enumeration itself.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_SCAN_LIMIT", 8)
    for index in range(8):
        (tmp_path / f"ordinary{index}").write_text("x\n", encoding="utf-8")
    for index in range(10):
        _ghost_tree(tmp_path, f".mishe-ghost{index}", {"walls/a.md": "x\n"}, 1_000.0)
    seen: list[str] = []
    real_scandir = os.scandir

    class CountingScan:
        def __init__(self, entries, is_checkout):
            self._entries = iter(entries)
            self._is_checkout = is_checkout

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return self

        def __next__(self):
            item = next(self._entries)
            if self._is_checkout:
                seen.append(item.name)
            return item

    def counting_scandir(path):
        return CountingScan(real_scandir(path), os.fspath(path) == str(tmp_path))

    monkeypatch.setattr(discovery.os, "scandir", counting_scandir)
    reading = discovery._ghost_site_homes(home)
    # The scan stopped one name past the budget instead of walking every
    # checkout-root entry, whatever their order and reservation class.
    assert len(seen) == discovery.GHOST_SCAN_LIMIT + 1
    # Nine of the nineteen checkout-root entries are ordinary, so eight
    # inspected names reach a ghost before the budget runs out: presence is
    # established and the retained count stays an explicit lower bound.
    assert reading["state"] == "drift"
    assert reading["roots_at_least"] is True
    assert reading["checkout_truncated"] is True
    assert "checkout-truncated" in reading["sample"]


def test_ghost_site_homes_unknown_when_truncation_leaves_absence_unestablished(tmp_path, monkeypatch):
    """A truncated enumeration that examined no ghost tree reads UNKNOWN.

    Reading a clean zero from a partially inspected checkout is exactly the
    false-negative class this detector exists to make visible, so absence is
    claimed only from an enumeration that finished within its budget.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_SCAN_LIMIT", 8)
    for index in range(20):
        (tmp_path / f"ordinary{index}").write_text("x\n", encoding="utf-8")
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "unknown"
    assert "truncated" in reading["sample"]
    assert "ghost absence not established" in reading["sample"]
    assert "count" not in reading


def test_ghost_site_homes_stops_the_checkout_scan_at_the_budget_before_any_reserved_root(
        tmp_path, monkeypatch):
    """The budget bounds inspected names, not reserved roots the scan hopes to find.

    Charging only reserved roots makes the bound depend on where a ghost
    name happens to sit: an ordinary prefix longer than the budget exhausts
    the scan before any reserved entry is reached, so the claimed bound holds
    only for checkouts whose ghost roots come first. The enumeration itself
    has to stop at the budget and leave absence unestablished.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_SCAN_LIMIT", 8)
    ghost = tmp_path / ".mishe-tauftauft"
    ghost.mkdir(parents=True)
    # The ghost tree sits behind every ordinary name, so a budget charged per
    # reserved root would walk the whole prefix and still claim its bound.
    ordered = [SimpleNamespace(name=f"ordinary{index:03d}",
                               path=str(tmp_path / f"ordinary{index:03d}"))
               for index in range(600)]
    ordered.append(SimpleNamespace(name=".mishe-tauftauft", path=str(ghost)))
    ordered_scandir, seen = _ordered_checkout_scan(tmp_path, ordered)
    monkeypatch.setattr(discovery.os, "scandir", ordered_scandir)
    reading = discovery._ghost_site_homes(home)
    # The inspection stopped one name past the budget: the reserved root
    # behind the prefix was never inspected, so no ghost is reported.
    assert len(seen) == discovery.GHOST_SCAN_LIMIT + 1
    assert all(name.startswith("ordinary") for name in seen)
    assert reading["state"] == "unknown"
    assert "checkout enumeration truncated" in reading["sample"]
    assert "ghost absence not established" in reading["sample"]
    assert "count" not in reading


def test_ghost_site_homes_reaches_a_reserved_root_behind_an_ordinary_prefix(
        tmp_path, monkeypatch):
    """A bounded scan that does reach a ghost reads drift, not a clean count.

    The same budget, the same stop point, a different order: with the reserved
    root inside the inspected window the scan walks it and reports the count
    as an explicit lower bound, so the reading neither hides the ghost nor
    claims a complete count it never made.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_SCAN_LIMIT", 8)
    ghost = tmp_path / ".mishe-tauftauft"
    _ghost_tree(tmp_path, ".mishe-tauftauft", {"walls/mind.md": "ghost wall\n"}, 1_000.0)
    ordered = [SimpleNamespace(name=f"ordinary{index}",
                               path=str(tmp_path / f"ordinary{index}"))
               for index in range(4)]
    ordered.append(SimpleNamespace(name=".mishe-tauftauft", path=str(ghost)))
    ordered.extend(SimpleNamespace(name=f"later{index}",
                                   path=str(tmp_path / f"later{index}"))
                   for index in range(600))
    ordered_scandir, seen = _ordered_checkout_scan(tmp_path, ordered)
    monkeypatch.setattr(discovery.os, "scandir", ordered_scandir)
    reading = discovery._ghost_site_homes(home, now=1_000.0 + 60)
    # Four ordinary names, the ghost root and four more ordinary names: the
    # ninth inspected name is where the scan stops, past the ghost.
    assert len(seen) == discovery.GHOST_SCAN_LIMIT + 1
    assert seen[-1] == "later3"
    assert reading["state"] == "drift"
    assert reading["ghosts"] == [".mishe-tauftauft"]
    assert reading["files"] == {".mishe-tauftauft": 1}
    assert reading["roots_at_least"] is True
    assert reading["checkout_truncated"] is True
    assert "ghost-homes=1+" in reading["sample"]
    assert "checkout-truncated" in reading["sample"]
    assert "newest=.mishe-tauftauft age=1m0s" in reading["sample"]


def test_ghost_site_homes_charges_the_work_budget_per_yielded_entry(tmp_path, monkeypatch):
    """The tree budget is charged per yielded entry, not per materialized list.

    A walk that builds a directory's full name list before charging the budget
    lets one high-fanout directory exceed the advertised work bound during
    materialization; the scan must stop requesting entries once the shared
    name budget runs out, so total entries inspected stays within it.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    monkeypatch.setattr(discovery, "GHOST_WORK_LIMIT", 10)
    ghost = tmp_path / ".mishe-ghost"
    (ghost / "many").mkdir(parents=True)
    for index in range(600):
        (ghost / "many" / f"entry{index:04d}").mkdir()
    seen: list[str] = []
    real_scandir = os.scandir

    class CountingScan:
        def __init__(self, entries):
            self._entries = iter(entries)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return self

        def __next__(self):
            item = next(self._entries)
            seen.append(item.name)
            return item

    def counting_scandir(path):
        return CountingScan(real_scandir(path))

    monkeypatch.setattr(discovery.os, "scandir", counting_scandir)
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "drift"
    assert reading["work_truncated"] is True
    assert reading["files_at_least"] is True
    assert "names-truncated" in reading["sample"]
    # Every entry inspected anywhere in the scan charged the shared budget, so
    # the enumeration itself — not a later truncation of a materialized list —
    # is what stopped it: of the 600 names in the high-fanout directory, only
    # the budget plus the entry that revealed the truncation were yielded.
    assert sum(1 for name in seen if name.startswith("entry")) <= discovery.GHOST_WORK_LIMIT + 1


def test_ghost_site_homes_ignores_non_reserved_entries(tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / ".gitignore").write_text(".mishe-*\n", encoding="utf-8")
    (tmp_path / ".mesh").mkdir()
    (tmp_path / "loose.md").write_text("note\n", encoding="utf-8")
    reading = discovery._ghost_site_homes(home)
    assert reading["state"] == "verified"
    assert reading["ghosts"] == []


def test_top_pain_roots_marks_a_conditional_export_unresolved() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              'if [ -z "$PYTHONPATH" ]; then export PYTHONPATH=$home/snapshot/src; fi\n'
              "exec python -m mishe_tauftauf.wall_view\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert uncovered == []
    assert roots == [("", "wall_view", "conditional", "senses")]


def test_top_pain_roots_marks_a_guarded_export_block_unresolved() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              'if [ -z "$PYTHONPATH" ]; then\n'
              "  export PYTHONPATH=/srv/snapshot/src\n"
              "fi\n"
              "exec python -m mishe_tauftauf.wall_view\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert roots == [("", "wall_view", "conditional", "senses")]


def test_top_pain_roots_marks_a_self_referential_export_unresolved() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              "export PYTHONPATH=/srv/pin/src:$PYTHONPATH\n"
              "exec python -m mishe_tauftauf.wall_view\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert roots == [("", "wall_view", "conditional", "senses")]


def test_top_pain_roots_names_a_renderer_with_no_package_entry() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "observability", "printf '%s\\n' 'pane liveness'\n")
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert roots == []
    assert uncovered == ["observability"]


def test_top_pain_roots_marks_an_export_naming_no_root_unresolved() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              'export PYTHONPATH=""\nexec python -m mishe_tauftauf.wall_view\n')
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert uncovered == []
    assert roots == [("", "wall_view", "unresolvable", "senses")]


def test_top_pain_roots_marks_a_bare_separator_export_unresolved() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "senses",
              'export PYTHONPATH=":"\nexec python -m mishe_tauftauf.wall_view\n')
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert uncovered == []
    assert roots == [("", "wall_view", "unresolvable", "senses")]


def test_top_pain_roots_ignores_a_file_that_cannot_render() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    _top_pain(home, "observability", "printf '%s\\n' 'pane liveness'\n")
    (home / "top-pains" / "observability").chmod(0o644)
    roots, uncovered, failure = discovery._top_pain_roots(home)
    assert failure is None
    assert roots == []
    assert uncovered == []










def test_service_import_roots_parses_and_deduplicates_pythonpath() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    stdout = (
        _unit_block("a.service", "/srv/releases/x/src:/srv/releases/x")
        + "\n" + _unit_block("b.service", "/srv/checkout/src")
        + "\n" + _unit_block("c.service", "/srv/releases/x/src"))
    completed = subprocess.CompletedProcess(["systemctl"], 0, stdout, "")
    with patch("mishe_tauftauf.discovery.subprocess.run", return_value=completed):
        roots, failure = discovery._service_import_roots(home)
    assert failure is None
    assert roots == ["/srv/releases/x", "/srv/checkout"]


def test_service_import_roots_reports_an_unreadable_manifest() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    (home / "health" / "services.json").write_text("{not json", encoding="utf-8")
    roots, failure = discovery._service_import_roots(home)
    assert roots == []
    assert failure == "service manifest unreadable"


def test_service_import_roots_reports_a_failed_systemctl() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    completed = subprocess.CompletedProcess(["systemctl"], 1, "", "unit not found")
    with patch("mishe_tauftauf.discovery.subprocess.run", return_value=completed):
        roots, failure = discovery._service_import_roots(home)
    assert roots == []
    assert failure == "systemctl failed"


def test_service_import_roots_reports_an_empty_manifest() -> None:
    from mishe_tauftauf import discovery

    home = tmp_site_with_services()
    (home / "health" / "services.json").write_text("[]", encoding="utf-8")
    roots, failure = discovery._service_import_roots(home)
    assert roots == []
    assert failure == "service manifest empty"



def _release_tree(root: Path, sha_out: list[str]) -> None:
    """A clean git release worktree, reporting its real HEAD.

    The runtime pin agrees only with a clean tree whose HEAD equals its ``sha``,
    so a release the sensor compares is a real repository and the pin is written
    from the HEAD it actually has rather than a sha invented for the test.
    """
    (root / "src" / "mishe_tauftauf").mkdir(parents=True)
    (root / "src" / "mishe_tauftauf" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "mishe_tauftauf" / "discovery.py").write_text(
        "SENSOR_ID = 'sense.stand-in'\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "senses", "GIT_AUTHOR_EMAIL": "senses@plant",
           "GIT_COMMITTER_NAME": "senses", "GIT_COMMITTER_EMAIL": "senses@plant",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    subprocess.run(["git", "-C", str(root), "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "release"],
                   check=True, env=env)
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                          check=True, env=env, capture_output=True,
                          text=True).stdout.strip()
    sha_out.append(head)


def _pin(home: Path, root: Path, sha: str, session: str) -> Path:
    """A site home whose runtime-release pin names ``root`` at exactly ``sha``."""
    (home / "health").mkdir(parents=True, exist_ok=True)
    (home / "health" / "runtime-release.json").write_text(
        json.dumps({"version": 1, "source": str(root),
                    "sha": sha, "session": session}), encoding="utf-8")
    return home


def _linked_registry(home: Path, sites: list[dict[str, str]]) -> None:
    (home / "health").mkdir(parents=True, exist_ok=True)
    (home / "health" / "linked-sites.json").write_text(
        json.dumps({"sites": sites, "version": 1}), encoding="utf-8")






















def test_foreign_checkout_consumers_skips_unit_with_description_naming_root(
        tmp_path: Path) -> None:
    # A plant-level service whose description names the checkout root is local,
    # not foreign, even when its script text references the checkout.
    checkout = tmp_path.resolve()
    local_unit = "mishe-cleaner-recovered.service"
    foreign_unit = "mishe-unlisted.service"
    with patch.object(discovery, "_unit_description",
                      side_effect=lambda u: f"{checkout.name} report-only cleaner coordinator"
                      if u == local_unit else ""), \
            patch.object(discovery, "_unit_names_checkout", return_value=True), \
            patch.object(discovery, "_script_spawns_site_package", return_value=False):
        consumers = discovery._foreign_checkout_consumers(
            [local_unit, foreign_unit], checkout)
    assert local_unit not in consumers
    assert consumers[foreign_unit] == str(checkout)

def test_foreign_checkout_consumers_reports_a_wrapper_that_spawns_the_package(
        tmp_path: Path) -> None:
    # A wrapper that spawns `-m <package>` carries the coupling itself, so the
    # unit is a foreign consumer even when systemd's description names the
    # checkout root: observed live 2026-10-16T20:5xZ on mesh-host, where the
    # cleaner unit's description names the checkout and its wrapper spawns
    # `python3 -m mishe_tauftauf` children every 15 s, so the reading no
    # longer flaps between foreign and a false host-scope/verified.
    checkout = tmp_path.resolve()
    unit = "mishe-cleaner-recovered.service"
    with patch.object(discovery, "_unit_description",
                      return_value=f"{checkout.name} report-only cleaner coordinator"), \
            patch.object(discovery, "_unit_names_checkout", return_value=False), \
            patch.object(discovery, "_script_spawns_site_package", return_value=True):
        consumers = discovery._foreign_checkout_consumers([unit], checkout)
    assert consumers == {unit: str(checkout)}


def test_script_spawns_site_package_reads_a_wrapper_argv_list(tmp_path: Path) -> None:
    # The wrapper's own form: subprocess.run([sys.executable, "-m",
    # "mishe_tauftauf", ...]) declares the spawn in an argv list.
    script = tmp_path / "wrapper.py"
    script.write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, '-m', 'mishe_tauftauf', '--home', 'x'], env={})\n",
        encoding="utf-8")
    unit = "mishe-wrapper.service"
    execstart = f"{{ path={script} ; argv[]={script} follow }}\n"
    completed = subprocess.CompletedProcess(["systemctl"], 0, execstart, "")
    with patch.object(discovery.subprocess, "run", return_value=completed):
        assert discovery._script_spawns_site_package(unit, "mishe_tauftauf") is True


def test_script_spawns_site_package_reads_a_shell_wrapper_command(tmp_path: Path) -> None:
    # A non-Python wrapper declares the same spawn as command text.
    script = tmp_path / "wrapper.sh"
    script.write_text("#!/bin/sh\nexec python3 -m mishe_tauftauf --home /x\n",
                      encoding="utf-8")
    unit = "mishe-wrapper.service"
    execstart = f"{{ path={script} ; argv[]={script} follow }}\n"
    completed = subprocess.CompletedProcess(["systemctl"], 0, execstart, "")
    with patch.object(discovery.subprocess, "run", return_value=completed):
        assert discovery._script_spawns_site_package(unit, "mishe_tauftauf") is True


def test_script_spawns_site_package_false_for_a_stdlib_only_script(
        tmp_path: Path) -> None:
    script = tmp_path / "standalone.py"
    script.write_text("import json\nprint(json.dumps({}))\n", encoding="utf-8")
    unit = "mishe-wrapper.service"
    execstart = f"{{ path={script} ; argv[]={script} follow }}\n"
    completed = subprocess.CompletedProcess(["systemctl"], 0, execstart, "")
    with patch.object(discovery.subprocess, "run", return_value=completed):
        assert discovery._script_spawns_site_package(unit, "mishe_tauftauf") is False


def test_script_spawns_site_package_none_when_no_script_is_readable(
        tmp_path: Path) -> None:
    unit = "mishe-missing.service"
    execstart = "{ path=/nonexistent/wrapper.py ; argv[]=/nonexistent/wrapper.py }\n"
    completed = subprocess.CompletedProcess(["systemctl"], 0, execstart, "")
    with patch.object(discovery.subprocess, "run", return_value=completed):
        assert discovery._script_spawns_site_package(unit, "mishe_tauftauf") is None

















def test_unit_declared_paths_reads_the_effective_unit_text() -> None:
    # systemd renders ExecStart, WorkingDirectory and Environment in one show;
    # every absolute path is collected, including the colon-separated entries
    # an Environment value names.
    text = ("ExecStart={ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 "
            "/home/host/scripts/tool follow ; ignore_errors=no }\n"
            "WorkingDirectory=/home/host/work\n"
            "Environment=PATH=/usr/bin:/bin MESH_HOME=/home/host/state\n")
    with patch.object(discovery.subprocess, "run",
                      return_value=SimpleNamespace(returncode=0, stdout=text)):
        paths = discovery._unit_declared_paths("mishe-cleaner-recovered.service")
    assert paths == ["/usr/bin/python3", "/home/host/scripts/tool",
                     "/home/host/work", "/usr/bin", "/bin",
                     "/home/host/state"]


def test_unit_declared_paths_is_none_when_the_unit_cannot_be_read() -> None:
    with patch.object(discovery.subprocess, "run",
                      return_value=SimpleNamespace(returncode=1, stdout="")):
        assert discovery._unit_declared_paths("mishe-unlisted.service") is None
    with patch.object(discovery.subprocess, "run", side_effect=OSError()):
        assert discovery._unit_declared_paths("mishe-unlisted.service") is None




def test_names_checkout_matches_path_and_home_relative_forms() -> None:
    root = Path("/home/someone/mishe-tauftauf")
    assert discovery._names_checkout('CORE = Path.home() / "mishe-tauftauf"', root)
    assert discovery._names_checkout("PYTHONPATH=/home/someone/mishe-tauftauf/src", root)
    assert discovery._names_checkout("cd ~/mishe-tauftauf && exec", root)
    assert discovery._names_checkout("HOME=${HOME}/mishe-tauftauf", root)
    assert not discovery._names_checkout("a launcher for an unrelated service", root)
    assert not discovery._names_checkout("/home/someone/mishe-tauftauf-extra", root)


def test_imports_checkout_covers_the_root_and_its_subpaths(tmp_path: Path) -> None:
    checkout = tmp_path.resolve()
    assert discovery._imports_checkout(str(checkout), checkout)
    assert discovery._imports_checkout(str(checkout / "src"), checkout)
    assert not discovery._imports_checkout(str(tmp_path.parent / "elsewhere"), checkout)


def test_exec_start_files_reads_the_wrapper_argument(tmp_path: Path) -> None:
    script = tmp_path / "run-cleaner"
    script.write_text("#!/bin/sh\nexec true\n", encoding="utf-8")
    value = ("{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 "
             f"{script} follow ; ignore_errors=no ; start_time=[n/a] ; "
             "stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }")
    files = discovery._exec_start_files(value)
    assert script in files
    assert tmp_path / "absent" not in files










def test_active_site_units_reads_the_list_units_table_not_show_properties(
        tmp_path: Path) -> None:
    # ``list-units`` ignores ``-p`` and prints an indented column table, so the
    # state is positional: a mishe service is active only when both columns say so.
    table = "\n".join([
        "  mishe-a-senses.service    loaded    active   running Mishe senses",
        "  mishe-b-stopped.service   loaded    inactive dead    Mishe stopped",
        "  mische-c-degraded.service loaded    active   failed  Mishe degraded",
        "  other.service             loaded    active   running Not a site unit",
    ])
    completed = subprocess.CompletedProcess(["systemctl"], 0, table, "")
    with patch.object(discovery.subprocess, "run", return_value=completed):
        units, failure = discovery._active_site_units()
    assert failure is None
    assert units == ["mishe-a-senses.service"]


def test_active_site_units_reports_a_failed_systemctl() -> None:
    completed = subprocess.CompletedProcess(["systemctl"], 1, "", "unit not found")
    with patch.object(discovery.subprocess, "run", return_value=completed):
        units, failure = discovery._active_site_units()
    assert units == []
    assert failure == "systemctl failed"


def test_unit_import_roots_deduplicates_a_shared_path_component() -> None:
    # ``show`` prints one block per unit; a unit with several PYTHONPATH entries
    # keeps only the first that names a source root, and one with none is absent.
    stdout = "\n".join([
        "Id=mishe-a-senses.service",
        "Environment=PYTHONPATH=/releases/aaa/src PATH=/usr/bin",
        "",
        "Id=mishe-a-witness.service",
        "Environment=PATH=/usr/bin",
    ])
    completed = subprocess.CompletedProcess(["systemctl"], 0, stdout, "")
    with patch.object(discovery.subprocess, "run", return_value=completed):
        roots = discovery._unit_import_roots(["mishe-a-senses.service",
                                              "mishe-a-witness.service"])
    assert roots == {"mishe-a-senses.service": "/releases/aaa"}


def test_unit_import_roots_retries_an_expired_batch_as_halves() -> None:
    """One expired 214-unit batch lost every root; the halves keep the readable ones."""
    units = [f"mishe-a-{name}.service" for name in ("senses", "witness")]

    def blocks(names):
        return "\n\n".join(f"Id={name}\nEnvironment=PYTHONPATH=/releases/{name[8:-8]}/src"
                           for name in names)

    def fake_run(command, **_kwargs):
        listed = [part for part in command if part.endswith(".service")]
        if len(listed) > 1:
            raise subprocess.TimeoutExpired(command, 5)
        return subprocess.CompletedProcess(command, 0, blocks(listed), "")

    with patch.object(discovery.subprocess, "run", side_effect=fake_run):
        roots = discovery._unit_import_roots(units)
    assert roots == {"mishe-a-senses.service": "/releases/senses",
                     "mishe-a-witness.service": "/releases/witness"}


def test_unit_show_gives_up_when_the_retry_budget_is_spent() -> None:
    """An expired batch with no budget left reads None, not an endless split."""
    with patch.object(discovery.time, "monotonic", return_value=1000.0):
        assert discovery._unit_show(["mishe-a.service", "mishe-b.service"], "Id",
                                    {}, deadline=999.0) is None


def test_unit_import_roots_reads_wrapper_pythonpath_from_live_process() -> None:
    stdout = "\n".join([
        "Id=mishe-a-senses.service",
        "Environment=PATH=/usr/bin",
        "MainPID=1234",
    ])
    initial = subprocess.CompletedProcess(["systemctl"], 0, stdout, "")
    recheck = subprocess.CompletedProcess(
        ["systemctl"], 0, "Id=mishe-a-senses.service\nMainPID=1234", "")
    with patch.object(discovery.subprocess, "run",
                      side_effect=[initial, recheck]), \
            patch.object(Path, "read_bytes",
                         return_value=b"PATH=/usr/bin\0PYTHONPATH=/releases/wrapper/src\0"):
        roots = discovery._unit_import_roots(["mishe-a-senses.service"])
    assert roots == {"mishe-a-senses.service": "/releases/wrapper"}

def test_unit_import_roots_reads_wrapper_pythonpath_from_child_process() -> None:
    stdout = "\n".join([
        "Id=mishe-a-senses.service",
        "Environment=PATH=/usr/bin",
        "MainPID=1234",
        ])
    initial = subprocess.CompletedProcess(["systemctl"], 0, stdout, "")
    recheck = subprocess.CompletedProcess(
        ["systemctl"], 0, "Id=mishe-a-senses.service\nMainPID=1234", "")
    ps_result = subprocess.CompletedProcess(["ps"], 0, "5678", "")

    def mock_read_bytes(self):
        if "1234" in str(self):
            return b"PATH=/usr/bin\0"
        if "5678" in str(self):
            return b"PATH=/usr/bin\0PYTHONPATH=/releases/wrapper/src\0"
        return b""

    with patch.object(discovery.subprocess, "run",
                      side_effect=[initial, ps_result, recheck]), \
            patch.object(Path, "read_bytes", mock_read_bytes):
        roots = discovery._unit_import_roots(["mishe-a-senses.service"])
    assert roots == {"mishe-a-senses.service": "/releases/wrapper"}


def test_unit_import_roots_child_without_pythonpath_remains_uninspectable() -> None:
    stdout = "\n".join([
        "Id=mishe-a-senses.service",
        "Environment=PATH=/usr/bin",
        "MainPID=1234",
        ])
    initial = subprocess.CompletedProcess(["systemctl"], 0, stdout, "")
    recheck = subprocess.CompletedProcess(
        ["systemctl"], 0, "Id=mishe-a-senses.service\nMainPID=1234", "")
    ps_result = subprocess.CompletedProcess(["ps"], 0, "5678", "")

    with patch.object(discovery.subprocess, "run",
                      side_effect=[initial, ps_result, recheck]), \
            patch.object(Path, "read_bytes", return_value=b"PATH=/usr/bin\0"):
        roots = discovery._unit_import_roots(["mishe-a-senses.service"])
    assert roots == {}


def test_unit_import_roots_skips_children_when_main_has_pythonpath() -> None:
    stdout = "\n".join([
        "Id=mishe-a-senses.service",
        "Environment=PATH=/usr/bin",
        "MainPID=1234",
        ])
    initial = subprocess.CompletedProcess(["systemctl"], 0, stdout, "")
    recheck = subprocess.CompletedProcess(
        ["systemctl"], 0, "Id=mishe-a-senses.service\nMainPID=1234", "")

    def mock_run(cmd, **kwargs):
        if cmd[0] == "ps":
            raise AssertionError("ps should not be called when main has PYTHONPATH")
        if "Id,Environment,MainPID" in cmd:
            return initial
        return recheck

    with patch.object(discovery.subprocess, "run", side_effect=mock_run), \
            patch.object(Path, "read_bytes",
                         return_value=b"PATH=/usr/bin\0PYTHONPATH=/releases/main/src\0"):
        roots = discovery._unit_import_roots(["mishe-a-senses.service"])
    assert roots == {"mishe-a-senses.service": "/releases/main"}


def test_unit_import_roots_checks_multiple_children() -> None:
    stdout = "\n".join([
        "Id=mishe-a-senses.service",
        "Environment=PATH=/usr/bin",
        "MainPID=1234",
        ])
    initial = subprocess.CompletedProcess(["systemctl"], 0, stdout, "")
    recheck = subprocess.CompletedProcess(
        ["systemctl"], 0, "Id=mishe-a-senses.service\nMainPID=1234", "")
    ps_result = subprocess.CompletedProcess(["ps"], 0, "5678\n9012", "")

    def mock_read_bytes(self):
        if "1234" in str(self):
            return b"PATH=/usr/bin\0"
        if "5678" in str(self):
            return b"PATH=/usr/bin\0"
        if "9012" in str(self):
            return b"PATH=/usr/bin\0PYTHONPATH=/releases/wrapper/src\0"
        return b""

    with patch.object(discovery.subprocess, "run",
                      side_effect=[initial, ps_result, recheck]), \
            patch.object(Path, "read_bytes", mock_read_bytes):
        roots = discovery._unit_import_roots(["mishe-a-senses.service"])
    assert roots == {"mishe-a-senses.service": "/releases/wrapper"}




def tmp_site_with_services() -> Path:
    import tempfile
    import os as _os

    home = Path(tempfile.mkdtemp(prefix="senses-runtime-"))
    (home / "health").mkdir()
    (home / "health" / "services.json").write_text(
        json.dumps(["a.service", "b.service"]), encoding="utf-8")
    # A site home sits beside its checkout, and the pin names the checkout root.
    (home / "checkout").mkdir()
    atexit_register(home)
    return home


def atexit_register(home: Path) -> None:
    import atexit
    import shutil

    def remove(path: Path) -> None:
        shutil.rmtree(path, ignore_errors=True)

    atexit.register(remove, home)


def _record_commit(subject="inference-research wake 20213: record c9575b6 CI success"):
    return {"subject": subject,
            "files": ["research/inference-continuity/progress.md"]}


def _impl_commit():
    return {"subject": "body-research wake 20016: cover receiver framing "
                       "with behavioral self-tests",
            "files": ["research/portable-body/conformance-check-20261010.py"]}


def test_treadmill_positive_control_is_record_only_chain():
    commits = [_record_commit() for _ in range(7)]
    fold = discovery._treadmill_fold(commits)
    assert fold == {"stagnation": 7, "change": 0}


def test_treadmill_negative_control_impl_breaks_stagnation():
    commits = [_impl_commit()] + [_record_commit() for _ in range(4)]
    fold = discovery._treadmill_fold(commits)
    assert fold == {"stagnation": 0, "change": 1}


def test_treadmill_short_run_below_threshold():
    fold = discovery._treadmill_fold([_record_commit() for _ in range(3)])
    assert fold == {"stagnation": 3, "change": 0}


def test_treadmill_impl_inside_window_counts_change():
    commits = [_record_commit() for _ in range(4)] + [_impl_commit()]
    fold = discovery._treadmill_fold(commits)
    assert fold == {"stagnation": 4, "change": 1}


def test_treadmill_source_change_class():
    assert discovery._treadmill_class(
        ["src/mishe_tauftauf/discovery.py"], "senses wake: add sense") == "source-change"


def test_treadmill_other_change_class():
    assert discovery._treadmill_class(
        ["research/notes.md"], "some notes") == "other-change"


def test_treadmill_non_record_single_record_file_is_other_change():
    assert discovery._treadmill_class(
        ["research/inference-continuity/progress.md"],
        "inference-research wake 1: notes") == "other-change"


def test_treadmill_ci_concluded_single_record_file_is_record_only():
    assert discovery._treadmill_class(
        ["research/inference-continuity/progress.md"],
        "inference-research wake 33421: CI 38375665350 concluded success") == "record-only"


def test_treadmill_ci_concluded_failure_single_record_file_is_record_only():
    assert discovery._treadmill_class(
        ["research/inference-continuity/progress.md"],
        "inference-research wake 23088: CI afdcce8 concluded failure (operator-window class)") == "record-only"


def test_treadmill_ci_without_concluded_is_other_change():
    assert discovery._treadmill_class(
        ["research/inference-continuity/progress.md"],
        "inference-research wake 1: CI watch pending") == "other-change"


def _docs_refresh_commit(subject="docs wake 46638: refresh Redmi consumer status"):
    return {"subject": subject,
            "files": ["docs/mesh.md"]}


def test_docs_treadmill_positive_control_is_docs_only_chain():
    commits = [_docs_refresh_commit() for _ in range(7)]
    fold = discovery._docs_treadmill_fold(commits)
    assert fold == {"stagnation": 7, "change": 0}


def test_docs_treadmill_negative_control_impl_breaks_stagnation():
    commits = [_docs_refresh_commit() for _ in range(4)] + [_impl_commit()]
    fold = discovery._docs_treadmill_fold(commits)
    assert fold == {"stagnation": 4, "change": 1}


def test_docs_treadmill_short_run_below_threshold():
    fold = discovery._docs_treadmill_fold([_docs_refresh_commit() for _ in range(3)])
    assert fold == {"stagnation": 3, "change": 0}


def test_docs_treadmill_mixed_docs_src_commit_is_implementation():
    assert discovery._docs_treadmill_class(
        ["docs/mesh.md", "src/mishe_tauftauf/seed.py"]) == "implementation"


def test_docs_treadmill_research_only_commit_is_other():
    assert discovery._docs_treadmill_class(
        ["research/notes.md"]) == "other"


def test_docs_treadmill_empty_file_list_is_other():
    assert discovery._docs_treadmill_class([]) == "other"


def test_docs_treadmill_rollup_unknown_when_not_a_checkout(tmp_path):
    home = tmp_path / "site"
    (home / "handoffs").mkdir(parents=True)
    reading = discovery._mind_docs_treadmill(home)
    assert reading["id"] == "sense.mind.docs-treadmill"
    assert reading["state"] == "unknown"


def test_docs_treadmill_rollup_positive_and_clean(monkeypatch, tmp_path):
    """The docs lane's rollup wiring names a firing role and a clean one.

    The pure fold is covered above; this covers the part it cannot: the
    rollup must turn a >=5 docs-only leading run with zero change into
    ``watch-docs-treadmill`` for a non-docs role, leave a role with an
    implementation commit in the run ``clean``, and leave the chartered
    ``docs`` role ``clean`` despite its own docs-only run (its correct
    shape), while its stagnation count stays visible. Without it, a
    wiring defect could emit a ``verified`` rollup that routes nothing
    while the fold tests still pass.
    """
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    commits = {"senses": [_docs_refresh_commit() for _ in range(6)],
               "docs": [_docs_refresh_commit() for _ in range(6)],
               "health": [_impl_commit()]}

    class Head:
        returncode = 0
        stdout = "c3c6194\n"

    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Head())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60: list(commits.get(role, [])))
    result = discovery._mind_docs_treadmill(tmp_path)
    assert result["id"] == "sense.mind.docs-treadmill"
    assert result["state"] == "verified"
    assert result["verdict"] == "watch-docs-treadmill"
    assert result["roles"]["senses"]["verdict"] == "watch-docs-treadmill"
    assert result["roles"]["senses"]["stagnation"] == 6
    assert result["roles"]["docs"]["verdict"] == "clean"
    assert result["roles"]["docs"]["stagnation"] == 6
    assert "docs(stag=6,change=0)" in result["sample"]
    assert result["roles"]["health"]["verdict"] == "clean"
    assert result["validity"]["min_wakes"] == 5

def _wake_entry(sequence, role, observation):
    from mishe_tauftauf.feed import FeedEntry
    return FeedEntry(
        sequence=sequence,
        timestamp=f"2026-10-15T13:{sequence:02d}:00Z",
        source="seed",
        body=f"seed wake {role} observation={observation} event={sequence}")


class _MockFeed:
    def __init__(self, entries):
        self._entries = entries
    def entries(self):
        return self._entries


def test_artifact_recurrence_positive_same_observation_no_commits(monkeypatch, tmp_path):
    """Three wakes sharing one observation with no new commits fires."""
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = [_wake_entry(i, "docs", 43288) for i in range(1, 6)]
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60, since=None: [])
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert result["id"] == "sense.mind.artifact-recurrence"
    assert result["state"] == "verified"
    assert result["verdict"] == "watch-artifact-recurrence"
    assert result["roles"]["docs"]["verdict"] == "watch-artifact-recurrence"
    assert result["roles"]["docs"]["resolver"] == "docs"
    assert result["resolver"] == "docs"
    assert result["roles"]["docs"]["detail"] == (
        "last 3 wakes share observation 43288 with no new commits since their interval")


def test_artifact_recurrence_negative_control_new_commits(monkeypatch, tmp_path):
    """Same observation but new commits means legitimate progress — clean."""
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = [_wake_entry(i, "docs", 43288) for i in range(1, 6)]
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60, since=None: [{"subject": "docs wake 1", "files": ["docs/mesh.md"]}])
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert result["verdict"] == "clean"
    assert result["roles"]["docs"]["verdict"] == "clean"
    assert result["roles"]["docs"]["resolver"] is None
    assert result["resolver"] is None


def test_artifact_recurrence_negative_control_different_observations(monkeypatch, tmp_path):
    """Different observations mean the frontier moved — clean."""
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = [_wake_entry(i, "docs", 43288 + i) for i in range(1, 6)]
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60, since=None: [])
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert result["verdict"] == "clean"
    assert result["roles"]["docs"]["verdict"] == "clean"


def test_artifact_recurrence_short_run_below_threshold(monkeypatch, tmp_path):
    """Fewer than 3 wakes is not enough evidence — clean."""
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = [_wake_entry(i, "docs", 43288) for i in range(1, 3)]
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60, since=None: [])
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert result["verdict"] == "clean"
    assert result["roles"]["docs"]["verdict"] == "clean"


def test_artifact_recurrence_unknown_when_not_a_checkout(tmp_path):
    """Not a git checkout stays UNKNOWN."""
    home = tmp_path / "site"
    (home / "handoffs").mkdir(parents=True)
    result = discovery._mind_artifact_recurrence(home)
    assert result["id"] == "sense.mind.artifact-recurrence"
    assert result["state"] == "unknown"
    assert result["sample"] == "not a git checkout"


def test_artifact_recurrence_unknown_when_feed_unreadable(monkeypatch, tmp_path):
    """Unreadable feed stays UNKNOWN."""
    class BadFeed:
        def entries(self):
            raise OSError("no feed")
    monkeypatch.setattr(discovery, "Feed", lambda home: BadFeed())
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert result["state"] == "unknown"
    assert result["sample"] == "feed unreadable"


def test_artifact_recurrence_rollup_wiring(monkeypatch, tmp_path):
    """The rollup names a firing role and leaves a progressing role clean."""
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = ([_wake_entry(i, "docs", 43288) for i in range(1, 6)]
               + [_wake_entry(i, "health", 100 + i) for i in range(10, 15)])
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60, since=None: [])
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert result["state"] == "verified"
    assert result["verdict"] == "watch-artifact-recurrence"
    assert result["roles"]["docs"]["verdict"] == "watch-artifact-recurrence"
    assert result["roles"]["health"]["verdict"] == "clean"
    assert result["validity"]["min_wakes"] == 3

def test_artifact_recurrence_tail_slice_mixed_history(monkeypatch, tmp_path):
    """A head-distinct/tail-same history fires; head-only slicing misses it.

    The three oldest wakes carry distinct observations and the three newest
    share one. Slicing the tape's head reads "observations vary" and misses
    the recurrence; slicing its tail reads the run. The unique count and
    the detail are tail-based for the same reason.
    """
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = ([_wake_entry(i, "docs", 1000 + i) for i in range(1, 4)]
               + [_wake_entry(i, "docs", 43288) for i in range(4, 7)])
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60, since=None: [])
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert result["verdict"] == "watch-artifact-recurrence"
    assert result["roles"]["docs"]["verdict"] == "watch-artifact-recurrence"
    assert result["roles"]["docs"]["detail"] == (
        "last 3 wakes share observation 43288 with no new commits since their interval")
    # The last five wakes are 1002,1003,43288,43288,43288 -> three unique; a
    # head-based count over 1001,1002,1003,43288,43288 would read four.
    assert result["roles"]["docs"]["unique_observations"] == 3
    assert result["resolver"] == "docs"
    assert result["roles"]["docs"]["resolver"] == "docs"


def test_artifact_recurrence_commit_inside_interval_clears(monkeypatch, tmp_path):
    """A commit inside the recent wakes' interval is progress — clean."""
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = [_wake_entry(i, "docs", 43288) for i in range(1, 6)]
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    seen = {}

    def fake_commits(checkout, role, limit=60, since=None):
        seen["since"] = since
        return ([{"subject": "docs wake 1", "files": ["docs/mesh.md"]}]
                if since is not None else [])

    monkeypatch.setattr(discovery, "_treadmill_commits", fake_commits)
    result = discovery._mind_artifact_recurrence(tmp_path)
    # The interval starts at the oldest of the last three wakes (13:03Z).
    assert seen["since"] == datetime(2026, 10, 15, 13, 3, tzinfo=timezone.utc)
    assert result["verdict"] == "clean"
    assert result["roles"]["docs"]["verdict"] == "clean"


def test_artifact_recurrence_commit_before_interval_still_fires(monkeypatch, tmp_path):
    """A commit older than the recent wakes' interval is stale, not progress.

    This is the failure the unbounded window hid: the whole 60-commit window
    held a commit, so a same-observation tail read clean even though the mind
    made no commit inside the interval it keeps re-waking in.
    """
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = [_wake_entry(i, "docs", 43288) for i in range(1, 6)]
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    seen = {}

    def fake_commits(checkout, role, limit=60, since=None):
        seen["since"] = since
        return ([] if since is not None
                else [{"subject": "docs wake 1", "files": ["docs/mesh.md"]}])

    monkeypatch.setattr(discovery, "_treadmill_commits", fake_commits)
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert seen["since"] is not None
    assert result["verdict"] == "watch-artifact-recurrence"
    assert result["resolver"] == "docs"


def _unstamped_wake_entry(sequence, role, observation):
    """A wake entry whose timestamp is absent — an unboundable interval."""
    from mishe_tauftauf.feed import FeedEntry
    return FeedEntry(
        sequence=sequence,
        timestamp="",
        source="seed",
        body=f"seed wake {role} observation={observation} event={sequence}")


def test_artifact_recurrence_unreadable_commits_is_unknown(monkeypatch, tmp_path):
    """A None commit read is inconclusive: the role stays with verdict unknown.

    Path A (research-methods DM 57036): dropping the role on a None read left
    the top-level verdict clean, so an unreadable git stream read as a clean
    bill for the role that was recurring.
    """
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = [_wake_entry(i, "docs", 43288) for i in range(1, 6)]
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60, since=None: None)
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert result["verdict"] == "unknown"
    assert result["resolver"] == "docs"
    assert result["roles"]["docs"]["verdict"] == "unknown"
    assert result["roles"]["docs"]["detail"] == "commit stream unreadable"
    assert result["roles"]["docs"]["resolver"] == "docs"
    assert "unreadable=1" in result["sample"]


def test_artifact_recurrence_unboundable_interval_is_unknown(monkeypatch, tmp_path):
    """All-None wake stamps cannot bound the interval: unknown, not clean.

    Path B (research-methods DM 57036): falling back to a since=None read made
    the whole window the interval, so a commit predating every wake cleared the
    role. The detector must not make that read at all.
    """
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    entries = [_unstamped_wake_entry(i, "docs", 43288) for i in range(1, 6)]
    monkeypatch.setattr(discovery, "Feed", lambda home: _MockFeed(entries))
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "abc123\n"})())
    calls = []

    def fake_commits(checkout, role, limit=60, since=None):
        calls.append(since)
        return [{"subject": "stale", "files": ["docs/mesh.md"]}]

    monkeypatch.setattr(discovery, "_treadmill_commits", fake_commits)
    result = discovery._mind_artifact_recurrence(tmp_path)
    assert calls == []
    assert result["verdict"] == "unknown"
    assert result["roles"]["docs"]["verdict"] == "unknown"
    assert result["roles"]["docs"]["detail"] == "wake interval unboundable: no wake stamp"
    assert result["roles"]["docs"]["resolver"] == "docs"
    assert result["resolver"] == "docs"
    assert "unboundable=1" in result["sample"]


def test_treadmill_unreadable_stream_keeps_role_in_the_rollup(monkeypatch, tmp_path):
    """The main treadmill lane keeps an unreadable role visible as unknown."""
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    class Head:
        returncode = 0
        stdout = "abc123\n"

    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Head())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60: (None if role == "docs" else []))
    result = discovery._mind_treadmill(tmp_path)
    assert result["roles"]["docs"]["verdict"] == "unknown"
    assert result["roles"]["docs"]["detail"] == "commit stream unreadable"
    assert result["verdict"] == "unknown"
    assert "unreadable=1" in result["sample"]


def test_docs_treadmill_unreadable_stream_keeps_role_in_the_rollup(monkeypatch, tmp_path):
    """The docs lane keeps an unreadable role visible as unknown."""
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    class Head:
        returncode = 0
        stdout = "abc123\n"

    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Head())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60: (None if role == "docs" else []))
    result = discovery._mind_docs_treadmill(tmp_path)
    assert result["roles"]["docs"]["verdict"] == "unknown"
    assert result["roles"]["docs"]["detail"] == "commit stream unreadable"
    assert result["verdict"] == "unknown"
    assert "unreadable=1" in result["sample"]


def _treadmill_home_with_handoff(tmp_path, text="wake 1 notes"):
    home = tmp_path / "site"
    (home / "handoffs").mkdir(parents=True, exist_ok=True)
    (home / "handoffs" / "senses.md").write_text(text, encoding="utf-8")
    return home


def test_treadmill_handoff_digest_is_stable_and_absent_is_none(tmp_path):
    home = _treadmill_home_with_handoff(tmp_path)
    assert discovery._treadmill_handoff_digest(home, "senses") == \
        discovery._treadmill_handoff_digest(home, "senses")
    assert discovery._treadmill_handoff_digest(home, "genome") is None


def test_treadmill_handoff_unchanged_when_bytes_identical(monkeypatch, tmp_path):
    _seat_roles(tmp_path / "site", *_TREADMILL_ROSTER)
    import json

    home = _treadmill_home_with_handoff(tmp_path, "same words")
    digest = discovery._treadmill_handoff_digest(home, "senses")
    (home / "discovery").mkdir(exist_ok=True)
    previous = {"observations": [{"id": "sense.mind.treadmill", "kind": "read",
                                  "state": "verified", "sample": "treadmill=clean",
                                  "roles": {"senses": {"handoff": digest}}}]}
    (home / "discovery" / "latest.json").write_text(json.dumps(previous), encoding="utf-8")

    class Head:
        returncode = 0
        stdout = "abc123\n"

    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Head())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60: [])
    result = discovery._mind_treadmill(home)
    assert result["roles"]["senses"]["handoff_moved"] == "unchanged"
    assert "handoff_unchanged=senses" in result["sample"]


def test_treadmill_handoff_changed_clears_nothing_but_names_movement(monkeypatch, tmp_path):
    _seat_roles(tmp_path / "site", *_TREADMILL_ROSTER)
    import json

    home = _treadmill_home_with_handoff(tmp_path, "new words this wake")
    (home / "discovery").mkdir(exist_ok=True)
    previous = {"observations": [{"id": "sense.mind.treadmill", "kind": "read",
                                  "state": "verified", "sample": "treadmill=clean",
                                  "roles": {"senses": {"handoff": "deadbeef0000"}}}]}
    (home / "discovery" / "latest.json").write_text(json.dumps(previous), encoding="utf-8")

    def record_commit():
        return {"subject": "inference-research wake 1: CI 1 concluded success",
                "files": ["research/inference-continuity/progress.md"]}

    class Head:
        returncode = 0
        stdout = "abc123\n"

    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Head())
    monkeypatch.setattr(
        discovery, "_treadmill_commits",
        lambda checkout, role, limit=60:
        ([record_commit() for _ in range(6)] if role == "inference-research" else []))
    result = discovery._mind_treadmill(home)
    assert result["roles"]["inference-research"]["verdict"] == "watch-treadmill"
    assert result["roles"]["senses"]["handoff_moved"] == "changed"
    assert "handoff_unchanged" not in result["sample"]


def test_treadmill_handoff_unknown_without_previous_receipt(monkeypatch, tmp_path):
    _seat_roles(tmp_path / "site", *_TREADMILL_ROSTER)
    home = _treadmill_home_with_handoff(tmp_path)

    class Head:
        returncode = 0
        stdout = "abc123\n"

    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Head())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60: [])
    result = discovery._mind_treadmill(home)
    assert result["roles"]["senses"]["handoff_moved"] is None

def test_treadmill_sample_renders_pending_and_idle(monkeypatch, tmp_path):
    _seat_roles(tmp_path / "site", *_TREADMILL_ROSTER)
    home = tmp_path / "site"
    home.mkdir(exist_ok=True)

    class Head:
        returncode = 0
        stdout = "abc123\n"

    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Head())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60: [])
    monkeypatch.setattr(discovery, "_mind_role_coverage",
                        lambda home, role, now: {
                            "wall_updated": None, "last_yield": None,
                            "idle_s": 7892, "pending": 61469})
    result = discovery._mind_treadmill(home)
    assert "pending=61469" in result["sample"]
    assert "idle=2 h" in result["sample"]
    assert "7892" not in result["sample"]



def test_treadmill_git_log_entries_groups_subjects_and_files():
    from mishe_tauftauf import proc_table
    raw = ("SUBJECT:maintenance update\n"
           "ROLE:inference-research\n"
           "\n"
           "research/inference-continuity/progress.md\n"
           "\n"
           "SUBJECT:framing change\n"
           "ROLE:body-research\n"
           "\n"
           "research/portable-body/conformance-check-20261010.py\n")
    assert proc_table.git_log_entries(raw) == [
        {"subject": "maintenance update", "role": "inference-research",
         "files": ["research/inference-continuity/progress.md"]},
        {"subject": "framing change", "role": "body-research",
         "files": ["research/portable-body/conformance-check-20261010.py"]},
    ]


def test_treadmill_filters_by_role_trailer_not_subject(monkeypatch, tmp_path):
    class Log:
        returncode = 0
        stdout = ("SUBJECT:docs wake prose in subject\nROLE:genome\n"
                  "src/genome.py\n"
                  "SUBJECT:unrelated subject\nROLE:docs\n"
                  "docs/mesh.md\n")

    commands = []
    def run(command, **kwargs):
        commands.append(command)
        return Log()

    monkeypatch.setattr(discovery.subprocess, "run", run)
    assert discovery._treadmill_commits(tmp_path, "docs") == [
        {"subject": "unrelated subject", "role": "docs",
         "files": ["docs/mesh.md"]},
    ]
    assert "%(trailers:key=Mishe-Role,valueonly)" in commands[0][2]


def test_treadmill_git_failure_is_unknown(monkeypatch, tmp_path):
    monkeypatch.setattr(discovery.subprocess, "run",
                        lambda *a, **kw: (_ for _ in ()).throw(OSError("no git")))
    assert discovery._treadmill_commits(tmp_path, "senses") is None


def test_treadmill_mind_reading_names_pairs_and_head(monkeypatch, tmp_path):
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    commits = {"inference-research": [_record_commit() for _ in range(6)],
               "body-research": [_impl_commit()]}

    class Head:
        returncode = 0
        stdout = "c3c6194\n"

    monkeypatch.setattr(discovery.subprocess, "run",
                        lambda *a, **kw: Head())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60: list(commits.get(role, [])))
    result = discovery._mind_treadmill(tmp_path)
    assert result["id"] == "sense.mind.treadmill"
    assert result["state"] == "verified"
    assert result["verdict"] == "watch-treadmill"
    assert result["roles"]["inference-research"]["verdict"] == "watch-treadmill"
    assert result["roles"]["body-research"]["verdict"] == "clean"
    assert result["validity"]["min_wakes"] == 5


def _stability_home(tmp_path, session="mishe-self-development-current"):
    home = tmp_path / "site"
    home.mkdir(exist_ok=True)
    (home / ".seed-raised").write_text(f"{session} $abc\n", encoding="utf-8")
    return home


def _stability_run(session_names=b"", server_pids=b"", pgrep_out=b"",
                   name_rc=0, pid_rc=0, pgrep_rc=0):
    """Route the sense's subprocess calls by their tmux/pgrep argv.

    The sense reads the session names and the socket's own server pids from two
    ``list-sessions`` calls, then the host-wide server list from pgrep; a test
    names each by the argv it carries so the owner read can be told apart.
    """
    class Result:
        def __init__(self, returncode, stdout):
            self.returncode = returncode
            self.stdout = stdout

    def run(argv, **kwargs):
        text = " ".join(str(part) for part in argv)
        if "list-sessions" in text:
            if "#{pid}" in text:
                return Result(pid_rc, server_pids)
            return Result(name_rc, session_names)
        return Result(pgrep_rc, pgrep_out)

    return run


















def _restart_journal_output(*stamps):
    import json
    lines = []
    for index, stamp in enumerate(stamps):
        lines.append(json.dumps({
            "__CURSOR": f"cursor-{index}", "__REALTIME_TIMESTAMP": str(stamp),
            "_BOOT_ID": "boot-restart", "SYSLOG_IDENTIFIER": "systemd",
            "MESSAGE": ("Started mishe-self-development-current-session.scope"
                        " - Mishe resident session mishe-self-development-current.")}))
    return ("\n".join(lines) + "\n").encode() if lines else b""


def _restart_wiring(monkeypatch, stamps):
    from mishe_tauftauf import discovery
    output = _restart_journal_output(*stamps)

    class Journal:
        returncode = 0
        stdout = output
    monkeypatch.setattr(discovery, "_journal_command", lambda cmd, timeout=10: output)
    monkeypatch.setattr(discovery, "_journal_boot", lambda: "boot-restart")
    return discovery










def test_authorship_fog_clean_tree_is_verified(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    class Status:
        returncode = 0
        stdout = b""
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Status())
    home = tmp_path / "site"
    home.mkdir()
    result = discovery._coord_authorship_fog(home)
    assert result["id"] == "sense.coord.authorship-fog"
    assert result["state"] == "verified"
    assert result["fog"] == []


def test_authorship_fog_unclaimed_path_is_drift(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    class Status:
        returncode = 0
        stdout = b" M src/mishe_tauftauf/novel.py\n"
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Status())
    home = tmp_path / "site"
    (home / "walls").mkdir(parents=True)
    (home / "walls" / "health.md").write_text("nothing relevant here\n", encoding="utf-8")
    (home / "chat.log").write_text("v1 1 2026-10-12T00:00:00Z seed ::\n .\n", encoding="utf-8")
    result = discovery._coord_authorship_fog(home)
    assert result["state"] == "drift"
    assert any("novel.py" in p for p in result["fog"])


def test_authorship_fog_claimed_path_is_verified(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    class Status:
        returncode = 0
        stdout = b" M src/mishe_tauftauf/novel.py\n"
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Status())
    home = tmp_path / "site"
    (home / "walls").mkdir(parents=True)
    (home / "walls" / "health.md").write_text("landing novel.py after review\n", encoding="utf-8")
    result = discovery._coord_authorship_fog(home)
    assert result["state"] == "verified"
    assert result["fog"] == []

def test_authorship_fog_own_publication_does_not_claim(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    class Status:
        returncode = 0
        stdout = b" M src/mishe_tauftauf/novel.py\n"
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Status())
    home = tmp_path / "site"
    (home / "walls").mkdir(parents=True)
    (home / "walls" / "health.md").write_text("nothing relevant here\n", encoding="utf-8")
    # The sense's own publication carries the fog paths; it must not count as a claim.
    (home / "chat.log").write_text(
        "sense.coord.authorship-fog: dirty=1 fog=1 ?? src/mishe_tauftauf/novel.py\n",
        encoding="utf-8")
    result = discovery._coord_authorship_fog(home)
    assert result["state"] == "drift"
    assert any("novel.py" in p for p in result["fog"])


def test_gate_latency_no_tape_is_unknown(tmp_path):
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    result = discovery._coord_gate_latency(home)
    assert result["state"] == "unknown"




def test_gate_latency_carries_the_disposition_readings_own_reason(tmp_path):
    """The gate's UNKNOWN names why the tape could not be read.

    The gate-latency reading does not parse the tape itself — the disposition
    reading it calls already parses the whole tape — so the reason the tape
    failed has to travel with the reading instead of being dropped on the way.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    (home / "chat.log").write_bytes(b"not a header\n")
    result = discovery._coord_gate_latency(home)
    assert result["state"] == "unknown"
    assert "chat tape unreadable" in result["sample"]


def test_gate_latency_reuses_a_supplied_disposition_without_a_second_tape_read(tmp_path, monkeypatch):
    """A scan parses the tape once: the gate reads the disposition it is handed.

    ``sample`` takes the disposition reading and passes it to the gate-latency
    reading. Passing it must not parse the tape again, so the call below fails
    if the gate falls back to ``_coord_dm_disposition_age``.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    home.mkdir()
    (home / "chat.log").write_bytes(b"")

    def no_second_read(*args, **kwargs):
        raise AssertionError("gate-latency re-read the tape it was given a reading of")

    monkeypatch.setattr(discovery, "_coord_dm_disposition_age", no_second_read)
    disposition = {"id": "sense.coord.dm-disposition-age", "state": "verified",
                   "stall": 2, "oldest_open": "ops=2h"}
    result = discovery._coord_gate_latency(home, disposition=disposition)
    assert result["state"] == "drift"
    assert result["stall"] == 2
    assert result["oldest_open"] == "ops=2h"


def _landing_home(tmp_path, suite: bool):
    """A site home whose checkout is ``tmp_path``, suite file optional.

    ``_repo_landing_block`` derives the checkout as the site home's parent, so
    the focused suite it gates on lives at ``tmp_path/tests/test_proc_table.py``.
    """
    if suite:
        (tmp_path / "tests").mkdir(exist_ok=True)
        (tmp_path / "tests" / "test_proc_table.py").write_text("", encoding="utf-8")
    home = tmp_path / "site"
    home.mkdir()
    return home


def test_landing_block_clean_gate_verified(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    monkeypatch.setattr(discovery, "_coord_authorship_fog",
                        lambda home: {"fog": [], "state": "verified"})
    class Gate:
        returncode = 0
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Gate())
    home = _landing_home(tmp_path, suite=True)
    result = discovery._repo_landing_block(home)
    assert result["id"] == "sense.repo.landing-block"
    assert result["state"] == "verified"
    assert result["blocks"] == []
    assert result["gate"] is True


def test_landing_block_absent_suite_is_not_gated(monkeypatch, tmp_path):
    """A checkout without the kernel focused suite must not read as a failure.

    A linked site's repo carries no ``tests/test_proc_table.py``, so the
    kernel's gate command fails there on the missing interpreter (``env``
    exits 127). That absence is not a landing block: the sense must stay
    verified and name the gate absent rather than report a failing test that
    does not exist in that repo.
    """
    from mishe_tauftauf import discovery

    monkeypatch.setattr(discovery, "_coord_authorship_fog",
                        lambda home: {"fog": [], "state": "verified"})

    class Env:
        returncode = 127
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Env())
    home = _landing_home(tmp_path, suite=False)
    result = discovery._repo_landing_block(home)
    assert result["state"] == "verified"
    assert result["blocks"] == []
    assert result["gate_applicable"] is False
    assert "gate=absent" in result["sample"]


def test_landing_block_failing_suite_is_a_block(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    monkeypatch.setattr(discovery, "_coord_authorship_fog",
                        lambda home: {"fog": [], "state": "verified"})

    class Gate:
        returncode = 1
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Gate())
    home = _landing_home(tmp_path, suite=True)
    result = discovery._repo_landing_block(home)
    assert result["state"] == "drift"
    assert result["blocks"] == ["gate=fail"]
    assert result["gate"] is False


def test_landing_block_unlaunchable_runner_is_unknown(monkeypatch, tmp_path):
    from mishe_tauftauf import discovery

    monkeypatch.setattr(discovery, "_coord_authorship_fog",
                        lambda home: {"fog": [], "state": "verified"})

    def run(*a, **kw):
        raise OSError("no runner")
    monkeypatch.setattr(discovery.subprocess, "run", run)
    home = _landing_home(tmp_path, suite=True)
    result = discovery._repo_landing_block(home)
    assert result["state"] == "drift"
    assert result["blocks"] == ["gate=unknown"]
















def _keeper_display(pid):
    class Display:
        returncode = 0
        stdout = f"{pid}\n".encode()
    return Display


















def test_notify_scan_ignores_read_at_only_drift_changes(tmp_path):
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    rid = "sense.ledger.evidence-binding"
    sample_one = "all_bad=1 permanent_loss=0 latest_bad=0 latest_bad_roles=none latest_bad_last=none read_at=2026-10-15T08:00:00Z bound=1 latest_roles=1"
    sample_two = "all_bad=1 permanent_loss=0 latest_bad=0 latest_bad_roles=none latest_bad_last=none read_at=2026-10-15T08:01:00Z bound=1 latest_roles=1"
    readings_one = [{"id": rid, "kind": "read", "state": "drift", "sample": sample_one}]
    readings_two = [{"id": rid, "kind": "read", "state": "drift", "sample": sample_two}]
    snapshot_one = {"created": "2026-10-10T12:00:00Z", "node": "test", "observations": readings_one}
    snapshot_two = {"created": "2026-10-10T12:01:00Z", "node": "test", "observations": readings_two}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_ignores_evidence_binding_bound_only_growth(tmp_path):
    """The growing audited tape population is coverage, not a new drift cause.

    2026-12-27 00:33 -> 00:44: `bound=7253 -> 7254` while owed, all_bad,
    permanent_loss, latest_bad and coverage_incomplete were unchanged, yet the
    reading re-announced itself as a material change.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    rid = "sense.ledger.evidence-binding"
    sample_one = "all_bad=1 permanent_loss=0 latest_bad=9 latest_bad_roles=none latest_bad_last=none read_at=2026-12-27T00:33:18Z bound=7253 latest_roles=19 coverage_incomplete=1 binding_gaps=0"
    sample_two = "all_bad=1 permanent_loss=0 latest_bad=9 latest_bad_roles=none latest_bad_last=none read_at=2026-12-27T00:43:57Z bound=7254 latest_roles=19 coverage_incomplete=1 binding_gaps=0"
    snapshot_one = {"created": "2026-12-27T00:33:50Z", "node": "test",
                    "observations": [{"id": rid, "kind": "read", "state": "drift",
                                      "sample": sample_one}]}
    snapshot_two = {"created": "2026-12-27T00:44:42Z", "node": "test",
                    "observations": [{"id": rid, "kind": "read", "state": "drift",
                                      "sample": sample_two}]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before

def test_notify_scan_marks_absent_artifact_instead_of_claiming_it(tmp_path):
    """A notice must not assert a `Full sample:` path that does not exist.

    A diagnostic caller can pass a synthetic snapshot with a nonexistent
    artifact; the notice is still appended to the tape. Naming the path as a
    full sample asserts evidence that never existed (wake 44217: five phantom
    `discover` notices on the canonical tape, later retired by a correction).
    The absent marker keeps the pointer without the claim.
    """
    from mishe_tauftauf import discovery

    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    missing = home / "discovery" / "probe-sample.json"
    snapshot = {"created": "2026-10-10T12:00:00Z", "node": "probe",
                "observations": [{"id": "sense.a", "kind": "read", "state": "drift",
                                  "sample": "measured violation"}]}
    discovery._notify_scan(home, snapshot, None, missing)
    body = Feed(home).entries()[-1].body
    assert "Full sample: absent" in body
    assert f"Full sample: {missing.resolve()}." not in body


def test_notify_scan_notifies_on_evidence_binding_cause_change(tmp_path):
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    rid = "sense.ledger.evidence-binding"
    sample_one = "all_bad=1 permanent_loss=0 latest_bad=0 latest_bad_roles=none latest_bad_last=none read_at=2026-10-15T08:00:00Z bound=1 latest_roles=1"
    sample_two = "all_bad=2 permanent_loss=0 latest_bad=0 latest_bad_roles=none latest_bad_last=none read_at=2026-10-15T08:00:00Z bound=1 latest_roles=1"
    snapshot_one = {"created": "2026-10-10T12:00:00Z", "node": "test", "observations": [{"id": rid, "kind": "read", "state": "drift", "sample": sample_one}]}
    snapshot_two = {"created": "2026-10-10T12:01:00Z", "node": "test", "observations": [{"id": rid, "kind": "read", "state": "drift", "sample": sample_two}]}
    from mishe_tauftauf.discovery import _notify_scan
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after > before

def test_notify_scan_ignores_gate_latency_age_only_changes(tmp_path):
    """A humanized-age advance alone is not a material gate-latency change.

    The live sample embeds `oldest=<role>:<age>` where the age advances every
    scan; identity uses the structured stall count and oldest role name
    (DM 44455: gate-latency was named in 3/3 consecutive notices with only
    the age differing).
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    rid = "sense.coord.gate-latency"
    reading_one = {"id": rid, "kind": "read", "state": "drift",
                   "sample": "stall=8 oldest=discover:1h02m",
                   "stall": 8, "oldest_open": "discover:1h02m"}
    reading_two = {"id": rid, "kind": "read", "state": "drift",
                   "sample": "stall=8 oldest=discover:1h03m",
                   "stall": 8, "oldest_open": "discover:1h03m"}
    snapshot_one = {"created": "2026-10-10T12:00:00Z", "node": "test",
                    "observations": [reading_one]}
    snapshot_two = {"created": "2026-10-10T12:01:00Z", "node": "test",
                    "observations": [reading_two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_ignores_gate_latency_verified_wall_live_churn(tmp_path):
    """Wall-live cover keeping gate-latency verified is not a material change.

    Raw stall and the oldest role move as wall-live DMs age out of the six
    hour window (live 2026-12-26: 10 scans 20:42-22:41Z all verified with
    stall==wall_live, raw stall 16->11 and oldest senses->genome->steward);
    identity uses the effective stall the verdict uses, so these re-readings
    stop emitting 'Material changes' until the effective stall moves.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    rid = "sense.coord.gate-latency"
    reading_one = {"id": rid, "kind": "read", "state": "verified",
                   "sample": "stall=12 wall_live=12 oldest=steward:5h50m",
                   "stall": 12, "wall_live": 12, "oldest_open": "steward:5h50m"}
    reading_two = {"id": rid, "kind": "read", "state": "verified",
                   "sample": "stall=11 wall_live=11 oldest=genome:5h54m",
                   "stall": 11, "wall_live": 11, "oldest_open": "genome:5h54m"}
    snapshot_one = {"created": "2026-12-26T22:30:35Z", "node": "test",
                    "observations": [reading_one]}
    snapshot_two = {"created": "2026-12-26T22:41:52Z", "node": "test",
                    "observations": [reading_two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_notifies_on_gate_latency_stall_change(tmp_path):
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    rid = "sense.coord.gate-latency"
    reading_one = {"id": rid, "kind": "read", "state": "drift",
                   "sample": "stall=8 oldest=discover:1h02m",
                   "stall": 8, "oldest_open": "discover:1h02m"}
    reading_two = {"id": rid, "kind": "read", "state": "drift",
                   "sample": "stall=9 oldest=discover:1h02m",
                   "stall": 9, "oldest_open": "discover:1h02m"}
    snapshot_one = {"created": "2026-10-10T12:00:00Z", "node": "test",
                    "observations": [reading_one]}
    snapshot_two = {"created": "2026-10-10T12:01:00Z", "node": "test",
                    "observations": [reading_two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after > before


def test_notify_scan_notifies_on_gate_latency_oldest_role_change(tmp_path):
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    rid = "sense.coord.gate-latency"
    reading_one = {"id": rid, "kind": "read", "state": "drift",
                   "sample": "stall=8 oldest=discover:1h02m",
                   "stall": 8, "oldest_open": "discover:1h02m"}
    reading_two = {"id": rid, "kind": "read", "state": "drift",
                   "sample": "stall=8 oldest=health:05m",
                   "stall": 8, "oldest_open": "health:05m"}
    snapshot_one = {"created": "2026-10-10T12:00:00Z", "node": "test",
                    "observations": [reading_one]}
    snapshot_two = {"created": "2026-10-10T12:01:00Z", "node": "test",
                    "observations": [reading_two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after > before

def test_notify_scan_ignores_redmi10_body_age_only_churn(tmp_path):
    """Advancing humanized ages alone are not material body-reading changes.

    Live 2026-12-26: while the Redmi10 queue was stopped, dense-baseline was
    named in 79/80 notices with only break= advancing; stream and
    accel-coverage repeated with only the humanized age advancing.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"

    def snapshot(break_s, age_text):
        dense = {"id": "sense.body.redmi10.dense-baseline", "kind": "read",
                 "state": "stale", "reason": "dense-queue-stale",
                 "sample": f"L=0lux dark charging=no motion=UNKNOWN (acceleration stale; 0/2000 rows) break={break_s}s window=1671s rows=2000",
                 "last_light_lux": 0.0, "last_light_class": "dark",
                 "last_light_epoch_s": 1797896105, "charging": False,
                 "charging_epoch_s": 1797896105, "accel_ratio": 0.1665,
                 "motion_ratio": 0.0, "motion_count": 0, "accel_count": 333,
                 "acceleration_unavailable_reason": "stale",
                 "acceleration_unavailable_age_ms": 2418339.0,
                 "acceleration_unavailable_epoch_s": 1797896105,
                 "window_seconds": 1671, "row_count": 2000, "value_runs": 0,
                 "stale_runs": 1, "longest_value_run_s": 0,
                 "longest_stale_run_s": 1666,
                 "longest_value_run_lower_bound": False,
                 "longest_stale_run_lower_bound": True,
                 "seq_expected": 2000, "seq_received": 2000, "seq_lost": 0,
                 "seq_dup": 0, "seq_unparsed": 0, "seq_steps_back": 0}
        stream = {"id": "sense.body.redmi10.stream", "kind": "read",
                  "state": "unknown",
                  "sample": f"stream stopped: file written {age_text} ago; newest phone stamp {age_text} old (offset unmeasured); last values are history only",
                  "last_row_epoch": 1797896105.0,
                  "history": {"battery": {"charging": False, "epoch": 1797896105.0,
                                          "level": 0.8}}}
        accel = {"id": "sense.body.redmi10.accel-coverage", "kind": "read",
                 "state": "unknown",
                 "sample": f"acceleration stale: newest row not valid; window=3h covered_bins=0/18 coverage=0% longest_gap=180min; newest valid row {age_text} old (before the window)",
                 "coverage": 0.0, "covered_bins": 0, "bins": 18,
                 "longest_gap_bins": 18, "last_row_epoch": 1797896105}
        return {"created": "2026-12-26T22:00:00Z", "node": "test",
                "observations": [dense, stream, accel]}

    discovery._notify_scan(home, snapshot(430812, "5.0d"), None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot(430877, "5.1d"), snapshot(430812, "5.0d"), path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_notifies_on_redmi10_body_row_change(tmp_path):
    """A genuine body change still notifies: new row, new value, new coverage."""
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    base = {"created": "2026-12-26T22:00:00Z", "node": "test",
            "observations": [
                {"id": "sense.body.redmi10.dense-baseline", "kind": "read",
                 "state": "stale", "sample": "break=430812s ...",
                 "row_count": 2000, "motion_count": 0},
                {"id": "sense.body.redmi10.stream", "kind": "read",
                 "state": "unknown", "sample": "stream stopped: ...",
                 "last_row_epoch": 1797896105.0, "history": {"battery": {"level": 0.8}}},
                {"id": "sense.body.redmi10.accel-coverage", "kind": "read",
                 "state": "unknown", "sample": "acceleration stale: ...",
                 "coverage": 0.0, "covered_bins": 0, "bins": 18,
                 "longest_gap_bins": 18, "last_row_epoch": 1797896105},
            ]}
    discovery._notify_scan(home, base, None, path)
    before = len(Feed(home).entries())
    changed = {"created": "2026-12-26T22:01:00Z", "node": "test",
               "observations": [
                   {"id": "sense.body.redmi10.dense-baseline", "kind": "read",
                    "state": "stale", "sample": "break=430877s ...",
                    "row_count": 2000, "motion_count": 3},
                   {"id": "sense.body.redmi10.stream", "kind": "read",
                    "state": "unknown", "sample": "stream stopped: ...",
                    "last_row_epoch": 1797900000.0, "history": {"battery": {"level": 0.8}}},
                   {"id": "sense.body.redmi10.accel-coverage", "kind": "read",
                    "state": "unknown", "sample": "acceleration stale: ...",
                    "coverage": 0.5, "covered_bins": 9, "bins": 18,
                    "longest_gap_bins": 9, "last_row_epoch": 1797896105},
               ]}
    discovery._notify_scan(home, changed, base, path)
    after = len(Feed(home).entries())
    assert after == before + 1
    body = Feed(home).entries()[-1].body
    for rid in ("sense.body.redmi10.dense-baseline",
                "sense.body.redmi10.stream",
                "sense.body.redmi10.accel-coverage"):
        assert rid in body


def test_notify_scan_ignores_settle_result_mix_count_churn(tmp_path):
    """New settlements that leave the blocked incident unchanged are not material.

    Live 2026-12-26: `sense.seed.settle-result-mix` was named in 37/80
    unchanged-state notices while the trailing-100 counts, since_last and
    last_settled moved on every settlement and one blocked record stayed in
    the window (last_blocked fixed at 2026-12-26T20:11:50Z).
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    _settle_wakes(home, ["blocked", "verified", "changed"])
    one = discovery._seed_settle_result_mix(home)
    snapshot_one = {"created": "2026-12-26T23:00:00Z", "node": "test",
                    "observations": [one]}
    _settle_wakes(home, ["blocked", "verified", "changed", "verified", "changed"])
    two = discovery._seed_settle_result_mix(home)
    assert two["sample"] != one["sample"]
    snapshot_two = {"created": "2026-12-26T23:15:00Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_notifies_on_new_settle_blocked_incident(tmp_path):
    """A new blocked settlement still surfaces as a material change."""
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    _settle_wakes(home, ["blocked", "verified", "changed"])
    one = discovery._seed_settle_result_mix(home)
    snapshot_one = {"created": "2026-12-26T23:00:00Z", "node": "test",
                    "observations": [one]}
    wakes = home / "wakes"
    later = {"key": "wake-senses-99", "role": "senses", "continue": False,
             "artifacts": [], "result": "blocked", "settled_at": 1796567000.0 + 7200.0}
    (wakes / "wake-senses-99.yield.json").write_text(json.dumps(later),
                                                     encoding="utf-8")
    two = discovery._seed_settle_result_mix(home)
    assert two["state"] == "drift" and two["blocked"] == 2 and two["incidents"] == 2
    snapshot_two = {"created": "2026-12-26T23:15:00Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before + 1
    assert "sense.seed.settle-result-mix" in Feed(home).entries()[-1].body


def _release_retention_reading(oldest_text="0.2d", over=1, reasons=None,
                               live=5, reclaimable=9, bytes_text="0.36GiB"):
    """A `sense.repo.release-retention` reading in the producer's shape."""
    if reasons is None:
        reasons = [f"{over} unreferenced releases beyond keep=8"]
    sample = (f"worktrees=14 live={live} reclaimable={reclaimable} held=0 "
              f"legacy=0 kept=8 over={over} oldest={oldest_text} "
              f"created7d=13 bytes={bytes_text}")
    if reasons:
        sample += " reasons=" + "|".join(reasons)
    return {"id": "sense.repo.release-retention", "kind": "read", "state": "drift",
            "sample": sample, "worktrees": 14, "live": live,
            "reclaimable": reclaimable, "held": 0, "legacy": 0, "kept": 8,
            "over": over,
            "oldest_days": float(oldest_text.removesuffix("d")),
            "created_recent": 13, "bytes": 386547056,
            "live_names": [], "reclaimable_names": [], "reasons": reasons}


def test_notify_scan_ignores_release_retention_age_only_churn(tmp_path):
    """A humanized oldest-age advance alone is not a material release change.

    Live 2026-12-27: the 02:16:18Z and 02:28:00Z scans both read drift with
    worktrees=14 live=5 reclaimable=9 kept=8 over=1 created7d=13
    bytes=0.36GiB and the same reason, differing only in `oldest=0.2d` ->
    `oldest=0.3d`; the 02:28 notice re-listed the reading.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    one = _release_retention_reading(oldest_text="0.2d")
    two = _release_retention_reading(oldest_text="0.3d")
    assert one["sample"] != two["sample"]
    snapshot_one = {"created": "2026-12-27T02:16:18Z", "node": "test",
                    "observations": [one]}
    snapshot_two = {"created": "2026-12-27T02:28:00Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_notifies_on_release_retention_condition_change(tmp_path):
    """A real move in the over set still surfaces as a material change."""
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    one = _release_retention_reading(oldest_text="0.2d", over=1)
    two = _release_retention_reading(
        oldest_text="0.2d", over=2,
        reasons=["2 unreferenced releases beyond keep=8"])
    snapshot_one = {"created": "2026-12-27T02:16:18Z", "node": "test",
                    "observations": [one]}
    snapshot_two = {"created": "2026-12-27T02:28:00Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before + 1
    assert "sense.repo.release-retention" in Feed(home).entries()[-1].body


def _ghost_reading(age_s, ghosts=(".mishe-tauftauft",), files=None, total=2):
    """A `sense.site.ghost-homes` reading in the producer's structured shape."""
    files = {".mishe-tauftauft": 2} if files is None else files
    named = ",".join(ghosts)
    return {"id": "sense.site.ghost-homes", "kind": "read", "state": "drift",
            "sample": f"ghost-homes={len(ghosts)} files={total} holding={named} "
                      f"no-process={named} nested=0 newest={ghosts[0]} age={age_s}s",
            "ghosts": sorted(ghosts), "files": files, "total": total,
            "holding": sorted(ghosts), "no_process": sorted(ghosts),
            "empty": [], "nested": [], "symlinked": [],
            "roots_at_least": False, "files_at_least": False,
            "newest": {ghosts[0]: {"stamp": "2026-10-16T02:39:57+00:00",
                                   "age_s": age_s}}}


def test_notify_scan_ignores_ghost_home_age_only_changes(tmp_path):
    """A humanized-age advance alone is not a material ghost-home change.

    Two consecutive real scans 84 s apart (wake 59621, 13:35:01Z and
    13:36:25Z) differed only in `age=10h54m` -> `age=10h56m` and still
    re-announced `Material changes: sense.site.ghost-homes.`; identity drops
    the age view so the drift stays visible in every scan's drift line
    without re-notifying an unchanged condition.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    snapshot_one = {"created": "2026-10-16T13:35:01Z", "node": "test",
                    "observations": [_ghost_reading(39240)]}
    snapshot_two = {"created": "2026-10-16T13:36:25Z", "node": "test",
                    "observations": [_ghost_reading(39360)]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_notifies_on_ghost_home_set_change(tmp_path):
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    one = _ghost_reading(39240)
    two = _ghost_reading(39240, ghosts=(".mishe-tauffauf", ".mishe-tauftauft"),
                         files={".mishe-tauffauf": 1, ".mishe-tauftauft": 2},
                         total=3)
    snapshot_one = {"created": "2026-10-16T13:35:01Z", "node": "test",
                    "observations": [one]}
    snapshot_two = {"created": "2026-10-16T13:36:25Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after > before


def test_notify_scan_notifies_on_ghost_home_unavailable_reason_change(tmp_path):
    """An unavailable ghost reading keeps sample-text identity.

    A reading without the structured fields (checkout enumeration truncated,
    or a ghost tree unreadable) must still re-notify when its reason changes,
    so the age-only identity cannot swallow a real availability change.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"

    def unavailable(sample):
        return {"id": "sense.site.ghost-homes", "kind": "read",
                "state": "unknown", "sample": sample}

    snapshot_one = {"created": "2026-10-16T13:35:01Z", "node": "test",
                    "observations": [unavailable(
                        "ghost home unreadable: .mishe-tauftauft: permission denied")]}
    snapshot_two = {"created": "2026-10-16T13:36:25Z", "node": "test",
                    "observations": [unavailable(
                        "checkout enumeration truncated at 4000 names: /home/x; "
                        "ghost absence not established")]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after > before

def _dv_binding_reading(sample, records, bool_dv, unbound, state="drift"):
    """A `sense.ledger.dv-binding` reading in the producer's structured shape."""
    return {"id": "sense.ledger.dv-binding", "kind": "read", "state": state,
            "sample": sample, "records": records, "bool_dv": bool_dv,
            "unbound": unbound}


def test_notify_scan_ignores_dv_binding_coverage_tier_changes(tmp_path):
    """A coverage-tier advance alone is not a material dv-binding change.

    `records=N bool_dv=M` count the whole ledger and advance on every write
    while the flagged condition — the unbound phase set — is unchanged
    (DM 59781: real scans re-notified on records 101->102 and bool_dv 56->57,
    both with `unbound=applied` unchanged); identity slices the tier out.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    snapshot_one = {"created": "2026-10-16T13:25:00Z", "node": "test",
                    "observations": [_dv_binding_reading(
                        "unbound=applied records=101 bool_dv=56", 101, 56, 1)]}
    snapshot_two = {"created": "2026-10-16T13:35:00Z", "node": "test",
                    "observations": [_dv_binding_reading(
                        "unbound=applied records=102 bool_dv=57", 102, 57, 1)]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_notifies_on_dv_binding_phase_set_change(tmp_path):
    """A new unbound phase — and the drift->verified flip — is material.

    The flip back to a clean bill must notify once and stay quiet while only
    the coverage tiers advance.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    one = _dv_binding_reading("unbound=applied records=102 bool_dv=57",
                              102, 57, 1)
    two = _dv_binding_reading("unbound=applied,health-stale-pend-detection "
                              "records=103 bool_dv=58", 103, 58, 2)
    snapshot_one = {"created": "2026-10-16T13:25:00Z", "node": "test",
                    "observations": [one]}
    snapshot_two = {"created": "2026-10-16T13:35:00Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after > before
    three = _dv_binding_reading("unbound=0 records=104 bool_dv=59", 104, 59, 0,
                                state="verified")
    snapshot_three = {"created": "2026-10-16T13:45:00Z", "node": "test",
                      "observations": [three]}
    discovery._notify_scan(home, snapshot_three, snapshot_two, path)
    flipped = len(Feed(home).entries())
    assert flipped > after
    four = _dv_binding_reading("unbound=0 records=105 bool_dv=60", 105, 60, 0,
                               state="verified")
    snapshot_four = {"created": "2026-10-16T13:55:00Z", "node": "test",
                     "observations": [four]}
    discovery._notify_scan(home, snapshot_four, snapshot_three, path)
    assert len(Feed(home).entries()) == flipped


def test_notify_scan_notifies_on_dv_binding_unavailable_reason_change(tmp_path):
    """Unavailable dv-binding readings keep their reason in identity.

    The unknown sample carries the coverage tier ahead of `unreadable=<file>`;
    slicing must not collapse an unreadable store, an empty store and a
    missing patch store into one identity, and a tier advance with the same
    unreadable file must stay quiet.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"

    def unavailable(sample, records=0, bool_dv=0):
        return _dv_binding_reading(sample, records, bool_dv, 0, state="unknown")

    snapshot_one = {"created": "2026-10-16T13:25:00Z", "node": "test",
                    "observations": [unavailable("records=0 bool_dv=0")]}
    snapshot_two = {"created": "2026-10-16T13:35:00Z", "node": "test",
                    "observations": [unavailable(
                        "records=102 bool_dv=57 unreadable=ledger.json.bak",
                        102, 57)]}
    snapshot_three = {"created": "2026-10-16T13:45:00Z", "node": "test",
                      "observations": [unavailable(
                          "records=103 bool_dv=58 "
                          "unreadable=ledger.json.bak,other.json",
                          103, 58)]}
    snapshot_four = {"created": "2026-10-16T13:55:00Z", "node": "test",
                     "observations": [unavailable("patch store unavailable")]}
    snapshot_five = {"created": "2026-10-16T14:05:00Z", "node": "test",
                     "observations": [unavailable("patch store unavailable")]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    previous = snapshot_one
    for snapshot in (snapshot_two, snapshot_three, snapshot_four):
        discovery._notify_scan(home, snapshot, previous, path)
        previous = snapshot
    after = len(Feed(home).entries())
    assert after == before + 3
    discovery._notify_scan(home, snapshot_five, previous, path)
    assert len(Feed(home).entries()) == after

def test_notify_scan_notifies_on_dv_binding_fourth_unbound_phase(tmp_path):
    """A 4th unbound phase is material even though the display cap hides it.

    The sample displays `unbound[:3]` (discovery.py:1965-1967), so a 4th
    phase does not appear in the sample text; the structured `unbound` count
    carries the change into identity (wake 60035: witness residual E).
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    # 3 unbound phases: sample shows all 3
    one = _dv_binding_reading(
        "unbound=applied,health-stale-pend-detection,other "
        "records=102 bool_dv=57", 102, 57, 3)
    # 4 unbound phases: sample still shows first 3, structured count is 4
    two = _dv_binding_reading(
        "unbound=applied,health-stale-pend-detection,other "
        "records=103 bool_dv=58", 103, 58, 4)
    snapshot_one = {"created": "2026-10-16T13:25:00Z", "node": "test",
                    "observations": [one]}
    snapshot_two = {"created": "2026-10-16T13:35:00Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after > before

def _delivery_invariant_reading(sample, records, bool_dv, violations=None,
                                state="unknown"):
    """A `sense.ledger.delivery-invariant` reading in the producer's shape."""
    return {"id": "sense.ledger.delivery-invariant", "kind": "read",
            "state": state, "sample": sample, "records": records,
            "bool_dv": bool_dv, "violations": violations or {}, "kind": "read"}


def test_notify_scan_ignores_delivery_invariant_unknown_tier_changes(tmp_path):
    """A coverage-tier advance in the UNKNOWN branch is not material.

    The UNKNOWN sample carries `records=N bool_dv=M` as partial reads of an
    unreadable store; they advance on every ledger write while the flagged
    condition — the violation set — is unchanged (wake 60035: witness DM
    59875). Identity slices the tier out.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    one = _delivery_invariant_reading(
        "records=102 bool_dv=57 unreadable=ledger.json.bak", 102, 57)
    two = _delivery_invariant_reading(
        "records=103 bool_dv=58 unreadable=ledger.json.bak", 103, 58)
    snapshot_one = {"created": "2026-10-16T13:25:00Z", "node": "test",
                    "observations": [one]}
    snapshot_two = {"created": "2026-10-16T13:35:00Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after == before


def test_notify_scan_notifies_on_delivery_invariant_unknown_violation_change(
        tmp_path):
    """A violation-set change in the UNKNOWN branch is material.

    The violation set is the flagged condition; a new violation notifies
    even while the coverage tier is sliced out of identity.
    """
    home = tmp_path / "site"
    (home / "discovery").mkdir(parents=True, exist_ok=True)
    path = home / "discovery" / "sample.json"
    one = _delivery_invariant_reading(
        "records=102 bool_dv=57 unreadable=ledger.json.bak", 102, 57)
    two = _delivery_invariant_reading(
        "records=102 bool_dv=57 violations=health-stale-pend-detection:1 "
        "unreadable=ledger.json.bak", 102, 57,
        violations={"health-stale-pend-detection": 1})
    snapshot_one = {"created": "2026-10-16T13:25:00Z", "node": "test",
                    "observations": [one]}
    snapshot_two = {"created": "2026-10-16T13:35:00Z", "node": "test",
                    "observations": [two]}
    discovery._notify_scan(home, snapshot_one, None, path)
    before = len(Feed(home).entries())
    discovery._notify_scan(home, snapshot_two, snapshot_one, path)
    after = len(Feed(home).entries())
    assert after > before


def test_rewrite_basis_labels_chain_parent_reachable_and_root_commits():
    a, b, c, d = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
    reachable = {"p" * 40}
    parents = {a: "p" * 40, b: c, c: None, d: "p" * 40}
    assert discovery._rewrite_basis(parents, reachable) == {
        "chain-unreachable": 1, "parent-reachable": 2, "root": 1}


def test_commit_parents_missing_dropped_sha_is_none_not_root():
    a, b = "a" * 40, "b" * 40
    raw = f"{a} {'p' * 40}\n"
    assert proc_table.git_commit_parents(raw, [a, b]) is None
    assert proc_table.git_commit_parents(raw, [a]) == {a: "p" * 40}
    assert proc_table.git_commit_parents(f"{a}\n", [a]) == {a: None}
















def test_chat_tape_tail_matches_whole_read_and_stays_bounded(tmp_path: Path) -> None:
    import tracemalloc

    tape = tmp_path / "chat.log"
    # Astral characters take four bytes each, the worst case the window must cover.
    line = "v1 0000 2026-11-01T00:00:00Z mind ::\n    | body 𝔘𝔫𝔦 ✓ ascii tail\n    .\n"
    tape.write_text(line * 200000, encoding="utf-8")
    whole = tape.read_text(encoding="utf-8", errors="replace")[-200000:]
    assert discovery._chat_tape_tail(tape, 200000) == whole
    assert discovery._chat_tape_tail(tmp_path / "missing.log", 200000) == ""
    tracemalloc.start()
    try:
        discovery._chat_tape_tail(tape, 200000)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # The whole-tape read of this ~14 MB fixture peaks well above this bound.
    assert peak < 10_000_000






def _wall_join_fixture(home: Path, outcome_body: str) -> None:
    # health DMs witness; witness later records an outcome whose tape body is
    # outcome_body and whose record is written, so wall_join credits the DM.
    (home / "records").mkdir(parents=True, exist_ok=True)
    digest = _write_outcome(home, "witness")
    entries = [
        (1, "2026-10-06T12:30:00Z", "health", "[dm] to=witness\n# hi witness\n"),
        (2, "2026-10-06T13:00:00Z", "witness", outcome_body),
        (3, "2026-10-06T13:00:01Z", "witness",
         f"[record] records/{digest}.json sha256={digest}\n"),
    ]
    (home / "chat.log").write_bytes(
        b"".join(_tape_entry(seq, ts, src, body) for seq, ts, src, body in entries))


def test_dm_disposition_age_wall_cited_requires_sender_named(tmp_path):
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    # Outcome names neither the sender nor the DM: wall_join credits it, wall_cited does not.
    _wall_join_fixture(home, "Wall outcome accepted by witness\n# witness wake\n\nAll quiet.\n")
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["wall_only"] == 1
    assert result["wall_cited"] == 0
    assert result["dispositioned"] == 1


def test_dm_disposition_age_wall_cited_counts_sender_citation(tmp_path):
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    # Outcome names the sender (health): a citation, not an unrelated wall write.
    _wall_join_fixture(home, "Wall outcome accepted by witness\n# witness wake\n\nRead health. Acked.\n")
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["wall_only"] == 1
    assert result["wall_cited"] == 1
    assert result["dispositioned"] == 1
    # Existing counts and the sample string are unchanged by the new field.
    assert "wall_cited" not in result["sample"]

def test_dm_disposition_age_wall_live_credits_target_with_later_wall(tmp_path):
    """A mature open DM whose target's wall mtime is after the DM time earns wall_live credit,
    so gate-latency does not read drift."""
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    (home / "walls").mkdir(parents=True, exist_ok=True)
    # DM to health at 12:00; health writes its wall at 13:00 (after the DM).
    (home / "chat.log").write_bytes(
        _tape_entry(1, "2026-10-06T12:00:00Z", "witness", "[dm] to=health\n# hi health\n"))
    # Wall mtime must be after the DM timestamp.
    wall_path = home / "walls" / "health.md"
    wall_path.write_text("# health wall\n", encoding="utf-8")
    import os, time
    os.utime(wall_path, (time.time(), time.time()))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["wall_live"] == 1
    assert result["sample"] == ("dms=1 reply_edge=0 seq_credit=0 credit_only=0 "
                                "wall_only=0 dispositioned=0 open=1 stall=1 "
                                "p50=- p90=- broadcast_excluded=0 "
                                "nonmind_excluded=0 "
                                "nonmind_sender_excluded=0 "
                                "sensor_excluded=0 wall_live=1 oldest_open=health:6h00m")

def test_dm_disposition_age_wall_live_no_wall_is_still_stall(tmp_path):
    """A mature open DM with no target wall earns no wall_live credit; gate-latency reads drift."""
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    # No walls directory at all.
    (home / "chat.log").write_bytes(
        _tape_entry(1, "2026-10-06T12:00:00Z", "witness", "[dm] to=health\n# hi health\n"))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["wall_live"] == 0

def test_dm_disposition_age_wall_live_missing_wall_is_conservative_stall(tmp_path):
    """A mature open DM whose target wall is missing earns no wall_live credit (conservative)."""
    home = tmp_path / "site"
    from mishe_tauftauf import roles as _roles; _roles.install_defaults(home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "records").mkdir(parents=True, exist_ok=True)
    (home / "walls").mkdir(parents=True, exist_ok=True)
    # DM to health at 12:00; no health.md wall file.
    (home / "chat.log").write_bytes(
        _tape_entry(1, "2026-10-06T12:00:00Z", "witness", "[dm] to=health\n# hi health\n"))
    result = discovery._coord_dm_disposition_age(home, now=_dm_now())
    assert result["state"] == "verified"
    assert result["dms"] == 1
    assert result["open"] == 1
    assert result["stall"] == 1
    assert result["wall_live"] == 0

def test_gate_latency_uses_wall_live_to_avoid_drift(tmp_path, monkeypatch):
    """gate-latency computes effective_stall = stall - wall_live; drift only when effective_stall > 0."""
    from mishe_tauftauf import discovery
    home = tmp_path / "site"
    home.mkdir()
    disposition = {"id": "sense.coord.dm-disposition-age", "state": "verified",
                   "stall": 3, "wall_live": 3, "oldest_open": "health:1h"}
    result = discovery._coord_gate_latency(home, disposition=disposition)
    assert result["state"] == "verified"
    assert result["stall"] == 3
    assert result["wall_live"] == 3
    assert "wall_live=3" in result["sample"]

def test_gate_latency_drifts_when_wall_live_does_not_cover_stall(tmp_path, monkeypatch):
    """gate-latency drifts when stall exceeds wall_live."""
    from mishe_tauftauf import discovery
    home = tmp_path / "site"
    home.mkdir()
    disposition = {"id": "sense.coord.dm-disposition-age", "state": "verified",
                   "stall": 3, "wall_live": 1, "oldest_open": "health:1h"}
    result = discovery._coord_gate_latency(home, disposition=disposition)
    assert result["state"] == "drift"
    assert result["stall"] == 3
    assert result["wall_live"] == 1
    assert "wall_live=1" in result["sample"]

def _fake_cgroup(root, parts, limit):
    """Build a cgroup-v2-shaped directory tree; ``limit`` None writes no memory.max."""
    node = root.joinpath(*parts)
    node.mkdir(parents=True, exist_ok=True)
    if limit is not None:
        (node / "memory.max").write_text(limit + "\n")
    return node


def _proc_cgroup(monkeypatch, path):
    from mishe_tauftauf import proc_table

    monkeypatch.setattr(proc_table, "read_cgroup_path", lambda pid: path)


def test_server_containment_contained_under_plants_with_own_bound(monkeypatch, tmp_path):
    from mishe_tauftauf import proc_table

    base = ("user.slice", "user-1000.slice", "user@1000.service", "mishe.slice",
            "mishe-plants.slice", "mishe-self.service")
    _fake_cgroup(tmp_path, base, "2147483648")
    _proc_cgroup(monkeypatch, "/" + "/".join(base))
    assert proc_table.server_containment("1", cgroup_root=tmp_path) == "contained:mishe-plants.slice"


def test_server_containment_bound_inherited_from_managed_slice(monkeypatch, tmp_path):
    from mishe_tauftauf import proc_table

    base = ("mishe.slice", "mishe-lifeline.slice")
    _fake_cgroup(tmp_path, base, "3221225472")
    child = base + ("life.service",)
    _fake_cgroup(tmp_path, child, None)
    _proc_cgroup(monkeypatch, "/" + "/".join(child))
    assert proc_table.server_containment("1", cgroup_root=tmp_path) == "contained:mishe-lifeline.slice"


def test_server_containment_unbounded_inside_managed_slice(monkeypatch, tmp_path):
    from mishe_tauftauf import proc_table

    base = ("mishe.slice", "mishe-plants.slice", "open.service")
    # Every node from the server up to the managed slice must be read and show "max".
    _fake_cgroup(tmp_path, base, "max")
    _fake_cgroup(tmp_path, base[:2], "max")
    _proc_cgroup(monkeypatch, "/" + "/".join(base))
    assert proc_table.server_containment("1", cgroup_root=tmp_path) == "unbounded:mishe-plants.slice"


def test_server_containment_outside_managed_slices_is_uncontained(monkeypatch, tmp_path):
    from mishe_tauftauf import proc_table

    base = ("user.slice", "session-3.scope")
    _fake_cgroup(tmp_path, base, "1073741824")
    _proc_cgroup(monkeypatch, "/" + "/".join(base))
    result = proc_table.server_containment("1", cgroup_root=tmp_path)
    assert result.startswith("uncontained:")


def test_server_containment_unreadable_cgroup_is_none(monkeypatch, tmp_path):
    from mishe_tauftauf import proc_table

    _proc_cgroup(monkeypatch, None)
    assert proc_table.server_containment("1", cgroup_root=tmp_path) is None




def test_process_row_argv_json_does_not_reach_the_prose_sample() -> None:
    # A spawned daemon's JSON argv once made the notification body structured state,
    # so the post-check refused the scan and the readings producer failed.
    from mishe_tauftauf import post_check

    row = {"pid": 187635, "ppid": 187610, "rate": 1.0, "pcpu": 0.3, "etimes": 2782,
           "args": '/usr/bin/claude daemon run --spawned-by {"label":"claude","cwd":"/x","pid":187610}'}
    text = "Verified readings: sense.proc.top-cpu = " + discovery._row_text(row)
    assert post_check._deterministic(text) == []
    assert '{"label"' in row["args"]


def test_release_the_stable_runtime_pointer_resolves_to_counts_as_referenced(tmp_path):
    sha = "a" * 40
    (tmp_path / "releases" / sha).mkdir(parents=True)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "current").symlink_to(tmp_path / "releases" / sha)
    assert discovery._pointer_release_names(tmp_path) == {sha}
    assert discovery._pointer_release_names(tmp_path / "elsewhere") == set()      # no pointer reads as nothing, never as a release


def _loop_stall_coverage(overrides):
    """Coverage fixture: every role settled unless overridden."""
    def fake(home, role, now):
        base = {"wall_updated": None, "last_yield": "k", "idle_s": 60, "pending": None}
        base.update(overrides.get(role, {}))
        return base
    return fake


_TREADMILL_ROSTER = ("inference-research", "body-research", "docs", "health", "senses",
                    "discover", "genome", "witness", "research-methods", "operator-view")


def _seat_roles(home, *names):
    """Seat roles at this site: a charter is what makes a role declared."""
    (home / "charters").mkdir(parents=True, exist_ok=True)
    for name in names:
        (home / "charters" / f"{name}.md").write_text("charter", encoding="utf-8")
    return home


def test_loop_stall_roles_are_the_seated_roster(tmp_path):
    """The rollup judges the site's own charters, not a fixed name list.

    A hardcoded list named other sites' roles (no charter, no dispatch record
    here), so the rollup read ``unknown`` forever, and missed every role this
    site does seat, so a real stall in one of them was invisible.
    """
    (tmp_path / "charters").mkdir()
    for role in ("senses", "pub", "field-review", "steward"):
        (tmp_path / "charters" / f"{role}.md").write_text("charter", encoding="utf-8")
    roster = discovery.loop_stall_roles(tmp_path)
    assert roster == ["field-review", "pub", "senses", "steward"]
    for not_seated in ("discover", "witness", "research-methods", "body-research", "operator-view"):
        assert not_seated not in roster


def test_loop_stall_rollup_ignores_roles_this_site_does_not_seat(monkeypatch, tmp_path):
    """A role with no charter is not judged, so the rollup is not permanently unknown."""
    _seat_roles(tmp_path, "senses")
    monkeypatch.setattr(discovery, "_mind_role_coverage", _loop_stall_coverage({}))
    result = discovery._mind_loop_stall(tmp_path)
    assert list(result["roles"]) == ["senses"]
    assert result["verdict"] == "clean"
    assert "unknown=" not in result["sample"]


def test_loop_stall_watches_an_open_wake_past_its_bound(monkeypatch, tmp_path):
    """Stale open wake (age beyond the engine bound) reads watch-loop-stall."""
    _seat_roles(tmp_path, "senses", "docs")
    monkeypatch.setattr(discovery, "_mind_role_coverage", _loop_stall_coverage(
        {"senses": {"pending": "wake-stale", "idle_s": int(discovery._loop_stall_bound(tmp_path)) + 1}}))
    result = discovery._mind_loop_stall(tmp_path)
    assert result["id"] == "sense.mind.loop-stall"
    assert result["verdict"] == "watch-loop-stall"
    assert result["roles"]["senses"]["verdict"] == "watch-loop-stall"
    assert "wake-stale" in result["roles"]["senses"]["detail"]
    assert "aged 65 min past 65 min bound" in result["roles"]["senses"]["detail"]
    assert result["roles"]["docs"]["verdict"] == "clean"
    assert "loop-stall=watch-loop-stall" in result["sample"]


def test_loop_stall_bound_tracks_the_engine_hard_cap_not_the_soft_deadline(monkeypatch, tmp_path):
    """A productive wake may run past the 1800 s soft deadline up to the hard cap, so an open
    wake aged beyond the old fixed 1800 s bound is still clean (2026-11-10: senses 3189 s,
    genome 3168 s, pub 3342 s all read watch-loop-stall while producing output)."""
    _seat_roles(tmp_path, "senses")
    assert discovery._loop_stall_bound(tmp_path) > 3200       # the retired 1800 s bound would flag this
    monkeypatch.setattr(discovery, "_mind_role_coverage", _loop_stall_coverage(
        {"senses": {"pending": "wake-productive", "idle_s": 3200}}))
    result = discovery._mind_loop_stall(tmp_path)
    assert result["verdict"] == "clean"
    assert result["roles"]["senses"]["detail"] == "open wake inside bound"
    assert result["validity"]["bound_seconds"] == discovery._loop_stall_bound(tmp_path)


def test_loop_stall_fresh_open_wake_and_settled_roles_are_clean(monkeypatch, tmp_path):
    """Fresh open wake inside the bound, and a settled role with old idle age, are not stalls."""
    _seat_roles(tmp_path, "senses", "docs")
    monkeypatch.setattr(discovery, "_mind_role_coverage", _loop_stall_coverage(
        {"senses": {"pending": "wake-fresh", "idle_s": 30},
         "docs": {"pending": None, "idle_s": 999999}}))
    result = discovery._mind_loop_stall(tmp_path)
    assert result["verdict"] == "clean"
    assert result["roles"]["senses"]["verdict"] == "clean"
    assert result["roles"]["senses"]["detail"] == "open wake inside bound"
    assert result["roles"]["docs"]["verdict"] == "clean"
    assert result["roles"]["docs"]["detail"] == "settled"


def test_loop_stall_missing_record_is_unknown_not_clean(monkeypatch, tmp_path):
    """No dispatch record (idle_s None) stays UNKNOWN for that role and the rollup."""
    _seat_roles(tmp_path, "health")
    monkeypatch.setattr(discovery, "_mind_role_coverage", _loop_stall_coverage(
        {"health": {"pending": None, "idle_s": None, "last_yield": None}}))
    result = discovery._mind_loop_stall(tmp_path)
    assert result["roles"]["health"]["verdict"] == "unknown"
    assert result["verdict"] == "unknown"
    assert "unknown=health" in result["sample"]


def _watch_wait_fixture(monkeypatch, overrides, descendants):
    """Coverage and wake pid fixed per role; descendant walk answered by ``descendants``."""
    monkeypatch.setattr(discovery, "_mind_role_coverage", _loop_stall_coverage(overrides))
    monkeypatch.setattr(discovery, "_open_wake_pid", lambda home, role: 4242 if role == "senses" else None)
    monkeypatch.setattr(discovery, "_open_wait_descendants",
                        lambda pid: descendants if descendants is None else (descendants, 3))


def test_watch_wait_argv_shapes_match_only_waits():
    """CI watches and sleeps match; reads and unbounded sleeps do not."""
    matches = argv_text.is_wait_argv
    assert matches("gh run watch 123456 --exit-status")
    assert matches("gh pr checks 9 --watch")
    assert matches("sleep 150")
    assert not matches("gh run view 123456")
    assert not matches("gh pr checks 9")
    assert not matches("sleep infinity")
    assert not matches("python3 -c 'print(1)'")


def test_watch_wait_past_bound_reads_watch_wait(monkeypatch, tmp_path):
    """An open wake whose CI wait outlived the bound reads watch-wait and names the pid."""
    _seat_roles(tmp_path, "senses", "docs")
    _watch_wait_fixture(monkeypatch,
                        {"senses": {"pending": "wake-x", "idle_s": 900}},
                        [(777, discovery.WATCH_WAIT_BOUND_SECONDS + 5, "gh run watch 1")])
    result = discovery._mind_watch_wait(tmp_path)
    assert result["id"] == "sense.mind.watch-wait"
    assert result["verdict"] == "watch-wait"
    assert result["roles"]["senses"]["verdict"] == "watch-wait"
    assert "pid 777" in result["roles"]["senses"]["detail"]
    assert result["roles"]["docs"]["verdict"] == "clean"
    assert "watch-wait=watch-wait" in result["sample"]


def test_watch_wait_inside_bound_and_no_wait_are_clean(monkeypatch, tmp_path):
    """A fresh wait and an open wake with no wait-shaped child are not watch-waits."""
    _seat_roles(tmp_path, "senses")
    _watch_wait_fixture(monkeypatch,
                        {"senses": {"pending": "wake-y", "idle_s": 10}},
                        [(778, 30, "sleep 30")])
    assert discovery._mind_watch_wait(tmp_path)["roles"]["senses"]["detail"] == "external wait inside bound"
    _watch_wait_fixture(monkeypatch,
                        {"senses": {"pending": "wake-y", "idle_s": 10}}, [])
    result = discovery._mind_watch_wait(tmp_path)
    assert result["verdict"] == "clean"
    assert result["roles"]["senses"]["detail"] == "open wake without external wait"


def test_watch_wait_unreadable_tree_and_missing_record_are_unknown(monkeypatch, tmp_path):
    """A dead or unreadable wake pid and a missing dispatch record stay UNKNOWN, never clean."""
    _seat_roles(tmp_path, "senses", "health")
    _watch_wait_fixture(monkeypatch,
                        {"senses": {"pending": "wake-z", "idle_s": 10},
                         "health": {"pending": None, "idle_s": None, "last_yield": None}},
                        None)
    result = discovery._mind_watch_wait(tmp_path)
    assert result["roles"]["senses"]["verdict"] == "unknown"
    assert result["roles"]["health"]["verdict"] == "unknown"
    assert result["verdict"] == "unknown"
    assert "unknown=health,senses" in result["sample"]


def test_watch_wait_walks_a_live_sleep_child(tmp_path):
    """The real process walk finds a live `sleep` child of this process."""
    import subprocess as _sp
    child = _sp.Popen(["sleep", "30"])
    try:
        walked = discovery._open_wait_descendants(os.getpid())
        assert walked is not None
        waits, _seen = walked
        assert any(pid == child.pid for pid, _etimes, _args in waits)
    finally:
        child.kill()
        child.wait()
    assert discovery._open_wait_descendants(999999999) is None



def _settle_wakes(home, results, base=1796567000.0):
    """Write one settled wake record per result, oldest first (``wakes/*.yield.json``)."""
    wakes = home / "wakes"
    wakes.mkdir(parents=True, exist_ok=True)
    for seq, result in enumerate(results, start=1):
        record = {"key": f"wake-senses-{seq}", "role": "senses", "continue": False,
                  "artifacts": [], "result": result, "settled_at": base + seq * 60.0}
        (wakes / f"wake-senses-{seq}.yield.json").write_text(json.dumps(record), encoding="utf-8")


def test_settle_result_mix_no_wake_records_is_unknown(tmp_path):
    result = discovery._seed_settle_result_mix(tmp_path)
    assert result["id"] == "sense.seed.settle-result-mix"
    assert result["state"] == "unknown"
    assert "unavailable" in result["sample"]


def test_settle_result_mix_unsettled_records_are_unknown_not_verified(tmp_path):
    _settle_wakes(tmp_path, [None])
    result = discovery._seed_settle_result_mix(tmp_path)
    assert result["state"] == "unknown"
    assert "n=0" in result["sample"] and "last_settled=none" in result["sample"]


def test_settle_result_mix_clean_window_is_verified(tmp_path):
    _settle_wakes(tmp_path, ["changed"] * 3)
    result = discovery._seed_settle_result_mix(tmp_path)
    assert result["state"] == "verified"
    assert "changed=3" in result["sample"] and "blocked=0" in result["sample"]


def test_settle_result_mix_blocked_drifts_and_counts_since_last(tmp_path):
    _settle_wakes(tmp_path, ["blocked", "verified", "changed"])
    result = discovery._seed_settle_result_mix(tmp_path)
    assert result["state"] == "drift"
    assert "blocked=1" in result["sample"] and "incidents=1" in result["sample"]
    assert "since_last=2" in result["sample"]


def test_settle_result_mix_sample_names_last_blocked_and_last_settled(tmp_path):
    _settle_wakes(tmp_path, ["blocked", "verified"])
    result = discovery._seed_settle_result_mix(tmp_path)
    assert result["state"] == "drift"
    assert "last_blocked=none" not in result["sample"]
    assert re.search(r"last_blocked=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", result["sample"])
    assert re.search(r"last_settled=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", result["sample"])


def test_settle_result_mix_sample_reports_none_when_no_blocked(tmp_path):
    _settle_wakes(tmp_path, ["changed"])
    result = discovery._seed_settle_result_mix(tmp_path)
    assert result["state"] == "verified"
    assert "last_blocked=none" in result["sample"]


def test_settle_result_mix_window_is_trailing(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "SETTLE_RESULT_WINDOW", 2)
    _settle_wakes(tmp_path, ["blocked", "verified", "verified"])
    result = discovery._seed_settle_result_mix(tmp_path)
    assert result["state"] == "verified"
    assert result["window"] == 2
    assert "since_last=2" in result["sample"]


def test_loaded_site_units_skips_templates_notfound_and_keeps_timer_idle_producers(monkeypatch) -> None:
    from mishe_tauftauf import discovery
    import subprocess as sp

    listing = ("mishe-producer-readings.service  loaded    active waiting\n"
               "mishe-wake@genome.service        loaded    active running\n"
               "mishe-cleaner-recovered.service  not-found inactive dead\n"
               "● mishe-failed@mishe-doctor.service.service not-found inactive dead\n"
               "mishe-containment.service        loaded    inactive dead\n"
               "other.service                    loaded    active running\n")
    monkeypatch.setattr(discovery.subprocess, "run",
                        lambda *a, **k: sp.CompletedProcess(a, 0, stdout=listing, stderr=""))
    units, failure = discovery._loaded_site_units()
    assert failure is None
    assert units == ["mishe-producer-readings.service", "mishe-containment.service"]


def test_role_coverage_reads_no_tape_entry(monkeypatch, tmp_path):
    """The coverage reading must not consume the tape.

    It used to take the whole tape's entries as an argument it never read, so
    every caller paid a full verified read of a 214 MB tape for nothing. The
    argument is gone; this test fails if a tape read comes back.
    """
    from mishe_tauftauf import discovery

    class ExplodingTape:
        def __init__(self, home):
            self.home = home

        def entries(self, *args, **kwargs):
            raise AssertionError("the coverage reading must not read the tape")

    monkeypatch.setattr(discovery, "Feed", ExplodingTape)
    coverage = discovery._mind_role_coverage(tmp_path, "senses",
                                              datetime.now(timezone.utc))
    assert set(coverage) == {"wall_updated", "last_yield", "idle_s", "pending"}


def test_treadmill_reads_no_tape_entry(monkeypatch, tmp_path):
    """The treadmill reading must not read the tape.

    Its verdict comes from the commit stream and the dispatch records, never
    from tape entries, so the whole-tape read it used to make was pure cost.
    """
    _seat_roles(tmp_path, *_TREADMILL_ROSTER)
    from mishe_tauftauf import discovery

    class ExplodingTape:
        def __init__(self, home):
            self.home = home

        def entries(self, *args, **kwargs):
            raise AssertionError("the treadmill reading must not read the tape")

    class Head:
        returncode = 0
        stdout = "abc123\n"

    monkeypatch.setattr(discovery, "Feed", ExplodingTape)
    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **kw: Head())
    monkeypatch.setattr(discovery, "_treadmill_commits",
                        lambda checkout, role, limit=60: [])
    result = discovery._mind_treadmill(tmp_path)
    assert result["id"] == "sense.mind.treadmill"
    assert result["state"] == "verified"


def test_loop_stall_reads_no_tape_entry(monkeypatch, tmp_path):
    """The loop-stall reading must not read the tape."""
    from mishe_tauftauf import discovery

    class ExplodingTape:
        def __init__(self, home):
            self.home = home

        def entries(self, *args, **kwargs):
            raise AssertionError("the loop-stall reading must not read the tape")

    monkeypatch.setattr(discovery, "Feed", ExplodingTape)
    result = discovery._mind_loop_stall(tmp_path)
    assert result["id"] == "sense.mind.loop-stall"


def test_watch_wait_reads_no_tape_entry(monkeypatch, tmp_path):
    """The watch-wait reading must not read the tape."""
    from mishe_tauftauf import discovery

    class ExplodingTape:
        def __init__(self, home):
            self.home = home

        def entries(self, *args, **kwargs):
            raise AssertionError("the watch-wait reading must not read the tape")

    monkeypatch.setattr(discovery, "Feed", ExplodingTape)
    result = discovery._mind_watch_wait(tmp_path)
    assert result["id"] == "sense.mind.watch-wait"


def test_scan_marks_attempt_failed_when_its_stack_dump_cannot_open(tmp_path: Path) -> None:
    # The dump directory sits under signals/; a regular file there makes its setup raise OSError.
    (tmp_path / "signals").write_text("not a directory", encoding="utf-8")
    with pytest.raises(OSError):
        scan(tmp_path)
    attempt = discovery.scan_attempt(tmp_path)
    assert attempt["status"] == "failed"
    assert attempt["stage"] == "acquisition"


def test_a_scan_killed_inside_sample_keeps_the_sub_stage_trace(tmp_path: Path) -> None:
    """A scan that dies inside ``sample()`` leaves a retained trace naming the sub-stage it reached.

    The trace is the only evidence of where a timed-out scan sits. Before this it stopped at
    ``sample:start``, so a stall in any of the long whole-tape/whole-store traversals read the same.
    """
    home = tmp_path / "site"

    def boom(_home, trace=None):
        raise RuntimeError("stall")

    with patch("mishe_tauftauf.discovery._scan_tape_readings", side_effect=boom):
        with pytest.raises(RuntimeError):
            scan(home)

    traces = list((home / "signals").glob("readings-scan-trace-*.txt"))
    assert len(traces) == 1
    events = [line.split(" ", 2)[2].split(" | ")[0] for line in traces[0].read_text().splitlines()]
    assert events[0] == "enter"
    assert "sample:start" in events
    assert "stage:snapshot:start" in events
    assert any(event.startswith("failed RuntimeError") for event in events)


def test_release_tree_walk_stops_past_ceiling(tmp_path, monkeypatch):
    root = tmp_path / "releases"
    for i in range(20):
        (root / f"w{i}").mkdir(parents=True)
        (root / f"w{i}" / "blob").write_bytes(b"x" * 100)
    visited = []
    original_lstat = os.lstat

    def counting_lstat(path, *args, **kwargs):
        visited.append(str(path))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", counting_lstat)
    total = discovery._release_tree_bytes(root, ceiling=250)
    assert total is not None and total > 250
    blobs = [p for p in visited if p.endswith("blob")]
    assert 0 < len(blobs) < 20


def test_release_tree_walk_entry_cap_routes_unknown(tmp_path):
    root = tmp_path / "releases"
    for i in range(5):
        (root / f"w{i}").mkdir(parents=True)
        (root / f"w{i}" / "blob").write_bytes(b"x")
    # 6 directories (root + 5 children) and 5 files are visited: 11 entries.
    assert discovery._release_tree_bytes(root, max_entries=10) is None
    assert discovery._release_tree_bytes(root, max_entries=11) == 5


def test_release_tree_directory_only_forest_hits_entry_cap(tmp_path):
    root = tmp_path / "releases"
    for i in range(50):
        (root / f"d{i}").mkdir(parents=True)
    assert discovery._release_tree_bytes(root, max_entries=20) is None
    assert discovery._release_tree_bytes(root, max_entries=200) == 0

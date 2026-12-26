"""Containment trips and unstarted guard io-probe timeouts are named, not only footnoted."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "containment_trips", Path(__file__).parent.parent / "checks" / "containment-trips.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 10_000.0


def io(seconds=5.0, timed_out=True, stderr="", mem=None, io_psi=None):
    observation = {"probes": {"io": {"seconds": seconds, "timed_out": timed_out, "stderr": stderr}}}
    if mem is not None:
        observation["memory_pressure"] = mem
    if io_psi is not None:
        observation["io_pressure"] = io_psi
    return observation


def pressure(at=NOW - 60, **kw):
    return {"kind": "pressure", "at": at, "reason": "pressure warning", "io_timed_out": True,
            "io_started": False, "io_seconds": 5.0, "mem_pressure": None, "io_pressure": None, **kw}


def trip(at=NOW - 60, **kw):
    return {"kind": "trip", "at": at, "reason": "host filesystem probe unavailable",
            "io_timed_out": True, "io_started": False, "io_seconds": 5.0,
            "mem_pressure": None, "io_pressure": None, **kw}


def test_unstarted_trip_is_red_and_names_time_reason_and_pressures():
    code, lines = mod.evaluate([trip(at=NOW - 60, mem_pressure=25.87, io_pressure=0.0)], NOW)
    assert code == 2
    assert "1 containment trip(s) in 24 h" in lines[0]
    assert "host filesystem probe unavailable" in lines[0]
    assert "unstarted (no phase=start)" in lines[0]
    assert "mem_psi 25.87" in lines[0]


def test_trip_with_started_probe_is_still_red():
    code, lines = mod.evaluate([trip(**{"io_started": True, "io_seconds": 5.2})], NOW)
    assert code == 2
    assert "1 containment trip(s) in 24 h" in lines[0]
    assert "started" in lines[0]


def test_trip_without_io_probe_is_still_red():
    row = trip(**{"io_timed_out": False, "io_started": False, "io_seconds": None})
    row["reason"] = "external sentinel missing/stale/failed"
    code, lines = mod.evaluate([row], NOW)
    assert code == 2
    assert "external sentinel missing/stale/failed" in lines[0]


def test_intentional_rearm_latch_is_left_to_boot_admission():
    # Sentinels latch this on every start; boot-admission reads the latch.
    row = trip(**{"io_timed_out": False, "io_started": False, "io_seconds": None})
    row["reason"] = "sentinel started/restarted: explicit rearm required"
    code, lines = mod.evaluate([row], NOW)
    assert code == 0


def test_pressure_receipt_with_unstarted_probe_is_red_without_a_trip():
    # 2026-12-26 01:52:59Z: pressure receipt only, io timed out with empty stderr.
    code, lines = mod.evaluate([pressure(at=NOW - 120)], NOW)
    assert code == 2
    assert "unstarted io-probe timeout receipt(s)" in lines[0]
    assert "1 containment trip(s)" not in lines[0]


def test_started_probe_stall_is_left_to_vartmp_signal():
    # The pressure warning for a real /var/tmp stall belongs to vartmp-fs-stall.
    code, lines = mod.evaluate([pressure(**{"io_started": True})], NOW)
    assert code == 0
    assert "no containment trip or unstarted io-probe timeout" in lines[0]


def test_old_trip_ages_out_after_a_full_day():
    code, lines = mod.evaluate([trip(at=NOW - 86401)], NOW)
    assert code == 0


def test_future_stamp_is_ignored():
    code, lines = mod.evaluate([trip(at=NOW + 60)], NOW)
    assert code == 0


def test_missing_or_unparseable_state_is_unknown(tmp_path):
    assert mod.load_state(tmp_path / "absent")[1] is not None
    (tmp_path / "pressure-1.json").write_text("{not json")
    (tmp_path / "tripped-1.json").write_text("[]")
    rows, error = mod.load_state(tmp_path)
    assert rows == [] and error is not None


def test_load_state_classifies_receipts_from_filenames(tmp_path):
    (tmp_path / "pressure-1.json").write_text(json.dumps(
        {"at": NOW - 60, "observation": io(stderr="")}))
    (tmp_path / "tripped-2.json").write_text(json.dumps(
        {"at": NOW - 60, "reason": "host filesystem probe unavailable",
         "observation": io(stderr="phase=start\n")}))
    (tmp_path / "tripped-3.json").write_text(json.dumps(
        {"at": NOW - 60, "observation": io(stderr="phase=start\nphase=opened\n")}))
    rows, error = mod.load_state(tmp_path)
    assert error is None
    kinds = sorted(r["kind"] for r in rows)
    assert kinds == ["pressure", "trip", "trip"]
    assert sum(1 for r in rows if not r["io_started"]) == 1


def test_state_with_only_other_files_is_unknown(tmp_path):
    (tmp_path / "cpu-throttle-1.json").write_text(json.dumps({"at": NOW, "reason": "x"}))
    rows, error = mod.load_state(tmp_path)
    assert rows == [] and error is not None

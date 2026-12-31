"""The yield probe reports a ratio only from real runs, and UNKNOWN otherwise.

The tool's whole claim is that a ratio exists only when there is evidence behind it, so the
assertions here are about that contract: a stored run with both artifacts gives a ratio, a
missing file or a one-artifact run gives UNKNOWN, and a measured run never reports energy
unless the RAPL counter was readable.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("yield_probe", ROOT / "tools" / "yield_probe.py")
yp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(yp)


def _record(leaky: float, control: float, energy=None) -> dict:
    return {"t": 1.0, "work": 10, "runs": 3, "load1": 1.0, "rows": [
        {"artifact": "leaky", "bytes": 100, "cpu_s_median": leaky, "cpu_s_min": leaky, "cpu_s_max": leaky,
         "rss_mb_median": 1.0, "energy_uj_median": energy},
        {"artifact": "control", "bytes": 100, "cpu_s_median": control, "cpu_s_min": control, "cpu_s_max": control,
         "rss_mb_median": 1.0, "energy_uj_median": energy},
    ]}


def test_report_missing_runs_is_unknown(tmp_path):
    verdict = yp.report(tmp_path)
    assert verdict["status"] == "UNKNOWN"
    assert "no runs" in verdict["why"]


def test_report_ratio_from_both_artifacts(tmp_path):
    (tmp_path / yp.RUNS_FILE).write_text(json.dumps(_record(0.030, 0.020)) + "\n")
    verdict = yp.report(tmp_path)
    assert verdict["status"] == "OK"
    assert verdict["waste_ratio"] == pytest.approx(1.5)
    assert verdict["energy"] == "unknown"


def test_report_one_artifact_is_unknown(tmp_path):
    record = _record(0.030, 0.020)
    record["rows"] = record["rows"][:1]
    (tmp_path / yp.RUNS_FILE).write_text(json.dumps(record) + "\n")
    assert yp.report(tmp_path)["status"] == "UNKNOWN"


def test_report_zero_control_is_unknown(tmp_path):
    (tmp_path / yp.RUNS_FILE).write_text(json.dumps(_record(0.030, 0.0)) + "\n")
    verdict = yp.report(tmp_path)
    assert verdict["status"] == "UNKNOWN"
    assert "zero" in verdict["why"]


def test_report_uses_newest_record_and_names_measured_energy(tmp_path):
    lines = [json.dumps(_record(0.030, 0.020)), json.dumps(_record(0.040, 0.010, energy=500.0))]
    (tmp_path / yp.RUNS_FILE).write_text("\n".join(lines) + "\n")
    verdict = yp.report(tmp_path)
    assert verdict["waste_ratio"] == pytest.approx(4.0)
    assert verdict["energy"] == "measured"


@pytest.mark.skipif(shutil.which("gcc") is None, reason="gcc needed for a real run")
def test_run_measures_both_artifacts(tmp_path):
    record = yp.run(tmp_path, runs=3, work=1_000_000)
    assert [row["artifact"] for row in record["rows"]] == ["leaky", "control"]
    for row in record["rows"]:
        assert row["cpu_s_median"] > 0
        assert row["bytes"] > 0
    assert yp.report(tmp_path)["status"] == "OK"

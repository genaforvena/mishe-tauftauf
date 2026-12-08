"""Tests for checks/failed-unit-residue.py: failed user units older than the bound are RED."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "failed-unit-residue.py"


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location("failed_unit_residue", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_run(listing: str, stamps: dict[str, str], returncode: int = 0):
    def run(args):
        if "list-units" in args:
            return subprocess.CompletedProcess(args, returncode, stdout=listing, stderr="")
        unit = args[3]
        return subprocess.CompletedProcess(args, 0, stdout=stamps.get(unit, ""), stderr="")
    return run


def test_old_residue_is_red_and_names_the_unit(check):
    listing = "mishe-failed@mishe-producer-x.service.service loaded failed failed Failure report\n"
    run = fake_run(listing, {"mishe-failed@mishe-producer-x.service.service": str(1000 * 1_000_000)})
    code, line = check.sample(run, uptime=1000 + 7200, max_age=3600)
    assert code == 2
    assert "mishe-failed@mishe-producer-x.service.service" in line
    assert "120 min" in line


def test_recent_failure_is_green(check):
    listing = "mishe-producer-y.service loaded failed failed Producer\n"
    run = fake_run(listing, {"mishe-producer-y.service": str(9000 * 1_000_000)})
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 0
    assert line.startswith("GREEN")


def test_no_failed_units_is_green(check):
    code, line = check.sample(fake_run("", {}), uptime=500.0, max_age=3600)
    assert code == 0
    assert "no failed user unit" in line


def test_unreadable_systemctl_is_unknown_not_green(check):
    code, line = check.sample(fake_run("", {}, returncode=1), uptime=500.0, max_age=3600)
    assert code == 3
    assert line.startswith("UNKNOWN")


def test_missing_timestamp_is_unknown_not_green(check):
    listing = "mishe-producer-z.service loaded failed failed Producer\n"
    code, line = check.sample(fake_run(listing, {}), uptime=5000.0, max_age=3600)
    assert code == 3
    assert "mishe-producer-z.service" in line


def test_unreadable_uptime_is_unknown(check):
    code, line = check.sample(fake_run("", {}), uptime=None, max_age=3600)
    assert code == 3
    assert line.startswith("UNKNOWN")

"""The containment guard's /var/tmp fsync failure is independently observable."""
from __future__ import annotations

import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "vartmp_fs_stall", Path(__file__).parent.parent / "checks" / "vartmp-fs-stall.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 10_000.0


def row(at=NOW - 1, event="minute", total=0.0, **kw):
    return {"dir": "vartmp", "at": at, "event": event, "total": total, **kw}


def test_guard_timeout_shape_stays_red_for_24_hours():
    code, lines = mod.evaluate([row(), row(at=NOW - 60, event="slow", total=6.33, fsync=6.04)], NOW)
    assert code == 2
    assert "1 /var/tmp stall episode" in lines[0]
    assert "worst total 6.33s, worst fsync 6.04s" in lines[0]


def test_no_stall_is_ok_only_with_fresh_probe():
    assert mod.evaluate([row()], NOW)[0] == 0
    assert mod.evaluate([row(at=NOW - 301)], NOW)[0] == 3


def test_old_stall_ages_out_after_a_full_day_of_observed_samples():
    code, lines = mod.evaluate([row(), row(at=NOW - 86401, event="slow", total=6.33, fsync=6.04)], NOW)
    assert code == 0 and "no fsync-path stall" in lines[0]


def test_missing_probe_history_is_unknown():
    assert mod.evaluate([], NOW)[0] == 3

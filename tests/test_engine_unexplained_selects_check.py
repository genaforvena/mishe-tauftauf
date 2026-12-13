"""Controlled-failure tests for checks/engine-unexplained-selects.py.

The invariant: an expired open select with no later wake row (a wake that died with
no outcome) is RED; explained or still-live selects are GREEN; unreadable ledger or
routes is UNKNOWN, never GREEN. Mirrors the 2026-12-13 live shape: 96 of 100 expired
selects had no later row, invisible to every outcome-keyed detector.
"""
import importlib.util
import json
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "engine-unexplained-selects.py"
spec = importlib.util.spec_from_file_location("engine_unexplained_selects_check", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = 1797149998.0  # 2026-12-13T08:19:58Z


def _site(tmp_path, rows, horizon=3600):
    engine = tmp_path / "engine"
    engine.mkdir(parents=True)
    (engine / "routes.json").write_text(json.dumps({"hard_timeout_s": horizon}))
    (engine / "routing-ledger.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows))
    return tmp_path


def _select(wake, at, key="omp:a:-", role="pub", ceiling=None):
    row = {"at": at, "event": "select", "key": key, "wake": wake, "role": role}
    if ceiling is not None:
        row["ceiling_s"] = ceiling
    return row


def test_expired_select_with_no_later_row_is_red(tmp_path):
    rows = [_select("dead", "2026-12-13T06:00:00Z")]
    code, line = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 2 and "RED" in line and "dead" in line


def test_explained_selects_are_green(tmp_path):
    rows = [
        _select("retried", "2026-12-13T06:00:00Z"),
        _select("retried", "2026-12-13T06:10:00Z", key="omp:b:-"),
        {"at": "2026-12-13T06:15:00Z", "event": "outcome", "key": "omp:b:-",
         "wake": "retried", "role": "pub"},
        _select("late", "2026-12-13T06:00:00Z", role="health"),
        {"at": "2026-12-13T06:20:00Z", "event": "outcome", "key": "omp:a:-",
         "wake": "late", "role": "health"},
        _select("closed", "2026-12-13T06:00:00Z", role="docs"),
        {"at": "2026-12-13T06:05:00Z", "event": "outcome", "key": "omp:a:-",
         "wake": "closed", "role": "docs"},
    ]
    code, _ = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 0


def test_still_live_select_is_green(tmp_path):
    rows = [_select("live", "2026-12-13T08:10:00Z")]
    code, _ = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 0


def test_own_ceiling_bounds_expiry(tmp_path):
    # A 100 s ceiling select from 06:00 is long expired at NOW; a 10000 s one is not.
    rows = [_select("short", "2026-12-13T06:00:00Z", ceiling=100),
            _select("long", "2026-12-13T06:00:00Z", key="omp:c:-", ceiling=10000)]
    code, line = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 2 and "short" in line and "long" not in line.split(":", 3)[-1]


def test_missing_ledger_is_unknown(tmp_path):
    home = _site(tmp_path, [])
    (home / "engine" / "routing-ledger.jsonl").unlink()
    code, line = check.evaluate(home, NOW)
    assert code == 3 and "ledger unreadable" in line


def test_missing_routes_is_unknown_not_green(tmp_path):
    home = _site(tmp_path, [_select("dead", "2026-12-13T06:00:00Z")])
    (home / "engine" / "routes.json").unlink()
    code, line = check.evaluate(home, NOW)
    assert code == 3 and "routes unreadable" in line

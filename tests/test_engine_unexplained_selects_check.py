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


def _tripped(state, at, reason="host filesystem probe unavailable"):
    state.mkdir(parents=True, exist_ok=True)
    (state / f"tripped-{int(at * 1e9)}.json").write_text(
        json.dumps({"at": at, "reason": reason, "observation": {}}))


def test_select_covered_by_a_trip_is_green_and_named(tmp_path):
    # 2026-12-13 live shape: the 02:05:21Z trip killed wakes whose selects opened
    # 01:51:55-02:00:07Z. The select opens at 02:00:07, so a trip at 02:05:21 is
    # inside its bound (horizon 3600 + grace) and explains it: the wake was killed
    # and could write no outcome row, so it is not an unexplained death.
    trip_at = 1797127521.2
    state = tmp_path / "containment"
    _tripped(state, trip_at)
    rows = [_select("killed", "2026-12-13T02:00:07Z")]
    code, line = check.evaluate(_site(tmp_path / "site", rows), trip_at + 4000,
                               containment_state=state)
    assert code == 0 and "GREEN" in line
    assert "1 explained by a containment trip" in line
    assert "killed by trip 2026-12-13T02:05:21Z" in line


def test_trip_explains_only_the_selects_it_covers(tmp_path):
    # One select inside the trip's window is explained; another opened after the
    # trip is not, so the signal stays RED and names only the latter.
    trip_at = 1797127521.2
    state = tmp_path / "containment"
    _tripped(state, trip_at)
    rows = [
        _select("killed", "2026-12-13T02:00:07Z"),
        _select("after", "2026-12-13T03:30:00Z"),
    ]
    code, line = check.evaluate(_site(tmp_path / "site", rows), NOW,
                               containment_state=state)
    assert code == 2 and "after" in line and "killed by trip" not in line


def test_trip_outside_the_select_window_is_not_named(tmp_path):
    state = tmp_path / "containment"
    _tripped(state, NOW - 60)  # a trip long after the 06:00 select's bound expired
    rows = [_select("unexplained", "2026-12-13T06:00:00Z", ceiling=100)]
    code, line = check.evaluate(_site(tmp_path / "site", rows), NOW,
                               containment_state=state)
    assert code == 2 and "unexplained" in line and "containment trip" not in line


def test_missing_containment_state_still_reports_red(tmp_path):
    rows = [_select("dead", "2026-12-13T06:00:00Z")]
    code, line = check.evaluate(_site(tmp_path / "site", rows), NOW,
                               containment_state=tmp_path / "absent")
    assert code == 2 and "dead" in line and "containment trip" not in line


def test_malformed_trip_record_is_skipped_not_guessed(tmp_path):
    state = tmp_path / "containment"
    state.mkdir()
    (state / "tripped-bad.json").write_text("{not json")
    rows = [_select("dead", "2026-12-13T06:00:00Z")]
    code, line = check.evaluate(_site(tmp_path / "site", rows), NOW,
                               containment_state=state)
    assert code == 2 and "dead" in line and "containment trip" not in line

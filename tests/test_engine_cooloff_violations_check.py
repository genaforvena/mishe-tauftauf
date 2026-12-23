"""Controlled-failure tests for checks/engine-cooloff-violations.py.

The invariant: a select of a candidate inside a cool-off its own scope covers is
RED; a role-only cool-off does not block another role; an expired window is GREEN;
unreadable ledger is UNKNOWN, never GREEN.
"""
import importlib.util
import json
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "engine-cooloff-violations.py"
spec = importlib.util.spec_from_file_location("engine_cooloff_violations_check", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = 1797901746.0


def _site(tmp_path, rows):
    engine = tmp_path / "engine"
    engine.mkdir(parents=True)
    (engine / "routing-ledger.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows))
    return tmp_path


def _cool(at="2026-12-22T01:00:00Z", key="omp:a:-", role="docs", scope="role", off=1800):
    return {"at": at, "event": "fallback", "key": key, "role": role,
            "scope": scope, "cool_off_s": off, "wake": "w1"}


def _select(at="2026-12-22T01:10:00Z", key="omp:a:-", role="docs"):
    return {"at": at, "event": "select", "key": key, "role": role, "wake": "w2"}


def test_select_inside_role_cooloff_same_role_is_red(tmp_path):
    rows = [_cool(), _select()]
    code, line = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 2 and "RED" in line and "docs" in line and "omp:a:-" in line


def test_role_cooloff_does_not_block_another_role(tmp_path):
    rows = [_cool(role="docs"), _select(role="health")]
    code, _ = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 0


def test_account_and_all_cooloffs_block_every_role(tmp_path):
    for scope in ("account", "all"):
        home = tmp_path / scope
        rows = [_cool(scope=scope, role="docs"), _select(role="health")]
        code, line = check.evaluate(_site(home, rows), NOW)
        assert code == 2, scope


def test_select_after_cooloff_end_is_green(tmp_path):
    rows = [_cool(off=600), _select(at="2026-12-22T01:10:00Z")]
    code, _ = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 0


def test_select_in_cooloff_start_second_after_row_is_red(tmp_path):
    rows = [_cool(at="2026-12-22T01:00:00Z"), _select(at="2026-12-22T01:00:00Z")]
    code, line = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 2 and "RED" in line


def test_select_in_cooloff_start_second_before_row_is_green(tmp_path):
    rows = [_select(at="2026-12-22T01:00:00Z"), _cool(at="2026-12-22T01:00:00Z")]
    code, _ = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 0


def test_select_at_cooloff_end_exact_second_is_green(tmp_path):
    rows = [_cool(off=600), _select(at="2026-12-22T01:10:00Z")]
    code, _ = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 0


def test_outcome_cooloff_is_detected(tmp_path):
    rows = [_cool(scope="all"), {"at": "2026-12-22T01:00:00Z", "event": "outcome",
                                 "key": "omp:a:-", "role": "docs", "scope": "all",
                                 "cool_off_s": 1800, "outcome": "timeout", "wake": "w1"},
            _select(role="health")]
    code, _ = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 2


def test_shorter_later_cooloff_does_not_hide_the_longer_window(tmp_path):
    # Two overlapping cool-off rows of the same candidate cover one select: it is one
    # violation, reported once with the longer window, not one per row.
    long_row = _cool(scope="account", off=1677)
    short_row = _cool(at="2026-12-22T01:00:01Z", scope="account", off=1317)
    rows = [long_row, short_row, _select(at="2026-12-22T01:25:00Z", role="health")]
    code, line = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 2 and line.count("health selected") == 1


def test_missing_ledger_is_unknown(tmp_path):
    home = _site(tmp_path, [])
    (home / "engine" / "routing-ledger.jsonl").unlink()
    code, line = check.evaluate(home, NOW)
    assert code == 3 and "UNKNOWN" in line


def test_malformed_cooloff_is_not_a_claim(tmp_path):
    rows = [{**_cool(), "cool_off_s": "1800"}, {**_cool(), "scope": "none"}, _select()]
    code, _ = check.evaluate(_site(tmp_path, rows), NOW)
    assert code == 0


def test_cooled_key_select_inside_shared_cooloff_is_red(tmp_path):
    # A provider-evidence cool-off names the candidate it measured in cooled_key
    # while the row's own key is the candidate that failed; a select of either
    # is inside the window.
    row = {**_cool(scope="all", key="omp:b:-"), "cooled_key": "omp:a:-"}
    code, line = check.evaluate(_site(tmp_path, [row, _select(role="health")]), NOW)
    assert code == 2 and "omp:a:-" in line


def test_day_long_cooloff_row_older_than_the_tail_still_covers_its_select(tmp_path):
    # A persisted window lasts up to a day while 2,000 rows cover hours: the cool-off
    # row leaves the tail but its select stays in it. The select must still be RED,
    # and a select that already left the tail stays out of the observation window.
    cool = _cool(at="2026-12-21T00:00:00Z", scope="account", off=86400)
    disposed = _select(at="2026-12-21T00:05:00Z")
    filler = [{"at": f"2026-12-21T01:{i // 60:02d}:{i % 60:02d}Z", "event": "none"}
              for i in range(2000)]
    inside = _select(at="2026-12-21T12:00:00Z", role="health")
    code, line = check.evaluate(_site(tmp_path, [cool, disposed, *filler, inside]), NOW)
    assert code == 2 and "2026-12-21T12:00:00Z health selected" in line
    assert "2026-12-21T00:05:00Z" not in line


def test_lookback_follows_a_raised_router_cooloff_ceiling(tmp_path, monkeypatch):
    # The detector reads cool-off rows back by the router's MAX_QUOTA_COOL_OFF_S. If the
    # router raises that ceiling, the detector must read further back or a valid long
    # window silently leaves its observation and the check turns GREEN. Fillers push
    # the cool-off row more than one 64 KiB read block behind the cutoff so a fixed
    # 24 h lookback really drops it instead of only being conservative by a block.
    import sys
    from datetime import datetime, timedelta, timezone
    sys.path.insert(0, str(CHECK.resolve().parents[1] / "src"))
    from mishe_tauftauf import engine_router
    monkeypatch.setattr(engine_router, "MAX_QUOTA_COOL_OFF_S", 48 * 3600)
    cool = _cool(at="2026-12-20T00:00:00Z", scope="account", off=36 * 3600)
    start = datetime(2026, 12, 20, 0, 1, tzinfo=timezone.utc)
    filler = [{"at": (start + timedelta(seconds=3 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "event": "none", "key": "filler", "role": "none", "wake": "w"}
              for i in range(2000)]
    select = _select(at="2026-12-21T06:00:00Z", role="health")
    code, line = check.evaluate(_site(tmp_path, [cool, *filler, select]), NOW)
    assert code == 2 and "2026-12-21T06:00:00Z health selected" in line


def test_select_outside_a_day_long_cooloff_is_green(tmp_path):
    cool = _cool(at="2026-12-20T00:00:00Z", scope="account", off=86400)
    filler = [{"at": f"2026-12-20T02:{i // 60:02d}:{i % 60:02d}Z", "event": "none"}
              for i in range(2000)]
    code, _ = check.evaluate(_site(tmp_path, [cool, *filler, _select(at="2026-12-21T05:00:00Z")]), NOW)
    assert code == 0


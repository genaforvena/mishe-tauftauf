"""Controlled-failure tests for checks/engine-select-ceiling.py.

The invariant: a select on a candidate whose cap sits below the soft deadline stamps the
deadline (the cut the run can reach), not the raw cap. Only cap-below-deadline rows written
since the stamp fix was first delivered discriminate; rows from before an unrelated later
pin still count (2026-12-14 regression); everything else is UNKNOWN, never GREEN.
"""
import importlib.util
import json
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "engine-select-ceiling.py"
spec = importlib.util.spec_from_file_location("engine_select_ceiling_check", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

SOFT = 1800.0
# Real delivered shas: the probe asks git which deliveries descend from the stamp fix
# (f6ded5719), so fixtures must name commits that exist in this repo's history.
FIX_DELIVERY_SHA = "1350fbab898cf859f4ce89a9d8fb5d629d6fa7ee"  # first fix-containing delivery
FIX_DELIVERED_AT = 1797148415.0  # 2026-12-13T07:53:35Z
PRE_FIX_DELIVERY_SHA = "642d33e017eeab8b7696b81e38f364353f62b919"  # delivered before the fix
PRE_FIX_DELIVERED_AT = 1797144138.0  # 2026-12-13T06:42:18Z
AFTER = "2026-12-13T08:30:00Z"
BEFORE = "2026-12-13T06:43:31Z"

NOVICE_CAND = {"engine": "omp", "model": "opencode-go/subq-savant-1.4-free", "account": None,
               "hard_timeout_s": 1500}
OPERATOR_CAND = dict(NOVICE_CAND, hard_timeout_s=2100)
KEY = "omp:opencode-go/subq-savant-1.4-free:-"
LIVE_CAND = {"engine": "omp", "model": "opencode-go/live-free", "account": None,
             "hard_timeout_s": 1500}
LIVE_KEY = "omp:opencode-go/live-free:-"

def _site(tmp_path, rows, deliveries=((FIX_DELIVERY_SHA, FIX_DELIVERED_AT),), retired=()):
    engine = tmp_path / "engine"
    engine.mkdir(parents=True)
    (engine / "routes.json").write_text(json.dumps(
        {"hard_timeout_s": 4200, "retired": list(retired),
         "roles": {"novice": [NOVICE_CAND, LIVE_CAND], "operator": [OPERATOR_CAND]}}))
    (engine / "routing-ledger.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows))
    releases = tmp_path / "work" / "releases"
    releases.mkdir(parents=True)
    for index, (sha, at) in enumerate(deliveries):
        (releases / f"r{index}.json").write_text(json.dumps(
            {"sha": sha, "phase": "delivered", "delivered_at": at}))
    return tmp_path


def _select(role, at, ceiling):
    return {"at": at, "event": "select", "role": role, "key": KEY, "ceiling_s": ceiling}


def test_correct_discriminating_stamp_is_green(tmp_path):
    code, line = check.evaluate(_site(tmp_path, [_select("novice", AFTER, 1800.0)]), SOFT)
    assert code == 0 and "GREEN" in line


def test_old_formula_stamp_is_red(tmp_path):
    """1500.0 on the 1500 s novice route is the pre-fix stamp: the running code is stale."""
    code, line = check.evaluate(_site(tmp_path, [_select("novice", AFTER, 1500.0)]), SOFT)
    assert code == 2 and "RED" in line and "1500" in line


def test_stamp_matching_neither_formula_is_drift_unknown_not_red(tmp_path):
    """A row records no cap, so a routes edit since it can move the expected stamp. 2100.0 is
    neither today's delivered 1800 nor the old 1500: it was correct under an older 2100 cap, and
    RED would falsely claim the running code is stale (minimax cap cut, 2026-12-14)."""
    code, line = check.evaluate(_site(tmp_path, [_select("novice", AFTER, 2100.0)]), SOFT)
    assert code == 3 and "drift" in line and "2100" in line


def test_no_discriminating_row_is_unknown_not_green(tmp_path):
    code, line = check.evaluate(_site(tmp_path, []), SOFT)
    assert code == 3 and "no discriminating select" in line


def test_pre_era_row_does_not_judge(tmp_path):
    """A bad stamp written before the stamp fix delivered belongs to pre-fix code."""
    code, _ = check.evaluate(_site(tmp_path, [_select("novice", BEFORE, 1500.0)]), SOFT)
    assert code == 3


def test_ledger_read_stops_at_the_era_window(tmp_path, monkeypatch):
    """Rows older than the era are not decoded: a large pre-era prefix stays unread, and a
    post-era row behind it still judges."""
    from mishe_tauftauf import router_text
    pre_era = [{"at": "2026-12-01T00:00:00Z", "event": "select", "role": "novice",
                "key": KEY, "ceiling_s": 1500.0} for _ in range(6000)]
    site = _site(tmp_path, pre_era + [_select("novice", AFTER, 1800.0)])
    decoded = 0
    real = router_text._ledger_line

    def counting(raw):
        nonlocal decoded
        decoded += 1
        return real(raw)

    monkeypatch.setattr(router_text, "_ledger_line", counting)
    code, line = check.evaluate(site, SOFT)
    assert code == 0 and "GREEN" in line
    assert decoded < len(pre_era), "the era window must not decode the whole ledger"


def test_row_before_a_later_unrelated_pin_still_judges(tmp_path):
    """2026-12-14 regression: the era must not reset at each pin move. A correct stamp from
    before a newer, unrelated delivery still judges the running code, because every pin
    since the fix contains it."""
    later_sha = "384e1559e349d7ff760e5bdefbfcc5166f61740c"
    later_at = FIX_DELIVERED_AT + 86400
    rows = [_select("novice", AFTER, 1800.0)]
    code, line = check.evaluate(_site(tmp_path, rows, deliveries=(
        (PRE_FIX_DELIVERY_SHA, PRE_FIX_DELIVERED_AT),
        (FIX_DELIVERY_SHA, FIX_DELIVERED_AT),
        (later_sha, later_at))), SOFT)
    assert code == 0 and "GREEN" in line


def test_rollback_delivery_without_the_fix_unbounds_the_era(tmp_path):
    """A delivered pin after the fix that does not contain it (a rollback) breaks the run:
    no floor can be trusted, so the probe reads UNKNOWN rather than judging rows against
    code the running pin never had."""
    rollback_at = FIX_DELIVERED_AT + 86400
    code, line = check.evaluate(_site(tmp_path, [_select("novice", AFTER, 1800.0)], deliveries=(
        (FIX_DELIVERY_SHA, FIX_DELIVERED_AT),
        (PRE_FIX_DELIVERY_SHA, rollback_at))), SOFT)
    assert code == 3 and "no delivered stamp-fix record" in line


def test_same_key_other_role_cap_does_not_discriminate(tmp_path):
    """Operator's subq cap is 2100 s: its 2100.0 stamp agrees under both formulas, so it
    must not be read through novice's 1500 s cap for the same key."""
    code, line = check.evaluate(_site(tmp_path, [_select("operator", AFTER, 2100.0)]), SOFT)
    assert code == 3 and "no discriminating select" in line


def test_era_select_on_a_removed_candidate_is_counted_not_silently_skipped(tmp_path):
    """A select whose (role,key) left routes.json cannot be judged, but it is not "never happened":
    the UNKNOWN line must say how many such selects the era holds."""
    row = dict(_select("novice", AFTER, 1500.0), key="omp:gone/model:-")
    code, line = check.evaluate(_site(tmp_path, [row]), SOFT)
    assert code == 3 and "1 select(s)" in line and "unjudged" in line


def test_newest_discriminating_row_wins(tmp_path):
    rows = [_select("novice", AFTER, 1500.0),
            {"at": "2026-12-13T08:31:00Z", "event": "select", "role": "novice",
             "key": KEY, "ceiling_s": 1800.0}]
    code, line = check.evaluate(_site(tmp_path, rows), SOFT)
    assert code == 0 and "2026-12-13T08:31:00Z" in line

def test_green_line_reports_era_totals_and_age(tmp_path):
    code, line = check.evaluate(_site(tmp_path, [_select("novice", AFTER, 1800.0)]), SOFT)
    assert code == 0 and "1 discriminating select(s) in era, 0 mismatched" in line
    assert "ago" in line


def test_older_mismatch_is_visible_behind_green_newest(tmp_path):
    """Newest-row verdict stays GREEN, but the era mismatch count must not vanish."""
    rows = [_select("novice", AFTER, 1500.0),
            {"at": "2026-12-13T08:31:00Z", "event": "select", "role": "novice",
             "key": KEY, "ceiling_s": 1800.0}]
    code, line = check.evaluate(_site(tmp_path, rows), SOFT)
    assert code == 0 and "2 discriminating select(s) in era, 1 mismatched" in line

def test_retired_old_formula_stamp_is_unknown_not_red(tmp_path):
    """A retired candidate's pre-retirement stamp cannot judge running code: the router never
    selects it again, so a stale sole row would RED forever. Retired-only era is UNKNOWN, named."""
    code, line = check.evaluate(
        _site(tmp_path, [_select("novice", AFTER, 1500.0)], retired=[NOVICE_CAND]), SOFT)
    assert code == 3 and "retired" in line and KEY in line and "1 discriminating" in line


def test_live_green_newest_behind_retired_mismatch(tmp_path):
    """Newest live row judges GREEN; the retired mismatch counts as retired, not era mismatch."""
    rows = [_select("novice", "2026-12-13T08:30:00Z", 1500.0),
            {"at": "2026-12-13T08:31:00Z", "event": "select", "role": "novice",
             "key": LIVE_KEY, "ceiling_s": 1800.0}]
    code, line = check.evaluate(_site(tmp_path, rows, retired=[NOVICE_CAND]), SOFT)
    assert code == 0 and "GREEN" in line and LIVE_KEY in line
    assert "1 discriminating select(s) in era, 0 mismatched" in line
    assert "1 retired-candidate select(s) in era, unjudged" in line


def test_missing_retired_list_is_unknown(tmp_path):
    home = _site(tmp_path, [_select("novice", AFTER, 1800.0)])
    routes = json.loads((home / "engine" / "routes.json").read_text())
    del routes["retired"]
    (home / "engine" / "routes.json").write_text(json.dumps(routes))
    code, line = check.evaluate(home, SOFT)
    assert code == 3 and "retired list unreadable" in line


def test_age_label_units():
    assert check._age_label(30 * 60) == "30 min ago"
    assert check._age_label(7.1 * 3600) == "7.1h ago"
    assert check._age_label(3 * 86400) == "3.0d ago"


def test_missing_ledger_is_unknown(tmp_path):
    home = _site(tmp_path, [])
    (home / "engine" / "routing-ledger.jsonl").unlink()
    code, line = check.evaluate(home, SOFT)
    assert code == 3 and "ledger unreadable" in line


def test_check_formula_agrees_with_the_router_that_writes_the_stamp(tmp_path):
    """The check re-derives ``_admit``'s stamp; if the router changes, this fails before a
    live select is misjudged. The router formula is read from the actual _admit write."""
    from mishe_tauftauf import engine_router as router
    (tmp_path / "engine").mkdir(parents=True)
    (tmp_path / "engine" / "routes.json").write_text(json.dumps(
        {"version": 1, "hard_timeout_s": 4200, "roles": {"novice": [dict(NOVICE_CAND, free=True)]}}))
    router._admit(tmp_path, "novice", [dict(NOVICE_CAND, free=True)], status=None, now_ms=1797000000000.0,
                  exclude=frozenset(), horizon_s=4200, soft_s=SOFT, event={"wake": "w", "tried": []})
    row = json.loads((tmp_path / "engine" / router.LEDGER).read_text().splitlines()[-1])
    assert row["event"] == "select"
    assert row["ceiling_s"] == check.expected_stamp(NOVICE_CAND, 4200, SOFT)

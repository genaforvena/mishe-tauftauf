"""budget-opencode-go: the go-a weekly allowance window judged on the policy's own rules,
UNKNOWN when unmeasured, with ledger selections riding along."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "budget_opencode_go", Path(__file__).parent.parent / "checks" / "budget-opencode-go.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 10_000_000.0
RESET = NOW + 3600.0


def budget(state="FRESH", used=0.34, **windows):
    def win(name, used=used, **kw):
        return {"state": "FRESH", "used": kw.get("used", used), "reset_at": kw.get("reset_at", RESET),
                "observed_at": NOW - 60, "burn_h": kw.get("burn_h", 0.003), "eta_s": kw.get("eta_s", 10**6)}
    rows = {"5h": win("5h", used=0.04, reset_at=NOW + 4 * 3600),
            "7d": win("7d"), "monthly": win("monthly", used=0.17, reset_at=NOW + 600 * 3600)}
    rows.update({name: win(name, **kw) for name, kw in windows.items()})
    return {"schema": 1, "produced_at": NOW,
            "accounts": {"go-a": {"provider": "opencode-go", "state": state, "windows": rows}}}
def ledger(counts=0):
    return {"1h": 0, "24h": counts, "models": {"glm-5.3": counts} if counts else {},
            "coverage_s": None, "complete": True}


def test_green_carries_windows_selections_and_grade():
    code, line = mod.evaluate(budget(), ledger(9), NOW)
    assert code == 0
    assert "7d used 34%" in line and "selections 24h=9" in line and "grade GREEN" in line


def test_unmeasured_weekly_is_unknown_never_admitted():
    payload = budget()
    payload["accounts"]["go-a"]["windows"]["7d"]["state"] = "STALE"
    code, line = mod.evaluate(payload, ledger(), NOW)
    assert code == 3
    assert "unmeasured" in line


@pytest.mark.parametrize("expired", ["publication", "observation", "weekly reset"])
def test_run_rejects_expired_budget_with_fresh_labels(tmp_path, expired):
    payload = budget()
    weekly = payload["accounts"]["go-a"]["windows"]["7d"]
    if expired == "publication":
        payload["produced_at"] = NOW - 3600
    elif expired == "observation":
        weekly["observed_at"] = NOW - 3600
    else:
        weekly.update(used=1.0, reset_at=NOW)
    budget_path = tmp_path / "budget.json"
    budget_path.write_text(json.dumps(payload))

    code, report = mod.run(tmp_path, NOW, budget_path)
    assert code == mod.UNKNOWN
    assert report["verdict"] == "UNKNOWN"


def test_not_fresh_account_reason_wins_over_expired_publication(tmp_path):
    """An unchanged UNREADABLE account keeps one cause as the file ages: state+reason,
    not the publication-age complaint it flips to when run() checks age first."""
    payload = budget(state="UNREADABLE")
    payload["accounts"]["go-a"]["windows"] = {}
    payload["accounts"]["go-a"]["reason"] = "no provider report; blocked until 2026-12-16"
    payload["produced_at"] = NOW - 3600
    budget_path = tmp_path / "budget.json"
    budget_path.write_text(json.dumps(payload))
    code, report = mod.run(tmp_path, NOW, budget_path)
    assert code == mod.UNKNOWN
    assert "account state 'UNREADABLE'" in report["cause"]
    assert "no provider report; blocked until 2026-12-16" in report["cause"]
    assert "publication time expired" not in report["cause"]
    # A FRESH account with an expired publication still reports the publication.
    fresh = budget()
    fresh["produced_at"] = NOW - 3600
    budget_path.write_text(json.dumps(fresh))
    code, report = mod.run(tmp_path, NOW, budget_path)
    assert code == mod.UNKNOWN and "publication time expired" in report["cause"]


def test_evaluate_not_fresh_carries_account_reason():
    payload = budget(state="UNREADABLE")
    payload["accounts"]["go-a"]["reason"] = "no provider report"
    code, line = mod.evaluate(payload, ledger(), NOW)
    assert code == 3 and "no provider report" in line

def test_missing_account_and_unreadable_file_are_unknown(tmp_path):
    assert mod.evaluate({"accounts": {}}, ledger(), NOW)[0] == 3
    code, report = mod.run(tmp_path, NOW)
    assert code == 3 and report["verdict"] == "UNKNOWN"


def test_main_reports_unknown_when_budget_file_unreadable(tmp_path, capsys):
    """The UNKNOWN path has no `detail`; main() must still print the verdict, not raise KeyError."""
    code = mod.main(["--home", str(tmp_path), "--budget", str(tmp_path / "missing.json")])
    out = capsys.readouterr().out
    assert code == 3
    assert "budget-opencode-go: UNKNOWN" in out
    assert "engine budget unreadable" in out


def test_spent_weekly_window_is_red():
    code, line = mod.evaluate(budget(used=0.95), ledger(), NOW)
    assert code == 2 and "LOW" in line


def test_spent_window_red_reason_carries_eta_and_reset():
    """A LOW verdict must tell the reader when the allowance runs out, not only that it is low."""
    code, line = mod.evaluate(
        budget(**{"7d": {"used": 0.95, "eta_s": 1800.0, "reset_at": NOW + 6 * 3600}}),
        ledger(), NOW)
    assert code == 2
    assert "LOW" in line
    assert "eta 30m to depletion" in line
    assert "reset in 6.0h" in line


def test_red_low_reason_is_not_doubled_in_stored_detail(tmp_path, capsys):
    """main() prints a RED cause once: a second identical detail line doubled the signal reason."""
    home = tmp_path
    budget_path = home / "engine" / "budget.json"
    budget_path.parent.mkdir(parents=True)
    budget_path.write_text(json.dumps(budget(**{
        "7d": {"used": 0.98, "eta_s": 1800.0, "reset_at": NOW + 6 * 3600}})))
    code = mod.main(["--home", str(home), "--budget", str(budget_path), "--now", str(NOW)])
    out = capsys.readouterr().out
    assert code == 2
    assert "budget-opencode-go: RED" in out
    assert "eta 30m to depletion" in out and "reset in 6.0h" in out
    assert out.count("go-a 7d window used 98% (LOW)") == 1


def test_burn_runs_out_before_reset_is_red():
    code, line = mod.evaluate(budget(**{"7d": {"eta_s": 600.0}}), ledger(), NOW)
    assert code == 2 and "RUNS OUT BEFORE RESET" in line


def test_early_window_burn_is_not_actionable_overburn():
    # The 2026-11-18 budget-claude class: used 0.01, a short-span eta inside the window.
    code, _ = mod.evaluate(budget(**{"7d": {"used": 0.01, "eta_s": 3600.0}}), ledger(), NOW)
    assert code == 0


def test_runs_out_forecast_must_survive_one_quantization_step():
    # 2026-12-21 23:24Z: go-a 7d used 14%, eta 127.7h from a 4%-over-6h delta against a 145h reset;
    # subtracting the 1% history step leaves eta 169h, so the forecast is not evidence of overburn.
    payload = budget(**{"7d": {"used": 0.14, "eta_s": 127.7 * 3600.0, "reset_at": NOW + 145.0 * 3600.0}})
    code, line = mod.evaluate(payload, ledger(), NOW, conservative_burn_h={"7d": 0.00508})
    assert code == 0 and "not robust to 1% quantization" in line
    # A forecast that still exhausts before reset at the conservative burn stays RED.
    code, line = mod.evaluate(payload, ledger(), NOW, conservative_burn_h={"7d": 0.0069})
    assert code == 2 and "RUNS OUT BEFORE RESET" in line


def test_conservative_burn_subtracts_one_history_step(tmp_path):
    reset = NOW + 145 * 3600
    _history(tmp_path, [{"at": NOW - 21000, "q": {"go-a/7d": [0.90, reset]}},
                        {"at": NOW - 60, "q": {"go-a/7d": [0.86, reset]}}])
    got = mod.conservative_burn(tmp_path, NOW, "7d", reset)
    assert got == pytest.approx(0.03 / ((21000 - 60) / 3600))
    assert mod.conservative_burn(tmp_path, NOW, "5h", reset) is None


def test_run_suppresses_a_quantization_flip_that_would_otherwise_be_red(tmp_path):
    reset = NOW + 145 * 3600
    payload = budget(**{"7d": {"used": 0.14, "eta_s": 128.0 * 3600.0, "reset_at": reset}})
    (tmp_path / "engine").mkdir(parents=True)
    budget_path = tmp_path / "engine" / "budget.json"
    budget_path.write_text(json.dumps(payload))
    _history(tmp_path, [{"at": NOW - 21000, "q": {"go-a/7d": [0.90, reset]}},
                        {"at": NOW - 60, "q": {"go-a/7d": [0.86, reset]}}])
    code, report = mod.run(tmp_path, NOW, budget_path)
    assert code == 0 and "not robust to 1% quantization" in report["detail"]


def test_paced_go_a_runs_out_forecast_is_bounded_and_green():
    # 2026-12-24 03:18Z: go-a 7d remaining 0.51 against 55.2% of window left. The router's
    # select trail reads "go-a 7d pace: 51.0% quota remaining, 55.2% of window left" and
    # skips go-a; every go-a candidate is paced with reserve 0.15. The forecast is bounded.
    pace = {"paced": 16, "total": 16, "min_reserve": 0.15, "reserve_ok": True}
    code, line = mod.evaluate(
        budget(**{"7d": {"used": 0.49, "eta_s": 50.8 * 3600, "reset_at": NOW + 92.8 * 3600}}),
        ledger(), NOW, pace=pace)
    assert code == 0
    assert "pace-bounded" in line
    assert "RUNS OUT BEFORE RESET" not in line


@pytest.mark.parametrize("pace", [
    {"paced": 15, "total": 16, "min_reserve": 0.15, "reserve_ok": True},   # one unpaced go-a route
    {"paced": 16, "total": 16, "min_reserve": 0.0, "reserve_ok": False},  # reserve removed
    {"error": "routes.json unreadable: boom"},
    None,
])
def test_runs_out_forecast_stays_red_without_full_pace_coverage(pace):
    code, line = mod.evaluate(budget(**{"7d": {"eta_s": 600.0}}), ledger(), NOW, pace=pace)
    assert code == 2 and "RUNS OUT BEFORE RESET" in line


def test_5h_runs_out_forecast_is_never_pace_bounded():
    # Pace only governs windows of a day or longer (engine_router.PACE_MIN_WINDOW_MS).
    pace = {"paced": 16, "total": 16, "min_reserve": 0.15, "reserve_ok": True}
    code, line = mod.evaluate(
        budget(**{"5h": {"used": 0.2, "eta_s": 1800.0, "reset_at": NOW + 4 * 3600}}),
        ledger(), NOW, pace=pace)
    assert code == 2 and "RUNS OUT BEFORE RESET" in line


def test_run_reads_routes_to_bound_the_forecast(tmp_path):
    payload = budget(**{"7d": {"used": 0.49, "eta_s": 50.8 * 3600, "reset_at": NOW + 92.8 * 3600}})
    (tmp_path / "engine").mkdir(parents=True)
    budget_path = tmp_path / "engine" / "budget.json"
    budget_path.write_text(json.dumps(payload))
    routes = {"roles": {"docs": [
        {"engine": "omp", "model": "opencode-go/deepseek-v4.1-flash", "account": "go-a",
         "pace": True, "reserve_pct": 0.15},
        {"engine": "omp", "model": "opencode-go/iceman-contributor-free", "free": True}]}}
    (tmp_path / "engine" / "routes.json").write_text(json.dumps(routes))
    code, report = mod.run(tmp_path, NOW, budget_path)
    assert code == 0 and "pace-bounded" in report["detail"]
    # An unreadable routes file never suppresses the forecast.
    (tmp_path / "engine" / "routes.json").write_text("{not json")
    code, report = mod.run(tmp_path, NOW, budget_path)
    assert code == 2 and "RUNS OUT BEFORE RESET" in report["cause"]


def test_monthly_window_is_context_not_a_verdict():
    # Monthly used 0.17 with an eta inside its own window: judged windows stay GREEN.
    code, line = mod.evaluate(budget(), ledger(), NOW)
    assert code == 0
    assert "monthly used 17%" in line


def test_ledger_selection_counts_go_a_only_and_mark_partial_coverage(tmp_path):
    home = tmp_path
    (home / "engine").mkdir(parents=True)
    at = "2026-11-19T18:00:00Z"
    rows = [{"at": at, "event": "select", "key": "omp:opencode-go/glm-5.3:go-a", "role": "docs"},
            {"at": at, "event": "select", "key": "omp:minimax-code/MiniMax-M3.1-Flash:minimax-a"},
            {"at": at, "event": "outcome", "key": "omp:opencode-go/glm-5.3:go-a"},
            {"at": at, "event": "select", "key": "omp:opencode-go/hy4-flash-free:-"}]
    (home / "engine" / "routing-ledger.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n")
    import datetime as dt
    ledger_now = dt.datetime(2026, 11, 19, 20, 0, tzinfo=dt.timezone.utc).timestamp()
    got = mod._ledger_selections(home / "engine" / "routing-ledger.jsonl", ledger_now)
    assert got["models"] == {"glm-5.3": 1, "hy4-flash-free": 1}
    assert got["complete"] is False and got["coverage_s"] == 7200
    assert got["1h"] == 0 and got["24h"] == 2


def _history(home, rows):
    (home / "operator" / "budget").mkdir(parents=True, exist_ok=True)
    (home / mod.QUOTA_HISTORY).write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def test_continuity_names_the_ten_day_hole_that_drained_go_a(tmp_path):
    # The 2026-12-08..12-17 shape: a steady series, ten days with no row, then steady again.
    last = NOW - 3600
    rows = [{"at": last - 10 * 86400 + i * 600, "q": {"go-a/7d": [1.0, RESET]}} for i in range(6)]
    rows += [{"at": last + i * 600, "q": {"go-a/7d": [0.72, RESET]}} for i in range(6)]
    _history(tmp_path, rows)
    gap, over = mod.continuity(tmp_path, NOW)
    assert gap == pytest.approx(10 * 86400 - 3000, rel=1e-3)
    assert over == 1


def test_continuity_is_quiet_on_a_steady_series(tmp_path):
    rows = [{"at": NOW - 7200 + i * 600, "q": {"go-a/7d": [0.72, RESET], "codex-a/7d": [0.9, RESET]}}
            for i in range(12)]
    _history(tmp_path, rows)
    gap, over = mod.continuity(tmp_path, NOW)
    assert gap <= 600 and over == 0


def test_continuity_counts_the_tail_so_a_stopped_series_is_named(tmp_path):
    rows = [{"at": NOW - 5 * 3600 + i * 600, "q": {"go-a/5h": [0.9, RESET]}} for i in range(6)]
    _history(tmp_path, rows)
    gap, over = mod.continuity(tmp_path, NOW)
    assert gap == pytest.approx(5 * 3600 - 3000) and over == 0
    assert mod.CONTINUITY_BOUND_S == 14 * 3600


def test_continuity_ignores_rows_for_other_accounts_and_reports_unmeasured(tmp_path):
    _history(tmp_path, [{"at": NOW - i * 600, "q": {"codex-a/7d": [0.9, RESET]}} for i in range(4)])
    assert mod.continuity(tmp_path, NOW) == (None, 0)


def test_run_carries_the_continuity_reading_without_changing_a_green_verdict(tmp_path):
    payload = budget()
    (tmp_path / "engine").mkdir(parents=True)
    budget_path = tmp_path / "engine" / "budget.json"
    budget_path.write_text(json.dumps(payload))
    _history(tmp_path, [{"at": NOW - 9 * 86400, "q": {"go-a/7d": [1.0, RESET]}},
                        {"at": NOW - 60, "q": {"go-a/7d": [0.72, RESET]}}])
    code, report = mod.run(tmp_path, NOW, budget_path)
    assert code == 0
    assert "longest go-a observation gap" in report["detail"]
    assert report["continuity"]["over_bound"] == 1

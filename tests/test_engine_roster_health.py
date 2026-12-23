"""Detector: engine candidates still routed to but absent from the live omp catalogue."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("engine_roster_health", ROOT / "checks/engine-roster-health.py")
erh = importlib.util.module_from_spec(spec)
sys.modules["engine_roster_health"] = erh
spec.loader.exec_module(erh)


def _routes(tmp_path, dead=(), live=("opencode-go/hy4-flash",), retired=("codex:gpt-6.1-terra",)):
    """One routes.json: `live` resolve in the catalogue, `dead` never does."""
    path = tmp_path / "routes.json"
    path.write_text(json.dumps({
        "version": 1, "cool_off_s": 1800, "env": {},
        "roles": {"docs": [{"engine": "omp", "model": m, "account": None} for m in list(live) + list(dead)],
                  "health": [{"engine": "omp", "model": m, "account": None} for m in list(dead)]},
        "retired": [{"engine": r.split(":")[0], "model": r.split(":", 1)[1], "account": None} for r in retired],
    }), encoding="utf-8")
    return path


CATALOGUE = {"opencode-go/hy4-flash", "hy4-flash", "nvidia/stepfun-ai/step-5-preview",
             "opencode-go/deepseek-v4.1-flash"}


def test_a_withdrawn_name_routed_for_a_role_is_red(tmp_path):
    path = _routes(tmp_path, dead=["opencode-go/hungerg-free"])
    code, lines = erh.evaluate(json.loads(path.read_text()), CATALOGUE)
    assert code == 2 and "RED:" in lines[0]
    assert "opencode-go/hungerg-free" in lines[0] and "2 role(s)" in lines[0]
    assert "docs, health" in lines[0]


def test_a_candidate_the_catalogue_lists_is_green(tmp_path):
    path = _routes(tmp_path)
    code, lines = erh.evaluate(json.loads(path.read_text()), CATALOGUE)
    assert code == 0 and lines[0].startswith("GREEN:")


def test_a_retired_candidate_is_not_reported_dead(tmp_path):
    # retirement keeps the row for the budget ledger; it must not read as a routed dead start
    path = _routes(tmp_path, retired=["omp:opencode-go/hungerg-free"])
    code, lines = erh.evaluate(json.loads(path.read_text()), CATALOGUE)
    assert code == 0 and "opencode-go/hungerg-free" not in lines[0]


def test_a_bare_name_under_another_provider_does_not_redeem_a_qualified_candidate(tmp_path):
    # 2026-12-23: opencode-go dropped subq-savant-1.4-free, which still appeared under
    # runcomputer.  The bare-name fallback matched the other provider's row, so the
    # roster check read GREEN while every wake on the 16 routed roles died at start.
    catalogue = {"opencode-go/subq-savant-1.4", "opencode-go/subq-savant-1.5",
                 "runcomputer/subq-savant-1.4-free", "subq-savant-1.4-free",
                 "subq-savant-1.5-free", "runcomputer/subq-savant-1.5-free"}
    path = _routes(tmp_path, live=["opencode-go/subq-savant-1.4-free"])
    code, lines = erh.evaluate(json.loads(path.read_text()), catalogue)
    assert code == 2 and lines[0].startswith("RED:")
    assert "opencode-go/subq-savant-1.4-free" in lines[0]


def test_a_provider_qualified_id_resolves_against_its_provider_block(tmp_path):
    # omp lists "stepfun-ai/step-5-preview" under provider nvidia, so the roster's
    # "nvidia/stepfun-ai/step-5-preview" resolves; a bare suffix match would pass a
    # different provider's model and a strict prefix match would fail this one.
    path = _routes(tmp_path, live=["nvidia/stepfun-ai/step-5-preview"])
    code, lines = erh.evaluate(json.loads(path.read_text()), CATALOGUE)
    assert code == 0


@pytest.mark.parametrize("model", ["ollama/local"])
def test_a_local_engine_is_out_of_catalogue_scope(tmp_path, model):
    # the local-provider list is engine_omp's: every provider that needs no credential there
    # is out of catalogue scope here
    path = _routes(tmp_path, live=[model])
    code, lines = erh.evaluate(json.loads(path.read_text()), CATALOGUE)
    assert code == 0 and "local engine" in lines[0]


def test_no_omp_candidate_is_unknown_never_green(tmp_path):
    path = tmp_path / "routes.json"
    path.write_text(json.dumps({"version": 1, "roles": {"docs": [{"engine": "codex", "model": "gpt-6-luna"}]}}),
                    encoding="utf-8")
    code, lines = erh.evaluate(json.loads(path.read_text()), CATALOGUE)
    assert code == 3 and lines[0].startswith("UNKNOWN:")


def test_a_missing_routes_file_is_unknown(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        erh.run(tmp_path / "absent.json")


def test_an_undecodable_routes_file_is_unknown(tmp_path):
    # the 2026-11-30 01:21Z torn edit: a mid-write file must not read GREEN
    path = tmp_path / "routes.json"
    path.write_text('{"version": 1, "roles": {"docs": [{"engine"', encoding="utf-8")
    with pytest.raises(ValueError, match="unreadable"):
        erh.run(path)


def test_a_routes_file_without_roles_is_unknown(tmp_path):
    path = tmp_path / "routes.json"
    path.write_text(json.dumps({"version": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="no roles map"):
        erh.run(path)


def test_an_unreadable_catalogue_is_unknown_not_green(tmp_path, monkeypatch):
    # a failed `omp models` is not evidence that every candidate lives
    def boom(**kwargs):
        raise ValueError("omp models exited 1: no catalogue")

    monkeypatch.setattr(erh, "catalogue", boom)
    with pytest.raises(ValueError, match="no catalogue"):
        erh.run(_routes(tmp_path))


def test_catalogue_parsing_keeps_both_bare_and_provider_qualified_ids(monkeypatch):
    listing = "\n".join([
        "opencode-go (2)",
        "┌────────┐", "│ model  │", "├────────┤",
        "│ hy4    │", "│ hy4-flash │", "└────────┘",
        "nvidia (1)", "│ model │", "│ stepfun-ai/step-5-preview │",
        "~anthropic (1)", "│ model │", "│ claude-haiku-5-5 │",
    ])
    proc = subprocess.CompletedProcess(["omp", "models"], 0, listing, "")
    monkeypatch.setattr(erh.subprocess, "run", lambda *a, **k: proc)
    found = erh.catalogue()
    assert {"hy4", "opencode-go/hy4", "hy4-flash", "opencode-go/hy4-flash",
            "stepfun-ai/step-5-preview", "nvidia/stepfun-ai/step-5-preview",
            "claude-haiku-5-5", "~anthropic/claude-haiku-5-5"} <= found
    assert "model" not in found and "└────────┘" not in found


def test_catalogue_failure_raises_for_the_caller(monkeypatch):
    def boom(*a, **k):
        raise OSError("omp is not on PATH")

    monkeypatch.setattr(erh.subprocess, "run", boom)
    with pytest.raises(ValueError, match="unreadable"):
        erh.catalogue()


def test_the_cli_prints_unknown_and_exits_3_on_an_unreadable_catalogue(tmp_path, monkeypatch, capsys):
    # the duty runner maps exit 3 to UNKNOWN; a crash (exit 1) also ages UNKNOWN, but a
    # catalogue that could not be read must print its reason rather than die silently
    def boom(*a, **k):
        raise OSError("omp is not on PATH")

    monkeypatch.setattr(erh.subprocess, "run", boom)
    assert erh.main(["--routes", str(_routes(tmp_path))]) == 3
    assert capsys.readouterr().out.startswith("UNKNOWN: omp models is unreadable")


def test_listing_requires_complete_provider_table():
    table = "opencode-go (2)\n│ model │\n│ new-model-free │\n│ paid │\n└──┘"
    assert erh.go_free_listings(table) == ["opencode-go/new-model-free"]
    assert erh.go_free_listings(table.replace("(2)", "(3)")) is None
    assert erh.go_free_listings(table[:-4]) is None
    assert erh.go_free_listings("other (1)\n│ fake-free │\n└──┘") is None


def test_opportunity_cycle(tmp_path, monkeypatch):
    from checks import model_opportunities as check
    now = 1800000000
    monkeypatch.setattr(check.time, "time", lambda: now)
    assert check.main(tmp_path) == 3
    engine = tmp_path / "engine"
    engine.mkdir()
    roster = _routes(tmp_path, live=["opencode-go/live-free"], dead=["opencode-go/other"],
                     retired=["omp:opencode-go/old-free"])
    path = engine / "routes.json"
    roster.rename(path)
    listing = "opencode-go (4)\n│ live-free │\n│ old-free │\n│ new-free │\n│ other │\n└──┘"
    proc = subprocess.CompletedProcess(["omp", "models"], 0, listing, "")
    monkeypatch.setattr(erh.subprocess, "run", lambda *a, **k: proc)
    code, report = erh.run(path)
    assert code == 0
    state = tmp_path / "health/engine-roster-health.json"
    state.parent.mkdir()
    state.write_text(json.dumps(report))
    assert check.pending(tmp_path, now) == ["opencode-go/new-free"]
    assert check.main(tmp_path) == 1
    reviews = engine / "model-reviews.json"
    reviews.write_text(json.dumps({"opencode-go/new-free": {"at": now, "until": now+60, "reason": "busy"}}))
    assert check.main(tmp_path) == 0
    assert check.pending(tmp_path, now+60) == ["opencode-go/new-free"]
    reviews.write_text("{}")
    for changes in ({"checked_at": now-1801}, {"checked_at": now+1}, {"go_free_listings": None}):
        state.write_text(json.dumps({**report, **changes}))
        assert check.main(tmp_path) == 3


def _free_routes(tmp_path, model="opencode-go/deepseek-v4.1-flash"):
    path = tmp_path / "routes.json"
    path.write_text(json.dumps({
        "version": 1, "cool_off_s": 1800, "env": {},
        "roles": {"docs": [{"engine": "omp", "model": model, "account": None, "free": True}],
                  "health": [{"engine": "omp", "model": model, "account": None, "free": True}]},
        "retired": [],
    }), encoding="utf-8")
    return path


def test_free_flag_on_a_catalogue_priced_model_is_red(tmp_path):
    # 2026-12-18: a metered opencode-go model stayed free:true in all 15 roles, skipped
    # account windows and pacing, and drained the go-a weekly window to a 36 h forecast.
    path = _free_routes(tmp_path)
    prices = {"opencode-go/deepseek-v4.1-flash": {"input": 0.15, "output": 0.6}}
    code, lines = erh.evaluate(json.loads(path.read_text()), CATALOGUE, prices)
    assert code == 2 and lines[0].startswith("RED:")
    assert "opencode-go/deepseek-v4.1-flash" in lines[0] and "2 role(s)" in lines[0]
    assert "docs, health" in lines[0] and "$0.15/1M" in lines[0]


def test_free_flag_on_an_unpriced_model_is_green(tmp_path):
    path = _free_routes(tmp_path, model="opencode-go/hy4-flash")
    code, lines = erh.evaluate(json.loads(path.read_text()), CATALOGUE, prices={})
    assert code == 0
    assert "2 free candidate(s) checked unmetered" in lines[0]


def test_price_catalogue_unreadable_with_free_route_is_unknown(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise ValueError("price catalogue missing")

    monkeypatch.setattr(erh, "catalogue", lambda *a, **k: set(CATALOGUE))
    monkeypatch.setattr(erh, "priced_catalogue", boom)
    code, report = erh.run(_free_routes(tmp_path))
    assert code == 3 and report["lines"][0].startswith("UNKNOWN:")
    assert "price" in report["lines"][0] and "cannot be verified" in report["lines"][0]


def test_priced_catalogue_keeps_only_positive_costs(tmp_path):
    path = tmp_path / "models.json"
    path.write_text(json.dumps({
        "opencode-go": {
            "paid-model": {"cost": {"input": 0.15, "output": 0.6}},
            "free-model": {"cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}},
            "malformed": {"cost": "not-a-dict"},
        }
    }), encoding="utf-8")
    priced = erh.priced_catalogue(path)
    assert list(priced) == ["opencode-go/paid-model"]
    assert priced["opencode-go/paid-model"]["input"] == 0.15


def test_price_catalogue_resolves_from_the_checkout_not_the_running_release(tmp_path, monkeypatch):
    # A release holds only committed source: node_modules is gitignored, so a path under
    # SITE_HOME/releases/<sha> never exists and the guard read UNKNOWN from receipt
    # (2026-12-18: live signal UNKNOWN while the same bytes were GREEN from the checkout).
    repo = tmp_path / "checkout"
    monkeypatch.setenv("MISHE_REPO", str(repo))
    assert erh.price_catalogue_path() == (
        repo / "node_modules" / "@oh-my-pi" / "pi-catalog" / "src" / "models.json")
    monkeypatch.delenv("MISHE_REPO")
    monkeypatch.setenv("MISHE_SEED_HOME", str(tmp_path / "plant" / ".mishe-tauftauf"))
    assert erh.price_catalogue_path() == (
        tmp_path / "plant" / "node_modules" / "@oh-my-pi" / "pi-catalog" / "src" / "models.json")

import fcntl
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from threading import Barrier, Event, Timer, local

import pytest

from mishe_tauftauf import engine_router as router
from mishe_tauftauf import signal_store, yielding
from mishe_tauftauf.wake import (EngineAuthDead, EngineExhausted, EngineNotStarted, EngineRateLimited,
                                EngineRejected, EngineTimeout, EngineUnavailable)



@pytest.fixture(autouse=True)
def _available_omp_credentials(monkeypatch):
    monkeypatch.setattr(router, "credential_available", lambda _model, _env=None: True)


NOW_MS = 1_792_712_432_000
RESET = router._iso(NOW_MS + 3_600_000)


def account(state="FRESH", provider="opencode-go", remaining=0.8, reason=None, blocked_until=None):
    windows = [{"limit": "rolling-5h", "window": "5h", "remaining_fraction": remaining,
                "reset_at": RESET, "provider_status": None, "state": state, "reason": None}]
    row = {"state": state, "provider": provider, "reason": reason, "windows": windows}
    if blocked_until is not None:
        row["blocked_until"] = blocked_until
    return row


def status(**accounts):
    return {"state": "FRESH", "accounts": accounts}


GO = {"engine": "omp", "model": "opencode-go/beam-free", "account": "go-a"}
MINI = {"engine": "omp", "model": "minimax-code/MiniMax-M3.1-Flash", "account": "minimax-a"}
HAIKU = {"engine": "claude", "model": "claude-haiku-5-5", "account": None}
QWEN = {"engine": "qwen", "model": "qmodel_latest", "account": None}


def routes_file(home, roles, cool_off_s=1800):
    d = Path(home) / "engine"
    d.mkdir(parents=True, exist_ok=True)
    (d / "routes.json").write_text(json.dumps({"version": 1, "cool_off_s": cool_off_s, "roles": roles}))


def budget_window(remaining=0.8, reset_in_s=3600.0, state="FRESH"):
    return {"used": 1 - remaining, "remaining": remaining, "reset_at": time.time() + reset_in_s,
            "source": "engine-usage", "observed_at": time.time(), "state": state}


def budget_file(home, accounts, *, produced_at=None, schema=1):
    d = Path(home) / "engine"
    d.mkdir(parents=True, exist_ok=True)
    (d / "budget.json").write_text(json.dumps({
        "schema": schema, "producer": "src/mishe_tauftauf/budget_producer.py",
        "produced_at": time.time() if produced_at is None else produced_at,
        "accounts": accounts, "unknowns": []}))


def test_first_fresh_admitted_candidate_is_selected():
    st = status(**{"go-a": account(), "minimax-a": account(provider="minimax-code")})
    c = router.choose("health", [GO, MINI, HAIKU], st, {}, NOW_MS)
    assert c["decision"] == "select" and c["key"] == router.candidate_key(GO)
    # Every candidate is judged, not only those before the pick: the shadow comparison reads
    # the runner-ups from this trail.
    trail = {row["key"]: row for row in c["trail"]}
    assert list(trail) == [router.candidate_key(GO), router.candidate_key(MINI),
                           router.candidate_key(HAIKU)]
    assert trail[router.candidate_key(GO)].get("selected") is True
    assert all(row["verdict"] == "eligible" for row in trail.values())
    assert [k for k, row in trail.items() if row.get("selected")] == [router.candidate_key(GO)]


def test_banned_candidate_is_skipped_before_construction():
    banned = {"engine": "omp", "model": "opencode-go/GLM-5.3", "account": "go-a"}
    choice = router.choose("health", [banned, HAIKU], status(**{"go-a": account()}), {}, NOW_MS)
    assert choice["key"] == router.candidate_key(HAIKU)
    assert choice["trail"][0]["verdict"] == "skipped"
    assert "banned" in choice["trail"][0]["reason"]


def test_retired_candidate_is_never_selected():
    retired = {"engine": "omp", "model": "opencode-go/beam-free", "account": "go-a"}
    retired_set = frozenset({router.candidate_key(retired)})
    st = status(**{"go-a": account(), "minimax-a": account(provider="minimax-code")})
    choice = router.choose("health", [retired, MINI, HAIKU], st, {}, NOW_MS, retired=retired_set)
    assert choice["key"] == router.candidate_key(MINI)
    assert choice["trail"][0]["verdict"] == "skipped"
    assert "retired" in choice["trail"][0]["reason"]
    # a roster of only retired candidates yields no selection
    none_choice = router.choose("health", [retired], st, {}, NOW_MS, retired=retired_set)
    assert none_choice["decision"] == "none"


def test_blank_model_candidate_is_skipped_before_construction():
    blank = {"engine": "omp", "model": "", "account": "go-a"}
    choice = router.choose("health", [blank, HAIKU], status(**{"go-a": account()}), {}, NOW_MS)
    assert choice["key"] == router.candidate_key(HAIKU)
    assert choice["trail"][0]["verdict"] == "skipped"
    assert "empty" in choice["trail"][0]["reason"]


def test_stale_or_unknown_account_is_skipped_for_next_candidate():
    st = status(**{"go-a": account(state="STALE", reason="provider reading older than report TTL"),
                   "minimax-a": account(provider="minimax-code")})
    c = router.choose("health", [GO, MINI, HAIKU], st, {}, NOW_MS)
    assert c["key"] == router.candidate_key(MINI)
    assert c["trail"][0]["verdict"] == "skipped"


def test_depleted_account_is_not_selected():
    st = status(**{"go-a": account(remaining=0.0)})
    c = router.choose("health", [GO, HAIKU], st, {}, NOW_MS)
    assert c["key"] == router.candidate_key(HAIKU)


def test_claude_safety_net_needs_no_account_status():
    c = router.choose("genome", [HAIKU], None, {}, NOW_MS)
    assert c["decision"] == "select"


def test_qwen_candidate_needs_no_account_status():
    c = router.choose("docs", [QWEN], None, {}, NOW_MS)
    assert c["decision"] == "select" and c["key"] == router.candidate_key(QWEN)


def test_qwen_candidate_is_cooled_on_failure_unlike_the_safety_net(tmp_path, monkeypatch):
    monkeypatch.setattr(router, "live_status", lambda home: None)
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: FakeEngine(cand["model"]))
    FakeEngine.script = {QWEN["model"]: "timeout"}
    routes_file(tmp_path, {"docs": [QWEN]})
    eng = router.for_role(tmp_path, "docs")
    with pytest.raises(EngineTimeout):
        eng.run(tmp_path / "p.md", env=_env(tmp_path, "kq1"), cwd=tmp_path, timeout=5)
    cooling = json.loads((tmp_path / "engine" / router.STATE).read_text())["cooling"]
    assert router.role_key("docs", router.candidate_key(QWEN)) in cooling


def test_load_routes_accepts_qwen_and_builds_its_engine(tmp_path):
    routes_file(tmp_path, {"docs": [QWEN, HAIKU]})
    routes = router.load_routes(tmp_path)
    assert routes["roles"]["docs"][0]["engine"] == "qwen"
    engine = router.for_role(tmp_path, "docs")._build(QWEN)
    assert engine.name == "qwen" and engine.model == QWEN["model"]


def test_load_routes_waits_out_a_torn_write(tmp_path):
    path = Path(tmp_path) / "engine" / "routes.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"version": 1, "roles": {,}}', encoding="utf-8")
    complete = json.dumps({"version": 1, "roles": {"docs": [QWEN]}})
    timer = Timer(0.05, path.write_text, args=(complete,), kwargs={"encoding": "utf-8"})
    timer.start()
    try:
        assert router.load_routes(tmp_path)["roles"]["docs"][0]["engine"] == "qwen"
    finally:
        timer.join()


def test_cooling_candidate_is_skipped_then_reprobed_after_cool_off():
    st = status(**{"go-a": account(), "minimax-a": account(provider="minimax-code")})
    cooling = {router.candidate_key(GO): NOW_MS + 60_000}
    assert router.choose("health", [GO, MINI], st, cooling, NOW_MS)["key"] == router.candidate_key(MINI)
    assert router.choose("health", [GO, MINI], st, cooling, NOW_MS + 61_000)["key"] == router.candidate_key(GO)


def test_no_working_candidate_is_none():
    st = status(**{"go-a": account(state="UNKNOWN", reason="usage read failed")})
    c = router.choose("health", [GO], st, {}, NOW_MS)
    assert c["decision"] == "none"



def test_admission_none_is_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(router, "live_status", lambda home: None)
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    routes_file(tmp_path, {"health": [GO]})
    eng = router.for_role(tmp_path, "health")

    choice = eng.admission(now=NOW_MS / 1000)

    assert choice["decision"] == "none"
    assert not (tmp_path / "engine" / router.LEDGER).exists()
    assert not (tmp_path / "engine" / router.STATE).exists()


def test_admission_skips_omp_provider_without_credential(tmp_path, monkeypatch):
    remote = {"engine": "omp", "model": "openrouter/fixture-free", "account": None, "free": True}
    monkeypatch.setattr(router, "credential_available", lambda model, env=None: not model.startswith("openrouter/"))
    monkeypatch.setattr(router, "live_status", lambda home: status(**{"go-a": account()}))
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    routes_file(tmp_path, {"health": [remote, GO]})

    choice = router.for_role(tmp_path, "health").admission(now=NOW_MS / 1000)

    assert choice["key"] == router.candidate_key(GO)
    assert choice["trail"][0]["verdict"] == "skipped"
    assert choice["trail"][0]["reason"] == "provider credential unavailable"


def test_admission_reads_the_credential_from_the_merged_environment(tmp_path, monkeypatch):
    # run launches the engine with dict(wake env, **route env), so admission must read that merge:
    # a route whose key lives only in routes.json env is admitted, and so is one whose key lives
    # only in the process environment. Reading either side alone rejects a key the engine gets.
    remote = {"engine": "omp", "model": "openrouter/fixture-free", "account": None, "free": True}
    seen = []

    def credential(model, env=None):
        seen.append(env)
        return bool((env or {}).get("OPENROUTER_API_KEY"))

    monkeypatch.setattr(router, "credential_available", credential)
    monkeypatch.setattr(router, "live_status", lambda home: status(**{"go-a": account()}))
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    d = tmp_path / "engine"
    d.mkdir(parents=True, exist_ok=True)
    (d / "routes.json").write_text(json.dumps({"version": 1, "cool_off_s": 1800,
                                              "env": {"OPENROUTER_API_KEY": "fixture"},
                                              "roles": {"health": [remote, GO]}}))

    choice = router.for_role(tmp_path, "health").admission(now=NOW_MS / 1000)

    assert choice["key"] == router.candidate_key(remote)
    assert seen[0]["OPENROUTER_API_KEY"] == "fixture"
    assert seen[0]["PATH"] == os.environ["PATH"]


def test_admission_reads_a_credential_only_in_the_process_env(tmp_path, monkeypatch):
    # The route env need not carry a key the wake process already exports: run merges the wake
    # env in, so the engine receives it and admission must not skip the route.
    remote = {"engine": "omp", "model": "openrouter/fixture-free", "account": None, "free": True}
    monkeypatch.setenv("OPENROUTER_API_KEY", "from-process")
    monkeypatch.setattr(router, "credential_available",
                        lambda model, env=None: bool((env or {}).get("OPENROUTER_API_KEY")))
    monkeypatch.setattr(router, "live_status", lambda home: status(**{"go-a": account()}))
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    d = tmp_path / "engine"
    d.mkdir(parents=True, exist_ok=True)
    (d / "routes.json").write_text(json.dumps({"version": 1, "cool_off_s": 1800,
                                              "env": {"PATH": "/usr/bin"},
                                              "roles": {"health": [remote, GO]}}))

    choice = router.for_role(tmp_path, "health").admission(now=NOW_MS / 1000)

    assert choice["key"] == router.candidate_key(remote)


def test_assess_green_when_every_role_has_admitted_candidate():
    routes = {"roles": {"health": [GO, HAIKU]}, "cool_off_s": 1800}
    st = status(**{"go-a": account()})
    assert router.assess(routes, st, {}, NOW_MS)["state"] == "GREEN"


def test_assess_unknown_when_windows_stale_but_role_still_routed():
    routes = {"roles": {"health": [GO, HAIKU]}, "cool_off_s": 1800}
    st = status(**{"go-a": account(state="STALE")})
    result = router.assess(routes, st, {}, NOW_MS)
    assert result["state"] == "UNKNOWN" and "go-a" in result["reason"]


def test_assess_unknown_when_a_windowed_candidate_has_no_account_row():
    # no collector output: the payload has the Claude tap row only, so go-a is absent. The safety net
    # still admits the role, but the missing window must not read as a GREEN routing state.
    routes = {"roles": {"health": [GO, HAIKU]}, "cool_off_s": 1800}
    result = router.assess(routes, status(), {}, NOW_MS)
    assert result["state"] == "UNKNOWN" and "go-a missing" in result["reason"]


def test_assess_red_when_a_role_has_no_working_candidate():
    routes = {"roles": {"genome": [HAIKU], "health": [GO]}, "cool_off_s": 1800}
    cooling = {router.candidate_key(HAIKU): NOW_MS + 60_000}
    result = router.assess(routes, status(**{"go-a": account()}), cooling, NOW_MS)
    assert result["state"] == "RED" and "genome" in result["reason"]


def test_assess_unknown_without_status_for_a_windowed_route_or_without_routes():
    assert router.assess({"roles": {"health": [GO]}, "cool_off_s": 1}, None, {}, NOW_MS)["state"] == "UNKNOWN"
    assert router.assess(None, status(), {}, NOW_MS)["state"] == "UNKNOWN"


def test_assess_green_without_account_status_when_no_candidate_reads_a_window():
    free = {"engine": "omp", "model": "longcat-2.5-free", "account": None, "free": True}
    routes = {"roles": {"genome": [free, HAIKU]}, "cool_off_s": 1800}
    result = router.assess(routes, None, {}, NOW_MS)
    assert result["state"] == "GREEN" and result["roles"]["genome"]["decision"] == "select"


def test_assess_unreadable_account_is_unmeasured_not_unknown():
    """A registered account with no published window (subq-a) holds its route; it must not make the whole
    aggregate UNKNOWN forever. Missing rows and STALE readings still do."""
    routes = {"roles": {"health": [GO, HAIKU]}, "cool_off_s": 1800}
    result = router.assess(routes, status(**{"go-a": account(state="UNREADABLE")}), {}, NOW_MS)
    assert result["state"] == "GREEN" and result["unmeasured"] == ["go-a"]
    assert result["roles"]["health"]["selected"] == router.candidate_key(HAIKU)
    assert "UNREADABLE" in result["roles"]["health"]["trail"][0]["reason"]
    missing = router.assess(routes, status(), {}, NOW_MS)
    assert missing["state"] == "UNKNOWN" and "go-a missing" in missing["reason"]
    stale = router.assess(routes, status(**{"go-a": account(state="STALE")}), {}, NOW_MS)
    assert stale["state"] == "UNKNOWN" and "go-a STALE" in stale["reason"]


def test_assess_future_blocked_stale_account_is_known_not_unknown():
    """An OMP credential block with a stated future end is known unavailability, not missing
    evidence: every role routes around it and the aggregate stays GREEN naming the block."""
    routes = {"roles": {"health": [GO, HAIKU]}, "cool_off_s": 1800}
    blocked = account(state="STALE", remaining=0.0, reason="OMP credential block active",
                      blocked_until="2027-01-17T15:08:08Z")
    result = router.assess(routes, status(**{"go-a": blocked}), {}, NOW_MS)
    assert result["state"] == "GREEN"
    assert result["blocked"] == ["go-a blocked until 2027-01-17T15:08:08Z"]
    assert result["unmeasured"] == []
    assert result["roles"]["health"]["selected"] == router.candidate_key(HAIKU)
    assert "blocked accounts (known unavailable)" in result["reason"]
    assert "go-a" in result["reason"]


def test_assess_past_or_malformed_blocked_until_stays_unknown():
    routes = {"roles": {"health": [GO, HAIKU]}, "cool_off_s": 1800}
    for until in ("2026-01-01T00:00:00Z", "not-a-date", ""):
        result = router.assess(routes, status(**{"go-a": account(state="STALE", blocked_until=until)}), {}, NOW_MS)
        assert result["state"] == "UNKNOWN", until
        assert "go-a STALE" in result["reason"], until
        assert result["blocked"] == []


def test_assess_a_role_with_only_a_future_blocked_candidate_is_red():
    routes = {"roles": {"genome": [GO], "health": [GO, HAIKU]}, "cool_off_s": 1800}
    blocked = account(state="STALE", blocked_until="2027-01-17T15:08:08Z")
    result = router.assess(routes, status(**{"go-a": blocked}), {}, NOW_MS)
    assert result["state"] == "RED" and "genome" in result["reason"]
    assert result["blocked"] == ["go-a blocked until 2027-01-17T15:08:08Z"]


def test_assess_names_a_stale_account_once_not_once_per_role():
    """Every role names the same codex-a row, so the reason must carry one line per account: the repeated
    form read as 14 faults and changed on each roster edit, which defeated owed.check's repeat damping."""
    routes = {"roles": {"health": [GO, HAIKU], "docs": [GO, HAIKU], "genome": [GO, HAIKU]}, "cool_off_s": 1800}
    result = router.assess(routes, status(**{"go-a": account(state="STALE")}), {}, NOW_MS)
    assert result["state"] == "UNKNOWN"
    assert result["reason"].count("go-a STALE") == 1
    assert "health:go-a" not in result["reason"]


def test_load_routes_rejects_bad_engine_and_missing_file(tmp_path):
    assert router.load_routes(tmp_path) is None
    routes_file(tmp_path, {"health": [{"engine": "bogus", "model": "x", "account": None}]})
    with pytest.raises(ValueError):
        router.load_routes(tmp_path)


def test_for_role_is_none_for_unlisted_role(tmp_path):
    routes_file(tmp_path, {"health": [HAIKU]})
    assert router.for_role(tmp_path, "docs") is None
    assert isinstance(router.for_role(tmp_path, "health"), router.RoutedEngine)


class FakeEngine:
    """Records calls; behaviour per candidate model is scripted."""
    script = {}

    spent = None
    limited = None
    hard_timeout = None
    reset_at = None

    def __init__(self, model):
        self.model = model

    def spent_quota(self):
        return self.spent

    def rate_limited_after_effect(self):
        return self.limited

    def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
        FakeEngine.hard_timeout = hard_timeout
        action = FakeEngine.script[self.model]
        if action == "not-started":
            raise EngineNotStarted("missing binary")
        if action == "timeout":
            raise EngineTimeout("exceeded")
        if action == "timeout-first-output":
            raise EngineTimeout("no first output within 120s", cut="first_output")
        if action == "timeout-first-output-fast-startup":
            raise EngineTimeout("no first output within 120s", cut="first_output",
                                detail={"startup_s": 2.4, "session_s": 1.2,
                                        "omp_log_first_s": 0.3, "startup_phase_s": 0})
        if action == "timeout-with-memory":
            raise EngineTimeout("no first output within 120s", cut="first_output",
                                detail={"idle_s": 24.8, "mem_mib": 590.3, "mem_peak_mib": 728.1,
                                        "mem_max_mib": 2048.0, "procs": 3,
                                        "startup_s": 127.0, "session_s": 25.8,
                                        "omp_log_first_s": 16.7, "startup_phase_s": 99,
                                        "startup_phase": "processFileArguments",
                                        "awaiting_tools": True, "jobs": {"bg_1": "running"}})
        if action == "timeout-after-yield":
            path = yielding.receipt_path(env["MISHE_SEED_HOME"], env["MISHE_WAKE_KEY"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")
            raise EngineTimeout("exceeded")
        if action == "refused":
            raise EngineRejected("model refused before any tool call")
        if action == "login-dead":
            raise EngineAuthDead("login cannot authenticate before any tool call: Failed to authenticate: "
                                 "this login reached its time limit and cannot be renewed")
        if action == "refused-with-longer-cooling":
            # Another wake records a longer window for this candidate between this wake's
            # select and its refusal; _raise_cooling keeps that later window.
            home = Path(env["MISHE_SEED_HOME"])
            state_path = home / "engine" / router.STATE
            state_path.parent.mkdir(parents=True, exist_ok=True)
            routes = router.load_routes(home) or {}
            cand = next(c for c in routes.get("roles", {}).get("health", []) if c["model"] == self.model)
            key = router.candidate_key(cand)
            state = json.loads(state_path.read_text()) if state_path.exists() else {}
            state.setdefault("cooling", {})[key] = time.time() * 1000 + 3600_000
            state_path.write_text(json.dumps(state))
            raise EngineRejected("model refused before any tool call")
        if action == "provider-error":
            raise RuntimeError("HTTP 404 Not found.")
        if action == "rate-limited":
            raise EngineRateLimited("provider rate limit before any tool call: 429 Rate limit exceeded")
        if action == "rate-limited-retry-after":
            raise EngineRateLimited("provider rate limit before any tool call: 429 Rate limit exceeded"
                                    ". retry-after-ms=21600000")
        if action == "rate-limited-retry-after-capped":
            raise EngineRateLimited("provider rate limit before any tool call: 429 Rate limit exceeded"
                                    ". retry-after-ms=40000000")
        if action == "daily-free-cap":
            raise EngineRateLimited("provider rate limit before any tool call: 429 Rate limit exceeded: "
                                    "free-models-per-day. retry-after-ms=75260565")
        if action == "exhausted":
            raise EngineExhausted("account out of quota before any tool call")
        if action == "spent-after-effect":
            self.spent = "Provider requested 1800000ms wait. Original error: 402 usage limit (type=insufficient_balance_error)"
            return 0
        if action == "rate-limited-after-effect":
            self.limited = ("429 Rate limit exceeded. Please try again later. retry-after-ms=25595000\n"
                            "Rate limit exceeded. Please try again later. (type=rate_limit_error)")
            return 0
        if action == "rate-limited-after-effect-bare":
            self.limited = "429 Rate limit exceeded. Please try again later. (type=rate_limit_error)"
            return 0
        if action == "yield":
            path = yielding.receipt_path(env["MISHE_SEED_HOME"], env["MISHE_WAKE_KEY"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")
        return 0


@pytest.fixture
def routed(tmp_path, monkeypatch):
    monkeypatch.setattr(router, "live_status", lambda home: status(**{"go-a": account(), "minimax-a": account(provider="minimax-code")}))
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: FakeEngine(cand["model"]))
    FakeEngine.script = {}
    routes_file(tmp_path, {"health": [GO, MINI, HAIKU]})
    return tmp_path


def _env(home, key):
    return {"MISHE_SEED_HOME": str(home), "MISHE_WAKE_KEY": key}


def test_run_keeps_the_wake_path_over_the_route_env(routed):
    # The wake PATH carries the site bin and the per-wake tool guards (the GNU grep shim);
    # the live route table restates PATH, so a plain dict(wake env, **route env) would drop
    # the guard. The wake's PATH wins, while every other route value still overrides.
    seen = {}

    def run(prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
        seen.update(env)
        return 0

    eng = router.for_role(routed, "health")
    eng.extra_env = {"PATH": "/route/bin:/usr/bin", "ROUTE_ONLY": "yes"}
    eng._build = lambda cand: SimpleNamespace(run=run)
    eng.run(routed / "p.md", env=dict(_env(routed, "k1"), PATH="/guard/bin:/usr/bin"),
            cwd=routed, timeout=5)
    assert seen["PATH"] == "/guard/bin:/usr/bin"
    assert seen["ROUTE_ONLY"] == "yes"


@pytest.mark.parametrize("ceiling", [5, router.DEFAULT_HARD_TIMEOUT_S])
def test_yielded_run_clears_cooling_and_records_outcome(routed, ceiling):
    FakeEngine.script = {GO["model"]: "yield"}
    eng = router.for_role(routed, "health")
    eng.routes["hard_timeout_s"] = ceiling
    eng.run(routed / "p.md", env=_env(routed, "k1"), cwd=routed, timeout=5)
    ledger = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    assert [e["event"] for e in ledger] == ["select", "outcome"]
    assert ledger[-1]["outcome"] == "yielded"
    assert ledger[-1]["ceiling_s"] == ceiling
    assert FakeEngine.hard_timeout == (ceiling if ceiling > 5 else None)
    assert (routed / "engine" / router.STATE).exists() is False or not json.loads(
        (routed / "engine" / router.STATE).read_text())["cooling"]


def test_timeout_after_yield_receipt_records_yield_without_cooling(routed):
    FakeEngine.script = {GO["model"]: "timeout-after-yield"}
    eng = router.for_role(routed, "health")

    assert eng.run(routed / "p.md", env=_env(routed, "k-yielded-timeout"), cwd=routed,
                   timeout=5) == 0

    ledger = list(router.ledger_events(routed / "engine" / router.LEDGER))
    assert ledger[-1]["outcome"] == "yielded"
    state = routed / "engine" / router.STATE
    assert not state.exists() or not json.loads(state.read_text())["cooling"]


def test_no_yield_cools_candidate_so_next_wake_switches(routed):
    FakeEngine.script = {GO["model"]: "exit-no-yield", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    eng.run(routed / "p.md", env=_env(routed, "k2"), cwd=routed, timeout=5)
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert router.candidate_key(GO) in cooling
    outcome = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
               if json.loads(x)["event"] == "outcome" and json.loads(x)["key"] == router.candidate_key(GO)][-1]
    assert outcome["cooled_key"] == router.candidate_key(GO) and outcome["cool_off_s"] > 0
    nxt = router.for_role(routed, "health")
    assert nxt.run(routed / "p.md", env=_env(routed, "k3"), cwd=routed, timeout=5) == 0
    selects = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
               if json.loads(x)["event"] == "select"]
    assert selects[-1]["key"] == router.candidate_key(MINI)


def test_no_yield_on_safety_net_records_no_cooling(routed):
    FakeEngine.script = {HAIKU["model"]: "exit-no-yield"}
    (routed / "engine").mkdir(exist_ok=True)
    far = time.time() * 1000 + 3600_000
    (routed / "engine" / router.STATE).write_text(json.dumps(
        {"timeouts": {}, "cooling": {router.candidate_key(GO): far, router.candidate_key(MINI): far}}))
    eng = router.for_role(routed, "health")
    eng.run(routed / "p.md", env=_env(routed, "k9"), cwd=routed, timeout=5)
    state = routed / "engine" / router.STATE
    assert not state.exists() or router.candidate_key(HAIKU) not in json.loads(state.read_text())["cooling"]
    outcome = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
               if json.loads(x)["event"] == "outcome" and json.loads(x)["key"] == router.candidate_key(HAIKU)][-1]
    assert outcome["cool_off_s"] == 0 and "cooled_key" not in outcome


def test_refused_safety_net_records_no_cooloff_claim(routed):
    # A refusal cools the candidate for every role, and the fallback row states that scope
    # and window so the cool-off detector can see it. The safety net is never cooled, so
    # its refusal row must make no such claim.
    from mishe_tauftauf.engine_errors import EngineUnavailable
    FakeEngine.script = {HAIKU["model"]: "refused"}
    (routed / "engine").mkdir(exist_ok=True)
    far = time.time() * 1000 + 3600_000
    (routed / "engine" / router.STATE).write_text(json.dumps(
        {"timeouts": {}, "cooling": {router.candidate_key(GO): far, router.candidate_key(MINI): far}}))
    eng = router.for_role(routed, "health")
    with pytest.raises(EngineUnavailable):
        eng.run(routed / "p.md", env=_env(routed, "k9"), cwd=routed, timeout=5)
    fallback = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
                if json.loads(x)["event"] == "fallback"][-1]
    assert fallback["reason"].startswith("refused:")
    assert "scope" not in fallback and "cool_off_s" not in fallback
    state = routed / "engine" / router.STATE
    assert router.candidate_key(HAIKU) not in json.loads(state.read_text())["cooling"]


def test_raw_provider_error_falls_through_and_claims_all_role_cooling(routed):
    FakeEngine.script = {GO["model"]: "provider-error", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k5"), cwd=routed, timeout=5) == 0
    rows = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    fallback = next(r for r in rows if r["event"] == "fallback")
    assert fallback["reason"].startswith("provider error:")
    assert fallback["scope"] == "all" and fallback["cool_off_s"] > 0
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert router.candidate_key(GO) in state["cooling"]
    assert [r["event"] for r in rows] == ["select", "fallback", "select", "outcome"]


def test_not_started_falls_through_within_same_wake(routed):
    FakeEngine.script = {GO["model"]: "not-started", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k4"), cwd=routed, timeout=5) == 0
    events = [json.loads(x)["event"] for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    assert events == ["select", "fallback", "select", "outcome"]


def test_not_started_candidate_is_not_cooled(routed):
    FakeEngine.script = {GO["model"]: "not-started", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k8"), cwd=routed, timeout=5) == 0
    state = routed / "engine" / router.STATE
    assert not state.exists() or router.candidate_key(GO) not in json.loads(state.read_text())["cooling"]


def test_timeout_cools_and_reraises(routed):
    FakeEngine.script = {GO["model"]: "timeout"}
    eng = router.for_role(routed, "health")
    with pytest.raises(EngineTimeout):
        eng.run(routed / "p.md", env=_env(routed, "k5"), cwd=routed, timeout=5)
    outcome = list(router.ledger_events(routed / "engine" / router.LEDGER))[-1]
    assert outcome["ceiling_s"] == FakeEngine.hard_timeout == router.DEFAULT_HARD_TIMEOUT_S
    assert "cut" not in outcome, "a plain timeout carries no bound kind"
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert router.role_key("health", router.candidate_key(GO)) in cooling
    assert router.candidate_key(GO) not in cooling


def test_timeout_cools_only_that_role(routed):
    routes_file(routed, {"health": [GO, MINI, HAIKU], "senses": [GO, MINI, HAIKU]})
    FakeEngine.script = {GO["model"]: "timeout"}
    with pytest.raises(EngineTimeout):
        router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "k9"), cwd=routed, timeout=5)
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    st = router.live_status(routed)
    assert router.choose("health", [GO, MINI], st, cooling, NOW_MS)["key"] == router.candidate_key(MINI)
    assert router.choose("senses", [GO, MINI], st, cooling, NOW_MS)["key"] == router.candidate_key(GO)
    rows = router.cooling_table(cooling, NOW_MS)
    assert rows[0]["role"] == "health" and rows[0]["candidate"] == router.candidate_key(GO)

def test_first_output_timeout_cools_candidate_globally_on_first_occurrence(routed):
    """A first-output cut means the candidate produced nothing: a route fault, not a role task.

    2026-12-13: muse-ember first-output cuts hit senses, system1 then pub inside 28 min,
    each role-scoped at repeat 1, so the next role paid the same 120 s stall. Health is
    restricted to GO here so the fallthrough exhausts and raises EngineUnavailable; the
    cooling and ledger assertions are the contract that must survive that change.
    """
    routes_file(routed, {"health": [GO], "senses": [GO, MINI, HAIKU]})
    FakeEngine.script = {GO["model"]: "timeout-first-output"}
    with pytest.raises(router.EngineUnavailable):
        router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "kfo1"), cwd=routed, timeout=5)
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    key = router.candidate_key(GO)
    assert cooling[key] == NOW_MS + 1_800_000
    assert router.role_key("health", key) not in cooling
    st = router.live_status(routed)
    assert router.choose("senses", [GO, MINI], st, cooling, NOW_MS)["key"] == router.candidate_key(MINI)
    outcome = [e for e in router.ledger_events(routed / "engine" / router.LEDGER)
               if e.get("outcome") == "timeout"][-1]
    assert outcome["scope"] == "all" and outcome["repeats"] == 1
    assert outcome["cut"] == "first_output", "the ledger row names the bound that ended the run"


def test_timeout_outcome_carries_cut_memory_detail_in_ledger(routed):
    """A cut's memory/procs/idle measurement reaches the ledger, not only the work record.

    f98d0203f recorded mem fields in the cut detail (wake work record), but the ledger
    outcome copied only reason/cut/first_output_s, so post-fix cuts on 2026-12-15
    (11:36Z hard_cap, 14:25Z hard_cap) had no memory measurement where mining reads.
    ``idle_s`` is copied for the same reason: without it a hard cap hit while the engine
    was still producing cannot be told from one that had gone quiet (2026-12-15 17:41Z
    genome idle_s 24.8 against 2026-12-12 rust-plan idle_s 0 with five jobs running).
    Only the numeric fields are copied; jobs/awaiting state stays in the work record.
    """
    routes_file(routed, {"health": [GO]})
    FakeEngine.script = {GO["model"]: "timeout-with-memory"}
    with pytest.raises(router.EngineUnavailable):
        router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "kmem1"), cwd=routed, timeout=5)
    outcome = [e for e in router.ledger_events(routed / "engine" / router.LEDGER)
               if e.get("outcome") == "timeout"][-1]
    assert outcome["cut"] == "first_output"
    assert outcome["idle_s"] == 24.8
    assert outcome["mem_mib"] == 590.3 and outcome["mem_peak_mib"] == 728.1
    assert outcome["mem_max_mib"] == 2048.0 and outcome["procs"] == 3
    assert outcome["startup_s"] == 127.0 and outcome["session_s"] == 25.8
    assert outcome["omp_log_first_s"] == 16.7 and outcome["startup_phase_s"] == 99
    assert "awaiting_tools" not in outcome and "jobs" not in outcome and "startup_phase" not in outcome


def test_local_startup_first_output_cut_does_not_cool_candidate(routed):
    """A first-output cut whose local startup used >= half the bound is not provider silence.

    2026-12-17 03:00Z burst: docs selected subq-savant at 03:00:39Z and its omp log reached
    ``provider proxy resolved`` at 03:02:45.973Z, 127 s after spawn, past the 120 s bound; the
    provider never got a request inside the budget. Cooling that candidate globally for
    30 min as a silent provider would push every role off a healthy model onto other
    accounts. The cut is still effect-free, so the wake still falls through to MINI.
    """
    routes_file(routed, {"health": [GO, MINI], "senses": [GO]})
    FakeEngine.script = {GO["model"]: "timeout-with-memory", MINI["model"]: "yield"}
    key = router.candidate_key(GO)
    assert router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "kls1"),
                                                     cwd=routed, timeout=5) == 0
    state = router._load_state(routed)
    assert key not in state["cooling"] and router.role_key("health", key) not in state["cooling"]
    assert state["timeouts"] == {}
    st = router.live_status(routed)
    assert router.choose("senses", [GO, MINI], st, state["cooling"], NOW_MS)["key"] == key
    rows = list(router.ledger_events(routed / "engine" / router.LEDGER))
    outcome = [e for e in rows if e.get("outcome") == "timeout"][-1]
    assert outcome["cut"] == "first_output" and outcome["startup_s"] == 127.0
    assert outcome["scope"] == "none" and outcome["cool_off_s"] == 0.0
    assert outcome["local_startup"] is True
    yielded = [e for e in rows if e.get("outcome") == "yielded"][-1]
    assert yielded["key"] == router.candidate_key(MINI)


def test_first_output_local_startup_helper_threshold_and_unknown(routed):
    assert router.first_output_local_startup({"startup_s": 60.0})
    assert router.first_output_local_startup({"startup_phase_s": 99})
    assert not router.first_output_local_startup({"startup_s": 59.9, "session_s": 1.2})
    assert not router.first_output_local_startup({"startup_s": True})
    assert not router.first_output_local_startup({})
    assert not router.first_output_local_startup(None)


def test_fast_startup_first_output_cut_still_cools_candidate(routed):
    """With normal ~2 s startup the provider had nearly the whole bound: provider silence."""
    routes_file(routed, {"health": [GO], "senses": [GO, MINI]})
    FakeEngine.script = {GO["model"]: "timeout-first-output-fast-startup"}
    with pytest.raises(router.EngineUnavailable):
        router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "kls2"), cwd=routed, timeout=5)
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert cooling[router.candidate_key(GO)] == NOW_MS + 1_800_000
    outcome = [e for e in router.ledger_events(routed / "engine" / router.LEDGER)
               if e.get("outcome") == "timeout"][-1]
    assert outcome["scope"] == "all" and "local_startup" not in outcome


def test_first_output_timeout_falls_through_to_next_candidate(routed):
    """A first-output cut is effect-free, so the same wake tries the next candidate.

    2026-12-16 05:20Z genome: opencode-go emitted no provider event in 120 s, the wake
    died exit 3, and its dispatch stayed unknown until a fresh wake reconciled it.
    No provider event means no toolcall ever started, so falling through cannot replay
    an effect; a plain timeout (which may have acted) still re-raises.
    """
    FakeEngine.script = {GO["model"]: "timeout-first-output", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "kfo-fall"), cwd=routed, timeout=5) == 0
    ledger = list(router.ledger_events(routed / "engine" / router.LEDGER))
    timeouts = [e for e in ledger if e.get("outcome") == "timeout"]
    yielded = [e for e in ledger if e.get("outcome") == "yielded"]
    assert len(timeouts) == 1 and timeouts[0]["cut"] == "first_output"
    assert timeouts[0]["key"] == router.candidate_key(GO)
    assert len(yielded) == 1 and yielded[0]["key"] == router.candidate_key(MINI)
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert cooling[router.candidate_key(GO)] == NOW_MS + 1_800_000


def test_repeat_timeout_cools_candidate_globally_with_a_doubled_window(routed, monkeypatch):
    """A second no-yield on one candidate must not let a peer role reuse it.

    The 2026-11-19 wake-waste recurrence: docs timed out, cooled 30 min role-scoped, then
    network reused the same free model and burned a second 35-min wake. The repeat has to
    widen the cool-off to every role and double the window.
    """
    routes_file(routed, {"health": [GO], "senses": [GO], "docs": [GO]})
    FakeEngine.script = {GO["model"]: "timeout"}
    key = router.candidate_key(GO)
    with pytest.raises(EngineTimeout):
        router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "kwt1"), cwd=routed, timeout=5)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    # first timeout stays role-scoped at the base window: one bad wake is the role's task
    assert state["cooling"][router.role_key("health", key)] == NOW_MS + 1_800_000
    assert key not in state["cooling"]
    assert state["timeouts"][key] == 1

    monkeypatch.setattr(router.time, "time", lambda: (NOW_MS + 130_000) / 1000)
    with pytest.raises(EngineTimeout):
        router.for_role(routed, "senses").run(routed / "p.md", env=_env(routed, "kwt2"), cwd=routed, timeout=5)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["cooling"][key] == NOW_MS + 130_000 + 3_600_000
    assert state["timeouts"][key] == 2
    # a third role cannot select the candidate at all while the repeat cool-off is live
    st = router.live_status(routed)
    assert router.choose("docs", [GO], st, state["cooling"], NOW_MS)["decision"] == "none"
    timeouts = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
                if json.loads(x).get("outcome") == "timeout"]
    assert (timeouts[-1]["scope"], timeouts[-1]["repeats"]) == ("all", 2)


def test_overlapping_timeouts_count_one_incident_and_keep_role_coolings(routed, monkeypatch):
    """Two wakes cut within the same-outage window are one incident, not one repeat each.

    The lock harness still forces an overlapping read so an unlocked update would lose a role's
    cool-off; each role keeps its own 30 min window, the shared repeat count stays at one, and
    a peer role that neither wake touched may still select the candidate.
    """
    routes_file(routed, {role: [GO, HAIKU] for role in ("health", "senses", "docs")})
    FakeEngine.script = {GO["model"]: "timeout"}
    started = Barrier(2, timeout=5)
    first_read = Event()
    second_attempt = Event()
    first_done = Event()
    worker = local()
    load_state = router._load_state
    flock = fcntl.flock

    class OverlappingEngine(FakeEngine):
        def run(self, *args, **kwargs):
            started.wait()
            worker.finishing = True
            if worker.role == "senses":
                assert first_read.wait(5)
            return super().run(*args, **kwargs)

    def ordered_load(home, *args, **kwargs):
        state = load_state(home, *args, **kwargs)
        if getattr(worker, "finishing", False):
            worker.finishing = False
            if worker.role == "health":
                first_read.set()
                assert second_attempt.wait(5)
            else:
                # An unlocked reader captures the stale counter before the first write.
                second_attempt.set()
                assert first_done.wait(5)
        return state

    def observe_lock(fd, mode):
        if getattr(worker, "finishing", False) and worker.role == "senses":
            # A locked reader can signal its attempt before it waits for the first writer.
            second_attempt.set()
        return flock(fd, mode)

    def run(role):
        worker.role = role
        with pytest.raises(EngineTimeout):
            router.for_role(routed, role).run(routed / "p.md", env=_env(routed, role), cwd=routed, timeout=5)
        if role == "health":
            first_done.set()

    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: OverlappingEngine(cand["model"]))
    monkeypatch.setattr(router, "_load_state", ordered_load)
    monkeypatch.setattr(fcntl, "flock", observe_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, role) for role in ("health", "senses")]
        for future in futures:
            future.result(timeout=10)

    key = router.candidate_key(GO)
    state = load_state(routed)
    assert state["timeouts"][key] == 1
    assert state["cooling"][router.role_key("health", key)] == NOW_MS + 1_800_000
    assert state["cooling"][router.role_key("senses", key)] == NOW_MS + 1_800_000
    assert key not in state["cooling"]
    assert router.choose("docs", [GO, HAIKU], router.live_status(routed), state["cooling"], NOW_MS)["key"] == (
        router.candidate_key(GO)
    )




def test_no_yield_repeat_doubles_the_global_cool_off(routed, monkeypatch):
    routes_file(routed, {"health": [GO]})
    FakeEngine.script = {GO["model"]: "exit-no-yield"}
    key = router.candidate_key(GO)
    path = routed / "engine" / router.STATE
    router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "kwn1"), cwd=routed, timeout=5)
    assert json.loads(path.read_text())["cooling"][key] == NOW_MS + 1_800_000
    # Simulate the cool-off elapsing without moving the frozen test clock: keep the repeat
    # count, clear only the cooling so the same candidate is selectable for the second wake.
    state = json.loads(path.read_text())
    state["cooling"].clear()
    path.write_text(json.dumps(state))
    # The second wake is a second incident: move past SAME_OUTAGE_S.
    monkeypatch.setattr(router.time, "time", lambda: (NOW_MS + 130_000) / 1000)
    router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "kwn2"), cwd=routed, timeout=5)
    state = json.loads(path.read_text())
    assert state["cooling"][key] == NOW_MS + 130_000 + 3_600_000
    assert state["timeouts"][key] == 2


def test_a_yield_does_not_clear_the_timeout_repeat_count(routed):
    # 2026-12-20 inkling-2-mini: 14 yields between 5 hard-cap cuts wiped the count, so every
    # new role read past==0 and paid its own 2100 s cut. A yield clears cooling, not the count.
    eng = router.for_role(routed, "health")
    key = router.candidate_key(GO)
    first, _ = eng._cool_after_failure(GO, NOW_MS, timed_out=True)
    eng._clear(key)
    # Outside SAME_OUTAGE_S: a cut this much later is a new incident, not the same outage.
    off, repeats = eng._cool_after_failure(GO, NOW_MS + 130_000, timed_out=True)
    assert (off, repeats) == (2 * first, 2)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["cooling"][key] == NOW_MS + 130_000 + off


def test_timeout_cool_off_escalation_is_capped_at_four_windows(routed):
    eng = router.for_role(routed, "health")
    # Each cut past SAME_OUTAGE_S is its own incident.
    offs = [eng._cool_after_failure(GO, NOW_MS + i * 130_000, timed_out=True)[0] for i in range(6)]
    assert offs == [1_800_000, 3_600_000, 7_200_000, 7_200_000, 7_200_000, 7_200_000]


def test_concurrent_cuts_inside_the_same_outage_count_once(routed):
    """2026-12-22 16:29:02-05Z: pub, health and field-review each cut tokenrouter with
    "no first output within 120s" and each incremented the shared repeat counter. One provider
    stall reached the 2 h cap as if it were three incidents.
    """
    routes_file(routed, {"health": [GO], "senses": [GO], "docs": [GO]})
    key = router.candidate_key(GO)
    health = router.for_role(routed, "health")
    senses = router.for_role(routed, "senses")
    docs = router.for_role(routed, "docs")
    first, repeats = health._cool_after_failure(GO, NOW_MS, timed_out=True, silent=True)
    assert (first, repeats) == (1_800_000, 1)
    assert senses._cool_after_failure(GO, NOW_MS + 2_000, timed_out=True, silent=True) == (first, 1)
    assert docs._cool_after_failure(GO, NOW_MS + 3_000, timed_out=True, silent=True) == (first, 1)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["timeouts"][key] == 1
    assert state["cut_history"] == [{"key": key, "at": NOW_MS, "role": "health"}]
    assert state["cooling"][key] == NOW_MS + 3_000 + first


def test_a_duplicate_cut_does_not_slide_the_same_outage_window(routed):
    """The window runs from the incident's first cut: a cut 121 s after it starts a new repeat."""
    eng = router.for_role(routed, "health")
    first, _ = eng._cool_after_failure(GO, NOW_MS, timed_out=True)
    assert eng._cool_after_failure(GO, NOW_MS + 60_000, timed_out=True) == (first, 1)
    off, repeats = eng._cool_after_failure(GO, NOW_MS + 121_000, timed_out=True)
    assert (off, repeats) == (2 * first, 2)


def test_a_cut_inside_the_history_window_still_counts_as_a_repeat(routed):
    """2026-12-19: qwen4-35b-a3b cut in health 16:18Z, pub 17:01Z, senses 18:18Z, witness 18:54Z.

    Each cut came after the previous 30 min role-scoped cool had expired, so the count read
    zero and every new role paid its own 2100 s hard cap. The count now measures cuts inside
    ``CUT_HISTORY_S``, so a cut 43 min after the last one doubles instead of restarting.
    """
    eng = router.for_role(routed, "health")
    first, _ = eng._cool_after_failure(GO, NOW_MS, timed_out=True)
    assert eng._cool_after_failure(GO, NOW_MS + 2 * first, timed_out=True)[0] == 2 * first


def test_a_cut_outside_the_history_window_starts_over_at_the_base_window(routed):
    """A count must not stay at the cap for the rest of the day (the 2026-12-15 2 h park)."""
    eng = router.for_role(routed, "health")
    first, _ = eng._cool_after_failure(GO, NOW_MS, timed_out=True)
    later = NOW_MS + router.CUT_HISTORY_S * 1000 + 1
    assert eng._cool_after_failure(GO, later, timed_out=True)[0] == first


def test_a_yield_does_not_clear_the_cut_history(routed):
    eng = router.for_role(routed, "health")
    key = router.candidate_key(GO)
    first, _ = eng._cool_after_failure(GO, NOW_MS, timed_out=True)
    eng._clear(key)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert [row["key"] for row in state["cut_history"]] == [key]
    assert eng._cool_after_failure(GO, NOW_MS + 2 * first, timed_out=True)[0] == 2 * first


def test_a_yield_between_cuts_does_not_reset_the_peer_role_repeat(routed):
    """The inkling-2-mini shape (2026-12-20): role A cuts, the candidate yields, role B cuts.

    The yield used to wipe timeouts and cut_history, so role B read past==0, ran its own
    2100 s hard cap and only cooled itself for 30 min. The second cut must be a repeat
    with the doubled global cool-off.
    """
    routes_file(routed, {"health": [GO], "senses": [GO]})
    health = router.for_role(routed, "health")
    senses = router.for_role(routed, "senses")
    key = router.candidate_key(GO)
    first, _ = health._cool_after_failure(GO, NOW_MS, timed_out=True)
    health._clear(key, NOW_MS + 60_000)   # a yielded health wake
    later = NOW_MS + 43 * 60_000
    off, repeats = senses._cool_after_failure(GO, later, timed_out=True)
    assert (off, repeats) == (2 * first, 2)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["cooling"][key] == later + off
    assert router.choose("senses", [GO], router.live_status(routed), state["cooling"], later)["decision"] == "none"


def test_a_peer_roles_cut_inside_the_window_cools_the_candidate_globally(routed):
    """The qwen4 shape: role A cuts, then role B would select the same candidate 43 min later.

    Before the history the role-scoped cool of another role was invisible after its 30 min
    window, so role B read ``past == 0`` and paid a second first cut. Now the count sees the
    peer's cut, the write goes under the candidate's global key, and no role can select it.
    """
    routes_file(routed, {"health": [GO], "senses": [GO]})
    health = router.for_role(routed, "health")
    senses = router.for_role(routed, "senses")
    key = router.candidate_key(GO)
    first, _ = health._cool_after_failure(GO, NOW_MS, timed_out=True)
    later = NOW_MS + 43 * 60_000
    off, repeats = senses._cool_after_failure(GO, later, timed_out=True)
    assert (off, repeats) == (2 * first, 2)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["cooling"][key] == later + off
    assert router.choose("senses", [GO], router.live_status(routed), state["cooling"], later)["decision"] == "none"

def test_two_cuts_inside_one_cool_off_still_double(routed):
    eng = router.for_role(routed, "health")
    first, _ = eng._cool_after_failure(GO, NOW_MS, timed_out=True)
    # A second distinct incident (outside SAME_OUTAGE_S) inside the 30 min cool-off still doubles.
    assert eng._cool_after_failure(GO, NOW_MS + 300_000, timed_out=True)[0] == 2 * first


def test_a_legacy_count_survives_an_unrelated_state_write(routed):
    """Reviewer defect: a pre-history record loaded with its count, but any unrelated save wrote
    ``cut_history: []`` and the next load dropped the count -- the upgrade silently forgot a
    candidate's repeats instead of keeping the old rule until its next cut."""
    key = router.candidate_key(GO)
    path = routed / "engine" / router.STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cooling": {}, "timeouts": {key: 2},
                                "timeout_expiry": {key: NOW_MS + 60_000}}), encoding="utf-8")
    with router._state_lock(routed):
        router._save_state(routed, router._load_state(routed, NOW_MS))
    assert router._load_state(routed, NOW_MS + 1000)["timeouts"] == {key: 2}


def test_candidate_timeout_s_caps_the_engine_timeout(routed):
    seen = []
    class Spy(FakeEngine):
        def run(self, prompt_file, *, timeout, **kw):
            seen.append(timeout); return super().run(prompt_file, timeout=timeout, **kw)
    routes_file(routed, {"health": [dict(GO, timeout_s=900), HAIKU]})
    router.RoutedEngine._build = lambda self, cand: Spy(cand["model"])
    FakeEngine.script = {GO["model"]: "yield"}
    router.for_role(routed, "health").run(routed / "p.md", env=_env(routed, "ka"), cwd=routed, timeout=1800)
    assert seen == [900]


def test_safety_net_is_never_cooled_so_role_keeps_an_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(router, "live_status", lambda home: status(**{"go-a": account()}))
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: FakeEngine(cand["model"]))
    FakeEngine.script = {HAIKU["model"]: "timeout"}
    routes_file(tmp_path, {"genome": [HAIKU]})
    eng = router.for_role(tmp_path, "genome")
    with pytest.raises(EngineTimeout):
        eng.run(tmp_path / "p.md", env=_env(tmp_path, "k6"), cwd=tmp_path, timeout=5)
    path = tmp_path / "engine" / router.STATE
    assert not path.exists() or router.candidate_key(HAIKU) not in json.loads(path.read_text())["cooling"]
    FakeEngine.script = {HAIKU["model"]: "yield"}
    assert eng.run(tmp_path / "p.md", env=_env(tmp_path, "k7"), cwd=tmp_path, timeout=5) == 0


def test_safety_net_is_cooled_when_its_account_is_out_of_quota(tmp_path, monkeypatch):
    # The one exception to "never cool the net": a demonstrably spent account. The net is out
    # until its window resets, so the next wake does not pay the same failure before falling through.
    monkeypatch.setattr(router, "live_status", lambda home: status(**{"go-a": account()}))
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: FakeEngine(cand["model"]))
    FakeEngine.script = {HAIKU["model"]: "exhausted"}
    routes_file(tmp_path, {"genome": [HAIKU]})
    eng = router.for_role(tmp_path, "genome")
    # no other candidate: the cooled net leaves the role with no engine, not an immediate retry
    with pytest.raises(EngineNotStarted):
        eng.run(tmp_path / "p.md", env=_env(tmp_path, "k8"), cwd=tmp_path, timeout=5)
    cooling = json.loads((tmp_path / "engine" / router.STATE).read_text())["cooling"]
    # held for the account window (5400 s), the fallback when the provider named no reset
    assert cooling[router.candidate_key(HAIKU)] == NOW_MS + 5_400_000


def test_dead_login_safety_net_is_blocked_host_wide_for_a_bounded_window(tmp_path, monkeypatch):
    # Measured 2026-12-25 19:36-20:23Z: the Claude login hit its time limit and 139 wakes
    # re-selected the safety net, failed before any tool call and ended api_error with no yield,
    # while engine-routing stayed GREEN. The dead login must block the candidate for every role
    # for AUTH_DEAD_COOL_OFF_S, turn engine-routing RED (no working candidate), and recover when
    # the bounded window expires.
    clock = [NOW_MS / 1000]
    monkeypatch.setattr(router, "live_status", lambda home: status(**{"go-a": account()}))
    monkeypatch.setattr(router.time, "time", lambda: clock[0])
    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: FakeEngine(cand["model"]))
    FakeEngine.script = {HAIKU["model"]: "login-dead"}
    routes_file(tmp_path, {"genome": [HAIKU], "docs": [HAIKU]})
    eng = router.for_role(tmp_path, "genome")
    with pytest.raises(EngineUnavailable):
        eng.run(tmp_path / "p.md", env=_env(tmp_path, "k-dead-1"), cwd=tmp_path, timeout=5)
    cooling = json.loads((tmp_path / "engine" / router.STATE).read_text())["cooling"]
    assert cooling[router.candidate_key(HAIKU)] == NOW_MS + router.AUTH_DEAD_COOL_OFF_S * 1000
    rows = [json.loads(x) for x in (tmp_path / "engine" / router.LEDGER).read_text().splitlines()]
    fallback = next(r for r in rows if r["event"] == "fallback")
    assert fallback["reason"].startswith("login dead:")
    assert fallback["scope"] == "all" and fallback["cool_off_s"] == router.AUTH_DEAD_COOL_OFF_S
    # every role is blocked inside the window, and engine-routing says so (RED, not GREEN)
    result = router.publish(tmp_path, now=clock[0])
    assert result["state"] == "RED" and "no working candidate" in result["reason"]
    assert "genome" in result["reason"] and "docs" in result["reason"]
    # a second role does not spawn the dead login again inside the window
    doc = router.for_role(tmp_path, "docs")
    with pytest.raises(EngineUnavailable):
        doc.run(tmp_path / "p.md", env=_env(tmp_path, "k-dead-2"), cwd=tmp_path, timeout=5)
    # after the bounded window the net is probed again; a renewed login recovers
    clock[0] += router.AUTH_DEAD_COOL_OFF_S + 1
    FakeEngine.script = {HAIKU["model"]: "yield"}
    assert doc.run(tmp_path / "p.md", env=_env(tmp_path, "k-dead-3"), cwd=tmp_path, timeout=5) == 0


def test_publish_observes_engine_routing_signal(routed):
    result = router.publish(routed, now=NOW_MS / 1000)
    assert result["state"] == "GREEN"
    assert router.SIGNAL in signal_store.registry(routed)


def test_observed_signal_uses_current_budget_not_the_selection_snapshot(tmp_path, monkeypatch):
    # A producer can refresh windows while a wake runs. Selection keeps its launch-time evidence;
    # publishing that snapshot at the outcome would report stale windows as UNKNOWN after recovery.
    budget_file(tmp_path, {"go-a": {"provider": "opencode-go", "state": "STALE",
                                    "windows": {"5h": dict(budget_window(), state="STALE")}}})
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)

    class RefreshingEngine(FakeEngine):
        def run(self, prompt_file, **kw):
            budget_file(tmp_path, {"go-a": {"provider": "opencode-go", "state": "FRESH",
                                            "windows": {"5h": budget_window()}}})
            return super().run(prompt_file, **kw)

    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: RefreshingEngine(cand["model"]))
    FakeEngine.script = {HAIKU["model"]: "yield"}
    routes_file(tmp_path, {"health": [GO, HAIKU]})
    router.for_role(tmp_path, "health").run(tmp_path / "p.md", env=_env(tmp_path, "k-signal"),
                                            cwd=tmp_path, timeout=5)

    ledger = [json.loads(line) for line in (tmp_path / "engine" / router.LEDGER).read_text().splitlines()]
    assert ledger[0]["key"] == router.candidate_key(HAIKU)   # the choice still used the stale snapshot
    row = signal_store.recorded(tmp_path, router.SIGNAL)
    assert row["state"] == "OK" and row["value"] == "GREEN"  # the signal reads the refreshed file


def test_live_status_reads_the_budget_file_into_policy_rows(tmp_path):
    budget_file(tmp_path, {"go-a": {"provider": "opencode-go", "state": "FRESH",
                                    "windows": {"5h": budget_window(), "7d": budget_window(0.5)}},
                           "minimax-a": {"provider": "minimax-code", "state": "UNREADABLE", "windows": {}}})
    st = router.live_status(tmp_path)
    assert set(st["accounts"]) == {"go-a", "minimax-a"}
    go = st["accounts"]["go-a"]
    assert go["state"] == "FRESH" and go["provider"] == "opencode-go"
    assert [w["window"] for w in go["windows"]] == ["5h", "7d"]
    assert go["windows"][0]["remaining_fraction"] == 0.8
    assert router.choose("health", [GO, MINI], st, {}, NOW_MS)["key"] == router.candidate_key(GO)
    assert router.choose("health", [MINI], st, {}, NOW_MS)["decision"] == "none"


def test_live_status_is_none_when_absent_stale_wrong_schema_or_unreadable(tmp_path):
    row = {"provider": "opencode-go", "state": "FRESH", "windows": {"5h": budget_window()}}
    assert router.live_status(tmp_path) is None                       # absent
    budget_file(tmp_path, {"go-a": row}, schema=2)
    assert router.live_status(tmp_path) is None                       # wrong schema
    budget_file(tmp_path, {"go-a": row}, produced_at=time.time() - 1000.0)
    assert router.live_status(tmp_path) is None                       # older than MAX_AGE_S
    budget_file(tmp_path, {"go-a": row}, produced_at=time.time() + 5.0)
    assert router.live_status(tmp_path) is not None                   # small future skew is readable
    (tmp_path / "engine" / "budget.json").write_text("{not json")
    assert router.live_status(tmp_path) is None


def test_a_free_candidate_needs_no_account_and_keeps_its_thinking(tmp_path):
    import json
    from mishe_tauftauf import engine_router as er
    (tmp_path / "engine").mkdir()
    routes = {"version": 1, "roles": {"docs": [
        {"engine": "omp", "model": "longcat-2.5-free", "account": None, "free": True, "thinking": "low"},
        {"engine": "claude", "model": "claude-haiku-5-5", "account": None}]}}
    (tmp_path / "engine" / "routes.json").write_text(json.dumps(routes))
    loaded = er.load_routes(tmp_path)
    first = loaded["roles"]["docs"][0]
    assert first["free"] is True and first["thinking"] == "low"
    chosen = er.choose("docs", loaded["roles"]["docs"], None, {}, 0.0)
    assert chosen["key"] == "omp:longcat-2.5-free:-"
    routes["roles"]["docs"][0]["account"] = "go-a"
    (tmp_path / "engine" / "routes.json").write_text(json.dumps(routes))
    import pytest
    with pytest.raises(ValueError):
        er.load_routes(tmp_path)


def test_refused_candidate_falls_through_within_same_wake_and_is_cooled(routed):
    FakeEngine.script = {GO["model"]: "refused", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k9"), cwd=routed, timeout=5) == 0
    events = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    assert [e["event"] for e in events] == ["select", "fallback", "select", "outcome"]
    assert events[1]["reason"].startswith("refused:")
    assert events[1]["scope"] == "all"
    assert events[1]["cool_off_s"] == eng.cool_off_ms / 1000
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert router.candidate_key(GO) in cooling
    assert router.candidate_key(MINI) not in cooling


def test_refused_row_names_the_persisted_window_when_a_longer_cooling_exists(routed):
    # _raise_cooling keeps a later existing window, so a refusal's own 1800 s wait does not
    # shorten a longer window another wake recorded for that candidate first. The fallback
    # row must name the persisted window, not the router's shorter request (review finding
    # on release dfb31ddb), or the cool-off detector misses selects in the remaining tail.
    FakeEngine.script = {GO["model"]: "refused-with-longer-cooling", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k9"), cwd=routed, timeout=5) == 0
    rows = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    key = router.candidate_key(GO)
    fallback = next(r for r in rows if r["event"] == "fallback" and r.get("key") == key)
    assert fallback["reason"].startswith("refused:")
    assert fallback["scope"] == "all"
    assert 3500 <= fallback["cool_off_s"] <= 3600


@pytest.mark.parametrize("action,reason", [
    ("refused", "refused:"),
    ("rate-limited-retry-after", "rate limited:"),
    ("daily-free-cap", "rate limited (daily free cap):"),
    ("exhausted", "quota:"),
    ("provider-error", "provider error:"),
])
def test_fallback_row_survives_a_cool_off_state_write_failure(routed, monkeypatch, action, reason):
    # The fallback branches call _cool to name the persisted window in the ledger row. A state
    # write failure there must not escape the except clause before the row is recorded or stop
    # the fall-through to the next candidate (review finding on release 9da1a37ce).
    FakeEngine.script = {GO["model"]: action, MINI["model"]: "yield"}
    calls = []

    def fail_first_save(home, state):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("routing state write failed")

    monkeypatch.setattr(router, "_save_state", fail_first_save)
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "cool-fail"), cwd=routed, timeout=5) == 0
    rows = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    assert [row["event"] for row in rows] == ["select", "fallback", "select", "outcome"]
    fallback = rows[1]
    assert fallback["reason"].startswith(reason)
    assert fallback["cool_error"] == "OSError: routing state write failed"
    assert fallback.get("cool_off_s", 0.0) == 0.0
    assert rows[3]["outcome"] == "yielded"


def test_timeout_outcome_survives_a_cool_off_state_write_failure(routed, monkeypatch):
    # 02fc5ff3a wrapped the timeout branch's _cool_after_failure in an OSError catch so a state
    # write failure still records the outcome and re-raises EngineTimeout (a cut may have acted).
    FakeEngine.script = {GO["model"]: "timeout"}

    def fail_save(home, state):
        raise OSError("routing state write failed")

    monkeypatch.setattr(router, "_save_state", fail_save)
    eng = router.for_role(routed, "health")
    with pytest.raises(EngineTimeout):
        eng.run(routed / "p.md", env=_env(routed, "k-cool-fail-timeout"), cwd=routed, timeout=5)
    rows = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    outcome = rows[-1]
    assert outcome["event"] == "outcome" and outcome["outcome"] == "timeout"
    assert outcome["cool_error"] == "OSError: routing state write failed"
    assert outcome["cool_off_s"] == 0.0 and outcome["repeats"] == 1


def test_no_yield_outcome_survives_a_cool_off_state_write_failure(routed, monkeypatch):
    # The no-yield outcome branch uses the same wrapped _cool_after_failure call: the wake's
    # effect must stay on the ledger even when the routing state cannot be saved.
    FakeEngine.script = {GO["model"]: "exit-no-yield"}

    def fail_save(home, state):
        raise OSError("routing state write failed")

    monkeypatch.setattr(router, "_save_state", fail_save)
    eng = router.for_role(routed, "health")
    eng.run(routed / "p.md", env=_env(routed, "k-cool-fail-noyield"), cwd=routed, timeout=5)
    rows = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    outcome = rows[-1]
    assert outcome["event"] == "outcome" and outcome["outcome"].startswith("no yield")
    assert outcome["cool_error"] == "OSError: routing state write failed"
    assert outcome["cool_off_s"] == 0.0 and outcome["repeats"] == 1


@pytest.mark.parametrize("action,outcome_text", [
    ("spent-after-effect", "quota spent after acting"),
    ("rate-limited-after-effect", "rate limited after acting"),
])
def test_post_effect_outcome_survives_a_cool_off_state_write_failure(routed, monkeypatch, action, outcome_text):
    # 572a2734e routed the spent-quota and stated-rate-limit outcome branches through
    # _cool_safe: the row still records cool_error and cool_off_s 0.0 and the wake does
    # not fall through, because the engine already ran and its effect is unknown.
    FakeEngine.script = {GO["model"]: action, MINI["model"]: "yield"}

    def fail_save(home, state):
        raise OSError("routing state write failed")

    monkeypatch.setattr(router, "_save_state", fail_save)
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k-cool-fail-post"), cwd=routed, timeout=5) == 0
    rows = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    assert [row["event"] for row in rows] == ["select", "outcome"]
    outcome = rows[-1]
    assert outcome_text in outcome["outcome"]
    assert outcome["cool_error"] == "OSError: routing state write failed"
    assert outcome["cool_off_s"] == 0.0


def test_refused_before_effect_reads_error_only_without_tool_calls(tmp_path):
    from mishe_tauftauf import engine_omp
    refused = tmp_path / "refused.out.jsonl"
    refused.write_text(
        '{"type":"agent_start"}\n'
        '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
        '"errorMessage":"400 This Go model is hosted outside Europe"}}\n')
    assert engine_omp.refused_before_effect(refused).startswith("400 This Go model")
    acted = tmp_path / "acted.out.jsonl"
    acted.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[{"type":"toolCall","name":"bash"}],'
        '"stopReason":"error","errorMessage":"later failure"}}\n')
    assert engine_omp.refused_before_effect(acted) is None
    assert engine_omp.refused_before_effect(tmp_path / "missing.out.jsonl") is None


def test_quota_exhausted_account_is_cooled_for_every_role_not_just_one(routed):
    FakeEngine.script = {GO["model"]: "exhausted", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k10"), cwd=routed, timeout=5) == 0
    events = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    assert events[1]["event"] == "fallback" and events[1]["scope"] == "account"
    assert events[1]["reason"].startswith("quota:")
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    go_until = state[router.candidate_key(GO)]
    # the account key is shared by all roles, and holds for the account window (5400 s), not the 1800 s role default
    assert go_until == NOW_MS + 5_400_000
    assert router.role_key("health", router.candidate_key(GO)) not in state
    other = router.choose("docs", [GO, HAIKU], status(**{"go-a": account()}), state, NOW_MS + 1_800_000)
    assert other["key"] == router.candidate_key(HAIKU)


def test_quota_error_text_is_distinguished_from_model_refusal(tmp_path):
    from mishe_tauftauf import engine_omp
    quota = tmp_path / "quota.out.jsonl"
    quota.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
        '"errorMessage":"Token Plan usage limit has been reached (2067) (type=insufficient_balance_error)"}}\n')
    error = engine_omp.refused_before_effect(quota)
    assert engine_omp.is_quota_error(error)
    overdue = tmp_path / "overdue.out.jsonl"
    overdue.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
        '"errorMessage":"403 Access denied due to overdue account '
        '(type=access_denied param=account_overdue)"}}\n')
    assert engine_omp.is_quota_error(engine_omp.refused_before_effect(overdue))
    assert not engine_omp.is_quota_error("400 This Go model is hosted outside Europe")
    # a generic access denial is not a paywall: only the overdue-account strings cool the account
    assert not engine_omp.is_quota_error("403 access_denied: model not enabled for this key")
    assert not engine_omp.is_quota_error(None)

    # Sensenova 429 "token plan entitlement exhausted" (type=quota_exceeded_error) is a spent plan,
    # not a transient rate limit: tgft-wake@docs lost eight docs wakes to it on 2026-12-15 and the
    # router cooled the candidate for one ordinary window each time.
    entitlement = ("429 token plan entitlement exhausted (type=quota_exceeded_error param=8)")
    assert engine_omp.is_quota_error(entitlement)
    assert not engine_omp.is_rate_limit_error(entitlement)


def test_routes_loader_reads_account_cool_off(tmp_path):
    routes_file(tmp_path, {"health": [HAIKU]})
    assert router.load_routes(tmp_path)["account_cool_off_s"] == router.DEFAULT_ACCOUNT_COOL_OFF_S
    d = tmp_path / "engine" / "routes.json"
    d.write_text(json.dumps({"version": 1, "cool_off_s": 1800, "account_cool_off_s": 600,
                             "roles": {"health": [HAIKU]}}))
    assert router.load_routes(tmp_path)["account_cool_off_s"] == 600


def test_quota_spent_after_tool_calls_cools_account_without_fall_through(routed):
    FakeEngine.script = {GO["model"]: "spent-after-effect", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k20"), cwd=routed, timeout=5) == 0
    ledger = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    # no fall-through: the effect may have happened, so only one candidate was run
    assert [e["event"] for e in ledger] == ["select", "outcome"]
    assert "quota spent after acting" in ledger[-1]["outcome"]
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert state[router.candidate_key(GO)] == NOW_MS + 5_400_000


def test_a_named_quota_reset_sets_the_cooloff_end_not_the_flat_default(routed):
    FakeEngine.script = {GO["model"]: "spent-after-effect", MINI["model"]: "yield"}
    reset = NOW_MS / 1000 + 600
    FakeEngine.reset_at = reset
    try:
        eng = router.for_role(routed, "health")
        assert eng.run(routed / "p.md", env=_env(routed, "k21"), cwd=routed, timeout=5) == 0
    finally:
        FakeEngine.reset_at = None
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert state[router.candidate_key(GO)] == reset * 1000



def test_spent_quota_outcome_row_names_the_persisted_window_when_a_longer_cooling_exists(routed):
    # A spent run cools the account for the provider-stated reset, but a longer window another
    # wake recorded first must be kept; the outcome row names the persisted span, not the
    # router's shorter request (review finding #317395).
    reset = NOW_MS / 1000 + 600   # provider states a 10 min reset
    FakeEngine.reset_at = reset

    class Marking(FakeEngine):
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            home = Path(env["MISHE_SEED_HOME"])
            state_path = home / "engine" / router.STATE
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state = json.loads(state_path.read_text()) if state_path.exists() else {}
            state.setdefault("cooling", {})[router.candidate_key(GO)] = NOW_MS + 3_600_000
            state.setdefault("cooled_at", {})
            state_path.write_text(json.dumps(state))
            self.spent = "Provider requested 1800000ms wait. Original error: 402 usage limit (type=insufficient_balance_error)"
            return 0

    FakeEngine.script = {GO["model"]: "spent-after-effect", MINI["model"]: "yield"}
    router.RoutedEngine._build = lambda self, c: Marking(GO["model"]) if c.get("model") == GO["model"] else FakeEngine(c["model"])
    try:
        eng = router.for_role(routed, "health")
        assert eng.run(routed / "p.md", env=_env(routed, "k50"), cwd=routed, timeout=5) == 0
    finally:
        FakeEngine.reset_at = None
        router.RoutedEngine._build = lambda self, cand: FakeEngine(cand["model"])
    ledger = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    key = router.candidate_key(GO)
    outcome = next(r for r in ledger if r["event"] == "outcome" and r.get("key") == key)
    assert "quota spent after acting" in outcome["outcome"]
    assert outcome["cool_off_s"] == 3600.0
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert state[key] == NOW_MS + 3_600_000

def test_spent_quota_reads_structured_provider_errors_only(tmp_path):
    from mishe_tauftauf import engine_omp
    retry = tmp_path / "retry.out.jsonl"
    retry.write_text(
        '{"type":"message_end","message":{"role":"toolResult","content":[{"type":"text",'
        '"text":"insufficient_balance usage limit has been reached"}]}}\n'
        '{"type":"auto_retry_end","success":false,"attempt":1,"finalError":"402 The Token Plan usage limit '
        'has been reached (type=insufficient_balance_error)"}\n')
    assert engine_omp.spent_quota_after_effect(retry).startswith("402 The Token Plan")
    tool_only = tmp_path / "tool_only.out.jsonl"
    tool_only.write_text(
        '{"type":"message_end","message":{"role":"toolResult","content":[{"type":"text",'
        '"text":"402 insufficient_balance in a file we read"}]}}\n')
    assert engine_omp.spent_quota_after_effect(tool_only) is None
    ok = tmp_path / "ok.out.jsonl"
    ok.write_text('{"type":"auto_retry_end","success":true,"attempt":1}\n')
    assert engine_omp.spent_quota_after_effect(ok) is None
    assert engine_omp.spent_quota_after_effect(tmp_path / "missing.out.jsonl") is None


def test_a_rate_limit_is_distinguished_from_a_quota_exhaustion(tmp_path):
    from mishe_tauftauf import engine_omp
    limited = tmp_path / "limited.out.jsonl"
    limited.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error",'
        '"errorMessage":"429 Rate limit exceeded. Please try again later. retry-after-ms=29317000"}}\n')
    error = engine_omp.refused_before_effect(limited)
    assert engine_omp.is_rate_limit_error(error)
    assert not engine_omp.is_quota_error(error)
    assert not engine_omp.is_rate_limit_error("Token Plan usage limit has been reached")
    assert not engine_omp.is_rate_limit_error(None)


def test_rate_limit_after_acting_cools_the_account_for_the_stated_retry_after(routed):
    # docs and health, 2026-12-15 16:53Z/16:58Z: the 429 came after many tool calls, so it was not
    # refusal-class; the ordinary no-yield cool (30 min) let every other role select the account again
    # while the provider kept refusing it for ~7 h.
    FakeEngine.script = {GO["model"]: "rate-limited-after-effect"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k31"), cwd=routed, timeout=5) == 0
    ledger = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    assert [e["event"] for e in ledger] == ["select", "outcome"]
    assert "rate limited after acting" in ledger[-1]["outcome"]
    assert ledger[-1]["scope"] == "account"
    assert ledger[-1]["cool_off_s"] == 25595
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert state == {router.candidate_key(GO): NOW_MS + 25_595_000}

def test_rate_limited_outcome_row_names_the_persisted_window_when_a_longer_cooling_exists(routed):
    # A rate-limited run cools the candidate for the provider-stated retry-after, but a longer
    # window another wake recorded first must be kept; the outcome row names the persisted span,
    # not the router's request (review finding #317395).
    FakeEngine.script = {GO["model"]: "rate-limited-after-effect", MINI["model"]: "yield"}

    class Marking(FakeEngine):
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            home = Path(env["MISHE_SEED_HOME"])
            state_path = home / "engine" / router.STATE
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state = json.loads(state_path.read_text()) if state_path.exists() else {}
            state.setdefault("cooling", {})[router.candidate_key(GO)] = NOW_MS + 40_000_000
            state.setdefault("cooled_at", {})
            state_path.write_text(json.dumps(state))
            self.limited = ("429 Rate limit exceeded. Please try again later. retry-after-ms=25595000\n"
                            "Rate limit exceeded. Please try again later. (type=rate_limit_error)")
            return 0

    router.RoutedEngine._build = lambda self, c: Marking(GO["model"]) if c.get("model") == GO["model"] else FakeEngine(c["model"])
    try:
        eng = router.for_role(routed, "health")
        assert eng.run(routed / "p.md", env=_env(routed, "k51"), cwd=routed, timeout=5) == 0
        assert eng.run(routed / "p.md", env=_env(routed, "k52"), cwd=routed, timeout=5) == 0
    finally:
        router.RoutedEngine._build = lambda self, cand: FakeEngine(cand["model"])
    ledger = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    key = router.candidate_key(GO)
    outcomes = [r for r in ledger if r["event"] == "outcome" and r.get("key") == key]
    last = outcomes[-1]
    assert "rate limited after acting" in last["outcome"]
    assert last["cool_off_s"] == 40000.0
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert state[key] == NOW_MS + 40_000_000



def test_rate_limit_after_acting_stays_short_retry_without_a_stated_delay(routed):
    FakeEngine.script = {GO["model"]: "rate-limited-after-effect-bare"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k32"), cwd=routed, timeout=5) == 0
    ledger = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    assert "repeats" in ledger[-1] and ledger[-1]["scope"] == "all"
    assert ledger[-1]["cool_off_s"] == router.DEFAULT_COOL_OFF_S


def test_rate_limit_after_effect_reads_structured_provider_errors_only(tmp_path):
    from mishe_tauftauf import engine_omp
    retry = tmp_path / "retry.out.jsonl"
    retry.write_text(
        '{"type":"message_end","message":{"role":"toolResult","content":[{"type":"text",'
        '"text":"429 rate limit in a tool output we read"}]}}\n'
        '{"type":"auto_retry_end","success":false,"attempt":1,"finalError":"429 Rate limit exceeded. '
        'Please try again later. retry-after-ms=25595000 (type=rate_limit_error)"}\n')
    assert "retry-after-ms=25595000" in engine_omp.rate_limit_after_effect(retry)
    tool_only = tmp_path / "tool_only.out.jsonl"
    tool_only.write_text(
        '{"type":"message_end","message":{"role":"toolResult","content":[{"type":"text",'
        '"text":"429 rate limit in a file we read"}]}}\n')
    assert engine_omp.rate_limit_after_effect(tool_only) is None
    assert engine_omp.rate_limit_after_effect(tmp_path / "missing.out.jsonl") is None


@pytest.mark.parametrize(("refusal", "scope", "wait_s"), [
    ("rate-limited", "role", router.DEFAULT_RATE_LIMIT_COOL_OFF_S),
    ("rate-limited-retry-after", "account", 21600),
])
def test_rate_limit_scope_controls_the_next_roles_route(routed, monkeypatch, refusal, scope, wait_s):
    shared = GO  # account-bound route: a marker-less refusal stays role-scoped
    fallback = dict(MINI, tier=1)
    routes_file(routed, {"health": [shared, fallback], "docs": [shared, fallback]})
    FakeEngine.script = {shared["model"]: refusal, fallback["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k30"), cwd=routed, timeout=5) == 0
    key = router.candidate_key(shared)
    deadline = NOW_MS + wait_s * 1000
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]

    FakeEngine.script[shared["model"]] = "yield"
    peer = router.for_role(routed, "docs")
    monkeypatch.setattr(router.time, "time", lambda: (deadline - 1000) / 1000)
    assert peer.run(routed / "p.md", env=_env(routed, "peer-before"), cwd=routed, timeout=5) == 0
    monkeypatch.setattr(router.time, "time", lambda: deadline / 1000)
    assert peer.run(routed / "p.md", env=_env(routed, "peer-at"), cwd=routed, timeout=5) == 0

    events = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    selected = {e["wake"]: e["key"] for e in events if e["event"] == "select"}
    assert selected["peer-before"] == (router.candidate_key(fallback) if scope == "account" else key)
    assert selected["peer-at"] == key
    cooling_key = key if scope == "account" else router.role_key("health", key)
    # The role-scoped backoff is jittered inside [half, full] by the wake that hit the
    # rate limit; a provider-stated interval is honoured exactly.
    off_s = cooling[cooling_key] / 1000 - NOW_MS / 1000
    if scope == "role":
        assert wait_s / 2 <= off_s <= wait_s
    else:
        assert cooling == {cooling_key: deadline}
    assert [e["event"] for e in events[:4]] == ["select", "fallback", "select", "outcome"]
    assert events[1]["scope"] == scope
    assert events[1]["cool_off_s"] == pytest.approx(off_s)


def test_a_markerless_429_on_a_shared_free_route_cools_every_role(routed, monkeypatch):
    """One provider credential serves every role: a role-only cool-off lets the next role retry the refusal.

    Measured 2026-12-21: nvidia/thinkingmachines/inkling-2-mini answered 429 to 114/114
    attempts across 13 roles in 24 h; each role's cooling was separate, so every role
    spawned an engine and paid the same refusal after its own window.
    """
    shared = {"engine": "omp", "model": "opencode-go/hungerg-free", "account": None, "free": True}
    fallback = dict(MINI, tier=1)
    routes_file(routed, {"health": [shared, fallback], "docs": [shared, fallback]})
    FakeEngine.script = {shared["model"]: "rate-limited", fallback["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k30"), cwd=routed, timeout=5) == 0
    key = router.candidate_key(shared)
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert list(cooling) == [key], "the free route cools for every role, not only health"
    off_s = cooling[key] / 1000 - NOW_MS / 1000
    assert router.DEFAULT_RATE_LIMIT_COOL_OFF_S / 2 <= off_s <= router.DEFAULT_RATE_LIMIT_COOL_OFF_S

    FakeEngine.script[shared["model"]] = "yield"
    peer = router.for_role(routed, "docs")
    monkeypatch.setattr(router.time, "time", lambda: (NOW_MS + off_s * 1000 - 1000) / 1000)
    assert peer.run(routed / "p.md", env=_env(routed, "peer-before"), cwd=routed, timeout=5) == 0
    monkeypatch.setattr(router.time, "time", lambda: (NOW_MS + off_s * 1000) / 1000)
    assert peer.run(routed / "p.md", env=_env(routed, "peer-at"), cwd=routed, timeout=5) == 0

    events = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    selected = {e["wake"]: e["key"] for e in events if e["event"] == "select"}
    assert selected["peer-before"] == router.candidate_key(fallback)
    assert selected["peer-at"] == key
    assert events[1]["scope"] == "account"


def test_a_shared_free_route_backoff_escalates_across_roles_and_clears_on_success(routed, monkeypatch):
    """One shared key's refusals must escalate the backoff instead of restarting per role.

    Measured 2026-12-21 12:00Z..2026-12-22 07:30Z: 108 marker-less 429s of inkling-2-mini
    across 14 roles, every cool_off_s in [151, 300] s and none escalated, median gap 2 min.
    The shared cooling covered every role after a3a143a58, but the repeat count stayed keyed
    per role and expired with its own jittered wait, so each due role read past=0.
    """
    shared = {"engine": "omp", "model": "opencode-go/hungerg-free", "account": None, "free": True}
    fallback = dict(MINI, tier=1)
    routes_file(routed, {"health": [shared, fallback], "docs": [shared, fallback]})
    clock = {"now": NOW_MS}
    monkeypatch.setattr(router.time, "time", lambda: clock["now"] / 1000)
    FakeEngine.script = {shared["model"]: "rate-limited", fallback["model"]: "yield"}

    def refusal(role, wake):
        eng = router.for_role(routed, role)
        assert eng.run(routed / "p.md", env=_env(routed, wake), cwd=routed, timeout=5) == 0
        rows = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
        return [e for e in rows if e["event"] == "fallback"][-1]["cool_off_s"]

    first = refusal("health", "k40")
    assert 150 <= first <= 300
    # The cooling entry is shared and has expired; another role's refusal must still double.
    clock["now"] = NOW_MS + first * 1000 + 1000
    second = refusal("docs", "k41")
    assert 300 <= second <= 600

    # A successful run on the shared route clears the shared count.
    clock["now"] += second * 1000 + 1000
    FakeEngine.script[shared["model"]] = "yield"
    assert router.for_role(routed, "health").run(
        routed / "p.md", env=_env(routed, "k42"), cwd=routed, timeout=5) == 0
    FakeEngine.script[shared["model"]] = "rate-limited"
    clock["now"] += 1000
    third = refusal("docs", "k43")
    assert 150 <= third <= 300


def test_a_success_before_a_refusal_does_not_clear_the_newer_shared_count(routed, monkeypatch):
    """Review finding on ea51b2c03: an overlapping wake's yield wiped a newer 429 count.

    Wake A starts at T; role B is refused at T+60 s (shared count=1); wake A yields. Without
    the write-time guard the count is popped, and the next role pays a fresh first refusal --
    the herding the shared count exists to stop.
    """
    clock = {"now": NOW_MS}
    monkeypatch.setattr(router.time, "time", lambda: clock["now"] / 1000)
    eng = router.for_role(routed, "health")
    key = "omp:opencode-go/hungerg-free:-"
    clock["now"] = NOW_MS + 60_000
    first = eng.rate_limit_cool_off_ms("health", key, shared=True)
    eng._clear(key, NOW_MS)   # a wake that started before the refusal yields
    assert eng.rate_limit_cool_off_ms("docs", key, shared=True) == 2 * first


def test_a_shared_free_rate_limit_count_ages_out_after_its_history_window(routed, monkeypatch):
    clock = {"now": NOW_MS}
    monkeypatch.setattr(router.time, "time", lambda: clock["now"] / 1000)
    eng = router.for_role(routed, "health")
    key = "omp:opencode-go/hungerg-free:-"
    first = eng.rate_limit_cool_off_ms("health", key, shared=True)
    assert first == router.DEFAULT_RATE_LIMIT_COOL_OFF_S * 1000
    clock["now"] = NOW_MS + router.SHARED_RATE_LIMIT_HISTORY_S * 1000 + 1
    assert eng.rate_limit_cool_off_ms("docs", key, shared=True) == first


def test_the_rate_limit_backoff_doubles_and_resets_after_a_success(routed):
    eng = router.for_role(routed, "health")
    key = router.candidate_key(GO)
    # No wake key: unjittered, so the doubling itself is what is measured.
    first = eng.rate_limit_cool_off_ms("health", key)
    second = eng.rate_limit_cool_off_ms("health", key)
    assert second == 2 * first
    third = eng.rate_limit_cool_off_ms("health", key)
    fourth = eng.rate_limit_cool_off_ms("health", key)
    # The doubling ceiling is the site-wide window, not the 8 h retry-after cap: the
    # self-computed backoff and a provider-stated interval are different policies.
    assert third < fourth == router.MAX_RATE_LIMIT_COOL_OFF_S * 1000 == 1800 * 1000
    eng._clear(key)
    assert eng.rate_limit_cool_off_ms("health", key) == first


def test_an_expired_rate_limit_count_starts_the_next_refusal_at_the_base_window(routed, monkeypatch):
    # Mirror of the timeout rule (b72a3273f): a count whose window expired is a new
    # attempt. Ledger 2026-12-15: counts survived weeks (16250s -> 24076s after 161h
    # idle), leaving the next single refusal at the cap.
    clock = {"now": NOW_MS}
    monkeypatch.setattr(router.time, "time", lambda: clock["now"] / 1000)
    eng = router.for_role(routed, "health")
    key = router.candidate_key(GO)
    first = eng.rate_limit_cool_off_ms("health", key)
    assert eng.rate_limit_cool_off_ms("health", key) == 2 * first  # inside the window: still doubles
    clock["now"] = NOW_MS + 2 * first + 1000  # past the second wait's window
    assert eng.rate_limit_cool_off_ms("health", key) == first


def test_a_legacy_rate_limit_count_without_expiry_reads_as_expired(routed):
    # State written before rate_limit_expiry existed: no expiry means the window already
    # passed, as with legacy timeout counts, never "at the cap forever".
    eng = router.for_role(routed, "health")
    key = router.candidate_key(GO)
    pair = router.role_key("health", key)
    state = routed / "engine" / router.STATE
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"cooling": {}, "cooled_at": {}, "timeouts": {}, "timeout_expiry": {},
                                 "rate_limits": {pair: 9}}))
    base = router.DEFAULT_RATE_LIMIT_COOL_OFF_S * 1000
    assert eng.rate_limit_cool_off_ms("health", key) == base


def test_two_wakes_leaving_one_cool_off_retry_at_different_times(routed):
    """The measured herd: shared cool-offs end together and every role retries together.

    On the routing ledger (2026-11-09..12-14) 24 of 68 post-cool-off bursts had
    more than one role selecting within 2 minutes, and those selects were refused
    again 40-50% of the time against a 0.9% baseline. The jitter must spread two
    wakes' waits while keeping each wake's own wait reproducible.
    """
    eng = router.for_role(routed, "health")
    key = router.candidate_key(GO)
    waits = [eng.rate_limit_cool_off_ms("health", key, wake=f"wake-{n}") for n in range(20)]
    doubles = [router.DEFAULT_RATE_LIMIT_COOL_OFF_S * 1000 * 2 ** n for n in range(20)]
    for wait, double in zip(waits, doubles):
        capped = min(double, router.MAX_RATE_LIMIT_COOL_OFF_S * 1000)
        assert capped / 2 <= wait <= capped
    assert len(set(waits)) > 15, "two wakes must not share a wait"
    eng._clear(key)
    first = eng.rate_limit_cool_off_ms("health", key, wake="wake-7")
    eng._clear(key)
    assert eng.rate_limit_cool_off_ms("health", key, wake="wake-7") == first, "one wake's wait must be reproducible"


def test_a_provider_retry_after_replaces_the_backoff(routed):
    FakeEngine.script = {GO["model"]: "rate-limited-retry-after", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    eng.run(routed / "p.md", env=_env(routed, "k30"), cwd=routed, timeout=5)
    key = router.candidate_key(GO)
    events = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    fallback = events[1]
    assert fallback["event"] == "fallback" and fallback["scope"] == "account"
    # The provider asked for 6 h; the cool-off honors it instead of the 300 s backoff.
    assert fallback["cool_off_s"] == 21600.0
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert state[key] == NOW_MS + 21600000


def test_a_retry_after_above_eight_hours_is_capped(routed):
    FakeEngine.script = {GO["model"]: "rate-limited-retry-after-capped", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    eng.run(routed / "p.md", env=_env(routed, "k30"), cwd=routed, timeout=5)
    events = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    fallback = events[1]
    assert fallback["event"] == "fallback" and fallback["scope"] == "account"
    assert fallback["cool_off_s"] == router.MAX_RETRY_AFTER_COOL_OFF_S
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert state[router.candidate_key(GO)] == NOW_MS + router.MAX_RETRY_AFTER_COOL_OFF_S * 1000


def test_a_daily_free_cap_cools_the_account_for_the_stated_reset(routed):
    """Spontaneous free wakes failed on every free model in turn: the free-models-per-day cap is account-wide."""
    FakeEngine.script = {GO["model"]: "daily-free-cap", MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    eng.run(routed / "p.md", env=_env(routed, "k30"), cwd=routed, timeout=5)
    events = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()]
    fallback = events[1]
    assert fallback["event"] == "fallback" and fallback["scope"] == "account"
    # the provider's reset (about 20.9 h) is honoured up to the one-day quota ceiling, not cut to 8 h
    assert fallback["cool_off_s"] == 75260.565
    state = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert state[router.candidate_key(GO)] == NOW_MS + 75260565
    assert router.role_key("health", router.candidate_key(GO)) not in state


def test_a_daily_free_cap_cools_every_free_route_but_not_paid_siblings(tmp_path, monkeypatch):
    """Reviewer defect: a free candidate has no account, so the cap cooled only itself and the next free
    model failed the same way; a paid route on the same account was cooled although its window is its own."""
    monkeypatch.setattr(router, "live_status", lambda home: status(**{"go-a": account()}))
    monkeypatch.setattr(router.time, "time", lambda: NOW_MS / 1000)
    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: FakeEngine(cand["model"]))
    free_a = {"engine": "omp", "model": "opencode-go/free-a", "account": None, "free": True}
    free_b = {"engine": "omp", "model": "opencode-go/free-b", "account": None, "free": True}
    free_other = {"engine": "omp", "model": "longcat/free-c", "account": None, "free": True}
    paid = {"engine": "omp", "model": "opencode-go/paid", "account": "go-a"}
    FakeEngine.script = {free_a["model"]: "daily-free-cap", paid["model"]: "yield"}
    routes_file(tmp_path, {"health": [free_a, paid, free_b, free_other]})
    eng = router.for_role(tmp_path, "health")
    eng.run(tmp_path / "p.md", env=_env(tmp_path, "k31"), cwd=tmp_path, timeout=5)
    state = json.loads((tmp_path / "engine" / router.STATE).read_text())["cooling"]
    assert state[router.candidate_key(free_a)] == NOW_MS + 75260565
    assert state[router.candidate_key(free_b)] == NOW_MS + 75260565
    assert router.candidate_key(paid) not in state
    assert router.candidate_key(free_other) not in state


def test_a_retry_after_cap_is_separate_from_the_backoff_ceiling(tmp_path):
    """The reviewer defect: the two caps returned to one constant."""
    assert router.MAX_RETRY_AFTER_COOL_OFF_S == 28800
    assert router.MAX_RATE_LIMIT_COOL_OFF_S == 1800
    routes_file(tmp_path, {"health": [HAIKU]})
    routes = router.load_routes(tmp_path)
    assert routes["max_rate_limit_cool_off_s"] == router.MAX_RATE_LIMIT_COOL_OFF_S
    eng = router.RoutedEngine(tmp_path, "health", routes)
    assert eng.rate_limit_cool_off_ms_max == router.MAX_RATE_LIMIT_COOL_OFF_S * 1000


def test_a_candidate_at_its_parallelism_cap_is_skipped_for_the_next_one():
    limited = dict(GO, max_parallel=2)
    st = status(**{"go-a": account()})
    running = {router.candidate_key(GO): 2}
    c = router.choose("health", [limited, HAIKU], st, {}, NOW_MS, running=running)
    assert c["key"] == router.candidate_key(HAIKU)
    assert c["trail"][0]["verdict"] == "at-capacity"
    # below the cap the same candidate is still chosen
    again = router.choose("health", [limited, HAIKU], st, {}, NOW_MS,
                           running={router.candidate_key(GO): 1})
    assert again["key"] == router.candidate_key(limited)


def test_an_interactive_role_keeps_its_own_route_lane_at_the_shared_cap():
    limited = dict(GO, max_parallel=2)
    st = status(**{"go-a": account()})
    running = {router.candidate_key(GO): 2}
    # background role is skipped at its share of the shared cap
    c = router.choose("health", [limited, HAIKU], st, {}, NOW_MS, running=running)
    assert c["key"] == router.candidate_key(HAIKU)
    assert c["trail"][0]["verdict"] == "at-capacity"
    # the interactive speaker keeps its own lane above the shared cap
    speaker = router.choose("speaker", [limited, HAIKU], st, {}, NOW_MS, running=running)
    assert speaker["key"] == router.candidate_key(limited)
    assert speaker["trail"][0]["verdict"] == "eligible"
    assert speaker["trail"][0]["priority_lane"] is True
    assert "interactive priority lane" in speaker["trail"][0]["reason"]


def test_the_parallelism_cap_is_read_from_the_routes_file(tmp_path):
    routes_file(tmp_path, {"health": [dict(GO, max_parallel=2)]})
    loaded = router.load_routes(tmp_path)
    assert loaded["roles"]["health"][0]["max_parallel"] == 2
    d = tmp_path / "engine" / "routes.json"
    d.write_text(json.dumps({"version": 1, "roles": {"health": [dict(GO, max_parallel=0)]}}))
    import pytest
    with pytest.raises(ValueError):
        router.load_routes(tmp_path)


def test_running_candidates_counts_open_selections_from_the_ledger(tmp_path):
    d = tmp_path / "engine"
    d.mkdir(parents=True, exist_ok=True)
    (d / router.LEDGER).write_text(
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "omp:a:-", "wake": "w1"}\n'
        '{"at": "2026-11-10T10:01:00Z", "event": "select", "key": "omp:a:-", "wake": "w2"}\n'
        '{"at": "2026-11-10T10:02:00Z", "event": "outcome", "key": "omp:a:-", "wake": "w1"}\n'
        '{"at": "2026-11-10T10:03:00Z", "event": "select", "key": "omp:b:-", "wake": "w3"}\n')
    now = router._at_ms("2026-11-10T10:04:00Z")
    counts = router.running_candidates(tmp_path, now_ms=now, horizon_s=3600)
    assert counts == {"omp:a:-": 1, "omp:b:-": 1}
    # an attempt with no outcome stops counting once it is older than the horizon
    stale = router.running_candidates(tmp_path, now_ms=now + 7200_000, horizon_s=3600)
    assert stale == {}


def test_running_candidates_expires_an_open_select_at_its_own_ceiling(tmp_path):
    """A never-closed select stops counting at its stamped ceiling, not the site horizon."""
    d = tmp_path / "engine"
    d.mkdir(parents=True, exist_ok=True)
    (d / router.LEDGER).write_text(
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "omp:a:-", "wake": "w1", "ceiling_s": 300}\n'
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "omp:b:-", "wake": "w2"}\n')
    at = router._at_ms("2026-11-10T10:00:00Z")
    # inside its ceiling+grace the stamped select still counts; an unstamped one uses the horizon
    assert router.running_candidates(tmp_path, now_ms=at + 400_000, horizon_s=3600) == {"omp:a:-": 1, "omp:b:-": 1}
    # past 300 s + 120 s grace it expires even though the 3600 s horizon has not passed
    assert router.running_candidates(tmp_path, now_ms=at + 421_000, horizon_s=3600) == {"omp:b:-": 1}
    # a malformed ceiling behaves as unstamped rather than expiring the wake at once
    (d / router.LEDGER).write_text(
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "omp:a:-", "wake": "w1", "ceiling_s": "soon"}\n')
    assert router.running_candidates(tmp_path, now_ms=at + 421_000, horizon_s=3600) == {"omp:a:-": 1}


def test_unexplained_opens_reports_expired_selects_with_no_later_row(tmp_path):
    """A died wake's select is evidence even after it stops counting as running.

    2026-12-13: 105 selects were open, 100 past ceiling+grace, 96 of them with no later row for
    their wake at all -- a wake that died with no outcome, which no detector keyed on outcome
    rows can see. Any later row of the wake -- a retry's select, a fallback or a late outcome --
    explains its select, so only the dead and the still-live-but-expired ones are reported.
    """
    d = tmp_path / "engine"
    d.mkdir(parents=True, exist_ok=True)
    (d / router.LEDGER).write_text(
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "omp:a:-", "wake": "dead", "role": "pub"}\n'
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "omp:b:-", "wake": "retried", "role": "docs"}\n'
        '{"at": "2026-11-10T10:10:00Z", "event": "select", "key": "omp:c:-", "wake": "retried", "role": "docs"}\n'
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "omp:d:-", "wake": "late", "role": "health"}\n'
        '{"at": "2026-11-10T10:20:00Z", "event": "outcome", "key": "omp:d:-", "wake": "late", "role": "health"}\n'
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "omp:e:-", "wake": "live", "role": "pub"}\n')
    at = router._at_ms("2026-11-10T10:00:00Z")
    rows = router.unexplained_opens(tmp_path, now_ms=at + 5000_000, horizon_s=3600)
    assert sorted((role, key, wake) for _at, role, key, wake in rows) == [
        ("docs", "omp:c:-", "retried"), ("pub", "omp:a:-", "dead"), ("pub", "omp:e:-", "live")]
    # inside the horizon nothing has expired yet
    assert router.unexplained_opens(tmp_path, now_ms=at + 100_000, horizon_s=3600) == []



def test_admit_stamps_the_select_with_the_candidates_own_ceiling(routed):
    """The select carries min(candidate cap, site horizon) so expiry uses the attempt's own bound."""
    capped = dict(GO, max_parallel=1, hard_timeout_s=1500)
    Flat = FakeEngine
    Flat.script = {GO["model"]: "yield"}
    routes = {"version": 1, "hard_timeout_s": 4200, "roles": {"health": [capped]}}
    (routed / "engine" / "routes.json").write_text(json.dumps(routes))
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k41"), cwd=routed, timeout=5) == 0
    selects = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
               if json.loads(x)["event"] == "select"]
    assert selects[-1]["ceiling_s"] == 1500.0


def test_admit_does_not_stamp_a_cap_the_run_cannot_reach(routed):
    """A candidate cap below the soft deadline does not shorten the run, so it must not shorten the stamp.

    ``RoutedEngine.hard_cap`` returns None when the cap is not above the soft deadline: the
    engine is cut at the deadline. Stamping the raw 1500 s cap under an 1800 s deadline would
    expire the select at 1620 s (cap plus settling grace) while the wake still runs, dropping a
    live attempt from ``max_parallel`` (2026-12-13: every novice route carries 1500 s).
    """
    capped = dict(GO, max_parallel=1, hard_timeout_s=1500)
    FakeEngine.script = {GO["model"]: "yield"}
    routes = {"version": 1, "hard_timeout_s": 4200, "roles": {"health": [capped]}}
    (routed / "engine" / "routes.json").write_text(json.dumps(routes))
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k42"), cwd=routed, timeout=1800) == 0
    selects = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
               if json.loads(x)["event"] == "select"]
    assert selects[-1]["ceiling_s"] == 1800.0

def test_a_capped_candidate_makes_the_wake_take_the_next_one(routed):
    """The site case: longcat at its cap, so the wake goes to the next candidate instead of failing."""
    capped = dict(GO, max_parallel=2)
    FakeEngine.script = {GO["model"]: "yield", MINI["model"]: "yield"}
    (routed / "engine" / router.LEDGER).write_text(
        '{"at": "2026-11-10T10:00:00Z", "event": "select", "key": "%s", "wake": "other-wake"}\n'
        '{"at": "2026-11-10T10:00:01Z", "event": "select", "key": "%s", "wake": "other-wake-2"}\n'
        % (router.candidate_key(GO), router.candidate_key(GO)))
    routes = {"version": 1, "cool_off_s": 1800, "roles": {"health": [capped, MINI, HAIKU]}}
    (routed / "engine" / "routes.json").write_text(json.dumps(routes))
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k40"), cwd=routed, timeout=5) == 0
    selects = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
               if json.loads(x)["event"] == "select"]
    assert selects[-1]["key"] == router.candidate_key(MINI)


def _cand(model, tier=None):
    c = {"engine": "omp", "model": model, "account": None}
    if tier is not None:
        c["tier"] = tier
    return c


def test_ranking_without_outcomes_keeps_roster_order():
    roster = [_cand("a"), _cand("b"), _cand("c")]
    assert [c["model"] for c in router.rank_candidates(roster, {})] == ["a", "b", "c"]


def test_higher_measured_yield_rate_moves_earlier():
    roster = [_cand("slow"), _cand("good")]
    tally = {"omp:slow:-": {"yielded": 2, "failed": 18}, "omp:good:-": {"yielded": 18, "failed": 2}}
    assert [c["model"] for c in router.rank_candidates(roster, tally)] == ["good", "slow"]


def test_tier_outranks_measured_rate():
    roster = [_cand("backup", tier=1), _cand("primary", tier=0)]
    tally = {"omp:backup:-": {"yielded": 30, "failed": 0}, "omp:primary:-": {"yielded": 1, "failed": 9}}
    assert [c["model"] for c in router.rank_candidates(roster, tally)] == ["primary", "backup"]


def test_repeated_hard_cap_cuts_demote_candidate_but_do_not_cross_tiers():
    roster = [_cand("cut", tier=0), _cand("peer", tier=0), _cand("backup", tier=1)]
    tally = {
        # Without the cut penalty, cut scores 9/12=.75 and edges peer at 8/12=.667.
        # Two hard-cap cuts reduce it below the comparable yielding peer.
        "omp:cut:-": {"yielded": 8, "failed": 2, "cuts": 2},
        "omp:peer:-": {"yielded": 7, "failed": 3},
        # Tier precedence remains stronger than any measured rate or cut history.
        "omp:backup:-": {"yielded": 30, "failed": 0},
    }
    assert [c["model"] for c in router.rank_candidates(roster, tally)] == ["peer", "cut", "backup"]


def test_equal_rates_keep_roster_order_and_inputs_are_not_mutated():
    roster = [_cand("x"), _cand("y")]
    before = [dict(c) for c in roster]
    tally = {"omp:x:-": {"yielded": 5, "failed": 5}, "omp:y:-": {"yielded": 5, "failed": 5}}
    assert [c["model"] for c in router.rank_candidates(roster, tally)] == ["x", "y"]
    assert roster == before


def test_outcome_tally_counts_only_outcome_rows_by_key():
    rows = [
        {"event": "select", "key": "omp:m:-"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "yielded"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "no yield (exit 1)"},
        {"event": "outcome", "outcome": "yielded"},
        "not a row",
    ]
    assert router.outcome_tally(rows) == {"omp:m:-": {"yielded": 1, "failed": 2, "cuts": 0}}


def test_outcome_tally_counts_hard_cap_timeouts_as_cuts():
    rows = [
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "reason": "exceeded 4200s (hard cap)"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "reason": "exceeded 1800s (no output for 300s)"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "no yield (exit 1)", "reason": "hard cap reached before yield"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "yielded"},
    ]
    assert router.outcome_tally(rows) == {"omp:m:-": {"yielded": 1, "failed": 3, "cuts": 2}}


def test_outcome_tally_counts_soft_deadline_timeouts_as_cuts():
    rows = [
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "cut": "soft_deadline",
         "reason": "exceeded 1800s"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "cut": "hard_cap",
         "reason": "exceeded 2100s (hard cap)"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "cut": "first_output",
         "reason": "no first output within 120s"},
    ]
    assert router.outcome_tally(rows) == {"omp:m:-": {"yielded": 0, "failed": 3, "cuts": 2}}


def test_outcome_tally_counts_idle_gap_timeouts_as_cuts():
    # idle_gap only fires past the soft deadline (engine_process idle_cut), so a silent run cut
    # that way spent the whole slot: the 2026-12-20 tokenrouter rows were 1800 s wakes whose
    # last output was 1798 s earlier, not 300 s silences.
    rows = [
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "cut": "idle_gap",
         "reason": "exceeded 1800s (no output for 300s)"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "cut": "tool_wait_grace",
         "reason": "exceeded 1800s (a tool wait ran past its 600s grace)"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "yielded"},
    ]
    assert router.outcome_tally(rows) == {"omp:m:-": {"yielded": 1, "failed": 2, "cuts": 1}}


def test_outcome_tally_prefers_the_recorded_cut_over_the_reason_text():
    rows = [
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "cut": "hard_cap",
         "reason": "exceeded 3300s"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "cut": "first_output",
         "reason": "no first output within 120s"},
        # A recorded non-cap cut is not a slot burn even if the text mentions the cap.
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "cut": "stall",
         "reason": "silent 600s before the 2100s hard cap deadline (no live child)"},
        # Older rows have no cut field and keep the reason fallback.
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "reason": "exceeded 2100s (hard cap)"},
    ]
    assert router.outcome_tally(rows) == {"omp:m:-": {"yielded": 0, "failed": 4, "cuts": 2}}


def test_outcome_tally_ages_failures_when_given_a_clock():
    day = router.FAILURE_HALF_LIFE_S * 1000
    now = 1_800_000_000_000
    def at(age_ms):
        from datetime import datetime, timezone
        return datetime.fromtimestamp((now - age_ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "at": at(60_000)},
        {"event": "outcome", "key": "omp:m:-", "outcome": "no yield (exit 1)", "at": at(3 * day)},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout"},  # no timestamp: stays recent
        {"event": "outcome", "key": "omp:m:-", "outcome": "yielded", "at": at(10 * day)},
    ]
    slot = router.outcome_tally(rows, now_ms=now)["omp:m:-"]
    assert slot["yielded"] == 1
    assert slot["failed_recent"] == 2
    assert abs(slot["failed_old"] - 0.125) < 1e-9  # 3 half-lives old
    assert abs(slot["failed"] - 2.125) < 1e-9


def test_rank_candidates_lets_a_recovered_key_outrank_a_recently_failing_peer():
    roster = [{"engine": "omp", "model": "old-burst", "account": None},
              {"engine": "omp", "model": "fresh-burst", "account": None}]
    tally = {
        # Plain totals favour fresh-burst (5 failures vs 8); the aged weight favours old-burst
        # (4 vs 5), which is what recovering from an old burst should do.
        "omp:old-burst:-": {"yielded": 5, "failed": 8.0, "cuts": 0, "failed_recent": 0, "failed_old": 4.0},
        "omp:fresh-burst:-": {"yielded": 5, "failed": 5.0, "cuts": 0, "failed_recent": 5, "failed_old": 0},
    }
    assert [c["model"] for c in router.rank_candidates(roster, tally)] == ["old-burst", "fresh-burst"]
    plain = {"omp:old-burst:-": {"yielded": 5, "failed": 8}, "omp:fresh-burst:-": {"yielded": 5, "failed": 5}}
    assert [c["model"] for c in router.rank_candidates(roster, plain)] == ["fresh-burst", "old-burst"]


def test_outcome_tally_ages_full_slot_cuts_with_the_failure_half_life():
    day = router.FAILURE_HALF_LIFE_S * 1000
    now = 1_800_000_000_000
    def at(age_ms):
        from datetime import datetime, timezone
        return datetime.fromtimestamp((now - age_ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout",
         "cut": "hard_cap", "at": at(60_000)},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout",
         "reason": "hard cap", "at": at(3 * day)},
        {"event": "outcome", "key": "omp:m:-", "outcome": "no yield (exit 1)", "at": at(3 * day)},
    ]
    slot = router.outcome_tally(rows, now_ms=now)["omp:m:-"]
    assert slot["cuts_recent"] == 1
    assert abs(slot["cuts_old"] - 0.125) < 1e-9  # three half-lives old
    assert abs(slot["cuts"] - 1.125) < 1e-9
    assert abs(slot["failed"] - 1.25) < 1e-9


def test_rank_candidates_lets_a_recovered_cut_key_outrank_a_fresh_cut():
    roster = [{"engine": "omp", "model": "old-cut", "account": None},
              {"engine": "omp", "model": "fresh-cut", "account": None}]
    # Same yielded and failure weight; only the cut penalty differs. The raw cuts fallback
    # still says 4 for old-cut while its aged cut weight is 0.25.
    tally = {
        "omp:old-cut:-": {"yielded": 5, "failed": 1.0, "cuts": 4.0,
                          "failed_recent": 0, "failed_old": 1.0,
                          "cuts_recent": 0, "cuts_old": 0.25},
        "omp:fresh-cut:-": {"yielded": 5, "failed": 1.0, "cuts": 2.0,
                            "failed_recent": 1, "failed_old": 0,
                            "cuts_recent": 2, "cuts_old": 0},
    }
    assert [c["model"] for c in router.rank_candidates(roster, tally)] == ["old-cut", "fresh-cut"]
    plain = {
        "omp:old-cut:-": {"yielded": 5, "failed": 1.0, "cuts": 4.0},
        "omp:fresh-cut:-": {"yielded": 5, "failed": 1.0, "cuts": 2.0},
    }
    assert [c["model"] for c in router.rank_candidates(roster, plain)] == ["fresh-cut", "old-cut"]


def test_the_tier_is_read_from_the_routes_file_and_must_be_a_non_negative_int(tmp_path):
    routes_file(tmp_path, {"steward": [dict(GO, tier=1), dict(MINI, tier=0)]})
    cands = router.load_routes(tmp_path)["roles"]["steward"]
    assert [c["tier"] for c in cands] == [1, 0]
    for bad in (-1, True, "1", 1.5):
        d = tmp_path / "engine" / "routes.json"
        d.write_text(json.dumps({"version": 1, "roles": {"steward": [dict(GO, tier=bad)]}}))
        with pytest.raises(ValueError):
            router.load_routes(tmp_path)


def test_a_tier_mapped_candidate_ranks_after_a_tier_zero_one_even_with_stale_failures(tmp_path):
    roster = [_cand("backup", tier=1), _cand("primary", tier=0)]
    tally = {"omp:primary:-": {"yielded": 0, "failed": 30}, "omp:backup:-": {"yielded": 1, "failed": 0}}
    assert [c["model"] for c in router.rank_candidates(roster, tally)] == ["primary", "backup"]


def test_outcome_tally_window_drops_old_failures_and_keeps_recent_ones():
    now = time.time() * 1000
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now / 1000 - 3 * 86400))
    new = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now / 1000 - 3600))
    rows = [
        {"event": "outcome", "key": "omp:m:-", "outcome": "no yield (exit 1)", "at": old},
        {"event": "outcome", "key": "omp:m:-", "outcome": "yielded", "at": new},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout"},
    ]
    assert router.outcome_tally(rows) == {"omp:m:-": {"yielded": 1, "failed": 2, "cuts": 0}}
    since = now - 24 * 3600 * 1000
    assert router.outcome_tally(rows, since_ms=since) == {"omp:m:-": {"yielded": 1, "failed": 0, "cuts": 0}}


def test_the_live_selection_and_the_signal_both_use_the_ranker(routed):
    """The router runs the ranker's first candidate, not the roster's, and the signal agrees.

    GO has a perfect ledger rate but sits in tier 1; MINI is tier 0 with a bad rate. The tier wins,
    so both the wake that runs and the ``engine-routing`` signal's ``selected`` must name MINI.
    """
    routes_file(routed, {"health": [dict(GO, tier=1), dict(MINI, tier=0), dict(HAIKU, tier=2)]})
    at = router._iso(NOW_MS - 3600_000)
    rows = ([{"at": at, "event": "outcome", "key": router.candidate_key(GO), "outcome": "yielded"}] * 5
            + [{"at": at, "event": "outcome", "key": router.candidate_key(MINI), "outcome": "no yield (exit 1)"}] * 5)
    (routed / "engine" / router.LEDGER).write_text("".join(json.dumps(r) + "\n" for r in rows))
    FakeEngine.script = {MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k50"), cwd=routed, timeout=5) == 0
    selects = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
               if json.loads(x)["event"] == "select"]
    assert selects[-1]["key"] == router.candidate_key(MINI)
    result = router.assess(router.load_routes(routed), router.live_status(routed),
                           router._load_state(routed)["cooling"], NOW_MS,
                           tally=router.measured_tally(routed, now_ms=NOW_MS))
    assert result["roles"]["health"]["selected"] == router.candidate_key(MINI)


def test_measured_rate_breaks_a_tie_inside_one_tier(routed):
    """Equal tiers: the candidate that yields more in the trailing window is selected first."""
    routes_file(routed, {"health": [dict(GO, tier=0), dict(MINI, tier=0), HAIKU]})
    at = router._iso(NOW_MS - 3600_000)
    rows = ([{"at": at, "event": "outcome", "key": router.candidate_key(GO), "outcome": "no yield (exit 1)"}] * 5
            + [{"at": at, "event": "outcome", "key": router.candidate_key(MINI), "outcome": "yielded"}] * 5)
    (routed / "engine" / router.LEDGER).write_text("".join(json.dumps(r) + "\n" for r in rows))
    FakeEngine.script = {MINI["model"]: "yield"}
    eng = router.for_role(routed, "health")
    assert eng.run(routed / "p.md", env=_env(routed, "k51"), cwd=routed, timeout=5) == 0
    selects = [json.loads(x) for x in (routed / "engine" / router.LEDGER).read_text().splitlines()
               if json.loads(x)["event"] == "select"]
    assert selects[-1]["key"] == router.candidate_key(MINI)


SOL = {"engine": "codex", "model": "gpt-6.2-sol", "account": "codex-a"}


def test_candidate_without_an_account_names_that_not_a_missing_registry_row():
    """An account-less route can never have a registry row; the reason must say so, not name None."""
    st = status(**{"codex-a": account(provider="openai-codex", remaining=0.50)})
    ok, reason = router._eligible("novice", {"engine": "omp", "model": "nvidia/qwen/qwen4-35b-a3b",
                                             "account": None}, st, NOW_MS)
    assert ok is False
    assert reason == "no account named (the route declares no account and reads no window)"
    assert router._eligible("steward", dict(SOL, account="go-z"), st, NOW_MS)[1] == "go-z is not in the account registry"


def test_reserve_pct_is_per_candidate_validated_and_defaults_to_the_policy_reserve(tmp_path):
    st = status(**{"codex-a": account(provider="openai-codex", remaining=0.10)})
    assert router._eligible("steward", SOL, st, NOW_MS)[0] is False                      # 10% left < default 15%
    assert router._eligible("steward", dict(SOL, reserve_pct=0.05), st, NOW_MS)[0] is True
    assert router._eligible("steward", dict(SOL, reserve_pct=0.12), st, NOW_MS)[0] is False
    low = status(**{"codex-a": account(provider="openai-codex", remaining=0.03)})
    assert router._eligible("steward", dict(SOL, reserve_pct=0.05), low, NOW_MS)[0] is False   # the smaller reserve still holds
    routes_file(tmp_path, {"steward": [dict(SOL, reserve_pct=0.05)]})
    assert router.load_routes(tmp_path)["roles"]["steward"][0]["reserve_pct"] == 0.05
    for bad in (-0.1, 1, True, "0.05"):
        routes_file(tmp_path, {"steward": [dict(SOL, reserve_pct=bad)]})
        with pytest.raises(ValueError, match="invalid reserve_pct"):
            router.load_routes(tmp_path)


def test_admit_keeps_a_one_slot_free_route_to_one_of_two_concurrent_wakes(tmp_path, monkeypatch):
    # Replay (steward-idle-routing-20261121): two full idle wakes read zero running wakes, both chose the
    # max_parallel=1 free route and both appended a select. The count, choice and append now share the
    # routing lock; the slow count widens the window that used to let both wakes through.
    real_running = router.running_candidates

    def slow_running(*args, **kwargs):
        time.sleep(0.3)
        return real_running(*args, **kwargs)

    monkeypatch.setattr(router, "running_candidates", slow_running)
    free = {"engine": "omp", "model": "free/one-slot", "account": None, "free": True, "max_parallel": 1}

    def admit(wake):
        return router._admit(tmp_path, "idle", [free], status=None, now_ms=time.time() * 1000,
                             exclude=frozenset(), horizon_s=3600, soft_s=1800, event={"wake": wake, "tried": []})

    with ThreadPoolExecutor(max_workers=2) as pool:
        choices = [pool.submit(admit, w).result(timeout=10) for w in ("wake-a", "wake-b")]
    selected = [c for c in choices if c["candidate"] is not None]
    assert len(selected) == 1
    refused = next(c for c in choices if c["candidate"] is None)
    assert any(t.get("verdict") == "at-capacity" for t in refused["trail"])
    selects = [json.loads(line) for line in (tmp_path / "engine" / router.LEDGER).read_text().splitlines()
               if '"select"' in line]
    assert len(selects) == 1


DAY_MS = 24 * 3600 * 1000


def paced_account(remaining, left_fraction, duration_ms=7 * DAY_MS):
    reset = router._iso(NOW_MS + left_fraction * duration_ms)
    return {"state": "FRESH", "provider": "openai-codex", "reason": None,
            "windows": [{"limit": "rolling-7d", "window": "7d", "remaining_fraction": remaining,
                         "reset_at": reset, "duration_ms": duration_ms, "provider_status": None, "state": "FRESH"}]}


def test_pace_floor_is_the_time_share_left_in_long_windows_only():
    weekly = paced_account(0.5, 0.36)["windows"][0]
    short = paced_account(0.5, 0.36, duration_ms=5 * 3600 * 1000)["windows"][0]
    assert router.pace_floor(weekly, NOW_MS) == pytest.approx(0.36, abs=1e-3)
    assert router.pace_floor(short, NOW_MS) == 0.0
    assert router.pace_floor({"reset_at": RESET}, NOW_MS) == 0.0
    assert router.pace_floor(dict(weekly, reset_at=router._iso(NOW_MS)), NOW_MS) == 0.0


def test_a_paced_candidate_waits_when_ahead_of_pace_and_an_important_lane_still_runs():
    st = status(**{"codex-a": paced_account(remaining=0.18, left_fraction=0.36)})    # 18% quota, 36% time left
    terra = {"engine": "codex", "model": "gpt-6.1-terra", "account": "codex-a"}
    assert router._eligible("docs", dict(terra, pace=True), st, NOW_MS)[0] is False
    assert router._eligible("steward", dict(SOL, reserve_pct=0.05), st, NOW_MS)[0] is True
    ahead = status(**{"codex-a": paced_account(remaining=0.60, left_fraction=0.36)})
    assert router._eligible("docs", dict(terra, pace=True), ahead, NOW_MS)[0] is True


def test_a_paced_candidate_holds_when_the_weekly_reading_is_absent():
    short_only = paced_account(remaining=0.20, left_fraction=0.43, duration_ms=5 * 3600 * 1000)
    st = status(**{"codex-a": short_only})    # 5h window only, as a fresh rollout can report it
    terra = {"engine": "codex", "model": "gpt-6.1-terra", "account": "codex-a"}
    ok, reason = router._eligible("docs", dict(terra, pace=True), st, NOW_MS)
    assert ok is False and "weekly reading absent" in reason
    assert router._eligible("docs", dict(terra), st, NOW_MS)[0] is True


@pytest.mark.parametrize(
    ("weekly_remaining", "weekly_state", "expected"),
    [
        (0.18, "FRESH", HAIKU),
        (0.60, "FRESH", SOL),
        (0.60, "STALE", HAIKU),
        (float("nan"), "FRESH", HAIKU),
    ],
)
def test_pacing_reads_budget_file_and_applies_only_to_long_windows(
    tmp_path, weekly_remaining, weekly_state, expected
):
    # The short window exceeds its normal reserve but is below the weekly pace floor.
    budget_file(tmp_path, {"codex-a": {
        "provider": "openai-codex", "state": "FRESH",
        "windows": {"5h": budget_window(0.20), "7d": budget_window(
            weekly_remaining, reset_in_s=3 * 86400, state=weekly_state
        )},
    }})
    routes_file(tmp_path, {"docs": [dict(SOL, pace=True), HAIKU]})
    routes = router.load_routes(tmp_path)["roles"]
    live = router.live_status(tmp_path)
    decision = router.choose("docs", routes["docs"], live, {}, time.time() * 1000)
    assert decision["key"] == router.candidate_key(expected)


def test_pace_is_validated_and_kept_by_load_routes(tmp_path):
    routes_file(tmp_path, {"docs": [dict(SOL, pace=True)]})
    assert router.load_routes(tmp_path)["roles"]["docs"][0]["pace"] is True
    routes_file(tmp_path, {"docs": [dict(SOL, pace="yes")]})
    with pytest.raises(ValueError, match="invalid pace"):
        router.load_routes(tmp_path)


def test_a_candidate_with_a_longer_cut_is_told_its_own_time_budget(tmp_path, monkeypatch):
    """The prompt is built before the engine is chosen and states the earliest cut of any candidate."""
    long = {"engine": "omp", "model": "local/slow", "account": None, "free": True, "hard_timeout_s": 4200}
    short = {"engine": "claude", "model": "claude-haiku-5-5", "account": None, "hard_timeout_s": 2100}
    routes_file(tmp_path, {"pub": [long, short]})
    data = json.loads((tmp_path / "engine" / router.ROUTES).read_text())
    data["hard_timeout_s"] = 4200
    (tmp_path / "engine" / router.ROUTES).write_text(json.dumps(data))
    prompt = tmp_path / "p.md"
    prompt.write_text("This wake is cut at 35 minutes of engine time.\n")
    seen = []

    class Recorder:
        def __init__(self, cand):
            self.model = cand["model"]

        def run(self, prompt_file, **kwargs):
            seen.append((self.model, prompt_file.read_text()))
            if self.model == "local/slow":
                raise router.EngineNotStarted("down")
            return 0

    monkeypatch.setattr(router.RoutedEngine, "_build", lambda self, cand: Recorder(cand))
    router.RoutedEngine(tmp_path, "pub", router.load_routes(tmp_path)).run(
        prompt, env=_env(tmp_path, "k-budget"), cwd=tmp_path, timeout=1800)
    assert [model for model, _ in seen] == ["local/slow", "claude-haiku-5-5"]
    assert "cut at 70 minutes" in seen[0][1] and "yield by minute 65" in seen[0][1]
    # The fallback candidate has the cut the prompt already states: the correction must not carry over.
    assert seen[1][1] == "This wake is cut at 35 minutes of engine time.\n"
    terminal = [e for e in router.ledger_events(tmp_path / "engine" / router.LEDGER)
                if e["event"] in ("fallback", "outcome")]
    assert [(e["event"], e["ceiling_s"]) for e in terminal] == [
        ("fallback", 4200), ("outcome", 2100),
    ]


def test_observe_subscribes_steward_with_reoffer(tmp_path):
    home = tmp_path
    result = {"state": "UNKNOWN", "reason": "stale windows: codex-a", "roles": {}, "cooled": []}
    router.observe(home, result, now=time.time())
    router.observe(home, result, now=time.time())
    entry = signal_store.registry(home)[router.SIGNAL]
    assert entry["subscribers"] == ["steward"]
    assert entry["max_age"] == router.SIGNAL_MAX_AGE
    assert entry.get("reoffer") == router.SIGNAL_REOFFER_S

def test_red_routing_reading_carries_its_cause(tmp_path):
    # assess() computes the reason ("no working candidate for ..."); observe() dropped it on
    # the RED branch, so the dashboard showed a RED engine-routing with no cause recorded.
    home = tmp_path
    result = {"state": "RED", "reason": "no working candidate for docs", "roles": {}, "cooled": []}
    router.observe(home, result, now=time.time())
    reading = signal_store.read(home, router.SIGNAL, now=time.time())
    assert reading.value == "RED" and reading.reason == "no working candidate for docs"


def test_measured_tally_reads_the_ledger_once_per_change(tmp_path, monkeypatch):
    """Admission runs per owed role; the ledger is re-decoded only when its stat changes."""
    (tmp_path / "engine").mkdir(exist_ok=True)
    ledger = tmp_path / "engine" / router.LEDGER
    now_ms = 1_800_000_000_000.0
    rows = [{"event": "outcome", "key": "a", "ts_ms": now_ms - 1000, "status": "yielded"},
            {"event": "outcome", "key": "a", "ts_ms": now_ms - 999_999_999, "status": "failed", "reason": "old"},
            {"event": "choice", "key": "a"}]
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))
    router._LEDGER_ROWS_CACHE.clear()

    decoded = []
    real = router.ledger_events
    monkeypatch.setattr(router, "ledger_events", lambda p, *a, **k: (decoded.append(p), real(p, *a, **k))[1])

    first = router.measured_tally(tmp_path, now_ms=now_ms)
    again = router.measured_tally(tmp_path, now_ms=now_ms)
    assert first == again
    assert len(decoded) == 1, "a second tally on an unchanged ledger must not re-read it"

    # admission reads the ledger twice (open selections and tally): the second reader reuses the decode
    assert router.running_candidates(tmp_path, now_ms=now_ms, horizon_s=3600) == {}
    assert len(decoded) == 1, "running_candidates must reuse the cached decode"

    # the window is applied after the cache: a later clock drops the old failure without a re-read
    later = router.measured_tally(tmp_path, now_ms=now_ms + 1000)
    assert len(decoded) == 1
    assert later == router.outcome_tally(real(ledger), since_ms=now_ms + 1000 - router.TALLY_WINDOW_S * 1000)

    # an append changes the stat signature and is seen at once
    with ledger.open("a") as handle:
        handle.write(json.dumps({"event": "outcome", "key": "a", "ts_ms": now_ms, "status": "failed"}) + "\n")
    changed = router.measured_tally(tmp_path, now_ms=now_ms)
    assert len(decoded) == 2
    assert changed == router.outcome_tally(real(ledger), since_ms=now_ms - router.TALLY_WINDOW_S * 1000)


def test_success_that_started_before_a_no_yield_cool_off_does_not_clear_it(routed):
    # An overlapping wake's yield must not erase a cool-off written after that wake started.
    eng = router.for_role(routed, "health")
    started = NOW_MS - 60_000
    failed_at = NOW_MS - 1_000
    eng._cool(GO, failed_at, off_ms=1_800_000)
    eng._clear(router.candidate_key(GO), started)
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    assert router.candidate_key(GO) in cooling


def test_success_started_after_a_cool_off_still_clears_it(routed):
    eng = router.for_role(routed, "health")
    eng._cool(GO, NOW_MS - 60_000, off_ms=1_800_000)
    eng._clear(router.candidate_key(GO), NOW_MS - 1_000)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert router.candidate_key(GO) not in state["cooling"]
    assert router.candidate_key(GO) not in state["cooled_at"]


def test_a_later_shorter_cool_off_does_not_shorten_an_active_longer_one(routed):
    # Two roles refused by one shared account draw different jittered waits; the shorter
    # refusal must not let the shared key expire before the longer window it already had.
    routes_file(routed, {"docs": [GO], "discover": [GO]})
    docs = router.for_role(routed, "docs")
    discover = router.for_role(routed, "discover")
    key = router.candidate_key(GO)
    docs._cool(GO, NOW_MS, off_ms=1_800_000)
    discover._cool(GO, NOW_MS + 6_000, off_ms=900_000)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["cooling"][key] == NOW_MS + 1_800_000
    assert state["cooled_at"][key] == NOW_MS + 6_000

    # A success that started before the shorter refusal cannot clear the shared entry,
    # even though the longer window's end predates that refusal.
    docs._clear(key, NOW_MS + 3_000)
    assert json.loads((routed / "engine" / router.STATE).read_text())["cooling"][key] == NOW_MS + 1_800_000

    # A genuinely longer later window still extends the same key.
    discover._cool(GO, NOW_MS + 10_000, off_ms=2_000_000)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["cooling"][key] == NOW_MS + 2_010_000
    assert state["cooled_at"][key] == NOW_MS + 10_000

def test_a_later_shorter_cool_off_does_not_move_the_self_cooling_mark(routed):
    # The active window's author owns the mark: a shorter newer refusal returns early
    # from _raise_cooling and must neither pop a stated mark nor add an unmarked one,
    # else cooling_reset would wait out a self-computed backoff as if provider-stated
    # (the 9fabe6b75f0e defect) or drop a genuine provider reset.
    routes_file(routed, {"docs": [GO], "discover": [GO]})
    docs = router.for_role(routed, "docs")
    discover = router.for_role(routed, "discover")
    key = router.candidate_key(GO)
    # docs writes a provider-stated long window: pops the mark.
    docs._cool(GO, NOW_MS, off_ms=1_800_000, stated=True)
    # discover's shorter unmarked refusal is later in at but shorter: early return.
    discover._cool(GO, NOW_MS + 6_000, off_ms=900_000, stated=False)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["cooling"][key] == NOW_MS + 1_800_000
    assert state["cooled_at"][key] == NOW_MS + 6_000
    assert key not in state["self_cooling"], "shorter unmarked refusal must not mark the active stated window"

    # Inverse: a stated refusal must not pop a mark left by the active unmarked window.
    state["self_cooling"][key] = True
    (routed / "engine" / router.STATE).write_text(json.dumps(state))
    docs2 = router.for_role(routed, "docs")
    docs2._cool(GO, NOW_MS + 12_000, off_ms=600_000, stated=True)
    state = json.loads((routed / "engine" / router.STATE).read_text())
    assert state["cooling"][key] == NOW_MS + 1_800_000
    assert key in state["self_cooling"], "shorter stated refusal must not pop the active unmarked mark"
def _retry_after_failure(routed, role="health", times=3):
    """Write the self-computed failure doubling `times` times (30 min, 1 h, 2 h)."""
    eng = router.for_role(routed, role)
    for i in range(times):
        eng._cool_after_failure(eng.candidates[0],
                                NOW_MS + i * (router.SAME_OUTAGE_S * 1000 + 1000),
                                timed_out=True)
    return eng


def test_a_timeout_doubling_is_not_a_provider_reset(routed):
    """The 7200 s timeout window is an ordinary retry, not a 2 h engine-wait.

    `_cool_after_failure` doubles up to four windows (30 min..2 h) in the same cooling
    table as a provider-stated quota reset; `cooling_reset` must wait only for the
    latter, or a cut candidate parks the role for two hours instead of a recheck.
    """
    routes_file(routed, {"health": [GO]})
    eng = _retry_after_failure(routed)
    cooling = json.loads((routed / "engine" / router.STATE).read_text())["cooling"]
    # the third failure is the 2 h window, global (repeat >= 2)
    last = NOW_MS + 2 * (router.SAME_OUTAGE_S * 1000 + 1000)
    assert cooling[router.candidate_key(GO)] - last == 7_200_000
    assert eng.cooling_reset(now=NOW_MS / 1000) is None


def test_stale_role_timeout_is_not_a_provider_reset_below_timeout_bound(routed):
    routes_file(routed, {"health": [GO]})
    eng = _retry_after_failure(routed)
    # A deployment may configure the provider-reset bound below its timeout window.
    eng.rate_limit_cool_off_ms_max = 900_000
    assert eng.cooling_reset(now=NOW_MS / 1000) is None


def test_a_provider_stated_daily_cap_is_waiting_reset(routed):
    # The provider-stated daily free cap cools for the stated reset, not the failure doubling.
    eng = router.for_role(routed, "health")
    eng._cool(GO, NOW_MS, off_ms=router.MAX_QUOTA_COOL_OFF_S * 1000, force=True, stated=True)
    for cand in eng.candidates[1:]:
        eng._cool(cand, NOW_MS, off_ms=router.MAX_QUOTA_COOL_OFF_S * 1000, force=True, stated=True)
    assert eng.cooling_reset(now=NOW_MS / 1000) == (NOW_MS + router.MAX_QUOTA_COOL_OFF_S * 1000) / 1000


def test_cooling_reset_needs_every_candidate_out(routed):
    # One candidate cooling on a stated reset while another is free is not a wait.
    eng = router.for_role(routed, "health")
    eng._cool(GO, NOW_MS, off_ms=router.MAX_QUOTA_COOL_OFF_S * 1000, stated=True)
    assert eng.cooling_reset(now=NOW_MS / 1000) is None
    for cand in eng.candidates[1:]:
        eng._cool(cand, NOW_MS, off_ms=router.MAX_QUOTA_COOL_OFF_S * 1000, force=True, stated=True)
    assert eng.cooling_reset(now=NOW_MS / 1000) == (NOW_MS + router.MAX_QUOTA_COOL_OFF_S * 1000) / 1000



def test_legacy_record_without_marker_is_read_and_written(routed):
    """A state written before ``self_cooling`` existed: its timeout doubling is still no reset,
    and the first write after the upgrade must not fail on the missing marker table."""
    routes_file(routed, {"health": [GO]})
    eng = router.for_role(routed, "health")
    key = router.candidate_key(GO)
    path = routed / "engine" / router.STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "cooling": {key: NOW_MS + 7_200_000}, "cooled_at": {key: NOW_MS},
        "timeouts": {key: 3}, "timeout_expiry": {key: NOW_MS + 7_200_000},
    }), encoding="utf-8")
    assert eng.cooling_reset(now=NOW_MS / 1000) is None
    eng._cool(GO, NOW_MS, force=True)
    eng._cool(GO, NOW_MS, off_ms=router.MAX_QUOTA_COOL_OFF_S * 1000, force=True, stated=True)
    assert eng.cooling_reset(now=NOW_MS / 1000) == (NOW_MS + router.MAX_QUOTA_COOL_OFF_S * 1000) / 1000


def test_running_candidates_ignores_an_ancient_ledger_body(tmp_path):
    """The windowed decode still counts open selections and closes them with recent outcomes."""
    d = tmp_path / "engine"
    d.mkdir(parents=True, exist_ok=True)
    now = router._at_ms("2026-12-21T20:00:00Z")
    lines = []
    for index in range(300):
        lines.append(json.dumps({"at": "2026-11-01T00:00:%02dZ" % (index % 60),
                                 "event": "outcome", "key": "omp:a:-", "wake": f"old-{index}",
                                 "outcome": "failed", "reason": "pad" * 100}))
    lines.append(json.dumps({"at": "2026-12-21T19:30:00Z", "event": "select",
                             "key": "omp:a:-", "wake": "w1"}))
    lines.append(json.dumps({"at": "2026-12-21T19:40:00Z", "event": "outcome",
                             "key": "omp:a:-", "wake": "w1"}))
    lines.append(json.dumps({"at": "2026-12-21T19:55:00Z", "event": "select",
                             "key": "omp:b:-", "wake": "w2"}))
    (d / router.LEDGER).write_text("\n".join(lines) + "\n")
    router._LEDGER_ROWS_CACHE.clear()

    assert router.running_candidates(tmp_path, now_ms=now, horizon_s=3600) == {"omp:b:-": 1}


def test_ledger_decode_window_widens_on_request_without_losing_cached_window(tmp_path, monkeypatch):
    """A narrow read is cached; a wider window re-reads once and later narrow calls reuse it."""
    d = tmp_path / "engine"
    d.mkdir(parents=True, exist_ok=True)
    now_ms = router._at_ms("2026-12-21T20:00:00Z")
    ledger = d / router.LEDGER
    ledger.write_text(
        '{"at": "2026-12-21T19:59:00Z", "event": "outcome", "key": "k", "outcome": "failed"}\n'
        '{"at": "2026-12-21T19:55:00Z", "event": "select", "key": "omp:b:-", "wake": "w2"}\n')
    router._LEDGER_ROWS_CACHE.clear()
    decoded = []
    real = router.ledger_events
    monkeypatch.setattr(router, "ledger_events", lambda p, *a, **k: (decoded.append((a, k)), real(p, *a, **k))[1])

    narrow = router.running_candidates(tmp_path, now_ms=now_ms, horizon_s=3600)
    assert narrow == {"omp:b:-": 1}
    assert len(decoded) == 1 and decoded[0][1].get("since_ms") is not None

    wide = router.measured_tally(tmp_path, now_ms=now_ms)
    assert wide["k"]["failed"] == 1
    assert len(decoded) == 2, "a wider window must re-read from disk"

    assert router.running_candidates(tmp_path, now_ms=now_ms, horizon_s=3600) == narrow
    assert len(decoded) == 2, "the wider cached decode serves the narrower window again"


def test_running_candidates_does_not_count_the_exempt_interactive_role(tmp_path):
    """The priority lane runs above the cap, so the speaker's own open selects must not raise it.

    Replay 2026-12-22: the one-slot free key was held by two speaker wakes, every background
    role read "2 running wake(s) reach the cap of 1", and 59% of started wakes that day
    skipped with no routed model.
    """
    d = tmp_path / "engine"
    d.mkdir(parents=True, exist_ok=True)
    (d / router.LEDGER).write_text(
        '{"at": "2026-12-22T21:00:00Z", "event": "select", "key": "omp:a:-", "wake": "sp1", "role": "speaker"}\n'
        '{"at": "2026-12-22T21:01:00Z", "event": "select", "key": "omp:a:-", "wake": "sp2", "role": "speaker"}\n'
        '{"at": "2026-12-22T21:02:00Z", "event": "select", "key": "omp:b:-", "wake": "h1", "role": "health"}\n')
    now = router._at_ms("2026-12-22T21:03:00Z")
    # a background role counts every holder, the speaker included
    assert router.running_candidates(tmp_path, now_ms=now, horizon_s=3600) == {"omp:a:-": 2, "omp:b:-": 1}
    # the speaker's own lane is exempt from its own count, but still sees the background wake
    assert router.running_candidates(tmp_path, now_ms=now, horizon_s=3600,
                                     exempt_role="speaker") == {"omp:b:-": 1}
    # a non-interactive role is never exempt
    assert router._exempt_role("health") is None
    assert router._exempt_role("speaker") == "speaker"


def test_outcome_tally_ignores_terminated_unit_stop_rows():
    # SIGTERM from systemd (TimeoutStartSec / host shutdown) is host scheduling, not a
    # candidate failure: the select closes, the candidate's failure tally does not move.
    rows = [
        {"event": "outcome", "key": "omp:m:-", "outcome": "yielded", "at": "2026-12-23T22:00:00Z"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "terminated",
         "reason": "SIGTERM 15 before outcome (unit stopped)", "at": "2026-12-23T22:01:00Z"},
        {"event": "outcome", "key": "omp:m:-", "outcome": "timeout", "reason": "hard cap",
         "at": "2026-12-23T22:02:00Z"},
    ]
    assert router.outcome_tally(rows) == {"omp:m:-": {"yielded": 1, "failed": 1, "cuts": 1}}


def test_sigterm_mid_attempt_records_terminated_outcome(tmp_path):
    import signal
    old = signal.getsignal(signal.SIGTERM)
    killed = []
    attempt = {"role": "pub", "wake": "wake-pub-k", "key": "omp:m:-", "ceiling_s": 4200}
    try:
        with router._outcome_on_sigterm(tmp_path, attempt,
                                        kill=lambda pid, sig: killed.append((pid, sig))):
            handler = signal.getsignal(signal.SIGTERM)
            assert handler is not signal.SIG_DFL
            handler(signal.SIGTERM, None)
        assert killed and killed[0][1] == signal.SIGTERM
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL
        rows = router._ledger_rows(tmp_path / "engine" / "routing-ledger.jsonl")
        last = rows[-1]
        assert last["event"] == "outcome" and last["outcome"] == "terminated"
        assert last["wake"] == "wake-pub-k" and "SIGTERM" in last["reason"]
    finally:
        signal.signal(signal.SIGTERM, old)


# 2026-12-31: RouterAI is pay-as-you-go with no account window, so money is its only admission gate.
ROUTERAI = {"engine": "omp", "model": "routerai/tencent/hy4.1-flash", "account": None}


def _routerai_status(balance, state="FRESH"):
    return router.status_from_payload(
        {"accounts": {}, "routerai": {"llm": {"state": state, "balance": balance}}})


def test_routerai_is_admitted_while_the_balance_is_funded():
    choice = router.choose("docs", [ROUTERAI], _routerai_status(12.5), {}, NOW_MS)
    assert choice["decision"] == "select"
    assert "12.5" in choice["trail"][0]["reason"]


@pytest.mark.parametrize("live", [None, _routerai_status(0.001), _routerai_status(None, "UNKNOWN"),
                                  _routerai_status(12.5, "UNKNOWN"),
                                  router.status_from_payload({"accounts": {}})])
def test_routerai_is_skipped_without_a_readable_funded_balance(live):
    choice = router.choose("docs", [ROUTERAI], live, {}, NOW_MS)
    assert choice["decision"] == "none"
    assert "routerai balance" in choice["trail"][0]["reason"]


def test_routerai_negative_balance_is_a_readable_below_minimum():
    # A negative RouterAI balance is a real overdrawn reading (FRESH), not unreadable.
    choice = router.choose("docs", [ROUTERAI], _routerai_status(-0.00084), {}, NOW_MS)
    assert choice["decision"] == "none"
    assert choice["trail"][0]["reason"] == "routerai balance -0.00084 below 0.1"

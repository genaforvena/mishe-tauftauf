"""One-shot wakes with a fake engine: owed gating, crash safety, one at a time."""
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from mishe_tauftauf import arm, engine_router as router, engines, intentions, owed, signal_store as store, wake, yielding
from mishe_tauftauf.core.state import DispatchStore
from mishe_tauftauf.state_files import read_json, read_json_lines, write_json
from tests.tape_binary import pin_tape_binary  # noqa: F401 - pytest fixture
from tests.role_view_binary import ROLE_VIEW_BIN, ROLE_VIEW_SKIP_REASON


@pytest.fixture(autouse=True)
def _available_omp_credentials(monkeypatch):
    # credential_available(model, env): the route env is the environment the engine gets.
    monkeypatch.setattr(router, "credential_available", lambda _model, _env=None: True)



ROLES = ["genome", "health", "docs"]
NOW = 1000.0


class FakeEngine:
    """Calls ``script(prompt, env)`` in place of a model; returns its exit code."""

    def __init__(self, script):
        self.script, self.calls = script, []

    def run(self, prompt_file, *, env, cwd, timeout, on_start=None):
        prompt = Path(prompt_file).read_text()
        self.calls.append((env["MISHE_ROLE"], prompt))
        return self.script(prompt, env)


def do_yield(prompt, env, **kw):
    yielding.settle(Path(env["MISHE_SEED_HOME"]), env["MISHE_ROLE"], env["MISHE_WAKE_KEY"],
                    text="wall v2", result="changed", now=NOW, wall_writer=lambda *a: None, **kw)
    return 0


@pytest.fixture
def home(tmp_path):
    (tmp_path / "walls").mkdir()
    (tmp_path / "walls" / "genome.md").write_text("MY WALL TEXT")
    # Registration is stamped with the test's own clock, so the grace deadline of a signal
    # that was never observed is a fixed point here rather than the wall clock.
    store.register(tmp_path, "ci", max_age=60, subscribers=["genome"], now=NOW)
    return tmp_path


def go(home, role, engine, started=None, **kw):
    return wake.run_wake(home, role, roles=ROLES, engine=engine, now=NOW,
                         mail_reader=lambda *a: [], starter=(started if started is not None else []).append, **kw)


def test_spurious_trigger_makes_no_model_call_and_leaves_no_trace(home):
    engine = FakeEngine(do_yield)
    result = go(home, "genome", engine)
    assert result.outcome == "skipped" and engine.calls == []
    assert DispatchStore(home / "dispatch").read("genome") is None



def test_queued_wake_refreshes_its_clock_before_dossier(home, monkeypatch):
    """A start that waited for the dispatch slot reports the wake's real start, not its queue arrival.
    2026-12-23: health's dossier claimed a wake started 17 min before its engine did."""
    import types
    owed.touch_inbox(home, "genome")
    base = time.monotonic()
    reads = []

    def monotonic():
        reads.append(1)
        return base if len(reads) == 1 else base + 5.0

    fake_time = types.SimpleNamespace(monotonic=monotonic)
    for name in dir(time):
        if not name.startswith("__") and name != "monotonic":
            setattr(fake_time, name, getattr(time, name))
    monkeypatch.setattr(wake, "time", fake_time)
    engine = FakeEngine(do_yield)
    result = wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW,
                           mail_reader=lambda *a: [], starter=lambda *_: None,
                           wall_clock=lambda: 5000.0)
    assert result.outcome == "completed"
    assert "this wake started at 1970-01-01T01:23:20Z" in engine.calls[0][1]


def test_wake_that_waits_out_a_hold_reports_its_clock_after_the_wait(home, monkeypatch):
    """A start that waited out a promotion hold counts its wake from the wait's end.

    The hold wait refreshes ``now`` (and finished_at adds engine time to it), so a
    stale pre-wait clock would date the wake's own trigger check a whole hold early
    and miss an edge that landed during the wait. 2026-12-23: five roles' dossiers
    stated 15:41Z while their work-start records, written 16:03Z, show a 22 min wait."""
    import types
    owed.touch_inbox(home, "genome")
    (home / "hold").write_text("promotion: short activation hold; wakes resume automatically\n")
    base = time.monotonic()

    def monotonic():
        return base

    fake_time = types.SimpleNamespace(monotonic=monotonic)
    for name in dir(time):
        if not name.startswith("__") and name != "monotonic":
            setattr(fake_time, name, getattr(time, name))
    monkeypatch.setattr(wake, "time", fake_time)
    waits = []

    def wait_hold(home, *, wait_s):
        waits.append(wait_s)
        (home / "hold").unlink()      # the promotion finished during the wait
        return True

    monkeypatch.setattr(wake, "_wait_for_promotion_hold", wait_hold)
    engine = FakeEngine(do_yield)
    result = wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW,
                           mail_reader=lambda *a: [], starter=lambda *_: None,
                           wall_clock=lambda: 5000.0)
    assert result.outcome == "completed"
    assert waits
    assert "this wake started at 1970-01-01T01:23:20Z" in engine.calls[0][1]
    # The key epoch and started_at are the admission clock after the wait; the work
    # record keeps the original request clock so request-to-admission wait is readable.
    starts = list((home / "wakes").glob("wake-genome-*.work-start.json"))
    assert len(starts) == 1
    record = read_json(starts[0])
    key_ns = int(starts[0].name[len("wake-genome-"):-len(".work-start.json")])
    assert abs(key_ns / 1e9 - 5000.0) < 0.01   # key epoch carries a pid offset within ns scale
    assert record["started_at"] == 5000.0
    assert record["requested_at"] == NOW


def test_no_routed_model_waits_without_dispatch_or_engine_call(home, monkeypatch):
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {
        "genome": [{"engine": "omp", "model": "provider/model", "account": "missing"}],
    }})
    owed.touch_inbox(home, "genome")
    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", lambda _cand: pytest.fail("unavailable model was built"))
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)
    # An earlier skip left a pending replay for this role. A second entry newer than the
    # start belongs to a concurrent unit and must stay pending.
    write_json(home / wake.REPLAY_LEDGER, {"genome": NOW - 300, "health": NOW + 1})

    result = go(home, "genome", engine)

    assert result.outcome == "waiting" and result.detail == wake.MODEL_WAIT_DETAIL
    assert DispatchStore(home / "dispatch").read("genome") is None
    assert not list((home / "wakes").glob("wake-genome-*.prompt.md"))
    assert owed.check(home, "genome", now=NOW).reasons == ["inbox"]
    waits = intentions.list_(home, "genome")
    assert [item["id"] for item in waits] == [wake.MODEL_WAIT_ID]
    assert waits[0]["due"] == NOW + wake.MODEL_WAIT_SECONDS
    # The unit served its replay: work stays owed and the model-wait retry is durable,
    # so the entry no newer than this start is cleared (2026-12-18: docs/system1/witness
    # entries aged 20-24 min with no unit queued). The newer entry stays pending.
    assert wake.pending_replays(home) == {"health"}



def test_exhausted_legacy_engine_waits_until_its_bounded_quota_reset(home, monkeypatch):
    from mishe_tauftauf import claude_error_text

    refusal = "account out of quota before any tool call: usage_limit_reached You've hit your 5-hour limit · resets 1am (UTC)"

    class ExhaustedEngine(FakeEngine):
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None):
            raise wake.EngineExhausted(refusal)

    owed.touch_inbox(home, "genome")
    wake._arm_model_wait(home, "genome", now=NOW - wake.MODEL_WAIT_SECONDS, due=NOW)
    result = go(home, "genome", ExhaustedEngine(lambda *_: 0))

    waits = intentions.list_(home, "genome")
    expected_due = claude_error_text.reset_at({"result": refusal}, now=NOW)
    assert result.outcome == "waiting" and result.detail == wake.MODEL_WAIT_DETAIL
    assert DispatchStore(home / "dispatch").read("genome") is None
    assert [item["id"] for item in waits] == [wake.MODEL_WAIT_ID]
    assert waits[0]["due"] == expected_due
    assert NOW + wake.MODEL_WAIT_SECONDS < waits[0]["due"] <= NOW + 86400


def test_quota_wait_falls_back_and_caps_unusual_reset_times(home):
    wake._arm_quota_wait(home, "genome", now=NOW, error=wake.EngineExhausted("quota exhausted"))
    waits = intentions.list_(home, "genome")
    assert waits[0]["due"] == NOW + wake.QUOTA_WAIT_FALLBACK_SECONDS

    intentions.remove(home, "genome", wake.MODEL_WAIT_ID)
    # NOW is 1970-01-01T00:16:40Z. A named reset within the stale horizon
    # (Jan 20, ~19 days out) is still capped at QUOTA_WAIT_MAX_SECONDS.
    far_reset = "You've hit your 5-hour limit · resets Jan 20, 1am (UTC)"
    wake._arm_quota_wait(home, "genome", now=NOW,
                         error=wake.EngineExhausted(far_reset))
    waits = intentions.list_(home, "genome")
    assert waits[0]["due"] == NOW + wake.QUOTA_WAIT_MAX_SECONDS


def test_quota_wait_honours_provider_retry_after_and_caps_it(home):
    # omp opencode-go monthly limit: EngineExhausted text carries retry-after-ms=1244285000
    # but names "resets in 14d 9h", which the Claude reset parser does not read. Without
    # honouring the marker the wait fell back to 30 min and every paid role re-fired a dead
    # wake ~48 times a day (gbt/gk, 2027-01-02). The cap keeps it at one day per retry.
    refusal = ("account out of quota before any tool call: 429 OpenCode Go usage limit reached "
               "(monthly, resets in 14d 9h). To keep going now, an owner or admin can turn on "
               "Use balance at https://opencode.ai/console/wrk_x/go (it switches back to your "
               "Go allowance when the limit resets). retry-after-ms=1244285000")
    wake._arm_quota_wait(home, "genome", now=NOW, error=wake.EngineExhausted(refusal))
    waits = intentions.list_(home, "genome")
    assert waits[0]["due"] == NOW + wake.QUOTA_WAIT_MAX_SECONDS

    intentions.remove(home, "genome", wake.MODEL_WAIT_ID)
    wake._arm_quota_wait(home, "genome", now=NOW,
                         error=wake.EngineExhausted("quota exhausted retry-after-ms=90000"))
    waits = intentions.list_(home, "genome")
    assert waits[0]["due"] == NOW + 90


def test_any_admitted_model_clears_the_wait_and_runs_owed_work(home, monkeypatch):
    candidate = {"engine": "omp", "model": "fixture/free", "account": None, "free": True}
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": [candidate]}})
    owed.touch_inbox(home, "genome")
    wake._arm_model_wait(home, "genome", now=NOW)
    attempted = []

    class Delegate:
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            attempted.append(candidate["model"])
            return do_yield(Path(prompt_file).read_text(), env)

    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", lambda _cand: Delegate())
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)

    result = wake.run_wake(home, "genome", roles=["genome"], engine=engine, now=NOW + wake.MODEL_WAIT_SECONDS,
                           mail_reader=lambda *_: [], starter=lambda *_: None)

    assert result.outcome == "completed" and attempted == [candidate["model"]]
    assert wake.MODEL_WAIT_ID not in [item["id"] for item in intentions.list_(home, "genome")]
    assert owed.check(home, "genome", now=NOW + wake.MODEL_WAIT_SECONDS).reasons == []


def test_wake_run_under_pressure_records_recovery_at_slot_release(home, monkeypatch):
    store.register(home, "plant-cpu-throttle", max_age=6000, subscribers=["genome"], now=1000)
    store.observe(home, "plant-cpu-throttle", "RED", now=1000, source="test")
    candidate = {"engine": "omp", "model": "fixture/free", "account": None, "free": True}
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": [candidate]}})
    owed.touch_inbox(home, "genome")
    clock = {"t": 1000.0}

    class FakeTime:
        def time(self):
            return clock["t"]

        def __getattr__(self, name):
            return getattr(time, name)

    monkeypatch.setattr(wake, "time", FakeTime())

    class Delegate:
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            # The signal clears 100 s into a run that outlives the 180 s recovery window.
            store.observe(home, "plant-cpu-throttle", "GREEN", now=1100, source="test")
            clock["t"] = 1500.0
            return do_yield(Path(prompt_file).read_text(), env)

    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", lambda _cand: Delegate())
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)

    result = wake.run_wake(home, "genome", roles=["genome"], engine=engine, now=NOW,
                           mail_reader=lambda *_: [], starter=lambda *_: None)
    assert result.outcome == "completed"
    ledger = json.loads((home / wake.START_LEDGER).read_text())
    assert ledger[wake.PRESSURE_HOLD_KEY] == 1500.0
    assert wake.PRESSURE_LAST_KEY not in ledger


def test_queued_wake_admitted_after_pressure_clears_does_not_extend_recovery(home, monkeypatch):
    """A unit that entered under pressure but was admitted on a GREEN host is not pressure-run.

    Reproduces 2026-12-31 08:39-08:48Z home-boot window: units entered while a pressure
    signal was non-GREEN, queued 10-20 min, were admitted after the host cleared, and each
    of their finishes re-opened the 180 s recovery window because overlap used the process
    entry time/reading, chaining pressure mode and firing wake-pressure-stuck RED.
    """
    store.register(home, "plant-cpu-throttle", max_age=6000, subscribers=["genome"], now=1000)
    store.observe(home, "plant-cpu-throttle", "RED", now=1000, source="test")
    candidate = {"engine": "omp", "model": "fixture/free", "account": None, "free": True}
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": [candidate]}})
    owed.touch_inbox(home, "genome")
    clock = {"t": 1000.0}

    class FakeTime:
        def time(self):
            return clock["t"]

        def __getattr__(self, name):
            return getattr(time, name)

    monkeypatch.setattr(wake, "time", FakeTime())

    class Delegate:
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            clock["t"] = 1500.0
            return do_yield(Path(prompt_file).read_text(), env)

    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", lambda _cand: Delegate())
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)

    original_running = wake.Supervisor.running
    admissions = {"n": 0}

    def queued_running(self, role, *, replay=False):
        # The unit waits 400 s for its slot; the host clears at 1100 and recovery lapses at 1280.
        if admissions["n"] == 0:
            admissions["n"] += 1
            store.observe(home, "plant-cpu-throttle", "GREEN", now=1100, source="test")
            clock["t"] = 1400.0
        return original_running(self, role, replay=replay)

    monkeypatch.setattr(wake.Supervisor, "running", queued_running)

    result = wake.run_wake(home, "genome", roles=["genome"], engine=engine, now=NOW,
                           mail_reader=lambda *_: [], starter=lambda *_: None)
    assert result.outcome == "completed"
    ledger = json.loads((home / wake.START_LEDGER).read_text())
    assert wake.PRESSURE_LAST_KEY not in ledger
    assert wake.PRESSURE_HOLD_KEY not in ledger
    assert wake._pressure_in_effect(home, 1500) is False


def test_wake_started_only_in_recovery_does_not_extend_the_pressure_window(home, monkeypatch):
    """A chained wake that starts inside recovery and outlives 180 s must not pin the cap."""
    store.register(home, "plant-cpu-throttle", max_age=6000, subscribers=["genome"], now=900)
    store.observe(home, "plant-cpu-throttle", "RED", now=900, source="test")
    store.observe(home, "plant-cpu-throttle", "GREEN", now=1000, source="test")
    candidate = {"engine": "omp", "model": "fixture/free", "account": None, "free": True}
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": [candidate]}})
    owed.touch_inbox(home, "genome")
    clock = {"t": 1010.0}

    class FakeTime:
        def time(self):
            return clock["t"]

        def __getattr__(self, name):
            return getattr(time, name)

    monkeypatch.setattr(wake, "time", FakeTime())

    class Delegate:
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            clock["t"] = 1500.0
            return do_yield(Path(prompt_file).read_text(), env)

    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", lambda _cand: Delegate())
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)

    assert wake._pressure_in_effect(home, 1010) is True
    assert wake._load_pressure(home, 1010) is False
    result = wake.run_wake(home, "genome", roles=["genome"], engine=engine, now=NOW,
                           mail_reader=lambda *_: [], starter=lambda *_: None)
    assert result.outcome == "completed"
    ledger = json.loads((home / wake.START_LEDGER).read_text())
    assert wake.PRESSURE_LAST_KEY not in ledger
    assert wake.PRESSURE_HOLD_KEY not in ledger
    assert wake._pressure_in_effect(home, 1010 + wake.PRESSURE_RECOVERY_SECONDS) is False


def test_scheduler_does_not_request_a_wake_unit_without_a_model(home):
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {
        "genome": [{"engine": "omp", "model": "provider/model", "account": "missing"}],
    }})
    owed.touch_inbox(home, "genome")
    started = []

    assert wake._ledger_start(home, "genome", started.append, clock=lambda: NOW) == "wait"
    assert started == []
    assert [item["id"] for item in intentions.list_(home, "genome")] == [wake.MODEL_WAIT_ID]
    assert arm.target(home) <= NOW + wake.MODEL_WAIT_SECONDS


def test_admission_race_waits_instead_of_recording_a_failed_dispatch(home, monkeypatch):
    owed.touch_inbox(home, "genome")

    class RacingEngine:
        routed = True

        def admission(self, *, now, spontaneous_only=False):
            return {"candidate": {"model": "fixture/model"}}

        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, on_select=None):
            raise wake.EngineUnavailable("slot taken after admission")

    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)
    result = go(home, "genome", RacingEngine())

    assert result.outcome == "waiting"
    assert DispatchStore(home / "dispatch").read("genome") is None
    assert not list((home / "wakes").glob("wake-genome-*.snapshot.json"))
    assert not list((home / "wakes").glob("wake-genome-*.work-start.json"))
    assert not list((home / "wakes").glob("wake-genome-*.prompt.md"))
    assert [item["id"] for item in intentions.list_(home, "genome")] == [wake.MODEL_WAIT_ID]


def test_missing_provider_credential_waits_before_dispatch(home, monkeypatch):
    candidate = {"engine": "omp", "model": "openrouter/fixture-free", "account": None, "free": True}
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": [candidate]}})
    owed.touch_inbox(home, "genome")
    monkeypatch.setattr(router, "credential_available", lambda _model, _env=None: False)
    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", lambda _cand: pytest.fail("uncredentialed model was built"))
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)

    result = go(home, "genome", engine)

    assert result.outcome == "waiting"
    assert DispatchStore(home / "dispatch").read("genome") is None
    assert [item["id"] for item in intentions.list_(home, "genome")] == [wake.MODEL_WAIT_ID]


def test_routed_wake_records_begin_only_after_model_selection(home, monkeypatch):
    candidate = {"engine": "omp", "model": "fixture/free", "account": None, "free": True}
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": [candidate]}})
    owed.touch_inbox(home, "genome")
    engine = engines.for_role(home, "genome")
    seen = []

    def selected(cand):
        assert seen == []
        assert not list((home / "wakes").glob("wake-genome-*.snapshot.json"))
        assert not list((home / "wakes").glob("wake-genome-*.work-start.json"))
        assert not list((home / "wakes").glob("wake-genome-*.prompt.md"))
        seen.append(("select", cand["model"]))

    class Delegate:
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            key = env["MISHE_WAKE_KEY"]
            snapshot = json.loads((home / "wakes" / f"{key}.snapshot.json").read_text())
            assert snapshot["engine"] == "omp" and snapshot["model"] == candidate["model"]
            assert snapshot["routed"] is True
            assert (home / "wakes" / f"{key}.work-start.json").is_file()
            seen.append(("run", candidate["model"]))
            return do_yield(Path(prompt_file).read_text(), env)

    original_run = engine.run

    def observed_run(*args, **kwargs):
        begin = kwargs.get("on_select")

        def observed_select(cand):
            selected(cand)
            begin(cand)

        kwargs["on_select"] = observed_select
        return original_run(*args, **kwargs)

    monkeypatch.setattr(engine, "run", observed_run)
    monkeypatch.setattr(engine, "_build", lambda _cand: Delegate())
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)

    result = wake.run_wake(home, "genome", roles=["genome"], engine=engine, now=NOW,
                           mail_reader=lambda *_: [], starter=lambda *_: None)

    assert result.outcome == "completed"
    assert seen == [("select", candidate["model"]), ("run", candidate["model"])]


@pytest.mark.parametrize(("scenario", "calls", "outcome"), [
    ("other-role-free", [], "skipped"),
    ("paid-first", ["free"], "completed"),
    ("free-refuses", ["free"], "waiting"),
    ("free-cooling", [], "skipped"),
    ("free-at-capacity", [], "skipped"),
    ("green-to-red", ["paid", "free"], "completed"),
    ("inbox", ["paid"], "completed"),
    ("signal", ["paid"], "completed"),
    ("follow-up", ["paid"], "completed"),
])
def test_budget_gate_through_dispatch_and_fallback(home, monkeypatch, scenario, calls, outcome):
    now = time.time()
    paid = {"engine": "claude", "model": "claude-haiku-5-5", "account": None}
    free = {"engine": "omp", "model": "fixture/free", "free": True, "account": None, "max_parallel": 1}
    key = router.candidate_key(free)
    roster = [paid, free]
    if scenario == "other-role-free":
        roster = [paid]
    elif scenario in {"free-refuses", "free-cooling", "free-at-capacity"}:
        roster = [free, paid]
    elif scenario == "green-to-red":
        roster = [paid, dict(paid, model="claude-sonnet-5-5"), free]
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": roster, "docs": [free]}})
    write_json(home / "engine" / "budget.json", {"schema": 1, "produced_at": now, "accounts": {},
               "free_models": {key: {"free": True, "in_routes": True, "verdict": "FREE", "observed_at": now}}})
    store.register(home, "budget", max_age=900, now=now)
    store.observe(home, "budget", "GREEN" if scenario == "green-to-red" else "RED", now=now, source="test")
    intentions.add(home, "genome", "idle-initiative", note="idle fixture", due=now, spontaneous=True)
    if scenario == "free-cooling":
        router._save_state(home, {"cooling": {key: (now + 900) * 1000}})
    elif scenario == "free-at-capacity":
        router.record(home, {"event": "select", "wake": "another-wake", "key": key}, now_ms=now * 1000)
    elif scenario == "inbox":
        owed.touch_inbox(home, "genome")
    elif scenario == "signal":
        store.observe(home, "ci", "RED", now=now, source="test")
    elif scenario == "follow-up":
        intentions.add(home, "genome", "follow-up", note="requested fixture", due=now)

    attempted = []

    class Delegate:
        def __init__(self, candidate):
            self.free = candidate.get("free", False)

        def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None):
            attempted.append("free" if self.free else "paid")
            if scenario == "free-refuses":
                raise wake.EngineRejected("synthetic refusal before tools")
            if scenario == "green-to-red" and not self.free:
                store.observe(home, "budget", "RED", now=time.time(), source="test")
                raise wake.EngineNotStarted("synthetic refusal before start")
            yielding.settle(home, "genome", env["MISHE_WAKE_KEY"], text="synthetic yield",
                            result="verified", now=now, wall_writer=lambda *_: None)
            return 0

    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)
    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", Delegate)
    result = wake.run_wake(home, "genome", roles=["genome"], engine=engine, now=now,
                           mail_reader=lambda *_: [], starter=lambda *_: None)
    assert attempted == calls
    assert result.outcome == outcome


def test_legacy_idle_checks_paid_budget_at_engine_launch(home, monkeypatch):
    queued = time.time() - 901
    store.register(home, "budget", max_age=900, now=queued)
    store.observe(home, "budget", "GREEN", now=queued, source="test")
    intentions.add(home, "genome", "idle-initiative", note="idle fixture", due=queued, spontaneous=True)
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)
    engine = FakeEngine(do_yield)

    assert owed.check(home, "genome", now=queued).spontaneous_only
    result = wake.run_wake(home, "genome", roles=["genome"], engine=engine, now=queued,
                           mail_reader=lambda *_: [], starter=lambda *_: None)
    assert engine.calls == []
    assert result.outcome == "failed"


def test_owed_wake_runs_engine_with_dossier_and_yield_completes(home):
    owed.touch_inbox(home, "genome")
    engine = FakeEngine(do_yield)
    result = go(home, "genome", engine)
    assert result.outcome == "completed"
    prompt = engine.calls[0][1]
    assert "MY WALL TEXT" in prompt and "inbox" in prompt
    assert DispatchStore(home / "dispatch").read("genome").state.name == "completed"
    assert owed.check(home, "genome", now=NOW).reasons == []          # cursor advanced
    assert [i["id"] for i in intentions.list_(home, "genome")] == ["idle-initiative"]
    assert not (home / "decision-log" / "wake-mail.jsonl").exists()


@pytest.mark.skipif(ROLE_VIEW_BIN is None, reason=ROLE_VIEW_SKIP_REASON)
@pytest.mark.usefixtures("pin_tape_binary")
@pytest.mark.parametrize(("scenario", "expected"), [
    ("ordinary", "completed"), ("reconcile", "reconciled"), ("failed", "raised"),
    ("no-tape", "completed"), ("log-unavailable", "completed"), ("clocks-unavailable", "completed"),
    ("open-elsewhere", "completed"),
])
def test_production_wake_mail_read_is_observed(home, monkeypatch, scenario, expected):
    tape = wake.feed.Feed(home)
    mail_path = home / "decision-log" / "wake-mail.jsonl"
    if scenario != "no-tape":
        tape.append("operator", "[dm] to=genome\nfirst")
    owed.touch_inbox(home, "genome")

    def run(engine, now):
        return wake.run_wake(home, "genome", roles=["genome"], engine=engine, now=now,
                             starter=lambda _: None)

    if scenario == "reconcile":
        assert run(FakeEngine(lambda p, e: 0), NOW - 1).outcome == "unknown"
        tape.append("operator", "[dm] to=genome\nsecond")

    if scenario == "failed":
        tape.role_entries("genome")
        tape.append("operator", "[dm] to=genome\nsecond")

        def fail_stream(*args, **kwargs):
            raise wake.feed.FeedError("controlled stream failure")

        # Both read paths: the extend path streams through _iter_streamed_feed and
        # the forced full read that an extend failure retries through
        # _role_view_stream (the Rust fold). Patching one let the retry succeed.
        monkeypatch.setattr(wake.feed, "_iter_streamed_feed", fail_stream)
        monkeypatch.setattr(wake.feed, "_role_view_stream", fail_stream)

    if scenario == "log-unavailable":
        append = wake.wake_gate_log._append

        def fail_mail_log(path, row):
            if row["kind"] == "mail-read":
                raise OSError("controlled log failure")
            append(path, row)

        monkeypatch.setattr(wake.wake_gate_log, "_append", fail_mail_log)

    if scenario == "clocks-unavailable":
        monkeypatch.setattr(wake.wake_gate_log, "_mail_read_clocks", lambda: None)

    def yield_after_mail_observed(prompt, env):
        if scenario != "log-unavailable":
            samples = read_json_lines(mail_path)
            assert samples and samples[-1]["key"] == env["MISHE_WAKE_KEY"]
        return do_yield(prompt, env)

    engine = FakeEngine(yield_after_mail_observed)
    if scenario == "failed":
        with pytest.raises(wake.feed.FeedError, match="controlled stream failure"):
            run(engine, NOW)
        assert engine.calls == []
    else:
        expected = "reconciled" if scenario == "reconcile" else "completed"
        assert run(engine, NOW).outcome == expected

    rows = wake.wake_gate_log._rows(home)
    mail_reads = read_json_lines(mail_path)
    assert not any(row["kind"] == "mail-read" for row in rows)
    if scenario == "log-unavailable":
        assert not mail_reads
        assert any(row["kind"] == "start" for row in rows)
        return
    assert len(mail_reads) == (2 if scenario == "reconcile" else 1)
    sample = mail_reads[-1]
    # RoleFoldObservation was retired with the fold-path diagnostics. Keep timing and
    # failure observation, while making the unavailable path explicit.
    assert sample["fold_path"] is None
    assert sample["state"] == ("failed" if scenario == "failed" else "returned")
    assert sample["role"] == "genome"
    assert Path(sample["feed_source"]) == Path(wake.feed.__file__).resolve()
    for field in ("cpu_s", "children_cpu_s", "elapsed_s"):
        if scenario == "clocks-unavailable":
            assert sample[field] is None
        else:
            assert sample[field] >= 0
    starts = [row for row in rows if row["kind"] == "start" and row["key"] == sample["key"]]
    if scenario == "failed":
        # The read raised before the engine: the wake is still recorded, as UNKNOWN.
        assert len(starts) == 1
        ends = [row for row in rows if row["kind"] == "end" and row["key"] == sample["key"]]
        assert ends[-1]["state"] == "unknown" and "mail read raised" in ends[-1]["detail"]
    else:
        assert len(starts) == 1


def test_wake_engine_env_excludes_the_site_home_from_ripgrep(home):
    # A mind that names the site home on an rg command line would otherwise walk tens of GB
    # (wake-senses-1794824873283298988). The guard must reach the engine env and cover both the
    # relative and absolute spellings of the home, derived from its own basename.
    owed.touch_inbox(home, "genome")
    seen = {}

    def script(prompt, env):
        seen.update(env)
        return do_yield(prompt, env)

    assert go(home, "genome", FakeEngine(script)).outcome == "completed"
    cfg = Path(seen["RIPGREP_CONFIG_PATH"])
    assert cfg.exists() and cfg.parent == home
    body = cfg.read_text()
    assert f"--glob=!{home.name}/**" in body
    assert f"--glob=!**/{home.name}/**" in body


def test_ripgrep_guard_never_excludes_the_whole_tree_for_a_relative_home(tmp_path, monkeypatch):
    # `mishe wake ROLE --home .` passes a relative home whose `Path(...).name` is empty. The
    # naive body (`--glob=!/**`) makes ripgrep return no results at all (verified against
    # ripgrep 14.1.0), so the guard must fall back to the resolved directory's name.
    site = tmp_path / "site"
    site.mkdir()
    monkeypatch.chdir(site)
    path = wake._ripgrep_guard(".")
    body = path.read_text(encoding="utf-8")
    assert "--glob=!/**" not in body
    assert body == f"--glob=!{site.name}/**\n--glob=!**/{site.name}/**\n"


def test_ripgrep_guard_is_effective_against_real_ripgrep(tmp_path):
    # The written text is not the contract; the contract is that a real ripgrep invocation
    # skips the site home while still reporting results next to it. This also covers the
    # empty-name case: over-exclusion would drop kept.txt, under-exclusion would keep inside.txt.
    rg = shutil.which("rg")
    if rg is None:
        pytest.skip("ripgrep is not installed")
    repo = tmp_path / "repo"
    site = repo / "site"
    site.mkdir(parents=True)
    (repo / "kept.txt").write_text("x\n", encoding="utf-8")
    (site / "inside.txt").write_text("x\n", encoding="utf-8")
    wake._ripgrep_guard(site)
    env = dict(os.environ, RIPGREP_CONFIG_PATH=str(site / wake.RIPGREP_CONFIG_NAME))
    done = subprocess.run([rg, "--files"], cwd=repo, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    found = done.stdout.split()
    assert "kept.txt" in found
    assert not any("inside.txt" in line for line in found)


def test_ripgrep_guard_publishes_atomically(home, monkeypatch):
    # A second wake can launch ripgrep with this config while the guard rewrites it. In-place
    # truncation would expose an empty config (no exclusions -> site-home starvation), so the
    # destination must still hold the complete old config at the instant of replacement.
    path = Path(home) / wake.RIPGREP_CONFIG_NAME
    old = "--glob=!old/**\n"
    path.write_text(old, encoding="utf-8")
    seen = []
    replace = os.replace

    def checking_replace(source, destination):
        seen.append(Path(destination).read_text(encoding="utf-8"))
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", checking_replace)
    wake._ripgrep_guard(home)
    assert seen == [old]
    assert path.read_text(encoding="utf-8") == (
        f"--glob=!{home.name}/**\n--glob=!**/{home.name}/**\n"
    )


def test_wake_engine_env_excludes_the_site_home_from_grep(home):
    # GNU grep (and rtk grep, which spawns grep from PATH) ignores RIPGREP_CONFIG_PATH: two
    # wakes on 2026-12-22 walked the site home with `rtk grep -rn ... .`. The engine PATH must
    # lead with the guard directory whose grep shim adds --exclude-dir.
    owed.touch_inbox(home, "genome")
    seen = {}

    def script(prompt, env):
        seen.update(env)
        return do_yield(prompt, env)

    assert go(home, "genome", FakeEngine(script)).outcome == "completed"
    guard = Path(home) / wake.GREP_GUARD_DIR_NAME
    assert seen["PATH"].split(os.pathsep)[0] == str(guard)
    shim = guard / "grep"
    assert shim.is_file() and os.access(shim, os.X_OK)
    assert f"--exclude-dir={home.name}" in shim.read_text()
    # The omp bash tool resolves grep to a shell builtin, which beats PATH; the exported
    # function shadows it in real bash, and PI_DISABLE_UUTILS_BUILTINS makes the omp shell
    # resolve grep through PATH to the shim (omp strips BASH_FUNC_*; 2026-12-22 10:20Z).
    assert seen[wake.GREP_FUNCTION_ENV] == f'() {{ {shim} "$@"; }}'
    assert seen[wake.UUTILS_BUILTINS_ENV] == "1"


def test_grep_guard_is_effective_against_real_grep(tmp_path):
    # The contract is behavior: a recursive grep from the checkout root skips the site home
    # while still reporting files next to it.
    grep = shutil.which("grep")
    if grep is None:
        pytest.skip("grep is not installed")
    repo = tmp_path / "repo"
    site = repo / ".mishe-tauftauf"
    site.mkdir(parents=True)
    (repo / "kept.txt").write_text("needle\n", encoding="utf-8")
    (site / "inside.txt").write_text("needle\n", encoding="utf-8")
    guard = wake._grep_guard(site)
    assert guard is not None
    env = dict(os.environ, PATH=f"{guard}{os.pathsep}{os.environ.get('PATH', '')}")
    done = subprocess.run(["grep", "-rl", "needle", "."], cwd=repo, env=env,
                          capture_output=True, text=True)
    found = done.stdout.split()
    assert "kept.txt" in found or "./kept.txt" in found
    assert not any("inside.txt" in line for line in found)


def test_grep_guard_refuses_a_directory_operand_inside_the_site_home(tmp_path):
    # GNU grep 3.11 does not apply --exclude-dir to a command-line directory, so the shim's
    # --exclude-dir never protected an explicit site-home path (2026-12-26: five wakes scanned
    # .mishe-tauftauf/... with it, 1.4-4.6 GiB each). The shim must refuse the walk, relative
    # or absolute, and from inside the site home as well.
    grep = shutil.which("grep")
    if grep is None:
        pytest.skip("grep is not installed")
    repo = tmp_path / "repo"
    site = repo / ".mishe-tauftauf"
    (site / "operator" / "private").mkdir(parents=True)
    (site / "operator" / "private" / "secret.txt").write_text("needle\n", encoding="utf-8")
    (repo / "kept.txt").write_text("needle\n", encoding="utf-8")
    guard = wake._grep_guard(site)
    assert guard is not None
    env = dict(os.environ, PATH=f"{guard}{os.pathsep}{os.environ.get('PATH', '')}")
    for args, cwd in (
        (["grep", "-rl", "needle", ".mishe-tauftauf/operator"], repo),
        (["grep", "-rl", "needle", str(site / "operator")], repo),
        (["grep", "-rl", "needle", "."], site),
        (["grep", "-rl", "needle", ".mishe-tauftauf/"], repo),
        (["grep", "-rl", "needle", "--", ".mishe-tauftauf/operator"], repo),
    ):
        done = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True)
        assert done.returncode == 2, (args, done.stdout, done.stderr)
        assert "per-wake guard" in done.stderr
        assert "needle" not in done.stdout


def test_grep_guard_still_allows_an_explicit_file_inside_the_site_home(tmp_path):
    grep = shutil.which("grep")
    if grep is None:
        pytest.skip("grep is not installed")
    repo = tmp_path / "repo"
    site = repo / ".mishe-tauftauf"
    site.mkdir(parents=True)
    (site / "detail.txt").write_text("needle\n", encoding="utf-8")
    guard = wake._grep_guard(site)
    assert guard is not None
    env = dict(os.environ, PATH=f"{guard}{os.pathsep}{os.environ.get('PATH', '')}")
    done = subprocess.run(["grep", "-l", "needle", ".mishe-tauftauf/detail.txt"], cwd=repo,
                          env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "detail.txt" in done.stdout


def test_grep_guard_does_not_mistake_a_pattern_for_a_directory_operand(tmp_path):
    grep = shutil.which("grep")
    if grep is None:
        pytest.skip("grep is not installed")
    repo = tmp_path / "repo"
    site = repo / ".mishe-tauftauf"
    site.mkdir(parents=True)
    (repo / "notes.txt").write_text("searching .mishe-tauftauf/ is guarded\n", encoding="utf-8")
    guard = wake._grep_guard(site)
    assert guard is not None
    env = dict(os.environ, PATH=f"{guard}{os.pathsep}{os.environ.get('PATH', '')}")
    for args in (
        ["grep", "-rn", ".mishe-tauftauf/", "notes.txt"],
        ["grep", "-rn", "--", ".mishe-tauftauf/", "notes.txt"],
        ["grep", "-rn", "-e", ".mishe-tauftauf/", "notes.txt"],
    ):
        done = subprocess.run(args, cwd=repo, env=env, capture_output=True, text=True)
        assert done.returncode == 0, (args, done.stderr)
        assert "guarded" in done.stdout


def test_grep_guard_function_shadows_a_bash_grep_builtin(tmp_path):
    # The grep the omp bash tool resolves is a shell builtin, which beats PATH; bash gives a
    # function precedence over both a builtin and a PATH file, and imports an exported function
    # into every child. This bash has no grep builtin to shadow, so the test asserts the
    # function is what resolves and that the search skips the site home.
    if shutil.which("bash") is None:
        pytest.skip("bash is not installed")
    repo = tmp_path / "repo"
    site = repo / ".mishe-tauftauf"
    site.mkdir(parents=True)
    (repo / "kept.txt").write_text("needle\n", encoding="utf-8")
    (site / "inside.txt").write_text("needle\n", encoding="utf-8")
    guard = wake._grep_guard(site)
    assert guard is not None
    env = dict(os.environ, PATH=f"{guard}{os.pathsep}{os.environ.get('PATH', '')}",
               **{wake.GREP_FUNCTION_ENV: f'() {{ {guard / "grep"} "$@"; }}'})
    done = subprocess.run(["bash", "-c", "type -t grep; grep -rl needle ."], cwd=repo, env=env,
                          capture_output=True, text=True)
    assert done.stdout.splitlines()[0] == "function"
    found = done.stdout.splitlines()[1:]
    assert any("kept.txt" in line for line in found)
    assert not any("inside.txt" in line for line in found)


def test_grep_guard_never_shadows_grep_without_a_real_binary(home, monkeypatch):
    monkeypatch.setenv("PATH", "")
    assert wake._grep_guard(home) is None
    assert not (Path(home) / wake.GREP_GUARD_DIR_NAME / "grep").exists()


def test_wake_engine_env_installs_the_systemctl_guard(home):
    # A wake is inside its own systemd unit and can signal a peer unit; the engine PATH must
    # carry the shim that refuses stopping another role's wake (2026-12-26 16:28:28Z).
    owed.touch_inbox(home, "genome")
    seen = {}

    def script(prompt, env):
        seen.update(env)
        return do_yield(prompt, env)

    assert go(home, "genome", FakeEngine(script)).outcome == "completed"
    guard = Path(home) / wake.SYSTEMCTL_GUARD_DIR_NAME
    assert str(guard) in seen["PATH"].split(os.pathsep)
    shim = guard / "systemctl"
    assert shim.is_file() and os.access(shim, os.X_OK)


def test_systemctl_guard_refuses_stopping_or_signalling_a_wake_unit(tmp_path, monkeypatch):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake = fake_bin / "systemctl"
    fake.write_text('#!/bin/sh\necho "real:$*"\n', encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    site = tmp_path / "site"
    site.mkdir()
    guard = wake._systemctl_guard(site)
    assert guard is not None
    env = dict(os.environ, PATH=f"{guard}{os.pathsep}{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    for args in (
        ["systemctl", "--user", "stop", "mishe-wake@steward.service"],
        ["systemctl", "--user", "kill", "--signal=TERM", "mishe-wake@steward"],
        ["systemctl", "--user", "restart", "mishe-wake@steward.service"],
        ["systemctl", "--user", "stop", "mishe-wake@steward.service", "mishe-wake@pub.service"],
        # A sibling plant's wake template must also be protected, not just a hardcoded mishe-.
        ["systemctl", "--user", "stop", "tgft-wake@steward.service"],
    ):
        done = subprocess.run(args, env=env, capture_output=True, text=True)
        assert done.returncode == 2, (args, done.stdout, done.stderr)
        assert "per-wake guard" in done.stderr
        assert "real:" not in done.stdout
    for args in (
        ["systemctl", "--user", "status", "mishe-wake@steward.service"],
        ["systemctl", "--user", "reset-failed", "mishe-wake@steward.service"],
        ["systemctl", "--user", "stop", "mishe-deliver.service"],
        ["systemctl", "--user", "is-active", "mishe-wake@steward.service"],
    ):
        done = subprocess.run(args, env=env, capture_output=True, text=True)
        assert done.returncode == 0, (args, done.stdout, done.stderr)
        assert done.stdout.startswith("real:")


def test_systemctl_guard_never_shadows_systemctl_without_a_real_binary(home, monkeypatch):
    monkeypatch.setenv("PATH", "")
    assert wake._systemctl_guard(home) is None
    assert not (Path(home) / wake.SYSTEMCTL_GUARD_DIR_NAME / "systemctl").exists()


def test_no_yield_leaves_dispatch_unknown_and_cursor_unmoved(home):
    owed.touch_inbox(home, "genome")
    result = go(home, "genome", FakeEngine(lambda p, e: 0))
    assert result.outcome == "unknown"
    assert DispatchStore(home / "dispatch").read("genome").state.name == "unknown"
    assert owed.check(home, "genome", now=NOW).reasons == ["inbox"]


def test_engine_timeout_after_yield_receipt_completes_dispatch(home):
    owed.touch_inbox(home, "genome")

    def yielded_then_timed_out(prompt, env):
        do_yield(prompt, env)
        raise wake.EngineTimeout("exceeded hard cap")

    result = go(home, "genome", FakeEngine(yielded_then_timed_out))

    assert result.outcome == "completed"
    assert DispatchStore(home / "dispatch").read("genome").state.name == "completed"
    assert owed.check(home, "genome", now=NOW).reasons == []


def test_crash_mid_wake_is_unknown_and_next_wake_reconciles_first(home):
    owed.touch_inbox(home, "genome")
    def crash(p, e):
        raise RuntimeError("engine died")
    with pytest.raises(RuntimeError):
        go(home, "genome", FakeEngine(crash))
    assert DispatchStore(home / "dispatch").read("genome").state.name == "unknown"
    engine = FakeEngine(do_yield)
    result = go(home, "genome", engine)
    assert result.outcome == "reconciled"
    assert "RECONCILE FIRST" in engine.calls[0][1] and "worker raised" in engine.calls[0][1]
    assert DispatchStore(home / "dispatch").read("genome").state.name == "reconciled"
    assert owed.check(home, "genome", now=NOW).reasons == []


def test_unknown_effect_is_never_replayed_by_a_plain_dispatch(home):
    owed.touch_inbox(home, "genome")
    go(home, "genome", FakeEngine(lambda p, e: 0))          # leaves unknown
    keys = DispatchStore(home / "dispatch").used_keys("genome")
    go(home, "genome", FakeEngine(lambda p, e: 0))          # reconcile wake, no yield
    store_ = DispatchStore(home / "dispatch")
    assert store_.read("genome").state.name == "unknown"
    assert store_.read("genome").key in keys                 # same work, never a fresh claim


def test_reconcile_quota_refusal_waits_without_growing_dispatch_detail(home):
    # tgft trainer 2026-12-12: an open UNKNOWN dispatch whose reconcile engine is
    # quota-refused before any tool call (no effect) must wait for the reset, not
    # append a fresh unknown entry on every trigger.
    from mishe_tauftauf import claude_error_text
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord

    refusal = ("account out of quota before any tool call: usage_limit_reached "
               "You've hit your weekly limit · resets Jan 1, 3am (UTC)")

    class ExhaustedEngine(FakeEngine):
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None):
            raise wake.EngineExhausted(refusal)

    original = "engine exit 1 without a yield"
    DispatchStore(home / "dispatch").write(DispatchRecord(
        role="genome", key="wake-genome-open", state=UNKNOWN, detail=original, attempt=882))
    result = go(home, "genome", ExhaustedEngine(lambda *_: 0))
    assert result.outcome == "waiting" and result.detail == wake.MODEL_WAIT_DETAIL
    record = DispatchStore(home / "dispatch").read("genome")
    assert record.state.name == "unknown" and record.detail == original
    waits = intentions.list_(home, "genome")
    assert [item["id"] for item in waits] == [wake.MODEL_WAIT_ID]
    assert waits[0]["due"] == min(claude_error_text.reset_at({"result": refusal}, now=NOW),
                                  NOW + wake.QUOTA_WAIT_MAX_SECONDS)

def test_rate_limited_legacy_engine_holds_for_stated_retry_after(home):
    # finest-tunes trainer (2026-12-24): a legacy engine refused on 429 with retry-after 2512 s was
    # failed, and the next timer start called the same model again. The stated wait must hold it.
    refusal = "provider rate limit before any tool call: 429 Rate limit exceeded. retry-after-ms=2512000"

    class LimitedEngine(FakeEngine):
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None):
            self.calls.append(prompt_file)
            raise wake.EngineRateLimited(refusal)

    owed.touch_inbox(home, "genome")
    engine = LimitedEngine(lambda *_: 0)
    result = go(home, "genome", engine)
    waits = intentions.list_(home, "genome")
    assert result.outcome == "waiting" and result.detail == wake.MODEL_WAIT_DETAIL
    assert len(engine.calls) == 1
    assert [item["id"] for item in waits] == [wake.MODEL_WAIT_ID]
    assert waits[0]["due"] == NOW + 2512

    # A second trigger inside the window must not spawn the engine again.
    result = go(home, "genome", engine)
    assert result.outcome == "waiting" and len(engine.calls) == 1


def test_pending_quota_wait_defers_legacy_engine_without_calling_it(home):
    # Triggers before the armed reset must not delete the wait and call the spent
    # legacy engine again (tgft trainer loop, 2026-12-12).
    owed.touch_inbox(home, "genome")
    wake._arm_model_wait(home, "genome", now=NOW, due=NOW + 3600)
    engine = FakeEngine(do_yield)
    result = go(home, "genome", engine)
    assert result.outcome == "waiting" and result.detail == wake.MODEL_WAIT_DETAIL
    assert engine.calls == []
    assert DispatchStore(home / "dispatch").read("genome") is None
    waits = intentions.list_(home, "genome")
    assert [item["id"] for item in waits] == [wake.MODEL_WAIT_ID]
    assert waits[0]["due"] == NOW + 3600


def test_due_quota_wait_clears_and_calls_legacy_engine(home):
    owed.touch_inbox(home, "genome")
    wake._arm_model_wait(home, "genome", now=NOW, due=NOW)
    engine = FakeEngine(do_yield)
    result = wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW,
                           mail_reader=lambda *_: [], starter=lambda *_: None)
    assert result.outcome == "completed" and len(engine.calls) == 1
    assert wake.MODEL_WAIT_ID not in [i["id"] for i in intentions.list_(home, "genome")]


def test_command_that_never_started_is_a_plain_failure(home):
    owed.touch_inbox(home, "genome")
    def missing(p, e):
        raise wake.EngineNotStarted("no such binary")
    result = go(home, "genome", FakeEngine(missing))
    assert result.outcome == "failed"
    assert DispatchStore(home / "dispatch").read("genome").state.name == "failed"
    assert owed.check(home, "genome", now=NOW).reasons == ["inbox"]


def test_other_roles_open_dispatch_no_longer_blocks_a_start(home):
    owed.touch_inbox(home, "genome")
    go(home, "genome", FakeEngine(lambda p, e: 0))          # genome unknown
    owed.touch_inbox(home, "health")
    started = []
    engine = FakeEngine(do_yield)
    result = go(home, "health", engine, started)
    # Another role's open effect is its to reconcile: health runs its own work.
    assert result.outcome == "completed" and len(engine.calls) == 1
    assert started == ["genome"]                            # the owner's reconcile is offered first


def test_another_roles_open_record_does_not_block_a_role_with_its_own_work(home):
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord

    DispatchStore(home / "dispatch").write(DispatchRecord(
        role="health", key="wake-health-open", state=UNKNOWN, detail="effect unknown", pid=None, attempt=1))
    owed.touch_inbox(home, "genome")
    engine = FakeEngine(do_yield)
    assert go(home, "genome", engine).outcome == "completed"
    assert len(engine.calls) == 1


def test_two_open_records_the_second_role_owns_the_second(home):
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord

    dispatches = DispatchStore(home / "dispatch")
    dispatches.write(DispatchRecord(role="docs", key="legacy-docs", state=UNKNOWN,
                                    detail="effect unknown", pid=None, attempt=1))
    dispatches.write(DispatchRecord(role="genome", key="legacy-genome", state=UNKNOWN,
                                    detail="effect unknown", pid=None, attempt=1))
    assert [r.role for r in dispatches.open_records()] == ["docs", "genome"]   # head is another role
    engine = FakeEngine(do_yield)
    assert go(home, "genome", engine).outcome == "reconciled"
    assert dispatches.read("genome").state.name == "reconciled"
    assert dispatches.read("docs").state.name == "unknown"                     # untouched


def test_an_open_record_with_this_roles_key_still_blocks(home):
    from mishe_tauftauf.core.interfaces import COMPLETED, UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord

    # Key inequality, not only role inequality: a record carrying a key this role
    # already used is not replayable, whoever wrote it.
    store_ = DispatchStore(home / "dispatch")
    store_.write(DispatchRecord(role="health", key="shared-key", state=UNKNOWN,
                                detail="effect unknown", pid=None, attempt=1))
    store_.write(DispatchRecord(role="genome", key="shared-key", state=COMPLETED,
                                detail="earlier use", pid=None, attempt=1))
    owed.touch_inbox(home, "genome")
    engine = FakeEngine(do_yield)
    result = go(home, "genome", engine)
    assert result.outcome == "blocked" and engine.calls == []
    assert "health" in result.detail


def test_one_wake_at_a_time_and_next_owed_role_starts_on_exit(home):
    owed.touch_inbox(home, "genome")
    owed.touch_inbox(home, "docs")
    started, inner = [], []
    def script(prompt, env):
        inner.append(go(home, "docs", FakeEngine(do_yield)))   # while genome holds the lock
        return do_yield(prompt, env)
    result = go(home, "genome", FakeEngine(script), started)
    assert inner[0].outcome == "busy"
    assert result.outcome == "completed" and started == ["docs"]


def test_wake_waits_for_a_live_wake_to_release_the_lock(home):
    # A path trigger that lands during another wake must wait its turn, not exit 0 as busy.
    import fcntl, threading, time
    owed.touch_inbox(home, "genome")
    path = DispatchStore(home / "dispatch").lock_path
    path.parent.mkdir(parents=True, exist_ok=True)
    held, release = threading.Event(), threading.Event()
    def holder():
        with path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            held.set()
            release.wait(5)
    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(5)
    threading.Timer(0.3, release.set).start()
    started = time.monotonic()
    result = go(home, "genome", FakeEngine(do_yield), lock_wait=5.0)
    thread.join(5)
    assert result.outcome == "completed"
    assert time.monotonic() - started >= 0.2
    # The default (no wait) still refuses at once while the lock is held.
    held.clear(); release.clear()
    thread = threading.Thread(target=holder); thread.start(); held.wait(5)
    refusal = go(home, "genome", FakeEngine(do_yield))
    assert refusal.outcome == "busy" and "dispatch lock" in refusal.detail   # not a generic "another wake"
    release.set(); thread.join(5)
    # A queued start that times out because every slot is busy names the saturated slots, not
    # "another wake is running": 2026-12-19 field-review queued 30 min for a slot and the
    # journal only said the generic phrase, hiding that no slot had freed.
    slot = DispatchStore(home / "dispatch").slot_lock_path(0)
    slot.parent.mkdir(parents=True, exist_ok=True)
    held.clear(); release.clear()
    def slot_holder():
        with slot.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            held.set()
            release.wait(5)
    thread = threading.Thread(target=slot_holder); thread.start(); held.wait(5)
    result = go(home, "genome", FakeEngine(do_yield), lock_wait=0.05)
    release.set(); thread.join(5)
    assert result.outcome == "busy" and "all 1 wake slot(s) are busy" in result.detail


def test_a_wake_takes_one_slot_admission_across_barrier_and_dispatch(home, monkeypatch):
    owed.touch_inbox(home, "genome")
    admissions = []
    real_running = wake.Supervisor.running

    def observe(self, role):
        admissions.append(role)
        return real_running(self, role)

    monkeypatch.setattr(wake.Supervisor, "running", observe)
    result = go(home, "genome", FakeEngine(do_yield))
    assert result.outcome == "completed"
    # The old barrier entered running() once, released its slot and ticket, then
    # dispatch entered running() again, dropping the queue place under saturation.
    assert admissions == ["genome"]


def test_wake_started_while_same_role_runs_dispatches_new_work_after_it_ends(home, monkeypatch):
    import threading
    # The second start's exit sees the newer mail and would otherwise arm a real
    # transient systemd timer in the test runner's live user manager.
    monkeypatch.setattr(wake, "_arm_followup", lambda home, role: f"followup-{role}")
    owed.touch_inbox(home, "genome")
    first_started, release_first = threading.Event(), threading.Event()
    calls = []

    def script(prompt, env):
        calls.append(env["MISHE_WAKE_KEY"])
        if len(calls) == 1:
            first_started.set()
            assert release_first.wait(5)
        return do_yield(prompt, env)

    engine = FakeEngine(script)
    results = {}

    def run(name, now):
        results[name] = wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=now,
                                      mail_reader=lambda *a: [], starter=lambda *_: None,
                                      lock_wait=5.0)

    first = threading.Thread(target=run, args=("first", NOW))
    first.start()
    assert first_started.wait(5)
    # Newer mail arrives while the first wake is still running, so the queued start
    # has its own owed work once the role lock frees.
    owed.touch_inbox(home, "genome")
    second = threading.Thread(target=run, args=("second", NOW + 1))
    second.start()
    time.sleep(0.2)          # second reads the old STARTED record and waits on the role lock
    release_first.set()
    first.join(10)
    second.join(10)
    assert results["first"].outcome == "completed"
    # The queued start must not reconcile the record the first wake completed; it
    # dispatches its own wake, and the durable record stays a normal completion.
    assert results["second"].outcome == "completed"
    assert len(calls) == 2 and len(set(calls)) == 2
    assert DispatchStore(home / "dispatch").read("genome").state.name == "completed"


def test_hold_file_stops_every_wake(home):
    owed.touch_inbox(home, "genome")
    (home / "hold").write_text("held by owner")
    engine = FakeEngine(do_yield)
    result = go(home, "genome", engine)
    assert result.outcome == "held" and engine.calls == []
    # The start still counts for spacing, and the skip ledger marks it as not service.
    assert read_json(home / wake.START_LEDGER)["genome"] == NOW
    assert read_json(home / wake.UNSERVED_LEDGER)["genome"] == NOW


def test_promotion_hold_stops_the_speaker_and_background_roles(home):
    from mishe_tauftauf import hold_text
    (home / "walls" / "speaker.md").write_text("SPEAKER WALL")
    for role in ("genome", "speaker"):
        owed.touch_inbox(home, role)
    (home / "hold").write_text(hold_text.PROMOTION_PREFIX + "\npid=1 started=1\n")
    background = FakeEngine(do_yield)
    assert go(home, "genome", background).outcome == "held"
    assert background.calls == []
    speaker_engine = FakeEngine(do_yield)
    result = wake.run_wake(home, "speaker", roles=(*ROLES, "speaker"), engine=speaker_engine,
                           now=NOW, mail_reader=lambda *a: [], starter=[].append)
    assert result.outcome == "held" and speaker_engine.calls == []


def test_promotion_hold_start_waits_then_runs_instead_of_skipping(home, monkeypatch):
    from mishe_tauftauf import hold_text
    owed.touch_inbox(home, "genome")
    hold = home / "hold"
    hold.write_text(hold_text.PROMOTION_PREFIX + f"\npid={os.getpid()} started=1\n")
    monkeypatch.setattr(wake, "HOLD_WAIT_POLL_S", 0.01)
    cleared = threading.Event()

    def release():
        time.sleep(0.05)
        hold.unlink(missing_ok=True)
        cleared.set()

    thread = threading.Thread(target=release)
    thread.start()
    engine = FakeEngine(do_yield)
    result = wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW,
                           mail_reader=lambda *a: [], starter=[].append,
                           lock_wait=30, wall_clock=lambda: NOW)
    thread.join(5)
    assert cleared.is_set()
    assert result.outcome == "completed" and len(engine.calls) == 1
    assert "genome" not in (read_json(home / wake.UNSERVED_LEDGER) or {})
    assert "genome" not in (read_json(home / wake.REPLAY_LEDGER) or {})


def test_promotion_hold_wait_is_bounded_and_keeps_the_skip_record(home, monkeypatch):
    from mishe_tauftauf import hold_text
    owed.touch_inbox(home, "genome")
    (home / "hold").write_text(hold_text.PROMOTION_PREFIX + f"\npid={os.getpid()} started=1\n")
    monkeypatch.setattr(wake, "HOLD_WAIT_POLL_S", 0.01)
    engine = FakeEngine(do_yield)
    result = wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW,
                           mail_reader=lambda *a: [], starter=[].append, lock_wait=0.05,
                           wall_clock=lambda: NOW)
    assert result.outcome == "held" and engine.calls == []
    assert read_json(home / wake.UNSERVED_LEDGER)["genome"] == NOW
    assert read_json(home / wake.REPLAY_LEDGER)["genome"] == NOW


def test_a_start_queued_for_a_slot_waits_out_a_promotion_hold_instead_of_skipping(home, monkeypatch):
    import fcntl
    from mishe_tauftauf import hold_text
    owed.touch_inbox(home, "genome")
    monkeypatch.setattr(wake, "HOLD_WAIT_POLL_S", 0.01)
    # 2026-12-22 06:03Z/06:39Z: starts queued for a slot when the next promotion's hold
    # was written were recorded as unserved skips. A queued start must leave the queue,
    # wait the hold out without a slot, and then run the same trigger.
    slot = DispatchStore(home / "dispatch").slot_lock_path(0)
    slot.parent.mkdir(parents=True, exist_ok=True)
    hold = home / "hold"
    slot_busy = threading.Event()
    result = {}
    engine = FakeEngine(do_yield)

    def hold_slot():
        with slot.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            slot_busy.set()
            time.sleep(0.4)               # the start below is queued by now
            hold.write_text(hold_text.PROMOTION_PREFIX + f"\npid={os.getpid()} started=1\n")
            time.sleep(1.2)               # the start waits this out without a slot
            hold.unlink(missing_ok=True)
    holder = threading.Thread(target=hold_slot)
    holder.start()
    assert slot_busy.wait(5)
    result["r"] = wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW, timeout=60,
                                mail_reader=lambda *a: [], starter=[].append, lock_wait=1.5,
                                wall_clock=lambda: NOW)
    holder.join(10)
    assert result["r"].outcome == "completed" and len(engine.calls) == 1
    assert "genome" not in (read_json(home / wake.UNSERVED_LEDGER) or {})
    assert "genome" not in (read_json(home / wake.REPLAY_LEDGER) or {})


def test_promotion_hold_wait_stops_at_the_unit_start_budget(home, monkeypatch):
    """Chained holds must not consume the unit's TimeoutStartSec so the engine gets killed.

    2026-12-23 pub: a start queued at 16:03 waited 76 min in holds/queue, wrote its prompt at
    17:19, and systemd killed it at 17:38 (TimeoutStartSec=5700) mid-wake, firing the failure
    signal. The wait must stop cleanly with the replay recorded once its budget is spent."""
    from mishe_tauftauf import hold_text
    owed.touch_inbox(home, "genome")
    (home / "hold").write_text(hold_text.PROMOTION_PREFIX + f"\npid={os.getpid()} started=1\n")
    monkeypatch.setattr(wake, "HOLD_WAIT_POLL_S", 0.01)
    # Unit budget 70.3 s, engine ceiling 10 s (legacy engine), 60 s teardown margin -> 0.3 s to wait.
    monkeypatch.setattr(wake.units, "WAKE_START_TIMEOUT", 70.3)
    monkeypatch.setattr(wake, "WAKE_TEARDOWN_MARGIN_S", 60.0)
    engine = FakeEngine(do_yield)
    started = time.monotonic()
    result = wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW, timeout=10,
                           mail_reader=lambda *a: [], starter=[].append, lock_wait=30,
                           wall_clock=lambda: NOW)
    assert time.monotonic() - started < 3.0
    assert result.outcome == "held" and engine.calls == []
    assert read_json(home / wake.UNSERVED_LEDGER)["genome"] == NOW
    assert read_json(home / wake.REPLAY_LEDGER)["genome"] == NOW


def test_wait_for_promotion_hold_returns_at_once_for_manual_or_dead_holds(home):
    from mishe_tauftauf import hold_text
    slept = []
    clock = lambda: 0.0
    (home / "hold").write_text("held by owner")
    assert wake._wait_for_promotion_hold(home, wait_s=60, sleep=slept.append, clock=clock) is False
    assert slept == []
    (home / "hold").write_text(hold_text.PROMOTION_PREFIX + "\npid=999999999 started=1\n")
    assert wake._wait_for_promotion_hold(home, wait_s=60, sleep=slept.append, clock=clock) is False
    assert slept == []


def test_wait_for_promotion_hold_clears_when_file_disappears(home):
    from mishe_tauftauf import hold_text
    path = home / "hold"
    path.write_text(hold_text.PROMOTION_PREFIX + f"\npid={os.getpid()} started=1\n")
    now = [0.0]

    def fake_sleep(seconds):
        now[0] += seconds
        path.unlink(missing_ok=True)

    assert wake._wait_for_promotion_hold(home, wait_s=60, sleep=fake_sleep, clock=lambda: now[0]) is True
    assert now[0] > 0


def test_manual_hold_still_stops_the_speaker(home):
    (home / "walls" / "speaker.md").write_text("SPEAKER WALL")
    owed.touch_inbox(home, "speaker")
    (home / "hold").write_text("held by owner")
    engine = FakeEngine(do_yield)
    result = wake.run_wake(home, "speaker", roles=(*ROLES, "speaker"), engine=engine,
                           now=NOW, mail_reader=lambda *a: [], starter=[].append)
    assert result.outcome == "held" and engine.calls == []


def test_worker_skipping_on_arrived_admission_records_the_unserved_start(home):
    from types import SimpleNamespace
    owed.touch_inbox(home, "genome")
    (home / "work").mkdir(exist_ok=True)
    (home / "work" / "delivery-admission.json").write_text("{}")
    worker = wake._Worker(home, FakeEngine(do_yield), NOW, lambda *a: [], home, 30)
    result = worker.run(SimpleNamespace(role="genome", key="k", payload={}))
    assert result.outcome == "skipped" and "admission" in result.detail
    assert read_json(home / wake.UNSERVED_LEDGER)["genome"] == NOW


def test_yield_again_and_when_write_intentions(home):
    owed.touch_inbox(home, "genome")
    def script(p, e):
        return do_yield(p, e, again=3600, when={"signal": "ci", "equals": "RED"}, continue_=True)
    go(home, "genome", FakeEngine(script))
    ids = sorted(i["id"] for i in intentions.list_(home, "genome"))
    assert ids == ["again", "continue", "idle-initiative", "when-ci"]


def test_yield_twice_is_idempotent(home):
    owed.touch_inbox(home, "genome")
    def twice(p, e):
        do_yield(p, e)
        return do_yield(p, e)
    assert go(home, "genome", FakeEngine(twice)).outcome == "completed"


def test_arm_targets_earliest_of_intention_due_and_signal_expiry(home):
    intentions.add(home, "genome", "x", note="n", due=5000.0)
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")        # expires 1060
    seen = []
    assert arm.arm(home, scheduler=seen.append) == 1060.0 and seen == [1060.0]
    store.expire(home, now=1100.0)
    arm.arm(home, scheduler=seen.append)
    assert seen[-1] == 5000.0


def test_arm_with_nothing_to_wait_for_clears_the_timer(home):
    # A registered signal that was never observed is itself something to wait for: its grace
    # deadline is when it turns UNKNOWN and wakes its subscribers. Once that has happened and
    # nothing else is due, the timer is cleared.
    seen = []
    assert arm.arm(home, scheduler=seen.append) == NOW + 60
    store.expire(home, now=NOW + 61)
    seen = []
    assert arm.arm(home, scheduler=seen.append) is None and seen == [None]


def test_due_expires_signals_then_rearms(home):
    store.observe(home, "ci", "GREEN", now=1000.0, source="t")
    seen = []
    changed = arm.due(home, now=1100.0, scheduler=seen.append)
    assert changed == ["ci"] and seen == [None]


def test_engine_pid_is_published_to_the_open_record_while_it_runs(home):
    owed.touch_inbox(home, "genome")
    seen = []
    class PidEngine:
        def run(self, prompt_file, *, env, cwd, timeout, on_start=None):
            on_start(4242)
            seen.append(DispatchStore(home / "dispatch").read("genome").pid)
            return do_yield("", env)
    go(home, "genome", PidEngine())
    assert seen == [4242]


def test_live_worker_blocks_reconcile(home):
    owed.touch_inbox(home, "genome")
    go(home, "genome", FakeEngine(lambda p, e: 0))                      # unknown
    store_ = DispatchStore(home / "dispatch")
    rec = store_.read("genome")
    from mishe_tauftauf.core.state import DispatchRecord
    store_.write(DispatchRecord(role="genome", key=rec.key, state=rec.state, detail=rec.detail,
                                pid=os.getpid(), attempt=rec.attempt))   # a live pid
    engine = FakeEngine(do_yield)
    assert go(home, "genome", engine).outcome == "blocked" and engine.calls == []


def test_due_offers_the_first_owed_role_only(home):
    owed.touch_inbox(home, "health")
    owed.touch_inbox(home, "docs")
    started = []
    arm.due(home, now=NOW, scheduler=lambda t: None, roles=ROLES, starter=started.append)
    assert started == ["health"]          # roles are checked in the order given; the wake chain does the rest



def test_due_skips_an_unavailable_role_and_offers_the_next_owed_role(home):
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {
        "genome": [{"engine": "omp", "model": "provider/model", "account": "missing"}],
    }})
    owed.touch_inbox(home, "genome")
    owed.touch_inbox(home, "health")
    started = []

    def starter(role):
        started.append(role)
        return True

    arm.due(home, now=NOW, scheduler=lambda _t: None, roles=["genome", "health"], starter=starter)

    assert started == ["health"]
    assert [item["id"] for item in intentions.list_(home, "genome")] == [wake.MODEL_WAIT_ID]



def test_speaker_has_its_own_short_start_spacing_lane(home):
    calls = []
    def starter(role):
        calls.append(role)
        return True
    kind, first = wake._start(home, "speaker", starter, lambda: NOW)
    assert kind == "start" and calls == ["speaker"]
    kind, wait = wake._start(home, "speaker", starter, lambda: NOW + 1)
    assert kind == "wait" and wait == wake.INTERACTIVE_START_SPACING_SECONDS - 1
    kind, second = wake._start(home, "speaker", starter, lambda: NOW + wake.INTERACTIVE_START_SPACING_SECONDS)
    assert kind == "start" and calls == ["speaker", "speaker"]


def test_speaker_skips_the_shared_pressure_start_spacing_gate(home, monkeypatch):
    monkeypatch.setattr(wake, "_pressure_reading", lambda *a: (True, None))
    ledger = {wake.PRESSURE_GATE_KEY: NOW + 20}
    assert wake._start_once(home, ledger, "speaker", None, lambda: NOW)[0] == "start"
    ledger = {wake.PRESSURE_GATE_KEY: NOW + 20}
    kind, wait = wake._start_once(home, ledger, "genome", None, lambda: NOW)
    assert kind == "wait" and wait == 20


def test_due_respects_the_start_spacing_ledger(home):
    # The due handler is the timer that retries every OVERDUE_RETRY_SECONDS (120 s, under the 150 s
    # spacing). A raw start here bypassed the spacing; for a continuously owed role it restarted the
    # wake faster than a path-triggered debounce could win the slot, starving the debounce into its
    # systemd TimeoutStartSec (RED failed-mishe-wake-debounce-genome-service, 2026-11-15). It must go
    # through the shared ledger like every other path.
    owed.touch_inbox(home, "health")
    started = []

    def starter(role):
        started.append(role)
        return True

    arm.due(home, now=NOW, scheduler=lambda t: None, roles=["health"], starter=starter)
    assert started == ["health"]          # nothing recent: the owed role is started
    started.clear()
    arm.due(home, now=NOW + 1, scheduler=lambda t: None, roles=["health"], starter=starter)
    assert started == []                  # the first start was recorded: inside the spacing nothing is sent


def test_dossier_carries_the_doctrine_and_the_yield_command(home):
    owed.touch_inbox(home, "genome")
    engine = FakeEngine(do_yield)
    go(home, "genome", engine)
    prompt = engine.calls[0][1]
    assert "# Mishe doctrine" in prompt and "mishe yield" in prompt
    assert "tmux" not in prompt and "seed yield" not in prompt


def test_each_roles_unknown_dispatch_reconciles_independently(home):
    from mishe_tauftauf.core.state import DispatchRecord
    from mishe_tauftauf.core.interfaces import UNKNOWN

    dispatches = DispatchStore(home / "dispatch")
    for role in ("genome", "health", "docs"):
        dispatches.write(DispatchRecord(role=role, key=f"legacy-{role}", state=UNKNOWN,
                                       detail="original effect unknown", pid=None, attempt=1))
    engine = FakeEngine(do_yield)
    # One role's open effect no longer freezes the others: each role reconciles its
    # own record, never the head's, and its key is never replayed.
    for role in ROLES:
        key = dispatches.read(role).key
        result = go(home, role, engine)
        assert result.outcome == "reconciled"
        assert dispatches.read(role).state.name == "reconciled"
        assert dispatches.read(role).key == key            # same work, never a fresh claim
    assert len(engine.calls) == 3
    assert all("RECONCILE FIRST" in prompt for _, prompt in engine.calls)


def test_continuously_owed_early_roles_do_not_starve_steward(home):
    roles = ["docs", "genome", "health", "steward"]
    for role in roles:
        owed.touch_inbox(home, role)
    selected = []
    previous = "docs"
    for _ in range(len(roles)):
        previous = wake.next_role(home, roles, now=NOW, exclude=previous)
        selected.append(previous)
    assert selected == ["genome", "health", "steward", "docs"]


def test_rotation_still_prioritizes_unknown_effects(home):
    from mishe_tauftauf.core.state import DispatchRecord
    from mishe_tauftauf.core.interfaces import UNKNOWN
    for role in ["docs", "genome", "health", "steward"]:
        owed.touch_inbox(home, role)
    DispatchStore(home / "dispatch").write(DispatchRecord(role="docs", key="old", state=UNKNOWN))
    assert wake.next_role(home, ["docs", "genome", "health", "steward"], now=NOW, exclude="health") == "docs"


def test_a_wake_restores_its_memory_floor_and_records_the_reading(home, monkeypatch):
    """The wake raises its own throttle when a protected host drop-in shadowed it.

    The engine stalls at the host's 1 GiB throttle and the wake runs out its
    budget instead of working (2026-11-10: five MiniMax wakes timed out at
    1800 s), so the floor is restored before the engine starts.
    """
    from mishe_tauftauf import wake_memory
    asked = []

    class FakeMemory:
        def own_unit_name(self, role, prefix="mishe"):
            return f"mishe-wake@{role}.service"

        def ensure_wake_memory_high(self, unit, *, floor=None):
            asked.append(unit)
            return {"unit": unit, "before": 1073741824, "after": 1610612736, "applied": True}

        def memory_high_path(self, unit):
            return None

    monkeypatch.setattr(wake_memory, "own_unit_name", FakeMemory().own_unit_name)
    monkeypatch.setattr(wake_memory, "ensure_wake_memory_high", FakeMemory().ensure_wake_memory_high)
    monkeypatch.setattr(wake_memory, "memory_high_path", FakeMemory().memory_high_path)

    owed.touch_inbox(home, "genome")
    engine = FakeEngine(do_yield)
    result = go(home, "genome", engine)
    assert result.outcome == "completed"
    # Once before the dispatch lock wait, once at engine start to re-assert after any
    # reload that landed during the wait and to record the evidence reading.
    assert asked == ["mishe-wake@genome.service", "mishe-wake@genome.service"]
    records = list((home / "wakes").glob("*.memory.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text())
    assert record["applied"] is True and record["before"] == 1073741824




def test_wake_raises_the_floor_before_the_dispatch_lock_wait(home, monkeypatch):
    """The floor must be applied before dispatch waits for a slot, not only at engine start.

    2026-11-18: an idle wake unit waited ~50 s for a dispatch slot at the host drop-in's
    1G and wake-memory-floor went RED. On the old code the first floor call came after
    both lock acquisitions, so this ordering assertion fails.
    """
    from mishe_tauftauf import wake_memory
    order = []

    monkeypatch.setattr(wake_memory, "own_unit_name",
                        lambda role, prefix="mishe": f"mishe-wake@{role}.service")

    def ensure(unit, *, floor=None):
        order.append("floor")
        return {"unit": unit, "before": 1073741824, "after": 1610612736, "applied": True}

    monkeypatch.setattr(wake_memory, "ensure_wake_memory_high", ensure)
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda unit: None)

    real_running = wake.Supervisor.running

    def running(self, role):
        order.append("lock")
        return real_running(self, role)

    monkeypatch.setattr(wake.Supervisor, "running", running)

    owed.touch_inbox(home, "genome")
    result = go(home, "genome", FakeEngine(do_yield))
    assert result.outcome == "completed"
    assert order[0] == "floor", order
    assert "lock" in order, order

def test_wake_guard_reasserts_floor_when_reload_lands_before_engine(home, monkeypatch):
    """A delivery reload after the early raise must not leave the unit throttled until engine start.

    2026-11-19 03:03:48Z senses went RED: moving-pin-delivery reloaded the protected host
    drop-in's 1G onto the running cgroup after run_wake's early raise but before _execute's
    restore, and no guard existed yet for that gap.
    """
    from mishe_tauftauf import wake_memory
    cgroup = home / "cgroup"
    cgroup.mkdir()
    high = cgroup / "memory.high"
    high.write_text("1610612736", encoding="utf-8")
    (cgroup / "memory.max").write_text("max", encoding="utf-8")
    unit = "mishe-wake@genome.service"
    monkeypatch.setattr(wake_memory, "own_unit_name", lambda role, prefix="mishe": unit)
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda u: cgroup)

    def ensure(u, *, floor=None):
        return {"unit": u, "before": 1073741824, "after": 1610612736, "applied": True}

    monkeypatch.setattr(wake_memory, "ensure_wake_memory_high", ensure)
    real_running = wake.Supervisor.running
    seen = []

    def running(self, role):
        high.write_text("1073741824", encoding="utf-8")   # the reload lands after the early raise
        deadline = time.monotonic() + 6.0
        while high.read_text(encoding="utf-8").strip() != "1610612736" and time.monotonic() < deadline:
            time.sleep(0.02)
        seen.append(high.read_text(encoding="utf-8").strip())
        return real_running(self, role)

    monkeypatch.setattr(wake.Supervisor, "running", running)
    owed.touch_inbox(home, "genome")
    assert go(home, "genome", FakeEngine(do_yield)).outcome == "completed"
    assert seen == ["1610612736"]
    startup = json.loads((home / "wakes" / "genome.startup-memory.json").read_text())
    assert startup["guard"]["reverts"] >= 1 and startup["guard"]["repaired"] >= 1

def test_unprintable_engine_error_keeps_the_original_and_closes_the_dispatch(home):
    """Caller-level: the supervisor's UNKNOWN write must not format the error into a new exception."""
    class UnprintableError(Exception):
        def __str__(self):
            raise ValueError("cannot format")

    original = UnprintableError()
    owed.touch_inbox(home, "genome")

    def boom(p, e):
        raise original

    with pytest.raises(UnprintableError) as caught:
        go(home, "genome", FakeEngine(boom))
    assert caught.value is original
    record = DispatchStore(home / "dispatch").read("genome")
    assert record.state.name == "unknown"
    assert "UnprintableError" in record.detail
    assert owed.check(home, "genome", now=NOW).reasons == ["inbox"]   # cursor unmoved: no silent replay


def test_ledger_lock_wait_is_bounded_and_starter_runs_outside_it(home):
    # 2026-12-08 03:36Z: ~20 producers were SIGTERMed inside _ledger_update's unbounded flock wait,
    # each holding the ledger while it ran systemctl start --no-block (and, from the standing-start
    # path, a full engine admission check). A held ledger must fail the caller visibly after the
    # bound, and a peer must be able to take the lock while the starter runs.
    import fcntl, threading, time
    lock = (home / wake.START_LEDGER).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    held, release = threading.Event(), threading.Event()

    def holder():
        with lock.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            handle.write("pid=4242 since=2026-12-11T09:02:00Z argv=holder --arg\n")
            handle.flush()
            held.set()
            release.wait(10)

    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(5)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError) as caught:
            wake._ledger_update(home, lambda _ledger: None, timeout=0.3)
    finally:
        release.set()
        thread.join(5)
    assert time.monotonic() - started < 5
    # A timeout names the holder: 2026-12-11 06:49-06:58Z producer starts were killed after
    # "held after 30.0s" with no way to tell a long section from a stalled writeback.
    assert "pid=4242" in str(caught.value) and "argv=holder --arg" in str(caught.value)
    # The next holder overwrites the record instead of appending to it.
    wake._ledger_update(home, lambda ledger: ledger.update(peer=1))
    assert "pid=4242" not in lock.read_text()

    # The starter runs after the ledger is released, so a peer can update the ledger meanwhile.
    peer_done = threading.Event()

    def peer():
        wake._ledger_update(home, lambda ledger: ledger.update(peer=1))
        peer_done.set()

    def starter(_role):
        thread = threading.Thread(target=peer)
        thread.start()
        assert peer_done.wait(5), "ledger still held during the starter"
        thread.join(5)
        return True

    assert wake._ledger_start(home, "genome", starter, clock=lambda: NOW) == "start"


def test_contended_lock_settles_against_the_request_time_read_under_the_lock(home):
    # Review of 16da59c5: _start read its clock before the lock wait, while _start_once re-read it
    # under the lock. The settle must use the locked read, or a refused start leaves its
    # write-ahead record behind and an accepted one keeps the write-ahead value.
    import itertools
    def contended():
        ticks = itertools.count()
        # Outer read NOW, locked read NOW+10 (a contended lock between them), settle reads NOW+10.
        return lambda: NOW + (0 if next(ticks) == 0 else 10)
    assert wake._start(home, "genome", lambda _role: False, contended())[0] == "refused"
    path = home / wake.START_LEDGER
    ledger = json.loads(path.read_text()) if path.exists() else {}
    assert "genome" not in ledger, ledger

    assert wake._start(home, "genome", lambda _role: True, contended())[0] == "start"
    assert json.loads(path.read_text())["genome"] == NOW + 10


def test_ledger_writes_do_not_fsync_under_the_shared_lock(home, monkeypatch):
    # 2026-12-10 15:44-15:46Z: 54 processes timed out on the start ledger lock in three minutes
    # while root-filesystem fsync stalls reached 21.6 s. The ledger write runs inside the lock,
    # so each sync paid the stall for every waiting peer. The ledger must stay unsynced;
    # other state files keep their durable default.
    synced = []
    real_fsync = wake.os.fsync
    monkeypatch.setattr(wake.os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd))[1])

    wake.record_wake_start(home, "genome", now=NOW)
    assert wake._start(home, "genome", lambda _role: True, lambda: NOW + 200)[0] == "start"
    assert synced == []
    assert json.loads((home / wake.START_LEDGER).read_text())["genome"] == NOW + 200

    from mishe_tauftauf.state_files import write_json
    write_json(home / "durable.json", {"kept": True})
    assert len(synced) == 1


def test_quota_cooled_candidates_wait_until_the_stated_reset(home, monkeypatch):
    """A spent account is not re-started every few minutes: the wait is armed to the trusted reset.

    Observed 2026-12-12: tgft-wake@trainer.service failed every ~2.5 min with
    "usage_limit_reached You've hit your weekly limit · resets Dec 16, 3am (UTC)" while the
    router had already cooled the account; the reoffer kept dispatching into that cool-off.
    """
    from mishe_tauftauf import engine_router

    reset = 1000.0 + 24 * 3600
    candidate = {"engine": "claude", "model": "claude-haiku-5-5", "account": None}
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": [candidate]}})
    key = engine_router.candidate_key(candidate)
    engine_router._save_state(home, {"cooling": {key: reset * 1000}, "cooled_at": {key: NOW * 1000}})
    owed.touch_inbox(home, "genome")
    monkeypatch.setattr(router, "credential_available", lambda _model, _env=None: True)
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)
    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", lambda _cand: pytest.fail("a cooling candidate was built"))

    result = go(home, "genome", engine)

    waits = intentions.list_(home, "genome")
    assert result.outcome == "waiting" and result.detail == wake.MODEL_WAIT_DETAIL
    assert [item["id"] for item in waits] == [wake.MODEL_WAIT_ID]
    assert waits[0]["due"] == reset


def test_short_rate_limit_cooling_keeps_the_normal_recheck(home, monkeypatch):
    from mishe_tauftauf import engine_router

    candidate = {"engine": "claude", "model": "claude-haiku-5-5", "account": None}
    write_json(home / "engine" / "routes.json", {"version": 1, "roles": {"genome": [candidate]}})
    key = engine_router.candidate_key(candidate)
    engine_router._save_state(home, {"cooling": {key: (NOW + 300) * 1000}, "cooled_at": {key: NOW * 1000}})
    owed.touch_inbox(home, "genome")
    monkeypatch.setattr(router, "credential_available", lambda _model, _env=None: True)
    monkeypatch.setattr(wake.wake_memory, "memory_high_path", lambda _unit: None)
    engine = engines.for_role(home, "genome")
    monkeypatch.setattr(engine, "_build", lambda _cand: pytest.fail("a cooling candidate was built"))

    go(home, "genome", engine)

    waits = intentions.list_(home, "genome")
    assert waits[0]["due"] == NOW + wake.MODEL_WAIT_SECONDS


def test_settle_after_an_accepted_start_survives_a_ledger_timeout(home, monkeypatch, capsys):
    # 2026-12-12 17:43-17:45Z: 18 producer units exited status=2 after "start ledger lock ...
    # held after 30.0s", each after its wake request had already been accepted by systemd (the
    # request runs outside the lock). The settle's lock wait must not turn a real start into a
    # failed unit: it is reported, the write-ahead record stays (peers space against it), and
    # _start still returns "start".
    import fcntl, threading
    calls = []
    monkeypatch.setattr(wake, "LEDGER_LOCK_WAIT_SECONDS", 0.3)
    lock = (home / wake.START_LEDGER).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    held, release = threading.Event(), threading.Event()

    def holder():
        with lock.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            held.set()
            release.wait(10)

    thread = threading.Thread(target=holder)

    def starter(role):
        # The request is accepted; a peer then holds the ledger while this caller settles.
        calls.append(role)
        thread.start()
        assert held.wait(5)
        return True

    try:
        kind, _ = wake._start(home, "genome", starter, lambda: NOW + 200)
    finally:
        release.set()
        thread.join(5)
    assert kind == "start" and calls == ["genome"]
    assert "ledger settle after start of genome skipped" in capsys.readouterr().err
    # The write-ahead record is kept, so the next start still spaces against it.
    assert json.loads((home / wake.START_LEDGER).read_text())["genome"] > NOW + 200


def _hold_ledger(home):
    """A thread holding the ledger flock; returns (thread, release, held)."""
    import fcntl, threading
    lock = (home / wake.START_LEDGER).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    held, release = threading.Event(), threading.Event()

    def holder():
        with lock.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            held.set()
            release.wait(10)

    thread = threading.Thread(target=holder)
    thread.start()
    assert held.wait(5)
    return thread, release


def test_reserve_ledger_timeout_defers_without_calling_the_starter(home, monkeypatch, capsys):
    # 2026-12-13 08:02Z: ~24 producer units died status=2 in the arm tail
    # (resume_owed -> _ledger_start -> reserve) after their check had completed and
    # observed its signal. A contended reserve must report "wait" (role stays owed,
    # next arm retries) and must never request a start it could not reserve.
    monkeypatch.setattr(wake, "LEDGER_LOCK_WAIT_SECONDS", 0.3)
    thread, release = _hold_ledger(home)
    calls = []
    try:
        kind, value = wake._start(home, "genome", calls.append, lambda: NOW)
    finally:
        release.set()
        thread.join(5)
    assert (kind, value) == ("wait", wake.START_SPACING_SECONDS)
    assert calls == []
    assert "ledger reserve for genome deferred" in capsys.readouterr().err


def test_refused_restore_ledger_timeout_still_reports_refused(home, monkeypatch, capsys):
    # The refused branch of _settle_start restores the write-ahead record under the
    # ledger; a burst timeout there must not turn a real refusal into a crashed
    # unit. The write-ahead stays (peers space against it: errs toward waiting).
    monkeypatch.setattr(wake, "LEDGER_LOCK_WAIT_SECONDS", 0.3)

    def starter(role):
        # Refusal is real; a peer then seizes the ledger before the restore.
        holder_thread, holder_release = _hold_ledger(home)
        starter.thread, starter.release = holder_thread, holder_release
        return False

    try:
        kind, value = wake._start(home, "genome", starter, lambda: NOW)
    finally:
        starter.release.set()
        starter.thread.join(5)
    assert (kind, value) == ("refused", None)
    assert "ledger restore after refused start of genome skipped" in capsys.readouterr().err


def test_a_mail_read_failure_is_a_visible_unknown_wake_in_history(home):
    # DM 312970: a wake whose mail read raised settled its dispatch UNKNOWN but wrote no
    # wake-gate rows, so `mishe history` said "no wakes recorded yet" although it ran.
    from mishe_tauftauf import history
    owed.touch_inbox(home, "genome")

    def fail_read(*args):
        raise OSError("controlled mail failure")

    engine = FakeEngine(do_yield)
    with pytest.raises(OSError, match="controlled mail failure"):
        wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW,
                      mail_reader=fail_read, starter=lambda _: None)
    assert engine.calls == []

    entries = history.wakes(home, "genome")
    assert len(entries) == 1 and entries[0]["state"] == "unknown"
    assert entries[0]["result"] is None
    assert "mail read raised" in entries[0]["detail"] and "controlled mail failure" in entries[0]["detail"]
    assert "1 recorded wake(s)" in history.format_history("genome", entries)


def test_reconcile_mail_read_failure_keeps_original_exception(home):
    # A reconcile wake's `supervisor` parameter shadowed the module of the same name, so the
    # mail-read error path raised AttributeError instead of the real read error (tgft wakes,
    # 2026-12-17: chat.log feed-corrupt masked behind 'Supervisor' has no attribute).
    from mishe_tauftauf import history
    owed.touch_inbox(home, "genome")

    def crash(p, e):
        raise RuntimeError("engine died")

    with pytest.raises(RuntimeError):
        go(home, "genome", FakeEngine(crash))
    assert DispatchStore(home / "dispatch").read("genome").state.name == "unknown"

    def fail_read(*args):
        raise OSError("controlled reconcile mail failure")

    engine = FakeEngine(do_yield)
    with pytest.raises(OSError, match="controlled reconcile mail failure"):
        wake.run_wake(home, "genome", roles=ROLES, engine=engine, now=NOW + 1,
                      mail_reader=fail_read, starter=lambda _: None)
    assert engine.calls == []
    entries = history.wakes(home, "genome")
    assert "controlled reconcile mail failure" in entries[-1]["detail"]
    assert "mail read raised" in entries[-1]["detail"]


def test_resume_owed_shares_one_ledger_wait_budget_across_roles(home, monkeypatch, capsys):
    # 2026-12-15 15:44-15:46Z: mishe-producer-dispatch (TimeoutStartSec=110) was killed after its
    # arm tail waited 30 s on the ledger for one role. Each role could wait 30 s per ledger step
    # (reserve and settle), while UNIT_START_SLACK_S budgets exactly one 30 s wait, so two
    # contended roles exceeded the unit timeout by construction. The loop must give the whole
    # set one budget, still attempt every role (a deferred role stays owed), and never wait
    # unbounded.
    import fcntl, threading
    monkeypatch.setattr(wake, "LEDGER_LOCK_WAIT_SECONDS", 0.6)
    lock = (home / wake.START_LEDGER).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    held, release = threading.Event(), threading.Event()

    def holder():
        with lock.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            held.set()
            release.wait(20)

    thread = threading.Thread(target=holder)
    thread.start()
    assert held.wait(5)
    for role in ("genome", "health", "docs"):
        owed.touch_inbox(home, role)
    calls = []
    started_at = time.monotonic()
    try:
        resumed = wake.resume_owed(home, ["genome", "health", "docs"], now=NOW,
                                   starter=calls.append)
    finally:
        release.set()
        thread.join(5)
    elapsed = time.monotonic() - started_at
    assert resumed == ["genome", "health", "docs"]
    assert calls == []
    # One budget, not one per role: a per-role wait would take >= 3 * 0.6 s (plus settles).
    assert elapsed < 2 * 0.6, elapsed
    err = capsys.readouterr().err
    for role in resumed:
        assert f"ledger reserve for {role} deferred" in err


def test_admission_skip_replays_after_admission_clears(home, monkeypatch):
    from types import SimpleNamespace
    (home / "work").mkdir(exist_ok=True)
    admission = home / "work" / "delivery-admission.json"
    admission.write_text("{}")
    worker = wake._Worker(home, FakeEngine(do_yield), NOW, lambda *a: [], home, 30)
    result = worker.run(SimpleNamespace(role="genome", key="k", payload={}))
    assert result.outcome == "skipped" and "admission" in result.detail
    assert json.loads((home / wake.REPLAY_LEDGER).read_text()) == {"genome": NOW}
    admission.unlink()
    started = []
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("S", (), {"reasons": []})())
    monkeypatch.setattr(wake, "systemd_starter", started.append)
    assert wake.resume_owed(home, ["genome"], now=NOW, clock=lambda: NOW) == ["genome"]
    assert started == ["genome"]


def test_resume_owed_starts_pending_replays_before_fresh_roles(home, monkeypatch):
    # 2026-12-20 16:29-17:10Z: a hold release started 11 wakes at once into 5 slots.
    # Replay roles entered behind fresh wakes and waited ~20 min for a slot, so their
    # skip stamps aged 38-41 min past the 1800 s bound. Pending replays already waited
    # out the fence; start them first, oldest stamp first, so they take the low tickets.
    from types import SimpleNamespace
    fresh = {"pub", "docs"}
    stamps = {"health": NOW - 1200, "system1": NOW - 900, "genome": NOW - 600}
    for role, stamp in stamps.items():
        wake.record_wake_unserved(home, role, now=stamp)
    monkeypatch.setattr(owed, "check", lambda home, role, now: SimpleNamespace(
        reasons=["inbox"] if role in fresh else [], spontaneous_only=False))
    started = []
    monkeypatch.setattr(wake, "systemd_starter", started.append)
    resumed = wake.resume_owed(home, ["pub", "docs", "genome", "health", "system1"],
                               now=NOW, clock=lambda: NOW)
    assert started == ["health", "system1", "genome", "pub", "docs"]
    assert resumed == ["health", "system1", "genome", "pub", "docs"]


def test_pending_replay_stamps_skips_malformed_values(home):
    huge = "9" * 400
    (home / wake.REPLAY_LEDGER).write_text(
        '{"health": 10, "docs": 1e309, "genome": ' + huge + '}', encoding="utf-8")
    assert wake.pending_replays(home) == {"health"}


def test_running_wake_clears_pending_replay(home):
    owed.touch_inbox(home, "genome")
    wake.record_wake_unserved(home, "genome", now=NOW - 60)
    result = go(home, "genome", FakeEngine(do_yield))
    assert result.outcome == "completed"
    assert json.loads((home / wake.REPLAY_LEDGER).read_text()) == {}


def test_skipped_replay_keeps_pending_entry(home):
    owed.touch_inbox(home, "genome")
    (home / "hold").write_text("held")
    result = go(home, "genome", FakeEngine(do_yield))
    assert result.outcome == "held"
    assert json.loads((home / wake.REPLAY_LEDGER).read_text())["genome"] == NOW


def test_nothing_owed_replay_clears_pending_entry(home):
    from types import SimpleNamespace
    wake.record_wake_unserved(home, "genome", now=NOW - 60)
    worker = wake._Worker(home, FakeEngine(do_yield), NOW, lambda *a: [], home, 30)
    result = worker.run(SimpleNamespace(role="genome", key="k", payload={}))
    assert result.outcome == "skipped" and result.detail == "nothing owed"
    assert json.loads((home / wake.REPLAY_LEDGER).read_text()) == {}


def test_wake_exit_arms_one_followup_for_inbox_touched_during_the_wake(home, monkeypatch):
    owed.touch_inbox(home, "genome")
    armed = []
    monkeypatch.setattr(wake, "_arm_followup",
                        lambda home, role: armed.append(role) or f"followup-{role}")

    def yield_after_new_mail(prompt, env):
        owed.touch_inbox(home, "genome")      # a DM lands while this wake is running
        do_yield(prompt, env)
        return 0

    result = go(home, "genome", FakeEngine(yield_after_new_mail))
    assert result.outcome == "completed"
    assert armed == ["genome"]
    # The follow-up wake reads the trigger the first wake missed; its own exit needs no third wake.
    result = wake.run_wake(home, "genome", roles=ROLES, engine=FakeEngine(do_yield),
                           now=NOW + 30, mail_reader=lambda *a: [], starter=[].append)
    assert result.outcome == "completed"
    assert armed == ["genome"]


def test_wake_exit_arms_followup_for_a_signal_edge_during_the_wake(home, monkeypatch):
    store.register(home, "budget", max_age=10**9, subscribers=[])
    store.observe(home, "budget", "GREEN", now=NOW, source="test")
    store.observe(home, "ci", "RED", now=NOW, source="test")
    armed = []
    monkeypatch.setattr(wake, "_arm_followup",
                        lambda home, role: armed.append(role) or f"followup-{role}")

    def yield_after_broken_probe(prompt, env):
        store.observe_unknown(home, "ci", now=NOW, reason="probe failed", source="test")
        do_yield(prompt, env)
        return 0

    result = go(home, "genome", FakeEngine(yield_after_broken_probe))
    assert result.outcome == "completed"
    assert armed == ["genome"]


def test_wake_exit_does_not_arm_followup_when_the_wake_has_no_settled_dispatch(home, monkeypatch):
    owed.touch_inbox(home, "genome")
    armed = []
    monkeypatch.setattr(wake, "_arm_followup",
                        lambda home, role: armed.append(role) or "followup")

    def leave_without_yield(prompt, env):
        owed.touch_inbox(home, "genome")
        return 0

    result = go(home, "genome", FakeEngine(leave_without_yield))
    assert result.outcome == "unknown"
    assert armed == []


def test_arm_followup_uses_a_calendar_timer_running_the_debounce_path(tmp_path):
    (tmp_path / "runtime" / "current" / "src").mkdir(parents=True)
    calls = []

    class Done:
        returncode = 0
        stderr = ""

    def runner(argv, **kw):
        calls.append((argv, kw))
        return Done()

    unit = wake._arm_followup(tmp_path, "speaker", clock=lambda: 1700000000.0, runner=runner)
    argv, kw = calls[0]
    assert argv[:3] == ["systemd-run", "--user", "--collect"]
    assert "--unit=" + unit in argv
    assert "--on-calendar=2023-11-14 22:13:22 UTC" in argv
    assert "--service-type=oneshot" in argv and "--collect" in argv
    assert f"--setenv=PYTHONPATH={tmp_path / 'runtime' / 'current' / 'src'}" in argv
    assert f"--setenv=MISHE_SEED_HOME={tmp_path}" in argv
    assert "wake-debounce" in argv and "speaker" in argv
    assert argv[argv.index("--window") + 1] == "0"
    assert kw["timeout"] == 15 and kw["capture_output"] is True and kw["text"] is True


def test_arm_followup_reports_a_refused_transient_timer(tmp_path):
    class Refused:
        returncode = 1
        stderr = "Failed to connect to bus\nmore"

    with pytest.raises(RuntimeError, match="systemd-run rc=1") as exc:
        wake._arm_followup(tmp_path, "speaker", clock=lambda: 1700000000.0,
                           runner=lambda *a, **k: Refused())
    assert "unit=" in str(exc.value) and "Failed to connect to bus" in str(exc.value)


def test_model_waiting_start_does_not_renew_a_pending_replay(home, monkeypatch):
    # 2026-12-20 18:28-19:10Z: a hold release resumed owed roles, no routed model was
    # admitted, and every arm renewed the same replay's engine-wait. The replay stayed
    # pending and re-entered the start path with no model to run it.
    from types import SimpleNamespace
    wake.record_wake_unserved(home, "genome", now=NOW - 1200)
    monkeypatch.setattr(owed, "check", lambda home, role, now: SimpleNamespace(
        reasons=["inbox"], spontaneous_only=False))
    monkeypatch.setattr(wake, "_defer_unavailable_engine",
                        lambda *a, **k: wake.WakeResult("waiting", wake.MODEL_WAIT_DETAIL))
    monkeypatch.setattr(wake, "_settle_start", lambda *a, **k: pytest.fail(
        "a model-waiting role must not request a start"))
    wake.resume_owed(home, ["genome"], now=NOW, clock=lambda: NOW)
    assert wake.pending_replays(home) == set()

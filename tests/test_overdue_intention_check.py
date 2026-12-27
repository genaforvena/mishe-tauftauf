"""Controlled-failure tests for checks/overdue-intention.py (stdlib only, run from the committed check file)."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "overdue-intention.py"
spec = importlib.util.spec_from_file_location("overdue_intention", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = 100_000.0


def _write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _site(tmp_path, *, due=NOW - 3600, spontaneous=True, starts=None, budget=None, engine=True):
    home = tmp_path
    _write(home / "intentions" / "docs" / "idle-initiative.json",
           {"id": "idle-initiative", "due": due, "spontaneous": spontaneous, "note": "x"})
    if engine:
        _write(home / "engines" / "docs.json", {"budget_signal": "budget-claude"})
    if budget is not None:
        _write(home / "signals" / "budget-claude.json", budget)
        # the freshness stamp signal_store touches on every observation (mtime = last seen)
        seen = budget.get("seen_at", budget["observed_at"])
        seen_path = home / "signals" / "budget-claude.seen"
        seen_path.touch()
        os.utime(seen_path, (seen, seen))
    _write(home / "wake-start-ledger.json", starts if starts is not None else {})
    (home / "wakes").mkdir(exist_ok=True)
    return home


def _worked(home: Path, role: str, start: float, *, suffix=".prompt.md"):
    """A wake that began work: the prompt (or other work evidence) file named by its start time."""
    key = f"wake-{role}-{int(start * 1e9)}"
    path = home / "wakes" / f"{key}{suffix}"
    path.write_text("dossier\n", encoding="utf-8")
    return path


def _budget(state, value, observed=NOW - 10, seen_at=None):
    data = {"state": state, "value": value, "observed_at": observed, "reason": ""}
    if seen_at is not None:
        data["seen_at"] = seen_at
    return data


def test_no_overdue_intention_is_clean(tmp_path):
    home = _site(tmp_path, due=NOW + 60, budget=_budget("OK", "GREEN"))
    assert check.evaluate(home, NOW)[0] == 0


def test_overdue_with_green_budget_and_no_wake_is_red(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    code, lines = check.evaluate(home, NOW)
    assert code == 2 and any("not woken" in line for line in lines)


def test_wake_after_due_serves_the_intention(tmp_path):
    start = NOW - 60
    home = _site(tmp_path, starts={"docs": start}, budget=_budget("UNKNOWN", None))
    _worked(home, "docs", start)
    assert check.evaluate(home, NOW)[0] == 0


def test_unrouted_wake_with_armed_engine_wait_does_not_count_as_service(tmp_path):
    # run_wake stamps wake-start-ledger before route admission. A no-model result arms
    # engine-wait but leaves the original intention open; that start must not claim service.
    home = _site(tmp_path, spontaneous=False, starts={"docs": NOW - 60}, engine=False)
    _write(home / "intentions" / "docs" / "engine-wait.json",
           {"id": "engine-wait", "due": NOW - 10,
            "note": "waiting for any routed model; owed work stays open", "spontaneous": False})
    code, lines = check.evaluate(home, NOW)
    assert code == 0
    assert any(line.startswith("HELD:") and "waiting for any routed model" in line for line in lines)
    assert not any(line.startswith("served:") for line in lines)


def test_stale_model_wait_is_red_not_false_service(tmp_path):
    home = _site(tmp_path, spontaneous=False, starts={"docs": NOW - 60}, engine=False)
    _write(home / "intentions" / "docs" / "engine-wait.json",
           {"id": "engine-wait", "due": NOW - 3600,
            "note": "waiting for any routed model; owed work stays open", "spontaneous": False})
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any("no routed model" in line and "model-wait retry is 60 min overdue" in line for line in lines)
    assert not any(line.startswith("served:") for line in lines)


def test_real_quota_hold_is_reported_as_held_not_red(tmp_path):
    home = _site(tmp_path, budget=_budget("RED", "RED"))
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("HELD:") for line in lines)


def test_steady_red_reobserved_recently_is_held_even_if_value_edge_is_old(tmp_path):
    # 2026-11-13: budget-claude RED since 14:55 (observed_at = last edge), re-observed every tick (.seen fresh).
    home = _site(tmp_path, budget=_budget("OK", "RED", observed=NOW - 5000, seen_at=NOW - 10))
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("HELD:") for line in lines)


def test_budget_without_freshness_stamp_is_unknown(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    (home / "signals" / "budget-claude.seen").unlink()
    code, lines = check.evaluate(home, NOW)
    assert code == 3 and any("stale or has no observation time" in line for line in lines)


@pytest.mark.parametrize("budget", [_budget("UNKNOWN", None), _budget("OK", "GREEN", observed=NOW - 5000), None])
def test_missing_or_stale_budget_evidence_is_unknown_not_held(tmp_path, budget):
    home = _site(tmp_path, budget=budget)
    code, lines = check.evaluate(home, NOW)
    assert code == 3 and any(line.startswith("UNKNOWN:") for line in lines)


def test_unreadable_intention_is_unknown(tmp_path):
    home = _site(tmp_path, due=NOW + 60, budget=_budget("OK", "GREEN"))
    (home / "intentions" / "docs" / "broken.json").write_text("{not json", encoding="utf-8")
    code, lines = check.evaluate(home, NOW)
    assert code == 3 and any("unreadable" in line for line in lines)


def test_unreadable_ledger_with_overdue_intention_is_unknown(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    (home / "wake-start-ledger.json").write_text("[", encoding="utf-8")
    assert check.evaluate(home, NOW)[0] == 3


def test_non_spontaneous_overdue_without_wake_is_red(tmp_path):
    home = _site(tmp_path, spontaneous=False, engine=False)
    assert check.evaluate(home, NOW)[0] == 2


def test_missing_intentions_root_is_unknown_not_empty_schedule(tmp_path):
    home = tmp_path  # no intentions/ directory at all
    _write(home / "wake-start-ledger.json", {})
    code, lines = check.evaluate(home, NOW)
    assert code == 3 and any("intentions root missing" in line for line in lines)


def test_non_numeric_due_is_unknown_not_skipped(tmp_path):
    home = _site(tmp_path, due=NOW + 60, budget=_budget("OK", "GREEN"))  # base intention not overdue
    _write(home / "intentions" / "docs" / "bad-due.json", {"id": "bad-due", "due": "tomorrow"})
    code, lines = check.evaluate(home, NOW)
    assert code == 3 and any("non-numeric due" in line for line in lines)


def test_delivery_hold_explains_overdue_wake_as_held_not_red(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    (home / "hold").write_text("moving-pin delivery abc: short activation hold\n")
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("HELD:") and "delivery abc" in line for line in lines)


def test_just_released_promotion_hold_explains_overdue_wake_as_held_not_red(tmp_path):
    # 2026-12-27 00:17:24Z: the promotion hold was removed 2 s earlier and the resumed wakes
    # wrote their prompts 3 s later; the detector ticked in the gap and named the wrong cause.
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    _write(home / "work" / "releases" / "abc-1.json",
           {"phase": "delivered", "delivered_at": NOW - 2.0})
    code, lines = check.evaluate(home, NOW)
    assert code == 0
    assert any(line.startswith("HELD:") and "wakes resuming" in line for line in lines)
    assert not any(line.startswith("RED:") for line in lines)


def test_old_promotion_release_does_not_hide_an_unwoken_intention(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    _write(home / "work" / "releases" / "abc-1.json",
           {"phase": "delivered", "delivered_at": NOW - 3600.0})
    assert check.evaluate(home, NOW)[0] == 2


def _promotion_hold(pid: int) -> str:
    return ("promotion: short activation hold; wakes resume automatically\n"
            f"pid={pid} started=1797550536\n")


def test_live_promotion_hold_is_held_not_red(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    (home / "hold").write_text(_promotion_hold(os.getpid()))
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("HELD:") and "promotion" in line for line in lines)


def test_dead_writer_promotion_hold_is_red_not_held(tmp_path):
    # 2026-12-14: an orphan promotion hold (writer pid gone) fenced wakes until cleared.
    # No live owner will release it; the overdue detector must not keep reporting HELD/GREEN.
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    dead_pid = 999_999_999
    (home / "hold").write_text(_promotion_hold(dead_pid))
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any(line.startswith("RED:") and "stale promotion hold" in line
               and f"writer pid {dead_pid} is gone" in line for line in lines)
    assert not any(line.startswith("HELD:") for line in lines)


def test_pidless_legacy_promotion_hold_stays_held(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    (home / "hold").write_text("promotion: short activation hold; wakes resume automatically\n")
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("HELD:") for line in lines)


def test_delivery_admission_explains_overdue_wake_as_held_not_red(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    _write(home / "work" / "delivery-admission.json", {"pid": 1})
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("HELD:") and "admission" in line for line in lines)


def test_hold_does_not_override_a_served_intention(tmp_path):
    start = NOW - 60
    home = _site(tmp_path, starts={"docs": start}, budget=_budget("OK", "GREEN"))
    _worked(home, "docs", start)
    (home / "hold").write_text("hold\n")
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("served:") for line in lines)


def test_no_hold_still_red_when_green_budget_and_no_wake(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    assert check.evaluate(home, NOW)[0] == 2


def test_started_then_skipped_wake_does_not_serve_an_intention(tmp_path):
    # run_wake stamps the start ledger, then the worker skips when a delivery admission arrives
    # while waiting. That start did no work: the intention stays owed and must not read served.
    home = _site(tmp_path, spontaneous=False, starts={"docs": NOW - 60}, engine=False)
    _write(home / "wake-skip-ledger.json", {"docs": NOW - 60})
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any("skipped without work" in line for line in lines)
    assert not any(line.startswith("served:") for line in lines)


def test_skipped_start_with_pending_replay_is_held_not_red(tmp_path):
    # 2026-12-18 01:18Z: units queued behind a running pub wake skipped when delivery admission
    # arrived; wake-replay-ledger kept the trigger for resume_owed. The detector called that a
    # routing fault ("skipped without work") until the pending replay started.
    start = NOW - 60
    home = _site(tmp_path, spontaneous=False, starts={"docs": start}, engine=False)
    _write(home / "wake-skip-ledger.json", {"docs": start})
    _write(home / "wake-replay-ledger.json", {"docs": start})
    code, lines = check.evaluate(home, NOW)
    assert code == 0
    assert any(line.startswith("HELD:") and "skipped without work" in line
               and "replay pending" in line for line in lines)
    assert not any(line.startswith("RED:") for line in lines)
    assert not any(line.startswith("served:") for line in lines)


def test_skipped_start_with_stale_replay_is_still_red(tmp_path):
    # A replay entry older than the current skipped start is not a pending owner for that start.
    start = NOW - 60
    home = _site(tmp_path, spontaneous=False, starts={"docs": start}, engine=False)
    _write(home / "wake-skip-ledger.json", {"docs": start})
    _write(home / "wake-replay-ledger.json", {"docs": start - 10})
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any("skipped without work" in line for line in lines)
    assert not any(line.startswith("HELD:") for line in lines)


def test_pending_replay_names_pressure_recovery_wait(tmp_path):
    start = NOW - 60
    home = _site(tmp_path, spontaneous=False,
                 starts={"docs": start, "_pressure_last": NOW - 30, "_pressure_gate": NOW + 20},
                 engine=False)
    _write(home / "wake-skip-ledger.json", {"docs": start})
    _write(home / "wake-replay-ledger.json", {"docs": start})
    code, lines = check.evaluate(home, NOW)
    assert code == 0
    assert any(line.startswith("HELD:") and "pressure recovery" in line for line in lines)


def test_unreadable_replay_ledger_keeps_skipped_start_red(tmp_path):
    start = NOW - 60
    home = _site(tmp_path, spontaneous=False, starts={"docs": start}, engine=False)
    _write(home / "wake-skip-ledger.json", {"docs": start})
    (home / "wake-replay-ledger.json").write_text("[", encoding="utf-8")
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any("wake-replay-ledger.json unreadable" in line for line in lines)
    assert any(line.startswith("RED:") and "skipped without work" in line for line in lines)


def test_a_later_start_after_a_skipped_one_serves_the_intention(tmp_path):
    start = NOW - 60
    home = _site(tmp_path, spontaneous=False, starts={"docs": start}, engine=False)
    _write(home / "wake-skip-ledger.json", {"docs": NOW - 120})
    _worked(home, "docs", start)
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("served:") for line in lines)


def test_queued_start_without_work_begun_does_not_serve(tmp_path):
    # The start ledger is stamped before the dispatch slot and admission checks. A unit still
    # queued behind the lock (no prompt written) has not served the intention.
    home = _site(tmp_path, spontaneous=False, starts={"docs": NOW - 60}, engine=False)
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any("has not begun work" in line for line in lines)
    assert not any(line.startswith("served:") for line in lines)


def _hold_lock(path: Path):
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def test_started_unit_queued_behind_live_wake_is_held_not_routing_fault(tmp_path):
    # 2026-12-18 00:04:23Z: discover/idle-initiative was due, its wake unit had started at
    # 00:04:13Z and was waiting on the dispatch slot held by a running docs wake. The check
    # published RED "not woken although budget GREEN", a false routing fault.
    home = _site(tmp_path, budget=_budget("OK", "GREEN"), starts={"docs": NOW - 10})
    holder = _hold_lock(home / "dispatch" / ".dispatch.run-docs")
    try:
        code, lines = check.evaluate(home, NOW)
    finally:
        holder.close()
    assert code == 0
    assert any(line.startswith("HELD:") and "queued" in line and "behind running wake docs" in line
               for line in lines)
    assert not any("not woken although" in line for line in lines)


def test_started_unit_with_no_dispatch_holder_does_not_claim_routing_fault(tmp_path):
    # A started unit is not a "budget GREEN routing fault" claim ("not woken"): with no live
    # dispatch holder it is a stale start that did not begin work, still RED and unserved.
    home = _site(tmp_path, budget=_budget("OK", "GREEN"), starts={"docs": NOW - 60})
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any("started after due but has not begun work" in line and "no live dispatch holder" in line
               for line in lines)
    assert not any("not woken although" in line for line in lines)


def test_started_then_skipped_spontaneous_unit_does_not_claim_routing_fault(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"), starts={"docs": NOW - 60})
    _write(home / "wake-skip-ledger.json", {"docs": NOW - 50})
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any("skipped without work" in line for line in lines)
    assert not any("not woken although" in line for line in lines)


def test_no_started_unit_with_green_budget_remains_routing_fault_red(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    code, lines = check.evaluate(home, NOW)
    assert code == 2
    assert any("not woken although budget signal budget-claude GREEN" in line for line in lines)


def test_later_skipped_unit_does_not_unserve_an_earlier_worked_wake(tmp_path):
    # A real wake began work after due; a later queued unit skipped on admission. The earlier
    # service stands and the skip ledger must not erase it.
    start = NOW - 120
    home = _site(tmp_path, spontaneous=False, starts={"docs": NOW - 60}, engine=False)
    _worked(home, "docs", start)
    _write(home / "wake-skip-ledger.json", {"docs": NOW - 60})
    code, lines = check.evaluate(home, NOW)
    assert code == 0 and any(line.startswith("served:") for line in lines)


def test_worked_wake_before_due_does_not_serve(tmp_path):
    home = _site(tmp_path, spontaneous=False, starts={"docs": NOW - 60}, engine=False)
    _worked(home, "docs", NOW - 7200)
    code, lines = check.evaluate(home, NOW)
    assert code == 2 and any("started after due but has not begun work" in line for line in lines)
    assert not any(line.startswith("served:") for line in lines)


def test_missing_wakes_directory_is_unknown_not_served(tmp_path):
    home = _site(tmp_path, spontaneous=False, starts={"docs": NOW - 60}, engine=False)
    for path in (home / "wakes").iterdir():
        path.unlink()
    (home / "wakes").rmdir()
    code, lines = check.evaluate(home, NOW)
    assert code == 3 and any("wakes directory missing" in line for line in lines)
    assert not any(line.startswith("served:") for line in lines)


def test_unreadable_skip_ledger_is_unknown_not_served(tmp_path):
    home = _site(tmp_path, spontaneous=False, starts={"docs": NOW - 60}, engine=False)
    (home / "wake-skip-ledger.json").write_text("[", encoding="utf-8")
    code, lines = check.evaluate(home, NOW)
    assert code == 2 and any("wake-skip-ledger.json unreadable" in line for line in lines)
    assert any(line.startswith("RED:") for line in lines)


def test_red_is_not_masked_by_an_unrelated_unknown(tmp_path):
    # An overdue RED must keep exit 2 even when another check reports UNKNOWN; a consumer keyed
    # on exit 2 would miss the overdue wake if UNKNOWN took precedence.
    home = _site(tmp_path, spontaneous=False, engine=False)
    (home / "wake-skip-ledger.json").write_text("[", encoding="utf-8")
    code, lines = check.evaluate(home, NOW)
    assert code == 2 and any(line.startswith("RED:") for line in lines)
    assert any("wake-skip-ledger.json unreadable" in line for line in lines)


def test_role_without_engine_file_is_gated_by_default_budget_signal(tmp_path):
    # system1 has no engines/system1.json: it runs on the default engine, gated by the default "budget" signal.
    home = _site(tmp_path, engine=False)
    _write(home / "signals" / "budget.json", _budget("OK", "RED"))
    seen_path = home / "signals" / "budget.seen"
    seen_path.touch()
    os.utime(seen_path, (NOW - 10, NOW - 10))
    code, lines = check.evaluate(home, NOW)
    assert not any("unreadable" in line for line in lines)
    assert any("budget signal budget RED" in line for line in lines)
    assert code == 0


@pytest.mark.parametrize("payload", [["not", "an", "object"], "text", None])
def test_non_object_budget_signal_is_unknown_not_a_crash(tmp_path, payload):
    home = _site(tmp_path)
    _write(home / "signals" / "budget-claude.json", payload)
    seen_path = home / "signals" / "budget-claude.seen"
    seen_path.touch()
    os.utime(seen_path, (NOW - 10, NOW - 10))
    code, lines = check.evaluate(home, NOW)
    assert code == 3 and any("not a JSON object" in line for line in lines)


def test_red_names_a_role_with_no_charter(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    code, lines = check.evaluate(home, NOW)
    assert code == 2 and any("role has no charter (charters/docs.md missing)" in line for line in lines)


def test_red_does_not_blame_a_charter_when_one_exists(tmp_path):
    home = _site(tmp_path, budget=_budget("OK", "GREEN"))
    _write(home / "charters" / "docs.md", "# docs\n")
    code, lines = check.evaluate(home, NOW)
    assert code == 2 and any("not woken" in line for line in lines)
    assert not any("no charter" in line for line in lines)


def test_non_spontaneous_red_names_a_missing_charter(tmp_path):
    home = _site(tmp_path, spontaneous=False, budget=_budget("OK", "GREEN"))
    code, lines = check.evaluate(home, NOW)
    assert code == 2 and any("with no wake and no hold; role has no charter" in line for line in lines)

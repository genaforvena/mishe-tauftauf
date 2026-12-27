from pathlib import Path
import fcntl
import json
import sys

import pytest

from mishe_tauftauf import host_capacity as host
from mishe_tauftauf import recovery_io as recovery


def sample(current=1, oom=0, memory=0.):
    return {"memory_full": memory, "io_full": 0., "available_ratio": .5,
            "current": current, "high": 1000, "max": 1200,
            "events": {"oom_kill": oom, "high": 0}}


def test_pressure_closes_admission_and_requires_continuous_recovery():
    row = host.decide(None, sample(current=1180, memory=6.), now=100, stable_seconds=20)
    assert row["state"] == "CRITICAL" and row["slots"] == 0
    row = host.decide(row, sample(), now=105, stable_seconds=20)
    assert row["limited"]
    row = host.decide(row, sample(), now=200, stable_seconds=20)
    assert row["limited"], "missing intervals break stability"
    for now in (205, 210, 215, 220):
        row = host.decide(row, sample(), now=now, stable_seconds=20)
    assert row["state"] == "NORMAL"


def test_clear_hold_completes_at_production_timer_cadence():
    # The producer timer fires every 120 s. The hold must survive that cadence and clear after
    # stable_seconds of clear samples; with the 20 s default gap it never could.
    row = host.decide(None, sample(current=1180, memory=6.), now=0, stable_seconds=120, max_gap=host.GUARD_MAX_AGE)
    now = 0
    for _ in range(3):
        now += 120
        row = host.decide(row, sample(), now=now, stable_seconds=120, max_gap=host.GUARD_MAX_AGE)
    assert row["state"] == "NORMAL", row
    assert row["clear_since"] == 120, "hold started at the first clear sample and carried"


def test_default_gap_still_breaks_clear_hold_at_long_intervals():
    row = host.decide(None, sample(current=1180, memory=6.), now=0, stable_seconds=120)
    row = host.decide(row, sample(), now=5, stable_seconds=120)
    row = host.decide(row, sample(), now=125, stable_seconds=120)
    assert row["limited"], "a 120 s gap is not contiguous under the default 20 s bound"


def test_host_sample_row_labels_pressure_window():
    row = host.decide(None, sample(), now=100, stable_seconds=20)
    assert row["pressure_window"] == {"memory_full": "avg60 full", "memory_some": "avg60 some",
                                     "io_full": "avg60 full"}


def test_old_oom_counter_is_retained_without_permanent_overload():
    row = host.decide(None, sample(oom=9), now=100, stable_seconds=20)
    row = host.decide(row, sample(oom=10), now=105, stable_seconds=20)
    assert row["state"] == "CRITICAL" and row["oom_delta"] == 1
    for now in (110, 115, 120, 125, 130):
        row = host.decide(row, sample(oom=10), now=now, stable_seconds=20)
    assert row["state"] == "NORMAL" and row["observation"]["events"]["oom_kill"] == 10


def test_missing_and_stale_host_observation_is_conservative(tmp_path):
    assert host.status(tmp_path, now=100)["state"] == "UNKNOWN"
    row = host.decide(None, None, now=100)
    assert row["state"] == "UNKNOWN" and row["slots"] <= 1
    recovery.save(tmp_path / "host-capacity.json", host.decide(None, sample(), now=100))
    assert host.status(tmp_path, now=200)["state"] == "UNKNOWN"


def test_shared_admission_cannot_use_local_normal_when_host_is_critical(tmp_path):
    from mishe_tauftauf import render_admission
    shared = tmp_path / "shared"
    shared.mkdir()
    recovery.save(shared / "host-capacity.json", host.decide(None, sample(current=1180, memory=6.), now=100))
    for role in ("health", "genome"):
        site = tmp_path / role
        (site / "recovery").mkdir(parents=True)
        recovery.save(site / "recovery/config.json", {"host_root": str(shared)})
        row = render_admission.render(site, role, [sys.executable, "-c", "print('must not run')"], now=100)
        assert row["code"] != 0 and "must not run" not in row["stdout"]


def test_host_reader_rejects_bad_slots_in_otherwise_fresh_state(tmp_path):
    row = host.decide(None, sample(), now=100)
    row["slots"] = 800
    recovery.save(tmp_path / "host-capacity.json", row)
    assert host.status(tmp_path, now=100)["state"] == "UNKNOWN"


def test_reduction_restores_only_units_it_actually_stopped(tmp_path, monkeypatch):
    active = {"owned-optional.service"}
    actions = []
    monkeypatch.setattr(host, "unit_states", lambda names: {n: "active" if n in active else "inactive" for n in names})
    def act(verb, units):
        actions.append((verb, list(units)))
        for unit in units:
            if verb == "stop": active.discard(unit)
            else: active.add(unit)
        return {"ok": True, "stdout": "", "stderr": ""}
    monkeypatch.setattr(host, "unit_action", act)
    cfg = {"optional_units": ["owned-optional.service", "already-down.service"]}
    row = host.decide(None, sample(current=1180, memory=6.), now=100)
    reduced = host.reconcile(tmp_path, row, cfg)
    assert reduced["managed_units"] == ["owned-optional.service"]
    normal = host.decide(reduced, sample(), now=105, stable_seconds=0)
    restored = host.reconcile(tmp_path, normal, cfg)
    assert not restored["managed_units"]
    assert actions == [("stop", ["owned-optional.service"]), ("start", ["owned-optional.service"])]


def test_failed_stop_does_not_claim_restore_ownership(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "unit_states", lambda names: {n: "active" for n in names})
    monkeypatch.setattr(host, "unit_action", lambda *a: {"ok": False, "stderr": "rejected"})
    row = host.reconcile(tmp_path, host.decide(None, sample(current=1180, memory=6.), now=100),
                         {"optional_units": ["optional.service"]})
    assert not row["managed_units"]
    assert row.get("action_error")


def test_async_start_keeps_ownership_until_observed_active(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "unit_states", lambda names: {n: "inactive" for n in names})
    monkeypatch.setattr(host, "unit_action", lambda *a: {"ok": True, "stderr": ""})
    row = host.decide(None, sample(), now=100)
    row["managed_units"] = ["optional.service"]
    result = host.reconcile(tmp_path, row, {"optional_units": ["optional.service"]})
    assert result["managed_units"] == ["optional.service"]


def test_interrupted_stop_does_not_authorize_blind_restore(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "unit_states", lambda names: {n: "inactive" for n in names})
    monkeypatch.setattr(host, "unit_action", lambda *a: pytest.fail("unknown stop must not authorize start"))
    row = host.decide(None, sample(), now=100)
    row["pending_stops"] = {"optional.service": {"phase": "intent", "at": 90}}
    row = host.reconcile(tmp_path, row, {"optional_units": ["optional.service"]})
    assert row.get("action_error")
    assert not row["managed_units"]


def test_critical_admission_stays_closed_when_action_or_guard_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "observe", lambda _: sample(current=1180, memory=6.))
    monkeypatch.setattr(host, "reconcile", lambda *a: (_ for _ in ()).throw(ValueError("controlled failure")))
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert row["state"] == "UNKNOWN" and row["slots"] == 0


def test_accepted_but_failed_restoration_has_bounded_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "unit_states", lambda names: {n: "inactive" for n in names})
    monkeypatch.setattr(host, "unit_action", lambda *a: {"ok": True, "stderr": ""})
    row = host.decide(None, sample(), now=100)
    row["managed_units"] = ["optional.service"]
    row = host.reconcile(tmp_path, row, {"optional_units": ["optional.service"]})
    row = host.decide(row, sample(), now=135)
    row = host.reconcile(tmp_path, row, {"optional_units": ["optional.service"]})
    assert row.get("action_error") and "30s" in row["action_error"]
    assert row["managed_units"] == ["optional.service"]


@pytest.mark.parametrize("state", ["", "invented"])
def test_invalid_unit_state_cannot_disappear_from_reconciliation(monkeypatch, state):
    monkeypatch.setattr(recovery, "run_probe", lambda *a, **k: {"ok": True, "stdout": "Id=optional.service\nActiveState=" + state, "stderr": ""})
    with pytest.raises(ValueError, match="state"):
        host.unit_states(["optional.service"])


def test_incomplete_guard_is_not_coverage(tmp_path, monkeypatch):
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 100})
    monkeypatch.setattr(host, "observe", lambda _: sample())
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert row["state"] == "UNKNOWN" and not row["guard_fresh"]


def test_guard_update_during_resource_sample_is_not_future(tmp_path, monkeypatch):
    stamps = iter([100., 101.])
    monkeypatch.setattr(host.time, "time", lambda: next(stamps))
    monkeypatch.setattr(host, "observe", lambda _: sample())
    def reconcile(root, row, config):
        recovery.save(root / "host-capacity-guard.json", {"checked_at": 100.5, "state": "FRESH", "capacity": "NORMAL", "scope": "capacity producer freshness; not restoration"})
        return row
    monkeypatch.setattr(host, "reconcile", reconcile)
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []})
    assert row["state"] == "NORMAL" and row["guard_fresh"]


def test_guard_from_previous_sixty_second_tick_is_fresh(tmp_path, monkeypatch):
    # The producer ticks every 60s; the guard it wrote last tick must count as fresh.
    monkeypatch.setattr(host, "observe", lambda _: sample())
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 40, "state": "FRESH", "capacity": "NORMAL", "scope": "capacity producer freshness; not restoration"})
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert row["guard_fresh"] and row["state"] == "NORMAL"


def test_guard_older_than_window_is_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "observe", lambda _: sample())
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 100 - host.GUARD_MAX_AGE - 1, "state": "FRESH", "capacity": "NORMAL", "scope": "capacity producer freshness; not restoration"})
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert not row["guard_fresh"] and row["state"] == "UNKNOWN"


def test_guard_survives_one_skipped_tick(tmp_path, monkeypatch):
    # 2026-12-14: a silent crash skipped one 120s tick; the next healthy tick refused
    # the guard 240s old under the old 180s window and read UNKNOWN. One missed tick
    # plus the next tick's latency must still be fresh; two missed ticks must not be
    # silently accepted (the bound is 300, not unbounded).
    monkeypatch.setattr(host, "observe", lambda _: sample())
    guard = {"state": "FRESH", "capacity": "NORMAL", "scope": "capacity producer freshness; not restoration"}
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 100 - 260, **guard})
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert row["guard_fresh"] and row["state"] == "NORMAL"
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 100 - 310, **guard})
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert not row["guard_fresh"] and row["state"] == "UNKNOWN"


def test_capacity_cause_names_the_deciding_pressure_reading():
    row = host.decide(None, sample(memory=48.7), now=100)
    assert row["state"] == "CRITICAL"
    assert "memory_full=48.7>=25" in host.capacity_cause(row)


def test_capacity_cause_prefers_oom_over_pressure():
    prev = host.decide(None, sample(oom=0), now=100)
    row = host.decide(prev, sample(oom=1, memory=48.7), now=110)
    assert row["oom_delta"] == 1
    assert host.capacity_cause(row) == "oom_delta=+1"


def test_capacity_cause_absent_on_normal_and_unknown():
    assert host.capacity_cause(host.decide(None, sample(), now=100)) is None
    assert host.capacity_cause({"state": "UNKNOWN"}) is None


def test_capacity_cause_names_hysteresis_hold_below_current_overload_cuts():
    row = host.decide(None, sample(memory=30), now=100)
    recovered = sample(memory=3)
    recovered["io_full"] = 23
    row = host.decide(row, recovered, now=110)
    assert row["state"] == "LIMITED"
    assert host.capacity_cause(row) == "recovery hold: awaiting stable clear"


def test_guard_output_carries_the_capacity_cause(tmp_path):
    row = host.decide(None, sample(memory=48.7), now=100)
    recovery.save(tmp_path / "host-capacity.json", row)
    out = host.guard(tmp_path, now=100)
    assert out["capacity"] == "CRITICAL"
    assert "memory_full=48.7>=25" in out["cause"]


def test_reconciliation_drops_managed_units_without_mutating_the_set_it_walks(tmp_path, monkeypatch):
    """The controller must survive a tick where the units it manages came back.

    ``managed.difference_update(n for n in managed if ...)`` removes from the
    set while the generator walks it.  When the first element the generator
    visits is one it removes, the set shrinks before the generator advances
    and Python raises "Set changed size during iteration", which took the
    capacity controller down and left the plant's load-shed state stale.
    """
    names = ["optional.service", "second.service", "third.service", "fourth.service"]
    # The plant's restore brought the units back while the controller still
    # listed them as ones it had stopped.
    live = {n: "active" for n in names}
    monkeypatch.setattr(host, "unit_states", lambda ns: dict(live))
    monkeypatch.setattr(host, "unit_action",
                        lambda *a: pytest.fail("nothing to start: every unit is already active"))
    row = host.decide(None, sample(), now=100, stable_seconds=0)
    row["managed_units"] = sorted(names)
    row["limited"] = False
    result = host.reconcile(tmp_path, row, {"optional_units": names})
    assert result["managed_units"] == []


def test_steady_plateau_below_clear_band_clears_after_stable_window():
    # 2026-11-01 flap: the working set oscillated 0.79-0.82*high; the old 0.8 cut reset the timer every sample.
    row = host.decide(None, sample(current=1180, memory=6.), now=100, stable_seconds=120)
    assert row["state"] == "CRITICAL"
    row = host.decide(row, sample(current=1000 * .82 - 1), now=110, stable_seconds=120)
    assert row["limited"]
    for now in range(120, 240, 10):
        current = 1000 * (.82 if now % 20 else .79)
        row = host.decide(row, sample(current=current), now=now, stable_seconds=120)
    assert row["state"] == "NORMAL"


def test_clear_band_still_reholds_at_overload_threshold():
    row = host.decide(None, sample(current=1180, memory=6.), now=100, stable_seconds=20)
    for now in (105, 110):
        row = host.decide(row, sample(current=860), now=now, stable_seconds=20)
    assert row["limited"] and row["state"] == "LIMITED"
    row = host.decide(row, sample(current=900), now=115, stable_seconds=20)
    assert row["state"] == "LIMITED" and row["clear_since"] is None


def test_in_band_plateau_below_overload_keeps_clear_timer_running():
    # 2026-11-01 measured plateau (six 5 s samples, fraction of high): 0.858 0.863 0.842 0.841 0.857 0.862.
    # Samples above the 0.85 clear cut but below the 0.9 overload line must not reset a running clear
    # timer, otherwise the plateau latches LIMITED forever.
    row = host.decide(None, sample(current=1180, memory=6.), now=100, stable_seconds=120)
    row = host.decide(row, sample(current=860), now=105, stable_seconds=120)
    plateau = [.858, .863, .842, .841, .857, .862]
    now = 110
    for i in range(60):
        now += 5
        row = host.decide(row, sample(current=1000 * plateau[i % len(plateau)]), now=now, stable_seconds=120)
    assert row["state"] == "NORMAL", row


def test_in_band_sample_does_not_start_a_clear_timer():
    row = host.decide(None, sample(current=1180, memory=6.), now=100, stable_seconds=120)
    row = host.decide(row, sample(current=860), now=105, stable_seconds=120)
    assert row["clear_since"] is None


def test_rejected_guard_records_the_checks_that_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "observe", lambda _: sample())
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 100 - host.GUARD_MAX_AGE - 1, "state": "FRESH", "capacity": "NORMAL", "scope": host.GUARD_SCOPE})
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert row["guard_diagnostic"]["failed"] == ["age"]
    assert row["guard_diagnostic"]["checked_at"] == 100 - host.GUARD_MAX_AGE - 1
    assert row["guard_diagnostic"]["age"] == host.GUARD_MAX_AGE + 1


def test_missing_guard_is_named_as_absent_not_as_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "observe", lambda _: sample())
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert not row["guard_fresh"] and row["guard_diagnostic"]["failed"] == ["read"]
    assert "missing" in row["guard_diagnostic"]["read_error"]


def test_fresh_guard_writes_no_diagnostic(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "observe", lambda _: sample())
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 95, "state": "FRESH", "capacity": "NORMAL", "scope": host.GUARD_SCOPE})
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert row["guard_fresh"] and "guard_diagnostic" not in row


def test_wrong_field_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "observe", lambda _: sample())
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 95, "state": "FRESH", "capacity": "BOGUS", "scope": host.GUARD_SCOPE})
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert row["guard_diagnostic"]["failed"] == ["capacity"]


def test_nan_checked_at_is_rejected_without_breaking_the_sample(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "observe", lambda _: sample())
    (tmp_path / "host-capacity-guard.json").write_text('{"checked_at": NaN, "state": "FRESH", "capacity": "NORMAL", "scope": "capacity producer freshness; not restoration"}')
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100)
    assert not row["guard_fresh"] and row["guard_diagnostic"]["failed"] == ["read"]
    json.loads((tmp_path / "host-samples.jsonl").read_text(), parse_constant=lambda x: pytest.fail("non-finite constant in sample: " + x))


def test_non_finite_checked_at_fails_the_checked_at_check_only():
    verdict = host.guard_diagnostic({"checked_at": float("nan"), "state": "FRESH", "capacity": "NORMAL", "scope": host.GUARD_SCOPE}, 100)
    assert verdict["failed"] == ["checked_at", "age"] and verdict["age"] is None


def test_oversized_integer_checked_at_is_rejected_without_breaking_the_diagnostic():
    # Independent review of the delivery of a6c73263: math.isfinite(10**400) raises OverflowError, which escaped the diagnostic.
    verdict = host.guard_diagnostic({"checked_at": 10**400, "state": "FRESH", "capacity": "NORMAL", "scope": host.GUARD_SCOPE}, 100.0)
    assert verdict["fresh"] is False and "checked_at" in verdict["failed"] and verdict["checked_at"] is None and verdict["age"] is None


def test_unhashable_guard_fields_are_wrong_values_not_read_failures():
    verdict = host.guard_diagnostic({"checked_at": 100.0, "state": {}, "capacity": [], "scope": host.GUARD_SCOPE}, 101.0)
    assert verdict["fresh"] is False and verdict["failed"] == ["state", "capacity"]


def test_huge_but_finite_checked_at_is_a_rejected_guard_not_an_overflow_in_the_diagnostic():
    for value in (10**300, 1e300, -10**300, 10**15):
        verdict = host.guard_diagnostic({"checked_at": value, "state": "FRESH", "capacity": "NORMAL", "scope": host.GUARD_SCOPE}, 100.0)
        assert verdict["fresh"] is False and "checked_at" in verdict["failed"] and verdict["age"] is None


def test_near_max_cache_only_is_limited_not_critical():
    # 2026-11-15 counter-check: current near max with no memory pressure is cache, not a stall.
    row = host.decide(None, sample(current=1180), now=100, stable_seconds=20)
    assert row["state"] == "LIMITED" and row["slots"] == 1
    row = host.decide(None, sample(current=1180, memory=6.), now=100, stable_seconds=20)
    assert row["state"] == "CRITICAL" and row["slots"] == 0
    row = host.decide(None, sample(current=1000, memory=30.), now=100, stable_seconds=20)
    assert row["state"] == "CRITICAL", "memory_full >= 25 stays critical at any current"


def _slice_dir(tmp_path, *, memory_full="0.00", with_pressure=True):
    root = tmp_path / "mishe.slice"
    root.mkdir()
    for name, value in (("memory.current", "100"), ("memory.high", "1000"), ("memory.max", "1200")):
        (root / name).write_text(value + "\n")
    (root / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n")
    if with_pressure:
        (root / "memory.pressure").write_text(
            f"some avg10=0.00 avg60=0.00 avg300=0.00 total=1\nfull avg10={memory_full} avg60={memory_full} avg300=0.00 total=1\n")
        (root / "io.pressure").write_text("full avg10=0.00 avg60=0.00 avg300=0.00 total=1\n")
    return root


def test_contained_neighbour_pressure_does_not_gate_the_mishe_slice(tmp_path, monkeypatch):
    # 2026-11-20: global PSI full avg60 was 28-54 from the m2shell slice while mishe.slice sat at 0.
    # The dispatch reading must follow the controlled slice, so this stays NORMAL.
    monkeypatch.setattr(host.recovery, "pressure", lambda: {
        "memory_full": 53.8, "io_full": 1.0, "available_ratio": .7})
    obs = host.observe(_slice_dir(tmp_path, memory_full="0.00"))
    assert obs["memory_full"] == 0.0
    assert obs["host_memory_full"] == 53.8  # visibility only
    row = host.decide(None, obs, now=100.0)
    assert row["state"] == "NORMAL" and row["slots"] == 4


def test_pressure_inside_the_slice_still_gates_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(host.recovery, "pressure", lambda: {
        "memory_full": 0.0, "io_full": 1.0, "available_ratio": .7})
    obs = host.observe(_slice_dir(tmp_path, memory_full="30.00"))
    assert host.decide(None, obs, now=100.0)["state"] == "CRITICAL"


def test_unreadable_slice_pressure_fails_closed_to_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(host.recovery, "pressure", lambda: {
        "memory_full": 0.0, "io_full": 1.0, "available_ratio": .7})
    obs = host.observe(_slice_dir(tmp_path, with_pressure=False))
    assert obs["memory_full"] is None
    assert host.decide(None, obs, now=100.0)["state"] == "UNKNOWN"


def test_observe_samples_the_some_line_beside_full(tmp_path, monkeypatch):
    monkeypatch.setattr(host.recovery, "pressure", lambda: {
        "memory_full": 0.0, "io_full": 1.0, "available_ratio": .7})
    root = _slice_dir(tmp_path, memory_full="6.00")
    (root / "memory.pressure").write_text(
        "some avg10=1.00 avg60=4.50 avg300=0.00 total=1\n"
        "full avg10=6.00 avg60=6.00 avg300=0.00 total=1\n")
    obs = host.observe(root)
    assert obs["memory_full"] == 6.0 and obs["memory_some"] == 4.5
    row = host.decide(None, obs, now=100.0)
    assert row["observation"]["memory_some"] == 4.5
    assert row["state"] == "LIMITED"


def test_missing_some_line_is_none_not_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(host.recovery, "pressure", lambda: {
        "memory_full": 0.0, "io_full": 1.0, "available_ratio": .7})
    root = _slice_dir(tmp_path)
    (root / "memory.pressure").write_text(
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=1\n")
    obs = host.observe(root)
    assert obs["memory_some"] is None
    assert obs["memory_some_total_us"] is None


def test_observe_records_cumulative_psi_totals(tmp_path, monkeypatch):
    monkeypatch.setattr(host.recovery, "pressure", lambda: {
        "memory_full": 0.0, "io_full": 1.0, "available_ratio": .7})
    root = _slice_dir(tmp_path)
    (root / "memory.pressure").write_text(
        "some avg10=1.00 avg60=4.50 avg300=0.00 total=1234567\n"
        "full avg10=6.00 avg60=6.00 avg300=0.00 total=7654321\n")
    obs = host.observe(root)
    assert obs["memory_some_total_us"] == 1234567
    assert obs["memory_full_total_us"] == 7654321
    row = host.decide(None, obs, now=100.0)
    assert row["observation"]["memory_some_total_us"] == 1234567
    assert row["observation"]["memory_full_total_us"] == 7654321


def test_unparsable_psi_totals_are_none_not_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(host.recovery, "pressure", lambda: {
        "memory_full": 0.0, "io_full": 1.0, "available_ratio": .7})
    root = _slice_dir(tmp_path)
    (root / "memory.pressure").write_text(
        "some avg10=0.00 avg60=0.00 avg300=0.00 total=oops\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00\n")
    obs = host.observe(root)
    assert obs["memory_some_total_us"] is None
    assert obs["memory_full_total_us"] is None


def test_raised_tick_still_writes_unknown_row_guard_and_sample(tmp_path, monkeypatch):
    # 2026-12-14T20:42:44Z: one tick raised before recovery.save; the producer script
    # discarded the traceback (exit=1, no output), the guard aged past GUARD_MAX_AGE,
    # and the next healthy tick read UNKNOWN from the stale guard. A crashed tick must
    # fail closed with the reason retained and the guard refreshed, not die silent.
    def boom(_path):
        raise RuntimeError("slice vanished mid-read")
    monkeypatch.setattr(host, "observe", boom)
    recovery.save(tmp_path / "host-capacity-guard.json", {"checked_at": 100., "state": "FRESH", "capacity": "NORMAL", "scope": host.GUARD_SCOPE})
    row = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100. + host.GUARD_MAX_AGE)
    assert row["state"] == "UNKNOWN" and row["limited"] and row["slots"] == 1
    assert "RuntimeError" in row["tick_error"] and "slice vanished" in row["tick_error"]
    saved = recovery.read_json(tmp_path / "host-capacity.json")
    assert saved["state"] == "UNKNOWN" and saved["tick_error"] == row["tick_error"]
    guard_row = recovery.read_json(tmp_path / "host-capacity-guard.json")
    assert guard_row["checked_at"] == 100. + host.GUARD_MAX_AGE
    samples = [json.loads(line) for line in (tmp_path / "host-samples.jsonl").read_text().splitlines() if line.strip()]
    assert samples and samples[-1]["tick_error"] == row["tick_error"]
    monkeypatch.setattr(host, "observe", lambda _: sample())
    nxt = host.tick(tmp_path, {"slice_path": "unused", "optional_units": []}, now=100. + host.GUARD_MAX_AGE + 120)
    assert nxt["guard_fresh"] is True and nxt["state"] in {"NORMAL", "LIMITED"}
    assert "tick_error" not in nxt

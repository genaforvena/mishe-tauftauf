from mishe_tauftauf import failure, owed, signal_store as store

NOW = 5000.0


def open_budget(home):
    """Signal wakes pass the budget gate (owed.py); these tests are about routing, not budget."""
    store.register(home, "budget", max_age=10 ** 9, subscribers=[])
    store.observe(home, "budget", "GREEN", now=NOW, source="t")


def test_failed_wake_goes_red_and_owes_the_resolver(tmp_path):
    open_budget(tmp_path)
    sent = []
    failure.report(tmp_path, "mishe-wake@docs.service", now=NOW, notify=lambda *a: sent.append(a))
    sig = store.read(tmp_path, "failed-mishe-wake-docs-service", now=NOW)
    assert (sig.state, sig.value) == ("OK", "RED")
    assert owed.check(tmp_path, "health", now=NOW).reasons == ["inbox", "signal:failed-mishe-wake-docs-service"]
    assert sent and sent[0][0] == "health" and "mishe-wake@docs.service" in sent[0][1]

def test_failed_wake_reading_carries_its_cause(tmp_path):
    # The dashboard prints Signal.reason; an empty reason read as "no cause was recorded"
    # while the failure text sat only in the notice and incident file (same defect as 54f8c32a1).
    failure.report(tmp_path, "mishe-wake@docs.service", now=NOW, notify=lambda *a: None,
                   signature="Result=exit-code")
    sig = store.read(tmp_path, "failed-mishe-wake-docs-service", now=NOW)
    assert sig.reason == "mishe-wake@docs.service failed (Result=exit-code)"


def test_guard_tripped_failure_records_but_does_not_wake_the_resolver(tmp_path):
    # 2026-12-12: gpu-free was condition-killed while the host guard was tripped and DM'd
    # operator, then self-recovered. The incident is still recorded (evidence is not narrowed),
    # but no resolver wake is owed, because the guard's condition clears through its own rearm,
    # not through any mind's repair -- and the latch gates the wake unit itself.
    # 2026-12-18 review 8ce77aee: the RED signal was still written and owed.check named it, so
    # the earlier version only suppressed the DM; this test now asserts the whole owed result.
    sent = []
    failure.report(tmp_path, "mishe-producer-gpu-free.service", now=NOW,
                   notify=lambda *a: sent.append(a), guard_tripped=True)
    assert sent == []
    assert owed.check(tmp_path, "health", now=NOW).reasons == []
    assert owed.check(tmp_path, "health", now=NOW + 2 * 3600).reasons == []
    assert (tmp_path / "work/incidents/failed-mishe-producer-gpu-free-service.json").is_file()


def test_untripped_failure_still_wakes_the_resolver(tmp_path):
    sent = []
    failure.report(tmp_path, "mishe-producer-gpu-free.service", now=NOW,
                   notify=lambda *a: sent.append(a), guard_tripped=False)
    assert sent and "mishe-producer-gpu-free.service" in sent[0][1]


def test_health_failing_is_routed_to_genome_not_itself(tmp_path):
    failure.report(tmp_path, "mishe-wake@health.service", now=NOW, notify=lambda *a: None)
    assert owed.check(tmp_path, "genome", now=NOW).reasons[0] == "inbox"
    assert owed.check(tmp_path, "health", now=NOW).reasons == []


def test_resolver_override_file(tmp_path):
    (tmp_path / "resolvers.json").write_text('{"mishe-producer-devto.service": "pub"}')
    failure.report(tmp_path, "mishe-producer-devto.service", now=NOW, notify=lambda *a: None)
    assert owed.check(tmp_path, "pub", now=NOW).reasons[0] == "inbox"


def test_red_failure_is_reoffered_until_cleared(tmp_path):
    failure.report(tmp_path, "mishe-wake@docs.service", now=NOW, notify=lambda *a: None)
    from mishe_tauftauf import intentions
    ids = [i["id"] for i in intentions.list_(tmp_path, "health")]
    assert "reoffer-failed-mishe-wake-docs-service" in ids       # level, not just edge


def test_clearing_a_recovered_failure_retires_its_reoffer(tmp_path):
    # A recovered fault must not still fire its scheduled re-offer: that is a spurious wake for a signal that is GREEN.
    from mishe_tauftauf import intentions
    unit, name = "mishe-wake@docs.service", "failed-mishe-wake-docs-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert [i["id"] for i in intentions.list_(tmp_path, "health")] == [f"reoffer-{name}"]
    assert failure.clear_recovered(tmp_path, now=NOW + 120, last_exit=lambda u: (NOW + 100, True)) == [name]
    assert intentions.list_(tmp_path, "health") == []


def test_a_still_failing_unit_keeps_its_reoffer(tmp_path):
    from mishe_tauftauf import intentions
    unit, name = "mishe-wake@docs.service", "failed-mishe-wake-docs-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert failure.clear_recovered(tmp_path, now=NOW + 60, last_exit=lambda u: (NOW + 50, False)) == []
    assert [i["id"] for i in intentions.list_(tmp_path, "health")] == [f"reoffer-{name}"]


def test_an_already_green_failure_signal_drops_a_stale_reoffer(tmp_path):
    # 2026-11-10 residue: a fault recovered through a path that predates the retire-on-recovery fix left its
    # reoffer-<name> in place, and the RED-only clear_recovered skipped it, so it still scheduled one spurious wake
    # (the live failed-mishe-doctor-service case). A GREEN failure signal has no standing fault to return.
    from mishe_tauftauf import intentions
    unit, name = "mishe-wake@docs.service", "failed-mishe-wake-docs-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert [i["id"] for i in intentions.list_(tmp_path, "health")] == [f"reoffer-{name}"]
    store.observe(tmp_path, name, "GREEN", now=NOW + 30, source="failure-recovered")   # the pre-fix recovery
    assert failure.clear_recovered(tmp_path, now=NOW + 120) == []
    assert intentions.list_(tmp_path, "health") == []


def test_a_subscriber_roles_stale_reoffer_is_retired_too(tmp_path):
    # report mints the re-offer under the signal's resolver, yielding.settle under the subscriber role. A producer
    # failure observed GREEN must not keep the subscriber's copy either.
    from mishe_tauftauf import intentions
    unit, name = "mishe-producer-tape-lock.service", "failed-mishe-producer-tape-lock-service"
    store.register(tmp_path, name, max_age=604800, subscribers=["genome"], reoffer=3600)
    intentions.add(tmp_path, "genome", f"reoffer-{name}", note="still failing", due=NOW + 3600)
    store.observe(tmp_path, name, "GREEN", now=NOW, source="producer")
    assert failure.clear_recovered(tmp_path, now=NOW + 60) == []
    assert intentions.list_(tmp_path, "genome") == []


def test_stale_failure_record_reads_unknown_not_green(tmp_path):
    failure.report(tmp_path, "mishe-wake@docs.service", now=NOW, notify=lambda *a: None)
    sig = store.read(tmp_path, "failed-mishe-wake-docs-service", now=NOW + 10 * 86400)
    assert sig.state == "UNKNOWN"


def _settle(tmp_path, key, at):
    from mishe_tauftauf import yielding
    from mishe_tauftauf.state_files import write_json
    write_json(yielding.snapshot_path(tmp_path, key),
               {"role": "health", "snapshot": owed.check(tmp_path, "health", now=at).to_json()})
    yielding.settle(tmp_path, "health", key, text="w", result="blocked", now=at, wall_writer=lambda *a: None)


def test_yield_reoffers_only_while_the_signal_is_still_red(tmp_path):
    from mishe_tauftauf import intentions
    ids = lambda: [i["id"] for i in intentions.list_(tmp_path, "health")]
    failure.report(tmp_path, "mishe-wake@docs.service", now=NOW, notify=lambda *a: None)
    _settle(tmp_path, "k1", NOW + 4000)               # the first offer is due and consumed here
    assert "reoffer-failed-mishe-wake-docs-service" in ids()      # re-added: still RED
    store.observe(tmp_path, "failed-mishe-wake-docs-service", "GREEN", now=NOW + 4100, source="t")
    _settle(tmp_path, "k2", NOW + 9000)               # re-offer consumed; signal now GREEN
    assert "reoffer-failed-mishe-wake-docs-service" not in ids()


# --- a failing-every-minute producer must not become a message per failure -------------------------------------

def _count(tmp_path, unit, times):
    sent = []
    for at in times:
        failure.report(tmp_path, unit, now=at, notify=lambda *a: sent.append(a))
    return sent


def test_a_standing_failure_is_announced_once_not_on_every_run(tmp_path):
    # 2026-11-05: host-capacity and omp-db failed every minute; each failure appended a DM to Health (80 of the last
    # 120 tape entries) and woke it every two minutes, holding the one wake slot while other minds waited.
    sent = _count(tmp_path, "mishe-producer-host-capacity.service", [NOW + 60 * n for n in range(30)])
    assert len(sent) == 1
    from mishe_tauftauf import intentions
    reoffer = [i for i in intentions.list_(tmp_path, "health") if i["id"] == "reoffer-failed-mishe-producer-host-capacity-service"]
    assert len(reoffer) == 1 and reoffer[0]["due"] == NOW + failure.REOFFER_SECONDS       # not pushed back by each failure



def test_a_resolver_change_repoints_the_existing_failed_signal(tmp_path):
    # 2026-12-15: re-pointing gpu-free/hold-state/human-typed-relayed to operator in
    # resolvers.json changed the path unit and the notice, but the already-registered
    # failed-… signals kept health as subscriber, so owed.check(operator) never named
    # them. The next failure under the new resolver must re-register the signal.
    open_budget(tmp_path)
    unit = "mishe-producer-devto.service"
    name = "failed-mishe-producer-devto-service"
    (tmp_path / "resolvers.json").write_text('{"mishe-producer-devto.service": "pub"}')
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert store.registry(tmp_path)[name]["subscribers"] == ["pub"]
    (tmp_path / "resolvers.json").write_text('{"mishe-producer-devto.service": "docs"}')
    failure.report(tmp_path, unit, now=NOW + 60, notify=lambda *a: None)
    assert store.registry(tmp_path)[name]["subscribers"] == ["docs"]
    assert f"signal:{name}" in owed.check(tmp_path, "docs", now=NOW + 60).reasons
    assert f"signal:{name}" not in owed.check(tmp_path, "pub", now=NOW + 60).reasons


def test_the_recovery_sweep_repoints_a_green_records_subscriber(tmp_path):
    # A resolver change while the record is GREEN (unit recovered, never fails again)
    # must still align before the record ages to UNKNOWN under the wrong subscriber.
    unit = "mishe-producer-omp-db.service"
    name = "failed-mishe-producer-omp-db-service"
    (tmp_path / "resolvers.json").write_text('{"mishe-producer-omp-db.service": "pub"}')
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    store.observe(tmp_path, name, "GREEN", now=NOW + 10, source="t")
    (tmp_path / "resolvers.json").write_text('{"mishe-producer-omp-db.service": "docs"}')
    failure.clear_recovered(tmp_path, now=NOW + 100, last_exit=lambda u: (NOW + 50, True))
    assert store.registry(tmp_path)[name]["subscribers"] == ["docs"]

def test_the_failure_is_announced_again_when_the_reoffer_has_come_due(tmp_path):
    unit = "mishe-producer-host-capacity.service"
    assert len(_count(tmp_path, unit, [NOW])) == 1
    assert len(_count(tmp_path, unit, [NOW + failure.REOFFER_SECONDS + 1])) == 1


def test_a_cleared_failure_that_returns_is_announced_again(tmp_path):
    unit = "mishe-producer-host-capacity.service"
    _count(tmp_path, unit, [NOW])
    store.observe(tmp_path, "failed-mishe-producer-host-capacity-service", "GREEN", now=NOW + 100, source="t")
    assert len(_count(tmp_path, unit, [NOW + 200])) == 1


def test_a_different_failing_unit_is_still_announced(tmp_path):
    sent = _count(tmp_path, "mishe-producer-host-capacity.service", [NOW, NOW + 60])
    sent += _count(tmp_path, "mishe-producer-omp-db.service", [NOW + 61, NOW + 120])
    assert len(sent) == 2 and "omp-db" in sent[1][1]


def test_repeated_failures_do_not_keep_touching_the_resolvers_inbox(tmp_path):
    unit = "mishe-wake@docs.service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    from mishe_tauftauf import yielding
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=NOW + 1))       # health has read it
    failure.report(tmp_path, unit, now=NOW + 60, notify=lambda *a: None)
    assert "inbox" not in owed.check(tmp_path, "health", now=NOW + 61).reasons


def test_optional_work_accounting_failure_preserves_primary_red_and_routes_gap(tmp_path,monkeypatch):
    def denied(*a,**kw):raise PermissionError("work accounting denied")
    monkeypatch.setattr(failure,"write_json",denied)
    sent=[]
    failure.report(tmp_path,"check.service",now=NOW,notify=lambda *a:sent.append(a))
    assert store.read(tmp_path,"failed-check-service",now=NOW).value=="RED"
    assert store.read(tmp_path,"work-accounting",now=NOW).value=="RED"
    assert any(role=="genome" and "UNKNOWN" in text for role,text in sent)
    assert any(role=="health" for role,text in sent)


def test_a_unit_alternating_between_failure_modes_is_announced_once_per_mode(tmp_path):
    # 2026-11-05 20:36-20:53Z: host-capacity alternated exit-code / start-limit-hit; each alternation looked fresh and sent
    # Health a new DM (8 in 18 minutes) although the signal stayed RED with its re-offer pending.
    unit = "mishe-producer-host-capacity.service"
    modes = ["Result=exit-code|ExecMainStatus=2", "Result=start-limit-hit|ExecMainStatus=0"]
    sent = []
    for n in range(12):
        failure.report(tmp_path, unit, now=NOW + 60 * n, notify=lambda *a: sent.append(a), signature=modes[n % 2])
    assert len(sent) == 2                                              # one per distinct mode, not one per alternation (old code: 12)
    failure.report(tmp_path, unit, now=NOW + 800, notify=lambda *a: sent.append(a), signature="Result=signal|ExecMainStatus=9")
    assert len(sent) == 3                                              # a failure mode never seen before is still announced


def test_a_mode_seen_before_a_long_run_of_other_modes_is_not_announced_again(tmp_path):
    # Review of 904dbee4: the signature history was truncated to the last 8 modes, so an evicted mode that recurred
    # after 8 other distinct modes was announced again. The once-per-mode record must keep every distinct mode seen.
    unit = "mishe-producer-work-watch.service"
    sent = []
    for n in range(12):
        failure.report(tmp_path, unit, now=NOW + 60 * n, notify=lambda *a: sent.append(a), signature=f"Result=mode-{n}")
    assert len(sent) == 12
    failure.report(tmp_path, unit, now=NOW + 900, notify=lambda *a: sent.append(a), signature="Result=mode-0")
    assert len(sent) == 12                                             # mode-0 was announced at n=0 and must not repeat


def test_fault_event_novelty_uses_the_same_seen_modes_as_the_announcement(tmp_path):
    # Independent review of moving-pin-24d34a32: announcements were suppressed by the seen-mode history while the
    # fault-event accounting still compared only with the previous signature, so a unit alternating between two
    # modes recorded every alternation as a novel fault with no announcement.
    from mishe_tauftauf.state_files import write_json, read_json
    write_json(tmp_path/"work/experiment/manifest.json", dict(fault_events_version=1, start=0, end=10**9))
    unit = "mishe-producer-host-capacity.service"
    modes = ["Result=exit-code|ExecMainStatus=2", "Result=start-limit-hit|ExecMainStatus=0"]
    for n in range(6):
        failure.report(tmp_path, unit, now=NOW + 60 * n, notify=lambda *a: None, signature=modes[n % 2])
    events = sorted((tmp_path/"work/fault-events").glob("*.json"))
    flags = [read_json(path)["novel"] for path in events]
    assert len(flags) == 6 and flags == [True, True, False, False, False, False]


def test_a_signal_name_passed_as_a_unit_is_refused(monkeypatch):
    from mishe_tauftauf import work_boundary
    monkeypatch.setattr(work_boundary, "unit_load_state", lambda unit: "not-found")
    message = failure.refusal("failed-mishe-doctor-service")
    assert message and "not-found" in message


def test_a_loaded_unit_is_not_refused(monkeypatch):
    from mishe_tauftauf import work_boundary
    monkeypatch.setattr(work_boundary, "unit_load_state", lambda unit: "loaded")
    assert failure.refusal("mishe-doctor.service") is None


def test_unknown_load_state_is_not_refused(monkeypatch):
    from mishe_tauftauf import work_boundary
    monkeypatch.setattr(work_boundary, "unit_load_state", lambda unit: "UNKNOWN")
    assert failure.refusal("mishe-doctor.service") is None


# --- a failed unit that later exits 0 clears its own RED signal -----------------------------------------------------

def test_a_unit_that_fails_then_succeeds_clears_its_signal(tmp_path):
    unit, name = "mishe-wake@docs.service", "failed-mishe-wake-docs-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert store.read(tmp_path, name, now=NOW).value == "RED"
    # still failing: the latest exit is not clean, so it stays RED
    assert failure.clear_recovered(tmp_path, now=NOW + 60, last_exit=lambda u: (NOW + 50, False)) == []
    assert store.read(tmp_path, name, now=NOW + 60).value == "RED"
    # the next run exits 0 after the RED reading: observed GREEN
    assert failure.clear_recovered(tmp_path, now=NOW + 120, last_exit=lambda u: (NOW + 100, True)) == [name]
    assert store.read(tmp_path, name, now=NOW + 120).value == "GREEN"


def test_a_clean_exit_before_the_red_reading_does_not_clear_it(tmp_path):
    unit, name = "mishe-wake@docs.service", "failed-mishe-wake-docs-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert failure.clear_recovered(tmp_path, now=NOW + 60, last_exit=lambda u: (NOW - 10, True)) == []
    assert store.read(tmp_path, name, now=NOW + 60).value == "RED"


def test_unreadable_exit_time_keeps_the_signal_red(tmp_path):
    unit, name = "mishe-wake@docs.service", "failed-mishe-wake-docs-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert failure.clear_recovered(tmp_path, now=NOW + 60, last_exit=lambda u: None) == []
    assert store.read(tmp_path, name, now=NOW + 60).value == "RED"


def test_an_expired_failure_is_cleared_by_a_clean_exit_after_its_last_failure(tmp_path):
    # 2026-11-13: work-watch failed (count 78, last_seen 2026-11-05), lapsed to UNKNOWN by expiry, and stayed UNKNOWN
    # while its unit exited 0 every 2 minutes, because clear_recovered skipped every non-RED reading.
    unit, name = "mishe-producer-work-watch.service", "failed-mishe-producer-work-watch-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    later = NOW + 8 * 86400
    assert store.read(tmp_path, name, now=later).state == "UNKNOWN"
    assert failure.clear_recovered(tmp_path, now=later + 60, last_exit=lambda u: (later + 50, True)) == [name]
    assert store.read(tmp_path, name, now=later + 60).value == "GREEN"


def test_an_expired_failure_stays_unknown_while_its_unit_still_fails(tmp_path):
    unit, name = "mishe-producer-work-watch.service", "failed-mishe-producer-work-watch-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    later = NOW + 8 * 86400
    assert failure.clear_recovered(tmp_path, now=later + 60, last_exit=lambda u: (later + 50, False)) == []
    assert store.read(tmp_path, name, now=later + 60).state == "UNKNOWN"


def test_an_expired_failure_is_not_cleared_by_a_clean_exit_before_its_last_failure(tmp_path):
    unit, name = "mishe-producer-work-watch.service", "failed-mishe-producer-work-watch-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    later = NOW + 8 * 86400
    assert failure.clear_recovered(tmp_path, now=later + 60, last_exit=lambda u: (NOW - 10, True)) == []
    assert store.read(tmp_path, name, now=later + 60).state == "UNKNOWN"


def test_an_incident_without_a_recorded_unit_is_left_red(tmp_path):
    # Incidents written before the unit was recorded cannot be matched to a systemd exit: never cleared by guess.
    unit, name = "mishe-wake@docs.service", "failed-mishe-wake-docs-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    from mishe_tauftauf.state_files import read_json, write_json
    path = tmp_path / "work/incidents" / f"{name}.json"
    record = read_json(path)
    record.pop("unit")
    write_json(path, record)
    assert failure.clear_recovered(tmp_path, now=NOW + 60, last_exit=lambda u: (NOW + 50, True)) == []
    assert store.read(tmp_path, name, now=NOW + 60).value == "RED"


def test_the_sweep_checks_multiple_unit_recoveries_in_one_manager_request(tmp_path, monkeypatch):
    import subprocess

    from mishe_tauftauf import work_boundary, work_state

    latest = "Thu 1970-01-01 01:25:00 UTC"  # NOW + 100
    rows = {
        "mishe-producer-work-watch.service": {"Result": "success", "ExecMainStatus": "0",
                                             "ExecMainExitTimestamp": latest, "ActiveState": "inactive"},
        "mishe-dual-probe.service": {"Result": "success", "ActiveState": "active", "Type": "simple",
                                    "ActiveEnterTimestamp": latest},
        "mishe-producer-work-trial.service": {"Result": "exit-code", "ExecMainStatus": "2",
                                             "ExecMainExitTimestamp": latest, "ActiveState": "failed"},
        "mishe-producer-observer-checks.service": None,
        "mishe-wake@.service": None,
    }
    notices = []
    for unit in rows:
        failure.report(tmp_path, unit, now=NOW, notify=lambda *args: notices.append(args))
    assert len(notices) == len(rows)
    calls = []

    def run(argv, **kwargs):
        if argv[0] == "journalctl":
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
        assert argv[0] == "systemctl"
        assert "mishe-wake@.service" not in argv
        calls.append(argv)
        blocks = ["\n".join([f"Id={unit}", *(f"{k}={v}" for k, v in values.items())])
                  for unit, values in rows.items() if unit in argv and values is not None]
        return subprocess.CompletedProcess(argv, int(len(calls) == 1), stdout="\n\n".join(blocks), stderr="")

    monkeypatch.setattr(work_boundary.subprocess, "run", run)
    now = NOW + 100 + failure.RECOVERY_STABLE_S
    work_state.sweep(tmp_path, repo=tmp_path, now=now, notify=lambda *a: None)
    assert all(store.read(tmp_path, failure.units.signal_name(unit), now=now).value == "RED" for unit in rows)
    work_state.sweep(tmp_path, repo=tmp_path, now=now, notify=lambda *a: None)
    assert [store.read(tmp_path, failure.units.signal_name(unit), now=now).value for unit in rows] == [
        "GREEN", "GREEN", "RED", "RED", "RED",
    ]
    assert len(calls) == 2


def _expired_producer_failure(tmp_path, name, *, incident=None):
    # A standing failure that expired to UNKNOWN; an incident record is optional (dispatch had none; work-trial and
    # work-watch predate the unit field).
    import json
    store.register(tmp_path, name, max_age=failure.SIGNAL_MAX_AGE, subscribers=["genome"])
    store.observe_unknown(tmp_path, name, now=NOW, reason="expired after 604800s without observation", source="test")
    if incident is not None:
        path = tmp_path / "work/incidents"
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{name}.json").write_text(json.dumps(incident))


def test_legacy_incident_without_unit_clears_on_a_clean_exit_after_last_seen(tmp_path):
    # 2026-11-13 work-watch: the incident has no "unit", but the signal names mishe-producer-work-watch.service.
    name = "failed-mishe-producer-work-watch-service"
    _expired_producer_failure(tmp_path, name, incident={"count": 78, "first_seen": NOW - 9, "last_seen": NOW - 5})
    seen = []
    def last_exit(unit):
        seen.append(unit)
        return (NOW + 100, True)
    assert failure.clear_recovered(tmp_path, now=NOW + 200, last_exit=last_exit) == [name]
    assert seen == ["mishe-producer-work-watch.service"]
    assert store.recorded(tmp_path, name)["value"] == "GREEN"


def test_missing_incident_clears_on_a_clean_exit_after_the_expiry(tmp_path):
    # 2026-11-13 dispatch: no incident file at all; the expiry write is the proxy for the last failure.
    name = "failed-mishe-producer-dispatch-service"
    _expired_producer_failure(tmp_path, name)
    expired_at = store.recorded(tmp_path, name)["observed_at"]
    assert failure.clear_recovered(tmp_path, now=expired_at + 200, last_exit=lambda u: (expired_at - 50, True)) == []
    assert failure.clear_recovered(tmp_path, now=expired_at + 200, last_exit=lambda u: (expired_at + 100, True)) == [name]
    assert store.recorded(tmp_path, name)["value"] == "GREEN"


def test_a_name_that_does_not_map_back_to_its_unit_is_not_cleared(tmp_path):
    # A non-producer failure without a unit must not guess one; the sweep never asks systemd about it.
    name = "failed-mishe-wake-docs-service"
    _expired_producer_failure(tmp_path, name)
    asked = []
    assert failure.clear_recovered(tmp_path, now=NOW + 200, last_exit=lambda u: asked.append(u) or (NOW + 100, True)) == []
    assert asked == []


def test_a_legacy_producer_still_failing_stays_expired(tmp_path):
    name = "failed-mishe-producer-work-trial-service"
    _expired_producer_failure(tmp_path, name, incident={"count": 1, "first_seen": NOW - 9, "last_seen": NOW - 5})
    assert failure.clear_recovered(tmp_path, now=NOW + 200, last_exit=lambda u: (NOW + 100, False)) == []
    assert store.recorded(tmp_path, name)["state"] == "UNKNOWN"


def test_unit_for_prefers_the_incident_unit_and_derives_only_a_round_tripping_one():
    # an incident that records its unit wins; without one, the producer unit is derived from the signal name
    assert failure.unit_for("failed-mishe-producer-work-trial-service", {"unit": "mishe-producer-work-trial.service"}) \
        == "mishe-producer-work-trial.service"
    assert failure.unit_for("failed-mishe-producer-work-trial-service", None) == "mishe-producer-work-trial.service"
    assert failure.unit_for("failed-mishe-wake-docs-service", {}) is None


# --- a long-running unit that never exits clears by staying active after the failure --------------------------------

def test_a_restarted_long_running_unit_clears_after_it_is_stably_active(tmp_path):
    # 2026-11-15: failed-mishe-dual-probe-service stayed UNKNOWN for a week while its Restart=always unit ran unbroken;
    # a unit that never exits has no clean exit to show, so its active-since time is the recovery evidence.
    unit, name = "mishe-dual-probe.service", "failed-mishe-dual-probe-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    never_exited = lambda u: None
    # restarted 60 s after the failure: not yet stable, stays RED
    assert failure.clear_recovered(tmp_path, now=NOW + 120, last_exit=never_exited,
                                   active_since=lambda u: NOW + 60) == []
    assert store.read(tmp_path, name, now=NOW + 120).value == "RED"
    # active for RECOVERY_STABLE_S after the failure: observed GREEN
    later = NOW + failure.RECOVERY_STABLE_S + 60
    assert failure.clear_recovered(tmp_path, now=later, last_exit=never_exited,
                                   active_since=lambda u: NOW + 60) == [name]
    assert store.read(tmp_path, name, now=later).value == "GREEN"


def test_a_wake_unit_active_for_a_while_does_not_clear_its_failure(tmp_path):
    # 2026-11-27: failed-mishe-wake-senses-service went GREEN while its run, started after a failed exit, was still
    # running. A wake is one engine run: only its clean exit (the yield) shows it recovered.
    unit, name = "mishe-wake@senses.service", "failed-mishe-wake-senses-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    never_exited = lambda u: None
    later = NOW + failure.RECOVERY_STABLE_S + 60
    assert failure.clear_recovered(tmp_path, now=later, last_exit=never_exited,
                                   active_since=lambda u: NOW + 60, unit_type=lambda u: "oneshot") == []
    assert store.read(tmp_path, name, now=later).value == "RED"
    # the run exits 0 after the RED reading: observed GREEN
    assert failure.clear_recovered(tmp_path, now=later + 60, last_exit=lambda u: (later + 30, True)) == [name]
    assert store.read(tmp_path, name, now=later + 60).value == "GREEN"


def test_activating_wake_retry_stays_red_until_journal_records_clean_exit(tmp_path, monkeypatch):
    # 2026-12-14: systemd reset Result/ExecMainStatus during an activating retry while
    # retaining the prior failed InactiveEnterTimestamp. Exercise the full recovery sweep.
    from mishe_tauftauf import work_boundary

    unit, name = "mishe-wake@witness.service", "failed-mishe-wake-witness-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    monkeypatch.setattr(work_boundary, "unit_recovery_properties", lambda units: {unit: {
        "Type": "oneshot", "ActiveState": "activating", "Result": "success",
        "ExecMainStatus": "0", "ExecMainExitTimestamp": "",
        "InactiveEnterTimestamp": "Mon 2026-12-14 06:57:56 UTC",
    }})
    monkeypatch.setattr(work_boundary, "_journal_last_exit", lambda u: (NOW + 20, False))
    assert failure.clear_recovered(tmp_path, now=NOW + failure.RECOVERY_STABLE_S + 1) == []
    assert store.read(tmp_path, name, now=NOW + failure.RECOVERY_STABLE_S + 1).value == "RED"

    monkeypatch.setattr(work_boundary, "_journal_last_exit", lambda u: (NOW + 1200, True))
    assert failure.clear_recovered(tmp_path, now=NOW + 1300) == [name]
    assert store.read(tmp_path, name, now=NOW + 1300).value == "GREEN"


def test_another_plants_oneshot_wake_does_not_clear_on_stable_activity(tmp_path):
    # 2026-12-11 22:08Z: the tgft plant's tgft-wake@trainer.service kept failing every ~3 min (account quota), yet
    # this site's sweep observed failed-tgft-wake-trainer-service GREEN after its path unit was active 10 min: the
    # wake test was a name-prefix check, and a foreign prefix read as an ordinary long-running service.
    unit, name = "tgft-wake@trainer.service", "failed-tgft-wake-trainer-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    later = NOW + failure.RECOVERY_STABLE_S + 60
    assert failure.clear_recovered(tmp_path, now=later, last_exit=lambda u: None,
                                   active_since=lambda u: NOW + 60, unit_type=lambda u: "oneshot") == []
    assert store.read(tmp_path, name, now=later).value == "RED"


def test_a_unit_active_since_before_the_failure_does_not_clear_it(tmp_path):
    unit, name = "mishe-dual-probe.service", "failed-mishe-dual-probe-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert failure.clear_recovered(tmp_path, now=NOW + 3600, last_exit=lambda u: None,
                                   active_since=lambda u: NOW - 100) == []
    assert store.read(tmp_path, name, now=NOW + 3600).value == "RED"


def test_an_expired_failure_of_a_unit_running_since_then_clears(tmp_path):
    unit, name = "mishe-dual-probe.service", "failed-mishe-dual-probe-service"
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    week = NOW + 7 * 86400 + 10
    assert store.read(tmp_path, name, now=week).state == "UNKNOWN"
    assert failure.clear_recovered(tmp_path, now=week + 60, last_exit=lambda u: None,
                                   active_since=lambda u: NOW + 86400) == [name]
    assert store.read(tmp_path, name, now=week + 60).value == "GREEN"


# --- a recovered failure record is kept fresh by the unit's next clean run -----------------------------------------

def test_a_recovered_failure_record_is_kept_fresh_while_its_unit_keeps_running(tmp_path):
    # 2026-11-16: camera-livingroom's producer failed once, recovered, then ran 0 every 2 minutes for a week until its
    # failure record ``expired after 604800s without observation`` and woke its subscriber for a fault that was not
    # there. The sweep confirms the running unit each pass and keeps the record fresh, without rewriting NAME.json.
    unit, name = "mishe-producer-camera-livingroom.service", "failed-mishe-producer-camera-livingroom-service"
    store.register(tmp_path, name, max_age=604800, subscribers=["senses"], reoffer=3600)
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert failure.clear_recovered(tmp_path, now=NOW + 100, last_exit=lambda u: (NOW + 50, True)) == [name]
    recovered = store.recorded(tmp_path, name)
    assert recovered["value"] == "GREEN"
    day_six = NOW + 6 * 86400
    assert failure.clear_recovered(tmp_path, now=day_six, last_exit=lambda u: (day_six - 60, True)) == []
    assert store.recorded(tmp_path, name) == recovered                       # refreshed, not rewritten
    day_eight = day_six + 2 * 86400
    assert store.expire(tmp_path, now=day_eight) == []                       # still fresh 8 days after the clear
    assert store.read(tmp_path, name, now=day_eight).value == "GREEN"


def test_a_recovered_failure_record_ages_out_when_its_unit_stops(tmp_path):
    # The stamp, not the stored edge, is what a refresh confirms against: once the unit stops, its last clean exit is
    # behind the stamp, the sweep stops confirming it, and the record still lapses to UNKNOWN rather than staying GREEN.
    unit, name = "mishe-producer-camera-livingroom.service", "failed-mishe-producer-camera-livingroom-service"
    store.register(tmp_path, name, max_age=604800, subscribers=["senses"], reoffer=3600)
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    assert failure.clear_recovered(tmp_path, now=NOW + 100, last_exit=lambda u: (NOW + 50, True)) == [name]
    stopped = lambda u: (NOW + 50, True)                                     # the unit's last exit predates the stamp
    assert failure.clear_recovered(tmp_path, now=NOW + 86400, last_exit=stopped, active_since=lambda u: None) == []
    assert store.expire(tmp_path, now=NOW + 100 + 604801) == [name]          # seven days after the clear it lapses
    assert store.read(tmp_path, name, now=NOW + 100 + 604801).state == "UNKNOWN"


def test_a_recovered_failure_of_a_long_running_unit_is_kept_fresh_by_staying_active(tmp_path):
    # 2026-11-16: mishe-dual-probe.service is Type=simple and never exits. The first cut refreshed only records whose
    # unit exits (a clean exit after the freshness stamp), so a long-running unit never refreshed and its recovered
    # record still aged to a false UNKNOWN 7 days after the clear. Its start time does not move across sweeps, so the
    # confirmation is that it is still active and stable -- the same test the initial clear uses for such a unit.
    unit, name = "mishe-dual-probe.service", "failed-mishe-dual-probe-service"
    store.register(tmp_path, name, max_age=604800, subscribers=["health"], reoffer=3600)
    failure.report(tmp_path, unit, now=NOW, notify=lambda *a: None)
    no_exit = lambda u: None
    active = lambda u: NOW + 30                                     # active since after the failure; never exits again
    cleared = NOW + failure.RECOVERY_STABLE_S + 100
    assert failure.clear_recovered(tmp_path, now=cleared, last_exit=no_exit, active_since=active) == [name]
    recovered = store.recorded(tmp_path, name)
    for day in (1, 2, 6):
        assert failure.clear_recovered(tmp_path, now=cleared + day * 86400,
                                       last_exit=no_exit, active_since=active) == []
    assert store.recorded(tmp_path, name) == recovered                       # refreshed each sweep, never rewritten
    last = cleared + 6 * 86400                                               # the last sweep's stamp
    assert store.expire(tmp_path, now=last + 604800 - 60) == []              # still fresh: each sweep moved the stamp
    assert store.expire(tmp_path, now=last + 604800 + 60) == [name]          # ...and lapses a week after the last one


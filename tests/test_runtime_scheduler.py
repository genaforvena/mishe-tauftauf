import json

from mishe_tauftauf import runtime_cli, arm, owed, intentions, signal_store, wake


def test_heartbeat_publishes_expiry_and_routes_owed_role_despite_legacy_overdue_target(tmp_path,monkeypatch):
    (tmp_path/"charters").mkdir();(tmp_path/"charters/docs.md").write_text("docs")
    (tmp_path/"units-installed").write_text("installed")
    signal_store.register(tmp_path,"reading",max_age=1,subscribers=["docs"])
    signal_store.observe(tmp_path,"reading","GREEN",now=10,source="test")
    signal_store.register(tmp_path,"budget",max_age=10**9,subscribers=[])
    signal_store.observe(tmp_path,"budget","GREEN",now=10,source="test")
    owed.advance(tmp_path,"docs",owed.check(tmp_path,"docs",now=10))
    intentions.add(tmp_path,"retired","legacy",note="unmapped history",due=1)
    started=[];scheduled=[]
    monkeypatch.setattr(runtime_cli.time,"time",lambda:12)
    monkeypatch.setattr(runtime_cli.shutil,"which",lambda *a:"systemd-run")
    monkeypatch.setattr(arm,"systemd_scheduler",lambda at,**kw:scheduled.append(at))
    monkeypatch.setattr(wake,"systemd_starter",started.append)
    runtime_cli.scheduler(tmp_path)(1)
    assert signal_store.rev(tmp_path,"reading")==2
    assert started==["docs"] and intentions.list_(tmp_path,"retired")[0]["id"]=="legacy"
    owed.advance(tmp_path,"docs",owed.check(tmp_path,"docs",now=12))
    runtime_cli.scheduler(tmp_path)(1)
    assert started==["docs"]
    (tmp_path/"hold").write_text("hold")
    owed.touch_inbox(tmp_path,"docs")
    runtime_cli.scheduler(tmp_path)(1)
    assert started==["docs"]


def test_parse_when_reads_a_state_word_as_the_state_condition(tmp_path):
    # A state word is never a reading (signal_store.observe refuses to store one), so `=UNKNOWN`
    # can only mean the state.  Before this, it became {equals: UNKNOWN}, a subscription that
    # could never be met even while the signal was UNKNOWN.
    assert runtime_cli.parse_when("signal:egress=UNKNOWN")=={"signal":"egress","state":"UNKNOWN"}
    assert runtime_cli.parse_when("signal:egress@UNKNOWN")=={"signal":"egress","state":"UNKNOWN"}
    assert runtime_cli.parse_when("signal:doctor=RED")=={"signal":"doctor","equals":"RED"}
    signal_store.register(tmp_path,"egress",max_age=900,subscribers=["health"])
    signal_store.observe_unknown(tmp_path,"egress",now=10,reason="no route",source="test")
    owed.advance(tmp_path,"health",owed.check(tmp_path,"health",now=1))
    intentions.add(tmp_path,"health","when-egress",note="woken on the state",
                   when=runtime_cli.parse_when("signal:egress=UNKNOWN"))
    snap=owed.check(tmp_path,"health",now=20)
    assert "when-egress" in snap.consumed      # the subscription is live, not dead


def test_resume_owed_spaces_starts_of_one_role(tmp_path, monkeypatch):
    # Each arm (every producer finish) calls resume_owed. Unspaced, a refused genome start was
    # retried on each finish and tripped the protected host start limit (2026-11-11 genome loop).
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("S", (), {"reasons": ["owed"]})())
    wake.resume_owed(tmp_path, ["genome"], now=1000, clock=lambda: 1000)
    wake.resume_owed(tmp_path, ["genome"], now=1100, clock=lambda: 1100)     # inside the spacing: skipped
    wake.resume_owed(tmp_path, ["genome"], now=1100.5, clock=lambda: 1100.5) # still inside: skipped
    assert started == ["genome"]
    t = 1000 + wake.START_SPACING_SECONDS
    wake.resume_owed(tmp_path, ["genome"], now=t, clock=lambda: t)
    assert started == ["genome", "genome"]


def test_red_pressure_signal_spaces_resumed_wakes_across_roles(tmp_path, monkeypatch):
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=600, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=1000, source="test")
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("R", (), {"reasons": ["owed"]})())
    wake.resume_owed(tmp_path, ["genome", "health"], now=1000, clock=lambda: 1000)
    assert started == ["genome"]
    wake.resume_owed(tmp_path, ["genome", "health"], now=1010, clock=lambda: 1010)
    assert started == ["genome"]
    t = 1000 + wake.PRESSURE_START_SPACING_SECONDS
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=t, source="test")
    wake.resume_owed(tmp_path, ["genome", "health"], now=t, clock=lambda: t)
    assert started == ["genome", "health"]


def test_green_after_pressure_keeps_spacing_until_the_recovery_window_expires(tmp_path, monkeypatch):
    """A GREEN reading must not release every owed wake together onto the warm slice."""
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=600, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=1000, source="test")
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("R", (), {"reasons": ["owed"]})())
    wake.resume_owed(tmp_path, ["a", "b", "c"], now=1000, clock=lambda: 1000)
    assert started == ["a"]
    signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=1005, source="test")
    wake.resume_owed(tmp_path, ["b"], now=1010, clock=lambda: 1010)
    assert started == ["a"]
    wake.resume_owed(tmp_path, ["b"], now=1030, clock=lambda: 1030)
    assert started == ["a", "b"]
    wake.resume_owed(tmp_path, ["c"], now=1040, clock=lambda: 1040)
    assert started == ["a", "b"]
    wake.resume_owed(tmp_path, ["c"], now=1060, clock=lambda: 1060)
    assert started == ["a", "b", "c"]
    assert wake._pressure_in_effect(tmp_path, 1005 + wake.PRESSURE_RECOVERY_SECONDS - 1) is True
    assert wake._pressure_in_effect(tmp_path, 1005 + wake.PRESSURE_RECOVERY_SECONDS) is False
    quiet = 1005 + wake.PRESSURE_RECOVERY_SECONDS
    wake.resume_owed(tmp_path, ["d", "e"], now=quiet, clock=lambda: quiet)
    assert started == ["a", "b", "c", "d", "e"]


def test_recovery_starts_do_not_extend_the_pressure_window(tmp_path, monkeypatch):
    """A steady 30 s stream of starts during recovery must not pin pressure mode forever."""
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=3600, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=1000, source="test")
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("R", (), {"reasons": ["owed"]})())
    wake.resume_owed(tmp_path, ["seed"], now=1000, clock=lambda: 1000)
    signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=1300, source="test")
    roles = ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m"]
    for i, at in enumerate(range(1310, 1310 + 30 * len(roles), 30)):
        wake.resume_owed(tmp_path, [roles[i]], now=at, clock=lambda at=at: at)
    assert started == ["seed"] + roles
    assert wake._pressure_in_effect(tmp_path, 1300 + wake.PRESSURE_RECOVERY_SECONDS - 1) is True
    assert wake._pressure_in_effect(tmp_path, 1300 + wake.PRESSURE_RECOVERY_SECONDS) is False
    ledger = json.loads((tmp_path / wake.START_LEDGER).read_text())
    assert ledger[wake.PRESSURE_LAST_KEY] == 1000.0


def test_green_edge_alone_keeps_pressure_mode_after_a_red_episode_with_no_start(tmp_path, monkeypatch):
    """A long RED episode with no start leaves no ledger marker; the GREEN edge still anchors recovery."""
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=3600, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=1000, source="test")
    signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=1300, source="test")
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("R", (), {"reasons": ["owed"]})())
    assert wake._pressure_in_effect(tmp_path, 1300 + wake.PRESSURE_RECOVERY_SECONDS - 1) is True
    assert wake._pressure_in_effect(tmp_path, 1300 + wake.PRESSURE_RECOVERY_SECONDS) is False
    wake.resume_owed(tmp_path, ["a", "b"], now=1310, clock=lambda: 1310)
    assert started == ["a"]                                  # recovering: only one start first
    wake.resume_owed(tmp_path, ["b"], now=1320, clock=lambda: 1320)
    assert started == ["a"]                                  # still inside the 30 s pressure spacing
    wake.resume_owed(tmp_path, ["b"], now=1340, clock=lambda: 1340)
    assert started == ["a", "b"]


def test_repeated_green_samples_do_not_restart_the_recovery_window(tmp_path):
    """The GREEN anchor is the edge, not the freshness stamp touched on every sample."""
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=3600, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=1000, source="test")
    signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=1300, source="test")
    # The producer keeps reporting GREEN every 60 s: no edges, but .seen moves each time.
    for at in (1360, 1420, 1480):
        assert signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=at,
                                    source="test") is False
    assert wake._pressure_reading(tmp_path, 1480) == (False, 1300)
    assert wake._pressure_in_effect(tmp_path, 1300 + wake.PRESSURE_RECOVERY_SECONDS - 1) is True
    assert wake._pressure_in_effect(tmp_path, 1300 + wake.PRESSURE_RECOVERY_SECONDS) is False


def test_wake_slot_held_past_recovery_window_extends_it_on_release(tmp_path, monkeypatch):
    """A wake started under pressure that outlives 180 s must still space the queued roles."""
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=6000, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=1000, source="test")
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("R", (), {"reasons": ["owed"]})())
    wake.resume_owed(tmp_path, ["a", "b"], now=1000, clock=lambda: 1000)
    assert started == ["a"]
    signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=1010, source="test")
    assert wake._pressure_in_effect(tmp_path, 1400) is False   # start-anchored window had lapsed
    assert wake._finish_pressure_hold(tmp_path, started=1000, finished=1400,
                                      under_pressure=True) is True
    ledger = json.loads((tmp_path / wake.START_LEDGER).read_text())
    assert ledger[wake.PRESSURE_LAST_KEY] == 1000.0
    assert ledger[wake.PRESSURE_HOLD_KEY] == 1400.0
    assert wake._pressure_in_effect(tmp_path, 1400) is True
    assert wake._pressure_in_effect(tmp_path, 1400 + wake.PRESSURE_RECOVERY_SECONDS - 1) is True
    assert wake._pressure_in_effect(tmp_path, 1400 + wake.PRESSURE_RECOVERY_SECONDS) is False
    # A short wake finishing while the window is still active does not extend it further.
    assert wake._finish_pressure_hold(tmp_path, started=1400, finished=1405,
                                      under_pressure=True) is False
    wake.resume_owed(tmp_path, ["b", "c"], now=1405, clock=lambda: 1405)
    assert started == ["a", "b"]
    wake.resume_owed(tmp_path, ["c"], now=1435, clock=lambda: 1435)
    assert started == ["a", "b", "c"]
    assert wake._finish_pressure_hold(tmp_path, started=2000, finished=2001,
                                      under_pressure=False) is False


def test_wake_started_before_pressure_does_not_extend_recovery_on_release(tmp_path):
    """A wake that merely spanned the pressure episode held no pressure-mode slot.

    Reproduces 2026-12-20: field-review started 23:59, RED 00:06-00:08, released 00:17:50;
    the GREEN-edge-in-run clause reopened a 180 s window at 00:17:50, so the 00:19-00:20
    starts computed the single-slot cap while pub held slot 0 for 6 min.
    """
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=6000, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=1000, source="test")
    signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=1100, source="test")
    assert wake._pressure_in_effect(tmp_path, 1500) is False
    assert wake._finish_pressure_hold(tmp_path, started=900, finished=1500,
                                      under_pressure=False) is False
    assert wake._pressure_in_effect(tmp_path, 1500) is False
    ledger = json.loads((tmp_path / wake.START_LEDGER).read_text()) if (
        tmp_path / wake.START_LEDGER).exists() else {}
    assert wake.PRESSURE_LAST_KEY not in ledger
    assert wake.PRESSURE_HOLD_KEY not in ledger
    # A wake started inside recovery is likewise not admitted under the pressure cap;
    # test_wake_started_only_in_recovery_does_not_extend_the_pressure_window covers it.


def test_recovery_release_marker_does_not_chain_into_a_later_healthy_wake(tmp_path):
    """A completion marker is not a pressure-mode start.

    Reproduces 2026-12-20 10:54-11:08Z and 12:47-13:00Z: after a RED episode, a wake that
    started under pressure released late and set the recovery marker. A later wake that
    started on the GREEN host before that release and outlived the window saw the release
    timestamp as ">= started", extended recovery to its own finish, and let the next such
    wake repeat it: wake-pressure-stuck RED while both signals read fresh GREEN.
    """
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=6000, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=900, source="test")
    signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=1000, source="test")
    wake._ledger_update(tmp_path,
                        lambda ledger: ledger.__setitem__(wake.PRESSURE_LAST_KEY, 950.0))
    assert wake._finish_pressure_hold(tmp_path, started=950, finished=1400,
                                      under_pressure=True) is True
    assert wake._finish_pressure_hold(tmp_path, started=1350, finished=1700,
                                      under_pressure=False) is False
    assert wake._pressure_in_effect(tmp_path, 1700) is False
    ledger = json.loads((tmp_path / wake.START_LEDGER).read_text())
    assert ledger[wake.PRESSURE_LAST_KEY] == 950.0
    assert ledger[wake.PRESSURE_HOLD_KEY] == 1400.0


def test_pressure_in_effect_fails_closed_on_an_unreadable_start_ledger(tmp_path):
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=600, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "GREEN", now=1000, source="test")
    (tmp_path / wake.START_LEDGER).write_text("{not json", encoding="utf-8")
    assert wake._pressure_in_effect(tmp_path, 1000) is True


def test_pressure_signal_gate_applies_to_path_triggered_starts(tmp_path, monkeypatch):
    signal_store.register(tmp_path, "host-load-headroom", max_age=300, subscribers=["health"])
    signal_store.observe(tmp_path, "host-load-headroom", "GREEN", now=1000, source="test")
    assert wake._load_pressure(tmp_path, 1000) is False
    signal_store.observe(tmp_path, "host-load-headroom", "RED", now=1000, source="test")
    assert wake._load_pressure(tmp_path, 1000) is True
    assert wake._load_pressure(tmp_path, 1000 + 301) is True  # stale fails closed


def test_resume_owed_respects_a_path_triggered_wake_start(tmp_path, monkeypatch):
    # DM 300352: a path-triggered start (debounce, 120 s) never reaches resume_owed's ledger, so a
    # resume at 150 s started a fourth unit inside 300 s. A wake records its own start in the shared
    # ledger, and resume_owed spaces against that record too.
    started = []
    monkeypatch.setattr(wake, "systemd_starter", started.append)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("R", (), {"reasons": ["owed"]})())
    wake.record_wake_start(tmp_path, "genome", now=120.0)   # what a path-triggered wake does on entry
    wake.resume_owed(tmp_path, ["genome"], now=150.0, clock=lambda: 150.0)   # 30 s after: must be skipped
    assert started == []
    t = 120.0 + wake.START_SPACING_SECONDS
    wake.resume_owed(tmp_path, ["genome"], now=t, clock=lambda: t)
    assert started == ["genome"]


def test_debounced_path_start_waits_for_the_shared_spacing_and_records_itself(tmp_path):
    # DM 300359: resume at 0 starts genome; a path trigger at 1 with a 120 s window used to start the
    # wake at 121, inside the 150 s spacing. The debounced start waits out the spacing against the
    # ledger and records its own start, so a resume right after it is skipped.
    wake.record_wake_start(tmp_path, "genome", now=0.0)
    clock = {"t": 1.0}
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        clock["t"] += seconds

    recorded = wake.debounced_start(tmp_path, "genome", 120, clock=lambda: clock["t"], sleep=sleep,
                                    starter=lambda role: True)
    assert slept == [120, 150.0 - (121.0 - 0.0)]  # window, then the rest of the 150 s spacing
    assert recorded == 150.0
    assert wake.read_json(tmp_path / wake.START_LEDGER)["genome"] == 150.0

    started = []
    import mishe_tauftauf.owed as owed
    import pytest
    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(wake, "systemd_starter", started.append)
        mp.setattr(owed, "check", lambda home, role, now: type("R", (), {"reasons": ["owed"]})())
        wake.resume_owed(tmp_path, ["genome"], now=200.0, clock=lambda: 200.0)   # 50 s after: skipped
    finally:
        mp.undo()
    assert started == []


def test_debounced_start_without_a_prior_start_only_waits_the_window(tmp_path):
    slept = []
    clock = {"t": 0.0}

    def sleep(seconds):
        slept.append(seconds)
        clock["t"] += seconds

    wake.debounced_start(tmp_path, "senses", 120, clock=lambda: clock["t"], sleep=sleep,
                         starter=lambda role: True)
    assert slept == [120]


def test_debounced_start_checks_and_records_in_one_ledger_step(tmp_path):
    # Review of 52b50ab5 (DM 300362): the debounce read the ledger, then a resume recorded the same role
    # before the debounce wrote its own record, so both started at 150. Here a resume records genome at
    # 150 while the debounce sleeps out the spacing: the debounce must re-check and wait for 300.
    wake.record_wake_start(tmp_path, "genome", now=0.0)
    clock = {"t": 1.0}
    slept, started = [], []

    def sleep(seconds):
        slept.append(seconds)
        clock["t"] += seconds
        if len(slept) == 2:                       # the spacing sleep: a competing resume records here
            wake.record_wake_start(tmp_path, "genome", now=clock["t"])

    recorded = wake.debounced_start(tmp_path, "genome", 0, clock=lambda: clock["t"], sleep=sleep,
                                    starter=lambda role: started.append(role) or True)
    assert recorded == 300.0
    assert started == ["genome"]                  # exactly one start from the debounce
    assert slept == [0, 149.0, 150.0]


def test_debounced_start_gives_up_when_a_peer_renews_the_spacing_past_the_bound(tmp_path):
    # 2026-12-11 06:50 and 11:20 pub debounces were killed at TimeoutStartSec=600 while the pub wake
    # ran 20 min: another path kept recording the role, renewing the 150 s spacing each retry. The
    # retry is bounded; past it the debounce defers to the next arm instead of failing the unit.
    wake.record_wake_start(tmp_path, "genome", now=0.0)
    clock = {"t": 1.0}
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        clock["t"] += seconds
        wake.record_wake_start(tmp_path, "genome", now=clock["t"])   # a peer renews it every arm

    recorded = wake.debounced_start(tmp_path, "genome", 0, clock=lambda: clock["t"], sleep=sleep,
                                    starter=lambda role: True)
    assert recorded is None
    assert sum(slept) <= wake.DEBOUNCE_SPACING_WAIT_SECONDS + wake.START_SPACING_SECONDS
    assert len(slept) < 10                       # bounded, not an unbounded renew loop


def test_debounced_start_records_no_earlier_than_the_request(tmp_path):
    # Review of 906a146e: a record taken before a slow starter let the real request land 148 s after the
    # recorded time. The record is read after systemd accepts, so it is never earlier than the request.
    started = []
    clock = {"t": 10.0}

    def starter(role):
        started.append((role, clock["t"]))
        clock["t"] += 2.0                          # the request takes 2 s to be accepted
        return True

    recorded = wake.debounced_start(tmp_path, "health", 0, clock=lambda: clock["t"], sleep=lambda s: None,
                                    starter=starter)
    assert started == [("health", 10.0)]
    assert recorded == 12.0
    assert wake.read_json(tmp_path / wake.START_LEDGER)["health"] == 12.0


def test_spacing_gap_between_real_requests_is_at_least_the_contract(tmp_path):
    # The guarantee: with the record taken after acceptance, two real request times are never closer
    # than START_SPACING_SECONDS, even when the starter is slow.
    requests = []
    clock = {"t": 0.0}

    def starter(role):
        requests.append(clock["t"])
        clock["t"] += 3.0                          # slow acceptance
        return True

    wake.debounced_start(tmp_path, "genome", 0, clock=lambda: clock["t"], sleep=lambda s: clock.__setitem__("t", clock["t"] + s),
                         starter=starter)
    clock["t"] = 10.0                              # a resume arrives soon after
    wake.debounced_start(tmp_path, "genome", 0, clock=lambda: clock["t"], sleep=lambda s: clock.__setitem__("t", clock["t"] + s),
                         starter=starter)
    assert len(requests) == 2
    assert requests[1] - requests[0] >= wake.START_SPACING_SECONDS


def test_accepted_start_survives_a_later_failure_in_the_same_pass(tmp_path, monkeypatch):
    # Review of 906a146e: the ledger was written only after the whole loop, so an exception after the
    # first accepted start dropped that start's evidence. The accepted record must persist anyway.
    from types import SimpleNamespace
    monkeypatch.setattr(wake.owed, "check", lambda home, role, now: SimpleNamespace(reasons=["inbox"]))

    def starter(role):
        if role == "senses":
            raise OSError("interrupted after the first acceptance")
        return True

    monkeypatch.setattr(wake, "systemd_starter", starter)
    import pytest
    with pytest.raises(OSError):
        wake.resume_owed(tmp_path, ["genome", "senses"], now=1000, clock=lambda: 1000)
    assert wake.read_json(tmp_path / wake.START_LEDGER)["genome"] == 1000


def test_debounced_start_refused_by_systemd_is_not_recorded_and_fails(tmp_path):
    wake.record_wake_start(tmp_path, "genome", now=0.0)   # prior start, spacing already passed
    import pytest
    with pytest.raises(RuntimeError, match="refused"):
        wake.debounced_start(tmp_path, "genome", 0, clock=lambda: 1000.0, sleep=lambda s: None,
                             starter=lambda role: False)
    assert wake.read_json(tmp_path / wake.START_LEDGER)["genome"] == 0.0   # refused start left no record


def test_resume_owed_refused_start_is_not_recorded_so_the_next_arm_retries(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(wake.owed, "check", lambda home, role, now: SimpleNamespace(reasons=["inbox"]))
    attempts = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: attempts.append(role) or False)
    assert wake.resume_owed(tmp_path, ["genome"], now=1000, clock=lambda: 1000) == ["genome"]
    assert attempts == ["genome"]
    assert "genome" not in wake.read_json(tmp_path / wake.START_LEDGER)   # refused: no spacing recorded
    # The next arm retries at once, because nothing was recorded for the refused start.
    monkeypatch.setattr(wake, "systemd_starter", lambda role: attempts.append(role) or True)
    wake.resume_owed(tmp_path, ["genome"], now=1001, clock=lambda: 1001)
    assert attempts == ["genome", "genome"]
    assert wake.read_json(tmp_path / wake.START_LEDGER)["genome"] == 1001


def test_systemd_starter_reports_refusal_as_false(monkeypatch):
    class Done:
        returncode = 1
        stderr = "Start request repeated too quickly."
    monkeypatch.setattr(wake.subprocess, "run", lambda *a, **k: Done())
    assert wake.systemd_starter("genome") is False
    Done.returncode = 0
    assert wake.systemd_starter("genome") is True


def test_systemd_starter_python_timeout_is_unresolved_not_an_exception(monkeypatch, capsys):
    # subprocess.run raises TimeoutExpired when the outer timeout ends the client but a
    # descendant still holds the output pipes. That must read unresolved (None), like the
    # -9/124/137 return codes, not escape and abort the caller's hold release.
    def expire(*a, **k):
        raise wake.subprocess.TimeoutExpired(cmd="timeout", timeout=65)
    monkeypatch.setattr(wake.subprocess, "run", expire)
    assert wake.systemd_starter("genome") is None
    assert "unresolved" in capsys.readouterr().err


def test_late_wake_record_never_moves_the_start_clock_back(tmp_path):
    # Review of e77d2c1a: a delayed record with an older `now` overwrote an accepted start at 200, so a
    # request at 250 was spaced only 50 s after it. The record only moves forward.
    wake.record_wake_start(tmp_path, "genome", now=200)
    wake.record_wake_start(tmp_path, "genome", now=100)
    assert wake.read_json(tmp_path / wake.START_LEDGER)["genome"] == 200


def test_exit_inside_a_later_starter_keeps_the_earlier_accepted_start(tmp_path, monkeypatch):
    # Review of e77d2c1a: os._exit in the second starter skipped the single final write, so the first
    # accepted start vanished. Each role now persists before the next role's request.
    from types import SimpleNamespace
    monkeypatch.setattr(wake.owed, "check", lambda home, role, now: SimpleNamespace(reasons=["inbox"]))

    def starter(role):
        if role == "senses":
            raise SystemExit(77)
        return True

    monkeypatch.setattr(wake, "systemd_starter", starter)
    import pytest
    with pytest.raises(SystemExit):
        wake.resume_owed(tmp_path, ["genome", "senses"], now=1000, clock=lambda: 1000)
    ledger = wake.read_json(tmp_path / wake.START_LEDGER)
    assert ledger["genome"] == 1000
    # write-ahead: the in-flight request is recorded before the starter runs, at request + spacing
    assert ledger["senses"] == 1000 + wake.START_WRITE_AHEAD_SECONDS


def test_child_exit_after_acceptance_keeps_the_next_start_spaced(tmp_path, monkeypatch):
    # Review of 20f172c7 (DM 300376): systemd accepted at t=1100, the child died before the post-accept
    # write, and a request at t=1150 went out 50 s after the real start. The write-ahead value covers the
    # whole acceptance window (bound + launch slack) plus spacing, so the next request waits for that record.
    from types import SimpleNamespace
    monkeypatch.setattr(wake.owed, "check", lambda home, role, now: SimpleNamespace(reasons=["inbox"]))

    def dies_after_accept(role):
        raise SystemExit(77)  # systemd accepted at t=1100; the process exits before the post-accept record

    monkeypatch.setattr(wake, "systemd_starter", dies_after_accept)
    import pytest
    with pytest.raises(SystemExit):
        wake.resume_owed(tmp_path, ["genome"], now=1000, clock=lambda: 1000)
    ledger = wake.read_json(tmp_path / wake.START_LEDGER)
    assert ledger["genome"] == 1000 + wake.START_WRITE_AHEAD_SECONDS
    # A request at 1150 (the reviewer's case) is refused as too early: the record is still ahead of it.
    requests = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: requests.append(role) or True)
    outcome = wake.resume_owed(tmp_path, ["genome"], now=1000, clock=lambda: 1150)
    assert outcome == ["genome"] and requests == []
    ledger = wake.read_json(tmp_path / wake.START_LEDGER)
    assert ledger["genome"] == 1000 + wake.START_WRITE_AHEAD_SECONDS  # spaced-out request not sent; record unchanged


def test_caller_death_during_acceptance_keeps_the_bound(tmp_path, monkeypatch):
    # Review of 5716e061 (DM 300379): the caller died while systemctl was still in flight, so the
    # subprocess timeout never applied and a second request at 1300 landed 10 s after a delayed
    # acceptance at 1290. The write-ahead record is request + 60 + 30 slack + 150 = 1240, so a request at 1300
    # waits; the earliest allowed request is 1390, past any acceptance (at most 1060 + 30 slack) plus 150.
    assert wake.START_WRITE_AHEAD_SECONDS == (wake.START_REQUEST_TIMEOUT_SECONDS + wake.START_LAUNCH_SLACK_SECONDS
                                              + wake.START_SPACING_SECONDS)
    from types import SimpleNamespace
    monkeypatch.setattr(wake.owed, "check", lambda home, role, now: SimpleNamespace(reasons=["inbox"]))

    def dies_while_in_flight(role):
        raise SystemExit(77)

    monkeypatch.setattr(wake, "systemd_starter", dies_while_in_flight)
    import pytest
    with pytest.raises(SystemExit):
        wake.resume_owed(tmp_path, ["genome"], now=1000, clock=lambda: 1000)
    requests = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: requests.append(role) or True)
    wake.resume_owed(tmp_path, ["genome"], now=1000, clock=lambda: 1300)
    assert requests == []  # 1300 is inside the spacing after the 1240 write-ahead record
    wake.resume_owed(tmp_path, ["genome"], now=1000, clock=lambda: 1390)
    assert requests == ["genome"]  # 1240 + 150: the earliest request allowed after the bound


def test_systemd_starter_argv_is_bounded_by_a_detached_timeout(monkeypatch):
    seen = {}
    class Done:
        returncode = 0
        stderr = ""
    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return Done()
    monkeypatch.setattr(wake.subprocess, "run", fake_run)
    assert wake.systemd_starter("genome") is True
    assert seen["argv"][:5] == ["timeout", "-s", "KILL", "60", "systemctl"]
    assert seen["argv"][-1] == "mishe-wake@genome.service"


def test_killed_start_request_is_unresolved_not_refused(tmp_path, monkeypatch, capsys):
    # timeout's exit 124/137 means the request was killed at its bound: acceptance is unknown. That is
    # not a refusal, so the spacing record stays at the post-request clock instead of being restored.
    class Killed:
        returncode = 137
        stderr = ""
    monkeypatch.setattr(wake.subprocess, "run", lambda *a, **k: Killed())
    assert wake.systemd_starter("genome") is None
    assert "unresolved" in capsys.readouterr().err


def test_exit_inside_a_debounced_starter_still_leaves_the_record(tmp_path):
    import pytest
    def starter(role):
        raise SystemExit(77)
    with pytest.raises(SystemExit):
        wake.debounced_start(tmp_path, "genome", 0, clock=lambda: 1000, sleep=lambda s: None, starter=starter)
    assert wake.read_json(tmp_path / wake.START_LEDGER)["genome"] == 1000 + wake.START_WRITE_AHEAD_SECONDS


def test_refused_start_restores_the_previous_record(tmp_path):
    wake._ledger_update(tmp_path, lambda ledger: ledger.__setitem__("genome", 0.0))
    import pytest
    with pytest.raises(RuntimeError):
        wake.debounced_start(tmp_path, "genome", 0, clock=lambda: 1000, sleep=lambda s: None,
                             starter=lambda role: False)
    assert wake.read_json(tmp_path / wake.START_LEDGER)["genome"] == 0.0


def test_signal_killed_start_request_is_unresolved_not_refused(tmp_path, monkeypatch, capsys):
    # Field review of 22f51b67 (DM 300385): `timeout -s KILL` also signals its own process group, so the
    # caller sees returncode -9, not 124/137. That must be unresolved, or the write-ahead record is restored.
    class SignalKilled:
        returncode = -9
        stderr = ""
    monkeypatch.setattr(wake.subprocess, "run", lambda *a, **k: SignalKilled())
    assert wake.systemd_starter("genome") is None
    assert "unresolved" in capsys.readouterr().err


def test_write_ahead_round_trips_exactly_at_epoch_scale():
    # Non-author review of fe121fe8e (senses, DM 310447): request_at is recovered as value - AHEAD.
    # That is exact only while AHEAD is an integer or binary fraction, so the float round trip is
    # lossless at epoch scale. A non-dyadic value (e.g. 240.1) could miss the node's own record by one ulp.
    assert float(wake.START_WRITE_AHEAD_SECONDS).is_integer()
    for request in (1.8e9, 1.8e9 + 0.1, 1786000000.123456, 1.9e9 + 7.3, 1.8e9 + 1 / 3):
        value = request + wake.START_WRITE_AHEAD_SECONDS
        assert value - wake.START_WRITE_AHEAD_SECONDS == request


def test_unresolved_start_keeps_the_forward_write_ahead_record(tmp_path):
    # Field review of 9f1c9c1e: an unresolved request (timeout or signal, None) at 1001 replaced its
    # write-ahead record with 1001, so a request at 1151 was allowed while acceptance could still land
    # after the client died. The record must stay at request + START_WRITE_AHEAD_SECONDS.
    ledger = {}
    result = wake._start_once(tmp_path, ledger, "genome", lambda role: None, lambda: 1000.0)
    assert result == ("start", 1000.0 + wake.START_WRITE_AHEAD_SECONDS)
    assert ledger["genome"] == 1000.0 + wake.START_WRITE_AHEAD_SECONDS
    assert wake.read_json(tmp_path / wake.START_LEDGER)["genome"] == 1000.0 + wake.START_WRITE_AHEAD_SECONDS
    # A second request inside the spacing of that record waits instead of starting.
    kind, left = wake._start_once(tmp_path, ledger, "genome", lambda role: True, lambda: 1151.0)
    assert kind == "wait" and left > 0


def test_run_wake_successor_start_goes_through_the_ledger(tmp_path):
    # Review of 8799918d: run_wake's successor start called the raw starter, so it neither spaced
    # against nor recorded in the shared ledger. The successor must be recorded, and a second
    # successor start inside the spacing must not be sent.
    calls = []
    wake._ledger_update(tmp_path, lambda ledger: ledger.update({"other": 1.0}))
    assert wake._ledger_start(tmp_path, "genome", lambda role: calls.append(role) or True) == "start"
    assert wake._ledger_start(tmp_path, "genome", lambda role: calls.append(role) or True) == "wait"
    assert calls == ["genome"]
    assert wake._ledger_update(tmp_path, None)["genome"] > 0


def test_the_starter_names_the_sites_own_wake_unit(tmp_path, monkeypatch):
    # A constant mishe-wake@ made a sibling fork of the runtime start OUR wakes
    # (doctor RED 2026-12-12). The site comes from the binding the units export.
    seen = {}

    class Done:
        returncode = 0
        stderr = ""

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return Done()

    monkeypatch.setattr(wake.subprocess, "run", fake_run)
    (tmp_path / "plant.json").write_text('{"prefix": "tgft"}', encoding="utf-8")
    monkeypatch.setenv("MISHE_SEED_HOME", str(tmp_path))
    assert wake.systemd_starter("health") is True
    assert seen["argv"][-1] == "tgft-wake@health.service"


def test_skipped_start_is_replayed_after_admission_clears(tmp_path, monkeypatch):
    # A wake triggered by an inbox/signal edge that skipped at delivery admission must be
    # started again when admission clears, even when owed.check has no reasons left.
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("S", (), {"reasons": []})())
    wake.record_wake_unserved(tmp_path, "rust-plan", now=1000.0)
    wake.record_wake_unserved(tmp_path, "rust-plan", now=1060.0)  # dedupe: latest timestamp only
    assert json.loads((tmp_path / wake.REPLAY_LEDGER).read_text()) == {"rust-plan": 1060.0}
    assert wake.pending_replays(tmp_path) == {"rust-plan"}
    resumed = wake.resume_owed(tmp_path, ["rust-plan"], now=1100, clock=lambda: 1100)
    assert resumed == ["rust-plan"] and started == ["rust-plan"]
    # Spacing still applies to the replayed start.
    wake.resume_owed(tmp_path, ["rust-plan"], now=1110, clock=lambda: 1110)
    assert started == ["rust-plan"]


def test_pending_replays_start_spaced_not_burst(tmp_path, monkeypatch):
    # Replays go through the same ledger as owed starts: under host pressure only one role
    # starts per PRESSURE_START_SPACING_SECONDS, and the others stay pending for later passes.
    signal_store.register(tmp_path, "plant-cpu-throttle", max_age=600, subscribers=["health"])
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=1000, source="test")
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("S", (), {"reasons": []})())
    for role in ("a", "b", "c"):
        wake.record_wake_unserved(tmp_path, role, now=1000.0)
    wake.resume_owed(tmp_path, ["a", "b", "c"], now=1000, clock=lambda: 1000)
    assert started == ["a"]
    wake.clear_wake_pending_replay(tmp_path, "a", up_to=1000)
    wake.resume_owed(tmp_path, ["a", "b", "c"], now=1010, clock=lambda: 1010)
    assert started == ["a"]
    t = 1000 + wake.PRESSURE_START_SPACING_SECONDS
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=t, source="test")
    wake.resume_owed(tmp_path, ["a", "b", "c"], now=t, clock=lambda: t)
    assert started == ["a", "b"]
    wake.clear_wake_pending_replay(tmp_path, "b", up_to=t)
    t2 = t + wake.PRESSURE_START_SPACING_SECONDS
    signal_store.observe(tmp_path, "plant-cpu-throttle", "RED", now=t2, source="test")
    wake.resume_owed(tmp_path, ["a", "b", "c"], now=t2, clock=lambda: t2)
    assert started == ["a", "b", "c"]


def test_pending_replay_clear_respects_newer_skip(tmp_path):
    wake.record_wake_unserved(tmp_path, "genome", now=200.0)
    wake.clear_wake_pending_replay(tmp_path, "genome", up_to=100.0)
    assert json.loads((tmp_path / wake.REPLAY_LEDGER).read_text()) == {"genome": 200.0}
    wake.clear_wake_pending_replay(tmp_path, "genome", up_to=200.0)
    assert json.loads((tmp_path / wake.REPLAY_LEDGER).read_text()) == {}


def test_no_start_is_requested_while_a_hold_fences_the_wake_units(tmp_path, monkeypatch):
    # 2026-12-22: the wake units carry ConditionPathExists=!hold, so a start requested under a
    # promotion hold is condition-skipped without running anything, yet the start ledger
    # records it: 68 skips in 80 min across two holds, each burning the role's spacing and the
    # host start budget, and a pending replay (rust-plan/system1, 41 min) never ran.
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    monkeypatch.setattr(owed, "check", lambda home, role, now: type("S", (), {"reasons": ["owed"]})())
    wake.record_wake_unserved(tmp_path, "rust-plan", now=1000.0)
    (tmp_path / "hold").write_text("promotion: short activation hold; wakes resume automatically\n"
                                   f"pid={__import__('os').getpid()} started=1000\n")
    wake.resume_owed(tmp_path, ["rust-plan", "genome"], now=2000, clock=lambda: 2000)
    assert started == []
    assert wake.pending_replays(tmp_path) == {"rust-plan"}    # the replay is kept, not re-stamped
    assert not (tmp_path / wake.START_LEDGER).exists()      # no spacing or start budget spent
    # Released: the same arm starts the replay first, then the owed role.
    (tmp_path / "hold").unlink()
    wake.resume_owed(tmp_path, ["genome", "rust-plan"], now=2100, clock=lambda: 2100)
    assert started == ["rust-plan", "genome"]   # replay first, then the owed role
    assert wake.pending_replays(tmp_path) == {"rust-plan"}   # cleared only by the wake that runs it

def test_debounced_start_requests_nothing_while_held(tmp_path):
    # The path-triggered start must not spend its spacing and the host start budget on a
    # start the wake unit's ConditionPathExists will skip; the trigger is retried after release.
    started, slept = [], []
    (tmp_path / "hold").write_text("promotion: short activation hold; wakes resume automatically\n")
    assert wake.debounced_start(tmp_path, "senses", 120, sleep=slept.append,
                               starter=lambda role: started.append(role) or True) is None
    assert (started, slept) == ([], [120])
    assert not (tmp_path / wake.START_LEDGER).exists()



def test_starter_uses_the_callers_site_prefix_not_the_ambient_env(tmp_path, monkeypatch):
    from types import SimpleNamespace
    home = tmp_path / "gk"
    home.mkdir()
    (home / "plant.json").write_text('{"prefix": "gk"}', encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / "plant.json").write_text('{"prefix": "mishe"}', encoding="utf-8")
    monkeypatch.setenv("MISHE_SEED_HOME", str(other))
    seen = []

    class Done:
        returncode = 0
        stderr = ""

    monkeypatch.setattr(wake.subprocess, "run",
                        lambda argv, **kw: seen.append(argv) or Done())
    monkeypatch.setattr(owed, "check", lambda h, r, now: SimpleNamespace(reasons=["owed"]))
    wake.resume_owed(home, ["oracle"], now=1000, clock=lambda: 1000)
    assert seen[-1][-1] == "gk-wake@oracle.service"


def test_run_wake_blocks_an_undeclared_role_before_writing_ledgers(tmp_path):
    result = wake.run_wake(tmp_path, "oracle", roles=["genome"], engine=None, now=1000,
                           starter=None)
    assert result.outcome == "blocked"
    assert not (tmp_path / wake.START_LEDGER).exists()
    assert not (tmp_path / wake.REPLAY_LEDGER).exists()


def test_starter_for_supports_one_argument_replacement_and_registry_prefix(tmp_path, monkeypatch):
    from types import SimpleNamespace
    home = tmp_path / "legacy"
    home.mkdir()
    monkeypatch.setenv("MISHE_SEED_HOME", str(tmp_path))
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    wake.starter_for(home)("oracle")
    assert started == ["oracle"]

    # Registry-only site (no plant.json): wake_prefix must consult the live unit dir.
    unit_dir = tmp_path / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    import pathlib
    from mishe_tauftauf import plant_lock
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(plant_lock, "registry", lambda _dir: {"gk": {"home": str(home)}})
    assert wake.wake_prefix(home) == "gk"


def test_due_command_passes_home_bound_starter(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from mishe_tauftauf import arm, runtime_cli
    home = tmp_path / "gk"
    home.mkdir()
    (home / "plant.json").write_text('{"prefix": "gk"}', encoding="utf-8")
    captured = {}

    def fake_due(h, *, now, scheduler, roles=(), starter=None):
        captured["starter"] = starter
        return []

    monkeypatch.setattr(arm, "due", fake_due)
    monkeypatch.setattr(runtime_cli.time, "time", lambda: 1000)
    assert runtime_cli.run(SimpleNamespace(home=home, command="due")) == 0
    started = []
    monkeypatch.setattr(wake, "systemd_starter", lambda role: started.append(role) or True)
    captured["starter"]("oracle")
    assert started == ["oracle"]


def test_interactive_debounce_skips_start_while_live_wake_is_active(tmp_path):
    # 2026-12-20 18:30-20:02Z: room calls every ~75 s started the 5 s speaker debounce 4 times in
    # 5 min and tripped the host's 3-per-5-min start limit. While the live speaker wake runs, its
    # RPC session delivers new mail itself, so the debounce must not issue a no-op start/record.
    clock = {"t": 0.0}
    slept = []
    started = []

    def sleep(seconds):
        slept.append(seconds)
        clock["t"] += seconds

    recorded = wake.debounced_start(tmp_path, "speaker", 5, clock=lambda: clock["t"], sleep=sleep,
                                    starter=lambda role: started.append(role) or True,
                                    wake_active=lambda role: True)
    assert recorded is None
    assert started == []
    assert slept == [5]
    assert wake.read_json(tmp_path / wake.START_LEDGER) is None


def test_interactive_debounce_starts_when_no_wake_is_active(tmp_path):
    clock = {"t": 0.0}
    started = []
    recorded = wake.debounced_start(tmp_path, "speaker", 5,
                                    clock=lambda: clock["t"],
                                    sleep=lambda seconds: clock.__setitem__("t", clock["t"] + seconds),
                                    starter=lambda role: started.append(role) or True,
                                    wake_active=lambda role: False)
    assert started == ["speaker"]
    assert recorded == 5.0

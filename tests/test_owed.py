import pytest

from mishe_tauftauf import intentions, owed, signal_store as store, yielding
from mishe_tauftauf.state_files import write_json


@pytest.fixture(autouse=True)
def open_budget(request, tmp_path):
    """Signal wakes pass the budget gate, so most tests start with the budget GREEN.

    A test that needs the gate closed (UNKNOWN at start) is marked ``closed_budget``.
    """
    if request.node.get_closest_marker("no_budget_signal") is not None:
        return
    store.register(tmp_path, "budget", max_age=10 ** 9, subscribers=[])
    if request.node.get_closest_marker("closed_budget") is None:
        store.observe(tmp_path, "budget", "GREEN", now=0.0, source="t")


@pytest.fixture
def home(tmp_path):
    store.register(tmp_path, "ci", max_age=60, subscribers=["genome"])
    store.register(tmp_path, "budget", max_age=10 ** 9, subscribers=[])
    return tmp_path


@pytest.mark.closed_budget
def test_signal_wake_held_unless_budget_green_or_free_route(home):
    """gbt 2026-01-02: signal:acceptance woke four paid roles while budget-opencode-go was UNKNOWN."""
    store.observe(home, "ci", "RED", now=100.0, source="t")
    held = owed.check(home, "genome", now=100.0)
    assert held.reasons == [] and held.held == ["signal:ci"]
    assert held.held_by["signal:ci"] == "budget is UNKNOWN; no free route has a slot"
    owed.advance(home, "genome", held, now=100.0)
    store.observe(home, "budget", "GREEN", now=101.0, source="t")
    assert owed.check(home, "genome", now=101.0).reasons == ["signal:ci"]


@pytest.mark.no_budget_signal
def test_signal_wake_held_when_no_budget_signal_is_registered(tmp_path):
    """No budget signal exists at all: the fixture default must not be the only thing that opens the gate.

    Same state that caused the rate limits (four roles whose budget source was unknown).
    """
    store.register(tmp_path, "ci", max_age=60, subscribers=["genome"])
    store.observe(tmp_path, "ci", "RED", now=100.0, source="t")
    held = owed.check(tmp_path, "genome", now=100.0)
    assert held.reasons == [] and held.held == ["signal:ci"]
    assert held.held_by["signal:ci"].startswith("budget")
    owed.advance(tmp_path, "genome", held, now=100.0)
    assert owed.check(tmp_path, "genome", now=101.0).reasons == []


@pytest.mark.closed_budget
def test_change_signal_green_edge_is_held_while_budget_closed(home):
    """A change-signal GREEN edge is not actionable, yet it still owes a wake and spends the gate.

    genome non-author review 2026-01-02: a fresh GREEN edge or a RED->GREEN recovery woke
    the role while the budget was UNKNOWN because the gate was nested under ``actionable``.
    """
    store.observe(home, "ci", "GREEN", now=100.0, source="t")
    held = owed.check(home, "genome", now=100.0)
    assert held.reasons == [] and held.held == ["signal:ci"]
    owed.advance(home, "genome", held, now=100.0)
    store.observe(home, "budget", "GREEN", now=101.0, source="t")
    assert owed.check(home, "genome", now=101.0).reasons == ["signal:ci"]


@pytest.mark.closed_budget
def test_held_green_edge_is_reoffered_when_budget_clears_before_advance(home):
    """Budget clears between the held check and the cursor advance: the held edge still owes a wake.

    _settled_signal_revs must not absorb a held edge as a mid-wake recovery, or the
    green-history cover would move the cursor past it and drop the wake for good.
    """
    store.observe(home, "ci", "GREEN", now=100.0, source="t")
    held = owed.check(home, "genome", now=100.0)
    assert held.held == ["signal:ci"]
    store.observe(home, "budget", "GREEN", now=100.5, source="t")
    owed.advance(home, "genome", held, now=101.0)
    assert owed.check(home, "genome", now=101.0).reasons == ["signal:ci"]


def test_budget_signal_itself_wakes_without_the_gate(tmp_path):
    """A budget resolver must be able to wake on the budget it owns, even while the budget is closed."""
    store.register(tmp_path, "budget", max_age=10 ** 9, subscribers=["steward"])
    store.observe(tmp_path, "budget", "RED", now=100.0, source="t")
    assert owed.check(tmp_path, "steward", now=100.0).reasons == ["signal:budget"]


def test_nothing_owed_when_nothing_happened(home):
    assert owed.check(home, "genome", now=100.0).reasons == []


def test_inbox_touch_makes_role_owed_until_cursor_advances(home):
    owed.touch_inbox(home, "genome")
    snap = owed.check(home, "genome", now=100.0)
    assert snap.reasons == ["inbox"]
    owed.advance(home, "genome", snap)
    assert owed.check(home, "genome", now=101.0).reasons == []


def test_inbox_arriving_during_a_wake_stays_owed(home):
    owed.touch_inbox(home, "genome")
    snap = owed.check(home, "genome", now=100.0)
    owed.touch_inbox(home, "genome")           # lands mid-wake
    owed.advance(home, "genome", snap)
    assert owed.check(home, "genome", now=101.0).reasons == ["inbox"]


def test_signal_edge_owes_subscriber_only(home):
    store.observe(home, "ci", "RED", now=100.0, source="t")
    assert owed.check(home, "genome", now=100.0).reasons == ["signal:ci"]
    assert owed.check(home, "docs", now=100.0).reasons == []


def test_state_wake_signal_ignores_a_reading_drift_but_wakes_on_unknown(tmp_path):
    """A signal whose value is a drifting reading must not wake its resolver on every sample.

    footprint rewrites every ~3 min with new memory numbers; waking health on each is a storm. It
    wakes only when the reading is not OK (silence, expiry or a failed read).
    """
    store.register(tmp_path, "footprint", max_age=600, subscribers=["health"], wake_on="state")
    store.observe(tmp_path, "footprint", "anon=1.00GiB charged=2.00GiB psi_avg10=0.00", now=100.0, source="t")
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=100.0))
    store.observe(tmp_path, "footprint", "anon=1.02GiB charged=2.00GiB psi_avg10=0.00", now=101.0, source="t")
    assert owed.check(tmp_path, "health", now=101.0).reasons == []
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=101.0))
    store.expire(tmp_path, now=800.0)
    assert owed.check(tmp_path, "health", now=800.0).reasons == ["signal:footprint"]


def test_state_wake_signal_owes_on_a_fresh_red_verdict(tmp_path):
    """signal-coverage (DM #304212): a fresh RED is observation state OK, yet its resolver must wake."""
    store.register(tmp_path, "coverage", max_age=600, subscribers=["steward"], wake_on="state")
    store.observe(tmp_path, "coverage", "GREEN", now=100.0, source="t")
    owed.advance(tmp_path, "steward", owed.check(tmp_path, "steward", now=100.0))
    store.observe(tmp_path, "coverage", "RED: ignored: network-device-reach lapsed", now=101.0, source="t")
    assert owed.check(tmp_path, "steward", now=101.0).reasons == ["signal:coverage"]


def test_change_wake_signal_still_owes_on_a_value_change(tmp_path):
    """The default is unchanged: a state-valued signal wakes its resolver on any value change."""
    store.register(tmp_path, "ci", max_age=60, subscribers=["genome"])
    store.observe(tmp_path, "ci", "GREEN", now=100.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=100.0))
    store.observe(tmp_path, "ci", "RED", now=101.0, source="t")
    assert owed.check(tmp_path, "genome", now=101.0).reasons == ["signal:ci"]


def test_note_wake_signal_records_verdict_flips_without_waking(tmp_path):
    """A wake_on=note watch (root-fs-band) records GREEN/RED without waking; a failed read still wakes."""
    store.register(tmp_path, "band", max_age=600, subscribers=["health"], wake_on="note")
    store.observe(tmp_path, "band", "GREEN", now=100.0, source="t")
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=100.0), now=100.0)
    store.observe(tmp_path, "band", "RED", now=200.0, source="t")
    assert owed.check(tmp_path, "health", now=200.0).reasons == []
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=200.0), now=200.0)
    store.observe(tmp_path, "band", "GREEN", now=300.0, source="t")
    assert owed.check(tmp_path, "health", now=300.0).reasons == []
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=300.0), now=300.0)
    store.expire(tmp_path, now=1000.0)
    assert owed.check(tmp_path, "health", now=1000.0).reasons == ["signal:band"]


def test_register_refuses_an_unknown_wake_on(home):
    with pytest.raises(ValueError):
        store.register(home, "x", max_age=10, subscribers=[], wake_on="sometimes")


def test_seen_refresh_does_not_owe(home):
    store.observe(home, "ci", "GREEN", now=100.0, source="t")
    owed.advance(home, "genome", owed.check(home, "genome", now=100.0))
    store.observe(home, "ci", "GREEN", now=130.0, source="t")
    assert owed.check(home, "genome", now=131.0).reasons == []


def test_expiry_owes_subscriber(home):
    store.observe(home, "ci", "GREEN", now=100.0, source="t")
    owed.advance(home, "genome", owed.check(home, "genome", now=100.0))
    store.expire(home, now=200.0)
    assert owed.check(home, "genome", now=200.0).reasons == ["signal:ci"]


def test_due_intention_owes_and_is_consumed_on_advance(home):
    intentions.add(home, "genome", "look", note="check ci", due=150.0)
    assert owed.check(home, "genome", now=100.0).reasons == []
    snap = owed.check(home, "genome", now=151.0)
    assert snap.reasons == ["intention:look"]
    owed.advance(home, "genome", snap)
    assert intentions.list_(home, "genome") == []


def test_due_reoffer_for_a_recovered_signal_is_retired_without_a_wake(tmp_path):
    # The 2026-12-19 12:14Z steward reoffer-signal-coverage came due while the signal was
    # RED, then the signal turned GREEN before the queued wake started. A reoffer is a
    # level check: once the signal reads clear, the pending intention is residue.
    store.register(tmp_path, "coverage", max_age=600, subscribers=["steward"], reoffer=3600,
                   wake_on="state")
    store.observe(tmp_path, "coverage", "RED", now=100.0, source="t")
    intentions.add(tmp_path, "steward", "reoffer-coverage", note="still red", due=150.0)
    store.observe(tmp_path, "coverage", "GREEN", now=140.0, source="t")
    snap = owed.check(tmp_path, "steward", now=151.0)
    assert snap.reasons == []
    assert [i["id"] for i in intentions.list_(tmp_path, "steward")] == []


def test_due_reoffer_stays_owed_while_the_signal_is_red_or_stale(tmp_path):
    store.register(tmp_path, "coverage", max_age=600, subscribers=["steward"], reoffer=3600,
                   wake_on="state")
    store.observe(tmp_path, "coverage", "RED", now=100.0, source="t")
    intentions.add(tmp_path, "steward", "reoffer-coverage", note="still red", due=150.0)
    snap = owed.check(tmp_path, "steward", now=151.0)
    assert "intention:reoffer-coverage" in snap.reasons
    assert "reoffer-coverage" in [i["id"] for i in intentions.list_(tmp_path, "steward")]
    # A stale or unreadable sample is not recovery either.
    store.observe(tmp_path, "coverage", "GREEN", now=140.0, source="t")
    stale = owed.check(tmp_path, "steward", now=900.0)
    assert "intention:reoffer-coverage" in stale.reasons
    assert "reoffer-coverage" in [i["id"] for i in intentions.list_(tmp_path, "steward")]


def test_read_only_reoffer_check_does_not_delete_the_intention(tmp_path):
    store.register(tmp_path, "coverage", max_age=600, subscribers=["steward"], reoffer=3600,
                   wake_on="state")
    store.observe(tmp_path, "coverage", "GREEN", now=100.0, source="t")
    intentions.add(tmp_path, "steward", "reoffer-coverage", note="still red", due=150.0)
    snap = owed.check(tmp_path, "steward", now=151.0, prune=False)
    assert snap.reasons == []
    assert "reoffer-coverage" in [i["id"] for i in intentions.list_(tmp_path, "steward")]


def test_future_intention_survives_advance(home):
    intentions.add(home, "genome", "later", note="n", due=500.0)
    intentions.add(home, "genome", "now", note="n", due=10.0)
    owed.advance(home, "genome", owed.check(home, "genome", now=100.0))
    assert [i["id"] for i in intentions.list_(home, "genome")] == ["later"]


def test_when_condition_on_signal_value(home):
    intentions.add(home, "genome", "red", note="n", when={"signal": "ci", "equals": "RED"})
    store.observe(home, "ci", "GREEN", now=100.0, source="t")
    assert "intention:red" not in owed.check(home, "genome", now=100.0).reasons
    store.observe(home, "ci", "RED", now=101.0, source="t")
    assert "intention:red" in owed.check(home, "genome", now=101.0).reasons


@pytest.mark.closed_budget
def test_spontaneous_intention_held_unless_budget_green(home):
    intentions.add(home, "genome", "idle", note="n", due=10.0, spontaneous=True)
    held = owed.check(home, "genome", now=100.0)           # budget signal absent = UNKNOWN
    assert held.reasons == [] and held.held == ["intention:idle"]
    # A hold names the gate's reading: an unobserved signal is UNKNOWN, never read as a spent window.
    assert held.held_by["intention:idle"] == "budget is UNKNOWN; no free route has a slot"
    store.observe(home, "budget", "RED", now=100.0, source="t")
    red = owed.check(home, "genome", now=100.0)
    assert red.reasons == [] and red.held_by["intention:idle"] == "budget is OK RED; no free route has a slot"
    store.observe(home, "budget", "GREEN", now=101.0, source="t")
    assert owed.check(home, "genome", now=101.0).reasons == ["intention:idle"]


def test_held_by_survives_the_snapshot_round_trip(home):
    intentions.add(home, "genome", "idle", note="n", due=10.0, spontaneous=True)
    snap = owed.check(home, "genome", now=100.0)
    assert owed.Snapshot.from_json(snap.to_json()) == snap


def test_external_trigger_is_not_gated_by_budget(home):
    owed.touch_inbox(home, "genome")
    assert owed.check(home, "genome", now=100.0).reasons == ["inbox"]


def test_role_uses_its_configured_budget_without_changing_aggregate(home):
    from mishe_tauftauf.state_files import write_json
    write_json(home / "engines/genome.json", dict(engine="claude", budget_signal="budget-claude"))
    store.register(home, "budget-claude", max_age=60, subscribers=[])
    store.observe(home, "budget", "RED", now=100, source="codex-forecast")
    store.observe(home, "budget-claude", "GREEN", now=100, source="claude-forecast")
    intentions.add(home, "genome", "idle", note="n", due=10, spontaneous=True)
    intentions.add(home, "docs", "idle", note="n", due=10, spontaneous=True)
    assert owed.check(home, "genome", now=100).reasons == ["intention:idle"]
    assert owed.check(home, "docs", now=100).held == ["intention:idle"]
    assert store.read(home, "budget", now=100).value == "RED"


@pytest.mark.parametrize("condition", ["missing", "stale", "red", "broken-config"])
def test_configured_budget_uncertainty_never_falls_back_to_green_aggregate(home, condition):
    from mishe_tauftauf.state_files import write_json
    path = home / "engines/genome.json"
    write_json(path, dict(engine="claude", budget_signal="budget-claude"))
    store.observe(home, "budget", "GREEN", now=100, source="aggregate")
    if condition != "missing":
        store.register(home, "budget-claude", max_age=60, subscribers=[])
        store.observe(home, "budget-claude", "RED" if condition == "red" else "GREEN", now=0 if condition == "stale" else 100, source="claude")
    if condition == "broken-config": path.write_text("{broken")
    intentions.add(home, "genome", "idle", note="n", due=10, spontaneous=True)
    assert owed.check(home, "genome", now=100).held == ["intention:idle"]


def test_corrupt_cursor_is_not_treated_as_nothing_owed(home):
    (home / "cursors").mkdir()
    (home / "cursors" / "genome.json").write_text("{oops")
    assert owed.check(home, "genome", now=1.0).reasons == ["cursor-unreadable"]


def _ids(home):
    return sorted(i["id"] for i in intentions.list_(home, "genome"))


def test_signal_fires_first_retires_the_paired_fallback(home):
    intentions.add(home, "genome", "again", note="n", due=500.0, pair="wake-1")
    intentions.add(home, "genome", "when-ci", note="n", when={"signal": "ci", "equals": "RED"}, pair="wake-1")
    store.observe(home, "ci", "RED", now=100.0, source="t")
    snap = owed.check(home, "genome", now=100.0)
    assert "intention:when-ci" in snap.reasons
    owed.advance(home, "genome", snap)
    assert _ids(home) == []


def test_fallback_fires_first_retires_the_paired_signal(home):
    intentions.add(home, "genome", "again", note="n", due=50.0, pair="wake-1")
    intentions.add(home, "genome", "when-ci", note="n", when={"signal": "ci", "equals": "RED"}, pair="wake-1")
    snap = owed.check(home, "genome", now=60.0)
    assert snap.reasons == ["intention:again"]
    owed.advance(home, "genome", snap)
    assert _ids(home) == []


def test_pairs_from_different_yields_do_not_interfere(home):
    intentions.add(home, "genome", "again", note="n", due=50.0, pair="wake-1")
    intentions.add(home, "genome", "when-ci", note="n", when={"signal": "ci", "equals": "RED"}, pair="wake-2")
    owed.advance(home, "genome", owed.check(home, "genome", now=60.0))
    assert _ids(home) == ["when-ci"]


def test_unpaired_intentions_are_unchanged(home):
    intentions.add(home, "genome", "again", note="n", due=50.0)
    intentions.add(home, "genome", "when-ci", note="n", when={"signal": "ci", "equals": "RED"})
    owed.advance(home, "genome", owed.check(home, "genome", now=60.0))
    assert _ids(home) == ["when-ci"]


def test_settle_pairs_fallback_and_signal_of_one_yield(tmp_path):
    from mishe_tauftauf import yielding
    from mishe_tauftauf.state_files import write_json
    store.register(tmp_path, "ci", max_age=600, subscribers=["genome"])
    store.observe(tmp_path, "ci", "GREEN", now=100.0, source="t")
    write_json(yielding.snapshot_path(tmp_path, "wake-9"),
               {"role": "genome", "snapshot": owed.check(tmp_path, "genome", now=100.0).to_json()})
    yielding.settle(tmp_path, "genome", "wake-9", text="wall", result="changed", now=100.0,
                    again=500.0, when={"signal": "ci", "equals": "RED"},
                    wall_writer=lambda home, role, text: None)
    pairs = {i["id"]: i.get("pair") for i in intentions.list_(tmp_path, "genome")}
    assert pairs["again"] == "wake-9" and pairs["when-ci"] == "wake-9"
    store.observe(tmp_path, "ci", "RED", now=101.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=101.0))
    assert "when-ci" not in _ids(tmp_path) and "again" not in _ids(tmp_path)


def test_settle_warns_when_the_awaited_signal_is_not_registered(tmp_path):
    from mishe_tauftauf import yielding
    from mishe_tauftauf.state_files import write_json
    write_json(yielding.snapshot_path(tmp_path, "wake-10"),
               {"role": "genome", "snapshot": owed.check(tmp_path, "genome", now=100.0).to_json()})
    msg = yielding.settle(tmp_path, "genome", "wake-10", text="wall", result="changed", now=100.0,
                          when={"signal": "no-such", "equals": "RED"}, wall_writer=lambda h, r, t: None)
    assert "WARNING" in msg and "no-such" in msg


def test_settle_warns_when_the_awaited_value_already_holds(tmp_path):
    """``is_met`` is level, so a ``--when`` whose value already holds is no wait: it makes the role owed at
    once and retires its paired ``--again``. The yield names that instead of leaving a silent immediate fire."""
    from mishe_tauftauf import yielding
    from mishe_tauftauf.state_files import write_json
    store.register(tmp_path, "ci", max_age=600, subscribers=["genome"])
    store.observe(tmp_path, "ci", "GREEN", now=100.0, source="t")
    for key, equals in (("wake-11a", "GREEN"), ("wake-11b", "RED")):
        write_json(yielding.snapshot_path(tmp_path, key),
                   {"role": "genome", "snapshot": owed.check(tmp_path, "genome", now=100.0).to_json()})
        msg = yielding.settle(tmp_path, "genome", key, text="wall", result="changed", now=100.0,
                              when={"signal": "ci", "equals": equals}, wall_writer=lambda h, r, t: None)
        assert ("already reads its awaited value" in msg) is (equals == "GREEN"), msg


def test_settle_when_without_again_sets_a_paired_deadline(tmp_path):
    from mishe_tauftauf import yielding
    from mishe_tauftauf.state_files import write_json
    store.register(tmp_path, "ci", max_age=600, subscribers=["genome"])
    store.observe(tmp_path, "ci", "GREEN", now=100.0, source="t")
    write_json(yielding.snapshot_path(tmp_path, "wake-11"),
               {"role": "genome", "snapshot": owed.check(tmp_path, "genome", now=100.0).to_json()})
    msg = yielding.settle(tmp_path, "genome", "wake-11", text="wall", result="changed", now=100.0,
                          when={"signal": "ci", "equals": "RED"}, wall_writer=lambda h, r, t: None)
    pairs = {i["id"]: i.get("pair") for i in intentions.list_(tmp_path, "genome")}
    assert pairs["again"] == "wake-11" and pairs["when-ci"] == "wake-11"
    assert "deadline was set" in msg


def _free_budget(home, now, age=0, **changes):
    row = dict(free=True, in_routes=True, verdict="FREE", observed_at=now - age)
    row.update(changes)
    model = "opencode-go/hy4-flash-free"
    write_json(home / "engine" / "budget.json",
               dict(schema=1, produced_at=now, accounts={}, free_models={f"omp:{model}:-": row}))
    write_json(home / "engine" / "routes.json", {
        "version": 1, "env": {"OPENCODE_API_KEY": "test"},
        "roles": {"genome": [{"engine": "omp", "model": model, "free": True}]},
    })


def test_live_free_route_admits_spontaneous_work_despite_red_budget(home):
    # Claude's exhausted window holds the budget signal, but hy4-flash has no window to hold.
    store.observe(home, "budget", "RED", now=100, source="t")
    _free_budget(home, 100)
    intentions.add(home, "genome", "idle", note="n", due=10, spontaneous=True)
    snap = owed.check(home, "genome", now=100)
    assert snap.held == []
    assert snap.reasons == ["intention:idle"]


@pytest.mark.parametrize("changes,age", [({"in_routes": False}, 0), ({}, 7200)])
def test_free_route_that_is_not_live_keeps_spontaneous_work_held(home, changes, age):
    store.observe(home, "budget", "RED", now=100, source="t")
    _free_budget(home, 100, age=age, **changes)
    intentions.add(home, "genome", "idle", note="n", due=10, spontaneous=True)
    assert owed.check(home, "genome", now=100).held == ["intention:idle"]


def test_free_route_without_provider_credential_keeps_spontaneous_work_held(home, monkeypatch):
    # A fresh FREE row for an openrouter route with no OPENROUTER_API_KEY is not capacity:
    # admission refuses it, so owed must report the spontaneous work HELD, not start a wake
    # that immediately ends waiting.
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(home / "omp-agent"))
    store.observe(home, "budget", "RED", now=100, source="t")
    model = "openrouter/baidu/ernie-5.5-flash-preview:free"
    row = dict(free=True, in_routes=True, verdict="FREE", observed_at=100)
    write_json(home / "engine" / "budget.json",
               dict(schema=1, produced_at=100, accounts={}, free_models={f"omp:{model}:-": row}))
    write_json(home / "engine" / "routes.json", {
        "version": 1, "env": {}, "roles": {"genome": [{"engine": "omp", "model": model, "free": True}]},
    })
    intentions.add(home, "genome", "idle", note="n", due=10, spontaneous=True)
    assert owed.check(home, "genome", now=100).held == ["intention:idle"]


def test_configured_claude_signal_is_overridden_only_by_a_live_free_route(home):
    from mishe_tauftauf.state_files import write_json
    write_json(home / "engines/genome.json", dict(engine="claude", budget_signal="budget-claude"))
    store.register(home, "budget-claude", max_age=60, subscribers=[])
    store.observe(home, "budget-claude", "RED", now=100, source="claude")
    intentions.add(home, "genome", "idle", note="n", due=10, spontaneous=True)
    assert owed.check(home, "genome", now=100).held == ["intention:idle"]
    _free_budget(home, 100)
    assert owed.check(home, "genome", now=100).held == []


def test_mid_wake_recovery_lands_in_the_cursor(tmp_path):
    """A GREEN published while the wake runs is not a second wake (2026-11-19 19:49Z
    ``signal:doctor``: the delivery path's doctor probe published the recovery mid-wake,
    the cursor kept the wake-start RED rev, and the next tick spent a redundant health
    wake). The cursor takes the live rev, and the next dispatch tick finds nothing owed."""
    store.register(tmp_path, "doctor", max_age=60, subscribers=["health"])
    store.observe(tmp_path, "doctor", "RED", now=100.0, source="t")
    snap = owed.check(tmp_path, "health", now=100.0)          # the wake starts on the RED edge
    assert snap.reasons == ["signal:doctor"]
    store.observe(tmp_path, "doctor", "GREEN", now=101.0, source="delivery-doctor-probe")
    owed.advance(tmp_path, "health", snap, now=102.0)         # settle after the mid-wake recovery
    assert owed.check(tmp_path, "health", now=102.0).reasons == []


def test_mid_wake_failure_stays_owed(tmp_path):
    """The absorption is one-way: a RED published after the wake's snapshot and still
    standing at settle keeps the snapshot rev, so the next tick still wakes the subscriber
    (genome review DM #303268: the earlier shape advanced before the RED existed, so it
    never exercised advance with a live mid-wake RED and passed on any implementation)."""
    store.register(tmp_path, "doctor", max_age=60, subscribers=["health"])
    store.observe(tmp_path, "doctor", "GREEN", now=100.0, source="t")
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=100.0), now=100.0)
    snap = owed.check(tmp_path, "health", now=101.0)          # the wake starts with nothing owed
    store.observe(tmp_path, "doctor", "RED", now=102.0, source="t")   # fails mid-wake
    owed.advance(tmp_path, "health", snap, now=103.0)
    assert owed.check(tmp_path, "health", now=104.0).reasons == ["signal:doctor"]


def test_a_mid_wake_red_flap_recovered_before_settle_stays_owed(tmp_path):
    """The 2026-11-19 genome review defect: a RED published mid-wake and recovered before
    settle must still wake the subscriber. The RED edge is the failure; taking the live GREEN
    rev would swallow it and contradict the recovery absorption's own invariant."""
    store.register(tmp_path, "doctor", max_age=60, subscribers=["health"])
    store.observe(tmp_path, "doctor", "GREEN", now=100.0, source="t")
    owed.advance(tmp_path, "health", owed.check(tmp_path, "health", now=100.0), now=100.0)  # baseline settled
    snap = owed.check(tmp_path, "health", now=101.0)          # the wake starts all-clear
    assert snap.reasons == []
    store.observe(tmp_path, "doctor", "RED", now=101.0, source="t")    # fails mid-wake
    store.observe(tmp_path, "doctor", "GREEN", now=102.0, source="t")  # recovers before settle
    owed.advance(tmp_path, "health", snap, now=103.0)
    assert owed.check(tmp_path, "health", now=104.0).reasons == ["signal:doctor"]


@pytest.mark.parametrize("damage", ["missing", "torn", "unreadable", "duplicate", "invalid-revision", "invalid-name"])
def test_mid_wake_recovery_with_incomplete_history_stays_owed(tmp_path, damage):
    store.register(tmp_path, "doctor", max_age=60, subscribers=["health"])
    store.observe(tmp_path, "doctor", "GREEN", now=100.0, source="t")
    snap = owed.check(tmp_path, "health", now=100.0)
    store.observe(tmp_path, "doctor", "RED", now=101.0, source="t")
    store.observe(tmp_path, "doctor", "GREEN", now=102.0, source="t")

    log = tmp_path / "signals" / "edges.jsonl"
    lines = log.read_bytes().splitlines(keepends=True)  # the budget's own GREEN edge leads the log
    baseline, red, green = b"".join(lines[:-2]), lines[-2], lines[-1]
    damaged = {
        "missing": b"",
        "torn": red[:20] + b"\n",
        "unreadable": b"\xff\n",
        "duplicate": green,
        "invalid-revision": red.replace(b'"rev": 2', b'"rev": "2"'),
        "invalid-name": red.replace(b'"name": "doctor"', b'"name": ["doctor"]'),
    }[damage]
    log.write_bytes(baseline + damaged + green)

    assert store.rev(tmp_path, "doctor") == 3
    assert store.read(tmp_path, "doctor", now=103.0).value == "GREEN"
    write_json(yielding.snapshot_path(tmp_path, "wake-h-1"), {"role": "health", "snapshot": snap.to_json()})
    yielding.settle(tmp_path, "health", "wake-h-1", text="Reviewed doctor", result="verified",
                    now=103.0, wall_writer=lambda *args: None)
    assert owed.check(tmp_path, "health", now=104.0).reasons == ["signal:doctor"]
    assert log.read_bytes() == baseline + damaged + green


def test_mid_wake_expiry_stays_owed(tmp_path):
    """A reading that ages out mid-wake is actionable: the cursor keeps the wake-start
    rev, so the expiry edge still wakes the subscriber."""
    store.register(tmp_path, "egress", max_age=60, subscribers=["health"])
    store.observe(tmp_path, "egress", "GREEN", now=100.0, source="t")
    snap = owed.check(tmp_path, "health", now=100.0)
    store.expire(tmp_path, now=161.0)                         # ages out while the wake runs
    owed.advance(tmp_path, "health", snap, now=161.0)
    assert owed.check(tmp_path, "health", now=161.0).reasons == ["signal:egress"]


def test_mid_wake_recovery_of_a_retired_signal_keeps_the_snapshot_rev(tmp_path):
    """A signal retired mid-wake is unreadable by settle time: the cursor keeps the
    snapshot rev rather than guessing at a live one."""
    from mishe_tauftauf.state_files import read_json
    store.register(tmp_path, "probe", max_age=60, subscribers=["health"])
    store.observe(tmp_path, "probe", "RED", now=100.0, source="t")
    snap = owed.check(tmp_path, "health", now=100.0)
    store.observe(tmp_path, "probe", "GREEN", now=101.0, source="t")
    store.retire(tmp_path, "probe", now=102.0, reason="experiment closed")
    owed.advance(tmp_path, "health", snap, now=102.0)
    cursor = read_json(tmp_path / "cursors" / "health.json")
    assert cursor["signals"] == {"probe": 1}


def test_flapping_change_signal_is_damped_within_reoffer(tmp_path):
    """A RED/OK flapper owes its first RED and the recovery, then stays silent inside the reoffer window."""
    store.register(tmp_path, "flap", max_age=10000, subscribers=["genome"], reoffer=3600)
    store.observe(tmp_path, "flap", "RED", now=100.0, source="t")
    snap = owed.check(tmp_path, "genome", now=100.0)
    assert snap.reasons == ["signal:flap"]
    owed.advance(tmp_path, "genome", snap, now=100.0)
    store.observe(tmp_path, "flap", "GREEN", now=200.0, source="t")
    snap = owed.check(tmp_path, "genome", now=200.0)
    assert snap.reasons == ["signal:flap"]                      # recovery still owes
    owed.advance(tmp_path, "genome", snap, now=200.0)
    store.observe(tmp_path, "flap", "RED", now=300.0, source="t")
    snap = owed.check(tmp_path, "genome", now=300.0)
    assert snap.reasons == [] and snap.damped == ["flap"]       # flap inside reoffer of the wake at t=100
    owed.advance(tmp_path, "genome", snap, now=300.0)
    store.observe(tmp_path, "flap", "RED: second flap", now=4000.0, source="t")  # reoffer elapsed: owes
    assert owed.check(tmp_path, "genome", now=4000.0).reasons == ["signal:flap"]


def test_sustained_red_first_edge_owes_without_reoffer_history(tmp_path):
    store.register(tmp_path, "down", max_age=10000, subscribers=["genome"], reoffer=3600)
    store.observe(tmp_path, "down", "RED", now=100.0, source="t")
    assert owed.check(tmp_path, "genome", now=100.0).reasons == ["signal:down"]


def test_a_different_red_inside_reoffer_owes_a_new_fault(tmp_path):
    """Counterexample (Genome, DM 310233): a RED with a new reason is a new fault, not a flap."""
    store.register(tmp_path, "flap", max_age=10000, subscribers=["genome"], reoffer=3600)
    store.observe(tmp_path, "flap", "RED", now=100.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=100.0), now=100.0)
    store.observe(tmp_path, "flap", "GREEN", now=200.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=200.0), now=200.0)
    store.observe(tmp_path, "flap", "RED", now=300.0, source="t", reason="NEW fault B")
    snap = owed.check(tmp_path, "genome", now=300.0)
    assert snap.reasons == ["signal:flap"] and snap.damped == []


def test_same_value_new_reason_inside_reoffer_owes(tmp_path):
    """Field-review counterexample: value RED unchanged, cause changed on a new edge (event), no OK between: owes."""
    store.register(tmp_path, "flap", max_age=10000, subscribers=["genome"], reoffer=3600)
    store.observe(tmp_path, "flap", "RED", now=100.0, source="t", event="e1", reason="disk fault A")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=100.0), now=100.0)
    store.observe(tmp_path, "flap", "RED", now=200.0, source="t", event="e2", reason="NEW fault B")
    snap = owed.check(tmp_path, "genome", now=200.0)
    assert snap.reasons == ["signal:flap"] and snap.damped == []


def test_two_damped_edges_in_a_row_stay_damped_and_keep_anchor(tmp_path):
    store.register(tmp_path, "flap", max_age=10000, subscribers=["genome"], reoffer=3600)
    store.observe(tmp_path, "flap", "RED", now=100.0, source="t", reason="a")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=100.0), now=100.0)
    store.observe(tmp_path, "flap", "GREEN", now=200.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=200.0), now=200.0)
    for t in (300.0, 400.0):
        store.observe(tmp_path, "flap", "RED", now=t, source="t", reason="a")
        snap = owed.check(tmp_path, "genome", now=t)
        assert snap.reasons == [] and snap.damped == ["flap"]
        owed.advance(tmp_path, "genome", snap, now=t)
        store.observe(tmp_path, "flap", "GREEN", now=t + 50, source="t")
        owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=t + 50), now=t + 50)
    store.observe(tmp_path, "flap", "RED", now=500.0, source="t", reason="a")
    assert owed.check(tmp_path, "genome", now=500.0).damped == ["flap"]
    store.observe(tmp_path, "flap", "GREEN", now=4200.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=4200.0), now=4200.0)
    store.observe(tmp_path, "flap", "RED", now=4300.0, source="t", reason="a")
    assert owed.check(tmp_path, "genome", now=4300.0).reasons == ["signal:flap"]


def test_a_damped_flap_keeps_the_reoffer_anchor(tmp_path):
    """A damped repeat must not reset the window: the same RED after a recovery stays damped until it elapses."""
    store.register(tmp_path, "flap", max_age=10000, subscribers=["genome"], reoffer=3600)
    store.observe(tmp_path, "flap", "RED", now=100.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=100.0), now=100.0)
    store.observe(tmp_path, "flap", "GREEN", now=200.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=200.0), now=200.0)
    store.observe(tmp_path, "flap", "RED", now=300.0, source="t")
    snap = owed.check(tmp_path, "genome", now=300.0)
    assert snap.damped == ["flap"]
    owed.advance(tmp_path, "genome", snap, now=300.0)
    store.observe(tmp_path, "flap", "GREEN", now=400.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=400.0), now=400.0)
    store.observe(tmp_path, "flap", "RED", now=500.0, source="t")
    assert owed.check(tmp_path, "genome", now=500.0).damped == ["flap"]


def test_flap_damping_survives_the_wake_json_boundary(tmp_path):
    """Review DM 310282: owed_at must survive to_json -> from_json before advance, as in a real yield."""
    import json
    store.register(tmp_path, "flap", max_age=10000, subscribers=["genome"], reoffer=3600)

    def through_wake(now):
        snap = owed.check(tmp_path, "genome", now=now)
        snap = owed.Snapshot.from_json(json.loads(json.dumps(snap.to_json())))
        owed.advance(tmp_path, "genome", snap, now=now)
        return snap

    store.observe(tmp_path, "flap", "RED", now=100.0, source="t")
    assert through_wake(100.0).reasons == ["signal:flap"]
    store.observe(tmp_path, "flap", "GREEN", now=200.0, source="t")
    assert through_wake(200.0).reasons == ["signal:flap"]
    store.observe(tmp_path, "flap", "RED", now=300.0, source="t")
    assert through_wake(300.0).reasons == []                    # damped: not owed across the JSON boundary
    from mishe_tauftauf.state_files import read_json
    assert read_json(tmp_path / "cursors" / "genome.json")["owed_at"]["flap"][0] == 100.0  # anchor kept
    store.observe(tmp_path, "flap", "RED: second flap", now=4000.0, source="t")
    assert owed.check(tmp_path, "genome", now=4000.0).reasons == ["signal:flap"]


def test_quiet_check_keeps_the_damping_anchor_of_an_unvisited_signal(tmp_path):
    """DM 310300: a check with no edge for a signal (here a quiet OK sample of a state-wake signal) must not drop
    that signal's damping anchor; the same RED inside the reoffer window stays damped, not a new owed wake."""
    store.register(tmp_path, "flap", max_age=10000, subscribers=["genome"], reoffer=3600)
    store.register(tmp_path, "drift", max_age=10000, subscribers=["genome"], wake_on="state")
    store.observe(tmp_path, "drift", "anon=1.00GiB", now=50.0, source="t")
    store.observe(tmp_path, "flap", "RED", now=100.0, source="t")
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=100.0), now=100.0)
    store.observe(tmp_path, "drift", "anon=1.00GiB", now=200.0, source="t")  # drifting reading: quiet, no edge owed
    owed.advance(tmp_path, "genome", owed.check(tmp_path, "genome", now=200.0), now=200.0)
    store.observe(tmp_path, "flap", "RED", now=300.0, source="t", event="e2")  # same value, same reason, new edge
    snap = owed.check(tmp_path, "genome", now=300.0)
    assert snap.reasons == [] and snap.damped == ["flap"]


def test_a_state_wake_repeated_verdict_inside_reoffer_is_damped(tmp_path):
    """A load gate (wake_on=state) flaps RED/GREEN every few minutes and prints a new measurement as its
    reason each time; the resolver was woken for each RED. A repeated RED verdict inside the reoffer of the
    last owed RED is the same condition, not a new fault, so it is damped. A change signal keeps the
    stricter rule: a RED with a new reason is a new fault and owes (test_a_different_red_inside_reoffer_owes_a_new_fault)."""
    store.register(tmp_path, "gate", max_age=10000, subscribers=["operator"], reoffer=3600, wake_on="state")
    store.observe(tmp_path, "gate", "RED", now=100.0, source="t", reason="IO PSI 21")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0), now=100.0)
    store.observe(tmp_path, "gate", "GREEN", now=200.0, source="t")
    assert owed.check(tmp_path, "operator", now=200.0).reasons == []   # a state signal's GREEN is not a wake
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=200.0), now=200.0)
    store.observe(tmp_path, "gate", "RED", now=300.0, source="t", reason="IO PSI 19")
    snap = owed.check(tmp_path, "operator", now=300.0)
    assert snap.reasons == [] and snap.damped == ["gate"]
    store.observe(tmp_path, "gate", "RED", now=4000.0, source="t", reason="IO PSI 22")   # reoffer elapsed
    assert owed.check(tmp_path, "operator", now=4000.0).reasons == ["signal:gate"]


def test_verdict_coverage_answer_damps_a_red_after_a_recovery(tmp_path):
    """The real sequence: RED anchor, GREEN, RED an hour later, with a verdict-coverage answer active.

    The reoffer damper compares with the last owed anchor and its window is the signal's reoffer, so
    the second RED owed even though the resolver had answered the gate's whole verdict. An explicit
    ``coverage="verdict"`` answer damps a repeat of the word it answered until it expires.
    """
    from mishe_tauftauf import dispositions
    store.register(tmp_path, "gate", max_age=10000, subscribers=["operator"], reoffer=3600, wake_on="state")
    store.observe(tmp_path, "gate", "RED", now=100.0, source="t", reason="free 9781 MiB")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0), now=100.0)
    store.observe(tmp_path, "gate", "GREEN", now=200.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=200.0), now=200.0)
    dispositions.set_disposition(tmp_path, "gate", "known", "operator", "flaps on ordinary I/O",
                                ttl=30 * 86400, now=250.0, coverage="verdict")
    store.observe(tmp_path, "gate", "RED", now=5000.0, source="t", reason="free 9770 MiB")
    snap = owed.check(tmp_path, "operator", now=5000.0)
    assert snap.reasons == [] and snap.damped == ["gate"]


def test_verdict_coverage_answer_damps_an_unknown_after_a_recovery(tmp_path):
    """An UNKNOWN anchor stores value=None. A coverage=verdict answer for a standing UNKNOWN
    verdict (household-mouth quiet room is by design) must damp the next UNKNOWN turn too."""
    from mishe_tauftauf import dispositions
    store.register(tmp_path, "mouth", max_age=1200, subscribers=["speaker"], reoffer=3600, wake_on="state")
    store.observe_unknown(tmp_path, "mouth", now=100.0, reason="UNKNOWN mouth: quiet room", source="t")
    owed.advance(tmp_path, "speaker", owed.check(tmp_path, "speaker", now=100.0), now=100.0)
    store.observe(tmp_path, "mouth", "GREEN", now=200.0, source="t")
    owed.advance(tmp_path, "speaker", owed.check(tmp_path, "speaker", now=200.0), now=200.0)
    dispositions.set_disposition(tmp_path, "mouth", "known", "speaker", "quiet room is by design",
                                ttl=12 * 3600, now=250.0, coverage="verdict")
    store.observe_unknown(tmp_path, "mouth", now=5000.0, reason="UNKNOWN mouth: quiet room", source="t")
    snap = owed.check(tmp_path, "speaker", now=5000.0)
    assert snap.reasons == [] and snap.damped == ["mouth"]


def test_verdict_coverage_does_not_damp_a_new_verdict_word(tmp_path):
    from mishe_tauftauf import dispositions
    store.register(tmp_path, "gate", max_age=10000, subscribers=["operator"], reoffer=3600, wake_on="state")
    store.observe(tmp_path, "gate", "RED", now=100.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0), now=100.0)
    dispositions.set_disposition(tmp_path, "gate", "known", "operator", "answered RED",
                                ttl=3600, now=150.0, coverage="verdict")
    store.observe(tmp_path, "gate", "UNKNOWN: RED", now=5000.0, source="t")
    snap = owed.check(tmp_path, "operator", now=5000.0)
    assert snap.reasons == ["signal:gate"] and snap.damped == []


def test_verdict_coverage_expires_with_its_answer(tmp_path):
    from mishe_tauftauf import dispositions
    store.register(tmp_path, "gate", max_age=10000, subscribers=["operator"], reoffer=3600, wake_on="state")
    store.observe(tmp_path, "gate", "RED", now=100.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0), now=100.0)
    store.observe(tmp_path, "gate", "GREEN", now=200.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=200.0), now=200.0)
    dispositions.set_disposition(tmp_path, "gate", "known", "operator", "short answer", ttl=3600, now=250.0,
                                coverage="verdict")
    store.observe(tmp_path, "gate", "RED", now=3700.0, source="t", reason="free 100 MiB")
    snap = owed.check(tmp_path, "operator", now=3700.0)      # reoffer window over, answer active
    assert snap.reasons == [] and snap.damped == ["gate"]
    owed.advance(tmp_path, "operator", snap, now=3700.0)
    store.observe(tmp_path, "gate", "GREEN", now=3800.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=3800.0), now=3800.0)
    store.observe(tmp_path, "gate", "RED", now=3900.0, source="t", reason="free 90 MiB")
    later = owed.check(tmp_path, "operator", now=3900.0)     # answer expired at 3850
    assert later.damped == [] and later.reasons == ["signal:gate"]


def test_default_answer_does_not_damp_a_red_after_a_recovery(tmp_path):
    """No coverage field: the answer is for one incident, and a RED after a GREEN is a new one."""
    from mishe_tauftauf import dispositions
    store.register(tmp_path, "gate", max_age=10000, subscribers=["operator"], reoffer=3600, wake_on="state")
    store.observe(tmp_path, "gate", "RED", now=100.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0), now=100.0)
    store.observe(tmp_path, "gate", "GREEN", now=200.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=200.0), now=200.0)
    dispositions.set_disposition(tmp_path, "gate", "known", "operator", "one incident", ttl=3600, now=250.0)
    store.observe(tmp_path, "gate", "RED", now=5000.0, source="t")
    assert owed.check(tmp_path, "operator", now=5000.0).reasons == ["signal:gate"]


def test_a_state_wake_unknown_between_reds_stays_damped(tmp_path):
    """A producer tick with no sample stores UNKNOWN as value=None; it must not break the damping.

    The real sequence on large-load-gate (2026-12-14): RED owed, then the check could not decide
    (UNKNOWN, value None), then the same RED again. Comparing raw values made None differ from
    'RED', so each repeat owed a wake; the verdict word is what damps, and an UNKNOWN reading
    carries its word in the state and reason, not the value.
    """
    store.register(tmp_path, "gate", max_age=10000, subscribers=["operator"], reoffer=3600, wake_on="state")
    store.observe(tmp_path, "gate", "RED: IO PSI 21", now=100.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0), now=100.0)
    store.observe_unknown(tmp_path, "gate", now=200.0, reason="host-load-interval UNKNOWN: no sample", source="t")
    snap = owed.check(tmp_path, "operator", now=200.0)
    assert snap.reasons == [] and snap.damped == ["gate"]     # one unresolved condition, not two wakes
    store.observe(tmp_path, "gate", "RED: IO PSI 19", now=300.0, source="t")
    snap = owed.check(tmp_path, "operator", now=300.0)
    assert snap.reasons == [] and snap.damped == ["gate"]


def test_a_state_wake_red_after_an_owed_unknown_stays_damped(tmp_path):
    """The reverse order: UNKNOWN owed first, then the RED it could not decide about.

    An UNKNOWN anchor stores value=None, and verdict_word(None) is '' -- so the
    ``last_value is None`` branch compared against 'UNKNOWN' never matched, and the
    RED after an owed UNKNOWN owed a second wake for one unresolved condition.
    """
    store.register(tmp_path, "gate", max_age=10000, subscribers=["operator"], reoffer=3600, wake_on="state")
    store.observe_unknown(tmp_path, "gate", now=100.0, reason="host-load-interval UNKNOWN: no sample", source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0), now=100.0)
    store.observe(tmp_path, "gate", "RED: IO PSI 21", now=200.0, source="t")
    snap = owed.check(tmp_path, "operator", now=200.0)
    assert snap.reasons == [] and snap.damped == ["gate"]


def test_verdict_coverage_survives_an_owed_unknown(tmp_path):
    """A verdict-coverage answer still covers its word after an UNKNOWN expiry edge owes.

    The real gpu-free sequence (2026-12-16): RED owed and answered with a verdict-coverage
    disposition, then the producer went stale and an UNKNOWN expiry edge (value=None) owed.
    Writing None into the anchor erased the answered RED word, so the next RED after the
    reoffer window compared 'RED' with '' and re-woke operator despite the active answer.
    The UNKNOWN edge itself still owes (it is not the answered word); it must not erase the
    answered word from the anchor.
    """
    from mishe_tauftauf import dispositions
    store.register(tmp_path, "gate", max_age=10000, subscribers=["operator"], reoffer=3600, wake_on="state")
    store.observe(tmp_path, "gate", "RED", now=100.0, source="t", reason="free 9781 MiB")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0), now=100.0)
    dispositions.set_disposition(tmp_path, "gate", "known", "operator", "answered RED",
                                ttl=86400, now=150.0, coverage="verdict")
    store.observe_unknown(tmp_path, "gate", now=5000.0, reason="expired after 300s without observation", source="t")
    snap = owed.check(tmp_path, "operator", now=5000.0)
    assert snap.reasons == ["signal:gate"] and snap.damped == []
    owed.advance(tmp_path, "operator", snap, now=5000.0)
    store.observe(tmp_path, "gate", "RED", now=9000.0, source="t", reason="free 7785 MiB")
    later = owed.check(tmp_path, "operator", now=9000.0)
    assert later.reasons == [] and later.damped == ["gate"]


def _guard_archive(state_dir, *, stop, clear, reason="host filesystem probe unavailable"):
    import json
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / f"tripped-{int(clear * 1e9)}.json"
    path.write_text(json.dumps({"at": stop, "reason": reason}), encoding="utf-8")
    return path


def _guard_expiry_home(tmp_path):
    state = tmp_path / "containment"
    store.register(tmp_path, "gate", max_age=60, subscribers=["operator"], reoffer=3600)
    store.observe(tmp_path, "gate", "GREEN", now=100.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0, guard_state=state), now=100.0)
    _guard_archive(state, stop=110.0, clear=168.0)
    assert store.expire(tmp_path, now=170.0) == ["gate"]
    return state


def test_guard_trip_expiry_and_same_value_recovery_owe_nothing(tmp_path):
    """A guard trip skips the producer, the GREEN ages out to UNKNOWN, then recovers to the same GREEN.

    Neither edge is resolver work: the expiry UNKNOWN and the identical GREEN recovery are absorbed,
    while the stored readings stay as written (UNKNOWN then GREEN) and the cursor still advances.
    """
    import json
    state = _guard_expiry_home(tmp_path)
    recorded = store.recorded(tmp_path, "gate")
    assert recorded["state"] == "UNKNOWN" and recorded["reason"] == "expired after 60s without observation"
    snap = owed.check(tmp_path, "operator", now=170.0, guard_state=state)
    assert snap.reasons == [] and snap.damped == []
    assert snap.guard_expiry == {"gate": "GREEN"}
    # Real wakes serialise the snapshot through JSON before advancing.
    snap = owed.Snapshot.from_json(json.loads(json.dumps(snap.to_json())))
    owed.advance(tmp_path, "operator", snap, now=170.0)
    assert store.recorded(tmp_path, "gate")["state"] == "UNKNOWN"      # reading not rewritten

    store.observe(tmp_path, "gate", "GREEN", now=175.0, source="t")
    assert store.recorded(tmp_path, "gate")["state"] == "OK"
    recovered = owed.check(tmp_path, "operator", now=175.0, guard_state=state)
    assert recovered.reasons == [] and recovered.damped == []
    assert recovered.guard_expiry == {}
    owed.advance(tmp_path, "operator", recovered, now=175.0)

    store.observe(tmp_path, "gate", "RED", now=200.0, source="t")
    assert owed.check(tmp_path, "operator", now=200.0, guard_state=state).reasons == ["signal:gate"]


def test_guard_trip_expiry_and_recovery_before_one_check_owe_nothing(tmp_path):
    state = _guard_expiry_home(tmp_path)
    store.observe(tmp_path, "gate", "GREEN", now=175.0, source="t")
    snap = owed.check(tmp_path, "operator", now=175.0, guard_state=state)
    assert snap.reasons == [] and snap.guard_expiry == {}
    assert store.recorded(tmp_path, "gate")["value"] == "GREEN"


def test_guard_trip_does_not_absorb_a_recovery_to_a_new_value(tmp_path):
    state = _guard_expiry_home(tmp_path)
    store.observe(tmp_path, "gate", "RED", now=175.0, source="t")
    assert owed.check(tmp_path, "operator", now=175.0, guard_state=state).reasons == ["signal:gate"]


def test_unreadable_guard_archive_is_not_cached_as_a_complete_span_set(tmp_path, monkeypatch):
    """An archive skipped on a read error is reread on the next check, not hidden by the cache."""
    from pathlib import Path
    state = tmp_path / "containment"
    _guard_archive(state, stop=110.0, clear=168.0)
    transient = _guard_archive(state, stop=111.0, clear=169.0)
    real_read_text = Path.read_text
    failing = {"path": transient}

    def flaky_read_text(self, *args, **kwargs):
        if self == failing["path"]:
            raise OSError("simulated transient read failure")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read_text)
    assert owed._guard_spans(state) == [(110.0, 168.0)]
    failing["path"] = None  # file is unchanged and the directory mtime is unchanged
    assert owed._guard_spans(state) == [(110.0, 168.0), (111.0, 169.0)]


def test_guard_archive_must_cover_the_expiry_age_out(tmp_path):
    """A trip that cleared more than max_age before the expiry did not hide the producer from it."""
    state = tmp_path / "containment"
    store.register(tmp_path, "gate", max_age=60, subscribers=["operator"], reoffer=3600)
    store.observe(tmp_path, "gate", "GREEN", now=100.0, source="t")
    owed.advance(tmp_path, "operator", owed.check(tmp_path, "operator", now=100.0, guard_state=state), now=100.0)
    _guard_archive(state, stop=101.0, clear=109.0)          # expiry at 170 needs clear >= 110
    assert store.expire(tmp_path, now=170.0) == ["gate"]
    assert owed.check(tmp_path, "operator", now=170.0, guard_state=state).reasons == ["signal:gate"]

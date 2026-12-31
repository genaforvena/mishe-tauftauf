"""A re-offer intention must not outlive the fault it was minted for.

``settle`` mints ``reoffer-<name>`` while a subscribed signal is not clear; before this
it never retired it when the signal recovered, so a healthy signal kept firing a
spurious wake (2026-11-11: genome's ``reoffer-view-readability`` and
``reoffer-observer-checks`` both sat under OK/GREEN).
"""
import pytest
from mishe_tauftauf import dispositions, intentions, owed, signal_store, yielding
from mishe_tauftauf.state_files import write_json


def _open(home, role, key):
    write_json(yielding.snapshot_path(home, key), dict(role=role, snapshot=owed.Snapshot().to_json()))


def _settle(home, role, key, now):
    yielding.settle(home, role, key, text="Work", result="changed", now=now, wall_writer=lambda *a: None)


def _ids(home, role):
    return {e["id"] for e in intentions.list_(home, role)}


def test_continue_yield_is_due_after_a_floor_not_at_once(tmp_path):
    # A due-now continue re-armed the next wake immediately (restart storm, 2026-11-11).
    home = tmp_path / "site"; home.mkdir()
    _open(home, "health", "wake-h-1")
    yielding.settle(home, "health", "wake-h-1", text="Work", result="changed", now=100,
                    continue_=True, wall_writer=lambda *a: None)
    due = {e["id"]: e["due"] for e in intentions.list_(home, "health") if "due" in e}
    assert due["continue"] == 100 + yielding.CONTINUE_FLOOR_SECONDS
    assert intentions.next_due(home) > 100


def test_settle_retires_the_reoffer_once_the_signal_is_clear(tmp_path):
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "view-readability", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "view-readability", "RED", now=10, source="test")
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 20)
    assert "reoffer-view-readability" in _ids(home, "genome")        # a standing fault offers itself back
    signal_store.observe(home, "view-readability", "GREEN", now=30, source="test")
    _open(home, "genome", "wake-g-2"); _settle(home, "genome", "wake-g-2", 40)
    assert "reoffer-view-readability" not in _ids(home, "genome")    # recovered: the re-offer is residue


def test_settle_does_not_reoffer_a_note_signals_red_observation(tmp_path):
    # A note-only watch's RED is an observation, not a fault: it must not arm an hourly
    # re-offer that would wake its resolver on the next arm. A not-OK reading still does.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "root-fs-band", max_age=600, subscribers=["health"], reoffer=3600,
                          now=10, wake_on="note")
    signal_store.observe(home, "root-fs-band", "RED", now=10, source="test")
    _open(home, "health", "wake-h-1"); _settle(home, "health", "wake-h-1", 20)
    assert "reoffer-root-fs-band" not in _ids(home, "health")
    signal_store.observe_unknown(home, "root-fs-band", now=30, reason="no readable probe log", source="test")
    _open(home, "health", "wake-h-2"); _settle(home, "health", "wake-h-2", 40)
    assert "reoffer-root-fs-band" in _ids(home, "health")


def test_settle_keeps_the_reoffer_while_the_signal_is_unreadable(tmp_path):
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "observer-checks", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe_unknown(home, "observer-checks", now=10, reason="no run yet", source="test")
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 20)
    assert "reoffer-observer-checks" in _ids(home, "genome")
    _open(home, "genome", "wake-g-2"); _settle(home, "genome", "wake-g-2", 40)
    assert "reoffer-observer-checks" in _ids(home, "genome")         # missing evidence is not recovery


def test_an_unconsumed_due_reoffer_keeps_its_due_across_the_yield(tmp_path):
    # DM 315161: a wake that started before the reoffer was due and ran past it
    # must not push the re-offer another full interval forward, or it never
    # appears in a dossier. The snapshot has no consumed reoffer; the file was
    # already due at settle time and its due must stand.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "review-backlog", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "review-backlog", "RED", now=10, source="test")
    intentions.add(home, "genome", "reoffer-review-backlog", note="still red", due=1000)
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 4000)
    due = {e["id"]: e["due"] for e in intentions.list_(home, "genome") if "due" in e}
    assert due["reoffer-review-backlog"] == 1000


def test_a_disposition_recheck_due_during_the_wake_keeps_its_overdue_debt(tmp_path):
    # 2026-12-26: senses woke at 08:53, its 08:59:35Z known-disposition recheck fell due while
    # that wake ran, and settle at 09:02 replaced the unconsumed recheck with an hourly reoffer
    # (10:02Z). The expired answer then sat unanswered and signal-coverage went RED. Keep the
    # overdue recheck for the next arm so the resolver is asked at once, not an hour later.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "household-quiet", max_age=900, subscribers=["senses"], reoffer=3600, now=10)
    signal_store.observe_unknown(home, "household-quiet", now=10, reason="quiet room", source="test")
    dispositions.set_disposition(home, "household-quiet", "known", "senses", "quiet", ttl=10, now=10)
    intentions.add(home, "senses", "disposition-household-quiet", note="renew at recheck", due=20)
    _open(home, "senses", "wake-s-1"); _settle(home, "senses", "wake-s-1", 25)
    due = {e["id"]: e["due"] for e in intentions.list_(home, "senses") if "due" in e}
    assert due["disposition-household-quiet"] == 20
    assert "reoffer-household-quiet" not in due


def test_a_consumed_disposition_recheck_reoffers_from_now(tmp_path):
    # When the wake did carry the due recheck and still did not renew, the resolver was asked
    # and chose not to answer; fall back to the ordinary full re-offer interval.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "household-quiet", max_age=900, subscribers=["senses"], reoffer=3600, now=10)
    signal_store.observe_unknown(home, "household-quiet", now=10, reason="quiet room", source="test")
    dispositions.set_disposition(home, "household-quiet", "known", "senses", "quiet", ttl=10, now=10)
    intentions.add(home, "senses", "disposition-household-quiet", note="renew at recheck", due=20)
    write_json(yielding.snapshot_path(home, "wake-s-2"),
               dict(role="senses", snapshot=owed.Snapshot(consumed=["disposition-household-quiet"]).to_json()))
    _settle(home, "senses", "wake-s-2", 25)
    due = {e["id"]: e["due"] for e in intentions.list_(home, "senses") if "due" in e}
    assert due["reoffer-household-quiet"] == 25 + 3600
    assert "disposition-household-quiet" not in due


def test_a_consumed_reoffer_is_rearmed_from_now(tmp_path):
    # When the wake did start after the due, the snapshot consumed the re-offer
    # and it is re-armed a full interval from this yield.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "review-backlog", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "review-backlog", "RED", now=10, source="test")
    intentions.add(home, "genome", "reoffer-review-backlog", note="still red", due=1000)
    write_json(yielding.snapshot_path(home, "wake-g-2"),
               dict(role="genome", snapshot=owed.Snapshot(consumed=["reoffer-review-backlog"]).to_json()))
    _settle(home, "genome", "wake-g-2", 4000)
    due = {e["id"]: e["due"] for e in intentions.list_(home, "genome") if "due" in e}
    assert due["reoffer-review-backlog"] == 4000 + 3600


def test_known_disposition_swaps_the_reoffer_for_its_recheck(tmp_path):
    # A resolver's expiring answer stops the hourly re-send; the watcher asks again at recheck_at
    # (2026-11-17: household-phones and budget re-offered hourly while both were dispositioned).
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "standing-fault", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "standing-fault", "RED", now=10, source="test")
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 15)
    assert "reoffer-standing-fault" in _ids(home, "genome")
    dispositions.set_disposition(home, "standing-fault", "known", "resolver", "evidence", ttl=3600, now=20)
    _open(home, "genome", "wake-g-2"); _settle(home, "genome", "wake-g-2", 30)
    assert "reoffer-standing-fault" not in _ids(home, "genome")
    due = {e["id"]: e["due"] for e in intentions.list_(home, "genome") if "due" in e}
    assert due["disposition-standing-fault"] == 20 + 3600
    note = {e["id"]: e["note"] for e in intentions.list_(home, "genome")}["disposition-standing-fault"]
    assert "standing-fault" in note and "renew or clear" in note and "signal show standing-fault" in note


def test_expired_disposition_brings_the_reoffer_back(tmp_path):
    # No open-ended mute: once the answer expires the finding is re-sent, so a stale judgement
    # never hides a standing fault.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "standing-fault", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "standing-fault", "RED", now=10, source="test")
    dispositions.set_disposition(home, "standing-fault", "known", "resolver", "evidence", ttl=5, now=10)
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 20)
    ids = _ids(home, "genome")
    assert "reoffer-standing-fault" in ids
    assert "disposition-standing-fault" not in ids


def test_settle_clears_an_expired_known_disposition_once_the_signal_is_healthy(tmp_path):
    # An expired known answer for a now-GREEN signal is residue, not evidence: settle
    # retires the record so signal-coverage's expired-healthy count cannot accumulate
    # (2026-12-13 steward: 10 such records, owners health/senses/genome/pub).
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "recovered", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "recovered", "RED", now=10, source="test")
    dispositions.set_disposition(home, "recovered", "known", "resolver", "evidence", ttl=25, now=20)
    signal_store.observe(home, "recovered", "GREEN", now=30, source="test")
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 46)
    assert dispositions.active(home, "recovered", now=46) is None
    assert not (home / "dispositions" / "recovered.json").exists()


def test_settle_keeps_an_unexpired_known_disposition_across_a_healthy_sample(tmp_path):
    # 2026-12-15/16: gpu-free flaps RED between another plant's wake and its exit. A
    # verdict-coverage answer is meant to damp that RED word, but settle deleted it on the
    # GREEN sample between flaps, so every flap re-woke the resolver. Only an expired answer
    # is residue; an unexpired one stays until its recheck.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "flapping", max_age=900, subscribers=["genome"], reoffer=3600, now=10,
                          wake_on="state")
    signal_store.observe(home, "flapping", "RED", now=10, source="test")
    dispositions.set_disposition(home, "flapping", "known", "resolver", "evidence", ttl=3600, now=20,
                                 coverage="verdict")
    signal_store.observe(home, "flapping", "GREEN", now=30, source="test")
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 40)
    assert dispositions.active(home, "flapping", now=40) is not None


def test_settle_keeps_the_known_disposition_while_the_signal_is_still_red(tmp_path):
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "still-red", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "still-red", "RED", now=10, source="test")
    dispositions.set_disposition(home, "still-red", "known", "resolver", "evidence", ttl=3600, now=20)
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 30)
    assert dispositions.active(home, "still-red", now=30) is not None



def test_unknown_edge_after_the_answer_still_arms_its_recheck(tmp_path):
    # 2026-12-09: budget-opencode-go and household-phones were answered during a RED, then
    # the signal kept reading UNKNOWN and wrote newer UNKNOWN edges. Settlement compared
    # the answer with the raw newest edge, dropped the recheck and re-offered hourly; the
    # UNKNOWN run began before the answer, so it is the same incident and the answer must
    # hold with its recheck armed.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "standing-fault", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "standing-fault", "RED", now=10, source="test")
    signal_store.observe_unknown(home, "standing-fault", now=20, reason="input unreadable", source="test")
    dispositions.set_disposition(home, "standing-fault", "known", "resolver", "evidence", ttl=3600, now=30)
    signal_store.observe_unknown(home, "standing-fault", now=40, reason="input still unreadable", source="test")
    _open(home, "genome", "wake-g-3"); _settle(home, "genome", "wake-g-3", 50)
    ids = _ids(home, "genome")
    assert "disposition-standing-fault" in ids
    assert "reoffer-standing-fault" not in ids


def test_new_red_event_does_not_inherit_old_known_disposition(tmp_path):
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "wake-waste", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
    signal_store.observe(home, "wake-waste", "RED", now=10, source="test", event="first")
    dispositions.set_disposition(home, "wake-waste", "known", "resolver", "first only", ttl=3600, now=20)
    signal_store.observe(home, "wake-waste", "RED", now=30, source="test", event="second")
    _open(home, "genome", "wake-g-2"); _settle(home, "genome", "wake-g-2", 40)
    ids = _ids(home, "genome")
    assert "reoffer-wake-waste" in ids
    assert "disposition-wake-waste" not in ids

def test_settle_reads_edges_once_not_per_subscribed_signal(tmp_path, monkeypatch):
    # 2026-12-15: settle called turn_at per subscribed reoffer signal, each re-reading
    # the whole edges.jsonl (health: 104 signals x ~0.3 s unloaded). With no known
    # disposition there is no edges read at all; with one, exactly one batched read.
    home = tmp_path / "site"; home.mkdir()
    for i in range(6):
        signal_store.register(home, f"sig-{i}", max_age=900, subscribers=["genome"], reoffer=3600, now=10)
        signal_store.observe(home, f"sig-{i}", "GREEN", now=10, source="test")
    calls = {"turn_at": 0, "turns_at": 0}
    orig_turns = signal_store.turns_at
    def counting_turns(h, cases, **kw):
        calls["turns_at"] += 1
        return orig_turns(h, cases, **kw)
    def forbidden_turn_at(*a, **kw):
        calls["turn_at"] += 1
        raise AssertionError("settle must not scan edges per signal")
    monkeypatch.setattr(signal_store, "turns_at", counting_turns)
    monkeypatch.setattr(signal_store, "turn_at", forbidden_turn_at)
    _open(home, "genome", "w-nodeal"); _settle(home, "genome", "w-nodeal", 20)
    assert calls == {"turn_at": 0, "turns_at": 0}   # nothing dispositioned: no edges read
    signal_store.observe(home, "sig-0", "RED", now=25, source="test")
    dispositions.set_disposition(home, "sig-0", "known", "resolver", "evidence", ttl=3600, now=26)
    _open(home, "genome", "w-deal"); _settle(home, "genome", "w-deal", 30)
    assert calls == {"turn_at": 0, "turns_at": 1}   # one batched pass for the one answer
    assert "disposition-sig-0" in _ids(home, "genome")
    assert "reoffer-sig-0" not in _ids(home, "genome")

def _budget(home, now, remaining=0.9, age=0, reset_at=None):
    reset_at = now + 3600 if reset_at is None else reset_at
    w = {n: dict(state="FRESH", observed_at=now - age, remaining=remaining, reset_at=reset_at) for n in ("5h", "7d")}
    write_json(home / "engine" / "budget.json", dict(accounts=dict(a=dict(state="FRESH", windows=w))))


def _lane(home, role, state="ready"):
    from mishe_tauftauf import work_state
    (home / "charters").mkdir(exist_ok=True); (home / "charters" / f"{role}.md").write_text("c")
    work_state.save(home, role, dict(version=1, initiative="x", role=role, tasks=[dict(id="t", deliverable="d", state=state)]))


def _idle_due(home, role):
    return {e["id"]: e["due"] for e in intentions.list_(home, role) if "due" in e}["idle-initiative"]


def test_open_lane_with_spare_budget_returns_at_the_open_lane_pace(tmp_path):
    home = tmp_path / "site"; home.mkdir(); _budget(home, 1000); _lane(home, "genome")
    _open(home, "genome", "w1"); _settle(home, "genome", "w1", 1000)
    assert _idle_due(home, "genome") == 1000 + yielding.OPEN_LANE_SECONDS


def test_unknown_budget_or_no_lane_keeps_the_slow_pace(tmp_path):
    for case in ("stale", "stale-edge", "future", "future-1", "missing", "low"):
        home = tmp_path / case; home.mkdir()
        if case == "stale": _budget(home, 10000, age=7200)
        elif case == "stale-edge": _budget(home, 10000, age=yielding.BUDGET_MAX_AGE + 1)
        elif case == "future": _budget(home, 10000, age=-7200)
        elif case == "future-1": _budget(home, 10000, age=-1)
        elif case == "low": _budget(home, 10000, remaining=0.04)
        elif case != "missing": _budget(home, 10000)
        _lane(home, "genome")
        _open(home, "genome", "w1"); _settle(home, "genome", "w1", 10000)
        assert _idle_due(home, "genome") == 10000 + yielding.DEFAULT_IDLE_SECONDS, case


def test_spare_budget_is_false_at_and_after_the_window_reset(tmp_path):
    # Reset-boundary experiment (wall DM 300130/300135): observed_at fresh, reset_at=1000.
    # Before this, spare_budget read True at 999, 1000 and 1001, so idle_delay scheduled the open-lane wake on expired evidence.
    home = tmp_path / "site"; home.mkdir(); _budget(home, 999, reset_at=1000)
    assert yielding.spare_budget(home, 999) is True
    assert yielding.spare_budget(home, 1000) is False
    assert yielding.spare_budget(home, 1001) is False
    _lane(home, "genome")
    assert yielding.idle_delay(home, "genome", 1000, yielding.DEFAULT_IDLE_SECONDS) == yielding.DEFAULT_IDLE_SECONDS


def _free_budget(home, now, age=0, role="genome", producer_age=0, **changes):
    row = dict(free=True, in_routes=True, verdict="FREE", observed_at=now - age)
    row.update(changes)
    model = "opencode-go/hy4-flash-free"
    write_json(home / "engine" / "budget.json",
               dict(schema=1, produced_at=now - producer_age, accounts={}, free_models={f"omp:{model}:-": row}))
    write_json(home / "engine" / "routes.json", {
        "version": 1, "env": {"OPENCODE_API_KEY": "test"},
        "roles": {role: [{"engine": "omp", "model": model, "free": True}]},
    })


def test_open_lane_with_a_fresh_free_route_uses_the_shorter_pace(tmp_path):
    # hy4-flash has no account window, so spare_budget is False while the route is live in routes.json.
    home = tmp_path / "site"; home.mkdir(); _free_budget(home, 1000); _lane(home, "genome")
    _open(home, "genome", "w1"); _settle(home, "genome", "w1", 1000)
    assert yielding.spare_budget(home, 1000) is False
    assert _idle_due(home, "genome") == 1000 + yielding.OPEN_LANE_SECONDS


def test_free_route_for_another_role_keeps_the_slow_pace(tmp_path):
    _free_budget(tmp_path, 1000, role="health")
    _open(tmp_path, "genome", "w1")
    _settle(tmp_path, "genome", "w1", 1000)
    assert _idle_due(tmp_path, "genome") == 1000 + yielding.DEFAULT_IDLE_SECONDS


def test_fresh_free_row_in_an_expired_budget_file_keeps_the_slow_pace(tmp_path):
    _free_budget(tmp_path, 1000, age=1, producer_age=901)
    _open(tmp_path, "genome", "w1")
    _settle(tmp_path, "genome", "w1", 1000)
    assert _idle_due(tmp_path, "genome") == 1000 + yielding.DEFAULT_IDLE_SECONDS


def test_malformed_route_config_still_settles_the_wake(tmp_path):
    _free_budget(tmp_path, 1000)
    write_json(tmp_path / "engine" / "routes.json", {"version": 1, "roles": {}, "retired": None})
    _open(tmp_path, "genome", "w1")
    _settle(tmp_path, "genome", "w1", 1000)
    assert yielding.receipt_path(tmp_path, "w1").exists()
    assert _idle_due(tmp_path, "genome") == 1000 + yielding.DEFAULT_IDLE_SECONDS


@pytest.mark.parametrize("changes,age", [
    ({"in_routes": False}, 0),
    ({"verdict": "RETIRED"}, 0),
    ({"free": False}, 0),
    ({}, yielding.BUDGET_MAX_AGE + 1),
    ({}, -1),
])
def test_free_route_that_is_not_live_keeps_the_slow_pace(tmp_path, changes, age):
    home = tmp_path / "site"; home.mkdir(); _free_budget(home, 10000, age=age, **changes); _lane(home, "genome")
    _open(home, "genome", "w1"); _settle(home, "genome", "w1", 10000)
    assert _idle_due(home, "genome") == 10000 + yielding.DEFAULT_IDLE_SECONDS


def test_idle_role_with_spare_budget_uses_the_shorter_idle_pace_and_without_spare_the_slow_one(tmp_path):
    spare, tight = tmp_path / "spare", tmp_path / "tight"
    spare.mkdir(); tight.mkdir(); _budget(spare, 1000); _budget(tight, 1000, remaining=0.04)
    for home in (spare, tight):
        _lane(home, "genome", state="done")                                      # no ready work: idle initiative only
        _open(home, "genome", "w1"); _settle(home, "genome", "w1", 1000)
    assert _idle_due(spare, "genome") == 1000 + yielding.SPARE_IDLE_SECONDS
    assert _idle_due(tight, "genome") == 1000 + yielding.DEFAULT_IDLE_SECONDS
    assert yielding.OPEN_LANE_SECONDS < yielding.SPARE_IDLE_SECONDS < yielding.DEFAULT_IDLE_SECONDS


def test_spare_floors_leave_room_to_spend_but_not_the_last_of_a_window(tmp_path):
    home = tmp_path / "site"; home.mkdir()
    _budget(home, 1000, remaining=0.12)
    assert yielding.spare_budget(home, 1000) is True                             # 5h 12% left >= 10%, 7d 12% >= 5%
    w = {"5h": dict(state="FRESH", observed_at=1000, remaining=0.5, reset_at=4600),
         "7d": dict(state="FRESH", observed_at=1000, remaining=0.04, reset_at=4600)}
    write_json(home / "engine" / "budget.json", dict(accounts=dict(a=dict(state="FRESH", windows=w))))
    assert yielding.spare_budget(home, 1000) is False                            # the weekly window is spent


def test_settle_survives_a_truncated_budget_file(tmp_path):
    # 2026-11-21 review of 4346a39f: a truncated engine/budget.json raised out of settlement after the
    # wall was written and the cursor advanced, so no receipt or idle intention was left. Bad budget
    # evidence reads as no spare budget and the role still settles on the 2 h pace.
    home = tmp_path / "site"; (home / "engine").mkdir(parents=True)
    (home / "engine" / "budget.json").write_text("{", encoding="utf-8")
    _open(home, "health", "wake-h-9")
    yielding.settle(home, "health", "wake-h-9", text="Work", result="changed", now=100, wall_writer=lambda *a: None)
    assert yielding.receipt_path(home, "wake-h-9").exists()
    idle = [e for e in intentions.list_(home, "health") if e.get("id") == yielding.IDLE_ID]
    assert idle and float(idle[0]["due"]) == 100 + yielding.DEFAULT_IDLE_SECONDS


def test_a_wake_that_only_verified_or_was_blocked_returns_to_the_slow_idle_pace(tmp_path):
    for result, expected in (("changed", yielding.SPARE_IDLE_SECONDS), ("verified", yielding.DEFAULT_IDLE_SECONDS),
                             ("blocked", yielding.DEFAULT_IDLE_SECONDS)):
        home = tmp_path / result; home.mkdir(); _budget(home, 1000); _lane(home, "genome", state="done")
        _open(home, "genome", "w1")
        yielding.settle(home, "genome", "w1", text="Work", result=result, now=1000, wall_writer=lambda *a: None)
        assert _idle_due(home, "genome") == 1000 + expected, result
    home = tmp_path / "open"; home.mkdir(); _budget(home, 1000); _lane(home, "genome")             # open work: fast whatever the result
    _open(home, "genome", "w1")
    yielding.settle(home, "genome", "w1", text="Work", result="verified", now=1000, wall_writer=lambda *a: None)
    assert _idle_due(home, "genome") == 1000 + yielding.OPEN_LANE_SECONDS


def test_verdict_answer_suppresses_the_reoffer_across_a_red_flap(tmp_path):
    """A verdict-coverage answer must also stop the hourly re-offer, not only the wake.

    2026-12-16 (operator, gpu-free): the answer covered the RED word until 2026-12-17
    06:57Z, yet a RED flap inside it re-armed ``reoffer-gpu-free`` for an hour later, and
    ``owed`` damped that wake anyway (same answered word). So the intention bought a wake
    that could only re-read the dossier. The answer's own recheck intention is the
    follow-up; the re-offer is redundant while it stands.
    """
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "flapping", max_age=900, subscribers=["genome"], reoffer=3600, now=10,
                            wake_on="state")
    signal_store.observe(home, "flapping", "RED", now=10, source="test")
    dispositions.set_disposition(home, "flapping", "known", "resolver", "answered the RED word",
                                 ttl=3600, now=20, coverage="verdict")
    signal_store.observe(home, "flapping", "GREEN", now=25, source="test")
    signal_store.observe(home, "flapping", "RED", now=30, source="test")   # a later turn, the same word
    _open(home, "genome", "wake-g-1"); _settle(home, "genome", "wake-g-1", 40)
    ids = _ids(home, "genome")
    assert "reoffer-flapping" not in ids
    assert "disposition-flapping" in ids


def test_another_roles_live_answer_is_not_reoffered_to_me(tmp_path):
    """2026-12-19: budget duties moved to steward (charter 2026-11-20) but the signal kept
    re-offering to senses, so a senses wake was spent redisposing a spent 5h window steward had
    answered 3 min earlier. The owner's recheck is the path back; a second re-offer under
    another subscriber buys only a dossier re-read. Both halves are checked: settle must not
    re-arm the intention, and owed.check must not owe the wake on the standing edge.
    """
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "budget-claude", max_age=900, subscribers=["senses", "steward"], reoffer=3600, now=10)
    signal_store.observe(home, "budget-claude", "RED", now=10, source="test", reason="5h LOW (100% used)")
    dispositions.set_disposition(home, "budget-claude", "known", "steward", "spent window, resets 06:30Z",
                                 ttl=7200, now=20)
    _open(home, "senses", "wake-s-1"); _settle(home, "senses", "wake-s-1", 30)
    assert "reoffer-budget-claude" not in _ids(home, "senses")
    snap = owed.check(home, "senses", now=31)
    assert "signal:budget-claude" not in snap.reasons and "budget-claude" in snap.damped


def test_a_turn_after_the_answer_still_owes_and_reoffers(tmp_path):
    # Counterexample that must stay owed: a new RED after the answer is an incident it never saw.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "budget-claude", max_age=900, subscribers=["senses", "steward"], reoffer=3600, now=10)
    signal_store.observe(home, "budget-claude", "RED", now=10, source="test", reason="5h LOW (100% used)")
    dispositions.set_disposition(home, "budget-claude", "known", "steward", "answered this turn", ttl=7200, now=20)
    signal_store.observe(home, "budget-claude", "GREEN", now=25, source="test")
    signal_store.observe(home, "budget-claude", "RED", now=30, source="test", reason="7d LOW (95% used)")
    snap = owed.check(home, "senses", now=31)
    assert "signal:budget-claude" in snap.reasons
    _open(home, "senses", "wake-s-1"); _settle(home, "senses", "wake-s-1", 32)
    assert "reoffer-budget-claude" in _ids(home, "senses")


def test_the_owners_own_recheck_is_never_damped_by_its_answer(tmp_path):
    # steward answered; its wake at recheck_at is the one that renews or clears the answer.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "budget-claude", max_age=900, subscribers=["senses", "steward"], reoffer=3600, now=10)
    signal_store.observe(home, "budget-claude", "RED", now=10, source="test", reason="5h LOW (100% used)")
    dispositions.set_disposition(home, "budget-claude", "known", "steward", "spent window", ttl=7200, now=20)
    snap = owed.check(home, "steward", now=21)
    assert "signal:budget-claude" in snap.reasons
    _open(home, "steward", "wake-t-1"); _settle(home, "steward", "wake-t-1", 22)
    due = {e["id"]: e["due"] for e in intentions.list_(home, "steward") if "due" in e}
    assert due["disposition-budget-claude"] == 20 + 7200
    assert "reoffer-budget-claude" not in _ids(home, "steward")


def test_a_cooled_free_route_is_no_evidence_for_the_short_idle_pace(tmp_path):
    # has_free_route(require_slot=False) skipped the cooling check, so a free route in a
    # provider cool-off (a 429 or a hard-cap penalty) still bought the 30 min idle pace.
    home = tmp_path / "site"; home.mkdir(); _free_budget(home, 1000); _lane(home, "genome")
    _open(home, "genome", "w1"); _settle(home, "genome", "w1", 1000)
    from mishe_tauftauf import engine_router
    key = "omp:opencode-go/hy4-flash-free:-"
    write_json(home / "engine" / "routing-state.json", {"cooling": {key: 10_000_000}})
    assert engine_router.has_free_route(home, "genome", now=1000, require_slot=False) is False
    assert yielding.idle_delay(home, "genome", 1000, yielding.DEFAULT_IDLE_SECONDS) == yielding.DEFAULT_IDLE_SECONDS


def test_reoffer_note_carries_the_exact_disposition_command(tmp_path):
    # A generic "investigate or disposition it" note left a resolver writing its answer in
    # wall prose while signal-coverage stayed RED; after a DM with the literal command three
    # owners recorded dispositions within 20 min (2026-12-31 wake-health). The re-offer note
    # now names the owner and the command so the wake is executable on its own.
    home = tmp_path / "site"; home.mkdir()
    signal_store.register(home, "household-mouth", max_age=900, subscribers=["senses"], reoffer=3600, now=10)
    signal_store.observe_unknown(home, "household-mouth", now=10,
                                 reason="quiet room, nothing to judge, not a fault", source="test")
    _open(home, "senses", "wake-s-1"); _settle(home, "senses", "wake-s-1", 20)
    rows = {e["id"]: e for e in intentions.list_(home, "senses")}
    note = rows["reoffer-household-mouth"]["note"]
    assert "mishe disposition set household-mouth known --owner senses" in note
    assert "--evidence" in note and "--ttl-hours" in note


def test_a_free_route_without_provider_credential_is_no_capacity(tmp_path, monkeypatch):
    # openrouter free routes stayed in the roster with OPENROUTER_API_KEY unset: the ledger
    # called them FREE and has_free_route counted them as capacity, while admission refused
    # them "provider credential unavailable" and the wake ended waiting (2026-12-21).
    home = tmp_path / "site"; home.mkdir()
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "omp-agent"))
    model = "openrouter/baidu/ernie-5.5-flash-preview:free"
    row = dict(free=True, in_routes=True, verdict="FREE", observed_at=1000)
    write_json(home / "engine" / "budget.json",
               dict(schema=1, produced_at=1000, accounts={}, free_models={f"omp:{model}:-": row}))
    write_json(home / "engine" / "routes.json", {
        "version": 1, "env": {}, "hard_timeout_s": 4200,
        "roles": {"genome": [{"engine": "omp", "model": model, "free": True, "max_parallel": 3}]},
    })
    from mishe_tauftauf import engine_router
    assert engine_router.has_free_route(home, "genome", now=1000, require_slot=False) is False
    assert engine_router.has_free_route(home, "genome", now=1000, require_slot=True) is False
    _lane(home, "genome"); _open(home, "genome", "w1"); _settle(home, "genome", "w1", 1000)
    assert _idle_due(home, "genome") == 1000 + yielding.DEFAULT_IDLE_SECONDS

"""checks/wake-starvation.py: repeated unserved wake skips and stale replay backlog.

2026-12-18 00:00-02:40Z: promotion holds fenced queued wakes repeatedly, 13 roles skipped
9-17 times each while pending replays waited 20+ min behind saturated slots.
"""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wake_starvation", REPO / "checks/wake-starvation.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = 2000000.0


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_missing_ledgers_are_green(tmp_path):
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 0 and "0 unserved skip" in text and "no pending replays" in text


def test_one_burst_under_threshold_is_green(tmp_path):
    _write(tmp_path / "wake-skip-ledger.json",
           {f"role-{i}": NOW - 60 - i for i in range(5)})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 0 and "5 unserved skip" in text


def test_unchanged_skip_stamps_are_not_counted_again(tmp_path):
    skips = {f"role-{i}": NOW - 60 for i in range(5)}
    _write(tmp_path / "wake-skip-ledger.json", skips)
    assert check.evaluate(tmp_path, NOW)[0] == 0
    code, text = check.evaluate(tmp_path, NOW + 120)
    assert code == 0 and "5 unserved skip" in text


def test_ten_skips_in_an_hour_turns_red(tmp_path):
    skips = {f"role-{i}": NOW - 60 - i for i in range(10)}
    _write(tmp_path / "wake-skip-ledger.json", skips)
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 2 and "10 unserved wake skips" in text and "role-0=1" in text


def test_skips_older_than_window_are_pruned(tmp_path):
    _write(tmp_path / "wake-skip-ledger.json", {f"r{i}": NOW - 4000 for i in range(12)})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 0 and "0 unserved skip" in text


def test_new_stamps_between_samples_accumulate_into_red(tmp_path):
    skips = {f"r{i}": NOW - 4000 for i in range(12)}
    _write(tmp_path / "wake-skip-ledger.json", skips)
    assert check.evaluate(tmp_path, NOW)[0] == 0          # first sample: old stamps pruned
    # In the hour, each role skips again at a newer stamp (the 02:41 burst).
    _write(tmp_path / "wake-skip-ledger.json", {f"r{i}": NOW - 10 for i in range(10)})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 2


def test_old_pending_replay_turns_red(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"health": NOW - 1801})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 2 and "health" in text and "1801s" in text


def test_fresh_pending_replay_is_green(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"health": NOW - 600})
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 0 and "1 pending replay" in text and "oldest health 600s" in text


def test_corrupt_ledger_or_state_is_unknown(tmp_path):
    (tmp_path / "wake-skip-ledger.json").write_text("{not json", encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 3 and "UNKNOWN" in text
    (tmp_path / "wake-skip-ledger.json").unlink()
    (tmp_path / "wake-replay-ledger.json").write_text('{"health": "soon"}', encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 3 and "UNKNOWN" in text
    (tmp_path / "wake-replay-ledger.json").unlink()
    (tmp_path / "checks").mkdir()
    (tmp_path / "checks" / check.STATE_NAME).write_text("[]", encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW)
    assert code == 3 and "state" in text


def _evidence(**rows):
    """``role -> {"state", "started_at"}`` as the check's systemd reader returns it."""
    return lambda roles: {role: rows[role] for role in roles}


def test_pending_replay_detail_names_live_and_dead_wake_units(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"pub": NOW - 900, "rust-plan": NOW - 1801})
    evidence = _evidence(pub={"state": "activating", "started_at": "unknown"},
                         **{"rust-plan": {"state": "not-live:inactive", "started_at": "unknown"}})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000)
    assert code == 2
    assert "wake units: pub=activating, rust-plan=not-live:inactive" in text
    # Its state alone cannot establish whether it ran before systemd collected it.
    assert "retained start history for rust-plan is unknown" in text


def test_pending_replay_with_only_an_older_unit_start_names_no_post_stamp_start(tmp_path):
    """An older last run means no post-stamp start is recorded at this sample.

    Genome measured the slot queue as the cause of the 2026-12-18 RED, and the detail
    named it unconditionally. A unit with no process is not live in that queue, while its
    old retained timestamp does not prove a new start after this replay stamp.
    """
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 1900})
    evidence = _evidence(novice={"state": "not-live:inactive", "started_at": str(2_500_000_000)})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000)
    assert code == 2
    assert "no post-stamp start is recorded for wake unit(s) novice" in text
    assert "nothing is queued for a slot" in text
    assert "crowded routing candidate" not in text


def test_a_unit_that_started_after_its_stamp_and_left_points_to_its_journal(tmp_path):
    """2026-12-18 08:03Z: novice's replay aged 3121 s was read as "did not start".

    systemd's journal shows the start at 08:03:55 and completion at 08:04:27. Unit state
    after completion has lost its timestamps, so a retained start cannot prove whether it
    completed or was refused.
    """
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 3121})
    boot = NOW - 5000.0
    evidence = _evidence(novice={"state": "not-live:no-process", "started_at": str(1_909_000_000)})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=boot)
    assert code == 2
    assert "novice started after the stamp but is no longer live" in text
    assert "inspect its journal for completion or admission refusal" in text


def test_a_unit_whose_last_start_precedes_the_stamp_has_no_post_stamp_start(tmp_path):
    """A retained older run means no post-stamp start is recorded."""
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 1900})
    boot = NOW - 5000.0
    evidence = _evidence(novice={"state": "not-live:inactive", "started_at": str(2_500_000_000)})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=boot)
    assert code == 2
    assert "no post-stamp start is recorded for wake unit(s) novice" in text
    assert "refused" not in text


def test_without_a_boot_epoch_a_dead_unit_is_unknown_not_a_dead_start_path(tmp_path):
    """A monotonic start time on another clock cannot prove a start, so claim neither."""
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 1900})
    evidence = _evidence(novice={"state": "not-live:inactive", "started_at": "10"})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=0.0)
    assert code == 2
    assert "retained start history for novice is unknown" in text
    assert "did not start" not in text

def test_a_start_ledger_stamp_after_the_replay_fills_in_collected_start_history(tmp_path):
    """systemd zeroes the timestamp once it collects a completed unit's state.

    2026-12-18 11:39Z: field-review and system1 had pending replays from 11:18:5xZ, units
    inactive with ``InactiveExitTimestampMonotonic=0``, and fresh starts at 11:41:10Z in
    wake-start-ledger.json while their units were activating again. Without the ledger the
    detail called the history unknown; a stamp newer than the replay proves a start was
    requested after the skip and routes the resolver to the unit's journal.
    """
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 1900})
    evidence = _evidence(novice={"state": "not-live:inactive", "started_at": "unknown"})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000,
                               start_ledger={"novice": NOW - 60})
    assert code == 2
    assert "novice started after the stamp but is no longer live" in text
    assert "retained start history for novice is unknown" not in text


def test_a_start_ledger_stamp_before_the_replay_leaves_the_history_unknown(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 1900})
    evidence = _evidence(novice={"state": "not-live:inactive", "started_at": "unknown"})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000,
                               start_ledger={"novice": NOW - 2500})
    assert code == 2
    assert "retained start history for novice is unknown" in text
    assert "started after the stamp" not in text


def test_malformed_systemd_start_time_is_unknown(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 1900})
    evidence = _evidence(novice={"state": "not-live:inactive", "started_at": "broken"})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000)
    assert code == 2
    assert "retained start history for novice is unknown" in text
    assert "no post-stamp start is recorded" not in text


def test_pending_replay_with_a_live_unit_names_the_slot_queue(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"pub": NOW - 1900})
    evidence = _evidence(pub={"state": "activating", "started_at": str(int(5000 + 100))})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000)
    assert code == 2
    assert "queued for a dispatch slot or a crowded routing candidate" in text
    # The recorded state and how long the unit has been up distinguish a merely old
    # start from a genuinely stuck wait (docs/health 2026-12-18 12:22Z: live 20 min
    # while their start-ledger entries were 12 min newer).
    assert "pub (activating, unit up since" in text


def test_pending_replay_behind_a_promotion_hold_names_the_hold(tmp_path):
    """2026-12-18 19:41:41Z: seven units skipped on a promotion hold written 19:15:31Z.

    The cause line named only the slot queue, so a resolver would size the queue or the
    router and never the fence that held every start back for 26 min.
    """
    _write(tmp_path / "wake-replay-ledger.json", {"docs": NOW - 1900})
    evidence = _evidence(docs={"state": "not-live:inactive", "started_at": "unknown"})
    (tmp_path / "hold").write_text(
        "promotion: short activation hold; wakes resume automatically\n"
        "pid=2878032 started=1797621331\n", encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence)
    assert code == 2
    assert "a promotion hold written" in text and "writer pid 2878032" in text
    assert "not a slot or routing refusal" in text


def test_a_manual_hold_is_named_as_such_not_as_a_promotion(tmp_path):
    """Only the prefix separates an auto-cleared promotion hold from an indefinite one."""
    _write(tmp_path / "wake-replay-ledger.json", {"docs": NOW - 1900})
    evidence = _evidence(docs={"state": "not-live:inactive", "started_at": "unknown"})
    (tmp_path / "hold").write_text("operator pause\n", encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence)
    assert code == 2
    assert "a manual or boot-guard hold written" in text and "no named writer" in text


def test_no_hold_file_adds_no_hold_claim(tmp_path):
    """The old fallback asserted "not behind a hold" without reading one; now it is silent."""
    _write(tmp_path / "wake-replay-ledger.json", {"pub": NOW - 1900})
    evidence = _evidence(pub={"state": "activating", "started_at": "unknown"})
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence)
    assert code == 2
    assert "hold" not in text
    assert "queued for a dispatch slot or a crowded routing candidate" in text


def test_pending_replay_unit_state_failure_is_unknown_not_red(tmp_path):
    _write(tmp_path / "wake-replay-ledger.json", {"health": NOW - 600})
    code, text = check.evaluate(tmp_path, NOW, boot_epoch=NOW - 5000,
                                unit_evidence=lambda roles: (_ for _ in ()).throw(RuntimeError("no systemd")))
    assert code == 0
    assert "oldest health 600s" in text and "wake units: health=unknown" in text


def test_wake_unit_evidence_parses_regardless_of_property_order(tmp_path, monkeypatch):
    """systemd prints MainPID before Id; the parser must key each property to its unit."""
    import subprocess

    prefix = check.wake.wake_prefix(tmp_path)
    stdout = (
        f"MainPID=4242\nId={prefix}-wake@pub.service\nActiveState=activating\n"
        f"LoadState=loaded\nInactiveExitTimestampMonotonic=266773579089\n\n"
        f"MainPID=0\nId={prefix}-wake@health.service\nActiveState=activating\n"
        f"LoadState=loaded\nInactiveExitTimestampMonotonic=0\n"
    )
    monkeypatch.setattr(check.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout, ""))
    evidence = check._wake_unit_evidence(tmp_path, ["pub", "health", "docs"])
    assert evidence["pub"] == {"state": "activating", "started_at": "266773579089"}
    assert evidence["health"] == {"state": "not-live:no-process", "started_at": "unknown"}
    assert evidence["docs"] == {"state": "unknown", "started_at": "unknown"}


def test_wake_unit_evidence_reports_a_missing_unit_as_unknown(tmp_path, monkeypatch):
    """A prefix naming no unit is an unresolved name, not an inactive unit.

    ``systemctl show`` prints Id= for a nonexistent unit (LoadState=not-found, inactive,
    MainPID=0), so without LoadState the misresolved name read as confident evidence.
    """
    import subprocess

    prefix = check.wake.wake_prefix(tmp_path)
    stdout = (
        f"MainPID=0\nId={prefix}-wake@pub.service\nActiveState=inactive\n"
        f"LoadState=not-found\nInactiveExitTimestampMonotonic=0\n\n"
        f"MainPID=0\nId={prefix}-wake@docs.service\nActiveState=inactive\n"
        f"LoadState=loaded\nInactiveExitTimestampMonotonic=0\n"
    )
    monkeypatch.setattr(check.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout, ""))
    evidence = check._wake_unit_evidence(tmp_path, ["pub", "docs"])
    assert evidence["pub"] == {"state": "unknown", "started_at": "unknown"}
    assert evidence["docs"] == {"state": "not-live:inactive", "started_at": "unknown"}


def _ledger(home: Path, rows) -> None:
    path = home / "engine" / "routing-ledger.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _span(wake: str, start: float, end: float | None) -> list[dict]:
    rows = [{"event": "select", "wake": wake, "at": start}]
    if end is not None:
        rows.append({"event": "outcome", "wake": wake, "at": end})
    return rows


def _stamped_red(tmp_path, role="pub"):
    """A RED on an aged replay whose unit is live, so the cause ends on the queue sentence."""
    _write(tmp_path / "wake-replay-ledger.json", {role: NOW - 1900})
    _write(tmp_path / "wake-concurrency.json", {"max": 2})
    return check.evaluate(tmp_path, NOW,
                          unit_evidence=_evidence(**{role: {"state": "activating",
                                                          "started_at": "unknown"}}),
                          boot_epoch=NOW - 5000)


def test_a_wait_behind_a_full_slot_set_is_named_from_the_stamp_to_the_start(tmp_path):
    """Both slots busy for the whole wait: the queue is confirmed, not merely the stamp."""
    _ledger(tmp_path, _span("wake-a-1", NOW - 2600, NOW - 100)
            + _span("wake-b-2", NOW - 2500, NOW - 50))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "1 of 1 waited with all 2 slots held at some instant" in text
    assert "queued for a dispatch slot or a crowded routing candidate" in text


def test_a_free_span_replaces_the_queue_claim(tmp_path):
    """No slot was held while the replay waited, so the queue alone does not explain it.

    The queue sentence is replaced rather than kept beside the number: a resolver
    who reads "queued for a dispatch slot" after "0 of 1" would size the wrong
    thing.
    """
    _ledger(tmp_path, _span("wake-a-1", NOW - 2600, NOW - 2300))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "0 of 1 waited with all 2 slots held" in text
    assert "a routing or model choice, not the queue, is the candidate" in text
    assert "queued for a dispatch slot" not in text


def test_missing_outcome_is_unknown_load_not_a_full_slot_set(tmp_path):
    """A selected wake with no outcome has no known end; it must not inflate the count.

    The count is a lower bound: an uncounted wake may have held the slot, so with one
    open-ended wake and no closed span the occupancy is unknown, not "a free span",
    and no full-queue verdict is returned either.
    """
    _ledger(tmp_path, _span("wake-a-1", NOW - 2600, None))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "dispatch occupancy while the 1 pending replay(s) waited is unknown" in text
    assert "1 selected wake(s) with no outcome row are not counted" in text
    assert "queued for a dispatch slot" in text


def test_a_closed_span_that_ended_before_the_stamp_is_no_load(tmp_path):
    """The measured count is the span rule, not "a ledger exists": an idle hour reads 0 of 2."""
    _ledger(tmp_path, _span("wake-a-1", NOW - 3000, NOW - 2900))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "0 of 1 waited with all 2 slots held" in text


def test_unreadable_ledger_makes_no_occupancy_claim(tmp_path):
    """No ledger is UNKNOWN: the cause keeps the old sentence and asserts nothing about slots."""
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "dispatch occupancy while" not in text
    assert "queued for a dispatch slot or a crowded routing candidate" in text


def test_spans_covering_no_whole_second_are_unknown_load_not_a_full_slot_set(tmp_path):
    """Review finding on 9fabe6b75: [] occupancy read as 0 == 0 and claimed a full queue.

    ``occupancy_at`` drops a span unless it covers a whole second; a fast wake whose
    select and outcome share one second yields []. The old code then took
    ``full == len(held)`` (0 == 0) and returned "every one of the 0 pending replay(s)
    started with all 2 slots held" with True, so the cause blamed the queue.
    """
    _ledger(tmp_path, _span("wake-a-1", NOW - 2600, NOW - 2600)
            + _span("wake-b-2", NOW - 2500, NOW - 2500))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "every one of the 0 pending replay(s)" not in text
    assert "dispatch occupancy while the 1 pending replay(s) waited is unknown" in text
    assert "queued for a dispatch slot" in text


def test_open_ended_wake_with_a_closed_span_is_no_free_span_verdict(tmp_path):
    """One closed span plus one uncounted wake: the count is a lower bound, not a free span.

    ``occupancy_at`` counts closed spans only, so with wake-a closed at 0 held and wake-b
    open-ended the old code returned "a slot was open" and False, replacing the queue claim
    on a count that may miss wake-b holding both slots.
    """
    _ledger(tmp_path, _span("wake-a-1", NOW - 2600, NOW - 2300)
            + _span("wake-b-2", NOW - 2500, None))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "a routing or model choice, not the queue, is the candidate" not in text
    assert "0 of 1 waited with all 2 slots held at some instant" in text
    assert "1 selected wake(s) with no outcome row are not counted" in text
    assert "queued for a dispatch slot" in text


def test_open_ended_wake_keeps_even_full_closed_occupancy_unknown(tmp_path):
    """A closed full count is still a lower bound when another selected wake is open."""
    _ledger(tmp_path, _span("wake-a-1", NOW - 2000, NOW - 1800)
            + _span("wake-b-2", NOW - 2000, NOW - 1800)
            + _span("wake-c-3", NOW - 1950, None))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "1 of 1 waited with all 2 slots held at some instant" in text
    assert "1 selected wake(s) with no outcome row are not counted" in text
    assert "queued for a dispatch slot" in text
    # The full closed set must not stand alone as a free-span verdict either way.
    assert "no pending replay waited with a full slot set" not in text


def test_the_measured_wait_ends_at_the_replayed_units_own_start(tmp_path):
    """2026-12-19 02:05Z: a stamp inside a pre-hold wait read 2 of 5 held, naming nothing.

    The stamp was the earlier unit's start (01:09:36); the replay actually waited
    01:41:10 -> 02:11:32 at 5 of 5. Measured from the stamp to the replayed unit's own
    start, the full span is named with the holder that ran through it.
    """
    stamp = NOW - 1900
    _write(tmp_path / "wake-replay-ledger.json", {"senses": stamp})
    _write(tmp_path / "wake-concurrency.json", {"max": 2})
    _ledger(tmp_path, _span("wake-health-1797642000000000000", stamp + 100, stamp + 1700)
            + _span("wake-other-1797642001000000000", stamp + 120, stamp + 300))
    boot = NOW - 5000
    started = int((stamp + 1800 - boot) * 1_000_000)
    code, text = check.evaluate(
        tmp_path, NOW,
        unit_evidence=lambda roles: {r: {"state": "active", "started_at": str(started)}
                                     for r in roles},
        boot_epoch=boot)
    assert code == 2
    assert "senses waited 30 min (max 2 of 2 held)" in text
    assert "held by health (27 min)" in text
    assert f"started at {check._fmt_clock(stamp + 1800)}" in text


def test_a_live_queued_unit_does_not_end_the_wait_at_its_unit_start(tmp_path):
    """2026-12-19 11:45Z: docs unit activated 11:26:16 and was still waiting for a slot
    19 min later, but the detail said it had "started at 11:26:16Z" (42 min wait). A
    live unit with a pending replay has not acquired its slot (the replay clears only
    after that), so its wait runs to now; only a unit that has left bounds it.
    """
    stamp = NOW - 3600
    _write(tmp_path / "wake-replay-ledger.json", {"docs": stamp})
    _write(tmp_path / "wake-concurrency.json", {"max": 2})
    _ledger(tmp_path, _span("wake-health-1797642000000000000", stamp + 100, NOW - 1)
            + _span("wake-other-1797642001000000000", stamp + 120, NOW - 1))
    boot = NOW - 5000
    started = int((stamp + 1800 - boot) * 1_000_000)
    code, text = check.evaluate(
        tmp_path, NOW,
        unit_evidence=lambda roles: {r: {"state": "activating", "started_at": str(started)}
                                     for r in roles},
        boot_epoch=boot)
    assert code == 2
    assert "docs waited 60 min (max 2 of 2 held)" in text
    assert "started at" not in text


def test_an_idle_window_with_no_closed_span_is_a_measured_zero(tmp_path):
    """0860bad9b dropped 92ab7889d's measured zero when spans is empty and nothing is uncounted.

    The ledger was read and no selected wake is in the window: with no open-ended wake
    the count is exact, so 0 of N held is a free span, not UNKNOWN. ``held = ... if spans
    else []`` reported UNKNOWN instead and kept the queue claim on an idle dispatch.
    """
    _ledger(tmp_path, _span("wake-a-1", NOW - 100000, NOW - 99000))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "0 of 1 waited with all 2 slots held" in text
    assert "a routing or model choice, not the queue, is the candidate" in text


def test_no_closed_span_with_an_open_ended_wake_is_unknown_not_a_measured_zero(tmp_path):
    """The other half of the same branch: an uncounted wake makes the count a lower bound.

    92ab7889d made this UNKNOWN; 0860bad9b's ``if spans else []`` must not turn it back
    into a free span or a full-queue verdict.
    """
    _ledger(tmp_path, _span("wake-a-1", NOW - 2600, None))
    code, text = _stamped_red(tmp_path)
    assert code == 2
    assert "dispatch occupancy while the 1 pending replay(s) waited is unknown" in text
    assert "1 selected wake(s) with no outcome row are not counted" in text
    assert "queued for a dispatch slot" in text


def test_the_named_wait_is_the_longest_not_the_first_role(tmp_path):
    """The pending map is iterated in role order, so waits[0] was whichever role sorts first.

    ``aaa`` is younger than ``zzz`` but sorts first; the sentence is meant to describe
    the oldest wait the RED is about, so it must name ``zzz``.
    """
    _write(tmp_path / "wake-replay-ledger.json", {"aaa": NOW - 1850, "zzz": NOW - 1980})
    _write(tmp_path / "wake-concurrency.json", {"max": 5})
    _ledger(tmp_path, _span("wake-a-1", NOW - 2600, NOW - 400))
    code, text = check.evaluate(tmp_path, NOW,
                                unit_evidence=_evidence(aaa={"state": "activating",
                                                             "started_at": "unknown"},
                                                        zzz={"state": "activating",
                                                             "started_at": "unknown"}),
                                boot_epoch=NOW - 5000)
    assert code == 2
    assert "zzz waited 33 min" in text
    assert "aaa waited" not in text


def test_a_wait_older_than_the_ledger_window_is_not_called_a_free_span(tmp_path):
    """A 25 h-old stamp had no span to pair, and its seconds read 0 from the ledger window.

    ``select_spans`` drops a select older than 24 h without counting it open-ended, and
    ``occupancy_at`` reads 0 for any second before that window, so a wait whose whole
    span sat outside the window reported "the replay waits while a slot was open at its
    stamp" off a ledger whose oldest row was 24 h newer (reproduced 2026-12-19).
    """
    _write(tmp_path / "wake-replay-ledger.json", {"pub": NOW - 25 * 3600})
    _write(tmp_path / "wake-concurrency.json", {"max": 2})
    _ledger(tmp_path, _span("wake-a-1", NOW - 27 * 3600, NOW - 26 * 3600))
    code, text = check.evaluate(tmp_path, NOW,
                                unit_evidence=_evidence(pub={"state": "activating",
                                                             "started_at": "unknown"}),
                                boot_epoch=NOW - 5000)
    assert code == 2
    assert "1 wait(s) started before the 24 h ledger window" in text
    assert "not the queue, is the candidate" not in text
    assert "the queue alone does not explain it" not in text


def test_a_wait_inside_the_window_still_reports_a_measured_free_span(tmp_path):
    """The window guard must not swallow the ordinary case: a 40 min wait is fully measured."""
    _write(tmp_path / "wake-replay-ledger.json", {"pub": NOW - 2400})
    _write(tmp_path / "wake-concurrency.json", {"max": 2})
    _ledger(tmp_path, _span("wake-a-1", NOW - 2600, NOW - 2400))
    code, text = check.evaluate(tmp_path, NOW,
                                unit_evidence=_evidence(pub={"state": "activating",
                                                             "started_at": "unknown"}),
                                boot_epoch=NOW - 5000)
    assert code == 2
    assert "ledger window" not in text
    assert "not the queue, is the candidate" in text


def test_a_span_selected_before_the_window_still_counts_while_running_inside_it(tmp_path):
    """A wake selected just before the 24 h boundary was dropped even while running into the window.

    ``select_spans`` skipped any select at or before the boundary, so a replay
    stamped minutes after it read 0 of 2 held while two wakes that crossed the
    boundary still held both slots (live ledger 2026-12-19: 5 spans crossed the
    boundary, the longest running 20 min into the window). Its wait read as a
    measured free span and replaced the queue claim.
    """
    boundary = NOW - 24 * 3600
    stamp = boundary + 300
    _write(tmp_path / "wake-replay-ledger.json", {"pub": stamp})
    _write(tmp_path / "wake-concurrency.json", {"max": 2})
    _ledger(tmp_path, _span("wake-a-1", boundary - 100, boundary + 600)
            + _span("wake-b-2", boundary - 50, boundary + 400))
    code, text = check.evaluate(tmp_path, NOW,
                                unit_evidence=_evidence(pub={"state": "activating",
                                                             "started_at": "unknown"}),
                                boot_epoch=NOW - 5000)
    assert code == 2
    assert "1 of 1 waited with all 2 slots held at some instant" in text
    assert "no pending replay waited with a full slot set" not in text
    assert "not the queue, is the candidate" not in text


def test_a_wait_that_ended_before_the_window_is_unmeasured_not_a_zero(tmp_path):
    """A unit started 25.5 h ago, a stamp 26 h ago: the wait lies wholly outside the window.

    Its seconds all read 0 from ``occupancy_at``, so it must not be reported as a measured
    zero, a routing candidate, or a free-slot verdict.
    """
    boot = NOW - 200000
    _write(tmp_path / "wake-replay-ledger.json", {"pub": NOW - 26 * 3600})
    _write(tmp_path / "wake-concurrency.json", {"max": 2})
    _ledger(tmp_path, _span("wake-a-1", NOW - 27 * 3600, NOW - 26.8 * 3600)
            + _span("wake-b-1", NOW - 3600, NOW - 1800))
    mono = str(int((NOW - 25.5 * 3600 - boot) * 1e6))
    code, text = check.evaluate(tmp_path, NOW,
                                unit_evidence=_evidence(pub={"state": "active",
                                                             "started_at": mono}),
                                boot_epoch=boot)
    assert "0 of 2 held" not in text
    assert "pub waited" not in text
    assert "1 wait(s) ended before the 24 h ledger window and are not measured" in text
    assert "the replay waits while a slot was open" not in text
    assert "the queue alone does not explain it" not in text


def _release_hold(tmp_path, *, sha, start, end, name="record.json"):
    rel = tmp_path / "work" / "releases"
    rel.mkdir(parents=True, exist_ok=True)
    path = rel / name
    _write(path, {
        "phase": "delivered", "sha": sha, "delivered_at": end,
        "lock_wait": {"hold_started_at": start, "acquired_at": end - 30},
    })
    return path


def test_released_promotion_hold_names_the_fence_for_a_queued_replay(tmp_path):
    """2026-12-19 21:31-21:57Z: promotion 4b2fb8a1 fenced starts 25.7 min for a hard-capped wake.

    The hold file was gone when the check sampled, so the pending replay was reported as a
    dispatch-slot queue. The record's ``lock_wait`` window still proves the fence.
    """
    _write(tmp_path / "wake-replay-ledger.json", {"docs": NOW - 1900})
    evidence = _evidence(docs={"state": "activating", "started_at": str(int(5100 * 1_000_000))})
    _release_hold(tmp_path, sha="4b2fb8a172b522d12678ac7c34b5f0d9d365c63f",
                  start=NOW - 1800, end=NOW - 60)
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000)
    assert code == 2
    assert "promotion 4b2fb8a172b5 fenced new wakes" in text
    assert "29 min" in text
    assert "the fence, not a dispatch slot or routing refusal, delayed it" in text
    assert "a promotion activation hold fenced every new wake start while the replay waited" in text
    assert "queued for a dispatch slot or a crowded routing candidate" not in text


def test_hold_covering_a_minority_of_a_long_wait_is_not_called_the_sole_cause(tmp_path):
    """2026-12-20: novice's replay waited 36 min while promotion 93d7b6b46bae fenced 7 min.

    The old check saw any overlap and concluded "the fence, not a dispatch slot or routing
    refusal, delayed it"; the split now names the minutes before, during and after the hold.
    """
    _write(tmp_path / "wake-replay-ledger.json", {"novice": NOW - 2160})
    evidence = _evidence(novice={"state": "activating", "started_at": str(int(5000 * 1_000_000))})
    _release_hold(tmp_path, sha="93d7b6b46bae1c19d963e2cc18d6aac92319f53a",
                  start=NOW - 990, end=NOW - 570)
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000)
    assert code == 2
    assert "promotion 93d7b6b46bae" in text
    assert "overlapped that hold only 7 min" in text
    assert "so the hold is not the sole cause" in text
    assert "the fence, not a dispatch slot or routing refusal, delayed it" not in text
    assert "a promotion activation hold fenced every new wake start while the replay waited" not in text
    assert "queued for a dispatch slot or a crowded routing candidate" in text


def test_promotion_hold_that_ended_before_the_replay_stamp_is_not_named(tmp_path):
    """Only a hold overlapping the replay's wait explains it; an earlier delivery does not."""
    _write(tmp_path / "wake-replay-ledger.json", {"docs": NOW - 1900})
    evidence = _evidence(docs={"state": "activating", "started_at": str(int(5100 * 1_000_000))})
    _release_hold(tmp_path, sha="4b2fb8a172b522d12678ac7c34b5f0d9d365c63f",
                  start=NOW - 5000, end=NOW - 2500)
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000)
    assert code == 2
    assert "promotion 4b2fb8a172b5" not in text
    assert "queued for a dispatch slot or a crowded routing candidate" in text


def test_malformed_release_record_does_not_hide_the_replay_red(tmp_path):
    """An unreadable promotion record proves no hold and must not turn the reading UNKNOWN."""
    _write(tmp_path / "wake-replay-ledger.json", {"docs": NOW - 1900})
    evidence = _evidence(docs={"state": "activating", "started_at": str(int(5100 * 1_000_000))})
    rel = tmp_path / "work" / "releases"
    rel.mkdir(parents=True)
    (rel / "torn.json").write_text("{not json", encoding="utf-8")
    code, text = check.evaluate(tmp_path, NOW, unit_evidence=evidence, boot_epoch=NOW - 5000)
    assert code == 2
    assert "promotion " not in text
    assert "queued for a dispatch slot or a crowded routing candidate" in text

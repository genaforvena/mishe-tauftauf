"""The shadow wake-gate log: one start row and one end row per wake, never a decision."""
from __future__ import annotations

import json

from mishe_tauftauf import wake_gate_log, yielding
from mishe_tauftauf.owed import Snapshot


def _snap(reasons, revs=None):
    return Snapshot(reasons=list(reasons), signal_revs=dict(revs or {}))


def _rows(home):
    return [json.loads(line) for line in wake_gate_log.log_path(home).read_text().splitlines()]


def _settle(home, key, result):
    path = yielding.receipt_path(home, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"key": key, "result": result}))


def test_hash_ignores_message_bodies_and_order(tmp_path):
    a = wake_gate_log.dossier_inputs(_snap(["inbox", "signal:x"], {"x": 3}), [(7, {"body": "one"}), (5, "two")])
    b = wake_gate_log.dossier_inputs(_snap(["signal:x", "inbox"], {"x": 3}), [(5, "other"), (7, {"body": "two"})])
    assert wake_gate_log.dossier_hash(a) == wake_gate_log.dossier_hash(b)
    c = wake_gate_log.dossier_inputs(_snap(["inbox", "signal:x"], {"x": 4}), [(7, "one"), (5, "two")])
    assert wake_gate_log.dossier_hash(a) != wake_gate_log.dossier_hash(c)


def test_an_unknown_mail_read_hashes_differently_from_no_mail(tmp_path):
    # A read that raised must not hash like "nothing unread": the next wake would then look
    # like the same dossier and could be verified without mail it never saw.
    snap = _snap(["inbox"], {})
    read = wake_gate_log.dossier_inputs(snap, [])
    failed = wake_gate_log.dossier_inputs(snap, None)
    assert wake_gate_log.dossier_hash(read) != wake_gate_log.dossier_hash(failed)


def test_same_dossier_after_verified_wake_is_the_system0_verdict(tmp_path):
    snap = _snap(["intention:again"], {"s": 1})
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=snap, mail=[], now=1.0)
    _settle(tmp_path, "k1", "verified")
    wake_gate_log.record_end(tmp_path, "system1", "k1", state="yielded", detail="engine exit 0")
    wake_gate_log.record_start(tmp_path, "system1", "k2", snap=snap, mail=[], now=2.0)
    start = [r for r in _rows(tmp_path) if r["kind"] == "start"][-1]
    assert start["key"] == "k2" and start["same_dossier_as_last"] is True
    assert start["trigger"] == "intention:again" and start["decision"] is None


def test_changed_last_wake_does_not_mark_same_dossier(tmp_path):
    snap = _snap(["inbox"])
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=snap, mail=[(1, "x")], now=1.0)
    _settle(tmp_path, "k1", "changed")
    wake_gate_log.record_end(tmp_path, "system1", "k1", state="yielded", detail="")
    wake_gate_log.record_start(tmp_path, "system1", "k2", snap=snap, mail=[(1, "x")], now=2.0)
    assert [r for r in _rows(tmp_path) if r["kind"] == "start"][-1]["same_dossier_as_last"] is False


def test_start_snapshots_each_owed_signal_reading(tmp_path):
    # A wake owes on "signal:x": its start row records the exact stored reading (rev, value,
    # event) it saw, so a later report attributes the wake to that value, not the newest one.
    from mishe_tauftauf import signal_store

    signal_store.register(tmp_path, "x", max_age=900)
    signal_store.observe(tmp_path, "x", "RED", now=5.0, source="t", event="sha-1")
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=_snap(["signal:x"], {"x": 1}), mail=[], now=6.0)
    row = _rows(tmp_path)[-1]
    assert row["signal_readings"]["unsettled"] == []
    assert row["signal_readings"]["readings"]["x"] == {"rev": 1, "value": "RED", "event": "sha-1"}


def test_a_signal_reread_between_its_two_reads_is_unsettled(tmp_path, monkeypatch):
    # A producer publishing mid-read would otherwise be recorded under the revision read before
    # it: the row would claim a value the revision never carried. Re-read mismatch -> unsettled.
    from mishe_tauftauf import signal_store

    signal_store.register(tmp_path, "x", max_age=900)
    signal_store.observe(tmp_path, "x", "RED", now=5.0, source="t", event="sha-1")
    real_rev = signal_store.rev
    calls = {"n": 0}

    def racing_rev(home, name):
        calls["n"] += 1
        value = real_rev(home, name)
        return value + 1 if calls["n"] == 2 else value

    monkeypatch.setattr(signal_store, "rev", racing_rev)
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=_snap(["signal:x"], {"x": 1}), mail=[], now=6.0)
    row = _rows(tmp_path)[-1]
    assert row["signal_readings"] == {"readings": {}, "unsettled": ["x"]}



def test_end_row_without_receipt_records_unknown_result(tmp_path):
    wake_gate_log.record_end(tmp_path, "system1", "k9", state="unknown", detail="engine timed out")
    row = _rows(tmp_path)[-1]
    assert row == {"kind": "end", "role": "system1", "key": "k9", "ts": row["ts"],
                   "state": "unknown", "result": None, "model": None,
                   "detail": "engine timed out"}


def test_logging_failure_never_raises(tmp_path):
    blocker = tmp_path / "decision-log"
    blocker.write_text("not a directory")          # makes the append fail
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=None, mail=[], now=1.0)
    wake_gate_log.record_end(tmp_path, "system1", "k1", state="failed", detail="x")


def test_row_after_torn_fragment_starts_on_its_own_line(tmp_path):
    # A crash mid-write leaves a fragment without a newline; the next append must not
    # concatenate onto it, or both the fragment and the new row are lost.
    path = wake_gate_log.log_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"kind": "sta')
    snap = _snap(["inbox"])
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=snap, mail=[], now=1.0)
    rows = wake_gate_log._rows(tmp_path)
    assert [r["kind"] for r in rows] == ["start"]
    assert rows[0]["key"] == "k1"


def test_torn_fragment_is_skipped_and_later_rows_still_pair(tmp_path):
    path = wake_gate_log.log_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"kind": "start", "ro')
    snap = _snap(["inbox"])
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=snap, mail=[], now=1.0)
    _settle(tmp_path, "k1", "verified")
    wake_gate_log.record_end(tmp_path, "system1", "k1", state="yielded", detail="")
    rows = wake_gate_log._rows(tmp_path)
    assert [r["kind"] for r in rows] == ["start", "end"]
    assert rows[1]["result"] == "verified"
    wake_gate_log.record_start(tmp_path, "system1", "k2", snap=snap, mail=[], now=2.0)
    assert wake_gate_log._rows(tmp_path)[-1]["key"] == "k2"


def test_engine_raise_still_writes_the_end_row_and_propagates(tmp_path, monkeypatch):
    # The shadow log pairs every start with an end. An engine that raises something other than
    # EngineNotStarted/EngineTimeout must not leave the start row without its end row, and the
    # wake must still see the exception (the log never changes the outcome).
    import pytest
    from mishe_tauftauf import wake

    def boom(*args, **kwargs):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(wake, "_execute_engine", boom)
    with pytest.raises(RuntimeError, match="engine exploded"):
        wake._execute(tmp_path, "system1", "k-raise", engine=None, now=1000.0, snap=_snap(["inbox"]),
                      mail=[], reconcile_of=None, repo=None, timeout=1, on_start=None)
    rows = _rows(tmp_path)
    assert [r["kind"] for r in rows] == ["start", "end"]
    assert rows[1]["key"] == "k-raise"
    assert rows[1]["state"] == "unknown"
    assert "RuntimeError" in rows[1]["detail"]


def test_unprintable_engine_exception_is_preserved_and_logged(tmp_path, monkeypatch):
    import pytest
    from mishe_tauftauf import wake

    class UnprintableError(Exception):
        def __str__(self):
            raise ValueError("cannot format")

    original = UnprintableError()

    def boom(*args, **kwargs):
        raise original

    monkeypatch.setattr(wake, "_execute_engine", boom)
    with pytest.raises(UnprintableError) as caught:
        wake._execute(tmp_path, "system1", "k-unprintable", engine=None, now=1000.0,
                      snap=_snap(["inbox"]), mail=[], reconcile_of=None, repo=None, timeout=1)
    assert caught.value is original
    rows = _rows(tmp_path)
    assert [row["kind"] for row in rows] == ["start", "end"]
    assert rows[1]["state"] == "unknown"
    assert "UnprintableError" in rows[1]["detail"]


def test_receipt_then_raise_is_not_the_same_dossier_verdict(tmp_path):
    # Reviewed counterexample (field-review 909f3b90): the engine writes a verified receipt and
    # then raises. The end row is state unknown with result verified; it must not count as a
    # verified wake for the next start's same_dossier verdict.
    snap = _snap(["inbox"])
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=snap, mail=[], now=1.0)
    _settle(tmp_path, "k1", "verified")
    wake_gate_log.record_end(tmp_path, "system1", "k1", state="unknown", detail="RuntimeError")
    wake_gate_log.record_start(tmp_path, "system1", "k2", snap=snap, mail=[], now=2.0)
    start = [r for r in _rows(tmp_path) if r["kind"] == "start"][-1]
    assert start["key"] == "k2" and start["same_dossier_as_last"] is False


def test_engine_receipt_then_raise_end_row_blocks_same_dossier(tmp_path, monkeypatch):
    # Caller-level version: the real _execute path with an engine that settles verified and raises.
    import pytest
    from mishe_tauftauf import wake

    snap = _snap(["inbox"])

    def settle_then_boom(home, role, key, **kwargs):
        _settle(home, key, "verified")
        raise RuntimeError("engine exploded after receipt")

    monkeypatch.setattr(wake, "_execute_engine", settle_then_boom)
    with pytest.raises(RuntimeError):
        wake._execute(tmp_path, "system1", "k-a", engine=None, now=1000.0, snap=snap,
                      mail=[], reconcile_of=None, repo=None, timeout=1, on_start=None)
    monkeypatch.undo()
    wake_gate_log.record_start(tmp_path, "system1", "k-b", snap=snap, mail=[], now=2000.0)
    end = [r for r in _rows(tmp_path) if r["kind"] == "end"][0]
    assert end["state"] == "unknown" and end["result"] == "verified"
    start = [r for r in _rows(tmp_path) if r["kind"] == "start"][-1]
    assert start["key"] == "k-b" and start["same_dossier_as_last"] is False


def test_start_makes_no_provider_call_and_writes_decision_null(tmp_path, monkeypatch):
    # Drill: the retired per-start System One answer must not reach the provider at all.
    from mishe_tauftauf import decision_provider as dp

    def must_not_run(*args, **kwargs):
        raise AssertionError("provider called from the wake path")

    monkeypatch.setattr(dp, "load_providers", must_not_run)
    monkeypatch.setattr(dp, "decide", must_not_run)
    snap = _snap(["signal:initiatives-system1"], {"initiatives-system1": 2})
    wake_gate_log.record_start(tmp_path, "system1", "k2", snap=snap, mail=[(9, "body")], now=5.0)
    row = _rows(tmp_path)[-1]
    assert row["kind"] == "start" and row["key"] == "k2" and row["decision"] is None
    assert row["trigger"] == "signal:initiatives-system1"


def _observe(home, name, value, *, event=None, now=1000.0):
    from mishe_tauftauf import signal_store
    if name not in signal_store.registry(home):
        signal_store.register(home, name, max_age=600, subscribers=("system1",), now=now)
    signal_store.observe(home, name, value, now=now, source="test", event=event)


def test_start_records_the_exact_reading_of_each_owed_signal(tmp_path):
    _observe(tmp_path, "repo-change-system1", "abc123", event="a" * 40)
    snap = _snap(["signal:repo-change-system1"], {"repo-change-system1": 1})
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=snap, mail=[], now=2.0)
    readings = _rows(tmp_path)[-1]["signal_readings"]
    assert readings == {"readings": {"repo-change-system1": {
        "rev": 1, "value": "abc123", "event": "a" * 40}}, "unsettled": []}


def test_start_leaves_a_signal_without_a_reading_unsettled(tmp_path):
    # An owed signal whose stored reading is absent must be UNKNOWN, never filled from elsewhere.
    snap = _snap(["signal:never-observed"], {"never-observed": 0})
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=snap, mail=[], now=2.0)
    readings = _rows(tmp_path)[-1]["signal_readings"]
    assert readings == {"readings": {}, "unsettled": ["never-observed"]}


def test_start_reports_a_reading_that_raced_a_producer_as_unsettled(tmp_path, monkeypatch):
    # A producer publishing between the two revision reads makes the value belong to neither
    # revision, so the name is left unsettled instead of recorded as a mismatched pair.
    from mishe_tauftauf import signal_store

    _observe(tmp_path, "repo-change-system1", "abc123", event="a" * 40)
    real_recorded = signal_store.recorded

    def racing_recorded(home, name):
        _observe(home, name, "def456", event="b" * 40, now=1001.0)
        return real_recorded(home, name)

    monkeypatch.setattr(signal_store, "recorded", racing_recorded)
    snap = _snap(["signal:repo-change-system1"], {"repo-change-system1": 1})
    wake_gate_log.record_start(tmp_path, "system1", "k1", snap=snap, mail=[], now=2.0)
    readings = _rows(tmp_path)[-1]["signal_readings"]
    assert readings == {"readings": {}, "unsettled": ["repo-change-system1"]}

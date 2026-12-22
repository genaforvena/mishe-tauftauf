import threading

import pytest

from mishe_tauftauf import slice_memory_reclaim as smr

HIGH = 16 * 1024 ** 3


def _slice(root, *, current, high=str(HIGH), psi="some avg10=0.00 avg60=0.10 total=100\nfull avg10=0.00 avg60=0.00 total=0\n",
           events="low 0\nhigh 3882784\nmax 10018\noom_kill 37\n",
           stat="anon 100\nfile 200\nworkingset_refault_file 5000\n"):
    base = root / smr.SLICE
    base.mkdir(parents=True, exist_ok=True)
    (base / "memory.current").write_text(f"{current}\n")
    (base / "memory.high").write_text(f"{high}\n")
    (base / "memory.pressure").write_text(psi)
    (base / "memory.events").write_text(events)
    (base / "memory.stat").write_text(stat)
    return base


def test_below_trigger_writes_nothing(tmp_path):
    base = _slice(tmp_path, current=int(0.80 * HIGH))
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is False and record["amount"] == 0
    assert not (base / "memory.reclaim").exists()


def test_above_trigger_calm_psi_writes_capped_amount(tmp_path):
    base = _slice(tmp_path, current=int(0.95 * HIGH))
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is True
    assert record["amount"] == smr.MAX_RECLAIM_BYTES
    assert (base / "memory.reclaim").read_text().strip() == str(smr.MAX_RECLAIM_BYTES)


def test_amount_never_reclaims_below_half_of_high(tmp_path):
    # Small high so the floor binds: current 900, high 1000 -> amount 400, not the 2 GiB cap.
    _slice(tmp_path, current=900, high="1000")
    record = smr.run_reclaim(tmp_path, write=False)
    assert record["amount"] == 400
    assert record["write"] is False
def test_hot_psi_writes_bounded_chunk_instead_of_skipping(tmp_path):
    # Hot slice-memory PSI no longer skips: a bounded 256 MiB reclaim is
    # written instead, so the slice does not stay pinned at memory.high for
    # the ~5.5-min duty cadence.
    base = _slice(tmp_path, current=int(0.95 * HIGH),
                  psi="some avg10=1.50 avg60=0.10 total=100\nfull avg10=0.00 avg60=0.00 total=0\n")
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is True and "PSI hot" in record["reason"]
    assert record["amount"] == smr.HOT_PSI_RECLAIM_BYTES
    assert (base / "memory.reclaim").read_text().strip() == str(smr.HOT_PSI_RECLAIM_BYTES)


@pytest.mark.parametrize("psi,marker", [
    ("", "pressure"),
    ("full avg10=0.00 avg60=0.00 total=0\n", "pressure"),
])
def test_unreadable_psi_blocks(tmp_path, psi, marker):
    _slice(tmp_path, current=int(0.95 * HIGH), psi=psi)
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is False and marker in record["reason"]


def test_unbounded_or_unreadable_high_blocks(tmp_path):
    _slice(tmp_path, current=int(0.95 * HIGH), high="max")
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is False and "unreadable" in record["reason"]


def test_dry_run_writes_nothing(tmp_path):
    base = _slice(tmp_path, current=int(0.95 * HIGH),
                  stat="workingset_refault_file 125000\n")
    state = tmp_path / "discovery" / smr.STATE_NAME
    record = smr.run_reclaim(tmp_path, write=False, state_path=state, now=1060.0)
    assert record["write"] is False and record["amount"] == smr.MAX_RECLAIM_BYTES
    assert "would reclaim" in record["reason"]
    assert not (base / "memory.reclaim").exists()
    # --dry-run promises no write at all: a baseline it advanced would move
    # the next real run's refault window.
    assert not state.exists()
    assert record["refault_per_min"] is None and "no refault baseline" in record["refault_note"]


def test_decision_unknown_inputs_block():
    assert smr.reclaim_decision(None, HIGH, 0.0, 0.0)[0] is False
    assert smr.reclaim_decision(HIGH, HIGH, None, 0.0)[0] is False
    assert smr.reclaim_decision(HIGH, HIGH, 0.0, None)[0] is False


def test_refault_rate_reported_from_baseline(tmp_path):
    _slice(tmp_path, current=int(0.95 * HIGH), stat="workingset_refault_file 125000\n")
    state = tmp_path / "discovery" / smr.STATE_NAME
    state.parent.mkdir()
    state.write_text('{"at": 1000.0, "workingset_refault_file": 100000}')
    record = smr.run_reclaim(tmp_path, state_path=state, now=1060.0)
    # 25000 refaults in 60 s = 25000/min, reported alongside the write.
    assert record["refault_per_min"] == 25000
    assert record["write"] is True
    saved = smr.read_baseline(state)
    assert saved == {"at": 1060.0, "workingset_refault_file": 125000,
                     "memory_events_high": 3882784}


def test_high_event_rate_reported_on_skipped_run_and_baseline_advances(tmp_path):
    # The point gate reads 0.80 and skips, but the interval high-event delta
    # still reports crossings during the window (observation only, no write).
    _slice(tmp_path, current=int(0.80 * HIGH),
           events="low 0\nhigh 3882784\nmax 10018\noom_kill 37\n")
    state = tmp_path / "discovery" / smr.STATE_NAME
    state.parent.mkdir()
    state.write_text('{"at": 1000.0, "workingset_refault_file": 100000, "memory_events_high": 3800000}')
    record = smr.run_reclaim(tmp_path, state_path=state, now=1060.0)
    assert record["write"] is False and record["amount"] == 0
    assert record["events_high_per_min"] == 82784
    assert "82784 high events in 60s" == record["events_high_note"]
    assert smr.read_baseline(state) == {
        "at": 1060.0, "workingset_refault_file": 5000,
        "memory_events_high": 3882784}


@pytest.mark.parametrize("previous,now_high,note", [
    ({"at": 1050.0, "memory_events_high": 1}, 10, "too recent"),
    ({"at": 0.0, "memory_events_high": 1}, 10, "stale"),
    ({"at": 1000.0, "memory_events_high": 99}, 10, "reset"),
    ({"at": 1000.0, "workingset_refault_file": 1}, 10, "no high-event baseline"),
])
def test_high_event_rate_unknown_on_invalid_baseline(previous, now_high, note):
    rate, why = smr.high_event_rate(previous, now_high, 1060.0)
    assert rate is None and note in why


def test_high_event_rate_unknown_when_counter_unreadable():
    rate, why = smr.high_event_rate({"at": 1000.0, "memory_events_high": 1}, None, 1060.0)
    assert rate is None and "unreadable" in why


def test_refault_rate_unknown_without_baseline_but_gate_still_runs(tmp_path):
    _slice(tmp_path, current=int(0.95 * HIGH))
    state = tmp_path / "discovery" / smr.STATE_NAME
    record = smr.run_reclaim(tmp_path, state_path=state, now=1060.0)
    assert record["refault_per_min"] is None
    assert "no refault baseline" in record["refault_note"]
    assert record["write"] is True  # observation never blocks the write
    assert smr.read_baseline(state)["workingset_refault_file"] == 5000


@pytest.mark.parametrize("previous,note", [
    ({"at": 1050.0, "workingset_refault_file": 1}, "too recent"),
    ({"at": 0.0, "workingset_refault_file": 1}, "stale"),
    ({"at": 1000.0, "workingset_refault_file": 999999}, "reset"),
])
def test_refault_rate_unknown_on_invalid_baseline(previous, note):
    rate, why = smr.refault_rate(previous, 5000, 1060.0)
    assert rate is None and note in why


def test_refault_rate_unknown_when_counter_unreadable():
    rate, why = smr.refault_rate({"at": 1000.0, "workingset_refault_file": 1}, None, 1060.0)
    assert rate is None and "unreadable" in why


def test_blocked_reclaim_write_reports_request_and_returns(tmp_path, monkeypatch):
    # 2026-12-16 09:32Z: a synchronous memory.reclaim write blocked past the
    # 30 s watchdog and the killed run tripped OnFailure. A write still blocked
    # at WRITE_TIMEOUT_S must return as a reported request, not a kill.
    _slice(tmp_path, current=int(0.95 * HIGH))
    release = threading.Event()

    def block(path, payload):
        release.wait(5.0)

    monkeypatch.setattr(smr, "_write_request", block)
    monkeypatch.setattr(smr, "WRITE_TIMEOUT_S", 0.05)
    record = smr.run_reclaim(tmp_path)
    release.set()
    assert record["write"] is True and record["write_timeout"] is True
    assert record["amount"] == smr.MAX_RECLAIM_BYTES
    assert record["current_after"] is None and "still blocked after 0.05s" in record["reason"]
    assert "error" not in record


def test_failed_reclaim_write_still_reports_error(tmp_path, monkeypatch):
    _slice(tmp_path, current=int(0.95 * HIGH))

    def fail(path, payload):
        raise OSError("read-only")

    monkeypatch.setattr(smr, "_write_request", fail)
    record = smr.run_reclaim(tmp_path)
    assert record.get("error") == "read-only" and record["write"] is False

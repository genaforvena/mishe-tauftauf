"""The containment guard's /var/tmp stall is independently observable, and its verdict names the stalled op."""
from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "vartmp_fs_stall", Path(__file__).parent.parent / "checks" / "vartmp-fs-stall.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 10_000.0


def row(at=NOW - 1, event="minute", total=0.0, **kw):
    return {"dir": "vartmp", "at": at, "event": event, "total": total, **kw}


def test_guard_timeout_shape_stays_red_for_24_hours():
    code, lines = mod.evaluate([row(), row(at=NOW - 60, event="slow", total=6.33, fsync=6.04)], NOW)
    assert code == 2
    assert "1 /var/tmp stall episode" in lines[0]
    assert "worst total 6.33s: fsync 6.04s" in lines[0]


def test_most_recent_episode_names_utc_time_and_window_clear():
    # A relative age alone let a disposition cite stale episodes and schedule a
    # recheck before a later episode's 24 h window cleared.
    code, lines = mod.evaluate([row(), row(at=NOW - 60, event="slow", total=6.33, fsync=6.04)], NOW)
    assert code == 2
    assert "most recent 1970-01-01T02:45:40Z (60s ago; window clears 1970-01-02T02:45:40Z)" in lines[0]


def test_no_stall_is_ok_only_with_fresh_probe():
    assert mod.evaluate([row()], NOW)[0] == 0
    assert mod.evaluate([row(at=NOW - 301)], NOW)[0] == 3


def test_stale_probe_beside_a_readable_stall_stays_red_and_says_it_is_stale():
    # 2026-12-21 07:23Z: a 322 s stale read returned UNKNOWN while 24 h history held a >=5 s
    # stall; the probe's own fsync block delays its next write, so staleness must not mask it.
    code, lines = mod.evaluate([row(at=NOW - 1000), row(at=NOW - 1100, event="slow", total=6.33)], NOW)
    assert code == 2
    assert "probe log stale at this read: newest record 1000s old" in lines[0]


def test_old_stall_ages_out_after_a_full_day_of_observed_samples():
    code, lines = mod.evaluate([row(), row(at=NOW - 86401, event="slow", total=6.33, fsync=6.04)], NOW)
    assert code == 0 and "no stall" in lines[0]


def test_missing_probe_history_is_unknown():
    assert mod.evaluate([], NOW)[0] == 3


def test_scratch_slow_row_at_same_stamp_cannot_hide_vartmp_stall(tmp_path):
    # Review of 1350fbab898c: load_many deduped by (at, event, source), so a scratch slow row
    # with the same stamp and writer replaced the /var/tmp stall and the check read GREEN.
    live = tmp_path / "live.jsonl"
    now = time.time()
    own = os.path.realpath(tmp_path)
    rows = [
        {"dir": "vartmp", "event": "slow", "at": now - 60, "total": 6.1, "source": own},
        {"dir": "scratch", "event": "slow", "at": now - 60, "total": 0.3, "source": own},
        {"dir": "vartmp", "event": "minute", "at": now - 5, "total": 0.0, "source": own},
    ]
    live.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert mod.main(["--home", own, "--live-log", str(live)]) == 2


def test_create_stall_is_named_not_read_as_fsync():
    # 2026-12-12 06:28:46: create 5.59 s, fsync 0.04 s, io_psi 3.96.
    code, lines = mod.evaluate(
        [row(), row(at=NOW - 60, event="slow", total=5.63, create=5.59, fsync=0.04, psi_io=3.96)], NOW)
    assert code == 2
    assert "create 5.59s, io_psi 3.96" in lines[0]
    assert "1/1 reports create-dominant" in lines[0]


def test_worst_total_picks_the_longest_stall_not_the_deepest_fsync():
    # 02:05:39 fsync 4.62 s but total 6.82 s outranks 02:05:15 fsync 6.04 s total 6.33 s.
    records = [row(),
               row(at=NOW - 120, event="slow", total=6.33, fsync=6.04, psi_io=49.96),
               row(at=NOW - 60, event="slow", total=6.82, fsync=4.62, unlink=2.20, psi_io=61.4)]
    lines = mod.evaluate(records, NOW)[1]
    assert "worst total 6.82s: fsync 4.62s, io_psi 61.40" in lines[0]


def test_no_recorded_phase_falls_back_to_probe_total():
    assert mod.dominant_op({"total": 5.5}) == ("probe", 5.5)


def test_untagged_reports_are_named_with_the_worst_tagged_sample():
    # 2026-12-13: plants share /dev/shm/dual-probe.jsonl and nginx2root's pre-stamp probe
    # wrote 4 of the 5 >=5 s reports, so the worst sample alone did not say what this
    # plant's own probe saw.
    own = {"source": "/home/mesh-home/mishe-tauftauf/.mishe-tauftauf"}
    records = [row(),
               row(at=NOW - 120, event="slow", total=5.04, fsync=3.08, **own),
               row(at=NOW - 240, event="slow", total=6.33, fsync=6.04),
               row(at=NOW - 180, event="slow", total=6.82, fsync=4.62)]
    lines = mod.evaluate(records, NOW)[1]
    assert "2/3 untagged (a pre-stamp probe script), worst tagged 5.04s" in lines[0]


def test_fully_tagged_stalls_carry_no_attribution_suffix():
    own = {"source": "/home/mesh-home/mishe-tauftauf/.mishe-tauftauf"}
    lines = mod.evaluate([row(), row(at=NOW - 60, event="slow", total=6.33, fsync=6.04, **own)], NOW)[1]
    assert "untagged" not in lines[0]


def test_stall_coinciding_with_scratch_stall_is_named_shared_disk():
    # 2026-12-13 02:05:39: vartmp 6.82 s and scratch 6.82 s in the same second on nvme1n1p1.
    records = [row(),
               row(at=NOW - 60, event="slow", total=6.82, fsync=4.62, unlink=2.20, psi_io=61.4),
               {"dir": "scratch", "at": NOW - 60.1, "event": "slow", "total": 6.82, "fsync": 4.62}]
    code, lines = mod.evaluate(records, NOW)
    assert code == 2
    assert "1/1 coincide with a scratch stall (shared disk, not /var/tmp-local)" in lines[0]


def test_stall_without_a_matching_scratch_stall_keeps_the_local_verdict():
    records = [row(),
               row(at=NOW - 60, event="slow", total=6.33, fsync=6.04),
               {"dir": "scratch", "at": NOW - 600, "event": "slow", "total": 5.5, "fsync": 5.5}]
    code, lines = mod.evaluate(records, NOW)
    assert code == 2
    assert "coincide" not in lines[0]

def test_short_scratch_slow_probe_does_not_make_the_shared_disk_verdict():
    # The probe logs "slow" at >=0.3s, so a 0.3s scratch blip overlapping a 6s
    # /var/tmp stall must not read as definitively shared-disk; a >=1s overlap
    # with a sub-stall scratch probe is partial corroboration only.
    blip = [row(),
            row(at=NOW - 60, event="slow", total=6.33, fsync=6.04),
            {"dir": "scratch", "at": NOW - 60, "event": "slow", "total": 0.3, "fsync": 0.3}]
    code, lines = mod.evaluate(blip, NOW)
    assert code == 2
    assert "coincide" not in lines[0] and "partial corroboration" not in lines[0]
    shorter = [row(),
               row(at=NOW - 60, event="slow", total=6.33, fsync=6.04),
               {"dir": "scratch", "at": NOW - 59, "event": "slow", "total": 2.0, "fsync": 2.0}]
    code, lines = mod.evaluate(shorter, NOW)
    assert code == 2
    assert "coincide with a scratch stall (shared disk" not in lines[0]
    assert "1/1 overlap a shorter scratch slow probe (>=1s, below a full stall: partial corroboration only)" in lines[0]


def swap(at, **kw):
    return {"event": "swap", "at": at, "pswpout": 1000, "pswpin": 500, **kw}


def test_stall_bracketed_by_swap_samples_names_swap_out_across_it():
    # 2026-12-13 02:15Z: 146 MiB grew on the scratch swapfile, on /var/tmp's own partition.
    records = [row(),
               row(at=NOW - 60, event="slow", total=5.04, fsync=3.08, unlink=1.96),
               swap(NOW - 61),
               swap(NOW - 55, pswpout=1037),
               swap(NOW - 48, pswpout=38000, pswpin=1500)]
    lines = mod.evaluate(records, NOW)[1]
    assert "swap across stalls: swap-out 37000 pages, swap-in 1000 pages over 13s" in lines[0]


def test_stall_with_no_bracketing_swap_sample_reads_unmeasured_not_zero():
    # 02:05Z: the containment latch killed the probe 2 s into the worst stall; it
    # resumed 5 min later, so no sample brackets that span and 0 would be a lie.
    records = [row(),
               row(at=NOW - 60, event="slow", total=6.33, fsync=6.04),
               swap(NOW - 900),
               swap(NOW - 200, pswpout=5000)]
    lines = mod.evaluate(records, NOW)[1]
    assert "swap across stalls: unmeasured (no nearby bracketing samples)" in lines[0]


def test_one_unbracketed_stall_span_does_not_erase_the_measured_ones():
    # 2026-12-18: a lone guard io-probe receipt 302 s from the next swap sample made
    # the whole 8 h span read "unmeasured" although swap was sampled every 10 s and
    # the earlier spans were bracketed. Each episode is measured alone now.
    records = [row(),
               row(at=NOW - 600, event="slow", total=6.0, fsync=5.8),
               swap(NOW - 601),
               swap(NOW - 590, pswpout=1300),
               row(at=NOW - 60, event="slow", total=5.2, fsync=5.0, guard_io_probe=True, timed_out=True)]
    lines = mod.evaluate(records, NOW)[1]
    assert "swap across stalls: swap-out 300 pages, swap-in 0 pages over 11s" in lines[0]
    assert "1 of 2 stall span(s) unmeasured" in lines[0]


def test_counter_reset_in_any_span_still_reads_unmeasured():
    records = [row(),
               row(at=NOW - 600, event="slow", total=6.0, fsync=5.8),
               row(at=NOW - 300, event="slow", total=6.0, fsync=5.8),
               swap(NOW - 601, pswpout=5000),
               swap(NOW - 590, pswpout=5100),
               swap(NOW - 301, pswpout=100),
               swap(NOW - 290, pswpout=200)]
    lines = mod.evaluate(records, NOW)[1]
    assert "swap across stalls: unmeasured (swap-out counter reset)" in lines[0]


def test_main_loads_peer_and_swap_with_vartmp(tmp_path, capsys):
    live = tmp_path / "live.jsonl"
    now = time.time()
    own = os.path.realpath(tmp_path)
    rows = [
        {"dir": "vartmp", "event": "minute", "at": now, "total": 1.0, "source": own},
        {"dir": "vartmp", "event": "slow", "at": now - 60, "total": 6.33, "fsync": 6.04, "source": own},
        {"dir": "scratch", "event": "slow", "at": now - 60.1, "total": 6.33, "fsync": 6.04, "source": own},
        {"event": "swap", "at": now - 62, "pswpout": 1000, "pswpin": 500},
        {"event": "swap", "at": now - 50, "pswpout": 1500, "pswpin": 600},
    ]
    live.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert mod.main(["--home", str(tmp_path), "--live-log", str(live)]) == 2
    out = capsys.readouterr().out
    assert "coincide with a scratch stall (shared disk, not /var/tmp-local)" in out
    assert "swap across stalls: swap-out" in out


def _tripped(state: Path, at: float, reason="host filesystem probe unavailable"):
    state.mkdir(parents=True, exist_ok=True)
    (state / f"tripped-{int(at * 1e9)}.json").write_text(
        json.dumps({"at": at, "reason": reason, "observation": {}}))


def test_trip_inside_a_stall_span_is_named_with_its_reason(tmp_path):
    # 2026-12-13 02:05Z live shape: the guard's own /var/tmp probe timed out and the
    # trip is stamped inside the worst stall, so the FAIL line names it.
    state = tmp_path / "containment"
    _tripped(state, NOW - 58)
    records = [row(), row(at=NOW - 60, event="slow", total=6.33, fsync=6.04)]
    code, lines = mod.evaluate(records, NOW, containment_state=state)
    assert code == 2
    assert "containment trip in a stall span: 1970-01-01T02:45:42Z (host filesystem probe unavailable)" in lines[0]


def test_trip_outside_every_stall_span_is_not_named(tmp_path):
    state = tmp_path / "containment"
    _tripped(state, NOW - 600)
    records = [row(), row(at=NOW - 60, event="slow", total=6.33, fsync=6.04)]
    lines = mod.evaluate(records, NOW, containment_state=state)[1]
    assert "containment trip" not in lines[0]


def test_trip_in_gap_between_stall_episodes_is_not_named(tmp_path):
    # 2026-12-26 01:55:26Z: a guard trip that never entered the io probe was stamped
    # 80 s after the 01:53:57Z stall ended and ~29 min before the next episode began
    # at 02:24:27Z. The global min-start..max-end span across the two episodes falsely
    # named it "in a stall span".
    state = tmp_path / "containment"
    _tripped(state, NOW - 400)
    records = [row(),
               row(at=NOW - 600, event="slow", total=9.4, create=9.3),
               row(at=NOW - 60, event="slow", total=9.8, create=9.7)]
    code, lines = mod.evaluate(records, NOW, containment_state=state)
    assert code == 2
    assert "2 /var/tmp stall episode(s)" in lines[0]
    assert "containment trip" not in lines[0]


def test_missing_containment_state_still_reports_red(tmp_path):
    records = [row(), row(at=NOW - 60, event="slow", total=6.33, fsync=6.04)]
    code, lines = mod.evaluate(records, NOW, containment_state=tmp_path / "absent")
    assert code == 2 and "containment trip" not in lines[0]


def test_malformed_trip_record_is_skipped_not_guessed(tmp_path):
    state = tmp_path / "containment"
    state.mkdir()
    (state / "tripped-bad.json").write_text("{not json")
    records = [row(), row(at=NOW - 60, event="slow", total=6.33, fsync=6.04)]
    lines = mod.evaluate(records, NOW, containment_state=state)[1]
    assert "containment trip" not in lines[0]


def test_guard_io_probe_timeout_is_a_stall_even_without_a_dual_probe_slow_row(tmp_path):
    # 2026-12-16 10:47Z / 2026-12-21 19:28Z shape: a guard timeout without a dual-probe
    # slow row. The receipt whose stderr printed phase=start entered the /var/tmp probe,
    # so the check must not read GREEN; the unstarted trip receipt beside it is excluded.
    state = tmp_path / "containment"
    state.mkdir()
    at = NOW - 300
    (state / f"tripped-{int(at * 1e9)}.json").write_text(json.dumps({
        "at": at, "reason": "host filesystem probe unavailable",
        "observation": {"io_pressure": 0.23, "probes": {"io": {
            "timeout_seconds": 5, "timed_out": True, "seconds": 5.009, "stderr": ""}}}}))
    (state / f"pressure-{int((at + 0.001) * 1e9)}.json").write_text(json.dumps({
        "at": at + 0.001, "warning": True,
        "observation": {"io_pressure": 0.23, "probes": {"io": {
            "timeout_seconds": 5, "timed_out": True, "seconds": 5.009,
            "stderr": "phase=start\\n"}}}}))
    code, lines = mod.evaluate([row()], NOW, containment_state=state)
    assert code == 2
    assert "1 /var/tmp stall episode" in lines[0]
    assert "worst total 5.009s: probe 5.009s" in lines[0]
    assert "1 guard io-probe stall receipt(s) (1 timeout)" in lines[0]
    assert "excluded 1 guard io-probe timeout(s)" in lines[0]


def test_started_trip_probe_timeout_counts_and_names_the_trip(tmp_path):
    state = tmp_path / "containment"
    state.mkdir()
    at = NOW - 60
    (state / f"tripped-{int(at * 1e9)}.json").write_text(json.dumps({
        "at": at, "reason": "host filesystem probe unavailable",
        "observation": {"io_pressure": 0.5, "probes": {"io": {
            "timed_out": True, "seconds": 5.0, "stderr": "phase=start\\n"}}}}))
    code, lines = mod.evaluate([row()], NOW, containment_state=state)
    assert code == 2
    assert "1 guard io-probe stall receipt(s) (1 timeout)" in lines[0]
    assert "containment trip in a stall span" in lines[0]


def test_unstarted_trip_probe_timeout_is_excluded_not_a_stall(tmp_path):
    # 2026-12-21 19:28:10Z: the trip archive's io probe had empty stderr and io_pressure
    # 0.0; it never entered filesystem_probe, and its own timestamp must not make it a
    # stall that then appears "inside a stall span".
    state = tmp_path / "containment"
    state.mkdir()
    at = NOW - 60
    (state / f"tripped-{int(at * 1e9)}.json").write_text(json.dumps({
        "at": at, "reason": "host filesystem probe unavailable",
        "observation": {"io_pressure": 0.0, "probes": {"io": {
            "timed_out": True, "seconds": 5.001, "stderr": ""}}}}))
    code, lines = mod.evaluate([row()], NOW, containment_state=state)
    assert code == 0
    assert "no stall >= 5s" in lines[0]
    assert "excluded 1 guard io-probe timeout(s)" in lines[0]
    assert "containment trip" not in lines[0]


def test_guard_probe_timeout_overlapping_dual_probe_stall_is_one_episode(tmp_path):
    # 2026-12-26 17:29:54Z: dual probe logged vartmp 5.7647s at .468; the guard started at
    # ~.912 and stamped its timeout receipt at 17:30:00.119 for 5.2069s. Its completion
    # timestamp is 5.65s after the dual-probe start, so clustering raw timestamps counted
    # one disk stall as two episodes.
    state = tmp_path / "containment"
    state.mkdir()
    at = NOW - 94.54
    (state / f"pressure-{int(at * 1e9)}.json").write_text(json.dumps({
        "at": at, "warning": True,
        "observation": {"io_pressure": 11.47, "probes": {"io": {
            "timed_out": True, "seconds": 5.2069,
            "stderr": "phase=start\nphase=opened\nphase=write\nphase=flush\nphase=fsync\n"}}}}))
    records = [row(), row(at=NOW - 100, event="slow", total=5.7647,
                          create=0.0001, write=0.0, fsync=3.2228, unlink=2.5418, psi_io=34.64)]
    code, lines = mod.evaluate(records, NOW, containment_state=state)
    assert code == 2
    assert "1 /var/tmp stall episode" in lines[0]
    assert "worst total 5.7647s: fsync 3.2228s" in lines[0]
    assert "1 guard io-probe stall receipt(s) (1 timeout)" in lines[0]


def test_guard_probe_timeout_only_without_any_dual_probe_stall_is_red(tmp_path):
    state = tmp_path / "containment"
    state.mkdir()
    at = NOW - 60
    (state / f"pressure-{int(at * 1e9)}.json").write_text(json.dumps({
        "at": at, "warning": True,
        "observation": {"probes": {"io": {
            "timed_out": True, "seconds": 5.0, "stderr": "phase=start\\n"}}}}))
    code, lines = mod.evaluate([row()], NOW, containment_state=state)
    assert code == 2
    assert "1 guard io-probe stall receipt(s)" in lines[0]


def test_unstarted_guard_probe_timeout_is_excluded_as_process_starvation(tmp_path):
    state = tmp_path / "containment"
    state.mkdir()
    at = NOW - 60
    (state / f"pressure-{int(at * 1e9)}.json").write_text(json.dumps({
        "at": at, "warning": True,
        "observation": {"io_pressure": 0.0, "probes": {"io": {
            "timed_out": True, "seconds": 5.007, "stderr": ""}}}}))
    code, lines = mod.evaluate([row()], NOW, containment_state=state)
    assert code == 0
    assert "no stall >= 5s" in lines[0]
    assert "excluded 1 guard io-probe timeout(s)" in lines[0]
    assert "phase=start" in lines[0]


def test_fast_guard_probe_receipt_is_not_a_stall(tmp_path):
    state = tmp_path / "containment"
    state.mkdir()
    (state / f"pressure-{int((NOW - 60) * 1e9)}.json").write_text(json.dumps({
        "at": NOW - 60, "warning": True,
        "observation": {"probes": {"io": {"timed_out": False, "seconds": 1.3}}}}))
    code, lines = mod.evaluate([row()], NOW, containment_state=state)
    assert code == 0

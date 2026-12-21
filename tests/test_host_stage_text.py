"""The host sample on a stage line decodes to numbers, and a stage's delta is None, never zero, when unknown."""
from __future__ import annotations

from mishe_tauftauf import host_stage_text as h


def test_host_sample_reads_write_total_and_both_pressure_lines() -> None:
    sample = h.parse_host_sample("| wbytes=8192 psi_mem=82.84/57.09 psi_io=17.02/12.96")
    assert sample == {"wbytes": 8192, "psi_mem": [82.84, 57.09], "psi_io": [17.02, 12.96]}


def test_host_sample_keeps_an_unreadable_field_unknown() -> None:
    sample = h.parse_host_sample("| wbytes=? psi_mem=? psi_io=1.23/?")
    assert sample["wbytes"] is None
    assert sample["psi_mem"] == [None, None]
    assert sample["psi_io"] == [1.23, None]
    assert h.parse_host_sample(None)["wbytes"] is None


def test_stage_deltas_subtract_counters_and_refuse_a_backwards_one() -> None:
    start = {"wbytes": 10, "psi_mem": [1.0, 2.0], "psi_io": [0.0, None]}
    done = {"wbytes": 30, "psi_mem": [3.5, 1.0], "psi_io": [1.0, 1.0]}
    assert h.stage_deltas(start, done) == {
        "wbytes": 20, "psi_mem_some": 2.5, "psi_mem_full": None, "psi_io_some": 1.0, "psi_io_full": None}


def test_snapshot_timing_records_the_snapshot_cost_when_the_stage_is_present() -> None:
    trace = ("1.000 +0.000s enter | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "1.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/0.50 psi_io=2.00/1.00\n"
             "2.100 +1.100s stage:snapshot:done | wbytes=40960 psi_mem=4.00/1.50 psi_io=2.50/1.00\n")
    timing = h.snapshot_timing(trace)
    assert timing["snapshot_s"] == 1.0
    assert timing["snapshot_cost"] == {"wbytes": 32768, "psi_mem_some": 3.0, "psi_mem_full": 1.0,
                                       "psi_io_some": 0.5, "psi_io_full": 0.0}


def test_snapshot_timing_has_no_cost_without_the_stage() -> None:
    timing = h.snapshot_timing("1.000 +0.000s enter | wbytes=0\n")
    assert timing["snapshot_cost"] is None
    assert timing["snapshot_tape_read_s"] is None
    assert timing["snapshot_verify_child_s"] is None


def test_snapshot_timing_splits_tape_read_and_verify_child_when_marked() -> None:
    trace = ("1.000 +0.000s enter | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "1.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/0.50 psi_io=2.00/1.00\n"
             "2.100 +1.100s stage:snapshot:tape-read:done | wbytes=8192 psi_mem=1.00/0.50 psi_io=2.00/1.00\n"
             "3.600 +2.600s stage:snapshot:verify-child:done | wbytes=40960 psi_mem=4.00/1.50 psi_io=2.50/1.00\n"
             "3.700 +2.700s stage:snapshot:done | wbytes=40960 psi_mem=4.00/1.50 psi_io=2.50/1.00\n"
             "3.900 +2.900s publication | wbytes=40960 psi_mem=4.00/1.50 psi_io=2.50/1.00\n")
    timing = h.snapshot_timing(trace)
    assert timing["snapshot_s"] == 2.6
    assert timing["snapshot_tape_read_s"] == 1.0
    assert timing["snapshot_verify_child_s"] == 1.5
    assert timing["pre_snapshot_s"] == 0.1
    assert timing["post_snapshot_s"] == 0.2
    # The widest window is tape-read done to verify-child done (the 1.5 s child), not the 0.1 s tail.
    assert timing["largest_gap"] == {"from": "stage:snapshot:tape-read:done",
                                     "to": "stage:snapshot:verify-child:done", "seconds": 1.5}


def test_snapshot_timing_split_is_unknown_on_an_older_trace_without_markers() -> None:
    trace = ("1.000 +0.000s enter | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "1.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/0.50 psi_io=2.00/1.00\n"
             "2.100 +1.100s stage:snapshot:done | wbytes=40960 psi_mem=4.00/1.50 psi_io=2.50/1.00\n")
    timing = h.snapshot_timing(trace)
    assert timing["snapshot_s"] == 1.0
    assert timing["snapshot_tape_read_s"] is None
    assert timing["snapshot_verify_child_s"] is None
    # No later event: the scan ends with the snapshot, so nothing follows it.
    assert timing["pre_snapshot_s"] == 0.1
    assert timing["post_snapshot_s"] == 0.0
    assert timing["largest_gap"] == {"from": "stage:snapshot:start",
                                     "to": "stage:snapshot:done", "seconds": 1.0}


def test_snapshot_timing_records_the_tape_bytes_it_read_against() -> None:
    # The tape size survives the trace's deletion, so wbytes can be read against it:
    # 2026-12-20 09:20Z took 144.8 s writing 2020 MB over a 297 MB tape.
    trace = ("1.000 +0.000s enter | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "1.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "1.200 +0.200s stage:snapshot:tape-bytes=297093465 | wbytes=8192 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "2.100 +1.100s stage:snapshot:done | wbytes=40960 psi_mem=0.00/0.00 psi_io=0.00/0.00\n")
    assert h.snapshot_timing(trace)["snapshot_tape_bytes"] == 297093465
    # A failed stat reads as None, not as a zero-byte tape.
    unread = trace.replace("tape-bytes=297093465", "tape-bytes=None")
    assert h.snapshot_timing(unread)["snapshot_tape_bytes"] is None


def test_largest_gap_keeps_trace_order_when_markers_share_a_millisecond() -> None:
    # 2026-12-21 23:53Z scan cd9da800 reported `local-readings:start ->
    # body-network-readings:start 2.78 s` although local-readings:done was written in the
    # same 3-decimal elapsed tick as body-network:start. The tie sort put the alphabetically
    # earlier next-stage start first and named the gap after it. Keep trace order on ties.
    trace = ("1.000 +0.000s enter | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "2.880 +1.880s stage:local-readings:start | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "5.660 +4.660s stage:local-readings:done | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "5.660 +4.660s stage:body-network-readings:start | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "5.670 +4.670s stage:body-network-readings:done | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "5.800 +4.800s sample:done | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n")
    timing = h.snapshot_timing(trace)
    assert timing["local_readings_s"] == 2.78
    assert timing["largest_gap"] == {"from": "stage:local-readings:start",
                                     "to": "stage:local-readings:done", "seconds": 2.78}

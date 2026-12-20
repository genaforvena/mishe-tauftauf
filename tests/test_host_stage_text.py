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
    assert h.snapshot_timing("1.000 +0.000s enter | wbytes=0\n")["snapshot_cost"] is None

"""The host sample on a stage line decodes to numbers, and a stage's delta is None, never zero, when unknown."""
from __future__ import annotations

from mishe_tauftauf import host_stage_text as h


def test_host_sample_reads_write_total_and_both_pressure_lines() -> None:
    sample = h.parse_host_sample(
        "| wbytes=8192 psi_mem=82.84/57.09/12.00/9.00 psi_io=17.02/12.96/1.00/0.50")
    assert sample == {"wbytes": 8192, "psi_mem": [82.84, 57.09, 12.0, 9.0],
                      "psi_io": [17.02, 12.96, 1.0, 0.5],
                      "cg_psi_mem": [None, None, None, None],
                      "cg_psi_cpu": [None, None, None, None],
                      "cg_mem_high": None, "cg_mem_max": None}
    # A line from before the totals were sampled keeps avg10 and reads the totals unknown.
    old = h.parse_host_sample("| wbytes=8192 psi_mem=82.84/57.09 psi_io=17.02/12.96")
    assert old["psi_mem"] == [82.84, None, 57.09, None]


def test_host_sample_reads_cgroup_memory_event_counts() -> None:
    sample = h.parse_host_sample(
        "| wbytes=8192 psi_mem=82.84/57.09 psi_io=17.02/12.96 cg_mem_high=12 cg_mem_max=3")
    assert sample["cg_mem_high"] == 12
    assert sample["cg_mem_max"] == 3


def test_memory_events_parser_keeps_a_malformed_count_unknown() -> None:
    from mishe_tauftauf import cgroup_self_text
    events = cgroup_self_text.parse_memory_events("low 0\nhigh 7\nmax n/a\noom 2\n")
    assert events == {"low": 0, "high": 7, "max": None, "oom": 2}


def test_host_sample_keeps_an_unreadable_field_unknown() -> None:
    sample = h.parse_host_sample("| wbytes=? psi_mem=? psi_io=1.23/?")
    assert sample["wbytes"] is None
    assert sample["psi_mem"] == [None, None, None, None]
    assert sample["psi_io"] == [1.23, None, None, None]
    assert h.parse_host_sample(None)["wbytes"] is None


def test_stage_deltas_subtract_the_stall_totals_and_refuse_a_backwards_one() -> None:
    start = {"wbytes": 10, "psi_mem": [1.0, 100.0, 2.0, 50.0], "psi_io": [0.0, 10.0, None, None]}
    done = {"wbytes": 30, "psi_mem": [0.5, 400.0, 3.5, 40.0], "psi_io": [1.0, 15.0, 1.0, 1.0]}
    assert h.stage_deltas(start, done) == {
        "wbytes": 20, "psi_mem_some_us": 300.0, "psi_mem_full_us": None,
        "psi_io_some_us": 5.0, "psi_io_full_us": None,
        "cg_psi_mem_some_us": None, "cg_psi_mem_full_us": None,
        "cg_psi_cpu_some_us": None, "cg_psi_cpu_full_us": None}
    # The calling cgroup's own pressure is subtracted in the same way.
    own = h.stage_deltas(
        {"wbytes": 10, "psi_mem": [0.0, 0.0, 0.0, 0.0], "psi_io": [0.0, 0.0, 0.0, 0.0],
         "cg_psi_mem": [0.1, 10.0, 0.0, 0.0], "cg_psi_cpu": [1.0, 5.0, 0.5, 2.0]},
        {"wbytes": 30, "psi_mem": [0.0, 0.0, 0.0, 0.0], "psi_io": [0.0, 0.0, 0.0, 0.0],
         "cg_psi_mem": [0.2, 60.0, 0.1, 4.0], "cg_psi_cpu": [2.0, 25.0, 1.0, 12.0]})
    assert own["cg_psi_mem_some_us"] == 50.0
    assert own["cg_psi_mem_full_us"] == 4.0
    assert own["cg_psi_cpu_some_us"] == 20.0
    assert own["cg_psi_cpu_full_us"] == 10.0
    # The avg10 level fell between the samples, as it does whenever the host quiets down:
    # the stall-total delta is still measured, where the old avg10 subtraction read None.
    quieted = h.stage_deltas({"psi_mem": [5.6, 100.0, 5.44, 90.0], "psi_io": [12.31, 7.0, 12.15, 6.0]},
                             {"psi_mem": [5.21, 260.0, 5.13, 240.0], "psi_io": [12.14, 9.0, 12.05, 8.0]})
    assert quieted["psi_mem_some_us"] == 160.0
    assert quieted["psi_mem_full_us"] == 150.0
    assert quieted["psi_io_some_us"] == 2.0
    assert quieted["psi_io_full_us"] == 2.0


def test_snapshot_timing_records_the_snapshot_cost_when_the_stage_is_present() -> None:
    trace = ("1.000 +0.000s enter | wbytes=0 psi_mem=0.00/0.00/0.00/0.00 psi_io=0.00/0.00/0.00/0.00\n"
             "1.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/10.00/0.50/8.00 "
             "psi_io=2.00/4.00/1.00/3.00\n"
             "2.100 +1.100s stage:snapshot:done | wbytes=40960 psi_mem=4.00/40.00/1.50/10.00 "
             "psi_io=2.50/5.00/1.00/6.00\n")
    timing = h.snapshot_timing(trace)
    assert timing["snapshot_s"] == 1.0
    assert timing["snapshot_cost"] == {"wbytes": 32768, "psi_mem_some_us": 30.0, "psi_mem_full_us": 2.0,
                                       "psi_io_some_us": 1.0, "psi_io_full_us": 3.0,
                                       "cg_psi_mem_some_us": None, "cg_psi_mem_full_us": None,
                                       "cg_psi_cpu_some_us": None, "cg_psi_cpu_full_us": None}


def test_snapshot_timing_has_no_cost_without_the_stage() -> None:
    timing = h.snapshot_timing("1.000 +0.000s enter | wbytes=0\n")
    assert timing["snapshot_cost"] is None
    assert timing["snapshot_tape_read_s"] is None
    assert timing["snapshot_verify_child_s"] is None
    assert timing["snapshot_started_at"] is None
    assert timing["snapshot_finished_at"] is None
    assert timing["snapshot_memory_events"] == {
        "high": None, "max": None, "reason": "snapshot stage markers missing"}


def test_snapshot_timing_records_cgroup_own_psi_deltas() -> None:
    trace = ("1797810000.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/1.00/0.00/0.00 "
             "psi_io=2.00/1.00/0.00/0.00 cg_mem_high=10 cg_mem_max=4 "
             "cg_psi_mem=0.00/1000/0.00/500 cg_psi_cpu=1.00/2000/0.00/0\n"
             "1797810005.100 +5.100s stage:snapshot:done | wbytes=40960 psi_mem=4.00/2.00/0.00/0.00 "
             "psi_io=2.50/1.00/0.00/0.00 cg_mem_high=17 cg_mem_max=4 "
             "cg_psi_mem=0.10/4500/0.05/1500 cg_psi_cpu=2.00/9000/0.50/3000\n")
    cost = h.snapshot_timing(trace)["snapshot_cost"]
    # Host pressure and the calling cgroup's own pressure are stored separately.
    assert cost["psi_mem_some_us"] == 1.0
    assert cost["cg_psi_mem_some_us"] == 3500.0
    assert cost["cg_psi_mem_full_us"] == 1000.0
    assert cost["cg_psi_cpu_some_us"] == 7000.0
    assert cost["cg_psi_cpu_full_us"] == 3000.0


def test_snapshot_timing_records_epoch_endpoints_and_memory_event_delta() -> None:
    trace = ("1797810000.000 +0.000s enter | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "1797810000.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/0.50 "
             "psi_io=2.00/1.00 cg_mem_high=10 cg_mem_max=4\n"
             "1797810028.140 +28.140s stage:snapshot:done | wbytes=40960 psi_mem=4.00/1.50 "
             "psi_io=2.50/1.00 cg_mem_high=17 cg_mem_max=4\n")
    timing = h.snapshot_timing(trace)
    assert timing["snapshot_started_at"] == 1797810000.1
    assert timing["snapshot_finished_at"] == 1797810028.14
    # A measured zero max delta is a real 0 with no reason; high moved by 7.
    assert timing["snapshot_memory_events"] == {"high": 7, "max": 0, "reason": None}


def test_snapshot_memory_events_stay_unknown_not_zero_when_unreadable_or_reset() -> None:
    unreadable = ("1797810000.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/0.50 "
                  "psi_io=2.00/1.00 cg_mem_high=? cg_mem_max=4\n"
                  "1797810001.100 +1.100s stage:snapshot:done | wbytes=40960 psi_mem=4.00/1.50 "
                  "psi_io=2.50/1.00 cg_mem_high=3 cg_mem_max=?\n")
    timing = h.snapshot_timing(unreadable)
    assert timing["snapshot_memory_events"]["high"] is None
    assert timing["snapshot_memory_events"]["max"] is None
    assert timing["snapshot_memory_events"]["reason"] == "high unreadable; max unreadable"

    reset = ("1797810000.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/0.50 "
             "psi_io=2.00/1.00 cg_mem_high=9 cg_mem_max=5\n"
             "1797810001.100 +1.100s stage:snapshot:done | wbytes=40960 psi_mem=4.00/1.50 "
             "psi_io=2.50/1.00 cg_mem_high=2 cg_mem_max=5\n")
    timing = h.snapshot_timing(reset)
    assert timing["snapshot_memory_events"] == {
        "high": None, "max": 0, "reason": "high counter reset"}

    # An older trace with no cgroup fields reads as unknown, never as a zero delta.
    old = ("1797810000.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/0.50 psi_io=2.00/1.00\n"
           "1797810001.100 +1.100s stage:snapshot:done | wbytes=40960 psi_mem=4.00/1.50 psi_io=2.50/1.00\n")
    timing = h.snapshot_timing(old)
    assert timing["snapshot_memory_events"] == {
        "high": None, "max": None, "reason": "high unreadable; max unreadable"}


def test_stage_suffix_reads_the_calling_cgroup_memory_events(tmp_path, monkeypatch) -> None:
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "self_cgroup").write_text(
        "0::/user.slice/mishe.slice/mishe-plants.slice/mishe-producer-readings.service\n",
        encoding="utf-8")
    group = tmp_path / "cgroup" / "user.slice/mishe.slice/mishe-plants.slice/mishe-producer-readings.service"
    group.mkdir(parents=True)
    (group / "memory.events").write_text("low 0\nhigh 11\nmax 2\noom 0\n", encoding="utf-8")
    (group / "memory.pressure").write_text(
        "some avg10=1.00 avg60=0.50 avg300=0.10 total=1234\n"
        "full avg10=0.20 avg60=0.10 avg300=0.05 total=500\n", encoding="ascii")
    (group / "cpu.pressure").write_text(
        "some avg10=3.00 avg60=1.00 avg300=0.20 total=4321\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n", encoding="ascii")
    pressure = tmp_path / "pressure"
    pressure.mkdir()
    (pressure / "memory").write_text("some avg10=1.00 avg60=0.00 avg300=0.00 total=0\n"
                                     "full avg10=0.50 avg60=0.00 avg300=0.00 total=0\n", encoding="utf-8")
    (pressure / "io").write_text("some avg10=2.00 avg60=0.00 avg300=0.00 total=0\n"
                                 "full avg10=1.00 avg60=0.00 avg300=0.00 total=0\n", encoding="utf-8")
    (tmp_path / "io").write_text("write_bytes: 8192\n", encoding="utf-8")
    monkeypatch.setattr(h, "OWN_CGROUP_FILE", tmp_path / "proc" / "self_cgroup")
    monkeypatch.setattr(h, "CGROUP_ROOT", tmp_path / "cgroup")
    monkeypatch.setattr(h, "PRESSURE_DIR", pressure)
    monkeypatch.setattr(h, "SELF_IO", tmp_path / "io")
    suffix = h.stage_suffix()
    assert "cg_mem_high=11 cg_mem_max=2" in suffix
    assert "cg_psi_mem=1.00/1234/0.20/500" in suffix
    assert "cg_psi_cpu=3.00/4321/0.00/0" in suffix
    # A missing memory.events leaves both counts unknown rather than zero.
    (group / "memory.events").unlink()
    assert "cg_mem_high=? cg_mem_max=?" in h.stage_suffix()
    # A missing cgroup pressure file stays unknown, never zero.
    (group / "memory.pressure").unlink()
    (group / "cpu.pressure").unlink()
    suffix = h.stage_suffix()
    assert "cg_psi_mem=?" in suffix
    assert "cg_psi_cpu=?" in suffix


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


def test_snapshot_timing_combined_pass_leaves_the_split_unknown_not_zero() -> None:
    # The one-pass Rust snapshot frames, derives facts and verifies records in one
    # stream: a single marker must not be read as tape-read taking the whole time
    # and verification costing ~0 s.
    trace = ("1.000 +0.000s enter | wbytes=0 psi_mem=0.00/0.00 psi_io=0.00/0.00\n"
             "1.100 +0.100s stage:snapshot:start | wbytes=8192 psi_mem=1.00/0.50 psi_io=2.00/1.00\n"
             "2.100 +1.100s stage:snapshot:tape-bytes=299238511 | wbytes=8192 psi_mem=1.00/0.50 psi_io=2.00/1.00\n"
             "3.600 +2.600s stage:snapshot:combined-pass:done | wbytes=21921792 psi_mem=4.00/1.50 psi_io=2.50/1.00\n"
             "3.700 +2.700s stage:snapshot:done | wbytes=21921792 psi_mem=4.00/1.50 psi_io=2.50/1.00\n")
    timing = h.snapshot_timing(trace)
    assert timing["snapshot_s"] == 2.6
    assert timing["snapshot_tape_read_s"] is None
    assert timing["snapshot_verify_child_s"] is None
    assert timing["snapshot_tape_bytes"] == 299238511
    assert timing["largest_gap"] == {"from": "stage:snapshot:tape-bytes=299238511",
                                     "to": "stage:snapshot:combined-pass:done", "seconds": 1.5}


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

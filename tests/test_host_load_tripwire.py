"""The host load tripwire reads MemAvailable, IO PSI, and the Qwen memory-PSI trial limit."""
import importlib.util
import json
import os
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "checks" / "host-load-tripwire.py"
spec = importlib.util.spec_from_file_location("host_load_tripwire", CHECK)
tw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tw)


def fake_proc(tmp_path, available_kb, io_avg10, mem_avg10=0.07, io_avg60=1.00, mem_avg60=0.00):
    (tmp_path / "pressure").mkdir(parents=True, exist_ok=True)
    (tmp_path / "meminfo").write_text(f"MemTotal:  32787668 kB\nMemAvailable:  {available_kb} kB\n")
    (tmp_path / "pressure" / "io").write_text(
        f"some avg10={io_avg10:.2f} avg60={io_avg60:.2f} avg300=1.00 total=1\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    (tmp_path / "pressure" / "memory").write_text(
        f"some avg10={mem_avg10:.2f} avg60={mem_avg60:.2f} avg300=0.00 total=1\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    return str(tmp_path)


def test_summary_prints_avg60_beside_avg10_without_changing_the_verdict(tmp_path):
    # avg10 is a 10 s half-life average: a fading burst shows avg60 far below avg10, a
    # holding one shows avg60 near it. Either way only avg10 decides the verdict.
    fading = fake_proc(tmp_path / "fading", 24 * 1024 * 1024, 12.0, io_avg60=2.0)
    holding = fake_proc(tmp_path / "holding", 24 * 1024 * 1024, 12.0, io_avg60=11.5)
    for proc in (fading, holding):
        code, line = tw.verdict(proc)
        assert code == tw.GREEN
    assert "IO PSI some avg10 12 avg60 2" in tw.verdict(fading)[1]
    assert "IO PSI some avg10 12 avg60 11.5" in tw.verdict(holding)[1]


def test_avg60_alone_never_trips(tmp_path):
    # A long 60 s average above the limit with a quiet 10 s window is a past, not current, stall.
    code, line = tw.verdict(fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, io_avg60=30.0, mem_avg60=20.0))
    assert code == tw.GREEN
    assert "avg60 30" in line


def test_quiet_host_is_green(tmp_path):
    code, line = tw.verdict(fake_proc(tmp_path, 24 * 1024 * 1024, 0.5))
    assert code == tw.GREEN
    assert line.startswith("GREEN")


def test_memory_psi_at_trial_limit_is_red(tmp_path):
    code, line = tw.verdict(fake_proc(tmp_path, 24 * 1024 * 1024, 0.5, mem_avg10=10.0))
    assert code == tw.RED
    assert "memory PSI some avg10 10 at or above 10" in line


def test_memory_psi_below_trial_limit_is_green(tmp_path):
    code, line = tw.verdict(fake_proc(tmp_path, 24 * 1024 * 1024, 0.5, mem_avg10=9.99))
    assert code == tw.GREEN
    assert "memory PSI some avg10 9.99" in line

def test_pressure_red_with_ample_available_is_labelled_pressure_only(tmp_path):
    # 2026-12-12 retained samples: every RED sample had >= 17.1 GB free, so the
    # verdict must say headroom is intact and the trip is a PSI burst, without
    # the reader opening host-load-samples.jsonl. The verdict stays RED.
    code, line = tw.verdict(fake_proc(tmp_path, 24 * 1024 * 1024, 0.5, mem_avg10=10.0))
    assert code == tw.RED
    assert line.startswith("RED pressure-only (headroom intact): memory PSI")


def test_low_available_memory_red_is_not_labelled_pressure_only(tmp_path):
    code, line = tw.verdict(fake_proc(tmp_path, int(5.5 * 1024 * 1024), 2.0, mem_avg10=0.0))
    assert code == tw.RED
    assert "pressure-only" not in line


def test_pressure_red_with_unreadable_available_is_not_labelled_pressure_only(tmp_path):
    # Unreadable headroom is UNKNOWN evidence: no label may claim it intact.
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 0.5, mem_avg10=10.05)
    (tmp_path / "meminfo").unlink()
    code, line = tw.verdict(proc)
    assert code == tw.RED
    assert "pressure-only" not in line

def test_available_memory_below_the_floor_is_red_with_quiet_psi(tmp_path):
    # The 06:59Z guard trip: memory PSI ~0 and 8.6 GB available. 8.6 GB is below the
    # 12 GB floor, so the memory limit itself is RED without IO carrying it.
    code, line = tw.verdict(fake_proc(tmp_path, int(8.6 * 1024 * 1024), 2.0, mem_avg10=0.0))
    assert code == tw.RED
    assert "MemAvailable 8.6 GB below 12 GB" in line




def test_low_available_red_names_anon_and_swap_when_meminfo_has_them(tmp_path):
    # 2026-12-14 02:53Z: 6.8 GB available with memory PSI 3.4, recovered to 24 GB in
    # five minutes. The verdict must say whether that was reclaim or held memory.
    proc = fake_proc(tmp_path, int(6.8 * 1024 * 1024), 2.0, mem_avg10=0.0)
    with open(Path(proc) / "meminfo", "a") as handle:
        handle.write("SwapTotal:  16777212 kB\nSwapFree:  14680240 kB\nAnonPages:  20382804 kB\n")
    code, line = tw.verdict(proc)
    assert code == tw.RED
    assert "; anon 19.4 GB, swap used 2.0 GB" in line


def test_low_available_red_omits_the_shape_when_meminfo_lacks_it(tmp_path):
    # No swap or anon line: the verdict makes no guess.
    code, line = tw.verdict(fake_proc(tmp_path, int(6.8 * 1024 * 1024), 2.0, mem_avg10=0.0))
    assert code == tw.RED
    assert "anon" not in line and "swap" not in line
    assert "MemAvailable 6.8 GB below 12 GB" in line

def test_available_memory_at_the_floor_is_green(tmp_path):
    code, line = tw.verdict(fake_proc(tmp_path, 12 * 1024 * 1024, 2.0, mem_avg10=0.0))
    assert code == tw.GREEN, line


def test_io_pressure_above_15_is_red_with_memory_psi_near_zero(tmp_path):
    # Observed trip: IO PSI avg10 23 while memory PSI stayed ~0 and MemAvailable was 8.6 GB.
    code, line = tw.verdict(fake_proc(tmp_path, int(8.6 * 1024 * 1024), 23.0, mem_avg10=0.07))
    assert code == tw.RED
    assert "IO PSI some avg10 23" in line


def test_io_exactly_at_limit_is_not_red(tmp_path):
    code, _ = tw.verdict(fake_proc(tmp_path, 24 * 1024 * 1024, 15.0))
    assert code == tw.GREEN


def test_missing_io_pressure_is_unknown_not_green(tmp_path):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0)
    (tmp_path / "pressure" / "io").unlink()
    code, line = tw.verdict(proc)
    assert code == tw.UNKNOWN
    assert "io pressure" in line


def test_missing_meminfo_line_is_unknown(tmp_path):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0)
    (tmp_path / "meminfo").write_text("MemTotal:  32787668 kB\n")
    code, _ = tw.verdict(proc)
    assert code == tw.UNKNOWN


def test_unknown_line_omits_empty_parenthetical(tmp_path):
    # Nothing readable means no summary to show: a bare "()" tells a reader nothing.
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0)
    (tmp_path / "meminfo").write_text("MemTotal:  32787668 kB\n")
    (tmp_path / "pressure" / "io").unlink()
    (tmp_path / "pressure" / "memory").unlink()
    code, line = tw.verdict(proc)
    assert code == tw.UNKNOWN
    assert line == "UNKNOWN unreadable: MemAvailable, io pressure, memory pressure"



def test_missing_memory_pressure_is_unknown_not_green(tmp_path):
    # Memory PSI is reported, but an unreadable reading is missing evidence, never GREEN.
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0)
    (Path(proc) / "pressure" / "memory").unlink()
    code, line = tw.verdict(proc)
    assert code == tw.UNKNOWN
    assert "memory pressure" in line


def test_missing_memory_pressure_does_not_hide_low_available_memory(tmp_path):
    proc = fake_proc(tmp_path, int(5.5 * 1024 * 1024), 2.0)
    (Path(proc) / "pressure" / "memory").unlink()
    code, line = tw.verdict(proc)
    assert code == tw.RED
    assert "MemAvailable" in line
    assert "memory pressure" in line

def test_memory_psi_trip_survives_unreadable_meminfo(tmp_path):
    # Memory PSI is now a trip in its own right: an unreadable MemAvailable must not
    # downgrade a crossed memory-PSI limit to UNKNOWN.
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 0.5, mem_avg10=10.05)
    (Path(proc) / "meminfo").write_text("MemTotal:  32787668 kB\n")
    code, line = tw.verdict(proc)
    assert code == tw.RED
    assert "memory PSI some avg10 10.05 at or above 10" in line
    assert "unreadable: MemAvailable" in line


def test_missing_memory_pressure_does_not_hide_high_io_pressure_or_attribution(
    tmp_path, monkeypatch, capsys
):
    proc = fake_proc(tmp_path, int(8.6 * 1024 * 1024), 23.0)
    (Path(proc) / "pressure" / "memory").unlink()
    samples = iter((
        {42: (100, 0, "reader", "start")},
        {42: (100 + (25 << 20), 0, "reader", "start")},
    ))
    monkeypatch.setattr(tw, "process_io", lambda _proc: next(samples))
    monkeypatch.setattr(tw.time, "sleep", lambda _seconds: None)
    assert tw.main(["--proc", proc, "--sample", "3"]) == tw.RED
    line = capsys.readouterr().out
    assert "IO PSI some avg10 23" in line
    assert "memory pressure" in line
    assert "top I/O pid 42 read 25 MB" in line


def test_cli_exit_codes_follow_verdict(tmp_path, capsys):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    assert tw.main(["--proc", proc]) == tw.GREEN  # first pressure-only burst, debounce
    assert "host-load-tripwire: GREEN burst" in capsys.readouterr().out
    samples = tmp_path / "samples.jsonl"
    _sample_row(samples)
    assert tw.main(["--proc", proc, "--samples", str(samples)]) == tw.RED
    assert "host-load-tripwire: RED" in capsys.readouterr().out


def fake_pid(proc, pid, read_bytes, start, command="reader", write_bytes=0,
             cgroup="/user.slice/mishe.slice/mishe-wake@field-review.service", argv=None):
    base = Path(proc) / str(pid)
    base.mkdir(exist_ok=True)
    (base / "io").write_text(f"rchar: 1\nread_bytes: {read_bytes}\nwrite_bytes: {write_bytes}\n")
    fields = ["S"] + ["0"] * 49
    fields[19] = str(start)
    (base / "stat").write_text(f"{pid} ({command}) " + " ".join(fields) + "\n")
    tokens = argv if argv is not None else [command, "--flag"]
    (base / "cmdline").write_text("\0".join(tokens) + "\0")
    (base / "cgroup").write_text(f"0::/{cgroup}\n")


def test_top_io_names_the_process_that_read_the_most(tmp_path):
    fake_pid(tmp_path, 10, 1_000, start=50, command="idle")
    fake_pid(tmp_path, 11, 1_000, start=50, command="reader")
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 1_000 + 5_000, start=50, command="idle")
    fake_pid(tmp_path, 11, 1_000 + (300 << 20), start=50, command="reader")
    after = tw.process_io(str(tmp_path))
    line = tw.top_io(str(tmp_path), before, after, 3)
    assert "pid 11" in line and "read 300 MB" in line and "in 3 s" in line
    assert "pid 10" not in line


def test_top_io_names_a_writer_not_only_a_reader(tmp_path):
    # /proc/<pid>/io write_bytes is block-layer write I/O: an IO-pressure trip from a
    # write storm must name the writer, not stay empty because it read nothing.
    fake_pid(tmp_path, 10, 1_000, start=50, command="idle")
    fake_pid(tmp_path, 11, 1_000, start=50, command="writer")
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 11, 1_000, start=50, command="writer", write_bytes=300 << 20)
    line = tw.top_io(str(tmp_path), before, tw.process_io(str(tmp_path)), 3)
    assert "pid 11" in line and "wrote 300 MB" in line


def test_top_io_ranks_read_and_write_together(tmp_path):
    fake_pid(tmp_path, 10, 1_000, start=50, command="half_reader")
    fake_pid(tmp_path, 11, 1_000, start=50, command="full_writer")
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 1_000 + (40 << 20), start=50, command="half_reader")
    fake_pid(tmp_path, 11, 1_000, start=50, command="full_writer", write_bytes=100 << 20)
    assert "pid 11" in tw.top_io(str(tmp_path), before, tw.process_io(str(tmp_path)), 3)


def test_top_io_does_not_credit_a_reused_pid(tmp_path):
    fake_pid(tmp_path, 10, 1_000, start=50)
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 1_000 + (300 << 20), start=51)
    assert tw.top_io(str(tmp_path), before, tw.process_io(str(tmp_path)), 3) == ""


def test_top_io_is_empty_without_io(tmp_path):
    fake_pid(tmp_path, 10, 1_000, start=50)
    before = tw.process_io(str(tmp_path))
    assert tw.top_io(str(tmp_path), before, tw.process_io(str(tmp_path)), 3) == ""


def test_unreadable_pid_is_skipped_not_an_error(tmp_path):
    fake_pid(tmp_path, 10, 1_000, start=50)
    (tmp_path / "11").mkdir()
    (tmp_path / "self").mkdir()
    assert set(tw.process_io(str(tmp_path))) == {10}


def test_pid_without_a_read_bytes_line_is_skipped_not_an_error(tmp_path):
    # A process exiting between the io open and read yields an empty/incomplete io file.
    fake_pid(tmp_path, 10, 1_000, start=50)
    (tmp_path / "11").mkdir()
    (tmp_path / "11" / "io").write_text("")
    assert set(tw.process_io(str(tmp_path))) == {10}

def test_top_io_sums_a_units_workers_and_names_the_unit(tmp_path):
    # One service forks workers; each pid alone understates the unit. Two units hold I/O,
    # so the line names both: the unit is what a person can stop or move.
    fake_pid(tmp_path, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@a.service")
    fake_pid(tmp_path, 11, 0, start=50, cgroup="/mishe.slice/mishe-wake@a.service")
    fake_pid(tmp_path, 12, 0, start=50, cgroup="/mishe.slice/mishe-producer-budget.service")
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 60 << 20, start=50, cgroup="/mishe.slice/mishe-wake@a.service")
    fake_pid(tmp_path, 11, 40 << 20, start=50, cgroup="/mishe.slice/mishe-wake@a.service")
    fake_pid(tmp_path, 12, 1 << 20, start=50, cgroup="/mishe.slice/mishe-producer-budget.service")
    line = tw.top_io(str(tmp_path), before, tw.process_io(str(tmp_path)), 3)
    assert "units mishe-wake@a.service 100 MB, mishe-producer-budget.service 1 MB" in line


def test_top_io_omits_the_unit_list_when_one_unit_holds_everything(tmp_path):
    fake_pid(tmp_path, 10, 0, start=50)
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 5 << 20, start=50)
    line = tw.top_io(str(tmp_path), before, tw.process_io(str(tmp_path)), 3)
    assert "units" not in line


def test_top_io_counts_a_process_without_a_cgroup_under_unknown(tmp_path):
    # A pid that exits between the io sample and the cgroup read must still be counted,
    # and its unreadable cgroup is UNKNOWN, not a silently dropped row.
    fake_pid(tmp_path, 10, 0, start=50, cgroup="/mishe.slice/a.service")
    fake_pid(tmp_path, 11, 0, start=50)
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 2 << 20, start=50, cgroup="/mishe.slice/a.service")
    fake_pid(tmp_path, 11, 3 << 20, start=50)
    (tmp_path / "11" / "cgroup").unlink()
    line = tw.top_io(str(tmp_path), before, tw.process_io(str(tmp_path)), 3)
    assert "units ? 3 MB, a.service 2 MB" in line




def test_main_samples_only_on_red(tmp_path, capsys, monkeypatch):
    calls = []
    monkeypatch.setattr(tw, "process_io", lambda proc: calls.append(proc) or {1: (0, 0, "x", "1")})
    green = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0)
    assert tw.main(["--proc", green, "--sample", "0.01"]) == tw.GREEN
    assert calls == []
    red = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    assert tw.main(["--proc", red, "--sample", "0.01"]) == tw.GREEN  # first pressure-only burst
    assert calls == [red, red]


def _sample_row(path, available_kb=24 * 1024 * 1024, io_avg10=40.0, mem_avg10=0.0, at=None):
    import time as _time
    path.write_text(json.dumps(
        {"at": _time.time() - 60 if at is None else at,
         "available_kb": available_kb, "io_avg10": io_avg10, "mem_avg10": mem_avg10,
         "cpu_avg10": 0.0, "cpu_full_avg10": 0.0, "holders": ""}) + "\n")


def test_first_pressure_only_red_is_a_green_burst_with_the_sample_recorded(tmp_path, monkeypatch):
    # 2026-12-13: 34 pressure-only samples in 6 h, 13 singletons, MemAvailable never
    # below the floor. One burst must not wake health; the retained row still records it.
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    path = tmp_path / "samples.jsonl"
    monkeypatch.setattr(tw, "process_io",
                        lambda _p: iter([{1: (0, 0, "r", "7")}, {1: (1 << 20, 0, "r", "7")}]).__next__())
    monkeypatch.setattr(tw.time, "sleep", lambda _s: None)
    assert tw.main(["--proc", proc, "--sample", "3", "--samples", str(path)]) == tw.GREEN
    rows = [json.loads(l) for l in path.read_text().splitlines()]
    assert rows[0]["io_avg10"] == 40.0


def test_second_consecutive_pressure_only_red_is_red(tmp_path, monkeypatch):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    path = tmp_path / "samples.jsonl"
    _sample_row(path)
    monkeypatch.setattr(tw, "process_io",
                        lambda _p: iter([{1: (0, 0, "r", "7")}, {1: (1 << 20, 0, "r", "7")}]).__next__())
    monkeypatch.setattr(tw.time, "sleep", lambda _s: None)
    assert tw.main(["--proc", proc, "--sample", "3", "--samples", str(path)]) == tw.RED


def test_headroom_red_is_immediate_without_a_prior_run(tmp_path, monkeypatch):
    proc = fake_proc(tmp_path, int(5.5 * 1024 * 1024), 40.0)
    monkeypatch.setattr(tw, "process_io",
                        lambda _p: iter([{1: (0, 0, "r", "7")}, {1: (1 << 20, 0, "r", "7")}]).__next__())
    monkeypatch.setattr(tw.time, "sleep", lambda _s: None)
    assert tw.main(["--proc", proc, "--sample", "3"]) == tw.RED


def test_pressure_run_ignores_a_torn_or_unreadable_tail(tmp_path):
    path = tmp_path / "samples.jsonl"
    path.write_text('{"at": 1, "available_kb": %d, "io_avg10": 40.0, "mem_avg10": 0.0}\nTORN\n'
                    % (24 * 1024 * 1024))
    assert tw.prior_pressure_run(str(path)) == 0
    _sample_row(path, io_avg10=None)
    assert tw.prior_pressure_run(str(path)) == 0
    assert tw.prior_pressure_run(str(tmp_path / "missing.jsonl")) == 0

def test_pressure_run_ignores_a_stale_or_gapped_tail(tmp_path):
    import time as _time
    now = _time.time()
    path = tmp_path / "samples.jsonl"
    kb = 24 * 1024 * 1024
    # Tail row from before a producer outage: it must not confirm a burst.
    _sample_row(path, at=now - 3600)
    assert tw.prior_pressure_run(str(path), now=now) == 0
    # Two pressure-only rows a gap apart are not consecutive runs either.
    path.write_text("\n".join(
        json.dumps({"at": t, "available_kb": kb, "io_avg10": 40.0, "mem_avg10": 0.0})
        for t in (now - 400, now - 60)) + "\n")
    assert tw.prior_pressure_run(str(path), now=now) == 1
    # An undated row confirms nothing, however fresh the file looks.
    path.write_text('{"available_kb": %d, "io_avg10": 40.0, "mem_avg10": 0.0}\n' % kb)
    assert tw.prior_pressure_run(str(path), now=now) == 0


def test_pressure_run_does_not_count_a_neighbour_excused_row(tmp_path):
    # 2026-12-21: sustained neighbour-memory-only rows (verdict GREEN) were
    # counted as pressure-only REDs, so the next single IO sample burst went
    # RED at 01:14:38 and 01:36:56 instead of being debounced. A row judged
    # GREEN by the neighbour proof must break the consecutive RED run.
    import time as _time
    now = _time.time()
    path = tmp_path / "samples.jsonl"
    kb = 24 * 1024 * 1024
    path.write_text(json.dumps(
        {"at": now - 60, "available_kb": kb, "io_avg10": 1.0, "mem_avg10": 62.52,
         "cpu_avg10": 5.0, "cpu_full_avg10": 0.0, "holders": "", "neighbour_only": True}
    ) + "\n")
    assert tw.prior_pressure_run(str(path), now=now) == 0


def test_a_lone_io_burst_after_neighbour_memory_stays_a_green_burst(tmp_path, capsys):
    # The same shape end to end: a neighbour-memory-only reading is recorded
    # GREEN, then one IO sample above the limit is still the first burst, not
    # the second confirming run.
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_slice(root, "mishe.slice/mishe-plants.slice", 0.0)
    fake_slice(root, "gk.slice/gk-plants.slice", 54.6)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=25.0)
    fake_rss(proc, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN
    out = capsys.readouterr().out
    assert "GREEN neighbour-memory-only (gk-plants.slice)" in out, out
    assert json.loads(path.read_text().splitlines()[-1])["neighbour_only"] is True
    # Next run: IO alone above 15 with memory quiet and no neighbour IO proof.
    fake_proc(tmp_path, 24 * 1024 * 1024, 40.0, mem_avg10=0.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN
    out = capsys.readouterr().out
    assert "GREEN burst (pressure-only, 1/2 runs)" in out, out


def test_main_rejudges_pressure_after_the_window_and_keeps_the_window_reader(tmp_path, capsys, monkeypatch):
    """The reader named is the one measured in the window; the verdict is the pressure at its end."""
    io_file = tmp_path / "pressure" / "io"
    fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    real_sleep = tw.time.sleep

    def clear_during_window(seconds):
        io_file.write_text(
            "some avg10=1.00 avg60=1.00 avg300=1.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        real_sleep(seconds)

    monkeypatch.setattr(tw.time, "sleep", clear_during_window)
    before = {1: (0, 0, "reader", "7")}
    after = {1: (300 << 20, 0, "reader", "7")}
    samples = iter([before, after])
    monkeypatch.setattr(tw, "process_io", lambda proc: next(samples))
    assert tw.main(["--proc", str(tmp_path), "--sample", "0.01"]) == tw.GREEN
    out = capsys.readouterr().out
    assert out.startswith("host-load-tripwire: GREEN")
    assert "top I/O pid 1 read 300 MB" in out


def test_main_names_the_reader_when_pressure_still_holds(tmp_path, capsys, monkeypatch):
    fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    before = {1: (0, 0, "reader", "7")}
    after = {1: (300 << 20, 0, "reader", "7")}
    samples = iter([before, after])
    monkeypatch.setattr(tw, "process_io", lambda proc: next(samples))
    monkeypatch.setattr(tw.time, "sleep", lambda seconds: None)
    assert tw.main(["--proc", str(tmp_path), "--sample", "0.01"]) == tw.GREEN  # first burst
    assert "top I/O pid 1 read 300 MB" in capsys.readouterr().out


def test_io_holders_names_the_units_that_moved_the_bytes(tmp_path):
    fake_pid(tmp_path, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@a.service", write_bytes=0)
    fake_pid(tmp_path, 11, 0, start=50, cgroup="/mishe.slice/mishe-producer-b.service", write_bytes=0)
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@a.service", write_bytes=100 << 20)
    fake_pid(tmp_path, 11, 0, start=50, cgroup="/mishe.slice/mishe-producer-b.service", write_bytes=2 << 20)
    assert tw.io_holders(str(tmp_path), before, tw.process_io(str(tmp_path))) == (
        "io mishe-wake@a.service 100 MB, mishe-producer-b.service 2 MB")


def test_io_holders_is_empty_without_comparable_io(tmp_path):
    fake_pid(tmp_path, 10, 1_000, start=50)
    before = tw.process_io(str(tmp_path))
    assert tw.io_holders(str(tmp_path), before, tw.process_io(str(tmp_path))) == ""


def test_samples_record_io_holders_when_a_red_reading_is_attributed(tmp_path, monkeypatch):
    # Memory is quiet but IO is over the limit: the retained row must name the I/O unit,
    # or the spike can be seen after the fact but never explained (the journal rotates).
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0, mem_avg10=0.5)
    fake_pid(proc, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@a.service")
    before_io = tw.process_io(proc)
    fake_pid(proc, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@a.service", write_bytes=200 << 20)
    samples = iter([before_io, tw.process_io(proc)])
    monkeypatch.setattr(tw, "process_io", lambda _proc: next(samples))
    monkeypatch.setattr(tw.time, "sleep", lambda _seconds: None)
    path = tmp_path / "samples.jsonl"
    assert tw.main(["--proc", proc, "--sample", "3", "--samples", str(path)]) == tw.GREEN  # first burst
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0]["holders"] == "io mishe-wake@a.service 200 MB"


def test_printed_io_trip_names_the_site_home_scan_not_only_the_sample(tmp_path, monkeypatch, capsys):
    # 2026-12-19 12:44Z: the printed RED named a transient neighbour top pid while
    # our own wake grepped the site home; the site-home scan tag lived only in the
    # retained sample row. The live signal line must carry the sustained IO holders.
    home = tmp_path / "site"
    home.mkdir()
    (home / "wakes").mkdir()
    (home / "wakes" / "a.json").write_text("x" * 2048)
    proc = fake_proc(tmp_path / "proc", 24 * 1024 * 1024, 40.0, mem_avg10=0.5)
    monkeypatch.setenv("MISHE_SEED_HOME", str(home))
    argv = ["grep", "-rln", "engine-routing", "--include=*.json", str(home)]
    fake_pid(proc, 10, 0, start=50, command="grep", argv=argv,
             cgroup="/mishe.slice/mishe-wake@field-review.service")
    before_io = tw.process_io(proc)
    fake_pid(proc, 10, 200 << 20, start=50, command="grep", argv=argv,
             cgroup="/mishe.slice/mishe-wake@field-review.service")
    samples = iter([before_io, tw.process_io(proc)])
    monkeypatch.setattr(tw, "process_io", lambda _proc: next(samples))
    monkeypatch.setattr(tw.time, "sleep", lambda _seconds: None)
    assert tw.main(["--proc", proc, "--sample", "3"]) == tw.GREEN  # first burst
    out = capsys.readouterr().out
    assert ("io mishe-wake@field-review.service 200 MB "
            f"[site-home scan: {home}, 1 files 0.0 MiB]") in out


def test_samples_append_one_line_per_run_with_the_readings(tmp_path):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 12.0, mem_avg10=3.5)
    path = tmp_path / "samples.jsonl"
    for _ in range(2):
        assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path)]) == tw.GREEN
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 2
    assert rows[0]["available_kb"] == 24 * 1024 * 1024
    assert rows[0]["io_avg10"] == 12.0 and rows[0]["mem_avg10"] == 3.5


def test_samples_record_cpu_pressure_without_judging_it(tmp_path):
    # CPU PSI is retained evidence for a future threshold, never part of the verdict: an
    # oversubscribed host shows high `some` while `full` stays near 0 (2026-12-12: host
    # some avg10 41%, full 0%). A saturated CPU reading must still be GREEN here.
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 0.5)
    (Path(proc) / "pressure" / "cpu").write_text(
        "some avg10=41.31 avg60=43.69 avg300=25.49 total=1\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    path = tmp_path / "samples.jsonl"
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path)]) == tw.GREEN
    row = json.loads(path.read_text().splitlines()[0])
    assert row["cpu_avg10"] == 41.31 and row["cpu_full_avg10"] == 0.0


def test_samples_record_unreadable_cpu_as_null_not_a_crash(tmp_path):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 0.5)   # fake_proc writes no cpu pressure file
    path = tmp_path / "samples.jsonl"
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path)]) == tw.GREEN
    row = json.loads(path.read_text().splitlines()[0])
    assert row["cpu_avg10"] is None and row["cpu_full_avg10"] is None


def test_samples_keep_the_window_peak_while_the_verdict_describes_the_tail(
        tmp_path, monkeypatch, capsys):
    # The initial reading is RED and the spike has cleared by the end of the I/O window: the
    # verdict is judged on that later moment, but the retained row is what host-load-interval
    # judges for a quiet stretch, so it must keep the peak. Storing only the tail would let a
    # RED episode read as a quiet row (review finding on the post-window change).
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    io_file = tmp_path / "pressure" / "io"

    def clear_during_window(seconds):
        io_file.write_text(
            "some avg10=1.50 avg60=1.00 avg300=1.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")

    monkeypatch.setattr(tw.time, "sleep", clear_during_window)
    # A short block-I/O delta: the initial reading is RED for I/O pressure, not for bytes.
    samples = iter([{1: (0, 0, "reader", "7")}, {1: (2 << 20, 0, "reader", "7")}])
    monkeypatch.setattr(tw, "process_io", lambda _proc: next(samples))
    path = tmp_path / "samples.jsonl"
    assert tw.main(["--proc", proc, "--sample", "3", "--samples", str(path)]) == tw.GREEN
    assert "IO PSI some avg10 1.5" in capsys.readouterr().out
    row = json.loads(path.read_text().splitlines()[0])
    assert row["io_avg10"] == 40.0


def test_peak_keeps_the_worst_field_and_never_prefers_unreadable():
    assert tw._peak((24 << 20, (1.0, 0.5), None), (20 << 20, (9.0, 8.0), (3.0, 1.0))) == (
        20 << 20, (9.0, 8.0), (3.0, 1.0))
    assert tw._peak((None, None, None), (24 << 20, (2.0, 1.0), (0.5, 0.1))) == (
        24 << 20, (2.0, 1.0), (0.5, 0.1))


def test_io_holders_leaves_out_a_unit_below_one_megabyte(tmp_path):
    # A quiet unit flushing a log line is not a holder: "0 MB" next to the real unit reads
    # as if it shared the pressure.
    fake_pid(tmp_path, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@a.service")
    fake_pid(tmp_path, 11, 0, start=60, cgroup="/mishe.slice/mishe-wake@b.service")
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 200 << 20, start=50, cgroup="/mishe.slice/mishe-wake@a.service")
    fake_pid(tmp_path, 11, 4 << 10, start=60, cgroup="/mishe.slice/mishe-wake@b.service")
    assert tw.io_holders(str(tmp_path), before, tw.process_io(str(tmp_path))) == (
        "io mishe-wake@a.service 200 MB")


def test_io_holders_tags_a_unit_whose_grep_child_scanned_a_tree(tmp_path):
    # 2026-12-12: a steward wake's site-home greps faulted tens of GB into page
    # cache; the retained holder named only the unit, so the scan could not be
    # told apart from ordinary wake I/O. The tag must name the scanned path.
    argv = ["rtk", "grep", "-rn", "review-go-free-listings", ".mishe-tauftauf/"]
    fake_pid(tmp_path, 10, 0, start=50, command="grep", argv=argv,
             cgroup="/mishe.slice/mishe-wake@steward.service")
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 200 << 20, start=50, command="grep", argv=argv,
             cgroup="/mishe.slice/mishe-wake@steward.service")
    assert tw.io_holders(str(tmp_path), before, tw.process_io(str(tmp_path))) == (
        "io mishe-wake@steward.service 200 MB [grep-scan: .mishe-tauftauf/]")


def test_io_holders_no_grep_tag_for_a_non_scan_reader(tmp_path):
    # Ordinary wake I/O under the same unit must not gain a grep-scan tag.
    argv = ["python3", "-m", "mishe_tauftauf", "wake", "steward"]
    fake_pid(tmp_path, 10, 0, start=50, command="python3", argv=argv,
             cgroup="/mishe.slice/mishe-wake@steward.service")
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 200 << 20, start=50, command="python3", argv=argv,
             cgroup="/mishe.slice/mishe-wake@steward.service")
    assert tw.io_holders(str(tmp_path), before, tw.process_io(str(tmp_path))) == (
        "io mishe-wake@steward.service 200 MB")


def test_scan_target_names_paths_and_defaults_recursive_scans_to_cwd():
    assert tw.scan_target("grep -rn foo -- .mishe-tauftauf/") == ".mishe-tauftauf/"
    assert tw.scan_target("rg foo src/") == "src/"
    assert tw.scan_target("rtk grep -rn muse-ember-1.1-free -- .") == "."
    # A recursive search with no path token walks the process's cwd; treating it
    # as unparseable dropped it from scan attribution (2026-12-20 bare grep gap).
    assert tw.scan_target("grep -rn foo") == "."
    assert tw.scan_target("rtk grep -rni foo") == "."
    assert tw.scan_target("rg foo") == "."
    assert tw.scan_target("grep -rn foo --") == "."
    assert tw.scan_target("grep foo") is None       # non-recursive grep reads stdin
    assert tw.scan_target("python3 -m mishe_tauftauf wake steward") is None


def test_io_holders_names_a_site_home_scan_as_such(tmp_path, monkeypatch):
    # 2026-12-13: a steward wake grepped the whole 36 GB site home through rtk
    # (7.5 GB read from the block layer) and the retained row said only
    # `[grep-scan: .mishe-tauftauf/]`. The path alone did not say it was the
    # directory the search rule forbids, so the tag must.
    home = tmp_path / "site"
    home.mkdir()
    (home / "wakes").mkdir()
    (home / "wakes" / "a.json").write_text("x" * 2048)
    (tmp_path / "proc").mkdir()
    monkeypatch.setenv("MISHE_SEED_HOME", str(home))
    argv = ["grep", "-rln", "engine-routing", "--include=*.json", str(home)]
    fake_pid(tmp_path / "proc", 10, 0, start=50, command="grep", argv=argv,
             cgroup="/mishe.slice/mishe-wake@steward.service")
    before = tw.process_io(str(tmp_path / "proc"))
    fake_pid(tmp_path / "proc", 10, 200 << 20, start=50, command="grep", argv=argv,
             cgroup="/mishe.slice/mishe-wake@steward.service")
    assert tw.io_holders(str(tmp_path / "proc"), before, tw.process_io(str(tmp_path / "proc"))) == (
        f"io mishe-wake@steward.service 200 MB [site-home scan: {home}, 1 files 0.0 MiB]")


def test_scan_breadth_is_bounded_and_says_so(tmp_path, monkeypatch):
    # A whole-site-home measure must never spend the tripwire's own run on the
    # tree it is judging: past the bound the reading is marked `so far`, never
    # passed off as the complete tree.
    tree = tmp_path / "tree"
    tree.mkdir()
    for i in range(5):
        (tree / f"{i}.json").write_text("x")
    clock = iter([0.0] + [0.2] * 3 + [2.0] * 10)
    monkeypatch.setattr(tw.time, "monotonic", lambda: next(clock))
    assert tw.scan_breadth(str(tmp_path), 10, str(tree)) == "5 files 0.0 MiB"
    clock = iter([0.0, 2.0] + [2.0] * 10)
    monkeypatch.setattr(tw.time, "monotonic", lambda: next(clock))
    assert tw.scan_breadth(str(tmp_path), 10, str(tree)).endswith("MiB so far")


def test_scan_breadth_is_none_for_an_unmeasurable_target(tmp_path):
    fake_pid(tmp_path, 10, 0, start=50)
    assert tw.scan_breadth(str(tmp_path), 10, "missing/") is None
    (tmp_path / "a-file").write_text("x")
    assert tw.scan_breadth(str(tmp_path), 10, str(tmp_path / "a-file")) is None
    assert tw.scan_breadth(str(tmp_path), 99, ".") is None


def test_io_holders_keeps_plain_grep_scan_for_a_scan_outside_the_site_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MISHE_SEED_HOME", str(tmp_path / "site"))
    argv = ["grep", "-rn", "foo", "src/"]
    fake_pid(tmp_path, 10, 0, start=50, command="grep", argv=argv)
    before = tw.process_io(str(tmp_path))
    fake_pid(tmp_path, 10, 200 << 20, start=50, command="grep", argv=argv)
    assert tw.io_holders(str(tmp_path), before, tw.process_io(str(tmp_path))) == (
        "io mishe-wake@field-review.service 200 MB [grep-scan: src/]")


def test_scan_is_site_home_resolves_a_relative_target_against_the_scanner_cwd(tmp_path, monkeypatch):
    # The tripwire runs from the site's bin, the scan from its unit's cwd: a
    # relative `.mishe-tauftauf/` means the site home only if the scanner stood there.
    home = tmp_path / "site"
    (tmp_path / "proc").mkdir()
    (tmp_path / "checkout" / ".mishe-tauftauf").mkdir(parents=True)
    monkeypatch.setenv("MISHE_SEED_HOME", str(home))
    fake_pid(tmp_path / "proc", 10, 0, start=50)
    os.symlink(tmp_path / "checkout", tmp_path / "proc" / "10" / "cwd")
    assert not tw.scan_is_site_home(str(tmp_path / "proc"), 10, ".mishe-tauftauf/")
    os.unlink(tmp_path / "proc" / "10" / "cwd")
    os.symlink(home, tmp_path / "proc" / "10" / "cwd")
    assert tw.scan_is_site_home(str(tmp_path / "proc"), 10, ".")
    assert not tw.scan_is_site_home(str(tmp_path / "proc"), 10, "../elsewhere")


def test_scan_is_site_home_catches_a_parent_directory_scan_unless_excluded(tmp_path, monkeypatch):
    # 2026-12-20 13:06Z: `rtk grep -rn VOLUME_MAX .` from the checkout root walked
    # .mishe-tauftauf (35 GB read in 4 min) and the retained row read only
    # `[grep-scan: .]`. A parent target walks the site home unless the command
    # names its directory in an exclude pattern.
    checkout = tmp_path / "checkout"
    home = checkout / ".mishe-tauftauf"
    home.mkdir(parents=True)
    (tmp_path / "proc").mkdir()
    monkeypatch.setenv("MISHE_SEED_HOME", str(home))
    fake_pid(tmp_path / "proc", 10, 0, start=50)
    os.symlink(checkout, tmp_path / "proc" / "10" / "cwd")
    assert tw.scan_is_site_home(str(tmp_path / "proc"), 10, ".")
    assert not tw.scan_is_site_home(
        str(tmp_path / "proc"), 10, ".",
        "grep -rn foo . --exclude-dir=.mishe-tauftauf")
    assert not tw.scan_is_site_home(
        str(tmp_path / "proc"), 10, ".", "rg -n foo . -g '!.mishe-tauftauf'")
    # A positive rg glob is an include filter, not an exclusion: the site home is still walked.
    assert tw.scan_is_site_home(
        str(tmp_path / "proc"), 10, ".", "rg -n foo . -g .mishe-tauftauf")
    assert tw.scan_is_site_home(
        str(tmp_path / "proc"), 10, ".", "rg -n foo . -g '*.py'")
    assert tw.scan_is_site_home(
        str(tmp_path / "proc"), 10, ".",
        "grep -rn foo . --exclude-dir=.git --exclude-dir=releases")


def test_io_holders_tags_a_checkout_root_scan_as_site_home(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    home = checkout / ".mishe-tauftauf"
    (home / "wakes").mkdir(parents=True)
    (home / "wakes" / "a.json").write_text("x")
    (checkout / "src").mkdir()
    (checkout / "src" / "a.py").write_text("x")
    proc = tmp_path / "proc"
    proc.mkdir()
    monkeypatch.setenv("MISHE_SEED_HOME", str(home))
    argv = ["grep", "-rn", "VOLUME_MAX", ".", "--exclude-dir=.git"]
    fake_pid(proc, 10, 0, start=50, command="grep", argv=argv,
             cgroup="/mishe.slice/mishe-wake@speaker.service")
    os.symlink(checkout, proc / "10" / "cwd")
    before = tw.process_io(str(proc))
    fake_pid(proc, 10, 200 << 20, start=50, command="grep", argv=argv,
             cgroup="/mishe.slice/mishe-wake@speaker.service")
    assert tw.io_holders(str(proc), before, tw.process_io(str(proc))) == (
        "io mishe-wake@speaker.service 200 MB [site-home scan: ., 2 files 0.0 MiB]")
    # Same checkout-root scan with no path token at all: `grep -rn PATTERN`
    # searches cwd, so it must still be named a site-home scan, not omitted.
    bare_argv = ["grep", "-rn", "VOLUME_MAX"]
    fake_pid(proc, 10, 0, start=50, command="grep", argv=bare_argv,
             cgroup="/mishe.slice/mishe-wake@speaker.service")
    before = tw.process_io(str(proc))
    fake_pid(proc, 10, 200 << 20, start=50, command="grep", argv=bare_argv,
             cgroup="/mishe.slice/mishe-wake@speaker.service")
    assert tw.io_holders(str(proc), before, tw.process_io(str(proc))) == (
        "io mishe-wake@speaker.service 200 MB [site-home scan: ., 2 files 0.0 MiB]")


def test_scan_is_site_home_is_false_for_a_sibling_prefix_unreadable_cwd_or_unknown_home(tmp_path, monkeypatch):
    # A sibling prefix (`/x/site-old` for `/x/site`) is not inside, and neither
    # an unreadable cwd nor an unset site home may produce a tag by guess.
    home = tmp_path / "site"
    (tmp_path / "proc").mkdir()
    (tmp_path / "site-old").mkdir()
    monkeypatch.setenv("MISHE_SEED_HOME", str(home))
    fake_pid(tmp_path / "proc", 10, 0, start=50)
    os.symlink(str(tmp_path / "site-old"), tmp_path / "proc" / "10" / "cwd")
    assert not tw.scan_is_site_home(str(tmp_path / "proc"), 10, ".")
    os.unlink(tmp_path / "proc" / "10" / "cwd")
    assert not tw.scan_is_site_home(str(tmp_path / "proc"), 10, ".")
    monkeypatch.delenv("MISHE_SEED_HOME")
    monkeypatch.delenv("MISHE_TAUFTAUF_HOME", raising=False)
    assert not tw.scan_is_site_home(str(tmp_path / "proc"), 10, str(home))


def test_samples_drop_rows_older_than_the_keep_window(tmp_path, monkeypatch):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 0.0)
    path = tmp_path / "samples.jsonl"
    stale = json.dumps({"at": 1000.0, "available_kb": 1, "io_avg10": 99.0, "mem_avg10": 99.0})
    torn = '{"at": '
    path.write_text(stale + "\n" + torn + "\n")
    monkeypatch.setattr(tw.time, "time", lambda: 1000.0 + tw.SAMPLES_KEEP_S + 1)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path)]) == tw.GREEN
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["at"] == 1000.0 + tw.SAMPLES_KEEP_S + 1


def test_unwritable_samples_path_does_not_change_the_verdict(tmp_path, capsys):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 0.0)
    blocked = tmp_path / "samples.jsonl"
    blocked.mkdir()  # a directory cannot be replaced by a file
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(blocked)]) == tw.GREEN
    assert "host-load-tripwire: GREEN" in capsys.readouterr().out


def test_unrecorded_pressure_only_red_is_not_debounced(tmp_path, capsys):
    # With no retained history every run looks like a first burst, so if the samples
    # file cannot be written a sustained pressure-only RED would stay GREEN forever.
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    blocked = tmp_path / "samples.jsonl"
    blocked.mkdir()  # a directory cannot be replaced by a file
    for _ in range(2):
        assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(blocked)]) == tw.RED
    assert "host-load-tripwire: RED" in capsys.readouterr().out


def fake_rss(proc, pid, rss_pages, cgroup="/user.slice/mishe.slice/mishe-wake@field-review.service"):
    base = Path(proc) / str(pid)
    base.mkdir(parents=True, exist_ok=True)
    (base / "statm").write_text(f"{rss_pages} {rss_pages} 0 0 0 0 0\n")
    (base / "cgroup").write_text(f"0::/{cgroup}\n")


def test_top_memory_ranks_resident_holders_largest_first(tmp_path):
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    fake_rss(tmp_path, 20, 1000 // page, cgroup="/mishe.slice/a.service")
    fake_rss(tmp_path, 21, 5000 // page, cgroup="/mishe.slice/b.service")
    assert tw.top_memory(str(tmp_path)) == [(5000, 21, "b.service"), (1000, 20, "a.service")]


def test_top_memory_skips_an_unreadable_pid_and_counts_missing_cgroup_as_unknown(tmp_path):
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    fake_rss(tmp_path, 20, 2000 // page)
    (tmp_path / "20" / "cgroup").unlink()
    (tmp_path / "21").mkdir()
    assert tw.top_memory(str(tmp_path)) == [(2000, 20, "?")]


def test_samples_record_memory_holders_only_on_an_elevated_reading(tmp_path):
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    path = tmp_path / "samples.jsonl"
    quiet = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=1.0)
    fake_rss(quiet, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    assert tw.main(["--proc", quiet, "--sample", "0", "--samples", str(path)]) == tw.GREEN
    loud = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=25.0)
    fake_rss(loud, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    assert tw.main(["--proc", loud, "--sample", "0", "--samples", str(path)]) == tw.GREEN  # first burst
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0]["holders"] == ""
    assert rows[1]["holders"] == "mishe-wake@a.service 4 MB charged (1 pid)"


def test_unit_memory_charges_one_row_per_unit_from_its_cgroup(tmp_path):
    # 2026-12-13 12:44Z: one wake unit read as two RSS fragments (1030 + 454 MB)
    # while its cgroup held 1.6 GB against MemoryHigh 1.5 GB.
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    proc, root = tmp_path / "proc", tmp_path / "cgroup"
    fake_rss(proc, 20, 1000 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    fake_rss(proc, 21, 500 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    fake_rss(proc, 22, 200 // page, cgroup="/mishe.slice/mishe-wake@b.service")
    for unit, current in (("mishe-wake@a.service", 3000), ("mishe-wake@b.service", 200)):
        (root / "mishe.slice" / unit).mkdir(parents=True)
        (root / "mishe.slice" / unit / "memory.current").write_text(f"{current * 1024}\n")
    assert tw.unit_memory(str(proc), str(root)) == [(3000 * 1024, "mishe-wake@a.service", 2, None),
                                                    (200 * 1024, "mishe-wake@b.service", 1, None)]


def test_unit_memory_splits_anon_from_cache_charge(tmp_path):
    # 2026-12-14: a tmux scope read "1863 MB (1 pid)" on every elevated sample
    # while its sole pid held 9.6 MB RSS (anon 2 MB, file 1941 MB in
    # memory.stat): the charge is page cache, not resident memory, and the row
    # must not read as a 1.9 GB leak. Ranking stays by charge; anon is split out.
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    proc, root = tmp_path / "proc", tmp_path / "cgroup"
    fake_rss(proc, 30, 10 // page, cgroup="/mishe.slice/tmux-spawn-x.scope")
    fake_rss(proc, 31, 900 // page, cgroup="/mishe.slice/mishe-wake@real.service")
    for unit, current, anon in (("tmux-spawn-x.scope", 1900, 2),
                                ("mishe-wake@real.service", 950, 900)):
        base = root / "mishe.slice" / unit
        base.mkdir(parents=True)
        (base / "memory.current").write_text(f"{current * 1024}\n")
        (base / "memory.stat").write_text(f"anon {anon * 1024}\nfile {(current - anon) * 1024}\n")
    assert tw.unit_memory(str(proc), str(root)) == [
        (1900 * 1024, "tmux-spawn-x.scope", 1, 2 * 1024),
        (950 * 1024, "mishe-wake@real.service", 1, 900 * 1024)]


def test_samples_record_memory_holders_on_memory_only_red_despite_io_movement(tmp_path, monkeypatch):
    # 2026-12-12 16:18Z: memory avg10 64-90 with IO at 1-7. The RED window still
    # sampled I/O, and its holders suppressed the memory attribution, leaving
    # the spike's cause unrecorded. Memory holders must survive io movement.
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 7.0, mem_avg10=64.0)
    fake_pid(proc, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@io-heavy.service")
    fake_rss(proc, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@mem-heavy.service")
    before_io = tw.process_io(proc)
    fake_pid(proc, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@io-heavy.service", write_bytes=200 << 20)
    samples = iter([before_io, tw.process_io(proc)])
    monkeypatch.setattr(tw, "process_io", lambda _proc: next(samples))
    monkeypatch.setattr(tw.time, "sleep", lambda _seconds: None)
    path = tmp_path / "samples.jsonl"
    assert tw.main(["--proc", proc, "--sample", "3", "--samples", str(path)]) == tw.GREEN
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0]["holders"] == "mishe-wake@mem-heavy.service 4 MB charged (1 pid)"


def test_samples_record_both_holders_when_memory_and_io_both_trip(tmp_path, monkeypatch):
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0, mem_avg10=64.0)
    fake_pid(proc, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@io-heavy.service")
    fake_rss(proc, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@mem-heavy.service")
    before_io = tw.process_io(proc)
    fake_pid(proc, 10, 0, start=50, cgroup="/mishe.slice/mishe-wake@io-heavy.service", write_bytes=200 << 20)
    samples = iter([before_io, tw.process_io(proc)])
    monkeypatch.setattr(tw, "process_io", lambda _proc: next(samples))
    monkeypatch.setattr(tw.time, "sleep", lambda _seconds: None)
    path = tmp_path / "samples.jsonl"
    assert tw.main(["--proc", proc, "--sample", "3", "--samples", str(path)]) == tw.GREEN
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0]["holders"] == (
        "mishe-wake@mem-heavy.service 4 MB charged (1 pid); io mishe-wake@io-heavy.service 200 MB")


def fake_slice(root, path, avg10):
    base = Path(root) / path
    base.mkdir(parents=True, exist_ok=True)
    (base / "memory.pressure").write_text(
        f"some avg10={avg10:.2f} avg60=0.00 avg300=0.00 total=1\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    return base


def test_cgroup_pressure_ranks_slices_and_ignores_services(tmp_path):
    # 2026-12-12: host memory PSI 30-90 while mishe-plants.slice read 0 and another
    # plant's capped slice read 50. Only slice cgroups name the stall's holder, because
    # a service cgroup inherits its parent's numbers and would list one stall many times.
    fake_slice(tmp_path, "user.slice/mishe.slice/mishe-plants.slice", 0.0)
    fake_slice(tmp_path, "user.slice/gk.slice/gk-plants.slice", 50.45)
    fake_slice(tmp_path, "user.slice/gk.slice/gk-plants.slice/gk-wake@oracle.service", 50.45)
    assert tw.cgroup_pressure(str(tmp_path)) == [
        (50.45, "user.slice/gk.slice/gk-plants.slice"),
        (0.0, "user.slice/mishe.slice/mishe-plants.slice"),
    ]


def test_cgroup_pressure_skips_an_unreadable_slice(tmp_path):
    fake_slice(tmp_path, "a.slice", 12.0)
    (tmp_path / "b.slice").mkdir()
    assert tw.cgroup_pressure(str(tmp_path)) == [(12.0, "a.slice")]


def test_samples_record_slice_pressure_only_on_a_memory_trip(tmp_path):
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_slice(root, "mishe.slice/mishe-plants.slice", 0.0)
    fake_slice(root, "gk.slice/gk-plants.slice", 50.45)
    quiet = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=1.0)
    fake_rss(quiet, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    assert tw.main(["--proc", quiet, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN
    loud = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=25.0)
    fake_rss(loud, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    assert tw.main(["--proc", loud, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0]["holders"] == ""
    assert rows[1]["holders"] == (
        "mishe-wake@a.service 4 MB charged (1 pid); slices gk.slice/gk-plants.slice 50.45, "
        "mishe.slice/mishe-plants.slice 0")


def test_cgroup_charges_names_charged_leaf_cgroups_above_the_floor_only(tmp_path):
    # 2026-12-13 19:05Z: a unit charged 1.8 GB had no process in the RSS top rows,
    # and a neighbour's slice was the only holder named. A cgroup's memory.current
    # is the sum of its children, so only leaves are rows here.
    for path, current in (("user.slice/mishe-plants.slice/moving-pin.service", 1800),
                          ("user.slice/mishe-plants.slice/mishe-wake@a.service", 1600),
                          ("user.slice/gk-plants.slice/gk-wake@porter.service", 1600)):
        (tmp_path / path).mkdir(parents=True)
        (tmp_path / path / "memory.current").write_text(f"{current * 1024}\n")
    assert tw.cgroup_charges(str(tmp_path), 1600 * 1024) == [(1800 * 1024, "moving-pin.service")]
    assert tw.cgroup_charges(str(tmp_path), 0, limit=2) == [
        (1800 * 1024, "moving-pin.service"), (1600 * 1024, "gk-wake@porter.service")]


def test_samples_name_a_charged_unit_the_rss_rows_miss(tmp_path):
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_slice(root, "mishe.slice/mishe-plants.slice", 0.0)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=25.0)
    fake_rss(proc, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@resident.service")
    hidden = root / "mishe.slice" / "moving-pin.service"
    hidden.mkdir(parents=True)
    (hidden / "memory.current").write_text(f"{3 * 1024**3}\n")
    resident = root / "mishe.slice" / "mishe-wake@resident.service"
    resident.mkdir(parents=True)
    (resident / "memory.current").write_text(f"{4 * 1024 * 1024}\n")
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN
    holders = json.loads(path.read_text().splitlines()[0])["holders"]
    assert "charged above 4 MB: moving-pin.service 3072 MB" in holders


def test_samples_record_swap_and_anon_and_keep_unknown_when_meminfo_lacks_them(tmp_path):
    # 2026-12-13 19:59Z and 20:37Z: two readings fell to 8 GB available and recovered
    # within 90 s. The rows must say whether the host swapped and how much was anon:
    # the memory-samples store later showed one dip at 17.8 GiB anon and the other at
    # 6.7 GiB anon beside 20 GiB charged (Cached+Slab).
    path = tmp_path / "samples.jsonl"
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0)
    with open(Path(proc) / "meminfo", "a") as handle:
        handle.write("SwapTotal:  16777212 kB\nSwapFree:  14680240 kB\nAnonPages:  5300000 kB\n")
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path)]) == tw.GREEN
    row = json.loads(path.read_text().splitlines()[0])
    assert row["swap_used_kb"] == 16777212 - 14680240
    assert row["anon_kb"] == 5300000
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path)]) == tw.GREEN
    (Path(proc) / "meminfo").write_text("MemTotal:  32787668 kB\nMemAvailable:  24576000 kB\n")
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path)]) == tw.GREEN
    last = json.loads(path.read_text().splitlines()[-1])
    assert last["swap_used_kb"] is None and last["anon_kb"] is None

def test_stalling_slice_names_deepest_slice_and_only_at_threshold(tmp_path):
    # 2026-12-14: host PSI 78.69 while gk-plants.slice read 78.63 and ours 0;
    # the printed verdict carried none of it. Parent and child inherit one
    # stall, so the name is the deepest slice carrying the top reading.
    fake_slice(tmp_path, "user.slice/mishe.slice/mishe-plants.slice", 0.0)
    fake_slice(tmp_path, "user.slice/gk.slice/gk-plants.slice", 78.63)
    assert tw.stalling_slice(str(tmp_path)) == "; slice gk-plants.slice memPSI 78.63"
    assert tw.stalling_slice(None) == ""
    quiet = tmp_path / "quiet"
    fake_slice(quiet, "a.slice", 3.0)
    assert tw.stalling_slice(str(quiet)) == ""


def test_main_names_stalling_slice_in_verdict_but_not_samples_duplication(tmp_path, capsys):
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_slice(root, "mishe.slice/mishe-plants.slice", 0.0)
    fake_slice(root, "gk.slice/gk-plants.slice", 50.45)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=25.0)
    fake_rss(proc, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN  # first burst, debounced
    out = capsys.readouterr().out
    assert "; slice gk-plants.slice memPSI 50.45" in out
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert "slices gk.slice/gk-plants.slice 50.45" in rows[0]["holders"]


def test_cgroup_unit_pressure_names_only_hot_leaf_units(tmp_path):
    # 2026-12-14 09:21-09:32Z: host memory PSI 42-57 with 22 GB free while the
    # per-unit sampler showed mishe-wake@discover at PSI 23-85 inside
    # mishe-plants.slice; slice-only samples named only the parent slice.
    # Only leaf units at the limit are returned, largest first.
    fake_slice(tmp_path, "user.slice/mishe.slice/mishe-plants.slice/mishe-wake@discover.service", 74.27)
    fake_slice(tmp_path, "user.slice/mishe.slice/mishe-plants.slice/mishe-wake@quiet.service", 3.0)
    fake_slice(tmp_path, "user.slice/mishe.slice/mishe-plants.slice/tmux-spawn-x.scope", 22.68)
    (tmp_path / "user.slice/mishe.slice/mishe-plants.slice/mishe-wake@parent.service/child.service").mkdir(parents=True)
    assert tw.cgroup_unit_pressure(str(tmp_path)) == [
        (74.27, "mishe-wake@discover.service"),
        (22.68, "tmux-spawn-x.scope"),
    ]


def test_neighbour_only_memory_flips_a_sustained_red_to_green(tmp_path, capsys, monkeypatch):
    # 2026-12-14 13:40-13:54Z: host memory PSI 30-48 for seven samples with
    # 20+ GB available while mishe-plants.slice read 0 and gk-wake@oracle
    # stalled in gk.slice. The second consecutive pressure-only run would
    # RED; the fresh cgroup read proves the stall is not ours, so it GREENs
    # naming the neighbour. The retained row still records the raw reading.
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_slice(root, "mishe.slice/mishe-plants.slice", 0.0)
    fake_slice(root, "gk.slice/gk-plants.slice", 54.6)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=25.0)
    fake_rss(proc, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    _sample_row(path, io_avg10=1.0, mem_avg10=25.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN
    out = capsys.readouterr().out
    assert "GREEN neighbour-memory-only (gk-plants.slice)" in out, out
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[-1]["mem_avg10"] == 25.0


def test_neighbour_only_memory_does_not_flip_when_our_slice_stalls(tmp_path, monkeypatch):
    # The same shape with our slice hot: the stall is ours and both gates
    # stay RED. A neighbour also stalling does not excuse it.
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_slice(root, "mishe.slice/mishe-plants.slice", 40.0)
    fake_slice(root, "gk.slice/gk-plants.slice", 54.6)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=25.0)
    fake_rss(proc, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    _sample_row(path, io_avg10=1.0, mem_avg10=25.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.RED


def test_neighbour_only_memory_does_not_flip_without_our_slice_reading(tmp_path, monkeypatch):
    # No own-slice reading: the quiet-ours half of the proof is missing, so
    # the host verdict stands. Missing attribution never invents room.
    page = os.sysconf("SC_PAGE_SIZE") // 1024
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_slice(root, "gk.slice/gk-plants.slice", 54.6)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0, mem_avg10=25.0)
    fake_rss(proc, 20, 4096 // page, cgroup="/mishe.slice/mishe-wake@a.service")
    _sample_row(path, io_avg10=1.0, mem_avg10=25.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.RED


def fake_io_slice(root, path, avg10):
    base = Path(root) / path
    base.mkdir(parents=True, exist_ok=True)
    (base / "io.pressure").write_text(
        f"some avg10={avg10:.2f} avg60=0.00 avg300=0.00 total=1\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    return base


def test_cgroup_io_pressure_ranks_slices_by_their_own_io(tmp_path):
    # 2026-12-14 19:15Z: host IO PSI 32 with 22 GB free. The memory split said
    # nothing about IO, so each slice's own io.pressure is what names the holder.
    fake_io_slice(tmp_path, "mishe.slice/mishe-plants.slice", 1.0)
    fake_io_slice(tmp_path, "gk.slice/gk-plants.slice", 26.5)
    (tmp_path / "quiet.slice").mkdir()
    (tmp_path / "quiet.slice" / "io.pressure").write_text("some avg10=0.00 total=0\n")
    assert tw.cgroup_io_pressure(str(tmp_path)) == [
        (26.5, "gk.slice/gk-plants.slice"), (1.0, "mishe.slice/mishe-plants.slice"),
        (0.0, "quiet.slice")]


def test_cgroup_io_pressure_skips_an_unreadable_slice(tmp_path):
    fake_io_slice(tmp_path, "a.slice", 12.0)
    (tmp_path / "b.slice").mkdir()
    assert tw.cgroup_io_pressure(str(tmp_path)) == [(12.0, "a.slice")]


def test_neighbour_only_io_flips_an_io_only_red(tmp_path, capsys):
    # Our slice quiet at IO 1 while gk's slice holds IO 30: the host IO reading is
    # a neighbour's stall, and the verdict names it instead of REDing our gate.
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_io_slice(root, "mishe.slice/mishe-plants.slice", 1.0)
    fake_io_slice(root, "gk.slice/gk-plants.slice", 30.0)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 20.0, mem_avg10=0.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN
    assert "GREEN neighbour-io-only (gk-plants.slice)" in capsys.readouterr().out


def test_neighbour_only_io_does_not_flip_when_our_slice_holds_the_io(tmp_path, capsys):
    # Our own slice at the IO limit: the stall is ours, so the RED stands even
    # while a neighbour is also busy. A neighbour's share does not excuse it.
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_io_slice(root, "mishe.slice/mishe-plants.slice", 18.0)
    fake_io_slice(root, "gk.slice/gk-plants.slice", 30.0)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 20.0, mem_avg10=0.0)
    _sample_row(path, io_avg10=20.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.RED
    assert "neighbour-io-only" not in capsys.readouterr().out


def test_neighbour_only_io_does_not_flip_without_our_slice_reading(tmp_path, capsys):
    # No own-slice IO reading: the quiet-ours half of the proof is missing.
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_io_slice(root, "gk.slice/gk-plants.slice", 30.0)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 20.0, mem_avg10=0.0)
    _sample_row(path, io_avg10=20.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.RED
    assert "neighbour-io-only" not in capsys.readouterr().out


def test_neighbour_only_io_does_not_flip_on_a_neighbour_exactly_at_the_limit(tmp_path, capsys):
    # IO is judged with a strict comparison (the host reading at 15 is not hot),
    # so a neighbour slice reading exactly 15.0 is not proof of its stall. A
    # prior run keeps the pressure-only RED from being softened as a burst.
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_io_slice(root, "mishe.slice/mishe-plants.slice", 1.0)
    fake_io_slice(root, "gk.slice/gk-plants.slice", 15.0)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 20.0, mem_avg10=0.0)
    _sample_row(path, io_avg10=20.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.RED
    out = capsys.readouterr().out
    assert "neighbour-io-only" not in out and "GREEN burst" not in out, out


def test_an_io_trip_records_the_slice_split(tmp_path):
    # An IO-only trip must retain the slice split too, or the interval gate can
    # never tell whose IO it was after the fact.
    path = tmp_path / "samples.jsonl"
    root = tmp_path / "cgroup"
    fake_io_slice(root, "mishe.slice/mishe-plants.slice", 1.0)
    fake_io_slice(root, "gk.slice/gk-plants.slice", 30.0)
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 20.0, mem_avg10=0.0)
    assert tw.main(["--proc", proc, "--sample", "0", "--samples", str(path),
                    "--cgroup-root", str(root)]) == tw.GREEN
    row = json.loads(path.read_text().splitlines()[-1])
    assert "slices " in row["holders"] and "gk.slice/gk-plants.slice 30" in row["holders"]
    assert "slices-io " in row["holders"] and "mishe.slice/mishe-plants.slice 1" in row["holders"]

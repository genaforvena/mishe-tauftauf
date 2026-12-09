"""root-fs-band: a rising sub-threshold band goes RED; a flat or missing band never does."""
from __future__ import annotations

import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("root_fs_band", Path(__file__).parent.parent / "checks" / "root-fs-band.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)
stall = mod.stall

NOW = 100_000.0
W = stall.RATE_WINDOW_S


def slow(at, total=1.5):
    return {"dir": "root", "at": at, "event": "slow", "total": total}


def minute(at=NOW - 1):
    return {"dir": "root", "at": at, "event": "minute", "total": 0.0}


def probes_in_window(i, n):
    """n distinct probe-seconds in 30-min window i (0 = most recent).

    Spaced wider than RATE_CLUSTER_S: probes a second apart are one probe-second.
    """
    base = NOW - W * i - 1
    return [slow(base - 10 * k) for k in range(n)]


def baseline_quiet():
    # 12 prior windows with 1 probe-second each, so the 6 h median is 1.
    out = []
    for i in range(1, stall.RATE_BASELINE_WINDOWS + 1):
        out += probes_in_window(i, 1)
    return out


def test_no_probes_in_the_last_hour_is_not_rising():
    code, lines = mod.evaluate([minute()], NOW)
    assert code == 0 and "not rising" in lines[0] and "worst" not in lines[0]


def test_red_line_dates_the_worst_and_the_newest_probe_separately():
    recent = [slow(NOW - 360 - 10 * k, total=1.5) for k in range(5)]
    records = [minute()] + baseline_quiet() + recent + [slow(NOW - 400, total=2.75)]
    code, lines = mod.evaluate(records, NOW)
    assert code == 2
    assert "worst 2.75s (7 min ago)" in lines[0]
    assert "most recent 6 min ago" in lines[0]


def test_old_worst_is_not_reported_as_a_fresh_stall():
    # 2026-11-30: a 5.61 s stall 24 min old sat in the window while 2.4/2.8 s probes
    # kept arriving. The detail used to read "worst 5.61s, most recent 2 min ago",
    # which made the old stall look fresh.
    recent = [slow(NOW - 120 - 10 * k, total=2.8) for k in range(5)]
    records = [minute()] + baseline_quiet() + recent + [slow(NOW - 1500, total=5.61)]
    code, lines = mod.evaluate(records, NOW)
    assert code == 2
    assert "worst 5.61s (25 min ago)" in lines[0]
    assert "most recent 2 min ago" in lines[0]


def test_rise_to_twelve_against_flat_median_is_red():
    records = [minute()] + baseline_quiet() + probes_in_window(0, 12)
    code, lines = mod.evaluate(records, NOW)
    assert code == 2 and "rising" in lines[0] and "12" in lines[0]


def test_five_against_median_one_is_red_at_the_floor():
    records = [minute()] + baseline_quiet() + probes_in_window(0, 5)
    assert mod.evaluate(records, NOW)[0] == 2


def test_four_is_below_the_floor_and_not_rising():
    records = [minute()] + baseline_quiet() + probes_in_window(0, 4)
    assert mod.evaluate(records, NOW)[0] == 0

def test_sub_one_second_probes_do_not_make_the_band_rise():
    # The probe logs SLOW from 0.3 s; only >= 1 s belongs to this detector's rate.
    recent = [slow(NOW - 1 - k, total=0.5) for k in range(12)]
    baseline = [slow(NOW - W * i - 1, total=0.5)
                for i in range(1, stall.RATE_BASELINE_WINDOWS + 1)]
    code, lines = mod.evaluate([minute()] + baseline + recent, NOW)
    assert code == 0 and "not rising" in lines[0]
    assert "worst" not in lines[0]


def test_one_second_is_inside_the_rate_population():
    recent = [slow(NOW - 360 - 10 * k, total=1.0) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2 and "rising" in lines[0] and "worst 1.00s" in lines[0]


def test_probes_within_one_cluster_are_one_probe_second():
    # 2026-12-07: two probe processes saw one cliff 40 ms apart, and the shared log
    # held 55 such pairs, so a single stall counted twice toward the rate.
    recent = [slow(NOW - 300 - 0.04 * k, total=1.1) for k in range(5)]
    records = [minute()] + baseline_quiet() + recent
    code, lines = mod.evaluate(records, NOW)
    assert code == 0 and "probes >= 1 s: 1 in the last 30 min" in lines[0]


def test_probes_one_second_apart_are_distinct_probe_seconds():
    # Review of cf86f3fa: a 1.5 s cluster window merged 1.0-1.49 s neighbours, so sustained
    # 1 s slowness counted at about half its rate. Five slow probes 1 s apart are five seconds.
    recent = [slow(NOW - 300 - 1.0 * k, total=1.1) for k in range(5)]
    records = [minute()] + baseline_quiet() + recent
    code, lines = mod.evaluate(records, NOW)
    assert "probes >= 1 s: 5 in the last 30 min" in lines[0]


def test_red_line_says_how_many_episodes_make_the_count():
    # 2026-12-08 02:29Z: 12 probe-seconds against a median of 1 read as a broad rise, but the
    # line could not show whether it was 12 separate bursts or one long cliff. It was 12
    # episodes; naming that keeps a sustained single-inode stall distinguishable.
    recent = [slow(NOW - 1 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "5 episode(s), longest 1 probe-second(s)" in lines[0]


def test_red_line_names_swap_out_across_the_band_with_its_share_of_swap_in():
    # 2026-12-08 04:0xZ: swap-out ran 115 MiB in the hour (8.3 pages/s) while 62 MiB came back
    # in, and around each 1 s+ probe the swap-out in +/-30 s was 0 MiB. (An earlier note said
    # 702 MiB; that read KiB as MiB.) Paging is a possible driver of the band, not a measured
    # one, so the line carries the counters and a reader can tell pressure from a dirty inode.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [{"event": "swap", "at": NOW - W - 10, "pswpin": 1000, "pswpout": 5000},
             {"event": "swap", "at": NOW - 5, "pswpin": 1384, "pswpout": 6484}]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert code == 2
    assert "swap across band: 1484 pages out, 384 in over 1805s" in lines[0]


def test_red_line_names_plant_slice_reclaim_across_the_band():
    # 2026-12-09 21:52Z: the band rose with mem_psi ~26-33 on every slow probe while the plant
    # slice's memory.high counter did not move (memory.current 11.5 of 16 GiB). The line must
    # carry that delta so a reader can tell our own throttle from host pressure; the probe's
    # leaf counter (mem_high) is a different cgroup and must not be used.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    recent[-1]["slice_mem_high"] = 6934228
    recent[-1]["mem_high"] = 900
    bracketed = [{"event": "slow", "at": NOW - W - 10, "slice_mem_high": 6934226}]
    recent[-1]["at"] = NOW - 5
    code, lines = mod.evaluate([minute()] + baseline_quiet() + bracketed + recent, NOW)
    assert code == 2
    assert "slice subtree memory.high events: 2 over" in lines[0]


def test_reclaim_is_unmeasured_without_a_bracketing_sample():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    for r in recent:
        r["slice_mem_high"] = 10
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "slice memory.high events: unmeasured (no bracketing samples)" in lines[0]


def test_reclaim_counter_reset_is_unmeasured_not_negative():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    recent[-1]["slice_mem_high"] = 5
    bracketed = [{"event": "slow", "at": NOW - W - 10, "slice_mem_high": 40}]
    recent[-1]["at"] = NOW - 5
    code, lines = mod.evaluate([minute()] + baseline_quiet() + bracketed + recent, NOW)
    assert "slice memory.high events: unmeasured (counter reset)" in lines[0]


def test_red_line_names_probe_pressure_medians():
    # 2026-12-09: the band's cause was being read from the slice reclaim counter alone, but
    # over 6 h the worst probe was io-dominated (mem 7.9, io 54.1) while the median was
    # mem 21.6, io 18.5. The line must carry both medians so one cause is not assumed.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    for r, (m, io) in zip(recent, [(10, 50), (20, 20), (30, 10), (22, 18), (25, 19)]):
        r["psi_mem"], r["psi_io"] = m, io
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "probe pressure median (host PSI avg10): memory 22.0, io 19.0" in lines[0]


def test_probe_pressure_is_unmeasured_without_readings():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "probe pressure: unmeasured (no probe carried a reading)" in lines[0]


def test_stale_log_is_undecidable_not_ok():
    records = [{"dir": "root", "at": NOW - 3600, "event": "minute", "total": 0.0}]
    assert mod.evaluate(records, NOW)[0] == 3


def test_no_root_records_is_undecidable():
    assert mod.evaluate([{"dir": "var-tmp", "at": NOW - 1, "event": "minute"}], NOW)[0] == 3


def slice_leaf(root, name, high, current, local, procs="1234\n"):
    leaf = root / name
    leaf.mkdir(parents=True)
    (leaf / "memory.high").write_text(str(high), encoding="utf-8")
    (leaf / "memory.current").write_text(str(current), encoding="utf-8")
    (leaf / "memory.events.local").write_text(f"low 0\nhigh {local}\nmax 0\n", encoding="utf-8")
    (leaf / "cgroup.procs").write_text(procs, encoding="utf-8")
    return leaf


def test_throttled_units_names_the_leaf_at_its_high_and_skips_idle_ones(tmp_path):
    # 2026-12-09 22:36Z: mishe-wake@system1.service sat at 1.61 GB of its 1.5 GiB high with
    # local high 5892 and climbing while every other leaf read 0. The slice's hierarchical
    # counter names no owner, so the line must name the leaf itself.
    slice_dir = tmp_path / "mishe-plants.slice"
    slice_leaf(slice_dir, "mishe-wake@system1.service", 1610612736, 1610625024, 5892)
    slice_leaf(slice_dir, "mishe-audio-listener.service", 1073741824, 98_000_000, 0)
    detail = mod.throttled_units_detail(slice_dir)
    assert "mishe-wake@system1.service at 1536MiB of 1536MiB high (local high 5892)" in detail
    assert "audio-listener" not in detail


def test_a_dead_oneshot_leaf_still_holding_memory_is_not_named(tmp_path):
    # 22:38Z: a finished wake's cgroup stayed behind at 1.61 GB until systemd removed it.
    slice_dir = tmp_path / "mishe-plants.slice"
    slice_leaf(slice_dir, "mishe-wake@system1.service", 1610612736, 1610625024, 5892, procs="")
    assert "none at 50% of high" in mod.throttled_units_detail(slice_dir)


def test_a_leaf_under_half_its_high_is_not_named(tmp_path):
    slice_dir = tmp_path / "mishe-plants.slice"
    slice_leaf(slice_dir, "mishe-wake@health.service", 1610612736, 700_000_000, 3)
    assert "none at 50% of high" in mod.throttled_units_detail(slice_dir)


def test_an_unreadable_slice_is_unmeasured_not_no_throttle(tmp_path):
    assert "unmeasured" in mod.throttled_units_detail(tmp_path / "missing")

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
    assert "5 episode(s) (5 in the last 10 min), longest 1 probe-second(s)" in lines[0]


def test_red_line_separates_a_live_rise_from_an_old_count_still_in_the_window():
    # 2026-12-14 05:11Z: "24 in the last 30 min ... most recent 23 min ago; 24 episode(s)"
    # turned observer-checks RED, but the retained log held 30 root probe-seconds in the
    # 30-60 min window and 0 in the last 30: the count was one 37-minute-old burst, and the
    # next run 11 min later read 0. The live share lets a reader see that shape.
    # 2026-12-14 22:13Z replay: 51% of rising minutes had their newest probe >10 min old,
    # so the verdict now requires a live probe; the stale count reads GREEN with its
    # count and live share still on the line.
    old = [slow(NOW - 22 * 60 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + old, NOW)
    assert code == 0
    assert "was rising but is no longer live" in lines[0]
    assert "5 episode(s) (0 in the last 10 min)" in lines[0]


def test_red_line_says_whether_a_full_stall_is_in_the_same_window():
    # 2026-12-10: replaying 46.8 h of /dev/shm/dual-probe.jsonl, only 2 of 12 stall episodes
    # were preceded by a band fire while 31 of 52 fires sat in the 30 min after one. A rising
    # count alone reads mostly as a broad rise or recovery, so the line must say whether a
    # full 5 s stall is in the same window: then a reader can tell lead from coexistence.
    with_full = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(4)] + [slow(NOW - 30, total=6.2)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + with_full, NOW)
    assert code == 2
    assert "includes 1 probe(s) >= 5 s" in lines[0]


def test_red_line_says_when_no_full_stall_is_in_the_window():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "no probe >= 5 s in the window" in lines[0]


def test_red_line_says_how_long_after_a_cliff_the_rise_is():
    # 2026-12-10 19:10Z: the band was RED with no full stall in 30 min, 84 min after the
    # 15:31-15:57Z sustained cliff. Without this the line reads the same as a fresh rise.
    recent = [slow(NOW - 10 - 10 * k, total=1.5) for k in range(5)]
    cliff = [slow(NOW - 94 * 60, total=10.0)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + cliff, NOW)
    assert code == 2
    assert "newest sub-threshold probe 94 min after the last full stall" in lines[0]


def test_red_line_says_when_the_full_stall_is_in_the_same_window_as_the_rise():
    recent = [slow(NOW - 10 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + [slow(NOW - 50, total=6.2)], NOW)
    assert code == 2
    assert "newest sub-threshold probe 1 min after the last full stall (within the same window)" in lines[0]


def test_red_line_says_when_a_full_stall_followed_the_newest_sub_threshold_probe():
    # Lead case: the band rose at 15:28Z and the 10 s cliff began at 15:29Z.
    recent = [slow(NOW - 270 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + [slow(NOW - 60, total=10.0)], NOW)
    assert code == 2
    assert "a full stall 4 min after the newest sub-threshold probe" in lines[0]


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


def _swap(at, **counters):
    return dict({"event": "swap", "at": at, "pswpin": 1000, "pswpout": 5000}, **counters)


def test_reclaim_across_the_band_names_direct_and_kswapd_and_refaults():
    # 2026-12-11: swap-in alone did not explain the stalls, so the kernel's reclaim
    # counters are read from the same swap sample: direct reclaim blocks, refaults thrash.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10, pgscan_direct=100, pgsteal_direct=80, pgscan_kswapd=900,
                   pgsteal_kswapd=700, workingset_refault_anon=5, workingset_refault_file=6,
                   pgmajfault=7),
             _swap(NOW - 5, pgscan_direct=160, pgsteal_direct=120, pgscan_kswapd=1100,
                   pgsteal_kswapd=860, workingset_refault_anon=15, workingset_refault_file=26,
                   pgmajfault=19)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert code == 2
    assert ("reclaim across 1805s (pages): direct scan 60, direct steal 40, kswapd scan 200, "
            "kswapd steal 160, refault anon 10, refault file 20, major faults 12") in lines[0]


def test_reclaim_missing_counter_is_unknown_not_zero():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10, pgscan_direct=100), _swap(NOW - 5, pgscan_direct=130)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert "reclaim across 1805s (pages): direct scan 30" in lines[0]
    assert "6 counter(s) unknown" in lines[0]


def test_reclaim_without_vmstat_counters_says_the_samples_carry_none():
    # Older probe rows have only pswpin/pswpout: that is a writer gap, not a quiet host.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10), _swap(NOW - 5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert "reclaim across band: unmeasured (samples carry no vmstat counters)" in lines[0]


def test_reclaim_without_a_bracketing_sample_is_unmeasured():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert "reclaim across band: unmeasured (no bracketing samples)" in lines[0]


def test_reclaim_vmstat_counter_reset_is_unmeasured_not_negative():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10, pgscan_direct=500), _swap(NOW - 5, pgscan_direct=100)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert "reclaim across band: unmeasured (counter reset)" in lines[0]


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



def test_reclaim_uses_a_sample_a_few_minutes_outside_the_window_and_prints_the_span():
    # 2026-12-11: over 72 h of retained log the 20 s swap bracket bracketed 1% of windows,
    # so the reclaim delta was almost never printed. A sample up to RECLAIM_BRACKET_S
    # outside the window now brackets it, and the span says how far apart the two are.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    for r in recent:
        r["slice_mem_high"] = 1010
    older = dict(slow(NOW - W - 200, total=0.4), slice_mem_high=1000)
    code, lines = mod.evaluate([minute()] + baseline_quiet() + [older] + recent, NOW)
    assert code == 2
    # newest sample at NOW-60, the bracketing one at NOW-W-200: span 1940 s.
    assert "slice subtree memory.high events: 10 over 1940s" in lines[0]


def test_no_probe_carrying_the_slice_counter_is_named_apart_from_no_bracketing_sample():
    # 2026-12-11: every unmeasured reason read "no bracketing samples", which points at the
    # sample timing even when the probe writer records no slice counter at all. The two
    # cases need different investigation, so the line names which one it is.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "slice memory.high events: unmeasured (probes carry no slice counter)" in lines[0]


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


def test_a_leaf_near_its_high_names_its_headroom(tmp_path):
    # 2026-12-09 23:26Z: mishe-wake@health.service read 1524MiB of 1536MiB (99%) with local
    # high 15194 -- throttled continuously -- while the 50% clause only said it was "at 1524
    # of 1536". The remaining headroom is what a reader needs to judge the risk.
    slice_dir = tmp_path / "mishe-plants.slice"
    slice_leaf(slice_dir, "mishe-wake@health.service", 1610612736, 1598029824, 15194)
    detail = mod.throttled_units_detail(slice_dir)
    assert "near high: mishe-wake@health.service 1524MiB of 1536MiB (99%, local high 15194, headroom 12MiB)" in detail


def test_a_leaf_near_its_high_says_anon_and_file(tmp_path):
    # 2026-12-11 02:41Z: mishe-wake@pub.service at 1536MiB of 1536MiB high, local high
    # climbing ~170/s, with memory.stat anon 481MiB and file 1083MiB: pinned by page
    # cache, not by its working set. The line must say which, because only the anon case
    # argues for a bigger cap.
    slice_dir = tmp_path / "mishe-plants.slice"
    leaf = slice_leaf(slice_dir, "mishe-wake@pub.service", 1610612736, 1610436608, 11643)
    (leaf / "memory.stat").write_text("anon 504800000\nfile 1105596608\n", encoding="utf-8")
    detail = mod.throttled_units_detail(slice_dir)
    assert "headroom 0MiB, anon 481MiB + file 1054MiB)" in detail


def test_a_near_leaf_without_memory_stat_names_no_split(tmp_path):
    # An unreadable memory.stat is missing evidence, not zero bytes.
    slice_dir = tmp_path / "mishe-plants.slice"
    slice_leaf(slice_dir, "mishe-wake@health.service", 1610612736, 1598029824, 15194)
    detail = mod.throttled_units_detail(slice_dir)
    assert "headroom 12MiB)" in detail
    assert "anon" not in detail


def test_a_leaf_near_but_unthrottled_is_not_named_as_near(tmp_path):
    # At 80% of high with local high 0 nothing was reclaimed: large is not about to be throttled.
    slice_dir = tmp_path / "mishe-plants.slice"
    slice_leaf(slice_dir, "mishe-wake@pub.service", 1610612736, 1300000000, 0)
    assert "near high" not in mod.throttled_units_detail(slice_dir)


def test_an_unreadable_slice_is_unmeasured_not_no_throttle(tmp_path):
    assert "unmeasured" in mod.throttled_units_detail(tmp_path / "missing")


def slice_swap(root, current, cap):
    slice_dir = root / "mishe-plants.slice"
    slice_dir.mkdir(parents=True, exist_ok=True)
    (slice_dir / "memory.swap.max").write_text(f"{cap}\n", encoding="utf-8")
    (slice_dir / "memory.swap.current").write_text(f"{current}\n", encoding="utf-8")
    return slice_dir


def test_a_slice_at_its_swap_cap_is_named(tmp_path):
    # 2026-12-13 08:15Z: memory.swap.current 237989888 of memory.swap.max 268435456 under
    # the host drop-in's MemorySwapMax=256M, while every live wake leaf's swap.max read max
    # and steward sat at 1532MiB of its 1536MiB high. Swap is exhausted for the subtree and
    # no leaf row can show it.
    detail = mod.slice_swap_detail(slice_swap(tmp_path, 237_989_888, 268_435_456))
    assert "slice swap cap: 227MiB of 256MiB used (89%)" in detail


def test_a_slice_with_swap_left_says_nothing(tmp_path):
    assert mod.slice_swap_detail(slice_swap(tmp_path, 10_000_000, 268_435_456)) == ""


def test_an_unlimited_slice_swap_cap_says_nothing(tmp_path):
    # memory.swap.max reads "max" when the host sets no cap: unmeasured is not 0% used.
    slice_dir = slice_swap(tmp_path, 10_000_000, 268_435_456)
    (slice_dir / "memory.swap.max").write_text("max\n", encoding="utf-8")
    assert mod.slice_swap_detail(slice_dir) == ""


def test_an_unreadable_swap_cap_says_nothing(tmp_path):
    assert mod.slice_swap_detail(tmp_path / "missing") == ""


def slice_holder(slice_dir, name, swap):
    leaf = slice_dir / name
    leaf.mkdir(parents=True, exist_ok=True)
    (leaf / "memory.swap.current").write_text(f"{swap}\n", encoding="utf-8")
    return leaf


def test_a_spent_swap_cap_names_its_largest_holders(tmp_path):
    # 2026-12-13 08:40Z: 224MiB of 256MiB held while the band was quiet; the hierarchical
    # slice counter names no owner, so the clause names the leaves that hold it.
    slice_dir = slice_swap(tmp_path, 234_905_600, 268_435_456)
    slice_holder(slice_dir, "mishe-audio-listener.service", 72_413_184)
    slice_holder(slice_dir, "mishe-plants-android.slice", 32_567_296)
    slice_holder(slice_dir, "tmux-spawn-a.scope", 5_517_312)
    slice_holder(slice_dir, "mishe-idle.service", 0)
    detail = mod.slice_swap_detail(slice_dir)
    assert "224MiB of 256MiB used (88%; top holders: mishe-audio-listener.service 69MiB, " \
           "mishe-plants-android.slice 31MiB, tmux-spawn-a.scope 5MiB)" in detail
    assert "mishe-idle.service" not in detail


def test_a_spent_cap_with_no_readable_holder_names_no_holders(tmp_path):
    # An unreadable child is unmeasured, not a zero-swap holder: the clause keeps the cap
    # reading and says nothing about holders rather than claiming none.
    detail = mod.slice_swap_detail(slice_swap(tmp_path, 234_905_600, 268_435_456))
    assert "88%" in detail and "top holders" not in detail


def sibling(root, name, anon, file=0, swap=0, high=0, current=None, leaf=None, leaf_anon=0):
    """A slice cgroup directory with the files ``sibling_pressure`` reads."""
    d = root / name
    d.mkdir(parents=True)
    (d / "memory.stat").write_text(f"anon {anon}\nfile {file}\n", encoding="utf-8")
    (d / "memory.swap.current").write_text(f"{swap}\n", encoding="utf-8")
    (d / "memory.events").write_text(f"low 0\nhigh {high}\nmax 0\n", encoding="utf-8")
    (d / "memory.current").write_text(f"{current if current is not None else anon + file}\n", encoding="utf-8")
    if leaf:
        l = d / leaf
        l.mkdir()
        (l / "memory.stat").write_text(f"anon {leaf_anon}\nfile 0\n", encoding="utf-8")
        (l / "cgroup.procs").write_text("1234\n", encoding="utf-8")
    return d


def test_sibling_pressure_ranks_by_anon_plus_swap_not_current(tmp_path):
    # 2026-12-09 23:16Z: mishe.slice held 14.06 GiB current but 9.67 of it was clean file cache,
    # while tgft.slice held 2.76 GiB anon. Ranking by current would blame ours for pressure it
    # does not cause; anon plus swap is the bytes that force reclaim.
    slice_ = sibling(tmp_path, "mishe.slice", anon=2_680_000_000, file=9_400_000_000)
    sibling(tmp_path, "tgft.slice", anon=2_960_000_000, file=2_400_000_000, swap=200_000_000)
    rows = mod.sibling_pressure(tmp_path)
    assert [r["slice"] for r in rows] == ["tgft.slice", "mishe.slice"]
    assert rows[1]["current"] > rows[0]["current"]
    assert slice_.name == "mishe.slice"


def test_top_sibling_pressure_names_the_leader_with_its_biggest_unit(tmp_path):
    root = tmp_path / "user@1000.service"
    sibling(root, "mishe.slice", anon=1, leaf="mishe-plants.slice", leaf_anon=10)
    sibling(root, "tgft.slice", anon=5_000_000_000, leaf="tgft-train.slice", leaf_anon=4_000_000_000)
    sibling(root, "app.slice", anon=100, leaf="magnitude-server.service", leaf_anon=50)
    detail = mod.top_sibling_pressure_detail(root, [], NOW)
    assert "tgft.slice 4.7GiB anon" in detail
    assert "top tgft-train.slice 3.7GiB anon" in detail
    assert "top magnitude-server.service 0.0GiB anon" in detail
    assert "mishe.slice" in detail  # ours is named too, not only the neighbours


def test_sibling_pressure_skips_an_unreadable_slice_rather_than_counting_zero(tmp_path):
    root = tmp_path / "user@1000.service"
    sibling(root, "mishe.slice", anon=1)
    (root / "broken.slice").mkdir()
    (root / "broken.slice" / "memory.current").write_text("123\n", encoding="utf-8")
    rows = mod.sibling_pressure(root)
    assert [r["slice"] for r in rows] == ["mishe.slice"]


def test_top_sibling_pressure_is_unmeasured_without_a_readable_tree(tmp_path):
    assert "unmeasured" in mod.top_sibling_pressure_detail(tmp_path / "missing", [], NOW)


def test_reclaim_rate_is_median_and_peak_of_consecutive_samples():
    recent = [{"event": "slow", "at": NOW - 100, "slice_mem_high": 1000},
              {"event": "slow", "at": NOW - 90, "slice_mem_high": 1500},
              {"event": "slow", "at": NOW - 80, "slice_mem_high": 2500}]
    # (50 + 100) / 2 = 75: the median of the two pair rates, not the second pair.
    assert mod.reclaim_rates(recent, NOW) == {"median": 75.0, "max": 100.0}


def test_reclaim_rate_skips_a_pair_too_far_apart_or_reset():
    # A 20 min gap and a counter reset must not become a rate: the first averages a burst
    # to nothing, the second is negative.
    far = [{"event": "slow", "at": NOW - 1200, "slice_mem_high": 0},
           {"event": "slow", "at": NOW - 10, "slice_mem_high": 9000}]
    reset = [{"event": "slow", "at": NOW - 100, "slice_mem_high": 5000},
             {"event": "slow", "at": NOW - 90, "slice_mem_high": 10}]
    assert mod.reclaim_rates(far, NOW) == {}
    assert mod.reclaim_rates(reset, NOW) == {}


def test_red_line_names_the_root_writers_across_the_probes():
    # 2026-12-11 03:2xZ: all 12 probe-seconds of the episode named pub as the top root
    # writer, so the band's count alone could not say whether a plant unit or a
    # neighbour was writing.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    for r, (unit, b) in zip(recent, [("mishe-wake@pub.service", 20e6), ("mishe-wake@pub.service", 10e6),
                                    ("mishe-wake@field-review.service", 5e6),
                                    ("mishe-wake@pub.service", 1e6),
                                    ("mishe-wake@pub.service", 1e6)]):
        r["root_write_top"] = [[unit, b], ["mishe-producer-readings.service", 1e5]]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert ("root writers across probes: mishe-wake@pub.service 32.0MB, "
            "mishe-wake@field-review.service 5.0MB, mishe-producer-readings.service 0.5MB") in lines[0]


def test_red_line_names_the_writers_working_directory():
    # The rise rule needs at least 5 probes >= 1 s (RISE_MIN_COUNT); five is the floor.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    for r in recent:
        r["root_write_top"] = [["mishe-wake@rust-plan.service", 100e6]]
        r["root_write_cwds"] = [["/tmp/rp-h4", 90e6]]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "root writers across probes: mishe-wake@rust-plan.service 500.0MB; writers' cwd /tmp/rp-h4 450.0MB" in lines[0]

def test_band_writer_detail_carries_the_top_writers_minute_write_baseline():
    # 2026-12-13 07:37Z: rust-plan led the band writers at 535 MB across probes;
    # without its minute baseline the total reads as exceptional on its own.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    for r in recent:
        r["root_write_top"] = [["mishe-wake@rust-plan.service", 10e6]]
    minutes = [{"dir": "root", "at": NOW - 120 - 60 * i, "event": "minute", "total": 0.0,
                "root_write_baseline": [["mishe-wake@rust-plan.service", rate * 60_000_000]],
                "root_write_window_s": 60.0}
               for i, rate in enumerate([0.5, 0.7, 0.9])]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + minutes + recent, NOW)
    assert code == 2
    assert ("mishe-wake@rust-plan.service minute-write baseline (prior 2 h, n=3): "
            "median 0.70 MB/s, max 0.90") in lines[0]


def test_root_writers_say_how_many_probes_carried_the_attribution():
    # The field was added to the probe later, so a window can mix rows with and without
    # it: the count keeps a partial reading from being read as the whole window.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    recent[0]["root_write_top"] = [["mishe-wake@pub.service", 4e6]]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "root writers across probes: mishe-wake@pub.service 4.0MB (from 1 of 5 probes)" in lines[0]


def test_root_writers_are_unmeasured_without_any_attribution():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent, NOW)
    assert code == 2
    assert "root writers: unmeasured (no probe carried a write attribution)" in lines[0]


def test_reclaim_bracket_without_counters_is_missing_baseline_not_reset():
    # 2026-12-11: the probe gained vmstat counters mid-window; the old bracketing row has
    # none, so the reading is a missing baseline, not a kernel counter going backwards.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10), _swap(NOW - 5, pgscan_direct=100)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert "reclaim across band: unmeasured (no vmstat baseline in the bracketing sample)" in lines[0]
    assert "counter reset" not in lines[0]


def test_reclaim_ignores_counter_less_rows_from_another_writer():
    # 2026-12-12: another plant's probe on this host logs counter-less swap rows every 10 s,
    # interleaved with ours. The newest row in the window was often one of those, so a real
    # reclaim total printed as "counter reset" on most runs. The bracket is the newest row
    # that carries the counters.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10, pgscan_direct=100, pgmajfault=7),
             _swap(NOW - 5, pgscan_direct=160, pgmajfault=9),
             _swap(NOW - 2)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert code == 2
    assert "reclaim across" in lines[0] and "(pages): direct scan 60" in lines[0]
    assert "counter reset" not in lines[0]

def test_reclaim_ignores_counter_less_left_bracket_from_another_writer():
    # 2026-12-13: live band line read "no vmstat baseline in the bracketing sample"
    # while the neighbour plant's counter-less rows sat at the left edge within
    # SWAP_BRACKET_S and a counted row was just behind it. Only the newest row
    # was filtered; the baseline must prefer the newest counted row at or
    # before lo too, or the delta stays unmeasured all wake.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 15, pgscan_direct=100, pgmajfault=7),
             _swap(NOW - W - 2),
             _swap(NOW - 5, pgscan_direct=160, pgmajfault=9)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert code == 2
    assert "reclaim across" in lines[0] and "(pages): direct scan 60" in lines[0]
    assert "no vmstat baseline" not in lines[0]


def test_reclaim_right_bracket_allows_a_sparse_newest_sample():
    # 2026-12-12: swap samples are written only on slow probes (p90 gap 297 s), so in a quiet
    # minute the newest counted row was 2 min old and the whole reclaim delta printed as
    # "no bracketing samples" even though both counters were present. A sample within
    # RECLAIM_RIGHT_BRACKET_S brackets the right end; the left end keeps the 20 s bracket.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10, pgscan_direct=100), _swap(NOW - 120, pgscan_direct=160)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert code == 2
    assert "reclaim across" in lines[0] and "(pages): direct scan 60" in lines[0]


def test_reclaim_right_bracket_still_refuses_a_stale_newest_sample():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10, pgscan_direct=100), _swap(NOW - 400, pgscan_direct=160)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert "reclaim across band: unmeasured (no bracketing samples)" in lines[0]


def test_reclaim_right_bracket_freshness_uses_the_counted_sample():
    # 2026-12-18 review of 1f4457d1: the freshness check ran on the newest row *before*
    # it was replaced by the newest counted row. A counter-less row at NOW-2 then made a
    # stale counted sample at NOW-400 look fresh and the reclaim delta spanned 1400 s.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - W - 10, pgscan_direct=100), _swap(NOW - 400, pgscan_direct=160),
             _swap(NOW - 2)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert "reclaim across band: unmeasured (no bracketing samples)" in lines[0]



def test_reclaim_at_probes_prints_the_direct_scan_rate_bracketing_each_probe():
    # 2026-12-11: the band's reclaim total could not say whether reclaim caused the probes.
    # Each 1 s+ probe is now bracketed by its nearest counted swap samples.
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - 85, pgscan_direct=1000), _swap(NOW - 55, pgscan_direct=1300),
             _swap(NOW - 35, pgscan_direct=1300), _swap(NOW - 5, pgscan_direct=1600)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert code == 2
    assert "reclaim at probes (direct scan pages/s, n=3 of 5): median 10, max 10" in lines[0]


def test_reclaim_at_probes_without_counted_samples_is_unmeasured_not_zero():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - 85), _swap(NOW - 5)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert "reclaim at probes: unmeasured (no swap sample carries the direct-scan counter)" in lines[0]


def test_reclaim_at_probes_skips_a_probe_with_no_nearby_counted_sample():
    recent = [slow(NOW - 60 - 10 * k, total=1.5) for k in range(5)]
    swaps = [_swap(NOW - 85, pgscan_direct=100), _swap(NOW - 55, pgscan_direct=200),
             _swap(NOW - 5, pgscan_direct=500)]
    code, lines = mod.evaluate([minute()] + baseline_quiet() + recent + swaps, NOW)
    assert "reclaim at probes (direct scan pages/s, n=3 of 5): median 3, max 3" in lines[0]

"""root-fs-stall: stalls on the root drive go RED; a quiet or missing probe is UNKNOWN, never OK."""
from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("root_fs_stall", Path(__file__).parent.parent / "checks" / "root-fs-stall.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 10_000.0


def rec(dir_="root", at=NOW - 5, event="minute", total=0.0, **kw):
    return {"dir": dir_, "at": at, "event": event, "total": total, **kw}


def test_fresh_and_quiet_is_ok():
    assert mod.evaluate([rec()], NOW)[0] == 0


def test_stall_in_window_is_red_and_names_worst():
    code, lines = mod.evaluate([rec(), rec(event="slow", at=NOW - 60, total=9.9, fsync=9.9)], NOW)
    assert code == 2 and "9.9" in lines[0]


def test_stall_line_carries_the_probe_io_pressure():
    code, lines = mod.evaluate(
        [rec(), rec(event="slow", at=NOW - 60, total=17.0, fsync=16.97, psi_io=84.66)], NOW)
    assert code == 2 and "io_psi 84.66" in lines[0]


def test_stall_line_omits_io_pressure_when_the_probe_did_not_record_it():
    code, lines = mod.evaluate(
        [rec(), rec(event="slow", at=NOW - 60, total=17.0, fsync=16.97)], NOW)
    assert code == 2 and "io_psi" not in lines[0]


def test_stall_line_carries_the_probe_memory_pressure_beside_io():
    code, lines = mod.evaluate(
        [rec(), rec(event="slow", at=NOW - 60, total=17.0, fsync=16.97, psi_io=84.66, psi_mem=23.93)], NOW)
    assert code == 2 and "io_psi 84.66" in lines[0] and "mem_psi 23.93" in lines[0]


def test_stall_line_renders_memory_pressure_alone_when_io_is_absent():
    code, lines = mod.evaluate(
        [rec(), rec(event="slow", at=NOW - 60, total=17.0, fsync=16.97, psi_mem=23.93)], NOW)
    assert code == 2 and "mem_psi 23.93" in lines[0] and "io_psi" not in lines[0]


def test_burst_reports_peak_pressure_from_every_stall_not_only_the_worst():
    stalls = [rec(event="slow", at=NOW - 400, total=23.6, fsync=23.58, psi_io=57.37, psi_mem=0.0),
              rec(event="slow", at=NOW - 200, total=14.9, fsync=14.89, psi_io=93.23, psi_mem=0.22)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2
    assert "worst 23.6s" in lines[0] and "io_psi 57.37" in lines[0]   # longest stall's own reading
    assert "peak io_psi 93.23" in lines[0]                            # higher pressure on a shorter stall
    assert "peak mem_psi 0.22" in lines[0]                            # pressure hidden by a worst-only reading


def test_stall_line_reports_slice_memory_high_events_across_the_stalls():
    # Reclaim at memory.high can stall a write while mem_psi stays near zero: the
    # cumulative counter's rise across the stall span is the evidence PSI misses.
    code, lines = mod.evaluate(
        [rec(at=NOW - 900, slice_mem_high=1000), rec(at=NOW - 120, slice_mem_high=1000),
         rec(event="slow", at=NOW - 60, total=11.2, fsync=11.19, psi_io=60.94, psi_mem=0.0,
             slice_mem_high=9027)], NOW)
    assert code == 2 and "slice memory.high events across stalls: 8027" in lines[0]


def test_stall_line_omits_the_reclaim_counter_when_the_probe_did_not_record_it():
    code, lines = mod.evaluate([rec(), rec(event="slow", at=NOW - 60, total=17.0, fsync=16.97)], NOW)
    assert code == 2 and "memory.high" not in lines[0]


def test_reclaim_counter_is_a_span_delta_not_one_rows_value():
    code, lines = mod.evaluate(
        [rec(at=NOW - 500, slice_mem_high=40), rec(event="slow", at=NOW - 300, total=6.0,
                                                   slice_mem_high=90),
         rec(at=NOW - 5, slice_mem_high=500)], NOW)
    assert code == 2 and "slice memory.high events across stalls: 50" in lines[0]


def test_single_stall_does_not_repeat_peak_pressure():
    code, lines = mod.evaluate(
        [rec(), rec(event="slow", at=NOW - 60, total=17.0, fsync=16.97, psi_io=84.66, psi_mem=23.93)], NOW)
    assert code == 2 and "peak" not in lines[0]

def test_stall_duration_is_not_rounded_to_tenths():
    # The threshold is 5 s, so a tenths-rounded duration can only hide detail, never change
    # the verdict; but a 11.1997 s cliff read as "11.2s" loses the probe's own precision.
    code, lines = mod.evaluate(
        [rec(), rec(event="slow", at=NOW - 60, total=11.1997, fsync=11.1996)], NOW)
    assert code == 2 and "worst 11.1997s" in lines[0]


def test_one_cliff_seen_by_three_probes_is_one_episode():
    stalls = [rec(event="slow", at=NOW - 60 + i * 0.01, total=5.2 + i, fsync=5.2 + i)
              for i in range(3)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2
    assert "1 root-filesystem stall episode(s)" in lines[0]
    assert "3 probe reports" in lines[0]
    assert "worst 7.2s" in lines[0]


def test_distinct_stalls_are_not_collapsed_into_one_episode():
    stalls = [rec(event="slow", at=NOW - 60, total=9.9, fsync=9.9),
              rec(event="slow", at=NOW - 50, total=8.1, fsync=8.1)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2 and "2 root-filesystem stall(s)" in lines[0]
    assert "episode" not in lines[0]


def test_stall_line_reports_recency_and_burst_span():
    stalls = [rec(event="slow", at=NOW - 600, total=9.9, fsync=9.9),
              rec(event="slow", at=NOW - 120, total=8.1, fsync=8.1)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2
    assert "most recent stall 120s ago" in lines[0]
    assert "bursts span 8 min" in lines[0]


def test_single_episode_reports_recency_without_a_span():
    stalls = [rec(event="slow", at=NOW - 600 + i * 0.01, total=5.2, fsync=5.2) for i in range(3)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2
    assert "most recent stall 600s ago" in lines[0]
    assert "bursts span" not in lines[0]


def test_two_bursts_inside_one_window_are_named():
    stalls = [rec(event="slow", at=NOW - 800, total=9.9, fsync=9.9),
              rec(event="slow", at=NOW - 100, total=8.1, fsync=8.1)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2
    assert "2 separate bursts (gaps >= 2 min)" in lines[0]
    assert "newest 02:45:00Z" in lines[0]


def test_nearby_episodes_are_one_burst():
    stalls = [rec(event="slow", at=NOW - 600, total=9.9, fsync=9.9),
              rec(event="slow", at=NOW - 500, total=8.1, fsync=8.1)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2 and "separate bursts" not in lines[0]     # 100s gap is one burst


def test_gap_just_above_threshold_is_a_second_burst():
    stalls = [rec(event="slow", at=NOW - 600, total=9.9, fsync=9.9),
              rec(event="slow", at=NOW - 470, total=8.1, fsync=8.1)]  # 130s > 120s
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2 and "2 separate bursts" in lines[0]


def test_multiprobe_cliff_does_not_inflate_burst_count():
    stalls = [rec(event="slow", at=NOW - 700 + i * 0.01, total=9.9, fsync=9.9) for i in range(3)]
    stalls += [rec(event="slow", at=NOW - 100 + i * 0.01, total=8.1, fsync=8.1) for i in range(3)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 2 and "2 separate bursts" in lines[0]       # de-dup happens before grouping


def test_recurrence_counts_episodes_when_probes_overlap():
    stalls = [rec(event="slow", at=NOW - 5000 + i * 0.01, total=9.9, fsync=9.9) for i in range(3)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 0
    assert "recurrence: 1 stall episode(s) from 3 probe reports" in lines[0]
    assert "most recent 83 min ago" in lines[0]


def test_old_stall_outside_window_is_ignored():
    assert mod.evaluate([rec(), rec(event="slow", at=NOW - 5000, total=9.9)], NOW)[0] == 0


def test_old_stall_is_reported_as_recurrence_while_quiet():
    code, lines = mod.evaluate([rec(), rec(event="slow", at=NOW - 5000, total=9.9)], NOW)
    assert code == 0 and "recurrence: 1 stall" in lines[0] and "most recent 83 min ago" in lines[0]


def test_stall_older_than_a_day_is_not_recurrence():
    code, lines = mod.evaluate([rec(), rec(event="slow", at=NOW - 90000, total=9.9)], NOW)
    assert code == 0 and "recurrence" not in lines[0]


def test_green_recurrence_carries_worst_peak_pressure_and_burst_count():
    stalls = [rec(event="slow", at=NOW - 5000 + i * 400, total=9.9 + i, fsync=9.9 + i,
                  psi_io=40.0 + i, psi_mem=0.1 * (i + 1)) for i in range(3)]
    stalls.append(rec(event="slow", at=NOW - 5000 + 0.01, total=9.9, psi_io=40.0, psi_mem=0.1))
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 0
    assert "worst 11.9s" in lines[0]
    assert "peak io_psi 42.00" in lines[0] and "peak mem_psi 0.30" in lines[0]
    assert "3 separate bursts (gaps >= 2 min)" in lines[0]
    assert ", newest " not in lines[0]                       # GREEN already says "most recent X min ago"


def test_green_recurrence_single_stall_shows_its_own_pressure():
    code, lines = mod.evaluate(
        [rec(), rec(event="slow", at=NOW - 5000, total=9.9, psi_io=84.66, psi_mem=23.93)], NOW)
    assert code == 0 and "worst 9.9s" in lines[0]
    assert "io_psi 84.66" in lines[0] and "mem_psi 23.93" in lines[0]
    assert "peak" not in lines[0] and "separate bursts" not in lines[0]


def test_green_recurrence_two_bursts_do_not_repeat_the_newest_stamp():
    stalls = [rec(event="slow", at=NOW - 5000, total=9.9),
              rec(event="slow", at=NOW - 960, total=9.9)]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 0 and "2 separate bursts" in lines[0]
    assert ", newest " not in lines[0] and "most recent 16 min ago" in lines[0]


def test_short_slow_probe_is_not_a_stall():
    assert mod.evaluate([rec(), rec(event="slow", at=NOW - 30, total=1.2)], NOW)[0] == 0


def test_other_targets_do_not_count_and_do_not_vouch():
    assert mod.evaluate([rec("scratch", event="slow", total=9.9)], NOW)[0] == 3   # no root records at all
    assert mod.evaluate([rec(), rec("scratch", event="slow", at=NOW - 30, total=9.9)], NOW)[0] == 0


def test_stale_probe_is_unknown_not_ok():
    assert mod.evaluate([rec(at=NOW - 4000)], NOW)[0] == 3


def test_stale_probe_beside_a_readable_stall_stays_red_and_says_it_is_stale():
    # A stalled probe cannot write its next sample, so a stale read is exactly when a stall may
    # have just happened; the readable stall must not drop to UNKNOWN.
    # root's window is 900 s, so the only readable stall a stale log can hold is under 900 s old.
    code, lines = mod.evaluate(
        [rec(at=NOW - 400), rec(event="slow", at=NOW - 410, total=9.0, fsync=9.0)], NOW)
    assert code == 2
    assert "probe log stale at this read: newest record 400s old" in lines[0]


def test_missing_or_garbled_log(tmp_path):
    missing = tmp_path / "absent.jsonl"
    assert mod.main(["--home", str(tmp_path), "--live-log", str(missing)]) == 3
    (tmp_path / "operator").mkdir()
    (tmp_path / "operator" / "dual-probe.jsonl").write_text("not json\n")
    assert mod.main(["--home", str(tmp_path), "--live-log", str(missing)]) == 3


def test_load_unions_logs_and_the_later_file_wins(tmp_path):
    live = tmp_path / "live.jsonl"
    mirror = tmp_path / "mirror.jsonl"
    own = str(tmp_path)
    live.write_text(json.dumps(rec(event="slow", at=NOW - 60, total=9.9, source=own)) + "\n"
                    + json.dumps(rec(at=NOW, total=1.0, source=own)) + "\n")
    updated = rec(at=NOW, total=1.1, source=own)
    mirror.write_bytes(b"garbage\n\xff\n" + (json.dumps(updated) + "\n").encode())
    records = mod.load([live, mirror], source=own)
    assert len(records) == 2                                  # shared (at,dir,event) deduped, garbage skipped
    assert updated in records
    assert mod.evaluate(records, NOW)[0] == 2                 # the live-log-only stall is seen


def test_load_many_keeps_each_requested_dir_and_swap_in_one_pass(tmp_path):
    live = tmp_path / "live.jsonl"
    own = str(tmp_path)
    rows = [
        {"dir": "root", "event": "minute", "at": NOW, "total": 0.1, "source": own},
        {"dir": "vartmp", "event": "slow", "at": NOW - 60, "total": 6.0, "source": own},
        {"dir": "scratch", "event": "slow", "at": NOW - 60.1, "total": 6.0, "source": own},
        {"event": "swap", "at": NOW - 120, "pswpout": 1, "pswpin": 0},
        {"dir": "other", "event": "slow", "at": NOW - 60, "total": 9.0, "source": own},
    ]
    live.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    got = mod.load_many([live], source=own, targets=("root", "vartmp", "scratch"))
    keys = {(r.get("dir"), r["event"], r["at"]) for r in got}
    assert ("root", "minute", NOW) in keys
    assert ("vartmp", "slow", NOW - 60) in keys
    assert ("scratch", "slow", NOW - 60.1) in keys
    assert (None, "swap", NOW - 120) in keys
    assert not any(r.get("dir") == "other" for r in got)


def test_main_reads_the_live_log(tmp_path):
    live = tmp_path / "live.jsonl"
    now = time.time()
    own = os.path.realpath(tmp_path)
    live.write_text(json.dumps({"dir": "root", "event": "slow", "at": now - 60, "total": 9.9, "source": own}) + "\n"
                    + json.dumps({"dir": "root", "event": "minute", "at": now, "total": 1.0, "source": own}) + "\n")
    assert mod.main(["--home", str(tmp_path), "--live-log", str(live)]) == 2


def test_main_ignores_another_plants_tagged_rows(tmp_path):
    # Another plant's probe carrying its own source tag must not make this plant RED.
    live = tmp_path / "live.jsonl"
    now = time.time()
    other = os.path.realpath(tmp_path / "other-plant")
    live.write_text(json.dumps({"dir": "root", "event": "slow", "at": now - 60, "total": 9.9, "source": other}) + "\n"
                    + json.dumps({"dir": "root", "event": "minute", "at": now, "total": 1.0, "source": os.path.realpath(tmp_path)}) + "\n")
    assert mod.main(["--home", str(tmp_path), "--live-log", str(live)]) == 0


def test_main_counts_unstamped_root_probe_from_legacy_writer(tmp_path):
    # 2026-11-29: a dual_probe.py that predates the source tag wrote root cliffs that were dropped
    # (6.1 s at 13:02Z read GREEN). An unstamped row times the same root device, so it counts.
    live = tmp_path / "live.jsonl"
    now = time.time()
    live.write_text(json.dumps({"dir": "root", "event": "slow", "at": now - 30, "total": 6.1}) + "\n"
                    + json.dumps({"dir": "root", "event": "minute", "at": now, "total": 1.0, "source": os.path.realpath(tmp_path)}) + "\n")
    assert mod.main(["--home", str(tmp_path), "--live-log", str(live)]) == 2


def test_main_counts_unstamped_rows_in_this_plants_durable_mirror(tmp_path):
    # Review finding on 0333b865: pre-stamp rows in SITE/operator/dual-probe.jsonl are this plant's
    # own probe output, not another plant's; dropping them hides a real root stall right after deploy.
    live = tmp_path / "live.jsonl"
    mirror = tmp_path / "operator" / "dual-probe.jsonl"
    mirror.parent.mkdir()
    now = time.time()
    live.write_text("")
    mirror.write_text(json.dumps({"dir": "root", "event": "slow", "at": now - 30, "total": 6.1}) + "\n"
                      + json.dumps({"dir": "root", "event": "minute", "at": now, "total": 1.0,
                                    "source": os.path.realpath(tmp_path)}) + "\n")
    assert mod.main(["--home", str(tmp_path), "--live-log", str(live)]) == 2


def test_foreign_probe_cannot_overwrite_local_stall_at_same_timestamp(tmp_path):
    live = tmp_path / "live.jsonl"
    now = time.time()
    own = str(tmp_path)
    stall = rec(event="slow", at=now - 60, total=9.9, source=own)
    foreign_stall = dict(stall, total=0.4, source=str(tmp_path / "other"))
    live.write_text("\n".join(map(json.dumps, (stall, foreign_stall, rec(at=now, source=own)))) + "\n")
    assert mod.main(["--home", own, "--live-log", str(live)]) == 2


@pytest.mark.parametrize("tagged_stall", [True, False])
def test_same_timestamp_reports_from_local_and_legacy_writers_keep_the_stall(tmp_path, tagged_stall):
    live = tmp_path / "live.jsonl"
    mirror = tmp_path / "operator" / "dual-probe.jsonl"
    mirror.parent.mkdir()
    now = time.time()
    own = str(tmp_path)
    stall = rec(event="slow", at=now - 60, total=6.1)
    quiet = dict(stall, total=0.4)
    (stall if tagged_stall else quiet)["source"] = own

    live.write_text("\n".join(map(json.dumps, (stall, rec(at=now, source=own)))) + "\n")
    mirror.write_text(json.dumps(quiet) + "\n")

    assert mod.main(["--home", own, "--live-log", str(live)]) == 2


def test_green_line_names_the_sub_threshold_band_without_going_red():
    code, lines = mod.evaluate(
        [rec(), rec(event="slow", at=NOW - 60, total=0.45, fsync=0.44),
         rec(event="slow", at=NOW - 3600, total=0.36, fsync=0.35),
         rec(event="slow", at=NOW - 3600 + 0.2, total=0.5, fsync=0.5, dir_="root")], NOW)
    assert code == 0
    assert "sub-threshold band 0.3-5 s: 2 probe-second(s)" in lines[0]
    assert "worst 0.50s" in lines[0]


def test_band_ignores_probes_below_its_floor_and_stalls_above_it():
    code, lines = mod.evaluate([rec(), rec(event="slow", at=NOW - 60, total=0.1)], NOW)
    assert code == 0 and "sub-threshold" not in lines[0]


def test_quiet_line_names_a_rising_rate_of_one_second_probes():
    baseline = [rec(event="slow", at=NOW - 1800 * i - 5, total=1.5) for i in range(1, 13)]
    recent = [rec(event="slow", at=NOW - 60 * i - 1, total=1.2) for i in range(8)]
    code, lines = mod.evaluate([rec(), *baseline, *recent], NOW)
    assert code == 0
    assert "probes >= 1 s: 8 in the last 30 min vs 6 h median 1 per 30 min (rising)" in lines[0]


def test_rate_line_is_omitted_when_no_slow_probes():
    code, lines = mod.evaluate([rec()], NOW)
    assert code == 0 and "probes >=" not in lines[0]


def test_duplicate_pair_straddling_the_window_boundary_counts_in_the_newer_window():
    # Deduplicating by the earliest record dropped a fresh duplicate beside an older one:
    # the newest window read one low and the older window one high.
    rows = [rec(event="slow", at=NOW - 10 - 10 * k, total=1.5) for k in range(4)]
    rows += [rec(event="slow", at=NOW - mod.RATE_WINDOW_S - 0.1, total=1.5),
             rec(event="slow", at=NOW - mod.RATE_WINDOW_S + 0.2, total=1.5)]
    recent, _, _ = mod.rate_counts(rows, NOW)
    assert recent == 5


def test_red_names_swap_out_across_the_stall_window():
    swaps = [rec(dir_=None, event="swap", at=NOW - 900, pswpout=1000),
             rec(dir_=None, event="swap", at=NOW - 60, pswpout=251000)]
    stall = rec(event="slow", at=NOW - 60, total=9.9, fsync=9.9)
    code, lines = mod.evaluate([rec(), stall] + swaps, NOW)
    assert code == 2 and "swap-out 250000 pages" in lines[0]


def test_red_says_swap_is_unmeasured_without_a_bracketing_sample():
    stall = rec(event="slow", at=NOW - 60, total=9.9, fsync=9.9)
    code, lines = mod.evaluate([rec(), stall], NOW)
    assert code == 2 and "swap across stalls: unmeasured" in lines[0]


def test_red_names_the_swap_device_that_grew_in_the_window():
    swaps = [rec(dir_=None, event="swap", at=NOW - 900, pswpout=1000, **{"swap_used:/swap.img": 10}),
             rec(dir_=None, event="swap", at=NOW - 60, pswpout=251000,
                 **{"swap_used:/swap.img": 10, "swap_used:/mnt/mishe-scratch/swap.img": 4000})]
    stall = rec(event="slow", at=NOW - 60, total=9.9, fsync=9.9)
    code, lines = mod.evaluate([rec(), stall] + swaps, NOW)
    assert code == 2 and "net swap use /mnt/mishe-scratch/swap.img +4000 KiB" in lines[0]


def test_red_distinguishes_stall_span_swap_out_from_earlier_swap_out():
    swaps = [
        rec(dir_=None, event="swap", at=NOW - 900, pswpout=1000),
        rec(dir_=None, event="swap", at=NOW - 62, pswpout=10054),
        rec(dir_=None, event="swap", at=NOW - 52, pswpout=10054),
        rec(dir_=None, event="swap", at=NOW - 42, pswpout=10054),
    ]
    stalls = [
        rec(event="slow", at=NOW - 60, total=6.0),
        rec(event="slow", at=NOW - 50, total=6.0),
    ]
    code, lines = mod.evaluate([rec(), *swaps, *stalls], NOW)
    assert code == 2
    assert "swap across stalls: swap-out 0 pages, swap-in 0 pages over 20s" in lines[0]
    assert "swap-out 9054 pages" in lines[0]


def test_missing_pswpout_in_newest_lead_up_sample_is_unmeasured_not_a_crash():
    swaps = [
        rec(dir_=None, event="swap", at=NOW - 1000, pswpout=100),
        rec(dir_=None, event="swap", at=NOW - 62, pswpout=100),
        rec(dir_=None, event="swap", at=NOW - 60),
        rec(dir_=None, event="swap", at=NOW - 42, pswpout=100),
    ]
    stall = rec(event="slow", at=NOW - 60, total=9.9, fsync=9.9)
    code, lines = mod.evaluate([rec(), *swaps, stall], NOW)
    assert code == 2
    assert "lead-up swap-out: unmeasured (counter missing)" in lines[0]


def test_missing_swap_counter_inside_stall_span_is_reported_unmeasured():
    swaps = [
        rec(dir_=None, event="swap", at=NOW - 62, pswpout=100, pswpin=100),
        rec(dir_=None, event="swap", at=NOW - 52, pswpin=100),
        rec(dir_=None, event="swap", at=NOW - 42, pswpout=100, pswpin=100),
    ]
    stall = rec(event="slow", at=NOW - 60, total=9.9, fsync=9.9)
    code, lines = mod.evaluate([rec(), *swaps, stall], NOW)
    assert code == 2
    assert "swap across stalls: unmeasured (swap-out counter missing)" in lines[0]


@pytest.mark.parametrize(
    ("after_offset", "counters", "expected"),
    [
        (-42, (60, 60, 75), "swap-out 15 pages, swap-in 0 pages over 20s"),
        (-42, (60, 59, 75), "unmeasured (swap-out counter reset)"),
        (-15, (60, 75, 75), "unmeasured (no nearby bracketing samples)"),
    ],
)
def test_red_brackets_the_whole_probe_or_reports_unmeasured(after_offset, counters, expected):
    swaps = [
        rec(dir_=None, event="swap", at=NOW + offset, pswpout=counter)
        for offset, counter in zip((-62, -52, after_offset), counters)
    ]
    stall = rec(event="slow", at=NOW - 60, total=9.9)
    code, lines = mod.evaluate([rec(), stall, *swaps], NOW)
    assert code == 2
    assert f"swap across stalls: {expected}" in lines[0]

def test_red_names_swap_in_when_that_is_what_bracketed_the_stall():
    # 2026-12-10: every stall in the probe history had a median 71 pages/60 s of
    # swap-in and 0 of swap-out; the line said only "swap-out: 0", which reads as
    # no swap. Swap-in is the counter that moved.
    swaps = [
        rec(dir_=None, event="swap", at=NOW - 62, pswpin=1000, pswpout=1000),
        rec(dir_=None, event="swap", at=NOW - 52, pswpin=1581, pswpout=1000),
        rec(dir_=None, event="swap", at=NOW - 42, pswpin=1581, pswpout=1000),
    ]
    stall = rec(event="slow", at=NOW - 60, total=9.9)
    code, lines = mod.evaluate([rec(), stall, *swaps], NOW)
    assert code == 2
    assert "swap across stalls: swap-out 0 pages, swap-in 581 pages over 20s" in lines[0]

def test_stall_line_names_the_units_writing_to_the_root_drive():
    # A root slow row now carries the per-unit root-device write deltas the probe scanned,
    # so the next fsync cliff names a candidate writer instead of leaving it UNKNOWN.
    stall = rec(event="slow", at=NOW - 60, total=8.07, fsync=8.07,
                root_write_top=[["mishe-wake@operator.service", 2_500_000], ["mishe-audio-listener.service", 400_000]],
                dirty_kb=20480, writeback_kb=1024)
    code, lines = mod.evaluate([rec(), stall], NOW)
    assert code == 2
    assert "root writers over 120s mishe-wake@operator.service 2.5MB, mishe-audio-listener.service 0.4MB" in lines[0]
    assert "dirty 20.0MB writeback 1.0MB" in lines[0]


def test_writer_totals_sum_the_burst_not_only_the_worst_intervals_row():
    # 2026-12-10 14:47Z: one 16.6 s cliff; its worst row named 267.9 MB from rust-plan while
    # neighbouring slow rows in the same burst each named 150-215 MB from the same unit. One
    # interval is one sample of the burst, so the totals must add every slow row in the window.
    rows = [
        rec(),
        rec(event="slow", at=NOW - 64, total=6.4, root_write_top=[["mishe-wake@rust-plan.service", 97_200_000]]),
        rec(event="slow", at=NOW - 63, total=16.6, root_write_top=[["mishe-wake@rust-plan.service", 267_900_000]],
            dirty_kb=8192, writeback_kb=0),
        rec(event="slow", at=NOW - 62, total=12.8,
            root_write_top=[["mishe-wake@rust-plan.service", 206_400_000], ["mishe-producer-budget.service", 10_400_000]]),
    ]
    code, lines = mod.evaluate(rows, NOW)
    assert code == 2
    assert ("root writers over 120s mishe-wake@rust-plan.service 571.5MB, "
            "mishe-producer-budget.service 10.4MB") in lines[0]
    assert "dirty 8.0MB writeback 0.0MB" in lines[0]


def test_writer_totals_ignore_slow_rows_older_than_the_attribution_window():
    stale = rec(event="slow", at=NOW - 60 - mod.WRITER_ATTRIBUTION_S - 1, total=9.0,
                root_write_top=[["mishe-wake@old.service", 900_000_000]])
    stall = rec(event="slow", at=NOW - 60, total=8.0,
                root_write_top=[["mishe-wake@operator.service", 1_000_000]])
    code, lines = mod.evaluate([rec(), stale, stall], NOW)
    assert code == 2
    assert "mishe-wake@operator.service 1.0MB" in lines[0] and "old.service" not in lines[0]

def test_writer_line_names_how_much_of_the_window_was_sampled():
    # 2026-12-13 05:44Z: 295MB by pub over "120s" came from 6 slow rows spanning
    # ~16s; the other ~104s had no writer sample, so the total reads sampled.
    rows = [
        rec(),
        rec(event="slow", at=NOW - 76, total=6.0, root_write_top=[["mishe-wake@pub.service", 100_000_000]]),
        rec(event="slow", at=NOW - 60, total=8.0, root_write_top=[["mishe-wake@pub.service", 195_000_000]]),
        rec(event="slow", at=NOW - 59, total=1.0),
    ]
    code, lines = mod.evaluate(rows, NOW)
    assert code == 2
    assert "(slow rows 2/2, 2s of 120s covered)" in lines[0]


def test_writer_coverage_joins_close_rows_and_not_distant_ones():
    close = [{"at": 100.0, "root_write_top": []}, {"at": 104.0, "root_write_top": []}]
    assert mod.writer_coverage(close) == (2, 5.0)
    distant = [{"at": 100.0, "root_write_top": []}, {"at": 200.0, "root_write_top": []}]
    assert mod.writer_coverage(distant) == (2, 2.0)
    assert mod.writer_coverage([{"at": 1.0}]) == (0, None)


def test_stall_line_omits_writer_detail_when_the_probe_did_not_record_it():
    # Older rows (and rows from a probe with the scan disabled) have neither field;
    # the line must read exactly as before rather than printing an empty claim.
    stall = rec(event="slow", at=NOW - 60, total=9.9, fsync=9.9)
    code, lines = mod.evaluate([rec(), stall], NOW)
    assert code == 2 and "root writers" not in lines[0] and "dirty" not in lines[0]


def _baseline_minutes(unit, rates_mb_s, end=NOW - 60):
    return [rec(event="minute", at=end - 60 * (i + 1),
                root_write_baseline=[[unit, r * 60_000_000]], root_write_window_s=60.0)
            for i, r in enumerate(rates_mb_s)]


def test_stall_line_carries_the_top_writers_minute_write_baseline():
    # 2026-12-13 07:37Z: rust-plan wrote 315 MB over the stall window; without its
    # own minute baseline the reader cannot tell a burst from its usual minute.
    stall = rec(event="slow", at=NOW - 60, total=11.8, fsync=11.8,
                root_write_top=[["mishe-wake@rust-plan.service", 315_000_000]])
    rows = [rec()] + _baseline_minutes("mishe-wake@rust-plan.service", [0.5, 0.7, 0.7, 1.2, 0.6]) + [stall]
    code, lines = mod.evaluate(rows, NOW)
    assert code == 2
    assert ("mishe-wake@rust-plan.service minute-write baseline (prior 2 h, n=5): "
            "median 0.70 MB/s, max 1.20") in lines[0]


def test_baseline_suffix_omitted_with_too_few_minutes():
    stall = rec(event="slow", at=NOW - 60, total=11.8, fsync=11.8,
                root_write_top=[["mishe-wake@rust-plan.service", 315_000_000]])
    rows = [rec()] + _baseline_minutes("mishe-wake@rust-plan.service", [0.5, 0.7]) + [stall]
    code, lines = mod.evaluate(rows, NOW)
    assert code == 2 and "minute-write baseline" not in lines[0]


def test_baseline_suffix_omitted_for_another_unit_and_outside_the_window():
    stall = rec(event="slow", at=NOW - 60, total=11.8, fsync=11.8,
                root_write_top=[["mishe-wake@rust-plan.service", 315_000_000]])
    other = _baseline_minutes("mishe-wake@pub.service", [0.5, 0.7, 0.9])
    old = _baseline_minutes("mishe-wake@rust-plan.service", [0.5, 0.7, 0.9],
                            end=NOW - 60 - mod.BASELINE_MINUTES_S - 120)
    code, lines = mod.evaluate([rec()] + other + old + [stall], NOW)
    assert code == 2 and "minute-write baseline" not in lines[0]


def test_stall_line_names_the_processes_inside_the_busiest_unit():
    # The unit total says which unit; root_write_procs says which process inside it, so the
    # next cliff can name the engine or tool instead of only "mishe-wake@field-review.service".
    stall = rec(event="slow", at=NOW - 60, total=8.0,
                root_write_top=[["mishe-wake@field-review.service", 320_000_000]],
                root_write_procs=[[582981, 4_200_000], [594967, 2_700_000]])
    code, lines = mod.evaluate([rec(), stall], NOW)
    assert code == 2
    assert "mishe-wake@field-review.service 320.0MB" in lines[0]
    assert "by pid 582981 4.2MB, 594967 2.7MB" in lines[0]


def test_process_totals_sum_across_the_burst_and_keep_the_top_three():
    rows = [
        rec(),
        rec(event="slow", at=NOW - 63, total=8.0, root_write_procs=[[10, 1_000_000], [11, 500_000]]),
        rec(event="slow", at=NOW - 62, total=9.0, root_write_procs=[[10, 2_000_000], [12, 300_000], [13, 100_000]]),
    ]
    code, lines = mod.evaluate(rows, NOW)
    assert code == 2
    assert "by pid 10 3.0MB, 11 0.5MB, 12 0.3MB" in lines[0]
    assert "13" not in lines[0]


def test_malformed_process_rows_are_ignored_not_printed():
    stall = rec(event="slow", at=NOW - 60, total=8.0,
                root_write_procs=[["not-a-pid", 5], [7], [8, "x"], [9, 1_000_000]])
    code, lines = mod.evaluate([rec(), stall], NOW)
    assert code == 2
    assert "by pid 9 1.0MB" in lines[0] and "not-a-pid" not in lines[0]


def test_stall_line_names_the_busiest_writers_working_directory():
    # 2026-12-15 21:3xZ: both root-fs REDs named rust-plan at 3.16 GB, and the only way to
    # tell its 289 MB test tree in /tmp (root drive) from the configured $TMPDIR on the
    # spare drive was to read the unit's cgroup io.stat by hand. 2027-01-01 05:24Z: the cwd
    # was the repo while the 291.8MB write went to /tmp/rp-tf.out by redirect and was
    # deleted, so the label says cwd, not where the bytes landed.
    stall = rec(event="slow", at=NOW - 60, total=8.0,
                root_write_top=[["mishe-wake@rust-plan.service", 320_000_000]],
                root_write_cwds=[["/tmp/rp-h4", 300_000_000], ["/home/mesh-home/mishe-tauftauf", 20_000_000]])
    code, lines = mod.evaluate([rec(), stall], NOW)
    assert code == 2
    assert "writers' cwd /tmp/rp-h4 300.0MB, /home/mesh-home/mishe-tauftauf 20.0MB" in lines[0]


def test_stall_line_omits_the_path_when_no_row_carried_one():
    # Rows from a probe that predates root_write_cwds must not read as "no writer path".
    stall = rec(event="slow", at=NOW - 60, total=8.0,
                root_write_procs=[[9, 1_000_000]])
    code, lines = mod.evaluate([rec(), stall], NOW)
    assert code == 2
    assert "writers' cwd" not in lines[0]

def test_green_recurrence_names_the_top_root_writers():
    # The quiet line is the one a reader sees almost always; "204 stalls in 24 h" with no
    # owner sent the next responder back to the 24 MB probe log by hand (2026-12-11 07:31Z).
    stalls = [
        rec(event="slow", at=NOW - 5000, total=9.9,
            root_write_top=[["mishe-wake@field-review.service", 2_000_000_000],
                            ["mishe-producer-readings.service", 1_000_000]]),
        rec(event="slow", at=NOW - 4000, total=8.0,
            root_write_top=[["mishe-wake@field-review.service", 1_500_000_000],
                            ["mishe-wake@rust-plan.service", 900_000_000]]),
        rec(event="slow", at=NOW - 3000, total=7.0,
            root_write_top=[["mishe-wake@rust-plan.service", 600_000_000]]),
    ]
    code, lines = mod.evaluate([rec()] + stalls, NOW)
    assert code == 0
    assert "root writers over 24 h mishe-wake@field-review.service 3.5GB, mishe-wake@rust-plan.service 1.5GB" in lines[0]


def test_green_recurrence_omits_writers_when_probes_did_not_record_them():
    code, lines = mod.evaluate([rec(), rec(event="slow", at=NOW - 5000, total=9.9)], NOW)
    assert code == 0 and "root writers" not in lines[0]


def test_green_recurrence_ignores_writer_rows_older_than_a_day():
    old = rec(event="slow", at=NOW - 90_000, total=9.9, root_write_top=[["old.service", 5_000_000_000]])
    code, lines = mod.evaluate([rec(), rec(event="slow", at=NOW - 5000, total=9.9), old], NOW)
    assert code == 0 and "old.service" not in lines[0]

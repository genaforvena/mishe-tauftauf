"""checks/host-load-interval.py: a 30-minute below-threshold interval, or an honest UNKNOWN.

The interval is only GREEN from continuous, fresh, complete samples: a gap, a torn
line, an unreadable reading or a stale file is missing evidence, not a quiet stretch.
"""

import importlib.util
import json
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "host_load_interval", REPO / "checks/host-load-interval.py")
interval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(interval)

NOW = 1_800_000_000.0
GOOD = {"available_kb": 20 * 1024 * 1024, "io_avg10": 2.0, "mem_avg10": 0.2}


def rows(count=31, step=60, **overrides):
    out = []
    for index in range(count):
        row = {"at": NOW - (count - 1 - index) * step, **GOOD}
        row.update(overrides)
        out.append(row)
    return out


def test_complete_below_threshold_interval_is_green():
    code, _ = interval.judge(rows(), 0, NOW)
    assert code == interval.OK


def test_a_sample_below_the_availability_limit_is_red():
    # The floor is the same 12 GB headroom gate as the moment reading: the 06:59Z
    # guard trip had 8.6 GB available, which 6 GB would have passed.
    sample = rows()
    sample[10].update({"available_kb": int(8.6 * 1024 * 1024)})
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "8.6 GB" in line, line


def test_a_sample_at_the_availability_floor_is_green():
    sample = rows()
    sample[10].update({"available_kb": 12 * 1024 * 1024})
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.OK, line


def test_one_io_burst_is_not_a_red_interval():
    # 2026-12-12 evening: IO PSI avg10 over 15 in 30 samples, in runs of one to five
    # (concurrent wake I/O across plants), held every 30-minute window RED under the
    # per-sample rule while no window median exceeded 15.
    sample = rows()
    sample[10]["io_avg10"] = 28.0
    code, _ = interval.judge(sample, 0, NOW)
    assert code == interval.OK


def test_sustained_io_above_fifteen_is_red():
    code, line = interval.judge(rows(io_avg10=20.0), 0, NOW)
    assert code == interval.RED and "median 20" in line, line


def test_io_median_at_fifteen_is_green():
    code, _ = interval.judge(rows(io_avg10=15.0), 0, NOW)
    assert code == interval.OK


def test_both_psi_medians_below_threshold_is_green():
    code, _ = interval.judge(rows(io_avg10=15.0, mem_avg10=9.99), 0, NOW)
    assert code == interval.OK

def test_one_memory_psi_burst_is_not_a_red_interval():
    # 2026-12-12: a neighbour cgroup's ten-second reclaim burst (avg10 90) with 20 GB
    # free held the whole 30-minute window RED under the per-sample rule.
    sample = rows()
    sample[10]["mem_avg10"] = 90.0
    code, _ = interval.judge(sample, 0, NOW)
    assert code == interval.OK


def test_sustained_memory_psi_above_ten_is_red():
    code, line = interval.judge(rows(mem_avg10=20.0), 0, NOW)
    assert code == interval.RED and "median 20" in line, line


@pytest.mark.parametrize("overrides", [{"mem_avg10": 20.0}, {"io_avg10": 20.0}])
def test_a_psi_red_names_the_headroom_it_saw(overrides):
    # The tripwire's verdict already separates reclaim from exhaustion; the interval's
    # RED line must let a reader do the same without opening the retained samples.
    sample = rows(**overrides)
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "MemAvailable 20.0 GB" in line, line

@pytest.mark.parametrize("key,over", [("mem_avg10", 10.0), ("io_avg10", 16.0)])
def test_a_sustained_run_under_the_median_is_still_red(key, over):
    # The median is a 50 % step: a window of 31 samples lets a run of six at the limit
    # ride under it (measured 2026-12-13: the RED/GREEN boundary sat exactly at half
    # the samples). The run cap catches that sustained stretch.
    sample = rows()
    for row in sample[10:17]:
        row[key] = over
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "consecutive samples" in line, line


@pytest.mark.parametrize("key,over", [("mem_avg10", 10.0), ("io_avg10", 16.0)])
def test_a_run_at_the_cap_is_not_red(key, over):
    sample = rows()
    for row in sample[10:10 + interval.MAX_PSI_RUN]:
        row[key] = over
    code, _ = interval.judge(sample, 0, NOW)
    assert code == interval.OK

@pytest.mark.parametrize("key,over,low", [("mem_avg10", 10.0, 0.2), ("io_avg10", 16.0, 2.0)])
def test_a_non_limit_sample_resets_the_run(key, over, low):
    # A reader's reset sequence (five at the limit, one quiet, five at the
    # limit): the quiet sample breaks the run, so the cap never sees six in
    # a row and the window stays GREEN. Without the reset the ten high
    # samples would trip it.
    sample = rows()
    for row, value in zip(sample[10:21], [over] * 5 + [low] + [over] * 5):
        row[key] = value
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.OK, line


def test_a_sample_above_the_memory_limit_counts_toward_the_run():
    # A reader's comparison sequence: a trip sample at 20, above the memory
    # limit of 10, counts toward the run (the hit is >=, not ==), so seven
    # samples at or above 10 in a row trip the cap. An equality-only hit
    # would split it into runs of two and four and stay GREEN.
    sample = rows()
    for row, value in zip(sample[10:17], [10.0, 10.0, 20.0, 10.0, 10.0, 10.0, 10.0]):
        row["mem_avg10"] = value
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "consecutive samples" in line, line


def test_a_sample_at_the_io_limit_does_not_count_toward_the_run():
    # The IO hit is strict (> 15, as its median is): six samples at exactly
    # the limit are a run of nothing, unlike memory's >=.
    sample = rows()
    for row in sample[10:16]:
        row["io_avg10"] = 15.0
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.OK, line

def test_a_memory_short_red_names_availability_first():
    sample = rows()
    sample[10].update({"available_kb": 5 * 1024 * 1024, "mem_avg10": 40.0})
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "MemAvailable 5.0 GB" in line and "PSI" not in line, line


def test_memory_psi_below_ten_is_green():
    code, _ = interval.judge(rows(mem_avg10=9.99), 0, NOW)
    assert code == interval.OK
def test_gap_in_samples_is_unknown():
    sample = rows()
    del sample[10:16]  # a 7-minute hole: missing evidence, not a quiet stretch
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.UNKNOWN and "gap" in line


def test_a_file_that_begins_inside_the_window_is_unknown_even_without_gaps():
    # 11 healthy samples 120 s apart ending now: no gap over MAX_GAP_S, but the file is
    # only 20 min old. It never observed the first 10 min of the window, so it is UNKNOWN.
    code, line = interval.judge(rows(count=11, step=120), 0, NOW)
    assert code == interval.UNKNOWN and "begin" in line, line


def test_a_window_starting_with_one_max_gap_is_still_judged():
    # A file older than the window with a leading hole of exactly MAX_GAP_S keeps the
    # old tolerance: the hole is a gap like any other, not an unobserved window.
    sample = rows(count=50, step=60)
    del sample[-25:-20]  # a 5-minute hole just after the window start
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.UNKNOWN and "gap of 360 s" in line, line


def test_stale_file_is_unknown():
    code, line = interval.judge(rows(), 0, NOW + interval.STALE_S + 1)
    assert code == interval.UNKNOWN and "old" in line


def test_unreadable_reading_is_unknown_not_green():
    sample = rows()
    sample[5]["mem_avg10"] = None
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.UNKNOWN and "unreadable" in line


def test_torn_line_is_unknown(tmp_path):
    path = tmp_path / "samples.jsonl"
    path.write_text('{"at": 1, "available_kb": 1}\nnot json\n')
    loaded, torn = interval.load_samples(str(path))
    assert len(loaded) == 1 and torn == 1
    code, _ = interval.judge(loaded, torn, 2.0)
    assert code == interval.UNKNOWN

@pytest.mark.parametrize("field,value", [("io_avg10", "9.2"), ("available_kb", "24"), ("mem_avg10", True)])
def test_a_non_numeric_reading_is_a_malformed_line_not_a_crash(tmp_path, field, value):
    # A string or bool reading reached judge's comparisons and raised TypeError there, so the
    # producer recorded "check exit 1" instead of the honest UNKNOWN the docstring promises.
    path = tmp_path / "samples.jsonl"
    path.write_text(json.dumps({"at": 1, "available_kb": 1, "io_avg10": 1.0, "mem_avg10": 0.1,
                                field: value}) + "\n")
    loaded, torn = interval.load_samples(str(path))
    assert (loaded, torn) == ([], 1)


def test_missing_file_is_unknown(tmp_path):
    loaded, torn = interval.load_samples(str(tmp_path / "absent.jsonl"))
    assert (loaded, torn) == ([], 0)
    assert interval.judge(loaded, torn, NOW)[0] == interval.UNKNOWN


def test_a_low_availability_red_names_anon_and_swap():
    # 2026-12-13: two dips to 8 GB. MemAvailable alone could not say which memory
    # went away; the producer now records anon and swap used beside it.
    sample = rows()
    sample[10].update({"available_kb": int(8.6 * 1024 * 1024),
                       "anon_kb": 5 * 1048576, "swap_used_kb": 2 * 1048576})
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED
    assert "anon 5.0 GB" in line and "swap used 2.0 GB" in line, line


def test_a_low_availability_red_without_the_new_fields_stays_short():
    # Rows recorded before 2026-12-13 carry neither field: print nothing, not a zero.
    sample = rows()
    sample[10].update({"available_kb": int(8.6 * 1024 * 1024)})
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and line.endswith("8.6 GB"), line


def test_a_memory_psi_red_names_the_dominant_cgroup():
    # 2026-12-14 04:31Z: memory PSI peaked at 95.7 with 20.8 GB available, while the
    # cgroup reads put most of the pressure on gk-plants.slice (97.7) and less on
    # mishe-plants.slice (38.4). The RED line must name the largest, not the plant.
    sample = rows(mem_avg10=20.0)
    sample[10]["mem_avg10"] = 95.74
    sample[10]["available_kb"] = int(20.8 * 1024 * 1024)
    sample[10]["holders"] = ("gk-wake@oracle.service 1745 MB (26 pid); slices "
                             "user.slice/user-1000.slice/user@1000.service/gk.slice/gk-plants.slice 95.28, "
                             "user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 26.92")
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "pressure in user.slice/user-1000.slice/user@1000.service/gk.slice/gk-plants.slice (its share of psystem 95.28)" in line, line


def test_a_memory_psi_red_without_holders_stays_short():
    # Older rows carry no holder hint: add nothing rather than a guess.
    code, line = interval.judge(rows(mem_avg10=20.0), 0, NOW)
    assert code == interval.RED and line.endswith("pressure-only)"), line


def test_a_memory_median_red_names_our_slice_from_any_sample():
    # 2026-12-14 20:08Z: the window median REDed and named only gk.slice; the peak
    # sample carried no own-slice reading, but mishe-plants.slice read 12.48 two
    # minutes later. The neighbour exit refuses when our slice is hot anywhere, so
    # the line must show that reading (and its sample), not just the neighbour.
    sample = rows(mem_avg10=20.0)
    for row in sample:
        row["holders"] = ("slices user.slice/user-1000.slice/user@1000.service/gk.slice 89.51, "
                          "user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 0")
    sample[10]["holders"] = ("slices user.slice/user-1000.slice/user@1000.service/gk.slice 89.51, "
                             "user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 12.48")
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED, line
    assert "our slice mishe-plants.slice 12.48 at " in line, line


def test_an_io_psi_red_does_not_claim_a_cgroup():
    # IO pressure is spread across concurrent wake I/O, not one cgroup's MemoryHigh,
    # so only the memory line attributes.
    sample = rows(io_avg10=20.0)
    sample[10]["holders"] = "slices mishe-plants.slice 40.0"
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "pressure in" not in line, line


@pytest.mark.parametrize("key,over,holders", [
    ("mem_avg10", 10.0, "slices user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 19.28"),
    ("io_avg10", 16.0, "slices user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 19.28"),
])
def test_a_sustained_run_red_attributes_memory_only(key, over, holders):
    # 2026-12-14 07:18Z: a 6-sample memory run (median 0.875, 23.6 GB free) woke
    # operator with no cgroup named, while the median RED already attributes.
    # The run line must carry the same attribution for memory only; IO stays
    # unattributed (spread across concurrent wake I/O).
    sample = rows()
    for row in sample[10:17]:
        row[key] = over
    sample[16]["holders"] = holders
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "consecutive samples" in line, line
    if key == "mem_avg10":
        assert "pressure in user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice (its share of psystem 19.28)" in line, line
    else:
        assert "pressure in" not in line, line


def test_a_memory_psi_red_names_the_hottest_unit():
    # 2026-12-14 09:26Z: host memory PSI median 10.655, peak 57.33, 21.5 GB free;
    # the RED named only the parent mishe.slice while mishe-wake@discover carried
    # PSI 23-85 in unit-psi.jsonl. The units segment must surface that unit.
    sample = rows(mem_avg10=20.0)
    sample[10]["mem_avg10"] = 57.33
    sample[10]["holders"] = (
        "mishe-wake@discover.service 1945 MB (9 pid); slices "
        "user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 60.49; "
        "units mishe-wake@discover.service 74.27, mishe-wake@quiet.service 3.0")
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "hottest unit mishe-wake@discover.service memPSI 74.27" in line, line


NEIGHBOUR_HINT = ("slices user.slice/user-1000.slice/user@1000.service/gk.slice/gk-plants.slice 54.6, "
                 "user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 0")


def test_a_neighbour_only_memory_run_is_green():
    # 2026-12-14 13:40-13:54Z: seven consecutive host-PSI samples at 30-48
    # with 20+ GB available, every holder hint naming gk.slice at 38-64 and
    # our slice at 0. The run cap REDed the load gate on a neighbour's
    # reclaim; with proof in every hot sample the window GREENs naming it.
    sample = rows()
    for row in sample[10:17]:
        row["mem_avg10"] = 35.0
        row["holders"] = NEIGHBOUR_HINT
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.OK and "neighbour-memory-only (gk-plants.slice;" in line, line


def test_a_neighbour_only_memory_median_is_green():
    # Sustained median over the limit from the same neighbour-only shape:
    # the median exit flips the same way the run exit does.
    sample = rows(mem_avg10=20.0)
    for row in sample:
        row["holders"] = NEIGHBOUR_HINT
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.OK and "neighbour-memory-only (gk-plants.slice;" in line, line


def test_a_neighbour_run_with_one_unattributed_hot_sample_stays_red():
    # One hot sample carries no slices hint (older row, or the read failed):
    # the proof has a hole, so the window REDs exactly as before.
    sample = rows()
    for row in sample[10:17]:
        row["mem_avg10"] = 35.0
        row["holders"] = NEIGHBOUR_HINT
    sample[13]["holders"] = ""
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "consecutive samples" in line, line


def test_a_neighbour_run_with_our_slice_hot_stays_red():
    # Our slice at the limit in a hot sample: the stall is (also) ours, and
    # the neighbour's share does not excuse the window.
    sample = rows()
    for row in sample[10:17]:
        row["mem_avg10"] = 35.0
        row["holders"] = NEIGHBOUR_HINT
    sample[13]["holders"] = ("slices user.slice/user-1000.slice/user@1000.service/gk.slice/gk-plants.slice 54.6, "
                             "user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 40.0")
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "consecutive samples" in line, line


def test_an_io_run_never_takes_the_neighbour_exit():
    # IO pressure is spread across concurrent wake I/O, not one cgroup's
    # MemoryHigh: even with a neighbour-only memory hint on the same rows,
    # a sustained IO run stays RED.
    sample = rows()
    for row in sample[10:17]:
        row["io_avg10"] = 20.0
        row["holders"] = NEIGHBOUR_HINT
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "consecutive samples" in line, line

IO_NEIGHBOUR_HINT = ("slices-io user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 1, "
                    "user.slice/user-1000.slice/user@1000.service/gk.slice/gk-plants.slice 35")


def test_an_io_median_red_with_neighbour_only_io_is_green():
    # 2026-12-14 19:15Z: host IO PSI 32 with 22 GB free while our slice read
    # 6.7 and gk's renders held the disk. With proof in every hot sample the
    # interval GREENs naming the neighbour instead of failing the load gate.
    sample = rows(io_avg10=20.0)
    for row in sample:
        row["holders"] = IO_NEIGHBOUR_HINT
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.OK and "neighbour-io-only (gk-plants.slice;" in line, line


def test_an_io_red_with_our_slice_hot_stays_red():
    # Our slice above the IO limit in a hot sample: the stall is ours, and a
    # neighbour's share does not excuse the window.
    sample = rows(io_avg10=20.0)
    for row in sample:
        row["holders"] = IO_NEIGHBOUR_HINT
    sample[13]["holders"] = ("slices-io user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 18, "
                             "user.slice/user-1000.slice/user@1000.service/gk.slice/gk-plants.slice 35")
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "median 20" in line, line


def test_an_io_median_red_names_our_slice_from_any_sample():
    # 2026-12-14 20:43Z: the IO median REDed (our slice 22.14 in the trip sample)
    # but the line named only the host reading; the neighbour exit refuses when our
    # slice is hot anywhere, so the line must show that reading and its sample.
    sample = rows(io_avg10=20.0)
    for row in sample:
        row["holders"] = IO_NEIGHBOUR_HINT
    sample[13]["holders"] = ("slices-io user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice 22.14, "
                             "user.slice/user-1000.slice/user@1000.service/gk.slice/gk-plants.slice 35")
    at = time.strftime("%H:%M:%SZ", time.gmtime(sample[13]["at"]))
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED, line
    assert f"our slice mishe-plants.slice 22.14 at {at}" in line, line


def test_an_io_red_without_the_io_slices_segment_stays_red():
    # Older rows carry only the memory `slices` hint; IO cannot be attributed
    # from it, so the RED stands rather than borrowing the memory proof.
    sample = rows(io_avg10=20.0)
    for row in sample:
        row["holders"] = NEIGHBOUR_HINT
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "median 20" in line, line


def test_a_neighbour_median_with_own_slice_absent_stays_red():
    # Truncated proof hole (replayed 2026-12-15): the producer records
    # slices hottest-first, so our near-zero slice can fall off the list
    # when many slices stall hotter. Absence is not quiet — the tripwire
    # fails closed on a missing own slice, and the interval exit must too,
    # otherwise a window GREENs on a hint that never named our slice.
    hint = ("slices user.slice/user-1000.slice/user@1000.service/"
            "gk.slice/gk-plants.slice 54.6")
    sample = rows(mem_avg10=20.0)
    for row in sample:
        row["holders"] = hint
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "median 20" in line, line


def test_a_neighbour_run_with_own_slice_absent_stays_red():
    # Same hole through the run exit: seven hot samples naming only the
    # neighbour slice (own truncated away) must not flip GREEN.
    hint = ("slices user.slice/user-1000.slice/user@1000.service/"
            "gk.slice/gk-plants.slice 54.6")
    sample = rows()
    for row in sample[10:17]:
        row["mem_avg10"] = 35.0
        row["holders"] = hint
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "consecutive samples" in line, line


def test_an_io_median_with_own_slice_absent_stays_red():
    # The IO twin: slices-io naming only gk (own truncated away) is not
    # proof our slice was quiet, so the median RED stands.
    hint = ("slices-io user.slice/user-1000.slice/user@1000.service/"
            "gk.slice/gk-plants.slice 35")
    sample = rows(io_avg10=20.0)
    for row in sample:
        row["holders"] = hint
    code, line = interval.judge(sample, 0, NOW)
    assert code == interval.RED and "median 20" in line, line

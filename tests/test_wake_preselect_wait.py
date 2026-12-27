"""Verdicts for checks/wake-preselect-wait.py: pre-select wait tail."""
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parent.parent / "checks" / "wake-preselect-wait.py"
NOW = 1_797_100_000.0


@pytest.fixture
def pw():
    spec = importlib.util.spec_from_file_location("wake_preselect_wait", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_home(tmp_path, waits, *, outcome=True, select_offset=0.0, window_age=3600.0):
    """A home whose ledger holds one paired wake per wait in ``waits`` seconds."""
    home = tmp_path / ".mishe-tauftauf"
    ledger = home / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    rows = []
    for i, wait in enumerate(waits):
        select_at = NOW - window_age + i
        key_epoch = select_at - wait
        wake = f"wake-genome-{int(key_epoch * 1e9)}"
        rows.append({"event": "select", "role": "genome", "wake": wake,
                     "at": _iso(select_at + select_offset)})
        if outcome:
            rows.append({"event": "outcome", "role": "genome", "wake": wake,
                         # These cases exercise wait thresholds; keep their
                         # selected spans adjacent so they do not imply an
                         # artificial violation of the configured slot cap.
                         "at": _iso(select_at + 1)})
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return home


def test_short_waits_are_green(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 30)
    code, lines = pw.evaluate(home, NOW)
    assert code == 0
    assert any("GREEN" in ln for ln in lines)


def test_baseline_tail_is_amber_not_red(pw, tmp_path):
    # The 2026-12-12 baseline: p90 past 300 s and one wait past 900 s, but
    # nothing near 1800 s and no >=900 s share in the last 100.
    waits = [10.0] * 80 + [400.0] * 15 + [1000.0] + [10.0] * 4
    home = make_home(tmp_path, waits)
    code, lines = pw.evaluate(home, NOW)
    assert code == 1
    assert any("AMBER" in ln for ln in lines)


def test_single_extreme_wait_is_red(pw, tmp_path):
    waits = [10.0] * 29 + [1900.0]
    home = make_home(tmp_path, waits)
    code, lines = pw.evaluate(home, NOW)
    assert code == 2
    assert any("RED" in ln for ln in lines)


def test_many_long_waits_in_recent_100_is_red(pw, tmp_path):
    waits = [10.0] * 90 + [1000.0] * 10
    home = make_home(tmp_path, waits)
    code, lines = pw.evaluate(home, NOW)
    assert code == 2


def test_unpaired_and_none_events_do_not_pair(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 30, outcome=False)
    code, lines = pw.evaluate(home, NOW)
    assert code == 3
    assert any("UNKNOWN" in ln for ln in lines)


def test_too_few_paired_is_unknown(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 5)
    code, _lines = pw.evaluate(home, NOW)
    assert code == 3


def test_missing_ledger_is_unknown(pw, tmp_path):
    home = tmp_path / ".mishe-tauftauf"
    (home / "engine").mkdir(parents=True)
    code, lines = pw.evaluate(home, NOW)
    assert code == 3
    assert any("cannot read routing ledger" in ln for ln in lines)


def test_old_waits_fall_outside_window(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 30, window_age=25 * 3600.0)
    code, _lines = pw.evaluate(home, NOW)
    assert code == 3


def test_paired_waits_uses_first_select_only(pw):
    wake = f"wake-docs-{int((NOW - 1000) * 1e9)}"
    events = [
        {"event": "select", "wake": wake, "at": _iso(NOW - 900)},
        {"event": "fallback", "wake": wake, "at": _iso(NOW - 800)},
        {"event": "select", "wake": wake, "at": _iso(NOW - 700)},
        {"event": "outcome", "wake": wake, "at": _iso(NOW - 100)},
    ]
    paired = pw.paired_waits(events, NOW)
    assert paired == [("docs", 100.0)]


def test_key_span_split_counts_other_spans_at_key(pw):
    # Five wakes select at NOW-2000 and finish at NOW-100; a sixth wake keyed
    # at NOW-1900 started while all five key spans covered that epoch. A
    # seventh, keyed after the five finished, has no other span at its key.
    # Spans are counted at the KEY epoch: a wake keyed while none ran is not
    # reclassified by later starts.
    events = []
    for i in range(5):
        wake = f"wake-docs-{int((NOW - 2000) * 1e9) - i}"
        events.append({"event": "select", "wake": wake, "at": _iso(NOW - 2000)})
        events.append({"event": "outcome", "wake": wake, "at": _iso(NOW - 100)})
    full_wake = f"wake-genome-{int((NOW - 1900) * 1e9)}"
    events.append({"event": "select", "wake": full_wake, "at": _iso(NOW - 1500)})
    events.append({"event": "outcome", "wake": full_wake, "at": _iso(NOW - 1400)})
    free_wake = f"wake-health-{int((NOW - 50) * 1e9)}"
    events.append({"event": "select", "wake": free_wake, "at": _iso(NOW - 40)})
    events.append({"event": "outcome", "wake": free_wake, "at": _iso(NOW - 10)})
    detailed = pw.paired_waits_detailed(events, NOW)
    by_role = {role: (wait, holders, alive, dur) for role, wait, holders, _at, alive, dur in detailed}
    # holders names the OTHER starts covering this key epoch (five queued or
    # running for genome, none for health; its own span is excluded, not
    # counted as 1). alive names the OTHER selected spans at first select:
    # genome selected at NOW-1500 while all five were still running (they
    # finish at NOW-100), so all five count. Post-select duration is outcome
    # minus first select (genome 100 s, health 30 s), independent of the wait.
    assert by_role["genome"] == (400.0, 5.0, 5.0, 100.0)
    assert by_role["health"] == (10.0, 0.0, 0.0, 30.0)


def test_detail_reports_post_select_duration_by_select_span_band(pw, tmp_path):
    # The detail shows pre-select and post-select halves by the other selected
    # spans at first select. A wake has already taken its slot at that point.
    home = make_home(tmp_path, [10.0] * 29 + [1000.0])
    code, lines = pw.evaluate(home, NOW)
    assert any("post-select duration p50 by running band" in ln for ln in lines)
    assert any("wake(s)" in ln for ln in lines if "post-select" in ln)


def test_key_spans_from_key_not_select(pw):
    # A wake that waited 1000 s is counted as a concurrent start for the whole
    # wait: the span opens at the key epoch. Spanning from the select would
    # omit its queued time, so the count is start context, not slot use.
    wake = f"wake-docs-{int((NOW - 1100) * 1e9)}"
    events = [
        {"event": "select", "wake": wake, "at": _iso(NOW - 100)},
        {"event": "outcome", "wake": wake, "at": _iso(NOW - 50)},
    ]
    spans = pw._wake_spans(events, NOW)
    assert spans == [(NOW - 1100, NOW - 50)]


def test_outcome_less_start_is_kept_up_to_its_select_ceiling(pw):
    # A start with no outcome counts only while it could still be running. The
    # select row records the cut the attempt can reach (ceiling_s); a fixed
    # 30-minute bound dropped wakes still inside a 2100 s cap. One at 1900 s
    # with ceiling 2100 stays; the same age without a ceiling does not.
    wake = f"wake-docs-{int((NOW - 2000) * 1e9)}"
    capped = [{"event": "select", "wake": wake, "at": _iso(NOW - 100), "ceiling_s": 2100}]
    assert pw._wake_spans(capped, NOW) == [(NOW - 2000, NOW)]
    uncapped = [{"event": "select", "wake": wake, "at": _iso(NOW - 100)}]
    assert pw._wake_spans(uncapped, NOW) == []


def test_key_span_counts_from_key_but_alive_counts_from_select(pw):
    # Two wakes are keyed long before they select. A third keyed while both
    # key spans cover it but selects after both have ended: the key-span count
    # is 2 (start context; the claim is later), while the selected-span count
    # is 0 because a span only begins at its own select. Counting selected
    # spans from the key would count queued starts as running.
    events = []
    for i in range(2):
        wake = f"wake-docs-{int((NOW - 3000) * 1e9) - i}"
        events.append({"event": "select", "wake": wake, "at": _iso(NOW - 200)})
        events.append({"event": "outcome", "wake": wake, "at": _iso(NOW - 100)})
    third = f"wake-genome-{int((NOW - 2500) * 1e9)}"
    events.append({"event": "select", "wake": third, "at": _iso(NOW - 60)})
    events.append({"event": "outcome", "wake": third, "at": _iso(NOW - 10)})
    detailed = pw.paired_waits_detailed(events, NOW)
    by_role = {role: (holders, alive) for role, _wait, holders, _at, alive, _dur in detailed}
    assert by_role["genome"] == (2.0, 0.0)


def test_detail_splits_wait_by_running_spans_not_key_spans(pw, tmp_path):
    # Five wakes select together and run for an hour; a sixth keys while all
    # five are running, so four others hold slots at its select (it holds the
    # fifth). Its long wait must land in the running band even though its
    # key-span count does not exceed the cap.
    home = tmp_path / ".mishe-tauftauf"
    ledger = home / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    rows = []
    for i in range(5):
        wake = f"wake-docs-{int((NOW - 4000) * 1e9) - i}"
        rows.append({"event": "select", "wake": wake, "at": _iso(NOW - 4000)})
        rows.append({"event": "outcome", "wake": wake, "at": _iso(NOW - 400)})
    late = f"wake-genome-{int((NOW - 3800) * 1e9)}"
    rows.append({"event": "select", "wake": late, "at": _iso(NOW - 1000)})
    rows.append({"event": "outcome", "wake": late, "at": _iso(NOW - 50)})
    # Filler pairs much earlier and short, so they never run beside the five.
    for i in range(20):
        wake = f"wake-docs-{int((NOW - 20000 - i * 100) * 1e9)}"
        rows.append({"event": "select", "wake": wake, "at": _iso(NOW - 19990 - i * 100)})
        rows.append({"event": "outcome", "wake": wake, "at": _iso(NOW - 19970 - i * 100)})
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))
    code, lines = pw.evaluate(home, NOW)
    band = next(ln for ln in lines if "other selected spans at first select" in ln)
    # The late wake waited 2800 s with four others running: it is in the
    # ">= 4" band, not the "other key spans at key" band (which counts only
    # spans above the cap and excludes it).
    assert ">= 4 2800 s (1 wake(s)), 1 waited >= 300 s" in band
    assert "< 4 10 s (25 wake(s)), 0 waited >= 300 s" in band
    assert code in (1, 2)


def _occupancy_rows(now, *, breach=False):
    rows = []
    base = now - 100
    for index in range(20):
        if breach and index < 3:
            start, duration, key_at = base, 10, base - 10 + index
        else:
            start = base + (15 * (index - 2) if breach else 5 * index)
            duration = 5 if breach else 2
            key_at = start - 1
        wake = f"wake-field-review-{int(key_at * 1_000_000_000) + index}"
        rows.extend([
            {"wake": wake, "event": "select", "at": int(start * 1000)},
            {"wake": wake, "event": "outcome", "at": int((start + duration) * 1000)},
        ])
    return rows


def _write_occupancy_ledger(home, rows, slot_max=2):
    home.mkdir(parents=True, exist_ok=True)
    (home / "wake-concurrency.json").write_text(json.dumps({"max": slot_max}) + "\n")
    ledger = home / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_subsecond_overlap_is_not_a_proved_occupancy_or_negative_peak(pw):
    spans = [("a", 100.0, 100.8), ("b", 100.1, 100.9), ("c", 100.2, 100.7)]
    assert pw._occupancy_peak(spans) == 0
    assert pw._occupancy_violations(spans, 2) == []


def test_proved_whole_second_cap_breach_routes_red(pw, tmp_path):
    home = tmp_path / "site"
    _write_occupancy_ledger(home, _occupancy_rows(NOW, breach=True))
    code, lines = pw.evaluate(home, NOW)
    assert code == 2
    assert "slot cap breach" in lines[0]
    assert any("peak 3 of cap 2" in line for line in lines)


@pytest.mark.parametrize("shared,breach", [(2, False), (3, True)])
def test_priority_lane_speaker_is_outside_the_shared_slot_cap(pw, tmp_path, shared, breach):
    # speaker has a dedicated supervisor lane outside wake-concurrency.json, so
    # shared=cap(2) with speaker running is legal; shared=3 is the real breach.
    home = tmp_path / "site"
    rows = _occupancy_rows(NOW)
    base = NOW - 200  # clear of _occupancy_rows' base+5*i spans
    for i in range(shared + 1):
        role = "speaker" if i == shared else "field-review"
        wake = f"wake-{role}-{int((base + i) * 1_000_000_000)}"
        rows.extend([
            {"wake": wake, "role": role, "event": "select", "at": int((base + i) * 1000)},
            {"wake": wake, "role": role, "event": "outcome", "at": int((base + 10) * 1000)},
        ])
    _write_occupancy_ledger(home, rows, slot_max=2)
    code, lines = pw.evaluate(home, NOW)
    assert code == (2 if breach else 0)
    assert any(f"peak {shared} of cap 2" in line for line in lines)
    assert any("slot cap breach" in line for line in lines) == breach
    assert any("no instant above the cap" in line for line in lines) == (not breach)


def test_missing_outcome_stays_unknown_and_is_excluded_from_peak(pw, tmp_path):
    home = tmp_path / "site"
    rows = _occupancy_rows(NOW)
    rows.append({"wake": "wake-field-review-999999999000000000", "event": "select",
                 "at": int((NOW - 20) * 1000)})
    _write_occupancy_ledger(home, rows)
    _code, lines = pw.evaluate(home, NOW)
    assert any("1 selected wake(s) have missing or unusable outcomes" in line for line in lines)


@pytest.mark.parametrize("ledger_text", ["", "{broken\nnot-json\n"])
def test_empty_or_broken_ledger_remains_unknown(pw, tmp_path, ledger_text):
    home = tmp_path / "site"
    ledger = home / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(ledger_text)
    code, lines = pw.evaluate(home, NOW)
    assert code == 3
    assert "UNKNOWN" in lines[0]


def test_mean_span_concurrent_clips_to_window(pw):
    # One span starts 400 s before the window (only its 200 s inside count), one
    # straddles the window end (200 s), one is fully inside (600 s): mean 1000/3600.
    window = 3600.0
    spans = [("old", NOW - 4000, NOW - 3400), ("edge", NOW - 200, NOW + 200),
             ("inside", NOW - 1000, NOW - 400)]
    assert pw._mean_span_concurrent(spans, NOW, window) == pytest.approx(1000 / window)


def test_wait_slot_split_separates_free_slot_waits(pw):
    # Five other select spans are running throughout the first wake's wait, so
    # every slot was held; the second wait runs with only one other span.
    spans = [("a", NOW - 5000, NOW - 4000), ("b", NOW - 5000, NOW - 4000),
             ("c", NOW - 5000, NOW - 4000), ("d", NOW - 5000, NOW - 4000),
             ("e", NOW - 5000, NOW - 4000), ("f", NOW - 900, NOW - 100)]
    paired = [("genome", 600.0, 5.0, NOW - 4400, 5.0, 10.0),
              ("docs", 500.0, 1.0, NOW - 400, 1.0, 10.0),
              ("pub", 100.0, 0.0, NOW - 300, 0.0, 10.0)]
    never_full, was_full, began_free = pw._wait_slot_split(paired, spans, slot_max=5)
    assert was_full == [600.0]
    assert never_full == [500.0]
    # The 500 s wait started while only one other span ran: it is the class that
    # waited with free slots, not a start queued behind a full set.
    assert began_free == [500.0]


def test_handoff_share_compares_select_to_a_span_end(pw):
    # A long wait selects one second after a span ends (a handoff); a long wait
    # that selects with no recent end is not one; a short wait right after an
    # end counts in the short class only.
    spans = [("a", NOW - 5000, NOW - 4000)]
    paired = [("genome", 900.0, 0.0, NOW - 3999, 0.0, 10.0),
              ("docs", 700.0, 0.0, NOW - 3000, 0.0, 10.0),
              ("pub", 10.0, 0.0, NOW - 1000, 0.0, 10.0)]
    assert pw._handoff_share(paired, spans) == (1, 0)
    paired.append(("senses", 5.0, 0.0, NOW - 3998, 0.0, 10.0))
    assert pw._handoff_share(paired, spans) == (1, 1)


def test_handoff_by_class_separates_queue_handoffs_from_slot_waits(pw):
    # Four spans run NOW-3500..NOW-3000 and one NOW-6000..NOW-3400. The first long
    # wait runs with only those four (never a full set of five) and selects one
    # second after their end: a queue handoff. The second long wait starts while
    # all five run (full set) and selects later: a slot wait. A short wait is
    # ignored by the split.
    spans = [("a", NOW - 6000, NOW - 3400), ("b", NOW - 3500, NOW - 3000),
             ("c", NOW - 3500, NOW - 3000), ("d", NOW - 3500, NOW - 3000),
             ("e", NOW - 3500, NOW - 3000)]
    paired = [("docs", 300.0, 0.0, NOW - 2999, 0.0, 10.0),
              ("pub", 2000.0, 0.0, NOW - 3100, 0.0, 10.0),
              ("health", 5.0, 0.0, NOW - 2995, 0.0, 10.0)]
    classes = pw._wait_slot_classes(paired, spans, slot_max=5)
    assert [kind for _index, kind, _free in classes] == ["never-full", "full"]
    assert pw._handoff_by_class(paired, spans, classes) == {
        "never-full": [1, 1], "full": [0, 1]}


def test_detail_reports_long_waits_by_slot_fullness(pw, tmp_path):
    home = make_home(tmp_path, [600.0] * 25)
    code, lines = pw.evaluate(home, NOW)
    assert code != 3
    line = next(line for line in lines if line.startswith("pre-select long waits"))
    # Each wake's outcome is one second after its select, so no two spans overlap.
    assert "never full 25 wake(s)" in line
    assert "full at some instant 0 wake(s)" in line
    assert "began with a free slot 25 wake(s)" in line


def test_occupancy_at_counts_only_spans_covering_the_whole_second(pw):
    spans = [("a", 100.0, 110.0), ("sub", 105.5, 106.0), ("c", 108.0, 120.0)]
    # The sub-second span covers no whole second and never counts (the same
    # rule as _occupancy_counts, so a fast wake cannot inflate the count).
    assert pw._occupancy_at([105.0, 106.0, 108.0, 110.0], spans) == [1, 1, 2, 1]
    assert pw._occupancy_at([], spans) == []
    assert pw._occupancy_at([105.0], []) == []


def test_occupancy_when_waiting_separates_a_full_set_from_a_free_slot(pw):
    # Four other spans cover the first long wait's select minute, so that wake
    # waited with every slot held; the second long wait is 30 s past the last
    # span end and had a slot open. The short wait is reported separately.
    spans = [("a", NOW - 6000, NOW - 500), ("b", NOW - 6000, NOW - 500),
             ("c", NOW - 6000, NOW - 500), ("d", NOW - 6000, NOW - 500)]
    paired = [("genome", 600.0, 0.0, NOW - 520, 0.0, 10.0),
              ("docs", 500.0, 0.0, NOW - 400, 0.0, 10.0),
              ("pub", 10.0, 0.0, NOW - 200, 0.0, 10.0)]
    long_occ, short_occ = pw._occupancy_when_waiting(paired, spans, slot_max=5)
    assert long_occ == [4, 0]
    assert short_occ == [0]


def test_detail_names_a_long_wait_that_had_a_slot_open(pw, tmp_path):
    # Ten long waits select 30 s after the only other span ends, with four
    # holder spans covering the earlier ones: the detail must say some long
    # waits had a slot open instead of calling the mean serialization.
    home = make_home(tmp_path, [600.0] * 10 + [5.0] * 15)
    code, lines = pw.evaluate(home, NOW)
    assert code != 3
    band = next(line for line in lines if line.startswith("selected wakes running 30 s before"))
    assert "had a slot open at that instant" in band
    assert "of 10 long pre-select wait(s)" in band


def test_release_burst_split_counts_only_starts_right_after_a_release(pw):
    releases = [1000.0, 5000.0]
    paired = [
        ("genome", 400.0, 0.0, 1100.0, 0.0, 10.0),   # epoch 700: before the release, other
        ("docs", 300.0, 0.0, 5300.0, 0.0, 10.0),     # epoch 5000: inside 120 s of 5000, burst
        ("pub", 10.0, 0.0, 5230.0, 0.0, 10.0),       # epoch 5220: 230 s past release, other
        ("health", 10.0, 0.0, 1120.0, 0.0, 10.0),    # epoch 1110: 110 s past 1000, burst
    ]
    burst, other = pw._release_burst_split(paired, releases)
    assert burst == [10.0, 300.0]
    assert other == [10.0, 400.0]
    assert pw._release_burst_split(paired, []) == ([], [])


def test_release_batches_group_waits_by_release_and_show_batch_size(pw):
    releases = [1000.0, 5000.0]
    paired = [
        ("genome", 10.0, 0.0, 1120.0, 0.0, 10.0),    # epoch 1110: 110 s past 1000, batch 1
        ("docs", 400.0, 0.0, 1700.0, 0.0, 10.0),     # epoch 1300: 300 s past 1000, other
        ("pub", 500.0, 0.0, 5600.0, 0.0, 10.0),      # epoch 5100: 100 s past 5000, batch 2
        ("health", 100.0, 0.0, 5200.0, 0.0, 10.0),   # epoch 5100: 100 s past 5000, batch 2
        ("network", 10.0, 0.0, 9100.0, 0.0, 10.0),   # epoch 9090: no release before it
    ]
    assert pw._release_batches(paired, releases) == [[10.0], [100.0, 500.0]]
    assert pw._release_batches(paired, []) == []


def test_delivery_releases_reads_only_delivered_records_in_window(pw, tmp_path):
    home = tmp_path / ".mishe-tauftauf"
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / "a.json").write_text(json.dumps({"phase": "delivered", "delivered_at": NOW - 100}))
    (releases / "b.json").write_text(json.dumps({"phase": "delivered", "delivered_at": NOW - 200}))
    (releases / "c.json").write_text(json.dumps({"phase": "check-failed", "delivered_at": NOW - 50}))
    (releases / "d.json").write_text(json.dumps({"phase": "delivered", "delivered_at": NOW - 90000}))
    (releases / "bad.json").write_text("{not json")
    assert pw._delivery_releases(home, NOW) == [NOW - 200, NOW - 100]
    assert pw._delivery_releases(tmp_path / "missing", NOW) == []


def test_delivery_holds_reads_lock_wait_windows_of_delivered_records(pw, tmp_path):
    home = tmp_path / ".mishe-tauftauf"
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / "a.json").write_text(json.dumps({
        "phase": "delivered", "delivered_at": NOW - 50,
        "lock_wait": {"hold_started_at": NOW - 500, "acquired_at": NOW - 60}}))
    (releases / "b.json").write_text(json.dumps({
        "phase": "delivered", "delivered_at": NOW - 100,
        "lock_wait": {"hold_started_at": NOW - 700, "acquired_at": NOW - 120}}))
    (releases / "c.json").write_text(json.dumps({
        "phase": "check-failed", "delivered_at": NOW - 50,
        "lock_wait": {"hold_started_at": NOW - 500, "acquired_at": NOW - 60}}))
    (releases / "d.json").write_text(json.dumps({
        "phase": "delivered", "delivered_at": NOW - 50,
        "lock_wait": {"hold_started_at": NOW - 50, "acquired_at": NOW - 40}}))
    (releases / "e.json").write_text(json.dumps({
        "phase": "delivered", "delivered_at": NOW - 90000,
        "lock_wait": {"hold_started_at": NOW - 90500, "acquired_at": NOW - 90060}}))
    assert pw._delivery_holds(home, NOW) == [(NOW - 700, NOW - 100), (NOW - 500, NOW - 50)]
    assert pw._delivery_holds(tmp_path / "missing", NOW) == []


def test_hold_overlap_split_separates_fenced_long_waits(pw):
    holds = [(1000.0, 1600.0)]
    paired = [
        ("genome", 400.0, 0.0, 1700.0, 0.0, 10.0),   # 1300..1700 overlaps
        ("docs", 350.0, 0.0, 1400.0, 0.0, 10.0),     # 1050..1400 overlaps
        ("pub", 350.0, 0.0, 2500.0, 0.0, 10.0),      # 2150..2500 outside
        ("health", 100.0, 0.0, 1200.0, 0.0, 10.0),   # short, ignored
    ]
    inside, outside = pw._hold_overlap_split(paired, holds)
    assert inside == [350.0, 400.0]
    assert outside == [350.0]
    assert pw._hold_overlap_split(paired, []) == ([], [350.0, 350.0, 400.0])


def test_detail_reports_release_burst_wait_against_other_starts(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 30)
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    ledger = (home / "engine" / "routing-ledger.jsonl").read_text().splitlines()
    last_epoch = json.loads(ledger[-2])["wake"].rsplit("-", 1)[1]
    release_at = int(last_epoch) / 1e9 - 0.5
    (releases / "a.json").write_text(json.dumps({"phase": "delivered", "delivered_at": release_at}))
    code, lines = pw.evaluate(home, NOW)
    assert code == 0
    band = next(line for line in lines if line.startswith("starts within 120 s of a delivery"))
    assert "1 of 30 paired wakes" in band
    assert "against other starts" in band


def test_detail_reports_release_batch_shape(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 29 + [400.0])
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    ledger = (home / "engine" / "routing-ledger.jsonl").read_text().splitlines()
    last_epoch = json.loads(ledger[-2])["wake"].rsplit("-", 1)[1]
    release_at = int(last_epoch) / 1e9 - 0.5
    (releases / "a.json").write_text(json.dumps({"phase": "delivered", "delivered_at": release_at}))
    code, lines = pw.evaluate(home, NOW)
    assert code == 0
    band = next(line for line in lines if line.startswith("release batches:"))
    assert "1 release(s) started 1 paired wake(s) (mean 1.0, max 1 per release)" in band
    assert "per release mean 0.0 selected within 60 s, 1.0 queued longer, 1.0 waited >= 300 s" in band


def test_admission_hold_split_separates_fenced_waits(pw):
    records = [
        ("wake-genome-1000000000000000000", "genome", 0.0, 2000.0, 2000.0, 2100.0),
        ("wake-docs-1000000000000000000", "docs", 0.0, 1500.0, 1500.0, 1600.0),
        ("wake-pub-1000000000000000000", "pub", 0.0, 900.0, 900.0, 1000.0),
        ("wake-health-1000000000000000000", "health", 0.0, 500.0, 500.0, 600.0),
    ]
    clocks = {
        "wake-genome-1000000000000000000": 1200.0,  # 1200..2000 overlaps the hold
        "wake-docs-1000000000000000000": 1300.0,    # 1300..1500 overlaps
        "wake-pub-1000000000000000000": 900.0,      # 900..900 does not overlap
        "wake-health-1000000000000000000": 0.0,     # 0..500 ends before the hold
    }
    inside, outside = pw._admission_hold_split(records, clocks, [(1100.0, 1700.0)])
    assert inside == [200.0, 800.0]
    assert outside == [0.0, 500.0]
    inside, outside = pw._admission_hold_split(records, clocks, [])
    assert inside == [] and outside == [0.0, 200.0, 500.0, 800.0]


def test_hold_union_merges_and_clips_to_window(pw):
    holds = [(100.0, 300.0), (250.0, 400.0), (1000.0, 1200.0), (5000.0, 6000.0)]
    covered, merged = pw._hold_union(holds, 5200.0, window_s=1000.0)
    # Window is 4200..5200: only 5000..5200 survives the clip.
    assert merged == [(5000.0, 5200.0)]
    assert covered == 200.0
    covered, merged = pw._hold_union(holds, 5000.0, window_s=10_000.0)
    assert merged == [(100.0, 400.0), (1000.0, 1200.0)]
    assert covered == 500.0


def test_hold_phase_split_medians_and_early_fence(pw, tmp_path):
    home = tmp_path / ".mishe-tauftauf"
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / "a.json").write_text(json.dumps({
        "phase": "delivered", "created_at": NOW - 2000, "waiting_since": NOW - 1800,
        "delivered_at": NOW - 200,
        "lock_wait": {"hold_started_at": NOW - 2000, "acquired_at": NOW - 400}}))
    (releases / "b.json").write_text(json.dumps({
        "phase": "delivered", "created_at": NOW - 3000, "waiting_since": NOW - 2800,
        "delivered_at": NOW - 1500,
        "lock_wait": {"hold_started_at": NOW - 2700, "acquired_at": NOW - 1600}}))
    (releases / "c.json").write_text(json.dumps({
        "phase": "check-failed", "created_at": NOW - 1000, "waiting_since": NOW - 900,
        "delivered_at": NOW - 100,
        "lock_wait": {"hold_started_at": NOW - 1000, "acquired_at": NOW - 200}}))
    (releases / "d.json").write_text(json.dumps({
        "phase": "delivered", "created_at": NOW - 100, "waiting_since": NOW - 90,
        "delivered_at": NOW - 10, "lock_wait": {}}))
    split = pw._hold_phase_split(home, NOW)
    assert split["n"] == 2
    assert split["check"] == [200.0, 200.0]
    assert split["drain"] == [1200.0, 1400.0]
    assert split["activate"] == [100.0, 200.0]
    assert split["early_fenced"] == 1  # a held at created_at; b's fence started 300 s later


def test_detail_reports_hold_phase_split(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 30)
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / "a.json").write_text(json.dumps({
        "phase": "delivered", "created_at": NOW - 1000, "waiting_since": NOW - 750,
        "delivered_at": NOW - 100,
        "lock_wait": {"hold_started_at": NOW - 1000, "acquired_at": NOW - 150}}))
    code, lines = pw.evaluate(home, NOW)
    assert code == 0
    phase = next(line for line in lines if line.startswith("promotion hold phase split:"))
    assert "1 delivered release(s), check p50 250 s" in phase
    assert "drain-wait for running wakes p50 600 s" in phase
    assert "activation p50 50 s" in phase
    assert "1 of 1" in phase


def test_detail_reports_admission_hold_split_and_coverage(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 30)
    rows = [json.loads(line) for line in
            (home / "engine" / "routing-ledger.jsonl").read_text().splitlines()]
    wakes = home / "wakes"
    wakes.mkdir(parents=True)
    select_rows = [r for r in rows if r["event"] == "select"]
    epochs = [int(r["wake"].rsplit("-", 1)[1]) / 1e9 for r in select_rows]
    for index, row in enumerate(select_rows):
        requested = epochs[index] - (400.0 if index == 0 else 0.0)
        (wakes / f"{row['wake']}.work-start.json").write_text(json.dumps({
            "wake_key": row["wake"], "role": "genome", "started_at": epochs[index],
            "requested_at": requested}))
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    # The first wake's 400 s wait overlaps a 1000 s hold; the others have no wait.
    (releases / "a.json").write_text(json.dumps({
        "phase": "delivered", "delivered_at": epochs[0] - 50,
        "lock_wait": {"hold_started_at": epochs[0] - 900, "acquired_at": epochs[0] - 100}}))
    code, lines = pw.evaluate(home, NOW)
    assert code == 0
    split = next(line for line in lines if line.startswith(
        "request-to-admission wait by promotion hold overlap"))
    assert "1 of 30 wake(s) overlap a hold" in split
    assert "outside holds 29" in split
    coverage = next(line for line in lines if line.startswith("promotion hold coverage:"))
    assert "1 hold window(s)" in coverage
    assert "p50 850 s" in coverage
    assert "waits in place for the release" in coverage


def test_max_slot_occupancy_counts_peak_over_interval(pw):
    spans = [("wake-a", 100.0, 200.0), ("wake-b", 150.0, 250.0),
             ("wake-c", 200.0, 300.0)]
    assert pw._max_slot_occupancy(spans, 0.0, 50.0) == 0
    assert pw._max_slot_occupancy(spans, 100.0, 200.0) == 2
    # One span ends as another starts: half-open spans do not peak twice at once.
    assert pw._max_slot_occupancy(spans, 200.0, 250.0) == 2
    # The interval is clipped to [start, end).
    assert pw._max_slot_occupancy(spans, 100.0, 120.0) == 1


def test_admission_slot_split_separates_hold_full_and_free(pw):
    records = [
        ("wake-a-1", "genome", 0.0, 500.0, 500.0, 600.0),
        ("wake-b-1", "docs", 0.0, 1500.0, 1500.0, 1600.0),
        ("wake-c-1", "pub", 0.0, 2500.0, 2500.0, 2600.0),
        ("wake-d-1", "health", 0.0, 3100.0, 3100.0, 3200.0),
    ]
    clocks = {"wake-a-1": 0.0, "wake-b-1": 1000.0,
              "wake-c-1": 2000.0, "wake-d-1": 3000.0}
    holds = [(400.0, 450.0)]
    spans = [("wake-x", 1200.0, 1300.0), ("wake-y", 1250.0, 1350.0),
             ("wake-z", 2200.0, 2300.0)]
    split = pw._admission_slot_split(records, clocks, holds, spans, slot_max=2,
                                     long_s=300.0)
    assert split == {"inside_hold": [500.0], "full": [500.0],
                     "never_full": [500.0]}
    # Without a readable hold the fenced wait falls into the slot split.
    split = pw._admission_slot_split(records, clocks, [], spans, slot_max=2,
                                     long_s=300.0)
    assert split == {"inside_hold": [], "full": [500.0],
                     "never_full": [500.0, 500.0]}


def test_slot_full_fraction_measures_binding_duration_not_instant(pw):
    # Two slots held 0-10, 100-110, and 4-6 (overlapping 0-10): full 0-10 of a 0-20 wait.
    spans = [("w1", 0.0, 10.0), ("w2", 0.0, 10.0), ("w3", 100.0, 110.0),
             ("w4", 100.0, 110.0), ("w5", 4.0, 6.0)]
    assert pw._slot_full_fraction(spans, 0.0, 20.0, slot_max=2) == 0.5
    assert pw._slot_full_fraction(spans, 0.0, 10.0, slot_max=2) == 1.0
    assert pw._slot_full_fraction(spans, 10.0, 20.0, slot_max=2) == 0.0
    assert pw._slot_full_fraction(spans, 5.0, 5.0, slot_max=2) == 0.0


def test_outside_hold_full_fractions_skips_held_and_short_waits(pw):
    records = [
        ("wake-a-1", "genome", 0.0, 500.0, 500.0, 600.0),
        ("wake-b-1", "docs", 0.0, 600.0, 600.0, 700.0),
        ("wake-c-1", "pub", 100.0, 200.0, 200.0, 300.0),
    ]
    clocks = {"wake-a-1": 0.0, "wake-b-1": 0.0, "wake-c-1": 100.0}
    holds = [(550.0, 650.0)]
    spans = [("x", 0.0, 250.0), ("y", 0.0, 250.0)]
    # wake-a full for 250/500 = 0.5; wake-b overlaps the hold; wake-c is short (100 s).
    fractions = pw._outside_hold_full_fractions(records, clocks, holds, spans,
                                                 slot_max=2, long_s=300.0)
    assert fractions == pytest.approx([0.5])


def test_detail_reports_admission_long_wait_split(pw, tmp_path):
    home = make_home(tmp_path, [10.0] * 30)
    ledger = home / "engine" / "routing-ledger.jsonl"
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    select_rows = [r for r in rows if r["event"] == "select"]
    epochs = [int(r["wake"].rsplit("-", 1)[1]) / 1e9 for r in select_rows]
    wakes = home / "wakes"
    wakes.mkdir(parents=True)
    for index, row in enumerate(select_rows):
        requested = epochs[index] - (500.0 if index == 0 else 0.0)
        if index == 1:
            requested = epochs[index] - 600.0  # overlaps the hold below
        (wakes / f"{row['wake']}.work-start.json").write_text(json.dumps({
            "wake_key": row["wake"], "role": "genome", "started_at": epochs[index],
            "requested_at": requested}))
    # Five selected spans cover wake 0's admission wait, so all shared slots
    # read as held for config cap 5.
    extra = []
    for i in range(5):
        wake = f"wake-genome-{int((NOW - 4060 + i) * 1e9)}"
        extra.append({"event": "select", "role": "genome", "wake": wake,
                      "at": _iso(NOW - 4050)})
        extra.append({"event": "outcome", "role": "genome", "wake": wake,
                      "at": _iso(NOW - 3700)})
    ledger.write_text(ledger.read_text() + "".join(
        json.dumps(row) + "\n" for row in extra))
    releases = home / "work" / "releases"
    releases.mkdir(parents=True)
    (releases / "a.json").write_text(json.dumps({
        "phase": "delivered", "delivered_at": NOW - 4130,
        "lock_wait": {"hold_started_at": NOW - 4300, "acquired_at": NOW - 4140}}))
    code, lines = pw.evaluate(home, NOW)
    assert code == 0
    band = next(line for line in lines
                if line.startswith("request-to-admission long waits"))
    assert "request-to-admission long waits (300 s+): 2" in band
    assert "inside a promotion hold 1 (p50 600 s)" in band
    assert "outside a hold 1 (full at some instant 1, never full 0" in band


def test_detail_reports_request_to_admission_wait_from_work_request_clock(pw, tmp_path):
    # wake.py refreshes the key epoch to admission time after a hold or slot wait, so
    # key-to-select misses that wait. The work record's request clock carries it; one
    # wake here waited 400 s before admission, the rest none.
    home = make_home(tmp_path, [10.0] * 30)
    rows = [json.loads(line) for line in
            (home / "engine" / "routing-ledger.jsonl").read_text().splitlines()]
    wakes = home / "wakes"
    wakes.mkdir(parents=True)
    for index, row in enumerate(r for r in rows if r["event"] == "select"):
        epoch = int(row["wake"].rsplit("-", 1)[1]) / 1e9
        requested = epoch - (400.0 if index == 0 else 0.0)
        (wakes / f"{row['wake']}.work-start.json").write_text(json.dumps({
            "wake_key": row["wake"], "role": "genome", "started_at": epoch,
            "requested_at": requested}))
    code, lines = pw.evaluate(home, NOW)
    assert code == 0
    band = next(line for line in lines if line.startswith("request-to-admission wait"))
    assert "30 of 30 paired wake(s) have a request clock" in band
    assert "p50 0 s" in band and "max 400 s" in band
    # Older records without requested_at fall back to started_at as the request clock.
    (wakes / f"{rows[0]['wake']}.work-start.json").write_text(json.dumps({
        "wake_key": rows[0]["wake"], "role": "genome",
        "started_at": int(rows[0]["wake"].rsplit("-", 1)[1]) / 1e9 - 250.0}))
    code, lines = pw.evaluate(home, NOW)
    band = next(line for line in lines if line.startswith("request-to-admission wait"))
    assert "max 250 s" in band


def test_detail_reports_slot_hours_per_candidate(pw, tmp_path):
    # One 900 s attempt and one 100 s attempt on the same key: the band names the
    # key with their total hold in hours, so a queue reader sees who took the slots.
    home = tmp_path / ".mishe-tauftauf"
    ledger = home / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    rows = []
    for i in range(20):
        select_at = NOW - 3600 + i
        wake = f"wake-genome-{int(select_at * 1e9)}"
        rows.append({"event": "select", "role": "genome", "wake": wake, "key": "omp:free:-",
                     "at": _iso(select_at)})
        rows.append({"event": "outcome", "role": "genome", "wake": wake, "key": "omp:free:-",
                     "outcome": "yielded", "at": _iso(select_at + (900 if i == 0 else 100))})
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))
    code, lines = pw.evaluate(home, NOW)
    assert code != 3
    band = next(line for line in lines if line.startswith("slot-hours by candidate"))
    assert "omp:free:- 0.8 h" in band


def test_pressure_windows_from_edges_with_recovery(pw, tmp_path):
    home = tmp_path / ".mishe-tauftauf"
    (home / "signals").mkdir(parents=True)
    edges = [
        {"at": NOW - 1000, "name": "host-load-headroom", "state": "OK", "value": "RED"},
        {"at": NOW - 900, "name": "host-load-headroom", "state": "OK", "value": "GREEN"},
        {"at": NOW - 500, "name": "plant-cpu-throttle", "state": "UNKNOWN", "value": None},
        {"at": NOW - 400, "name": "plant-cpu-throttle", "state": "OK", "value": "GREEN"},
        {"at": NOW - 800, "name": "footprint", "state": "OK", "value": "RED"},
    ]
    path = home / "signals" / "edges.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in edges))
    # A non-GREEN edge opens pressure through the next GREEN edge plus the 180 s
    # recovery; UNKNOWN is non-GREEN too; unrelated signals and non-edge rows are ignored.
    assert pw._pressure_windows(home, NOW) == [
        (NOW - 1000, NOW - 720), (NOW - 500, NOW - 220)]
    # A start-ledger recovery marker (wake.py reopens recovery when a wake that entered
    # under pressure finishes after the earlier window lapsed) adds its own 180 s window.
    (home / "wake-start-ledger.json").write_text(json.dumps({
        "_pressure_hold_last": NOW - 300, "_pressure_last": NOW - 900}))
    assert pw._pressure_windows(home, NOW) == [
        (NOW - 1000, NOW - 720), (NOW - 500, NOW - 120)]
    # An open non-GREEN reading stays in effect through now (plus recovery).
    path.write_text(path.read_text() + json.dumps(
        {"at": NOW - 100, "name": "host-load-headroom", "state": "OK", "value": "RED"}) + "\n")
    assert pw._pressure_windows(home, NOW)[-1] == (NOW - 100, NOW + 180)
    # An unreadable edge log is UNKNOWN, not "no pressure".
    path.unlink()
    assert pw._pressure_windows(home, NOW) is None


def test_detail_reports_pressure_cap_overlap(pw, tmp_path):
    home = tmp_path / ".mishe-tauftauf"
    ledger = home / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    rows = []

    def paired(epoch: float, select_at: float, outcome_at: float) -> None:
        wake = f"wake-genome-{int(epoch * 1e9)}"
        rows.append({"event": "select", "role": "genome", "wake": wake, "at": _iso(select_at)})
        rows.append({"event": "outcome", "role": "genome", "wake": wake, "at": _iso(outcome_at)})

    for i in range(28):
        paired(NOW - 7000 + i, NOW - 7000 + i, NOW - 6999 + i)
    # Long wait 0: requested NOW-6000, admitted NOW-5600; a pressure episode runs from
    # NOW-5900 with GREEN at NOW-5750 (recovery to NOW-5570), and one closed shared span
    # covers NOW-5850..NOW-5800 inside that pressure overlap.
    paired(NOW - 5600, NOW - 5600, NOW - 5500)
    paired(NOW - 5850, NOW - 5850, NOW - 5800)
    # Long wait 1: requested NOW-4000, admitted NOW-3600, no pressure window.
    paired(NOW - 3600, NOW - 3600, NOW - 3500)
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))
    wakes = home / "wakes"
    wakes.mkdir(parents=True)
    for wake, requested, started in (
            (f"wake-genome-{int((NOW - 5600) * 1e9)}", NOW - 6000, NOW - 5600),
            (f"wake-genome-{int((NOW - 3600) * 1e9)}", NOW - 4000, NOW - 3600)):
        (wakes / f"{wake}.work-start.json").write_text(json.dumps({
            "wake_key": wake, "role": "genome", "requested_at": requested,
            "started_at": started}))
    (home / "signals").mkdir(parents=True)
    (home / "signals" / "edges.jsonl").write_text("".join(json.dumps(row) + "\n" for row in [
        {"at": NOW - 5900, "name": "host-load-headroom", "state": "OK", "value": "RED"},
        {"at": NOW - 5750, "name": "host-load-headroom", "state": "OK", "value": "GREEN"},
    ]))
    code, lines = pw.evaluate(home, NOW)
    assert code == 0
    band = next(line for line in lines if line.startswith("host-pressure cap overlap"))
    assert "1 of 2 outside-hold long waits overlap a pressure window" in band
    assert "at least one shared slot was held during the pressure overlap for 1 of 1" in band
    assert "never-full-at-cap-5 waits, 1 overlap pressure and 1 outside" in band

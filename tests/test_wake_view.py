"""tools/wake_view.py: wake durations are measured or UNKNOWN, never invented.

A view that reports zero for a torn ledger would understate wake time exactly
where delivery_view once hid quiet fences behind an exact-zero test. These
tests pin pairing, the unpaired UNKNOWN, class alignment with wake-waste and
the nearest-rank summary.
"""
import calendar
import importlib.util
import json
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wake_view", REPO / "tools" / "wake_view.py")
view = importlib.util.module_from_spec(spec)
spec.loader.exec_module(view)

NOW = calendar.timegm(time.strptime("2026-11-20T03:42:00Z", "%Y-%m-%dT%H:%M:%SZ"))


def ev(event, at, wake="w1", outcome="", reason="", role="docs", key="k1"):
    return {"event": event, "at": at, "wake": wake, "outcome": outcome,
            "reason": reason, "role": role, "key": key}


def test_duration_uses_the_first_select_on_a_fallthrough():
    events = [ev("select", NOW - 600), ev("select", NOW - 300), ev("outcome", NOW, outcome="yielded")]
    s = view.evaluate(events, NOW, 86400)
    assert s["outcomes"] == 1
    assert s["durations"]["n"] == 1
    assert s["durations"]["mean"] == 600.0
    assert s["unpaired"] == 0


def test_an_unpaired_outcome_is_unknown_not_a_zero_duration():
    events = [ev("outcome", NOW - 60, outcome="timeout", reason="exceeded 2100s (hard cap)")]
    s = view.evaluate(events, NOW, 86400)
    assert s["outcomes"] == 1
    assert s["durations"] == {}
    assert s["unpaired"] == 1
    text = view.render(Path("/nope"), 86400, NOW, events, s)
    assert "durations measured 0, UNKNOWN 1" in text
    assert "wake duration  UNKNOWN" in text


def test_classes_align_with_wake_waste():
    assert view.classify("yielded", "") == "yielded"
    assert view.classify("timeout", "exceeded 2100s (hard cap)") == "hard cap"
    assert view.classify("timeout", "exceeded 1800s (no output for 180s)") == "no output"
    assert view.classify("timeout", "silent 600s before the 1800s deadline (no live child)") == "silent stall"
    assert view.classify("timeout", "tool wait ran past 300s grace with a live child") == "tool wait past grace"
    assert view.classify("timeout", "context overflow: prompt exceeds the available context") == "context overflow"
    assert view.classify("no yield (exit 1)", "") == "no yield"


def test_recorded_cut_is_the_primary_classification():
    # The cut kind is the bound that ended the run; the reason text can name another boundary.
    assert view.classify("timeout", "hard cap reached before output", "first_output") == "no first output"
    assert view.classify("timeout", "exceeded 2100s", "hard_cap") == "hard cap"
    assert view.classify("timeout", "exceeded 1800s (no output for 300s)", "tool_wait_grace") == "tool wait past grace"


def test_missing_or_unknown_cut_falls_back_to_reason_text():
    assert view.classify("timeout", "exceeded 2100s (hard cap)") == "hard cap"
    assert view.classify("timeout", "no first output within 120s", "future_cut") == "no first output"


def test_decode_keeps_the_cut_kind():
    line = json.dumps({"at": "2026-11-20T03:41:00Z", "event": "outcome", "wake": "w1",
                       "outcome": "timeout", "reason": "opaque", "cut": "first_output"})
    ev = view.decode(line)
    assert ev["cut"] == "first_output"
    assert view.classify(ev["outcome"], ev["reason"], ev["cut"]) == "no first output"

def test_a_pre_deadline_silent_stall_is_not_counted_as_a_generic_timeout():
    # The reason distinguishes a quiet cut from a run that used its slot; the class must too,
    # or the view and wake-waste disagree about the same ledger row.
    silent = ev("select", NOW - 660, "s"), ev("outcome", NOW, "s", "timeout",
                                             "silent 600s before the 1800s deadline (no live child)")
    spent = ev("select", NOW - 1800, "t"), ev("outcome", NOW, "t", "timeout", "exceeded 1800s")
    s = view.evaluate([*silent, *spent], NOW, 86400)
    assert s["by_class"]["silent stall"]["n"] == 1
    assert s["by_class"]["timeout"]["n"] == 1


def test_hard_cap_rate_is_reported_by_class_and_role():
    events = [
        ev("select", NOW - 2100, "h"), ev("outcome", NOW, "h", "timeout", "exceeded 2100s (hard cap)", "pub"),
        ev("select", NOW - 120, "y"), ev("outcome", NOW, "y", "yielded", "", "genome"),
    ]
    s = view.evaluate(events, NOW, 86400)
    assert s["by_class"]["hard cap"]["n"] == 1
    assert s["by_class"]["yielded"]["n"] == 1
    assert s["by_role"]["pub"]["mean"] == 2100.0
    text = view.render(Path("/nope"), 86400, NOW, events, s)
    assert "hard cap" in text and "pub" in text


def test_old_outcomes_are_outside_the_window_but_their_later_select_is_not():
    events = [ev("select", NOW - 7200), ev("outcome", NOW - 7100, outcome="yielded")]
    assert view.evaluate(events, NOW, 3600)["outcomes"] == 0
    # A wake that started before the window but finished inside still measures.
    inside = [ev("select", NOW - 7200), ev("outcome", NOW - 10, outcome="yielded")]
    s = view.evaluate(inside, NOW, 3600)
    assert s["durations"]["mean"] == 7190.0


def test_a_select_with_no_outcome_is_in_flight_not_finished():
    events = [ev("select", NOW - 60), ev("outcome", NOW - 120, "old", "yielded")]
    s = view.evaluate(events, NOW, 86400)
    assert s["outcomes"] == 1            # only the old wake finished
    assert s["in_flight"] == 1
    assert "in flight 1" in view.render(Path("/nope"), 86400, NOW, events, s)


def test_an_open_select_past_its_ceiling_is_expired_not_in_flight():
    expired = ev("select", NOW - 5000, "expired")
    expired["ceiling_s"] = 2100.0
    live = ev("select", NOW - 60, "live")
    live["ceiling_s"] = 2100.0
    events = [expired, live, ev("outcome", NOW - 120, "old", "yielded")]
    s = view.evaluate(events, NOW, 86400)
    assert s["in_flight"] == 1
    assert s["expired_no_outcome"] == 1
    text = view.render(Path("/nope"), 86400, NOW, events, s)
    assert "in flight 1; expired with no outcome 1" in text


def test_open_select_expiry_uses_the_last_selects_ceiling():
    # A fallthrough to a candidate with a longer ceiling extends the attempt.
    first = ev("select", NOW - 1000, "w")
    first["ceiling_s"] = 60.0
    second = ev("select", NOW - 900, "w")
    second["ceiling_s"] = 2100.0
    s = view.evaluate([first, second], NOW, 86400)
    assert s["in_flight"] == 1
    assert s["expired_no_outcome"] == 0
    # With no recorded ceiling, the site horizon applies rather than guessing zero.
    bare = ev("select", NOW - view.DEFAULT_HORIZON_S - view.EXPIRY_GRACE_S - 1, "w2")
    s = view.evaluate([bare], NOW, 86400)
    assert s["expired_no_outcome"] == 1


def test_expired_no_outcome_splits_skipped_wakes_from_missing_end_rows(tmp_path):
    # A start skipped for "no routed model available" wrote a gate end row but no
    # engine outcome row; only a start with no gate end row is a lost wake. The
    # header must not let a reader mistake the deliberate skips for killed runs.
    _gate_log(tmp_path, [
        {"kind": "start", "key": "skip1", "role": "genome", "ts": NOW - 5000},
        {"kind": "end", "key": "skip1", "role": "genome", "ts": NOW - 4990,
         "state": "skipped", "detail": "no routed model available"},
        {"kind": "start", "key": "lost1", "role": "senses", "ts": NOW - 5000},
        {"kind": "start", "key": "odd1", "role": "docs", "ts": NOW - 5000},
        {"kind": "end", "key": "odd1", "role": "docs", "ts": NOW - 4000,
         "state": "yielded", "result": "verified"},
    ])
    events = []
    for wake in ("skip1", "lost1", "odd1"):
        row = ev("select", NOW - 5000, wake)
        row["ceiling_s"] = 2100.0
        events.append(row)
    events += [ev("select", NOW - 600, "ok"), ev("outcome", NOW, "ok", outcome="yielded")]
    s = view.evaluate(events, NOW, 86400, gate=view.load_gate(tmp_path))
    assert s["outcomes"] == 1
    assert s["expired_no_outcome"] == 3
    assert s["expired_kinds"] == {"skipped": 1, "no_end_row": 1, "other": 1}
    text = view.render(tmp_path, 86400, NOW, events, s)
    header = next(ln for ln in text.splitlines() if ln.startswith("finished wakes:"))
    assert "expired with no outcome 3 (skipped 1, no end row 1, other 1)" in header


def test_expired_no_outcome_split_is_unknown_without_a_gate_ledger(tmp_path):
    events = [ev("select", NOW - 5000, "w"), ev("outcome", NOW, "ok", outcome="yielded")]
    events[0]["ceiling_s"] = 2100.0
    s = view.evaluate(events, NOW, 86400, gate=None)
    assert s["expired_no_outcome"] == 1
    assert s["expired_kinds"] is None
    text = view.render(tmp_path, 86400, NOW, events, s)
    header = next(ln for ln in text.splitlines() if ln.startswith("finished wakes:"))
    assert "expired with no outcome 1 (skipped/no-end split UNKNOWN: no readable wake-gate ledger)" in header


def test_summary_is_nearest_rank_and_empty_without_samples():
    assert view.summarize([]) == {}
    s = view.summarize([float(i * 10) for i in range(1, 11)])
    assert s["n"] == 10
    assert s["p50"] == 50.0              # ceil(10*0.5)=5th row
    assert s["p90"] == 90.0              # ceil(10*0.9)=9th row, not interpolated
    assert s["max"] == 100.0


def test_missing_or_empty_ledger_reports_unknown(tmp_path):
    assert "UNKNOWN" in view.render(tmp_path, 86400, NOW)
    engine = tmp_path / "engine"
    engine.mkdir()
    ledger = engine / "routing-ledger.jsonl"
    for data in (b"", b"{torn\n", b"\xff\n"):
        ledger.write_bytes(data)
        assert "UNKNOWN" in view.render(tmp_path, 86400, NOW)


@pytest.mark.parametrize("ending", [b"", b"\n"])
def test_ledger_tail_skips_old_bytes_and_counts_torn_lines(tmp_path, monkeypatch, ending):
    proc_io = Path("/proc/self/io")
    if not proc_io.is_file():
        pytest.skip("requires Linux process I/O accounting")

    def bytes_read():
        for line in proc_io.read_text().splitlines():
            if line.startswith("rchar:"):
                return int(line.split()[1])
        pytest.fail("process I/O accounting is missing rchar")

    monkeypatch.setattr(view, "LEDGER_TAIL_LINES", 2)
    engine = tmp_path / "engine"
    engine.mkdir()
    ledger = engine / "routing-ledger.jsonl"
    at = "2026-11-20T03:42:00Z"
    old = json.dumps({"at": at, "event": "select", "wake": "outside"}).encode()
    current = json.dumps({"at": at, "event": "outcome", "wake": "inside"}).encode()
    with ledger.open("wb") as handle:
        handle.seek(8 * 1024 * 1024)
        handle.write(b"\n" + old + b"\n{torn\n" + current + ending)

    before = bytes_read()
    events = view.load_events(tmp_path)
    read = bytes_read() - before
    assert [event["wake"] for event in events] == ["inside"]
    assert read < 1024 * 1024, f"reading two lines consumed {read:,} bytes"


def test_a_real_ledger_line_decodes_and_renders(tmp_path):
    engine = tmp_path / "engine"
    engine.mkdir()
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW))
    lines = [
        {"at": at.replace("03:42", "03:31"), "event": "select", "wake": "w1",
         "role": "genome", "key": "omp:opencode-go/hy4-flash-free:-"},
        {"at": at, "event": "outcome", "wake": "w1", "outcome": "yielded",
         "reason": "", "role": "genome", "key": "omp:opencode-go/hy4-flash-free:-"},
    ]
    (engine / "routing-ledger.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    text = view.render(tmp_path, 86400, NOW)
    assert "finished wakes: 1" in text
    assert "wake duration  mean 11m00s" in text


def test_longest_finished_wakes_are_sorted_by_duration_not_recency():
    events = [
        ev("select", NOW - 600, "long"), ev("outcome", NOW - 400, "long", "yielded"),
        ev("select", NOW - 200, "short"), ev("outcome", NOW - 100, "short", "yielded"),
    ]
    text = view.render(Path("/nope"), 86400, NOW, events, view.evaluate(events, NOW, 86400))
    line = next(ln for ln in text.splitlines() if "longest finished wakes" in ln)
    assert line.index("3m20s") < line.index("1m40s")


def test_retired_candidate_is_marked_not_routed(tmp_path):
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "routes.json").write_text(json.dumps({
        "version": 1,
        "roles": {"docs": [{"engine": "omp", "model": "opencode-go/hy4-flash-free", "account": None}]},
    }))
    key = "omp:inkling-local/inkling-2-mini:-"
    events = [ev("select", NOW - 600, "retired", key=key),
              ev("outcome", NOW, "retired", outcome="yielded", key=key)]
    text = view.render(tmp_path, 86400, NOW, events, view.evaluate(events, NOW, 86400))
    assert f"{key} 10m00s total (1) [not routed]" in text


def test_unreadable_routes_leave_live_status_unknown(tmp_path):
    key = "omp:inkling-local/inkling-2-mini:-"
    events = [ev("select", NOW - 600, "old", key=key),
              ev("outcome", NOW, "old", outcome="yielded", key=key)]
    text = view.render(tmp_path, 86400, NOW, events, view.evaluate(events, NOW, 86400))
    assert f"{key} 10m00s total (1)" in text
    assert "[not routed]" not in text


def test_candidates_rank_by_seconds_spent_not_wake_count():
    # A slow candidate with two wakes outspends a fast one with ten; the line
    # must name the slow one first, since that is where the engine time went.
    slow, fast = "omp:slow:-", "omp:fast:-"
    events = []
    for i in range(2):
        events += [ev("select", NOW - 1800, f"s{i}", key=slow),
                   ev("outcome", NOW, f"s{i}", outcome="yielded", key=slow)]
    for i in range(10):
        events += [ev("select", NOW - 60, f"f{i}", key=fast),
                   ev("outcome", NOW, f"f{i}", outcome="yielded", key=fast)]
    text = view.render(Path("/nope"), 86400, NOW, events, view.evaluate(events, NOW, 86400))
    line = next(ln for ln in text.splitlines() if "wake-seconds by candidate" in ln)
    assert line.index(slow) < line.index(fast)
    assert "60m00s total (2)" in line and "10m00s total (10)" in line


def test_wake_intervals_pair_both_ends_and_drop_a_torn_wake():
    events = [ev("select", 100.0, "w1"), ev("outcome", 200.0, "w1"),
              ev("select", 150.0, "w2")]
    assert view.wake_intervals(events) == [(100.0, 200.0)]


def test_interval_coverage_merges_overlap_and_clips_to_the_measured_span():
    intervals = [(100.0, 200.0), (180.0, 260.0)]
    assert view.interval_coverage(intervals, 110.0, 250.0) == 1.0
    assert view.interval_coverage(intervals, 210.0, 310.0) == 0.5
    assert view.interval_coverage([], 0.0, 10.0) == 0.0
    assert view.interval_coverage(intervals, 300.0, 300.0) is None


def capped(event, at, wake, ceiling=None, outcome="yielded", reason=""):
    row = ev(event, at, wake, outcome=outcome, reason=reason)
    row["ceiling_s"] = ceiling
    return row


def test_an_attempt_past_its_recorded_ceiling_is_counted_and_one_inside_is_not():
    events = [
        capped("select", NOW - 2200, "over"),
        capped("outcome", NOW, "over", ceiling=2100, outcome="timeout", reason="exceeded 2100s (hard cap)"),
        capped("select", NOW - 1800, "inside"),
        capped("outcome", NOW, "inside", ceiling=2100),
        # Five seconds of recording slack is not an overrun; six is.
        capped("select", NOW - 2105, "slack"),
        capped("outcome", NOW, "slack", ceiling=2100),
        capped("select", NOW - 2106, "just-over"),
        capped("outcome", NOW, "just-over", ceiling=2100),
    ]
    d = view.evaluate(events, NOW, 86400)["durations"]
    assert d["cap_known"] == 4
    assert d["cap_overrun"] == 2
    assert d["ceiling_unknown"] == 0


def test_an_attempt_without_a_ceiling_is_unknown_not_an_overrun():
    # A row the ledger recorded without ceiling_s cannot be judged; counting it
    # as either clean or overrun would invent evidence.
    events = [capped("select", NOW - 4000, "h"), capped("outcome", NOW, "h", ceiling=None)]
    d = view.evaluate(events, NOW, 86400)["durations"]
    assert d["cap_overrun"] == 0
    assert d["cap_known"] == 0
    assert d["ceiling_unknown"] == 1
    text = view.render(Path("/nope"), 86400, NOW, events, view.evaluate(events, NOW, 86400))
    assert "past own ceiling (+5s): 0 of 0 with a recorded ceiling; UNKNOWN 1" in text


def test_a_ledger_without_ceilings_never_renders_a_clean_zero_overrun():
    # Silence would read as "no overruns"; the honest line says no ceiling was
    # recorded, so the overrun count stays UNKNOWN rather than a clean zero.
    events = [ev("select", NOW - 600), ev("outcome", NOW, outcome="yielded")]
    text = view.render(Path("/nope"), 86400, NOW, events, view.evaluate(events, NOW, 86400))
    line = next(ln for ln in text.splitlines() if "past own ceiling" in ln)
    assert "0 of 0 with a recorded ceiling; UNKNOWN 1" in line


def _gate_log(tmp_path, rows):
    path = tmp_path / "decision-log"
    path.mkdir(parents=True, exist_ok=True)
    (path / "wake-gate.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n")


def test_trigger_reason_split_names_verified_unchanged_timer_wakes(tmp_path):
    # The pane must show that an again-timer wake settled verified unchanged
    # beside the idle-initiative wakes, rather than hiding the ratio in JSON.
    _gate_log(tmp_path, [
        {"kind": "start", "key": "again", "role": "novice", "ts": NOW - 3600,
         "reasons": ["intention:again"], "same_dossier_as_last": True},
        {"kind": "end", "key": "again", "role": "novice", "ts": NOW, "state": "yielded",
         "result": "verified"},
        {"kind": "start", "key": "idle", "role": "discover", "ts": NOW - 3600,
         "reasons": ["intention:idle-initiative"], "same_dossier_as_last": False},
        {"kind": "end", "key": "idle", "role": "discover", "ts": NOW, "state": "yielded",
         "result": "changed"},
    ])
    events = []
    for wake in ("again", "idle"):
        events += [ev("select", NOW - 600, wake), ev("outcome", NOW, wake, outcome="yielded")]
    s = view.evaluate(events, NOW, 86400, gate=view.load_gate(tmp_path))
    assert s["by_reason"]["again_only"]["wakes"] == 1
    assert s["by_reason"]["again_only"]["verified"] == 1
    assert s["by_reason"]["again_only"]["same_dossier"] == 1
    assert s["by_reason"]["idle_only"]["changed"] == 1
    text = view.render(tmp_path, 86400, NOW, events, s)
    line = next(ln for ln in text.splitlines() if "wake results by trigger" in ln)
    assert "again timer only 1 wakes (verified 1, changed 0, blocked 0, other 0, unknown 0; same dossier 1; 10m00s)" in line
    assert "idle-initiative only 1 wakes (verified 0, changed 1" in line


def test_a_wake_without_gate_rows_is_counted_missing_or_unknown(tmp_path):
    _gate_log(tmp_path, [
        {"kind": "start", "key": "nostart", "role": "docs", "ts": NOW - 100,
         "reasons": ["intention:again"], "same_dossier_as_last": False},
    ])
    events = [ev("select", NOW - 60, "noend"), ev("outcome", NOW, "noend", outcome="yielded"),
              ev("select", NOW - 60, "nostart"), ev("outcome", NOW, "nostart", outcome="yielded")]
    s = view.evaluate(events, NOW, 86400, gate=view.load_gate(tmp_path))
    assert s["by_reason"]["missing"]["wakes"] == 1
    assert s["by_reason"]["missing"]["unknown"] == 1
    assert s["by_reason"]["again_only"]["wakes"] == 1
    assert s["by_reason"]["again_only"]["unknown"] == 1
    assert sum(v["wakes"] for v in s["by_reason"].values()) == 2


def test_unreadable_gate_ledger_renders_trigger_split_unknown(tmp_path):
    events = [ev("select", NOW - 60, "w1"), ev("outcome", NOW, "w1", outcome="yielded")]
    assert view.load_gate(tmp_path) is None
    s = view.evaluate(events, NOW, 86400, gate=None)
    assert s["by_reason"] is None
    text = view.render(tmp_path, 86400, NOW, events, s)
    assert "wake results by trigger: UNKNOWN" in text

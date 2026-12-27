"""checks/wake-duration.py: wake duration distribution, hard-cap tail and its RED bound."""
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wake_duration", REPO / "checks/wake-duration.py")
wd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wd)

NOW = 1_798_085_000.0


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pair(index, duration, *, role="genome", outcome="yielded", cut=None,
         start=NOW - 3600.0, event="select"):
    wake = f"wake-{role}-{index}"
    select = {"event": event, "wake": wake, "role": role, "at": _iso(start)}
    done = {"event": "outcome", "wake": wake, "role": role,
            "at": _iso(start + duration), "outcome": outcome}
    if cut is not None:
        done["cut"] = cut
    return [select, done]


def make_home(tmp_path, pairs, *, extra_rows=()):
    home = tmp_path / ".mishe-tauftauf"
    ledger = home / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    rows = [row for pair_rows in pairs for row in pair_rows]
    rows.extend(extra_rows)
    ledger.write_text("".join(row if isinstance(row, str) else json.dumps(row) + "\n"
                              for row in rows))
    return home


def test_short_wakes_are_green_and_report_the_split(tmp_path):
    pairs = [pair(i, 100 + i) for i in range(30)]
    home = make_home(tmp_path, pairs)
    records, malformed, negative = wd.read_paired(home, NOW)
    assert (malformed, negative) == (0, 0)
    code, verdict, detail = wd.evaluate(records)
    assert (code, verdict) == (0, "GREEN")
    assert "30 paired wake(s)" in detail and "0 hard cap(s)" in detail
    summary = wd.summarise(records, wd.WINDOW_S)
    assert "yielded 30" in summary


def test_p90_at_or_past_the_bound_is_red():
    records = [{"duration": 100.0, "category": "yielded", "role": "genome"}
               for _ in range(25)]
    records += [{"duration": 1900.0, "category": "yielded", "role": "genome"}
                for _ in range(5)]
    code, verdict, detail = wd.evaluate(records)
    assert (code, verdict) == (2, "RED")
    assert "p90" in detail


def test_hard_cap_count_alone_is_red():
    records = [{"duration": 100.0, "category": "yielded", "role": "genome"}
               for _ in range(30)]
    records += [{"duration": 2100.0, "category": "hard_cap", "role": "discover"}
                for _ in range(wd.RED_HARD_CAPS)]
    code, verdict, _detail = wd.evaluate(records)
    assert (code, verdict) == (2, "RED")


def test_too_few_paired_wakes_is_unknown_not_green():
    records = [{"duration": 100.0, "category": "yielded", "role": "genome"}
               for _ in range(wd.MIN_PAIRED - 1)]
    code, verdict, _detail = wd.evaluate(records)
    assert (code, verdict) == (3, "UNKNOWN")


def test_missing_ledger_is_unknown(tmp_path):
    home = tmp_path / ".mishe-tauftauf"
    assert wd.main(["--home", str(home), "--now", str(NOW)]) == 3


def test_first_select_pairs_once_and_none_counts_as_a_start(tmp_path):
    rows = []
    rows += pair(1, 200.0, start=NOW - 600.0)
    wake = "wake-genome-2"
    rows += [
        {"event": "select", "wake": wake, "role": "genome", "at": _iso(NOW - 500.0)},
        {"event": "select", "wake": wake, "role": "genome", "at": _iso(NOW - 100.0)},
        {"event": "outcome", "wake": wake, "role": "genome", "at": _iso(NOW - 50.0),
         "outcome": "yielded"},
    ]
    rows += pair(3, 120.0, event="none", outcome="timeout", cut="first_output")
    home = make_home(tmp_path, [], extra_rows=rows)
    records, malformed, negative = wd.read_paired(home, NOW)
    assert (malformed, negative) == (0, 0)
    by_wake = {record["wake"]: record for record in records}
    assert set(by_wake) == {"wake-genome-1", wake, "wake-genome-3"}
    assert by_wake[wake]["duration"] == 450.0
    assert by_wake["wake-genome-3"]["category"] == "first_output"


def test_fallback_retry_uses_the_final_outcome_and_full_span(tmp_path):
    wake = "wake-genome-fallback"
    rows = [
        {"event": "select", "wake": wake, "role": "genome", "at": _iso(NOW - 600.0)},
        {"event": "outcome", "wake": wake, "role": "genome", "at": _iso(NOW - 480.0),
         "outcome": "timeout", "cut": "first_output"},
        {"event": "select", "wake": wake, "role": "genome", "at": _iso(NOW - 479.0)},
        {"event": "outcome", "wake": wake, "role": "genome", "at": _iso(NOW - 100.0),
         "outcome": "yielded"},
    ]
    home = make_home(tmp_path, [], extra_rows=rows)
    records, _malformed, negative = wd.read_paired(home, NOW)
    assert negative == 0
    assert len(records) == 1
    record = records[0]
    assert record["category"] == "yielded"
    assert record["duration"] == 500.0


def test_outside_window_and_unpaired_rows_are_not_judged(tmp_path):
    rows = pair(1, 200.0, start=NOW - wd.WINDOW_S - 10.0)
    rows += pair(2, 200.0)[:1]  # select with no outcome
    rows += [{"event": "outcome", "wake": "wake-genome-9", "role": "genome",
              "at": _iso(NOW - 100.0), "outcome": "yielded"}]  # outcome with no select
    home = make_home(tmp_path, [], extra_rows=rows)
    records, _malformed, _negative = wd.read_paired(home, NOW)
    assert records == []


def test_malformed_line_and_negative_span_are_counted_not_hidden(tmp_path):
    rows = pair(1, 200.0)
    wake = "wake-genome-2"
    rows += [
        "not json\n",
        {"event": "select", "wake": wake, "role": "genome", "at": _iso(NOW - 50.0)},
        {"event": "outcome", "wake": wake, "role": "genome", "at": _iso(NOW - 100.0),
         "outcome": "yielded"},
    ]
    home = make_home(tmp_path, [], extra_rows=rows)
    records, malformed, negative = wd.read_paired(home, NOW)
    assert len(records) == 1
    assert malformed == 1 and negative == 1


def test_hard_cap_roles_are_named_in_the_summary():
    records = [{"duration": 2100.0, "category": "hard_cap", "role": "discover",
                "key": "omp:nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b:-"},
               {"duration": 2100.0, "category": "hard_cap", "role": "senses",
                "key": "omp:nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b:-"},
               {"duration": 100.0, "category": "yielded", "role": "genome",
                "key": "omp:opencode-go/iceman-contributor-free:-"}]
    summary = wd.summarise(records, wd.WINDOW_S)
    assert "hard caps: discover 35 min, senses 35 min" in summary
    assert ("hard-cap candidates: omp:nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b:- 2"
            in summary)
    assert "longest: discover 35 min (hard_cap)" in summary


def test_hard_cap_span_above_engine_ceiling_names_the_overhead(tmp_path):
    late = pair(1, 2326.0, role="genome", outcome="timeout", cut="hard_cap")
    late[1]["ceiling_s"] = 2100.0
    late[0]["ceiling_s"] = 2100.0
    plain = pair(2, 2100.0, role="senses", outcome="timeout", cut="hard_cap")
    plain[1]["ceiling_s"] = 2100.0
    home = make_home(tmp_path, [late, plain])
    records, _malformed, _negative = wd.read_paired(home, NOW)
    by_role = {record["role"]: record for record in records}
    assert by_role["genome"]["ceiling_s"] == 2100.0
    summary = wd.summarise(records, wd.WINDOW_S)
    assert "genome 39 min (engine 35 min + 4 min overhead)" in summary
    caps_line = next(line for line in summary.splitlines() if line.startswith("hard caps:"))
    assert "senses 35 min" in caps_line and "senses 35 min (" not in caps_line


def test_hard_cap_summary_names_the_selected_candidate(tmp_path):
    rows = pair(1, 2100.0, role="discover", outcome="timeout", cut="hard_cap")
    rows[0]["key"] = "omp:nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b:-"
    home = make_home(tmp_path, [rows])
    records, _malformed, _negative = wd.read_paired(home, NOW)
    assert records[0]["key"] == "omp:nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b:-"
    summary = wd.summarise(records, wd.WINDOW_S)
    assert "hard-cap candidates: omp:nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b:- 1" in summary


def test_hard_cap_summary_separates_producing_from_silent_wait(tmp_path):
    producing = pair(1, 2100.0, role="pub", outcome="timeout", cut="hard_cap")
    producing[1].update(idle_s=9.6, procs=1)
    waiting = pair(2, 2100.0, role="genome", outcome="timeout", cut="hard_cap")
    waiting[1].update(idle_s=1785.0, procs=3)
    legacy = pair(3, 2100.0, role="senses", outcome="timeout", cut="hard_cap")
    home = make_home(tmp_path, [producing, waiting, legacy])
    records, _malformed, _negative = wd.read_paired(home, NOW)
    summary = wd.summarise(records, wd.WINDOW_S)
    assert ("hard-cap state at cut: producing 1, silent at cut (idle cut deferred by a live "
            "wait) 1 (genome); procs>0 in 1, unknown 1 (senses)") in summary


def test_hard_cap_state_unknown_without_idle_fields():
    records = [{"duration": 2100.0, "category": "hard_cap", "role": "discover"}]
    summary = wd.summarise(records, wd.WINDOW_S)
    assert "hard-cap state at cut: unknown 1 (discover)" in summary


def test_summary_names_the_slot_time_each_candidate_carried():
    records = [
        {"duration": 3600.0, "category": "yielded", "role": "genome", "key": "cand-a"},
        {"duration": 1200.0, "category": "yielded", "role": "docs", "key": "cand-b"},
        {"duration": 600.0, "category": "yielded", "role": "health", "key": "cand-b"},
        {"duration": 300.0, "category": "yielded", "role": "senses"},
    ]
    summary = wd.summarise(records, wd.WINDOW_S)
    assert ("time by candidate: cand-a 1 wake(s) 1.0 h p50 1.0 h (63%); "
            "cand-b 2 wake(s) 30 min p50 15 min (32%)") in summary
    assert "unknown" not in summary.split("time by candidate:", 1)[1].splitlines()[0]


def test_summary_without_candidate_keys_has_no_time_by_candidate_line():
    records = [{"duration": 300.0, "category": "yielded", "role": "genome"}]
    assert "time by candidate:" not in wd.summarise(records, wd.WINDOW_S)

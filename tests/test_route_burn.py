"""route-burn: a candidate that spends whole engine slots is a trend, not a series of incidents.

The two-hour ``wake-waste`` window reports its highest-ranked candidate and wakes on each new
arrival, so a candidate cut at the hard cap once every few hours never accumulates. This detector
reads 24 h and compares cuts with yields.
"""
import importlib.util
import json
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("route_burn", REPO / "checks" / "route-burn.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rb = _load()


def outcome(at, key, role, outcome="yielded", reason=""):
    """One routing-ledger row in the timestamp format the writer emits."""
    import datetime

    stamp = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({"at": stamp, "event": "outcome", "key": key, "outcome": outcome,
                       "reason": reason, "role": role, "wake": f"wake-{role}-{int(at)}"})


def _rows(at, key, role, cut=0, yielded=0, other=0):
    out = []
    for _ in range(cut):
        out.append(outcome(at, key, role, "timeout", "exceeded 4200s (hard cap)"))
        at += 1
    for _ in range(yielded):
        out.append(outcome(at, key, role, "yielded", ""))
        at += 1
    for _ in range(other):
        out.append(outcome(at, key, role, "no yield (exit 1), quota spent after acting", ""))
        at += 1
    return out


def _evaluate(lines, now, window=24 * 3600, **kw):
    events = [rb.decode(line) for line in lines]
    return rb.evaluate(events, now, window, **kw)


def test_quiet_window_is_green():
    code, message, _digest = _evaluate([], 1_000_000)
    assert code == 0
    assert "GREEN" in message


def test_a_repeatedly_cut_candidate_is_red():
    at = 900_000.0
    lines = _rows(at, "omp:inkling-local/inkling-2-mini:-", "rust-plan", cut=8, yielded=3)
    code, message, _digest = _evaluate(lines, at + 500)
    assert code == 2
    assert "route-burn" in message
    assert "inkling-2-mini" in message
    # A reader must see the share, not only a raw count: 8 of 11 is 73%.
    assert "8 cut(s) of 11 wake(s)" in message
    assert "73%" in message


def test_one_hard_cap_alone_is_not_a_burn():
    """A single cut is an incident for wake-waste, not a trend."""
    at = 900_000.0
    lines = _rows(at, "omp:x/y:-", "docs", cut=1, yielded=8)
    code, _message, _digest = _evaluate(lines, at + 500)
    assert code == 0


def test_a_candidate_that_mostly_yields_stays_green():
    at = 900_000.0
    lines = _rows(at, "omp:nvidia/stepfun-ai/step-5-preview:-", "genome", cut=4, yielded=40)
    code, _message, _digest = _evaluate(lines, at + 500)
    assert code == 0


def test_a_non_cap_no_yield_is_not_counted_as_a_cut():
    """A quota exit or an aborted request may not have spent the whole slot."""
    at = 900_000.0
    lines = _rows(at, "codex:gpt-6.2-sol:codex-a", "docs", other=12)
    code, _message, _digest = _evaluate(lines, at + 500)
    assert code == 0


def test_non_cap_no_yields_are_reported_as_context_alongside_cuts():
    at = 900_000.0
    lines = _rows(at, "omp:x/y:-", "docs", cut=6, yielded=0, other=4)
    code, message, _digest = _evaluate(lines, at + 500)
    assert code == 2
    assert "4 non-cap no-yield outcome(s)" in message


def test_cuts_outside_the_window_do_not_count():
    now = 2_000_000.0
    at = now - 30 * 3600
    lines = _rows(at, "omp:x/y:-", "docs", cut=9, yielded=0)
    code, _message, _digest = _evaluate(lines, now)
    assert code == 0


def test_two_burning_candidates_are_both_named_ranked_by_share():
    at = 900_000.0
    bad = _rows(at, "omp:inkling-local/inkling-2-mini:-", "steward", cut=8, yielded=2)
    worse = _rows(at, "omp:nvidia/minimaxai/minimax-m3.1-flash:-", "genome", cut=8, yielded=0)
    code, message, _digest = _evaluate(bad + worse, at + 500)
    assert code == 2
    assert "2 candidate(s)" in message
    assert message.index("minimax") < message.index("inkling")


def test_a_malformed_ledger_row_is_dropped_not_counted():
    at = 900_000.0
    lines = _rows(at, "omp:x/y:-", "docs", cut=5, yielded=0) + ["{not json"]
    code, message, digest = _evaluate(lines, at + 500)
    assert code == 2
    assert "1 malformed routing ledger record(s)" in message
    assert digest == json.dumps(["omp:x/y:-", 5], separators=(",", ":"))


def test_malformed_only_tail_is_unknown():
    code, message, digest = _evaluate(["{not json"], 1_000_000)
    assert code == 3
    assert "UNKNOWN 1 malformed routing ledger record(s)" in message
    assert digest is None


def test_main_reports_unknown_when_the_ledger_is_missing(tmp_path):
    assert rb.main(["--home", str(tmp_path)]) == 3


def test_main_reads_the_ledger_and_reports_red(tmp_path):
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    import time

    now = time.time()
    lines = _rows(now - 600, "omp:inkling-local/inkling-2-mini:-", "rust-plan", cut=7, yielded=1)
    ledger.write_text("\n".join(lines) + "\n")
    assert rb.main(["--home", str(tmp_path)]) == 2


def test_min_cuts_and_ratio_are_configurable():
    at = 900_000.0
    lines = _rows(at, "omp:x/y:-", "docs", cut=2, yielded=1)
    code, _message, _digest = _evaluate(lines, at + 500, min_cuts=2)
    assert code == 2


@pytest.mark.parametrize("key", ["omp:", "codex:", "claude:"])
def test_duty_registered_for_every_engine_family(key):
    manifest = json.loads((REPO / "duties.json").read_text())
    duty = next(d for d in manifest["duties"] if d["name"] == "route-burn")
    assert duty["command"][1] == "{repo}/checks/route-burn.py"
    assert duty["command"][2:4] == ["--home", "{home}"]
    assert duty["resolver"] == "steward"
    assert duty["red_codes"] == [2] and duty["unknown_codes"] == [3]

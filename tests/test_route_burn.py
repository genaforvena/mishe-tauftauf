"""route-burn: a candidate that spends whole engine slots is a trend, not a series of incidents.

The two-hour ``wake-waste`` window reports its highest-ranked candidate and wakes on each new
arrival, so a candidate cut at the hard cap once every few hours never accumulates. This detector
reads 24 h and compares cuts with yields.

It also reports whether readable cut-wake streams contain assistant prose and how many handoffs
they show. Missing prose does not reveal the stream's content-block types, and this detail does
not change the RED decision.
"""
import importlib.util
import json
from pathlib import Path
import sys
import time

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("route_burn", REPO / "checks" / "route-burn.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rb = _load()


def outcome(at, key, role, outcome="yielded", reason="", wake=None):
    """One routing-ledger row in the timestamp format the writer emits."""
    import datetime

    stamp = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({"at": stamp, "event": "outcome", "key": key, "outcome": outcome,
                       "reason": reason, "role": role,
                       "wake": wake or f"wake-{role}-{int(at)}"})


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


def _select(at, key, role, wake):
    """The candidate selection that starts one wake's measured engine time."""
    import datetime

    stamp = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({"at": stamp, "event": "select", "key": key, "role": role, "wake": wake})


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


def test_engine_time_makes_a_costly_burn_red_below_the_count_threshold():
    """Three full-slot cuts out of eight wakes are 38% by count but over half of engine time.

    A cut occupies the whole slot while a yield can be short, so counting wakes alone hides a
    candidate that spends most of its engine time without answering.
    """
    at = 900_000.0
    key = "omp:inkling-local/inkling-2-mini:-"
    role = "field-review"
    lines = []
    for index in range(3):
        started = at + index * 5000
        wake = f"wake-{role}-cut-{index}"
        lines.append(_select(started, key, role, wake))
        lines.append(outcome(started + 4200, key, role, "timeout", "exceeded 4200s (hard cap)", wake))
    for index in range(5):
        started = at + 30_000 + index * 5000
        wake = f"wake-{role}-yield-{index}"
        lines.append(_select(started, key, role, wake))
        lines.append(outcome(started + 1000, key, role, "yielded", "", wake))
    code, message, _digest = _evaluate(lines, at + 60_000)
    assert code == 2
    assert "3 cut(s) of 8 wake(s) (38%)" in message
    assert "72% of measured engine time" in message


def test_a_candidate_below_both_shares_stays_green():
    at = 900_000.0
    key = "omp:x/y:-"
    role = "docs"
    lines = []
    for index in range(3):
        started = at + index * 5000
        wake = f"wake-{role}-cut-{index}"
        lines.append(_select(started, key, role, wake))
        lines.append(outcome(started + 4200, key, role, "timeout", "exceeded 4200s (hard cap)", wake))
    for index in range(5):
        started = at + 30_000 + index * 5000
        wake = f"wake-{role}-yield-{index}"
        lines.append(_select(started, key, role, wake))
        lines.append(outcome(started + 4000, key, role, "yielded", "", wake))
    code, _message, _digest = _evaluate(lines, at + 60_000)
    assert code == 0


def test_a_cut_trend_below_the_ratio_is_named_green_not_dropped():
    """12 hard caps of 42 wakes is 29%: under the 50% RED threshold, yet six engine-hours
    burned in a day (live sensenova, 2026-12-18). Dropping it silently made GREEN say no
    candidate was burning while one was cut every couple of hours. The decision stays GREEN;
    the row is named with the threshold it misses."""
    at = 900_000.0
    lines = _rows(at, "omp:x/slow:-", "docs", cut=3, yielded=7)
    code, message, digest = _evaluate(lines, at + 500)
    assert code == 0
    assert digest is None
    assert "near the cut-share threshold" in message
    assert "omp:x/slow:-: 3 cut(s) of 10 wake(s) (30%)" in message
    assert "below the 50% threshold" in message


def test_a_cut_trend_far_below_half_the_ratio_is_not_named():
    """One cut in ten is background: only a candidate at half the ratio or more is a trend."""
    at = 900_000.0
    lines = _rows(at, "omp:x/quiet:-", "docs", cut=1, yielded=9)
    code, message, _digest = _evaluate(lines, at + 500)
    assert code == 0
    assert "near the cut-share threshold" not in message


def test_incomplete_engine_timing_uses_the_count_share():
    at = 900_000.0
    key = "omp:x/y:-"
    role = "docs"
    lines = []
    for index in range(3):
        started = at + index * 5000
        wake = f"wake-{role}-cut-{index}"
        lines.append(_select(started, key, role, wake))
        lines.append(outcome(started + 4200, key, role, "timeout", "exceeded 4200s (hard cap)", wake))
    for index in range(5):
        started = at + 30_000 + index * 5000
        wake = f"wake-{role}-yield-{index}"
        if index < 4:
            lines.append(_select(started, key, role, wake))
        lines.append(outcome(started + 1000, key, role, "yielded", "", wake))
    code, _message, _digest = _evaluate(lines, at + 60_000)
    assert code == 0


def test_zero_duration_engine_timing_uses_the_count_share():
    at = 900_000.0
    key = "omp:x/y:-"
    role = "docs"
    lines = []
    for index in range(3):
        wake = f"wake-{role}-cut-{index}"
        lines.append(_select(at, key, role, wake))
        lines.append(outcome(at, key, role, "timeout", "exceeded 4200s (hard cap)", wake))
    for index in range(5):
        wake = f"wake-{role}-yield-{index}"
        lines.append(_select(at, key, role, wake))
        lines.append(outcome(at, key, role, "yielded", "", wake))

    code, message, _digest = _evaluate(lines, at + 60, ratio=0.7)

    assert code == 0
    assert "measured engine time" not in message


def test_a_non_cap_no_yield_is_not_counted_as_a_cut():
    """A quota exit or an aborted request may not have spent the whole slot."""
    at = 900_000.0
    lines = _rows(at, "codex:gpt-6.2-sol:codex-a", "docs", other=12)
    code, _message, _digest = _evaluate(lines, at + 500)
    assert code == 0


def _timeout_rows(at, key, role, timeouts=0, yielded=0):
    out = []
    for _ in range(timeouts):
        out.append(outcome(at, key, role, "timeout", "no first output within 120s"))
        at += 1
    for _ in range(yielded):
        out.append(outcome(at, key, role, "yielded", ""))
        at += 1
    return out


def test_a_timeout_dominant_candidate_is_red_even_without_hard_cap_cuts():
    """A deep fallback chosen a few times a day that times out on most selections is waste
    the hard-cap rule cannot see: its failures end at the first-output bound, not the cap."""
    at = 900_000.0
    lines = _timeout_rows(at, "omp:x/deep:-", "docs", timeouts=7, yielded=3)
    code, message, digest = _evaluate(lines, at + 100, window=24 * 3600,
                                      timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "timeout-dominant" in message
    assert "70%" in message
    assert digest == json.dumps(["omp:x/deep:-", 7], separators=(",", ":"))

def test_a_retired_timeout_dominant_candidate_is_green_and_named():
    """Retired candidates are never selected (engine_router.choose skips them), so their
    historical timeouts cannot recur: GREEN naming them, not a week of RED after retirement."""
    at = 900_000.0
    lines = _timeout_rows(at, "omp:x/deep:-", "docs", timeouts=7, yielded=3)
    code, message, digest = _evaluate(lines, at + 100, window=24 * 3600,
                                      timeout_window=7 * 24 * 3600,
                                      retired=frozenset({"omp:x/deep:-"}))
    assert code == 0
    assert "GREEN" in message
    assert "omp:x/deep:-" in message and "retired" in message
    assert digest is None


def test_a_retired_hard_cap_candidate_is_green_and_named():
    at = 900_000.0
    lines = _rows(at, "omp:x/old:-", "docs", cut=4, yielded=1)
    code, message, _digest = _evaluate(lines, at + 100, window=24 * 3600,
                                       retired=frozenset({"omp:x/old:-"}))
    assert code == 0
    assert "omp:x/old:-" in message and "retired" in message


def test_a_retired_below_floor_candidate_is_not_named_near():
    """A retired near-floor timeout candidate is historical only: not in the live GREEN near list."""
    at = 900_000.0
    lines = _timeout_rows(at, "omp:x/deep:-", "docs", timeouts=6, yielded=3)
    code, message, _digest = _evaluate(lines, at + 100, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600,
                                       retired=frozenset({"omp:x/deep:-"}))
    assert code == 0
    assert "below the 10-outcome floor" not in message


def test_a_live_timeout_dominant_candidate_still_red_beside_a_retired_one():
    at = 900_000.0
    lines = (_timeout_rows(at, "omp:x/live:-", "docs", timeouts=7, yielded=3)
             + _timeout_rows(at + 50, "omp:x/old:-", "pub", timeouts=7, yielded=3))
    code, message, _digest = _evaluate(lines, at + 100, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600,
                                       retired=frozenset({"omp:x/old:-"}))
    assert code == 2
    assert "omp:x/live:-" in message and "timeout-dominant" in message
    assert "retired" in message and "omp:x/old:-" in message


def test_the_timeout_report_names_the_bound_mix():
    """Two candidates can share a timeout share for different reasons: one never produces
    output, the other produces output and stalls. The bound counts separate them."""
    at = 900_000.0
    never = _timeout_rows(at, "omp:x/never:-", "docs", timeouts=8, yielded=2)
    stalled = []
    for i in range(8):
        stalled.append(outcome(at + 10 + i, "omp:x/stalled:-", "pub", "timeout",
                               "exceeded 1800s (a tool wait ran past its 600s grace; no output growth for 300s)"))
    for i in range(2):
        stalled.append(outcome(at + 20 + i, "omp:x/stalled:-", "pub", "yielded", ""))
    code, message, _digest = _evaluate(never + stalled, at + 100, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "omp:x/never:-" in message and "bounds first-output 8" in message
    assert "omp:x/stalled:-" in message and "bounds stall 8" in message

def test_the_timeout_report_names_local_startup_first_output_cuts():
    """A first-output cut whose timing showed local startup is not evidence of provider
    silence; the bound mix names how many rows the router classified that way."""
    at = 900_000.0
    rows = []
    for i in range(8):
        row = json.loads(outcome(at + i, "omp:x/startup:-", "docs", "timeout",
                                 "no first output within 120s"))
        row["cut"] = "first_output"
        row["local_startup"] = i < 3
        rows.append(json.dumps(row))
    rows += _timeout_rows(at + 100, "omp:x/startup:-", "docs", yielded=2)
    code, message, _digest = _evaluate(rows, at + 200, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "omp:x/startup:-" in message
    assert "bounds first-output 8 (3 local-startup)" in message


def test_the_silent_stall_watchdog_wording_is_a_stall_not_an_unknown_bound():
    """``silent 600s before the 1800s deadline (no live child)`` is the pre-deadline stall cut
    (engine_process ``_cut("stall", ...)``). The prose test knew only "no output"/"tool wait",
    so these rows fell into ``other`` and the bound mix under-counted real stalls."""
    at = 900_000.0
    lines = []
    for i in range(8):
        lines.append(outcome(at + i, "omp:x/silent:-", "senses", "timeout",
                             "silent 600s before the 1800s deadline (no live child)"))
    lines += _timeout_rows(at + 100, "omp:x/silent:-", "senses", yielded=2)
    code, message, _digest = _evaluate(lines, at + 200, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "bounds stall 8" in message and "other" not in message


def test_a_recorded_cut_separates_bounds_the_prose_cannot():
    """The ledger's ``cut`` is the exact bound. A generic reason on a recorded first_output
    must not read as a hard cap, and a recorded stall must not read as ``other``."""
    at = 900_000.0
    lines = ([_cut_row(at + i, "omp:x/fo:-", "docs", "first_output", "exceeded 1800s") for i in range(5)]
             + [_cut_row(at + 10 + i, "omp:x/st:-", "pub", "stall", "exceeded 1800s") for i in range(5)])
    code, message, _digest = _evaluate(lines, at + 500, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert "omp:x/fo:-" in message and "bounds first-output 5" in message
    assert "omp:x/st:-" in message and "bounds stall 5" in message
    assert "bounds other" not in message

def test_first_output_timeouts_shared_with_another_candidate_are_named():
    """A provider outage times out every candidate selected in the same minutes. Each
    candidate's share then counts another's failure as its own, so the row names the shared
    count next to the share; the RED decision is unchanged (the candidate's own hard caps
    still stand). A first-output timeout alone in its minutes is not shared."""
    at = 900_000.0
    lines = []
    for i in range(4):
        lines.append(outcome(at + i, "omp:x/shared:-", "docs", "timeout", "no first output within 120s"))
        lines.append(outcome(at + i, "omp:x/peer:-", "pub", "timeout", "no first output within 120s"))
    lines += _timeout_rows(at + 5000, "omp:x/shared:-", "docs", timeouts=3, yielded=3)
    lines += _timeout_rows(at + 9000, "omp:x/lonely:-", "docs", timeouts=6, yielded=4)
    code, message, _digest = _evaluate(lines, at + 10_000, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "omp:x/shared:-" in message and "4 in a multi-candidate incident" in message
    # 7 timeouts of 10 wakes, 4 of them another candidate's outage: own share is 3 of 6.
    assert "3 of 6 (50%) of its own" in message
    assert "omp:x/lonely:-" in message
    lonely = [part for part in message.split("; ") if part.startswith("omp:x/lonely:-")]
    assert lonely and "multi-candidate" not in lonely[0]


def test_the_own_share_drops_when_the_whole_burn_was_shared():
    """A candidate whose only timeouts are a shared outage has no burn of its own. The
    reported share stays an upper bound; the own share shows the remainder is its yields."""
    at = 900_000.0
    lines = []
    for i in range(5):
        lines.append(outcome(at + i, "omp:x/bystander:-", "docs", "timeout", "no first output within 120s"))
        lines.append(outcome(at + i, "omp:x/peer:-", "pub", "timeout", "no first output within 120s"))
    # 5 timeouts of 10 wakes is exactly the half ratio, so the raw count is RED while every
    # one of those timeouts was shared: the own share is 0 of 5.
    lines += _timeout_rows(at + 5000, "omp:x/bystander:-", "docs", timeouts=0, yielded=5)
    code, message, _digest = _evaluate(lines, at + 10_000, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "5 in a multi-candidate incident" in message
    assert "0 of 5 (0%) of its own" in message


def test_stall_timeouts_shared_with_another_candidate_are_named():
    """A common cut ends stalls on several candidates within seconds of each other. Stall
    durations vary, so coinciding ends (2026-12-12 14:33Z: four stall rows on two candidates
    ending within 4 s) are shared, like a first-output outage; a lone stall is not, and
    coinciding hard-cap ends stay ungrouped because equal caps make them coincide by
    construction."""
    at = 900_000.0
    stall = "silent 600s before the 1800s deadline (no live child)"
    lines = []
    for i in range(5):
        lines.append(outcome(at + i, "omp:x/sharedstall:-", "docs", "timeout", stall))
        lines.append(outcome(at + i, "omp:x/peerstall:-", "pub", "timeout", stall))
    lines += _timeout_rows(at + 5000, "omp:x/sharedstall:-", "docs", timeouts=0, yielded=3)
    for i in range(6):
        lines.append(outcome(at + 9000 + i, "omp:x/lonelyst:-", "docs", "timeout", stall))
    lines += _timeout_rows(at + 10000, "omp:x/lonelyst:-", "docs", timeouts=0, yielded=4)
    for i in range(4):
        lines.append(outcome(at + 20000 + i, "omp:x/capx:-", "docs", "timeout", "exceeded 2100s (hard cap)"))
        lines.append(outcome(at + 20000 + i, "omp:x/capy:-", "pub", "timeout", "exceeded 2100s (hard cap)"))
    lines += _timeout_rows(at + 21000, "omp:x/capx:-", "docs", timeouts=0, yielded=3)
    lines += _timeout_rows(at + 22000, "omp:x/capy:-", "pub", timeouts=0, yielded=3)
    code, message, _digest = _evaluate(lines, at + 30000, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "omp:x/sharedstall:-" in message and "5 in a multi-candidate incident" in message
    assert "0 of 3 (0%) of its own" in message
    lonely = message.split("omp:x/lonelyst:-: ")[1].split("; near")[0].split("; omp:")[0]
    assert "bounds stall 6" in lonely and "multi-candidate" not in lonely
    assert "omp:x/capx:-: 4 cut(s) of 7 wake(s)" in message
    capx = message.split("omp:x/capx:-: ")[1].split("; ")[0]
    assert "multi-candidate" not in capx

def test_stall_clusters_are_tight_but_first_output_clusters_span_minutes():
    """The grouping window is per bound, measured from the ledger: a common stall cut
    ends within seconds (so stalls 300 s apart on two candidates are their own), while a
    first-output outage spreads over minutes as selects stagger (so first-output rows
    200 s apart on two candidates are shared). One 600 s window got both wrong."""
    at = 900_000.0
    stall = "silent 600s before the 1800s deadline (no live child)"
    lines = []
    for i in range(3):
        lines.append(outcome(at + i, "omp:x/stalorne:-", "docs", "timeout", stall))
        lines.append(outcome(at + 300 + i, "omp:x/stalpeer:-", "pub", "timeout", stall))
    lines.append(outcome(at + 400, "omp:x/stalorne:-", "docs", "timeout", stall))
    lines.append(outcome(at + 400, "omp:x/stalorne:-", "docs", "timeout", stall))
    lines += _timeout_rows(at + 5000, "omp:x/stalorne:-", "docs", timeouts=0, yielded=5)
    lines += _timeout_rows(at + 5100, "omp:x/stalpeer:-", "pub", timeouts=0, yielded=2)
    for i in range(3):
        lines.append(outcome(at + 9000 + i, "omp:x/foorne:-", "docs", "timeout",
                             "no first output within 120s"))
        lines.append(outcome(at + 9200 + i, "omp:x/fopeer:-", "pub", "timeout",
                             "no first output within 120s"))
    lines.append(outcome(at + 9300, "omp:x/foorne:-", "docs", "timeout",
                         "no first output within 120s"))
    lines.append(outcome(at + 9300, "omp:x/foorne:-", "docs", "timeout",
                         "no first output within 120s"))
    lines += _timeout_rows(at + 9500, "omp:x/foorne:-", "docs", timeouts=0, yielded=5)
    lines += _timeout_rows(at + 9600, "omp:x/fopeer:-", "pub", timeouts=0, yielded=2)
    code, message, _digest = _evaluate(lines, at + 10000, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    stalorne = message.split("omp:x/stalorne:-: ")[1].split("; omp:")[0]
    assert "bounds stall 5" in stalorne and "multi-candidate" not in stalorne
    foorne = message.split("omp:x/foorne:-: ")[1].split("; omp:")[0]
    assert "bounds first-output 5" in foorne
    assert "5 in a multi-candidate incident" in foorne

def test_a_timeout_dominant_candidate_below_minimums_stays_green():
    at = 900_000.0
    # Too few timeouts to judge, and a mostly-yielding candidate with scattered timeouts.
    few = _timeout_rows(at, "omp:x/few:-", "docs", timeouts=4, yielded=8)
    many = _timeout_rows(at + 100, "omp:x/many:-", "docs", timeouts=6, yielded=20)
    code, _, _ = _evaluate(few + many, at + 200, window=24 * 3600,
                           timeout_window=7 * 24 * 3600)
    assert code == 0


def test_a_below_floor_timeout_candidate_is_named_green_not_dropped():
    """6 timeouts of 9 wakes is 67%: the share and timeout minimums pass but the 10-outcome
    floor does not. Dropping it silently made GREEN claim no candidate timed out on half its
    wakes while one nearly did (live: inkling-2-small). The decision stays GREEN; the row is
    named with the floor it misses."""
    at = 900_000.0
    lines = _timeout_rows(at, "omp:x/near:-", "docs", timeouts=6, yielded=3)
    code, message, digest = _evaluate(lines, at + 100, window=24 * 3600,
                                      timeout_window=7 * 24 * 3600)
    assert code == 0
    assert digest is None
    assert "near timeout-dominant" in message
    assert "omp:x/near:-: 6 timeout(s) of 9 wake(s) (67%)" in message
    assert "below the 10-outcome floor" in message


def test_a_timeout_candidate_near_the_share_threshold_is_named_green():
    """5 timeouts of 17 wakes (29%) is below the 50% RED rule but above half of it: naming the
    row keeps GREEN from reading like a candidate with no timeouts (live inkling-2-mini)."""
    at = 900_000.0
    lines = _timeout_rows(at, "omp:x/nearshare:-", "docs", timeouts=5, yielded=12)
    code, message, digest = _evaluate(lines, at + 100, window=24 * 3600,
                                      timeout_window=7 * 24 * 3600)
    assert code == 0
    assert digest is None
    assert "near the timeout-share threshold" in message
    assert "omp:x/nearshare:-: 5 timeout(s) of 17 wake(s) (29%)" in message
    assert "below the 50% timeout-share threshold" in message


def test_a_timeout_candidate_below_half_the_share_threshold_is_not_named():
    at = 900_000.0
    lines = _timeout_rows(at, "omp:x/lowsample:-", "docs", timeouts=5, yielded=16)
    code, message, _digest = _evaluate(lines, at + 100, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 0
    assert "omp:x/lowsample:-" not in message
    assert "near the timeout-share threshold" not in message


def test_a_retired_timeout_candidate_below_the_share_threshold_is_not_named():
    at = 900_000.0
    lines = _timeout_rows(at, "omp:x/oldnext:-", "docs", timeouts=5, yielded=12)
    code, message, _digest = _evaluate(lines, at + 100, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600,
                                       retired=frozenset({"omp:x/oldnext:-"}))
    assert code == 0
    assert "omp:x/oldnext:-" not in message


def test_timeout_outcomes_outside_timeout_window_do_not_count():
    now = 2_000_000.0
    at = now - 8 * 24 * 3600
    lines = _timeout_rows(at, "omp:x/old:-", "docs", timeouts=7, yielded=3)
    code, _, _ = _evaluate(lines, now, window=24 * 3600, timeout_window=7 * 24 * 3600)
    assert code == 0

def test_a_stale_timeout_cluster_reports_its_age_in_hours_not_minutes():
    """A 7-day rule can name a candidate whose newest timeout is days old: 424 min,
    then 10080 min, hides that staleness at the size a reader must judge live vs aged.
    Ages above 90 min render in hours, then days; the RED decision is unchanged."""
    now = 2_000_000.0
    at = now - 3 * 24 * 3600
    lines = _timeout_rows(at, "omp:x/stale:-", "docs", timeouts=7, yielded=3)
    code, message, _digest = _evaluate(lines, now, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "newest 3.0d ago" in message


def test_a_recent_timeout_cluster_still_reports_minutes():
    at = 900_000.0
    lines = _timeout_rows(at + 3600, "omp:x/fresh:-", "docs", timeouts=7, yielded=3)
    code, message, _digest = _evaluate(lines, at + 3600 + 1800, window=24 * 3600,
                                       timeout_window=7 * 24 * 3600)
    assert code == 2
    assert "newest 30 min ago" in message

def _cut_row(at, key, role, cut, reason):
    """One timeout outcome whose recorded bound and prose may disagree."""
    import datetime

    stamp = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({"at": stamp, "event": "outcome", "key": key, "outcome": "timeout",
                       "reason": reason, "cut": cut, "role": role, "wake": f"wake-{role}-{int(at)}"})


def test_the_recorded_cut_names_a_burn_even_when_the_reason_does_not():
    """The ledger's cut field is the bound that ended the run; prose cannot demote a hard cap."""
    at = 900_000.0
    lines = [_cut_row(at + i, "omp:x/y:-", "docs", "hard_cap", "exceeded 4200s") for i in range(4)]
    code, message, _digest = _evaluate(lines, at + 500)
    assert code == 2
    assert "omp:x/y:-" in message


def test_a_soft_deadline_cut_counts_as_a_full_slot_burn():
    """A cap at or below the soft deadline is labelled soft_deadline and still spends the slot."""
    at = 900_000.0
    lines = [_cut_row(at + i, "omp:x/y:-", "docs", "soft_deadline", "exceeded 1800s")
             for i in range(4)]
    code, message, _digest = _evaluate(lines, at + 500)
    assert code == 2
    assert "omp:x/y:-" in message


def test_an_idle_gap_cut_counts_as_a_full_slot_burn():
    """An idle gap only fires past the soft deadline, so it spent the whole slot like a hard cap."""
    at = 900_000.0
    lines = [_cut_row(at + i, "omp:x/y:-", "docs", "idle_gap", "exceeded 1800s (no output for 300s)")
             for i in range(4)]
    code, message, _digest = _evaluate(lines, at + 500)
    assert code == 2
    assert "omp:x/y:-" in message


def test_router_and_route_burn_agree_on_the_full_slot_cut_set():
    """Both entry points must count the same cut kinds; a drift silently hides or invents burns."""
    from mishe_tauftauf import engine_router as router

    cuts = ("hard_cap", "soft_deadline", "idle_gap", "tool_wait_grace", "first_output", "stall")
    for cut in cuts:
        ev = {"event": "outcome", "key": "omp:x/y:-", "outcome": "timeout", "cut": cut,
              "reason": "exceeded 1800s"}
        tally = router.outcome_tally([ev])
        assert rb.is_cut(ev) is (tally["omp:x/y:-"]["cuts"] == 1), cut
    legacy = {"event": "outcome", "key": "omp:x/y:-", "outcome": "timeout",
              "reason": "exceeded 4200s (hard cap)"}
    assert rb.is_cut(legacy) is (router.outcome_tally([legacy])["omp:x/y:-"]["cuts"] == 1)


def test_a_mixed_hard_cap_and_soft_deadline_share_counts_together():
    at = 900_000.0
    lines = ([_cut_row(at + i, "omp:x/y:-", "docs", "hard_cap", "exceeded 2100s (hard cap)")
              for i in range(2)]
             + [_cut_row(at + 10 + i, "omp:x/y:-", "docs", "soft_deadline", "exceeded 1800s")
                for i in range(2)]
             + [_cut_row(at + 20 + i, "omp:x/y:-", "docs", "hard_cap", "exceeded 2100s (hard cap)")
                for i in range(2)])
    code, message, _digest = _evaluate(lines, at + 500)
    assert code == 2
    assert "6 hard cap" in message or "cut(s)" in message


def test_a_non_cap_cut_is_not_a_burn_even_when_the_reason_says_hard_cap():
    """A stall or first-output cut did not spend the slot at the ceiling, whatever the text says."""
    at = 900_000.0
    lines = [_cut_row(at + i, "omp:x/y:-", "docs", "first_output", "hard cap reached before output")
             for i in range(4)]
    code, _message, _digest = _evaluate(lines, at + 500)
    assert code == 0


def test_rows_without_a_cut_field_keep_the_reason_fallback():
    """Historical rows predate the field: their hard-cap prose still counts."""
    at = 900_000.0
    lines = _rows(at, "omp:x/y:-", "docs", cut=4)
    code, _message, _digest = _evaluate(lines, at + 500)
    assert code == 2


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


def test_malformed_row_with_below_floor_timeouts_is_unknown_not_green():
    """A malformed row plus a below-floor timeout candidate must stay UNKNOWN.
    The floored row is not confirmed burn, and a partial ledger cannot certify GREEN
    (review finding on release 384e1559e349)."""
    at = 900_000.0
    lines = _timeout_rows(at, "omp:x/near:-", "docs", timeouts=6, yielded=3) + ["{not json"]
    code, message, digest = _evaluate(lines, at + 100, window=24 * 3600,
                                      timeout_window=7 * 24 * 3600)
    assert code == 3
    assert "UNKNOWN 1 malformed routing ledger record(s)" in message
    assert digest is None


def _write_routes(home, retired=()):
    path = home / "engine" / "routes.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "roles": {}, "retired": list(retired)}) + "\n")
    return path


def test_main_reports_unknown_when_the_ledger_is_missing(tmp_path):
    assert rb.main(["--home", str(tmp_path)]) == 3


def test_main_reads_the_ledger_and_reports_red(tmp_path):
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    import time

    now = time.time()
    lines = _rows(now - 600, "omp:inkling-local/inkling-2-mini:-", "rust-plan", cut=7, yielded=1)
    ledger.write_text("\n".join(lines) + "\n")
    _write_routes(tmp_path)
    assert rb.main(["--home", str(tmp_path)]) == 2


def test_main_reads_only_a_bounded_ledger_tail(tmp_path, monkeypatch):
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    import time

    now = time.time()
    lines = _rows(now - 600, "omp:inkling-local/inkling-2-mini:-", "rust-plan", cut=7, yielded=1)
    ledger.write_text("\n".join(lines) + "\n")
    _write_routes(tmp_path)
    real = Path.read_text

    def forbidden(self, *args, **kwargs):
        if self.name == "routing-ledger.jsonl":
            raise AssertionError("route-burn must not read the whole ledger")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", forbidden)
    assert rb.main(["--home", str(tmp_path)]) == 2


def test_main_reports_unknown_for_a_malformed_only_ledger_tail(tmp_path):
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{not json\n", encoding="utf-8")
    _write_routes(tmp_path)
    assert rb.main(["--home", str(tmp_path)]) == 3


def test_main_reports_green_for_a_retired_burner(tmp_path):
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    import time

    now = time.time()
    lines = _rows(now - 600, "omp:x/old:-", "rust-plan", cut=7, yielded=1)
    ledger.write_text("\n".join(lines) + "\n")
    _write_routes(tmp_path, retired=[{"engine": "omp", "model": "x/old", "account": None}])
    assert rb.main(["--home", str(tmp_path)]) == 0


def test_main_reports_unknown_when_routes_are_missing(tmp_path):
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("")
    assert rb.main(["--home", str(tmp_path)]) == 3


def test_main_reports_unknown_when_routes_are_invalid(tmp_path):
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("")
    (tmp_path / "engine" / "routes.json").write_text("{not json")
    assert rb.main(["--home", str(tmp_path)]) == 3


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


def _turn_line(text):
    return json.dumps({"type": "message_end", "message": {"role": "assistant",
                                                          "content": [{"type": "text", "text": text}]}})


def _tool_line():
    return json.dumps({"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "toolCall", "name": "bash",
                                          "arguments": {"command": "date -u"}, "intent": "clock"}]}})


def _tool_execution_line(event, is_error=False):
    row = {"type": event, "toolCallId": "call-1", "toolName": "bash"}
    if event == "tool_execution_end":
        row.update(result={"content": [{"type": "text", "text": "done"}]}, isError=is_error)
    else:
        row.update(args={"command": "date -u"}, intent="clock")
    return json.dumps(row)


def _write_wake(home, wake, lines):
    path = home / "wakes" / f"{wake}.prompt.out.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def _write_work_record(home, wake, **updates):
    path = home / "wakes" / f"{wake}.work.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"claimed_result": None, "artifacts": [], "commits_attributed": [],
              "commits_observed": [], "check_latencies": [],
              "classification": "commit-observed"}
    record.update(updates)
    path.write_text(json.dumps(record))
    return path


def test_cut_work_summary_pairs_wake_local_results_and_keeps_missing_unknown(tmp_path):
    at = time.time() - 600
    lines = _rows(at, "omp:x/y", "docs", cut=3, yielded=1)
    wakes = [json.loads(line)["wake"] for line in lines
             if "hard cap" in json.loads(line).get("reason", "x")]
    _write_work_record(tmp_path, wakes[0], claimed_result="verified", artifacts=[{"path": "a"}],
                       commits_attributed=["abc"], check_latencies=[1.0],
                       classification="commit-attributed")
    _write_work_record(tmp_path, wakes[1], commits_observed=["shared-sha"])
    # The third cut has no work record, so it remains unobserved rather than an empty result.

    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)

    assert code == 2
    assert "work evidence from cut wakes -> 2/3 readable work record(s)" in message
    assert "1 claimed task result(s), 1 artifact(s), 1 attributed commit(s), 1 check record(s)" in message
    assert "1 commit-observed record(s)" in message


def test_no_prose_cut_wakes_are_not_called_tool_only(tmp_path):
    """No assistant text does not reveal the stream's complete content-block types."""
    at = time.time() - 600
    lines = _rows(at, "omp:inkling-local/inkling-2-mini:-", "rust-plan", cut=3, yielded=1)
    for wake in {json.loads(line)["wake"] for line in lines
                 if "hard cap" in json.loads(line).get("reason", "x")}:
        _write_wake(tmp_path, wake, [_tool_line()] * 12)
    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)
    assert code == 2
    assert "3 cut(s) of 4 wake(s)" in message
    assert "all readable cut streams had no assistant prose" in message
    assert "content-block types are not distinguished" in message
    assert "tool-only loop" not in message
    assert "3 of 3 cut wake stream(s) with a readable turn wrote no prose" in message


def test_cut_stream_summary_counts_tool_results_and_errors(tmp_path):
    at = time.time() - 600
    lines = _rows(at, "omp:x/y", "docs", cut=3, yielded=1)
    for index, wake in enumerate(json.loads(line)["wake"] for line in lines
                                 if "hard cap" in json.loads(line).get("reason", "x")):
        _write_wake(tmp_path, wake, [
            _tool_line(), _tool_execution_line("tool_execution_start"),
            _tool_execution_line("tool_execution_end", is_error=(index == 1)),
        ])
    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)
    assert code == 2
    assert "3 tool call(s), 3 result(s), 1 error(s)" in message


def test_a_cut_wake_that_wrote_prose_is_not_called_tool_only(tmp_path):
    at = time.time() - 600
    lines = _rows(at, "omp:x/y:-", "docs", cut=3, yielded=1)
    for wake in {json.loads(line)["wake"] for line in lines
                 if "hard cap" in json.loads(line).get("reason", "x")}:
        _write_wake(tmp_path, wake, [_tool_line(), _turn_line("Working on it " * 40)])
    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)
    assert code == 2
    assert "0 of 3 cut wake stream(s) with a readable turn wrote no prose" in message
    assert "engineering defect" not in message


def _handoff_line():
    """One threshold compaction that carries the goal into a fresh context, as the engine writes it."""
    return json.dumps({"type": "auto_compaction_start", "reason": "threshold",
                       "action": "handoff"}, separators=(",", ":"))


def test_handoff_compactions_are_named_with_the_per_wake_peak(tmp_path):
    """Report handoffs and no-prose counts as stream shape, per wake.

    The 2026-12-01/02 inkling cuts (4-9 handoffs, zero prose turns) read as prose-free but not as
    tool-only: the turns carry thinking and tool calls. These counts do not establish whether useful
    work happened between handoffs. The cause clause separates the total from the single worst wake
    so a triage reader sees "45 compactions, 8 on one wake", not a shape that a three-wake sample
    with one hop each would misstate.
    """
    at = time.time() - 600
    lines = _rows(at, "omp:inkling-local/inkling-2-mini:-", "rust-plan", cut=3, yielded=1)
    for wake in {json.loads(line)["wake"] for line in lines
                 if "hard cap" in json.loads(line).get("reason", "x")}:
        _write_wake(tmp_path, wake, [_handoff_line(), _tool_line(), _handoff_line(), _tool_line(),
                                     _tool_line()])
    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)
    assert code == 2
    assert "6 handoff compaction(s) carried the goal into a fresh context, 2 on one wake" in message
    assert "3 wake(s) with no prose turn in the read stream tail" in message


def test_a_single_handoff_is_not_counted_as_a_compact_loop(tmp_path):
    """One compaction is normal wake shape; the clause must not manufacture a loop from it."""
    at = time.time() - 600
    lines = _rows(at, "omp:x/y:-", "docs", cut=3, yielded=1)
    for wake in {json.loads(line)["wake"] for line in lines
                 if "hard cap" in json.loads(line).get("reason", "x")}:
        _write_wake(tmp_path, wake, [_handoff_line(), _tool_line()])
    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)
    assert code == 2
    assert "3 handoff compaction(s) carried the goal into a fresh context, 1 on one wake" in message
    assert "0 wake(s) with no prose turn in the read stream tail" in message


def test_handoffs_with_prose_turns_are_reported_but_not_compact_only(tmp_path):
    """A wake that handed off and still wrote was looping towards an answer, not away from one."""
    at = time.time() - 600
    lines = _rows(at, "omp:a/b:-", "pub", cut=3, yielded=1)
    for wake in {json.loads(line)["wake"] for line in lines
                 if "hard cap" in json.loads(line).get("reason", "x")}:
        _write_wake(tmp_path, wake, [_handoff_line(), _turn_line("Half the section is written" * 20)])
    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)
    assert code == 2
    assert "3 handoff compaction(s)" in message
    assert "0 wake(s) with no prose turn in the read stream tail" in message
    assert "engineering defect" not in message


def test_missing_cut_streams_leave_the_cause_absent_not_unknown(tmp_path):
    """The ledger is the source of truth; unreadable streams only drop the cause clause."""
    at = time.time() - 600
    lines = _rows(at, "omp:x/y:-", "docs", cut=4, yielded=0)
    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)
    assert code == 2
    assert "cause from cut streams" not in message
    assert "4 cut(s) of 4 wake(s)" in message


def test_diagnose_cut_wakes_returns_none_without_a_stream(tmp_path):
    assert rb.diagnose_cut_wakes(tmp_path, ["wake-nope"]) is None


def test_diagnose_cut_wakes_reads_past_a_large_tail(tmp_path):
    wake = "wake-docs-1"
    filler = "x" * 20000
    path = _write_wake(tmp_path, wake, [_turn_line(filler)] * 250 + [_turn_line("answer")])
    assert path.stat().st_size > rb.TAIL_BYTES
    found = rb.diagnose_cut_wakes(tmp_path, [wake])
    # Only the retained tail is read, so the count is the turns inside it, not the file's.
    assert found["read"] == 1 and found["no_prose"] == 0
    assert 0 < found["turns"] < 250


def _thinking_line():
    """An assistant turn that carries only a thinking block: no text, so no prose."""
    return json.dumps({"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "thinking", "thinking": "reasoning only"}]}})


def test_thinking_only_cut_wakes_count_as_no_prose(tmp_path):
    """The 2026-12-04 03:54Z health hard cap: 90 assistant turns, 3 thinking-only, 0 text.

    A turn that emits reasoning but no text is still unable to answer, so it must count
    as no-prose without inferring the types of its other content blocks.
    """
    at = time.time() - 600
    lines = _rows(at, "omp:nvidia/mistralai/mistral-large-4-1t-a52b:-", "health", cut=3, yielded=1)
    for wake in {json.loads(line)["wake"] for line in lines
                 if "hard cap" in json.loads(line).get("reason", "x")}:
        _write_wake(tmp_path, wake, [_thinking_line(), _tool_line(), _tool_line()])
    code, message, _digest = _evaluate(lines, at + 600, home=tmp_path)
    assert code == 2
    assert "3 of 3 cut wake stream(s) with a readable turn wrote no prose" in message
    assert "all readable cut streams had no assistant prose" in message


def test_main_reports_the_cause_for_a_real_plant_ledger(tmp_path):
    ledger = tmp_path / "engine" / "routing-ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    now = time.time()
    lines = _rows(now - 600, "omp:inkling-local/inkling-2-mini:-", "rust-plan", cut=3, yielded=1)
    ledger.write_text("\n".join(lines) + "\n")
    for wake in {json.loads(line)["wake"] for line in lines
                 if "hard cap" in json.loads(line).get("reason", "x")}:
        _write_wake(tmp_path, wake, [_tool_line()] * 9)
    _write_routes(tmp_path)
    assert rb.main(["--home", str(tmp_path)]) == 2

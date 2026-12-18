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
                         "at": _iso(select_at + 60)})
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


def test_slot_full_split_counts_holders_at_key(pw):
    # Five holders select at NOW-2000 and finish at NOW-100; a sixth wake keyed
    # at NOW-1900 queued while all five held slots, so it reads slot-full even
    # though it only selected at NOW-1500. A seventh, keyed after the holders
    # finished, waits short slot-free. Holders are counted at the KEY epoch: a
    # wake that queued slot-free is not reclassified by later starts.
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
    # Both counts name the OTHER wakes covering this key: five queued or
    # running for genome, none for health (its own span is excluded, not
    # counted as 1). Post-select duration is outcome minus first select
    # (genome 100 s, health 30 s), independent of the pre-select wait.
    assert by_role["genome"] == (400.0, 5.0, 5.0, 100.0)
    assert by_role["health"] == (10.0, 0.0, 0.0, 30.0)


def test_detail_reports_post_select_duration_by_alive_band(pw, tmp_path):
    # A crowded wake (alive >5 at key) that waited long before select but ran
    # no longer after it: the detail must show both halves so a reader can
    # tell queueing from host saturation. Verdict stays AMBER at baseline.
    home = make_home(tmp_path, [10.0] * 29 + [1000.0])
    code, lines = pw.evaluate(home, NOW)
    assert any("post-select duration p50 by alive at key" in ln for ln in lines)
    assert any("wake(s)" in ln for ln in lines if "post-select" in ln)


def test_occupancy_spans_from_key_not_select(pw):
    # A wake that queued for 1000 s holds its slot the whole time it waited: the
    # start claims the slot before the router selects. Spanning from the select
    # would count no holder while it waited and report the plant idle.
    wake = f"wake-docs-{int((NOW - 1100) * 1e9)}"
    events = [
        {"event": "select", "wake": wake, "at": _iso(NOW - 100)},
        {"event": "outcome", "wake": wake, "at": _iso(NOW - 50)},
    ]
    spans = pw._wake_spans(events, NOW)
    assert spans == [(NOW - 1100, NOW - 50)]


def test_slot_holders_span_from_key_like_alive(pw):
    # Two wakes hold slots from their key epochs and select much later. A third
    # wake keyed while both hold computes the SAME count for holders and alive:
    # a slot is held from the key epoch (the start claims it before the router
    # selects), so [select, outcome) spans undercount holders by the whole
    # pre-select wait and can report a queued wake as slot-free.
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
    assert by_role["genome"] == (2.0, 2.0)

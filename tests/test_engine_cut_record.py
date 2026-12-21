"""A cut run names the bound that ended it, so the work record can tell a cut from a clean finish.

Operator DM (2026-11-28): pub wake wake-pub-1795828299484870481 ran 2255 s with no cut field, so
a cut could not be told from a clean finish. Every EngineTimeout now carries ``cut`` and ``cut_at``.
"""
import os
import sys
import time
from pathlib import Path

import pytest

from mishe_tauftauf import engine_process as proc
from mishe_tauftauf import work_receipts
from mishe_tauftauf.wake import EngineTimeout

SILENT = "import time\ntime.sleep(60)\n"


def test_a_silent_engine_records_the_first_output_cut(tmp_path: Path):
    before = time.time()
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", SILENT], env=dict(os.environ), cwd=tmp_path,
                         timeout=30, stdout_to=tmp_path / "stream", hard_timeout=60, idle_gap=5.0,
                         first_output_s=1.0, first_event=lambda: False)
    assert caught.value.cut == "first_output"
    assert before <= caught.value.cut_at <= time.time()
    detail = caught.value.detail
    assert detail["elapsed_s"] >= 1.0
    assert detail["stream_bytes"] == 0, "the silent engine wrote nothing before the cut"
    assert detail["awaiting_tools"] is False


def test_a_hard_cap_cut_is_named(tmp_path: Path):
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", "import time,sys\nprint('x',flush=True)\ntime.sleep(60)\n"],
                         env=dict(os.environ), cwd=tmp_path, timeout=0.5, stdout_to=tmp_path / "stream",
                         hard_timeout=1.0, idle_gap=0.5)
    assert caught.value.cut == "hard_cap"


def test_a_hard_cap_records_the_state_that_deferred_earlier_cuts(tmp_path: Path):
    # The child prints once and sleeps with no children of its own: the stall and idle
    # branches can each see a confirmed childless engine, but their gaps are far longer
    # than the cap, so the hard cap is the bound that fires and its detail says why.
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", "import time,sys\nprint('x',flush=True)\ntime.sleep(60)\n"],
                         env=dict(os.environ), cwd=tmp_path, timeout=0.4, stdout_to=tmp_path / "stream",
                         hard_timeout=1.0, idle_gap=30.0, stall_gap=30.0)
    assert caught.value.cut == "hard_cap"
    detail = caught.value.detail
    assert detail["awaiting_tools"] is False
    assert detail["awaiting_job"] is False
    assert detail["jobs"] == {}
    # idle_gap is 30 s: an idle_s well under it shows the cap fired while the engine was
    # still producing, so the stall and idle branches really were deferred, not merely typed.
    assert 0 <= detail["idle_s"] < 10.0, "the engine was producing, not idle, at the 1s cap"


def test_a_cut_without_a_bound_has_no_detail():
    assert EngineTimeout("exceeded").detail is None


def test_a_timeout_without_a_bound_has_no_cut_kind():
    assert EngineTimeout("exceeded").cut is None


def test_complete_writes_the_cut_into_the_work_record(tmp_path: Path, monkeypatch):
    root = tmp_path / "wakes"
    root.mkdir()
    (root / "k1.work-start.json").write_text('{"role":"genome","repo":"%s","head_start":"a"}' % tmp_path)
    seen = {}
    monkeypatch.setattr(work_receipts, "finish", lambda *a, **k: {"head_end": None, "commits_attributed": []})
    monkeypatch.setattr(work_receipts, "write_json", lambda path, data: seen.update(data=data))
    monkeypatch.setattr(work_receipts, "read_json", lambda path: (
        {"role": "genome", "repo": str(tmp_path), "head_start": "a"} if path.name.endswith("start.json") else {}))
    work_receipts.complete(tmp_path, "k1", now=1.0, engine_seconds=2.0,
                           cut={"kind": "stall", "at": 1794000000.0})
    assert seen["data"]["cut"] == {"kind": "stall", "at": 1794000000.0}
    work_receipts.complete(tmp_path, "k1", now=1.0, engine_seconds=2.0)
    assert seen["data"]["cut"] == {"kind": "none", "at": None}


def test_a_silent_childless_engine_past_the_soft_deadline_is_an_idle_gap_cut(tmp_path: Path, monkeypatch):
    # No live child and no job wait: the silence is real, so the cut stays idle_gap and is not
    # relabelled as a tool wait by the grace-bound split.
    monkeypatch.setattr(proc.proc_table, "children_by_parent", lambda: {})
    with pytest.raises(EngineTimeout) as caught:
        proc.run_bounded([sys.executable, "-c", "print('x', flush=True)\nimport time\ntime.sleep(60)\n"],
                         env=dict(os.environ), cwd=tmp_path, timeout=2, stdout_to=tmp_path / "stream",
                         hard_timeout=60, idle_gap=1.0, stall_gap=600.0)
    assert caught.value.cut == "idle_gap"
    detail = caught.value.detail
    assert detail["idle_s"] >= 1.0, "the cut must record how long the engine was silent"
    assert detail["awaiting_tools"] is False
    assert detail["awaiting_job"] is False
    assert detail["jobs"] == {}

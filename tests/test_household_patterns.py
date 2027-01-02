import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from household_patterns import (frame_changes, load_living_frames, daily_hourly,
                                score_h2, score_h4)

def _row(t, grid, luma=80.0):
    row = {"captured_at_epoch_s": t, "grid": grid, "mean_luma": luma,
           "status": "ok", "room": "living room"}
    if luma is None:
        row.pop("mean_luma")
    return row


def _ts(day_hour):
    return dt.datetime.fromisoformat(day_hour).replace(tzinfo=dt.timezone.utc).timestamp()


def test_dim_pairs_do_not_crown_evening_peak():
    # Live replay 2026-12-15: 7 of 36 scored days flip their peak hour when
    # dim (<20 luma) pairs are excluded, as map_tiles._dim_bucket already
    # excludes dim buckets. A huge dim change at 21Z must not win over a
    # modest lit change at 14Z.
    rows = []
    base = _ts("2026-12-08T14:00:00")
    for i in range(4):
        rows.append(_row(base + i * 10, [0, 0, 0, 0], luma=80.0))
        rows.append(_row(base + i * 10 + 5, [10, 0, 0, 0], luma=80.0))
    dim_base = _ts("2026-12-08T21:00:00")
    for i in range(4):
        rows.append(_row(dim_base + i * 10, [0, 0, 0, 0], luma=10.0))
        rows.append(_row(dim_base + i * 10 + 5, [255, 255, 255, 255], luma=10.0))
    # Six lit hours so the day scores; 14Z is the only lit peak.
    for h in (6, 8, 10, 12, 16, 18):
        t = _ts(f"2026-12-08T{h:02d}:00:00")
        rows.append(_row(t, [0, 0, 0, 0], luma=80.0))
        rows.append(_row(t + 5, [1, 0, 0, 0], luma=80.0))
        rows.append(_row(t + 10, [0, 0, 0, 0], luma=80.0))
        rows.append(_row(t + 15, [1, 0, 0, 0], luma=80.0))
    rows.sort(key=lambda r: r["captured_at_epoch_s"])
    changes = frame_changes(rows)
    assert all(dt.datetime.fromtimestamp(t, dt.timezone.utc).hour != 21
               for t, _ in changes)
    day_rows, n, hits = score_h2(daily_hourly(changes))
    assert n == 1
    assert day_rows[0]["peak_hour_utc"] == 14
    assert hits == 0


def test_pair_without_recorded_luma_stays_evidence():
    rows = [_row(1000.0, [0, 0], luma=None), _row(1010.0, [255, 255], luma=None)]
    assert frame_changes(rows) == [(1010.0, 1.0)]


def test_load_living_frames_keeps_dim_rows_for_frame_changes_to_drop(tmp_path):
    path = tmp_path / "signatures.jsonl"
    import json
    rows = [_row(1000.0, [0], luma=10.0), _row(1010.0, [255], luma=10.0)]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert len(load_living_frames(path)) == 2
    assert frame_changes(load_living_frames(path)) == []


def _run(start, minutes, luma, motion_at=None):
    """One frame per minute for ``minutes``; an optional grid jump at ``motion_at``."""
    rows = []
    for i in range(minutes + 1):
        grid = [0, 0, 0, 0]
        if motion_at is not None and i >= motion_at:
            grid = [255, 255, 255, 255]
        elif motion_at is not None and i == motion_at - 1:
            grid = [0, 0, 0, 0]
        rows.append(_row(start + i * 60, grid, luma=luma))
    return rows


def test_h4_lights_out_within_30_min_of_last_motion_is_a_hit():
    start = _ts("2026-12-08T20:00:00")
    lit = _run(start, 35, 80.0, motion_at=20)
    dim = _run(start + 36 * 60, 35, 15.0)
    events, n, hits = score_h4(lit + dim)
    assert n == 1 and hits == 1
    assert events[0]["hit"] is True
    assert events[0]["gap_s"] == 16 * 60


def test_h4_lights_out_much_after_last_motion_is_a_miss():
    start = _ts("2026-12-08T20:00:00")
    lit = _run(start, 70, 80.0, motion_at=10)
    dim = _run(start + 71 * 60, 35, 15.0)
    events, n, hits = score_h4(lit + dim)
    assert n == 1 and hits == 0
    assert events[0]["gap_s"] == 61 * 60


def test_h4_short_dim_blip_is_not_a_lights_out_event():
    start = _ts("2026-12-08T20:00:00")
    lit = _run(start, 35, 80.0, motion_at=25)
    blip = _run(start + 36 * 60, 10, 15.0)
    lit2 = _run(start + 47 * 60, 35, 80.0, motion_at=20)
    dim = _run(start + 83 * 60, 35, 15.0)
    events, n, hits = score_h4(lit + blip + lit2 + dim)
    assert n == 1 and hits == 1
    assert len(events) == 1


def test_h4_lit_run_without_measured_motion_is_unscored():
    start = _ts("2026-12-08T20:00:00")
    lit = _run(start, 35, 80.0)
    dim = _run(start + 36 * 60, 35, 15.0)
    events, n, hits = score_h4(lit + dim)
    assert n == 0 and hits == 0
    assert events[0]["scored"] is False

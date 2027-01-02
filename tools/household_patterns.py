#!/usr/bin/env python3
"""Score the household hypothesis registry against the data we have.

Reads SITE/spatial/work/household/hypotheses.jsonl and the living-room
signature frames, writes SITE/spatial/work/household/patterns.json and appends
one history line to pattern_scores.jsonl per run. The `household-patterns`
duty (duties.json) runs it hourly so the senses window's PATTERNS line stays
fresh.

Honesty: a day scored here was already in the data when the hypothesis was
written, so the numbers are retrospective. Status stays NEW until a day is
predicted before it is read (holdout, not yet implemented).
"""
import argparse
import datetime as dt
import json
import math
import os
import statistics
import sys
from collections import defaultdict
from pathlib import Path

WORK = Path("spatial/work/household")
MIN_HOURS_PER_DAY = 6
MIN_PAIRS_PER_HOUR = 3
MAX_GAP_S = 300
DIM_LUMA = 20.0  # mirrors map_tiles.DIM_LUMA: below this mean luma motion is unmeasurable (sensor floor)
LIGHTS_OUT_MIN_S = 1800  # a lights-out event needs lit and dim runs each >= 30 min
MOTION_CHANGE = 0.02  # lit-pair grid change above ~p90 of lit pairs (~0.024); filters camera noise
WITHIN_S = 1800  # H4: lights out follows last motion within 30 min


def site_home(arg):
    if arg:
        return Path(arg)
    env = os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME")
    if not env:
        sys.exit("no site: pass --site or set MISHE_TAUFTAUF_HOME")
    return Path(env)


def load_living_frames(path):
    rows = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("status") != "ok" or row.get("room") != "living room":
            continue
        if "captured_at_epoch_s" not in row or not row.get("grid"):
            continue
        rows.append(row)
    rows.sort(key=lambda r: r["captured_at_epoch_s"])
    return rows


def frame_changes(rows):
    out = []
    for a, b in zip(rows, rows[1:]):
        gap = b["captured_at_epoch_s"] - a["captured_at_epoch_s"]
        if gap <= 0 or gap > MAX_GAP_S:
            continue
        # A pair touching a frame below the dim floor carries no measurable
        # motion, so it cannot crown a day's peak hour. A frame without a
        # recorded mean_luma stays evidence (pre-luma signatures).
        if any(isinstance(r.get("mean_luma"), (int, float)) and r["mean_luma"] < DIM_LUMA
               for r in (a, b)):
            continue
        ga, gb = a["grid"], b["grid"]
        if len(ga) != len(gb):
            continue
        out.append((b["captured_at_epoch_s"], _grid_change(ga, gb)))
    return out


def _grid_change(ga, gb):
    return sum(abs(x - y) for x, y in zip(ga, gb)) / len(ga) / 255.0


def light_runs(rows):
    """Split living-room frames into lit/dim runs; a gap > MAX_GAP_S ends a run."""
    runs = []
    state = start = last = None
    run = []
    for row in rows:
        luma = row.get("mean_luma")
        if not isinstance(luma, (int, float)):
            continue
        t = row["captured_at_epoch_s"]
        if last is not None and t - last > MAX_GAP_S:
            if state is not None:
                runs.append((state, start, last, run))
            state = None
            run = []
        s = "dim" if luma < DIM_LUMA else "lit"
        if state is None:
            state, start, run = s, t, []
        elif s != state:
            runs.append((state, start, last, run))
            state, start, run = s, t, []
        run.append(row)
        last = t
    if state is not None:
        runs.append((state, start, last, run))
    return runs


def _last_motion_before(lit_rows):
    last = None
    for a, b in zip(lit_rows, lit_rows[1:]):
        gap = b["captured_at_epoch_s"] - a["captured_at_epoch_s"]
        if gap <= 0 or gap > MAX_GAP_S:
            continue
        if _grid_change(a["grid"], b["grid"]) > MOTION_CHANGE:
            last = b["captured_at_epoch_s"]
    return last


def score_h4(rows):
    """H4: lights out follows the last measurable living-room motion within 30 min.

    A lights-out event is a lit run (mean_luma >= DIM_LUMA) of at least
    LIGHTS_OUT_MIN_S followed by a dim run of at least LIGHTS_OUT_MIN_S; its
    time is the first dim frame (the lights-out is observed between the last
    lit and the first dim frame, ~2.7 min apart). Motion is a lit frame pair
    whose grid change exceeds MOTION_CHANGE. A lit run with no measured motion
    leaves the event unscored rather than inventing a gap.
    """
    runs = light_runs(rows)
    events = []
    for (state, _start, end, run), (nstate, nstart, nend, _nrun) in zip(runs, runs[1:]):
        if state != "lit" or nstate != "dim":
            continue
        if end - _start < LIGHTS_OUT_MIN_S or nend - nstart < LIGHTS_OUT_MIN_S:
            continue
        utc = dt.datetime.fromtimestamp(nstart, dt.timezone.utc).isoformat(timespec="seconds")
        motion = _last_motion_before(run)
        if motion is None:
            events.append({"utc": utc, "scored": False,
                           "reason": "no measured motion in the lit run"})
            continue
        gap = nstart - motion
        events.append({"utc": utc, "scored": True, "gap_s": round(gap, 1),
                       "hit": gap <= WITHIN_S})
    scored = [e for e in events if e["scored"]]
    hits = sum(1 for e in scored if e["hit"])
    return events, len(scored), hits


def daily_hourly(changes):
    bins = defaultdict(list)
    for t, change in changes:
        d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
        bins[(d.date().isoformat(), d.hour)].append(change)
    per_day = defaultdict(dict)
    for (day, hour), values in bins.items():
        if len(values) >= MIN_PAIRS_PER_HOUR:
            per_day[day][hour] = statistics.median(values)
    return per_day


def wilson(hits, n, z=1.96):
    if n == 0:
        return None
    p = hits / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [round(centre - half, 3), round(centre + half, 3)]


def score_h2(per_day):
    rows = []
    for day in sorted(per_day):
        hours = per_day[day]
        if len(hours) < MIN_HOURS_PER_DAY:
            rows.append({"day": day, "scored": False, "reason": f"thin day ({len(hours)} hours)"})
            continue
        peak = max(hours, key=lambda h: hours[h])
        rows.append({"day": day, "scored": True, "peak_hour_utc": peak,
                     "hit": 20 <= peak < 24})
    scored = [r for r in rows if r["scored"]]
    hits = sum(1 for r in scored if r["hit"])
    return rows, len(scored), hits


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--site", help="site home (default: MISHE_TAUFTAUF_HOME or MISHE_SEED_HOME)")
    args = ap.parse_args()
    home = site_home(args.site)
    work = home / WORK
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    registry = [json.loads(l) for l in (work / "hypotheses.jsonl").read_text().splitlines() if l.strip()]
    frames = load_living_frames(work / "signatures.jsonl")
    per_day = daily_hourly(frame_changes(frames))
    day_rows, n, hits = score_h2(per_day)
    h4_rows, h4_n, h4_hits = score_h4(frames)

    for hyp in registry:
        if hyp["id"] == "H2-living-evening-peak":
            hyp["n"] = n
            hyp["hits"] = hits
            hyp["hit_rate"] = round(hits / n, 3) if n else None
            hyp["interval95"] = wilson(hits, n)
            hyp["status"] = "UNKNOWN" if n == 0 else "NEW"
            hyp["last_tested_utc"] = now
            hyp["days"] = day_rows
            hyp["retrospective"] = True
        elif hyp["id"] == "H4-lights-out-after-motion":
            hyp["n"] = h4_n
            hyp["hits"] = h4_hits
            hyp["hit_rate"] = round(h4_hits / h4_n, 3) if h4_n else None
            hyp["interval95"] = wilson(h4_hits, h4_n)
            hyp["status"] = "UNKNOWN" if h4_n == 0 else "NEW"
            hyp["last_tested_utc"] = now
            hyp["events"] = h4_rows
            hyp["retrospective"] = True
            hyp["test"] = ("per lights-out event (lit run >= 30 min then dim run >= 30 min, "
                           "mean_luma 20; frame cadence ~2.7 min): hit if the first dim frame is "
                           "within 30 min of the last lit frame pair whose grid change > 0.02; "
                           "events with no measured motion are unscored")

    out = {"generated_utc": now, "frames_living_room": len(frames),
           "hypotheses": registry}
    (work / "patterns.json").write_text(json.dumps(out, indent=1) + "\n")
    with (work / "pattern_scores.jsonl").open("a") as fh:
        fh.write(json.dumps({"utc": now, "H2": {"n": n, "hits": hits},
                             "H4": {"n": h4_n, "hits": h4_hits}}) + "\n")

    for hyp in registry:
        rate = hyp.get("hit_rate")
        shown = "-" if rate is None else f"{rate:.2f} {hyp.get('interval95')}"
        print(f"{hyp['id']:<28} n={hyp['n']:<3} rate={shown:<22} {hyp['status']}")


if __name__ == "__main__":
    main()

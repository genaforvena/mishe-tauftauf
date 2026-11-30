#!/usr/bin/env python3
"""Learned map priors from the hourly feature store, scored on held-out days before use.

Reads SITE/features/house-hourly.jsonl (tools/household_features.py) and, for each room with
bedroom camera motion, learns the probability that the room's "presence proxy" is active at each
UTC hour of day. The proxy is deliberately crude and is named as such: an hour is active when the
room's camera motion is above the median of its training hours. It is a stand-in for occupancy,
not occupancy; no labels and no people are involved.
Training: the final per-hour prior uses all camera-available hours. Validation holds out
one UTC date at a time and fits on every other date, so repeated hours from a few days
cannot satisfy the independent-day gate. Only hours whose bedroom camera frames were
available enter the series — an hour with every frame unavailable carries no motion
reading even when the producer writes a number. A learned hour needs at least MIN_N
training samples, otherwise it stays null and the renderer falls back.

Scoring: each held-out day's labels use that fold's training-only median. Per-hour Brier
scores compare the learned prior (or hand-set fallback) with the hand-set constant.
Adoption requires both MIN_HELDOUT night hours and MIN_HELDOUT_DAYS distinct held-out
dates, then a strict aggregate Brier win. This is leave-one-day-out evidence, not a
prospective trial; the renderer keeps the hand-set prior for every thin or losing hour.

Writes SITE/senses/map/priors.json (derived numbers only; never committed).

usage: python3 -I tools/map_priors.py --site SITE [--now EPOCH]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import statistics
import sys

MIN_N = 3
MIN_HELDOUT = 20
MIN_HELDOUT_DAYS = 20
STALE_HOURS = 48
HAND_NIGHT = 0.4
NIGHT_UTC = (21, 5)  # same assumed window as tools/map_render.py


def in_night(hour):
    start, end = NIGHT_UTC
    return hour >= start or hour < end


def load_rows(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get("t"), (int, float)):
                    rows.append(r)
    except OSError:
        return None
    return rows


def _quartiles(xs):
    xs = sorted(xs)
    if len(xs) < 2:
        return xs[0], xs[0]
    q = statistics.quantiles(xs, n=4)
    return q[0], q[2]


def describe(rows):
    """Per hour-of-day median and interquartile spread of motion, light and sound, with sample counts.

    Descriptive only: nothing here feeds the renderer. Hour-of-week needs more weeks than the store
    holds (about 16 days, so about two samples per cell); it is deferred to 2026-12-12 when three
    weeks of history exist. Sound comes from the living room's derived rms_p50 (no raw audio).
    """
    fields = {
        "bedroom_motion": ("camera", "bedroom", "motion"),
        "bedroom_luma": ("camera", "bedroom", "luma_mean"),
        "livingroom_luma": ("camera", "living room", "luma_mean"),
        "livingroom_motion": ("camera", "living room", "motion"),
        "livingroom_sound_rms_p50": ("audio", "livingroom", "rms_p50"),
    }
    acc = {k: {h: [] for h in range(24)} for k in fields}
    for r in rows:
        h = dt.datetime.fromtimestamp(r["t"], dt.timezone.utc).hour
        for key, (sec, room, field) in fields.items():
            v = r.get(sec, {}).get(room, {})
            if isinstance(v, dict) and isinstance(v.get(field), (int, float)):
                acc[key][h].append(float(v[field]))
    out = {}
    for key, per_hour in acc.items():
        cells = {}
        for h in range(24):
            xs = per_hour[h]
            if not xs:
                cells[str(h)] = {"n": 0, "median": None, "iqr": None}
                continue
            lo, hi = _quartiles(xs)
            cells[str(h)] = {"n": len(xs), "median": round(statistics.median(xs), 4),
                             "iqr": [round(lo, 4), round(hi, 4)]}
        out[key] = cells
    return out


def build(site, now):
    path = os.path.join(site, "features", "house-hourly.jsonl")
    rows = load_rows(path)
    out = {"v": 2, "generated_utc": now.strftime("%Y-%m-%dT%H:%MZ"), "source": "features/house-hourly.jsonl",
           "validation": "leave-one-day-out",
           "proxy": "camera motion above the room's median hour (crude presence proxy, not occupancy)",
           "rooms": {}, "night_bedroom": {"adopted": False, "reason": "not evaluated"}}
    if rows is None or not rows:
        out["night_bedroom"]["reason"] = "feature store missing or empty: UNKNOWN"
        return out
    series = []
    hours_total = hours_usable = 0
    for r in rows:
        cam = r.get("camera", {}).get("bedroom", {})
        if not isinstance(cam, dict):
            continue
        if isinstance(cam.get("motion"), (int, float)):
            hours_total += 1
            # An hour whose frames were all unavailable carries no motion reading; the
            # producer still writes a number there, so availability — not the number's
            # presence — decides whether the hour is usable evidence.
            if cam.get("unavailable", 0) == 0:
                hours_usable += 1
                t = dt.datetime.fromtimestamp(r["t"], dt.timezone.utc)
                series.append((t, float(cam["motion"])))
    series.sort()
    if len(series) < 2:
        out["night_bedroom"]["reason"] = ("too few camera-available bedroom hours (%d of %d): UNKNOWN"
                                           % (len(series), hours_total))
        out["bedroom_hours"] = {"total": hours_total, "camera_available": hours_usable}
        return out
    by_day = {}
    night_dates = {t.date() for t, _ in series if in_night(t.hour)}
    for t, motion in series:
        by_day.setdefault(t.date(), []).append((t, motion))
    out["bedroom_hours"] = {"total": hours_total, "camera_available": hours_usable,
                            "usable_days": len(by_day)}
    # The night gate's independent-date ceiling: a date can only contribute a
    # held-out night hour where the camera produced at least one usable night
    # hour. Whole unreachable nights (the mac's scp failing overnight) cap the
    # gate at this date count, which is why more data alone cannot close the
    # remaining day shortfall.
    out["camera_night_dates"] = len(night_dates)
    # The cut is relative to the newest row, so a stalled feature store would otherwise
    # score weeks-old data as current. Refuse when stale.
    age_h = (now - series[-1][0]).total_seconds() / 3600
    out["bedroom_hours"]["newest_age_hours"] = round(age_h, 1)
    if age_h > STALE_HOURS:
        out["night_bedroom"]["reason"] = ("newest camera-available hour is %.0f h old (limit %d h): "
                                          "feature store stale, hand-set %.1f kept" % (age_h, STALE_HOURS, HAND_NIGHT))
        return out
    if len(by_day) < 2:
        out["night_bedroom"]["reason"] = ("too few camera-available days (%d): UNKNOWN"
                                           % len(by_day))
        return out

    # Fit the deployed prior on all usable hours. Validation below refits each fold
    # without its held-out date; no held-out row chooses a threshold or per-hour rate.
    median = statistics.median(m for _, m in series)
    counts = {h: [0, 0] for h in range(24)}
    for t, m in series:
        counts[t.hour][0] += 1 if m > median else 0
        counts[t.hour][1] += 1
    learned = {h: (round(c[0] / c[1], 3) if c[1] >= MIN_N else None) for h, c in counts.items()}
    out["rooms"]["bedroom"] = {
        "median_motion": round(median, 5),
        "train_hours": len(series),
        "by_hour_utc": {str(h): {"p_active": learned[h], "n": counts[h][1]} for h in range(24)},
    }

    out["descriptive"] = describe(rows)

    predictions = []
    for held_day, held_rows in sorted(by_day.items()):
        train_raw = [(t, m) for day, rows_for_day in by_day.items()
                     if day != held_day for t, m in rows_for_day]
        if len(train_raw) < 2:
            continue
        fold_median = statistics.median(m for _, m in train_raw)
        fold_counts = {h: [0, 0] for h in range(24)}
        for t, m in train_raw:
            fold_counts[t.hour][0] += 1 if m > fold_median else 0
            fold_counts[t.hour][1] += 1
        for t, m in held_rows:
            active, n = fold_counts[t.hour]
            pred = round(active / n, 3) if n >= MIN_N else HAND_NIGHT
            predictions.append((t, pred, 1 if m > fold_median else 0))

    held_by_hour = {h: [] for h in range(24)}
    for t, pred, y in predictions:
        held_by_hour[t.hour].append((t, pred, y))
    for h in range(24):
        cell = out["rooms"]["bedroom"]["by_hour_utc"][str(h)]
        held = held_by_hour[h]
        if not held:
            cell.update(heldout_n=0, heldout_days=0, brier_learned=None,
                        brier_hand_set=None, beats_hand_set=None)
            continue
        b_learn = sum((pred - y) ** 2 for _, pred, y in held) / len(held)
        b_hand = sum((HAND_NIGHT - y) ** 2 for _, _, y in held) / len(held)
        cell.update(heldout_n=len(held), heldout_days=len({t.date() for t, _, _ in held}),
                    brier_learned=round(b_learn, 4), brier_hand_set=round(b_hand, 4),
                    beats_hand_set=b_learn < b_hand)

    held = [(t, pred, y) for t, pred, y in predictions if in_night(t.hour)]
    n = len(held)
    days = len({t.date() for t, _, _ in held})
    b_hand = sum((HAND_NIGHT - y) ** 2 for _, _, y in held) / n if n else None
    b_learn = sum((pred - y) ** 2 for _, pred, y in held) / n if n else None
    out["night_bedroom"] = {
        "adopted": False,
        "heldout_n": n,
        "heldout_days": days,
        "brier_learned": round(b_learn, 4) if b_learn is not None else None,
        "brier_hand_set": round(b_hand, 4) if b_hand is not None else None,
        "reason": "not evaluated",
    }
    if n < MIN_HELDOUT or days < MIN_HELDOUT_DAYS:
        out["night_bedroom"]["reason"] = (
            "held-out night hours %d/%d or days %d/%d below gate: hand-set %.1f kept"
            % (n, MIN_HELDOUT, days, MIN_HELDOUT_DAYS, HAND_NIGHT))
        return out
    adopted = b_learn < b_hand
    out["night_bedroom"]["adopted"] = adopted
    out["night_bedroom"]["reason"] = (
        ("learned hour prior beats hand-set %.1f on held-out night hours" % HAND_NIGHT) if adopted
        else ("learned hour prior does not beat hand-set %.1f on held-out night hours; hand-set kept" % HAND_NIGHT))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Learn map priors from the hourly store; score on held-out days.")
    ap.add_argument("--site", required=True)
    ap.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)
    site = os.path.abspath(args.site)
    now = dt.datetime.fromtimestamp(args.now, dt.timezone.utc) if args.now else dt.datetime.now(dt.timezone.utc)
    doc = build(site, now)
    target_dir = os.path.join(site, "senses", "map")
    os.makedirs(target_dir, exist_ok=True)
    tmp = os.path.join(target_dir, "priors.json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, os.path.join(target_dir, "priors.json"))
    nb = doc["night_bedroom"]
    print(json.dumps({"adopted": nb.get("adopted", False), "reason": nb.get("reason")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

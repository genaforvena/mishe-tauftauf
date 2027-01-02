#!/usr/bin/env python3
"""Learned map priors from the hourly feature store, scored on held-out days before use.

Reads SITE/features/house-hourly.jsonl (tools/household_features.py) and, for each room with
camera motion, learns the probability that the room's "presence proxy" is active at each
UTC hour of day. The proxy is deliberately crude and is named as such: an hour is active when the
room's camera motion is above the median of its training hours. It is a stand-in for occupancy,
not occupancy; no labels and no people are involved.
Training: the final per-hour prior uses all camera-available hours. Validation holds out
one UTC date at a time and fits on every other date, so repeated hours from a few days
cannot satisfy the independent-day gate. Only hours with at least one available frame
enter the series: an hour with every frame unavailable carries no motion reading even
when the producer writes a number, while a partly available hour's motion is the mean
over its ok-frame pairs and is kept. A learned hour needs at least MIN_N
training samples, otherwise it stays null and the renderer falls back.

Scoring: each held-out day's labels use that fold's training-only median. Per-hour Brier
scores compare the learned prior (or hand-set fallback) with the hand-set constant and with
the night base rate, one rate for every night hour fitted on the same fold's training side:
beating 0.4 can be the room's level alone, so the base rate is what an hour shape must beat.
Adoption requires both MIN_HELDOUT night hours and MIN_HELDOUT_DAYS distinct held-out
dates, then a strict aggregate Brier win over the hand-set constant. This is leave-one-day-out
evidence, not a prospective trial; the renderer keeps the hand-set prior for every thin or

A gate that clears those tests is still refused when its newest FORWARD_DAYS days of held-out
hours score worse than the hand-set constant: the leave-one-day-out aggregate averages over
all past days, and the newest days are the closest evidence about next week.
Each window is gated in its own window. The renderer reads a room's hour
prior in both windows (by day only the living room is a candidate; at night
it keeps the higher of the bedroom and living-room priors), so adoption is
scored per window: ``night_gate`` on held-out 21-05Z hours, ``day_gate`` on
the complement, each against the hand-set 0.4 and its own window's base rate.
On 2026-12-08 the single night-scored gate refused the bedroom a day-window
win (275h/31d, 0.230 vs 0.270) whose hours its prior never reads, and by
2026-12-13 the same shape ran the other way: the living room's adopted night
gate licensed its day hours while the day window's own margin stayed
unconfirmed by date clustering. A gate must score the hours it governs.
An artifact without a window's gate (written before that gate existed)
fails closed for that window in the renderer: hand-set kept.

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
FORWARD_DAYS = 7
MIN_FORWARD = 8
MIN_FORWARD_DAYS = 5
NIGHT_UTC = (21, 5)  # same assumed window as tools/map_render.py
# household_collector.BLIND_DARK_LUMA: a usable ok frame under this luma does
# not exist (dark-flat frames are excluded producer-side). Only used to read
# store rows written before the producer counted dark_flat.
DARK_LUMA = 4.0
# mirrors household_features.DIM_LUMA: below this mean luma motion is unmeasurable.
# Only used to read store rows written before the producer excluded dim pairs
# from "motion" (those rows carry no "dim_pairs" key and their motion may rest
# entirely on sensor-floor pairs).
DIM_LUMA = 20.0
ROOM_KEYS = {"bedroom": "bedroom", "living room": "living_room"}  # camera room -> priors.json room key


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


def _room_series(rows, camera_room):
    """Camera-available (time, motion) series for one camera room, sorted by time.

    Returns (series, counts): the series of camera-available hours and a counts dict
    with the total hours the store carries for this room (``total``), how many were
    usable (``camera_available``), the distinct dates that contributed at least one
    usable night hour (``camera_night_dates``, which ceilings the night gate's
    independent-day count), and the night hours seen and how many of them were
    unusable (``night``, ``night_unavailable``): a date counts from one usable night
    hour, so the date count alone hides how much of the night went unobserved.
    """
    series = []
    hours_total = hours_usable = 0
    night_hours = night_unavailable = 0
    for r in rows:
        cam = r.get("camera", {}).get(camera_room, {})
        if not isinstance(cam, dict) or not isinstance(r.get("t"), (int, float)):
            continue
        t = dt.datetime.fromtimestamp(r["t"], dt.timezone.utc)
        # The night supply counts every camera row the store carries, because an
        # hour with no ok-frame pair carries no motion and counting only
        # motion-bearing rows made the live night counts read zero unavailable
        # (109 of 109) while 164 of 276 night rows had every frame unavailable.
        # Unavailable means no usable frame, not merely no motion number: an
        # hour with ok frames but no consecutive pair within 300 s is observed
        # (household_features.camera_features writes motion only from pairs),
        # and calling it unavailable would overstate the loss. Only the
        # usable-evidence series needs a motion number.
        n_frames = cam.get("n") or 0
        # A frame the camera itself marked blind carries no image either: it is as
        # unobserved as an unavailable transfer, and the producer counts it under
        # "blind", not "unavailable". Live 2026-12-13 01Z: the bedroom camera was
        # blind for 13 of 13 frames in each of two night hours, and those hours
        # counted as observed night supply on the strength of n alone.
        # A dark_flat ok frame is the same kind of no-image as blind/unavailable:
        # the producer excludes it from the usable ok set and counts it under
        # "dark_flat". Live 2026-12-12 21-22Z the bedroom camera wrote dark_flat
        # ok frames (luma <=0.96) before the status flipped to blind; those hours
        # carried a motion number from dark pairs and counted as observed supply.
        no_image = ((cam.get("unavailable", 0) or 0) + (cam.get("blind", 0) or 0)
                    + (cam.get("dark_flat", 0) or 0))
        # Rows written before the producer counted dark_flat carry no key, so
        # the count above reads 0 for exactly the dark hours. Their usable ok
        # frames are the luma the producer kept: when every one is under
        # DARK_LUMA there was no usable frame, the same no-image reading the
        # explicit count gives. Live: 2026-12-12 21Z/22Z are the only two
        # store hours ever written with luma_max < 4 and neither carries the key;
        # the next-lowest kept max is 4.67 (bedroom) and 15.33 (living room).
        if "dark_flat" not in cam and isinstance(cam.get("luma_max"), (int, float)) \
                and cam["luma_max"] < DARK_LUMA:
            no_image = n_frames
        some_frame_ok = n_frames > 0 and no_image < n_frames
        # Pre-fix rows carry no dim_pairs key: when every usable frame is under
        # DIM_LUMA (luma_max below it) their motion rests entirely on sensor-floor
        # pairs, so the hour is unusable evidence, not a still hour. Rows with the
        # key were written by the fixed producer, whose motion already excludes
        # dim pairs. Mixed pre-fix hours cannot be unmixed here and stay usable —
        # the producer fix keeps new rows clean from here on.
        dim_only = ("dim_pairs" not in cam and isinstance(cam.get("luma_max"), (int, float))
                    and cam["luma_max"] < DIM_LUMA)
        # A motion number needs at least one ok frame, so zero frames is no evidence,
        # not a usable hour: the old ``or n_frames == 0`` let an hour with no frames
        # at all enter the series whenever the producer wrote a motion number.
        usable = isinstance(cam.get("motion"), (int, float)) and no_image < n_frames and not dim_only
        if in_night(t.hour):
            night_hours += 1
            night_unavailable += 0 if some_frame_ok else 1
        if isinstance(cam.get("motion"), (int, float)):
            # The total counts hours the store carries a motion number for, as
            # before; availability decides which of them are usable evidence.
            hours_total += 1
            # An hour whose frames were all unavailable carries no motion reading; the
            # producer still writes a number there, so availability — not the number's
            # presence — decides whether the hour is usable evidence. A partly
            # available hour is usable: its motion is the mean over its ok-frame pairs
            # (tools/household_features.camera_features), and dropping it discarded 72
            # of 446 bedroom and 21 of 780 living-room hours.
            if usable:
                hours_usable += 1
                series.append((t, float(cam["motion"])))
    series.sort()
    # The night gate's independent-date ceiling: a date can only contribute a
    # held-out night hour where the camera produced at least one usable night
    # hour. Whole unreachable nights (the mac's scp failing overnight) cap the
    # gate at this date count, which is why more data alone cannot close the
    # remaining day shortfall.
    counts = {"total": hours_total, "camera_available": hours_usable,
              "camera_night_dates": len({t.date() for t, _ in series if in_night(t.hour)}),
              "night": night_hours, "night_unavailable": night_unavailable}
    return series, counts


def _clustered_block(held):
    """Paired per-date Brier margin of learned minus base for one window's held-out rows.

    Rows are ``(t, pred, base, y)`` from the same leave-one-day-out fold. Hours are
    not independent: each UTC date contributes a cluster, so the paired per-hour
    difference is averaged per date and a one-sample t of those date means is
    recorded. The margin is "significant" only when the clustered mean is on the
    learned side and |t| clears 2; every date agreeing exactly (se 0) is perfect
    separation, so the sign decides the side when no t exists.
    """
    pairs_by_day = {}
    for t, pred, base, y in held:
        pairs_by_day.setdefault(t.date(), []).append((pred - y) ** 2 - (base - y) ** 2)
    day_means = [sum(v) / len(v) for _, v in sorted(pairs_by_day.items())]
    if len(day_means) < 2:
        return {}
    clustered_mean = sum(day_means) / len(day_means)
    clustered_se = statistics.stdev(day_means) / len(day_means) ** 0.5
    clustered_t = clustered_mean / clustered_se if clustered_se else None
    # "significant" is the confirmed win: the mean on the learned side and |t|
    # clearing 2 (every date agreeing exactly is perfect separation, so the sign
    # decides). "confirmed" is the weaker fact a reader needs beside a pooled
    # adoption: the mean itself is on the learned side, significant or not.
    return {"clustered_mean": round(clustered_mean, 4),
            "clustered_se": round(clustered_se, 4),
            "clustered_t": round(clustered_t, 2) if clustered_t is not None else None,
            "clustered_significant": bool(
                clustered_mean < 0 and (clustered_t is None or abs(clustered_t) >= 2)),
            "clustered_confirmed": bool(clustered_mean < 0)}

def _clustered_text(block):
    """The clustered margin in words for a refusal reason: t and the side it favours."""
    if not block:
        return "no clustered margin"
    t = block.get("clustered_t")
    side = "learned side" if (block.get("clustered_mean") or 0) < 0 else "base side"
    return "no t recorded" if t is None else "t %s, %s" % (t, side)

def _clustered_adoption(pooled, block):
    """Whether the per-date clustered margin confirms the pooled win, and why not.

    Returns (adopted, reason): adopted is the pooled win when the clustered mean
    is on the learned side (significant, or no t because every date agrees
    exactly), False when the mean flips to the base side, and the pooled verdict
    unchanged when no clustered block could be scored (fewer than two dates).
    """
    if not pooled or not block:
        return pooled, ""
    if block.get("clustered_significant") is True:
        return True, ""
    if block.get("clustered_confirmed") is True:
        return True, ("pooled win; not significant once hours are clustered by date (%s)"
                      % _clustered_text(block))
    return False, ("beats hand-set pooled, but the margin does not survive clustering "
                   "by date (%s)" % _clustered_text(block))


def _learn_room(series, now):
    """Per-hour learned priors and leave-one-day-out held-out scores for one room series.

    Returns (room_doc, night_doc, stats, day_doc), or (None, reason, stats, {})
    when the room cannot be learned (too few usable hours/days, or a stale hour).
    """
    if len(series) < 2:
        return None, "too few camera-available hours (%d): UNKNOWN" % len(series), {}, {}
    by_day = {}
    for t, motion in series:
        by_day.setdefault(t.date(), []).append((t, motion))
    stats = {"usable_days": len(by_day)}
    age_h = (now - series[-1][0]).total_seconds() / 3600
    stats["newest_age_hours"] = round(age_h, 1)
    # The cut is relative to the newest row, so a stalled feature store would otherwise
    # score weeks-old data as current. Refuse when stale.
    if age_h > STALE_HOURS:
        return None, ("newest camera-available hour is %.0f h old (limit %d h): "
                      "feature store stale" % (age_h, STALE_HOURS)), stats, {}
    if len(by_day) < 2:
        return None, "too few camera-available days (%d): UNKNOWN" % len(by_day), stats, {}

    # Fit the deployed prior on all usable hours. Validation below refits each fold
    # without its held-out date; no held-out row chooses a threshold or per-hour rate.
    median = statistics.median(m for _, m in series)
    counts = {h: [0, 0] for h in range(24)}
    for t, m in series:
        counts[t.hour][0] += 1 if m > median else 0
        counts[t.hour][1] += 1
    learned = {h: (round(c[0] / c[1], 3) if c[1] >= MIN_N else None) for h, c in counts.items()}
    room = {
        "median_motion": round(median, 5),
        "train_hours": len(series),
        "by_hour_utc": {str(h): {"p_active": learned[h], "n": counts[h][1]} for h in range(24)},
    }

    predictions = []
    for held_day, held_rows in sorted(by_day.items()):
        train_raw = [(t, m) for day, rows_for_day in by_day.items()
                     if day != held_day for t, m in rows_for_day]
        if len(train_raw) < 2:
            continue
        fold_median = statistics.median(m for _, m in train_raw)
        fold_counts = {h: [0, 0] for h in range(24)}
        fold_active = fold_night = fold_day_active = fold_day = 0
        for t, m in train_raw:
            fold_counts[t.hour][0] += 1 if m > fold_median else 0
            fold_counts[t.hour][1] += 1
            if in_night(t.hour):
                fold_night += 1
                fold_active += 1 if m > fold_median else 0
            else:
                fold_day += 1
                fold_day_active += 1 if m > fold_median else 0
        # The night/day base rates from this fold's own training hours: the no-hour-
        # information competitors the per-hour shapes must beat to claim a shape.
        # Each window is scored against its own window's rate: a daytime hour
        # beating the night rate proves nothing about the daytime shape.
        fold_base = fold_active / float(fold_night) if fold_night else None
        fold_day_base = fold_day_active / float(fold_day) if fold_day else None
        for t, m in held_rows:
            active, n = fold_counts[t.hour]
            pred = round(active / n, 3) if n >= MIN_N else HAND_NIGHT
            predictions.append((t, pred, fold_base, fold_day_base,
                                1 if m > fold_median else 0))

    held_by_hour = {h: [] for h in range(24)}
    for t, pred, _, _, y in predictions:
        held_by_hour[t.hour].append((t, pred, y))
    for h in range(24):
        cell = room["by_hour_utc"][str(h)]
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

    # Each window's base rate is its no-hour-information competitor, one rate for
    # every hour in the window fitted per fold on that fold's training side. A
    # learned hour prior that only beats the hand-set constant can still carry no
    # hour shape, and the constant's Brier is far easier to beat, so the shape is
    # scored too. The two windows are gated independently on their own hours:
    # the renderer consults night_gate only inside 21-05Z and day_gate only
    # outside it, so neither window's verdict may license the other's hours.
    def _gate(held, window):
        n = len(held)
        days = len({t.date() for t, _, _, _ in held})
        b_hand = sum((HAND_NIGHT - y) ** 2 for _, _, _, y in held) / n if n else None
        b_learn = sum((pred - y) ** 2 for _, pred, _, y in held) / n if n else None
        b_base = sum((base - y) ** 2 for _, _, base, y in held) / n if n else None
        doc = {"adopted": False, "heldout_n": n, "heldout_days": days,
               "brier_learned": round(b_learn, 4) if b_learn is not None else None,
               "brier_hand_set": round(b_hand, 4) if b_hand is not None else None,
               "brier_%s_base" % window: round(b_base, 4) if b_base is not None else None,
               "reason": "not evaluated"}
        level = _level_block(held)
        if level:
            doc["level"] = level
        # A refusal keeps whatever the renderer falls back to: the window's own
        # measured level when it beat the hand-set constant and the newest days
        # did not contradict it, else the constant.
        if level and level.get("forward_confirmed") is not False:
            kept = "room level (activity rate) %.3f" % level["p_level"]
        elif level:
            kept = (
                "hand-set %.1f (room level %.3f refused: the newest %d days (%d hours) "
                "scored level Brier %.4f against hand-set Brier %.4f)"
                % (HAND_NIGHT, level["p_level"], FORWARD_DAYS, level["forward_n"],
                   level["forward_brier_level"], level["forward_brier_hand_set"]))
        else:
            kept = "hand-set %.1f" % HAND_NIGHT
        if n < MIN_HELDOUT or days < MIN_HELDOUT_DAYS:
            doc["reason"] = (
                "held-out %s hours %d/%d or days %d/%d below gate: %s kept"
                % (window, n, MIN_HELDOUT, days, MIN_HELDOUT_DAYS, kept))
        else:
            pooled = b_learn < b_hand
            doc["adopted"] = pooled
            if not pooled:
                doc["reason"] = (
                    "learned hour prior Brier does not beat hand-set %.1f on held-out %s hours; %s kept"
                    % (HAND_NIGHT, window, kept))
            elif b_base is not None and b_learn >= b_base:
                # Adoption answers "better than the constant the renderer would otherwise
                # use"; the base rate asks whether the per-hour shape adds anything. A win
                # over the hand-set value alone may be the room's level, not its hours.
                # An equal score is not a win: the shape must be strictly better.
                doc["reason"] = (
                    "learned hour prior Brier %.4f beats hand-set %.1f but not the %s base rate "
                    "(Brier %.4f): the win is the level, not the hour shape; %s kept"
                    % (b_learn, HAND_NIGHT, window, b_base, kept))
            else:
                # The shape beats both pooled competitors, but hours cluster by date
                # and the margin can ride on a few of them: a per-date mean that
                # flips to the base side is not adopted (live 2026-12-18: the
                # living-room day gate was adopted with clustered t +0.34, base side).
                clustered = _clustered_block(held)
                pooled, clustered_reason = _clustered_adoption(True, clustered)
                doc["adopted"] = pooled
                if pooled:
                    doc["reason"] = (
                        "learned hour prior's Brier beats hand-set %.1f and the %s base rate on held-out %s hours%s"
                        % (HAND_NIGHT, window, window,
                           "" if not clustered_reason else "; " + clustered_reason))
                else:
                    doc["reason"] = ("learned hour prior Brier %.4f %s: %s kept"
                                     % (b_learn, clustered_reason, kept))
        # A pooled Brier margin can be carried by a few high-residual days, and hours
        # are not independent rows in either window: each date contributes a cluster.
        # Each window's margin is scored against its own window's base rate, so the
        # day line never cites a night t (live 2026-12-12: day vs day base t -1.23,
        # but day vs the night base t -2.19 would read spuriously significant).
        doc.update(_clustered_block(held))
        forward = _forward_block(held)
        if forward:
            doc.update(forward)
            # The aggregate averages every held-out day; a gate that wins there but
            # loses on the newest days is unconfirmed for next week (live
            # 2026-12-20: bedroom night adopted, newest days 0.3171 vs 0.2767).
            if doc["adopted"] and forward["forward_confirmed"] is False:
                doc["adopted"] = False
                doc["reason"] += (
                    "; refused: the newest %d days (%d hours) scored learned Brier %.4f against "
                    "hand-set Brier %.4f" % (FORWARD_DAYS, forward["forward_n"],
                                             forward["forward_brier_learned"],
                                             forward["forward_brier_hand_set"]))
        return doc

    held = [(t, pred, base, y) for t, pred, base, _, y in predictions
            if in_night(t.hour) and base is not None]
    day_held = [(t, pred, dbase, y) for t, pred, _, dbase, y in predictions
                if not in_night(t.hour) and dbase is not None]
    return room, _gate(held, "night"), stats, _gate(day_held, "day")


def _newest_rows(held):
    """The newest FORWARD_DAYS dates of held-out rows and their date count, or None when thin.

    The cut is relative to the newest held-out row, not the wall clock: a stalled camera
    must not silently shrink the slice to empty and skip the forward gate. A slice with
    fewer than MIN_FORWARD hours or MIN_FORWARD_DAYS distinct dates is absent (None).
    """
    if not held:
        return None
    newest = max(t.date() for t, _, _, _ in held)
    cut = newest - dt.timedelta(days=FORWARD_DAYS - 1)
    rows = [row for row in held if row[0].date() >= cut]
    days = len({t.date() for t, _, _, _ in rows})
    if len(rows) < MIN_FORWARD or days < MIN_FORWARD_DAYS:
        return None
    return rows, days


def _forward_block(held):
    """Learned-vs-hand-set Brier on the newest FORWARD_DAYS days of held-out rows.

    Leave-one-day-out answers "did the learned hour beat the constant on average over
    past days"; it cannot answer "will it beat it next week", because every fold trains
    on the days around the one it scores. This slice is the same folds read on their
    newest rows only: a warning with its own counts, not a prospective trial, and
    absent ({}) when the slice has fewer than MIN_FORWARD hours or MIN_FORWARD_DAYS dates.
    """
    slice_rows = _newest_rows(held)
    if slice_rows is None:
        return {}
    rows, days = slice_rows
    b_learn = sum((pred - y) ** 2 for _, pred, _, y in rows) / len(rows)
    b_hand = sum((HAND_NIGHT - y) ** 2 for _, _, _, y in rows) / len(rows)
    return {"forward_n": len(rows), "forward_days": days,
            "forward_brier_learned": round(b_learn, 4),
            "forward_brier_hand_set": round(b_hand, 4),
            "forward_confirmed": b_learn < b_hand}


def _level_block(held):
    """The no-hour-shape level a refused window falls back to, or None when 0.4 is better.

    A refused window still has a measured level: its own base rate, one rate per fold
    fitted on that fold's training hours. Live 2026-12-18, leave-one-day-out: the base
    rate scores better than the hand-set 0.4 in every window (bedroom day 0.2479 vs
    0.2696, bedroom night 0.2085 vs 0.2177, living day 0.2494 vs 0.2657, living night
    0.2464 vs 0.2451 — the one near tie), so a refused hour that kept 0.4 was using the
    worse constant. A level still needs the same held-out floor as a shape: two dates of
    one flat rate score a perfect level for that sample, and keeping it would replace a
    known guess with an unvalidated one. No hour shape is carried, so no date-clustering
    gate applies, and the renderer fails closed when the block is absent.

    The level also carries the same forward slice as an hour shape: its recorded
    constant p_level is scored against the hand-set 0.4 on the newest FORWARD_DAYS
    held-out dates. A flat rate can be stale after drift just as an hour shape can
    (live 2026-12-26: living-room day level 0.523 scored 0.2554 against hand-set
    0.2389 on the newest 109 hours / 7 dates and bedroom night 0.310 scored 0.2861
    against 0.2600, while bedroom day 0.543 scored 0.2530 against 0.2574 and was
    kept; living-room night recorded no level). ``forward_confirmed`` is False there and
    the renderer refuses the level, keeping the hand-set 0.4; an absent forward slice
    (fewer than MIN_FORWARD hours or MIN_FORWARD_DAYS dates) leaves the aggregate
    verdict as before.
    """
    n = len(held)
    days = len({t.date() for t, _, _, _ in held})
    if n < MIN_HELDOUT or days < MIN_HELDOUT_DAYS:
        return None
    b_base = sum((base - y) ** 2 for _, _, base, y in held) / n
    b_hand = sum((HAND_NIGHT - y) ** 2 for _, _, _, y in held) / n
    if not b_base < b_hand:
        return None
    p_level = round(sum(base for _, _, base, _ in held) / n, 3)
    block = {"p_level": p_level,
             "brier_level": round(b_base, 4),
             "brier_hand_set": round(b_hand, 4),
             "heldout_n": n,
             "heldout_days": days}
    slice_rows = _newest_rows(held)
    if slice_rows is not None:
        rows, fdays = slice_rows
        b_level_fwd = sum((p_level - y) ** 2 for _, _, _, y in rows) / len(rows)
        b_hand_fwd = sum((HAND_NIGHT - y) ** 2 for _, _, _, y in rows) / len(rows)
        block.update(
            forward_n=len(rows), forward_days=fdays,
            forward_brier_level=round(b_level_fwd, 4),
            forward_brier_hand_set=round(b_hand_fwd, 4),
            forward_confirmed=b_level_fwd < b_hand_fwd)
    return block


def build(site, now):
    path = os.path.join(site, "features", "house-hourly.jsonl")
    rows = load_rows(path)
    out = {"v": 2, "generated_utc": now.strftime("%Y-%m-%dT%H:%MZ"), "source": "features/house-hourly.jsonl",
           "validation": "leave-one-day-out",
           "proxy": "camera motion above the room's median hour (crude presence proxy, not occupancy)",
           "rooms": {}}
    if rows is None or not rows:
        out["rooms_error"] = "feature store missing or empty: UNKNOWN"
        return out
    hours = {}
    for camera_room, key in ROOM_KEYS.items():
        series, counts = _room_series(rows, camera_room)
        cell_h = dict(counts)
        if len(series) < 2:
            cell_h["note"] = "too few camera-available hours (%d of %d): UNKNOWN" % (
                len(series), counts["total"])
            hours[key] = cell_h
            continue
        room, night_doc, stats, day_doc = _learn_room(series, now)
        cell_h.update(stats)
        if room is None:
            cell_h["note"] = night_doc
            hours[key] = cell_h
            continue
        room["night_gate"] = night_doc
        if day_doc:
            room["day_gate"] = day_doc
        out["rooms"][key] = room
        hours[key] = cell_h
    out["room_hours"] = hours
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
    gates = {key: room.get("night_gate", {}).get("reason", "no room")
             for key, room in doc.get("rooms", {}).items()}
    print(json.dumps({"rooms": sorted(doc.get("rooms", {}).keys()), "night_gates": gates}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

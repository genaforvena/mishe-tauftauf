#!/usr/bin/env python3
"""Household activity reading: camera change, lights, quiet blocks, rhythm and sound.

Input : SITE/spatial/work/household/signatures.jsonl (ok rows: room, captured_at_epoch_s,
        grid, mean_luma; no frames; rows flagged dark_flat are candidate-blind
        frames and never usable, even before the blind run is confirmed) and
        SITE/spatial/work/household/audio.jsonl (rows: t, room, rms).
Output: SITE/spatial/work/household/activity.json, replaced atomically each run:
        rooms          15-min buckets per room: median frame-pair change (0-1) and mean luma
        summary        lights events, settled-for-night run, longest quiet block, rhythm
        sound_by_hour  per room, per UTC hour of day: samples and median audio rms
Activity is a derived change number, not presence. Every threshold is provisional and
uncalibrated, and the output says so. No usable rows exit 1, which the duty reads as
UNKNOWN; a room without rows is absent, never a guessed value.
"""
from __future__ import annotations

import argparse
import bisect
import datetime
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOMS = ("living room", "bedroom")
HOUSEHOLD = Path("spatial/work/household")
PAIR_MAX_GAP = 300.0
ACT_WINDOW = 600.0
BUCKET = 900
QUIET = 2.0          # 0-255 grid change units, per frame record
QUIET_MIN_LUMA = 20.0  # below this a frame cannot certify stillness: in the retained
                      # signatures, pairs under luma 20 exceed QUIET in only 2-3% of cases
                      # (bedroom dim mode p99 change 2.6), so "quiet" there is the sensor
                      # floor, not observed stillness. Dim frames still feed buckets and
                      # lamp events; they just never count as quiet evidence.
LUMA_STEP = 20.0
EVENT_GAP = 900.0
SETTLED_LUMA = 70.0
SETTLED_MIN_S = 1800.0
QUIET_BLOCK_MIN_S = 600.0
NIGHT_MIN_S = 4 * 3600.0   # a dark run must be at least this long to count as the night
DARK_LUMA = 4.0  # mirrors household_collector.BLIND_DARK_LUMA / map_tiles.DARK_LUMA: no usable ok frame under it; dark_flat also needs stdev < 3, so a luma-2.3 dawn frame otherwise feeds buckets and newest-frame stamps
PROVISIONAL = "PROVISIONAL, NOT VALIDATED: compare with the household's own bed and wake times before use"


def hhmm(t):
    return time.strftime("%H:%M", time.gmtime(t)) + "Z" if t is not None else None


def span_clock(a: float, b: float) -> tuple[str, str]:
    """(from_utc, to_utc) for a span; a span crossing midnight carries the date it ends.

    Bare HH:MMZ reverses across midnight: "17:45Z to 16:39Z" is a 1374-minute span, but
    reads as a negative range, and nothing in the pair says which day either clock is on.
    Same-day spans keep the short form; the end of a crossing span carries the date it
    ended on (the only date the span's own end is known to be on), never a guessed one.
    """
    if a is None or b is None:
        return hhmm(a), hhmm(b)
    da = datetime.datetime.fromtimestamp(a, datetime.timezone.utc)
    db = datetime.datetime.fromtimestamp(b, datetime.timezone.utc)
    if da.date() == db.date():
        return hhmm(a), hhmm(b)
    return hhmm(a), db.strftime("%Y-%m-%d ") + hhmm(b)


def iso_utc(t):
    """Absolute UTC timestamp; a bucket label without its date must never be read as 'today'."""
    if t is None:
        return None
    return datetime.datetime.fromtimestamp(float(t), datetime.timezone.utc).isoformat(timespec="seconds")


def grid_distance(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def read_jsonl(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def load_frames(rows: list[dict]) -> dict[str, list[dict]]:
    by_room: dict[str, list[dict]] = {room: [] for room in ROOMS}
    for row in rows:
        if row.get("status") != "ok" or row.get("dark_flat") is True or row.get("room") not in by_room:
            continue
        if not isinstance(row.get("captured_at_epoch_s"), (int, float)) \
                or not isinstance(row.get("mean_luma"), (int, float)) or not row.get("grid") \
                or row["mean_luma"] < DARK_LUMA:
            continue
        by_room[row["room"]].append(row)
    for frames in by_room.values():
        frames.sort(key=lambda r: r["captured_at_epoch_s"])
    return by_room


def _dim_pair(a: dict, b: dict) -> bool:
    """A frame pair touching a frame under QUIET_MIN_LUMA sits at the sensor floor:
    its change number is not measured motion (same floor as household_features)."""
    return float(a["mean_luma"]) < QUIET_MIN_LUMA or float(b["mean_luma"]) < QUIET_MIN_LUMA


def frame_records(frames: list[dict]) -> tuple[list[dict], list[float]]:
    """Per frame: change from the previous frame and trailing 600 s activity (0-255 units).

    A dim-touching pair contributes no change, so trailing activity rests only on
    measurable pairs; a still dim stretch yields activity None, not a floor reading.
    """
    recs = []
    for i, row in enumerate(frames):
        t = float(row["captured_at_epoch_s"])
        change = None
        if i > 0:
            prev = frames[i - 1]
            if t - float(prev["captured_at_epoch_s"]) <= PAIR_MAX_GAP and len(prev["grid"]) == len(row["grid"]) \
                    and not _dim_pair(prev, row):
                change = grid_distance(prev["grid"], row["grid"])
        recs.append({"t": t, "luma": float(row["mean_luma"]), "change": change, "activity": None})
    times = [r["t"] for r in recs]
    for j, rec in enumerate(recs):
        lo = bisect.bisect_left(times, rec["t"] - ACT_WINDOW)
        win = [r["change"] for r in recs[lo:j + 1] if r["change"] is not None]
        rec["activity"] = round(sum(win) / len(win), 2) if len(win) >= 3 else None
    return recs, times


def _span(times: list[float], lo_excl: float, hi_incl: float) -> tuple[int, int]:
    return bisect.bisect_right(times, lo_excl), bisect.bisect_right(times, hi_incl)


def unobserved_gaps(times: list[float]) -> list[tuple[float, float]]:
    """Spans between consecutive usable frames longer than PAIR_MAX_GAP: UNKNOWN, not dark or quiet."""
    return [(a, b) for a, b in zip(times, times[1:]) if b - a > PAIR_MAX_GAP]


def trailing_gap(times: list[float], now: float) -> tuple[float, float] | None:
    """The open span from the newest usable frame to now, when it already exceeds PAIR_MAX_GAP.

    The camera keeps delivering into it (tonight: dark rows every ~5 min), so without this the
    newest frames arriving too dark to use are named by no gap at all.
    """
    if not times or now - times[-1] <= PAIR_MAX_GAP:
        return None
    return times[-1], now


def arrived_rows(rows: list[dict], room: str) -> list[dict]:
    """Every row the camera delivered for a room, usable or not, sorted by time."""
    out = [r for r in rows if r.get("room") == room and isinstance(r.get("captured_at_epoch_s"), (int, float))]
    out.sort(key=lambda r: float(r["captured_at_epoch_s"]))
    return out


def _dark_row(r: dict) -> bool:
    """An ok frame no one can use: flagged dark_flat, or under DARK_LUMA (load_frames drops both)."""
    luma = r.get("mean_luma")
    return r.get("dark_flat") is True or (isinstance(luma, (int, float)) and float(luma) < DARK_LUMA)


def _row_cause(r: dict) -> str:
    """Why a delivered row is not a usable frame, from the row itself.

    "dark": an ok frame too dark to use (the camera works, the room is dark).
    "blind": the camera answered and judged its own view blind (status blind).
    "unreachable": the camera host could not be reached (mac_unreachable).
    "no_camera": the Mac answered ssh but reported no camera device (mac_no_camera).
    "failed": any other delivered row that is not a usable frame (a failed capture or upload).
    """
    if r.get("status") == "ok":
        return "dark" if _dark_row(r) else "usable"
    if r.get("status") == "blind":
        return "blind"
    if r.get("reason_code") == "mac_unreachable":
        return "unreachable"
    if r.get("reason_code") == "mac_no_camera":
        return "no_camera"
    return "failed"


ATTEMPTED_CAUSES = ("blind", "unreachable", "no_camera", "failed")


def gap_class(a: float, b: float, arrived: list[dict]) -> tuple[str, int]:
    """What the camera did inside a span with no usable frame, from the rows it delivered.

    Usable rows never classify a gap (the frame closing a closed gap sits on its edge), so only
    rows the reading cannot use count: "dark" when every one is an ok frame too dark to use (the
    camera delivered, the room was dark); "blind" when a blind row arrived and none of the
    attempted causes disagree (the camera answered and saw nothing); "unreachable" when the
    camera host could not be reached; "no_camera" when the Mac answered but had no camera
    device (reachable host, missing device); "failed" for other failed captures/uploads; "silent" when
    none arrived at all, where unreachable-or-blind stays the honest UNKNOWN. A span with more
    than one attempted cause reads "attempted": the row causes are listed in `causes` instead
    of picking one. Returns (class, rows that count).
    """
    inside = [r for r in arrived
              if a < float(r["captured_at_epoch_s"]) <= b
              and not (r.get("status") == "ok" and not _dark_row(r))]
    if not inside:
        return "silent", 0
    if all(r.get("status") == "ok" and _dark_row(r) for r in inside):
        return "dark", len(inside)
    causes = {_row_cause(r) for r in inside} & set(ATTEMPTED_CAUSES)
    if len(causes) == 1:
        return causes.pop(), len(inside)
    return "attempted", len(inside)


def has_gap(times: list[float], lo: float, hi: float) -> bool:
    a, b = _span(times, lo, hi)
    seg = times[max(a - 1, 0):b + 1]
    return any(y - x > PAIR_MAX_GAP for x, y in zip(seg, seg[1:]))


def luma_events(recs: list[dict], times: list[float]) -> list[dict]:
    """Lamp events: a step of >= LUMA_STEP that holds for the next 600 s, one per EVENT_GAP.

    The living-room webcam captures one frame per ~170 s (the household-camera-livingroom duty
    runs every 150 s), so the 180 s "now" window often holds a single frame and the 600 s
    "ahead" window three. Require only the samples the windows can hold at that cadence
    (1/2/2); has_gap already rejects any window crossed by a >300 s gap, so sparse delivery
    still cannot fake a lamp step.
    """
    events, last = [], None
    for rec in recs:
        t = rec["t"]
        if has_gap(times, t - 780, t + 600):
            continue
        a, b = _span(times, t - 180, t)
        now = [r["luma"] for r in recs[a:b]]
        a, b = _span(times, t - 780, t - 300)
        before = [r["luma"] for r in recs[a:b]]
        a, b = _span(times, t, t + 600)
        ahead = [r["luma"] for r in recs[a:b]]
        if len(now) < 1 or len(before) < 2 or len(ahead) < 2:
            continue
        step = statistics.median(now) - statistics.median(before)
        held = statistics.median(ahead) - statistics.median(before)
        if abs(step) >= LUMA_STEP and abs(held) >= LUMA_STEP and (step > 0) == (held > 0) \
                and (last is None or t - last >= EVENT_GAP):
            events.append({"t": t, "kind": "on" if step > 0 else "off", "step": round(step, 1)})
            last = t
    return events


def runs(recs: list[dict], pred, min_s: float) -> list[tuple[float, float]]:
    """Sustained runs where pred(rec) holds for at least min_s seconds."""
    out, start, prev = [], None, 0.0
    for rec in recs:
        ok = pred(rec)
        if start is not None and rec["t"] - prev > PAIR_MAX_GAP:
            # An unobserved gap ends the run: silence is UNKNOWN, never a sustained quiet block.
            if prev - start >= min_s:
                out.append((start, prev))
            start = None
        if ok and start is None:
            start = rec["t"]
        if not ok and start is not None:
            if prev - start >= min_s:
                out.append((start, prev))
            start = None
        prev = rec["t"]
    if start is not None and prev - start >= min_s:
        out.append((start, prev))
    return out


def operator_blind(base: Path) -> list[dict]:
    """Blind spans stated by the household (not inferred): {room, from_utc|null, to_utc, reason}."""
    try:
        rows = json.loads((base / "operator_blind_intervals.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("room") in ROOMS and isinstance(row.get("to_utc"), str):
            out.append({"room": row["room"], "from_utc": row.get("from_utc") or "UNKNOWN",
                        "to_utc": row["to_utc"], "minutes": None, "reason": str(row.get("reason", ""))})
    return out


def cleaning_windows(base: Path) -> tuple[list[dict], str]:
    """Labelled cleaning stretches from SITE/spatial/work/household/cleaning.json: a list of
    {"start_utc", "end_utc", "note"} with ISO offsets. Frames and sound inside a stretch are
    real but not the household's rhythm (for example a robot vacuum), so they stay in the rooms
    buckets, leave the rhythm line and are reported as labelled. Returns (windows, status);
    status is "none" (no file), "ok" or "unreadable" (rows kept as evidence, not applied)."""
    path = base / "cleaning.json"
    if not path.exists():
        return [], "none"
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        out = [{"start": datetime.datetime.fromisoformat(r["start_utc"]).timestamp(),
                "end": datetime.datetime.fromisoformat(r["end_utc"]).timestamp(),
                "note": str(r.get("note", ""))[:200]} for r in rows]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return [], "unreadable"
    return out, "ok"


def _in_cleaning(t: float, windows: list[dict]) -> bool:
    return any(w["start"] <= t <= w["end"] for w in windows)


def _interval(a: float, b: float, cls: str = "silent", arrived: int = 0, open_ended: bool = False,
              causes: tuple[str, ...] = ()) -> dict:
    """A span with no usable frame. `cls` comes from the rows that arrived inside it, so a
    camera that delivered dark frames is never called unreachable. `causes` names each row
    cause in order when the class is "attempted" (the span mixes them). `open_ended` marks the
    span still running to now: its end is the reading time, not a return of usable frames."""
    reason = {"dark": "camera delivered %d frame(s), all too dark to use (dark, not unreachable)" % arrived,
              "blind": "camera answered and saw nothing: %d blind row(s) (lens covered or too dark for it)" % arrived,
              "unreachable": "camera host unreachable: %d row(s) could not reach it (ssh/scp failed, no frame)" % arrived,
              "no_camera": "camera host answered but had no camera device: %d row(s) (device missing, not unreachable)" % arrived,
              "failed": "camera delivered %d row(s) whose capture or upload failed (no frame)" % arrived,
              "attempted": "camera delivered %d row(s) in the span, none a usable frame (%s)"
                           % (arrived, " then ".join(causes) or "mixed causes"),
              "silent": "no frame arrived for over 300 s: camera unreachable or blind"}[cls]
    start, stop = span_clock(a, b)
    out = {"from_utc": start, "to_utc": stop, "minutes": round((b - a) / 60), "reason": reason,
           "class": cls, "arrived": arrived}
    if causes:
        out["causes"] = list(causes)
    if open_ended:
        out["open"] = True
    return out


def span_segments(a: float, b: float, arrived: list[dict]) -> list[dict]:
    """One gap split at the boundaries where the delivered rows' cause changes.

    A night can deliver dark frames, then blind rows, then unreachable ones; one class for the
    whole span would name only one of them. Each stretch is classified by the rows inside it
    (gap_class), so the same rules apply per stretch as per span.
    """
    inside = [r for r in arrived
              if a < float(r["captured_at_epoch_s"]) <= b
              and not (r.get("status") == "ok" and not _dark_row(r))]
    if not inside:
        return [_interval(a, b, "silent", 0)]
    breaks = [a]
    prev = None
    for r in inside:
        c = _row_cause(r)
        if prev is not None and c != prev:
            # gap_class counts rows a < t <= b, so the row that starts the new cause must
            # fall in the later stretch only: end the earlier one just before it.
            breaks.append(float(r["captured_at_epoch_s"]) - 1e-6)
        prev = c
    breaks.append(b)
    out = []
    for lo, hi in zip(breaks, breaks[1:]):
        cls, n = gap_class(lo, hi, arrived)
        causes = ()
        if cls == "attempted":
            causes = tuple(dict.fromkeys(_row_cause(r) for r in inside
                                         if lo < float(r["captured_at_epoch_s"]) <= hi))
        out.append(_interval(lo, hi, cls, n, causes=causes))
    return out


def _spans(times: list[float], arrived: list[dict]) -> list[dict]:
    return [seg for a, b in unobserved_gaps(times) for seg in span_segments(a, b, arrived)]


def trailing_spans(times: list[float], arrived: list[dict], now: float) -> list[dict]:
    """The span from a room's newest usable frame to now, split where the camera went quiet.

    Rows that arrived inside it say what the camera was doing: delivering dark frames (the
    room is dark), delivering nothing usable (blind or failed upload), or nothing at all
    (unreachable). A camera that delivered until some time and then stopped gets two spans,
    so the later unreachable stretch is not folded into the earlier dark one. The last span
    is marked open: its end is the reading time, not a return of usable frames.
    """
    gap = trailing_gap(times, now)
    if gap is None:
        return []
    a, _ = gap
    delivered = [float(r["captured_at_epoch_s"]) for r in arrived if float(r["captured_at_epoch_s"]) > a]
    if not delivered:
        return [dict(_interval(a, now, "silent"), open=True)]
    last = max(delivered)
    if now - last > PAIR_MAX_GAP:
        return span_segments(a, last, arrived) + [dict(_interval(last, now, "silent"), open=True)]
    tail = span_segments(a, now, arrived)
    tail[-1]["open"] = True
    return tail


def night_lights_out(lights: list[dict], data_end: float | None = None) -> float | None:
    """Start of the latest night: the first lamp-off of a dark run lasting at least NIGHT_MIN_S.
    A dark run starts at the first lamp-off after the previous lamp-on (or at the first lamp-off of
    the data) and ends at the next lamp-on; a run still open at data_end counts up to data_end. The
    last lamp-off of the day is not the night: it is a daytime switch. None (UNKNOWN) when no run
    qualifies."""
    night = None
    run_start = None
    for e in sorted(lights, key=lambda ev: ev["t"]):
        if e["kind"] == "off" and run_start is None:
            run_start = e["t"]
        elif e["kind"] == "on" and run_start is not None:
            if e["t"] - run_start >= NIGHT_MIN_S:
                night = run_start
            run_start = None
    if run_start is not None and data_end is not None and data_end - run_start >= NIGHT_MIN_S:
        night = run_start
    return night


def both_rooms_settled_runs(lall: list[dict], ltimes: list[float], brecs: list[dict]) -> list[tuple[float, float]]:
    """Candidate night: bedroom settled (quiet, luma <= SETTLED_LUMA) AND the living room quiet at the
    same instant (its latest frame at most PAIR_MAX_GAP old), sustained for SETTLED_MIN_S. Both rooms
    must be observed; a gap in either ends the run. Not validated: see the rhythm labels."""
    def living_quiet(t: float) -> bool:
        i = bisect.bisect_right(ltimes, t) - 1
        if i < 0 or t - ltimes[i] > PAIR_MAX_GAP:
            return False
        act = lall[i]["activity"]
        return act is not None and act < QUIET and lall[i]["luma"] >= QUIET_MIN_LUMA

    return runs(brecs, lambda r: r["activity"] is not None and r["activity"] < QUIET
                and QUIET_MIN_LUMA <= r["luma"] <= SETTLED_LUMA and living_quiet(r["t"]), SETTLED_MIN_S)


def summarize(living: tuple[list[dict], list[float]], bedroom: tuple[list[dict], list[float]],
              blind: list[dict] = (), cleaning: list[dict] = (),
              arrived: dict[str, list[dict]] | None = None, now: float | None = None) -> dict:
    """`arrived` maps a room to every row the camera delivered (usable or not); without it
    every gap keeps the silent class, the conservative reading of "nothing usable arrived".
    `now` adds the still-open span from each room's newest usable frame; without it only
    closed gaps between usable frames are listed."""
    arrived = arrived or {}
    lall, ltimes = living
    ball, btimes = bedroom
    # Labelled cleaning frames never feed the rhythm; the unobserved-gap check still uses all times.
    lrecs = [r for r in lall if not _in_cleaning(r["t"], cleaning)]
    brecs = [r for r in ball if not _in_cleaning(r["t"], cleaning)]
    # luma_events indexes the full series by time, so it runs on all frames and cleaning events are dropped.
    lights = [e for e in luma_events(lall, ltimes) if not _in_cleaning(e["t"], cleaning)] if lall else []
    settled = runs(brecs, lambda r: r["activity"] is not None and r["activity"] < QUIET
                   and QUIET_MIN_LUMA <= r["luma"] <= SETTLED_LUMA, SETTLED_MIN_S)
    lights_out = night_lights_out(lights, lrecs[-1]["t"] if lrecs else None)
    first_active = None
    if lights_out is not None:
        # The 600 s trailing window still holds the lamp's own change for 600 s; skip it.
        for rec in lrecs:
            if rec["t"] > lights_out + ACT_WINDOW and rec["activity"] is not None and rec["activity"] >= QUIET:
                first_active = rec["t"]
                break
    quiet = runs(lrecs, lambda r: r["activity"] is not None and r["activity"] < QUIET
                 and r["luma"] >= QUIET_MIN_LUMA, QUIET_BLOCK_MIN_S)
    longest = max(quiet, key=lambda b: b[1] - b[0]) if quiet else None
    return {
        "status": "provisional",
        "unknown_intervals": {
            room: _spans(times, arrived.get(room, []))
            + (trailing_spans(times, arrived.get(room, []), now) if now is not None else [])
            + [b for b in blind if b["room"] == room]
            for room, times in (("living room", ltimes), ("bedroom", btimes))},
        "labelled_cleaning": [{"from_utc": hhmm(w["start"]), "to_utc": hhmm(w["end"]),
                               "minutes": round((w["end"] - w["start"]) / 60), "note": w["note"]}
                              for w in cleaning],
        "lights_events": [{"utc": hhmm(e["t"]), "kind": e["kind"], "step": e["step"]} for e in lights],
        "lights_out_utc": hhmm(lights_out),
        "lights_out_iso": iso_utc(lights_out),
        "first_activity_after_lights_out_utc": hhmm(first_active),
        "settled_for_night": [{"from_utc": hhmm(a), "to_utc": hhmm(b), "minutes": round((b - a) / 60)}
                              for a, b in settled],
        "night_candidate_both_rooms_settled": [
            {"from_utc": hhmm(a), "to_utc": hhmm(b), "minutes": round((b - a) / 60)}
            for a, b in both_rooms_settled_runs(lall, ltimes, brecs)],
        "longest_quiet_block_living_room": (
            {"from_utc": hhmm(longest[0]), "to_utc": hhmm(longest[1]),
             "from_iso": iso_utc(longest[0]), "to_iso": iso_utc(longest[1]),
             "minutes": round((longest[1] - longest[0]) / 60)} if longest else None),
        "thresholds": {"pair_max_gap_s": PAIR_MAX_GAP, "activity_window_s": ACT_WINDOW, "quiet": QUIET,
                       "quiet_min_luma": QUIET_MIN_LUMA,
                       "luma_step": LUMA_STEP, "event_gap_s": EVENT_GAP,
                       "settled_bedroom_luma_max": SETTLED_LUMA, "settled_min_s": SETTLED_MIN_S},
        "validation": PROVISIONAL,
    }


def _parsed_iso(value):
    """A dated summary field, or None: an unreadable date must never become a claim."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.datetime.fromisoformat(value)
    except ValueError:
        return None


def _age_days(dt, now):
    return None if dt is None or now is None else int((now - dt.timestamp()) // 86400)


def _today(dt, now):
    """True when dt and now share the calendar date, so a reading is genuinely 'today',
    not merely within the last 24 hours (e.g. a 17:20Z lights out read at 02:45Z the
    next morning is last night, not today)."""
    if dt is None or now is None:
        return False
    return dt.date() == datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date()


def _last_night(dt, now):
    """True for the previous UTC calendar date within the last 24 hours: the night that
    just passed (e.g. lights out 19:42Z read at 01:18Z next morning), not an older night."""
    if dt is None or now is None:
        return False
    now_date = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date()
    return (now_date - dt.date()).days == 1 and now - dt.timestamp() < 86400


def _age_suffix(dt, now):
    if dt is None or now is None:
        return ""
    if _today(dt, now):
        return " (today)"
    if _last_night(dt, now):
        return " (last night)"
    days = _age_days(dt, now)
    return f" ({max(days, 1)}d ago)"


def _quiet_age_suffix(dt, now):
    if dt is None or now is None:
        return ""
    if _today(dt, now):
        return "; today"
    if _last_night(dt, now):
        return "; last night"
    days = _age_days(dt, now)
    return f"; {max(days, 1)}d ago"

def rhythm_line(summary: dict, now: float | None = None) -> str:
    """One plain line for the household window; missing parts read UNKNOWN.

    The night, its first activity and the longest quiet block can come from different
    dates. Date each part the summary actually dates; never imply one night from a
    shared time of day.
    """
    quiet = summary.get("longest_quiet_block_living_room")
    if quiet:
        q_from, q_to = _parsed_iso(quiet.get("from_iso")), _parsed_iso(quiet.get("to_iso"))
        start = quiet["from_utc"] + (" on " + q_from.date().isoformat() if q_from else "")
        end = quiet["to_utc"] + (" on " + q_to.date().isoformat() if q_to else "")
        age = _quiet_age_suffix(q_from, now)
        quiet_text = f"{start} to {end} ({quiet['minutes']} min{age})"
    else:
        quiet_text = "UNKNOWN"
    lo_dt = _parsed_iso(summary.get("lights_out_iso"))
    when = ("" if lo_dt is None else " on " + lo_dt.date().isoformat()
            + _age_suffix(lo_dt, now))
    return ("RHYTHM (provisional): lights out " + (summary.get("lights_out_utc") or "UNKNOWN") + when
            + "; first living-room activity after that "
            + (summary.get("first_activity_after_lights_out_utc") or "UNKNOWN")
            + "; longest quiet block " + quiet_text + ". " + gap_text(summary)
            + "Not checked against the household yet.")


def gap_text(summary: dict) -> str:
    """Plain sentence per room: how many spans had no usable frame and what the camera did in them."""
    unknown = summary.get("unknown_intervals") or {}
    parts = []
    for room, spans in unknown.items():
        if not spans:
            continue
        counts = {}
        for s in spans:
            counts[s.get("class", "silent")] = counts.get(s.get("class", "silent"), 0) + 1
        labels = (("dark", "%d dark"), ("blind", "%d camera answered, blind"),
                  ("unreachable", "%d camera host unreachable"),
                  ("no_camera", "%d camera device unavailable"),
                  ("failed", "%d capture/upload failed"),
                  ("attempted", "%d delivered no usable frame (mixed causes)"),
                  ("silent", "%d camera unreachable or blind"))
        detail = [fmt % counts[cls] for cls, fmt in labels if counts.get(cls)]
        parts.append("%s %d UNKNOWN gap(s) (%s)" % (room, len(spans), ", ".join(detail)))
    return ("UNKNOWN, no usable frame: " + "; ".join(parts) + ". ") if parts else ""


def buckets(frames: list[dict]) -> list[dict]:
    """15-min buckets: median consecutive-frame change (0-1, per /255) and mean luma.

    Dim-touching pairs are counted as ``dim_pairs`` and left out of the median:
    a bucket whose pairs are all dim carries activity None (absence, not 0.0),
    and ``frame_pairs`` counts only measurable pairs.
    """
    cells: dict[int, dict] = {}
    for a, b in zip(frames, frames[1:]):
        ta, tb = float(a["captured_at_epoch_s"]), float(b["captured_at_epoch_s"])
        if tb - ta > PAIR_MAX_GAP or len(a["grid"]) != len(b["grid"]):
            continue
        k = int(tb // BUCKET) * BUCKET
        cell = cells.setdefault(k, {"diffs": [], "luma": [], "dim_pairs": 0})
        if _dim_pair(a, b):
            cell["dim_pairs"] += 1
        else:
            cell["diffs"].append(grid_distance(a["grid"], b["grid"]) / 255.0)
    for row in frames:
        k = int(float(row["captured_at_epoch_s"]) // BUCKET) * BUCKET
        cells.setdefault(k, {"diffs": [], "luma": [], "dim_pairs": 0})["luma"].append(float(row["mean_luma"]))
    series, prev_luma = [], None
    for k in sorted(cells):
        cell = cells[k]
        luma = statistics.mean(cell["luma"]) if cell["luma"] else None
        act = statistics.median(cell["diffs"]) if len(cell["diffs"]) >= 3 else None
        bucket = {
            "utc": hhmm(k),
            "utc_iso": iso_utc(k),
            "frame_pairs": len(cell["diffs"]),
            "activity": None if act is None else round(act, 4),
            "mean_luma": None if luma is None else round(luma, 1),
            "lights_flag_luma_jump": None if luma is None or prev_luma is None else round(luma - prev_luma, 1),
        }
        if cell["dim_pairs"]:
            bucket["dim_pairs"] = cell["dim_pairs"]
        series.append(bucket)
        if luma is not None:
            prev_luma = luma
    return series


def quantiles(series: list[dict]) -> dict | None:
    acts = sorted(s["activity"] for s in series if s["activity"] is not None)
    if not acts:
        return None
    return {"p10": acts[len(acts) // 10], "p50": round(statistics.median(acts), 4),
            "p90": acts[min(len(acts) - 1, int(len(acts) * 0.9))]}


def sound_by_hour(audio_rows: list[dict]) -> dict:
    bins: dict[str, dict[str, list[float]]] = {}
    days: dict[tuple[str, str], set[str]] = {}
    for row in audio_rows:
        t, rms, room = row.get("t"), row.get("rms"), row.get("room")
        if not isinstance(t, (int, float)) or not isinstance(rms, (int, float)):
            continue
        g = time.gmtime(t)
        hour = f"{g.tm_hour:02d}"
        bins.setdefault(str(room), {}).setdefault(hour, []).append(float(rms))
        days.setdefault((str(room), hour), set()).add(time.strftime("%Y-%m-%d", g))
    return {room: {hour: {"samples": len(vals), "median_rms": round(statistics.median(vals), 1),
                          "days": len(days.get((room, hour), ()))}
                   for hour, vals in sorted(hours.items())}
            for room, hours in sorted(bins.items())}


def visit_window(base: Path, now: float) -> dict:
    """Guests tag from SITE/spatial/work/household/visit.json: {"start_utc", "end_utc", "note"}
    as ISO timestamps with offsets. The party is tagged so the daily rhythm does not read it as
    the household's normal evening. Missing file -> no visit; unreadable file -> UNKNOWN."""
    path = base / "visit.json"
    if not path.exists():
        return {"guests_present": False, "source": "none"}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        start = datetime.datetime.fromisoformat(doc["start_utc"]).timestamp()
        end = datetime.datetime.fromisoformat(doc["end_utc"]).timestamp()
    except (OSError, ValueError, TypeError, KeyError):
        return {"guests_present": None, "source": "visit.json", "reason": "unreadable: UNKNOWN"}
    return {"guests_present": start <= now <= end, "source": "visit.json", "start_utc": doc["start_utc"],
            "end_utc": doc["end_utc"], "note": str(doc.get("note", ""))[:200]}


def build(signature_rows: list[dict], audio_rows: list[dict], now: float,
          blind: list[dict] | None = None, visit: dict | None = None,
          cleaning: list[dict] | None = None, cleaning_status: str = "none") -> dict | None:
    cleaning = cleaning or []
    audio_rows = [r for r in audio_rows if not isinstance(r.get("t"), (int, float))
                  or not _in_cleaning(float(r["t"]), cleaning)]
    frames = load_frames(signature_rows)
    if not any(frames.values()):
        return None
    rooms = {}
    for room in ROOMS:
        if frames[room]:
            series = buckets(frames[room])
            rooms[room] = {"ok_samples": len(frames[room]), "buckets": series,
                           "activity_quantiles": quantiles(series),
                           "usable_buckets": sum(1 for s in series if s["activity"] is not None)}
    living = frame_records(frames["living room"]) if frames["living room"] else ([], [])
    bedroom = frame_records(frames["bedroom"]) if frames["bedroom"] else ([], [])
    newest = max(float(r["captured_at_epoch_s"]) for rs in frames.values() for r in rs)
    newest_by_room = {room: iso_utc(max((float(r["captured_at_epoch_s"]) for r in frames[room]), default=None))
                      for room in ROOMS}
    return {"version": 1, "generated_utc": datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
            .isoformat(timespec="seconds"),
            # Freshness of the newest usable frame; a negative age is a future-dated row, not a reading.
            "newest_frame_utc": iso_utc(newest), "frame_age_s": round(now - newest, 1),
            "newest_frame_by_room": newest_by_room,
            "method": "rooms: median consecutive-frame change /255 over gaps <= 300 s, 15-min buckets; "
                      "summary: 600 s trailing change, lamp steps, settled and quiet runs",
            "rooms": rooms,
            "summary": summarize(living, bedroom, blind or [], cleaning,
                                 arrived={room: arrived_rows(signature_rows, room) for room in ROOMS},
                                 now=now),
            "sound_by_hour": sound_by_hour(audio_rows),
            "visit": visit if visit is not None else {"guests_present": False, "source": "none"},
            "cleaning_status": cleaning_status}


def write_atomic(path: Path, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--site", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.site.is_dir():
        raise SystemExit(f"site does not exist: {args.site}")
    base = args.site / HOUSEHOLD
    cleaning, cleaning_status = cleaning_windows(base)
    now = time.time()
    report = build(read_jsonl(base / "signatures.jsonl"), read_jsonl(base / "audio.jsonl"), now,
                   operator_blind(base), visit_window(base, now), cleaning, cleaning_status)
    if report is None:
        print("activity: no ok signature rows for any room: UNKNOWN", file=sys.stderr)
        return 1
    write_atomic(base / "activity.json", report)
    print(rhythm_line(report["summary"], now))
    return 0


if __name__ == "__main__":
    sys.exit(main())

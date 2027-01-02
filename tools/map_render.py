#!/usr/bin/env python3
"""Apartment map: room-level markers with confidence, derived numbers only.

Usage: python3 -I tools/map_render.py --site SITE

Inputs (all read-only, under SITE):
  spatial/work/household/labels.tsv   human labels, "<utc>\t<key>=<value>..." rows
  spatial/work/household/activity.json room activity buckets (camera grid change)
  spatial/work/household/phones.jsonl phone rows; top-level "t" is the collector time
  network/devices.jsonl               bounded network probe: Redmi10 home-Wi-Fi sighting
                                      (same source and 15-minute bound as household-phones)

Outputs (overwritten each run, under SITE/senses/map):
  apartment-map.svg
  apartment-map.txt
  map-state.json        (derived numbers, what the markers say and why)

Activity freshness: a bucket needs an absolute "utc_iso" (a bare HH:MM label is
UNKNOWN, never today). A bucket later than now (plus slack) is rejected as future-dated.
A bucket's age is counted from the end of its 15-minute coverage window (an open
bucket covering now has age 0), because its frames describe that window, not its
start; a room whose newest usable bucket window ended more than ACTIVITY_FRESH_S
ago is "historical", not current, and is never cited as the busiest room now.

Rules:
  - A marker's room comes only from the newest label for that person.
  - Freshness: <= 2 h  -> confidence "medium"; <= 24 h -> "low"; older or missing -> UNKNOWN.
  - Two rooms named in one label -> "low" and the marker sits in the first room named.
  - UNKNOWN markers are drawn as a grey ghost at the last known room (or in the side panel),
    unless the label is older than 168 h: then it is history in the legend, no token.
  - Best guess per person: room from the newest room label, confidence from its
    freshness (medium 0.8, low 0.5, ghost decays by half-life 12 h). Camera activity
    is cited in the evidence phrase but never raises a person's number.
  - Rozalia: room-level only, no history drawn, until Ilya confirms with her.
  - Floor plan is schematic: room rectangles are not measured.
"""
import argparse
import contextlib
import datetime
import html
import importlib.util
import io
import json
import math
import os
import re
import statistics
import sys
import textwrap

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "src"))
import map_tiles  # noqa: E402  (the terminal tile model; the text twin is drawn from it)
import rssi_motion  # noqa: E402  (same verdict gates the signal line names)
from mishe_tauftauf.redmi10_stream import MAX_ROW_AGE_S  # noqa: E402  (the reader's per-row gate)

SITE = ""          # site root, set by configure()
HERE = ""          # output directory, set by configure()
HH = ""            # household input directory, set by configure()
LABELS = ""
ACTIVITY = ""
FLOORPLAN = ""     # SITE/senses/map/floorplan.json, set by configure()
RSSI_HISTORY = ""  # SITE/senses/map/rssi-history.jsonl, set by configure()
ROUTER_STATION = ""  # SITE/senses/map/router-station-redmi10.jsonl, set by configure()
RSSI_MOTION = ""  # SITE/senses/map/rssi-motion-router-station.json, set by configure()
NOW = datetime.datetime.now(datetime.timezone.utc)
ACTIVITY_FRESH_S = 30 * 60   # newest usable bucket window ended longer ago than this is historical
ACTIVITY_BUCKET_S = 15 * 60  # household_activity bucket width: coverage window ends at start + this
DIM_LUMA = 20.0  # below this mean luma a frame cannot show motion (sensor floor): the activity
                # number is then a floor reading, not evidence the room is still. Same floor
                # household_activity uses to refuse dim frames as quiet evidence.
def _luma_phrase(luma):
    """A bucket's luma as a reader should see it. Below the floor it says so; at or above
    the floor the bucket was dim-touching on its pairs, so "below 20" would be false."""
    if not isinstance(luma, (int, float)):
        return None
    if luma < DIM_LUMA:
        return "mean luma %.1f below %.0f" % (luma, DIM_LUMA)
    return "mean luma %.1f, frame pairs still dim-touching" % luma


MIN_MEASURABLE_PAIRS = 3  # household_activity.buckets emits an activity median only at >=3 measurable pairs
FUTURE_SLACK_S = 60          # a bucket this far past NOW is future-dated, rejected
# "Bucket dim" says the frame cannot show motion; it does not say whether that is ordinary for the
# room and hour. The share of retained frames that sat below the floor in the same UTC hour is read
# from a bounded tail of the frame store (spatial/work/household/signatures.jsonl) so the pane can
# say how usual it is. Measured 2026-12-18 over 33,959 frames/42 days: the living room is dim in
# 12-16% of 18-21Z frames but 8 of 41 evenings were dim from ~20Z on, so a frame share alone
# understates how ordinary a dim evening is; the date count is printed beside it.
# The same join answers the near-black question on the bedroom attempt line: measured the same day,
# near-black (mean luma under DARK_LUMA) bedroom frames are 5% of 21Z, 12% of 00Z and 49% of 04Z
# (on 3 of 33, 2 of 16 and 5 of 10 dates), and the living room never goes under it, so a dark
# bedroom frame at night is the room, not a broken camera.
DARK_LUMA = 4.0  # mirrors map_priors.DARK_LUMA / map_tiles.DARK_LUMA: no usable ok frame exists under it
DIM_HISTORY_MIN_FRAMES = 20  # fewer frames than this in the hour: no share is claimed


def configure(site, now=None):
    """Point the renderer at one site; the site is an argument, never the file location."""
    global SITE, HERE, HH, LABELS, ACTIVITY, FLOORPLAN, RSSI_HISTORY, ROUTER_STATION, RSSI_MOTION, NOW
    site = os.path.abspath(site)
    SITE = site
    HH = os.path.join(site, "spatial", "work", "household")
    LABELS = os.path.join(HH, "labels.tsv")
    ACTIVITY = os.path.join(HH, "activity.json")
    HERE = os.path.join(site, "senses", "map")
    FLOORPLAN = os.path.join(HERE, "floorplan.json")
    RSSI_HISTORY = os.path.join(HERE, "rssi-history.jsonl")
    ROUTER_STATION = os.path.join(HERE, "router-station-redmi10.jsonl")
    RSSI_MOTION = os.path.join(HERE, "rssi-motion-router-station.json")
    NOW = now or datetime.datetime.now(datetime.timezone.utc)

# Room vocabulary for label text. Geometry is NOT here: the drawing comes from
# SITE/senses/map/floorplan.json (Ilya said 2 rooms; the others are not carried).
ROOMS = ["living_room", "hallway", "bedroom", "balcony", "wardrobe", "kitchen_stall"]
BLIND_CAP = 0.3                                      # a blind-spot room is never seen, only inferred
# Living room left part, metres from the living room corner (Ilya, 11 Nov: camera cannot see
# the left part or the kitchen stall). Inferred; drawn dashed red.
BLIND_SPOT_M = (0.0, 0.0, 2.2, 5.0)
PLAN_SCALE = 50    # pixels per metre
PLAN_PAD = 20
ROOM_LABEL = {
    "living_room": "living room",
    "hallway": "hallway",
    "bedroom": "bedroom",
    "balcony": "balcony (no sensor)",
    "wardrobe": "wardrobe",
    "kitchen_stall": "kitchen stall (cannot see)",
}
PEOPLE = ["ilya", "rozalia", "bruno"]
KEY_VALUE = re.compile(r"(\w+)=([^\t\s]+)")
TS = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")


def parse_ts(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def room_of(value):
    """Return the first known room named in a label value, or None."""
    text = value.lower()
    hits = []
    for room in ROOMS:
        key = room if room != "living_room" else "living"
        pos = text.find(key)
        if pos >= 0:
            hits.append((pos, room))
    if not hits:
        return None, 0
    hits.sort()
    return hits[0][1], len(hits)


def newest_labels():
    """Per person: (newest label of any kind, newest label that names a room).

    labels.tsv holds optional human labels; a plant without it renders every person
    UNKNOWN instead of failing.
    """
    any_ = {p: None for p in PEOPLE}
    room = {p: None for p in PEOPLE}
    try:
        fh = open(LABELS, encoding="utf-8")
    except FileNotFoundError:
        return any_, room
    with fh:
        for line in fh:
            m = TS.match(line)
            if not m:
                continue
            ts = parse_ts(m.group(1))
            for key, value in KEY_VALUE.findall(line):
                if key not in PEOPLE:
                    continue
                r, n = room_of(value)
                entry = (ts, value, r, n)
                if any_[key] is None or ts > any_[key][0]:
                    any_[key] = entry
                if r is not None and (room[key] is None or ts > room[key][0]):
                    room[key] = entry
    return any_, room


def freshness(ts):
    age_h = (NOW - ts).total_seconds() / 3600.0
    if age_h <= 2:
        return "medium", age_h
    if age_h <= 24:
        return "low", age_h
    return "UNKNOWN", age_h


def _ghost_age(age_h):
    """A stale label's age in the legend's bands: hours under two days, days beyond.

    Live 2026-12-16 05:31Z the SVG footer read `ghost: label
    bedroom_at_mac_playing_guitar is 832 h old` while the legend beside it
    read `34.7d ago` for the same label — one age, two units. Days carry the
    legend's `%.1fd` shape so the two surfaces agree; under 48 h the hour
    count is the smaller, plainer reading and stays.
    """
    if age_h >= 48:
        return "%.1fd" % (age_h / 24.0)
    return "%.0f h" % age_h


def parse_iso(s):
    """Absolute timestamp with an offset, in UTC; anything else is None (no date, no reading)."""
    if not isinstance(s, str):
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        t = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is None:
        return None
    return t.astimezone(datetime.timezone.utc)


def _room_frame_age(stamp):
    """Age now of a room's newest camera frame stamp, or None (UNKNOWN) when missing or undated."""
    when = parse_iso(stamp)
    return None if when is None else max(0.0, (NOW - when).total_seconds())


def newest_gap_class(spans):
    """Class of a room's span still open at the reading time, else of its last-listed span.

    "dark": the camera kept delivering frames that were all too dark to use; "attempted": rows
    arrived, none usable; "silent" (or a span written before the classes existed): nothing
    arrived. The open span wins because bare HH:MM labels cannot be ordered by string: the
    producer lists it last, after the closed gaps and any stated blind span. None when the
    room has no span at all.
    """
    if not isinstance(spans, list) or not spans:
        return None
    open_ = [s for s in spans if s.get("open") is True]
    newest = open_[-1] if open_ else spans[-1]
    return newest.get("class") or "silent"


def dim_history(room, hour):
    """How usual a frame too dark to show motion is in this room at this UTC hour, or None (UNKNOWN).

    Delegates to map_tiles.luma_history, which owns the bounded frame-store read; kept here because
    the renderer's state and tests read this name.
    """
    return map_tiles.luma_history(HH, room, hour, DIM_LUMA, DIM_HISTORY_MIN_FRAMES)


def dim_history_text(room, hour):
    """How often the room was dim at this UTC hour: short phrase, full clause, numbers or None."""
    try:
        h = dim_history(room, hour)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        # An unreadable store must cost this one clause, never the whole map.
        return ("dim usualness UNKNOWN (frame store unreadable: %s)" % type(exc).__name__,
                "how usual that is stays UNKNOWN: the frame store could not be read (%s)" % type(exc).__name__,
                None)
    if h is None:
        return ("dim usualness UNKNOWN (no frame history for this hour)",
                "no frame history for this hour, so how usual that is stays UNKNOWN", None)
    pct = 100.0 * h["dim"] / h["frames"]
    short = "dim on %d/%d dates at %02dZ; %.0f%% of %d frames" % (
        h["dim_dates"], h["dates"], hour, pct, h["frames"])
    full = "dim on %d of %d dates at %02dZ: %.0f%% of %d retained frames" % (
        h["dim_dates"], h["dates"], hour, pct, h["frames"])
    return short, full, h


def room_activity():
    """Newest usable activity per room, with freshness (derived numbers only).

    state: "current" (newest dated bucket window ended within ACTIVITY_FRESH_S ago),
    "historical" (older), or "UNKNOWN" (no dated usable bucket). Bucket age is counted
    from its 15-minute coverage window end; an open bucket covering NOW has age 0.
    A bare HH:MM label is never given a date.
    """
    out = {}
    try:
        data = json.load(open(ACTIVITY, encoding="utf-8"))
    except (OSError, ValueError):
        return {"_error": "activity.json missing or unreadable"}
    summary = data.get("summary") or {}
    unknown = summary.get("unknown_intervals") or {}
    by_room_frame = data.get("newest_frame_by_room") if isinstance(data.get("newest_frame_by_room"), dict) else {}
    for room, v in data.get("rooms", {}).items():
        # activity.json says "living room"; ROOMS and the SVG use "living_room"
        original_room = room
        room = room.replace(" ", "_")
        dated, undated, future = [], 0, 0
        # Newest dated bucket that emitted no activity, with why: "dim" when the
        # bucket sits at the luma floor (frames arrived, motion unmeasurable) or
        # "sparse" when it simply had too few measurable pairs (producer needs 3).
        newest_empty = None
        for b in v.get("buckets", []):
            when = parse_iso(b.get("utc_iso"))
            if b.get("activity") is None:
                # An un-emitted bucket is not silence: frames arrived but no median
                # was emitted. Record the newest such bucket so the historical cause
                # names it instead of a bare "no usable bucket". A dark bucket is
                # not sparse when its pairs were present but dim-touching.
                if when is None or (when - NOW).total_seconds() > FUTURE_SLACK_S:
                    continue
                pairs = b.get("frame_pairs")
                dim_pairs = b.get("dim_pairs")
                luma = b.get("mean_luma") if isinstance(b.get("mean_luma"), (int, float)) else None
                has_pairs = isinstance(pairs, (int, float))
                is_dim = (luma is not None and luma < DIM_LUMA) or (
                    has_pairs and pairs == 0 and isinstance(dim_pairs, (int, float)) and dim_pairs > 0)
                if has_pairs and 0 < pairs < MIN_MEASURABLE_PAIRS and not is_dim:
                    kind, detail = "sparse", int(pairs)
                elif is_dim:
                    kind, detail = "dim", None
                else:
                    continue
                if newest_empty is None or when > newest_empty[0]:
                    newest_empty = (when, kind, detail, luma)
                continue
            if when is None:
                undated += 1
            elif (when - NOW).total_seconds() > FUTURE_SLACK_S:
                future += 1
            else:
                dated.append((when, b))
        reasons = []
        if undated:
            reasons.append("%d bucket(s) without an absolute date" % undated)
        if future:
            reasons.append("%d future-dated bucket(s) rejected" % future)
        if dated:
            when, last = max(dated, key=lambda x: x[0])
            if when > NOW:
                age = (NOW - when).total_seconds()
            else:
                ended = when + datetime.timedelta(seconds=ACTIVITY_BUCKET_S)
                age = max(0.0, (NOW - ended).total_seconds())
            state = "current" if age <= ACTIVITY_FRESH_S else "historical"
            if state == "historical":
                reasons.append("newest usable bucket %s old" % map_tiles._age_text(age))
            entry = {"last_usable_utc": when.isoformat(timespec="seconds"),
                     "activity": last["activity"],
                     "mean_luma": last["mean_luma"] if isinstance(last.get("mean_luma"), (int, float)) else None,
                     "age_s": round(age, 1)}
            if "dim_pairs" in last or "frame_pairs" in last:
                # Post-fix: activity already rests only on measurable pairs.
                is_dim = not last.get("frame_pairs")
            else:
                is_dim = isinstance(entry["mean_luma"], (int, float)) and entry["mean_luma"] < DIM_LUMA
            if is_dim:
                # At the sensor floor motion is unmeasurable, not absent: the activity number is
                # then a floor reading and must not read as "the room is still".
                entry["dim"] = True
                dim_short, dim_full, dim_h = dim_history_text(original_room, NOW.hour)
                if dim_h is not None:
                    entry["dim_history"] = dict(dim_h, hour=NOW.hour, short=dim_short)
                reasons.append("%s: motion unmeasurable, activity is a floor reading (%s)"
                               % (_luma_phrase(entry["mean_luma"]) or "mean luma unknown", dim_full))
        else:
            state = "UNKNOWN"
            reasons.append("no dated usable bucket")
            entry = {"last_usable_utc": None, "activity": None, "mean_luma": None, "age_s": None}
        cause = ""
        if state in ("historical", "UNKNOWN"):
            # A retained unknown interval is history; it explains this staleness only when the
            # room's newest frame is not recent. A camera still delivering frames is named as such.
            frame_age = _room_frame_age(by_room_frame.get(original_room))
            # When the newest buckets carry frames but emitted no median, name why:
            # dimness (motion unmeasurable) or too few measurable pairs (<3), so a
            # stale activity line beside fresh frames is read as a sensor-floor or
            # sparsity lag, not a dead camera. Only when newer than the last usable bucket.
            # This explanation outlives the 30-min "frame recent" window: live 2026-12-26
            # bedroom had two frames at 14:21/14:26Z (one pair, need 3) after a 25 h
            # outage, then went unreachable; 76 min later the map said only
            # "camera host unreachable" beside a 2.0d activity age.
            last_usable = entry.get("last_usable_utc")
            extra = ""
            if newest_empty is not None and (
                    last_usable is None
                    or newest_empty[0].isoformat(timespec="seconds") > last_usable):
                _, kind, detail, luma = newest_empty
                if kind == "dim":
                    lp = _luma_phrase(luma)
                    extra = "newest bucket dim: " + (lp + ", " if lp else "") + "motion unmeasurable"
                    # "Dim" alone reads as a camera fault; say how usual it is for this hour.
                    dim_short, dim_full, dim_h = dim_history_text(original_room, NOW.hour)
                    extra += "; " + dim_full
                    if dim_h is not None:
                        entry["dim_history"] = dict(dim_h, hour=NOW.hour, short=dim_short)
                else:
                    extra = "newest buckets have only %d measurable pair%s, need %d" % (
                        detail, "" if detail == 1 else "s", MIN_MEASURABLE_PAIRS)
            frame_recent = frame_age is not None and frame_age <= ACTIVITY_FRESH_S
            if frame_recent:
                cause = "camera frame recent, newest %s old, but no usable activity bucket" % map_tiles._age_text(frame_age)
                if extra:
                    cause += " (" + extra + ")"
            elif newest_gap_class(unknown.get(original_room)) == "dark":
                # The camera delivered frames the whole span; the room was dark. Calling that
                # "unreachable" hid a working camera (live 2026-12-19: bedroom dark from 21:03Z).
                cause = "camera frames arriving too dark to use (dark, not unreachable)"
            elif newest_gap_class(unknown.get(original_room)) == "blind":
                # The camera answered and judged its own view blind: a covered lens or a room
                # darker than the camera can use. Unreachable is the wrong word for that.
                cause = "camera answering but blind (lens covered or too dark for it)"
            elif newest_gap_class(unknown.get(original_room)) == "unreachable":
                # Rows were delivered but every attempt failed to reach the camera host.
                cause = "camera host unreachable (ssh/scp failed, no frame)"
            elif newest_gap_class(unknown.get(original_room)) == "no_camera":
                # The Mac answered ssh but reported no camera device: reachable, not asleep.
                cause = "camera host reachable but has no camera device (device missing, not unreachable)"
            elif newest_gap_class(unknown.get(original_room)) == "failed":
                cause = "camera delivered rows whose capture or upload failed (no frame)"
            elif newest_gap_class(unknown.get(original_room)) == "attempted":
                # Mixed causes in one span: name them rather than picking one.
                cause = "camera delivered rows with no usable frame (mixed causes)"
            elif unknown.get(original_room):
                cause = "camera unreachable or blind"
            if extra and not frame_recent:
                # The newest un-emitted bucket still explains why the newest usable frame
                # did not produce activity, even now that the camera is unreachable again.
                cause = extra + ("; " + cause if cause else "")
            if cause:
                reasons.append(cause)
        entry.update(state=state, reason="; ".join(reasons), cause=cause, usable_buckets=v.get("usable_buckets"))
        out[room] = entry
    out["_generated_utc"] = data.get("generated_utc")
    out["_newest_frame_utc"] = data.get("newest_frame_utc")
    by_room = data.get("newest_frame_by_room")
    out["_newest_frame_by_room"] = {k.replace(" ", "_"): v for k, v in by_room.items()} if isinstance(by_room, dict) else None
    return out


def markers(any_, room):
    rows = {}
    for person in PEOPLE:
        item = any_.get(person)
        last_room = room.get(person)
        if item is None:
            rows[person] = {"room": None, "confidence": "UNKNOWN", "why": "no label ever recorded"}
            continue
        ts, value, r, n = item
        if r is None:
            # newest label names no room: ghost at the last room-naming label, UNKNOWN
            if last_room is None:
                rows[person] = {"room": None, "confidence": "UNKNOWN",
                                "why": "no room-level label ever; newest: %s" % value}
                continue
            lts, lvalue, lroom, _ = last_room
            _, age_h = freshness(lts)
            rows[person] = {"room": lroom, "confidence": "UNKNOWN",
                            "why": "ghost: last room label %s (%s old); newest label %s names no room"
                                   % (lvalue, _ghost_age(age_h), value),
                            "label_utc": lts.strftime("%Y-%m-%dT%H:%MZ"), "age_h": round(age_h, 1)}
            continue
        conf, age_h = freshness(ts)
        if n > 1 and conf != "UNKNOWN":
            conf = "low"
        why = ("label: %s" % value) if conf != "UNKNOWN" else \
              "ghost: label %s is %s old" % (value, _ghost_age(age_h))
        rows[person] = {"room": r, "confidence": conf, "why": why,
                        "label_utc": ts.strftime("%Y-%m-%dT%H:%MZ"), "age_h": round(age_h, 1)}
    return rows


# The hand-set night prior never goes stale; learned priors expire with their source.
# Host clock is UTC; the apartment's local night is ASSUMED to be 21:00-05:00 UTC
# until Ilya confirms it (asked on Telegram).
NIGHT_UTC = (21, 5)
NIGHT_BEDROOM = 0.4   # night prior for the two humans, bedroom only
MIN_HELDOUT = 20   # same held-out gate as tools/map_priors.py; per-hour cells must clear it
MIN_HELDOUT_DAYS = 20  # independent UTC dates; mirrors tools/map_priors.py
PRIOR_STALE_HOURS = 48  # same source-freshness limit as tools/map_priors.py
FLOOR = 0.15          # last known room never decays below this
PHONE_MAX_AGE_S = MAX_ROW_AGE_S  # the Redmi10 reader's per-row gate; never a second literal


def in_night(hour):
    start, end = NIGHT_UTC
    return hour >= start or hour < end


def room_prior(room_key, hour):
    """Learned per-room prior for this UTC hour, or the hand-set night prior.

    SITE/senses/map/priors.json is written by tools/map_priors.py. The learned value is used only when
    its leave-one-day-out validation marker is present, generated_utc is timezone-aware and fresh,
    the gate for this hour's window is adopted (``night_gate`` inside 21-05Z, ``day_gate``
    outside it — neither window's verdict licenses the other's hours, and an artifact
    without the window's gate fails closed); and this hour's held-out evidence beats the
    hand-set constant with at least MIN_HELDOUT hours from MIN_HELDOUT_DAYS distinct dates.
    Anything else (missing, stale, thin, legacy, not adopted) keeps the window's measured
    level when the producer recorded one that beat the hand-set constant, else NIGHT_BEDROOM.
    """
    try:
        with open(os.path.join(SITE, "senses", "map", "priors.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        # Valid JSON that is not an object (a list, null, a number) is unreadable priors: hand-set kept.
        if not isinstance(doc, dict):
            return NIGHT_BEDROOM, "hand-set prior %.1f" % NIGHT_BEDROOM
        generated = doc.get("generated_utc")
        if not isinstance(generated, str) or not generated:
            return NIGHT_BEDROOM, "hand-set prior %.1f (learned priors undated)" % NIGHT_BEDROOM
        generated_at = datetime.datetime.fromisoformat(generated)
        if generated_at.tzinfo is None:
            return NIGHT_BEDROOM, "hand-set prior %.1f (learned prior time UNKNOWN)" % NIGHT_BEDROOM
        age_s = (NOW - generated_at).total_seconds()
        if age_s > PRIOR_STALE_HOURS * 3600:
            return NIGHT_BEDROOM, "hand-set prior %.1f (learned priors stale)" % NIGHT_BEDROOM
        if age_s < -FUTURE_SLACK_S:
            return NIGHT_BEDROOM, "hand-set prior %.1f (learned priors future-dated)" % NIGHT_BEDROOM
        rooms = doc.get("rooms")
        room = rooms.get(room_key) if isinstance(rooms, dict) else None
        by_hour = room.get("by_hour_utc") if isinstance(room, dict) else None
        cell = by_hour.get(str(hour)) if isinstance(by_hour, dict) else None
        if doc.get("validation") != "leave-one-day-out":
            return NIGHT_BEDROOM, "hand-set prior %.1f (learned validation UNKNOWN)" % NIGHT_BEDROOM
        gate_key = "night_gate" if in_night(hour) else "day_gate"
        night = room.get(gate_key) if isinstance(room, dict) else None
        if isinstance(night, dict) and night.get("adopted") is True and isinstance(cell, dict):
            heldout_n = cell.get("heldout_n", 0)
            if not isinstance(heldout_n, (int, float)):
                return NIGHT_BEDROOM, "hand-set prior %.1f (hour held-out count UNKNOWN)" % NIGHT_BEDROOM
            heldout_days = cell.get("heldout_days")
            if not isinstance(heldout_days, (int, float)):
                return NIGHT_BEDROOM, "hand-set prior %.1f (hour held-out day count UNKNOWN)" % NIGHT_BEDROOM
            if heldout_n < MIN_HELDOUT:
                return NIGHT_BEDROOM, (
                    "hand-set prior %.1f (learned hour withheld: %s held-out hours < %d, aggregate %s)"
                    % (NIGHT_BEDROOM, heldout_n, MIN_HELDOUT, night.get("heldout_n", "UNKNOWN")))
            if heldout_days < MIN_HELDOUT_DAYS:
                return NIGHT_BEDROOM, (
                    "hand-set prior %.1f (learned hour withheld: %s held-out days < %d, aggregate %s)"
                    % (NIGHT_BEDROOM, heldout_days, MIN_HELDOUT_DAYS, night.get("heldout_days", "UNKNOWN")))
            if cell.get("beats_hand_set") is not True:
                return NIGHT_BEDROOM, (
                    "hand-set prior %.1f (learned hour withheld: held-out did not beat hand-set)"
                    % NIGHT_BEDROOM)
            if isinstance(cell.get("p_active"), (int, float)):
                return float(cell["p_active"]), "learned prior %.2f (n=%d, heldout_n=%d, heldout_days=%d)" % (
                    cell["p_active"], cell.get("n", 0), heldout_n, heldout_days)
            return NIGHT_BEDROOM, (
                "hand-set prior %.1f (learned hour withheld: no numeric p_active)" % NIGHT_BEDROOM)
        if isinstance(night, dict) and night.get("adopted") is True:
            # The gate is adopted but this hour's cell cannot supply a value (absent,
            # thin or malformed): the hours are not the question, so the window's
            # measured level is the same fallback a refused window keeps.
            prior, label = level_fallback(night)
            return prior, "%s (adopted gate, no usable prior for this hour)" % label
        if isinstance(night, dict) and night.get("adopted") is not True:
            reason = night.get("reason")
            if isinstance(reason, str) and reason:
                prior, label = level_fallback(night)
                return prior, "%s (%s)" % (label, reason)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return NIGHT_BEDROOM, "hand-set prior %.1f" % NIGHT_BEDROOM


def level_fallback(gate):
    """The window's measured level when the hand-set constant is worse, else the hand-set one.

    A refused hour keeps the hand-set 0.4, but 0.4 is itself a guess and the same
    held-out folds score the window's own base rate better (live 2026-12-18: bedroom day
    0.2479 vs 0.2696, bedroom night 0.2085 vs 0.2177, living day 0.2494 vs 0.2657; the
    living-room night is the near tie the producer refuses to claim). tools/map_priors.py
    records that rate as ``level`` only when it beat 0.4 on the held-out hours, so a
    missing or non-object block keeps the hand-set constant. The level also carries a
    newest-days forward slice: when ``forward_confirmed`` is False the constant lost the
    newest days to the hand-set 0.4 and is refused here too (live 2026-12-26: bedroom
    night and living-room day). An absent field (artifact written
    before the level forward slice) keeps the aggregate-validated level as before.
    """
    level = gate.get("level") if isinstance(gate, dict) else None
    if (isinstance(level, dict) and level.get("forward_confirmed") is not False
            and isinstance(level.get("p_level"), (int, float))):
        return float(level["p_level"]), "room level prior %.2f" % level["p_level"]
    return NIGHT_BEDROOM, "hand-set prior %.1f" % NIGHT_BEDROOM


def night_bedroom_prior(hour):
    """Learned bedroom night prior for this UTC hour, or the hand-set one."""
    return room_prior("bedroom", hour)


def _phone_home_wifi_clause():
    """Home-Wi-Fi clause for the Redmi10 from the bounded network-devices read, '' when UNKNOWN.

    Reuses household_collector.redmi_network_clause: the same 15-minute-bounded
    probe (router association plus LAN ping) that household-phones and the map's
    phone line already quote. A missing, stale, failed or unknown device read
    adds no clause, never an absence claim.
    """
    try:
        tools_dir = os.path.dirname(os.path.abspath(__file__))
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import household_collector
        return household_collector.redmi_network_clause(SITE, NOW.timestamp())
    except Exception:
        return ""


def phone_home():
    """Ilya's Redmi10 on home Wi-Fi: fresh phones row, else a fresh network-devices sighting.

    age_s is measured at the row's collector time "t"; the effective age is age_s plus
    the time elapsed since t. A stale, failed, undated or future-dated row is not a
    home reading, never "away": absence of a fresh row is not evidence of absence.
    A fresh network-devices read (15-minute bound) listing the Redmi10 associated on
    the home Wi-Fi is positive presence evidence on its own, because the phone's
    body-app stream can be silent while the phone stays on the home network; the
    note names that source and keeps the body row's reason. An absent listing is
    not presence; unreadable, stale or malformed evidence stays UNKNOWN.
    """
    unknown = "phone presence UNKNOWN"
    body_reason = None
    try:
        with open(os.path.join(HH, "phones.jsonl"), encoding="utf-8") as fh:
            last = None
            for line in fh:
                if line.strip():
                    last = line
        doc = json.loads(last)
        row = doc["redmi10"]
        t = doc.get("t")
        if not isinstance(t, (int, float)) or isinstance(t, bool):
            body_reason = "phone row has no collector time"
        else:
            elapsed = NOW.timestamp() - float(t)
            if elapsed < -FUTURE_SLACK_S:
                body_reason = "phone row is future-dated"
            else:
                age = row.get("age_s")
                if row.get("status") != "ok" or not isinstance(age, (int, float)) or isinstance(age, bool):
                    body_reason = "phone status %s" % row.get("status")
                else:
                    effective = float(age) + max(elapsed, 0.0)
                    if effective <= PHONE_MAX_AGE_S:
                        return True, "phone home (Redmi10 on Wi-Fi, effective age %s)" % map_tiles._age_text(effective)
                    body_reason = "last phone row %s old" % map_tiles._age_text(effective)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        body_reason = None
    clause = _phone_home_wifi_clause()
    if isinstance(clause, str) and clause.startswith("; on Wi-Fi"):
        sight = clause[2:] if clause.startswith("; ") else clause
        tail = "; body row: %s" % body_reason if body_reason else ""
        return True, "phone home (Redmi10 %s via network probe%s)" % (sight, tail)
    if body_reason is None:
        return None, unknown
    return None, "%s (%s)" % (unknown, body_reason)


def rssi_evidence():
    """Redmi10 Wi-Fi RSSI fingerprint for this render, as one evidence line (derived numbers only).

    Recomputed each render by tools/rssi_fingerprint.py so the line is never older than the
    render. It is evidence, not a placement: it never changes a marker's room or confidence,
    because leave-one-out accuracy is what decides that, and it sits on Ilya's marker only
    (the Redmi10 is his phone).
    """
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        spec = importlib.util.spec_from_file_location("rssi_fingerprint", os.path.join(here, "rssi_fingerprint.py"))
        fp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fp)
        with contextlib.redirect_stdout(io.StringIO()):
            fp.main(["--site", SITE])
        doc = json.load(open(os.path.join(HERE, "rssi-fingerprint.json"), encoding="utf-8"))
    except (Exception, SystemExit) as exc:  # a failed helper is UNKNOWN, never a guess
        return {"state": "UNKNOWN", "text": "rssi (Redmi10): UNKNOWN, fingerprint failed (%s)" % type(exc).__name__}
    loo = doc.get("loo") or {}
    loo_txt = "leave-one-out %s/%s, majority %s" % (
        loo.get("correct"), loo.get("n"), loo.get("majority_baseline_accuracy"))
    labels = doc.get("labels") or {}
    same = labels.get("all_equal_dbm")
    n_labels = labels.get("n")
    if (isinstance(same, (int, float)) and not isinstance(same, bool)
            and isinstance(n_labels, int) and n_labels >= 2):
        loo_txt += " (all %d labels %.0f dBm, no room spread)" % (n_labels, same)
    live = doc.get("live") or {}
    eff = live.get("effective_age_s")
    lag = live.get("phone_stamp_lag_s")
    raw = live.get("rssi_age_s")
    age_txt = ""
    if (isinstance(eff, (int, float)) and not isinstance(eff, bool)
            and isinstance(lag, (int, float)) and not isinstance(lag, bool)):
        age_txt = ", measured %s ago (phone stamp %.0f s behind host%s)" % (
            map_tiles._age_text(max(eff, 0.0)), lag,
            ", raw stamp age %s" % map_tiles._age_text(raw) if isinstance(raw, (int, float)) else "")
    if live.get("state") != "fresh":
        return {"state": "UNKNOWN", "text": "rssi (Redmi10): UNKNOWN, %s; %s"
                % (live.get("reason", "no live vector"), loo_txt)}
    est = doc.get("estimate") or {}
    if est.get("room") is None:
        where = "tie between %s" % " and ".join(est.get("tied_rooms") or ["?"])
    else:
        where = "nearest %s" % est["room"]
    return {"state": "fresh", "text": "rssi (Redmi10): %.0f dBm%s, %s at %s dB; %s; not a room claim"
            % (live["dbm"], age_txt, where, est.get("distance_dbm"), loo_txt)}


def _best_hour_prior(hour):
    """(prior, room, note) for the highest learned-or-hand-set hour prior over both rooms.

    Both windows read both rooms: each room's gate is scored in its own window
    (night_gate in 21-05Z, day_gate outside), so neither room's prior is
    consulted outside its adopted window. max() returns the first item on a
    tie, so listing the bedroom first made an equal living-room prior lose
    silently and its note (a learned hour's refusal or value) was discarded.
    A tie is not a bedroom win; the hand-set prior it falls back to is a
    bedroom prior, so keep the bedroom as the room on a tie, but say it is a
    tie and name both rooms' notes.
    """
    candidates = []
    for room_key in ("bedroom", "living_room"):
        prior, prior_note = room_prior(room_key, hour)
        candidates.append((prior, room_key, prior_note))
    top = max(c[0] for c in candidates)
    prior, prior_room, _ = next(c for c in candidates if c[0] == top)
    tied = [(room, note) for value, room, note in candidates if value == top]
    if len(tied) > 1:
        where = "tie at %.2f: %s" % (top, "; ".join(
            "%s %s" % (room, note) for room, note in tied))
    else:
        where = "%s; %s" % (prior_room, tied[0][1])
    return prior, prior_room, where


def add_guesses(rows, activity):
    """Best guess per person: a room, a confidence number and one evidence phrase.

    Sources, combined by taking the highest number for a room:
      - the newest room label, by freshness (medium 0.8, low 0.5);
      - a ghost of the last room label younger than 168 h, decaying by half-life 12 h
        but floored at 0.15 (an older ghost is history: no room, no number);
      - a night prior during the assumed night: the higher of the bedroom and
        living-room hour priors (hand-set 0.4 unless a room's learned gate is adopted),
        applied to Ilya and Rozalia. On an equal prior the bedroom wins (the hand-set
        prior is a bedroom prior) and both rooms' notes are named as a tie.
    Phone presence and camera activity are cited in the phrase only; they never
    raise a number, because the phone is not tied to a room and the camera
    names a room, not a person.
    """
    busiest = [(v["activity"], k, v["last_usable_utc"]) for k, v in activity.items()
               if isinstance(v, dict) and v.get("state") == "current" and v.get("activity") is not None]
    if busiest:
        act, room, when = max(busiest)
        age_s = activity[room].get("age_s")
        if isinstance(age_s, (int, float)):
            age = "less than 1 min in future" if age_s < 0 else "%s old" % map_tiles._age_text(age_s)
        else:
            age = "age unknown"
        cam = "camera busiest room %s at %s (current; newest usable bucket %s; not person-specific)" % (
            room, when, age)
    elif any(isinstance(v, dict) and v.get("state") == "historical" for v in activity.values()):
        cam = "camera room activity historical only, not current"
    else:
        cam = "camera room activity UNKNOWN"
    home, home_note = phone_home()
    night = in_night(NOW.hour)
    for person in PEOPLE:
        r = rows[person]
        base_room, base_conf, base_why = None, 0.0, "no room label ever"
        if r.get("room") is not None:
            base_why = r["why"]
            if map_tiles.ghost_stale(r):
                # A week-old ghost label is history, not a position: it stays in the
                # evidence phrase, and only an independent prior may guess a room.
                pass
            elif r["confidence"] == "medium":
                base_conf, base_room = 0.8, r["room"]
            elif r["confidence"] == "low":
                base_conf, base_room = 0.5, r["room"]
            else:
                base_conf = max(FLOOR, 0.6 * 0.5 ** (r["age_h"] / 12.0))
                base_room = r["room"]
        best_room, best_conf, why = base_room, base_conf, base_why
        if night and person in ("ilya", "rozalia"):
            prior, prior_room, where = _best_hour_prior(NOW.hour)
            if prior > best_conf:
                best_room, best_conf = prior_room, prior
                why = "night prior %02d-%02d UTC (assumed local night, %s; learned camera-motion proxy, not occupancy); last label: %s" % (
                    NIGHT_UTC[0], NIGHT_UTC[1], where, base_why)
        elif not night and person in ("ilya", "rozalia"):
            # Both rooms are read by day too: the bedroom's day hours are learned
            # and gated exactly like the living room's (rooms.bedroom.day_gate),
            # and the living room alone left the higher bedroom prior unused
            # (2026-12-15: 11Z bedroom 0.88 vs living 0.74). Same max and tie note
            # as night; the tie keeps the bedroom, whose hand-set prior is the
            # constant both rooms fall back to.
            prior, prior_room, where = _best_hour_prior(NOW.hour)
            if prior > best_conf:
                best_room, best_conf = prior_room, prior
                why = "day prior %02d UTC (learned camera-motion proxy, not occupancy; %s); last label: %s" % (
                    NOW.hour, where, base_why)
        if person == "ilya":
            why = "%s; %s" % (why, home_note)
        if best_room == "kitchen_stall" and best_conf > BLIND_CAP:
            best_conf = BLIND_CAP
            why += " [blind spot: inference only, cannot see]"
        if best_room is None:
            r["guess"] = {"room": None, "confidence": 0.0,
                          "evidence": "%s; %s" % (why, cam)}
            continue
        r["guess"] = {"room": best_room, "confidence": round(best_conf, 2),
                      "evidence": "%s; %s" % (why, cam)}


def load_floorplan():
    """SITE floorplan.json as (doc, None), or (None, reason). A missing plan is UNKNOWN, never a guessed one."""
    try:
        with open(FLOORPLAN, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        return None, "floorplan.json unreadable (%s)" % type(exc).__name__
    if not isinstance(doc, dict) or not isinstance(doc.get("rooms"), list):
        return None, "floorplan.json has no rooms list"
    return doc, None


def _field(d):
    """(value, provenance) of one floorplan field; absent is (None, 'unknown')."""
    if not isinstance(d, dict):
        return None, "unknown"
    return d.get("value"), d.get("provenance", "unknown")


def plan_rooms(doc):
    """Floorplan rooms in metres with per-field provenance. geo is False when any drawing number is missing."""
    out = []
    for r in doc.get("rooms", []):
        # a room id must be a non-empty string: a list or object id is unhashable and would crash svg()
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not r.get("id"):
            continue
        w, wp = _field(r.get("width_m"))
        d, dp = _field(r.get("depth_m"))
        a, ap = _field(r.get("area_m2"))
        pos = r.get("position_m") if isinstance(r.get("position_m"), dict) else {}
        x, y, pp = pos.get("x"), pos.get("y"), pos.get("provenance", "unknown")
        out.append({"id": r["id"], "label": ROOM_LABEL.get(r["id"], r.get("label") or r["id"]),
                    "x": x, "y": y, "w": w, "d": d, "area": a,
                    "wp": wp, "dp": dp, "ap": ap, "pp": pp,
                    "geo": all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y, w, d))})
    return out


def _tag(prov):
    return "assumed" if prov == "assumed" else str(prov)


def _esc(text):
    return html.escape(str(text), quote=True)


def fingerprint_footer():
    """RSSI footer facts: leave-one-out and the live vector, read from the fingerprint written this render.

    Anything that is not a JSON object (a list, a number, truncated text) is UNKNOWN, never a guess.
    """
    try:
        doc = json.load(open(os.path.join(HERE, "rssi-fingerprint.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return "Leave-one-out: UNKNOWN (rssi-fingerprint.json missing or unreadable)"
    if not isinstance(doc, dict):
        return "Leave-one-out: UNKNOWN (rssi-fingerprint.json is not an object)"
    loo = doc.get("loo") if isinstance(doc.get("loo"), dict) else {}
    live = doc.get("live") if isinstance(doc.get("live"), dict) else {}
    age = live.get("rssi_age_s")
    eff = live.get("effective_age_s")
    lag = live.get("phone_stamp_lag_s")
    raw_txt = map_tiles._age_text(age) if isinstance(age, (int, float)) and not isinstance(age, bool) else "UNKNOWN"
    if (isinstance(eff, (int, float)) and not isinstance(eff, bool)
            and isinstance(lag, (int, float)) and not isinstance(lag, bool)):
        live_txt = ("Live Redmi10 vector measured %s ago (phone stamp %.0f s behind host; "
                    "raw stamp age %s)." % (map_tiles._age_text(max(eff, 0.0)), lag, raw_txt))
    else:
        live_txt = "Live Redmi10 raw stamp age %s (clock correction UNKNOWN)." % raw_txt
    return ("Leave-one-out: %s/%s correct, majority baseline %s; one feature, not a room claim. %s"
            % (loo.get("correct"), loo.get("n"), loo.get("majority_baseline_accuracy"), live_txt))


def rssi_history_footer():
    """Polls in rssi-history.jsonl and the age of the newest one; unreadable is UNKNOWN.

    Each line is one poll across every vantage, so the footer names it a poll log rather
    than one phone's RSSI: the phone line directly above can report a stale Redmi10 row
    while this newest poll is seconds old because the router-station vantage is current.
    Only JSON objects count as polls. Any other line (truncated JSON, a list, a number, a string)
    is skipped and counted in the footer, so one bad line never stops the render.
    """
    try:
        with open(RSSI_HISTORY, encoding="utf-8") as fh:
            lines = [line for line in fh if line.strip()]
    except (OSError, ValueError) as exc:
        return "RSSI poll log (all vantages): UNKNOWN (%s)" % type(exc).__name__
    rows, bad = [], 0
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            bad += 1
    unreadable = ", %d unreadable polls" % bad if bad else ""
    if not rows:
        return "RSSI poll log (all vantages): 0 polls" + unreadable
    at = parse_iso(rows[-1].get("at"))
    age = map_tiles._age_text(max(0.0, (NOW - at).total_seconds())) if at else "UNKNOWN"
    return "RSSI poll log (all vantages): %d polls, newest %s old%s" % (len(rows), age, unreadable)


def rssi_motion_footer():
    """Fresh router-station RSSI/camera correlation; this is not occupancy evidence."""
    try:
        with open(RSSI_MOTION, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return "RSSI/camera correlation: UNKNOWN (router-station report missing or unreadable)"
    if not isinstance(doc, dict) or doc.get("vantage") != "router-station":
        return "RSSI/camera correlation: UNKNOWN (router-station report malformed)"
    generated = parse_iso(doc.get("generated_utc"))
    input_age = doc.get("newest_rssi_age_s")
    if (generated is None or (NOW - generated).total_seconds() < -FUTURE_SLACK_S
            or (NOW - generated).total_seconds() > 2 * 3600
            or not isinstance(input_age, (int, float)) or isinstance(input_age, bool)
            or not math.isfinite(input_age) or input_age < 0 or input_age > 6 * 3600):
        return "RSSI/camera correlation: UNKNOWN (router-station report or newest RSSI is stale)"
    house = doc.get("house")
    if not isinstance(house, dict) or doc.get("state") not in ("SIGNAL", "NO_SIGNAL"):
        return "RSSI/camera correlation: UNKNOWN (router-station verdict unavailable)"
    auc = house.get("auc") if isinstance(house.get("auc"), dict) else {}
    pvals = house.get("p_shift_null") if isinstance(house.get("p_shift_null"), dict) else {}
    strat = house.get("stratified_by_hour") if isinstance(house.get("stratified_by_hour"), dict) else {}
    strat_p = strat.get("p_shift_null") if isinstance(strat.get("p_shift_null"), dict) else {}
    joined, active = house.get("joined"), house.get("active")
    values = (auc.get("rssi_std"), auc.get("level_dev"), pvals.get("rssi_std"),
              strat_p.get("rssi_std"), joined, active, doc.get("phone_motion_unknown_buckets"))
    if any(not isinstance(value, (int, float)) or isinstance(value, bool)
           or not math.isfinite(value) or value < 0
           for value in values):
        return "RSSI/camera correlation: UNKNOWN (router-station summary incomplete)"
    aucs = (auc["rssi_std"], auc["level_dev"])
    p_values = (pvals["rssi_std"], strat_p["rssi_std"])
    counts = (joined, active, doc["phone_motion_unknown_buckets"])
    if (any(value > 1 for value in aucs + p_values)
            or any(not isinstance(value, int) or isinstance(value, bool) for value in counts)
            or active > joined):
        return "RSSI/camera correlation: UNKNOWN (router-station summary malformed)"
    report_age = max(0, (NOW - generated).total_seconds())
    gate_txt = ""
    if doc["state"] == "NO_SIGNAL":
        try:
            failed = rssi_motion.gate_line(house)
        except Exception:  # noqa: BLE001 - explanation only; the verdict line stands without it
            failed = ""
        if failed:
            gate_txt = " (gate failed: %s)" % failed
    return ("RSSI/camera activity correlation (router-station; house-wide correlation only, "
            "not room presence or occupancy): %s%s; "
            "variability AUC %.3f vs level %.3f; day-shift p=%.3f; hour-stratified p=%.3f; "
            "%d buckets (%d active), phone motion UNKNOWN in %d buckets; newest RSSI %s old; "
            "report %s old."
            % (doc["state"], gate_txt, auc["rssi_std"], auc["level_dev"], pvals["rssi_std"],
               strat_p["rssi_std"], joined, active, doc["phone_motion_unknown_buckets"],
               map_tiles._age_text(input_age), map_tiles._age_text(report_age)))


def router_station_footer():
    """Router-station Redmi10 RSSI drift: days covered and dBm/day slope of daily medians.

    Derived numbers only, from router-station-redmi10.jsonl. Missing, unreadable, too
    short or single-day logs are UNKNOWN, never a zero slope. A negative slope means the
    signal weakened (more negative dBm) over the covered days.
    """
    try:
        with open(ROUTER_STATION, encoding="utf-8") as fh:
            lines = [line for line in fh if line.strip()]
    except OSError as exc:
        return "Router-station RSSI: UNKNOWN (%s)" % type(exc).__name__
    by_day = {}
    bad = 0
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            bad += 1
            continue
        ts = row.get("ts") if isinstance(row, dict) else None
        clients = row.get("clients") if isinstance(row, dict) else None
        if (not isinstance(ts, (int, float)) or isinstance(ts, bool)
                or not math.isfinite(ts) or not isinstance(clients, list)):
            bad += 1
            continue
        try:
            day = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc).date().isoformat()
        except (ValueError, OverflowError, OSError):
            bad += 1
            continue
        for c in clients:
            if (isinstance(c, dict) and c.get("name") == "Redmi-10"
                    and isinstance(c.get("dbm"), (int, float)) and not isinstance(c.get("dbm"), bool)):
                by_day.setdefault(day, []).append(float(c["dbm"]))
    days = sorted(by_day)
    if len(days) < 2:
        return "Router-station RSSI: UNKNOWN (only %d day(s) of Redmi-10 rows)" % len(days)
    meds = [statistics.median(by_day[d]) for d in days]
    n = len(days)
    first_day = datetime.date.fromisoformat(days[0])
    xs = [(datetime.date.fromisoformat(day) - first_day).days for day in days]
    xm = sum(xs) / n
    ym = sum(meds) / n
    denom = sum((x - xm) ** 2 for x in xs)
    slope = sum((x - xm) * (y - ym) for x, y in zip(xs, meds)) / denom if denom else 0.0
    unreadable = ", %d unreadable rows" % bad if bad else ""
    calendar_days = (datetime.date.fromisoformat(days[-1]) - first_day).days + 1
    latest_count = len(by_day[days[-1]])
    latest_unit = "sample" if latest_count == 1 else "samples"
    return ("Router RSSI Redmi-10: median %.0f to %.0f dBm; "
            "drift %.2f dBm/day (negative=weaker); %d observed dates/%d calendar days (%s..%s); "
            "latest date %d %s%s"
            % (meds[0], meds[-1], slope, n, calendar_days, days[0], days[-1],
               latest_count, latest_unit, unreadable))


def activity_footer(activity):
    """Camera room activity as one footer line: current, historical (named as not current) or UNKNOWN."""
    parts = []
    for room in ("living_room", "bedroom"):
        act = activity.get(room) or {}
        state = act.get("state", "UNKNOWN")
        name = ROOM_LABEL[room]
        if state == "current":
            dim = ""
            if act.get("dim") is True:
                hist = act.get("dim_history") if isinstance(act.get("dim_history"), dict) else None
                dim = (", dim: motion unmeasurable at this luma; " + hist["short"]
                       if hist and isinstance(hist.get("short"), str)
                       else ", dim: motion unmeasurable at this luma")
            parts.append("%s activity %.3f (%s%s)" % (name, act["activity"], act["last_usable_utc"], dim))
        elif state == "historical":
            cause = act.get("cause") or ""
            gap = " (%s)" % cause if cause else ""
            parts.append("%s historical %.3f (%s), not current%s" % (name, act["activity"], act["last_usable_utc"], gap))
        else:
            parts.append("%s activity UNKNOWN" % name)
    return "Camera activity: " + "; ".join(parts)


def svg(rows, activity, rssi, fp_doc, fp_error):
    """Floorplan picture: rooms from floorplan.json, tokens with uncertainty halos, evidence footer."""
    rooms = plan_rooms(fp_doc) if fp_doc else []
    geo = {r["id"]: r for r in rooms if r["geo"]}
    s, pad = PLAN_SCALE, PLAN_PAD
    plan_w = max([r["x"] + r["w"] for r in geo.values()] or [6])
    plan_h = max([r["y"] + r["d"] for r in geo.values()] or [5])
    def X(m):
        return pad + m * s
    def Y(m):
        return pad + m * s

    colours = {"ilya": "#f2c14e", "rozalia": "#e8788c", "bruno": "#7ec8e3"}
    out = []
    plan_bottom = Y(plan_h)
    footer = []
    # plan rooms, drawn from floorplan.json; assumed geometry is dashed and tagged
    for r in geo.values():
        dash = ' stroke-dasharray="8 5"' if "assumed" in (r["wp"], r["dp"], r["ap"], r["pp"]) else ""
        out.append('<rect x="%g" y="%g" width="%g" height="%g" fill="#2a3140" stroke="#7a8599" '
                   'stroke-width="2"%s/>' % (X(r["x"]), Y(r["y"]), r["w"] * s, r["d"] * s, dash))
        out.append('<text x="%g" y="%g" fill="#c9d1e0">%s  %g m² [%s]</text>' %
                   (X(r["x"]) + 6, Y(r["y"]) + 16, _esc(r["label"]), r["area"] if isinstance(r["area"], (int, float)) else 0,
                    _esc(_tag(r["ap"]))))
        dims_tag = "assumed" if "assumed" in (r["wp"], r["dp"]) else _tag(r["wp"])
        out.append('<text x="%g" y="%g" fill="#7f8aa3" font-size="10">%.1f × %.1f m [%s]</text>' %
                   (X(r["x"]) + 6, Y(r["y"]) + 32, r["w"], r["d"], _esc(dims_tag)))
    if fp_doc is None:
        out.append('<text x="%d" y="%d" fill="#e08a87">NO FLOORPLAN: %s</text>' % (X(0), Y(1), _esc(fp_error)))
    elif not geo:
        out.append('<text x="%d" y="%d" fill="#e08a87">floorplan has no drawable room geometry</text>' % (X(0), Y(1)))
    # blind spot: inferred, living room left part, relative to the living room corner
    lr = geo.get("living_room")
    if lr:
        bx, by, bw, bh = BLIND_SPOT_M
        out.append('<rect x="%g" y="%g" width="%g" height="%g" fill="#000" fill-opacity="0.35" '
                   'stroke="#c0504d" stroke-dasharray="4 3"/>' % (X(lr["x"] + bx), Y(lr["y"] + by), bw * s, bh * s))
        out.append('<text x="%g" y="%g" fill="#e08a87" font-size="10">BLIND SPOT (inferred): camera cannot see</text>' %
                   (X(lr["x"] + bx) + 4, Y(lr["y"] + bh) - 6))
    # tokens: halo radius shows uncertainty; UNKNOWN is hollow
    slot, unplaced = {}, []
    for person in PEOPLE:
        r = rows[person]
        g = r["guess"]
        conf = g["confidence"]
        unknown = r["confidence"] == "UNKNOWN"
        if g["room"] is None or not conf:
            unplaced.append("%s: no position, %s" % (person, r["why"]))
            continue
        room = geo.get(g["room"])
        if room is None:
            unplaced.append("%s: best guess %s is not in floorplan (unplaced)" % (person, ROOM_LABEL[g["room"]]))
            continue
        k = slot.get(room["id"], 0)
        slot[room["id"]] = k + 1
        cx = X(room["x"] + 1.2 + 1.4 * k)
        cy = Y(room["y"] + 2.0)
        halo = 12 + 45 * (1 - conf)
        colour = colours[person]
        out.append('<circle cx="%g" cy="%g" r="%g" fill="%s" fill-opacity="0.12" stroke="%s" '
                   'stroke-opacity="0.5" stroke-dasharray="2 3"/>' % (cx, cy, halo, colour, colour))
        if unknown:
            out.append('<circle cx="%g" cy="%g" r="10" fill="none" stroke="%s" stroke-width="2" '
                       'stroke-dasharray="3 2"/>' % (cx, cy, colour))
        else:
            out.append('<circle cx="%g" cy="%g" r="10" fill="%s" fill-opacity="0.85"/>' % (cx, cy, colour))
        # labels stack under the room name, so neighbouring halos cannot hide them
        src = map_tiles.guess_source(g.get("evidence")) if unknown else None
        suffix = " UNKNOWN" if unknown else ""
        if src:
            suffix += " (%s)" % src
        out.append('<text x="%g" y="%g" fill="%s" font-size="10">%s best guess %s %.2f%s</text>' %
                   (X(room["x"]) + 6, Y(room["y"]) + 50 + 14 * k, colour, person, ROOM_LABEL[room["id"]],
                    conf, suffix))
    # footer: what the picture says and what it does not
    ly = plan_bottom + 30
    lines = ["Rendered %s (this picture is as of that time; an old time means the map has not refreshed)."
             % NOW.strftime("%Y-%m-%dT%H:%M:%SZ")]
    if fp_doc:
        total = fp_doc.get("total_area_m2") if isinstance(fp_doc.get("total_area_m2"), dict) else {}
        lines.append("Plan: schematic, from floorplan.json (written %s). Total %s m2 [%s]. "
                     "Tagged assumed = placeholder, not measured."
                     % (fp_doc.get("written_utc", "?"), total.get("value", "UNKNOWN"), _tag(total.get("provenance", "unknown"))))
    else:
        lines.append("Plan: UNKNOWN, %s; no rooms drawn." % fp_error)
    for person in PEOPLE:
        r = rows[person]
        place = ROOM_LABEL[r["room"]] if r["room"] else "UNKNOWN"
        if map_tiles.ghost_stale(r) and r["room"]:
            lines.append("%s: UNKNOWN, last label %s, marker confidence %s (%s)"
                         % (person, place, r["confidence"], r["why"]))
        else:
            lines.append("%s: %s, marker confidence %s (%s)" % (person, place, r["confidence"], r["why"]))
    lines.append(rssi["text"])
    lines.append(activity_footer(activity))
    lines.append(rssi_history_footer())
    lines.append(router_station_footer())
    lines.append(rssi_motion_footer())
    lines.append(fingerprint_footer())
    lines.append("Camera coverage: not drawn; floorplan has no camera pose (cam_livingroom in living room, "
                 "cam_bedroom in bedroom).")
    lines.append("Blind spot: living room left 2.2 m, inferred (Ilya 11 Nov); kitchen stall room not stated in floorplan.")
    lines.extend(unplaced)
    wrapped = []
    for line in lines:
        parts = textwrap.wrap(line, 118) or [""]
        wrapped.append(parts[0])
        wrapped.extend("    " + part for part in parts[1:])
    lines = wrapped
    width = int(max(plan_w * s, 860) + 2 * pad)
    height = int(ly + 4 + len(lines) * 18 + pad)
    head = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" font-family="monospace" font-size="12">'
            % (width, height), '<rect width="100%" height="100%" fill="#1b1d24"/>']
    out = head + out
    out.append('<text x="%d" y="%g" fill="#c9d1e0">Ilya / Rozalia / Bruno: best guess; source beside each prior guess. Halo radius = uncertainty; hollow = UNKNOWN.</text>'
               % (pad, ly - 16))
    for i, line in enumerate(lines):
        colour = colours.get(line.split(":", 1)[0], "#c9d1e0")
        out.append('<text x="%d" y="%g" fill="%s">%s</text>' % (pad, ly + 4 + 18 * i, colour, _esc(line)))
    out.append("</svg>")
    return "\n".join(out) + "\n"


def write_png(svg_path, png_path):
    """PNG beside the SVG via cairosvg. A missing tool or a failed conversion is UNKNOWN, and any old PNG is removed."""
    try:
        import cairosvg
    except ImportError:
        cairosvg = None
    if cairosvg is None:
        _drop(png_path)
        return {"state": "UNKNOWN", "reason": "cairosvg not importable from this python"}
    try:
        cairosvg.svg2png(url=svg_path, write_to=png_path)
    except Exception as exc:  # any conversion failure is UNKNOWN, not a stale picture
        _drop(png_path)
        return {"state": "UNKNOWN", "reason": "cairosvg failed (%s)" % type(exc).__name__}
    return {"state": "ok", "path": png_path}


def _drop(path):
    try:
        os.remove(path)
    except OSError:
        pass


def tile_text(state, fp_doc, fp_error):
    """The text twin: the same tile frame the terminal view draws (no colour)."""
    phone, stability = map_tiles.phone_and_history(
        os.path.join(HH, "phones.jsonl"), NOW, os.path.join(SITE, "discovery", "latest.json"))
    phone = map_tiles.attach_network_clause(SITE, phone, NOW.timestamp())
    model = map_tiles.build_model(fp_doc, fp_error, state, None, phone, NOW, stability)
    motion = map_tiles.rssi_motion_status_line(SITE, NOW)
    conf_at = next((i for i, s in enumerate(model["status"]) if s.startswith("map confidence")), None)
    if conf_at is None:
        model["status"].append(motion)
    else:
        model["status"].insert(conf_at, motion)
    model["status"].extend(map_tiles.derived_status_lines(SITE, state, NOW, phone_history=model.get("phone_history")))
    return map_tiles.frame(model, NOW, color=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Render the apartment map for one site.")
    parser.add_argument("--site", required=True, help="site root directory")
    args = parser.parse_args(argv)
    if not os.path.isdir(args.site):
        print("site does not exist: %s" % args.site, file=sys.stderr)
        return 2
    configure(args.site)
    any_, room = newest_labels()
    rows = markers(any_, room)
    activity = room_activity()
    rooms_only = {k: v for k, v in activity.items() if not k.startswith("_")}
    add_guesses(rows, rooms_only)
    rssi = rssi_evidence()
    fp_doc, fp_error = load_floorplan()
    os.makedirs(HERE, exist_ok=True)
    svg_path = os.path.join(HERE, "apartment-map.svg")
    png_path = os.path.join(HERE, "apartment-map.png")
    with open(svg_path, "w", encoding="utf-8") as fh:
        fh.write(svg(rows, rooms_only, rssi, fp_doc, fp_error))
    png = write_png(svg_path, png_path)
    state = {"generated_utc": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "markers": rows,
             "room_activity": activity, "rssi": rssi,
             "floorplan": {"state": "ok" if fp_doc else "UNKNOWN", "reason": fp_error},
             "png": png}
    with open(os.path.join(HERE, "apartment-map.txt"), "w", encoding="utf-8") as fh:
        fh.write(tile_text(state, fp_doc, fp_error))
    with open(os.path.join(HERE, "map-state.json"), "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=1, ensure_ascii=False)
    print(json.dumps({p: {"room": rows[p]["room"], "confidence": rows[p]["confidence"]} for p in PEOPLE}))
    print(svg_path)
    print(png.get("path") if png.get("state") == "ok" else "png %s: %s" % (png.get("state"), png.get("reason")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

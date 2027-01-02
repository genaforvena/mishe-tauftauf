#!/usr/bin/env python3
"""Terminal tile map of the apartment: one model for the viewer and the text twin.

Read-only and dependency-free. The inputs are the derived files under
SITE/senses/map: floorplan.json (rooms, doors, anchors, tile_m) and
map-state.json (the markers and best guesses). The phone row comes from the
collector file SITE/spatial/work/household/phones.jsonl, read only for its age.
The latest bedroom camera attempt comes from a bounded tail of the derived
SITE/spatial/work/household/signatures.jsonl status log; frame grids are not used.

Drawing rules (Ilya's honesty rules, 2026-11-13):
  - Geometry that is assumed is drawn dashed and dim; nothing solid is drawn
    from nothing. A room with no drawn size is not drawn at all.
  - A door whose position is UNKNOWN is a '?' tile at the wall, never a solid gap.
  - Furniture and anchors have no position yet; their glyph is a dim placeholder
    inside the room and the legend says so.
  - A person is a bright letter only from a fresh measured label. A best guess
    with a confidence number is a normal letter with the number in the legend.
    An UNKNOWN person is a dim '?' in the last known room, with the age.
  - A missing or stale file is UNKNOWN text, never a guessed layout.

Usage:
  map_tiles.py [--once] [--plain]  (see tools/map_view.py)
"""
import datetime
import json
import math
import os
import re
import socket
import subprocess
import statistics
import sys
import textwrap
import time


TILE_M = 0.5          # the floorplan tile size; one tile is two characters wide, one row high
CHAR_PER_TILE = 2
MAX_WIDTH = 100       # panes are 192 columns; the map never exceeds this
STALE_MAP_S = 30 * 60
ACTIVITY_FRESH_S = 1800   # bar scale only; the verdict comes from map_render's room_activity state
ACTIVITY_BUCKET_S = 900   # mirrors household_activity.BUCKET: bucket coverage window width
MIN_MEASURABLE_PAIRS = 3  # mirrors map_render.MIN_MEASURABLE_PAIRS: a bucket emits a median only at this many pairs
DIM_LUMA = 20.0   # mirrors map_render.DIM_LUMA: below this mean luma motion is unmeasurable (sensor floor)
DARK_LUMA = 4.0   # mirrors map_priors.DARK_LUMA / household_collector.BLIND_DARK_LUMA: no usable ok frame exists under it

ASSUMED_NIGHT_UTC = (21, 5)   # mirrors map_render.NIGHT_UTC; a published mismatch fails the check closed
NIGHT_CURVE_MAX_AGE_S = 1800  # the daylight and activity duties renew their curves about every 10 min
NIGHT_MIN_SAMPLES = 30        # hours with fewer samples do not carry a median luma
NIGHT_MIN_QUIET_ROWS = 30    # same minimum as NIGHT_MIN_SAMPLES: fewer above-dim rows do not carry a median
NIGHT_TIE_SHARE = 1.15       # hours within 15% of the crowned minimum are named as a near-tie
PHONE_FRESH_S = 900   # the household_phones limit (Redmi10 stream)
PHONE_HISTORY_WINDOW_S = 7 * 24 * 3600   # the trailing window for the reliability line
PHONE_OUTAGE_LONG_S = 3600   # an outage run longer than an hour is worth naming
CAMERA_ATTEMPT_FRESH_S = 900  # the bedroom capture duty's max_age
UNREACHABLE_STREAK_NAMED_S = 1800  # half an hour of failed attempts: past that the attempt age hides the unseen span
CAMERA_ATTEMPT_TAIL_BYTES = 262144  # ~20 h at the measured ~12.4 KB/h signature intake; blind-run and failure-streak ages past this read as lower bounds, never shrunk
# How usual a dark frame is: the share of this room's retained frames at the same UTC hour below a
# luma floor, read from a bounded tail of the same store. Measured 2026-12-18 (42 days): near-black
# bedroom frames are 5% of 21Z and 12% of 00Z, on 3 of 33 and 2 of 16 dates, and the living room never
# goes under DARK_LUMA, so a dark bedroom frame at night is the room, not a broken camera.
LUMA_HISTORY_TAIL_BYTES = 24_000_000  # ~42 days of frames today; bounded so a render stays cheap
LUMA_HISTORY_MIN_FRAMES = 20  # fewer frames than this in the hour: no share is claimed
DARK_HISTORY_MIN_DATES = 10   # near-black arrives in runs on a few nights; fewer dates is no basis
# The living-room audio hint is a sensor the map otherwise says nothing about.
AUDIO_FRESH_S = 150        # the listener duty's max_age: an older row is not an observation
AUDIO_CADENCE_MIN_AGE_S = 60  # below this an age is ordinary jitter; above, name the measured row spacing
AUDIO_TAIL_BYTES = 200000  # bounded tail of the append-only log, about 70 min at 7 s/hop
AUDIO_HINT_WINDOW_S = 7 * 24 * 3600  # trailing window for the speech-rhythm hint count
AUDIO_HINT_SCAN_BYTES = 40_000_000  # backward scan cap for the 7d hint count; the log grows ~2.5 MB/day
AUDIO_UNHEARD_WINDOW_S = 24 * 3600  # how far back the listener's blind time is totalled
AUDIO_UNHEARD_GAP_S = 60            # steady state is one audio row every ~7 s
AUDIO_UNHEARD_NOTABLE_GAP_S = 120   # shorter gaps are slow-cycle or pause jitter, not a blind outage
# The renderer only uses a learned hour with this many held-out hours from this many
# independent dates; mirrors map_render so the status line measures the same gates.
LEARNED_PRIOR_MIN_HELDOUT = 20
LEARNED_PRIOR_MIN_HELDOUT_DAYS = 20
LEARNED_PRIOR_MAX_AGE_S = 48 * 3600  # mirrors map_render.PRIOR_STALE_HOURS
# Mirror of map_render.NIGHT_UTC: each room's night_gate is scored inside this
# window and its day_gate outside it. Kept local so this file never imports the renderer.
NIGHT_WINDOW = (21, 5)
NIGHT_BEDROOM_PRIOR = 0.4  # mirrors map_render.NIGHT_BEDROOM, the hand-set night fallback
CAMERA_SUPPLY_WINDOW_S = 7 * 24 * 3600  # trailing window: a week is the span the bias line already reads
CAMERA_SUPPLY_MIN_HOURS = 24  # fewer retained hours than a day is too thin to call a standing gap
CAMERA_SUPPLY_RECENT_WINDOW_S = 24 * 3600
CAMERA_SUPPLY_RECENT_MIN_HOURS = 12  # at least half a day of rows before showing a 24h share
CAMERA_SUPPLY_GAP_PCT = 50    # a room that delivered fewer than half its expected captures is named
CAMERA_SUPPLY_NIGHT = (22, 9)  # the band split; not the map's night prior window (21-05Z)
CAMERA_SUPPLY_DAY_GAP_PCT = 75  # a day-band share below this is named even though the night band is worse
CAMERA_SUPPLY_TAIL_BYTES = 512 * 1024  # a week of rows is ~112 KiB; four times that, never the whole store
AUDIO_SPEECH = frozenset(("HINT", "NO_HINT"))  # NO_HINT = speech heard, no hint word

GHOST_BELOW = 0.3     # a guess under this number is shown as a ghost, not a letter
GHOST_STALE_LABEL_H = 168  # mirrors household_view.BRUNO_STALE_LABEL_H: a week-old ghost label no longer places a person
PEOPLE = ["ilya", "rozalia", "bruno"]
NAMES = {"ilya": "Ilya", "rozalia": "Rozalia", "bruno": "Bruno"}
LETTER = {"ilya": "I", "rozalia": "R", "bruno": "B"}
BLIND_SPOT_M = 2.2    # living-room left part the camera cannot see (assumed width, not measured)

# furniture given by label: glyph and room. Positions are placeholders (floorplan has none).
FURNITURE = [
    ("couch", "C", "living_room", (-3, 1), "living_room_couch"),
    ("beanbag", "o", "living_room", (-3, -2), "living_room_beanbag"),
    ("mac_desk", "D", "bedroom", (1, 1), "bedroom_at_mac"),
    ("bed", "T", "bedroom", (-2, -2), "bedroom_bed"),
]
ROOM_NAME = {"living_room": "living room", "bedroom": "bedroom"}
# Rooms the renderer knows but the floorplan does not draw. Kept separate from
# ROOM_NAME so changing an undrawn-room label cannot alter drawn-room lines.
UNDRAWN_ROOM_NAME = {"kitchen_stall": "kitchen stall"}

SGR = {
    "wall": "37", "dashed": "2;37", "floor": "2;90", "label": "36", "hatch": "2;31",
    "furniture": "2;33", "door": "1;33", "fresh": "1;92", "guess": "33", "ghost": "2;90",
    "window": "2;36", "legend": "0",
}
CHARS = {
    "uni": {"h": "─", "v": "│", "dh": "┄", "dv": "┆", "tl": "┌", "tr": "┐", "bl": "└",
            "br": "┘", "t": "┬", "b": "┴", "l": "├", "r": "┤", "x": "┼", "floor": "·",
            "hatch": "╱", "door": "?", "blank": " "},
    "plain": {"h": "-", "v": "|", "dh": ":", "dv": ":", "tl": "+", "tr": "+", "bl": "+",
              "br": "+", "t": "+", "b": "+", "l": "+", "r": "+", "x": "+", "floor": ".",
              "hatch": "/", "door": "?", "blank": " "},
}


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def ghost_stale(marker):
    """True when an UNKNOWN marker's last label is too old to place a person.

    A ghost is history once its label is older than GHOST_STALE_LABEL_H: the
    map and legend still name the last label and its age, but draw no token in
    that room and let no guess inherit the position from it. Matches the
    household window's BRUNO rule (household_view.BRUNO_STALE_LABEL_H).
    """
    if not isinstance(marker, dict) or marker.get("confidence") != "UNKNOWN":
        return False
    age = marker.get("age_h")
    return _num(age) and age >= GHOST_STALE_LABEL_H


_LEARNED_HOUR_RE = re.compile(r"learned prior \d+\.\d+ \(n=\d+")


def _prior_kind(evidence):
    """Which prior supplied a guess's weight, as witnessed by the renderer's evidence.

    room_prior names the weight it returned first ("hand-set prior 0.4", "room level
    prior 0.52", "learned prior 0.57 (n=29, ...)") and appends the gate's refusal
    reason in parentheses. A refusal reason cites learned numbers even when the
    weight kept is the room level ("room level prior 0.52 (learned prior 0.2448
    beats hand-set pooled, but ...)"), so searching the whole evidence for
    "learned prior" misread a refused gate as an adopted hour in use (live
    2026-12-24 07:17Z: living-room day gate refused on date clustering, room level
    0.52 used, legend read "learned hour prior: living room 52%"). Witness the
    weight by its own phrase: only an adopted hour cell reads "learned prior <p>
    (n=<n>", while "learned priors stale" is a hand-set reason. In a tie both
    rooms' notes are listed, bedroom first, and the renderer picks the first
    listed room on a tie, so the second room's note must not decide the kind.

    Returns "learned-hour", "room-level", "hand-set" or None.
    """
    if not isinstance(evidence, str):
        return None
    seg = evidence
    tie = seg.find("tie at ")
    if tie != -1:
        other = seg.find("; living_room ", tie + len("tie at "))
        if other != -1:
            seg = seg[:other]
    if "hand-set prior" in seg:
        return "hand-set"
    if "room level prior" in seg:
        return "room-level"
    if ("learned camera-motion proxy, not occupancy" in seg
            and _LEARNED_HOUR_RE.search(seg)):
        return "learned-hour"
    return None


def guess_source(evidence):
    """Short, person-facing provenance for a guess's evidence phrase, or None.

    Mirrors the witnesses _person_line reads off the renderer's guess evidence:
    a learned hour prior is a camera-motion proxy, not occupancy; a refused
    gate keeps the measured room level; a hand-set prior is unvalidated. A
    surface with room for the source but not the full legend sentence (the SVG
    token) uses this; unknown or malformed evidence returns None rather than a
    claimed source.
    """
    if not isinstance(evidence, str):
        return None
    kind = _prior_kind(evidence)
    if kind == "learned-hour":
        return "learned hour prior, not occupancy"
    if kind == "hand-set":
        return "hand-set prior, unvalidated"
    if kind == "room-level":
        return "room activity rate"
    if evidence.startswith("ghost:"):
        return "aged last label"
    return None


def _near_black_ok(row):
    """True when an ok bedroom row carries no usable image: flagged dark_flat, or mean luma under DARK_LUMA.

    dark_flat needs luma < DARK_LUMA AND stdev < 3, so a dawn frame at luma 2.3 with
    stdev 3.06 flips the flag off while the room is still unreadable (live 2026-12-13
    06:19Z). The map's own DARK_LUMA reading already says no usable ok frame exists
    under 4; every "usable image" reader must apply it, or the attempt line says
    5 min while the core camera line says 9 h for the same frame.
    """
    if row.get("dark_flat") is True:
        return True
    luma = row.get("mean_luma")
    return _num(luma) and math.isfinite(float(luma)) and luma < DARK_LUMA


def _tiles(m):
    return int(round(m / TILE_M))


def _room_geometry(room):
    """(x0, y0, x1, y1) in tiles from a floorplan room, or None when the drawing is UNKNOWN."""
    pos = room.get("position_m") if isinstance(room.get("position_m"), dict) else {}
    w = (room.get("width_m") or {}).get("value") if isinstance(room.get("width_m"), dict) else None
    d = (room.get("depth_m") or {}).get("value") if isinstance(room.get("depth_m"), dict) else None
    x, y = pos.get("x"), pos.get("y")
    if not all(_num(v) for v in (x, y, w, d)):
        return None
    x0, y0 = _tiles(x), _tiles(y)
    return x0, y0, x0 + _tiles(w), y0 + _tiles(d)


def _assumed(room):
    prov = [(room.get(k) or {}).get("provenance") for k in ("width_m", "depth_m", "position_m")
            if isinstance(room.get(k), dict)]
    return "measured" not in prov


def read_phone_row(path):
    """Newest phones.jsonl row as {'age_s': seconds now, 'status': ...}, or None."""
    try:
        with open(path, encoding="utf-8") as fh:
            last = None
            for line in fh:
                if line.strip():
                    last = line
        row = json.loads(last)
        r = row["redmi10"]
        note3_app = None
        note3_sample_age_s = None
        note3_sample_status = None
        note3_sample_reason = None
        note3 = row.get("note3")
        if isinstance(note3, dict):
            if isinstance(note3.get("body_app"), dict):
                note3_app = note3["body_app"]
            if _num(note3.get("age_s")):
                note3_sample_age_s = note3["age_s"]
            if isinstance(note3.get("status"), str):
                note3_sample_status = note3["status"]
            if isinstance(note3.get("reason"), str):
                note3_sample_reason = note3["reason"]
        phone = {"age_s": r.get("age_s"), "status": r.get("status"),
                 "collector_t": row.get("t"), "note3_body_app": note3_app,
                 "note3_sample_age_s": note3_sample_age_s,
                 "note3_sample_status": note3_sample_status,
                 "note3_sample_reason": note3_sample_reason,
                 "phone_stamp_lag_s": r.get("phone_stamp_lag_s")}
        # Also fetch acceleration status from the stream log
        try:
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            os.pardir, "src"))
            from mishe_tauftauf.redmi10_accel import read_redmi10_accel_coverage
            accel = read_redmi10_accel_coverage(now=time.time())
            phone["accel_state"] = accel.get("state")
            phone["accel_sample"] = accel.get("sample", "")
        except Exception:
            phone["accel_state"] = "unknown"
            phone["accel_sample"] = "accel reader failed"
        return phone
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None

PEER_DELIVERY_OBS = "sense.body.redmi10.peer-delivery"


def read_peer_delivery(path):
    """The latest discovery observation for the Redmi10 peer-delivery sense, or None.

    The producer writes latest.json as one JSON document whose observations are
    a list; older snapshots and the archives are one observation per line. Both
    are read, and the last matching row wins, so a newer unrelated observation
    never hides it. Missing, malformed or non-object rows are skipped; no match
    is None (UNKNOWN).
    """
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    found = None
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if isinstance(doc, dict) and isinstance(doc.get("observations"), list):
        rows = doc["observations"]
    else:
        rows = []
        for line in text.splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    for row in rows:
        if isinstance(row, dict) and row.get("id") == PEER_DELIVERY_OBS:
            found = row
    return found


def peer_delivery_clause(obs):
    """What the peer-delivery reading says about the silent phone, as one clause.

    The phone's row age cannot tell a phone that is off from one that is on
    but not sending. The peer-delivery sense crosses the tailnet peer's
    control-plane presence with the delivery cursor and names that apart:
    peer-absent, delivering or present-not-sending. This clause only repeats
    that verdict with its age; an unknown or unreadable reading is no clause,
    and the clause never claims reachability the sense does not establish.
    """
    if not isinstance(obs, dict) or obs.get("state") != "verified":
        return ""
    verdict = obs.get("verdict")
    age = obs.get("delivery_age_seconds")
    if not isinstance(verdict, str) or not _num(age):
        return ""
    peer = "online" if obs.get("peer_online") is True else (
        "offline" if obs.get("peer_online") is False else "state UNKNOWN")
    if verdict == "present-not-sending":
        return ("; peer %s, no delivery for %s: present but not sending "
                "(broken path and silent app both fit)" % (peer, _gap_text(age)))
    if verdict == "peer-absent":
        return "; peer offline: off tailnet or unreachable"
    if verdict == "delivering":
        return "; peer %s and delivering (%s ago)" % (peer, _gap_text(age))
    return ""


def spool_overflow_clause(obs):
    """The phone's own dropped-rows record as one clause, or "" when absent.

    ``spool overflow dropped=N policy=oldest`` is the app's record that its
    bounded buffer filled and it discarded the oldest N observations. It is the
    only phone-side loss evidence: the host can only count loss after
    numbering, and a frozen cursor never shows the rows that were never sent.
    The record is from one moment, not a rate, so the clause names when it was
    collected and never says the loss is still growing. It also does not say
    the overflow caused the silence: a filled spool and a frozen cursor are
    separate observations. Malformed or absent evidence is no clause.
    """
    if not isinstance(obs, dict) or obs.get("state") != "verified":
        return ""
    record = obs.get("spool_overflow")
    if not isinstance(record, dict):
        return ""
    dropped = record.get("dropped_rows")
    collected = record.get("collected_epoch_s")
    if not _num(dropped) or dropped <= 0 or not _num(collected):
        return ""
    when = datetime.datetime.fromtimestamp(
        collected, datetime.timezone.utc).strftime("%m-%d %H:%MZ")
    return ("; spool lost %d rows %s (oldest-first; not the cause)" % (dropped, when))


def read_phone_history(path):
    """All collector rows, newest last, or None when missing or malformed."""
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
    except (OSError, ValueError):
        return None
    if not rows or not all(isinstance(r, dict) for r in rows):
        return None
    return rows


def phone_stability(rows, now, window_s=None):
    """(drop onsets, fresh rows, total rows) for redmi10 over the trailing window.

    A drop onset is an ok row followed by unknown or stale; the fresh fraction
    is ok rows over all rows in the window. These are the collector's rows, not
    the phone's body log, so this is a different population from delivery-gaps.
    Missing, malformed or empty history is None (UNKNOWN), never a zero.
    """
    if not rows:
        return None
    window_s = PHONE_HISTORY_WINDOW_S if window_s is None else window_s
    now_s = now.timestamp() if hasattr(now, "timestamp") else now
    window = [r for r in rows
              if isinstance(r.get("t"), (int, float)) and r["t"] >= now_s - window_s]
    if not window:
        return None
    statuses = [(r.get("redmi10") or {}).get("status") for r in window]
    if any(not isinstance(s, str) for s in statuses):
        return None
    drops = sum(1 for prev, cur in zip(statuses, statuses[1:])
                if prev == "ok" and cur in ("unknown", "stale"))
    fresh = sum(1 for s in statuses if s == "ok")
    return drops, fresh, len(statuses)

def phone_and_history(path, now, peer_path=None):
    """(newest phone row, 7d stability) from one collector file; both fail closed.

    ``peer_path`` is the discovery file holding the peer-delivery reading; when
    it is given the newest phone row carries that reading under
    ``peer_delivery``, so the status line can say whether a silent phone is
    reachable. A missing reading leaves the key absent, never a guess.
    """
    rows = read_phone_history(path)
    phone = read_phone_row(path)
    if peer_path is not None:
        peer = read_peer_delivery(peer_path)
        if phone is not None and peer is not None:
            phone["peer_delivery"] = peer
    if rows is None:
        return phone, None
    return phone, phone_stability(rows, now)


def phone_outage_runs(rows, now, window_s=None):
    """Non-ok Redmi10 collector runs in the trailing window, in time order.

    A run spans its first to its last non-ok row; the interval between rows is
    not measured, so its span is a lower bound. These are the collector's own
    statuses, not the phone's body log. Missing, malformed or empty history is
    None (UNKNOWN), never an invented zero outage.

    A run whose first non-ok row is the window's oldest row is marked
    ``open_at_start``: its onset predates the window, so the reliability line's
    drop count (an ok-to-non-ok transition inside the window) cannot see it.
    Counting only that run, without saying so, would make the two phone counts
    disagree with no reader-visible reason.
    """
    if not rows:
        return None
    window_s = PHONE_HISTORY_WINDOW_S if window_s is None else window_s
    now_s = now.timestamp() if hasattr(now, "timestamp") else now
    window = [r for r in rows
              if isinstance(r.get("t"), (int, float)) and not isinstance(r["t"], bool)
              and now_s - window_s <= r["t"] <= now_s]
    if not window:
        return None
    statuses = [(r.get("redmi10") or {}).get("status") for r in window]
    if any(not isinstance(s, str) for s in statuses):
        return None
    runs = []
    cur = None
    last_ok = None
    for row, status in zip(window, statuses):
        if status != "ok":
            if cur is None:
                cur = {"start": row["t"], "end": row["t"], "n": 1,
                       "ongoing": False, "last_ok": last_ok,
                       "open_at_start": row is window[0]}
            else:
                cur["end"] = row["t"]
                cur["n"] += 1
        else:
            last_ok = row["t"]
            if cur is not None:
                runs.append(cur)
                cur = None
    if cur is not None:
        cur["ongoing"] = True
        runs.append(cur)
    return runs

def _gap_text(seconds):
    """Silence duration in map status wording; same bands as the senses window.

    Seconds under two minutes, as ``_age_text`` says them: ``%.0f min`` rendered a
    30 s gap as "0 min", which reads as no gap against "no delivery for 0 min" or
    "current silence at least 0 min" (2026-12-13).
    """
    if seconds < 120:
        return "%d s" % seconds
    if seconds < 7200:
        return "%.0f min" % (seconds / 60)
    if seconds < 48 * 3600:
        return "%.1fh" % (seconds / 3600)
    return "%.1fd" % (seconds / 86400)

def host_uptime_clause(now, gaps, uptime_s=None):
    """Name a host reboot when it explains a camera gap; None when it does not.

    A camera age measures time since the last usable frame, but a host that was
    off produced no frame for reasons no room or camera fix can address. Live
    2026-12-14 02:30Z: the host had rebooted at 02:13Z after 4h37 down while the
    map read ``bedroom 5 h``, which points a reader at the bedroom camera. The
    clause appears only when the uptime is shorter than one of the given gaps,
    so an ordinary long-running host adds no row. ``uptime_s`` defaults to the
    live procfs reading; an unreadable uptime returns None, never a guess.
    """
    if uptime_s is None:
        try:
            with open("/proc/uptime", encoding="utf-8") as fh:
                uptime_s = float(fh.read().split()[0])
        except (OSError, ValueError, IndexError):
            return None
    if not _num(uptime_s) or uptime_s < 0:
        return None
    longest = max((g for g in gaps if _num(g)), default=None)
    if longest is None or uptime_s >= longest:
        return None
    booted = datetime.datetime.fromtimestamp(now.timestamp() - uptime_s, datetime.timezone.utc)
    return ("host rebooted %s ago (%sZ): longer camera ages include downtime, not only camera loss"
            % (_gap_text(uptime_s), booted.strftime("%H:%M")))

RSSI_FRESH_S = {"redmi10": 60, "router-station": 450, "note3": 180}  # each vantage's own staleness bound, as its reader applies it (tools/rssi_table.py)
RSSI_ROUTER_POLL_S = 338  # measured median row gap of the router's RSSI polls (5.6 min, 511 rows to 2026-12-22); a cadence, not a bound
RSSI_COVERAGE_WINDOW_S = 3600  # trailing hour for the time-weighted fresh-coverage share

def _fresh_coverage(sources, bound_s, now_s, window_s=RSSI_COVERAGE_WINDOW_S):
    """Fraction of the trailing window covered by [source, source+bound) intervals.

    Duplicate polls of one source collapse (callers pass a set). Sources just
    before the window still cover its head. None when no source reaches it.
    """
    start = now_s - window_s
    covered = 0.0
    cur_start = cur_end = None
    for src in sorted(sources):
        lo = max(src, start)
        hi = min(src + bound_s, now_s)
        if hi <= lo:
            continue
        if cur_start is None:
            cur_start, cur_end = lo, hi
        elif lo <= cur_end:
            cur_end = max(cur_end, hi)
        else:
            covered += cur_end - cur_start
            cur_start, cur_end = lo, hi
    if cur_start is not None:
        covered += cur_end - cur_start
    if covered <= 0:
        return None
    return covered / window_s


def _longest_hole(sources, bound_s, now_s, window_s=RSSI_COVERAGE_WINDOW_S):
    """Longest uncovered run between polls in the trailing window, as (seconds, end_s).

    The same merged [source, source+bound) intervals as _fresh_coverage, read as
    the gaps between them. None when nothing is uncovered, no source reaches
    the window, or the only uncovered runs are at the window's edges (an empty
    or thin history is not an outage: there is no poll stream to measure a gap
    in).
    """
    start = now_s - window_s
    spans = []
    for src in sorted(sources):
        lo = max(src, start)
        hi = min(src + bound_s, now_s)
        if hi <= lo:
            continue
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], hi)
        else:
            spans.append([lo, hi])
    if not spans:
        return None
    hole, hole_end = 0.0, None
    for (_, prev_hi), (lo, _) in zip(spans, spans[1:]):
        if lo - prev_hi > hole:
            hole, hole_end = lo - prev_hi, lo
    # The edges are excluded: a window that starts mid-gap or a newest poll
    # already past its bound says the stream is thin here, not that it went
    # silent between polls. The interior gap is the outage shape.
    return (hole, hole_end) if hole > 0 else None


def vantage_freshness_clause(site, now, window_s=None):
    """Name which RSSI vantage is stale, from rssi-history.jsonl; fail closed.

    A flat phone UNKNOWN is usually one vantage, not the whole phone: over the
    trailing window the redmi10 vantage goes stale in multi-day runs while the
    router-station vantage stays fresh. Naming the stale vantage lets a reader
    see the surviving evidence instead of a flat UNKNOWN. Derived-only; no new
    sensor reads. Missing or malformed history is UNKNOWN, never silence.

    Each share carries the bound it was counted against: the phone row's own
    bound is RSSI_FRESH_S["redmi10"], and the router-station row is polled about
    every RSSI_ROUTER_POLL_S seconds, so it is judged by the router bound, not the phone's.
    That bound is under two polls, so a healthy router poll is often already over
    it: the fresh share alone mostly measures that race. Each share therefore also
    carries the median age of its numeric rows, so the typical age is read beside
    the share.

    The share is counted from the age each row recorded when it was written, so
    it says how many polls were fresh at poll time. Beside it, a time-weighted
    share says for what fraction of the last hour the vantage had a source
    younger than its bound: each numeric row contributes the interval
    [source time, source time + bound), where the source time is the row time
    minus its recorded age; duplicate polls of one source collapse. A read-time
    row-count share over the 7-day window would read ~0 even for a healthy
    vantage (a 330 s bound against 7 days of rows), hiding a genuine lull; the
    hourly coverage separates the poll race from a lull.
    """
    prefix = "rssi vantages"
    path = os.path.join(site, "senses", "map", "rssi-history.jsonl")
    try:
        with open(path, encoding="utf-8") as fh:
            rows = []
            for line in fh:
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):        # a bare list or number is malformed, not a row
                    raise ValueError("history row is not an object")
                rows.append(row)
    except (OSError, ValueError):
        return prefix + " UNKNOWN (rssi-history unreadable)"
    window_s = PHONE_HISTORY_WINDOW_S if window_s is None else window_s
    now_s = now.timestamp() if hasattr(now, "timestamp") else now
    per_vantage = {}
    sources = {}
    all_sources = {}
    missing = {}
    latest = {}
    latest_aged = {}
    hour = RSSI_COVERAGE_WINDOW_S
    for r in rows:
        t = r.get("at")
        if not isinstance(t, str):
            continue
        try:
            ts = datetime.datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if now_s - window_s <= ts <= now_s:
            for vt in r.get("vantages") or []:
                v = vt.get("vantage")
                age = vt.get("rssi_age_s")
                if v not in ("redmi10", "router-station", "note3"):
                    continue
                in_hour = now_s - hour <= ts <= now_s
                if _num(age):
                    # Only a row that carried a numeric dBm value is a usable
                    # source. An aged UNKNOWN (router "device not in client
                    # list", phone lag/stale) or UNAVAILABLE (phone reports
                    # disconnected: a fresh timestamp with no value) names a
                    # dead vantage: it counts in `missing` below, so the
                    # newest-poll verdict and the last usable poll are judged
                    # on usable rows, not on the newest dead one. Live
                    # 2026-12-15 12:13-13:01Z: 26 UNAVAILABLE redmi10 polls
                    # counted as fresh sources read "past 102s: 42% last
                    # hour, 12% fresh" while the value coverage was ~1%.
                    # Poll shares are hour-scoped (like coverage): a 7d
                    # denominator read "9% fresh (3768 no value)" beside
                    # "33% last hour" on 2026-12-15 13:47Z, when the last
                    # hour alone was 20 fresh values / 27 polls. The 7d
                    # scan still finds the latest usable/dead verdict.
                    usable = _num(vt.get("rssi"))
                    if usable:
                        all_sources.setdefault(v, set()).add(ts - age)
                        if in_hour:
                            per_vantage.setdefault(v, []).append(age)
                            sources.setdefault(v, set()).add(ts - age)
                    elif in_hour:
                        missing.setdefault(v, 0)
                        missing[v] += 1
                elif in_hour:
                    # A failed poll still counts as an attempt: dropping it would
                    # inflate the fresh share against a smaller denominator.
                    missing.setdefault(v, 0)
                    missing[v] += 1
                if _num(age) and _num(vt.get("rssi")):
                    if v not in latest or ts >= latest[v][0]:
                        latest[v] = (ts, age)
                elif v not in latest_aged or ts >= latest_aged[v][0]:
                    latest_aged[v] = (ts, age, vt.get("rssi"))
    if not per_vantage and not latest and latest_aged:
        # A readable history with polls but no numeric RSSI is not an empty
        # history. Keep that distinction visible without expanding the map's
        # short status line into one clause per failed vantage.
        return prefix + " UNKNOWN (no usable RSSI in 7d; polls present)"
    if not per_vantage and not latest:
        return prefix + " UNKNOWN (no vantage rows in 7d)"
    parts = []
    for v in ("redmi10", "router-station", "note3"):
        ages = per_vantage.get(v)
        aged = latest_aged.get(v)
        if not ages and aged is None:
            parts.append("%s UNKNOWN (no rows)" % v)
        else:
            bound = RSSI_FRESH_S[v]
            newest = latest.get(v)
            if newest is not None and _num(newest[1]):
                age = max(0, newest[1] + now_s - newest[0])
                if aged is not None and aged[0] > newest[0]:
                    # The newest poll is a dead aged row (device absent from
                    # the router list, a clock-lag/stale phone row, or a
                    # phone-reported UNAVAILABLE): polls land fresh, but
                    # carry no value. Bare "current"/"past" would claim a
                    # live vantage; name the gap since the last usable poll
                    # instead (live shapes 2026-12-15: 360 aged-UNKNOWN
                    # rows/7d, runs to 287 min; 12:13-13:01Z UNAVAILABLE run).
                    # The UNAVAILABLE word is kept so the reader sees the
                    # phone itself reported disconnected, not a dead poll.
                    srcs = all_sources.get(v) or ()
                    last = max(srcs) if srcs else None
                    gap = now_s - last if last is not None else None
                    dead = "UNAVAILABLE" if aged[2] == "UNAVAILABLE" else "UNKNOWN"
                    absent = ("%s; no usable poll for %s" % (dead, _age_text(gap))
                              if gap is not None and gap >= 2 * RSSI_ROUTER_POLL_S else dead)
                    current = absent
                elif age < bound:
                    current = "current " + _age_text(age).replace(" ", "")
                elif age < 2 * bound:
                    # One bound past the latest age is the ordinary race before
                    # the next poll (router polls land ~336 s apart against a
                    # 330 s bound, so ~6% of healthy reads land here), not a
                    # dead vantage: live 2026-12-15 00:15Z read "stale 372s"
                    # beside "94% last hour". "stale" starts at two bounds,
                    # a full missed interval beyond the bound.
                    current = "past " + _age_text(age).replace(" ", "")
                elif age < 3600:
                    current = "stale " + _age_text(age).replace(" ", "")
                elif age < 48 * 3600:
                    current = "stale %.1fh" % (age / 3600)
                else:
                    current = "stale %.1fd" % (age / 86400)
            elif newest is not None:
                # The newest usable-age poll is behind dead polls (no age, or aged
                # UNKNOWN): a bare UNKNOWN reads as a lull (2026-12-12 18:40Z
                # skipped polls; 2026-12-15 aged-UNKNOWN runs). Past two poll
                # intervals name how long ago the last usable poll was; a single
                # failed poll stays short. The word is "usable": attempts keep
                # landing (router self-limit holdoff, live 2026-12-15).
                dead = "UNAVAILABLE" if aged is not None and len(aged) > 2 and aged[2] == "UNAVAILABLE" else "UNKNOWN"
                srcs = all_sources.get(v) or ()
                last = max(srcs) if srcs else None
                gap = now_s - last if last is not None else None
                current = ("%s; no usable poll for %s" % (dead, _age_text(gap))
                          if gap is not None and gap >= 2 * RSSI_ROUTER_POLL_S else dead)
            else:
                current = "UNAVAILABLE" if aged is not None and len(aged) > 2 and aged[2] == "UNAVAILABLE" else "UNKNOWN"
            total = len(ages or ()) + missing.get(v, 0)  # a failed poll is an attempt, not a row to drop
            if not ages:
                parts.append("%s %s; fresh share UNKNOWN (no numeric ages; %d rows with no value)"
                             % (v, current, total))
            else:
                # One parenthetical per vantage, leading with the hourly
                # coverage: the old "; fresh at poll in N% of M rows (median
                # ...; K% last hour)" form repeated "of M rows" twice and
                # wrapped to 3 rows at live widths, so the 2-row pane cut lost
                # the router's "last hour" clause (2026-12-12 17:37Z). The
                # coverage is the read-time fact (how much of the last hour a
                # source younger than the bound covered); the poll share and
                # median follow as the poll-time view.
                fresh = sum(1 for a in ages if a < bound)
                srcs = sources.get(v, ())
                cov = _fresh_coverage(srcs, bound, now_s)
                # "last hour" is the read-time coverage; the poll share has
                # always been the share of recorded polls under the bound,
                # not a second read-time number. Naming it "fresh at poll"
                # stops "past 90s ... 100% fresh" reading as a contradiction
                # (matters even though a wrap test shows both forms at 4 rows
                # on the 2026-12-21 live line; re-measure if the line grows).
                share = "%s %s (%ds bound): %d%% last hour, %d%% fresh at poll" % (
                    v, current, bound, int(100 * (cov or 0.0)), 100 * fresh // total)
                if missing.get(v):
                    share += " (%d no value)" % missing[v]
                # A hole is only named when the poll stream is a regular poll
                # stream (median gap at most two bounds) and the uncovered run
                # is well past the ordinary race: a poll every ~336 s against a
                # 330 s bound leaves a ~6 s hole between polls, while two
                # missed polls leave ~2 bounds uncovered. A sparse history (two
                # rows an hour apart) is thinness, not an outage, and naming its
                # gap pushed the worst fixture to 3 rows (2026-12-12 18:53Z,
                # reverted). The live outage shape: 81% coverage, a 634 s run
                # after two failed router reads and a 964 s source gap.
                hole = _longest_hole(srcs, bound, now_s)
                ordered = sorted(srcs)
                gaps = sorted(b - a for a, b in zip(ordered[:-1], ordered[1:]))
                dense = len(gaps) >= 2 and statistics.median(gaps) <= 2 * bound
                if "no usable poll for" in current:
                    # Dead verdict: the last usable poll is the gap itself,
                    # so a poll-time median or hole beside it ("median 30 s"
                    # over the one age at the hour edge while the gap ran
                    # 58 min, live 2026-12-15 16:00Z) reads as a healthy
                    # stream. Coverage/fresh/no-value already carry the
                    # hour; median/hole describe a live stream only.
                    pass
                elif (hole is not None and dense and (cov or 0.0) < 0.9
                        and hole[0] >= 1.5 * bound):
                    end = datetime.datetime.fromtimestamp(
                        hole[1], datetime.timezone.utc).strftime("%H:%MZ")
                    share += ", hole %s to %s" % (_age_text(hole[0]), end)
                else:
                    # Compact unit ("31s", "2min"): live 2026-12-16 01:00Z the
                    # spaced "median 31 s" split its unit onto a lone fourth
                    # row ("s"), and the pane cut showed "median 31" with no
                    # unit and no sign of the loss. Scoped to this clause;
                    # _age_text keeps its spaced form everywhere else.
                    share += ", median %s" % _age_text(statistics.median(ages)).replace(" ", "")
                parts.append(share)
    return prefix + ": " + "; ".join(parts)


def phone_outage_line(site, now):
    """Describe the shape of phone unavailability: blocks, not a daily dip.

    The ongoing run's length is measured from the last ok collector row, the
    same onset the senses window uses. The first non-ok row is shown too, so a
    reader can see the sampling gap. Collector statuses are not a person claim.

    A run already non-ok at the window's oldest row has its onset before the
    window; it is named on the line so the count does not silently disagree
    with the reliability line's drop count.
    """
    prefix = "phone outages"
    rows = read_phone_history(os.path.join(site, "spatial", "work", "household", "phones.jsonl"))
    runs = phone_outage_runs(rows, now)
    if runs is None:
        return prefix + " UNKNOWN (no usable collector rows in 7d)"
    if not runs:
        return prefix + ": none in 7d (all collector rows ok)"
    long_runs = [r for r in runs if r["end"] - r["start"] >= PHONE_OUTAGE_LONG_S]
    worst = max(runs, key=lambda r: r["end"] - r["start"])
    ongoing = next((r for r in runs if r["ongoing"]), None)
    now_s = now.timestamp() if hasattr(now, "timestamp") else now

    def stamp(t):
        return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%m-%d %H:%MZ")

    if ongoing is not None:
        last_ok = ongoing["last_ok"]
        if last_ok is not None and last_ok <= ongoing["start"]:
            tail = (", current silence at least %s (last ok sample %s; first non-ok row %s)"
                    % (_gap_text(now_s - last_ok), stamp(last_ok), stamp(ongoing["start"])))
        else:
            tail = (", current non-ok run at least %s (from first non-ok row %s; "
                    "no ok sample in 7d)"
                    % (_gap_text(now_s - ongoing["start"]), stamp(ongoing["start"])))
    else:
        edge = next((r for r in runs if r.get("open_at_start")), None)
        if edge is not None:
            # The same silence the reliability line cannot count as a drop onset:
            # its ok-to-non-ok transition predates the 7d window.
            tail = ("; oldest one was already non-ok at the 7d window edge "
                    "(from %s), so the drop count is 1 short"
                    % stamp(edge["start"]))
        else:
            tail = ""
    span_s = worst["end"] - worst["start"]
    span_txt = ("%.1fd" % (span_s / 86400)) if span_s >= 48 * 3600 else "%.1f h" % (span_s / 3600)
    return ("%s: %d non-ok runs in 7d, %d observed spans over 1 h; "
            "longest observed span at least %s (%s -> %s)%s"
            % (prefix, len(runs), len(long_runs), span_txt,
               stamp(worst["start"]), stamp(worst["end"]), tail))



def phone_accel_line(site, now):
    """The Redmi10 acceleration channel beside the stream-fresh phone line.

    The collector's `status ok` covers the stream row, not every channel inside
    it: the accelerometer can stop hours before the stream does. This line
    names that gap from the same read-only coverage reader the discovery pass
    uses, so the map cannot say `status ok` while acceleration is missing.
    UNKNOWN when the stream log is unreadable or holds no acceleration row.
    """
    prefix = "phone Redmi10 acceleration"
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        os.pardir, "src"))
        from mishe_tauftauf.redmi10_accel import read_redmi10_accel_coverage
        accel = read_redmi10_accel_coverage(now=now.timestamp() if hasattr(now, "timestamp") else now)
    except Exception as exc:  # fail closed: a broken reader is UNKNOWN, never silence
        return "%s UNKNOWN (accel reader failed: %s)" % (prefix, type(exc).__name__)
    if accel.get("state") == "verified":
        return "%s fresh (%s)" % (prefix, accel.get("sample", "").replace("acceleration fresh ", ""))
    return "%s UNKNOWN (%s)" % (prefix, accel.get("sample", "no acceleration row"))

def _age_s_at(now, generated_utc, age_s):
    """Age of a value now, given its age at the moment the state was written."""
    gen = _parse(generated_utc)
    if gen is None or not _num(age_s):
        return None
    return age_s + max(0.0, (now - gen).total_seconds())


def _camera_age(activity, now, generated_utc):
    """Age now of a room's newest usable camera bucket.

    age_s is measured when map-state.json was rendered, so the time since then is added
    (the same adjustment the phone path makes from its collector time). Without a render
    time an age_s is UNKNOWN rather than an understated number. Without age_s the age is
    counted from last_usable_utc.
    """
    if _num(activity.get("age_s")):
        return _age_s_at(now, generated_utc, activity["age_s"])
    try:
        when = datetime.datetime.fromisoformat(str(activity.get("last_usable_utc")))
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    if when > now:
        return (now - when).total_seconds()
    # Bucket age counts from the end of its 15-minute coverage window (map_render contract).
    return max(0.0, (now - (when + datetime.timedelta(seconds=ACTIVITY_BUCKET_S))).total_seconds())


def _frame_age(act, now):
    """Age now of the newest camera frame recorded by the activity producer.

    activity.json publishes one frame time for both rooms. A missing, undated or
    malformed stamp is UNKNOWN, never an assumed fresh camera.
    """
    raw = (act or {}).get("_newest_frame_utc")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        when = datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, (now - when).total_seconds())


def _room_frame_age(act, now):
    """Age now of each room's newest camera frame, from the producer's per-room stamps.

    Returns {room: age_s or None}; a missing, undated or malformed stamp for a room is
    None (UNKNOWN), never an assumed fresh camera.
    """
    raw = (act or {}).get("_newest_frame_by_room")
    out = {}
    if not isinstance(raw, dict):
        return out
    for room, stamp in raw.items():
        if not isinstance(stamp, str) or not stamp:
            out[room] = None
            continue
        try:
            when = datetime.datetime.fromisoformat(stamp)
        except ValueError:
            out[room] = None
            continue
        if when.tzinfo is None:
            out[room] = None
            continue
        out[room] = max(0.0, (now - when).total_seconds())
    return out


HOST_IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
ROUTER_FRESH_S = 15 * 60  # same bound as network_view.STALE_ROUTER_S: three missed producer runs


def _camera_host_wifi(site, row, now):
    """(associated, age_s) of the camera host in the newest fresh router read, or None.

    The camera target is an ssh address (`ilya@192.168.8.214`) in the attempt's reason
    text; the router lists the host by its own name, so the address is resolved to a
    name and matched with case and punctuation removed. Only a fresh, successful
    router read counts: a stale listing must not explain a silent camera. None is
    UNKNOWN, never "not on Wi-Fi".
    """
    match = HOST_IP_RE.search(str(row.get("reason") or ""))
    if not match:
        return None
    try:
        name = socket.gethostbyaddr(match.group(1))[0].split(".", 1)[0]
    except (OSError, socket.herror):
        return None
    path = os.path.join(site, "network", "router.jsonl")
    try:
        with open(path, encoding="utf-8") as fh:
            recs = [json.loads(ln) for ln in fh.read().splitlines() if ln.strip()]
    except (OSError, ValueError):
        return None
    # The newest successful read, not merely the newest row: a poll skipped for the
    # router's own load limit writes ok=False, and that must not hide the listing from
    # the poll just before it. The freshness bound is checked against that read's ts.
    rec = next((r for r in reversed(recs) if isinstance(r, dict) and r.get("ok")), None)
    if rec is None:
        return None
    ts = rec.get("ts")
    if not _num(ts):
        return None
    clients = rec.get("clients")
    if not isinstance(clients, list):
        return None
    age = now.timestamp() - ts
    if not 0 <= age <= ROUTER_FRESH_S:
        return None
    key = "".join(ch for ch in name.lower() if ch.isalnum())
    for client in clients:
        cname = client.get("name") if isinstance(client, dict) else None
        if isinstance(cname, str) and "".join(ch for ch in cname.lower() if ch.isalnum()) == key:
            return True, age
    return False, age


def _arp_answer(ip, timeout_s=1.0):
    """True/False when the local ARP/neighbour table settles for ip, None when it does not.

    The router's client list is an association: a host can stay listed while it is
    asleep and drops every packet. The neighbour table says whether the host actually
    answered at layer 2 recently (REACHABLE/DELAY/PROBE/STALE entry) or not
    (FAILED/INCOMPLETE). An absent or unsettled entry is UNKNOWN (None), never "no".
    """
    try:
        run = subprocess.run(["ip", "neigh", "show", ip], capture_output=True,
                             text=True, timeout=timeout_s)
    except (OSError, subprocess.SubprocessError):
        return None
    if run.returncode != 0:
        return None
    words = (run.stdout or "").split()
    if not words:
        return None
    state = words[-1].upper()
    if state in ("FAILED", "INCOMPLETE"):
        return False
    if state in ("REACHABLE", "STALE", "DELAY", "PROBE"):
        return True
    return None


def luma_history(hh, room, hour, below, min_frames=LUMA_HISTORY_MIN_FRAMES):
    """Share of one room's retained frames at one UTC hour whose mean luma is under ``below``.

    ``hh`` is the household input directory (the store's parent). Returns
    ``{"frames", "dim", "dim_dates", "dates"}``, or None when the store is unreadable or the hour
    holds fewer than ``min_frames`` frames: a share over a handful of frames is not evidence and must
    read as "no history", never as "unusual". Only a bounded tail is read, so the numbers describe
    the recent weeks, which is the question a person asks about tonight. Rows without a numeric
    capture time or luma are skipped, not counted as lit.
    """
    try:
        with open(os.path.join(hh, "signatures.jsonl"), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            offset = max(0, fh.tell() - LUMA_HISTORY_TAIL_BYTES)
            fh.seek(offset)
            payload = fh.read(LUMA_HISTORY_TAIL_BYTES)
    except OSError:
        return None
    lines = payload.splitlines()
    if offset and lines:
        lines = lines[1:]  # the tail may start mid-row
    frames, dark, dates, dark_dates = 0, 0, set(), set()
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(row, dict) or row.get("room") != room:
            continue
        when, luma = row.get("captured_at_epoch_s"), row.get("mean_luma")
        if not _num(when) or not _num(luma):
            continue
        try:
            t = datetime.datetime.fromtimestamp(float(when), datetime.timezone.utc)
        except (OverflowError, OSError, ValueError):
            continue  # an absurd epoch is a corrupt row, not a reading
        if t.hour != hour:
            continue
        day = t.date()
        frames += 1
        dates.add(day)
        if float(luma) < below:
            dark += 1
            dark_dates.add(day)
    if frames < min_frames:
        return None
    return {"frames": frames, "dim": dark, "dim_dates": len(dark_dates), "dates": len(dates)}


def _dark_usualness(room, stamp, site):
    """How usual a near-black frame at ``stamp`` is for ``room``: (phrase, numbers or None).

    The count is frames per date, not a frame share: near-black arrives in short runs (2026-12-18:
    three bedroom frames in 9 min), so a share would mostly measure the capture cadence. The night
    window is the published NIGHT_UTC one; a dark bedroom frame at night is the room being dark, one
    by day is the camera seeing nothing.
    """
    hour = datetime.datetime.fromtimestamp(float(stamp), datetime.timezone.utc).hour
    hh = os.path.join(site, "spatial", "work", "household")
    try:
        h = luma_history(hh, room, hour, DARK_LUMA)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return "near-black usualness UNKNOWN (frame store unreadable: %s)" % type(exc).__name__, None
    if h is None or h["dates"] < DARK_HISTORY_MIN_DATES:
        return "near-black usualness UNKNOWN (too little frame history for this hour)", None
    per_date = 1.0 * h["dim"] / h["dates"]
    start, end = ASSUMED_NIGHT_UTC
    in_night = hour >= start or hour <= end
    if h["dim_dates"] == 0:
        phrase = "never near-black in this hour"
    elif not in_night:
        phrase = "not ordinary: near-black here on only %d of %d dates" % (h["dim_dates"], h["dates"])
    elif h["dim_dates"] * 2 <= h["dates"]:
        phrase = "near-black here at %02dZ on %d of %d dates (%.1f frames a date)" % (
            hour, h["dim_dates"], h["dates"], per_date)
    else:
        phrase = "ordinary: near-black here at %02dZ on %d of %d dates (%.1f frames a date)" % (
            hour, h["dim_dates"], h["dates"], per_date)
    return phrase, h


def camera_attempt_line(site, now):
    """Show the latest bedroom attempt separately from the last usable frame age.

    Reads only a bounded tail of derived status rows. It never uses the frame grid
    or any camera content. Missing, malformed, or stale attempt data stays UNKNOWN.
    """
    path = os.path.join(site, "spatial", "work", "household", "signatures.jsonl")
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            offset = max(0, size - CAMERA_ATTEMPT_TAIL_BYTES)
            fh.seek(offset)
            payload = fh.read(CAMERA_ATTEMPT_TAIL_BYTES)
    except OSError:
        return "latest bedroom camera attempt UNKNOWN (no readable attempt record)"

    lines = payload.splitlines()
    if offset and lines:
        lines = lines[1:]  # the first line may begin in the middle of a JSON record
    row = None
    row_idx = None
    for idx in range(len(lines) - 1, -1, -1):
        raw = lines[idx]
        if not raw.strip():
            continue
        try:
            candidate = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return "latest bedroom camera attempt UNKNOWN (recent attempt record unreadable)"
        if not isinstance(candidate, dict):
            return "latest bedroom camera attempt UNKNOWN (recent attempt record malformed)"
        if candidate.get("room") == "bedroom":
            row, row_idx = candidate, idx
            break
        if candidate.get("room") not in ("living room", "bedroom"):
            return "latest bedroom camera attempt UNKNOWN (recent attempt room unknown)"

    if row is None:
        return "latest bedroom camera attempt UNKNOWN (no readable attempt record)"
    stamp = row.get("captured_at_epoch_s")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return "latest bedroom camera attempt UNKNOWN (attempt time unreadable)"
    try:
        stamp = float(stamp)
    except (OverflowError, ValueError):
        return "latest bedroom camera attempt UNKNOWN (attempt time unreadable)"
    if not math.isfinite(stamp):
        return "latest bedroom camera attempt UNKNOWN (attempt time unreadable)"
    age = max(0.0, now.timestamp() - stamp)
    age_text = _age_text(age)
    status = row.get("status")
    reason = {
        "mac_unreachable": "Mac connection unavailable",
        "mac_no_camera": "camera device unavailable",
        "mac_capture_incomplete": "frame transfer incomplete",
        "device_busy": "camera busy",
    }.get(row.get("reason_code"), "capture unavailable")
    failure_stage = {
        "upload": "source upload",
        "remote_capture": "remote capture",
        "frame_fetch": "frame fetch",
    }.get(row.get("failure_stage"))
    if row.get("reason_code") == "mac_unreachable" and failure_stage:
        reason += " during " + failure_stage
    if status == "ok" and _near_black_ok(row):
        result = "dark frame (not a usable image)"
    elif status == "ok":
        result = "image captured"
    elif status == "blind":
        result = "frame marked blind"
    else:
        result = reason
    if age > CAMERA_ATTEMPT_FRESH_S:
        return "latest bedroom camera attempt %s ago: UNKNOWN (last result: %s)" % (age_text, result)
    if status == "ok" and not _near_black_ok(row):
        return "latest bedroom camera attempt %s ago: image captured" % age_text
    if status == "ok":
        # "Not a usable image" alone reads as a broken camera; say whether a near-black bedroom
        # frame is ordinary for this hour, or refuse to say.
        usual, _ = _dark_usualness("bedroom", stamp, site)
        text = ("latest bedroom camera attempt %s ago: dark frame (not a usable image); %s"
                % (age_text, usual))
        run_age, run_truncated = _blind_run_age(lines, (row_idx + 1) if row_idx is not None else len(lines), now)
        if run_age is not None:
            text += " for %s%s" % (">" if run_truncated else "", _age_text(run_age))
        return text + _last_usable_clause(lines, row_idx, now)
    if status == "blind":
        if row.get("dark_flat") is True:
            text = "latest bedroom camera attempt %s ago: camera marked blind after near-black, flat frames" % age_text
        else:
            text = "latest bedroom camera attempt %s ago: frame marked blind" % age_text
        run_age, run_truncated = _blind_run_age(lines, (row_idx + 1) if row_idx is not None else len(lines), now)
        if run_age is not None:
            text += " for %s%s" % (">" if run_truncated else "", _age_text(run_age))
        last_usable, usable_truncated = _last_usable_bedroom_age(lines, row_idx if row_idx is not None else len(lines), now)
        if last_usable is not None:
            text += "; last usable image %s%s ago" % (">" if usable_truncated else "", _age_text(last_usable))
        elif usable_truncated:
            oldest = _tail_oldest_stamp(lines)
            if oldest is not None:
                text += "; last usable image >%s ago" % _age_text(now.timestamp() - oldest)
        return text

    streak, streak_truncated = _unavailable_streak(lines, row_idx if row_idx is not None else len(lines), now)
    if streak is not None and streak >= UNREACHABLE_STREAK_NAMED_S:
        result += "; no answer for %s%s" % (">" if streak_truncated else "", _age_text(streak))

    wifi = _camera_host_wifi(site, row, now)
    if wifi is not None:
        associated, wifi_age = wifi
        if associated:
            # The listing is the router's view of the host's Wi-Fi link, not a reachability
            # test: measured 2026-12-11, the Mac stayed listed while every capture attempt
            # failed and ping/ssh to its address got no ARP answer, so claim only what is known.
            result += "; host listed on Wi-Fi %s ago" % _age_text(wifi_age)
            match = HOST_IP_RE.search(str(row.get("reason") or ""))
            arp = _arp_answer(match.group(1)) if match else None
            if arp is True:
                result += ", and answered a network probe (it is reachable, so why the capture fails is UNKNOWN)"
            elif arp is False:
                result += ", but it did not answer a network probe (asleep, off or off the network all fit)"
            else:
                result += ", but that listing does not prove it answers"
        else:
            result += "; host not in the Wi-Fi client list %s ago" % _age_text(wifi_age)
    last_usable, _usable_truncated = _last_usable_bedroom_age(lines, row_idx if row_idx is not None else len(lines), now)
    if last_usable is not None:
        result += "; last usable image %s%s ago" % (">" if _usable_truncated else "", _age_text(last_usable))
    result += _preceding_blind_clause(lines, row_idx if row_idx is not None else len(lines), now)
    return "latest bedroom camera attempt %s ago: UNKNOWN (%s)" % (age_text, result)

def _last_usable_clause(lines, row_idx, now):
    """`; last usable image <age> ago` from the bounded tail, or '' when unknown.

    Shared by the blind and dark-frame attempt lines: a dark_flat row is never
    a usable image, so neither line may let it reset the age. A truncated walk
    (no usable row inside the tail) is a lower bound measured from the tail's
    oldest row, printed with '>'; an unreadable record omits the clause.
    """
    last_usable, usable_truncated = _last_usable_bedroom_age(lines, row_idx if row_idx is not None else len(lines), now)
    if last_usable is not None:
        return "; last usable image %s%s ago" % (">" if usable_truncated else "", _age_text(last_usable))
    if usable_truncated:
        oldest = _tail_oldest_stamp(lines)
        if oldest is not None:
            return "; last usable image >%s ago" % _age_text(now.timestamp() - oldest)
    return ""


def _blind_run_age(lines, before_idx, now):
    """(age, truncated) of the trailing dark_flat bedroom run ending at before_idx-1.

    Age is now minus the start of the continuous dark_flat run. Truncated is
    True when the run reaches the first line of the already-read tail with no
    non-dark bedroom row before it: the true start is older than the window,
    so the age is a lower bound and the caller prints it with '>'. Continuity
    mirrors household_collector.continuity_gap: median step of ALL bedroom
    rows in the already-read tail (floor 180s, x2), not the run's own steps -
    a single huge gap must not inflate its own bound. The run walk fails
    closed to (None, False) on any unreadable/malformed bedroom record or bad
    stamp; cadence collection skips unreadable rows.
    """
    stamps = []
    truncated = True
    for idx in range(before_idx - 1, -1, -1):
        raw = lines[idx]
        if not raw.strip():
            continue
        try:
            candidate = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return None, False
        if not isinstance(candidate, dict):
            return None, False
        if candidate.get("room") != "bedroom":
            continue
        if not _near_black_ok(candidate):
            truncated = False
            break
        stamp = candidate.get("captured_at_epoch_s")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            return None, False
        stamp = float(stamp)
        if not math.isfinite(stamp):
            return None, False
        stamps.append(stamp)
    if not stamps:
        return None, False
    max_gap = _bedroom_cadence_bound(lines[:before_idx])
    run_start = stamps[0]
    gap_break = False
    for newer, older in zip(stamps, stamps[1:]):
        if newer - older > max_gap:
            gap_break = True
            break
        run_start = older
    if gap_break:
        truncated = False
    return max(0.0, now.timestamp() - run_start), truncated


def _unavailable_streak(lines, before_idx, now):
    """(age_s, truncated) of the trailing run of failed bedroom attempts ending at before_idx-1.

    The attempt age alone says when the last try failed. After an hour of
    failures it hides how long the room has been unseen, and the map's own
    "last usable image" clause answers a different question (when the camera
    last worked, not since when it has been failing). The run is walked back
    while bedroom rows keep failing, breaking on the first ok bedroom row and
    on a gap larger than the room's own cadence bound (same continuity rule
    as _blind_run_age, so last night's outage is not added to tonight's).
    Truncated is True when the walk reaches the start of the read tail with
    no break: the age is then a lower bound, printed with '>'. Fails closed
    to (None, False) on an unreadable bedroom record or a bad stamp.
    """
    stamps = []
    truncated = True
    for idx in range(before_idx - 1, -1, -1):
        raw = lines[idx]
        if not raw.strip():
            continue
        try:
            candidate = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return None, False
        if not isinstance(candidate, dict):
            return None, False
        if candidate.get("room") != "bedroom":
            continue
        stamp = candidate.get("captured_at_epoch_s")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            return None, False
        stamp = float(stamp)
        if not math.isfinite(stamp):
            return None, False
        if candidate.get("status") == "ok":
            truncated = False
            break
        stamps.append(stamp)
    if not stamps:
        return None, False
    max_gap = _bedroom_cadence_bound(lines[:before_idx])
    run_start = stamps[0]
    for newer, older in zip(stamps, stamps[1:]):
        if newer - older > max_gap:
            truncated = False
            break
        run_start = older
    return max(0.0, now.timestamp() - run_start), truncated


def _bedroom_cadence_bound(lines):
    """max_gap for bedroom continuity: median step of the bedroom rows times two, floor 180 s.

    Mirrors household_collector.continuity_gap so the Mac's 240 s cadence is
    not read as a break. Unreadable rows and bad stamps are skipped for the
    cadence; thin history keeps the floor.
    """
    all_stamps = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            candidate = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(candidate, dict) or candidate.get("room") != "bedroom":
            continue
        s = candidate.get("captured_at_epoch_s")
        if isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(float(s)):
            all_stamps.append(float(s))
    all_stamps.sort()
    steps = sorted(b - a for a, b in zip(all_stamps, all_stamps[1:]) if b > a)
    if not steps:
        return 180.0
    mid = len(steps) // 2
    median = steps[mid] if len(steps) % 2 else (steps[mid - 1] + steps[mid]) / 2
    return max(180.0, median * 2)


def _preceding_blind_clause(lines, row_idx, now):
    """`; blind on camera for <age> before that` when an unavailable suffix follows a blind run, or ''.

    A camera can answer with near-black flat frames for an hour and only then
    stop answering upload (live 2026-12-13: blind 13:36-14:13Z, unreachable
    from 14:17Z). The unavailable line alone then reads as minutes unseen,
    hiding the longer blind period; name it so the room's unseen span is not
    shrunk to the last failure kind. Any status=unavailable suffix counts
    (mac_unreachable, mac_no_camera, mac_capture_incomplete, codeless): a
    blind run before any of them is the same shrink. The run age itself
    comes from _blind_run_age, so gap-break and the '>' tail lower bound
    match the blind branch exactly. Fails closed to '' on any unreadable
    record in the suffix walk, when the newest row is not unavailable, or
    when no dark_flat run precedes the suffix.
    """
    idx = row_idx
    seen_unavailable = False
    while idx >= 0:
        raw = lines[idx]
        if not raw.strip():
            idx -= 1
            continue
        try:
            candidate = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return ""
        if not isinstance(candidate, dict):
            return ""
        if candidate.get("room") != "bedroom":
            idx -= 1
            continue
        if candidate.get("status") == "unavailable":
            seen_unavailable = True
            idx -= 1
            continue
        break
    if not seen_unavailable or idx < 0:
        return ""
    run_age, run_truncated = _blind_run_age(lines, idx + 1, now)
    if run_age is None:
        return ""
    return "; blind on camera for %s%s before that" % (">" if run_truncated else "", _age_text(run_age))

def _last_usable_bedroom_age(lines, before_idx, now):
    """(age, truncated) of the newest bedroom ok, non-dark-flat row before lines[before_idx].

    Scans only the bounded tail already read. Truncated is True when no such
    row sits in the window and the walk reached the tail's first line: the
    newest usable image is older than the window (or absent), so an age is a
    lower bound. Any unreadable or malformed bedroom record, or a
    missing/non-finite stamp, fails closed to (None, False): the attempt line
    then omits the clause rather than guessing an age.
    """
    for idx in range(before_idx - 1, -1, -1):
        raw = lines[idx]
        if not raw.strip():
            continue
        try:
            candidate = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return None, False
        if not isinstance(candidate, dict):
            return None, False
        if candidate.get("room") != "bedroom":
            continue
        if candidate.get("status") != "ok" or _near_black_ok(candidate):
            continue
        stamp = candidate.get("captured_at_epoch_s")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            return None, False
        try:
            stamp = float(stamp)
        except (OverflowError, ValueError):
            return None, False
        if not math.isfinite(stamp):
            return None, False
        return max(0.0, now.timestamp() - stamp), False
    return None, True

def _tail_oldest_stamp(lines):
    """Oldest readable captured_at_epoch_s in the tail, or None."""
    for raw in lines:
        if not raw.strip():
            continue
        try:
            candidate = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(candidate, dict):
            continue
        s = candidate.get("captured_at_epoch_s")
        if isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(float(s)):
            return float(s)
    return None




def _parse(text):
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None

def build_model(floor, floor_reason, state, state_reason, phone, now, stability=None):
    """Pure model: rooms, grid cells, sprites, legend and status lines. No file I/O."""
    m = {"rooms": {}, "cells": {}, "sprites": [], "legend": [], "status": [], "banner": []}
    rooms = []
    if floor is None:
        m["banner"].append("Map UNKNOWN: floorplan.json %s. No rooms drawn." % (floor_reason or "missing"))
    else:
        for r in floor.get("rooms", []):
            if not isinstance(r, dict) or not isinstance(r.get("id"), str):
                continue
            geo = _room_geometry(r)
            if geo is None:
                m["legend"].append("%s: size or position UNKNOWN, not drawn." % r["id"])
                continue
            rooms.append((r, geo))
    for r, (x0, y0, x1, y1) in rooms:
        m["rooms"][r["id"]] = {"x0": x0, "y0": y0, "x1": x1, "y1": y1,
                               "assumed": _assumed(r), "label": ROOM_NAME.get(r["id"], r["id"])}
    _draw_rooms(m)
    _draw_doors(m, floor or {})
    _draw_furniture(m, floor or {})
    _draw_sprites(m, state, now)
    _status(m, floor, state, state_reason, phone, now, stability)
    return m


def _set(m, cell, ch, style):
    m["cells"][cell] = (ch, style)


def _draw_rooms(m):
    for rid, rm in m["rooms"].items():
        style = "dashed" if rm["assumed"] else "wall"
        x0, y0, x1, y1 = rm["x0"], rm["y0"], rm["x1"], rm["y1"]
        left, right = CHAR_PER_TILE * x0, CHAR_PER_TILE * x1
        walls = set()
        for cx in range(left, right + 1):
            walls.add((cx, y0))
            walls.add((cx, y1))
        for cy in range(y0, y1 + 1):
            walls.add((left, cy))
            walls.add((right, cy))
        for c in walls:
            m.setdefault("wallstyle", {})[c] = style
            m.setdefault("walls", set()).add(c)
        for cy in range(y0 + 1, y1):
            for cx in range(left + 1, right):
                if (cx, cy) not in m["cells"]:
                    _set(m, (cx, cy), "floor", "floor")
        label = " %s " % rm["label"]
        if len(label) + 2 <= right - left:
            for i, ch in enumerate(label):
                m.setdefault("labels", {})[(left + 2 + i, y0)] = ch


def _draw_doors(m, floor):
    for door in floor.get("doors", []):
        if not isinstance(door, dict):
            continue
        between = door.get("between") or []
        if len(between) != 2 or not all(b in m["rooms"] for b in between):
            continue
        a, b = (m["rooms"][between[0]], m["rooms"][between[1]])
        if a["x1"] == b["x0"] or b["x1"] == a["x0"]:
            x = a["x1"] if a["x1"] == b["x0"] else b["x1"]
            ya, yb = max(a["y0"], b["y0"]), min(a["y1"], b["y1"])
            if ya >= yb:
                continue
            cell = (CHAR_PER_TILE * x, (ya + yb) // 2)
            m["walls"].add(cell)
            m.setdefault("doors", []).append(cell)
            m["cells"][cell] = ("door", "door")
            m["legend"].append("? door %s: position UNKNOWN, drawn as a placeholder at the wall" % door.get("id"))


def _local_cell(rm, lx, ly):
    """Character cell for a room-local tile; negative values count from the far side."""
    w = (rm["x1"] - rm["x0"])
    h = (rm["y1"] - rm["y0"])
    lx = lx if lx >= 0 else w + lx
    ly = ly if ly >= 0 else h + ly
    lx = min(max(lx, 0), w - 1)
    ly = min(max(ly, 1), h - 2) if h > 2 else 1
    return CHAR_PER_TILE * rm["x0"] + 1 + 2 * lx, rm["y0"] + ly


def _draw_furniture(m, floor):
    seen = set()
    for label_id, glyph, room_id, (lx, ly), _ in FURNITURE:
        if room_id not in m["rooms"]:
            continue
        cell = _local_cell(m["rooms"][room_id], lx, ly)
        if cell in m["cells"] and m["cells"][cell][1] != "floor":
            continue
        m["cells"][cell] = (glyph, "furniture")
        seen.add(label_id)
    if "living_room" in m["rooms"]:
        rm = m["rooms"]["living_room"]
        width = int(round(BLIND_SPOT_M / TILE_M)) * CHAR_PER_TILE
        left = CHAR_PER_TILE * rm["x0"] + 1
        for cy in range(rm["y0"] + 1, rm["y1"]):
            for cx in range(left, min(left + width, CHAR_PER_TILE * rm["x1"])):
                m["cells"][(cx, cy)] = ("hatch", "hatch")
        m["legend"].append("hatch: blind spot (kitchen stall side, left %.1f m, assumed width) the camera cannot see" % BLIND_SPOT_M)
    if "bedroom" in m["rooms"] and "bedroom_window" in [w.get("id") for w in floor.get("windows", []) if isinstance(w, dict)]:
        rm = m["rooms"]["bedroom"]
        cell = (CHAR_PER_TILE * (rm["x0"] + rm["x1"]) // 2, rm["y0"])
        m["cells"][cell] = ("W", "window")
        m["legend"].append("W bedroom window (given label); position on the wall UNKNOWN, placeholder")
    if seen:
        m["legend"].append("placeholder glyphs: " + ", ".join(
            "%s %s" % (g, lbl) for lbl, g, _, _, _ in FURNITURE if lbl in seen)
            + " (positions UNKNOWN; drawn dim)")


def _place(m, room_id, slot, person, style):
    rm = m["rooms"].get(room_id)
    if rm is None:
        return False
    cell = _local_cell(rm, -4 - 2 * slot, -5)  # room's right side: clear of the blind-spot hatch
    m["sprites"].append((cell, LETTER[person], style, person))
    return True


def _draw_sprites(m, state, now):
    markers = (state or {}).get("markers") or {}
    slots = {}
    for person in PEOPLE:
        mk = markers.get(person) or {}
        conf = mk.get("confidence")
        room = mk.get("room")
        g = mk.get("guess") or {}
        gconf = g.get("confidence")
        if conf in ("medium", "low") and room in m["rooms"]:
            kind, at = "fresh", room
        elif _num(gconf) and gconf >= GHOST_BELOW and g.get("room") in m["rooms"]:
            kind, at = "guess", g["room"]
        elif ghost_stale(mk):
            # A week-old ghost label is history, not a place: no token in the room.
            kind, at = None, None
        elif room in m["rooms"]:
            kind, at = "ghost", room
        else:
            kind, at = None, None
        m.setdefault("person", {})[person] = {"kind": kind, "room": at, "marker": mk}
        if kind is None:
            continue
        slot = slots.get(at, 0)
        slots[at] = slot + 1
        if kind == "ghost":
            m["sprites"].append((_local_cell(m["rooms"][at], -4 - 2 * slot, -5), "?", "ghost", person))
        else:
            _place(m, at, slot, person, kind)


def _bar(fraction, width=10):
    if fraction is None:
        return "UNKNOWN".ljust(width)
    scaled = max(0.0, min(1.0, fraction)) * width
    # Any remaining freshness keeps one tick: rounding a small positive
    # fraction to zero printed an empty bar beside "(fresh)" at the limit.
    n = int(round(scaled)) if scaled == 0 else max(1, int(round(scaled)))
    return "#" * n + "." * (width - n)


def _fresh_fraction(age_s, limit):
    if not _num(age_s):
        return None
    return 1.0 - min(1.0, age_s / float(limit))


def _age_text(age_s):
    if not _num(age_s):
        return "age UNKNOWN"
    if age_s < 120:
        return "%d s" % age_s
    if age_s < 7200:
        return "%d min" % (age_s // 60)
    if age_s < 48 * 3600:
        return "%d h" % (age_s // 3600)
    # Band multi-day ages to days, like the legend/footer and ghost precedent.
    return "%.1fd" % (age_s / 86400)


def phone_history_line(stability):
    """7d reliability of the newest-row phone bar, as one derived line."""
    if stability is None:
        return "phone history UNKNOWN (no usable collector rows; bar is newest-row age only)"
    drops, fresh, total = stability
    drop_count = "%d time%s" % (drops, "" if drops == 1 else "s")
    return ("phone history: Redmi10 current-to-unavailable %s in 7d; "
            "current %d%% of %d samples" % (drop_count, 100 * fresh // total, total))
def _status(m, floor, state, state_reason, phone, now, stability=None):
    gen = (state or {}).get("generated_utc")
    if state is None:
        m["banner"].append("Best guess UNKNOWN: map-state.json %s." % (state_reason or "missing"))
    else:
        gen_dt = _parse(gen)
        if gen_dt is None:
            m["banner"].append("Best guess UNKNOWN: map-state.json has no render time.")
        else:
            age = (now - gen_dt).total_seconds()
            if age > STALE_MAP_S:
                m["banner"].append("Best guess STALE: rendered %s ago; sprites hidden." % _age_text(age))
                m["sprites"] = []
    state_ok = state is not None and not any(b.startswith("Best guess") for b in m["banner"])
    if not state_ok:
        m["sprites"] = []
    act_lines = []
    act = (state or {}).get("room_activity") or {}
    for rid in ("living_room", "bedroom"):
        a = act.get(rid) or {}
        age = _camera_age(a, now, gen) if state else None
        frac = _fresh_fraction(age, ACTIVITY_FRESH_S)
        # "(stale)" read as silence from the device (2026-01-02 bedroom: "8 h (stale)"
        # beside a camera that answered 2 min ago). The age is the room's last usable
        # frame/bucket, so the label says that; the cause suffix still names the gap.
        verdict = {"current": " (fresh)", "historical": " (last usable frame)",
                   "UNKNOWN": " (UNKNOWN)"}.get(a.get("state"))
        if verdict is None:
            verdict = "" if age is None else (
                " (fresh)" if age <= ACTIVITY_FRESH_S else " (last usable frame)")
        # dim from the renderer's flag; the mean-luma fallback only applies when the
        # renderer did not record pair evidence (pre-fix state with no frame_pairs key).
        is_dim = a.get("dim") is True or ("frame_pairs" not in a and "dim_pairs" not in a and _num(a.get("mean_luma")) and a["mean_luma"] < DIM_LUMA)
        dim = " dim, motion unmeasurable" if is_dim else ""
        if is_dim:
            hist = a.get("dim_history") if isinstance(a.get("dim_history"), dict) else None
            dim += "; " + (hist["short"] if hist and isinstance(hist.get("short"), str)
                           else "dim usualness UNKNOWN (no frame history for this hour)")
        # Producer cause (map_render.room_activity) names why a historical bucket
        # is stale; the pane used to drop it, leaving "camera frame 5 min old"
        # beside "activity 30 min (stale)" unexplained. Only the three producer
        # shapes map to a suffix; any other cause text is omitted, never guessed.
        # The sparse shape keeps its pair count: "bucket sparse" alone reads as
        # silence, while the count is what says frames arrived but too few
        # measurable pairs existed for a median (live 2026-12-16 13:30Z:
        # "activity bedroom ... 15 h (stale); frame recent, bucket sparse").
        cause = a.get("cause") if isinstance(a.get("cause"), str) else ""
        cause_frame_recent = cause.startswith("camera frame recent")
        recent_prefix = "frame recent, " if cause_frame_recent else ""

        def _tail_suffix(text):
            if text.startswith("camera host unreachable"):
                return "; camera host unreachable"
            if text.startswith("camera host reachable but has no camera device"):
                return "; camera device unavailable"
            if text.startswith("camera frames arriving too dark"):
                return "; frames arriving, too dark to use"
            if text.startswith("camera answering but blind"):
                return "; camera answering, blind"
            if text.startswith("camera delivered rows whose capture or upload failed"):
                return "; rows delivered, capture/upload failed"
            if text.startswith("camera delivered rows with no usable frame"):
                return "; rows delivered, no usable frame (mixed causes)"
            if text == "camera unreachable or blind":
                return "; camera unreachable/blind"
            return ""

        # A non-recent sparse/dim cause is "<bucket explanation>; <current gap cause>";
        # keep the gap cause visible after the bucket suffix instead of dropping it.
        tail = cause.rsplit("; ", 1)[1] if not cause_frame_recent and "; " in cause else ""
        sparse = re.search(r"only (\d+) measurable pair", cause) if "measurable pair" in cause else None
        if sparse:
            cause_suffix = "; %sbucket sparse (%s pair%s, need %d)" % (
                recent_prefix, sparse.group(1), "" if sparse.group(1) == "1" else "s",
                MIN_MEASURABLE_PAIRS)
            cause_suffix += _tail_suffix(tail)
        elif "measurable pair" in cause:
            cause_suffix = "; %sbucket sparse" % recent_prefix + _tail_suffix(tail)
        elif "newest bucket dim" in cause:
            # Frames arrived but sat below the luma floor: not sparse capture, not silence.
            # Whether that is ordinary for the room and hour is a derived number from the
            # frame history (map_render.dim_history); the suffix states it or refuses.
            cause_suffix = "; %sbucket dim, motion unmeasurable" % recent_prefix
            hist = a.get("dim_history") if isinstance(a.get("dim_history"), dict) else None
            if hist and isinstance(hist.get("short"), str):
                cause_suffix += "; " + hist["short"]
            elif hist is None:
                cause_suffix += "; dim usualness UNKNOWN (no frame history for this hour)"
            cause_suffix += _tail_suffix(tail)
        elif cause.startswith("camera frame recent"):
            cause_suffix = "; frame recent, no usable bucket"
        elif cause == "camera unreachable or blind":
            cause_suffix = "; camera unreachable/blind"
        elif cause.startswith("camera frames arriving too dark"):
            # The camera delivered the whole span; the room was too dark to use it. Saying
            # "unreachable" here hid a working camera (live 2026-12-19 bedroom from 21:03Z).
            cause_suffix = "; frames arriving, too dark to use"
        elif cause.startswith("camera answering but blind"):
            cause_suffix = "; camera answering, blind"
        elif cause.startswith("camera host unreachable"):
            cause_suffix = "; camera host unreachable"
        elif cause.startswith("camera host reachable but has no camera device"):
            cause_suffix = "; camera device unavailable"
        elif cause.startswith("camera delivered rows whose capture or upload failed"):
            cause_suffix = "; rows delivered, capture/upload failed"
        elif cause.startswith("camera delivered rows with no usable frame"):
            cause_suffix = "; rows delivered, no usable frame (mixed causes)"
        else:
            cause_suffix = ""
        act_lines.append("activity %-7s [%s] %s%s%s%s" % (
            "living" if rid == "living_room" else "bedroom", _bar(frac), _age_text(age), verdict, dim, cause_suffix))
    m["status"].extend(act_lines)
    frame_age = _frame_age(act, now)
    room_ages = _room_frame_age(act, now)
    # Name when the activity snapshot behind these ages was built: the producer
    # publishes every ~11 min, so for most of each cycle the snapshot's newest
    # usable frame is older than a capture already in signatures.jsonl (live
    # 2026-01-02 10:21Z: "bedroom 11 min" beside "latest bedroom camera attempt
    # 117 s ago: image captured" on the same pane). Omitted when the stamp is
    # missing or malformed; an unknown run time is not assumed fresh.
    snap_note = ""
    raw_snap = act.get("_generated_utc")
    if isinstance(raw_snap, str) and raw_snap:
        try:
            snap_dt = datetime.datetime.fromisoformat(raw_snap.replace("Z", "+00:00"))
        except ValueError:
            snap_dt = None
        if snap_dt is not None and snap_dt.tzinfo is not None:
            snap_dt = snap_dt.astimezone(datetime.timezone.utc)
            snap_note = " (activity run %s)" % snap_dt.strftime(
                "%H:%MZ" if snap_dt.date() == now.astimezone(datetime.timezone.utc).date()
                else "%m-%d %H:%MZ")
    # Two lines carry all three camera ages: the shared newest frame, each
    # room's last usable frame, and why activity ages lag frame ages. The old
    # four-line form (shared, living, bedroom, bucket note) cost a pane row
    # the core confidence lines needed to survive the 41-row cut.
    if frame_age is None:
        m["status"].append("camera frame UNKNOWN (no dated frame in either room in activity.json)")
    elif not room_ages:
        m["status"].append("camera frame %s old (one room only; see activity below)%s"
                           % (_age_text(frame_age), snap_note))
    else:
        parts = []
        for rid, label in (("living_room", "living-room"), ("bedroom", "bedroom")):
            if rid in room_ages:
                a = room_ages[rid]
                parts.append("%s %s" % (label, "UNKNOWN" if a is None else _age_text(a)))
        # "newest usable frame", not "newest frame": these ages come from the activity
        # producer's kept frames (ok, not dark_flat, luma at or above DARK_LUMA), so a
        # dark-but-arriving camera's latest attempt is newer (live 2026-12-19 05:22Z:
        # the bedroom attempted 2 min ago at luma 4.6 while its kept frame was 8 h old).
        # The attempt line below names the newest attempt; a bare "newest frame"
        # contradicted it and read as a stopped camera.
        m["status"].append("camera frame %s old; newest usable frame: %s%s"
                           % (_age_text(frame_age), ", ".join(parts), snap_note))
    reboot = host_uptime_clause(now, [a for a in room_ages.values()] + [frame_age])
    if reboot:
        m["status"].append(reboot)
    # The bucket-age explainer ("activity age = ...") used to sit here as a
    # core line; demoted to derived_status_lines (2026-12-13) so its row
    # funds the night-prior exposure reserve in _fit_pane. Definitional
    # text, also in docs/outer-windows.md; the cut note names it.
    if phone is None:
        m["status"].append("phone Redmi10 [%s] UNKNOWN (no phones row)" % _bar(None))
    else:
        age = None
        if _num(phone.get("collector_t")) and _num(phone.get("age_s")):
            age = (now.timestamp() - phone["collector_t"]) + phone["age_s"]
        frac = _fresh_fraction(age, PHONE_FRESH_S)
        # Include acceleration status inline so a reader sees if it's missing
        phone_status = phone.get("status", "?")
        accel_state = phone.get("accel_state")
        if accel_state == "verified":
            phone_status += " accel fresh"
        elif accel_state == "unknown":
            phone_status += " accel UNKNOWN"
        lag = phone.get("phone_stamp_lag_s")
        if _num(lag) and 0 <= lag <= 600:
            timing = "host-corrected; phone stamp %.0f s behind host; " % lag
        else:
            timing = ""
        m["status"].append("phone Redmi10 [%s] newest row %s (%sstatus %s)%s%s%s" % (
            _bar(frac), _age_text(age), timing, phone_status,
            peer_delivery_clause(phone.get("peer_delivery")),
            spool_overflow_clause(phone.get("peer_delivery")),
            phone.get("network_clause") or ""))

    # The phone-history line (7d reliability of the newest-row bar above) is
    # derived, not core (2026-12-15): it interprets no other line's verdict,
    # and its core row funded the audio reserve in _fit_pane, the same
    # demotion the activity-age explainer took (2026-12-13). It stays on the
    # model for derived_status_lines to emit; the cut note names it.
    m["phone_history"] = phone_history_line(stability)
    app = (phone or {}).get("note3_body_app") if phone else None
    if isinstance(app, dict) and app.get("status") in ("silent", "unknown"):
        reason = str(app.get("reason") or "no receipt")
        app_state_qualifier = " (app state UNKNOWN)" if app.get("app_state_unknown") is True else ""
        sample_age = (phone or {}).get("note3_sample_age_s")
        if _num(sample_age) and _num((phone or {}).get("collector_t")):
            sample_age += now.timestamp() - phone["collector_t"]
        else:
            sample_age = None
        sample_clause = ""
        if _num(sample_age) and sample_age >= 0:
            sample_age_text = ("%s s" % int(sample_age) if sample_age < 120
                               else _gap_text(sample_age))
            sample_status = (phone or {}).get("note3_sample_status")
            if sample_status == "unknown":
                # A fresh adb-failure row carries no reading (collector status unknown);
                # naming only its age reads as a working sampler beside the silent app.
                sample_reason = str((phone or {}).get("note3_sample_reason") or "")
                prefix = "Note3 sampler row unknown: "
                if sample_reason.startswith(prefix):
                    sample_reason = sample_reason[len(prefix):]
                sample_clause = ("; separate adb sampler tried %s ago: UNKNOWN (%s)"
                                 % (sample_age_text, sample_reason or "no reading"))
            else:
                sample_clause = "; separate adb sampler row %s old" % sample_age_text
        m["status"].append("phone Note3 body app %s%s: %s" % (
            app.get("status"), app_state_qualifier, reason + sample_clause))
    elif app is not None:
        # Live shape (household_collector.note3_body_app): status "live"
        # carries per-channel receipt ages. Name the worst age now so
        # "ok" cannot be read as freshness it never stated -- the bare
        # ok hid the 62.8-day silence before this line learned ages.
        ages = app.get("receipt_age_s") if isinstance(app, dict) else None
        known = [float(v) for v in ages.values() if _num(v)] if isinstance(ages, dict) else []
        if known:
            worst = max(known)
            if _num((phone or {}).get("collector_t")):
                worst += max(0.0, now.timestamp() - phone["collector_t"])
            receipt_text = ("%s s" % int(worst) if worst < 120
                            else _gap_text(worst))
            m["status"].append("phone Note3 body app live (receipt %s old)" % receipt_text)
        else:
            m["status"].append("phone Note3 body app ok")
    elif phone is not None:
        # A phone row with no readable note3.body_app block is missing evidence,
        # never a pass (review finding on release 12918ba48b48).
        m["status"].append("phone Note3 body app UNKNOWN (no body-app reading in the phone row)")
    rssi = ((state or {}).get("rssi") or {}).get("text") or "RSSI UNKNOWN (no rssi state)"
    m["status"].append("rssi " + rssi.replace("rssi (Redmi10): ", "").replace("rssi ", ""))
    m["confidence"] = _map_confidence(m, floor, state)
    m["status"].append("map confidence %s" % m["confidence"]["level"])
    for line in m["confidence"]["why"]:
        m["status"].append("  " + line)
    for person in PEOPLE:
        m["legend"].append(_person_line(person, m))


def _map_confidence(m, floor, state):
    rooms = (floor or {}).get("rooms") or []
    measured = 0
    for r in rooms:
        if isinstance(r, dict) and all(
                isinstance(r.get(k), dict) and r[k].get("provenance") == "measured"
                for k in ("width_m", "depth_m")):
            measured += 1
    doors = [d for d in (floor or {}).get("doors", []) if isinstance(d, dict)]
    door_known = any(isinstance(d.get("position_m"), dict) and _num(d["position_m"].get("value"))
                     for d in doors)
    fresh = sum(1 for p in PEOPLE if (m.get("person", {}).get(p) or {}).get("kind") == "fresh")
    level = "LOW" if measured == 0 else "MEDIUM"
    remaining = len(rooms) - measured
    if measured == 0:
        sizes = "sizes are assumed"
    elif remaining:
        sizes = "%d room size%s still assumed" % (remaining, "" if remaining == 1 else "s")
    else:
        sizes = "all sizes measured"
    if level == "LOW":
        hint = "raise LOW: measure one room's width+depth (labels/doors don't matter)"
    elif remaining:
        hint = ("measure %d more room%s width+depth to finish geometry "
                "(labels/doors don't matter)" % (
                    remaining, "'s" if remaining == 1 else "s'"))
    else:
        hint = "all room sizes measured; labels/doors don't change the level"
    # 2 lines, not 4: the first three facts fit one pane row at MAX_WIDTH and
    # the old 4-line block was what the 41-row cut dropped below the fold.
    why = ["rooms measured %d of %d (%s); door %s; people with a fresh label %d of %d"
           % (measured, len(rooms), sizes, "known" if door_known else "UNKNOWN", fresh, len(PEOPLE)),
           hint]
    return {"level": level, "why": why}


def _label_parts(mk):
    """(date, age_h) of the newest label, or (None, None) when neither is usable.

    map_render publishes label_utc beside age_h. The date is validated before it
    reaches the legend so a malformed timestamp cannot put a wrong day there.
    """
    age = mk.get("age_h")
    age = age if _num(age) else None
    date = None
    lutc = mk.get("label_utc")
    if isinstance(lutc, str):
        try:
            date = datetime.date.fromisoformat(lutc[:10]).isoformat()
        except ValueError:
            date = None
    return date, age


def _person_line(person, m):
    info = (m.get("person") or {}).get(person) or {}
    kind = info.get("kind")
    mk = info.get("marker") or {}
    g = mk.get("guess") or {}
    name = NAMES[person]
    date, age = _label_parts(mk)
    if date is not None and age is not None:
        # Band like the undated branch below: a dated label under 48 h reads
        # in hours, not "0.4d ago" beside the map's hour ages.
        age_txt = ("%.1fd" % (age / 24.0)) if age >= 48 else ("%.1fh" % age)
        dated = "on %s, %s ago" % (date, age_txt)
        # No "on" before the date in the guess clause: at MAX_WIDTH that word is
        # the difference between a guess legend line that fits one pane row and
        # one that wraps (a wrap cost the RSSI status line its row in the cut).
        guess_when = "%s, %s ago" % (date, age_txt)
    elif age is not None:
        dated = ("%.1fd old" % (age / 24.0)) if age >= 48 else ("%s h old" % age)
        guess_when = ("%.1fd ago" % (age / 24.0)) if age >= 48 else ("%.1fh ago" % age)
    elif date is not None:
        dated = "on %s" % date
        # No "on" in the guess clause, as in the dated branch above: at
        # MAX_WIDTH that word is the difference between a legend line that
        # fits one pane row and one that wraps (a wrap cost the RSSI status
        # line its row in the cut).
        guess_when = date
    else:
        dated = guess_when = None

    if kind == "fresh":
        return "%s %s: fresh label, %s, %s" % (LETTER[person], name, ROOM_NAME.get(info["room"], info["room"]), mk.get("why", ""))
    if kind == "guess":
        # A guess only appears without a fresh label (_draw_sprites), so its
        # weight is a heuristic, not a validated probability. age_h belongs to
        # the last label, which may be in a different room from the guess.
        label_room = ROOM_NAME.get(mk.get("room"), mk.get("room"))
        if guess_when is None or not label_room:
            last = "; last label UNKNOWN"
        else:
            last = "; last label %s %s" % (label_room, guess_when)
        # Name the prior's provenance when the renderer's own guess evidence
        # proves it: room_prior returns "hand-set prior ..." for every
        # withheld/rejected/stale learned value and "learned prior ..." only
        # for an adopted hour in use, so "hand-set prior" in the evidence is
        # the deterministic witness that the weight is the hand-set constant,
        # while absent/malformed evidence or a learned value keeps the plain
        # "unvalidated" (never claim hand-set without that witness). Live
        # 2026-12-13: the bedroom night gate was rejected on held-out Brier
        # (learned 0.227 vs hand-set 0.222) yet the legend read only
        # "40% unvalidated", and the derived rejection line sat in the pane
        # cut. The longer suffix must not wrap the legend line: at
        # MAX_WIDTH a wrap costs a pane row and evicts a reserved derived
        # row, so an over-wide line first shortens "; last label" to
        # "; label", and only if that still overflows falls back to the
        # shorter "(40% hand-set)" suffix. Live 2026-12-13 05:07Z: both
        # guesses carried the same hand-set-withheld evidence, yet Ilya
        # read "(40% hand-set, unvalidated)" (95 chars) while Rozalia's
        # kitchen_stall line (104 chars) silently dropped ", unvalidated"
        # -- the same provenance read as validated for one person only
        # because her label room is longer. Dropping "last" (5 chars)
        # keeps both facts at 99 chars.
        evidence = g.get("evidence")
        prior_kind = _prior_kind(evidence)
        # A learned daytime value is validated against a camera-motion target,
        # not a person's room. The generic "unvalidated" suffix obscures that
        # distinction: the prior itself passed held-out scoring while occupancy
        # remains UNKNOWN. Keep the source and non-occupancy caveat in the line
        # people read, retaining the stale label's room, date and age. Witness
        # the kind off the weight's own phrase: a refused gate's evidence cites
        # learned numbers in its reason but the weight kept is the room level.
        learned_motion_proxy = prior_kind == "learned-hour"
        if learned_motion_proxy and date is not None and age is not None:
            prox_age = ("%.1fd" % (age / 24.0)) if age >= 48 else ("%.1fh" % age)
            return ("%s %s: learned hour prior: %s %d%%; not occupancy; "
                    "label %s %s %s"
                    % (LETTER[person], name, ROOM_NAME.get(info["room"], info["room"]),
                       round(g.get("confidence", 0) * 100), label_room,
                       date, prox_age))
        if prior_kind == "hand-set":
            suffix = "hand-set, unvalidated"
            short_suffix = "hand-set"
        elif prior_kind == "room-level":
            # A refused gate keeps the window's measured level (adopted but no
            # hour cell in use); name it "room level" so the legend does not
            # read as an unvalidated guess and does not hide the refusal.
            # Said as a rate, not a chance: the same room-level number is
            # the guess for everyone, so "53% room level" read as a personal
            # probability (live 2027-01-02: Ilya and Rozalia both showed 53%).
            suffix = "room activity rate"
            short_suffix = "room activity rate"
        else:
            suffix = "unvalidated"
            short_suffix = suffix
        guess_room = ROOM_NAME.get(info["room"], info["room"])
        pct = round(g.get("confidence", 0) * 100)
        line = "%s %s: guess %s (%d%% %s)%s" % (
            LETTER[person], name, guess_room, pct, suffix, last)
        if len(line) > MAX_WIDTH:
            # Cheaper shortening first: "; last label" -> "; label" keeps
            # both provenance and unvalidated facts (live Rozalia 104->99).
            short_last = last.replace("; last label", "; label", 1) if last.startswith("; last label") else last
            line = "%s %s: guess %s (%d%% %s)%s" % (
                LETTER[person], name, guess_room, pct, suffix, short_last)
            if len(line) > MAX_WIDTH:
                # Over-wide fallback: shorten rather than wrap and evict a row.
                line = "%s %s: guess %s (%d%% %s)%s" % (
                    LETTER[person], name, guess_room, pct, short_suffix, last)
        return line
    if kind is None and ghost_stale(mk) and isinstance(mk.get("room"), str) and mk.get("room"):
        raw_room = mk.get("room")
        if raw_room in UNDRAWN_ROOM_NAME:
            label_room, extra = UNDRAWN_ROOM_NAME[raw_room], " (not drawn)"
        else:
            label_room, extra = ROOM_NAME.get(raw_room, raw_room), ""
        when = "" if dated is None else " " + dated
        return "? %s: UNKNOWN, last label %s%s%s; too old to place" % (name, label_room, extra, when)
    if kind == "ghost":
        when = "" if dated is None else " (label %s)" % dated
        return "? %s: UNKNOWN, last known %s%s" % (name, ROOM_NAME.get(info["room"], info["room"]), when)
    # A marker can name a room the floorplan does not draw. It has no sprite,
    # but a place is still recorded: say which one, never "no place recorded".
    room = mk.get("room")
    if isinstance(room, str) and room:
        shown = UNDRAWN_ROOM_NAME.get(room, room)
        if mk.get("confidence") in ("medium", "low"):
            return "%s: fresh label in %s (not drawn on this map)" % (name, shown)
        when = "" if dated is None else "; label %s" % dated
        return "? %s: UNKNOWN, last known %s (not drawn on this map%s)" % (name, shown, when)
    return "%s: no place recorded (UNKNOWN)" % name


def _grid_bounds(m):
    cells = list(m["cells"]) + list(m.get("walls", set())) + [s[0] for s in m["sprites"]]
    if not cells:
        return 0, 0, 0, 0
    xs = [c[0] for c in cells]
    ys = [c[1] for c in cells]
    return min(xs) - 1, min(ys) - 1, max(xs) + 1, max(ys) + 1


def _render_rows(m, plain):
    chars = CHARS["plain" if plain else "uni"]
    walls = m.get("walls", set())
    wallstyle = m.get("wallstyle", {})
    labels = m.get("labels", {})
    sprites = {c: (ch, st, p) for c, ch, st, p in m["sprites"]}
    x0, y0, x1, y1 = _grid_bounds(m)
    rows = []
    for cy in range(y0, y1 + 1):
        row = []
        for cx in range(x0, x1 + 1):
            cell = (cx, cy)
            if cell in sprites:
                ch, style, _ = sprites[cell]
                row.append((ch, style))
            elif cell in labels:
                row.append((labels[cell], "label"))
            elif cell in m["cells"]:
                ch, style = m["cells"][cell]
                if style == "door":
                    row.append((chars["door"], "door"))
                elif style == "window":
                    row.append((ch, "window"))
                elif style == "hatch":
                    row.append((chars["hatch"], "hatch"))
                elif style == "floor":
                    row.append((chars["floor"], "floor"))
                elif style == "furniture":
                    row.append((ch, "furniture"))
                else:
                    row.append((ch, style))
            elif cell in walls:
                row.append((_wall_char(walls, cell, chars, wallstyle.get(cell, "wall")),
                            wallstyle.get(cell, "wall")))
            else:
                row.append((chars["blank"], "blank"))
        rows.append(row)
    return rows


def _wall_char(walls, cell, chars, style):
    cx, cy = cell
    up = (cx, cy - 1) in walls
    down = (cx, cy + 1) in walls
    left = (cx - 1, cy) in walls
    right = (cx + 1, cy) in walls
    h, v = left or right, up or down
    if h and not v:
        return chars["dh"] if style == "dashed" else chars["h"]
    if v and not h:
        return chars["dv"] if style == "dashed" else chars["v"]
    if not h and not v:
        return chars["h"]
    if up and down and left and right:
        return chars["x"]
    if down and right and not up and not left:
        return chars["tl"]
    if down and left and not up and not right:
        return chars["tr"]
    if up and right and not down and not left:
        return chars["bl"]
    if up and left and not down and not right:
        return chars["br"]
    if up and down and right:
        return chars["l"]
    if up and down and left:
        return chars["r"]
    if left and right and down:
        return chars["t"]
    return chars["b"]


def _paint(ch, style, color):
    if not color or style in ("blank",):
        return ch
    code = SGR.get(style)
    if not code or code == "0":
        return ch
    return "\x1b[%sm%s\x1b[0m" % (code, ch)


def map_rows(model, color=False):
    """Map rows only (no legend), as strings of at most the map width."""
    rows = _render_rows(model, plain=not color)
    out = []
    for row in rows:
        text = "".join(_paint(ch, st, color) for ch, st in row).rstrip()
        out.append(text)
    return out


def frame(model, now, color=False):
    """The whole frame: banner, map, legend and status strip, every line at most MAX_WIDTH."""
    lines = ["SENSES MAP  apartment, best guess (%s)" % now.strftime("%Y-%m-%d %H:%MZ")]
    lines.extend(model.get("banner") or [])
    mrows = map_rows(model, color)
    while mrows and not mrows[0].strip():
        mrows.pop(0)
    while mrows and not mrows[-1].strip():
        mrows.pop()
    lines.extend(mrows)
    lines.append("+-- status " + "-" * 60)
    for s in model["status"]:
        lines.extend(textwrap.wrap(s, MAX_WIDTH - 4, subsequent_indent="    ") or [""])
    lines.append("+-- legend " + "-" * 60)
    lines.append("solid = measured, dashed = assumed geometry; ? = unknown")
    for s in model["legend"]:
        lines.extend(textwrap.wrap(s, MAX_WIDTH, subsequent_indent="  ") or [""])
    out = []
    for line in lines:
        out.append(line if len(line) <= MAX_WIDTH or color else line[:MAX_WIDTH])
    return "\n".join(_fit_pane(out, lines)).rstrip() + "\n"


PANE_ROWS = 41  # the live outer pane is 192x42; the golden fixture frame is 40 rows


# Clause labels of the derived status lines. A shown row must not end on one
# whose values are cut away: live 2026-12-15 22:10Z the night reserve's
# second row ended `... activity 0.004; darkest` while the next row held
# `near-ties, 02/04Z 18`. Each label is only ever printed with a value after
# it, and a trailing headless label adds nothing to the row that holds it, so
# the label is trimmed (the row, and any caveat on it, stays) and the cut
# note still counts the rows it named.
# The vantages tail joins with ", " (", median 37s", ", hole 11 min to
# 04:12Z"), missed by the "; " rule: live HEAD frame 2026-12-16 04:49Z
# ended `...100% fresh, median` with the value cut away.
DERIVED_LABELS = ("darkest", "quietest", "near-ties", "window mean luma", "median", "hole")


def _whole_clauses(rows):
    """Trim a trailing clause label (or dangling separator) from the last shown row.

    Live pinned frame 2026-12-16 08:09Z wrapped note3's parenthetical between
    `100% fresh,` and `median <v>`, so the cut row ended on a bare comma no
    label rule caught. A row of prose never legitimately ends on `,` or `;`.
    A row that ends inside an unclosed parenthetical (`fresh share UNKNOWN (no`)
    shows a reader half a clause with no closing value, so an open `(` is
    trimmed back to its opening too, leaving the clause whole and the cut note
    to account for the dropped rows.
    """
    rows = list(rows)
    if rows:
        tail = rows[-1].rstrip()
        for label in DERIVED_LABELS:
            for sep in ("; ", ", "):
                end = sep + label
                if tail.endswith(end):
                    rows[-1] = tail[:-len(end)]
                    return rows
        stripped = tail.rstrip(",; ")
        if stripped != tail:
            rows[-1] = stripped
        if tail.count("(") > tail.count(")"):
            cut = tail.rfind("(")
            rows[-1] = tail[:cut].rstrip(" ;,")
    return rows


_VANTAGE_VERDICT_RE = re.compile(
    r"(?:^|[:;]\s*)(redmi10|router-station|note3)\s+"
    r"(UNAVAILABLE|UNKNOWN|current|past|stale)(?:\s+([^\s;(]+))?")


def _compact_vantages_row(rows):
    """One-row summary naming every vantage's verdict, for a pane row budget
    smaller than the number of vantage starts.

    The wrapped vantages block normally keeps one row per vantage start so
    all three names survive the cut. When the pane leaves fewer rows than
    starts (live 2026-12-25 22:41Z: one derived row), keeping only the first
    start showed `redmi10 UNKNOWN; no usable poll for 4.0d; fresh share
    UNKNOWN` and silently dropped router-station (current and fresh) and
    note3, reading as if all RSSI sight were dead. Keep each vantage's name
    and verdict, plus its age token or the `no usable poll for X` gap after
    an UNKNOWN/UNAVAILABLE verdict, on one row. Returns None when no vantage
    parses, so the caller keeps the ordinary row selection.
    """
    full = " ".join(row.strip() for row in rows)
    matches = list(_VANTAGE_VERDICT_RE.finditer(full))
    found = {}
    for i, m in enumerate(matches):
        name, verdict, age = m.group(1), m.group(2), m.group(3)
        if name in found:
            continue
        head = verdict
        if age:
            head += " " + age
        elif verdict in ("UNKNOWN", "UNAVAILABLE"):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(full)
            gap = re.search(r"no usable poll for\s+([0-9.]+\s*[a-z]+)", full[m.end():end])
            if gap:
                head += " " + gap.group(1)
        found[name] = head
    if not found:
        return None
    row = "rssi vantages: " + "; ".join(
        "%s %s" % (name, found[name])
        for name in ("redmi10", "router-station", "note3") if name in found)
    return row if len(row) <= MAX_WIDTH else None


def _clause_prefix(line, width=MAX_WIDTH):
    """Longest whole-clause prefix of a semicolon-separated status line within width.

    The reserved first row of a wrapped block must not end mid-clause when the
    wrap splits inside a clause (live 2026-12-16 13:57Z: the audio row ended
    "dropped at the energy" and the unheard-minutes clause on row 2 was cut
    entirely). Clauses are joined with "; " and kept whole in order; a clause
    longer than width is never split here (the caller keeps the wrapped row).
    """
    parts = line.split("; ")
    prefix = parts[0]
    if len(prefix) > width:
        return None
    for part in parts[1:]:
        candidate = prefix + "; " + part
        if len(candidate) > width:
            break
        prefix = candidate
    return prefix


def _night_reserve_rows(block):
    """Rows of a wrapped night-prior block the pane must keep for its named facts.

    Row 1 carries the verdict and the darkest/quietest hour; the pooled-exposure
    caveat wraps onto row 2. The bedroom camera-unavailable share can run past
    that (live shape 2026-12-16: `bedroom camera 59%` on row 2, `unavailable)`
    on row 3), so a fixed two-row reserve showed the share half cut -- the one
    clause that says how much of the night went unobserved. Reserve through the
    row that completes the share. The clause after it (`window mean luma 38,
    activity 0.004`) is also read, and wraps onto a further row, so with the
    camera share present the whole block is reserved (2026-12-16 17:40Z: the
    `0.004` value fell below a share-only reserve and was cut).
    """
    if not block:
        return 0
    rows = 2 if any("pooled median" in r for r in block) else 1
    if any("bedroom" in r and "camera" in r for r in block):
        rows = len(block)
    return min(rows, len(block))


def _fit_pane(out, logical):
    """Fit the frame to PANE_ROWS rows, keeping the tile map and the legend.

    The live frame ran 83 rows (2026-12-12 09:47Z): the tile map itself
    scrolled off the pane and only the status tail was visible. The expendable
    rows are the derived-detail status lines (night prior, quiet hours,
    learned priors, camera supply/bias, audio, phone outages, vantages,
    acceleration) -- everything appended after the core model status. They are
    are cut in list order (the order in derived_status_lines), the dropped
    run replaced by one named omission. The core
    status (time, activity, camera ages, phone, confidence why) and the whole
    legend always survive when the derived-detail rows are the only overflow;
    when even head plus legend overflow, the fallback keeps whole wrapped
    blocks from the end of core status (including the trailing map-confidence
    block) and names the dropped rows, so a wrapped line is never sliced
    mid-clause.
    """
    if len(out) <= PANE_ROWS:
        return out
    # Locate the legend block and the status header in the rendered lines.
    legend_at = next((i for i, r in enumerate(out) if r.startswith("+-- legend")), None)
    status_at = next((i for i, r in enumerate(out) if r.startswith("+-- status")), None)
    if legend_at is None or status_at is None:
        return out[:PANE_ROWS]
    # The core status ends where the first derived line begins: the first
    # logical status line that is not part of the core model. Core lines are
    # those _status built (time/activity/camera/phone/confidence); derived
    # lines are appended after them in model_from_site. In rendered rows the
    # boundary is the "rssi vantages" line, first among the derived lines.
    derived_at = next((i for i, r in enumerate(out)
                       if i > status_at and r.startswith("rssi vantages")), None)
    if derived_at is None:
        # No derived block to shrink: head/tail cut around the gap.
        head = out[:status_at + 1]
        tail = out[legend_at:]
        core = out[status_at + 1:legend_at]
        budget = PANE_ROWS - len(head) - len(tail) - 1
        if budget < 0:
            return (head + tail)[:PANE_ROWS]
        cut = len(core) - budget
        note = "+-- %d more status rows cut to fit the pane" % cut
        return head + core[:budget] + [note] + tail
    head = out[:derived_at]          # banner, tiles, status header, core status (+ any blank)
    derived = out[derived_at:legend_at]
    tail = out[legend_at:]           # legend header + entries (never cut)
    budget = PANE_ROWS - len(head) - len(tail) - 1
    if budget < 0:
        # Even head+legend overflow: keep the trailing map-confidence block
        # plus whole wrapped core blocks from its end that fit, naming the
        # dropped row count, instead of silently dropping confidence/RSSI/Note3
        # below the fold or slicing a wrapped line mid-clause.
        head_n = status_at + 1
        core = out[head_n:derived_at]
        content = max(0, PANE_ROWS - head_n - len(tail) - 1)
        conf_at = next((i for i, r in enumerate(core)
                        if r.startswith("map confidence")), None)
        pre = core[:conf_at] if conf_at is not None else core
        conf_block = core[conf_at:] if conf_at is not None else []
        kept_head, kept_conf, val_rows = [], [], []
        room = content
        if conf_block:
            if len(conf_block) >= room:
                kept_conf = conf_block[-room:] if room > 0 else []
                room = 0
            else:
                kept_conf = conf_block
                room -= len(conf_block)
        for prefix in ("rssi vantages", "latest bedroom camera attempt"):
            if room <= 0:
                break
            at = next((i for i, r in enumerate(derived)
                       if r.startswith(prefix)), None)
            if at is None:
                continue
            block = [derived[at]]
            j = at + 1
            while j < len(derived) and derived[j].startswith("    "):
                block.append(derived[j])
                j += 1
            if prefix == "rssi vantages":
                compact = _compact_vantages_row(block)
                if compact is not None:
                    val_rows.append(compact)
                else:
                    val_rows.append(_whole_clauses([block[0]])[0])
            else:
                val_rows.append(_whole_clauses([block[0]])[0])
            room -= 1
        # Keep whole wrapped blocks from the end of the pre-confidence core
        # when the row budget is short. A raw row slice splits a wrapped
        # status line mid-clause (live 2026-12-26 17:16Z: the rssi-motion line
        # ended `... buckets (239` and lost the active count, RSSI age and 60m
        # companion state; the cut dropped its last row instead of a complete
        # earlier block). When that drops a room-activity block (the primary
        # camera reading; live 2026-12-27 03:18Z both were hidden while the
        # frame line said `newest usable frame`), reserve it by shortening the
        # longest kept block to its largest clean whole-clause prefix, never
        # touching the rssi-motion block whose last row carries the 60m state.
        blocks, cur = [], []
        for row in pre:
            if row.startswith("    ") and cur:
                cur.append(row)
            else:
                if cur:
                    blocks.append(cur)
                cur = [row]
        if cur:
            blocks.append(cur)

        def _clean_shorter(block):
            """Largest clean whole-clause prefix shorter than ``block``, or None."""
            for n in range(len(block) - 1, 0, -1):
                rows = _whole_clauses(block[:n])
                last = rows[-1].rstrip()
                if not last:
                    continue
                if last != block[n - 1].rstrip() or last[-1] in ".)]:!":
                    return rows
            return None

        chosen = {}
        for i in range(len(blocks) - 1, -1, -1):
            block = blocks[i]
            if len(block) > room:
                break
            chosen[i] = list(block)
            room -= len(block)
        for i, block in enumerate(blocks):
            if i in chosen or not block[0].startswith(("activity living", "activity bedroom")):
                continue
            want = list(block)
            while len(want) > room:
                target = None
                for j in sorted(chosen, key=lambda k: -len(chosen[k])):
                    if chosen[j][0].startswith("rssi-motion"):
                        continue
                    shorter = _clean_shorter(chosen[j])
                    if shorter:
                        target = (j, shorter)
                        break
                if target is None:
                    want = (_clean_shorter(want) if len(want) > 1
                            else _whole_clauses([want[0]])[:1]) or want
                    break
                j, shorter = target
                room += len(chosen[j]) - len(shorter)
                chosen[j] = shorter
            if len(want) <= room:
                chosen[i] = want
                room -= len(want)
        kept_head = [row for i in sorted(chosen) for row in chosen[i]]
        cut = (len(core) + len(derived) - len(kept_head) - len(kept_conf)
               - len(val_rows))
        kept = kept_head
        if cut > 0:
            note = "+-- %d more status rows cut to fit the pane" % cut
            kept = kept + [note]
        kept = kept + kept_conf + val_rows
        return out[:head_n] + kept + tail[:max(0, PANE_ROWS - head_n - len(kept))]
    if budget >= len(derived):
        return out
    # Sensor-validity lines (vantages, bedroom attempt) outrank the daily
    # patterns. Live 16:19Z the budget was 3 rows: vantages alone (3 wrapped
    # rows) consumed it, so the attempt line never showed even after being
    # promoted second. Reserve the attempt block whole first (1 row when
    # captured, a few when failing with its cause clauses), then vantages
    # rows in order up to the budget, then remaining blocks whole. Splitting
    # vantages tail loses its last clause; losing the attempt line loses the
    # camera verdict entirely, so the attempt block wins the reserve.
    # The night-prior verdict is reserved next as its FIRST row only: it is
    # the validity evidence for the bedroom guess the legend shows, and at
    # the live budget (4 rows: attempt 1 + vantages 2 + note, 2026-12-13
    # 00:06Z) it was cut whole while vantages filled the room. Its first
    # wrapped row carries the verdict and the darkest/quietest hour; the
    # window-mean and one-room scope clauses fall to the named cut, which
    # the note still lists. Reserving it whole would push the router's
    # "current" clause (vantages row 2) below the cut instead.
    def _block_at(rows, start):
        block = [rows[start]]
        j = start + 1
        while j < len(rows) and rows[j].startswith("    "):
            block.append(rows[j])
            j += 1
        return block
    attempt_at = next((i for i, r in enumerate(derived)
                       if r.startswith("latest bedroom camera attempt")), None)
    shown = []
    if attempt_at is not None:
        block = _block_at(derived, attempt_at)
        # Keep the attempt whole when it fits; if its wrapped block alone
        # exceeds the budget, keep its first row (verdict + age) rather
        # than losing the line entirely to the vantages prefix.
        # Live 2026-12-16 01:06Z: the failing-upload attempt wraps to 3
        # rows (cause + `no answer for` + host/probe/last-usable clauses),
        # taking 3 of the 6-row budget whole; vantages starts (3) took
        # the rest, so the audio and night reserves fell whole and the
        # pane said nothing about the living-room listener. When the
        # whole block would leave no room for a present audio block,
        # show the verdict rows only (through the row carrying
        # `no answer for`, at most 2) with a dangling-clause trim; the
        # attempt tail falls to the named cut. The saved twin keeps the
        # full line: this is a pane-row allocation, not a producer cut.
        shown = list(block[:budget]) if budget > 0 else []
        if len(block) > 2 and budget > 0:
            _rest_rows = [r for i, r in enumerate(derived)
                          if not (attempt_at <= i < attempt_at + len(block))]
            _has_audio = any(r.startswith("audio livingroom") for r in _rest_rows)
            _has_night = any(r.startswith("night prior") for r in _rest_rows)
            _need = (len(block) + 3 + (1 if _has_audio else 0)
                     + (1 if _has_night else 0))
            if (_has_audio or _has_night) and _need > budget:
                verdict_rows = next((k + 1 for k, r in enumerate(block)
                                     if "no answer for" in r), 2)
                verdict_rows = max(1, min(verdict_rows, 2, budget))
                shown = _whole_clauses(block[:verdict_rows])
                if shown and "; " in shown[-1]:
                    shown[-1] = shown[-1][: shown[-1].rfind("; ")].rstrip()
                if shown and (sum(r.count("(") for r in shown)
                              > sum(r.count(")") for r in shown)):
                    shown[-1] += ")"
        # Live 2026-12-25 05:19Z: head 29 + legend 9 + cut note leaves a
        # 2-row budget; the failing-upload attempt block is 2 rows and
        # greedy fill consumes both, so rssi vantages (sensor-validity
        # evidence, first derived line) shows zero rows and a reader
        # cannot tell which RSSI path is dead. When the attempt alone
        # would eat the whole budget, cap it to one verdict row so
        # vantage's first row still survives above the cut; the attempt
        # tail falls to the named cut rather than being silently dropped.
        # This must run for a 2-row attempt too (len(block) >= budget),
        # not only the >2-row failing shape the trims above handle.
        vantage_at2 = next((i for i, r in enumerate(derived)
                            if r.startswith("rssi vantages")), None)
        if vantage_at2 is not None and budget > 0 and len(block) >= budget:
            shown = _whole_clauses(block[:1])
            if shown and "; " in shown[-1]:
                shown[-1] = shown[-1][: shown[-1].rfind("; ")].rstrip()
    room = budget - len(shown)
    # Fill vantages first (next validity line), in row order, then the
    # remaining derived blocks whole in order. The audio and night
    # first-row reserves below must be priced in BEFORE this fill: at
    # the live 4-row budget (attempt 1 + a 3-row vantages block, the
    # note3 vantage having lengthened the clause past 2 rows) a greedy
    # fill consumed the whole room and neither reserve could fire, so
    # the pane truncated vantages mid-clause and showed no audio line
    # at all (live 2026-12-15 14:57Z). Cap the vantages take at the
    # room left after both reserves, keeping at least its first row:
    # the reserves' verdict rows outrank the vantages tail, which the
    # cut note names. With no audio/night block present the cap is the
    # full block, unchanged.
    rest = [r for i, r in enumerate(derived)
            if attempt_at is None or not (attempt_at <= i < attempt_at + len(_block_at(derived, attempt_at)))]
    vantage_at = next((i for i, r in enumerate(rest) if r.startswith("rssi vantages")), None)
    audio_at = next((i for i, r in enumerate(rest)
                     if r.startswith("audio livingroom")), None)
    audio_reserve = 1 if audio_at is not None else 0
    night_at = next((i for i, r in enumerate(rest) if r.startswith("night prior")), None)
    night_rows = 0
    if night_at is not None:
        night_rows = _night_reserve_rows(_block_at(rest, night_at))
    if vantage_at is not None and room > 0:
        vblock = _block_at(rest, vantage_at)
        vlen = len(vblock)
        # A sequential prefix can spend the whole vantages cap on the
        # first vantage's tail and cut the last vantage whole (live
        # 2026-12-15 16:25Z: 4-row clause, 2 rows shown -- router cut
        # mid-parenthetical, the only live vantage note3 invisible).
        # Reserve one wrapped row per vantage present -- the row
        # carrying its name. The starts are priced at the original cap
        # (room minus audio and both night rows); only when more starts
        # than that cap exist do they expand into the night-prior
        # second (pooled) row, keeping its first row. Remaining room
        # fills other vantages rows in order, so a fitting block still
        # shows whole. Display stays in block order.
        starts = []
        for name in ("redmi10", "router-station", "note3"):
            hit = next((k for k, r in enumerate(vblock) if name in r), None)
            if hit is not None:
                starts.append(hit)
        starts = sorted(set(starts)) or [0]
        orig_cap = max(1, room - audio_reserve - night_rows)
        expanded_cap = max(1, room - audio_reserve - (1 if night_rows else 0))
        cap = orig_cap if len(starts) <= orig_cap else expanded_cap
        # Live 2026-12-16 00:53Z: the attempt block took 3 of the 6-row
        # budget, leaving room=3; even the expanded cap was 1, so only
        # the redmi10 start showed while router-station/note3 (both
        # current) vanished whole behind the audio+night first rows.
        # When starts still exceed the expanded cap, they outrank those
        # reserves: cap expands to len(starts) (bounded by room and
        # vlen), and the audio/night reserves then find no room and
        # fall to the named cut.
        # Live 2026-12-16 01:06Z: with the attempt capped at its verdict
        # rows (see above), room=4 and three starts fit the room whole,
        # but the unbounded expansion still consumed the audio row.
        # When the starts fit inside room-audio, bound the expansion
        # there instead: every vantage start plus the audio verdict
        # survive, and only the night-prior rows fall to the named cut.
        # When they do not fit even there, the 00:53Z rule stands and a
        # vantage start outranks the audio row.
        if len(starts) > cap:
            bound = room - audio_reserve
            if audio_reserve and len(starts) <= bound:
                cap = min(len(starts), bound, vlen)
            else:
                cap = min(len(starts), room, vlen)
        compact = _compact_vantages_row(vblock) if len(starts) > room else None
        if compact is not None:
            shown.append(compact)
            room -= 1
            rest = rest[:vantage_at] + rest[vantage_at + vlen:]
        else:
            picked = list(starts[:cap])
            for k in range(vlen):
                if len(picked) >= cap:
                    break
                if k not in picked:
                    picked.append(k)
            take = _whole_clauses([vblock[k] for k in sorted(picked)])
            shown.extend(take)
            room -= len(take)
            rest = rest[:vantage_at] + rest[vantage_at + vlen:]
    j = 0
    # Reserve the living-room audio verdict's first row after the night
    # reserve (live 2026-12-15 11:03Z: the line sat 12th in derived order
    # and the pane cut it whole -- "35 derived rows cut ... audio" -- so
    # the senses window said nothing about the listener that woke the
    # audio-hint signal that morning). Row 1 carries speech age + listener
    # row age; the dropped-gate/hints clauses wrap to rows 2-3 and fall to
    # the named cut, the same first-row reserve the night verdict takes.
    # The phone-history demotion (core -> derived) funds this row.
    audio_at = next((i for i, r in enumerate(rest)
                     if r.startswith("audio livingroom")), None)
    represented_audio = []
    if audio_at is not None and room > 0:
        block = _block_at(rest, audio_at)
        first = block[0]
        if len(block) > 1:
            full = " ".join([block[0]] + [r.strip() for r in block[1:]])
            whole = _clause_prefix(full, MAX_WIDTH)
            if whole:
                first = whole
                if whole == full:
                    # The reserved row now contains the complete wrapped
                    # audio block. Keep the original rows out of cut-note
                    # classification; comparing them to this rewritten row
                    # falsely reports audio as cut.
                    represented_audio = block
        shown.append(first)
        room -= 1
        rest = rest[:audio_at] + rest[audio_at + len(block):]
    # Reserve the night-prior verdict after vantages. Its first wrapped
    # row carries the verdict; when the pooled-exposure caveat is present
    # it wraps to the second row (live 2026-12-13: "(pooled median; 91% of
    # rows living room)" sat on row 2 while only row 1 was reserved, so
    # the 97f00ccea fix was invisible in the pane). Reserve both rows in
    # that case, and through the row that completes the bedroom camera
    # share when it runs to a third. night_rows was priced into the
    # vantages cap above, so this takes exactly the reserved rows when the
    # room allows.
    night_at = next((i for i, r in enumerate(rest) if r.startswith("night prior")), None)
    night_rows = 0
    if night_at is not None:
        night_rows = _night_reserve_rows(_block_at(rest, night_at))
    if night_at is not None and room > 0:
        take_night = min(night_rows, room)
        night_shown = _whole_clauses(rest[night_at:night_at + take_night])
        if take_night < night_rows and night_shown:
            # Live 2026-12-16 18:13Z: with the budget at 7 rows only the first
            # night row fit and it ended `quietest 03Z activity 0.003 (pooled`,
            # an open caveat whose values sit on the cut rows. Drop the unclosed
            # parenthetical; earlier closed clauses on the row stay whole.
            last = night_shown[-1]
            if last.count("(") > last.count(")"):
                open_at = last.rfind("(")
                if open_at > 0:
                    night_shown[-1] = last[:open_at].rstrip(" ;,")
        shown.extend(night_shown)
        room -= take_night
        rest = rest[:night_at] + rest[night_at + take_night:]
    # Reserve the living-room day-prior verdict when it carries an
    # unconfirmed clustered margin (2026-12-14 20:44Z live: 4 wrapped
    # rows, both caveats on rows 3-4, budget spent entirely on attempt +
    # vantages + night-prior, so the line was cut whole while the cut
    # note named "priors"). The caveat must not displace the validity
    # rows above: it takes room only after attempt, vantages and the
    # night reserve, and only when a clustered clause is present.
    # Keep row 0 (adopted + counts) plus every row from the first row
    # carrying "clustered by date" on, so a reader sees the verdict and
    # its caveat, never a bare "(t ...)" tail. Rows between are named
    # in the cut count.
    day_at = next((i for i, r in enumerate(rest)
                   if r.startswith("learned day prior")), None)
    if day_at is not None and room > 0:
        block = _block_at(rest, day_at)
        caveat_at = next((k for k, r in enumerate(block)
                          if "clustered by date" in r), None)
        if caveat_at is not None:
            keep = block[caveat_at:] if caveat_at == 0 else [block[0]] + block[caveat_at:]
            if len(keep) <= room:
                shown.extend(keep)
                room -= len(keep)
                rest = rest[:day_at] + rest[day_at + len(block):]
    while j < len(rest) and room > 0:
        block = _block_at(rest, j)
        if len(block) > room:
            break
        shown.extend(block)
        room -= len(block)
        j += len(block)
    if len(shown) > budget:
        shown = derived[:budget]
    cut = len(derived) - len(shown)
    # The named list must fit MAX_WIDTH whole: at 102 chars the old list
    # ("... audio, outages") was clipped mid-parenthetical and the reader
    # never learned the end of it (2026-12-12 live pane). Cut counts are
    # always 2-digit here (derived total < 100 rows), so the 100-char
    # form below fits whole; keep it that way when adding sections.
    # The unit is ROWS, not logical lines: `derived`/`shown` are wrapped
    # rows (live 15:44Z: 15 logical derived lines = 41 wrapped rows, 6
    # shown, so 35 rows cut; the old "35 derived lines" claimed more
    # lines were cut than exist). Partially-shown lines are in the list
    # because their unshown tails are among the cut rows.
    _sections = (
        ("night prior", ("night prior",)),
        ("priors", ("learned ",)),
        ("cameras", ("camera ", "latest bedroom camera attempt", "bedroom quietest")),
        ("audio", ("audio livingroom",)),
        ("phones", ("phone ",)),
        ("activity age", ("activity age",)),
    )
    _unshown = list(derived)
    for _row in represented_audio:
        if _row in _unshown:
            _unshown.remove(_row)
    for _row in shown:
        if _row in _unshown:
            _unshown.remove(_row)
    _named = [name for name, _pfx in _sections
              if any(r.startswith(_pfx) for r in _unshown)]
    if not _named:
        # Fallback: sections with no shown row at all (absent or cut whole).
        # A section shown whole must never be named here either (live
        # 2026-12-16: audio reserved whole, only generic rows cut, and the
        # old full-list fallback named audio).
        _named = [name for name, _pfx in _sections
                  if not any(r.startswith(_pfx) for r in shown)]
    note = "+-- %d derived rows cut to fit the pane" % cut
    if _named:
        note += " (%s)" % ", ".join(_named)
    return head + shown + [note[:MAX_WIDTH]] + tail


def _curve_at(site, name, now):
    """Read a site-home curve and its file age; missing or malformed is UNKNOWN."""
    path = os.path.join(site, "spatial", "work", "household", name)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data, max(0.0, now.timestamp() - os.path.getmtime(path))
    except (OSError, ValueError):
        return None, None


def _luma_by_hour(daylight):
    rooms = daylight.get("rooms") if isinstance(daylight, dict) else None
    info = rooms.get("living room") if isinstance(rooms, dict) else None
    hours = info.get("hours") if isinstance(info, dict) else None
    if not isinstance(hours, dict):
        return {}
    out = {}
    for key, entry in hours.items():
        if not isinstance(key, str) or not key.isdigit() or not isinstance(entry, dict):
            continue
        hour, luma, samples = int(key), entry.get("median_luma"), entry.get("samples")
        if (0 <= hour <= 23 and isinstance(luma, (int, float)) and isinstance(samples, (int, float))
                and samples >= NIGHT_MIN_SAMPLES):
            out[hour] = luma
    return out


def _activity_by_hour(activity):
    """Activity per UTC hour, pooled over every room the curve reports.

    Returns (hours, sources, rows, counted): sources[hour] is the set of rooms that
    contributed a bucket, rows[hour] how many buckets each room wrote, counted[hour] how
    many of a hour's buckets the median rests on. A single-room hour is named at the call
    site, because a quiet hour can then rest on the one room whose camera happens to be
    reachable rather than on the whole apartment. The pooled median weights every row
    equally, so a room that wrote more rows pulls the hour toward its own activity; rows
    is what lets the call site say whose hour it is.

    A bucket whose pairs are all dim (post-fix: ``dim_pairs`` present, no
    measurable ``frame_pairs``) carries no activity and is skipped above. A
    bucket with some dim pairs but measurable pairs rests on measurable pairs
    even when its mean luma sits under DIM_LUMA, so it stays in post-fix. Only
    pre-fix buckets (no ``dim_pairs`` key) are dropped on mean luma: their
    activity may rest on dim pairs.
    """
    rooms = activity.get("rooms") if isinstance(activity, dict) else None
    if not isinstance(rooms, dict):
        return {}, {}, {}, {}
    by_hour, sources, rows = {}, {}, {}
    for room, info in rooms.items():
        buckets = info.get("buckets") if isinstance(info, dict) else None
        if not isinstance(buckets, list):
            continue
        for b in buckets:
            if not isinstance(b, dict):
                continue
            utc, value = b.get("utc"), b.get("activity")
            if not isinstance(utc, str) or len(utc) < 2 or not isinstance(value, (int, float)):
                continue
            try:
                hour = int(utc[:2])
            except ValueError:
                continue
            if 0 <= hour <= 23:
                sources.setdefault(hour, set()).add(room)
                counts = rows.setdefault(hour, {})
                counts[room] = counts.get(room, 0) + 1
                luma = b.get("mean_luma")
                if "dim_pairs" not in b and isinstance(luma, (int, float)) and luma < DIM_LUMA:
                    continue
                by_hour.setdefault(hour, []).append(value)
    return ({h: statistics.median(vals) for h, vals in by_hour.items()},
            {h: frozenset(rooms) for h, rooms in sources.items()},
            rows, {h: len(vals) for h, vals in by_hour.items()})


def _night_window_published(state):
    """The window the renderer put in a marker's evidence, or None when none carries one."""
    markers = state.get("markers") if isinstance(state, dict) else None
    if not isinstance(markers, dict):
        return None
    for info in markers.values():
        guess = info.get("guess") if isinstance(info, dict) else None
        evidence = guess.get("evidence") if isinstance(guess, dict) else None
        if isinstance(evidence, str):
            found = re.search(r"night prior (\d{2})-(\d{2}) UTC", evidence)
            if found:
                return (int(found.group(1)), int(found.group(2)))
    return None


def _tie_hours(values, window, crowned, fmt="%.0f"):
    """`, HH/HHZ N` for the window hours within NIGHT_TIE_SHARE of the crowned minimum, or "".

    A single median picks one hour, but when the next hours sit a few percent above it
    the pick flips with a night's data: live 2026-12-13 08:59Z the window luma was 03Z
    16.0, 04Z 17.6, 02Z 18.2, and from the raw living-room frames the darkest hour
    was 03Z on 16 of 37 days, 02Z on 11 and 04Z on 10. The clause names the nearest
    hours so the crown reads as the median's pick, not a per-night fact. Hours are
    listed nearest first, capped at three (the pane width), with `+N` when more tie.
    One shared value is printed only when every shown hour rounds to it at ``fmt``;
    otherwise each hour carries its own value, so a cap never hides that the third
    is lower. A zero minimum (activity can be 0.0) has no share, so only exact zeros
    tie with it.
    """
    low = values[crowned]
    limit = low * NIGHT_TIE_SHARE
    tied = sorted((h for h in window if h != crowned and values[h] <= limit),
                  key=lambda h: (values[h], h))
    if not tied:
        return ""
    shown, rest = tied[:3], tied[3:]
    more = "+%d" % len(rest) if rest else ""
    texts = sorted({fmt % values[h] for h in shown})
    if len(texts) == 1:
        return ", %s%sZ %s" % ("/".join("%02d" % h for h in sorted(shown)), more, texts[0])
    return ", " + "/".join("%02dZ %s" % (h, fmt % values[h]) for h in sorted(shown)) + more


def _night_prior_text(daylight, daylight_age, activity, activity_age, state, bedroom_unavail=""):
    start, end = ASSUMED_NIGHT_UTC
    prefix = "night prior %02d-%02dZ" % (start, end)
    published = _night_window_published(state)
    if published is not None and published != ASSUMED_NIGHT_UTC:
        return prefix + ": UNKNOWN (renderer publishes a different window)"
    if (not isinstance(daylight_age, (int, float)) or not isinstance(activity_age, (int, float))
            or daylight_age > NIGHT_CURVE_MAX_AGE_S or activity_age > NIGHT_CURVE_MAX_AGE_S):
        return prefix + ": timing UNKNOWN (no fresh daylight and activity curve)"
    lumas = _luma_by_hour(daylight)
    acts, act_rooms, act_rows, act_counted = _activity_by_hour(activity)
    window = [h for h in range(24) if (h >= start or h < end) and h in lumas and h in acts]
    if not window:
        return prefix + ": timing UNKNOWN (no window hour in both curves)"
    # Judge the whole window, not its first hour: 21Z is usually lamp-lit (the darkest
    # living-room hour is 03Z, inside the window), so "21Z is bright" alone would wrongly call
    # the window unvalidated. Scored hours are those present in both curves, named as such.
    mean_l = statistics.mean(lumas[h] for h in window)
    mean_a = statistics.mean(acts[h] for h in window)
    dark_h, quiet_h = min(lumas, key=lumas.get), min(acts, key=acts.get)
    expected = end - start if end > start else 24 - start + end
    partial = "" if len(window) == expected else " (scored %d of %d window hours)" % (len(window), expected)
    if dark_h in window and quiet_h in window:
        # Luma is read from the living room camera only; say so, or a reader takes "the
        # house is darkest at 03Z" from one camera. The bedroom camera is unreachable most
        # nights, so only the living room's luma curve is a night-long series.
        # Activity is pooled over every room the curve reports, so an hour fed by one room
        # alone is named: its depth may be that room's quiet, not the apartment's.
        # The scope is said at the head of the verdict parenthetical, before the window
        # means: the pane reserves this line's first wrapped row only (3-row derived budget
        # at the live 2026-12-13 03:34Z shape), and with the scope last that row was cut
        # mid-parenthetical, so the reader never learned the luma is one camera's.
        quiet_rooms = act_rooms.get(quiet_h, ())
        quiet = "; %02dZ activity from %s only" % (quiet_h, next(iter(quiet_rooms))) \
            if len(quiet_rooms) == 1 else ""
        # The median rests only on above-dim buckets; a handful of rows is thin evidence,
        # not a rhythm, and the reader must not take the crowned hour as one.
        quiet_n = act_counted.get(quiet_h, 0)
        if quiet_n < NIGHT_MIN_QUIET_ROWS:
            quiet += "; only %d above-dim rows there" % quiet_n
        # The pooled median weights every row equally, so the quietest hour can be the
        # room that wrote the most rows rather than the apartment's quiet. Live 04Z: 144
        # living-room rows against 15 bedroom ones, pooled median 0.0015 while the
        # bedroom's own median was 0.0183 -- weighting rooms equally makes 03Z quietest
        # and 04Z the loudest night hour. Name the exposure whenever one room wrote more
        # than half the hour's rows; a one-room hour already says "from ... only".
        hour_rows = act_rows.get(quiet_h, {})
        total_rows = sum(hour_rows.values())
        lead_room = max(hour_rows, key=hour_rows.get) if hour_rows else None
        exposure = " (pooled median; %d%% %s)" % (
            round(100 * hour_rows[lead_room] / total_rows), lead_room) \
            if lead_room and total_rows and len(quiet_rooms) > 1 \
            and hour_rows[lead_room] * 2 > total_rows else ""
        # The bedroom camera is unreachable most nights (173 of 293 night hours in
        # the live priors artifact have no usable frame), so the bedroom's night
        # evidence rests on a survivor sample. The share rides here, beside the
        # exposure clause, because the pane reserves this line's first rows and
        # the learned-prior line that also carries it is cut whole; without it the
        # reader takes the pooled quiet for a bedroom-seen night.
        bedroom_clause = "; bedroom %s" % bedroom_unavail if bedroom_unavail else ""
        # Count the scored window hours that rest on one room, so a reader sees how much of
        # the window's activity is one room's rather than the whole apartment's.
        one_room = [h for h in window if len(act_rooms.get(h, ())) == 1]
        window_scope = ("; %d of %d scored window hours rest on one room only "
                        "(their quiet may be that room's)" % (len(one_room), len(window))) if one_room else ""
        # The darkest and quietest hours are separate minima (live 2026-12-13: darkest 03Z,
        # quietest 04Z), so one hour's luma beside the activity read as if that hour were
        # both. Name each hour before its own value, and keep the darkest hour first: the
        # pane reserves this line's first wrapped row, and `darkest 03Z, luma 16` pushed the
        # luma to row 2 at the live width, while `03Z luma 16; quietest 04Z` keeps it in row 1.
        # A crowned hour can be a near-tie of one median (live 2026-12-13 08:59Z: window
        # luma 03Z 16.0, 04Z 17.6, 02Z 18.2; activity 03Z 0.0026, 02Z 0.0034, 04Z 0.0038),
        # and from the raw frames the darkest hour was 03Z on 16 of 37 days, 02Z on 11 and
        # 04Z on 10: the crown is the median's pick, not a per-night fact. Hours within
        # NIGHT_TIE_SHARE of the minimum are named beside it so the reader sees the tie.
        dark_ties = _tie_hours(lumas, window, dark_h)
        quiet_ties = _tie_hours(acts, window, quiet_h, "%.3f")
        near_ties = ("; darkest near-ties%s" % dark_ties if dark_ties else "")
        near_ties += ("; quietest near-ties%s" % quiet_ties if quiet_ties else "")
        # Clause order follows the pane's cut: every shown row ends whole.
        # The pane reserves two wrapped rows of this line when the exposure
        # clause is present; anything past them is dropped unseen. Live
        # 2026-12-15 22:10Z those rows ended `...; darkest` and
        # `near-ties, 02/04Z 18 (pooled median; ...`: a label whose values
        # sat on the next row, and the pooled-median caveat split from the
        # quiet hour it qualifies. So each value keeps its own caveat
        # (pooled quiet, bedroom survivor share), then the window scope and
        # the means, and the near-tie lists last: a tie is a refinement, so
        # a cut that drops it whole loses nothing the verdict claims.
        caveats = quiet + exposure + bedroom_clause
        return (prefix + " fits: darkest %02dZ luma %.0f (living-room); "
                "quietest %02dZ activity %.3f%s; window mean luma %.0f, activity %.3f%s%s%s"
                % (dark_h, lumas[dark_h], quiet_h, acts[quiet_h], caveats,
                   mean_l, mean_a, window_scope, partial, near_ties))
    return (prefix + " is unvalidated: darkest hour %02dZ (luma %.0f) and quietest %02dZ (activity %.3f) "
            "are outside it; window mean luma %.0f, activity %.3f%s"
            % (dark_h, lumas[dark_h], quiet_h, acts[quiet_h], mean_l, mean_a, partial))


def night_prior_line(site, state, now):
    """One derived status line; missing, stale or conflicting curves stay UNKNOWN."""
    daylight, daylight_age = _curve_at(site, "daylight.json", now)
    activity, activity_age = _curve_at(site, "activity.json", now)
    doc, problem = _priors_artifact(site, now)
    bedroom_unavail = "" if problem else _bedroom_night_unavailable(doc)
    return _night_prior_text(daylight, daylight_age, activity, activity_age, state, bedroom_unavail)


def _dim_bucket(b):
    """True when a bucket's activity rests on sensor-floor pairs, not measurable motion.

    Post-fix producer buckets carry ``dim_pairs``/``frame_pairs``: dim-touching
    pairs are already excluded there, so a bucket with measurable pairs stays
    even when its mean luma is under DIM_LUMA (a mixed bucket whose mean is
    dragged down by dim frames). Only a bucket with no measurable pairs is dim.
    Pre-fix buckets carry neither key: fall back to recorded mean luma under
    DIM_LUMA, so a pre-luma bucket with no recorded luma stays evidence.
    """
    if "dim_pairs" in b or "frame_pairs" in b:
        return not b.get("frame_pairs")
    luma = b.get("mean_luma")
    return isinstance(luma, (int, float)) and luma < DIM_LUMA


def _living_room_quietest_hour(site, now):
    """The living room's quietest hour from its retained above-dim buckets, or None when UNKNOWN.

    Shares the fail-closed gates with bedroom_quiet_line: missing, stale or thin
    activity data stays UNKNOWN, so the contrast is never drawn from a guess.
    """
    activity, age = _curve_at(site, "activity.json", now)
    if activity is None or not isinstance(age, (int, float)) or age > NIGHT_CURVE_MAX_AGE_S:
        return None
    rooms = activity.get("rooms") if isinstance(activity, dict) else None
    info = rooms.get("living room") if isinstance(rooms, dict) else None
    buckets = info.get("buckets") if isinstance(info, dict) else None
    if not isinstance(buckets, list):
        return None
    by_hour = {}
    for b in buckets:
        if not isinstance(b, dict) or _dim_bucket(b):
            continue
        utc, value = b.get("utc"), b.get("activity")
        if not isinstance(utc, str) or len(utc) < 2 or not isinstance(value, (int, float)):
            continue
        try:
            hour = int(utc[:2])
        except ValueError:
            continue
        if 0 <= hour <= 23:
            by_hour.setdefault(hour, []).append(value)
    if not by_hour or sum(len(v) for v in by_hour.values()) < CAMERA_BIAS_MIN_BUCKETS:
        return None
    med = {h: statistics.median(vals) for h, vals in by_hour.items()}
    return min(med, key=med.get)


def bedroom_quiet_line(site, now):
    """One derived status line: when the bedroom camera is quietest, from retained buckets.

    Missing, stale or thin activity data stays UNKNOWN. The quietest hour is a
    rhythm fact, not a person claim.
    """
    prefix = "bedroom quietest"
    activity, age = _curve_at(site, "activity.json", now)
    if activity is None or not isinstance(age, (int, float)) or age > NIGHT_CURVE_MAX_AGE_S:
        return prefix + " UNKNOWN (activity curve missing or stale)"
    rooms = activity.get("rooms") if isinstance(activity, dict) else None
    info = rooms.get("bedroom") if isinstance(rooms, dict) else None
    buckets = info.get("buckets") if isinstance(info, dict) else None
    if not isinstance(buckets, list):
        return prefix + " UNKNOWN (no bedroom buckets)"
    by_hour = {}
    by_hour_wd = {}
    by_hour_we = {}
    by_hour_days = {}
    dated_usable = []
    for b in buckets:
        if not isinstance(b, dict) or _dim_bucket(b):
            continue
        utc, value = b.get("utc"), b.get("activity")
        if not isinstance(utc, str) or len(utc) < 2 or not isinstance(value, (int, float)):
            continue
        try:
            hour = int(utc[:2])
        except ValueError:
            continue
        if 0 <= hour <= 23:
            by_hour.setdefault(hour, []).append(value)
            try:
                when = datetime.datetime.fromisoformat(str(b.get("utc_iso")))
            except (TypeError, ValueError):
                continue
            if when.tzinfo is not None and when <= now:
                dated_usable.append(when)
                (by_hour_we if when.weekday() >= 5 else by_hour_wd).setdefault(hour, []).append(value)
                by_hour_days.setdefault(hour, set()).add(when.date())
    if not by_hour or sum(len(v) for v in by_hour.values()) < CAMERA_BIAS_MIN_BUCKETS:
        return prefix + " UNKNOWN (only %d bedroom buckets)" % sum(len(v) for v in by_hour.values())
    if not dated_usable:
        return prefix + " UNKNOWN (no dated usable bedroom buckets)"
    med = {h: statistics.median(vals) for h, vals in by_hour.items()}
    quiet_h = min(med, key=med.get)
    busiest_h = max(med, key=med.get)
    wd_med = {h: statistics.median(vals) for h, vals in by_hour_wd.items() if len(vals) >= 2}
    we_med = {h: statistics.median(vals) for h, vals in by_hour_we.items() if len(vals) >= 2}
    rhythm = ""
    if wd_med and we_med:
        wd_busy = max(wd_med, key=wd_med.get)
        we_busy = max(we_med, key=we_med.get)
        if wd_busy != we_busy:
            rhythm = "; weekday peak %02dZ vs weekend peak %02dZ" % (wd_busy, we_busy)
    # An hour's median summarises its days, not its samples: the bedroom camera is
    # unreachable most nights (the Mac sleeps), so night hours rest on a handful of
    # days while daytime hours rest on dozens. The peaks must read as thin when thin.
    # An hour with buckets but no usable date rests on no recorded day: it is
    # uncounted, not zero-deep, so it must not widen the range or be silently
    # dropped from it (the daylight row makes the same distinction).
    uncounted = len(by_hour) - len(by_hour_days)
    depth = "; days per hour %d-%d" % (min(map(len, by_hour_days.values())),
                                       max(map(len, by_hour_days.values())))
    if uncounted:
        depth += " (%d hour%s uncounted)" % (uncounted, "" if uncounted == 1 else "s")
    elif len(by_hour_days) > 1:
        depth += " (%02dZ thinnest: %d day%s)" % (min(by_hour_days, key=lambda h: len(by_hour_days[h])),
                                                  min(map(len, by_hour_days.values())),
                                                  "" if min(map(len, by_hour_days.values())) == 1 else "s")
    living = _living_room_quietest_hour(site, now)
    # The tail order must match the format: newest age, then the living-room hour.
    # Swapping them once printed "living room quietest at 00Z ... newest 2.0 h old"
    # from a helper that returned 02Z, because ".1f" consumed the hour (2) and
    # "%02dZ" consumed the age. A test with a sub-hour age catches the swap.
    newest_txt = _age_text((now - max(dated_usable)).total_seconds())
    if living is not None and living != quiet_h:
        return (prefix + " at %02dZ (median activity %.3f; busiest %02dZ %.3f over %d buckets%s%s, newest %s old; living room quietest at %02dZ) — rhythm, not a person claim"
                % (quiet_h, med[quiet_h], busiest_h, med[busiest_h],
                   sum(len(v) for v in by_hour.values()), rhythm, depth, newest_txt, living))
    return (prefix + " at %02dZ (median activity %.3f; busiest %02dZ %.3f over %d buckets%s%s, newest %s old) — rhythm, not a person claim"
            % (quiet_h, med[quiet_h], busiest_h, med[busiest_h],
               sum(len(v) for v in by_hour.values()), rhythm, depth, newest_txt))


def _priors_artifact(site, now):
    """Read a fresh, validated priors artifact; return (doc, None) or (None, reason).

    Shared by the count and Brier status lines so both fail closed on the same gates.
    """
    path = os.path.join(site, "senses", "map", "priors.json")
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None, "UNKNOWN (priors artifact missing or unreadable)"
    if not isinstance(doc, dict):
        return None, "UNKNOWN (priors artifact is not an object)"
    if doc.get("validation") != "leave-one-day-out":
        return None, "UNKNOWN (priors validation missing or unsupported)"
    generated = doc.get("generated_utc")
    if not isinstance(generated, str) or not generated:
        return None, "UNKNOWN (priors artifact undated)"
    try:
        stamp = datetime.datetime.fromisoformat(generated)
    except ValueError:
        return None, "UNKNOWN (priors artifact time malformed)"
    if stamp.tzinfo is None:
        return None, "UNKNOWN (priors artifact time UNKNOWN)"
    age_s = (now - stamp).total_seconds()
    if age_s < -60 or age_s > LEARNED_PRIOR_MAX_AGE_S:
        return None, ("UNKNOWN (priors artifact %s old, outside the 48h gate)"
                      % _age_text(abs(age_s)))
    return doc, None

def learned_prior_line(site, now):
    """Report the renderer's held-out gate from the published priors artifact.

    The artifact carries one learned room per camera channel, each with its own
    night gate in ``rooms.<key>.night_gate``; a cell below the gate cannot supply
    a learned hour whatever that room's adoption verdict says. Missing, stale or
    malformed evidence stays UNKNOWN. One room only: the bedroom, the room whose
    night gate the renderer scores at night, keeps the study at a comparable
    length while the other room is reported by the learner itself.

    The line names the room it scores. Without that, "hand-set only" beside the
    person guesses' "learned living-room hour prior" reads as a contradiction: the
    two sentences describe different rooms, and a reader cannot tell which.
    """
    prefix = "learned night prior (bedroom)"
    doc, problem = _priors_artifact(site, now)
    if problem:
        return prefix + " " + problem
    rooms = doc.get("rooms")
    bedroom = rooms.get("bedroom") if isinstance(rooms, dict) else None
    cells = bedroom.get("by_hour_utc") if isinstance(bedroom, dict) else None
    counts = []
    if isinstance(cells, dict):
        for hour, cell in cells.items():
            if not isinstance(cell, dict):
                continue
            # JSON object keys are strings: coerce, and skip a non-hour key.
            try:
                hour = int(hour)
            except (TypeError, ValueError):
                continue
            # The renderer asks for the bedroom prior only in the night window;
            # a daytime bedroom cell is never scored, whatever its counts say.
            if not _in_night(hour):
                continue
            # map_render.room_prior returns a learned value only for a cell that also
            # carries a numeric p_active, so a cell without one is not a usable hour
            # whatever its held-out counts say. An absent count is that kind of
            # incomplete cell; a count that is present but not a number is malformed
            # evidence, and skipping it would let the line report the remaining hours
            # as a sound artifact, so it fails closed instead.
            fields = ("heldout_n", "heldout_days", "p_active")
            for field in fields:
                value = cell.get(field)
                if field in cell and not _num(value):
                    return prefix + " UNKNOWN (malformed night hour cell)"
            if not all(_num(cell.get(field)) for field in fields):
                continue
            counts.append((cell.get("heldout_n"), cell.get("heldout_days"),
                           cell.get("beats_hand_set"), cell.get("p_active")))
    if not counts:
        return prefix + " UNKNOWN (no held-out night hour/day counts in priors artifact)"
    largest, largest_days, _, _ = max(counts, key=lambda row: (row[0], row[1]))
    night = bedroom.get("night_gate") if isinstance(bedroom, dict) else None
    adopted = night.get("adopted") if isinstance(night, dict) else None
    adopted_text = {True: "adopted", False: "not adopted"}.get(adopted, "adoption UNKNOWN")
    aggregate = night.get("heldout_n") if isinstance(night, dict) else None
    aggregate_days = night.get("heldout_days") if isinstance(night, dict) else None
    if not _num(aggregate) or not _num(aggregate_days):
        return prefix + " UNKNOWN (night held-out hour/day counts missing)"
    # map_render.add_guesses keeps a night prior only when it beats the last
    # label's confidence, and the guess takes the max over both rooms against
    # the bedroom's hand-set fallback. A bedroom hour below 0.4 therefore loses
    # the max whenever the living room falls back, so it never drives a guess
    # and must not be counted as one in use. 0.4 mirrors map_render.NIGHT_BEDROOM.
    clears = sum(1 for hours, days, wins, prior in counts
                 if hours >= LEARNED_PRIOR_MIN_HELDOUT
                 and days >= LEARNED_PRIOR_MIN_HELDOUT_DAYS and wins is True)
    driving = sum(1 for hours, days, wins, prior in counts
                  if hours >= LEARNED_PRIOR_MIN_HELDOUT
                  and days >= LEARNED_PRIOR_MIN_HELDOUT_DAYS and wins is True
                  and prior > NIGHT_BEDROOM_PRIOR)
    usable = driving if adopted is True else 0
    # A cell can clear both count gates and its own Brier yet sit in a night gate
    # that loses on the aggregate: the renderer then keeps the hand-set prior for
    # every hour, so the count must not read as hours in use. An adopted gate
    # whose cleared hours all sit below the fallback is the same case for the
    # guess: the max keeps the hand-set prior at those hours.
    # An adopted gate can also win over the hand-set constant while losing to the
    # no-hour night base rate: the per-hour cells then add nothing over one rate,
    # and "Nh usable" would read as an hour rhythm the aggregate never showed.
    # The base rate is evidence, not a second adoption gate, so the estimate and
    # the gates stay as they are and only the verdict names the limit.
    brier_learned = night.get("brier_learned") if isinstance(night, dict) else None
    brier_base = night.get("brier_night_base") if isinstance(night, dict) else None
    level_only = (_num(brier_learned) and _num(brier_base)
                  and brier_learned >= brier_base)
    verdict = ("hand-set only" if not usable else
               "%dh usable%s, rest hand-set"
               % (usable, " (level-only)" if level_only else ""))
    if usable == 0 and clears:
        # "not adopted" is a verdict the artifact gave; a gate with no verdict at
        # all is UNKNOWN, and naming it "not adopted" would state a decision no
        # evidence supports. The renderer consumes a learned hour only when
        # adopted is True (map_render.room_prior), so "none in use" holds in both.
        if adopted is False:
            verdict = ("%dh clear the hour gates, but the aggregate is not adopted: none in use"
                       % clears)
        elif adopted is True:
            verdict = ("%dh clear the hour gates but none beats the hand-set prior: none in use"
                       % clears)
        else:
            verdict = ("%dh clear the hour gates, but the aggregate's adoption is UNKNOWN: none in use"
                       % clears)
    if aggregate_days >= LEARNED_PRIOR_MIN_HELDOUT_DAYS:
        # The day count is met here, so "need 20d" would name a gate the night
        # already passes whatever the adoption verdict: an adopted room can still
        # be short of held-out hours (the hour gates need both counts), and a
        # refused one is held back by its Brier, not its days.
        gate_text = ("days met, Brier not beaten" if adopted is False
                     else "days met, hour count short" if aggregate < LEARNED_PRIOR_MIN_HELDOUT
                     else "days met")
        # A met day count is not a met data supply: a date counts once the room's
        # camera produced any usable night hour, so a room unreachable most of
        # the night can still carry 20 dates. Read beside "days met" that looks
        # like a fit problem alone, so name how much of the night was unavailable.
        unavail = _night_unavailable_share(doc)
        if unavail:
            gate_text += unavail
    else:
        gate_text = "need %dd" % LEARNED_PRIOR_MIN_HELDOUT_DAYS
    ceiling = _supply_ceiling(doc, aggregate_days)
    # One status line bounded to the pane width: when the ceiling rides in the
    # gate clause, drop the "best" clause, which restates the aggregate's
    # mechanism, rather than overflow the line.
    best = ("" if ceiling else
            "best %dh/%d %dd/%d, " % (largest, LEARNED_PRIOR_MIN_HELDOUT,
                                     largest_days, LEARNED_PRIOR_MIN_HELDOUT_DAYS))
    # The aggregate's Brier margin is a pooled score, and the line says "adopted"
    # from it: a margin that does not survive day clustering must not read as a
    # confirmed prior. Joined with "; and" because the line already uses ", ".
    return ("%s: %s; %snight %dh/%dd (%s%s)%s — %s"
            % (prefix, adopted_text, best,
               aggregate, aggregate_days, gate_text,
               ceiling, _clustered_clause(night, "night", connector="; and"), verdict))


def _supply_ceiling(doc, aggregate_days):
    """Name the sensor ceiling behind a day count below the gate.

    A short day count can mean weak validation or blocked sensors; only the
    second is repaired by collecting more data, and the two read the same in the
    count. The aggregate night gate runs on camera-available night hours, so an
    independent date exists only where the camera produced at least one usable
    night hour. When the artifact holds fewer such dates than the gate, the day
    gate is capped by unreachable camera nights rather than by the fit — a reader
    must see which. The count is per room (``room_hours.<key>.camera_night_dates``);
    silent (and the count clause unchanged) when the artifact carries no
    camera-availability count or the gate is not short.
    """
    hours = doc.get("room_hours") if isinstance(doc, dict) else None
    bedroom = hours.get("bedroom") if isinstance(hours, dict) else None
    night_dates = bedroom.get("camera_night_dates") if isinstance(bedroom, dict) else None
    if (not isinstance(night_dates, int) or isinstance(night_dates, bool) or night_dates < 0
            or aggregate_days >= LEARNED_PRIOR_MIN_HELDOUT_DAYS
            or night_dates >= LEARNED_PRIOR_MIN_HELDOUT_DAYS):
        return ""
    return ", camera %dd" % night_dates


def _bedroom_night_share_pct(doc):
    """Rounded percent of the scored room's night hours with no usable frame, or None.

    ``room_hours.bedroom`` carries ``night`` and ``night_unavailable`` counts (written
    by tools/map_priors.py). A date enters the day gate from one usable night hour, so
    the day count alone cannot show how much of the night went unobserved. None when
    the counts are absent or malformed, or when nothing was unavailable.
    """
    hours = doc.get("room_hours") if isinstance(doc, dict) else None
    bedroom = hours.get("bedroom") if isinstance(hours, dict) else None
    total = bedroom.get("night") if isinstance(bedroom, dict) else None
    lost = bedroom.get("night_unavailable") if isinstance(bedroom, dict) else None
    if not (_num(total) and _num(lost)) or total <= 0 or lost <= 0 or lost > total:
        return None
    return round(100 * lost / total)


def _night_unavailable_share(doc):
    """Full clause for the learned-prior line: ``, 59% of camera-night hours with no usable frame`` or "".

    Silent when the counts are absent, malformed or nothing was unavailable.
    """
    pct = _bedroom_night_share_pct(doc)
    return "" if pct is None else ", %d%% of camera-night hours with no usable frame" % pct


def _bedroom_night_unavailable(doc):
    """Short share for the pane-reserved line: ``camera 59% no usable frame`` or "".

    The count is an hour with no usable frame: transfer failures, blind frames
    and dark frames alike (map_priors ``some_frame_ok``). ``unavailable`` alone
    read as transfer failures, so it said less than the count holds. The full
    ``NN% of camera-night hours with no usable frame`` wraps across the reserved second row at pane
    width, splitting the fact; the short form lands whole beside the exposure
    clause and names the camera, since bare ``lost`` beside a bedroom guess read
    like lost people or prior. Silent when counts are absent, malformed or
    nothing was lost.
    """
    pct = _bedroom_night_share_pct(doc)
    return "" if pct is None else "camera %d%% no usable frame" % pct


def _clustered_clause(gate, window=None, connector=", but"):
    """Say when a gate's Brier margin does not survive day clustering, or "".

    Hours are not independent rows: each UTC date contributes a cluster, and a
    pooled Brier margin can be carried by a few high-residual days. The learner
    scores the paired per-hour difference per date, each window against its own
    window's base rate, and records the t of those date means (``clustered_t``,
    whose sign is the margin's side: negative favours the learned prior, positive
    says it was worse than the base once dates are the unit). A margin that is
    not significant is still named as a win, but the reader is told it is
    unconfirmed; a gate without the field keeps the older wording, since its
    margin was never clustered. ``window`` names the hours the clause's margin
    was scored on, so the day line never cites a night t. ``connector`` joins a
    second clause on the same line (live 2026-12-16: two ", but the margin..."
    clauses with opposite sides read as a contradiction, so the night clause
    joins with "; and").
    """
    if not isinstance(gate, dict) or gate.get("clustered_significant") is not False:
        return ""
    t = gate.get("clustered_t")
    hours = window or "night"
    # The bare t read as a weak win whatever its sign (live 2026-12-15: the
    # living-room day margin printed "(t 0.51)" on the losing side, while the
    # bedroom night one printed "(t -1.11)"). Name the side, keep the number.
    side = ("no t recorded" if not _num(t)
            else "t %.2f, learned side" % t if t < 0
            else "t %.2f, base side" % t)
    return ("%s the margin is not significant once %s hours are clustered by date"
            " (%s)" % (connector, hours, side))


def learned_prior_brier_line(site, now):
    """Name the held-out accuracy gate the count line cannot fit; fail closed.

    Beating the hand-set 0.4 is the adoption test, but the base rate is the no-
    hour-information competitor: a per-hour prior that only matches one night rate
    is a level, not a rhythm. When the cell carries the base-rate score, a win over
    the hand-set value that loses to (or ties) the base rate is said to be the
    level, not the hour shape, and a loss to the hand-set value still prints the
    base rate so the reader can see which of the three scores is best. An
    artifact without that field keeps the older hand-set wording: its shape was
    never scored.
    """
    prefix = "learned Brier (bedroom)"
    doc, problem = _priors_artifact(site, now)
    if problem:
        return prefix + " " + problem
    rooms = doc.get("rooms")
    bedroom = rooms.get("bedroom") if isinstance(rooms, dict) else None
    night = bedroom.get("night_gate") if isinstance(bedroom, dict) else None
    learned = night.get("brier_learned") if isinstance(night, dict) else None
    hand = night.get("brier_hand_set") if isinstance(night, dict) else None
    if not _num(learned) or not _num(hand):
        return prefix + " UNKNOWN (held-out Brier scores missing)"
    base = night.get("brier_night_base") if isinstance(night, dict) else None
    if learned > hand:
        # Losing to the hand-set constant does not say which of the three is
        # best: a learned prior can lose to the constant and still beat the
        # no-hour base rate, or lose to both. The base is the competitor that
        # decides what a reader should take from the refusal (live 2026-12-12:
        # learned 0.227, hand-set 0.222, base 0.216).
        scores = ("%.3f vs hand-set %.3f" % (learned, hand)
                  + (", night base %.3f" % base if _num(base) else ""))
        return "%s: %s — learned less accurate, hand-set kept" % (prefix, scores)
    if learned == hand:
        return ("%s: %.3f vs hand-set %.3f — equal on held-out night hours, hand-set kept"
                % (prefix, learned, hand))
    if _num(base) and learned >= base:
        return ("%s: %.3f vs hand-set %.3f, night base %.3f — beats the constant but "
                "not the base rate: level, not hour shape" % (prefix, learned, hand, base))
    if _num(base):
        return ("%s: %.3f vs hand-set %.3f, night base %.3f — beats both on held-out "
                "night hours%s" % (prefix, learned, hand, base, _clustered_clause(night)))
    return ("%s: %.3f vs hand-set %.3f — learned more accurate on held-out night hours"
            % (prefix, learned, hand))


DAY_PRIOR_ROOM = "living_room"
"""Room whose daytime learned prior the renderer consumes (map_render.add_guesses)."""


def _in_night(hour):
    """True when map_render scores the bedroom night prior instead of the day one."""
    start, end = NIGHT_WINDOW          # (21, 5): wraps midnight
    return hour >= start or hour < end


def _other_room_day_gate_clause(rooms):
    """What a day guess keeps when this room's day gate is not adopted.

    The day guess is the max over both rooms, so the other room's adopted day
    gate still drives it; only when that is down too does the day prior fall
    back to the window's measured level or the hand-set 0.4. Names the other
    room's held-out counts so the clause is evidence, not a promise; missing
    counts stay UNKNOWN.

    The floor is not always the constant. A refused window keeps its measured
    ``level`` when that beat 0.4 on held-out hours (map_render.level_fallback),
    for either room: the guess takes each room's value for the hour, so the
    living room's 0.53 level can be the floor while this line reads the
    bedroom's gate. Live 2026-12-22: living-room day gate refused (clustered t
    0.48, base side), its level 0.526 kept, every day hour 05-08Z, 16Z, 18-20Z
    read 0.53, and this line said "hand-set 0.4 is the floor".
    """
    other_key = next((k for k in ("bedroom", "living_room") if k != DAY_PRIOR_ROOM), None)
    other = rooms.get(other_key) if isinstance(rooms, dict) and other_key else None
    gate = other.get("day_gate") if isinstance(other, dict) else None
    floor = _day_floor(rooms)
    if not (isinstance(gate, dict) and gate.get("adopted") is True):
        return " — day prior falls back to " + floor
    hours = gate.get("heldout_n")
    days = gate.get("heldout_days")
    counts = ("held-out %dh/%dd" % (hours, days)
              if _num(hours) and _num(days) else "held-out counts UNKNOWN")
    return ("; %s day gate adopted (%s) still drives day guesses; %s is the floor"
            % (ROOM_NAME[other_key], counts, floor))


def _day_floor(rooms):
    """The highest value a refused day window keeps: a room's level, else hand-set 0.4.

    Mirrors map_render.room_prior: a window's ``level`` is read only when that
    window's gate is refused with a non-empty string ``reason`` (a gate with no
    reason falls through to the hand-set constant, as room_prior does), and
    only when it carries a numeric p_level (the producer records it only when
    it beat the constant on held-out hours) and is not refused by its
    newest-days forward slice (``forward_confirmed`` False). An adopted gate
    with a thin hour cell keeps the hand-set constant too. The day guess
    takes the max over both rooms, so the floor is the highest level either
    refused window keeps, and the constant when none does.
    """
    best = None
    for key in ("bedroom", "living_room"):
        room = rooms.get(key) if isinstance(rooms, dict) else None
        gate = room.get("day_gate") if isinstance(room, dict) else None
        if not isinstance(gate, dict) or gate.get("adopted") is True:
            continue
        reason = gate.get("reason")
        if not (isinstance(reason, str) and reason):
            continue
        level = gate.get("level")
        if not isinstance(level, dict) or level.get("forward_confirmed") is False:
            continue
        value = level.get("p_level")
        if _num(value) and (best is None or value > best):
            best = value
    return "hand-set 0.4" if best is None else "room level %.2f" % best


def learned_day_prior_line(site, now):
    """Say which room's learned priors the person guesses actually use.

    The bedroom-scoped count and Brier lines describe the room scored at night.
    The person guesses read both rooms in both windows: the max of the two hour
    priors, each room under its own window's gate (``day_gate`` by day,
    ``night_gate`` at night — neither licenses the other's hours). This line
    names the living room as the day line's scope, that window's adoption
    verdict, and its own counts; it reads "not adopted" when the day gate is
    absent (older artifacts scored no day gate) or not adopted.

    Not adopted here is not hand-set only: by day the guess is the max over
    both rooms, so the bedroom's adopted day gate still drives it (live
    2026-12-19: living-room day gate not adopted, bedroom's adopted at
    422h/43d, 11Z bedroom 0.88). The old wording said "guesses use hand-set
    0.4", which a reader would take as every day guess being the constant.
    The hand-set 0.4 is only the floor when neither room supplies a higher
    hour prior. The bedroom's verdict and counts are named, not recounted.
    """
    prefix = "learned day prior (%s)" % ROOM_NAME[DAY_PRIOR_ROOM]
    doc, problem = _priors_artifact(site, now)
    if problem:
        return prefix + " " + problem
    rooms = doc.get("rooms")
    room = rooms.get(DAY_PRIOR_ROOM) if isinstance(rooms, dict) else None
    gate = room.get("day_gate") if isinstance(room, dict) else None
    adopted = gate.get("adopted") if isinstance(gate, dict) else None
    if adopted is not True:
        return prefix + ": not adopted" + _other_room_day_gate_clause(rooms)

    cells = room.get("by_hour_utc") if isinstance(room, dict) else None
    usable = driving = night_driving = 0
    if isinstance(cells, dict):
        for hour, cell in cells.items():
            if not isinstance(cell, dict):
                continue
            # JSON object keys are strings: coerce, and skip a non-hour key.
            try:
                hour = int(hour)
            except (TypeError, ValueError):
                continue
            # Exactly the cells map_render.room_prior clears at this hour: each
            # room is read under its own window's gate (night_gate inside the
            # night window, day_gate outside it).
            window_gate = room.get("night_gate") if _in_night(hour) else gate
            if not (isinstance(window_gate, dict) and window_gate.get("adopted") is True):
                continue
            if (cell.get("beats_hand_set") is True
                    and _num(cell.get("heldout_n"))
                    and _num(cell.get("heldout_days"))
                    and _num(cell.get("p_active"))
                    and cell["heldout_n"] >= LEARNED_PRIOR_MIN_HELDOUT
                    and cell["heldout_days"] >= LEARNED_PRIOR_MIN_HELDOUT_DAYS):
                usable += 1
                # map_render.add_guesses keeps a prior only when it beats the
                # last label's confidence and the other room's prior: the max
                # over both rooms against the hand-set 0.4 fallback in both
                # windows. So an hour at or below 0.4 cannot drive a guess, and
                # by day neither can one below the bedroom's prior that hour.
                rival = 0.0
                if not _in_night(hour):
                    bedroom = rooms.get("bedroom") if isinstance(rooms, dict) else None
                    bed_gate = bedroom.get("day_gate") if isinstance(bedroom, dict) else None
                    bed_cell = (bedroom.get("by_hour_utc") or {}).get(str(hour)) \
                        if isinstance(bedroom, dict) else None
                    if (isinstance(bed_gate, dict) and bed_gate.get("adopted") is True
                            and isinstance(bed_cell, dict) and bed_cell.get("beats_hand_set") is True
                            and _num(bed_cell.get("heldout_n")) and _num(bed_cell.get("heldout_days"))
                            and _num(bed_cell.get("p_active"))
                            and bed_cell["heldout_n"] >= LEARNED_PRIOR_MIN_HELDOUT
                            and bed_cell["heldout_days"] >= LEARNED_PRIOR_MIN_HELDOUT_DAYS):
                        rival = bed_cell["p_active"]
                if cell["p_active"] > max(NIGHT_BEDROOM_PRIOR, rival):
                    driving += 1
                    if _in_night(hour):
                        night_driving += 1
    aggregate = gate.get("heldout_n") if isinstance(gate, dict) else None
    aggregate_days = gate.get("heldout_days") if isinstance(gate, dict) else None
    if not _num(aggregate) or not _num(aggregate_days):
        return prefix + " UNKNOWN (held-out hour/day counts missing)"
    # The day gate scores the day prior's own held-out hours, so its counts and
    # clustered margin are the day window's, never the night gate's t.
    # The same room's night hours are scored under its night_gate and also drive guesses.
    # Their clustered verdict belongs here too, but only when a night hour drives one.
    # Live 2026-12-14: living-room night adopted, t -1.62 not significant, 2 hours driving.
    # A night gate whose hours all lose the 0.4 max drives nothing, and naming
    # its t would repeat the old mistake of citing a window nobody uses.
    night_gate = room.get("night_gate") if isinstance(room, dict) else None
    night_clause = (_clustered_clause(night_gate, "night", connector="; and")
                    if night_driving and isinstance(night_gate, dict)
                    and night_gate.get("adopted") is True else "")
    # Day guesses take the max over both rooms (same as night), so a day hour of
    # this room below the bedroom's prior is usable but drives nothing.
    return ("%s: adopted; %d hours usable, %d drive a guess "
            "(living room by day, max over both rooms; night prior %02d-%02dZ; held-out %dh/%dd)%s%s"
            % (prefix, usable, driving, NIGHT_WINDOW[0], NIGHT_WINDOW[1],
               aggregate, aggregate_days, _clustered_clause(gate, "day"), night_clause))


# The camera's "busiest room" feeds every best guess, but it may be nearly
# constant. Measure it from the retained 15-min buckets before a reader treats
# it as evidence that locates a person.
CAMERA_BIAS_MIN_BUCKETS = 24       # fewer shared buckets than a day is too thin to read
CAMERA_BIAS_MIN_HOUR_N = 6         # hours with fewer buckets do not carry a share


def _room_activity_series(activity):
    """Room -> {timestamp: activity} from dated, numeric, above-dim camera buckets.

    Dim buckets are excluded as in ``_dim_bucket``: a floor reading cannot win
    or lose the busier-room comparison. Post-fix all-dim buckets carry no
    activity, so the mean-luma guard covers pre-fix curves still on disk.
    """
    rooms = activity.get("rooms") if isinstance(activity, dict) else None
    if not isinstance(rooms, dict):
        return {}, {}
    out = {}
    for name in ("bedroom", "living room"):
        info = rooms.get(name)
        buckets = info.get("buckets") if isinstance(info, dict) else None
        series = {}
        if isinstance(buckets, list):
            for b in buckets:
                if not isinstance(b, dict) or _dim_bucket(b):
                    continue
                value = b.get("activity")
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
                try:
                    when = datetime.datetime.fromisoformat(str(b.get("utc_iso")))
                except (TypeError, ValueError):
                    continue
                series[when] = value
        out[name] = series
    return out["bedroom"], out["living room"]


def camera_room_bias_line(site, now):
    """One derived status line: how often the camera's busiest room is actually bedroom.

    Missing, stale or thin activity data stays UNKNOWN; a room-by-hour prior is
    not published unless it can beat this constant on held-out days.
    """
    prefix = "camera room bias"
    activity, age = _curve_at(site, "activity.json", now)
    if activity is None or not isinstance(age, (int, float)) or age > NIGHT_CURVE_MAX_AGE_S:
        return prefix + " UNKNOWN (activity curve missing or stale)"
    bed, liv = _room_activity_series(activity)
    shared = sorted(set(bed) & set(liv))
    if len(shared) < CAMERA_BIAS_MIN_BUCKETS:
        return prefix + " UNKNOWN (only %d shared activity buckets)" % len(shared)
    wins = sum(1 for t in shared if bed[t] > liv[t])
    by_hour = {}
    for t in shared:
        n, k = by_hour.get(t.hour, (0, 0))
        by_hour[t.hour] = (n + 1, k + (bed[t] > liv[t]))
    # Only hours with enough buckets are measured; thin hours carry no direction.
    measured = [h for h, (n, _k) in by_hour.items() if n >= CAMERA_BIAS_MIN_HOUR_N]
    if not measured:
        return prefix + " UNKNOWN (no hour has %d shared buckets)" % CAMERA_BIAS_MIN_HOUR_N
    flips = sorted(h for h in measured if by_hour[h][1] * 2 <= by_hour[h][0])
    pct = 100 * wins // len(shared)
    newest_note = " (newest %s old)" % _age_text((now - shared[-1]).total_seconds())
    if flips:
        return "%s: bedroom busier in %d%% of %d shared buckets%s; living room leads at %s — not a person signal" % (
            prefix, pct, len(shared), newest_note, ", ".join("%02dZ" % h for h in flips))
    return ("%s: bedroom busier in %d%% of %d shared buckets%s; it leads in all %d measured hours "
            "— near-constant, not a person signal"
            % (prefix, pct, len(shared), newest_note, len(measured)))


def _camera_supply(site, now, window_s=CAMERA_SUPPLY_WINDOW_S, min_hours=CAMERA_SUPPLY_MIN_HOURS,
                   window_name="week"):
    """Per-room captured frames and expected captures over a complete trailing window.

    Returns ({key: (captured, expected, lost_unavailable, lost_blind, lost_dark_flat)}, hours_read,
    window_complete) or (None, reason, None).
    The store keeps every year, so only a bounded tail is read; when that tail does not reach past the
    window start the counts could be short and the result is UNKNOWN, never a partial percentage.
    The camera entry counts every attempt in ``n`` and failures in ``unavailable``/``blind``. The two
    failure reasons are kept apart because they name different repairs: an unavailable frame means
    the camera or its host did not answer (reachability), a blind one means the lens saw nothing
    usable (aim, cover, darkness). A room with no entry in an hour is UNKNOWN by the store's own
    rule, so both its captured and its expected counts skip that hour: a room that stops entirely
    is not a zero here (the last-usable-frame age covers it), and one room's outage never lowers
    another's share.
    """
    path = os.path.join(site, "features", "house-hourly.jsonl")
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            offset = max(0, size - CAMERA_SUPPLY_TAIL_BYTES)
            fh.seek(offset)
            payload = fh.read(CAMERA_SUPPLY_TAIL_BYTES)
    except OSError:
        return None, "UNKNOWN (hourly feature store unreadable)", None
    cutoff = now.timestamp() - window_s
    lines = payload.splitlines()
    if offset and lines:
        lines = lines[1:]  # the first line may begin in the middle of a JSON record
    out = {}
    kept = 0
    oldest = None
    for raw in lines:
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        t = row.get("t") if isinstance(row, dict) else None
        if not _num(t):
            continue
        oldest = t if oldest is None else min(oldest, t)
        if t < cutoff:
            continue
        kept += 1
        band = _supply_band(row.get("hour"), t)
        for room, cam in (row.get("camera") or {}).items():
            if not isinstance(cam, dict) or not isinstance(cam.get("n"), int):
                continue
            n = cam["n"]
            un = cam.get("unavailable") if isinstance(cam.get("unavailable"), int) else 0
            blind = cam.get("blind") if isinstance(cam.get("blind"), int) else 0
            dark = cam.get("dark_flat") if isinstance(cam.get("dark_flat"), int) else 0
            # Rows written before the producer counted dark_flat carry no key:
            # when every usable ok frame is under DARK_LUMA (luma_max), those
            # captures were dark pairs, not supply. The explicit count, when
            # present, already names them.
            if "dark_flat" not in cam and _num(cam.get("luma_max")) and cam["luma_max"] < DARK_LUMA:
                dark = max(0, n - un - blind)
            for key in (((room, band),) if band else ((room,))):
                cap, exp, lost_un, lost_bl, lost_df = out.get(key, (0, 0, 0, 0, 0))
                out[key] = (cap + max(0, n - un - blind - dark), exp + n,
                            lost_un + un, lost_bl + blind, lost_df + dark)
    if kept < min_hours:
        return None, "UNKNOWN (only %d retained hours in the trailing %s)" % (kept, window_name), None
    if oldest is None or ((window_name == "24h" or offset) and oldest > cutoff):
        return None, "UNKNOWN (feature store tail does not reach a %s back)" % (
            "day" if window_name == "24h" else "week"), None
    if not out:
        return None, "UNKNOWN (no camera counts in the trailing %s)" % window_name, None
    return out, kept, oldest <= cutoff


def _supply_band(hour, t):
    """The supply band a store row belongs to: "night" (22-09Z) or "day", from its hour label.

    Falls back to the epoch's UTC hour when the label is missing or malformed, and to
    None when neither is readable (the row still counts for the room total).
    """
    h = None
    if isinstance(hour, str) and len(hour) >= 13 and hour[10] == "T":
        try:
            h = int(hour[11:13])
        except ValueError:
            h = None
    if h is None and _num(t):
        h = time.gmtime(t).tm_hour
    if h is None or not 0 <= h <= 23:
        return None
    start, end = CAMERA_SUPPLY_NIGHT
    return "night" if (h >= start or h < end) else "day"


def _camera_supply_status_line(site, now, window_s, window_name, min_hours):
    """Summarize camera delivery over a complete window, using counts only."""
    start, end = CAMERA_SUPPLY_NIGHT
    prefix = "camera supply %s (night %02d-%02dZ)" % (window_name, start, end)
    supply, info, complete = _camera_supply(site, now, window_s, min_hours, window_name)
    if supply is None:
        return prefix + " " + info
    expected_hours = window_s // 3600
    missing_hours = max(0, expected_hours - info) if complete else 0
    if missing_hours:
        hour_word = "hour" if missing_hours == 1 else "hours"
        verb = "has" if missing_hours == 1 else "have"
        coverage = "; %d %s %s no hourly store row (%d/%d hours read)" % (
            missing_hours, hour_word, verb, info, expected_hours)
    else:
        coverage = "; %d hours read" % info
    parts = []
    gaps = []
    short = []
    for key in sorted(supply, key=str):
        cap, exp, lost_un, lost_bl, lost_df = supply[key]
        pct = 100 * cap // exp if exp else 0
        room, band = (key if isinstance(key, tuple) else (key, None))
        label = room if band is None else "%s (%s)" % (room, band)
        summary = "%s %d%%" % (label, pct)
        if exp and pct >= CAMERA_SUPPLY_GAP_PCT and (lost_un or lost_bl or lost_df):
            reasons = []
            if lost_un:
                reasons.append("%d unavailable" % lost_un)
            if lost_bl:
                reasons.append("%d blind" % lost_bl)
            if lost_df:
                reasons.append("%d dark/flat" % lost_df)
            summary += " (%s)" % " + ".join(reasons)
        parts.append(summary)
        if not exp:
            continue
        if pct < CAMERA_SUPPLY_GAP_PCT:
            gaps.append((label, pct, cap, exp, lost_un, lost_bl, lost_df))
        elif band == "day" and pct < CAMERA_SUPPLY_DAY_GAP_PCT:
            # A day band above the shared threshold is not the standing gap the night
            # band is, but most of its frames were still lost; naming it keeps a
            # 70% day share from reading as healthy beside a 15% night share.
            short.append((label, pct, cap, exp, lost_un, lost_bl, lost_df))
    short_text = ""
    if short:
        # The band's share and its losses, without the raw counts: the gap text
        # above carries them when the same band is also below the shared
        # threshold, and repeating "captured N of M" pushed the line's last row
        # to a single word ("dark/flat") in the live pane (2026-12-13 07:32Z).
        short_text = "; day bands short of %d%%: %s" % (
            CAMERA_SUPPLY_DAY_GAP_PCT,
            "; ".join("%s %d%%%s" % (
                label, pct, _lost_text(lost_un, lost_bl, lost_df))
                for label, pct, cap, exp, lost_un, lost_bl, lost_df in short))
    if not gaps:
        return "%s: %s of recorded capture attempts; every room above the %d%% threshold%s%s" % (
            prefix, ", ".join(parts), CAMERA_SUPPLY_GAP_PCT, coverage, short_text)
    named = "; ".join("%s captured %d of %d recorded attempts (%d%%)%s" % (
        label, cap, exp, pct, _lost_text(lost_un, lost_bl, lost_df))
        for label, pct, cap, exp, lost_un, lost_bl, lost_df in gaps)
    return "%s: %s — a standing gap, not one failed attempt; %s%s%s" % (
        prefix, named, ", ".join(parts), coverage, short_text)


def camera_supply_line(site, now):
    """One derived status line: the share of camera frames each room delivered this week.

    A frame line only says when the newest picture arrived, and the attempt line only the newest
    try, so a room whose camera fails for hours every day looks like a momentary fault. This line
    reads the retained hourly store (counts only, never frames) and names a room whose standing
    delivery is below CAMERA_SUPPLY_GAP_PCT. Each room is also split into night (22-09Z, printed in
    the line) and day, so a room at 43% overall is not read as equally broken around the clock. The
    band is a fixed hour split, not the map's night prior window (21-05Z), and it does not claim why
    the night share is lower: the attempt records only say the host did not answer.
    A named gap says how its lost frames split between unavailable (the camera or its host did not
    answer: reachability), blind (the lens saw nothing usable: aim, cover, darkness), and
    dark/flat (near-black flat ok frames the producer excludes), because
    the causes point at different repairs. Missing or thin data stays UNKNOWN.
    """
    return _camera_supply_status_line(site, now, CAMERA_SUPPLY_WINDOW_S, "7d", CAMERA_SUPPLY_MIN_HOURS)


def camera_supply_recent_line(site, now):
    """Short-window companion: recent delivery complements the trailing-week pattern."""
    return _camera_supply_status_line(
        site, now, CAMERA_SUPPLY_RECENT_WINDOW_S, "24h", CAMERA_SUPPLY_RECENT_MIN_HOURS)


def _lost_text(lost_un, lost_bl, lost_df=0):
    """The reason split of a gap's lost frames, or "" when no reason was counted.

    A dark/flat ok frame (near-black and flat, status still ok) is a third
    cause apart from unavailable and blind: the producer excludes it from
    usable frames, and counting it as captured would report delivery the
    lens did not make."""
    parts = []
    if lost_un:
        parts.append("%d unavailable" % lost_un)
    if lost_bl:
        parts.append("%d blind" % lost_bl)
    if lost_df:
        parts.append("%d dark/flat" % lost_df)
    if not parts:
        return ""
    if len(parts) == 1:
        return ", all %d lost frames %s" % (
            lost_un + lost_bl + lost_df, parts[0].split(" ", 1)[1])
    return ", lost %s" % " + ".join(parts)


def audio_stall_clause(site, now):
    """Explain a stale listener row when capture is fresh but analysis is behind."""
    path = os.path.join(site, "spatial", "work", "household", "audio-listener-status.json")
    try:
        with open(path, "rb") as fh:
            doc = json.load(fh)
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
    if not isinstance(doc, dict) or doc.get("state") != "LISTENING":
        return ""
    stamp, captured, analysed = doc.get("t"), doc.get("coverage_captured"), doc.get("coverage")
    if not (_num(stamp) and _num(captured) and _num(analysed)):
        return ""
    age = now.timestamp() - stamp
    if age > 120 or age < -60 or captured < 0.9 or analysed > captured - 0.1:
        return ""
    return "; mic capture %d%%, analysis %d%% (analysis behind)" % (
        round(captured * 100), round(analysed * 100))


def audio_suspend_clause(site, now):
    """Name an active household stop: a stale listener row then has a known cause, not a stall.

    The listener records suspension but writes no analysed rows while stopped, so a
    reader of the map cannot tell a stop from a dead listener by the row age alone
    (2026-12-10 22:1xZ: status SUSPENDED until 22:43Z, newest row ~26 min old).
    """
    path = os.path.join(site, "spatial", "work", "household", "audio-suspend.json")
    try:
        with open(path, "rb") as fh:
            until = float(json.load(fh)["until"])
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        return ""  # unreadable: the row age already reads UNKNOWN; do not claim a stop
    if not until > now.timestamp():
        return ""
    return "; capture suspended by a household stop until %s" % time.strftime(
        "%H:%MZ", time.gmtime(until))


def audio_unheard_detail(path, now, window_s=None, gap_s=None):
    """(total_seconds, gaps) of listener blind time in the last ``window_s``.

    A gap longer than ``gap_s`` between consecutive rows (and the trailing gap
    from the newest row to ``now``, plus any lead-in from the window start) is
    time the listener left no evidence of hearing, e.g. a containment trip
    killed it. ``gaps`` lists those intervals as (start, end) in time order so a
    reader can tell when the blindness happened, not only how much. Reads the
    log backwards only until it crosses the window, so a day of rows costs about
    a day's bytes. Returns None when the log is unreadable (UNKNOWN, never
    zero); a readable log with no row in the window reports the whole window as
    one gap ending at ``now``.
    """
    window_s = AUDIO_UNHEARD_WINDOW_S if window_s is None else window_s
    gap_s = AUDIO_UNHEARD_GAP_S if gap_s is None else gap_s
    ws = now - window_s
    ts = []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            pos = fh.tell()
            rest = b""
            stop = False
            while pos > 0 and not stop:
                step = min(65536, pos)
                pos -= step
                fh.seek(pos)
                chunk = fh.read(step) + rest
                lines = chunk.split(b"\n")
                rest = lines[0]
                for line in reversed(lines[1:]):
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or row.get("room") != "livingroom":
                        continue
                    t = row.get("t")
                    if not isinstance(t, (int, float)):
                        continue
                    if t < ws:
                        stop = True
                        break
                    if t <= now:
                        ts.append(t)
            if not stop:
                try:
                    row = json.loads(rest)
                except ValueError:
                    row = None
                if isinstance(row, dict) and row.get("room") == "livingroom":
                    t = row.get("t")
                    if isinstance(t, (int, float)) and ws <= t <= now:
                        ts.append(t)
    except OSError:
        return None
    if not ts:
        return float(window_s), [(ws, now)]
    ts.reverse()
    total = 0.0
    gaps = []
    prev = ws
    for t in ts:
        if t - prev > gap_s:
            total += t - prev
            gaps.append((prev, t))
        prev = t
    if now - prev > gap_s:
        total += now - prev
        gaps.append((prev, now))
    return total, gaps


def audio_unheard_minutes(path, now, window_s=None, gap_s=None):
    """Minutes of the last ``window_s`` with no living-room audio row; None unreadable."""
    detail = audio_unheard_detail(path, now, window_s=window_s, gap_s=gap_s)
    if detail is None:
        return None
    return int(detail[0] // 60)


def _unheard_clause(path, ts):
    """State how much of the last day had no living-room rows; unknown stays named."""
    minutes = audio_unheard_minutes(path, ts)
    if minutes is None:
        return "; unheard UNKNOWN (audio log unreadable)"
    if minutes:
        return "; unheard %d min of the last 24 h" % minutes
    return ""


def audio_room_line(site, now):
    """Newest living-room speech and listener row as derived ages, or UNKNOWN; no transcript text."""
    path = os.path.join(site, "spatial", "work", "household", "audio.jsonl")
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            start = max(0, size - AUDIO_TAIL_BYTES)
            fh.seek(start)
            raw = fh.read().decode("utf-8", "replace")
    except OSError:
        return "audio livingroom UNKNOWN (no audio log)"
    lines = raw.splitlines()
    if start and not raw.startswith("\n"):
        lines = lines[1:]       # a partial first row is never a reading
    newest = oldest = speech = None
    newest_analysed = oldest_analysed = None
    newest_status = None
    stamps = []
    analysed_stamps = []
    dropped_stamps = []
    dropped_levels = []

    for line in lines:
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(row, dict) or row.get("room") != "livingroom":
            continue
        t = row.get("t")
        if not _num(t):
            continue
        if newest is None or t > newest:
            newest = t
            newest_status = row.get("status")
        if oldest is None or t < oldest:
            oldest = t
        stamps.append(t)
        if row.get("status") not in ("SILENT_OR_DROPPED", "UNKNOWN"):
            analysed_stamps.append(t)
            if newest_analysed is None or t > newest_analysed:
                newest_analysed = t
            if oldest_analysed is None or t < oldest_analysed:
                oldest_analysed = t
        elif row.get("status") == "SILENT_OR_DROPPED":
            dropped_stamps.append(t)
            if _num(row.get("rms")):
                dropped_levels.append(row["rms"])
        if row.get("status") in AUDIO_SPEECH and (speech is None or t > speech):
            speech = t
    age = None if newest is None else now.timestamp() - newest
    if age is None or age < -60 or age > AUDIO_FRESH_S:
        return "audio livingroom UNKNOWN (no fresh listener row%s%s)%s" % (
            audio_suspend_clause(site, now), audio_stall_clause(site, now),
            _unheard_clause(path, now.timestamp()))
    if oldest is None:
        return "audio livingroom UNKNOWN (no dated listener row)"
    rhythm = "; " + hint_count_clause(path, now)
    unheard = _unheard_clause(path, now.timestamp())
    # A row's t is its segment start and rows appear only when a cycle finishes, so a
    # large age can be one slow cycle rather than a stalling listener. Give the measured
    # spacing beside the age so a reader can tell the two apart instead of guessing.
    cadence = row_cadence(stamps)
    slow = ""
    if cadence is not None and age > AUDIO_CADENCE_MIN_AGE_S:
        slow = "; rows %.0f s apart here" % cadence
    # A row stamped a few seconds after the map's NOW (the listener runs while the
    # map renders) is not a negative age: clamp like the speech age, or the line
    # reads "listener row -3 s old" (live 2026-12-11 07:37Z).
    row_age = max(0.0, age)
    # A SILENT_OR_DROPPED row was never transcribed: it proves the listener is
    # alive, not that the audio was checked. When the newest row dropped, name
    # the last analysed row so "no speech" is bounded by analysed coverage.
    dropped = ""
    if newest_status == "SILENT_OR_DROPPED":
        # The gate drops below RMS 300, and the living-room mic's own floor sits near that
        # threshold (tail median 232 over 172 drops; daily medians 206-270). A bare "dropped as
        # silence" reads as a quiet room, so quote the median dropped level: a level at the
        # floor means the gate, not the room, decided this row.
        level = ""
        if dropped_levels:
            ordered_levels = sorted(dropped_levels)
            mid = len(ordered_levels) // 2
            median = (ordered_levels[mid] if len(ordered_levels) % 2
                      else (ordered_levels[mid - 1] + ordered_levels[mid]) / 2)
            level = "; dropped rows here median RMS %d (gate 300)" % round(median)
        if newest_analysed is None:
            dropped = "; newest segment dropped at the energy gate, no analysed audio in tail" + level
        else:
            # Put "last analysed" before the drop status and keep the drop clause short:
            # the map's reserved pane row keeps whole "; " clauses up to MAX_WIDTH, and the
            # earlier wording filled the row before "last analysed" and the drop status both
            # fit (live 2026-12-19 15:44Z). The analysed age says the listener still works;
            # "dropped at gate" says why no newer speech appeared.
            dropped = "; last analysed %s ago; dropped at gate%s" % (
                _age_text(max(0.0, now.timestamp() - newest_analysed)), level)
    sparse = ""
    if speech is None and len(analysed_stamps) >= 2:
        ordered = sorted(analysed_stamps)
        worst_gap = worst_dropped = 0
        for a, b in zip(ordered, ordered[1:]):
            n_dropped = sum(1 for d in dropped_stamps if a < d < b)
            if n_dropped and b - a > worst_gap:
                worst_gap, worst_dropped = b - a, n_dropped
        if worst_gap > 180:
            sparse = "; analysed gap up to %s inside that span (%d dropped segments)" % (
                _age_text(worst_gap), worst_dropped)
    if speech is None:
        since = oldest_analysed if newest_status == "SILENT_OR_DROPPED" and oldest_analysed is not None else oldest
        return "audio livingroom: no speech in last %s; listener row %s old%s%s%s%s%s" % (
            _age_text(max(0.0, now.timestamp() - since)), _age_text(row_age), unheard, slow, dropped,
            sparse, rhythm)
    return "audio livingroom: speech %s ago; listener row %s old%s%s%s%s (not a person claim)" % (
        _age_text(max(0.0, now.timestamp() - speech)), _age_text(row_age), unheard, slow, dropped,
        rhythm)


def row_cadence(stamps):
    """Median gap between consecutive listener rows, or None with fewer than three rows.

    The tail is a few rows of an append-only log; a median ignores the one long pause the
    listener takes while a slow cycle runs. Too few rows to have a middle gap is UNKNOWN,
    never an assumed cadence.
    """
    ordered = sorted(stamps)
    gaps = [b - a for a, b in zip(ordered, ordered[1:]) if b >= a]
    if len(gaps) < 2:
        return None
    gaps.sort()
    mid = len(gaps) // 2
    return gaps[mid] if len(gaps) % 2 else (gaps[mid - 1] + gaps[mid]) / 2


def hint_count_clause(path, now):
    """Wake-word hints heard in the living room inside the trailing 7-day window, off the log itself.

    A hint is the listener hearing the wake word ("mishe"), so the line says that
    in plain words and gives the age of the newest one: a count alone leaves a
    person unable to tell "heard yesterday" from "heard a week ago".
    The freshness tail (AUDIO_TAIL_BYTES) spans about an hour, so a count taken from
    it is not a 7-day count: it printed a 7-day label over a ~1-hour tail. Scan
    backward from the end, stopping at the first row older than the cutoff or at
    AUDIO_HINT_SCAN_BYTES, and say how far the scan actually reached so a capped
    scan is never read as 7 days.
    """
    cutoff = now.timestamp() - AUDIO_HINT_WINDOW_S
    hints = 0
    scanned = 0
    oldest = None
    newest_hint = None
    reached = False       # a dated row older than the cutoff was seen
    chunk = 1 << 20
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            pos = size
            rest = b""
            while pos > 0 and scanned < AUDIO_HINT_SCAN_BYTES:
                step = min(chunk, pos, AUDIO_HINT_SCAN_BYTES - scanned)
                pos -= step
                fh.seek(pos)
                block = fh.read(step) + rest
                scanned += step
                lines = block.split(b"\n")
                # A block that does not begin the file starts mid-row: keep its
                # first fragment for the next (earlier) read. The file's own first
                # line is complete and must be counted too.
                if pos > 0:
                    rest = lines[0]
                    lines = lines[1:]
                else:
                    rest = b""
                for line in reversed(lines):
                    try:
                        row = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(row, dict):
                        continue
                    t = row.get("t")
                    if not _num(t):
                        continue       # undated rows cannot locate the window edge
                    if t < cutoff:
                        reached = True
                        break
                    if oldest is None or t < oldest:
                        oldest = t
                    if row.get("room") == "livingroom" and row.get("status") == "HINT":
                        hints += 1
                        if newest_hint is None or t > newest_hint:
                            newest_hint = t
                if reached:
                    break
    except OSError:
        return "wake-word hints UNKNOWN (audio log unreadable)"
    last = ("" if newest_hint is None
            else ", newest %s ago" % _age_text(max(0.0, now.timestamp() - newest_hint)))
    exhausted = pos == 0  # the scan saw the file's first row
    if not reached and not exhausted:
        # The scan cap, not the window, ended it: say how far it reached so the
        # count is never read as a full 7-day count.
        where = ("%d KB" % (scanned // 1000) if scanned < (1 << 20)
                 else "%d MB" % (scanned // (1 << 20)))
        span = ("" if oldest is None
                else ", oldest scanned %s ago" % _age_text(max(0.0, now.timestamp() - oldest)))
        return "wake-word hints %d in latest %s searched (7d cutoff not reached%s%s)" % (
            hints, where, span, last)
    return "wake-word hints %d in 7d%s" % (hints, last)


def rssi_motion_status_line(site, now):
    """Compact router-station RSSI/camera correlation verdict; not occupancy evidence."""
    path = os.path.join(site, "senses", "map", "rssi-motion-router-station.json")
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return "rssi-motion router-station: UNKNOWN (report missing/unreadable; correlation only, not occupancy)"
    if not isinstance(doc, dict) or doc.get("vantage") != "router-station":
        return "rssi-motion router-station: UNKNOWN (report malformed; correlation only, not occupancy)"
    generated = _parse(doc.get("generated_utc"))
    input_age = doc.get("newest_rssi_age_s")
    numeric_age = (isinstance(input_age, (int, float)) and not isinstance(input_age, bool)
                   and math.isfinite(input_age))
    gen_age = None if generated is None else (now - generated).total_seconds()
    gen_ok = gen_age is not None and -60 <= gen_age <= 2 * 3600
    # newest_rssi_age_s is relative to generated_utc, not to now: add the report age so the
    # pane does not keep calling an hour-old report's row "2 min old", and judge the 6 h bound
    # on the row's age now rather than on its age when the report was written.
    current_age = (input_age + max(0.0, gen_age)) if (numeric_age and gen_ok and input_age >= 0) else None
    age_ok = current_age is not None and current_age <= 6 * 3600
    if not (age_ok and gen_ok):
        return "rssi-motion router-station: UNKNOWN (report/newest RSSI stale; correlation only, not occupancy)"
    house = doc.get("house")
    state = doc.get("state")
    if not isinstance(house, dict) or state not in ("SIGNAL", "NO_SIGNAL"):
        return "rssi-motion router-station: UNKNOWN (verdict unavailable; correlation only, not occupancy)"
    auc = house.get("auc") if isinstance(house.get("auc"), dict) else {}
    pvals = house.get("p_shift_null") if isinstance(house.get("p_shift_null"), dict) else {}
    strat = house.get("stratified_by_hour") if isinstance(house.get("stratified_by_hour"), dict) else {}
    strat_p = strat.get("p_shift_null") if isinstance(strat.get("p_shift_null"), dict) else {}
    joined, active = house.get("joined"), house.get("active")
    nums = (auc.get("rssi_std"), auc.get("level_dev"), pvals.get("rssi_std"), strat_p.get("rssi_std"), joined, active)
    if any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) for v in nums):
        return "rssi-motion router-station: UNKNOWN (summary incomplete; correlation only, not occupancy)"
    gate_txt = ""
    if state == "NO_SIGNAL":
        try:
            try:
                import rssi_motion as _rssi_motion
            except ImportError:
                from tools import rssi_motion as _rssi_motion
            failed = _rssi_motion.gate_line(house)
        except Exception:
            failed = ""
        if failed:
            gate_txt = " (gate: %s)" % failed
    companion = ""
    cpath = os.path.join(site, "senses", "map", "rssi-motion-router-station-60m.json")
    try:
        with open(cpath, encoding="utf-8") as fh:
            cdoc = json.load(fh)
        if isinstance(cdoc, dict):
            cstate = cdoc.get("state")
            if cstate == "UNKNOWN":
                cstart = _parse(cdoc.get("protocol_start_utc"))
                house60 = cdoc.get("house") if isinstance(cdoc.get("house"), dict) else {}
                reason = cdoc.get("reason") or house60.get("reason") or ""
                if cstart is not None and now < cstart:
                    companion = "; 60m UNKNOWN pre-start"
                elif "no usable camera coarse buckets since protocol start" in str(reason):
                    companion = "; 60m UNKNOWN (no usable camera coarse buckets yet)"
                else:
                    # The companion report names why it is not yet UNKNOWN-with-a-verdict:
                    # "need >= 300 joined buckets and >= 20 active" plus its progress. A bare
                    # "60m UNKNOWN" left the reader unable to tell a broken study from one
                    # still collecting; the signal line already prints this same clause.
                    c_joined, c_active = house60.get("joined"), house60.get("active")
                    tail = ""
                    if (isinstance(c_joined, int) and not isinstance(c_joined, bool)
                            and isinstance(c_active, int) and not isinstance(c_active, bool)):
                        tail = " (%d joined, %d active so far)" % (c_joined, c_active)
                    reason = reason.strip() if isinstance(reason, str) else ""
                    if reason:
                        companion = "; 60m UNKNOWN %s%s" % (reason, tail)
                    elif tail:
                        companion = "; 60m UNKNOWN%s" % tail
                    else:
                        companion = "; 60m UNKNOWN"
            elif cstate in ("SIGNAL", "NO_SIGNAL"):
                companion = "; 60m %s" % cstate
    except (OSError, ValueError):
        pass
    return ("rssi-motion router-station: %s%s (correlation only, not occupancy); "
            "AUC std %.3f level %.3f; day-shift p=%.3f; hour p=%.3f; %d buckets (%d active); input RSSI %s old%s"
            % (state, gate_txt, auc["rssi_std"], auc["level_dev"], pvals["rssi_std"], strat_p["rssi_std"],
               joined, active, _age_text(current_age), companion))

def derived_status_lines(site, state, now, phone_history=None):
    """The derived status lines both the saved map twin and the terminal view draw."""
    # Sensor validity first: which vantage is answering decides whether the
    # RSSI evidence above means anything, and whether the bedroom camera
    # attempts are landing decides whether the camera ages above mean
    # anything. Both outrank the daily-pattern notes in the pane cut, or the
    # cut hides exactly the evidence that would interpret the core lines
    # (2026-12-12: vantages sat 12th, attempt line 10th, both invisible while
    # their core UNKNOWNs showed).
    lines = [
        vantage_freshness_clause(site, now),
        camera_attempt_line(site, now),
        night_prior_line(site, state, now),
        "activity age = time since the newest usable 15-min bucket ended; bar is that age, not camera health",
        bedroom_quiet_line(site, now),
        learned_prior_line(site, now),
        learned_prior_brier_line(site, now),
        learned_day_prior_line(site, now),
        camera_room_bias_line(site, now),
        camera_supply_line(site, now),
        camera_supply_recent_line(site, now),
        audio_room_line(site, now),
        phone_outage_line(site, now),
        phone_history,
        phone_accel_line(site, now),
    ]
    return [ln for ln in lines if ln]


def attach_network_clause(site, phone, now_ts):
    """Attach the bounded router/LAN sighting to a stale phone doc; '' when UNKNOWN.

    Both the tile-map model (model_from_site) and the rendered apartment-map text
    twin (map_render.tile_text) must carry the same clause; a silent phone's
    "peer offline" line otherwise reads as off or away while the router still sees it.
    """
    if phone is not None and phone.get("status") == "stale":
        # The router/LAN sighting says whether it is powered and associated at home;
        # the same bounded network-devices read as household-phones, empty when UNKNOWN.
        try:
            tools_dir = os.path.dirname(os.path.abspath(__file__))
            if tools_dir not in sys.path:
                sys.path.insert(0, tools_dir)
            import household_collector
            phone["network_clause"] = household_collector.redmi_network_clause(site, now_ts)
        except Exception:
            phone["network_clause"] = ""
    return phone


def model_from_site(site, now, phone_path=None):
    """Load the derived files under SITE and build the model. Missing files are UNKNOWN.

    The Redmi10 peer-delivery reading comes from SITE/discovery/latest.json,
    the renewed producer snapshot; it is read for the newest observation with
    that id and absent means UNKNOWN, never assumed presence.
    """
    mapdir = os.path.join(site, "senses", "map")
    floor, floor_reason = None, "missing"
    try:
        with open(os.path.join(mapdir, "floorplan.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        if isinstance(doc, dict) and isinstance(doc.get("rooms"), list):
            floor, floor_reason = doc, None
        else:
            floor_reason = "has no rooms list"
    except (OSError, ValueError) as exc:
        floor_reason = "unreadable (%s)" % type(exc).__name__
    state, state_reason = None, "missing or unreadable"
    try:
        with open(os.path.join(mapdir, "map-state.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        if isinstance(st, dict):
            state, state_reason = st, None
    except (OSError, ValueError):
        pass
    phone_file = phone_path or os.path.join(site, "spatial", "work", "household", "phones.jsonl")
    peer_file = os.path.join(site, "discovery", "latest.json")
    phone, stability = phone_and_history(phone_file, now, peer_file)
    phone = attach_network_clause(site, phone, now.timestamp())
    model = build_model(floor, floor_reason, state, state_reason, phone, now, stability)
    motion = rssi_motion_status_line(site, now)
    conf_at = next((i for i, s in enumerate(model["status"]) if s.startswith("map confidence")), None)
    if conf_at is None:
        model["status"].append(motion)
    else:
        model["status"].insert(conf_at, motion)
    model["status"].extend(derived_status_lines(site, state, now, phone_history=model.get("phone_history")))
    return model

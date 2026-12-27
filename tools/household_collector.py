#!/usr/bin/env python3
"""One-shot household samplers, run by duties (not by a terminal window).

  camera --room NAME --source webcam|mac [--target HOST] --site SITE
      Captures one camera frame through tools/camera_signature.py, keeps only the
      derived grid, classifies a blind camera (lens covered, dark or flat image)
      and appends one row to spatial/work/household/signatures.jsonl. A
      sustained dark run at an hour the room's own history shows dark-then-lit
      (night lights-out, or the daytime band) stays ok+dark_flat with
      dark_routine (not blind RED).

  phones --site SITE
      Reads the newest Note3 sensor sample and the live Redmi10 stream log,
      appends one row to spatial/work/household/phones.jsonl.

Exit codes follow the duty runner: 0 = fresh and valid (GREEN), 2 = observed blind
camera (RED), 1 = cannot tell (a crash or failed local capture; the runner fails the
unit). phones and the bedroom Mac camera exit 4 when their input is stale, missing or
unreachable: those duties declare 4 as an unknown code, so the signal ages to UNKNOWN
without failing the unit. Every run prints one JSON line on stdout, which becomes the
duty detail.
"""
from __future__ import annotations

import argparse
import datetime
import glob
import importlib.util
import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
NOTE3_MAX_AGE_S = 300.0
REDMI_MAX_AGE_S = 900.0
REDMI_NETWORK_NAME = "Redmi-10"
NETWORK_DEVICES_MAX_AGE_S = 900.0  # three missed network-devices runs; matches ROUTER_STALE_S
NETWORK_DEVICES_TAIL_BYTES = 64 * 1024
BLIND_DARK_LUMA = 4.0           # a covered lens reads near-black; a dusk living room sits near 15
BLIND_DARK_STDEV = 3.0          # ... with almost no structure
BLIND_RUN_SAMPLES = 5           # the dark-and-flat condition must hold for this many consecutive samples
BLIND_RUN_MIN_S = 300.0         # ... spanning at least this long
BLIND_MAX_GAP_S = 180.0         # floor for a gap that means the run was not observed continuously
BLIND_GAP_PERIODS = 2           # ... but a room sampled every 240 s steps 240 s between frames
NIGHT_DARK_LOOKBACK_S = 30 * 86400.0   # retained room history used to learn recurring dark hours
NIGHT_DARK_MAX_BYTES = 10 * 1024 * 1024  # bounded tail (~30 days at the measured 360 KB/day)
NIGHT_DARK_MIN_NIGHTS = 2       # earlier dates that went near-black in the band and lit again
NIGHT_DARK_START_HOUR = 21      # UTC dark side of the night: bedroom blind runs observed 21:42-06:24Z
NIGHT_DARK_END_HOUR = 7
NIGHT_DARK_RECOVERY_LUMA = 10.0  # a lit frame after the dark hours (bedroom daytime reads ~70)
NIGHT_DARK_RECOVERY_HOUR = 12    # recovery counts only on the same morning date before noon
DAY_DARK_BAND_HOURS = 1         # daytime: the band is the current UTC hour +/- this
DAY_DARK_RECOVERY_S = 2 * 3600.0  # daytime dark runs lit again within this are the room, not a cover


def load_camsig():
    spec = importlib.util.spec_from_file_location("camsig", HERE / "camera_signature.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["camsig"] = mod
    spec.loader.exec_module(mod)
    return mod


def frame_stdev(grid: list[int]) -> float:
    return statistics.pstdev(grid) if len(grid) > 1 else 0.0


def dark_flat(grid: list[int], mean_luma: float) -> bool:
    """One frame is near-black with almost no structure. Per frame this is only a
    candidate: a dim room at dusk is also low-stdev, so blindness is decided over
    consecutive samples (decide_blind), never by one frame."""
    return mean_luma < BLIND_DARK_LUMA and frame_stdev(grid) < BLIND_DARK_STDEV


def continuity_gap(history: list[dict]) -> float:
    """The largest step still counted as continuous observation for this room.

    A fixed 180 s bound silently excluded every bedroom sample: the Mac camera is due every
    240 s (duties.json), so each dark run broke on its first step back and the bedroom lens was
    never classified blind (0 blind rows in 12060, against 27 in the living room). The bound
    follows the room's own observed cadence (median step of its recent rows, times
    BLIND_GAP_PERIODS), with BLIND_MAX_GAP_S as the floor for a fast webcam and for thin history.
    A missing or unusable timestamp is skipped; no usable step keeps the floor.
    """
    times = sorted(r["captured_at_epoch_s"] for r in history
                   if isinstance(r.get("captured_at_epoch_s"), (int, float)))
    steps = [b - a for a, b in zip(times, times[1:]) if b > a]
    if not steps:
        return BLIND_MAX_GAP_S
    return max(BLIND_MAX_GAP_S, statistics.median(steps) * BLIND_GAP_PERIODS)


def current_dark_run(history: list[dict], t: float,
                     max_gap_s: float = BLIND_MAX_GAP_S) -> tuple[float, int]:
    """Start and sample count of the consecutive dark-flat run ending at t."""
    start, count, prev_t = t, 1, t
    for row in reversed(history):
        rt = row.get("captured_at_epoch_s")
        if row.get("dark_flat") is not True or not isinstance(rt, (int, float)):
            break
        if prev_t - rt > max_gap_s:
            break
        start, count, prev_t = rt, count + 1, rt
    return start, count


def decide_blind(history: list[dict], t: float, grid: list[int], mean_luma: float,
                 max_gap_s: float = BLIND_MAX_GAP_S) -> tuple[bool, str]:
    """Return (blind, reason). history is this room's earlier rows, oldest first; a row
    carries dark_flat True only if its own frame was a dark-flat candidate. The frame is
    blind only when the candidate run is continuous (no gap over max_gap_s, the room's own
    continuity bound) and reaches BLIND_RUN_SAMPLES samples spanning BLIND_RUN_MIN_S. Pure."""
    if not dark_flat(grid, mean_luma):
        return False, ""
    start, count = current_dark_run(history, t, max_gap_s)
    span = t - start
    if count >= BLIND_RUN_SAMPLES and span >= BLIND_RUN_MIN_S:
        return True, (f"camera blind: near-black and flat for {count} samples over {span:.0f}s "
                      f"(mean luma {mean_luma:.1f}, stdev {frame_stdev(grid):.2f})")
    return False, ""


def _row_near_black(row: dict) -> bool:
    if row.get("status") == "unavailable":
        return False
    if row.get("status") == "blind" or row.get("dark_flat") is True:
        return True
    luma = row.get("mean_luma")
    return isinstance(luma, (int, float)) and math.isfinite(luma) and luma < BLIND_DARK_LUMA


def _hour_gap(a: int, b: int) -> int:
    d = abs(a - b) % 24
    return min(d, 24 - d)


def dark_routine(history: list[dict], t: float, run_start: float | None = None) -> bool:
    """True when this room's retained dark hours recovered to light, and t is in that band.

    A covered lens and an unlit room read alike frame to frame: both are near-black and
    flat. The room's own retained history separates them: a room that went near-black in
    an hour band and was lit again afterwards on at least NIGHT_DARK_MIN_NIGHTS earlier
    dates is dark then, not blind. At night (UTC 21-07) a date counts when it went
    near-black before 07 and was lit (luma >= 10) before noon the same date. In daytime
    the band is the current hour +/- DAY_DARK_BAND_HOURS and a date counts when it went
    near-black in the band and was lit again within DAY_DARK_RECOVERY_S: measured
    2026-12-20, eight daytime dark runs since 11-06 all lit again in 10-45 min. A date
    with no later lit frame never counts, and a current daytime run that has gone longer
    than DAY_DARK_RECOVERY_S without lighting (run_start given) is a covered lens too:
    past that bound the earlier recovered dates do not license routine darkness.
    """
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
        return False
    hour = time.gmtime(t).tm_hour
    night = hour >= NIGHT_DARK_START_HOUR or hour < NIGHT_DARK_END_HOUR
    if not night and isinstance(run_start, (int, float)) and not isinstance(run_start, bool) \
            and math.isfinite(run_start) and t - run_start > DAY_DARK_RECOVERY_S:
        return False
    cutoff = t - NIGHT_DARK_LOOKBACK_S
    dark_at: dict[str, float] = {}
    recovered: set[str] = set()
    for row in history:
        rt = row.get("captured_at_epoch_s")
        if isinstance(rt, bool) or not isinstance(rt, (int, float)) or not math.isfinite(rt):
            continue
        if rt >= t or rt < cutoff:
            continue
        status = row.get("status")
        if status not in ("ok", "blind"):
            continue
        when = time.gmtime(rt)
        day = time.strftime("%Y-%m-%d", when)
        if night:
            counts_dark = when.tm_hour < NIGHT_DARK_END_HOUR
            counts_light = when.tm_hour < NIGHT_DARK_RECOVERY_HOUR
        else:
            counts_dark = _hour_gap(hour, when.tm_hour) <= DAY_DARK_BAND_HOURS
            counts_light = True
        if _row_near_black(row):
            if counts_dark and (day not in dark_at or rt < dark_at[day]):
                dark_at[day] = rt
        elif status == "ok" and counts_light:
            luma = row.get("mean_luma")
            if (isinstance(luma, (int, float)) and math.isfinite(luma)
                    and luma >= NIGHT_DARK_RECOVERY_LUMA and day in dark_at
                    and rt > dark_at[day]
                    and (night or rt - dark_at[day] <= DAY_DARK_RECOVERY_S)):
                recovered.add(day)
    return len(recovered) >= NIGHT_DARK_MIN_NIGHTS


def load_room_history_long(site: str, room: str, max_bytes: int = NIGHT_DARK_MAX_BYTES) -> list[dict]:
    """One room's retained rows from a bounded tail of signatures.jsonl (oldest first)."""
    path = site_path(site, "spatial/work/household/signatures.jsonl")
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            offset = max(0, size - max_bytes)
            fh.seek(offset)
            payload = fh.read(max_bytes)
    except OSError:
        return []
    lines = payload.splitlines()
    if offset and lines:
        lines = lines[1:]
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(row, dict) and row.get("room") == room:
            rows.append(row)
    return rows


def load_room_history(site: str, room: str, limit: int = 60) -> list[dict]:
    path = site_path(site, "spatial/work/household/signatures.jsonl")
    try:
        lines = path.read_text().splitlines()[-limit * 4:]
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("room") == room:
            rows.append(row)
    return rows[-limit:]


def site_path(site: str, rel: str) -> Path:
    return Path(site) / rel


def append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def room_target(site: str, name: str):
    try:
        rooms = json.loads(site_path(site, "spatial/work/household/rooms.json").read_text())
    except (OSError, ValueError):
        return None
    for r in rooms:
        if r.get("name") == name:
            return r
    return None


def cmd_camera(args) -> int:
    camsig = load_camsig()
    room = room_target(args.site, args.room)
    if room is None or room.get("source") != args.source:
        row = {"room": args.room, "source": args.source, "status": "unavailable",
               "reason": "room or source not in rooms.json", "captured_at_epoch_s": round(time.time(), 1)}
    else:
        target = room.get("target") if args.source == "mac" else None
        row = {"room": args.room, **camsig.run(args.source, target, "/dev/video0", None)}
        if row.get("status") == "ok":
            history = load_room_history(args.site, args.room)
            row["dark_flat"] = dark_flat(row["grid"], row["mean_luma"])
            blind, reason = decide_blind(history, row["captured_at_epoch_s"], row["grid"],
                                         row["mean_luma"], continuity_gap(history))
            if blind:
                run_start, _ = current_dark_run(history, row["captured_at_epoch_s"],
                                                continuity_gap(history))
                if dark_routine(load_room_history_long(args.site, args.room),
                                row["captured_at_epoch_s"], run_start):
                    # A dark room at an hour the room's own history shows dark-then-lit
                    # is not a blind camera: keep the frame as a dark candidate
                    # (ok + dark_flat) so the signal stays an observation.
                    row["dark_routine"] = True
                else:
                    row = {k: v for k, v in row.items() if k not in ("grid",)}
                    row.update(status="blind", reason=reason)
    append(site_path(args.site, "spatial/work/household/signatures.jsonl"), row)
    print(json.dumps({k: v for k, v in row.items() if k != "grid"}, sort_keys=True))
    # 0 = ok observation (GREEN); 2 = observed blind camera (RED, recorded, not a crash);
    # 4 = input missing: the remote Mac could not be reached or captured from (UNKNOWN, unit succeeds);
    # 1 = cannot tell (unavailable config or a failed local capture), which the producer treats as a crash.
    if row.get("status") == "ok":
        return 0
    if row.get("status") == "blind":
        return 2
    if _input_missing(row):
        return 4
    return 1


def _input_missing(row) -> bool:
    # camera_signature sets a structured reason code for missing camera input, including a
    # successful remote command whose frame could not be fetched, and device_busy when every
    # bounded webcam attempt found the V4L2 input held by another process.
    # Config errors ("mac needs USER@HOST") carry no code and stay crashes (exit 1).
    code = row.get("reason_code")
    return (row.get("source") == "mac" and code in ("mac_unreachable", "mac_no_camera", "mac_capture_incomplete")) or \
           (row.get("source") == "webcam" and code == "device_busy")


def newest_note3(site: str):
    best = None
    for f in glob.glob(str(site_path(site, "spatial/work/household/note3_samples_run*.jsonl"))):
        try:
            lines = Path(f).read_text().splitlines()[-5:]
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            t = row.get("wall_ts")
            if isinstance(t, (int, float)) and (best is None or t > best["wall_ts"]):
                best = row
    return best


def note3_body_app(site: str, now: float) -> dict:
    """Receipt age of the Note3 body-app perception stream (light and RSSI).

    The adb sampler above is a different path: it can stay fresh while the
    body app's own stream has been silent for weeks. This reads the shared body
    boundary (site/body/space.json) so the summary shows both, never one alone.
    """
    try:
        data = json.loads(site_path(site, "body/space.json").read_text())
        node = next(n for n in data["nodes"] if n.get("node") == "note3")
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        return {"status": "unknown", "reason": "body-app boundary unreadable or no note3 node"}
    ages = {}
    for key in ("light", "wifi_link_rssi"):
        receipt = (node.get(key) or {}).get("consumer_receipt_epoch_s")
        ages[key] = None if not isinstance(receipt, (int, float)) else round(now - receipt, 1)
    state = node.get("node_state")
    app_state_unknown = (not isinstance(state, dict) or state.get("status") == "stale" or
                         not isinstance(state.get("observed_at_epoch_s"), (int, float)))
    known = [a for a in ages.values() if a is not None]
    if not known:
        return {"status": "unknown", "reason": "no body-app receipt for light or RSSI",
                "receipt_age_s": ages, "app_state_unknown": app_state_unknown}
    worst = max(known)
    status = "live" if worst <= NOTE3_MAX_AGE_S else "silent"
    return {"status": status, "receipt_age_s": ages, "app_state_unknown": app_state_unknown,
            "reason": (f"Note3 body-app stream silent {_silence_text(worst)} (light and RSSI)"
                       if status == "silent" else None)}


def _silence_text(seconds: float) -> str:
    """Silence duration in readable bands.

    ``%.1f days`` rendered every silence under ~71 min as "0.0 days" (the live
    03:16Z map read ``silent 0.0 days`` during a real 963 s receipt stall), which
    reads as no silence against the sampler note beside it. Below a day the
    smallest honest unit is named instead; a day or more keeps the days form.
    """
    if seconds < 3600:
        return "%.0f min" % (seconds / 60)
    if seconds < 86400:
        return "%.1f h" % (seconds / 3600)
    return "%.1f days" % (seconds / 86400)

def _age_text(age_s: float) -> str:
    """Age in the map's bands (tools/map_tiles.py ``_age_text``): seconds under
    two minutes, minutes under two hours, hours under 48 h, days beyond. Raw
    seconds for a multi-hour phone stall (live 03:58Z: ``row 11429s old`` beside
    ``3.2 h ago``) are unreadable on the pane; the numeric ``age_s`` fields stay raw.
    """
    if age_s < 120:
        return "%d s" % age_s
    if age_s < 7200:
        return "%d min" % (age_s // 60)
    if age_s < 48 * 3600:
        return "%d h" % (age_s // 3600)
    return "%.1fd" % (age_s / 86400)


def note3_summary(site: str, now: float) -> dict:
    row = newest_note3(site)
    if row is None:
        return {"status": "unavailable", "reason": "no Note3 sample"}
    age = now - row["wall_ts"]
    sensors = row.get("sensors", {})
    light = sensors.get("light", {})
    accel = sensors.get("accelerometer", {})
    light_raw = light.get("values") if light.get("status") == "ok" else None
    # Channel 0 is the same MAX88922 sensor the adb-sampler reading calibrates:
    # verified lux only inside 0-14 lux (bound 0.2), UNKNOWN outside it. Below
    # the band a bare "raw channels; lux channel not verified" told a reader
    # nothing, though this is the only Note3 light the phones row carries.
    light_note = "raw channels; lux channel not verified"
    if isinstance(light_raw, list) and light_raw and isinstance(light_raw[0], (int, float)):
        from mishe_tauftauf.discovery import (NOTE3_ADB_LIGHT_BAND_MAX_LUX,
                                             NOTE3_ADB_LIGHT_BAND_MIN_LUX)
        if NOTE3_ADB_LIGHT_BAND_MIN_LUX <= light_raw[0] <= NOTE3_ADB_LIGHT_BAND_MAX_LUX:
            light_note = (f"raw channels; ch0 {light_raw[0]:g}lux inside the calibrated "
                          f"{NOTE3_ADB_LIGHT_BAND_MIN_LUX:g}-{NOTE3_ADB_LIGHT_BAND_MAX_LUX:g} lux band")
        else:
            light_note = (f"raw channels; ch0 {light_raw[0]:g} outside the calibrated "
                          f"{NOTE3_ADB_LIGHT_BAND_MIN_LUX:g}-{NOTE3_ADB_LIGHT_BAND_MAX_LUX:g} lux band, lux UNKNOWN")
    out = {"status": "ok" if age <= NOTE3_MAX_AGE_S else "stale", "age_s": round(age, 1),
           "light_raw": light_raw,
           "light_note": light_note,
           "accel": accel.get("values") if accel.get("status") == "ok" else None,
           "battery_pct": (row.get("battery") or {}).get("level_pct"),
           "wifi_rssi_dbm": (row.get("wifi") or {}).get("rssi_dbm") if (row.get("wifi") or {}).get("status") == "ok" else None,
           "body_app": note3_body_app(site, now)}
    if out["status"] == "ok" and out["body_app"].get("status") == "silent":
        # the sampler is alive; the body app's own light/RSSI stream is not
        out["note"] = (f"sampler fresh, but {out['body_app']['reason'].split(' (')[0]}; "
                       "the raw light above comes from the sampler only")
    if out["status"] == "stale":
        out["reason"] = f"Note3 sample {_age_text(age)} old (limit {_age_text(NOTE3_MAX_AGE_S)}): sampler stopped"
    elif row.get("status") == "unknown":
        # an explicit adb-failure row is fresh by age but carries no sensor values
        out["status"] = "unknown"
        out["reason"] = f"Note3 sampler row unknown: {row.get('reason', 'no reason given')}"
    elif light.get("status") != "ok" or accel.get("status") != "ok":
        # a fresh row whose light or accelerometer is not active/ok is not a valid reading
        out["status"] = "unknown"
        out["reason"] = (f"Note3 light {light.get('reason', light.get('status', 'missing'))}; "
                         f"accel {accel.get('reason', accel.get('status', 'missing'))}")
    return out


def redmi_network_clause(site: str, now: float) -> str:
    """Compact home-Wi-Fi presence for a silent Redmi10, or '' when it is UNKNOWN.

    Reads only the newest network-devices reconciliation row (bounded tail): the
    router's association and the LAN ping, with the row's own 15-minute freshness
    bound. A missing, stale, failed or unknown probe adds no clause, never an
    absence claim; the phone can be silent to the body app while still associated.
    """
    try:
        path = site_path(site, "network/devices.jsonl")
        with path.open("rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            offset = max(0, size - NETWORK_DEVICES_TAIL_BYTES)
            fh.seek(offset)
            payload = fh.read(NETWORK_DEVICES_TAIL_BYTES)
    except OSError:
        return ""
    lines = payload.splitlines()
    if offset and lines:
        lines = lines[1:]  # first line may begin mid-record
    doc = None
    for raw in reversed(lines):
        if not raw.strip():
            continue
        try:
            candidate = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(candidate, dict):
            doc = candidate
            break
    if doc is None:
        return ""
    stamp = doc.get("at")
    if not isinstance(stamp, str):
        return ""
    try:
        ts = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return ""
    age = now - ts
    if not -NETWORK_DEVICES_MAX_AGE_S <= age <= NETWORK_DEVICES_MAX_AGE_S:
        return ""
    devices = doc.get("devices")
    entry = devices.get(REDMI_NETWORK_NAME) if isinstance(devices, dict) else None
    if not isinstance(entry, dict):
        return ""
    wifi = entry.get("wifi")
    if wifi == "ASSOCIATED":
        radio = entry.get("radio")
        if isinstance(radio, str) and radio and radio != "UNKNOWN":
            return f"; on Wi-Fi {radio}"
        return "; on Wi-Fi"
    if wifi == "ABSENT":
        return "; not on Wi-Fi"
    return ""


def redmi_summary(site: str, now: float, log_path: str | None = None) -> dict:
    """Newest Redmi10 sample, read live from the phone's stream log.

    The discovery snapshot is rewritten only every ~10 min, and its Redmi10 row is
    judged at scan time, so a phone sample read from it is minutes old and usually
    valueless. The live reader gives the row's own age and its current values.
    """
    from mishe_tauftauf.redmi10_stream import MAX_ROW_AGE_S, read_redmi10_stream
    kwargs = {} if log_path is None else {"path": log_path}
    row = read_redmi10_stream(now=now, **kwargs)
    last = row.get("last_row_epoch")
    if not isinstance(last, (int, float)):
        return {"status": "unavailable", "reason": str(row.get("sample", "no Redmi10 stream row"))}
    raw_age = now - float(last)
    reported_age = row.get("row_age_s")
    age = (float(reported_age) if isinstance(reported_age, (int, float))
           and math.isfinite(float(reported_age)) and float(reported_age) >= 0 else raw_age)
    v = row.get("values") or {}
    out = {"age_s": round(age, 1), "raw_age_s": round(raw_age, 1),
           "lux": (v.get("lux") or {}).get("value"),
           "battery_raw": (v.get("battery") or {}).get("level")}
    lag = row.get("phone_stamp_lag_s")
    if isinstance(lag, (int, float)):
        out["phone_stamp_lag_s"] = lag
    if age > REDMI_MAX_AGE_S or age < -REDMI_MAX_AGE_S:
        out["status"] = "stale"
        # The reader's 120 s gate decides freshness first; 900 s only labels a long outage as stale.
        # Naming both keeps phones.jsonl from implying that a 900 s old row was acceptable.
        effective_last = row.get("last_row_effective_epoch", last)
        last_when = datetime.datetime.fromtimestamp(float(effective_last), datetime.timezone.utc)
        now_day = datetime.datetime.fromtimestamp(float(now), datetime.timezone.utc).date()
        # A clock time alone reads as today when a phone has been silent across midnight:
        # at 19:47Z "last sent a row at 19:06:01Z (72.7 h ago)" hides that the row is from
        # Dec 16. Name the day whenever it is not today; same-day keeps the exact seconds.
        if last_when.date() == now_day:
            last_utc = last_when.strftime("%H:%M:%SZ")
        else:
            last_utc = last_when.strftime("%b %d %H:%MZ")
        out["reason"] = (f"Redmi10 phone last sent a row at {last_utc} ({age / 3600:.1f} h ago; "
                         f"row {_age_text(age)} old, reader requires <={_age_text(MAX_ROW_AGE_S)}, stale beyond {_age_text(REDMI_MAX_AGE_S)})"
                         + redmi_network_clause(site, now))
    elif row.get("state") != "verified" or not v:
        # a fresh heartbeat (or a row older than the reader's own 120 s rule) is not a reading
        out["status"] = "unknown"
        out["reason"] = str(row.get("sample", "Redmi10 stream row carries no sensor values"))
    else:
        out["status"] = "ok"
        if "wifi_rssi_dbm" not in v:
            # lux and battery are fresh, so the phone is ok; but no current Wi-Fi RSSI means no presence sighting
            out["note"] = "Wi-Fi RSSI not current (link down): no presence sighting from this phone; lux and battery only"
    return out


PHONES_UNKNOWN_EXIT = 4   # a stale, missing or valueless phone: declared unknown_codes in duties.json, not a crash


def cmd_phones(args) -> int:
    now = time.time()
    phones = {"note3": note3_summary(args.site, now), "redmi10": redmi_summary(args.site, now)}
    row = {"t": round(now, 1), **phones}
    append(site_path(args.site, "spatial/work/household/phones.jsonl"), row)
    print(json.dumps(row, sort_keys=True))
    # GREEN only when both phones are ok; the body app and the adb sampler are
    # two separate paths reported side by side in the row, so a silent body app
    # no longer masks a healthy sampler as UNKNOWN.
    all_ok = all(p["status"] == "ok" for p in phones.values())
    if all_ok:
        return 0
    return PHONES_UNKNOWN_EXIT


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    cam = sub.add_parser("camera")
    cam.add_argument("--room", required=True)
    cam.add_argument("--source", required=True, choices=("webcam", "mac"))
    cam.add_argument("--site", required=True)
    cam.set_defaults(func=cmd_camera)
    ph = sub.add_parser("phones")
    ph.add_argument("--site", required=True)
    ph.set_defaults(func=cmd_phones)
    args = parser.parse_args(argv)
    if not args.site.strip():
        parser.error("--site must name the site home; an empty value would write into the working directory")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

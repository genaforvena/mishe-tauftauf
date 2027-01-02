#!/usr/bin/env python3
"""Live window: what Mishe senses in the house.

Samples the two cameras as derived brightness grids only (no frames kept), reads the
phone streams from discovery/latest.json, appends derived samples to
spatial/work/household/signatures.jsonl, and redraws a text/ASCII picture.
Anything not measured or not validated is shown as UNKNOWN, never guessed as fact.
"""
import hashlib
import math
import importlib.util
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import textwrap
import time
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from mishe_tauftauf.body_perception import read_redmi10_dense_baseline
from mishe_tauftauf import text_around_us as tau
from mishe_tauftauf import signal_store
sys.path.insert(0, str(Path(__file__).resolve().parent))
from map_tiles import (  # noqa: E402  (shared 24h blind-time reader)
    AUDIO_UNHEARD_NOTABLE_GAP_S,
    audio_unheard_detail,
    peer_delivery_clause,
    read_peer_delivery,
)

SITE = Path(os.environ.get("MISHE_TAUFTAUF_HOME")
            or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf")
LOG = SITE / "spatial/work/household/signatures.jsonl"
LATEST = SITE / "discovery/latest.json"
AUDIO = SITE / "spatial/work/household/audio.jsonl"
AUDIO_STATUS = SITE / "spatial/work/household/audio-listener-status.json"
NOTE3_GLOB = "spatial/work/household/note3_samples_run*.jsonl"
PHONES_FILE = SITE / "spatial/work/household/phones.jsonl"
PHONES_DETAIL = SITE / "signals" / "household-phones.detail"
SIGNALS_EDGES = SITE / "signals" / "edges.jsonl"
CONTAINMENT_DIR = Path(os.environ.get("MISHE_CONTAINMENT_DIR", "/var/lib/mishe-containment"))
BUDGET_FILE = SITE / "engine" / "budget.json"
MAP_STATE_FILE = SITE / "senses" / "map" / "map-state.json"
RSSI_FP_FILE = SITE / "senses" / "map" / "rssi-fingerprint.json"
MAP_PRIORS_FILE = SITE / "senses" / "map" / "priors.json"
PATTERNS_FILE = SITE / "spatial" / "work" / "household" / "patterns.json"
RESPONDER_FILE = SITE / "spatial" / "work" / "household" / "responder.jsonl"
# A spoken/ack clip holds speaking.lock a few seconds before its start; the listener
# resumes capture one ~8 s segment after the lock is released.
SPEAKING_GAP_SLACK_S = 30.0
MAP_EVIDENCE_MAX_AGE_S = 1800
# Same source-freshness and held-out gates as tools/map_priors.py and
# tools/map_render.py; learned priors expire with their source.
PRIOR_STALE_HOURS = 48
MIN_HELDOUT = 20
MIN_HELDOUT_DAYS = 20
# Same night window as tools/map_render.py NIGHT_UTC: the bedroom night prior
# is read in 21-05Z and the day prior outside it, each under its own gate.
NIGHT_UTC = (21, 5)
# A ghost label older than this no longer places a person; the window says so plainly.
BRUNO_STALE_LABEL_H = 168
STABILITY_WINDOW_S = 7 * 24 * 3600
XTTS_DIR = Path.home() / ".local/share/tts/tts_models--multilingual--multi-dataset--xtts_v2"
XTTS_SIZE = 1867929118
TRANSCRIPT_WINDOW_S = 600
ROOMS_FILE = SITE / "spatial/work/household/rooms.json"
REPO = Path(__file__).resolve().parent.parent
OWN_FILES = (Path(__file__).resolve(),
             Path(__file__).resolve().parent / "camera_signature.py",
             Path(__file__).resolve().parent / "household_activity.py")
OWN_GIT_PATHS = ("tools/household_view.py", "tools/camera_signature.py", "tools/household_activity.py")
WINDOW_STATE = SITE / "spatial" / "work" / "household" / "window.json"
STARTED = time.time()
VERSION = "UNKNOWN"
VERSION_AT = time.time()
STAMP = None
DRAW_EVERY = 10
SHADES = " .:-=+*#%@"
SPARK = "▁▂▃▄▅▆▇█"
MIC_FULL_SCALE_RMS = 2000  # the living-room mic's top of scale: a 90th-percentile analysed row is ~2262
MAX_ROWS, MAX_COLS = 41, 170

spec = importlib.util.spec_from_file_location("camsig", Path(__file__).with_name("camera_signature.py"))
camsig = importlib.util.module_from_spec(spec)
sys.modules["camsig"] = camsig
spec.loader.exec_module(camsig)

hact_spec = importlib.util.spec_from_file_location("household_activity", Path(__file__).with_name("household_activity.py"))
hact = importlib.util.module_from_spec(hact_spec)
sys.modules["household_activity"] = hact
hact_spec.loader.exec_module(hact)
DAYLIGHT_FILE = SITE / "spatial/work/household/daylight.json"
ACTIVITY_FILE = SITE / "spatial/work/household/activity.json"
FEED_MAX_AGE_S = 1500  # the daylight and activity duties' max_age
DARK_LUMA = 4.0  # mirrors map_tiles.DARK_LUMA / daylight_curve.DARK_LUMA: no usable ok frame under it
DIM_LUMA = 20.0  # mirrors map_tiles.DIM_LUMA / map_render.DIM_LUMA / household_activity.QUIET_MIN_LUMA: below this mean luma motion is unmeasurable (sensor floor)

def _near_black(row):
    """True when an ok row carries no usable image: flagged dark_flat, or mean luma under DARK_LUMA.

    dark_flat also needs stdev < 3, so a luma-2.3 dawn frame can read ok/False while
    the room is unreadable (retained 2026-12-12/13: five such bedroom rows). Every
    'usable/last ok/seen' reader here must apply the same floor the map does, or
    this pane says 'seen/last usable minutes ago' over a frame the map calls dark.
    """
    if row.get("dark_flat") is True:
        return True
    luma = row.get("mean_luma")
    return isinstance(luma, (int, float)) and not isinstance(luma, bool) and math.isfinite(float(luma)) and luma < DARK_LUMA

def _usable_ok(row):
    return row.get("status") == "ok" and not _near_black(row)

def load_cameras():
    """Rooms come from the site's rooms.json (house data, not in the repo):
    [{"name": "living room", "source": "webcam", "every": 45},
     {"name": "bedroom", "source": "mac", "target": "USER@HOST", "every": 240}]"""
    try:
        rooms = json.loads(ROOMS_FILE.read_text())
    except (OSError, ValueError):
        rooms = []
    return {r["name"]: {"source": r["source"], "target": r.get("target"), "every": r.get("every", 60),
                        "last": 0.0, "hist": [], "dist": [], "reading": None} for r in rooms}


CAMERAS = load_cameras()


FIRST_FRAME_S = 20.0       # a new copy may take this long to draw its first frame (camera reads)
LIVENESS_S = 1.0           # how long a launched copy must stay up before it may replace the pane
FRAME_MARK = b"MISHE SENSES"  # the banner a live copy draws first


def pin_dir():
    """The release `runtime/current` names under the site, or None when unreadable."""
    try:
        pin = (SITE.resolve() / "runtime" / "current").resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return pin if pin.is_dir() else None


def loaded_release_root():
    """The site release this process was loaded from, or None for a checkout run."""
    try:
        rel = Path(__file__).resolve().relative_to((SITE.resolve() / "releases").resolve())
    except ValueError:
        return None
    parts = rel.parts
    if len(parts) >= 3 and parts[1] == "tools":
        return (SITE.resolve() / "releases") / parts[0]
    return None


def reload_files():
    """The files this copy must stay current with: the pin for a release-loaded
    pane, its own files for a checkout run (a manual run is never moved)."""
    pin = pin_dir() if loaded_release_root() is not None else None
    if pin is not None:
        return (pin / "tools" / "household_view.py", pin / "tools" / "camera_signature.py",
                pin / "tools" / "household_activity.py")
    return OWN_FILES


def own_stamp():
    files = reload_files()
    try:
        return (tuple(str(p) for p in files), tuple(p.stat().st_mtime_ns for p in files))
    except OSError:
        return None


def code_fingerprint(paths=None):
    h = hashlib.sha256()
    for p in (paths or OWN_FILES):
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"<missing>")
    return h.hexdigest()


def code_version():
    try:
        r = subprocess.run(["git", "-C", str(REPO), "log", "-1", "--format=%h %ct", "--", *OWN_GIT_PATHS],
                           capture_output=True, text=True, timeout=5)
        if r.returncode != 0 or not r.stdout.strip():
            return "UNKNOWN", None
        sha, ct = r.stdout.split()
        dirty = subprocess.run(["git", "-C", str(REPO), "diff", "--quiet", "HEAD", "--", *OWN_GIT_PATHS],
                               capture_output=True, timeout=5)
        if dirty.returncode != 0:
            sha = sha + "+dirty"
        return sha, int(ct)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "UNKNOWN", None


def report_window_state():
    try:
        WINDOW_STATE.parent.mkdir(parents=True, exist_ok=True)
        WINDOW_STATE.write_text(json.dumps({"started": STARTED, "stamp": list(own_stamp() or ()),
                                           "fingerprint": code_fingerprint(), "version": VERSION[0] if isinstance(VERSION, tuple) else VERSION}))
    except OSError:
        pass


def copy_starts(path):
    """Whether the copy at `path` imports at all (its main block disabled)."""
    probe = "import runpy, sys; runpy.run_path(sys.argv[1], run_name='reload-check')"
    try:
        r = subprocess.run([sys.executable, "-c", probe, str(path)],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if r.returncode == 0:
        return True, ""
    lines = [line for line in (r.stderr or "").splitlines() if line.strip()]
    return False, " ".join((lines[-1] if lines else f"exit {r.returncode}").split())


def first_frame_seen(proc):
    deadline = time.time() + FIRST_FRAME_S
    buf = b""
    while True:
        if FRAME_MARK in buf:
            return True
        if proc.poll() is not None:
            return False
        left = deadline - time.time()
        if left <= 0:
            return False
        ready, _, _ = select.select([proc.stdout], [], [], min(0.05, left))
        if not ready:
            continue
        chunk = os.read(proc.stdout.fileno(), 4096)
        if not chunk:
            return False
        buf += chunk


def copy_survives(path):
    """Whether the copy, launched as the loop launches it, draws a frame and keeps drawing.

    It runs with a throwaway site home so the probe never touches the live site."""
    import tempfile
    path = Path(path)
    with tempfile.TemporaryDirectory(prefix="mishe-household-reload-check-") as home:
        env = dict(os.environ, MISHE_TAUFTAUF_HOME=home, MISHE_SEED_HOME=home)
        try:
            proc = subprocess.Popen([sys.executable, str(path)], cwd=str(path.parent.parent),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"{type(exc).__name__}: {exc}"
        try:
            if not first_frame_seen(proc):
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    return False, f"the copy spins without drawing a frame within {FIRST_FRAME_S:g} s"
                lines = [l.strip() for l in proc.stderr.read().decode("utf-8", "replace").splitlines() if l.strip()]
                tail = lines[-1] if lines else ""
                reason = "the copy exits at once when it is run instead of drawing"
                return False, f"{reason}: {tail}" if tail else f"{reason} (exit {proc.returncode})"
            try:
                proc.wait(timeout=LIVENESS_S)
            except subprocess.TimeoutExpired:
                return True, ""
            return False, f"the copy draws one frame and exits (exit {proc.returncode})"
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate()


REFUSED = None  # (reason, when): the newer copy would not start; the running one keeps drawing


def maybe_reexec(stamp):
    """Re-run in place when the watched files changed and the new copy starts.

    "Watched" is the pin for a release-loaded pane (see `reload_files`), so a
    promotion heals this pane instead of leaving it on a superseded release.
    A copy that fails a probe is refused and the running one keeps drawing."""
    global REFUSED
    files = reload_files()
    cur = own_stamp()
    if cur is None or stamp is None or cur == stamp:
        REFUSED = None
        return cur if cur is not None else stamp
    main_file = files[0]
    ok, why = copy_starts(main_file)
    if not ok:
        REFUSED = (why, time.time())
        return stamp
    ok, why = copy_survives(main_file)
    if not ok:
        REFUSED = (why, time.time())
        return stamp
    REFUSED = None
    sys.stdout.flush()
    try:
        os.chdir(main_file.parent.parent)
    except OSError as exc:
        REFUSED = (f"cannot chdir to {main_file.parent.parent}: {exc}", time.time())
        return stamp
    try:
        os.execv(sys.executable, [sys.executable, str(main_file), *sys.argv[1:]])
    except OSError as exc:
        REFUSED = (f"{type(exc).__name__}: {exc}", time.time())
    return stamp


def refused_line():
    """One line for the pane when the pinned copy would not start; '' when it started."""
    if not REFUSED:
        return ""
    text = " ".join(str(REFUSED[0]).split())
    if len(text) > 116:
        text = text[:115] + "…"
    return f"EDIT REFUSED  the copy on disk does not start ({text}); still running the copy below"

STAMP = own_stamp()
VERSION = code_version()
VERSION_AT = time.time()
report_window_state()


def refresh(room, cam):
    """Read only: the household_camera duties append the signatures; this window never captures."""
    all_rows = read_rows(LOG, limit=601) or []
    cam["rows_truncated"] = len(all_rows) > 600
    mine = [r for r in all_rows[-600:] if r.get("room") == room]
    cam["rows"] = mine
    if not mine:
        cam["reading"] = {"status": "unavailable", "reason": "no duty row yet"}
        return
    cam["reading"] = mine[-1]
    ok = [r for r in mine if _usable_ok(r)]
    # A long outage can fill the whole retained window, so no success survives in
    # mine; the last usable frame is then found by scanning the log backwards.
    cam["last_ok"] = None if ok else last_ok_stamp(LOG, room)
    try:
        cam["outage_rhythm"] = outage_rhythm_file(LOG, room)
    except Exception:
        cam["outage_rhythm"] = None
    cam["hist"] = ok[-60:]
    recent = ok[-41:]  # consecutive pairs: each frame against the one before it
    cam["dist"] = [round(camsig.grid_distance(a["grid"], b["grid"]), 2)
                   for a, b in zip(recent, recent[1:])]


def spark(values, scale=20.0):
    if not values:
        return "(no samples yet)"
    return "".join(SPARK[min(7, int(v / scale * 7.999))] for v in values)


def _age_text(age_s):
    """Human age for the camera-dark line: seconds, minutes, hours under 48 h, days beyond."""
    if age_s < 120:
        return "%d s" % age_s
    if age_s < 7200:
        return "%d min" % (age_s // 60)
    if age_s < 48 * 3600:
        return "%d h" % (age_s // 3600)
    return "%.1fd" % (age_s / 86400)


def _unreachable_streak(cam, now=None):
    """Seconds of the ongoing unavailable streak for this room, or None.

    Walks the retained rows backwards from the newest; the streak ends at the
    first non-unavailable row. Any unavailable suffix counts
    (mac_unreachable, mac_no_camera, mac_capture_incomplete, codeless): one
    different failure code inside a long outage must not shrink the named span
    to the last restart (live 2026-12-15: 30 unavailable rows since 22:43Z
    with one mac_capture_incomplete at 00:41Z read 'unreachable for 10 min'
    beside 'last usable frame 2 h ago'). None when the newest row is not
    mac_unreachable or no rows exist, so a fresh camera never claims a streak.
    """
    rows = cam.get("rows") or []
    if not rows:
        return None
    newest = rows[-1]
    if newest.get("reason_code") != "mac_unreachable":
        return None
    end = newest.get("captured_at_epoch_s")
    if not isinstance(end, (int, float)):
        return None
    start = end
    for r in reversed(rows[:-1]):
        if r.get("status") != "unavailable":
            break
        t = r.get("captured_at_epoch_s")
        if isinstance(t, (int, float)):
            start = min(start, t)
    if now is None:
        now = time.time()
    return max(0.0, now - start)

def _preceding_blind_run(cam, now=None):
    """(seconds, truncated) of the blind/dark_flat run ending before an unavailable streak, or None.

    A camera can answer with near-black flat frames for an hour and only then
    stop answering upload (live 2026-12-13: blind 13:36-14:13Z, unreachable
    from 14:17Z). The unavailable line alone then reads as ~12 min unseen,
    hiding the longer blind period; name it so the room's unseen span is not
    shrunk to the last failure kind. Any status=unavailable suffix counts
    (mac_unreachable, mac_no_camera, mac_capture_incomplete, codeless): a
    blind run before any of them is the same shrink. Seconds run from the
    run's first row to now; truncated (a lower bound) when the retained
    rows start inside the run with no preceding usable row.
    """
    rows = cam.get("rows") or []
    if not rows or rows[-1].get("status") != "unavailable":
        return None
    idx = len(rows) - 1
    while idx >= 0 and rows[idx].get("status") == "unavailable":
        idx -= 1
    run = []
    while idx >= 0 and _near_black(rows[idx]):
        run.append(rows[idx])
        idx -= 1
    if not run:
        return None
    start = run[-1].get("captured_at_epoch_s")
    if not isinstance(start, (int, float)):
        return None
    truncated = idx < 0 and bool(cam.get("rows_truncated"))
    if now is None:
        now = time.time()
    return max(0.0, now - start), truncated


_RHYTHM_CACHE = {}


def _long_outage_runs(rows, min_dur_s=7200.0):
    """(start, end) epochs of consecutive unavailable rows lasting min_dur_s, in log order."""
    runs = []
    start = end = None
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("status") == "unavailable":
            t = r.get("captured_at_epoch_s")
            if isinstance(t, bool) or not isinstance(t, (int, float)):
                continue
            if start is None:
                start = t
            end = t
        elif start is not None:
            if end - start >= min_dur_s:
                runs.append((start, end))
            start = end = None
    if start is not None and end - start >= min_dur_s:
        runs.append((start, end))
    return runs


def _quartile(values, p):
    vals = sorted(values)
    pos = (len(vals) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)


def outage_rhythm(rows, min_dur_s=7200.0, min_runs=5):
    """Clock windows of a room's retained long outages, or None when history is thin.

    A reader seeing UNKNOWN: unreachable for twenty minutes cannot tell tonight's
    failed upload from the Mac's recurring night outage. Group consecutive
    unavailable rows into runs, keep runs of at least min_dur_s, and report the
    middle half (quartiles) of onset hours in a night coordinate (12Z..next 11Z
    so a start near midnight is not split) and of return hours, plus the run
    count and retained span in days. Fewer than min_runs long runs, or less than
    a day of retained rows, is UNKNOWN (None), never a claimed pattern.
    """
    runs = _long_outage_runs(rows, min_dur_s)
    if len(runs) < min_runs:
        return None
    stamps = [r.get("captured_at_epoch_s") for r in rows
              if isinstance(r, dict)
              and not isinstance(r.get("captured_at_epoch_s"), bool)
              and isinstance(r.get("captured_at_epoch_s"), (int, float))]
    if len(stamps) < 2:
        return None
    span_s = max(stamps) - min(stamps)
    if span_s < 86400:
        return None
    starts, ends = [], []
    for start, end in runs:
        h = datetime.fromtimestamp(start, timezone.utc).hour
        starts.append(h if h >= 12 else h + 24)
        ends.append(datetime.fromtimestamp(end, timezone.utc).hour)

    def hour_window(vals):
        a = int(round(_quartile(vals, 0.25))) % 24
        b = int(round(_quartile(vals, 0.75))) % 24
        return a, b

    durs = sorted(((end - start, start, end) for start, end in runs), reverse=True)
    longest = {"seconds": round(durs[0][0]), "start": durs[0][1], "end": durs[0][2]}
    return {"runs": len(runs), "days": max(1, int(round(span_s / 86400))),
            "start": hour_window(starts), "end": hour_window(ends),
            "longest": longest,
            "next_seconds": round(durs[1][0]) if len(durs) > 1 else None}


def outage_rhythm_file(path, room):
    """outage_rhythm over the whole retained log for one room, cached until the file changes."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    key = (str(path), room)
    sig = (st.st_mtime_ns, st.st_size)
    hit = _RHYTHM_CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    try:
        rows = []
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("room") == room:
                    rows.append(r)
    except OSError:
        return None
    rhythm = outage_rhythm(rows)
    _RHYTHM_CACHE[key] = (sig, rhythm)
    return rhythm


def ascii_grid(grid, w, h):
    rows = []
    for y in range(h):
        rows.append("".join(SHADES[min(9, grid[y * w + x] * 10 // 256)] * 2 for x in range(w)))
    return rows


def phones():
    out = {}
    try:
        data = json.loads(LATEST.read_text())
        age = time.time() - LATEST.stat().st_mtime
        for row in data.get("observations", []):
            rid = str(row.get("id", ""))
            if rid.endswith(".stream") and ("redmi10" in rid or "note3" in rid):
                out[rid.split(".")[2]] = (row, age)
    except (OSError, ValueError) as exc:
        out["error"] = (str(exc)[:80], 0)
    return out


def phones_signal_lines():
    """Why each phone is not current, from the household-phones signal detail.

    The UNKNOWN/RED verdict alone does not say which phone is stale or why; its
    detail file carries each body's status and reason. One line per body that is
    not ``ok``; a missing or malformed detail is reported as UNKNOWN, never as ok.
    """
    try:
        data = json.loads(PHONES_DETAIL.read_text())
    except (OSError, ValueError):
        return ["  signal   household-phones detail: UNKNOWN (no readable detail)"]
    if not isinstance(data, dict):
        return ["  signal   household-phones detail: UNKNOWN (malformed detail)"]
    lines = []
    for body in ("note3", "redmi10"):
        part = data.get(body)
        if not isinstance(part, dict):
            lines.append(f"  signal   {body} UNKNOWN (no entry in detail)")
            continue
        # At most one logical line per body, fragments capped together at
        # 160 chars: a silent body app beside an ok sampler used to emit two
        # note3 lines, and the pane-fit cut then dropped the other phone.
        # _fit_lines wraps at 170 cols, so a 160-char payload under the
        # "  signal   <body> " prefix stays on one physical row.
        prefix = f"  signal   {body} "
        frags = []
        body_app = part.get("body_app")
        body_reason = None
        if isinstance(body_app, dict) and body_app.get("status") in ("silent", "unknown"):
            body_reason = str(body_app.get("reason") or "no receipt")
            # The prefix already names the body and the fragment names the status;
            # an echoed "Note3 body-app stream silent " lead spent the row cap on
            # duplicate words and pushed the duration past the cut.
            lead = re.sub(r"^Note3 body[- ]app stream silent ", "", body_reason, flags=re.I)
            if lead != body_reason:
                frags.append(f"body app {body_app.get('status')} {lead}")
            else:
                frags.append(f"body app {body_app.get('status')}: {body_reason}")
        status = part.get("status")
        if status == "ok":
            if part.get("note"):
                note = str(part['note'])
                # note3_summary's ok-note embeds the body-app reason verbatim
                # ("sampler fresh, but <reason>; the raw light above comes from
                # the sampler only"). When the fragment above already carries
                # that reason, repeating it spends the 170-col cap on a
                # duplicate and truncates the one new clause. Keep only the
                # tail after the embedded reason (the sampler-only limit);
                # a note whose reason does not match is kept whole.
                keep = note
                if body_reason and body_reason.split(" (")[0] in note:
                    tail = note.split(body_reason.split(" (")[0], 1)[1].lstrip(" ;")
                    keep = ("sampler fresh; " + tail) if tail else ""
                if keep:
                    frags.append(f"ok, but {keep}")
        else:
            reason = str(part.get("reason") or "no reason recorded")
            # "Note3 sampler row unknown: adb: adb rc=1: adb: device '<id>' not
            # found" repeats unknown and spends the row cap on adb's own noise;
            # name the sampler path and the fact once beside the body-app clause.
            sampler = re.sub(r"^Note3 sampler row unknown:\s*", "", reason)
            sampler = re.sub(r"^adb: adb rc=\d+: adb: device '[^']*' not found\s*",
                             "adb device not found ", sampler)
            if sampler != reason:
                frags.append(f"sampler UNKNOWN: {sampler.strip()}")
            else:
                frags.append(f"{status or 'UNKNOWN'}: {reason}")
        if frags:
            base = prefix + "; ".join(frags)
            tail = ""
            # An actionable bracketed hint on the note3 error is the only step a
            # person can take; keep it at the right edge instead of cutting it off.
            if " [" in base:
                hint = " " + base[base.rfind(" [") + 1 :]
                if len(prefix) + len(hint) < MAX_COLS:
                    tail = hint
                    base = base[:base.rfind(" [")].rstrip()
            # A silent phone's row age cannot say whether the phone is off or on
            # but not sending. The peer-delivery reading names transport state
            # (peer-absent, delivering, present-not-sending); carry that clause
            # beside the reason instead of losing it to the 170-col row cap.
            if body == "redmi10" and status != "ok":
                clause = peer_delivery_clause(read_peer_delivery(LATEST))
                if clause and clause not in base and clause not in tail:
                    tail += clause
            line = base + tail
            if len(line) > MAX_COLS:
                line = (_fit_phone_line(base, tail) if tail
                        else line[:MAX_COLS].rsplit(" ", 1)[0])
                if len(line) > MAX_COLS:
                    line = line[:MAX_COLS].rsplit(" ", 1)[0]
            lines.append(line)
    return lines


_PHONE_DURATION_LEAD = re.compile(
    r"^\d+(?:\.\d+)?\s*(?:s|sec|min|h|d|days?|hours?|minutes?|seconds?)\b")


def _drop_secondary_asides(text):
    """Drop parenthetical asides, keeping a leading duration clause.

    ``(37.5 h ago; row 37 h old, reader requires <=2 min, stale beyond 15 min)``
    compacts to ``(37.5 h ago)``: the duration is the reason's headline fact
    and was hidden when the whole parenthetical was dropped beside the
    peer-delivery clause. A parenthetical without a duration lead (for example
    ``(light and RSSI)`` or ``(04e8:6860)``) is removed whole.
    """
    def shrink(match):
        inner = match.group(1)
        lead = inner.split(";", 1)[0].strip()
        if lead != inner.strip() and _PHONE_DURATION_LEAD.match(lead):
            return f" ({lead})"
        return ""
    return re.sub(r"\s*\(([^()]*)\)", shrink, text)


def _fit_phone_line(base, tail, limit=MAX_COLS):
    """Fit ``base`` plus a trailing clause into ``limit`` columns.

    Secondary parenthetical asides are dropped first (for example the
    reader's stale thresholds), keeping any duration lead such as
    ``(37.5 h ago)`` because the outage age is the headline fact, not an
    aside; if the base still does not fit, cut it at a word boundary without
    leaving an unclosed parenthesis, so the trailing clause (actionable hint or
    peer-delivery state) survives intact.
    """
    if len(base) + len(tail) <= limit:
        return base + tail
    budget = limit - len(tail)
    if budget <= 0:
        return tail[:limit]
    # A bracket hint can itself be longer than the space left: drop its
    # parenthetical aside (USB product id) and the repeated "phone attached on"
    # lead before giving up any base words, so the duration and both phone
    # paths survive beside the actionable step.
    tail_short = re.sub(r"\s*\([^()]*\)", "", tail)
    tail_short = re.sub(r"\[\s*phone attached on ", "[", tail_short)
    compact = _drop_secondary_asides(base)
    for candidate, tail_c in ((base, tail), (compact, tail), (base, tail_short), (compact, tail_short)):
        budget = limit - len(tail_c)
        if budget > 0 and len(candidate) <= budget:
            return candidate + tail_c
    budget = limit - len(tail_short)
    if budget <= 0:
        return tail_short[:limit]
    source = compact if len(compact) < len(base) else base
    cut = source[:budget]
    if len(source) > budget:
        cut = cut.rsplit(" ", 1)[0]
    if cut.count("(") > cut.count(")"):
        cut = cut[:cut.rfind("(")].rstrip()
    cut = cut.rstrip(" ;,:")
    return cut + tail_short


def note3_body_app_status():
    """Note3 body-app validity from the household-phones detail, or None if unreadable."""
    try:
        data = json.loads(PHONES_DETAIL.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    part = data.get("note3")
    if not isinstance(part, dict) or not isinstance(part.get("body_app"), dict):
        return None
    return part["body_app"]


def note3_lines(now):
    newest = None
    for f in sorted(SITE.glob(NOTE3_GLOB))[-3:]:
        rows = read_rows(f, 5) or []
        if rows:
            newest = rows[-1]
    if newest is None:
        return ["  NOTE3 sampler: UNKNOWN (no samples)"]
    t = newest.get("wall_ts") or newest.get("t")
    age = int(now - t) if isinstance(t, (int, float)) else None
    body_app = note3_body_app_status()
    if body_app is None:
        qualifier = "; body app validity UNKNOWN (detail unreadable)"
    elif body_app.get("status") in ("silent", "unknown"):
        reason = str(body_app.get("reason") or "no receipt")[:120]
        qualifier = "; body app %s: %s" % (body_app.get("status"), reason)
    else:
        qualifier = ""
    wifi = newest.get("wifi") or {}
    rssi = wifi.get("rssi_dbm") if wifi.get("status") == "ok" else None
    if isinstance(rssi, (int, float)):
        # link RSSI only: it says how strong the Note3's own link is, not where anyone is
        qualifier += "; wifi %d dBm to its access point" % rssi
    stale = "  STALE (UNKNOWN)" if age is None or age > 300 else ""
    if newest.get("status") == "unknown":
        # A fresh adb-failure row carries no sensor values; calling its age a raw
        # sample read as a working sampler beside the silent body app (same
        # defect the map fixed on 2026-12-22). Say what failed and why.
        reason = str(newest.get("reason") or "no reading")
        return ["  NOTE3 sampler: UNKNOWN (attempt %s ago: %s)%s%s" % (
            "?" if age is None else "%ds" % age, reason, qualifier, stale)]
    return ["  NOTE3 sampler: last raw sample %s ago%s%s" % (
        "?" if age is None else "%ds" % age, qualifier, stale)]


def note3_sampler_latest():
    """Newest note3 sampler row and its age; None when no readable row exists.

    The row is kept even when the sampler could not reach the phone (status
    unknown with a reason), so the view can say what failed instead of claiming
    there is no row at all.
    """
    newest = None
    for f in sorted(SITE.glob(NOTE3_GLOB)):
        if 'supervised' in f.name:
            continue
        rows = read_rows(f, 2)
        if rows:
            newest = rows[-1]
    if newest is None:
        return None
    t = newest.get("wall_ts")
    age = time.time() - t if isinstance(t, (int, float)) else None
    return newest, (age if age is not None else 10 ** 9)


def note3_battery():
    """Newest battery block from the note3 sampler, with row age; None when the
    row is missing or carries no battery (e.g. the phone was unreachable)."""
    latest = note3_sampler_latest()
    if latest is None:
        return None
    newest, age = latest
    bat = newest.get("battery")
    if not isinstance(bat, dict) or not isinstance(bat.get("level_pct"), (int, float)):
        return None
    return bat, age


def redmi10_battery():
    """Redmi10 battery from the discovery stream row; None without one.

    Returns (battery, epoch, current): `current` is True when the row carries the
    value as a live reading (``values``), False when only the labelled last-known
    value survives because the stream is stale (``history``). The row's own
    per-quantity freshness decides, so a streaming phone never reads UNKNOWN and a
    stale one is never shown as current.
    """
    try:
        data = json.loads(LATEST.read_text())
    except (OSError, ValueError):
        return None
    for row in data.get("observations", []):
        if str(row.get("id", "")) != "sense.body.redmi10.stream":
            continue
        for key, current in (("values", True), ("history", False)):
            bat = (row.get(key) or {}).get("battery")
            if isinstance(bat, dict) and isinstance(bat.get("epoch"), (int, float)):
                return bat, bat["epoch"], current
    return None


def redmi10_reading_freshness(now=None):
    """Phone-row age at the last reading, and the reading's own age, in seconds.

    The discovery snapshot is renewed on a ~10 min cadence, so ``now - battery.epoch``
    grows with snapshot lag even while the phone is sending fresh rows. The stream
    reading records its own row age; report both clocks so a lagging reader is not
    shown as phone silence. Returns (row_age_s, snapshot_age_s), or None when the
    reading is missing or malformed (fail closed, never a guessed zero).
    """
    now = time.time() if now is None else now
    try:
        data = json.loads(LATEST.read_text())
        snapshot_age = now - LATEST.stat().st_mtime
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for row in data.get("observations", []):
        if not isinstance(row, dict) or str(row.get("id", "")) != "sense.body.redmi10.stream":
            continue
        age = row.get("row_age_s")
        if isinstance(age, (int, float)) and age >= 0:
            return float(age), max(0.0, float(snapshot_age))
    return None


def redmi10_clock_line(now=None, rows=None):
    """Phone clock offset from the host and its drift over the trailing 24 h.

    The stream reader accepts an offset only while it is 0-600 s beside a freshly
    written log with two recent row stamps, and reports the corrected row age.
    Name the offset so a reader can see why the phone's own stamp trails that age.
    """
    now = time.time() if now is None else now
    if rows is None:
        rows = _read_phone_rows()
    samples = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        t, phone = row.get("t"), row.get("redmi10")
        lag = phone.get("phone_stamp_lag_s") if isinstance(phone, dict) else None
        if (isinstance(t, (int, float)) and math.isfinite(t)
                and now - 86400 <= t <= now + 60
                and isinstance(lag, (int, float)) and math.isfinite(lag)
                and 0 <= lag <= 600):
            samples.append((t, float(lag)))
    if len(samples) < 2:
        return "  redmi10  clock: UNKNOWN (no recent lag samples)"
    samples.sort()
    first_t, first = samples[0]
    last_t, last = samples[-1]
    drift = last - first
    span_h = (last_t - first_t) / 3600
    return (f"  redmi10  clock: {last:.0f}s behind host "
            f"(drift {drift:+.0f}s over {span_h:.1f}h; correction fails closed above 600s)")


def redmi10_acceleration_status(now=None):
    """Read dense baseline acceleration availability from body_perception."""
    now = time.time() if now is None else now
    try:
        android_home = Path("/home/mesh-home/android-body/.mishe-tauftauf")
        result = read_redmi10_dense_baseline(android_home, now=now)
        return result
    except (OSError, ValueError, ImportError, AttributeError) as exc:
        return {"error": str(exc)[:100]}


def redmi10_acceleration_line(accel, now=None):
    """Describe a missing acceleration channel without merging two different stops.

    ``age_ms`` is the producer's count since usable values, and the row epoch is
    its own stamp; neither is a host wall-clock age. Naming both lets a reader see
    that the acceleration channel can die hours before the phone stream stops.
    The stamp carries the host age of that last row too: a bare ``19:35Z`` and a
    phone-reported ``0.3h`` read as this evening when the row is 96 h old
    (2026-12-13), and the date is what separates a 20-minute blip from a dead
    channel. Missing, non-finite or future-dated values are omitted, never guessed.

    A stale dense queue (``state == "stale"``) whose retained rows still carry
    acceleration values is history, not a current measurement: the line names
    the stale state, the last motion share and the host-measured age instead of
    printing it as present.
    """
    now = time.time() if now is None else now
    reason = accel.get("acceleration_unavailable_reason")
    if not reason and accel.get("state") == "stale":
        # The dense queue stopped while acceleration rows still carried values.
        # A bare "present (motion=...)" would read as a current number; name the
        # stale state and the host-measured age instead (live 2026-12-19: the
        # queue had not written for 2.7d and the pane printed motion=16.7%).
        motion = accel.get("motion_ratio")
        if accel.get("motion_count") == 0:
            motion_text = "no acceleration values"
        elif isinstance(motion, (int, float)) and math.isfinite(motion):
            motion_text = f"last motion={motion:.1%}"
        else:
            motion_text = "last motion UNKNOWN"
        break_s = accel.get("break_seconds")
        if isinstance(break_s, (int, float)) and math.isfinite(break_s) and break_s >= 0:
            return (f"  redmi10  acceleration stale "
                    f"({motion_text}, {_age_text(break_s)} ago, history only, not current)")
        return (f"  redmi10  acceleration stale "
                f"({motion_text}, age UNKNOWN, history only, not current)")
    if not reason:
        return None
    parts = []
    age_ms = accel.get("acceleration_unavailable_age_ms")
    if isinstance(age_ms, (int, float)) and math.isfinite(age_ms) and age_ms >= 0:
        parts.append(f"phone-reported {age_ms / 3_600_000.0:.1f}h without usable values")
    epoch = accel.get("acceleration_unavailable_epoch_s")
    if isinstance(epoch, (int, float)) and math.isfinite(epoch) and 0 < epoch <= now + 300:
        try:
            stamp = datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%H:%MZ")
        except (ValueError, OverflowError, OSError):
            stamp = None
        if stamp:
            parts.append(f"rows to {stamp} phone stamp, {_age_text(now - epoch)} ago")
    suffix = f" ({'; '.join(parts)})" if parts else ""
    return f"  redmi10  acceleration {reason}{suffix}"


def _read_phone_rows():
    """All parsed collector rows, or None if missing/unreadable/malformed (fail closed)."""
    try:
        rows = [json.loads(line) for line in PHONES_FILE.read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return None
    return [r for r in rows if isinstance(r, dict)]

def redmi10_stability(now, window_s=None, rows=None):
    """Drop onsets and fresh-row fraction from our own phone-collector rows.

    Reads the household-phones duty's phones.jsonl. A drop onset is an ok row
    followed by unknown or stale; the fraction is ok rows over all rows in the
    trailing window. These are the collector's rows, not the phone's body log
    or android-body's class-C detector, so this is a different population from
    `sense.body.redmi10.delivery-gaps` — do not read one as the other.
    Missing, unreadable or malformed history is UNKNOWN (None), never a zero.
    Pass `rows` to reuse an already-read history, so a draw reads the file once.
    """
    window_s = STABILITY_WINDOW_S if window_s is None else window_s
    if rows is None:
        rows = _read_phone_rows()
    if rows is None:
        return None
    window = [r for r in rows
              if isinstance(r.get("t"), (int, float)) and r["t"] >= now - window_s]
    if not window:
        return None
    statuses = [(r.get("redmi10") or {}).get("status") for r in window]
    drops = sum(1 for prev, cur in zip(statuses, statuses[1:])
                if prev == "ok" and cur in ("unknown", "stale"))
    fresh = sum(1 for s in statuses if s == "ok")
    return drops, fresh, len(statuses)


def phone_body_coverage_line(now=None, detail=None, rows=None):
    """Joint body-sense coverage: how many phones are current, redmi10's 24h base
    rate, and the longest redmi10 non-ok span in 7d.

    A note3 collector row marked `ok` is a sampler reading, not a body-app
    receipt; only the producer's detail says whether that body app is live.
    The redmi10 fraction and the outage span come from the same collector rows
    as `redmi10_stability`; multi-day outages are visible in the span, not in
    the 24h fraction. Unreadable detail or no rows in 24h is UNKNOWN.
    """
    now = time.time() if now is None else now
    if detail is None:
        try:
            raw = PHONES_DETAIL.read_text()
        except OSError:
            return "  phone bodies: UNKNOWN (no readable phone detail)"
        try:
            detail = json.loads(raw)
        except ValueError:
            return "  phone bodies: UNKNOWN (malformed phone detail)"
    if not isinstance(detail, dict):
        return "  phone bodies: UNKNOWN (malformed phone detail)"
    note3 = detail.get("note3")
    redmi = detail.get("redmi10")
    app = note3.get("body_app") if isinstance(note3, dict) else None
    if not isinstance(app, dict) or not isinstance(redmi, dict):
        return "  phone bodies: UNKNOWN (missing body detail)"
    app_status = str(app.get("status") or "unknown")
    redmi_status = str(redmi.get("status") or "unknown")
    current = int(app_status == "live") + int(redmi_status == "ok")
    if rows is None:
        rows = _read_phone_rows()
    if not rows:
        return "  phone bodies: UNKNOWN (no collector rows)"
    window = [r for r in rows
              if isinstance(r.get("t"), (int, float)) and r["t"] >= now - 86400]
    if not window:
        return "  phone bodies: UNKNOWN (no collector rows in 24h)"
    parts = [p if isinstance(p, dict) else {} for p in (r.get("redmi10") for r in window)]
    fresh = sum(1 for p in parts if p.get("status") == "ok")

    span, span_at_edge = _longest_nonok_span(rows, now) or (None, False)
    span_text = ""
    if span is not None:
        edge_text = " (begins at the 7d window edge, onset not shown)" if span_at_edge else ""
        span_text = "; longest non-ok span at least %.1f h in 7d%s" % (span / 3600.0, edge_text)
    return (f"  phone bodies: {current} of 2 current (note3 body app {app_status}, "
            f"redmi10 {redmi_status}) — redmi10 fresh in {100 * fresh // len(parts)}% "
            f"of {len(parts)} samples in 24h{span_text}")


def _longest_nonok_span(rows, now, window_s=None):
    """(span, at_edge) of the longest redmi10 non-ok run in the trailing window.

    A run spans its first to its last non-ok row, so the span is a lower
    bound. ``at_edge`` is True when the longest run starts at the window's
    oldest row: its onset predates the window and is not shown. None when
    there is no usable window, mirroring `redmi10_stability`'s contract.
    """
    window_s = STABILITY_WINDOW_S if window_s is None else window_s
    window = [r for r in rows
              if isinstance(r.get("t"), (int, float)) and r["t"] >= now - window_s]
    if not window:
        return None
    statuses = []
    for r in window:
        part = r.get("redmi10")
        statuses.append(part.get("status") if isinstance(part, dict) else None)
    if any(not isinstance(s, str) for s in statuses):
        return None
    longest = 0.0
    longest_at_edge = False
    start = None
    start_at_edge = False
    for index, (row, status) in enumerate(zip(window, statuses)):
        if status != "ok":
            if start is None:
                start = row["t"]
                start_at_edge = index == 0
            span = row["t"] - start
            if span > longest:
                longest = span
                longest_at_edge = start_at_edge
        else:
            start = None
    return (longest, longest_at_edge) if longest else None


def signal_stability(name, now, window_s=None):
    """Verdict flips and GREEN fraction for one signal over a trailing window.

    Reads the signal store's own edge log. A flip is a change of `value` between
    consecutive edges for the named signal; an UNKNOWN verdict has value None and
    is distinct from GREEN or RED. Edges are revisions, not time slices, so the
    fraction is of verdicts published, not of wall-clock time. Missing, unreadable
    or malformed history is UNKNOWN (None), never a zero.
    """
    window_s = STABILITY_WINDOW_S if window_s is None else window_s
    try:
        rows = [json.loads(line) for line in SIGNALS_EDGES.read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return None
    if any(not isinstance(r, dict) for r in rows):
        return None
    window = [r for r in rows
              if r.get("name") == name
              and isinstance(r.get("at"), (int, float)) and r["at"] >= now - window_s]
    if not window:
        return None
    values = [r.get("value") for r in window]
    flips = sum(1 for a, b in zip(values, values[1:]) if a != b)
    green = sum(1 for v in values if v == "GREEN")
    return flips, green, len(values)


def budget_forecast_line(now=None, account="claude", label=None):
    """Read an account's 7d burn forecast as a magnitude, or UNKNOWN (None).

    ``RUNS OUT BEFORE RESET`` is a projection, not exhaustion: this reports how
    far projected exhaustion lands from the window reset and the burn rate
    needed to reach it, so a RED reads as a number a person can judge. Reads the
    producer's engine/budget.json; missing, stale, malformed or burn-less data
    is None (the caller prints UNKNOWN), never a guess.
    """
    now = time.time() if now is None else now
    try:
        data = json.loads(BUDGET_FILE.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    accounts = data.get("accounts")
    selected = accounts.get(account) if isinstance(accounts, dict) else None
    if not isinstance(selected, dict) or selected.get("state") != "FRESH":
        return None
    windows = selected.get("windows")
    row = windows.get("7d") if isinstance(windows, dict) else None
    if not isinstance(row, dict) or row.get("state") != "FRESH":
        return None
    used, burn = row.get("used"), row.get("burn_h")
    eta, reset, observed = row.get("eta_s"), row.get("reset_at"), row.get("observed_at")
    if any(isinstance(v, bool) or not isinstance(v, (int, float))
           for v in (used, burn, eta, reset, observed)):
        return None
    if not (0 <= used <= 1 and burn > 0 and eta >= 0 and reset > now
            and now - 900 < observed <= now + 5):
        return None
    to_reset_h = (reset - now) / 3600.0
    need_burn = (1.0 - used) / to_reset_h
    gap_h = to_reset_h - eta / 3600.0
    pct = 100 * used
    label = label or account
    if gap_h > 0:
        return (f"  budget-{label} 7d: {pct:.0f}% used, forecast {gap_h:.0f}h short of reset "
                f"(burn {100*burn:.2f}%/h, need <={100*need_burn:.2f}%/h)")
    return (f"  budget-{label} 7d: {pct:.0f}% used, forecast reaches reset "
            f"with {-gap_h:.0f}h spare (burn {100*burn:.2f}%/h)")



def budget_forecast_unknown_reason(now=None, account="claude"):
    """Why no 7d burn forecast can be drawn, from the same live budget view.

    A spent window has a fresh row but no burn to project; calling that a
    missing row blames the statusLine tap for an exhausted quota window.
    Unreadable or malformed data stays UNKNOWN, never a guessed reason.
    """
    now = time.time() if now is None else now
    try:
        data = json.loads(BUDGET_FILE.read_text())
    except (OSError, ValueError):
        return "no readable budget view"
    if not isinstance(data, dict):
        return "no readable budget view"
    accounts = data.get("accounts")
    selected = accounts.get(account) if isinstance(accounts, dict) else None
    if not isinstance(selected, dict):
        return "no fresh account row"
    if selected.get("state") != "FRESH":
        newest = None
        windows = selected.get("windows")
        if isinstance(windows, dict):
            for wrow in windows.values():
                if isinstance(wrow, dict):
                    t = wrow.get("observed_at")
                    if (isinstance(t, (int, float)) and not isinstance(t, bool)
                            and (newest is None or t > newest)):
                        newest = t
        if newest is not None:
            when = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(newest))
            return f"no fresh account row; last window reading {when}"
        produced = data.get("produced_at")
        if isinstance(produced, (int, float)) and not isinstance(produced, bool):
            when = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(produced))
            return f"no fresh account row; budget view written {when}, no window reading on record"
        return "no fresh account row; no window reading on record"
    windows = selected.get("windows")
    row = windows.get("7d") if isinstance(windows, dict) else None
    if not isinstance(row, dict) or row.get("state") != "FRESH":
        return "no fresh 7d budget row"
    observed = row.get("observed_at")
    if isinstance(observed, bool) or not isinstance(observed, (int, float)):
        return "7d row has no readable timestamp"
    if not (now - 900 < observed <= now + 5):
        return "7d budget row stale"
    used = row.get("used")
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return "7d forecast fields unreadable"
    if used >= 1:
        reset = row.get("reset_at")
        if (not isinstance(reset, bool) and isinstance(reset, (int, float))
                and reset > now):
            when = time.strftime("%d %b %H:%MZ", time.gmtime(reset))
            return f"7d window {100*used:.0f}% used; no burn forecast, reset {when}"
        return f"7d window {100*used:.0f}% used; no burn forecast"
    burn, eta, reset = row.get("burn_h"), row.get("eta_s"), row.get("reset_at")
    if any(isinstance(v, bool) or not isinstance(v, (int, float))
           for v in (burn, eta, reset)) or burn <= 0 or reset <= now:
        return "7d forecast fields unreadable"
    return "7d burn forecast unavailable"

def map_evidence(now=None):
    """Parsed room-placement evidence shared by MAP EVIDENCE and WHERE IS ILYA.

    Reads the renderer's derived files; missing, stale, malformed or empty data
    is None. Never returns a guessed field.
    """
    now = time.time() if now is None else now
    fp, fp_mtime = read_json_file(RSSI_FP_FILE)
    state, state_mtime = read_json_file(MAP_STATE_FILE)
    if not isinstance(fp, dict) or not isinstance(state, dict):
        return None
    if any(m is None or not (now - MAP_EVIDENCE_MAX_AGE_S <= m <= now + 5)
           for m in (fp_mtime, state_mtime)):
        return None
    loo = fp.get("loo")
    if not isinstance(loo, dict):
        return None
    n, correct, baseline = loo.get("n"), loo.get("correct"), loo.get("majority_baseline_accuracy")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (n, correct, baseline)):
        return None
    if not (n >= 1 and n == int(n) and 0 <= correct <= n and correct == int(correct)
            and 0 <= baseline <= 1):
        return None
    ages = []
    markers = state.get("markers")
    if isinstance(markers, dict):
        for mk in markers.values():
            if isinstance(mk, dict) and isinstance(mk.get("age_h"), (int, float)) \
                    and not isinstance(mk.get("age_h"), bool):
                ages.append(mk["age_h"])
    return {"n": int(n), "correct": int(correct), "baseline": baseline,
            "min_age_h": min(ages) if ages else None,
            "beats_baseline": correct / n > baseline,
            "confidence": fp.get("confidence"),
            "live": fp.get("live") if isinstance(fp.get("live"), dict) else {}}


def map_evidence_line(now=None):
    """How much room evidence the map actually has, or None (UNKNOWN).

    The map draws people in rooms with a confidence number. That number is a
    heuristic, not a validated probability: this reports the only room test we
    retain — the fingerprint's leave-one-out score against its majority
    baseline — beside the number and age of the labels behind it. Reads the
    renderer's derived files; missing, stale, malformed or empty data is None.
    """
    ev = map_evidence(now)
    if ev is None:
        return None
    age_text = ("newest label %.0f h old" % ev["min_age_h"]
                if ev["min_age_h"] is not None else "label ages UNKNOWN")
    base = ("  MAP EVIDENCE: RSSI room test %d/%d correct vs %.0f%% by always guessing; "
            "%d labels, %s" % (ev["correct"], ev["n"], 100 * ev["baseline"],
                               ev["n"], age_text))
    if not ev["beats_baseline"]:
        return base + " — room placement is no better than a guess"
    return base + " — room placement beats the majority baseline"

def _in_night(hour):
    start, end = NIGHT_UTC
    return hour >= start or hour < end


def map_priors_line(now=None):
    """One short derived line on whether learned map priors are fresh and adopted.

    Reads SITE/senses/map/priors.json (written by tools/map_priors.py) and mirrors
    the freshness/gate/held-out gates of tools/map_render.py's room_prior and
    tools/map_priors.py's build, without claiming occupancy: missing, stale,
    undated, future-dated, legacy-validation or not-adopted priors keep the
    window's hand-set wording.
    """
    now = time.time() if now is None else now
    try:
        priors, mtime = read_json_file(MAP_PRIORS_FILE)
    except (OSError, ValueError):
        return None
    if not isinstance(priors, dict):
        return None
    if mtime is None or not (now - MAP_EVIDENCE_MAX_AGE_S <= mtime <= now + 5):
        return "MAP LEARNED PRIORS: stale (no fresh learned priors file)"
    generated = priors.get("generated_utc")
    if not isinstance(generated, str) or not generated:
        return "MAP LEARNED PRIORS: hand-set (learned priors undated)"
    try:
        generated_at = datetime.fromisoformat(generated)
    except ValueError:
        return "MAP LEARNED PRIORS: hand-set (learned priors undated)"
    if generated_at.tzinfo is None:
        return "MAP LEARNED PRIORS: hand-set (learned prior time UNKNOWN)"
    age_s = now - generated_at.timestamp()
    if age_s > PRIOR_STALE_HOURS * 3600:
        return "MAP LEARNED PRIORS: stale (learned priors older than %d h)" % PRIOR_STALE_HOURS
    if age_s < -60:
        return "MAP LEARNED PRIORS: hand-set (learned priors future-dated)"
    if priors.get("validation") != "leave-one-day-out":
        return "MAP LEARNED PRIORS: hand-set (learned validation UNKNOWN)"
    rooms = priors.get("rooms")
    if not isinstance(rooms, dict):
        return None
    adopted_hours = 0
    total_hours = 0
    newest_ages = []
    heldout_min = None
    for room_key, room in rooms.items():
        if not isinstance(room, dict):
            continue
        by_hour = room.get("by_hour_utc")
        if not isinstance(by_hour, dict):
            continue
        room_hours = priors.get("room_hours")
        if isinstance(room_hours, dict):
            ra = room_hours.get(room_key)
            if isinstance(ra, dict) and isinstance(ra.get("newest_age_hours"), (int, float)):
                a = ra["newest_age_hours"]
                if not isinstance(a, bool):
                    newest_ages.append(a)
        for hour in range(24):
            total_hours += 1
            # Mirror map_render.room_prior: each room's hour is read only under
            # the gate for its own window, so a cell the renderer never uses is
            # not an adopted hour prior.
            gate = room.get("night_gate" if _in_night(hour) else "day_gate")
            if not (isinstance(gate, dict) and gate.get("adopted") is True):
                continue
            cell = by_hour.get("%d" % hour)
            if not isinstance(cell, dict):
                continue
            if cell.get("beats_hand_set") is not True:
                continue
            heldout_n = cell.get("heldout_n")
            if not isinstance(heldout_n, (int, float)) or isinstance(heldout_n, bool):
                continue
            heldout_days = cell.get("heldout_days")
            if not isinstance(heldout_days, (int, float)) or isinstance(heldout_days, bool):
                continue
            if heldout_n < MIN_HELDOUT or heldout_days < MIN_HELDOUT_DAYS:
                continue
            if not isinstance(cell.get("p_active"), (int, float)) or isinstance(cell.get("p_active"), bool):
                continue
            adopted_hours += 1
            if heldout_min is None or heldout_days < heldout_min:
                heldout_min = heldout_days
    if adopted_hours == 0:
        return "MAP LEARNED PRIORS: hand-set (no adopted hour priors)"
    if not newest_ages:
        newest_txt = "newest age UNKNOWN"
    else:
        lo_txt = _age_text(min(newest_ages) * 3600)
        hi_txt = _age_text(max(newest_ages) * 3600)
        if lo_txt == hi_txt:
            newest_txt = "newest %s old" % hi_txt
        else:
            newest_txt = "newest per room %s to %s old" % (lo_txt, hi_txt)
    held_txt = ("held-out down to %d days" % heldout_min
                if heldout_min is not None else "held-out days UNKNOWN")
    noun = "hour prior" if adopted_hours == 1 else "hour priors"
    return ("MAP LEARNED PRIORS: fresh, %d adopted %s (of %d room-hours); %s; %s"
            % (adopted_hours, noun, total_hours, newest_txt, held_txt))

def patterns_line(now=None):
    """One short derived line on scored household patterns.

    Reads SITE/spatial/work/household/patterns.json (written by
    tools/household_patterns.py) and reports how many hypotheses are scored,
    supported or rejected, without claiming presence: missing, stale,
    undated, future-dated or unscored hypotheses keep the line honest. Freshness
    comes from generated_utc (48 h), not the file mtime: the writer is a manual
    retrospective scorer, not a continuously refreshing producer, so an mtime
    gate of 30 min hid every score almost all the time. A hypothesis counts as
    scored when it has a positive n and a usable hit_rate and Wilson interval95
    (n>0 alone is not a score: an UNKNOWN hypothesis carrying a partial count
    stays unscored); it is supported when its interval lies entirely at or above
    0.5 and rejected when entirely below 0.5, and named with its hit count when
    there are at most two in that verdict; scored hypotheses with an interval
    straddling 0.5 get no verdict; unscored ones are counted as UNKNOWN. The
    line reports scored out of all hypotheses when any are unscored.
    """
    now = time.time() if now is None else now
    try:
        patterns, _mtime = read_json_file(PATTERNS_FILE)
    except (OSError, ValueError):
        return None
    if not isinstance(patterns, dict):
        return None
    generated = patterns.get("generated_utc")
    if not isinstance(generated, str) or not generated:
        return "PATTERNS: hand-set (pattern scores undated)"
    try:
        generated_at = datetime.fromisoformat(generated)
    except ValueError:
        return "PATTERNS: hand-set (pattern scores undated)"
    if generated_at.tzinfo is None:
        return "PATTERNS: hand-set (pattern score time UNKNOWN)"
    age_s = now - generated_at.timestamp()
    if age_s > PRIOR_STALE_HOURS * 3600:
        return "PATTERNS: stale (pattern scores older than %d h)" % PRIOR_STALE_HOURS
    if age_s < -60:
        return "PATTERNS: hand-set (pattern scores future-dated)"
    hypotheses = patterns.get("hypotheses")
    if not isinstance(hypotheses, list):
        return None
    scored = supported = rejected = unscored = 0
    supported_named = []
    rejected_named = []
    inconclusive_named = []
    for hyp in hypotheses:
        if not isinstance(hyp, dict):
            continue
        n = hyp.get("n")
        rate = hyp.get("hit_rate")
        ci = hyp.get("interval95")
        if not isinstance(n, (int, float)) or isinstance(n, bool) or n <= 0 \
                or not isinstance(rate, (int, float)) or isinstance(rate, bool) \
                or not isinstance(ci, list) or len(ci) != 2:
            unscored += 1
            continue
        lo, hi = ci[0], ci[1]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                   for v in (lo, hi)):
            unscored += 1
            continue
        scored += 1
        hits = hyp.get("hits")
        if not isinstance(hits, (int, float)) or isinstance(hits, bool):
            hits = round(rate * n)
        name = "%s hit %d/%d" % (str(hyp.get("id", "?")), int(hits), int(n))
        if lo >= 0.5:
            supported += 1
            supported_named.append(name)
        elif hi <= 0.5:
            rejected += 1
            rejected_named.append(name)
        else:
            inconclusive_named.append(name)
    if scored == 0:
        return "PATTERNS: fresh, no hypothesis scored yet"
    if unscored:
        parts = ["PATTERNS: fresh, %d of %d scored" % (scored, scored + unscored)]
    else:
        parts = ["PATTERNS: fresh, %d scored" % scored]
    if supported:
        txt = "%d supported" % supported
        if len(supported_named) <= 2:
            txt += " (" + ", ".join(supported_named) + ")"
        parts.append(txt)
    if rejected:
        txt = "%d rejected" % rejected
        if len(rejected_named) <= 2:
            txt += " (" + ", ".join(rejected_named) + ")"
        parts.append(txt)
    if inconclusive_named:
        txt = "%d inconclusive" % len(inconclusive_named)
        if len(inconclusive_named) <= 2:
            txt += " (" + ", ".join(inconclusive_named) + ")"
        parts.append(txt)
    if unscored:
        parts.append("%d UNKNOWN (no verdict yet)" % unscored)
    return "; ".join(parts)


def where_is_ilya_line(now=None):
    """One plain sentence on why no person's room is claimed, from map evidence.

    The location stays UNKNOWN: the sentence states the room test's standing
    and whether a live phone-app RSSI exists, instead of the old static "not
    validated against labels yet" that contradicted a month-old label set.
    The live vector is the Redmi10 body-app stream, not the router's Wi-Fi
    association shown in PHONES (often current while the body app is silent).
    """
    now = time.time() if now is None else now
    ev = map_evidence(now)
    if ev is None:
        return ("WHERE IS ILYA: UNKNOWN. No fresh map evidence "
                "(RSSI fingerprint or map state missing or stale).")
    conf = ev["confidence"]
    conf_ok = isinstance(conf, (int, float)) and not isinstance(conf, bool)
    if not ev["beats_baseline"]:
        test_txt = "room placement is no better than a guess (MAP EVIDENCE below)"
    elif conf_ok:
        test_txt = ("room placement beats the guessing baseline, but an RSSI room guess "
                    "is not a validated location")
    else:
        test_txt = ("room placement beats the guessing baseline, but the map's room "
                    "confidence is UNKNOWN")
    live = ev["live"]
    age = live.get("rssi_age_s")
    if live.get("state") == "fresh":
        live_txt = "a live phone-app RSSI reading exists"
    elif isinstance(age, (int, float)) and not isinstance(age, bool) and age >= 0:
        live_txt = "no current phone-app RSSI reading (last one %s old)" % _age_text(age)
    else:
        live_txt = "no usable live phone-app RSSI reading"
    return "WHERE IS ILYA: UNKNOWN. %s; %s." % (test_txt[0].upper() + test_txt[1:], live_txt)


def bruno_line(now=None):
    """Plain status for Bruno, consistent with the map's own ghost marker.

    The map draws Bruno as a ghost of the last label naming him. Saying "no
    observation yet" beside that marker misleads: there are old labels, none
    current. Stays UNKNOWN; reads MAP_STATE_FILE with the same freshness bound
    as map_evidence(). Missing/stale file or no bruno marker reads no
    observation yet.
    """
    now = time.time() if now is None else now
    state, state_mtime = read_json_file(MAP_STATE_FILE)
    if not isinstance(state, dict) or state_mtime is None \
            or not (now - MAP_EVIDENCE_MAX_AGE_S <= state_mtime <= now + 5):
        return "BRUNO: no observation yet."
    markers = state.get("markers")
    mk = markers.get("bruno") if isinstance(markers, dict) else None
    if not isinstance(mk, dict):
        return "BRUNO: no observation yet."
    why = mk.get("why")
    age = mk.get("age_h")
    if isinstance(age, (int, float)) and not isinstance(age, bool) and age >= BRUNO_STALE_LABEL_H \
            and isinstance(why, str) and why.startswith("ghost: label "):
        # A label this old no longer says where he is; name the age, do not place him.
        return ("BRUNO: UNKNOWN; last label %.1f d old (%s), too old to place him."
                % (age / 24.0, mk.get("room") or "room UNKNOWN"))
    if isinstance(why, str) and why.startswith("ghost: label ") and why.endswith(" old"):
        label_age = why[len("ghost: label "):]
        label_age = label_age.replace(" is ", " ", 1)
        return ("BRUNO: UNKNOWN; ghost label %s (%s), no current observation."
                % (label_age, mk.get("room") or "room UNKNOWN"))
    age = mk.get("age_h")
    if isinstance(age, (int, float)) and not isinstance(age, bool) and age >= 0:
        return ("BRUNO: UNKNOWN; last label %.1f d old (%s), no current observation."
                % (age / 24.0, mk.get("room") or "room UNKNOWN"))
    return "BRUNO: UNKNOWN; map marker present but label age UNKNOWN."


def redmi10_hourly(rows=None):
    """Fresh-row fraction by UTC hour over all retained collector rows.

    A daily rhythm needs the full history: the trailing 7d window is confounded
    by multi-day outages and mislabels the busy hours. Each hour is ok rows over
    all rows in that UTC hour, or None when the hour has no rows (a dot in the
    spark, never a guessed level). Missing, unreadable or malformed history is
    UNKNOWN (None), never a zero.
    """
    profile = redmi10_hour_profile(rows=rows)
    if profile is None:
        return None
    return [v[0] if v else None for v in profile]


def redmi10_hour_profile(rows=None, now=None):
    """Per UTC hour: (fresh fraction, distinct days, rows), or None for no hour.

    The fraction alone hides its depth: an hour read on two days looks as solid
    as one read on thirty. A day counts when it has a row in that hour. Same
    fail-closed rule as redmi10_hourly: unreadable history is None, and an hour
    with no rows is None, never a zero.

    With `now`, only rows that are not future-dated against it count, so a
    clock-stepped collector row cannot invent a day.
    """
    if rows is None:
        rows = _read_phone_rows()
    if not rows:
        return None
    counts = [[0, 0, set()] for _ in range(24)]
    for r in rows:
        t = r.get("t")
        if not isinstance(t, (int, float)):
            continue
        if now is not None and t > now:
            continue
        try:
            tm = time.gmtime(t)
        except (ValueError, OverflowError, OSError):
            continue
        c = counts[tm.tm_hour]
        c[1] += 1
        c[2].add((tm.tm_year, tm.tm_yday))
        if (r.get("redmi10") or {}).get("status") == "ok":
            c[0] += 1
    return [(c[0] / c[1], len(c[2]), c[1]) if c[1] else None for c in counts]


def _down_days(rows, now):
    """Whole past UTC days (none was fresh) and all past days with rows.

    A day counts only when it ended before `now`: today so far is not a day.
    The daily shape averages across days, so one dead day only dims its hours
    a little; naming whole down days keeps an outage from reading as a gentle
    nightly dip in the spark.
    """
    days = {}
    for r in rows or []:
        t = r.get("t")
        if not isinstance(t, (int, float)) or t > now:
            continue
        try:
            tm = time.gmtime(t)
        except (ValueError, OverflowError, OSError):
            continue
        key = (tm.tm_year, tm.tm_yday)
        fresh, total = days.get(key, (0, 0))
        ok = (r.get("redmi10") or {}).get("status") == "ok"
        days[key] = (fresh + (1 if ok else 0), total + 1)
    today = time.gmtime(now)[:3]
    past = {k: v for k, v in days.items() if k != (today[0], time.gmtime(now).tm_yday)}
    down = sorted(k for k, (fresh, total) in past.items() if total and fresh == 0)
    return down, len(past)


def _day_label(key):
    """UTC day (year, yday) as MM-DD."""
    y, d = key
    return datetime.strptime("%d %d" % (y, d), "%Y %j").strftime("%m-%d")


def redmi10_daily_lines(now, rows=None):
    """The redmi10 daily freshness rhythm, as drawn in the senses window.

    The quietest/busiest hours are only named with the days behind them: over
    the retained history every hour rests on weeks of rows, but a short history
    could crown an hour from one night. An hour with fewer than two distinct
    days is not evidence of a rhythm and does not set the extremes.

    Whole down days are named after the shape, because the hour average spreads
    a day-long outage thinly: a down evening becomes a shallow "night dip".
    """
    profile = redmi10_hour_profile(rows=rows, now=now)
    if profile is None:
        return ["  redmi10  daily shape: UNKNOWN (no collector rows)"]
    hourly = [v[0] if v else None for v in profile]
    valid = {h: v[0] for h, v in enumerate(profile) if v is not None and v[1] >= 2}
    if not valid:
        return ["  redmi10  daily shape: UNKNOWN (no hour has two distinct days)"]
    quiet = min(valid, key=valid.get)
    busy = max(valid, key=valid.get)
    day_counts = {h: v[1] for h, v in enumerate(profile) if v is not None}
    if day_counts:
        lo, hi = min(day_counts.values()), max(day_counts.values())
        # Always "N-M" here, even when lo == hi: pinned substrings ("days per
        # hour 2-2") state the range form. Name the first thinnest hour when
        # counts differ, mirroring _day_span / the map bedroom line — but only
        # when every profiled hour (24) is counted: an hour with no rows at
        # all could be thinner, so it suppresses the naming, as in _day_span.
        day_text = "days per hour %d-%d" % (lo, hi)
        if lo != hi and len(day_counts) == len(profile):
            thinnest = min(h for h, d in day_counts.items() if d == lo)
            day_text += " (%02dZ thinnest: %d day%s)" % (thinnest, lo, "" if lo == 1 else "s")
    else:
        day_text = "days UNKNOWN"
    lines = [
        "  redmi10  daily shape by UTC hour (all retained rows): " + hour_spark(hourly, 1.0),
        "           quietest %02dZ (%.0f%% fresh), busiest %02dZ (%.0f%%); now %02dZ; %s" % (
            quiet, 100 * valid[quiet], busy, 100 * valid[busy],
            time.gmtime(now).tm_hour, day_text),
    ]
    if rows is None:
        rows = _read_phone_rows()
    down, past = _down_days(rows, now)
    if down:
        lines.append("           whole down days (no fresh row): %d of %d past days, latest %s" % (
            len(down), past, _day_label(down[-1])))
    return lines

def redmi10_silence_line(now, rows=None):
    """Current redmi10 silence against completed gaps, from collector rows.

    A silence runs from the last ok row to now while the newest row is unknown
    or stale. Completed gaps are ok -> non-ok -> ok runs ending in the trailing
    7d; the ongoing one is excluded from the comparison. Missing, unreadable,
    malformed, future-dated or no comparable gap is UNKNOWN, never "normal".
    Pass rows to reuse an already-read history, so a draw reads the file once.
    """
    if rows is None:
        rows = _read_phone_rows()
    if not rows:
        return None
    seq = []
    for r in rows:
        t = r.get("t")
        status = (r.get("redmi10") or {}).get("status")
        if isinstance(t, (int, float)) and status in ("ok", "stale", "unknown") and t <= now:
            seq.append((t, status))
    if not seq:
        return None
    seq.sort(key=lambda pair: pair[0])
    last_ok = None
    gap_start = None
    gaps = []
    for t, status in seq:
        if status == "ok":
            if last_ok is not None and gap_start is not None:
                gaps.append((last_ok, t))
            gap_start = None
            last_ok = t
        elif gap_start is None and last_ok is not None:
            gap_start = t
    if seq[-1][1] == "ok" or gap_start is None or last_ok is None or now <= last_ok:
        return None
    current = now - last_ok
    since = time.strftime("%H:%MZ", time.gmtime(last_ok))
    current_text = (f"{current / 60:.0f} min" if current < 7200 else
                    f"{current / 3600:.1f}h" if current < 86400 else f"{current / 86400:.1f}d")
    recent = [b - a for a, b in gaps if b >= now - STABILITY_WINDOW_S]
    prefix = f"  redmi10  current silence {current_text} (from last ok sample {since})"
    if not recent:
        return prefix + "; no completed gaps in 7d to compare (UNKNOWN)"
    at_least = sum(1 for length in recent if length >= current)
    return (prefix + f"; {at_least}/{len(recent)} completed gaps in 7d "
            "lasted at least this long")

def read_rows(path, limit=400):
    try:
        lines = path.read_text().splitlines()[-limit:]
    except OSError:
        return None
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def last_ok_stamp(path, room):
    """Newest ok frame stamp for a room, scanned backwards from the end of the log.

    The window keeps only the last 600 rows, so a long outage can fill all of them
    and hide every success. This reads the file's lines in reverse and stops at the
    first ok row for the room, so the cost is bounded by the outage, not the log.
    None when no ok row exists or the file cannot be read.
    """
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            pos = fh.tell()
            rest = b""
            while pos > 0:
                step = min(65536, pos)
                pos -= step
                fh.seek(pos)
                chunk = fh.read(step) + rest
                lines = chunk.split(b"\n")
                rest = lines[0]  # may be a partial line; complete it on the next chunk
                for line in reversed(lines[1:]):
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("room") == room and _usable_ok(row):
                        t = row.get("captured_at_epoch_s")
                        if isinstance(t, (int, float)):
                            return t
            try:
                row = json.loads(rest)
            except ValueError:
                return None
            t = row.get("captured_at_epoch_s")
            if row.get("room") == room and _usable_ok(row) and isinstance(t, (int, float)):
                return t
    except OSError:
        return None
    return None


def rms_spark(values, top=None):
    """Level sparkline on a fixed scale, so equal heights mean equal loudness across windows.

    Scaling to the loudest row of the window made every window fill the scale:
    at 13:57Z on 2026-12-13 the last 40 rows were all dropped at the energy gate
    (RMS 217 and below) yet the spark drew a full-height block, which reads as a
    loud room, and two windows could not be compared at all. ``MIC_FULL_SCALE_RMS``
    is the living-room mic's observed range: dropped rows have a median near 244,
    analysed rows a median near 1168 and a 90th percentile near 2262, so 2000
    keeps ordinary speech in the upper half and a quiet room near the floor.
    An explicit ``top`` keeps the old relative shape for other callers.
    """
    if not values:
        return ""
    top = max(top or MIC_FULL_SCALE_RMS, 1.0)
    return "".join(SPARK[min(7, max(0, int(v / top * 7.999)))] for v in values)


def _text_share_clause(data):
    """Transcriber yield beside coverage, or "" when the status predates it (no claim from absence).

    Prefers the gate-passed denominator when present: segments actually sent to
    transcription. The analysed denominator mixes gate-dropped quiet with yield,
    so 0% there cannot separate a quiet room from a dead transcriber.
    """
    analysed, text, share = data.get("analysed_1h"), data.get("text_1h"), data.get("text_share")
    passed, share_passed = data.get("passed_1h"), data.get("text_share_passed")
    numbers = (analysed, text)
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in numbers):
        return ""
    loud, tloud = data.get("loud_1h"), data.get("text_loud_1h")
    loud_clause = ""
    if isinstance(loud, (int, float)) and not isinstance(loud, bool):
        loud_clause = "; text in %s of %d loud (RMS>=800) segments" % (
            int(tloud) if isinstance(tloud, (int, float)) and not isinstance(tloud, bool) else 0, int(loud))
    very, tvery = data.get("very_loud_1h"), data.get("text_very_loud_1h")
    if loud_clause and isinstance(very, (int, float)) and not isinstance(very, bool) and very >= 10:
        loud_clause += ", including %s of %d very loud (RMS>=3400)" % (
            int(tvery) if isinstance(tvery, (int, float)) and not isinstance(tvery, bool) else 0, int(very))
    if isinstance(passed, (int, float)) and not isinstance(passed, bool):
        if not passed:
            return "; nothing passed the energy gate in the last hour"
        if isinstance(share_passed, (int, float)) and not isinstance(share_passed, bool):
            return "; text in %d of %d gate-passed segments (%d%%)%s" % (
                text, passed, round(share_passed * 100), loud_clause)
        return "; text in %d of %d gate-passed segments%s" % (text, passed, loud_clause)
    if not analysed:
        return "; nothing analysed in the last hour"
    if isinstance(share, (int, float)) and not isinstance(share, bool):
        return "; text in %d of %d analysed segments (%d%%)" % (text, analysed, round(share * 100))
    return "; text in %d of %d analysed segments" % (text, analysed)


def _code_clause(data):
    """A resident listener running a release the pin replaced, or "" (current, just moved, unknown).

    The pin moves without restarting a long-lived consumer (2026-12-14: the listener ran
    unnormalized code for 2 h after the fix was pinned), so coverage alone cannot say the
    running bytes are the pinned ones.
    """
    if data.get("code_state") != "stale":
        return ""
    running, pinned, age = data.get("code_release"), data.get("pin_release"), data.get("started_s_ago")
    since = " for %d min" % round(age / 60) if isinstance(age, (int, float)) and not isinstance(age, bool) else ""
    return "; code %s%s, pin %s - restart to follow" % (
        str(running or "?")[:9], since, str(pinned or "?")[:9])


def audio_listener_line(now):
    """Process state from the listener heartbeat, not inferred from the audio log."""
    try:
        data = json.loads(AUDIO_STATUS.read_text())
        mtime = AUDIO_STATUS.stat().st_mtime
    except (OSError, ValueError):
        return "  LISTENER: UNKNOWN (no readable heartbeat)"
    if not isinstance(data, dict):
        return "  LISTENER: UNKNOWN (malformed heartbeat)"
    age = max(0, int(now - mtime))
    if age > 120:
        return "  LISTENER: UNKNOWN (heartbeat %d min old — not reporting)" % (age // 60)
    state = data.get("state", "?")
    cause = data.get("suspend_cause")
    speaking = state == "SUSPENDED" and cause == "speaking"
    if state != "LISTENING" and not speaking:
        reason = ("suspended by a household stop" if state == "SUSPENDED" and cause == "household_stop"
                  else "suspended" if state == "SUSPENDED" else "listener state %s" % state)
        return "  LISTENER: UNKNOWN (%s; heartbeat %ds old)" % (reason, age)
    label = "SUSPENDED (paused while Mishe spoke)" if speaking else state
    cov_state = data.get("coverage_state", "?")
    if cov_state == "WARMING":
        # WARMING means under 600 s of listening inside the hour. Name the cause: a household stop
        # suspends capture (excluded from wall), so wall alone reads like a slow restart.
        wall = data.get("wall_s")
        progress = ("; %d of 600 s listened" % wall) if isinstance(wall, (int, float)) else ""
        stopped = _suspended_clause(data)
        return "  LISTENER: %s, coverage warming up%s%s%s%s (heartbeat %ds old)" % (
            label, progress, stopped, _text_share_clause(data), _code_clause(data), age)
    return "  LISTENER: %s, coverage %s%s%s (heartbeat %ds old)" % (
        label, cov_state, _text_share_clause(data), _code_clause(data), age)


def _suspended_clause(data):
    """Minutes of the hour lost to a stop or to Mishe's speaking, split by cause when recorded."""
    def sec(key):
        v = data.get(key)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    stop, speak = sec("suspended_stop_s"), sec("suspended_speaking_s")
    parts = []
    if stop is not None or speak is not None:
        if (stop or 0) >= 60:
            parts.append("%d min suspended by a household stop" % round((stop or 0) / 60))
        if (speak or 0) >= 60:
            parts.append("%d min paused while Mishe spoke" % round((speak or 0) / 60))
    else:
        susp = sec("suspended_s")
        if susp is not None and susp >= 60:
            parts.append("%d min suspended" % round(susp / 60))
    return (" (" + "; ".join(parts) + ")") if parts else ""


def containment_trip_line(now, heartbeat_mtime):
    """Name a guard trip inside a listener gap; never infer a cause from silence alone."""
    if heartbeat_mtime is None or heartbeat_mtime > now:
        return None
    try:
        paths = sorted(CONTAINMENT_DIR.glob("tripped-*.json"))[-64:]
    except OSError:
        return None
    for path in reversed(paths):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        at, reason = record.get("at"), record.get("reason")
        if not isinstance(at, (int, float)) or not isinstance(reason, str):
            continue
        if not heartbeat_mtime - 60 <= at <= now:
            continue
        return "  listener gap: containment trip %sZ (%s); guard owner" % (
            time.strftime("%H:%M:%S", time.gmtime(at)), reason[:80])
    return None



def containment_trip_times():
    """Epoch seconds `at` of retained containment trips, or None when the records are unreadable."""
    try:
        paths = sorted(CONTAINMENT_DIR.glob("tripped-*.json"))[-128:]
    except OSError:
        return None
    times = []
    for path in paths:
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        at = record.get("at")
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            times.append(float(at))
    return times


def _speaking_covered_gaps(gaps):
    """How many of ``gaps`` coincide with Mishe's own speaking pause, from retained utterances.

    The listener mutes itself while the mouth holds speaking.lock (a spoken line or ack
    clip plays), so that blind spell is by design, not a lost observation. Reads the
    responder log's spoken/ack rows and attributes a gap only when their intervals cover
    all but SPEAKING_GAP_SLACK_S of it; missing, unreadable or partial rows attribute none.
    """
    rows = read_rows(RESPONDER_FILE, limit=2000)
    if not rows:
        return 0
    intervals = []
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") not in ("spoken", "ack"):
            continue
        start, end = row.get("t"), row.get("end")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                   for v in (start, end)) or end < start:
            continue
        intervals.append((float(start), float(end)))
    if not intervals:
        return 0
    intervals.sort()
    matched = 0
    for gap_start, gap_end in gaps:
        covered = 0.0
        cur_start = cur_end = None
        for start, end in intervals:
            start, end = max(start, gap_start), min(end, gap_end)
            if end <= start:
                continue
            if cur_start is None:
                cur_start, cur_end = start, end
            elif start <= cur_end:
                cur_end = max(cur_end, end)
            else:
                covered += cur_end - cur_start
                cur_start, cur_end = start, end
        if cur_start is not None:
            covered += cur_end - cur_start
        if (gap_end - gap_start) - covered <= SPEAKING_GAP_SLACK_S:
            matched += 1
    return matched


def _unheard_gap_clause(now, gaps):
    """Name notable blind gaps' count, worst length and latest end, and containment trips inside them.

    Never infers a cause from silence alone: a containment trip is named only when a
    retained trip record's own timestamp falls inside the gap interval; the wording says a
    trip record falls inside the gap, not that the trip caused the whole gap (one record can
    sit inside a much longer host-downtime gap). A gap covered by retained spoken/ack rows
    is likewise named as Mishe's own speaking pause, not left as an unexplained outage.
    """
    notable = [g for g in gaps if g[1] - g[0] >= AUDIO_UNHEARD_NOTABLE_GAP_S]
    if not notable:
        return ""
    longest = max(g[1] - g[0] for g in notable)
    latest_end = max(g[1] for g in notable)
    if latest_end >= now:
        latest = "latest gap ongoing"
    else:
        latest = "latest ended %s ago" % _age_text(max(0.0, now - latest_end))
    text = " (%d gap%s, longest %s, %s" % (
        len(notable), "" if len(notable) == 1 else "s", _age_text(longest), latest)
    times = containment_trip_times()
    if times is not None:
        matched = sum(1 for start, end in notable
                      if any(start <= at <= end for at in times))
        if matched == len(notable):
            text += "; a containment trip record falls inside each gap"
        elif matched:
            text += "; a containment trip record falls inside %d of %d gaps" % (matched, len(notable))
    speaking = _speaking_covered_gaps(notable)
    if speaking:
        if speaking == len(notable) == 1:
            text += "; it is Mishe's own speaking pause (listener muted while a line plays; not a fault)"
        elif speaking == len(notable):
            text += "; each is Mishe's own speaking pause (listener muted while a line plays; not a fault)"
        else:
            text += "; %d of %d %s Mishe's own speaking pause (listener muted while a line plays; not a fault)" % (
                speaking, len(notable), "is" if speaking == 1 else "are")
    return text + ")"


def sound_lines(now):
    listener = audio_listener_line(now)
    detail = audio_unheard_detail(AUDIO, now)
    if detail is None:
        listener += "; unheard UNKNOWN (audio log unreadable)"
    else:
        total_s, gaps = detail
        unheard = int(total_s // 60)
        if unheard:
            listener += "; unheard %d min of the last 24 h" % unheard
            listener += _unheard_gap_clause(now, gaps)
    out = [listener]
    if listener.startswith("  LISTENER: UNKNOWN"):
        try:
            heartbeat_mtime = AUDIO_STATUS.stat().st_mtime
        except OSError:
            heartbeat_mtime = None
        cause = containment_trip_line(now, heartbeat_mtime)
        if cause:
            out.append(cause)
    rows = read_rows(AUDIO)
    if rows is None:
        out.append("  SOUND: UNKNOWN (no audio log at all)")
        return out
    if not rows:
        out.append("  SOUND: UNKNOWN (audio log empty)")
        return out
    mics = {}
    for r in rows:
        mics.setdefault(r.get("room", "?") + " / " + str(r.get("source", "?")), []).append(r)
    for mic, mrows in mics.items():
        last = mrows[-1]
        age = int(now - last.get("t", 0))
        state = last.get("status", "?")
        fresh = "" if age < 300 else "  STALE: no sampling for %d min (UNKNOWN now)" % (age // 60)
        out.append("  %s  rms %.0f  %s  %ds ago%s" % (mic, last.get("rms", 0), state, age, fresh))
        out.append("    level " + rms_spark([r.get("rms", 0) for r in mrows[-40:]]))
    heard = [r for r in rows if r.get("text") and now - r.get("t", 0) < TRANSCRIPT_WINDOW_S]
    # Gate-dropped segments are never transcribed, so "every segment" would
    # certify checking the listener did not do (last hour live: 437 dropped
    # of 515; the wake signal itself was one). Name the actual denominator:
    # every gate-passed segment. An empty kept list then leaves three real
    # causes, and the dropped one must be named: nothing passed the gate
    # (nothing to transcribe), or passed segments had no hint word / the
    # transcriber returned none.
    out.append("  heard in the last %d min (every gate-passed segment is transcribed; only kept text is shown):"
               % (TRANSCRIPT_WINDOW_S // 60))
    if not heard:
        out.append("    (no kept text: no gate-passed segment had the hint word, or all were dropped at the energy gate, or the transcriber returned none)")
    for r in heard[-5:]:
        out.append("    %s %s: %s" % (time.strftime("%H:%M:%S", time.gmtime(r["t"])), r.get("room", "?"),
                                      str(r["text"])[:90]))
    return out

TEXT_AROUND_US_TAIL = 30  # lines of today's transcript shown; the digest keeps the whole day


def wrap_text(text, width):
    """Wrap one transcript line to the pane, keeping every word whole (no ellipsis, no cut)."""
    lines, cur = [], ""
    for word in str(text).split():
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}" if cur else word
    if cur:
        lines.append(cur)
    return lines or [""]


def text_around_us_lines(now, width, max_rows=None):
    """Rolling tail of today's transcript, newest last, read-only from the private store.

    The text stays on this screen: nothing is copied, logged or kept here. An absent
    store reads "no transcript yet" and an absent or stale listener heartbeat reads
    its UNKNOWN state, so an unwritten day never looks like a silent house.

    ``max_rows`` budgets the drawn transcript rows (header lines included): the
    41-row pane must keep the sections after this one (DAYLIGHT/RHYTHM and the
    WHERE IS ILYA/MAP/PATTERNS tail) visible, so a full day's tail is shown as its
    newest fitting rows plus one omission line naming the hidden count. Rows are
    never cut mid-transcript-line: a wrapped row that does not fit whole is dropped
    from the older end. With no budget the historical newest-30 tail is shown.
    """
    out = ["  " + audio_listener_line(now).strip(), digest_line(now)]
    try:
        rows = [json.loads(x) for x in tau._day_path(SITE, tau.day_of(now)).read_text(
            encoding="utf-8").splitlines() if x.strip()]
    except FileNotFoundError:
        out.append("  no transcript yet")
        return out
    except (OSError, ValueError) as exc:
        out.append("  transcript UNKNOWN (unreadable: %s)" % type(exc).__name__)
        return out
    if not rows:
        out.append("  no transcript yet")
        return out
    tail = rows[-TEXT_AROUND_US_TAIL:]
    out.append("  today: %d lines kept (tail %d)" % (len(rows), min(len(rows), TEXT_AROUND_US_TAIL)))
    body_lines: list[str] = []
    line_spans: list[tuple[int, int]] = []  # (start, end) row-index span per transcript line
    for r in tail:
        stamp = str(r.get("t", "?"))
        body = wrap_text(r.get("text", ""), max(10, width - 12))
        start = len(body_lines)
        body_lines.append("  %sZ  %s" % (stamp, body[0]))
        body_lines += ["  " + " " * 9 + b for b in body[1:]]
        line_spans.append((start, len(body_lines)))
    header_n = len(out)
    if max_rows is None:
        return out + body_lines
    budget = max(0, max_rows - header_n)
    # Reserve one row for the omission line when anything would be hidden.
    keep = budget - 1 if len(body_lines) > budget else budget
    shown = body_lines
    if len(body_lines) > keep:
        shown = []
        for start, end in reversed(line_spans):
            span = body_lines[start:end]
            if len(span) > keep:
                continue
            shown = span + shown
            keep -= len(span)
            if keep <= 0:
                break
        hidden = len(body_lines) - len(shown)
        if hidden:
            shown.append("  ... %d more transcript line(s) not shown to fit the pane; "
                         "today: %d lines kept (newest fitting above)" % (hidden, len(rows)))
    return out + shown


def digest_line(now):
    """Whether yesterday's digest was delivered: the signal's own reading, never inferred from the store.

    An absent or expired signal is UNKNOWN, so a quiet day never reads as a delivered one.
    """
    try:
        doc = json.loads((SITE / "signals" / "text-around-us-delivery.json").read_text())
    except (OSError, ValueError):
        return "  DIGEST: UNKNOWN (text-around-us-delivery has no reading yet)"
    if not isinstance(doc, dict):
        return "  DIGEST: UNKNOWN (text-around-us-delivery unreadable)"
    age = int(now - float(doc.get("observed_at", 0) or 0))
    if doc.get("state") != "OK":
        return "  DIGEST: UNKNOWN (text-around-us-delivery: %s)" % (doc.get("reason") or "no value")[:90]
    return "  DIGEST: delivered (%s, %s ago)" % (doc.get("value", "?"), _age_text(max(0, age)))


def read_json_file(path):
    try:
        return json.loads(path.read_text()), path.stat().st_mtime
    except (OSError, ValueError):
        return None, None


def stale_note(mtime, now):
    if mtime is None:
        return ""
    age = now - mtime
    return "" if age <= FEED_MAX_AGE_S else "  STALE: written %d min ago (UNKNOWN now)" % (age // 60)


def hour_spark(values, top):
    """24 UTC hours; a missing hour is a dot, never a guessed level."""
    return "".join("·" if v is None else SPARK[min(7, int(v / top * 7.999))] for v in values)


def _hour_days(hours, h):
    """Distinct UTC days behind an hour's median; 0 when the curve predates the count."""
    days = (hours.get("%02d" % h) or {}).get("days")
    return days if isinstance(days, int) else 0


def _day_span(hours, known):
    """Days behind the shown hours' medians, as a readable range.

    A median over many days barely moves for one odd night, so the reader must
    see how thin an hour is: the bedroom's night hours rest on a handful of days
    while its daytime hours rest on dozens. A curve without the count is UNKNOWN
    about its own depth, never assumed deep. An hour counted as 0 rests on no
    recorded day, so it is not evidence of depth and must not widen the range:
    a mixed curve would otherwise read as `N-N` when only one end is backed.

    When counted hours differ, the thinnest hour is named (`03Z thinnest: 6 days`):
    a range alone does not say whether thin hours are one odd hour or a whole
    night block, and the map's bedroom line already names it in this form. The
    first hour at the minimum is named when several tie (the bedroom's 03Z and
    04Z both rest on 6 days; 03Z is the start of the thin block, not a claim
    that 04Z is deep). No thinnest hour is named when any shown hour is
    uncounted, matching the map: an unrecorded hour could be thinner.
    """
    days = [_hour_days(hours, h) for h in known]
    if not days:
        return "days: none"
    counted = [d for d in days if d]
    if not counted:
        return "day depth UNKNOWN (curve has no day count)"
    lo, hi = min(counted), max(counted)
    range_text = "days per hour %d-%d" % (lo, hi) if lo != hi else "days per hour %d" % lo
    uncounted = len(days) - len(counted)
    if uncounted:
        range_text += " (%d hour%s uncounted)" % (uncounted, "" if uncounted == 1 else "s")
    elif lo != hi:
        thinnest = min(h for h, d in zip(known, days) if d == lo)
        range_text += " (%02dZ thinnest: %d day%s)" % (thinnest, lo, "" if lo == 1 else "s")
    return range_text


def daylight_lines(now):
    data, mtime = read_json_file(DAYLIGHT_FILE)
    if not isinstance(data, dict) or not data.get("rooms"):
        return ["  DAYLIGHT: UNKNOWN (no daylight curve yet)"]
    cam_age = camera_freshness_note(now, last_ok=last_ok_by_room())
    now_hour = time.gmtime(now).tm_hour
    out = []
    for room, info in data["rooms"].items():
        hours = info.get("hours", {})
        vals = [hours.get("%02d" % h, {}).get("median_luma") for h in range(24)]
        known = [h for h, v in enumerate(vals) if v is not None]
        # Call out the current UTC hour's bin so a reader can find "now" on the
        # 00Z..23Z sparkline and compare it with live readings. "last hour"
        # named the numerically last bin (23:00Z) and read as "the most recent
        # hour elapsed" at every other clock time.
        if vals[now_hour] is not None:
            latest = "this hour %02d:00Z median luma %.1f" % (now_hour, vals[now_hour])
        elif known:
            # The current hour has no retained median; never print another
            # hour's value under this hour's name.
            latest = "this hour %02d:00Z median luma UNKNOWN" % now_hour
        else:
            latest = "no usable hour yet"
        span = _day_span(hours, known)
        out.append("  DAYLIGHT %-12s %s  %s  %s" % (room, hour_spark(vals, 255.0), latest, span))
    out.append("           hours 00Z..23Z, lamp steps removed, scale 0-255 luma; an hour is the median of all retained days, not today" + stale_note(mtime, now))
    if cam_age:
        out.append("           " + cam_age)
    return out

def last_ok_by_room():
    """room -> newest ok frame stamp, by a backwards scan of the log, for rooms whose window has no ok row.

    The window keeps only the last 600 rows, so a long outage can hide every
    success from it. A room with an ok row in its window needs no scan (None),
    so the cost is bounded by the outage, not by every draw.
    """
    out = {}
    for room, cam in CAMERAS.items():
        if any(_usable_ok(r) for r in cam.get("rows") or []):
            continue
        out[room] = last_ok_stamp(LOG, room)
    return out

def camera_freshness_note(now, window_s=2 * 3600, last_ok=None):
    """Age of the newest ok camera row across all rooms, as a person-readable note.

    The daylight curve is a median over all retained days, so a camera that has
    delivered no usable frame for hours does not make the curve an outage: its
    history still stands, and what is missing is today's frames. Say that beside
    the curve instead of letting the current hour's retained median read as
    today's brightness. "No usable frame" covers every cause (unreachable host,
    blind lens, near-black frame); calling that state "dark" would collide with
    the dark_flat frame class. None only when every room saw a usable frame
    recently (the oldest room's newest usable frame is within window_s).

    The retained rows span only the tail of the log, so a long outage can fill
    the window with no success and this note then says "no ok frame on record"
    although earlier frames exist. Pass ``last_ok`` (room -> newest ok stamp,
    from a backwards scan of the log, as ``room_box`` already does) and such a
    room is aged from that stamp instead; a missing entry stays UNKNOWN.
    """
    last_ok = last_ok or {}
    ages = []
    no_frame_rooms = 0
    for room, cam in CAMERAS.items():
        rows = cam.get("rows") or []
        ok = [r for r in rows if _usable_ok(r) and isinstance(r.get("captured_at_epoch_s"), (int, float))]
        if ok:
            ages.append(now - max(r["captured_at_epoch_s"] for r in ok))
        else:
            stamp = last_ok.get(room)
            if isinstance(stamp, (int, float)):
                ages.append(now - stamp)
            else:
                no_frame_rooms += 1
    if not ages:
        return "camera: no ok frame on record (curve is UNKNOWN, not dark)"
    if max(ages) > window_s:
        return ("camera: no usable frame for %s in at least one room — today's frames are "
                "missing; hourly curve is retained history, not today" % _age_text(max(ages)))
    if no_frame_rooms:
        return "camera: no ok frame on record in at least one room (that curve is UNKNOWN, not dark)"
    return None


def rhythm_lines(now):
    data, mtime = read_json_file(ACTIVITY_FILE)
    if not isinstance(data, dict):
        return ["  RHYTHM: UNKNOWN (no activity reading yet)"]
    out = ["  " + hact.rhythm_line(data.get("summary", {}), now) + stale_note(mtime, now)]
    sound = data.get("sound_by_hour", {}).get("livingroom", {})
    vals = [sound.get("%02d" % h, {}).get("median_rms") for h in range(24)]
    top = max([v for v in vals if v is not None] or [1.0])
    known = [h for h, v in enumerate(vals) if v is not None]
    out.append("  SOUND by UTC hour, living room (median rms of all segments, pooled over retained days): " + hour_spark(vals, max(top, 1.0)) + "  " + _day_span(sound, known))
    return out


def mouth_line(now):
    """Did Mishe's voice reach the room? Plain words from the household-mouth check's own reading.

    A quiet room reads UNKNOWN by design (nothing was spoken for the check to judge), not a
    fault; the check's own reason says so and is shown here so a reader does not take UNKNOWN
    for a broken speaker. The signal store is the one reader, so a stopped producer or a
    malformed registry reads its own UNKNOWN rather than a cached claim.
    """
    try:
        sig = signal_store.read(SITE, "household-mouth", now=now)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return "  MOUTH: UNKNOWN (household-mouth signal unreadable: %s)" % type(exc).__name__
    state, value = sig.state, sig.value
    reason = str(sig.reason or "")
    word = value if state == "OK" else state
    prefix = f"{word} household-mouth: "
    detail = reason[len(prefix):] if reason.startswith(prefix) else reason
    if state == "OK" and value == "GREEN":
        return "  MOUTH: GREEN — a line played on the speaker in the last 15 min"
    if state == "OK" and value == "RED":
        return "  MOUTH: RED — " + (detail or "a line did not reach the room as routed")
    if state == "UNKNOWN":
        return "  MOUTH: UNKNOWN — " + (detail or "no fresh judgement")
    return "  MOUTH: UNKNOWN (%s%s)" % (word or "no state", ": " + detail if detail else "")


def voice_lines():
    size = None
    try:
        size = (XTTS_DIR / "model.pth").stat().st_size
    except OSError:
        pass
    model = "model ok" if size == XTTS_SIZE else ("model MISSING" if size is None else "model WRONG SIZE")
    sock = XTTS_DIR.parent.parent.parent.parent / ".mesh/voice-clone/xtts.sock"
    try:
        live = sock.is_socket()
    except OSError:
        live = False
    unit = "?"
    try:
        import subprocess
        unit = subprocess.run(["systemctl", "--user", "is-active", "mesh-voice-clone.service"],
                              capture_output=True, text=True, timeout=5).stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        pass
    # on demand: the unit rests "inactive" while systemd holds the socket; "failed" or no socket is RED
    state = "OK" if (size == XTTS_SIZE and unit in ("active", "inactive") and live) else "RED"
    return ["  VOICE clone: %s  (%s, unit %s, socket %s)  synth probe not wired yet" %
            (state, model, unit, "present" if live else "absent")]


def box(title, lines, width):
    top = "┌─ " + title + " " + "─" * max(0, width - len(title) - 5) + "┐"
    body = ["│ " + l.ljust(width - 4)[:width - 4] + " │" for l in lines]
    return [top] + body + ["└" + "─" * (width - 2) + "┘"]


def _wifi_presence(target, now=None):
    """The camera host's Wi-Fi signal in dBm from the newest fresh router read, or None.

    A Mac that is still associated answers ARP but often not ssh (it sleeps), so "No route to
    host" alone reads like a fault. network_view already owns that reading and its staleness
    rule; reuse it rather than reading the router log a second way. The router names the host
    itself (`iMac-Rozalia.lan` for its address), so resolve the target's host rather than
    matching the ssh user or the address text.
    """
    if not target or "@" not in str(target):
        return None
    host = str(target).split("@", 1)[1]
    try:
        # mDNS appends `.lan` (or `.local`); the router lists the bare host name.
        name = socket.gethostbyaddr(host)[0].split(".", 1)[0]
    except (OSError, socket.herror):
        return None
    nv = sys.modules.get("network_view")
    try:
        if nv is None:
            spec = importlib.util.spec_from_file_location(
                "network_view", Path(__file__).with_name("network_view.py"))
            if spec is None or spec.loader is None:
                return None
            nv = importlib.util.module_from_spec(spec)
            sys.modules["network_view"] = nv
            spec.loader.exec_module(nv)
        return nv.wifi_presence(now).get(nv.plain_name(name))
    except (OSError, ValueError):
        return None


def _last_ok_age(cam, now):
    """Seconds since the newest ok camera row, from all retained rows and successes.

    The retained rows span only the tail of the log (they are truncated), so the
    newest ok row may lie before rows[0]; the successes list is the fallback, and
    ``last_ok`` (a reverse scan of the log) covers a window with no success at all.
    None when none holds a usable timestamp.
    """
    stamps = [r.get("captured_at_epoch_s") for r in cam.get("rows") or [] if _usable_ok(r)]
    stamps += [r.get("captured_at_epoch_s") for r in cam.get("hist") or []]
    stamps += [cam.get("last_ok")]
    stamps = [t for t in stamps if isinstance(t, (int, float))]
    return max(0.0, now - max(stamps)) if stamps else None

def coverage_line(cam, now, window_s=24 * 3600):
    """Share of the trailing day the camera actually saw, as one line; None without rows.

    A single reading says nothing about how much of the day was observed: the
    bedroom Mac sleeps at night, so a fresh frame at noon can hide a camera that
    was dark most of the previous night. Counted over the retained rows inside
    the window in samples (the duty's cadence is the unit), and the span is the
    rows' own, so a truncated history never claims a day it does not cover.

    The unseen share is split by kind, because '49%' over a dark night and '49%'
    over a broken camera read identically and mean opposite things: rows too dark
    to image (dark_flat, or an ok row under the luma floor) are named as dark,
    and blind/unavailable rows are named by kind. A camera dark only at night
    then reads as 'unseen N (all too dark)', a broken one as 'unseen N (M blind,
    K unavailable)'. Retained 2026-12-13: bedroom 168 of 292 usable in 24 h, the
    rest dark_flat at luma ~0.4, while the living room saw 469 of 469.
    """
    rows = [r for r in cam.get("rows") or []
            if isinstance(r.get("captured_at_epoch_s"), (int, float))
            and now - r["captured_at_epoch_s"] <= window_s]
    if not rows:
        return None
    ok = sum(1 for r in rows if _usable_ok(r))
    share = 100.0 * ok / len(rows)
    span = max(r["captured_at_epoch_s"] for r in rows) - min(r["captured_at_epoch_s"] for r in rows)
    covered = _age_text(span)
    line = "seen %d of %d (%.0f%%) over %s" % (ok, len(rows), share, covered)
    unseen = [r for r in rows if not _usable_ok(r)]
    if unseen:
        # blind is its own named kind (status blind after repeated dark_flat);
        # only near-black ok rows are "dark". Folding blind into dark hid the
        # 2026-12-14 midday blind run behind a night-darkness reading.
        dark = sum(1 for r in unseen if r.get("status") == "ok" and _near_black(r))
        by_kind = {}
        for r in unseen:
            if r.get("status") == "ok" and _near_black(r):
                continue
            kind = r.get("status") if isinstance(r.get("status"), str) else "unknown"
            by_kind[kind] = by_kind.get(kind, 0) + 1
        if not by_kind:
            line += "; unseen %d all too dark" % dark
        else:
            parts = ["%d dark" % dark] if dark else []
            parts += ["%d %s" % (n, k) for k, n in sorted(by_kind.items(), key=lambda kv: -kv[1])]
            line += "; unseen %d (%s)" % (len(unseen), ", ".join(parts))
    stamps = sorted(r["captured_at_epoch_s"] for r in rows)
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    if gaps and max(gaps) > 3600:
        line += "; longest gap %s (no rows)" % _age_text(max(gaps))
    return line


def room_box(name, cam, width):
    lines = []
    res = cam["reading"]
    if res is None:
        lines.append("camera: waiting for first sample")
    elif res.get("status") != "ok":
        reason = str(res.get("reason", "?"))
        code = res.get("reason_code") or ""
        # A long unreachable streak is a person-visible fact, not just UNKNOWN:
        # say how long the camera has been dark so "UNKNOWN" does not read as fresh.
        streak = _unreachable_streak(cam)
        if code == "mac_unreachable" and streak:
            lower_bound = bool(cam.get("rows_truncated") and cam.get("rows") and
                               cam["rows"][0].get("status") == "unavailable")
            age = _age_text(streak)
            duration = ("≥ " + age) if lower_bound else ("for " + age)
            lines.append("UNKNOWN: unreachable " + duration)
            # Wrap, never truncate (live 2026-12-14 23:13Z: at half-pane width 46
            # the reason cut at 'upload:' — host and the scp tail from 28daff2
            # never reached the pane). wrap_text keeps words whole; a token
            # longer than the box stays whole on its own line and box() cuts it.
            _reason_lines = wrap_text("  last reason: " + reason, max(10, width - 8))
            for _i, _rl in enumerate(_reason_lines):
                lines.append(_rl if _i == 0 else "    " + _rl)
            last_ok_age = _last_ok_age(cam, time.time())
            if last_ok_age is not None:
                lines.append("  last usable frame %s ago" % _age_text(last_ok_age))
            else:
                lines.append("  last usable frame UNKNOWN (no retained success)")
            blind = _preceding_blind_run(cam)
            if blind is not None:
                bsecs, btrunc = blind
                lines.append("  blind on camera %sfor %s before that" % ("≥ " if btrunc else "", _age_text(bsecs)))
            # A sleeping Mac stays on Wi-Fi while it stops answering ssh, so name that
            # when the router saw it: a night-time outage then reads as sleep, not a fault.
            dbm = _wifi_presence(cam.get("target"))
            if dbm is not None:
                lines.append("  still on Wi-Fi (%d dBm): may be asleep" % dbm)
            # Retained history answers whether this outage is the Mac's recurring
            # nightly pattern or a new fault; thin history prints nothing.
            rhythm = cam.get("outage_rhythm")
            if rhythm:
                a, b = rhythm["start"]
                c, d = rhythm["end"]
                _rhythm_line = ("  rhythm: %d outages >2 h in %d d; starts %02dZ–%02dZ, "
                                "back %02dZ–%02dZ"
                                % (rhythm["runs"], rhythm["days"], a, b, c, d))
                for _i, _rl in enumerate(wrap_text(_rhythm_line, max(10, width - 6))):
                    lines.append(_rl if _i == 0 else "    " + _rl)
                # The quartile rhythm can read as a promise ("back 08Z-14Z"). When one
                # completed outage dwarfs the rest, say so: live 2026-12-24 the bedroom
                # Mac was out 65 h (Dec 21 21Z-Dec 24 15Z), 2.9x the next longest 23 h,
                # while the rhythm line alone showed a normal nightly pattern.
                longest = rhythm.get("longest") if isinstance(rhythm.get("longest"), dict) else None
                lsec = longest.get("seconds") if longest else None
                nsec = rhythm.get("next_seconds")
                if (isinstance(lsec, (int, float)) and isinstance(nsec, (int, float))
                        and nsec > 0 and lsec >= 1.5 * nsec):
                    ls, le = longest.get("start"), longest.get("end")
                    span = ""
                    try:
                        span = " (%s–%s)" % (
                            datetime.fromtimestamp(ls, timezone.utc).strftime("%b %d %HZ"),
                            datetime.fromtimestamp(le, timezone.utc).strftime("%b %d %HZ"))
                    except (TypeError, ValueError, OSError):
                        pass
                    _long_line = "  longest outage: %s%s; next longest %s" % (
                        _age_text(lsec), span, _age_text(nsec))
                    for _i, _rl in enumerate(wrap_text(_long_line, max(10, width - 6))):
                        lines.append(_rl if _i == 0 else "    " + _rl)
        elif res.get("status") == "blind":
            # Ongoing blind: the run is still current, so name its span to now
            # (live 2026-12-14 13:23Z: blind declared 13:01Z, box read generic
            # UNKNOWN with the reason truncated at width and no duration).
            # Walk back over near-black rows (ok dark_flat before declaration
            # plus blind after) so the span is the whole dark run, not only
            # since the status flipped.
            lines.append("camera: blind (no usable image)")
            last_ok_age = _last_ok_age(cam, time.time())
            if last_ok_age is not None:
                lines.append("  last usable frame %s ago" % _age_text(last_ok_age))
            else:
                lines.append("  last usable frame UNKNOWN (no retained success)")
            rows = cam.get("rows") or []
            run_start = None
            truncated = False
            for idx in range(len(rows) - 1, -1, -1):
                if not _near_black(rows[idx]):
                    break
                run_start = rows[idx].get("captured_at_epoch_s")
            else:
                truncated = bool(cam.get("rows_truncated"))
            if isinstance(run_start, (int, float)):
                lines.append("  blind on camera %sfor %s" % ("≥ " if truncated else "", _age_text(max(0.0, time.time() - run_start))))
        else:
            # Wrap, never truncate (same live shape as mac_unreachable, 2026-12-15
            # 00:42Z: mac_capture_incomplete read 'camera: UNKNOWN -
            # DeviceCaptureIncomplete:' and hid the scp tail). wrap_text keeps
            # words whole; a token longer than the box stays whole on its own
            # line and box() cuts it.
            _reason_lines = wrap_text("camera: UNKNOWN - " + reason, max(10, width - 8))
            for _i, _rl in enumerate(_reason_lines):
                lines.append(_rl if _i == 0 else "    " + _rl)
            last_ok_age = _last_ok_age(cam, time.time())
            if last_ok_age is not None:
                lines.append("  last usable frame %s ago" % _age_text(last_ok_age))
            blind = _preceding_blind_run(cam)
            if blind is not None:
                bsecs, btrunc = blind
                lines.append("  blind on camera %sfor %s before that" % ("≥ " if btrunc else "", _age_text(bsecs)))
    elif _near_black(res):
        lines.append("camera: dark frame (not a usable image)")
        last_ok_age = _last_ok_age(cam, time.time())
        if last_ok_age is not None:
            lines.append("  last usable frame %s ago" % _age_text(last_ok_age))
        else:
            lines.append("  last usable frame UNKNOWN (no retained success)")
        rows = cam.get("rows") or []
        run_start = None
        truncated = False
        for idx in range(len(rows) - 1, -1, -1):
            if not _near_black(rows[idx]):
                break
            run_start = rows[idx].get("captured_at_epoch_s")
        else:
            truncated = bool(cam.get("rows_truncated"))
        if isinstance(run_start, (int, float)):
            span = ("≥ " if truncated else "") + _age_text(max(0.0, time.time() - run_start))
            if res.get("dark_routine") is True:
                lines.append("  dark on camera for %s (routine at this hour, not blind)" % span)
            else:
                lines.append("  dark on camera for %s" % span)
    else:
        age = int(time.time() - res["captured_at_epoch_s"])
        d = cam["dist"][-1] if cam["dist"] else None
        # Below the dim floor a frame cannot show motion (the map's DIM_LUMA /
        # activity QUIET_MIN_LUMA): '· quiet' there would certify stillness the
        # sensor cannot measure, so name the limit instead of the motion state.
        luma = res.get("mean_luma")
        if isinstance(luma, (int, float)) and not isinstance(luma, bool) and luma < DIM_LUMA:
            state = "dim, motion unmeasurable"
        else:
            state = "?" if d is None else ("● motion" if d > 6 else ("◐ small change" if d > 2 else "· quiet"))
        lines.append(f"camera {age}s old  luma {res['mean_luma']:.0f}  {state}")
    seen = coverage_line(cam, time.time())
    if seen is not None:
        # box() truncates to inner width, so a long seen+unseen line loses its
        # duration and kind split at half-pane width (live 2026-12-14 13:48Z:
        # 'seen 130 of 202 frames (64%) over the las…'). Wrap on ';' first, then
        # inside a still-too-long unseen clause on ', ' before the closing paren.
        inner = max(10, width - 4)
        def _wrap(text, indent=""):
            if len(text) <= inner:
                return [text]
            chunks, cur = [], text
            while len(cur) > inner:
                cut = cur.rfind(", ", 0, inner + 1)
                if cut <= 0:
                    break
                chunks.append(cur[:cut + 1])
                cur = indent + cur[cut + 2:]
            chunks.append(cur)
            return chunks
        wrapped = []
        for part in seen.split("; "):
            wrapped += _wrap(part if not wrapped else "  " + part, "  ")
        lines += wrapped
    lines.append("presence: UNKNOWN (not validated)")
    return box(name.upper(), lines, width)


def side_by_side(a, b, gap=2):
    n = max(len(a), len(b))
    wa = len(a[0]) if a else 0
    wb = len(b[0]) if b else 0
    a = a + [" " * wa] * (n - len(a))
    b = b + [" " * wb] * (n - len(b))
    return [x + " " * gap + y for x, y in zip(a, b)]



def _pane_rows():
    """Rows this frame may use: the live terminal height minus its final newline,
    capped at the 41-row contract; redirected output uses the 41-row cap."""
    if not sys.stdout.isatty():
        return MAX_ROWS
    try:
        rows = shutil.get_terminal_size((120, 40)).lines
    except OSError:
        rows = 0
    return min(MAX_ROWS, max(1, rows - 1)) if rows else MAX_ROWS
def _fit_lines(lines, max_rows):
    """Wrap long lines to MAX_COLS and fit the row cap, preserving head and tail.

    Long diagnostic lines (e.g. a RHYTHM paragraph) wrap onto continuation rows
    instead of running past 170 cols; a row that overflows still wraps words whole.
    On overflow the expendable middle is the TEXT AROUND US transcript body (the
    bounded change above already budgets it; this is the backstop when head+tail
    alone exceed the pane): cut those rows first, keeping the section header and
    one omission line, and only then fall back to a head/tail cut around the gap.
    """
    rows: list[str] = []
    cont: list[bool] = []  # True for a wrapped continuation row (never a logical start)
    for row in lines:
        if len(row) <= MAX_COLS:
            rows.append(row)
            cont.append(False)
        else:
            parts = (textwrap.wrap(row, width=MAX_COLS, subsequent_indent="    ",
                                   break_long_words=False, break_on_hyphens=False)
                     or [row[:MAX_COLS]])
            for j, part in enumerate(parts):
                rows.append(part)
                cont.append(j > 0)
    if len(rows) <= max_rows:
        return rows
    # Shrink the expendable middles first, keeping every section header: the
    # transcript body (except its LISTENER/DIGEST/'today:' header rows), then
    # the redmi10 daily-shape rows. SIGNAL VALIDITY keeps its header and its
    # first reading (the verdict-flip line) so the section is never a heading
    # over an omission note alone; the forecasts go next.
    # Each shrink replaces the dropped span with one named omission line, so
    # a cut is visible in the pane -- and the closing DAYLIGHT..PATTERNS tail
    # survives even when head+tail alone exceed the cap (live frame was ~52
    # rows before the transcript, 92 with it).
    def _span(start_pred, end_pred):
        s = next((i for i, r in enumerate(rows) if start_pred(r)), None)
        if s is None:
            return None
        e = next((i for i, r in enumerate(rows)
                  if i > s and end_pred(r)), None)
        return (s, e) if e is not None else None

    def _shrink(span, keep_head, label, keep_tail=0):
        nonlocal rows, cont
        if span is None:
            return False
        s, e = span
        tail = keep_tail
        # Transcript: the budget already placed a "not shown ... newest fitting above"
        # omission line and the real newest transcript lines above it. Keep that
        # budget note plus one actual transcript line above it, never the note alone.
        if label == "transcript line(s)":
            note_at = next((i for i in range(e - 1, s, -1)
                            if "not shown to fit the pane" in rows[i]), None)
            if note_at is not None:
                # keep from (newest real line above note) through end of span
                real_above = note_at - 1
                while real_above > s and not rows[real_above].strip():
                    real_above -= 1
                if real_above > s:
                    tail = max(tail, e - real_above)
        end_keep = e - tail if tail else e
        # Transcript header rows are status, not transcript text: DIGEST and the
        # no-transcript/UNKNOWN status are never dropped, and LISTENER (which
        # repeats SOUND above) is the only header row the shrink may drop. Kept
        # as a boundary so the cut cannot hide them behind a note claiming
        # transcript lines were cut (2026-12-31 live pane: "2 more transcript
        # line(s) cut" beside "no transcript yet", DIGEST line gone).
        if label == "transcript line(s)":
            protected = next((i for i in range(s + keep_head, end_keep)
                              if rows[i].startswith(("  DIGEST", "  today:",
                                                     "  no transcript yet", "  transcript UNKNOWN"))),
                             None)
            if protected is not None:
                end_keep = protected
        # Never split a wrapped line at a keep boundary: keep a continuation
        # whose parent is kept, and keep the parent of a kept continuation.
        a = s + keep_head
        b = end_keep
        while a < b and cont[a]:
            a += 1
        while b > a and b < len(rows) and cont[b]:
            b -= 1
        keep_head = a - s
        end_keep = b
        dropped_rows = rows[s + keep_head:end_keep]
        if not dropped_rows:
            return False
        if label == "transcript line(s)":
            if all(
                    r.startswith(("  LISTENER", "  DIGEST", "  today:")) or not r.strip()
                    for r in dropped_rows):
                label = "transcript header line(s)"
        # Blank separator rows in the span are dropped too but are not "lines
        # cut": count only content rows so the note matches what the reader
        # could have seen (live 2027-01-01: SIGNAL VALIDITY said "4 more" when
        # 2 forecast lines and 2 blank rows were cut).
        dropped_n = sum(1 for r in dropped_rows if r.strip())
        if dropped_n <= 0:
            rows = rows[:s + keep_head] + rows[end_keep:]
            cont = cont[:s + keep_head] + cont[end_keep:]
            return True
        note = ("  ... %d more %s cut to fit the pane" % (dropped_n, label))[:MAX_COLS]
        rows = rows[:s + keep_head] + [note] + rows[end_keep:e] + rows[e:]
        cont = cont[:s + keep_head] + [False] + cont[end_keep:e] + cont[e:]
        return True

    # (start_pred, end_pred, label, keep_head, keep_tail) per pass; the
    # transcript keeps its newest line (keep_tail=2: line + blank) at every pass.
    spans = [
        (lambda r: r.startswith("TEXT AROUND US"),
         lambda r: r.startswith("DAYLIGHT, RHYTHM"), "transcript line(s)", 4, 2),
        (lambda r: r.startswith("SIGNAL VALIDITY"),
         lambda r: r.startswith("SOUND, VOICE"), "signal-validity line(s)", 2, 0),
        (lambda r: "daily shape by UTC hour" in r,
         lambda r: r.startswith("  position of phones"), "daily-shape line(s)", 1, 0),
        (lambda r: r.startswith("  signal"),
         lambda r: r.startswith("  phone bodies"), "phone-signal line(s)", 2, 0),
        (lambda r: "heard in the last 10 min" in r,
         lambda r: r.startswith("  VOICE clone"), "sound-detail line(s)", 1, 1),
        (lambda r: r.startswith("  redmi10  acceleration"),
         lambda r: "daily shape by UTC hour" in r, "phone-detail line(s)", 1, 0),
    ]
    for start_pred, end_pred, label, keep_head, keep_tail in spans:
        if len(rows) <= max_rows:
            break
        _shrink(_span(start_pred, end_pred), keep_head, label, keep_tail=keep_tail)
    if len(rows) > max_rows:
        # Deeper pass: transcript header rows only (newest real line still kept).
        _shrink(_span(lambda r: r.startswith("TEXT AROUND US"),
                      lambda r: r.startswith("DAYLIGHT, RHYTHM")), 1, "transcript line(s)", keep_tail=2)
    if len(rows) > max_rows:
        # Collapse consecutive blank rows (the frame carries several); no
        # content line is lost and no omission note is needed for a blank.
        collapsed: list[str] = []
        collapsed_cont: list[bool] = []
        for r, c in zip(rows, cont):
            if r == "" and collapsed and collapsed[-1] == "":
                continue
            collapsed.append(r)
            collapsed_cont.append(c)
        rows, cont = collapsed, collapsed_cont
    # Fallback: keep the head through the transcript's kept newest line and
    # the DAYLIGHT..PATTERNS tail; trim daylight room rows first, then middle
    # rows, with one named cut line.
    tail_at = next((i for i, r in enumerate(rows)
                    if r.startswith("DAYLIGHT, RHYTHM")), None)
    if tail_at is not None:
        tail = rows[tail_at:]
        tail_cont = cont[tail_at:]
        note_at = next((i for i, r in enumerate(rows)
                        if "transcript line(s) cut" in r or "transcript header line(s) cut" in r), None)
        # Keep the already-shrunk transcript section whole (its header, omission
        # note, DIGEST/status rows and newest line), so trimming older head rows
        # cannot drop any of them.
        if note_at is not None:
            keep_from = note_at - 1 if note_at > 0 and rows[note_at - 1].startswith("TEXT AROUND US") else note_at
            transcript = rows[keep_from:tail_at]
            trans_cont = cont[keep_from:tail_at]
        else:
            keep_from = None
            transcript = []
            trans_cont = []
        head = rows[:keep_from] if note_at is not None else rows[:tail_at]
        head_cont = cont[:keep_from] if note_at is not None else cont[:tail_at]

        def _protected_line(rows_tail, flags, index):
            r = rows_tail[index]
            # The DAYLIGHT curve rows are what "hours 00Z..23Z" and "today's
            # frames are missing; hourly curve is retained history" describe:
            # keeping the legend and the freshness warning while dropping both
            # curves reads as a broken frame (2026-12-25 live 41-row pane had
            # the note, no curve).
            if ("camera: no usable frame" in r or "camera: no ok frame" in r
                    or "hours 00Z..23Z" in r
                    or r.startswith(("  DAYLIGHT", "  MAP EVIDENCE", "  MAP LEARNED PRIORS",
                                     "  hint only", "  RHYTHM", "WHERE IS", "PATTERNS"))):
                return True
            # A wrapped continuation belongs to its parent line: keeping the
            # first row while dropping its tail silently cut a sentence in half
            # (2026-12-31 live pane: "phone bodies ... (begins at" and
            # "BRUNO ... too old to"). RHYTHM keeps its own marked-abbreviation
            # path, so its continuations stay droppable below.
            if flags and flags[index] and index > 0:
                parent = index - 1
                while parent > 0 and flags[parent]:
                    parent -= 1
                if rows_tail[parent].startswith("  RHYTHM"):
                    return False
                return _protected_line(rows_tail, flags, parent)
            return False

        def _drop_span(rows_, flags, index):
            """End index of the logical wrapped line starting at index (inclusive)."""
            if flags and flags[index]:
                return index + 1
            j = index + 1
            while j < len(rows_) and flags[j]:
                j += 1
            return j

        while len(head) + len(transcript) + len(tail) > max_rows - 1 and len(tail) > 6:
            drop = next((i for i in range(1, len(tail))
                         if not _protected_line(tail, tail_cont, i)
                         and not tail[i].startswith(("  RHYTHM", "WHERE IS", "PATTERNS"))), None)
            if drop is None:
                break
            # A wrapped continuation of the kept RHYTHM paragraph is dropped
            # silently and the first row still reads as a complete sentence
            # ("longest quiet block 00:48Z on 2026-11-18"). Mark the kept row
            # so the truncation is visible rather than a false full reading.
            if tail_cont[drop]:
                parent = drop - 1
                while parent > 0 and tail_cont[parent]:
                    parent -= 1
                if (tail[parent].startswith("  RHYTHM")
                        and not tail[parent].endswith(" …")):
                    first = tail[parent]
                    if len(first) + 2 <= MAX_COLS:
                        tail[parent] = first + " …"
                    else:
                        tail[parent] = first[:MAX_COLS - 2].rsplit(" ", 1)[0] + " …"
            end = _drop_span(tail, tail_cont, drop)
            tail = tail[:drop] + tail[end:]
            tail_cont = tail_cont[:drop] + tail_cont[end:]
        # Blank separator rows in the head pay for those protected tail rows
        # before any content row is dropped: the live 41-row frame has two
        # blanks around the room boxes, enough for both DAYLIGHT curves.
        while len(head) + len(transcript) + len(tail) > max_rows - 1:
            blanks = [i for i, r in enumerate(head) if r == "" and i > 0]
            if not blanks:
                break
            drop = blanks[-1]
            head = head[:drop] + head[drop + 1:]
            head_cont = head_cont[:drop] + head_cont[drop + 1:]

        def _head_core(rows_head, flags):
            """Status rows that outlive phone detail when the pane trims the head.

            The span passes shrink these sections to their first reading, then the
            fallback used to cut the end of head and delete the whole SOUND and
            SIGNAL VALIDITY blocks while keeping earlier phone rows (2026-12-25
            live frame had no LISTENER, MOUTH or signal-validity line at 41 rows).
            Wrapped continuation rows inherit their parent's protection so a
            cut never leaves half a sentence behind.
            """
            core = set()
            for i, r in enumerate(rows_head):
                if r.startswith(("PHONES", "  signal", "  phone bodies",
                                 "SIGNAL VALIDITY", "SOUND, VOICE", "  MOUTH",
                                 "TEXT AROUND US", "  DIGEST", "  no transcript yet",
                                 "  transcript UNKNOWN")):
                    core.add(i)
                # A shrink pass names the rows it cut; the head fallback must not
                # drop that note and leave the section reading as whole (live
                # 2027-01-01: SIGNAL VALIDITY lost its two forecast lines and the
                # "2 more signal-validity line(s) cut to fit the pane" note).
                if r.startswith("  ... ") and "cut to fit the pane" in r:
                    core.add(i)
                if r.startswith("SIGNAL VALIDITY") and i + 1 < len(rows_head):
                    core.add(i + 1)
                if r.startswith("  LISTENER"):
                    core.add(i)
                    j = i + 1
                    while j < len(rows_head) and rows_head[j].startswith("    "):
                        core.add(j)
                        j += 1
            for i in range(1, len(rows_head)):
                if flags[i] and (i - 1) in core:
                    core.add(i)
            return core

        while len(head) + len(transcript) + len(tail) > max_rows - 1 and len(head) > 1:
            core = _head_core(head, head_cont)
            drop = next((i for i in range(len(head) - 1, 0, -1) if i not in core), None)
            if drop is None:
                drop = len(head) - 1
                if head_cont[drop]:
                    # all rows are core: truncate the last wrapped line visibly
                    parent = drop
                    while parent > 0 and head_cont[parent]:
                        parent -= 1
                    first = head[parent]
                    head[parent] = (first[:MAX_COLS - 2].rsplit(" ", 1)[0] + " …"
                                    if len(first) + 2 > MAX_COLS else first + " …")
                    end = drop + 1
                else:
                    end = _drop_span(head, head_cont, drop)
                head = head[:drop] + head[end:]
                head_cont = head_cont[:drop] + head_cont[end:]
                continue
            if head_cont[drop]:
                # drop the whole wrapped line when its continuation is chosen
                parent = drop - 1
                while parent > 0 and head_cont[parent]:
                    parent -= 1
                drop = parent
            end = _drop_span(head, head_cont, drop)
            head = head[:drop] + head[end:]
            head_cont = head_cont[:drop] + head_cont[end:]
        if len(head) + len(transcript) + 1 + len(tail) <= max_rows:
            kept = head + transcript + tail
            cut = sum(1 for r in rows if r.strip()) - sum(1 for r in kept if r.strip())
            note = ("  ... %d more lines cut to fit the pane (middle sections above/below; "
                    "DAYLIGHT and the closing lines are below)" % cut)[:MAX_COLS]
            return head + transcript + [note] + tail
        return (head + transcript + tail)[:max_rows]
    tail_n = min(12, max(1, max_rows - 2))
    head_n = max(1, max_rows - 1 - tail_n)
    cut = sum(1 for r in rows[head_n:len(rows) - tail_n] if r.strip())
    note = ("  ... %d more lines cut to fit the pane (middle sections above/below; "
            "DAYLIGHT and the closing lines are below)" % cut)[:MAX_COLS]
    return rows[:head_n] + [note] + rows[-tail_n:]


def motion_hint_line(now):
    """The latest retained camera motion with its age; None when no room shows motion.

    dist is the change between the last two usable ok frames. A camera unreachable for
    hours keeps its last pair, so naming the room without the age read as fresh motion
    (live 2026-12-26 01:41Z: bedroom unreachable >= 12 h, pane said "most recent motion
    in the bedroom camera (index 63.9)"). The age is that of the newest usable frame.
    """
    best = None
    for room, cam in CAMERAS.items():
        dist = cam.get("dist") or []
        if not dist:
            continue
        d = dist[-1]
        if best is None or d > best[1]:
            best = (room, d, _last_ok_age(cam, now))
    if best is None or best[1] <= 6:
        return None
    room, d, age = best
    when = f" {_age_text(age)} ago" if age is not None else ""
    return (f"  hint only: most recent motion in the {room} camera{when} (index {d}), "
            "which does not say who")


def draw(max_rows=None):
    if max_rows is None:
        max_rows = _pane_rows()
    cols = min(MAX_COLS, shutil.get_terminal_size((120, 40)).columns)
    half = max(34, min(46, (cols - 4) // 2))
    out = [f"MISHE SENSES  {time.strftime('%H:%M:%S', time.gmtime())}Z   household brief boundaries: "
           "derived numbers only, frames deleted, UNKNOWN when unvalidated", ""]
    boxes = [room_box(name + " (" + cam["source"] + ")", cam, half) for name, cam in CAMERAS.items()]
    if not boxes:
        out.append("  no rooms configured: write " + str(ROOMS_FILE))
    while boxes:
        pair, boxes = boxes[:2], boxes[2:]
        out += side_by_side(pair[0], pair[1]) if len(pair) == 2 else pair[0]
    out.append("")
    ph = phones()
    phone_rows = _read_phone_rows()
    out.append("PHONES")
    out += phones_signal_lines()
    out.append(phone_body_coverage_line(time.time(), rows=phone_rows))
    note3 = note3_battery()
    if note3 is None:
        latest = note3_sampler_latest()
        if latest is None:
            out.append("  note3    UNKNOWN (no sampler row)")
        else:
            row, age = latest
            reason = str(row.get("reason") or row.get("status") or "no battery in row")
            out.append(f"  note3    UNKNOWN (sampler row {age:.0f}s old: {reason})")
    else:
        bat, age = note3
        if age > 300:
            out.append(f"  note3    UNKNOWN (sampler row {age:.0f}s old)")
        else:
            out.append(f"  note3    battery={bat.get('level_pct')}%  "
                       f"charging={'yes' if (bat.get('usb_powered') or bat.get('ac_powered')) else 'no'}  "
                       f"(sampler row {age:.0f}s old)")
    redmi = redmi10_battery()
    if redmi is None:
        out.append("  redmi10  UNKNOWN (no current or last-known battery)")
    else:
        bat, epoch, current = redmi
        age = time.time() - epoch
        level = bat.get("level")
        pct = f"{level * 100:.0f}%" if isinstance(level, (int, float)) else "?"
        charging = "yes" if bat.get("charging") else "no"
        if current:
            fresh = redmi10_reading_freshness()
            if fresh is not None:
                row_age, snapshot_age = fresh
                if snapshot_age >= 120:
                    out.append(f"  redmi10  battery={pct}  charging={charging}  "
                               f"(phone row {row_age:.0f}s old at reading; reading {snapshot_age/60:.0f} min old — "
                               f"live row may be fresher)")
                else:
                    out.append(f"  redmi10  battery={pct}  charging={charging}  (row {row_age:.0f}s old)")
            else:
                out.append(f"  redmi10  battery={pct}  charging={charging}  (row {age:.0f}s old)")
        else:
            out.append(f"  redmi10  last known battery={pct}  charging={charging}  "
                       f"({age/3600:.1f}h ago, no current row; history only, not current)")
    accel = redmi10_acceleration_status(time.time())
    if "error" in accel:
        out.append(f"  redmi10  acceleration UNKNOWN ({accel['error']})")
    elif "acceleration_unavailable_reason" in accel or accel.get("state") == "stale":
        line = redmi10_acceleration_line(accel)
        if line is None:
            if accel.get("motion_count") == 0:
                out.append("  redmi10  acceleration UNKNOWN (no acceleration values)")
            else:
                out.append(f"  redmi10  acceleration present (motion={accel.get('motion_ratio', 0):.1%})")
        else:
            out.append(line)
    else:
        out.append("  redmi10  acceleration UNKNOWN (no dense baseline)")

    out.append(redmi10_clock_line(time.time(), rows=phone_rows))
    stability = redmi10_stability(time.time(), rows=phone_rows)
    if stability is None:
        out.append("  redmi10  history: UNKNOWN (no collector rows in 7d window)")
    else:
        drops, fresh, total = stability
        out.append(f"  redmi10  history: {drops} drop onsets in 7d, "
                   f"fresh in {100 * fresh // total}% of {total} samples")
    silence = redmi10_silence_line(time.time(), rows=phone_rows)
    if silence is not None:
        out.append(silence)
    out += redmi10_daily_lines(time.time(), rows=phone_rows)
    out.append("  position of phones: only as the household states it")
    out.append("")
    out.append("SIGNAL VALIDITY (one verdict is a reading, not a stable state)")
    validity = signal_stability("budget-claude", time.time())
    if validity is None:
        out.append("  budget-claude UNKNOWN (no verdict history in 7d window)")
    else:
        flips, green, total = validity
        out.append(f"  budget-claude: {flips} verdict flips in 7d, "
                   f"GREEN in {100 * green // total}% of {total} verdicts")
    now = time.time()
    out.append(budget_forecast_line(now) or
               "  budget-claude 7d forecast: UNKNOWN (" +
               budget_forecast_unknown_reason(now) + ")")
    out.append(budget_forecast_line(now, "codex-a", "codex") or
               "  budget-codex 7d forecast: UNKNOWN (" +
               budget_forecast_unknown_reason(now, "codex-a") + ")")
    out.append("")
    out.append("")
    out.append("SOUND, VOICE, SENSOR FEEDS")
    now = time.time()
    out += sound_lines(now)
    out.append(mouth_line(now))
    out += voice_lines()
    out += note3_lines(now)
    out.append("TEXT AROUND US (host screen only; read-only tail of today's private transcript)")
    # Budget the transcript from what remains: everything already drawn plus the
    # fixed tail below it (blank, DAYLIGHT header, daylight/rhythm rows, blank,
    # WHERE IS ILYA, MAP EVIDENCE, optional hint, PATTERNS). Estimate the tail
    # from the actual daylight/rhythm lines so a long RHYTHM cannot starve it.
    _tail_preview = daylight_lines(now) + rhythm_lines(now)
    _tail_n = 2 + len(_tail_preview) + 4
    _transcript_budget = max(6, max_rows - len(out) - _tail_n)
    out += text_around_us_lines(now, cols, max_rows=_transcript_budget)
    out.append("")
    out.append("DAYLIGHT, RHYTHM (camera source; all retained days; not validated)")
    out += daylight_lines(now)
    out += rhythm_lines(now)
    out.append("")
    out.append(where_is_ilya_line(time.time()))
    priors = map_priors_line(time.time())
    if priors:
        out.append("  " + priors)
    out.append(map_evidence_line(time.time()) or
               "  MAP EVIDENCE: UNKNOWN (no fresh RSSI fingerprint or map state)")
    pat = patterns_line(time.time()) or "PATTERNS: UNKNOWN (no pattern scores file)"
    hint = motion_hint_line(now)
    if hint:
        out.append(hint)
    out.append(pat + "  " + bruno_line(now))
    return "\n".join(_fit_lines(out, max_rows)) + "\n"


def main():
    global STAMP, VERSION, VERSION_AT
    if "--once" in sys.argv:
        for room, cam in CAMERAS.items():
            try:
                refresh(room, cam)
            except Exception as exc:
                cam["reading"] = {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"[:120]}
        sys.stdout.write(draw())
        sys.stdout.flush()
        return
    report_window_state()
    while True:
        STAMP = maybe_reexec(STAMP)
        if time.time() - VERSION_AT > 60:
            VERSION, VERSION_AT = code_version(), time.time()
        for room, cam in CAMERAS.items():
            try:
                refresh(room, cam)
            except Exception as exc:
                cam["reading"] = {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"[:120]}
        text = draw()
        refused = refused_line()
        if refused:
            text = refused + "\n" + text
        sys.stdout.write("\x1b[2J\x1b[H" + text)
        sys.stdout.flush()
        time.sleep(DRAW_EVERY)


if __name__ == "__main__":
    main()

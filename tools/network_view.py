#!/usr/bin/env python3
"""Live window: how the home network and connection are doing, in plain words.

Reads the rows the `network-probe` duty appends to SITE/network/probe.jsonl and, read-only,
a few facts from the router over ssh (never writes there).  Anything not measured, or too old,
is shown as UNKNOWN.  The network mind improves this file.
"""
import ast
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import hashlib
import json
import os
import re
import select
import shutil
import statistics
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import network_boundary as nb
import network_router  # client_id(), so a live client can be named from the recorded read

SITE = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf")
PROBE = SITE / "network" / "probe.jsonl"
SPARK = "▁▂▃▄▅▆▇█"
STALE_S = 300
ROUTER_EVERY_S = 60
SLOW_WEB_MS = 1500
SPIKE_WEB_MS = 1000  # a single probe over this is a spike worth counting beside the median
SLOW_DNS_MS = 500
DNS_SLOW_RATIO = 1.5   # the newest lookup this many times the earlier median is named as slow
DNS_BASELINE_MIN = 60  # earlier answered lookups needed before "usual" means anything
DNS_RECENT_EXCLUDE = 5 # newest lookups left out of the baseline so a slowdown cannot set its own usual
SPEED_USUAL_RATIO = 1.10    # within 10% of the earlier nights' median counts as "about usual"
SPEED_BASELINE_NIGHTS = 14  # measured nights the SPEED and UPLOAD lines compare against

# "Was it worse than usual?" — a day baseline built only from probe rows already loaded for the window.
USUAL_MIN_SAMPLES = 120    # minimum web samples for a meaningful baseline
USUAL_RECENT = 10          # "now" is the median of the last ten web samples
USUAL_EXCLUDE = 60         # keep recent samples out of the baseline so a spike cannot inflate it
USUAL_BUCKETS = 40         # width of the trend sparkline
PHASE_HISTORY_ROWS = 10000 # about 25 days at the current probe cadence; bounded history for handshake context
HOST_SLOW_MIN_SAMPLES = 20  # busy-host samples needed before "slow pages here" is more than a guess
HOST_SLOW_RATIO = 2.0       # a busy-host median this many times the calm-host median is a real rise
HOST_SLOW_COLD_MIN = 60     # calm-host samples the comparison needs; fewer and it says it cannot tell
HOST_BUSY_MIN = 50         # CPU wait from which the host counts as busy for that comparison
_router = {"at": 0.0, "text": None, "read_at": 0.0}
_wifi = {"at": 0.0, "text": None, "weak": False, "held": False}
_transfer = {"at": 0.0, "text": None, "read_at": 0.0, "failed_at": None, "pairs": []}
TRANSFER_EVERY_S = 1800  # one bounded pair per half hour: two 10 MB downloads, never a loop
TRANSFER_MAX_AGE_S = 3600  # a reading older than this is named with its age, never as "now"
TRANSFER_DOWN_EVERY_S = 180  # during a DOWN verdict a fresh pair is forced at most this often, not every redraw
TRANSFER_BYTES = 10_000_000  # 10 MB: a 1 MB sample is dominated by the tunnel's ~1 s setup (2026-12-20 sweep)
TRANSFER_COLLAPSE_RATIO = 10  # the tunnel this many times slower than direct is a collapse; healthy 10 MB pairs run 2.4-8x
TRANSFER_SAMPLES = 6  # measured pairs kept for the median: one noisy pair moves it at most one rank
TRANSFER_COLLAPSE_PAIRS = 3  # fewer pairs than this: the marker needs a run, not one sample
TRANSFER_FUTURE_SKEW_S = 60  # a saved read time further ahead than this is untrusted, not "fresh"
_transfer_down = {"at": 0.0, "text": None, "read_at": 0.0, "failed_at": None, "tunnel": None, "direct": None, "clause": None, "pairs": []}
# The run of transfer pairs survives a re-exec onto a new pin or a release restart: kept only in
# the process, every restart reset it and COLLAPSE (three pairs) almost never showed even when the
# tunnel was steadily slow. The file is the run, oldest first, so the marker is the same verdict
# across restarts and the pair spread can be read back.
TRANSFER_RUN_FILE = SITE / "network" / "transfer-run.json"
WEAK_WIFI_DBM = -75
WEAK_WIFI_NAMES = 3      # at most this many weak devices are named on the WI-FI line
REPO = Path(__file__).resolve().parent.parent
OWN_FILES = (Path(__file__).resolve(), Path(__file__).resolve().parent / "network_boundary.py")
OWN_GIT_PATHS = ("tools/network_view.py", "tools/network_boundary.py")
WINDOW_STATE = SITE / "network" / "window.json"
STARTED = time.time()
COPY_CHECK_TIMEOUT_S = 20   # a new copy that hangs at import must not freeze the redraw for long
LIVENESS_S = 1.0            # how long a launched copy must stay up before it may replace the pane
FIRST_FRAME_S = 5.0         # how long the launched copy may take to draw its first frame
EXIT_SETTLE_S = 0.5         # a copy that closed its stdout may still be exiting; do not call that a spin
REFUSED_CHARS = 120         # the reason a newer copy was not run, one line in the window
REFUSED = None              # (reason, when): the file changed but the new copy would not start


SITE_PATH = Path(SITE).expanduser().resolve()


def pin_dir():
    """The release `runtime/current` names under the site, or None when unreadable."""
    try:
        pin = (SITE_PATH / "runtime" / "current").resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return pin if pin.is_dir() else None


def loaded_release_root():
    """The site release this process was loaded from, or None for a checkout run."""
    releases = (SITE_PATH / "releases").resolve()
    try:
        rel = Path(__file__).resolve().relative_to(releases)
    except ValueError:
        return None
    parts = rel.parts
    if len(parts) >= 3 and parts[1] == "tools":
        return releases / parts[0]
    return None


def reload_files():
    """The files this copy must stay current with: the pin for a release copy, its own for a checkout.

    The tmux restore starts every pane from SITE/runtime/current (tools/tmux_restore.py), so a pane
    that watched only its own path would keep the release it started in for as long as it lives.
    A checkout run follows its own files, so a manual run is never silently moved onto the pin, and
    a release copy whose pin is unreadable stays on its own files until the pin resolves.
    Returns (view file, boundary file)."""
    pin = pin_dir() if loaded_release_root() is not None else None
    if pin is not None:
        return (pin / "tools" / "network_view.py", pin / "tools" / "network_boundary.py")
    return OWN_FILES


def own_stamp():
    """Identity of the files `reload_files` watches; a change means the running copy is stale.

    The watched paths are part of the identity: a pin move onto a release whose copies are
    byte-identical (same mtimes) must still read as a change, or the pane never learns it loaded
    from a superseded release.  A file edited in place changes its mtime, so an edit and a pin
    move both differ."""
    files = reload_files()
    try:
        mtimes = tuple(p.stat().st_mtime_ns for p in files)
    except OSError:
        return None
    return (tuple(str(p) for p in files), mtimes)


def code_fingerprint(paths=None):
    """Digest of this view's code (the files `reload_files` names by default) as it is on disk."""
    digest = hashlib.sha256()
    for p in (paths or reload_files()):
        digest.update(Path(p).read_bytes())
    return digest.hexdigest()


def code_version():
    """(short sha, commit time) of the last commit touching this view's own files; UNKNOWN when git cannot say."""
    try:
        r = subprocess.run(["git", "-C", str(REPO), "log", "-1", "--format=%h %ct", "--", *OWN_GIT_PATHS],
                           capture_output=True, text=True, timeout=10)
        sha, ct = nb.decode_git_version(r.stdout)
        dirty = subprocess.run(["git", "-C", str(REPO), "diff", "--quiet", "HEAD", "--", *OWN_GIT_PATHS],
                               capture_output=True, timeout=10).returncode != 0
        return (sha + " + uncommitted edits" if dirty else sha), ct
    except (OSError, ValueError, subprocess.SubprocessError):
        return "UNKNOWN", None


VERSION = code_version()
VERSION_AT = time.time()
STAMP = own_stamp()
# The digest of the code this process really imported, taken once and never recomputed.  An edit the
# reload gate refuses leaves the old copy running (REFUSED) while the disk holds bytes this process is
# not running; re-reading the files in report_window_state() would then record the refused file's own
# digest, and the window check would compare it with that same file and call a stale pane current.
# It is always this copy's own files: a release pane that has not re-exec'd onto a newer pin runs the
# release's bytes, and recording the pin's digest instead would call that stale pane current.
LOADED_FINGERPRINT = code_fingerprint(OWN_FILES)


def report_window_state_if_live():
    """Only a pane with a terminal may claim the live window identity."""
    if sys.stdout.isatty():
        report_window_state()


def report_window_state():
    """Record when this copy of the view started and which code it runs; the window duty reads it."""
    try:
        WINDOW_STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = WINDOW_STATE.with_name("window.json.tmp")
        # "started" is the kernel start time of this pid: an os.execv reload keeps it, so the window check
        # still matches the live process.  "loaded" is when this copy of the code was imported, which is
        # what a reader needs to age a fingerprint mismatch; the fingerprint is that imported code.
        tmp.write_text(json.dumps({"pid": os.getpid(), "started": nb.process_start(os.getpid()),
                                   "loaded": STARTED, "code": VERSION[0],
                                   # "root" is the tree the running copy came from: a site release or the
                                   # checkout. The window check compares the fingerprint with that tree's
                                   # files, so a pane that follows the pin is judged on the pin.
                                   "root": str(Path(__file__).resolve().parent.parent),
                                   "fingerprint": LOADED_FINGERPRINT}))
        tmp.replace(WINDOW_STATE)
    except OSError:
        pass


def copy_starts(path=None):
    """Whether the copy of this view on disk can be imported, not merely compiled.

    A file can compile and still die while its top level runs: a name used before it is defined, a
    call that raises, a missing import.  Re-execing into such a copy kills the whole outer window,
    and only the five-minute check notices.  Run the new copy with its main block disabled in a
    short subprocess and keep the running copy when that fails.  Returns (ok, reason)."""
    path = Path(path or reload_files()[0])
    probe = "import runpy, sys; runpy.run_path(sys.argv[1], run_name='reload-check')"
    try:
        r = subprocess.run([sys.executable, "-c", probe, str(path)],
                           capture_output=True, text=True, timeout=COPY_CHECK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return False, f"did not finish importing within {COPY_CHECK_TIMEOUT_S} s"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if r.returncode == 0:
        return True, ""
    lines = [line for line in (r.stderr or "").splitlines() if line.strip()]
    return False, " ".join((lines[-1] if lines else f"exit {r.returncode}").split())


def first_frame_status(proc):
    """What the launched copy drew first: ('ok', ''), ('error', '<WINDOW ERROR line>') or ('none', '').

    The healthy frame's header carries "UNKNOWN if not measured"; the error frame from
    render_frame() carries "the window cannot draw" and a WINDOW ERROR line. Accepting any
    "MISHE NETWORK" bytes approved a copy that drew only the error frame (2026-12-13 01:00Z:
    a mid-edit copy replaced the pane for a minute), so the two are told apart here, by the
    bytes actually drawn, within FIRST_FRAME_S.

    A copy that exits is not judged by poll() alone: a fast copy can be reaped after writing
    its frame but before the parent reads the pipe, and a poll-first check then called that
    frame "none" (the one-frame test's race, seen in CI runs 49049833672..49050224203). The
    pipe is drained first and the exit only ends the wait once it is empty.
    """
    deadline = time.time() + FIRST_FRAME_S
    buf = b""
    while True:
        if b"WINDOW ERROR" in buf:
            line = next((ln.decode(errors="replace").strip() for ln in buf.splitlines()
                         if b"WINDOW ERROR" in ln), "WINDOW ERROR")
            return "error", line
        if b"UNKNOWN if not measured" in buf:
            return "ok", ""
        exited = proc.poll() is not None
        left = deadline - time.time()
        if left <= 0 or (exited and _stdout_at_end(proc)):
            return "none", ""
        ready, _, _ = select.select([proc.stdout], [], [], 0 if exited else min(0.05, left))
        if not ready:
            continue
        chunk = os.read(proc.stdout.fileno(), 4096)
        if not chunk:
            return "none", ""
        buf += chunk


def _stdout_at_end(proc):
    """Whether the exited copy's stdout holds nothing more to read."""
    try:
        ready, _, _ = select.select([proc.stdout], [], [], 0)
        return not ready
    except (OSError, ValueError):
        return True


def first_frame_seen(proc):
    """Whether the launched copy has drawn a healthy window header within FIRST_FRAME_S.

    Liveness alone cannot tell a view from a truncated loop that spins without drawing: both stay
    up.  The frame line is what a reader sees, so the copy must draw a real frame before it may
    replace the pane; a WINDOW ERROR frame is not a frame (see first_frame_status).
    """
    return first_frame_status(proc)[0] == "ok"


def last_stderr_line(proc):
    """The copy's own last error line, so a refusal says what failed rather than only its shape."""
    lines = [line.strip() for line in proc.stderr.read().decode("utf-8", "replace").splitlines()
             if line.strip()]
    return lines[-1] if lines else ""


def copy_survives(path=None):
    """Whether the copy, launched as the window launches it, draws a frame and keeps drawing.

    The main-block check above cannot see a save cut *inside* the guard after a complete statement:
    that copy still has the guard, imports cleanly, prints its frame and exits, so the re-exec would
    leave no window (2026-11-18, the same class).  The copy is started the way os.execv starts it —
    no arguments, so it enters its redraw loop — with a throwaway site home so the probe's window
    state cannot overwrite the live pane's.  It must write its first frame and still be running
    LIVENESS_S later; one frame then an exit, a silent spin, or no frame at all keeps the old pane.
    Returns (ok, reason)."""
    path = Path(path or reload_files()[0])
    with tempfile.TemporaryDirectory(prefix="mishe-reload-check-") as home:
        env = dict(os.environ, MISHE_TAUFTAUF_HOME=home)
        env.pop("MISHE_SEED_HOME", None)  # the site home comes from one variable, not a stale other one
        try:
            proc = subprocess.Popen([sys.executable, str(path)], cwd=str(path.parent),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"{type(exc).__name__}: {exc}"
        try:
            status, detail = first_frame_status(proc)
            if status == "error":
                return False, f"the copy draws an error frame instead of a window: {detail}"
            if status != "ok":
                # A copy that closed its stdout but has not been reaped yet looks alive for a
                # moment; settle that brief exit before calling it a silent spin.
                try:
                    proc.wait(timeout=EXIT_SETTLE_S)
                except subprocess.TimeoutExpired:
                    return False, f"the copy spins without drawing a frame within {FIRST_FRAME_S:g} s"
                reason = "the copy exits at once when it is run instead of drawing"
                tail = last_stderr_line(proc)
                return False, f"{reason}: {tail}" if tail else f"{reason} (exit {proc.returncode})"
            try:
                proc.wait(timeout=LIVENESS_S)
            except subprocess.TimeoutExpired:
                return True, ""
            reason = "the copy draws one frame and exits"
            tail = last_stderr_line(proc)
            return False, f"{reason}: {tail}" if tail else f"{reason} (exit {proc.returncode})"
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate()


def main_block_present(tree):
    """Whether the module still ends in an `if __name__ == "__main__":` guard with a body.

    A save cut at any line before that guard (or an emptied file) compiles and imports as a plain
    module, so the import probe alone would let it replace the window with a copy that exits at
    once.  The guard is what the re-exec runs."""
    for node in tree.body:
        if not isinstance(node, ast.If) or not node.body:
            continue
        names = {n.id for n in ast.walk(node.test) if isinstance(n, ast.Name)}
        values = {n.value for n in ast.walk(node.test) if isinstance(n, ast.Constant)}
        if "__name__" in names and "__main__" in values:
            return True
    return False


def maybe_reexec(stamp):
    """Re-run the current copy in place when its files changed on disk and the new copy starts.

    "Current" is the pin for a release-loaded pane, the view's own files for a checkout run (see
    `reload_files`).  A copy that does not compile, does not start, or has lost its main block is
    left running, the reason is shown in the window (REFUSED) and the check is retried on the next
    redraw.  The exec chdirs to the copy's root first, so the pane's cwd names the code it runs.
    Returns the stamp to compare against next time."""
    global REFUSED
    now = own_stamp()
    if now is None or stamp is None or now == stamp:
        REFUSED = None
        return stamp
    main_file = reload_files()[0]
    try:
        tree = compile(main_file.read_text(), str(main_file), "exec", ast.PyCF_ONLY_AST)
    except (OSError, SyntaxError, ValueError) as exc:
        REFUSED = (f"{type(exc).__name__}: {exc}", time.time())
        return stamp
    ok, why = copy_starts(main_file)
    if not ok:
        REFUSED = (why, time.time())
        return stamp
    if not main_block_present(tree):
        REFUSED = ("the file stops before its main block, so the copy would exit instead of drawing", time.time())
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
    os.execv(sys.executable, [sys.executable, str(main_file), *sys.argv[1:]])


def refused_line():
    """One line for the window when the copy on disk would not start; '' when it started (or none new)."""
    if not REFUSED:
        return ""
    text = " ".join(str(REFUSED[0]).split())
    if len(text) > REFUSED_CHARS:
        text = text[:REFUSED_CHARS - 1] + "…"
    return f"  EDIT REFUSED   the file on disk does not start ({text}); still running the copy above"


def rows(limit=1440):
    try:
        return nb.decode_rows(PROBE.read_text(), limit)
    except OSError:
        return []


def nb_speed_rows():
    import network_speed
    return network_speed.read_rows(SITE / "network" / network_speed.LOG_NAME)


def nb_speed_up_rows():
    import network_speed
    return network_speed.read_rows(SITE / "network" / network_speed.UP_LOG_NAME)


def age(row):
    return nb.row_age_seconds(row)


def probe_sample_age(data):
    """Age of the probe row shared by the latency, web and DNS readings."""
    a = age(data[-1]) if data else None
    if a is None:
        return "sample age UNKNOWN"
    stale = ", STALE" if a > STALE_S else ""
    return f"sample {a:.0f} s old{stale}"


def spark(values, width=40):
    values = [v for v in values if v is not None][-width:]
    if not values:
        return "(no data)"
    hi = max(values) or 1
    return "".join(SPARK[min(7, int(v / hi * 7.999))] for v in values)


def web_ms(row, name):
    """Total time of one secure web check in this row, or None when it did not load (or was not measured)."""
    check = ((row or {}).get("internet") or {}).get(name)
    return check.get("total_ms") if isinstance(check, dict) and check.get("ok") else None


def verdict(row, a):
    if row is None or a is None or a > STALE_S:
        return "UNKNOWN (no fresh probe)"
    if "internet" not in row:
        return "UNKNOWN (probe is from before the secure web check)"
    gw = row.get("gateway")
    if gw is None or gw["loss_pct"] >= 50:
        return "DOWN inside the home (router/LAN not answering)"
    if not any(web_ms(row, n) is not None for n in row["internet"]):
        return "DOWN: router answers, but no secure website does"
    if gw["loss_pct"] > 0:
        return "DEGRADED: loss to the router"
    best = min(v for v in (web_ms(row, n) for n in row["internet"]) if v is not None)
    if best > SLOW_WEB_MS or (row.get("dns_ms") or 0) > SLOW_DNS_MS:
        return "DEGRADED: slow " + ("DNS" if (row.get("dns_ms") or 0) > SLOW_DNS_MS else "web pages")
    return "OK"


def outage_episodes(data):
    """(start, end) of each run of DOWN probes, oldest first; end is None while still down.

    A probe row without the secure-web section (from before that check) is skipped, not counted as calm.
    """
    episodes, open_start = [], None
    for r in data:
        if "internet" not in r or not r.get("at"):
            continue
        down = nb.is_down(verdict(r, 0))
        if down and open_start is None:
            open_start = r["at"]
        elif not down and open_start is not None:
            episodes.append((open_start, r["at"]))
            open_start = None
    if open_start is not None:
        episodes.append((open_start, None))
    return episodes


MIN_OUTAGE_S = 180  # a DOWN run shorter than one probe interval is a single flaky probe, not an outage


def outage_note(episodes, last_at=None):
    """One short clause for the outage list's span line: how long the DOWN runs were altogether.

    `5 DOWN runs totalling 1.2 h` before the span, so a reader sees the week's total damage at a
    glance; '' when no episode reached MIN_OUTAGE_S (single flaky probes are not outages).
    Short runs still listed in the pane are named apart (`plus 1 short DOWN flake (2 min, not
    counted)`) so the note never says `1 DOWN run` beside two DOWN lines. A run still going at
    the last probe is counted to that probe and marked `so far`, never dropped from the total.
    """
    spans, short = [], []
    still_down = False
    last_epoch = nb.utc_epoch(last_at) if last_at else None
    for start, end in episodes:
        a = nb.utc_epoch(start)
        b = nb.utc_epoch(end) if end is not None else last_epoch
        if a is None or b is None or b <= a:
            continue
        if b - a >= MIN_OUTAGE_S:
            spans.append(b - a)
            still_down = still_down or end is None
        else:
            short.append(b - a)
    parts = []
    if spans:
        label = f"{len(spans)} DOWN run{'s' if len(spans) != 1 else ''}"
        if still_down:
            label += " so far"
        parts.append(f"{label} totalling {covered(sum(spans))}")
    if short:
        n = len(short)
        parts.append(f"{n} short DOWN flake{'s' if n != 1 else ''} "
                     f"({covered(sum(short))}, not counted)")
    if not parts:
        return ""
    return " plus ".join(parts) + "; "


def at_short(at):
    """`11-14 16:54Z`: month, day and time in UTC, so a row days old is not read as hours old."""
    text = str(at or "")
    if len(text) >= 16 and text[4] == "-" and text[10] == "T":
        return f"{text[5:10]} {text[11:16]}Z"
    return text


def covered(seconds):
    """A span in the unit a reader would use for it: `45 min`, `9.1 h`, `3.4 days`."""
    if seconds < 3600:
        return f"{seconds / 60:.0f} min"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.1f} days"


ROUTER_POLL_S = 300  # the router producer runs every 5 min: a reboot shows in the first read after it
PROBE_GRACE_S = 240  # one probe interval: a DOWN probe this soon after the router's return is still the boot's tail
REBOOT_UNEXPLAINED_S = 600  # DOWN probes this long after the router was back are not explained by the reboot


def router_reboots(rows_=None):
    """(reboot time, router-back time) epochs, oldest first, from the router's recorded uptime.

    A read whose uptime is lower than the previous good read's means the router rebooted between
    the two (the same reset the counter windows handle). The reads are 5 minutes apart, so the
    reboot is stamped at the later read's time and the router's return at `later - uptime`: the
    2026-12-12 reboot read 299 s uptime at 14:28:54Z, so the router was back about 14:23:55Z.
    """
    rows_ = router_rows() if rows_ is None else rows_
    out, prev = [], None
    for r in rows_:
        uptime = r.get("uptime_s")
        if not r.get("ok") or not isinstance(uptime, (int, float)):
            continue
        if prev is not None and uptime < prev:
            out.append((r["ts"], r["ts"] - uptime))
        prev = uptime
    return out


def router_boot_logs(rows_=None):
    """Reboot-read timestamp -> 'saved' or 'failed', from the boot_log fields of the router rows.

    The router producer writes `boot_log` when it saved the boot evidence at a restart and
    `boot_log_error` when that read failed; no field means the read did not try or predates it.
    """
    rows_ = router_rows() if rows_ is None else rows_
    out, prev = {}, None
    for r in rows_:
        uptime = r.get("uptime_s")
        if not r.get("ok") or not isinstance(uptime, (int, float)):
            continue
        if prev is not None and uptime < prev:
            if r.get("boot_log"):
                out[r["ts"]] = "saved"
            elif r.get("boot_log_error"):
                out[r["ts"]] = "failed"
        prev = uptime
    return out


def _reboot_stamp(reboot):
    """`(epoch, back)` for one reboot entry: a bare epoch (older callers) or a (reboot, back) pair."""
    if isinstance(reboot, (tuple, list)):
        return reboot[0], reboot[1]
    return reboot, reboot


def outage_lines(data, paused=None, reboots=None, singbox=None, boot_logs=None):
    """The outage list for the window: when the home internet was DOWN in the probes we hold.

    `paused(a, b)` names a containment pause that explains a silence (see containment_pause).
    `reboots` are the router restarts (see router_reboots); a reboot inside an episode is named on
    its line, because "the router restarted" is the cause a reader looks for first. When the probes
    stay DOWN well after the router was back, the line says the reboot does not explain all of it,
    so a reader is not left to assume it did (the 2026-12-12 14:26-14:50Z episode: WAN up and a
    DHCP lease at 14:28Z, secure pages timing out until 14:50Z). `singbox(a, b)` names which
    outbound's dials timed out inside an episode, when the log proves one leg dominated.
    """
    seen = [r for r in data if "internet" in r and r.get("at")]
    if not seen:
        return ["  UNKNOWN (no secure-web probes to read outages from)"]
    first, last = seen[0]["at"], seen[-1]["at"]
    begin, finish = nb.utc_epoch(first), nb.utc_epoch(last)
    stretch = (f" in {covered(finish - begin)}"
               if begin is not None and finish is not None and finish >= begin else "")
    span = f"over the last {len(seen)} probes{stretch} ({at_short(first)} to {at_short(last)})"
    episodes = outage_episodes(data)
    gaps = probe_gaps(seen, paused, host_reboots, host_downtime)
    note = outage_note(episodes, last_at=last)
    if not episodes and not gaps:
        return [f"  none {span}"] if not note else [f"  none this span, but {note}{span}"]
    reboots = [pair for pair in (_reboot_stamp(b) for b in (reboots or []) if b) if pair[0]]
    timed = []
    for start, end in episodes:
        a = nb.utc_epoch(start)
        by = nb.utc_epoch(end) if end is not None else nb.utc_epoch(last)
        # A restart explains an episode when it happened inside it; the read that shows it comes
        # up to one poll later than the reboot itself, so the window is widened by that poll.
        inside = [(b, back) for b, back in reboots
                  if a is not None and by is not None and a <= b <= by + ROUTER_POLL_S]
        why = (f"; router restarted at {at_short(time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(inside[0][0])))}"
               if inside else "")
        if inside:
            kept = (boot_logs or {}).get(inside[0][0])
            if kept == "saved":
                why += "; boot log kept for diagnosis"
            elif kept == "failed":
                why += "; boot log could not be kept (why the router restarted stays UNKNOWN)"
        # The router was back at `back`, but probes past it stayed DOWN: name the part the reboot
        # leaves unexplained rather than letting the whole episode read as caused by it.
        back = inside[0][1] if inside else None
        check = (back + REBOOT_UNEXPLAINED_S) if back is not None else None
        if check is not None and by is not None and by > check:
            rest = [t for t in (nb.utc_epoch(r["at"]) for r in seen)
                    if t is not None and check < t < by]
            if rest:
                # dated: the last DOWN probe's own time is the evidence a reader can check against
                # the probe log
                last_down = at_short(time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(max(rest))))
                why += (f"; but a probe was still DOWN at {last_down}, {covered(max(rest) - back)} after"
                        " the router was back, so the reboot does not explain all of it")
        if singbox is not None and a is not None and by is not None:
            # A restart inside the episode explains its own sing-box dial timeouts: sing-box starts
            # with the router and its first dials fail until WAN is back, so those lines say
            # nothing about either leg. Judge the leg only on the part the reboot leaves
            # unexplained (after `check`), or on the whole episode when there was no restart.
            leg_from = max(a, check) if check is not None else a
            if by > leg_from:
                why += singbox(leg_from, by)
        if end is None:
            timed.append((a, f"  DOWN since {at_short(start)}, still down at the last probe{why}"))
        else:
            # always dated: a same-day clock range without the date reads as today's outage
            same_day = at_short(start)[:5] == at_short(end)[:5]
            when = (f"{at_short(start)} to {end[11:16]}Z" if same_day
                    else f"{at_short(start)} to {at_short(end)}")
            mins = (by - a) / 60
            timed.append((a, f"  DOWN {when} ({mins:.0f} min){why}"))
    timed.extend(gaps)
    out = [line for _, line in sorted(timed, key=lambda item: item[0] or 0)]
    return out + [f"  ({note}{span})"]


PROBE_GAP_S = 900  # the probe runs every 3 min; a silence this long is a gap, never a calm stretch

BOOT_CACHE_S = 600  # a boot record changes only at a boot; one `last` read per redraw is waste
BOOT_STAMP = re.compile(r"[A-Z][a-z]{2} [A-Z][a-z]{2} [ 0-9]\d \d\d:\d\d:\d\d \d{4}")


_boots = {"at": None, "stamps": (), "downs": ()}


WTMP_NAME = re.compile(r"wtmp(\.\d+)?$")


def wtmp_files():
    """Existing wtmp files in /var/log, newest first: wtmp and its rotated archives.

    `last` alone reads only the current wtmp. logrotate replaces it at the period
    boundary (here 2027-01-01 00:18Z), so without the rotated archive a shutdown
    that ended weeks ago loses its record and the probe gap it explains reads as
    unexplained UNKNOWN (live 2027-01-01: the 12-27 18:04Z to 12-31 08:06Z gap
    was the host off, recorded only in wtmp.1). A missing or unreadable directory
    returns () and `last` falls back to its default file.
    """
    try:
        names = sorted((n for n in os.listdir("/var/log") if WTMP_NAME.match(n)),
                       key=lambda n: (n != "wtmp", n))
    except OSError:
        return ()
    return tuple(p for p in (os.path.join("/var/log", n) for n in names) if os.path.isfile(p))


def boot_records(now=None):
    """(boot epochs, shutdown (down, up) epochs), oldest first; empty parts when unreadable.

    Read once per BOOT_CACHE_S: a redraw every 10 s must not run `last` every time, and a boot
    record changes only at a boot. A failed read is cached like an empty one and simply yields
    no cause; the next read after the cache expires retries. The shutdown records matter
    because a silence is mostly the time the host was *off*: the boot stamp alone is its end.
    Rotated wtmp archives are read too, so a log rotation does not erase an older shutdown.
    """
    now = time.time() if now is None else now
    if _boots["at"] is not None and now - _boots["at"] < BOOT_CACHE_S:
        return _boots["stamps"], _boots["downs"]
    stamps, downs = [], []
    try:
        cmd = ["last", "-x", "-F"]
        for path in wtmp_files():
            cmd += ["-f", path]
        cmd += ["reboot", "shutdown"]
        run = subprocess.run(cmd, capture_output=True,
                             text=True, errors="replace", timeout=5)
        if run.returncode == 0:
            for line in run.stdout.splitlines():
                # `reboot   system boot  6.8.0-155-generi Sun Dec 13 16:49:59 2026   still running`
                # `shutdown system down  6.8.0-155-generi Sun Dec 13 14:56:03 2026 - Sun Dec 13 16:49:59 2026  (01:53)`
                kind = line.split(" ", 1)[0]
                if kind not in ("reboot", "shutdown"):
                    continue
                found = [m.group(0) for m in BOOT_STAMP.finditer(line)]
                if kind == "reboot" and found:
                    stamps.append(_boot_epoch(found[0]))
                elif kind == "shutdown" and len(found) >= 2:
                    downs.append((_boot_epoch(found[0]), _boot_epoch(found[1])))
    except (OSError, subprocess.SubprocessError):
        pass
    stamps = sorted(set(s for s in stamps if s is not None))
    downs = sorted(set(d for d in downs if None not in d))
    _boots["at"], _boots["stamps"], _boots["downs"] = now, tuple(stamps), tuple(downs)
    return _boots["stamps"], _boots["downs"]


def _boot_epoch(stamp):
    try:
        return time.mktime(time.strptime(stamp, "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def boot_stamps(now=None):
    """Every boot epoch the host's record holds, oldest first; () when the record cannot be read."""
    return boot_records(now)[0]


def host_reboots(a, b):
    """Boot epochs of this host inside [a, b], from the system boot records; () when none.

    wtmp keeps one record per boot, so a silence that spans a shutdown/reboot is answered
    even after the journal of the old boot is rotated away. A read that fails is () like an
    empty range: the gap line then stays a plain UNKNOWN rather than gaining a wrong cause.
    """
    return tuple(stamp for stamp in boot_stamps() if a <= stamp <= b)


def host_downtime(a, b):
    """(down, up) epochs of a shutdown that ended inside [a, b], or None.

    The shutdown record spans the whole time the host was off, so it dates the silence's
    start, which the boot stamp cannot: `down at 14:56Z, back at 16:49Z`.
    """
    for down, up in boot_records()[1]:
        if a <= up <= b:
            return max(down, a), up
    return None


def probe_gaps(seen, paused=None, boots_of=None, downtime_of=None):
    """(epoch, line) for each silence of more than PROBE_GAP_S between two secure-web probe rows.

    Probes that never ran say nothing about the internet, so an outage list that only names DOWN
    runs would read a multi-hour silence as calm. Each gap is named as UNKNOWN instead. When
    `paused(a, b)` returns (start_epoch, end_epoch) of a host containment pause inside the gap, the
    line names that pause: the producers were held back by the guard, not by the router or probe.
    `boots_of(a, b)` returns host boot epochs inside the gap; `downtime_of(a, b)` the (down, up)
    of a shutdown that ended inside it. A host being off is named as the cause beside the pause,
    with its start, so a 2 h silence reads why it was silent and not as an unexplained hole.
    """
    spans = []
    for before, after in zip(seen, seen[1:]):
        try:
            a, b = nb.utc_epoch(before["at"]), nb.utc_epoch(after["at"])
        except ValueError:
            continue
        if a is not None and b is not None and b - a > PROBE_GAP_S:
            spans.append((before, after, a, b))
    # A cold draw asked the journal once per gap, serially (~0.4 s each). The gaps are known
    # before any line is drawn, so look them up concurrently: a bounded pool, and each lookup
    # releases the GIL waiting on its subprocess. A lookup that fails is NOT a verified "no
    # pause" — containment_pause raises PauseCheckFailed and the line says the pause check
    # itself failed, because a dead journal fails every lookup at once and each one counted
    # as "no trip logged" would read fast while being wrong.
    pauses = {}
    failed = set()
    if paused is not None and spans:
        def _lookup(item):
            index, span = item
            try:
                return index, paused(span[2], span[3]), False
            except Exception:  # noqa: BLE001 - one bad lookup must not blank the outage list
                return index, None, True
        with ThreadPoolExecutor(max_workers=min(len(spans), nb.PAUSE_POOL_MAX)) as pool:
            for index, pause, bad in pool.map(_lookup, enumerate(spans)):
                pauses[index] = pause
                if bad:
                    failed.add(index)
    gaps = []
    for index, (before, after, a, b) in enumerate(spans):
        span_txt = f"{at_short(before['at'])} to {at_short(after['at'])} ({(b - a) / 60:.0f} min)"
        pause = pauses.get(index)
        causes = []
        held_for = (pause[1] - pause[0]) if pause else 0
        complete = pause and held_for >= (b - a) - 120
        boots = boots_of(a, b) if boots_of is not None else ()
        off = downtime_of(a, b) if downtime_of is not None else None
        if off and not complete:
            # The shutdown record spans the whole time the host was off; the boot stamp is only
            # its end. It is a cause, not the whole span (the probes were already late before the
            # shutdown), so the line stays UNKNOWN. First, because a reader's eye stops at the
            # pane's cut and the host being off explains more than a short guard pause.
            causes.append(f"host off {hhmm(off[0])}Z to {hhmm(off[1])}Z")
        elif boots and not complete:
            # No shutdown record (an unclean crash): the boot stamp is all the evidence there is.
            # Left out when the pause already accounts for the silence: a trip can itself stop
            # units across a reboot, and two causes for one span would read as two events.
            causes.append(f"host rebooted at {hhmm(boots[0])}Z")
        if pause:
            held = f"host paused by containment trip {hhmm(pause[0])}Z to {hhmm(pause[1])}Z"
            # A pause that explains only part of the silence must not read as the whole cause:
            # 2026-12-13 14:55-16:58Z was 122 min, of which the trip record covers 7.
            if not complete:
                held += f" ({(pause[1] - pause[0]) / 60:.0f} min of {(b - a) / 60:.0f})"
            causes.append(held)
        if causes:
            gaps.append((a, f"  NO PROBES {span_txt}: " + "; ".join(causes) + ", UNKNOWN not calm"))
        elif index in failed:
            gaps.append((a, f"  NO PROBES {span_txt}: UNKNOWN, not calm "
                            "(pause check failed: journal unread, silence unexplained AND unchecked)"))
        else:
            gaps.append((a, f"  NO PROBES {span_txt}: UNKNOWN, not calm"))
    return gaps


def hhmm(epoch):
    return time.strftime("%H:%M", time.gmtime(epoch))


CONTAINMENT_SKIP = "ConditionPathExists=!/var/lib/mishe-containment/tripped"
# Every network producer is skipped by the same containment guard, so a gap in any reading
# (probe, router, wifi, uplink, ...) is explained by the same skip lines.
NETWORK_UNIT_PREFIX = "mishe-producer-network-"
# The transfer pair is the one reading that goes out to the router on every redraw, so a person
# watching the pane was waiting on it. Keep the last measured text and skip the ssh until it is
# due (TRANSFER_EVERY_S, or TRANSFER_DOWN_EVERY_S during DOWN): the age shown is the reading's own,
# so a quiet redraw names how old the number is instead of pretending it was just measured.
TRANSFER_REDRAW_MIN_S = 5  # a redraw inside this window of the last try reuses it, never a loop
_transfer_attempted_at = [0.0]
_pause_cache = {}
_PAUSE_FILE = SITE / "network" / "pause-cache.json"
_pause_disk_loaded = [False]


def _pause_load():
    """Load verdicts a previous copy verified from the journal, once per process.

    Only verdicts stored by a *successful* journal read are ever written (see
    containment_pause), so a verdict loaded here is as trustworthy as a fresh read:
    a containment pause inside a closed [a, b] window is a historical fact, it does
    not expire. A missing or malformed file is simply an empty cache.
    """
    if _pause_disk_loaded[0]:
        return
    _pause_disk_loaded[0] = True
    try:
        data = json.loads(_PAUSE_FILE.read_text())
        for k, v in data.items():
            a_s, b_s = k.split(",")
            _pause_cache[(int(a_s), int(b_s))] = tuple(v) if v else None
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _pause_store():
    """Write the in-memory verdicts back, best-effort. A failed write loses only speed."""
    try:
        _PAUSE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _PAUSE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({f"{a},{b}": list(v) if v else None
                                   for (a, b), v in _pause_cache.items()}))
        tmp.replace(_PAUSE_FILE)
    except OSError:
        pass


class PauseCheckFailed(RuntimeError):
    """The journal did not answer a containment-pause check.

    A failed read is not a verified "no pause": callers must count it as
    unchecked and say so, never as an unexplained silence. The correlated
    case matters — a dead journal fails every lookup at once, and a pane
    that renders fast while counting each failure as "no trip logged" has
    traded a slow alarm for a confident wrong answer.
    """


def containment_pause(a, b):
    """(start, end) epochs of the containment skips of the network producers inside [a, b], or None.

    Read from the journal, where systemd logs each producer skipped by its unmet condition check,
    not from the trip file (the trip file can be gone by the time the gap is drawn). A successful
    read that finds no skip is None — a verified verdict, cached and persisted. A failed or
    timed-out read raises PauseCheckFailed instead: it is never cached, never persisted, and the
    caller surfaces the gap as unchecked rather than explained away.
    """
    key = (int(a), int(b))
    _pause_load()
    if key in _pause_cache:
        return _pause_cache[key]
    found = None
    try:
        since = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(a - 60))
        until = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(b + 60))
        # Containment can produce thousands of skip lines for unrelated producers. Filter in
        # journalctl so a gap lookup returns only the network evidence this line can use.
        relevant = r"mishe-producer-network-[a-z-]+\.service.*ConditionPathExists=!/var/lib/mishe-containment/tripped"
        run = subprocess.run(["nice", "-n", "10", "journalctl", "-t", "systemd", "--grep", relevant,
                              "--since", since, "--until", until, "--no-pager", "-o", "short-iso"],
                             capture_output=True, text=True, errors="replace", timeout=8)
        # journalctl exits 1 when the window holds no matching line (systemd 255 prints
        # "-- No entries --"); that is a verified empty read, not a failed one. Counting it
        # as failed left every device gap without a containment trip worded "not checked",
        # and re-ran the same 1-5 s journal read on every draw (2026-12-15).
        empty = run.returncode == 1 and run.stdout.strip() == "-- No entries --"
        if run.returncode != 0 and not empty:
            raise PauseCheckFailed(f"journalctl rc={run.returncode}")
        for line in run.stdout.splitlines():
            if CONTAINMENT_SKIP not in line or NETWORK_UNIT_PREFIX not in line:
                continue
            stamp = nb.utc_epoch(line[:25].replace("+00:00", "Z")) if len(line) > 25 else None
            if stamp is None or not (a <= stamp <= b):
                continue
            found = (stamp, stamp) if found is None else (found[0], stamp)
    except PauseCheckFailed:
        raise
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise PauseCheckFailed(str(exc)) from exc
    # Only a verdict the journal actually answered reaches here: cache and persist it.
    # A failed read raised above, so it can neither pin UNKNOWN nor be pinned by later copies.
    _pause_cache[key] = found
    _pause_store()
    return found


def router_facts():
    """The live router line with the read's age, or UNKNOWN with its age when the read failed.

    Cached for ROUTER_EVERY_S, including a failed read so a dead SSH path is not retried every
    redraw. The age is computed at call time, so a cached line does not freeze at "0 s ago".
    """
    now = time.time()
    if now - _router["at"] >= ROUTER_EVERY_S:
        _router["at"] = now
        try:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "router",
                                "cut -d' ' -f1 /proc/uptime; cut -d' ' -f1-3 /proc/loadavg; "
                                "ubus call network.interface.wan status | grep -E '\"up\"|\"uptime\"' | tr -d ' \\n'"],
                               capture_output=True, text=True, timeout=12)
            days, load, wan = nb.decode_router(r.stdout)
            loads = load.split()
            if len(loads) not in (3, 5):  # the live read cuts fields 1-3; accept a full loadavg line too
                raise ValueError("malformed loadavg")
            _router["text"] = (f"router up {covered(days * 86400)}, load {' '.join(loads[:3])} (1/5/15 min), "
                               f"WAN {'up' if wan else 'UNKNOWN/down'}")
        except (OSError, ValueError, subprocess.SubprocessError):
            _router["text"] = None
        _router["read_at"] = time.time()
    text = _router["text"]
    age_txt = f"read {time.time() - _router.get('read_at', 0.0):.0f} s ago"
    return f"{text}; {age_txt}" if text else f"UNKNOWN (ssh read failed); {age_txt}"


def client_names():
    """id -> the name the household knows, from the recorded router reads (newest read wins)."""
    names = {}
    for row in reversed(router_rows()):
        for client in row.get("clients") or []:
            cid, name = client.get("id"), client.get("name")
            if cid and name and cid not in names:
                names[cid] = name
    return names


def _wifi_listing(bands, names):
    """Plain Wi-Fi listing from band -> [(client id, dBm)] and the recorded household names."""
    parts, weakest, weakest_band, weakest_name = [], None, None, None
    weak_clients = []
    for band in sorted(set(bands) | set(nb.EXPECTED_BANDS)):
        clients = bands.get(band)
        if clients is None:  # the router has this band, the listing did not show its radio
            parts.append(f"{band} GHz UNKNOWN")
            continue
        parts.append(f"{band} GHz {len(clients)}")
        if clients:
            cid, dbm = min(clients, key=lambda client: client[1])
            if weakest is None or dbm < weakest:
                weakest, weakest_band, weakest_name = dbm, band, names.get(cid)
            for cid, dbm in clients:
                if dbm < WEAK_WIFI_DBM:
                    weak_clients.append((dbm, band, names.get(cid)))
    total = sum(len(v) for v in bands.values())
    weak = bool(weak_clients)
    if weak:
        # "who is weak?" is plural: name every weak device, on its own band instead of hiding
        # the others behind one global minimum. Cap the line so a suddenly crowded band cannot
        # push the readings off the pane.
        weak_clients.sort(key=lambda item: item[0])
        listed = ", ".join(f"{(nm + ' ') if nm else ''}{dbm} dBm on {band} GHz"
                           for dbm, band, nm in weak_clients[:WEAK_WIFI_NAMES])
        if len(weak_clients) > WEAK_WIFI_NAMES:
            listed += f" (+{len(weak_clients) - WEAK_WIFI_NAMES} more)"
        tail = f", weak devices: {listed}"
    else:
        who = f"{weakest_name} " if weakest_name else ""
        tail = f", weakest {who}{weakest} dBm on {weakest_band} GHz" if weakest is not None else ""
    return f"{total} clients ({'; '.join(parts)}){tail}" + ("  WEAK SIGNAL" if weak else ""), weak


def wifi_facts():
    """(text, weak) for the home Wi-Fi from a read-only router listing; (None, False) when it cannot be read.

    The healthy line names only the weakest device. When any device is below WEAK_WIFI_DBM, the line
    names every weak client with its band (capped at WEAK_WIFI_NAMES), so a second weak client on the
    other band is not hidden behind one global minimum. Names come from the recorded router reads.
    Once a cached live listing expires during the router self-limit hold, use the last good recorded
    listing instead of running another iwinfo/assoclist pass; its real age and the hold stay visible.
    """
    now = time.time()
    if now - _wifi["at"] < ROUTER_EVERY_S:
        return _wifi["text"], _wifi["weak"]
    rows_ = router_rows()
    if network_router.backoff_reason(rows_, now):
        good = next((r for r in reversed(rows_) if r.get("ok") and isinstance(r.get("clients"), list)), None)
        _wifi["held"] = True
        if good is None:
            _wifi["text"], _wifi["weak"] = None, False
            return None, False
        bands = {radio.get("band"): [] for radio in good.get("radios") or []
                 if isinstance(radio, dict) and radio.get("band") in nb.EXPECTED_BANDS}
        for client in good["clients"]:
            if not isinstance(client, dict):
                continue
            band, dbm = client.get("band"), client.get("dbm")
            if band in nb.EXPECTED_BANDS and isinstance(dbm, (int, float)):
                bands.setdefault(band, []).append((client.get("id"), dbm))
        _wifi["at"] = good["ts"]
        _wifi["text"], _wifi["weak"] = _wifi_listing(bands, client_names())
        return _wifi["text"], _wifi["weak"]
    _wifi["held"] = False
    _wifi["at"] = now
    _wifi["text"], _wifi["weak"] = None, False
    cmd = ("for d in $(iwinfo | awk '/ESSID: \"/{print $1}'); do "
           "echo \"BAND $(iwinfo $d info | grep -o '[0-9.]* GHz' | head -1 | cut -d' ' -f1)\"; "
           "iwinfo $d assoclist; done")
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "router", cmd],
                           capture_output=True, text=True, timeout=12)
        bands = nb.decode_wifi_ids(r.stdout, network_router.client_id)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, False
    _wifi["text"], _wifi["weak"] = _wifi_listing(bands, client_names())
    return _wifi["text"], _wifi["weak"]


def wifi_line():
    """The WI-FI line: the live listing with its age (it is cached for ROUTER_EVERY_S), or UNKNOWN."""
    text, _weak = wifi_facts()
    if text is None:
        if _wifi["held"]:
            return "UNKNOWN (router busy; no recorded Wi-Fi listing to show)"
        return "UNKNOWN (router Wi-Fi listing could not be read)"
    held = "; live listing held while router is busy" if _wifi["held"] else ""
    return f"{text}{held}; read {time.time() - _wifi['at']:.0f} s ago"


def wifi_pane_rows(text, note, width=172):
    """Lay the WI-FI listing on pane rows; overflow continues on an indented row.

    Splitting on the listing's own commas keeps device names and "2.4 GHz" intact. A single clause
    wider than the first row falls back to a word wrap. The note reserves width on the first row.
    """
    first, indent = "  WI-FI         ", " " * 16
    budget = width - len(note)
    rows, current = [], first
    for clause in text.split(", "):
        piece = clause if current == first else ", " + clause
        if len(current) + len(piece) <= (budget if not rows else width):
            current += piece
        elif current == first:
            wrapped = textwrap.wrap(clause, width=budget - len(first), break_on_hyphens=False)
            rows.append(first + wrapped[0])
            current = indent + " ".join(wrapped[1:])
        else:
            rows.append(current + ",")
            current = indent + clause
    rows.append(current)
    rows[0] += note
    return rows


ROUTER_LOG = SITE / "network" / "router.jsonl"
STALE_ROUTER_S = 15 * 60  # the producer runs every 5 min; three missed runs is stale
# "Is the radio worse than usual?" — the last hour's share of failed transmit attempts against the
# median of the last 24 completed clock hours in the two-day retained reads.  A ratio alone would
# call noise on the quiet 5 GHz band an emergency, so a level must also clear a points-above floor.
WIFI_USUAL_HOURS = 24       # completed hours the usual share is taken from
WIFI_USUAL_MIN_HOURS = 3    # fewer complete hours than this and there is no usual yet
WIFI_WORSE_RATIO = 1.5      # 50% above the usual share ...
WIFI_WORSE_PP = 5.0         # ... and at least five points above it
WIFI_MUCH_RATIO = 2.0       # twice the usual share ...
WIFI_MUCH_PP = 10.0         # ... and at least ten points above it
WIFI_CRC_RATE_RATIO = 1.5   # receive-CRC rejected rate: worse at 1.5x its usual per-second rate
WIFI_CRC_RATE_MUCH = 2.0    # ... and much worse at 2x, no percentage points (a rate, not a share)
WIFI_CRC_RATE_MIN_S = 1.0   # against a usual of zero, at least one frame per second is real
WIFI_BASELINE_RUN_MIN = 4    # a run this long can capture a 24 h median; re-base on the earlier hours


def router_rows():
    """Rows the network-router duty wrote (failed runs included), oldest first."""
    try:
        text = ROUTER_LOG.read_text()
    except OSError:
        return []
    return nb.decode_router_rows(text)


LEASE_MOVE_WINDOW_S = 24 * 3600  # a device that changed address within a day says so in the window


def _lease_host_matches(host, name):
    """Whether a DHCP lease hostname is this device: the full label, or its first word (iOS's short name)."""
    have = "".join(ch for ch in str(host or "").lower() if ch.isalnum())
    want = "".join(ch for ch in str(name).lower() if ch.isalnum())
    first = re.split(r"[^a-z0-9]+", str(name).lower().strip())[0]
    return bool(have) and have in (want, first)


def lease_move_text(name, now=None, rows=None):
    """'moved to a new address at HH:MMZ' when the router's lease for this device changed within a day.

    The same device keeps its label while DHCP hands it another address (the iPad's private MAC
    rotates). The addresses themselves are not shown: only that it moved, and when. A read with
    no lease for the device is skipped, not counted as a move; fewer than two distinct leases
    in the window say nothing. Returns "" when there is nothing to say.
    """
    now = time.time() if now is None else now
    rows = router_rows() if rows is None else rows
    seen = []  # (ts, address) each time the lease address changes, across good reads
    for row in rows:
        leases = row.get("leases") if row.get("ok") else None
        if not isinstance(leases, list):
            continue
        ip = next((lease["ip"] for lease in leases
                   if isinstance(lease, dict) and lease.get("ip")
                   and _lease_host_matches(lease.get("host"), name)), None)
        if ip is not None and (not seen or seen[-1][1] != ip):
            seen.append((row["ts"], ip))
    if len(seen) < 2:
        return ""
    moved_at = seen[-1][0]
    if moved_at > now or now - moved_at > LEASE_MOVE_WINDOW_S:
        return ""
    return f"moved to a new address at {nb.since_clock(moved_at, now)}"


FROZEN_READS = 6  # a client identical across this many good reads is worth a look


def frozen_clients(rows_, reads=FROZEN_READS, require_moving_other=True):
    """Names listed by the router whose rx, tx and signal did not change across the last `reads`
    good reads. With `require_moving_other` (the recorded-clients observation), at least one other
    client must also have moved, so a quiet house is not flagged. Without it (the DEVICE PING
    clause), a device's own unchanged counters are evidence on their own: a sleeping device's
    numbers stop while the house carries on, and a house where nobody moved that half hour must
    not hide that. A stable link can look like this, so it is an observation, not a verdict."""
    good = [r for r in rows_ if r.get("ok") and r.get("clients")][-reads:]
    if len(good) < reads:
        return []
    def key(c):
        # Rates only for the own-counters test: -25 vs -26 dBm is one step of signal wobble on
        # a sleeping radio and must not reset the frozen evidence (live 2026-12-12: 144/144
        # since 18:46Z, dbm -26 then -25). The recorded-clients observation keeps dbm, since
        # there every client steady is the signal.
        fields = ("rx", "tx") if not require_moving_other else ("rx", "tx", "dbm")
        return tuple(c.get(f) for f in fields)
    seen = {}
    for r in good:
        for c in r["clients"]:
            seen.setdefault(c.get("name", "?"), []).append(key(c))
    same = [n for n, ks in seen.items() if len(ks) == reads and len(set(ks)) == 1]
    if not require_moving_other:
        return sorted(same)
    moving = [n for n, ks in seen.items() if len(set(ks)) > 1]
    return sorted(same) if moving else []

def client_trend(hour):
    """The last hour's client count as a sparkline, or the count in words when it never moved.

    A sparkline is a bar per read scaled between the hour's lowest and highest count, so a house
    that held the same number of clients all hour draws a full-height flat bar whatever that number
    is (live 2026-12-19 07:41Z: 12 reads, every one 7 clients, drawn as eleven solid blocks).
    The reader then has to compare bars that cannot differ. Say "steady at N" instead and reserve
    the bars for an hour where the count actually changed. A count can also be the wrong question
    for a shorter hour: say how many reads it is over.
    """
    if not hour:
        return "(no data)"
    counts = [len(r.get("clients", [])) for r in hour]
    if len(set(counts)) == 1:
        noun = "client" if counts[0] == 1 else "clients"
        return f"steady at {counts[0]} {noun} over {len(counts)} read{'s' if len(counts) != 1 else ''}"
    return spark(counts)



WIFI_RATE_STEP_DROP = 0.88       # combined rx/tx at or below 88% of earlier level (squared below)
WIFI_RATE_STEP_BASE_H = 6        # completed hours before a candidate that set its earlier level
WIFI_RATE_STEP_MIN_BASE = 3      # fewer earlier measured hours than this and there is no earlier level
WIFI_RATE_STEP_HOLD_H = 2        # the lower level must hold this many completed hours to be called a step
WIFI_RATE_STEP_LOOKBACK_H = 48   # the retained router reads span about two days
WIFI_RATE_STEP_MIN_READS = 3     # reads a clock hour needs to have a median link rate
WIFI_RATE_STEP_SHOW = 2          # steps named on the line, newest onset first
# The router read log keeps 48 h, so a step's earlier-level baseline falls out of the lookback
# after about two days and the step would silently vanish while the lower level still held
# (live 2026-12-24 12Z step: its baseline hours 06-11Z fall out on 12-26 06-10Z). A detected step
# is therefore carried in this small state file by its onset, baseline and the last hour verified
# held; each redraw re-verifies every newer completed hour against that baseline. Recovery, a
# hole, clock rollback or the client leaving the router drops the record.
WIFI_RATE_STEP_STATE = SITE / "network" / "link-rate-steps.json"


def _rate_step_state_load():
    """{client key: record} carried from earlier reads; a missing or malformed file is {}."""
    try:
        data = json.loads(WIFI_RATE_STEP_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for key, rec in data.items():
        if not isinstance(key, str) or not isinstance(rec, dict):
            continue
        vals = [rec.get(name) for name in ("onset", "base_rx", "base_tx", "verified_to")]
        if not all(isinstance(v, (int, float)) and v == v for v in vals):
            continue
        onset, base_rx, base_tx, verified_to = vals
        if base_rx <= 0 or base_tx <= 0:
            continue
        out[key] = {"onset": onset, "base_rx": base_rx, "base_tx": base_tx,
                    "verified_to": verified_to}
    return out


def _rate_step_state_store(state):
    """Write the carried step state, best-effort: a failed read or write loses only the carry."""
    try:
        text = json.dumps(state, sort_keys=True)
        if WIFI_RATE_STEP_STATE.exists() and WIFI_RATE_STEP_STATE.read_text(encoding="utf-8") == text:
            return
        WIFI_RATE_STEP_STATE.write_text(text, encoding="utf-8")
    except OSError:
        pass


def _client_hourly_rates(reads, now):
    """{client key: {hour_start: (median_rx, median_tx)}} from completed clock hours with enough reads.

    A client's reported link rate moves with traffic and rate adaptation, so one read is not a
    level: each clock hour's median is the unit and an hour with fewer than
    WIFI_RATE_STEP_MIN_READS reads is a hole, not calm. The lookback is the retained router reads.
    """
    buckets = {}
    lo = now - WIFI_RATE_STEP_LOOKBACK_H * 3600
    for row in reads:
        if not isinstance(row, dict) or not row.get("ok") or not isinstance(row.get("clients"), list):
            continue
        ts = row.get("ts")
        if not isinstance(ts, (int, float)) or ts < lo or ts > now:
            continue
        hour = int(ts // 3600) * 3600
        if hour + 3600 > now:  # the clock hour is still filling
            continue
        for client in row["clients"]:
            if not isinstance(client, dict):
                continue
            rx, tx = client.get("rx"), client.get("tx")
            if not all(isinstance(v, (int, float)) and v > 0 for v in (rx, tx)):
                continue
            key = client.get("id") or client.get("name")
            if not key:
                continue
            slot = buckets.setdefault(key, {}).setdefault(hour, {"rx": [], "tx": []})
            slot["rx"].append(rx)
            slot["tx"].append(tx)
    hours = {}
    for key, by_hour in buckets.items():
        series = {hour: (statistics.median(slot["rx"]), statistics.median(slot["tx"]))
                  for hour, slot in by_hour.items() if len(slot["rx"]) >= WIFI_RATE_STEP_MIN_READS}
        if series:
            hours[key] = series
    return hours


def wifi_rate_steps(now=None, rows=None):
    """Sustained client link-rate steps, longest-held first: one observation per client present now.

    A step is the unbroken run of completed clock hours ending at the newest completed hour in
    which a client's hourly median rx and tx stay together at or below WIFI_RATE_STEP_DROP of their
    earlier level (the median of up to WIFI_RATE_STEP_BASE_H hours before the onset, at least
    WIFI_RATE_STEP_MIN_BASE measured hours), for at least WIFI_RATE_STEP_HOLD_H hours; a hole or an
    hour back at the earlier level ends the run, so the onset is the start of the current level.
    The baseline is the hours before the onset, not a trailing window, so a step that began hours
    ago is not absorbed into its own baseline (live 2026-12-24 11:44Z: the only 5 GHz client
    WIN-Q6GL9FIR3QI dropped from rx/tx 390/433 to 292/325 Mbps and stayed there; the WI-FI line
    shows dBm only and RECORDED 5-MIN compared just the last few reads, so the step was invisible).
    This is an observation of reported rates (which depend on traffic and rate adaptation), not a
    verdict about the client; a router read without rates leaves no step, never a calm one.
    """
    now = time.time() if now is None else now
    live = rows is None  # the state file is touched only by the live reading, never by explicit rows
    reads = router_rows() if rows is None else rows
    newest = next((r for r in reversed(reads)
                   if isinstance(r, dict) and r.get("ok") and isinstance(r.get("clients"), list)), None)
    if newest is None:
        return []
    present = {}
    for client in newest["clients"]:
        if isinstance(client, dict):
            key = client.get("id") or client.get("name")
            if key:
                present[key] = (client.get("name") or key, client.get("band") or "?")
    series_by_client = _client_hourly_rates(reads, now)
    newest_hour = (int(now // 3600) - 1) * 3600
    limit = WIFI_RATE_STEP_DROP * WIFI_RATE_STEP_DROP
    persisted = _rate_step_state_load() if live else {}
    state = {}
    steps = []
    for key, series in series_by_client.items():
        if key not in present or newest_hour not in series:
            continue
        start_floor = newest_hour - (WIFI_RATE_STEP_HOLD_H - 1) * 3600
        # A carried record keeps the onset and baseline measured while the full baseline was
        # still in the log: fresh detection on the thinning tail can pick a later hour inside
        # the step once too few baseline hours remain, which would shift the displayed onset.
        found = None
        if key in persisted:
            found = _carried_rate_step(key, series, persisted[key], present[key], newest_hour, limit)
        if found is None:
            for onset in sorted(series):
                if onset > start_floor:
                    break
                base = [series[o] for o in range(onset - WIFI_RATE_STEP_BASE_H * 3600, onset, 3600)
                        if o in series]
                if len(base) < WIFI_RATE_STEP_MIN_BASE:
                    continue
                base_rx = statistics.median(v[0] for v in base)
                base_tx = statistics.median(v[1] for v in base)
                run, held = [], True
                for o in range(onset, newest_hour + 3600, 3600):
                    v = series.get(o)
                    if v is None or (v[0] / base_rx) * (v[1] / base_tx) > limit:
                        held = False
                        break
                    run.append(v)
                if not held:
                    continue
                name, band = present[key]
                found = {
                    "name": name, "band": band, "onset": onset,
                    "rx": statistics.median(v[0] for v in run),
                    "tx": statistics.median(v[1] for v in run),
                    "base_rx": base_rx, "base_tx": base_tx, "hours": len(run),
                }
                break
        if found is None:
            continue
        steps.append(found)
        state[key] = {"onset": found["onset"], "base_rx": found["base_rx"],
                      "base_tx": found["base_tx"], "verified_to": newest_hour}
    if live:
        _rate_step_state_store(state)
    # The row is cut at pane width and capped at two entries; a two-hour 2.4 GHz wobble that
    # started this morning must not push out a step held for most of a day (live 2026-12-25 08:51Z:
    # iPad and Rosalias-iPhone at 06Z hid WIN-Q6GL9FIR3QI's 20-hour 5 GHz step).
    steps.sort(key=lambda s: (s["hours"], s["onset"]), reverse=True)
    return steps[:WIFI_RATE_STEP_SHOW]


def _carried_rate_step(key, series, record, present, newest_hour, limit):
    """One earlier-detected step re-verified against the newest completed hours, or None.

    The record's baseline was measured before the onset while the retained reads still held it;
    every hour after its `verified_to` must now be present and at or below the drop limit, so a
    recovery, a hole or a clock rollback drops the step instead of carrying a stale claim.
    """
    onset, base_rx, base_tx, verified_to = (record["onset"], record["base_rx"],
                                            record["base_tx"], record["verified_to"])
    if onset > newest_hour or newest_hour < verified_to:
        return None
    if (series[newest_hour][0] / base_rx) * (series[newest_hour][1] / base_tx) > limit:
        return None
    for o in range(int(verified_to + 3600), int(newest_hour + 3600), 3600):
        v = series.get(o)
        if v is None or (v[0] / base_rx) * (v[1] / base_tx) > limit:
            return None
    run = [series[o] for o in sorted(series) if onset <= o <= newest_hour]
    if not run:
        return None
    name, band = present
    return {
        "name": name, "band": band, "onset": onset,
        "rx": statistics.median(v[0] for v in run),
        "tx": statistics.median(v[1] for v in run),
        "base_rx": base_rx, "base_tx": base_tx,
        "hours": int((newest_hour - onset) // 3600) + 1,
    }


def wifi_rate_step_note(now=None, rows=None):
    """One compact continuation row per client step under WI-FI QUALITY, or '' when none.

    Each step is its own row (newline-joined) so the 80-column household pane shows every
    client: the head clause before the first comma (`rate NAME BAND GHz EARLIER->NOW, since
    HHZ`) must fit 64 columns for the longest recorded name, because the generic pane cutter
    truncates the rest at the comma (live 2026-12-25 12:02Z: the earlier 120-character
    single-line note lost "step since" and "earlier" at 80 columns and the second step's
    client entirely). Rates are rounded to the whole Mbps the router reports.
    """
    now = time.time() if now is None else now
    steps = wifi_rate_steps(now=now, rows=rows)
    if not steps:
        return ""
    return "\n".join(
        f"rate {s['name']} {s['band']}GHz {s['base_rx']:.0f}/{s['base_tx']:.0f}"
        f"\u2192{s['rx']:.0f}/{s['tx']:.0f}, since "
        f"{time.strftime('%m-%d %HZ', time.gmtime(s['onset']))}, "
        f"held {covered(now - s['onset'])}; observed, not a verdict"
        for s in steps)


def recorded_clients_line(now=None):
    """Client count, weakest device and last-hour trend from the recorded router reads."""
    now = time.time() if now is None else now
    rows_ = router_rows()
    if not rows_:
        return "UNKNOWN (no router reading recorded yet)"
    last = rows_[-1]
    ago = now - last["ts"]
    if not last.get("ok"):
        reason = str(last.get("error", "no reason recorded"))
        if reason.startswith("skipped:"):
            good = next((r for r in reversed(rows_) if r.get("ok")
                         and isinstance(r.get("clients"), list)), None)
            if good:
                good_ago = now - good["ts"]
                stale = "  STALE" if good_ago > STALE_ROUTER_S else ""
                count = len(good["clients"])
                noun = "client" if count == 1 else "clients"
                return (f"UNKNOWN (no new read {ago:.0f} s ago: {reason}; last good listing: "
                        f"{count} {noun}; read {good_ago:.0f} s ago{stale})")
            return (f"UNKNOWN (no new read {ago:.0f} s ago: {reason}; "
                    "no successful client listing recorded)")
        return f"UNKNOWN (last router read failed {ago:.0f} s ago: {reason})"
    clients = last.get("clients", [])
    bands = {}
    for c in clients:
        bands[c.get("band", "?")] = bands.get(c.get("band", "?"), 0) + 1
    band_txt = "; ".join(f"{b} GHz {n}" for b, n in sorted(bands.items()))
    weakest = min(clients, key=lambda c: c.get("dbm", 0)) if clients else None
    weak_txt = f", weakest {weakest.get('name', '?')} {weakest.get('dbm')} dBm" if weakest else ""
    hour = [r for r in rows_ if now - r["ts"] <= 3600 and r.get("ok")]
    trend = client_trend(hour)
    stale = "  STALE" if ago > STALE_ROUTER_S else ""
    frozen = frozen_clients(rows_)
    frozen_txt = (f"\n                    unchanged over the last {FROZEN_READS} reads (rates and signal): "
                  + ", ".join(frozen)) if frozen else ""
    return (f"{len(clients)} clients ({band_txt}){weak_txt}; read {ago:.0f} s ago{stale}\n"
            f"                    clients over the last hour: {trend}{frozen_txt}")


def uplink_line(now=None):
    """WAN link errors and drops since the router boot, from the last recorded router read.

    A self-limit skip is not a failed measurement of the counters: the last good read still has
    something to say, but it is old. Show those numbers as explicitly LAST GOOD under UNKNOWN,
    with both ages, so the hold does not hide the errors or make an old read look current. A real
    read failure keeps the stronger UNKNOWN with no numbers.
    """
    now = time.time() if now is None else now
    rows_ = router_rows()
    if not rows_:
        return "UNKNOWN (no router reading recorded yet)"
    last = rows_[-1]
    ago = now - last["ts"]
    if not last.get("ok"):
        reason = str(last.get("error", "no reason recorded"))
        if reason.startswith("skipped:"):
            good = next((r for r in reversed(rows_) if r.get("ok") and r.get("uplink")), None)
            if good:
                up = good["uplink"]
                good_ago = now - good["ts"]
                stale = "  STALE" if good_ago > STALE_ROUTER_S else ""
                return (f"UNKNOWN (no new read {ago:.0f} s ago: {reason}; "
                        f"last good: {up['device']}: rx errors {up['rx_errors']}, "
                        f"dropped {up['rx_dropped']}; tx errors {up['tx_errors']}, "
                        f"dropped {up['tx_dropped']}; read {good_ago:.0f} s ago{stale})")
        return f"UNKNOWN (last router read failed {ago:.0f} s ago: {reason})"
    up = last.get("uplink")
    if not up:
        return f"UNKNOWN (WAN counters not in the read {ago:.0f} s ago)"
    stale = "  STALE" if ago > STALE_ROUTER_S else ""
    return (f"{up['device']}: rx errors {up['rx_errors']}, dropped {up['rx_dropped']}; "
            f"tx errors {up['tx_errors']}, dropped {up['tx_dropped']} "
            f"(since router boot; read {ago:.0f} s ago{stale})")


def wan_link_line(now=None):
    """Physical WAN link from the last recorded router read: negotiated speed/duplex and carrier drops.

    The drop counter is the kernel's own since the router booted. The last-hour clause sums the counter's
    steps between the readings inside the hour, so a cable that dropped is visible even when the boot
    is old; a step backwards means the router rebooted (or the driver reset), and the drops since it
    are counted as a lower bound, never as "none".
    """
    now = time.time() if now is None else now
    rows_ = router_rows()
    if not rows_:
        return "UNKNOWN (no router reading recorded yet)"
    last = rows_[-1]
    ago = now - last["ts"]
    if not last.get("ok"):
        reason = str(last.get("error", "no reason recorded"))
        if reason.startswith("skipped:"):
            good = next((r for r in reversed(rows_) if r.get("ok") and r.get("wan_link")), None)
            if good:
                good_ago = now - good["ts"]
                stale_good = "  STALE" if good_ago > STALE_ROUTER_S else ""
                link = good["wan_link"]
                down_txt = (f"link down {link['carrier_down']} times since boot"
                            if isinstance(link.get("carrier_down"), int)
                            else "carrier drops UNKNOWN")
                speed = link.get("speed_mbps")
                speed_txt = f"{speed} Mb/s" if speed is not None else "speed UNKNOWN"
                return (f"UNKNOWN (no new read {ago:.0f} s ago: {reason}; "
                        f"last good: {link.get('device') or '?'} {speed_txt}, {down_txt}; "
                        f"read {good_ago:.0f} s ago{stale_good})")
        return f"UNKNOWN (last router read failed {ago:.0f} s ago: {reason})"
    stale = "  STALE" if ago > STALE_ROUTER_S else ""
    link = last.get("wan_link")
    if not link:
        return f"UNKNOWN (the read {ago:.0f} s ago has no physical WAN link state{stale})"
    device = link.get("device") or "?"
    speed = link.get("speed_mbps")
    duplex = link.get("duplex")
    if speed is None:
        return f"UNKNOWN ({device} link speed not reported by the router; read {ago:.0f} s ago{stale})"
    link_txt = f"{speed} Mb/s" + (f" {duplex} duplex" if duplex in ("full", "half") else "")
    down = link.get("carrier_down")
    if not isinstance(down, int):
        return f"{device}: {link_txt}; carrier drops UNKNOWN (not in the read); read {ago:.0f} s ago{stale}"
    since_boot = f"link down {down} time{'s' if down != 1 else ''} since boot"
    uptime = last.get("uptime_s")
    if isinstance(uptime, (int, float)) and uptime > 0:
        since_boot += f" ({covered(uptime)})"
    hour = [r for r in rows_ if now - r["ts"] <= 3600 and r.get("ok")
            and isinstance((r.get("wan_link") or {}).get("carrier_down"), int)]
    if len(hour) >= 2:
        counts = [r["wan_link"]["carrier_down"] for r in hour]
        in_hour, restarted = nb.counter_steps(counts)
        if restarted and in_hour:
            hour_txt = f", at least {in_hour} in the last hour (counters reset by a reboot)"
        elif restarted:
            hour_txt = ", counters reset in the last hour (router reboot)"
        elif in_hour:
            hour_txt = f", {in_hour} in the last hour"
        else:
            hour_txt = ", none in the last hour"
    else:
        hour_txt = ", last-hour drops UNKNOWN"
    return f"{device}: {link_txt}; {since_boot}{hour_txt}; read {ago:.0f} s ago{stale}"


GUARD_TRIP_MARKER = "/var/lib/mishe-containment/tripped"


GUARD_TRIP_RECORD_GLOB = "tripped-*.json"  # the guard now writes one record per trip, not a bare marker
RECENT_TRIP_S = 6 * 3600  # a record older than this does not explain a current gap


def router_read_at_s():
    """Epoch time of the newest SUCCESSFUL router read, or None when none is recorded.

    A failed run writes a row too (ok false) and proves nothing about the router units, so it must
    not make a trip record look superseded.
    """
    good = [r for r in router_rows() if r.get("ok")]
    if not good:
        return None
    return good[-1]["ts"]


def guard_line(now=None, marker=GUARD_TRIP_MARKER, router_read_at=None):
    """Whether the host guard tripped recently: the usual reason a router read goes STALE.

    Two signs are read, both as plain stats: the bare marker file (older guard), and the newest
    `tripped-*.json` trip record beside it (current guard). A recent record is named as a trip even
    though the latch itself is not read here. When the router was read fresh AND that read is newer
    than the record, the line says so: the units are running again, so the record is history, not a
    current hold. A read taken before the record proves nothing about the trip and is not used.
    Any read error is UNKNOWN, never a calm clear.
    """
    now = time.time() if now is None else now
    try:
        mtime = os.stat(marker).st_mtime
        return (f"TRIPPED {(now - mtime) / 60:.0f} min ago: the guard holds back the router units "
                "and their readings go STALE until it is rearmed")
    except FileNotFoundError:
        pass
    except OSError as exc:
        return f"UNKNOWN (trip marker could not be read: {exc.strerror or type(exc).__name__})"
    # os.scandir, not Path.glob: on CPython 3.12 glob silently yields nothing when the directory
    # cannot be listed (PermissionError), which would read as a calm clear.
    try:
        newest = None
        with os.scandir(Path(marker).parent) as entries:
            for entry in entries:
                if not fnmatch.fnmatch(entry.name, GUARD_TRIP_RECORD_GLOB):
                    continue
                try:
                    mtime = entry.stat().st_mtime
                except FileNotFoundError:  # rotated away between listing and stat
                    continue
                newest = mtime if newest is None else max(newest, mtime)
    except OSError as exc:
        return f"UNKNOWN (trip records could not be read: {exc.strerror or type(exc).__name__})"
    if newest is None:
        return "clear (no trip marker or trip record; the router and window units may run)"
    age = now - newest
    if age < RECENT_TRIP_S:
        read_age = None if router_read_at is None else now - router_read_at
        if read_age is not None and read_age < STALE_ROUTER_S and router_read_at > newest:
            return (f"TRIP RECORD {age / 60:.0f} min ago, but the router was read "
                    f"{read_age:.0f} s ago, after the record, so the router units are running again "
                    "(the latch itself is not read here)")
        return (f"TRIP RECORD {age / 60:.0f} min ago (latch not read here): the guard may still hold "
                "back the router units, and their readings go STALE until it is rearmed")
    return f"clear (no trip marker; last trip record {age / 3600:.1f} h ago)"


EGRESS_CLIENTS = ("mesh-home", "note3", "imac-rozalia")
# One file per client, written by the per-client egress duties (health/egress-<client>.json).
EGRESS_FILES = [SITE / "health" / f"egress-{client}.json" for client in EGRESS_CLIENTS]
EGRESS_STALE_S = 900  # the egress duties run every 5 minutes; 15 minutes without a write is stale


def plain_name(name):
    """A name with case, spaces and punctuation removed, for matching a duty's id to a router's name."""
    return "".join(ch for ch in str(name).lower() if ch.isalnum())


def wifi_presence(now=None, path=ROUTER_LOG):
    """plain_name -> dBm for each client in the newest recorded router read; {} when there is none.

    Only a fresh, successful read counts: a stale listing must not be used to explain why a client
    does not answer. A MAC is never involved; the router's own hostname is matched to the egress
    duty's client id, so `imac-rozalia` finds `iMac-Rozalia`.
    """
    now = time.time() if now is None else now
    try:
        rows_ = nb.decode_router_rows(path.read_text())
    except OSError:
        return {}
    if not rows_:
        return {}
    last = rows_[-1]
    if not last.get("ok") or not 0 <= now - last["ts"] <= STALE_ROUTER_S:
        return {}
    out = {}
    for client in last.get("clients") or []:
        name, dbm = client.get("name"), client.get("dbm")
        if isinstance(name, str) and isinstance(dbm, int):
            out.setdefault(plain_name(name), dbm)
    return out


REASON_CLIENTS = 3       # at most this many non-GREEN clients get their cause spelled out
REASON_CHARS = 70        # one cause per line, so the window keeps its width


def device_ping_presence(now=None, path=None):
    """plain_name -> (answered_now, last_answered_ts) from the newest fresh per-device ping reading.

    Lets the EXIT NODE row say whether a client that does not answer ssh is awake on the LAN or
    asleep: a device that answered the newest LAN ping is awake and its ssh is the failure, while
    a silent one may be asleep and the last reply says how long it has been quiet. A missing,
    unreadable or stale ping log means no evidence ({}), never "asleep".
    """
    now = time.time() if now is None else now
    path = DEVICES_LOG if path is None else path
    try:
        rows_ = nb.read_device_ping_rows(path)
    except (OSError, ValueError):
        return {}
    devices, _age, problem = nb.device_ping_sample(rows_, now)
    if problem or not devices:
        return {}
    last_ok = {}
    for row in rows_:
        if not isinstance(row, dict) or not nb._nonnegative_number(row.get("ts")):
            continue
        ts = row["ts"]
        if ts > now:
            continue
        for dev, result in (row.get("devices") or {}).items():
            if isinstance(result, dict) and nb.device_ping_answered(result):
                last_ok[dev] = ts
    return {plain_name(dev): (nb.device_ping_answered(result), last_ok.get(dev))
            for dev, result in devices.items() if isinstance(result, dict)}


def _reply_age(seconds, now):
    """`just now` under a minute, otherwise the covered span plus `ago`."""
    return "just now" if seconds < 60 else f"{covered(max(seconds, 0))} ago"


def _wifi_sleep_clause(dbm, ping, now):
    """The indented EXIT NODE clause for a silent client still on Wi-Fi, or its fallback text.

    `ping` is the client's (answered_now, last_answered_ts) from device_ping_presence, or None.
    """
    if ping is not None:
        awake, last_ok = ping
        if awake and last_ok is not None:
            return (f"awake, ssh not answering (on Wi-Fi at {dbm} dBm; "
                    f"LAN reply {_reply_age(now - last_ok, now)})")
        if last_ok is not None:
            return (f"may be asleep, ssh not answering (Wi-Fi {dbm} dBm; "
                    f"LAN reply {_reply_age(now - last_ok, now)})")
    return f"may be asleep (on Wi-Fi at {dbm} dBm); not answering ssh"


def _bounded_words(text, limit=REASON_CHARS):
    """`text` cut to `limit` characters at a word boundary, broader cut marked with an ellipsis."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > 0 else cut) + "…"


def exit_entries(now, paths):
    """One entry per client across the per-client files, plus the oldest reading's age in minutes.

    A missing, unreadable or stale file makes its clients UNKNOWN, never GREEN.
    """
    entries, ages = [], []
    for path in paths:
        client = path.stem.removeprefix("egress-")
        try:
            mtime = os.stat(path).st_mtime
            with open(path, encoding="utf-8") as fh:
                results = json.load(fh).get("results") or []
        except FileNotFoundError:
            entries.append({"client": client, "state": "UNKNOWN",
                            "reasons": ["no reading yet: the egress duty has not written its file"]})
            continue
        except (OSError, ValueError, AttributeError) as exc:
            entries.append({"client": client, "state": "UNKNOWN",
                            "reasons": [f"exit-node file could not be read: {type(exc).__name__}"]})
            continue
        age_min = (now - mtime) / 60
        ages.append(age_min)
        if now - mtime > EGRESS_STALE_S:
            entries.append({"client": client, "state": "UNKNOWN",
                            "reasons": [f"last exit-node reading is {age_min:.0f} min old"]})
            continue
        if not results:
            entries.append({"client": client, "state": "UNKNOWN", "reasons": ["reading lists no clients"]})
            continue
        for r in results:
            state = str(r.get("state", "UNKNOWN"))
            if state not in ("GREEN", "RED"):
                state = "UNKNOWN"
            entries.append({"client": str(r.get("client", client))[:24], "state": state,
                            "reasons": list(r.get("reasons") or [])})
    return entries, ages


def exit_line(now=None, paths=None, presence=None, ping=None):
    """EXIT NODE in plain words: each client's tailscale exit-node state from the egress duties' files.

    Read-only. A missing, unreadable or stale file is UNKNOWN, never a calm all-GREEN. A client that
    is still in the Wi-Fi listing while it does not answer is explained that way: the duty's ssh
    detail (`No route to host`) reads like a fault, but an associated client that is simply asleep
    looks the same, and the household sees its name in the Wi-Fi line right above. The per-device
    ping log separates the two: a client that answered its latest LAN ping is awake and its ssh is
    what fails, while a silent one may be asleep and says how long since its last LAN reply.
    """
    now = time.time() if now is None else now
    entries, ages = exit_entries(now, EGRESS_FILES if paths is None else paths)
    if not entries:
        return "UNKNOWN (no exit-node reading yet)"
    bad = [e for e in entries if e["state"] != "GREEN"]
    # Non-GREEN first: a narrow pane cuts this row at a whole clause and keeps
    # the head, so a green client listed first spent the width and the one
    # client that is not GREEN fell off (live 2026-12-14 23:40Z at 80x24:
    # "1 of 3 not GREEN: mesh-home GREEN …" with imac-rozalia UNKNOWN gone).
    # Same reason DEVICE PING lists its problems first. sorted() is stable, so
    # file order holds inside each group.
    states = [f"{e['client'][:24]} {e['state']}" for e in sorted(entries, key=lambda e: e["state"] == "GREEN")]
    head = "all GREEN" if not bad else f"{len(bad)} of {len(entries)} not GREEN"
    # Short tail ("oldest 2 min old", 18 chars, not "oldest reading 2 min ago",
    # 26): at 80 columns _value_first reserves the tail and marker, and the
    # longer tail cut the first non-GREEN client's state word off (live
    # 2026-12-15 00:27Z: "imac-rozalia …; oldest reading 3 min ago", no UNKNOWN).
    tail = f"; oldest {max(ages):.0f} min old" if ages else ""
    lines = [f"{head}: " + ", ".join(states) + tail]
    wifi = (wifi_presence(now) if presence is None else presence) if bad else {}
    pings = (device_ping_presence(now) if ping is None else ping) if bad else {}
    for e in bad[:REASON_CLIENTS]:
        name = e["client"][:24]
        dbm = wifi.get(plain_name(name))
        if dbm is not None:
            clause = _wifi_sleep_clause(dbm, pings.get(plain_name(name)), now)
            lines.append(" " * 17 + f"{name} {e['state']}: {_bounded_words(clause)}")
            continue
        why = first_reason(e)
        if why:
            lines.append(" " * 17 + f"{name} {e['state']}: {why}")
    return "\n".join(lines)


ADB_ABSENT = re.compile(r"adb: device '[^']*' not found")


def plain_reason(text):
    """The producer's reason in words a reader can use, without internal ids.

    The egress duty reports an absent phone as ``the client could not be reached:
    adb: device '<serial>' not found``.  The serial is an internal id no reader
    can act on and ``adb`` is machinery; the fact worth showing is that the phone
    is not attached over USB.  Other reasons keep the producer's own words.
    """
    plain = "the phone is not connected over USB"
    if text.startswith("the client could not be reached:") and ADB_ABSENT.search(text):
        return plain
    return ADB_ABSENT.sub(plain, text)


def first_reason(result):
    """The producer's own words for a non-GREEN client, one line, bounded; '' when it gave none."""
    for reason in result.get("reasons") or []:
        text = _bounded_words(plain_reason(" ".join(str(reason).split())))
        if text:
            return text
    return ""


LOAD_LIMIT = nb.LOAD_LIMIT
MEM_FLOOR_MB = nb.MEM_FLOOR_MB


def top_process_txt(row):
    """The busiest process and its CPU share from a router row, or "" when the read had none.

    A load number alone cannot say whether the router was busy with tunnel work, a Wi-Fi driver or
    a one-off job; the stored ``router_top`` can, so the load line names it whenever it is known.
    """
    top = row.get("router_top") if isinstance(row, dict) else None
    if not isinstance(top, dict) or not top.get("command"):
        return ""
    cpu = top.get("cpu_pct")
    if not isinstance(cpu, (int, float)):
        return f", busiest {top['command']}"
    return f", busiest {top['command']} {cpu:g}% CPU"


def router_health_line(now=None):
    """Router load and free RAM from the newest recorded read, with the self-limit it is held to,
    when it is over that limit how long the breach has lasted against the 30-minute alarm, and the
    busiest process the read saw."""
    now = time.time() if now is None else now
    rows_ = router_rows()
    if not rows_:
        return "UNKNOWN (no router reading recorded yet)"
    last = rows_[-1]
    ago = now - last["ts"]
    sample = nb.load_run(rows_, now)
    if not last.get("ok"):
        reason = str(last.get("error", "no reason recorded"))
        if reason.startswith("skipped:") and sample is not None:
            # A busy-router hold is not a failed probe: say when the next read is due, not just "failed".
            due = time.strftime("%H:%M", time.gmtime(now - sample["ago_s"] + network_router.COOLDOWN_S))
            line = f"UNKNOWN (router paused to spare it; next read about {due} UTC: {reason})"
        else:
            line = f"UNKNOWN (last router read failed {ago:.0f} s ago: {reason})"
        if sample is not None:
            sampled = next((r for r in reversed(rows_) if r.get("ts") == sample["ts"]), last)
            line += (f"; last real load {sample['load']:.2f} (5 min), free RAM {sample['mem_mb']:.0f} MB, "
                     f"read {sample['ago_s'] / 60:.0f} min ago{top_process_txt(sampled)}")
            if sample["over"]:
                line += f", over the self-limit for {sample['span_s'] / 60:.0f} min"
        return line
    if sample is None:
        return f"UNKNOWN (load or free RAM not in the read {ago:.0f} s ago)"
    age = sample["ago_s"]
    limit_txt = "within the self-limit"
    if sample["over"]:
        limit_txt = f"over the self-limit for {sample['span_s'] / 60:.0f} min"
        if sample["span_s"] < nb.LOAD_ALARM_SPAN_S:
            limit_txt += f", alarm at {nb.LOAD_ALARM_SPAN_S // 60} min"
    stale = "  STALE" if age > STALE_ROUTER_S else ""
    return (f"load {sample['load']:.2f} (5 min), free RAM {sample['mem_mb']:.0f} MB, {limit_txt} "
            f"(limit: load {LOAD_LIMIT:g}, free RAM {MEM_FLOOR_MB:.0f} MB){top_process_txt(last)}; "
            f"read {age:.0f} s ago{stale}")


DEVICES_LOG = SITE / "network" / "devices.jsonl"
DEVICE_TREND_S = 3600    # "was it worse than usual?" for the spaced pass, over the last hour
DEVICE_TREND_POINTS = 30  # the devices producer runs about 12 times an hour; a hour fits
# Day-scale trend for the spaced pass: compare recent readings against the last 24 hours' typical.
# The producer runs ~12x/hour so a day fits ~288 readings; we need enough for a meaningful baseline.
DEVICE_DAY_TREND_S = 24 * 3600    # "was it worse than usual?" over the last 24 hours
DEVICE_DAY_TREND_MIN_SAMPLES = 20  # minimum answered spaced passes for a meaningful day baseline
DEVICE_DAY_TREND_RECENT = 6       # "now" is the median of the last six answered spaced readings
DEVICE_DAY_TREND_EXCLUDE = 6      # keep recent samples out of the baseline so a spike cannot inflate it
DEVICE_LOSS_HISTORY_MIN_SAMPLES = 20  # fewer answered spaced passes in the day: no honest median
DEVICE_LOSS_HISTORY_NOTABLE_PCT = 5   # below this the device is healthy and gets no history token
DEVICE_DAY_TREND_BUCKETS = 40     # width of the day trend sparkline
def device_loss_history_text(rows, name, now):
    """How lossy one device has been over the last day, as "median% over N h".

    A single pass's loss says nothing about whether a device is having a moment or has
    been like this for a day: live 2026-12-15 iPad-Rozalia lost 75-85% of echoes at -29 dBm
    (strong, so not distance) while every other device lost nothing, and the window showed
    only the latest figures. None when the day holds too few answered spaced passes to
    take a median, or when the device is normally healthy (the median is below the notable
    floor): a healthy device's clause must stay short.
    """
    now = time.time() if now is None else now
    losses, stamps = [], []
    for row in rows:
        if not isinstance(row, dict) or not nb._nonnegative_number(row.get("ts")) \
                or now - row["ts"] > DEVICE_DAY_TREND_S or row["ts"] > now:
            continue
        result = (row.get("devices") or {}).get(name)
        if not isinstance(result, dict) or nb.device_ping_steady_problem(result) is not None:
            continue
        loss = result.get("steady_loss_pct")
        if not nb._nonnegative_number(loss):
            continue
        losses.append(loss)
        stamps.append(row["ts"])
    if len(losses) < DEVICE_LOSS_HISTORY_MIN_SAMPLES:
        return None
    median = statistics.median(losses)
    if median < DEVICE_LOSS_HISTORY_NOTABLE_PCT:
        return None
    return f"{median:.0f}% median spaced loss over {_sample_span(stamps)}"


def same_band_peer_text(rows, name, result, now):
    """Same-band peers answering clean in the same runs as a lossy device, in plain words.

    A lossy device at strong signal can read as a shared-band problem; live
    2026-12-19 the iPad lost 45-85% on 2.4 GHz at -30 dBm while the two other
    2.4 GHz clients answered 0% in all 546 lossy runs (1091 same-run readings,
    max 5%; network/ipad-loss-peer-clean-2026-12-19.md). None unless the last
    day holds >= 20 lossy runs of this device with >= 5 answered same-band
    peer readings and no peer reached 30% loss: too little evidence draws no
    phrase. A peer that lost >= 30% somewhere in the runs stops the claim, so
    a band-wide moment is never called a device problem.
    """
    band = result.get("radio")
    if not isinstance(band, str):
        return None
    band = band.split(" ")[0]
    if band in ("UNKNOWN", "ABSENT"):
        return None
    lossy_runs = peer_reads = 0
    worst = 0.0
    for row in rows:
        if not isinstance(row, dict) or not nb._nonnegative_number(row.get("ts")) \
                or now - row["ts"] > DEVICE_DAY_TREND_S or row["ts"] > now:
            continue
        devices = row.get("devices")
        if not isinstance(devices, dict):
            continue
        own = devices.get(name)
        if not isinstance(own, dict) or not nb._nonnegative_number(own.get("loss_pct")) \
                or own["loss_pct"] < 30.0:
            continue
        lossy_runs += 1
        for other, other_result in devices.items():
            if other == name or not isinstance(other_result, dict):
                continue
            radio = other_result.get("radio")
            if not isinstance(radio, str) or not radio.startswith(band + " "):
                continue
            loss = other_result.get("loss_pct")
            if not nb._nonnegative_number(loss):
                continue
            peer_reads += 1
            if loss >= 30.0:
                return None  # a same-band peer lost too: not a device-only story
            worst = max(worst, loss)
    if lossy_runs < 20 or peer_reads < 5:
        return None
    worst_txt = f"{worst:.0f}" if worst < 1 else f"{worst:.1f}"
    return (f"same-band peers clean in the same runs"
            f" ({peer_reads} reads, worst {worst_txt}%): the device, not the band")


def devices_line(now=None):
    """Show the newest per-device average, loss and age, or why the reading is UNKNOWN."""
    now = time.time() if now is None else now
    try:
        rows = nb.read_device_ping_rows(DEVICES_LOG)
    except FileNotFoundError:
        return "UNKNOWN (no per-device ping reading yet)"
    except (OSError, ValueError):
        return "UNKNOWN (per-device ping log is unreadable)"
    devices, age, problem = nb.device_ping_sample(rows, now)
    if problem:
        return f"UNKNOWN ({problem})"

    problem_parts = []
    lossy_parts = []
    healthy_parts = []
    trend_parts = []
    try:
        frozen = set(frozen_clients(router_rows(), require_moving_other=False))
    except Exception:  # the router log is optional here; a missing read just adds no link
        frozen = set()
    unknown = False
    for name, result in sorted(devices.items()):
        problem = nb.device_ping_plain_problem(result)
        # Same device, new address: the DHCP lease moved. It rides the device's own clause (after
        # the loss and latency, never replacing them) so the pane cut keeps it: a trend appendix
        # is cut off the live 192-column pane before it is ever read.
        moved = lease_move_text(name, now)
        if problem:
            if (isinstance(result, dict) and result.get("wifi") == "ASSOCIATED"
                    and not nb.device_ping_steady_answered(result)):
                # "still on Wi-Fi" comes from device_ping_plain_problem; only the counters are added here.
                # Name how long the current silence has lasted inside this clause: the
                # history clause ("still running since …") is the first thing the pane
                # cut drops, so live 2026-12-13 the window showed a silent iMac with no
                # duration while the signal named "last answered 14:12Z (11 min ago)".
                silence_start = nb.device_open_silence_start(rows, name, now)
                silence_txt = (f" since {nb.since_clock(silence_start, now)},"
                               f" {covered(now - silence_start)}" if silence_start is not None else "")
                # The head already says the stack answered TCP; keep only the silence length,
                # which the history clause behind it is the first to lose at the pane cut.
                if result.get("tcp_alive") is True:
                    problem += f" (associated{silence_txt})"
                elif name in frozen:
                    # The device's own unchanged counters are the evidence, whether or not
                    # another client moved in the same window: live 2026-12-12 20:57Z the iMac
                    # sat at 144/144/-25 for six reads while its window still held one -26,
                    # and the stricter recorded-clients test hid that. Keep it short so the
                    # whole clause fits the pane cut (live 20:59Z).
                    problem += f" (associated{silence_txt}; counters unchanged, sleep or dead link)"
                else:
                    # No unchanged counters to show (none recorded, or the device's moved):
                    # stay neutral rather than guessing sleep vs dead link.
                    problem += f" (associated but silent{silence_txt}; sleep or dead link unknown)"
            else:
                # Not associated: the silence duration still belongs in the head clause.
                # "Left the Wi-Fi" means the absence started when the device was last
                # seen on Wi-Fi; a measurement gap in the log can restart the failed-ping
                # run later and would under-report how long it has been gone.
                silence_start = (nb.device_last_on_wifi(rows, name, now)
                                 if isinstance(result, dict) and result.get("wifi") == "ABSENT"
                                 else None)
                if silence_start is None:
                    silence_start = nb.device_open_silence_start(rows, name, now)
                if silence_start is not None:
                    problem += (f", not answering since "
                                f"{nb.since_clock(silence_start, now)}"
                                f" ({covered(now - silence_start)})")
            problem_parts.append(f"{name} {problem}" + (f", {moved}" if moved else ""))  # problems first: with several named devices the pane cut keeps the head clauses, so a silent device must not sit behind healthy ones
            unknown = True
        else:
            # Two shapes on one line: the spaced pass is the latency the device lives on, and the
            # back-to-back burst is the loss check that can catch a device dropping echoes.
            # With four named devices the head clause must stay short enough for all
            # four to survive a 192-column pane cut: name burst avg and loss first,
            # then the spaced latency the device lives on. The spaced maximum moves
            # to the trend appendix (it is the expendable detail, not the reading).
            plain = f"{name} {result['avg_ms']:.0f} ms burst avg"
            steady = nb.device_ping_steady_problem(result)
            if steady is None:
                plain += f", {result['steady_avg_ms']:.0f} ms spaced avg"
            else:
                # A spaced pass that did not answer is a reading we do not have, never a fast link.
                plain += f", steady pass {steady} (UNKNOWN)"
                unknown = True
            # Loss rides the first clause, before both trend clauses: the pane cuts
            # DEVICE PING at whole `;` clauses, and live 2026-12-12 21:25Z a loss after
            # the trends (~245 of 484 chars) never showed on the pane. Both passes count:
            # live 2026-12-13 the spaced pass dropped 2.4% (once 7.0%) while the burst
            # stayed at 0%, and a bare "0% loss" read as no drops at all. Name each pass
            # when their losses differ, or when the equal loss is non-zero (a bare
            # "N% loss" would let a reader attribute the drops to either pass); only
            # the healthy equal 0%/0% case stays short.
            if steady is None and (result["steady_loss_pct"] != result["loss_pct"]
                                    or result["loss_pct"]):
                plain += (f", {result['loss_pct']:.0f}% loss burst, "
                          f"{result['steady_loss_pct']:.0f}% loss spaced out")
            else:
                plain += f", {result['loss_pct']:.0f}% loss"
            if moved:
                plain += f", {moved}"
            # A lossy device also gets its router place (band and signal): strong signal plus loss
            # is the device's own Wi-Fi, while a weak one is distance, and a device sharing 2.4 GHz
            # is a different story from one alone on 5 GHz. Only when lossy: a healthy device's
            # clause must stay short so all four survive the pane cut. UNKNOWN place is named, never
            # dropped, because a missing router read is not evidence of a good link.
            if result["loss_pct"] or result.get("steady_loss_pct"):
                radio = result.get("radio")
                plain += f" ({radio} from router)" if isinstance(radio, str) and radio != "UNKNOWN" \
                    else " (band UNKNOWN: no fresh router read)"
            # Day-scale loss history rides every answered device, not only a lossy
            # row: a clean pass between 70% ones would otherwise drop the day median
            # and read as recovery (live 2026-12-27 the iPad read 58% median over 24 h
            # between clean passes). Healthy devices return None, keeping their clause short.
            history = device_loss_history_text(rows, name, now)
            if history:
                plain += f", {history}"
            peer = same_band_peer_text(rows, name, result, now)
            if peer:
                plain += f", {peer}"
            # Oscillating echo loss: clean passes reset the trailing session and pull
            # the medians down, so a single row can read "0% loss" while half the recent
            # spaced passes were lossy (live 2026-12-27 the iPad at 70%+ for hours). Name
            # the same condition checks/network-care.py signals, on clean and lossy rows
            # alike; the narrow pane keeps only a compact "lossy 6/12" form.
            intermittent = nb.device_intermittent_steady_loss(rows, name, now)
            if intermittent[0] is not None:
                _, lossy_n, window_n, _ = intermittent
                plain += f", lossy in {lossy_n} of the last {window_n} spaced reads"
            # Trends ride after every device's head clause, not inside it: with four
            # named devices the pane cut keeps leading clauses, so one device's
            # hour/day trends must not push the next device's reading off the pane.
            trends = []
            if steady is None:
                trend = device_steady_trend_text(rows, name, now)
                if trend:
                    trends.append(trend)
            day_trend = device_day_trend_text(rows, name, now)
            if day_trend:
                trends.append(day_trend)
            # A lossy device is the one a reader must see before a healthy one fits in the
            # same narrow row: at 80 columns live 2026-12-22 10:21Z the prefix cut kept
            # android off Wi-Fi and healthy Redmi-10, and hid iPad-Rozalia at 85/75% loss.
            if result.get("loss_pct") or result.get("steady_loss_pct") or steady is not None:
                lossy_parts.append(plain)
            else:
                healthy_parts.append(plain)
            trend_parts.extend(trends)
    parts = problem_parts + lossy_parts + healthy_parts
    status = "UNKNOWN: " if unknown else ""
    history = [h for name in sorted(devices)
               if (h := nb.device_outage_phrase(rows, name, now, paused=containment_pause))]
    hist_txt = f"; {'; '.join(history)}" if history else ""
    rhythm = [f"{name}: {line}" for name in sorted(devices)
              if (line := device_hour_rhythm_text(rows, name, now))]
    rhythm_txt = f"; {'; '.join(rhythm)}" if rhythm else ""
    trend_txt = "".join(f"; {t}" for t in trend_parts)
    return status + "; ".join(parts) + trend_txt + hist_txt + rhythm_txt + f"; read {age / 60:.0f} min ago"


def device_steady_trend(rows, name, now):
    """The last hour of spaced-pass averages for one device, oldest first, with None where the
    spaced pass did not answer. Breaks the series across a producer gap, so a timed-out probe
    reads as a missing reading rather than a calm one."""
    return nb.device_ping_steady_history(rows, name, now, horizon=DEVICE_TREND_S)


def device_steady_trend_text(rows, name, now):
    """The trend phrase for the window: a sparkline beside the newest spaced reading, and how
    many of the last hour's readings it is drawn from. Without enough answered readings it says
    so instead of drawing a pretty line from one sample."""
    series = device_steady_trend(rows, name, now)
    answered = [v for _, v, _ in series if v is not None]
    if len(answered) < 3:
        return None  # nothing honest to draw yet: the newest number on its line is still true
    values = [v for _, v, _ in series]
    return (f"spaced trend {spark(values, DEVICE_TREND_POINTS)}"
            f" ({len(answered)} of the last {len(series)} readings, max "
            f"{max(answered):.0f} ms)")



def device_day_trend(rows, name, now):
    """Day-scale spaced-pass averages for one device, oldest first, with None where the
    spaced pass did not answer. Uses a 24h gap so the full day is one series (a quiet host
    pausing for hours doesn't break the baseline)."""
    # Use a gap larger than the horizon so we don't break the series across producer pauses
    return nb.device_ping_steady_history(rows, name, now, horizon=DEVICE_DAY_TREND_S, gap=DEVICE_DAY_TREND_S + 1)


def device_day_trend_facts(rows, name, now):
    """Compute the day baseline comparison for one device's spaced pass.

    Returns a dict with keys:
    - compare: None when too few samples, else "about usual" | "slower than usual" | "much slower than usual"
    - cur: recent median (float) or None
    - base: baseline median (float) or None
    - recent_stamps: list of epoch timestamps for recent samples
    - base_stamps: list of epoch timestamps for baseline samples
    - all_samples: list of all answered samples in the day (oldest first)
    - span: span label for the whole day window
    - base_span: span label for the baseline window
    - stale: STALE note if the newest reading is old
    """
    now = time.time() if now is None else now
    series = device_day_trend(rows, name, now)
    # Filter to answered readings with timestamps
    answered = [(ts, v) for ts, v, _ in series if v is not None]
    if len(answered) < DEVICE_DAY_TREND_MIN_SAMPLES:
        return {"compare": None, "cur": None, "base": None, "recent_stamps": [],
                "base_stamps": [], "all_samples": [v for _, v in answered],
                "span": _sample_span([ts for ts, _ in answered]) if answered else "UNKNOWN",
                "base_span": "UNKNOWN", "stale": ""}

    # Split into recent and baseline (exclude recent from baseline so spike doesn't inflate it)
    answered_vals = [v for _, v in answered]
    answered_ts = [ts for ts, _ in answered]

    need = DEVICE_DAY_TREND_RECENT + DEVICE_DAY_TREND_EXCLUDE
    if len(answered_vals) >= need:
        recent_vals = answered_vals[-DEVICE_DAY_TREND_RECENT:]
        recent_ts = answered_ts[-DEVICE_DAY_TREND_RECENT:]
        base_vals = answered_vals[:-DEVICE_DAY_TREND_EXCLUDE]
        base_ts = answered_ts[:-DEVICE_DAY_TREND_EXCLUDE]
    else:
        # Not enough to exclude; baseline is all but recent
        recent_vals = answered_vals[-DEVICE_DAY_TREND_RECENT:]
        recent_ts = answered_ts[-DEVICE_DAY_TREND_RECENT:]
        base_vals = answered_vals[:-DEVICE_DAY_TREND_RECENT]
        base_ts = answered_ts[:-DEVICE_DAY_TREND_RECENT]

    cur = statistics.median(recent_vals)
    base = statistics.median(base_vals)
    ratio = cur / base if base else 1.0

    if ratio < 1.25:
        compare = "about usual"
    elif ratio < 2:
        compare = "slower than usual"
    else:
        compare = "much slower than usual"

    # Check staleness of newest reading
    stale = ""
    if answered_ts:
        newest_age = now - answered_ts[-1]
        if newest_age > STALE_S:
            stale = f" (STALE: last spaced reading {newest_age:.0f}s ago)"

    return {"cur": cur, "base": base, "compare": compare,
            "recent_stamps": recent_ts, "base_stamps": base_ts,
            "all_samples": answered_vals,
            "span": _sample_span(answered_ts),
            "base_span": _sample_span(base_ts),
            "stale": stale}


def device_day_trend_text(rows, name, now):
    """The day trend phrase for the window: comparison against the day's typical, with a sparkline.

    Without enough answered readings it returns None instead of drawing a line from sparse data.
    """
    facts = device_day_trend_facts(rows, name, now)
    if facts["compare"] is None:
        return None
    # Sparkline of all answered samples across the day, bucketed
    sparkline = day_spark(facts["all_samples"], DEVICE_DAY_TREND_BUCKETS)
    return (f"day trend {sparkline} (typical {facts['base']:.0f} ms, "
            f"recent {facts['cur']:.0f} ms, {facts['compare']} over {facts['span']})"
            f"{facts['stale']}")

DEVICE_HOUR_MIN_ROWS = 24  # fewer per-device rows than this in a day: no honest hour pattern yet


def device_hour_rhythm_text(rows, name, now):
    """When one device answers, by UTC hour over the last 24 hours, as a 24-character strip.

    Each hour shows how many of its readings answered: a blank dot means no reading in that hour,
    a low bar means it rarely answered, a full bar means it always did. This is what lets a sleeping
    device read as "asleep at night" rather than as a flat failure. None when the log is too short.
    """
    horizon = DEVICE_DAY_TREND_S
    answered = [0] * 24
    total = [0] * 24
    for row in rows:
        if not isinstance(row, dict) or not nb._nonnegative_number(row.get("ts")):
            continue
        if row["ts"] > now or now - row["ts"] > horizon:
            continue
        result = (row.get("devices") or {}).get(name)
        if not isinstance(result, dict):
            continue  # the device was not in this row: no reading, not a silence
        hour = time.gmtime(row["ts"]).tm_hour
        total[hour] += 1
        if nb.device_ping_answered(result):
            answered[hour] += 1
    if sum(total) < DEVICE_HOUR_MIN_ROWS:
        return None
    strip = ""
    for a, t in zip(answered, total):
        if t == 0:
            strip += "·"
        else:
            strip += SPARK[min(7, int(a / t * 7.999))]
    return f"answers by UTC hour, last 24h (00 to 23): {strip}"


def _data_size(n):
    """Bytes in plain words (B/KB/MB/GB), for traffic amounts a person can judge at a glance."""
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.0f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.1f} GB"


def tunnel_traffic(reads, last):
    """Bytes the tunnel moved since the previous read that carried counters, in plain words.

    Process and link state cannot tell a carrying tunnel from one that routes nothing, so the kernel's
    own tun0 byte counters are differenced. Missing counters, or no earlier counter reading, is
    UNKNOWN, never "no traffic"; a negative delta is a recreated tun0, not a rate.
    """
    v = last.get("vpn") or {}
    rx, tx = v.get("tun0_rx_bytes"), v.get("tun0_tx_bytes")
    if not isinstance(rx, int) or not isinstance(tx, int):
        return "tun0 traffic UNKNOWN (counters not in the read)"
    prev = None
    for row in reversed(reads[:-1]):
        p = row.get("vpn") or {}
        if isinstance(p.get("tun0_rx_bytes"), int) and isinstance(p.get("tun0_tx_bytes"), int):
            prev = row
            break
    if prev is None:
        return "tun0 traffic UNKNOWN (no earlier counter read)"
    span = last["ts"] - prev["ts"]
    if span <= 0:
        return "tun0 traffic UNKNOWN (the two reads share a time)"
    p = prev["vpn"]
    moved = (rx - p["tun0_rx_bytes"]) + (tx - p["tun0_tx_bytes"])
    if moved < 0:
        return "tun0 counters restarted (tun0 recreated since the previous read)"
    when = f"{span:.0f} s" if span < 90 else f"{span / 60:.0f} min"
    if moved == 0:
        return f"nothing through tun0 in {when}"
    return f"{_data_size(moved)} through tun0 in {when}"


def vpn_line(now=None):
    """VPN (sing-box on the router) in plain words, from the newest router read that carried it.

    "Running" and "tun0 up" say the tunnel process and link exist; the byte counters say whether it
    carried anything since the previous read. Neither says which clients use it. No VPN reading at
    all, or an unreadable process list, is UNKNOWN, never a calm answer.
    """
    now = time.time() if now is None else now
    reads = [r for r in router_rows() if r.get("ok") and isinstance(r.get("vpn"), dict)]
    if not reads:
        return "UNKNOWN (no VPN reading recorded yet)"
    last = reads[-1]
    ago = now - last["ts"]
    v = last["vpn"]
    if not v.get("ps_ok"):
        proc = "sing-box UNKNOWN (process list not read)"
    else:
        proc = "sing-box running" if v.get("sing_box") else "sing-box NOT running"
    tun = {"up": "tun0 up", "down": "tun0 DOWN", "absent": "tun0 absent"}.get(v.get("tun0"), "tun0 UNKNOWN")
    moved = tunnel_traffic(reads, last) if v.get("tun0") == "up" else None
    traffic = f"; {moved}" if moved else ""
    stale = "  STALE" if ago > STALE_ROUTER_S else ""
    return f"{proc}, {tun} on the router{traffic}; read {ago:.0f} s ago{stale}"


def wifi_radio_line(now=None):
    """Wi-Fi channel and noise floor from the newest recorded router read.

    A read with no radio info is UNKNOWN, never a quiet channel; an old read is STALE. A band the
    router has (``nb.EXPECTED_BANDS``) but the newest read does not carry is named UNKNOWN, so a
    silent radio never looks like a house with one band.

    The router reports one noise figure for every radio, not one per band: live 2026-12-15 21:14Z
    ``/proc/net/wireless`` listed ra0, ra1, rax0, rax1 and apcli0 all at noise -53, and every one of
    the 405 stored reads carries the same value on both bands. Printing it beside each band read as
    two measurements and let a reader blame the 5 GHz band's own noise for its 84% garbled frames.
    So when the radios agree, the figure is named once and says it is the router's single figure;
    when they differ, each band keeps its own number, because then it is a per-band reading.
    """
    now = time.time() if now is None else now
    rows_ = router_rows()
    if not rows_:
        return "UNKNOWN (no router reading recorded yet)"
    reads = [r for r in rows_ if r.get("ok") and r.get("radios")]
    if not reads:
        return "UNKNOWN (Wi-Fi channel/noise not in the router reads)"
    last = reads[-1]
    ago = now - last["ts"]
    parts, placed, noises = [], [], []
    for radio in last["radios"]:
        if not isinstance(radio, dict):
            parts.append("UNKNOWN")
            continue
        band = radio.get("band", "?")
        ch, freq, noise = radio.get("channel"), radio.get("freq_ghz"), radio.get("noise_dbm")
        if ch is None or freq is None:
            parts.append(f"{band} GHz channel UNKNOWN")
            continue
        placed.append((band, ch, freq, noise))
        noises.append(noise)
    # The router's driver prints one noise figure for every radio (see the docstring), so an
    # inline per-band number would claim two measurements of one value.
    measured = [n for n in noises if n is not None]
    shared = measured[0] if len(measured) >= 2 and len(set(measured)) == 1 else None
    for band, ch, freq, noise in placed:
        text = f"{band} GHz ch {ch} ({freq:g} GHz)"
        if shared is None:
            text += f", noise {noise} dBm" if noise is not None else ", noise UNKNOWN"
        parts.append(text)
    named = {radio.get("band") for radio in last["radios"] if isinstance(radio, dict)}
    for band in nb.EXPECTED_BANDS:
        if band not in named:  # the row was written before a silent radio was kept: name the gap anyway
            parts.append(f"{band} GHz UNKNOWN (missing from the newest read)")
    if shared is not None:
        parts.append(f"noise {shared} dBm on every radio (the driver's one figure, not per band)")
    crowd = last.get("channel_crowd") if isinstance(last.get("channel_crowd"), dict) else {}
    if crowd:
        widths = {r.get("band"): r.get("width_mhz")
                  for r in last.get("radios") or [] if isinstance(r, dict)}
        seen = []
        for band in nb.EXPECTED_BANDS:
            entry = crowd.get(band)
            if not isinstance(entry, dict):
                continue
            n = entry.get("others")
            if n is None:
                seen.append(f"{band} GHz neighbours UNKNOWN")
                continue
            overlap = entry.get("overlap")
            width = widths.get(band)
            ch = entry.get("channel")
            if isinstance(overlap, int) and overlap != n:
                wide = f" its {width} MHz channel" if isinstance(width, int) and width > 20 else ""
                seen.append(f"{band} GHz {overlap} APs overlap{wide or f' ch {ch}'} "
                            f"({n} on ch {ch})")
            else:
                noun = "AP" if n == 1 else "APs"
                seen.append(f"{band} GHz {n} {noun} on ch {ch}")
        if seen:  # the survey sees neighbours of every network; our AP may be counted among them
            parts.append("survey sees " + ", ".join(seen))
    stale = "  STALE" if ago > STALE_ROUTER_S else ""
    return f"{'; '.join(parts)}; read {ago:.0f} s ago{stale}"


def _radio_stats(row, band):
    for radio in row.get("radios") or []:
        if isinstance(radio, dict) and radio.get("band") == band and isinstance(radio.get("stats"), dict):
            return radio["stats"]
    return None


def _radio_sends(stats):
    """Transmissions attempted, from the driver's success and fail counters; None when one is missing."""
    ok, fail = stats.get("tx_ok"), stats.get("tx_fail")
    if ok is None or fail is None:
        return None
    return ok + fail


def _radio_fail_window(reads, band, lo, hi):
    """Failed transmissions between the first and last radio read in [lo, hi]; a reboot restarts the span.

    Returns (fails, total_sends, span_seconds), or None when the window holds less than 10 min of
    counters or the counters went backwards without a reboot.
    """
    sel = [r for r in reads if lo <= r["ts"] <= hi and _radio_stats(r, band) is not None]
    if len(sel) < 2:
        return None
    start = sel[0]
    for prev, cur in zip(sel, sel[1:]):
        if cur["uptime_s"] < prev["uptime_s"]:  # the router rebooted: counters restarted from zero
            start = cur
    end = sel[-1]
    span = end["ts"] - start["ts"]
    if span < 600:
        return None
    a, b = _radio_stats(start, band), _radio_stats(end, band)
    fails, fails_before = b.get("tx_fail"), a.get("tx_fail")
    tot_a, tot_b = _radio_sends(a), _radio_sends(b)
    if fails is None or fails_before is None or tot_a is None or tot_b is None:
        return None
    delta_fail, delta_tot = fails - fails_before, tot_b - tot_a
    if delta_fail < 0 or delta_tot <= 0:
        return None
    return delta_fail, delta_tot, span


def _radio_crc_window(reads, band, lo, hi):
    """Driver RX-with-CRC share between the first and last read in [lo, hi].

    Returns (garbled, received, span_seconds), or None when the window holds less than 10 min of
    counters, a reboot restarted them, or the driver printed no rx counters. This is a separate
    receive-integrity symptom from the transmit-failure share; the counters alone do not identify
    the cause of CRC failures or establish client impact.
    """
    sel = [r for r in reads if lo <= r["ts"] <= hi and _radio_stats(r, band) is not None]
    if len(sel) < 2:
        return None
    start = sel[0]
    for prev, cur in zip(sel, sel[1:]):
        if cur["uptime_s"] < prev["uptime_s"]:  # the router rebooted: counters restarted from zero
            start = cur
    end = sel[-1]
    span = end["ts"] - start["ts"]
    if span < 600:
        return None
    a, b = _radio_stats(start, band), _radio_stats(end, band)
    crc_a, crc_b = a.get("rx_crc"), b.get("rx_crc")
    ok_a, ok_b = a.get("rx_ok"), b.get("rx_ok")
    if crc_a is None or crc_b is None or ok_a is None or ok_b is None:
        return None
    delta_crc, delta_ok = crc_b - crc_a, ok_b - ok_a
    if delta_crc < 0 or delta_ok < 0 or delta_crc + delta_ok <= 0:
        return None
    return delta_crc, delta_crc + delta_ok, span

PER_AGREE_POINTS = 0.1  # the driver prints PER to one decimal, so half a step each way


def _per_rests_on_lifetime(reads, band):
    """How the driver's PER compares with the since-boot failed-attempt share across `reads`.

    Returns (reads_compared, worst_gap_points), or None when fewer than two reads carry both
    the PER and the counters. The PER is the driver's own figure with its own averaging window;
    this only measures what it divides: a gap no wider than the printed resolution on every read
    means it is the lifetime share, a wider one means it is some shorter window.
    """
    gaps = []
    for r in reads:
        stats = _radio_stats(r, band)
        if not isinstance(stats, dict):
            continue
        total, per = _radio_sends(stats), stats.get("tx_per")
        if not total or not isinstance(per, (int, float)):
            continue
        gaps.append(abs(100.0 * stats["tx_fail"] / total - per))
    if len(gaps) < 2:
        return None
    return len(gaps), max(gaps)


def _hour_rates(reads, band, now, window, hours=WIFI_USUAL_HOURS, per_span=False):
    """A band's share (or per-second counter rate with ``per_span``) in each completed clock hour,
    newest first; partial hours skipped.

    ``window`` is the counter pair to read: ``_radio_fail_window`` for failed transmit attempts,
    ``_radio_crc_window`` for received frames that arrived garbled. Preserve holes as None so an
    unknown hour cannot join two separate runs. Require coverage across most of each hour and no
    15-minute hole between reads (the producer runs every five).
    """
    base = int(now // 3600) * 3600
    rates = []
    for hour in range(1, hours + 1):
        hi = base - (hour - 1) * 3600
        got = window(reads, band, hi - 3600, hi)
        samples = [r for r in reads if hi - 3600 <= r["ts"] <= hi
                   and _radio_stats(r, band) is not None]
        covered = (got is not None and got[2] >= 3000
                   and all(b["ts"] - a["ts"] <= 900 for a, b in zip(samples, samples[1:])))
        if covered:
            part, whole, span = got
            rates.append(part / span if per_span else 100.0 * part / whole)
        else:
            rates.append(None)
    return rates


def _hour_attempt_rates(reads, band, now, hours=WIFI_USUAL_HOURS):
    return _hour_rates(reads, band, now, _radio_fail_window, hours)


def _hour_crc_reject_rates(reads, band, now, hours=WIFI_USUAL_HOURS):
    return _hour_rates(reads, band, now, _radio_crc_window, hours, per_span=True)


BAND_CLIENT_LOSS_PCT = 5.0  # a band's clients at or under this loss are answering, not failing


def _band_clients_healthy(band, now):
    """Whether every household client the newest device read places on `band` answered cleanly.

    True only with a newest device read that names clients on the band and each of them answered
    with at most BAND_CLIENT_LOSS_PCT loss; False when the read is missing, the band has no client,
    or any client on it is lossy or silent. It is the evidence a reader weighs beside a high
    receive-CRC share, which counts frames from every network on the channel, not just ours.
    """
    try:
        rows = nb.read_device_ping_rows(DEVICES_LOG)
    except (OSError, ValueError):
        return False
    devices, _age, problem = nb.device_ping_sample(rows, now)
    if problem:
        return False
    placed = 0
    for result in devices.values():
        radio = result.get("radio") if isinstance(result, dict) else None
        if not isinstance(radio, str) or not radio.startswith(band + " GHz"):
            continue  # a band UNKNOWN in the router read is not evidence either way
        placed += 1
        if (nb.device_ping_plain_problem(result) is not None
                or not isinstance(result.get("loss_pct"), (int, float))
                or result["loss_pct"] > BAND_CLIENT_LOSS_PCT):
            return False
    return placed > 0


def _wifi_severity(rate, usual):
    """0 = about usual, 1 = worse, 2 = much worse; a higher severity also clears a lower bar."""
    if rate >= usual * WIFI_MUCH_RATIO and rate - usual >= WIFI_MUCH_PP:
        return 2
    if rate >= usual * WIFI_WORSE_RATIO and rate - usual >= WIFI_WORSE_PP:
        return 1
    return 0


def _wifi_crc_rate_severity(rate, usual):
    """Severity for a rejected-frame rate (frames/s), where the share thresholds cannot apply.

    The RX-CRC share fell as the band's good traffic rose (r = -0.69 over 249 ten-minute buckets:
    network/wifi-crc-volume-2026-12-19.md), so a quiet hour lifted the share without the radio
    rejecting more frames. Compare the rejected rate, not the share, to judge whether it got worse.
    """
    if rate <= usual:
        return 0
    if not usual:
        return 2 if rate >= WIFI_CRC_RATE_MIN_S else 0
    ratio = rate / usual
    if ratio >= WIFI_CRC_RATE_MUCH:
        return 2
    if ratio >= WIFI_CRC_RATE_RATIO:
        return 1
    return 0


def _rested_before(older, before, severity=_wifi_severity):
    """Whether enough of the hours behind a run sat at the baseline to call it the band's normal.

    The baseline is the median of those hours, so half of them are at or under it by definition.
    On a band that swings (5 GHz receive share, 2026-12-13: hours from 19% to 88%), the median
    can be one quiet hour while the rest of the day runs far above it, and "much worse than
    usual (usual 11.8%)" sends a reader to wait for a normal that never was. Require the
    baseline to be the band's typical hour, not its quietest: at least half of the hours at or
    under one severity step of it, and enough hours to have a median at all. A band that really
    rested there clears that easily; a swinging band has one quiet hour among hours twice as
    high.
    """
    if len(older) < WIFI_USUAL_MIN_HOURS:
        return False
    near = sum(1 for hour in older if not severity(hour, before))
    return near * 2 >= len(older)


def _wifi_run_baseline(earlier, lifetime, severity=_wifi_severity):
    """A 'usual' share the newest bad run cannot define, and how long that run is.

    A trailing median includes the very hours being flagged: once a bad run fills half the
    window the median becomes the bad rate and the flag quietly vanishes while the radio is
    still busy. Look for the longest newest run whose every hour is worse than the median of
    the hours before it, and take that earlier median as the baseline -- but only when the
    band really rested there: on a band whose hours swing from quiet to busy all day (5 GHz
    receive share: 19-88% in 24 h) the median of the hours before a run is one quiet hour,
    not a normal, and a run found behind it says nothing a reader can act on. When no calm
    hour is left in the window, use the lifetime since-boot share instead: thirteen days of
    counter history cannot be captured by one bad day. Returns (baseline, run_hours,
    used_lifetime): run_hours is the newest run's length, 0 when the baseline is the plain
    median. A hole breaks the reported duration in the caller but must not hide a long bad
    run behind its own baseline.
    """
    known = [hour for hour in earlier if hour is not None]
    if len(known) < WIFI_USUAL_MIN_HOURS:
        return None, 0, False
    # Known hours still inform the baseline; only the duration requires continuity.
    n = len(known)
    for split in range(n, WIFI_BASELINE_RUN_MIN - 1, -1):
        older = known[split:]
        before = lifetime if split == n else statistics.median(older) if older else None
        if before is None or not all(severity(h, before) for h in known[:split]):
            continue
        if split < n and not _rested_before(older, before, severity):
            continue
        return before, split, split == n
    return statistics.median(known), 0, False


def wifi_usuality(rate, earlier, lifetime=None, unit="%", severity=_wifi_severity):
    """Plain words for a band's last-hour failed-attempt share against its own completed hours.

    The rate counts retries, so this is a symptom, not a diagnosis: it says the radio is working
    harder than it usually does, which is what a person notices as a slow connection. The baseline
    is taken from the hours before a sustained bad run, so a long problem cannot make its own
    "usual" and then disappear; when no calm hour is left, the lifetime since-boot share
    is used and named. When the current hour clears a bar, the phrase also counts the consecutive
    completed hours that cleared the same bar, so a five-hour problem does not read like a fresh
    blip. A hole or a quiet hour stops the count; the rolling hour is never counted as a completed
    one.
    """
    usual, run_hours, used_lifetime = _wifi_run_baseline(earlier, lifetime, severity)
    if usual is None:
        return ", no usual yet"
    since_boot = " since boot" if used_lifetime else ""
    level = severity(rate, usual)
    if not level:
        return ", about usual"
    hours = 0
    for past in earlier:  # newest completed hour first
        if past is None or not severity(past, usual):  # a hole or calm hour stops the run
            break
        hours += 1
    span = f" {hours}h+" if hours else ""
    # Short labels: at 80 columns the band row has about 30 chars left after the rate,
    # and the old "worse than usual for at least 2 h (usual 5.0%)" was 45, so the
    # verdict was cut exactly when it mattered (live 2026-12-14 09:13Z). Measured this
    # wake: "worse than usual 2h+ (usual 12.9%)" (35) is cut, while "worse 2h+
    # (usual 12.9%)" (26) and "much worse 24h+ (usual 12.9%)" (32) survive; the
    # parenthetical keeps the comparison, and "+" means at least (whole hours only).
    label = "much worse" if level == 2 else "worse"
    # A baseline found behind a long run is the level the band rested at before it, not a steady
    # state: live 2026-12-13 18:37Z the 5 GHz receive share was 76% against a baseline of one
    # quiet hour (11.8%) while its other 20 hours ran 19-88%, so a reader of "much worse than
    # usual" would wait for a return to normal that never was the normal. The run length counts
    # known hours only (holes are skipped), so it says "at least", and the median beside it is
    # the 24 h level a reader can compare with the usual figure.
    # The run note is its own clause, not part of the verdict's parenthetical: _value_first
    # cuts at clause boundaries, so a 100-char parenthetical made the whole verdict clause
    # too wide and it was dropped at 80 and 120 columns (live 2026-12-24 23:34Z, the
    # 5 GHz row read "24.2% last 52 min, 10.5% failed since boot" with no "much worse").
    # Beside the short verdict it is ordinary detail and can go first.
    if run_hours:
        spread = [h for h in earlier if h is not None]
        ran = hours or run_hours  # a hole ends the unbroken claim: never say "at least 10 h" beside "3h+"
        since = (f", the band has run above it for at least {ran} h, "
                 f"median of {len(spread)} measured hours {statistics.median(spread):.1f}{unit}")
    else:
        since = ""
    return f", {label}{span} (usual {usual:.1f}{unit}{since_boot}){since}"


def wifi_quality_state(now=None, rows=None):
    """Detect a sustained band retry degradation from the recorded transmit counters.

    Returns (code, message): 0 GREEN, 2 RED, 3 UNKNOWN. The signal fires when the newest
    completed run of hours above usual (worse or much worse than the rested baseline; a
    hole or calm hour breaks it) contains a `much worse` hour (_wifi_severity level 2),
    at least two hours long, and the current rolling hour is still worse; or the current
    hour is itself much worse after one completed much-worse hour. Once armed, it stays
    RED while the current rolling hour is still worse and clears on a calm hour, so a
    sustained run does not blink GREEN when its rolling hour dips under the much-worse bar
    (live 2026-12-25 04:34Z). This is the revisit trigger recorded in docs/network-gaps.md
    on 2026-11-20; until 2026-12-24 no such run had occurred, and the 5 GHz band started
    one around 12-24 13Z. A single bad hour, a band that merely looks busy against a quiet
    median, and a band with no rested baseline (no usual yet) stay GREEN; the rate counts
    retries, so this says the radio is working harder than usual, not why. Missing, stale
    or incomplete counters are UNKNOWN, never calm.
    """
    now = time.time() if now is None else now
    reads = router_rows() if rows is None else rows
    reads = [r for r in reads if isinstance(r, dict) and r.get("ok")
             and isinstance(r.get("radios"), list) and r.get("uptime_s") is not None
             and any(isinstance(radio, dict) and isinstance(radio.get("stats"), dict)
                     for radio in r["radios"])]
    if not reads:
        return 3, "network-care: no Wi-Fi transmission counters in the router reads"
    last = reads[-1]
    ago = now - last["ts"]
    if ago > STALE_ROUTER_S:
        return 3, (f"network-care: newest Wi-Fi transmission counters are "
                   f"{ago / 60:.0f} min old")
    unknown, alarming, calm = [], [], []
    seen = set()
    for radio in last["radios"]:
        if not isinstance(radio, dict):
            continue
        band = radio.get("band", "?")
        seen.add(band)
        stats = radio.get("stats")
        total = _radio_sends(stats) if isinstance(stats, dict) else None
        if not total:
            unknown.append(f"{band} GHz transmission counters missing from the newest read")
            continue
        lifetime = 100.0 * stats["tx_fail"] / total
        hourly = _hour_attempt_rates(reads, band, now)
        usual, _run_hours, used_lifetime = _wifi_run_baseline(hourly, lifetime)
        got = _radio_fail_window(reads, band, now - 3600, now)
        if got is None:
            unknown.append(f"{band} GHz last hour UNKNOWN")
            continue
        fails, sends, span = got
        rate = 100.0 * fails / sends
        if usual is None:
            calm.append(f"{band} GHz {rate:.1f}% last {span / 60:.0f} min, no usual yet")
            continue
        level = _wifi_severity(rate, usual)
        # Count the newest completed run of hours above usual (worse or much worse; a hole or
        # a calm hour breaks it) and how many of those hours were much worse. Hysteresis: once
        # that run holds a much-worse hour and at least two elevated hours (or the current hour
        # is itself much worse), RED stays on while the rolling hour is still merely worse,
        # instead of clearing the moment it dips just under the much-worse bar (live
        # 2026-12-25 04:34Z: 19.2% vs usual 9.4% after a completed 21.2% hour read GREEN).
        # A calm current hour still clears it, and one bad current hour with no completed bad
        # hour stays GREEN.
        run = 0
        much_in_run = 0
        for past in hourly:
            if past is None:
                break
            past_level = _wifi_severity(past, usual)
            if past_level == 0:
                break
            run += 1
            if past_level == 2:
                much_in_run += 1
        sustained = much_in_run >= 1 and (level == 2 or (level >= 1 and run >= 2))
        # Duration is the unbroken run: a hole or calm hour stops it, exactly as the window's
        # wifi_usuality counts. run_hours from _wifi_run_baseline bridges holes for the baseline
        # and must not extend the claim; live 2026-12-25 05:25Z a 49-min hole three hours back
        # made the signal say "for 15h+" while the window said "worse 3h+".
        hours = run
        since_boot = " since boot" if used_lifetime else ""
        if sustained:
            word = "much worse" if level == 2 else "worse"
            alarming.append(
                f"{band} GHz {rate:.1f}% last {span / 60:.0f} min, {word} than "
                f"usual {usual:.1f}%{since_boot} for {hours}h+")
        else:
            word = "much worse" if level == 2 else ("worse" if level == 1 else "about usual")
            span_txt = f" {run}h+" if run else ""
            calm.append(f"{band} GHz {rate:.1f}% last {span / 60:.0f} min, {word}{span_txt} "
                        f"(usual {usual:.1f}%{since_boot})")
    for band in nb.EXPECTED_BANDS:
        if band not in seen:
            unknown.append(f"{band} GHz transmission counters missing from the newest read")
    if alarming:
        return 2, ("network-care: Wi-Fi quality RED: " + "; ".join(
            alarming + calm + unknown))
    if unknown:
        return 3, ("network-care: Wi-Fi quality UNKNOWN: "
                   + "; ".join(unknown + calm))
    if not calm:
        return 3, "network-care: the router read carried no usable transmission counters"
    return 0, "network-care: Wi-Fi quality GREEN (" + "; ".join(calm) + ")"


def wifi_quality_line(now=None):
    """Share of Wi-Fi transmissions that failed, and the driver's own error rate, from the recorded
    per-radio ``iwpriv ... stat`` counters.

    Read from the recorded per-radio counters, one line per band so each fits the window. A read
    without the counters, or a stale newest read, is UNKNOWN; a band whose counters are missing from
    the newest read is named as UNKNOWN rather than dropped; a rate is shown only when two reads an
    hour or less apart bracket it. The driver's own PER is shown when the newest read carries it
    (older rows do not): the attempts figure counts retries, so a person needs the driver's own
    frame-error number next to it to tell a retrying radio from a broken one. That PER cannot be
    reproduced from the counters printed beside it (2.4 GHz: 14.5% failed attempts against PER 3.4%;
    receive side 15.7% CRC against PER 0.7%), so its population and averaging window are the driver's
    own and are not measured here: the trailing clause says the averaging window is unknown instead
    of claiming a period. When the newest read carries no PER the clause says UNKNOWN instead of
    vanishing: an absent number must not read as a quiet radio. A band the router has
    (``nb.EXPECTED_BANDS``) but the newest read does not carry is named UNKNOWN for the same reason:
    a silent radio must not leave a calm one-band line behind.
    """
    now = time.time() if now is None else now
    reads = [r for r in router_rows() if r.get("ok") and isinstance(r.get("radios"), list)
             and r.get("uptime_s") is not None
             and any(isinstance(radio, dict) and isinstance(radio.get("stats"), dict)
                     for radio in r["radios"])]
    if not reads:
        return "UNKNOWN (no Wi-Fi transmission counters in the router reads)"
    last = reads[-1]
    ago = now - last["ts"]
    if ago > STALE_ROUTER_S:
        return f"UNKNOWN (newest Wi-Fi transmission counters are {ago / 60:.0f} min old)  STALE"
    parts = []
    per_seen = False
    per_worst: tuple[int, float] | None = None  # the least-matching band's (reads, worst gap)
    for radio in last["radios"]:
        if not isinstance(radio, dict):
            continue
        band = radio.get("band", "?")
        stats = radio.get("stats")
        total = _radio_sends(stats) if isinstance(stats, dict) else None
        per = stats.get("tx_per") if isinstance(stats, dict) else None
        per_check: tuple[int, float] | None = None
        if not total:
            parts.append(f"{band} GHz transmission counters UNKNOWN (missing from the newest read)")
            continue
        lifetime = 100.0 * stats["tx_fail"] / total
        # The last hour first, then its usual comparison, and the since-boot share last:
        # a narrow pane cuts the row by clause length, and the 30-char lifetime clause
        # used to outrank both the hour rate and the 49-char verdict, so 80 columns
        # showed "12.3% of attempts failed since boot …" while "worse than usual for at
        # least 2 h" was dropped (live 2026-12-14 09:13Z). The hour is what changed;
        # the lifetime is the context.
        text = f"{band} GHz"
        got = _radio_fail_window(reads, band, now - 3600, now)
        if got is None:
            text += " last hour UNKNOWN"
        else:
            fails, sends, span = got
            rate = 100.0 * fails / sends
            attempt_rate = sends / span  # transmit attempts per second the share divides
            tries_txt = f"{attempt_rate:.1f}" if attempt_rate < 10 else f"{attempt_rate:.0f}"
            text += f" {rate:.1f}% last {span / 60:.0f} min"
            text += wifi_usuality(rate, _hour_attempt_rates(reads, band, now), lifetime)
            # The share divides failures by attempts, so a radio that goes quiet can fall to
            # "about usual" with less traffic instead of less trouble: live 2026-12-25 01Z the
            # 5 GHz failed share fell from ~21% to 9.5% in the same hour its successful
            # transmissions fell from ~4700 to 164 per minute. The attempt rate (keys the
            # denominator the share divides) rides after the verdict so a narrow pane keeps the
            # verdict first, and as its own short clause so it still fits where the longer
            # clauses do not.
            text += f", {tries_txt} sends/s"
        # Short form: at 80 columns the hour+verdict leaves ~13 chars, and the
        # 30-char "of attempts failed" was dropped whole live (2026-12-14
        # 12:36Z: 2.4 GHz kept "worse (usual 12.5%)" but lost its 12.5%
        # since-boot share while the calm 5 GHz row kept it). "4.5% failed
        # since boot" (21) fits beside a short verdict; "% failed" still
        # names the attempts the rate counts.
        text += f", {lifetime:.1f}% failed since boot"

        garbled = _radio_crc_window(reads, band, now - 3600, now)
        if garbled is None:
            text += "; received frames with errors UNKNOWN"
        else:
            crc, received, _span = garbled
            share = 100.0 * crc / received
            boot_s = last.get("uptime_s")
            lifetime_rx_rate = stats["rx_crc"] / boot_s \
                if isinstance(stats.get("rx_crc"), (int, float)) \
                and isinstance(boot_s, (int, float)) and boot_s > 0 else None
            # This counts every frame the radio rejected on receive, neighbours' included, so a
            # high share is not by itself the household's retry rate (network/wifi-crc-5ghz-2026-12-19-0045.md:
            # 5 GHz at 85% while its clients answered cleanly). Say what it counts, and when the
            # band's own clients are answering, that is the evidence a reader should weigh beside it.
            # The share is a ratio and the band's own good traffic moves it: over 249 ten-minute
            # buckets it tracked the received-frames rate (r = -0.69), so the rejected rate rides
            # beside it, and the "worse than usual" judgement compares that rejected rate against
            # its own hourly rate rather than the share: a quiet hour raises the share without the
            # radio rejecting more frames (network/wifi-crc-volume-2026-12-19.md).
            rate = crc / _span  # at least 10 min of counters, so this is frames per second
            rate_txt = f"{rate:.1f}" if rate < 1 else f"{rate:.0f}"  # never print a real rate as 0
            text += f"; received frames with errors {share:.1f}% last hour ({rate_txt}/s rejected)"
            text += wifi_usuality(rate, _hour_crc_reject_rates(reads, band, now),
                                  lifetime_rx_rate, unit="/s", severity=_wifi_crc_rate_severity)
            if _band_clients_healthy(band, now):
                text += ", but this band's clients answer"
        if isinstance(per, (int, float)):
            text += f"; sent-frame failure rate (radio driver) {per:.1f}%"
            per_seen = True
            per_check = _per_rests_on_lifetime(reads, band)
            if per_check is not None and (per_worst is None or per_check[1] > per_worst[1]):
                per_worst = per_check
        else:
            text += "; sent-frame failure rate (radio driver) UNKNOWN"
        parts.append(text)
    named = {radio.get("band") for radio in last["radios"] if isinstance(radio, dict)}
    for band in nb.EXPECTED_BANDS:
        if band not in named:  # a row from before a silent radio was kept: name the gap, never hide it
            parts.append(f"{band} GHz transmission counters UNKNOWN (radio missing from the newest read)")
    if not parts:
        return "UNKNOWN (the router read carried no transmission counters)"
    temps = [(r.get("stats") or {}).get("temp_c") for r in last["radios"] if isinstance(r, dict)]
    temps = [t for t in temps if isinstance(t, int)]
    tail = [f"radio {max(temps)} C" if temps else "radio temperature UNKNOWN"]
    if per_seen:
        if per_worst is not None and per_worst[1] <= PER_AGREE_POINTS:
            tail.append(f"sent-frame failure rate (radio driver) rests on lifetime attempts "
                        f"(within {PER_AGREE_POINTS:g} "
                        f"pt of the since-boot share on {per_worst[0]} reads), its averaging "
                        f"window unknown")
        else:
            tail.append("sent-frame failure rate (radio driver) averaging window unknown")
    tail.append(f"read {ago:.0f} s ago")
    return "\n".join(parts + ["; ".join(tail)])


def _wan_drops(reads, lo, hi):
    """Receive drops between the first and last WAN read in [lo, hi]; a reboot restarts the span.

    Returns (drops, span_seconds), or None when the window holds less than 10 min of counters.
    """
    sel = [r for r in reads if lo <= r["ts"] <= hi]
    if len(sel) < 2:
        return None
    start = sel[0]
    for prev, cur in zip(sel, sel[1:]):
        if cur["uptime_s"] < prev["uptime_s"]:  # the router rebooted: counters restarted from zero
            start = cur
    end = sel[-1]
    span = end["ts"] - start["ts"]
    if span < 600:
        return None
    drops = end["uplink"]["rx_dropped"] - start["uplink"]["rx_dropped"]
    if drops < 0:
        return None
    return drops, span

def _drop_share(reads, now):
    """Received drops as a share of the WAN packets received over the last hour, or UNKNOWN.

    Scale for the drop count beside it: a few hundred drops an hour is a rounding error against
    millions of packets and a real loss against thousands. Both counters are cumulative since
    boot, so each is stepped across reads carrying both counters, and a reboot inside the
    window restarts the span for both. Older reads have no rx_packets: the share is taken over
    the packet-carrying reads only (still UNKNOWN when fewer than two, or their span is under
    10 min), never assumed small, and a straddling read pair across a reboot is not differenced.
    """
    sel = [r for r in reads if now - 3600 <= r["ts"] <= now]
    if len(sel) < 2:
        return "share UNKNOWN: too few reads"
    start = sel[0]
    for prev, cur in zip(sel, sel[1:]):
        if cur["uptime_s"] < prev["uptime_s"]:
            start = cur
    carrying = [r for r in sel if r["ts"] >= start["ts"]
                and isinstance((r.get("wan_link") or {}).get("rx_packets"), int)
                and isinstance((r.get("uplink") or {}).get("rx_dropped"), int)]
    if len(carrying) < 2:
        return "share UNKNOWN: packets not recorded"
    start, end = carrying[0], carrying[-1]
    if end["ts"] - start["ts"] < 600:
        return "share UNKNOWN: under 10 min of counters"
    pkts = [(r.get("wan_link") or {}).get("rx_packets") for r in (start, end)]
    drops = [r["uplink"].get("rx_dropped") for r in (start, end)]
    if None in pkts or None in drops:
        return "share UNKNOWN: packets not recorded"
    d_pkts, d_drops = pkts[1] - pkts[0], drops[1] - drops[0]
    if d_pkts <= 0 or d_drops < 0:
        return "share UNKNOWN: counters did not rise"
    share = 100.0 * d_drops / (d_pkts + d_drops)
    return f"{share:.1f}% of rx packets" if share >= 0.1 else f"{share:.2g}% of rx packets"

def uplink_trend_phrase(reads, now):
    """Plain comparison of this hour's drop rate with the six hours before it."""
    earlier = []
    for h in range(1, 7):
        got = _wan_drops(reads, now - (h + 1) * 3600, now - h * 3600)
        if got is not None:
            earlier.append(got[0] * 3600 / got[1])
    if len(earlier) < 3:
        return "no comparison (fewer than 3 earlier hours of counters)"
    earlier.sort()
    med = earlier[len(earlier) // 2]
    cur = _wan_drops(reads, now - 3600, now)
    rate = cur[0] * 3600 / cur[1]
    lo_txt, hi_txt = f"{earlier[0]:.0f}", f"{earlier[-1]:.0f}"
    if rate > 1.25 * med:
        return f"higher than the {len(earlier)} earlier hours (median {med:.0f} per hour)"
    if rate < 0.75 * med:
        return f"lower than the {len(earlier)} earlier hours (median {med:.0f} per hour)"
    return f"about the same as the {len(earlier)} earlier hours ({lo_txt} to {hi_txt} per hour)"


def uplink_rate_line(now=None):
    """Receive drops on the WAN link, from recorded counters, with a trend clause and the read's age.

    The line stays computable for up to an hour after the router producer stops writing, so without
    an age and a STALE mark a dead producer's last hour reads as a calm, current trend beside lines
    that do name their age. The newest read in the window is the one that ages.
    A count is not a verdict: 355 drops an hour reads as alarming or as nothing until it has a
    scale. The same read's rx_packets gives it one -- "0.02% of the packets received" -- and when
    the packets were not recorded the share is UNKNOWN, never assumed small.
    """
    now = time.time() if now is None else now
    reads = [r for r in router_rows() if r.get("ok") and r.get("uplink") and r.get("uptime_s") is not None]
    recent = [r for r in reads if now - r["ts"] <= 3600]
    if len(recent) < 2:
        return "UNKNOWN (fewer than two WAN counter reads in the last hour)"
    got = _wan_drops(reads, now - 3600, now)
    if got is None:
        return ("UNKNOWN (no usable WAN counters in the last hour: under 10 min since the last router "
                "boot, or the counter fell without a reboot)")
    drops, span = got
    ago = now - recent[-1]["ts"]
    stale = "  STALE" if ago > STALE_ROUTER_S else ""
    newest = max(reads, key=lambda r: r["ts"])
    boot_txt = ""
    if newest["uplink"].get("rx_dropped") is not None and newest["uptime_s"] >= 3600:
        since_boot = newest["uplink"]["rx_dropped"] * 3600 / newest["uptime_s"]
        boot_txt = f"; average since the router last booted about {since_boot:.0f} per hour"
    return (f"{drops} receive drops in the last {span / 60:.0f} min "
            f"(about {drops * 3600 / span:.0f} per hour, {_drop_share(reads, now)}), "
            f"{uplink_trend_phrase(reads, now)}"
            f"{boot_txt}; read {ago:.0f} s ago{stale}")


def tcp_retrans_line(now=None):
    """Share of the router's TCP segments that were retransmissions in the last hour, from recorded counters.

    A link can report zero errors while most of what TCP sends is sent again; this is the number that
    separates "the cable is fine" from "the path is fine". Both counters are since-boot kernel values,
    so the share is taken over their steps between the first and last read in the hour; a reboot
    restarts the span. Under 10 min of counters, or a read without the TCP section, is UNKNOWN, never
    a quiet 0%.
    """
    now = time.time() if now is None else now
    reads = [r for r in router_rows()
             if r.get("ok") and isinstance(r.get("tcp"), dict) and r.get("uptime_s") is not None]
    sel = [r for r in reads if now - r["ts"] <= 3600]
    if len(sel) < 2:
        return "UNKNOWN (fewer than two TCP counter reads in the last hour)"
    start = sel[0]
    for prev, cur in zip(sel, sel[1:]):
        d_out = cur["tcp"]["out_segs"] - prev["tcp"]["out_segs"]
        d_ret = cur["tcp"]["retrans_segs"] - prev["tcp"]["retrans_segs"]
        # A reboot, a counter that goes backwards, or a step with more retransmissions than sends
        # (two counter scales mixed) restarts the span: the reads before it are not this one's.
        if cur["uptime_s"] < prev["uptime_s"] or d_out < 0 or d_ret < 0 or d_ret > d_out:
            start = cur
    end = sel[-1]
    span = end["ts"] - start["ts"]
    if span < 600:
        return "UNKNOWN (under 10 min of TCP counters since the last router boot or counter reset)"
    outs = end["tcp"]["out_segs"] - start["tcp"]["out_segs"]
    retrans = end["tcp"]["retrans_segs"] - start["tcp"]["retrans_segs"]
    if outs <= 0 or retrans < 0:
        return "UNKNOWN (the TCP counters did not rise over the last hour)"
    share = 100.0 * retrans / (outs + retrans)
    share_txt = f"{share:.0f}%" if share >= 1 else f"{share:.2g}%"
    ago = now - end["ts"]
    stale = "  STALE" if ago > STALE_ROUTER_S else ""
    usuality = tcp_retrans_usuality(share, _hour_retrans_rates(reads, now))
    coinciding = tcp_retrans_correlated_client(reads, start, end, usuality)
    return (f"{share_txt} of TCP segments sent in the last {span / 60:.0f} min were retransmissions "
            f"({retrans} of {outs + retrans}){usuality}{coinciding}; "
            f"read {ago:.0f} s ago{stale}")


TCP_USUAL_HOURS = 6        # completed hours the retransmission "usual" share is taken from
TCP_USUAL_MIN_HOURS = 3    # fewer complete hours than this and there is no usual yet
TCP_WORSE_RATIO = 2.0       # twice the usual share ...
TCP_WORSE_PP = 1.0         # ... and at least one point above it
TCP_HIGHER_RATIO = 4.0      # a share this many times the usual is named even under the alarm floor


def _retrans_share(reads, lo, hi):
    """Retransmission share over the counter steps inside [lo, hi], or None without 10 min of them.

    A reboot, or any counter that goes backwards, restarts the span as in tcp_retrans_line: a share
    taken across a reset would mix two counter scales into one meaningless number. The start is the
    last read before the newest read's continuous run, so one reset inside the hour is enough.
    """
    sel = [r for r in reads if lo <= r["ts"] <= hi]
    if len(sel) < 2:
        return None
    start = sel[0]
    for prev, cur in zip(sel, sel[1:]):
        d_out = cur["tcp"]["out_segs"] - prev["tcp"]["out_segs"]
        d_ret = cur["tcp"]["retrans_segs"] - prev["tcp"]["retrans_segs"]
        # A retransmission is itself a sent segment, so a step with more retransmissions than
        # sends mixes two counter scales (the old positional decode did): never a step.
        if cur["uptime_s"] < prev["uptime_s"] or d_out < 0 or d_ret < 0 or d_ret > d_out:
            start = cur
    span = sel[-1]["ts"] - start["ts"]
    if span < 600:
        return None
    outs = sel[-1]["tcp"]["out_segs"] - start["tcp"]["out_segs"]
    retrans = sel[-1]["tcp"]["retrans_segs"] - start["tcp"]["retrans_segs"]
    if outs <= 0 or retrans < 0:
        return None
    return 100.0 * retrans / (outs + retrans)


def _hour_retrans_rates(reads, now, hours=TCP_USUAL_HOURS):
    """Retransmission share in each completed clock hour, newest first; a hole stays None.

    The hour is only counted with reads across most of it and no 15-minute hole between them
    (the producer runs every five minutes), so a paused producer cannot read as a calm hour.
    """
    base = int(now // 3600) * 3600
    rates = []
    for hour in range(1, hours + 1):
        hi = base - (hour - 1) * 3600
        samples = [r for r in reads if hi - 3600 <= r["ts"] <= hi]
        covered = (samples and samples[-1]["ts"] - samples[0]["ts"] >= 3000
                   and all(b["ts"] - a["ts"] <= 900 for a, b in zip(samples, samples[1:])))
        rates.append(_retrans_share(reads, hi - 3600, hi) if covered else None)
    # The newest completed hour can be short when the producer paused across its start: the share
    # over the last hour of reads (the same window the line reports) is the honest stand-in.
    if rates and rates[0] is None:
        rates[0] = _retrans_share(reads, now - 3600, now)
    return rates


def tcp_retrans_usuality(share, earlier):
    """Plain words for this hour's retransmission share against the hours before it.

    A bare percentage cannot say whether 2% is a quiet network or a rising path: the share was
    below 0.1% for hours before it climbed. The usual is the median of the earlier completed hours,
    and a higher share must also clear a points floor so a quiet hour's noise is not an alarm.
    """
    known = [h for h in earlier if h is not None]
    if len(known) < TCP_USUAL_MIN_HOURS:
        return ", no usual yet"
    usual = statistics.median(known)
    if share >= TCP_WORSE_RATIO * usual and share - usual >= TCP_WORSE_PP:
        return f", worse than usual (usual {usual:.2g}% over {len(known)} earlier hours)"
    if share >= TCP_HIGHER_RATIO * usual:
        # The points floor keeps a small share from being an alarm, but "about usual" beside a
        # number many times the usual reads as a contradiction: name the rise without the alarm.
        return (f", higher than usual but under the alarm floor "
                f"(usual {usual:.2g}% over {len(known)} earlier hours)")
    return f", about usual ({usual:.2g}% over {len(known)} earlier hours)"


def tcp_retrans_correlated_client(reads, start, end, usuality):
    """Extra-client wording for a worse-than-usual retransmission hour, or "".

    Only on a "worse than usual" hour: one client name present in at least 80% of the
    shown span's reads but in at most 20% of the reads in the six hours before the
    span. Client names are evidence recorded by the router, not a cause: this says
    the high hour coincided with that client, never that it caused the retransmissions.
    """
    if "worse than usual" not in usuality:
        return ""
    span_reads = [r for r in reads if start["ts"] <= r["ts"] <= end["ts"]]
    earlier_reads = [r for r in reads if end["ts"] - 6 * 3600 <= r["ts"] < start["ts"]]
    if len(span_reads) < 3 or len(earlier_reads) < 3:
        return ""
    def present(rows_, name):
        return sum(1 for r in rows_ if any(
            isinstance(c, dict) and c.get("name") == name for c in (r.get("clients") or [])))
    names = {c.get("name") for r in span_reads for c in (r.get("clients") or [])
             if isinstance(c, dict) and c.get("name")}
    for name in sorted(names):
        in_span = present(span_reads, name)
        if in_span / len(span_reads) >= 0.8 and present(earlier_reads, name) / len(earlier_reads) <= 0.2:
            return f", coinciding with {name} present"
    return ""


def gateway_line(data):
    cur = (data[-1].get("gateway") if data else None) or {}
    vals = [((r.get("gateway") or {}).get("avg_ms")) for r in data]
    loss_rows = [(r.get("at"), (r.get("gateway") or {}).get("loss_pct")) for r in data]
    loss = [v for _, v in loss_rows]
    now = f"{cur['avg_ms']:.1f} ms" if "avg_ms" in cur else "UNKNOWN"
    lossnow = f"{cur['loss_pct']:.0f}% loss" if "loss_pct" in cur else ""
    jitnow = f"jitter {cur['jitter_ms']:.2f} ms" if "jitter_ms" in cur else "jitter UNKNOWN"
    worst = max([v for v in loss if v is not None], default=None)
    # The worst is over every loaded probe, not just the 40 in the sparkline beside it; name
    # that window so an old blip cannot read as a problem in the recent, calm sparkline.
    seen_at = [at for at, v in loss_rows if v is not None and at]
    span = ""
    if len(seen_at) >= 2:
        try:
            begin, finish = nb.utc_epoch(seen_at[0]), nb.utc_epoch(seen_at[-1])
        except (ValueError, TypeError):
            begin = finish = None
        if begin is not None and finish is not None and finish >= begin:
            span = f" (over {covered(finish - begin)})"
    return (f"  {'router (LAN)':<22}{now:>10}  {lossnow:<9} {jitnow:<17} {spark(vals)}  "
            f"worst loss {('%.0f%%' % worst) if worst is not None else 'UNKNOWN'}{span}; "
            f"{probe_sample_age(data)}")


WEB_USUAL_MIN = 60      # earlier answered page times a host needs before its usual means anything
WEB_USUAL_RATIO = 1.5   # the newest page time this many times the earlier median is named


def web_usual_clause(data, name):
    """This host's newest page time against its own usual, or '' when it is unremarkable or thin.

    USUAL judges the mean of both secure hosts, so one slow site hides behind the other's
    faster answer (live 2026-12-23 22:02Z: gstatic 1752 ms beside cloudflare 986 ms still read
    "about usual"). Each host is compared with the median of its earlier answers, the newest
    `USUAL_EXCLUDE` left out so a spike cannot set its own baseline. Only a clear rise is
    named: a host at its usual adds nothing and the row stays short.
    """
    answered = [v for v in (web_ms(r, name) for r in data) if v is not None]
    base = answered[:-USUAL_EXCLUDE]
    if len(base) < WEB_USUAL_MIN or len(answered) <= USUAL_EXCLUDE:
        return ""
    typical = statistics.median(base)
    ratio = answered[-1] / typical if typical else None
    if ratio is None or ratio < WEB_USUAL_RATIO:
        return ""
    return f"; newest {ratio:.1f}x usual {typical:.0f} ms"


def web_line(label, name, data):
    vals = [web_ms(r, name) for r in data]
    cur = vals[-1] if vals else None
    now = f"{cur:.0f} ms" if cur is not None else "UNKNOWN"
    failed = sum(1 for v in vals[-40:] if v is None)
    return (f"  {label:<22}{now:>10}  {spark(vals)}  failed in last {min(len(vals), 40)}: {failed}; "
            f"{probe_sample_age(data)}{web_usual_clause(data, name)}")


def host_busy_line(data):
    """Whether this mesh-home machine was busy when the newest probe ran, next to its web timings.

    The probe records kernel PSI `some avg10` for CPU and IO (rows from probe 0.2.0 on). A slow TLS
    handshake on a busy host is host time, not uplink time, so a slow page with a busy host is named
    as such. A row without the field (older probe, or PSI unreadable) is UNKNOWN, never "not busy".
    The busy/slow words are a reading, not a verdict on the uplink.
    """
    last = data[-1] if data else None
    if last is None:
        return "  HOST BUSY     UNKNOWN (no probe row yet)"
    a = age(last)
    stamp = f"probe {last.get('at', '?')}, {a:.0f} s old" if a is not None else "probe age UNKNOWN"
    host = last.get("host")
    cpu = host.get("cpu_some10") if isinstance(host, dict) else None
    if cpu is None:
        return f"  HOST BUSY     UNKNOWN (CPU pressure not in that probe; {stamp})"
    io_ = host.get("io_some10")
    io_txt = f", disk/IO waiting {io_:.0f}%" if io_ is not None else ", disk/IO UNKNOWN"
    text = f"CPU waiting {cpu:.0f}% of the time{io_txt}"
    best = min((v for v in (web_ms(last, n) for n in last.get("internet") or {}) if v is not None), default=None)
    if best is not None and best > SLOW_WEB_MS and cpu >= HOST_BUSY_MIN:
        text += host_slow_phrase(data)
    return f"  HOST BUSY     {text} ({stamp})"


def host_slow_phrase(data):
    """Whether this busy, slow probe is the host's doing or a coincidence, in one short clause.

    One slow probe beside a busy host proves nothing: any uplink slowdown has the same shape. The
    recorded rows can separate them by comparing the median page time of busy-host probes with
    calm-host ones, and only a clear rise (HOST_SLOW_RATIO) blames the host. A thin history says
    it cannot tell yet; a flat one says so plainly rather than implying the uplink.
    """
    busy, calm = [], []
    for r in data:
        host = r.get("host")
        cpu = host.get("cpu_some10") if isinstance(host, dict) else None
        best_ = min((v for v in (web_ms(r, n) for n in r.get("internet") or {}) if v is not None), default=None)
        if cpu is None or best_ is None:
            continue
        (busy if cpu >= HOST_BUSY_MIN else calm).append(best_)
    if len(busy) < HOST_SLOW_MIN_SAMPLES or len(calm) < HOST_SLOW_COLD_MIN:
        return "; SLOW HERE: busy host, but too few busy probes to tell if it is the cause"
    busy_med, calm_med = statistics.median(busy), statistics.median(calm)
    if calm_med > 0 and busy_med >= HOST_SLOW_RATIO * calm_med:
        return f"; SLOW HERE: busy host, pages {busy_med:.0f} ms vs {calm_med:.0f} ms calm, likely this machine"
    return f"; SLOW HERE: busy host, but pages {busy_med:.0f} ms vs {calm_med:.0f} ms calm, so not the host alone"


def dns_line(data):
    """The home resolver's lookup time, with why the connect time below can be smaller.

    The probe's curl `%{time_connect}` (the source of "reaching the site" in `phase_line`) counts name
    lookup as well as the TCP connect, while this is one separate, freshly measured lookup. A cached
    answer makes the connect's lookup far quicker, so the smaller number below is not a contradiction.

    The absolute SLOW_DNS_MS bar cannot see the usual case getting worse: on 2026-12-10 the cold lookup
    sat at ~380 ms (5x the ~70 ms usual) for minutes at a time, and three hours of ~366 ms on 12-09,
    all below it. So the newest lookup is also compared with the median of the earlier loaded rows
    (recent ones left out so the slowdown cannot set its own baseline), and a 1.5x or more increase is
    named beside the usual figure.
    """
    vals = [r.get("dns_ms") for r in data]
    now = f"{vals[-1]:.0f} ms" if vals and vals[-1] is not None else "UNKNOWN"
    note = ""
    answered = [r["dns_ms"] for r in data if r.get("dns_ms") is not None]
    base = answered[:-DNS_RECENT_EXCLUDE]
    if len(base) >= DNS_BASELINE_MIN and len(answered) > DNS_RECENT_EXCLUDE:
        typical = statistics.median(base)
        if typical and answered[-1] / typical >= DNS_SLOW_RATIO:
            note = f"; {answered[-1] / typical:.1f}x usual {typical:.0f} ms"
    tail = f"cached answers are faster{note}"
    age = probe_sample_age(data)
    prefix = f"  {'DNS lookup':<22}{now:>10}  "
    # The pane is 172 columns and a wrapped line is unreadable: try the full explanation on the full
    # sparkline, then shorter ones, then a narrower sparkline, before ever dropping the slowdown note.
    for width, explain in ((40, "the connect time below includes a lookup; "),
                           (40, "the connect below includes a lookup; "),
                           (40, "connect below includes a lookup; "), (40, ""),
                           (28, "the connect below includes a lookup; ")):
        line = f"{prefix}{spark(vals, width)}  ({explain}{tail}); {age}"
        if len(line) <= 172:
            return line
    return f"{prefix}{spark(vals, 28)}  ({tail}); {age}"


def web_sample(row):
    """Mean total time of the secure web checks in one row, or None when none answered."""
    vals = [v for v in (web_ms(row, name) for name in ("gstatic", "cloudflare")) if v is not None]
    return sum(vals) / len(vals) if vals else None


SECURE_HOSTS = ("gstatic", "cloudflare")
NIGHT_HOURS = range(0, 6)      # the household is asleep; the quiet baseline for a handshake
# The busy part of the day, 16:00-20:59 UTC, where the web checks and the handshake are structurally
# elevated. Measured on the 1440 rows loaded at 2026-11-20 17:20Z: web-sample medians 609/671/562 ms
# at 16/17/18h against ~350 ms overnight, and handshake medians 475/520/411 ms at those hours against
# ~210 ms overnight; the peak is 16-18h, not 18-20h. An earlier 3-day sample put it at 18-20h, so the
# busiest hours were judged against the pooled day median and read "slower than usual" every ordinary
# day. The household asks "why are pages slow at 7pm?", so these hours get named; the cause (household
# traffic or the ISP's peak) is not asserted.
EVENING_HOURS = range(16, 21)
PHASE_BASELINE_MIN = 60        # rows needed before a night/evening median means anything
PHASE_SPLIT_RATIO = 2.0      # when one host's handshake is this many times the other's ...
PHASE_SPLIT_MS = 200         # ... and at least this far apart, the mean hides which host was slow


def phase_ms(row, name, field):
    """One cumulative checkpoint of a secure web check in ms, or None when it was not measured.

    curl's `%{time_connect}`, `%{time_appconnect}` and `%{time_total}` are measured from the start
    of the request: appconnect includes connect, total includes appconnect. They are checkpoints,
    not durations; calling appconnect "the handshake" double counts the connect and makes the
    printed phases fail to add up to the page total.
    """
    check = ((row or {}).get("internet") or {}).get(name)
    return check.get(field) if isinstance(check, dict) and check.get("ok") else None


def phase_value(row, name, field):
    """One disjoint phase in ms: the increment between two of curl's cumulative checkpoints.

    Reaching the site is time_connect, the secure handshake is appconnect minus connect, and the
    rest of the page is total minus appconnect. A missing or reversed pair is UNKNOWN, never a
    negative number or one borrowed from another checkpoint.
    """
    if field == "connect_ms":
        return phase_ms(row, name, "connect_ms")
    if field == "handshake_ms":
        later, earlier = phase_ms(row, name, "tls_ms"), phase_ms(row, name, "connect_ms")
    elif field == "body_ms":
        later, earlier = phase_ms(row, name, "total_ms"), phase_ms(row, name, "tls_ms")
    else:
        return None
    if later is None or earlier is None or later < earlier:
        return None
    return later - earlier


def _sample_mean(row, field):
    """Mean of one disjoint phase across the secure hosts in a row, or None when none measured it."""
    vals = [phase_value(row, name, field) for name in SECURE_HOSTS]
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def _handshake_split(row):
    """An indented second line naming both hosts' handshakes when their mean would mislead.

    `phase_line` prints the mean of the two disjoint handshake durations. On an ordinary probe they
    track each other, but one can stall alone while the other stays fast, and the mean then reads as
    a general secure-setup problem. Only a clear divergence gets the breakdown, so the window stays
    dense; one host failing to answer is not a divergence and gets no second line.
    """
    vals = [phase_value(row, name, "handshake_ms") for name in SECURE_HOSTS]
    if any(v is None or v < 0 for v in vals):
        return ""
    lo, hi = min(vals), max(vals)
    if lo <= 0 or hi < PHASE_SPLIT_RATIO * lo or hi - lo < PHASE_SPLIT_MS:
        return ""
    parts = ", ".join(f"{name} {v:.0f} ms" for name, v in zip(SECURE_HOSTS, vals))
    slower = " and ".join(name for name, v in zip(SECURE_HOSTS, vals) if v == hi)
    return f"\n                handshakes: {parts} ({slower} slower)"


def _hour_median(data, field, hours):
    """Median of per-row phase means over probes taken in `hours` of the UTC clock, or None when too few.

    Per-row means, not pooled per-host values: the INTERNET lines and the USUAL baseline are per-row
    means too, and pooling lets one fast host dilute a slow one, which hides the evening rise.
    """
    vals = []
    for row in data:
        try:
            hour = time.gmtime(nb.utc_epoch(row["at"])).tm_hour
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if hour in hours:
            v = _sample_mean(row, field)
            if v is not None:
                vals.append(v)
    # A daypart's newest 60 samples are omitted when there is enough history, so an ordinary
    # per-daypart sample set remains useful while the latest slice cannot set its own reference.
    if len(vals) >= PHASE_BASELINE_MIN + USUAL_EXCLUDE:
        vals = vals[:-USUAL_EXCLUDE]
    return statistics.median(vals) if len(vals) >= PHASE_BASELINE_MIN else None


def _phase_baseline(data):
    """Earlier measured handshake samples and their span, excluding the newest 60 rows.

    Excluding the newest rows keeps a current spike or slowdown from setting its own reference.
    This history is independent of the shorter window used to explain the latest slowdown.
    """
    samples = []
    for row in data:
        stamp = row.get("at") if isinstance(row, dict) else None
        try:
            t = nb.utc_epoch(stamp)
        except (TypeError, ValueError, OverflowError):
            continue
        value = _sample_mean(row, "handshake_ms")
        if value is not None:
            samples.append((t, value))
    samples = samples[:-USUAL_EXCLUDE]
    if len(samples) < PHASE_BASELINE_MIN:
        return None, len(samples), None
    return statistics.median([v for _, v in samples]), len(samples), _sample_span([t for t, _ in samples])

CLOCK_PHASES = {"evening": EVENING_HOURS}


def _window_clock_phase(stamps):
    """The named clock phase most of `stamps` fall in, or None when they lie mostly outside it.

    Only the evening is named: the retained rows' night median sits within a few percent of the
    pooled day median, so matching it would add fragility for no honesty gain. The recent window
    spans about half an hour, so it sits inside the phase or outside it; a straddling window
    counts for the side holding the majority, and a tie counts as neither.
    """
    if not stamps:
        return None
    counts = {name: 0 for name in CLOCK_PHASES}
    for t in stamps:
        hour = time.gmtime(t).tm_hour
        for name, hours in CLOCK_PHASES.items():
            if hour in hours:
                counts[name] += 1
    name = max(counts, key=counts.get)
    return name if counts[name] * 2 > len(stamps) else None


def _clock_web_median(data, hours):
    """Median web sample over retained probes taken in `hours` of the UTC clock, with its span.

    The USUAL line's day baseline pools every hour, so during the evening's own clock hours it
    would read "slower than usual" on an ordinary evening, every evening: the retained rows'
    evening median runs about 1.3x the pooled one. This baseline draws on the same retained rows
    `_hour_median` uses, because a single day holds only about three hours of evening samples; a
    multi-day phase dip can pull it for as long as those rows are retained, which is the same
    exposure the handshake hour medians already carry. The newest `USUAL_EXCLUDE` phase samples
    are dropped, so tonight's own slowdown cannot calibrate itself: the pool is earlier evenings.
    The typical is the median of the pool's hourly medians (each hour with at least three samples,
    and at least three such hours, else the pooled median): hours differ in sample count only
    because a busy hour's slow probes can fail and leave fewer rows, and a pooled median then
    weights each hour by its survivors.
    """
    samples = []
    for row in data:
        stamp = row.get("at") if isinstance(row, dict) else None
        if not isinstance(stamp, str):
            continue
        try:
            t = nb.utc_epoch(stamp)
            hour = time.gmtime(t).tm_hour
        except (ValueError, TypeError, OverflowError):
            continue
        if hour in hours:
            v = web_sample(row)
            if v is not None:
                samples.append((t, v))
    samples.sort()
    pool = samples[:-USUAL_EXCLUDE]
    if len(pool) < PHASE_BASELINE_MIN:
        return None, len(pool), None

    by_hour = {}
    for t, v in pool:
        by_hour.setdefault(time.gmtime(t).tm_hour, []).append(v)
    hourly = [statistics.median(v) for v in by_hour.values() if len(v) >= 3]
    typical = statistics.median(hourly) if len(hourly) >= 3 else statistics.median([v for _, v in pool])
    return typical, len(pool), _sample_span([t for t, _ in pool])


def _lookup_part(row):
    """The router-resolver share of "reaching the site", when the probe measured it.

    The probe's `lookup_ms` is curl's name lookup alone, a checkpoint before the TCP connect, so it
    sits inside the connect time. Rows from before the field existed carry none and read unchanged.
    """
    vals = [phase_ms(row, name, "lookup_ms") for name in SECURE_HOSTS]
    vals = [v for v in vals if v is not None]
    return f" (name lookup {sum(vals) / len(vals):.0f} ms of it)" if vals else ""


def phase_line(data, now=None, facts=None, baseline_data=None, endpoint_rows=None, direct_rows=None):
    """Where a page load's time goes: three disjoint phases whose sum is the page's total time.

    The headline and USUAL line above already flag a sustained slowdown; this says which part moved.
    The probe's curl timings are cumulative checkpoints, so the phases here are
    their differences: reaching the site, the secure handshake, and the rest of the page. A slow
    connect points at the path (router, WAN, ISP), a slow handshake at the encrypted setup, and a
    slow remainder at the page itself. Printing the raw checkpoints as phases would double count the
    connect and leave the three numbers short of the total the INTERNET lines show.
    The router's sing-box TUN accepts the TCP connect itself and sends every foreign address through
    one proxy outbound, so a small connect is the tunnel answering, not the web server, and a slow
    handshake is the proxy leg (see docs/network-view.md, WHERE TIME GOES). A connect of several
    hundred ms is usually the first name lookup, which curl counts inside the connect, not the TCP
    path; with a cached name it is 1-2 ms. So a single slow connect is not evidence about the WAN.
    When a slowdown is flagged, a second indented line names the phase that accounts for it, using
    the same sample window and baseline as the USUAL line below.
    """
    now = time.time() if now is None else now
    facts = facts if facts is not None else usuality_facts(data, now)
    last = data[-1] if data else None
    if last is None:
        return "UNKNOWN (no probe row)"
    a = age(last)
    if a is None:
        return "UNKNOWN (last probe has no readable time)"
    if a > STALE_S:
        return f"UNKNOWN (last probe {a / 60:.0f} min old)"
    conn = _sample_mean(last, "connect_ms")
    hs = _sample_mean(last, "handshake_ms")
    body = _sample_mean(last, "body_ms")
    if None in (conn, hs, body):
        return f"UNKNOWN (the probe {a:.0f} s ago did not measure all three phases)"
    baseline_data = data if baseline_data is None else baseline_data
    usual, baseline_count, baseline_span = _phase_baseline(baseline_data)
    night = _hour_median(baseline_data, "handshake_ms", NIGHT_HOURS)
    evening = _hour_median(baseline_data, "handshake_ms", EVENING_HOURS)
    sent = (f"reaching the site {conn:.0f} ms{_lookup_part(last)}, secure handshake {hs:.0f} ms, "
            f"rest of page {body:.0f} ms")
    split = _handshake_split(last)
    note = _slowdown_note(facts) + _direct_path_clause(hs, endpoint_rows, now, direct_rows)
    if usual is None:
        return (f"{sent}; handshake usually UNKNOWN (too few probes: only {baseline_count} baseline rows); "
                f"last probe {a:.0f} s ago{split}{note}")
    if night is None or evening is None:
        return (f"{sent}; handshake usually {usual:.0f} ms ({baseline_span} of samples); "
                f"last probe {a:.0f} s ago{split}{note}")
    return (f"{sent}; handshake usually {usual:.0f} ms"
            f" ({baseline_span} of samples; nights ~{night:.0f}, evenings ~{evening:.0f}); "
            f"last probe {a:.0f} s ago{split}{note}")


def endpoint_handshake_reading(rows, now=None):
    """Newest direct endpoint TLS handshake from the endpoint-rtt log: (ms, age_s, ts, target) or None.

    The producer measures it outside the tunnel (router eth0 curl to the endpoint's REALITY
    front) in the same 2 h pass as the round trip. A missing or unreadable value is no
    reading (UNKNOWN), never a calm number.
    """
    import calendar
    now = time.time() if now is None else now
    best = None
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        ms = row.get("handshake_ms")
        if not isinstance(ms, (int, float)) or isinstance(ms, bool) or ms <= 0:
            continue
        try:
            ts = calendar.timegm(time.strptime(row["at"], "%Y-%m-%dT%H:%MZ"))
        except (KeyError, TypeError, ValueError):
            continue
        if best is None or ts > best[0]:
            best = (ts, float(ms), row.get("target"))
    if best is None:
        return None
    ts, ms, target = best
    return ms, max(0.0, now - ts), ts, target


def endpoint_handshake_usual(rows, target, newest_ts):
    """Median of earlier direct endpoint handshakes for the same target: (ms, count) or None.

    The newest reading alone cannot say whether the endpoint is always this slow or just became
    slow, and the log keeps the 2 h readings. Only earlier reads of the newest target count, so
    a rotated-out address does not set the usual figure. Fewer than ENDPOINT_USUAL_MIN earlier
    reads returns None rather than a typical from one read.
    """
    import calendar
    vals = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if target is not None and row.get("target") != target:
            continue
        ms = row.get("handshake_ms")
        if not isinstance(ms, (int, float)) or isinstance(ms, bool) or ms <= 0:
            continue
        try:
            ts = calendar.timegm(time.strptime(row["at"], "%Y-%m-%dT%H:%MZ"))
        except (KeyError, TypeError, ValueError):
            continue
        if ts < newest_ts:
            vals.append(float(ms))
    if len(vals) < ENDPOINT_USUAL_MIN:
        return None
    return statistics.median(vals), len(vals)


def direct_handshake_reading(rows, now=None):
    """Newest outside-tunnel TLS handshake to ordinary hosts from router eth0: (median_ms, age_s, hosts) or None.

    The producer measures it every 2 h in the same read-only router pass that pings the endpoint,
    to the same ordinary hosts the tunnel probe uses. Only rows at the newest stamp in the log (the
    same batch the `network-endpoint` detector judges) count; a host in that batch that did not
    answer is skipped, and at least one answered host is needed. Missing, stale (older than the
    endpoint freshness bound) or all-unanswered is None (UNKNOWN), never a calm old number.
    """
    import calendar
    now = time.time() if now is None else now
    timed = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            ts = calendar.timegm(time.strptime(row["at"], "%Y-%m-%dT%H:%MZ"))
        except (KeyError, TypeError, ValueError):
            continue
        timed.append((ts, row))
    if not timed:
        return None
    newest = max(ts for ts, _ in timed)
    age_s = now - newest
    if age_s > ENDPOINT_RTT_MAX_AGE_S or age_s < -300:
        return None
    answered = []
    for ts, row in timed:
        if ts != newest:
            continue
        ms = row.get("handshake_ms")
        if not isinstance(ms, (int, float)) or isinstance(ms, bool) or ms <= 0:
            continue
        answered.append((str(row.get("host") or "?"), float(ms)))
    if not answered:
        return None
    answered.sort()
    return (statistics.median([ms for _, ms in answered]),
            max(0.0, age_s),
            [host for host, _ in answered])


def _direct_host_label(host):
    """Short household-readable name for a direct-path host (`www.gstatic.com` -> `gstatic`)."""
    label = str(host)
    if label.startswith("www."):
        label = label[4:]
    if label.endswith(".com"):
        label = label[:-4]
    return label


def _direct_path_clause(hs, endpoint_rows=None, now=None, direct_rows=None):
    """The direct-path handshake figure beside the measured one, when the tunnel path is clearly slower.

    A person cannot tell where a slow secure handshake sits from the measured number alone. The
    direct path (eth0, outside the tunnel) was measured read-only from the router with
    `curl --interface eth0`: 0.086 s on 2026-12-09 (network/direct-vs-tunnel-2026-12-09.md) and
    0.149-0.170 s on 2026-12-11 (network/tunnel-handshake-step-2026-12-11.md) to ordinary hosts.
    Those dated figures set the "clearly slower" threshold (DIRECT_HANDSHAKE_MS); the
    network-endpoint-rtt producer now measures the same ordinary-host direct handshake every 2 h
    (`network/direct-handshake.jsonl`), and the clause prints that live figure with its age, or
    UNKNOWN when it is missing or older than the freshness bound. The
    exit endpoint's own handshake is measured by the same producer every 2 h with the same
    read-only curl outside the tunnel; on 2026-12-15 it took 0.73-0.84 s while plain HTTP through
    the tunnel (no site TLS at all) still waited ~1 s for its first byte against 0.017 s direct,
    so the endpoint's own answer, not sing-box, is the slow leg
    (network/exit-endpoint-handshake-2026-12-15.md). The clause prints the newest measured value
    with its age, or UNKNOWN when that reading is missing or older than the endpoint freshness
    bound. Only shown when the measured handshake is at least twice the direct figure.
    """
    if hs < 2 * DIRECT_HANDSHAKE_MS:
        return ""
    now = time.time() if now is None else now
    direct = direct_handshake_reading(direct_rows, now)
    if direct is None:
        direct_txt = "direct UNKNOWN (no reading in 2.5 h)"
    else:
        dms, d_age_s, d_hosts = direct
        d_age = f"{int(d_age_s // 60)} min" if d_age_s < 3600 else f"{d_age_s / 3600:.0f} h"
        if len(d_hosts) == 1:
            names = _direct_host_label(d_hosts[0])
        else:
            names = f"{len(d_hosts)} hosts"
        direct_txt = f"direct {dms:.0f} ms ({names}, {d_age} ago)"
    reading = endpoint_handshake_reading(endpoint_rows, now)
    if reading is None:
        endpoint = "the exit endpoint's own handshake is UNKNOWN (not measured outside the tunnel)"
    else:
        ms, age_s, ts, target = reading
        age = f"{int(age_s // 60)} min" if age_s < 3600 else f"{age_s / 3600:.0f} h"
        if age_s > ENDPOINT_RTT_MAX_AGE_S:
            endpoint = (f"the exit endpoint's own handshake is UNKNOWN "
                        f"(last measured {age} ago at {ms:.0f} ms)")
        else:
            usual = endpoint_handshake_usual(endpoint_rows, target, ts)
            usual_txt = (f" (usually {usual[0]:.0f} ms; {usual[1]} reads)"
                         if usual else "")
            if ms >= 2 * DIRECT_HANDSHAKE_MS:
                conclusion = ", so the endpoint is the slow leg"
            else:
                conclusion = ", so not the slow leg now"
            endpoint = (f"the exit endpoint's own handshake, measured {age} ago, was {ms:.0f} ms"
                        f"{usual_txt}{conclusion}")
    return f"\n                {direct_txt}; {endpoint}"


SLOW_HANDSHAKE_MS = 600     # the secure handshake was about 430 ms median in the 3.6-day baseline, but the last 24 h run about 800-900 ms median (cloudflare steady near 910 ms, 2026-12-10); an hour above this is slow
ENDPOINT_USUAL_MIN = 3      # fewer earlier same-target endpoint handshakes make the usual figure UNKNOWN, not a typical from one read
DIRECT_HANDSHAKE_MS = 200  # the upper direct WAN (eth0) handshake from the router: 0.15-0.17 s on 2026-12-11, 0.086 s on 2026-12-09 to ordinary hosts; it marks the "clearly slower" threshold and is not a live figure
DIRECT_HANDSHAKE_LO_MS = 90  # the lower end of the same two direct measurements (0.086 s on 2026-12-09)
SLOW_SINCE_MIN_ROWS = 3      # fewer measured rows in an hour make that hour UNKNOWN, not slow or fast


def _preceding_probe_gap(stamps, hour):
    """(before, after) stamps of a probe silence ending in UTC `hour`, or None.

    A gap is not evidence that the slowdown began when probes resumed, so a slow run whose start
    follows a silence must say so instead of letting the resume time read as the onset.
    """
    lo, hi = hour * 3600, (hour + 1) * 3600
    for before, after in zip(stamps, stamps[1:]):
        try:
            a, b = nb.utc_epoch(before), nb.utc_epoch(after)
        except ValueError:
            continue
        if a is not None and b is not None and lo <= b < hi and b - a > PROBE_GAP_S:
            return before, after
    return None


def slow_since_line(data):
    """Since when the secure handshake has stayed above SLOW_HANDSHAKE_MS, counted in whole UTC hours.

    Walks back from the newest hour while each hour's median handshake stays slow. An hour with too
    few measured rows is UNKNOWN and ends the run, so the start is then only "at least"; a probe gap
    just before that start is named too, with what the earlier measured hours showed. When the walk
    stops at a gap but earlier consecutive slow hours exist across that gap, the longer run is named
    too. The start of the history passed in also ends the run; `draw()` passes the full retained
    probe history (PHASE_HISTORY_ROWS, about 25 days), not the 1440-row trend slice. Says nothing
    when the newest hour is not slow. A
    newest hour that is still below the three-row minimum is called out as filling, not merely
    UNKNOWN, because at the ~3.4-minute probe cadence every hour starts that way.
    """
    hours = {}
    stamps = []
    for row in data:
        try:
            epoch = nb.utc_epoch(row["at"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        stamps.append((epoch, row["at"]))
        v = _sample_mean(row, "handshake_ms")
        if v is not None:
            hours.setdefault(int(epoch // 3600), []).append(v)
    if not hours:
        return "UNKNOWN (no measured handshake rows)"

    def median_of(h):
        vals = hours.get(h, [])
        return statistics.median(vals) if len(vals) >= SLOW_SINCE_MIN_ROWS else None

    newest = max(hours)
    latest = median_of(newest)
    if latest is None:
        # The newest hour is still filling, not badly measured: probes land every ~3.4 min, so a
        # complete hour holds about 18 rows and this threshold is only crossed in the first minutes
        # of every hour. Reading a bare UNKNOWN there made a calm network look unmeasured each hour.
        when = time.strftime("%H:%M", time.gmtime(newest * 3600))
        counted = len(hours[newest])
        return (f"UNKNOWN (newest hour {when}Z still filling: {counted} of {SLOW_SINCE_MIN_ROWS} "
                "handshake rows so far; expected this early in the hour)")
    if latest <= SLOW_HANDSHAKE_MS:
        return f"not slow in the newest hour (median {latest:.0f} ms)"
    start, earliest = newest, min(hours)
    while start - 1 >= earliest:
        prev = median_of(start - 1)
        if prev is None or prev <= SLOW_HANDSHAKE_MS:
            break
        start -= 1
    edge = "at least " if start == earliest or median_of(start - 1) is None else ""
    gap_note = ""
    longer_note = ""
    if edge:
        gap = _preceding_probe_gap([stamp for _, stamp in stamps], start)
        if gap:
            earlier = [h for h in hours if h < start]
            prev = max(earlier) if earlier else None
            prev_med = median_of(prev) if prev is not None else None
            state = ("earlier UNKNOWN" if prev_med is None else
                     "earlier slow too" if prev_med > SLOW_HANDSHAKE_MS else "earlier not slow")
            gap_note = f" (no probes {at_short(gap[0])}–{hhmm(nb.utc_epoch(gap[1]))}Z; {state})"
            # Walk back across the gap: if the hours before it were also slow, name the longer run
            if prev_med is not None and prev_med > SLOW_HANDSHAKE_MS:
                longer_start = prev
                while longer_start - 1 >= earliest:
                    p = median_of(longer_start - 1)
                    if p is None or p <= SLOW_HANDSHAKE_MS:
                        break
                    longer_start -= 1
                # Count only measured slow hours on both sides of the gap; the unmeasured gap is
                # UNKNOWN, not slowness, so it must not be added to the run length.
                longer_hours = (prev - longer_start + 1) + (newest - start + 1)
                longer_since = time.strftime("%Y-%m-%d %H:%M", time.gmtime(longer_start * 3600))
                longer_note = f"; {longer_hours} h across the gap since {longer_since}Z"
    since = time.strftime("%Y-%m-%d %H:%M", time.gmtime(start * 3600))
    hours_slow = newest - start + 1
    return (f"handshake slow ({SLOW_HANDSHAKE_MS} ms+) since {edge}{since}Z{gap_note}{longer_note}, "
            f"{hours_slow} hour{'s' if hours_slow != 1 else ''}; newest hour median {latest:.0f} ms")


def day_spark(samples, buckets=USUAL_BUCKETS):
    """Bucket web-latency samples across the loaded window into `buckets` means for a sparkline."""
    if not samples:
        return "(no data)"
    n = len(samples)
    means = []
    for i in range(buckets):
        chunk = samples[i * n // buckets:(i + 1) * n // buckets]
        vals = [v for v in chunk if v is not None]
        means.append(sum(vals) / len(vals) if vals else None)
    known = [m for m in means if m is not None]
    if not known:
        return "(no data)"
    # A bucket with no answered check is drawn as a gap, not skipped: skipping it would make a
    # dead stretch of the day look like continuous data.
    hi = max(known) or 1
    return "".join("·" if m is None else SPARK[min(7, int(m / hi * 7.999))] for m in means)


PHASE_LABELS = (("connect_ms", "reaching the site"),
                ("handshake_ms", "secure handshake"),
                ("body_ms", "rest of page"))


def _phase_complete(row):
    """One row's three disjoint phase means, or None unless one host measured all three.

    Dropping unknown phases silently can turn a single measured probe into a claim about a
    ten-probe window, so attribution is built only from hosts whose three phases are all known.
    Taking whole hosts also keeps the three figures additive: their sum is that row's page total.
    """
    triples = [tuple(phase_value(row, name, field) for field, _ in PHASE_LABELS)
               for name in SECURE_HOSTS]
    triples = [t for t in triples if all(v is not None for v in t)]
    if not triples:
        return None
    return tuple(sum(t[i] for t in triples) / len(triples) for i in range(3))


def _phase_medians(rows):
    """Phase medians, their total's median and support, over rows with all three phases measured."""
    complete = [v for v in (_phase_complete(row) for row in rows) if v is not None]
    if not complete:
        return ({field: None for field, _ in PHASE_LABELS}, 0, None)
    medians = {field: statistics.median(t[i] for t in complete)
               for i, (field, _) in enumerate(PHASE_LABELS)}
    return medians, len(complete), statistics.median(sum(t) for t in complete)


def _slowdown_phase(facts):
    """(field, label, current ms, typical ms) of the phase behind a flagged slowdown, or None.

    The newest probe can look ordinary while the ten-probe median stays slow. This uses the same
    samples and baseline as USUAL, and names a phase only when it accounts for at least half the
    extra time (and at least 20 ms). A median built from too few measured rows is not a ten-probe
    median, so the caller states the support counts instead of turning one measured probe into a
    claim about the whole window.

    The one choice is shared by the long WHERE TIME GOES note and the short SLOW PHASE row a
    narrow pane keeps, so the two can never disagree about which leg moved.
    """
    cur, base = facts.get("phase_cur"), facts.get("phase_base")
    cur_total, base_total = facts.get("phase_total_cur"), facts.get("phase_total_base")
    if not cur or not base or cur_total is None or base_total is None:
        return None
    extra = cur_total - base_total
    deltas = {f: cur[f] - base[f] for f, _ in PHASE_LABELS
              if cur.get(f) is not None and base.get(f) is not None}
    if extra <= 0 or not deltas:
        return None
    field = max(deltas, key=deltas.get)
    if deltas[field] < max(20.0, 0.5 * extra):
        return None
    return field, dict(PHASE_LABELS)[field], cur[field], base[field]


def _slowdown_support(facts):
    """Whether a flagged slowdown has enough measured phases to name one: True, False or None.

    None means there is no flagged slowdown to explain; False means there is one but the phase
    evidence is too thin, which the pane must say as UNKNOWN rather than leave blank.
    """
    if facts is None or facts.get("compare") in (None, "about usual") or facts.get("stale"):
        return None
    recent_n, base_n = facts.get("phase_support", 0), facts.get("phase_base_support", 0)
    return recent_n >= (facts.get("window_count", 0) + 1) // 2 and base_n >= PHASE_BASELINE_MIN


def _slowdown_note(facts):
    """One indented line naming the phase behind a flagged slowdown; '' when it is not measurable.

    WHERE TIME GOES alone cannot say which phase moved; this is its detail line. The typical comes
    from the day's phase-measured rows before the recent window, so the line names those rows' own
    span beside it; the web baseline spans more rows and would overstate coverage. With partial
    support the recent minutes likewise span only the phase-measured rows.
    """
    support = _slowdown_support(facts)
    if support is None:
        return ""
    if not support:
        return (f"\n                slowdown phase UNKNOWN (phases measured on "
                f"{facts.get('phase_support', 0)} of {facts.get('window_count', 0)} recent probes, "
                f"{facts.get('phase_base_support', 0)} baseline rows)")
    phase = _slowdown_phase(facts)
    if phase is None:
        return ""
    _, label, cur_ms, base_ms = phase
    recent_n, window_n = facts.get("phase_support", 0), facts.get("window_count", 0)
    source = facts["window"] if recent_n == window_n else f"{facts['phase_window']} measured"
    return (f"\n                slowdown is in the {label}: {source} "
            f"{cur_ms:.0f} ms vs typical {base_ms:.0f} ms ({facts['phase_base_span']} of samples)")


def _slowdown_brief(facts):
    """The phase behind a flagged slowdown in one short clause; '' when there is nothing to say.

    A narrow pane cuts the whole WHERE TIME GOES row first (80x24 omitted it every frame), so a
    reader saw "much slower than usual" with no hint which leg moved. Same support test and the
    same phase as the note, but only the label and the two medians, so it survives shortening.
    """
    support = _slowdown_support(facts)
    if not support:
        return "phase UNKNOWN" if support is False else ""
    phase = _slowdown_phase(facts)
    if phase is None:
        return ""
    _, label, cur_ms, base_ms = phase
    return f"{label}: {cur_ms:.0f} ms vs usual {base_ms:.0f}"


def _sample_span(stamps):
    """Label the time a set of samples covers; UNKNOWN below two rows."""
    if len(stamps) < 2:
        return "UNKNOWN"
    span_h = (max(stamps) - min(stamps)) / 3600
    if span_h < 1:
        return f"{span_h * 60:.0f} min"
    return f"{span_h:.0f} h" if span_h < 48 else f"{span_h / 24:.2f} d"


def _recent_minutes(stamps):
    """Whole minutes spanned by the stamps behind a figure, or None when there is no minute to name."""
    if len(stamps) < 2:
        return None
    mins = (stamps[-1] - stamps[0]) / 60
    return f"{mins:.0f} min" if mins >= 1 else None


def _recent_window(count, stamps, measured=None):
    """'last N probes (M min)' from the stamps behind a figure; a measured count names a subset's span."""
    text = f"last {count} probes" if measured is None else f"{measured} of last {count} probes"
    mins = _recent_minutes(stamps)
    return f"{text} ({mins})" if mins else text


def usuality_facts(data, now=None):
    """The last-day web latency comparison, shared by the headline and the USUAL line.

    One computation so both say the same thing about the same samples: a headline that said OK while
    USUAL said "much slower than usual" left a reader unsure which to believe. `compare` is None when
    there are too few samples; `stale` is set when the newest probe is older than STALE_S.
    `span` covers every loaded row and labels the trend; `base_span` covers only the rows that supply
    the typical, which drop the newest `USUAL_EXCLUDE` samples so a spike cannot inflate its own
    baseline. Labelling the typical with `span` claimed 24 h where the baseline spanned about 21 h.
    With sparse phase support the recent minutes also span only the phase-measured rows
    (`phase_window`), not every web-good probe that supplied the web median.
    The typical is clock-phase matched: when the recent window sits inside the evening hours it
    comes from earlier evenings' own retained samples (`clock_base`, `clock_span`), because the
    pooled day median is biased low at the evening's elevated hours and would read "slower than
    usual" on an ordinary evening, every evening. Too few evening samples leaves `clock_base`
    None: the compare falls back to the pooled day median and the label keeps the day span
    ("of samples"), so the line never claims an evening calibration it has no samples for.
    """
    now = time.time() if now is None else now
    recent = []  # (epoch, web sample, row) oldest first; sample is None when the row's checks failed
    for row in data:
        stamp = row.get("at") if isinstance(row, dict) else None
        if not isinstance(stamp, str):
            continue
        try:
            t = nb.utc_epoch(stamp)
        except (ValueError, TypeError):
            continue
        if now - t <= 86400:
            recent.append((t, web_sample(row), row))
    samples = [v for _, v, _ in recent]
    good = [v for v in samples if v is not None]
    if len(good) < USUAL_MIN_SAMPLES:
        # Thin data still has recent web samples: the SPIKES row must count them, not claim there are none.
        return {"compare": None, "good_count": len(good), "recent_good": good[-USUAL_RECENT:]}
    good_stamps = [t for t, v, _ in recent if v is not None]
    cur_stamps = good_stamps[-USUAL_RECENT:]
    cur = statistics.median(good[-USUAL_RECENT:])
    window = _recent_window(len(cur_stamps), cur_stamps)
    mins = _recent_minutes(cur_stamps)
    recent_phrase = f"last {mins}" if mins else window
    good_rows = [row for _, v, row in recent if v is not None]
    exclude = len(good) >= USUAL_EXCLUDE + USUAL_RECENT
    base_pool = good[:-USUAL_EXCLUDE] if exclude else good
    base_rows = good_rows[:-USUAL_EXCLUDE] if exclude else good_rows
    base_stamps = good_stamps[:-USUAL_EXCLUDE] if exclude else good_stamps
    base = statistics.median(base_pool)
    clock_phase = _window_clock_phase(cur_stamps)
    clock_base, clock_support, clock_span = (
        _clock_web_median(data, CLOCK_PHASES[clock_phase]) if clock_phase else (None, 0, None))
    compare_base = clock_base if clock_base is not None else base
    ratio = cur / compare_base if compare_base else 1.0
    phase_cur, phase_support, phase_total_cur = _phase_medians(good_rows[-USUAL_RECENT:])
    phase_base, phase_base_support, phase_total_base = _phase_medians(base_rows)
    phase_base_stamps = [t for t, row in zip(base_stamps, base_rows) if _phase_complete(row) is not None]
    phase_base_span = _sample_span(phase_base_stamps)
    phase_cur_stamps = [t for t, row in zip(cur_stamps, good_rows[-USUAL_RECENT:])
                        if _phase_complete(row) is not None]
    phase_window = _recent_window(len(cur_stamps), phase_cur_stamps, measured=phase_support)
    if ratio < 1.25:
        compare = "about usual"
    elif ratio < 2:
        compare = "slower than usual"
    else:
        compare = "much slower than usual"
    span = _sample_span([t for t, _, _ in recent])
    base_span = _sample_span(base_stamps)
    stale = ""
    if data:
        a = age(data[-1])
        if a is not None and a > STALE_S:
            stale = f" (STALE: last probe {a:.0f}s ago)"
    return {"cur": cur, "base": base, "compare": compare, "window": window,
            "samples": samples, "span": span, "base_span": base_span, "stale": stale,
            "recent_good": good[-USUAL_RECENT:],
            "recent_phrase": recent_phrase, "window_count": len(cur_stamps),
            "clock_phase": clock_phase, "clock_base": clock_base,
            "clock_support": clock_support, "clock_span": clock_span,
            "phase_cur": phase_cur, "phase_base": phase_base, "phase_support": phase_support,
            "phase_base_support": phase_base_support, "phase_total_cur": phase_total_cur,
            "phase_total_base": phase_total_base, "phase_base_span": phase_base_span,
            "phase_window": phase_window}


def usuality_line(data, now=None, facts=None):
    """'Was it worse than usual?': the recent web latency vs the last day's typical, with a trend sparkline.

    The recent figure is the median of the last `USUAL_RECENT` samples, not the newest probe: at the
    current ~204 s cadence that is about half an hour, and the INTERNET lines above already show the
    newest probe. Calling this median "now" made the pane contradict itself (a fast newest probe beside
    a slower half-hour median, both labelled as the present), so the line names the sample count and the
    span those samples actually cover. During the evening hours the typical is the evening's own
    median, and the label's span says "of evenings", because the pooled day median is biased low
    there and would read "slower than usual" on an ordinary evening, every evening. Without
    enough evening samples the line keeps the whole day's typical, labelled "of samples" like
    every other hour: it then claims only the day comparison it actually makes, never an
    evening calibration it has no samples for.
    The typical excludes the last `USUAL_EXCLUDE` samples so a spike cannot inflate its own
    baseline; its label names that baseline's own span, not the loaded window. Built only from
    rows already loaded for the window; UNKNOWN when too few samples; STALE past `STALE_S`.
    The span after the comparison names the loaded sample window, not the slowdown's duration: the
    headline above already names how long the slowdown lasted, and a bare "over 24 h" here read as a
    day-long slowdown that contradicted it.
    """
    facts = facts if facts is not None else usuality_facts(data, now)
    if facts["compare"] is None:
        return (f"UNKNOWN (only {facts['good_count']} web samples in the last day; "
                f"need {USUAL_MIN_SAMPLES})")
    if facts.get("clock_base") is not None:
        typical = (f"typical {facts['clock_base']:.0f} ms "
                   f"({facts['compare']}; {facts['clock_span']} of evenings)")
    else:
        typical = f"typical {facts['base']:.0f} ms ({facts['compare']}; {facts['base_span']} of samples)"
    return (f"  {'USUAL':<22}{facts['window']:<24}median {facts['cur']:.0f} ms vs {typical}"
            f"  trend {facts['span']}: {day_spark(facts['samples'])}{facts['stale']}")


def spike_share_line(facts):
    """Web probes over SPIKE_WEB_MS in the recent median's window, on their own row.

    The median hides intermittent spikes: one probe in three can take over a second while the
    median sits near the typical, so this row names the count the median hides. It is kept off the
    USUAL row, which is already at the pane's width. UNKNOWN when there are no web samples.
    """
    recent = (facts or {}).get("recent_good", [])
    if not recent:
        return "  SPIKES        UNKNOWN (no web samples in the recent window)"
    over = sum(1 for v in recent if v > SPIKE_WEB_MS)
    return (f"  {'SPIKES':<14}{over} of the last {len(recent)} web probes over "
            f"{SPIKE_WEB_MS // 1000} s (the median hides these)")


def headline_state(state, data, now=None, facts=None):
    """Append a sustained relative slowdown to an otherwise-OK headline.

    `verdict` is about reachability and absolute slowness; its OK must not change, or the outage list
    would misclassify probes. A ten-probe median more than 1.25x the typical is a different fact
    and belongs in the same line; during the evening hours the typical is the evening's own, and
    the headline says "for the evening" so it cannot read as a claim against the whole day.
    DOWN/DEGRADED/UNKNOWN and a stale or unmeasurable baseline are left alone so the headline
    never claims a slowdown it has not measured.
    """
    if state != "OK":
        return state
    facts = facts if facts is not None else usuality_facts(data, now)
    if facts["compare"] in (None, "about usual") or facts["stale"]:
        return state
    phase = facts.get("clock_phase") if facts.get("clock_base") is not None else None
    qual = f" for the {phase}" if phase else ""
    return f"{state}, but {facts['compare']}{qual} over the {facts['recent_phrase']}"


def night_values(rows, key):
    """Good readings collapsed to one per UTC night, oldest first.

    The producers append one row a night; collapsing by date means a stray second run that night
    cannot weight itself twice, and a failed row is never a night of its own.
    """
    by_date = {}
    for row in rows:
        if not row.get("ok"):
            continue
        ts, value = row.get("ts"), row.get(key)
        if not isinstance(ts, (int, float)) or not isinstance(value, (int, float)):
            continue
        by_date[time.strftime("%Y-%m-%d", time.gmtime(ts))] = (ts, float(value))
    return [value for _, value in sorted(by_date.values())]


def night_comparison(values):
    """Plain "was tonight usual?" phrase for a speed line; empty only when there is no reading.

    The latest night is compared with the median of the earlier ones in a bounded window. One or
    two earlier nights are named rather than called "typical", and with none the line admits there
    is no baseline yet instead of inventing one.
    """
    if not values:
        return ""
    recent = values[-SPEED_BASELINE_NIGHTS:]
    earlier = recent[:-1]
    if not earlier:
        return "; first night measured, no usual yet"
    if len(earlier) <= 2:
        named = " and ".join(f"{v:g}" for v in earlier)
        word = "night" if len(earlier) == 1 else "nights"
        return f"; earlier {word} {named} Mbps"
    typical = statistics.median(earlier)
    if typical <= 0:
        return ""
    ratio = recent[-1] / typical
    if ratio >= SPEED_USUAL_RATIO:
        compare = "faster than usual"
    elif ratio <= 1 / SPEED_USUAL_RATIO:
        compare = "slower than usual"
    else:
        compare = "about usual"
    return (f"; {compare} vs {round(typical, 1):g} Mbps over {len(earlier)} earlier nights "
            f"({min(earlier):g} to {max(earlier):g})")


def speed_line(speed_rows, now=None):
    """SPEED in plain words: the last good download with its age, or UNKNOWN (never a calm old number)."""
    now = time.time() if now is None else now
    if not speed_rows:
        return "UNKNOWN (no speed reading yet; one 5 MB download a night, 02-05 local)"
    last = speed_rows[-1]
    if not last.get("ok"):
        return f"UNKNOWN (last try {int((now - last['ts']) // 60)} min ago failed: {last.get('error', '?')[:60]})"
    good = [r for r in speed_rows if r.get("ok")]
    best = good[-1]
    hours = (now - best["ts"]) / 3600
    if hours > 36:
        return f"UNKNOWN (last reading is {hours:.0f} h old)"
    usual = night_comparison(night_values(speed_rows, "down_mbps"))
    return f"DOWN {best['down_mbps']:g} Mbps, measured {hours:.1f} h ago (5 MB download, night only){usual}"


ENDPOINT_RTT_LOG = SITE / "network" / "endpoint-rtt.jsonl"
DIRECT_HANDSHAKE_LOG = SITE / "network" / "direct-handshake.jsonl"
# 2.5 h, matching checks/network-care.py: the producer runs every 2 h (plus
# jitter and a 90 s timeout), so anything older than 2.5 h means a run was missed.
ENDPOINT_RTT_MAX_AGE_S = 2.5 * 3600


def _jsonl_rows(path):
    """Rows of a JSONL log; a missing or unreadable file is just no rows (UNKNOWN)."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def endpoint_rtt_rows(path=None):
    """Rows of the endpoint round-trip log; a missing or unreadable file is just no rows (UNKNOWN)."""
    return _jsonl_rows(path or ENDPOINT_RTT_LOG)


def direct_handshake_rows(path=None):
    """Rows of the ordinary-host direct handshake log; missing or unreadable is no rows (UNKNOWN)."""
    return _jsonl_rows(path or DIRECT_HANDSHAKE_LOG)


def endpoint_rtt_line(rtt_rows, now=None, guard_holding=False):
    """PAPERVPN ENDPOINT in plain words: the newest batch's round trip per endpoint, with age.

    Only rows at the newest stamp in the log are shown — the same batch the
    `network-endpoint` detector judges. After an endpoint rotation the retired
    address stops being written; showing its newest-ever reading would read
    UNKNOWN (last reading N h old) forever beside a GREEN detector and a fresh
    current endpoint. UNKNOWN when that batch is stale (>3 h) or absent, or a
    target in it did not answer. A stale reading while the host guard holds the
    router units back is named as such, not as a network fault."""
    import calendar
    now = time.time() if now is None else now
    timed = []
    for row in rtt_rows:
        try:
            ts = calendar.timegm(time.strptime(row["at"], "%Y-%m-%dT%H:%MZ"))
        except (KeyError, TypeError, ValueError):
            continue
        timed.append((ts, row))
    if not timed:
        return "UNKNOWN (no endpoint round-trip reading yet)"
    newest = max(ts for ts, _ in timed)
    latest = {}
    for ts, row in timed:
        if ts == newest:
            latest[row.get("target")] = (ts, row)
    parts = []
    for target, (ts, row) in sorted(latest.items(), key=lambda kv: str(kv[0])):
        age_s = now - ts
        if age_s > ENDPOINT_RTT_MAX_AGE_S:
            held = "held back by the host guard; " if guard_holding else ""
            parts.append(f"{target} UNKNOWN ({held}last reading {age_s / 3600:.0f} h old)")
            continue
        avg = row.get("avg_ms")
        loss = row.get("loss")
        if avg is None:
            parts.append(f"{target} UNKNOWN (no answer, {int(age_s // 60)} min ago)")
        else:
            loss_text = f"{loss:g}%" if isinstance(loss, (int, float)) else "loss UNKNOWN"
            packets = row.get("packets")
            if isinstance(loss, (int, float)) and loss > 0 and isinstance(packets, (int, float)) and packets > 0:
                lost = max(1, int(round(loss * packets / 100.0)))
                loss_text += f" ({lost} of {int(packets)} pings)"
            parts.append(f"{target} {avg:g} ms, loss {loss_text}, {int(age_s // 60)} min ago")
    return "; ".join(parts)


def speed_up_line(up_rows, now=None):
    """UPLOAD in plain words: the last good upload with its age, or UNKNOWN (never a calm old number)."""
    now = time.time() if now is None else now
    if not up_rows:
        return "UNKNOWN (no upload reading yet; one 2 MB upload a night, 02-05 local)"
    last = up_rows[-1]
    if not last.get("ok"):
        return f"UNKNOWN (last upload {int((now - last['ts']) // 60)} min ago failed: {last.get('error', '?')[:60]})"
    good = [r for r in up_rows if r.get("ok")]
    best = good[-1]
    hours = (now - best["ts"]) / 3600
    if hours > 36:
        return f"UNKNOWN (last upload is {hours:.0f} h old)"
    usual = night_comparison(night_values(up_rows, "up_mbps"))
    return f"UP {best['up_mbps']:g} Mbps, measured {hours:.1f} h ago (2 MB upload, night only){usual}"


def transfer_rates(text):
    """(tunnel MB/s, direct MB/s) from one router read of `curl -w` lines, or (None, None).

    The read prints one line per request: `TUNNEL <http_code> <speed_download> <size_download>
    <exitcode>` for the normal path and `DIRECT ...` for the same request bound to the WAN
    interface. A line is a rate only when curl itself succeeded (exit 0), got an HTTP 200 and the
    whole body: an error response still reports a byte count and a speed, and a transfer cut off
    mid-body can still report the requested size on some curl builds, so a full-size body alone
    would turn a 5xx page or a truncated transfer into a measured rate. A missing, failed or short
    read is None for that path, never zero, so a dead probe cannot look like a stopped tunnel.
    """
    out = {"TUNNEL": None, "DIRECT": None}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) != 5 or parts[0] not in out or parts[1] != "200" or parts[4] != "0":
            continue
        try:
            speed, size = float(parts[2]), int(parts[3])
        except ValueError:
            continue
        if size >= TRANSFER_BYTES:
            out[parts[0]] = speed / 1e6
    return out["TUNNEL"], out["DIRECT"]


TRANSFER_CMD = (
    'for mode in TUNNEL DIRECT; do '
    'iface=""; [ $mode = DIRECT ] && iface="--interface eth0"; '
    'printf "%s " $mode; curl -s -f $iface --max-time 20 -o /dev/null '
    '-w "%{http_code} %{speed_download} %{size_download} %{exitcode}\\n" '
    f'"https://speed.cloudflare.com/__down?bytes={TRANSFER_BYTES}"; done')


def transfer_text(tunnel, direct, collapse=True):
    """The TRANSFER line: both rates with the tunnel/direct ratio, or UNKNOWN per missing path.

    `collapse=False` keeps the ratio but drops the COLLAPSE marker, for a run too short to
    call one: one 1 MB pair moves several-fold within minutes (see docs/network-view.md).
    """
    if tunnel is None and direct is None:
        return "UNKNOWN (no transfer measured)"
    if tunnel is None:
        return f"tunnel UNKNOWN, direct {direct:.1f} MB/s"
    if direct is None:
        return f"tunnel {tunnel:.2f} MB/s, direct UNKNOWN"
    # Name the direction from the two rates: live 2026-12-14 06:41Z the line read
    # "tunnel 1.97 MB/s vs direct 1.1 MB/s, tunnel 0.5x slower" while the tunnel
    # was the faster path, because the ratio was always direct/tunnel and the
    # word was always "slower". A fraction below 1 is not a slowdown.
    ratio = direct / tunnel if tunnel > 0 else None
    if ratio is None:
        return f"tunnel {tunnel:.2f} MB/s vs direct {direct:.1f} MB/s"
    shown = (lambda x: f"{x:.0f}" if x >= 10 else f"{x:.1f}")
    if tunnel > direct:
        return f"tunnel {tunnel:.2f} MB/s vs direct {direct:.1f} MB/s, tunnel {shown(tunnel / direct)}x faster"
    if tunnel == direct:
        return f"tunnel {tunnel:.2f} MB/s vs direct {direct:.1f} MB/s, the same rate"
    verdict = " COLLAPSE" if collapse and ratio >= TRANSFER_COLLAPSE_RATIO else ""
    return f"tunnel {tunnel:.2f} MB/s vs direct {direct:.1f} MB/s, tunnel {shown(ratio)}x slower{verdict}"


def _run_transfer(text_fn):
    """One bounded transfer pair read from the router, or (None, None) when the read itself failed."""
    try:
        if text_fn is None:
            r = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "router", TRANSFER_CMD],
                capture_output=True, text=True, timeout=60)
            # ssh exits 255 when the connection itself failed (no lines, or a partial one); the
            # remote loop's own status is curl's last one, which transfer_rates judges per line
            # from the exitcode field, so a failed DIRECT leg must not discard a good TUNNEL line.
            if r.returncode == 255:
                return None, None
            text = r.stdout
        else:
            text = text_fn(TRANSFER_CMD)
        return transfer_rates(text)
    except (OSError, subprocess.SubprocessError):
        return None, None


def pair_medians(pairs):
    """(median tunnel, median direct) over the measured pairs, or the single one there is."""
    tunnels = [t for t, _ in pairs if t is not None]
    directs = [d for _, d in pairs if d is not None]
    return (statistics.median(tunnels) if tunnels else None,
            statistics.median(directs) if directs else None)


def transfer_run_text(pairs):
    """The TRANSFER line judged on a run of pairs: medians, and COLLAPSE only from enough of them.

    One pair read 3.5x slower and the next 8.8x with the tunnel in the same state, so the
    ten-times mark on one sample says nothing. The marker needs TRANSFER_COLLAPSE_PAIRS
    measured pairs; the median of the kept pairs then has to clear the same ten-times mark.
    A latest pair with a missing leg is shown as it is, UNKNOWN on that leg: folding it into the
    medians would let older good numbers hide a tunnel that just stopped answering.
    """
    latest = pairs[-1]
    if latest[0] is None or latest[1] is None:
        return transfer_text(*latest, collapse=False)
    complete = [p for p in pairs if p[0] is not None and p[1] is not None]
    tunnel, direct = pair_medians(complete)
    text = transfer_text(tunnel, direct, collapse=len(complete) >= TRANSFER_COLLAPSE_PAIRS)
    if len(complete) > 1:
        # The median hides the spread that made the marker unreliable: five pairs minutes apart read
        # the tunnel 0.64-1.64 MB/s in the same state (network/tunnel-transfer-variance-2026-12-16-0222.md),
        # so "7.1x slower COLLAPSE (median of 6 pairs)" cannot tell a reader whether every pair agreed or
        # one wild one moved it. The tunnel range names that spread beside the median it comes from.
        tunnels = [t for t, _ in complete]
        text += f" (median of {len(complete)} pairs, tunnel {min(tunnels):.2f}-{max(tunnels):.2f})"
    return text


def _transfer_run_load(now=None):
    """(pairs, read_at) of the persisted transfer run, oldest pair first; a missing or malformed file is no run.

    Only measured pairs are stored (each leg a number), so a loaded pair is as trustworthy as a
    fresh one: a bad line is dropped, never read as a rate or as a missing leg. The read time is
    what lets a restarted view show the run's median with its real age instead of as freshly read.
    A read time a minute or so ahead is clock skew and is clamped to now, so the pair is not spent
    again; a run stamped further ahead than that is untrusted (a clock stepped back or a damaged
    file) and dropped whole, so a future `at` cannot suppress fresh pairs or print a negative age.
    A run recorded at a different transfer size is dropped: mixing 1 MB completion rates with
    10 MB bulk rates would compare two different things in one median.
    """
    now = time.time() if now is None else now
    try:
        data = json.loads(TRANSFER_RUN_FILE.read_text())
    except (OSError, ValueError):
        return [], 0.0
    pairs, read_at = [], 0.0
    if isinstance(data, dict) and data.get("bytes") == TRANSFER_BYTES:
        at = data.get("read_at")
        read_at = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else 0.0
        if read_at > now + TRANSFER_FUTURE_SKEW_S:
            return [], 0.0
        read_at = min(read_at, now)
        for item in data.get("pairs") or []:
            if (isinstance(item, list) and len(item) == 2
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in item)):
                pairs.append((float(item[0]), float(item[1])))
    return pairs[-TRANSFER_SAMPLES:], read_at


def _transfer_run_store(pairs, read_at):
    """Write the run back, best-effort: a failed write loses only the marker's memory across restarts."""
    try:
        TRANSFER_RUN_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = TRANSFER_RUN_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"read_at": read_at, "bytes": TRANSFER_BYTES,
                                   "pairs": [[t, d] for t, d in pairs]}))
        tmp.replace(TRANSFER_RUN_FILE)
    except OSError:
        pass


def _store_transfer(store, tunnel, direct, now, persist=False):
    """Record one transfer attempt in `store`: a measured pair joins the run, a total failure only marks it.

    `persist` writes the run to TRANSFER_RUN_FILE. Only the canonical `_transfer` run is stored:
    the DOWN-verdict copy keeps its own attempt's clause and would otherwise duplicate each pair.
    """
    if tunnel is None and direct is None:
        store["failed_at"] = now
    else:
        pairs = store.setdefault("pairs", [])
        pairs.append((tunnel, direct))
        del pairs[:-TRANSFER_SAMPLES]
        store["text"], store["read_at"], store["failed_at"] = transfer_run_text(pairs), now, None
        if persist:
            _transfer_run_store(pairs, now)


def down_check_clause(tunnel, direct):
    """Plain words for one transfer pair measured while the verdict is DOWN.

    Only a measured per-path result names a leg: a direct download that arrived beside a tunnel
    download that did not is the tunnel leg not answering, and the mirror image is the direct
    WAN leg. Both paths measured names no leg (a collapse ratio is already in the line's text),
    and neither measured cannot tell tunnel from ISP — failed or short reads are None, never zero.
    """
    if tunnel is not None and direct is not None:
        return (f"tunnel {tunnel:.2f} MB/s, direct {direct:.1f} MB/s both measured,"
                " so this check alone does not name a leg")
    if direct is not None:
        return f"direct {direct:.1f} MB/s measured, tunnel UNKNOWN, so the tunnel leg is the one not answering"
    if tunnel is not None:
        return f"tunnel {tunnel:.2f} MB/s measured, direct UNKNOWN, so the direct WAN leg is the one not answering"
    return "neither path measured, so this check cannot tell tunnel from ISP"


def transfer_line(now=None, text_fn=None, down=False):
    """TUNNEL TRANSFER: one bounded 10 MB download each way, cached for TRANSFER_EVERY_S.

    Read-only on the router. `text_fn` runs the ssh read (injected in tests). The age is that of
    the last measured reading; a failed retry keeps the older number but marks it FAILED, so a dead
    probe never looks like a fresh calm rate, and the cache keeps a failed read too so a dead ssh
    path is not retried every redraw.

    While `verdict` is DOWN the half-hour cache cannot tell tunnel from ISP in the moment, so
    a fresh bounded pair is forced at most every TRANSFER_DOWN_EVERY_S (`_transfer_down` keeps
    that attempt's own clause apart from the cached line, and a measured pair also refreshes the
    cached line). A DOWN clause names a leg only from measured per-path results (see
    `down_check_clause`); an unmeasured pair says it cannot tell.

    A redraw within TRANSFER_REDRAW_MIN_S of the last try reuses it whatever the cache says: the
    view redraws every few seconds and this is the only reading that leaves the host, so an
    expired cache must not turn each redraw into a fresh ssh wait.
    """
    now = time.time() if now is None else now
    if not _transfer["pairs"]:
        # A restarted view starts from the persisted run, so the median and COLLAPSE are judged
        # on the same history a re-exec onto a new pin would otherwise wipe. Its read time is
        # kept too: a loaded run shows with its real age, never as freshly measured.
        pairs, read_at = _transfer_run_load(now)
        if pairs:
            _transfer["pairs"], _transfer["read_at"] = pairs, read_at
            # The last attempt was when that pair was measured, so a restarted view waits out the
            # rest of TRANSFER_EVERY_S instead of forcing a fresh 10 MB pair on every re-exec.
            _transfer["at"] = read_at
            _transfer["text"] = transfer_run_text(pairs)
    if now - _transfer_attempted_at[0] < TRANSFER_REDRAW_MIN_S:
        pass  # reuse the last attempt's numbers and DOWN clause; their ages say how old
    elif down and now - _transfer_down["at"] >= TRANSFER_DOWN_EVERY_S:
        _transfer_attempted_at[0] = now
        _transfer_down["at"] = now
        tunnel, direct = _run_transfer(text_fn)
        _store_transfer(_transfer_down, tunnel, direct, now)
        _transfer_down["tunnel"], _transfer_down["direct"] = tunnel, direct
        _transfer_down["clause"] = down_check_clause(tunnel, direct)
        if tunnel is not None or direct is not None:
            _transfer["at"] = now
            _store_transfer(_transfer, tunnel, direct, now, persist=True)
    elif not down and now - _transfer["at"] >= TRANSFER_EVERY_S:
        _transfer_attempted_at[0] = now
        _transfer["at"] = now
        tunnel, direct = _run_transfer(text_fn)
        _store_transfer(_transfer, tunnel, direct, now, persist=True)
    if _transfer["text"] is None:
        base = "UNKNOWN (no transfer measured)"
    else:
        age_s = now - _transfer["read_at"]
        failed = "  FAILED RETRY" if _transfer.get("failed_at") is not None else ""
        stale = "  STALE" if age_s > TRANSFER_MAX_AGE_S else ""
        base = f"{_transfer['text']} ({int(age_s)} s ago){failed}{stale}"
    if down and _transfer_down.get("clause"):
        down_age = int(now - _transfer_down["at"])
        base += f"; during DOWN checked {down_age} s ago: {_transfer_down['clause']}"
    return base

SINGBOX_LOG = SITE / "analysis" / "router-singbox-stream.log"
SINGBOX_STATUS = SITE / "analysis" / "router-singbox-stream.status.json"
SINGBOX_STALE_S = 15 * 60  # the collector runs every 2 min; fifteen minutes without a success is stale
SINGBOX_SPARK_MIN = 40     # minutes of history a per-minute count needs before it is drawn
SINGBOX_DOMINANT = 0.5     # a destination is named only when it is at least half the hour's lines
SINGBOX_RETRY_MIN = 3     # failed handshake reports needed before their cost is named


def _singbox_dest(text):
    """The ip:port a sing-box dial line names, or None when the line names none."""
    marker = "open connection to "
    at = text.find(marker)
    if at < 0:
        return None
    token = text[at + len(marker):].split(" ", 1)[0]
    host, _, port = token.rpartition(":")
    return token if host and port.isdigit() else None


def _singbox_outbound(text):
    """Which outbound a sing-box line names: 'proxy', 'direct', or None when it names neither.

    This is the only thing in the log that separates "the tunnel is failing" from "the tunnel is
    fine and a direct dial is failing": both kinds carry the same error text.
    """
    if "outbound/vless" in text:
        return "proxy"
    if "outbound/direct" in text:
        return "direct"
    return None

SINGBOX_OUTAGE_MIN = 20      # timed-out dials on one leg before an episode names it
SINGBOX_OUTAGE_DOMINANCE = 10  # ... and that leg at least this many times the other leg


def _singbox_proxy_ep(text):
    """The ip:port a sing-box proxy dial names after "dial tcp", or None."""
    at = text.rfind("dial tcp ")
    if at < 0:
        return None
    token = text[at + len("dial tcp "):].split(":", 1)[0].strip()
    return token or None


def make_singbox_outage_fn(path=None):
    """(a, b) -> clause naming the leg whose dials timed out in [a, b], or "".

    One scan of the collected log at draw time: timeouts by outbound with
    their stamps, then bisect per episode. A leg is named only with at
    least SINGBOX_OUTAGE_MIN timeouts and SINGBOX_OUTAGE_DOMINANCE times
    the other leg, so a handful of timeouts on both sides stays unnamed.
    A tunnel clause says its dials were not reaching the server, never
    that the server itself is down: the ISP path to it looks the same.
    """
    import bisect as _bisect
    from collections import Counter as _Counter
    path = path or SINGBOX_LOG
    proxy, direct, proxy_eps = [], [], []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "i/o timeout" not in line:
                    continue
                out = _singbox_outbound(line)
                if out is None:
                    continue
                stamp = line[:20]
                try:
                    t = nb.utc_epoch(stamp) if stamp.endswith("Z") else None
                except (ValueError, TypeError):
                    t = None
                if t is None:
                    continue
                if out == "proxy":
                    proxy.append(t)
                    proxy_eps.append((t, _singbox_proxy_ep(line)))
                else:
                    direct.append(t)
    except OSError:
        return lambda a, b: ""
    proxy.sort()
    direct.sort()
    proxy_eps.sort(key=lambda item: item[0])

    def clause(a, b):
        def count(times):
            return _bisect.bisect_right(times, b) - _bisect.bisect_left(times, a)
        np_, nd = count(proxy), count(direct)
        if np_ >= SINGBOX_OUTAGE_MIN and np_ >= SINGBOX_OUTAGE_DOMINANCE * max(nd, 1):
            eps = _Counter(ep for t, ep in proxy_eps
                           if a <= t <= b and ep)
            ep_txt = f" ({eps.most_common(1)[0][0]})" if eps else ""
            return (f"; sing-box logged {np_} tunnel dial timeouts reaching its server{ep_txt}"
                    f" and {nd} direct dial timeouts inside it, so tunnel dials were"
                    " not reaching the server (the server or the path to it),"
                    " not a direct-WAN failure")
        if nd >= SINGBOX_OUTAGE_MIN and nd >= SINGBOX_OUTAGE_DOMINANCE * max(np_, 1):
            return (f"; sing-box logged {nd} direct dial timeouts and {np_} tunnel"
                    " dial timeouts inside it, so the failing leg was the direct"
                    " WAN, not the tunnel")
        return ""

    return clause


def _singbox_kind(text):
    """The short kind of one sing-box log line, in the log's own wording."""
    if "i/o timeout" in text:
        return "dial timeout"
    # "report handshake success" first: sing-box wraps it around a failed
    # handshake report of the inbound connection AFTER the outbound dial
    # succeeded (route/conn.go). The wrapped error is the inbound side's own:
    # "connection refused" (8619 lines), "connection reset by peer" (687) and
    # "connection timed out" (83) in the retained log to 2026-12-15, all raised
    # by gLazyConn.HandshakeContext (sing-tun's gvisor TCP endpoint) -- the UDP
    # path's report only releases its packet and cannot fail. Such a line names
    # no outbound and no destination, so counted as a plain "connection
    # refused" beside a flood of dial timeouts it would read as the same
    # failure when it is the other half of the connection; the reset and
    # timeout variants fell into "other" and were lost from the dominant-kind
    # count for the same reason.
    if "report handshake success" in text:
        for err, kind in (("connection refused", "handshake reply refused"),
                          ("connection reset by peer", "handshake reply reset"),
                          ("connection timed out", "handshake reply timed out")):
            if err in text:
                return kind
        return "handshake reply other"
    if "connection refused" in text:
        return "connection refused"
    if "icmp is not supported" in text:
        return "icmp unsupported"
    return "other"


def _singbox_retry_cost(text):
    """Seconds a failed handshake report took before sing-box gave up on it, or None.

    The line is "<LEVEL>[<n>] [<conn> <duration>] connection: report handshake success: <error>"
    (`_singbox_kind` keeps the wrapped error apart). The duration is how long the encrypted setup
    of that connection took before it failed and was retried, which is the cost the household pays
    per attempt: measured on the router 2026-12-15, the hour's reports had a median of 0.65 s and
    a max of 2.9 s while the direct WAN handshake took 0.15 s.
    """
    if "report handshake success" not in text:
        return None
    m = re.search(r"\[\d+ ([0-9.]+)(m?s)\]", text)
    if not m:
        return None
    v = float(m.group(1))
    return v / 1000 if m.group(2) == "ms" else v


def _singbox_counts(now, path=None, minutes=60):
    """Per-minute counts of sing-box log lines for the last `minutes`, oldest first, and the totals.

    Every line the collector stored already starts with its UTC stamp, so the minutes come from the
    lines themselves; a minute with no line is a zero only when the log covers it, which the caller
    decides from the newest stamp. Unstamped or unparseable lines are skipped, never counted as calm.
    `kinds` counts the hour's lines by `_singbox_kind` and `dests` by `_singbox_dest`: a flood is
    named by what it is, not only by how many lines it made. `outbounds` counts the hour's lines by
    `_singbox_outbound` (a line naming neither outbound is not counted): the tunnel's own failures
    and a direct dial's failures are different problems and must not share one number.

    Only the last `minutes` are counted in detail, but `total` and `newest` cover the whole log.
    A cold draw used to parse every stored stamp (~155k lines, ~1.5 s): the stamps are fixed-width
    UTC, so a line whose stamp sorts before the window start (lexicographic order is chronological
    for this format, shape-checked first) can only add to `total` — no parse. `newest` is the max
    over the parsed window lines; a pre-window line cannot be newer than the window start, so
    skipping its parse cannot hide a newer stamp. When no line falls in the window, `newest` stays
    None and the caller names no covered span, as before.
    """
    path = path or SINGBOX_LOG
    counts = [0] * minutes
    kinds = {}
    dests = {}
    outbounds = {}
    total = 0
    retry_costs = []
    newest = None
    window_start = now - minutes * 60
    # Every stored line counted per hour, whole log included: the retention is 3 days, so this is
    # ~72 hours and gives "about usual" a baseline the window alone cannot (a 347-line hour looks
    # like a flood or like nothing without one).
    hour_counts = {}
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(window_start))
    # Fixed-position shape: digits and separators of "%Y-%m-%dT%H:%M:%SZ" at their places.
    # The shape verdict depends only on the minute prefix (everything but the seconds), and a
    # day of log spans ~5k minutes, so cache it per prefix: the per-line cost left is the string
    # compare against the cutoff. A cached verdict is exact for every stamp sharing the prefix.
    def _shaped(s):
        return (len(s) == 20 and s[4] == "-" and s[7] == "-" and s[10] == "T"
                and s[13] == ":" and s[16] == ":" and s[19] == "Z"
                and s[:4].isdigit() and s[5:7].isdigit() and s[8:10].isdigit()
                and s[11:13].isdigit() and s[14:16].isdigit())
    shape_by_minute = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                stamp = line[:20]
                if not stamp.endswith("Z"):
                    continue
                # Shape first: lexicographic order is chronological only for this exact format.
                if stamp < cutoff:
                    verdict = shape_by_minute.get(stamp[:16])
                    if verdict is None:
                        verdict = _shaped(stamp)
                        shape_by_minute[stamp[:16]] = verdict
                    if verdict and stamp[17:19].isdigit():
                        total += 1
                        hour_counts[stamp[:13]] = hour_counts.get(stamp[:13], 0) + 1
                        continue
                try:
                    t = nb.utc_epoch(stamp)
                except (ValueError, TypeError):
                    continue
                total += 1
                newest = t if newest is None else max(newest, t)
                hour = time.strftime("%Y-%m-%dT%H", time.gmtime(t))
                hour_counts[hour] = hour_counts.get(hour, 0) + 1
                idx = int((t - window_start) // 60)
                if 0 <= idx < minutes:
                    counts[idx] += 1
                    kind = _singbox_kind(line)
                    kinds[kind] = kinds.get(kind, 0) + 1
                    dest = _singbox_dest(line)
                    if dest is not None:
                        dests[dest] = dests.get(dest, 0) + 1
                    outbound = _singbox_outbound(line)
                    if outbound is not None:
                        outbounds[outbound] = outbounds.get(outbound, 0) + 1
                    cost = _singbox_retry_cost(line)
                    if cost is not None:
                        retry_costs.append(cost)
    except FileNotFoundError:
        return None, 0, None, {}, {}, {}, [], {}
    except OSError:
        return None, 0, None, {}, {}, {}, [], {}
    return counts, total, newest, kinds, dests, outbounds, retry_costs, hour_counts


def usual_hours_phrase(hour_counts, hour, now, min_hours=12):
    """This hour's error count against the stored earlier hours, or "" when there is no baseline.

    The window alone cannot say whether 347 lines is a flood: the collector keeps three days, so
    every complete earlier hour of the stored log is a baseline (the current hour is partial and
    is left out; an hour counts only when it is fully in the past). Counts vary several-fold
    within a day, so only a quarter above or below the median is named, the same band as the
    uplink trend; otherwise "about usual" with the median.
    """
    cur_hour = time.strftime("%Y-%m-%dT%H", time.gmtime(now))
    earlier = sorted(c for h, c in hour_counts.items() if h < cur_hour)
    if len(earlier) < min_hours:
        return ""
    med = earlier[len(earlier) // 2]
    if med <= 0:
        return ""
    if hour > 1.25 * med:
        return f"busier than usual ({med:.0f} per hour over {len(earlier)} earlier hours)"
    if hour < 0.75 * med:
        return f"quieter than usual ({med:.0f} per hour over {len(earlier)} earlier hours)"
    return f"about usual ({med:.0f} per hour over {len(earlier)} earlier hours)"


def singbox_line(now=None, path=None, status_path=None):
    """ERROR lines the router's sing-box logged in the last hour, in plain words, with a per-minute spark.

    The tunnel's state (up, carrying bytes) can look healthy while its own dials hang for seconds, so
    the router's own error log is counted. Only lines the collector actually stored are counted, and
    the status file's last success says whether the collector is alive: a dead collector is UNKNOWN,
    never a quiet router. The log keeps everything since it started, so the total is named as
    "stored". The hour's count covers only the time the newest stored line actually reaches: a
    log whose newest line is an hour old says "over the last 0 s", not a calm hour. The dominant
    kind is `_singbox_kind`'s: "handshake reply refused" is kept apart from a dial's "connection
    refused", because it is sing-box failing to write the inbound's reply after the outbound
    connected, and a reader would otherwise pair it with the dial timeouts it does not belong to.
    """
    now = time.time() if now is None else now
    status_path = status_path or SINGBOX_STATUS
    counts, total, newest, kinds, dests, outbounds, retry_costs, hour_counts = _singbox_counts(now, path, minutes=60)
    if counts is None:
        return "UNKNOWN (no sing-box log collected yet)"
    last_ok = None
    try:
        with open(status_path, encoding="utf-8") as fh:
            status = json.load(fh)
        if status.get("last_success"):  # the last success is named even when the newest try failed
            last_ok = nb.utc_epoch(status["last_success"])
    except (OSError, ValueError, TypeError):
        last_ok = None
    age_txt = "collector never succeeded" if last_ok is None else f"collector last read {(now - last_ok) / 60:.0f} min ago"
    stale = "" if last_ok is not None and now - last_ok <= SINGBOX_STALE_S else "  STALE"
    hour = sum(counts)
    span_txt = ""
    if newest is not None:
        covered_s = max(0, min(3600, newest - (now - 3600)))
        span_txt = f" over the last {covered_s / 60:.0f} min" if covered_s >= 60 else f" over the last {covered_s:.0f} s"
    if hour == 0:
        kind = "no error lines"
    elif hour == 1:
        kind = "1 error line"
    else:
        kind = f"{hour} error lines"
    line = f"{kind}{span_txt}, {total} stored in the retained log; {age_txt}{stale}"
    if hour:
        top_kind, top_n = max(kinds.items(), key=lambda kv: kv[1])
        if top_n >= hour * SINGBOX_DOMINANT:
            line += f"; mostly {top_kind} ({top_n} of {hour})"
        top_dest, dest_n = max(dests.items(), key=lambda kv: kv[1], default=(None, 0))
        if top_dest is not None and dest_n >= hour * SINGBOX_DOMINANT:
            line += f" to {top_dest}"
        # Only outbound-tagged lines are counted, so the split is named only when it explains most
        # of the hour; otherwise the untagged remainder would make "direct 130" look like all of it.
        # A single outbound is named only when it is nearly everything, since "(direct, of 245)"
        # says nothing a reader would not assume.
        tagged = sum(outbounds.values())
        proxy, direct = outbounds.get("proxy", 0), outbounds.get("direct", 0)
        if tagged and tagged >= hour * SINGBOX_DOMINANT and (proxy or direct):
            if proxy and direct:
                line += f"; {proxy} tunnel, {direct} direct (of {tagged} that name an outbound)"
            else:
                only, name = (proxy, "tunnel") if proxy else (direct, "direct")
                line += f"; {only} of {tagged} tagged lines {name}"
        if len(retry_costs) >= SINGBOX_RETRY_MIN:
            retry_costs.sort()
            line += (f"; retried handshakes cost a median {retry_costs[len(retry_costs) // 2]:.2f} s"
                     f" (max {retry_costs[-1]:.1f} s, {len(retry_costs)} of them)")
        usual = usual_hours_phrase(hour_counts, hour, now)
        if usual:
            line += f"; {usual}"
    peak = max(counts)
    if hour and peak and sum(1 for c in counts if c) >= SINGBOX_SPARK_MIN:
        line += f"; per minute {spark(counts, 40)}"
    return line


def probe_cadence_phrase(data):
    """How far apart the recent probes are, measured from their own timestamps.

    The duty's period is a deployment detail; deriving the phrase from recorded rows keeps the
    window honest if that period changes or a producer slows to a crawl.
    """
    ts = []
    for row in data[-41:]:
        try:
            ts.append(nb.utc_epoch(row["at"]))
        except (KeyError, TypeError, ValueError):
            continue
    gaps = sorted(b - a for a, b in zip(ts, ts[1:]) if 0 < b - a)
    if not gaps:
        return "probe cadence UNKNOWN"
    med = gaps[len(gaps) // 2]
    if med < 90:
        return f"probes about {med:.0f} s apart"
    return f"probes about {med / 60:.1f} min apart"


def probe_age_line(data, a=None, n=40, skipped=0, holes=0):
    """The 'last probe' header line; the cadence and any staleness are both measured.

    The per-site rows, gateway and outage list carry no freshness of their own: after the producer
    stops, their last numbers stay on screen and "failed in last 40: 0" reads calm. This header
    governs all of them, so it says STALE as well as showing an age that a reader must interpret.
    `skipped` lines held no readable row and were dropped: named, so the rows around them do not
    read as a whole log. `holes` lines began with NUL bytes and kept the row behind them (a row
    allocated at shutdown, overwritten in place by the next append; probe.jsonl 2026-12-18): the
    reading is on screen, and the reader is told its line was damaged rather than that nothing
    happened.
    """
    if a is None and data:
        a = age(data[-1])
    age_txt = "%ds ago" % a if a is not None else "never"
    stale = "  STALE" if a is not None and a > STALE_S else ""
    unreadable = f"   {skipped} unreadable log line{'s' if skipped != 1 else ''} skipped, not calm" if skipped else ""
    recovered = (f"   {holes} row{'s' if holes != 1 else ''} kept from lines damaged "
                 f"at a restart") if holes else ""
    return (f"  last probe: {age_txt}{unreadable}{recovered}   "
            f"({probe_cadence_phrase(data)}; sparklines = last {n} probes unless labelled){stale}")


def draw():
    history = rows(PHASE_HISTORY_ROWS)
    unreadable = nb.SKIPPED_LINES[0]  # the decoder counted lines it dropped for holding no row
    holes = nb.NUL_HOLES[0]  # lines that began with NUL bytes and still carried a row
    data = history[-1440:]
    facts = usuality_facts(data)
    last = data[-1] if data else None
    a = age(last) if last else None
    # 79 columns at 80: the title is the frame's header and must not wrap.
    sha, committed = VERSION
    # A short clean sha rides in the never-cut title (64 cols) instead of
    # spending its own row: live 2026-12-14 17:58Z at 80x24 the standalone
    # view-code row was cut every frame, so the pane never proved which
    # snapshot ran. A dirty ("+ uncommitted edits") or UNKNOWN sha keeps
    # the standalone row with its committed/loaded ages, as before.
    code_txt = f"code {sha}; " if len(sha) <= 12 and "+" not in sha else ""
    stamp_txt = time.strftime('%H:%M:%SZ', time.gmtime())
    out = [f"MISHE NETWORK  {stamp_txt}   {code_txt}UNKNOWN if not measured", ""]
    if not code_txt:
        committed_txt = f", committed {(time.time() - committed) / 3600:.1f} h ago" if committed else ""
        out.append(f"  view code {sha}{committed_txt}; this copy loaded {time.time() - STARTED:.0f} s ago")
    refused = refused_line()
    if refused:
        out.append(refused)
    out.append(f"  HOME INTERNET: {headline_state(verdict(last, a), data, facts=facts)}")
    out.append(probe_age_line(data, a, min(len(data), 40), skipped=unreadable, holes=holes))
    out.append("")
    out.append("  ROUTER AND LOCAL LINK (ping, average of 5)")
    out.append(gateway_line(data))
    out.append("")
    out.append("  INTERNET (secure web pages, full time to finish)")
    out.append(web_line("gstatic.com", "gstatic", data))
    out.append(web_line("cloudflare.com", "cloudflare", data))
    out.append(dns_line(data))
    out.append(host_busy_line(data))
    out.append("  WHERE TIME GOES  " + phase_line(data, facts=facts, baseline_data=history,
                                                endpoint_rows=endpoint_rtt_rows(),
                                                direct_rows=direct_handshake_rows()))
    # A flagged slowdown gets one short row of its own on a narrow pane: there
    # WHERE TIME GOES is cut first (80x24 omitted it every frame), so the
    # phase behind the headline was invisible exactly when it mattered. A wide
    # pane already shows the note below with the same phase and its span.
    brief = _slowdown_brief(facts) if shutil.get_terminal_size().columns < NARROW_COLS else ""
    if brief:
        out.append("  SLOW PHASE    " + brief)
    out.append("  TUNNEL TRANSFER  " + transfer_line(down=verdict(last, a).startswith("DOWN")) + "   (read-only; 10 MB each way)")
    # A long run's clause can exceed the 172-column pane: continue it on an indented row, not a wrap.
    # Walk the full retained probe history, not the 1440-row trend/outage slice: the handshake
    # baseline above already spans that history (25 days), and the slice's 3.4 days understated a
    # slow run that the loaded rows show lasting 164 h (live 2026-12-24 08:12Z: 82 h on the slice).
    slow_rows = textwrap.wrap(slow_since_line(history), width=172 - 16, break_long_words=False) or [""]
    out.append("  SLOW SINCE    " + slow_rows[0])
    out.extend(" " * 16 + row for row in slow_rows[1:])
    out.append(usuality_line(data, facts=facts))
    out.append(spike_share_line(facts))
    out.append("")
    out.append("  SPEED         " + speed_line(nb_speed_rows()))
    out.append("  UPLOAD        " + speed_up_line(nb_speed_up_rows()))
    guard_now = guard_line()
    guard_holding = guard_now.startswith(("TRIPPED", "TRIP RECORD"))
    out.append("  PAPERVPN END  " + endpoint_rtt_line(endpoint_rtt_rows(), guard_holding=guard_holding)
               + "   (router eth0 ping and direct handshake, read-only)")
    out.append("")
    out.append("  OUTAGES (home internet DOWN, from the probes)")
    out.extend(outage_lines(data, containment_pause, router_reboots(),
                            singbox=make_singbox_outage_fn(), boot_logs=router_boot_logs()))
    # A long device name or several weak clients must not wrap the row and push the frame's header
    # off the pane; wifi_pane_rows moves the overflow to an indented continuation row.
    wifi_note = f"   (read-only; weak below {WEAK_WIFI_DBM} dBm; names recorded)"
    out.extend(wifi_pane_rows(wifi_line(), wifi_note))
    out.append("  WI-FI RADIO   " + wifi_radio_line() + "   (read-only iwinfo on the router)")
    quality = wifi_quality_line().split("\n")
    out.append("  WI-FI QUALITY " + quality[0])
    out.extend(" " * 16 + extra for extra in quality[1:])
    out[-1] += "   (read-only router counters)"
    rate_step = wifi_rate_step_note()
    if rate_step:
        # The link-rate step explains the band's quality trouble and stays visible at the wide
        # 192x42 pane, where RECORDED 5-MIN is the first row the fitting cuts. One row per
        # client step so the narrow 80-column pane shows every step, not only the first.
        out.extend(" " * 16 + part for part in rate_step.split("\n"))
    out.append("  RECORDED 5-MIN " + recorded_clients_line())
    out.append("  ROUTER        " + router_facts() + "   (read-only)")
    out.append("  UPLINK        " + uplink_line() + "   (read-only)")
    out.append("  WAN LINK      " + wan_link_line() + "   (read-only, speed and carrier drops)")
    out.append("  UPLINK RATE   " + uplink_rate_line())
    out.append("  TCP RETRANS   " + tcp_retrans_line() + "   (read-only, the router's own TCP counters)")
    out.append("  ROUTER LOAD   " + router_health_line() + "   (read-only, one read per 5 min)")
    out.append("  DEVICE PING   " + devices_line() + "   (named household devices, read-only pings)")
    out.append("  VPN           " + vpn_line() + "   (read-only, router process list and tun0)")
    out.append("  HOST GUARD    " + guard_line(router_read_at=router_read_at_s()) +
               "   (read-only, trip marker and trip records)")
    out.append("  sing-box LOG  " + singbox_line() + "   (read-only, the router's own error lines)")
    exit_lines = exit_line().split("\n")
    out.append("  EXIT NODE     " + exit_lines[0] + "   (read-only, the egress duties' files)")
    out.extend(exit_lines[1:])
    out.append("")
    out.append("  note: pings to public addresses are not used: the router answers them itself,")
    out.append("  so they look fast even when the internet is down. Internet checks are secure page loads.")
    size = shutil.get_terminal_size()
    # The printed frame ends with a newline, so leave one row for it. Floors
    # keep a degenerate inherited size from hiding the verdict; the width
    # keeps its 192-column ceiling.
    # PANE_ROWS is only the default for callers that pass no size (tests,
    # _fit_pane's own default): a real terminal is fitted to what it has, not
    # capped at a remembered pane. Live 2026-12-14 22:20Z the pane was 53 rows
    # and 9 readings were cut every frame (the router and uplink counters,
    # ROUTER LOAD) because the cap was still 41 from the 192x42 pane of
    # 2026-12-12; the unwrapped frame was 52 rows. Row growth stays bounded by
    # the frame's own length, and a small pane (80x24) keeps the old floors.
    if FULL_FRAME:
        # `--once --full`: the whole frame, uncut, for a reader who wants the
        # readings the pane's cut note only names (the pane itself stays fitted).
        return "\n".join(out)
    max_rows = max(8, size.lines - 1)
    max_cols = min(PANE_COLS, max(40, size.columns))
    return "\n".join(_fit_pane(out, max_rows=max_rows, max_cols=max_cols))


FULL_FRAME = False  # set by `--once --full`: draw() skips the pane fit
PANE_ROWS, PANE_COLS = 41, 192  # defaults for a large pane; draw() fits the actual terminal


# DEVICE PING is cut last: _fit_pane truncates it to one short row (the trend
# clauses are the expendable part), and when a device is UNKNOWN that head is
# the reading itself. Live 2026-12-12 15:46Z: "UNKNOWN: iMac-Rozalia not
# answering…" was cut in the first group, hiding a silent household device.
_CUT_RANK = (
    # Trend commentary goes first on a wide pane too: live 2026-12-16 05:26Z
    # at 192x42, SPIKES/USUAL/SLOW SINCE/HOST BUSY were not in _CUT_RANK at
    # all, so every router counter (ROUTER, UPLINK, WAN LINK, UPLINK RATE,
    # TCP RETRANS, ROUTER LOAD, PAPERVPN END) was cut while those rows
    # stayed. The narrow pane already cuts these first (80x24, 2026-12-13).
    # WHERE TIME GOES / TUNNEL TRANSFER stay out of the wide rank: they are
    # the current slowdown's leg and tunnel-vs-direct answer, not commentary.
    ("  HOST BUSY", "  SPIKES", "  USUAL", "  SLOW SINCE"),
    # First the detail a reader can live without: the recorded client read.
    # ROUTER LOAD goes with the second group: it is the row that says why the
    # router read is held off or alarms, and cutting it first left the pane
    # with the breach named nowhere (live 2026-12-15 01:15Z: RED 53 min,
    # ROUTER LOAD cut from a 53-row pane while UPLINK RATE detail stayed).
    ("  RECORDED 5-MIN",),
    # Then whole sections, one at a time: the router counters and the
    # papervpn endpoint. Each cut takes the section's row with every wrapped
    # continuation, so no band, unit or sparkline is left behind.
    ("  ROUTER LOAD", "  ROUTER  ", "  UPLINK ", "  WAN LINK", "  UPLINK RATE", "  TCP RETRANS", "  PAPERVPN END"),
    ("  VPN ", "  HOST GUARD", "  sing-box LOG"),
    # Speed is cut only after the counters above: live 2026-12-13 03:52Z the
    # 80x24 pane cut SPEED/UPLOAD in the second group, so the charter's
    # "how fast" answer never reached the household pane while ROUTER LOAD
    # detail and uplink counters survived.
    ("  SPEED ", "  UPLOAD "),
    ("  DEVICE PING",),
)

NARROW_COLS = 120  # below this, a row is shortened to one row instead of wrapped

def _clause_bounds(row):
    """Indices of `;` and `,` outside parentheses, in order."""
    depth, out = 0, []
    for i, ch in enumerate(row):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and ch in ";,":
            out.append(i)
    return out


AGE_CHARS = 30  # the longest age phrase kept: "measured 6.1 h ago", "read 112 s ago"
_OLD_AGE_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:s|sec|secs|second|seconds|min|mins|minute|minutes"
    r"|h|hr|hrs|hour|hours|d|day|days)\s+old\b")


def _has_age_phrase(clause):
    """Whether the clause carries an age, including 'N min old' before a note."""
    return " ago" in clause or _OLD_AGE_RE.search(clause) is not None


def _age_phrase(clause):
    """The age itself from a clause: 'measured 6 h ago (5 MB download)' -> 'measured 6 h ago'.

    '' when the clause carries no age. The phrase runs from the word before the
    number to ' ago' or ' old', even when a parenthetical method or a trailing
    note follows it, so a note never hides the freshness. When the clause is
    already short it is returned as written.
    """
    clause = clause.strip().lstrip(";,").strip()
    if len(clause) <= AGE_CHARS:
        return clause
    at = clause.rfind(" ago")
    old = _OLD_AGE_RE.search(clause)
    if at < 0 and old is None:
        return ""
    end = max(at + len(" ago") if at >= 0 else -1, old.end() if old else -1)
    phrase = clause[:end]
    start = max(phrase.rfind(";"), phrase.rfind("("), phrase.rfind(","))
    return phrase[start + 1:].strip()


VERDICT_MARKERS = ("WEAK SIGNAL", "COLLAPSE", "STALE")  # whole markers, longest first


def _verdict_word(row):
    """The row's verdict marker as a standalone word, or "".

    A marker inside a longer word ("(STALE: ...") is that clause's prose, not
    the row's verdict, so only a marker with a word boundary on both sides
    counts.
    """
    for word in VERDICT_MARKERS:
        at = row.rfind(word)
        while at >= 0:
            before = at == 0 or row[at - 1] == " "
            end = at + len(word)
            after = end == len(row) or row[end] in " ;,.)"
            if before and after:
                return word
            at = row.rfind(word, 0, at)
    return ""


def _verdict_tail(row, max_cols, used, already=""):
    """The row's verdict marker, appended when the shortened row has room for it.

    A verdict (`read 1200 s ago  STALE`, `... 5 GHz  WEAK SIGNAL`,
    `... 10x slower) COLLAPSE`) is not an age clause, so the shorteners' age
    tail never carried it: at 80 columns the last-probe header replayed as
    `... last 40 probes …` with STALE gone, and a dead producer's last numbers
    read calm -- exactly what probe_age_line's own docstring says it must not
    do. The same cut dropped WEAK SIGNAL from the Wi-Fi row (its marker rides
    before the read age: `...  WEAK SIGNAL; read 0 s ago`) and COLLAPSE from
    the tunnel transfer row, so this covers every marker in VERDICT_MARKERS,
    wherever it sits: the marker is what a reader needs, and the clause around
    it is detail the cut may spend.

    A marker the kept text already ends with is not repeated, and one is added
    only when the pane can hold it beside the rest (a 40-column pane keeps
    neither), never silently at a normal width.
    """
    word = _verdict_word(row)
    if not word or already.endswith(word):
        return ""
    marker = "  " + word
    return marker if used + len(marker) <= max_cols else ""


def _value_first(row, max_cols):
    """Shorten a reading to one row keeping its label, its measured value and its age.

    A plain clause-boundary cut keeps the leftmost clauses, but a reading's
    number sits mid-row after a long sparkline or a parenthetical: on
    2026-12-13 05:52Z "SPEED         DOWN 37.9 Mbps, …" lost "37.9 Mbps" and
    "DNS lookup 59 ms ▆▁▆…" only kept the sparkline. So the head keeps its
    spacing up to the first value with its unit, the clauses carrying a number
    go in whole next, the sparkline is shortened to the room left, and a short
    age clause is kept last. The marker has its own slot, so a dropped clause
    never glues two words together.
    """
    if len(row) <= max_cols:
        return row
    bounds = _clause_bounds(row)
    if not bounds:
        return _one_row(row, max_cols)
    cuts = bounds + [len(row)]
    clauses = [row[cuts[i]:cuts[i + 1]].strip() for i in range(len(bounds))]
    # The age clause goes last: a web row's "sample 3 s old" is its freshness.
    # Only a short trailing clause is the age: the speed line's "measured 4 h
    # ago (5 MB download...)" is long, and on 2026-12-13 06:26Z the radio row's
    # last clause ("read 26 s ago   (read-only iwinfo on the router)") was
    # treated as the age and its leading ", noise -53 dBm" then printed twice.
    # A long age clause is trimmed to its age phrase rather than dropped: at
    # 80 columns SPEED lost "measured 6.1 h ago" whole, and UPLINK's nested
    # "(since router boot; read 112 s ago)" is not a clause of its own.
    # The row's verdict marker rides the age clause ("read 1200 s ago  STALE")
    # but is not part of the age: _verdict_tail carries it, once.
    age_at = next((i for i in range(len(clauses) - 1, -1, -1)
                   if _has_age_phrase(clauses[i])), None)
    if age_at is not None:
        for word in VERDICT_MARKERS:
            clauses[age_at] = clauses[age_at].replace(word, "")
        clauses[age_at] = clauses[age_at].rstrip()
    age = _age_phrase(clauses[age_at]) if age_at is not None else ""
    marker = " …"
    tail = f"; {age}" if age else ""
    rest = [c for i, c in enumerate(clauses) if c and not (i == age_at and age)]
    # A verdict marker is kept when the pane can hold it, so its width is
    # reserved before the value and clauses are placed.
    stale = _verdict_tail(row, max_cols, len(marker) + len(tail))
    budget = max_cols - len(marker) - len(tail) - len(stale)
    # The label and the first value+unit are the reading itself. The head keeps
    # its exact spacing (the rows are aligned columns), so it is taken verbatim
    # while it fits; only an overflowing head is cut, at a clause boundary after
    # the value.
    head = row[:bounds[0]].rstrip()
    rest_words = ""
    if len(head) <= budget:
        core = head
    else:
        # A head wider than the budget keeps its words through the first
        # value and unit, then the clauses inside it that fit: a bare width
        # cut kept "0.07% of …" without the minutes, and "failed in last 1 …"
        # for 10.
        # The unit ends the first value ("302 ms", "0.07% of"): the word after
        # a number that is not a bare number, else the number's own word.
        words = head.split()
        num_at = next((i for i, w in enumerate(words) if any(ch.isdigit() for ch in w)), None)
        unit_at = num_at
        if num_at is not None and num_at + 1 < len(words) and words[num_at + 1].isalpha():
            unit_at = num_at + 1
        last = words[unit_at] if unit_at is not None else ""
        keep = head[:head.find(last) + len(last)] if last else ""
        if keep and len(keep) <= budget:
            core = keep
            # The head's own remainder is handled next as a clause: it can
            # carry a reading ("failed in last 10: 0" after the sparkline).
            rest_words = head[len(keep):].strip()
        else:
            room_for_head = budget
            core = head[:room_for_head].rstrip()
            if " " in core:
                core = core[:core.rfind(" ")]
            return (core.rstrip() + marker + tail + stale)[:max_cols].rstrip()
    pieces, room = [], budget - len(core)
    # The head's own remainder comes next: a sparkline ("▇▇  failed in last
    # 10: 0") or the rest of a reading ("TCP segments sent in the last 57 min
    # were retransmissions"). A bar run is a shape and may be shortened; the
    # words after it are kept whole first.
    # A measured field of the head (jitter, loss) ranks ahead of the sparkline:
    # the bars are a shape and the field is a reading. Live 80x24 2026-12-21
    # 18:06Z: "router (LAN) 0.5 ms 0% loss jitter 0.01 ms …" kept the jitter,
    # but at 90 columns "jitter 0.06 ms" spent the room the bars needed and at
    # 80 the bars alone pushed it off -- the pane showed a loss and no jitter
    # while the probe had measured one. Head fields go in whole, longest first,
    # each only if it fits, and the sparkline takes whatever room is left.
    if rest_words and room > 4:
        fields = [f for f in re.split(r"\s{2,}", rest_words.strip()) if f]
        # A bar run is a shape, wherever it sits (its own field, or glued one
        # space to the words after it): peel it out before the fields rank.
        bars, words = "", []
        for f in fields:
            toks = f.split(" ")
            run = 0
            while run < len(toks) and toks[run] and all(ch in SPARK for ch in toks[run]):
                run += 1
            if run:
                bars += " " + " ".join(toks[:run]) if bars else " ".join(toks[:run])
            if run < len(toks):
                words.append(" ".join(toks[run:]))
        # A measured field is a reading; a plain word ("0% loss") is context.
        # Numbered fields first, then any other word, each longest first (the
        # most reading per column) and only if it fits whole -- a field cut
        # mid-way drops the number it exists to show. Each occurrence is kept
        # or dropped on its own, because a text can repeat ("jitter 0.06 ms"
        # twice in one row): a keep set of texts charged the first copy and
        # printed both, overflowing the budget (review of 719a82f0b,
        # 2026-12-23). Kept occurrences print in the row's own order, so the
        # shortened row reads as written.
        ranked = sorted(range(len(words)),
                        key=lambda i: (not any(ch.isdigit() for ch in words[i]), -len(words[i])))
        keep, left = set(), room
        for i in ranked:
            if len(words[i]) + 2 <= left:
                keep.add(i)
                left -= len(words[i]) + 2
        for i, field in enumerate(words):
            if i in keep:
                pieces.append(field)
        # The sparkline is shortened while a measured field still fits, and
        # dropped rather than shown beside a reading it pushed off the pane
        # (live 80x24 2026-12-21 18:11Z: "0% loss █" stayed, "jitter 0.06 ms" went).
        if bars and not any(i not in keep and any(ch.isdigit() for ch in f)
                            for i, f in enumerate(words)):
            pieces.append(bars[:max(1, left - 1)])
        room = 0
    # Then the whole clauses, the numbered ones first: a clause cut mid-way
    # can drop the number it exists to show ("failed in last 10:" without its
    # 0), and a repeat is dropped, never printed twice: two bands both print
    # ", noise -53 dBm", and on 2026-12-13 06:26Z the row showed the 2.4 GHz
    # noise twice while the 5 GHz band vanished.
    seen = set()
    # A plain comparison ("about usual", "worse") is a verdict, so it ranks with the numbered
    # readings instead of after them: live 2026-12-24 23:34Z at 80 columns the calm 2.4 GHz
    # row kept "28.4% failed since boot" and lost "about usual", leaving a raw rate with no
    # judgement; the bad band's verdict carries its usual percentage and already ranked first.
    def _is_verdict(c):
        return " usual" in c or "worse" in c

    for clause in sorted(rest, key=lambda c: not (any(ch.isdigit() for ch in c) or _is_verdict(c))):
        if clause in seen:
            continue
        seen.add(clause)
        if len(clause) <= room:
            pieces.append(clause)
            room -= len(clause)
    # Each clause kept its own leading separator ("; ", ", ") from the split,
    # so the row reads as it was written; the head's own remainder had none
    # and is joined with a space, as it stood in the row.
    out = core + "".join((p if p[:1] in ";," else " " + p) for p in pieces)
    return (out + marker + tail + stale)[:max_cols].rstrip()


def _router_load_breach(row):
    """Whether a ROUTER LOAD row reports the router is currently over its self-limit."""
    return row.startswith("  ROUTER LOAD") and "over the self-limit" in row


def _router_load_one_row(row, max_cols):
    """Shorten an over-limit ROUTER LOAD row keeping the breach, value and age.

    On the 80x24 pane ROUTER LOAD was cut whole by rank, and `_value_first`
    kept the load number while dropping the "over the self-limit for N min"
    clause, so a sustained breach (network-router-load RED from 30 min on) was
    visible nowhere on the pane while HOME INTERNET still read OK. The limit
    parenthetical and busiest-process detail are spent first; the breach
    phrase, the load value and the read age stay. A row that is not over the
    limit keeps its existing shortening.
    """
    if len(row) <= max_cols:
        return row
    if not _router_load_breach(row):
        return _value_first(row, max_cols)
    mlabel = re.match(r"(\s*ROUTER LOAD\s+)", row)
    label = mlabel.group(1) if mlabel else "  ROUTER LOAD   "
    body = row[len(label):]
    mbreach = re.search(r"over the self-limit(?: for \d+ min)?", body)
    breach = mbreach.group(0) if mbreach else "over the self-limit"
    bounds = _clause_bounds(body)
    cuts = [0] + bounds + [len(body)]
    clauses = [body[cuts[i]:cuts[i + 1]].strip().lstrip(",; ").strip()
               for i in range(len(cuts) - 1)]
    age = ""
    for clause in reversed(clauses):
        if _has_age_phrase(clause):
            age = _age_phrase(clause)
            break
    tail = f"; {age}" if age else ""
    mload = re.search(r"(?:last real )?load (\d+(?:\.\d+)?)", body)
    loadv = f"load {mload.group(1)}" if mload else ""
    mram = re.search(r"free RAM (\d+) MB", body)
    ram = f"free RAM {mram.group(1)} MB" if mram else ""
    if body.startswith("UNKNOWN") or "paused" in body:
        tiers = [" ".join(x for x in ("UNKNOWN,", loadv, breach) if x),
                 "UNKNOWN, " + breach]
    else:
        tiers = []
        if loadv and ram:
            tiers.append(f"{loadv} (5 min), {ram}, {breach}")
        if loadv:
            tiers.append(f"{loadv} (5 min), {breach}")
            tiers.append(f"{loadv}, {breach}")
        tiers.append(breach)
    for core in tiers:
        used = len(label) + len(core) + len(tail)
        stale = _verdict_tail(row, max_cols, used)
        candidate = label + core + tail + stale
        if len(candidate) <= max_cols:
            return candidate
    return (label + breach + tail)[:max_cols].rstrip()


def _wifi_radio_one_row(row, max_cols):
    """A narrow WI-FI RADIO row: every band's channel kept, then noise and age.

    The generic narrow cut keeps the head clause and the age. On the live
    80-column frame at 2026-12-17 17:11Z that left only
    ``2.4 GHz ch 4 (2.427 GHz) …; read 128 s ago``: the head spent the row, the
    5 GHz clause did not fit, and the pane showed one band with no hint the
    other existed -- the same silent one-band reading the full row names
    UNKNOWN for. So the band clauses (and any noise clauses) are rebuilt in
    tiers: full form first, then the parenthetical frequencies dropped, then
    shared noise shortened to ``noise N dBm``, then the band shortened to
    ``2.4 ch 4``. The first tier that fits beside the age is returned; a STALE
    verdict is kept like every other shortened row's. The label is preserved
    byte for byte and rows that do not parse fall back to ``_value_first``.
    """
    if len(row) <= max_cols:
        return row
    label_match = re.match(r"(\s*WI-FI RADIO\s+)", row)
    if not label_match:
        return _value_first(row, max_cols)
    label = label_match.group(1)
    body = row[label_match.end():]

    def split_semis(text):
        out, depth, start = [], 0, 0
        for i, ch in enumerate(text):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif ch == ";" and depth == 0:
                out.append(text[start:i].strip())
                start = i + 1
        out.append(text[start:].strip())
        return [c for c in out if c]

    clauses = split_semis(body)
    age_at = next((i for i in range(len(clauses) - 1, -1, -1)
                   if _has_age_phrase(clauses[i])), None)
    if age_at is None:
        return _value_first(row, max_cols)
    for word in VERDICT_MARKERS:
        clauses[age_at] = clauses[age_at].replace(word, "")
    age = _age_phrase(clauses[age_at].rstrip())
    age_tail = f"; {age}" if age else ""
    rest = [c for i, c in enumerate(clauses) if i != age_at]
    bands = [c for c in rest if re.match(r"^\d+(?:\.\d+)? GHz\b", c)]
    noises = [c for c in rest if c.startswith("noise ")]
    others = [c for c in rest if c not in bands and c not in noises]
    if not bands:
        return _value_first(row, max_cols)

    def no_freq(clause):
        # Drop " (2.427 GHz)" / " (missing from ...)"; keep inline per-band noise.
        return re.sub(r"\s*\([^)]*\)", "", clause).strip()

    def compact_inline(clause):
        return re.sub(r",\s*noise\s+(-?\d+)\s+dBm", r" (\1 dBm)", clause)

    def short_band(clause):
        return re.sub(r"^(\d+(?:\.\d+)?) GHz ch ", r"\1 ch ", clause)

    def compact_noise(clause):
        m = re.match(r"(noise\s+\S+(?:\s+dBm)?)", clause)
        return m.group(1) if m else clause

    full_bands = bands
    compact_bands = [compact_inline(no_freq(c)) for c in bands]
    short_bands = [short_band(c) for c in compact_bands]
    full_noises = noises
    short_noises = [compact_noise(c) for c in noises]
    tiers = [
        full_bands + full_noises + others,
        compact_bands + full_noises + others,
        compact_bands + short_noises + others,
        compact_bands + short_noises,
        short_bands + short_noises,
        short_bands,
        compact_bands,
    ]
    word = _verdict_word(row)
    for parts in tiers:
        cand = label + "; ".join(parts) + age_tail
        if len(cand) > max_cols:
            continue
        extra = _verdict_tail(row, max_cols, len(cand), cand)
        if word and not extra and not cand.endswith(word):
            # The marker is what makes STALE read stale; do not return a row
            # that dropped it just because this tier happened to end exactly
            # at the pane edge.
            if len(cand) + 2 + len(word) <= max_cols:
                extra = "  " + word
            else:
                continue
        return (cand + extra).rstrip()
    return _value_first(row, max_cols)


def _outage_span_one_row(row, max_cols):
    """A narrow OUTAGES span row: keep the dates even when the coverage clause cannot fit.

    Live 2026-12-21 20:49Z at 80x24: the span row
    `  (1 DOWN run totalling 7 min; over the last 1440 probes in 3.4 days
    (12-18 18:10Z to 12-21 20:49Z))` went through the generic clause cut,
    which has no top-level clause boundary inside the outer parentheses and
    cut blindly at column 78: `... (12-18 1 …`. The end date and the whole
    span the note describes vanished. Narrow pane: drop the "over the last"
    wording, then the probe count, before ever cutting the date range.
    """
    if len(row) <= max_cols:
        return row
    m = OUTAGE_SPAN_ROW.match(row)
    if not m:
        return _value_first(row, max_cols)
    note = (m.group("note") or "").strip().rstrip(";").rstrip()
    count = m.group("count")
    days = m.group("days") or ""
    dates = m.group("dates") or ""
    head = f"{note}; " if note else ""
    candidates = []
    if days:
        candidates.append(f"  ({head}{count} probes in {days}{dates})")
        candidates.append(f"  ({head}over {days}{dates})")
    else:
        candidates.append(f"  ({head}{count} probes{dates})")
    if dates:
        candidates.append(f"  ({head}{dates[1:-1]})")
    for cand in candidates:
        if len(cand) <= max_cols:
            return cand
    # Last resort: keep the label (first clause) and the dates' end if it fits.
    fallback = candidates[-1] if candidates else row
    return _value_first(fallback, max_cols)


OUTAGE_SPAN_ROW = re.compile(
    r"^  \((?P<note>.*?)over the last (?P<count>\d+) probes"
    r"(?: in (?P<days>[^()]+?))?(?P<dates> \([^()]+ to [^()]+\))?\)$")


def _one_row(row, max_cols):
    """Shorten an over-long row to one row, keeping its head and its age.

    In a narrow pane wrapping, not the ranked cut, decided what a reader saw: a
    150-column probe row spent two or three of 23 rows, and on 2026-12-13 03:52Z
    the 80x24 pane still cut SPEED and UPLOAD. So every row is kept to one row,
    cut at a clause boundary and marked "…", and a trailing age clause
    (`; read 3 min ago`, `; sample 120 s old`) is kept: a shortened reading must
    neither look complete nor look current.
    """
    if len(row) <= max_cols:
        return row
    bounds = _clause_bounds(row)
    tail, tail_at = "", -1
    for b in reversed(bounds):
        piece = row[b + 1:].strip()
        if (" ago" in piece or " old" in piece) and len(piece) + 4 <= max_cols // 2:
            tail, tail_at = " …" + row[b:].rstrip(), b
            break
    marker = tail or " …"
    stale = _verdict_tail(row, max_cols, len(marker), marker)
    budget = max_cols - len(marker) - len(stale)
    cut_at = -1
    for b in bounds:
        if 0 <= tail_at <= b:
            break
        if b + 1 <= budget:
            cut_at = b
    if cut_at <= 0:
        limit = budget - 1
        if tail_at >= 0:
            limit = min(limit, tail_at)
        return row[:max(0, limit)].rstrip() + marker + stale
    return row[:cut_at + 1].rstrip() + marker + stale

def _device_ping_one_row(row, max_cols, suffix=""):
    """A narrow DEVICE PING row: every device named, losses kept, one row.

    `suffix` is appended by the wide-pane cut (e.g. " (trend cut)") and counts
    against max_cols, so the chosen tier never overflows once it is added.

    The generic narrow cut keeps leading clauses, so one silent device's
    100+ char first clause ("UNKNOWN: iMac-Rozalia not answering the LAN
    (no ARP answer), not answering since 22:41Z (1.8 h)") spent a whole
    80-column row and every other device -- including an 80%/94%-loss iPad --
    fell off (live 2026-12-15 00:27Z). The wide-pane special case in
    _fit_pane degenerated there too, to just the age marker.

    Tiers, first that fits beside the age marker: (1) the whole device head
    clauses in order; (2) compact heads -- a problem device as "name not
    answering", a healthy one as "name N ms" plus its loss pair when the
    passes differ; (3) the problem word shortened to "silent" and the
    row-level "UNKNOWN: " prefix dropped (the device's own words carry it),
    so a second device's name and loss still fit; (4) first head plus the
    next device's name. Parenthesis clauses never survive a tier cut
    mid-way: a tier keeps a clause whole or not at all.
    """
    if len(row) <= max_cols:
        return row
    label = "  DEVICE PING   "
    semi = row.rfind("; read ")
    age = ""
    if semi >= 0:
        at = row.find(" min ago", semi)
        if at > semi:
            age = row[semi:at + len(" min ago")]
    marker_age = " …" + age if age else " …"
    # The full "read N min ago" tail can be wider than the 7 characters the
    # four-device tier leaves at 80 columns; keep the age itself ("; N min ago")
    # rather than dropping freshness when all devices still fit beside it.
    # Live 80x24 2026-12-21 20:21Z showed every device and "0/7% loss" with no
    # read age at all.
    marker_age_short = ""
    if age.startswith("; read "):
        marker_age_short = " …; " + age[len("; read "):]
    body = row[:semi] if semi >= 0 else row
    bounds, depth = [], 0
    for i, ch in enumerate(body):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == ";" and depth == 0:
            bounds.append(i)
    cuts = [0] + [b + 1 for b in bounds] + [len(body)]
    clauses = [body[cuts[i]:cuts[i + 1]].strip(" ;") for i in range(len(cuts) - 1)]
    heads = []
    for c in clauses:
        # Trends and per-device history ("silent in N runs", "answers by UTC
        # hour") follow the readings; they describe past runs, not devices to
        # name, and compacted as devices they read "iMac-Rozalia silent".
        if c.startswith(("spaced trend", "day trend")) or " silent in " in c or ": answers by UTC hour" in c:
            break
        heads.append(c)
    if not heads:
        heads = clauses[:1]
    first_clause = heads[0] if heads else ""
    def _strip_label(clause):
        s = clause
        at = s.find("DEVICE PING")
        if at >= 0:
            s = s[at + len("DEVICE PING"):].lstrip()
        if s.startswith("UNKNOWN: "):
            s = s[len("UNKNOWN: "):]
        return s
    # The first clause still carries the "DEVICE PING" label in _fit_pane
    # rows, so strip it before testing UNKNOWN: the old check never saw the
    # prefix and the narrow row silently lost the UNKNOWN word.
    head_text = first_clause[first_clause.find("DEVICE PING") + len("DEVICE PING"):].lstrip() \
        if "DEVICE PING" in first_clause else first_clause.lstrip()
    unknown = head_text.startswith("UNKNOWN:")
    def _name(clause):
        s = _strip_label(clause)
        return s.split(" ")[0] if s else ""
    def _compact(clause, short_problem=False, bare=False, label_loss=False,
                 include_median=True, short_name=False, no_place=False, short_peer=False,
                 keep_since=False, tiny_name=False):
        s = _strip_label(clause)
        full_name = s.split(" ")[0] if s else ""
        if not full_name:
            return s
        rest = s[len(full_name):].strip()
        # In the problem-only tier at 80 columns three devices fill the row; the
        # first dash-separated part ("android", "iMac", "iPad") frees enough room
        # for the read-age tail that the longer "android-…"/"iMac-Roz…" names dropped
        # (live 2026-12-26 14:47Z the pane showed no age at all).
        if tiny_name and len(full_name) > 11 and "-" in full_name:
            name = full_name.split("-", 1)[0]
        else:
            name = full_name[:8] + "…" if (bare or short_name) and len(full_name) > 11 else full_name
        if "spaced pass answered" in rest:
            # A burst failure with a spaced reply is answered badly, not silent
            # (live 2026-12-15 10:02Z: the compact tier said "no reply" while
            # the spaced pass answered at 54% loss). Keep that fact and the
            # loss; only the bare tier may drop details, naming it by loss.
            m = re.search(r"\((\d+)% loss spaced out\)", rest)
            if bare:
                return f"{name} {m.group(1)}% loss" if m else f"{name} burst-dead"
            return (f"{name} burst dead, spaced {(m.group(1) + '% loss') if m else 'answered'}"
                    if not short_problem else
                    f"{name} burst-dead spaced {(m.group(1) + '% loss') if m else 'answered'}")
        if "not answering" in rest or "no reply" in rest or rest.startswith("off") or "probing" in rest:
            # A device the router no longer lists has left the Wi-Fi; one still associated
            # is present and silent. The full line says which ("off the Wi-Fi" vs "still on
            # Wi-Fi"), and the compact tiers must not flatten both to "not answering": at 192
            # columns the pane showed "Redmi-10 not answering" while the device had left the
            # Wi-Fi entirely (live 2026-12-15 16:28Z), which reads as a fault on our side.
            gone = rest.startswith("off the Wi-Fi")
            if bare:
                return f"{name} {'left Wi-Fi' if gone else 'silent'}"
            # A device that left the Wi-Fi is not merely silent: the household can
            # turn a sleeping device on, but a gone one is off the network. Keep that
            # distinction even in the short tier (live 2026-12-22 07:17Z at 100
            # columns: "android-… silent" hid that the phone had left the Wi-Fi).
            if gone:
                word = "left Wi-Fi"
            elif short_problem:
                word = "silent"
            else:
                word = "not answering" if "not answering" in rest else "no reply"
            # How long the device has been gone is what separates "left the Wi-Fi" from
            # "silent since ...". The compact tiers drop the full clause's "since HH:MMZ",
            # so a roomy 192-column pane kept the shorter word and lost the age; carry
            # it when this tier has room (shorter tiers may omit it and still name all).
            since = ""
            if keep_since and not short_problem:
                m = re.search(r"since ((?:[0-9]{2}-[0-9]{2} )?[0-9]{2}:[0-9]{2}Z)", rest)
                if m:
                    since = f" since {m.group(1)}"
            return f"{name} {word}{since}"
        if "loss burst" in rest or "loss" in rest:
            # A single clean pass must not hide an oscillating device: show the
            # intermittent condition in the compact rows instead of the newest pass
            # alone, which can read 0% loss between 70% passes (live 2026-12-27).
            inter = re.search(r"lossy in (\d+) of the last (\d+) spaced reads", rest)
            if inter:
                return f"{name} lossy {inter.group(1)}/{inter.group(2)}"
        if "loss burst" in rest:
            m = re.search(r"(\d+)% loss burst, (\d+)% loss spaced out", rest)
            if not m:
                return name
            # Name which pass each figure belongs to when the pane has room: "20/74% loss"
            # left the reader to guess, and the burst is the small-sample check while the
            # spaced pass is the link the device lives on (live 2026-12-15 10:34Z). At 80
            # columns the pair stays short so it cannot cost a device its name.
            band = re.search(r"\((\d(?:\.\d)?) GHz (-?\d+) dBm from router\)", rest)
            place = f" {band.group(1)}GHz{band.group(2)}dBm" if band else ""
            # The 24 h median is what tells a moment from a condition; it rides only the
            # labelled tier, whose figures are already words, so the 80-column tier keeps
            # every device's name.
            median = re.search(r"(\d+)% median spaced loss", rest)
            hist = f" med {median.group(1)}%/24h" if median and label_loss and include_median else ""
            # The peer clause says whose link the loss is (device, not band); it is
            # rebuilt here from the same computed clause, only in a short form, so a
            # tier can never claim peers are clean unless the full clause's evidence
            # thresholds held (same_band_peer_text returns None otherwise).
            peer = " peers clean" if short_peer and "same-band peers clean" in rest else ""
            return ((f"{name} {m.group(1)}% burst/{m.group(2)}% spaced loss" if label_loss
                     else f"{name} {m.group(1)}/{m.group(2)}% loss")
                    + ("" if bare or no_place else place) + hist + peer)
        if "loss" in rest:
            m = re.search(r"(\d+)% loss", rest)
            median = re.search(r"(\d+)% median spaced loss", rest)
            if median and (not m or not int(m.group(1))):
                # A clean 0% pass must not erase a sustained day-long loss: the full
                # median clause is past the 80-col cut, so the compact row names it
                # in place of the empty current figure (live 2026-12-27 iPad).
                return f"{name} {median.group(1)}% loss/24h"
            head = re.match(r"(\d+ ms)", rest)
            band = re.search(r"\((\d(?:\.\d)?) GHz (-?\d+) dBm from router\)", rest)
            bits = [name] + ([] if bare else ([head.group(1)] if head else []))
            if m and int(m.group(1)):
                bits.append(f"{m.group(1)}% loss")
            if band and not bare and not no_place:
                bits.append(f"{band.group(1)}GHz{band.group(2)}dBm")
            return " ".join(bits)
        words = rest.split("(", 1)[0].split(",")[0].split()
        return name if bare else (f"{name} {' '.join(words[:3])}" if words else name)
    bare_heads = [_strip_label(h) for h in heads]
    # Each peer variant sits directly before its peerless twin: the tiers are
    # first-fit, so a shorter peerless tier listed earlier would always win and
    # the peer evidence would never reach the pane. Without peer evidence the
    # twin pair is identical text and the second is simply never reached.
    compact_specs = [
        dict(label_loss=True, short_peer=True),
        dict(label_loss=True),
        dict(label_loss=True, include_median=False, short_peer=True),
        dict(label_loss=True, include_median=False),
        dict(label_loss=True, short_name=True, short_peer=True),
        dict(label_loss=True, short_name=True),
        dict(label_loss=True, include_median=False, short_name=True, short_peer=True),
        dict(label_loss=True, include_median=False, short_name=True),
        # No band place, short names: the roomiest tier that still keeps each
        # device's latency and loss, so a lease-move note never has to trade a
        # healthy device's reading to fit the 192-column pane.
        dict(label_loss=True, include_median=False, short_name=True, no_place=True, short_peer=True),
        dict(label_loss=True, include_median=False, short_name=True, no_place=True),
        dict(),
    ]
    prefix = label + ("UNKNOWN: " if unknown else "")
    tiers = [prefix + "; ".join(bare_heads)]
    spec_tiers = []  # every-device tiers that keep each device's latency and loss (no bare names)
    # A since-bearing twin sits directly before each shorter tier: a roomy pane keeps
    # "left Wi-Fi since HH:MMZ", a narrow one falls back to the same words without it
    # rather than dropping to the bare "silent" tiers.
    for spec in compact_specs:
        tier = prefix + "; ".join(_compact(h, keep_since=True, **spec) for h in heads)
        spec_tiers.append(tier)
        tiers.append(tier)
    for spec in compact_specs:
        tier = prefix + "; ".join(_compact(h, **spec) for h in heads)
        spec_tiers.append(tier)
        tiers.append(tier)
    tiers += [
        label + "; ".join(_compact(h, short_problem=True) for h in heads),
        label + ("UNKNOWN: " if unknown else "") + "; ".join(_compact(h, label_loss=True, include_median=False, short_name=True, no_place=True, bare=True) for h in heads),
        label + ("UNKNOWN: " if unknown else "") + "; ".join(_compact(h, bare=True) for h in heads),
    ]
    # When even the bare all-device row is too wide (live 2026-12-24 21:56Z at
    # 80 cols: two phones left Wi-Fi, the iMac was silent and the iPad was at
    # 85/75% loss), the prefix fallback kept the first two gone phones and
    # dropped the silent iMac, the iPad's loss pair and the UNKNOWN word.
    # Summarise the phones that left Wi-Fi as a group so the live problems
    # keep their names and loss figures; try the named group first, then just
    # the count.
    gone_names, summary_tokens, gone_at = [], [], None
    for h in heads:
        c = _compact(h, short_problem=True, short_name=True, no_place=True,
                     include_median=False)
        if c.endswith(" left Wi-Fi"):
            if gone_at is None:
                gone_at = len(summary_tokens)
                summary_tokens.append(None)
            gone_names.append(c[:-len(" left Wi-Fi")])
        else:
            summary_tokens.append(c)
    if gone_names:
        status = "UNKNOWN: " if unknown else ""
        named_gone = f"{', '.join(gone_names)} left Wi-Fi"
        counted_gone = named_gone if len(gone_names) == 1 else f"{len(gone_names)} left Wi-Fi"
        for group in (named_gone, counted_gone):
            parts = list(summary_tokens)
            parts[gone_at] = group
            tiers.append(label + status + "; ".join(parts))
    if unknown:
        # Keep the older all-device rows when the UNKNOWN word itself does not
        # fit: a silent device's own "silent" wording still carries the fact,
        # and losing the iPad's loss pair to gain the prefix is a worse trade
        # (80-column row iMac silent + Redmi + android + iPad 40/69% loss).
        for spec in compact_specs:
            tier = label + "; ".join(_compact(h, **spec) for h in heads)
            spec_tiers.append(tier)
            tiers.append(tier)
        tiers += [
            label + "; ".join(_compact(h, short_problem=True) for h in heads),
            label + "; ".join(_compact(h, label_loss=True, include_median=False, short_name=True, no_place=True, bare=True) for h in heads),
            label + "; ".join(_compact(h, bare=True) for h in heads),
        ]
    # When one gone phone and one silent device plus a lossy device exceed 80
    # columns, a prefix naming only the two problems with full ages won and hid
    # the lossy device (live 2026-12-26 07:53Z: android left Wi-Fi, iMac silent,
    # iPad 85% loss, Redmi healthy). Keep every problem and lossy device and
    # drop only the healthy ones before falling back to a prefix.
    kept = [h for h in heads
            if any(w in h for w in (" off the Wi-Fi", "not answering", "no reply", "probing"))
            or any(int(m) > 0 for m in re.findall(r"(\d+)% loss", h))]
    if (0 < len(kept) < len(heads)
            and not any(len(t) + len(" …") + len(suffix) <= max_cols for t in tiers)):
        tiers.append(label + "; ".join(
            _compact(h, short_problem=True, short_name=True, tiny_name=True, no_place=True, bare=True)
            for h in kept))
    named_count = len(tiers)
    def _prefix_tiers(make):
        out = []
        for n in range(len(heads), 0, -1):
            out.append(label + make(heads[:n]))
        return out
    # Prefix tiers after the all-devices tiers: a 2-of-4 compact row must not
    # beat an all-devices "silent" row that fits with the bare marker. Within the
    # prefixes, try every tier naming n devices (full words, then shortened names
    # so the read age survives, then the short "silent" wording) before n-1: at
    # 80 columns live 2026-12-22 00:50Z the first n=1 prefix ("iMac-Rozalia not
    # answering …; read 2 min ago") won over the n=2 prefix and hid the other
    # silent device (android-… left Wi-Fi) that made the line UNKNOWN.
    full = _prefix_tiers(lambda hs: ("UNKNOWN: " if unknown else "") + "; ".join(_compact(h) for h in hs))
    short_name = _prefix_tiers(lambda hs: "; ".join(_compact(h, short_name=True) for h in hs))
    short_compact = _prefix_tiers(lambda hs: "; ".join(_compact(h, short_name=True, no_place=True) for h in hs))
    plain = _prefix_tiers(lambda hs: "; ".join(_compact(h) for h in hs))
    short_problem = _prefix_tiers(lambda hs: "; ".join(_compact(h, short_problem=True) for h in hs))
    # A richer 2-device prefix (full names, timestamps) beats a 4-device shortened
    # one; only when no full multi-device prefix fits does a shortened 2-device
    # prefix beat the single-device n=1 full prefix.
    tiers += full[:-1]
    tiers += [t for group in zip(short_name, short_compact, plain, short_problem) for t in group[:-1]]
    tiers += full[-1:]
    tiers += [t for group in zip(short_name, short_compact, plain, short_problem) for t in group[-1:]]
    if heads:
        second = _name(heads[1]) if len(heads) > 1 else ""
        tiers.append(label + _compact(heads[0], short_problem=True) + (f"; {second}" if second else ""))
    # Counted, not a fixed 10: a hard-coded slice silently dropped the last
    # all-device tiers (the bare ones) when the peer twins grew the list.
    named = tiers[:named_count]
    # All-device tiers first (age, then bare marker): naming every device
    # beats a prefix that keeps the age tail (live 2026-12-15 test: a
    # 1-device prefix with "; read 3 min ago" hid iPad's 40/60% loss).
    def _pick(pool, extra=""):
        for marker in (marker_age, " …"):
            for text in pool:
                if len(text) + len(extra) + len(marker) + len(suffix) <= max_cols:
                    # Keep the same tier the bare-marker pass would choose (so a
                    # fuller device name is not traded away), and only upgrade
                    # its marker with the shorter age when that fits.
                    if (marker == " …" and marker_age_short
                            and len(text) + len(extra) + len(marker_age_short) + len(suffix) <= max_cols):
                        marker = marker_age_short
                    return text + extra + marker + suffix
        return None
    # A DHCP lease move is a real diagnosis (a rotated private MAC, a new reservation). It is
    # part of the device clause, but a compacted row loses it unless reattached: first try the
    # all-device tiers that keep each device's latency and loss, with the move note appended;
    # if none fits, keep the plain pick rather than trading a device's reading for the note.
    move_notes = []
    for h in heads:
        m = re.search(r"moved to a new address at ((?:[0-9]{2}-[0-9]{2} )?[0-9]{2}:[0-9]{2}Z)", h)
        name = _name(h)
        if m and name:
            note = f"{name} moved to a new address at {m.group(1)}"
            if note not in move_notes:
                move_notes.append(note)
    move_extra = "".join(f"; {n}" for n in move_notes)
    move_pool = [t for t in named if t in spec_tiers]
    picked = (_pick(move_pool, move_extra) if move_extra else None) or _pick(named)
    if picked is not None:
        return picked
    picked = _pick(tiers)
    if picked is not None:
        return picked
    text = tiers[-1]
    room = max_cols - len(" …") - len(suffix)
    cut = text[:max(0, room)].rstrip()
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return (cut.rstrip(";,") + " …" + suffix)[:max_cols].rstrip()


_LABEL_MAX = 24  # a cut-note name is a glance, not a title


def _leading_label(row):
    """The row's own label: the run of uppercase words at its head.

    Rows print as "  LABEL  value", and a label is one word (OUTAGES) or
    several (HOST BUSY, WHERE TIME GOES, NO PROBES). The run ends at a wide gap
    (the label column), at a word with no uppercase letter (the value, a date)
    or at _LABEL_MAX characters. Live 2026-12-14 22:44Z at 80x24 the cut note
    said HOST, SLOW, WHERE and TUNNEL for HOST BUSY, SLOW SINCE, WHERE TIME
    GOES and TUNNEL TRANSFER, so a reader could not tell which rows went.
    """
    label, prev_end = [], None
    for word in row.split():
        start = row.find(word, prev_end if prev_end is not None else 0)
        if prev_end is not None and start - prev_end > 1:
            break  # the label column ended: this word is the value
        if not any(c.isupper() for c in word) or any(c.islower() for c in word):
            break
        if label and len(" ".join(label + [word])) > _LABEL_MAX:
            break
        label.append(word)
        prev_end = start + len(word)
    return " ".join(label)


def _cut_prefix_match(row, prefix):
    """True when `row` starts with a rank prefix at a label boundary.

    "  UPLINK " also matched "  UPLINK RATE", so the rank loop spent the
    detail row under UPLINK's prefix before WAN LINK (live 2026-12-16 07:45Z:
    UPLINK RATE was cut ahead of WAN LINK and the cut note listed them out of
    rank order). The next character after the prefix must be a space or the
    end of the row.
    """
    return (row.startswith(prefix)
            and (len(row) == len(prefix) or row[len(prefix)] == " "))


def _cut_label(row):
    """The short name of a cuttable row, for the pane's cut note.

    The longest matching rank prefix, so "ROUTER LOAD" and "UPLINK RATE" are
    not both shown as "ROUTER"/"UPLINK" beside the plain counters. A row the
    ranks do not name gets its own leading label (_leading_label), so "HOST
    BUSY" and "WHERE TIME GOES" are not cut to one word; a row with no such
    label (a continuation row) is labelled by its first word, or its first two
    when the first is a number ("5 GHz"), so the note never says "5" or
    "(over" for a section.
    """
    best = ""
    for group in _CUT_RANK:
        for prefix in group:
            if _cut_prefix_match(row, prefix) and len(prefix) > len(best):
                best = prefix
    if best:
        return best.strip()
    if row.lstrip().startswith("rate "):
        return "link-rate step"
    if row.startswith("  (over the last"):
        return "OUTAGES span"
    label = _leading_label(row)
    if label:
        return label
    words = row.split()
    if not words:
        return "?"
    if len(words) > 1 and words[0].replace(".", "").isdigit():
        return " ".join(words[:2])
    return words[0]

def _silence_cause(row):
    """The short cause named on a NO PROBES row, or '' when none is recorded."""
    if not row.startswith("  NO PROBES ") or "): " not in row:
        return ""
    tail = row.split("): ", 1)[1]
    if "host off " in tail:
        return "host off"
    if "host paused by containment trip" in tail:
        return "containment"
    if "host rebooted at" in tail:
        return "reboot"
    return ""


def _silence_note(silences, max_cols):
    """One OUTAGES row for probe silences the outage trim evicted, keeping their spans.

    Live 2026-12-16 07:36Z at 192x42: the trim evicted four older NO PROBES
    silences and the cut note named "NO PROBES" four times, losing when they
    happened and wrapping the note onto a second row. One summary row inside
    OUTAGES keeps each start and end (compact, same-day end without the date)
    and counts any spans that do not fit on the row.
    """
    count = len(silences)
    head = ("  ... %d older probe silence%s (UNKNOWN, not calm)"
            % (count, "" if count == 1 else "s"))
    spans = []
    for row in silences:
        body = row[len("  NO PROBES "):] if row.startswith("  NO PROBES ") else ""
        when = body.split(" (", 1)[0].strip()
        cause = _silence_cause(row)
        plain = None
        left, sep, right = when.partition(" to ")
        if sep:
            lm, _, lt = left.partition(" ")
            rm, _, rt = right.partition(" ")
            if lm == rm and lt.endswith("Z") and rt.endswith("Z"):
                plain = f"{lm} {lt[:-1]}-{rt}"
            elif lt.endswith("Z") and rt.endswith("Z"):
                plain = f"{lm} {lt[:-1]}-{rm} {rt}"
        if plain is None:
            plain = when[:24] if when else "UNKNOWN span"
        # A silence's named cause (host off, containment trip, reboot) survives the
        # fold when it fits: on 2027-01-01 the 3.6-day host-off silence read as an
        # unexplained span in this row after only its times were kept.
        spans.append((plain, f"{plain} ({cause})" if cause else plain))
    chosen = []
    for plain, tagged in spans:
        left = count - len(chosen) - 1
        tail = f" (+{left} more)" if left else ""
        picked = tagged
        cand = head + ": " + ", ".join(chosen + [picked]) + tail
        if len(cand) > max_cols and tagged != plain:
            picked = plain
            cand = head + ": " + ", ".join(chosen + [picked]) + tail
        if len(cand) <= max_cols:
            chosen.append(picked)
        else:
            break
    if not chosen:
        return head if len(head) <= max_cols else "  ... %d older probe silences" % count
    rest = count - len(chosen)
    return head + ": " + ", ".join(chosen) + (f" (+{rest} more)" if rest else "")


def _down_minutes(row):
    """The `(N min)` duration of a DOWN row, or 0 when the row carries none."""
    m = re.search(r"\((\d+) min\)", row)
    return int(m.group(1)) if m else 0


def _fit_pane(lines, max_rows=PANE_ROWS, max_cols=PANE_COLS):
    """Fit one frame to the pane: wrap long lines, then shrink expendable detail.

    The frame grew past the pane (58 rows, a 560-column DEVICE PING line at
    2026-12-12 09:47Z), so its head -- the HOME INTERNET verdict -- scrolled
    off and only the tail was visible. Long lines wrap onto indented
    continuations that stay with their source line. Row overflow is then cut
    by priority: the OUTAGES list keeps its newest episodes and its span note,
    then `_CUT_RANK` detail goes group by group, each section whole, and the
    pane names what went. The header, the verdict, the Wi-Fi rows, the EXIT
    NODE line and the closing note are never cut.
    """
    groups = []  # one [source row, wrapped rows] per frame row, embedded lines included
    for source in lines:
        group = None
        # A source row may itself carry an embedded newline (RECORDED 5-MIN
        # appends its hourly client trend and frozen-client note on indented
        # lines). Count and wrap every physical line on its own, but keep them
        # in the SAME group as their head row: live 2026-12-16 09:10Z cutting
        # RECORDED 5-MIN dropped only the head group and left the unlabeled
        # "clients over the last hour" and "unchanged over the last 6 reads"
        # fragments on the pane while the cut note said the reading had gone.
        for row in source.split("\n"):
            # DEVICE PING's first line carries the day-trend + hour-rhythm clauses
            # (hundreds of columns): keep the newest reading's first clause and
            # name the rest, or wrapping alone spends four rows on it. Keep the
            # read-age tail too: live 2026-12-12 15:46Z the cut at the last comma
            # before col 118 left "…not answering the LAN (no ARP answer)," with
            # no "still on Wi-Fi", no silence span and no age.
            if row.startswith("  DEVICE PING") and len(row) > 120 and max_cols >= NARROW_COLS:
                tail = ""
                semi = row.rfind("; read ")
                at = row.find(" min ago", semi) if semi >= 0 else -1
                if at > semi:
                    tail = row[semi:at + len(" min ago")]
                # Cut at a clause boundary, never mid-parenthesis: live 2026-12-12
                # 20:59Z the comma cut left "…still on Wi-Fi (associated but not
                # answerin…". Clauses are separated by "; " at paren depth 0, with
                # the read-age tail last. Keep as many whole leading clauses as
                # fit the pane width, then the tail.
                depth = 0
                bounds = []
                for i, ch in enumerate(row):
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth = max(0, depth - 1)
                    elif ch == ";" and depth == 0:
                        bounds.append(i)
                # Never cut inside a loss clause: "0% loss burst," alone reads as
                # the whole loss and the wrapped "5% loss spaced out" then looks
                # like other detail (live 2026-12-13 13:49Z at 120 columns).
                def _inside_loss(at):
                    start = max(row.rfind(";", 0, at), row.rfind(",", 0, at)) + 1
                    return "loss" in row[start:at + 1]
                marker = " …" + (f"{tail} (trend cut)" if tail else "")
                if len(marker) > max_cols // 2:
                    # A pane narrower than the age tail cannot keep it whole: the
                    # marker then wraps and "(trend cut)" is what falls off.
                    marker = " … (trend cut)"
                cut_at = -1
                for b in bounds:
                    if b + 1 + len(marker) <= max_cols and not _inside_loss(b):
                        cut_at = b
                if (cut_at <= 40 and bounds and not _inside_loss(bounds[0])
                        and bounds[0] + 1 + len(" …" + tail) <= max_cols):
                    # The first depth-0 clause is the head reading itself (a silent device's
                    # verdict and duration live there). When even that clause plus a bare
                    # age marker overflows, the old comma fallback below still applies; when
                    # it fits, keep the head and drop the "(trend cut)" marker tail rather
                    # than falling back to a col-118 cut that loses the whole clause
                    # (live 2026-12-13 14:28Z at 192 cols).
                    cut_at = bounds[0]
                    marker = " …" + tail if tail else " …"
                    if len(marker) > max_cols // 2:
                        marker = " …"
                if cut_at <= 40:
                    cut_at = max(row.rfind(";", 0, 118), row.rfind(",", 0, 118))
                    # A fallback inside a loss clause still shows half a pair
                    # ("0% loss burst," with the spaced drops wrapped away), so
                    # back up to the boundary before it.
                    while cut_at > 40 and _inside_loss(cut_at):
                        cut_at = max(row.rfind(";", 0, cut_at), row.rfind(",", 0, cut_at))
                head = row[:cut_at + 1].rstrip() if cut_at > 40 else row[:117].rstrip()
                if len(head) + len(marker) > max_cols:
                    # The marker is atomic: a pane this narrow loses head words,
                    # never "ago (trend cut)" onto a second row, and the head
                    # stays paren-balanced.
                    limit = max_cols - len(marker)
                    head = head[:limit]
                    while head and (head[-1] not in ";," or head.count("(") != head.count(")")):
                        head = head[:-1]
                    head = head.rstrip(";,")
                # A wide pane is not an excuse to lose devices: live 2026-12-15
                # 00:52Z at 192 columns the first-clause cut showed only iPad's
                # silence while iMac's open 2 h run, Redmi and android's loss fit
                # in one 130-char summary. When the clause cut drops a device,
                # take the first all-device compact tier that fits instead.
                names = []
                for c in row.split("; "):
                    name = c.split(":", 1)[0].split(" ")[0]
                    if name and name not in names and not c.startswith(("spaced trend", "day trend")) \
                            and " silent in " not in c and ": answers by UTC hour" not in c:
                        names.append(name)
                if len(names) > 1 and not all(n in head for n in names):
                    # The compact tiers name every device; the head cut does not.
                    # Take the summary whenever it is not worse than the cut (a
                    # tier may itself cut its last device to " …", so a strict
                    # fit test would keep the single-device head instead).
                    suffix = " (trend cut)" if "(trend cut)" in marker else ""
                    row = _device_ping_one_row(row, max_cols, suffix=suffix).rstrip()
                else:
                    row = head + marker
            if len(row) <= max_cols:
                wrapped = [row]
            elif max_cols < NARROW_COLS:
                # Narrow pane: one row per reading, shortened instead of wrapping.
                # Wrapping spends rows on detail and still left SPEED/UPLOAD cut
                # on the 80x24 pane (2026-12-13 03:52Z). The shortening keeps the
                # head clause, the measured value and the age (_value_first): on
                # 2026-12-13 05:52Z a plain clause cut left "SPEED  DOWN …" with
                # no Mbps and "DNS lookup" with only its sparkline. DEVICE PING
                # has its own shortener (see _device_ping_one_row): the generic
                # cut kept one silent device's whole clause and hid the others.
                if row.startswith("  DEVICE PING"):
                    short = _device_ping_one_row(row, max_cols)
                elif row.startswith("  ROUTER LOAD"):
                    short = _router_load_one_row(row, max_cols)
                elif row.startswith("  WI-FI RADIO"):
                    short = _wifi_radio_one_row(row, max_cols)
                elif row.startswith("  (") and "over the last " in row:
                    short = _outage_span_one_row(row, max_cols)
                else:
                    short = _value_first(row, max_cols)
                wrapped = [short]
            else:
                indent = " " * (len(row) - len(row.lstrip()) or 2)
                wrapped = textwrap.wrap(row, width=max_cols, subsequent_indent=indent,
                                        break_long_words=False, break_on_hyphens=False) or [row[:max_cols]]
            if group is None:
                group = [row, list(wrapped)]
                groups.append(group)
            else:
                group[1].extend(wrapped)


    def flat():
        return [r for _, wrapped in groups for r in wrapped]

    def rows_left():
        return sum(len(wrapped) for _, wrapped in groups)

    def drop(pred):
        nonlocal groups
        i = next((i for i, (src, _) in enumerate(groups) if pred(src)), None)
        if i is None:
            return None
        src = groups[i][0]
        groups = groups[:i] + groups[i + 1:]
        return src

    if rows_left() <= max_rows:
        return flat()

    # OUTAGES: the list is unbounded and the newest episodes and the span note
    # are what a reader looks for, so the oldest episodes go first, half at a
    # time; a named note replaces the DOWN ones and keeps the running count
    # across passes. NO PROBES silences are episodes too: live 2026-12-16
    # 04:56Z at 192x42 the trim evicted only older DOWN groups, so five old
    # silences kept their rows while the current ROUTER, UPLINK and VPN
    # readings were cut by rank below. Evict silences older than the newest
    # DOWN episode here as well; they are named in the pane's cut note.
    cut_outages = 0
    culled_silences = []
    while rows_left() > max_rows:
        s = next((i for i, (src, _) in enumerate(groups) if src.startswith("  OUTAGES")), None)
        e = next((i for i, (src, _) in enumerate(groups) if i > s and src.startswith("  WI-FI ")), None) if s is not None else None
        if s is None or e is None or e - s <= 3:
            break
        kept = groups[s + 1:e]
        # The span line may open with the DOWN total ("  (5 DOWN runs totalling 1.9 h; over
        # the last 1440 probes ...)"), so it is recognised by its content, not its first word:
        # matching only "  (over the last" made the span an episode, and repeated passes then
        # cut the newest DOWN run while keeping the span (live 2026-12-13 11:17Z, 80x24).
        span = (kept[-1] if kept and kept[-1][0].startswith("  (")
                and "over the last" in kept[-1][0] else None)
        def _out_note(g):
            src = g[0]
            return (src.startswith("  ... ")
                    and (" older outage episode" in src or " older probe silence" in src))
        notes = [g for g in kept if _out_note(g)]
        episodes = [g for g in kept if g is not span and g not in notes]
        # The newest DOWN episode always stays (it is the one the reader is
        # asking about), and so does the newest episode overall when that is
        # a later silence. Everything older is evictable, oldest first.
        protected = set()
        downs = [g for g in episodes if g[0].startswith("  DOWN ")]
        if downs:
            protected.add(id(downs[-1]))
            # Keep the longest DOWN run too: live 2026-12-17 17:51Z at 192x42
            # the only counted outage (184 min, 12-15 03:15-06:20Z) was
            # evicted while the newer 2-min flake stayed and the span note
            # said "1 DOWN run totalling 3.1 h" with its start and end nowhere
            # on the pane. Ties go to the newest run so equal-length history
            # still keeps only its newest row.
            longest = max(enumerate(downs),
                          key=lambda pair: (_down_minutes(pair[1][0]), pair[0]))[1]
            protected.add(id(longest))
        if episodes:
            protected.add(id(episodes[-1]))
        evictable = [g for g in episodes if id(g) not in protected]
        if not evictable:
            break
        # Only whole episode groups leave here, so a wrapped episode goes with
        # its continuation rows instead of leaving them orphaned. The DOWN
        # count is kept separately from the silences (live 2026-12-14 03:44Z:
        # counting silences as episodes said "8 older outage episodes cut"
        # with 9 episodes in the list and no DOWN row kept at 80x24).
        evict = evictable[:(len(evictable) + 1) // 2]
        evict_ids = {id(g) for g in evict}
        cut_outages += sum(1 for g in evict if g[0].startswith("  DOWN "))
        culled_silences.extend(g[0] for g in evict if g[0].startswith("  NO PROBES"))
        survivors = [g for g in kept if id(g) not in evict_ids and g not in notes]
        names = []
        if cut_outages:
            names.append("  ... %d older outage episode%s cut to fit the pane" % (
                cut_outages, "" if cut_outages == 1 else "s"))
        if culled_silences:
            sil = _silence_note(culled_silences, max_cols)
            # One row when it fits: the DOWN-cut note already takes a row, and
            # a second summary row spent the row the shorter cut note freed.
            joined = (names[0] + "; " + sil[len("  ... "):]) if names else None
            if joined is not None and len(joined) <= max_cols:
                names[0] = joined
            else:
                names.append(sil)
        named = [[text, [text]] for text in names]
        groups = groups[:s + 1] + named + survivors + groups[e:]

    # Blank separator rows carry no reading. Live 2026-12-12 12:22Z: five of
    # them occupied rows while eleven sections (UPLINK, WAN LINK, TCP RETRANS,
    # ...) were cut, so a rising drop counter could hide behind whitespace.
    # Keep only the blank before the closing note (the cut note's insertion
    # point); every other blank goes before any section does.
    while rows_left() > max_rows and len(groups) > 4:
        last_blank = max((i for i, (src, _) in enumerate(groups) if src == ""), default=None)
        i = next((i for i, (src, _) in enumerate(groups) if src == "" and i != last_blank), None)
        if i is None:
            break
        groups = groups[:i] + groups[i + 1:]

    # Then the ranked detail (_CUT_RANK), group by group, each section whole
    # (its row and wrapped continuations): a cut never leaves a band, a unit or
    # a sparkline behind.
    # Rows a narrow pane keeps before any ranked detail: the charter's answers
    # (how fast, is the Wi-Fi healthy, is the tunnel running) and the contact
    # lines. On 2026-12-13 05:00Z the 80x24 pane still cut SPEED, UPLOAD and
    # the whole WI-FI block by rank even though every row was one row after
    # the narrow shortening; at 07:59Z it likewise cut VPN whole, so the
    # narrow window never said whether sing-box/tun0 was running.
    narrow_spare = ("  SPEED ", "  UPLOAD ", "  WI-FI ", "  EXIT NODE", "  VPN ", "  DEVICE PING", "  DNS lookup")
    cut = []
    # A heading whose section was cut anyway, and an outage episode's
    # continuation rows, are pure overhead: on 2026-12-13 05:00Z the 80x24 pane
    # kept "ROUTER AND LOCAL LINK (ping, average of 5)" with no router row under
    # it, and two 3-row DOWN episodes held 6 rows. Drop headings first, then
    # shorten each outage episode to its first row at a clause boundary.
    headings = ("  ROUTER AND LOCAL LINK", "  INTERNET (secure web pages")
    while rows_left() > max_rows:
        src = drop(lambda r: r.startswith(headings))
        if src is not None:
            # A heading is not a reading: naming it in the cut note said the
            # router or internet section had been cut while its rows stayed
            # on the pane (live 2026-12-16 08:02Z at 192x42: the note listed
            # "ROUTER AND LOCAL LINK, INTERNET" beside the visible router LAN
            # ping, gstatic.com and cloudflare.com rows).
            continue
        i = next((i for i, (s, w) in enumerate(groups)
                  if s.startswith("  DOWN ") and len(w) > 1), None)
        if i is None:
            break
        s, w = groups[i]
        # Shorten the source row, not w[0]: the first wrapped fragment already
        # fits, so _one_row(w[0]) would return it unchanged and silently drop
        # w[1:] with no marker (release 194b25f5 review). _one_row(s) cuts s
        # (which exceeded max_cols) at a clause boundary and marks the omission.
        groups[i] = [s, [_one_row(s, max_cols)]]
    if max_cols < NARROW_COLS:
        # A narrow pane ranks the how-is-it-now readings over the trend
        # commentary: on 2026-12-13 05:11Z USUAL, SPIKES, SLOW SINCE, WHERE
        # TIME GOES and TUNNEL TRANSFER filled rows while SPEED and UPLOAD
        # were the next thing the backward fallback ate.
        # HOST BUSY goes with the trend commentary on a narrow pane: live
        # 2026-12-14 08:54Z it survived at 80x24 while DEVICE PING (whether a
        # household device answers) and the 5 GHz WI-FI QUALITY continuation
        # were cut by rank. The web rows it explains already say slow/fast.
        for prefix in ("  HOST BUSY", "  USUAL", "  SPIKES", "  SLOW SINCE", "  WHERE TIME GOES",
                       "  TUNNEL TRANSFER"):
            while rows_left() > max_rows:
                src = drop(lambda r, p=prefix: r.startswith(p))
                if src is None:
                    break
                cut.append(src)
    # Client link-rate steps are PHY-rate observations, not one of the
    # charter's router/uplink answers, and so are the bonus TCP retransmission,
    # PaperVPN endpoint and tunnel-transfer rows on a wide pane: once the trend
    # commentary and RECORDED 5-MIN are gone and the frame is still over
    # budget, they yield before the router/uplink counters. Live 2027-01-01
    # 11:53Z at 192x42: the 61-row frame cut ROUTER LOAD, ROUTER, UPLINK and
    # WAN LINK every frame while two rate-step rows stayed, so the household
    # pane lost router uptime, load, WAN link state and uplink drops (the
    # 2026-12-25 wide-pane rule assumed RECORDED 5-MIN was the only row cut
    # at that size); at 12:16Z a slow-cloudflare WHERE TIME GOES row grew the
    # frame by one and ROUTER LOAD went again, so TUNNEL TRANSFER yields too.
    # The narrow pane's own rank order and narrow_spare already spend them
    # first there.
    wide_bonus = ("  TCP RETRANS", "  PAPERVPN END", "  TUNNEL TRANSFER")
    def _yield_rate_steps_and_bonus():
        nonlocal groups
        while rows_left() > max_rows:
            i = next((i for i, (src, _) in enumerate(groups)
                      if src.lstrip().startswith("rate ")
                      or (max_cols >= NARROW_COLS
                          and src.startswith(wide_bonus))),
                     None)
            if i is None:
                break
            cut.append(groups[i][0])
            groups = groups[:i] + groups[i + 1:]
    router_rank = next(i for i, g in enumerate(_CUT_RANK) if "  ROUTER LOAD" in g)
    for gi, prefixes in enumerate(_CUT_RANK):
        if rows_left() <= max_rows:
            break
        if gi == router_rank:
            _yield_rate_steps_and_bonus()
            if rows_left() <= max_rows:
                break
        for prefix in prefixes:
            while rows_left() > max_rows:
                src = drop(lambda r, p=prefix: _cut_prefix_match(r, p)
                           and not (max_cols < NARROW_COLS
                                    and (r.startswith(narrow_spare) or _router_load_breach(r))))
                if src is None:
                    break
                cut.append(src)
            if rows_left() <= max_rows:
                break
    # Whatever the ranks did not cover, drop from the middle-back: the head
    # (the verdict) and the last rows (EXIT NODE, the closing note) stay, and
    # SPEED/UPLOAD stay until everything else the middle can give is gone --
    # live 2026-12-13 03:54Z the backward middle-drop ate SPEED, UPLOAD, the
    # last probe line, the WI-FI block, OUTAGES and DOWN episodes, so the
    # 80x24 pane showed neither speed nor Wi-Fi.
    def _fallback_spare(r):
        # The two secure-web rows are the charter's "how well can we reach the
        # internet" answer beside the verdict: live 2026-12-14 14:36Z at
        # 80x24 gstatic survived but cloudflare was the fallback's last bite
        # while the outage span line (a total over days) was spared. Protect
        # both web rows here and in the note-making drop below; the span
        # line is named in the cut note when it goes instead.
        # The LAN router ping is spared the same way (replay 2026-12-14
        # 15:22Z on the 56-line raw frame at 23 rows: sparing it kept every
        # other survivor and spent the OUTAGES heading, which the "... N
        # older outage episodes" note, the newest DOWN row and the span
        # line still explain): gateway latency is how a reader tells a
        # fault from an ISP one. The last-probe header is spared the same
        # way (live 2026-12-14 17:58Z at 80x24 it was cut while its age and
        # cadence govern every reading below it).
        # SLOW PHASE is a reading (the leg behind the headline), not trend
        # commentary, so it survives the fallback that cuts WHERE TIME GOES.
        if r.startswith("  SLOW PHASE"):
            return True
        # A breaching ROUTER LOAD row is the only place a sustained router
        # overload appears; the fallback must not spend it to name its cuts.
        if _router_load_breach(r):
            return True
        return (not r.strip() or r.startswith(
            ("MISHE NETWORK", "  HOME INTERNET", "  last probe:", "  SPEED ", "  UPLOAD ",
             "  WI-FI ", "  EXIT NODE", "  VPN ", "  DEVICE PING", "  DNS lookup", "  note: ",
             "  gstatic.com", "  cloudflare.com", "  router (LAN)")))
    def _outage_reading(i):
        # The heading, the newest DOWN episode and the span line are what a
        # reader asks the outage list: the trim above already drops the older
        # episodes by halves and names them, so the fallback must not then eat
        # the last reading or its heading. Live 2026-12-14 13:17Z, 80x24: the
        # span and the newest episode went, and the pane kept only "OUTAGES"
        # and "... 4 older outage episodes cut" -- an outage list that read as
        # empty. A heading alone is overhead (see the headings drop above), so
        # it is spared only while a reading of its section survives.
        src = groups[i][0]
        if src.startswith("  ... ") and ("older outage episode" in src
                                         or "older probe silence" in src):
            return True
        if src.startswith("  OUTAGES"):
            return any(g[0].startswith(("  DOWN ", "  NO PROBES", "  ("))
                       for g in groups[i + 1:])
        if src.startswith("  ("):
            return True
        return (src.startswith("  DOWN ")
                and not any(g[0].startswith("  DOWN ")
                            for g in groups[i + 1:]))
    def _wifi_quality_continuation(i):
        # The 5 GHz half of WI-FI QUALITY rides on 16-space continuation rows.
        # Prefix spares ("  WI-FI ") never match them (live 2026-12-14 08:54Z:
        # the 2.4 GHz row stayed at 80x24 while "5 GHz … much worse than
        # usual" was cut, so one band looked calm by omission). Only the band
        # rows are spared: the trailing "radio 57 C; …" row is a temperature,
        # not a band's health, and at 80x24 it was the last row holding a web
        # timing (gstatic at 23 rows, cloudflare at 24) off the pane.
        if not groups[i][0].startswith(" " * 16) or "GHz" not in groups[i][0]:
            return False
        j = i - 1
        while j >= 0 and groups[j][0].startswith(" " * 16):
            j -= 1
        return j >= 0 and groups[j][0].startswith("  WI-FI QUALITY")
    def _exit_node_continuation(i):
        # exit_line's reasons for non-GREEN clients ride on 17-space rows right
        # after EXIT NODE: they explain the verdict row itself, not detail the
        # fallback may spend (live 80x24 02:25Z: "2 of 3 not GREEN: note3
        # UNKNOWN …" survived while note3's UNKNOWN reason row was cut).
        if not groups[i][0].startswith(" " * 17):
            return False
        j = i - 1
        while j >= 0 and groups[j][0].startswith(" " * 17):
            j -= 1
        return j >= 0 and groups[j][0].startswith("  EXIT NODE")
    # The Wi-Fi rows are promised never cut, but this fallback's last pass drops any
    # middle group except EXIT NODE and the note, so a Wi-Fi block whose wrapped
    # continuations no longer fit lost its reading row while DEVICE PING stayed
    # (review of release ba60db70, 2026-12-19). Its continuations are expendable
    # detail; the head row is the reading, so trim the continuations first and keep
    # the head until nothing else is left.
    while rows_left() > max_rows:
        i = next((i for i, (src, wrapped) in enumerate(groups)
                  if src.startswith("  WI-FI ") and len(wrapped) > 1), None)
        if i is None:
            break
        # Mark the omission on the head row itself: it may fit max_cols while its
        # wrapped continuations did not, and the reading must not look complete.
        head = groups[i][1][0][:max_cols - 2].rstrip() + " …"
        groups[i] = [groups[i][0], [head]]
    while rows_left() > max_rows and len(groups) > 4:
        i = next((i for i in range(len(groups) - 2, 1, -1)
                  if groups[i][0].strip()
                  and not _fallback_spare(groups[i][0])
                  and not _outage_reading(i)
                  and not _wifi_quality_continuation(i)
                  and not _exit_node_continuation(i)),
                 None)
        if i is None:
            # When only the frame's contract rows remain over budget, secondary
            # detail has to yield before a current reading: link-rate step
            # continuations and, while no current DOWN outage exists, the
            # probe-silence span (the silence episode itself stays, so the
            # outage list still answers start and end). Live 80x24 2026-12-26
            # 11:42Z: the span kept its row while the fallback spent UPLOAD,
            # VPN and DEVICE PING, hiding two silent household devices from the
            # main pane. The cut note names what went.
            no_down = not any(g[0].startswith("  DOWN ") for g in groups)
            i = next((i for i in range(len(groups) - 2, 1, -1)
                      if groups[i][0].strip()
                      and (groups[i][0].lstrip().startswith("rate ")
                           or (no_down and groups[i][0].startswith("  (over the last")))),
                     None)
        if i is None:
            i = next((i for i in range(len(groups) - 2, 1, -1)
                      if groups[i][0].strip()
                      and groups[i][0].startswith(("  SPEED ", "  UPLOAD "))
                      and (groups[i - 1][0].startswith("  UPLOAD ") if groups[i][0].startswith("  SPEED ") else True)),
                     None)
        if i is None:
            i = next((i for i in range(len(groups) - 2, 1, -1)
                      if groups[i][0].strip()
                      and not groups[i][0].startswith("  EXIT NODE")
                      and not _exit_node_continuation(i)
                      and not groups[i][0].startswith("  note: ")),
                     None)
        if i is None:
            break
        cut.append(groups[i][0])
        groups = groups[:i] + groups[i + 1:]
    def _note_rows():
        # The note must not cost more rows than it explains: a narrow pane
        # that cut 24 readings spent 4 of 23 rows naming them (2026-12-13
        # 05:00Z). Names fill whole lines up to a cap; the rest is one
        # "and N more", so a name is never split and the count stays exact.
        labels = [_cut_label(r) for r in cut]
        head = "  ... %d reading(s) cut to fit the pane:" % len(cut)
        max_note = 2 if max_cols < NARROW_COLS else 4
        lines, cur, i = [], head, 0
        while i < len(labels):
            piece = (" " if cur == head else "" if not cur.strip() else ", ") + labels[i]
            rest = len(labels) - i - 1
            more = " and %d more" % rest if rest else ""
            # Only the last note line needs room for the tail: reserving it
            # on every line wasted the first line's end (live 2026-12-14
            # 17:10Z at 80x24: "…USUAL" stopped 13 cols short of " SPIKES"
            # while the second line still named one fewer section).
            reserve = len(more) if len(lines) == max_note - 1 else 0
            if len(cur) + len(piece) + reserve <= max_cols and len(lines) < max_note:
                cur += piece
                i += 1
                continue
            if len(lines) == max_note - 1:
                cur += " and %d more" % (len(labels) - i) if i < len(labels) else ""
                break
            lines.append(cur)
            cur = "    "
        lines.append(cur)
        return lines
    if cut:
        # The note takes one or more rows, so that many more must go: the
        # ranks and the fallback above stopped at exactly max_rows, and a
        # bare insert pushed the last row -- the closing note, or the note
        # itself -- off the end of the pane. Make room following _CUT_RANK
        # order (not frame order), or the front-most kept section -- SPEED,
        # near the top -- is dropped even though later groups rank lower.
        def spare(r):
            # The header, the verdict, the last-probe freshness header,
            # SPEED/UPLOAD, the Wi-Fi block, EXIT NODE, VPN, DEVICE PING
            # and the closing note are the frame's contract; everything
            # else goes first. A breaching ROUTER LOAD row is a reading the
            # narrow pane must not trade for its own cut note.
            return _router_load_breach(r) or not r.strip() or r.startswith(
                ("MISHE NETWORK", "  HOME INTERNET", "  last probe:", "  SPEED ", "  UPLOAD ",
                 "  WI-FI ", "  EXIT NODE", "  VPN ", "  DEVICE PING", "  DNS lookup", "  note: ",
                 "  gstatic.com", "  cloudflare.com", "  router (LAN)"))
        def _drop_for_note():
            # A blank separator carries no reading: spend it before any
            # section (live 2026-12-14 16:04Z at 80x24: the note's second row
            # took the OUTAGES heading while the blank before the closing
            # note stayed).
            src = drop(lambda r: r == "")
            if src is not None:
                return src
            # Link-rate steps and the wide-pane bonus rows (TCP retransmission
            # share, PaperVPN endpoint) are the detail that yields before the
            # router/uplink counters in _fit_pane's wide cut; making room for
            # the cut note spends them before it spends ROUTER LOAD (but
            # after the trend commentary and RECORDED 5-MIN ahead of them).
            # Anything already cuttable comes before the ranked sections: on
            # 2026-12-13 05:00Z making room for the note cut a second ROUTER
            # row (its label repeated in the note) while DEVICE PING, VPN and
            # sing-box LOG stayed below.
            # Follow _CUT_RANK order, not frame order: frame order put
            # PAPERVPN END (drawn before OUTAGES) ahead of the later router
            # counters, so making room for the note could drop a lower-ranked
            # reading while a higher-ranked one stayed (live 2026-12-16
            # 07:45Z: PAPERVPN END kept while WAN LINK and TCP RETRANS went).
            src = None
            for gi, group in enumerate(_CUT_RANK):
                if gi == router_rank:
                    src = drop(lambda r: not spare(r) and (
                        r.lstrip().startswith("rate ")
                        or (max_cols >= NARROW_COLS and r.startswith(wide_bonus))))
                    if src is not None:
                        break
                for prefix in group:
                    src = drop(lambda r, p=prefix: _cut_prefix_match(r, p)
                               and not spare(r))
                    if src is not None:
                        break
                if src is not None:
                    break
            if src is None:
                src = drop(lambda r: not spare(r) and not r.startswith(" " * 16))
            if src is None:
                # The band continuations the fallback spares (see
                # _wifi_quality_continuation) are not the note's to spend
                # either: live 2026-12-14 14:40Z this branch ate the 5 GHz
                # row to name the cuts, after the temperature row had gone.
                src = drop(lambda r: not spare(r)
                           and not (r.startswith(" " * 16) and "GHz" in r))
            return src
        while rows_left() + len(_note_rows()) > max_rows and len(groups) > 4:
            src = _drop_for_note()
            if src is None:
                break
            if src:
                cut.append(src)  # a spent blank is not a cut reading to name
        # Before the closing note, not before the last group.
        at = next((i for i in range(len(groups) - 1, 0, -1)
                   if groups[i][0] == "" and i + 1 < len(groups)), None)
        if at is None:
            # The blank was spent for the note: keep the note before the
            # closing note, not after it.
            at = next((i for i in range(1, len(groups))
                       if groups[i][0].startswith("  note: ")), len(groups) - 1)
        note = _note_rows()
        groups.insert(at, [note[0], note])
    # Collapse consecutive blanks; no content lost, no note needed.
    collapsed = []
    for r in flat():
        if r == "" and collapsed and collapsed[-1] == "":
            continue
        collapsed.append(r)
    out = collapsed[:max_rows]
    if out and collapsed[-1] not in out:
        # Last resort: protected rows alone filled the pane, so the slice cut
        # the closing note. It is the pane's contract; it takes the last row.
        out[-1] = collapsed[-1]
    return out


def render_frame():
    """The frame to print: the window, or a loud error frame when a line raises.

    A redraw that raises used to kill the loop and with it the whole outer window: a partly edited
    view (two files or two edits, not yet consistent) or any bug in one line made the pane vanish,
    and only the five-minute check noticed.  The error frame keeps the window alive, names the
    error, and says plainly that nothing in the pane is a reading until it clears.
    """
    try:
        return draw()
    except Exception as exc:  # noqa: BLE001 - one bad line must not take the window down
        tb = exc.__traceback__
        while tb is not None and tb.tb_next is not None:  # the innermost frame is the guilty line
            tb = tb.tb_next
        line = f" at line {tb.tb_lineno}" if tb is not None and tb.tb_lineno else ""
        return "\n".join([
            f"MISHE NETWORK  {time.strftime('%H:%M:%SZ', time.gmtime())}   the window cannot draw",
            "",
            f"  WINDOW ERROR  {type(exc).__name__}: {exc}{line}",
            f"  view code {VERSION[0]}",
            "",
            "  Nothing in this pane is a network reading until this clears: the whole window is",
            "  UNKNOWN, not calm. The view retries every 10 s and picks up its own file edits.",
        ])


if __name__ == "__main__":
    if "--once" in sys.argv:
        FULL_FRAME = "--full" in sys.argv
        print(draw())
    else:
        report_window_state_if_live()
        state_at = time.time()
        while True:
            STAMP = maybe_reexec(STAMP)
            # While an edit is refused the disk holds code this copy is not running; keep the header's
            # code label on the loaded copy, or it would name a commit/edits that never took effect.
            if not REFUSED and time.time() - VERSION_AT > 60:  # commits and edits show within a minute
                VERSION, VERSION_AT = code_version(), time.time()
            # Keep the live identity fresh, but let non-pane copies redraw without claiming the pane's
            # window.json. Otherwise a manual loop run can make the detector follow the wrong pid.
            if time.time() - state_at > 60:
                report_window_state_if_live()
                state_at = time.time()
            sys.stdout.write("\x1b[H\x1b[2J" + render_frame() + "\n")
            sys.stdout.flush()
            time.sleep(10)

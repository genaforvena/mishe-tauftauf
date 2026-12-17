#!/usr/bin/env python3
"""Outer window: the apartment as a terminal tile map, best guesses only.

Read-only, dependency-free. Draws the tile model from tools/map_tiles.py over
the derived files under SITE/senses/map (floorplan.json, map-state.json) and
redraws every 30 seconds. It does not sample cameras, phones or labels itself.
Run `python3 -I tools/map_render.py --site SITE` to refresh the derived files.

Usage:
  map_view.py            loop, redraw every 30 s until interrupted
  map_view.py --once     print one frame and exit
  map_view.py --plain    ASCII, no colour (also used when NO_COLOR is set or
                         stdout is not a terminal)

Missing, unreadable or stale files are shown as UNKNOWN, never as a guess.

Code reload: a long-lived pane started from a site release follows the pin
(runtime/current) — when the pinned copy of this view and its model changes,
the new copy is probed (imports, draws a frame, stays up) and this process
re-execs onto it from the pinned release root, so the pane never sits on a
superseded release until someone respawns it by hand. A copy run from a
checkout instead follows its own files. A new copy that would not start is
refused: the running pane keeps drawing and names the refusal.
"""
import ast
import datetime
import os
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import map_tiles  # noqa: E402

SITE = os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf"
SITE_PATH = Path(SITE).expanduser().resolve()
REDRAW_EVERY = 30  # seconds
OWN_FILES = (Path(__file__).resolve(), Path(__file__).resolve().parent / "map_tiles.py")
COPY_CHECK_TIMEOUT_S = 20   # a new copy that hangs at import must not freeze the redraw for long
LIVENESS_S = 1.0            # how long a launched copy must stay up before it may replace the pane
FIRST_FRAME_S = 10.0        # how long the launched copy may take to draw its first frame
EXIT_SETTLE_S = 0.5         # a copy that closed its stdout may still be exiting; do not call that a spin
REFUSED_CHARS = 120         # the reason a newer copy was not run, one line in the window
REFUSED = None              # (reason, when): the code on disk changed but the new copy would not start
FRAME_MARK = b"SENSES MAP"  # the banner line a live copy draws first


def pin_dir(site=None):
    """The release `runtime/current` names under the site, or None when unreadable."""
    try:
        pin = ((site or SITE_PATH) / "runtime" / "current").resolve(strict=True)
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
    """The (view, model) files this copy must stay current with.

    A copy loaded from a release follows the pin; anything else follows its own
    files, so a checkout run is never silently moved onto the pin. A release
    copy whose pin is unreadable stays on its own files until the pin resolves.
    """
    pin = pin_dir() if loaded_release_root() is not None else None
    if pin is not None:
        return (pin / "tools" / "map_view.py", pin / "tools" / "map_tiles.py")
    return OWN_FILES


def own_stamp():
    """Identity of the files `reload_files` watches; a change means stale.

    The watched paths are part of the identity: a pin move onto a release whose
    copies are byte-identical (same mtimes) must still read as a change, or the
    pane never learns it loaded from a superseded release. A file edited in
    place changes its mtime, so an edit and a pin move both differ.
    """
    files = reload_files()
    try:
        mtimes = tuple(p.stat().st_mtime_ns for p in files)
    except OSError:
        return None
    return (tuple(str(p) for p in files), mtimes)



def colour_wanted(plain_flag, stream):
    if plain_flag or os.environ.get("NO_COLOR") is not None:
        return False
    return stream.isatty()


def frame(now=None, color=False):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    model = map_tiles.model_from_site(SITE_PATH, now)
    return map_tiles.frame(model, now, color=color)


def copy_starts(path):
    """Whether the copy of this view at `path` can be imported, not merely compiled.

    A file can compile and still die while its top level runs. Re-execing into
    such a copy kills the pane, and only the five-minute check notices. Run the
    new copy with its main block disabled in a short subprocess and keep the
    running copy when that fails. Returns (ok, reason)."""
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


def first_frame_seen(proc):
    """Whether the launched copy has written its banner within FIRST_FRAME_S.

    Liveness alone cannot tell a view from a truncated loop that spins without
    drawing: both stay up. The frame is what a reader sees, so the copy must
    draw before it may replace the pane."""
    deadline = time.time() + FIRST_FRAME_S
    buf = b""
    while True:
        if FRAME_MARK in buf:
            return True
        left = deadline - time.time()
        if left <= 0:
            return False
        ready, _, _ = select.select([proc.stdout], [], [], min(0.05, left))
        if ready:
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                return FRAME_MARK in buf
            buf += chunk
            continue
        if proc.poll() is not None:
            # The copy may have written and exited between the select and the
            # poll; drain what the pipe still holds before calling it frameless.
            ready, _, _ = select.select([proc.stdout], [], [], 0)
            if not ready:
                return FRAME_MARK in buf


def last_stderr_line(proc):
    """The copy's own last error line, so a refusal says what failed."""
    lines = [line.strip() for line in proc.stderr.read().decode("utf-8", "replace").splitlines()
             if line.strip()]
    return lines[-1] if lines else ""


def copy_survives(path):
    """Whether the copy, launched as the loop launches it, draws a frame and keeps drawing.

    The import probe cannot see a save cut inside the main guard after a
    complete statement: that copy still has the guard, imports cleanly, prints
    its frame and exits, so the re-exec would leave no pane. The copy is
    started the way the re-exec starts it — no arguments, so it enters its
    redraw loop — with a throwaway site home so no shared state is touched.
    It must write its first frame and still be running LIVENESS_S later.
    Returns (ok, reason)."""
    path = Path(path)
    with tempfile.TemporaryDirectory(prefix="mishe-map-reload-check-") as home:
        # Both names must point at the throwaway home: MISHE_SEED_HOME wins in the resolver,
        # so leaving the real one set would let the probe read (and draw) the live site.
        env = dict(os.environ, MISHE_TAUFTAUF_HOME=home, MISHE_SEED_HOME=home)
        try:
            proc = subprocess.Popen([sys.executable, str(path)], cwd=str(path.parent.parent),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"{type(exc).__name__}: {exc}"
        try:
            if not first_frame_seen(proc):
                # A copy that closed its stdout but has not been reaped yet looks
                # alive for a moment; settle that brief exit before calling a spin.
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

    A save cut before that guard compiles and imports as a plain module, so the
    import probe alone would let it replace the pane with a copy that exits at
    once. The guard is what the re-exec runs."""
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

    "Current" is the pin for a release-loaded pane, the view's own files for a
    checkout run (see `reload_files`). A copy that does not compile, does not
    start, or has lost its main block is left running, the reason is shown in
    the pane (REFUSED) and the check is retried on the next redraw. The exec
    chdirs to the copy's release root first, so the pane's cwd names the code
    it runs. Returns the stamp to compare against next time."""
    global REFUSED
    files = reload_files()
    now = own_stamp()
    if now is None or stamp is None or now == stamp:
        REFUSED = None
        return stamp
    main_file = files[0]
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
    """One line for the pane when the copy on disk would not start; '' when it started."""
    if not REFUSED:
        return ""
    text = " ".join(str(REFUSED[0]).split())
    if len(text) > REFUSED_CHARS:
        text = text[:REFUSED_CHARS - 1] + "…"
    return f"EDIT REFUSED  the file on disk does not start ({text}); still running the copy below"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    plain = "--plain" in argv
    color = colour_wanted(plain, sys.stdout)
    if "--once" in argv:
        sys.stdout.write(frame(color=color))
        sys.stdout.flush()
        return 0
    stamp = own_stamp()
    try:
        while True:
            stamp = maybe_reexec(stamp)
            text = frame(color=color)
            refused = refused_line()
            if refused:
                # The frame is fitted to 41 rows; the refusal takes the pane's
                # 42nd row, and the frame's trailing newline goes so the last
                # line does not scroll the banner off.
                text = refused + "\n" + text.rstrip("\n")
            sys.stdout.write("\x1b[2J\x1b[H" + text)
            sys.stdout.flush()
            time.sleep(REDRAW_EVERY)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())

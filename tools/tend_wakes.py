"""The WAKES section of the tending pass: one line per declared mind, never omitted.

The roster is ``roles.declared(home)`` (the charters the site has), the single source of
truth for which minds exist. A mind with no dispatch record is shown as UNKNOWN, not dropped.
Pure: reads dispatch records and yield files, writes nothing.
"""
import glob
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import roles, state_files  # noqa: E402

STUCK_AFTER_S = 2400


def _alive(pid):
    """True/False for a recorded pid; None when the record names no pid to check.

    A started record past the bound is only stuck while its process runs. A wake
    killed at its bound (or vanished with a reboot) leaves the record behind, and
    the next wake of that role reconciles it: 2026-12-15 the senses record named
    pid 1371457, killed 19:36Z, and tend still read "STUCK > 40 min" at 21:33Z.
    A zombie is not running work, so it does not count as alive: ``kill(pid, 0)``
    succeeds for a zombie and its pid can be reused before the parent reaps it.
    Read the state from ``/proc/<pid>/stat`` instead, the same rule as
    ``core.dispatch_record.process_alive``, so the tending pass and the dispatch
    RED cannot disagree about one record.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
    except (OSError, UnicodeError, IndexError):
        return False
    return bool(fields) and fields[0] != "Z"


def ago(seconds):
    s = int(seconds)
    return f"{s}s" if s < 120 else f"{s // 60}min" if s < 7200 else f"{s / 3600:.1f}h"


def wakes(home, now, names=None):
    """[(role, line, stuck)] for every declared mind, in roster order."""
    home = str(home)
    names = sorted(roles.declared(home) if names is None else names)
    out = []
    for role in names:
        record_path = os.path.join(home, "dispatch", f"{role}.json")
        try:
            record = state_files.read_json(Path(record_path))
            when = os.path.getmtime(record_path)
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict):
            out.append((role, f"{role:13s} UNKNOWN   no dispatch record", False))
            continue
        state = str(record.get("state") or "UNKNOWN")
        alive = _alive(record.get("pid"))
        stuck = state == "started" and now - when > STUCK_AFTER_S and alive is True
        yields = sorted(glob.glob(os.path.join(home, "wakes", f"wake-{role}-*.yield.json")), key=os.path.getmtime)
        last = ago(now - os.path.getmtime(yields[-1])) if yields else "never"
        flag = "  <-- STUCK > 40 min" if stuck else ""
        if state == "started" and alive is False:
            state = "dead-run"
        out.append((role, f"{role:13s} {state:10s} since {ago(now - when)} ago; last yield {last} ago{flag}", stuck))
    return out

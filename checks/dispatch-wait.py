#!/usr/bin/env python3
"""Detector: a live promotion waiting on running wakes, and the wakes it waits behind.

The quiet lock (SITE/dispatch/.dispatch.lock) is held SHARED by every running wake and EXCLUSIVE by
a delivery or activation. A promote in ``waiting-for-wakes`` cannot take it until every running wake
ends. This check reads only: it probes the lock without blocking, reads the dispatch records for
wakes whose recorded pid is alive, and reads the live promote record through pin-lag's in_flight().

It reports the wait (seconds since the promote record was written, while it is still waiting) and
the holding roles with their pids and elapsed run time, so a resolver can tell which wake is the
long one. It does not move the lock, kill a wake or change any engine timeout.

Exit: 0 GREEN   no live promotion is waiting on wakes (the lock is free or only wakes hold it,
                 with no promotion waiting)
      1 AMBER   a promotion has waited on wakes for at least --amber-wait seconds
      2 RED     a promotion has waited on wakes for at least --red-wait seconds
      3 UNKNOWN the dispatch store or the lock cannot be read; a wait cannot be judged
"""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

AMBER_WAIT_S = 15 * 60.0
RED_WAIT_S = 45 * 60.0
"""Fallback RED bound, used only when the promotion's own hold bound cannot be read.

The normal RED bound is ``release_promotion.activation_hold_s``: the promotion gives up waiting
for the dispatch lock at that bound, so a wait short of it is legal (2026-12-10: a wake held the
lock 3139 s while promotion 397aadeb waited 3838 s; the site's route cap is 4200 s, so the
45-minute RED fired on a wait the promotion was still allowed to make).
"""
RUNNING_STATES = frozenset({"started", "unknown"})


def load_pin_lag():
    """pin-lag.py sits beside this file and owns the live promote record reader (in_flight)."""
    path = Path(__file__).resolve().parent / "pin-lag.py"
    spec = importlib.util.spec_from_file_location("pin_lag_for_dispatch_wait", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def elapsed_s(pid: int) -> float | None:
    """Seconds the process has run, from ps; None when it is not readable."""
    try:
        out = subprocess.run(["ps", "-o", "etimes=", "-p", str(pid)], capture_output=True,
                             text=True, timeout=10).stdout.strip()
        return float(out) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def quiet_lock_state(dispatch: Path) -> str:
    """'free', 'held' (shared wakes or an exclusive delivery), or 'unknown'.

    A non-blocking exclusive probe: success means no hold at all. The probe is released at once.
    """
    path = dispatch / ".dispatch.lock"
    if not path.exists():
        return "unknown"
    try:
        with path.open("a+") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return "held"
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return "free"
    except OSError:
        return "unknown"


def running_wakes(dispatch: Path) -> tuple[list[dict], bool]:
    """Running wake records whose pid is alive, and whether the store was readable."""
    holders = []
    try:
        paths = sorted(dispatch.glob("*.json"))
    except OSError:
        return [], False
    for path in paths:
        try:
            record = json.loads(path.read_text(errors="replace"))
        except (OSError, ValueError):
            return [], False
        if not isinstance(record, dict) or record.get("state") not in RUNNING_STATES:
            continue
        pid = record.get("pid")
        if not isinstance(pid, int) or not pid_alive(pid):
            continue
        holders.append({"role": record.get("role", "?"), "key": record.get("key", ""),
                        "pid": pid, "elapsed_s": elapsed_s(pid)})
    return holders, True


def promotion_hold_bound(home: Path) -> float:
    """The promotion's own bound on waiting for wakes (release_promotion.activation_hold_s)."""
    src = Path(__file__).resolve().parent.parent / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        from mishe_tauftauf.release_promotion import activation_hold_s
        return float(activation_hold_s(home))
    except Exception:  # the check must still answer when the package is not importable
        return RED_WAIT_S


def evaluate(home: Path, now: float, amber_wait: float = AMBER_WAIT_S,
             red_wait: float | None = None) -> tuple[int, list[str]]:
    dispatch = home / "dispatch"
    lock = quiet_lock_state(dispatch)
    holders, readable = running_wakes(dispatch)
    if lock == "unknown" or not readable:
        return 3, [f"dispatch store unreadable: lock={lock}, records readable={readable}"]

    pin_lag = load_pin_lag()
    promote = pin_lag.newest_record(home)
    lines = [f"quiet lock: {lock}; running wakes: {len(holders)}"]
    for hold in holders:
        age = "unknown" if hold["elapsed_s"] is None else f"{hold['elapsed_s']:.0f}s"
        lines.append(f"  holds: {hold['role']} pid {hold['pid']} key {hold['key']} ran {age}")

    waiting = promote is not None and promote.get("phase") == "waiting-for-wakes"
    if not waiting:
        lines.append("promotion waiting on wakes: none")
        return 0, lines

    created = promote.get("created_at")
    if not isinstance(created, (int, float)):
        lines.append("promotion waiting on wakes: created_at missing, wait unknown")
        return 3, lines
    wait = now - created
    sha = str(promote.get("sha") or "")[:8]
    lines.append(f"promotion {sha} waiting on wakes for {wait:.0f}s")
    if not holders and lock == "held":
        lines.append("lock held with no live wake record: a delivery or stale hold, not a wake")
    if red_wait is None:
        red_wait = promotion_hold_bound(home)
    lines.append(f"red bound: promotion gives up waiting at {red_wait:.0f}s")
    if wait >= red_wait:
        return 2, lines
    if wait >= amber_wait:
        return 1, lines
    return 0, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", "--home", dest="site", type=Path,
                        default=Path(__file__).resolve().parent.parent / ".mishe-tauftauf",
                        help="site home (--home is the name the scheduler coverage check passes)")
    parser.add_argument("--amber-wait", type=float, default=AMBER_WAIT_S)
    parser.add_argument("--red-wait", type=float, default=None,
                        help="override the RED bound (default: the promotion hold bound)")
    args = parser.parse_args(argv)
    code, lines = evaluate(args.site, time.time(), args.amber_wait, args.red_wait)
    state = {0: "GREEN", 1: "AMBER", 2: "RED", 3: "UNKNOWN"}[code]
    print(f"dispatch-wait {state}")
    for ln in lines:
        print(ln)
    return code


if __name__ == "__main__":
    sys.exit(main())

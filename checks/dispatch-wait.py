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


_PIN_LAG = None


def _pin_lag():
    global _PIN_LAG
    if _PIN_LAG is None:
        _PIN_LAG = load_pin_lag()
    return _PIN_LAG


def record_is_current(record: dict) -> bool:
    """Whether a dispatch record's live holder is the wake it names, and is still running.

    The recorded pid is the engine child. When that wake died without a
    terminal settlement the record keeps its pid, and the kernel reuses pids:
    on 2026-12-20 22:08Z this check listed the dead 21:46Z witness wake (pid
    1286642) while that pid belonged to the next witness engine, so it named a
    holder that did not hold the lock and credited the wrong wake. The process's
    own ``MISHE_WAKE_KEY`` environment is what identifies it; a pid whose
    environment cannot be read (or a zombie) is not evidence of a holder.
    """
    pid = record.get("pid")
    if not isinstance(pid, int) or not pid_alive(pid):
        return False
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        # Gone, a zombie (whose environ is empty), or a reused pid of another
        # user's process: none is evidence that this wake still runs.
        return False
    prefix = b"MISHE_WAKE_KEY="
    key = next((field[len(prefix):] for field in raw.split(b"\0") if field.startswith(prefix)), None)
    return key is not None and key.decode("utf-8", "replace") == record.get("key")


def parent_pid(pid: int) -> int | None:
    """Parent of ``pid`` from /proc/<pid>/stat; None when unreadable or no parent.

    The dispatch record's pid is the engine child (``engine_process.run_bounded``
    publishes ``process.pid`` via ``on_start``); the supervisor parent is the
    process that holds the quiet lock shared for the wake's whole run
    (``supervisor._running``). Sampling the recorded pid itself therefore read
    0% by construction (2026-12-13 live: 5/5 recorded engine pids held no lock,
    5/5 of their parents held it shared). The share must name the parent.
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        # comm in parens may contain spaces/parens; fields after the last ')'
        # start with state, then ppid.
        ppid = int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return ppid if ppid > 0 and ppid != pid else None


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



def promote_is_live(promote: dict) -> bool | None:
    """Delegate to pin-lag's canonical probe (record owner); tests may patch this name."""
    return _pin_lag().promote_is_live(promote)


def running_wakes(dispatch: Path, *, sample_s: float = 0.0) -> tuple[list[dict], bool]:
    """Running wake records whose recorded pid still runs that wake, and whether the store was readable.

    A record is a holder only when its pid's own environment names the record's
    wake key (``record_is_current``): an unsettled record keeps a pid the kernel
    later reuses, and listing it named a wake that had already died.
    """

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
        if not record_is_current(record):
            continue
        pid = record["pid"]
        holders.append({"role": record.get("role", "?"), "key": record.get("key", ""),
                        "pid": pid, "elapsed_s": elapsed_s(pid), "lock_share": None,
                        "lock_pid": None})
    if sample_s > 0 and holders:
        for hold in holders:
            hold["lock_pid"] = parent_pid(hold["pid"])
        sample_pids = sorted({h["lock_pid"] for h in holders if h["lock_pid"] is not None})
        shares = lock_shares(dispatch / ".dispatch.lock", sample_pids, sample_s) if sample_pids else {}
        for hold in holders:
            hold["lock_share"] = shares.get(hold["lock_pid"]) if hold["lock_pid"] is not None else None
    return holders, True


LOCK_SAMPLE_S = 1.0
"""Seconds of lock sampling per check run: bounded well inside the duty's 60 s timeout."""


def lock_shares(lock: Path, pids: list[int], sample_s: float) -> dict[int, float | None]:
    """Fraction of ``sample_s`` each pid held the quiet lock, read from /proc/<pid>/fdinfo.

    A flock is visible to the holder itself in fdinfo's ``lock:`` line (``1:`` POSIX,
    ``2:`` flock, ``->`` blocked). Linux has no way to ask *which* process holds a lock,
    so a wake that never shows a lock line in a one-second sample of ~1000 fps reads as
    0.0 rather than being guessed. None when /proc cannot be read for a pid.
    """
    hits = {pid: 0 for pid in pids}
    seen = {pid: 0 for pid in pids}
    inode = lock.stat().st_ino if lock.exists() else None
    if inode is None:
        return {pid: None for pid in pids}
    steps = max(1, int(sample_s / 0.01))
    for _ in range(steps):
        for pid in pids:
            try:
                names = os.listdir(f"/proc/{pid}/fd")
            except OSError:
                continue
            seen[pid] += 1
            held = False
            for name in names:
                try:
                    if os.stat(f"/proc/{pid}/fd/{name}").st_ino != inode:
                        continue
                    info = Path(f"/proc/{pid}/fdinfo/{name}").read_text()
                except OSError:
                    continue
                if any(line.startswith("lock:") and not line.rstrip().endswith("->")
                       for line in info.splitlines()):
                    held = True
                    break
            hits[pid] += held
        time.sleep(0.01)
    return {pid: (hits[pid] / seen[pid]) if seen[pid] else None for pid in pids}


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
             red_wait: float | None = None, sample_s: float = LOCK_SAMPLE_S) -> tuple[int, list[str]]:
    dispatch = home / "dispatch"
    lock = quiet_lock_state(dispatch)
    pin_lag = load_pin_lag()
    promote = pin_lag.newest_record(home)
    waiting = promote is not None and promote.get("phase") == "waiting-for-wakes"
    # The sample is a cost paid only while a promotion waits: otherwise no share is needed.
    holders, readable = running_wakes(dispatch, sample_s=sample_s if waiting else 0.0)
    if lock == "unknown" or not readable:
        return 3, [f"dispatch store unreadable: lock={lock}, records readable={readable}"]

    lines = [f"quiet lock: {lock}; running wakes: {len(holders)}"]
    for hold in holders:
        age = "unknown" if hold["elapsed_s"] is None else f"{hold['elapsed_s']:.0f}s"
        share = hold.get("lock_share")
        held = "" if share is None else f" held {100 * share:.0f}% of the last {sample_s:g}s"
        lines.append(f"  holds: {hold['role']} pid {hold['pid']} key {hold['key']} ran {age}{held}")

    if not waiting:
        lines.append("promotion waiting on wakes: none")
        return 0, lines

    # Age the wait from waiting_since, the stamp the promote writes when it enters this phase:
    # created_at is stamped before the whole check stage (up to CHECK_TIMEOUT_S, 25 min), so
    # aging from it reported a wait that had not happened yet (2026-12-13: 642d33e0's check ran
    # 12.3 min before the lock wait began, and dispatch-wait read AMBER for the check time).
    # But the record's phase is not rewritten when its process dies: a promotion stopped by a
    # reboot stayed "waiting-for-wakes" and read RED forever, because waiting_since alone is
    # older than any bound even when a successor restamped the wait in place (2026-12-14:
    # d326a898 waited from 21:28Z, the host rebooted at 21:35Z, and the record still read RED
    # 5 h later). The wait is no older than the newest stamp the record carries, so age from
    # that one: a live promote's waiting_since is newest; a stale deadline cannot outlive it.
    stamps = [stamp for stamp in (promote.get("waiting_since"), promote.get("created_at"))
              if isinstance(stamp, (int, float)) and not isinstance(stamp, bool)]
    if not stamps:
        lines.append("promotion waiting on wakes: waiting_since and created_at missing, wait unknown")
        return 3, lines
    wait = now - max(stamps)
    sha = str(promote.get("sha") or "")[:8]
    lines.append(f"promotion {sha} waiting on wakes for {wait:.0f}s")
    if not holders and lock == "held":
        lines.append("lock held with no live wake record: a delivery or stale hold, not a wake")
    if red_wait is None:
        red_wait = promotion_hold_bound(home)
    lines.append(f"red bound: promotion gives up waiting at {red_wait:.0f}s")
    if wait >= red_wait:
        # RED means a resolver should act, so the run behind the record must be live: a
        # promotion's unit (moving-pin-delivery-*, promote-head*) or its recorded pid. A
        # record past every bound whose process is gone is a dead run (a reboot or kill left
        # the phase behind), and RED would ask a resolver to fix a wait that is not happening.
        live = promote_is_live(promote)
        if live is None:
            lines.append("cannot tell whether the promotion is still running: no pid and the unit inventory is unreadable")
            return 3, lines
        if not live:
            lines.append("the promotion's process is not running: the record is a dead run, not a wait")
            return 0, lines
        lines.append("the promotion's process is running past its hold bound")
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
    parser.add_argument("--sample-s", type=float, default=LOCK_SAMPLE_S,
                        help="seconds of lock sampling per running wake while a promotion waits")
    args = parser.parse_args(argv)
    code, lines = evaluate(args.site, time.time(), args.amber_wait, args.red_wait, args.sample_s)
    state = {0: "GREEN", 1: "AMBER", 2: "RED", 3: "UNKNOWN"}[code]
    print(f"dispatch-wait {state}")
    for ln in lines:
        print(ln)
    return code


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Detector: the current user's inotify instance headroom.

On 2026-11-24 the user systemd manager held about 300 to 320 inotify instances
(one per path unit) against fs.inotify.max_user_instances=512. A new watcher then
fails with EMFILE, and the plant's revive service failed with "Too many open
files" before any signal went RED. This check counts every inotify instance the
current uid holds and compares it with the kernel limit.

The count is exact when sudo is available (passwordless on this host): fd tables
of non-dumpable processes, including the user systemd manager, are read as root.
On 2026-12-08 the unprivileged lower bound read 233 while the real count was 511
of 1024, so without root the count is a lower bound and, when anything is
hidden, the verdict is UNKNOWN rather than GREEN.

The lower bound has a second blind spot: it cannot see instances held by
processes that are not running now. The user manager hands instances back as
units stop, so right after an EMFILE burst the live count can sit well below the
level that just failed (2026-12-06: 17 EMFILE lines, then about 480 of 1024 live).
A successful kernel allocation is therefore a floor: if the user journal has an
EMFILE line within the last FLOOR_WINDOW seconds, the verdict is at least RED,
whatever the live count says. The journal scan is bounded to that window.

The limit was later raised to 1024 and EMFILE still recurred (2026-12-06,
mishe-wake-operator.path and mishe-wake-health.path), so the warn fraction is 0.8
rather than 0.85: exhausting the last fifth of the budget is a known failure, not
headroom.

Exit status:
  0  used is below WARN_FRACTION of the limit
  2  used is at or above WARN_FRACTION of the limit (headroom is gone)
  3  undecidable: the limit or the process table cannot be read
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

WARN_FRACTION = 0.8
LIMIT_PATH = "/proc/sys/fs/inotify/max_user_instances"
# A successful inotify allocation is a floor on the real usage: right after an EMFILE burst the
# manager has already released the instances of the units that stopped, so the live count can sit
# far below the level that just failed (2026-12-06: 17 EMFILE lines, then ~480 of 1024 live).
# The user journal is the only retained record of those lines, so it is scanned, bounded.
FLOOR_WINDOW = 6 * 3600
JOURNAL_MATCH = "Failed to allocate inotify fd"
# Exact count as root. Non-dumpable uid-owned processes (sd-pam, sshd, gpg-agent, the systemd
# manager itself) hide their fd tables from an unprivileged reader, so the readable count is
# only a lower bound: on 2026-12-08 it read 233 while the real usage was 511 of 1024. sudo is
# passwordless on this host; where it is not available the lower bound is reported as UNKNOWN.
# One find pass over every fd table, then one awk pass that keeps the processes whose real uid is ours.
# The earlier per-process loop (awk + ls + grep per pid) took about 35 s on 578 processes on
# 2026-12-08, past the 30 s probe limit, so the detector timed out instead of measuring.
ROOT_COUNT_SCRIPT = (
    "uid=$1; "
    "find /proc/[0-9]*/fd -maxdepth 1 -lname 'anon_inode:inotify' 2>/dev/null "
    "| cut -d/ -f3 | sort | uniq -c | "
    "awk -v uid=$uid '{ cnt[$2]=$1 } END { t=0; for (p in cnt) { "
    "f=\"/proc/\" p \"/status\"; "
    "while ((getline l < f) > 0) { if (l ~ /^Uid:/) { split(l, a); if (a[2]+0 == uid+0) t += cnt[p]; break } } "
    "close(f) } print t }'"
)


def read_limit(path: str = LIMIT_PATH) -> int | None:
    try:
        with open(path) as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        return None


def count_instances(proc: str = "/proc") -> tuple[int, int, list[str]]:
    """Return (inotify instances held by this uid, processes that could not be read, their comms).

    A uid-owned process whose fd table is denied to us (non-dumpable, e.g. an ssh session, gpg-agent
    or sd-pam) may hold instances we cannot count, so it is reported by name rather than as a bare
    number: the next reader can tell a transient exit from a hidden holder.
    """
    uid = os.getuid()
    total = 0
    unreadable: list[str] = []
    try:
        entries = os.listdir(proc)
    except OSError:
        return 0, -1, []
    for entry in entries:
        if not entry.isdigit():
            continue
        base = os.path.join(proc, entry)
        try:
            if os.stat(base).st_uid != uid:
                continue
            fds = os.listdir(os.path.join(base, "fd"))
        except OSError:
            # The process exited between listdir and stat, or is not ours to read.
            unreadable.append(f"{entry}:{_comm(base)}")
            continue
        for fd in fds:
            try:
                target = os.readlink(os.path.join(base, "fd", fd))
            except OSError:
                continue
            if target == "anon_inode:inotify":
                total += 1
    return total, len(unreadable), unreadable


def _comm(base: str) -> str:
    """The process's own name, or '?' when even that is unreadable."""
    try:
        with open(os.path.join(base, "comm")) as handle:
            return handle.read().strip() or "?"
    except OSError:
        return "?"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None,
                        help="override the kernel limit (used to exercise the RED path)")
    parser.add_argument("--warn", type=float, default=WARN_FRACTION,
                        help="fraction of the limit at which the signal goes RED")
    parser.add_argument("--floor-window", type=int, default=FLOOR_WINDOW,
                        help="seconds to look back for an inotify EMFILE line (0 disables)")
    args = parser.parse_args(argv)
    limit = args.limit if args.limit is not None else read_limit()
    if not limit or limit <= 0:
        print("UNKNOWN: cannot read fs.inotify.max_user_instances")
        return 3
    used, unreadable, hidden = count_instances()
    if unreadable < 0:
        print("UNKNOWN: cannot list /proc")
        return 3
    exact = exact_instances()
    # The EMFILE floor decides first: right after a burst the live count can be far below the
    # level that just failed, so a fresh failure line outranks any OK-looking live number.
    floor, journal_read = emfile_floor(args.floor_window)
    if floor:
        print(f"FAIL: {floor}; a new watcher can fail with EMFILE (2026-11-24, 2026-12-06 revive)")
        return 2
    if exact is not None:
        fraction = exact / limit
        line = (f"inotify instances {exact} of {limit} ({fraction:.0%}, exact as root); "
                f"warn at {args.warn:.0%}")
        if fraction >= args.warn:
            print("FAIL: " + line + "; a new watcher can fail with EMFILE (2026-11-24, 2026-12-06 revive)")
            return 2
        if not journal_read:
            print("UNKNOWN: " + line + f"; the journal was not readable, so an EMFILE burst "
                  f"within {args.floor_window}s cannot be ruled out")
            return 3
        print("OK: " + line)
        return 0
    # No privileged count: the user systemd manager is not readable from /proc (non-dumpable) and
    # holds one inotify instance per active path unit (2026-12-06: 232 path units, 10 readable
    # instances). Its active path units are therefore a lower bound on the real count.
    paths = active_path_units()
    lower = max(used, paths) if paths is not None else used
    fraction = lower / limit
    line = (f"inotify instances at least {lower} of {limit} ({fraction:.0%}; "
            f"{used} readable, {paths if paths is not None else 'unknown'} active path units); "
            f"warn at {args.warn:.0%}; processes unreadable {unreadable}"
            + (f" ({', '.join(hidden)})" if hidden else ""))
    if fraction >= args.warn:
        print("FAIL: " + line + "; a new watcher can fail with EMFILE (2026-11-24, 2026-12-06 revive)")
        return 2
    if unreadable > 0 or paths is None:
        # A readable count can undercount while uid-owned processes are hidden; do not call it GREEN.
        print("UNKNOWN: " + line + "; hidden holders make this a lower bound only")
        return 3
    if not journal_read:
        print("UNKNOWN: " + line + f"; the journal was not readable, so an EMFILE burst "
              f"within {args.floor_window}s cannot be ruled out")
        return 3
    print("OK: " + line)
    return 0


def active_path_units() -> int | None:
    """Count active path units of the current user manager (one inotify instance each)."""
    try:
        out = subprocess.run(
            ["systemctl", "--user", "list-units", "--type=path", "--state=active",
             "--no-legend", "--plain"],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return sum(1 for line in out.stdout.splitlines() if line.strip())


def emfile_floor(window: int) -> tuple[str | None, bool]:
    """(newest inotify EMFILE line in the last ``window`` seconds, whether the journal was read).

    A successful kernel allocation is a floor: after an EMFILE burst units stop and their
    instances are released, so the live count can read well below the level that just failed.
    The journal is the only retained record of the failure, so this is the evidence that the
    live number cannot provide. ``(None, True)`` means no line in the window; ``(None, False)``
    means the journal could not be read, so a burst cannot be ruled out.
    """
    if window <= 0:
        return None, True
    try:
        out = subprocess.run(
            # Priority first: an unfiltered -g scan of six hours took ~32 s on 2026-12-08 and
            # tripped the 20 s limit below, reading the journal as "unreadable". The EMFILE lines
            # are priority 3 (err), so -p err keeps every real match and the query takes ~0.3 s.
            ["journalctl", "--user", f"--since=-{window}s", "-p", "err", "-g", JOURNAL_MATCH,
             "-o", "short-iso", "--no-pager"],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, False
    # journalctl exits 1 when nothing matches; any other code means the journal was unreadable.
    if out.returncode not in (0, 1):
        return None, False
    lines = [line for line in out.stdout.splitlines() if JOURNAL_MATCH in line]
    return (lines[-1].strip() if lines else None), True


def exact_instances() -> int | None:
    """Count every inotify instance of this uid by reading fd tables as root.

    None when the privileged count is unavailable (no sudo, denied, timeout, garbage), so the
    caller can fall back to the honest lower bound instead of trusting a partial number.
    """
    try:
        out = subprocess.run(
            ["sudo", "-n", "sh", "-c", ROOT_COUNT_SCRIPT, "sh", str(os.getuid())],
            capture_output=True, text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    try:
        return int(out.stdout.strip())
    except ValueError:
        return None


if __name__ == "__main__":
    sys.exit(main())

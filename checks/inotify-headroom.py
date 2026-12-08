#!/usr/bin/env python3
"""Detector: the current user's inotify instance headroom.

On 2026-11-24 the user systemd manager held about 300 to 320 inotify instances
(one per path unit) against fs.inotify.max_user_instances=512. A new watcher then
fails with EMFILE, and the plant's revive service failed with "Too many open
files" before any signal went RED. This check counts every inotify instance the
current uid holds (from /proc/<pid>/fd) and compares it with the kernel limit.

The limit was later raised to 1024 and EMFILE still recurred (2026-12-06,
mishe-wake-operator.path and mishe-wake-health.path), so the warn fraction is 0.8
rather than 0.85: exhausting the last fifth of the budget is a known failure, not
headroom. The user systemd manager is the dominant holder and is unreadable from
/proc, so its active path units (one instance each) are counted as a lower bound.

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
    args = parser.parse_args(argv)
    limit = args.limit if args.limit is not None else read_limit()
    if not limit or limit <= 0:
        print("UNKNOWN: cannot read fs.inotify.max_user_instances")
        return 3
    used, unreadable, hidden = count_instances()
    if unreadable < 0:
        print("UNKNOWN: cannot list /proc")
        return 3
    # The user systemd manager is not readable from /proc (non-dumpable) and holds one
    # inotify instance per active path unit (2026-12-06: 232 path units, 10 readable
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


if __name__ == "__main__":
    sys.exit(main())

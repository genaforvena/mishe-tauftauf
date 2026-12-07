#!/usr/bin/env python3
"""Detector: the inner plants tmux server scope is running out of its memory cap.

The gap this closes.  ``mishe-tmux-server-plants.scope`` carries ``MemoryMax=1G``
(plant_boot.py, tools/tmux_restore.py).  On 2026-12-06 the scope was OOM-killed at
04:34:17Z with the view panes inside it, and the kill took the inner tmux server
and two producer units down with it.  No signal fired before the kill: the tending
pass saw "inner tmux DOWN" only after the cap had been crossed.

systemd records ``MemoryPeak`` for a scope's whole life.  The peak is the highest
memory the scope reached since it started, so reading it at any time shows how
close the scope has come to its cap, without a race against the kill.

This check reads the scope's ``MemoryPeak`` and ``MemoryMax`` and reports the ratio.

  * peak at or above ``--ratio`` (default 0.9) of MemoryMax is RED (exit 2): the
    scope has already used most of its headroom in this life.
  * a readable scope below the ratio is GREEN (exit 0).
  * an unreadable scope, missing MemoryMax, or an unlimited cap is UNKNOWN (exit 3).
    A scope that is not running is UNKNOWN too, because its peak then says nothing
    about the present; it is not GREEN.

Stdlib only.  Exit status: 0 GREEN, 2 RED, 3 UNKNOWN.
"""
from __future__ import annotations

import argparse
import subprocess
import sys

SCOPE = "mishe-tmux-server-plants.scope"
DEFAULT_RATIO = 0.9
PROPS = "ActiveState,MemoryPeak,MemoryMax,MemoryCurrent"


def run_systemctl(args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=20)


def read_scope(run, scope: str) -> dict:
    """Properties of the scope as a dict, raising RuntimeError when unreadable."""
    res = run(["show", scope, "-p", PROPS])
    if res.returncode != 0:
        raise RuntimeError(f"show {scope} failed: {res.stderr.strip() or res.returncode}")
    props = dict(line.split("=", 1) for line in res.stdout.splitlines() if "=" in line)
    missing = [k for k in PROPS.split(",") if k not in props]
    if missing:
        raise RuntimeError(f"show {scope} returned no {','.join(missing)}")
    return props


def evaluate(props: dict, ratio: float) -> tuple[int, str]:
    """(exit code, one-line verdict) for one scope reading."""
    state = props["ActiveState"]
    if state != "active":
        return 3, (f"UNKNOWN {SCOPE} is {state}; its peak says nothing about the present "
                   f"(the plants tmux server is not in this scope: check where its server runs, "
                   f"`tmux -S /tmp/tmux-$(id -u)/default display -p '#{{pid}}'` then /proc/<pid>/cgroup)")
    cap_text = props["MemoryMax"]
    if cap_text in ("", "infinity") or not cap_text.isdigit():
        return 3, f"UNKNOWN {SCOPE} has no MemoryMax (value {cap_text!r})"
    peak_text = props["MemoryPeak"]
    if not peak_text.isdigit():
        return 3, f"UNKNOWN {SCOPE} MemoryPeak unreadable ({peak_text!r})"
    cap = int(cap_text)
    peak = int(peak_text)
    share = peak / cap
    mib = lambda n: f"{n / (1024 * 1024):.0f}M"  # noqa: E731
    detail = (f"peak {mib(peak)} of MemoryMax {mib(cap)} ({share:.0%}), "
              f"current {mib(int(props.get('MemoryCurrent', '0') or 0))}")
    if share >= ratio:
        return 2, (f"RED {SCOPE} {detail}: at or above {ratio:.0%} of its cap in this life; "
                   f"a memory kill of the inner tmux server is the next step")
    return 0, f"GREEN {SCOPE} {detail}: below {ratio:.0%} of its cap"


def main(argv=None, run=run_systemctl) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--home", help="site home; accepted for the runner's argv")
    parser.add_argument("--scope", default=SCOPE)
    parser.add_argument("--ratio", type=float, default=DEFAULT_RATIO)
    args = parser.parse_args(argv)
    try:
        props = read_scope(run, args.scope)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"plants-scope-memory-headroom: UNKNOWN {args.scope} unreadable: {exc}", file=sys.stderr)
        return 3
    code, line = evaluate(props, args.ratio)
    print(f"plants-scope-memory-headroom: {line}")
    return code


if __name__ == "__main__":
    sys.exit(main())

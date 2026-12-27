#!/usr/bin/env python3
"""Detector: the plants tmux server is running out of its memory cap.

The gap this closes.  The plants tmux server is capped (``MemoryMax=1G``,
plant_boot.py, tools/tmux_restore.py).  On 2026-12-06 the scope was OOM-killed at
04:34:17Z with the view panes inside it, and the kill took the inner tmux server
and two producer units down with it.  No signal fired before the kill: the tending
pass saw "inner tmux DOWN" only after the cap had been crossed.

This check finds the live server first: the outer ``plants`` server on the default
socket — only when that server holds a ``plants`` session or its session list
cannot be read, because a login's own tmux server answers on the same socket
and is not a plants server (2026-12-16: pid 74923 `tmux new -t op`, on which
`plants` was later created, so its cgroup stays the login's uncapped scope) —
falling back to the inner plant server socket. It then reads the

Following the pid instead of one unit name matters.  The named scope
``mishe-tmux-server-plants.scope`` existed only while the server was launched
through ``systemd-run --scope``.  A server started plainly (as the live one was)
lives in its starter's cgroup, ``plant-mishe-ui.service``, with no cap; reading
the named scope then said UNKNOWN forever while the real server went unwatched,
and the inner server sits in an anonymous ``run-*.scope`` whose name changes
every restart.

``memory.peak`` is a lifetime high-water mark that never falls, so a peak at the
cap is not by itself a live problem: on 2026-12-10 the scope read peak 1024M of
1024M while current was 66M, anon 52M and no OOM kill had happened, and the
signal stayed RED for hours on that one past event.  A permanently RED alarm
cannot tell a new cap hit from the old one.  The verdict therefore separates the
two:

  * a live squeeze is RED (exit 2): an OOM kill in this life, or anonymous
    memory (``anon`` in ``memory.stat``, which is what a kill would have to
    free) at or above ``--ratio`` (default 0.9) of memory.max. ``memory.current``
    counts reclaimable page cache: on 2026-12-25 the scope read current 1024M
    of 1024M with anon 51M, 119194 cap-reclaim events and no OOM kill, so
    judging ``memory.current`` kept this permanently RED on file cache. When
    ``memory.stat`` is unreadable the check falls back to ``memory.current``.
  * a peak at or above the ratio with current below it and no OOM kill is GREEN
    (exit 0), reported as a spent cap hit with the peak, anon and cap-reclaim
    counts kept in the line as evidence;
  * a readable cgroup below the ratio is GREEN.
  * an unreadable cgroup, no memory.max, or an unlimited cap is UNKNOWN (exit 3),
    naming the cgroup and pid it read.  A missing server is UNKNOWN too, never GREEN.
"""
from __future__ import annotations

import argparse
import subprocess
import sys

SERVER_UNIT = "mishe-tmux-server-plants.scope"
DEFAULT_RATIO = 0.9


def default_socket() -> str:
    import os
    return f"/tmp/tmux-{os.getuid()}/default"


def inner_socket() -> str:
    import os
    return f"/tmp/tmux-{os.getuid()}/mishe-tauftauf/tmux-{os.getuid()}/default"


def server_pid(run_tmux, socket: str) -> int | None:
    """pid of the tmux server bound to this socket, or None when no server answers."""
    res = run_tmux(["display", "-p", "#{pid}"], socket)
    text = res.stdout.strip()
    return int(text) if res.returncode == 0 and text.isdigit() else None


def outer_is_plants(run_tmux, socket: str) -> bool:
    """Whether the default socket's server is the plants outer server: it holds a
    `plants` session, or its session list cannot be read (judge it anyway; the
    cgroup reading decides). A readable list without `plants` is a human login's
    own tmux server that happens to answer on the shared default socket."""
    res = run_tmux(["list-sessions", "-F", "#{session_name}"], socket)
    return res.returncode != 0 or "plants" in res.stdout.splitlines()


def server_pids(run_tmux) -> list[tuple[int, str]]:
    """(pid, socket) of every answering plant tmux server: outer first, then inner.

    The default socket is shared: a login can create a human tmux server there
    first (`tmux new -t op`, 2026-12-16 pid 74923 in session-116.scope), and the
    `plants` session is then created on that same server, so its cgroup stays
    the login's uncapped scope — plant_boot.layout migrates it to the scoped
    launch only when it holds no foreign session. A default server with a
    readable session list and no `plants` session is not a plants server at
    all, so it is skipped rather than judged. The inner socket is this plant's
    own server by construction and is judged on pid alone.
    """
    found = []
    outer = default_socket()
    if (pid := server_pid(run_tmux, outer)) is not None and outer_is_plants(run_tmux, outer):
        found.append((pid, outer))
    inner = inner_socket()
    if (pid := server_pid(run_tmux, inner)) is not None:
        found.append((pid, inner))
    return found


def run_tmux(args, socket):
    return subprocess.run(["tmux", "-S", socket, *args], capture_output=True, text=True, timeout=20)


def cgroup_path(pid: int, read_file=None) -> str:
    """The unified cgroup path of a pid, from /proc/<pid>/cgroup."""
    read_file = read_file or (lambda p: open(p, encoding="utf-8").read())
    for line in read_file(f"/proc/{pid}/cgroup").splitlines():
        fields = line.split(":", 2)
        if len(fields) == 3 and fields[0] == "0":
            return fields[2]
    raise RuntimeError(f"/proc/{pid}/cgroup has no unified (0::) line")


def read_cgroup(cgroup: str, read_file=None) -> dict:
    """memory.current/max/peak of a cgroup as a dict of raw strings.

    Also the evidence that tells a kill risk from reclaim churn: ``memory.events`` (oom_kill
    and the count of times the cap was hit) and the anonymous share of ``memory.stat``. The
    peak counts reclaimable page cache too, so a peak at the cap alone does not say memory
    is about to be killed. Those extra reads are optional; a missing file reads as ''.
    """
    read_file = read_file or (lambda p: open(p, encoding="utf-8").read())
    base = f"/sys/fs/cgroup{cgroup}"
    props = {k: read_file(f"{base}/{k}").strip() for k in ("memory.current", "memory.max", "memory.peak")}
    for key, name in (("events", "memory.events"), ("stat", "memory.stat")):
        try:
            props[key] = read_file(f"{base}/{name}")
        except (OSError, KeyError, ValueError):
            props[key] = ""
    return props


def _counter(text: str, name: str) -> int | None:
    """One named counter from a cgroup v2 flat-keyed file (``memory.events``, ``memory.stat``)."""
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] == name and fields[1].isdigit():
            return int(fields[1])
    return None


def nearest_cap(cgroup: str, read_file=None) -> tuple[str, int | None]:
    """(cgroup path, cap) of the nearest ancestor-or-self with a numeric memory.max, or (cgroup, None).

    An uncapped cgroup is still bounded by whatever slice above it sets: the outer server sat in
    plant-mishe-ui.service (memory.max 'max', every ancestor to the root also 'max') while
    mishe-plants.slice above it was capped at 17.4G, so "no cap here" was not "no cap anywhere".
    """
    read_file = read_file or (lambda p: open(p, encoding="utf-8").read())
    path = cgroup
    while True:
        try:
            text = read_file(f"/sys/fs/cgroup{path}/memory.max").strip()
        except OSError:
            text = ""
        if text.isdigit():
            return path, int(text)
        if path in ("", "/"):
            return cgroup, None
        path = path.rsplit("/", 1)[0]


def evaluate(pid: int, cgroup: str, props: dict, ratio: float, cap_from: tuple[str, int | None] | None = None, own_peak: int | None = None) -> tuple[int, str]:
    """(exit code, one-line verdict) for one server cgroup reading."""
    where = f"pid {pid} in {cgroup}"
    cap_text = props["memory.max"]
    if cap_text == "max" or not cap_text.isdigit():
        # Name what the unbounded cgroup has already used, and how much of it is this server's
        # own: the cgroup peak covers every process in the scope, so without the server's VmHWM
        # a human's shell memory reads as the plants server's.
        peak_text = props["memory.peak"]
        used = (f"peak {int(peak_text) / (1024 * 1024):.0f}M in this life"
                if peak_text.isdigit() else f"memory.peak {peak_text!r}")
        if own_peak is not None:
            used += f", of which the server itself peaked at {own_peak / (1024 * 1024):.0f}M (VmHWM)"
        if cap_from and cap_from[1] is not None:
            ancestor, cap = cap_from
            return 3, (f"UNKNOWN {where} has no memory cap of its own (memory.max {cap_text!r}, {used}); "
                       f"its nearest bounded ancestor {ancestor} allows {cap / (1024 * 1024):.0f}M, which "
                       f"this reading cannot attribute to the server alone; restart it under the "
                       f"scoped launch to give it a cap")
        return 3, (f"UNKNOWN {where} has no memory cap (memory.max {cap_text!r}, {used}); "
                   f"the server is unbounded, so there is no headroom to report; "
                   f"restart it under the scoped launch to give it a cap")
    peak_text = props["memory.peak"]
    if not peak_text.isdigit():
        return 3, f"UNKNOWN {where} memory.peak unreadable ({peak_text!r})"
    cap = int(cap_text)
    peak = int(peak_text)
    share = peak / cap
    mib = lambda n: f"{n / (1024 * 1024):.0f}M"  # noqa: E731
    current = int(props["memory.current"]) if props["memory.current"].isdigit() else None
    anon = _counter(props.get("stat", ""), "anon")
    detail = (f"peak {mib(peak)} of memory.max {mib(cap)} ({share:.0%}), "
              f"current {mib(current) if current is not None else '0'}")

    current_high = current is not None and current / cap >= ratio
    anon_high = anon is not None and anon / cap >= ratio
    # memory.current includes file memory (which includes swap-backed tmpfs/shmem, not all
    # reclaimable) and kernel memory, so a scope whose cache fills the cap can stay at
    # current/max 100% without risk of a kill; anon is what a kill would free.
    live = anon_high if anon is not None else current_high
    if share < ratio and not current_high and not live:
        return 0, f"GREEN {where} {detail}: below {ratio:.0%} of its cap"

    # Say what the memory is before implying a kill. oom_kill counts real kills; the anon
    # share is the memory a kill would have to free. The rest of current is file and kernel
    # memory, not all reclaimable (file includes tmpfs/shmem), so a cap hit with oom_kill 0
    # is reclaim pressure, not an imminent kill.
    oom_kills = _counter(props.get("events", ""), "oom_kill")
    cap_hits = _counter(props.get("events", ""), "max")
    parts = []
    if anon is not None and current is not None:
        parts.append(f"anon {mib(anon)} of current {mib(current)}; the rest is file and kernel memory, not all reclaimable")
    if cap_hits is not None:
        parts.append(f"{cap_hits} cap-reclaim event(s)")
    if oom_kills is None:
        outcome = "OOM-kill count unreadable"
    elif oom_kills > 0:
        outcome = f"{oom_kills} OOM kill(s) in this life"
    else:
        outcome = "no OOM kill in this life"
    if anon is not None and cap:
        outcome += f"; now anon is {anon / cap:.0%} of the cap"
    extra = "; ".join(parts + [outcome])

    # memory.peak is a lifetime high-water mark and never falls, so a peak at the cap alone
    # would keep this RED forever after a single past event (2026-12-10: peak 1024M/1024M,
    # current 66M, anon 52M, oom_kill 0, RED for hours). RED only while the squeeze is live:
    # an OOM kill in this life, or anon now at the ratio. A spent peak or a cache-filled
    # current stays GREEN with its evidence in the line, so the next real hit is a change again.
    if oom_kills and oom_kills > 0:
        return 2, (f"RED {where} {detail}: at or above {ratio:.0%} of its cap ({extra})")
    if live:
        what = "anon" if anon is not None else "current"
        return 2, (f"RED {where} {detail}: {what} at or above {ratio:.0%} of its cap now ({extra})")
    if current_high:
        return 0, (f"GREEN {where} {detail}: current at {current / cap:.0%} of its cap now but anon "
                   f"{anon / cap:.0%} is below {ratio:.0%} ({extra})")
    return 0, (f"GREEN {where} {detail}: peak at {share:.0%} of its cap was reached in this life and "
               f"has since fallen back ({extra})")



def process_peak(pid: int, read_file=None) -> int | None:
    """VmHWM of one pid in bytes, or None when /proc/<pid>/status cannot be read.

    An uncapped cgroup's memory.peak covers every process in it: the live outer server sat in a
    login session scope (peak 1059M) while the tmux server itself peaked at 67M, so the cgroup
    number alone would attribute a human's shell memory to the plants server."""
    read_file = read_file or (lambda p: open(p, encoding="utf-8").read())
    try:
        text = read_file(f"/proc/{pid}/status")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("VmHWM:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) * 1024
    return None


def read_server(pid: int, ratio: float, read_file) -> tuple[int, str]:
    """(exit code, verdict) for one pid's cgroup, UNKNOWN with the cause when it cannot be read."""
    try:
        cgroup = cgroup_path(pid, read_file)
        props = read_cgroup(cgroup, read_file)
        return evaluate(pid, cgroup, props, ratio, nearest_cap(cgroup, read_file),
                        process_peak(pid, read_file))
    except (RuntimeError, OSError) as exc:
        return 3, f"UNKNOWN cgroup of pid {pid} unreadable: {exc}"


def combine(readings: list[tuple[int, str]]) -> tuple[int, str]:
    """The worst of several server readings (RED beats UNKNOWN beats GREEN), all of them named."""
    rank = {2: 0, 3: 1, 0: 2}
    code = min((c for c, _ in readings), key=rank.__getitem__)
    return code, "; ".join(line for _, line in readings)


def main(argv=None, run_tmux=run_tmux, read_file=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--home", help="site home; accepted for the runner's argv")
    parser.add_argument("--pid", type=int, action="append",
                        help="server pid to read (repeatable) instead of finding the live servers")
    parser.add_argument("--ratio", type=float, default=DEFAULT_RATIO)
    args = parser.parse_args(argv)
    servers = [(pid, "explicit --pid") for pid in args.pid] if args.pid else server_pids(run_tmux)
    if not servers:
        print(f"plants-scope-memory-headroom: UNKNOWN no tmux server answers on "
              f"{default_socket()} or {inner_socket()}; nothing to watch", file=sys.stderr)
        return 3
    code, line = combine([read_server(pid, args.ratio, read_file) for pid, _ in servers])
    print(f"plants-scope-memory-headroom: {line}")
    return code


if __name__ == "__main__":
    sys.exit(main())

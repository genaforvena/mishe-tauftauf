#!/usr/bin/env python3
"""Detector: free memory on the GPU, so a large load is not started blind.

The Qwen4 load gate (operator, 2026-12-10) needs 10 GiB free before a big model is
loaded. That number was re-read by hand from ``nvidia-smi`` each wake: at 13:46Z the
card showed 7,103 MiB free of 12,288 MiB while ``tgft-train-llama-clone.service``
(the finest-tunes plant) held 4,800 MiB. This check reads it once per period and
names the largest holder so the gate is a signal, not a remembered command.
The holder is named by pid and by its systemd unit (from /proc/<pid>/cgroup):
a bare pid does not survive the on-demand holder it names, while the unit
(2026-12-14: socket-activated ``mesh-voice-clone.service``, 300 s idle exit)
is the stable cause a load decision judges. A holder under another plant's
slice (``tgft-plants.slice``, 2026-12-16) is tagged ``[neighbour plant]`` so a
resolver classifies it without re-reading dispositions; a readable holder
outside ``mishe-plants.slice`` but not under any ``*-plants.slice`` (2026-12-17:
a plain ``systemd-run --user`` transient from finest-tunes' private scratch
evaluation ran in ``app.slice``) is tagged ``[outside mishe-plants.slice]``.
The verdict stays RED either way, because the gate is about free memory
available for a large load, not about who is using it. The RED also names the
holder's elapsed age (from /proc/<pid>/stat starttime), so a fresh on-demand
holder on its idle-exit path is distinguishable from one stuck past it
(2026-12-27: two ~5 min REDs from a 300 s-idle voice daemon).

  free MiB   from nvidia-smi    RED below the gate (default 10240 MiB)

Exit status:
  0  free memory at or above the gate (GREEN)
  2  free memory below the gate (RED)
  3  nvidia-smi is missing, fails or prints no number (UNKNOWN); never GREEN

Usage: gpu-free.py [--min-free-mib N] [--smi PATH]   (PATH defaults to nvidia-smi;
tests pass a fake script)
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

GATE_MIB = 10 * 1024

GREEN, RED, UNKNOWN = 0, 2, 3


RETRY_S = 2.0
"""Seconds to keep asking after an nvidia-smi query fails transiently.

Measured 2026-12-11: three consecutive delivery suites (11:07, 11:18, 11:28Z) failed
``test_real_nvidia_smi_answers_on_this_host`` while the card and driver were fine, and
the same query answers outside the suite every time (8/8 direct runs, ~1.9 s each). Under
the four-worker suite the driver can miss one query; one miss must not fail a promotion,
while a driver that is really gone still ends UNKNOWN after the bounded window. A query
that runs and prints nothing is a real answer (no compute apps) and is not retried.
"""


def smi(path: str, *args: str) -> str | None:
    """One nvidia-smi query, or None when it cannot run or keeps failing for the retry window."""
    deadline = time.monotonic() + RETRY_S
    while True:
        try:
            run = subprocess.run([path, *args], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            run = None
        if run is not None and run.returncode == 0:
            return run.stdout
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.25)


def free_mib(path: str) -> int | None:
    """Free GPU memory in MiB from the first GPU, or None when unreadable."""
    out = smi(path, "--query-gpu=memory.free", "--format=csv,noheader,nounits")
    if out is None:
        return None
    for line in out.splitlines():
        line = line.strip()
        if line:
            try:
                return int(line)
            except ValueError:
                return None
    return None


def holder_unit(pid: str, proc_root: str | Path = "/proc") -> str:
    """The systemd unit owning ``pid`` from its cgroup, or "" when unreadable.

    A bare pid dies with the on-demand holder it names (2026-12-14: the
    socket-activated ``mesh-voice-clone.service`` flipped gpu-free RED on
    every 300 s-idle synth), so the RED names the unit as well: the unit is
    stable across pid churn and is what a load decision must judge. Any
    read failure keeps the pid-only wording; never raise.
    """
    try:
        text = (Path(proc_root) / pid / "cgroup").read_text(errors="ignore")
    except OSError:
        return ""
    for line in text.splitlines():
        unit = line.rsplit("/", 1)[-1].strip()
        if unit.endswith(".service"):
            return f" ({unit})"
    return ""


def holder_age(pid: str, proc_root: str | Path = "/proc",
               now: float | None = None) -> str:
    """`, age Ns` for the holder process, or "" when unreadable.

    The RED already names the unit, but not whether the holder is a fresh
    on-demand synth (``mesh-voice-clone.service`` exits after 300 s idle) or a
    process stuck past its idle exit. 2026-12-27: the gate flipped RED twice
    from a 2 GiB holder and cleared in ~5 min both times; the resolver had to
    run ``ps`` to see the process was ~252 s old and on its idle-exit path.
    Elapsed time is starttime (field 22 of ``/proc/<pid>/stat``) plus btime
    from ``/proc/stat``. Any read failure keeps the unit-only wording; never raise.
    """
    try:
        stat_text = (Path(proc_root) / pid / "stat").read_text(errors="ignore")
        start_ticks = int(stat_text.rsplit(")", 1)[1].split()[19])
        btime = None
        for line in (Path(proc_root) / "stat").read_text(errors="ignore").splitlines():
            if line.startswith("btime "):
                btime = int(line.split()[1])
                break
        if btime is None:
            return ""
        ticks = os.sysconf("SC_CLK_TCK")
        elapsed = (time.time() if now is None else now) - (btime + start_ticks / ticks)
    except (OSError, ValueError, IndexError):
        return ""
    if elapsed < 0:
        return ""
    return f", age {int(elapsed)}s"


def holder_origin(pid: str, proc_root: str | Path = "/proc") -> str:
    """Tag a holder that is outside this plant's workload slice, or "" if unknown/own.

    `` [neighbour plant]`` is kept for a holder under another ``*-plants.slice``
    (``tgft-plants.slice``, 2026-12-16). A readable holder that is outside
    ``mishe-plants.slice`` and not under a plant slice gets
    `` [outside mishe-plants.slice]``: 2026-12-17 a plain ``systemd-run --user``
    transient from finest-tunes' private scratch evaluation ran in ``app.slice``
    (``row37-w50-short-seed1.service``), which the slice-only test missed.
    Cgroup alone cannot call every app.slice process a neighbour (our own
    ``mesh-voice-clone.service`` runs there), so the second tag states only what
    was read. Any read failure or empty path is untagged; never raise.
    """
    try:
        text = (Path(proc_root) / pid / "cgroup").read_text(errors="ignore")
    except OSError:
        return ""
    components: list[str] = []
    for line in text.splitlines():
        path = line.rsplit(":", 1)[-1]
        components.extend(c for c in path.split("/") if c)
    if not components:
        return ""
    if "mishe-plants.slice" in components:
        return ""
    if any(c.endswith("-plants.slice") for c in components):
        return " [neighbour plant]"
    return " [outside mishe-plants.slice]"


def holder_is_neighbour(pid: str, proc_root: str | Path = "/proc") -> bool:
    """True when ``pid`` sits under another plant's slice, not ours.

    Our plants run under ``mishe-plants.slice``; a sibling plant runs under
    its own ``<name>-plants.slice`` (2026-12-16: ``tgft-plants.slice`` holding
    6,534 MiB for row37-w50-topic). The tag only names the holder; it never
    changes the verdict. Any read failure is not-a-neighbour: never raise.
    """
    return holder_origin(pid, proc_root) == " [neighbour plant]"


def top_holder(path: str, proc_root: str | Path = "/proc") -> str:
    """``; top holder ...`` for the compute process using the most memory, or ""."""
    out = smi(path, "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits")
    if out is None:
        return ""
    best: tuple[int, str] | None = None
    for line in out.splitlines():
        pid, _, used = line.partition(",")
        try:
            used_mib = int(used.strip().split()[0])
        except (ValueError, IndexError):
            continue
        if best is None or used_mib > best[0]:
            best = (used_mib, pid.strip())
    if best is None:
        return ""
    return (f"; top holder pid {best[1]} using {best[0]} MiB"
            f"{holder_unit(best[1], proc_root)}{holder_age(best[1], proc_root)}"
            f"{holder_origin(best[1], proc_root)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--min-free-mib", type=int, default=GATE_MIB)
    parser.add_argument("--smi", default="nvidia-smi")
    args = parser.parse_args(argv)
    free = free_mib(args.smi)
    if free is None:
        print(f"UNKNOWN nvidia-smi could not be read ({args.smi})")
        return UNKNOWN
    if free < args.min_free_mib:
        print(f"RED free {free} MiB below the {args.min_free_mib} MiB gate{top_holder(args.smi)}")
        return RED
    print(f"GREEN free {free} MiB at or above the {args.min_free_mib} MiB gate")
    return GREEN


if __name__ == "__main__":
    sys.exit(main())

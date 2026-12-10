#!/usr/bin/env python3
"""Detector: the host has room for one more large load (GPU model, local engine).

The 2026-12-10 Qwen4 trial tripped the host guard twice while memory PSI stayed near 0: the
trip signal was available memory and IO pressure (SSD streaming of experts), not memory stall.
This check reads the three numbers that would have caught it:

  MemAvailable   from /proc/meminfo          RED below 6 GB (6 * 1024 * 1024 kB)
  IO PSI avg10   from /proc/pressure/io      RED above 15 (`some avg10`)
  memory PSI     from /proc/pressure/memory  reported, not a trip on its own

Exit status:
  0  every reading inside its limit (GREEN)
  2  a limit is crossed, or a trip-relevant reading is above its limit (RED)
  3  a reading cannot be made (UNKNOWN); an unreadable /proc file is never GREEN

Usage: host-load-tripwire.py [--proc DIR]   (DIR defaults to /proc; tests pass a fake tree)
"""
from __future__ import annotations

import argparse
import os
import sys

MIN_AVAILABLE_KB = 6 * 1024 * 1024
MAX_IO_AVG10 = 15.0

GREEN, RED, UNKNOWN = 0, 2, 3


def read_available_kb(proc: str) -> int | None:
    """MemAvailable in kB, or None when /meminfo has no such line."""
    try:
        with open(os.path.join(proc, "meminfo"), encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def read_some_avg10(proc: str, resource: str) -> float | None:
    """`some avg10` of /proc/pressure/<resource>, or None when it cannot be read."""
    try:
        with open(os.path.join(proc, "pressure", resource), encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("some "):
                    for field in line.split():
                        if field.startswith("avg10="):
                            return float(field.split("=", 1)[1])
    except (OSError, ValueError):
        return None
    return None


def verdict(proc: str) -> tuple[int, str]:
    available = read_available_kb(proc)
    io_avg10 = read_some_avg10(proc, "io")
    mem_avg10 = read_some_avg10(proc, "memory")
    if available is None or io_avg10 is None:
        missing = [name for name, value in (("MemAvailable", available), ("io pressure", io_avg10)) if value is None]
        return UNKNOWN, f"UNKNOWN unreadable: {', '.join(missing)}"
    reasons = []
    if available < MIN_AVAILABLE_KB:
        reasons.append(f"MemAvailable {available / 1048576:.1f} GB below 6 GB")
    if io_avg10 > MAX_IO_AVG10:
        reasons.append(f"IO PSI some avg10 {io_avg10:g} above {MAX_IO_AVG10:g}")
    mem_text = "memory PSI some avg10 unknown" if mem_avg10 is None else f"memory PSI some avg10 {mem_avg10:g}"
    summary = f"MemAvailable {available / 1048576:.1f} GB; IO PSI some avg10 {io_avg10:g}; {mem_text}"
    if reasons:
        return RED, f"RED {'; '.join(reasons)} ({summary})"
    return GREEN, f"GREEN {summary}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--proc", default="/proc")
    args = parser.parse_args(argv)
    code, line = verdict(args.proc)
    print(f"host-load-tripwire: {line}")
    return code


if __name__ == "__main__":
    sys.exit(main())

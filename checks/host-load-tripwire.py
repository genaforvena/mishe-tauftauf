#!/usr/bin/env python3
"""Detector: the host has room for one more large load (GPU model, local engine).

The 2026-12-10 Qwen4 trial tripped the host guard twice while memory PSI stayed near 0: the
trip signal was available memory and IO pressure (SSD streaming of experts), not memory stall.
The 2026-12-11 bounded retry reached memory PSI 10.05 with only 3.9 GB available, so this
check now treats the trial's PSI threshold as RED too. It reads all three host signals:

  MemAvailable   from /proc/meminfo          RED below 6 GB (6 * 1024 * 1024 kB)
  IO PSI avg10   from /proc/pressure/io      RED above 15 (`some avg10`)
  memory PSI avg10 from /proc/pressure/memory RED at or above 10; unreadable is UNKNOWN

Exit status:
  0  every reading inside its limit (GREEN)
  2  a limit is crossed, or a trip-relevant reading is above its limit (RED)
  3  a reading cannot be made (UNKNOWN); an unreadable /proc file is never GREEN

Usage: host-load-tripwire.py [--proc DIR]   (DIR defaults to /proc; tests pass a fake tree)
"""
import argparse
import os
import sys
import time

MIN_AVAILABLE_KB = 6 * 1024 * 1024
MAX_IO_AVG10 = 15.0
MAX_MEMORY_AVG10 = 10.0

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
    return judge(available, io_avg10, mem_avg10)


def judge(available: int | None, io_avg10: float | None, mem_avg10: float | None) -> tuple[int, str]:
    """The verdict for readings taken at one moment; `verdict` reads them from `proc`."""
    reasons = []
    if available is not None and available < MIN_AVAILABLE_KB:
        reasons.append(f"MemAvailable {available / 1048576:.1f} GB below 6 GB")
    if io_avg10 is not None and io_avg10 > MAX_IO_AVG10:
        reasons.append(f"IO PSI some avg10 {io_avg10:g} above {MAX_IO_AVG10:g}")
    if mem_avg10 is not None and mem_avg10 >= MAX_MEMORY_AVG10:
        reasons.append(f"memory PSI some avg10 {mem_avg10:g} at or above {MAX_MEMORY_AVG10:g}")
    missing = [
        name
        for name, value in (
            ("MemAvailable", available),
            ("io pressure", io_avg10),
            ("memory pressure", mem_avg10),
        )
        if value is None
    ]
    summary = "; ".join(
        item
        for item in (
            f"MemAvailable {available / 1048576:.1f} GB" if available is not None else None,
            f"IO PSI some avg10 {io_avg10:g}" if io_avg10 is not None else None,
            f"memory PSI some avg10 {mem_avg10:g}" if mem_avg10 is not None else None,
        )
        if item is not None
    )
    if reasons:
        evidence = f"{summary}; " if summary else ""
        unreadable = f"; unreadable: {', '.join(missing)}" if missing else ""
        return RED, f"RED {'; '.join(reasons)} ({evidence.rstrip('; ')}{unreadable})"
    if missing:
        return UNKNOWN, f"UNKNOWN unreadable: {', '.join(missing)} ({summary})"
    return GREEN, f"GREEN {summary}"


def process_io(proc: str) -> dict[int, tuple[int, int, str, str]]:
    """pid -> (read_bytes, write_bytes, command, start token), from ``proc`` (default /proc).

    ``read_bytes`` and ``write_bytes`` are block-layer I/O, so page-cache hits do not
    count and a process streaming a large file, or writing one out, shows up. The start
    token (field 22 of ``stat``) keeps a reused pid from being credited with its
    predecessor's I/O. Unreadable entries are skipped: another user's process is not
    an error.
    """
    out: dict[int, tuple[int, int, str, str]] = {}
    try:
        names = os.listdir(proc)
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        base = os.path.join(proc, name)
        try:
            with open(os.path.join(base, "io"), encoding="utf-8") as handle:
                counters = dict(line.split(":")[:2] for line in handle if line.strip())
            read_bytes, write_bytes = int(counters["read_bytes"]), int(counters["write_bytes"])
            with open(os.path.join(base, "stat"), encoding="utf-8") as handle:
                start = handle.read().rsplit(")", 1)[1].split()[19]
            with open(os.path.join(base, "cmdline"), "rb") as handle:
                command = handle.read().replace(b"\0", b" ").decode(errors="replace").strip()
        except (OSError, ValueError, IndexError, KeyError):
            continue
        out[int(name)] = (read_bytes, write_bytes, command[:60] or "?", start)
    return out


def io_deltas(before: dict, after: dict) -> list[tuple[int, int, int, str]]:
    """(read, write, pid, command) per process present in both samples with the same start token.

    A pid that vanished, appeared or was reused is not comparable, so it drops out:
    the number belongs to one process, never to its predecessor.
    """
    rows = []
    for pid, (read_bytes, write_bytes, command, start) in after.items():
        old = before.get(pid)
        if old is None or old[3] != start:
            continue
        read_delta, write_delta = read_bytes - old[0], write_bytes - old[1]
        if read_delta > 0 or write_delta > 0:
            rows.append((read_delta, write_delta, pid, command))
    return rows


def unit_totals(proc: str, rows: list[tuple[int, int, int, str]]) -> list[tuple[int, str]]:
    """(bytes, unit) summed per systemd unit, largest first; [] when no process names a unit.

    The unit comes from ``proc/<pid>/cgroup``: one service can fork several workers, and
    each process alone understates what the unit did. A process whose cgroup line cannot
    be read or names no unit counts under "?" rather than disappearing.
    """
    totals: dict[str, int] = {}
    for read_delta, write_delta, pid, _ in rows:
        try:
            with open(os.path.join(proc, str(pid), "cgroup"), encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            text = ""
        unit = "?"
        for line in text.splitlines():
            fields = line.strip().split(":", 2)
            path = fields[2] if len(fields) == 3 else ""
            for part in reversed(path.split("/")):
                if part.endswith((".service", ".scope", ".slice")):
                    unit = part
                    break
            if unit != "?":
                break
        totals[unit] = totals.get(unit, 0) + read_delta + write_delta
    return sorted(((total, unit) for unit, total in totals.items() if total > 0),
                  key=lambda row: (-row[0], row[1]))


def top_io(proc: str, before: dict, after: dict, sample_s: float) -> str:
    """``; top I/O ...`` for the largest block I/O between two samples, or "".

    Read and write bytes rank together: an IO-pressure trip is caused by either, and the
    2026-12-10 probe history named writers as often as readers (median top share 0.99).
    The line names the top process and, when another unit holds I/O, the top units by
    summed bytes: the process is one sample, the unit is what a person can stop or move.
    Empty when nothing moved or nothing is comparable: the caller keeps the plain PSI
    cause rather than inventing an owner.
    """
    rows = io_deltas(before, after)
    if not rows:
        return ""
    read_delta, write_delta, pid, command = max(
        rows, key=lambda row: (row[0] + row[1], row[0]))
    line = (f"; top I/O pid {pid} read {read_delta / 1048576:.0f} MB and wrote "
            f"{write_delta / 1048576:.0f} MB in {sample_s:g} s: {command}")
    units = [(total, unit) for total, unit in unit_totals(proc, rows) if total >= 1048576][:3]
    if len(units) > 1:
        line += "; units " + ", ".join(f"{unit} {total / 1048576:.0f} MB" for total, unit in units)
    return line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--proc", default="/proc")
    parser.add_argument("--sample", type=float, default=3.0,
                        help="seconds between the two I/O counters (0 disables attribution)")
    args = parser.parse_args(argv)
    available = read_available_kb(args.proc)
    mem_avg10 = read_some_avg10(args.proc, "memory")
    io_avg10 = read_some_avg10(args.proc, "io")
    attribution = ""
    code, line = judge(available, io_avg10, mem_avg10)
    if code == RED and args.sample > 0:
        # Sample first, then re-read the pressure: a reading taken before the window
        # describes a moment the named reader may not have been running (the 2026-12-10
        # host-load incident kept a RED 19.14 while the named pid had already exited).
        before = process_io(args.proc)
        if before:
            time.sleep(args.sample)
            after = process_io(args.proc)
            io_avg10 = read_some_avg10(args.proc, "io")
            code, line = judge(read_available_kb(args.proc), io_avg10, read_some_avg10(args.proc, "memory"))
            attribution = top_io(args.proc, before, after, args.sample)
    print(f"host-load-tripwire: {line}{attribution}")
    return code


if __name__ == "__main__":
    sys.exit(main())

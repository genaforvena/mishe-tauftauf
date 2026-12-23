"""Kernel memory readings for the memory-samples producer: /proc text in, numbers out.

A reading that is missing or malformed is None. Callers leave a gap; nothing here
fills, carries or zeroes a value.
"""
from __future__ import annotations

from pathlib import Path


def meminfo_kib(text: str, key: str) -> int | None:
    for line in text.splitlines():
        if line.startswith(key + ":"):
            fields = line.split()
            return int(fields[1]) if len(fields) >= 2 and fields[1].isdigit() else None
    return None


def psi_some_avg(text: str, window: str = "avg10") -> float | None:
    """The ``some`` line's ``window`` value (``avg10``/``avg60``/``avg300``) from PSI text.

    A missing or malformed window is None: callers leave a gap rather than
    read an unparsed value as calm pressure.
    """
    for line in text.splitlines():
        if line.startswith("some "):
            for part in line.split():
                if part.startswith(window + "="):
                    try:
                        return float(part[len(window) + 1:])
                    except ValueError:
                        return None
    return None


def psi_some_total(text: str) -> int | None:
    """The ``some`` line's cumulative stall microseconds from PSI text.

    Unlike ``avg10`` this is a monotonic counter, so a caller that reads it at
    two moments gets the exact stall time between them by subtraction. A missing
    or malformed value is None, never zero.
    """
    for line in text.splitlines():
        if line.startswith("some "):
            for part in line.split():
                if part.startswith("total="):
                    try:
                        return int(part[len("total="):])
                    except ValueError:
                        return None
    return None


def psi_some_avg10(text: str) -> float | None:
    return psi_some_avg(text, "avg10")


def charged_kib(text: str) -> int | None:
    """Charged memory in KiB: page cache (Cached) plus kernel slab (Slab), the 12.6 GiB split Ilya asked about."""
    cached = meminfo_kib(text, "Cached")
    slab = meminfo_kib(text, "Slab")
    if cached is None or slab is None:
        return None
    return cached + slab


def read_charged(proc: Path = Path("/proc")) -> int | None:
    try:
        return charged_kib((proc / "meminfo").read_text(encoding="utf-8"))
    except OSError:
        return None


def systemd_bytes(text: str, key: str) -> int | None:
    """One `systemctl show -p KEY` value in bytes; None for [not set], infinity or anything unparsable."""
    for line in text.splitlines():
        if line.startswith(key + "="):
            value = line[len(key) + 1:].strip()
            return int(value) if value.isdigit() else None
    return None


def read_scope_memory(unit: str) -> tuple[int | None, int | None]:
    """(MemoryCurrent, MemoryPeak) in bytes for a user unit; each None when it cannot be read.

    A failed systemctl call is a gap, never a zero: the caller writes no row for a None.
    """
    import subprocess

    try:
        out = subprocess.run(
            ["systemctl", "--user", "show", unit, "-p", "MemoryCurrent", "-p", "MemoryPeak"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None, None
    return systemd_bytes(out, "MemoryCurrent"), systemd_bytes(out, "MemoryPeak")


def read_memory(proc: Path = Path("/proc")) -> tuple[float | None, int | None]:
    """(memory PSI some avg10, AnonPages in KiB); each None when its file cannot be read."""
    try:
        psi = psi_some_avg10((proc / "pressure" / "memory").read_text(encoding="utf-8"))
    except OSError:
        psi = None
    try:
        anon = meminfo_kib((proc / "meminfo").read_text(encoding="utf-8"), "AnonPages")
    except OSError:
        anon = None
    return psi, anon


def _source_token(text: str) -> str:
    """A process name reduced to the sample store's source alphabet, never empty."""
    kept = "".join(c if (c.isascii() and (c.isalnum() or c in "._-")) else "_" for c in text)
    return kept or "unknown"


def top_process_rss(proc: Path = Path("/proc")) -> tuple[int, str] | None:
    """(RSS KiB, ``pid:<pid>:<name>``) of the largest-resident process; None when none could be read.

    This is how a memory pressure spike gets attributed: the samples store the host's PSI
    beside the one process holding the most memory, with the pid and name as the record's
    source. Kernel threads have no VmRSS and are skipped; an unreadable entry is a gap.
    """
    try:
        entries = list(proc.iterdir())
    except OSError:
        return None
    best: tuple[int, str] | None = None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            status = (entry / "status").read_text(encoding="utf-8")
        except OSError:
            continue
        rss = meminfo_kib(status, "VmRSS")
        if rss is None:
            continue
        if best is None or rss > best[0]:
            name = None
            for line in status.splitlines():
                if line.startswith("Name:"):
                    name = line.split(":", 1)[1].strip()
                    break
            best = (rss, f"pid:{entry.name}:{_source_token(name or 'unknown')}")
    return best

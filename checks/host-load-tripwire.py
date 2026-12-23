#!/usr/bin/env python3
"""Detector: the host has room for one more large load (GPU model, local engine).

The 2026-12-10 Qwen4 trial tripped the host guard twice while memory PSI stayed near 0: the
trip signal was available memory and IO pressure (SSD streaming of experts), not memory stall.
The 2026-12-11 bounded retry reached memory PSI 10.05 with only 3.9 GB available, so this
check now treats the trial's PSI threshold as RED too. It reads all three host signals:

  MemAvailable   from /proc/meminfo          RED below 12 GB (12 * 1024 * 1024 kB)
  IO PSI avg10   from /proc/pressure/io      RED above 15 (`some avg10`)
  memory PSI avg10 from /proc/pressure/memory RED at or above 10; unreadable is UNKNOWN

The 6 GB floor was the trial's stop line, not a load gate: the 2026-12-11 retry was at
3.9 GB *after* the model was ready, so 6 GB never separated a safe load from a tripped one.
Both guard trips happened at 8.6 GB available, and the trial's one clean load left 10.7 GB.
12 GB is the RTX 3060's VRAM: a model that fits in VRAM still places experts and context in
host RAM, so headroom below one card's worth cannot hold a load. Six hours retained on
2026-12-13 read p1 17.6 GB, median 21.6 GB, so an idle host stays well clear.

Exit status:
  0  every reading inside its limit (GREEN)
  2  a limit is crossed, or a trip-relevant reading is above its limit (RED)
  3  a reading cannot be made (UNKNOWN); an unreadable /proc file is never GREEN

Usage: host-load-tripwire.py [--proc DIR]   (DIR defaults to /proc; tests pass a fake tree)

With ``--samples PATH`` each run appends one compact line (at, MemAvailable kB, swap used kB,
anon kB, IO avg10, memory avg10, CPU avg10) so a later reader can judge a whole interval, not just the current
sample: the stored signal keeps only state changes, and a 30-minute below-threshold gate
cannot be reconstructed from those. CPU PSI is recorded, never judged: /proc/pressure/cpu
counts runnable-but-preempted tasks (`some`) while `full` stays near 0 on an oversubscribed
host, and the plant slice lives under a 4.5-CPU quota, so the host number is mostly other
plants' contention (2026-12-12: host some avg10 41% with full 0%, slice full avg300 32%).
The retained series is what a grounded threshold would be chosen from; until then adding
CPU to the verdict would trip this signal on neighbours' load, not on our own headroom.

Pressure-only trips (MemAvailable at or above the floor, only a PSI limit crossed) are
debounced: the verdict goes RED only after PRESSURE_RUNS_REQUIRED consecutive producer
runs read pressure-only RED. A single burst GREENs with a `burst (` note naming the
crossed limit; the retained sample still records the reading, so the 30-minute interval
gate judges it exactly as before. Measured on the retained series 2026-12-13 (159 rows,
6 h): 34 pressure-only samples in 21 runs, 13 of them singletons, MemAvailable never
below the floor; requiring two consecutive would have REDed 12 samples in 8 runs and
suppressed the 13 single-sample wakes (one was a peer wake's repo-wide grep, gone within
90 s). Headroom trips (MemAvailable below the floor) and UNKNOWN stay immediate: a host
actually short on memory cannot wait a tick, and unreadable evidence is never GREEN.
An unrecorded run is never debounced: when the samples file cannot be written, the
next run has no history and would read every sustained burst as its first, so a
pressure-only RED whose sample was not retained is reported RED at once.
A memory-only trip whose fresh cgroup read confirms this plant's own slice
quiet while a neighbour slice stalls reads GREEN `neighbour-memory-only`:
on 2026-12-14 host PSI ran 30-48 for fourteen minutes with 20+ GB available
while ``mishe-plants.slice`` read 0 and ``gk-wake@oracle`` stalled in
``gk.slice``, and both gates stayed RED on a stall our slice never felt.
The flip needs headroom intact, IO quiet, and our slice present and below
the limit in the same read; any gap leaves the host verdict unchanged, and
the retained row still records the raw host reading.
"""
import argparse
import fnmatch
import json
import os
import sys
import shlex
import time
from pathlib import Path

MIN_AVAILABLE_KB = 12 * 1024 * 1024
MAX_IO_AVG10 = 15.0
MAX_MEMORY_AVG10 = 10.0
SAMPLES_KEEP_S = 6 * 3600  # interval evidence: drop lines older than this on each append
PRESSURE_RUNS_REQUIRED = 2  # consecutive pressure-only RED readings before the verdict goes RED
PRIOR_RUN_MAX_GAP_S = 300  # retained rows further apart than this are not consecutive runs
OWN_SLICE_MARKER = "mishe.slice/mishe-plants.slice"  # this plant's slice path inside a cgroup root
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



def read_some(proc: str, resource: str) -> tuple[float, float] | None:
    """(`some avg10`, `some avg60`) of /proc/pressure/<resource>, or None when unreadable.

    avg10 is a 10 s half-life average, so it holds a trip for tens of seconds after the
    load stops and misses a 2 s spike entirely. avg60 moves far slower: avg60 well below
    avg10 means a burst that is already fading, avg60 at or above avg10 means pressure
    that is still rising or holding. Only avg10 decides the verdict.
    """
    values: dict[str, float] = {}
    try:
        with open(os.path.join(proc, "pressure", resource), encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("some "):
                    for field in line.split():
                        key, _, value = field.partition("=")
                        if key in ("avg10", "avg60"):
                            values[key] = float(value)
    except (OSError, ValueError):
        return None
    if "avg10" not in values:
        return None
    return values["avg10"], values.get("avg60", float("nan"))


def _psi(value: float | None, avg60: float, label: str) -> str | None:
    """`IO PSI some avg10 5.5 avg60 3.9`, or None when avg10 is unreadable."""
    if value is None:
        return None
    trend = "" if avg60 != avg60 else f" avg60 {avg60:g}"
    return f"{label} avg10 {value:g}{trend}"


def read_cpu(proc: str) -> tuple[float, float] | None:
    """(`some avg10`, `full avg10`) of /proc/pressure/cpu, or None when unreadable.

    Recorded in the retained samples only, never judged: `some` counts any runnable task
    waiting for a CPU, `full` only when every runnable task was stalled. On an
    oversubscribed host `some` is high while `full` stays near 0, so a threshold on
    `some` alone would fire on neighbours' load. Both are kept so a grounded threshold
    can be chosen from the series later.
    """
    values: dict[str, float] = {}
    try:
        with open(os.path.join(proc, "pressure", "cpu"), encoding="utf-8") as handle:
            for line in handle:
                parts = line.split()
                if parts and parts[0] in ("some", "full"):
                    for field in parts[1:]:
                        key, _, value = field.partition("=")
                        if key == "avg10":
                            values[parts[0]] = float(value)
    except (OSError, ValueError):
        return None
    if "some" not in values:
        return None
    return values["some"], values.get("full", float("nan"))


def verdict(proc: str) -> tuple[int, str]:
    available = read_available_kb(proc)
    io = read_some(proc, "io")
    mem = read_some(proc, "memory")
    return _judge(available, io, mem, proc=proc)



def judge(available: int | None, io_avg10: float | None, mem_avg10: float | None) -> tuple[int, str]:
    """The verdict for readings taken at one moment, avg10 only; `verdict` reads `proc`."""
    return _judge(available, None if io_avg10 is None else (io_avg10, float("nan")),
                  None if mem_avg10 is None else (mem_avg10, float("nan")))


def is_pressure_only(available, io, mem) -> bool:
    """A PSI limit crossed with MemAvailable at or above the floor: the burst shape.

    Headroom itself (``available`` below ``MIN_AVAILABLE_KB``) or an unreadable
    reading is not pressure-only and never waits for a second run.
    """
    if available is None or available < MIN_AVAILABLE_KB:
        return False
    io_hit = io is not None and io[0] > MAX_IO_AVG10
    mem_hit = mem is not None and mem[0] >= MAX_MEMORY_AVG10
    return io_hit or mem_hit

def prior_pressure_run(samples_path: str | None, now: float | None = None) -> int:
    """Consecutive pressure-only RED readings ending at the tail of the retained samples.

    Reads the samples file before this run appends its own row. A missing/unreadable
    file, a torn last line, or a row with an unreadable field ends the run at 0:
    missing evidence never confirms a burst, it just means no debounce credit.
    A tail row dated more than PRIOR_RUN_MAX_GAP_S before this run, or two tail rows
    further apart than that, is not a consecutive run either: after a producer
    outage the first fresh reading starts a new run instead of inheriting the
    stale tail as its prior run.
    """
    if not samples_path:
        return 0
    try:
        lines = Path(samples_path).read_text().splitlines()
    except OSError:
        return 0
    if now is None:
        now = time.time()
    run = 0
    newer_at = now
    for line in reversed(lines[-PRESSURE_RUNS_REQUIRED:]):
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            break
        at = row.get("at")
        if not isinstance(at, (int, float)) or newer_at - at > PRIOR_RUN_MAX_GAP_S:
            break
        available = row.get("available_kb")
        io_avg10 = row.get("io_avg10")
        mem_avg10 = row.get("mem_avg10")
        if available is None or io_avg10 is None or mem_avg10 is None:
            break
        # A row the neighbour proof excused was judged GREEN, not a
        # pressure-only RED; counting it confirmed a later single burst
        # (2026-12-21: host-load-headroom RED at 01:14:38 and 01:36:56,
        # each a lone IO sample after sustained neighbour-memory-only rows).
        if row.get("neighbour_only"):
            break
        if is_pressure_only(available, (io_avg10, float("nan")), (mem_avg10, float("nan"))):
            run += 1
            newer_at = at
        else:
            break
    return run


def _peak(*readings) -> tuple:
    """Per field, the most pressured of several (available, io, mem) readings.

    MemAvailable keeps its lowest value and each PSI pair its highest avg10, with
    that pair's own avg60 beside it. An unreadable field never wins, so a missing
    reading is not turned into a quiet zero.
    """
    def worst(values, key):
        seen = [value for value in values if value is not None]
        return key(seen) if seen else None
    available = worst([reading[0] for reading in readings], min)
    io = worst([reading[1] for reading in readings], lambda pairs: max(pairs, key=lambda p: p[0]))
    mem = worst([reading[2] for reading in readings], lambda pairs: max(pairs, key=lambda p: p[0]))
    return available, io, mem




def _judge(available: int | None, io: tuple[float, float] | None,
           mem: tuple[float, float] | None, *, proc: str | None = None) -> tuple[int, str]:
    """The verdict for (avg10, avg60) pressure readings; only avg10 decides a limit.

    avg10 is the number the person needs, but it is a 10 s half-life average: it holds a
    trip for tens of seconds after the load stops and misses a 2 s spike. avg60 is printed
    beside it so a reader can tell a fading burst (avg60 far below avg10) from pressure
    still holding or rising (avg60 near or above avg10). It never changes the verdict.
    """
    io_avg10, io_avg60 = io if io is not None else (None, float("nan"))
    mem_avg10, mem_avg60 = mem if mem is not None else (None, float("nan"))
    reasons = []
    if available is not None and available < MIN_AVAILABLE_KB:
        # A dip is not always a running load: on 2026-12-14 02:53Z MemAvailable fell
        # 13 GB in one sample (6.8 GB) with memory PSI 3.4 and recovered to 24 GB in
        # five minutes, and the row named only 0.5 GB of I/O holders. Anonymous memory
        # and swap used are recorded in the sample row for exactly this read, so the
        # verdict carries them when it can read them: a dip while anon falls is
        # reclaim/writeback; a dip while anon rises is memory actually held.
        held = read_swap(proc) if proc else None
        shape = ""
        if held is not None:
            total, free, anon = held
            shape = (f"; anon {anon / 1048576:.1f} GB, swap used "
                     f"{(total - free) / 1048576:.1f} GB")
        reasons.append(f"MemAvailable {available / 1048576:.1f} GB below "
                       f"{MIN_AVAILABLE_KB // 1048576} GB{shape}")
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
            _psi(io_avg10, io_avg60, "IO PSI some"),
            _psi(mem_avg10, mem_avg60, "memory PSI some"),
        )
        if item is not None
    )
    if reasons:
        evidence = f"{summary}; " if summary else ""
        unreadable = f"; unreadable: {', '.join(missing)}" if missing else ""
        # A PSI trip with ample MemAvailable is a reclaim/IO burst (fan-out over a
        # cgroup MemoryHigh, measured 2026-12-12: RED samples min 17.1 GB free),
        # not host exhaustion. Say so in the verdict: the reader must not have to
        # open the retained samples to tell the two apart. Unreadable headroom
        # gets no label — UNKNOWN stays UNKNOWN.
        label = ("pressure-only (headroom intact): "
                 if available is not None and available >= MIN_AVAILABLE_KB else "")
        return RED, f"RED {label}{'; '.join(reasons)} ({evidence.rstrip('; ')}{unreadable})"
    if missing:
        details = f" ({summary})" if summary else ""
        return UNKNOWN, f"UNKNOWN unreadable: {', '.join(missing)}{details}"
    return GREEN, f"GREEN {summary}"


def debounced(code, line, available, io, mem, prior_run: int, recorded: bool = True):
    """Soften a first pressure-only RED to GREEN; sustained pressure stays RED.

    Only a complete pressure-only reading (every field readable) can be softened:
    headroom RED and UNKNOWN verdicts pass through unchanged. The retained sample
    still records the raw reading, so the interval gate is unaffected.
    ``recorded`` false means this run's sample could not be retained: with no history
    to debounce against, every later run would look like a first burst and stay GREEN,
    so an unrecorded pressure-only RED is reported as RED.
    """
    if (code == RED and recorded and prior_run < PRESSURE_RUNS_REQUIRED - 1
            and io is not None and mem is not None
            and is_pressure_only(available, io, mem)):
        detail = line[len("RED "):] if line.startswith("RED ") else line
        return GREEN, (f"GREEN burst (pressure-only, {prior_run + 1}/"
                       f"{PRESSURE_RUNS_REQUIRED} runs): {detail}")
    return code, line


def process_io(proc: str) -> dict[int, tuple[int, int, str, str]]:
    """pid -> (read_bytes, write_bytes, command, start token), from ``proc`` (default /proc).

    ``read_bytes`` and ``write_bytes`` are block-layer I/O, so page-cache hits do not
    count and a process streaming a large file, or writing one out, shows up. The start
    token (field 22 of ``stat``) keeps a reused pid from being credited with its
    predecessor's I/O. Unreadable entries are skipped: another user's process is not
    an error. The command is kept whole: ``scan_target`` resolves its path, and a
    target cut at a display width would be misread (a long site-home path became
    ``/var/tmp/mishe-pyt`` and lost its ``[site-home scan]`` tag).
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
        out[int(name)] = (read_bytes, write_bytes, command or "?", start)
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


SCAN_PROGRAMS = frozenset({"grep", "rg", "ag", "ack", "ripgrep"})


def _recursive_default(tokens: list[str], prog: int) -> bool:
    """Whether this search walks the current directory when no path token is given.

    ``rg``, ``ag``, ``ack`` recurse by default; ``grep`` only does so with
    ``-r``/``-R`` or ``--recursive`` (a bare ``grep`` filters stdin instead).
    """
    if os.path.basename(tokens[prog]) != "grep":
        return True
    for tok in tokens[prog + 1:]:
        if tok == "--":
            break
        if tok == "--recursive" or tok == "--directories=recurse":
            return True
        if tok.startswith("-") and not tok.startswith("--") and ("r" in tok[1:] or "R" in tok[1:]):
            return True
    return False


def scan_target(command: str) -> str | None:
    """The searched path(s) of a grep/rg invocation in ``command``, or None.

    A recursive search with no path token (``grep -rn foo``, ``rg foo``) walks
    the process's current directory, so it names ``.`` and ``scan_is_site_home``
    resolves the scanner's cwd. On 2026-12-20 a bare recursive grep from the
    checkout root walks the planted site home with no path in its command, and
    returning None would omit it from scan attribution entirely. A non-recursive
    ``grep foo`` reads stdin and still returns None; any invocation that is not
    a grep/rg-style scan returns None. Flag arguments (``-e pat``) are not parsed:
    the heuristic is positional-only, enough to name the direction of a scan,
    never a verdict.
    """
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    prog = next((i for i, tok in enumerate(tokens)
                 if os.path.basename(tok) in SCAN_PROGRAMS), None)
    if prog is None:
        return None
    rest = tokens[prog + 1:]
    if "--" in rest:
        after = rest[rest.index("--") + 1:]
        if after:
            return " ".join(after)
        return "." if _recursive_default(tokens, prog) else None
    positional = [tok for tok in rest if not tok.startswith("-")]
    if len(positional) >= 2:
        return " ".join(positional[1:])
    return "." if _recursive_default(tokens, prog) else None


SCAN_MEASURE_S = 1.0


def scan_breadth(proc: str, pid: int, target: str) -> str | None:
    """``N files M MiB`` under the first searched path, or None when nothing is there to measure.

    A unit name plus a path still does not say the size of the work: on 2026-12-13
    a pub wake's ``grep -rn --include=... -e PATTERN -- .`` read 1.2 GB from a
    16 GiB site home, and the retained row could not be told apart from a
    one-megabyte scan. The measure is bounded (SCAN_MEASURE_S) and marked
    ``so far`` when it stops at that bound, so a truncated reading never passes
    for the whole tree. A relative target resolves against the scanner's cwd, as
    in ``scan_is_site_home``; an unreadable cwd or a non-directory target is None.
    """
    first = target.split(" ")[0]
    if os.path.isabs(first):
        path = first
    else:
        try:
            path = os.path.join(os.readlink(os.path.join(proc, str(pid), "cwd")), first)
        except OSError:
            return None
    path = os.path.normpath(path)
    if not os.path.isdir(path):
        return None
    deadline = time.monotonic() + SCAN_MEASURE_S
    files = 0
    size = 0
    for root, _, names in os.walk(path):
        for name in names:
            try:
                size += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
            files += 1
        if time.monotonic() > deadline:
            return f"{files} files {size / 2**20:.1f} MiB so far"
    return f"{files} files {size / 2**20:.1f} MiB"


def site_home() -> str | None:
    """The absolute site home named by the environment, or None.

    The search rule (``docs/mesh.md``: "Do not search this directory
    recursively") applies to a site home under any name, so nothing here
    hardcodes one: the environment says where the current site is.
    """
    for name in ("MISHE_SEED_HOME", "MISHE_TAUFTAUF_HOME"):
        value = os.environ.get(name)
        if value:
            return os.path.normpath(os.path.abspath(value))
    return None


def scan_excludes_site_home(command: str, home: str) -> bool:
    """Whether ``command`` excludes the site home's directory name from its walk.

    A scan of a parent directory (the checkout root holds the site home) reads the
    site home unless grep's ``--exclude-dir`` or rg's ``-g``/``--glob`` excludes it.
    grep's exclude-dir patterns always exclude; an rg glob excludes only when it
    starts with ``!`` (a positive ``-g`` is an include filter and still walks the
    site home). Patterns are matched against the site home's basename, the way
    grep matches exclude-dir patterns.
    """
    name = os.path.basename(home)
    if not name or not command:
        return False
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    for i, tok in enumerate(tokens):
        patterns = []
        if tok == "--exclude-dir" and i + 1 < len(tokens):
            patterns = [(tokens[i + 1], False)]
        elif tok.startswith("--exclude-dir="):
            patterns = [(tok.split("=", 1)[1], False)]
        elif tok in ("-g", "--glob") and i + 1 < len(tokens):
            patterns = [(tokens[i + 1], True)]
        elif tok.startswith("--glob="):
            patterns = [(tok.split("=", 1)[1], True)]
        for pattern, is_glob in patterns:
            if is_glob:
                if not pattern.startswith("!"):
                    continue
                pattern = pattern[1:]
            if fnmatch.fnmatch(name, pattern.strip("/")):
                return True
    return False


def scan_is_site_home(proc: str, pid: int, target: str, command: str = "") -> bool:
    """Whether ``pid``'s scan of ``target`` reads inside the site home.

    A relative target is resolved against the scanning process's own cwd
    (``proc/<pid>/cwd``), not this process's: the tripwire runs from the site's
    bin while the scan runs from wherever its unit started. An unreadable cwd
    or an unknown site home is False - the tag states what was established,
    never a guess.

    A scan of a directory that *contains* the site home (the checkout root is a
    parent of the planted ``.mishe-tauftauf``) walks the site home unless its
    command excludes the site home's basename. On 2026-12-20 13:06Z an
    ``rtk grep -rn ... .`` from the checkout root read 35 GB (proc io
    read_bytes) through the site home and the retained row called it only
    ``[grep-scan: .]``; so an ancestor target counts as a site-home scan unless
    an exclude pattern names the site-home directory.
    """
    home = site_home()
    if home is None:
        return False
    if os.path.isabs(target):
        path = target
    else:
        try:
            cwd = os.readlink(os.path.join(proc, str(pid), "cwd"))
        except OSError:
            return False
        path = os.path.join(cwd, target)
    path = os.path.normpath(path)
    if path == home or path.startswith(home + os.sep):
        return True
    prefix = path if path.endswith(os.sep) else path + os.sep
    if home.startswith(prefix) and os.path.isdir(path):
        return not scan_excludes_site_home(command, home)
    return False


def _unit_totals_detailed(proc: str, rows: list[tuple[int, int, int, str]]) -> list[tuple[int, str, int, str | None, int | None, str]]:
    """(bytes, unit, scan_bytes, scan_target, scan_pid, scan_command) per unit, largest first.

    ``scan_bytes`` sums only rows whose command is a grep/rg-style scan,
    ``scan_target`` is the path that scan named and ``scan_pid`` the process
    that named it (its cwd resolves a relative target). ``scan_command`` is
    that process's command line, so site-home detection can see an exclusion
    flag. An ordinary unit member (the wake's own python/omp) never contributes
    to any of them.
    """
    totals: dict[str, list] = {}
    for read_delta, write_delta, pid, command in rows:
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
        entry = totals.setdefault(unit, [0, 0, None, None, ""])
        moved = read_delta + write_delta
        entry[0] += moved
        target = scan_target(command)
        if target is not None:
            entry[1] += moved
            if entry[2] is None:
                entry[2], entry[3], entry[4] = target, pid, command
    return sorted(((total, unit, scan, target, pid, command)
                   for unit, (total, scan, target, pid, command) in totals.items() if total > 0),
                  key=lambda row: (-row[0], row[1]))


def io_holders(proc: str, before: dict, after: dict, limit: int = 3) -> str:
    """``io unit MB [grep-scan: path], ...`` for the top units, or "".

    The retained sample row is the only place a spike can be explained after the
    fact (the journal line is rotated away), and the unit, not the pid, is what a
    person can stop or move. Ranked by read plus write bytes like ``top_io``;
    prefixed ``io`` so a reader never confuses it with the memory holders. A unit
    below 1 MB is left out: a quiet service flushing a log line is not a holder.
    When the unit's own grep/rg children moved at least 1 MB scanning a named
    path, the entry is tagged ``[grep-scan: path]`` (2026-12-12 steward wake:
    four concurrent site-home greps faulted tens of GB into page cache, and the
    unit name alone could not tell that scan from ordinary wake I/O). A scan
    inside the site home reads ``[site-home scan: path]`` instead: that is the
    one the search rule forbids, and the path alone did not say it (2026-12-13,
    a 36 GB site home scanned through rtk; 2026-12-20 a checkout-root scan of
    the planted site home read 35 GB and only read ``[grep-scan: .]``, so a
    parent-directory scan is named a site-home scan unless it excludes the
    site home's directory). The tag ends with the bounded
    breadth of the searched tree (``N files M MiB``, ``so far`` when the measure
    hit its bound) so a few-megabyte scan and a whole-site-home scan read apart.
    """

    parts = []
    units = [(total, unit, scan, target, pid, command)
             for total, unit, scan, target, pid, command in _unit_totals_detailed(proc, io_deltas(before, after))
             if total >= 1048576][:limit]
    for total, unit, scan, target, pid, command in units:
        label = f"{unit} {total / 1048576:.0f} MB"
        if scan >= 1048576 and target:
            kind = ("site-home scan" if scan_is_site_home(proc, pid, target, command)
                    else "grep-scan")
            breadth = scan_breadth(proc, pid, target)
            label += f" [{kind}: {target}" + (f", {breadth}]" if breadth else "]")
        parts.append(label)
    return "io " + ", ".join(parts) if parts else ""


def top_memory(proc: str, limit: int = 3) -> list[tuple[int, int, str]]:
    """(rss_kb, pid, unit) for the largest resident-memory holders, largest first.

    Only called when memory pressure is already elevated, so the scan happens on the
    rare spike sample, never on every run. RSS comes from ``statm`` and the unit from
    ``cgroup`` (the same reading the I/O attribution uses): the unit is what a person
    can stop or move, the pid is one process inside it. An unreadable entry is skipped;
    another user's process is not an error.
    """
    out: list[tuple[int, int, str]] = []
    try:
        names = os.listdir(proc)
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        base = os.path.join(proc, name)
        try:
            with open(os.path.join(base, "statm"), encoding="utf-8") as handle:
                rss_kb = int(handle.read().split()[1]) * (os.sysconf("SC_PAGE_SIZE") // 1024)
        except (OSError, ValueError, IndexError):
            continue
        try:
            with open(os.path.join(base, "cgroup"), encoding="utf-8") as handle:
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
        out.append((rss_kb, int(name), unit))
    return sorted(out, key=lambda row: (-row[0], row[1]))[:limit]


def unit_memory(proc: str, cgroup_root: str, limit: int = 3) -> list[tuple[int, str, int, int | None]]:
    """(charged_bytes, unit, pids, anon_bytes) for the units holding the most memory, largest first.

    ``top_memory`` ranks processes by RSS, which double-counts: a wake unit is an
    engine parent plus workers sharing mapped pages, so one unit appeared as two
    1 GB rows and a person could not tell which unit was near its limit. The
    figure that counts against ``MemoryHigh`` is the cgroup's ``memory.current``,
    and the unit name is read from the processes' ``cgroup`` files. Retained
    2026-12-13 12:44Z: mishe-wake@discover.service held 1.6 GB against a 1.5 GB
    ``MemoryHigh`` with memory PSI 62 while its RSS rows read 1030 and 454 MB.
    A unit whose cgroup cannot be read keeps the summed RSS as its charge; the
    tuple does not distinguish the two sources, so a reader compares the figure
    with the unit's own limit. Processes outside ``cgroup_root`` are not found
    and keep the fallback. Unreadable entries are skipped, never raised.

    ``anon_bytes`` is the cgroup's ``memory.stat`` anon charge beside
    ``memory.current`` when readable, else None. The rest of the charge is page
    cache the cgroup holds for its files, which the process need not have
    resident: on 2026-12-14 a tmux scope read "1863 MB (1 pid)" on every
    elevated sample while its sole pid held 9.6 MB RSS and the scope's stat
    read anon 2 MB against file 1941 MB, so the row read as a 1.9 GB resident
    leak (and stays top-ranked for days, since cache charged to a long-lived
    scope never moves). The charge ranking is unchanged — cache counts against
    ``MemoryHigh`` — but the row must say how much of it is anon.
    """
    rss_and_unit = top_memory(proc, limit=1 << 30)
    summed: dict[str, int] = {}
    pids: dict[str, int] = {}
    for rss_kb, _, unit in rss_and_unit:
        summed[unit] = summed.get(unit, 0) + rss_kb * 1024
        pids[unit] = pids.get(unit, 0) + 1
    out: list[tuple[int, str, int, int | None]] = []
    for unit, fallback in summed.items():
        charged = fallback
        anon: int | None = None
        if unit != "?":
            for dirpath, dirnames, _ in os.walk(cgroup_root):
                if os.path.basename(dirpath) != unit:
                    continue
                try:
                    with open(os.path.join(dirpath, "memory.current"), encoding="utf-8") as handle:
                        charged = int(handle.read().strip())
                except (OSError, ValueError):
                    pass
                try:
                    with open(os.path.join(dirpath, "memory.stat"), encoding="utf-8") as handle:
                        for stat_line in handle:
                            fields = stat_line.split()
                            if len(fields) == 2 and fields[0] == "anon":
                                anon = int(fields[1])
                                break
                except (OSError, ValueError):
                    anon = None
                dirnames[:] = []
                break
        out.append((charged, unit, pids[unit], anon))
    return sorted(out, key=lambda row: (-row[0], row[1]))[:limit]


def cgroup_pressure(cgroup_root: str, limit: int = 6) -> list[tuple[float, str]]:
    """(`memory.pressure` some avg10, cgroup path) for the slices under ``cgroup_root``.

    The host aggregate says a stall happened, not who caused it: on 2026-12-12 the host
    read memory PSI 30-90 while ``mishe-plants.slice`` read 0.00 and ``gk-plants.slice``
    (another plant, capped at 3G) read 50, so a neighbour's reclaim under its own
    ``MemoryHigh`` was the stall. Reading each slice's own ``memory.pressure`` names the
    holder in the same numbers the verdict uses, for the reader who must decide whether
    our load or a neighbour's is the cause. Only directories ending in ``.slice`` are
    read: a service cgroup inherits the stall into its slices, so reading it would list
    one stall at every level. The walk descends through non-slice directories
    (``user@1000.service``) because the plant slices live below them. A slice with no
    stall ranks last and is cut by ``limit``: absent means quiet, not unreadable. A
    cgroup whose file cannot be read is left out, and the caller keeps what it got.
    """
    out: list[tuple[float, str]] = []
    for dirpath, _, _ in os.walk(cgroup_root):
        if dirpath == cgroup_root or not dirpath.endswith(".slice"):
            continue
        try:
            with open(os.path.join(dirpath, "memory.pressure"), encoding="utf-8") as handle:
                first = handle.readline()
            fields = dict(part.split("=", 1) for part in first.split() if "=" in part)
            value = float(fields["avg10"])
        except (OSError, ValueError, KeyError):
            continue
        out.append((value, os.path.relpath(dirpath, cgroup_root)))
    return sorted(out, key=lambda row: (-row[0], row[1]))[:limit]


def cgroup_io_pressure(cgroup_root: str, limit: int = 6) -> list[tuple[float, str]]:
    """(`io.pressure` some avg10, cgroup path) for the slices under ``cgroup_root``, hottest first.

    The memory twin only runs on a memory trip, so an IO-PSI RED carried no
    per-cgroup split at all: on 2026-12-14 19:15Z the host read IO PSI 32 while
    every retained sample with 19+ GB free named only wake units, and nothing
    said whether our own slice or a neighbour's held the stall. Same walk and
    ranking as ``cgroup_pressure``; absent means quiet, not unreadable.
    """
    out: list[tuple[float, str]] = []
    for dirpath, _, _ in os.walk(cgroup_root):
        if dirpath == cgroup_root or not dirpath.endswith(".slice"):
            continue
        try:
            with open(os.path.join(dirpath, "io.pressure"), encoding="utf-8") as handle:
                first = handle.readline()
            fields = dict(part.split("=", 1) for part in first.split() if "=" in part)
            value = float(fields["avg10"])
        except (OSError, ValueError, KeyError):
            continue
        out.append((value, os.path.relpath(dirpath, cgroup_root)))
    return sorted(out, key=lambda row: (-row[0], row[1]))[:limit]

def cgroup_unit_pressure(cgroup_root: str, limit: int = 3) -> list[tuple[float, str]]:
    """(`memory.pressure` some avg10, leaf unit) for leaf service/scope cgroups at the limit.

    Slice PSI alone could not name the holder on 2026-12-14: host memory PSI ran
    42-57 for twelve minutes while every verdict named only the parent
    ``mishe-plants.slice``; the per-unit sampler showed ``mishe-wake@discover``
    carrying PSI 23-85 inside it. Only leaf ``.service``/``.scope`` cgroups at or
    above ``MAX_MEMORY_AVG10`` are returned, largest first: a quiet unit names
    nothing, and a non-leaf unit inherits its children's stall. Unreadable
    entries are skipped, never raised.
    """
    out: list[tuple[float, str]] = []
    for dirpath, dirnames, _ in os.walk(cgroup_root):
        if dirpath == cgroup_root or dirnames:
            continue
        leaf = os.path.basename(dirpath)
        if not leaf.endswith((".service", ".scope")):
            continue
        try:
            with open(os.path.join(dirpath, "memory.pressure"), encoding="utf-8") as handle:
                first = handle.readline()
            fields = dict(part.split("=", 1) for part in first.split() if "=" in part)
            value = float(fields["avg10"])
        except (OSError, ValueError, KeyError):
            continue
        if value >= MAX_MEMORY_AVG10:
            out.append((value, leaf))
    return sorted(out, key=lambda row: (-row[0], row[1]))[:limit]

def stalling_slice(cgroup_root: str | None) -> str:
    """``; slice <name> memPSI <value>`` for the top stalling slice, or "".

    The host aggregate names no owner: on 2026-12-14 the verdict read
    ``memory PSI some avg10 78.69`` while the retained row showed
    ``gk.slice`` at 78.63 and ``mishe-plants.slice`` at 0, but the printed
    line carried none of it, so the signal looked like our own exhaustion.
    Parent and child slices inherit one stall, so the deepest slice whose
    reading carries the top value (within
    tolerance) names the owner, e.g. ``gk.slice/gk-plants.slice`` reads
    ``gk-plants.slice``. Only a slice at the trip threshold is named; a
    quiet top slice says nothing the host number does not.
    """
    if not cgroup_root:
        return ""
    rows = cgroup_pressure(cgroup_root, limit=64)
    hot = [row for row in rows if row[0] >= MAX_MEMORY_AVG10]
    if not hot:
        return ""
    top_value = hot[0][0]
    near = [row for row in hot if row[0] >= top_value - 0.5]
    # Deepest among near-top paths; ties keep the highest reading.
    value, path = max(near, key=lambda row: (row[1].count("/"), row[0]))
    leaf = path.rsplit("/", 1)[-1]
    return f"; slice {leaf} memPSI {value:g}"

def _hot_leaf(rows: list[tuple[float, str]], own_marker: str, limit: float,
              strict: bool = False) -> str | None:
    """Deepest leaf of the hottest non-own cgroup at or over ``limit``, or None.

    A cgroup's pressure is inherited from its descendants, so listing a parent
    beside its child shows one stall many times. Only the rows at the top value
    (within 0.5) count, and the deepest of those is the holder a reader can act
    on. None means no proof: our own cgroup missing, or hot at the limit.
    ``strict`` matches a host reading judged with ``>`` (IO): exactly at the
    limit is then not hot, for our own slice and for the neighbour alike.
    """
    def at(value: float) -> bool:
        return value > limit if strict else value >= limit

    own = [value for value, path in rows if own_marker in path]
    if not own or at(max(own)):
        return None
    hot = [row for row in rows if at(row[0]) and own_marker not in row[1]]
    if not hot:
        return None
    top = hot[0][0]
    near = [row for row in hot if row[0] >= top - 0.5]
    _, path = max(near, key=lambda row: (row[1].count("/"), row[0]))
    return path.rsplit("/", 1)[-1]


def neighbour_only_memory(cgroup_root: str | None) -> str | None:
    """Leaf name of the stalling neighbour slice, or None when the verdict cannot flip.

    A host memory-PSI trip is a neighbour cgroup's reclaim under its own
    ``MemoryHigh`` more often than our exhaustion: on 2026-12-14 host PSI ran
    30-48 for fourteen minutes with 20+ GB available while
    ``mishe-plants.slice`` read 0.00 and ``gk-wake@oracle`` stalled at 53-57
    inside ``gk.slice/gk-plants.slice``, and both load gates stayed RED on a
    stall our slice never felt. The flip needs every part in one fresh read:
    a slice at or over ``MAX_MEMORY_AVG10`` outside our own slice, and our
    own slice present and below the limit. No cgroup root, an unreadable
    tree, no hot neighbour, or our slice hot or missing returns None and the
    host verdict stands unchanged: missing attribution never invents room.
    """
    if not cgroup_root:
        return None
    return _hot_leaf(cgroup_pressure(cgroup_root, limit=64), OWN_SLICE_MARKER,
                     MAX_MEMORY_AVG10)


def neighbour_only_io(cgroup_root: str | None) -> str | None:
    """Leaf name of the stalling neighbour slice for IO pressure, or None.

    The same proof as ``neighbour_only_memory`` on each slice's own
    ``io.pressure``: our slice present and at or below ``MAX_IO_AVG10`` while a
    slice outside it stalls above. IO uses a strict comparison, as the host
    reading does (15 exactly is not above the limit).
    """
    if not cgroup_root:
        return None
    return _hot_leaf(cgroup_io_pressure(cgroup_root, limit=64), OWN_SLICE_MARKER,
                     MAX_IO_AVG10, strict=True)


def neighbour_flip(code, line, available, io, mem, memory_holders: bool,
                   cgroup_root: str | None):
    """Excuse a pressure-only RED proven to be a neighbour's stall, or pass it through.

    Returns (code, line, excused). ``excused`` is True only when this reading's
    verdict flipped to GREEN naming a neighbour; the caller records it on the
    sample row so the debounce streak does not count a GREEN reading as a
    pressure-only RED (2026-12-21: lone IO bursts at 01:14:38 and 01:36:56 went
    RED because the neighbour-memory-only rows before them confirmed the run).
    """
    if code != RED:
        return code, line, False
    if (memory_holders and available is not None and available >= MIN_AVAILABLE_KB
            and io is not None and io[0] <= MAX_IO_AVG10):
        # Memory-only pressure, headroom intact, IO quiet, and this slice
        # confirmed quiet in the same fresh cgroup read: the stall is a
        # neighbour's reclaim, not our headroom. The retained sample above
        # still records the raw host reading for the interval gate.
        neighbour = neighbour_only_memory(cgroup_root)
        if neighbour is not None:
            detail = line[len("RED "):] if line.startswith("RED ") else line
            return GREEN, (f"GREEN neighbour-memory-only ({neighbour}): {detail}"), True
    # The IO twin: an IO-only trip with headroom intact, our slice quiet and a
    # neighbour above the limit in the same fresh read. On 2026-12-14 19:15Z the
    # host read IO PSI 32 while every retained sample had 19+ GB free and the
    # holders were our own wake I/O and gk's renders; only the per-slice reading
    # can say whose the stall was, and without proof the RED stands.
    if (io is not None and io[0] > MAX_IO_AVG10
            and (mem is None or mem[0] < MAX_MEMORY_AVG10)
            and available is not None and available >= MIN_AVAILABLE_KB):
        neighbour_io = neighbour_only_io(cgroup_root)
        if neighbour_io is not None:
            detail = line[len("RED "):] if line.startswith("RED ") else line
            return GREEN, (f"GREEN neighbour-io-only ({neighbour_io}): {detail}"), True
    return code, line, False


def cgroup_charges(cgroup_root: str, floor: int = 0,
                   limit: int = 3) -> list[tuple[int, str]]:
    """(memory.current, leaf unit) for the charged leaf cgroups above ``floor``, largest first.

    ``unit_memory`` starts from processes, so it cannot see a unit whose charge
    belongs to a cgroup with no process above the RSS cut: on 2026-12-13 19:39Z
    ``moving-pin-delivery-193645.service`` was charged 1.87 GB while
    ``gk-wake@porter.service`` held 1.6 GB resident in a neighbour's slice, so
    the neighbour's slice was the only named holder of a stall it did not
    cause. A ``memory.current`` is the sum of its children, so only leaf cgroups
    are returned: listing ``user@1000.service`` beside the units under it would
    repeat one charge at every level. This answers "who is charged", not "who is
    stalling": an unreadable entry is skipped rather than raised.
    """
    out: list[tuple[int, str]] = []
    for dirpath, dirnames, _ in os.walk(cgroup_root):
        if dirnames:
            continue
        try:
            with open(os.path.join(dirpath, "memory.current"), encoding="utf-8") as handle:
                charged = int(handle.read().strip())
        except (OSError, ValueError):
            continue
        if charged > floor:
            out.append((charged, os.path.basename(dirpath)))
    return sorted(out, key=lambda row: (-row[0], row[1]))[:limit]


def read_swap(proc: str) -> tuple[int, int, int] | None:
    """(SwapTotal, SwapFree, AnonPages) in kB, or None when /meminfo lacks one of them.

    MemAvailable says what new work can take; it does not say which memory went
    away. On 2026-12-13 two readings dropped to 8 GB available and recovered within
    90 s. The retained rows could not tell them apart after the fact, yet the
    memory-samples store says the two dips had different shapes: at 19:58Z anon was
    17.8 GiB with a 15.6 GiB `magnitude-infer` process resident, while at 20:35Z anon
    was 6.7 GiB and charged (Cached+Slab) memory 20.1 GiB, falling to 12.6 GiB by
    20:38Z. Swap and anon are stored beside MemAvailable so the next dip reads as
    anon pressure or reclaim/writeback without opening another store.
    """
    values: dict[str, int] = {}
    try:
        with open(os.path.join(proc, "meminfo"), encoding="utf-8") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                if name in ("SwapTotal", "SwapFree", "AnonPages") and rest.split():
                    values[name] = int(rest.split()[0])
    except (OSError, ValueError, IndexError):
        return None
    if len(values) != 3:
        return None
    return values["SwapTotal"], values["SwapFree"], values["AnonPages"]



def _append_sample(path: str, available: int | None, io, mem, holders: str = "",
                   cpu: tuple[float, float] | None = None,
                   swap: tuple[int, int, int] | None = None,
                   neighbour_only: bool = False) -> bool:
    """Append one interval line and rewrite the file without lines older than SAMPLES_KEEP_S.

    ``holders`` is recorded only on an elevated reading: the top resident-memory units
    when memory PSI is at the trip threshold and/or the top block-I/O units when I/O is
    above its limit, joined by ``"; "`` when both trip. ``swap`` is the (total, free,
    anon) triple from /proc/meminfo, stored as ``swap_used_kb`` and ``anon_kb`` so a
    dip can be read as anon pressure, swap-out or page cache after the fact. The
    aggregate PSI number says
    a stall happened, not who held the resource, and the retained samples are the only
    place a spike can be explained after the fact.
    Returns whether the row was retained. A samples file that cannot be read or written
    must not change the verdict, so a failure is silent and the detector still prints its
    reading; but the caller needs the fact, because a pressure-only RED that could not be
    recorded has no history for the next run to debounce against and must not be softened.
    """
    now = time.time()
    data = {"at": round(now, 1), "available_kb": available,
            "swap_used_kb": None if swap is None else swap[0] - swap[1],
            "anon_kb": None if swap is None else swap[2],
            "io_avg10": None if io is None else round(io[0], 2),
            "mem_avg10": None if mem is None else round(mem[0], 2),
            "cpu_avg10": None if cpu is None else round(cpu[0], 2),
            "cpu_full_avg10": None if cpu is None else round(cpu[1], 2),
            "holders": holders}
    if neighbour_only:
        data["neighbour_only"] = True
    row = json.dumps(data, sort_keys=True)
    try:
        kept = []
        try:
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        if now - json.loads(line)["at"] <= SAMPLES_KEEP_S:
                            kept.append(line)
                    except (ValueError, KeyError, TypeError):
                        continue  # a torn line is dropped, never repaired
        except FileNotFoundError:
            pass
        kept.append(row + "\n")
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.writelines(kept)
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--proc", default="/proc")
    parser.add_argument("--sample", type=float, default=3.0,
                        help="seconds between the two I/O counters (0 disables attribution)")
    parser.add_argument("--samples", default=None,
                        help="append one interval sample line here (kept for 6 h)")
    parser.add_argument("--cgroup-root", default=None,
                        help="cgroup v2 mount; when given, a memory trip also records slice pressure")
    args = parser.parse_args(argv)
    prior_run = prior_pressure_run(args.samples)
    available = read_available_kb(args.proc)
    io = read_some(args.proc, "io")
    mem = read_some(args.proc, "memory")
    stored = (available, io, mem)
    holders = ""
    io_holder_str = ""
    attribution = ""
    code, line = _judge(available, io, mem, proc=args.proc)
    if code == RED and args.sample > 0:
        # Sample first, then re-read the pressure: a reading taken before the window
        # describes a moment the named reader may not have been running (the 2026-12-10
        # host-load incident kept a RED 19.14 while the named pid had already exited).
        before = process_io(args.proc)
        if before:
            time.sleep(args.sample)
            after = process_io(args.proc)
            # The verdict describes the end of the window: that is the moment the reader
            # was measured in. The retained row keeps the worst of the window (below),
            # because host-load-interval judges those rows for a continuous quiet stretch
            # and avg10's 10 s half-life can hide a spike by the window's end.
            available, io, mem = (read_available_kb(args.proc), read_some(args.proc, "io"),
                                  read_some(args.proc, "memory"))
            code, line = _judge(available, io, mem, proc=args.proc)
            attribution = top_io(args.proc, before, after, args.sample)
            stored = _peak(stored, (available, io, mem))
            # Record I/O holders only when I/O itself tripped the stored reading: a
            # memory-only RED (2026-12-12 16:18Z, memory avg10 64-90 while IO stayed
            # at 1-7) still samples the I/O window, and unconditionally storing its
            # result suppressed the memory holders below, leaving the spike unexplained.
            stored_io = stored[1]
            if stored_io is not None and stored_io[0] > MAX_IO_AVG10:
                io_holder_str = io_holders(args.proc, before, after)
                holders = io_holder_str
    if args.samples:
        available, io, mem = stored
    memory_holders = (mem is not None and mem[0] >= MAX_MEMORY_AVG10)
    code, line, neighbour_excused = neighbour_flip(
        code, line, available, io, mem, memory_holders, args.cgroup_root)
    recorded = True
    if args.samples:
        # The holders describe the same moment as the readings stored beside them, so the
        # memory scan runs after the window too, never on a quiet sample.
        slices_str = ""
        units_str = ""
        slices_io_str = ""
        if args.cgroup_root and (memory_holders or (io is not None and io[0] > MAX_IO_AVG10)):
            # Any PSI trip records the slice split, all slices rather than the top few:
            # the interval gate can only excuse a trip when EVERY hot sample proves the
            # stall outside our slice, and a truncated list that omits a quiet own slice
            # is a hole in that proof. IO gets its own segment because a slice can
            # inherit its parent's memory stall while holding the IO itself.
            slices_str = "slices " + ", ".join(f"{path} {value:g}"
                                               for value, path in cgroup_pressure(args.cgroup_root, limit=64))
            if io is not None and io[0] > MAX_IO_AVG10:
                slices_io_str = "slices-io " + ", ".join(f"{path} {value:g}"
                                                         for value, path in cgroup_io_pressure(args.cgroup_root, limit=64))
        if memory_holders:
            # One row per unit, charged by its cgroup memory.current (what counts
            # against MemoryHigh), not one row per process RSS fragment.
            charged_units = unit_memory(args.proc, args.cgroup_root or "/sys/fs/cgroup")
            def _holder_text(charged: int, unit: str, pids: int, anon: int | None) -> str:
                # memory.current is cache-inclusive; say so, and split anon when
                # memory.stat gave it (2026-12-14: a 9.6 MB pid read as a 1.9 GB holder).
                if anon is None:
                    return f"{unit} {charged / 2**20:.0f} MB charged ({pids} pid)"
                return (f"{unit} {charged / 2**20:.0f} MB charged, "
                        f"anon {anon / 2**20:.0f} MB ({pids} pid)")
            memory_holders_str = "; ".join(_holder_text(*row) for row in charged_units)
            if args.cgroup_root:
                units_str = "units " + ", ".join(f"{unit} {value:g}"
                                                 for value, unit in cgroup_unit_pressure(args.cgroup_root))
                if units_str == "units ":
                    units_str = ""
            holders = "; ".join(part for part in (memory_holders_str, units_str, holders) if part)
            # The unit rows start from RSS, so a resident process in a neighbour's
            # slice crowds out a unit whose charge lives in a cgroup with no process
            # above the cut (measured 2026-12-13 19:39Z: moving-pin-delivery-193645
            # was charged 1.87 GB while gk-wake@porter held 1.6 GB resident, so the
            # neighbour's slice was the first-named slice holder).
            # Name the most-charged leaf cgroups that outrank the largest listed unit.
            ceiling = max((row[0] for row in charged_units), default=0)
            # Start strictly above the largest listed charge and drop names already
            # listed, so the row adds holders rather than repeating them.
            listed = {row[1] for row in charged_units}
            omitted = [(charged, unit)
                       for charged, unit in (cgroup_charges(args.cgroup_root, ceiling)
                                             if args.cgroup_root else [])
                       if unit not in listed]
            omitted_str = "; ".join(f"{unit} {charged / 2**20:.0f} MB"
                                    for charged, unit in omitted)
            if omitted_str:
                holders += f"; charged above {ceiling / 2**20:.0f} MB: {omitted_str}"
        # The slice split goes last, beside every holder it explains.
        holders = "; ".join(part for part in (holders, slices_str, slices_io_str) if part)
        # CPU is recorded for the retained series only: read here, beside the stored
        # readings, and never passed to _judge (see the module docstring).
        recorded = _append_sample(args.samples, available, io, mem, holders,
                                  cpu=read_cpu(args.proc), swap=read_swap(args.proc),
                                  neighbour_only=neighbour_excused)
    if memory_holders:
        attribution = stalling_slice(args.cgroup_root) + attribution
    if io_holder_str:
        # Name the sustained IO units and any site-home scan in the signal line itself,
        # not only in the retained sample row: at 2026-12-19 12:44Z the printed top pid
        # was a transient neighbour gate while our own wake scanned the site home.
        attribution += f"; {io_holder_str}"
    code, line = debounced(code, line, available, io, mem, prior_run, recorded)
    print(f"host-load-tripwire: {line}{attribution}")
    return code


if __name__ == "__main__":
    sys.exit(main())

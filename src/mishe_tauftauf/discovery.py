"""Read-only local frontier scan; values are evidence, not authority.

A missing value is not one thing (RFC 2308 §1–2 — Negative Caching of DNS
Queries, https://www.rfc-editor.org/rfc/rfc2308.txt). NXDOMAIN analogue: no
entity of that name exists at this producer (QNAME absent) — e.g., no unit
matching SITE_UNIT_PREFIX, no sense emitter sense.* in this pin's
plant_part. NODATA analogue: entity exists but has no records of the
requested type — e.g., worktree present but ghost-path count zero, disk
sample present but read_scan_series returns no verified integer. A negative
answer MUST carry its authority (acquisition [start,end] + producer_label
pin, cf. scan_freshness endpoint/age_bounds) per RFC 2308 §3; without
authority (SOA analogue) it MUST NOT be cached — §5 loop guard. Negative TTL
is separate from positive TTL, MUST be min(MINIMUM, SOA TTL) per §3, MUST
decrement on every cache hit per §6, SHOULD be 1–3 h tunable and never exceed
positive TTL per §5. Host reboot (boot_id via scan_freshness._compatible)
invalidates authority even if TTL remains — additional invalidation RFC 2308
does not name. Only discovery.py:4158-4160 branch-inventory distinguishes
absent (fact) vs unreadable (fault); ~70 string-sample senses collapse both
into bare unknown. Limits: RFC 2308 §7 SERVFAIL/forwarders, NXT/SIG replication
not transferred; forwarder graph/RCODE absent on host.
"""

from __future__ import annotations
import bisect
import io
import ast

import faulthandler
import hashlib
import json
import math
import os
import time
import re
from typing import cast
import shutil
import selectors
import tarfile
import tempfile
import subprocess
from subprocess import TimeoutExpired as _TimeoutExpired
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from . import argv_text, head_rewind_dispositions, host_boot, host_clock, host_stage_text, proc_table, recovery_io, space_text
from .body_perception import (read_redmi10, read_redmi10_dense_baseline,
                             read_redmi10_delivery_gaps, read_redmi10_light,
                             read_redmi10_peer_delivery)
from .multibody import read_multibody_coverage
from .redmi10_stream import _age_text, read_redmi10_stream
from .redmi10_accel import read_redmi10_accel_coverage
from .replacement_readings import (
    probe_session_restarts, probe_session_stability, read_drift_across_sites, read_renderer_coverage,
    read_role_render_coverage, read_server_slice, read_tmux_windows,
)
from .slice_throttle import read_slice_throttle
from .units import loaded_site_service_names
from .unit_cpu import read_unit_cpu
from .unit_psi_reading import read_unit_psi
from .roles import declared as seated_roles
from .feed import (Feed, FeedEntry, RecordsUnknown, TapeUnknown, append_scan_index,
                  entry_timestamp as _feed_entry_timestamp,
                  iter_feed_file, publication_lock, read_scan_acquisitions, read_scan_series,
                  read_text_tail)
from .chat_protocol import decode_lifecycle, ProtocolError
from .host_radio import (BLUETOOTH_ROOT, COMMAND_TIMEOUT_SECONDS, NET_ROOT,
                         RFKILL_ROOT, admin_up, bluetooth_controllers, carrier_state,
                         controller_state, decode_git_log_lines,
                         decode_tailnet_status, ethernet_interfaces, link_speed, operstate,
                         rfkill_switches, rfkill_unreadable, rfkill_verdict, wireless_interfaces)
from .coord_tape import claim_source as tape_claim_source, is_sensor_source
from .outcome_events import (blocking_gaps, classify_outcomes,
                             non_blocking_gaps)
from .outcome_publication import (EVIDENCE_REMEDY_SUFFIX, _contained_location,
                                   _eligible_parts, contained_evidence_path,
                                   decode_timestamp, remedy_stem)
from .observations import literal_site_home_name, reserved_home_name
from .remediation_bands import (EVIDENCE_BAND_NAMES, EVIDENCE_BAND_RELATIONS,
                                EVIDENCE_BYTE_RELATION_NA, EVIDENCE_BYTE_RELATIONS,
                                EVIDENCE_DISCHARGE_RELATIONS,
                                EVIDENCE_EXPOSURE_SCOPES,
                                byte_relation, classify_remediation_band,
                                discharge_exposure, discharge_strength)
from .verdict_coverage import (EVIDENCE_BOUND_ASSUMPTION, EVIDENCE_BOUND_DELTAS,
                               EVIDENCE_BOUND_METHOD, EVIDENCE_BOUND_METHOD_DEFINITION,
                               EVIDENCE_BOUND_STATE_UNKNOWN, EVIDENCE_BOUND_STATE_VERIFIED,
                               EVIDENCE_STRATUM_DEFINITIONS,
                               EVIDENCE_STRATUM_NO_SAMPLE_REASON,
                               EVIDENCE_UNNAMEABLE_REASON, clopper_pearson_upper,
                               coverage_pair)
from . import store_census
from .runtime_source import source_for
from .scan_freshness import age_bounds, aoi_summary, classify_age, endpoint
from . import patch_text
from .wall_text import names_sender
from .spawn_dialect import (script_spawns_site_package,
                            spawns_site_package)
from .reflog_boundary import (decode_commit_count, decode_commit_sha, decode_reflog_resets,
                              decode_stash_commits, decode_unreachable_commits)
from .timestamp_text import decode_iso_datetime
from .revive_boundary import pinned_path
from .unit_properties import SITE_UNIT_PREFIX
from .release_boundary import unit_blocks
from .state_files import read_json as _read_state_json, write_json as _write_state_json
from .memory_reading import psi_some_avg

COMMANDS = ("rg", "git", "tmux", "python3", "systemctl", "journalctl", "ps", "df",
            "lsusb", "lspci", "bluetoothctl", "sensors", "upower", "evtest", "tailscale")


SENSOR_ID = re.compile(r"^sense\.[a-z0-9]+(?:\.[a-z0-9-]+)+$")

_SENSOR_NAMES_CACHE: dict[tuple[str, int, int], tuple[set[str], str | None]] = {}
"""Parsed sensor ids per (module path, mtime_ns, size); see ``_sensor_names``."""

# RFC 2308 — Negative caching; typed absence vs present-but-empty
# https://www.rfc-editor.org/rfc/rfc2308.txt §1, §3–6
NEGATIVE_TTL_HINT_SECONDS = 3600  # §5 default 1–3 h, tunable, < positive TTL
NEGATIVE_CACHE_KEYS = ("nxdomain", "nodata")  # §5: <QNAME,QCLASS> vs <QNAME,QTYPE,QCLASS>


def negative_answer_ttl(minimum_ttl_s: float, soa_ttl_s: float) -> float:
    """Negative answer TTL per RFC 2308 §3: min(MINIMUM, SOA TTL).

    Pure arithmetic, no I/O. Caller supplies the zone's MINIMUM analogue
    (the maximum time an absence may be remembered) and the SOA record's
    own TTL. Returns min(minimum_ttl_s, soa_ttl_s). Does not decide
    whether to cache — §5 forbids caching without authority.
    """
    return minimum_ttl_s if minimum_ttl_s < soa_ttl_s else soa_ttl_s


def is_cacheable_negative(authority_present: bool) -> bool:
    """Whether a negative answer may be cached per RFC 2308 §5 loop guard.

    A negative without SOA/authority MUST NOT be cached (would loop
    between forwarders). Pure predicate, no I/O.
    """
    return bool(authority_present)



def _thermal_slots(root: Path) -> list[Path]:
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    slots: list[Path] = []
    for entry in entries:
        try:
            slots.extend(sorted(entry.glob("temp*_input"))[:16])
        except OSError:
            continue
    return slots

def _chip_qualifier(chip: Path) -> str:
    """The shortest label that separates this chip from its same-named peers.

    Two controllers of the same model expose the same channel names under the
    same chip name, so ``nvme:temp1(Composite)`` names a reading of either drive
    and a sample printing both cannot attribute either temperature. The parent
    device distinguishes them; its basename is short enough for a sample string
    and stable across reboots, unlike a ``hwmonN`` index that is enumeration
    order. Falls back to the ``hwmon`` directory name when the chip exposes no
    resolvable parent device, which still separates the chips on this host even
    though it is not stable across replug or reboot.
    """
    device = chip / "device"
    try:
        if device.exists():
            resolved = device.resolve()
            if resolved.name:
                return resolved.name
    except (OSError, RuntimeError):
        pass
    return chip.name



def _read(path: Path, limit: int = 65536) -> str | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except OSError:
        return None


OWN_PRESSURE_ATTRIBUTION_MIN_AVG60 = 1.0


def _own_pressure_leaf(root: Path, filename: str, own: float | None) -> str | None:
    """Name the leaf unit carrying Mishe's own PSI stall when own avg60 is elevated.

    ``own(mishe.slice)`` is the slice aggregate (hierarchical PSI): on 2026-12-24
    13:55Z it read 47.09 % avg60 while the scanner could not tell which unit was
    stalled; root-fs-band's journal showed ``mishe-wake@discover.service`` at
    1897 MiB of its 1792 MiB ``memory.high`` (134,311 local high events) and
    ``mishe-wake@genome.service`` at 1537 MiB of 1536 MiB at 18:18Z. Walking the
    leaf ``.service``/``.scope`` cgroups under ``mishe.slice`` names that unit in
    the scan row itself. Only walked when own avg60 >= 1 %, so a calm scan reads
    no leaves. Unreadable or absent leaves return ``none-readable``, never zero.
    """
    if own is None or own < OWN_PRESSURE_ATTRIBUTION_MIN_AVG60:
        return None
    own_slice = root / "mishe.slice"
    if not own_slice.is_dir():
        return None
    try:
        candidates = sorted(own_slice.rglob("*"))
    except OSError:
        candidates = []
    best_name: str | None = None
    best_value = -1.0
    for directory in candidates:
        if not directory.is_dir() or directory.suffix not in {".service", ".scope"}:
            continue
        value = psi_some_avg(_read(directory / filename, 512) or "", "avg60")
        if value is None:
            continue
        if value > best_value:
            best_value = value
            best_name = directory.relative_to(own_slice).as_posix()
    if best_name is None:
        return "none-readable"
    return f"{best_name}:{best_value:.2f}%"


def _pressure_attribution(root: Path | None, filename: str) -> str:
    """Attribute a host PSI resource to its cgroup: own slice vs the hottest sibling.

    Consumers: the operator and health, who read ``sense.proc.memory-pressure``
    and ``sense.proc.io-pressure``. The global ``/proc/pressure/<resource>`` value
    cannot tell Mishe's own stall from another cgroup's: on 2026-12-23 11:52Z host
    memory read 19-28 % while ``mishe.slice`` read 0.00 and a sibling plant's
    benchmark sat at its ``memory.high``; on 2026-12-25 02:55Z host io full read
    avg60 4.52 while ``mishe-plants.slice`` carried 23703 s of the host's 35867 s
    full-IO stall since boot. So beside the global lines this names ``own``
    (mishe.slice) and the hottest sibling slice by avg60, both from per-cgroup
    ``<filename>``.

    Read-only sysfs under this user's cgroup tree; the uid is derived, never
    assumed. Anything unreadable is named ``unavailable``, never zero.
    """
    if root is None:
        root = Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service")
    try:
        slices = sorted(root.glob("*.slice"))
    except OSError:
        slices = []
    if not slices:
        return f"attribution=unavailable (no per-slice {filename} readable)"

    def avg60(slice_dir: Path) -> float | None:
        return psi_some_avg(_read(slice_dir / filename, 512) or "", "avg60")

    own = avg60(root / "mishe.slice")
    readings: dict[str, float] = {}
    for slice_dir in slices:
        if slice_dir.name == "mishe.slice":
            continue
        value = avg60(slice_dir)
        if value is not None:
            readings[slice_dir.name] = value
    own_text = f"{own:.2f}%" if own is not None else "unavailable"
    if readings:
        top_name, top_value = max(readings.items(), key=lambda item: item[1])
        top_text = f"{top_name}:{top_value:.2f}%"
    else:
        top_text = "none-readable"
    text = f"attribution: own(mishe.slice) avg60={own_text} hottest-sibling={top_text}"
    own_leaf = _own_pressure_leaf(root, filename, own)
    if own_leaf is not None:
        text += f" own-top={own_leaf}"
    return text


def _memory_pressure_attribution(root: Path | None = None) -> str:
    return _pressure_attribution(root, "memory.pressure")


def _io_pressure_attribution(root: Path | None = None) -> str:
    return _pressure_attribution(root, "io.pressure")


def _chat_tape_tail(path: Path, chars: int) -> str:
    """The last ``chars`` characters of the chat tape, read without the whole tape.

    ``read_text()[-chars:]`` decodes the entire tape (about 131 MB), so one
    sense held roughly 630 MB of transient text per call and ran twice per scan.
    UTF-8 spends at most four bytes per character, so the final ``4 * chars``
    bytes hold every one of the last ``chars`` characters; decoding them and
    slicing gives the same text as the whole-tape read. An unreadable tape
    reads as empty, as the whole-tape read did.
    """
    return read_text_tail(path, chars)


def _cpu_busy(path: Path = Path("/proc/stat"), samples: int = 2, interval: float = 0.1) -> dict:
    """Measure short-window host CPU busyness from aggregate /proc/stat deltas."""
    counters: list[list[int]] = []
    for index in range(samples):
        head = _read(path, 512)
        if head is None:
            return {}
        lines = head.splitlines()
        if not lines:
            return {}
        fields = lines[0].split()
        if not fields or fields[0] != "cpu" or len(fields) < 9:
            return {}
        if not all(token.isdigit() for token in fields[1:]):
            return {}
        counters.append([int(token) for token in fields[1:]])
        if index + 1 < samples:
            time.sleep(interval)
    deltas: list[list[int]] = []
    for previous, current in zip(counters, counters[1:]):
        if len(previous) != len(current) or any(now < before for before, now in zip(previous, current)):
            return {}
        deltas.append([now - before for before, now in zip(previous, current)])
    if not deltas:
        return {}
    # user/nice/system/idle/iowait/irq/softirq/steal; guest counters overlap user.
    total = sum(sum(delta[:8]) for delta in deltas)
    idle = sum(delta[3] + delta[4] for delta in deltas)
    if total <= 0 or idle > total:
        return {}
    busy = 100.0 * (total - idle) / total
    return {"busy": busy, "idle": 100.0 - busy}

TOP_CPU_ROWS = 8
"""Rows retained per scan; a later scan attributes an event from this bounded set."""

TOP_CPU_SAMPLE_SECONDS = 1.0
"""Window between the two /proc cpu reads. One clock tick is 1/100 s, so a one
second window resolves a rate in 1%-of-core steps; a shorter window drops a
sustained but modest consumer to zero ticks and discards it again."""

try:
    _CLOCK_TICK = os.sysconf("SC_CLK_TCK")
except (AttributeError, OSError, ValueError):
    _CLOCK_TICK = 100


def _cpu_jiffies(pid: int) -> int | None:
    """utime + stime for one process in clock ticks, or None when unreadable.

    `comm` may contain spaces and parentheses, so the field offset is taken past
    the last closing parenthesis rather than by splitting the whole line.
    """
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except (OSError, ValueError):
        return None
    fields = raw[raw.rindex(")") + 1:].split()
    # utime and stime follow state, ppid, pgrp, sid, tty, tpgid, flags and four
    # fault counters, so they are fields 11 and 12 after `comm`.
    if len(fields) < 13:
        return None
    try:
        return int(fields[11]) + int(fields[12])
    except ValueError:
        return None


def _ps_processes() -> dict[int, dict[str, object]]:
    """One bounded `ps` read: pid, parent, lifetime %CPU, elapsed seconds, command.

    `ppid` comes from the same snapshot as the row, so a retained row's ancestry is
    internally consistent by construction rather than being read in a second pass.
    A later reader cannot reconstruct it: on this host five of eight retained
    top-CPU rows are gone from a snapshot taken seconds later, because the busiest
    processes are short-lived `mesh-*` tools.
    """
    try:
        result = subprocess.run(["ps", "-eo", "pid,ppid,pcpu,etimes,args", "--no-headers"],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if result.returncode != 0:
        return {}
    processes: dict[int, dict[str, object]] = {}
    parents: dict[int, int] = {}
    commands: dict[int, str] = {}
    for line in result.stdout.splitlines():
        columns = line.split(None, 4)
        if len(columns) < 5:
            continue
        pid_text, ppid_text, pcpu_text, etimes_text, args_text = columns
        if not pid_text.isdigit() or not ppid_text.isdigit():
            continue
        try:
            pid = int(pid_text)
            ppid = int(ppid_text)
            pcpu = float(pcpu_text)
            etimes = int(etimes_text)
        except ValueError:
            continue
        args = " ".join(args_text.split())[:160]
        parents[pid] = ppid
        commands[pid] = args
        processes[pid] = {"pid": pid, "ppid": ppid, "pcpu": pcpu,
                          "etimes": etimes, "args": args}
    return processes




def _descends_from(pid: int, parents: dict[int, int], ancestor: int | None,
                   limit: int = 48) -> bool | None:
    """Whether `pid` reaches `ancestor` by parent, claiming only what is known.

    Returns None when the chain cannot be walked to a decision — the ancestor is not
    running, or a parent is missing from this snapshot — instead of reporting that
    as `False`. A missing parent is a process that exited between the snapshot and
    this walk, so descent is genuinely undetermined, not absent.
    """
    if ancestor is None:
        return None
    seen: set[int] = set()
    current = pid
    for _ in range(limit):
        if current == ancestor:
            return True
        if current in seen:
            return None
        seen.add(current)
        parent = parents.get(current)
        if parent is None:
            # This pid is absent from the snapshot, so the chain is broken rather
            # than complete: its own parent may well reach the ancestor, and
            # reporting "outside the session" would be a guess.
            return None
        if parent == 0:
            # ppid 0 is init or a kernel thread, neither of which has a parent to
            # walk; the chain is complete and the ancestor is not above it.
            return False
        current = parent
    return None





def _rate_key(row: dict[str, object]) -> tuple[float, float]:
    """Rank by the sampled rate; the lifetime average only breaks its ties."""
    rate = row.get("rate")
    return ((rate if rate is not None else -1.0), row["pcpu"])


PROSE_BRACKETS = str.maketrans("{}[]", "()()")


def _row_text(row: dict[str, object]) -> str:
    """Render one retained row, naming the keys that produced it.

    A process argv can carry JSON (a spawned daemon's ``--spawned-by {...}``), and the
    shared text surface refuses structured state. The prose sample swaps brackets;
    the retained ``processes`` entry keeps the raw args as evidence.
    """
    tag = ""
    args = str(row["args"]).translate(PROSE_BRACKETS)
    if row.get("rate") is None:
        return (f"pid={row['pid']} ppid={row['ppid']} rate=unmeasured "
                f"pcpu={row['pcpu']:.1f}% etimes={row['etimes']}s{tag} {args}")
    return (f"pid={row['pid']} ppid={row['ppid']} rate={row['rate']:.1f}% "
            f"pcpu={row['pcpu']:.1f}% etimes={row['etimes']}s{tag} {args}")


def _top_cpu_processes(rows: int = TOP_CPU_ROWS,
                       sample_seconds: float = TOP_CPU_SAMPLE_SECONDS) -> list[dict[str, object]]:
    """Retain the busiest processes so a later scan can attribute, not just detect.

    Aggregate counters notice a pressure event only after it ends, and `ps` polled
    afterwards sees nothing when the cause was sub-second. Keeping a bounded sample
    in every persisted scan makes a sustained event attributable from the scan set
    alone (discover wake 13786, evidenced senses 13884 -> 14053).

    Ranking on `ps` %CPU does not serve that goal: it is a *lifetime* average
    (cputime / etimes), so a long-running process cannot move it within one busy
    second while a young process reaches the top rows by birth, and it is a
    division by zero at `etimes` 0. A two-sample /proc cpu delta rates the window
    the event actually lives in; the lifetime average and `etimes` stay as columns
    for context. A process that burned no tick in the window still ranks below one
    that did, and its lifetime average orders those ties rather than deciding them.

    `ppid` and `in_session` are recorded beside the row because a later reader
    cannot recover them: most retained rows are short-lived tools that have already
    exited by the next snapshot.
    """
    processes = _ps_processes()
    if not processes:
        return []
    first = {pid: _cpu_jiffies(pid) for pid in processes}
    time.sleep(sample_seconds)
    for pid, info in processes.items():
        later = _cpu_jiffies(pid)
        start = first.get(pid)
        if start is None or later is None or later < start:
            # Unreadable, or the pid was recycled between the two reads; either
            # way the delta is not about this process, so it stays unmeasured
            # rather than being reported as idle in the window.
            continue
        info["rate"] = 100.0 * (later - start) / _CLOCK_TICK / sample_seconds
    return sorted(processes.values(), key=_rate_key, reverse=True)[:rows]
_JOURNAL_OUTPUT_CAP = 1024 * 1024

def _kill_journal_process(process: subprocess.Popen, deadline: float) -> None:
    """Kill a failed journal command without waiting past its acquisition deadline."""
    if process.poll() is not None:
        return
    process.kill()
    try:
        process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        pass


def _journal_command(cmd: list[str], timeout: float = 10) -> bytes | None:
    """Return complete bounded stdout, or None when acquisition is incomplete."""
    deadline = time.monotonic() + timeout
    process = None
    try:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            output = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                if not selector.select(remaining):
                    raise subprocess.TimeoutExpired(cmd, timeout)
                chunk = os.read(process.stdout.fileno(),
                                min(65536, _JOURNAL_OUTPUT_CAP + 1 - len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > _JOURNAL_OUTPUT_CAP:
                    _kill_journal_process(process, deadline)
                    return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(cmd, timeout)
        code = process.wait(timeout=remaining)
        if code != 0:
            # journalctl exits 1 with empty stdout when --grep matches nothing:
            # a healthy empty window, not a failed acquisition. Any output
            # alongside the nonzero exit stays a failure (ambiguous origin).
            if code != 1 or output:
                return None
        if output and not output.endswith(b"\n"):
            return None
        return bytes(output)
    except (OSError, subprocess.TimeoutExpired):
        if process is not None:
            _kill_journal_process(process, deadline)
        return None


def _journal_boot() -> str | None:
    value = _read(Path("/proc/sys/kernel/random/boot_id"), 128)
    if value is None:
        return None
    value = value.strip().lower().replace("-", "")
    return value if re.fullmatch(r"[0-9a-f]{32}", value) else None


KERNEL_SOURCE_LIMIT = 8
"""Distinct kernel sources named in one sample line; the rest are folded into
``other``. A window is normally dominated by one repeating driver message and
the sample line is what a reader scans, so the largest classes are named first;
the full breakdown stays in ``classes``."""


def _kernel_source(message: str) -> str:
    """The reporting source of a kernel message: text before the first ``': '``.

    Kernel messages follow ``<source>: <text>``, where the source names the
    driver, subsystem or device that logged it. Grouping by that name separates
    a repeating driver message from an unrelated fault in the same window, so a
    raw count cannot be read as a fault count. A source is capped at 64
    characters so a long first line cannot balloon the breakdown. A message with
    no separator keeps its first line, and one that yields nothing is attributed
    to ``unattributed`` rather than dropped, so the classes always sum to the
    count.
    """
    head = message.split("\n", 1)[0]
    source, separator, _ = head.partition(": ")
    source = (source if separator else head).strip()[:64]
    return source or "unattributed"


def _journal_error_window(past_minutes: int = 10) -> dict:
    """Count visible kernel entries in one fixed window; never infer fault or rate.

    Entries are grouped by reporting source so a repeating driver message cannot
    be read as a fault count.

    Kernel entries carry no unit ownership: the host journal is shared, so a
    class names the reporting source (a device driver), not a plant unit.
    """
    started = time.monotonic_ns()
    boot = _journal_boot()
    until = datetime.now(timezone.utc)
    since = until - timedelta(minutes=past_minutes)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    def microseconds(value: datetime) -> int:
        delta = value - epoch
        return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds

    lower, upper = microseconds(since), microseconds(until)
    coverage = {"since": since.isoformat(), "until": until.isoformat(),
                "boot_id": boot, "acquisition_started_ns": started}
    unknown = {"state": "unknown", "sample": "journal kernel window unavailable",
               "coverage": coverage}
    if boot is None:
        unknown["reason"] = "boot identity unavailable"
        return unknown
    output = _journal_command([
        "journalctl", f"--boot={boot}", "-k", "-p", "err",
        "--since", since.strftime("%Y-%m-%d %H:%M:%S.%f UTC"),
        "--until", until.strftime("%Y-%m-%d %H:%M:%S.%f UTC"),
        "-o", "json", "--output-fields=__CURSOR,__REALTIME_TIMESTAMP,_BOOT_ID,_TRANSPORT,PRIORITY,MESSAGE",
        "--no-pager", "--quiet"])
    after = _journal_boot()
    finished = time.monotonic_ns()
    coverage["acquisition_finished_ns"] = finished
    if after != boot or finished < started:
        unknown["reason"] = "acquisition epoch changed"
        return unknown
    if output is None:
        unknown["reason"] = "incomplete or failed acquisition"
        return unknown
    cursors: set[str] = set()
    classes: dict[str, int] = {}
    try:
        for line in output.decode("utf-8").splitlines():
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError("record is not an object")
            cursor = record.get("__CURSOR")
            timestamp = record.get("__REALTIME_TIMESTAMP")
            priority = record.get("PRIORITY")
            if (not isinstance(cursor, str) or not cursor or cursor in cursors
                    or record.get("_BOOT_ID") != boot
                    or record.get("_TRANSPORT") != "kernel"
                    or not isinstance(priority, str) or priority not in {"0", "1", "2", "3"}
                    or not isinstance(timestamp, str)
                    or not re.fullmatch(r"[0-9]+", timestamp)
                    or not lower <= int(timestamp) <= upper):
                raise ValueError("invalid entry metadata")
            cursors.add(cursor)
            message = record.get("MESSAGE")
            source = _kernel_source(message) if isinstance(message, str) else "unattributed"
            classes[source] = classes.get(source, 0) + 1
    except (UnicodeError, ValueError, TypeError):
        unknown["reason"] = "invalid journal entry metadata"
        return unknown
    ordered = sorted(classes.items(), key=lambda item: (-item[1], item[0]))
    parts = [f"last-{past_minutes}min kernel-error-count={len(cursors)}"]
    parts.extend(f"{name}={count}" for name, count in ordered[:KERNEL_SOURCE_LIMIT])
    other = sum(count for _, count in ordered[KERNEL_SOURCE_LIMIT:])
    if other:
        parts.append(f"other={other}")
    return {"state": "verified", "sample": " ".join(parts), "count": len(cursors),
            "classes": classes, "coverage": coverage}



UNIT_FAILURE = re.compile(r"^(.+?): Failed with result '([^']+)'\.$")


def _unit_restart_context(units: list[str]) -> dict[str, dict]:
    """Restart context for failed units: NRestarts and ActiveState.

    A unit that exits nonzero by design and recovers reads differently from
    one crash-looping: ``restarts=N active=running`` vs ``active=failed``.
    User scope first, then system scope for units not loaded there. Returns
    an empty dict when systemctl is unavailable. Only units with
    ``LoadState=loaded`` are accepted — ``systemctl --user show`` reports
    system-scope units as ``inactive`` (not ``not-found``), so ``LoadState``
    is required to distinguish them.
    """
    if not units:
        return {}
    context: dict[str, dict] = {}
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    for scope in (["--user"], []):
        remaining = [u for u in units if u not in context]
        if not remaining:
            break
        try:
            result = subprocess.run(["systemctl", *scope, "show", *remaining,
                                     "-p", "Id,NRestarts,ActiveState,LoadState"],
                                    capture_output=True, text=True, timeout=5,
                                    env=environment)
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode:
            continue
        for block in result.stdout.split("\n\n"):
            values = dict(row.split("=", 1) for row in block.splitlines() if "=" in row)
            unit = str(values.get("Id", ""))
            if not unit or unit in context:
                continue
            if values.get("LoadState") != "loaded":
                continue
            try:
                restarts = int(values.get("NRestarts", "0"))
            except ValueError:
                restarts = 0
            context[unit] = {"restarts": restarts,
                             "active": str(values.get("ActiveState", "unknown"))}
    return context








def _joined_failure(*stages: str | None) -> str | None:
    """Every failed stage in order, so an earlier enumeration failure is not hidden by a later one."""
    joined = ";".join(stage for stage in stages if stage)
    return joined or None






def _also_sample(reading: dict) -> str:
    """The other owned sessions as ``also=name:[windows]`` or ``also=name:unavailable(stage)``."""
    parts = []
    for row in reading.get("also") or []:
        if row["windows"] is None:
            parts.append(f"{row['session']}:unavailable({row['failure']})")
        else:
            parts.append(f"{row['session']}:{row['windows']}")
    return f" also={';'.join(parts)}" if parts else ""




def _is_plant_unit(name: str) -> bool:
    """Whether a failed unit is one this runtime generated, not a foreign consumer."""
    from .units import is_plant_unit
    return is_plant_unit(name)


def _journal_unit_failure_window(home: Path, past_minutes: int = 10) -> dict:
    """Count systemd unit failures in one fixed window; never infer fault or rate.

    A unit that fails leaves ``Failed with result '<class>'`` in the journal,
    naming the failed unit and the class. ``systemctl show -p Result`` does not:
    a restart overwrites the result, and ``NRestarts`` counts only automatic
    restarts. The records are not kernel messages and are logged at warning
    priority, so ``-k -p err`` never sees them; the selector is the systemd
    identifier plus this message pattern, and the failed unit is read from the
    message because the sender's ``_SYSTEMD_UNIT`` may differ. Counts are raw,
    grouped by unit and class, and cover only the window; the window matches the
    scan renewal threshold, so consecutive scans cover the boot without a gap.

    The count covers plant-owned units only. The host journal is shared with
    other nodes' test harnesses and other sites on the same user bus, so a
    foreign transient must not read as a plant failure: a unit outside this
    plant's session prefix is disclosed as ``foreign=name:count`` and excluded
    from the count. When the plant's session cannot be read the reading is
    ``unknown`` rather than attributing an unowned unit to the plant.

    Restart context (``NRestarts``, ``ActiveState``) is read for each failed
    unit so a recovered one-off reads differently from a crash-loop: a unit
    that exits nonzero by design and recovers shows ``active=running``, while
    a crash-loop shows ``active=failed``. The context is supplementary —
    when systemctl is unavailable the sample omits it.
    """
    started = time.monotonic_ns()
    boot = _journal_boot()
    until = datetime.now(timezone.utc)
    since = until - timedelta(minutes=past_minutes)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    def microseconds(value: datetime) -> int:
        delta = value - epoch
        return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds

    lower, upper = microseconds(since), microseconds(until)
    coverage = {"since": since.isoformat(), "until": until.isoformat(),
                "boot_id": boot, "acquisition_started_ns": started}
    unknown = {"state": "unknown", "sample": "journal unit-failure window unavailable",
               "coverage": coverage}
    if boot is None:
        unknown["reason"] = "boot identity unavailable"
        return unknown
    output = _journal_command([
        "journalctl", f"--boot={boot}", "-o", "json",
        "--output-fields=__CURSOR,__REALTIME_TIMESTAMP,_BOOT_ID,SYSLOG_IDENTIFIER,MESSAGE",
        "--since", since.strftime("%Y-%m-%d %H:%M:%S.%f UTC"),
        "--until", until.strftime("%Y-%m-%d %H:%M:%S.%f UTC"),
        "--no-pager", "--quiet", "-p", "warning", "SYSLOG_IDENTIFIER=systemd"])
    after = _journal_boot()
    finished = time.monotonic_ns()
    coverage["acquisition_finished_ns"] = finished
    if after != boot or finished < started:
        unknown["reason"] = "acquisition epoch changed"
        return unknown
    if output is None:
        unknown["reason"] = "incomplete or failed acquisition"
        return unknown
    cursors: set[str] = set()
    units: dict[str, int] = {}
    classes: dict[str, int] = {}
    per_unit_classes: dict[str, dict[str, int]] = {}
    try:
        for line in output.decode("utf-8").splitlines():
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError("record is not an object")
            cursor = record.get("__CURSOR")
            timestamp = record.get("__REALTIME_TIMESTAMP")
            if (not isinstance(cursor, str) or not cursor or cursor in cursors
                    or record.get("_BOOT_ID") != boot
                    or record.get("SYSLOG_IDENTIFIER") != "systemd"
                    or not isinstance(timestamp, str)
                    or not re.fullmatch(r"[0-9]+", timestamp)
                    or not lower <= int(timestamp) <= upper):
                raise ValueError("invalid entry metadata")
            cursors.add(cursor)
            message = record.get("MESSAGE")
            if not isinstance(message, str):
                continue
            match = UNIT_FAILURE.match(message)
            if match is None:
                continue
            unit, unit_class = match.group(1), match.group(2)
            units[unit] = units.get(unit, 0) + 1
            unit_classes = per_unit_classes.setdefault(unit, {})
            unit_classes[unit_class] = unit_classes.get(unit_class, 0) + 1
    except (UnicodeError, ValueError, TypeError):
        unknown["reason"] = "invalid journal entry metadata"
        return unknown
    plant_units = {unit: count for unit, count in units.items()
                   if _is_plant_unit(unit)}
    foreign_units = {unit: count for unit, count in units.items()
                     if not _is_plant_unit(unit)}
    classes = {}
    for unit in plant_units:
        for name, count in per_unit_classes.get(unit, {}).items():
            classes[name] = classes.get(name, 0) + count
    total = sum(plant_units.values())
    restart_context = _unit_restart_context(sorted(plant_units))
    parts = [f"last-{past_minutes}min unit-failure-count={total}"]
    parts.extend(f"{name}={count}" for name, count in sorted(classes.items()))
    if foreign_units:
        parts.append("foreign=" + ",".join(
            f"{unit}:{count}" for unit, count in sorted(foreign_units.items())))
    parts.extend(f"{unit}:restarts={ctx['restarts']},active={ctx['active']}"
                 for unit, ctx in sorted(restart_context.items()))
    return {"state": "verified", "sample": " ".join(parts),
            "count": total, "units": plant_units, "classes": classes,
            "foreign_units": foreign_units,
            "unit_context": restart_context, "coverage": coverage}


WATCH_WAIT_BOUND_SECONDS = 600
"""An external-state wait inside an open wake older than this is a watch-wait.

A wake holds the only dispatch slot while it runs. Polling CI or an external
state for longer than this should yield with ``--when``/``--again`` instead.
"""

WATCH_WAIT_MAX_DEPTH = 6
WATCH_WAIT_MAX_PROCESSES = 64
"""Bounds for the descendant walk under an open wake's process."""

# The argv shapes that mean a wake is waiting on CI or an external state live in
# argv_text.WAIT_ARGV_PATTERNS (a boundary adapter).










TREADMILL_WINDOW_COMMITS = 60
"""Newest commits each role's stagnation/change fold reads.

Wide enough to hold five same-shape wakes for the slowest committer on this
host (inference-research lands roughly one record commit per wake, and the
paired fold needs five to name a chain), narrow enough that one bounded
``git log --name-only`` stays inside the scan's subprocess budget. A role
that cannot fill five commits stays UNKNOWN rather than reading clean.
"""

TREADMILL_MIN_WAKES = 5
"""Consecutive same-shape wakes that name a treadmill.

Five matches the DM spec's N: fewer would fire on one quiet week, more would
outlast the 30-commit positive control's usefulness. Stagnation must reach
this count while change stays zero.
"""

_TREADMILL_RECORD_FILE = "research/inference-continuity/progress.md"
"""The owned record file a reconciliation record commit stands on.

A record commit's subject names the role, wake and prior HEAD it reconciles
in one of two shapes: ``<role> wake <N>: record <sha> CI success`` (older)
or ``<role> wake <N>: CI <run> concluded <success|failure>...`` (current:
the same self-referential reconciliation — close the previous wake's CI
watch, which manufactures the next wake's identical watch). Either shape's
only purpose is to close the previous obligation with no implementation
movement. The file + marker comparison below classifies both
self-referential shapes; no other subject shape counts as record-only.
"""


def _treadmill_class(files: list[str], subject: str) -> str:
    """Name one commit's change class from decoded git values.

    The inputs are already decoded: ``files`` is git's name-only list from
    the ``proc_table`` boundary adapter, the subject is the ``%s`` line.
    A commit touching only the role's own record file whose subject carries
    a reconciliation marker reads ``record-only``; a commit touching any
    path outside ``research/`` reads ``source-change``; everything else
    still counts it as movement without overstating it as implementation.
    The comparisons are substring containment and equality only — no text decoding here.
    """
    lowered = subject.lower()
    hit = ": record " in lowered or (": ci " in lowered and " concluded " in lowered)
    if len(files) == 1 and files[0] == _TREADMILL_RECORD_FILE and hit:
        return "record-only"
    if any(name[:9] != "research/" for name in files):
        return "source-change"
    return "other-change"


def _treadmill_fold(commits: list[dict]) -> dict:
    """Fold one role's newest-first commit stream into stagnation + change.

    Pure: no subprocess, no clock, no text parsing. Each entry carries
    ``files`` (decoded name-only list) and ``subject`` (decoded ``%s``).
    The stagnation accumulator counts the leading run of ``record-only``
    commits; the change accumulator counts the leading run's complement:
    any ``source-change``/``other-change`` entry inside the window. The
    fold reads only the leading run so a stale record tail cannot mask a
    recent implementation wake, and an implementation wake cannot be
    averaged away by older record commits.
    """
    stagnation = 0
    for entry in commits:
        if _treadmill_class(entry.get("files", []), entry.get("subject", "")) == "record-only":
            stagnation += 1
        else:
            break
    window = commits[:TREADMILL_MIN_WAKES]
    change = sum(1 for entry in window
                 if _treadmill_class(entry.get("files", []), entry.get("subject", "")) != "record-only")
    return {"stagnation": stagnation, "change": change}


def _treadmill_commits(checkout: Path, role: str, limit: int = TREADMILL_WINDOW_COMMITS,
                       since: datetime | None = None) -> list[dict] | None:
    """Newest-first ``{subject, role, files}`` commits for one role, or None.

    ``Mishe-Role`` is the commit attribution source. The log dialect is decoded
    once in the ``proc_table`` boundary adapter; this function only slices
    that decoded stream to the exact role and bounds the subprocess read.
    ``None`` means the stream is
    unreadable (no git, a non-work-tree checkout, a git failure): the
    caller holds UNKNOWN rather than reading an unreadable stream as clean.

    ``since`` bounds the read to commits at or after that instant, so a
    caller can ask whether progress happened inside a specific interval
    (a role's recent wake window) instead of anywhere in the ``limit``
    window. ``since=None`` keeps the whole window.
    """
    command = ["git", "log",
               "--format=SUBJECT:%s%nROLE:%(trailers:key=Mishe-Role,valueonly)",
               "--name-only", f"-{limit}"]
    if since is not None:
        command.append(f"--since={since.isoformat()}")
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=10, cwd=checkout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    entries = proc_table.git_log_entries(result.stdout)
    return [entry for entry in entries if entry.get("role") == role]

def _treadmill_handoff_digest(home: Path, role: str) -> str | None:
    """Short digest of a role's live handoff bytes, or None when absent.

    Reads ``handoffs/<role>.md`` exactly as settled: the wall and the
    handoff carry the same settled text, so one digest covers both. No
    content parsing — human prose is opaque; byte equality is the only
    claim. A missing file is absence, not stagnation.
    """
    import hashlib

    try:
        raw = (Path(home) / "handoffs" / f"{role}.md").read_bytes()
    except OSError:
        return None
    return hashlib.sha256(raw).hexdigest()[:12]


def _treadmill_previous_digests(home: Path) -> dict[str, str]:
    """Handoff digests from the previous scan's treadmill reading, if any.

    The previous receipt is the only retained cross-scan memory: the commit
    stream shows what landed in git, the prior reading shows what the last
    scan saw live. A malformed or missing receipt means no comparison, not
    a clean bill — callers report ``unknown`` for that leg.
    """
    previous = latest(home)
    if previous is None:
        return {}
    digests: dict[str, str] = {}
    for item in previous.get("observations", []):
        if isinstance(item, dict) and item.get("id") == "sense.mind.treadmill":
            roles = item.get("roles")
            if isinstance(roles, dict):
                for role, pair in roles.items():
                    if isinstance(pair, dict) and isinstance(pair.get("handoff"), str):
                        digests[str(role)] = pair["handoff"]
    return digests


def _mind_role_coverage(home: Path, role: str, now: datetime) -> dict[str, object]:
    """Per-role temporal coverage: wall update, last completed wake, idle, open dispatch.

    The commit stream shows what landed; this shows whether the mind is
    still waking, settling and writing — the busy-idle vs wedged distinction
    the treadmill verdict alone cannot give (witness DM 52175, routed by
    body-research DM 52299). The wall mtime and the seed receipt state are
    read directly; an unreadable source yields None fields, never a guessed
    value.

    This reads no tape entry. It used to take the whole tape's entries as an
    argument it never read, so three readings read the tape and discarded the
    result. Removing it is a deletion, not a speedup: a fresh-process A/B of
    one live scan gives the same CPU before and after, because the cold read
    was already shared with the readings that need it (2026-11-10).
    """

    try:
        wall_mtime = (home / "walls" / f"{role}.md").stat().st_mtime
        wall_updated = datetime.fromtimestamp(
            wall_mtime, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except OSError:
        wall_updated = None
    last_yield: str | None = None
    pending: str | None = None
    idle_s = None
    try:
        from .core.state import DispatchStore
        store = DispatchStore(home / "dispatch")
        record = store.read(role)
        if record is not None:
            if record.state.name in ("started", "unknown"):
                pending = record.key
            else:
                last_yield = record.key
            idle_s = max(0, int(now.timestamp() - store.path_for(role).stat().st_mtime))
    except (OSError, ValueError):
        pass
    return {"wall_updated": wall_updated, "last_yield": last_yield,
            "idle_s": idle_s, "pending": pending}


def _mind_treadmill(home: Path, now: datetime | None = None) -> dict:
    """Stagnation + change accumulators over each role's commit stream.

    Rule T (treadmill): a role whose leading run holds at least
    ``TREADMILL_MIN_WAKES`` consecutive ``record-only`` commits with zero
    change in that run reads ``watch-treadmill`` — the turn manufactures
    its successor's identical obligation with no implementation movement.
    Any change-class commit inside the run, or a run shorter than five,
    reads ``clean``. A role with fewer than one commit in the window, or a
    checkout git cannot read, stays UNKNOWN: absence of evidence is not a
    clean bill.

    Handoff leg: each role's pair also carries the live handoff digest and
    whether it moved since the previous scan (``changed``/``unchanged``/
    ``unknown`` when the prior receipt or the file is absent). An unchanged
    handoff beside a record-only run is corroboration — the wake settled
    byte-identical words. A changed handoff does NOT clear the verdict:
    handoff text renames the wake every turn, so gating on it would silence
    the detector while the commit stream still shows no movement.

    Coverage leg: each role's pair carries temporal coverage from the seed
    receipts and the wall file — ``wall_updated`` (wall mtime), ``last_yield``
    (last settled wake), ``idle_s`` (seconds since the last wake) and
    ``pending`` (open wake, when one is unsettled). The legs answer different
    questions: the commit fold names a manufacturing loop, the coverage
    fields name whether the mind is alive — busy mid-turn, settled and
    idle, or wedged. Coverage reads that cannot be made yield None fields;
    the verdict never turns on them.

    The sample names every role's ``stagnation``/``change`` pair; the
    verdict that matters to witness/health rendering is the worst one.
    Consumer is health's mishe-wide rollup (which roles treadmill this
    window); each role's own pair is the per-mind reading the DM asked
    to be universal. Validity is the sampled HEAD: a new commit
    invalidates the fold.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    checkout = Path(home).resolve().parent
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=5, cwd=checkout)
    except (OSError, subprocess.TimeoutExpired):
        return {"id": "sense.mind.treadmill", "state": "unknown",
                "sample": "checkout HEAD unreadable", "roles": {}, "kind": "read"}
    if head.returncode != 0:
        return {"id": "sense.mind.treadmill", "state": "unknown",
                "sample": "not a git checkout", "roles": {}, "kind": "read"}
    sampled = head.stdout[:40]
    roles = loop_stall_roles(home)
    previous = _treadmill_previous_digests(home)
    pairs: dict[str, dict] = {}
    unreadable = 0
    worst = "clean"
    for role in roles:
        commits = _treadmill_commits(checkout, role)
        if commits is None:
            # An unreadable stream is inconclusive, not clean: keep the role in
            # the pairs with an unknown verdict so the rollup shows the hole
            # instead of dropping the role from the reading entirely.
            unreadable += 1
            if worst == "clean":
                worst = "unknown"
            pairs[role] = {"stagnation": 0, "change": 0, "verdict": "unknown",
                           "detail": "commit stream unreadable",
                           "handoff": _treadmill_handoff_digest(home, role),
                           "handoff_moved": None,
                           **_mind_role_coverage(home, role, now)}
            continue
        digest = _treadmill_handoff_digest(home, role)
        old = previous.get(role)
        handoff_moved: str | None = None
        if digest is not None and old is not None:
            handoff_moved = "changed" if digest != old else "unchanged"
        if not commits:
            pairs[role] = {"stagnation": 0, "change": 0, "verdict": "unknown",
                           "detail": "no commits in window",
                           "handoff": digest, "handoff_moved": handoff_moved,
                           **_mind_role_coverage(home, role, now)}
            continue
        fold = _treadmill_fold(commits)
        verdict = ("watch-treadmill" if fold["stagnation"] >= TREADMILL_MIN_WAKES
                   and fold["change"] == 0 else "clean")
        if verdict == "watch-treadmill":
            worst = "watch-treadmill"
        pairs[role] = {**fold, "verdict": verdict,
                       "detail": f"leading record-only run over {len(commits)} commits",
                       "handoff": digest, "handoff_moved": handoff_moved,
                       **_mind_role_coverage(home, role, now)}
    def _treadmill_idle(role):
        idle = pairs[role].get("idle_s")
        return _age_text(float(idle)) if isinstance(idle, int) else idle
    sample = "treadmill=" + worst + " " + " ".join(
        f"{role}(stag={pairs[role]['stagnation']},change={pairs[role]['change']},"
        f"pending={pairs[role].get('pending')},idle={_treadmill_idle(role)})"
        for role in sorted(pairs))
    unchanged = sorted(role for role, pair in pairs.items()
                       if pair.get("handoff_moved") == "unchanged")
    if unchanged:
        sample += " handoff_unchanged=" + ",".join(unchanged)
    if unreadable:
        sample += f" unreadable={unreadable}"
    state = "verified" if pairs else "unknown"
    return {"id": "sense.mind.treadmill", "state": state, "sample": sample,
            "roles": pairs, "verdict": worst, "kind": "read",
            "consumer": "health mishe-wide treadmill rollup",
            "validity": {"sampled": sampled, "window_commits": TREADMILL_WINDOW_COMMITS,
                         "min_wakes": TREADMILL_MIN_WAKES}}


def _docs_treadmill_class(files: list[str]) -> str:
    """Name one commit's frontier class from git's name-only list.

    ``docs-refresh`` means every touched path sits under ``docs/``: the
    commit moves the book, not the implementation frontier (``src/``,
    ``tests/``). ``implementation`` names a commit that touches the
    frontier, whatever else it touches. Everything else (research notes,
    merge commits with no name-only files) reads ``other``. No subject
    markers: the demonstrated refresh pattern renews scan-derived status
    text under many subject shapes, and a path test generalizes without
    tying coverage to one literal phrasing.
    """
    if files and all(name[:5] == "docs/" for name in files):
        return "docs-refresh"
    if any(name[:4] == "src/" or name[:6] == "tests/" for name in files):
        return "implementation"
    return "other"


def _docs_treadmill_fold(commits: list[dict]) -> dict:
    """Fold one role's newest-first stream into refresh stagnation + change.

    Pure: no subprocess, no clock. Stagnation counts the leading run of
    ``docs-refresh`` commits; change counts the complement inside the
    ``TREADMILL_MIN_WAKES`` head window. Only the leading run is read, so
    an older refresh tail cannot mask a recent implementation wake.
    """
    stagnation = 0
    for entry in commits:
        if _docs_treadmill_class(entry.get("files", [])) == "docs-refresh":
            stagnation += 1
        else:
            break
    window = commits[:TREADMILL_MIN_WAKES]
    change = sum(1 for entry in window
                 if _docs_treadmill_class(entry.get("files", [])) != "docs-refresh")
    return {"stagnation": stagnation, "change": change}


def _mind_docs_treadmill(home: Path) -> dict:
    """Docs-book churn rollup over each role's commit stream.

    Rule TD (docs treadmill): a role whose leading run holds at least
    ``TREADMILL_MIN_WAKES`` consecutive docs-only commits with zero
    change in the head window reads ``watch-docs-treadmill`` — the turn
    renews scan-derived book text (sample IDs, cursors, status lines)
    with no implementation movement, the pattern the 2026-10-15
    operator audit demonstrated as ``sense.mind.treadmill``'s blind
    spot. Any frontier-touching commit in the run, or a run under five,
    reads ``clean``. The ``docs`` role itself is exempt from the
    verdict: docs-only commits are its chartered work (fixing a
    passage a code commit made stale), so its leading docs-only run
    reads ``clean`` while its stagnation/change counts stay in the
    sample. No commits, or a checkout git cannot read, stays
    UNKNOWN: absence of evidence is not a clean bill.

    Coverage note: this detector ADDS the docs-book lane beside the
    narrow record-file lane; it does not replace it and schedules
    nothing — it only routes the pattern to the health rollup, which
    decides. Artifact-only churn cannot appear here because the plant
    gitignores ``.mishe-*``; such commits are not in the log.
    """
    checkout = Path(home).resolve().parent
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=5, cwd=checkout)
    except (OSError, subprocess.TimeoutExpired):
        return {"id": "sense.mind.docs-treadmill", "state": "unknown",
                "sample": "checkout HEAD unreadable", "roles": {}, "kind": "read"}
    if head.returncode != 0:
        return {"id": "sense.mind.docs-treadmill", "state": "unknown",
                "sample": "not a git checkout", "roles": {}, "kind": "read"}
    sampled = head.stdout[:40]
    roles = loop_stall_roles(home)
    pairs: dict[str, dict] = {}
    unreadable = 0
    worst = "clean"
    for role in roles:
        commits = _treadmill_commits(checkout, role)
        if commits is None:
            # Inconclusive, not clean: the role stays in the rollup with an
            # unknown verdict instead of vanishing from it.
            unreadable += 1
            if worst == "clean":
                worst = "unknown"
            pairs[role] = {"stagnation": 0, "change": 0, "verdict": "unknown",
                           "detail": "commit stream unreadable"}
            continue
        if not commits:
            pairs[role] = {"stagnation": 0, "change": 0, "verdict": "unknown",
                           "detail": "no commits in window"}
            continue
        fold = _docs_treadmill_fold(commits)
        # The docs role's chartered work is docs-only commits (fixing or
        # deleting a stale passage after a code commit); a leading
        # docs-only run is its correct shape, not evidence of a
        # non-frontier turn. Keep the counts in the sample, but never
        # let the chartered role fire this verdict. Other roles'
        # docs-only runs still read ``watch-docs-treadmill``.
        if role == "docs":
            verdict = "clean"
            detail = "chartered docs-only work (docs role exempt from Rule TD verdict)"
        else:
            verdict = ("watch-docs-treadmill" if fold["stagnation"] >= TREADMILL_MIN_WAKES
                       and fold["change"] == 0 else "clean")
            detail = f"leading docs-only run over {len(commits)} commits"
        if verdict == "watch-docs-treadmill":
            worst = "watch-docs-treadmill"
        pairs[role] = {**fold, "verdict": verdict, "detail": detail}
    sample = "docs-treadmill=" + worst + " " + " ".join(
        f"{role}(stag={pairs[role]['stagnation']},change={pairs[role]['change']})"
        for role in sorted(pairs))
    if unreadable:
        sample += f" unreadable={unreadable}"
    state = "verified" if pairs else "unknown"
    return {"id": "sense.mind.docs-treadmill", "state": state, "sample": sample,
            "roles": pairs, "verdict": worst, "kind": "read",
            "consumer": "health mishe-wide treadmill rollup",
            "validity": {"sampled": sampled, "window_commits": TREADMILL_WINDOW_COMMITS,
                         "min_wakes": TREADMILL_MIN_WAKES}}

ARTIFACT_RECURRENCE_MIN_WAKES = 3
ARTIFACT_RECURRENCE_WINDOW_WAKES = 5

# The roster is the site's own declared roles (the charters), not a fixed name
# list: a hardcoded list named other sites' roles (``discover``, ``witness``,
# ``research-methods``) that have no dispatch record here, so the rollup read
# ``unknown`` forever, and it missed every role this site does seat
# (``pub``, ``field-review``, ``steward``, ``operator``, ``rust-plan``,
# ``network``), so a real stall in one of them was invisible. A role with no
# charter is not seated here; a seated role whose dispatch record is missing is
# UNKNOWN, never clean.
def loop_stall_roles(home: Path) -> list[str]:
    """The seated roles this rollup judges, from the site's own charters."""
    return sorted(seated_roles(home))

# A wake is a stall suspect only once it outlives the engine's own cut. The
# engine cuts an idle wake at the soft deadline (units.py's ``--timeout``,
# 1800 s) but extends a wake that is still producing output up to the hard cap
# (``hard_timeout_s``, default 3600 s). A fixed 1800 s bound flagged every
# productive 1800-3600 s wake (2026-11-10: senses 3189 s, genome 3168 s, pub
# 3342 s all read watch-loop-stall). The bound is the hard cap plus teardown
# slack, read from the site's routes; an unreadable routes file uses the engine
# default, never the retired soft deadline.
LOOP_STALL_SLACK_SECONDS = 300


def _loop_stall_bound(home: Path) -> float:
    """The longest a wake may legitimately run: the engine's hard cap plus teardown slack."""
    from . import engine_router
    try:
        routes = engine_router.load_routes(home)
    except (OSError, ValueError):
        routes = None
    hard = routes.get("hard_timeout_s") if isinstance(routes, dict) else None
    if isinstance(hard, bool) or not isinstance(hard, (int, float)) or hard <= 0:
        hard = engine_router.DEFAULT_HARD_TIMEOUT_S
    return float(hard) + LOOP_STALL_SLACK_SECONDS


def _seed_settle_result_mix(home: Path) -> dict[str, object]:
    """Report the mix of settlement results over the wake records.

    Each settled wake writes ``wakes/<key>.yield.json`` with its ``result``
    and ``settled_at`` epoch (``yielding.settle``). The reading counts the
    trailing ``SETTLE_RESULT_WINDOW`` settlements by result, clusters the
    window's ``blocked`` receipts into incidents at the disclosed
    ``SETTLE_INCIDENT_GAP_SECONDS`` gap, and counts the settlements after the
    most recent ``blocked`` record (``since_last=none`` when none is recorded).
    A result outside the known three is counted as ``other``; a record with no
    result is not a settlement. The sample names the newest settlement time so
    a frozen source is visible rather than read as current.

    The chat tape is no longer the source: settle lines stopped being appended
    there (last one 2026-11-04), so a tape reader reported a month-old window
    as live. State is ``verified`` when the window holds settlements and none
    is ``blocked``, and ``drift`` when one does. State is ``unknown`` when the
    wake directory is absent or unreadable, or when no settlement is recorded.
    """
    def unknown(sample: str) -> dict[str, object]:
        return {"id": "sense.seed.settle-result-mix", "state": "unknown",
                "sample": sample, "kind": "read"}

    records_dir = home / "wakes"
    if not records_dir.is_dir():
        return unknown("wake records unavailable")
    settlements: list[tuple[float, str]] = []
    try:
        paths = sorted(records_dir.glob("*.yield.json"))
    except OSError as exc:
        return unknown(f"wake records unreadable: {exc}")
    for path in paths:
        try:
            record = recovery_io.read_json(path)
        except (OSError, ValueError):
            return unknown(f"invalid wake record: {path.name}")
        result = record.get("result") if isinstance(record, dict) else None
        settled_at = record.get("settled_at") if isinstance(record, dict) else None
        if result is None or not isinstance(settled_at, (int, float)):
            continue
        settlements.append((float(settled_at), str(result)))
    settlements.sort(key=lambda item: item[0])
    window = settlements[-SETTLE_RESULT_WINDOW:]
    counts = {"verified": 0, "changed": 0, "blocked": 0, "other": 0}
    for _ts, result in window:
        counts[result if result in counts else "other"] += 1
    blocked_times = [ts for ts, result in window if result == "blocked"]
    incidents = 0
    previous: float | None = None
    for ts in blocked_times:
        if previous is None or ts - previous > SETTLE_INCIDENT_GAP_SECONDS:
            incidents += 1
        previous = ts
    last_blocked = next((index for index in range(len(settlements) - 1, -1, -1)
                         if settlements[index][1] == "blocked"), None)
    since_last = None if last_blocked is None else len(settlements) - 1 - last_blocked

    def stamp(ts: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))

    last_blocked_at = "none" if last_blocked is None else stamp(settlements[last_blocked][0])
    last_settled = "none" if not settlements else stamp(settlements[-1][0])
    if not window:
        return unknown(f"n=0 last_settled={last_settled}")
    sample = (f"n={len(window)} verified={counts['verified']} "
              f"changed={counts['changed']} blocked={counts['blocked']} "
              f"other={counts['other']} incidents={incidents} "
              f"since_last={'none' if since_last is None else since_last} "
              f"last_blocked={last_blocked_at} last_settled={last_settled}")
    return {"id": "sense.seed.settle-result-mix",
            "state": "drift" if blocked_times else "verified",
            "sample": sample, "kind": "read", "window": len(window),
            "blocked": counts["blocked"], "incidents": incidents,
            "last_blocked": last_blocked_at}


def _mind_loop_stall(home: Path, now: datetime | None = None) -> dict:
    """Replacement for the retired ``sense.mind.loop-stall`` reading.

    Per role, the dispatch record is the only last-wake timestamp this
    checkout owns. Rule LS (loop stall):

    - no readable dispatch record (missing, unreadable) → ``unknown`` for
      that role; absence is never a clean bill;
    - an open wake (``pending``) whose record age exceeds the engine's hard
      cap plus teardown slack (``_loop_stall_bound``) → ``watch-loop-stall``;
    - an open wake inside the bound, or a settled role (no open wake) → ``clean``.
      A settled role's age is reported as ``idle_s`` and is not a stall.

    This sees only an open wake that outlived the engine. It does not observe
    in-process loops inside a live wake, and the treadmill reading covers
    commit stagnation separately. Consumer: health's mishe-wide rollup.
    The roster is the site's own declared roles (``loop_stall_roles``).
    """
    if now is None:
        now = datetime.now(timezone.utc)
    bound = _loop_stall_bound(home)
    pairs: dict[str, dict] = {}
    worst = "clean"
    for role in loop_stall_roles(home):
        coverage = _mind_role_coverage(home, role, now)
        # idle_s is int seconds; the dict is typed object because it mixes fields.
        idle = coverage.get("idle_s")
        if not isinstance(idle, int):
            idle = None
        pending = coverage.get("pending")
        if idle is None:
            verdict, detail = "unknown", "dispatch record missing or unreadable"
            if worst == "clean":
                worst = "unknown"
        elif pending and idle > bound:
            verdict = "watch-loop-stall"
            detail = f"open wake {pending} aged {_age_text(float(idle))} past {_age_text(bound)} bound"
            worst = "watch-loop-stall"
        else:
            verdict = "clean"
            detail = "open wake inside bound" if pending else "settled"
        pairs[role] = {"verdict": verdict, "detail": detail, **coverage}
    def _loop_stall_idle(role):
        value = pairs[role].get("idle_s")
        return _age_text(float(value)) if isinstance(value, int) else value
    sample = "loop-stall=" + worst + " " + " ".join(
        f"{role}({pairs[role]['verdict']},idle={_loop_stall_idle(role)},"
        f"pending={pairs[role].get('pending')})" for role in sorted(pairs))
    unknown = sorted(role for role, pair in pairs.items() if pair["verdict"] == "unknown")
    if unknown:
        sample += " unknown=" + ",".join(unknown)
    return {"id": "sense.mind.loop-stall", "state": "verified" if pairs else "unknown",
            "sample": sample, "roles": pairs, "verdict": worst, "kind": "read",
            "consumer": "health mishe-wide loop-stall rollup",
            "validity": {"now": now.isoformat(timespec="seconds"),
                         "bound_seconds": bound}}


def _process_argv(pid: int) -> tuple[int, str] | None:
    """(elapsed seconds, argv text) for one live pid, or None when unreadable."""
    try:
        result = subprocess.run(["ps", "-o", "etimes=,args=", "-p", str(pid)],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode:
        return None
    return argv_text.parse_ps_row(result.stdout)


def _open_wait_descendants(root: int) -> tuple[list[tuple[int, int, str]], int] | None:
    """Wait-shaped descendants of ``root`` as (pid, etimes, argv), plus pids seen.

    None when the root process is gone or its argv is unreadable; the caller
    reads that as UNKNOWN, never as clean. The walk is breadth-first and
    bounded by ``WATCH_WAIT_MAX_DEPTH`` and ``WATCH_WAIT_MAX_PROCESSES``.
    """
    if _process_argv(root) is None:
        return None
    waits: list[tuple[int, int, str]] = []
    frontier = [root]
    seen = 1
    for _depth in range(WATCH_WAIT_MAX_DEPTH):
        next_frontier: list[int] = []
        for parent in frontier:
            for child in _child_pids(parent):
                if seen >= WATCH_WAIT_MAX_PROCESSES:
                    return waits, seen
                seen += 1
                row = _process_argv(child)
                if row is None:
                    continue
                etimes, args = row
                if argv_text.is_wait_argv(args):
                    waits.append((child, etimes, args))
                next_frontier.append(child)
        if not next_frontier:
            break
        frontier = next_frontier
    return waits, seen


def _open_wake_pid(home: Path, role: str) -> int | None:
    """The pid the role's open dispatch record names, or None."""
    try:
        from .core.state import DispatchStore
        record = DispatchStore(home / "dispatch").read(role)
    except (OSError, ValueError):
        return None
    return None if record is None else record.pid


def _mind_watch_wait(home: Path, now: datetime | None = None) -> dict:
    """Replacement for the retired pane-capture ``sense.mind.watch-wait``.

    Source: the open wake's own process tree, read from the dispatch record's
    pid. No pane is captured. Rule WW (watch-wait):

    - no dispatch record, or an open wake whose pid is missing or not live →
      ``unknown`` for that role;
    - a settled role (no open wake) → ``clean``;
    - an open wake with no wait-shaped descendant (``gh run watch``,
      ``gh pr checks --watch``, ``sleep N``) → ``clean``;
    - an open wake whose oldest wait-shaped descendant is inside
      ``WATCH_WAIT_BOUND_SECONDS`` → ``clean``;
    - an open wake whose wait-shaped descendant outlived that bound →
      ``watch-wait``: the wake holds the only dispatch slot and should yield
      with ``--when``/``--again`` rather than keep polling.

    A descendant walk that cannot list processes reads ``unknown``. The
    reading sees only argv shapes, so a wait under an unrecognised tool
    stays clean. The roster is the site's own declared roles
    (``loop_stall_roles``).
    """
    if now is None:
        now = datetime.now(timezone.utc)
    pairs: dict[str, dict] = {}
    worst = "clean"
    for role in loop_stall_roles(home):
        coverage = _mind_role_coverage(home, role, now)
        pending = coverage.get("pending")
        pid = _open_wake_pid(home, role) if pending else None
        waits: list[tuple[int, int, str]] = []
        if coverage.get("idle_s") is None:
            verdict, detail = "unknown", "dispatch record missing or unreadable"
        elif not pending:
            verdict, detail = "clean", "settled"
        elif pid is None:
            verdict, detail = "unknown", "open wake has no pid"
        else:
            walked = _open_wait_descendants(pid)
            if walked is None:
                verdict, detail = "unknown", f"open wake pid {pid} not live or unreadable"
            else:
                waits, _seen = walked
                oldest = max(waits, key=lambda row: row[1], default=None)
                if oldest is None:
                    verdict, detail = "clean", "open wake without external wait"
                elif oldest[1] > WATCH_WAIT_BOUND_SECONDS:
                    verdict = "watch-wait"
                    detail = (f"open wake {pending} waited {oldest[1]}s on pid {oldest[0]} "
                              f"past {WATCH_WAIT_BOUND_SECONDS}s bound")
                else:
                    verdict, detail = "clean", "external wait inside bound"
        if verdict == "watch-wait":
            worst = "watch-wait"
        elif verdict == "unknown" and worst == "clean":
            worst = "unknown"
        pairs[role] = {"verdict": verdict, "detail": detail, "pid": pid,
                       "waits": len(waits), **coverage}
    sample = "watch-wait=" + worst + " " + " ".join(
        f"{role}({pairs[role]['verdict']},waits={pairs[role]['waits']},"
        f"pending={pairs[role].get('pending')})" for role in sorted(pairs))
    unknown = sorted(role for role, pair in pairs.items() if pair["verdict"] == "unknown")
    if unknown:
        sample += " unknown=" + ",".join(unknown)
    return {"id": "sense.mind.watch-wait", "state": "verified" if pairs else "unknown",
            "sample": sample, "roles": pairs, "verdict": worst, "kind": "read",
            "validity": {"now": now.isoformat(timespec="seconds"),
                         "bound_seconds": WATCH_WAIT_BOUND_SECONDS}}


def _entry_timestamp(entry: FeedEntry) -> datetime | None:
    """Decode a feed entry's ISO timestamp to an aware UTC datetime.

    ``None`` means the stamp is absent or unparseable; a caller that cannot
    bound its interval from the tape must not read that as clean.
    """
    return _feed_entry_timestamp(entry)

def _recurrence_observe(wake_history: dict, entry: FeedEntry) -> None:
    """Add one tape entry's wake event to the per-role history, in tape order."""
    if entry.source != "seed":
        return
    try:
        control = decode_lifecycle(entry)
    except ProtocolError:
        return
    if control is None or control.kind != "wake":
        return
    role = control.role
    if role in wake_history and control.observation is not None:
        wake_history[role].append((control.observation, _entry_timestamp(entry)))


def _mind_artifact_recurrence(home: Path, now: datetime | None = None,
                              entries=None, *, wake_history=None,
                              roles=None) -> dict:
    """Detect artifact-only unchanged-frontier recurrence.

    Rule AR (artifact recurrence): a role whose last
    ``ARTIFACT_RECURRENCE_MIN_WAKES`` consecutive wakes all use the same
    observation number, with no new commits inside that wake interval, reads
    ``watch-artifact-recurrence`` — the turn manufactures its successor's
    identical obligation with no input movement, the pattern the 2026-10-15
    operator audit demonstrated as ``sense.mind.treadmill``'s blind spot
    for non-commit churn.

    The tape is read oldest-first and the tail is the evidence: a role whose
    first wakes share an observation is history, not recurrence, and a role
    whose last three wakes share one is. The commit leg is bounded by the
    interval those wakes span — a commit before it is stale and cannot clear
    the verdict, a commit inside it is progress and does.

    Coverage note: this detector ADDS the wake-pattern lane beside the
    commit-stream lanes; it does not replace them. A role with new commits
    between wakes is ``clean`` (legitimate multi-turn progress). A role with
    different observation numbers is ``clean`` (observation changed). A role
    with no wake history is ``clean`` (no evidence of recurrence). Missing
    or unreadable feed data stays ``unknown``: absence of evidence is not a
    clean bill.

    Inconclusive legs: a same-observation role whose commit leg cannot be read
    (``_treadmill_commits`` returns ``None``) and one whose interval cannot be
    bounded (no wake stamp in the recurrence window) both keep the role in the
    reading with verdict ``unknown`` and ``resolver=<role>``, and the
    top-level verdict is ``unknown`` when no stronger verdict fires; the sample
    carries ``unreadable=<n>`` and ``unboundable=<n>``. Dropping such a role
    read as ``clean``, and falling back to an unbounded commit read let a
    commit predating every wake clear the role (research-methods DMs
    57036/57055). The sensor ``state`` still reports whether the reading was
    made; the verdict carries the uncertainty, as it already did for a role
    with no commits in the window.
    Routing: the output carries a ``resolver`` field naming the role whose
    continuation policy should be reviewed — the detector does not schedule
    or suppress anything.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    checkout = Path(home).resolve().parent
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=5, cwd=checkout)
    except (OSError, subprocess.TimeoutExpired):
        return {"id": "sense.mind.artifact-recurrence", "state": "unknown",
                "sample": "checkout HEAD unreadable", "roles": {}, "kind": "read"}
    if head.returncode != 0:
        return {"id": "sense.mind.artifact-recurrence", "state": "unknown",
                "sample": "not a git checkout", "roles": {}, "kind": "read"}
    sampled = head.stdout[:40]
    if roles is None:
        roles = loop_stall_roles(home)
    if wake_history is None:
        entries = list(entries) if entries is not None else None
        try:
            if entries is None:
                entries = Feed(home).entries()
        except (OSError, ValueError, RecordsUnknown):
            entries = None
        if entries is None:
            return {"id": "sense.mind.artifact-recurrence", "state": "unknown",
                    "sample": "feed unreadable", "roles": {}, "kind": "read"}
        # Collect wake events per role in tape order (oldest first); the
        # detector's evidence is the tail of that history.
        wake_history = {role: [] for role in roles}
        for entry in entries:
            _recurrence_observe(wake_history, entry)
    pairs: dict[str, dict] = {}
    unreadable = 0
    unboundable = 0
    worst = "clean"
    worst_role: str | None = None
    for role in roles:
        history = wake_history[role]
        observations = [observation for observation, _stamp in history]
        if not observations:
            pairs[role] = {"wakes": 0, "unique_observations": 0,
                           "verdict": "clean", "detail": "no wake history",
                           "resolver": None}
            continue
        # The most recent wakes are the evidence: an identical old run is
        # history, not recurrence.
        recent = observations[-ARTIFACT_RECURRENCE_MIN_WAKES:]
        same_observation = (len(recent) >= ARTIFACT_RECURRENCE_MIN_WAKES
                            and len(set(recent)) == 1)
        window_start: datetime | None = None
        commits: list[dict] = []
        if same_observation:
            stamps = [stamp for _observation, stamp
                      in history[-ARTIFACT_RECURRENCE_MIN_WAKES:]]
            window_start = next((stamp for stamp in stamps if stamp is not None), None)
            if window_start is None:
                # No stamp in the recurrence window bounds the interval, so the
                # commit leg cannot be read inside it. Reading the whole window
                # instead would let a commit predating every wake clear the role
                # (research-methods DM 57036, path B). Inconclusive, not clean.
                unboundable += 1
                if worst == "clean":
                    worst, worst_role = "unknown", role
                pairs[role] = {"wakes": len(observations),
                               "unique_observations": len(set(
                                   observations[-ARTIFACT_RECURRENCE_WINDOW_WAKES:])),
                               "verdict": "unknown",
                               "detail": "wake interval unboundable: no wake stamp",
                               "resolver": role}
                continue
            commits = _treadmill_commits(checkout, role, since=window_start)
            if commits is None:
                # An unreadable commit leg is inconclusive evidence: the role
                # keeps an unknown verdict and names itself as the resolver, so
                # a git read failure cannot read as a clean bill.
                unreadable += 1
                if worst == "clean":
                    worst, worst_role = "unknown", role
                pairs[role] = {"wakes": len(observations),
                               "unique_observations": len(set(
                                   observations[-ARTIFACT_RECURRENCE_WINDOW_WAKES:])),
                               "verdict": "unknown",
                               "detail": "commit stream unreadable",
                               "resolver": role}
                continue
        has_new_commits = len(commits) > 0
        if same_observation and not has_new_commits:
            verdict = "watch-artifact-recurrence"
            worst = "watch-artifact-recurrence"
            worst_role = role
            detail = (f"last {len(recent)} wakes share observation "
                      f"{recent[0]} with no new commits since their interval")
            resolver = role
        elif same_observation and has_new_commits:
            verdict = "clean"
            detail = (f"last {len(recent)} wakes share observation "
                      f"{recent[0]} but {len(commits)} new commits")
            resolver = None
        else:
            verdict = "clean"
            recent_window = observations[-ARTIFACT_RECURRENCE_WINDOW_WAKES:]
            unique = len(set(recent_window))
            detail = (f"observations vary ({unique} unique in last "
                      f"{len(recent_window)} wakes)")
            resolver = None
        pairs[role] = {"wakes": len(observations),
                       "unique_observations": len(set(
                           observations[-ARTIFACT_RECURRENCE_WINDOW_WAKES:])),
                       "verdict": verdict, "detail": detail,
                       "resolver": resolver}
    sample = "artifact-recurrence=" + worst + " " + " ".join(
        f"{role}(wakes={pairs[role]['wakes']},uniq={pairs[role]['unique_observations']})"
        for role in sorted(pairs))
    if unreadable:
        sample += f" unreadable={unreadable}"
    if unboundable:
        sample += f" unboundable={unboundable}"
    state = "verified" if pairs else "unknown"
    return {"id": "sense.mind.artifact-recurrence", "state": state,
            "sample": sample, "roles": pairs, "verdict": worst, "kind": "read",
            "consumer": "health mishe-wide treadmill rollup",
            "resolver": worst_role,
            "validity": {"sampled": sampled,
                         "min_wakes": ARTIFACT_RECURRENCE_MIN_WAKES}}
LOOP_STALL_GATE_HOURS = 6.0

"""Hours an open resolver gate may age before a treadmilling role reads stalled.

Inference waited ~24h (pause 12:11Z to next-day cutoff); six hours catches the
same shape early without firing on one quiet afternoon. The gate age comes
from the oldest open DM to another role (the witness/senses legs); a role
with no open outbound DM is pausing on its own, not stalled on a gate.
"""


LEDGER_DV_PHASES = frozenset({
    "applied", "review-refused", "reverted", "revert-failed",
    "revert-observation-failed",
})
"""Phases where a boolean ``delivery_verified`` is accepted.

An observed-accepted set, not a code-derived one: the producer writes
``delivery_verified`` only when bytes move, so the code-derived delivery
outcomes are ``applied``, ``reverted``, ``revert-failed`` and
``revert-observation-failed``. ``review-refused`` stays because one frozen
pre-2026-10-01 record (``culture-audit-repair``) carries a boolean dv at
that phase and no current producer path produces that combination; dropping
it would latch that record as a permanent false positive. Extend the set when
a new delivery-outcome phase legitimately carries a boolean dv.
"""


_PATCH_PROJECTION_CACHE = "patches.projection-cache.json"
"""Site-home cache of projected patch fields, keyed per file by (name, mtime_ns, size).

The 534-file, ~670 MB patch store changes a few files per day; re-reading every
file each scan cost 9.1 s (measured 2026-12-17). Only the three projected fields
cross scans, and a file is re-read whenever its stat identity changes. The cache
is derived state: an unreadable or stale-shaped cache falls back to a full read.
"""


def _patch_projection(record: object) -> dict | None:
    """The three fields the ledger readings use, or None for a non-object record."""
    if not isinstance(record, dict):
        return None
    return {"phase": record.get("phase"),
            "delivery_verified": record.get("delivery_verified"),
            "verified_dict": isinstance(record.get("verification"), dict)}


def _read_patch_cache(path: Path) -> dict[str, dict]:
    """Per-file cached projections; any unreadable or malformed cache reads empty."""
    try:
        data = _read_state_json(path)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != 1:
        return {}
    files = data.get("files")
    if not isinstance(files, dict):
        return {}
    cached: dict[str, dict] = {}
    for name, entry in files.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            continue
        mtime_ns, size = entry.get("mtime_ns"), entry.get("size")
        if type(mtime_ns) is not int or type(size) is not int or "record" not in entry:
            continue
        record = entry["record"]
        if record is not None:
            if (not isinstance(record, dict)
                    or set(record) != {"phase", "delivery_verified", "verified_dict"}
                    or not isinstance(record["verified_dict"], bool)):
                continue
        cached[name] = {"mtime_ns": mtime_ns, "size": size, "record": record}
    return cached


def _patch_records(home: Path) -> tuple[list[dict], list[str]]:
    """Readable patch records and unreadable patch file names under the site home.

    Each record is projected to the fields the ledger readings use: ``phase``,
    ``delivery_verified`` and ``verified_dict`` (whether ``verification`` is a
    dict). The store is about 670 MB of JSON; keeping whole records pushed the
    readings child past its 1G limit, so the full bodies are dropped per file.
    Unchanged files reuse the projection persisted under the site home, keyed
    by name, mtime_ns and size; a file that changes between stat and read is
    used for this scan but not cached.
    """
    store = home / "patches"
    cache_path = home / _PATCH_PROJECTION_CACHE
    cached = _read_patch_cache(cache_path)
    fresh: dict[str, dict] = {}
    records: list[dict] = []
    unreadable: list[str] = []
    for path in sorted(store.glob("*.json")):
        name = path.name
        try:
            before = path.stat()
        except OSError:
            unreadable.append(name)
            continue
        key = (before.st_mtime_ns, before.st_size)
        entry = cached.get(name)
        if entry is not None and (entry["mtime_ns"], entry["size"]) == key:
            fresh[name] = entry
            if entry["record"] is None:
                unreadable.append(name)
            else:
                records.append(entry["record"])
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            record = None
            parse_failed = True
        except OSError:
            unreadable.append(name)
            continue
        else:
            parse_failed = False
        try:
            after = path.stat()
        except OSError:
            unreadable.append(name)
            continue
        projection = None if parse_failed else _patch_projection(record)
        if projection is None:
            unreadable.append(name)
        else:
            records.append(projection)
        if (after.st_mtime_ns, after.st_size) == key:
            fresh[name] = {"mtime_ns": key[0], "size": key[1], "record": projection}
    if store.is_dir() and fresh != cached:
        try:
            _write_state_json(cache_path, {"version": 1, "files": fresh}, fsync=False)
        except OSError:
            pass  # the cache only saves work; losing it costs a full read next scan
    return records, unreadable


def _ledger_delivery_invariant(home: Path, patch_records: tuple[list[dict], list[str]] | None = None) -> dict:
    """Flag boolean ``delivery_verified`` on a phase that is not a delivery outcome.

    The 38917 revival trigger's mechanical branch, monitored continuously: a
    boolean ``delivery_verified`` on a phase outside ``LEDGER_DV_PHASES``. The
    sense flags; it does not decide — a new legitimate delivery-outcome phase
    and a genuine collapse both read as "outside the set", and the "is a
    delivery outcome" judgment is not fully mechanical. The sample names the
    offending phase (``violations=<phase>:<count>``) so a mind can
    disposition without re-deriving. The verified sample ends with the
    coverage tier ``records=N bool_dv=M``; an empty, missing or unreadable
    store reads UNKNOWN rather than a clean bill, so a store-path or format
    change cannot pass as the invariant holding, with an unreadable store
    appending ``unreadable=<file>`` after the tier. The UNKNOWN branch still
    carries violations found in the readable records (a trailing
    ``violations=<phase>:<count>`` segment): a collapse co-occurring with a
    torn record must not be dropped just because coverage is incomplete.
    ``patch_records`` is an already-projected store read shared with the dv-binding
    reading, so the 743 MB patch store is opened once per scan; ``None`` reads it.
    """
    records: list[dict]
    unreadable: list[str]
    records, unreadable = patch_records if patch_records is not None else _patch_records(home)
    bool_dv = [r for r in records if isinstance(r.get("delivery_verified"), bool)]
    violations: dict[str, int] = {}
    for record in bool_dv:
        phase = record.get("phase")
        key = phase if isinstance(phase, str) else "unknown"
        if key not in LEDGER_DV_PHASES:
            violations[key] = violations.get(key, 0) + 1
    if not records or unreadable:
        if not (home / "patches").is_dir():
            sample = "patch store unavailable"
        elif unreadable:
            sample = (f"records={len(records)} bool_dv={len(bool_dv)} "
                      f"unreadable={','.join(unreadable[:3])}"
                      + ("…" if len(unreadable) > 3 else ""))
        else:
            sample = "records=0 bool_dv=0"
        if violations:
            sample += (" violations=" + " ".join(
                f"{phase}:{count}" for phase, count in sorted(violations.items())))
        return {"id": "sense.ledger.delivery-invariant", "state": "unknown",
                "sample": sample, "records": len(records),
                "bool_dv": len(bool_dv), "violations": violations, "kind": "read"}
    if violations:
        sample = ("violations=" + " ".join(
            f"{phase}:{count}" for phase, count in sorted(violations.items())))
    else:
        sample = "violations=0"
    sample += f" records={len(records)} bool_dv={len(bool_dv)}"
    return {"id": "sense.ledger.delivery-invariant", "state": "verified",
            "sample": sample, "records": len(records),
            "bool_dv": len(bool_dv), "violations": violations, "kind": "read"}


def _ledger_dv_binding(home: Path, patch_records: tuple[list[dict], list[str]] | None = None) -> dict:
    """Flag ``delivery_verified=true`` records that carry no ``verification`` dict.

    A boolean ``delivery_verified`` is a claim that bytes moved; the
    ``verification`` dict is the binding that proves it (command, exit code,
    evidence). A ``true`` without that dict is an unbound claim: the ledger
    says delivered but records nothing that could confirm it. The 38917
    revival trigger's mechanical branch, monitored continuously: exactly one
    frozen record (``health-stale-pend-detection``) carries the unbound shape
    and no current producer path produces it, so the sense flags the state
    rather than the record. The sense flags; it does not decide — a new
    legitimate producer that omits the binding and a genuine collapse both
    read as unbound. The verified sample ends with the coverage tier
    ``records=N bool_dv=M``; an empty, missing or unreadable store reads
    UNKNOWN rather than a clean bill, so a store-path or format change cannot
    pass as the invariant holding, with an unreadable store appending
    ``unreadable=<file>`` after the tier.
    ``patch_records`` is the shared projection from the invariant reading; ``None`` reads it.
    """
    records: list[dict]
    unreadable: list[str]
    records, unreadable = patch_records if patch_records is not None else _patch_records(home)
    bool_dv = [r for r in records if isinstance(r.get("delivery_verified"), bool)]
    unbound = [r for r in bool_dv
               if r.get("delivery_verified") is True
               and not r.get("verified_dict")]
    if not records or unreadable:
        if not (home / "patches").is_dir():
            sample = "patch store unavailable"
        elif unreadable:
            sample = (f"records={len(records)} bool_dv={len(bool_dv)} "
                      f"unreadable={','.join(unreadable[:3])}"
                      + ("…" if len(unreadable) > 3 else ""))
        else:
            sample = "records=0 bool_dv=0"
        if unbound:
            sample += (" unbound=" + ",".join(
                r.get("phase", "?") if isinstance(r.get("phase"), str) else "?"
                for r in unbound[:3]))
        return {"id": "sense.ledger.dv-binding", "state": "unknown",
                "sample": sample, "records": len(records),
                "bool_dv": len(bool_dv), "unbound": len(unbound), "kind": "read"}
    if unbound:
        sample = ("unbound=" + ",".join(
            r.get("phase", "?") if isinstance(r.get("phase"), str) else "?"
            for r in unbound[:3]))
    else:
        sample = "unbound=0"
    sample += f" records={len(records)} bool_dv={len(bool_dv)}"
    return {"id": "sense.ledger.dv-binding",
            "state": "drift" if unbound else "verified",
            "sample": sample, "records": len(records),
            "bool_dv": len(bool_dv), "unbound": len(unbound), "kind": "read"}




def _import_root(path: str) -> str | None:
    """The source root a PYTHONPATH entry imports, or None when it names none.

    A release install imports from ``<release>/src`` and a checkout from its own
    root, so dropping a trailing ``src`` component yields the root either layout
    names. This matches :func:`mishe_tauftauf.wall_view._import_roots`, keeping
    the dashboard and the scan reading one root per service.
    """
    if not path:
        return None
    candidate = Path(path)
    return str(candidate.parent) if candidate.name == "src" else str(candidate)


def _service_import_roots(home: Path) -> tuple[list[str], str | None]:
    """Import roots the listed seed services actually run, with a failure reason.

    ``systemctl --user show`` reports the *effective* environment, so a drop-in
    overriding the base unit cannot hide: its value is the one systemd applies.
    """
    manifest = home / "health" / "services.json"
    try:
        units = json.loads(manifest.read_text())
    except (OSError, ValueError):
        return [], "service manifest unreadable"
    if not isinstance(units, list) or not units:
        return [], "service manifest empty"
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        result = subprocess.run(["systemctl", "--user", "show", *units,
                                 "-p", "Id,Environment"],
                                capture_output=True, text=True, timeout=5,
                                env=environment)
    except (OSError, subprocess.SubprocessError):
        return [], "systemctl unavailable"
    if result.returncode:
        return [], "systemctl failed"
    roots: list[str] = []
    seen: set[str] = set()
    for block in result.stdout.split("\n\n"):
        values = dict(row.split("=", 1) for row in block.splitlines() if "=" in row)
        for item in values.get("Environment", "").split():
            if not item.startswith("PYTHONPATH="):
                continue
            for component in item[len("PYTHONPATH="):].split(os.pathsep):
                root = _import_root(component)
                if root and root not in seen:
                    seen.add(root)
                    roots.append(root)
    return roots, None

def _active_site_units() -> tuple[list[str], str | None]:
    """Running ``mishe-*`` services in this user instance, with a failure reason.
    Every site's services share one systemd user bus, so a unit absent from a
    site's own manifest still runs here and can drift against that site's pin.
    """
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        result = subprocess.run(["systemctl", "--user", "list-units",
                                 "--type=service", "--no-legend", "--all"],
                                capture_output=True, text=True, timeout=5,
                                env=environment)
    except (OSError, subprocess.SubprocessError):
        return [], "systemctl unavailable"
    if result.returncode:
        return [], "systemctl failed"
    # ``list-units`` prints a fixed column table and ignores ``-p``, unlike
    # ``show``, so the state is read positionally rather than as key=value rows.
    units: list[str] = []
    seen: set[str] = set()
    for row in result.stdout.splitlines():
        columns = row.split()
        # ``list-units`` indents the unit column, so the prefix is matched after
        # the split rather than against the raw row.
        if len(columns) < 4 or not columns[0].startswith(SITE_UNIT_PREFIX):
            continue
        if columns[2] != "active" or columns[3] != "running":
            continue
        unit = columns[0]
        if not unit.endswith(".service") or unit in seen:
            continue
        seen.add(unit)
        units.append(unit)
    return units, None


def _loaded_site_units() -> tuple[list[str], str | None]:
    """Loaded non-template ``mishe-*`` services, whether running or timer-idle.

    Uses ``list-units --all`` (systemd's in-memory loaded set, ~0.05 s)
    rather than ``list-unit-files``, which rescans the unit directories on
    disk and cost ~2.5 s of every sample. A unit installed but never loaded
    imports nothing into the coverage comparison; once started it is loaded
    and appears. A template unit such as ``mishe-wake@.service`` must be
    left out: ``systemctl show`` rejects the whole batch when one name is a
    template.
    """
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        result = subprocess.run(["systemctl", "--user", "list-units",
                                 "--type=service", "--no-legend", "--all"],
                                capture_output=True, text=True, timeout=5,
                                env=environment)
    except (OSError, subprocess.SubprocessError):
        return [], "systemctl unavailable"
    if result.returncode:
        return [], "systemctl failed"
    return loaded_site_service_names(result.stdout, SITE_UNIT_PREFIX), None


def _pinned_root(home: Path, default: str) -> tuple[str | None, str | None]:
    """The root the runtime pin names, or None with a reason it could not.

    ``source_for`` refuses a dirty or SHA-mismatched tree because its
    callers execute code from it. This reader only parses the pinned
    ``discovery.py`` for its sensor ids, so a tree that cannot be executed
    safely can still serve as the baseline: an in-place pane update that
    dirties the pinned release (``tools/delivery_view.py``, 2026-12-14)
    must not blind the coverage comparison. Fall back to the directory
    the pin record itself names, then to ``runtime/current``.
    """
    home = Path(home)
    try:
        from .runtime_source import source_for
        return str(source_for(home, Path(default)).resolve()), None
    except (OSError, TypeError, ValueError, ImportError) as exc:
        failure = f"pin invalid: {exc}"
    for candidate in _pin_record_source(home), home / "runtime" / "current":
        if candidate is None:
            continue
        try:
            root = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if root.is_dir():
            return str(root), None
    return None, failure


def _pin_record_source(home: Path) -> Path | None:
    """The source directory the pin record names, without validating it."""
    try:
        data = _read_state_json(home / "health" / "runtime-release.json")
        source = data["source"]
    except (OSError, TypeError, ValueError, KeyError):
        return None
    return Path(source) if isinstance(source, str) and source else None


def _child_pids(pid: int) -> list[int]:
    """Direct children of `pid`, or empty when they cannot be listed."""
    try:
        result = subprocess.run(["ps", "--ppid", str(pid), "-o", "pid=", "--no-headers"],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode:
        return []
    return [int(line) for line in result.stdout.split() if line.strip().isdigit()]


UNIT_SHOW_TIMEOUT_S = 5
"""Deadline for one batched ``systemctl --user show`` of the loaded site units."""

UNIT_SHOW_BUDGET_S = 20
"""Total time one root read may spend retrying halves after a batch expires."""


def _unit_show(units: list[str], properties: str, environment: dict[str, str],
               deadline: float | None = None) -> str | None:
    """Stdout of one batched ``systemctl --user show``, or None when it cannot run.

    A batch that exceeds ``UNIT_SHOW_TIMEOUT_S`` is retried as its two halves
    while ``UNIT_SHOW_BUDGET_S`` remains: the batch's cost grows with the unit
    count and the host load, and on 2026-12-14 the 214-unit show took 0.4 s
    idle but 5-15 s under a loaded host, so one expired deadline returned no
    roots at all and ``sense.runtime.sensor-coverage`` read "no imported root
    to read" for a complete, healthy unit set. The deadline bounds the retry,
    so a loaded host may still lose the roots of units it could not read in
    time, but never all of them to one expired call.
    """
    if not units:
        return ""
    if deadline is None:
        deadline = time.monotonic() + UNIT_SHOW_BUDGET_S
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    command = ["systemctl", "--user", "show", *units, "-p", properties]
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=min(UNIT_SHOW_TIMEOUT_S, remaining),
                              env=environment)
    except subprocess.TimeoutExpired:
        if len(units) == 1:
            return None
        middle = len(units) // 2
        halves = [_unit_show(units[:middle], properties, environment, deadline),
                  _unit_show(units[middle:], properties, environment, deadline)]
        return "\n\n".join(half for half in halves if half is not None) or None
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def _unit_import_roots(units: list[str]) -> dict[str, str]:
    """The source root each named unit imports, keyed by unit.

    Prefer systemd's configured environment; if it does not name PYTHONPATH,
    inspect the live main process environment, then its direct children, so
    wrapper-exported roots count.
    """
    if not units:
        return {}
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    output = _unit_show(units, "Id,Environment,MainPID", environment)
    if output is None:
        return {}
    roots: dict[str, str] = {}
    fallback_roots: dict[str, tuple[int, str]] = {}
    for values in unit_blocks(output):
        unit = str(values.get("Id", ""))
        items = values.get("Environment", "").split()
        root_items = [item for item in items if item.startswith("PYTHONPATH=")]
        if not root_items:
            try:
                pid = int(values.get("MainPID", "0"))
                if pid <= 0:
                    continue
                proc_environment = Path(f"/proc/{pid}/environ").read_bytes()
            except (OSError, ValueError):
                continue
            root_items = [
                item.decode(errors="replace") for item in proc_environment.split(b"\0")
                if item.startswith(b"PYTHONPATH=")
            ]
            if root_items:
                for item in root_items:
                    for component in item[len("PYTHONPATH="):].split(os.pathsep):
                        root = _import_root(component)
                        if root:
                            fallback_roots[unit] = (pid, root)
                            break
                    if unit in fallback_roots:
                        break
            else:
                # A wrapper script exports PYTHONPATH to its children, not itself.
                # Check direct children for a wrapper-exported root.
                for child_pid in _child_pids(pid):
                    try:
                        child_environment = Path(f"/proc/{child_pid}/environ").read_bytes()
                    except OSError:
                        continue
                    child_items = [
                        item.decode(errors="replace") for item in child_environment.split(b"\0")
                        if item.startswith(b"PYTHONPATH=")
                    ]
                    if child_items:
                        for item in child_items:
                            for component in item[len("PYTHONPATH="):].split(os.pathsep):
                                root = _import_root(component)
                                if root:
                                    fallback_roots[unit] = (pid, root)
                                    break
                            if unit in fallback_roots:
                                break
                    if unit in fallback_roots:
                        break
            continue
        for item in root_items:
            for component in item[len("PYTHONPATH="):].split(os.pathsep):
                root = _import_root(component)
                if root:
                    roots[unit] = root
                    break
            if unit in roots:
                break
    if fallback_roots:
        current = _unit_show(list(fallback_roots), "Id,MainPID", environment)
        if current is not None:
            for values in unit_blocks(current):
                unit = str(values.get("Id", ""))
                candidate = fallback_roots.get(unit)
                try:
                    pid = int(values.get("MainPID", "0"))
                except ValueError:
                    continue
                if candidate is not None and pid == candidate[0]:
                    roots[unit] = candidate[1]
    return roots


EXEC_START_SCRIPT_LIMIT = 128 * 1024
"""Largest ExecStart script read when checking a foreign unit for a coupling."""


def _names_checkout(text: str, root: Path) -> bool:
    """Whether text names the checkout at root as a path or a quoted literal.

    A foreign launcher declares the coupling in its own text: an absolute
    ``<root>`` or ``<root>/src``, a home-relative ``~/<name>``/``$HOME/<name>``,
    or the name as a literal (``Path.home() / "mishe-tauftauf"``). The name is
    matched as a whole path component so a longer name sharing the prefix does
    not read as this checkout.
    """
    if not root.name:
        return False
    pattern = re.compile(
        r"(?:^|[\s\"'=:(,~/{$])" + re.escape(root.name) + r"(?=$|[\s\"'/.,:;)}])")
    return pattern.search(text) is not None


def _imports_checkout(root: str, checkout: Path) -> bool:
    """Whether an import root resolves to the checkout or a path inside it."""
    try:
        candidate = Path(root).resolve()
    except OSError:
        return False
    return candidate == checkout or checkout in candidate.parents


def _exec_start_files(value: str) -> list[Path]:
    """Existing files named as arguments by a ``systemctl show -p ExecStart`` value.

    systemd prints one ``{ path=… ; argv[]=… ; … }`` record per command. A wrapper
    is usually the argv element after the interpreter, but a direct ``path=``
    names one too, so both are candidates. Only existing files are returned; the
    interpreter is filtered later as a binary.
    """
    candidates: list[str] = []
    for match in re.finditer(r"path=(\S+)|argv\[\]=([^;]*)", value):
        if match.group(1) is not None:
            candidates.append(match.group(1))
        else:
            candidates.extend(match.group(2).split())
    files: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate.startswith("/") or candidate in seen:
            continue
        seen.add(candidate)
        path = Path(candidate)
        try:
            if path.is_file():
                files.append(path)
        except OSError:
            continue
    return files


def _unit_names_checkout(unit: str, root: Path) -> bool:
    """Whether a unit's ExecStart names this plant's checkout.

    A foreign launcher that runs ``-m mishe_tauftauf`` with
    ``PYTHONPATH=<checkout>/src`` names the checkout in its own text, so the
    coupling is declared there even when no live process carries the variable at
    scan time. The command line itself is checked for an inline reference and
    each named script is read; an ELF program is skipped, since the interpreter
    is a candidate but its bytes cannot declare a coupling.
    """
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        result = subprocess.run(["systemctl", "--user", "show", unit, "-p", "ExecStart"],
                                capture_output=True, text=True, timeout=5, env=environment)
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode:
        return False
    value = ""
    for row in result.stdout.splitlines():
        if row.startswith("ExecStart="):
            value = row[len("ExecStart="):]
            break
    if _names_checkout(value, root):
        return True
    for path in _exec_start_files(value):
        try:
            with path.open("rb") as handle:
                if handle.read(4).startswith(b"\x7fELF"):
                    continue
                handle.seek(0)
                raw = handle.read(EXEC_START_SCRIPT_LIMIT)
        except OSError:
            continue
        if _names_checkout(raw.decode("utf-8", "replace"), root):
            return True
    return False

def _unit_description(unit: str) -> str:
    """The unit's Description property, or empty when it cannot be read."""
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        result = subprocess.run(["systemctl", "--user", "show", unit, "-p", "Description"],
                                capture_output=True, text=True, timeout=5, env=environment)
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode:
        return ""
    for row in result.stdout.splitlines():
        if row.startswith("Description="):
            return row[len("Description="):]
    return ""


def _unit_declared_paths(unit: str) -> list[str] | None:
    """Absolute paths a unit's own declaration names, or None if unreadable.

    ``systemctl show`` reports the *effective* unit, so a drop-in overriding the
    base unit cannot hide a path. The rendered property text is decoded by the
    :mod:`mishe_tauftauf.unit_paths` boundary (Rust); a unit whose properties
    cannot be read is unjudgeable, which is different from a unit that declares
    no site path.
    """
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        result = subprocess.run(["systemctl", "--user", "show", unit,
                                 "-p", "ExecStart,WorkingDirectory,Environment"],
                                capture_output=True, text=True, timeout=5,
                                env=environment)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode:
        return None
    from .unit_paths import UnitPathsUnknown, declared_paths
    try:
        return declared_paths(result.stdout)
    except UnitPathsUnknown:
        return None



def _declares_site_path(path: str, site_roots: list[Path]) -> bool:
    """Whether one declared path lies inside a site's checkout or its home."""
    candidate = Path(path)
    return any(root == candidate or root in candidate.parents
               for root in site_roots)

SITE_PACKAGE = "mishe_tauftauf"
"""The Python package this plant's checkout installs.

The drift sense asks whether a unit couples to *this* plant's package, so the
name is a property of the plant, not of the directory its checkout happens to
live in: deriving it from the checkout's directory name would silently stop
detecting the coupling for a checkout named anything else.
"""

def _script_imports_site_package(unit: str) -> bool | None:
    """Whether the script a unit's ExecStart executes imports the site package.

    ``None`` when no executed script can be read or parsed, so the sensor
    cannot say whether the unit couples to the site: the unit then stays
    uninspectable. A script that imports no site package is a host tool
    beside the sites even when its file lives inside a site home, because
    the drift this sense catches runs through imports, not file location.
    """
    environment = os.environ.copy()
    environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        result = subprocess.run(["systemctl", "--user", "show", unit,
                                 "-p", "ExecStart"],
                                capture_output=True, text=True, timeout=5,
                                env=environment)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode:
        return None
    from .unit_paths import UnitPathsUnknown, declared_paths
    checked = False
    try:
        paths = declared_paths(result.stdout)
    except UnitPathsUnknown:
        return None
    for path in paths:
        candidate = Path(path)
        if not candidate.is_file():
            continue
        try:
            raw = candidate.read_bytes()
        except OSError:
            continue
        if candidate.suffix != ".py" and not (
                raw[:2] == b"#!" and b"python" in raw[:128]):
            continue
        checked = True
        try:
            tree = ast.parse(raw)
        except SyntaxError:
            return None
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    # A relative import resolves inside a package; the only
                    # packages in play are the site's.
                    return True
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name == SITE_PACKAGE or name[:len(SITE_PACKAGE) + 1] == SITE_PACKAGE + ".":
                    return True
    return False if checked else None
def _spawns_site_package(tree: ast.AST, package: str) -> bool:
    """Whether a parsed script runs ``-m <package>`` as a command argument.

    A wrapper couples to the site the same way an import does when it spawns
    ``python -m <package>`` as a child: the child carries the wrapper's
    PYTHONPATH, so the spawn is the coupling itself rather than a textual
    mention of the checkout.

    The command dialect is decoded in the spawn dialect boundary
    (:mod:`mishe_tauftauf.spawn_dialect`); this is the name the rest of
    discovery uses.
    """
    return spawns_site_package(tree, package)


def _script_spawns_site_package(unit: str, package: str) -> bool | None:
    """Whether the script a unit's ExecStart executes spawns the site package.

    ``None`` when no executed script can be read or parsed, so the sensor
    cannot say whether the unit couples through a spawned child. A readable
    script with no such spawn is ``False``: the unit runs whatever it runs
    without consuming the site package as a module.

    The wrapper's text and Python's command syntax are decoded in the spawn
    dialect boundary (:mod:`mishe_tauftauf.spawn_dialect`).
    """
    return script_spawns_site_package(unit, package)

def _foreign_checkout_consumers(units: list[str], root: Path) -> dict[str, str]:
    """Unattributed units whose ExecStart names this plant's checkout, by unit.

    A unit whose description names the checkout root is a plant-level service
    of this site, not a foreign consumer: the description is systemd's own
    attribution, so it outranks the script-text heuristic. A wrapper that
    spawns ``-m <package>`` is the other way around: the spawn is the coupling
    itself, so the unit is reported whatever its description says.
    """
    package = SITE_PACKAGE
    consumers: dict[str, str] = {}
    for unit in units:
        spawns = _script_spawns_site_package(unit, package)
        description = _unit_description(unit)
        if description and root.name in description and spawns is not True:
            continue
        if spawns is True or _unit_names_checkout(unit, root):
            consumers[unit] = str(root)
    return consumers




def _sensor_names(root: str) -> tuple[set[str], str | None]:
    """The ``sense.*`` ids a source root can emit, or None with a reason.

    Roots are directories, not imports, so the module is parsed rather than
    imported: a release with a syntax error reports the failure instead of
    poisoning this process's own namespace. A root names its package under
    ``src/``, the layout a release and a checkout share.

    Parsed bytes are cached per (path, mtime_ns, size): one scan reads the
    same root several times (service roots, the pin, the declared checkout),
    and the ~0.1 s parse of this 8k-line module was measured 97 times in one
    34-scan test run (profiled 2026-11-19). The cache is keyed by content
    identity, so edited bytes parse again; the returned set is shared and
    must be treated as immutable by callers (``_sensor_coverage`` only reads
    it).
    """
    module = Path(root) / "src" / "mishe_tauftauf" / "discovery.py"
    try:
        stat = module.stat()
    except OSError:
        return set(), "module unreadable"
    key = (str(module), stat.st_mtime_ns, stat.st_size)
    cached = _SENSOR_NAMES_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        source = module.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set(), "module unreadable"
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        result = (set(), f"module unparseable: {exc}")
        _SENSOR_NAMES_CACHE[key] = result
        return result
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            match = SENSOR_ID.match(node.value)
            if match:
                names.add(match.group(0))
    result = (names, None)
    _SENSOR_NAMES_CACHE[key] = result
    return result


def _sensor_coverage(home: Path, roots: list[str]) -> dict[str, object]:
    """Compare the sensors each imported root can emit with the pin's.

    Comparing import roots is blind once they agree, because a
    release can carry a source tree that silently drops or adds a sensor. A restart
    into such a release changes what the plant can observe with no other visible
    sign, so the emitted ids are counted per root and compared with the pin's.
    The pin is the reference rather than the previous sample: after the restart
    being caught, ``latest.json`` already lists the reduced set and would hide it.

    The coordinator's declared checkout root is exempt from the added direction
    only: it is declared to import the development checkout, which may lead the
    pin by a commit, so an extra sensor there is expected rather than drift. A
    sensor the checkout drops is still drift — the comparison caught exactly
    that regression on 2026-10-04.
    """
    if not roots:
        return {"id": "sense.runtime.sensor-coverage", "state": "unknown",
                "sample": "no imported root to read", "kind": "read"}
    per_root: dict[str, list[str]] = {}
    failures: dict[str, str] = {}
    for root in roots:
        names, failure = _sensor_names(root)
        if failure is None:
            per_root[root] = sorted(names)
        else:
            failures[root] = failure
    if failures and not per_root:
        reason = next(iter(failures.values()))
        return {"id": "sense.runtime.sensor-coverage", "state": "unknown",
                "sample": f"sensor set unreadable: {reason}", "kind": "read"}
    pinned, pin_failure = _pinned_root(home, str(Path(home).resolve().parent))
    baseline: set[str] = set()
    if pinned is not None:
        names, pin_module_failure = _sensor_names(pinned)
        baseline = set() if pin_module_failure is not None else names
        if pin_module_failure is not None:
            pin_failure = pin_failure or pin_module_failure
    declared = Path(home).resolve().parent
    missing = {root: sorted(baseline - set(names))
               for root, names in per_root.items() if baseline - set(names)}
    extra = {root: sorted(set(names) - baseline)
             for root, names in per_root.items()
             if set(names) - baseline
             and Path(root).resolve() != declared}
    state = "verified"
    parts = [", ".join(f"{Path(root).name}={len(names)}" for root, names in per_root.items())]
    if baseline:
        # The pin's sensor set is the ground truth. Without it, both directions of
        # the comparison are meaningless: every sensor a service has would read as
        # added, and every one it lacks as dropped.
        if missing:
            state = "drift"
            for root, names in sorted(missing.items()):
                parts.append(f"{Path(root).name} missing={','.join(names)}")
        for root, names in sorted(extra.items()):
            if state == "verified":
                state = "drift"
            parts.append(f"{Path(root).name} added={','.join(names)}")
    if failures:
        state = "drift"
        parts.append("unreadable=" + ",".join(sorted(failures)))
    if not baseline:
        state = "unknown" if state == "verified" else state
        parts.append(f"pin sensor set unreadable: {pin_failure}")
    return {"id": "sense.runtime.sensor-coverage", "state": state,
            "sample": " ".join(parts), "kind": "read",
            "identity": {"roots": per_root, "unreadable": failures,
                         "missing": missing, "extra": extra,
                         "pin": pinned if pin_failure is None else None}}


TOP_PAIN_ENTRY = re.compile(r"-m\s+mishe_tauftauf\.([A-Za-z_][A-Za-z0-9_]*)")
TOP_PAIN_PATH = re.compile(r"""PYTHONPATH=("[^"]*"|'[^']*'|[^\s'\";]+)""")
TOP_PAIN_HOME = re.compile(r"^\s*home=([^\s'\";]+)", re.MULTILINE)
TOP_PAIN_VAR = re.compile(r"\$\{home\}|\$home(?![A-Za-z0-9_])")
SITE_SCRIPT_PATH = re.compile(r"""\bsite\s*/\s*f?["']([A-Za-z0-9_.-]+\.py)["']""")
"""A Top Pain's reference to a script in its own site home."""

SITE_SCRIPT_IMPORT = re.compile(r"^\s*from\s+([A-Za-z_][A-Za-z0-9_]*)\s+import\s",
                                re.MULTILINE)
"""A ``from X import`` line whose target may be a site-home script."""

PANE_ROLE = re.compile(r"\bpain watch ([A-Za-z0-9_-]+)")
"""The role name a pane watcher runs, extracted from its start command."""




def _command_pythonpath(command: str) -> list[str]:
    """PYTHONPATH components a ``PYTHONPATH=`` assignment in ``command`` names."""
    declared = TOP_PAIN_PATH.search(command)
    if declared is None:
        return []
    value = declared.group(1)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value.split(os.pathsep)


def _conditional_export(text: str, match: re.Match) -> bool:
    """Whether a script's PYTHONPATH assignment may not decide the root.

    An assignment guarded by a shell conditional or joined by ``&&``/``||``,
    or one built from the inherited ``$PYTHONPATH``, does not name the
    renderer's effective root: the pane watcher's environment decides. Reading
    the text as the root would report a renderer the pin never governs as
    verified.
    """
    value = match.group(1)
    if "$PYTHONPATH" in value or "${PYTHONPATH" in value:
        return True
    line_start = text.rfind("\n", 0, match.start()) + 1
    prefix = text[line_start:match.start()]
    if re.search(r"\b(if|then|elif|else|case|while|until|for|do)\b|&&|\|\|", prefix):
        return True
    before = text[:line_start].rstrip()
    if before:
        previous = before.rsplit("\n", 1)[-1].strip()
        if re.search(r"\b(then|do|else)\s*$", previous) or \
                re.match(r"(if|case|while|until|for)\b", previous):
            return True
    return False


def _shell_home(value: str, script: str) -> str | None:
    """Expand a Top Pain's ``$home`` reference, or None when it stays unknown.

    The pane scripts assign ``home=<site home>`` and then export a PYTHONPATH
    built from it, so the literal text alone does not name a directory. An
    expansion this reader cannot resolve is reported rather than guessed.
    """
    match = TOP_PAIN_HOME.search(script)
    if match is not None:
        value = TOP_PAIN_VAR.sub(lambda _: match.group(1), value)
    return None if "$" in value else value


def _top_pain_roots(home: Path) -> tuple[list[tuple[str, str, str, str]], list[str], str | None]:
    """The (import root, entry module, source, role) each pane renderer runs.

    A Top Pain may export PYTHONPATH itself, which overrides the pin its pane
    watcher runs under, so its renderer imports a root no service manifest
    names. An export that is conditional or built from the inherited
    ``$PYTHONPATH`` does not name the effective root, so it is returned with
    the source "conditional". An export that names no usable root at all (an
    empty ``PYTHONPATH`` or a bare separator) is returned with the source
    "unresolvable": the script still runs a package module, but its effective
    root is unread. A renderer that does not export PYTHONPATH inherits its
    root from the pane watcher's environment; it is returned with an empty
    root and the source "inherited" so the caller can resolve the effective
    root. Only an executable Top Pain can render, so a file without the
    executable bit is ignored. The second value lists executable Top Pains
    that run no package module, so the sense shows its scope rather than only
    the renderers it covers. The role is the Top Pain script filename, matching
    the pane watcher's role name.
    """
    directory = home / "top-pains"
    if not directory.is_dir():
        return [], [], None
    found: list[tuple[str, str, str, str]] = []
    uncovered: list[str] = []
    seen: set[tuple[str, str, str, str]] = set()
    for path in sorted(directory.iterdir()):
        if not path.is_file() or not os.access(path, os.X_OK):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return [], [], f"top-pain {path.name} unreadable"
        entry = [match.group(1) for match in TOP_PAIN_ENTRY.finditer(text)]
        if not entry:
            uncovered.append(path.name)
            continue
        declared = TOP_PAIN_PATH.search(text)
        if declared is None:
            for module in entry:
                if ("", module, "inherited", path.name) not in seen:
                    seen.add(("", module, "inherited", path.name))
                    found.append(("", module, "inherited", path.name))
            continue
        if _conditional_export(text, declared):
            for module in entry:
                if ("", module, "conditional", path.name) not in seen:
                    seen.add(("", module, "conditional", path.name))
                    found.append(("", module, "conditional", path.name))
            continue
        value = declared.group(1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        value = _shell_home(value, text)
        if value is None:
            return [], [], f"top-pain {path.name} import root unresolvable"
        resolved = False
        for component in value.split(os.pathsep):
            root = _import_root(component)
            if not root:
                continue
            resolved = True
            for module in entry:
                if (root, module, "exported", path.name) not in seen:
                    seen.add((root, module, "exported", path.name))
                    found.append((root, module, "exported", path.name))
        if not resolved:
            # The export names no root the renderer can import from, yet the
            # script runs a package module. Report the role unread so it is
            # neither counted as covered nor dropped from the sense's scope.
            for module in entry:
                if ("", module, "unresolvable", path.name) not in seen:
                    seen.add(("", module, "unresolvable", path.name))
                    found.append(("", module, "unresolvable", path.name))
    return found, uncovered, None


def _package_imports(source: str) -> set[str]:
    """The package modules ``source`` imports, relative or absolute."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                if node.module:
                    names.add(node.module.split(".")[0])
                else:
                    names.update(alias.name.split(".")[0] for alias in node.names)
            elif node.module and node.module.split(".")[0] == "mishe_tauftauf":
                parts = node.module.split(".")
                if len(parts) > 1:
                    names.add(parts[1])
                else:
                    names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "mishe_tauftauf" and len(parts) > 1:
                    names.add(parts[1])
    return names


def _module_digests(package: Path, entry: str) -> dict[str, str | None]:
    """Every module in ``entry``'s import closure, as name -> sha256 (None absent).

    The walk stops at a module the root does not carry: its own imports cannot
    be read from there, and its absence is already the drift to report.
    """
    digests: dict[str, str | None] = {}
    stack = [entry]
    while stack:
        name = stack.pop()
        if name in digests:
            continue
        try:
            source = (package / f"{name}.py").read_bytes()
        except OSError:
            digests[name] = None
            continue
        digests[name] = hashlib.sha256(source).hexdigest()
        stack.extend(_package_imports(source.decode("utf-8", "replace")) - digests.keys())
    return digests


def _site_script_chain(text: str, home: Path) -> list[tuple[str, str]]:
    """Site-home scripts a Top Pain runs that themselves import package code.

    Follows one level of site-home script execution: ``site / "X.py"`` in a
    subprocess call and ``from X import`` where ``X.py`` exists in the site
    home. A script that imports ``mishe_tauftauf.*`` makes the Top Pain a
    package executor even though it names no ``-m mishe_tauftauf.X`` entry, so
    the module is reported and its closure hashed against the pin.
    """
    names = {match.group(1) for match in SITE_SCRIPT_PATH.finditer(text)}
    names.update(match.group(1) + ".py" for match in SITE_SCRIPT_IMPORT.finditer(text))
    chain: list[tuple[str, str]] = []
    for name in sorted(names):
        try:
            source = (home / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        chain.extend((name, module) for module in sorted(_package_imports(source)))
    return chain



def _format_age(delta: timedelta) -> str:
    """Human age for a commit waiting on a pin advance, e.g. ``1h20m``."""
    total = int(delta.total_seconds())
    if total < 0:
        return "unknown"
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m"



_SERVED_STALENESS_LIMIT = 64
"""Sense ids retained per staleness reading; the rest are counted, not listed."""

_SENSE_EMITTERS = ("discovery.py", "body_perception.py")
"""Modules that own ``sense.*`` id literals; all are scanned for staleness."""



_HEAD_REWIND_REFLOG_LIMIT = 200
"""Reflog entries read per scan: the window the dropped-commit count covers.

The count is a count *inside this window*, so the sample names the window: a
40-entry window covered about a week of this checkout's history and reported
one dropped commit where a 70-entry read showed four rewind events, which
read as "one rewind ever happened". The window bounds the work; it is not the
whole history, and the sample says which bound it used.
"""

_HEAD_REWIND_PATH_LIMIT = 12
"""Changed paths adjudicated per dropped commit; the per-commit cost bound.

Every dropped commit in the reflog window is adjudicated; the reflog window
bounds the commit count, so the sample's classified count equals the dropped
count. The per-path cap bounds each commit's work.
"""

_HEAD_REWIND_NAMED_PATH_LIMIT = 16
"""Needs-review and absent paths named per rewind reading; the rest are counted.

The counts say how many paths need a mind's judgment; the names say which
ones, so a reader can check each against its commit. The cap bounds the
dashboard-facing payload; ``named_paths_omitted`` says how many were not listed.
"""

_DISK_TREND_FLOOR_BYTES = 10 * 2**30
_DISK_TREND_NEAR_BYTES = 20 * 2**30
_DISK_TREND_FAST_DRAIN_PER_DAY = 10 * 2**30
_DISK_TREND_HORIZON_DAYS = 7
_DISK_TREND_MIN_SPAN_HOURS = 6

_DISK_TREND_SLOPE_WINDOWS_DAYS = (2, 5, 7, 14)
"""Windows whose drain rate is compared before a projection is published.

A projection built from one window is a statement about that window. These
windows disagree often -- a disk drained hard last week and filling since is
ordinary -- and a countdown taken from the disagreeing one sends a reader to
prune the wrong thing. The window a figure belongs to is named in the sample,
and the signs of all of them are published, so a reader can see the
disagreement instead of inheriting one window's number.
"""

_DISK_TREND_LEGS_WINDOW_DAYS = 7
"""The window the gross consume/reclaim legs are measured over.

The net figure hides traffic that cancels: consumption and reclaim can each be
several times the net, and the sign of the net is decided by when the last
cleanup ran. The legs are published beside the net over this one window so a
reader sees whether space was reclaimed or taken.
"""

_DISK_TREND_RECENT_WINDOWS_HOURS = (2, 6)

RESET_STASH_WINDOW_SECONDS = 2


def _reset_origin(
    resets: list[tuple[int, str]],
    stashes: list[tuple[int, str, str]],
) -> list[str]:
    """Label each ``reset: moving to HEAD`` by correlation with dangling stashes.

    ``resets`` is ``(epoch, head_before_reset)`` per reflog reset; ``stashes`` is
    ``(epoch, parent_sha, stash_sha)`` per dangling stash commit. A reset is a
    candidate match for a stash within +/-RESET_STASH_WINDOW_SECONDS whose parent
    is the HEAD the reset left. Labels, in reset order:

    - ``unexplained``: no candidate stash.
    - ``stash-internal``: exactly one candidate, that stash is a candidate for no
      other reset, and it shares the reset's exact second. ``git stash push`` writes
      its own ``reset: moving to HEAD`` at the stash's epoch, so an exact-second
      match is the stash's side effect, not a separate reset.
    - ``stash-correlated``: exactly one candidate, that stash is a candidate for no
      other reset, and it lies 1-2 seconds away (not the same second).
    - ``ambiguous``: several candidate stashes, or one stash shared by several
      resets. Ties are never settled by list order.

    Duplicate records of one stash are kept as a set of observations, never
    collapsed to the first one seen. Exact duplicates are one observation. A
    stash SHA recorded with conflicting ``(epoch, parent)`` metadata is
    contradictory producer evidence: any reset it could match is ``ambiguous``,
    and the label does not depend on the order of the input lists.

    This is correlation only, not a traced caller or cause.
    """
    observations: dict[str, set[tuple[int, str]]] = {}
    for epoch, parent, stash in stashes:
        observations.setdefault(stash, set()).add((epoch, parent))
    conflicting = {stash for stash, seen in observations.items() if len(seen) > 1}

    candidates: list[list[str]] = []
    claims: dict[str, int] = {}
    for reset_epoch, reset_head in resets:
        matched = sorted(
            stash
            for stash, seen in observations.items()
            if any(
                parent == reset_head
                and abs(epoch - reset_epoch) <= RESET_STASH_WINDOW_SECONDS
                for epoch, parent in seen
            )
        )
        candidates.append(matched)
        for stash in matched:
            claims[stash] = claims.get(stash, 0) + 1

    labels: list[str] = []
    for (reset_epoch, reset_head), matched in zip(resets, candidates):
        if not matched:
            labels.append("unexplained")
        elif any(stash in conflicting for stash in matched):
            labels.append("ambiguous")
        elif len(matched) == 1 and claims[matched[0]] == 1:
            exact = (reset_epoch, reset_head) in observations[matched[0]]
            labels.append("stash-internal" if exact else "stash-correlated")
        else:
            labels.append("ambiguous")
    return labels


def _live_reset_origins(checkout_root: Path) -> list[str] | None:
    """Read ``reset_origin`` labels for the live reflog, newest reset first.

    Reflog entries ``reset: moving to HEAD`` give ``(epoch, head)``: the reset's
    new HEAD equals the HEAD it left. Dangling stash commits come from
    ``fsck --unreachable --no-reflogs``; a stash is a commit whose subject is
    ``WIP on``/``On`` and whose first parent is the HEAD it was made on. The
    reflog and stash epochs are read in the same window, so a reader cannot
    mistake one for the other. Returns None when git cannot say.
    """
    def run(*args: str) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(["git", *args], capture_output=True, text=True,
                                  timeout=10, cwd=checkout_root)
        except (OSError, subprocess.TimeoutExpired):
            return None

    reflog = run("reflog", "--date=unix", "--format=%H|%gd|%gs",
                 "-n", str(_HEAD_REWIND_REFLOG_LIMIT))
    if reflog is None or reflog.returncode != 0:
        return None
    resets = decode_reflog_resets(reflog.stdout)
    if resets is None:
        return None
    if not resets:
        return []
    # Only the names of unreachable commits are read here (their messages and
    # parents are fetched by the ``git log`` below), so skip fsck's content
    # verification of reachable objects: --connectivity-only names the same
    # unreachable objects and cuts the walk from 6.0 s to 0.4 s on the live
    # 23-pack store.
    unreachable = run("fsck", "--unreachable", "--no-reflogs", "--no-progress",
                      "--connectivity-only")
    if unreachable is None or unreachable.returncode != 0:
        return None
    shas = decode_unreachable_commits(unreachable.stdout)
    if shas is None:
        return None
    stashes: list[tuple[int, str, str]] = []
    if shas:
        listed = run("log", "--no-walk=unsorted", "--format=%H|%P|%ct|%s", *shas)
        if listed is None or listed.returncode != 0:
            return None
        decoded = decode_stash_commits(listed.stdout)
        if decoded is None:
            return None
        stashes = decoded
    return _reset_origin(resets, stashes)


def _reverted_at_head(sha: str, path: str, reachable: set[str], run) -> bool | None:
    """True when a HEAD commit touching ``path`` reverts a HEAD-reachable commit carrying the same change.

    A dropped commit can be the pre-amend twin of a commit HEAD kept: the reflog
    keeps the twin (same tree, same parent, same per-path diff), HEAD keeps the
    amend, and a later revert names the amend. Such a path is absent from HEAD
    by an explicit, checkable decision, not by loss. The match needs both the
    named SHA on HEAD and an identical per-path diff; a revert that names no
    commit, or names one with a different diff, stays absent. None when git
    cannot say.
    """
    listing = run("log", "--format=%H%x00%B%x01", "HEAD", "--", path)
    if listing is None or listing.returncode != 0:
        return None
    wanted = run("show", "--format=", sha, "--", path)
    if wanted is None or wanted.returncode != 0 or not wanted.stdout:
        return False
    for named in proc_table.git_revert_named_shas(listing.stdout):
        if named not in reachable:
            continue
        twin = run("show", "--format=", named, "--", path)
        if twin is None or twin.returncode != 0:
            return None
        if twin.stdout == wanted.stdout:
            return True
    return False


def _rewrite_basis(parents: dict[str, str | None], reachable: set[str]) -> dict[str, int]:
    """Count dropped commits by how they left HEAD's line; a label, not a verdict.

    ``chain-unreachable``: the commit's parent is also off HEAD, so the commit
    left as part of a dropped chain, the shape a history rewrite leaves when it
    rebuilds a line. ``parent-reachable``: the parent is still on HEAD, so only
    this commit was replaced on a surviving base (an amend or single-commit
    rebase). ``root``: the commit has no parent. None of these says whether the
    bytes were sanitised or lost; the path classifier still decides that.
    """
    counts = {"chain-unreachable": 0, "parent-reachable": 0, "root": 0}
    for parent in parents.values():
        if parent is None:
            counts["root"] += 1
        elif parent in reachable:
            counts["parent-reachable"] += 1
        else:
            counts["chain-unreachable"] += 1
    return counts


_RESET_ORIGIN_LABELS = ("unexplained", "stash-internal", "stash-correlated", "ambiguous")


def _head_rewinds(home: Path) -> dict[str, object]:
    """The head-rewinds reading, plus correlation-only reset-origin labels.

    The labels say how each ``reset: moving to HEAD`` in the same reflog window
    correlates with a dangling stash. They are reported beside the reading and
    never feed its ``state``: a stash-explained reset is still a reset, and a
    reader must see the counts sum to the window's HEAD resets, not infer loss
    or cleanliness from them. ``reset_origin`` is None when git cannot say.
    """
    result = _head_rewinds_reading(home)
    labels = _live_reset_origins(Path(home).resolve().parent)
    if labels is None:
        origins = None
        tail = "reset-origins-in-window=unknown"
    else:
        origins = {label: labels.count(label) for label in _RESET_ORIGIN_LABELS}
        tail = (f"reset-origins-in-window={len(labels)} "
                + " ".join(f"reset-origin-{label}={origins[label]}"
                           for label in _RESET_ORIGIN_LABELS))
    return {**result, "sample": f"{result['sample']} {tail}", "reset_origin": origins}


def _disposition_tail(dispositioned: int, malformed: int, unreadable: bool,
                      any_records: bool) -> str:
    """Disposition counts appended to the reading; empty when no record exists.

    The suffix is conditional so a site with no records keeps the reading's
    sample exactly as it was before records existed.
    """
    if not (any_records or malformed or unreadable):
        return ""
    tail = f" dispositioned-paths={dispositioned} disposition-records-malformed={malformed}"
    return tail + (" disposition-records=unreadable" if unreadable else "")


def _head_rewinds_reading(home: Path) -> dict[str, object]:
    """Classify reflog-dropped commits' changed paths against HEAD's tree.

    A reset in the shared checkout drops the commits that were HEAD before it.
    When those bytes were re-committed the work survives and the drop is
    lossless; when they were not, the work is gone and a mind must notice.
    The discriminator is per path: ``git apply --check`` of the dropped
    commit's own hunk against HEAD's tree. Reverse-apply succeeds when the
    change is already present (lossless for that path), forward-apply when it
    is absent (a real loss candidate), and neither when the path was
    re-committed in a modified form. That third bucket is reported as its own
    verdict — it needs a mind's judgment, not a byte-level claim — and is
    never folded into "lossless".

    HEAD's tree is extracted to a temporary directory before any apply, so a
    peer's uncommitted edit in the shared checkout cannot make a lost change
    read as present. A git failure reads UNKNOWN rather than "nothing
    dropped": an unreadable reflog is not evidence that nothing was lost.

    The dropped-commit count covers a bounded reflog window and the sample
    names that window, because the count is a count *inside* it: a reader who
    saw "dropped=1" could not tell one rewind from a narrow window that
    stopped early. Every dropped commit in that window is adjudicated; each
    costs a patch check per changed path, bounded by ``_HEAD_REWIND_PATH_LIMIT``.
    The two units are named apart in the sample: the first counts commits,
    the rest count changed paths.

    Counting rule. ``dropped-commits`` is not a reset detector. It counts each
    distinct commit SHA in the HEAD reflog window (the last
    ``_HEAD_REWIND_REFLOG_LIMIT`` entries) that HEAD's ancestry no longer
    reaches. Any operation that leaves a commit off HEAD produces that: a reset,
    a branch switch away from a commit held only on another ref, a cherry-pick
    or amend (the pre-amend commit), or a rebase. The count therefore says
    "a commit left HEAD", not "work was lost". Loss is decided per path by the
    classification above, never by the count. The window is bounded by reflog
    retention: unreachable reflog entries are pruned after
    ``gc.reflogExpireUnreachable`` (30 days by default), so a count is a count
    inside that window and not a history of the checkout.
    """
    checkout_root = Path(home).resolve().parent
    unknown = {"id": "sense.repo.head-rewinds", "state": "unknown", "kind": "read"}
    # Records are read before git: an unreadable record directory leaves every
    # needs-review path unmatched, and that is said in the sample.
    loaded_records = head_rewind_dispositions.load(Path(home))
    if loaded_records is None:
        dispositions, records_malformed, records_unreadable = {}, 0, True
    else:
        dispositions, records_malformed = loaded_records
        records_unreadable = False

    def run(*args: str, timeout: float = 10, text: bool = True) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(["git", *args], capture_output=True, text=text,
                                  timeout=timeout, cwd=checkout_root)
        except (OSError, subprocess.TimeoutExpired):
            return None

    reflog = run("reflog", "--format=%H %gs", "-n", str(_HEAD_REWIND_REFLOG_LIMIT))
    if reflog is None or reflog.returncode != 0:
        return {**unknown, "sample": "reflog unreadable"}
    # Reachability is read once for the whole window instead of one
    # `merge-base --is-ancestor` per reflog entry: the per-entry call costs
    # a git process each, which at a 200-entry window is the dominant cost of
    # this reading. It also made a git failure read as "not an ancestor",
    # which counted a live commit as dropped; an unreadable ancestry now
    # leaves the whole reading UNKNOWN instead.
    ancestry = run("rev-list", "HEAD")
    if ancestry is None or ancestry.returncode != 0:
        return {**unknown, "sample": "HEAD ancestry unreadable"}
    reachable = proc_table.git_reachable_shas(ancestry.stdout)
    dropped: list[str] = []
    seen: set[str] = set()
    for sha, _message in proc_table.git_reflog_entries(reflog.stdout):
        if sha in seen:
            continue
        seen.add(sha)
        if sha in reachable:
            continue
        dropped.append(sha)
    if not dropped:
        return {"id": "sense.repo.head-rewinds", "state": "verified",
                "sample": (f"dropped-commits=0 of last-{_HEAD_REWIND_REFLOG_LIMIT}"
                           "-reflog-entries classified-commits=0 "
                           "dropped-ancestry-commits=0"),
                "dropped": 0, "classified_commits": 0,
                "dropped_ancestry_commits": 0, "lossless": 0,
                "needs_review": 0, "absent": 0,
                "needs_review_paths": [], "absent_paths": [],
                "dispositioned": 0, "dispositioned_paths": [],
                "disposition_records_malformed": records_malformed,
                "named_paths_omitted": 0,
                "reflog_window": _HEAD_REWIND_REFLOG_LIMIT, "kind": "read"}
    landed = _patch_landed(checkout_root, dropped)
    parent_read = run("rev-list", "--parents", "--no-walk=unsorted", *dropped)
    if parent_read is None or parent_read.returncode != 0:
        return {**unknown, "sample": "dropped-commit parents unreadable"}
    parents = proc_table.git_commit_parents(parent_read.stdout, dropped)
    if parents is None:
        return {**unknown, "sample": "dropped-commit parents unreadable"}
    # The dropped tips are the reflog's entries; their ancestors off HEAD are
    # the commits a rewrite really removed (a rebuilt line of N commits is one
    # reflog tip). Counted, not adjudicated: the per-tip classification above
    # still reads only the tips, so this count names the coverage gap.
    ancestry_read = run("rev-list", *dropped, "^HEAD") if dropped else None
    if dropped and (ancestry_read is None or ancestry_read.returncode != 0):
        return {**unknown, "sample": "dropped-ancestry unreadable"}
    dropped_ancestry = proc_table.git_ancestry_count(ancestry_read.stdout) if dropped else 0
    rewrite = _rewrite_basis(parents, reachable)
    archive = run("archive", "HEAD", timeout=30, text=False)
    if archive is None or archive.returncode != 0:
        return {**unknown, "sample": "HEAD tree unreadable"}
    def review_basis(sha: str, path: str) -> str | None:
        """Split a path that applies neither way; None when git cannot say.

        ``superseded``: a commit on HEAD after the dropped one touched the path,
        so the later history, not the dropped bytes, governs it. ``absent-at-head``:
        the path is gone from HEAD and no HEAD commit explains why. ``unexplained``:
        the path is present and nothing later explains the difference.
        """
        later = run("log", "--format=%H", f"{sha}..HEAD", "--", path)
        if later is None or later.returncode != 0:
            return None
        if later.stdout:
            return "superseded"
        present = run("cat-file", "-e", f"HEAD:{path}")
        if present is None:
            return None
        return "unexplained" if present.returncode == 0 else "absent-at-head"

    lossless = review = absent = preserved = detracked_local_only = reverted = 0
    dispositioned = 0
    dispositioned_names: list[dict[str, str]] = []
    review_names: list[dict[str, str]] = []
    absent_names: list[dict[str, str]] = []
    local_only_names: list[dict[str, str]] = []
    named_omitted = 0
    unexamined = partial_commits = 0
    basis_counts = {"superseded": 0, "absent-at-head": 0, "unexplained": 0}
    superseded_content = {"intact": 0, "rewritten": 0, "absent_lines": 0, "added_lines": 0}
    try:
        with tempfile.TemporaryDirectory() as td:
            with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:*") as tar:
                tar.extractall(Path(td), filter="data")
            tree = Path(td)
            for sha in dropped:
                names = run("diff-tree", "--no-commit-id", "--name-only", "-r", sha)
                if names is None or names.returncode != 0:
                    return {**unknown, "sample": f"changed paths unreadable: {sha[:7]}"}
                all_paths = proc_table.git_path_names(names.stdout)
                # Paths past the cap are never read: they are UNKNOWN coverage,
                # not verified lossless, so the commit is not fully classified.
                if len(all_paths) > _HEAD_REWIND_PATH_LIMIT:
                    unexamined += len(all_paths) - _HEAD_REWIND_PATH_LIMIT
                    partial_commits += 1
                for path in all_paths[:_HEAD_REWIND_PATH_LIMIT]:
                    patch = run("show", sha, "--", path)
                    if patch is None or patch.returncode != 0:
                        return {**unknown, "sample": f"patch unreadable: {sha[:7]}"}
                    if _applies(tree, patch.stdout, reverse=True):
                        lossless += 1
                        continue
                    disk = _detracked_disk_state(checkout_root, sha, path, tree, run)
                    if disk == "edited":
                        # Annotation, not a bucket: a de-tracked, ignored path whose on-disk
                        # bytes changed after de-tracking has no git copy of those edits.
                        # It still follows the buckets below (absent or needs-review), so
                        # the divergence is never cleared by this label.
                        detracked_local_only += 1
                        if len(local_only_names) < _HEAD_REWIND_NAMED_PATH_LIMIT:
                            local_only_names.append({"commit": sha[:12], "path": path})
                        else:
                            named_omitted += 1
                    if disk == "preserved":
                        # Intentional de-tracking, not loss: the bytes survive on disk.
                        preserved += 1
                    elif _applies(tree, patch.stdout, reverse=False):
                        revert_read = _reverted_at_head(sha, path, reachable, run)
                        if revert_read is None:
                            return {**unknown, "sample": f"revert history unreadable: {sha[:7]}"}
                        if revert_read:
                            reverted += 1
                            continue
                        absent += 1
                        if len(absent_names) < _HEAD_REWIND_NAMED_PATH_LIMIT:
                            absent_names.append({"commit": sha[:12], "path": path})
                        else:
                            named_omitted += 1
                    else:
                        # A matching record needs the dropped commit's blob for this path.
                        # The blob is read only when a record names this commit and path.
                        if dispositions and any(key[0] == sha and key[1] == path
                                                for key in dispositions):
                            blob = run("rev-parse", "--verify", "-q", f"{sha}:{path}")
                            if blob is not None and blob.returncode == 0:
                                key = (sha, path, head_rewind_dispositions.blob_id(blob.stdout))
                                if key in dispositions:
                                    dispositioned += 1
                                    if len(dispositioned_names) < _HEAD_REWIND_NAMED_PATH_LIMIT:
                                        dispositioned_names.append({"commit": sha[:12], "path": path})
                                    else:
                                        named_omitted += 1
                                    continue
                        review += 1
                        if len(review_names) < _HEAD_REWIND_NAMED_PATH_LIMIT:
                            review_names.append({"commit": sha[:12], "path": path})
                        else:
                            named_omitted += 1
                        basis = review_basis(sha, path)
                        if basis is None:
                            return {**unknown, "sample": f"path history unreadable: {sha[:7]}"}
                        basis_counts[basis] += 1
                        if basis == "superseded":
                            verdict, absent_lines, added_lines = _content_presence(
                                patch.stdout, tree, path)
                            superseded_content[verdict] += 1
                            superseded_content["absent_lines"] += absent_lines
                            superseded_content["added_lines"] += added_lines
    except (OSError, subprocess.TimeoutExpired):
        return {**unknown, "sample": "HEAD tree unreadable"}
    # The split explains needs-review paths; it does not clear them. A later
    # commit touching a path does not prove its content equivalent, so the
    # drift state and the needs-review count stay as they were.
    # Ancestors counted off HEAD beyond the classified tips were never examined:
    # a window with no drift but unclassified ancestry is coverage UNKNOWN, not
    # verified. Each dropped tip is itself an ancestor off HEAD, hence the subtraction.
    unclassified_ancestry = max(0, dropped_ancestry - len(dropped))
    # A recorded disposition explains a path; it does not clear the rewind. The
    # record is an author claim, so the reading stays drift while it exists.
    state = ("drift" if (review or absent or detracked_local_only or dispositioned)
             else ("unknown" if (unexamined or unclassified_ancestry
                                 or records_unreadable) else "verified"))
    classified = len(dropped) - partial_commits
    return {"id": "sense.repo.head-rewinds", "state": state,
            "sample": (f"dropped-commits={len(dropped)} of "
                       f"last-{_HEAD_REWIND_REFLOG_LIMIT}-reflog-entries "
                       f"classified-commits={classified} "
                       f"unexamined-paths={unexamined} "
                       f"lossless-paths={lossless} "
                       f"needs-review-paths={review} absent-paths={absent} "
                       f"reverted-at-head-paths={reverted} "
                       f"preserved-untracked-paths={preserved} "
                       f"detracked-local-only-paths={detracked_local_only} "
                       f"superseded-paths={basis_counts['superseded']} "
                       f"absent-at-head-paths={basis_counts['absent-at-head']} "
                       f"unexplained-paths={basis_counts['unexplained']} "
                       f"superseded-intact-paths={superseded_content['intact']} "
                       f"superseded-rewritten-paths={superseded_content['rewritten']} "
                       f"superseded-absent-lines={superseded_content['absent_lines']}"
                       f"/{superseded_content['added_lines']} "
                       "patch-landed-commits="
                       f"{'unknown' if landed is None else landed} "
                       f"rewrite-chain-unreachable-commits={rewrite['chain-unreachable']} "
                       f"rewrite-parent-reachable-commits={rewrite['parent-reachable']} "
                       f"rewrite-root-commits={rewrite['root']} "
                       f"dropped-ancestry-commits={dropped_ancestry}"
                       + _disposition_tail(dispositioned, records_malformed, records_unreadable,
                                           bool(dispositions))),
            "dropped": len(dropped), "classified_commits": classified,
            "dropped_ancestry_commits": dropped_ancestry,
            "unexamined_paths": unexamined, "patch_landed_commits": landed,
            "reflog_window": _HEAD_REWIND_REFLOG_LIMIT,
            "lossless": lossless,
            "needs_review": review, "absent": absent, "reverted_at_head": reverted,
            "needs_review_paths": review_names,
            "dispositioned": dispositioned,
            "dispositioned_paths": dispositioned_names,
            "disposition_records_malformed": records_malformed,
            "absent_paths": absent_names,
            "named_paths_omitted": named_omitted,
            "preserved_untracked": preserved,
            "detracked_local_only": detracked_local_only,
            "detracked_local_only_paths": local_only_names,
            "review_basis": basis_counts,
            "rewrite_basis": rewrite,
            "superseded_content": superseded_content, "kind": "read"}


def _detracked_disk_state(checkout_root: Path, sha: str, path: str, tree: Path, run) -> str:
    """Classify a path absent at HEAD that is ignored and untracked on disk.

    ``preserved``: every condition holds and the working-tree bytes equal the
    dropped commit's blob, so the absence is a deliberate de-tracking whose bytes
    survive. ``edited``: the same de-tracking holds (absent from HEAD and index,
    ignored, a regular file on disk) but the bytes differ from the dropped blob.
    ``other``: any git failure, a missing or symlinked file, or a path that is not
    a de-tracked ignored file. Neither ``preserved`` nor ``edited`` clears a path
    as lossless; they only name what survives on disk.
    """
    if os.path.lexists(tree / path):
        return "other"
    tracked = run("ls-files", "--", path)
    if tracked is None or tracked.returncode != 0 or tracked.stdout:
        return "other"
    ignored = run("check-ignore", "-q", "--", path)
    if ignored is None or ignored.returncode != 0:
        return "other"
    blob = run("cat-file", "blob", f"{sha}:{path}", text=False)
    if blob is None or blob.returncode != 0:
        return "other"
    on_disk = checkout_root / path
    if on_disk.is_symlink() or not on_disk.is_file():
        return "other"
    try:
        return "preserved" if on_disk.read_bytes() == blob.stdout else "edited"
    except OSError:
        return "other"


def _content_presence(patch: str, tree: Path, path: str) -> tuple[str, int, int]:
    """Whether a superseded path's dropped hunk survives in HEAD's file content.

    Returns ``(verdict, absent_lines, added_lines)``. ``intact``: the hunk has
    added lines and every one is a line of HEAD's file (a later edit kept the
    content). ``rewritten``: some added line is absent, the file is gone, or
    the hunk adds nothing -- a rewrite or a deletion that needs a reader. The
    line counts let a reader tell two stray lines in 225 from a rewrite of
    most of the hunk; no threshold is applied here. Exact stripped-line match
    is coarse: a reworded line counts as absent, so ``rewritten`` does not
    prove loss.
    """
    added = patch_text.added_lines(patch)
    try:
        head_lines = patch_text.stripped_lines((tree / path).read_text(errors="replace"))
    except (OSError, ValueError):
        head_lines = set()
    absent = sum(1 for line in added if line not in head_lines)
    verdict = "intact" if added and absent == 0 else "rewritten"
    return verdict, absent, len(added)


def _applies(tree: Path, patch: str, *, reverse: bool) -> bool:
    """Whether ``patch`` applies to ``tree``; a failed check is False, not an error."""
    args = ["git", "apply", "--check"] + (["-R"] if reverse else []) + ["-"]
    try:
        result = subprocess.run(args, input=patch, capture_output=True, text=True,
                                timeout=10, cwd=tree)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


_HEAD_REWIND_PATCH_WINDOW = 400
"""HEAD commits whose whole-commit patch-ids are compared with dropped commits."""


def _patch_ids(checkout_root: Path, *log_args: str) -> dict[str, str] | None:
    """Map commit sha to its whole-commit patch-id; None when git cannot say.

    One ``git log -p`` and one ``git patch-id`` process cover every commit the
    arguments select, so the cost does not grow with the commit count.
    """
    try:
        logged = subprocess.run(["git", "log", "--no-color", "-p", "--format=commit %H",
                                 *log_args], capture_output=True, text=True,
                                timeout=30, cwd=checkout_root)
        if logged.returncode != 0:
            return None
        ident = subprocess.run(["git", "patch-id", "--stable"], input=logged.stdout,
                               capture_output=True, text=True, timeout=30,
                               cwd=checkout_root)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if ident.returncode != 0:
        return None
    return patch_text.patch_ids(ident.stdout)


def _patch_landed(checkout_root: Path, dropped: list[str]) -> int | None:
    """Count dropped commits whose whole-commit patch-id HEAD's recent history carries.

    A report, not a verdict. A match means the same whole diff was committed
    again (a cherry-pick or a reword); it says nothing about whether HEAD still
    holds those bytes, and a partial cherry-pick does not match at all. It
    therefore never clears a path as lossless. A reverted re-land still
    matches here, which is why the byte-level apply check stays the only
    lossless authority. None when git cannot read either side.
    """
    wanted = _patch_ids(checkout_root, "--no-walk=unsorted", *dropped)
    head = _patch_ids(checkout_root, "-n", str(_HEAD_REWIND_PATCH_WINDOW), "HEAD")
    if wanted is None or head is None:
        return None
    head_ids = set(head.values())
    return sum(1 for sha in dropped if wanted.get(sha) in head_ids)


def _disk_trend(home: Path, now: datetime | None = None) -> dict[str, object]:
    """Derive a disk rate/floor verdict from the retained scan corpus.

    A level cannot distinguish "stable at 66 GiB" from "draining at 40 GiB/day,
    floor in 36 h". The retained discovery scan corpus already holds the series,
    so the rate is derivable with no new collector. UNKNOWN when the corpus has
    fewer than 2 samples or a span under 6 h.

    The rate is measured over several windows and the projection is published
    only when they agree on the direction of the trend. A countdown is a
    statement about the future built from one window's slope, and the windows
    disagree often enough that such a countdown sends a reader to prune the
    wrong thing; when they disagree the sample says ``floor=not-robust`` and
    publishes the signs instead, and the robust reason (a trailing-24h
    minimum below the near threshold) still carries the verdict on its own.
    The drain figure itself is a measurement over a named window and stays
    published, because a measured rate does not become untrue when another
    window disagrees with it. The net figure still hides its own traffic, so
    the gross legs (``consume=``/``reclaim=``) are published beside it over
    ``_DISK_TREND_LEGS_WINDOW_DAYS``: their difference is the net rate, and a
    reader can see that a small or negative net is cancelled traffic rather
    than a quiet disk.
    """
    current = datetime.now(timezone.utc) if now is None else now
    if now is not None and now.tzinfo is None:
        current = now.replace(tzinfo=timezone.utc)

    rows = read_scan_series(home, "sense.disk.free")
    if not rows:
        return {"id": "sense.disk.trend", "state": "unknown",
                "sample": "discovery corpus unavailable", "kind": "read"}

    if len(rows) < 2:
        return {"id": "sense.disk.trend", "state": "unknown",
                "sample": f"fewer than 2 verified disk.free samples (n={len(rows)})", "kind": "read"}

    span_h = (rows[-1][0] - rows[0][0]).total_seconds() / 3600.0
    if span_h < _DISK_TREND_MIN_SPAN_HOURS:
        return {"id": "sense.disk.trend", "state": "unknown",
                "sample": f"span {span_h:.1f}h under {_DISK_TREND_MIN_SPAN_HOURS}h", "kind": "read"}

    cutoff = current - timedelta(hours=24)
    recent = [b for t, b in rows if t >= cutoff]
    min24 = min(recent) if recent else rows[-1][1]

    # The drain rate is measured over several windows, because one window's
    # number is a statement about that window. Each window takes the newest
    # sample at or before its own cut-off as its anchor, so the windows share
    # the corpus and differ only in how far back they look.
    slopes: list[tuple[str, float]] = []
    legs_anchor: datetime | None = None
    for window in _DISK_TREND_SLOPE_WINDOWS_DAYS:
        older = [r for r in rows if r[0] <= current - timedelta(days=window)]
        if not older:
            continue
        anchor_at, anchor_bytes = older[-1]
        days = (rows[-1][0] - anchor_at).total_seconds() / 86400.0
        if days <= 0:
            continue
        slopes.append((f"{window}d", (anchor_bytes - rows[-1][1]) / days))
        if window == _DISK_TREND_LEGS_WINDOW_DAYS:
            legs_anchor = anchor_at
    if not slopes:
        # The corpus is shorter than the shortest window: the whole retained
        # span is the only window there is, and it is named by its own span
        # rather than by a window label it does not have.
        oldest_at, oldest_bytes = rows[0]
        days = (rows[-1][0] - oldest_at).total_seconds() / 86400.0
        if days > 0:
            slopes.append((f"span{days:.1f}d", (oldest_bytes - rows[-1][1]) / days))
            legs_anchor = oldest_at
    drain_window, drain = slopes[-1] if slopes else ("unknown", 0.0)
    for label, value in slopes:
        if label == "7d":
            drain_window, drain = label, value
            break

    consumed: float | None = None
    reclaimed: float | None = None
    if legs_anchor is not None:
        segment = [r for r in rows if r[0] >= legs_anchor]
        days = (segment[-1][0] - segment[0][0]).total_seconds() / 86400.0
        if days > 0 and len(segment) >= 2:
            deltas = [later - earlier for (_, earlier), (_, later) in zip(segment, segment[1:])]
            consumed = -sum(d for d in deltas if d < 0) / days
            reclaimed = sum(d for d in deltas if d > 0) / days

    def _sign(value: float) -> str:
        if value > 0:
            return "+"
        if value < 0:
            return "-"
        return "0"

    signs = [(label, _sign(value)) for label, value in slopes]
    # A projection is published only when the windows agree on the direction
    # of the trend. Disagreeing windows are the normal case for a disk that
    # was drained hard and has been filling since, and a countdown taken from
    # one of them is not a fact about the disk.
    # Short windows are published beside the long ones and gate the countdown
    # too: a disk that gained space in the last few hours is not, right now,
    # draining toward a floor, whatever the 2-14 day slopes say. The measured
    # drain and the trailing minimum are unchanged by this.
    recent_deltas: list[tuple[str, float]] = []
    for hours in _DISK_TREND_RECENT_WINDOWS_HOURS:
        anchor = [r for r in rows if r[0] <= rows[-1][0] - timedelta(hours=hours)]
        if anchor:
            recent_deltas.append((f"{hours}h", float(rows[-1][1] - anchor[-1][1])))
    # Only the shortest window gates the countdown: a longer window can still
    # straddle a recovered dip, and that is a past event, not a present gain.
    recent_agrees = not (recent_deltas and recent_deltas[0][1] > 0)

    projection_robust = (len(signs) >= 2
                         and len({sign for _label, sign in signs}) == 1
                         and signs[0][1] != "0"
                         and recent_agrees)

    # The countdown starts from the level now, not from the trailing minimum:
    # a past dip that has since recovered is a fact about the past, and a
    # floor countdown anchored on it reads "0.1 days" for a disk that is filling.
    current_bytes = rows[-1][1]
    days_to_floor = ((current_bytes - _DISK_TREND_FLOOR_BYTES) / drain) if drain > 0 else None

    reasons: list[str] = []
    if min24 < _DISK_TREND_NEAR_BYTES:
        reasons.append(f"trailing-24h minimum {min24 / 2**30:.1f} GiB below {_DISK_TREND_NEAR_BYTES / 2**30:.0f} GiB")
    if drain > _DISK_TREND_FAST_DRAIN_PER_DAY:
        reasons.append(f"net drain {drain / 2**30:.1f} GiB/day over the {drain_window} window above {_DISK_TREND_FAST_DRAIN_PER_DAY / 2**30:.0f} GiB/day")
    if days_to_floor is not None and days_to_floor < _DISK_TREND_HORIZON_DAYS and projection_robust:
        reasons.append(f"projected floor in {days_to_floor:.1f} days (< {_DISK_TREND_HORIZON_DAYS})")

    state = "drift" if reasons else "verified"
    parts = [f"min24={min24 / 2**30:.1f}GiB"]
    if slopes:
        parts.append(f"drain={drain / 2**30:.1f}GiB/day({drain_window})")
        if consumed is not None and reclaimed is not None:
            parts.append(f"consume={consumed / 2**30:.1f} reclaim={reclaimed / 2**30:.1f}GiB/day")
        parts.append("slopes=" + " ".join(f"{label}:{sign}" for label, sign in signs))
    else:
        parts.append("drain=unknown")
    if recent_deltas:
        parts.append("recent=" + " ".join(f"{label}:{value / 2**30:+.2f}GiB"
                                          for label, value in recent_deltas))
    if days_to_floor is not None:
        parts.append(f"floor={days_to_floor:.1f}d" if projection_robust
                     else "floor=not-robust")
    if reasons:
        parts.append("reasons=" + "|".join(reasons))
    sample = " ".join(parts)

    return {"id": "sense.disk.trend", "state": state, "sample": sample,
            "min24_bytes": min24, "drain_per_day": round(drain, 1),
            "drain_window": drain_window,
            "consume_per_day": None if consumed is None else round(consumed, 1),
            "reclaim_per_day": None if reclaimed is None else round(reclaimed, 1),
            "slope_windows": {label: round(value / 2**30, 2) for label, value in slopes},
            "projection_robust": projection_robust,
            "days_to_floor": (None if days_to_floor is None or not projection_robust
                              else round(days_to_floor, 2)),
            "unrobust_days_to_floor": (None if days_to_floor is None or projection_robust
                                       else round(days_to_floor, 2)),
            "recent_delta_gib": {label: round(value / 2**30, 2) for label, value in recent_deltas},
            "samples": len(rows), "span_hours": round(span_h, 2), "kind": "read"}

STALE_RESIDENT_LIMIT = 8
"""Resident rows retained in one stale-resident sample; the count stays exact."""



def _runtime_stale_resident_code(
    home: Path,
    *,
    proc_root: Path = Path("/proc"),
    cmdlines: dict[int, str] | None = None,
    cwds: dict[int, str | None] | None = None,
) -> dict[str, object]:
    """Resident processes still running code from a superseded release.

    A pin move does not restart a long-lived consumer: on 2026-12-14 the
    audio listener kept a pre-normalization GigaAM worker from release
    2efecf33 for hours after the pin passed e23f0b4ee, and only a manual
    restart healed it. ``checks/outer-pane-code.py`` covers tmux views;
    this reading covers every other resident. A process whose cmdline names
    ``releases/<sha>/<path>`` for a sha other than the pin is stale only
    when that file's bytes differ from the pin's copy (the same content
    test outer-pane-code uses), so an unchanged promotion never reads as
    drift. A resident whose cmdline names no release is read through its
    cwd instead: a shell loop sitting in an old release and running
    ``python tools/x.py`` names the release only there. Only refs under this
    site's own releases root count: another site on the same host has its
    own releases with overlapping shas, and reading its resident against
    this site's files made the reading UNKNOWN on 2026-12-15 (finest-tunes'
    ``delivery_check.py`` under a shared release sha this site never
    promoted). An unreadable pin, release root, process table, cwd of a
    script-running process or compared file reads UNKNOWN, never a clean
    count. Processes naming the pin, ``runtime/current``, another site's
    release, or no release are not residents of a release of this site.
    """
    sid = "sense.runtime.stale-resident-code"
    pin_path = home / "health" / "runtime-release.json"
    try:
        data = _read_state_json(pin_path)
    except (OSError, ValueError):
        return {"id": sid, "state": "unknown",
                "sample": "pin file unreadable", "kind": "read"}
    if data is None:
        return {"id": sid, "state": "unknown",
                "sample": "pin file unavailable", "kind": "read"}
    if not isinstance(data, dict):
        return {"id": sid, "state": "unknown",
                "sample": "pin record not an object", "kind": "read"}
    raw_pin = data.get("sha")
    pin = decode_commit_sha(raw_pin) if isinstance(raw_pin, str) else None
    if pin is None:
        return {"id": sid, "state": "unknown",
                "sample": "pin sha invalid", "kind": "read"}
    source = data.get("source")
    if not isinstance(source, str) or not source:
        return {"id": sid, "state": "unknown",
                "sample": "pin release source unnamed", "pin": pin, "kind": "read"}
    pin_dir = Path(source)
    if pin_dir.name != pin or not pin_dir.is_dir():
        return {"id": sid, "state": "unknown",
                "sample": f"pin={pin[:7]} release-source-invalid path={source}",
                "pin": pin, "source": source, "kind": "read"}
    releases_dir = pin_dir.parent
    if cmdlines is None:
        cmdlines = proc_table.proc_cmdlines(proc_root)
    if cwds is None:
        cwds = proc_table.proc_cwds(proc_root)
    if cmdlines is None or cwds is None:
        return {"id": sid, "state": "unknown",
                "sample": f"pin={pin[:7]} process table unreadable", "pin": pin,
                "kind": "read"}
    stale: list[str] = []
    unreadable = 0
    checked = 0
    digests: dict[tuple[str, str], str | None] = {}

    def _digest(release_sha: str, rel: str) -> str | None:
        key = (release_sha, rel)
        if key not in digests:
            path = releases_dir / release_sha / rel
            digests[key] = _file_digest(path) if qdigest_ok(path) else None
        return digests[key]

    for pid in sorted(cmdlines):
        refs: list[tuple[str, str]] | None = proc_table.release_script_refs(
            cmdlines[pid], releases_root=str(releases_dir))
        if not refs:
            refs = proc_table.cwd_script_refs(
                cmdlines[pid], cwds.get(pid), releases_root=str(releases_dir))
            if refs is None:
                unreadable += 1
                continue
        for sha, rel in refs:
            if sha == pin:
                continue
            checked += 1
            want = _digest(pin, rel)
            have = _digest(sha, rel)
            if want is None or have is None:
                unreadable += 1
            elif want != have:
                stale.append(f"pid={pid} release={sha[:7]} {rel}")
    if unreadable:
        return {"id": sid, "state": "unknown",
                "sample": (f"pin={pin[:7]} stale-resident-code unreadable={unreadable} "
                           f"checked={checked}; cannot tell"),
                "pin": pin, "checked": checked, "unreadable": unreadable,
                "stale": stale[:STALE_RESIDENT_LIMIT], "kind": "read"}
    state = "drift" if stale else "verified"
    return {"id": sid, "state": state,
            "sample": (f"pin={pin[:7]} stale={len(stale)} checked={checked}"
                       + (f" {'; '.join(stale[:STALE_RESIDENT_LIMIT])}" if stale else "")),
            "pin": pin, "checked": checked, "stale_count": len(stale),
            "stale": stale[:STALE_RESIDENT_LIMIT], "kind": "read"}


def qdigest_ok(path: Path) -> bool:
    """True when ``path`` is a readable regular file within the digest bound."""
    try:
        return path.is_file() and path.stat().st_size <= EVIDENCE_READ_CHUNK_BYTES * 64
    except OSError:
        return False


def _runtime_pin_lag(home: Path, now: datetime | None = None) -> dict[str, object]:
    """Count the commits between the runtime pin and the checkout HEAD.

    The pin names the bytes the services import; HEAD is the checkout the
    minds edit. The lag is how far the live code leads the pin, and the age
    is how long the oldest unactivated commit has waited. A pin that is not
    an ancestor of HEAD (a rebase or a foreign checkout) reads UNKNOWN, as
    does a missing pin file or a git failure: the lag cannot be computed, so
    it must not read as zero. ``pin == HEAD`` reads ``lag=0`` verified: the
    checkout is exactly the pinned state.

    The pin record also names the release directory the services import
    (``source``). A process whose PYTHONPATH names a missing release silently
    falls back to the checkout's editable install, so a real-syscall stat of
    that directory is part of the reading: an absent source reads UNKNOWN with
    the path named, even though the commit relation still computes. A record
    without a usable ``source`` string cannot be stat-ed and is reported as
    such rather than silently checked.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    pin_path = home / "health" / "runtime-release.json"
    if not pin_path.exists():
        return {"id": "sense.runtime.pin-lag", "state": "unknown",
                "sample": "pin file unavailable", "kind": "read"}
    try:
        data = json.loads(pin_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"id": "sense.runtime.pin-lag", "state": "unknown",
                "sample": "pin file unreadable", "kind": "read"}
    if not isinstance(data, dict):
        return {"id": "sense.runtime.pin-lag", "state": "unknown",
                "sample": "pin record not an object", "kind": "read"}
    pin = data.get("sha")
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{7,40}", pin):
        return {"id": "sense.runtime.pin-lag", "state": "unknown",
                "sample": "pin sha invalid", "kind": "read"}
    source = data.get("source")
    if not isinstance(source, str) or not source:
        return {"id": "sense.runtime.pin-lag", "state": "unknown",
                "sample": "pin release source unnamed", "pin": pin, "kind": "read"}
    if not Path(source).is_dir():
        return {"id": "sense.runtime.pin-lag", "state": "unknown",
                "sample": f"pin={pin[:7]} release-source-missing path={source}",
                "pin": pin, "source": source, "kind": "read"}
    checkout_root = Path(home).resolve().parent
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=2,
                              cwd=checkout_root)
        if head.returncode != 0:
            return {"id": "sense.runtime.pin-lag", "state": "unknown",
                    "sample": f"git error: {head.stderr.strip() or 'rev-parse failed'}",
                    "kind": "read"}
        head_sha = head.stdout.strip()
        if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
            return {"id": "sense.runtime.pin-lag", "state": "unknown",
                    "sample": "git error: malformed HEAD sha", "kind": "read"}
        if head_sha == pin:
            return {"id": "sense.runtime.pin-lag", "state": "verified",
                    "sample": f"pin={pin[:7]} head={head_sha[:7]} lag=0 stale_senses=0",
                    "pin": pin, "head": head_sha, "lag": 0, "stale_senses": 0,
                    "stale_sense_ids": [], "kind": "read"}
        ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", pin, head_sha],
                                  capture_output=True, text=True, timeout=2,
                                  cwd=checkout_root)
        if ancestor.returncode != 0:
            # Diverged or rewritten history: name the fork point and both
            # sides' counts so a 1-commit lag and a 1450-commit divergence
            # read differently. Stays UNKNOWN; a missing count is named, not guessed.
            return _pin_divergence(checkout_root, pin, head_sha)
        count = subprocess.run(["git", "rev-list", "--count", f"{pin}..{head_sha}"],
                               capture_output=True, text=True, timeout=2,
                               cwd=checkout_root)
        if count.returncode != 0:
            return {"id": "sense.runtime.pin-lag", "state": "unknown",
                    "sample": f"git error: {count.stderr.strip() or 'rev-list failed'}",
                    "pin": pin, "head": head_sha, "kind": "read"}
        lag = int(count.stdout.strip())
        age_str = "unknown"
        oldest = subprocess.run(["git", "log", "--format=%cI", f"{pin}..{head_sha}"],
                                capture_output=True, text=True, timeout=2,
                                cwd=checkout_root)
        if oldest.returncode == 0 and oldest.stdout.strip():
            oldest_time = oldest.stdout.strip().splitlines()[-1]
            try:
                oldest_dt = datetime.fromisoformat(oldest_time.replace("Z", "+00:00"))
                age_str = _format_age(now - oldest_dt)
            except ValueError:
                age_str = "unknown"
        stale_ids, stale_err = _served_staleness(checkout_root, pin, head_sha)
        if stale_err is not None:
            stale_sample = "stale_senses=unknown"
            stale_ids_field = None
        else:
            stale_sample = f"stale_senses={len(stale_ids)}"
            stale_ids_field = (stale_ids[:_SERVED_STALENESS_LIMIT]
                               if len(stale_ids) > _SERVED_STALENESS_LIMIT
                               else stale_ids)
        return {"id": "sense.runtime.pin-lag", "state": "verified",
                "sample": f"pin={pin[:7]} head={head_sha[:7]} lag={lag} age={age_str} {stale_sample}",
                "pin": pin, "head": head_sha, "lag": lag, "age": age_str,
                "stale_senses": len(stale_ids) if stale_err is None else None,
                "stale_sense_ids": stale_ids_field, "kind": "read"}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"id": "sense.runtime.pin-lag", "state": "unknown",
                "sample": f"git error: {exc}", "kind": "read"}


def _pin_divergence(checkout_root: Path, pin: str, head_sha: str) -> dict:
    """UNKNOWN reading for a pin that is not an ancestor of HEAD.

    Adds the merge-base and the pin-only / HEAD-only commit counts to the
    sample. Each git probe is independent: a failed probe is named as
    ``unavailable`` in the sample rather than dropped or guessed.
    """
    def _git(args: list[str]) -> str | None:
        try:
            proc = subprocess.run(["git", *args], capture_output=True, text=True,
                                  timeout=2, cwd=checkout_root)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return proc.stdout if proc.returncode == 0 else None

    base = decode_commit_sha(_git(["merge-base", pin, head_sha]) or "")
    base_short = base[:7] if base else None
    pin_only_n = decode_commit_count(_git(["rev-list", "--count", f"{head_sha}..{pin}"]) or "")
    head_only_n = decode_commit_count(_git(["rev-list", "--count", f"{pin}..{head_sha}"]) or "")
    sample = (f"pin not an ancestor of HEAD pin={pin[:7]} head={head_sha[:7]} "
              f"merge-base={base_short or 'unavailable'} "
              f"pin-only={pin_only_n if pin_only_n is not None else 'unavailable'} "
              f"head-only={head_only_n if head_only_n is not None else 'unavailable'}")
    return {"id": "sense.runtime.pin-lag", "state": "unknown", "sample": sample,
            "pin": pin, "head": head_sha, "merge_base": base_short,
            "pin_only": pin_only_n, "head_only": head_only_n, "kind": "read"}


def _served_staleness(checkout_root: Path, pin: str, head_sha: str) -> tuple[list[str], str | None]:
    """Count senses whose producing code changed between pin and HEAD.

    For each ``sense.*`` id literal in the checkout's emitters, find the
    innermost producing function (or the exact emitting statement when the
    id sits in the aggregator ``sample()``); when the id is a module-level
    constant, use the functions that reference it. Then run ``git log -L``
    for each unit's line range. Non-empty output means the unit changed after
    the served pin, so a served sample for that id may not reflect HEAD
    behaviour.

    Every module in ``_SENSE_EMITTERS`` is scanned, so a sense defined outside
    the discovery aggregator is still named when its producer changed.

    Returns ``(stale_ids, reason)``: the sorted stale sense ids, or an empty
    list with a reason string when staleness cannot be computed (git failure,
    unreadable emitter). The caller reports UNKNOWN when reason is non-None.
    """
    stale: set[str] = set()
    for name in _SENSE_EMITTERS:
        rel = f"src/mishe_tauftauf/{name}"
        source, err = _committed_source(checkout_root, rel, head_sha)
        if err is not None:
            return [], err
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            return [], f"emitter unparseable: {exc}"
        stale |= _emitter_stale_ids(tree, rel, pin, head_sha, checkout_root)
    return sorted(stale), None


def _committed_source(checkout_root: Path, rel: str, head_sha: str) -> tuple[str, str | None]:
    """The emitter bytes at ``head_sha``.

    ``git log -L`` traces committed line ranges, so the AST line numbers must
    come from the same revision: reading the worktree would shift them whenever
    the checkout is dirty and misattribute staleness.
    """
    try:
        shown = subprocess.run(["git", "show", f"{head_sha}:{rel}"],
                               capture_output=True, text=True, encoding="utf-8",
                               timeout=5, cwd=checkout_root)
    except (OSError, UnicodeDecodeError, _TimeoutExpired):
        return "", "emitter unreadable"
    if shown.returncode != 0:
        return "", "emitter unreadable"
    return shown.stdout, None


def _is_sense_id(value: str) -> bool:
    """Whether a string literal names a ``sense.*`` id."""
    return len(value) > 6 and value[:6] == "sense." and value.count(".") >= 2


def _emitter_stale_ids(tree: ast.AST, rel: str, pin: str, head_sha: str,
                       checkout_root: Path) -> set[str]:
    """Ids in one parsed emitter whose producing unit changed in ``pin..head``."""
    funcs = [n for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]

    def innermost(line: int):
        candidates = [f for f in funcs if f.lineno <= line <= f.end_lineno]
        return min(candidates, key=lambda f: f.end_lineno - f.lineno) if candidates else None

    def statement_range(func, line: int) -> tuple[int, int]:
        if func.name == "sample":
            for stmt in ast.walk(func):
                if (isinstance(stmt, ast.stmt)
                        and not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and stmt.lineno <= line <= stmt.end_lineno):
                    return (stmt.lineno, stmt.end_lineno)
        return (func.lineno, func.end_lineno)

    # A ``sense.*`` id may be a module-level constant (``SENSE_ID = "sense.…"``)
    # whose producers are the functions that reference it. Map each such
    # constant to those functions so the id is still attributed to real code.
    const_line: dict[str, int] = {}
    for stmt in tree.body:
        if (isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str) and _is_sense_id(stmt.value.value)):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    const_line[target.id] = stmt.value.lineno
    referenced: dict[str, set] = {name: set() for name in const_line}
    for func in funcs:
        for node in ast.walk(func):
            if isinstance(node, ast.Name) and node.id in referenced:
                referenced[node.id].add(func)
    line_to_const = {line: name for name, line in const_line.items()}

    def units_for(line: int) -> list[tuple[int, int]]:
        func = innermost(line)
        if func is not None:
            return [statement_range(func, line)]
        name = line_to_const.get(line)
        if name is None:
            return []
        return [(f.lineno, f.end_lineno) for f in referenced[name]]

    stale: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        sid = node.value
        if not _is_sense_id(sid):
            continue
        for start, end in units_for(node.lineno):
            try:
                log_result = subprocess.run(
                    ["git", "log", "--oneline", "-L",
                     f"{start},{end}:{rel}", f"{pin}..{head_sha}"],
                    capture_output=True, text=True, timeout=5, cwd=checkout_root)
                if log_result.returncode != 0:
                    continue
                if decode_git_log_lines(log_result.stdout):
                    stale.add(sid)
                    break
            except (OSError, _TimeoutExpired):
                continue
    return stale









def _coord_authorship_fog(home: Path, now: datetime | None = None) -> dict[str, object]:
    """Name dirty-tree bytes no wall or chat line claims, so landing stops guessing.

    Every uncommitted path is checked against two claim sources: a wall file
    naming the path, and a chat.log line naming it. A path claimed by neither
    is fog: no mind can land it without risking another author's work.
    State is drift when fog exists, verified when every dirty path is
    claimed, unknown when git or the tape is unreadable.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    checkout = Path(home).resolve().parent
    try:
        status = subprocess.run(["git", "status", "--short"], capture_output=True,
                                timeout=5, cwd=checkout)
        if status.returncode != 0:
            raise OSError("git status failed")
        dirty = proc_table.window_names(status.stdout)
    except (OSError, subprocess.TimeoutExpired):
        return {"id": "sense.coord.authorship-fog", "state": "unknown",
                "sample": "dirty set unreadable", "kind": "read"}
    if not dirty:
        return {"id": "sense.coord.authorship-fog", "state": "verified",
                "sample": "dirty=0 fog=0", "kind": "read", "dirty": 0, "fog": [], "claimed": []}
    walls_dir = Path(home) / "walls"
    wall_text = ""
    try:
        for path in walls_dir.glob("*.md"):
            try:
                wall_text += path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    except OSError:
        pass
    tape = _chat_tape_tail(Path(home) / "chat.log", 200000)
    # Exclude the sense's own publications from the claim source: the sense
    # publishes its fog paths in its sample, and on the next evaluation those
    # paths would read as "claimed" while the bytes are still unclaimed. The
    # tape's own line format is decoded in the coordination tape boundary
    # (:mod:`mishe_tauftauf.coord_tape`).
    claim_tape = tape_claim_source(tape)
    fog: list[str] = []
    claimed: list[str] = []
    for line in dirty:
        name = Path(line).name
        if name in wall_text or name in claim_tape:
            claimed.append(line)
        else:
            fog.append(line)
    state = "drift" if fog else "verified"
    return {"id": "sense.coord.authorship-fog", "state": state,
            "sample": f"dirty={len(dirty)} fog={len(fog)} " + ",".join(fog[:8]),
            "kind": "read", "dirty": len(dirty), "fog": fog, "claimed": claimed}

LANDING_GATE_SUITE = "tests/test_proc_table.py"
"""The kernel focused suite the landing gate runs, relative to the checkout.

Its presence is what makes the gate applicable. A linked site whose repo does
not carry the kernel suite cannot be gated by it: running the kernel's command
there fails on the missing interpreter (``env`` exits 127), which would name a
failing test that does not exist in that repo.
"""


def _repo_landing_block(home: Path) -> dict[str, object]:
    """Name what stops the dirty tree from landing, so a mind can unblock it.

    Two block classes: fog paths (no wall/chat claim — see authorship-fog) and
    test-gate state (whether the kernel focused suite passes on the working
    tree). The gate runs ``tests/test_proc_table.py`` from the checkout holding
    the site's repo with a hard timeout; a timeout or an unlaunchable runner
    reads ``gate=unknown``, never pass. The gate applies only where that suite
    exists: a linked site's repo does not carry it, so the kernel suite is not
    a landing block there and the sample names ``gate=absent``.
    State is drift when any block exists, verified when the tree is clean or
    every dirty path is claimed and the gate passes or does not apply.
    """
    fog_reading = _coord_authorship_fog(home)
    fog = fog_reading.get("fog", []) if isinstance(fog_reading.get("fog"), list) else []
    checkout = Path(home).resolve().parent
    applicable = (checkout / LANDING_GATE_SUITE).is_file()
    gate_ok: bool | None = None
    if applicable:
        try:
            gate = subprocess.run(
                ["env", "PYTHONPATH=src", ".venv/bin/pytest", "-q",
                 LANDING_GATE_SUITE, "-x", "--no-header"],
                capture_output=True, timeout=120, cwd=checkout)
            gate_ok = gate.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            gate_ok = None
    blocks: list[str] = []
    if fog:
        blocks.append(f"fog={len(fog)}")
    if gate_ok is False:
        blocks.append("gate=fail")
    elif applicable and gate_ok is None:
        blocks.append("gate=unknown")
    if not applicable:
        gate_label = "absent"
    elif gate_ok is None:
        gate_label = "unknown"
    else:
        gate_label = "pass" if gate_ok else "fail"
    state = "drift" if blocks else "verified"
    sample = (f"blocks=[{','.join(blocks) if blocks else 'none'}] "
              f"fogpaths={len(fog)} gate={gate_label}")
    return {"id": "sense.repo.landing-block", "state": state,
            "sample": sample, "kind": "read", "blocks": blocks, "fog": fog,
            "gate": gate_ok, "gate_applicable": applicable}

def _coord_gate_latency(home: Path, now: datetime | None = None, *,
                        disposition: dict[str, object] | None = None) -> dict[str, object]:
    """Age the oldest unanswered resolver routing, so stalls wake their owner.

    Reads the dm-disposition open set and reports the single oldest open DM
    with its target role and age: a resolver whose queue head is older than
    the maturity bound is the bottleneck, named explicitly. State is drift
    when any open DM is mature, verified when the queue is empty or all
    young, unknown when the tape is unreadable.

    ``disposition`` is an already-taken ``_coord_dm_disposition_age`` reading
    on the same tape. A scan passes it so the tape is parsed once for both
    readings; without it this reading takes its own.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    tape_path = Path(home) / "chat.log"
    # A verified disposition passed in carries the tape's readability and parse;
    # only read the tape ourselves when no disposition was supplied.
    if disposition is None:
        if not tape_path.exists():
            return {"id": "sense.coord.gate-latency", "state": "unknown",
                    "sample": "chat tape unavailable", "kind": "read"}
        disp = _coord_dm_disposition_age(home, now)
    else:
        disp = disposition if disposition is not None else _coord_dm_disposition_age(home, now)
    if disp.get("state") != "verified":
        return {"id": "sense.coord.gate-latency", "state": "unknown",
                "sample": f"disposition reading unavailable: {disp.get('sample', '')}",
                "kind": "read"}
    oldest = str(disp.get("oldest_open", ""))
    stall = int(disp.get("stall", 0))
    wall_live = cast(int, disp.get("wall_live", 0))
    effective_stall = max(0, stall - wall_live)
    state = "drift" if effective_stall else "verified"
    return {"id": "sense.coord.gate-latency", "state": state,
            "sample": f"stall={stall} wall_live={wall_live} oldest={oldest}",
            "kind": "read", "stall": stall, "wall_live": wall_live,
            "oldest_open": oldest}

def _repo_branch_inventory(home: Path) -> dict[str, object]:
    """Report the checkout's branch inventory against the main-only regime.

    The requirement is ``main`` as the sole branch kept in local Git and on
    GitHub. The reading covers local heads, the remote's heads, and registered
    worktrees. A worktree at a commit ``main`` cannot reach is non-main: one
    under ``.mishe-tauftauf/releases/`` is drift (releases are pinned from
    pushed ``main`` SHAs), one under ``.mishe-tauftauf/worktrees/`` is the
    sanctioned preservation area and is reported, and one elsewhere is drift —
    unique commits belong on ``main`` or in the preservation area. Uncommitted
    bytes in a non-release worktree are reported as ``dirty``. The shared
    checkout's untracked, non-ignored entries are named as ``strays``: a local
    note or evidence file written against a repo-root-relative path lands there
    rather than under the ignored site home, where a broad ``git add`` would
    commit it — the worktree's ``dirty`` name alone would hide which bytes. The
    state is unchanged by strays, as by ``dirty``: neither is itself a branch
    violation. State is ``unknown`` when the workspace is not a git repo or the
    remote cannot be read.

    A registered worktree whose directory is gone is named as **absent**
    rather than making the whole reading unknown: git marks such a worktree
    prunable, the bytes it would have held are gone with it, and one dead path
    must not hide the branch regime the reading exists to report. A worktree
    that is there and still cannot be read stays unknown — an unreadable
    worktree is a fault, an absent one is a fact.
    """
    checkout_root = Path(home).resolve().parent
    unknown = {"id": "sense.repo.branch-inventory", "state": "unknown", "kind": "read"}

    def run(*args: str, timeout: float = 10) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(["git", *args], capture_output=True, text=True,
                                  timeout=timeout, cwd=checkout_root)
        except (OSError, subprocess.TimeoutExpired):
            return None

    def unread(sample: str) -> dict[str, object]:
        return {**unknown, "sample": sample}

    probe = run("rev-parse", "--git-dir")
    if probe is None or probe.returncode != 0:
        return unread("not a git repo")
    local = run("for-each-ref", "--format=%(refname:short)", "refs/heads/")
    if local is None or local.returncode != 0:
        return unread("local refs unreadable")
    local_names = sorted(set(local.stdout.split()))
    extra = [name for name in local_names if name != "main"]
    remote = run("ls-remote", "--heads", "origin")
    if remote is None or remote.returncode != 0:
        return unread("remote heads unreadable")
    remote_names = sorted({line.split("\t", 1)[1][len("refs/heads/"):]
                           for line in remote.stdout.splitlines()
                           if "\t" in line
                           and line.split("\t", 1)[1].startswith("refs/heads/")})
    extra_remote = [name for name in remote_names if name != "main"]
    listing = run("worktree", "list", "--porcelain")
    if listing is None or listing.returncode != 0:
        return unread("worktree list unreadable")
    main_result = run("rev-parse", "main")
    if main_result is None or main_result.returncode != 0:
        return unread("main ref unreadable")
    main_sha = main_result.stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", main_sha):
        return unread("main ref unreadable")
    entries: list[tuple[str, str]] = []
    for block in listing.stdout.split("\n\n"):
        path = head = None
        for line in block.splitlines():
            if line.startswith("worktree "):
                path = line[len("worktree "):]
            elif line.startswith("HEAD "):
                head = line[len("HEAD "):].strip()
        if path is not None and head is not None and re.fullmatch(r"[0-9a-f]{40}", head):
            entries.append((path, head))
    site = Path(home).resolve()
    releases_area = site / "releases"
    sanctioned_area = site / "worktrees"

    def display(path: str) -> str:
        try:
            return str(Path(path).relative_to(site))
        except ValueError:
            return path

    nonmain_names: list[str] = []
    drift_names: list[str] = []
    for path, head in entries:
        if head == main_sha:
            continue
        count = run("rev-list", "--count", f"main..{head}")
        if count is None or count.returncode != 0:
            return unread(f"reachability unreadable: {display(path)}")
        ahead = count.stdout.strip()
        if not ahead.isdigit() or int(ahead) == 0:
            continue
        nonmain_names.append(display(path))
        root = Path(path)
        if releases_area in root.parents:
            # Releases are pinned from pushed main SHAs: a non-main commit there
            # is a delivery anomaly.
            drift_names.append(display(path))
        elif sanctioned_area not in root.parents:
            # Unique commits belong on main or in the preservation area.
            drift_names.append(display(path))
    dirty_names: list[str] = []
    strays: list[str] = []
    absent_names: list[str] = []
    for path, _head in entries:
        if releases_area in Path(path).parents:
            continue  # pinned release snapshots: their bytes are the pin's business
        if not Path(path).is_dir():
            # A registered worktree whose directory is gone is absent, not
            # unreadable: git marks it prunable and the bytes it would have
            # held are gone with it. Reading it as unreadable made the whole
            # inventory UNKNOWN for one dead path, which hid every other fact
            # the reading measures — the branch regime, the dirty bytes, the
            # strays. The absence is named here instead of swallowing the
            # reading; a worktree that IS there and still cannot be read stays
            # UNKNOWN below.
            absent_names.append(display(path))
            continue
        status = run("-C", path, "status", "--porcelain", "-z")
        if status is None or status.returncode != 0:
            return unread(f"worktree status unreadable: {display(path)}")
        if status.stdout.strip():
            dirty_names.append(display(path))
        if Path(path).resolve() == checkout_root:
            # Untracked, non-ignored entries in the shared checkout. A local
            # note or evidence file written against a repo-root-relative path
            # lands here; `dirty` names the worktree but not the hazard, and a
            # broad ``git add`` would commit it. The site's own artifacts and
            # notes live under the ignored home, so anything untracked here is
            # a stray the reader should see named. ``-z`` suppresses git's
            # C-quoting, so a name with a space or a non-ASCII byte is reported
            # as itself; the field sits before the long name lists because the
            # pane truncates the sample.
            strays = sorted(entry[3:] for entry in status.stdout.split("\0")
                            if entry.startswith("?? "))
    parts = [f"local={len(local_names)}"]
    parts.append("extra=" + (",".join(extra) if extra else "none"))
    parts.append(f"remote={len(remote_names)}")
    parts.append("extra_remote=" + (",".join(extra_remote) if extra_remote else "none"))
    parts.append(f"worktrees={len(entries)}")
    parts.append(f"nonmain={len(nonmain_names)}")
    parts.append(f"dirty={len(dirty_names)}")
    parts.append(f"absent={len(absent_names)}")
    parts.append("strays=" + (",".join(strays[:3]) if strays else "none"))
    if len(strays) > 3:
        parts.append(f"strays_more=+{len(strays) - 3}")
    parts.append("nonmain_names=" + (",".join(nonmain_names[:3]) if nonmain_names else "none"))
    if len(nonmain_names) > 3:
        parts.append(f"nonmain_more=+{len(nonmain_names) - 3}")
    parts.append("dirty_names=" + (",".join(dirty_names[:3]) if dirty_names else "none"))
    if len(dirty_names) > 3:
        parts.append(f"dirty_more=+{len(dirty_names) - 3}")
    parts.append("absent_names=" + (",".join(absent_names[:3]) if absent_names else "none"))
    if len(absent_names) > 3:
        parts.append(f"absent_more=+{len(absent_names) - 3}")
    state = "drift" if extra or extra_remote or drift_names else "verified"
    return {"id": "sense.repo.branch-inventory",
            "state": state, "sample": " ".join(parts), "kind": "read",
            "local": local_names, "extra": extra, "remote": remote_names,
            "extra_remote": extra_remote, "worktrees": len(entries),
            "nonmain": len(nonmain_names), "dirty": len(dirty_names),
            "nonmain_names": nonmain_names, "dirty_names": dirty_names,
            "strays": strays,
            "absent": absent_names,
            "drift": drift_names}

_RELEASE_RETENTION_KEEP = 8
"""Unreferenced release worktrees kept beyond the live set before the reading reads
drift. ``coordination/site_sync.py`` creates one per green SHA applied to a linked
site and removes none, so a bounded keep is provenance and rollback while an
unbounded set is a leak; the prune is genome's lane, this reading is its detector."""

_RELEASE_RETENTION_MAX_BYTES = 2 * 2**30
"""Byte ceiling on the whole ``releases`` tree, so a plant that keeps few but large
releases still reads drift."""

_RELEASE_RETENTION_GROWTH_WINDOW_DAYS = 7
"""Trailing window for the created-release count reported as growth evidence."""

_RELEASE_TREE_MAX_ENTRIES = 200_000
"""Files the byte walk may visit before it gives up and reads the total as unknown."""
"""Trailing window for the created-release count reported as growth evidence."""


def _referenced_release_names(unit_root: Path | None = None) -> set[str]:
    """Release shas referenced by a live process environment or an installed unit.

    A live process names its release in ``PYTHONPATH``; an installed unit names it
    in ``Environment``, and ``systemctl show`` exposes only running units, so the
    unit *files* are read for a configured-but-stopped pin. Only a full 40-hex name
    is returned: a placeholder such as ``releases/0`` is not a release. An
    unreadable source contributes nothing, so an empty set means nothing was read,
    never that no release is referenced.
    """
    refs: set[str] = set()
    try:
        for pid_dir in os.scandir("/proc"):
            if not pid_dir.name.isdigit():
                continue
            try:
                blob = Path(f"/proc/{pid_dir.name}/environ").read_bytes()
            except (OSError, ValueError):
                continue
            refs.update(proc_table.release_names(blob))
    except OSError:
        pass
    if unit_root is None:
        unit_root = Path.home() / ".config" / "systemd" / "user"
    if unit_root.is_dir():
        for path in list(unit_root.rglob("*.service")) + list(unit_root.rglob("*.conf")):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            refs.update(proc_table.release_names(text))
    return refs


def _pointer_release_names(home: Path) -> set[str]:
    """The release ``runtime/current`` resolves to. Units and the wrapper name that stable path, not a sha, so it is the release in use."""
    try:
        return set(proc_table.release_names(str((Path(home) / "runtime" / "current").resolve())))
    except OSError:
        return set()


def _release_tree_bytes(root: Path, *, ceiling: int | None = None,
                        max_entries: int = _RELEASE_TREE_MAX_ENTRIES) -> int | None:
    """Total apparent size of ``root`` in bytes, or None when it cannot be measured.

    The walk is bounded so the scan never reads a whole worktree forest on the
    IO path: it stops as soon as the running total exceeds ``ceiling`` (a partial
    total above the ceiling already proves the ceiling is exceeded, so the caller
    gets that lower bound and treats it as ``>=``), and it stops with None after
    ``max_entries`` names visited without either a complete total or proof of
    exceedance. An unreadable directory or file makes the total unmeasured; a
    partial count cannot establish that the complete tree is below the byte
    ceiling.
    """
    total = 0
    visited = 0

    def onerror(error: OSError) -> None:
        raise error

    try:
        for dirpath, _dirnames, filenames in os.walk(root, onerror=onerror):
            # Directories count toward the cap too: a worktree forest of many
            # empty or near-empty directories otherwise walks without bound.
            visited += 1
            if visited > max_entries:
                return None
            for name in filenames:
                visited += 1
                if visited > max_entries:
                    return None
                total += os.lstat(os.path.join(dirpath, name)).st_size
                if ceiling is not None and total > ceiling:
                    return total
    except OSError:
        return None
    return total


def _repo_release_retention(home: Path, now: datetime | None = None) -> dict[str, object]:
    """Report the plant-owned release-worktree accumulation against a retention bound.

    ``coordination/site_sync.py::_release_source`` creates one detached worktree at
    ``releases/<sha>`` per green SHA applied to a linked site (and the core pin is
    expressed the same way) and nothing in the repo removes it. ``branch-inventory``
    reports the worktree count as a level, which cannot show that the level is an
    unbounded leak: 371 unreferenced releases and 1.3 GiB of plant-owned bytes read
    reports the oldest unreferenced age and the trailing-window creation count, and
    reads drift when the unreferenced set exceeds the retention bound
    (``_RELEASE_RETENTION_KEEP`` newest, plus a bytes ceiling). Releases held for a
    pending asynchronous review (``disk_budget._pending_review_release_names``) are
    referenced, not reclaimable: the prune protects them and their retry runs from
    transient timers this reading cannot see in installed unit files, so counting
    them here would report drift the prune can never act on. For the same reason the
    bytes ceiling is read over the reclaimable worktrees alone, not the whole store:
    on 2026-12-15 the store was 3.61 GiB with 3.34 GiB in 84 held-or-live trees, 0.23
    GiB in the 8 reclaimable ones and 0.04 GiB legacy, so a whole-store total read
    drift with an empty over set and nothing the prune could remove for days. Legacy
    (non-worktree) entries are named separately and never counted: they are an owner
    decision, as ``release_retention`` says. An unreadable pending-review ledger
    reads UNKNOWN rather than undercounting the holds.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    site = Path(home).resolve()
    releases = site / "releases"
    unknown = {"id": "sense.repo.release-retention", "state": "unknown", "kind": "read"}
    if not releases.is_dir():
        return {**unknown, "sample": "releases directory absent"}

    def age_days(path: Path) -> float | None:
        try:
            return (now.timestamp() - path.stat().st_mtime) / 86400.0
        except OSError:
            return None

    referenced = _referenced_release_names() | _pointer_release_names(home)
    try:
        from . import disk_budget
        held_names = disk_budget._pending_review_release_names(site)
    except Exception as exc:
        return {**unknown, "sample": f"pending-review ledger unreadable: {exc}"}
    try:
        entries = sorted(p for p in releases.iterdir() if p.is_dir())
    except OSError:
        return {**unknown, "sample": "releases directory unreadable"}
    worktrees = [p for p in entries if (p / ".git").exists()]
    held = [p for p in worktrees if p.name in held_names]
    referenced |= held_names
    live = [p for p in worktrees if p.name in referenced]
    reclaimable = [p for p in worktrees if p.name not in referenced]
    legacy = [p for p in entries if not (p / ".git").exists()]
    newest = sorted(reclaimable, key=lambda p: (age_days(p) is None, age_days(p) or 0.0))
    kept = newest[:_RELEASE_RETENTION_KEEP]
    over = newest[_RELEASE_RETENTION_KEEP:]
    oldest = age_days(newest[-1]) if newest else None
    cutoff = now.timestamp() - _RELEASE_RETENTION_GROWTH_WINDOW_DAYS * 86400.0
    created = 0
    for path in worktrees:
        try:
            if path.stat().st_mtime >= cutoff:
                created += 1
        except OSError:
            continue
    reclaimable_bytes = 0
    bytes_unread = False
    for path in reclaimable:
        size = _release_tree_bytes(path, ceiling=_RELEASE_RETENTION_MAX_BYTES - reclaimable_bytes)
        if size is None:
            bytes_unread = True
            break
        reclaimable_bytes += size

    reasons: list[str] = []
    if over:
        reasons.append(f"{len(over)} unreferenced releases beyond keep={_RELEASE_RETENTION_KEEP}")
    if not bytes_unread and reclaimable_bytes > _RELEASE_RETENTION_MAX_BYTES:
        reasons.append(f"{reclaimable_bytes / 2**30:.1f} GiB reclaimable exceeds "
                       f"{_RELEASE_RETENTION_MAX_BYTES / 2**30:.0f} GiB")
    state = "drift" if reasons else "unknown" if bytes_unread else "verified"
    oldest_text = "none" if oldest is None else f"{oldest:.1f}d"
    bounded = not bytes_unread and reclaimable_bytes > _RELEASE_RETENTION_MAX_BYTES
    bytes_text = ("unread" if bytes_unread
                  else f"{'>=' if bounded else ''}{reclaimable_bytes / 2**30:.2f}GiB")
    sample = (f"worktrees={len(worktrees)} live={len(live)} reclaimable={len(reclaimable)} "
              f"held={len(held)} "
              f"legacy={len(legacy)} kept={len(kept)} over={len(over)} "
              f"oldest={oldest_text} "
              f"created{_RELEASE_RETENTION_GROWTH_WINDOW_DAYS}d={created} "
              f"bytes={bytes_text}")
    if reasons:
        sample += " reasons=" + "|".join(reasons)
    return {"id": "sense.repo.release-retention", "state": state, "sample": sample,
            "kind": "read", "worktrees": len(worktrees), "live": len(live),
            "reclaimable": len(reclaimable), "held": len(held),
            "held_names": sorted(p.name for p in held)[:5], "legacy": len(legacy),
            "kept": len(kept), "over": len(over),
            "oldest_days": None if oldest is None else round(oldest, 2),
            "created_recent": created, "bytes": None if bytes_unread else reclaimable_bytes,
            "live_names": sorted(p.name for p in live),
            "reclaimable_names": sorted(p.name for p in reclaimable)[:5],
            "reasons": reasons}


GIT_LOCK_STALE_AGE_S = 60
"""Age beyond which an unheld index lock is stale on its own terms. Git writes
the new index and renames it over the old one within milliseconds, so a lock
older than this that no live process holds is not an in-flight write. The floor
keeps a commit that started a moment ago from reading as stale."""

GIT_INDEX_LOCK_VALIDITY_S = 60
"""Validity of this reading for the consumer's decision ("can this checkout
commit right now?"). The lock's presence changes in milliseconds and a stale
sample would answer that question wrongly, so the reading is valid for one
producer cycle and no longer."""


def _live_git_process_count(proc_root: Path) -> int:
    """Count live Git processes, or -1 when the process table cannot be read.

    Only ``/proc/<pid>/comm`` is read, so a count is exact for the sample and a
    ``-1`` says the table was unreadable rather than that no Git is running.
    """
    count = 0
    try:
        with os.scandir(proc_root) as scan:
            for entry in scan:
                if not entry.name.isdigit():
                    continue
                try:
                    comm = Path(entry.path, "comm").read_bytes()
                except (OSError, ValueError):
                    continue
                if comm in (b"git", b"git\n", b"git-lfs", b"git-lfs\n"):
                    count += 1
    except OSError:
        return -1
    return count


def _lock_holder_count(proc_root: Path, lock: Path) -> int:
    """Count live processes holding the lock file open, or -1 when unreadable.

    A process that has the lock open is the one that created it: Git keeps the
    descriptor while it writes the new index. A lock with no holder was left by
    a process that died. The scan reads only ``/proc/<pid>/fd``, so a count of
    zero means exactly "no live process holds this file open" and nothing more
    about who created it.
    """
    target = str(lock)
    holders = 0
    try:
        with os.scandir(proc_root) as scan:
            for entry in scan:
                if not entry.name.isdigit():
                    continue
                try:
                    with os.scandir(Path(entry.path, "fd")) as fds:
                        for fd in fds:
                            try:
                                if os.readlink(fd.path) == target:
                                    holders += 1
                                    break
                            except OSError:
                                continue
                except OSError:
                    continue
    except OSError:
        return -1
    return holders


def _staged_path_count(checkout: Path) -> int | None:
    """Number of paths staged in the checkout's index, or None when unreadable.

    The count is what makes a lock removal safe to consider: removing a lock
    while a peer has staged work does not lose that work, but a lock that
    outlives its writer blocks the commit that would have recorded it, so the
    consumer needs the staged set named beside the lock. The read is a
    ``--no-optional-locks`` diff, so it never writes the index and never
    creates a lock of its own.
    """
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "diff", "--cached", "--name-only"],
            capture_output=True, cwd=checkout, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.count(b"\n")


def _repo_git_index_lock(home: Path, now: float | None = None,
                         proc_root: Path | None = None) -> dict[str, object]:
    """Report the checkout's Git index lock: a delivery hazard with a known shape.

    While ``.git/index.lock`` exists, every ``git add`` and ``git commit`` in
    the checkout fails, so no mind can record a commit; ``git push`` still
    works because it touches refs, not the index, which is why the tape keeps
    moving while the checkout cannot record anything. A crashed Git process
    leaves the lock behind with no process holding it, and the checkout then
    stays blocked for as long as nobody removes it. On 2026-10-22 this plant
    lost two hours of commits to exactly that, and no reading named it.

    The reading separates three states that look alike from the outside: no
    lock (the checkout can commit), a lock held by a live process (a commit in
    flight, which ends on its own), and a lock no live process holds (the
    crashed-writer case, which does not end on its own). Only the last is
    ``stale``, and it is reported with its age, its size, and the number of
    staged paths, so the consumer can see both that the block is real and
    whether a peer's staged work is waiting behind it.

    The holder count reads ``/proc/<pid>/fd`` and the process count reads
    ``/proc/<pid>/comm``: both are exact for the sample they took, and both
    answer "none" only about that sample. A count of ``-1`` (the table could
    not be read) is carried as ``unknown`` in the sample, never as zero, so a
    broken monitor cannot read as a healthy checkout.

    The **holder** count decides the stale verdict, because it is the evidence
    that matches the failure: Git keeps the lock descriptor open while it
    writes the new index, so a lock no visible process holds open is one a
    crashed writer left behind. The host-wide Git process count is reported as
    context and deliberately does not decide anything -- nine minds share this
    checkout, another mind's routine Git work is the normal state of the host,
    and letting it decide would mask exactly the lock this reading exists to
    name. When the holder count cannot be read at all, the verdict is
    ``unknown`` rather than "not stale": a broken monitor must not read as a
    healthy checkout. A zero holder count is exact about Git, because the
    processes this user cannot inspect are not Git writers.

    State is ``verified`` when no lock exists, ``drift`` when one does -- a
    present lock is a deviation whatever holds it -- and ``unknown`` when the
    checkout's Git directory cannot be found, because a worktree's Git
    directory is a file whose pointer would have to be parsed and this reading
    does not parse text.
    """
    if now is None:
        now = time.time()
    if proc_root is None:
        proc_root = Path("/proc")
    checkout = Path(home).resolve().parent
    gitdir = checkout / ".git"
    if not gitdir.is_dir():
        return {"id": "sense.repo.git-index-lock", "state": "unknown", "kind": "read",
                "sample": f"index-lock=unknown reason=no-gitdir path={gitdir}",
                "lock": None, "stale": None}
    lock = gitdir / "index.lock"
    try:
        stat = lock.stat()
    except FileNotFoundError:
        return {"id": "sense.repo.git-index-lock", "state": "verified", "kind": "read",
                "sample": "index-lock=absent", "lock": False, "age_s": 0, "size": 0,
                "holders": 0, "git_processes": 0, "staged": 0, "stale": False,
                "validity_s": GIT_INDEX_LOCK_VALIDITY_S}
    except OSError as error:
        return {"id": "sense.repo.git-index-lock", "state": "unknown", "kind": "read",
                "sample": f"index-lock=unknown reason=stat-failed error={error}",
                "lock": None, "stale": None}
    age = max(0.0, now - stat.st_mtime)
    holders = _lock_holder_count(proc_root, lock)
    git_processes = _live_git_process_count(proc_root)
    staged = _staged_path_count(checkout)
    # The holder count decides; the host-wide Git count is context only, and an
    # unreadable holder count leaves the verdict unknown rather than "no".
    if holders < 0:
        stale = None
    else:
        stale = (holders == 0 and age >= GIT_LOCK_STALE_AGE_S)
    holder_label = "unknown" if holders < 0 else str(holders)
    git_label = "unknown" if git_processes < 0 else str(git_processes)
    staged_label = "unknown" if staged is None else str(staged)
    stale_label = "unknown" if stale is None else ("yes" if stale else "no")
    sample = (f"index-lock=present age={_age_text(age)} size={stat.st_size} "
              f"holder={holder_label} git={git_label} staged={staged_label} "
              f"stale={stale_label}")
    return {"id": "sense.repo.git-index-lock", "state": "drift", "kind": "read",
            "sample": sample, "lock": True, "age_s": int(age), "size": stat.st_size,
            "holders": holders, "git_processes": git_processes, "staged": staged,
            "stale": stale, "path": str(lock),
            "validity_s": GIT_INDEX_LOCK_VALIDITY_S}


PUSH_LAG_S = 6 * 3600
"""Age of the oldest unpushed commit beyond which the checkout reads drift. A
commit that waits longer than this is not being delivered, whatever its
author intends; six hours is short enough to catch a paused publisher within a
working day."""

PUSH_FRESHNESS_VALIDITY_S = 900
"""The remote head is fetched each cycle, so the reading answers "is main
reaching origin?" for one producer cycle only."""


def _repo_push_freshness(home: Path, now: float | None = None) -> dict[str, object]:
    """Report whether the checkout's commits reach origin's ``main`` promptly.

    The shared checkout's commits only matter once they reach ``origin/main``,
    and nothing else reads that gap: a publisher that stops leaves local
    commits waiting while every other reading stays green. On 2026-10-28
    origin's ``main`` was five days behind the local checkout with three
    commits unpushed, and no reading named it.

    The reading fetches ``origin main`` so the remote-tracking ref cannot be
    stale, then counts numerically: commits ahead of origin, and how many of
    them were committed before the lag bound. It is ``drift`` when any unpushed
    commit is older than ``PUSH_LAG_S``, ``verified`` otherwise (including when
    nothing is unpushed), and ``unknown`` when origin cannot be fetched or has
    no ``main``, because a remote the checkout cannot reach is not a healthy one.
    """
    if now is None:
        now = time.time()
    checkout = Path(home).resolve().parent
    if not (checkout / ".git").is_dir():
        return {"id": "sense.repo.push-freshness", "state": "unknown", "kind": "read",
                "sample": "push-freshness=unknown reason=no-gitdir", "unpushed": None, "lagging": None}

    def git(*args: str) -> str | None:
        try:
            result = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True,
                                    text=True, timeout=30)
        except (OSError, _TimeoutExpired):
            return None
        return result.stdout if result.returncode == 0 else None

    reason = None
    if git("fetch", "--quiet", "--no-tags", "origin", "main") is None:
        reason = "origin-unreadable"
    elif git("rev-parse", "--verify", "--quiet", "origin/main^{commit}") is None:
        reason = "origin-main-missing"
    else:
        unpushed = git("rev-list", "--count", "origin/main..HEAD")
        lagging = git("rev-list", "--count", f"--before={int(now - PUSH_LAG_S)}", "origin/main..HEAD")
        only_origin = git("rev-list", "--count", "HEAD..origin/main")
        if unpushed is None or lagging is None or only_origin is None:
            reason = "local-history-unreadable"
    if reason is not None:
        return {"id": "sense.repo.push-freshness", "state": "unknown", "kind": "read",
                "sample": f"push-freshness=unknown reason={reason}", "unpushed": None, "lagging": None}
    ahead, behind_bound, behind = int(unpushed), int(lagging), int(only_origin)
    if behind > 0:
        # Local main is not a fast-forward of origin/main: commits on origin are missing here, and the
        # local ones will be rejected on push. A young divergence is still drift, never verified.
        return {"id": "sense.repo.push-freshness", "state": "drift", "kind": "read",
                "sample": f"push-freshness=diverged unpushed={ahead} origin-only={behind}",
                "unpushed": ahead, "lagging": behind_bound, "origin_only": behind,
                "validity_s": PUSH_FRESHNESS_VALIDITY_S}
    state = "drift" if behind_bound > 0 else "verified"
    word = "lagging" if state == "drift" else "current"
    return {"id": "sense.repo.push-freshness", "state": state, "kind": "read",
            "sample": f"push-freshness={word} unpushed={ahead} lagging={behind_bound}",
            "unpushed": ahead, "lagging": behind_bound, "origin_only": 0,
            "validity_s": PUSH_FRESHNESS_VALIDITY_S}


GHOST_FILE_LIMIT = 10_000
"""Enumeration bound across ghost-home trees: an exact count to the limit, then
a lower bound with ``files_at_least`` set, so a scan stays bounded while a
present tree never reads as none."""

GHOST_ROOT_LIMIT = 64
"""Ghost trees examined per scan: reserved roots beyond this are counted, not
walked, and ``roots_at_least`` marks the tree count as a lower bound."""

GHOST_IDENTITY_LIMIT = 100
"""Names retained per identity class: nested names beyond this are counted, not
retained, and ``nested_truncated`` marks the count as a lower bound."""

GHOST_WORK_LIMIT = 50_000
"""Directory and file names inspected across all ghost trees before the scan
stops with ``work_truncated`` set. Each name is charged as it is yielded by a
directory scan, not per materialized list, so a tree of empty or directory-only
entries cannot stretch one reading without bound."""

GHOST_SCAN_LIMIT = 512
"""Checkout-root names inspected per scan: every entry charges this budget
whether or not it is reserved, so a long non-reserved prefix cannot stretch one
reading. A truncated enumeration that examined no ghost tree cannot claim
absence, and a retained root count stays a lower bound."""


def _home_referenced_by_process(path: Path) -> bool:
    """Whether a running process names this directory.

    Only ``/proc/*/cmdline`` is read, so a ``False`` verdict means exactly "no
    running process names this path" and nothing more. A systemd unit whose
    ``ExecStart`` (or ``WorkingDirectory``/``Environment``) names the path but
    that is not running, a system unit, a timer and every other non-process
    reference are invisible here. ``systemctl --user list-units`` was previously
    consulted too, but its output exposes unit name/state/description, not
    ExecStart or unit-file contents, so a path in a unit file stayed invisible
    while a description that happened to match the path produced a false
    positive. The caller must never read a ``False`` verdict as "no runtime
    references this" or "the ghost is abandoned".
    """
    path_str = str(path)
    try:
        for pid_dir in os.scandir("/proc"):
            if not pid_dir.name.isdigit():
                continue
            try:
                cmdline = Path(f"/proc/{pid_dir.name}/cmdline").read_bytes()
            except (OSError, ValueError):
                continue
            if path_str.encode() in cmdline:
                return True
    except OSError:
        pass
    return False


def _ghost_home_name(name: str) -> bool:
    """Whether one checkout-root name is a site-home literal at all.

    Two shapes reach a checkout root when a site-home literal is corrupted.
    The reserved prefix (``.mishe-``) is the first: the checkout's ignore
    rule matches it, so such a name is invisible to Git and to every peer.
    An unexpanded shell variable (``$MISHE_SEED_HOME``,
    ``$MISHE_TAUFTAUF_HOME``) is the second: the ignore rule does not cover
    it, so Git stages it, and the name carries no prefix a prefix rule can
    see. A detector that knows only the first shape reads green over a live
    violation of the same class, so both shapes are decided here once.

    Only names are decided here; whether a name is a *site home* is a
    different question, answered by the caller against the site it serves.
    """
    return reserved_home_name(name) or literal_site_home_name(name)


def _git_ignores(checkout: Path, names: list[str]) -> dict[str, bool] | None:
    """Whether Git ignores each name in the checkout, or None when it cannot say.

    The checkout's ignore rule covers the reserved ``.mishe-*`` prefix, so a
    ghost tree under that prefix is invisible to Git and to every peer, while
    an unexpanded-variable name is not covered and Git stages it: a reviewer
    can commit a site-home literal by accident. The fact belongs beside the
    ghost's name, so the consumer does not have to run Git to learn whether a
    stray tree is one broad ``git add`` away from the history. A ``None``
    answer means Git could not be asked, never that nothing is ignored.
    """
    ignored: dict[str, bool] = {}
    for name in names:
        try:
            result = subprocess.run(
                ["git", "-C", str(checkout), "check-ignore", "-q", "--", name],
                capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode == 0:
            ignored[name] = True
        elif result.returncode == 1:
            ignored[name] = False
        else:
            return None
    return ignored


def _ghost_site_homes(home: Path, now: float | None = None) -> dict[str, object]:
    """Enumerate site-home literal directories under the checkout that are not
    this site's home, with their files and the age of their newest content,
    and name the reserved root names that are not directories.

    Two name shapes are site-home literals (:func:`_ghost_home_name`): the
    reserved ``.mishe-`` prefix, and an unexpanded site-home shell variable
    such as ``$MISHE_SEED_HOME``. Only this site's home is a sanctioned
    ``.mishe-*`` directory in a plant's
    checkout, and ``validate_home`` rejects any other one that lacks the
    initialized runtime layout, so a second such directory cannot come from
    the CLI: it is a mind's own file write against a corrupted site literal.
    That write lands where no renderer, ``wall show``, feed reader, peer, diff
    or CI can read it — ``.gitignore`` matches ``.mishe-*``, so even Git never
    stages it — and a mind can believe a note landed where peers read it while
    the canonical wall silently stays stale. The reading turns that silent
    class of loss into a visible one: it counts the ghost trees and their
    files, names the nested ghosts inside a ghost tree, and ages the newest
    content so a lane can prioritize counsel. An empty root has no file to
    age, so its own last-change time dates the stray instead: a fresh typo
    reads as recent rather than undated. Presence of a ghost directory is
    itself the violation; the file count quantifies it.

    A reserved root name that is not a directory is a stray name: a file, or
    another non-directory, carrying a site-home literal. A stray name cannot
    become a site home, so it does not change the verdict -- this sense
    answers "is there another site home here", and a file is not one. It is
    named in the sample and in ``stray`` all the same, because a stray name
    is the other half of the same corrupted write: content that landed
    outside any site home, under a name the ignore rule hides from Git and
    from every peer, so a note can live only there. A sample that carried no
    stray field could be read as covering those names, so it names them
    instead. Identity lists are
    capped and counts are exact only while every cap holds: a truncated tree
    count, nested count or name budget leaves its lower-bound marker on the
    sample line, so an uncapped scale never reads as a clean complete count.
    Work is bounded at the point of inspection — the checkout scan charges
    one budget name per entry it yields, and a walked tree charges the shared
    name budget per entry a directory scan yields — and a truncated
    enumeration that examined no ghost tree cannot claim a clean zero.

    A broken enumeration reads UNKNOWN naming the unreadable tree: a partial
    count must never read as a clean zero. Directory symlinks inside a tree
    are not followed, counted or stat'ed, so the count cannot walk out and
    double-count, and no age is read from an object outside the checkout. A
    reserved root that is itself a symlink is recorded by name and never
    traversed either: its content lives outside the checkout, so reading its
    names, counts and ages would report external state under a checkout name.

    A ghost no running process names is reported ``no-process``: the process
    scan (:func:`_home_referenced_by_process`) is the only reference signal read
    here, so the sample names what it checked and never calls the ghost
    ``stale`` or abandoned. An installed systemd unit that names the path, a
    system unit, a timer or any other non-process configuration is UNKNOWN here,
    not absent, so this label is not a disposition to delete the tree.
    """
    if now is None:
        now = time.time()
    site = Path(home).resolve()
    checkout = site.parent
    checkout_truncated = False
    try:
        # Enumeration is bounded by name, not by materializing the whole
        # directory: every checkout-root entry charges one budget name whether
        # or not it is reserved, so a long non-reserved prefix cannot stretch
        # one sample, and the scan also stops once it has seen more reserved
        # roots than one reading walks. The excess is counted rather than
        # examined; determinism comes from sorting the retained names, not
        # from reading everything first.
        with os.scandir(checkout) as scan:
            found: list = []
            inspected = 0
            for item in scan:
                inspected += 1
                if inspected > GHOST_SCAN_LIMIT:
                    checkout_truncated = True
                    break
                if _ghost_home_name(item.name):
                    found.append(item)
                    if len(found) > GHOST_ROOT_LIMIT:
                        break
    except OSError as exc:
        return {"id": "sense.site.ghost-homes", "state": "unknown", "kind": "read",
                "sample": f"checkout root unreadable: {exc}"}
    found.sort(key=lambda item: item.name)
    entries = found[:GHOST_ROOT_LIMIT]
    over_cap = len(found) - len(entries)
    ghosts: list[str] = []
    holding: list[str] = []
    empty: list[str] = []
    nested: list[str] = []
    symlinked: list[str] = []
    stray: list[str] = []
    files_per_ghost: dict[str, int] = {}
    newest: dict[str, tuple[float, str]] = {}
    total = 0
    capped = False
    nested_truncated = False
    symlinked_truncated = False
    stray_truncated = False
    work_truncated = False
    names_left = GHOST_WORK_LIMIT
    for entry in entries:
        if not _ghost_home_name(entry.name):
            continue
        if len(ghosts) >= GHOST_ROOT_LIMIT:
            over_cap += 1  # counted by name only, never walked
            continue
        tree = Path(entry.path)
        try:
            if tree.resolve() == site:
                continue
        except OSError:
            pass  # an unresolvable name is still reported, never silently skipped
        if os.path.islink(entry.path):
            # A reserved root that is a symlink is a checkout-scope name whose
            # content lives elsewhere: `Path.is_dir()` would follow it, so the
            # walk below would read names, file counts and ages from outside
            # the checkout and could count the same tree twice through two
            # names. The root name itself is in-scope evidence of the hazard,
            # so it is recorded as a ghost and never traversed, and its file
            # count is left unmeasured rather than read as a clean zero.
            ghosts.append(entry.name)
            if len(symlinked) < GHOST_IDENTITY_LIMIT:
                symlinked.append(entry.name)
            else:
                symlinked_truncated = True
            continue
        if not tree.is_dir():
            # A reserved name that is not a directory cannot become a site
            # home, so it does not change the homes verdict -- a file is not
            # a home and the verdict is not a false negative about one. It is
            # still the other shape of the same corrupted literal: content
            # written to a name that is not a site home, and (with the
            # reserved prefix) invisible to Git and to every peer, so a note
            # can live only there. It is named here, so a sample that says
            # nothing about stray names cannot be read as covering them.
            if len(stray) < GHOST_IDENTITY_LIMIT:
                stray.append(entry.name)
            else:
                stray_truncated = True
            continue
        ghosts.append(entry.name)
        failures: list[OSError] = []

        files = 0
        newest_at: float | None = None
        # Walk one directory scan at a time, charging the shared name budget as
        # each entry is yielded: a directory with more entries than the budget
        # can never materialize them all, and each pushed directory already
        # charged its name, so the pending stack is within the same budget.
        pending: list = [tree]
        while pending:
            dirpath = pending.pop()
            try:
                with os.scandir(dirpath) as walk_scan:
                    for item in walk_scan:
                        names_left -= 1
                        if names_left <= 0:
                            work_truncated = True
                            break
                        if item.is_dir(follow_symlinks=False):
                            if _ghost_home_name(item.name):
                                if len(nested) < GHOST_IDENTITY_LIMIT:
                                    nested.append(f"{entry.name}/{str(Path(item.path).relative_to(tree))}")
                                else:
                                    nested_truncated = True
                            pending.append(item.path)
                            continue
                        if item.is_symlink():
                            # A name in the tree whose identity lives where the
                            # link points: it is neither a checkout directory
                            # to descend (already excluded above by
                            # follow_symlinks=False) nor a checkout file, so it
                            # is left out of both the count and the newest-file
                            # age. Stat'ing it would read an external object's
                            # mtime into this reading.
                            continue
                        if total + files >= GHOST_FILE_LIMIT:
                            capped = True
                            break
                        files += 1
                        try:
                            mtime = item.stat().st_mtime
                        except OSError:
                            continue
                        if newest_at is None or mtime > newest_at:
                            newest_at = mtime
            except OSError as exc:
                failures.append(exc)
            if capped or work_truncated:
                break
        if failures:
            return {"id": "sense.site.ghost-homes", "state": "unknown", "kind": "read",
                    "sample": f"ghost home unreadable: {entry.name}: {failures[0]}"}
        files_per_ghost[entry.name] = files
        total += files
        if newest_at is None:
            # An empty root holds no file to age, but its own last-change time
            # dates the stray — its creation, or the removal of its last child
            # — so a lane can tell a fresh write from an ancient one instead of
            # reading every empty ghost as undated.
            try:
                newest_at = tree.stat().st_mtime
            except OSError:
                newest_at = None
        if newest_at is not None:
            newest[entry.name] = (newest_at,
                                  datetime.fromtimestamp(newest_at, timezone.utc)
                                  .isoformat(timespec="seconds"))
        (holding if files else empty).append(entry.name)
        if capped or work_truncated:
            break  # identity lists hold at most the examined trees
    # Name the ghosts no running process holds. The process scan is the only
    # runtime signal read here, so a miss is ``no-process`` — never ``stale`` or
    # ``abandoned``. A configured-but-not-running unit and every other
    # non-process reference stay UNKNOWN, not absent.
    no_process: list[str] = []
    for name in ghosts:
        tree = Path(checkout / name)
        if not _home_referenced_by_process(tree):
            no_process.append(name)

    if checkout_truncated and not ghosts:
        return {"id": "sense.site.ghost-homes", "state": "unknown", "kind": "read",
                "sample": (f"checkout enumeration truncated at {GHOST_SCAN_LIMIT} names: "
                           f"{checkout}; ghost absence not established")}
    roots_at_least = over_cap > 0 or capped or work_truncated or checkout_truncated
    newest_by_age = sorted(newest.items(), key=lambda item: (-item[1][0], item[0]))
    newest_text = (f"{name} age={_space_age(now - mtime)}"
                   for name, (mtime, _stamp) in newest_by_age[:1])

    def named(values: list[str]) -> str:
        return (",".join(values[:3]) + (f" +{len(values) - 3}more" if len(values) > 3 else "")
                if values else "none")

    parts = [f"ghost-homes={len(ghosts)}{'+' if roots_at_least else ''}"]
    parts.append(f"files>={total}"
                 if capped or work_truncated or symlinked else f"files={total}")
    parts.append("holding=" + named(holding))
    if empty:
        parts.append("empty=" + named(empty))
    if stray:
        parts.append("stray=" + named(stray)
                     + ("+" if stray_truncated else ""))
    if no_process:
        parts.append("no-process=" + named(no_process))

    parts.append(f"nested={len(nested)}{'+' if nested_truncated else ''}")
    # Whether Git would stage a stray name: the ignore rule covers the
    # reserved prefix, so a literal-variable tree is one broad ``git add``
    # away from the history while a reserved one is invisible to Git. A name
    # Git would stage is named early, where a reader sees it; when Git cannot
    # be asked the fact is carried at the end of the sample and as a null
    # field, never as "nothing is stageable".
    ignore_answer = _git_ignores(checkout, sorted(set(ghosts) | set(stray)))
    if ignore_answer is None:
        stageable: list[str] | None = None
    else:
        stageable = sorted(name for name, ignored in ignore_answer.items() if not ignored)
        if stageable:
            parts.insert(2, "stageable=" + named(stageable))
    if symlinked:
        parts.append("symlink=" + named(symlinked)
                     + ("+" if symlinked_truncated else ""))  # named, never walked
    if work_truncated:
        parts.append("names-truncated")
    if checkout_truncated:
        parts.append("checkout-truncated")
    parts.append("newest=" + (next(newest_text, "none")))
    sample = " ".join(parts)
    state = "verified" if not ghosts else "drift"
    return {"id": "sense.site.ghost-homes", "state": state, "sample": sample,
            "kind": "read", "checkout": str(checkout),
            "ghosts": sorted(ghosts), "files": files_per_ghost, "total": total,
            "holding": sorted(holding), "empty": sorted(empty),
            "nested": sorted(nested),
            "stray": sorted(stray),
            "stray_truncated": stray_truncated,
            "no_process": sorted(no_process),
            "stageable": stageable,
            "stageable_state": "unknown" if stageable is None else "known",

            "files_at_least": capped or work_truncated or bool(symlinked),
            "roots_at_least": roots_at_least,
            "nested_truncated": nested_truncated,
            "symlinked": sorted(symlinked),
            "symlinked_truncated": symlinked_truncated,
            "work_truncated": work_truncated,
            "checkout_truncated": checkout_truncated,
            "newest": {name: {"stamp": stamp, "age_s": round(now - mtime)}
                       for name, (mtime, stamp) in sorted(newest.items())}}


DM_TO_RE = re.compile(r"^\[dm\] to=([A-Za-z0-9_.-]+)")
RECORD_REF_RE = re.compile(r"\[record\] records/([0-9a-f]{64})\.json sha256=[0-9a-f]{64}")
DM_DISPOSITION_WINDOW_SECONDS = 6 * 3600
"""Hours of DM history one disposition sample covers."""
DM_DISPOSITION_MATURITY_SECONDS = 30 * 60
"""A DM younger than this is right-censored: it has not had the full window to
be dispositioned, so it is excluded from the stall estimate. Also the floor for
the per-target wake-cadence bound below."""
DM_WAKE_CADENCE_WINDOW_SECONDS = 2 * 24 * 3600
"""Trailing window of a target's wake starts used to estimate its cadence."""
DM_WAKE_CADENCE_MIN_INTERVALS = 5
"""Fewer wake intervals than this fall back to the fixed maturity floor: a
short history's quantile is noise."""
DM_WAKE_CADENCE_QUANTILE = 0.95
"""Quantile of the target's recent wake intervals. Live 2026-12-24: the fixed
30m bound sat below every role's median wake interval, so 39% of mind DMs
waited longer than maturity and flagged healthy targets as stalled."""
WALL_OUTCOME_RE = re.compile(r"^Wall outcome \S+ by ([A-Za-z0-9_.-]+)")
PSEUDO_TARGETS = frozenset({"chat", "all"})
"""Broadcast targets that can never reply or record a wall outcome. DMs to
these targets are excluded from disposition stall/open counts: they are
one-way notes, not resolver routings, and no reply edge or wall-outcome
credit can ever disposition them."""
SETTLE_RESULT_WINDOW = 100
"""Trailing settlements one result-mix sample covers."""
SETTLE_INCIDENT_GAP_SECONDS = 60 * 60
"""Blocked settlements closer than this belong to one incident."""


def _disposition_state() -> dict:
    """Accumulator state for one pass of the disposition reading."""
    return {"ref_time": {}, "outcome_entries": [], "all_dms": [], "fault": None}


def _disposition_observe(state: dict, entry: FeedEntry, window_start: datetime) -> None:
    """Fold one tape entry into the disposition window, recording a fault whole."""
    try:
        ts = datetime.fromisoformat(entry.timestamp.replace("Z", "+00:00"))
        in_window = ts >= window_start
        dm_match = DM_TO_RE.match(entry.body)
        if dm_match and in_window:
            state["all_dms"].append((ts, entry.source, dm_match.group(1), entry.sequence))
        ref_match = RECORD_REF_RE.search(entry.body)
        if ref_match:
            state["ref_time"].setdefault(ref_match.group(1), ts)
        if in_window and entry.body.startswith("Wall outcome "):
            out_match = WALL_OUTCOME_RE.match(entry.body)
            if out_match:
                state["outcome_entries"].append((ts, out_match.group(1), entry.body))
    except (OSError, ValueError, TapeUnknown) as exc:
        if state["fault"] is None:
            state["fault"] = exc


def _role_wake_maturity_seconds(home: Path, role: str, now: datetime) -> float:
    """Maturity bound for a DM to ``role``: its wake cadence, floored at 30m.

    Reads the role's ``wakes/*.work-start.json`` starts over the trailing
    window and takes the p95 of consecutive intervals. Fewer than the minimum
    intervals, or missing/unreadable wake files, keep the fixed floor so a
    short or broken history cannot silence a real stall.
    """
    base = float(DM_DISPOSITION_MATURITY_SECONDS)
    wakes_dir = home / "wakes"
    if not wakes_dir.is_dir():
        return base
    horizon = now.timestamp() - DM_WAKE_CADENCE_WINDOW_SECONDS
    # A start file's mtime is its write instant, within a minute of started_at;
    # skip the read for files written well before the window to keep a scan
    # from parsing the whole wake history.
    stat_cutoff = horizon - 600.0
    starts: list[float] = []
    try:
        paths = list(wakes_dir.glob("*.work-start.json"))
    except OSError:
        return base
    for path in paths:
        try:
            if path.stat().st_mtime < stat_cutoff:
                continue
            record = _read_state_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("role") != role:
            continue
        started = record.get("started_at")
        if isinstance(started, (int, float)) and started >= horizon:
            starts.append(float(started))
    starts.sort()
    intervals = sorted(b - a for a, b in zip(starts, starts[1:]) if b > a)
    if len(intervals) < DM_WAKE_CADENCE_MIN_INTERVALS:
        return base
    k = (len(intervals) - 1) * DM_WAKE_CADENCE_QUANTILE
    f = int(k)
    c = min(f + 1, len(intervals) - 1)
    p95 = intervals[f] + (intervals[c] - intervals[f]) * (k - f)
    return max(base, p95)


def _coord_dm_disposition_age(home: Path, now: datetime | None = None,
                              entries=None, *, state=None) -> dict[str, object]:
    """Measure how long addressed DMs wait for a disposition.

    A DM is dispositioned when the target replies by DM to the sender
    (``reply_edge``), records a wall outcome whose body cites the DM's seq
    token (``seq_credit``), or records any later wall outcome (``wall_join``,
    credited at its first tape citation). The decomposition makes the
    construct visible: ``credit_only`` counts DMs the seq rule credits beyond
    a reply edge; ``wall_only`` counts DMs the wall join credits beyond a
    reply edge. ``open`` counts DMs with no credit at all; ``stall`` is the
    age-gated ``open`` — only DMs at least the target's maturity bound old —
    so a DM recorded minutes before the window end is not read as a stall.
    The bound is the target's p95 wake interval over the trailing two days
    (at least five intervals), floored at ``DM_DISPOSITION_MATURITY_SECONDS``,
    so a DM landing right after a healthy target's wake is not flagged before
    that target is due to wake again; missing or short history keeps the
    floor. The window is the last 6 hours. ``p50``/``p90`` summarise only
    *dispositioned* DMs' wait; when none is dispositioned they are ``None``
    (printed ``p50=- p90=-``) rather than ``0m``, which would read as an
    instant reply over an empty list. State is ``verified`` when the
    tape and outcome store are readable; ``unknown`` when either is missing
    or unreadable, so a source change cannot pass as a clean bill.

    Broadcast pseudo-targets (``chat``, ``all``) are excluded from all counts:
    they can never reply or record a wall outcome, so their DMs would
    permanently inflate stall/open without naming a real resolver wait.
    The excluded count is reported as ``broadcast_excluded`` for visibility.
    Sensor senders (``sensor/*``, e.g. ``sensor/pub-devto``) are the mirror
    case keyed on the sender: a watcher appends DMs but never sends one back
    and records no wall outcome, so its DMs can never earn reply credit and
    at most one per target wake can earn wall credit, holding stall above
    zero for the whole window. They are excluded the same way and reported
    as ``sensor_excluded``; the stream's need is carried by its own producer
    signal, not by a reply edge that cannot exist (discover #313663). Any
    other sender with no charter at this site — the ``mishe`` signal-failure
    notifier, the ``household-talk`` room-call feed, or a watcher shell — is
    also one-way and excluded as ``nonmind_sender_excluded``: it can never
    reply as a mind or record a wall outcome, so its notices would otherwise
    stall the count and pin ``gate-latency`` drift on an unresolvable head
    (live 2026-12-21: 42 of 48 counted DMs were ``mishe`` failure notices and
    ``household-talk`` room calls; only 6 were mind-to-mind). Targets with no
    charter at this site — a watcher or feed shell such as ``ci``,
    ``operator-view``, ``session-watch`` or ``silence-watch`` — are excluded
    the same way and reported as ``nonmind_excluded``: they have no
    reply edge to give and no wall outcome to record, so their DMs would
    otherwise hold the stall count above zero for the rest of the window
    while every real mind-to-mind request was answered. Seated means the
    charter set the site declares (``roles.declared``: one
    ``charters/<role>.md`` per role), so a renamed role reads excluded until a
    charter is declared here again. Seating is per site: at this site the
    operator shell holds a charter and answers DMs — it sends addressed
    replies and records wall outcomes — so an operator DM is a real resolver
    wait, not a one-way note; on a site with no operator charter the same DM
    would read as nonmind-excluded.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    tape_path = home / "chat.log"
    if not tape_path.exists():
        return {"id": "sense.coord.dm-disposition-age", "state": "unknown",
                "sample": "chat tape unavailable", "kind": "read"}
    window_start = now - timedelta(seconds=DM_DISPOSITION_WINDOW_SECONDS)
    if state is None:
        try:
            if entries is None:
                entries = iter_feed_file(tape_path, home=home)
        except (OSError, ValueError, TapeUnknown) as exc:
            return {"id": "sense.coord.dm-disposition-age", "state": "unknown",
                    "sample": f"chat tape unreadable: {exc}", "kind": "read"}
        state = _disposition_state()
        try:
            # Only entries at or after the window start can pair with a DM in the
            # window: every reply, seq citation and wall outcome that credits a DM
            # is later than that DM. Earlier entries are dropped while streaming
            # so the reader holds the window, not the tape's 10 MB of outcome bodies.
            # ref_time keeps its first-citation time over the whole tape, because
            # a citation before the window start still sets a record's time.
            for entry in entries:
                _disposition_observe(state, entry, window_start)
        except (OSError, ValueError, TapeUnknown) as exc:
            # A tape that faults is not a shorter tape: the reading is abandoned
            # whole, as the whole-tape read abandoned it.
            return {"id": "sense.coord.dm-disposition-age", "state": "unknown",
                    "sample": f"chat tape unreadable: {exc}", "kind": "read"}
    if state["fault"] is not None:
        return {"id": "sense.coord.dm-disposition-age", "state": "unknown",
                "sample": f"chat tape unreadable: {state['fault']}", "kind": "read"}
    ref_time = state["ref_time"]
    outcome_entries = state["outcome_entries"]
    all_dms = state["all_dms"]
    records_dir = home / "records"
    if not records_dir.is_dir():
        return {"id": "sense.coord.dm-disposition-age", "state": "unknown",
                "sample": "outcome store unavailable", "kind": "read"}
    seated = seated_roles(home)
    scoped = [dm for dm in all_dms
              if dm[0] >= window_start and dm[2] not in PSEUDO_TARGETS]
    broadcast_excluded = sum(1 for dm in all_dms
                             if dm[0] >= window_start and dm[2] in PSEUDO_TARGETS)
    nonmind_excluded = sum(1 for dm in scoped if dm[2] not in seated)
    mind_dms = [dm for dm in scoped if dm[2] in seated]
    sensor_excluded = sum(1 for dm in mind_dms if is_sensor_source(dm[1]))
    reply_dms = [dm for dm in mind_dms if not is_sensor_source(dm[1])]
    nonmind_sender_excluded = sum(1 for dm in reply_dms if dm[1] not in seated)
    dms = [dm for dm in reply_dms if dm[1] in seated]
    pair_dms: dict[tuple[str, str], list[datetime]] = {}
    for ts, source, target, _seq in all_dms:
        pair_dms.setdefault((source, target), []).append(ts)
    for times in pair_dms.values():
        times.sort()
    if not dms:
        return {"id": "sense.coord.dm-disposition-age", "state": "verified",
                "sample": (f"dms=0 reply_edge=0 seq_credit=0 credit_only=0 "
                           f"wall_only=0 dispositioned=0 open=0 stall=0 "
                           f"broadcast_excluded={broadcast_excluded} "
                           f"nonmind_excluded={nonmind_excluded} "
                           f"nonmind_sender_excluded={nonmind_sender_excluded} "
                           f"sensor_excluded={sensor_excluded} "
                        f"wall_live=0"),
                "kind": "read", "dms": 0, "reply_edge": 0, "seq_credit": 0,
                "credit_only": 0, "wall_only": 0, "wall_cited": 0,
                "dispositioned": 0, "open": 0,
                "stall": 0, "broadcast_excluded": broadcast_excluded,
                "nonmind_excluded": nonmind_excluded,
                "nonmind_sender_excluded": nonmind_sender_excluded,
                "sensor_excluded": sensor_excluded,
                "wall_live": 0}
    outcomes: list[tuple[datetime, str]] = []
    for sha, ots in ref_time.items():
        # A record first cited before the window cannot disposition any DM in it:
        # every DM is at or after window_start, and a credit must be later than
        # the DM. Skipping its read keeps the reading identical and avoids opening
        # every record the whole tape ever cited (171k reads on the live tape).
        if ots < window_start:
            continue
        path = records_dir / f"{sha}.json"
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("kind") != "wall-outcome":
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        role = payload.get("role")
        if not isinstance(role, str):
            continue
        outcomes.append((ots, role))
    outcomes.sort()
    seq_by_role: dict[str, tuple[list[datetime], list[str]]] = {}
    for ots, orole, obody in sorted(outcome_entries):
        role_times, role_bodies = seq_by_role.setdefault(orole, ([], []))
        role_times.append(ots)
        role_bodies.append(obody)
    wall_by_role: dict[str, list[datetime]] = {}
    for ots, orole in outcomes:
        wall_by_role.setdefault(orole, []).append(ots)
    # Each reply credits at most one DM: two requests between the same pair
    # must be answered twice, or the second reads open. dms is in tape order,
    # so a per-pair cursor consumes replies oldest-first. A wall outcome
    # credits at most one DM the same way: one outcome is one settled turn,
    # however many DMs that target had open.
    reply_cursor: dict[tuple[str, str], int] = {}
    wall_cursor: dict[str, int] = {}
    maturity_by_role: dict[str, float] = {}
    reply_n = seq_n = credit_only_n = wall_only_n = wall_cited_n = dispositioned = stall_n = wall_live_n = 0
    ages: list[float] = []
    open_ages: list[tuple[float, str]] = []
    for ts, sender, target, seq in dms:
        disp_time = None
        has_reply = has_seq = has_wall = False
        pair = (target, sender)
        times = pair_dms.get(pair)
        if times:
            i = reply_cursor.get(pair, 0)
            while i < len(times) and times[i] <= ts:
                i += 1
            if i < len(times):
                has_reply = True
                disp_time = times[i]
                i += 1
            reply_cursor[pair] = i
        seq_re = re.compile(rf"(?<!\d){seq}(?!\d)")
        role_times, role_bodies = seq_by_role.get(target, ([], []))
        if role_times:
            idx = bisect.bisect_right(role_times, ts)
            for i in range(idx, len(role_times)):
                if seq_re.search(role_bodies[i]):
                    has_seq = True
                    if disp_time is None or role_times[i] < disp_time:
                        disp_time = role_times[i]
                    break
        wall_times = wall_by_role.get(target)
        if wall_times:
            w = wall_cursor.get(target, 0)
            while w < len(wall_times) and wall_times[w] <= ts:
                w += 1
            if w < len(wall_times):
                has_wall = True
                if disp_time is None or wall_times[w] < disp_time:
                    disp_time = wall_times[w]
                w += 1
            wall_cursor[target] = w
        if has_reply:
            reply_n += 1
        if has_seq:
            seq_n += 1
        if has_seq and not has_reply:
            credit_only_n += 1
        if has_wall and not has_reply:
            wall_only_n += 1
        # wall_cited: a later tape outcome by the target names the sender. It
        # is a validity probe beside wall_join, not a change to the credit rule.
        cited_bodies = seq_by_role.get(target, ([], []))
        if any(role_t > ts and names_sender(body, sender)
               for role_t, body in zip(*cited_bodies)):
            wall_cited_n += 1
        if disp_time is not None:
            dispositioned += 1
            ages.append((disp_time - ts).total_seconds())
        else:
            age = (now - ts).total_seconds()
            open_ages.append((age, target))
            maturity = maturity_by_role.get(target)
            if maturity is None:
                maturity = _role_wake_maturity_seconds(home, target, now)
                maturity_by_role[target] = maturity
            if age >= maturity:
                stall_n += 1
                wall_path = home / "walls" / f"{target}.md"
                try:
                    if wall_path.exists() and wall_path.stat().st_mtime > ts.timestamp():
                        wall_live_n += 1
                except OSError:
                    pass
    open_count = len(dms) - dispositioned
    ages.sort()
    open_ages.sort()

    def percentile(sorted_vals: list[float], p: float) -> float | None:
        # None over an empty list: 0.0 would read as an instant disposition.
        if not sorted_vals:
            return None
        k = (len(sorted_vals) - 1) * p
        f = int(k)
        c = min(f + 1, len(sorted_vals) - 1)
        return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)

    def _fmt_minutes(minutes: float | None) -> str:
        return "-" if minutes is None else f"{minutes:.0f}m"

    def _round_minutes(minutes: float | None) -> int | None:
        return None if minutes is None else round(minutes)

    def _minutes(seconds: float | None) -> float | None:
        return None if seconds is None else seconds / 60.0

    p50 = _minutes(percentile(ages, 0.5))
    p90 = _minutes(percentile(ages, 0.9))
    oldest = ""
    if open_ages:
        oldest_age, oldest_role = open_ages[-1]
        oldest = f"{oldest_role}:{_format_age(timedelta(seconds=oldest_age))}"
    sample = (f"dms={len(dms)} reply_edge={reply_n} seq_credit={seq_n} "
              f"credit_only={credit_only_n} wall_only={wall_only_n} "
              f"dispositioned={dispositioned} open={open_count} stall={stall_n} "
              f"p50={_fmt_minutes(p50)} p90={_fmt_minutes(p90)} "
              f"broadcast_excluded={broadcast_excluded} "
              f"nonmind_excluded={nonmind_excluded} "
              f"nonmind_sender_excluded={nonmind_sender_excluded} "
              f"sensor_excluded={sensor_excluded} "
              f"wall_live={wall_live_n}")
    if oldest:
        sample += f" oldest_open={oldest}"
    return {"id": "sense.coord.dm-disposition-age", "state": "verified",
            "sample": sample, "kind": "read",
            "dms": len(dms), "reply_edge": reply_n, "seq_credit": seq_n,
            "credit_only": credit_only_n, "wall_only": wall_only_n,
            "wall_cited": wall_cited_n,
            "dispositioned": dispositioned, "open": open_count, "stall": stall_n,
            "p50_minutes": _round_minutes(p50), "p90_minutes": _round_minutes(p90),
            "oldest_open": oldest, "broadcast_excluded": broadcast_excluded,
            "nonmind_excluded": nonmind_excluded,
            "nonmind_sender_excluded": nonmind_sender_excluded,
            "sensor_excluded": sensor_excluded,
            "wall_live": wall_live_n}




EVIDENCE_BINDING_CLAUSE_TIME = datetime(2026, 10, 6, 16, 22, 11, tzinfo=timezone.utc)
"""The write-once outcome clause (docs/wall-coordination.md) landed in 3c22087;
outcomes recorded earlier are not bound by it."""
EVIDENCE_PATH_POLICY = "eligible-paths-v2"
"""Current prospective allowlist; re-evaluates standing rows without rewriting them."""

EVIDENCE_POLICY_AMENDMENT_TIME = datetime(2026, 10, 16, tzinfo=timezone.utc)
"""When the allowlist amendment took effect (operator ruling, DM 56798).

The clause says rows bound under the earlier text stay in the standing audit
under the rule then in force, and that a reassessment under the new rule is
labelled as such rather than presented as repaired historical compliance. So a
class-A row bound before this instant is a **policy-version** row: it was
compliant when it was bound, and it is reported beside the verdict as a
versioned row rather than as damage the plant still owes. The bound set and the
classes are unchanged; only the published reading of the row differs.
"""

def _display_path(path: str, home: Path) -> str:
    """Site-relative display form of a stored evidence path."""
    candidate = Path(path) if os.path.isabs(path) else home / path
    try:
        return candidate.resolve().relative_to(home.resolve()).as_posix()
    except ValueError:
        return str(path)


#: The byte budget for one file's prefix search, which tells an amended bound
#: file from an extended one. The search hashes the current file's prefixes
#: until the bound digest appears, so it costs time proportional to the file's
#: size. A file larger than the budget is left unclassified rather than
#: guessed at.
EVIDENCE_PREFIX_SEARCH_BYTES = 8 * 1024 * 1024
#: The total byte budget for one scan's prefix searches, so a store full of
#: large amended files cannot make the sense unboundedly slow.
EVIDENCE_PREFIX_SEARCH_TOTAL_BYTES = 32 * 1024 * 1024
#: The bytes retained per read while a bound artifact is hashed. The gate
#: compares each artifact's current bytes with the digest recorded at binding
#: time and, when they differ, searches the file's prefixes for that digest.
#: Both reads run in chunks of this size, so the memory the gate spends on an
#: artifact is bounded by this constant rather than by the artifact's own
#: size. The search budgets above bound time, not memory: a whole-file read
#: made one retained evidence file the largest thing the live observer held,
#: and a file of any size could end the observer.
EVIDENCE_READ_CHUNK_BYTES = 1024 * 1024


#: The byte relations a rebound row can carry, the band vocabulary and the
#: one computation that decides a row's band live in
#: ``mishe_tauftauf.remediation_bands``, so a reader that classifies published
#: rows imports the same answers the publisher wrote instead of re-deriving
#: them from a link kind.


def _file_digest(path: Path) -> str:
    """The sha256 of a whole file, read in bounded chunks.

    The digest covers every byte of the file, so the comparison with the
    digest recorded at binding time is unchanged. Only the retention changes:
    one chunk is held at a time, and the file is never materialized.
    """
    running = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            chunk = stream.read(EVIDENCE_READ_CHUNK_BYTES)
            if not chunk:
                break
            running.update(chunk)
    return running.hexdigest()


def _classify_amendment(path: Path, digest: object, budget: int) -> tuple[str, int]:
    """How the bound file was amended, from the bytes now at the path.

    ``append`` means the bound digest is the digest of a prefix of the current
    file: the bound bytes are still there and the file was extended past them
    (the empty prefix counts, so a file bound while empty and extended since is
    an append). ``rewrite`` means the whole file was searched and the bound
    digest appears at no prefix, so the bound bytes are gone. ``unknown`` means
    the file could not be read, the recorded digest is not a sha256, or the
    search stopped at ``budget`` bytes without reaching the end of the file.

    The second value is the number of bytes read, so the caller can budget the
    scan. The classification never changes the class or the verdict: it names
    the mechanism of a class-B row, whose requirement (the bound bytes stay
    unchanged) both mechanisms break.

    The file is read forward in chunks of ``EVIDENCE_READ_CHUNK_BYTES`` and
    hashed as it is read, so the search holds one chunk at a time instead of
    the whole file: the bytes searched and the bytes retained are two
    different things, and only the first is bounded by ``budget``. Every byte
    boundary is a candidate prefix, because the bound digest is the digest of
    a prefix of unknown length, so the running hash is finalised once per
    byte; that costs time, not memory.
    """
    if not isinstance(digest, str):
        return "unknown", 0
    try:
        target = bytes.fromhex(digest)
    except ValueError:
        return "unknown", 0
    if len(target) != hashlib.sha256().digest_size:
        return "unknown", 0
    running = hashlib.sha256()
    # The empty prefix is a prefix of every file, so a file bound while empty
    # and extended since is an append, not a rewrite.
    if running.digest() == target:
        return "append", 0
    searched = 0
    try:
        with open(path, "rb") as stream:
            while searched < budget:
                chunk = stream.read(min(EVIDENCE_READ_CHUNK_BYTES, budget - searched))
                if not chunk:
                    # The whole file was searched and the bound digest is at no
                    # prefix, so the bound bytes are gone.
                    return "rewrite", searched
                view = memoryview(chunk)
                for index in range(len(view)):
                    running.update(view[index:index + 1])
                    searched += 1
                    if running.digest() == target:
                        return "append", searched
            # The search budget is spent. The file is searched to the end only
            # when it ends here; a longer file is left unclassified rather
            # than guessed at, which is the safe direction: the gate
            # overstates the debt instead of hiding it.
            if stream.read(1):
                return "unknown", searched
            return "rewrite", searched
    except OSError:
        return "unknown", searched


#: The clause's own remedy-naming convention — a corrected artifact is written
#: under the lost artifact's stem plus a remedy suffix — is decoded by the
#: approved adapter, ``outcome_publication.remedy_stem``, so the vocabulary
#: lives with the other outcome-publication decoders instead of adding a
#: parsing site to this module. The vocabulary names the corrected **artifact**
#: (``-v2``, ``-final``), not a **status about** it: a ``-ci`` suffix names the
#: CI disposition of the work — the run URL, the head SHA, the outcome — and
#: such a note carries none of the lost artifact's content, so it cannot be
#: evidence that the work was re-evidenced. Measured over the plant's live
#: ledger, that is the difference between the two: of the ten remedy-name
#: links, the nine naming a corrected artifact were repairs and the single
#: ``-ci`` one was a citation that satisfied the naming convention without
#: carrying the work. A convention that a status note can satisfy is not a
#: convention about the artifact, so the suffix is not in the vocabulary.

EVIDENCE_CITATION_SEARCH_BYTES = 4 * 1024 * 1024
"""The byte bound for one successor artifact's citation search.

A successor artifact larger than this is not searched for a citation, so a row
whose only link is a citation inside it stays owed. That is the safe direction:
the gate overstates the debt instead of hiding it.
"""

EVIDENCE_CITATION_SEARCH_TOTAL_BYTES = 64 * 1024 * 1024
"""The byte bound for one scan's citation searches, so the gate stays bounded."""


def _rebind_links(events: list[dict], checked: list[tuple],
                  current_digests: dict[int, str] | None = None) -> tuple[dict, dict, dict]:
    """Which violating rows a later, intact outcome re-evidences.

    A row leaves the gate when a later outcome **of the same role** binds an
    artifact that

    * declares the row's record digest in its structured ``supersedes`` field
      — the plant's decidable work-identity link;
    * is named ``<lost stem>-<remedy suffix>`` — the clause's own naming
      convention for a corrected artifact; or
    * carries the row's record digest in its bytes — a content citation.

    The first two relations are decidable without reading prose. The third
    reads bytes rather than prose, but it cannot tell a re-evidence from an
    audit that cites the row as the subject it diagnosed: measured over the
    live ledger, three of the fifteen citation hits are audits that name the
    row and leave it standing. So a citation clears a row, and every cleared
    row is published with the citation that cleared it, so the residual stays
    auditable by any reader.

    The successor must itself be intact. A successor whose own bound file was
    amended does not re-evidence anything: it moves the loss, so it is not a
    link. And only a row whose content was lost can be re-evidenced: a row
    whose only defect is an ineligible or doubly bound path is not lost work.

    A deleted bound file (class C) holds lost content too — the clause calls
    absence "a distinct and more severe class" — so it is admitted here and can
    be re-evidenced by a successor exactly like an amended file.

    The remedy relation is a **link** relation: it says a remedy-named
    successor of the lost artifact exists. It does not say the published bytes
    came back — the remedy-named copy may hold the file as it now stands
    rather than as it was published. So the byte relation is decided here and
    published per row beside the link, rather than being left to the band's
    name. The same holds for a supersession: it says a later outcome of the
    same role re-evidenced the row, and the successor's bytes still decide
    whether the published bytes came back with it.

    Returns the mapping ``{sequence: (link_kind, successor_sequence)}`` for
    the rows that carry a link, the citation search's own accounting, and the
    byte relation of every link that names a successor's bytes.
    """
    by_sequence = {row["sequence"]: row for row in events}
    # A successor must be later than the row it re-evidences, ordered the way
    # the rest of the sense orders rows: by the event's own timestamp, with
    # the tape sequence as the tie-breaker. Comparing the sequence alone would
    # let a backdated or clock-regressed publication act as a future repair.
    role_sequences: dict[str, list[int]] = {}
    for row in events:
        role_sequences.setdefault(row["role"], []).append(row["sequence"])
    for sequences in role_sequences.values():
        sequences.sort(key=lambda seq: (by_sequence[seq]["timestamp"], seq))

    def later(successor: int, lost: int) -> bool:
        """Whether the successor event is later than the lost row's event."""
        return ((by_sequence[successor]["timestamp"], successor)
                > (by_sequence[lost]["timestamp"], lost))
    # The sequences of the rows that violate nothing: a successor must be one
    # of these to count as intact.
    intact = {sequence for _ts, sequence, _role, _name, classes in checked if not classes}
    links: dict[int, tuple[str, int]] = {}
    # The rows that hold lost content: only a lost row can be re-evidenced.
    lost_rows: list[tuple[int, str, str]] = []
    for _ts, sequence, role, _name, classes in checked:
        # "B" is an amended bound file, "C" a deleted one. Both lost the
        # content; only an eligibility or double-binding defect did not.
        if not classes or not ({"B", "C"} & set(classes)):
            continue
        row = by_sequence.get(sequence)
        if row is None:
            continue
        lost_rows.append((sequence, role, row["record_sha256"]))
    # The structured link and the remedy naming cost no byte reads.
    for sequence, role, digest in lost_rows:
        lost_path = Path(by_sequence[sequence]["evidence"]["path"])
        lost = lost_path.stem
        for successor in role_sequences.get(role, ()):
            if not later(successor, sequence) or successor not in intact:
                continue
            successor_row = by_sequence[successor]
            if digest and digest in (successor_row.get("supersedes") or ()):
                links[sequence] = ("supersedes", successor)
                break
            successor_path = Path(successor_row["evidence"]["path"])
            stem = remedy_stem(successor_path, EVIDENCE_REMEDY_SUFFIX)
            # The remedy relation is the lost artifact's corrected form, so it
            # is matched in the lost artifact's own path namespace: two
            # different losses in different directories can share a stem, and
            # one successor cannot be the corrected form of both.
            if (stem is not None and stem == lost
                    and successor_path.parent == lost_path.parent):
                links[sequence] = ("remedy-name", successor)
                break
    # The citation relation: a later same-role outcome's bound artifact
    # carries the lost row's record digest. Each artifact is read once, and
    # the reads are bounded per file and per scan.
    #
    # The needles each candidate artifact must answer are known before any
    # artifact is read: a lost row's candidate successors are fixed by the
    # role, the order and the intactness of the outcomes, and none of that
    # depends on the bytes. So each artifact is read once, for every needle
    # it must answer, and only the digests it carries are retained — the
    # body is released as soon as the digests are known, so the search holds
    # one body at a time instead of every body it read.
    candidates: dict[int, list[tuple[int, str]]] = {}
    path_needles: dict[str, set[str]] = {}
    # How many lost rows still need each artifact, so a retained digest set
    # is released when the last row that could use it has passed.
    path_uses: dict[str, int] = {}
    for sequence, role, digest in lost_rows:
        if sequence in links or not digest:
            continue
        for successor in role_sequences.get(role, ()):
            if not later(successor, sequence) or successor not in intact:
                continue
            path = by_sequence[successor]["evidence"]["path"]
            candidates.setdefault(sequence, []).append((successor, path))
            path_needles.setdefault(path, set()).add(digest)
            path_uses[path] = path_uses.get(path, 0) + 1
    carried: dict[str, set[str]] = {}
    too_large: set[str] = set()
    searched = 0
    bytes_read = 0
    for sequence, role, digest in lost_rows:
        if sequence in links or not digest:
            continue
        row_candidates = candidates.get(sequence, [])
        for successor, path in row_candidates:
            digests = carried.get(path)
            if digests is None:
                if path in too_large:
                    continue
                # The budget is enforced on the bytes actually read, not on a
                # separate size probe: a file that grows between the two
                # operations would otherwise be read past both limits, and its
                # newly appended bytes could supply the searched digest while
                # the successor was still classified as intact.
                allowance = min(EVIDENCE_CITATION_SEARCH_BYTES,
                                EVIDENCE_CITATION_SEARCH_TOTAL_BYTES - bytes_read)
                if allowance <= 0:
                    too_large.add(path)
                    continue
                try:
                    with open(path, "rb") as stream:
                        body = stream.read(allowance + 1)
                except OSError:
                    continue
                if len(body) > allowance:
                    # The file does not fit the budget, so it is not searched
                    # to the end and not guessed at. The row whose only link
                    # is a citation inside it stays owed: the gate overstates
                    # the debt instead of hiding it.
                    too_large.add(path)
                    continue
                digests = {needle for needle in path_needles.get(path, ())
                           if needle.encode() in body}
                carried[path] = digests
                bytes_read += len(body)
                searched += 1
            if digest in digests:
                links[sequence] = ("digest-cited", successor)
                break
        for _successor, path in row_candidates:
            path_uses[path] = path_uses.get(path, 0) - 1
            if path_uses[path] <= 0:
                carried.pop(path, None)
                path_needles.pop(path, None)
    stats = {"citation_files_searched": searched, "citation_bytes_read": bytes_read,
             "citation_files_skipped": len(too_large)}
    # The byte relation of every link that names a successor's bytes. The
    # successor is intact, so the digest kept for it while the gate
    # classified the rows is the digest of the bytes now at its path; the
    # lost row's published digest is the one its outcome bound, and its
    # current digest is the file as it now stands. The relation is decided
    # here, not in the reader.
    #
    # A remedy-named successor and a supersession both name a successor whose
    # bytes the plant can compare against the lost row's published bytes, so
    # both carry the relation: a reader of a superseded row can then tell
    # "the published bytes came back" from "the work was carried forward".
    # A digest citation names no successor's bytes in that sense -- its
    # artifact merely carries the row's record digest -- so it keeps the
    # relation that says so plainly.
    byte_relations: dict[int, str] = {}
    digests = current_digests or {}
    for sequence, (kind, successor) in links.items():
        if kind not in ("remedy-name", "supersedes"):
            continue
        lost_row = by_sequence.get(sequence) or {}
        byte_relations[sequence] = byte_relation(
            (lost_row.get("evidence") or {}).get("sha256"),
            digests.get(sequence),
            digests.get(successor))
    return links, stats, byte_relations


SITE_COPY_MAX_FILES = 400_000
"""Entries one bounded site walk visits while looking for an owed row's bytes."""


def _site_copies(home: Path, wanted: dict[str, str]) -> tuple[dict[str, str], bool]:
    """``digest -> path`` for bound files whose bytes survive elsewhere on the site.

    ``wanted`` maps each bound file's digest to its name. The bound-bytes store
    is the publication path's first choice, but a file archived for another
    reason (the discovery prune kept old scans under ``discovery/archive/``)
    holds the same bytes without being in that store. One walk of the site
    visits it, skipping the release, runtime, record, wake and cache trees, and
    hashes only files whose name is wanted; a same-named but different file is
    never counted because the whole file is hashed and compared. The walk stops
    after ``SITE_COPY_MAX_FILES`` visited entries so a huge site cannot make one
    scan unbounded; the second value says whether it stopped that way, because
    a search that did not finish is no evidence that a copy is absent.
    """
    by_name: dict[str, str] = {}
    for wanted_digest, name in wanted.items():
        by_name.setdefault(name, wanted_digest)
    if not by_name:
        return {}, False
    skip = {"runtime", "records", "wakes", "releases", "bound-bytes", "cache",
            "chat", "__pycache__", "worktrees", "backups", "node_modules"}
    found: dict[str, str] = {}
    seen = 0
    truncated = False
    for root, dirs, files in os.walk(home):
        dirs[:] = [d for d in dirs if d not in skip and d[:1] != "."]
        seen += len(files) + len(dirs)
        if seen > SITE_COPY_MAX_FILES:
            truncated = True
            break
        for name in files:
            digest = by_name.get(name)
            if digest is None or digest in found:
                continue
            candidate = Path(root) / name
            try:
                if _file_digest(candidate) == digest:
                    found[digest] = str(candidate)
            except OSError:
                continue
    return found, truncated


def _owed_recovery(home: Path, event: dict, path: str | None, *,
                   site_copies: dict[str, str] | None = None,
                   site_search_truncated: bool = False) -> str:
    """Whether an owed row's bound bytes can still be recovered.

    An owed row is work the gate says was lost. Whether it can be repaired
    depends on the bytes, not on the count: ``held`` means the publication
    kept a copy of the bound bytes (``bound-bytes/<sha256>``) and that copy
    still hashes to the recorded digest, so the row can be re-evidenced from
    bytes the plant holds; ``present`` means no store copy exists but the
    batched search found the digest elsewhere on the site (``site_copies``);
    ``lost`` means the path exists but the bytes are gone and no copy was
    found; ``missing`` means the path does not exist and no copy was found;
    ``unknown`` means the recorded digest is not a sha256, the copy is
    unreadable or does not match, the path cannot be resolved, or the site
    search stopped before it finished (``site_search_truncated``: absence was
    not observed, so it is not evidence). ``held`` and ``present`` are
    recoverable work. A row whose path carries the bound bytes again is not
    owed at all (its class-B defect is gone), so that case is not a value here.
    """
    from .wall import BOUND_BYTES_DIR

    digest = (event.get("evidence") or {}).get("sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        return "unknown"
    try:
        bytes.fromhex(digest)
    except ValueError:
        return "unknown"
    copy = home / BOUND_BYTES_DIR / digest
    try:
        if copy.is_file():
            return "held" if _file_digest(copy) == digest else "unknown"
    except OSError:
        return "unknown"
    if path is None:
        return "unknown"
    if site_copies and digest in site_copies:
        return "present"
    if site_search_truncated:
        return "unknown"
    candidate = Path(path) if os.path.isabs(path) else home / path
    return "lost" if candidate.exists() else "missing"


def _ledger_evidence_binding(home: Path, entries=None, trace=None, *,
                             scan=None) -> dict[str, object]:
    """Check that post-clause wall outcomes bind write-once evidence.

    A ``wall-outcome`` record binds its per-outcome evidence file with
    ``payload.evidence.{path,sha256}`` at record time. The clause
    (``docs/wall-coordination.md``) prescribes four independent
    requirements: an explicitly allowlisted single file under the owned site
    (A), unchanged bytes (B), retained file (C), and a path cited by no other
    outcome (D). ``EVIDENCE_PATH_POLICY`` is a prospective policy version;
    historic rows are re-evaluated and the old scan evidence is not rewritten.
    The sense re-hashes every tape-referenced post-clause outcome's evidence
    and the whole post-clause set (standing audit — the store is append-only,
    so a repaired violation stays flagged). ``latest_bad_roles`` names roles
    in the live window, so the live set is readable beside the count rather than
    re-derived from ``violating``, which lists the standing audit's newest
    rows. ``latest_bad_last`` stamps each live-bad role's last outcome time:
    the live window is the latest outcome per role over the whole post-clause
    set, so it is unbounded in time and an inactive role's row stands until
    current. The allowlist contains direct single files under ``artifacts/``,
    matching traversal are class A.

    The class mix is reported as structured fields, so a consumer reads it
    without parsing the class letters out of the ``violating`` strings.
    ``class_counts`` counts the violating rows carrying each class (a row may
    carry several, so these counts exceed the row count) and ``class_rows``
    counts the rows by their exact class string, whose counts sum to
    ``all_bad``.

    ``permanent_loss`` names the class-B rows: the bound file was amended
    after the binding, so that outcome is dropped from the evidenced-outcome
    count and cannot be rebound (the clause). It sits beside the live window
    because it answers a different question from ``all_bad``: ``all_bad``
    counts every violating row, while ``permanent_loss`` names the outcomes
    whose evidence cannot be recovered. ``permanent_loss_current`` is the
    subset that is still a role's latest outcome — that role is non-compliant
    now and must publish a new outcome with a new artifact — and
    ``permanent_loss_roles`` spreads the class-B rows over the roles that
    hold them, so a reader sees that the loss is spread rather than
    concentrated.

    ``permanent_loss_kind`` names how each class-B row was amended, because the
    two mechanisms are different failures. ``append`` means the bound digest is
    the digest of a prefix of the current file — the bound bytes are still
    there and the file was extended past them; ``rewrite`` means the bound
    bytes are gone; ``unknown`` means the file could not be read, the recorded
    digest is not a sha256, or the prefix search ran out of its byte budget.
    The three counts sum to ``permanent_loss``. This is a name for the failure,
    not a different verdict: the clause treats an edit and an append alike (both
    invalidate the bound digest and drop the outcome from the evidenced count),
    so the class letter and the drift verdict do not move. The search is
    bounded per file and per scan, so a large amended file is left ``unknown``
    rather than guessed at. ``permanent_loss_rewrite_roles`` spreads the
    rewritten rows over the roles that hold them, because a rewrite is the
    failure that destroys the evidence rather than extending it.

    The sample preserves the standing-audit cause, live window, read
    watermark and coverage tier within the pane's clipped prefix.

    The verdict is composed from the gate and the coverage gaps, and each
    state word makes its own claim:

    * ``verified`` — no violating row and no binding-relevant gap. Every
      post-clause outcome binds an eligible, unedited, retained, singly-cited
      evidence file.
    * ``drift`` — the gate holds at least one row: work that was lost and
      that no later, intact outcome re-evidenced. The condition is measured
      and known, so it is named as drift and not as unknown: unknown means
      "could not be determined", and a determined finding does not belong under
      a soft label. It is also repairable, so the count falls under action.
    * ``settled`` — the gate is empty and the standing audit still holds rows.
      Every violation is accounted for — a policy version, an acknowledgement,
      a repair, a citation, recoverable content, or a defect no rule can
      repair — and no repairable work is owed. It is not ``verified``: the
      ledger's history is not clean, and a reader must not be told that it is.
      This is the word for a measured and permanent condition, kept apart from
      ``drift``, which is the word for a repairable one.
    * ``unknown`` — a coverage gap can still hide a bound evidence path, so
      the bound set cannot be derived and the count is a lower bound. A gap
      that binds nothing is reported beside the verdict, with its own count,
      and is not the verdict's reason.

    Every violating row falls into exactly one band, so the bands partition the
    standing audit and their counts sum to ``all_bad``:

    * ``owed`` — the work was lost and nothing re-evidenced it. This is the
      gate, and the only band the plant still owes repairable work on.
    * ``recoverable`` — a class-B row whose bound bytes survive verbatim as a
      prefix of the current file: the content is intact and only the binding
      is broken, so no work was lost.
    * ``disposed`` — a later, intact outcome of the same role declared the
      row's record digest in its structured ``supersedes`` field: the role
      acknowledged and re-evidenced the work.
    * ``rebound`` — a class-B row whose lost artifact a later, intact outcome
      re-bound under the remedy naming. This is a link relation: the
      remedy-named successor may hold the file as it now stands rather than
      the bytes as published, so the byte relation of each such row is
      published per row in ``linked_detail`` — ``restored`` when the published
      bytes came back, ``copy-of-current`` when the work was carried forward
      without them.
    * ``cited`` — a class-B row whose record digest a later, intact outcome's
      artifact carries. This is the weakest relation: a citation cannot be
      told from an audit that cites the row it diagnosed, so these rows keep
      their own band and every one of them is published with the successor
      that cleared it, in ``linked_detail``.
    * ``versioned`` — a class-A row bound before the 2026-10-16 allowlist
      amendment, naming a path inside the owned site. It was compliant under
      the rule then in force, and the current allowlist's exclusion of it is
      labelled as a policy version rather than presented as damage.
    * ``permanent`` — a defect no later rule can repair: a path bound by two
      outcomes, or a path bound after the amendment that the current allowlist
      excludes. It is measured and permanent, so it is not repairable debt and
      the verdict does not call it drift.

    The relation that clears a row is decidable — the structured supersession
    link, the clause's remedy naming, or a digest citation — so the count
    falls when a role re-evidences its own row, and the verdict is reachable.
    A successor must itself be intact: a successor whose own bound file was
    amended moves the loss rather than repairing it, and a link declared by
    another role clears nothing.

    Every cleared row is published with both the band it fell into and the
    link kind that decided it (``linked_detail``), and every still-owed row
    with its band (``owed_detail``). A second reader of these rows therefore
    reads the relation instead of re-deriving it: the band is the gate's own
    name for the row's state and the kind is how it was decided, so the two
    readers cannot drift apart by each holding its own vocabulary.

    The band of **every** violating row is published, in ``row_bands`` and
    indexed by band in ``remediation_band_sequences``. A row that is neither
    cleared nor owed — recoverable, versioned, permanent — appears in no
    detail list, so its band was published only as a count, and a second
    reader could not consume it per row. The rows partition the standing
    audit, so their per-band counts are the band table's counts and a reader
    can check that it consumed the same partition.

    The standing audit stays published as history beside the gate: it is
    append-only, so a repaid row stays in it, and a reader who wants the
    ledger's whole history has it. The live window (``latest_bad_roles``)
    keeps its own meaning — it names who is violating now — but it decides
    nothing. The live window is self-healing: every role publishes again, so
    it empties while the standing audit keeps the loss, and a verdict read
    from it would certify a damaged ledger. The verdict's cause leads the
    sample, so the pane's clipped prefix carries it.

    The gate is published with the work it names, so the debt is actionable
    rather than a number: ``owed_detail`` carries each owed row's tape
    sequence, its role, its class, its record digest and its bound evidence
    path. A role clears its own row by publishing an outcome that declares
    that record digest in its structured ``supersedes`` field; nothing else
    clears it.

    The rows whose defect can never be repaired are counted in
    ``permanent_defect_rows`` and banded as ``permanent``. They are measured
    and permanent, so they are published rather than called repairable debt;
    the verdict's own claim is published beside them in ``verdict_basis``, so
    a reader never has to guess what the state word says about this ledger.

    D counts identical stored path strings. Symlink aliases and traversal are
    not eligible, even when their resolved target is in an allowed directory.
    """
    home = home.resolve()
    report = trace if trace is not None else _no_trace
    # The tape is read through the classifier's own seam, and the record
    # digests its entries name are collected as they stream past: the census
    # of the store then measures exactly the records this reading cannot see,
    # and the tape is read once. A caller that already holds the entries (the
    # scan's shared snapshot) hands them over, and the digests are the same
    # set because a digest is a function of the body that names it.
    named_records: set[str] = set()
    tape_start: list = []
    tape = home / "chat.log"
    report("stage:evidence:named-records:start")
    if scan is not None:
        named_records = scan["named_records"]
        tape_start = scan["tape_start"]
        coverage = scan["coverage"]
    else:
        if entries is None:
            entries = (store_census.tape_entries(tape, home, named_records, tape_start)
                       if tape.exists() else None)
        else:
            entries = list(entries)
            store_census.collect_named(entries, named_records)
            if entries:
                try:
                    tape_start.append(decode_timestamp(entries[0].timestamp))
                except (ValueError, TypeError):
                    pass
        coverage = classify_outcomes(home, EVIDENCE_BINDING_CLAUSE_TIME, entries=entries)
    report("stage:evidence:named-records:done")
    read_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    incomplete = coverage["incomplete"]
    if coverage["unavailable"]:
        return {"id": "sense.ledger.evidence-binding", "state": "unknown",
                "sample": coverage["unavailable"], "kind": "read",
                "coverage_incomplete": len(incomplete), "incomplete": incomplete}
    loaded = [(datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")),
               row["sequence"], row["role"], row["evidence"])
              for row in coverage["events"]]
    if not loaded and not incomplete:
        return {"id": "sense.ledger.evidence-binding", "state": "unknown",
                "sample": "no post-clause outcomes", "kind": "read",
                "coverage_incomplete": 0, "incomplete": []}
    # The population this reading audited, and the one it cannot see. The
    # audited population is the post-clause outcome publications the current
    # tape names; the store holds outcome records the tape does not name. A
    # record's content carries no publication instant, so the census also
    # splits that population by the store file's mtime proxy: older than the
    # clause, between the clause and the tape's start, or newer than the tape
    # start (where the tape covers the time, so a record it does not name lost
    # its entry). The split is published as a proxy beside the whole count.
    report("stage:evidence:census:start")
    eras = ({"clause": EVIDENCE_BINDING_CLAUSE_TIME, "tape_start": tape_start[0]}
            if tape_start else None)
    census = store_census.store_census(home, named_records, eras=eras)
    report("stage:evidence:census:done")
    audited_population = {
        "source": "the current chat tape (chat.log)",
        "kind": "post-clause wall-outcome publications the tape names",
        "size": len(loaded),
        "window_scoped": True,
        "clause_time": EVIDENCE_BINDING_CLAUSE_TIME.isoformat(),
    }
    unaudited_population = {
        "source": "the outcome store (records/)",
        "basis": "store records of kind wall-outcome that no entry of the "
                 "current tape names",
        "size": census.get("wall_outcome"),
        "records_without_tape_entry": census.get("records_without_tape_entry"),
        "store_records": census.get("store_records"),
        "tape_named_records": census.get("tape_named_records"),
        "state": census.get("state"),
        "measured_at": census.get("measured_at"),
        "limit": "a record's content carries no publication instant, so the "
                 "era split rests on the store file's mtime proxy",
    }
    if census.get("eras"):
        unaudited_population["eras"] = census["eras"]
    if census.get("reason"):
        unaudited_population["reason"] = census["reason"]
    path_counts: dict[str, int] = {}
    for _ts, _sequence, _role, evidence in loaded:
        path = evidence.get("path")
        if isinstance(path, str):
            path_counts[path] = path_counts.get(path, 0) + 1
    checked: list[tuple[datetime, int, str, str, str]] = []
    # The mechanism of each class-B row: how the bound file was amended. It is
    # a name for the failure, not a different verdict — the clause treats an
    # edit and an append alike (both invalidate the bound digest and drop the
    # outcome), so the class and the drift verdict do not move. The bytes are
    # read here, in chunks, where the digest is compared anyway; a file whose
    # bytes differ is read a second time for the prefix search, because the
    # search needs the bytes in order and the comparison only needs their
    # digest.
    amendments: dict[int, str] = {}
    # The digest of the bytes now at each bound path, kept so the gate can
    # compare a successor's bytes against a lost row's published bytes and
    # against the file as it now stands, without reading either file again.
    current_digests: dict[int, str] = {}
    prefix_budget = EVIDENCE_PREFIX_SEARCH_TOTAL_BYTES
    report("stage:evidence:hash:start")
    for ts, sequence, role, evidence in loaded:
        path = evidence.get("path")
        digest = evidence.get("sha256")
        file_path = Path(path) if isinstance(path, str) else None
        # One containment check resolves and vets the path; the eligibility,
        # existence/digest and display steps below reuse that resolution
        # instead of resolving the same site path three more times per row.
        location = (_contained_location(home, path, resolved_home=home)
                    if file_path is not None else None)
        if location is not None:
            resolved, parts = location
        else:
            candidate = (file_path if file_path is not None and file_path.is_absolute()
                         else home / file_path if file_path is not None else None)
            try:
                resolved = candidate.resolve() if candidate is not None else None
            except (OSError, RuntimeError):
                resolved = None
            parts = None
        classes: list[str] = []
        if file_path is None or parts is None or not _eligible_parts(parts):
            classes.append("A")
        try:
            if resolved is not None and not resolved.exists():
                classes.append("C")
            else:
                current = _file_digest(resolved) if resolved is not None else None
                if current is not None:
                    current_digests[sequence] = current
                if current != digest:
                    classes.append("B")
                    if current is None:
                        amendments[sequence] = "unknown"
                    else:
                        kind, read = _classify_amendment(
                            resolved, digest, min(EVIDENCE_PREFIX_SEARCH_BYTES, prefix_budget))
                        amendments[sequence] = kind
                        prefix_budget = max(0, prefix_budget - read)
        except OSError:
            classes.append("B")
            amendments[sequence] = "unknown"
        if path_counts.get(path, 0) > 1:
            classes.append("D")
        if location is not None:
            name = resolved.relative_to(home).as_posix()
        else:
            name = _display_path(path, home) if file_path is not None else str(path)
        checked.append((ts, sequence, role, name, "".join(classes)))
    report("stage:evidence:hash:done")
    checked.sort()
    violations = [row for row in checked if row[4]]
    latest: dict[str, tuple[datetime, int, str]] = {}
    for ts, sequence, role, _name, classes in checked:
        latest[role] = (ts, sequence, classes)
    latest_bad_roles = sorted((role, classes) for role, (_ts, _sequence, classes)
                              in latest.items() if classes)
    named_bad = ",".join(f"{role}({classes})" for role, classes in latest_bad_roles) or "none"
    bad_last_rows = [(role, latest[role][0]) for role, _classes in latest_bad_roles]
    bad_last = ",".join(f"{role}@{ts.strftime('%Y-%m-%dT%H:%M:%SZ')}"
                        for role, ts in bad_last_rows) or "none"
    # The class mix, as structured fields. ``class_counts`` counts the
    # violating rows carrying each class, so a row with two classes is counted
    # under both and the counts exceed the row count; ``class_rows`` counts
    # the rows by their exact class string, so its counts sum to ``all_bad``.
    class_counts: dict[str, int] = {}
    class_rows: dict[str, int] = {}
    permanent_loss = 0
    permanent_loss_roles: dict[str, int] = {}
    # How the class-B rows were amended: ``append`` (the bound bytes are still
    # a prefix of the file, so it was extended) against ``rewrite`` (the bound
    # bytes are gone) against ``unknown`` (the file could not be read or the
    # search ran out of budget). The three counts sum to ``permanent_loss``.
    permanent_loss_kind: dict[str, int] = {"append": 0, "rewrite": 0, "unknown": 0}
    permanent_loss_kind_roles: dict[str, int] = {}
    # The standing audit's own attribution: every violating row, whatever its
    # class, spread over the roles that hold it. The class-B subset has its
    # own map above, because a class-B row is a loss the clause cannot undo.
    standing_loss_roles: dict[str, int] = {}
    for _ts, sequence, role, _name, classes in checked:
        if not classes:
            continue
        standing_loss_roles[role] = standing_loss_roles.get(role, 0) + 1
        class_rows[classes] = class_rows.get(classes, 0) + 1
        for letter in set(classes):
            class_counts[letter] = class_counts.get(letter, 0) + 1
        if "B" in classes:
            permanent_loss += 1
            permanent_loss_roles[role] = permanent_loss_roles.get(role, 0) + 1
            kind = amendments.get(sequence, "unknown")
            permanent_loss_kind[kind] = permanent_loss_kind.get(kind, 0) + 1
            if kind == "rewrite":
                permanent_loss_kind_roles[role] = permanent_loss_kind_roles.get(role, 0) + 1
    # A class-B row stays excluded from the evidenced count forever, but it is
    # the role's current outcome only until that role publishes another one.
    # The two counts answer different questions, so the reading reports both.
    permanent_loss_current = sum(1 for _role, (_ts, _sequence, classes)
                                 in latest.items() if "B" in classes)
    permanent_loss_superseded = permanent_loss - permanent_loss_current
    # The coverage gaps, split by what they can hide. A gap that binds no
    # evidence path cannot make the bound set undeterminable: it stays in the
    # report and is not the verdict's reason.
    binding = blocking_gaps(coverage)
    irrelevant = non_blocking_gaps(coverage)
    # The gate: the rows whose work was lost and that no later, intact
    # outcome of the same role re-evidenced. The relation that clears a row
    # is decidable — the structured supersession link, the clause's remedy
    # naming, or a digest citation — so the gate's count falls when a role
    # re-evidences its own row, and the verdict is reachable.
    links, citation_stats, byte_relations = _rebind_links(
        coverage["events"], checked, current_digests)
    by_sequence = {row["sequence"]: row for row in coverage["events"]}
    # Every violating row is placed in exactly one band, so the bands sum to
    # the standing audit and no row is quietly dropped from the accounting.
    # The bands answer different questions:
    #
    # * ``owed``       the work was lost and nothing re-evidenced it: the
    #                   repairable debt, and the gate's own rows.
    # * ``recoverable`` the bound bytes survive verbatim: the content is
    #                   intact and only the binding is broken.
    # * ``disposed``   a later, intact outcome declared the row's record
    #                   digest in its structured field.
    # * ``rebound``    a later, intact outcome bound a remedy-named successor
    #                   of the lost artifact. This is a link relation: the
    #                   successor may be a copy of the file as it now stands
    #                   rather than the bytes as published, so the byte
    #                   relation is published per row beside the band.
    # * ``cited``      a later, intact outcome's artifact carries the row's
    #                   record digest. This is the weakest relation and keeps
    #                   its own band, because a citation cannot be told from
    #                   an audit that cites the row it diagnosed.
    # * ``versioned``  a class-A row bound before the allowlist amendment,
    #                   naming a path inside the owned site: it was compliant
    #                   under the rule then in force.
    # * ``permanent``  a defect no later rule can repair: a path bound by two
    #                   outcomes, or a path bound after the amendment that the
    #                   current allowlist excludes.
    # The owed rows by what can still be done with them, so the gate's count
    # is read as work that can fall (``held``/``present``) beside work that no
    # later rule can repair (``lost``/``missing``) and rows the bytes cannot
    # decide (``unknown``). Their sum is ``owed_rows``.
    owed_recovery: dict[str, int] = {}
    band_counts = {name: 0 for name in EVIDENCE_BAND_NAMES}
    band_roles: dict[str, dict[str, int]] = {name: {} for name in band_counts}
    # The band every violating row falls into, by tape sequence. The band is
    # the relation a reader of these rows needs; the link kind is how the
    # relation was decided. Both are published per row, so a second reader
    # does not have to re-derive one from the other.
    row_bands: dict[int, str] = {}
    # The band of every violating row, published per row. A row that is
    # neither cleared nor owed — recoverable, versioned, permanent — appears
    # in no detail list, so its band was published only as a count; a second
    # reader could not see it per row and had to re-derive it. The rows are
    # collected here, from the same partition, and published whole.
    band_rows: list[dict] = []
    band_sequences: dict[str, list[int]] = {name: [] for name in band_counts}
    gate_rows: list[dict] = []
    policy_version_rows = 0
    # Owed rows are first judged against the bound-bytes store alone; the rows
    # it cannot hold are then searched for once, batched, so the site is walked
    # at most one time per scan regardless of how many rows are owed.
    unresolved_owed: list[tuple[int, str, dict]] = []
    site_copies: dict[str, str] = {}
    for ts, sequence, role, name, classes in violations:
        event = by_sequence.get(sequence) or {}
        link = links.get(sequence)
        link_kind = link[0] if link else None
        versioned_row = ("A" in classes and ts < EVIDENCE_POLICY_AMENDMENT_TIME
                         and contained_evidence_path(home, event.get("evidence", {}).get("path")))
        if versioned_row:
            # The row was compliant under the rule then in force. The count is
            # published over rows, not bands: a row that also lost its content
            # is banded by that loss, and this counter still names the version.
            policy_version_rows += 1
        # The band is decided once, in ``remediation_bands``: the row's own
        # facts in, the band's name out, with the order the clause decides in.
        # A reader that classifies published rows imports the same function
        # instead of re-deriving a band from a link kind.
        band = classify_remediation_band(
            link_kind=link_kind, classes=classes,
            versioned_row=bool(versioned_row),
            amendment=amendments.get(sequence, "unknown"))
        band_counts[band] += 1
        row_bands[sequence] = band
        band_sequences[band].append(sequence)
        band_rows.append({"sequence": sequence, "role": role, "band": band,
                          "classes": classes, "evidence": name})
        roles = band_roles[band]
        roles[role] = roles.get(role, 0) + 1
        if band == "owed":
            # A row is owed because its work was lost, but whether the loss
            # can still be repaired depends on the bytes: a preserved copy is
            # recoverable work, while a rewritten file with no copy is
            # permanent. The two are counted apart so the gate's number names
            # work that can fall.
            recovery = _owed_recovery(
                home, event, (event.get("evidence") or {}).get("path"))
            unresolved_owed.append((sequence, recovery, {
                "sequence": sequence, "role": role, "classes": classes,
                "band": band, "record_sha256": event.get("record_sha256"),
                "evidence": name, "amendment": amendments.get(sequence, "unknown"),
                "recovery": recovery, "_event": event}))
    wanted = {}
    for _sequence, recovery, row in unresolved_owed:
        if recovery in ("lost", "missing"):
            event = row["_event"]
            digest = (event.get("evidence") or {}).get("sha256")
            path = (event.get("evidence") or {}).get("path")
            if isinstance(digest, str) and len(digest) == 64 and path:
                wanted[digest] = os.path.basename(path)
    site_search_truncated = False
    if wanted:
        site_copies, site_search_truncated = _site_copies(home, wanted)
    for _sequence, _recovery, row in unresolved_owed:
        event = row.pop("_event")
        recovery = _owed_recovery(
            home, event, (event.get("evidence") or {}).get("path"),
            site_copies=site_copies,
            site_search_truncated=site_search_truncated)
        row["recovery"] = recovery
        owed_recovery[recovery] = owed_recovery.get(recovery, 0) + 1
        gate_rows.append(row)
    recoverable_rows = band_counts["recoverable"]
    gate_roles: dict[str, int] = {}
    for row in gate_rows:
        gate_roles[row["role"]] = gate_roles.get(row["role"], 0) + 1
    link_kinds: dict[str, int] = {}
    for kind, _successor in links.values():
        link_kinds[kind] = link_kinds.get(kind, 0) + 1
    # Every link that cleared a row, with the successor that cleared it. The
    # citation relation is the weakest of the three, so its rows are published
    # with the successor's artifact: a reader can see which rows rest on a
    # citation and judge it. The byte relation is published on every linked
    # row: for a remedy-named successor and for a supersession it says
    # whether the published bytes came back or the work was merely carried
    # forward, and for a citation it says the link is not a byte relation at
    # all.
    linked_detail = []
    byte_relation_counts: dict[str, int] = {name: 0 for name in EVIDENCE_BYTE_RELATIONS}
    for sequence, (kind, successor) in sorted(links.items()):
        successor_event = by_sequence.get(successor) or {}
        relation = byte_relations.get(sequence, EVIDENCE_BYTE_RELATION_NA)
        if relation in byte_relation_counts:
            byte_relation_counts[relation] += 1
        linked_detail.append({
            "sequence": sequence, "kind": kind, "band": row_bands.get(sequence),
            "successor": successor,
            "role": (by_sequence.get(sequence) or {}).get("role"),
            # The relation this discharge carries: the byte relation for a
            # remedy-named successor and for a supersession, and the relation
            # that says plainly that a citation makes no byte claim at all.
            "byte_relation": relation,
            "successor_evidence": _display_path(
                successor_event.get("evidence", {}).get("path", ""), home)})
    # The rows whose defect can never be repaired: a path bound by two
    # outcomes (the second binding cannot be unbound from an append-only
    # store) and a path bound after the amendment that the current allowlist
    # excludes (the outcome is bound to a path no later rule can make
    # eligible). A class-A row bound before the amendment is not counted here:
    # it was compliant when it was bound, unless it names a path outside the
    # owned site, which was never eligible under any rule. These are defect
    # classes over rows, not a partition — a row can carry a versioned
    # class-A defect and a permanent one at the same time.
    permanent_defect_rows = 0
    permanent_defect_roles: dict[str, int] = {}
    for ts, _sequence, role, _name, classes in violations:
        if "D" in classes:
            permanent = True
        elif "A" in classes:
            # An ineligible path is permanent unless it was compliant when it
            # was bound: a path inside the owned site, bound before the
            # amendment, was eligible under the rule then in force. A path
            # outside the owned site was never eligible under either rule, so
            # it is permanent whatever date it was bound.
            event = by_sequence.get(_sequence) or {}
            versioned = (ts < EVIDENCE_POLICY_AMENDMENT_TIME
                         and contained_evidence_path(home, event.get("evidence", {}).get("path")))
            permanent = not versioned
        else:
            permanent = False
        if not permanent:
            continue
        permanent_defect_rows += 1
        permanent_defect_roles[role] = permanent_defect_roles.get(role, 0) + 1
    # The coverage of the verdict's own counters: the live window is the
    # most recent outcome row of each role, so the verdict's figures speak
    # for one row per role and for no other row. The pair publishes that
    # as a fraction and as the risk among the rows the figures speak for,
    # with the selection rule named beside them, so the fraction cannot be
    # read as a claim about the ledger's whole population.
    verdict_coverage = coverage_pair(
        population=len(checked),
        judged=len(latest),
        judged_violating=len(latest_bad_roles),
        population_violating=len(violations))
    # The bound each policy-version stratum of the audited population
    # supports, quoted per stratum because a bound is exchangeable only
    # within the policy a row was bound under. A stratum with no row has no
    # sample and so no bound; the unaudited store records carry no
    # publication instant, so they cannot be placed in a stratum at all and
    # are named as unnameable rather than folded into a quoted figure.
    stratum_bounds = []
    for name, definition in EVIDENCE_STRATUM_DEFINITIONS.items():
        rows = [row for row in checked
                if ((name == "pre_amendment") is
                    (row[0] < EVIDENCE_POLICY_AMENDMENT_TIME))]
        errors = sum(1 for row in rows if row[4])
        if not rows:
            stratum_bounds.append({"stratum": name, "definition": definition,
                                   "rows": 0, "violating": 0,
                                   "state": EVIDENCE_BOUND_STATE_UNKNOWN,
                                   "reason": EVIDENCE_STRATUM_NO_SAMPLE_REASON})
            continue
        bounds = {("delta_%g" % delta):
                  clopper_pearson_upper(errors, len(rows), delta)
                  for delta in EVIDENCE_BOUND_DELTAS}
        stratum_bounds.append({"stratum": name, "definition": definition,
                               "rows": len(rows), "violating": errors,
                               "state": EVIDENCE_BOUND_STATE_VERIFIED,
                               "bounds": bounds})
    # The bound method, its assumption and the unnameable remainder are
    # published beside the bounds, so a reader never has to guess what the
    # quoted figures rest on or what they exclude. See posterior vs bound note at verdict words (Ioannidis 2005 PPV with R/u): the quoted Clopper-Pearson tail at delta 0.05/0.001 is not a PPV/posterior and does not carry R or u.
    verdict_coverage["bound_method"] = EVIDENCE_BOUND_METHOD
    verdict_coverage["bound_method_definition"] = EVIDENCE_BOUND_METHOD_DEFINITION
    verdict_coverage["bound_assumption"] = EVIDENCE_BOUND_ASSUMPTION
    verdict_coverage["unnameable"] = {"rows": unaudited_population["size"],
                                      "reason": EVIDENCE_UNNAMEABLE_REASON}
    # The verdict. The gate decides the drift, and the standing audit decides
    # the green:
    #
    # * ``drift`` — the gate holds at least one row: work that was lost and
    #   that no later, intact outcome re-evidenced. The condition is measured
    #   and known, so it is named as drift and not as unknown: unknown means
    #   "could not be determined", and a determined finding does not belong
    #   under a soft label. It is also repairable: a role can re-evidence its
    #   own row, so the gate's count falls under action.
    # * ``unknown`` — a coverage gap can still hide a bound evidence path, so
    #   the bound set cannot be derived and the count is a lower bound.
    # * ``settled`` — the gate is empty and the standing audit still holds
    #   rows: every violation is accounted for (a policy version, an
    #   acknowledgement, a repair, a citation, recoverable content, or a
    #   defect no rule can repair) and no repairable work is owed. It is not
    #   ``verified``: the ledger's history is not clean, and the word says so
    #   instead of borrowing a word that means a clean ledger. This is the
    #   word for a measured and permanent condition, kept apart from
    #   ``drift``, which is the word for a repairable one.
    # * ``verified`` — the standing audit holds no violating row at all. This
    #   is clean only against the violation rules this audit runs. A rule the
    #   audit does not run cannot produce a violating row, so a clean result
    #   says nothing about it. Unseen evidence paths are covered separately by
    #   the binding gaps above (``unknown``); unseen violation classes are not.
    # Fixation vs Real (Peirce 1877/1878): settlement of opinion is the sole end of inquiry, but settlement can occur by tenacity, authority, the a priori, or science — all settle doubt, only the last is hypothesized to converge on the Real independently of what anybody thinks. ``verified``/``settled``/``drift``/``unknown`` name settlements by this audit's method now, not convergence in the long run. By Peirce's maxim — "Consider what effects, that might conceivably have practical bearings, we conceive the object of our conception to have. Then, our conception of these effects is the whole of our conception of the object" (Ideas Clear, Jan 1878, https://courses.media.mit.edu/2004spring/mas966/Peirce%201878%20Make%20Ideas%20Clear.pdf) — their meaning is the habits they license: ``drift`` licenses repair, ``settled`` licenses no repairable debt though history remains not clean, ``verified`` licenses nothing owed and nothing hidden. Predecessor: Altman & Bland 1995 misread (discovery.py:7146 "clean only against the violation rules this audit runs") handles coverage; this note handles method — Altman says what the null is clean against, Peirce says what kind of settlement a clean null is.
    # Sources: Peirce, Fixation (Popular Science Monthly 12, Nov 1877) https://www.peirce.org/writings/p107.html (irritation of doubt / settlement of opinion / four methods / Real hypothesis) and Ideas Clear (Popular Science Monthly 12, Jan 1878).
    # Posterior vs bound (Ioannidis 2005): a claim that passes a conventional threshold can still have PPV < 0.5 when pre-study odds are low, power is modest, or bias is present. PPV = (1−β)R/(R−βR+α) without bias, and PPV = ([1−β]R+uβR)/(R+α−βR+u−uα+uβR) with bias u (Table 1-2), where R is the ratio of true to no relationships among those probed, 1−β is power, α the threshold, and u the proportion of non-findings reported as findings through flexible handling. The Clopper-Pearson upper tail quoted in verdict_coverage is a bound under exchangeability at delta 0.05/0.001; it is not a PPV and it is not a posterior and it does not carry R or u. verified/settled/drift/unknown name thresholded findings by this audit's method now, not a posterior probability the ledger is clean.
    # Predecessors: Campbell 1976 (indicator vs quantity -> discharge-strength exposure) and Strathern 1997 (auditability shaping standard); this note handles a third orthogonal failure: even without gaming or shaping, a threshold alone does not make a found absence likely true. Peirce 1877/1878 predecessor same field handles fixation vs Real.
    # Source: Ioannidis, PLoS Medicine 2(8): e124 (2005) https://journals.plos.org/plosmedicine/article/file?id=10.1371/journal.pmed.0020124&type=printable (DOI 10.1371/journal.pmed.0020124), PPV Tables 1-2, bias u definition, six corollaries (smaller studies/effects, more tested relationships, more flexibility, more interest, more teams).
    if gate_rows:
        state = "drift"
    elif binding:
        state = "unknown"
    elif violations:
        state = "settled"
    else:
        state = "verified"
    # The strength of the discharges that emptied the gate. Every linked row
    # is a discharge: it took a row out of the gate. The relation it carried
    # is published per row (``linked_detail``) and counted here, so a reader
    # sees how many of the discharges returned the row's published bytes and
    # how many merely carried the work forward or made no byte claim at all.
    discharge_counts = discharge_strength(
        [row["byte_relation"] for row in linked_detail])
    # The exposure over the discharge dimension: the gate size if only a
    # discharge that returned the row's published bytes counted as clearing
    # the row. It is derived from the counts the reading already computed, so
    # it costs no byte read, and a second reader re-derives it from the
    # published fields alone. The scope is published as data beside the
    # figure, so the figure and the definition that accompanies it cannot be
    # read two ways.
    exposure = discharge_exposure(
        gate_rows=len(gate_rows),
        discharged_rows=len(linked_detail),
        restoring_discharges=discharge_counts.get("restored", 0),
        byte_relation_discharges=sum(
            discharge_counts.get(name, 0) for name in EVIDENCE_BYTE_RELATIONS))
    # The word's own basis, published with it, so a reader never has to guess
    # what the state word claims about this ledger. The bands beside it say
    # how much of the standing loss is a policy version, an acknowledgement, a
    # repair, a citation, recoverable content, a permanent defect, and work
    # still owed. The discharge strength beside it says how strong those
    # repairs were: the word ``settled`` is not read at the strength of a
    # discharge that returned the published bytes unless the numbers say so.
    # Fixation vs Real — see verdict words above (Peirce 1877 https://www.peirce.org/writings/p107.html): settlement of opinion is the sole end of inquiry — this basis is the habit's strength (bands + discharge) for the settlement named there; it does not promote a method-local settlement to convergence on the Real.
    verdict_basis = (
        f"owed={len(gate_rows)} of which recoverable="
        f"{owed_recovery.get('held', 0)} "
        f"permanent={owed_recovery.get('lost', 0) + owed_recovery.get('missing', 0)} "
        f"undecided={owed_recovery.get('unknown', 0)}: violating rows whose work "
        f"was lost and that no later intact outcome re-evidenced "
        f"(all_bad={len(violations)}; "
        f"cited={band_counts['cited']} rebound={band_counts['rebound']} "
        f"disposed={band_counts['disposed']} recoverable={recoverable_rows} "
        f"versioned={band_counts['versioned']} permanent={band_counts['permanent']}; "
        f"discharged={len(linked_detail)} restored={discharge_counts.get('restored', 0)} "
        f"copy_of_current={discharge_counts.get('copy-of-current', 0)} "
        f"unrelated={discharge_counts.get('unrelated', 0)} "
        f"unknown={discharge_counts.get('unknown', 0)} "
        f"not_a_byte_relation={discharge_counts.get(EVIDENCE_BYTE_RELATION_NA, 0)}; "
        f"exposure_scope={exposure['exposure_scope']} "
        f"gate_if_only_restoring_counted={exposure['gate_if_only_restoring_counted']})")
    # Field order is the pane's visible-prefix order, not a listing order: the
    # pane clips a sample to 120 cells, so a verdict whose cause sits past that
    # prefix reaches the reader with every visible field clean. The verdict's
    # own cause leads — the gate's count, then the standing audit it is a
    # part of — then the live window, then the read watermark that bounds
    # them, then the coverage tier. The band decomposition is published beside
    # the verdict in the reading's structured fields, so it does not spend the
    # pane's scarce prefix.
    parts = [f"owed={len(gate_rows)} "
             f"owed_recoverable={owed_recovery.get('held', 0) + owed_recovery.get('present', 0)} "
             f"all_bad={len(violations)} "
             f"permanent_loss={permanent_loss} "
             f"latest_bad={len(latest_bad_roles)} latest_bad_roles={named_bad} "
             f"latest_bad_last={bad_last} read_at={read_at} "
             f"bound={len(checked)} latest_roles={len(latest)}"]
    if incomplete:
        parts.append(f"coverage_incomplete={len(incomplete)} binding_gaps={len(binding)} sequences=" +
                     ",".join(str(row["sequence"]) for row in incomplete[:3]))
    if gate_rows:
        parts.append("owed_roles=" + ",".join(
            f"{role}:{count}" for role, count in sorted(gate_roles.items())))
    if violations:
        parts.append("violating=" + " ".join(
            f"{role}@{ts.strftime('%Y-%m-%dT%H:%M:%SZ')}:{name}({classes})"
            for ts, _sequence, role, name, classes in violations[-3:][::-1]))
        if len(violations) > 3:
            parts.append(f"+{len(violations) - 3}more")
    return {"id": "sense.ledger.evidence-binding",
            "state": state,
            "sample": " ".join(parts), "kind": "read", "read_at": read_at,
            "policy": EVIDENCE_PATH_POLICY,
            "verdict_basis": verdict_basis,
            "bound": len(checked), "latest_roles": len(latest),
            "latest_bad": len(latest_bad_roles),
            "latest_bad_roles": [f"{role}({classes})" for role, classes in latest_bad_roles],
            "latest_bad_last": [f"{role}@{ts.strftime('%Y-%m-%dT%H:%M:%SZ')}"
                                for role, ts in bad_last_rows],
            "all_bad": len(violations), "permanent_loss": permanent_loss,
            "permanent_loss_current": permanent_loss_current,
            "permanent_loss_superseded": permanent_loss_superseded,
            "permanent_loss_roles": permanent_loss_roles,
            "permanent_loss_kind": permanent_loss_kind,
            "permanent_loss_rewrite_roles": permanent_loss_kind_roles,
            # Every violating row, attributed to the role that holds it.
            "standing_loss_roles": standing_loss_roles,
            # The gate: the violating rows the plant still owes work on. The
            "owed_rows": len(gate_rows),
            # The gate's rows by what can still be done: ``owed_recoverable``
            # is the work that can fall (the bound bytes are held in
            # ``bound-bytes/`` or verified elsewhere on the site) and
            # ``owed_permanent`` the rows no later rule can repair (bytes gone,
            # no copy). Together with ``owed_undecided`` they sum to
            # ``owed_rows``.
            "owed_recoverable": (owed_recovery.get("held", 0)
                                  + owed_recovery.get("present", 0)),
            "owed_permanent": (owed_recovery.get("lost", 0)
                               + owed_recovery.get("missing", 0)),
            "owed_undecided": owed_recovery.get("unknown", 0),
            "owed_recovery": dict(sorted(owed_recovery.items())),
            "owed_roles": dict(sorted(gate_roles.items())),
            "owed_detail": gate_rows,
            # The class mix of the gate's own rows, so a reader sees how much
            # of the debt is lost work and how much is a binding defect.
            "owed_by_class": {
                classes: sum(1 for row in gate_rows if row["classes"] == classes)
                for classes in sorted({row["classes"] for row in gate_rows})},
            # The bands every violating row falls into. They partition the
            # standing audit, so their counts sum to ``all_bad``.
            "remediation_bands": {"versioned": band_counts["versioned"],
                                  "permanent": band_counts["permanent"],
                                  "disposed": band_counts["disposed"],
                                  "rebound": band_counts["rebound"],
                                  "cited": band_counts["cited"],
                                  "recoverable": band_counts["recoverable"],
                                  "owed": band_counts["owed"]},
            "remediation_band_roles": {name: dict(sorted(roles.items()))
                                        for name, roles in band_roles.items() if roles},
            # The relation each band decides, so the band table states what it
            # claims instead of leaving the reader to infer it from the name.
            "remediation_band_relations": dict(EVIDENCE_BAND_RELATIONS),
            # The band of every violating row, published per row and keyed by
            # the tape sequence, so a second reader reads the relation instead
            # of re-deriving it and can see the rows that no detail list
            # carries — recoverable, versioned, permanent. The rows partition
            # the standing audit: their per-band counts are the band table's,
            # so a reader can check that it consumed the same partition.
            "row_bands": sorted(band_rows, key=lambda row: row["sequence"]),
            # The same partition, indexed by band, so the rows of one band
            # are one lookup instead of a scan of every row.
            "remediation_band_sequences": {
                name: sorted(sequences) for name, sequences in band_sequences.items()
                if sequences},
            # How the rebound rows' bytes relate to the bytes they published:
            # restored (the content came back), copy-of-current (the work was
            # carried forward and the published bytes did not come back),
            # unrelated, or unknown.
            "remediation_byte_relations": byte_relation_counts,
            # The strength of the discharges that emptied the gate: how many
            # of them returned the row's published bytes, and how many merely
            # carried the work forward. Published beside the band table so a
            # reader can see the strength of the repairs the verdict counts.
            "discharge_strength": discharge_counts,
            # What each discharge relation claims, and which of them returns
            # the published bytes, so a reader re-derives the exposure below
            # from published fields alone.
            "discharge_relations": {
                name: dict(claims) for name, claims in
                EVIDENCE_DISCHARGE_RELATIONS.items()},
            # The exposure over the discharge dimension: the gate size if only
            # a discharge that returned the row's published bytes counted as
            # clearing the row. The scope is published beside the figure and
            # every scope carries its own definition, so the figure and the
            # definition that accompanies it cannot be read two ways.
            "discharge_exposure": dict(exposure),
            "discharge_exposure_definition": (
                exposure["exposure_scopes"][exposure["exposure_scope"]]["definition"]),
            # The coverage of the verdict's own figures: the fraction of the
            # audited population the live window speaks for, and the risk
            # among the rows it does speak for, with the selection rule,
            # the bound method and its assumption, and the unnameable
            # remainder published beside them. A second reader re-derives
            # the pair from the published counts alone.
            "verdict_coverage": verdict_coverage,
            # The distribution-free upper bound on a fresh row's violation
            # rate, quoted per policy-version stratum because a bound is
            # exchangeable only within the policy a row was bound under. A
            # stratum with no row has no sample and reads UNKNOWN; the rows
            # the reading cannot place in a stratum are named beside them.
            "verdict_stratum_bounds": stratum_bounds,
            "discharge_exposure_scopes": sorted(EVIDENCE_EXPOSURE_SCOPES),
            # The population this reading audited, and the population it could
            # not see. ``all_bad`` counts rows of the audited population, so
            # the audited population's source and size are published beside
            # it; the store holds outcome records the tape does not name, and
            # their number is published beside that.
            "audited_population": audited_population,
            "unaudited_population": unaudited_population,
            # The rows whose defect can never be repaired, and the class-A rows
            # split by the policy version they were bound under. A
            # policy-version row is a labelled reassessment, not damage.
            "permanent_defect_rows": permanent_defect_rows,
            "permanent_defect_roles": dict(sorted(permanent_defect_roles.items())),
            "policy_version_rows": policy_version_rows,
            "policy_version_current_rows": sum(
                1 for ts, _sequence, _role, _name, classes in violations
                if "A" in classes and ts >= EVIDENCE_POLICY_AMENDMENT_TIME),
            # How the re-evidencing rows were linked, by relation, and every
            # link with the successor that made it. The citation relation is
            # the weakest, so its rows are published with their successor's
            # artifact: a reader can see which rows rest on a citation.
            "rebind_link_kinds": link_kinds,
            "linked_detail": linked_detail,
            # What the citation search cost and what it could not read, so a
            # reader knows the gate overstates the debt rather than hiding it.
            "citation_files_searched": citation_stats["citation_files_searched"],
            "citation_bytes_read": citation_stats["citation_bytes_read"],
            "citation_files_skipped": citation_stats["citation_files_skipped"],
            "class_counts": class_counts, "class_rows": class_rows,
            "coverage_incomplete": len(incomplete), "incomplete": incomplete,
            # The gaps that can still hide a bound evidence path, and the ones
            # that bind nothing and so cannot. The second group is reported
            # beside the verdict and is not its reason.
            "binding_gaps": [row["sequence"] for row in binding],
            "irrelevant_gaps": [row["sequence"] for row in irrelevant],
            "event_sequences": [row["sequence"] for row in coverage["events"]],
            "violations": [f"{role}@{ts.strftime('%Y-%m-%dT%H:%M:%SZ')}:{name}({classes})"
                           for ts, _sequence, role, name, classes in violations]}

SPACE_SOURCE = "http://127.0.0.1:8765/node/note3"
#: The space boundary's producer contract, owned by the named adapter so every
#: reader of that boundary checks the same one.
SPACE_PRODUCER = space_text.SPACE_PRODUCER
SPACE_VALIDITY_SECONDS = 30.0
# A null gap that persists across reads for at least this long, with the light
# channel's own sequence unmoving, is a sustained source freeze rather than a
# dropout. The identity is the light channel's (session, sequence): the node
# cursor is not part of it, because two preserved malformed lines advanced the
# cursor 265954 -> 265956 with the light sequence unmoved and split one
# continuous freeze into two namings. The threshold sits in the gap between the
# measured widths: seconds-wide dropouts resolve between reads, a stopped
# producer does not.
SPACE_FROZEN_MIN_SECONDS = 60.0


def _space_number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _space_utc(value: object) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("missing UTC offset")
    return parsed.timestamp()


def _space_stamp(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")


def _space_age(seconds: float) -> str:
    """Compact age for the pane; a reader must see how stale a sample is."""
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d{hours}h"
    if hours:
        return f"{hours}h{minutes}m"
    if minutes:
        return f"{minutes}m{secs}s"
    return f"{secs}s"


def _space_light_age(light: dict, now: float) -> str | None:
    """Name the last validated sample and its host-receipt age so an UNKNOWN
    reading still says how stale the feed is, not only that it is not current.

    DM 34981 measured a span (consumer_receipt - phone_sample = latency +
    skew), not a skew directly. Skew is bounded above by the minimum observed
    span; the producer's retained-window bound was 23929-26622ms (n=32) at the
    2026-10-13 investigation and is recomputed each render (bound observed live
    at 25739ms, 12:11Z). Age is computed against ``consumer_receipt_epoch_s`` —
    the host-side arrival stamp — not ``phone_sample_epoch_s``. The phone stamp
    is behind by design and would report false staleness on a healthy feed.
    """
    receipt = light.get("consumer_receipt_epoch_s")
    if not _space_number(receipt) or receipt < 0 or receipt > now:
        return None
    return f"last-receipt={_space_stamp(receipt)} age={_space_age(now - receipt)}"


def _space_endpoint(item: dict) -> tuple[float, float]:
    """Validate one light endpoint's shape and causality.

    The span (receipt - phone = latency + skew) has no upper bound: phone clock
    skew behind the host is measured at ~25.5 s and can grow, so a span-based
    validity check would reject healthy samples. Staleness is checked against
    the receipt (host-side arrival) separately, not here.
    """
    phone, receipt = item["phone_sample_epoch_s"], item["consumer_receipt_epoch_s"]
    if (not _space_number(phone) or not _space_number(receipt)
            or type(item["sequence"]) is not int or item["sequence"] < 0
            or not _space_number(item["lux"]) or item["lux"] < 0
            or receipt < phone):
        raise ValueError("invalid endpoint")
    return phone, receipt


def _space_span_negative(item: object) -> bool:
    """Whether an endpoint's host receipt precedes its own phone sample.

    A negative span is impossible on a healthy feed — the host cannot receive a
    sample before the phone stamped it — so it names a clock or provenance
    anomaly rather than an unusable field.
    """
    if not isinstance(item, dict):
        return False
    phone, receipt = item.get("phone_sample_epoch_s"), item.get("consumer_receipt_epoch_s")
    return _space_number(phone) and _space_number(receipt) and receipt < phone


def _space_clock_bound(light: object) -> str | None:
    """The publisher's own clock-skew bound, carried as opaque text.

    The boundary recomputes it each render from retained acquisition spans
    (received-collected = latency + host_wall - phone_wall; latency >= 0 so
    the minimum span bounds the behind-skew). The reader never parses it:
    a bound that will not read as text is absence, not a verified zero.
    """
    from .space_text import nonblank

    if not isinstance(light, dict):
        return None
    return nonblank(light.get("status_reason"))


def _space_offset_compensated_span(node: object, light: object, now: float) -> str | None:
    """How much of a flagged receipt span the producer's own clock offset explains.

    ``acquisition_span_ms`` is host receipt wall time minus phone sample wall
    time, so it carries the measured phone/host skew. When the same node's
    ``clock_domain`` is current and internally consistent, subtract its offset
    to name the receipt latency a reader would otherwise misread as a long
    delay. It never changes the producer's delayed verdict: absent, stale or
    inconsistent offset evidence yields None.
    """
    if not isinstance(node, dict) or not isinstance(light, dict):
        return None
    raw = light.get("acquisition_span_ms")
    if (isinstance(raw, bool) or not isinstance(raw, (int, float))
            or not math.isfinite(raw) or raw < 0):
        return None
    reading = space_text.decode_clock_domain(node.get("clock_domain"))
    if reading is None or reading["status"] != "ok":
        return None
    nominal = reading["offset_nominal_s"]
    lower = reading["offset_min_s"]
    upper = reading["offset_max_s"]
    observed = reading["observed_at_epoch_s"]
    validity = reading["validity_seconds"]
    samples = reading["samples"]
    if (nominal is None or lower is None or upper is None
            or observed is None or validity is None
            or validity <= 0 or samples <= 0
            or lower > upper or not lower <= nominal <= upper
            or observed > now or now - observed > validity):
        return None
    span = raw / 1000.0
    compensated = span - nominal
    if compensated < 0:
        return None
    low, high = max(0.0, span - upper), span - lower
    if low == high:
        return ("%.1fs after subtracting the measured %.1fs host-minus-phone clock offset"
                % (compensated, nominal))
    return ("%.1fs after subtracting the measured %.1fs host-minus-phone clock offset "
            "(range %.1f-%.1fs)" % (compensated, nominal, low, high))


class _SpaceEventRefused(Exception):
    """A historical transition the reader will not retain, naming its failed predicate.

    The reason travels to the pane verbatim, so the routine class must not read
    like the defects: a transition older than the producer's own validity is
    expected on nearly every read, while an identity, phone-span, receipt-order,
    future-receipt or bucket contradiction means the publisher's referent or
    clock changed. Collapsing them into one string made a regression and routine
    expiry the same reading.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _space_light(data: object, now: float) -> dict:
    """Validate original evidence; publication and polling never renew a sample."""
    row = {"id": "sense.space.light", "kind": "read", "state": "unknown",
           "reason": "malformed-boundary", "sample": "Note3 light UNKNOWN: malformed-boundary",
           "current_lux": None, "event_id": None, "historical_transition": None,
           "clock_uncertainty": "phone/host clock agreement unverified",
           "clock_bound": None}

    def unknown(reason: str, detail: str | None = None) -> dict:
        row.update(state="unknown", reason=reason, current_lux=None, event_id=None,
                   sample=f"Note3 light UNKNOWN: {reason}"
                          + (f" {detail}" if detail else "")
                          + f"; provenance={SPACE_SOURCE}")
        return row

    try:
        if (type(data["schema_version"]) is not int or data["schema_version"] != 1
                or data["producer"] != SPACE_PRODUCER or not isinstance(data["nodes"], list)):
            return unknown("invalid-schema-or-producer")
        nodes = [node for node in data["nodes"] if node["node"] == "note3"]
        if len(nodes) != 1:
            return unknown("missing-or-duplicate-note3")
        node = nodes[0]
        # Retain only the owned Note3 boundary; never forward other devices.
        row["boundary"] = {"schema_version": data["schema_version"], "producer": data["producer"],
                           "generated_at_utc": data["generated_at_utc"], "nodes": [node]}
        if (node["source"] != SPACE_SOURCE or not isinstance(node["session"], str)
                or not node["session"].strip() or type(node["cursor"]) is not int):
            return unknown("invalid-provenance")
        row["provenance"] = {"source": node["source"], "session": node["session"]}
        row["historical_transition"] = node.get("last_light_transition")
        if node["backlog_page_pending"] is not False:
            return unknown("backlog-or-missing-coverage")
        if node["transport"] != "reachable" or node["last_error"] is not None:
            return unknown("transport-not-current")
        light = node["light"]
        validity = light["validity_seconds"]
        if not _space_number(validity) or validity <= 0:
            return unknown("invalid-validity")
        validity = min(validity, SPACE_VALIDITY_SECONDS)
        row["validity_seconds"] = validity
        if light["units"] != "lux":
            return unknown("invalid-light-units")
        if light["lux"] is None:
            # A published sample without a lux value is a source coverage gap,
            # not a corrupt file: keep it distinguishable so a dropout reads as
            # itself instead of "malformed-boundary". When the producer's own
            # node-state verdict declares it is deliberately not delivering, the
            # absent channel is that declared silence, so the reading names the
            # declaration rather than blaming the light channel for a
            # producer-wide stop it cannot see from here.
            declared = space_text.decode_node_state(node.get("node_state"))
            return unknown(declared or "light-null-gap", _space_light_age(light, now))
        if (light["status"] != "fresh-clock-conditional"
                or light["delayed_at_receipt"] is not False):
            # Name the producer condition that failed beside the receipt age: with a
            # healthy feed the receipt age can read "age=4s" while the sample is still
            # UNKNOWN because the producer flagged delayed_at_receipt (receipt span
            # ~52 s, mostly phone/host clock offset; 2026-12-31). A reader could not
            # tell "not current" from "delayed" otherwise.
            why = []
            if light["status"] != "fresh-clock-conditional":
                why.append("status=%s" % light["status"])
            if light["delayed_at_receipt"] is True:
                span = light.get("acquisition_span_ms")
                if _space_number(span) and span >= 0:
                    span_text = "receipt span %.1fs" % (span / 1000.0)
                    explained = _space_offset_compensated_span(node, light, now)
                    if explained:
                        span_text += "; " + explained
                    why.append("delayed_at_receipt (%s)" % span_text)
                else:
                    why.append("delayed_at_receipt")
            age = _space_light_age(light, now)
            producer = "producer: " + ", ".join(why) if why else None
            detail = "; ".join(part for part in (age, producer) if part)
            return unknown("light-not-current-or-delayed", detail or None)
        phone, receipt = _space_endpoint(light)
        if node["cursor"] < light["sequence"]:
            return unknown("invalid-sequence")
        collection_age = light["age_ms_at_phone_collection"]
        if not _space_number(collection_age) or not 0 <= collection_age <= validity * 1000:
            return unknown("invalid-or-stale-collection-age")
        generated, poll = _space_utc(data["generated_at_utc"]), _space_utc(node["last_poll_utc"])
        # Phone stamps sit behind the host by design: the measured quantity
        # is a span (receipt - phone = latency + skew), so skew is bounded
        # above by the smallest observed span, never read directly.
        # phone_sample_epoch_s is excluded from staleness: it would report
        # false staleness on a healthy feed. Receipt is the host-side arrival
        # stamp and is the correct validity referent.
        times = (receipt, generated, poll)
        if any(value > now for value in times):
            return unknown("clock-future")
        if any(now - value > validity for value in times):
            return unknown("stale-original-evidence", _space_light_age(light, now))
        row.update(state="verified", reason="fresh-clock-conditional",
                   current_lux=light["lux"], sequence=light["sequence"],
                   expires_epoch_s=min(times) + validity,
                   clock_bound=_space_clock_bound(light),
                   sample=(f"Note3 {light['lux']:g}lux #{light['sequence']} fresh-clock-conditional; "
                           f"phone={_space_stamp(phone)} receipt={_space_stamp(receipt)}; "
                           f"validity={validity:g}s provenance={node['source']} session={node['session']}"))
        event = node.get("last_light_transition")
        if isinstance(event, dict):
            try:
                event_validity = event["validity_seconds"]
                if not _space_number(event_validity) or event_validity <= 0:
                    raise _SpaceEventRefused("event-malformed-shape")
                event_validity = min(validity, event_validity)
                start, end = event["from"], event["to"]
                if any(_space_span_negative(point) for point in (start, end)):
                    raise _SpaceEventRefused("event-receipt-before-phone")
                start_phone, start_receipt = _space_endpoint(start)
                end_phone, end_receipt = _space_endpoint(end)
                if (event["kind"] != "measured_light_bucket_transition"
                        or event["source"] != node["source"] or event["session"] != node["session"]
                        or event["event_id"] != f"note3:{node['session']}:{end['sequence']}"
                        or not start["sequence"] < end["sequence"] <= light["sequence"]):
                    raise _SpaceEventRefused("event-identity-mismatch")
                if not 0 <= end_phone - start_phone <= event_validity:
                    raise _SpaceEventRefused("event-phone-span")
                if end_receipt < start_receipt:
                    raise _SpaceEventRefused("event-receipt-order")
                if any(value > now for value in (start_receipt, end_receipt)):
                    raise _SpaceEventRefused("event-window-future")
                buckets = tuple(math.floor(math.log2(1 + point["lux"])) for point in (start, end))
                if (buckets[0] == buckets[1] or type(event["bucket_from"]) is not int
                        or type(event["bucket_to"]) is not int
                        or buckets != (event["bucket_from"], event["bucket_to"])):
                    raise _SpaceEventRefused("event-bucket-mismatch")
                if any(now - value > event_validity for value in (start_receipt, end_receipt)):
                    raise _SpaceEventRefused("event-window-expired")
                row["event_id"] = event["event_id"]
                row["event_sequence"] = end["sequence"]
                row["event_sample"] = (
                    f"historical measured light change #{start['sequence']} {start['lux']:g}lux"
                    f" -> #{end['sequence']} {end['lux']:g}lux; "
                    f"phone={_space_stamp(start_phone)}->{_space_stamp(end_phone)}; "
                    f"fresh-clock-conditional provenance={node['source']} session={node['session']}")
            except _SpaceEventRefused as refused:
                row["event_reason"] = refused.reason
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                row["event_reason"] = "event-malformed-shape"
        return row
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return unknown("malformed-boundary")


def _space_light_frozen(row: dict, previous: dict | None, now: float) -> bool:
    """Whether a null sample has persisted as a sustained source freeze.

    A seconds-wide dropout resolves between two reads, so the next read of the
    same stream publishes a fresh sample; only a light channel that has stopped
    keeps the same absent sequence across reads. The streak identity is the
    light channel's own ``(session, sequence)``: the node cursor advances on any
    delivered record, including malformed or non-light lines, so it cannot tell
    a live light channel from a stopped one and is not part of the identity. The
    comparison is against the retained origin of the reader's own current null
    streak, never against publication or polling activity, which cannot renew a
    sample.
    """
    if row.get("reason") != "light-null-gap" or not isinstance(previous, dict):
        return False
    if previous.get("reason") != "light-null-gap":
        return False
    nodes = (row.get("boundary") or {}).get("nodes") or [{}]
    node = nodes[0] if nodes else {}
    session = (row.get("provenance") or {}).get("session")
    try:
        interval = now - float(previous.get("read_epoch_s"))
    except (TypeError, ValueError):
        return False
    return (previous.get("session") == session
            and previous.get("sequence") == (node.get("light") or {}).get("sequence")
            and interval >= SPACE_FROZEN_MIN_SECONDS)


def _space_light_stream_record(home: Path) -> dict | None:
    """The reader's own previous null observation, or None.

    A missing or unreadable record means the duration class cannot be judged, so
    the reading keeps the single-read name rather than claiming a freeze.
    """
    try:
        text = (home / "discovery" / "space-light-stream.json").read_text(encoding="utf-8")
    except OSError:
        return None
    return space_text.decode_stream_record(text)


def _space_light_name_freeze(home: Path, row: dict, now: float) -> dict:
    """Name a sustained freeze in place; the age detail of the gap is kept."""
    previous = _space_light_stream_record(home)
    if not _space_light_frozen(row, previous, now):
        return row
    light = row["boundary"]["nodes"][0]["light"]
    detail = _space_light_age(light, now)
    row.update(reason="light-stream-frozen",
               sample="Note3 light UNKNOWN: light-stream-frozen"
                      + (f" {detail}" if detail else "")
                      + f"; provenance={SPACE_SOURCE}"
                      + "; this is the body-app light stream only, separate from the"
                        " adb sampler row (ch0 calibrated 0-14 lux only)")
    _space_light_record_freeze(home, row, previous, now)
    return row


def _space_light_identity(row: dict) -> tuple | None:
    """The streak identity a naming belongs to, or None if the row carries none.

    The identity is the light channel's own ``(session, sequence)`` — the pair
    the retention rule compares — so a null streak whose sequence advanced is a
    new streak rather than a longer freeze, and a second freeze instance re-arms
    the onset record. The node cursor is excluded: it advances on any delivered
    record, so a cursor-only advance during one stopped light channel must not
    split the streak.
    """
    provenance = row.get("provenance") or {}
    nodes = (row.get("boundary") or {}).get("nodes") or [{}]
    node = nodes[0] if nodes else {}
    session = provenance.get("session")
    sequence = (node.get("light") or {}).get("sequence")
    # The retention rule compares the identity with plain equality, so a JSON
    # number sequence must remain recordable; only values that cannot name a
    # freeze at all are rejected.
    if not isinstance(session, str) or not _space_number(sequence):
        return None
    return session, sequence


def _space_light_freeze_record(home: Path) -> dict | None:
    """The reader's own freeze onset record, or None.

    A missing or unreadable record means no onset has been recorded, so the
    naming episode routes as a first onset rather than as a continuation.
    """
    try:
        text = (home / "discovery" / "space-light-freeze.json").read_text(encoding="utf-8")
    except OSError:
        return None
    return space_text.decode_stream_record(text)


def _space_light_append_freeze_event(home: Path, written: dict,
                                     superseded: object) -> None:
    """Append one onset event to the retained freeze log.

    The onset record names the current streak in place, so each new streak
    replaces the previous event's bytes with its own. This log keeps every
    onset: the entry is the onset record at its naming, plus the superseded
    record's last read when a previous freeze it replaces had been observed,
    so an earlier event's span stays visible after its record is gone. One
    line per onset — a continuing streak names again without a second line,
    and the log lives under the same publication lock as the record.

    The log is audit evidence, not a reading input, so a failing append must
    not fail the reading: the onset record and the routed event remain, and a
    later onset appends again.
    """
    entry = dict(written)
    if isinstance(superseded, dict):
        last_read = superseded.get("last_read_epoch_s")
        if _space_number(last_read):
            entry["superseded_last_read_epoch_s"] = last_read
    try:
        path = home / "discovery" / "space-light-freeze-history.jsonl"
        with path.open("a", encoding="utf-8") as log:
            log.write(space_text.encode_stream_record(entry))
    except OSError:
        # Losing an audit line must not lose the reading or the route; the next
        # onset appends again, and the record above is the naming's evidence.
        pass


# Two rows the queue writes ~5 s apart: a queue more than this far ahead of the
# delivered sample has samples the boundary has not carried, so the stop is in
# delivery; within it, the phone stopped measuring.
SPACE_LIGHT_PROBE_AHEAD_S = 10.0


def _space_light_producer_tail(home: Path, light: dict) -> str:
    """Whether the phone's light log measured past the delivered sample.

    The routed freeze event says the consumer stream stopped, not why: on
    2026-12-21 the 19:47Z freeze was a delivery stall (the queue ran 27 minutes
    ahead and the backlog arrived), while the 22:15Z one was the phone and the
    adb attachment going silent together. The body-app queue log is the
    producer's own record, so its newest light stamp against the delivered
    sample's phone stamp separates the two without a host-clock offset: both
    stamps are the phone's clock.
    """
    samples = _note3_queue_light_samples(
        (home / "body" / "space.json").resolve().parent
        / "queues" / "note3.observations.log")
    if not samples:
        return "queue-log-absent-or-no-light-rows"
    newest_epoch, newest_lux = max(samples)
    delivered = light.get("phone_sample_epoch_s")
    if not isinstance(delivered, (int, float)) or not _space_number(delivered):
        return f"newest-queued={_space_stamp(newest_epoch)} lux={newest_lux:g}; delivered sample unrecorded"
    ahead = newest_epoch - float(delivered)
    verdict = "delivery-stopped" if ahead > SPACE_LIGHT_PROBE_AHEAD_S else "measurement-stopped"
    return (f"newest-queued={_space_stamp(newest_epoch)} lux={newest_lux:g}"
            f" ahead-of-delivered={ahead:g}s -> {verdict}")


def _space_light_record_freeze(home: Path, row: dict, previous: dict | None,
                               now: float) -> None:
    """Record a freeze onset once per streak and route it once.

    A sustained freeze is named on every read of the stopped stream, so the
    onset record is keyed by the streak identity. The first naming of a streak
    writes the onset epochs beside the retention record and routes one
    addressed event naming the class and the age token; later namings of the
    same streak only advance the last-read epoch. A recurrence then cannot end
    before the event is routed, and the detection interval is the naming
    cadence rather than the stored-scan cadence, whose gaps are unbounded.
    Each onset is also appended to the append-only
    ``space-light-freeze-history.jsonl`` log, because naming a new streak
    overwrites the previous onset record in place; the log is the retained
    audit trail of every event, one line per onset.

    Deciding, recording and routing share one publication lock: two panes can
    name the same streak in the same second, and the once-per-streak guarantee
    must not depend on which write lands first.
    """
    identity = _space_light_identity(row)
    if identity is None:
        return
    session, sequence = identity
    cursor = row["boundary"]["nodes"][0].get("cursor")
    onset = previous.get("read_epoch_s") if isinstance(previous, dict) else None
    light = row["boundary"]["nodes"][0]["light"]
    detail = _space_light_age(light, now)
    producer = _space_light_producer_tail(home, light)
    root = home / "discovery"
    with publication_lock(home):
        record = _space_light_freeze_record(home)
        continuing = (isinstance(record, dict)
                      and record.get("class") == "light-stream-frozen"
                      and record.get("session") == session
                      and record.get("sequence") == sequence)
        if continuing:
            record.update(last_read_epoch_s=now, age_token=detail)
            written = record
        else:
            written = {"class": "light-stream-frozen", "session": session,
                       "cursor": cursor, "sequence": sequence,
                       "onset_epoch_s": onset, "named_epoch_s": now,
                       "last_read_epoch_s": now, "age_token": detail}
        try:
            root.mkdir(parents=True, exist_ok=True)
            temporary = root / f".space-light-freeze-{os.getpid()}.tmp"
            temporary.write_text(space_text.encode_stream_record(written), encoding="utf-8")
            os.replace(temporary, root / "space-light-freeze.json")
        except OSError:
            # The reader's own note failing must not fail the reading; the naming
            # is already visible in the stored scan and the pane.
            return
        if continuing:
            return
        _space_light_append_freeze_event(home, written, record)

        def epoch_token(value: object) -> str:
            return _space_stamp(value) if _space_number(value) else "unrecorded"

        from . import wall
        body = (f"Note3 light-stream-frozen onset: session={session} cursor={cursor} "
                f"sequence={sequence}; first read={epoch_token(onset)}; "
                f"named={epoch_token(now)}; age token: {detail or 'unavailable'}; "
                f"producer tail: {producer}. "
                "One event per streak at the naming cadence; the onset record is "
                "discovery/space-light-freeze.json and the class needs the same "
                "identity unmoving for a minute, so a seconds-wide dropout never "
                "routes.")
        try:
            wall.message(home, "discover", "research-methods", body)
        except (OSError, ValueError):
            # Routing failing leaves the onset record as the local evidence; the
            # next naming of a new streak routes again.
            pass


SPACE_CLOCK_NODES = ("note3", "redmi10")


def _space_clock_domains(data: object, now: float) -> list[dict]:
    """Read each node's clock-domain verdict without renewing its age."""
    nodes: dict[str, object] = {}
    names = list(SPACE_CLOCK_NODES)
    envelope_ok = (isinstance(data, dict)
                   and type(data.get("schema_version")) is int
                   and data.get("schema_version") == 1
                   and data.get("producer") == SPACE_PRODUCER
                   and isinstance(data.get("nodes"), list))
    if envelope_ok:
        for node in data["nodes"]:
            if not isinstance(node, dict) or not isinstance(node.get("node"), str):
                envelope_ok = False
                continue
            name = node["node"]
            if name not in names:
                names.append(name)
            nodes[name] = node if name not in nodes else None

    rows = []
    for name in names:
        identity = f"sense.space.clock-domain.{name}"
        node = nodes.get(name)
        reading = (space_text.decode_clock_domain(node.get("clock_domain"))
                   if isinstance(node, dict) else None)
        state, reason = "unknown", "boundary-absent-or-invalid"
        detail = ""
        if not envelope_ok:
            reason = "boundary-absent-or-invalid"
        elif node is None:
            reason = "missing-or-duplicate-node"
        elif reading is None:
            reason = "malformed-clock-domain"
        elif reading["status"] != "ok":
            reason = reading["reason"] or f"clock-domain-{reading['status']}"
        else:
            nominal = reading["offset_nominal_s"]
            lower = reading["offset_min_s"]
            upper = reading["offset_max_s"]
            observed = reading["observed_at_epoch_s"]
            validity = reading["validity_seconds"]
            samples = reading["samples"]
            if (any(value is None for value in (nominal, lower, upper, observed, validity))
                    or validity <= 0 or samples <= 0):
                reason = "incomplete-clock-domain"
            elif lower > upper or not lower <= nominal <= upper:
                reason = "inconsistent-clock-domain-interval"
            elif observed > now:
                reason = "clock-domain-future"
            elif now - observed > validity:
                reason = "clock-domain-expired"
            else:
                state, reason = "verified", "clock-domain-current"
                # The producer's offset is host wall minus phone wall, so a
                # positive value is a phone behind the host (research/body/clock_bound.py).
                side = "phone behind host" if nominal > 0 else (
                    "phone ahead of host" if nominal < 0 else "phone level with host")
                detail = (f" offset={nominal:+.3f}s (host minus phone: {side})"
                          f" bounds=[{lower:+.3f},{upper:+.3f}]s"
                          f" age={_space_age(now - observed)} n={samples}"
                          f" validity={validity:g}s")
        if not detail:
            if reading is not None:
                observed = reading["observed_at_epoch_s"]
                validity = reading["validity_seconds"]
                if observed is not None:
                    detail += f" observed={_space_stamp(observed)}"
                    if observed <= now:
                        detail += f" age={_space_age(now - observed)}"
                if validity is not None:
                    detail += f" validity={validity:g}s"
                if reading["status"] == "ok":
                    detail += (f" nominal={reading['offset_nominal_s']}"
                               f" bounds=[{reading['offset_min_s']},{reading['offset_max_s']}]"
                               f" n={reading['samples']}")
                if reading["reason"]:
                    detail += f" producer_reason={reading['reason']}"
        rows.append({"id": identity, "kind": "read", "state": state,
                     "reason": reason,
                     "sample": f"{name} clock-domain {state.upper()}: {reason}"
                                f"{detail}; provenance={SPACE_PRODUCER['name']}"})
    return rows


def _space_clock_domains_read(home: Path) -> list[dict]:
    """Read the shared body boundary; absent or corrupt input stays UNKNOWN."""
    path = home / "body" / "space.json"
    text = _read(path, 65536)
    data = space_text.decode_space_boundary(text)
    return _space_clock_domains(data, time.time())


def _space_light_read(home: Path) -> dict:
    """Read the light boundary, naming a null read's duration class.

    A null read is classified against the reader's own retained record of the
    current null streak. The record holds the streak's *first* read, not the
    latest one: the pane renders every few seconds, so refreshing the origin
    on each render would keep the measured interval below the freeze
    threshold and the class could never fire on a live stream. A fresh sample
    leaves the record alone; a later null read with a new sequence starts a new
    record, since an advancing light channel cannot revisit an old identity. The
    node cursor is not part of that identity: it advances on any delivered
    record, so a cursor-only advance must not re-arm the streak's origin.
    """
    path = home / "body" / "space.json"
    text = _read(path, 65536)
    try:
        data = json.loads(text) if text is not None else None
    except (ValueError, TypeError):
        data = None
    row = _space_light(data, time.time())
    if data is None:
        row.update(reason="boundary-absent-or-corrupt",
                   sample=f"Note3 light UNKNOWN: boundary-absent-or-corrupt; file={path}")
    elif row.get("reason") == "light-null-gap":
        now = time.time()
        row = _space_light_name_freeze(home, row, now)
        node = row["boundary"]["nodes"][0]
        session = (row.get("provenance") or {}).get("session")
        sequence = node["light"].get("sequence")
        previous = _space_light_stream_record(home)
        continuing = (isinstance(previous, dict)
                      and previous.get("session") == session
                      and previous.get("sequence") == sequence)
        if not continuing:
            record = {"session": session, "cursor": node.get("cursor"),
                      "sequence": sequence,
                      "reason": "light-null-gap", "read_epoch_s": now}
            root = home / "discovery"
            try:
                root.mkdir(parents=True, exist_ok=True)
                temporary = root / f".space-light-stream-{os.getpid()}.tmp"
                temporary.write_text(space_text.encode_stream_record(record), encoding="utf-8")
                os.replace(temporary, root / "space-light-stream.json")
            except OSError:
                pass
    return row


NOTE3_SAMPLER_FRESH_S = 900
# Channel 0 of the Note3 MAX88922 adb sampler was paired with verified
# body-app lux on 2026-12-18: 1603 pairs over 2026-11-04..12-18, lux
# 0.0-14.02, r=0.9958, fit ch0 = 0.9934*lux + 0.0117, mean |error| = 0.103
# lux. Outside that band the response is unverified (unpaired samples reach
# ch0=19.9), so those rows stay UNKNOWN until bright-light pairs exist.
NOTE3_ADB_LIGHT_BAND_MIN_LUX = 0.0
NOTE3_ADB_LIGHT_BAND_MAX_LUX = 14.0
NOTE3_ADB_LIGHT_BAND_ERROR_LUX = 0.2
# The two Note3 light paths read the same MAX88922 sensor; agreement validates
# calibration and transport, not the room. Pair on host receipt time within this
# window (the body-app phone stamp sits behind host receipt by design) and skip
# pairs whose sampler wall is within the window of a reported light transition,
# where the two paths can lag one sampler tick across a step.
NOTE3_ADB_BODY_PAIR_WINDOW_S = 5.0
NOTE3_ADB_DISAGREEMENT_LUX = 0.5
NOTE3_OBSERVATIONS_TAIL_BYTES = 1024 * 1024


def _note3_adb_compare_lux(channel0: float, body_lux: float,
                           body_receipt: float) -> tuple[str, dict[str, float]]:
    """Score one paired body-app lux against calibrated channel 0."""
    delta = abs(channel0 - body_lux)
    detail = {"body_lux": body_lux, "delta_lux": delta,
              "body_receipt_epoch_s": body_receipt}
    if delta > NOTE3_ADB_DISAGREEMENT_LUX:
        return "ch0-body-app-disagreement", detail
    return "agrees", detail


def _note3_adb_body_light_check(home: Path, wall: float, channel0: float,
                                now: float) -> tuple[str, dict[str, float] | None]:
    """Compare calibrated channel 0 with a time-paired body-app lux row.

    Returns ``(status, detail)``. ``agrees`` carries the body-app lux, residual
    and receipt; ``ch0-body-app-disagreement`` carries them too. The other
    statuses mean the cross-check could not score this pair (the body-app stream
    is stale, absent, outside the pairing window, or the pair sits at a
    transition), so the historical calibration stands alone.

    The single current receipt in ``body/space.json`` only lands within the
    pairing window when a scan coincides with a fresh sample. When it does not,
    the retained Note3 observation log supplies samples written around the
    sampler's wall time. Its rows carry the phone's own clock stamp, so they are
    aligned with host time using the phone-to-host span measured on the shared
    boundary (receipt minus phone stamp); without that span the log is not used.
    """
    path = home / "body" / "space.json"
    boundary_reason = "body-app-absent"
    offset: float | None = None
    text = _read(path, 65536)
    if text is not None:
        data = space_text.decode_space_boundary(text)
        if not isinstance(data, dict):
            boundary_reason = "body-app-unreadable"
        else:
            row = _space_light(data, now)
            nodes = (row.get("boundary") or {}).get("nodes") or []
            node = nodes[0] if nodes else {}
            light = node.get("light") or {}
            raw_receipt = light.get("consumer_receipt_epoch_s")
            raw_phone = light.get("phone_sample_epoch_s")
            if _space_number(raw_receipt) and _space_number(raw_phone):
                offset = float(raw_receipt) - float(raw_phone)
            if row.get("state") != "verified":
                boundary_reason = "body-app-not-fresh"
            elif not _space_number(raw_receipt):
                boundary_reason = "body-app-unreadable"
            else:
                receipt = float(raw_receipt)
                if abs(wall - receipt) <= NOTE3_ADB_BODY_PAIR_WINDOW_S:
                    transition = node.get("last_light_transition")
                    if isinstance(transition, dict):
                        for key in ("from", "to"):
                            point = transition.get(key)
                            if (isinstance(point, dict)
                                    and _space_number(point.get("consumer_receipt_epoch_s"))
                                    and abs(wall - float(point["consumer_receipt_epoch_s"]))
                                    <= NOTE3_ADB_BODY_PAIR_WINDOW_S):
                                return "transition-pair-excluded", None
                    return _note3_adb_compare_lux(
                        channel0, float(row["current_lux"]), receipt)
                boundary_reason = "body-app-outside-pair-window"
    if offset is None:
        return boundary_reason, None
    log_path = path.resolve().parent / "queues" / "note3.observations.log"
    samples = _note3_queue_light_samples(log_path)
    if not samples:
        return boundary_reason, None
    samples.sort(key=lambda item: item[0])
    nearest = min(range(len(samples)),
                  key=lambda index: abs(samples[index][0] + offset - wall))
    epoch, body_lux = samples[nearest]
    host_epoch = epoch + offset
    if abs(host_epoch - wall) > NOTE3_ADB_BODY_PAIR_WINDOW_S:
        return boundary_reason, None
    for neighbour in (nearest - 1, nearest + 1):
        if 0 <= neighbour < len(samples):
            other_epoch, other_lux = samples[neighbour]
            if (abs(other_epoch + offset - wall) <= NOTE3_ADB_BODY_PAIR_WINDOW_S
                    and abs(other_lux - body_lux) > NOTE3_ADB_DISAGREEMENT_LUX):
                return "transition-pair-excluded", None
    return _note3_adb_compare_lux(channel0, body_lux, host_epoch)


def _note3_adb_sampler_read(home: Path, now: float | None = None) -> dict:
    """Name the live adb sampler's newest Note3 light row beside the queue reading.

    The queue reading (``sense.space.light``) can freeze while the adb sampler
    keeps writing raw sensor channels. This row shows the sampler's newest light
    channel with its own age. Channel 0 is reported as lux only inside the
    calibrated 0-14 lux band (``ch0-calibrated-lux-0-14``); outside that band
    the row stays UNKNOWN with its raw channels. Absent, malformed or
    older-than-``NOTE3_SAMPLER_FRESH_S`` samples stay UNKNOWN with their reason.
    """
    now = time.time() if now is None else now
    identity = "sense.space.light.adb-sampler"
    path = home / "spatial" / "work" / "household" / "note3_samples_run_unit.jsonl"
    row: dict[str, object] = {"id": identity, "kind": "read", "state": "unknown",
                              "reason": "sampler-absent",
                              "sample": f"Note3 adb light UNKNOWN: sampler-absent; file={path}"}
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 8192))
            tail = handle.read()
    except OSError:
        return row
    try:
        sample = space_text.last_jsonl_object(tail)
    except ValueError:
        row.update(reason="sampler-malformed",
                   sample=f"Note3 adb light UNKNOWN: sampler-malformed; file={path}")
        return row
    if sample is None:
        return row
    if isinstance(sample, dict) and "sensors" not in sample and sample.get("status") == "unknown":
        # The sampler honestly reports why it has no light reading (e.g. adb
        # not authorized). That is an UNKNOWN with a reason, not corrupt data.
        reason_text = str(sample.get("reason", "no reason recorded"))[:200]
        row.update(reason="sampler-unknown", sample=(
            f"Note3 adb light UNKNOWN: sampler-unknown reason={reason_text}; file={path}"))
        return row
    try:
        wall = float(sample["wall_ts"])
        light = sample["sensors"]["light"]
        channels = light["values"]
        light_status = light["status"]
    except (ValueError, TypeError, KeyError):
        row.update(reason="sampler-malformed",
                   sample=f"Note3 adb light UNKNOWN: sampler-malformed; file={path}")
        return row
    age = now - wall
    if wall > now + 60:
        row.update(reason="sampler-clock-future",
                   sample=f"Note3 adb light UNKNOWN: sampler-clock-future; file={path}")
    elif age > NOTE3_SAMPLER_FRESH_S:
        row.update(reason="sampler-stale", sample=(
            f"Note3 adb light UNKNOWN: sampler-stale age={_space_age(age)}; file={path}"))
    elif light_status != "ok" or not isinstance(channels, list):
        row.update(reason="sampler-light-not-ok", sample=(
            f"Note3 adb light UNKNOWN: sampler-light-not-ok status={light_status}"
            f" age={_space_age(age)}"))
    else:
        try:
            numbers = [float(value) for value in channels]
            raw = "[" + ",".join(f"{value:g}" for value in numbers) + "]"
        except (ValueError, TypeError):
            row.update(reason="sampler-malformed",
                       sample=f"Note3 adb light UNKNOWN: sampler-malformed; file={path}")
            return row
        if not numbers or not math.isfinite(numbers[0]):
            row.update(reason="sampler-malformed",
                       sample=f"Note3 adb light UNKNOWN: sampler-malformed; file={path}")
            return row
        channel0 = numbers[0]
        if NOTE3_ADB_LIGHT_BAND_MIN_LUX <= channel0 <= NOTE3_ADB_LIGHT_BAND_MAX_LUX:
            check, detail = _note3_adb_body_light_check(home, wall, channel0, now)
            if check == "ch0-body-app-disagreement" and detail is not None:
                row.update(
                    state="unknown", reason="ch0-body-app-disagreement",
                    current_lux=None,
                    lux_cross_check=check,
                    lux_body_app=detail["body_lux"],
                    lux_disagreement_lux=detail["delta_lux"],
                    sample=(f"Note3 adb light UNKNOWN: ch0-body-app-disagreement"
                            f" ch0={channel0:g}lux body-app={detail['body_lux']:g}lux"
                            f" delta={detail['delta_lux']:g}lux; both fresh within"
                            f" {NOTE3_ADB_BODY_PAIR_WINDOW_S:g}s; raw={raw};"
                            " provenance=adb dumpsys sensorservice"))
                return row
            if check == "agrees" and detail is not None:
                check_clause = (
                    f"cross-check agrees with body-app {detail['body_lux']:g}lux"
                    f" (delta {detail['delta_lux']:g}lux)")
            else:
                check_clause = f"cross-check unavailable ({check})"
            row.update(
                state="verified", reason="ch0-calibrated-lux-0-14",
                current_lux=channel0,
                lux_error_bound=NOTE3_ADB_LIGHT_BAND_ERROR_LUX,
                lux_calibration=("band-0-14; pairs=1603 r=0.9958"
                                 " mean-abs-error=0.103lux"),
                lux_cross_check=check,
                expires_epoch_s=wall + NOTE3_SAMPLER_FRESH_S,
                sample=(f"Note3 adb light {channel0:g}lux"
                        f" ±{NOTE3_ADB_LIGHT_BAND_ERROR_LUX:g}"
                        f" age={_space_age(age)}; ch0 calibrated 0-14 lux band;"
                        f" {check_clause}; raw={raw};"
                        " provenance=adb dumpsys sensorservice"))
        elif channel0 > NOTE3_ADB_LIGHT_BAND_MAX_LUX:
            row.update(reason="ch0-above-calibrated-band", sample=(
                f"Note3 adb light UNKNOWN: ch0-above-calibrated-band raw={raw}"
                f" age={_space_age(age)}; channel 0 calibration verified only in"
                " 0-14 lux; provenance=adb dumpsys sensorservice"))
        else:
            row.update(reason="ch0-below-calibrated-band", sample=(
                f"Note3 adb light UNKNOWN: ch0-below-calibrated-band raw={raw}"
                f" age={_space_age(age)}; channel 0 calibration verified only in"
                " 0-14 lux; provenance=adb dumpsys sensorservice"))
    return row


def _note3_queue_light_samples(path: Path) -> list[tuple[float, float]]:
    """The body-app queue log's light samples in the retained tail, or empty.

    Shared by the adb sampler's pairing check and the freeze event: both read the
    same producer log to say whether the light channel was still measuring when
    the consumer boundary stopped. An unreadable log reads as no samples.
    """
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            start = max(0, size - NOTE3_OBSERVATIONS_TAIL_BYTES)
            handle.seek(start)
            raw = handle.read()
    except OSError:
        return []
    return space_text.decode_note3_light_samples(raw, at_file_start=start == 0)


def _space_new_event(previous: dict | None, current: dict) -> bool:
    """Baseline, restart and recovery seed history instead of replaying events."""
    return bool(previous and previous.get("state") == current.get("state") == "verified"
                and previous.get("provenance") == current.get("provenance")
                and previous.get("expires_epoch_s", -1) >= time.time()
                and current.get("event_id") and current["event_id"] != previous.get("event_id")
                and current.get("event_sequence", -1) > previous.get("sequence", -1))


def _switch_label(kind: str, verdict: str | None, unreadable: list[str]) -> str:
    """``blocked``/``unblocked``, or ``unread`` for a switch that would not read."""
    if verdict is not None:
        return verdict
    return "unread" if kind in unreadable else "absent"


def _ethernet_read() -> dict:
    """Sample this host's wired Ethernet interface state.

    Consumer: the operator and health, who must know whether the host's
    physical network link is available before diagnosing connectivity. A
    missing interface, an unreadable sysfs value stays UNKNOWN — absence and
    an unread file are not calm. An interface that is administratively down
    or has no carrier is a verified state, and the sample names it.

    ``operstate`` follows carrier: a cable that is plugged in reads ``up``,
    one that is unplugged reads ``down``. ``admin_up`` distinguishes an
    administratively disabled port from a physically disconnected one.
    ``speed`` is the negotiated link rate in Mb/s (e.g. 1000); ``carrier``
    is 1 when the link is up and 0 when it is down. An unreadable speed or
    carrier is a named problem, never a state.
    """
    interfaces = ethernet_interfaces()
    problems: list[str] = []
    if interfaces:
        states = []
        for name in interfaces:
            value = operstate(name)
            if value is None:
                problems.append(f"operstate-unread:{name}")
                states.append(f"{name}=unread")
                continue
            admin = admin_up(name)
            if admin is None:
                problems.append(f"flags-unreadable:{name}")
                states.append(f"{name}=unread")
                continue
            speed = link_speed(name)
            carrier = carrier_state(name)
            speed_text = f"{speed}Mb/s" if speed is not None else "unread"
            carrier_text = str(carrier) if carrier is not None else "unread"
            states.append(f"{name}={value}/admin-{'up' if admin else 'down'}/{speed_text}/carrier-{carrier_text}")
        sample = "ethernet " + ",".join(states)
    else:
        problems.append("no-ethernet-interface")
        sample = "ethernet absent"
    if problems:
        sample = f"ethernet UNKNOWN {','.join(problems)}; " + sample
    return {"id": "sense.net.ethernet", "kind": "read",
            "state": "unknown" if problems else "verified",
            "reason": ",".join(problems) if problems else "ethernet-state",
            "sample": sample,
            "consumer": "operator/network-health",
            "provenance": {"sysfs": [str(NET_ROOT)],
                           "timeout_seconds": COMMAND_TIMEOUT_SECONDS},
            "interfaces": interfaces}

def _tailnet_peer_state() -> tuple[dict | None, list[str]]:
    """Read the tailnet's own status report, or ``None`` with named problems.

    Shared by the peer-reachability sense and the carried-body peer/delivery
    composite, so one command answers both and they cannot disagree about the
    same instant.
    """
    problems: list[str] = []
    if shutil.which("tailscale") is None:
        problems.append("tailscale-absent")
        return None, problems
    try:
        result = subprocess.run(["tailscale", "status", "--json"],
                                capture_output=True, text=True,
                                timeout=COMMAND_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        problems.append(f"tailscale-unreadable:{type(exc).__name__}")
        return None, problems
    if result.returncode != 0:
        problems.append(f"tailscale-exit-{result.returncode}")
        return None, problems
    data = decode_tailnet_status(result.stdout)
    if data is None:
        problems.append("tailscale-unreadable:decode")
        return None, problems
    return data, problems


def _tailnet_peer_read(data: dict | None = None,
                        problems: list[str] | None = None) -> dict:
    """Sample this host's tailnet peer status.

    Consumer: the operator and health, who must know whether tailnet-transported
    devices are reachable. A missing BackendState, a non-Running state, or a
    missing Self is a host-side UNKNOWN — the tailnet is not functional. A
    missing binary, a non-zero exit, or text that does not decode is a named
    problem, never a state.

    Per-peer: online/active/LastSeen. This sense reports tailnet reachability
    only; it does not distinguish device-unreachable from producer-silent.
    That joint relation is ``sense.body.redmi10.peer-delivery``, which crosses
    the peer state with the consumer's delivery cursor.

    ``data``/``problems`` carry a report the caller already read, so one
    command answers both senses and they cannot disagree about the instant.
    """
    if data is None and problems is None:
        data, problems = _tailnet_peer_state()
    problems = list(problems or [])

    if data is None:
        sample = "tailnet UNKNOWN " + ",".join(problems)
        return {"id": "sense.net.tailnet-peer", "kind": "read",
                "state": "unknown",
                "reason": ",".join(problems),
                "sample": sample,
                "consumer": "operator/network-health",
                "provenance": {"command": "tailscale status --json",
                               "timeout_seconds": COMMAND_TIMEOUT_SECONDS},
                "backend_state": None,
                "self_present": False,
                "peers": {}}

    backend_state = data.get("BackendState")
    self_present = data.get("Self") is not None

    if backend_state != "Running":
        problems.append(f"backend-state-{backend_state}")
    if not self_present:
        problems.append("self-missing")

    peers_data = data.get("Peer", {}) or {}
    peers = {}
    for peer_id, peer in peers_data.items():
        hostname = peer.get("HostName", "?")
        online = peer.get("Online", False)
        active = peer.get("Active", False)
        last_seen = peer.get("LastSeen", "")
        peers[hostname] = {"online": online, "active": active, "last_seen": last_seen}

    if problems:
        sample = f"tailnet UNKNOWN {','.join(problems)}"
        state = "unknown"
        reason = ",".join(problems)
    else:
        online_count = sum(1 for p in peers.values() if p["online"])
        offline_count = len(peers) - online_count
        peer_parts = []
        for name in sorted(peers):
            p = peers[name]
            peer_parts.append(f"{name}={'online' if p['online'] else 'offline'}"
                            f"/{'active' if p['active'] else 'inactive'}"
                            f"/{p['last_seen']}")
        sample = f"tailnet backend={backend_state} peers={len(peers)}" \
                 f" online={online_count} offline={offline_count} " \
                 + ",".join(peer_parts)
        state = "verified"
        reason = "tailnet-peer-state"

    return {"id": "sense.net.tailnet-peer", "kind": "read",
            "state": state,
            "reason": reason,
            "sample": sample,
            "consumer": "operator/network-health",
            "provenance": {"command": "tailscale status --json",
                           "timeout_seconds": COMMAND_TIMEOUT_SECONDS},
            "backend_state": backend_state,
            "self_present": self_present,
            "peers": peers}

def _host_boot_read(home: Path, now: float | None = None) -> dict:
    """Report this host's boot identity and whether it rebooted since the last scan.

    A reboot invalidates every since-boot sample — the kernel's boot id, the
    journal windows, the unit lifetimes — and leaves the previous scan
    describing a host that no longer exists. The reading names the current
    boot id and the boot instant, and compares the boot id with the previous
    scan's: a difference means the host rebooted between the two scans.

    The outage length is bounded, not measured. The host was up when the
    previous scan was taken and booted again at the boot instant, so the
    downtime is at most the distance between them; the exact length is not
    observable from a host that was off, and the reading says so instead of
    reporting a number it cannot support.

    The boot instant is ``now - uptime``. It is exact only while the wall
    clock has not stepped since the boot: a backward step makes the published
    bound an understatement rather than a true upper bound, so the reading
    names its derivation instead of presenting the stamp as measured.

    Consumer: operator and health mesh liveness. The absence of a previous
    scan leaves the reboot question UNKNOWN: "no earlier scan" is not "no
    reboot". A previous scan that exists but cannot be read is named apart
    from an absent one, because a wiped discovery directory and a damaged
    receipt are different faults.
    """
    state = host_boot.read_boot_state()
    problems = list(state["problems"])
    boot_id = state["boot_id"]
    uptime_s = state["uptime_s"]
    moment = now if now is not None else time.time()
    previous = host_boot.previous_scan(latest(home))

    boot_epoch = moment - uptime_s if uptime_s is not None else None
    booted_at = (datetime.fromtimestamp(boot_epoch, timezone.utc)
                 .isoformat(timespec="seconds").replace("+00:00", "Z")
                 if boot_epoch is not None else None)

    parts: list[str] = []
    if boot_id:
        parts.append(f"boot={boot_id[:8]}")
    if booted_at is not None:
        parts.append(f"booted={booted_at}")
        parts.append(f"uptime={int(uptime_s)}s")

    reboot: str
    previous_boot_id = previous.get("boot_id") if previous else None
    if previous is None:
        reboot = "unknown(no-prior-scan)"
        if (home / "discovery" / "latest.json").exists():
            problems.append("prior-scan-unreadable")
            reboot = "unknown(prior-scan-unreadable)"
        else:
            problems.append("no-prior-scan")
    elif not previous_boot_id or not boot_id:
        reboot = "unknown(no-comparable-boot-id)"
        problems.append("no-comparable-boot-id")
    elif previous_boot_id != boot_id:
        reboot = "yes"
        if previous.get("created"):
            parts.append(f"last-scan={previous['created']}")
        if (boot_epoch is not None
                and previous.get("acquisition_start_epoch") is not None):
            bound = boot_epoch - float(previous["acquisition_start_epoch"])
            if bound > 0:
                parts.append(f"outage<={int(bound)}s")
    else:
        reboot = "no"
    parts.append(f"reboot={reboot}")

    if problems:
        verdict = "unknown"
        reason = ",".join(problems)
        sample = f"host boot UNKNOWN {reason}; " + " ".join(parts)
    elif reboot == "yes":
        verdict = "drift"
        reason = "host-rebooted"
        sample = " ".join(parts)
    else:
        verdict = "verified"
        reason = "host-boot-state"
        sample = " ".join(parts)

    return {"id": "sense.host.boot", "kind": "read", "state": verdict,
            "reason": reason, "sample": sample,
            "consumer": "operator/host-liveness",
            "boot_id": boot_id, "uptime_s": uptime_s, "booted_at": booted_at,
            "booted_at_derivation": "now-uptime",
            "previous_boot_id": previous_boot_id, "reboot": reboot}


def _host_clock_read(fields: dict[str, str] | None = None) -> dict:
    """Sample whether this host's wall clock is NTP-synchronized.

    Consumer: every freshness and delayed-at-receipt verdict compares a phone's
    clock against this host's clock. An unsynchronized host clock puts its
    error straight into those verdicts, so ``sense.host.clock`` says so
    plainly: ``verified`` only when ``timedatectl`` reports
    ``NTPSynchronized=yes``; ``drift`` when it reports ``no``; ``unknown``
    when the tool is absent, times out or omits the field. ``fields`` is the
    decoded ``timedatectl`` view, injectable for tests.
    """
    if fields is None:
        fields = host_clock.read_ntp_fields()
    synced = fields.get("NTPSynchronized")
    ntp = fields.get("NTP")
    if synced == "yes":
        verdict, reason = "verified", "host-clock-ntp-synchronized"
    elif synced == "no":
        verdict, reason = "drift", "host-clock-unsynchronized"
    else:
        verdict, reason = "unknown", "host-clock-state-unreadable"
    sample = f"NTPSynchronized={synced or 'unknown'} NTP={ntp or 'unknown'}"
    return {"id": "sense.host.clock", "kind": "read", "state": verdict,
            "reason": reason, "sample": sample,
            "consumer": "operator/freshness-and-receipt-clock",
            "ntp_synchronized": synced, "ntp": ntp}


def _host_radio_read() -> dict:
    """Sample this host's BLE/Wi-Fi adapter state for the space programme.

    Consumer: the space-perception programme's host half, which must know whether
    the owned radio pair is present and usable before a bounded experiment. A
    missing adapter, an unreadable sysfs value or an unreadable controller stays
    UNKNOWN — absence, an unread file and a hang are not calm. A radio that is
    ``down`` or rfkill-blocked is a verified state, and the sample names it.

    ``adv-instances`` is BlueZ's advertising instance counter as ``active/total``:
    ``ActiveInstances`` counts registered advertisement clients and
    ``SupportedInstances`` is the number of *available* slots (the BlueZ 5.72
    ``org.bluez.LEAdvertisingManager`` documents "available"; its
    ``src/advertising.c`` computes ``max_ads - clients``), so the denominator is
    the controller's slot capacity and does not drop as clients register.
    Registration works unprivileged over the D-Bus manager route (senses wake
    38406); the raw-HCI path stays EPERM. The count is BlueZ userspace
    accounting, not proof of radiation and not a capability: a client that dies
    while registering leaves it standing with no advertisement object on the bus
    (2026-10-14: 1/4 at 06:28Z and 2/3 at 08:09Z, no live client), so the field
    must never be read as "advertising works" or "the host is radiating".

    A wireless interface reads as ``operstate/admin-state``. ``operstate``
    follows carrier, so a radio that is administratively up but unassociated
    reads ``down/admin-up`` while a radio that is switched off reads
    ``down/admin-down``; before the admin token both rendered ``=down`` and an
    enabled idle radio was indistinguishable from an absent one (discover, wake
    4454). An interface whose flags or operstate will not read is ``=unread``
    with a named problem, never a state.
    """
    controllers = bluetooth_controllers()
    interfaces = wireless_interfaces()
    switches = rfkill_switches()
    unreadable_switches = rfkill_unreadable()
    ble_switch = rfkill_verdict(switches, "bluetooth")
    wlan_switch = rfkill_verdict(switches, "wlan")
    problems: list[str] = []
    if controllers:
        controller = controller_state()
        if controller["error"]:
            problems.append(str(controller["error"]))
            ble = f"BLE {','.join(controllers)} powered=unread"
        else:
            ble = f"BLE {','.join(controllers)} powered={'yes' if controller['powered'] else 'no'}"
            advertising = controller["advertising"]
            active = advertising["active"] if advertising else None
            available = advertising["supported"] if advertising else None
            if active is not None and available is not None:
                ble += f" adv-instances={active}/{active + available}"
            elif controller["powered"]:
                ble += " adv-instances=unread"
    else:
        problems.append("no-bluetooth-controller")
        ble = "BLE absent"
    if ble_switch == "blocked":
        ble += " rfkill-blocked"
    if interfaces:
        states = []
        for name in interfaces:
            value = operstate(name)
            if value is None:
                problems.append(f"operstate-unread:{name}")
                states.append(f"{name}=unread")
                continue
            admin = admin_up(name)
            if admin is None:
                problems.append(f"flags-unreadable:{name}")
                states.append(f"{name}=unread")
                continue
            states.append(f"{name}={value}/admin-{'up' if admin else 'down'}")
        wifi = "wifi " + ",".join(states)
    else:
        problems.append("no-wifi-interface")
        wifi = "wifi absent"
    if wlan_switch == "blocked":
        wifi += " rfkill-blocked"
    if unreadable_switches:
        problems.append("rfkill-unreadable:" + ",".join(sorted(set(unreadable_switches))))
    rfkill = (f"rfkill bt={_switch_label('bluetooth', ble_switch, unreadable_switches)}"
              f" wlan={_switch_label('wlan', wlan_switch, unreadable_switches)}")
    sample = f"{ble}; {wifi}; {rfkill}"
    if problems:
        sample = f"host radio UNKNOWN {','.join(problems)}; " + sample
    return {"id": "sense.space.host-radio", "kind": "read",
            "state": "unknown" if problems else "verified",
            "reason": ",".join(problems) if problems else "host-radio-state",
            "sample": sample,
            "consumer": "space-perception/host-half",
            "provenance": {"sysfs": [str(BLUETOOTH_ROOT), str(RFKILL_ROOT), str(NET_ROOT)],
                           "command": "bluetoothctl show",
                           "timeout_seconds": COMMAND_TIMEOUT_SECONDS},
            "controllers": controllers, "wireless": interfaces}


def _scan_tape_readings(home: Path, trace=None) -> dict | None:
    """The scan's one tape revision, streamed once through the three readings.

    Three readings read the whole tape: the recurrence reading folds seed wakes,
    the census collects the record digests entries name and classifies the
    post-clause outcomes, and the disposition reading folds a six-hour window.
    The scan streams the verified classifying snapshot once and folds each entry
    into all three accumulators, so the ~300k-entry list is never materialized
    (the list read peaked at 579-1138 MB parent RSS; the stream at 330 MB).

    ``None`` means the shared read failed (or the classifier abandoned the
    stream); the caller runs each reading's own read, exactly as before, and no
    state word changes. ``trace`` records the tape's byte size before the read,
    so a slow snapshot in a retained trace can be read against how large the
    tape was.
    """
    report = trace if trace is not None else _no_trace
    try:
        feed = Feed(home)
        try:
            size = feed.path.stat().st_size
        except OSError:
            size = None
        report(f"stage:snapshot:tape-bytes={size}")
        roles = loop_stall_roles(home)
        now = datetime.now(timezone.utc)
        window_start = now - timedelta(seconds=DM_DISPOSITION_WINDOW_SECONDS)
        named_records: set[str] = set()
        tape_start: list = []
        disp = _disposition_state()
        wake_history: dict[str, list[tuple[int, datetime | None]]] = {
            role: [] for role in roles}
        seen = 0

        def observe(entry) -> None:
            nonlocal seen
            if seen == 0:
                try:
                    tape_start.append(decode_timestamp(entry.timestamp))
                except (ValueError, TypeError):
                    pass
            named_records.update(entry.named)
            if entry.source == "seed" and entry.wake is not None:
                role, observation = entry.wake
                if role in wake_history:
                    wake_history[role].append((observation, _entry_timestamp(entry)))
            try:
                ts = datetime.fromisoformat(entry.timestamp.replace("Z", "+00:00"))
                in_window = ts >= window_start
                if entry.dm_target is not None and in_window:
                    disp["all_dms"].append(
                        (ts, entry.source, entry.dm_target, entry.sequence))
                if entry.ref_digest is not None:
                    disp["ref_time"].setdefault(entry.ref_digest, ts)
                if in_window and entry.outcome_role is not None:
                    if entry.body is None:
                        raise TapeUnknown("projection omitted a wall-outcome body")
                    disp["outcome_entries"].append(
                        (ts, entry.outcome_role, entry.body))
            except (OSError, ValueError, TapeUnknown) as exc:
                if disp["fault"] is None:
                    disp["fault"] = exc
            seen += 1

        entry_home = Path(home)

        def projected_entries():
            for entry in feed.iter_projection(trace=report):
                observe(entry)
                # classify_outcomes skips every entry with no reserved header
                # and no reference line before reading its body; only the rest
                # need an entry, and the projection kept their bodies.
                if entry.facts.reserved or entry.facts.reference_lines > 0:
                    yield FeedEntry(entry.sequence, entry.timestamp, entry.source,
                                    entry.body or "", entry_home, entry.facts)

        coverage = classify_outcomes(
            home, EVIDENCE_BINDING_CLAUSE_TIME, entries=projected_entries())
    except (OSError, ValueError, RecordsUnknown, TapeUnknown):
        return None
    if coverage.get("unavailable"):
        return None
    return {"roles": roles, "now": now, "wake_history": wake_history,
            "disp": disp, "named_records": named_records,
            "tape_start": tape_start, "coverage": coverage}


def sample(home: Path, trace=None) -> dict[str, object]:
    """Take bounded reads; never open input event streams or record key content.

    ``trace`` is an optional ``event: str -> None`` stage reporter. The scan
    passes its per-scan trace writer, so a scan killed inside this long
    function leaves a retained trace naming the sub-stage it reached; callers
    that pass nothing get a no-op and unchanged behaviour.
    """
    report = trace if trace is not None else _no_trace
    observed: list[dict[str, object]] = []
    for command in COMMANDS:
        found = shutil.which(command)
        observed.append({"id": f"command.{command}", "state": "available" if found else "unavailable",
                         "sample": found or "not on PATH", "kind": "declaration"})
    observed.append({"id": "sense.journal.kernel-error-count", "kind": "read",
                     **_journal_error_window()})
    observed.append({"id": "sense.journal.unit-failure-count", "kind": "read",
                     **_journal_unit_failure_window(home)})
    # One tape revision serves the readings that need the whole tape: the
    # recurrence reading needs it verified, the census needs the record
    # digests the entries name, and the disposition reading needs a window of
    # it. The three whole-tape readings run right after the one snapshot, and
    # the snapshot is released before the rest of the scan: holding ~300k parsed
    # entries for the whole scan pushed the readings child past its 1G limit.
    # Results are appended at their original positions, so output order holds.
    report("stage:snapshot:start")
    readings = _scan_tape_readings(home, trace=report)
    report("stage:snapshot:done")
    report("stage:tape-readings")
    if readings is None:
        recurrence = _mind_artifact_recurrence(home)
        evidence_binding = _ledger_evidence_binding(home, trace=report)
        disposition = _coord_dm_disposition_age(home)
    else:
        recurrence = _mind_artifact_recurrence(
            home, wake_history=readings["wake_history"], roles=readings["roles"])
        evidence_binding = _ledger_evidence_binding(
            home, trace=report, scan=readings)
        disposition = _coord_dm_disposition_age(
            home, now=readings["now"], state=readings["disp"])
    report("stage:tape-readings:done")
    report("stage:mind-treadmill:start")
    observed.append(_mind_treadmill(home))
    report("stage:mind-treadmill:done")
    report("stage:mind-docs-treadmill:start")
    observed.append(_mind_docs_treadmill(home))
    report("stage:mind-docs-treadmill:done")
    observed.append(recurrence)
    report("stage:mind-loop-stall:start")
    observed.append(_mind_loop_stall(home))
    report("stage:mind-loop-stall:done")
    report("stage:mind-watch-wait:start")
    observed.append(_mind_watch_wait(home))
    report("stage:mind-watch-wait:done")
    report("stage:seed-settle-result-mix:start")
    observed.append(_seed_settle_result_mix(home))
    report("stage:seed-settle-result-mix:done")
    report("stage:patch-invariant:start")
    # Both ledger readings project the same 743 MB patch store; one read serves both.
    patch_records = _patch_records(home)
    observed.append(_ledger_delivery_invariant(home, patch_records))
    report("stage:patch-invariant:done")
    report("stage:patch-dv-binding:start")
    observed.append(_ledger_dv_binding(home, patch_records))
    report("stage:patch-dv-binding:done")
    observed.append(evidence_binding)
    report("stage:local-readings:start")
    observed.append(_head_rewinds(home))
    observed.append(_disk_trend(home))
    observed.append(_space_light_read(home))
    report("stage:local-readings:done")
    # The body and network readings can block on a phone or a peer, so a stall
    # here must be distinguishable from the local reads above.
    report("stage:body-network-readings:start")
    observed.append(_note3_adb_sampler_read(home))
    observed.append(read_redmi10(home))
    observed.append(read_redmi10_light(home))
    observed.append(read_redmi10_delivery_gaps(home))
    observed.append(read_redmi10_dense_baseline(home))
    # The multi-body coverage reading crosses the bodies the space boundary
    # names, so the Note3-only selector cannot hide a live body from the
    # summary; it is taken after the per-body rows so the scan keeps the
    # per-body detail and adds the joint verdict beside it.
    observed.append(read_multibody_coverage(home))
    # The peer/delivery composite needs the tailnet report the peer sense also
    # reads, so both are taken once and share the same instant.
    peer_state, peer_problems = _tailnet_peer_state()
    observed.append(read_redmi10_peer_delivery(home, peer=peer_state))
    observed.append(_host_radio_read())
    observed.append(_host_boot_read(home))
    observed.append(_host_clock_read())
    observed.append(_ethernet_read())
    observed.append(_tailnet_peer_read(peer_state, peer_problems))
    report("stage:body-network-readings:done")
    report("stage:host-readings:start")
    loadavg = _read(Path("/proc/loadavg"), 256)
    observed.append({"id": "sense.proc.loadavg", "state": "verified" if loadavg else "unknown",
                     "sample": loadavg.strip() if loadavg else "read unavailable", "kind": "read"})
    memory = _read(Path("/proc/meminfo"), 8192)
    available = re.search(r"^MemAvailable:\s+(\d+ kB)$", memory or "", re.MULTILINE)
    observed.append({"id": "sense.proc.memory-available", "state": "verified" if available else "unknown",
                     "sample": available.group(1) if available else "read unavailable", "kind": "read"})
    pressure = _read(Path("/proc/pressure/memory"), 512)
    pressure_lines = [line.strip() for line in (pressure or "").splitlines()
                      if re.match(r"^(some|full) avg10=[0-9]+(?:\.[0-9]+)? avg60=[0-9]+(?:\.[0-9]+)? "
                                  r"avg300=[0-9]+(?:\.[0-9]+)? total=[0-9]+$", line.strip())]
    pressure_ok = any(line.startswith("some ") for line in pressure_lines)
    observed.append({"id": "sense.proc.memory-pressure",
                     "state": "verified" if pressure_ok else "unknown",
                     "sample": ("; ".join(pressure_lines) + "; " + _memory_pressure_attribution())
                     if pressure_ok else "pressure data unavailable",
                     "kind": "read"})
    cpu_pressure = _read(Path("/proc/pressure/cpu"), 512)
    cpu_pressure_lines = [line.strip() for line in (cpu_pressure or "").splitlines()
                          if re.match(r"^some avg10=[0-9]+(?:\.[0-9]+)? avg60=[0-9]+(?:\.[0-9]+)? "
                                      r"avg300=[0-9]+(?:\.[0-9]+)? total=[0-9]+$", line.strip())]
    cpu_pressure_ok = bool(cpu_pressure_lines)
    observed.append({"id": "sense.proc.cpu-pressure",
                     "state": "verified" if cpu_pressure_ok else "unknown",
                     "sample": "; ".join(cpu_pressure_lines) if cpu_pressure_ok else "pressure data unavailable",
                     "kind": "read"})
    io_pressure = _read(Path("/proc/pressure/io"), 512)
    io_pressure_lines = [line.strip() for line in (io_pressure or "").splitlines()
                         if re.match(r"^(some|full) avg10=[0-9]+(?:\.[0-9]+)? avg60=[0-9]+(?:\.[0-9]+)? "
                                     r"avg300=[0-9]+(?:\.[0-9]+)? total=[0-9]+$", line.strip())]
    io_pressure_ok = any(line.startswith("some ") for line in io_pressure_lines)
    observed.append({"id": "sense.proc.io-pressure",
                     "state": "verified" if io_pressure_ok else "unknown",
                     "sample": ("; ".join(io_pressure_lines) + "; " + _io_pressure_attribution())
                     if io_pressure_ok else "pressure data unavailable",
                     "kind": "read"})
    try:
        disk = os.statvfs(home.parent)
        free_bytes = disk.f_bavail * disk.f_frsize
        observed.append({"id": "sense.disk.free", "state": "verified", "sample": free_bytes, "kind": "read"})
        observed.append({"id": "sense.disk.inodes-available", "state": "verified",
                         "sample": disk.f_favail, "kind": "read"})
    except OSError:
        observed.append({"id": "sense.disk.free", "state": "unknown",
                         "sample": "statvfs unavailable", "kind": "read"})
        observed.append({"id": "sense.disk.inodes-available", "state": "unknown",
                         "sample": "statvfs unavailable", "kind": "read"})
    busy = _cpu_busy()
    if busy:
        observed.append({"id": "sense.proc.cpu-busy", "state": "verified",
                         "sample": f"short-window={0.1:.1f}s busy={busy['busy']:.1f}% idle={busy['idle']:.1f}%"
                                   + (" high" if busy["busy"] >= 85.0 else ""),
                         "kind": "read"})
    else:
        observed.append({"id": "sense.proc.cpu-busy", "state": "unknown",
                         "sample": "/proc/stat cpu fields unavailable", "kind": "read"})
    top_cpu = _top_cpu_processes()
    if top_cpu:
        measured = [row for row in top_cpu if row.get("rate") is not None]
        observed.append({"id": "sense.proc.top-cpu", "state": "verified",
                         "sample": "; ".join(_row_text(row) for row in top_cpu)
                                   + (f" key=delta-rate-over-{TOP_CPU_SAMPLE_SECONDS:.1f}s"
                                      if measured else " key=ps-lifetime"),
                         "processes": top_cpu, "kind": "read"})
    else:
        # A missing ps or a failed read is a transient, not a structural absence: the
        # command is declared available and a retry can produce a sample.
        observed.append({"id": "sense.proc.top-cpu", "state": "unknown",
                         "sample": "ps process sample unavailable", "kind": "read"})
    # Cgroup accounting keeps exited children that the /proc sample above cannot see.
    observed.append(read_unit_cpu())
    interrupts = _read(Path("/proc/interrupts"), 65536)
    keyboard = []
    for line in (interrupts or "").splitlines():
        if re.search(r"i8042|atkbd|keyboard", line, re.IGNORECASE):
            columns = line.split(":", 1)
            if len(columns) == 2:
                numbers = []
                for token in columns[1].split():
                    if not token.isdigit():
                        break
                    numbers.append(int(token))
                if numbers:
                    keyboard.append(sum(numbers))
    if keyboard:
        observed.append({"id": "sense.input.keyboard-interrupt-count",
                         "state": "verified", "sample": sum(keyboard), "kind": "counter"})
    elif interrupts is None:
        observed.append({"id": "sense.input.keyboard-interrupt-count", "state": "unknown",
                         "sample": "counter unreadable; /proc/interrupts unavailable",
                         "kind": "counter"})
    else:
        # The interrupt source is readable but names no keyboard device, so no
        # counter exists on this host. That is a structural absence, not a
        # transient read failure: retrying the same read cannot produce one.
        observed.append({"id": "sense.input.keyboard-interrupt-count", "state": "unavailable",
                         "sample": "no keyboard interrupt source on this host", "kind": "counter"})
    wakeup_root = Path("/sys/class/wakeup")
    wakeup_counts = []
    if wakeup_root.is_dir():
        for path in list(wakeup_root.glob("*/event_count"))[:128]:
            value = _read(path, 64)
            if value and value.strip().isdigit():
                wakeup_counts.append(int(value.strip()))
    observed.append({"id": "sense.sys.wakeup-count",
                     "state": "verified" if wakeup_counts else "unknown",
                     "sample": sum(wakeup_counts) if wakeup_counts else "counter unavailable",
                     "kind": "counter"})
    hwmon_root = Path("/sys/class/hwmon")
    slots = _thermal_slots(hwmon_root)
    # A qualifier costs sample-string bytes on a line the dashboard truncates, so
    # pay it only where a name is shared by more than one chip: a sole chip's
    # readings are already attributable, and adding its parent there is noise.
    slot_names = [slot.parent / "name" for slot in slots]
    chip_names = [(_read(path, 64) or path.parent.name).strip() for path in slot_names]
    chips_by_name: dict[str, set[Path]] = {}
    for slot, chip_name in zip(slots, chip_names):
        chips_by_name.setdefault(chip_name, set()).add(slot.parent)
    # A name shared by one chip across several sensors is not ambiguous; only a
    # name on two distinct chips makes a reading unattributable.
    collisions = {name for name, seen in chips_by_name.items() if len(seen) > 1}
    chips: dict[Path, str | None] = {}
    temperatures: list[tuple[str, dict[str, str | None]]] = []
    for slot, name in zip(slots, chip_names):
        value = _read(slot, 64)
        if value is None or not value.strip().lstrip("-").isdigit():
            continue
        millidegrees = int(value.strip())
        if millidegrees < -273150 or millidegrees > 200000:
            # An out-of-range value is a stuck or absent sensor, not a
            # temperature; skipping keeps the reported sample honest.
            continue
        channel = re.fullmatch(r"temp(\d+)_input", slot.name)
        if channel is None:
            continue
        # Two controllers of the same model publish the same channel names under
        # the same chip name, so the name alone cannot attribute a reading. The
        # parent device tells them apart; its basename is short enough for a
        # sample string and stable across reboots, unlike a ``hwmonN`` index that
        # is enumeration order. It is resolved once per chip, keeping the walk
        # linear in sensors rather than in chips squared.
        if name in collisions:
            if slot.parent not in chips:
                chips[slot.parent] = _chip_qualifier(slot.parent)
            qualifier = chips[slot.parent]
            name = f"{name}@{qualifier}"
        index = channel.group(1)
        label_text = _read(slot.with_name(f"temp{index}_label"), 64)
        label = label_text.strip() if label_text and label_text.strip() else None
        channel_id = f"temp{index}" + (f"({label})" if label else "")
        device_path = slot.parent / "device"
        try:
            parent = str(device_path.resolve()) if device_path.exists() else None
        except (OSError, RuntimeError):
            parent = None
        channel_identity = f"{name}:{channel_id}"
        temperatures.append((f"{channel_identity}={millidegrees / 1000.0:.1f}C",
                             {"channel": channel_identity, "parent": parent}))
    thermal_identity = [identity for _, identity in temperatures]
    observed.append({"id": "sense.thermal.hwmon", "state": "verified" if temperatures else "unknown",
                     "sample": ", ".join(sample_text for sample_text, _ in temperatures)
                     if temperatures else "no readable hwmon temperature sensor",
                     "identity": thermal_identity, "kind": "read"})
    observed.extend(read_slice_throttle(home))
    observed.append(read_unit_psi(home / "operator" / "unit-psi.jsonl", now=time.time()))
    # The manifest can name units that are no longer installed (health/services.json
    # listed retired self-development units, so it yielded no roots at all), so the
    # loaded site units are read as well, and a failed read keeps its reason.
    report("stage:host-readings:done")
    report("stage:observed:import-roots:start")
    roots, coverage_failure = _service_import_roots(home)
    loaded_units, loaded_failure = _loaded_site_units()
    for root in _unit_import_roots(loaded_units).values():
        if root not in roots:
            roots.append(root)
    coverage = _sensor_coverage(home, roots)
    if not roots and (coverage_failure or loaded_failure):
        coverage["sample"] = f"no imported root to read ({coverage_failure or loaded_failure})"
    observed.append(coverage)
    report("stage:observed:import-roots:done")
    report("stage:observed:release-retention:start")
    observed.append(_repo_release_retention(home))
    observed.append(_runtime_stale_resident_code(home))
    report("stage:observed:release-retention:done")
    report("stage:observed:repo-readings:start")
    observed.append(_repo_git_index_lock(home))
    observed.append(_repo_push_freshness(home))
    observed.append(_ghost_site_homes(home))
    report("stage:observed:repo-readings:done")
    report("stage:observed:coord-readings:start")
    # One tape parse serves both the disposition reading and the gate-latency
    # reading that ages its open set; reading the tape twice gave the same bytes.
    # The disposition reading ran above, on the shared snapshot.
    observed.append(disposition)
    observed.append(_coord_authorship_fog(home))
    observed.append(_repo_landing_block(home))
    observed.append(_coord_gate_latency(home, disposition=disposition))
    report("stage:observed:coord-readings:done")
    report("stage:observed:session-readings:start")
    observed.append(read_tmux_windows(_inner_tmux_socket()))
    observed.append(probe_session_stability(os.environ.get("MISHE_SEED_SESSION") or None,
                                            _inner_tmux_socket()))
    observed.append(read_server_slice(_inner_tmux_socket()))
    # The site home is the directory holding this plant's .mishe-* state tree.
    observed.append(read_drift_across_sites(str(home.parent)))
    observed.append(probe_session_restarts(_inner_tmux_socket(), time.time(),
                                           declared=os.environ.get("MISHE_SEED_SESSION") or None))
    observed.append(read_renderer_coverage(_pinned_runtime_root()))
    observed.append(read_role_render_coverage(_declared_roles(home), _role_renderer(home)))
    observed.append(read_redmi10_stream(now=time.time()))
    observed.append(read_redmi10_accel_coverage(now=time.time()))
    report("stage:observed:session-readings:done")
    return {"created": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "node": os.uname().nodename, "observations": observed}


def _write_attempt(home: Path, attempt: dict[str, object]) -> None:
    root = home / "discovery"
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / f".attempt-{os.getpid()}.tmp"
    temporary.write_text(json.dumps(attempt, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, root / "attempt.json")


def _inner_tmux_socket() -> str:
    """The plant's inner tmux socket, as revive.py names it for this uid."""
    uid = os.getuid()
    return f"/tmp/tmux-{uid}/mishe-tauftauf/tmux-{uid}/default"


def _declared_roles(home: Path) -> list[str] | None:
    """The declared mind roles, or None when the declaration cannot be read."""
    try:
        from .roles import declared
        return sorted(declared(home))
    except Exception:
        return None


def _role_renderer(home: Path):
    """Render one role through the same plant view the live panes run."""
    def render(role: str) -> str:
        from . import plant_view
        return plant_view.render(home, role, now=time.time())
    return render


def _pinned_runtime_root(unit_root: Path | None = None) -> Path | None:
    """The runtime root the installed wake unit actually runs, or None if unreadable.

    The running code is whatever ``PYTHONPATH`` the installed ``mishe-wake@.service``
    carries, so the pin is read from that unit (decoded by ``revive_boundary``),
    not from coordination-mode.json, which can name an older snapshot. The root is
    the directory holding the ``src`` path a unit imports from.
    """
    if unit_root is None:
        unit_root = Path.home() / ".config" / "systemd" / "user"
    try:
        text = (unit_root / "mishe-wake@.service").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    pythonpath = pinned_path(text)
    if not pythonpath:
        return None
    source = Path(pythonpath)
    return source.parent if source.name == "src" else None


def scan_attempt(home: Path) -> dict[str, object] | None:
    """Last acquisition/publication attempt, separate from successful source evidence."""
    try:
        attempt = json.loads((home / "discovery" / "attempt.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        return {"status": "unknown", "stage": "unknown", "error": str(error)}
    if (not isinstance(attempt, dict)
            or attempt.get("status") not in {"running", "succeeded", "failed"}
            or attempt.get("stage") not in {"acquisition", "publication", "notification"}):
        return {"status": "unknown", "stage": "unknown", "error": "invalid attempt record"}
    return attempt

def _producer() -> str:
    """Identify the code that produced a scan: package root + git commit.

    A checkout run and a pin-run resolve to different package roots, so the
    field distinguishes them even when their readings are identical. The git
    commit names the exact source tree; ``unknown`` means the root is not a git
    work tree at all (an exported tree rather than a checkout or release).
    """
    package_root = Path(__file__).resolve().parent
    checkout_root = package_root.parent.parent
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=2,
            cwd=checkout_root,
        )
        sha = (decode_commit_sha(result.stdout) or "unknown") if result.returncode == 0 else "unknown"
    except (OSError, subprocess.TimeoutExpired):
        sha = "unknown"
    return f"{package_root}@{sha}"


def producer_label(home: Path, producer: object) -> str:
    """Name a scan's recorded producer against this site's pin.

    The producer field names the package root and commit that ran ``scan()``,
    but the readings alone do not say whether that code is the pin the services
    import or an unreviewed checkout run, so ``latest.json`` (last writer wins)
    could otherwise present either as the live fact. The label is
    ``<origin>@<sha>``, where the origin is ``pin`` when the root is the pinned
    package, ``checkout`` when it is the shared checkout beside the site, and
    ``other`` for any other root; an unreadable pin leaves the origin
    ``unknown``. A receipt that recorded no producer at all is ``unknown``. It
    names the provenance; it does not itself change the reading's freshness.
    """
    if not isinstance(producer, str) or "@" not in producer:
        return "unknown"
    root, _, sha = producer.rpartition("@")
    origin = "unknown"
    if (home / "health/runtime-release.json").exists():
        try:
            # The fallback is unreachable: the pin file exists, so a missing
            # one never reaches here.
            pinned = str(source_for(home, home) / "src" / "mishe_tauftauf")
        except ValueError:
            pinned = None
        if pinned is not None:
            if root == pinned:
                origin = "pin"
            elif root == str(Path(home).resolve().parent / "src" / "mishe_tauftauf"):
                origin = "checkout"
            else:
                origin = "other"
    return f"{origin}@{sha[:12] or 'unknown'}"


SCAN_STACK_DUMP_S = 570
"""Seconds into a scan before its thread stacks are dumped; the readings producer cuts at 600 s (duties.json)."""

# A clean scan whose snapshot or local-readings stage takes longer than this keeps its stage trace:
# the timing row says how long the stage ran, the trace says where the time went (2026-11-28: a 71.8 s
# clean snapshot left no trace; 2026-11-30 three readings runs hit the producer's 300 s cut, one stopped
# inside stage:snapshot and one inside _head_rewinds, so a slow local-readings stage must stay retained).
SLOW_STAGE_TRACE_S = 30.0
"""A clean scan keeps its stage trace when a measured stage (snapshot, local-readings) exceeds this."""

# The stage rule alone misses a slow scan whose cost is spread over stages that each stay under
# SLOW_STAGE_TRACE_S: 25 of 66 scans over 90 s in the 7 days to 2026-12-20 kept no trace, several
# with most of the time inside the evidence stages (DM #316050, discovery assessment). A scan this
# slow is kept whole; a trace is a few KB, so the cost is bounded.
SLOW_SCAN_TRACE_S = 90.0
"""A clean scan keeps its stage trace when the whole scan exceeds this, whatever the stages."""


def _no_trace(_event: str) -> None:
    """The default stage reporter, so ``sample`` reads the same with or without a trace writer."""
    return None


def _stack_dump_fired(stack_path: Path) -> bool:
    """True when the scan's faulthandler dump wrote anything (the scan crossed its dump threshold)."""
    try:
        return stack_path.stat().st_size > 0
    except OSError:
        return False


def _host_stage_sample() -> str:
    """Host pressure and scan write total for one stage line; decoding lives in host_stage_text."""
    return host_stage_text.stage_suffix()


def _scan_trace(path: Path, started: float, event: str) -> None:
    """Append one timestamped stage line. Each line is opened and closed, so a SIGKILLed scan keeps every
    stage it reached; the epoch column lines up with the producer's journal `start=` to split pre-scan from in-scan time.
    The host sample trails the event after `` | ``, so the event text itself stays unchanged."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.time():.3f} +{time.monotonic() - started:.3f}s {event} {_host_stage_sample()}\n")
    except OSError:
        pass  # tracing is evidence, never a reason to fail the scan


def _keep_scan_timing(home: Path, trace_path: Path, scan_id: str) -> tuple[float | None, float | None,
                                                                         float | None]:
    """Append one line per clean scan to signals/readings-scan-timing.jsonl: the snapshot,
    local-readings and whole-scan seconds and the io/memory pressure lines at the snapshot's
    start and end. Clean traces are otherwise deleted, so without this the stage costs are only
    visible on overruns.
    Returns (snapshot, local-readings, total) seconds, each None when unknown. Failure to
    record is never a reason to fail the scan."""
    try:
        record = {"scan_id": scan_id, **host_stage_text.snapshot_timing(trace_path.read_text(encoding="utf-8"))}
        with (home / "signals" / "readings-scan-timing.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
        return record.get("snapshot_s"), record.get("local_readings_s"), record.get("total_s")
    except (OSError, ValueError):
        return None, None, None


def scan(home: Path) -> Path:
    """Acquire and publish a receipt; notification failure never rolls it back."""
    previous = latest(home)
    scan_id = uuid4().hex
    attempt = {"scan_id": scan_id, "status": "running", "stage": "acquisition",
               "created": datetime.now(timezone.utc).isoformat()}
    # Per-scan stage trace: kept when the parent kills the scan (the evidence of where the cut landed),
    # removed on success. Written beside the stack dump, which is keyed the same way.
    trace_started = time.monotonic()
    trace_path = home / "signals" / f"readings-scan-trace-{scan_id}.txt"

    def trace(event: str) -> None:
        _scan_trace(trace_path, trace_started, event)

    trace("enter")
    _write_attempt(home, attempt)
    # A scan that is still running shortly before the readings producer's 300 s deadline dumps every
    # Python thread's stack, so a blocked subprocess call is named by the timeout itself. The dump is
    # keyed by scan id and kept when the parent kills the scan; an empty one (normal completion) is removed.
    stack_path = home / "signals" / f"readings-scan-stack-{scan_id}.txt"
    stack_file = None
    try:
        # Inside the try: a failure to open the dump file must still mark the attempt failed.
        stack_path.parent.mkdir(parents=True, exist_ok=True)
        stack_file = stack_path.open("w", encoding="utf-8")
        faulthandler.dump_traceback_later(SCAN_STACK_DUMP_S, repeat=False, file=stack_file)
        start = endpoint()
        trace("sample:start")
        snapshot = dict(sample(home, trace=trace))
        trace("sample:done")
        # Windowed AoI beside age_bounds: prior acquisition starts (observation
        # instants) as the sawtooth, now = this receipt's created. Additive,
        # warmup -> None (unknown) same vocabulary as classify_age.
        try:
            _now = decode_iso_datetime(snapshot.get("created"))
            snapshot["scan_window_aoi"] = scan_window_aoi(home, now=_now) if _now is not None else None
            snapshot["scan_window_initial_age"] = scan_initial_age(home)
        except Exception:
            snapshot["scan_window_aoi"] = None
            snapshot["scan_window_initial_age"] = None
        snapshot["acquisition"] = {"start": start, "end": endpoint()}
        snapshot["scan_id"] = scan_id
        snapshot["producer"] = _producer()
        attempt["stage"] = "publication"
        trace("publication")
        _write_attempt(home, attempt)
        root = home / "discovery"
        stamp = snapshot["created"].replace(":", "").replace("-", "")
        artifact = root / f"scan-{stamp}-{scan_id}.json"
        payload = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
        artifact.write_text(payload, encoding="utf-8")
        # The receipt is the record; the one-line index beside it is a cache the
        # series reader uses instead of parsing the whole corpus. Its failure is
        # recorded, never fatal: the reader rebuilds from the receipt.
        try:
            append_scan_index(home, artifact, snapshot)
            attempt["scan_index"] = "appended"
        except Exception as error:
            attempt["scan_index"] = f"failed: {type(error).__name__}: {error}"
        latest_path = root / "latest.json"
        temporary = root / f".latest-{os.getpid()}.tmp"
        temporary.write_text(payload, encoding="utf-8")
        os.replace(temporary, latest_path)
        attempt.update(stage="notification", artifact=artifact.name)
        trace("notification")
        _write_attempt(home, attempt)
        _notify_scan(home, snapshot, previous, artifact)
        attempt["status"] = "succeeded"
        _write_attempt(home, attempt)
        snapshot_s, local_readings_s, total_s = _keep_scan_timing(home, trace_path, scan_id)
        # Retain the trace when a stack dump fired, when a measured stage ran over the slow
        # threshold, or when the snapshot stage's time is unknown (a missing measurement cannot
        # prove the scan was fast). An unmeasured local-readings stage (None) cannot prove
        # slowness, so it deletes as before: the local-readings stage is added because a cut scan
        # has stopped there (2026-11-30, 17:21 and 17:32 readings runs), and its slow stages must
        # survive the clean scan.
        if not _stack_dump_fired(stack_path) and not (
                snapshot_s is None
                or (total_s is not None and total_s > SLOW_SCAN_TRACE_S)
                or any(stage_s is not None and stage_s > SLOW_STAGE_TRACE_S
                       for stage_s in (snapshot_s, local_readings_s))):
            trace_path.unlink(missing_ok=True)
    except Exception as error:
        trace(f"failed {type(error).__name__} at {attempt.get('stage')}")
        attempt.update(status="failed", error=f"{type(error).__name__}: {error}")
        try:
            _write_attempt(home, attempt)
        except OSError as marker_error:
            raise marker_error from error
        raise
    finally:
        faulthandler.cancel_dump_traceback_later()
        if stack_file is not None:
            stack_file.close()
            try:
                if stack_path.stat().st_size == 0:
                    stack_path.unlink(missing_ok=True)
                elif attempt.get("status") == "succeeded":
                    # faulthandler labels its threshold dump "Timeout" even when the scan finishes.
                    # Keep that evidence, but do not let a later reader mistake it for the producer's cut.
                    with stack_path.open("a", encoding="utf-8") as handle:
                        handle.write(f"\nScan {scan_id} completed successfully; this stack dump marks "
                                     "the diagnostic threshold, not a producer timeout.\n")
            except OSError:
                pass  # annotating retained evidence must not change the scan's outcome
    return artifact


def _notify_scan(home: Path, snapshot: dict[str, object],
                 previous: dict[str, object] | None, artifact: Path) -> None:
    readings = snapshot["observations"]
    # Recheck the original boundary at notification time, not the scan timestamp.
    def refreshed(item: dict[str, object]) -> dict[str, object]:
        if item.get("id") == "sense.space.light" and "boundary" in item:
            now = time.time()
            return _space_light_name_freeze(home, _space_light(item["boundary"], now), now)
        return item
    readings = [refreshed(item) for item in readings]
    available = [str(item["id"]).removeprefix("command.") for item in readings
                 if item["kind"] == "declaration" and item["state"] == "available"]
    unavailable = [str(item["id"]).removeprefix("command.") for item in readings
                   if item["kind"] == "declaration" and item["state"] == "unavailable"]
    verified = [item for item in readings if item["kind"] != "declaration" and item["state"] == "verified"]
    nonverified = [item for item in readings if item["kind"] != "declaration" and item["state"] != "verified"]
    def signature(data: dict[str, object] | None) -> dict[str, tuple[str, str]]:
        if data is None:
            return {}
        result = {}
        for item in data.get("observations", []):
            identifier = str(item["id"])
            state = str(item["state"])
            sample_text = str(item["sample"])
            if identifier == "sense.space.light":
                detail = json.dumps((item.get("reason"), item.get("provenance")), sort_keys=True)
            elif identifier == "sense.coord.gate-latency":
                # The humanized age in `oldest=<role>:<age>` advances every
                # scan, and the raw `stall` count moves as wall-live DMs age
                # out of the six-hour window while the reading stays verified.
                # Neither is actionable: the verdict uses the effective stall
                # (`stall - wall_live`), so identity keys on that and names the
                # oldest role only while it is positive. The stored sample
                # keeps the humanized age and raw counts for readers. Slicing
                # only, so discovery stays outside the parsing boundary.
                _oldest = str(item.get("oldest_open", ""))
                _sep = _oldest.find(":")
                _role = _oldest if _sep < 0 else _oldest[:_sep]
                _stall = item.get("stall")
                _live = item.get("wall_live")
                _stall = _stall if isinstance(_stall, int) and not isinstance(_stall, bool) else 0
                _live = _live if isinstance(_live, int) and not isinstance(_live, bool) else 0
                _effective = max(0, _stall - _live)
                detail = json.dumps((_effective, _role if _effective > 0 else ""), sort_keys=True)
            elif (state != "verified"
                  and identifier == "sense.body.redmi10.dense-baseline"
                  and "row_count" in item):
                # While the phone queue is stopped, `break=<seconds>` and the
                # lag parenthetical advance on every scan and stale re-announced
                # itself in 79/80 recent notices with no other field moving.
                # Identity uses the structured window, run structure, light/
                # charging state and sequence accounting; the stored sample
                # keeps the advancing break for readers.
                detail = json.dumps({
                    "reason": item.get("reason"),
                    "light_class": item.get("last_light_class"),
                    "light_lux": item.get("last_light_lux"),
                    "light_epoch_s": item.get("last_light_epoch_s"),
                    "charging": item.get("charging"),
                    "charging_epoch_s": item.get("charging_epoch_s"),
                    "accel_ratio": item.get("accel_ratio"),
                    "motion_ratio": item.get("motion_ratio"),
                    "motion_count": item.get("motion_count"),
                    "accel_count": item.get("accel_count"),
                    "acceleration_unavailable_reason": item.get("acceleration_unavailable_reason"),
                    "acceleration_unavailable_age_ms": item.get("acceleration_unavailable_age_ms"),
                    "acceleration_unavailable_epoch_s": item.get("acceleration_unavailable_epoch_s"),
                    "window_seconds": item.get("window_seconds"),
                    "row_count": item.get("row_count"),
                    "value_runs": item.get("value_runs"),
                    "stale_runs": item.get("stale_runs"),
                    "longest_value_run_s": item.get("longest_value_run_s"),
                    "longest_stale_run_s": item.get("longest_stale_run_s"),
                    "longest_value_run_lower_bound": item.get("longest_value_run_lower_bound"),
                    "longest_stale_run_lower_bound": item.get("longest_stale_run_lower_bound"),
                    "seq_expected": item.get("seq_expected"),
                    "seq_received": item.get("seq_received"),
                    "seq_lost": item.get("seq_lost"),
                    "seq_dup": item.get("seq_dup"),
                    "seq_unparsed": item.get("seq_unparsed"),
                    "seq_steps_back": item.get("seq_steps_back"),
                }, sort_keys=True)
            elif (state != "verified"
                  and identifier in ("sense.body.redmi10.stream",
                                     "sense.body.redmi10.accel-coverage")
                  and "last_row_epoch" in item):
                # A stopped stream's humanized age ("5.0d old" -> "5.1d old")
                # and the coverage window's sliding "newest valid row" age
                # advance every scan with no new row; stale/unknown re-announced
                # itself with only the age differing. Identity uses the leading
                # condition word (stream stopped/stale/future-dated; acceleration
                # stale/fresh) and the structured epoch, values and window
                # counts; the stored sample keeps the humanized age.
                _colon = sample_text.find(":")
                _lead = sample_text if _colon < 0 else sample_text[:_colon]
                detail = _lead + " " + json.dumps({
                    key: item.get(key)
                    for key in ("last_row_epoch", "history", "values",
                                "coverage", "covered_bins", "bins",
                                "longest_gap_bins")
                }, sort_keys=True)
            elif (identifier == "sense.seed.settle-result-mix"
                  and "incidents" in item):
                # The trailing-100 counts, since_last and last_settled move on
                # every settlement while a blocked record stays in the window,
                # so a drift re-announced itself on every notice (37/80 scans)
                # while the flagged condition — the blocked incident — was
                # unchanged. Identity uses the blocked/incident structure
                # (blocked count, incident count, latest blocked stamp; state
                # is in the signature tuple); the stored sample keeps the
                # rolling window counts for readers. A new blocked settlement
                # moves last_blocked or blocked, and a new incident moves
                # incidents, so either still notifies.
                detail = json.dumps({
                    "blocked": item.get("blocked"),
                    "incidents": item.get("incidents"),
                    "last_blocked": item.get("last_blocked"),
                }, sort_keys=True)
            elif identifier == "sense.site.ghost-homes" and "ghosts" in item:
                # The humanized `newest=<name> age=<age>` in the sample and the
                # structured `age_s` advance every scan, so an unchanged ghost
                # re-announced itself as a material change for hours (wake
                # 59621: two consecutive real scans 84 s apart differed only in
                # `age=10h54m` -> `age=10h56m`). Identity uses the ghost set,
                # holders, counts and the newest ghost's mtime stamp, so the
                # drift stays visible in every scan's drift line while a ghost
                # appearing or leaving, or a holder or file count moving, still
                # surfaces. Stored and reader-facing data keep the age.
                _newest = item.get("newest")
                detail = json.dumps({
                    "ghosts": item.get("ghosts"),
                    "files": item.get("files"),
                    "total": item.get("total"),
                    "holding": item.get("holding"),
                    "empty": item.get("empty"),
                    "no_process": item.get("no_process"),
                    "nested": item.get("nested"),
                    "stray": item.get("stray"),
                    "stray_truncated": item.get("stray_truncated"),
                    "symlinked": item.get("symlinked"),
                    "roots_at_least": item.get("roots_at_least"),
                    "files_at_least": item.get("files_at_least"),
                    "newest": {str(name): (value.get("stamp")
                                           if isinstance(value, dict) else value)
                               for name, value in (_newest.items()
                                                   if isinstance(_newest, dict) else [])},
                }, sort_keys=True)
            elif identifier == "sense.ledger.dv-binding" and "records" in item:
                # `records=N bool_dv=M` are coverage tiers over the whole
                # ledger: they advance on every ledger write while the flagged
                # condition — the set of phases whose `delivery_verified=true`
                # records carry no `verification` dict — is unchanged, so a
                # count-only move re-announced the drift on every write (wake
                # 59805: records 101->102 and bool_dv 56->57 each emitted
                # "Material changes" with `unbound=applied` unchanged). Identity
                # slices the tier out of the sample: the displayed unbound phase
                # set (first three phases, matching the sample's own display
                # granularity) and the unreadable-store reason identify the
                # reading; the counts, the state and the reader-facing sample
                # keep their form. The structured `unbound` count prefixes the
                # identity so a 4th+ phase — hidden by the display cap — still
                # notifies (wake 60035: witness residual E). Slicing only, so
                # discovery stays outside the parsing boundary. A reading
                # without the structured tier keeps sample-text identity.
                _tier = f"records={item.get('records')} bool_dv={item.get('bool_dv')}"
                _detail = str(item["sample"]).replace(_tier, "")
                while len(_detail) > 0 and _detail[0] == " ":
                    _detail = _detail[1:]
                while len(_detail) > 0 and _detail[-1] == " ":
                    _detail = _detail[:-1]
                detail = f"unbound_n={item.get('unbound')} " + _detail
            elif (identifier == "sense.ledger.delivery-invariant"
                  and "records" in item and state != "verified"):
                # `records=N bool_dv=M` are coverage tiers over the whole
                # ledger; in the UNKNOWN branch they are partial reads of an
                # unreadable store and advance on every ledger write while the
                # flagged condition — the violation set — is unchanged.
                # Identity slices the tier out of the sample (same shape as
                # dv-binding, wake 60035). The violations and unreadable-store
                # reason identify the reading; the counts, the state and the
                # reader-facing sample keep their form.
                _tier = f"records={item.get('records')} bool_dv={item.get('bool_dv')}"
                _detail = str(item["sample"]).replace(_tier, "")
                while len(_detail) > 0 and _detail[0] == " ":
                    _detail = _detail[1:]
                while len(_detail) > 0 and _detail[-1] == " ":
                    _detail = _detail[:-1]
                detail = _detail
            elif (identifier == "sense.repo.release-retention"
                  and "worktrees" in item and state != "verified"):
                # Live 2026-12-27: the 02:16:18Z and 02:28:00Z scans both
                # read drift with worktrees=14 live=5 reclaimable=9 held=0
                # legacy=0 kept=8 over=1 created7d=13 bytes=0.36GiB and the
                # same reasons; only the humanized `oldest=0.2d` aged to
                # `0.3d`, and the 02:28 notice re-listed the reading. Identity
                # keys on the condition structure (worktree counts, over and
                # reasons); the humanized oldest age, the rolling created7d
                # window and the byte total are views kept in the stored
                # sample, while a real change in the over set or the byte
                # ceiling still moves over or reasons. Verified scans keep
                # their existing empty identity so routine delivery churn in
                # live/reclaimable counts cannot notify.
                detail = json.dumps({
                    "worktrees": item.get("worktrees"),
                    "live": item.get("live"),
                    "reclaimable": item.get("reclaimable"),
                    "held": item.get("held"),
                    "legacy": item.get("legacy"),
                    "kept": item.get("kept"),
                    "over": item.get("over"),
                    "reasons": item.get("reasons"),
                }, sort_keys=True)
            elif item["kind"] == "declaration" or state != "verified":
                detail = sample_text
                if identifier == "sense.ledger.evidence-binding":
                    # Notification identity ignores the volatile read_at and
                    # bound=N tokens anywhere in the sample; both stay in
                    # stored/reader-facing data. `bound` counts the post-clause
                    # outcome rows the growing tape names — a coverage tier
                    # that advances on every publication while the flagged
                    # condition (owed/violating/latest_bad/coverage_incomplete)
                    # is unchanged, so a bound-only move re-announced drift on
                    # 7/80 recent scans (00:33 bound=7253 -> 00:44 bound=7254,
                    # wake 2026-12-27). Matched on a token boundary, so a
                    # reordered producer sample cannot drop other fields into
                    # the slot. Boundary-correct, position-independent removal;
                    # uses only slicing so discovery stays outside the parsing
                    # boundary.
                    for _needle in ("read_at=", "bound="):
                        _out = ""
                        _i = 0
                        _n = len(detail)
                        while True:
                            _idx = detail.find(_needle, _i)
                            if _idx < 0:
                                _out += detail[_i:]
                                break
                            _boundary = (_idx == 0 or detail[_idx - 1] == " ")
                            _end = detail.find(" ", _idx)
                            if _end < 0:
                                _end = _n
                            if _boundary and _end > _idx + len(_needle):
                                _start = _idx - 1 if (_idx > 0 and detail[_idx - 1] == " ") else _idx
                                _out += detail[_i:_start]
                                _i = _end
                            else:
                                _out += detail[_i:_idx + len(_needle)]
                                _i = _idx + len(_needle)
                        detail = _out
                    while len(detail) > 0 and detail[0] == " ":
                        detail = detail[1:]
                    while len(detail) > 0 and detail[-1] == " ":
                        detail = detail[:-1]
            elif identifier == "sense.proc.cpu-busy":
                detail = "high" if re.search(r"(?:^|\s)high(?:$|\s)", sample_text) else "not-high"
            elif identifier == "sense.thermal.hwmon":
                detail = json.dumps(item.get("identity", []), ensure_ascii=False, sort_keys=True)
            else:
                detail = ""
            result[identifier] = (state, detail)
        return result

    current_signature = signature({"observations": readings})
    old_signature = signature(previous)
    changed = [name for name in current_signature if current_signature[name] != old_signature.get(name)]
    old_space = next((item for item in (previous or {}).get("observations", [])
                      if item.get("id") == "sense.space.light"), None)
    new_space = next((item for item in readings if item.get("id") == "sense.space.light"), None)
    if new_space and _space_new_event(old_space, new_space) and "sense.space.light" not in changed:
        changed.append("sense.space.light")
    if previous is not None and not changed:
        return
    change_details = []
    for name in changed:
        if previous is None:
            change_details.append(name)
            continue
        old_reading = next((item for item in previous.get("observations", [])
                            if item["id"] == name), None)
        new_reading = next((item for item in readings if item["id"] == name), None)
        if name == "sense.space.light" and old_reading and new_reading:
            if _space_new_event(old_reading, new_reading):
                change_details.append(f"{name} {new_reading['event_sample']}")
            elif (old_reading.get("reason"), new_reading.get("reason")) in (
                    ("light-null-gap", "light-stream-frozen"),
                    ("light-stream-frozen", "light-null-gap")):
                # The same absent coverage judged for longer is the reader's
                # duration class, not a light change and not a baseline shift.
                change_details.append(f"{name} gap duration class "
                                      f"{old_reading['reason']} -> "
                                      f"{new_reading['reason']}")
            else:
                change_details.append(f"{name} availability/provenance baseline (not a physical transition)")
            continue
        if old_reading and new_reading and old_reading["state"] == new_reading["state"] == "verified":
            if name == "sense.proc.cpu-busy":
                old_class = "high" if re.search(
                    r"(?:^|\s)high(?:$|\s)", str(old_reading["sample"])) else "not-high"
                new_class = "high" if re.search(
                    r"(?:^|\s)high(?:$|\s)", str(new_reading["sample"])) else "not-high"
                change_details.append(
                    f"{name} class {old_class} -> {new_class} (short sample: "
                    f"{old_reading['sample']} -> {new_reading['sample']})")
                continue
            if name == "sense.thermal.hwmon":
                def describe_identity(reading):
                    return "; ".join(
                        f"channel {item.get('channel', 'unknown')}, "
                        f"parent device {item.get('parent') or 'unavailable'}"
                        for item in reading.get("identity", []) if isinstance(item, dict)
                    ) or "unavailable"
                old_identity = describe_identity(old_reading)
                new_identity = describe_identity(new_reading)
                change_details.append(f"{name} identity {old_identity} -> {new_identity}")
                continue
        change_details.append(name)
    change_text = ("Initial baseline." if previous is None else
                   "Material changes: " + "; ".join(change_details) + ".")
    lines = [f"[discovery] Read-only scan at {snapshot['created']} on {snapshot['node']}.",
             f"Producer: {producer_label(home, snapshot.get('producer'))}.",
             change_text,
             f"Available commands ({len(available)}): {', '.join(available) or 'none'}.",
             f"Unavailable commands ({len(unavailable)}): {', '.join(unavailable) or 'none'}.",
             "Verified readings: " + ("; ".join(f"{item['id']} = {item['sample']}" for item in verified) or "none") + "."] + [
        f"{state[:1].upper()}{state[1:]} readings: " +
        ("; ".join(f"{item['id']} — {item['sample']}" for item in nonverified
                   if str(item["state"]) == state) or "none") + "."
        for state in sorted({str(item["state"]) for item in nonverified})] + [
             (f"Full sample: {artifact.resolve()}." if artifact.exists()
              else f"Full sample: absent ({artifact.resolve()})."),
             "Next: senses should verify useful unknown or drift readings or record why the source is unavailable; "
             "discover should seek one new useful read."]
    Feed(home).append("discover", "\n".join(lines))


def latest(home: Path) -> dict[str, object] | None:
    """Read a complete observation receipt, or treat malformed evidence as absent.

    Samples retain their JSON types (including numeric counters and lists).
    State strings are open-ended: admitting a receipt does not verify its reads.
    """
    path = home / "discovery" / "latest.json"
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("observations"), list):
        return None
    for item in snapshot["observations"]:
        if (not isinstance(item, dict)
                or not all(isinstance(item.get(key), str) for key in ("id", "kind", "state"))
                or "sample" not in item):
            return None
    return snapshot


RENEWAL_MAX_AGE_SECONDS = 600.0
"""Renew before the panes' 900-second freshness gate, leaving 300 seconds of margin."""


def scan_window_aoi(home: Path, *, now=None, window: int = 100) -> dict | None:
    """Windowed AoI over prior receipts' acquisition starts, additive beside ``age_bounds``.

    ``scan()`` publishes one ``created`` per receipt, stamped at acquisition
    end. The data a receipt carries was observed at its ``acquisition.start``,
    so that instant is the sawtooth update ``u(t)`` (Yates Eq. 2-3, peak
    ``Δ^{(p)}`` §II-B), not the publish stamp. ``now`` defaults to the current
    clock; callers that have a snapshot ``created`` pass it so a second reader
    recomputes from published fields alone. ``None`` on warmup (<2 receipts) —
    the same ``unknown`` vocabulary as ``classify_age``.

    Ledger-band note: the newest on-disk receipt may be the one whose
    ``created`` the caller passes as ``now``. Its observation instant is then
    excluded so a recomputation matches what the publisher counted (it read
    only prior receipts).
    """
    from datetime import datetime, timezone

    pairs = read_scan_acquisitions(home, window=window + 1)
    if now is None:
        now = datetime.now(timezone.utc)
    elif not isinstance(now, datetime) or now.tzinfo is None:
        return None
    if pairs and pairs[-1][1].astimezone(timezone.utc) == now.astimezone(timezone.utc):
        pairs = pairs[:-1]
    pairs = pairs[-window:] if window and window > 0 else pairs
    if len(pairs) < 2:
        return None
    stamps = [started for started, _created in pairs]
    lags = [(created - started).total_seconds() for started, created in pairs]
    # Negative lags are incompatible receipts; drop to UNKNOWN rather than clamp.
    if any(lag < 0 for lag in lags):
        return None
    return aoi_summary(stamps, now=now, lags=lags)


def scan_initial_age(home: Path, *, window: int = 100) -> dict | None:
    """Acquisition duration as a lag: ``created - acquisition.start`` over prior receipts.

    The windowed AoI counts from the observation instant, so each receipt's
    age at publish already includes its own acquisition duration. This reports
    that lag (median, max, n) beside the AoI so the understatement is visible.
    Warmup (no prior receipts) is ``None``.
    """
    lags = [(created - started).total_seconds()
            for started, created in read_scan_acquisitions(home, window=window)]
    lags = [lag for lag in lags if lag >= 0]
    if not lags:
        return None
    ordered = sorted(lags)
    middle = len(ordered) // 2
    median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    return {"median": float(median), "max": float(ordered[-1]), "n": len(ordered)}


def scan_age(home: Path) -> float | None:
    """Conservative upper acquisition age in seconds; legacy/incompatible receipts are unknown."""
    bounds = age_bounds(latest(home))
    return None if bounds is None else bounds[1] / 1_000_000_000


def _host_capacity_defers_scan(home: Path) -> tuple[bool, str]:
    """Whether host capacity requires deferring a discovery renewal.

    Reads ``recovery/host-capacity.json`` via the recovery boundary.
    Deferred when the slice is LIMITED/CRITICAL without a sustained clear
    window. ``stable_seconds`` is 120 (host-config.json). A missing file means
    no controller evidence — allow the scan so unit tests and fresh sites are
    not blocked. A readable limited state with ``clear_since`` null or <120s
    defers. UNKNOWN/limited with no clear window defers (fail-closed).
    """
    path = home / "recovery" / "host-capacity.json"
    try:
        row = recovery_io.read_json(path)
    except FileNotFoundError:
        return False, "no host-capacity file"
    except ValueError as exc:
        return False, f"host-capacity unreadable: {exc}"
    except OSError as exc:
        return False, f"host-capacity unreadable: {exc}"
    try:
        state = row.get("state")
        limited = row.get("limited")
        clear_since = row.get("clear_since")
        checked_at = row.get("checked_at")
        now = time.time()
        from .host_capacity import GUARD_MAX_AGE
        if not isinstance(checked_at, (int, float)) or not 0 <= now - checked_at <= GUARD_MAX_AGE:
            return True, f"host-capacity stale checked_at={checked_at} now={now:.0f} -> defer"
        if state not in {"NORMAL", "LIMITED", "CRITICAL", "UNKNOWN"}:
            return False, f"host-capacity unknown state {state!r}"
        STABLE = 120.0
        if limited is True or state in {"LIMITED", "CRITICAL", "UNKNOWN"}:
            if clear_since is None:
                return True, f"host-capacity {state} clear_since=null limited={limited} -> defer {STABLE:.0f}s window"
            if not isinstance(clear_since, (int, float)):
                return True, f"host-capacity {state} clear_since invalid -> defer"
            held = now - clear_since
            if held < STABLE:
                return True, f"host-capacity {state} clear_since held {held:.0f}s < {STABLE:.0f}s -> defer"
        return False, f"host-capacity {state} clear_since={clear_since} -> allow"
    except Exception as exc:
        return False, f"host-capacity check error {exc} -> allow"


def capacity_deferral(home: Path) -> tuple[bool, str]:
    """Production scan admission: the capacity deferral, with its reason.

    ``renew_scan`` returns a bare ``None`` for both fresh and deferred, so the
    CLI cannot tell a skip from a hold. This names the hold; ``renew_scan``
    delegates here so the two paths cannot drift (2026-12-15: the readings
    producer and the discover mind both call ``discover scan`` directly,
    bypassing ``renew_scan`` entirely, which is how a CRITICAL slice kept
    scanning every 600 s).
    """
    return _host_capacity_defers_scan(home)


def renewal_overdue(home: Path, max_age_seconds: float = RENEWAL_MAX_AGE_SECONDS) -> bool:
    """Whether the retained scan is provably at or past ``max_age_seconds``.

    A capacity hold must not outlive the snapshot it holds: past max_age the
    snapshot is UNKNOWN to its subscribers, so the hold saved pressure but cost
    the detector. Only ``stale`` counts: an unreadable or straddling age
    (``unknown``) keeps the hold, since it is not evidence that the snapshot
    has expired, and a hold that cannot be measured cannot be extended by
    guessing.
    """
    return classify_age(age_bounds(latest(home)), max_age_seconds) == "stale"


def renew_scan(home: Path, max_age_seconds: float = RENEWAL_MAX_AGE_SECONDS) -> Path | None:
    """Renew a missing or old scan without requiring a resident mind wake.

    Return the new artifact path, or None while the latest scan is fresh
    or host capacity requires a hold (LIMITED/CRITICAL without 120s clear).
    scan() updates latest.json and deduplicates unchanged states in the feed.
    """
    bounds = age_bounds(latest(home))
    if classify_age(bounds, max_age_seconds) == "recent":
        return None
    defer, reason = capacity_deferral(home)
    if defer:
        return None
    return scan(home)

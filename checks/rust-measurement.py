#!/usr/bin/env python3
"""Detector: the cache-miss read cost that would reopen the next Rust slice.

The rust-plan `next-rust-slice` task is closed on one number (plan 10.39): the
forced full fold of a role's tape, `Feed(home).role_entries(role, _force_full=True)`,
measured in a fresh process. The re-open trigger is a cost above 5 CPU-s of the
Python reader or a peak RSS above 200 MB for any role. Until this detector
existed nothing ran that measurement on a schedule, so the slice could only
reopen by hand.

The 5 CPU-s bar stays on the Python reader, whose history (3.2-4.4 CPU-s) is the
calibration. The fold also spends CPU in the Rust children `feed.py` spawns, so
each reading records `children_cpu_s` and their sum `fold_cpu_s`, and the summary
prints reader, children and total. Cold due-cohort folds carry no total bar: a
forced fold at load1 4.34 on 3 CPUs measured senses children 19.6 s (total
23.6) against 3.1-3.6 s in eight quiet folds (plan 10.54/10.55), so a total bar
calibrated on quiet runs would flap under contention; cold rows stay under the
control-adjusted slope rule. Warm rows (record_decisions `N` at most 300) do
carry a bar on the fold-child user time since the payload fix made them the
dominant seam: post-fix warm rows read `mishe-role-view` user 0.451-0.549
CPU-s, and a calm-band warm row above 0.80 user CPU-s is RED (plan 10.308).
Every run records all of these quantities in the history, which is where the
cold bar stays to be calibrated.

For each role a fresh child first reads the existing role cache the way a wake
does. The forced full fold runs second because it can replace that cache.
When the ordinary read also folds, it can warm the verified-record store before
the forced read, so both readings retain their own costs and diagnostics.
The live child observes whether the real `_load_role_cache` call returned a
projection (hit) or `None` (miss); if the read skipped that branch, cache state
stays UNKNOWN. This wrapper only records the return value and passes it through.
The two readings must agree on `view_digest` and `entries`. A disagreement on a
still tape is RED; a disagreement on a moving tape is UNKNOWN.

Each fold counts the verifier's V (served), N (reverified) and S (skipped)
decision lines as the existing feed drain reads them, and records whether it
rebuilt the tape's frame index. These observations help attribute child CPU
outliers. A fold with no observed verifier decision leaves the decision counts
null (UNKNOWN), rather than fabricating a zero-count pass.

This is a System 0 duty: a deterministic measurement, no judgment. Each role is
folded in its own child process, so CPU and peak RSS are not shared between
roles. The host guard comes first: a measurement made on a saturated host would
skew the numbers, so under the guard the run is skipped and reads UNKNOWN, never
GREEN.

The guard reads what actually distorts a CPU-time measurement, not ambient
activity: this slice's CPU `full`, memory `some` and IO `some` pressure
(judged when the slice is present; host PSI recorded, §10.185/§10.186)
and this host's CPU pressure (PSI `some avg10`), and the memory headroom
floor. Host loadavg is recorded in every guard fact but never judged: it counts runnable tasks
outside the 4.5-CPU plant slice on a 16-CPU machine (sizing the bar from the
cgroup budget skipped every hourly run from 2026-12-14T04:39Z at loads
6.83-20.70, while 516 retained completed samples ran at load1 up to 15.68;
plan 10.180). The earlier flat `load1 > 2` bar skipped on the minds' own
model drivers: three forced folds under load1 2.93-3.29 came in at
3.207/3.421/3.869 CPU-s for senses and 3.214/3.240/3.613 for genome against
a 5.0 CPU-s trigger, the same band as the quiet runs, while 21% of hourly
runs were skipped (plan 10.41/10.44). A 25% CPU-pressure bar then skipped the
live pin at `some avg10` 32.85 with load1 1.17; forced at `some avg10` 39.56
the same fold measured 4.161 CPU-s, 17% under the trigger, so the bar is 60
and only severe contention skips (plan 10.45). An unreadable load, slice PSI,
pressure or meminfo file is still UNKNOWN, never GREEN.

Verdicts:
  GREEN   0  every role measured under its triggers, the live and rebuilt views
              agree, and the installed bytes match the release source.
  RED     2  either reading is over a reader CPU or RSS trigger, a warm fold
              child's user time is over its bar, or the live view disagrees
              with the rebuilt one on a still tape.
  UNKNOWN 3  skipped by the host guard, a child failed, the site is missing, or
              the installed bytes could not be checked against the release.

The latest reading is written to an ignored artifact under the site home so a
person can read the raw numbers. Every run also appends one JSON line to
`rust-measurement-history.jsonl` next to it: a completed sample keeps its
readings and guard facts, a guard skip keeps the reason and the guard facts it
observed. The 60 bar in §10.45 rests on one measured point, so the history is
how the next calibration gets a curve instead of another forced fold; it is
bounded to the newest `HISTORY_MAX_LINES` lines.

Each run also checks the binary side of the same slice, because a CPU reading of
a path that cannot run says nothing. Binaries with a promoted component under
`$SITE/components/NAME/current` are checked against that component's manifest
and pointer: the runtime pin is a separate source tree and does not own those
bytes. Other binaries are compared with the pinned release source. A source
difference is positive drift: the reading then cannot stand for the
authoritative source, so the run is RED. A record whose sha256 no longer
matches its bytes is RED too, since the resolver refuses those bytes. A site
with no `bin/` installs, a crate with no install record, a malformed component
pointer, a release whose commit git cannot read, or an install commit git
cannot resolve is UNKNOWN (exit 3): unverified bytes cannot stand behind a
GREEN about the path that runs them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Installed binary under $SITE/bin : crate directory under rust/.
CRATES = {
    "mishe-cgroup-counters": "mishe-cgroup-counters",
    "mishe-network-probe": "mishe-network-probe",
    "mishe-records": "mishe-records",
    "mishe-signal-sample": "mishe-signal-samples",
    "mishe-systemd-show": "mishe-systemd-show",
    "mishe-role-view": "mishe-role-view",
    "mishe-snapshot": "mishe-snapshot",
    "mishe-tape": "mishe-tape",
    "mishe-unit-paths": "mishe-unit-paths",
}
# Fingerprint: every per-crate rust-toolchain.toml currently pins the same
# channel (md5-verified 2026-12-13), and .cargo/config.toml is root-level,
# not per-crate, so per-crate SOURCE_NAMES is the right granularity here.
SOURCE_NAMES = ("Cargo.toml", "Cargo.lock", "build.rs", "rust-toolchain.toml")
# A crate's compiled bytes also change when a sibling it path-depends on changes:
# role-view links ../mishe-records, so a records edit is role-view drift too.
PATH_DEPENDENCY = re.compile(r'path\s*=\s*"(\.\./[^"]+)"')


def crate_source_roots(repo: Path, crate: str) -> list[str]:
    """The crate's own tree plus every sibling it path-depends on, transitively.

    A dependency outside the crate directory is exactly the source the
    single-crate pathspec could not see; an unreadable manifest names no extra
    root and the caller's diff then stays bounded to the known ones.
    """
    roots: list[str] = []
    pending = [crate]
    seen = {crate}
    while pending:
        name = pending.pop()
        if name not in roots:
            roots.append(name)
        try:
            text = (repo / "rust" / name / "Cargo.toml").read_text()
        except OSError:
            continue
        for raw in PATH_DEPENDENCY.findall(text):
            resolved = os.path.normpath(f"rust/{name}/{raw}")
            if not resolved.startswith("rust/"):
                continue
            dependency = resolved[len("rust/"):]
            if dependency not in seen:
                seen.add(dependency)
                pending.append(dependency)
    return roots

def _source_drift(repo: Path, pin: str, source: str, crate: str) -> tuple[bool, str | None]:
    """Whether a binary's source commit lacks source the release carries.

    The comparison follows the crate's path dependencies, because a sibling's
    edit changes the linked bytes while the crate's own directory is untouched.
    Returns (drift, reason): drift is False when the source is the pin or newer,
    and reason is None unless the comparison itself could not be read.
    """
    if source == pin:
        return False, None
    ahead = _git(repo, "merge-base", "--is-ancestor", pin, source)
    if ahead.returncode == 0:
        return False, None  # source newer than the release: nothing it lacks
    base = _git(repo, "merge-base", pin, source)
    if base.returncode != 0 and _shallow_hides(repo, pin, source):
        return False, (f"cannot tell whether {source[:8]} predates {pin[:8]}: a shallow "
                       f"clone hides their shared history")
    roots = crate_source_roots(repo, crate)
    diff = _git(repo, "diff", "--quiet", source, pin, "--",
                *(path for root in roots for path in _crate_pathspec(root)))
    if diff.returncode == 1:
        return True, (f"{'/'.join(roots)} source differs between install "
                      f"{source[:8]} and release {pin[:8]}")
    if diff.returncode != 0:
        return False, (f"cannot compare {source[:8]}..{pin[:8]}: "
                       f"{(diff.stderr or diff.stdout).strip()[:200]}")
    return False, None


def _shallow_hides(repo: Path, pin: str, source: str) -> bool:
    """Whether a shallow graft boundary, not real history, explains a failed merge-base.

    A shallow clone cuts history at the commits named in ``.git/shallow``, so two
    tips with a shared ancestor can still report none when that ancestor is not
    fetched. A grafted commit reachable from either tip means the clone is
    truncated below it, and the answer is unknown rather than absent.
    """
    shallow = _git(repo, "rev-parse", "--is-shallow-repository").stdout.strip()
    if shallow != "true":
        return False
    grafts = _git(repo, "rev-parse", "--git-path", "shallow").stdout.strip()
    try:
        commits = Path(repo, grafts).read_text().split()
    except OSError:
        return False
    return any(_git(repo, "merge-base", "--is-ancestor", commit, tip).returncode == 0
               for commit in commits for tip in (source, pin))


def _crate_pathspec(crate: str) -> tuple[str, ...]:
    """Every path in one crate whose change alters its compiled bytes.

    Only the ``src/`` tree and the manifest files feed the installed binary:
    Cargo compiles examples, benches and tests as separate targets that are
    never linked into it, so a change there (the records differential
    harnesses under ``examples/``, 2026-12-13) is not drift. A ``src`` file
    pulled in by ``include!`` or ``#[path]`` still counts, because it lives
    under ``src/``; a nonstandard bin/lib path outside ``src/`` would need
    its manifest entry added here deliberately.
    """
    return (f":(glob)rust/{crate}/src/**/*.rs",
            f":(glob)rust/{crate}/src/*.rs",
            *(f"rust/{crate}/{name}" for name in SOURCE_NAMES))


DEFAULT_ROLES = ("senses", "genome")
DEFAULT_CPU_TRIGGER_S = 5.0  # the Python reader's own CPU; long history, 3.2-4.4 s
DEFAULT_RSS_TRIGGER_KB = 200 * 1024
# Warm-row fold-child user CPU bar (plan 10.308): a forced fold that
# re-verifies at most this many due rows is "warm". Post-payload-fix warm
# rows read `mishe-role-view` user 0.451-0.549 CPU-s (16 role readings across
# 12 green samples on 2026-12-24), so 0.80 sits ~1.45x above the observed
# maximum and catches a regression in the dominant Rust child that the 5
# CPU-s Python reader bar cannot see. Cold/burst rows keep the slope rule.
WARM_N_MAX = 300
DEFAULT_WARM_CHILD_USER_TRIGGER_S = 0.80
DEFAULT_MAX_LOAD_FRAC = 1.0  # recorded fact only; see host_guard — host loadavg counts tasks outside the plant slice, so it cannot judge this slice's headroom
DEFAULT_MAX_SLICE_CPU_FULL = 10.0  # slice cpu.pressure full avg10 %, the plant-cpu-throttle STALL_PRESSURE (10): runnable slice work stalls only when the quota binds
# A busy slice is usually a wake that ends in minutes, and PSI avg10 decays over
# ten seconds. 2026-12-15T18:21Z to 2026-12-16T16:43Z the hourly run skipped
# 11 of 22 times on a single point-in-time sample; re-polling before the skip
# lets a transient burst pass. The run itself takes ~10 s against a 240 s limit.
DEFAULT_QUIET_WAIT_S = 90.0
DEFAULT_QUIET_POLL_S = 15.0
# Percent of a 10 s window stalled on CPU. Measured: a fold at some avg10 39.56
# came in at 4.161 CPU-s, 17% under the 5.0 trigger, so pressure this high still
# leaves the verdict intact; only severe contention (>60%) skips. A 25 bar was
# calibrated on one quiet sample (some avg10 4.14) and skipped the live pin at
# some avg10 32.85 with load1 1.17 (plan 10.45).
DEFAULT_MAX_CPU_PRESSURE = 60.0
DEFAULT_MAX_MEMORY_PRESSURE = 10.0  # percent of a 10 s window stalled on memory
# A cold role read is mostly tape I/O. On 2026-12-10 the senses forced fold hit the
# 240 s timeout with IO PSI some avg10 at 16.97 while CPU was at 1.06, so the
# guard must refuse an IO-stalled host too, not only CPU and memory stalls.
DEFAULT_MAX_IO_PRESSURE = 10.0
DEFAULT_MIN_FREE_KB = 8 * 1024 * 1024
DEFAULT_TIMEOUT_S = 240
ARTIFACT_DIR = Path("artifacts") / "rust-plan-20261107"
HISTORY_MAX_LINES = 2000

CHILD = r"""
import hashlib, json, os, resource, subprocess, sys, time
from pathlib import Path

# Popen reaps children with os.waitpid, which discards their rusage. wait4
# returns the same wait result plus the reaped child's rusage: capture pid ->
# executable at spawn and fold each child's CPU into that executable's bucket.
# Keep user and system time separate: the cold fold's child swings were mostly
# kernel time, and only a user-time change can justify spending a slice here.
# Popen serialises reaping under its own waitpid lock, so one child is handled
# at a time and the dicts need no second lock.
_exe_of_pid = {}
_child_cpu_by_exe = {}
_child_cpu_split_by_exe = {}
# The fold child's own peak RSS (plan 10.179): wait4 ru_maxrss is
# max(parent, child), so it cannot attribute the child's peak. The child
# prints its own VmHWM on its timings stderr line when asked with
# --timings; production feed.py never passes that flag, so only this
# harness reads it, and the timings stderr is drained here, not by feed.
_child_peak_kb_by_exe = {}
_popen_init = subprocess.Popen.__init__

def _peak_kb_from(data):
    try:
        text = data.decode("ascii", "replace")
    except Exception:
        return None
    for line in text.splitlines():
        if line.startswith("timings "):
            for part in line.split()[1:]:
                if part.startswith("peak_kb="):
                    try:
                        value = int(part.split("=", 1)[1])
                    except ValueError:
                        return None
                    return value if value > 0 else None
    return None

class _CapturedStderr:
    # feed.py reads proc.stderr.read() only after proc.wait() (error path and
    # the complete path's fault check); serve the drained bytes with the
    # timings line removed, so a fault still maps exactly as production.
    def __init__(self, thread, chunks, raw):
        self._thread = thread
        self._chunks = chunks
        self._raw = raw
        self._cache = None
    def _data(self):
        if self._cache is None:
            self._thread.join(timeout=10)
            data = b"".join(self._chunks)
            self._cache = b"".join(
                ln for ln in data.splitlines(True) if not ln.startswith(b"timings "))
        return self._cache
    def read(self, size=-1):
        data = self._data()
        return data if size is None or size < 0 else data[:size]
    def readline(self, *a, **kw):
        data = self._data()
        return data.splitlines(True)[0] if data else b""
    def close(self):
        try:
            self._raw.close()
        except Exception:
            pass
    def __getattr__(self, name):
        return getattr(self._raw, name)

def _recording_popen_init(self, args, *a, **kw):
    argv = args if isinstance(args, (list, tuple)) else str(args).split()
    exe = os.path.basename(str(argv[0])) if argv else "<unknown>"
    ask_timings = exe == "mishe-role-view" and "--timings" not in argv
    if ask_timings:
        args = list(argv) + ["--timings"]
        kw["stderr"] = subprocess.PIPE
    _popen_init(self, args, *a, **kw)
    _exe_of_pid[self.pid] = exe
    if ask_timings and self.stderr is not None:
        import threading
        raw = self.stderr
        chunks = []
        def _drain():
            try:
                while True:
                    data = raw.read1(65536) if hasattr(raw, "read1") else raw.read(65536)
                    if not data:
                        break
                    chunks.append(data)
            except (OSError, ValueError):
                pass
            _child_peak_kb_by_exe[exe] = _peak_kb_from(b"".join(chunks))
        thread = threading.Thread(target=_drain, daemon=True)
        thread.start()
        self._mishe_drain_thread = thread
        self.stderr = _CapturedStderr(thread, chunks, raw)

def _wait4(pid, options):
    got, status, usage = os.wait4(pid, options)
    if got > 0:
        name = _exe_of_pid.pop(got, None)
        if name is not None:
            _child_cpu_by_exe[name] = (_child_cpu_by_exe.get(name, 0.0)
                                       + usage.ru_utime + usage.ru_stime)
            split = _child_cpu_split_by_exe.setdefault(
                name, {"user": 0.0, "system": 0.0})
            split["user"] += usage.ru_utime
            split["system"] += usage.ru_stime
    return got, status

if hasattr(os, "wait4"):
    subprocess.Popen.__init__ = _recording_popen_init
    os.waitpid = _wait4

from mishe_tauftauf.feed import Feed
import mishe_tauftauf.feed as feed_module

# Observe the persisted-cache decision made by the real role_entries call in
# this fresh process. A method invocation returning a projection is a hit; a
# None result is a miss. If the checkpoint is invalid, the tape is absent, or
# forced mode skips the cache branch, leave the observation UNKNOWN.
_role_cache_miss = None
if hasattr(feed_module.Feed, "_load_role_cache"):
    _load_role_cache = feed_module.Feed._load_role_cache

    def _observing_load_role_cache(self, *args, **kwargs):
        global _role_cache_miss
        result = _load_role_cache(self, *args, **kwargs)
        _role_cache_miss = result is None
        return result

    feed_module.Feed._load_role_cache = _observing_load_role_cache

# Observe the decision stream at the Python boundary. Two paths verify records
# now, so both are counted the same way and neither is narrowed: the extending
# read's records child (its drain thread, wrapped below without touching framing
# or verification) and the Rust role-view fold, which verifies in-process and
# reports its split as `decisions=V/N/S` on the fold line (read by wrapping the
# stream the production caller consumes). No decision lines means verification
# was not observed and stays UNKNOWN rather than looking like a zero-cost pass.
_record_decisions = {"V": 0, "N": 0, "S": 0}
# The fold line's own projection sizes: view is the held-entry count, and the
# bimodal peak-RSS band (89.9-93.3 vs 103.7-104.1 MB, plan 10.177) can only be
# attributed to retention when this count is recorded beside the RSS.
_VIEW_COUNT_NAMES = ("view", "control", "inbox", "recent", "sources")
_record_view_counts = {}

def _count_fold_decisions(fold_line):
    fields = dict(part.split("=", 1) for part in fold_line.split() if "=" in part)
    for name in _VIEW_COUNT_NAMES:
        try:
            _record_view_counts[name] = int(fields[name])
        except (KeyError, ValueError):
            _record_view_counts[name] = None
    split = fields.get("decisions")
    if not split:
        return
    for name, value in zip(("V", "N", "S"), split.split("/")):
        try:
            _record_decisions[name] += int(value)
        except ValueError:
            return

if hasattr(feed_module, "_role_view_stream"):
    _role_view_stream = feed_module._role_view_stream

    def _counting_role_view_stream(*args, **kwargs):
        for item in _role_view_stream(*args, **kwargs):
            # The first item is (fold_line, entry_count); the rest are entries.
            if isinstance(item, tuple) and item and isinstance(item[0], str):
                _count_fold_decisions(item[0])
            yield item

    feed_module._role_view_stream = _counting_role_view_stream

if hasattr(feed_module, "_RecordsChild"):
    _records_drain = feed_module._RecordsChild._drain

    class _DecisionReader:
        def __init__(self, stream):
            self._stream = stream

        def readline(self, *args):
            line = self._stream.readline(*args)
            if line[:2] in (b"V ", b"N ", b"S "):
                _record_decisions[line[:1].decode("ascii")] += 1
            return line

        def __getattr__(self, name):
            return getattr(self._stream, name)

    def _counting_drain(child):
        child._proc.stdout = _DecisionReader(child._proc.stdout)
        return _records_drain(child)

    feed_module._RecordsChild._drain = _counting_drain

def child_cpu():
    u = resource.getrusage(resource.RUSAGE_CHILDREN)
    return u.ru_utime + u.ru_stime

def pressure_some(name):
    # PSI's `some avg10` is the percent of the last 10 s a resource was
    # contended. Coarse beside one fold, but it separates a spike that rode
    # host load from one on a quiet host, which the pre-run guard alone cannot
    # show. An unreadable file stays None, never a fabricated quiet reading.
    try:
        for line in open(f"/proc/pressure/{name}"):
            if line.startswith("some "):
                return float(line.split("avg10=", 1)[1].split()[0])
    except (OSError, ValueError, IndexError):
        pass
    return None

def peak_rss_kb():
    # VmHWM is this process's own high-water mark after exec. ru_maxrss is not
    # usable here: across fork+exec Linux carries the parent's RSS into the
    # child's ru_maxrss, so a large launcher (plan 10.57) inflates it 3x.
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

home, role = Path(sys.argv[1]), sys.argv[2]
forced = (sys.argv[3] if len(sys.argv) > 3 else "forced") == "forced"
p0 = pressure_some("cpu")
m0 = pressure_some("memory")
i0 = pressure_some("io")
c0 = time.process_time(); k0 = child_cpu(); t0 = time.perf_counter()
rows = Feed(home).role_entries(role, _force_full=forced)
c1 = time.process_time(); k1 = child_cpu(); t1 = time.perf_counter()
p1 = pressure_some("cpu")
m1 = pressure_some("memory")
i1 = pressure_some("io")
# The digest is taken after the timed window: hashing 36k rows is not fold work,
# and the two variants are compared by this value.
_digest = hashlib.sha256()
for _n, row in enumerate(rows):
    # One row at a time, the same \n-joined text the one-shot join hashed: the
    # join held every row's JSON and the final 36k-row string at once, 30 MB of
    # transient overhead attributed to this harness's peak RSS (plan 10.178).
    if _n:
        _digest.update(b"\n")
    _digest.update(json.dumps(
        row if isinstance(row, dict) else getattr(row, "__dict__", str(row)),
        sort_keys=True, default=str).encode())
digest = _digest.hexdigest()[:16]
print(json.dumps({
    "role": role,
    "feed_path": str(Path(feed_module.__file__).resolve()),
    "entries": len(rows),
    "view_digest": digest,
    "cpu_s": round(c1 - c0, 3),
    "children_cpu_s": round(k1 - k0, 3),
    "child_cpu_by_exe": ({k: round(v, 3) for k, v in sorted(_child_cpu_by_exe.items())}
                         if hasattr(os, "wait4") else None),
    "child_cpu_split_by_exe": (
        {name: {part: round(secs, 3) for part, secs in split.items()}
         for name, split in sorted(_child_cpu_split_by_exe.items())}
        if hasattr(os, "wait4") else None),
    "record_decisions": (_record_decisions if sum(_record_decisions.values()) else None),
    # The fold line's projection sizes, UNKNOWN when no fold line was read: the
    # held-entry count that the peak-RSS band is compared against (plan 10.177).
    "view_counts": (_record_view_counts if _record_view_counts.get("view") is not None
                     else None),
    # The fold child's own VmHWM (plan 10.179), UNKNOWN when the child did
    # not report one: the migration's memory number, next to the harness's
    # own bimodal VmHWM in maxrss_kb.
    "child_peak_kb_by_exe": (dict(sorted(_child_peak_kb_by_exe.items()))
                             if _child_peak_kb_by_exe else None),
    "checkpoint_rebuilt": None,
    "role_cache_miss": _role_cache_miss,
    "cpu_pressure_some_avg10_before": p0,
    "cpu_pressure_some_avg10_after": p1,
    "io_pressure_some_avg10_before": i0,
    "io_pressure_some_avg10_after": i1,
    "memory_pressure_some_avg10_before": m0,
    "memory_pressure_some_avg10_after": m1,
    "fold_cpu_s": round((c1 - c0) + (k1 - k0), 3),
    "elapsed_s": round(t1 - t0, 3),
    "maxrss_kb": peak_rss_kb(),
}))
"""


def _tape_stat(home: Path):
    # The tape's identity while the forced and cached folds run. A RED that
    # shows the tape moved between them is a sampling race, not a cache fault.
    # Same tape-path rule as Feed.__init__, read here without importing the feed.
    tape = home / ("chat.log" if (home / "chat.log").exists() or not (home / "feed").exists() else "feed")
    try:
        st = os.stat(tape)
        return [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
    except OSError:
        return None

def cgroup_cpu_quota() -> float | None:
    """CPUs this cgroup hierarchy actually grants, or None when there is no finite quota.

    Affinity is the cpuset, not the budget: the plant slice carries
    ``cpu.max 450000 100000`` (4.5 CPUs, plan 10.143), so a 16-CPU affinity can still
    be throttled to a quarter. The walk goes from this process's own cgroup up to the
    hierarchy root and keeps the smallest finite quota, since a child never gets
    more than its parent grants.
    """
    best: float | None = None
    try:
        with open("/proc/self/cgroup") as handle:
            relative = next((line.split(":", 2)[2].strip()
                             for line in handle if line.startswith("0::")), "")
    except OSError:
        return None
    base = Path("/sys/fs/cgroup")
    path = base / relative.lstrip("/")
    while path == base or base in path.parents:
        try:
            quota, period = (path / "cpu.max").read_text().split()
            if quota != "max" and int(period) > 0:
                share = int(quota) / int(period)
                best = share if best is None else min(best, share)
        except (OSError, ValueError):
            pass
        if path == base:
            break
        path = path.parent
    return best


def online_cpus() -> int:
    """The CPUs this process may run on, never zero."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


def cpu_budget() -> float:
    """The CPU share the host can actually give: affinity capped by the cgroup quota.

    A load bar over the cpuset alone overstates headroom: the plant slice is
    limited to 4.5 CPUs by ``cpu.max`` on a 16-CPU cpuset (plan 10.143), and the
    reboots' timer storms sat exactly in that gap (load 8-15 read "below" a 16 bar).
    Retained as a recorded fact; host loadavg no longer judges the guard
    (see `host_guard`).
    """
    cpus = float(online_cpus())
    quota = cgroup_cpu_quota()
    return cpus if quota is None else min(cpus, quota)


def _slice_cpu_pressure_full() -> tuple[bool, float | None]:
    """(slice_present, full avg10) for this plant slice's cpu.pressure.

    The path is the plant slice `plant-cpu-throttle` judges
    (`checks/plant-cpu-throttle.py` DEFAULT_SLICE), resolved for this uid;
    `full` is the fraction of the window in which every runnable slice task
    stalled — the quota binding on real work — not host-wide contention.
    An absent slice (a GitHub runner hosts no mishe-plants slice) reports
    ``(False, None)``: absence is environmental (no plant slice here to
    stall), so the guard records a fact and admits. A present but
    unreadable/unparseable file reports ``(True, None)`` and stays a skip.
    ``plant_slice_pressure`` is what the guard actually calls: it maps an
    unreadable slice to absence when the host cannot expose the slice at all
    (CI run 49262087155 and 49287226133 failed rust-measurement tests on exactly
    those two environments), and this function keeps the honest distinction for
    tests that inject it.
    """
    uid = os.getuid()
    path = Path(
        f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/"
        "mishe.slice/mishe-plants.slice/cpu.pressure")
    try:
        text = path.read_text()
    except FileNotFoundError:
        return False, None
    except OSError:
        return True, None
    for line in text.splitlines():
        if line.startswith("full "):
            for field in line.split()[1:]:
                if field.startswith("avg10="):
                    try:
                        return True, float(field.split("=", 1)[1])
                    except ValueError:
                        return True, None
    return True, None

def _slice_pressure_avg10(resource: str, line_prefix: str) -> tuple[bool, float | None]:
    """(slice_present, avg10) for one line of a plant-slice PSI file.

    Same present/absent/unreadable contract as `_slice_cpu_pressure_full`:
    FileNotFoundError is (False, None), any other OSError or unparseable
    content is (True, None).
    """
    uid = os.getuid()
    path = Path(
        f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/"
        f"mishe.slice/mishe-plants.slice/{resource}.pressure")
    try:
        text = path.read_text()
    except FileNotFoundError:
        return False, None
    except OSError:
        return True, None
    for line in text.splitlines():
        if line.startswith(line_prefix + " "):
            for field in line.split()[1:]:
                if field.startswith("avg10="):
                    try:
                        return True, float(field.split("=", 1)[1])
                    except ValueError:
                        return True, None
    return True, None


def _slice_memory_pressure_some() -> tuple[bool, float | None]:
    """(slice_present, some avg10) for this plant slice's memory.pressure."""
    return _slice_pressure_avg10("memory", "some")


def plant_slice_memory_pressure() -> tuple[bool, float | None]:
    """The plant slice's memory `some` avg10, or absence like `plant_slice_pressure`.

    A present-but-unreadable file collapses to absence for the same CI reason
    as the CPU reader; inject `slice_memory_pressure` to exercise the skip.
    """
    present, some = _slice_memory_pressure_some()
    if present and some is None:
        return False, None
    return present, some

def _slice_io_pressure_some() -> tuple[bool, float | None]:
    """(slice_present, some avg10) for this plant slice's io.pressure."""
    return _slice_pressure_avg10("io", "some")


def plant_slice_io_pressure() -> tuple[bool, float | None]:
    """The plant slice's io `some` avg10, or absence like `plant_slice_memory_pressure`.

    A present-but-unreadable file collapses to absence for the same CI reason
    as the CPU reader; inject `slice_io_pressure` to exercise the skip.
    """
    present, some = _slice_io_pressure_some()
    if present and some is None:
        return False, None
    return present, some


def pressure_some_avg10(path: Path) -> float | None:
    """The `some avg10` stall percentage, or None when the PSI file is unreadable."""
    try:
        for line in path.read_text().splitlines():
            if not line.startswith("some "):
                continue
            for field in line.split()[1:]:
                if field.startswith("avg10="):
                    return float(field.split("=", 1)[1])
    except (OSError, ValueError):
        return None
    return None


def host_guard(max_load: float | None, min_free_kb: int,
               max_cpu_pressure: float, max_memory_pressure: float,
               max_io_pressure: float = DEFAULT_MAX_IO_PRESSURE,
               max_slice_cpu_full: float = DEFAULT_MAX_SLICE_CPU_FULL,
               slice_pressure=None,
               slice_memory_pressure=None,
               slice_io_pressure=None
               ) -> tuple[str | None, dict]:
    """Return the reason the host is too loaded to measure, and the observed facts.

    Host loadavg is recorded, never judged: `/proc/loadavg` counts every
    runnable task on the 16-CPU machine, but this measurement runs inside
    the plant slice capped at 4.5 CPUs, so a host load of 8-12 says the
    *machine* is busy, not that the slice is starved. Measured 2026-12-14
    on the retained series: 516 completed samples ran at load1 up to 15.68
    (median 6.14), while the 4.5 budget bar added in f9d892185 skipped every
    hourly run from 04:39Z onward (loads 6.83-20.70); host CPU `full` stayed
    0.0 throughout, and health measured the same on its own series — no host
    CPU threshold is grounded, slice pressure is the judged number
    (`plant-cpu-throttle`, `docs/reference-signals.md`). The judged CPU
    facts are this slice's `cpu.pressure full` (whether runnable slice work
    actually stalls, bar `DEFAULT_MAX_SLICE_CPU_FULL`), this slice's memory
    and IO `some` PSI (§10.185/§10.186), and host CPU `some` PSI below.
    A caller-supplied `--max-load` still skips on host
    load, as before, for forced busy-host exercises.
    """
    facts: dict = {}
    try:
        load1 = float(Path("/proc/loadavg").read_text().split()[0])
    except (OSError, ValueError, IndexError) as exc:
        return f"loadavg unreadable: {exc}", facts
    cpus = online_cpus()
    budget = cpu_budget()
    bar = max_load if max_load is not None else DEFAULT_MAX_LOAD_FRAC * cpus
    facts.update({"load1": round(load1, 2), "load_bar": round(bar, 2), "online_cpus": cpus,
                  "cpu_budget": round(budget, 3)})
    if max_load is not None and load1 > bar:
        return f"loadavg {load1:.2f} above the {bar:g} bar over a {budget:g}-CPU budget", facts
    slice_present, slice_full = (slice_pressure or plant_slice_pressure)()
    if not slice_present:
        facts["slice_cpu_full_avg10"] = None
        facts["slice_cpu_unavailable_reason"] = "no mishe-plants slice on this host"
    elif slice_full is None:
        return "slice cpu pressure unreadable (mishe-plants slice cpu.pressure)", facts
    else:
        facts["slice_cpu_full_avg10"] = slice_full
        if slice_full > max_slice_cpu_full:
            return f"slice cpu pressure full avg10 {slice_full:g} above the {max_slice_cpu_full:g} bar", facts

    try:
        meminfo = Path("/proc/meminfo").read_text()
    except OSError as exc:
        return f"meminfo unreadable: {exc}", facts
    avail = None
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            avail = int(line.split()[1])
            break
    if avail is None:
        return "MemAvailable not found in meminfo", facts
    facts["mem_available_mb"] = avail // 1024
    if avail < min_free_kb:
        return f"MemAvailable {avail // 1024} MB below the {min_free_kb // 1024} MB floor", facts

    cpu_psi = pressure_some_avg10(Path("/proc/pressure/cpu"))
    if cpu_psi is None:
        return "cpu pressure unreadable (/proc/pressure/cpu)", facts
    facts["cpu_pressure_some_avg10"] = cpu_psi
    if cpu_psi > max_cpu_pressure:
        return f"cpu pressure some avg10 {cpu_psi:g} above the {max_cpu_pressure:g} bar", facts

    mem_psi = pressure_some_avg10(Path("/proc/pressure/memory"))
    if mem_psi is None:
        return "memory pressure unreadable (/proc/pressure/memory)", facts
    facts["memory_pressure_some_avg10"] = mem_psi
    # Judged memory fact is this slice's own stall (2026-12-14: host memory
    # some avg10 37.6 while mishe-plants.slice read 0.00 and gk.slice stalled
    # at 28.3 — same attribution as the slice CPU bar and health's dcca9c893).
    # Present slice: host PSI is recorded, never judged. Absent slice: the
    # host bar still judges, as before.
    mem_present, mem_some = (slice_memory_pressure or plant_slice_memory_pressure)()
    if not mem_present:
        facts["slice_memory_some_avg10"] = None
        facts["slice_memory_unavailable_reason"] = "no mishe-plants slice on this host"
        if mem_psi > max_memory_pressure:
            return f"memory pressure some avg10 {mem_psi:g} above the {max_memory_pressure:g} bar", facts
    elif mem_some is None:
        return "slice memory pressure unreadable (mishe-plants slice memory.pressure)", facts
    else:
        facts["slice_memory_some_avg10"] = mem_some
        if mem_some > max_memory_pressure:
            return f"slice memory pressure some avg10 {mem_some:g} above the {max_memory_pressure:g} bar", facts
    io_psi = pressure_some_avg10(Path("/proc/pressure/io"))
    if io_psi is None:
        return "io pressure unreadable (/proc/pressure/io)", facts
    facts["io_pressure_some_avg10"] = io_psi
    # Judged IO fact is this slice's own stall (plan 10.186: host IO some
    # avg10 16.52 while the slice read 11.81 — same attribution as memory
    # in 10.185; on 2026-12-14 IO was the binding skip, 25 of 137 skips).
    # Present slice: host PSI is recorded, never judged. Absent slice: the
    # host bar still judges, as before. The 2026-12-10 timeout that added
    # this bar was the slice's own tape I/O stalled, which the slice PSI
    # sees directly.
    io_present, io_some = (slice_io_pressure or plant_slice_io_pressure)()
    if not io_present:
        facts["slice_io_some_avg10"] = None
        facts["slice_io_unavailable_reason"] = "no mishe-plants slice on this host"
        if io_psi > max_io_pressure:
            return f"io pressure some avg10 {io_psi:g} above the {max_io_pressure:g} bar", facts
    elif io_some is None:
        return "slice io pressure unreadable (mishe-plants slice io.pressure)", facts
    else:
        facts["slice_io_some_avg10"] = io_some
        if io_some > max_io_pressure:
            return f"slice io pressure some avg10 {io_some:g} above the {max_io_pressure:g} bar", facts
    return None, facts


def plant_slice_pressure() -> tuple[bool, float | None]:
    """The plant slice's cpu.pressure full, or absence when this host has no readable one.

    ``host_guard`` judges whatever this returns, and a host whose cgroup root does
    not expose the plant slice (a GitHub runner, a container with a read-only
    cgroup root) reads as an absent slice rather than as an unreadable file: the
    guard decides whether to admit or skip the *measurement*, and a machine with no
    plant slice has no plant quota to bind. The facts still say the slice pressure
    was not observed (``slice_cpu_full_avg10`` None with the reason), so a verdict
    is never GREEN on a reading taken from a slice that does not exist. The
    present-but-unreadable distinction stays in ``_slice_cpu_pressure_full`` and
    is exercised by injecting ``slice_pressure`` (tests).
    """
    present, full = _slice_cpu_pressure_full()
    if present and full is None:
        return False, None
    return present, full


def _cache_state(role_cache_miss: bool | None) -> str:
    """Render the feed diagnostics flag; None means the fold never set it (no tape)."""
    if role_cache_miss is None:
        return "UNKNOWN"
    return "MISS" if role_cache_miss else "hit"


def fold_role(repo: Path, home: Path, role: str, timeout: int,
              variant: str = "forced") -> dict:
    """Measure one role's read in a fresh child process.

    ``forced`` rebuilds from the canonical tape, the original cache-miss price;
    ``live`` reads through the persisted role cache and the tape checkpoint, as
    a wake does.
    """
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    src = str(repo / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    # Dont-write alone still permits reading timestamp-valid stale bytecode.
    # Give this child an empty cache so its imports come from release sources.
    with tempfile.TemporaryDirectory(prefix="mishe-fold-pycache-") as cache:
        env["PYTHONPYCACHEPREFIX"] = cache
        proc = subprocess.run(
            [sys.executable, "-c", CHILD, str(home), role, variant],
            capture_output=True, text=True, timeout=timeout, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"{role} fold exited {proc.returncode}: {proc.stderr.strip()[-300:]}")
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError(f"{role} fold printed nothing")
    return json.loads(lines[-1])


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """Run one bounded read-only git query against the release worktree."""
    try:
        return subprocess.run(["git", "-C", str(repo), *args],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))


def binary_provenance(home: Path, repo: Path) -> dict:
    """Compare each installed Rust binary with its authoritative source.

    Drift is source the authoritative component or runtime release carries that
    the installed bytes were not built from; `broken` is an install record that
    no longer matches its bytes and that the resolvers therefore refuse.
    `unknown` names evidence this run could not
    read at all; it is reported and never turns into GREEN on its own. Every
    unreadable fact is named: one crate's unreadable record does not hide
    another's, because a person diagnosing the gap needs both.
    """
    facts: dict = {"checked": 0, "drift": [], "ahead": [], "broken": [], "dirty": [], "unknown": None, "digests": {}}
    missing: list[str] = []
    unknowns: list[str] = []
    bin_dir = home / "bin"
    if not bin_dir.is_dir():
        facts["unknown"] = f"no bin dir under {home}; no Rust installs to check"
        return facts
    head = _git(repo, "rev-parse", "--verify", "HEAD")
    pin = head.stdout.strip()
    if head.returncode != 0 or not pin:
        facts["unknown"] = f"release commit unreadable: {(head.stderr or head.stdout).strip()[:200]}"
        return facts
    for binary, crate in CRATES.items():
        record_path = bin_dir / f"{binary}.install.json"
        if not record_path.is_file():
            missing.append(binary)
            continue
        try:
            record = json.loads(record_path.read_text())
            recorded = str(record["sha256"])
            install_commit = str(record["source_commit"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            facts["broken"].append(f"{binary}: unreadable install record: {exc}")
            continue
        try:
            digest = hashlib.sha256((bin_dir / binary).read_bytes()).hexdigest()
        except OSError as exc:
            facts["broken"].append(f"{binary}: installed binary unreadable: {exc}")
            continue
        facts["checked"] += 1
        facts["digests"][binary] = digest
        if digest != recorded:
            facts["broken"].append(
                f"{binary}: sha256 {digest[:12]} != install record {recorded[:12]}")
        if record.get("source_dirty") is True:
            facts["dirty"].append(
                f"{binary}: built from uncommitted crate source (record names {install_commit[:8]})")
        component = home / "components" / binary / "current"
        if component.exists() or component.is_symlink():
            if not component.is_symlink():
                unknowns.append(f"{binary}: promoted component pointer is not a symlink")
                continue
            try:
                component_release = component.resolve(strict=True)
                releases_root = (home / "components" / binary / "releases").resolve(strict=True)
                component_release.relative_to(releases_root)
                manifest = json.loads((component_release / "manifest.json").read_text())
                component_sha = component_release.name
                # A manifest of null or a JSON array decodes fine but has no .get: without
                # this guard it raised AttributeError, which the except below does not
                # catch, so the check crashed instead of reporting the UNKNOWN verdict.
                if not isinstance(manifest, dict):
                    raise ValueError(f"component manifest is {type(manifest).__name__}, not an object")
                if (manifest.get("name") != binary or manifest.get("sha") != component_sha
                        or not isinstance(manifest.get("bin_sha256"), str)):
                    raise ValueError("component manifest does not match its release pointer")
                component_digest = hashlib.sha256(
                    (component_release / "bin" / binary).read_bytes()).hexdigest()
            except (OSError, ValueError, TypeError) as exc:
                unknowns.append(f"{binary}: promoted component provenance unreadable: {exc}")
                continue
            if component_digest != manifest["bin_sha256"]:
                unknowns.append(f"{binary}: promoted component bytes do not match manifest")
                continue
            if install_commit != component_sha:
                facts["drift"].append(
                    f"{binary}: installed source {install_commit[:8]} differs from "
                    f"promoted component {component_sha[:8]}")
            if digest != manifest["bin_sha256"]:
                facts["drift"].append(
                    f"{binary}: installed bytes {digest[:12]} differ from promoted "
                    f"component {manifest['bin_sha256'][:12]}")
            continue
        ahead = _git(repo, "merge-base", "--is-ancestor", pin, install_commit)
        if install_commit == pin:
            continue  # built from this release's own source: nothing to name
        if ahead.returncode == 0:
            # The bytes were built from source newer than this release: the release carries
            # no source the installed bytes lack, so this is not drift. Named, never hidden.
            facts["ahead"].append(f"{binary}: built from {install_commit[:8]}, newer than release {pin[:8]}")
            continue
        drift, why = _source_drift(repo, pin, install_commit, crate)
        if drift:
            facts["drift"].append(f"{binary}: {why}")
        elif why:
            unknowns.append(f"{binary}: {why}")
    if missing:
        unknowns.append(f"{len(missing)} crate(s) with no install record, bytes "
                        f"unverified: {', '.join(missing)}")
    if unknowns:
        facts["unknown"] = "; ".join(unknowns)
    return facts


def release_identity(repo: Path) -> tuple[dict | None, str | None]:
    """Identify a clean source tree; an editable or unreadable tree is unknown."""
    head = _git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    status = _git(repo, "status", "--porcelain", "--untracked-files=all", "--", "src")
    if head.returncode or not head.stdout.strip() or status.returncode:
        return None, "release commit or source status unreadable"
    if status.stdout:
        return None, "release source has uncommitted or untracked changes"
    return {"path": str(repo.resolve()), "commit": head.stdout.strip()}, None


def append_history(home: Path, record: dict, max_lines: int = HISTORY_MAX_LINES) -> None:
    """Append one run to the bounded history beside the latest artifact.

    A history write failure must not change the duty's verdict: the sample and the
    signal already exist, so the error is printed and the run continues.
    """
    path = home / ARTIFACT_DIR / "rust-measurement-history.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as fh:
            fh.write(json.dumps(record, separators=(",", ":")) + "\n")
        lines = path.read_text().splitlines()
        if len(lines) > max_lines:
            path.write_text("\n".join(lines[-max_lines:]) + "\n")
    except OSError as exc:
        print(f"rust-measurement: history not written: {exc.strerror or exc}", file=sys.stderr)


def _fmt_pressure(value) -> str:
    return "UNKNOWN" if value is None else f"{value:g}"


def _fmt_decisions(counts) -> str:
    if not counts:
        return "UNKNOWN"
    return "/".join(str(counts.get(name, 0)) for name in ("V", "N", "S"))


def _fmt_view(counts) -> str:
    """The fold line's held-entry count, or UNKNOWN when no fold line was read."""
    if not counts or counts.get("view") is None:
        return "UNKNOWN"
    return str(counts["view"])


CALM_PSI_BAR = 10.0
# Off-CPU wall time (elapsed minus fold CPU) a qualifying pair may hide before
# the published reason names it (plan 10.187). Evidence only: never a verdict.
WAIT_NOTE_BAR = 5.0
USER_TIME_GAP_BAR = 0.20
# Comparable-pair tape growth (plan 10.153): the role-view fold counts one
# decision per framed tape entry, so V/N/S move on every sample as the tape
# appends and the store flushes; exact equality can never pair two hourly
# samples. A pair is comparable when the earlier reading's tape did not grow
# by more than this fraction, V did not move by more than the V fraction, and
# N moved by at most DECISION_N_TOLERANCE -- a store rebuild (N 17 -> 10916
# on 2026-12-03) is a different workload, not growth, and stays excluded.
DECISION_GROWTH_BAR = 0.001
DECISION_V_BAR = 0.0005
DECISION_N_TOLERANCE = 2


def _decisions_comparable(first: dict, second: dict) -> bool:
    """Whether two readings verified near-identical tape state (plan 10.153).

    Both readings must carry finite V/N/S counts. Comparable means the tape
    grew by at most DECISION_GROWTH_BAR of the first reading's total, V moved
    by at most DECISION_V_BAR of that total, N moved by at most
    DECISION_N_TOLERANCE, and S did not shrink by more than that tolerance.
    Identical counts are comparable; a large N jump is a store rebuild and is
    not.
    """
    for decisions in (first, second):
        if not all(_finite_number(decisions.get(name)) for name in ("V", "N", "S")):
            return False
    total = first["V"] + first["N"] + first["S"]
    if total <= 0:
        return False
    grown = second["V"] + second["N"] + second["S"] - total
    if abs(grown) > DECISION_GROWTH_BAR * total:
        return False
    if abs(second["V"] - first["V"]) > DECISION_V_BAR * total:
        return False
    if abs(second["N"] - first["N"]) > DECISION_N_TOLERANCE:
        return False
    return second["S"] >= first["S"] - DECISION_N_TOLERANCE

def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _history_rows(home: Path) -> tuple[list[dict], str | None]:
    """Read retained measurement samples; malformed or missing input stays visible."""
    path = home / ARTIFACT_DIR / "rust-measurement-history.jsonl"
    try:
        lines = path.read_text().splitlines()
    except OSError as exc:
        return [], f"measurement history unavailable: {exc.strerror or exc}"
    rows = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            return rows, f"measurement history line {number} is malformed: {exc.msg}"
        if not isinstance(row, dict):
            return rows, f"measurement history line {number} is not an object"
        rows.append(row)
    return rows, None


def _finite_number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _calm(reading: dict) -> bool:
    for side in ("before", "after"):
        cpu = reading.get(f"cpu_pressure_some_avg10_{side}")
        io = reading.get(f"io_pressure_some_avg10_{side}")
        if not (_finite_number(cpu) and _finite_number(io)):
            return False
        if cpu >= CALM_PSI_BAR or io >= CALM_PSI_BAR:
            return False
    return True


def _role_reading(row: dict, role: str) -> dict | None:
    readings = row.get("readings")
    if not isinstance(readings, list):
        return None
    return next((r for r in readings
                 if isinstance(r, dict) and r.get("role") == role), None)


PAIR_CHILDREN = ("mishe-role-view", "mishe-records")


def _fold_child_of(row: dict) -> str | None:
    """The exe that ran this row's forced fold, or None when it is not in the row.

    The forced fold ran `mishe-records` until the role read moved into
    `mishe-role-view` (2026-12-09/10); the pair diagnostics must follow the
    child that actually ran the fold, or no pair can form under the shipped
    bytes. Only the forced reading counts: the live sub-reading still spawns
    `mishe-records` for a cache hit. A row whose forced readings name both
    children, or neither, has no fold child and never pairs.
    """
    readings = row.get("readings")
    if not isinstance(readings, list):
        return None
    found = {name for reading in readings if isinstance(reading, dict)
             for name in (reading.get("child_cpu_split_by_exe") or {})
             if name in PAIR_CHILDREN}
    return found.pop() if len(found) == 1 else None


def _fold_user(reading: dict, child: str) -> float | None:
    children = reading.get("child_cpu_split_by_exe")
    split = children.get(child) if isinstance(children, dict) else None
    user = split.get("user") if isinstance(split, dict) else None
    return user if _finite_number(user) and user > 0 else None


def warm_child_over(readings: list[dict], bar: float) -> list[str]:
    """Warm-row fold-child user CPU over the bar (plan 10.308).

    Only warm rows are judged: `record_decisions` must carry a finite `N` at
    or below `WARM_N_MAX`. Cold rows price the due cohort and stay under the
    slope rule. Missing decisions or child time produce no hit (UNKNOWN, not
    a fabricated zero).
    """
    out = []
    for reading in readings:
        decisions = reading.get("record_decisions")
        if not isinstance(decisions, dict):
            continue
        n = decisions.get("N")
        if not _finite_number(n) or n > WARM_N_MAX:
            continue
        for child in PAIR_CHILDREN:
            user = _fold_user(reading, child)
            if user is not None and user > bar:
                out.append(f"{reading.get('role')} warm fold child {child} user "
                           f"{user} CPU-s > {bar:g} (N={n:g})")
    return out


def _wait_of(reading: dict) -> float | None:

    """Off-CPU wall time of one reading: elapsed minus the fold CPU it charged.

    The fold verdict is CPU-s, so a sample can pass it while its wall clock
    stalled (plan 10.187). Negative or missing inputs stay None, never a
    fabricated zero.
    """
    elapsed = reading.get("elapsed_s")
    fold = reading.get("fold_cpu_s")
    if not (_finite_number(elapsed) and _finite_number(fold)):
        return None
    wait = elapsed - fold
    return wait if wait >= 0 else None


def _records_user(reading: dict) -> float | None:
    """Kept for callers that ask for the records child by name."""
    return _fold_user(reading, "mishe-records")


def _pin_of(row: dict) -> str | None:
    release = row.get("release")
    pin = release.get("commit") if isinstance(release, dict) else None
    return pin if isinstance(pin, str) and pin else None


def _digest_of(row: dict, name: str) -> str | None:
    """The sha256 of the installed `name` bytes the sample measured."""
    binaries = row.get("binaries")
    digests = binaries.get("digests") if isinstance(binaries, dict) else None
    digest = digests.get(name) if isinstance(digests, dict) else None
    return digest if isinstance(digest, str) and digest else None


def _records_digest_of(row: dict) -> str | None:
    return _digest_of(row, "mishe-records")


def _fold_child_digest_of(row: dict) -> str | None:
    """`child:digest` of the fold child that ran, the digest-pair group key."""
    child = _fold_child_of(row)
    if child is None:
        return None
    digest = _digest_of(row, child)
    return f"{child}:{digest}" if digest else None


def _calm_pair_gaps(rows: list[dict], key_of):
    """User-time gaps, off-CPU waits and the pressure the comparable pairs ran under.

    Returns (gaps, waits, max_psi, by_key), where waits is the off-CPU wall
    time of each qualifying reading (plan 10.187: elapsed minus fold CPU, so a
    pair won on CPU-s during a stall says so), max_psi is the largest CPU and IO
    PSI seen across the before/after readings of the pairs that qualified, or
    None when no pair qualified, and by_key maps every group key seen in the
    rows to its own (gaps, max_psi, adjacent_considered, blocked). The pooled
    gap from masking another era's pairs (plan 10.156), and `blocked` counts
    why each adjacent role reading did not qualify (plan 10.157), so an
    `unknown`/0 group names its binding constraint instead of a bare reason.

    """
    ordered = sorted((row for row in rows
                      if isinstance(row, dict) and isinstance(row.get("measured_at"), str)),
                     key=lambda row: row["measured_at"])
    groups: dict[str, list[dict]] = {}
    for row in ordered:
        key = key_of(row)
        if key:
            groups.setdefault(key, []).append(row)

    gaps = []
    waits = []
    max_cpu = None
    max_io = None
    by_key: dict[str, dict] = {key: {"gaps": [], "waits": [], "max_cpu": None, "max_io": None,
                                    "adjacent_considered": 0, "blocked": {}}
                               for key in groups}
    for key, group in groups.items():
        entry = by_key[key]
        for first, second in zip(group, group[1:]):
            for role in ("senses", "genome"):
                entry["adjacent_considered"] += 1
                a, b = _role_reading(first, role), _role_reading(second, role)
                if not a or not b:
                    entry["blocked"]["missing_reading"] = entry["blocked"].get("missing_reading", 0) + 1
                    continue
                if not _calm(a) or not _calm(b):
                    entry["blocked"]["not_calm"] = entry["blocked"].get("not_calm", 0) + 1
                    continue
                first_decisions, second_decisions = (a.get("record_decisions"),
                                                     b.get("record_decisions"))
                if not isinstance(first_decisions, dict) or not isinstance(second_decisions, dict):
                    entry["blocked"]["no_decisions"] = entry["blocked"].get("no_decisions", 0) + 1
                    continue
                if not _decisions_comparable(first_decisions, second_decisions):
                    entry["blocked"]["incomparable"] = entry["blocked"].get("incomparable", 0) + 1
                    continue
                child_a, child_b = _fold_child_of(first), _fold_child_of(second)
                if child_a is None or child_a != child_b:
                    entry["blocked"]["child_mismatch"] = entry["blocked"].get("child_mismatch", 0) + 1
                    continue
                user_a, user_b = _fold_user(a, child_a), _fold_user(b, child_b)
                if user_a is None or user_b is None:
                    entry["blocked"]["missing_user_time"] = entry["blocked"].get("missing_user_time", 0) + 1
                    continue
                # Signed gap (plan 10.183): positive is a later-slower pair.
                # _pair_state opens the published verdict on the largest
                # slower gap; the absolute maximum stays published as
                # max_user_gap so existing readers see no field change.
                gap = (user_b - user_a) / max(user_a, user_b)
                gaps.append(gap)
                entry["gaps"].append(gap)
                for reading in (a, b):
                    wait = _wait_of(reading)
                    if wait is not None:
                        waits.append(wait)
                        entry["waits"].append(wait)
                    for side in ("before", "after"):
                        cpu = reading.get(f"cpu_pressure_some_avg10_{side}")
                        io = reading.get(f"io_pressure_some_avg10_{side}")
                        if _finite_number(cpu):
                            max_cpu = cpu if max_cpu is None else max(max_cpu, cpu)
                            entry["max_cpu"] = (cpu if entry["max_cpu"] is None
                                                else max(entry["max_cpu"], cpu))
                        if _finite_number(io):
                            max_io = io if max_io is None else max(max_io, io)
                            entry["max_io"] = (io if entry["max_io"] is None
                                               else max(entry["max_io"], io))
    max_psi = None
    if max_cpu is not None or max_io is not None:
        max_psi = {"cpu": max_cpu, "io": max_io}
    for entry in by_key.values():
        entry["max_psi"] = ({"cpu": entry.pop("max_cpu"), "io": entry.pop("max_io")}
                            if entry["max_cpu"] is not None or entry["max_io"] is not None
                            else None)
    return gaps, waits, max_psi, by_key


def _pair_state(gaps: list[float], waits: tuple[float, ...] = (), *, key_name: str,
                no_pair_reason: str,
                history_error: str | None, max_psi: dict | None) -> dict:
    if history_error:
        return {"state": "unknown", "reason": history_error,
                "user_gap_bar": USER_TIME_GAP_BAR, "pairs": 0,
                "max_user_gap": None, "max_psi": None}
    if not gaps:
        return {"state": "unknown", "reason": no_pair_reason,
                "user_gap_bar": USER_TIME_GAP_BAR, "pairs": 0,
                "max_user_gap": None, "max_psi": None}
    # Directional rule (plan 10.159/10.183): open only on a later-slower gap
    # (positive signed gap). A speedup of the same magnitude is published in
    # max_user_gap/median_user_gap (absolute, unchanged fields) but does not
    # open the verdict. slowest/faster maxima name both directions directly.
    slowest = max(gaps)
    fastest = -min(gaps)
    largest = max(abs(gap) for gap in gaps)
    opened = slowest > USER_TIME_GAP_BAR
    pressure = ("UNKNOWN" if max_psi is None else
                f"cpu/io psi {_fmt_pressure(max_psi['cpu'])}/"
                f"{_fmt_pressure(max_psi['io'])}")
    max_wait = max(waits) if waits else None
    median_wait = _median(waits) if waits else None
    # Deskew note (plan 10.187): the user-time gap is CPU time, a verdict a
    # pair can pass while its wall clock stalled off-CPU for tens of seconds
    # (retained: 30.2 s wait inside a calm-qualified pair). The wait travels
    # with the verdict; it never opens or closes it.
    wait_note = ("" if max_wait is None or max_wait <= WAIT_NOTE_BAR
                 else f"; max wait {max_wait:.1f}s off-CPU")
    return {"state": "open" if opened else "closed",
            "reason": (f"largest comparable fold-child user-time slower gap is {slowest:.1%}; "
                       f"largest faster gap is {fastest:.1%}; "
                       f"max pair {pressure}{wait_note}"),
            "max_user_gap": largest, "median_user_gap": _median([abs(gap) for gap in gaps]),
            "max_slower_user_gap": slowest, "max_faster_user_gap": fastest,
            "max_wait_s": max_wait, "median_wait_s": median_wait,
            "pairs": len(gaps), "max_psi": max_psi, "key": key_name}


def calm_pair_state(rows: list[dict], *, history_error: str | None = None) -> dict:
    """Open only on a calm, same-pin, comparable pair over the 20% bar.

    Comparable is `_decisions_comparable` (plan 10.153): near-identical tape
    state within the growth bar, not exact V/N/S equality, which a growing
    tape never repeats.
    """
    gaps, waits, max_psi, _by_key = _calm_pair_gaps(rows, _pin_of)
    state = _pair_state(
        gaps, waits, key_name="pin",
        no_pair_reason="no calm same-pin comparable pair in retained history",
        history_error=history_error, max_psi=max_psi)
    state.setdefault("key", "pin")
    return state


def digest_pair_state(rows: list[dict], *, history_error: str | None = None) -> dict:
    """The same comparison grouped by the installed fold child's sha256.

    Diagnostic only: it names the movement of the bytes that actually ran,
    across pins the release churn would otherwise hide. It does not replace the
    published same-pin verdict, because two samples under one digest may still
    differ in the caller that launched the child. The fold child is
    `mishe-role-view` since the role read moved into it and `mishe-records`
    in older rows; grouping by child:digest keeps the two eras apart, and
    `digests` keeps the bare digest list the earlier artifact published.

    The pooled headline unions every era, so an old era over the bar masks a
    new era under it forever (plan 10.156): `by_digest` carries each
    child:digest group's own verdict, pairs and largest gap, so the current
    bytes' pair is readable without waiting for the pooled history to age
    out. The pooled fields are unchanged. Each `by_digest` entry also carries
    `adjacent_considered`/`blocked` (plan 10.157): why the adjacent pairs
    that did not qualify were refused, in `_calm_pair_gaps` order, so an
    `unknown` entry names its binding constraint (calm starvation, an
    incomparable tape move, missing data) rather than a bare reason.
    """
    gaps, waits, max_psi, by_key = _calm_pair_gaps(rows, _fold_child_digest_of)
    state = _pair_state(
        gaps, waits, key_name="fold_child_digest",
        no_pair_reason=("no calm comparable pair under one installed "
                        "fold-child digest in retained history"),
        history_error=history_error, max_psi=max_psi)
    state.setdefault("key", "fold_child_digest")
    digests = sorted({digest for row in rows
                      if (digest := _fold_child_digest_of(row))})
    state["digests"] = [digest.split(":", 1)[-1][:8] for digest in digests]
    by_digest = {}
    for key in digests:
        entry = by_key.get(key, {"gaps": [], "waits": [], "max_psi": None,
                                "adjacent_considered": 0, "blocked": {}})
        verdict = _pair_state(
            entry["gaps"], entry["waits"], key_name="fold_child_digest",
            no_pair_reason=("no calm comparable pair under this fold-child "
                            "digest in retained history"),
            history_error=history_error, max_psi=entry["max_psi"])
        by_digest[key] = {
            "state": verdict["state"],
            "pairs": verdict["pairs"],
            "max_user_gap": verdict["max_user_gap"],
            "median_user_gap": verdict.get("median_user_gap"),
            "max_slower_user_gap": verdict.get("max_slower_user_gap"),
            "max_faster_user_gap": verdict.get("max_faster_user_gap"),
            "max_wait_s": verdict.get("max_wait_s"),
            "max_psi": verdict["max_psi"],
            "reason": verdict["reason"],
            "adjacent_considered": entry["adjacent_considered"],
            "blocked": entry["blocked"],
        }
    state["by_digest"] = by_digest
    return state


def _fmt_peak(reading) -> str:
    """The fold child's own peak KB, or UNKNOWN when it did not report one."""
    peaks = reading.get("child_peak_kb_by_exe") or {}
    values = [v for v in peaks.values() if isinstance(v, int) and v > 0]
    return str(max(values)) if values else "UNKNOWN"

def _fold_context(readings, guard) -> str:
    """The published quiet-host discriminators, with each PSI source labelled."""
    return "; ".join(
        f"{r['role']} fold {r['elapsed_s']:g}s "
        f"load1 {_fmt_pressure(guard.get('load1'))} "
        f"cpu psi {_fmt_pressure(r.get('cpu_pressure_some_avg10_before'))}->"
        f"{_fmt_pressure(r.get('cpu_pressure_some_avg10_after'))} "
        f"io psi {_fmt_pressure(r.get('io_pressure_some_avg10_before'))}->"
        f"{_fmt_pressure(r.get('io_pressure_some_avg10_after'))} "
        f"mem psi {_fmt_pressure(r.get('memory_pressure_some_avg10_before'))}->"
        f"{_fmt_pressure(r.get('memory_pressure_some_avg10_after'))} "
        f"V/N/S {_fmt_decisions(r.get('record_decisions'))} "
        f"view {_fmt_view(r.get('view_counts'))} "
        f"child_peak_kb {_fmt_peak(r)}"
        for r in readings)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--roles", default=",".join(DEFAULT_ROLES))
    parser.add_argument("--cpu-trigger", type=float, default=DEFAULT_CPU_TRIGGER_S)
    parser.add_argument("--rss-trigger-kb", type=int, default=DEFAULT_RSS_TRIGGER_KB)
    parser.add_argument("--warm-child-user-trigger", type=float,
                        default=DEFAULT_WARM_CHILD_USER_TRIGGER_S)
    parser.add_argument("--max-load", type=float, default=None,
                        help="absolute load1 bar, only when given; by default host load is "
                             "recorded but never judged (see host_guard)")
    parser.add_argument("--max-slice-cpu-full", type=float, default=DEFAULT_MAX_SLICE_CPU_FULL)
    parser.add_argument("--max-cpu-pressure", type=float, default=DEFAULT_MAX_CPU_PRESSURE)
    parser.add_argument("--max-mem-pressure", type=float, default=DEFAULT_MAX_MEMORY_PRESSURE)
    parser.add_argument("--max-io-pressure", type=float, default=DEFAULT_MAX_IO_PRESSURE)
    parser.add_argument("--min-free-kb", type=int, default=DEFAULT_MIN_FREE_KB)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    parser.add_argument("--quiet-wait-s", type=float, default=DEFAULT_QUIET_WAIT_S,
                        help="re-poll a busy host for up to this many seconds before skipping")
    parser.add_argument("--no-artifact", action="store_true")
    args = parser.parse_args(argv)

    home: Path = args.home
    requested_repo: Path = args.repo
    repo: Path = requested_repo.resolve()
    if not home.is_dir():
        print(f"rust-measurement: UNKNOWN site home missing: {home}", file=sys.stderr)
        return 3
    if not (repo / "src" / "mishe_tauftauf" / "feed.py").is_file():
        print(f"rust-measurement: UNKNOWN no feed.py under {repo}/src", file=sys.stderr)
        return 3

    def _guard():
        return host_guard(args.max_load, args.min_free_kb,
                          args.max_cpu_pressure, args.max_mem_pressure,
                          args.max_io_pressure, args.max_slice_cpu_full)

    skip, guard = _guard()
    waited = 0.0
    while skip and waited + DEFAULT_QUIET_POLL_S <= args.quiet_wait_s:
        time.sleep(DEFAULT_QUIET_POLL_S)
        waited += DEFAULT_QUIET_POLL_S
        skip, guard = _guard()
    guard["quiet_wait_s"] = waited
    if skip:
        if not args.no_artifact:
            append_history(home, {
                "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "verdict": "skipped",
                "skip": skip,
                "guard": guard,
            })
        print(f"rust-measurement: UNKNOWN skipped, host busy: {skip}; re-run when quiet",
              file=sys.stderr)
        return 3

    roles = [r.strip() for r in args.roles.split(",") if r.strip()]
    release, release_error = release_identity(repo)
    provenance = binary_provenance(home, repo)
    readings = []
    try:
        for role in roles:
            tape_before = _tape_stat(home)
            # A forced fold can replace the role cache the ordinary read measures.
            live = fold_role(repo, home, role, args.timeout, "live")
            reading = fold_role(repo, home, role, args.timeout)
            tape_after = _tape_stat(home)
            reading["tape"] = {"before": tape_before, "after": tape_after}
            reading["live"] = live
            readings.append(reading)
    except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        print(f"rust-measurement: UNKNOWN fold failed: {exc}", file=sys.stderr)
        return 3

    release_after, after_error = release_identity(repo)
    binaries_after = binary_provenance(home, repo)
    release_errors = list(dict.fromkeys(filter(None, (release_error, after_error))))
    if requested_repo.resolve() != repo or release != release_after:
        release_errors.append("release changed during sampling")
    if provenance != binaries_after:
        release_errors.append("installed binary provenance changed during sampling")
    expected_feed = str((repo / "src/mishe_tauftauf/feed.py").resolve())
    if any(r.get("feed_path") != expected_feed or r["live"].get("feed_path") != expected_feed
           for r in readings):
        release_errors.append("fold imported feed from outside the release")
    release_error = "; ".join(release_errors) or None

    over = []
    disagree = []
    raced = []
    for r in readings:
        live = r["live"]
        if r["cpu_s"] > args.cpu_trigger:
            over.append(f"{r['role']} reader cpu {r['cpu_s']} CPU-s > {args.cpu_trigger:g}")
        if live["cpu_s"] > args.cpu_trigger:
            over.append(f"{r['role']} live reader cpu {live['cpu_s']} CPU-s > {args.cpu_trigger:g}")
        if r["maxrss_kb"] > args.rss_trigger_kb:
            over.append(f"{r['role']} rss {r['maxrss_kb'] // 1024} MB > "
                        f"{args.rss_trigger_kb // 1024} MB")
        if live["maxrss_kb"] > args.rss_trigger_kb:
            over.append(f"{r['role']} live rss {live['maxrss_kb'] // 1024} MB > "
                        f"{args.rss_trigger_kb // 1024} MB")
        over.extend(warm_child_over([r], args.warm_child_user_trigger))
        if live["view_digest"] != r["view_digest"] or live["entries"] != r["entries"]:
            moved = r["tape"]["before"] != r["tape"]["after"]
            # A tape that moved between the two folds is a sampling race: the
            # views were built from different bytes, so no verdict is possible.
            # Only a mismatch on a still tape is a cache fault (RED).
            (raced if moved else disagree).append(
                f"{r['role']}: cached view {live['view_digest']} "
                f"({live['entries']} entries) != rebuilt {r['view_digest']} "
                f"({r['entries']} entries); tape moved during the pair: {moved}")
    summary = "; ".join(f"{r['role']} reader {r['cpu_s']} + children "
                        f"{r['children_cpu_s']} = {r['fold_cpu_s']} CPU-s "
                        f"{r['maxrss_kb'] // 1024} MB {r['entries']} entries, live "
                        f"{r['live']['fold_cpu_s']} CPU-s view "
                        f"{'equal' if r['live']['view_digest'] == r['view_digest'] else 'DIFFERS'}"
                        f", cache {_cache_state(r['live']['role_cache_miss'])}"
                        for r in readings)
    by_exe = "; ".join(
        f"{r['role']}: " + ", ".join(
            f"{name} {secs:g}"
            + (f" ({split[name]['user']:g}u/{split[name]['system']:g}s)"
               if name in split else "")
            for name, secs in r["child_cpu_by_exe"].items())
        for r, split in ((r, r.get("child_cpu_split_by_exe") or {}) for r in readings)
        if r.get("child_cpu_by_exe"))
    if by_exe:
        summary += f" [child cpu: {by_exe}]"
    summary += f" [context: {_fold_context(readings, guard)}]"
    drift = provenance["drift"]
    broken = provenance["broken"]
    dirty = provenance["dirty"]
    unknown = "; ".join(filter(None, (provenance["unknown"], release_error))) or None
    binaries = (f"{provenance['checked']} checked"
                + (f", {len(drift)} drift" if drift else "")
                + (f", {len(broken)} broken" if broken else "")
                + (f", {len(dirty)} dirty" if dirty else "")
                + (f", unknown: {unknown}" if unknown else ""))

    if not args.no_artifact:
        measured_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        history_rows, history_error = _history_rows(home)
        current_row = {
            "measured_at": measured_at,
            "release": release,
            "readings": readings,
            "binaries": provenance,
        }
        pair_state = calm_pair_state(history_rows + [current_row],
                                     history_error=history_error)
        digest_state = digest_pair_state(history_rows + [current_row],
                                         history_error=history_error)
        current_digest = _fold_child_digest_of(current_row)
        current_note = ""
        if current_digest and current_digest in digest_state.get("by_digest", {}):
            entry = digest_state["by_digest"][current_digest]
            gap = entry["max_user_gap"]
            gap_text = "-" if gap is None else f"{gap:.1%}"
            current_note = (f", current {current_digest} {entry['state']}/"
                            f"{entry['pairs']} pairs max {gap_text}")
        summary += (f" [records calm pair {pair_state['state']}: {pair_state['reason']}]"
                    f" [records digest pair {digest_state['state']}: "
                    f"{digest_state['reason']}, {digest_state['pairs']} pairs{current_note}]")
        out = home / ARTIFACT_DIR / "rust-measurement-latest.json"
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps({
                "measured_at": measured_at,
                "readings": readings,
                "release": release,
                "provenance_error": release_error,
                "triggers": {"cpu_s": args.cpu_trigger, "rss_kb": args.rss_trigger_kb,
                             "warm_child_user_s": args.warm_child_user_trigger},
                "guard": guard,
                "over": over,
                "disagree": disagree,
                "binaries": provenance,
                "calm_pair": pair_state,
                "digest_pair": digest_state,
            }, indent=1) + "\n")
        except OSError as exc:
            print(f"rust-measurement: artifact not written: {exc.strerror or exc}", file=sys.stderr)
        append_history(home, {
            "measured_at": measured_at,
            "verdict": "red" if over or disagree or drift or broken or dirty else
                       ("unknown" if unknown or raced else "green"),
            "release": release,
            "provenance_error": release_error,
            "readings": readings,
            "guard": guard,
            "over": over,
            "disagree": disagree,
            "raced": raced,
            "binaries": provenance,
            "calm_pair": pair_state,
            "digest_pair": digest_state,
        })

    if disagree:
        print("rust-measurement: RED the cached role view a wake receives is not the "
              f"view the canonical tape rebuilds: {'; '.join(disagree)}", file=sys.stderr)
        return 2
    if dirty:
        print("rust-measurement: RED installed Rust bytes were built from uncommitted "
              f"source: {'; '.join(dirty)}", file=sys.stderr)
        return 2
    if drift or broken:
        print("rust-measurement: RED installed Rust bytes do not match the release source: "
              f"{'; '.join(broken + drift)}", file=sys.stderr)
        return 2
    if over:
        print(f"rust-measurement: RED trigger hit, slice may reopen: {'; '.join(over)} [{summary}]",
              file=sys.stderr)
        return 2
    if raced:
        print("rust-measurement: UNKNOWN the tape moved during the cached/rebuilt pair, "
              f"so the views cannot be compared; re-run on a quiet tape: {'; '.join(raced)}",
              file=sys.stderr)
        return 3
    if unknown:
        print("rust-measurement: UNKNOWN provenance unverified, the CPU reading "
              f"cannot be trusted as GREEN: {unknown} [{summary}]", file=sys.stderr)
        return 3
    print(f"rust-measurement: GREEN under triggers, slice stays closed: {summary} "
          f"[binaries {binaries}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

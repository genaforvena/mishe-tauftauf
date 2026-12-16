"""Standalone Linux/systemd boundary adapter, installed root-owned outside plants.

No plant imports, feed reads, shared locks, provider calls or chat dependencies.
The kernel limits memory/CPU/tasks; this sentinel latches unsafe operation off.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import hashlib
import math
import os
from pathlib import Path
import re
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import time

GIB = 1024 ** 3
STATE = Path("/var/lib/mishe-containment")
RUN = Path("/run/mishe-containment")
CONFIG = Path("/etc/mishe-containment.json")
MAX_AGE = 20
STABLE_SECONDS = 120
#: After a reboot the user manager may not exist yet when the external
#: check first runs (OnBootSec=10). Status written before this boot is not
#: evidence the sentinel is wedged now, so the check waits out this grace
#: instead of tripping on a sentinel that has not had a chance to write.
BOOT_GRACE_SECONDS = 180


def boot_uptime_seconds():
    """Seconds since boot from /proc/uptime; past the grace when unreadable."""
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return BOOT_GRACE_SECONDS + 1
#: How long the protected session must read as missing before the plant is
#: stopped.  The observation reads tmux and then /proc for each pane's pid, so
#: a process that exits between those reads makes one sample unusable while
#: the session is in fact live.  A single such sample must not latch the whole
#: plant off; a session that stays missing does.
LIFE_MISSING_SECONDS = 20
#: A failed ssh or host-io probe sample is a suspicion, revisable on the next
#: sample (Chandra and Toueg 1996, s1 p.226-227).  It stops the plant only when
#: it persists this long.  Same value as the life-support window, named apart
#: so it can be tuned from measurement without touching the other.
PROBE_SUSPECT_SECONDS = LIFE_MISSING_SECONDS
PLANTS_SLICE = "mishe-plants.slice"
#: Trailing window for the plants-slice throttle observation (warning only).
CPU_WINDOW_SECONDS = 60
#: Throttled share of scheduler periods that raises a warning.  An observation
#: threshold for routing, not a quota: it never trips the guard or lowers the
#: plant's cpu.max.
CPU_THROTTLE_WARNING = .5

#: The commands a protected session's mind pane may be running.  A shell
#: placeholder is not a mind: it renders nothing and answers nothing, so a
#: pane running one is not a live mind.
#:
#: The native internal loop runs under the site's python names, so those
#: count as a mind as well.  The plant's own readiness gate recognises the
#: same set (native_gate.ENGINE_NAMES and ENGINE_PREFIXES); a mind that the
#: gate would accept must not read as absent here.
#: ``claude`` is the Claude Code engine that the site's current mind launchers
#: run (``claude --model ...`` under the claude-gate settings).  Without it a
#: contained, working claude mind read as absent and held clearance closed.
LIFE_SUPPORT_ENGINES = frozenset({"omp", "codex", "opencode", "claude", "qwen"})
LIFE_SUPPORT_PYTHON_NAMES = ("python", "python3")
LIFE_SUPPORT_PYTHON_PREFIXES = ("python3.",)


@contextmanager
def transition(state, timeout=None):
    """Serialize root trip/rearm transitions, including their observations."""
    with (state / "transition.lock").open("a") as stream:
        if timeout is None:
            fcntl.flock(stream, fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("containment transition lock unavailable")
                    time.sleep(.01)
        yield


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".new")
    with temp.open("w") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temp, 0o644)
    os.replace(temp, path)


def read(path):
    return json.loads(Path(path).read_text())


def valid_config(config, args):
    try:
        if (not isinstance(config, dict) or type(config["uid"]) is not int or config["uid"] < 1
                or not isinstance(config["user"], str) or not config["user"]
                or not isinstance(config["cgroup"], str) or not Path(config["cgroup"]).is_absolute()
                or not isinstance(config["units"], list) or not isinstance(config["limits"], dict)
                or not config["limits"]):
            return False
        if args.cgroup and (config["cgroup"], config["user"], config["uid"]) != (args.cgroup, args.user, args.uid):
            return False
        if any(not isinstance(unit, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@:-]*\.(service|timer)", unit)
               for unit in config["units"]):
            return False
        if "stop_cgroups" in config and (not isinstance(config["stop_cgroups"], list)
                or not config["stop_cgroups"] or any(not isinstance(path, str) for path in config["stop_cgroups"])):
            return False
        life = config.get("life_support")
        if getattr(args, "require_life_support", False) and life is None:
            return False
        if life is not None and (not isinstance(life, dict)
                or not all(isinstance(life.get(key), str) for key in ("cgroup", "socket", "session", "home"))
                or not isinstance(life.get("units"), list)
                or not life["units"] or any(not isinstance(unit, str) for unit in life["units"])
                or any(unit in config["units"] for unit in life["units"])
                or not isinstance(config.get("stop_cgroups"), list)):
            return False
        if life is not None and (set(config["stop_cgroups"]) != {
                config["cgroup"] + "/mishe-plants.slice", config["cgroup"] + "/mishe-repair.slice"}
                or life["cgroup"] != config["cgroup"] + "/mishe-lifeline.slice"
                or not isinstance(life.get("roles"), list)
                or not life["roles"] or any(not isinstance(role, str) for role in life["roles"])
                or not isinstance(config.get("resume_units"), list)
                or any(not isinstance(unit, str) for unit in config["resume_units"])):
            return False
        return all(isinstance(path, str) and isinstance(limits, dict) and limits
                   and all(isinstance(name, str) and type(value) in (str, int) for name, value in limits.items())
                   for path, limits in config["limits"].items())
    except (KeyError, TypeError, ValueError):
        return False


def sentinel_healthy(state=None, run=None, *, now=None):
    state = STATE if state is None else state
    run = RUN if run is None else run
    now = time.time() if now is None else now
    try:
        row = read(run / "status.json")
        return (not (state / "tripped").exists() and not (state / "emergency").exists()
                and row["state"] == "READY"
                and 0 <= now - row["at"] <= MAX_AGE)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def admitted(state=None, run=None, *, now=None, unit=None):
    """While restoring, only the unit the restoration is starting is admitted."""
    state = STATE if state is None else state
    now = time.time() if now is None else now
    if not sentinel_healthy(state, run, now=now):
        return False
    if not (state / "restoring").exists():
        return True
    try:
        row = read(state / "restoring")
        return unit is not None and row["next_unit"] == unit and 0 <= now - row["at"] <= 20
    except (OSError, ValueError, KeyError, TypeError):
        return False


def latch(state, why, observation, life_support=None):
    """O_EXCL preserves the original failure, including across sentinel restarts.

    ``life_support`` carries the protected-session observation at trip time so
    a later reader can classify a life-missing trip as a true loss or a probe
    race; the resource ``observation`` alone cannot show that.
    """
    path = state / "tripped"
    try:
        with path.open("x") as stream:
            json.dump(dict(at=time.time(), reason=why, observation=observation, life_support=life_support), stream)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        pass


def emergency(config, why):
    """Independent sticky marker: ordinary rearm can never remove this latch."""
    receipts = stop(config)
    try:
        with (STATE / "emergency").open("x") as stream:
            json.dump(dict(at=time.time(), reason=why), stream)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        pass
    except OSError as exc:
        print("EMERGENCY latch persistence failed: " + str(exc), file=sys.stderr, flush=True)
    return receipts


def pressure(name):
    rows = Path("/proc/pressure", name).read_text().splitlines()
    row = next(row for row in rows if row.startswith("full "))
    return float(dict(part.split("=", 1) for part in row.split()[1:])["avg10"])


def bounded_command(command, *, timeout=1, receipt=None):
    """Bound fork/exec and all output drain; a timed-out probe owns its group."""
    receipt = {} if receipt is None else receipt
    started = time.monotonic()
    receipt.update(timeout_seconds=timeout, timed_out=False)
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as exc:
        receipt.update(error=str(exc), seconds=time.monotonic() - started)
        return None
    try:
        output, error = proc.communicate(timeout=timeout)
        receipt.update(code=proc.returncode, stderr=error[-2048:].decode("utf-8", "replace"),
                       seconds=time.monotonic() - started)
        return proc.returncode, output
    except subprocess.TimeoutExpired as exc:
        receipt["timed_out"] = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=.2)
        except subprocess.TimeoutExpired:
            proc.stdout.close()
            proc.stderr.close()
        receipt.update(seconds=time.monotonic() - started,
                       stderr=(exc.stderr or b"")[-2048:].decode("utf-8", "replace"))
        return None


def filesystem_probe(directory="/var/tmp"):
    payload = b"mishe host filesystem probe\n"
    started = time.monotonic()
    # Markers name the stall phase on an empty-stderr trip: start precedes all work,
    # opened follows TemporaryFile (the /var/tmp metadata open), then the I/O phases.
    print(f"phase=start mono={started:.6f} elapsed=0.000000", file=sys.stderr, flush=True)
    try:
        with tempfile.TemporaryFile(dir=directory) as stream:
            now = time.monotonic()
            print(f"phase=opened mono={now:.6f} elapsed={now - started:.6f}", file=sys.stderr, flush=True)
            print("phase=write", file=sys.stderr, flush=True)
            stream.write(payload)
            print("phase=flush", file=sys.stderr, flush=True)
            stream.flush()
            print("phase=fsync", file=sys.stderr, flush=True)
            os.fsync(stream.fileno())
            print("phase=seek", file=sys.stderr, flush=True)
            stream.seek(0)
            print("phase=read", file=sys.stderr, flush=True)
            ok = stream.read() == payload
            print(f"phase=done ok={ok}", file=sys.stderr, flush=True)
            return ok
    except OSError as exc:
        print("UNKNOWN host filesystem probe: " + str(exc), file=sys.stderr, flush=True)
        return False


def io_snapshot(proc_root="/proc", sys_block="/sys/block", max_pids=4000):
    """Read-only writer census for an io-timeout receipt: per-pid byte counters,
    per-disk completions and kernel writeback totals. Never writes or signals.
    Roots are injectable so tests can use a fake /proc tree."""
    procs, unreadable = {}, 0
    root = Path(proc_root)
    try:
        pids = sorted(p.name for p in root.iterdir() if p.name.isdigit())[:max_pids]
    except OSError:
        pids = []
    for pid in pids:
        try:
            fields = dict(line.split(":", 1) for line in (root / pid / "io").read_text().splitlines())
            stat = (root / pid / "stat").read_text()
            tail = stat[stat.rindex(")") + 2:].split()
            procs[pid] = dict(comm=stat[stat.index("(") + 1:stat.rindex(")")], state=tail[0],
                              wchar=int(fields["wchar"].strip()),
                              write_bytes=int(fields["write_bytes"].strip()),
                              cpu=int(tail[11]) + int(tail[12]))
        except (OSError, KeyError, ValueError, IndexError):
            unreadable += 1
    disks = {}
    try:
        for line in (root / "diskstats").read_text().splitlines():
            f = line.split()
            name = f[2]
            if name.startswith("loop") or not Path(sys_block, name).exists():
                continue
            disks[name] = dict(writes=int(f[7]), write_ms=int(f[10]), in_flight=int(f[11]),
                               io_ms=int(f[12]))
    except (OSError, IndexError, ValueError):
        pass
    memory = {}
    try:
        for line in (root / "meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("Dirty", "Writeback"):
                memory[key] = int(rest.split()[0]) * 1024
    except (OSError, IndexError, ValueError):
        pass
    return dict(pids=procs, unreadable_pids=unreadable, disks=disks, memory=memory)


def io_deltas(first, second, window_seconds, *, top=10):
    """Pure comparison of two io_snapshot results taken window_seconds apart."""
    deltas = []
    for pid, b in second["pids"].items():
        a = first["pids"].get(pid)
        if a is None or a["comm"] != b["comm"]:
            continue  # a recycled pid is not the same writer
        deltas.append(dict(pid=int(pid), comm=b["comm"], state=b["state"],
                           write_bytes_delta=b["write_bytes"] - a["write_bytes"],
                           wchar_delta=b["wchar"] - a["wchar"],
                           cpu_ticks_delta=b["cpu"] - a["cpu"]))
    devices = {}
    for name, b in second["disks"].items():
        a = first["disks"].get(name)
        if a is None:
            continue
        writes = b["writes"] - a["writes"]
        # A zero-length window has no busy fraction; report it as unknown (None), never divide.
        busy = round((b["io_ms"] - a["io_ms"]) / (window_seconds * 1000), 3) if window_seconds > 0 else None
        devices[name] = dict(writes_completed=writes,
                             busy_fraction=busy,
                             in_flight_end=b["in_flight"])
    return dict(window_seconds=window_seconds,
                top_storage_writers=sorted(deltas, key=lambda d: d["write_bytes_delta"], reverse=True)[:top],
                top_syscall_writers=sorted(deltas, key=lambda d: d["wchar_delta"], reverse=True)[:top],
                d_state=[dict(pid=d["pid"], comm=d["comm"]) for d in deltas if d["state"] == "D"],
                devices=devices, memory_end=second["memory"],
                unreadable_pids=max(first["unreadable_pids"], second["unreadable_pids"]))


def functional_probes(config):
    # Key exchange reaches beyond the banner. The separate user process checks
    # fork/exec, root-filesystem writes/fsync/read and user identity separately.
    receipts = dict(kex={}, io={})
    kex = bounded_command(["/usr/bin/ssh-keyscan", "-T", "4", "-t", "ed25519", "127.0.0.1"], timeout=5, receipt=receipts["kex"])
    io = bounded_command(["/usr/sbin/runuser", "-u", config["user"], "--", "/usr/bin/python3",
                          str(Path(__file__).resolve()), "io-probe"], timeout=5, receipt=receipts["io"])
    return bool(kex and kex[0] == 0 and b" ssh-ed25519 " in kex[1]), bool(io and io[0] == 0), receipts


def record_pressure(state, row, warning):
    atomic(state / ("pressure-" + str(time.time_ns()) + ".json"),
           dict(at=time.time(), warning=warning, observation=row, resolver="host-sentinel",
                next_probe_seconds=2,
                action="repeat production SSH key exchange and user fork/exec/fsync/read; stop on any failure",
                disposition="bounded functional probes recorded; pressure cause remains open"))


def life_support_key(life):
    """The state-change identity of a life-support observation; None when absent."""
    if not life:
        return None
    panes = life.get("panes") or {}
    return (life.get("state"),
            tuple(sorted((name, pane.get("pid"), pane.get("live"), pane.get("engine"))
                         for name, pane in panes.items() if isinstance(pane, dict))))


def record_life_support(state, life):
    """Durable record written only when the protected session's observed state changes."""
    atomic(state / ("life-support-" + str(time.time_ns()) + ".json"),
           dict(at=time.time(), life_support=life, resolver="host-sentinel",
                disposition="life-support observation recorded on state change; trip classification reads this record"))


def cpu_stat(config):
    """Cumulative (nr_periods, nr_throttled) of the plants slice; None when unreadable."""
    try:
        fields = dict(line.split() for line in
                      (Path(config["cgroup"]) / PLANTS_SLICE / "cpu.stat").read_text().splitlines())
        return int(fields["nr_periods"]), int(fields["nr_throttled"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cpu_throttle(samples, now, window=CPU_WINDOW_SECONDS):
    """Throttled share of scheduler periods over the trailing window.

    samples are (monotonic, nr_periods, nr_throttled) oldest first.  None when
    there is no usable span, no elapsed period, or a counter went backwards.
    Observation only: this never trips the guard or changes a ceiling.
    """
    if len(samples) < 2:
        return None
    base = next((sample for sample in samples if now - sample[0] <= window), samples[0])
    start, end = base, samples[-1]
    periods, throttled = end[1] - start[1], end[2] - start[2]
    if end[0] - start[0] <= 0 or periods <= 0 or throttled < 0:
        return None
    return dict(seconds=round(end[0] - start[0], 1), periods=periods, throttled=throttled,
                ratio=round(throttled / periods, 4))


def record_cpu_throttle(state, throttle, warning):
    atomic(state / ("cpu-throttle-" + str(time.time_ns()) + ".json"),
           dict(at=time.time(), warning=warning, throttle=throttle, resolver="genome",
                next_probe_seconds=2,
                action="measure plants-slice load; the guard neither trips on throttling alone nor raises cpu.max",
                disposition="warning only; throttling cause remains open"))


def io_max_rows(text):
    """Read an io.max file into {device: {setting: value}}.

    The io controller renders one line per device it tracks, so a limit that
    names one device is still in force when another device line exists.
    """
    rows = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        settings = {}
        for item in parts[1:]:
            key, _, value = item.partition("=")
            settings[key] = value
        rows[parts[0]] = settings
    return rows


def io_limit(value):
    """A numeric limit, or infinity for the loosest value the interface allows."""
    if value is None:
        return None
    if value == "max":
        return math.inf
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def io_max_ok(policy_text, live_text):
    """Whether the live io.max still enforces the policy's ceiling.

    The policy names the devices it constrains; the live file may name more,
    because the kernel and systemd track several devices for one slice.  A
    live device is accepted only while its ceiling is no looser than the
    policy's, so an extra device line never hides a weakened limit and never
    trips on an identical one.
    """
    policy = io_max_rows(policy_text)
    live = io_max_rows(live_text)
    if not policy:
        return False
    ceiling = {}
    for settings in policy.values():
        for key, value in settings.items():
            limit = io_limit(value)
            if limit is None:
                return False
            ceiling[key] = min(ceiling.get(key, math.inf), limit)
    for device, settings in policy.items():
        if device not in live:
            return False
        for key, value in settings.items():
            observed = io_limit(live[device].get(key))
            if observed is None or observed > io_limit(value):
                return False
    for device, settings in live.items():
        if device in policy:
            continue
        for key in ceiling:
            observed = io_limit(settings.get(key))
            if observed is None or observed > ceiling[key]:
                return False
    return True


def limits_match(path, limits):
    """Whether every named limit of one cgroup still reads as the policy."""
    for name, value in limits.items():
        live = (Path(path) / name).read_text().strip()
        if name == "io.max":
            if not io_max_ok(str(value), live):
                return False
        elif live != str(value):
            return False
    return True


def observe(config, *, functional=True):
    try:
        base = Path(config["cgroup"])
        events = dict(line.split() for line in (base / "memory.events").read_text().splitlines())
        meminfo = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        limits_ok = all(limits_match(path, limits)
                        for path, limits in config["limits"].items())
        row = dict(oom_kill=int(events["oom_kill"]),
                   memory=int((base / "memory.current").read_text()),
                   maximum=int((base / "memory.max").read_text()),
                   tasks=int((base / "pids.current").read_text()),
                   task_max=int((base / "pids.max").read_text()),
                   available=int(meminfo["MemAvailable"].split()[0]) * 1024,
                   disk_free=shutil.disk_usage("/").free,
                   memory_pressure=pressure("memory"), io_pressure=pressure("io"),
                   limits_ok=limits_ok)
        if functional:
            row["ssh_available"], row["host_io_available"], row["probes"] = functional_probes(config)
        if (row["maximum"] <= 0 or row["task_max"] <= 0
                or any(not math.isfinite(row[key]) or not 0 <= row[key] <= 100
                       for key in ("memory_pressure", "io_pressure"))):
            return None
        return row
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def prepare(config):
    """The already-running user manager may not enable newly delegated I/O.

    The io controller accepts one device per write.  Writing several device
    lines in a single call fails with EINVAL, and the resulting restart loop
    took the sentinel down, so each device line is written on its own.
    """
    base = Path(config["cgroup"])
    (base.parent / "cgroup.subtree_control").write_text("+io")
    policy = config["limits"][str(base)]["io.max"]
    for line in policy.splitlines():
        line = line.strip()
        if line:
            (base / "io.max").write_text(line + "\n")


def reason(row, previous, pressured_since, now):
    if row is None:
        return "resource observation unavailable", None
    if not row["limits_ok"]:
        return "resource limits changed", None
    if row["oom_kill"] > (previous or row)["oom_kill"]:
        return "cgroup OOM", None
    if row["disk_free"] < 10 * GIB:
        return "root disk reserve low", None
    # Global PSI includes tasks deliberately throttled by our cgroup limits.
    # Preserve those observations; use actual host headroom/listener failure
    # to distinguish them from a threatened host. Never relax kernel ceilings.
    pressured = (row["available"] < 4 * GIB or row["memory"] >= row["maximum"] * .95
                 or row["tasks"] >= row["task_max"] * .95)
    since = (now if pressured_since is None else pressured_since) if pressured else None
    if since is not None and now - since >= 10:
        return "sustained resource pressure", since
    return None, since


def probe_suspicion(row, state, now):
    """Return (stop reason or None, state) for ssh and host-io probes.

    state is (missing_since, ok_since). A failed sample starts or continues a
    missing interval; it is a stop reason once the interval reaches
    PROBE_SUSPECT_SECONDS. A success does not end the interval: only a
    continuous success run of PROBE_SUSPECT_SECONDS clears it. So a probe that
    fails on alternating samples accumulates toward a stop instead of resetting.
    """
    missing_since, ok_since = state
    if row is None or not row["limits_ok"]:
        return None, (None, None)
    if row.get("ssh_available") is not True:
        failed, why = True, "SSH listener unavailable"
    elif row.get("host_io_available") is not True:
        failed, why = True, "host filesystem probe unavailable"
    else:
        failed, why = False, None
    if failed:
        if missing_since is None:
            missing_since = now
        stop = why if now - missing_since >= PROBE_SUSPECT_SECONDS else None
        return stop, (missing_since, None)
    if missing_since is None:
        return None, (None, None)
    if ok_since is None:
        ok_since = now
    if now - ok_since >= PROBE_SUSPECT_SECONDS:
        return None, (None, None)
    return None, (missing_since, ok_since)


def clear_to_rearm(row):
    return bool(row and row["limits_ok"] and row.get("ssh_available") is True
                and row.get("host_io_available") is True
                and row["memory"] < row["maximum"] * .7
                and row["tasks"] < row["task_max"] * .7 and row["available"] >= 6 * GIB
                and row["disk_free"] >= 12 * GIB and row["memory_pressure"] < 1
                and row["io_pressure"] < 10)


def user_command(config, *args):
    return subprocess.run(["/usr/sbin/runuser", "-u", config["user"], "--", "/usr/bin/env",
                           "XDG_RUNTIME_DIR=/run/user/" + str(config["uid"]),
                           "/usr/bin/systemctl", "--user", *args],
                          capture_output=True, text=True, timeout=1.5)


def stop(config):
    """Timers are stopped too; cgroup.kill catches orphaned transient scopes."""
    receipts = []
    # The kernel stop is independent of user-manager and inventory failures.
    paths = config.get("stop_cgroups", [config.get("cgroup")])
    if not isinstance(paths, list) or not paths or any(not isinstance(path, str) for path in paths):
        base = str(config.get("cgroup", ""))
        paths = [base + "/mishe-plants.slice", base + "/mishe-repair.slice"]
    for target in paths:
        try:
            path = Path(target) / "cgroup.kill"
            if path.exists():
                path.write_text("1")
            receipts.append(dict(kill="requested"))
        except (OSError, KeyError, TypeError) as exc:
            receipts.append(dict(kill_error=str(exc)))
    try:
        units = config.get("units", [])
        if not isinstance(units, list):
            raise ValueError("malformed stop inventory")
        args = ("stop", "--no-block", *units)
        try:
            result = user_command(config, *args)
            receipts.append(dict(code=result.returncode, stderr=result.stderr[-2000:]))
        except (OSError, subprocess.TimeoutExpired, KeyError, TypeError) as exc:
            receipts.append(dict(error=str(exc)))
    except (ValueError, TypeError) as exc:
        receipts.append(dict(error=str(exc)))
    return receipts


def lifeline_safe(config):
    try:
        path = Path(config["life_support"]["cgroup"])
        limits = config["limits"][str(path)]
        if not all((path / name).read_text().strip() == str(value) for name, value in limits.items()):
            return False
        memory, tasks = [int((path / name).read_text()) for name in ("memory.max", "pids.max")]
        quota, period = [int(value) for value in (path / "cpu.max").read_text().split()]
        return 0 < memory <= 3 * GIB and 0 < tasks <= 256 and 0 < quota <= period
    except (OSError, KeyError, TypeError, ValueError):
        return False


def _is_mind_engine(command):
    """Whether a pane's foreground command is a mind.

    The site runs two kinds of mind: an external engine under its own name,
    and the native internal loop under the site's python names.  A shell
    placeholder is neither.
    """
    if command in LIFE_SUPPORT_ENGINES:
        return True
    return command in LIFE_SUPPORT_PYTHON_NAMES or command.startswith(LIFE_SUPPORT_PYTHON_PREFIXES)


def life_observation(config):
    life = config["life_support"]
    result = bounded_command(["/usr/sbin/runuser", "-u", config["user"], "--", "/usr/bin/tmux", "-S", life["socket"], "list-panes", "-s", "-t", life["session"],
                              "-F", "#{window_name}\t#{pane_index}\t#{pane_dead}\t#{pane_pid}\t#{@mishe-tauftauf-home}\t#{pane_current_command}"], timeout=2)
    if not result or result[0] != 0:
        return dict(state="UNKNOWN", reason="protected session observation unavailable")
    found = {}
    try:
        for raw in result[1].decode("utf-8").splitlines():
            name, index, dead, pid, owner, command = raw.split("\t")
            if index in {"0", "1"} and name in life["roles"]:
                cgroup = Path("/proc", str(int(pid)), "cgroup").read_text()
                expected = "0::" + life["cgroup"].removeprefix("/sys/fs/cgroup")
                contained = any(line == expected or line.startswith(expected + "/") for line in cgroup.splitlines())
                # A pane is live only when a mind is running in it.  A shell
                # placeholder is not a mind: reporting it as live made the
                # protected session look healthy while no mind existed, which
                # is the exact false reading this observation must not give.
                # Only a mind inside the protected cgroup counts: an engine
                # running outside it is not the protected session's mind.
                engine = _is_mind_engine(command) and contained
                found[name + "." + index] = dict(
                    pid=int(pid), live=dead == "0" and owner == life["home"] and contained,
                    command=command, engine=engine)
        live = all(found.get(role + "." + index, {}).get("live") for role in life["roles"] for index in ("0", "1"))
        # The mind pane of every protected role must be running an engine.
        # The renderer pane may legitimately be a shell between frames, so
        # only the mind pane is required to carry one.
        minds = all(found.get(role + ".1", {}).get("engine")
                    for role in life["roles"])
        return dict(state="PANES_LIVE" if live and minds else "RED", panes=found,
                    activity="pane liveness only; useful work requires tool/wall evidence",
                    minds_running=minds)
    except (OSError, UnicodeError, ValueError):
        return dict(state="UNKNOWN", reason="malformed protected session observation", raw=result[1][-2048:].decode("utf-8", "replace"))


def ensure_life_support(config, *, start=False):
    if "life_support" not in config:
        return None
    if not lifeline_safe(config):
        return dict(state="RED", reason="life-support kernel budget missing or changed")
    row = life_observation(config)
    ui = bounded_command(["/usr/sbin/runuser", "-u", config["user"], "--", "/usr/bin/tmux", "-S", config["life_support"]["socket"],
                          "set-option", "-g", "prefix", "C-a", ";", "bind-key", "C-a", "send-prefix", ";",
                          "set-option", "-g", "status-right", "#(/usr/bin/python3 /usr/local/lib/mishe-containment/guard.py mode)"], timeout=2)
    row["ui_configured"] = bool(ui and ui[0] == 0)
    if start and row["state"] != "PANES_LIVE":
        try:
            result = user_command(config, "start", "--no-block", *config["life_support"]["units"])
            row["start_request"] = dict(code=result.returncode, stderr=result.stderr[-2048:])
        except (OSError, subprocess.TimeoutExpired) as exc:
            row["start_request"] = dict(error=str(exc))
    return row


def restoration_expired(now=None):
    if not (STATE / "restoring").exists():
        return False
    try:
        row = read(STATE / "restoring")
        return not 0 <= (time.time() if now is None else now) - row["at"] <= 20
    except (OSError, ValueError, KeyError, TypeError):
        return True


def rearm(config, *, restoration=False, request=None, expected=None):
    if restoration and not (isinstance(expected, dict) and expected):
        raise SystemExit("restoration requires the latches its evidence names")
    with transition(STATE, timeout=.5):
        status = read(RUN / "status.json")
        if status["state"] not in {"READY", "TRIPPED"} or not 0 <= time.time() - status["at"] <= MAX_AGE:
            raise SystemExit("sentinel is stale or unknown; rearm refused")
        if (STATE / "emergency").exists() and not restoration:
            raise SystemExit("emergency latch requires explicit host investigation; rearm refused")
        if (STATE / "restoring").exists() and not restoration:
            raise SystemExit("a staged restoration is in progress or was interrupted; rearm refused")
        # Reuse the sentinel's fresh functional result; do not serialize a
        # second long probe interval behind the running sentinel's lock.
        row = observe(config, functional=False)
        if row:
            for key in ("ssh_available", "host_io_available", "probes"):
                row[key] = status.get("observation", {}).get(key)
        if not clear_to_rearm(row):
            raise SystemExit("resource headroom or functional checks not clear; rearm refused")
        if restoration:
            if status.get("life_support", {}).get("state") != "PANES_LIVE":
                raise SystemExit("protected recovery session not live; restore refused")
            since = status.get("clear_since")
            if not isinstance(since, (int, float)) or time.monotonic() - since < STABLE_SECONDS:
                raise SystemExit("continuous healthy stability interval incomplete; restore refused")
            if not isinstance(request, dict):
                raise SystemExit("restoration intent missing")
            # A killed caller must always leave either a closed latch or an
            # observable restoration heartbeat. Publish it before admission.
            atomic(STATE / "restoring", request)
            try:
                clear_expected_latches(expected)
            except SystemExit:
                (STATE / "restoring").unlink(missing_ok=True)
                raise
        elif (STATE / "tripped").exists():
            os.replace(STATE / "tripped", STATE / ("tripped-" + str(time.time_ns()) + ".json"))


def rearm_when_lock_free(config, request, attempts=10, expected=None):
    """Transition-lock contention during a slow probe is retried, not treated as a refusal."""
    for attempt in range(attempts):
        try:
            return rearm(config, restoration=True, request=request, expected=expected)
        except TimeoutError:
            if attempt == attempts - 1:
                raise
            time.sleep(.5)


def latch_identity(path):
    """A latch is identified by its reason and time; anything else is malformed."""
    try:
        row = read(path)
        at = row["at"]
        if not isinstance(row["reason"], str) or isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
            raise ValueError("latch reason or time malformed")
        return dict(reason=row["reason"], at=at)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise SystemExit("latch unreadable or malformed; restore refused, operator must inspect " + str(path) + ": " + str(exc))


def latch_summary(path):
    """Tolerant latch reader for diagnostics: a {reason, at} summary, or None when absent.

    Malformed or unreadable latches become a reason string instead of an error, unlike the strict
    ``latch_identity`` reader that rearm relies on.
    """
    try:
        row = read(path)
        at = row["at"]
        reason = row["reason"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        return {"reason": f"unreadable ({type(exc).__name__})", "at": None}
    if not isinstance(reason, str) or isinstance(at, bool) or not isinstance(at, (int, float)):
        return {"reason": "malformed", "at": None}
    return {"reason": reason, "at": at}


def latches_present(state=None):
    state = STATE if state is None else state
    return {name: latch_identity(state / name) for name in ("tripped", "emergency") if (state / name).exists()}


def write_exclusive(path, data):
    path = Path(path)
    stream = path.open("xb")
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def put_back_tripped(archive):
    """Restore the original tripped latch without overwriting anything present.

    If the name cannot be restored, a new latch records where the original is kept.
    Either a latch remains, or RuntimeError is raised and the restore marker stays.
    """
    try:
        os.link(archive, STATE / "tripped")
        return
    except FileExistsError:
        return
    except OSError:
        pass
    try:
        write_exclusive(STATE / "tripped", archive.read_bytes())
        return
    except FileExistsError:
        return
    except OSError:
        pass
    try:
        latch(STATE, "latch clearing failed; original tripped latch kept at " + str(archive), None)
    except OSError:
        pass
    if not (STATE / "tripped").exists():
        raise RuntimeError("tripped latch could not be restored; original kept at " + str(archive))


def clear_expected_latches(expected):
    """Move away only the tripped latch the evidence names, verifying it as it moves.

    ``emergency`` is never cleared by restoration: it needs explicit host-side
    disposition. ``emergency()`` does not take the transition lock, so a latch
    can appear during clearing; any mismatch puts the original back and refuses.
    """
    present = latches_present()
    if set(expected) != {"tripped"} or present != expected:
        raise SystemExit("latches changed since evidence was validated, or emergency is latched; restore refused")
    archive = STATE / ("tripped-" + str(time.time_ns()) + ".json")
    os.replace(STATE / "tripped", archive)
    try:
        if latch_identity(archive) != expected["tripped"]:
            raise SystemExit("tripped latch changed during clearing; restore refused; original kept at " + str(archive))
        if latches_present():
            raise SystemExit("another latch appeared during clearing; restore refused; original kept at " + str(archive))
    except BaseException:
        put_back_tripped(archive)
        raise


def parse_evidence(raw, state=None):
    """Restore may clear only the tripped latch that its structured evidence names."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, RecursionError) as exc:
        raise SystemExit("restore evidence must be a JSON artifact: " + str(exc))
    latches = latches_present(state)
    if "emergency" in latches:
        raise SystemExit("emergency latch requires explicit host-side disposition; restore refused")
    if not latches:
        raise SystemExit("no latch to clear; restore refused")
    if not isinstance(data, dict) or data.get("clears") != latches:
        raise SystemExit("restore evidence must name exactly the latches it clears")
    if not isinstance(data.get("verification"), list) or not data["verification"]:
        raise SystemExit("restore evidence has no verification record")
    return data


def restore(config, evidence):
    if evidence is None:
        raise SystemExit("restore requires a retained diagnosis/verification artifact")
    path = Path(evidence).resolve()
    if not path.is_relative_to(Path(config["evidence_root"]).resolve()) or not path.is_file():
        raise SystemExit("restore evidence must be inside the configured artifact directory")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SystemExit("restore evidence unreadable: " + str(exc))
    evidence = parse_evidence(raw)
    request = dict(id=str(time.time_ns()), evidence=str(path), sha256=hashlib.sha256(raw).hexdigest(), at=time.time())
    with (STATE / "restore.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("another restoration is in progress")
        atomic(STATE / ("restore-" + request["id"] + "-request.json"), request)
        # Refusals before restoration starts leave the existing latch untouched.
        rearm_when_lock_free(config, request, expected=evidence["clears"])
        def _heartbeat(extra: dict | None = None):
            payload = dict(request, at=time.time())
            if extra:
                payload.update(extra)
            atomic(STATE / "restoring", payload)
        try:
            deadline = time.monotonic() + MAX_AGE + 3
            while read(RUN / "status.json")["state"] != "READY":
                if (STATE / "tripped").exists() or (STATE / "emergency").exists() or time.monotonic() > deadline:
                    raise RuntimeError("host did not enter healthy restoring mode")
                time.sleep(.2)
            for index, unit in enumerate(config["resume_units"]):
                if unit in config["life_support"]["units"]:
                    continue
                if not sentinel_healthy():
                    raise RuntimeError("host safety boundary closed during staged restoration")
                _heartbeat({"next_unit": unit})
                atomic(STATE / ("restore-" + request["id"] + "-" + str(index) + "-intent.json"), dict(unit=unit, at=time.time()))
                try:
                    result = user_command(config, "start", "--no-block", unit)
                except subprocess.TimeoutExpired as exc:
                    atomic(STATE / ("restore-" + request["id"] + "-" + str(index) + "-result.json"),
                           dict(unit=unit, at=time.time(), error="user_command timeout", stderr=str(exc)[-2048:]))
                    raise RuntimeError("unit start request timed out: " + unit) from exc
                atomic(STATE / ("restore-" + request["id"] + "-" + str(index) + "-result.json"),
                       dict(unit=unit, at=time.time(), code=result.returncode, stderr=result.stderr[-2048:]))
                if result.returncode:
                    raise RuntimeError("unit start request failed: " + unit)
                time.sleep(1)
            if not sentinel_healthy():
                raise RuntimeError("host safety boundary closed at restoration completion")
            window_end = time.monotonic() + 30
            while time.monotonic() < window_end:
                if (STATE / "tripped").exists() or (STATE / "emergency").exists():
                    raise RuntimeError("staged restoration did not converge under admitted load")
                if not sentinel_healthy():
                    raise RuntimeError("host safety boundary closed during convergence window")
                status_row = read(RUN / "status.json")
                obs = status_row.get("observation") or {}
                if obs.get("host_io_available") is False or obs.get("ssh_available") is False:
                    raise RuntimeError("staged restoration did not converge: functional probe failed")
                _heartbeat()
                time.sleep(1)
            (STATE / "restoring").unlink()
            atomic(STATE / ("restore-" + request["id"] + "-complete.json"), dict(request, completed_at=time.time(),
                   scope="start requests accepted for every admitted unit; per-unit activation not verified by this controller; convergence window 30s observed; not causal incident closure"))
        except BaseException:
            stop(config)
            latch(STATE, "staged restoration failed or interrupted", None)
            (STATE / "restoring").unlink(missing_ok=True)
            raise

def notify(message):
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode(), address)


def watch(config):
    stop(config)
    STATE.mkdir(parents=True, exist_ok=True)
    RUN.mkdir(parents=True, exist_ok=True)
    # Any supervisor interruption requires explicit rearm. A restart cannot
    # erase a pressure interval or turn an observation gap into recovery.
    with transition(STATE):
        latch(STATE, "sentinel started/restarted: explicit rearm required", None)
    previous = None
    since = None
    probe_state = (None, None)
    old_warning = False
    last_pressure_record = 0
    cpu_samples = []
    old_cpu_warning = False
    last_cpu_record = 0
    clear_since = None
    last_tick = time.monotonic()
    last_life_start = -100
    life_missing_since = None
    old_life_key = None
    notify("READY=1")
    while True:
        with transition(STATE):
            row = observe(config)
            why, since = reason(row, previous, since, time.monotonic())
            probe_why, probe_state = probe_suspicion(row, probe_state, time.monotonic())
            if why is None:
                why = probe_why
            if restoration_expired():
                why = "staged restoration heartbeat missing, malformed or stale"
                os.replace(STATE / "restoring", STATE / ("restore-abandoned-" + str(time.time_ns()) + ".json"))
            stopped = None
            if why:
                stopped = stop(config)
                latch(STATE, why, row)
            tripped = (STATE / "tripped").exists() or (STATE / "emergency").exists()
            now = time.monotonic()
            if why is None and clear_to_rearm(row):
                clear_since = clear_since if clear_since is not None and 0 <= now - last_tick <= MAX_AGE else now
            else:
                clear_since = None
            last_tick = now
            status = dict(at=time.time(), state="TRIPPED" if tripped else "READY",
                          mode="LIFE_SUPPORT" if tripped else "RESTORING" if (STATE / "restoring").exists() else "NORMAL",
                          observation=row, pressured_since=since, clear_since=clear_since,
                          probe_suspect=None if probe_state[0] is None else dict(
                              missing_since=probe_state[0], stop=probe_why,
                              window_seconds=PROBE_SUSPECT_SECONDS),
                          pressure_warning=bool(row and (row["memory_pressure"] >= 10 or row["io_pressure"] >= 25
                              or row.get("probes", {}).get("io", {}).get("seconds", 0) >= 1)))
            warning = status["pressure_warning"]
            if warning != old_warning or (warning and time.monotonic() - last_pressure_record >= 60):
                record_pressure(STATE, row, warning)
                last_pressure_record = time.monotonic()
            old_warning = warning
            # Throttling is observed and routed, never a trip: the sample is
            # separate from the resource row, so an unreadable cpu.stat is
            # UNKNOWN (throttle None), not a stop.
            sampled = cpu_stat(config)
            if sampled is not None:
                cpu_samples.append((now, *sampled))
            cpu_samples = [sample for sample in cpu_samples if now - sample[0] <= CPU_WINDOW_SECONDS + 4]
            throttle = cpu_throttle(cpu_samples, now)
            cpu_warning = bool(throttle and throttle["ratio"] >= CPU_THROTTLE_WARNING)
            status.update(cpu_throttle=throttle, cpu_throttle_warning=cpu_warning)
            if cpu_warning != old_cpu_warning or (cpu_warning and now - last_cpu_record >= 60):
                record_cpu_throttle(STATE, throttle, cpu_warning)
                last_cpu_record = now
            old_cpu_warning = cpu_warning
            if tripped and stopped is None:
                stopped = stop(config)
            if stopped is not None:
                status["stop"] = stopped
            status["life_support"] = ensure_life_support(config, start=now - last_life_start >= 30)
            if status["life_support"] and "start_request" in status["life_support"]:
                last_life_start = now
            life_key = life_support_key(status["life_support"])
            if life_key != old_life_key:
                record_life_support(STATE, status["life_support"])
                old_life_key = life_key
            life_state = (status["life_support"] or {}).get("state")
            if life_state == "PANES_LIVE":
                life_missing_since = None
            elif life_state is not None:
                # One unusable sample is not a dead session.  The probe reads
                # tmux and then /proc for each pane's pid; a process that exits
                # between those two reads makes the observation UNKNOWN while
                # the session is in fact live.  Latching the whole plant off on
                # that single sample turns a read failure into a shutdown, so
                # the protected session must be missing for a continuous
                # interval before the plant is stopped.
                if life_missing_since is None:
                    life_missing_since = now
                life_missing_for = now - life_missing_since
                status["life_support"]["missing_for_seconds"] = life_missing_for
                if life_missing_for >= LIFE_MISSING_SECONDS:
                    if stopped is None:
                        status["stop"] = stop(config)
                    latch(STATE, "protected recovery session missing, dead or unobservable", row,
                          life_support=dict(status["life_support"], missing_since=life_missing_since))
                    status.update(state="TRIPPED", mode="LIFE_SUPPORT", clear_since=None)
                    clear_since = None
            else:
                life_missing_since = None
            atomic(RUN / "status.json", status)
        previous = row
        notify("WATCHDOG=1")
        time.sleep(2)


def caller_inside_mishe(proc_root=None):
    """True when the calling process chain sits in Mishe's cgroup, or cannot be read.

    Rearm and restore are human decisions taken from a shell outside Mishe. A
    resident mind can reach ``sudo``, so the caller's own process ancestry is
    the check; an unreadable chain counts as inside.
    """
    proc_root = Path("/proc") if proc_root is None else Path(proc_root)
    pid = os.getpid()
    for _ in range(64):
        try:
            cgroup = (proc_root / str(pid) / "cgroup").read_text()
            status = (proc_root / str(pid) / "status").read_text()
            parent = next(int(line.split()[1]) for line in status.splitlines() if line.startswith("PPid:"))
        except (OSError, StopIteration, ValueError, IndexError):
            return True
        if any("/mishe.slice" in line for line in cgroup.splitlines()):
            return True
        if parent <= 1:
            return False
        pid = parent
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cgroup", help="root unit's independent emergency target")
    parser.add_argument("--user", default="mesh-home")
    parser.add_argument("--uid", type=int, default=1000)
    parser.add_argument("--require-life-support", action="store_true")
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("action", choices=("io-probe", "prepare", "watch", "check", "trip", "rearm", "restore", "admit", "admit-life", "status", "mode"))
    parser.add_argument("unit", nargs="?", default="")
    args = parser.parse_args()
    if args.action == "io-probe":
        return 0 if filesystem_probe() else 1
    if args.action == "admit":
        return 0 if admitted(unit=args.unit or None) else 1
    if args.action in {"status", "mode"}:
        try:
            status = read(RUN / "status.json")
            if not 0 <= time.time() - status["at"] <= MAX_AGE:
                raise ValueError("sentinel evidence stale or future")
            result = dict(status=status,
                          trip=read(STATE / "tripped") if (STATE / "tripped").exists() else None,
                          emergency=read(STATE / "emergency") if (STATE / "emergency").exists() else None)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print("UNKNOWN" if args.action == "mode" else json.dumps(dict(state="UNKNOWN", reason=str(exc))))
            return 1
        print(result["status"].get("mode", "UNKNOWN") if args.action == "mode" else json.dumps(result))
        return 0
    try:
        config = read(CONFIG)
        if not valid_config(config, args):
            raise ValueError("incomplete containment configuration")
    except (OSError, ValueError, TypeError) as exc:
        print("UNKNOWN containment configuration: " + str(exc), file=sys.stderr, flush=True)
        if args.cgroup and args.action != "admit-life":
            emergency(dict(cgroup=args.cgroup, user=args.user, uid=args.uid, units=[],
                           stop_cgroups=[args.cgroup + "/mishe-plants.slice", args.cgroup + "/mishe-repair.slice"]), "configuration unavailable")
        return 1
    if args.action == "admit-life":
        return 0 if args.unit in config.get("life_support", {}).get("units", []) and lifeline_safe(config) else 1
    if args.action == "prepare":
        prepare(config)
    elif args.action == "watch":
        watch(config)
    elif args.action in {"check", "trip"}:
        try:
            STATE.mkdir(parents=True, exist_ok=True)
        except OSError:
            print(json.dumps(emergency(config, "state directory unavailable")))
            return 1
        try:
            status = read(RUN / "status.json")
            healthy = status["state"] in {"READY", "TRIPPED"} and 0 <= time.time() - status["at"] <= MAX_AGE
        except (OSError, ValueError, KeyError, TypeError):
            healthy = False
        if not healthy and args.action == "check":
            # Boot race: /run is fresh, so any status predates this boot or
            # is absent while user@1000 (and the sentinel it starts) is still
#: coming up. Only a sentinel that stays silent this long after boot — or
            # one that goes stale mid-boot-cycle — trips here.
            uptime = boot_uptime_seconds()
            if uptime < BOOT_GRACE_SECONDS:
                print(json.dumps(dict(boot_grace_seconds=BOOT_GRACE_SECONDS, uptime_seconds=round(uptime, 1), healthy=False)))
                return 0
        if args.action == "trip" or not healthy:
            why = "external sentinel missing/stale/failed" if args.action == "check" else "explicit stop"
            receipts = stop(config)
            try:
                with transition(STATE, timeout=.1):
                    latch(STATE, why, None)
                    print(json.dumps(receipts))
            except (TimeoutError, OSError):
                print(json.dumps(emergency(config, why + "; transition lock wedged")))
            return 1
    elif args.action == "rearm":
        if caller_inside_mishe():
            raise SystemExit("rearm is a human decision: run it from a shell outside Mishe")
        if "life_support" in config:
            raise SystemExit("use restore --evidence with life support enabled")
        rearm(config)
        print("Rearmed. Start residents explicitly; interrupted wakes remain unreconciled.")
    elif args.action == "restore":
        if caller_inside_mishe():
            raise SystemExit("restore is a human decision: run it from a shell outside Mishe")
        restore(config, args.evidence)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

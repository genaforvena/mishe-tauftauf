#!/usr/bin/env python3
"""Detector: a user unit restarting in a loop before systemd's start limit trips.

Observed 2026-11-24: light-cycle-monitor.service has Restart=always. A SIGKILL restarts it without the unit
entering "failed", so OnFailure= does not fire during the retry loop; it fires after StartLimitBurst is exhausted.
The current user unit has OnFailure=mishe-failed@%n.service, a 5-start/5-minute limit, and a 30 s restart delay
from its overload-budget drop-in (the original unit used 5 s). This check reads NRestarts and watches its growth
over a sliding window, and also reports the frozen-counter failed state. A kill's victim remains unknown.
The plant slice's ``memory.events`` ``oom_kill`` counter is also read. A comparable delta establishes that
one or more processes in ``mishe-plants.slice`` were OOM-killed during the observation window. The hierarchical
counter includes any kind of OOM killer; it does not identify the victim or prove that it caused a unit restart.

For each --unit (default light-cycle-monitor.service):
  * the NRestarts count and ActiveState are sampled and appended to the site state file;
  * churn = NRestarts now minus the oldest sample inside the window (--window seconds, default 900);
  * churn >= --threshold (default 3) is RED (exit 2), naming the unit, its churn and its ActiveState;
  * ActiveState "failed" (start limit reached, counter frozen) is RED (exit 2) whatever the churn window says;
  * the first sample after a gap or counter reset establishes a baseline and leaves churn UNKNOWN.

Only stdlib is used. Exit status:
  0  each unit has a comparable baseline and is below its threshold (GREEN)
  2  at least one unit is failed or crossed its restart threshold (RED)
  3  undecidable: baseline missing, systemctl unreadable, or state file could not be saved (UNKNOWN)
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_UNITS = ("light-cycle-monitor.service",)
WINDOW_SECONDS = 900
THRESHOLD = 3
STATE_NAME = "unit-restart-churn.json"


def run_systemctl(args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=30)


def unit_counts(run, name):
    res = run(["show", name, "-p", "ActiveState,NRestarts"])
    if res.returncode != 0:
        raise RuntimeError(f"show {name} failed: {res.stderr.strip()}")
    props = dict(line.split("=", 1) for line in res.stdout.splitlines() if "=" in line)
    if "NRestarts" not in props or "ActiveState" not in props:
        raise RuntimeError(f"show {name} returned no NRestarts/ActiveState")
    return int(props["NRestarts"]), props["ActiveState"]

def slice_events_path(proc_cgroup: str, mountinfo: str) -> Path:
    """Resolve the plant slice aggregate counter from cgroup v2 proc and mount records."""
    cgroup_path = None
    for line in proc_cgroup.splitlines():
        hierarchy, _, remainder = line.partition(":")
        controllers, _, path = remainder.partition(":")
        if hierarchy == "0" and controllers == "":
            cgroup_path = Path(path)
            break
    if cgroup_path is None or not cgroup_path.is_absolute():
        raise ValueError("no absolute cgroup v2 path in proc cgroup record")

    for line in mountinfo.splitlines():
        before, separator, after = line.partition(" - ")
        if not separator or after.split(" ", 1)[0] != "cgroup2":
            continue
        fields = before.split()
        if len(fields) < 5:
            continue
        mount_root, mount_point = Path(fields[3]), Path(fields[4])
        try:
            relative = cgroup_path.relative_to(mount_root)
        except ValueError:
            continue
        parts = relative.parts
        if "mishe-plants.slice" not in parts:
            continue
        slice_end = parts.index("mishe-plants.slice") + 1
        return mount_point.joinpath(*parts[:slice_end], "memory.events")
    raise ValueError("no matching cgroup2 mount for mishe-plants.slice")


def slice_oom_kill(proc_root: Path = Path("/proc"),
                   mountinfo: Path = Path("/proc/self/mountinfo")) -> int:
    """The plant slice's memory.events oom_kill counter, or -1 when unreadable."""
    try:
        mountinfo_text = mountinfo.read_text(encoding="utf-8", errors="replace")
        for proc in proc_root.iterdir():
            if not proc.name.isdigit():
                continue
            try:
                record = (proc / "cgroup").read_text(encoding="utf-8", errors="replace")
                events = slice_events_path(record, mountinfo_text).read_text(encoding="utf-8")
                return int(dict(line.split() for line in events.splitlines())["oom_kill"])
            except OSError:
                continue
            except (ValueError, KeyError):
                continue
    except OSError:
        return -1
    return -1


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True))
    tmp.replace(path)


def evaluate(state, units, now, run, window, threshold, thresholds=None, oom_kill=None):
    """Return (exit code, report lines, new state). Pure apart from the injected run().

    ``thresholds`` maps a unit to its own restart threshold (the root-fs probe restarts once and must go RED on it).
    ``oom_kill`` is the plant slice's memory.events oom_kill counter now; a delta against the retained
    sample reports OOM kills among processes in the slice in the same window, without identifying a victim
    or whether the OOM was memcg-local.
    """
    thresholds = thresholds or {}
    lines, churning, unobserved = [], [], []
    new_state = {}
    prior_oom = state.get("oom_kill")
    if oom_kill is not None and oom_kill >= 0:
        comparable = (
            isinstance(prior_oom, list) and len(prior_oom) == 2
            and isinstance(prior_oom[0], (int, float))
            and isinstance(prior_oom[1], int)
            and 0 < now - prior_oom[0] <= window
        )
        if comparable and oom_kill > prior_oom[1]:
            lines.append(f"mishe-plants.slice: oom_kill {prior_oom[1]} -> {oom_kill} "
                         f"(+{oom_kill - prior_oom[1]}) within the window; "
                         "OOM kill(s) among slice processes observed; victim UNKNOWN, OOM scope UNKNOWN")
        elif not comparable:
            unobserved.append("mishe-plants.slice oom_kill")
            lines.append("mishe-plants.slice: oom_kill baseline recorded; no comparable prior sample")
        new_state["oom_kill"] = [now, oom_kill]
    elif oom_kill is not None:
        unobserved.append("mishe-plants.slice oom_kill")
        lines.append("mishe-plants.slice: oom_kill counter unreadable; kill source is UNKNOWN")
        if (isinstance(prior_oom, list) and len(prior_oom) == 2
                and isinstance(prior_oom[0], (int, float))
                and isinstance(prior_oom[1], int)):
            new_state["oom_kill"] = prior_oom
    for name in units:
        unit_threshold = thresholds.get(name, threshold)
        try:
            count, active = unit_counts(run, name)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            unobserved.append(name)
            lines.append(f"{name}: {exc}")
            if name in state:
                new_state[name] = state[name]
            continue
        samples = [s for s in state.get(name, []) if 0 < now - s[0] <= window]
        # A decrease from the last count invalidates every comparison across the reset.
        if samples and samples[-1][1] > count:
            samples = []
        samples.append([now, count])
        new_state[name] = samples[-200:]
        # A unit that hit its start limit sits in "failed" and its counter stops growing, so the churn
        # window reads 0 while the unit is dead (2026-11-25: light-cycle-monitor failed at 00:00Z, GREEN here
        # for 23 h). "failed" is RED on its own, whatever the window says.
        if active == "failed":
            line = f"{name}: failed after {count} restart(s) (NRestarts={count}, {active}); start limit reached"
            lines.append(line)
            churning.append(line)
            continue
        if len(samples) == 1:
            unobserved.append(name)
            lines.append(f"{name}: baseline recorded (NRestarts={count}, {active}); no comparable prior sample")
            continue
        churn = count - samples[0][1]
        span_min = (now - samples[0][0]) / 60
        line = f"{name}: {churn} restart(s) in {span_min:.1f} min (NRestarts={count}, {active})"
        lines.append(line)
        if churn >= unit_threshold:
            churning.append(line)
    if churning:
        return 2, [f"restart loop or failed unit: {len(churning)} unit(s) at or over their threshold in "
                    f"{window // 60} min, or failed"] + lines, \
            new_state
    if unobserved:
        return 3, ["cannot observe restart churn for " + ", ".join(unobserved)] + lines, new_state
    return 0, [f"restart churn: 0 unit(s) at or over their threshold in {window // 60} min"] + lines, new_state


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--home", required=True, help="site home (state file lives here)")
    parser.add_argument("--unit", action="append", help="user unit to watch (repeatable)")
    parser.add_argument("--window", type=float, default=WINDOW_SECONDS)
    parser.add_argument("--threshold", type=int, default=THRESHOLD)
    parser.add_argument("--unit-threshold", action="append", default=[], metavar="UNIT=N",
                        help="restart threshold for one unit (repeatable), e.g. mishe-dual-probe.service=1")
    parser.add_argument("--proc-root", type=Path, default=Path("/proc"),
                        help="procfs root used to find the plant slice cgroup")
    parser.add_argument("--mountinfo", type=Path, default=Path("/proc/self/mountinfo"),
                        help="procfs mountinfo file used to resolve cgroup paths")
    args = parser.parse_args(argv)
    units = args.unit or list(DEFAULT_UNITS)
    thresholds = {}
    for item in args.unit_threshold:
        name, _, value = item.partition("=")
        if not name or not value.isdigit():
            parser.error(f"--unit-threshold expects UNIT=N, got {item!r}")
        thresholds[name] = int(value)
    state_path = Path(args.home) / STATE_NAME
    code, lines, new_state = evaluate(load_state(state_path), units, time.time(), run_systemctl,
                                      args.window, args.threshold, thresholds,
                                      slice_oom_kill(args.proc_root, args.mountinfo))
    print("\n".join(lines))
    try:
        save_state(state_path, new_state)
    except OSError as exc:
        print(f"unit-restart-churn: cannot save state: {exc}")
        return 3
    return code


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Detector: a user unit restarting in a loop before systemd's start limit trips.

Observed 2026-11-24: light-cycle-monitor.service has Restart=always. A SIGKILL restarts it without the unit
entering "failed", so OnFailure= does not fire during the retry loop; it fires after StartLimitBurst is exhausted.
The current user unit has OnFailure=mishe-failed@%n.service, a 5-start/5-minute limit, and a 30 s restart delay
from its overload-budget drop-in (the original unit used 5 s). This check reads NRestarts and watches its growth
over a sliding window, and also reports the frozen-counter failed state. The kill sender remains unknown.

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


def evaluate(state, units, now, run, window, threshold, thresholds=None):
    """Return (exit code, report lines, new state). Pure apart from the injected run().

    ``thresholds`` maps a unit to its own restart threshold (the root-fs probe restarts once and must go RED on it).
    """
    thresholds = thresholds or {}
    lines, churning, unobserved = [], [], []
    new_state = {}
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
                                      args.window, args.threshold, thresholds)
    print("\n".join(lines))
    try:
        save_state(state_path, new_state)
    except OSError as exc:
        print(f"unit-restart-churn: cannot save state: {exc}")
        return 3
    return code


if __name__ == "__main__":
    sys.exit(main())

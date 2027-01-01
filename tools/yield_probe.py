#!/usr/bin/env python3
"""Yield probe: a live instrument for "computation per unit of work".

The article this serves (*Terra Preta*) says software cannot see its own waste because the
field has no baseline. This tool is the smallest honest baseline: compile one fixed workload
into two artifacts (a naive build and a control build), run both on the same input, and report
cost per run and the waste ratio between them.

What it measures, and what it refuses to claim:
  * CPU-seconds per run (user+system, from wait4), max RSS, and the artifact's byte size.
  * Energy only when /sys/class/powercap/intel-rapl:*/energy_uj is readable; when it is not,
    energy is reported as "unknown" and never paraphrased as joules (this host's RAPL node is
    root-only, so most runs here will say unknown).
  * A run with no control artifact or no fresh measurement is UNKNOWN, not zero.

Usage:
  yield_probe.py run [--dir DIR] [--runs N] [--n WORK]   build both artifacts, measure, print JSONL
  yield_probe.py report [--dir DIR]                      ratio from the stored runs (UNKNOWN if missing)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

WORKLOAD_C = r"""
#include <stdio.h>
#include <stdlib.h>
static volatile unsigned long sink;
int main(int argc, char **argv) {
    unsigned long n = argc > 1 ? strtoul(argv[1], 0, 10) : 20000000UL;
    unsigned long s = argc > 2 ? strtoul(argv[2], 0, 10) : 12345UL;
    char buf[4096];
    for (int i = 0; i < 4096; i++) buf[i] = (char)(i * 31 + 7);
    for (unsigned long i = 0; i < n; i++) {
        s = s * 6364136223846793005UL + 1442695040888963407UL;
        sink += (unsigned char)buf[(s >> 33) % 4096];
    }
    printf("%lu\n", sink);
    return 0;
}
"""

# control_twin is a second build of the control flag: control against control gives the noise floor
# of this host, so a waste ratio can be read against the spread the harness itself produces.
VARIANTS = (("leaky", "-O0"), ("control", "-O3"), ("control_twin", "-O3"))
RUNS_FILE = "runs.jsonl"


def _energy_uj() -> int | None:
    """Package energy counter in microjoules, or None when the host does not expose it."""
    path = Path("/sys/class/powercap/intel-rapl:0/energy_uj")
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _compile(src: Path, out: Path, flag: str) -> None:
    subprocess.run(["gcc", flag, "-o", str(out), str(src)], check=True)


def _run_once(binary: Path, work: int, seed: int) -> dict:
    """One run under the same input; CPU from wait4 so no child wrapper adds its own tax."""
    before = _energy_uj()
    start = time.monotonic()
    proc = subprocess.Popen([str(binary), str(work), str(seed)], stdout=subprocess.DEVNULL)
    _, status, usage = os.wait4(proc.pid, 0)
    wall = time.monotonic() - start
    after = _energy_uj()
    if status != 0:
        raise SystemExit(f"{binary.name} exited with status {status}")
    return {
        "cpu_s": usage.ru_utime + usage.ru_stime,
        "rss_mb": usage.ru_maxrss / 1024.0,
        "wall_s": wall,
        "energy_uj": (after - before) if before is not None and after is not None else None,
    }


def run(directory: Path, runs: int, work: int) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    src = directory / "work.c"
    src.write_text(WORKLOAD_C)
    binaries = {}
    for name, flag in VARIANTS:
        out = directory / f"work-{name}"
        _compile(src, out, flag)
        binaries[name] = out
    # Interleaved pairs: each repetition runs every artifact once, in alternating order, so a drift in
    # host load lands on all artifacts. Each sample carries its pair id, its position and the load at start.
    samples = {name: [] for name, _flag in VARIANTS}
    names = [name for name, _flag in VARIANTS]
    for rep in range(runs):
        order = names if rep % 2 == 0 else list(reversed(names))
        for position, name in enumerate(order):
            load = Path("/proc/loadavg").read_text().split()[0] if Path("/proc/loadavg").exists() else None
            sample = _run_once(binaries[name], work, rep)
            sample.update({"pair": rep, "order": position, "load1_before": float(load) if load else None})
            samples[name].append(sample)
    rows = []
    for name, _flag in VARIANTS:
        cpu = [s["cpu_s"] for s in samples[name]]
        rows.append({
            "artifact": name,
            "bytes": binaries[name].stat().st_size,
            "cpu_s_median": statistics.median(cpu),
            "cpu_s_min": min(cpu),
            "cpu_s_max": max(cpu),
            "rss_mb_median": statistics.median(s["rss_mb"] for s in samples[name]),
            "energy_uj_median": statistics.median(s["energy_uj"] for s in samples[name])
            if all(s["energy_uj"] is not None for s in samples[name]) else None,
            "samples": [{k: s[k] for k in ("pair", "order", "cpu_s", "load1_before")} for s in samples[name]],
        })
    record = {
        "t": time.time(),
        "work": work,
        "runs": runs,
        # A failed run aborts the whole run (see _run_once), so every started pair is completed.
        "pairs": {"started": runs, "completed": runs, "incomplete": 0},
        "load1": float(Path("/proc/loadavg").read_text().split()[0]) if Path("/proc/loadavg").exists() else None,
        "rows": rows,
    }
    with (directory / RUNS_FILE).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    return record


def report(directory: Path) -> dict:
    """Waste ratio from the newest stored run; UNKNOWN when the evidence is missing."""
    path = directory / RUNS_FILE
    if not path.exists():
        return {"status": "UNKNOWN", "why": f"no runs at {path}"}
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not records:
        return {"status": "UNKNOWN", "why": f"empty runs file {path}"}
    newest = records[-1]
    rows = {row["artifact"]: row for row in newest["rows"]}
    if "leaky" not in rows or "control" not in rows:
        return {"status": "UNKNOWN", "why": "newest run lacks one artifact", "t": newest.get("t")}
    control = rows["control"]["cpu_s_median"]
    if not control:
        return {"status": "UNKNOWN", "why": "control artifact has zero measured cost"}
    return {
        "status": "OK",
        "t": newest["t"],
        "waste_ratio": rows["leaky"]["cpu_s_median"] / control,
        "leaky_cpu_s": rows["leaky"]["cpu_s_median"],
        "control_cpu_s": control,
        "leaky_spread": [rows["leaky"]["cpu_s_min"], rows["leaky"]["cpu_s_max"]],
        "energy": "measured" if records[-1]["rows"][0]["energy_uj_median"] is not None else "unknown",
        "load1": newest.get("load1"),
        "pairs": newest.get("pairs"),
        "control_spread": [rows["control"]["cpu_s_min"], rows["control"]["cpu_s_max"]],
        **_noise_floor(rows, control),
    }


def _noise_floor(rows: dict, control: float) -> dict:
    """Control against its own twin: the harness noise. A gap between leaky and control that is not
    larger than the twin's deviation from 1.0 is reported as within noise, not as a result."""
    twin = rows.get("control_twin")
    if not twin or not twin["cpu_s_median"]:
        return {"noise_floor_ratio": None, "gap_vs_noise": "UNKNOWN: no control_twin row"}
    noise = twin["cpu_s_median"] / control
    waste_gap = rows["leaky"]["cpu_s_median"] / control - 1.0
    return {
        "noise_floor_ratio": noise,
        "gap_vs_noise": "resolved" if abs(waste_gap) > abs(noise - 1.0) else "within noise",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("run", "report"))
    parser.add_argument("--dir", default="yield-probe", help="where artifacts and runs.jsonl live")
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--n", type=int, default=20_000_000)
    args = parser.parse_args(argv)
    directory = Path(args.dir)
    if args.command == "run":
        if shutil.which("gcc") is None:
            print(json.dumps({"status": "UNKNOWN", "why": "gcc not found"}))
            return 1
        print(json.dumps(run(directory, args.runs, args.n)))
        return 0
    print(json.dumps(report(directory)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

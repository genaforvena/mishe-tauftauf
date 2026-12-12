#!/usr/bin/env python3
"""Detector: the whole large-load gate as one reading, so no wake ANDs it by hand.

Loading one more large local model (the Qwen4/Magnitude trial) needs three
things true at the same instant (operator disposition, 2026-12-11):

  * GPU free at or above the 10 GiB gate — `checks/gpu-free.py`;
  * a retained 30-minute below-threshold host interval (MemAvailable, IO PSI
    and memory PSI, so memory PSI < 10 sustained is inside it) —
    `checks/host-load-interval.py`;
  * the host guard not tripped: its latch file absent. The latch is read
    only here, never written or removed (the guard's own files; see
    `checks/hold-state.py`'s TRIPPED).

Each part kept being read by hand and ANDed in prose, at slightly different
freshness: on 2026-12-12 the interval read GREEN at 12:00Z while gpu-free
read RED at 11:58Z (an on-demand voice service had flipped the GPU), and
five minutes later both read GREEN. A gate that is reassembled by eye each
wake will eventually be reassembled wrong. This check loads the two
component checks beside itself and combines their verdicts in one run:

  GREEN    every component GREEN in this run, guard latch absent;
  RED      any component RED, or the guard tripped (named first);
  UNKNOWN  some component UNKNOWN and none RED.

The component thresholds stay owned by their own checks; this file owns only
the combination. The component duties keep running and naming causes; this
duty is the one reading a load decision cites. GREEN here is the gate, not
permission by itself: the trial's own preconditions (RAM cap / broker lease,
the magnitude wrapper's stricter refusal limits) still apply to the load.

Exit status:
  0  gate GREEN
  2  gate RED (a component RED, or the guard tripped)
  3  gate UNKNOWN (a component could not decide, none RED); never GREEN

Usage: large-load-gate.py --samples PATH [--smi PATH] [--tripped PATH]
       [--min-free-mib N] [--now EPOCH]   (tests pass fakes for all three)
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRIPPED_DEFAULT = "/var/lib/mishe-containment/tripped"

GREEN, RED, UNKNOWN = 0, 2, 3


def components(here: Path = HERE):
    """The two component checks beside this one, loaded by path."""
    gpu = _component("large_load_gate_gpu_free", here / "gpu-free.py")
    interval = _component("large_load_gate_host_load_interval",
                          here / "host-load-interval.py")
    return gpu, interval


def _component(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def gate(gpu_code: int, gpu_line: str, interval_code: int, interval_line: str,
         tripped: bool) -> tuple[int, str]:
    """Combine one run's component verdicts; RED outranks UNKNOWN outranks GREEN."""
    if tripped:
        return RED, "host guard tripped (its latch is present)"
    if gpu_code == RED:
        return RED, f"gpu-free RED: {gpu_line}"
    if interval_code == RED:
        return RED, f"host-load-interval RED: {interval_line}"
    if gpu_code == UNKNOWN:
        return UNKNOWN, f"gpu-free UNKNOWN: {gpu_line}"
    if interval_code == UNKNOWN:
        return UNKNOWN, f"host-load-interval UNKNOWN: {interval_line}"
    return GREEN, f"gpu-free GREEN ({gpu_line}); host-load-interval GREEN ({interval_line}); guard latch absent"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", required=True, help="the retained sample file")
    parser.add_argument("--smi", default="nvidia-smi")
    parser.add_argument("--tripped", default=TRIPPED_DEFAULT,
                        help="host guard trip latch (read only)")
    parser.add_argument("--min-free-mib", type=int, default=None,
                        help="GPU free gate in MiB (default: gpu-free's own)")
    parser.add_argument("--now", type=float, default=None, help="clock override (tests)")
    args = parser.parse_args(argv)
    now = time.time() if args.now is None else args.now
    gpu, interval = components()

    free = gpu.free_mib(args.smi)
    if free is None:
        gpu_code, gpu_line = UNKNOWN, f"nvidia-smi could not be read ({args.smi})"
    else:
        gate_mib = gpu.GATE_MIB if args.min_free_mib is None else args.min_free_mib
        if free < gate_mib:
            gpu_code = RED
            gpu_line = f"free {free} MiB below the {gate_mib} MiB gate{gpu.top_holder(args.smi)}"
        else:
            gpu_code = GREEN
            gpu_line = f"free {free} MiB at or above the {gate_mib} MiB gate"

    rows, torn = interval.load_samples(args.samples)
    interval_code, interval_line = interval.judge(rows, torn, now)

    code, line = gate(gpu_code, gpu_line, interval_code, interval_line,
                      Path(args.tripped).exists())
    label = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[code]
    print(f"large-load-gate: {label} {line}")
    return code


if __name__ == "__main__":
    sys.exit(main())

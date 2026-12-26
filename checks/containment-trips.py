#!/usr/bin/env python3
"""Detector: the host guard tripped, or its io probe failed to even start.

The containment guard probes /var/tmp and stops mishe-plants.slice on failure. Its
trip archives live under /var/lib/mishe-containment as ``tripped``/``tripped-*.json``
and its warning receipts as ``pressure-*.json``. Two of those events in the 24 h to
2026-12-26 12:20Z were slice-killing trips whose io probe timed out after 5 s with
empty stderr — it never printed ``phase=start``, so the wait was fork/exec or the
user Python interpreter starting before the first probe statement, not a /var/tmp
operation (the pressure receipt at 02:29:11Z read 18.6 GB available, memory_pressure
25.87, io_pressure 0.0, while the 0.075 s kex probe succeeded). ``vartmp-fs-stall``
excludes those receipts by design, so no signal reported the two trips: health had
no wake between 01:47Z and 02:57Z that morning.

This check watches that missing coverage directly: RED when any containment trip
archive, or any timed-out guard io probe that never printed ``phase=start`` in a
pressure receipt, falls in the last 24 h (the same 24-hour retention as
``vartmp-fs-stall``). A pressure receipt whose probe did start is a /var/tmp stall,
already named by ``vartmp-fs-stall``, and is not counted here. The sentinel's own
``sentinel started/restarted: explicit rearm required`` latch is boot-admission's
coverage, not a containment failure here. Missing, unreadable or malformed records
are skipped; a state directory with no readable receipts at all is UNKNOWN, never
GREEN.

Exit status:
  0  no containment trip or unstarted io-probe timeout in 24 h (GREEN)
  2  a trip, or an unstarted timed-out io probe, in 24 h (RED)
  3  containment state is unreadable or has no readable receipts (UNKNOWN)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

WINDOW_S = 86400.0
IO_TIMEOUT_S = 5.0
# The sentinel latches this on every start so a restart cannot erase a pressure
# interval; boot-admission owns that latch, so it is not a containment failure here.
REARM_REASON = "sentinel started/restarted: explicit rearm required"
DEFAULT_STATE = Path(os.environ.get("MISHE_CONTAINMENT_STATE", "/var/lib/mishe-containment"))


def _io_probe(observation: object) -> dict:
    if not isinstance(observation, dict):
        return {}
    probes = observation.get("probes")
    io = probes.get("io") if isinstance(probes, dict) else None
    return io if isinstance(io, dict) else {}


def _pressure(observation: object, key: str) -> float | None:
    if not isinstance(observation, dict):
        return None
    value = observation.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def classify(path: Path, record: object) -> dict | None:
    """One receipt row from a containment state file, or None when malformed/irrelevant."""
    if not isinstance(record, dict):
        return None
    at = record.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return None
    name = path.name
    if name == "tripped" or name.startswith("tripped-"):
        kind = "trip"
    elif name == "emergency" or name.startswith("emergency-"):
        kind = "trip"
    elif name.startswith("pressure-"):
        kind = "pressure"
    else:
        return None
    observation = record.get("observation")
    io = _io_probe(observation)
    timed_out = io.get("timed_out") is True
    seconds = io.get("seconds")
    seconds = float(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None
    timed_out = timed_out or (seconds is not None and seconds >= IO_TIMEOUT_S)
    reason = record.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = "guard tripped" if kind == "trip" else "pressure warning"
    return {
        "kind": kind,
        "at": float(at),
        "reason": reason,
        "io_seconds": seconds,
        "io_timed_out": timed_out,
        "io_started": "phase=start" in (io.get("stderr") or ""),
        "mem_pressure": _pressure(observation, "memory_pressure"),
        "io_pressure": _pressure(observation, "io_pressure"),
    }


def load_state(state: Path) -> tuple[list[dict], str | None]:
    """All readable containment receipts under ``state``; error text when none are readable."""
    if not state.is_dir():
        return [], f"containment state directory {state} is missing"
    paths = []
    try:
        paths = ([state / "tripped"] if (state / "tripped").is_file() else []) + \
                ([state / "emergency"] if (state / "emergency").is_file() else []) + \
                sorted(state.glob("tripped-*.json")) + sorted(state.glob("emergency-*.json")) + \
                sorted(state.glob("pressure-*.json"))
    except OSError as exc:
        return [], f"containment state is unreadable: {exc}"
    rows: list[dict] = []
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        row = classify(path, record)
        if row is not None:
            rows.append(row)
    if not rows:
        return [], f"no readable containment receipts under {state}"
    return rows, None


def _stamp(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def evaluate(rows: list[dict], now: float) -> tuple[int, list[str]]:
    window = [r for r in rows if r["at"] <= now and now - r["at"] <= WINDOW_S]
    trips = sorted((r for r in window if r["kind"] == "trip" and r["reason"] != REARM_REASON),
                   key=lambda r: r["at"])
    unstarted = sorted((r for r in window if r["io_timed_out"] and not r["io_started"]),
                       key=lambda r: r["at"])
    if not trips and not unstarted:
        return 0, [f"no containment trip or unstarted io-probe timeout in 24 h "
                   f"({len(window)} receipt(s) in window, {len(rows)} readable)"]

    def describe(row: dict) -> str:
        text = f"{_stamp(row['at'])} {row['reason']}"
        if row["io_timed_out"]:
            secs = f" {row['io_seconds']:g}s" if row["io_seconds"] is not None else ""
            state = "started" if row["io_started"] else "unstarted (no phase=start)"
            text += f" (io probe{secs} timed out, {state}"
            if row["mem_pressure"] is not None:
                text += f", mem_psi {row['mem_pressure']:g}"
            if row["io_pressure"] is not None:
                text += f", io_psi {row['io_pressure']:g}"
            text += ")"
        return text

    parts = []
    if trips:
        parts.append(f"{len(trips)} containment trip(s) in 24 h: " + "; ".join(describe(r) for r in trips))
    if unstarted:
        parts.append(f"{len(unstarted)} unstarted io-probe timeout receipt(s) in 24 h: "
                     + "; ".join(describe(r) for r in unstarted))
    oldest = min(r["at"] for r in trips + unstarted)
    age = now - oldest
    return 2, ["RED: " + "; ".join(parts) + f"; oldest {age:.0f}s ago"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default=str(DEFAULT_STATE),
                        help="containment state directory (default /var/lib/mishe-containment)")
    parser.add_argument("--now", type=float, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    rows, error = load_state(Path(args.state))
    if error is not None:
        print(f"UNKNOWN: {error}")
        return 3
    code, lines = evaluate(rows, args.now if args.now is not None else time.time())
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

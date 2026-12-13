#!/usr/bin/env python3
"""Detect fsync stalls on /var/tmp, the containment guard's I/O probe filesystem.

The host guard runs a create/write/flush/fsync/read probe in /var/tmp with a five
second command timeout. This check consumes the independent one-second dual probe
for the same directory. It stays RED for 24 hours after any >=5 s sample, including
the 2026-12-13 timeout whose guard receipt outlived its own probe process.

Exit status:
  0  fresh /var/tmp probe history has no >=5 s sample in 24 h
  2  a /var/tmp probe took >=5 s in 24 h
  3  no readable or fresh /var/tmp probe history
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import time
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("root_fs_stall", Path(__file__).with_name("root-fs-stall.py"))
stall = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(stall)

TARGET = "vartmp"
WINDOW_S = 86400.0
STALE_S = 300.0
STALL_S = 5.0


def evaluate(records: list[dict], now: float) -> tuple[int, list[str]]:
    seen = [r for r in records if r.get("dir") == TARGET and isinstance(r.get("at"), (int, float))]
    if not seen:
        return 3, ["no /var/tmp probe records"]
    newest = max(r["at"] for r in seen)
    if now - newest > STALE_S:
        return 3, [f"/var/tmp probe log is stale: newest record {now - newest:.0f}s old (limit {STALE_S:.0f}s)"]
    stalls = [r for r in seen if r.get("event") == "slow" and now - r["at"] <= WINDOW_S
              and (r.get("total") or 0) >= STALL_S]
    if not stalls:
        return 0, [f"/var/tmp probe fresh ({now - newest:.0f}s), no fsync-path stall >= {STALL_S:g}s in 24 h"]
    eps = stall.episodes(stalls)
    worst = max(stalls, key=lambda r: r.get("fsync", r.get("total", 0)) or 0)
    latest = max(stalls, key=lambda r: r["at"])
    fsync = worst.get("fsync")
    fsync_detail = f", worst fsync {fsync:g}s" if isinstance(fsync, (int, float)) else ""
    return 2, [f"{len(eps)} /var/tmp stall episode(s) >= {STALL_S:g}s in 24 h ({len(stalls)} probe reports); "
               f"worst total {worst['total']:g}s{fsync_detail}; most recent {now - latest['at']:.0f}s ago"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    parser.add_argument("--live-log", default=stall.LIVE_LOG)
    args = parser.parse_args(argv)
    paths = [Path(args.live_log), Path(args.home) / "operator" / "dual-probe.jsonl"]
    records = stall.load(paths, source=os.path.realpath(args.home), target=TARGET)
    code, lines = evaluate(records, time.time())
    print({0: "OK", 2: "FAIL", 3: "UNKNOWN"}[code] + ": " + "; ".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

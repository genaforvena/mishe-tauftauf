#!/usr/bin/env python3
"""Detect >5 s stalls on /var/tmp, the containment guard's I/O probe filesystem.

The host guard runs a create/write/flush/fsync/read probe in /var/tmp with a five
second command timeout. This check consumes the independent one-second dual probe
for the same directory. It stays RED for 24 hours after any >=5 s sample, including
the 2026-12-13 timeout whose guard receipt outlived its own probe process.

The guard trips on the whole probe, not only its fsync, so a create/clone or unlink
stall is as much a trip risk as an fsync one. The FAIL line names the operation
that dominated the worst sample (op phase, and the stalled probe's io_psi beside
it): a high io_psi points at device latency, a near-zero one at a local dentry or
metadata cost that a slower fsync would not show.

Reports are attributed where the probe stamped them. Plants share one /dev/shm
log, and a probe script that predates the source stamp writes untagged rows, so
the line says how many reports are untagged and the worst tagged one: on
2026-12-13 3 of 4 episodes' worst samples came from the untagged writer
(nginx2root's copy) and only one episode from this plant's own probe. Untagged
rows still time the same /var/tmp device, so they still count toward RED.

The probe also times /mnt/mishe-scratch, and that directory is the same nvme1n1p1
partition as /var/tmp. Coincidence is tiered by the peer interval, not its start:
a scratch probe of stall length (>=5 s) overlapping a /var/tmp stall is the shared
disk waiting; a shorter scratch slow probe (the log marks any probe >=0.3 s "slow")
overlapping by >=1 s is partial corroboration only, and a 0.3 s scratch blip near
a 6 s /var/tmp stall says nothing. It stays RED either way: the containment guard probes
/var/tmp and trips on the wait whatever queued it (2026-12-13: 4-6 s stalls with
io_psi 43-61 while swap direct-reclaim counters climbed).

Swap samples carry no dir tag and come from the same probe process, so the verdict
also differences them across the stall span (root-fs-stall's stall_span_swap). On
2026-12-13 02:05Z the guard tripped (its /var/tmp probe timed out after 5.21 s) and
the containment latch killed the probe; its swap rows stop 2 s before the worst
stall and resume 5 min after, so that episode reads "unmeasured" rather than
"no swap". The 02:15Z episode, bracketed 1 s either side, showed swap-out 0 but
pgscan_direct +30.4M pages and a 146 MiB growth of /mnt/mishe-scratch/swap.img
just before: reclaim I/O to a swapfile on the same disk.

The FAIL line also names any containment trip stamped inside a stall's span, with
its reason, so the reader can tell a guard stop from a plain slow disk. It is
annotation only: the exit code stays RED either way. "host filesystem probe
unavailable" is the most common trip reason on this host (28 of 101 archives), so
an unnamed trip there leaves the cause to be rediscovered by hand each time.

Exit status:
  0  fresh /var/tmp probe history has no >=5 s sample in 24 h
  2  a /var/tmp probe took >=5 s in 24 h
  3  no readable or fresh /var/tmp probe history
"""
from __future__ import annotations

import argparse
import importlib.util
import json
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
OPS = ("create", "write", "fsync", "unlink")
"""Probe phases, in the order the probe runs them. 'op' is the one that took the most time."""
PEER = "scratch"
"""The other probe directory on the same disk; its stalls corroborate a shared-disk wait."""
PEER_DELTA_S = 2.0
"""Matches EPISODE_CLUSTER_S: one host-wide cliff reports within milliseconds from both probes."""
CONTAINMENT_STATE = Path("/var/lib/mishe-containment")
"""The host guard's state directory: the live latch and one archive per past trip."""


def containment_trips(state: Path, start: float, end: float) -> list[tuple[float, str]]:
    """(epoch seconds, reason) for each trip stamped inside [start, end], oldest first.

    A trip stops mishe-plants.slice with cgroup.kill, so it is the likely end of a stall
    that straddles it. Read-only and optional: a missing directory or an unreadable or
    malformed record is skipped, never guessed, and never changes the exit code.
    """
    trips = []
    paths = [state / "tripped"] if (state / "tripped").is_file() else []
    try:
        paths += sorted(state.glob("tripped-*.json"))
    except OSError:
        pass
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        at = record.get("at") if isinstance(record, dict) else None
        if isinstance(at, (int, float)) and not isinstance(at, bool) and start <= at <= end:
            reason = record.get("reason")
            trips.append((float(at), reason if isinstance(reason, str) and reason else "guard tripped"))
    trips.sort()
    return trips


def dominant_op(record: dict) -> tuple[str, float]:
    """The probe phase that consumed the sample, with its seconds.

    A sample's total also carries process setup and read, so the phases need not sum
    to it; when none is recorded the whole total is attributed to 'probe'. Ties keep
    the earlier phase in probe order, so a flat sample reads as its first cost.
    """
    timed = [(op, record[op]) for op in OPS
             if isinstance(record.get(op), (int, float)) and record[op] > 0]
    if not timed:
        return "probe", record.get("total") or 0.0
    op, seconds = max(timed, key=lambda kv: kv[1])
    return op, seconds


def evaluate(records: list[dict], now: float, *,
             containment_state: Path = CONTAINMENT_STATE) -> tuple[int, list[str]]:
    seen = [r for r in records if r.get("dir") == TARGET and isinstance(r.get("at"), (int, float))]
    if not seen:
        return 3, ["no /var/tmp probe records"]
    newest = max(r["at"] for r in seen)
    if now - newest > STALE_S:
        return 3, [f"/var/tmp probe log is stale: newest record {now - newest:.0f}s old (limit {STALE_S:.0f}s)"]
    stalls = [r for r in seen if r.get("event") == "slow" and now - r["at"] <= WINDOW_S
              and (r.get("total") or 0) >= STALL_S]
    if not stalls:
        return 0, [f"/var/tmp probe fresh ({now - newest:.0f}s), no stall >= {STALL_S:g}s in 24 h"]
    eps = stall.episodes(stalls)
    worst = max(stalls, key=lambda r: r.get("total") or 0)
    latest = max(stalls, key=lambda r: r["at"])
    op, seconds = dominant_op(worst)
    io = worst.get("psi_io")
    io_detail = f", io_psi {io:.2f}" if isinstance(io, (int, float)) else ""
    same_op = sum(1 for r in stalls if dominant_op(r)[0] == op)
    def overlap(a: dict, b: dict) -> float:
        lo = max(a["at"], b["at"])
        hi = min(a["at"] + (a.get("total") or 0), b["at"] + (b.get("total") or 0))
        return max(0.0, hi - lo)
    peers = [r for r in records if r.get("dir") == PEER and r.get("event") == "slow"
             and isinstance(r.get("at"), (int, float)) and now - r["at"] <= WINDOW_S]
    peers_full = [p for p in peers if (p.get("total") or 0) >= STALL_S]
    shared = sum(1 for r in stalls if any(overlap(r, p) > 0 for p in peers_full))
    partial = sum(1 for r in stalls if not any(overlap(r, p) > 0 for p in peers_full)
                  and any(overlap(r, p) >= 1.0 for p in peers))
    untagged = sum(1 for r in stalls if not r.get("source"))
    tagged_worst = max((r for r in stalls if r.get("source")), key=lambda r: r.get("total") or 0, default=None)
    attribution = ""
    if untagged:
        attribution = f"; {untagged}/{len(stalls)} untagged (a pre-stamp probe script)"
        if tagged_worst is not None:
            attribution += f", worst tagged {tagged_worst['total']:g}s"
    if shared:
        attribution += f"; {shared}/{len(stalls)} coincide with a {PEER} stall (shared disk, not /var/tmp-local)"
    if partial:
        attribution += (f"; {partial}/{len(stalls)} overlap a shorter {PEER} slow probe (>=1s, "
                        "below a full stall: partial corroboration only)")
    span_start = min(r["at"] for r in stalls)
    span_end = max(r["at"] + (r.get("total") or 0) for r in stalls)
    swap = stall.stall_span_swap(
        sorted((r for r in records if r.get("event") == "swap"
                and isinstance(r.get("at"), (int, float)) and r["at"] <= now),
               key=lambda r: r["at"]),
        span_start, span_end)[0]
    trips = containment_trips(containment_state, span_start, span_end)
    trip_note = ""
    if trips:
        trip_note = "; containment trip in a stall span: " + ", ".join(
            f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at))} ({reason})" for at, reason in trips)
    return 2, [f"{len(eps)} /var/tmp stall episode(s) >= {STALL_S:g}s in 24 h ({len(stalls)} probe reports); "
               f"worst total {worst['total']:g}s: {op} {seconds:g}s{io_detail} "
               f"({same_op}/{len(stalls)} reports {op}-dominant){attribution}; most recent {now - latest['at']:.0f}s ago"
               f"{swap}{trip_note}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    parser.add_argument("--live-log", default=stall.LIVE_LOG)
    args = parser.parse_args(argv)
    paths = [Path(args.live_log), Path(args.home) / "operator" / "dual-probe.jsonl"]
    # The swap rows carry no dir tag and load() keeps them only for its own root
    # target; load that once beside the two directories so a stall can be read
    # against swap, and dedupe the dir rows it shares with the target loads.
    records = {(r["at"], r["event"], r.get("source")): r for r in stall.load(
        paths, source=os.path.realpath(args.home), target=stall.TARGET)}
    for target in (TARGET, PEER):
        records.update({(r["at"], r["event"], r.get("source")): r for r in stall.load(
            paths, source=os.path.realpath(args.home), target=target)})
    records = list(records.values())
    code, lines = evaluate(records, time.time())
    print({0: "OK", 2: "FAIL", 3: "UNKNOWN"}[code] + ": " + "; ".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

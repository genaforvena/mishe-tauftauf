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

The check also folds in the guard's own probe receipts from
/var/lib/mishe-containment/{pressure,tripped}-*.json: a timed-out io probe
(``timed_out: true`` or >=5 s) whose stderr printed ``phase=start`` is a
/var/tmp stall even when the trip's cgroup.kill stopped the dual probe before it
could log one. Observed 2026-12-16: the 09:34Z and 10:47Z "host filesystem probe
unavailable" trips had 5.0 s io timeouts but no dual-probe slow row, so the
probe-only check omitted them and reported the most recent stall as the prior
afternoon's; that is why guard receipts are folded in. A timed-out probe with no
``phase=start`` marker never entered the
filesystem probe: the wait was fork/exec or CPU starvation, not a /var/tmp
stall, and it is excluded (and counted) whether the receipt is a pressure record
or a trip archive. 2026-12-21 19:28:10Z: the trip archive's io probe had empty
stderr and io_pressure 0.0; counting its own trip time as a stall also made the
trip appear "inside a stall span" circularly. Guard receipts are merged within
one episode and named separately in the FAIL line. The guard stamps its receipt
after the probe finishes (``record_pressure`` calls ``time.time()`` after
``observe``), while dual-probe rows are stamped at probe start. Each guard row is
therefore placed at ``at - total``: on 2026-12-26 17:29:54Z the dual probe logged
a 5.76 s /var/tmp stall and the guard timeout receipt was stamped at 17:30:00.12Z
for 5.21 s — the same stall. Clustering receipt completion times counted it as
two episodes.

The FAIL line also names any containment trip stamped inside one stall episode's
own span (not the global first-to-last span across separate episodes), with its
reason, so the reader can tell a guard stop from a plain slow disk. It is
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


def guard_io_stalls(state: Path, now: float) -> list[dict]:
    """>=5 s guard io-probe receipts from the containment state directory, as stall rows.

    The guard's own five-second timeout is often the first /var/tmp stall seen: the trip's
    cgroup.kill stops the independent dual probe before it can log a slow row, so the
    dual-probe log alone misses the 2026-12-16 09:34Z and 10:47Z trips. Pressure receipts
    (``pressure-*.json``) and trip archives (``tripped-*.json``) both carry
    ``observation.probes.io`` with ``seconds`` and ``timed_out``. A timeout with a short
    recorded elapsed time still means the five-second limit fired, so the row's total is
    floored at STALL_S. A timed-out receipt whose probe never printed its
    ``phase=start`` marker is excluded, pressure and trip archives alike: the child never
    entered the filesystem probe, so the wait was process startup/fork/CPU starvation,
    not a /var/tmp stall. ``Popen.communicate(timeout=...)`` captures flushed stderr
    before raising TimeoutExpired, so an entered probe killed by the guard still carries
    the marker. Records within one episode cluster are merged, keeping the longest.
    """
    receipts: list[dict] = []
    excluded_unstarted: list[str] = []
    try:
        paths = list(state.glob("pressure-*.json")) + list(state.glob("tripped-*.json"))
    except OSError:
        paths = []
    for path in sorted(paths, key=lambda item: item.name):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        at = record.get("at")
        if not isinstance(at, (int, float)) or isinstance(at, bool) or at > now or now - at > WINDOW_S:
            continue
        observation = record.get("observation")
        if not isinstance(observation, dict):
            continue
        probes = observation.get("probes")
        io = probes.get("io") if isinstance(probes, dict) else None
        if not isinstance(io, dict):
            continue
        timed_out = io.get("timed_out") is True
        seconds = io.get("seconds")
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
            seconds = STALL_S if timed_out else 0.0
        if not timed_out and seconds < STALL_S:
            continue
        total = max(float(seconds), STALL_S) if timed_out else float(seconds)
        if timed_out:
            # The probe's first statement prints phase=start (flushed) before it touches
            # /var/tmp, and communicate(timeout=...) retains flushed stderr in
            # TimeoutExpired even when the guard then kills the process group. An empty
            # stderr therefore means the child never executed — fork/exec or CPU
            # starvation, not a filesystem probe wait. 2026-12-21 15:47Z: io timed out at
            # 5.007 s with empty stderr, io_pressure 0, while CPU was 100% bound; 19:28Z:
            # the trip archive had the same shape. Both pressure and trip receipts are
            # excluded; counting the trip's own timestamp also made it appear "inside a
            # stall span" only because it had been added as a stall row.
            entered = "phase=start" in (io.get("stderr") or "")
            if not entered:
                excluded_unstarted.append(path.name)
                continue
        # The receipt is stamped when the bounded probe finished; store its start so the
        # span (at..at+total) and episode clustering match dual-probe slow rows.
        row = {"dir": TARGET, "at": float(at) - total, "event": "slow", "total": total,
               "guard_io_probe": True, "timed_out": timed_out}
        io_pressure = observation.get("io_pressure")
        if isinstance(io_pressure, (int, float)) and not isinstance(io_pressure, bool):
            row["psi_io"] = io_pressure
        receipts.append(row)
    merged: list[dict] = []
    for row in sorted(receipts, key=lambda item: item["at"]):
        if merged and row["at"] - merged[-1]["at"] <= 2.0:
            if row["total"] > merged[-1]["total"]:
                merged[-1] = row
            continue
        merged.append(row)
    return merged, excluded_unstarted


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
    probe_stalls = [r for r in seen if r.get("event") == "slow" and now - r["at"] <= WINDOW_S
                    and (r.get("total") or 0) >= STALL_S]
    guard_stalls, excluded_unstarted = guard_io_stalls(containment_state, now)
    stalls = probe_stalls + guard_stalls
    stale = now - newest > STALE_S
    # A stale log only makes the list incomplete toward the present; every stall already written
    # is still readable, so a stale read with one keeps RED instead of dropping to UNKNOWN. The
    # long fsync block that delays the probe's next write is the same event this check watches.
    if stale and not stalls:
        return 3, [f"/var/tmp probe log is stale: newest record {now - newest:.0f}s old (limit {STALE_S:.0f}s)"]
    stale_note = ""
    if stale:
        stale_note = (f"; probe log stale at this read: newest record {now - newest:.0f}s old "
                      f"(limit {STALE_S:.0f}s), so newer stalls may be missing")
    excluded_note = ""
    if excluded_unstarted:
        excluded_note = (f"; excluded {len(excluded_unstarted)} guard io-probe timeout(s) whose "
                         "probe never printed phase=start (fork/exec or CPU starvation, not /var/tmp)")
    if not stalls:
        return 0, [f"/var/tmp probe fresh ({now - newest:.0f}s), no stall >= {STALL_S:g}s in 24 h"
                   f"{excluded_note}"]
    eps = stall.episodes(stalls)
    worst = max(stalls, key=lambda r: r.get("total") or 0)
    latest = max(stalls, key=lambda r: r["at"])
    op, seconds = dominant_op(worst)
    io = worst.get("psi_io")
    io_detail = f", io_psi {io:.2f}" if isinstance(io, (int, float)) else ""
    material = probe_stalls or stalls
    same_op = sum(1 for r in material if dominant_op(r)[0] == op)
    def overlap(a: dict, b: dict) -> float:
        lo = max(a["at"], b["at"])
        hi = min(a["at"] + (a.get("total") or 0), b["at"] + (b.get("total") or 0))
        return max(0.0, hi - lo)
    peers = [r for r in records if r.get("dir") == PEER and r.get("event") == "slow"
             and isinstance(r.get("at"), (int, float)) and now - r["at"] <= WINDOW_S]
    peers_full = [p for p in peers if (p.get("total") or 0) >= STALL_S]
    shared = sum(1 for r in material if any(overlap(r, p) > 0 for p in peers_full))
    partial = sum(1 for r in material if not any(overlap(r, p) > 0 for p in peers_full)
                  and any(overlap(r, p) >= 1.0 for p in peers))
    probe_only = probe_stalls
    untagged = sum(1 for r in probe_only if not r.get("source"))
    tagged_worst = max((r for r in probe_only if r.get("source")), key=lambda r: r.get("total") or 0, default=None)
    attribution = ""
    if untagged:
        attribution = f"; {untagged}/{len(stalls)} untagged (a pre-stamp probe script)"
        if tagged_worst is not None:
            attribution += f", worst tagged {tagged_worst['total']:g}s"
    if shared:
        attribution += f"; {shared}/{len(material)} coincide with a {PEER} stall (shared disk, not /var/tmp-local)"
    if partial:
        attribution += (f"; {partial}/{len(material)} overlap a shorter {PEER} slow probe (>=1s, "
                        "below a full stall: partial corroboration only)")
    if guard_stalls:
        timed_out = sum(1 for r in guard_stalls if r.get("timed_out"))
        attribution += (f"; {len(guard_stalls)} guard io-probe stall receipt(s) "
                        f"({timed_out} timeout) from pressure/trip records")
    eps = stall.episodes(stalls)
    # A trip is named only when it falls inside one episode's own span. Taking the
    # global min-start..max-end across episodes labelled the 2026-12-26 01:55:26Z trip
    # "in a stall span" although the nearest episode ended at 01:54:06Z and the next
    # began at 02:24:27Z: the annotation then asserted a guard-stop/stall coincidence
    # that did not exist and hid that the trip was a separate unstarted io timeout.
    trips: dict[tuple[float, str], None] = {}
    for ep in eps:
        ep_start = min(r["at"] for r in ep)
        ep_end = max(r["at"] + (r.get("total") or 0) for r in ep)
        for at, reason in containment_trips(containment_state, ep_start, ep_end):
            trips[(at, reason)] = None
    trips = sorted(trips)
    swap = stall.stall_span_swap_summed(
        sorted((r for r in records if r.get("event") == "swap"
                and isinstance(r.get("at"), (int, float)) and r["at"] <= now),
               key=lambda r: r["at"]),
        [(min(r["at"] for r in ep), max(r["at"] + (r.get("total") or 0) for r in ep)) for ep in eps])
    trip_note = ""
    if trips:
        trip_note = "; containment trip in a stall span: " + ", ".join(
            f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at))} ({reason})" for at, reason in trips)
    latest_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(latest["at"]))
    clears_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(latest["at"] + WINDOW_S))
    return 2, [f"{len(eps)} /var/tmp stall episode(s) >= {STALL_S:g}s in 24 h ({len(stalls)} probe reports); "
               f"worst total {worst['total']:g}s: {op} {seconds:g}s{io_detail} "
               f"({same_op}/{len(material)} reports {op}-dominant){attribution}; most recent {latest_at} "
               f"({now - latest['at']:.0f}s ago; window clears {clears_at})"
               f"{swap}{trip_note}{stale_note}{excluded_note}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    parser.add_argument("--live-log", default=stall.LIVE_LOG)
    args = parser.parse_args(argv)
    paths = [Path(args.live_log), Path(args.home) / "operator" / "dual-probe.jsonl"]
    # The swap rows carry no dir tag and load_many keeps them for the root target,
    # beside the two probe directories, so a stall can be read against swap.
    records = stall.load_many(
        paths, source=os.path.realpath(args.home), targets=(stall.TARGET, TARGET, PEER))
    code, lines = evaluate(records, time.time())
    print({0: "OK", 2: "FAIL", 3: "UNKNOWN"}[code] + ": " + "; ".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

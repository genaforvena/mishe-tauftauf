"""Bounded page-cache reclaim for the plants slice: gated ``memory.reclaim`` writes.

The plants slice (``memory.high`` 16 GiB) thrashes at its high watermark mostly
on stale file cache held by long-lived panes, not on wake working sets
(measured 2026-12-16 01:49Z: file 8 GiB vs anon 4.8 GiB at 15.8 GiB current;
two bounded ``echo 4G > memory.reclaim`` writes each reclaimed ~4 GiB in ~2 s
with no new ``max``/OOM event and no limit changed).

This duty runs every 300 s and writes to ``memory.reclaim`` only when both gates
hold: the slice is ``mishe-plants.slice`` and ``memory.current`` is above 85% of a
finite ``memory.high``. The write never asks to reclaim below half of
``memory.high``: up to 2 GiB when slice memory PSI is calm (``some`` avg10 and
avg60 both below 1.0), or a bounded 256 MiB chunk when PSI is hot, instead of
skipping and leaving the slice pinned at ``memory.high``. It changes no limit;
stopping the duty is the whole undo. Unreadable inputs are reported, never
treated as calm.

Detector: after a write the run prints current before/after and the delta of
``memory.events.local high``, plus the file-cache refault rate since the previous
run (``workingset_refault_file``, persisted under ``discovery/``). A write still
blocked after ``WRITE_TIMEOUT_S`` is reported as a request with unknown
``current_after`` and exits 0 (the request was issued; partial reclaim is
safe), so the 30 s duty watchdog does not kill it and trip OnFailure. The high counter
is expected to keep growing while the slice sits at its watermark: observed
2026-12-16, writes reclaimed 2.1-2.7 GiB but the panes refilled the cache and
the slice was back at high within ~2 minutes, so a rising high counter is not
by itself a reclaim failure. What would make the write pointless is a refault
rate as high as the reclaim rate; the rate is reported, not yet gated on,
because no measured threshold separates useful from churning reclaim. The
``memory.events.local high`` counter is also sampled every run and its delta rate
reported beside the refault rate (not gated on): the kernel holds
``memory.current`` just below the watermark while the slice is pinned, so a
point ``> 85%`` sample misses most pinned windows, while ``high`` keeps
counting crossings. Its interval rate names those windows for later calibration.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

from .slice_throttle import default_cgroup_root

SLICE = "mishe-plants.slice"
TRIGGER_FRACTION = 0.85
FLOOR_FRACTION = 0.50
PSI_CALM_MAX = 1.0
MAX_RECLAIM_BYTES = 2 * 1024 * 1024 * 1024
HOT_PSI_RECLAIM_BYTES = 256 * 1024 * 1024
"""Bounded reclaim written while slice-memory PSI is hot: a small 256 MiB
chunk instead of skipping; the 2 GiB write is kept when PSI is calm."""
STATE_NAME = "slice-memory-reclaim-prev.json"
MIN_GAP_SECONDS = 60.0
MAX_GAP_SECONDS = 900.0
# A memory.reclaim write is synchronous: the kernel does not return until it
# has reclaimed the requested bytes (or given up). Under the thrash this duty
# exists to calm, that can exceed the duty's 30 s watchdog (2026-12-16 09:32Z:
# the 09:31:51 run reached the write and was killed after 31.7 s, firing
# OnFailure). The write runs in a daemon thread and the duty reports a request
# still blocked past this budget instead of being killed mid-run; partial
# reclaim is safe and the next run reads the resulting current.
WRITE_TIMEOUT_S = 20.0


def _write_request(path: Path, payload: str) -> None:
    """Issue the reclaim request (separate function so tests can block it)."""
    path.write_text(payload)


def write_with_deadline(path: Path, payload: str, timeout: float = WRITE_TIMEOUT_S) -> tuple[str, str | None]:
    """Write ``payload`` to ``path``, waiting at most ``timeout`` seconds.

    Returns ``("ok", None)``, ``("timeout", None)`` when the kernel write is
    still blocked past the budget, or ``("error", message)`` on OSError.
    """
    outcome: dict[str, str | None] = {"status": "ok", "error": None}

    def target() -> None:
        try:
            _write_request(path, payload)
        except OSError as exc:
            outcome["status"] = "error"
            outcome["error"] = str(exc)

    worker = threading.Thread(target=target, name="memory-reclaim-write", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        return "timeout", None
    return outcome["status"] or "ok", outcome["error"]


def reclaim_decision(current: int | None, high: int | None,
                     psi_avg10: float | None, psi_avg60: float | None) -> tuple[bool, str, int]:
    """(write?, reason, bytes) from decoded readings; every unknown blocks."""
    if current is None or high is None:
        return False, "memory.current/memory.high unreadable", 0
    if psi_avg10 is None or psi_avg60 is None:
        return False, "memory.pressure unreadable", 0
    if current <= TRIGGER_FRACTION * high:
        return False, f"current {current} at or below {TRIGGER_FRACTION:.0%} of high {high}", 0
    if psi_avg10 >= PSI_CALM_MAX or psi_avg60 >= PSI_CALM_MAX:
        # Hot slice-memory PSI: the slice is pinned at memory.high and direct
        # reclaim/refault in allocating tasks drives 30-40x signal slowdown and
        # producer EngineTimeout bursts. Skipping the reclaim leaves it pinned
        # for the ~5.5-min duty cadence, so write a bounded small chunk instead
        # of skipping; the 2 GiB write is kept when PSI is calm.
        amount = min(HOT_PSI_RECLAIM_BYTES, current - int(FLOOR_FRACTION * high))
        if amount <= 0:
            return False, f"PSI hot but no headroom above floor (avg10={psi_avg10} avg60={psi_avg60})", 0
        return True, f"PSI hot (some avg10={psi_avg10} avg60={psi_avg60}); bounded reclaim {amount}", amount
    amount = min(MAX_RECLAIM_BYTES, current - int(FLOOR_FRACTION * high))
    if amount <= 0:
        return False, "no headroom above floor", 0
    return True, f"current {current} > {TRIGGER_FRACTION:.0%} of high {high}, PSI calm", amount


def _read_int(path: Path) -> int | None:
    """Non-negative integer body, or None (``max``/missing/garbled all block)."""
    try:
        text = path.read_text()
    except OSError:
        return None
    text = text.strip()
    return int(text) if text.isdigit() else None


def _read_psi_some(path: Path) -> tuple[float | None, float | None]:
    """(avg10, avg60) of the ``some`` line of memory.pressure; (None, None) when unreadable."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None, None
    for line in lines:
        parts = line.split()
        if parts[:1] == ["some"]:
            fields = dict(part.split("=", 1) for part in parts[1:] if "=" in part)
            try:
                return float(fields["avg10"]), float(fields["avg60"])
            except (KeyError, ValueError):
                return None, None
    return None, None


def _read_high_event(path: Path) -> int | None:
    """``high`` counter from memory.events.local; None when unreadable."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and parts[0] == "high" and parts[1].isdigit():
            return int(parts[1])
    return None


def _read_stat_counter(path: Path, name: str) -> int | None:
    """One ``memory.stat`` counter; None when unreadable or absent."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and parts[0] == name and parts[1].isdigit():
            return int(parts[1])
    return None


def refault_rate(previous: dict | None, refault_now: int | None, now: float) -> tuple[float | None, str]:
    """File-cache refaults per minute since the previous sample; (None, why) when unknown.

    ``previous`` holds ``at`` and ``workingset_refault_file``. A missing baseline,
    a counter that went backwards (epoch change) or a stale/too-recent gap is
    UNKNOWN, never zero.
    """
    if refault_now is None:
        return None, "workingset_refault_file unreadable"
    if not isinstance(previous, dict) or "at" not in previous or "workingset_refault_file" not in previous:
        return None, "no refault baseline yet"
    elapsed = now - float(previous["at"])
    if elapsed < MIN_GAP_SECONDS:
        return None, f"baseline too recent ({elapsed:.0f}s)"
    if elapsed > MAX_GAP_SECONDS:
        return None, f"baseline stale ({elapsed:.0f}s)"
    delta = refault_now - int(previous["workingset_refault_file"])
    if delta < 0:
        return None, "refault counter reset"
    return delta / (elapsed / 60.0), f"{delta} refaults in {elapsed:.0f}s"


def high_event_rate(previous: dict | None, high_now: int | None, now: float) -> tuple[float | None, str]:
    """``memory.events.local high`` events per minute since the previous sample; (None, why) when unknown.

    Same baseline validity as ``refault_rate``: a missing key, a counter that
    went backwards or a stale/too-recent gap is UNKNOWN, never zero. ``high``
    crosses the watermark exactly when the slice is pinned there, so its
    interval delta sees pinned windows that an instantaneous ``memory.current``
    sample misses; reported only, not gated on.
    """
    if high_now is None:
        return None, "memory.events.local high unreadable"
    if not isinstance(previous, dict) or "at" not in previous or "memory_events_local_high" not in previous:
        return None, "no high-event baseline yet"
    elapsed = now - float(previous["at"])
    if elapsed < MIN_GAP_SECONDS:
        return None, f"baseline too recent ({elapsed:.0f}s)"
    if elapsed > MAX_GAP_SECONDS:
        return None, f"baseline stale ({elapsed:.0f}s)"
    delta = high_now - int(previous["memory_events_local_high"])
    if delta < 0:
        return None, "high-event counter reset"
    return delta / (elapsed / 60.0), f"{delta} high events in {elapsed:.0f}s"


def read_baseline(path: Path) -> dict:
    """Persisted previous sample; an empty dict when missing or malformed."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def run_reclaim(cgroup_root: Path, slice_name: str = SLICE, *, write: bool = True,
                state_path: Path | None = None, now: float | None = None) -> dict:
    """One gated reclaim attempt on ``slice_name`` under ``cgroup_root``; returns the record.

    When ``state_path`` is given the file-cache refault rate since the previous
    run is reported (and the new sample persisted), so the log shows whether the
    panes are re-reading what reclaim dropped. It never gates the write: no
    measured threshold separates useful from churning reclaim yet.
    """
    base = cgroup_root / slice_name
    now = time.time() if now is None else now
    current = _read_int(base / "memory.current")
    high = _read_int(base / "memory.high")
    psi10, psi60 = _read_psi_some(base / "memory.pressure")
    high_before = _read_high_event(base / "memory.events.local")
    refault_now = _read_stat_counter(base / "memory.stat", "workingset_refault_file")
    previous = read_baseline(state_path) if state_path is not None else {}
    rate, rate_note = refault_rate(previous if state_path is not None else None, refault_now, now)
    high_rate, high_rate_note = high_event_rate(
        previous if state_path is not None else None, high_before, now)
    # A dry run reports the rates but never advances the baseline: advancing
    # it would move the next real run's window, and its own help promises no
    # write. Both cumulative counters are sampled together on every real run
    # (not only writes), so the high-event rate covers skipped pinned windows.
    if state_path is not None and write and (refault_now is not None or high_before is not None):
        baseline = {"at": now}
        if refault_now is not None:
            baseline["workingset_refault_file"] = refault_now
        if high_before is not None:
            baseline["memory_events_local_high"] = high_before
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(baseline, sort_keys=True))
        except OSError:
            rate, rate_note = None, "refault baseline unwritable"
            high_rate, high_rate_note = None, "high-event baseline unwritable"
    ok, reason, amount = reclaim_decision(current, high, psi10, psi60)
    record = {"slice": slice_name, "current_before": current, "high": high,
              "psi_some_avg10": psi10, "psi_some_avg60": psi60,
              "events_high_before": high_before, "write": False, "amount": 0,
              "current_after": None, "events_high_after": None,
              "refault_per_min": None if rate is None else round(rate),
              "refault_note": rate_note,
              "events_high_per_min": None if high_rate is None else round(high_rate),
              "events_high_note": high_rate_note, "reason": reason}
    if not ok:
        return record
    record["amount"] = amount
    if not write:
        record["reason"] = f"would reclaim {amount} bytes ({reason})"
        return record
    try:
        outcome, error = write_with_deadline(base / "memory.reclaim", f"{amount}\n",
                                             timeout=WRITE_TIMEOUT_S)
    except OSError as exc:
        outcome, error = "error", str(exc)
    if outcome == "error":
        record["reason"] = f"{reason}; memory.reclaim write failed: {error}"
        record["error"] = error
        return record
    record["write"] = True
    if outcome == "timeout":
        record["write_timeout"] = True
        record["reason"] = (f"requested {amount} bytes ({reason}); write still blocked after "
                            f"{WRITE_TIMEOUT_S:g}s, current_after unknown")
        return record
    current_after = _read_int(base / "memory.current")
    events_after = _read_high_event(base / "memory.events.local")
    record["current_after"] = current_after
    record["events_high_after"] = events_after
    if current_after is not None and current is not None:
        record["reclaimed"] = current - current_after
    delta = events_after - high_before if events_after is not None and high_before is not None else None
    record["reason"] = (f"wrote {amount} bytes ({reason}); "
                        f"reclaimed={record.get('reclaimed')} events_high_delta={delta}")
    return record


def main(argv: list[str] | None = None) -> int:
    """Duty entry point: one gated reclaim attempt, printed for the signal detail.

    Exit 0 when the gate was evaluated (written or correctly skipped); exit 1
    only when a permitted write itself failed, so the duty ages to UNKNOWN
    instead of claiming a reclaim that did not happen.
    """
    parser = argparse.ArgumentParser(prog="python3 -m mishe_tauftauf.slice_memory_reclaim")
    parser.add_argument("--slice", default=SLICE)
    parser.add_argument("--cgroup-root", type=Path, default=None)
    parser.add_argument("--state", type=Path, default=None,
                        help=f"refault baseline file (default: $MISHE_SEED_HOME/discovery/{STATE_NAME})")
    parser.add_argument("--dry-run", action="store_true", help="evaluate the gate, write nothing")
    args = parser.parse_args(argv)
    state = args.state
    if state is None and os.environ.get("MISHE_SEED_HOME"):
        state = Path(os.environ["MISHE_SEED_HOME"]) / "discovery" / STATE_NAME
    record = run_reclaim(args.cgroup_root or default_cgroup_root(), args.slice,
                         write=not args.dry_run, state_path=state)
    print(f"{record['slice']} reclaim: {record['reason']}; "
          f"refault_per_min={record['refault_per_min']} ({record['refault_note']}); "
          f"events_high_per_min={record['events_high_per_min']} ({record['events_high_note']})")
    return 1 if "error" in record else 0


if __name__ == "__main__":
    sys.exit(main())

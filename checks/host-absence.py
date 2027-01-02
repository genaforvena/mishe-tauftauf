#!/usr/bin/env python3
"""Detector: the host was absent (powered off, crashed or suspended) for too long.

On 2027-01-01 the host was turned off with a short power-key press at 00:38:02Z
and booted again at 03:29:37Z — a 2 h 51 min gap. The delivery cadence had no
run between 00:37:49Z and 03:34:40Z, one promotion waited 3.6 h end to end, and
nobody read the outage until genome split delivery times at 06:30Z. A detector
that reads the journal's boot list makes the gap immediately visible on the
first check after boot.

Evidence read (read-only):

* `journalctl --list-boots --output=json --no-pager`: the current boot's first
  journal entry and the previous boot's last journal entry. Their difference is
  the observed host absence (the kernel's boot timestamp precedes the first
  journal entry by a couple of seconds, so the gap is an undercount by that
  margin, not an overcount).
* `journalctl -b <previous-index> -n 200 -o cat`: the previous boot's tail, used
  only to say whether it ended in a clean poweroff/reboot or has no clean
  shutdown record (crash, power loss, or journal cut).
* `CLOCK_BOOTTIME - CLOCK_MONOTONIC`: the cumulative time this boot has spent
  suspended (boottime counts suspend, monotonic does not). A suspend keeps the
  same boot, so the boot list alone can never see it. The increase since the
  previous check is written to `SITE_HOME/recovery/host-absence-suspend.json`
  (boot id, cumulative total, last long gap and when the resume was observed);
  an increase over the bound is RED and stays RED for the window like a boot
  gap. Missing suspend evidence (no CLOCK_BOOTTIME) is UNKNOWN, never GREEN.

Exit status:
  0  no host absence longer than --max-gap-seconds within the recent window, or
     the last long absence is older than the window
  2  a host absence longer than --max-gap-seconds whose resume is within the
     window (any boot transition, so a later reboot does not hide it; or a
     suspend increase between checks)
  3  the boot list cannot be read or holds no earlier boot (absence is not
     measurable), or suspend time cannot be measured; never GREEN on missing
     evidence
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

WINDOW_S = 86400.0
MAX_GAP_SECONDS = 600.0
TAIL_LINES = 200
STATE_NAME = "host-absence-suspend.json"


def _ts(value: object) -> float | None:
    """Microseconds since epoch from journal JSON, as seconds; None when malformed."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) / 1_000_000.0
    return None


def parse_boot_list(text: str) -> list[dict]:
    """Decode journalctl --list-boots --output=json output (one array or JSONL)."""
    text = text.strip()
    if not text:
        return []
    rows: list[object] = []
    try:
        decoded = json.loads(text)
    except ValueError:
        decoded = None
    if isinstance(decoded, list):
        rows = decoded
    elif isinstance(decoded, dict):
        rows = [decoded]
    else:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                return []
    boots: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        first = _ts(row.get("first_entry"))
        last = _ts(row.get("last_entry"))
        index = row.get("index")
        if first is None or last is None or not isinstance(index, int) or isinstance(index, bool):
            continue
        boots.append({"index": index, "first_entry": first, "last_entry": last,
                      "boot_id": row.get("boot_id") if isinstance(row.get("boot_id"), str) else ""})
    boots.sort(key=lambda b: b["first_entry"])
    return boots


def classify_tail(text: str) -> str:
    """How the previous boot ended, from its final journal lines."""
    lower = text.lower()
    if "poweroff.target" in lower or "systemd-poweroff" in lower or "system power off" in lower:
        return "clean poweroff"
    if "reboot.target" in lower or "systemd-reboot" in lower:
        return "clean reboot"
    if "shutdown.target" in lower or "journal stopped" in lower:
        return "clean shutdown"
    if not text.strip():
        return "tail unreadable"
    return "no clean shutdown record (crash or power loss)"


def recent_long_absence(boots: list[dict], now: float,
                        max_gap: float = MAX_GAP_SECONDS,
                        window: float = WINDOW_S) -> tuple[dict, dict] | None:
    """Most recent (previous, current) boot pair with an over-bound gap whose resume is still inside the window."""
    qualifying = [(prev, cur) for prev, cur in zip(boots, boots[1:])
                  if cur["first_entry"] - prev["last_entry"] > max_gap
                  and now - cur["first_entry"] <= window]
    return qualifying[-1] if qualifying else None


def evaluate(boots: list[dict], previous_tail: str, now: float,
             max_gap: float = MAX_GAP_SECONDS, window: float = WINDOW_S) -> tuple[int, list[str]]:
    if len(boots) < 2:
        return 3, ["host-absence: UNKNOWN: no earlier boot in the journal; host absence is not measurable"]
    pair = recent_long_absence(boots, now, max_gap, window)
    if pair is not None:
        prev, cur = pair
        gap = cur["first_entry"] - prev["last_entry"]
        ended = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(prev["last_entry"]))
        started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cur["first_entry"]))
        minutes = gap / 60.0
        ending = classify_tail(previous_tail)
        return 2, [f"host-absence: RED host absent {minutes:.1f} min between {ended} and {started}; previous boot ended: {ending}"]
    prev, cur = boots[-2], boots[-1]
    gap = cur["first_entry"] - prev["last_entry"]
    ended = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(prev["last_entry"]))
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cur["first_entry"]))
    minutes = gap / 60.0
    if gap <= max_gap:
        return 0, [f"host-absence: GREEN last absence {minutes:.1f} min between {ended} and {started} (bound {max_gap / 60.0:.0f} min)"]
    return 0, [f"host-absence: GREEN last absence {minutes:.1f} min between {ended} and {started} is older than {window / 3600.0:.0f} h"]


def _finite(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def suspend_seconds() -> float | None:
    """Cumulative seconds this boot spent suspended, or None when not measurable.

    Linux CLOCK_BOOTTIME includes suspend time while CLOCK_MONOTONIC does not, so
    their difference is the time this boot was suspended. Suspension keeps the
    same boot id, so journal boot transitions cannot observe it.
    """
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    if clock is None:
        return None
    try:
        total = time.clock_gettime(clock) - time.monotonic()
    except (OSError, ValueError):
        return None
    if not _finite(total):
        return None
    # Sampling the two clocks in sequence can read a few microseconds negative
    # when nothing was suspended; a real negative reading is not measurable.
    if total >= -1.0:
        return max(0.0, total)
    return None


def advance_suspend(state: object, total: float, boot_id: str, now: float,
                    max_gap: float = MAX_GAP_SECONDS,
                    window: float = WINDOW_S) -> tuple[dict | None, dict]:
    """Fold the current cumulative suspend total into the persisted state.

    Returns the most recent qualifying suspension still inside the window (or
    None) and the new state to persist. The increase since the last check is the
    suspension between those checks; on the first check of a boot the whole
    cumulative total is the increase, since boottime and monotonic both restart
    at boot. A long gap from the previous boot is carried over while it is inside
    the window, so a later reboot does not hide a suspension.
    """
    total = 0.0 if not _finite(total) else max(0.0, float(total))
    prev = state if isinstance(state, dict) else None
    prev_total = prev.get("suspend_total") if prev is not None else None
    prev_boot = prev.get("boot_id") if prev is not None else None
    new_boot = (isinstance(prev_boot, str) and bool(prev_boot) and bool(boot_id)
                and prev_boot != boot_id)
    if prev is None or not _finite(prev_total) or new_boot:
        delta = total
    elif total >= prev_total:
        delta = total - float(prev_total)
    else:
        delta = total  # counter reset without a visible boot id change: treat as fresh

    last_gap = prev.get("last_gap") if prev is not None else None
    last_end = prev.get("last_end") if prev is not None else None
    if not (_finite(last_gap) and _finite(last_end) and last_gap > max_gap
            and now - last_end <= window):
        last_gap = last_end = None
    if delta > max_gap:
        last_gap, last_end = delta, float(now)

    new_state = {"boot_id": boot_id or (prev_boot if isinstance(prev_boot, str) else ""),
                 "suspend_total": total}
    if last_gap is not None:
        new_state["last_gap"] = float(last_gap)
        new_state["last_end"] = float(last_end)
    event = {"gap": float(last_gap), "seen_at": float(last_end)} if last_gap is not None else None
    return event, new_state


def suspend_line(event: dict) -> str:
    minutes = event["gap"] / 60.0
    seen = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event["seen_at"]))
    return (f"host-absence: RED host suspended {minutes:.1f} min "
            f"(resume observed by {seen})")


def state_path(explicit: str | None) -> Path | None:
    if explicit:
        return Path(explicit)
    for var in ("MISHE_SEED_HOME", "MISHE_TAUFTAUF_HOME"):
        home = os.environ.get(var)
        if home:
            return Path(home) / "recovery" / STATE_NAME
    return None


def load_suspend_state(path: Path | None) -> dict | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_suspend_state(path: Path | None, state: dict) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        print(f"host-absence: note: suspend state not written: {exc}", file=sys.stderr)


def journal_boot_list() -> str:
    return subprocess.run(
        ["journalctl", "--list-boots", "--output=json", "--no-pager"],
        check=True, capture_output=True, text=True, timeout=15,
    ).stdout


def journal_prev_tail(index: int) -> str:
    return subprocess.run(
        ["journalctl", "-b", str(index), "-n", str(TAIL_LINES), "--no-pager", "-o", "cat"],
        check=True, capture_output=True, text=True, timeout=15,
    ).stdout


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--max-gap-seconds", type=float, default=MAX_GAP_SECONDS)
    p.add_argument("--boots-file", default=None, help="read boot list JSON from a file instead of journalctl")
    p.add_argument("--previous-tail-file", default=None, help="read previous boot tail from a file")
    p.add_argument("--suspend-state", default=None,
                   help="suspend state JSON file (default SITE_HOME/recovery/host-absence-suspend.json)")
    p.add_argument("--suspend-seconds", type=float, default=None,
                   help="cumulative suspend seconds to use instead of CLOCK_BOOTTIME (fixture)")
    args = p.parse_args()
    try:
        boots_text = (open(args.boots_file, encoding="utf-8").read()
                      if args.boots_file else journal_boot_list())
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"host-absence: UNKNOWN: boot list unreadable: {exc}")
        return 3
    boots = parse_boot_list(boots_text)
    if len(boots) < 2:
        print("host-absence: UNKNOWN: no earlier boot in the journal; host absence is not measurable")
        return 3
    now = time.time()
    pair = recent_long_absence(boots, now, args.max_gap_seconds)
    prev = pair[0] if pair is not None else boots[-2]
    try:
        tail = (open(args.previous_tail_file, encoding="utf-8").read()
                if args.previous_tail_file else journal_prev_tail(prev["index"]))
    except (OSError, subprocess.SubprocessError) as exc:
        tail = ""
        print(f"host-absence: note: previous boot tail unreadable: {exc}", file=sys.stderr)
    code, lines = evaluate(boots, tail, now, args.max_gap_seconds)

    total = args.suspend_seconds if args.suspend_seconds is not None else suspend_seconds()
    if total is None or not _finite(total) or total < 0:
        if code == 0:
            code = 3
            lines = ["host-absence: UNKNOWN: suspend time not measurable (CLOCK_BOOTTIME unavailable)"]
        else:
            lines.append("host-absence: note: suspend time not measurable (CLOCK_BOOTTIME unavailable)")
    else:
        path = state_path(args.suspend_state)
        event, new_state = advance_suspend(
            load_suspend_state(path), total, boots[-1].get("boot_id", ""), now,
            args.max_gap_seconds)
        save_suspend_state(path, new_state)
        if event is not None:
            if code == 2:
                lines.append(suspend_line(event))
            else:
                code = 2
                lines = [suspend_line(event)]

    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

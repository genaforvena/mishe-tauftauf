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

Exit status:
  0  no host absence longer than --max-gap-seconds within the recent window, or
     the last long absence is older than the window
  2  a host absence longer than --max-gap-seconds whose resume is within the
     window (any boot transition, so a later reboot does not hide it)
  3  the boot list cannot be read or holds no earlier boot (absence is not
     measurable), never GREEN on missing evidence
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

WINDOW_S = 86400.0
MAX_GAP_SECONDS = 600.0
TAIL_LINES = 200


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
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

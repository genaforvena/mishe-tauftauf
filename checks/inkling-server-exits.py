#!/usr/bin/env python3
"""Detector: the local Inkling server (inkling-server.service) exiting unexpectedly.

Observed 2026-11-29: inkling-server has Restart=no, so an exit leaves it to a revive path and NRestarts stays 0.
unit-restart-churn therefore cannot see it, and the failed-unit signals never fire because the unit is started
again within about 2 min. Two exits (01:21Z and 02:21Z, status=1) went unseen by any signal; the downstream symptom
was lost pub/system1 wakes. This check reads the unit's own journal for "Main process exited" lines with a
non-zero status inside a sliding window, so each exit is observed directly.

Exit status:
  0  no unexpected exit inside --window minutes (GREEN)
  2  at least one unexpected exit inside the window (RED), naming the count, the last exit time and, when the
     server log shows them, the CUDA out-of-memory lines plus the free VRAM and prefill peak measured just
     before each OOM
  3  undecidable: journalctl failed or reported a diagnostic without evidence of an exit (UNKNOWN)

Only stdlib is used. Read-only: it touches no unit and no file except its own output.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

UNIT = "inkling-server.service"
WINDOW_MINUTES = 60
SERVER_LOG = "/var/tmp/inkling2/server.log"
EXIT_RE = re.compile(r"Main process exited, code=(\w+), status=(\d+)")


def run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=30)


def unexpected_exits(journal_text: str):
    """Return the journal lines that report a non-zero main-process exit."""
    exits = []
    for line in journal_text.splitlines():
        match = EXIT_RE.search(line)
        if match and match.group(2) != "0":
            exits.append(line)
    return exits


def oom_count(log_tail: str) -> int:
    return sum(1 for line in log_tail.splitlines() if "CUDA out of memory" in line)

CUDA_FREE_RE = re.compile(r"(\d+(?:\.\d+)?)\s+MiB CUDA free")
PREFILL_PEAK_RE = re.compile(r"prefill workspace: chunk \d+, mapped \d+ MiB, peak (\d+) MiB")
OOM_LOOKBACK = 12


def oom_headroom(log_tail: str, lookback: int = OOM_LOOKBACK):
    """Free VRAM and prefill peak reported just before each OOM; (None, None) when unmeasured."""
    lines = log_tail.splitlines()
    free, peak = [], []
    for index, line in enumerate(lines):
        if "CUDA out of memory" not in line:
            continue
        window = lines[max(0, index - lookback):index]
        for entry in window:
            match = CUDA_FREE_RE.search(entry)
            if match:
                free.append(float(match.group(1)))
            match = PREFILL_PEAK_RE.search(entry)
            if match:
                peak.append(int(match.group(1)))
    return (int(min(free)) if free else None, max(peak) if peak else None)


def evaluate(journal_text: str, log_tail: str | None, window: int):
    """Pure function of its inputs: (exit code, report lines)."""
    exits = unexpected_exits(journal_text)
    if not exits:
        return 0, [f"{UNIT}: 0 unexpected exit(s) in {window} min"]
    last = exits[-1].split(" systemd[", 1)[0].strip()
    lines = [f"{UNIT}: {len(exits)} unexpected exit(s) in {window} min; last: {last}"]
    if log_tail is not None:
        detail = f"server log tail: {oom_count(log_tail)} 'CUDA out of memory' line(s)"
        free_mib, peak_mib = oom_headroom(log_tail)
        if free_mib is not None:
            detail += f"; lowest CUDA free before an OOM {free_mib} MiB"
        if peak_mib is not None:
            detail += f"; largest prefill peak before an OOM {peak_mib} MiB"
        lines.append(detail)
    return 2, lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--window", type=int, default=WINDOW_MINUTES, help="minutes to look back")
    parser.add_argument("--log", default=SERVER_LOG, help="server log whose tail names the cause")
    args = parser.parse_args(argv)
    res = run(["journalctl", "--user", "-u", UNIT, "--since", f"{args.window} min ago", "--no-pager"])
    diagnostic = res.stderr.strip()
    # Journalctl can exit 0 even when no journal files were available.
    if res.returncode != 0 or (diagnostic and not unexpected_exits(res.stdout)):
        detail = diagnostic or f"journalctl exited {res.returncode}"
        print(f"{UNIT}: cannot read journal: {detail}")
        return 3
    log_tail = None
    try:
        tail = run(["tail", "-n", "5000", args.log])
        # A missing or unreadable log leaves stdout empty; that is not "0 OOM lines".
        if tail.returncode == 0:
            log_tail = tail.stdout
    except (OSError, subprocess.SubprocessError):
        log_tail = None
    code, lines = evaluate(res.stdout, log_tail, args.window)
    if diagnostic:
        lines.append(f"journal diagnostic: {diagnostic}")
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Duty human-line-reached-steward: a human line the relay sent reached a mind.

human-inbound-relayed.py reads GREEN once a line is handed to `mishe wall dm`.
That says nothing about whether a mind can read it: a DM to a non-mind (the
operator) is relayed and then never addressed to anyone (see wall_text.addressed).
This check looks at what steward can actually read. For every human line in
voice-in.log that is older than the limit and newer than the window, it asks
`mishe wall show --owner steward` for an addressed entry carrying the line's
stamp (`[human TEXT|VOICE <stamp>]`). A line with no such entry is RED.

Honest limits:
- `wall show` lists only the last twelve addressed entries. If the list is full
  and a line is missing, the line may have scrolled out, so the result is
  UNKNOWN, never GREEN and never RED.
- Lines newer than the limit are not judged; the relay has not had its turn.

Modes:
  (default)   check the window and print the verdict

Exit: 0 GREEN (every judged human line reached steward, or none to judge),
      2 RED (a judged human line reached no addressed entry in a non-full window),
      3 UNKNOWN (log unreadable, wall show failed, or the inbox window is full).
"""
import argparse
import calendar
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\s+(TEXT|VOICE)\s+(.*)$")
MARK = re.compile(r"^\[human (TEXT|VOICE) (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\] ")
DM_HEADER = re.compile(r"^\d+ \S+: \[dm\] to=steward$")
LIMIT_MIN = 10
WINDOW_H = 2
INBOX_WINDOW = 12
SHOW_TIMEOUT_S = 60
DEFAULT_LOG = Path.home() / ".mesh" / "voice-in.log"


def parse_at(stamp):
    return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))


def human_lines(log_bytes, now):
    """(stamp, kind) of each well-formed human line in the window."""
    out = []
    for raw in log_bytes.splitlines():
        m = LINE.match(raw.decode("utf-8", "replace"))
        if not m:
            continue
        at = parse_at(m.group(1))
        if now - at > WINDOW_H * 3600:
            continue
        out.append((m.group(1), m.group(2), at))
    return out


def reached_stamps(show_text):
    """Stamps of human lines carried by an entry addressed to steward.

    `wall show` prints each addressed entry as a header line followed by its body;
    the relay puts the marker on the body's first line after the `[dm] to=steward`
    header. Only a marker that directly follows such a header counts.
    """
    stamps = set()
    lines = show_text.splitlines()
    for i, line in enumerate(lines[:-1]):
        if DM_HEADER.match(line.strip()):
            m = MARK.match(lines[i + 1])
            if m:
                stamps.add(m.group(2))
    return stamps


def inbox_entries(show_text):
    return sum(1 for line in show_text.splitlines() if DM_HEADER.match(line.strip()))


def main(argv=None, now=None, mishe_bin=None, runner=subprocess.run):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, default=DEFAULT_LOG)
    ap.add_argument("--limit", type=int, default=LIMIT_MIN, help="minutes before a line must have reached steward")
    a = ap.parse_args(argv)
    now = time.time() if now is None else now

    try:
        log_bytes = a.log.read_bytes()
    except OSError as exc:
        print(f"human-line-reached-steward: UNKNOWN log unreadable: {exc}", file=sys.stderr)
        return 3

    judged = [(s, k, at) for s, k, at in human_lines(log_bytes, now)
              if now - at > a.limit * 60]
    if not judged:
        print("human-line-reached-steward: GREEN no human line in the window is past the limit")
        return 0

    mishe_bin = mishe_bin or shutil.which("mishe")
    if not mishe_bin:
        print("human-line-reached-steward: UNKNOWN mishe CLI not on PATH", file=sys.stderr)
        return 3
    try:
        res = runner([mishe_bin, "wall", "show", "--owner", "steward"],
                     capture_output=True, text=True, timeout=SHOW_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"human-line-reached-steward: UNKNOWN wall show did not run: {exc}", file=sys.stderr)
        return 3
    if res.returncode != 0:
        print(f"human-line-reached-steward: UNKNOWN wall show failed: {res.stderr.strip()[:200]}", file=sys.stderr)
        return 3

    reached = reached_stamps(res.stdout)
    missing = [(s, k, at) for s, k, at in judged if s not in reached]
    if not missing:
        print(f"human-line-reached-steward: GREEN {len(judged)} human line(s) past {a.limit} min "
              "are addressed to steward")
        return 0
    if inbox_entries(res.stdout) >= INBOX_WINDOW:
        print(f"human-line-reached-steward: UNKNOWN {len(missing)} human line(s) not in steward's "
              f"inbox, but the {INBOX_WINDOW}-entry window is full, so they may have scrolled out",
              file=sys.stderr)
        return 3
    oldest = min(missing, key=lambda t: t[2])
    age = int((now - oldest[2]) / 60)
    print(f"human-line-reached-steward: RED {len(missing)} human line(s) reached no mind: "
          f"oldest {oldest[1]} {oldest[0]} ({age} min old); the relay handed them off but "
          "steward's addressed inbox has no entry carrying the stamp", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

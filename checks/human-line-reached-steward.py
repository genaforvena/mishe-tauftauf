#!/usr/bin/env python3
"""Duty human-line-reached-steward: a human line the relay sent reached a mind.

human-inbound-relayed.py reads GREEN once a line is handed to `mishe wall dm`.
That says nothing about whether a mind can read it: a DM to a non-mind (the
operator) is relayed and then never addressed to anyone (see wall_text.addressed).
This check looks at what steward can actually read. For every human line in
voice-in.log that is older than the limit and newer than the window, it asks
`mishe wall show --owner steward` for an addressed entry carrying the line's
complete relay marker (`[human TEXT|VOICE <stamp>] <text>`). A line with no
such entry is RED. Each tape entry can account for only one receive-log line.

Honest limits:
- `wall show` lists only the last twelve addressed entries. If the list is full
  and a line is missing, the check reads the raw tape tail. Only a tail that
  reaches back to the missing line can prove absence; otherwise UNKNOWN.
- Lines newer than the limit are not judged; the relay has not had its turn.

Modes:
  (default)   check the window and print the verdict

When the 12-entry window is full, the check reads the last TAIL_BYTES of the raw
chat tape (--tape) and judges from there, if the tail reaches back to the line.

mesh-voice-rx is the unit that hears the operator over Telegram. When it is not
active, no new lines arrive and this check would read GREEN on silence, so an
inactive unit is RED. A probe that cannot run is UNKNOWN.

Exit: 0 GREEN (every judged human line reached steward, or none to judge),
      2 RED (a judged human line reached no addressed entry in a non-full window,
        or mesh-voice-rx is not active),
      3 UNKNOWN (log unreadable, wall show failed, the inbox window is full, or
        the voice-rx state cannot be read).
"""
import argparse
import calendar
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\s+(TEXT|VOICE)\s+(.*)$")
MARK = re.compile(r"^\[human (TEXT|VOICE) (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\] ")
DM_HEADER = re.compile(r"^(\d+) \S+: \[dm\] to=steward$")
LIMIT_MIN = 10
WINDOW_H = 2
INBOX_WINDOW = 12
SHOW_TIMEOUT_S = 60
DEFAULT_LOG = Path.home() / ".mesh" / "voice-in.log"
DEFAULT_TAPE = Path(os.environ.get("MISHE_TAUFTAUF_HOME", str(Path.home() / "mishe-tauftauf" / ".mishe-tauftauf"))) / "chat.log"


def parse_at(stamp):
    return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))


def human_lines(log_bytes, now):
    """(stamp, kind, receipt time, relay marker) for each line in the window."""
    out = []
    for raw in log_bytes.splitlines():
        m = LINE.match(raw.decode("utf-8", "replace"))
        if not m:
            continue
        stamp, kind, text = m.groups()
        at = parse_at(stamp)
        if now - at > WINDOW_H * 3600:
            continue
        out.append((stamp, kind, at, f"[human {kind} {stamp}] {text}"))
    return out


def inbox_messages(show_text):
    """First body lines of steward DMs, keyed by their tape sequence.

    `wall show` can print the same DM in both addressed messages and recent chat.
    """
    messages = {}
    lines = show_text.splitlines()
    for i, line in enumerate(lines[:-1]):
        header = DM_HEADER.match(line.strip())
        if header:
            messages[header.group(1)] = lines[i + 1]
    return messages


def missing_lines(judged, reached):
    available = reached.copy()
    missing = []
    for line in judged:
        marker = line[3]
        if available[marker] > 0:
            available[marker] -= 1
        else:
            missing.append(line)
    return missing


TAPE_HEADER = re.compile(r"^v1 \d+ (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")
TAPE_BODY = re.compile(r"^ {4}\| ?(.*)$")
TAIL_BYTES = 8 * 1024 * 1024


def tape_reached(tape_text):
    """(relay marker counts, first_at) read from raw chat.log tape text.

    Records are `v1 <seq> <stamp> <source> ::` followed by body lines prefixed
    `    | `. Only the first two body lines can supply the DM address and relay
    marker. first_at is the oldest record stamp seen (epoch seconds), so the
    caller can tell whether the read covers a line.
    """
    reached, first_at = Counter(), None
    address_next = marker_next = False
    for raw in tape_text.splitlines():
        h = TAPE_HEADER.match(raw)
        if h:
            if first_at is None:
                first_at = parse_at(h.group(1) + "Z")
            address_next, marker_next = True, False
            continue
        b = TAPE_BODY.match(raw)
        if not b:
            address_next = marker_next = False
            continue
        body = b.group(1)
        if marker_next and MARK.match(body):
            reached[body] += 1
        marker_next = address_next and body == "[dm] to=steward"
        address_next = False
    return reached, first_at


def read_tape_tail(path, nbytes=TAIL_BYTES):
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - nbytes))
        data = fh.read()
    if size > nbytes:
        data = data.split(b"\n", 1)[1] if b"\n" in data else b""  # drop the partial first line
    return data.decode("utf-8", "replace")


VOICE_UNIT = "mesh-voice-rx.service"


def voice_rx_state(runner=subprocess.run):
    """systemctl --user state of mesh-voice-rx, or None when it cannot be read."""
    try:
        res = runner(["systemctl", "--user", "is-active", VOICE_UNIT],
                     capture_output=True, text=True, timeout=SHOW_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    state = (res.stdout or "").strip()
    return state or None


def main(argv=None, now=None, mishe_bin=None, runner=subprocess.run, voice_probe=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, default=DEFAULT_LOG)
    ap.add_argument("--tape", type=Path, default=DEFAULT_TAPE, help="raw chat tape, read tail-only")
    ap.add_argument("--limit", type=int, default=LIMIT_MIN, help="minutes before a line must have reached steward")
    a = ap.parse_args(argv)
    now = time.time() if now is None else now

    voice = (voice_probe or voice_rx_state)()
    if voice is None:
        print(f"human-line-reached-steward: UNKNOWN {VOICE_UNIT} state unreadable", file=sys.stderr)
        return 3
    if voice != "active":
        print(f"human-line-reached-steward: RED {VOICE_UNIT} is {voice}; the mesh is not hearing "
              "the operator, so no new human line can reach a mind", file=sys.stderr)
        return 2

    try:
        log_bytes = a.log.read_bytes()
    except OSError as exc:
        print(f"human-line-reached-steward: UNKNOWN log unreadable: {exc}", file=sys.stderr)
        return 3

    judged = [line for line in human_lines(log_bytes, now) if now - line[2] > a.limit * 60]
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

    inbox = inbox_messages(res.stdout)
    reached = Counter(body for body in inbox.values() if MARK.match(body))
    missing = missing_lines(judged, reached)
    if not missing:
        print(f"human-line-reached-steward: GREEN {len(judged)} human line(s) past {a.limit} min "
              "are addressed to steward")
        return 0
    if len(inbox) >= INBOX_WINDOW:
        # The 12-entry window is full, so a miss may have scrolled out. Read the
        # raw tape tail instead; it must reach back to the oldest missing line.
        try:
            tape_markers, first_at = tape_reached(read_tape_tail(a.tape))
        except OSError as exc:
            print(f"human-line-reached-steward: UNKNOWN tape unreadable: {exc}", file=sys.stderr)
            return 3
        oldest_missing = min(line[2] for line in missing)
        if first_at is None or first_at > oldest_missing:
            print(f"human-line-reached-steward: UNKNOWN {len(missing)} human line(s) not in the "
                  "12-entry window and the tape tail does not reach back to them", file=sys.stderr)
            return 3
        # The tape tail and rendered inbox can contain the same entries.
        missing = missing_lines(judged, reached | tape_markers)
        if not missing:
            print(f"human-line-reached-steward: GREEN {len(judged)} human line(s) past {a.limit} min "
                  "are addressed to steward (tape tail)")
            return 0
    oldest = min(missing, key=lambda t: t[2])
    age = int((now - oldest[2]) / 60)
    print(f"human-line-reached-steward: RED {len(missing)} human line(s) reached no mind: "
          f"oldest {oldest[1]} {oldest[0]} ({age} min old); "
          "steward's addressed inbox lacks matching messages", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

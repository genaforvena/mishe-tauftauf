#!/usr/bin/env python3
"""Duty human-inbound-relayed: the human's own words reach a mind.

mesh-voice-rx appends every operator TEXT/VOICE line to ~/.mesh/voice-in.log as
"<UTC ISO time>  TEXT|VOICE  <text>". Mishe never read that file, so answers the
operator gave were never delivered. This piece relays each new human line into the
chat as a DM to steward (a mind; a DM to operator wakes none), marked as the human's words, from a byte cursor.

It never calls Telegram and never reads a token. The Telegram getUpdates poller is
owned by mesh-voice-rx; a second poller would wedge it with 409.

Modes:
  (default)   dry run: report what would be relayed and the lag; writes nothing
  --relay     append the new lines as DMs and advance the cursor

Exit: 0 GREEN (no unrelayed human line older than the limit),
      2 RED (a human line older than --limit minutes is not relayed),
      3 UNKNOWN (log unreadable, voice receiver inactive, or cursor unusable).
"""
import argparse
import calendar
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\s+(TEXT|VOICE)\s+(.*)$")
LIMIT_MIN = 10
FIRST_RUN_WINDOW_S = 24 * 3600
DEFAULT_LOG = Path.home() / ".mesh" / "voice-in.log"


def parse_at(stamp):
    return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))


def read_cursor(path):
    try:
        data = json.loads(path.read_text())
        return int(data["offset"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        raise


def write_cursor(path, offset):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"offset": offset}) + "\n")
    os.replace(tmp, path)


def pending(log_bytes, start):
    """Yield (offset_after, at, kind, text) for each well-formed line from start."""
    pos = start
    for raw in log_bytes[start:].splitlines(keepends=True):
        pos += len(raw)
        line = raw.decode("utf-8", "replace").rstrip("\n")
        m = LINE.match(line)
        if m:
            yield pos, parse_at(m.group(1)), m.group(2), m.group(3)


def first_run_offset(log_bytes, now):
    """Byte offset of the first line within the first-run window, so old history is not replayed."""
    pos = 0
    for raw in log_bytes.splitlines(keepends=True):
        m = LINE.match(raw.decode("utf-8", "replace").rstrip("\n"))
        if m and now - parse_at(m.group(1)) <= FIRST_RUN_WINDOW_S:
            return pos
        pos += len(raw)
    return len(log_bytes)


def voice_active():
    try:
        out = subprocess.run(["systemctl", "--user", "is-active", "mesh-voice-rx"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() == "active"


def voice_unit_state():
    """Name why the receiver is down: enablement and activity, so the resolver is not guessed."""
    try:
        out = subprocess.run(["systemctl", "--user", "show", "mesh-voice-rx",
                              "-p", "UnitFileState", "-p", "ActiveState", "-p", "Result"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unit state unreadable"
    fields = dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)
    if not fields:
        return "unit state unreadable"
    return (f"unit {fields.get('UnitFileState', '?')}, {fields.get('ActiveState', '?')}, "
            f"result {fields.get('Result', '?')}")


DM_TIMEOUT_S = 60
# A DM addressed to a non-mind (operator) reaches no mind: wall.addressed() is False for every role. Steward owns cross-area routing, so the human's lines wake it.
RELAY_TO = "steward"


# Linux caps one argv element at 128 KiB (MAX_ARG_STRLEN). A long message passed whole to
# `--text` fails with E2BIG on every run and the cursor never advances, so the relay stays
# RED forever. Each DM part stays well under the cap.
MAX_DM_ARG_BYTES = 60000


def dm_parts(text, limit=MAX_DM_ARG_BYTES):
    """Split text into pieces of at most ``limit`` UTF-8 bytes, never splitting a character."""
    parts, cur, size = [], [], 0
    for ch in text:
        n = len(ch.encode("utf-8"))
        if cur and size + n > limit:
            parts.append("".join(cur))
            cur, size = [], 0
        cur.append(ch)
        size += n
    parts.append("".join(cur))
    return parts


class DMWithheld(RuntimeError):
    """The publication gate refused the DM text; retrying the same text cannot succeed."""


def append_dm(text, mishe_bin):
    """Send text as one DM, or as numbered parts when it exceeds the argv limit.

    A failure part-way leaves the cursor at the last fully relayed line, so the parts
    already sent are re-sent on the next run (duplicates, never loss).
    """
    parts = dm_parts(text)
    for i, part in enumerate(parts, 1):
        if len(parts) > 1:
            part = f"[part {i}/{len(parts)}] {part}"
        cmd = [mishe_bin, "wall", "dm", "--source", "operator", "--to", RELAY_TO, "--text", part]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=DM_TIMEOUT_S)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"mishe wall dm timed out after {DM_TIMEOUT_S} s") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"mishe wall dm could not run: {exc}") from exc
        if res.returncode != 0:
            detail = res.stderr.strip() or res.stdout.strip()
            if "publication correction required" in detail:
                raise DMWithheld(detail)
            raise RuntimeError(f"mishe wall dm failed: {detail}")


def withhold(home, text, stamp):
    """Keep a line the publication gate refuses in private evidence; return its site-relative path.

    Retrying the same structured text can never pass the gate, so the full text stays in the
    gitignored site and the DM carries a prose pointer instead. Nothing is dropped.
    """
    digest = hashlib.sha256(f"{stamp}\n{text}".encode("utf-8")).hexdigest()[:16]
    rel = Path("human-inbound") / "withheld" / f"{digest}.txt"
    path = home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)
    return rel


def main(argv=None, now=None, voice=voice_active, mishe_bin=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--home", type=Path, required=True, help="Mishe site home (cursor lives here)")
    ap.add_argument("--log", type=Path, default=DEFAULT_LOG)
    ap.add_argument("--limit", type=int, default=LIMIT_MIN, help="minutes before an unrelayed line is RED")
    ap.add_argument("--relay", action="store_true", help="write the DMs and advance the cursor")
    a = ap.parse_args(argv)
    now = time.time() if now is None else now
    cursor = a.home / "human-inbound" / "cursor.json"

    try:
        log_bytes = a.log.read_bytes()
    except OSError as exc:
        print(f"human-inbound-relayed: UNKNOWN log unreadable: {exc}", file=sys.stderr)
        return 3
    try:
        offset = read_cursor(cursor)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"human-inbound-relayed: UNKNOWN cursor unusable: {exc}", file=sys.stderr)
        return 3
    if offset is None:
        offset = first_run_offset(log_bytes, now)
        first = True
    else:
        first = False
    if offset > len(log_bytes):
        print("human-inbound-relayed: UNKNOWN cursor beyond log end (log truncated?)", file=sys.stderr)
        return 3

    active = voice()
    if active is None or active is False:
        print("human-inbound-relayed: UNKNOWN mesh-voice-rx is not active; the human channel is deaf"
              f" ({voice_unit_state()})", file=sys.stderr)
        return 3

    new = list(pending(log_bytes, offset))
    first_note = " (first run: history older than 24 h not replayed)" if first else ""
    if a.relay:
        mishe_bin = mishe_bin or shutil.which("mishe") or str(a.home / "bin" / "mishe")
        relayed = 0
        try:
            for end, at, kind, text in new:
                stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
                try:
                    append_dm(f"[human {kind} {stamp}] {text}", mishe_bin)
                except DMWithheld:
                    rel = withhold(a.home, text, stamp)
                    append_dm(f"[human {kind} {stamp}] A pasted block was withheld from this message "
                              f"because the publication gate refuses structured data "
                              f"({len(text.encode('utf-8'))} bytes). Full text: {rel} under the site home.",
                              mishe_bin)
                write_cursor(cursor, end)
                relayed += 1
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            print(f"human-inbound-relayed: RED relay stopped after {relayed} of {len(new)}: {exc}; "
                  "cursor kept at the last relayed line", file=sys.stderr)
            return 2
        if first and not new:
            write_cursor(cursor, offset)
        print(f"human-inbound-relayed: GREEN {relayed} human line(s) relayed to steward{first_note}")
        return 0
    stale = [at for _, at, _, _ in new if now - at > a.limit * 60]
    detail = f"{len(new)} unrelayed human line(s)"
    if new:
        detail += f", newest {int((now - new[-1][1]) / 60)} min old"
    detail += first_note
    if stale:
        print(f"human-inbound-relayed: RED {detail}; oldest is past {a.limit} min, run with --relay", file=sys.stderr)
        return 2
    print(f"human-inbound-relayed: GREEN {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

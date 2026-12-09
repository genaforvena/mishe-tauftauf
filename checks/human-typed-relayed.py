#!/usr/bin/env python3
"""Duty human-typed-relayed: the human's typed words in his interactive session
transcripts reach the operator chat.

The 2026-11-19 Sonnet-ban lift arrived only as a typed line in the Claude Code
transcripts (~/.claude/projects/<repo-slug>/*.jsonl); no canonical log carried
it, so the authority was invisible to every mind until traced by hand, and the
commit that acted on it mislabelled the source. Claude Code also records a human
message delivered mid-turn as an attachment of type ``queued_command`` rather
than a ``type=user`` row. The 2026-11-29 tmp-file and Haiku-offload directives
arrived that way; ignoring the attachment left this duty GREEN while the only
primary evidence stayed in the transcript.

The voice channel has checks/human-inbound-relayed.py for exactly this failure;
this piece is the same relay for the typed channel: per-file byte cursors under
<home>/human-typed/cursor.json, each new human-typed line or delivered queued
command becomes a DM to the operator, marked as the human's words.

It never sends anything outward and reads no token. The transcripts are the
human's own words to Mishe in this repository's sessions; the relay copies them
only into the gitignored site home, never into the repository.

Modes:
  (default)   dry run: report what would be relayed and the lag. Registration
              writes are still made: a transcript seen for the first time is
              registered at its end (history is never replayed), and a cursor
              past a truncated file is reset to the new end. Cursor writes
              merge forward of a concurrent relay.
  --relay     append the new human lines as DMs and advance the cursors
  --require-timer UNIT   also check that UNIT is active (the relay timer); RED
                         when it is not, so a missing or stopped relay is
                         visible even before a human line goes stale
  --require-service UNIT  also RED when UNIT's last one-shot run failed; an
                          active timer whose service exits nonzero otherwise
                          stays GREEN until a typed line goes stale

Exit: 0 GREEN (no unrelayed human line older than the limit),
      2 RED (a human line older than --limit minutes is not relayed, the
      relay stopped mid-file, --require-timer is inactive, or --require-service
      reports a failed last run),
      3 UNKNOWN (transcripts unreadable, cursor unusable, or the timer/service
      state cannot be read).
"""
import argparse
import calendar
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

LIMIT_MIN = 10
DM_TIMEOUT_S = 60
# A DM to a non-mind (operator) reaches no mind: wall.addressed() is False for every role. Steward routes the human's lines.
RELAY_TO = "steward"


def relay_timer_state(unit):
    """Return (state, error) for a systemd user timer from systemctl is-active.

    ``state`` is the last line of stdout (active, inactive, failed, ...).
    ``error`` is set only when systemctl cannot be consulted at all, which the
    caller maps to UNKNOWN rather than treating an unreadable timer as RED.
    """
    try:
        res = subprocess.run(["systemctl", "--user", "is-active", unit],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    lines = res.stdout.strip().splitlines()
    if not lines:
        return None, res.stderr.strip() or "systemctl gave no state"
    return lines[-1].strip(), None


def relay_service_result(unit):
    """Return (result, error) for a systemd user service's last one-shot run.

    ``result`` is the unit's Result property (``success`` for a completed
    one-shot, ``exit-code`` when its last invocation failed). ``error`` is set
    only when systemctl cannot be consulted at all, which the caller maps to
    UNKNOWN rather than treating an unreadable service as RED.
    """
    try:
        res = subprocess.run(["systemctl", "--user", "show", unit, "-p", "Result", "--value"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    lines = res.stdout.strip().splitlines()
    if not lines or not lines[-1].strip():
        return None, res.stderr.strip() or "systemctl gave no Result"
    return lines[-1].strip(), None


def slug_for_repo(repo):
    """The ~/.claude/projects directory name for sessions run in this repo."""
    rel = str(Path(repo).resolve()).lstrip("/")
    return "-" + rel.replace("/", "-")


def default_sessions(repo):
    return Path.home() / ".claude" / "projects" / slug_for_repo(repo)


def parse_at(stamp):
    return calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S"))


def read_cursors(path):
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, int) for k, v in data.items()):
        raise ValueError("cursor map is not {filename: byte offset}")
    return data


def write_cursors(path, cursors, reset=()):
    """Persist cursors atomically, merging forward of a concurrent writer.

    The 120 s observer and the 300 s relay timer both write this file. An
    observer that read cursors before a new typed line arrived must not rewind
    the relay's advance when its stale map lands last.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a+") as lockfile:
        fcntl.flock(lockfile, fcntl.LOCK_EX)
        try:
            try:
                current = read_cursors(path)
            except (OSError, ValueError):
                current = None
            merged = dict(current or {})
            for name, off in cursors.items():
                if name in reset or name not in merged or off > merged[name]:
                    merged[name] = off
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(merged, sort_keys=True) + "\n")
            os.replace(tmp, path)
        finally:
            fcntl.flock(lockfile, fcntl.LOCK_UN)


def extract_text(content):
    """The typed text of a user message: a string, or text blocks of a list."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(p for p in parts if p).strip()
    return ""


def human_lines(data, start):
    """Yield (offset_after, at, stamp, text) for each new human-typed line.

    Includes delivered ``queued_command`` attachments, which is how Claude Code
    records a human message absorbed into an already-running turn. Queue
    enqueue/remove rows are not delivery evidence and are ignored.

    Only complete \\n-terminated lines are yielded, so a partially written
    transcript tail is left for the next run.
    """
    pos = start
    for raw in data[start:].splitlines(keepends=True):
        pos += len(raw)
        if not raw.endswith(b"\n"):
            break
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        typed_user = (entry.get("type") == "user"
                      and isinstance(entry.get("origin"), dict)
                      and entry["origin"].get("kind") == "human"
                      and entry.get("turnOrigin") == "human"
                      and entry.get("promptSource") == "typed"
                      and not entry.get("isMeta")
                      and not entry.get("isSidechain"))
        attachment = entry.get("attachment")
        queued_human = (entry.get("type") == "attachment"
                        and isinstance(attachment, dict)
                        and attachment.get("type") == "queued_command"
                        and isinstance(attachment.get("origin"), dict)
                        and attachment["origin"].get("kind") == "human"
                        and attachment.get("humanTurn") is True
                        and not entry.get("isMeta")
                        and not entry.get("isSidechain"))
        if not (typed_user or queued_human):
            continue
        if queued_human:
            text = str(attachment.get("prompt") or "").strip()
            stamp = attachment.get("timestamp") or entry.get("timestamp") or ""
        else:
            text = extract_text((entry.get("message") or {}).get("content"))
            stamp = entry.get("timestamp") or ""
        if text and stamp:
            try:
                yield pos, parse_at(stamp), stamp[:19] + "Z", text
            except ValueError:
                continue


# Linux caps one argv element at 128 KiB (MAX_ARG_STRLEN). A long typed message passed
# whole to `--text` fails with E2BIG on every run and the cursor never advances, so the
# relay stays RED forever. Each DM part stays well under the cap.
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

    A failure part-way leaves the cursor at the last fully relayed line, so the
    parts already sent are re-sent on the next run (duplicates, never loss).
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


def withhold(home, text, stamp, sess):
    """Keep a line the publication gate refuses in private evidence; return its site-relative path.

    The gate refuses structured JSON on the shared text surface (a pasted page's
    importmap, for example). Retrying can never pass, so the full text stays in the
    gitignored site and the DM carries a prose pointer instead. Nothing is dropped.
    """
    digest = hashlib.sha256(f"{stamp}\n{sess}\n{text}".encode("utf-8")).hexdigest()[:16]
    rel = Path("human-typed") / "withheld" / f"{digest}.txt"
    path = home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)
    return rel


def main(argv=None, now=None, mishe_bin=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--home", type=Path, required=True, help="Mishe site home (cursor lives here)")
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1],
                    help="the repository the transcripts belong to (default: this checkout)")
    ap.add_argument("--sessions", type=Path, default=None,
                    help="transcripts directory (default: ~/.claude/projects/<repo-slug>)")
    ap.add_argument("--limit", type=int, default=LIMIT_MIN, help="minutes before an unrelayed line is RED")
    ap.add_argument("--relay", action="store_true", help="write the DMs and advance the cursors")
    ap.add_argument("--require-timer", metavar="UNIT", default=None,
                    help="RED when this systemd user timer is not active (relay liveness)")
    ap.add_argument("--require-service", metavar="UNIT", default=None,
                    help="RED when this systemd user service's last run failed (relay liveness)")
    a = ap.parse_args(argv)
    now = time.time() if now is None else now

    timer_state = None
    if a.require_timer:
        timer_state, timer_error = relay_timer_state(a.require_timer)
        if timer_state is None:
            print(f"human-typed-relayed: UNKNOWN cannot read relay timer {a.require_timer}: {timer_error}",
                  file=sys.stderr)
            return 3

    service_result = None
    if a.require_service:
        service_result, service_error = relay_service_result(a.require_service)
        if service_result is None:
            print(f"human-typed-relayed: UNKNOWN cannot read relay service {a.require_service}: {service_error}",
                  file=sys.stderr)
            return 3

    sdir = a.sessions if a.sessions is not None else default_sessions(a.repo)
    cursor_path = a.home / "human-typed" / "cursor.json"
    if not sdir.is_dir():
        print(f"human-typed-relayed: UNKNOWN transcripts directory missing: {sdir}", file=sys.stderr)
        return 3

    try:
        files = sorted(sdir.glob("*.jsonl"))
    except OSError as exc:
        print(f"human-typed-relayed: UNKNOWN transcripts unreadable: {exc}", file=sys.stderr)
        return 3
    try:
        cursors = read_cursors(cursor_path)
    except (OSError, ValueError) as exc:
        print(f"human-typed-relayed: UNKNOWN cursor unusable: {exc}", file=sys.stderr)
        return 3
    first = cursors is None
    if first:
        cursors = {}
    registered = []
    reset = []
    for f in files:
        try:
            size = f.stat().st_size
        except OSError as exc:
            print(f"human-typed-relayed: UNKNOWN cannot stat {f.name}: {exc}", file=sys.stderr)
            return 3
        off = cursors.get(f.name)
        if off is None:
            cursors[f.name] = size
            registered.append(f.name)
        elif off > size:
            print(f"human-typed-relayed: cursor past end of {f.name} (session rewritten); "
                  "reset to the new end, lines in the gap are lost", file=sys.stderr)
            cursors[f.name] = size
            reset.append(f.name)
    if registered or first or reset:
        try:
            write_cursors(cursor_path, cursors, reset=reset)
        except OSError as exc:
            print(f"human-typed-relayed: UNKNOWN cannot write cursor: {exc}", file=sys.stderr)
            return 3

    consumed = False
    pending = []
    for f in files:
        off = cursors[f.name]
        try:
            with f.open("rb") as fh:
                fh.seek(off)
                data = fh.read()
        except OSError as exc:
            print(f"human-typed-relayed: UNKNOWN cannot read {f.name}: {exc}", file=sys.stderr)
            return 3
        sess = f.stem[:8]
        for end, at, stamp, text in human_lines(data, 0):
            pending.append((f.name, off + end, at, stamp, sess, text))
        if not pending or pending[-1][0] != f.name:
            # No human line in this file's new bytes: consume the complete
            # lines so they are not rescanned every run. A partially written
            # tail (no trailing newline) stays unconsumed for the next run.
            nl = data.rfind(b"\n")
            if nl >= 0:
                cursors[f.name] = off + nl + 1
                consumed = True

    note = ""
    if first:
        note = f" (first run: {len(files)} transcript(s) registered, history not replayed)"
    elif registered:
        note = f" (registered new transcript(s): {', '.join(registered)})"

    if a.relay:
        mishe_bin = mishe_bin or shutil.which("mishe") or str(a.home / "bin" / "mishe")
        relayed = 0
        try:
            for name, end, at, stamp, sess, text in pending:
                try:
                    append_dm(f"[human typed {stamp} {sess}] {text}", mishe_bin)
                except DMWithheld:
                    rel = withhold(a.home, text, stamp, sess)
                    append_dm(f"[human typed {stamp} {sess}] A pasted block was withheld from this "
                              f"message because the publication gate refuses structured data "
                              f"({len(text.encode('utf-8'))} bytes). Full text: {rel} under the site home.",
                              mishe_bin)
                cursors[name] = end
                write_cursors(cursor_path, cursors, reset=reset)
                relayed += 1
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            print(f"human-typed-relayed: RED relay stopped after {relayed} of {len(pending)}: {exc}; "
                  "cursor kept at the last relayed line", file=sys.stderr)
            return 2
        if consumed and not pending:
            # Persist non-human bytes consumed when no human line was relayed.
            try:
                write_cursors(cursor_path, cursors, reset=reset)
            except OSError as exc:
                print(f"human-typed-relayed: UNKNOWN cannot write cursor: {exc}", file=sys.stderr)
                return 3
        if pending:
            # Consume any non-human bytes after the last relayed human line.
            write_cursors(cursor_path, cursors, reset=reset)
        print(f"human-typed-relayed: GREEN {relayed} human line(s) relayed to steward{note}")
        return 0

    if consumed and not pending:
        # Persist non-human bytes consumed; human lines stay pending for --relay.
        try:
            write_cursors(cursor_path, cursors, reset=reset)
        except OSError as exc:
            print(f"human-typed-relayed: UNKNOWN cannot write cursor: {exc}", file=sys.stderr)
            return 3
    stale = [at for _, _, at, _, _, _ in pending if now - at > a.limit * 60]
    detail = f"{len(pending)} unrelayed human line(s)"
    if a.require_timer and timer_state != "active":
        print(f"human-typed-relayed: RED relay timer {a.require_timer} is {timer_state}; {detail}",
              file=sys.stderr)
        return 2
    if a.require_service and service_result != "success":
        print(f"human-typed-relayed: RED relay service {a.require_service} last result {service_result}; {detail}",
              file=sys.stderr)
        return 2
    if pending:
        detail += f", newest {int((now - pending[-1][2]) / 60)} min old"
    detail += note
    if stale:
        print(f"human-typed-relayed: RED {detail}; oldest is past {a.limit} min, run with --relay", file=sys.stderr)
        return 2
    print(f"human-typed-relayed: GREEN {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

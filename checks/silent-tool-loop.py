#!/usr/bin/env python3
"""Lead-time detector for silent tool loops in in-flight wakes.

A wake that keeps calling tools without writing any assistant prose and without
a yield burns its engine slot until the hard cap (wake-waste and route-burn only
see that after the cut). This check reads the tail of each wake's engine stream
(``wakes/<wake>.prompt.out.jsonl``) and reports a wake whose trailing run of
tool calls has no prose and no yield receipt.

Usage: silent-tool-loop.py HOME [--min-calls N] [--min-quiet-s S] [--min-repeats N] [--window-s W]
Exit 0 GREEN (no loop), 1 RED (loop found), 2 UNKNOWN (cannot read).
"""
import argparse
import glob
import json
import os
import re
import sys
import time

MIN_CALLS = 60
# A loop is the same exact call repeated. Measured 2026-12-12 over 1628
# retained streams with tool records: the max multiplicity of one exact
# (tool, args) call was 1 in 1095 streams, 2 in 391, 3-9 in ~130 and >=10 in 8.
# Every >=10 stream was a real loop (`true` x100, `sed -i` x80); the highest
# yielded wake was 13, so 20 leaves margin above ordinary repeated work
# (rerunning one pytest command, re-reading one file).
MIN_REPEATS = 20
MIN_QUIET_S = 600
# In flight means the engine stream is still being written. A silent tool loop
# writes on every tool call, so a stream untouched for 5 min has already ended
# (cut or finished) and must not keep reading RED for hours.
WINDOW_S = 300

# A yield run inside a tool call's arguments, not as a top-level command
# field. Same parsed-arguments rule as checks/wake-compaction-loop.py (2516f48):
# raw stream text must never be matched, because the wake prompt itself
# contains `mishe yield` and would call every wake yielded. Measured
# 2026-12-12 over retained receipts: 1 of 2900 yielded streams still shows
# >=60 trailing calls once its receipt is ignored, so the receipt usually
# lands inside the 300 s window — but that one wake read RED while it was
# yielding, and a slow receipt write keeps the window open.
YIELD_ARG_RE = re.compile(r"mishe yield --(?:result|continue|again|when)")


def _calls_yield(block):
    """Return whether a tool call's parsed arguments run a `mishe yield` command."""
    args = block.get("arguments")
    if args is None:
        args = block.get("input")
    try:
        text = json.dumps(args)
    except (TypeError, ValueError):
        text = repr(args)
    return bool(YIELD_ARG_RE.search(text))


TAIL_BYTES = 4 * 1024 * 1024


def _tail_lines(path, limit=TAIL_BYTES):
    """Return complete JSON lines from the last ``limit`` bytes of ``path``."""
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        if size > limit:
            fh.seek(size - limit)
            fh.readline()  # drop the partial first line
        data = fh.read()
    for raw in data.splitlines():
        try:
            yield json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue


def _ts(value):
    """Epoch seconds from a stream timestamp (ms or ISO) or None."""
    if isinstance(value, (int, float)):
        return value / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str) and value:
        try:
            from datetime import datetime
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def trailing_loop(path):
    """Return (calls, quiet_s, max_repeat, last_ts) for the run of tool calls since the last prose.

    ``calls`` counts assistant tool calls after the last assistant text block;
    ``quiet_s`` is the age of the oldest of them when a timestamp is present;
    ``max_repeat`` is the highest multiplicity of one exact (tool, arguments)
    call in that run.

    One tool call appears in several stream records: OMP repeats the same block
    (same ``id``) in ``message_start``, ``message_end`` and ``turn_end``. Counting
    records inflated a real 42-call wake to 126 (measured 2026-12-09 on
    wake-field-review-1796793420245825637, which the 7fd9252b review examined),
    turning the 60-call threshold into a 20-call one. Each block ``id`` counts
    once; a block without an id still counts, since only a repeat is dropped.
    ``max_repeat`` keys on the call itself, not the id: a loop reissues the same
    command under a new id, while OMP's duplicates share one id and are already
    skipped.
    """
    calls = 0
    first_call_ts = None
    last_ts = None
    seen = set()
    repeats = {}
    max_repeat = 0
    for rec in _tail_lines(path):
        msg = rec.get("message") if isinstance(rec, dict) else None
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        ts = _ts(msg.get("timestamp")) or _ts(rec.get("timestamp"))
        if ts is not None:
            last_ts = ts
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text" and str(block.get("text", "")).strip():
                calls = 0
                first_call_ts = None
                seen.clear()
                repeats.clear()
                max_repeat = 0
            elif kind in ("toolCall", "tool_use"):
                if _calls_yield(block):
                    calls = 0
                    first_call_ts = None
                    seen.clear()
                    repeats.clear()
                    max_repeat = 0
                    continue
                call_id = block.get("id")
                if call_id is not None:
                    if call_id in seen:
                        continue
                    seen.add(call_id)
                calls += 1
                key = (block.get("name"), json.dumps(block.get("arguments"), sort_keys=True))
                repeats[key] = repeats.get(key, 0) + 1
                max_repeat = max(max_repeat, repeats[key])
                if first_call_ts is None:
                    first_call_ts = ts
    quiet_s = None
    if first_call_ts is not None and last_ts is not None:
        quiet_s = max(0.0, last_ts - first_call_ts)
    return calls, quiet_s, max_repeat, last_ts


def _is_loop(calls, quiet_s, max_repeat, min_calls, min_quiet_s, min_repeats):
    """A loop is many calls, or the same call repeated many times."""
    if max_repeat >= min_repeats:
        return True
    return calls >= min_calls and (quiet_s is None or quiet_s >= min_quiet_s)


def scan(home, now=None, min_calls=MIN_CALLS, min_quiet_s=MIN_QUIET_S,
         min_repeats=MIN_REPEATS, window_s=WINDOW_S):
    """Return (state, findings, unreadable). Findings are dicts per in-flight wake."""
    now = time.time() if now is None else now
    wakes_dir = os.path.join(home, "wakes")
    findings, unreadable = [], []
    for path in glob.glob(os.path.join(wakes_dir, "wake-*.prompt.out.jsonl")):
        base = os.path.basename(path)[: -len(".prompt.out.jsonl")]
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if now - mtime > window_s:
            continue
        if os.path.exists(os.path.join(wakes_dir, base + ".yield.json")):
            continue
        try:
            calls, quiet_s, max_repeat, _ = trailing_loop(path)
        except OSError as exc:
            unreadable.append(f"{base}: {exc}")
            continue
        if _is_loop(calls, quiet_s, max_repeat, min_calls, min_quiet_s, min_repeats):
            findings.append({"wake": base, "calls": calls, "quiet_s": quiet_s,
                             "max_repeat": max_repeat})
    if unreadable and not findings:
        return "UNKNOWN", findings, unreadable
    return ("RED" if findings else "GREEN"), findings, unreadable


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("home")
    ap.add_argument("--min-calls", type=int, default=MIN_CALLS)
    ap.add_argument("--min-quiet-s", type=float, default=MIN_QUIET_S)
    ap.add_argument("--min-repeats", type=int, default=MIN_REPEATS)
    ap.add_argument("--window-s", type=float, default=WINDOW_S)
    ap.add_argument("--file", help="scan one stream file instead of the home's wakes")
    a = ap.parse_args(argv)
    if a.file:
        try:
            calls, quiet_s, max_repeat, _ = trailing_loop(a.file)
        except OSError as exc:
            # A missing or unreadable stream is UNKNOWN (exit 2), never RED: exit 1
            # is the producer contract's "loop found" code, and an uncaught
            # FileNotFoundError exited 1 for a path that was simply wrong.
            print(f"silent-tool-loop: UNKNOWN cannot read {a.file}: {exc}")
            return 2
        bad = _is_loop(calls, quiet_s, max_repeat, a.min_calls, a.min_quiet_s, a.min_repeats)
        print(f"silent-tool-loop: {'RED' if bad else 'GREEN'} calls={calls} "
              f"quiet_s={quiet_s} max_repeat={max_repeat}")
        return 1 if bad else 0
    state, findings, unreadable = scan(a.home, min_calls=a.min_calls,
                                       min_quiet_s=a.min_quiet_s,
                                       min_repeats=a.min_repeats, window_s=a.window_s)
    if state == "RED":
        parts = [f"{f['wake']} {f['calls']} tool calls, no prose for {f['quiet_s'] or 'unknown'}s, "
                 f"one call repeated {f['max_repeat']}x"
                 for f in findings]
        print("silent-tool-loop: RED " + "; ".join(parts))
        return 1
    if state == "UNKNOWN":
        print("silent-tool-loop: UNKNOWN " + "; ".join(unreadable))
        return 2
    print("silent-tool-loop: GREEN no in-flight silent tool loop")
    return 0


if __name__ == "__main__":
    sys.exit(main())

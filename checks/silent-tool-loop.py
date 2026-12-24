#!/usr/bin/env python3
"""Lead-time detector for silent tool loops in in-flight wakes.

A wake that repeats one exact tool call without writing assistant prose
and without a yield burns its engine slot until the hard cap (wake-waste
and route-burn only see that after the cut). This check reads the tail of
each wake's engine stream (``wakes/<wake>.prompt.out.jsonl``) and reports
a wake whose trailing silent run repeats one call at least MIN_REPEATS
times. A long run of distinct calls is ordinary silent work, not a loop:
measured 2026-12-12 over 3521 retained streams, 286 yielded wakes had
>=60 distinct calls over >=600 s silent (pub's 112-call/1048 s run
published and yielded), while no yielded wake repeated one call >=20
times and 4 cut wakes did. Long distinct silent runs are covered by
wake-compaction-loop instead.

Since the engine's 8-call exact-run loop cut (82970a380, 2026-12-24 14:02Z)
an exact repeat is flagged at REPEAT_RUN=8 and cut LOOP_STALL_GAP_S=120 s
later with "(tool loop)" (wake-waste: "silent stall (tool loop)"), before
this check's 20-repeat threshold: the 22:17:56Z senses cut flagged at call
62, read GREEN throughout, and ended at max_repeat 13 in this check's key
(the message-block arguments carry the intent; the engine's
tool_execution_start args do not see it). MIN_REPEATS=20 stays as the
backstop for silent runs the engine's exact-run or 60-window rules do not
flag, not as the lead for engine-flagged exact runs.

Usage: silent-tool-loop.py HOME [--min-repeats N] [--window-s W]
Exit 0 GREEN (no loop), 1 RED (loop found), 2 UNKNOWN (cannot read).
"""
import argparse
import glob
import json
import os
import re
import sys
import time

MIN_REPEATS = 20
# A loop is the same exact call repeated. Measured 2026-12-12 over 1628
# retained streams with tool records: the max multiplicity of one exact
# (tool, args) call was 1 in 1095 streams, 2 in 391, 3-9 in ~130 and >=10 in 8.
# Every >=10 stream was a real loop (`true` x100, `sed -i` x80); the highest
# yielded wake was 13, so 20 leaves margin above ordinary repeated work
# (rerunning one pytest command, re-reading one file). The 2026-12-12
# corpus replay (3521 streams) confirmed it: 0 yielded wakes at >=20,
# 4 cut wakes at >=20 (21x, 80x, 25x, 38x).
# Window metric replay 2026-12-20 over 4942 retained streams (4557 yielded, 385 cut):
# the max multiplicity of one exact call in any 50-call window was 0 yielded at >=20
# (max 16, only OMP stub calls `{"i": ""}` push it past 13) against 12 cut at >=20. The
# trailing metric here already catches 11 of those, and a window spans a whole
# productive wake, so a windowed rule adds loop-kind risk without a time-span bound.
# In flight means the engine stream is still being written and the wake has not settled.
# work.json is written in the wake's finally after the engine exits (including a cut with no
# yield; genome 2026-12-20 04:59:49Z was cut for a tool loop and still read RED until the
# stream aged past 5 min, waking health on a loop that had already ended). A silent tool loop
# writes on every tool call, so a stream untouched for 5 min whose wake was killed before
# settling is also not in flight and must not keep reading RED for hours.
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
    ``quiet_s`` is the span of the run behind the repeated call (its first to its latest
    occurrence, when timestamps are present): the time the loop had, not the whole silent run,
    which also holds earlier distinct work;
    ``max_repeat`` is the highest multiplicity of one exact (tool, arguments)
    call in that run.

    One tool call appears in several stream records: OMP repeats the same block
    (same ``id``) in ``message_start``, ``message_end`` and ``turn_end``. Counting
    records inflated a real 42-call wake to 126 (measured 2026-12-09 on
    wake-field-review-1796793420245825637, which the 7fd9252b review examined),
    turning the 60-call threshold into a 20-call one. Each block ``id`` counts
    once; a block without an id still counts, since only a repeat is dropped.
    OMP can also send a stub for that id first (qwen4-35b-a3b wrote every
    message_start toolCall with ``{"i": ""}`` and the real arguments only in
    message_end), so a repeated id keeps the fuller arguments and moves its
    repeat count instead of collapsing distinct calls onto the stub.
    ``max_repeat`` keys on the call itself, not the id: a loop reissues the same
    command under a new id, while OMP's duplicates share one id and are already
    skipped.
    """
    calls = 0
    last_ts = None
    seen = {}
    repeats = {}
    spans = {}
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
                seen.clear()
                repeats.clear()
                spans.clear()
                max_repeat = 0
            elif kind in ("toolCall", "tool_use"):
                if _calls_yield(block):
                    calls = 0
                    seen.clear()
                    repeats.clear()
                    spans.clear()
                    max_repeat = 0
                    continue
                arguments = json.dumps(block.get("arguments"), sort_keys=True)
                key = (block.get("name"), arguments)
                call_id = block.get("id")
                if call_id is not None:
                    previous = seen.get(call_id)
                    if previous is not None:
                        if previous == key:
                            continue
                        # OMP can report the same call in message_start with a
                        # placeholder argument map (qwen4-35b-a3b wrote every
                        # tool call as {"i": ""}) and only in message_end with
                        # its real arguments: keep the fuller form and move the
                        # call's repeat count so distinct calls never collapse
                        # onto one placeholder key.
                        if len(arguments) <= len(previous[1]):
                            continue
                        repeats[previous] -= 1
                        if repeats[previous] == 0:
                            del repeats[previous]
                        seen[call_id] = key
                        repeats[key] = repeats.get(key, 0) + 1
                        max_repeat = max(repeats.values(), default=0)
                        spans[key] = (spans.get(previous, (None, None))[0] or ts, ts)
                        continue
                    seen[call_id] = key
                calls += 1
                repeats[key] = repeats.get(key, 0) + 1
                max_repeat = max(max_repeat, repeats[key])
                first = spans.get(key, (None, None))[0]
                spans[key] = (first if first is not None else ts, ts)
    # The span of the call behind max_repeat, so a repeat-only RED is read with the time that
    # loop had (a 20x loop in 60 s is not the same lead as one over 20 min). Per key, not the
    # whole silent run: the 2026-12-19 health wake ran 43x one call after 138 other calls, and
    # the loop itself took ~21 min of its 34. None when that call's first timestamp is missing.
    quiet_s = None
    if max_repeat:
        worst = max(repeats, key=lambda k: repeats[k])
        first, last = spans.get(worst, (None, None))
        if first is not None and last is not None:
            quiet_s = max(0.0, last - first)
    return calls, quiet_s, max_repeat, last_ts


def _is_loop(max_repeat, min_repeats):
    """A loop is one exact call repeated at least ``min_repeats`` times."""
    return max_repeat >= min_repeats


def scan(home, now=None, min_repeats=MIN_REPEATS, window_s=WINDOW_S):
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
        if (os.path.exists(os.path.join(wakes_dir, base + ".yield.json"))
                or os.path.exists(os.path.join(wakes_dir, base + ".work.json"))):
            continue
        try:
            calls, quiet_s, max_repeat, _ = trailing_loop(path)
        except OSError as exc:
            unreadable.append(f"{base}: {exc}")
            continue
        if _is_loop(max_repeat, min_repeats):
            findings.append({"wake": base, "calls": calls, "quiet_s": quiet_s,
                             "max_repeat": max_repeat})
    if unreadable and not findings:
        return "UNKNOWN", findings, unreadable
    return ("RED" if findings else "GREEN"), findings, unreadable


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("home")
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
        bad = _is_loop(max_repeat, a.min_repeats)
        print(f"silent-tool-loop: {'RED' if bad else 'GREEN'} calls={calls} "
              f"quiet_s={quiet_s} max_repeat={max_repeat}")
        return 1 if bad else 0
    state, findings, unreadable = scan(a.home, min_repeats=a.min_repeats,
                                       window_s=a.window_s)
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

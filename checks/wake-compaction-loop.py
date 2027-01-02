#!/usr/bin/env python3
"""Detect recent wake streams looping or approaching a hard cap without a yield.

``failed-mishe-wake-*`` only fires when a wake process exits, so a wake stuck in a compaction
loop (context overflows, the model stops on ``length``, compaction runs again) is invisible until
the engine cuts it.  The 2026-11-27 pub wake (16:53Z) overflowed three times and ran 51 minutes
before it yielded; no detector read its stream while it was overflowing.

An overflow is two length stops or context-full compactions in total, three threshold handoffs,
or one length-recovery give-up. Twenty assistant turns without visible prose on any engine, at
least 30% of them repeating an earlier tool call, is also a tool-only loop; so is a no-prose wake
whose last 20 tool calls contain at least 8 copies of one call even when an earlier varied run keeps
the whole-wake share below 30%. A wake that keeps doing distinct work is busy, not looping, however
long it runs. A looping stream written within
``ACTIVE_S`` is RED if its tail shows no yield
command and it has no completion receipt. A matching work receipt records
the engine's exit and whether it yielded. Completed overflows and older overflow evidence remain
visible in the history for ``WINDOW_S``.

Exit: 0 GREEN, 2 RED (a recent unclosed loop or long-running wake has no yield), 3 UNKNOWN
(the wake directory or a relevant stream or receipt could not be read).
"""
import argparse
import json
import math
import re
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf.state_files import read_json  # noqa: E402

ACTIVE_S = 15 * 60
WINDOW_S = 2 * 3600
TAIL_BYTES = 4_000_000
STREAM_SUFFIX = ".prompt.out.jsonl"
MIN_OVERFLOWS = 2
LONG_WAKE_S = 45 * 60  # fixed early warning; routed candidates have different hard caps
# Measured 2026-12-14 over 360 finished wakes alive at 25 min (30 d of retained receipts):
# silent-at-25 mostly yielded (169 yielded vs 65 no-yield, incl. 97:12 yielded:hard-capped
# on opencode-go/subq-savant-1.4-free, which routinely writes no prose until its yield);
# silent-at-45 inverts (12 yielded vs 34 no-yield, 31 of them hard caps). The 25 min gate
# grounded in 2026-12-10 receipts (594/597 yielding wakes carried prose) no longer separates
# on current engines, so the long-silent hit moves to 45 min; overflow/tool-only hits are
# unaffected and still fire early, and 45 min leaves lead before typical routed caps.
# A handoff is a threshold compaction that carries the wake's goal into a fresh context. A wake
# that hands off again and again without yielding is looping even though no turn ever reports
# ``length`` (the 2026-11-28 docs wake: 4 handoffs with the same goal, then a 300 s idle cut).
MIN_HANDOFFS = 3
# The 60k overlay (8b3a56bbc, 2027-01-02) made threshold handoffs routine in healthy long wakes:
# the senses wake 1798866241325179900 handed off 5 times over 75 assistant turns (about 15 turns
# per handoff) and yielded `changed`, while the raw count fired RED at 12, 18 and 24 min
# (journal 05:16-05:27Z). A loop compacts again before doing work, not after a full context's
# worth of turns. Require fewer than MIN_TURNS_PER_HANDOFF assistant turns between handoffs
# (the 2026-11-28 docs wake handed off four times with no length or context-full overflow).
MIN_TURNS_PER_HANDOFF = 3
# A loop repeats itself; a busy wake does not. The turn count alone flagged productive wakes: the
# 2026-12-08 field-review wake made 67 calls in 68 turns with one repeat and yielded `changed`
# (commit bba9c686b) while the rule called it a loop, and wakes of 145, 137 and 128 turns with no
# prose all completed with receipts. A repeated identical call is the loop evidence; see
# REPEAT_FRACTION.
TOOL_ONLY_TURNS = 20
# A third of the turns repeating an earlier call. Measured 2026-12-08 over the 72 h of streams with
# 20+ turns and no prose: the two real loops (a health wake re-running one cgroup probe 38x, a
# genome wake re-running ``sleep 120 && pin-delivery``) repeated 0.48 and 0.43 of their turns and
# were both hard-capped, the worst stream that still yielded (blocked) repeated 0.16, and the
# productive field-review wake repeated 1 of 67. 0.5 missed both loops; 0.16 would flag the yielding
# wake. Midpoint of the separating 0.16..0.43 range.
REPEAT_FRACTION = 0.3
# A single call concentrating in the recent 20 tool calls is a loop even when a varied earlier run
# dilutes the whole-wake share. The 2026-12-20 07:20Z discover wake (85 calls, 0 prose) alternated
# 11 copies of one git-log probe and 14 copies of one signal poll with varied one-offs, so its
# cumulative 27/86 share crossed 30% only on turn 85 and the 07:59:24Z tick fired 30 s before the
# hard cap. Across 650 streams from the prior 36 h, the only yielded wake with 8+ identical calls
# in its last 20 had visible prose (301 chars); every no-prose stream at that concentration was a
# stall or hard-cap loop. Requiring prose_chars==0 keeps the early hit on loops.
RECENT_WINDOW = 20
RECENT_REPEAT = 8
# The shape is engine-independent: the 2026-12-02 24 h cut streams wrote zero prose past 20 assistant
# turns on mistral-large (4 of 8 cuts), nemotron (4 of 4), minimax (3 of 3), inkling (5 of 6) and
# step-5-preview (1 of 2), while no yielded wake on any engine did (64 checked). The earlier
# inkling-only gate hid 12 of those 17 tool-only cuts from the one duty that reads live streams.

# A yield may be a top-level command field (synthetic test lines) or hidden inside a tool
# call's arguments (a bash call running `mishe wall write && mishe yield --result changed`), and
# JSON escapes the quotes and newlines around it. Measured 2026-12-12: the strict
# `"command":"...` form alone missed 1254 streams that carry a yield receipt, so real yields read
# as "no yield command seen". Tool arguments are matched parsed, never as raw text: the wake
# prompt itself contains the word `mishe yield`, so a raw-text match would call every wake yielded.
YIELD_RE = re.compile(r'"command":"[^"]*mishe yield --(?:result|continue|again|when)')
YIELD_ARG_RE = re.compile(r'mishe yield --(?:result|continue|again|when)')
# The argument fields that carry a command; other tool arguments are data, not commands.
COMMAND_FIELDS = ("command",)
LENGTH_TURN_RE = re.compile(r'^\{"type":"turn_end".*"stopReason":"length"')
COMPACT_RE = re.compile(r'^\{"type":"auto_compaction_start".*"action":"context-full"')
HANDOFF_RE = re.compile(r'^\{"type":"auto_compaction_start".*"action":"handoff"')
# The engine gives up after three consecutive length responses with a notice (senses 2026-11-27/28:
# "Length-stop recovery gave up after 3 consecutive `length` responses"). One such notice is an overflow.
GAVE_UP_RE = re.compile(r'^\{"type":"notice".*"message":"Length-stop recovery gave up')


def _tail_text(path):
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > TAIL_BYTES:
            fh.seek(size - TAIL_BYTES)
            raw = fh.read(TAIL_BYTES)
            first = raw.find(b"\n")
            raw = raw[first + 1:] if first >= 0 else b""
        else:
            raw = fh.read(TAIL_BYTES)
    return raw.decode("utf-8", "replace")


def _signature(block):
    """One tool call's identity: its name and arguments, order-insensitive inside arguments."""
    args = block.get("arguments")
    if args is None:
        args = block.get("input")
    try:
        return (block.get("name"), json.dumps(args, sort_keys=True))
    except (TypeError, ValueError):
        return (block.get("name"), repr(args))


def _calls_yield(block):
    """Return whether a tool call's command arguments run a `mishe yield` command.

    Only the fields that are commands are searched: a bash call's ``command`` and a
    top-level ``command`` field. Every argument serialized together matched an edit or
    search tool whose old_string/pattern was the literal text `mishe yield --result
    changed`, suppressing RED for a loop with no receipt (review finding, 2026-12-18).
    """
    args = block.get("arguments")
    if args is None:
        args = block.get("input")
    if isinstance(args, str):
        texts = [args]
    elif isinstance(args, dict):
        texts = [args[field] for field in COMMAND_FIELDS if isinstance(args.get(field), str)]
    else:
        texts = []
    return any(YIELD_ARG_RE.search(text) for text in texts)


def scan(path):
    """Return stream-shape counts and engine for one stream tail.

    ``engine`` is the provider/model of the first assistant turn in the tail, or "". A reader
    triaging a RED has to see that the loop is on a candidate already known to discard wakes;
    the 2026-11-30 senses wake ran 43 min on inkling-2-mini after two earlier hard caps on it.
    ``repeated_calls`` counts calls whose signature already appeared in the tail: the loop shape,
    unlike a long run of distinct work. ``recent_repeat`` is the largest count of one signature
    in the trailing ``RECENT_WINDOW`` tool calls (0 until the window fills): an interleaved poll
    can stay below the whole-wake share while dominating the recent tail. ``rapid_handoffs`` is
    the number of handoffs that followed the previous one with fewer than
    ``MIN_TURNS_PER_HANDOFF`` assistant turns between them: the loop shape under threshold
    compaction, unlike a routine handoff every ~8-15 turns.
    """
    length_turns = compactions = handoffs = gave_up = assistant_turns = prose_chars = 0
    repeated_calls = 0
    recent_calls = []
    recent_repeat = 0
    seen_calls = set()
    turns_since_handoff = 0
    rapid_handoffs = 0
    yielded = False
    engine = ""
    for line in _tail_text(path).splitlines():
        if not engine and '"type":"message_start"' in line:
            try:
                ev = json.loads(line)
            except ValueError:
                ev = None
            if isinstance(ev, dict):
                msg = ev.get("message")
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    provider, model = msg.get("provider"), msg.get("model")
                    if isinstance(provider, str) and isinstance(model, str):
                        engine = f"{provider}/{model}"
        if LENGTH_TURN_RE.match(line):
            length_turns += 1
        elif COMPACT_RE.match(line):
            compactions += 1
        elif HANDOFF_RE.match(line):
            if handoffs and turns_since_handoff < MIN_TURNS_PER_HANDOFF:
                rapid_handoffs += 1
            handoffs += 1
            turns_since_handoff = 0
        elif GAVE_UP_RE.match(line):
            gave_up += 1
        if not yielded and YIELD_RE.search(line):
            yielded = True
        if '"type":"message_end"' in line:
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            message = event.get("message") if isinstance(event, dict) else None
            if isinstance(message, dict) and message.get("role") == "assistant":
                assistant_turns += 1
                turns_since_handoff += 1
                content = message.get("content")
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        if isinstance(block.get("text"), str):
                            prose_chars += len(block["text"])
                        elif block.get("type") in ("toolCall", "tool_use"):
                            if not yielded and _calls_yield(block):
                                yielded = True
                            signature = _signature(block)
                            if signature in seen_calls:
                                repeated_calls += 1
                            else:
                                seen_calls.add(signature)
                            recent_calls.append(signature)
                            if len(recent_calls) > RECENT_WINDOW:
                                recent_calls.pop(0)
                            if len(recent_calls) == RECENT_WINDOW:
                                recent_repeat = max(recent_repeat,
                                                    Counter(recent_calls)[signature])
    return (length_turns, compactions, handoffs, yielded, gave_up, engine, assistant_turns,
            prose_chars, repeated_calls, recent_repeat, rapid_handoffs)


def is_overflowing(length_turns, compactions, handoffs, gave_up=0, rapid_handoffs=0):
    handoff_loop = handoffs >= MIN_HANDOFFS and rapid_handoffs >= MIN_HANDOFFS - 1
    return length_turns + compactions >= MIN_OVERFLOWS or handoff_loop or gave_up > 0


def wake_started_at(key, now):
    """Return the start epoch from a real wake key, or None when it is unavailable."""
    stamp = key.rpartition("-")[2]
    if len(stamp) != 19 or not stamp.isdigit():
        return None
    started = int(stamp) / 1e9
    return started if 0 <= now - started <= 24 * 3600 else None


def wake_elapsed(key, now, fallback):
    """Wake duration from the epoch-nanosecond key, or stream staleness for synthetic keys.

    Stream mtime says how recently the tail was written, not how long the wake has been running:
    at the 2026-11-30 senses RED onset the tail was seconds old while the wake was 43 min in.
    """
    started = wake_started_at(key, now)
    return now - started if started is not None else fallback


def completion(path, key):
    """Return the matching post-engine work receipt, or None while it is absent."""
    receipt = path.with_name(f"{key}.work.json")
    record = read_json(receipt)
    if record is None and not receipt.exists():
        return None
    ended_at = record.get("ended_at") if isinstance(record, dict) else None
    if (type(ended_at) not in (int, float) or not 0 < ended_at < math.inf
            or record.get("wake_key") != key or "claimed_result" not in record
            or (record["claimed_result"] is not None and not isinstance(record["claimed_result"], str))):
        raise ValueError(f"{receipt.name}: invalid completion record")
    return record


def evaluate(wakes_dir, now):
    """Return (exit_code, message)."""
    try:
        streams = [path for path in wakes_dir.iterdir()
                   if path.name.startswith("wake-") and path.name.endswith(STREAM_SUFFIX)]
    except OSError as exc:
        return 3, f"wake-compaction-loop: UNKNOWN cannot list {wakes_dir} ({exc.strerror})"
    hits = []
    unavailable = []
    history = []
    for path in streams:
        key = path.name.removesuffix(STREAM_SUFFIX)
        try:
            age = abs(now - path.stat().st_mtime)
            if age > WINDOW_S:
                continue
            (length_turns, compactions, handoffs, yield_command, gave_up, engine,
             assistant_turns, prose_chars, repeated_calls, recent_repeat,
             rapid_handoffs) = scan(path)
            overflowing = is_overflowing(length_turns, compactions, handoffs, gave_up,
                                         rapid_handoffs)
            started_at = wake_started_at(key, now)
            elapsed = wake_elapsed(key, now, age)
            if age <= ACTIVE_S and not overflowing and started_at is None:
                unavailable.append(f"{key}: active wake start time is missing or invalid")
                continue
            # Prose is the measured separator for a long wake, not length: over the receipts to
            # 2026-12-10, of streams with 20+ turns, 597 yielded and 594 of those carried prose,
            # while 50 of 70 hard-cap cuts wrote none. That separation decayed on current
            # engines (see LONG_WAKE_S: silent-at-25 now mostly yields), so the duration gate
            # is 45 min: a long wake that writes prose asks the reader to re-read a healthy
            # investigation every 45 min; a long silent one is the shape that ends cut.
            long_active = (age <= ACTIVE_S and started_at is not None
                           and now - started_at >= LONG_WAKE_S and prose_chars == 0)
            tool_only_loop = (bool(engine) and assistant_turns >= TOOL_ONLY_TURNS
                              and prose_chars == 0
                              and (repeated_calls >= REPEAT_FRACTION * assistant_turns
                                   or recent_repeat >= RECENT_REPEAT))
            if not overflowing and not long_active and not tool_only_loop:
                continue
            record = completion(path, key)
        except (OSError, ValueError) as exc:
            unavailable.append(f"{key}: {exc}")
            continue
        role = key.removeprefix("wake-").rpartition("-")[0] or "?"
        age_label = f", {elapsed / 60:.0f} min old"
        engine_label = f", {engine}" if engine else ""
        wake = f"{role} {key}{age_label}{engine_label}"
        counts = (f"{length_turns} length-stopped turn(s), {compactions} context-full compaction(s), "
                  f"{handoffs} handoff(s), {gave_up} length-recovery give-up(s)")
        cut_kind = (record.get("cut") or {}).get("kind") if record is not None else None
        cut_label = f", cut {cut_kind}" if cut_kind and cut_kind != "none" else ""
        if record is not None:
            outcome = "yielded" if record["claimed_result"] is not None else "exited without a yield"
            history.append(f"{wake}: {outcome}{cut_label} ({counts})")
        elif age <= ACTIVE_S and not yield_command:
            if tool_only_loop:
                detail = f"{repeated_calls} repeated tool call(s)"
                if recent_repeat >= RECENT_REPEAT:
                    detail += f", {recent_repeat} of last {RECENT_WINDOW} identical"
                hits.append(f"{wake}: {assistant_turns} assistant turns without prose on "
                            f"{engine}, {detail}")
            elif overflowing:
                hits.append(f"{wake}: {counts}")
            elif elapsed >= LONG_WAKE_S:
                # The gate above is no-prose, so this hit is the shape that ends cut: of 20+
                # turn streams to 2026-12-10, 594 of 597 yielding wakes wrote prose, 50 of 70
                # hard-cap cuts wrote none. The counts are still printed so a reader can check
                # the tail itself before deciding.
                hits.append(f"{wake}: long-running wake ({assistant_turns} assistant turn(s), "
                            f"{prose_chars} prose char(s), {repeated_calls} repeated tool call(s)) "
                            f"without a yield command or completion receipt; "
                            f"stream updated {age / 60:.0f} min ago")
        elif age > ACTIVE_S:
            outcome = "yield command seen" if yield_command else "no yield command seen"
            history.append(f"{wake}: {outcome}, completion unconfirmed ({counts})")
    if hits:
        msg = (f"wake-compaction-loop: RED {len(hits)} recent wake stream(s) looped or ran long "
               "without a yield command or completion -> " + "; ".join(hits))
        if unavailable:
            msg += "; unavailable evidence: " + "; ".join(unavailable)
        return 2, msg
    if unavailable:
        return 3, "wake-compaction-loop: UNKNOWN unavailable evidence: " + "; ".join(unavailable)
    message = (f"wake-compaction-loop: GREEN no streams written in the last {ACTIVE_S // 60} min "
        "show a loop without a yield command or completion")
    if history:
        message += (f"; overflow history ({WINDOW_S // 3600} h): {len(history)} wake(s) -> "
                    + "; ".join(history))
    return 0, message


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", type=Path, required=True)
    ap.add_argument("--now", type=float, default=None, help="epoch seconds (testing)")
    # --now is only for controlled tests; production reads the clock.
    a = ap.parse_args(argv)
    now = a.now if a.now is not None else time.time()
    code, message = evaluate(a.home / "wakes", now)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())

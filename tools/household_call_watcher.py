#!/usr/bin/env python3
"""Household call watcher: when the room calls Mishe, wake the speaker mind with the talk.

The room transcript is the text-around-us stream (`private/text-around-us/YYYY-MM-DD.jsonl`,
written by the audio listener for every transcribed segment). Each pass reads the rows since
its cursor. When a row names Mishe:

  1. `household_intent` decides what the call needs (System 0 fixed device phrases without
     a model; otherwise one bounded Haiku call over the recent talk): `nothing` stays
     silent, `device` executes an allowlisted volume/quiet action, `chat` speaks one short
     reply, `task` and confirmed `long_lived` wake the mind with the task stated, and
     `unsure`/failure/timeout falls back to today's full wake;
  2. on a wake, `household_responder.ack()` plays the pre-recorded "Yes" clip (quiet flags,
     the speaking lock and the speaker-to-Note3 fallback still gate it), then the
     text-around-us stream around the call is sent to the `speaker` role as a DM on the
     plant's chat tape (`mishe append --source household-talk`), which touches its inbox
     and wakes it like any other mind. A live speaker wake receives the message and later
     room talk inside its session; the mind answers through `household_responder.py speak`.

`long_lived` asks the room aloud and wakes only after a clear spoken yes on the next call
(`pending-confirm.json`, 180 s). Every decision is appended to
`spatial/work/household/intent.jsonl` (call time, intent, action, model, latency). Creating
`spatial/work/household/intent.off` is the reversible off switch: System 1 is skipped and
the unconditional ack + wake runs as before. There is one call path and no separate model
unit.

Quiet: while `quiet.flag` or `speech-quiet.json` exists a call is neither acknowledged nor
sent (it is consumed). Stop phrases are handled at capture (`text_around_us.accept` suspends
the microphone), and the listener stops recording while a spoken line holds `speaking.lock`.

State: `spatial/work/household/speaker-calls.json` holds the last streamed row seen (epoch),
so a call reaches the speaker once. Every decision is printed as one JSON line on stdout.

Subcommands:
  once [--site SITE] [--dry-run]      one pass over the transcript stream
  loop [--site SITE] [--interval 5]   repeat `once` (for a user service)
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if "household_responder" in sys.modules:  # already loaded (tests, or a host that imported it)
    hr = sys.modules["household_responder"]
else:
    _spec = importlib.util.spec_from_file_location("household_responder", _HERE / "household_responder.py")
    hr = importlib.util.module_from_spec(_spec)
    sys.modules["household_responder"] = hr
    _spec.loader.exec_module(hr)
ht = hr.ht
if "household_intent" in sys.modules:
    hi = sys.modules["household_intent"]
else:
    _ispec = importlib.util.spec_from_file_location("household_intent", _HERE / "household_intent.py")
    hi = importlib.util.module_from_spec(_ispec)
    sys.modules["household_intent"] = hi
    _ispec.loader.exec_module(hi)
sys.path.insert(0, str(_HERE.parent / "src"))
from mishe_tauftauf import text_around_us as tau  # noqa: E402

WORK = hr.WORK
STATE = "speaker-calls.json"
LOCK = "call-watcher.lock"
#: How far back a pass looks for unseen transcript rows at least; one hour covers a stopped loop.
STREAM_LOOKBACK_S = 3600.0
#: Ceiling on that lookback when the last answer or cursor is older: a call after a long quiet
#: stretch still carries the talk since the last answer, while a pass every few seconds does not
#: re-read days of day files. Talk older than this is named in the DM, never dropped silently.
MAX_LOOKBACK_S = 24 * 3600.0
#: Ceiling on one DM's context. A backlog of hours of talk is cut to its tail; the DM says
#: how many rows it carries, so the speaker mind knows what it did not see.
MAX_MESSAGE_ROWS = 80
#: A conversation is over after this long without a call; its talk then goes to be harvested.
TALK_QUIET_S = 600.0
#: A conversation that never goes quiet is still harvested once it is this old.
TALK_MAX_S = 3 * 3600.0
MAX_HARVEST_ROWS = 300
TALK = "talk.json"

# The module path as imported, before any symlink is followed, and the bytes it loaded.
# runtime/current is a symlink the pin moves, so resolving __file__ later would name the pin's
# release however long this process has run; the import-time reads are what the process runs.
START_FILE = Path(__file__).absolute()
LOADED_FILE = START_FILE.resolve()


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


LOADED_BYTES: bytes | None = _read(LOADED_FILE)
#: The helper modules this loop imports once at start (the wake name lives in household_text,
#: loaded through household_responder): a pin that changes one of them supersedes this process
#: even when the watcher file itself is byte-identical. Their import-time bytes are compared the
#: same way, from the release this process was loaded from.
HELPER_FILES = ("household_responder.py", "household_text.py", "household_intent.py")
LOADED_HELPERS: dict[str, bytes | None] = {
    name: _read(LOADED_FILE.parent / name) for name in HELPER_FILES}


def loaded_release(site: Path) -> str | None:
    """The release name this process was loaded from, or None for a checkout run."""
    try:
        rel = LOADED_FILE.relative_to(site.resolve() / "releases")
    except ValueError:
        return None
    return rel.parts[0] if len(rel.parts) >= 2 else None


def pin_reload_due(site: Path) -> Path | None:
    """The pinned copy of this script when the pin names different bytes than this process runs.

    A resident loop keeps the code it started from; the pin move does not restart it (the same
    gap the listener had, 2026-12-14). The loop follows the pin itself: a different pinned copy
    of this file, or of a helper module it imported once at start (HELPER_FILES), is re-exec'd
    after the pass. 2026-12-23: the pin carried a changed household_text.py while this file was
    byte-identical, so the loop kept the old wake-name rule until a manual restart. A checkout
    run is never moved onto the pin, and an unreadable pin or loaded copy is no evidence, so no
    reload.
    """
    if loaded_release(site) is None or LOADED_BYTES is None:
        return None
    target = Path(site, "runtime", "current", "tools", "household_call_watcher.py")
    try:
        pinned = target.read_bytes()
    except OSError:
        return None
    if pinned != LOADED_BYTES:
        return target
    for name, loaded in LOADED_HELPERS.items():
        helper = Path(site, "runtime", "current", "tools", name)
        try:
            pinned_helper = helper.read_bytes()
        except OSError:
            return None
        if loaded is not None and pinned_helper != loaded:
            return target
    return None


def exec_pinned(script: Path, argv: list[str]) -> bool:
    """Replace this process with the pinned copy, replaying the arguments; False if refused."""
    try:
        os.chdir(Path(script).parent.parent)
    except OSError as exc:
        print(f"reload onto {script} refused: cannot chdir: {exc}", file=sys.stderr)
        return False
    try:
        os.execv(sys.executable, [sys.executable, str(script), *argv])
    except OSError as exc:
        print(f"reload onto {script} refused: {exc}", file=sys.stderr)
        return False
    return True  # unreachable after a successful execv


def load_state(site: Path) -> dict:
    """The cursor (`last` epoch) and the last answered call's time (`answered`), or {}."""
    p = site / WORK / STATE
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def load_cursor(site: Path) -> float | None:
    """The epoch of the last transcript row already seen, or None before the first pass."""
    last = load_state(site).get("last")
    try:
        return float(last) if last is not None else None
    except (TypeError, ValueError):
        return None


def answered_until(site: Path) -> float | None:
    """The end of the last answered call's context: older room talk is not sent again."""
    answered = load_state(site).get("answered")
    try:
        return float(answered) if answered is not None else None
    except (TypeError, ValueError):
        return None


def save_state(site: Path, last: float, answered: float | None = None) -> None:
    if answered is None:
        answered = load_state(site).get("answered")
    doc: dict = {"last": last}
    if answered is not None:
        doc["answered"] = answered
    p = site / WORK / STATE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    tmp.replace(p)


def _own_spans(site: Path) -> list[tuple[float, float]]:
    """Intervals when Mishe's own voice played, from the responder log.

    The listener stops recording while `speaking.lock` holds, but an older release or a
    segment cut across the start can still carry Mishe's voice into the transcript; the
    watcher must not wake the mind from Mishe's own words.
    """
    spans = []
    for row in hr._exchanges(site):
        if row.get("kind") != "spoken":  # an ack starts after the call row and must not mask it
            continue
        t = row.get("t")
        if not isinstance(t, (int, float)):
            continue
        end = row.get("end")
        tail = float(end) if isinstance(end, (int, float)) and float(t) <= float(end) <= float(t) + 600 else float(t)
        spans.append((float(t), tail + 1.0))
    return spans


def _span_label(first: float, last: float, now: float) -> str:
    """A row span as a clock range, preceded by the date when it is not `now`'s UTC day."""
    day = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d")
    parts = []
    for epoch in (first, last):
        d = dt.datetime.fromtimestamp(epoch, dt.timezone.utc)
        parts.append(f"{d:%H:%M:%S}" if f"{d:%Y-%m-%d}" == day else f"{d:%m-%d} {d:%H:%M:%S}")
    return f"{parts[0]}-{parts[1]}Z"


def compose_message(site: Path, call_t: float, context: list[dict],
                    missed_since: float | None = None) -> str:
    """The DM sent to the speaker: the call time and the streamed text around it.

    The header names the span and count of the rows actually carried (the context is the
    talk since the last answer, cut to `MAX_MESSAGE_ROWS`), so the mind reads how much of
    the stream it got instead of assuming a fixed window. `missed_since` is the last answer
    when the bounded lookback could not reach it: the unread span is named in the header,
    never silently dropped, and the transcript path is where to read it.
    """
    lines = ["[dm] to=speaker", f"Mishe was called in the room at {ht.stamp_utc(call_t)}Z."]
    kept = context[-MAX_MESSAGE_ROWS:]
    rows = [r for r in kept if str(r.get("text") or "").strip()]
    if rows:
        first, last = float(rows[0]["epoch"]), float(rows[-1]["epoch"])
        span = max(1, round((last - first) / 60))
        cut = len(kept) < len(context)
        old = f"{len(context) - len(kept)} rows" if cut else ""
        if missed_since is not None:
            old += (", " if old else "") + "talk since the last answer"
        if old:
            carried = f"{len(rows)} rows, {old} not shown"
        else:
            carried = f"{len(rows)} rows"
        lines.append(f"Text around us stream, {carried}, "
                     f"{_span_label(first, last, call_t)} ({span} min):")
        for row in rows:
            lines.append(f"{ht.stamp_utc(float(row['epoch']))} {ht.voiced(row)}")
    else:
        lines.append("Text around us stream: no room talk heard since the last answer.")
    day = tau.day_of(call_t)
    lines.append(f"Transcript: {tau.private_dir(site)}/{day}.jsonl")
    return "\n".join(lines) + "\n"


def send_to_speaker(site: Path, message: str) -> tuple[bool, str]:
    """Append the DM and wake the speaker role through the plant CLI (also touches its inbox)."""
    mishe = site / "bin" / "mishe"
    if not mishe.exists():
        return False, f"{mishe} missing"
    try:
        done = subprocess.run([str(mishe), "append", "--source", "household-talk"],
                              input=message, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if done.returncode != 0:
        return False, f"rc={done.returncode}: {ht.tidy(done.stderr)[:200]}"
    return True, ht.tidy(done.stdout)


def load_talk(site: Path) -> dict | None:
    """The open conversation (`first` and `last` call epochs), or None."""
    try:
        doc = json.loads((site / WORK / TALK).read_text(encoding="utf-8"))
        return {"first": float(doc["first"]), "last": float(doc["last"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def note_call(site: Path, call_t: float) -> None:
    talk = load_talk(site) or {"first": call_t}
    talk["last"] = call_t
    (site / WORK / TALK).write_text(json.dumps(talk) + "\n", encoding="utf-8")


def compose_harvest(site: Path, first: float, last: float, rows: list[dict]) -> str:
    kept = [r for r in rows if str(r.get("text") or "").strip()]
    lines = ["[dm] to=speaker",
             f"Harvest the conversation of {_span_label(first, last, last)}.",
             "Read it whole. For every wish, question, idea or decision meant for Mishe that got "
             "no lasting answer, record its fate: `python tools/household_wishes.py --site SITE "
             "add --text ... --fate doing|parked|declined|done --why ...` (first `list`, and "
             "`set` an entry that is already there). `doing` names the mind or initiative and a "
             "date, and you hand it on; do not record what you cannot back. Then run `report` "
             "once: it sends the new fates to Ilya and Rozalia, who both read English and Russian. The "
             "rows carry no speaker names, and [A]/[B] only tell voices apart (a trial, often "
             "wrong): name who wished something only if the talk itself says so. Nothing to record is a fine result; "
             "say nothing then, and say nothing aloud either way."]
    if len(kept) > MAX_HARVEST_ROWS:
        lines.append(f"{len(kept) - MAX_HARVEST_ROWS} earlier rows not shown.")
    lines += [f"{ht.stamp_utc(float(r['epoch']))} {ht.voiced(r)}"
              for r in kept[-MAX_HARVEST_ROWS:]]
    lines.append(f"Transcript: {tau.private_dir(site)}/{tau.day_of(first)}.jsonl "
                 f"to {tau.day_of(last)}.jsonl")
    return "\n".join(lines) + "\n"


def harvest_due(site: Path, now: float) -> list[dict]:
    """Hand a finished conversation to the speaker mind; a failed send is retried."""
    talk = load_talk(site)
    if talk is None or (now - talk["last"] < TALK_QUIET_S and now - talk["first"] < TALK_MAX_S):
        return []
    rows = [r for r in tau.recent(site, now, min(now - talk["first"] + 60.0, MAX_LOOKBACK_S))
            if talk["first"] - 60.0 <= float(r["epoch"]) <= talk["last"] + TALK_QUIET_S]
    sent, detail = send_to_speaker(site, compose_harvest(site, talk["first"], talk["last"], rows))
    if not sent:
        print(f"harvest not sent: {detail}", file=sys.stderr)
        return []
    (site / WORK / TALK).unlink(missing_ok=True)
    return [{"action": "harvest", "entry": detail, "rows": len(rows)}]


def _with_note(message: str, note: str) -> str:
    """Insert one System 1 line after the DM header, keeping `[dm] to=speaker` first."""
    head, _, rest = message.partition("\n")
    return f"{head}\n{note}\n{rest}"


def once(site: Path, dry_run: bool = False, now: float | None = None) -> list[dict]:
    """One pass, serialized with any other watcher (old release or loop service) on this site."""
    lock_fh = (site / WORK / LOCK).open("a")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        return []
    try:
        return _pass(site, dry_run, now)
    finally:
        fcntl.flock(lock_fh, fcntl.LOCK_UN)
        lock_fh.close()


def _pass(site: Path, dry_run: bool, now: float | None) -> list[dict]:
    decisions = _once(site, dry_run, now)
    if not dry_run and not hr.quiet(site):
        harvest = harvest_due(site, time.time() if now is None else now)
        decisions += _print(harvest)
    return decisions


def _once(site: Path, dry_run: bool, now: float | None) -> list[dict]:
    now = time.time() if now is None else now
    decisions: list[dict] = []
    # Read back to the oldest point the pass still needs (the last answer or cursor), so a
    # call after a long quiet stretch carries the talk since the last answer instead of
    # losing everything older than an hour. MAX_LOOKBACK_S bounds the day files read.
    last = load_cursor(site)
    answered = answered_until(site)
    oldest = min([e for e in (last, answered) if e is not None], default=None)
    lookback = STREAM_LOOKBACK_S if oldest is None else min(
        max(STREAM_LOOKBACK_S, now - oldest + 1.0), MAX_LOOKBACK_S)
    rows = tau.recent(site, now, lookback)
    if last is None:
        # First pass ever: start from the newest row on disk and never replay old talk.
        newest = max((float(r["epoch"]) for r in rows), default=now)
        if not dry_run:
            save_state(site, newest)
        decisions.append({"action": "start", "cursor": newest})
        return _print(decisions)
    fresh = [r for r in rows if float(r["epoch"]) > last]
    if not fresh:
        return decisions
    newest = max(float(r["epoch"]) for r in fresh)
    spans = _own_spans(site)
    calls = [r for r in fresh if not any(a <= float(r["epoch"]) <= b for a, b in spans)
             and ht.names_mishe(str(r.get("text") or ""))]
    off = (site / hi.OFF_FLAG).exists()
    pending = None if off else hi.load_pending(site, now)
    if pending is not None:
        # A spoken long_lived confirmation needs a spoken yes. The room often answers just
        # "да"/"нет" without the wake name (far-field mishears are common), so the first
        # clear yes/no room row after the confirmation resolves it; a named call before it
        # keeps the usual path below. Own voice spans are excluded so Mishe cannot answer
        # its own confirmation.
        p_t = float(pending.get("t") or 0.0)
        first_call_t = float(calls[0]["epoch"]) if calls else None
        for r in fresh:
            e = float(r["epoch"])
            if e <= p_t or any(a <= e <= b for a, b in spans):
                continue
            if first_call_t is not None and e >= first_call_t:
                break
            if hi.yes_no(str(r.get("text") or "")) is not None:
                calls.append(r)
                calls.sort(key=lambda r: float(r["epoch"]))
                break
    if not calls:
        if not dry_run:
            save_state(site, newest)
        return decisions
    if hr.quiet(site):
        if not dry_run:
            save_state(site, newest)
        for call in calls:
            decisions.append({"t": float(call["epoch"]), "action": "skip", "reason": "quiet"})
        return _print(decisions)
    if not dry_run:
        for call in calls:
            note_call(site, float(call["epoch"]))
    cursor = last
    for i, call in enumerate(calls):
        call_t = float(call["epoch"])
        call_text = str(call.get("text") or "")
        boundary = float(calls[i + 1]["epoch"]) if i + 1 < len(calls) else now
        # The context of this call is the talk since the last answer up to the next call
        # (or now): a backlog that delivers several calls in one pass must not fold them
        # into one answer or consume the later calls unseen. The next call's own row is
        # left out of this context so it starts the next one.
        last_call = i + 1 == len(calls)
        context = [r for r in rows
                   if (answered is None or float(r["epoch"]) > answered)
                   and (float(r["epoch"]) <= boundary if last_call
                        else float(r["epoch"]) < boundary)]
        # The lookback is capped at MAX_LOOKBACK_S: when the last answer lies beyond it, the
        # header names the unread span instead of letting it vanish.
        missed = answered if (answered is not None
                              and call_t - answered > MAX_LOOKBACK_S) else None
        message = compose_message(site, call_t, context, missed)
        if dry_run:
            decisions.append({"t": call_t, "action": "dry-run",
                              "intent": "wake-speaker",
                              "ack": bool(hr.ack(site, call_t, now, dry_run=True)),
                              "message": message})
            continue

        def consume():
            nonlocal answered, cursor
            answered = max([call_t] + [float(r["epoch"]) for r in context])
            if i + 1 < len(calls):
                # consume only the talk before the next call; the next call row must stay
                # fresh if that call fails, while the earlier calls stay answered
                cursor = max([cursor] + [float(r["epoch"]) for r in fresh
                                         if float(r["epoch"]) < boundary])
            else:
                cursor = newest
            save_state(site, cursor, answered=answered)

        # System 1: decide what this call needs before ack or a mind wake. Off switch
        # `intent.off` restores today's unconditional ack + wake.
        decision = None
        row = None
        if not off:
            pending = hi.load_pending(site, now)
            answer = hi.yes_no(call_text) if pending else None
            if pending and answer is True:
                hi.clear_pending(site)
                task = str(pending.get("task") or "")
                decision = {"intent": "long_lived", "action": "wake", "model": None,
                            "latency_s": 0.0, "task": task, "why": "spoken confirmation",
                            "confirmed_call_t": pending.get("call_t")}
            elif pending and answer is False:
                hi.clear_pending(site)
                hi.append_log(site, {"t": round(now, 3), "call_t": round(call_t, 3),
                                     "intent": "nothing", "action": "silent", "model": None,
                                     "latency_s": 0.0, "why": "declined long_lived"})
                consume()
                decisions.append({"t": call_t, "action": "silent", "intent": "nothing"})
                continue
            else:
                if pending:
                    hi.clear_pending(site)
                decision = hi.classify(site, call_t, context, now,
                                       call_text=call_text, log=False)
            row = hi.decision_row(decision, call_t, now)
            action = decision.get("action")
            if action == "silent":
                hi.append_log(site, row)
                consume()
                decisions.append({"t": call_t, "action": "silent",
                                  "intent": decision["intent"]})
                continue
            if action == "device":
                ok, detail = hi.run_device(site, decision, now)
                if ok:
                    row["detail"] = detail
                    hi.append_log(site, row)
                    consume()
                    decisions.append({"t": call_t, "action": "device",
                                      "intent": "device", "detail": detail})
                    continue
                why = f"device failed: {detail}"
                row.update(intent="unsure", action="wake", why=why)
                decision.update(intent="unsure", action="wake", why=why)
            elif action in ("speak", "confirm"):
                reply = str(decision.get("reply") or "")
                if action == "confirm" and not reply:
                    reply = str(decision.get("task") or "")
                ok, detail = False, "empty reply"
                if reply:
                    try:
                        rc, used = hr.speak(reply, ht.reply_lang(reply), site)
                        ok, detail = rc == 0, f"{used} rc={rc}"
                    except Exception as exc:  # a broken mouth is UNKNOWN, wake the mind
                        detail = f"{type(exc).__name__}: {exc}"
                if ok and action == "speak":
                    row["detail"] = detail
                    hi.append_log(site, row)
                    consume()
                    decisions.append({"t": call_t, "action": "speak",
                                      "intent": "chat", "detail": detail})
                    continue
                if ok and action == "confirm":
                    hi.save_pending(site, call_t,
                                    str(decision.get("task") or reply), reply, now)
                    row["detail"] = detail
                    hi.append_log(site, row)
                    consume()
                    decisions.append({"t": call_t, "action": "confirm",
                                      "intent": "long_lived", "detail": detail})
                    continue
                why = f"speak failed: {detail}"
                row.update(intent="unsure", action="wake", why=why)
                decision.update(intent="unsure", action="wake", why=why)

        # Today's path: acknowledge and wake the speaker mind with the talk around the call.
        if row is not None:
            hi.append_log(site, row)
        if decision is not None:
            note = None
            if decision.get("why") == "spoken confirmation":
                task = decision.get("task") or ""
                when = ht.stamp_utc(float(decision.get("confirmed_call_t") or call_t))
                note = (f"System 1: the room confirmed aloud at {when}Z — {task}. "
                        "Hand it on with an owner and a date.")
            elif decision.get("intent") == "task" and decision.get("task"):
                note = f"System 1 intent: task — {decision['task']}."
            if note:
                message = _with_note(message, note)
        ack = hr.ack(site, call_t, now)
        sent, detail = send_to_speaker(site, message)
        if not sent:
            # leave the cursor before the failed call so the next pass retries it, while
            # earlier calls in this batch stay consumed
            print(f"speaker not woken: {detail}", file=sys.stderr)
            decisions.append({"t": call_t, "action": "failed", "reason": detail})
            if cursor > last:
                save_state(site, cursor, answered=answered)
            return _print(decisions)
        consume()
        decisions.append({"t": call_t, "action": "wake-speaker", "ack": bool(ack),
                          "entry": detail, "rows": len(context)})
    if dry_run:
        return _print(decisions)
    save_state(site, newest, answered=answered)
    return _print(decisions)


def _print(decisions: list[dict]) -> list[dict]:
    for d in decisions:
        print(json.dumps(d, ensure_ascii=False))
    return decisions


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("once", "loop"):
        sp = sub.add_parser(name)
        sp.add_argument("--site")
        sp.add_argument("--dry-run", action="store_true")
        sp.add_argument("--interval", type=float, default=5.0)
    a = ht.parse_argv(p, argv)
    site = hr.site_root(a.site)
    if a.cmd == "once":
        once(site, dry_run=a.dry_run)
        return 0
    # The resident loop owns the call-watcher lock for its whole lifetime so older
    # one-shot passes chained by a resident listener skip instead of racing it.
    lock_fh = (site / WORK / LOCK).open("a")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        while True:
            _pass(site, a.dry_run, None)
            # A pin move does not restart the resident loop, so follow it here, after the pass
            # (the listener does the same in-process reload). The lock is released first: the
            # pinned copy re-takes it, and a refused reload re-acquires it for this loop.
            pinned = pin_reload_due(site)
            if pinned is not None:
                fcntl.flock(lock_fh, fcntl.LOCK_UN)
                if not exec_pinned(pinned, argv if argv is not None else sys.argv[1:]):
                    fcntl.flock(lock_fh, fcntl.LOCK_EX)
            time.sleep(a.interval)
    finally:
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
        finally:
            lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())

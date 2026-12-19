#!/usr/bin/env python3
"""Household call watcher: answer a spoken call to Mishe, and only that.

Reads new HINT rows from SITE/spatial/work/household/audio.jsonl (written by
audio_hint.py), keeps only calls that are recent, not yet handled, and that ask
for something the silent responder can answer (time, where people are,
greeting, small talk, or — with the last 15 minutes of transcript as
context — an asks-about invitation it answers from that context, quoting
its time and asking who said that). Any other named request wakes the voice mind
(household_voice_mind.py); a bare name gets only the "Yes".

The responder's own gates still apply inside household_responder.speak():
quiet flags (quiet.flag, speech-quiet.json), the speaking lock, and the room
output — the Bose speaker, with the Note3 as its fallback. This watcher adds no
bypass.

Subcommands:
  once   [--site SITE] [--dry-run]     one pass over new rows
  loop   [--site SITE] [--interval 5]  repeat `once` (for a user service)
  replay --text TEXT [--window-minutes 15] [--dry-run]
                                       judge invented text as a fresh call, with the last
                                       window of transcript as context; no state is written

State: SITE/spatial/work/household/call-watcher.json holds the handled row
times (bounded). A row is retried only while it is younger than CALL_MAX_AGE_S
and only when the speaking lock was busy; otherwise it is marked handled.
Every decision is printed as one JSON line on stdout.
"""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import re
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
if "household_voice_mind" in sys.modules:
    vm = sys.modules["household_voice_mind"]
else:
    _vspec = importlib.util.spec_from_file_location("household_voice_mind", _HERE / "household_voice_mind.py")
    vm = importlib.util.module_from_spec(_vspec)
    sys.modules["household_voice_mind"] = vm
    _vspec.loader.exec_module(vm)
ht = hr.ht
sys.path.insert(0, str(_HERE.parent / "src"))
from mishe_tauftauf import text_around_us as tau  # noqa: E402

WORK = hr.WORK
AUDIO = "audio.jsonl"
STATE = "call-watcher.json"
LOCK = "call-watcher.lock"
CALL_MAX_AGE_S = 120
HANDLED_KEEP = 300
#: How long after a call the next utterance is taken as part of the same conversation. The
#: listener writes one row per ~7 s window, so this covers a name, the "Yes" clip and the
#: sentence after it, and then keeps the exchange going while the person talks on (measured
#: 2026-12-19: "Миша" 16:35:31, request 16:35:38; the household then asked four times in a row
#: whether the speaker could be made quieter). The exchange ends at a stop word or when this
#: window passes with no new row; every answer reopens it.
FOLLOWUP_CALL_S = 60.0

#: An exchange is bounded so room talk cannot keep it alive forever: at most this many taken
#: rows, and at most this long from its first call. The cap ends it like silence does.
MAX_TURNS = 12
MAX_EXCHANGE_S = 15 * 60.0

# The hint word that opens the transcript. The listener already keeps text from the hint word on.
HINT_WORDS = ("mishe", "миша", "мише", "мишка", "misha", "meshie", "mishi")
_LEAD = re.compile(r"^\s*([^\s,.!?;:]+)[\s,.!?;:]*", re.UNICODE)


_LATIN_HINTS = tuple(w for w in HINT_WORDS if w.isascii())


def _within_one_edit(a: str, b: str) -> bool:
    """True when a and b differ by at most one substitution, insertion or deletion."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(a) == len(b):
            i += 1
            j += 1
        elif len(a) > len(b):
            i += 1
        else:
            j += 1
    return edits + (len(a) - i) + (len(b) - j) <= 1


def is_hint_word(word: str) -> bool:
    """Exact hint word, or a Latin transcriber variant one edit away ('meshe', 'mishy').
    Latin only and five letters or more, so Cyrillic Маша never matches Миша."""
    if word in HINT_WORDS:
        return True
    if not re.fullmatch(r"[a-z]{5,}", word):
        return False
    return any(_within_one_edit(word, h) for h in _LATIN_HINTS)


def strip_hint(text: str) -> tuple[str, bool]:
    """Remove the leading hint word (and any repeats). Returns (rest, had_hint)."""
    rest = text.strip()
    had = False
    while True:
        m = _LEAD.match(rest)
        if not m:
            break
        word = m.group(1).lower()
        if is_hint_word(word):
            had = True
            rest = rest[m.end():]
            continue
        break
    return rest.strip(), had


# Stop words end the visit for the whole room (brief: "stop means stop, for the whole room").
# The stem list catches the forms the household actually says ("остановитесь", "перестань"),
# which the exact words missed on 2026-12-19 while the exchange kept answering.
STOP_WORDS = ("стоп", "stop", "хватит")
STOP_STEMS = ("останов", "перестан", "замолч", "прекрат")
_CLAUSE_END = re.compile(r"[,.!?;:]+")


def is_stop(rest: str) -> bool:
    """Whether this utterance tells Mishe to stop: a stop word or a halt word in it.

    The household says it in many shapes -- "Миша, остановитесь", "перестаньте, пожалуйста",
    "вы застряли, остановитесь" -- and the name or a complaint before it must not hide it.
    Words are matched whole (a prefix for the halt stems), so "хватить" is not "хватит".
    """
    words = re.findall(r"\w+", rest.lower())
    return any(w in STOP_WORDS or w.startswith(STOP_STEMS) for w in words)


def single_clause(rest: str) -> bool:
    """Collision guard: a call is one short clause. 'Миша, добрый день, мы смотрим футбол'
    is a greeting followed by talk about the room, not a call; it is left alone."""
    clauses = [c for c in _CLAUSE_END.split(rest.strip()) if c.strip()]
    return len(clauses) <= 1


def intent(rest: str, context: list | None = None) -> str | None:
    """Only these are answered. Anything else is not addressed to Mishe in a way it can answer.

    ``context`` presence (even an empty list) enables the asks-about invitation:
    a single-clause question/explanation request about recent talk. Without context
    the old template-only behaviour is preserved exactly.
    """
    t = ht.tidy(rest)
    if not t:
        return None
    if not single_clause(rest):
        # ASR puts commas into a plain request ("тише, пожалуйста"): a volume word in the first
        # clause still makes it a volume request; other multi-clause talk is left alone
        return "volume" if ht.asks_volume(ht.volume_head(rest)) else None
    if ht.asks_time(t):
        return "time"
    if ht.asks_where(t):
        return "where"
    if ht.greets(t):
        return "greet"
    if ht.small_talk(t):
        return "small_talk"
    if ht.asks_volume(t):
        return "volume"
    if context is not None and ht.asks_about(t):
        return "context"
    return None


def load_state(site: Path) -> dict:
    p = site / WORK / STATE
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        handled = [float(x) for x in doc.get("handled", [])]
    except (OSError, ValueError, TypeError):
        return {"handled": [], "open": []}
    opened = []
    for item in doc.get("open", []) if isinstance(doc.get("open"), list) else []:
        if not isinstance(item, dict):
            continue
        try:
            t = float(item["t"])
            until = float(item.get("until", t + FOLLOWUP_CALL_S))
            last = float(item.get("last", t))
        except (KeyError, TypeError, ValueError):
            continue
        lang = item.get("lang") if item.get("lang") in ("ru", "en") else "ru"
        opened.append({"t": t, "lang": lang, "until": until, "last": last,
                       "started": float(item.get("started", t)), "spoke": item.get("spoke") is True,
                       "turns": int(item.get("turns", 0))})
    return {"handled": handled, "open": opened}


def save_state(site: Path, state: dict) -> None:
    p = site / WORK / STATE
    state["handled"] = sorted(state["handled"])[-HANDLED_KEEP:]
    state["open"] = [c for c in state.get("open", []) if isinstance(c, dict)][-HANDLED_KEEP:]
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state) + "\n", encoding="utf-8")
    tmp.replace(p)


def _own_spans(site: Path) -> list[tuple[float, float]]:
    """Intervals when Mishe's own voice played (ack clips and spoken lines), from the responder log.

    The listener is suspended only while a spoken line plays; the pre-recorded ack clip does not
    take the speaking lock, so a bare-name follow-up must not mistake the ack or an earlier answer
    that came back through the microphone for the caller's next sentence.
    """
    spans = []
    for row in hr._exchanges(site):
        t = row.get("t")
        if not isinstance(t, (int, float)):
            continue
        end = row.get("end")
        if row.get("kind") == "ack":
            # older ack rows carry no end; the clip is one short word, so a start we cannot read
            # (or an end wildly after the call) stays a short span around the ack
            tail = float(end) if isinstance(end, (int, float)) and float(t) <= float(end) <= float(t) + 10 else float(t) + 3.0
            spans.append((float(t) - 1.0, tail + 2.0))
        else:
            tail = float(end) if isinstance(end, (int, float)) and float(t) <= float(end) <= float(t) + 600 else float(t)
            spans.append((float(t) - 1.0, tail + 1.0))
    return spans


def followup_text(site: Path, call: dict, now: float) -> tuple[str, float] | None:
    """The first new transcript row in the conversation and its epoch, or None.

    The row is new when it is after ``call["last"]`` (the newest row already taken into this
    exchange), so an answer never repeats an earlier sentence while the exchange stays open.
    Rows in Mishe's own voice are skipped.
    """
    t0, until = float(call["t"]), float(call["until"])
    since = float(call.get("last", t0))
    edge = min(now, until)
    if edge <= since + 0.5:
        return None
    spans = _own_spans(site)
    for row in tau.recent(site, edge, edge - since):
        epoch = row.get("epoch")
        if not isinstance(epoch, (int, float)) or epoch <= since + 0.5 or epoch > until:
            continue
        if any(a <= epoch <= b for a, b in spans):
            continue
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        rest, had = strip_hint(text)
        if had:
            # another name in the follow-up is a new call, not the request of this one
            if not rest:
                continue
            text = rest
        return text, float(epoch)
    return None


CONVERSATION_SIGNAL = "talk-conversation"


def _conversation_signal(site: Path, call: dict, now: float, ended: str, mins: int) -> None:
    """Tell the speaker mind the exchange ended, so it can review the talk afterwards.

    The value carries what the speaker role needs in the dossier alone: the exchange's start
    and end, how long it ran, how it ended and how many sentences were answered. The full
    transcript stays in the site home, which the charter points the mind to. A failed write is
    said, never swallowed: an unrecorded end would leave the review unasked.
    """
    value = (f"ended {ended}: from {ht.stamp_utc(float(call.get('started', call['t'])))}Z "
             f"to {ht.stamp_utc(now)}Z, {mins} min, {int(call.get('turns', 0))} answered")
    try:
        done = subprocess.run([str(site / "bin" / "mishe"), "signal", "observe", CONVERSATION_SIGNAL,
                               value, "--source", "household_call_watcher", "--reason", ended],
                              capture_output=True, text=True, timeout=30)
        if done.returncode != 0:
            print(f"conversation signal not recorded: {ht.tidy(done.stderr)[:200]}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"conversation signal not recorded: {type(exc).__name__}", file=sys.stderr)


def _close_exchange(site: Path, call: dict, now: float, ended: str,
                    decisions: list[dict], dry_run: bool) -> None:
    """End one exchange: record the signal for review, or the bare-name closure.

    One path for every end -- stop word, quiet, silence, or room talk that addresses nobody --
    so the signal's value and the name-only record cannot drift between them.
    """
    started = call.get("started", call["t"])
    mins = max(1, round((now - float(started)) / 60))
    if dry_run:
        decisions.append({"t": call["t"], "action": "dry-run", "intent": "conversation-ended",
                          "reason": ended})
        return
    _conversation_signal(site, call, now, ended, mins)
    if not call.get("spoke"):
        # the caller said only the name: record the closure so talk-unanswered can tell it
        # apart from an acked call that was dropped without a spoken line
        hr.log_exchange(site, {"t": round(now, 1), "heard": call["t"], "kind": "name-only"}, now)
        decisions.append({"t": call["t"], "action": "skip", "reason": "bare name, no follow-up heard"})
    else:
        decisions.append({"t": call["t"], "action": "conversation-ended", "reason": ended})


TAIL_BYTES = 1 << 20
"""Bytes of the newest audio rows a pass reads.

The log only grows (audio_hint appends one row per listen loop, no retention):
2026-12-13 it was 344k rows / 84 MB and a pass read every line to find the few
new HINT rows. A call is only answerable while younger than CALL_MAX_AGE_S, so
the newest rows are all a pass can act on; 1 MiB holds hours of rows at ~200
bytes each, far past that bound even when another writer is mid-line."""


def tail_lines(p: Path, limit: int | None = None) -> list[str]:
    """The lines of the last ``limit`` bytes (default TAIL_BYTES); the first one is dropped unless it starts the file."""
    limit = TAIL_BYTES if limit is None else limit
    size = p.stat().st_size
    with p.open("rb") as fh:
        fh.seek(max(0, size - limit))
        data = fh.read()
    lines = data.decode("utf-8", errors="replace").splitlines()
    if size > limit and lines:
        lines = lines[1:]
    return lines


def rows(site: Path) -> list[dict]:
    p = site / WORK / AUDIO
    if not p.exists():
        return []
    out = []
    for ln in ht.nonblank_lines("\n".join(tail_lines(p))):
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def once(site: Path, dry_run: bool = False, now: float | None = None) -> list[dict]:
    # One pass at a time: a window may chain a pass while a previous pass is still speaking.
    lock_fh = (site / WORK / LOCK).open("a")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        print(json.dumps({"action": "skip", "reason": "another pass holds the call-watcher lock"}))
        return []
    try:
        return _once(site, dry_run, now)
    finally:
        fcntl.flock(lock_fh, fcntl.LOCK_UN)
        lock_fh.close()


def _once(site: Path, dry_run: bool, now: float | None) -> list[dict]:
    now = time.time() if now is None else now
    state = load_state(site)
    handled = set(state["handled"])
    opened = list(state["open"])
    decisions: list[dict] = []
    for row in rows(site):
        if row.get("status") != "HINT":
            continue
        t = row.get("t")
        if not isinstance(t, (int, float)) or t in handled:
            continue
        if now - t > CALL_MAX_AGE_S:
            handled.add(t)
            continue
        raw = row.get("hint") or row.get("text") or ""
        rest, had = strip_hint(raw)
        lang = row.get("lang") if row.get("lang") in ("ru", "en") else "ru"
        if had and is_stop(rest):
            # the room asked for quiet: the humans' own flag stops every speaking path
            opened = [c for c in opened if c["t"] > t]
            if not dry_run:
                (site / WORK / "speech-quiet.json").write_text(
                    json.dumps({"t": now, "by": "call-watcher stop word", "text": rest[:60]}) + "\n",
                    encoding="utf-8")
                handled.add(t)
            decisions.append({"t": t, "action": "quiet", "reason": "stop word"})
            continue
        # the name first gets its pre-recorded "Yes"; only then is the transcript judged
        acked = hr.ack(site, t, now, dry_run)
        if acked:
            decisions.append(acked)
        context = tau.recent(site, t, 900.0)
        kind = intent(rest, context) if had else None
        if kind is None:
            if not (had and rest):
                if had:
                    if hr.quiet(site):
                        handled.add(t)
                        decisions.append({"t": t, "action": "skip", "reason": "quiet"})
                    else:
                        # a bare name opens a short window for the sentence that follows it
                        opened = [c for c in opened if c["t"] < t]
                        if dry_run:
                            decisions.append({"t": t, "action": "dry-run", "intent": "followup"})
                        else:
                            handled.add(t)
                            opened.append({"t": float(t), "lang": lang, "until": float(t) + FOLLOWUP_CALL_S})
                            decisions.append({"t": t, "action": "followup", "reason": "listening for the request"})
                else:
                    handled.add(t)
                    decisions.append({"t": t, "action": "skip", "reason": "not an answerable call"})
            elif dry_run:
                decisions.append({"t": t, "action": "dry-run", "intent": "mind"})
            else:
                # a free-form request: the mind answers in its own unit, this pass never waits
                opened = [c for c in opened if c["t"] > t]
                handled.add(t)
                decisions.append({"t": t, "action": "mind", "result": vm.launch(site, t, rest, lang, now=now)})
                # the mind answers later, so the exchange stays open for its follow-ups; without this
                # the call closes silently and no talk-conversation record is ever written
                opened.append({"t": float(t), "lang": lang, "last": float(t),
                               "until": now + FOLLOWUP_CALL_S, "started": float(t), "spoke": True})
            continue
        if had and rest:
            opened = [c for c in opened if c["t"] > t]  # a new named call supersedes an open bare name
        answer = hr.reply(rest, lang, site, now, context, dry_run=dry_run)
        if dry_run:
            decisions.append({"t": t, "action": "dry-run", "intent": kind, "reply": answer})
            continue
        rc, target = hr.speak(answer, lang, site)
        decisions.append({"t": t, "action": "spoke" if rc == 0 else "refused", "intent": kind,
                          "reply": answer, "rc": rc, "target": target})
        if rc == 4:
            # a line was in flight: keep the call for a retry while it is still fresh
            continue
        handled.add(t)
        # The exchange stays open after the answer: the next sentence in the window is part of
        # the same conversation, and its end is what the speaker mind reviews.
        opened.append({"t": float(t), "lang": lang, "last": float(t),
                       "until": now + FOLLOWUP_CALL_S, "started": float(t), "spoke": True})
    # the sentence that follows a bare name ("Миша" ... "с тобой можно поговорить?")
    still_open: list[dict] = []
    stop_said = False  # a stop word ends the exchange now, even without the name
    for call in opened:
        if hr.quiet(site):
            decisions.append({"t": call["t"], "action": "skip", "reason": "quiet", "followup": True})
            continue
        heard = followup_text(site, call, now)
        if heard is not None:
            text, heard_t = heard
            t0, lang = call["t"], call["lang"]
            if dry_run:
                decisions.append({"t": t0, "action": "dry-run", "intent": "followup", "heard": text})
                continue
            rest_text, had = strip_hint(text)
            if is_stop(rest_text if had else text):
                (site / WORK / "speech-quiet.json").write_text(
                    json.dumps({"t": now, "by": "call-watcher stop word", "text": rest_text[:60]}) + "\n",
                    encoding="utf-8")
                decisions.append({"t": t0, "action": "quiet", "reason": "stop word", "followup": True})
                stop_said = True
                continue
            context = tau.recent(site, t0, 900.0)
            kind = intent(text, context)
            if kind is None:
                result = vm.launch(site, t0, text, lang, now=now)
                decisions.append({"t": t0, "action": "mind", "result": result, "followup": True})
            else:
                answer = hr.reply(text, lang, site, now, context)
                rc, target = hr.speak(answer, lang, site)
                decisions.append({"t": t0, "action": "spoke" if rc == 0 else "refused", "intent": kind,
                                  "reply": answer, "rc": rc, "target": target, "followup": True})
                if rc == 4:
                    still_open.append(call)
                    continue
            # The exchange stays open for the rest of the conversation, but bounded: room talk
            # (TV, people, words the ear made up around our own voice) used to reopen the window
            # forever and the volume intent kept answering itself (2026-12-19). At the cap it
            # ends on the same closure path as silence.
            turns = int(call.get("turns", 0)) + 1
            started = float(call.get("started", call["t"]))
            if turns > MAX_TURNS or now - started > MAX_EXCHANGE_S:
                _close_exchange(site, call, now, "exchange limit reached", decisions, dry_run)
            else:
                still_open.append({**call, "last": heard_t, "until": now + FOLLOWUP_CALL_S,
                                   "turns": turns,
                                   "spoke": bool(call.get("spoke")) or kind is not None})
        elif now <= call["until"]:
            still_open.append(call)
        else:
            # The exchange is over (stop word, quiet, or a window with no new sentence).
            # talk-conversation is how the speaker mind learns of it and reviews the talk
            # afterwards; a bare name with nothing after it is a separate, named case.
            ended = "stop word" if stop_said else (
                "quiet flag" if hr.quiet(site) else "no new sentence in the window")
            _close_exchange(site, call, now, ended, decisions, dry_run)
    if not dry_run:
        state["handled"] = list(handled)
        state["open"] = still_open
        save_state(site, state)
    for d in decisions:
        print(json.dumps(d, ensure_ascii=False))
    return decisions


def replay_text(site: Path, text: str, now: float | None = None, window_s: float = 900.0,
                dry_run: bool = False) -> list[dict]:
    """Replay invented text as if it had just been heard, through the same call decisions, no sound.

    The text enters as one transcript row at `now` and is judged by the same hint, stop, clause
    and intent rules as a live call; the last `window_s` of the real transcript is appended as
    context exactly as a mind would receive it, but it is never itself answered or marked
    handled. With `dry_run` nothing is spoken or written; otherwise the responder's own gates
    (quiet flags, speaking lock) decide whether a reply is spoken, and every decision is one
    JSON line. The replay never writes the handled state: a replayed row cannot retire a live
    call, and a live row cannot retire a replay.
    """
    now = time.time() if now is None else now
    context = tau.recent(site, now, window_s)
    rest, had = strip_hint(text)
    if had and is_stop(rest):
        decisions = [{"t": now, "action": "quiet", "reason": "stop word"}]
        if not dry_run:
            (site / WORK / "speech-quiet.json").write_text(
                json.dumps({"t": now, "by": "call-watcher stop word (replay)", "text": rest[:60]}) + "\n",
                encoding="utf-8")
    else:
        acked = hr.ack(site, now, now, dry_run)
        kind = intent(rest, context) if had else None
        if kind is None and had and rest:
            if dry_run:
                decisions = [{"t": now, "action": "dry-run", "intent": "mind"}]
            else:
                decisions = [{"t": now, "action": "mind", "result": vm.launch(site, now, rest, "ru", now=now)}]
        elif kind is None:
            decisions = [{"t": now, "action": "skip", "reason": "not an answerable call"}]
        else:
            answer = hr.reply(rest, "ru", site, now, context, dry_run=dry_run)
            if dry_run:
                decisions = [{"t": now, "action": "dry-run", "intent": kind, "reply": answer}]
            else:
                rc, target = hr.speak(answer, "ru", site)
                decisions = [{"t": now, "action": "spoke" if rc == 0 else "refused", "intent": kind,
                              "reply": answer, "rc": rc, "target": target}]
        if acked:
            decisions.insert(0, acked)
    for d in decisions:
        d["context_rows"] = len(context)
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
    rp = sub.add_parser("replay")
    rp.add_argument("--site")
    rp.add_argument("--text", required=True)
    rp.add_argument("--window-minutes", type=float, default=15.0)
    rp.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    site = hr.site_root(a.site)
    if a.cmd == "once":
        once(site, dry_run=a.dry_run)
        return 0
    if a.cmd == "replay":
        replay_text(site, a.text, window_s=a.window_minutes * 60, dry_run=a.dry_run)
        return 0
    while True:
        once(site, dry_run=a.dry_run)
        time.sleep(a.interval)


if __name__ == "__main__":
    raise SystemExit(main())

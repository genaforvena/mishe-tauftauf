#!/usr/bin/env python3
"""Household responder: turn a hint transcript into a short spoken reply, quietly by default.

Silent core (v1). Input is a transcript from audio_hint's HINT row (text from
the hint word onward) plus its language. Output is reply text composed only
from facts Mishe already holds about the house: the current time, where the
last labelled people were (labels.tsv), and the latest activity reading. No
private habit data is used unless asked for explicitly.

Gates, in order, before any spoken line:
  1. quiet flag: SITE/spatial/work/household/quiet.flag present -> never speak.
  2. speaking lock: an in-flight line blocks a second one.
  3. the listener is suspended for the speaking window (speaking.lock holds
     the until-time; audio_hint must not record while it is present).

Hearing the name is acknowledged first, with the pre-recorded clip SITE/spatial/work/household/
ack-yes.mp3 ("Yes!"): no model and no synthesis, only a copy to the Note3 and playback. The same
quiet flags apply. The transcript is judged after that.

Subcommands:
  reply  --text "..." --lang ru|en [--site SITE]     print reply text only (silent)
  test   [--site SITE]                               run stored phrases, no audio
  speak  --text "..." --lang ru|en [--site SITE] [--target note3|bose]
                                                     synth in the clone voice, play via Note3
                                                     (default) or the Bose speaker through the
                                                     goluboytooth hub (refused while quiet.flag exists)

Every exchange is appended to SITE/spatial/work/household/responder.jsonl and
pruned to 24 hours. The transcript stored there is the same text audio_hint
already keeps; no audio is written anywhere.

Usage:
  python tools/household_responder.py test
  python tools/household_responder.py reply --text "Миша, который час?" --lang ru
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The household keeps UTC+3 (phone clock, Rozalia's local time): answer local time, never a UTC stamp.
HOUSE_TZ = dt.timezone(dt.timedelta(hours=3))

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("household_text", _HERE / "household_text.py")
ht = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ht)

WORK = Path("spatial/work/household")
QUIET_FLAG = "quiet.flag"
SPEAK_LOCK = "speaking.lock"
EXCHANGES = "responder.jsonl"
FOLLOWUP_S = 20
KEEP_S = 24 * 3600
ACK_CLIP = "ack-yes.mp3"
ACK_GAP_S = 15  # one utterance can fall into two overlapping segments
SEGMENT_S = 8  # how far a heard row's time may sit from the sound it holds
ADB = "adb"
NOTE3_SERIAL = os.environ.get("MESH_NOTE3_ADB_SERIAL", "4d00553d61ab90b7")
LABEL_MAX_AGE_S = 2 * 3600
ACTIVITY_MAX_AGE_S = 15 * 60
NOTE3_SAY = Path.home() / ".local/bin/mesh-note3-say"
VOICE_SAY = Path.home() / ".local/bin/mesh-voice-say"
NOTE3_PUSH = Path.home() / ".local/bin/mesh-note3-say"  # speaks piper only; see speak()
PIPER = Path(os.environ.get("MESH_PIPER_BIN", str(Path.home() / ".venv-ai/bin/piper")))
PIPER_VOICES = Path.home() / ".local/share/piper-voices"
BOSE_SEND = Path.home() / ".local/bin/netaudio"
BOSE_HOST = os.environ.get("MESH_BOSE_HOST", "127.0.0.1")
BOSE_PORT = os.environ.get("MESH_BOSE_PORT", "47990")
BOSE_RATE = "48000"
SPEAK_TARGETS = ("note3", "bose")

PEOPLE = {
    "ilya": ["ilya", "илья", "илюша"],
    "rozalia": ["rozalia", "розалия"],
    "bruno": ["bruno", "бруно"],
}


def site_root(arg: str | None) -> Path:
    raw = arg or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not raw:
        raise SystemExit("no site: pass --site or set MISHE_SEED_HOME")
    return Path(raw)


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


HUMAN_QUIET_FLAGS = ("speech-quiet.json",)  # written when a household member asks for quiet


def quiet(site: Path) -> bool:
    """Quiet when any quiet flag exists. The humans' own flag (speech-quiet.json) counts, and
    only removing it lifts quiet: a lapsed time never makes Mishe speak on its own."""
    flags = (QUIET_FLAG,) + HUMAN_QUIET_FLAGS
    return any((site / WORK / name).exists() for name in flags)


def latest_locations(site: Path, now: float) -> dict:
    """Last labelled row per person from labels.tsv. Missing or old -> UNKNOWN."""
    path = site / WORK / "labels.tsv"
    if not path.exists():
        return {}
    rows = ht.nonblank_lines(path.read_text(encoding="utf-8", errors="replace"))
    if not rows:
        return {}
    stamp, rest = ht.split_label_row(rows[-1])
    t = ht.utc_epoch(stamp)
    if t is None:
        return {}
    if now - t > LABEL_MAX_AGE_S:
        return {"_stale": True, "_at": stamp}
    out = {"_at": stamp}
    for key, value in ht.label_fields(rest):
        if key in PEOPLE:
            out[key] = value
    return out


def latest_activity(site: Path, now: float) -> dict | None:
    path = site / WORK / "activity.json"
    try:
        doc = ht.parse_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    gen = ht.iso_epoch(doc.get("generated_utc"))
    if gen is None:
        return None
    if now - gen > ACTIVITY_MAX_AGE_S:
        return None
    return doc


def _where_line(lang: str, locs: dict) -> str:
    if not locs or locs.get("_stale"):
        return "Не знаю точно, я давно никого не видела." if lang == "ru" else "I don't know for sure; I haven't seen anyone recently."
    parts = []
    for name in ("ilya", "rozalia", "bruno"):
        if name in locs:
            where = locs[name].replace("_", " ")
            if lang == "ru":
                who = {"ilya": "Илья", "rozalia": "Розалия", "bruno": "Бруно"}[name]
            else:
                who = name.capitalize()
            parts.append(f"{who}: {where}")
    if not parts:
        return "Не знаю, кто где." if lang == "ru" else "I don't know who is where."
    return "; ".join(parts) + "."


def contextual_reply(text: str, lang: str, context: list | None, now: float) -> str:
    """A brief, substantive answer from the recent transcript (talk-to-mishe v1 code layer).

    Quotes the newest relevant row with its local time and says Mishe may have misheard;
    with no usable context it asks who said that, never inventing a speaker. The transcript
    has no speaker, so no name is ever attributed.
    """
    local_now = dt.datetime.fromtimestamp(now, HOUSE_TZ)
    row = ht.newest_relevant(context or [], text)
    if row is not None:
        epoch = row.get("epoch")
        stamp = dt.datetime.fromtimestamp(epoch, HOUSE_TZ).strftime("%H:%M") if isinstance(epoch, (int, float)) else local_now.strftime("%H:%M")
        heard = ht.tidy(str(row.get("text") or ""))[:120]
        if lang == "ru":
            return f"Я услышала в {stamp}: «{heard}». Могу ошибаться — кто это сказал?"
        return f"I heard at {stamp}: \"{heard}\". I may have misheard — who said that?"
    if lang == "ru":
        return "Я тут, слушаю. Про это за последние 15 минут я ничего не разобрала — кто это сказал?"
    return "I'm here and listening. I could not make that out in the last 15 minutes — who said that?"


def reply(text: str, lang: str, site: Path, now: float | None = None, context: list | None = None) -> str:
    """Compose a short reply from house facts. Deterministic; no model call.

    With ``context`` (recent transcript rows), an asks-about invitation gets a contextual
    answer; template intents (time/where/greet/small-talk) keep their exact replies.
    """
    now = time.time() if now is None else now
    t = ht.tidy(text)
    if ht.asks_time(t):
        u = dt.datetime.fromtimestamp(now, HOUSE_TZ).strftime("%H:%M")
        return f"Сейчас {u}." if lang == "ru" else f"It is {u} here."
    if ht.asks_where(t):
        return _where_line(lang, latest_locations(site, now))
    if ht.greets(t):
        return "Привет. Я здесь." if lang == "ru" else "Hi. I'm here."
    if ht.small_talk(t):
        return "Всё тихо и в порядке." if lang == "ru" else "All quiet and fine."
    if context is not None and ht.asks_about(t):
        return contextual_reply(t, lang, context, now)
    return "Повтори, пожалуйста, я не поняла." if lang == "ru" else "Sorry, please say that again."


def _prune(path: Path, now: float) -> None:
    if not path.exists():
        return
    keep = []
    for ln in ht.nonblank_lines(path.read_text(encoding="utf-8")):
        try:
            if now - ht.record_time(ln) <= KEEP_S:
                keep.append(ln)
        except (ValueError, KeyError):
            continue
    path.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")


def log_exchange(site: Path, row: dict, now: float) -> None:
    path = site / WORK / EXCHANGES
    _prune(path, now)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _exchanges(site: Path) -> list[dict]:
    path = site / WORK / EXCHANGES
    if not path.exists():
        return []
    found = []
    for ln in ht.nonblank_lines(path.read_text(encoding="utf-8")):
        try:
            found.append(ht.parse_json(ln))
        except ValueError:
            continue
    return found


def _ack_refusal(site: Path, heard_t: float, now: float) -> str | None:
    """Why this hearing of the name gets no "Yes", or None."""
    if quiet(site):
        return "quiet"
    if not (site / WORK / ACK_CLIP).exists():
        return f"no {ACK_CLIP} clip"
    lock = site / WORK / SPEAK_LOCK
    until = ht.epoch_text(lock.read_text()) if lock.exists() else None
    # the follow-up window after a line is open for calls; only a line still playing blocks
    if until is not None and until - time.time() > FOLLOWUP_S:
        return "a line is in flight"
    for row in _exchanges(site):
        if row.get("kind") == "ack" and (row.get("heard") == heard_t or 0 <= now - row["t"] < ACK_GAP_S):
            return "already acknowledged"
        if row.get("kind") == "spoken" and row["t"] - SEGMENT_S <= heard_t <= row.get("end", row["t"]) + SEGMENT_S:
            return "heard while Mishe was speaking"
    return None


def _adb(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([ADB, "-s", NOTE3_SERIAL, *args], capture_output=True, text=True,
                          timeout=20, stdin=subprocess.DEVNULL)


def ack(site: Path, heard_t: float, now: float | None = None, dry_run: bool = False) -> dict | None:
    """Play the pre-recorded "Yes" for a heard name. Returns the decision, or None when refused."""
    now = time.time() if now is None else now
    refusal = _ack_refusal(site, heard_t, now)
    if refusal is not None:
        print(f"no ack: {refusal}", file=sys.stderr)
        return None
    if dry_run:
        return {"t": heard_t, "action": "ack", "clip": ACK_CLIP}
    # a rotating name: the phone's player does not restart a file it already has open
    remote = f"/sdcard/mesh-ack-{int(now) % 10}.mp3"
    try:
        done = _adb("push", str(site / WORK / ACK_CLIP), remote)
        if done.returncode == 0:
            done = _adb("shell", f"am start -a android.intent.action.VIEW -d file://{remote}"
                                 " -t audio/mpeg; input keyevent 126")
        played = done.returncode == 0 and "Starting" in done.stdout + done.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"ack playback failed: {exc}", file=sys.stderr)
        played = False
    log_exchange(site, {"t": round(now, 1), "heard": heard_t, "kind": "ack" if played else "ack-failed"}, now)
    return {"t": heard_t, "action": "ack" if played else "ack-failed", "clip": ACK_CLIP}


def _piper_voice() -> Path | None:
    """First usable piper voice: explicit env, then ru voices, then any .onnx."""
    explicit = os.environ.get("MESH_PIPER_VOICE")
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    for name in ("ru_RU-ruslan-medium.onnx", "ru_RU-dmitri-medium.onnx"):
        candidate = PIPER_VOICES / name
        if candidate.is_file():
            return candidate
    for candidate in sorted(PIPER_VOICES.glob("*.onnx")):
        if candidate.is_file():
            return candidate
    return None


def _synth_wav(text: str, wav: Path) -> tuple[bool, str]:
    """Synthesize text to wav: clone daemon first, piper fallback (noted, not silent)."""
    if VOICE_SAY.exists():
        said = subprocess.run([str(VOICE_SAY), text, str(wav)], capture_output=True, text=True,
                              timeout=240, stdin=subprocess.DEVNULL)
        if said.returncode == 0 and wav.exists() and wav.stat().st_size > 0:
            return True, "clone"
    voice = _piper_voice()
    if not PIPER.exists() or voice is None:
        return False, "no clone and no piper voice model"
    said = subprocess.run([str(PIPER), "-m", str(voice), "-f", str(wav)], capture_output=True,
                          text=True, timeout=240, input=text + "\n")
    if said.returncode != 0 or not wav.exists() or wav.stat().st_size == 0:
        return False, f"piper rc={said.returncode}: {ht.tidy(said.stderr)[:200]}"
    return True, "piper"


def _play_bose(text: str) -> int:
    """Speak through the Bose speaker via the goluboytooth hub (raw 48 kHz stereo s16le)."""
    if not BOSE_SEND.exists():
        print(f"bose send missing: {BOSE_SEND}", file=sys.stderr)
        return 5
    with tempfile.TemporaryDirectory(prefix="mishe-bose-") as tmp:
        wav = Path(tmp) / "line.wav"
        ok, note = _synth_wav(text, wav)
        if not ok:
            print(f"bose synth failed: {note}", file=sys.stderr)
            return 5
        if note == "piper":
            print("bose synth: clone unavailable, used piper fallback", file=sys.stderr)
        pcm = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(wav), "-f", "s16le",
             "-ar", BOSE_RATE, "-ac", "2", "-"],
            capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        if pcm.returncode != 0 or not pcm.stdout:
            print(f"bose pcm conversion failed rc={pcm.returncode}: {pcm.stderr[:200]!r}",
                  file=sys.stderr)
            return 5
        sent = subprocess.run([str(BOSE_SEND), "send", BOSE_HOST, BOSE_PORT], input=pcm.stdout,
                              capture_output=True, timeout=240)
        if sent.returncode != 0:
            print(f"bose send rc={sent.returncode}: {sent.stderr[:200]!r}", file=sys.stderr)
            return 5
    return 0


def speak(text: str, lang: str, site: Path, target: str = "note3") -> int:
    """Quiet check, lock, synth in the clone voice, play. Returns a process rc.

    ``target`` selects the room output: ``note3`` (default) plays through mesh-note3-say,
    ``bose`` streams raw PCM to the goluboytooth hub (netaudio send) for the Bose speaker.
    Both share the quiet-flag and speaking-lock gates.
    """
    if target not in SPEAK_TARGETS:
        print(f"unknown speak target: {target}", file=sys.stderr)
        return 2
    if quiet(site):
        print("refused: quiet.flag present", file=sys.stderr)
        return 3
    lock = site / WORK / SPEAK_LOCK
    now = time.time()
    if lock.exists():
        until = ht.epoch_text(lock.read_text())
        if until is not None and until > now:
            print("refused: a line is already in flight", file=sys.stderr)
            return 4
    # suspend the listener for the speaking window plus the follow-up window
    lock.write_text(str(now + 60 + FOLLOWUP_S))
    try:
        if target == "bose":
            rc = _play_bose(text)
            if rc != 0:
                return rc
        else:
            # mesh-note3-say synthesizes in the cloned voice and plays it on the Note3 itself
            play = subprocess.run([str(NOTE3_SAY), text], capture_output=True, text=True, timeout=240,
                                  stdin=subprocess.DEVNULL)
            if play.returncode != 0:
                print(f"note3 speak rc={play.returncode}: {ht.tidy(play.stderr)[:200]}", file=sys.stderr)
                return 5
        return 0
    finally:
        # the follow-up window stays open for FOLLOWUP_S after the line
        lock.write_text(str(time.time() + FOLLOWUP_S))
        log_exchange(site, {"t": round(now, 1), "lang": lang, "reply": text, "kind": "spoken",
                           "target": target, "end": round(time.time(), 1)}, now)


def test(site: Path) -> int:
    cases = [
        ("Миша, который час?", "ru", "Сейчас"),
        ("Mishe, what time is it?", "en", "It is"),
        ("Миша, где Илья?", "ru", None),
        ("Привет, Миша", "ru", "Привет"),
        ("бла бла непонятно", "ru", "Повтори"),
    ]
    failed = 0
    for text, lang, want in cases:
        out = reply(text, lang, site)
        ok = want is None or want in out
        failed += 0 if ok else 1
        print(("PASS" if ok else "FAIL"), repr(text), "->", repr(out))
    print("quiet flag present:", quiet(site))
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("reply", "speak", "test"):
        sp = sub.add_parser(name)
        sp.add_argument("--site")
        if name != "test":
            sp.add_argument("--text", required=True)
            sp.add_argument("--lang", choices=["ru", "en"], default="ru")
        if name == "speak":
            sp.add_argument("--target", choices=list(SPEAK_TARGETS), default="note3")
    a = ht.parse_argv(p, argv)
    site = site_root(a.site)
    if a.cmd == "test":
        return test(site)
    if a.cmd == "reply":
        out = reply(a.text, a.lang, site)
        print(out)
        return 0
    # `speak` speaks the text it is given, as its usage line and every in-process caller do.
    # Routing it through `reply` first answered with a model-generated line instead, so a
    # requested line was never the one spoken (measured 2026-12-19: --target bose logged
    # "Повтори, пожалуйста" while rc was 0).
    return speak(a.text, a.lang, site, target=a.target)


if __name__ == "__main__":
    raise SystemExit(main())

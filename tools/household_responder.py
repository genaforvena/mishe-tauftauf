#!/usr/bin/env python3
"""Household mouth: acknowledge a call and speak one line through the room speaker.

The watcher plays the pre-recorded "Yes" clip when the name is called; the speaker mind
speaks its answers by running this tool. Both use the same gates:

  1. quiet flag: SITE/spatial/work/household/quiet.flag or speech-quiet.json -> never speak.
     A no-ack.flag in the same directory silences only the pre-recorded "Yes" clip; a spoken
     line still plays (household asked to remove the beep, 2026-12-31).
  2. speaking lock: an in-flight line blocks a second one.
  3. the listener is suspended while a line plays (speaking.lock holds the until-time; the
     listener must not transcribe Mishe's own voice).

Both the ack and every spoken line go to the Bose speaker through the goluboytooth hub; the
Note3 plays only as the fallback when the speaker's link is down or its send fails (Ilya,
2026-12-19). The output that actually played is logged to
SITE/spatial/work/household/responder.jsonl (pruned to 24 hours); no audio is written anywhere.

Subcommands:
  speak  --text "..." --lang ru|en [--site SITE] [--target bose|note3]
                                                      synth in the fast female voice, play via the Bose
                                                      speaker (default) or, explicitly, the Note3
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("household_text", _HERE / "household_text.py")
ht = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ht)

WORK = Path("spatial/work/household")
QUIET_FLAG = "quiet.flag"
#: The humans asked (2026-12-31 16:26Z) to remove the beep: this flag silences only the
#: pre-recorded "Yes" clip, never a spoken line.
NO_ACK_FLAG = "no-ack.flag"
SPEAK_LOCK = "speaking.lock"
SELFTEST_WINDOW = "selftest.window.json"
EXCHANGES = "responder.jsonl"
KEEP_S = 24 * 3600
ACK_CLIP = "ack-yes.mp3"
ACK_GAP_S = 15  # one utterance can fall into two overlapping segments
SEGMENT_S = 8  # how far a heard row's time may sit from the sound it holds
ADB = "adb"
NOTE3_SERIAL = os.environ.get("MESH_NOTE3_ADB_SERIAL", "4d00553d61ab90b7")
TTS_SAY = Path(os.environ.get("MESH_TTS_BIN", str(Path.home() / ".mesh/tts-venv/bin/tiny-voca-ru-speak")))
TTS_MODEL = Path(os.environ.get("MESH_TTS_MODEL", str(Path.home() / ".mesh/models/tts/tiny-voca-ru")))
TTS_VOICE = os.environ.get("MESH_TTS_VOICE", "F")
TTS_STRESS = os.environ.get("MESH_TTS_STRESS", "lite")
PIPER = Path(os.environ.get("MESH_PIPER_BIN", str(Path.home() / ".venv-ai/bin/piper")))
PIPER_VOICES = Path.home() / ".local/share/piper-voices"
BOSE_SEND = Path.home() / ".local/bin/netaudio"
BOSE_HOST = os.environ.get("MESH_BOSE_HOST", "127.0.0.1")
BOSE_PORT = os.environ.get("MESH_BOSE_PORT", "47990")
BOSE_RATE = "48000"
SPEAK_TARGETS = ("bose", "note3")
#: The speaker's own transport: gbt's bridge receives on this port and plays to the speaker sink only.
BOSE_LINK_STATUS = Path.home() / ".config" / "goluboytooth" / "link-status"
GBT_STREAM_STATUS = Path.home() / ".config" / "goluboytooth" / "stream-status"
GBT_STATUS_STALE_S = 15.0
CAPTURE_RELEASE_TIMEOUT_S = 3.0
#: The fast TTS gets this long before the piper fallback; a loaded host (4 cores, load ~35 on
#: 2026-12-21) pushed every line past the old fixed 30 s and each answer cost ~2.5 min on piper.
TTS_TIMEOUT_S = float(os.environ.get("MESH_TTS_TIMEOUT_S", "60"))

#: The Bose card and the wideband playback profile. HFP is for the microphone; a line played
#: while the card sits on HFP is narrowband and raspy (room, 2026-12-20: "стало намного лучше"
#: after forcing A2DP by hand). Missing card/tool is UNKNOWN and never blocks speech.
BOSE_CARD = os.environ.get("MESH_BOSE_CARD", "bluez_card.28_11_A5_B8_9E_A2")
BOSE_PLAY_PROFILE = "a2dp-sink"
PACTL = "pactl"

PROFILE_SETTLE_TIMEOUT_S = 3.0


def ensure_play_profile(card: str = BOSE_CARD, profile: str = BOSE_PLAY_PROFILE) -> str:
    """Put the speaker card on the playback profile before a line; "" when it is (or may be).

    ``wait_capture_released`` waits for the bridge to drop capture, but the card can still be
    on a headset profile, which plays the reply narrowband. This sets A2DP explicitly and then
    waits (bounded) until the bridge reports the stream on the speaker sink with capture
    ended: ``pactl set-card-profile`` returns before the switch completes, and a stream
    started mid-switch is raspy and cut (room, 2026-12-20: "звук хрипит и обрывается").
    A missing pactl, an absent card or a failed switch is only printed: never refuse speech.
    Returns the cause when the profile could not be set, so the row can carry it: the bridge
    status reads linked and flowing in any profile, so a narrowband or silent-mic line is
    otherwise indistinguishable from a healthy one in the log (2026-12-21 10:41Z).
    """
    try:
        done = subprocess.run([PACTL, "set-card-profile", card, profile],
                              capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"card profile not set ({exc}): speaking as is", file=sys.stderr)
        return f"card profile not set: {exc}"[:200]
    if done.returncode != 0:
        print(f"card profile not set rc={done.returncode}: {done.stderr[:200]!r}", file=sys.stderr)
        return f"card profile not set rc={done.returncode}: {ht.tidy(done.stderr)[:160]}"
    wait_play_route()
    return ""


def _wait_bridge(wanted, timeout: float) -> None:
    """Poll stream-status until ``wanted(capture_active, linked)`` holds; UNKNOWN never waits.

    Missing, stale or malformed status stops the wait at once: the bridge's silence is not
    evidence about the route, and speech is never delayed on it.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            text = GBT_STREAM_STATUS.read_text(encoding="utf-8")
        except OSError:
            return
        written, active = ht.bridge_stream_status(text)
        if written is None or active is None or abs(time.time() - written) > GBT_STATUS_STALE_S:
            return
        if wanted(active, ht.bridge_stream_linked(text)):
            return
        left = deadline - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(0.1, left))


def wait_play_route(timeout: float = PROFILE_SETTLE_TIMEOUT_S) -> None:
    """Wait until the bridge publishes capture ended and the stream on the speaker sink."""
    _wait_bridge(lambda active, linked: active is False and linked is True, timeout)


def wait_capture_released(timeout: float = CAPTURE_RELEASE_TIMEOUT_S) -> None:
    """Wait for the bridge to drop the Bose capture (HFP) profile before playing a line.

    A listener holds capture.fifo open, keeping the card on headset-head-unit-msbc; speech
    during capture is narrowband and switching mid-line glitches the start of a reply.
    Writing speaking.lock makes the listener close capture.fifo, so wait briefly until
    stream-status reports no capture_device. Missing, stale or malformed status is UNKNOWN:
    never delay speech on it.
    """
    _wait_bridge(lambda active, linked: active is False, timeout)


def speak_target() -> str:
    """Which room output a line is meant for now: ``bose``, or ``note3`` when the speaker is gone.

    Ilya, 2026-12-19: the Bose speaker is Mishe's mouth and the Note3 is only its fallback. The
    bridge's own word (``connected`` in gbt's link-status) is the cheapest usable evidence and is
    the file the speaker-usage duty reads; an unreadable file is UNKNOWN, which falls back too.
    The word cannot tell a misrouted bridge from a healthy one, so ``speak()`` falls back once
    more when the send itself fails. ``MESH_SPEAK_TARGET=note3`` pins the fallback on purpose.
    """
    if os.environ.get("MESH_SPEAK_TARGET", "").casefold() == "note3":
        return "note3"
    try:
        linked = ht.link_state(BOSE_LINK_STATUS.read_text(encoding="utf-8")) == ht.GBL_CONNECTED
    except OSError:
        linked = False
    if linked:
        return "bose"
    print("bose link is not connected: speaking on note3", file=sys.stderr)
    return "note3"


def site_root(arg: str | None) -> Path:
    raw = arg or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not raw:
        raise SystemExit("no site: pass --site or set MISHE_SEED_HOME")
    return Path(raw)


HUMAN_QUIET_FLAGS = ("speech-quiet.json",)  # written when a household member asks for quiet


def quiet(site: Path) -> bool:
    """Quiet when any quiet flag exists. The humans' own flag (speech-quiet.json) counts, and
    only removing it lifts quiet: a lapsed time never makes Mishe speak on its own."""
    flags = (QUIET_FLAG,) + HUMAN_QUIET_FLAGS
    return any((site / WORK / name).exists() for name in flags)


def selftest_active(site: Path, now: float | None = None) -> str | None:
    """Why the mouth must stay quiet now (a calibration self-test is speaking), or None."""
    now = time.time() if now is None else now
    try:
        doc = ht.parse_json((site / WORK / SELFTEST_WINDOW).read_text(encoding="utf-8"))
        since, until = float(doc["since"]), float(doc["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return "self-test in progress" if since - 2.0 <= now <= until + 2.0 else None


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


def _lock_refusal(site: Path, now: float) -> str | None:
    """Why a new line cannot take the speaking lock now, or None when it can.

    A line still playing blocks a new sound; an ended line's stamp is in the past, and a
    dead writer's stamp is stale rather than in flight (see ``_stale_lock``).
    """
    lock = site / WORK / SPEAK_LOCK
    until = ht.epoch_text(lock.read_text()) if lock.exists() else None
    if until is not None and until > now and not _stale_lock(lock, until, now):
        return "a line is in flight"
    return None


def _ack_refusal(site: Path, heard_t: float, now: float) -> str | None:
    """Why this hearing of the name gets no "Yes", or None."""
    if (site / WORK / NO_ACK_FLAG).exists():
        return "ack disabled by no-ack.flag"
    if quiet(site):
        return "quiet"
    test = selftest_active(site, now)
    if test:
        return test
    if not (site / WORK / ACK_CLIP).exists():
        return f"no {ACK_CLIP} clip"
    held = _lock_refusal(site, now)
    if held is not None:
        return held
    for row in _exchanges(site):
        if row.get("kind") == "ack" and (row.get("heard") == heard_t or 0 <= now - row["t"] < ACK_GAP_S):
            return "already acknowledged"
        if row.get("kind") == "spoken" and row["t"] - SEGMENT_S <= heard_t <= row.get("end", row["t"]) + SEGMENT_S:
            return "heard while Mishe was speaking"
    return None


def _stale_lock(lock: Path, until: float | None, now: float) -> bool:
    """A future stamp whose writer is gone: killed mid-line, the refresh stopped and the
    stamp sits up to 60 s ahead, refusing every call until it expires.

    The writer's pid sits beside the lock; an absent or unreadable pid file is UNKNOWN and
    honours the lock, so a missing sidecar never lets two lines overlap.
    """
    if until is None or until <= now:
        return False
    pid = ht.epoch_text(lock.with_name(lock.name + ".pid").read_text()
                        if lock.with_name(lock.name + ".pid").exists() else "")
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except (PermissionError, OSError):
        return False  # alive or cannot tell: honour the lock
    return False


def _adb(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([ADB, "-s", NOTE3_SERIAL, *args], capture_output=True, text=True,
                          timeout=20, stdin=subprocess.DEVNULL)


def _adb_text(done: subprocess.CompletedProcess, limit: int = 160) -> str:
    """adb prints errors on stdout as well as stderr (1.0.41: 'failed to get feature set' on stdout)."""
    return " ".join(part for part in (ht.tidy(done.stderr), ht.tidy(done.stdout)) if part)[:limit]


_CLIP_BOSE_WHY = ""  # cause of the last failed ack clip send
_CLIP_NOTE3_WHY = ""  # cause of the last failed ack clip play on the Note3


def _play_clip_bose(clip: Path) -> int:
    """Play a pre-recorded clip on the Bose speaker through the hub: no synthesis, the clip's own audio."""
    global _CLIP_BOSE_WHY
    _CLIP_BOSE_WHY = ""
    if not BOSE_SEND.exists():
        _CLIP_BOSE_WHY = f"send missing: {BOSE_SEND}"
        print(f"bose send missing: {BOSE_SEND}", file=sys.stderr)
        return 5
    pcm = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(clip), "-f", "s16le",
         "-ar", BOSE_RATE, "-ac", "2", "-"],
        capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    if pcm.returncode != 0 or not pcm.stdout:
        _CLIP_BOSE_WHY = f"pcm conversion rc={pcm.returncode}: {pcm.stderr[:120]!r}"
        print(f"ack pcm conversion failed rc={pcm.returncode}: {pcm.stderr[:200]!r}", file=sys.stderr)
        return 5
    sent = subprocess.run([str(BOSE_SEND), "send", BOSE_HOST, BOSE_PORT], input=pcm.stdout,
                          capture_output=True, timeout=240)
    if sent.returncode != 0:
        _CLIP_BOSE_WHY = f"netaudio send rc={sent.returncode}: {sent.stderr[:160]!r}"
        print(f"ack bose send rc={sent.returncode}: {sent.stderr[:200]!r}", file=sys.stderr)
        return 5
    return 0


def _play_clip_note3(site: Path, now: float) -> int:
    """The Note3 fallback: push the clip under a rotating name and start it with a media intent.

    A rotating name matters: the phone's player does not restart a file it already has open.
    Returns the process rc (0 when it started) and keeps the cause for the log row.
    """
    global _CLIP_NOTE3_WHY
    _CLIP_NOTE3_WHY = ""
    remote = f"/sdcard/mesh-ack-{int(now) % 10}.mp3"
    try:
        done = _adb("push", str(site / WORK / ACK_CLIP), remote)
        if done.returncode != 0:
            _CLIP_NOTE3_WHY = f"adb push failed rc={done.returncode}: {_adb_text(done)}"
            print(f"ack note3 push failed rc={done.returncode}: {_adb_text(done, 200)}",
                  file=sys.stderr)
            return 5
        done = _adb("shell", f"am start -a android.intent.action.VIEW -d file://{remote}"
                             " -t audio/mpeg; input keyevent 126")
        if done.returncode != 0 or "Starting" not in done.stdout + done.stderr:
            _CLIP_NOTE3_WHY = f"play failed rc={done.returncode}: {_adb_text(done)}"
            print(f"ack note3 play failed rc={done.returncode}: {_adb_text(done, 200)}",
                  file=sys.stderr)
            return 5
    except (OSError, subprocess.TimeoutExpired) as exc:
        _CLIP_NOTE3_WHY = f"ack playback failed: {exc}"
        print(f"ack playback failed: {exc}", file=sys.stderr)
        return 5
    return 0


def ack(site: Path, heard_t: float, now: float | None = None, dry_run: bool = False) -> dict | None:
    """Play the pre-recorded "Yes" for a heard name. Returns the decision, or None when refused.

    The clip plays on the Bose speaker like every line; the Note3 plays it when the speaker's
    link is down or the send fails, and the log records the output that actually played it.

    The clip holds the speaking lock while it plays, exactly like a spoken line: without it the
    listener keeps capture (HFP) open and the short "Yes" comes out narrowband and raspy.
    """
    now = time.time() if now is None else now
    refusal = _ack_refusal(site, heard_t, now)
    if refusal is not None:
        print(f"no ack: {refusal}", file=sys.stderr)
        return None
    if dry_run:
        return {"t": heard_t, "action": "ack", "clip": ACK_CLIP}
    lock = site / WORK / SPEAK_LOCK
    # the listener records nothing while this holds; released as soon as the clip ended.
    # The pid beside the lock lets the next caller tell a dead writer's stamp from a live line.
    lock.with_name(lock.name + ".pid").write_text(str(os.getpid()))
    lock.write_text(str(now + 60))
    target = speak_target()
    profile_why = ""
    why = ""
    rc = 0
    try:
        if target == "bose":
            wait_capture_released()
            profile_why = ensure_play_profile()
        if target == "bose":
            rc = _play_clip_bose(site / WORK / ACK_CLIP)
            if rc != 0:
                why = _CLIP_BOSE_WHY or f"rc={rc}"
                print(f"ack send failed ({why}): playing on note3 instead", file=sys.stderr)
                target = "note3"
                rc = _play_clip_note3(site, now)
        else:
            rc = _play_clip_note3(site, now)
        played = rc == 0
    finally:
        lock.write_text(str(time.time()))
    row = {"t": round(now, 1), "heard": heard_t, "kind": "ack" if played else "ack-failed",
           "target": target, "end": round(time.time(), 1)}
    if rc != 0:
        row["rc"] = rc
    if why:
        row["bose_why"] = why
    if rc != 0 and target == "note3" and _CLIP_NOTE3_WHY:
        row["note3_why"] = _CLIP_NOTE3_WHY
    if profile_why:
        row["profile_why"] = profile_why
    log_exchange(site, row, now)
    return {"t": heard_t, "action": "ack" if played else "ack-failed", "clip": ACK_CLIP, "target": target}


def _piper_voice() -> Path | None:
    """First usable piper voice: explicit env, then the female Russian voice, then any .onnx."""
    explicit = os.environ.get("MESH_PIPER_VOICE")
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    for name in ("ru_RU-irina-medium.onnx", "ru_RU-denis-medium.onnx",
                 "ru_RU-dmitri-medium.onnx", "ru_RU-ruslan-medium.onnx"):
        candidate = PIPER_VOICES / name
        if candidate.is_file():
            return candidate
    for candidate in sorted(PIPER_VOICES.glob("*.onnx")):
        if candidate.is_file():
            return candidate
    return None


def _synth_wav(text: str, wav: Path) -> tuple[bool, str]:
    """Synthesize text to wav: fast female Russian model first, female piper fallback."""
    detail = "fast tts unavailable"
    if TTS_SAY.exists() and TTS_MODEL.is_dir():
        try:
            said = subprocess.run(
                [str(TTS_SAY), "--model", str(TTS_MODEL), "--backend", "onnx",
                 "--voice", TTS_VOICE, "--stress", TTS_STRESS,
                 f"--text={text}", "--output", str(wav)],
                capture_output=True, text=True, timeout=TTS_TIMEOUT_S,
                stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            detail = f"fast tts failed: {type(exc).__name__}: {exc}"
        else:
            if said.returncode == 0 and wav.exists() and wav.stat().st_size > 0:
                return True, "tiny-voca"
            detail = f"fast tts rc={said.returncode}: {ht.tidy(said.stderr)[:200]}"
    print(f"{detail}; trying piper fallback", file=sys.stderr)
    voice = _piper_voice()
    if not PIPER.exists() or voice is None:
        return False, f"{detail}; no piper voice model"
    said = subprocess.run([str(PIPER), "-m", str(voice), "-f", str(wav)], capture_output=True,
                          text=True, timeout=240, input=text + "\n")
    if said.returncode != 0 or not wav.exists() or wav.stat().st_size == 0:
        return False, f"{detail}; piper rc={said.returncode}: {ht.tidy(said.stderr)[:200]}"
    return True, "piper"


_BOSE_WHY = ""  # cause of the last failed Bose send, kept so the fallback row can name it
_NOTE3_WHY = ""  # cause of the last failed Note3 play, kept so a failed line can name it
_BOSE_TTS: dict = {}  # synth engine and seconds of the last Bose line, for the spoken row


def _bose_pcm(text: str) -> tuple[bool, bytes, str]:
    """Synthesize one line and convert it to the hub's raw 48 kHz stereo s16le."""
    global _BOSE_TTS
    _BOSE_TTS = {}
    with tempfile.TemporaryDirectory(prefix="mishe-bose-") as tmp:
        wav = Path(tmp) / "line.wav"
        started = time.monotonic()
        ok, note = _synth_wav(text, wav)
        _BOSE_TTS = {"tts": note if ok else "failed",
                     "tts_s": round(time.monotonic() - started, 1)}
        if not ok:
            print(f"bose synth failed: {note}", file=sys.stderr)
            return False, b"", f"synth failed: {note}"[:200]
        if note == "piper":
            print("bose synth: fast TTS unavailable, used piper fallback", file=sys.stderr)
        pcm = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(wav), "-f", "s16le",
             "-ar", BOSE_RATE, "-ac", "2", "-"],
            capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        if pcm.returncode != 0 or not pcm.stdout:
            print(f"bose pcm conversion failed rc={pcm.returncode}: {pcm.stderr[:200]!r}",
                  file=sys.stderr)
            return False, b"", f"pcm conversion rc={pcm.returncode}: {pcm.stderr[:120]!r}"
        return True, pcm.stdout, ""


def _play_bose(text: str) -> int:
    """Speak through the Bose speaker via the goluboytooth hub (raw 48 kHz stereo s16le)."""
    global _BOSE_WHY
    _BOSE_WHY = ""
    if not BOSE_SEND.exists():
        _BOSE_WHY = f"send missing: {BOSE_SEND}"
        print(f"bose send missing: {BOSE_SEND}", file=sys.stderr)
        return 5
    started = time.monotonic()
    ok, pcm, why = _bose_pcm(text)
    synth_s = time.monotonic() - started
    if not ok:
        _BOSE_WHY = why
        return 5
    started = time.monotonic()
    sent = subprocess.run([str(BOSE_SEND), "send", BOSE_HOST, BOSE_PORT], input=pcm,
                          capture_output=True, timeout=240)
    send_s = time.monotonic() - started
    _BOSE_TTS.update({"pcm_s": round(len(pcm) / (int(BOSE_RATE) * 4), 1),
                      "synth_s": round(synth_s, 1), "send_s": round(send_s, 1)})
    if sent.returncode != 0:
        _BOSE_WHY = f"netaudio send rc={sent.returncode}: {sent.stderr[:160]!r}"
        print(f"bose send rc={sent.returncode}: {sent.stderr[:200]!r}", file=sys.stderr)
        return 5
    return 0


def play_bose_while_listening(text: str) -> int:
    """Stream a self-test line to the hub while the listener keeps capture open.

    No speaking lock and no A2DP switch: the calibration needs the Bose microphone
    capturing while its speaker plays, so the stream stays on the open bridge path.
    """
    if not BOSE_SEND.exists():
        print(f"bose send missing: {BOSE_SEND}", file=sys.stderr)
        return 5
    ok, pcm, why = _bose_pcm(text)
    if not ok:
        return 5
    sent = subprocess.run([str(BOSE_SEND), "send", BOSE_HOST, BOSE_PORT], input=pcm,
                          capture_output=True, timeout=240)
    if sent.returncode != 0:
        print(f"bose send rc={sent.returncode}: {sent.stderr[:200]!r}", file=sys.stderr)
        return 5
    return 0


def _play_note3(text: str) -> int:
    """Speak on the Note3: synthesize the same female voice, encode mp3, push and play via adb."""
    global _NOTE3_WHY
    _NOTE3_WHY = ""
    with tempfile.TemporaryDirectory(prefix="mishe-note3-") as tmp:
        wav = Path(tmp) / "line.wav"
        ok, note = _synth_wav(text, wav)
        if not ok:
            _NOTE3_WHY = f"synth failed: {note}"
            print(f"note3 synth failed: {note}", file=sys.stderr)
            return 5
        mp3 = Path(tmp) / "line.mp3"
        conv = subprocess.run(
            ["ffmpeg", "-y", "-nostdin", "-v", "error", "-i", str(wav), "-ar", "44100",
             "-ac", "2", "-b:a", "128k", str(mp3)],
            capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        if conv.returncode != 0 or not mp3.exists() or mp3.stat().st_size == 0:
            _NOTE3_WHY = f"mp3 encode rc={conv.returncode}: {ht.tidy(conv.stderr)[:160]}"
            print(f"note3 mp3 encode failed rc={conv.returncode}: {ht.tidy(conv.stderr)[:200]}",
                  file=sys.stderr)
            return 5
        remote = f"/sdcard/mesh-voice-{int(time.time() * 1000)}.mp3"
        pushed = _adb("push", str(mp3), remote)
        if pushed.returncode != 0:
            _NOTE3_WHY = f"adb push failed: {_adb_text(pushed)}"
            print(f"note3 adb push failed: {_adb_text(pushed, 200)}", file=sys.stderr)
            return 5
        play = _adb("shell", f"am start -a android.intent.action.VIEW -d file://{remote}"
                             " -t audio/mpeg; input keyevent 126")
        if play.returncode != 0 or "Starting" not in play.stdout + play.stderr:
            _NOTE3_WHY = f"play failed rc={play.returncode}: {_adb_text(play)}"
            print(f"note3 play failed rc={play.returncode}: {_adb_text(play, 200)}",
                  file=sys.stderr)
            return 5
    return 0


def _play(target: str, text: str) -> int:
    """One line on one output: ``bose`` through the gbt hub, ``note3`` through adb."""
    return _play_bose(text) if target == "bose" else _play_note3(text)


def speak(text: str, lang: str, site: Path, target: str | None = None) -> tuple[int, str]:
    """Quiet check, lock, synth in the fast female voice, play. Returns (process rc, target used).

    ``target`` None picks the room output through ``speak_target()``: the Bose speaker, with the
    Note3 only as its fallback. A failed send on the speaker is retried once on the Note3 and
    the log records the output the line actually reached. Both outputs share the quiet-flag and
    speaking-lock gates.

    The lock keeps the listener deaf only while the line is playing and is released when it
    ends, so the next sentence of the conversation is still heard.
    """
    if target is not None and target not in SPEAK_TARGETS:
        print(f"unknown speak target: {target}", file=sys.stderr)
        return 2, target
    if quiet(site):
        print("refused: quiet.flag present", file=sys.stderr)
        return 3, target or speak_target()
    now = time.time()
    test = selftest_active(site, now)
    if test:
        print(f"refused: {test}", file=sys.stderr)
        return 3, target or speak_target()
    lock = site / WORK / SPEAK_LOCK
    held = _lock_refusal(site, now)
    if held is not None:
        print(f"refused: {held}", file=sys.stderr)
        return 4, target or speak_target()
    # the listener records nothing while this holds; the finally clause releases it when the line
    # ends. The pid beside the lock lets the next caller tell a dead writer's stamp from a live line.
    lock.with_name(lock.name + ".pid").write_text(str(os.getpid()))
    lock.write_text(str(now + 60))
    stop_refresh = threading.Event()

    def refresh_lock() -> None:
        while not stop_refresh.wait(5):
            try:
                lock.write_text(str(time.time() + 60))
            except OSError:
                pass

    refresher = threading.Thread(target=refresh_lock, daemon=True)
    refresher.start()
    used = target or speak_target()
    why = ""
    profile_why = ""
    rc = 5
    try:
        if used == "bose":
            wait_capture_released()
            profile_why = ensure_play_profile()
        rc = _play(used, text)
        if rc != 0 and used == "bose":
            why = _BOSE_WHY or f"rc={rc}"
            print(f"bose send failed ({why}): speaking on note3 instead", file=sys.stderr)
            used = "note3"
            rc = _play(used, text)
        return rc, used
    finally:
        stop_refresh.set()
        refresher.join(timeout=1)
        lock.write_text(str(time.time()))
        row = {"t": round(now, 1), "lang": lang, "reply": text,
               "kind": "spoken" if rc == 0 else "spoken-failed",
               "target": used, "end": round(time.time(), 1)}
        if rc != 0:
            row["rc"] = rc
        if why:
            row["bose_why"] = why
        if rc != 0 and used == "note3" and _NOTE3_WHY:
            row["note3_why"] = _NOTE3_WHY
        if profile_why:
            row["profile_why"] = profile_why
        row.update(_BOSE_TTS)  # tts engine and seconds; empty when the Bose path never synthesized
        log_exchange(site, row, now)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("speak")
    sp.add_argument("--site")
    sp.add_argument("--text", required=True)
    sp.add_argument("--lang", choices=["ru", "en"], default="ru")
    sp.add_argument("--target", choices=list(SPEAK_TARGETS), default=None)
    a = ht.parse_argv(p, argv)
    site = site_root(a.site)
    rc, used = speak(a.text, a.lang, site, target=a.target)
    print(f"{'spoke' if rc == 0 else f'refused rc={rc}'} on {used}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

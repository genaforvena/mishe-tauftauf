#!/usr/bin/env python3
"""Household mouth: acknowledge a call and speak one line through the room speaker.

The watcher plays the pre-recorded "Yes" clip when the name is called; the speaker mind
speaks its answers by running this tool. Both use the same gates:

  1. quiet flag: SITE/spatial/work/household/quiet.flag or speech-quiet.json -> never speak.
  2. speaking lock: an in-flight line blocks a second one.
  3. the listener is suspended while a line plays (speaking.lock holds the until-time; the
     listener must not transcribe Mishe's own voice).

Both the ack and every spoken line go to the Bose speaker through the goluboytooth hub; the
Note3 plays only as the fallback when the speaker's link is down or its send fails (Ilya,
2026-12-19). The output that actually played is logged to
SITE/spatial/work/household/responder.jsonl (pruned to 24 hours); no audio is written anywhere.

Subcommands:
  speak  --text "..." --lang ru|en [--site SITE] [--target bose|note3]
                                                      synth in the clone voice, play via the Bose
                                                      speaker (default) or, explicitly, the Note3
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import queue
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
SPEAK_LOCK = "speaking.lock"
EXCHANGES = "responder.jsonl"
KEEP_S = 24 * 3600
ACK_CLIP = "ack-yes.mp3"
ACK_GAP_S = 15  # one utterance can fall into two overlapping segments
SEGMENT_S = 8  # how far a heard row's time may sit from the sound it holds
ADB = "adb"
NOTE3_SERIAL = os.environ.get("MESH_NOTE3_ADB_SERIAL", "4d00553d61ab90b7")
NOTE3_SAY = Path.home() / ".local/bin/mesh-note3-say"
VOICE_SAY = Path.home() / ".local/bin/mesh-voice-say"
PIPER = Path(os.environ.get("MESH_PIPER_BIN", str(Path.home() / ".venv-ai/bin/piper")))
PIPER_VOICES = Path.home() / ".local/share/piper-voices"
BOSE_SEND = Path.home() / ".local/bin/netaudio"
BOSE_HOST = os.environ.get("MESH_BOSE_HOST", "127.0.0.1")
BOSE_PORT = os.environ.get("MESH_BOSE_PORT", "47990")
BOSE_RATE = "48000"
SPEAK_TARGETS = ("bose", "note3")
#: The speaker's own transport: gbt's bridge receives on this port and plays to the speaker sink only.
BOSE_LINK_STATUS = Path.home() / ".config" / "goluboytooth" / "link-status"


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
    # a line still playing blocks a new sound; an ended line's lock stamp is in the past
    if until is not None and until > now:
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


def _play_clip_bose(clip: Path) -> int:
    """Play a pre-recorded clip on the Bose speaker through the hub: no synthesis, the clip's own audio."""
    if not BOSE_SEND.exists():
        print(f"bose send missing: {BOSE_SEND}", file=sys.stderr)
        return 5
    pcm = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(clip), "-f", "s16le",
         "-ar", BOSE_RATE, "-ac", "2", "-"],
        capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    if pcm.returncode != 0 or not pcm.stdout:
        print(f"ack pcm conversion failed rc={pcm.returncode}: {pcm.stderr[:200]!r}", file=sys.stderr)
        return 5
    sent = subprocess.run([str(BOSE_SEND), "send", BOSE_HOST, BOSE_PORT], input=pcm.stdout,
                          capture_output=True, timeout=240)
    if sent.returncode != 0:
        print(f"ack bose send rc={sent.returncode}: {sent.stderr[:200]!r}", file=sys.stderr)
        return 5
    return 0


def _play_clip_note3(site: Path, now: float) -> bool:
    """The Note3 fallback: push the clip under a rotating name and start it with a media intent.

    A rotating name matters: the phone's player does not restart a file it already has open.
    """
    remote = f"/sdcard/mesh-ack-{int(now) % 10}.mp3"
    try:
        done = _adb("push", str(site / WORK / ACK_CLIP), remote)
        if done.returncode == 0:
            done = _adb("shell", f"am start -a android.intent.action.VIEW -d file://{remote}"
                                 " -t audio/mpeg; input keyevent 126")
        return done.returncode == 0 and "Starting" in done.stdout + done.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"ack playback failed: {exc}", file=sys.stderr)
        return False


def ack(site: Path, heard_t: float, now: float | None = None, dry_run: bool = False) -> dict | None:
    """Play the pre-recorded "Yes" for a heard name. Returns the decision, or None when refused.

    The clip plays on the Bose speaker like every line; the Note3 plays it when the speaker's
    link is down or the send fails, and the log records the output that actually played it.
    """
    now = time.time() if now is None else now
    refusal = _ack_refusal(site, heard_t, now)
    if refusal is not None:
        print(f"no ack: {refusal}", file=sys.stderr)
        return None
    if dry_run:
        return {"t": heard_t, "action": "ack", "clip": ACK_CLIP}
    target = speak_target()
    if target == "bose" and _play_clip_bose(site / WORK / ACK_CLIP) != 0:
        print("ack send failed: playing on note3 instead", file=sys.stderr)
        target = "note3"
    played = True if target == "bose" else _play_clip_note3(site, now)
    log_exchange(site, {"t": round(now, 1), "heard": heard_t, "kind": "ack" if played else "ack-failed",
                        "target": target, "end": round(time.time(), 1)}, now)
    return {"t": heard_t, "action": "ack" if played else "ack-failed", "clip": ACK_CLIP, "target": target}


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


_BOSE_WHY = ""  # cause of the last failed Bose send, kept so the fallback row can name it


def _play_bose(text: str) -> int:
    """Speak through the Bose speaker via the goluboytooth hub (raw 48 kHz stereo s16le)."""
    global _BOSE_WHY
    _BOSE_WHY = ""
    if not BOSE_SEND.exists():
        _BOSE_WHY = f"send missing: {BOSE_SEND}"
        print(f"bose send missing: {BOSE_SEND}", file=sys.stderr)
        return 5
    with tempfile.TemporaryDirectory(prefix="mishe-bose-") as tmp:
        wav = Path(tmp) / "line.wav"
        ok, note = _synth_wav(text, wav)
        if not ok:
            _BOSE_WHY = f"synth failed: {note}"[:200]
            print(f"bose synth failed: {note}", file=sys.stderr)
            return 5
        if note == "piper":
            print("bose synth: clone unavailable, used piper fallback", file=sys.stderr)
        pcm = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(wav), "-f", "s16le",
             "-ar", BOSE_RATE, "-ac", "2", "-"],
            capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        if pcm.returncode != 0 or not pcm.stdout:
            _BOSE_WHY = f"pcm conversion rc={pcm.returncode}: {pcm.stderr[:120]!r}"
            print(f"bose pcm conversion failed rc={pcm.returncode}: {pcm.stderr[:200]!r}",
                  file=sys.stderr)
            return 5
        sent = subprocess.run([str(BOSE_SEND), "send", BOSE_HOST, BOSE_PORT], input=pcm.stdout,
                              capture_output=True, timeout=240)
        if sent.returncode != 0:
            _BOSE_WHY = f"netaudio send rc={sent.returncode}: {sent.stderr[:160]!r}"
            print(f"bose send rc={sent.returncode}: {sent.stderr[:200]!r}", file=sys.stderr)
            return 5
    return 0


def _play_note3(text: str) -> int:
    """Speak on the Note3 through mesh-note3-say: clone voice (piper fallback) pushed by adb."""
    play = subprocess.run([str(NOTE3_SAY), text], capture_output=True, text=True, timeout=240,
                          stdin=subprocess.DEVNULL)
    if play.returncode != 0:
        print(f"note3 speak rc={play.returncode}: {ht.tidy(play.stderr)[:200]}", file=sys.stderr)
        return 5
    return 0


def _play(target: str, text: str) -> int:
    """One line on one output: ``bose`` through the gbt hub, ``note3`` through adb."""
    return _play_bose(text) if target == "bose" else _play_note3(text)


def speak(text: str, lang: str, site: Path, target: str | None = None) -> tuple[int, str]:
    """Quiet check, lock, synth in the clone voice, play. Returns (process rc, target used).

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
    lock = site / WORK / SPEAK_LOCK
    now = time.time()
    if lock.exists():
        until = ht.epoch_text(lock.read_text())
        if until is not None and until > now:
            print("refused: a line is already in flight", file=sys.stderr)
            return 4, target or speak_target()
    # the listener records nothing while this holds; the finally clause releases it when the line ends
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
    try:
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
        row = {"t": round(now, 1), "lang": lang, "reply": text, "kind": "spoken",
               "target": used, "end": round(time.time(), 1)}
        if why:
            row["bose_why"] = why
        log_exchange(site, row, now)


class StreamRefused(RuntimeError):
    """The streaming mouth refused to start: quiet or another line holds the lock."""

    def __init__(self, code: int, target: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.target = target


def _pcm_for(wav: Path) -> tuple[bool, str]:
    pcm = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(wav), "-f", "s16le",
         "-ar", BOSE_RATE, "-ac", "2", "-"],
        capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    if pcm.returncode != 0 or not pcm.stdout:
        return False, f"pcm conversion rc={pcm.returncode}: {pcm.stderr[:120]!r}"
    return True, pcm.stdout


class SpeechStream:
    """Speak streamed text sentence-by-sentence over one bridge send stream.

    ``feed`` accepts text deltas as the fast model produces them; sentences are
    synthesized by a background thread and written as PCM to one ``netaudio send``
    process, so speech starts after the first sentence instead of after the full
    reply. The speaking lock is held (and refreshed) for the whole stream and the
    HDMI/Note3 fallback is used if the speaker send fails before playing.
    """

    def __init__(self, site: Path, lang: str = "ru", target: str | None = None, *,
                 max_chars: int | None = None, max_sentences: int | None = None):
        if target is not None and target not in SPEAK_TARGETS:
            raise StreamRefused(2, str(target), f"unknown speak target: {target}")
        self.site = Path(site)
        self.lang = lang
        self.max_chars = max_chars
        self.max_sentences = max_sentences
        self._spoken_sentences = 0
        self._spoken_chars = 0
        if quiet(self.site):
            raise StreamRefused(3, target or speak_target(), "quiet.flag present")
        self.lock = self.site / WORK / SPEAK_LOCK
        now = time.time()
        if self.lock.exists():
            until = ht.epoch_text(self.lock.read_text())
            if until is not None and until > now:
                raise StreamRefused(4, target or speak_target(), "a line is already in flight")
        self.lock.write_text(str(now + 60))
        self.started = now
        self.target = target or speak_target()
        self.used = self.target
        self.why = ""
        self.rc = 0
        self.full = ""
        self._pending = ""
        self._stopped = threading.Event()
        self._sentences: queue.Queue = queue.Queue(maxsize=64)
        self._pcm: queue.Queue = queue.Queue(maxsize=8)
        self._refresh_stop = threading.Event()
        self._refresher = threading.Thread(target=self._refresh_lock, daemon=True)
        self._refresher.start()
        self._synth_thread = threading.Thread(target=self._synth_loop, daemon=True)
        self._play_thread = threading.Thread(target=self._play_loop, daemon=True)
        self._synth_thread.start()
        self._play_thread.start()
        self._closed = False

    def _refresh_lock(self) -> None:
        while not self._refresh_stop.wait(5):
            try:
                self.lock.write_text(str(time.time() + 60))
            except OSError:
                pass

    def _accept_sentence(self, sentence: str) -> str | None:
        """Apply optional brevity limits and return the sentence to speak, or None."""
        sentence = ht.tidy(sentence)
        if not ht.has_content(sentence):
            return None
        if self.max_sentences is not None and self._spoken_sentences >= self.max_sentences:
            return None
        if self.max_chars is not None:
            remaining = self.max_chars - self._spoken_chars
            if remaining <= 0:
                return None
            if len(sentence) > remaining:
                sentence = ht.clip_text(sentence, remaining)
        if not ht.has_content(sentence):
            return None
        self._spoken_sentences += 1
        self._spoken_chars += len(sentence)
        self.full = ht.tidy(f"{self.full} {sentence}") if self.full else sentence
        return sentence

    def feed(self, delta: str) -> None:
        """Accept one text delta; complete sentences are queued for synthesis."""
        if not delta or self._stopped.is_set():
            return
        self._pending += delta
        sentences, self._pending = ht.split_sentences(self._pending)
        for sentence in sentences:
            accepted = self._accept_sentence(sentence)
            if accepted is not None:
                self._sentences.put(accepted)

    def _synth_loop(self) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="mishe-voice-stream-") as tmp:
                count = 0
                while True:
                    sentence = self._sentences.get()
                    if sentence is None:
                        break
                    if self._stopped.is_set():
                        continue
                    if quiet(self.site):
                        self.rc = 3
                        self._stopped.set()
                        continue
                    count += 1
                    wav = Path(tmp) / f"{count}.wav"
                    ok, note = _synth_wav(sentence, wav)
                    if not ok:
                        self.rc = 5
                        self.why = f"synth failed: {note}"[:200]
                        self._stopped.set()
                        break
                    if note == "piper":
                        print("stream synth: clone unavailable, used piper fallback", file=sys.stderr)
                    ok, pcm = _pcm_for(wav)
                    if not ok:
                        self.rc = 5
                        self.why = pcm
                        self._stopped.set()
                        break
                    self._pcm.put((pcm, sentence))
        except Exception as exc:  # the mouth must still close and release the lock
            self.rc = 5
            self.why = f"synth loop failed: {type(exc).__name__}: {exc}"[:200]
        finally:
            self._pcm.put(None)

    def _open_sender(self):
        if not BOSE_SEND.exists():
            self.why = f"send missing: {BOSE_SEND}"
            return None
        try:
            return subprocess.Popen([str(BOSE_SEND), "send", BOSE_HOST, BOSE_PORT],
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE)
        except OSError as exc:
            self.why = f"send start failed: {exc}"[:200]
            return None

    def _close_sender(self, proc) -> int:
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            rc = proc.wait(timeout=300)
        except subprocess.TimeoutExpired:
            proc.kill()
            rc = 124
        if rc != 0:
            try:
                err = ht.decode_utf8(proc.stderr.read(200))
            except OSError:
                err = ""
            self.why = f"bose send rc={rc}: {ht.tidy(err)!r}"[:200]
        return rc

    def _play_loop(self) -> None:
        sender = None
        try:
            while True:
                item = self._pcm.get()
                if item is None:
                    break
                if self._stopped.is_set():
                    continue
                pcm, sentence = item
                if self.used == "bose":
                    if sender is None:
                        sender = self._open_sender()
                        if sender is None:
                            self.used = "note3"
                    if sender is not None:
                        try:
                            sender.stdin.write(pcm)
                            sender.stdin.flush()
                            continue
                        except (BrokenPipeError, OSError, ValueError) as exc:
                            self.why = f"bose stream write failed: {exc}"[:200]
                            self._close_sender(sender)
                            sender = None
                            self.used = "note3"
                if self.used == "note3":
                    rc = _play_note3(sentence)
                    if rc != 0:
                        self.rc = rc
                        self.why = f"note3 speak rc={rc}"[:200]
                        self._stopped.set()
                        continue
            if sender is not None:
                rc = self._close_sender(sender)
                sender = None
                if rc != 0:
                    self.rc = rc
        except Exception as exc:  # report and release the mouth lock
            self.rc = 5
            self.why = f"play loop failed: {type(exc).__name__}: {exc}"[:200]
        finally:
            if sender is not None:
                try:
                    sender.kill()
                except OSError:
                    pass

    def finish(self) -> tuple[int, str]:
        """Flush pending text, wait for playback to finish and release the lock."""
        if self._closed:
            return self.rc, self.used
        self._closed = True
        try:
            sentences, self._pending = ht.split_sentences(self._pending)
            for sentence in sentences:
                accepted = self._accept_sentence(sentence)
                if accepted is not None:
                    self._sentences.put(accepted)
            if ht.has_content(self._pending):
                accepted = self._accept_sentence(self._pending)
                if accepted is not None:
                    self._sentences.put(accepted)
                self._pending = ""
            self._sentences.put(None)
            self._synth_thread.join()
            self._play_thread.join()
        finally:
            self._stopped.set()
            self._refresh_stop.set()
            self._refresher.join(timeout=1)
            self.lock.write_text(str(time.time()))
            text = self.full
            if ht.has_content(text):
                row = {"t": round(self.started, 1), "lang": self.lang, "reply": text,
                       "kind": "spoken", "target": self.used, "end": round(time.time(), 1)}
                if self.used != self.target or self.why:
                    if self.why:
                        row["bose_why"] = self.why
                log_exchange(self.site, row, self.started)
        return self.rc, self.used


def stream_speak(chunks, lang: str, site: Path, target: str | None = None) -> tuple[int, str]:
    """Speak an iterable of text chunks through :class:`SpeechStream`."""
    stream = SpeechStream(site, lang=lang, target=target)
    try:
        for chunk in chunks:
            stream.feed(chunk)
    finally:
        return stream.finish()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("speak")
    sp.add_argument("--site")
    sp.add_argument("--text", required=True)
    sp.add_argument("--lang", choices=["ru", "en"], default="ru")
    sp.add_argument("--target", choices=list(SPEAK_TARGETS), default=None)
    st = sub.add_parser("speak-stream")
    st.add_argument("--site")
    st.add_argument("--lang", choices=["ru", "en"], default="ru")
    st.add_argument("--target", choices=list(SPEAK_TARGETS), default=None)
    a = ht.parse_argv(p, argv)
    site = site_root(a.site)
    if a.cmd == "speak-stream":
        try:
            stream = SpeechStream(site, lang=a.lang, target=a.target)
        except StreamRefused as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return exc.code
        try:
            while True:
                chunk = sys.stdin.buffer.read1(4096)
                if not chunk:
                    break
                stream.feed(ht.decode_utf8(chunk))
        finally:
            rc, used = stream.finish()
        print(f"{'spoke' if rc == 0 else f'refused rc={rc}'} on {used}", file=sys.stderr)
        return rc
    rc, used = speak(a.text, a.lang, site, target=a.target)
    print(f"{'spoke' if rc == 0 else f'refused rc={rc}'} on {used}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

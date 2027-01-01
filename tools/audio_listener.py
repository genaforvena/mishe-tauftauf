"""Continuous hint listener: one capture stream, overlapping segments, no gap while a segment is analysed.

Why this exists: the one-shot `audio_hint.py window` records 8 s every 105 s, so it hears about 8 %
of the day. This process keeps one arecord stream open and cuts it into 8 s segments that advance
by 7 s (1 s overlap). Capture never waits for analysis: segments wait in a queue with a
backlog of about half an hour (QUEUE_MAX 300); when the analyser is behind, the OLDEST
queued segment is dropped and counted only after that backlog fills. The small three-slot
queue dropped real speech during shared-host load spikes (2026-12-21 17:07-17:10Z, load1 up
to 56: GigaAM took 25-62 s for a 7 s hop and the queue shed ~40 s of room talk). Dropped and
unanalysed audio is not counted as covered, and a delayed segment's analysed seconds carry
its own capture time (not the processing time) in the rolling window.

Per segment (the gates are not bypassed):
  RMS gate (mesh-whisper-filter --wav energy rule, computed in process) -> Russian: GigaAM
  (tools/gigaam_worker.py, one resident process). GigaAM normalizes level, so a segment
  the fixed 300 RMS gate drops as quiet (RMS >= SOFT_ENERGY_MIN_RMS 120) is still sent to
  it: the room's quiet speech reads RMS 139-272 and the fixed gate lost it (2026-12-21
  17:01Z) while GigaAM returned empty on pure noise at the same level. Only if GigaAM is
  missing or fails does whisper base (ru, then en) run instead (rows say which in `engine`,
  because whisper base is far worse)
  -> text gate -> the same text feeds the digest store (text_around_us) and hint detection.
Only hint lines keep text in the audio log. Every row records the language chosen (`lang`).
While ``selftest.window.json`` covers a segment, its transcript goes to
``selftest-captured.jsonl`` for calibration instead of the household stream and never wakes
the speaker.

Coverage = seconds analysed / wall seconds over the last hour, suspended time excluded.
A silent segment that the RMS gate drops still counts as analysed (it was observed). Captured
seconds are reported separately. Under 50 % reads RED; a dead, stalled, suspended or warming
listener reads UNKNOWN, never GREEN.

`heartbeat` is the duty check: exit 0 = GREEN, 2 = RED (coverage under the minimum), 4 = UNKNOWN
(missing, stale, stopped, restarting, suspended or warming status).

Usage:
  python tools/audio_listener.py listen [--device plughw:CARD=Camera,DEV=0] [--capture-fifo PATH] [--room livingroom] [--site SITE_HOME]
  python tools/audio_listener.py status [--site SITE_HOME]
  python tools/audio_listener.py heartbeat [--site SITE_HOME]
  python tools/audio_listener.py hint [--site SITE_HOME]   (duty: 0 = listener observed, 3 = UNKNOWN)

Status: SITE_HOME/spatial/work/household/audio-listener-status.json (rewritten every 30 s).
Rows: SITE_HOME/spatial/work/household/audio.jsonl (same file as the window producer).
"""
from __future__ import annotations

import array

import argparse
import collections
import json
import os
import queue
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import audio_hint as ah
import household_text as ht
from mishe_tauftauf import text_around_us as tau
from mishe_tauftauf.memory_reading import psi_some_avg, psi_some_total

SEG_S = 8
HOP_S = 7
BPS = ah.RATE * 2  # 16-bit mono PCM bytes per second
BASE = ah.MODEL
WINDOW_S = 3600  # the coverage window: wall older than this is trimmed, so MIN_WALL_S must stay under it
MIN_WALL_S = 600  # coverage reads WARMING until this much wall time has been observed
COVERAGE_MIN = 0.5  # coverage under this reads RED (target: at least half of wall time observed)
EXIT_GREEN, EXIT_RED, EXIT_UNKNOWN = 0, 2, 4
QUEUE_MAX = 300  # ~35 min of 7 s hops; a load spike queues instead of dropping room speech
# GigaAM normalizes each segment's level before its front end, so quiet speech below the
# fixed whisper energy gate (300) still transcribes while pure noise returns nothing.
SOFT_ENERGY_MIN_RMS = 120.0
# Measured 2026-12-06 (last hour, 218 analysed segments): median classify 12.7 s per 7 s hop with
# one worker; every gap over 8 s followed a segment that took over 7 s. Two workers halve the
# queue's service time, so the drop-oldest policy sheds less audio.
WORKERS = 2
STATUS_EVERY = 30.0
STATUS_NAME = "audio-listener-status.json"
# The rolling window carried across a same-pid pin reload (see save_ledger/restore_ledger).
LEDGER_NAME = "audio-listener-ledger.json"
STALE_S = 120.0
CODE_STALE_S = 600.0  # a resident consumer running a release the pin has replaced is named after this long
SILENT_RMS_MAX = 50.0  # a segment at/below this is digital-silence-level, not room floor noise
# The camera's floor noise reads RMS ~300; the Bose HFP mic read RMS 4-8 for 2.5 h on
# 2026-12-21 while the bridge said capture_flowing, so a sustained run of these segments
# names a silent source instead of passing as a quiet room.
SILENT_CAPTURE_S = 120.0  # this much captured time with zero gate-passed segments reads silent
# A source that delivers bytes but only floor-level audio: not digital silence, so SILENT does
# not name it, yet far below the camera's room floor (~300). The Bose HFP mic reads RMS 20-180
# against a camera reading 400-800 in the same room (2026-12-22: paired captures 19-50 vs 250-830,
# envelope r ~0), so a run of these segments means the source is not carrying the room even
# though the bridge says capture_flowing.
LOW_LEVEL_RMS_MAX = 200.0  # FIFO/Bose HFP floor-level audio, not a room conversation
# The camera's own quiet-night floor sits at RMS ~150-220 (retained rows 12-13..12-26 at
# gain 80%: p0.1 143, p5 197), so judging it at 200 names a sleeping room a dead source
# (2026-12-26 00:15Z: camera-only hour 2975/3598 s <=200 read UNKNOWN). Its observed normal
# floor never fell below 143 outside one 12-20 unrecorded-gain episode, while digital
# silence is <=50; 120 keeps a low-gain camera check without firing on a quiet room.
CAMERA_LOW_LEVEL_RMS_MAX = 120.0
LOW_LEVEL_CAPTURE_S = 120.0  # this much floor-level captured time before the share can read low
# Over one hour of FIFO rows the low state read 89-100% of room seconds at floor level
# (2026-12-22 11-12Z), and good hours 21-95% (12-21 16-22Z). 0.8 is under every low hour and
# over the ordinary ones; a spike above the floor does not clear a low hour.
LOW_LEVEL_SHARE = 0.8
# Level alone is not content. On 2026-12-22 the FIFO's floor share was 0.77 over 11:03-14:02Z
# with 3.1 words/100 s, while good FIFO hours on 12-20/21 read floor 0.06-0.17 at 25 words/100 s
# and the camera reads 30.8 words/100 s: a low floor share can be a band-limited murmur that
# transcribes as nothing, and a high one can be a mostly-quiet hour that still carries speech.
# So the FIFO is judged by what it transcribes, not only by its RMS.
# The bridge FIFO is only worth reading while the Bose mic carries the room. The camera is
# the fallback source, so when the FIFO's recent segments are mostly at floor level or yield
# almost no text over a long enough hold, the listener switches to the camera instead of
# transcribing a near-dead microphone. FLOOR_HOLD_S of FIFO audio must accumulate before
# judging, and the FIFO is retried after FIFO_RETRY_S so a repaired speaker mic takes over.
FLOOR_HOLD_S = 60.0  # FIFO-captured seconds judged before preferring the camera
# Content check over a longer window than the 60 s level hold (one loud minute must not
# reset it): below this many words per 100 s of FIFO-captured time the source is not
# carrying speech, whatever its level. The camera reads 30.8 and good FIFO hours 25.
CONTENT_HOLD_S = 600.0  # wall seconds of FIFO rows the content rate is read over
# A hop delivers 7 s per 8 s, and the FIFO is not always active, so a full 600 s window never
# holds 600 s of audio; the rate is judged over half the window's worth of captured seconds.
CONTENT_MIN_SHARE = 0.5
LOW_WORDS_PER_100S = 5.0  # words per 100 s at which the FIFO is judged not to carry speech
KEEP_WORDS_PER_100S = 10.0  # words per 100 s that keep a FIFO past a floor-level window
KEEP_RECENT_S = 60.0  # the recent window a keep must also hold in: a decaying 600 s rate must not outvote a dead source
FIFO_RETRY_S = 600.0  # the camera runs this long before the bridge FIFO is tried again; a deadline, even while the camera keeps delivering
# After a line ends, keep the Bose FIFO closed for a grace window: reopening it flips the
# card from a2dp-sink back to HFP, and the Bose beeps on that profile switch right after
# Mishe speaks (2027-01-01 04:12:38 line -> 04:12:56 restore a2dp -> 04:13:16 HFP selected
# -> room: "пискнула вот ровно сейчас как только ты закончила говорить" at 04:13:24). The
# camera stays the fallback microphone during the grace, as it already is whenever the
# FIFO's source floor judges the Bose mic silent.
FIFO_AFTER_SPEAKING_S = 120.0
GAIN_EVERY_S = 30.0  # how often the held FIFO's source volume is checked (set only when it differs)
GAIN_RETRY_S = 5.0  # after a failed check, read the source again sooner
LOUD_RMS_MIN = 800.0  # gate-passed segments at/above this level are the ones that can judge transcriber yield
VERY_LOUD_RMS_MIN = 3400.0  # above this the post-normalization yield is a different regime (2026-12-14 19h: 0/72, crest/zcr unlike speech rows); lumped into loud it dilutes the denominator a reader judges
VERY_LOUD_MIN_N = 10  # below this the very-loud subclause is noise, not evidence (2026-12-14 22Z: 0 of 1 at night read as failure); the split only earns its words at scale
LAST_HINTS = 5
GIGAAM_PYTHON = Path.home() / ".venv-ai" / "bin" / "python"  # has numpy and onnxruntime
GIGAAM_MODEL_DIR = Path.home() / ".mesh" / "models" / "gigaam-v2-ctc-onnx"
VOICE_MODEL = Path.home() / ".mesh" / "models" / "redimnet2-plus" / "redimnet2-plus.onnx"
GIGAAM_TIMEOUT_S = 60.0  # covers a cold load on a loaded host
GIGAAM_RETRY_S = 60.0
STARTED = time.time()  # process start, so a status can age a code/pin mismatch
# The module path as imported, before any symlink is followed. runtime/current is a symlink the pin
# moves, so resolving __file__ at status time names the pin's release however long this process has
# run - the very mismatch code_state exists to report would read as current forever.
START_FILE = Path(__file__).absolute()
# Resolved once, at import: the symlinks along START_FILE are followed now, while the pin still
# names the release this process was loaded from. Resolving later follows runtime/current, which
# the pin moves, so a stale process would report the new pin as its own code (2026-12-19: the
# listener started 22:55Z on the pre-fix release reported code_state current after the pin moved).
LOADED_FILE = START_FILE.resolve()
# The bytes this copy loaded, kept because a resident process outlives its release worktree:
# release retention reclaims a superseded directory while the process still runs (2026-12-20:
# pid 2270764 ran from releases/b774c3ca1 after that directory was removed), so reading
# LOADED_FILE later fails. The import-time bytes keep the pin comparison and reload decidable.
try:
    LOADED_BYTES: bytes | None = LOADED_FILE.read_bytes()
except OSError:
    LOADED_BYTES = None

MIC_CARD = "Camera"  # the USB camera's mic; the capture device's own card, so a level read is its level
MIC_CONTROL = "Mic"
# The gbt hub's capture target (docs/speaker-bridge-requirements.md R6): opening this FIFO for
# reading switches the Bose card to its HFP microphone profile; closing it restores a2dp-sink.
GBT_CAPTURE_FIFO = Path.home() / ".config" / "goluboytooth" / "capture.fifo"
GBT_STATUS = Path.home() / ".config" / "goluboytooth" / "stream-status"
GBT_STATUS_FRESH_S = 15.0
GBT_SOURCE = "bluez_input"  # the Bose HFP microphone source's name prefix, as PipeWire lists it
# What the bridge's capture source should sit at. The 150% was set by hand and nothing
# re-applies it: a reconnect or a profile reselect can drop it back to 100%, which reads
# exactly like the intermittent low-gain state (2026-12-22: the same mic alternates between
# RMS ~150 and ~2000 with the gain unchanged). The listener sets it whenever it opens the FIFO,
# so a lost gain cannot masquerade as a dead microphone for hours.
GBT_SOURCE_VOLUME = 150


def capture_gain(card: str = MIC_CARD, control: str = MIC_CONTROL) -> dict | None:
    """The mic's capture level as the mixer reports it, or None when it cannot be read.

    The energy gate is a fixed RMS 300, but the RMS scales with this gain: the
    nightly floor of the living-room mic moved about 4x across days (p10 1071 on
    12-02, 232 on 12-12) and nothing recorded whether the mixer level moved with
    it, so a floor change could not be attributed to the room, the device or the
    gain. amixer prints one `Mono: Capture 6552 [80%] [25.58dB] [on]` line; the
    raw value, the percent and the dB are all kept, and a card or control that
    does not answer is None, never an assumed level.
    """
    try:
        p = subprocess.run(["amixer", "-c", card, "sget", control],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in p.stdout.splitlines():
        m = re.match(r"\s*Mono: Capture (\d+) \[(\d+)%\] \[([-0-9.]+)dB\] \[(\w+)\]", line)
        if m:
            return {"raw": int(m.group(1)), "pct": int(m.group(2)),
                    "db": float(m.group(3)), "on": m.group(4) == "on"}
    return None


class Worker:
    """One resident speech-to-text process: a WAV path in, a JSON line out; None means unavailable."""

    def __init__(self, argv: list[str], clock=time.monotonic):
        self.argv = argv
        self.clock = clock
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.retry_at = 0.0
        # True only when the request that just ran spawned the worker process: that inference
        # pays the ONNX model load (seconds, disk I/O) and is not a contention slow row.
        self.cold = False
        # Why the last request got no answer: True only for a read timeout. False for a crash or a
        # bad reply (the worker is gone or answered), so the fallback decision can tell them apart.
        self.timed_out = False
        # The last answer's voice letters and match scores (the voice-mark trial), or None.
        self.voice: str | None = None
        self.voice_scores: list | None = None

    def request(self, path: str) -> str | None:
        with self.lock:
            # Reset first: a request that is not sent (inside the retry window) must not inherit
            # the previous timeout, or every segment of the window reads gigaam-timeout and skips
            # the whisper fallback.
            self.timed_out = False
            self.cold = False
            self.voice = self.voice_scores = None
            if self.proc is None and self.clock() < self.retry_at:
                return None
            try:
                if self.proc is None:
                    self.proc = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                    self.cold = True
                self.proc.stdin.write((path + "\n").encode())
                self.proc.stdin.flush()
                reply = json.loads(self._line())
            except (OSError, ValueError) as exc:
                # A timeout is kept apart: the worker may still be busy on this segment, so the
                # caller must not send the same audio to whisper and queue behind GigaAM again.
                self.timed_out = str(exc) == "no reply in time"
                print(f"gigaam unavailable: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
                self._drop()
                self.retry_at = self.clock() + GIGAAM_RETRY_S
                return None
        if "text" not in reply:
            print(f"gigaam error: {reply.get('error')}", file=sys.stderr)
            return None
        self.voice = reply.get("voice") or None
        self.voice_scores = reply.get("voice_scores")
        return " ".join(str(reply["text"]).split())

    def transcribe(self, wav: Path) -> str | None:
        return self.request(str(wav))

    def _line(self) -> bytes:
        fd, buf = self.proc.stdout.fileno(), bytearray()
        deadline = time.monotonic() + GIGAAM_TIMEOUT_S
        while not buf.endswith(b"\n"):
            if not select.select([fd], [], [], max(0.0, deadline - time.monotonic()))[0]:
                raise OSError("no reply in time")
            part = os.read(fd, 65536)
            if not part:
                raise OSError("worker exited")
            buf += part
        return bytes(buf)

    def _drop(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.stdout.close()
            self.proc = None

    def close(self) -> None:
        with self.lock:
            self._drop()


GIGAAM = Worker([str(GIGAAM_PYTHON), "-I", str(Path(__file__).resolve().with_name("gigaam_worker.py")),
                 str(GIGAAM_MODEL_DIR), str(VOICE_MODEL)])


class Segment:
    __slots__ = ("t", "pcm", "new_s", "source", "queued_at")

    def __init__(self, t: float, pcm: bytes, new_s: float, source: str = "",
                 queued_at: float | None = None):
        self.t = t
        self.pcm = pcm
        self.new_s = new_s
        self.source = source
        self.queued_at = queued_at


class Segmenter:
    """Cuts a 1-second chunked PCM stream into SEG_S segments that advance HOP_S seconds.

    The first segment carries SEG_S new seconds; each later one carries HOP_S new seconds and
    repeats the last SEG_S - HOP_S seconds of the previous one. Consecutive new spans are
    contiguous, so the stream has no gap.
    """

    def __init__(self, seg_s: int = SEG_S, hop_s: int = HOP_S):
        self.seg_bytes = seg_s * BPS
        self.hop_bytes = hop_s * BPS
        self.buf = bytearray()
        self.new = 0
        self.started = False

    def feed(self, chunk: bytes, now: float, source: str = "") -> list[Segment]:
        self.buf += chunk
        if len(self.buf) > self.seg_bytes:
            del self.buf[: len(self.buf) - self.seg_bytes]
        self.new += len(chunk)
        need = self.hop_bytes if self.started else self.seg_bytes
        if len(self.buf) < self.seg_bytes or self.new < need:
            return []
        seg = Segment(now, bytes(self.buf), min(self.new, self.seg_bytes) / BPS, source)
        self.new = 0
        self.started = True
        return [seg]


class Ledger:
    """Thread-safe rolling ledger of wall, captured, analysed seconds, hints, drops and restarts."""

    def __init__(self, window_s: float = WINDOW_S):
        self.window_s = window_s
        self.lock = threading.Lock()
        self.ev: collections.deque = collections.deque()
        self.drops = 0
        self.segments = 0
        self.restarts = 0
        self.capture_error = None  # arecord's last stderr line, so RESTARTING says why
        self.device = None
        self.gain = None  # the mic's capture level as last read; every RMS scales with it
        self.source_gain = None  # the Bose HFP source named by the last gain check, or None
        self.source_gain_error = None  # why the last gain check could not be applied, or None
        self.started = time.time()

    def add(self, kind: str, value: float, extra=None, when: float | None = None) -> None:
        """Record an event at ``when`` (epoch; default now).

        A segment analysed late after a backlog carries its own capture time, so the
        rolling window counts its seconds in the hour they were heard, not the hour the
        backlog drained.
        """
        with self.lock:
            self.ev.append((time.time() if when is None else float(when), kind, value, extra))
            self._trim()

    def count(self, attr: str) -> None:
        with self.lock:
            setattr(self, attr, getattr(self, attr) + 1)

    def _trim(self) -> None:
        # Events can arrive with a capture time older than the newest event (backlog), so
        # trim by timestamp rather than only popping from the left.
        cut = time.time() - self.window_s
        if self.ev and min(e[0] for e in self.ev) < cut:
            self.ev = collections.deque(e for e in self.ev if e[0] >= cut)

    def summary(self) -> dict:
        with self.lock:
            self._trim()
            sums = collections.Counter()
            # Event counts beside the second sums: the share of analysed segments that
            # returned text. Coverage counts a NO_SPEECH segment as analysed, so it can
            # read GREEN while the transcriber returns nothing (2026-12-14: text share
            # fell from 64% to 6% over five days at GREEN coverage).
            counts = collections.Counter()
            hints = []
            for t, kind, value, extra in self.ev:
                if kind == "hint":
                    hints.append(extra)
                else:
                    sums[kind] += value
                counts[kind] += 1
            return {"wall": sums["wall"], "captured": sums["captured"], "analysed": sums["analysed"],
                    "suspended": sums["suspended"], "suspended_stop": sums["suspended_stop"],
                    "suspended_speaking": sums["suspended_speaking"], "hints": hints, "drops": self.drops,
                    "segments": self.segments, "restarts": self.restarts,
                    "analysed_n": counts["analysed"], "text_n": counts["text"],
                    "passed_n": counts["gate_passed"], "loud_n": counts["loud"],
                    "text_loud_n": counts["text_loud"],
                    "very_loud_n": counts["very_loud"], "text_very_loud_n": counts["text_very_loud"],
                    "device": self.device, "capture_error": self.capture_error,
                    "silent": sums["silent"], "room": sums["room"], "level": sums["level"],
                    "room_fifo": sums["room_fifo"], "room_camera": sums["room_camera"],
                    "level_fifo": sums["level_fifo"], "level_camera": sums["level_camera"],
                    "captured_fifo": sums["captured_fifo"],
                    "captured_camera": sums["captured_camera"],
                    "gain": self.gain, "source_gain": self.source_gain,
                    "source_gain_error": self.source_gain_error}

    def snapshot(self) -> dict:
        with self.lock:
            self._trim()
            return {"pid": os.getpid(), "ev": [list(e) for e in self.ev],
                    "drops": self.drops, "segments": self.segments, "restarts": self.restarts}


def ledger_path(site: Path) -> Path:
    return ah.out_dir(site) / LEDGER_NAME


def save_ledger(site: Path, ledger: Ledger) -> None:
    """Persist the rolling window for the copy re-execing under the same pid.

    A pin reload replaces the code with os.execv but keeps the listening stream and pid;
    without the saved window the new copy starts empty and coverage reads UNKNOWN WARMING
    for ten minutes after every pin move that changes this file (2026-12-20 00:40Z: GREEN
    -> UNKNOWN "569 s more listening needed"). The pid in the file stops a fresh process
    (systemd restart or crash) from inheriting the old process's window.
    """
    path = ledger_path(site)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger.snapshot(), ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def restore_ledger(site: Path) -> Ledger:
    """A Ledger carrying the saved window only when it was written by this same pid."""
    ledger = Ledger()
    try:
        snap = json.loads(ledger_path(site).read_text())
        if snap.get("pid") != os.getpid():
            return ledger
        ev = [(float(t), str(kind), float(value), extra) for t, kind, value, extra in snap["ev"]]
        drops, segments, restarts = int(snap["drops"]), int(snap["segments"]), int(snap["restarts"])
    except (OSError, ValueError, TypeError, KeyError):
        return ledger
    with ledger.lock:
        ledger.ev = collections.deque(ev)
        ledger._trim()
        ledger.drops, ledger.segments, ledger.restarts = drops, segments, restarts
    return ledger


def site_root() -> Path:
    """The resolved site home; the process env, so the status describes the site it serves."""
    raw = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    return Path(raw).resolve() if raw else Path.cwd().resolve()


def loaded_release() -> str | None:
    """The site release this process was loaded from, or None for a checkout run.

    A resident consumer keeps the code it started from; a pin move does not restart it
    (2026-12-14: the listener ran 2h on pre-fix code while runtime/current already had the fix).
    The path is resolved once at import (LOADED_FILE), not now: runtime/current is the symlink the pin
    moves, so resolving __file__ here renames this process after every promotion.
    """
    try:
        rel = LOADED_FILE.relative_to(site_root().resolve() / "releases")
    except ValueError:
        return None
    return rel.parts[0] if len(rel.parts) >= 2 else None


def pinned_release(site: Path) -> str | None:
    """The release runtime/current names now, or None when the pin is missing or unreadable."""
    try:
        return Path(site, "runtime", "current").resolve(strict=True).name
    except OSError:
        return None


def loaded_bytes() -> bytes | None:
    """The script bytes this process loaded: from disk while present, else the import copy."""
    try:
        return LOADED_FILE.read_bytes()
    except OSError:
        return LOADED_BYTES


def release_file_bytes(path: str) -> bytes | None:
    """The bytes of ``path`` (site-relative) in the release this process was loaded from, or None.

    The resident worker is started from this release's tools directory, so this is the copy it
    runs while that release worktree still exists; release retention can reclaim it, which is
    no evidence either way.
    """
    try:
        return (Path(LOADED_FILE.parent.parent) / path).read_bytes()
    except OSError:
        return None


def same_loaded_bytes(site: Path) -> bool | None:
    """Whether the pinned copy of this script is byte-identical to the one this process loaded.

    True identical, False readable and different, None when the pin or the loaded copy is
    unreadable (no evidence). A promotion can move the pin without changing this file: then
    nothing is superseded and a reload would only drop the in-memory coverage window and the
    warm worker. Both the reload check and the status read this one answer, so a pin the
    process follows never reads stale, and an unreadable copy is never a reload.

    The loaded copy is compared through ``loaded_bytes()``: a resident process keeps running
    after its release directory has been reclaimed, and the import-time bytes still decide whether
    the pin supersedes it (otherwise every later pin move would never reload).
    """
    target = Path(site, "runtime", "current", "tools", "audio_listener.py")
    try:
        pinned = target.read_bytes()
    except OSError:
        return None
    loaded = loaded_bytes()
    if loaded is None:
        return None
    return pinned == loaded


def helper_reload_due(site: Path) -> bool:
    """Whether the pinned copy of the resident worker differs from the one this process started.

    The listener reloads only when its own script changes, so a pin that changes the worker
    (tools/gigaam_worker.py) left the resident worker on the old release (2026-12-22: THREADS
    4 -> 2 pinned at 792d15937 while pid 275421 kept running a532386's 4-thread copy). The
    worker is spawned from this release's tools directory, so its loaded bytes are read there.
    A missing loaded copy, pin or pinned worker is no evidence: no reload.
    """
    if loaded_release() is None or pinned_release(site) is None:
        return False
    loaded = release_file_bytes("tools/gigaam_worker.py")
    try:
        pinned = (Path(site, "runtime", "current", "tools", "gigaam_worker.py")).read_bytes()
    except OSError:
        return False
    return loaded is not None and pinned != loaded


def code_state(site: Path, started: float | None, now: float) -> dict:
    """Which release this process runs against the pin: named only once the mismatch outlives a promotion.

    A pin move takes a moment and the process either follows it (pin_reload_due) or keeps its
    release, so a just-moved pin is not a fault; CODE_STALE_S keeps the line quiet through that
    window. A pin naming another release with byte-identical code is ``current``: the release
    label differs, the running bytes do not (2026-12-20: a promotion that touched no listener
    file read ``stale`` and the household line said "restart to follow" for identical bytes).
    Missing evidence (no pin, a checkout run) is UNKNOWN, never current.
    """
    running, pinned = loaded_release(), pinned_release(site)
    if running is None or pinned is None:
        state = "unknown"
    elif running == pinned or same_loaded_bytes(site):
        state = "current"
    else:
        # No start time is no age evidence: the mismatch is named, but not as long-standing.
        state = "stale" if started is not None and now - started >= CODE_STALE_S else "moved"
    return {"code_release": running, "pin_release": pinned, "code_state": state,
            "started_s_ago": round(max(0.0, now - started)) if started is not None else None}


def pin_reload_due(site: Path) -> Path | None:
    """The pinned copy of this script when this process runs a superseded release with different bytes.

    A pin move does not restart a resident consumer (2026-12-14: the listener ran 2 h on
    pre-fix code), and the status only names the mismatch after CODE_STALE_S. The listener
    therefore follows the pin itself: when runtime/current names another release whose copy
    of this script differs, the listen loop stops cleanly and listen() re-execs onto it.
    A checkout run is never moved onto the pin (its loaded release is None), and a promotion
    that leaves this file byte-identical is not a reload: the in-memory coverage window and
    the resident worker keep running. An unreadable pin or copy is no evidence, so no reload.
    """
    if loaded_release() is None:
        return None
    pinned = pinned_release(site)
    if pinned is None or pinned == loaded_release() or same_loaded_bytes(site) is not False:
        return None
    return Path(site, "runtime", "current", "tools", "audio_listener.py")


ARGV: list[str] = []  # this invocation's arguments, set by main(), replayed by exec_pinned


def exec_pinned(script: Path) -> None:
    """Replace this process with the pinned copy, keeping the pid and the unit's start time.

    The arguments are replayed, so the new copy listens on the same device and site. The
    working directory moves to the pin first: the unit starts in the site home, but a
    relative path in ARGV must resolve against the release it now runs.
    """
    try:
        os.chdir(Path(script).parent.parent)
    except OSError as exc:
        print(f"reload onto {script} refused: cannot chdir: {exc}", file=sys.stderr)
        return
    try:
        os.execv(sys.executable, [sys.executable, str(script), *ARGV])
    except OSError as exc:
        print(f"reload onto {script} refused: {exc}", file=sys.stderr)


def status_doc(ledger: Ledger, state: str, site: Path | None = None, started: float | None = None,
               cause: str | None = None) -> dict:
    s = ledger.summary()
    wall, ana, cap, susp = s["wall"], s["analysed"], s["captured"], s["suspended"]
    if wall >= MIN_WALL_S:
        raw = ana / wall  # compare the unrounded ratio: 0.4996 must read RED, not round up to GREEN
        cov = round(raw, 3)
        cov_cap = round(cap / wall, 3)
        coverage_state = "RED" if raw < COVERAGE_MIN else "GREEN"
    else:
        # WARMING means less than MIN_WALL_S of listening inside the window. wall_s alone reads like
        # uptime, which hid a listener that had run 2h45m but was repeatedly stopped: say what is missing.
        cov = cov_cap = None
        coverage_state = "WARMING"
    # Captured time whose segments were all at digital-silence level: a live bridge can say
    # capture_flowing while its microphone carries nothing (2026-12-21 11:41Z-14:20Z), so the
    # listener's own rows are the evidence for whether the source hears the room at all.
    silent = s["silent"]
    silent_share = round(silent / cap, 3) if cap else None
    return {
        "t": round(time.time(), 1), "pid": os.getpid(), "state": state,
        # A SUSPENDED state has two causes: a household stop (audio-suspend.json) and the
        # mouth holding speaking.lock so the listener does not transcribe Mishe's own voice.
        # Calling every SUSPENDED snapshot a household stop made the 23:19Z coverage reading
        # claim a stop that never happened; the cause is recorded so callers name the real one.
        "suspend_cause": cause if state == "SUSPENDED" else None,
        "window_s": WINDOW_S, "wall_s": round(wall, 1), "analysed_s": round(ana, 1),
        "captured_s": round(cap, 1), "coverage": cov, "coverage_captured": cov_cap,
        # Captured seconds per source: the FIFO hold and the camera run are otherwise only
        # replayable from the rows, so a source decision could not be priced from the status.
        "captured_fifo_s": round(s["captured_fifo"], 1),
        "captured_camera_s": round(s["captured_camera"], 1),
        "warming_need_s": round(max(0.0, MIN_WALL_S - wall), 1) if coverage_state == "WARMING" else None,
        "suspended_s": round(susp, 1),
        "suspended_stop_s": round(s["suspended_stop"], 1),
        "suspended_speaking_s": round(s["suspended_speaking"], 1),
        "coverage_state": coverage_state, "segments": s["segments"], "drops": s["drops"],
        # How many analysed segments returned any text in the window. Coverage alone can be
        # GREEN with a silent transcriber; this share is the counter-observation beside it.
        # passed_1h counts only gate-PASS segments (those actually sent to transcription):
        # text_share mixes gate-dropped quiet with transcriber yield, so a quiet room and a
        # dead transcriber both read low. text_share_passed separates them (null when none passed).
        "analysed_1h": s["analysed_n"], "text_1h": s["text_n"],
        "text_share": round(s["text_n"] / s["analysed_n"], 3) if s["analysed_n"] else None,
        "passed_1h": s["passed_n"],
        "text_share_passed": round(s["text_n"] / s["passed_n"], 3) if s["passed_n"] else None,
        # Loud gate-passed segments (RMS>=LOUD_RMS_MIN) are the only ones that can judge
        # yield: a 0% share over floor noise (300-800 RMS) says the room is quiet, not that
        # the transcriber is dead (2026-12-14 17:30Z: 0% over 185 passed, only 7 loud).
        "loud_1h": s["loud_n"], "text_loud_1h": s["text_loud_n"],
        "very_loud_1h": s["very_loud_n"], "text_very_loud_1h": s["text_very_loud_n"],
        "restarts": s["restarts"], "hints_1h": len(s["hints"]),
        "last_hints": s["hints"][-LAST_HINTS:],
        "device": s["device"], "capture_error": s["capture_error"],
        # Captured seconds whose segments were at digital-silence level and those that carried
        # room sound, with the silence share: a source that delivers bytes with no room sound
        # is silent, not quiet.
        "silent_s": round(silent, 1), "silent_share": silent_share,
        "room_s": round(s["room"], 1),
        # Captured seconds whose segments never rose above floor level, and room seconds,
        # per capture source: the FIFO/Bose HFP floor is RMS 200, the camera's own quiet-night
        # floor sits near 150-220 so its floor gate is RMS 120 (CAMERA_LOW_LEVEL_RMS_MAX).
        # Separate from silent_s, which is digital-silence level only.
        "level_s": round(s["level"], 1),
        "room_fifo_s": round(s["room_fifo"], 1), "room_camera_s": round(s["room_camera"], 1),
        "level_fifo_s": round(s["level_fifo"], 1), "level_camera_s": round(s["level_camera"], 1),
        # The energy gate is a fixed RMS, so the mic's capture level is the scale every
        # RMS and every drop share. It is recorded beside them so a floor change can be
        # attributed to the room, the device or the gain instead of staying UNKNOWN.
        "capture_gain": s["gain"],
        # The Bose HFP source's gain as last checked (set to GBT_SOURCE_VOLUME while the FIFO
        # is held): the FIFO's RMS scales with it, and a reset volume is the first thing to
        # rule out before calling its microphone dead. The error is None only when applied.
        "source_gain": s["source_gain"], "source_gain_error": s["source_gain_error"],
        # Which release this process runs against the pin. A resident consumer keeps its
        # started code (2026-12-14: the level fix sat in the pin while the listener ran
        # unnormalized for 2 h), so the code's identity is a sensor fact beside coverage.
        # A caller's ledger and state are the only inputs a replay fixes; the clock is not.
        **code_state(site or site_root(), STARTED if started is None else started, time.time()),
    }


def write_status(site: Path, doc: dict) -> None:
    path = ah.out_dir(site) / STATUS_NAME
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def calibrated_soft_energy(site: Path) -> float:
    """The GigaAM soft energy floor, calibrated by the last quiet-room self-test.

    The self-test records a floor above the measured quiet noise (1.5x, clamped to
    80..300). Missing, malformed or out-of-range evidence keeps the 120 default.
    """
    try:
        doc = json.loads((ah.out_dir(site) / "selftest.json").read_text(encoding="utf-8"))
        value = doc.get("calibrated_listener_gate_rms")
        if (isinstance(value, (int, float)) and not isinstance(value, bool)
                and 60.0 <= float(value) <= 300.0):
            return float(value)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return SOFT_ENERGY_MIN_RMS


def maybe_auto_selftest(site: Path, doc: dict) -> None:
    """On a quiet-room status tick, start a calibration test if due (never raises into capture).

    The decision is deterministic from the listener's own status, the recent listener
    rows and the last calibration time; the self-test re-checks the gate under its lock.
    """
    try:
        import household_selftest as hs
        due, why = hs.auto_due(site, time.time(), status=doc)
        if due:
            hs.spawn_auto(site)
    except Exception as exc:  # a calibration failure must never stop listening
        print(f"auto self-test not started: {type(exc).__name__}: {str(exc)[:200]}",
              file=sys.stderr)


def offer(q: queue.Queue, item, ledger: Ledger) -> None:
    """Bounded hand-off: when full, drop the OLDEST queued segment and count it."""
    while True:
        try:
            q.put_nowait(item)
            return
        except queue.Full:
            try:
                q.get_nowait()
                ledger.count("drops")
            except queue.Empty:
                pass


ECHO_SHARE_MAX = 0.6  # a transcript more than this share vocabulary words is a prompt echo
ECHO_REPEAT_MAX = 2  # any word repeated more than this is a prompt echo
STOP_MAX_TOKENS = 4  # a short "Миша стоп" is a deliberate stop, not an echo


def echo_words(vocab: dict) -> set[str]:
    """Every word the recognizer prompt, hint words, stop words and stop phrases can supply."""
    words = set(vocab["hint_words"]) | set(vocab["stop_words"])
    words |= set(ah.tokens(vocab["prompt"]))
    for phrase in vocab["stop_phrases"]:
        words |= set(phrase)
    return words


def call_rejection(text: str, idx: int, toks: list[str], vocab: dict) -> str | None:
    """Why a hint-word match is not a call, or None. A whisper prompt echo is a model artefact, not speech."""
    after = toks[idx + 1:]
    if len(toks) <= STOP_MAX_TOKENS and ah.is_stop(after, vocab):
        return None
    counts = {}
    for t in toks:
        counts[t] = counts.get(t, 0) + 1
    worst = max(counts.values())
    if worst > ECHO_REPEAT_MAX:
        return f"prompt echo: a word repeats {worst} times"
    words = echo_words(vocab)
    share = sum(1 for t in toks if t in words) / len(toks)
    if share > ECHO_SHARE_MAX:
        return f"prompt echo: vocabulary share {share:.2f}"
    if not any(t not in words for t in after):
        return "no command word after the hint word"
    return None


def hint_match(text: str, vocab: dict, prompted: bool = True):
    """(idx, offset, toks) for a call, else (None, reason) when a hint word was heard but rejected.

    The echo filters apply only to a prompted recognizer (whisper). GigaAM takes no prompt, so a
    bare name from it is someone saying the name.
    """
    found = ah.find_hint(text, vocab)
    if found is None:
        return None, None
    idx, offset, toks = found
    reason = call_rejection(text, idx, toks, vocab) if prompted else None
    if reason is not None:
        return None, reason
    return found, None



def transcribe_segment(wav: Path, vocab: dict, row: dict | None = None) -> str:
    """The one text per segment that feeds both the digest store and hint detection.

    GigaAM decides: when it hears no words the segment has no text. Whisper base (ru, then
    en) runs only when GigaAM is unavailable, and not after a timeout: the worker is still
    busy with this segment, so whisper would compete with it for the same CPU and delay the
    next segments (2026-12-21: under load the fallback itself timed out at 120 s, row
    UNKNOWN). It used to take an English pass whenever GigaAM heard nothing, and so was fed
    music and noise: it invented sentences and echoed the prompt's "stop listening", which
    paused capture (2026-12-10). `row` gets the accepted language as `lang` and whose answer
    it is as `engine`.
    """
    heard = GIGAAM.transcribe(wav)
    if row is not None:
        # A timeout is not whisper's answer: no fallback runs, so the row says which engine
        # did not answer instead of naming the model that never ran.
        row["engine"] = "gigaam-timeout" if GIGAAM.timed_out else ("whisper-base" if heard is None else "gigaam")
    if heard is not None:
        if not (heard and ah.text_gate(heard).startswith("PASS")):
            return ""
        if row is not None:
            row["lang"] = "ru"
            if getattr(GIGAAM, "voice", None):
                row["voice"], row["voice_scores"] = GIGAAM.voice, GIGAAM.voice_scores
        return heard
    if GIGAAM.timed_out:
        return ""
    for lang in ah.LANGS:
        text = ah.transcribe(wav, vocab["prompt"], lang, BASE)
        if text and ah.text_gate(text).startswith("PASS"):
            if row is not None:
                row["lang"] = lang
            return text
    return ""


def stop_action(site: Path, row: dict, text: str, now: float, vocab: dict,
                after_hint: list[str] | None = None) -> None:
    """A spoken stop suspends capture and is recorded without its sentence.

    The brief's stop words apply to anyone in the house, so this runs on the
    segment's text whether or not it addresses Mishe (`tau.is_stop`). A stop right
    after the hint word ("Миша стоп") may be one letter off and is accepted too
    (`ah.is_stop`, the listener's existing rule). `now` is the segment time.
    """
    phrase = tau.stop_phrase(text)
    # The hint rule is a fuzzier match (one letter off after the wake word), so it is
    # named separately: its phrase is not a literal match in the text.
    if after_hint and ah.is_stop(after_hint, vocab):
        phrase = phrase or "after hint: " + " ".join(after_hint[:3])
    if phrase is None:
        return
    row["suspended_until"] = round(tau.suspend_capture(site, now, phrase), 1)
    row["action"] = "suspended audio 1 h"


def _psi_windows(path: Path) -> tuple[float | None, float | None]:
    """(avg10, avg60) of the ``some`` line; unreadable or malformed stays None."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None, None
    return psi_some_avg(text, "avg10"), psi_some_avg(text, "avg60")


def slice_root() -> Path:
    """This user service's cgroup directory, the parent of mishe.slice and its siblings."""
    return Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service")


def _psi_total(path: Path) -> int | None:
    """The ``some`` line's cumulative stall microseconds; unreadable or malformed stays None."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    return psi_some_total(text)


def memory_pressure_snapshot(root: Path | None = None) -> dict[str, object]:
    """Host, own-slice and hottest-sibling memory PSI at the end of a row.

    The 2026-12-23 11:52-13:08Z host memory-PSI episode came from a sibling
    plant while mishe.slice read 0.00, and GigaAM's worst tail cluster sat
    inside it (SITE_HOME/discovery/assessment-gigaam-host-psi-composite-20261223.md).
    The 10-minute discovery scan cannot tie one slow row to an episode, so
    each row carries the host ``some`` avg10/avg60 and the same windows for
    mishe.slice and the hottest sibling slice by avg60. The 15:09:50/57 and
    15:41:48/55Z slow pairs sat at zero memory PSI, so each row also carries
    host and own-slice CPU PSI and host IO PSI; all ``some`` windows stay None
    when a source is unreadable, never zero.
    """
    host10, host60 = _psi_windows(Path("/proc/pressure/memory"))
    host_cpu10, host_cpu60 = _psi_windows(Path("/proc/pressure/cpu"))
    host_io10, host_io60 = _psi_windows(Path("/proc/pressure/io"))
    if root is None:
        root = slice_root()
    try:
        slices = sorted(root.glob("*.slice"))
    except OSError:
        slices = []
    own10, own60 = _psi_windows(root / "mishe.slice" / "memory.pressure")
    own_cpu10, own_cpu60 = _psi_windows(root / "mishe.slice" / "cpu.pressure")
    sib_name: str | None = None
    sib10: float | None = None
    sib60: float | None = None
    for slice_dir in slices:
        if slice_dir.name == "mishe.slice":
            continue
        value10, value60 = _psi_windows(slice_dir / "memory.pressure")
        if value60 is None:
            continue
        if sib60 is None or value60 > sib60:
            sib_name, sib10, sib60 = slice_dir.name, value10, value60
    return {
        "host_mem_psi10": host10,
        "host_mem_psi60": host60,
        "own_mem_psi10": own10,
        "own_mem_psi60": own60,
        "sibling_mem_name": sib_name,
        "sibling_mem_psi10": sib10,
        "sibling_mem_psi60": sib60,
        "host_cpu_psi10": host_cpu10,
        "host_cpu_psi60": host_cpu60,
        "own_cpu_psi10": own_cpu10,
        "own_cpu_psi60": own_cpu60,
        "host_io_psi10": host_io10,
        "host_io_psi60": host_io60,
    }


def process(seg: Segment, ledger: Ledger, site: Path, vocab: dict, room: str, device: str,
            fifo_source: str | None = None) -> int:
    """Transcribe and record one segment; returns the words the transcriber heard (0 if none)."""
    tmp = Path(tempfile.mkdtemp(prefix="audio-listen-"))
    wav = tmp / "segment.wav"
    source = seg.source or device
    is_fifo = fifo_source is not None and source == fifo_source
    row = {"t": round(seg.t, 1), "room": room, "source": source, "seconds": SEG_S,
           "new_s": round(seg.new_s, 2), "mode": "listen"}
    named_call = False  # set when the transcript names Mishe (see below)
    if seg.queued_at is not None:
        # Seconds the segment waited for a worker before classify started: separates a
        # queue backlog (capture ahead of transcription) from a slow classify itself,
        # which elapsed_s alone cannot. Absent when the segment was never queued.
        row["queue_wait_s"] = round(max(0.0, time.monotonic() - seg.queued_at), 2)
    try:
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(ah.RATE)
            w.writeframes(seg.pcm)
        row["rms"], row["samples"] = ah.rms_of_wav(wav)
        row["zcr"], row["crest"] = ah.derived_wav_stats(wav)
        started = time.monotonic()
        # The slice's cumulative CPU stall at classify start: the avg10 windows are
        # trailing averages read at row end and lag a burst onset (2026-12-23: the
        # first slow row of a burst carries own_cpu_psi10 median 19.6 against 42.3
        # within the burst). Their total counter is exact by subtraction, so the row
        # gets the slice's own stall seconds for this classify next to elapsed_s.
        cpu_stall_start = _psi_total(slice_root() / "mishe.slice" / "cpu.pressure")
        gate = ah.gate_wav(wav)
        # GigaAM normalizes level, so quiet speech under the fixed energy gate is still
        # speech while pure noise at the same level transcribes as nothing (2026-12-21).
        soft_floor = calibrated_soft_energy(site)
        if (not gate.startswith("PASS") and gate.startswith("DROP energy: silence")
                and float(row.get("rms") or 0) >= soft_floor):
            gate = (f"PASS soft energy (RMS {row.get('rms')} >= "
                    f"{soft_floor:g}; GigaAM level-normalized)")
        row["gate"] = gate
        if gate.startswith("PASS"):
            # One transcription pass per segment: its text feeds the digest store
            # (gated by text_around_us) and hint detection from the same text.
            text = transcribe_segment(wav, vocab, row)
            # A row that names Mishe without a clean HINT match (a long sentence, a fused name) is
            # stored as text-around-us and must wake the call watcher now, not at the next HINT.
            # 2027-01-01: a named 14:18Z sentence waited 58 min for a HINT row before a pass read it.
            named_call = bool(text) and ht.names_mishe(text)
            # True when this inference spawned the resident worker: the first segment after a
            # listener self-reload or worker drop pays the ONNX model load (~5 s, disk I/O with
            # low CPU PSI) and must not be read as contention.
            row["worker_cold"] = GIGAAM.cold
            row["words"] = len(text.split())
            window = ah.selftest_window(site, seg.t) if text else None
            if text and window is not None:
                # A self-test says a known phrase; keep its transcript out of the
                # household stream and never let it look like a call.
                row["stored"] = "selftest"
                row["status"] = "SELFTEST"
                ah.record_selftest_capture(site, {"t": row["t"], "id": window.get("id"),
                                                  "text": text})
            elif text:
                # Whisper's prompted pass can echo the prompt ("Миша"); GigaAM takes no prompt, so
                # its bare name is real speech and must reach the text-around-us stream.
                prompt = "" if row.get("engine") == "gigaam" else vocab["prompt"]
                row["stored"] = tau.accept(site, seg.t, text, prompt, row.get("voice"))
                found, reason = hint_match(text, vocab, prompted=row.get("engine") != "gigaam")
                if found is not None:
                    idx, offset, toks = found
                    hint = text[offset:].strip()
                    row.update(status="HINT", hint=hint, text=hint)
                    stop_action(site, row, text, seg.t, vocab, toks[idx + 1:])
                else:
                    stop_action(site, row, text, seg.t, vocab)
                    row["status"] = "SPOT_UNCONFIRMED" if reason else "NO_HINT"
                    if reason:
                        row["reject"] = reason
                # Derived labels only (accepted hint word, house/device category + room): no sentence.
                hint_word = tau.prompt_hint(hint) if found is not None else None
                row["labels"] = len(tau.record_labels(site, seg.t, text, hint_word))
            elif text == "":
                row["status"] = "NO_SPEECH"
        else:
            row["status"] = "SILENT_OR_DROPPED"
        # Classify wall time per segment: compare with SEG_S to see whether the
        # single worker can keep up (drop-oldest sheds audio when it cannot).
        row["elapsed_s"] = round(time.monotonic() - started, 2)
        # Slice CPU stall during this classify, from the counter read at start: exact
        # waiting time, unlike the trailing avg10 windows below. Absent (never zero)
        # when either read was unreadable.
        cpu_stall_end = _psi_total(slice_root() / "mishe.slice" / "cpu.pressure")
        if cpu_stall_start is not None and cpu_stall_end is not None:
            row["own_cpu_stall_s"] = round(max(0, cpu_stall_end - cpu_stall_start) / 1e6, 2)
        # Host 1-min load at the end of classify: lets the elapsed tail be tied
        # to CPU contention from other minds' wakes (health wall 2026-12-06).
        row["load1"] = round(os.getloadavg()[0], 2)
        # Per-row host/own/sibling memory PSI: joins GigaAM tail latency to a
        # foreign pressure episode exactly instead of through 10-min scans.
        row.update(memory_pressure_snapshot())
        # The level the RMS above was measured at: same field on every row so a day's
        # floor can be compared to the gain that produced it (see capture_gain).
        if ledger.gain is not None:
            row["gain_pct"] = ledger.gain.get("pct")
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, wave.Error) as exc:
        row["status"] = "UNKNOWN"
        row["reason"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ah.emit(site, row)
    ledger.count("segments")
    if row["status"] != "UNKNOWN":
        ledger.add("analysed", seg.new_s, when=seg.t)
        if str(row.get("gate", "")).startswith("PASS"):
            ledger.add("gate_passed", 0.0, when=seg.t)
            if float(row.get("rms") or 0) >= LOUD_RMS_MIN:
                ledger.add("loud", 0.0, when=seg.t)
                if row.get("words"):
                    ledger.add("text_loud", 0.0, when=seg.t)
                if float(row.get("rms") or 0) >= VERY_LOUD_RMS_MIN:
                    ledger.add("very_loud", 0.0, when=seg.t)
                    if row.get("words"):
                        ledger.add("text_very_loud", 0.0, when=seg.t)
        if row.get("words"):
            ledger.add("text", 0.0, when=seg.t)
        # Room sound or digital silence: a segment at silence level is captured time that
        # carries no room audio, so a long run of it names a dead source, not a quiet house.
        if float(row.get("rms") or 0) <= SILENT_RMS_MAX:
            ledger.add("silent", seg.new_s, when=seg.t)
        else:
            rms = float(row.get("rms") or 0)
            ledger.add("room", seg.new_s, when=seg.t)
            ledger.add("room_fifo" if is_fifo else "room_camera", seg.new_s, when=seg.t)
            if rms <= LOW_LEVEL_RMS_MAX:
                ledger.add("level", seg.new_s, when=seg.t)
            if is_fifo and rms <= LOW_LEVEL_RMS_MAX:
                ledger.add("level_fifo", seg.new_s, when=seg.t)
            elif not is_fifo and rms <= CAMERA_LOW_LEVEL_RMS_MAX:
                ledger.add("level_camera", seg.new_s, when=seg.t)
    if row["status"] == "HINT":
        ledger.add("hint", 0.0, {"t": row["t"], "lang": row["lang"], "text": row["text"]},
                   when=seg.t)
        ah.chain_call_watcher(site)  # the resident listener answers calls as the one-shot window did
    elif row.get("status") in ("NO_HINT", "SPOT_UNCONFIRMED"):
        if named_call:
            ah.chain_call_watcher(site)  # a named sentence the watcher must read now
        else:
            # A spoken yes/no answering an open long_lived confirmation has no wake word (no
            # HINT row), so chain the watcher on ordinary room speech while the confirmation is
            # fresh; it resolves the pending task from that row.
            ah.chain_if_confirm_pending(site)
    return int(row.get("words") or 0)


def worker(q: queue.Queue, ledger: Ledger, site: Path, vocab: dict, room: str, device: str,
           fifo_floor: SourceFloor | None = None, fifo_source: str | None = None) -> None:
    while True:
        seg = q.get()
        if seg is None:
            return
        words = process(seg, ledger, site, vocab, room, device, fifo_source)
        if fifo_floor is not None and fifo_source is not None and seg.source == fifo_source:
            # The transcriber's word count is the content evidence the capture side cannot see.
            fifo_floor.heard(seg.new_s, words, time.monotonic())


def start_arecord(device: str, err) -> subprocess.Popen:
    return subprocess.Popen(
        ["arecord", "-q", "-D", device, "-f", "S16_LE", "-r", str(ah.RATE), "-c", "1", "-t", "raw"],
        stdout=subprocess.PIPE, stderr=err)


def gbt_capture_ready(fifo: Path = GBT_CAPTURE_FIFO, status: Path = GBT_STATUS,
                      now: float | None = None) -> bool:
    """True when the gbt bridge is live (fresh status file), its capture FIFO exists,
    and the bridge reports its speaker link connected.

    A FIFO left behind by a stopped bridge still exists, so the status age is what tells a
    live capture path from a dead one; a missing or stale status falls back to the camera.
    The bridge also rewrites a fresh status while the speaker is off, with ``link``
    ``not-connected`` and no sink: opening the FIFO then returns EOF at once, and choosing
    it spins the listener in RESTARTING instead of using the camera (2026-12-24 14:52Z:
    the Bose disconnected and the listener captured nothing for ~2 h while the bridge
    status stayed fresh). A status that explicitly says the capture is not flowing (or
    names a ``capture_error``) is not a usable source either: choosing it reads silence
    until the floor hold abandons it to the camera (2027-01-01 05:45Z: the capture
    profile restore failed and the bridge reported ``capture_flowing: false`` while the
    link stayed connected). A status without a ``link`` word keeps the old existence+age
    contract for older bridges, and neither capture field is required when absent.
    """
    try:
        if not fifo.exists():
            return False
        age = (time.time() if now is None else now) - status.stat().st_mtime
        if not (0 <= age <= GBT_STATUS_FRESH_S):
            return False
        doc = json.loads(status.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict):
        return False
    if doc.get("capture_flowing") is False or doc.get("capture_error"):
        return False
    link = doc.get("link")
    if isinstance(link, str):
        return link == "connected" and doc.get("link_fresh") is not False
    return True


def source_gain(volume: int = GBT_SOURCE_VOLUME, prefix: str = GBT_SOURCE) -> tuple[str | None, str]:
    """Make the Bose capture source's volume ``volume``; returns (source name, cause).

    The source appears only after the bridge has switched the card to its HFP profile, so a
    missing source is (None, "") - nothing to set yet, not a failure. The volume is set only
    when it differs: a reconnect or a profile reselect can reset it, and the reminder runs
    while the FIFO is held, but an unchanged source is not rewritten every tick. pactl
    missing or failing returns the reason in the second slot, so the status records UNKNOWN
    instead of pretending the gain was applied.
    """
    try:
        listed = subprocess.run(["pactl", "list", "short", "sources"],
                                capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"pactl: {exc}"[:200]
    if listed.returncode != 0:
        return None, f"pactl list rc={listed.returncode}"[:200]
    names = [parts[1] for parts in (ln.split("\t") for ln in listed.stdout.splitlines())
             if len(parts) > 1 and parts[1].startswith(prefix)]
    if not names:
        return None, ""
    for name in names:
        try:
            now = subprocess.run(["pactl", "get-source-volume", name],
                                 capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            return name, f"pactl: {exc}"[:200]
        m = re.search(r"(\d+)%", now.stdout) if now.returncode == 0 else None
        if m is not None and int(m.group(1)) == volume:
            continue
        try:
            done = subprocess.run(["pactl", "set-source-volume", name, f"{volume}%"],
                                  capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            return name, f"pactl: {exc}"[:200]
        if done.returncode != 0:
            return name, f"set-source-volume rc={done.returncode}: {done.stderr.strip()[:160]}"
    return names[0], ""


def start_fifo(fifo: Path, err) -> subprocess.Popen:
    """Read the bridge FIFO through cat: closing stdout on stop closes the reader, so gbt restores playback."""
    return subprocess.Popen(["cat", str(fifo)], stdout=subprocess.PIPE, stderr=err)


def arecord_reason(err) -> str | None:
    """arecord's last non-empty stderr line, or None. It names the device error (e.g. a missing card)."""
    if err is None:
        return None
    try:
        err.seek(0)
        text = err.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return None
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1][:200] if lines else None


def read_chunk(proc: subprocess.Popen, n: int = BPS, timeout: float = 5.0) -> bytes | None:
    """Exactly n bytes, or None when the device stalls or closes."""
    buf = bytearray()
    fd = proc.stdout.fileno()
    while len(buf) < n:
        ready, _, _ = select.select([fd], [], [], timeout)
        if not ready:
            return None
        part = os.read(fd, n - len(buf))
        if not part:
            return None
        buf += part
    return bytes(buf)


def stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()



class SourceFloor:
    """Recent level and text yield of one capture source, to judge whether it carries the room.

    Two questions with different windows. Level: segments are judged by RMS against
    LOW_LEVEL_RMS_MAX, the same floor and share the status reading uses, over FLOOR_HOLD_S.
    Content: words per 100 s of transcribed time over CONTENT_HOLD_S, because a band-limited
    murmur (low floor share, no words) and a quiet hour with speech pass or fail the level
    test in the wrong direction (2026-12-22). Only evidence inside each window is kept: after
    a switch the old source's rows must not decide for the new one.
    """

    def __init__(self, hold_s: float | None = None, content_s: float | None = None):
        self.hold_s = FLOOR_HOLD_S if hold_s is None else hold_s
        self.content_s = CONTENT_HOLD_S if content_s is None else content_s
        self.ev: collections.deque = collections.deque()
        self.words: collections.deque = collections.deque()  # (now, seconds, words) from the transcriber

    def add(self, seconds: float, rms: float, now: float) -> None:
        self.ev.append((now, seconds, rms))
        cut = now - max(self.hold_s, self.content_s)
        while self.ev and self.ev[0][0] < cut:
            self.ev.popleft()

    def reset(self) -> None:
        """Forget all evidence (after a switch: the old source must not decide for the new one)."""
        self.ev.clear()
        self.words.clear()

    def heard(self, seconds: float, words: int, now: float) -> None:
        """Record one transcribed segment's captured seconds and word count.

        Text is known only after transcription, while the level is known at capture, so the
        content evidence arrives late and is kept by its own window; a segment that yields
        no text is still captured time (it counts against the rate).
        """
        self.words.append((now, seconds, words))
        cut = now - self.content_s
        while self.words and self.words[0][0] < cut:
            self.words.popleft()

    def floor_share(self) -> float | None:
        """Share of held seconds at/below the floor level, or None before enough evidence."""
        cut = (self.ev[-1][0] - self.hold_s) if self.ev else 0.0
        # Snapshot before iterating: a worker thread trims self.ev in add() while this loop
        # runs (the capture thread and the transcription workers share one SourceFloor), and
        # a deque popleft during iteration raises RuntimeError, which would end the listener.
        held = [e for e in list(self.ev) if e[0] >= cut]
        total = sum(s for _, s, _ in held)
        if total < self.hold_s:
            return None
        low = sum(s for _, s, r in held if r <= LOW_LEVEL_RMS_MAX)
        return low / total

    def words_per_100s(self) -> float | None:
        """Words per 100 s of transcribed time over the content window, or None before enough.

        The denominator is the seconds the workers actually transcribed (`heard`), not all
        captured seconds: a segment dropped from the queue (drop-oldest under load) is in
        neither the word count nor the denominator, and one that yields no text is still
        counted against the rate. Enough is CONTENT_MIN_SHARE of the window's seconds
        captured: a full window of wall time cannot hold a full window of audio (7 s per
        8 s hop, inactive stretches).
        """
        cut = (self.words[-1][0] - self.content_s) if self.words else 0.0
        held = [e for e in list(self.words) if e[0] >= cut]  # snapshot: see floor_share
        total = sum(s for _, s, _ in held)
        if total < self.content_s * CONTENT_MIN_SHARE:
            return None
        return 100.0 * sum(w for _, _, w in held) / total

    def recent_words_per_100s(self) -> float | None:
        """Words per 100 s over the last KEEP_RECENT_S before the newest captured row, or None.

        The 600 s rate lags: after the source goes silent, speech from minutes ago still
        holds it above the keep rate for up to the window. This shorter rate answers whether
        the source is transcribing now, which is what a keep claims. Same denominator and
        minimum evidence as words_per_100s, over its own span.

        The span ends at the newest captured row (`ev`), not the newest `heard` row: the
        worker calls `heard` for every processed FIFO segment (0 words when the energy gate
        dropped it or it carries no speech), so `words` normally advances with `ev`. They
        diverge when transcription completions lag capture by more than KEEP_RECENT_S (a
        worker blocked on GIGAAM_TIMEOUT_S or a queue backlog; journal 2026-12-21 19:01Z:
        `elapsed_s` 60-77 s and FIFO row gaps of 242-372 s). A cut from `words` would then
        keep reading the last minute of speech before the stall for the whole stall.
        """
        newest = self.ev[-1][0] if self.ev else (self.words[-1][0] if self.words else 0.0)
        cut = newest - KEEP_RECENT_S
        held = [e for e in list(self.words) if e[0] >= cut]  # snapshot: see floor_share
        total = sum(s for _, s, _ in held)
        if total < KEEP_RECENT_S * CONTENT_MIN_SHARE:
            return None
        return 100.0 * sum(w for _, _, w in held) / total

    def carries_no_room(self) -> bool:
        share = self.floor_share()
        rate = self.words_per_100s()
        # Transcribed speech outranks the level: a floor-level window still yielding words
        # at the keep rate is being heard. The keep must hold in the recent window too: the
        # 600 s rate decays slowly, so after the source goes silent it stays high for minutes
        # and kept a digitally silent FIFO for up to 210 s (2026-12-21, replay). Between the
        # low and keep rates the level decides; with no content evidence it alone does.
        if (rate is not None and rate >= KEEP_WORDS_PER_100S
                and (recent := self.recent_words_per_100s()) is not None
                and recent >= KEEP_WORDS_PER_100S):
            return False
        if share is not None and share >= LOW_LEVEL_SHARE:
            return True
        return rate is not None and rate < LOW_WORDS_PER_100S


def pcm_rms(pcm: bytes) -> float:
    """RMS of one 16-bit mono PCM segment, the same scale as the row's rms."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return 0.0
    return (sum(s * s for s in samples) / len(samples)) ** 0.5


def capture_loop(site: Path, ledger: Ledger, q: queue.Queue, device: str, stop: threading.Event,
                 capture_fifo: str | None = None, fifo_floor: SourceFloor | None = None) -> bool:
    """Capture until stopped; True when the stop was a pin reload, False for a real stop.

    With `capture_fifo` set and a fresh gbt bridge status, the Bose microphone through the
    bridge FIFO is the first source; the camera `device` is the fallback when the bridge
    is absent or stale. Closing the FIFO reader restores the speaker's a2dp-sink profile.
    The FIFO is abandoned for the camera when its own recent segments are mostly at floor
    level or yield almost no text (SourceFloor, fed by the workers through `fifo_floor`): a
    live bridge can say capture_flowing while the Bose mic carries a band-limited murmur, and
    the camera hears the room. The FIFO is retried after FIFO_RETRY_S.
    """
    reload = False
    proc = None
    err = None
    seg = None
    last = time.monotonic()
    last_status = 0.0
    cause = None
    using_fifo = False
    if fifo_floor is None:
        fifo_floor = SourceFloor()
    fifo_skip_until = 0.0  # monotonic time before which the FIFO is not retried
    after_speaking = False  # a speaking lock was just released; hold the FIFO out a grace window
    gain_next = 0.0  # monotonic time of the next Bose source gain check while the FIFO is held
    try:
        while not stop.is_set():
            mono = time.monotonic()
            delta = mono - last
            last = mono
            stop_until = ah.is_suspended(site, time.time())
            # The mouth holds speaking.lock while a line plays: do not transcribe Mishe's
            # own voice into the text-around-us stream and wake the watcher on it.
            speak_until = None if stop_until is not None else ah.speaking_until(site, time.time())
            if stop_until is not None or speak_until is not None:
                stop_proc(proc)
                proc = None
                if speak_until is not None:
                    after_speaking = True
                state = "SUSPENDED"
                cause = "household_stop" if stop_until is not None else "speaking"
                waited = time.monotonic()
                stop.wait(5)
                paused = time.monotonic() - waited
                ledger.add("suspended", paused)  # excluded from wall; explains WARMING
                ledger.add("suspended_stop" if cause == "household_stop" else "suspended_speaking", paused)
                last = time.monotonic()
            else:
                state = "LISTENING"
                cause = None
                if after_speaking:
                    fifo_skip_until = max(fifo_skip_until, mono + FIFO_AFTER_SPEAKING_S)
                    after_speaking = False
                ledger.add("wall", delta)
                if proc is not None and not using_fifo and capture_fifo and mono >= fifo_skip_until:
                    if gbt_capture_ready(Path(capture_fifo)):
                        # The retry is a deadline, not a condition of proc being None: while
                        # the camera keeps delivering, proc never clears and the FIFO rest
                        # would never end (2026-12-23: one fallback at 07:05Z held the camera
                        # for 6 h+, so the documented retry could not happen). Release the
                        # camera and let the choice below reopen the FIFO.
                        stop_proc(proc)
                        proc = None
                    else:
                        # Bridge not ready: re-arm so the camera is not torn down and
                        # restarted on every chunk while the bridge stays absent.
                        fifo_skip_until = mono + FIFO_RETRY_S
                if proc is None:
                    wants_fifo = (bool(capture_fifo) and time.monotonic() >= fifo_skip_until
                                  and gbt_capture_ready(Path(capture_fifo)))
                    using_fifo = wants_fifo
                    err = tempfile.TemporaryFile()
                    if using_fifo:
                        proc = start_fifo(Path(capture_fifo), err)
                        ledger.device = capture_fifo
                    else:
                        proc = start_arecord(device, err)
                        ledger.device = device
                    seg = Segmenter()
                    source = capture_fifo if using_fifo else device
                chunk = read_chunk(proc)
                if chunk is None:
                    ledger.capture_error = arecord_reason(err)
                    if err is not None:
                        err.close()
                        err = None
                    stop_proc(proc)
                    proc = None
                    ledger.count("restarts")
                    state = "RESTARTING"
                    stop.wait(2)
                else:
                    ledger.capture_error = None
                    ledger.add("captured", 1.0)
                    ledger.add("captured_fifo" if using_fifo else "captured_camera", 1.0)
                    segs = seg.feed(chunk, time.time(), source)
                    for item in segs:
                        item.queued_at = time.monotonic()
                        offer(q, item, ledger)
                    if using_fifo:
                        for item in segs:
                            fifo_floor.add(item.new_s, pcm_rms(item.pcm), time.monotonic())
                        if fifo_floor.carries_no_room():
                            # The bridge is live but its microphone carries only floor or almost no
                            # text: switch to the camera and give the FIFO a bounded rest.
                            stop_proc(proc)
                            proc = None
                            if err is not None:
                                err.close()
                                err = None
                            fifo_floor.reset()
                            fifo_skip_until = time.monotonic() + FIFO_RETRY_S
                            ledger.count("restarts")
                            state = "RESTARTING"
                if using_fifo and proc is not None and time.monotonic() >= gain_next:
                    # The bridge's source appears a moment after the card switches, and a
                    # reconnect can reset its volume: keep the pactl gain applied while the
                    # FIFO is held. Only a failed read is retried sooner; an unchanged source
                    # costs one read per tick, not a write.
                    name, why = source_gain()
                    ledger.source_gain = name
                    ledger.source_gain_error = why or None
                    gain_next = time.monotonic() + (GAIN_RETRY_S if why else GAIN_EVERY_S)
            if time.monotonic() - last_status >= STATUS_EVERY:
                # One amixer read per status tick: the level can change under a restore,
                # and every RMS in the window scales with it, so it is sampled beside them.
                # A failed read is UNKNOWN, not the last level: the card can be released and
                # the level changed meanwhile, so keeping the old value would label new RMS
                # with a gain that did not produce it. The Bose FIFO has no Camera mixer.
                ledger.gain = None if using_fifo else capture_gain()
                doc = status_doc(ledger, state, cause=cause)
                write_status(site, doc)
                maybe_auto_selftest(site, doc)
                last_status = time.monotonic()
                # Follow the pin: a promotion with different bytes ends this copy cleanly, and
                # listen() re-execs onto the pinned one after the shutdown below. Checked on the
                # status tick, so a reload costs at most one tick of old code. The resident
                # worker is a child of this release, not of this script: a pin that changed only
                # tools/gigaam_worker.py must reload too, or the worker keeps its old bytes.
                if pin_reload_due(site) is not None or helper_reload_due(site):
                    reload = True
                    stop.set()
    finally:
        stop_proc(proc)
        if err is not None:
            err.close()
        # The workers stop after this returns, so their late word counts must not judge
        # the next FIFO session.
        fifo_floor.reset()
    return reload


def listen(args: argparse.Namespace) -> int:
    site = ah.site_home(args.site)
    try:
        vocab = ah.load_vocabulary(site)
    except (OSError, ValueError) as exc:
        write_status(site, {"t": round(time.time(), 1), "state": "UNKNOWN",
                            "reason": f"vocabulary: {type(exc).__name__}: {str(exc)[:200]}"})
        return 3
    ledger = restore_ledger(site)
    ledger.device = args.device
    q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
    fifo = getattr(args, "capture_fifo", None)
    fifo_floor = SourceFloor()  # shared: capture adds levels, the workers add word counts
    threads = [threading.Thread(target=worker,
                                args=(q, ledger, site, vocab, args.room, args.device,
                                      fifo_floor, fifo),
                                daemon=True) for _ in range(WORKERS)]
    for th in threads:
        th.start()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        reload = (capture_loop(site, ledger, q, args.device, stop, fifo, fifo_floor) if fifo
                  else capture_loop(site, ledger, q, args.device, stop))
    except KeyboardInterrupt:
        reload = False
    finally:
        for _ in threads:
            offer(q, None, ledger)  # one stop sentinel per worker
        for th in threads:
            th.join(timeout=60)
        GIGAAM.close()
        write_status(site, status_doc(ledger, "STOPPED"))
    # After the clean shutdown, not before: the re-exec keeps the pid, so a half-closed
    # arecord stream or worker would leak into the new copy. Only the pin check sets this,
    # so a SIGTERM stop stays stopped. A worker-only pin move re-execs this script's pinned
    # copy (identical bytes) to respawn the worker from the pin.
    if reload:
        target = pin_reload_due(site) or Path(site, "runtime", "current", "tools", "audio_listener.py")
        save_ledger(site, ledger)
        exec_pinned(target)
    else:
        # A clean stop ends this pid's listening stream; a later process must start its own
        # window rather than adopt this one if it happens to reuse the pid.
        try:
            ledger_path(site).unlink()
        except OSError:
            pass
    return 0


def reading(doc: dict | None, now: float) -> tuple[str, str]:
    """(GREEN|RED|UNKNOWN, reason) from a status document. Anything not freshly observed is UNKNOWN."""
    if doc is None:
        return "UNKNOWN", "no listener status file"
    age = now - float(doc.get("t", 0))
    if age > STALE_S:
        return "UNKNOWN", f"status stale: {round(age)} s old"
    state = doc.get("state")
    cause = doc.get("suspend_cause")
    if state == "SUSPENDED":
        # Only a household stop is a missing observation. A speaking-lock snapshot is the
        # listener avoiding Mishe's own voice; the rolling hour's coverage still stands, so
        # it reads through instead of flapping UNKNOWN on a stop that never happened.
        if cause != "speaking":
            return "UNKNOWN", ("suspended by a household stop: not observed"
                               if cause == "household_stop" else "suspended: not observed")
    elif state != "LISTENING":
        why = f"listener state {state}"
        if state == "RESTARTING":
            # capture_error is the arecord/FIFO failure that caused the restart; expose it
            # (and the restart count) so a reader can tell a two-second retry from a loop.
            restarts = doc.get("restarts")
            err = doc.get("capture_error")
            parts = []
            if isinstance(restarts, (int, float)) and not isinstance(restarts, bool):
                parts.append(f"{int(restarts)} restarts since start")
            if isinstance(err, str) and err:
                parts.append(f"capture error: {err}")
            if parts:
                why += " (" + "; ".join(parts) + ")"
        return "UNKNOWN", why
    cov_state = doc.get("coverage_state")
    # A stop or speaking pause explains the missing share; without it, coverage reads like an
    # unexplained gap (2026-12-10: 9 h of the day suspended, GREEN 0.992 covered 16 min).
    reasons = suspended_reasons(doc)
    stopped = f" ({'; '.join(reasons)})" if reasons else ""
    # The yield/code clauses are built below for GREEN/RED; build them before the WARMING
    # return too, or the ~10 min after every restart is blind to a silent transcriber and to
    # a listener restarted onto the wrong release (2026-12-14 22:07Z restart: the WARMING
    # signal hid loud/very-loud yield, readable only in the raw status JSON).
    share = doc.get("text_share_passed")
    heard = (f"; {round(share * 100)}% of the segments transcribed returned text"
             if isinstance(share, (int, float)) else "")
    loud, tloud = doc.get("loud_1h"), doc.get("text_loud_1h")
    if isinstance(loud, (int, float)) and not isinstance(loud, bool):
        heard += f"; text in {tloud or 0} of {int(loud)} loud (RMS>=800) segments"
    very, tvery = doc.get("very_loud_1h"), doc.get("text_very_loud_1h")
    if isinstance(loud, (int, float)) and not isinstance(loud, bool) and isinstance(very, (int, float)) and not isinstance(very, bool) and very >= VERY_LOUD_MIN_N:
        heard += f", including {tvery or 0} of {int(very)} very loud (RMS>=3400)"
    silent_state = silent_capture_state(doc)
    heard += silent_clause(doc)
    heard += low_level_clause(doc)
    code = code_clause(doc)
    if cov_state == "WARMING":
        need = doc.get("warming_need_s")
        more = f"{round(need)} s more listening needed" if isinstance(need, (int, float)) else ""
        why = "; ".join([*reasons, *([more] if more else [])])
        return "UNKNOWN", "warming up: " + (why or "coverage not yet measured") + heard + code
    # The transcriber's yield sits beside coverage in the same reason: on 2026-12-14 coverage
    # stayed GREEN 0.99 while text share fell to 5% (12-14 of ~4500 segments), so a GREEN
    # line alone told a reader the listener worked while almost nothing was being heard.
    if cov_state == "RED":
        return "RED", f"coverage {doc.get('coverage')} under {COVERAGE_MIN}{stopped}{heard}{code}"
    if cov_state == "GREEN" and silent_state == "SILENT":
        # Coverage is real (bytes arrived every second) but no segment carried room sound, so
        # the listener heard nothing to judge: UNKNOWN, never GREEN (2026-12-21: the Bose mic
        # delivered digital silence for 2.5 h under a GREEN coverage line).
        return "UNKNOWN", f"coverage {doc.get('coverage')}{stopped}{heard}{code}"
    if cov_state == "GREEN" and low_level_capture_state(doc) == "LOW":
        # Bytes arrived and carried nonzero audio, but never above floor level: the source is
        # not hearing the room (the Bose HFP mic state, 2026-12-22), so this is UNKNOWN, not a
        # quiet GREEN room. A single segment above the floor clears it.
        return "UNKNOWN", f"coverage {doc.get('coverage')}{stopped}{heard}{code}"
    if cov_state == "GREEN":
        return "GREEN", f"coverage {doc.get('coverage')}{stopped}{heard}{code}"
    return "UNKNOWN", f"coverage_state {cov_state}{code}"


def suspended_reasons(doc: dict) -> list[str]:
    """Minutes of the rolling hour lost to a stop or to Mishe's speaking, split by cause.

    Status written before the split carries only ``suspended_s``; name it without a cause
    rather than blaming a household stop that may never have happened.
    """
    def sec(key: str) -> float | None:
        v = doc.get(key)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    stop, speak = sec("suspended_stop_s"), sec("suspended_speaking_s")
    parts = []
    if stop is not None or speak is not None:
        if (stop or 0) >= 60:
            parts.append(f"{round((stop or 0) / 60)} min of the hour suspended by a household stop")
        if (speak or 0) >= 60:
            parts.append(f"{round((speak or 0) / 60)} min of the hour paused while Mishe spoke")
    else:
        susp = sec("suspended_s")
        if susp is not None and susp >= 60:
            parts.append(f"{round(susp / 60)} min of the hour suspended")
    return parts


def silent_capture_state(doc: dict) -> str:
    """SILENT when the hour's captured time carried no room sound, ROOM when it did, UNKNOWN without evidence.

    A bridge can report capture_flowing while its microphone delivers digital silence, so
    captured bytes alone do not prove the listener hears the room. Missing fields (an older
    status) are UNKNOWN, never ROOM.
    """
    silent, room = doc.get("silent_s"), doc.get("room_s")
    if not isinstance(silent, (int, float)) or not isinstance(room, (int, float)):
        return "UNKNOWN"
    if room > 0:
        return "ROOM"
    return "SILENT" if silent >= SILENT_CAPTURE_S else "UNKNOWN"


def silent_clause(doc: dict) -> str:
    """Name a source that delivered only digital silence; a source with room sound adds nothing."""
    if silent_capture_state(doc) != "SILENT":
        return ""
    share = doc.get("silent_share")
    part = f" ({round(share * 100)}% of captured)" if isinstance(share, (int, float)) else ""
    return (f"; no room sound in {round(doc.get('silent_s') or 0)} s of captured audio{part}"
            " - the microphone source is silent, not the room")


def _low_level_verdict(doc: dict) -> tuple[str, dict | None]:
    """(LOW|CLEAR|UNKNOWN, evidence) for a source stuck at floor level.

    Per-source when the status carries the split: the Bose FIFO is judged at
    LOW_LEVEL_RMS_MAX 200 (its HFP mic reads 20-180 when it is not carrying the room), the
    camera at CAMERA_LOW_LEVEL_RMS_MAX 120 (its own quiet-night floor is ~150-220 at 80%
    gain, so 200 names a sleeping room a dead source). A status from an older release has
    only the combined fields and keeps the 200-only rule.
    """
    per_source = []
    fifo_room, fifo_level = doc.get("room_fifo_s"), doc.get("level_fifo_s")
    if isinstance(fifo_room, (int, float)) and isinstance(fifo_level, (int, float)):
        per_source.append({"source": "fifo", "room": fifo_room, "level": fifo_level,
                           "threshold": LOW_LEVEL_RMS_MAX})
    cam_room, cam_level = doc.get("room_camera_s"), doc.get("level_camera_s")
    if isinstance(cam_room, (int, float)) and isinstance(cam_level, (int, float)):
        per_source.append({"source": "camera", "room": cam_room, "level": cam_level,
                           "threshold": CAMERA_LOW_LEVEL_RMS_MAX})
    if per_source:
        for entry in per_source:
            room, level = entry["room"], entry["level"]
            share = level / room if room else 0.0
            if share >= LOW_LEVEL_SHARE and level >= LOW_LEVEL_CAPTURE_S:
                return "LOW", entry
        return "CLEAR", None
    level, room = doc.get("level_s"), doc.get("room_s")
    if not isinstance(level, (int, float)) or not isinstance(room, (int, float)):
        return "UNKNOWN", None
    share = level / room if room else 0.0
    if share >= LOW_LEVEL_SHARE and level >= LOW_LEVEL_CAPTURE_S:
        return "LOW", {"source": None, "room": room, "level": level,
                       "threshold": LOW_LEVEL_RMS_MAX}
    return "CLEAR", None


def low_level_capture_state(doc: dict) -> str:
    """LOW when most captured audio of a source stayed at its floor level, CLEAR when it mostly rose above.

    Not the same as SILENT: the source delivers nonzero audio, but almost never above its
    floor threshold, so no conversation can reach the gate. The Bose HFP mic reads RMS
    20-180 against a camera reading 400-800 in the same room (2026-12-22), and the bridge
    reports capture_flowing and a nonzero share throughout. The share, not a single loud
    segment, decides: in a low hour isolated spikes reach above the floor while the speech is
    still lost. Missing fields are UNKNOWN.
    """
    return _low_level_verdict(doc)[0]


def low_level_clause(doc: dict) -> str:
    """Name a source stuck at floor level; a source that reached above it adds nothing."""
    state, entry = _low_level_verdict(doc)
    if state != "LOW" or entry is None:
        return ""
    threshold = f"{entry['threshold']:g}"
    if entry["source"] == "camera":
        return (f"; {round(entry['level'])} s of camera capture stayed at or below RMS "
                f"{threshold} - the microphone source carries no room conversation")
    return (f"; {round(entry['level'])} s of captured audio stayed at or below RMS "
            f"{threshold} - the microphone source carries no room conversation")


def code_clause(doc: dict) -> str:
    """Name a stale code/pin mismatch beside coverage; current or unknown code adds nothing.

    Only the aged mismatch is a fault. ``moved`` is a pin that just moved and a restart that
    follows it, and a checkout run or a missing pin is not evidence about the pin at all.
    """
    if doc.get("code_state") != "stale":
        return ""
    running = str(doc.get("code_release") or "?")[:9]
    pinned = str(doc.get("pin_release") or "?")[:9]
    age = doc.get("started_s_ago")
    since = f" for {round(age / 60)} min" if isinstance(age, (int, float)) else ""
    return (f"; running code {running}{since} while the pin is {pinned}"
            " - this process keeps its started release")


def load_status(site: Path) -> dict | None:
    path = ah.out_dir(site) / STATUS_NAME
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {"t": 0, "state": "UNREADABLE"}


def status(args: argparse.Namespace) -> int:
    site = ah.site_home(args.site)
    doc = load_status(site)
    now = time.time()
    value, why = reading(doc, now)
    out = dict(doc or {}, reading=value, reason=why, age_s=round(now - float((doc or {}).get("t", 0)), 1))
    print(json.dumps(out, sort_keys=True, ensure_ascii=False))
    return 0


def heartbeat(args: argparse.Namespace) -> int:
    site = ah.site_home(args.site)
    value, why = reading(load_status(site), time.time())
    print(json.dumps({"reading": value, "reason": why}, sort_keys=True, ensure_ascii=False))
    return {"GREEN": EXIT_GREEN, "RED": EXIT_RED}.get(value, EXIT_UNKNOWN)


HINT_FRESH_S = 150.0  # fallback bound for hint_reading when the caller passes no max_age
HINT_MAX_AGE_S = 150.0  # the audio-hint-livingroom signal's own max_age in duties.json: a row inside it is still an observation
HINT_ANALYSED_WINDOW_S = 300.0  # wording boundary for a fresh drop: a segment analysed this recently reads "analysed a segment recently"; past it the green reason names "listener alive ... last analysed N ago". Drops arrive in bursts (24h retained log 2026-12-15: 204 bursts, median 21 s, p90 238 s); a fresh drop row is a live listener either way, so both are GREEN.
EXIT_HINT_UNKNOWN = 3  # the audio-hint-livingroom duty's declared UNKNOWN code


def last_listen_row(site: Path) -> dict | None:
    """Newest listener row (mode == listen) by its own ``t``, read from the file tail only.

    Two analysis workers append rows, so file order is completion order, not segment
    order: the last line can be an older segment that finished later. Taking the last
    line made a live listener read as stale (2026-12-10 06:36Z, 3600 s when the newest
    segment was 30 s old), so the newest ``t`` in the tail wins.
    """
    path = ah.out_dir(site) / "audio.jsonl"
    if not path.exists():
        return None
    with path.open("rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - 65536))
        lines = fh.read().decode("utf-8", "replace").splitlines()
    newest = None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a partial first line of the tail, or a torn write
        if not (isinstance(row, dict) and row.get("mode") == "listen"):
            continue
        t = row.get("t")
        if not isinstance(t, (int, float)):
            continue
        if newest is None or t > newest["t"]:
            newest = row
    return newest


ANALYSED_GAP_TAIL_BYTES = 4 * 1024 * 1024  # ~3400 segments at the measured intake: enough for days of quiet
ANALYSED_GAP_CAP_S = 24 * 3600  # past a day without analysis the exact age stops mattering; the cap is said


def last_analysed_age(site: Path, now: float) -> float | None:
    """Age of the newest analysed listener segment, or None when the tail holds none.

    A dropped-silence row says the newest segment was quiet, not that the listener
    stopped working. The two read the same in one line, so the gap since anything was
    analysed is the number that separates a single quiet segment from a long quiet
    stretch. Two analysis workers append in completion order, so the newest analysed
    segment is the greatest qualifying ``t`` in the tail, not the first qualifying row
    seen backwards (an older segment can finish later). None means the window holds
    no analysed row, so the age is a lower bound and the caller says so rather than
    printing the window's own length as the gap.
    """
    path = ah.out_dir(site) / "audio.jsonl"
    if not path.exists():
        return None
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        start = max(0, size - ANALYSED_GAP_TAIL_BYTES)
        fh.seek(start)
        lines = fh.read().decode("utf-8", "replace").splitlines()
    if start:
        lines = lines[1:]  # the first line may begin mid-record
    newest = None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not (isinstance(row, dict) and row.get("mode") == "listen"):
            continue
        if row.get("status") in (None, "UNKNOWN", "SUSPENDED", "SILENT_OR_DROPPED"):
            continue
        t = row.get("t")
        if isinstance(t, (int, float)) and (newest is None or t > newest):
            newest = t
    if newest is None:
        return None
    return min(max(0.0, now - newest), ANALYSED_GAP_CAP_S)


def hint_reading(row: dict | None, now: float,
                 suspended_until: float | None = None,
                 max_age: float = HINT_FRESH_S) -> tuple[str, str]:
    """(GREEN|UNKNOWN, reason). The hint duty observes through the listener, not a second capture.

    A fresh SILENT_OR_DROPPED row says the listener was alive and the energy gate dropped a
    quiet segment before transcription; that is a healthy microphone observing a quiet room,
    so it is GREEN with the drop stated in the reason. On 2026-12-11 03:57Z 65% of the last
    hour's segments were drops (median RMS 258 against the 300 gate); on 2026-12-06/11 the
    duty flapped UNKNOWN whenever the newest segment happened to be quiet. A fresh drop does
    not prove the transcriber works; audio-listener-coverage reports yield, and a transcriber
    failure writes UNKNOWN rows, which stay UNKNOWN here. hint() adds the age of the newest
    analysed segment beside the green reason so one quiet segment does not read the same as
    a quiet hour.

    ``suspended_until`` (from audio-suspend.json) names an active household stop. While it
    holds, no capture runs, so a row's age is the suspension's doing, not a silent listener:
    the reason must say so instead of "last listener row N s old", which reads as a stall
    (2026-12-10 09:00Z: 456 s old while suspended until 09:49Z).

    ``max_age`` is the freshness bound: the caller passes the signal's own max_age
    (``hint`` passes HINT_MAX_AGE_S) so the line's "s old" verdict and the signal's expiry
    cannot disagree. That registered bound is 150 s in ``duties.json`` for
    ``audio-hint-livingroom`` (every 105 s); a wider bound here would let the
    drop reason outlive the signal's expiry.
    """
    if row is None:
        return "UNKNOWN", "no listener row"
    status = row.get("status")
    age = now - float(row.get("t", 0))
    if suspended_until is not None and suspended_until > now:
        return "UNKNOWN", ("listener suspended by a household stop until %s: no capture"
                           % time.strftime("%H:%MZ", time.gmtime(suspended_until)))
    if age > max_age:
        return "UNKNOWN", f"last listener row {round(age)} s old"
    if status == "SILENT_OR_DROPPED":
        # Quote the row's own gate verdict (RMS against the threshold) so a person can tell a
        # quiet room from a deaf microphone; older rows without `gate` keep the plain wording.
        gate = row.get("gate")
        detail = gate.split(":", 1)[1].strip() if isinstance(gate, str) and ":" in gate else ""
        what = detail or "silence"
        return "GREEN", ("listener alive, newest segment dropped as "
                         f"{what}: no analysed audio")
    if status in (None, "UNKNOWN", "SUSPENDED"):
        return "UNKNOWN", f"listener row status {status}"
    return "GREEN", f"listener analysed a segment: {status}"


def hint(args: argparse.Namespace) -> int:
    site = ah.site_home(args.site)
    now = time.time()
    row = last_listen_row(site)
    suspended_until = ah.is_suspended(site, now)
    value, why = hint_reading(row, now, suspended_until, HINT_MAX_AGE_S)
    if value == "GREEN" and (row or {}).get("status") == "SILENT_OR_DROPPED" \
            and suspended_until is None:
        # The drop reason names the newest segment's level but not how long the listener
        # has analysed nothing: one quiet segment and a quiet hour read the same. Name the
        # gap in both cases: within HINT_ANALYSED_WINDOW_S say "analysed a segment
        # recently", past it say the listener is alive and how old the last analysed
        # segment is. Either way the mic is alive and the room is quiet, so the verdict
        # stays GREEN; an active household stop or a stale/UNKNOWN row is UNKNOWN above and
        # never enters this branch.
        gate = (row or {}).get("gate")
        detail = gate.split(":", 1)[1].strip() if isinstance(gate, str) and ":" in gate else "silence"
        gap = last_analysed_age(site, now)
        if gap is None:
            gap_text = ("no analysed segment in the last %d MB of the log"
                        % (ANALYSED_GAP_TAIL_BYTES // (1024 * 1024)))
        elif gap < 120:
            gap_text = "last analysed %d s ago" % round(gap)
        elif gap >= ANALYSED_GAP_CAP_S:
            gap_text = "last analysed over %d h ago" % (ANALYSED_GAP_CAP_S // 3600)
        elif gap < 7200:
            gap_text = "last analysed %d min ago" % (gap // 60)
        else:
            gap_text = "last analysed %d h ago" % (gap // 3600)
        if gap is not None and gap <= HINT_ANALYSED_WINDOW_S:
            why = f"listener analysed a segment recently ({gap_text}); newest segment dropped as {detail}"
        else:
            why = f"listener alive, newest segment dropped as {detail}; {gap_text}"
    out = {"reading": value, "reason": why, "status": (row or {}).get("status")}
    print(json.dumps(out, sort_keys=True, ensure_ascii=False))
    return EXIT_GREEN if value == "GREEN" else EXIT_HINT_UNKNOWN


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    li = sub.add_parser("listen")
    li.add_argument("--device", default="plughw:CARD=Camera,DEV=0")
    li.add_argument("--capture-fifo", default=None,
                    help="gbt Bose capture FIFO (primary when the bridge status is fresh; camera is the fallback)")
    li.add_argument("--room", default="livingroom")
    li.add_argument("--site")
    st = sub.add_parser("status")
    st.add_argument("--site")
    hb = sub.add_parser("heartbeat")
    hb.add_argument("--site")
    hn = sub.add_parser("hint")
    hn.add_argument("--site")
    args = ap.parse_args(argv)
    ARGV[:] = list(sys.argv[1:] if argv is None else argv)
    if args.cmd == "listen":
        return listen(args)
    if args.cmd == "heartbeat":
        return heartbeat(args)
    if args.cmd == "hint":
        return hint(args)
    return status(args)


if __name__ == "__main__":
    sys.exit(main())

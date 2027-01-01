"""Record one short audio window, keep only derived numbers and a hint, delete the audio.

Only these leave the window: a time, a loudness level (RMS, 0-32767) as an
activity proxy, the gate verdict, and - only when the transcript contains the
hint word "mishe" - the text from "mishe" onward. Ordinary conversation is
transcribed in memory and dropped. No audio, no voice, no speaker identity is
written anywhere.

Pipeline (the gates are not bypassed):
  arecord -> RMS -> mesh-whisper-filter --wav (silence gate)
          -> mesh-whisper-run -l ru, then -l en, --prompt VOCAB (niced, serialized; never auto)
          -> mesh-whisper-filter --text (hallucination gate)
          -> keep the segment from the first EXACT hint word onward (ru pass first)
  The WAV file is removed in a finally block whatever happens.

The vocabulary (prompt, hint words, stop words, stop phrases) is a site file,
SITE_HOME/spatial/work/household/hint_vocabulary.json, not code. A missing or
partial file gives UNKNOWN rows. Hint words match exactly. Stop phrases match
exactly; a bare stop word may be one letter off, only as the first word after
the hint word.

A stop (e.g. "mishe stop listening") writes a one-hour suspension file; while
it is present, `window` records nothing and writes a SUSPENDED row.

Usage:
  python tools/audio_hint.py window [--seconds 8] [--device plughw:0,0]
                                    [--room livingroom] [--site SITE_HOME]
  python tools/audio_hint.py suspend [--hours 1] [--site SITE_HOME]
  python tools/audio_hint.py status [--site SITE_HOME]

Each run appends one JSON object per line to
SITE_HOME/spatial/work/household/audio.jsonl and prints it to stdout.
"""
from __future__ import annotations

import argparse
import array
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

RATE = 16000
# base multilingual: the model the Russian calibration round trip was measured with.
MODEL = Path.home() / ".mesh" / "whispercpp" / "models" / "ggml-base.bin"
WHISPER = "mesh-whisper-run"
FILTER = "mesh-whisper-filter"
TOKEN_RE = re.compile(r"\w+", re.UNICODE)
VOCAB_NAME = "hint_vocabulary.json"
PROMPT_NAME = "whisper-vocab.txt"
VOCAB_KEYS = ("prompt", "hint_words", "stop_words", "stop_phrases")


def load_vocabulary(site: Path) -> dict:
    """Vocabulary lives in the site home, not in code. Missing or malformed -> ValueError (UNKNOWN)."""
    p = out_dir(site) / VOCAB_NAME
    data = json.loads(p.read_text())
    missing = [k for k in VOCAB_KEYS if k not in data]
    if missing:
        raise ValueError(f"{VOCAB_NAME} missing keys: {missing}")
    if not isinstance(data["prompt"], str) or not data["prompt"].strip():
        raise ValueError(f"{VOCAB_NAME} prompt is empty")
    # Operator-maintained recognizer prompt (one line) overrides the JSON prompt when present.
    prompt = data["prompt"]
    prompt_file = out_dir(site) / PROMPT_NAME
    if prompt_file.exists():
        line = prompt_file.read_text(encoding="utf-8").strip().splitlines()
        if not line or not line[0].strip():
            raise ValueError(f"{PROMPT_NAME} is empty")
        prompt = line[0].strip()
    return {
        "prompt": prompt,
        "hint_words": {tok(w) for w in data["hint_words"]},
        "stop_words": [tok(w) for w in data["stop_words"]],
        "stop_phrases": [tuple(tokens(p)) for p in data["stop_phrases"]],
    }


def tokens(text: str) -> list[str]:
    return [m.group(0).casefold() for m in TOKEN_RE.finditer(text)]


def tok(text: str) -> str:
    t = tokens(text)
    if len(t) != 1:
        raise ValueError(f"vocabulary entry must be one word: {text!r}")
    return t[0]


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def find_hint(text: str, vocab: dict):
    """Exact hint-word match (no fuzz). Returns (token index, char offset) or None."""
    matches = list(TOKEN_RE.finditer(text))
    for i, m in enumerate(matches):
        if m.group(0).casefold() in vocab["hint_words"]:
            return i, m.start(), [x.group(0).casefold() for x in matches]
    return None


def is_stop(after: list[str], vocab: dict) -> bool:
    """Stop phrases match exactly; a bare stop word may be one letter off, only as the first word after the hint."""
    for phrase in vocab["stop_phrases"]:
        if tuple(after[: len(phrase)]) == phrase:
            return True
    if after:
        return any(edit_distance(after[0], w) <= 1 for w in vocab["stop_words"])
    return False


_CLAUSE_SPLIT = re.compile(r"[,.!?;:]+")
CALL_MAX_WORDS = 8


def is_short_call(hint: str) -> bool:
    """`hint` starts with the wake word. The call is what follows it: one clause, few words.
    'Миша, добрый день' and 'Миша, включи свет' qualify; 'Миша, добрый день, мы смотрим
    футбол' is talk about the room and does not. When unsure, no call."""
    parts = hint.strip().split(None, 1)
    rest = parts[1] if len(parts) > 1 else ""
    clauses = [c for c in _CLAUSE_SPLIT.split(rest) if c.strip()]
    return len(clauses) <= 1 and len(rest.split()) <= CALL_MAX_WORDS


def site_home(explicit: str | None) -> Path:
    raw = explicit or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not raw:
        raise SystemExit("no site home: pass --site or set MISHE_SEED_HOME")
    return Path(raw)


def out_dir(site: Path) -> Path:
    d = site / "spatial" / "work" / "household"
    d.mkdir(parents=True, exist_ok=True)
    return d


def suspend_path(site: Path) -> Path:
    return out_dir(site) / "audio-suspend.json"


def is_suspended(site: Path, now: float) -> float | None:
    p = suspend_path(site)
    if not p.exists():
        return None
    try:
        until = float(json.loads(p.read_text())["until"])
    except (ValueError, KeyError, TypeError):
        # Unreadable suspension: fail closed, do not record.
        return float("inf")
    return until if until > now else None


def speaking_until(site: Path, now: float) -> float | None:
    """The household responder's speaking.lock holds the until-time of its line and follow-up."""
    p = out_dir(site) / "speaking.lock"
    if not p.exists():
        return None
    try:
        until = float(p.read_text().strip())
    except ValueError:
        return float("inf")  # unreadable lock: fail closed, do not record
    return until if until > now else None


def write_suspend(site: Path, hours: float, reason: str) -> float:
    until = time.time() + hours * 3600
    suspend_path(site).write_text(json.dumps({"until": until, "reason": reason}) + "\n")
    return until


def rms_of_wav(path: Path) -> tuple[float, int]:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("expected 16-bit PCM")
        frames = w.readframes(w.getnframes())
    samples = array.array("h")
    samples.frombytes(frames)
    if not samples:
        return 0.0, 0
    total = sum(s * s for s in samples)
    return round((total / len(samples)) ** 0.5, 1), len(samples)


def derived_wav_stats(path: Path) -> tuple[float, float]:
    """(zero-crossings per second, crest factor) for one segment; numbers only, no audio kept.

    RMS alone cannot separate speech the transcriber missed from a loud hum or TV:
    speech crosses zero far more often than a tone and has a higher crest. These two
    derived numbers let retained rows be compared without ever keeping the WAV.
    """
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("expected 16-bit PCM")
        frames = w.readframes(w.getnframes())
        rate = w.getframerate()
    samples = array.array("h")
    samples.frombytes(frames)
    if len(samples) < 2:
        return 0.0, 0.0
    total = sum(s * s for s in samples)
    rms = (total / len(samples)) ** 0.5
    peak = max(max(samples), -min(samples))
    crossings = sum(1 for a, b in zip(samples, samples[1:]) if (a < 0) != (b < 0))
    return round(crossings * rate / len(samples), 1), round(peak / rms, 2) if rms else 0.0


def record(path: Path, seconds: int, device: str) -> None:
    subprocess.run(
        ["arecord", "-q", "-D", device, "-f", "S16_LE", "-r", str(RATE), "-c", "1",
         "-d", str(seconds), str(path)],
        check=True, timeout=seconds + 20, capture_output=True)


def gate_wav(path: Path) -> str:
    """The wav energy gate, in process (no Python subprocess spawn per segment).

    Same verdict strings and defaults as ``mesh-whisper-filter --wav`` (MWF_ENERGY 300,
    3200 samples). Under host load, spawning a Python filter process for every 7 s
    segment cost seconds per segment and fed the listener's backlog (2026-12-21).
    """
    threshold = int(os.environ.get("MWF_ENERGY", "300"))
    try:
        rms, samples = rms_of_wav(Path(path))
    except (OSError, ValueError, wave.Error) as exc:
        return f"DROP energy: wav-read-error: {exc}"
    if samples < 3200:
        return f"DROP energy: too-short ({samples} samples < 3200)"
    if rms < threshold:
        return f"DROP energy: silence (RMS {int(rms)} < threshold {threshold})"
    return "PASS"


SELFTEST_WINDOW = "selftest.window.json"
SELFTEST_CAPTURE = "selftest-captured.jsonl"


def selftest_window(site: Path, t: float) -> dict | None:
    """The active calibration window covering 8 s segment ending at ``t``, or None.

    The self-test writes this marker while it speaks a known phrase so the listener can
    divert that transcript to a calibration file instead of the household stream. A
    missing or malformed marker is no window (never guesses).
    """
    try:
        doc = json.loads((out_dir(site) / SELFTEST_WINDOW).read_text(encoding="utf-8"))
        since, until = float(doc["since"]), float(doc["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not (isinstance(doc.get("id"), str) and doc["id"] and until > since):
        return None
    return doc if t >= since and t - 8.0 <= until else None


def record_selftest_capture(site: Path, row: dict) -> None:
    """Append one diverted self-test transcript row (known synthetic phrase, not household talk)."""
    p = out_dir(site) / SELFTEST_CAPTURE
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


LANGS = ("ru", "en")  # pinned, never "auto": base on real English collapsed to Chinese (98.9% error)


WHISPER_TIMEOUT_S = 120

# whisper.cpp defaults to `-t 4` here, but the tiny spot model is mostly serial:
# on sample-jfk.wav (5 reps) 4 threads cost 2.41 CPU-s and 1 thread 1.65 CPU-s
# for the same text (wall 1.22 vs 1.70 s). On a 4-core host shared with the
# plants slice, the extra CPU delays every pass, so one thread is the default.
WHISPER_THREADS = "1"


def transcribe(path: Path, prompt: str, lang: str, model: Path = MODEL) -> str:
    if lang not in LANGS:
        raise ValueError(f"language must be one of {LANGS}, got {lang!r}")
    # No second nice here: the listener unit already sets Nice=10, and a
    # stacked nice 10 made whisper run at effective nice 19 (starved under load).
    #
    # The call runs in its own session so that a timeout can kill the whole
    # group. subprocess.run(timeout=) kills only the direct child, and that
    # child is mesh-whisper-run waiting on its flock: the flock survived the
    # cap, then ran whisper for nobody once the lock freed (orphan waiters).
    proc = subprocess.Popen(
        [WHISPER, "-m", str(model), "-f", str(path), "-l", lang,
         "--prompt", prompt, "-np", "-nt", "-t", WHISPER_THREADS],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
        start_new_session=True)
    try:
        out, err = proc.communicate(timeout=WHISPER_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    if proc.returncode != 0:
        raise RuntimeError(f"whisper rc={proc.returncode}: {err.strip()[:200]}")
    return " ".join(out.split())


def text_gate(text: str) -> str:
    p = subprocess.run([FILTER, "--text", text], capture_output=True, text=True, errors="replace", timeout=30)
    return p.stdout.strip() or f"rc={p.returncode}"


def window(args: argparse.Namespace) -> dict:
    site = site_home(args.site)
    now = time.time()
    row: dict = {"t": round(now, 1), "room": args.room, "source": args.device}
    until = is_suspended(site, now)
    if until is not None:
        row["status"] = "SUSPENDED"
        row["suspended_until"] = None if until == float("inf") else round(until, 1)
        return row
    # Do not record while Mishe's own line is in flight or its follow-up window is open.
    speaking = speaking_until(site, now)
    if speaking is not None:
        row["status"] = "SPEAKING"
        row["speaking_until"] = round(speaking, 1)
        return row

    try:
        vocab = load_vocabulary(site)
    except (OSError, ValueError) as exc:
        row["status"] = "UNKNOWN"
        row["reason"] = f"vocabulary: {type(exc).__name__}: {str(exc)[:200]}"
        return row

    tmp = Path(tempfile.mkdtemp(prefix="audio-hint-"))
    wav = tmp / "window.wav"
    try:
        record(wav, args.seconds, args.device)
        rms, nsamples = rms_of_wav(wav)
        row["seconds"] = args.seconds
        row["rms"] = rms
        row["samples"] = nsamples
        gate = gate_wav(wav)
        row["gate"] = gate
        if not gate.startswith("PASS"):
            row["status"] = "SILENT_OR_DROPPED"
            return row
        # Each language is pinned and run on the same window; the first pass that carries the
        # hint word (ru before en) is kept. Transcripts without the hint are dropped unseen.
        hit = None
        heard = False
        for lang in LANGS:
            text = transcribe(wav, vocab["prompt"], lang)
            if not text or not text_gate(text).startswith("PASS"):
                continue
            heard = True
            found = find_hint(text, vocab)
            # Collision guard: a call opens the utterance. A wake word inside ordinary talk
            # ("... и Миша сказал") is not a call, and its text is not kept.
            if found is not None and found[0] == 0:
                hit = (lang, text, found)
                break
        if hit is None:
            row["status"] = "NO_HINT" if heard else "NO_SPEECH"
            return row
        lang, text, (idx, offset, toks) = hit
        hint = text[offset:].strip()
        if is_stop(toks[idx + 1:], vocab):
            row["status"] = "HINT"
            row["lang"] = lang
            row["hint"] = hint
            row["text"] = hint
            row["suspended_until"] = round(write_suspend(site, 1.0, "mishe stop"), 1)
            row["action"] = "suspended audio 1 h"
            return row
        if not is_short_call(hint):
            # Retention: a greeting followed by talk is not a call. Its text is not kept.
            row["status"] = "NO_HINT"
            row["reason"] = "wake word not followed by one short clause: text not kept"
            return row
        row["status"] = "HINT"
        row["lang"] = lang
        row["hint"] = hint
        row["text"] = hint
        return row
    except (subprocess.SubprocessError, OSError, RuntimeError, ValueError, wave.Error) as exc:
        row["status"] = "UNKNOWN"
        row["reason"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return row
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


AUDIO_KEEP_BYTES = 32 << 20
"""Retention for audio.jsonl: the newest 32 MiB, trimmed once the file reaches twice that.

Nothing else prunes the log (one row per listen loop since 2026-11-07: 344k rows / 84 MB
on 2026-12-13), while readers load it whole. 32 MiB is weeks of rows and far past every
reader's need: the call watcher only acts on calls younger than 120 s, the activity report
keeps hourly medians. Trimming at double the bound keeps the rewrite rare (one copy per
32 MiB written) and the file bounded."""

AUDIO_ROW_MAX_BYTES = 4096
"""Longest one row may be. Rows are a few hundred bytes (measured max 884 on 2026-12-21);
a longer line is not a row but a torn or corrupted write."""


def emit(site: Path, row: dict) -> None:
    line = json.dumps(row, sort_keys=True)
    path = out_dir(site) / "audio.jsonl"
    with path.open("a") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    trim(path)
    print(line)


def trim(path: Path, keep: int | None = None) -> None:
    """Keep the newest ``keep`` bytes of ``path`` (whole lines from the first kept line).

    A reader may be mid-file: the file is replaced atomically, so a reader holding the old
    inode finishes on the old content and the next open sees the trimmed file.

    A line with no ``\\n`` inside the kept range, or one longer than a row, is a torn or
    corrupted write (2026-12-21: a NUL-filled line with one real record inside, which every
    reader then skipped). Such a line is dropped rather than kept, so the damage does not
    outlive the trim."""
    keep = AUDIO_KEEP_BYTES if keep is None else keep
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size < 2 * keep:
        return
    with path.open("rb") as fh:
        fh.seek(size - keep)
        data = fh.read()
    first_end = data.find(b"\n")
    if first_end >= 0:
        data = data[first_end + 1:]
    kept = []
    for raw in data.split(b"\n")[:-1]:  # the last part is a line still being written
        if not raw.strip() or len(raw) > AUDIO_ROW_MAX_BYTES:
            continue
        try:
            if not isinstance(json.loads(raw), dict):
                continue
        except ValueError:
            continue
        kept.append(raw)
    data = b"".join(line + b"\n" for line in kept)
    tmp = path.with_name(path.name + ".trim")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def watcher_script(site: Path) -> Path:
    """The call watcher to chain: the pinned runtime/current copy when it exists, else the
    sibling next to this file. A resident listener keeps running from the release it started
    in, and that release can be pruned while it lives (call-watcher.log, Dec 2026: chained
    passes died opening a pruned release's household_call_watcher.py); the current pin always
    resolves. The same file name is used either way."""
    pinned = site / "runtime" / "current" / "tools" / "household_call_watcher.py"
    if pinned.is_file():
        return pinned
    return Path(__file__).resolve().parent / "household_call_watcher.py"


def chain_call_watcher(site: Path) -> None:
    """After each window, start one call-watcher pass (household_call_watcher.py once) so a
    call is answered within one window. The pass is detached: the window never waits on a
    spoken line (speak can take minutes), and nothing it does can raise into the listener.
    Its output goes to call-watcher.log; the watcher's own lock stops overlapping passes."""
    try:
        log = out_dir(site) / "call-watcher.log"
        with log.open("ab") as fh:
            subprocess.Popen(
                [sys.executable, str(watcher_script(site)),
                 "once", "--site", str(site)],
                stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True, close_fds=True)
    except (OSError, ValueError) as exc:
        print(f"call-watcher not started: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)


CONFIRM_PENDING_S = 180.0  # household_intent.PENDING_TTL_S: how long a spoken confirmation waits


def chain_if_confirm_pending(site: Path, now: float | None = None) -> bool:
    """Chain one watcher pass while a spoken long_lived confirmation is fresh.

    The room's answer "да"/"нет" usually carries no wake name, so its row is NO_HINT and the
    listener's HINT-row chain never runs; without this the watcher would not see the answer
    before the confirmation expires. Freshness is the pending file's mtime — no JSON parsing
    here; the watcher itself validates and clears the file.
    """
    path = out_dir(site) / "pending-confirm.json"
    try:
        age = (time.time() if now is None else now) - path.stat().st_mtime
    except OSError:
        return False
    if not (0.0 <= age <= CONFIRM_PENDING_S):
        return False
    chain_call_watcher(site)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("window")
    w.add_argument("--seconds", type=int, default=8)
    w.add_argument("--device", default="plughw:0,0")
    w.add_argument("--room", default="livingroom")
    w.add_argument("--site")
    s = sub.add_parser("suspend")
    s.add_argument("--hours", type=float, default=1.0)
    s.add_argument("--site")
    st = sub.add_parser("status")
    st.add_argument("--site")
    args = ap.parse_args(argv)
    site = site_home(args.site)
    if args.cmd == "window":
        if not 6 <= args.seconds <= 10:
            print("seconds must be 6-10", file=sys.stderr)
            return 2
        row = window(args)
        emit(site, row)
        chain_call_watcher(site)
        # Duty contract: 0 = observed (any non-failed status), 3 = cannot tell (UNKNOWN ages the signal).
        return 3 if row.get("status") == "UNKNOWN" else 0
    elif args.cmd == "suspend":
        until = write_suspend(site, args.hours, "manual")
        print(json.dumps({"suspended_until": round(until, 1)}))
    else:
        print(json.dumps({"suspended_until": is_suspended(site, time.time())}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

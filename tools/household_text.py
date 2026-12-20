#!/usr/bin/env python3
"""Household text adapter: the only household file that parses labels, times, JSON, argv and the wake name.

Approved boundary (listed in parsing-policy.json). Consumers such as household_responder.py,
household_call_watcher.py and household_validate.py call these functions and never parse text
themselves. Malformed input returns None, or raises the same exception the stdlib would, so
callers keep their UNKNOWN handling.

Input : labels.tsv rows (UTC stamp, tab, key=value fields), stated blind spans (HH:MMZ),
        ISO timestamps, JSON lines, transcript text from the audio listener, goluboytooth's
        link-status word, and CLI argv.
Output: typed values. Nothing here decides a state; it only reads one.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import re
import time

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
OCCUPIED_RE = re.compile(r"\b(?:ilya|rozalia)=living[_ ]room")
EMPTY_RE = re.compile(r"living_room=empty")
AWAY_RE = re.compile(r"\bilya=(?:outdoors|bedroom|balcony)")
ROZ_BED_RE = re.compile(r"\brozalia=bedroom")

#: The wake name, matching hint_vocabulary.json's hint_words; Latin forms also match one edit away.
HINT_WORDS = ("mishe", "миша", "мише", "мишка", "мишей", "мишу", "миш", "misha", "meshie", "mishi")
_LATIN_HINTS = tuple(w for w in HINT_WORDS if w.isascii())
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)


# --- plain text ----------------------------------------------------------------------------------

def tidy(text: str) -> str:
    """Strip surrounding whitespace."""
    return text.strip()


def decode_utf8(data: bytes) -> str:
    """Decode streamed bytes tolerantly (replacement characters, never a crash)."""
    return data.decode("utf-8", "replace")


def has_content(text: str) -> bool:
    """True when text contains anything besides surrounding whitespace."""
    return bool(tidy(text))


def clip_text(text: str, limit: int) -> str:
    """Shorten text to at most about limit characters, preferably at a word break."""
    text = tidy(text)
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = max(text.rfind(' ', 0, limit + 1), text.rfind(',', 0, limit + 1),
              text.rfind(';', 0, limit + 1))
    base = text[:cut].rstrip() if cut > 0 else text[:limit].rstrip()
    return (base + '…') if base else ""


def nonblank_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip()]


def epoch_text(text: str) -> float | None:
    """A plain epoch number from a file or command output, or None."""
    try:
        return float(text.strip())
    except ValueError:
        return None


def doc_summary(doc: str) -> str:
    """Second line of a module docstring, used as the argparse description."""
    return doc.split("\n")[1]


def parse_argv(parser, argv):
    return parser.parse_args(argv)


# --- JSON ----------------------------------------------------------------------------------------

def parse_json(text: str):
    return json.loads(text)


def record_time(line: str) -> float:
    """The 't' field of one JSON line. Raises ValueError or KeyError when absent."""
    return float(json.loads(line)["t"])


# --- times ---------------------------------------------------------------------------------------

def label_epoch(stamp: str) -> float | None:
    """Epoch of a label stamp; only the first 19 characters (YYYY-MM-DDTHH:MM:SS) are read."""
    try:
        return float(calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


def stamp_utc(epoch: float) -> str:
    """Epoch seconds -> 'HH:MM:SS' UTC."""
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%H:%M:%S")


GBL_CONNECTED = "connected"
GBL_DISCONNECTED = "disconnected"


def link_state(text: str) -> str:
    """goluboytooth's link-status body -> 'connected', 'disconnected' or 'unknown'.

    The bridge's loop writes one state word. Anything else is 'unknown': an empty or malformed
    file says nothing about the link, and the speaker routing treats that as its fallback.
    """
    word = text.strip().lower()
    return word if word in (GBL_CONNECTED, GBL_DISCONNECTED) else "unknown"


def blind_span_end(to_utc: str, label_at: float) -> float | None:
    """End of a stated blind span 'HH:MMZ' on the label's own UTC day."""
    day = time.strftime("%Y-%m-%d", time.gmtime(label_at))
    return label_epoch(f"{day}T{to_utc.rstrip('Z')}:00Z")


# --- the wake name -------------------------------------------------------------------------------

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
    """Exact wake word, or a Latin transcriber variant one edit away ('meshe', 'mishy').
    Latin only and five letters or more, so Cyrillic Маша never matches Миша."""
    if word in HINT_WORDS:
        return True
    if not re.fullmatch(r"[a-z]{5,}", word):
        return False
    return any(_within_one_edit(word, h) for h in _LATIN_HINTS)


def names_mishe(text: str) -> bool:
    """Whether a transcript row calls Mishe: a wake word appears in it.

    Cyrillic wake words of four letters or more match inside the text: the transcriber fuses
    the call into the previous word ("даамиша"), and a fused call is still a call. The short
    "миш" stays word-exact, and Latin hints stay word-level (exact or one edit away), so
    "Мишин" and English "misery" (which contains "mishe") never wake the mind.
    """
    lowered = text.lower()
    if any(word in lowered for word in HINT_WORDS if not word.isascii() and len(word) >= 4):
        return True
    for word in _WORD_RE.findall(lowered):
        if is_hint_word(word):
            return True
    return False


# --- streaming speech chunks and model output ----------------------------------------------------

def split_sentences(text: str, *, max_chars: int = 180) -> tuple[list[str], str]:
    """Split complete sentences from a streaming buffer, returning (sentences, remainder).

    A sentence ends at . ! ? … or a newline followed by whitespace or the end of the
    buffer; a long sentence without punctuation is cut at the last space, comma or
    semicolon within max_chars so a single chunk never blocks synthesis for too long.
    """
    out: list[str] = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in '.!?…\n':
            j = i + 1
            while j < n and text[j] in '»"\')]':
                j += 1
            if j >= n or text[j].isspace():
                chunk = text[start:j].strip()
                if chunk:
                    out.append(chunk)
                start = j
                i = j
                continue
        if i - start + 1 >= max_chars:
            end = i + 1
            cut = max(text.rfind(' ', start, end), text.rfind(',', start, end),
                      text.rfind(';', start, end))
            cut = end if cut <= start else cut + 1
            chunk = text[start:cut].strip()
            if chunk:
                out.append(chunk)
            start = cut
            i = cut
            continue
        i += 1
    return out, text[start:].lstrip()


def omp_stream_event(line: str) -> tuple[str, str] | None:
    """Decode one OMP JSON-lines event into ('text', delta) or ('reset', '') or ('error', reason).

    Returns None for any event that is not assistant text, a provider retry or an
    assistant error. Never treats model text as control.
    """
    try:
        event = json.loads(line)
    except (TypeError, ValueError):
        return None
    if not isinstance(event, dict):
        return None
    kind = event.get('type')
    if kind == 'auto_retry_start':
        return ('reset', '')
    if kind != 'message_update':
        return None
    inner = event.get('assistantMessageEvent')
    if not isinstance(inner, dict):
        return None
    if inner.get('type') == 'text_delta' and isinstance(inner.get('delta'), str):
        return ('text', inner['delta'])
    if inner.get('type') == 'error':
        return ('error', str(inner.get('reason') or 'model error'))
    return None


class ProxyReplyParser:
    """Incremental parser for the room voice protocol SAY:/JOB:.

    ``feed(delta)`` returns (speech_text, jobs). ``SAY:`` streams the rest of its
    line to speech, ``JOB:`` buffers the task to the end of its line, and plain
    text (for a model that ignores the prefixes) streams to speech unchanged.
    """

    def __init__(self):
        self._state = 'start'
        self._head = ''
        self._job = ''
        self._after_prefix = False

    def feed(self, delta: str) -> tuple[str, list[str]]:
        speech: list[str] = []
        jobs: list[str] = []
        for ch in delta or '':
            self._char(ch, speech, jobs)
        return ''.join(speech), jobs

    def _char(self, ch: str, speech: list[str], jobs: list[str]) -> None:
        if self._state == 'start':
            if not self._head and ch.isspace():
                return
            if ch == '\n' and not self._head:
                return
            self._head += ch
            upper = self._head.upper()
            if 'SAY:'.startswith(upper):
                if upper == 'SAY:':
                    self._state = 'say'
                    self._head = ''
                    self._after_prefix = True
                return
            if 'JOB:'.startswith(upper):
                if upper == 'JOB:':
                    self._state = 'job'
                    self._head = ''
                    self._job = ''
                    self._after_prefix = True
                return
            self._state = 'plain'
            speech.append(self._head)
            self._head = ''
            return
        if self._state == 'say':
            if self._after_prefix and ch.isspace() and ch != '\n':
                return
            self._after_prefix = False
            if ch == '\n':
                self._state = 'start'
                speech.append(' ')
            else:
                speech.append(ch)
            return
        if self._state == 'plain':
            if ch == '\n':
                self._state = 'start'
                speech.append(' ')
            else:
                speech.append(ch)
            return
        if self._state == 'job':
            if self._after_prefix and ch.isspace() and ch != '\n':
                return
            self._after_prefix = False
            if ch == '\n':
                task = self._job.strip()
                if task:
                    jobs.append(task)
                self._job = ''
                self._state = 'start'
            else:
                self._job += ch

    def finish(self) -> tuple[str, list[str]]:
        speech: list[str] = []
        jobs: list[str] = []
        if self._state == 'start' and self._head:
            speech.append(self._head)
        elif self._state == 'job':
            task = self._job.strip()
            if task:
                jobs.append(task)
        self._state = 'start'
        self._head = ''
        self._job = ''
        return ''.join(speech), jobs


class WorkerReplyParser:
    """Incremental parser for a background worker's NARRATE:/FINAL: protocol."""

    def __init__(self):
        self._buf = ''
        self._final: list[str] = []
        self._plain: list[str] = []
        self._in_final = False

    def feed(self, delta: str) -> list[str]:
        narrations: list[str] = []
        self._buf += delta or ''
        while '\n' in self._buf:
            line, self._buf = self._buf.split('\n', 1)
            self._line(line, narrations)
        return narrations

    def _line(self, line: str, narrations: list[str]) -> None:
        text = line.strip()
        if not text:
            return
        upper = text.upper()
        if upper.startswith('NARRATE:'):
            message = text[len('NARRATE:'):].strip()
            if message:
                narrations.append(message)
            return
        if upper.startswith('FINAL:'):
            self._in_final = True
            part = text[len('FINAL:'):].strip()
            if part:
                self._final.append(part)
            return
        if self._in_final:
            self._final.append(text)
        else:
            self._plain.append(text)

    def finish(self) -> tuple[list[str], str]:
        narrations: list[str] = []
        if self._buf:
            self._line(self._buf, narrations)
            self._buf = ''
        result = ' '.join(self._final).strip() or ' '.join(self._plain).strip()
        return narrations, result


# --- labels.tsv ----------------------------------------------------------------------------------

def parse_label(line: str) -> tuple[str, str] | None:
    parts = line.rstrip("\n").split("\t")
    if len(parts) < 2 or not parts[0].endswith("Z"):
        return None
    return parts[0], " ".join(parts[1:])


def parse_labels(text: str) -> list[tuple[str, str]]:
    return [p for p in (parse_label(x) for x in text.splitlines()) if p]


def label_truth(text: str) -> bool | None:
    """True occupied, False empty of humans, None when the explicit rules do not decide."""
    occupied = bool(OCCUPIED_RE.search(text))
    empty = bool(EMPTY_RE.search(text)) or (bool(AWAY_RE.search(text)) and bool(ROZ_BED_RE.search(text)))
    if occupied and not empty:
        return True
    if empty and not occupied:
        return False
    return None

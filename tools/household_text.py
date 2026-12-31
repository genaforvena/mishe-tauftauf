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
#: The room's own forms of the name, matched word-exact only. The transcriber hears a call
#: as "мускис"/"муски" ("эй мускис мускис", 2026-12-23 04:27Z, and 19:33Z right after
#: "миша сделайте потише"), and the household addresses Mishe as "Муся" in dialogue. They
#: stay out of HINT_WORDS because that list matches Cyrillic hints inside a word: "муски"
#: would fire on "мускулы" (muscles) and "муся" on "осуществляющемуся" (14-day corpus).
CALL_VARIANTS = ("мускис", "муски", "муся")
_LATIN_HINTS = tuple(w for w in HINT_WORDS if w.isascii())
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)


# --- plain text ----------------------------------------------------------------------------------

def tidy(text: str) -> str:
    """Strip surrounding whitespace."""
    return text.strip()


def nonblank_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip()]


def epoch_text(text: str) -> float | None:
    """A plain epoch number from a file or command output, or None."""
    try:
        return float(text.strip())
    except ValueError:
        return None


def front_verdict(out: str) -> tuple[str, str] | None:
    """The System One front model's one line: (SAY|ASK|TASK, reply) or (SILENT, ""), else None."""
    lines = nonblank_lines(out)
    if len(lines) != 1:
        return None
    kind, _, reply = lines[0].strip().partition(":")
    reply = reply.strip()
    if kind == "SILENT" and not reply:
        return kind, ""
    return (kind, reply) if kind in ("SAY", "ASK", "TASK") and reply else None


def reply_lang(text: str) -> str:
    """"ru" when the reply holds any Cyrillic letter, else "en"."""
    return "ru" if re.search("[а-яё]", text, re.IGNORECASE) else "en"


def wake_epoch(name: str) -> float | None:
    """The start time in a wake stream's file name (`wake-ROLE-<ns>.prompt.out.jsonl`), or None."""
    stem = name.split(".", 1)[0].rsplit("-", 1)[-1]
    return int(stem) / 1e9 if stem.isdigit() else None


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
    if word in (GBL_DISCONNECTED, "not-connected"):
        return GBL_DISCONNECTED
    return word if word == GBL_CONNECTED else "unknown"


def bridge_stream_status(text: str) -> tuple[float | None, bool | None]:
    """goluboytooth's stream-status JSON -> (written epoch, capture_active).

    capture_active is True while the bridge holds the card on its capture profile (a
    capture_device is published or capture_flowing is true), False when idle, and None when
    the body is malformed. written is None when it is missing or not a number.
    """
    try:
        doc = json.loads(text)
    except (ValueError, TypeError):
        return None, None
    if not isinstance(doc, dict):
        return None, None
    written = doc.get("written")
    written = float(written) if isinstance(written, (int, float)) and not isinstance(written, bool) else None
    flowing = doc.get("capture_flowing")
    device = doc.get("capture_device")
    if flowing is True or (isinstance(device, str) and device != ""):
        return written, True
    if flowing is False and "capture_device" in doc and device is None:
        return written, False
    return written, None


def bridge_stream_linked(text: str) -> bool | None:
    """goluboytooth's stream-status JSON -> whether the live stream is on the speaker sink.

    True/False from the body's ``linked`` flag; None when the body is malformed or the flag
    is missing, which a caller treats as UNKNOWN rather than as a healthy route.
    """
    try:
        doc = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(doc, dict):
        return None
    linked = doc.get("linked")
    return linked if isinstance(linked, bool) else None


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

    Cyrillic wake words of four letters or more match at the end of a word: the transcriber fuses
    the call into the previous word ("даамиша"), and a fused call is still a call. A hint inside a
    longer word ("тамишура") is not. The short
    "миш" stays word-exact, and Latin hints stay word-level (exact or one edit away), so
    "Мишин" and English "misery" (which contains "mishe") never wake the mind. The room's own
    forms (CALL_VARIANTS) are word-exact too: "муски" inside a word is "мускулы".
    """
    lowered = text.lower()
    fused = tuple(word for word in HINT_WORDS if not word.isascii() and len(word) >= 4)
    for word in _WORD_RE.findall(lowered):
        if is_hint_word(word) or word in CALL_VARIANTS:
            return True
        # A fused call ends its token ("даамиша"); a hint inside a longer word
        # ("мишура", "мускулы") is not a call.
        if word.endswith(fused):
            return True
    return False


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

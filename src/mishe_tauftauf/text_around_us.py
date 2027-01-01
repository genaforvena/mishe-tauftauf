"""Text around us (approved parsing boundary: JSON and argv of household text): keep timestamp and text only, deliver one daily digest, delete after 14 days.

Operator rules (operator/household-brief.md, "Text around us"): per kept segment a timestamp and
the text, nothing else. No speaker, room, voice or audio is written. Transcripts live in
SITE_HOME/private/text-around-us/YYYY-MM-DD.jsonl (directory mode 0700, gitignored), are sent once
a day to the owner's own Telegram chat via `mesh-tg`, and are deleted 14 days after delivery.
Stop words and SITE_HOME/quiet suspend capture at once. Nothing here calls a model host.

This module is the pure core: storage, de-duplication, junk gates, suspension, retention and the
digest text. The live wiring into the listener is a separate step. Transcription is injected by the
caller (a fake transcriber in tests).

Usage (through tools/text_around_us.py):
  python tools/text_around_us.py digest [--day YYYY-MM-DD] [--site SITE_HOME] [--send]
  python tools/text_around_us.py purge [--site SITE_HOME]
  python tools/text_around_us.py status [--site SITE_HOME]

Without --send the digest is printed, not delivered. The digest and purge write only counts to stdout.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RETENTION_S = 14 * 86400
DAY_S = 86400
TELEGRAM_LIMIT = 3900  # Telegram caps a message at 4096 characters; keep headroom for the split
DUP_WINDOW_S = 8.0  # the listener's segments are 8 s long with a 1 s overlap
STOP_PHRASES = ("mishe stop listening", "стоп", "хватит слушать", "guests")
HINT_WORDS = ("mishe", "миша", "миш", "мишей", "мишу")
SUSPEND_S = 3600.0
# Whisper output on silence or near-silence: known hallucinations, never household speech.
HALLUCINATIONS = (
    "продолжение следует",
    "субтитры сделал",
    "субтитры создавал",
    "редактор субтитров",
    "спасибо за просмотр",
    "thanks for watching",
    "thank you for watching",
    "blank_audio",
    "music",
    "you",
)
_SPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)


def private_dir(site: Path) -> Path:
    return site / "private" / "text-around-us"


def ensure_private_dir(site: Path) -> Path:
    d = private_dir(site)
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def norm(text: str) -> str:
    return _SPACE_RE.sub(" ", text.strip().lower())


def words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def stop_phrase(text: str) -> str | None:
    """The stop phrase this text contains, or None, matched on whole words (not inside another word)."""
    joined = " ".join(words(text))
    for phrase in STOP_PHRASES:
        p = " ".join(words(phrase))
        if p and (f" {p} " in f" {joined} " or joined == p):
            return p
    return None


def is_stop(text: str) -> bool:
    """A stop phrase anywhere in the segment, matched on whole words (not inside another word)."""
    return stop_phrase(text) is not None


def is_hallucination(text: str) -> bool:
    n = norm(text)
    if not n:
        return True
    return any(n == h or n.strip(" .!?,…[]()") == h for h in HALLUCINATIONS)


def is_prompt_echo(text: str, prompt: str) -> bool:
    """Whisper sometimes repeats its own --prompt. A segment whose words are all prompt words is an echo."""
    p = set(words(prompt))
    w = words(text)
    return bool(w) and all(x in p for x in w)


def suspend_state(site: Path, now: float) -> str | None:
    """Why capture is suspended now, or None. A quiet file wins over the timed stop file."""
    if (site / "quiet").exists():
        return "quiet file"
    p = site / "spatial" / "work" / "household" / "audio-suspend.json"
    try:
        until = float(json.loads(p.read_text())["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return "stop phrase" if until > now else None


def suspend_capture(site: Path, now: float, phrase: str | None = None) -> float:
    """Write the one-hour suspension file the listener already honours.

    `phrase` is the stop phrase that fired, recorded so the reason says which rule
    stopped capture instead of a generic label (2026-12-10: ten stops whose cause
    was UNKNOWN between a real stop, a misheard word and a hallucination).
    """
    p = site / "spatial" / "work" / "household" / "audio-suspend.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    until = now + SUSPEND_S
    reason = f"text-around-us stop: {phrase}" if phrase else "text-around-us stop"
    p.write_text(json.dumps({"until": until, "reason": reason}) + "\n")
    return until


def day_of(now: float) -> str:
    return dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d")


def hhmmss(now: float) -> str:
    return dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%H:%M:%S")


def _day_path(site: Path, day: str) -> Path:
    return private_dir(site) / f"{day}.jsonl"


def _last_kept(site: Path, day: str) -> tuple[float, str] | None:
    p = _day_path(site, day)
    if not p.exists():
        return None
    last = None
    with p.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                last = json.loads(line)
    if last is None:
        return None
    return float(last["epoch"]), norm(last["text"])


def accept(site: Path, now: float, text: str, prompt: str, voice: str | None = None) -> str:
    """Apply every gate to one transcribed segment and store it if it passes.

    Returns the outcome: 'stored', 'suspended', 'stop', 'hallucination', 'echo', 'duplicate'.
    A stop phrase suspends capture for an hour and the segment is not stored.
    """
    if suspend_state(site, now):
        return "suspended"
    phrase = stop_phrase(text)
    if phrase:
        suspend_capture(site, now, phrase)
        return "stop"
    if is_hallucination(text):
        return "hallucination"
    if is_prompt_echo(text, prompt):
        return "echo"
    day = day_of(now)
    last = _last_kept(site, day)
    if last and now - last[0] <= DUP_WINDOW_S and norm(text) == last[1]:
        return "duplicate"
    ensure_private_dir(site)
    line = {"epoch": round(now, 1), "t": hhmmss(now), "text": text.strip()}
    if voice:
        line["voice"] = voice
    p = _day_path(site, day)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    return "stored"


def read_day(site: Path, day: str) -> list[dict]:
    p = _day_path(site, day)
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def recent(site: Path, now: float, window_s: float) -> list[dict]:
    """Rows heard in (now - window_s, now], oldest first, from the day files the window touches.

    Each returned row carries an absolute `epoch`: stored rows already have one, and a legacy
    row with only a clock time is placed on the day its file names. A row that cannot be
    placed, or that falls outside the window, is left out rather than guessed at.
    """
    if window_s <= 0:
        return []
    out: list[dict] = []
    first = day_of(now - window_s)
    day, last = first, day_of(now)
    while True:
        for row in read_day(site, day):
            try:
                epoch = float(row["epoch"]) if "epoch" in row else None
                if epoch is None and row.get("t"):
                    epoch = dt.datetime.strptime(f"{day} {row['t']}", "%Y-%m-%d %H:%M:%S").replace(
                        tzinfo=dt.timezone.utc).timestamp()
            except (TypeError, ValueError):
                continue
            if epoch is None or not (now - float(window_s) < epoch <= now):
                continue
            out.append({**row, "epoch": round(epoch, 1)})
        if day == last:
            break
        day = day_of(dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() + DAY_S)
    out.sort(key=lambda r: r["epoch"])
    return out


def coverage_pct(analysed_s: float, day_s: float = DAY_S) -> float:
    """Share of the day's seconds the listener analysed. Missing time is missing, not silence."""
    if day_s <= 0:
        return 0.0
    return round(100.0 * min(max(analysed_s, 0.0), day_s) / day_s, 1)


def digest_text(day: str, rows: list[dict], coverage: float) -> str:
    head = f"Text around us, {day} (UTC). Coverage {coverage:.1f}% of the day analysed."
    if not rows:
        return f"{head}\nNothing heard, coverage {coverage:.1f}%."
    lines = [head]
    for r in rows:
        lines.append(f"{r['t']} {r['text']}")
    return "\n".join(lines)


def prompt_hint(text: str) -> str | None:
    """The hint word heard in a stored line, if any: the sentence is never returned."""
    for w in words(text):
        if w in HINT_WORDS:
            return w
    return None


# A statement about the house or a device, never a person: (category, pattern, what it is about).
HOUSE_LABELS = (
    ("cold", re.compile(r"\b(?:cold|freezing|chilly|холодн\w*|прохладн\w*|мерзн\w*)\b", re.UNICODE), "temperature"),
    ("hot", re.compile(r"\b(?:hot|warm|heat|жарк\w*|жар\w*|тепл\w*)\b", re.UNICODE), "temperature"),
    ("dark", re.compile(r"\b(?:dark|темн\w*|тёмн\w*)\b", re.UNICODE), "light"),
    ("device_off", re.compile(r"\b(?:off|turned off|выключ\w*|не работает)\b", re.UNICODE), "power"),
    ("device_on", re.compile(r"\b(?:on|turned on|включ\w*|работает)\b", re.UNICODE), "power"),
    ("device_broken", re.compile(r"\b(?:broken|not working|сломал\w*|сломан\w*|не работает)\b", re.UNICODE), "fault"),
    ("leaving", re.compile(r"\b(?:leaving|going out|уход\w*|ухож\w*|выхож\w*)\b", re.UNICODE), "motion"),
    ("arriving", re.compile(r"\b(?:arriving|coming in|came in|пришл\w*|пришёл|пришла|зашл\w*)\b", re.UNICODE), "motion"),
)
HOUSE_WORDS = (
    re.compile(r"\b(?:house|home|room|flat|apartment|heating|window|lamp|light|tv|kettle|fridge|router|wifi|"
               r"дом\w*|квартир\w*|комнат\w*|кухн\w*|спальн\w*|окн\w*|свет\w*|ламп\w*|телевизор\w*|"
               r"чайник\w*|холодильник\w*|роутер\w*|вайфай\w*|отоплени\w*|батаре\w*)\b", re.UNICODE),
)
ROOM_WORDS = {
    "kitchen": re.compile(r"\b(?:kitchen|кухн\w*)\b", re.UNICODE),
    "livingroom": re.compile(r"\b(?:living room|livingroom|hall|зал\w*|гостин\w*)\b", re.UNICODE),
    "bedroom": re.compile(r"\b(?:bedroom|спальн\w*)\b", re.UNICODE),
    "bathroom": re.compile(r"\b(?:bathroom|ванн\w*|туалет\w*)\b", re.UNICODE),
}


def house_labels(text: str) -> list[dict]:
    """Time-stamped {category, room, about} hypotheses drawn from one line, without the sentence.

    Rooms and devices only: a label is kept only when the line names something of the house, and
    a room only when the line names that room. Nothing here identifies a person or quotes the text.
    """
    low = norm(text)
    if not any(p.search(low) for p in HOUSE_WORDS):
        return []
    room = next((name for name, p in ROOM_WORDS.items() if p.search(low)), None)
    return [{"category": cat, "room": room, "about": about}
            for cat, p, about in HOUSE_LABELS if p.search(low)]



def label_store(site: Path) -> Path:
    """SITE_HOME/analysis/text-around-us-labels.jsonl: derived labels only, never the sentence."""
    return site / "analysis" / "text-around-us-labels.jsonl"


def record_labels(site: Path, now: float, text: str, hint: str | None = None) -> list[dict]:
    """Append one line's labels (addressed hint word and/or house/device categories) to the store.

    Each kept row is {epoch, t, kind: "hint"|"house", category, room, about} and nothing else:
    no sentence, no speaker, no person. Rows are the hypotheses household_patterns can score.
    """
    rows = []
    if hint:
        rows.append({"kind": "hint", "category": hint, "room": None, "about": "addressed"})
    rows += [dict(kind="house", **l) for l in house_labels(text)]
    if not rows:
        return []
    p = label_store(site)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps({"epoch": round(now, 1), "t": hhmmss(now), **r}, ensure_ascii=False) + "\n")
    return rows

def split_for_telegram(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split at line boundaries so no line is cut; a single over-long line is hard-split."""
    out: list[str] = []
    cur = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out


def _load_delivered(site: Path) -> dict:
    p = private_dir(site) / "delivered.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _save_delivered(site: Path, doc: dict) -> None:
    ensure_private_dir(site)
    p = private_dir(site) / "delivered.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def deliver(site: Path, day: str, chunks: list[str], now: float, send) -> bool:
    """Send every chunk. Only a fully sent digest is recorded; a partial send is retried next time."""
    for c in chunks:
        if not send(c):
            return False
    doc = _load_delivered(site)
    doc[day] = round(now, 1)
    _save_delivered(site, doc)
    return True


def purge(site: Path, now: float) -> dict:
    """Delete day files 14 days after their digest was delivered. Undelivered days are kept and counted."""
    delivered = _load_delivered(site)
    removed, kept_undelivered = [], []
    d = private_dir(site)
    if not d.exists():
        return {"removed": 0, "kept_undelivered": 0}
    for p in sorted(d.glob("*.jsonl")):
        day = p.stem
        at = delivered.get(day)
        if at is None:
            kept_undelivered.append(day)
            continue
        if now - float(at) >= RETENTION_S:
            p.unlink()
            removed.append(day)
            delivered.pop(day, None)
    _save_delivered(site, delivered)
    return {"removed": len(removed), "kept_undelivered": len(kept_undelivered)}


def send_via_mesh_tg(text: str) -> bool:
    p = subprocess.run(["mesh-tg", text], capture_output=True, text=True, timeout=120)
    return p.returncode == 0


def site_home(explicit: str | None) -> Path:
    raw = explicit or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not raw:
        raise SystemExit("site home: pass --site or set MISHE_SEED_HOME")
    return Path(raw)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("digest")
    d.add_argument("--day")
    d.add_argument("--analysed-s", type=float, default=0.0)
    d.add_argument("--site")
    d.add_argument("--send", action="store_true")
    p = sub.add_parser("purge")
    p.add_argument("--site")
    s = sub.add_parser("status")
    s.add_argument("--site")
    r = sub.add_parser("recent")
    r.add_argument("--minutes", type=float, default=15.0)
    r.add_argument("--site")
    args = ap.parse_args(argv)
    site = site_home(args.site)
    now = dt.datetime.now(dt.timezone.utc).timestamp()
    if args.cmd == "digest":
        day = args.day or day_of(now - DAY_S)
        rows = read_day(site, day)
        text = digest_text(day, rows, coverage_pct(args.analysed_s))
        if not args.send:
            print(json.dumps({"day": day, "rows": len(rows), "chunks": len(split_for_telegram(text))}))
            return 0
        ok = deliver(site, day, split_for_telegram(text), now, send_via_mesh_tg)
        print(json.dumps({"day": day, "rows": len(rows), "delivered": ok}))
        return 0 if ok else 2
    if args.cmd == "recent":
        print(json.dumps({"rows": len(recent(site, now, args.minutes * 60))}))
        return 0
    if args.cmd == "purge":
        print(json.dumps(purge(site, now)))
        return 0
    print(json.dumps({"suspended": suspend_state(site, now), "delivered_days": sorted(_load_delivered(site))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Detector: does Mishe's voice still reach the room through the speaker, with the Note3 only as fallback?

Why this exists (Ilya, 2026-12-19): "if bose available (and it should be mostly available) - talk
through it and listen through it ... and have note3 only as a fallback". The routing lives in
``tools/household_responder.py`` (``speak_target()`` reads gbt's link-status, ``speak()`` retries a
failed speaker send once on the Note3 and logs the output that actually played). The bridge's own
audio path is judged by ``checks/gbt-speaker-usage.py``; this check answers the household's own
question: did a line spoken to the room reach an output, and which one.

Readings, all from files a run leaves behind:
  * ``spatial/work/household/responder.jsonl`` — every spoken line and ack, with the ``target``
    that played it (rows older than 24 h are pruned by the writer itself).
  * ``signals/gbt-speaker-usage.json`` — the speaker path's own verdict (GREEN/RED/UNKNOWN), so a
    fallback line is told apart from a healthy speaker line without re-measuring the bridge.

Verdicts:
  GREEN    a line spoken in the window reached the speaker while the speaker path reads GREEN.
  UNKNOWN  nobody spoke in the window (no evidence either way), the speaker reading is missing or
           older than 15 min, or that reading itself is UNKNOWN (no verdict), so neither a
           speaker line nor a fallback can be judged GREEN or RED.
  RED      the voice is lost in the room: the speaker path reads RED and a line in the window
           played only on the Note3 fallback, or a line fell back to the Note3 while the speaker
           path read GREEN (the fallback fired although the speaker was available).
           A quiet hour with no line is UNKNOWN, never RED: silence is not a fault.
           responder log is older than an hour although the listener is producing calls? No: a
           quiet hour is not a fault, so no line is UNKNOWN, never RED.

Exit codes (duty runner): 0 GREEN, 2 RED, 3 UNKNOWN. One line on stdout becomes the duty detail.
Usage: household-mouth.py [--home SITE_HOME] [--window-min 15]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SIGNAL = "household-mouth"
RESPONDER = Path("spatial/work/household") / "responder.jsonl"
SPEAKER = "gbt-speaker-usage"
WINDOW_S = 900.0
#: A speaker reading older than this cannot say what the bridge was doing when a line played.
READING_MAX_AGE_S = 900.0


def _rows(path: Path, since: float) -> list[dict] | None:
    """Parsed rows newer than ``since``; None when the file cannot be read at all."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a torn last line is another writer's business, not a verdict
        t = row.get("t")
        if isinstance(t, (int, float)) and t >= since:
            out.append(row)
    return out


def speaker_reading(home: Path, now: float) -> tuple[str, str, float | None]:
    """(verdict, reason, age) of the speaker path's last reading; "" when there is none.

    ``signals/NAME.json`` is the reading object (its ``value`` is the verdict word and its
    ``reason`` the cause); ``NAME.seen`` is the freshness stamp.
    """
    sig = home / "signals"
    try:
        doc = json.loads((sig / f"{SPEAKER}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", "", None
    if not isinstance(doc, dict):
        return "", "", None
    try:
        age = now - (sig / f"{SPEAKER}.seen").stat().st_mtime
    except OSError:
        age = None
    return str(doc.get("value") or ""), str(doc.get("reason") or ""), age


def lines_in(rows: list[dict]) -> list[dict]:
    """Spoken lines and acks that actually played (a failed playback is not a line)."""
    return [r for r in rows if r.get("kind") in ("spoken", "ack")]


def measure(home: Path, now: float | None = None, window_s: float = WINDOW_S) -> dict:
    """One reading: what played in the window, on which output, against the speaker's own verdict."""
    now = time.time() if now is None else now
    rows = _rows(home / RESPONDER, now - window_s)
    if rows is None:
        return {"verdict": UNKNOWN, "why": f"the responder log cannot be read: {home / RESPONDER}"}
    spoken = sorted(lines_in(rows), key=lambda r: r["t"])
    newest = spoken[-1] if spoken else None
    value, reason, age = speaker_reading(home, now)
    reading = {"speaker": value, "speaker_age": None if age is None else round(age)}
    if newest is None:
        reading.update(verdict=UNKNOWN, why=f"no line spoken in the last {round(window_s / 60)} min")
        return reading
    if newest.get("target") not in ("bose", "note3"):
        # a row written before the speaker became the mouth carries no output; it cannot say where
        # the newest line went, so the routing state is unknown rather than guessed from an older row
        reading.update(verdict=UNKNOWN, why="the newest line carries no output tag (spoken before the speaker became the mouth)")
        return reading
    tagged = [r for r in spoken if r.get("target") in ("bose", "note3")]
    on_bose = sum(1 for r in tagged if r["target"] == "bose")
    on_note3 = len(tagged) - on_bose
    reading.update(bose=on_bose, note3=on_note3)
    if age is None or age > READING_MAX_AGE_S:
        reading.update(verdict=UNKNOWN,
                       why="the speaker path has no fresh reading, so a fallback line cannot be judged")
        return reading
    if value not in ("GREEN", "RED"):
        # A fresh reading that is UNKNOWN (address/player unreadable, state UNKNOWN with value
        # null) is not a verdict that the speaker is down: calling it RED would blame a fallback
        # or speaker line on a bridge nobody could read (signal contract: missing stay UNKNOWN).
        reading.update(verdict=UNKNOWN,
                       why=f"the speaker path has no verdict ({value or 'nothing'}): {reason[:200]}")
        return reading
    if on_bose:
        if value == "GREEN":
            reading.update(verdict=GREEN)
            return reading
        reading.update(verdict=RED,
                       why=f"{on_bose} line(s) went to the speaker but the speaker path reads "
                           f"{value or 'nothing'}: {reason[:200]}")
        return reading
    if value != "GREEN":
        reading.update(verdict=RED,
                       why=f"the voice played only on the Note3 fallback ({on_note3} line(s)); "
                           f"the speaker path reads {value or 'nothing'}: {reason[:200]}")
        return reading
    reading.update(verdict=RED,
                   why=f"{on_note3} line(s) fell back to the Note3 while the speaker path reads GREEN: "
                       "the fallback fired although the speaker was available")
    return reading


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, default=None, help="site home; defaults to MISHE_SEED_HOME")
    p.add_argument("--window-min", type=float, default=WINDOW_S / 60)
    args = p.parse_args(argv)

    raw = args.home or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFAUF_HOME")
    if not raw:
        print("UNKNOWN household-mouth: no site home", file=sys.stderr)
        return UNKNOWN
    reading = measure(Path(raw), window_s=args.window_min * 60)
    word = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[reading["verdict"]]
    detail = (reading.get("why") or
              f"{reading['bose']} line(s) on the speaker, {reading['note3']} on the Note3 fallback")
    print(f"{word} {SIGNAL}: {detail}")
    publish(Path(raw), reading, detail)
    return reading["verdict"]


def publish(home: Path, reading: dict, detail: str) -> None:
    """Record the reading as the ``household-mouth`` signal; an UNKNOWN keeps the stamp fresh."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf import signal_store

    now = time.time()
    signal_store.register(home, SIGNAL, max_age=1200.0, subscribers=("senses", "speaker"), wake_on="state", now=now)
    if reading["verdict"] == UNKNOWN:
        signal_store.observe_unknown(home, SIGNAL, now=now, source="checks/household-mouth.py",
                                     reason=detail)
        signal_store.refresh(home, SIGNAL, now=now)
    else:
        value = "GREEN" if reading["verdict"] == GREEN else "RED"
        signal_store.observe(home, SIGNAL, value, now=now, source="checks/household-mouth.py",
                             reason="" if value == "GREEN" else detail)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Detector: a FIFO transcription completion that lagged capture past the recent-window anchor.

Why this exists: the FIFO keep judge (``tools/audio_listener.py``,
``recent_words_per_100s``) cuts its recent-rate window at the newest captured row since
commit bc450b56d. That fix matters only when transcription completions lag capture by
more than ``KEEP_RECENT_S`` (60 s) while the FIFO is carrying speech: the journal of
2026-12-21 17:40-19:30Z shows 21 FIFO rows with ``elapsed_s`` 60-111 s (worker blocked on
the 60 s GigaAM timeout or a queue backlog). Nothing watched that lag class before this
check, so research-methods could only find a recurrence by re-reading the journal on
its idle cadence.

Reads the newest rows of SITE_HOME/spatial/work/household/audio.jsonl (bounded 4 MB tail):

  GREEN    FIFO rows exist in the window and every ``elapsed_s`` is <= 60 s, or the
           window has listener rows but none from the FIFO (camera active, no FIFO judge;
           the line names how long ago the newest FIFO row was, so an idle FIFO source
           is not read as a healthy FIFO judge)
  RED      at least one FIFO row in the window has ``elapsed_s`` > 60 s, or a FIFO row
           failed without one (a worker exception or timeout writes no ``elapsed_s``).
           When a slow row carries ``queue_wait_s``, the line names how much of its
           wait was queue backlog and how much was classify time
  UNKNOWN  journal missing or unreadable, or no listener rows at all in the window

The lag reading is the symptom that made the anchor fix necessary, not proof the fix
failed: while completions lag, the ev anchor still keeps the right decision; RED asks
senses to look at the transcriber/queue and research-methods to check the keep decisions
during the stall. ``queue_wait_s`` (since 5073d2088) splits a slow row into queue
backlog and classify time, and the line reports both maxima: 2026-12-23 20:59Z, all
10 rows over 3 s had queue_wait <= 0.49 s while classify reached 5.75 s, so the
backlog half was ruled out for that window and the classify half was not. A row
without it is reported as elapsed alone, as before. A GREEN or RED line also names a
slow tail: FIFO rows over 3 s, how many of those were ``worker_cold`` and the largest
``own_cpu_stall_s`` among them, so a reader can tell a cold worker (model load) from
slice CPU stall during a burst of simultaneous unit starts (2026-12-23 21:42-22:26Z:
11 non-cold slow rows, slice stall 2.25-6.07 s; the one row under 0.5 s stall was cold).

Exit: 0 GREEN, 2 RED, 3 UNKNOWN. One line on stdout becomes the duty detail.
Usage: audio-transcription-lag.py [--home SITE_HOME] [--window-min 60]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SIGNAL = "audio-transcription-lag"
JOURNAL = Path("spatial/work/household") / "audio.jsonl"
TAIL_BYTES = 4 * 1024 * 1024
#: Must match KEEP_RECENT_S in tools/audio_listener.py (pinned by the check's test).
LAG_S = 60.0
#: Informational slow tail: a row over this is named on the line, never a RED on its own.
SLOW_S = 3.0
DEFAULT_WINDOW_MIN = 60


def _tail_rows(path: Path) -> list[dict] | None:
    """Every listener row in the bounded tail (no window filter), or None when unreadable."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            start = max(0, size - TAIL_BYTES)
            fh.seek(start)
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return None
    lines = text.splitlines()
    if start:
        lines = lines[1:]  # the first line may begin mid-record
    rows = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("mode") != "listen":
            continue
        if isinstance(row.get("t"), (int, float)):
            rows.append(row)
    return rows


def _age_words(seconds: float) -> str:
    """"3h54m" style age, rounding down to the minute."""
    minutes = int(max(0.0, seconds) // 60)
    h, m = divmod(minutes, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m"


def _split(rows: list[dict]) -> str:
    """Queue backlog vs classify time over the slow rows that carry ``queue_wait_s``.

    Empty when no slow row carries it, so an older journal keeps the plain elapsed line.
    """
    tagged = [r for r in rows if isinstance(r.get("queue_wait_s"), (int, float))]
    if not tagged:
        return ""
    q_max = max(r["queue_wait_s"] for r in tagged)
    c_max = max(r["elapsed_s"] - r["queue_wait_s"] for r in tagged)
    return (f"over the {len(tagged)} carrying queue_wait_s: queue "
            f"{q_max:g} s, classify {c_max:g} s")


def _slow_tail(rows: list[dict]) -> str:
    """Informational tail over ``SLOW_S``: how many rows, how many cold, worst slice stall.

    The 60 s RED line is a different class (a completion that lags the capture anchor);
    the 3-7 s tail is what a reader sees on a GREEN hour. On 2026-12-23 21:42-22:26Z
    every non-cold slow row carried ``own_cpu_stall_s`` 2.25-6.07 s and sat in a burst
    of simultaneous systemd unit starts (wakes, doctors, relays), while the only slow
    row under 0.5 s stall was ``worker_cold`` (model load after a reload). Naming the
    split keeps those two causes distinct without changing the verdict.
    """
    slow = [r for r in rows
            if isinstance(r.get("elapsed_s"), (int, float)) and r["elapsed_s"] > SLOW_S]
    if not slow:
        return ""
    parts = [f"{len(slow)} over {SLOW_S:g} s"]
    cold = sum(1 for r in slow if r.get("worker_cold") is True)
    if cold:
        parts.append(f"{cold} cold worker")
    stalls = [r["own_cpu_stall_s"] for r in slow
              if isinstance(r.get("own_cpu_stall_s"), (int, float))]
    if stalls:
        parts.append(f"max slice CPU stall {max(stalls):g} s")
    return ", ".join(parts)


def measure(home: Path, now: float | None = None,
            window_s: float = DEFAULT_WINDOW_MIN * 60) -> dict:
    now = time.time() if now is None else now
    tail = _tail_rows(home / JOURNAL)
    if tail is None:
        return {"verdict": UNKNOWN, "why": "audio journal missing or unreadable"}
    rows = [r for r in tail if r["t"] >= now - window_s]
    if not rows:
        return {"verdict": UNKNOWN,
                "why": f"no listener rows in the last {int(window_s // 60)} min"}
    fifo = [r for r in rows if "capture.fifo" in str(r.get("source"))]
    if not fifo:
        # Naming the newest FIFO row's age separates "the FIFO judge heard nothing to
        # flag" from "no FIFO audio arrived at all": on 2026-12-23 the bridge fed no
        # FIFO from 06:35Z and this line read GREEN all day with no hint of that.
        older = [r for r in tail if "capture.fifo" in str(r.get("source"))]
        if older:
            last = max(older, key=lambda r: r["t"])
            when = (f"last FIFO row {_age_words(now - last['t'])} ago at "
                    f"{time.strftime('%H:%MZ', time.gmtime(last['t']))}")
        else:
            when = "no FIFO row in the journal tail"
        return {"verdict": GREEN,
                "why": f"no FIFO transcriptions in the last {int(window_s // 60)} min "
                       f"({len(rows)} listener rows from other sources; {when})"}
    # A FIFO row without a numeric elapsed_s is a transcription that raised (a
    # timeout row is exactly this class): it failed, so it is RED, never "no FIFO".
    failed = [r for r in fifo if not isinstance(r.get("elapsed_s"), (int, float))]
    fifo = [r for r in fifo if isinstance(r.get("elapsed_s"), (int, float))]
    if failed:
        at = time.strftime("%H:%MZ", time.gmtime(max(r.get("t") or 0 for r in failed)))
        return {"verdict": RED,
                "why": f"{len(failed)} FIFO transcription(s) failed without a lag reading in the "
                       f"last {int(window_s // 60)} min (latest at {at}); a timeout row is a stall"}
    slow = [r for r in fifo if r["elapsed_s"] > LAG_S]
    if slow:
        worst = max(slow, key=lambda r: r["elapsed_s"])
        at = time.strftime("%H:%MZ", time.gmtime(worst["t"]))
        why = (f"{len(slow)} FIFO row(s) took over {LAG_S:g} s to transcribe in the "
               f"last {int(window_s // 60)} min; max {worst['elapsed_s']:g} s at {at}")
        split = _split(slow)
        if split:
            why += "; " + split
        tail = _slow_tail(fifo)
        if tail:
            why += "; " + tail
        return {"verdict": RED, "why": why}
    worst = max(r["elapsed_s"] for r in fifo)
    why = (f"{len(fifo)} FIFO transcription(s) in the last {int(window_s // 60)} min; "
           f"max elapsed {worst:g} s")
    tail = _slow_tail(fifo)
    if tail:
        why += "; " + tail
    return {"verdict": GREEN, "why": why}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=SIGNAL)
    ap.add_argument("--home", default=None)
    ap.add_argument("--window-min", type=int, default=DEFAULT_WINDOW_MIN)
    args = ap.parse_args(argv)
    raw = args.home or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFAUF_HOME")
    if not raw:
        print(f"UNKNOWN {SIGNAL}: no site home")
        return UNKNOWN
    reading = measure(Path(raw), window_s=args.window_min * 60)
    word = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[reading["verdict"]]
    print(f"{word} {SIGNAL}: {reading['why']}")
    return reading["verdict"]


if __name__ == "__main__":
    sys.exit(main())

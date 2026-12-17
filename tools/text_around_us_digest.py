#!/usr/bin/env python3
"""Daily text-around-us digest: deliver yesterday's transcript, then purge what is past retention.

At DIGEST_HOUR_HOST (08:00 host time, Ilya's default) this sends one day's digest through
`mesh-tg` and records the delivery, so the store keeps the day for 14 more days. It runs from the
text-around-us-digest duty every 15 minutes and does nothing inside the window once the day is
delivered, so a missed run is caught by the next one in the window and never sends twice. If the
whole window is skipped, any still-undelivered day file is delivered after the window closes
(oldest first), so a skipped window does not silently lose the day.

Coverage is the day's analysed seconds summed from the listener's own retained audio.jsonl
rows (new_s, skipping UNKNOWN rows, which the listener does not count as analysed), never
scaled from the current heartbeat. When that log no longer reaches back to the day (trimmed or
missing), the digest still goes out saying coverage UNKNOWN, because a gap must read as a gap
and never as silence.

Exit codes (duty runner): 0 delivered, already delivered, or nothing to do; 3 UNKNOWN (the
window is open and the send failed, or the listener has no fresh reading);
1 crash. One JSON line on stdout becomes the duty detail.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from mishe_tauftauf import signal_store  # noqa: E402
from mishe_tauftauf import text_around_us as tau  # noqa: E402

DIGEST_HOUR_HOST = 8
WINDOW_H = 3           # 08:00-11:00 host time: a late run still delivers, a missed one is caught
AUDIO_LOG = "audio.jsonl"
EXIT_OK, EXIT_UNKNOWN = 0, 3


def site_home(arg):
    if arg:
        return Path(arg)
    env = os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME")
    if not env:
        sys.exit("no site: pass --site or set MISHE_TAUFTAUF_HOME")
    return Path(env)


def analysed_s_for_day(site: Path, day: str) -> float | None:
    """The listener's analysed seconds summed over one UTC day, or None when the log cannot say.

    Each audio.jsonl row records new_s, the audio seconds the listener actually processed; the
    listener counts that as analysed unless the row's status is UNKNOWN. The log keeps only its
    newest bytes (audio_hint.trim), so a day at or before its oldest retained day is truncated
    evidence, not a zero: that day, a missing log and an unreadable log all read UNKNOWN.
    """
    p = site / "spatial" / "work" / "household" / AUDIO_LOG
    total = 0.0
    first_day = last_day = None
    try:
        with p.open("r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                t = row.get("t")
                if not isinstance(t, (int, float)):
                    continue
                d = tau.day_of(float(t))
                if first_day is None or d < first_day:
                    first_day = d
                if last_day is None or d > last_day:
                    last_day = d
                if d == day and row.get("status") != "UNKNOWN":
                    ns = row.get("new_s")
                    if isinstance(ns, (int, float)):
                        total += float(ns)
    except OSError:
        return None
    if first_day is None or last_day is None:
        return None
    if not (first_day < day <= last_day):
        return None
    return total


SIGNAL = "text-around-us-delivery"


def publish(site: Path, now: float, state: str, value, reason: str = "") -> None:
    """One signal reading per run: OK when the day is delivered, UNKNOWN otherwise (never GREEN).

    A missing registration is reported in the detail, not raised: the digest itself already
    happened and the day's delivery must not be undone by a signal write.
    """
    try:
        if state == "ok":
            signal_store.observe(site, SIGNAL, value, now=now, source="text-around-us-digest")
        else:
            signal_store.observe_unknown(site, SIGNAL, now=now, reason=reason, source="text-around-us-digest")
    except (OSError, ValueError, KeyError):
        pass


def deliver_day(site: Path, now: float, day: str) -> tuple[int, dict]:
    """Send one undelivered day's digest once; record it only when every chunk was sent."""
    rows = tau.read_day(site, day)
    ana = analysed_s_for_day(site, day)
    cov = tau.coverage_pct(ana) if ana is not None else 0.0
    text = tau.digest_text(day, rows, cov)
    if ana is None:
        text = text.replace("Coverage 0.0% of the day analysed.",
                            "Coverage UNKNOWN (no listener log covering the day).")
    ok = False if os.environ.get("MISHE_TEXT_AROUND_US_NO_SEND") else tau.deliver(
        site, day, tau.split_for_telegram(text), now, tau.send_via_mesh_tg)
    detail = {"day": day, "rows": len(rows), "coverage": None if ana is None else cov,
              "delivered": ok}
    detail["purged"] = tau.purge(site, now) if ok else None
    if not ok:
        detail["reason"] = "send failed or disabled: the day stays undelivered and kept"
        publish(site, now, "unknown", None, reason=detail["reason"])
        return EXIT_UNKNOWN, detail
    publish(site, now, "ok", "delivered")
    return EXIT_OK, detail


def missed_days(site: Path, now: float) -> list[str]:
    """Undelivered day files whose digest window has passed, oldest first.

    Before the host window opens yesterday is not due; once the window has closed a
    missed yesterday is due like any older undelivered day. Only days with a stored
    day file are listed: a day with no stored row has no transcript to deliver.
    """
    delivered = tau._load_delivered(site)
    d = tau.private_dir(site)
    if not d.exists():
        return []
    yesterday = tau.day_of(now - tau.DAY_S)
    lt = time.localtime(now)
    window_closed = lt.tm_hour >= DIGEST_HOUR_HOST + WINDOW_H
    out = []
    for p in sorted(d.glob("*.jsonl")):
        day = p.stem
        if day in delivered:
            continue
        if day < yesterday or (day == yesterday and window_closed):
            out.append(day)
    return out


def run(site: Path, now: float) -> tuple[int, dict]:
    detail = {"day": tau.day_of(now - tau.DAY_S)}
    lt = time.localtime(now)
    if DIGEST_HOUR_HOST <= lt.tm_hour < DIGEST_HOUR_HOST + WINDOW_H:
        day = detail["day"]
        if day in tau._load_delivered(site):
            detail["action"] = "already delivered"
            detail["purged"] = tau.purge(site, now)
            publish(site, now, "ok", "delivered")
            return EXIT_OK, detail
        code, result = deliver_day(site, now, day)
        detail.update({k: v for k, v in result.items() if k != "day"})
        return code, detail
    missed = missed_days(site, now)
    if not missed:
        detail["action"] = "outside the digest window"
        return EXIT_OK, detail
    days, results = [], []
    for day in missed:
        code, result = deliver_day(site, now, day)
        results.append(result)
        if not result["delivered"]:
            detail["action"] = "catch-up send failed"
            detail["failed_day"] = day
            detail["missed"] = missed
            detail.update({k: v for k, v in result.items() if k != "day"})
            return code, detail
        days.append(day)
    detail["action"] = "caught up missed days"
    detail["days"] = days
    detail["results"] = results
    return EXIT_OK, detail


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site")
    ap.add_argument("--now", type=float, default=None, help="epoch seconds (tests)")
    args = ap.parse_args(argv)
    code, detail = run(site_home(args.site), args.now if args.now is not None else time.time())
    print(json.dumps(detail, sort_keys=True, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())

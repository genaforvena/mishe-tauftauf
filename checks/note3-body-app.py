#!/usr/bin/env python3
"""Detector: the Note3 body app still delivers its own perception stream.

The gap this closes.  Two different things are both called "the Note3
signal", and only one of them was observed.  The adb sampler can stay fresh
while the phone's own body-app stream has been silent for weeks: on
2026-11-14 the body app's light and wifi_link_rssi receipts froze and nobody
noticed for 47.6 days, because the household-phones duty is GREEN whenever
the sampler row is fresh, so the silence - which that duty does record, in
its row and its detail - woke nobody.  A person had to ask.

What this detector decides: the age of the newest consumer receipt the
Note3 node's own body-app channels (light and wifi_link_rssi) left in
SITE/body/space.json.  It reads only that one boundary file, so it does not
re-parse the app's stream, and it never inspects phone content.

A receipt younger than the bound is GREEN.  A receipt older than it is RED:
a stream that stopped is a failure, not an absent measurement, because the
receipt is present and dated.  An unreadable, malformed, or receipt-less
boundary file is UNKNOWN - never GREEN, and never RED, since no positive
observation supports it.

Exit codes: 0 GREEN, 2 RED, 3 UNKNOWN.  The duty runner maps these to the
same words; a crash of this script is exit 1 and ages the signal UNKNOWN.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

MAX_AGE_S = 3600.0
"""How old a body-app receipt may be before the stream counts as silent.

The app publishes on a 30 s interval and every reading carries an
``observed_at``; the transport refreshes ``last_poll_utc`` each run, so a
healthy node's receipt age stays well under a minute even while a wake
holds its dispatch lock.
"""

CHANNELS = ("light", "wifi_link_rssi")
"""The body-app channels whose silence is the failure being watched."""

NODE = "note3"


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def receipt_ages(boundary: Path, node: str = NODE) -> tuple[dict, list]:
    """Return (channel ages, reasons) for one node in the body boundary file.

    A missing or unreadable file, a node that is not there, and a channel
    without a numeric receipt are all UNKNOWN and say so in ``reasons``;
    they are never silent zeros.
    """
    try:
        data = json.loads(boundary.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, [f"UNKNOWN: {boundary} does not exist; the body-app stream has never been read here"]
    except (OSError, ValueError) as exc:
        return {}, [f"UNKNOWN: {boundary} is unreadable: {exc}"]

    try:
        node_data = next(n for n in data["nodes"] if n.get("node") == node)
    except (KeyError, TypeError, StopIteration):
        return {}, [f"UNKNOWN: no {node} node in {boundary}"]

    ages: dict = {}
    for channel in CHANNELS:
        reading = node_data.get(channel) or {}
        receipt = reading.get("consumer_receipt_epoch_s")
        if not isinstance(receipt, (int, float)) or isinstance(receipt, bool):
            ages[channel] = None
        else:
            ages[channel] = float(receipt)
    return ages, []


def evaluate(boundary: Path, now: float | None = None,
             max_age: float = MAX_AGE_S) -> tuple[int, list]:
    """Return (exit code, lines) for the Note3 body-app stream's freshness."""
    now = time.time() if now is None else now
    boundary = Path(boundary)
    ages, reasons = receipt_ages(boundary)
    if reasons:
        return 3, reasons

    known = {c: age for c, age in ages.items() if age is not None}
    if not known:
        return 3, [
            "UNKNOWN: no consumer_receipt_epoch_s for "
            + " or ".join(CHANNELS)
            + f" in {boundary}; the app has never delivered a receipt"
        ]

    worst_channel = max(known, key=lambda c: now - known[c])
    worst_age = now - known[worst_channel]
    when = _iso(known[worst_channel])
    other = {c: round(now - a, 1) for c, a in known.items() if c != worst_channel}
    line = (f"{worst_channel} receipt {worst_age / 86400:.1f} days old "
            f"({int(worst_age)} s, delivered {when})")
    if other:
        line += "; " + ", ".join(f"{c} {age:.0f}s" for c, age in sorted(other.items()))

    if worst_age > max_age:
        return 2, [f"RED: {line}, bound {int(max_age)}s. The body app stopped delivering "
                   f"its own perception stream; a fresh adb sampler row is a different path and "
                   f"does not answer for it. Resolver senses: check the app's cursor state in "
                   f"{boundary} and whether the app is installed, enabled and foregroundable."]
    return 0, [f"GREEN: {line}, bound {int(max_age)}s"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", required=True, type=Path,
                        help="the site home holding body/space.json")
    parser.add_argument("--state", type=Path,
                        help="write this JSON result to this path as well")
    parser.add_argument("--max-age", type=float, default=MAX_AGE_S,
                        help="seconds a body-app receipt may stand before it is silent")
    args = parser.parse_args(argv)

    code, lines = evaluate(args.home / "body" / "space.json", time.time(), args.max_age)
    print("\n".join(lines))
    if args.state:
        payload = {"state": {0: "GREEN", 2: "RED", 3: "UNKNOWN"}[code],
                   "checked_at": time.time(),
                   "boundary": str(args.home / "body" / "space.json"),
                   "lines": lines}
        path = Path(args.state)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
    return code


if __name__ == "__main__":
    sys.exit(main())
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

On a RED verdict the line also names the host-side delivery chain's load
state (``android-body-usb`` and peers, read live from systemctl): observed
2026-12-16, the keeper had been masked since 2026-12-10 while this duty
correctly named only the silence — a resolver still had to join the two
facts by hand. The keeper read qualifies the RED; it never changes the
verdict, and an unreadable systemctl is named as unobserved, not skipped.

The RED verdict also names, from the same boundary file alone, the observations
that separate "the app is alive but not delivering" from "the app stopped long
ago": a frozen cursor (the server stopped advancing the app's sequence) and the
freshness of the durable node-state record, whose staleness is UNKNOWN rather
than a claimed OFF.

Exit codes: 0 GREEN, 2 RED, 3 UNKNOWN.  The duty runner maps these to the
same words; a crash of this script is exit 1 and ages the signal UNKNOWN.
"""
from __future__ import annotations

import argparse
import json
import subprocess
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


def node_observations(boundary: Path, node: str = NODE) -> tuple[dict, list]:
    """Return (observations, reasons) for one node in the body boundary file.

    The observations a RED verdict can name without leaving the boundary file:
    the frozen cursor, the last sample the app itself delivered, and the durable
    node-state record the host last published.  They are the difference between
    "the app is alive but not delivering" and "the app stopped long ago", which
    a reader cannot tell from a receipt age alone.
    """
    try:
        data = json.loads(boundary.read_text(encoding="utf-8"))
        node_data = next(n for n in data["nodes"] if n.get("node") == node)
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return {}, [f"UNKNOWN: {boundary} does not name {node}; no observation to report"]
    if not isinstance(node_data, dict):
        return {}, [f"UNKNOWN: {boundary} has a malformed {node} node"]

    out: dict = {}
    cursor = node_data.get("cursor")
    out["cursor"] = cursor if isinstance(cursor, int) else None
    delivery = node_data.get("channel_delivery")
    out["delivery"] = delivery if isinstance(delivery, dict) else None
    state = node_data.get("node_state")
    out["node_state"] = state if isinstance(state, dict) else None
    return out, []


def node_comments(boundary: Path, now: float, node: str = NODE) -> list:
    """Boundary-file observations that qualify a RED verdict, in plain words.

    Two facts, each read from the same single boundary file:

    * a frozen cursor: the server stopped advancing the app's sequence. That is
      consistent with the app having stopped sending samples, but also with a
      session that sends nothing by design (collect-only) or a failed delivery
      path, so it is named as a frozen sequence, not as proof the app is dead; and
    * the durable node-state record the host last published (OFF/ON_*/UNKNOWN),
      which is only meaningful while it is fresh — a stale one is reported as
      UNKNOWN, never as a broken app, because no fresh observation supports it.
    """
    observations, _ = node_observations(boundary, node)
    comments = []

    delivery = observations.get("delivery") or {}
    cursor = observations.get("cursor")
    if delivery.get("reason") == "cursor-freeze" and isinstance(cursor, int):
        age = delivery.get("cursor_age_seconds")
        when = (f"{age / 86400:.1f} days ago" if isinstance(age, (int, float)) and age >= 0
                else "at an unknown time")
        comments.append(f"the cursor froze at {cursor}, {when}: the app's sequence "
                        "stopped advancing (a stopped app, a collect-only session or a "
                        "failed delivery path all fit)")

    state = observations.get("node_state") or {}
    status = str(state.get("status") or "")
    if status == "stale" or not isinstance(state.get("observed_at_epoch_s"), (int, float)):
        why = state.get("reason") or "node-state-stale"
        comments.append(f"its durable-state record is stale ({why}), so whether the app is "
                        "installed, enabled and collecting is UNKNOWN, not OFF")
    else:
        mode = str(state.get("mode") or "UNKNOWN")
        if mode in ("ON_COLLECT_ONLY", "ON_NOT_RUNNING"):
            comments.append(f"the last durable-state observation named {mode}")

    return comments


#: The host-side delivery chain whose load state a RED verdict names. The
#: USB keeper owns the ``adb reverse`` mapping the app uploads through;
#: masked on 2026-12-10, it stopped the stream while every neighbour read
#: fresh. ``unit-load-active`` owns the standing verdict on these units;
#: this read only qualifies a RED already decided by receipt age.
DELIVERY_UNITS = (
    "android-body-usb.service",
    "android-body-rendezvous.service",
    "android-body-perception.service",
    "mishe-note3-sampler.service",
)
STARTABLE = frozenset({"enabled", "static", "indirect", "linked", "generated"})


def _run_systemctl(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=15)


def delivery_diagnosis(run=_run_systemctl) -> str:
    """The delivery chain's unit-file states, for a RED line. Never raises.

    Reads ``list-unit-files`` (a masked unit is absent from ``list-units``,
    so the load lane alone cannot see it) and names each watched unit's
    state. An unreadable systemctl is named as unobserved: a diagnosis that
    silently vanished would read as a healthy chain.
    """
    try:
        result = run(["systemctl", "--user", "list-unit-files", "--plain",
                      "--no-legend", *DELIVERY_UNITS])
    except Exception:
        return "delivery chain unobserved (systemctl unreadable)"
    if result.returncode:
        return "delivery chain unobserved (systemctl failed)"
    states = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].endswith(".service"):
            states[fields[0]] = fields[1]
    if not states:
        return "delivery chain unobserved (no unit rows read)"
    parts = []
    for unit in DELIVERY_UNITS:
        state = states.get(unit, "missing")
        flag = "" if state in STARTABLE else " UNSTARTABLE"
        parts.append(f"{unit}={state}{flag}")
    return "delivery chain host-side: " + ", ".join(parts)


def evaluate(boundary: Path, now: float | None = None,
             max_age: float = MAX_AGE_S, run=_run_systemctl) -> tuple[int, list]:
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

    # A channel with no numeric receipt is UNKNOWN and is named, never a silent skip:
    # the remaining channel alone must not turn the boundary GREEN.
    missing = [c for c, a in ages.items() if a is None]
    unknown = [f"UNKNOWN: no consumer_receipt_epoch_s for {c} in {boundary}; "
               f"the {c} channel has never delivered a receipt" for c in missing]

    if worst_age > max_age:
        red = (f"RED: {line}, bound {int(max_age)}s. The body app stopped delivering its own "
               f"perception stream; a fresh adb sampler row is a different path and does not "
               f"answer for it.")
        comments = node_comments(boundary, now)
        if comments:
            red += " Also seen in the same boundary file: " + "; ".join(comments) + "."
        else:
            red += (" Resolver senses: check the app's cursor state in "
                    f"{boundary} and whether the app is installed, enabled and foregroundable.")
        red += " " + delivery_diagnosis(run) + "."
        return 2, [red, *unknown]
    if unknown:
        return 3, [*unknown, f"the channel that does report is fresh ({line}, bound {int(max_age)}s)"]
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
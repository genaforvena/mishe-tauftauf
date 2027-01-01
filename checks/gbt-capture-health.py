#!/usr/bin/env python3
"""Detector: the Bose capture path through gbt is healthy while the listener holds its FIFO.

Why this exists: gbt's row 4.5 fix lets the bridge re-select the capture profile when BlueZ
resets the card to a2dp-sink mid-session, with a bounded number of blind attempts. When those
attempts are exhausted (or a transient ``pactl`` failure strands the card), the bridge publishes
``capture_error`` (for example ``no_capture_source``) and ``capture_flowing: false`` in its
``stream-status`` while the listener's reader stays attached to the FIFO (the waiter keeps the
write end open, so there is no EOF and no listener restart). That is silent: the listener keeps
reading, nothing transcribes, and only a person reading the bridge journal would see it. This
duty observes the two files together and wakes the ``speaker`` mind within two 5-minute runs so
it can ask gbt's owner to act.

Readings:
  * the listener holds the bridge FIFO when ``audio-listener-status.json`` is fresh (<= 120 s),
    ``state`` is LISTENING and ``device`` is the bridge FIFO;
  * the bridge status (``~/.config/goluboytooth/stream-status``) is fresh (written <= 15 s ago,
    written as an epoch second) and names ``capture_flowing: true``, no ``capture_error`` and a
    capture (``headset-*``) ``card_profile``;
  * an unhealthy reading must persist across runs (>= 60 s) before it is RED, so the few seconds
    of a normal profile switch at session start are never a false alarm: the first sample is
    UNKNOWN ("observed ... confirming on next run") and the next sample is RED if it still holds.

When the listener is not holding the FIFO and is capturing on the camera (or SUSPENDED
while speaking/stopped) the Bose capture is not in play; the reading is GREEN only if the
bridge's fresh status also shows the speaker playable on its wideband A2DP profile.
2027-01-01 04:27-08:52Z: after a BlueZ reconnection race the card lost `a2dp-sink` and
only kept `headset-*`; the listener sat on the camera (no FIFO hold) so this check read
idle GREEN for 4.5 h while every spoken line played narrowband and only a mouth
`profile_why` row (written when someone finally spoke) showed it. So in the idle reading,
a fresh bridge status with `link: connected` and either `a2dp_sink_available: false` or a
non-`a2dp-sink` `card_profile` is a play-profile fault, RED after the same confirmation
window; a not-connected link (speaker off) or a stale/unreadable bridge status is not
this fault (gbt-speaker-usage judges the path and the link).
If the listener still has the
bridge FIFO as its selected device but is not LISTENING on it (state RESTARTING, a
spin that captures nothing), the Bose path is down even though the FIFO is not held:
that reads UNKNOWN on the first sample and RED after the confirmation window, naming
the bridge fault when its status is readable. (2026-12-24 14:51Z: the Bose
disconnected, the listener chose the fresh-status FIFO and spun in RESTARTING for ~2 h
while this check called the state "idle" GREEN.)

Exit status:
  0  GREEN (idle from the Bose mic with a playable A2DP profile, or held FIFO with healthy bridge capture)
  2  RED (FIFO held and capture unhealthy, or idle with the A2DP play profile lost, on two runs)
  3  UNKNOWN (listener or bridge status missing/stale/unreadable, or first unhealthy sample)

Usage: gbt-capture-health.py --home SITE_HOME [--bridge-status PATH] [--state PATH]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SIGNAL = "gbt-capture-health"
BRIDGE_STATUS = Path.home() / ".config" / "goluboytooth" / "stream-status"
DEFAULT_STATE = Path.home() / ".cache" / "gbt-capture-health.json"
LISTENER_FRESH_S = 120.0
BRIDGE_FRESH_S = 15.0
CONFIRM_S = 60.0


def _read_json(path: Path) -> dict | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def listener_status(site: Path, now: float) -> tuple[dict | None, str]:
    """The listener's fresh status document, or (None, why it cannot be judged)."""
    path = site / "spatial" / "work" / "household" / "audio-listener-status.json"
    doc = _read_json(path)
    if doc is None:
        return None, "listener status missing or unreadable"
    try:
        age = now - float(doc["t"])
    except (KeyError, TypeError, ValueError):
        return None, "listener status has no valid timestamp"
    if age > LISTENER_FRESH_S or age < -60:
        return None, "listener status is stale, so whether the FIFO is held is unknown"
    return doc, ""


def holds_fifo(doc: dict) -> bool:
    return (doc.get("state") == "LISTENING"
            and str(doc.get("device") or "").endswith("capture.fifo"))


def bridge_fault(doc: dict) -> str | None:
    """Why the bridge's capture reading is unhealthy, or None when it is healthy."""
    if doc.get("link") == "not-connected":
        return "link=not-connected"
    err = doc.get("capture_error")
    if err:
        return f"capture_error={err}"
    if doc.get("capture_flowing") is not True:
        return f"capture_flowing={doc.get('capture_flowing')!r}"
    profile = doc.get("card_profile")
    if not str(profile or "").startswith("headset-"):
        return f"card_profile={profile!r}"
    return None


def play_profile_fault(doc: dict) -> str | None:
    """Why the Bose speaker cannot play wideband, or None when it can (or is off)."""
    if doc.get("link") != "connected":
        return None  # speaker off/unreachable is gbt-speaker-usage's reading, not profile loss
    profile = str(doc.get("card_profile") or "")
    if doc.get("a2dp_sink_available") is False or not profile.startswith("a2dp-sink"):
        return (f"card_profile={profile!r}, "
                f"a2dp_sink_available={doc.get('a2dp_sink_available')!r}")
    return None


def _load_since(state: Path, kind: str = "capture") -> float | None:
    doc = _read_json(state)
    if doc is None:
        return None
    try:
        if str(doc.get("fault_kind") or "capture") != kind:
            return None
        return float(doc["unhealthy_since"])
    except (KeyError, TypeError, ValueError):
        return None


def _save_since(state: Path, since: float | None, kind: str = "capture") -> None:
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"unhealthy_since": since, "fault_kind": kind}),
                         encoding="utf-8")
    except OSError:
        pass


def measure(site: Path, bridge_status: Path, state: Path, now: float | None = None) -> dict:
    """One reading of bridge capture health, as a dict a test can assert on."""
    now = time.time() if now is None else now
    ldoc, why = listener_status(site, now)
    if ldoc is None:
        return {"verdict": UNKNOWN, "why": why}
    if not holds_fifo(ldoc):
        lstate = ldoc.get("state")
        device = str(ldoc.get("device") or "")
        if lstate != "SUSPENDED" and device.endswith("capture.fifo"):
            # The listener selected the bridge FIFO but is not holding it (RESTARTING):
            # it captures nothing and is not on the camera either. Name the bridge fault
            # when its status is readable; the outage is unhealthy either way.
            bdoc = _read_json(bridge_status)
            fault = None
            if bdoc is not None:
                try:
                    bage = now - float(bdoc["written"])
                except (KeyError, TypeError, ValueError):
                    bage = None
                if bage is not None and -60 <= bage <= BRIDGE_FRESH_S:
                    fault = bridge_fault(bdoc)
            reason = (f"listener selected the bridge FIFO but is not capturing on it "
                      f"(state {lstate}, device {device})")
            if fault:
                reason += f"; bridge: {fault}"
            since = _load_since(state)
            if since is None:
                _save_since(state, now)
                return {"verdict": UNKNOWN, "held": False, "fault": fault or "fifo_not_held",
                        "why": f"first unhealthy sample ({reason}); confirming on the next run"}
            if now - since < CONFIRM_S:
                return {"verdict": UNKNOWN, "held": False, "fault": fault or "fifo_not_held",
                        "why": f"unhealthy sample ({reason}) still inside the confirmation window"}
            return {"verdict": RED, "held": False, "fault": fault or "fifo_not_held",
                    "why": f"{reason} since {time.strftime('%H:%M:%SZ', time.gmtime(since))}"}
        # Idle from the Bose mic: the speaker itself should still be playable wideband.
        bdoc = _read_json(bridge_status)
        play_fault = None
        if bdoc is not None:
            try:
                bage = now - float(bdoc["written"])
            except (KeyError, TypeError, ValueError):
                bage = None
            if bage is not None and -60 <= bage <= BRIDGE_FRESH_S:
                play_fault = play_profile_fault(bdoc)
        if play_fault:
            reason = (f"listener is not capturing on the Bose (state {lstate}, device {device}) "
                      f"but the bridge reports {play_fault}")
            since = _load_since(state, "play")
            if since is None:
                _save_since(state, now, "play")
                return {"verdict": UNKNOWN, "held": False, "fault": play_fault,
                        "why": f"first unhealthy sample ({reason}); confirming on the next run"}
            if now - since < CONFIRM_S:
                return {"verdict": UNKNOWN, "held": False, "fault": play_fault,
                        "why": f"unhealthy sample ({reason}) still inside the confirmation window"}
            return {"verdict": RED, "held": False, "fault": play_fault,
                    "why": f"{reason} since {time.strftime('%H:%M:%SZ', time.gmtime(since))}"}
        _save_since(state, None, "play")
        _save_since(state, None)
        return {"verdict": GREEN, "held": False,
                "why": f"listener is not holding the bridge FIFO "
                       f"(state {lstate}, device {device})"}
    bdoc = _read_json(bridge_status)
    if bdoc is None:
        return {"verdict": UNKNOWN, "held": True,
                "why": "bridge stream-status missing or unreadable while the listener holds the FIFO"}
    try:
        age = now - float(bdoc["written"])
    except (KeyError, TypeError, ValueError):
        return {"verdict": UNKNOWN, "held": True,
                "why": "bridge stream-status has no valid timestamp"}
    if age > BRIDGE_FRESH_S or age < -60:
        return {"verdict": UNKNOWN, "held": True,
                "why": "bridge stream-status is stale while the listener holds the FIFO"}
    fault = bridge_fault(bdoc)
    if fault is None:
        _save_since(state, None)
        return {"verdict": GREEN, "held": True, "sink": bdoc.get("capture_device"),
                "why": f"bridge capture is flowing on {bdoc.get('card_profile')}"}
    since = _load_since(state)
    if since is None:
        _save_since(state, now)
        return {"verdict": UNKNOWN, "held": True, "fault": fault,
                "why": f"first unhealthy sample ({fault}) while the listener holds the FIFO; "
                       "confirming on the next run"}
    if now - since < CONFIRM_S:
        return {"verdict": UNKNOWN, "held": True, "fault": fault,
                "why": f"unhealthy sample ({fault}) still inside the confirmation window"}
    return {"verdict": RED, "held": True, "fault": fault,
            "why": f"listener holds the bridge FIFO but bridge capture is unhealthy since "
                   f"{time.strftime('%H:%M:%SZ', time.gmtime(since))}: {fault} "
                   f"(card_profile {bdoc.get('card_profile')!r}, "
                   f"capture_flowing {bdoc.get('capture_flowing')!r})"}


def publish(home: Path, reading: dict, now: float) -> None:
    """Record the reading as the ``gbt-capture-health`` signal in this plant's home."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf import signal_store

    signal_store.register(home, SIGNAL, max_age=1200.0, subscribers=("speaker",),
                          wake_on="state", now=now)
    reason = reading.get("why", "")
    source = "checks/gbt-capture-health.py"
    if reading["verdict"] == GREEN:
        signal_store.observe(home, SIGNAL, "GREEN", now=now, source=source, reason=reason)
    elif reading["verdict"] == UNKNOWN:
        signal_store.observe_unknown(home, SIGNAL, now=now, source=source,
                                     reason=reason or "unknown")
        signal_store.refresh(home, SIGNAL, now=now)
    else:
        signal_store.observe(home, SIGNAL, "RED", now=now, source=source, reason=reason)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, default=None, help="site home; defaults to MISHE_SEED_HOME")
    p.add_argument("--bridge-status", type=Path, default=BRIDGE_STATUS)
    p.add_argument("--state", type=Path, default=DEFAULT_STATE)
    args = p.parse_args(argv)

    raw = args.home or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFAUF_HOME")
    if not raw:
        print("UNKNOWN gbt-capture-health: no site home", file=sys.stderr)
        return UNKNOWN
    home = Path(raw)
    now = time.time()
    reading = measure(home, args.bridge_status, args.state, now=now)
    word = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[reading["verdict"]]
    detail = reading.get("why") or f"bridge capture health {word}"
    print(f"{word} {SIGNAL}: {detail}")
    try:
        publish(home, reading, now)
    except Exception as exc:  # noqa: BLE001 - a signal write failure must not change our verdict
        print(f"signal write failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    return reading["verdict"]


if __name__ == "__main__":
    sys.exit(main())

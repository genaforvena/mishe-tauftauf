#!/usr/bin/env python3
"""Detector: is the Bose speaker path actually carrying Mishe's audio, and is gbt's bridge misrouting?

Why this exists (Ilya, 2026-12-19): the speaker becomes Mishe's voice in the house and the
goluboytooth plant (gbt) is its transport. Ilya asked for the plant's *usage* to be collected so
gbt can analyse and fix its own faults. The link's own word (`link-status` = ``connected``) says
only that BlueZ has a link; it says nothing about whether audio reaches the speaker. Measured
2026-12-19 11:29Z: ``goluboytooth-audio.service`` had run since 2026-12-17 04:33Z and its inner
``pw-play`` fed the S/PDIF default sink with zero links into ``bluez_output``; ``link-status`` read
``connected`` the whole time. So this check reads the *audio* path, not the link, and writes what
it measured into gbt's own site home as the ``speaker-usage`` signal: gbt's builder is its
subscriber, so a bridge that stops carrying audio wakes the plant that owns the bridge.

Two separate readings, both needed:

* ``route``: the inner ``pw-play`` of the audio service is linked to ``bluez_output.<addr>``.
  Read from ``pw-link -l`` (the actual graph) and ``pactl list short sink-inputs`` (stream -> sink
  id). A stream feeding any other sink is RED and names that sink: that is the 2026-12-19 defect.
  When ``link-status`` says the speaker link is ``not-connected`` the same RED says the link is
  down, because the speaker being off/unreachable is not a bridge misroute. That also holds when
  no ``pw-play`` is running at all (no sink for gbt-audio to play to): RED naming the disconnected
  link, not UNKNOWN.
* ``flow``: bytes that ``pw-play`` took in since the previous run, read from
  ``/proc/<pid>/io`` ``rchar`` (not ``wchar``: PipeWire moves audio through a memfd, so
  ``wchar`` stays near zero while the player consumes audio). Silence counts: the hub plays a
  silent stream on purpose (gbt row 3.1), so a healthy path consumes ~192 KB/s even when
  nothing is said. A path that is routed but consumes nothing is RED; it is the only way to
  tell "fed" from "silent".

Exit status:
  0  routed and writing (GREEN)
  2  misrouted, routed but not writing, or the speaker link not-connected (RED); the reason
     names which and where
  3  the speaker, its address, the audio service or its inner player cannot be read (UNKNOWN),
     except that a not-connected link with no pw-play player is RED; never GREEN, and never
     written as a GREEN reading

The reading goes to ``--sibling-home`` (gbt's site home) when it is given and exists. Without it
the check still measures and prints; it writes no sibling state.

Usage: gbt-speaker-usage.py [--sibling-home PATH] [--state PATH] [--devices PATH] [--link-status PATH]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SIGNAL = "speaker-usage"


def _household_text():
    """The approved link-status boundary, or None when it cannot be loaded (fail closed)."""
    path = Path(__file__).resolve().parents[1] / "tools" / "household_text.py"
    try:
        spec = importlib.util.spec_from_file_location("household_text", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError, AttributeError):
        return None


# Silence is played at 48 kHz stereo s16 = 192000 B/s; a path below a tenth of that for a whole
# period is not "quiet", it is not being drained. The receiver holds 5 s, so one period of a
# slow drain must still move this much.
MIN_BYTES_PER_S = 19200
# The default state file remembers the previous rchar so a rate can be computed across runs.
DEFAULT_STATE = Path.home() / ".cache" / "gbt-speaker-usage.json"


def _run(argv: list[str], timeout: float = 10) -> str | None:
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def speaker_address(devices: Path) -> str | None:
    """The bonded speaker's address from gbt's devices file, or None when unreadable."""
    try:
        data = json.loads(devices.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    speaker = data.get("speaker") if isinstance(data, dict) else None
    address = speaker.get("address") if isinstance(speaker, dict) else None
    return address if isinstance(address, str) and address else None


def sink_name(address: str) -> str:
    """The PipeWire sink name for an address, the form ``pactl``/``pw-play`` use.

    PipeWire keeps the address's own hex case (``bluez_output.28_11_A5_B8_9E_A2.1`` on this
    host), so the name is built with the separators replaced and the case left alone; callers
    compare names case-insensitively instead of guessing one convention.
    """
    return "bluez_output." + address.replace(":", "_")


def same_sink(actual: str | None, want: str) -> bool:
    """True when a sink name denotes the wanted speaker, ignoring case and profile suffix.

    PipeWire names the speaker's sink ``bluez_output.<address>.<profile>`` (``.1`` for a2dp on
    this host), while the address alone gives ``bluez_output.<address>``. ``gbt-audio`` matches
    the same way (``"$want"|"$want".*``), so a profile change does not look like a wrong route.
    """
    if not actual:
        return False
    actual, want = actual.lower(), want.lower()
    return actual == want or actual.startswith(want + ".")


def stream_sink() -> str | None:
    """The sink name the player process feeds, or None when its links cannot be read.

    ``pw-link -l`` prints every link in both directions: a header line names one port, and the
    ``|<-`` / ``|->`` lines under it name the peer. So a link exists when either side is
    ``pw-play:output_*`` and the other is a sink's ``playback_*``. The name is returned as the
    graph spells it: a misroute to the S/PDIF default sink must be visible, not read as "no sink".
    """
    links = _run(["pw-link", "-l"])
    if links is None:
        return None
    header = ""
    for line in links.splitlines():
        if line.startswith(" "):
            stripped = line.strip()
            if stripped.startswith(("|<-", "|->")) and header:
                peer = stripped[3:].strip()
                player = next((p for p in (header, peer) if p.startswith("pw-play:output_")), None)
                sink = next((p for p in (header, peer) if ":playback_" in p), None)
                if player and sink:
                    return sink.split(":")[0]
        else:
            header = line.strip()
    return None


def player_pid(service: str = "goluboytooth-audio.service") -> str | None:
    """The pid of the inner ``pw-play`` under the audio service, or None when absent."""
    try:
        out = subprocess.run(["systemctl", "--user", "show", service, "-p", "MainPID", "--value"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    main = out.stdout.strip() if out.returncode == 0 else ""
    if not main.isdigit() or main == "0":
        return None
    # The service runs a shell that starts pw-play; find the child by its command line.
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="ignore")
        except OSError:
            continue
        if "pw-play" in cmd and "bluez_output" in cmd:
            return entry.name
    return None


def consumed_bytes(pid: str) -> int | None:
    """Bytes the player has read since it started (``rchar``), or None when unreadable.

    ``wchar`` is not the measure: PipeWire moves audio through a memfd, so ``pw-play`` writes
    only ~375 B/s there while it consumes ~190 KB/s from its stdin pipe (measured 2026-12-19).
    ``rchar`` is the audio the player took, which is what "the speaker is being fed" means.
    """
    try:
        text = Path("/proc") / pid / "io"
        for line in text.read_text(errors="ignore").splitlines():
            if line.startswith("rchar:"):
                return int(line.split(":", 1)[1])
    except (OSError, ValueError):
        return None
    return None


def flow_rate(pid: str, state: Path, now: float) -> tuple[float | None, str]:
    """(bytes per second since the previous run, note), and store this run's counter.

    A missing or older state file cannot give a rate; it is UNKNOWN, never zero. The counter is
    stored on every run that can read it, so the next run has a baseline even when this one could
    not compute a rate.
    """
    total = consumed_bytes(pid)
    if total is None:
        return None, "the player's /proc/io cannot be read"
    rate, note = None, ""
    try:
        prev = json.loads(state.read_text(encoding="utf-8"))
        before, at = int(prev["rchar"]), float(prev["at"])
        if total < before:
            note = "the counter went backwards (the player restarted)"
        elif now <= at:
            note = "no time passed since the previous counter"
        else:
            rate = (total - before) / (now - at)
    except (OSError, ValueError, KeyError, TypeError):
        note = "no previous counter, so no rate yet"
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"rchar": total, "at": now}), encoding="utf-8")
    except OSError:
        pass
    return rate, note


def measure(*, devices: Path, link_status: Path, state: Path, now: float | None = None) -> dict:
    """One reading of the speaker path, as a dict a test can assert on."""
    now = time.time() if now is None else now
    address = speaker_address(devices)
    if address is None:
        return {"verdict": UNKNOWN, "why": "the speaker's address cannot be read from the devices file"}
    name = sink_name(address)
    pid = player_pid()
    if pid is None:
        try:
            link = link_status.read_text(encoding="utf-8").strip()
        except OSError:
            link = "unreadable"
        ht = _household_text()
        if ht is not None and ht.link_state(link) == ht.GBL_DISCONNECTED:
            return {
                "verdict": RED,
                "want": name,
                "link_status": link,
                "why": f"speaker link not connected (link-status={link}); "
                       "no pw-play because there is no speaker sink (gbt-audio waiting)",
            }
        return {"verdict": UNKNOWN,
                "why": "no pw-play for the speaker under the audio service",
                "want": name, "link_status": link}
    actual = stream_sink()
    if actual is None:
        return {"verdict": UNKNOWN, "why": "the player's links cannot be read"}
    rate, note = flow_rate(pid, state, now)
    try:
        link = link_status.read_text(encoding="utf-8").strip()
    except OSError:
        link = "unreadable"
    reading = {"verdict": GREEN, "sink": actual, "want": name, "pid": pid,
               "bytes_per_s": rate, "link_status": link}
    if not same_sink(actual, name):
        ht = _household_text()
        if ht is not None and ht.link_state(link) == ht.GBL_DISCONNECTED:
            # The 2026-12-25 repeated shape: the speaker is off/unreachable, pw-play falls back
            # to the default sink, and a bare route message would look like a bridge misroute.
            reading.update(verdict=RED,
                           why=f"speaker link not connected (link-status={link}); "
                               f"audio falls back to {actual}, not {name}")
        else:
            reading.update(verdict=RED, why=f"audio is routed to {actual}, not {name}")
        return reading
    if rate is None:
        reading.update(verdict=UNKNOWN, why=note)
        return reading
    if rate < MIN_BYTES_PER_S:
        reading.update(verdict=RED, why=f"routed to {name} but only {rate:.0f} B/s written")
        return reading
    return reading


def publish(sibling_home: Path, reading: dict, now: float) -> None:
    """Write the reading into gbt's own site home as the ``speaker-usage`` signal.

    The signal is registered here because gbt has no other producer for it: ``observe`` refuses a
    name that is not registered, so a first run would otherwise fail and the plant would never
    learn the bridge is misrouting. ``builder`` subscribes because it owns the bridge code;
    ``wake_on="state"`` means a healthy path repeating every period wakes nobody, while a misroute
    or a stall is one condition to act on.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf import signal_store

    signal_store.register(sibling_home, SIGNAL, max_age=900.0, subscribers=("builder",),
                          wake_on="state", now=now)
    reason = reading.get("why", "")
    source = "mishe/gbt-speaker-usage"
    if reading["verdict"] == GREEN:
        detail = (f"audio reaches {reading['sink']} at {reading['bytes_per_s']:.0f} B/s; "
                  f"link {reading['link_status']}")
        signal_store.observe(sibling_home, SIGNAL, "GREEN", now=now, source=source, reason=detail)
    elif reading["verdict"] == UNKNOWN:
        signal_store.observe_unknown(sibling_home, SIGNAL, now=now, source=source,
                                     reason=reason or "unknown")
        signal_store.refresh(sibling_home, SIGNAL, now=now)
    else:
        signal_store.observe(sibling_home, SIGNAL, "RED", now=now, source=source, reason=reason)


def gbt_home(unit_dir: Path | None = None) -> Path | None:
    """gbt's site home from this host's plant registry, or None when it is not bound.

    The duty manifest has no placeholder for a sibling's home, and a hardcoded path would rot when
    the plant moves; the registry is the same source ``fleet_budget.sibling_homes`` trusts. An
    unreadable registry means "not bound", never a guessed path.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    try:
        from mishe_tauftauf import plant_lock
        plants = plant_lock.registry(unit_dir or Path.home() / ".config" / "systemd" / "user")
    except Exception:  # noqa: BLE001 - an unreadable registry is "not bound", never a guess
        return None
    home = (plants.get("gbt") or {}).get("home") if isinstance(plants.get("gbt"), dict) else None
    return Path(home) if isinstance(home, str) and home else None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--devices", type=Path, default=Path.home() / ".config" / "goluboytooth" / "devices.json")
    p.add_argument("--link-status", type=Path,
                   default=Path.home() / ".config" / "goluboytooth" / "link-status")
    p.add_argument("--state", type=Path, default=DEFAULT_STATE)
    p.add_argument("--sibling-home", type=Path, default=None,
                   help="gbt's site home; defaults to the plant registry's binding")
    args = p.parse_args(argv)
    now = time.time()
    reading = measure(devices=args.devices, link_status=args.link_status, state=args.state, now=now)
    verdict = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[reading["verdict"]]
    detail = reading.get("why") or f"audio reaches {reading.get('sink')}"
    print(f"{verdict} {SIGNAL}: {detail}")
    sibling = args.sibling_home if args.sibling_home is not None else gbt_home()
    if sibling is not None and sibling.is_dir():
        try:
            publish(sibling, reading, now)
        except Exception as exc:  # noqa: BLE001 - a sibling write failure must not change our verdict
            print(f"sibling write failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    return reading["verdict"]


if __name__ == "__main__":
    sys.exit(main())

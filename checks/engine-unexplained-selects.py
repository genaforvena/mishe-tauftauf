#!/usr/bin/env python3
"""Detector: expired open selects whose wake wrote no later row at all.

``engine_router.unexplained_opens`` lists them; ``mishe engine router unexplained``
prints them. Nothing keyed on outcome rows can see a wake that died before writing
one (2026-12-13: 96 of 100 expired selects had no later row; every detector —
``wake-waste``, ``route-burn``, ``wake-preselect-wait`` — keys on outcomes). This
check makes that list a signal: RED while any unexplained expired select is in the
bounded ledger tail, GREEN when none is, UNKNOWN when the ledger or routes cannot
be read.

Mirrors ``unexplained_opens`` with the same semantics: a select is explained by any
later row of its wake (retry select, fallback, late outcome); expiry is the select's
own ``ceiling_s`` when present, else the site horizon, plus 120 s grace. Bounded to
the newest 2,000 ledger rows, the same tail the router scans: an expired select
older than that tail is out of the observation window, not explained.
When a host-stopping event on record happened while a reported select's attempt could
still have been running, the event explains it: the wake was SIGTERMed/SIGKILLed with
everything else, so no outcome row could ever appear. Two event kinds are recorded:
containment trips (``/var/lib/mishe-containment/tripped-*.json``) and host reboots
(the previous boot's journal end and the current boot's kernel start, both read from
``journalctl --list-boots``); a third is read from the wake unit's own journal: a
``start operation timed out`` line inside the select's attempt window is systemd's
``TimeoutStartSec`` kill. An explained select is not counted RED (it still cannot be
distinguished from one more wake killed in the same sweep, but the cause is
known); the line names the event and any unexplained selects (2026-12-13: the
02:05:21Z trip explains all four reported wakes; the 14:55:56Z reboot explains the
steward/genome/senses/pub wakes whose selects opened 14:45–14:54Z and whose units
died SIGTERM at the shutdown).

Exit: 0 GREEN, 2 RED, 3 UNKNOWN.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
LEDGER_RELATIVE = Path("engine/routing-ledger.jsonl")
ROUTES_RELATIVE = Path("engine/routes.json")
TAIL_ROWS = 2000
GRACE_S = 120.0
DEFAULT_HORIZON_S = 4200.0
MAX_REPORTED = 5
CONTAINMENT_STATE = Path("/var/lib/mishe-containment")
LIST_BOOTS_CMD = ("journalctl", "--list-boots", "--no-pager")

#: How far past a select's bound a trip still explains it. The trip stops the plant at
#: once and the wake is SIGKILLed with it, but a kill is only observed when the unit
#: exits, and a killed process can spend a while unreapable (D-state under the same I/O
#: stall that tripped the guard). 2026-12-13: the 02:05:21Z trip killed the steward,
#: health, operator and genome wakes whose selects opened 01:51:55-02:00:07Z.
TRIP_SLACK_S = 600.0


def _trips(state: Path = CONTAINMENT_STATE) -> list:
    """(epoch seconds, reason) for every containment trip on record, newest first.

    The live latch (``tripped``) and each archived ``tripped-*.json`` are read; an
    unreadable or malformed record is skipped, never guessed. A missing directory
    is an empty list: this annotation is evidence, not a gate, and it never changes
    the exit code.
    """
    trips = []
    paths = [state / "tripped"] if (state / "tripped").is_file() else []
    try:
        paths += sorted(state.glob("tripped-*.json"))
    except OSError:
        pass
    for path in paths:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        at = _at_s(row.get("at")) if isinstance(row, dict) else None
        if at is not None:
            trips.append((at, str(row.get("reason") or "no reason recorded")))
    trips.sort(reverse=True)
    return trips


def _trip_reason(trips: list, opened_s: float, bound_s: float) -> tuple[str, str]:
    """(stamp, reason) for the containment trip that explains this select, or ('', '').

    A trip explains a select when it happened while that select's attempt could
    still have been running: after it opened and no later than its bound (the
    select's own ceiling or the site horizon) plus ``TRIP_SLACK_S``. The trip stops
    the plant and SIGKILLs the wake, so the wake writes no outcome row.
    """
    for at, reason in trips:
        if opened_s <= at <= opened_s + bound_s + GRACE_S + TRIP_SLACK_S:
            return datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), reason
    return "", ""


def _trip_note(trips: list, opened_s: float, bound_s: float) -> str:
    """The containment trip that explains this select as a parenthetical, or ''."""
    stamp, reason = _trip_reason(trips, opened_s, bound_s)
    return f" (killed by containment trip at {stamp}: {reason})" if stamp else ""


def _reboots(now_s: float, *, runner=subprocess.run) -> list:
    """Host reboot instants (epoch seconds), newest first, from the journal boot list.

    Each earlier boot's end is the shutdown that killed its wakes; the current
    boot's start is a reboot the running plant itself never witnessed ending, so
    it is included too. Unreadable or malformed output yields an empty list: this
    annotation is evidence, not a gate, and never changes a verdict on its own —
    an unexplained select stays RED when no reboot can be read.
    """
    try:
        done = runner(list(LIST_BOOTS_CMD), capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    stamp = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})")
    boots = []
    for line in done.stdout.splitlines():
        fields = line.split()
        # ` -1 <boot-id> Fri 2026-12-11 10:41:06 UTC Sun 2026-12-13 14:56:09 UTC`:
        # a leading boot index, then two date+time stamps (weekday and zone vary
        # with locale, so the stamps are matched, not indexed).
        if not fields or not fields[0].lstrip("-").isdigit():
            continue
        for date, tod in stamp.findall(line):
            at = _at_s(f"{date}T{tod}Z")
            if at is not None and at <= now_s:
                boots.append(at)
    return sorted(set(boots), reverse=True)


def _reboot_reason(reboots: list, opened_s: float, bound_s: float) -> str:
    """ISO stamp of the reboot that explains this select, or ''.

    Same window as a trip: after the select opened, no later than its bound plus
    ``TRIP_SLACK_S``. A reboot SIGTERMs every wake unit at shutdown, so the wake
    writes no outcome row; the next boot's kernel start is equally a reboot the
    select's attempt cannot have survived.
    """
    for at in reboots:
        if opened_s <= at <= opened_s + bound_s + GRACE_S + TRIP_SLACK_S:
            return datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return ""


def _reboot_note(reboots: list, opened_s: float, bound_s: float) -> str:
    stamp = _reboot_reason(reboots, opened_s, bound_s)
    return f" (killed by host reboot at {stamp})" if stamp else ""


UNIT_TIMEOUT_MARK = "start operation timed out"


def _run_journal(args):
    return subprocess.run(["journalctl", "--user", *args], capture_output=True, text=True,
                          errors="replace", timeout=30)


def _unit_timeout(role, opened_s: float, bound_s: float, *, run=None) -> str:
    """The unit TimeoutStartSec kill that explains this select, or ''.

    systemd kills a wake unit whose start exceeds ``TimeoutStartSec`` with SIGTERM
    (then SIGKILL), so the wake writes no outcome row: 2026-12-23 pub selected at
    17:19:23Z and the unit was terminated at 17:38:20Z, 95 min after its 16:03:19Z
    start. Only a timeout line inside the select's own window is attributed, so
    another unit's or another day's timeout is never borrowed. Missing, failing or
    unreadable journal evidence yields '' and the select stays RED.
    """
    if run is None or not isinstance(role, str) or not role or role == "?":
        return ""
    upper = opened_s + bound_s + GRACE_S + TRIP_SLACK_S
    unit = f"mishe-wake@{role}.service"
    try:
        done = run(["-u", unit, "--since", f"@{int(opened_s)}",
                    "--until", f"@{int(upper)}",
                    "-o", "short-unix", "--no-pager"])
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return ""
    if getattr(done, "returncode", 1) != 0:
        return ""
    for line in (getattr(done, "stdout", "") or "").splitlines():
        if UNIT_TIMEOUT_MARK not in line:
            continue
        try:
            when = float(line.split(None, 1)[0])
        except (ValueError, IndexError):
            continue
        if opened_s <= when <= upper:
            stamp = datetime.fromtimestamp(when, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            return f"unit {unit} TimeoutStartSec at {stamp}"
    return ""


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _at_s(value):
    """Epoch seconds for a ledger ``at`` stamp (ISO-8601), or None when unusable."""
    if _num(value):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _tail_rows(path: Path, max_rows: int) -> list:
    """The newest decoded ledger rows, read backwards by the shared literal boundary."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf.router_text import ledger_tail_events
    return ledger_tail_events(path, max_rows)


def evaluate(home: Path, now_s: float, *,
             containment_state: Path = CONTAINMENT_STATE, reboots: list | None = None,
             journal=None) -> tuple[int, str]:
    """(exit code, line) for expired unexplained selects in the ledger tail."""
    routes_path = home / ROUTES_RELATIVE
    ledger_path = home / LEDGER_RELATIVE
    try:
        routes = json.loads(routes_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return UNKNOWN, (f"engine-unexplained-selects: routes unreadable "
                         f"({type(exc).__name__}: {exc}); UNKNOWN")
    horizon = routes.get("hard_timeout_s") if isinstance(routes, dict) else None
    if not _num(horizon) or not horizon > 0:
        horizon = DEFAULT_HORIZON_S
    try:
        rows = _tail_rows(ledger_path, TAIL_ROWS)
    except (OSError, ValueError, ImportError) as exc:
        return UNKNOWN, (f"engine-unexplained-selects: ledger unreadable "
                         f"({type(exc).__name__}: {exc}); UNKNOWN")
    latest_row_at: dict = {}
    opens: dict = {}
    for event in rows:
        wake = event.get("wake")
        at = _at_s(event.get("at"))
        if not isinstance(wake, str) or at is None:
            continue
        latest_row_at[wake] = max(latest_row_at.get(wake, at), at)
        if event.get("event") == "select":
            opens[(wake, event.get("key"))] = (at, event.get("ceiling_s"), event.get("role"))
        elif event.get("event") in ("outcome", "fallback"):
            opens.pop((wake, event.get("key")), None)
    trips = _trips(containment_state)
    boot_stamps = _reboots(now_s) if reboots is None else reboots
    found = []
    explained = []
    for (wake, key), (at, ceiling_s, role) in opens.items():
        bound = ceiling_s if _num(ceiling_s) and ceiling_s > 0 else horizon
        if now_s - at <= bound + GRACE_S:
            continue
        if latest_row_at.get(wake, at) > at:
            continue
        stamp, reason = _trip_reason(trips, at, bound)
        if stamp:
            explained.append(f"{datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} "
                             f"role={role} wake={wake} by trip {stamp}")
            continue
        reboot_stamp = _reboot_reason(boot_stamps, at, bound)
        if reboot_stamp:
            explained.append(f"{datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} "
                             f"role={role} wake={wake} by host reboot {reboot_stamp}")
            continue
        timeout_reason = _unit_timeout(role, at, bound, run=journal)
        if timeout_reason:
            explained.append(f"{datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} "
                             f"role={role} wake={wake} by {timeout_reason}")
            continue
        found.append((at, role, key, wake, bound))
    found.sort(key=lambda row: row[0], reverse=True)
    if not found:
        line = (f"engine-unexplained-selects: GREEN no expired open select in the newest "
                f"{TAIL_ROWS} ledger rows lacks a later wake row")
        if explained:
            line += f"; {len(explained)} explained by a host-stopping event: " + "; ".join(explained)
        return GREEN, line
    shown = "; ".join(
        f"{datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} "
        f"role={role} key={key} wake={wake}{_trip_note(trips, at, bound)}{_reboot_note(boot_stamps, at, bound)}"
        for at, role, key, wake, bound in found[:MAX_REPORTED])
    return RED, (f"engine-unexplained-selects: RED {len(found)} expired open "
                 f"select(s) with no later wake row (wakes died with no outcome): {shown}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--now", type=float, default=None,
                        help="epoch seconds override, for tests")
    args = parser.parse_args(argv)
    now_s = args.now if args.now is not None else time.time()
    code, line = evaluate(args.home, now_s, journal=_run_journal)
    print(line, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Detector: no source the plant declares is forgotten while it is silent.

Ilya, 2026-12-10: nothing may be forgotten and abandoned like the Note3 body app
(its light and wifi_link_rssi stopped 2026-10-14, a duty went RED, and nobody
acted for 56 days; a person had to ask).

A *source* is a registered signal (a producer's reading) or a generated
``mishe-*`` unit.  For each, this check reports:

- silent: the source's last observation (``NAME.seen``) or, for a unit, its
  last journal activity is older than its bound (the registration's max_age;
  for a unit its timer cadence, or 24 h).  The detail file, being the
  producer's last output, may be newer and is named as evidence: the input is
  missing, not the producer.
- unanswered: a RED or UNKNOWN reading whose turn is older than three days with
  no unexpired disposition (signal-coverage owns the ordinary 2*max_age bound;
  this one is the three-day escalation).  A long-standing RED is a fault, not a
  fixture.
- operator: an unanswered source older than seven days; the operator is named
  once (the same cause text repeats, so it is one message per day, not a flood).
- site-only: a unit whose ExecStart runs a script under the site home (outside
  the repository), listed so such a source is not invisible.
- silent disposition: a live disposition answers the *reading*, not the silence.
  The cause stays RED (this check is often the sole RED for a missing input —
  signal-coverage suppresses its own bound for dispositioned names), but the
  cause names the disposition kind, owner and recheck so a waking mind does
  not re-action an already-owned hold. Only a disposition created after the
  last observation answers, matching `_dispositioned`'s turn test.
- never-woken: an enabled duty whose resolver role has no wake record.

Exit: 0 GREEN, 2 RED, 3 UNKNOWN (the registry is unreadable: coverage cannot be
judged, and a silence check must not guess).  Never GREEN for an unread source.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SELF = "silent-sources"
UNIT_PREFIX = "mishe-"
UNANSWERED_S = 3 * 24 * 3600
OPERATOR_S = 7 * 24 * 3600
UNIT_BOUND_S = 24 * 3600
SIDE_FILE_SUFFIXES = (".memory.json", "-cursors.json")
STAMP_SLACK_S = 60      # a stamp this much older than the reading was left alone, not missed
RESERVED_FILES = ("registry.json",)


def _read_json(path: Path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _age(now: float, epoch) -> float | None:
    return now - epoch if isinstance(epoch, (int, float)) else None


def _seen_at(sigdir: Path, name: str) -> float | None:
    try:
        return (sigdir / f"{name}.seen").stat().st_mtime
    except OSError:
        return None


def _detail_at(sigdir: Path, name: str) -> float | None:
    try:
        return (sigdir / f"{name}.detail").stat().st_mtime
    except OSError:
        return None


def _turn_at(sigdir: Path, home: Path, name: str, observed_at: float) -> float:
    """When the current reading turned; the reading itself when history is unreadable."""
    try:
        src = str(Path(__file__).resolve().parents[1] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import signal_store
        return signal_store.turn_at(home, name, observed_at, sigdir=sigdir)
    except Exception:  # noqa: BLE001 - no history is the stricter answer, never a mute
        return observed_at


def _dispositioned(home: Path, name: str, now: float, turn: float, *, reading=None, owners=()):
    """An unexpired answer for this reading, else None (a broken store is None)."""
    try:
        src = str(Path(__file__).resolve().parents[1] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from mishe_tauftauf import dispositions, owed
        answer = dispositions.active(home, name, now=now)
        if answer is not None and answer.get("created", 0) >= turn:
            return answer
        if answer is not None and reading is not None and answer.get("coverage") == "verdict":
            if owed.verdict_covered_record(home, name, reading, owners, now=now) is not None:
                return answer
        parked = dispositions.active(home, "parked:" + name, now=now)
        return parked if parked and parked.get("kind") == "parked" else None
    except Exception:  # noqa: BLE001 - a broken store must not hide a finding
        return None


def _silent_answer(home: Path, name: str, now: float, last_seen: float, sigdir: Path | None = None,
                   *, reading=None, owners=()):
    """Disposition answering a silent source, annotated on its cause, never suppressing it."""
    turn = _turn_at(sigdir, home, name, last_seen) if sigdir is not None else last_seen
    answer = _dispositioned(home, name, now, turn, reading=reading, owners=owners)
    if answer is None:
        return ""
    due = datetime.fromtimestamp(answer["recheck_at"], timezone.utc)
    return (f"; dispositioned {answer.get('kind')} by {answer.get('owner')} "
            f"until {due:%d %b %H:%MZ} — still silent")


def _failing_units(now: float):
    """(unit -> failure epoch, note).  The epoch is the unit's last journal entry before now."""
    binary = os.environ.get("MISHE_SYSTEMCTL_BIN", "systemctl")
    try:
        proc = subprocess.run([binary, "--user", "--failed", "--plain", "--no-legend", "--no-pager"],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, f"unit state unmeasured: {exc}"
    if proc.returncode != 0:
        return {}, f"unit state unmeasured: systemctl exit {proc.returncode}"
    out = {}
    for line in proc.stdout.splitlines():
        name = line.split()[0] if line.strip() else ""
        if name.startswith(UNIT_PREFIX):
            out[name] = _unit_last_activity(name, now)
    return out, None


def _unit_last_activity(unit: str, now: float) -> float | None:
    """Epoch of the unit's newest journal entry, or None when the journal is unreadable."""
    try:
        proc = subprocess.run(["journalctl", "--user", "--no-pager", "-o", "json", "-n", "1",
                               "--unit", unit, "--until", f"@{int(now)}"],
                              capture_output=True, text=True, errors="replace", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    line = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    try:
        row = json.loads(line)
        stamp = row.get("__REALTIME_TIMESTAMP")
        return int(stamp) / 1e6 if stamp is not None else None
    except (ValueError, TypeError):
        return None


def _unit_bound(unit: str) -> float:
    """A unit's bound: its timer cadence when triggered by one, else 24 h."""
    timer = unit.removesuffix(".service") + ".timer"
    try:
        proc = subprocess.run(["systemctl", "--user", "show", timer, "-p", "OnUnitActiveSec",
                               "-p", "OnCalendar", "-p", "OnActiveSec", "--value"],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return UNIT_BOUND_S
    if proc.returncode != 0 or not proc.stdout.strip():
        return UNIT_BOUND_S
    for raw in proc.stdout.split():
        if raw.endswith("s") and raw[:-1].isdigit():
            return max(float(raw[:-1]) * 3, 600.0)
        if raw.endswith("min") and raw[:-3].isdigit():
            return max(float(raw[:-3]) * 60 * 3, 600.0)
        if raw.endswith("h") and raw[:-1].isdigit():
            return max(float(raw[:-1]) * 3600 * 3, 600.0)
    return UNIT_BOUND_S


def _site_only_units(home: Path, repo: Path, unit_dir: Path):
    """(unit, script) for units whose ExecStart runs a script under the site home, outside the repo."""
    found = []
    try:
        units = sorted(unit_dir.glob(f"{UNIT_PREFIX}*.service"))
    except OSError:
        return found
    home, repo = home.resolve(), repo.resolve()
    for unit in units:
        if "@" in unit.name or ".d" in unit.name:
            continue
        try:
            text = unit.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if not line.startswith("ExecStart="):
                continue
            for token in line[len("ExecStart="):].split():
                if not token.startswith("/"):
                    continue
                path = Path(token)
                try:
                    inside_home = path.resolve().is_relative_to(home)
                    inside_repo = path.resolve().is_relative_to(repo)
                except OSError:
                    continue
                if inside_home and not inside_repo:
                    found.append((unit.name, str(path)))
    return found


def _resolver_never_woken(home: Path, repo: Path):
    """(duty, resolver) for duties whose resolver role has no wake record in this site."""
    duties = _read_json(Path(repo) / "duties.json")
    if not isinstance(duties, dict) or not isinstance(duties.get("duties"), list):
        return [], "duties.json unreadable: resolver coverage unmeasured"
    wakes = Path(home) / "wakes"
    try:
        names = os.listdir(wakes)
    except OSError:
        return [], f"wake records unreadable in {wakes}: resolver coverage unmeasured"
    woken = set()
    for name in names:
        if name.startswith("wake-") and name.endswith(".prompt.md"):
            role = name[len("wake-"):-len(".prompt.md")].rpartition("-")[0]
            if role:
                woken.add(role)
    never = []
    for duty in duties["duties"]:
        if not isinstance(duty, dict):
            continue
        resolver = duty.get("resolver")
        if isinstance(resolver, str) and resolver and resolver not in woken:
            never.append((str(duty.get("name")), resolver))
    return never, None


def run(home: Path, now: float, *, repo: Path | None = None, sigdir: Path | None = None,
        unit_dir: Path | None = None) -> tuple[int, dict]:
    repo = repo or Path(os.environ.get("MISHE_REPO") or Path(__file__).resolve().parent.parent)
    home = Path(home)
    sigdir = sigdir or home / "signals"
    unit_dir = unit_dir or Path.home() / ".config" / "systemd" / "user"
    registry = _read_json(sigdir / "registry.json")
    if not isinstance(registry, dict) or not registry:
        cause = "signals/registry.json unreadable: which sources exist cannot be judged"
        return UNKNOWN, {"verdict": "UNKNOWN", "cause": cause, "causes": [], "detail": cause}
    causes: list[str] = []
    identities: list[str] = []
    notes: list[str] = []
    counts = {"registered": len(registry), "silent": 0, "unanswered": 0, "operator": 0,
              "unreadable": 0, "ok": 0}

    for name, entry in sorted(registry.items()):
        if not isinstance(entry, dict):
            notes.append(f"{name}: registry entry is not an object")
            continue
        if name == SELF:
            continue  # this run recomputes its own verdict; a stale self is reported below
        max_age = entry.get("max_age")
        if not isinstance(max_age, (int, float)) or max_age <= 0:
            notes.append(f"{name}: registry entry without max_age")
            continue
        reading = _read_json(sigdir / f"{name}.json")
        subscribers = [o for o in entry.get("subscribers", []) if isinstance(o, str)]
        seen = _seen_at(sigdir, name)
        if seen is None:
            registered_at = entry.get("registered_at")
            if isinstance(registered_at, (int, float)) and now > registered_at + max_age:
                counts["silent"] += 1
                held = _silent_answer(home, name, now, registered_at,
                                      reading=reading, owners=subscribers)
                causes.append(f"silent: {name} never observed ({(now - registered_at) / 3600:.1f} h "
                              f"since registration, bound {max_age / 3600:.1f} h){held}")
                identities.append(f"silent:{name}")
            else:
                notes.append(f"{name}: never observed, inside grace")
            continue
        if now - seen > max_age:
            observed = (reading.get("observed_at") if isinstance(reading, dict) else None)
            observed = observed if isinstance(observed, (int, float)) else None
            # observe-unknown deliberately leaves NAME.seen alone (a failure is not fresh evidence),
            # so a producer declaring its input UNKNOWN reads older by the stamp than by its own
            # observed_at (household-phones: stamp 35 h, reading 10 h). The newer of the two is
            # when this source last said anything; naming only the stamp overstates the silence.
            last = max(seen, observed) if observed is not None else seen
            state = reading.get("state") if isinstance(reading, dict) else None
            value = reading.get("value") if isinstance(reading, dict) else None
            owners = ", ".join(subscribers) or "health"
            detail = _detail_at(sigdir, name)
            evidence = (f"; producer last wrote its detail {(now - detail) / 60:.0f} min ago, so the "
                        f"producer runs and the input is missing" if detail is not None
                        and now - detail < max_age else "")
            held = _silent_answer(home, name, now, last, sigdir,
                                  reading=reading, owners=subscribers)
            if now - last > max_age:
                counts["silent"] += 1
                stamp = (f"; its freshness stamp is {(now - seen) / 3600:.1f} h old because a "
                         f"declared-UNKNOWN observation leaves the stamp alone"
                         if last > seen + STAMP_SLACK_S else "")
                causes.append(f"silent: {name} last observed {(now - last) / 3600:.1f} h ago "
                              f"(bound {max_age / 3600:.1f} h), reading {value or state}, owner {owners}"
                              f"{evidence}{stamp}{held}")
                identities.append(f"silent:{name}")
            else:
                notes.append(f"{name}: its stamp is {(now - seen) / 3600:.1f} h old but its reading was "
                             f"observed {(now - last) / 3600:.1f} h ago; a declared-UNKNOWN observation "
                             f"leaves the stamp alone")
        value = reading.get("value") if isinstance(reading, dict) else None
        state = reading.get("state") if isinstance(reading, dict) else None
        observed_at = reading.get("observed_at") if isinstance(reading, dict) else None
        if (value in ("RED", "UNKNOWN") or state not in (None, "OK")) \
                and isinstance(observed_at, (int, float)):
            turn = _turn_at(sigdir, home, name, observed_at)
            age = now - turn
            owners = ", ".join(subscribers) or "health"
            answer = _dispositioned(home, name, now, turn, reading=reading, owners=subscribers)
            if age > UNANSWERED_S and answer is None:
                counts["unanswered"] += 1
                overdue = f"; {age / 86400:.1f} d unanswered, owner {owners}"
                if age > OPERATOR_S:
                    counts["operator"] += 1
                    overdue += " (escalate to the operator)"
                causes.append(f"unanswered: {name} has read {value or state} since "
                              f"{datetime.fromtimestamp(turn, timezone.utc):%Y-%m-%dT%H:%MZ}{overdue}")
                identities.append(f"unanswered:{name}:{int(turn)}")
            elif age > UNANSWERED_S and answer is not None:
                due = datetime.fromtimestamp(answer["recheck_at"], timezone.utc)
                notes.append(f"{name}: {value or state} dispositioned {answer.get('kind')} by "
                             f"{answer.get('owner')} until {due:%d %b %H:%MZ}")
            elif age > max(2 * max_age, 1800) and answer is None:
                # signal-coverage owns this bound (2*max_age, min 30 min) for every reading; repeating it
                # here would only double the same RED on the same signal. A disposition younger than
                # three days still answers the reading: saying "no disposition" over one is false
                # (disk-budget, 2026-12-14: answered until 14:44Z yet printed unanswered).
                notes.append(f"{name}: {value or state} for {age / 3600:.1f} h unanswered, "
                             f"no disposition (signal-coverage owns this bound)")
            continue
        if reading is None:
            # A fresh stamp over an unreadable reading is not evidence. The store
            # replaces NAME.json atomically, so a missing parse means a corrupt or
            # foreign file, and counting it ok would make the check GREEN over a
            # source whose state it cannot see.
            counts["unreadable"] += 1
            causes.append(f"unreadable: {name} stamped {(now - seen) / 60:.0f} min ago "
                          f"but its reading does not parse")
            identities.append(f"unreadable:{name}")
        else:
            counts["ok"] += 1

    failed, unit_note = _failing_units(now)
    if unit_note:
        notes.append(unit_note)
    for unit, since in sorted(failed.items()):
        age = (now - since) if since is not None else None
        if age is None:
            causes.append(f"silent: {unit} failed and its journal time is unreadable")
            identities.append(f"unit:{unit}")
        else:
            causes.append(f"silent: {unit} failed, last activity {age / 3600:.1f} h ago "
                          f"(bound {_unit_bound(unit) / 3600:.1f} h)")
            identities.append(f"unit:{unit}")

    site_only = _site_only_units(home, repo, unit_dir)
    never_woken, resolver_note = _resolver_never_woken(home, repo)
    if resolver_note:
        notes.append(resolver_note)
    for duty, resolver in never_woken:
        causes.append(f"never-woken: duty {duty} registers resolver {resolver}, which has no wake record "
                      f"in this site")
        identities.append(f"never-woken:{duty}:{resolver}")

    self_seen = _seen_at(sigdir, SELF)
    self_entry = registry.get(SELF)
    if isinstance(self_entry, dict) and self_seen is not None \
            and now - self_seen > (self_entry.get("max_age") or 0):
        causes.append(f"self stale: silent-sources stamp {(now - self_seen) / 60:.0f} min old")
        identities.append("self-stale")

    verdict = RED if causes else GREEN
    detail_lines = [
        f"registered: {counts['registered']}",
        f"ok: {counts['ok']}",
        f"silent: {counts['silent']}",
        f"unanswered: {counts['unanswered']}",
        f"unreadable: {counts['unreadable']}",
        f"operator-escalated: {counts['operator']}",
        "site-only units: " + ("; ".join(f"{u} runs {s}" for u, s in site_only) or "none"),
    ] + notes[:6]
    return verdict, {"verdict": {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[verdict],
                     "counts": counts, "causes": causes, "detail": "\n".join(detail_lines)}


def _event_digest(identities) -> str:
    import hashlib
    return hashlib.sha256("\n".join(sorted(set(identities))).encode("utf-8")).hexdigest()[:16]


def main(argv: list[str] | None = None) -> int:
    here = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", default=here, required=here is None, help="site home")
    parser.add_argument("--repo", default=None, help="repository checkout (default: this check's parent)")
    parser.add_argument("--unit-dir", default=None, help="systemd user unit directory")
    parser.add_argument("--now", type=float, default=None, help="test override for the epoch clock")
    args = parser.parse_args(argv)
    now = args.now if args.now is not None else time.time()
    repo = Path(args.repo) if args.repo else None
    unit_dir = Path(args.unit_dir) if args.unit_dir else None
    code, report = run(Path(args.home), now, repo=repo, unit_dir=unit_dir)
    print(f"silent-sources: {report['verdict']}"
          + (f": {report['causes'][0]}" if report.get("causes") else ""))
    for cause in report.get("causes", [])[1:]:
        print(f"  cause: {cause}")
    print(report.get("detail", report.get("cause", "")))
    return code


if __name__ == "__main__":
    sys.exit(main())

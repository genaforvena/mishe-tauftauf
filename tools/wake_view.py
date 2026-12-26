#!/usr/bin/env python3
"""Wake-time report: where engine wall time goes across retained wakes.

Companion to ``delivery_view.py`` (which measures checked-to-live time). This
reads the engine routing ledger's ``select`` / ``outcome`` events and pairs them
by wake id, so the wake half of the standing question is a retained view rather
than an ad-hoc script every wake rewrites.

Only outcomes count as finished wakes: a ``select`` with no ``outcome`` is a
wake still in flight, not a zero-length one. A duration is measured from the
*first* select for that wake (a fall-through retries candidates) to its outcome.
An outcome whose select is absent from the retained tail is UNKNOWN, never zero:
missing evidence stays missing. Outcome classes match ``checks/wake-waste.py``
(hard cap, no output, timeout, no yield) so the two detectors agree.

Output is plain text; ``--json`` emits the aggregate. UNKNOWN is printed when
the ledger is absent or the window holds no outcomes.

When ``decision-log/wake-gate.jsonl`` is readable, the report also splits the
finished wakes by trigger reason (again timer only, idle-initiative only, both,
other) with the yield result from each wake's end row, its same-dossier count
and its engine seconds, so a timer that mostly yields verified-unchanged work
is visible in the pane instead of only in an ad-hoc analysis. A missing start
or end row stays counted under ``missing``/``unknown``; without the gate ledger
the line reads UNKNOWN. The same ledger splits the header's expired-no-outcome
starts into gate-end ``skipped`` (e.g. "no routed model available": no engine
ran) and ``no end row`` (a lost wake); without the ledger the split reads
UNKNOWN instead of assuming all expired starts were killed.

When the ledger rows carry ``ceiling_s`` (the router records the hard cap when
it applies and the fixed deadline otherwise), the duration line also counts
attempts that ran more than five seconds past their own recorded ceiling, and
how many attempts had no ceiling to judge. The ceiling belongs to the attempt,
while the duration runs from the wake's first select, so a fall-through can
legitimately outrun one attempt's ceiling; read the count as evidence of
overruns to explain, never a verdict on its own.
"""
from __future__ import annotations

import argparse
import calendar
import json
import math
import os
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

DEFAULT_HOME = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME")
                    or ".mishe-tauftauf")
DEFAULT_WINDOW_S = 7 * 86400.0
#: Recording slack allowed over a recorded ceiling before an attempt is an overrun.
CAP_SLACK_S = 5.0
#: An open select past its own ceiling plus this grace is expired, not in flight.
#: Aligned with checks/engine-unexplained-selects.py (GRACE_S with the same bound).
EXPIRY_GRACE_S = 120.0
#: Horizon for an open select with no recorded ceiling (engine-unexplained-selects.py).
DEFAULT_HORIZON_S = 4200.0
LEDGER_TAIL_LINES = 40000
LEDGER_READ_BLOCK = 64 * 1024
#: The wake-gate ledger holds one start and one end row per wake (trigger, reasons,
#: same-dossier verdict, yield result). It is the source for the trigger breakdown.
GATE_LOG = "decision-log/wake-gate.jsonl"
REASON_LABELS = {"again_only": "again timer only", "idle_only": "idle-initiative only",
                 "both": "again timer + idle", "other": "other", "missing": "no start row"}


def _tail_lines(path: Path, limit: int) -> list[bytes] | None:
    """Lines of a log file's tail without reading it whole; None when unreadable."""
    try:
        with path.open("rb") as handle:
            position = handle.seek(0, os.SEEK_END)
            blocks = []
            newlines = 0
            while position and newlines <= limit:
                size = min(position, LEDGER_READ_BLOCK)
                position -= size
                handle.seek(position)
                block = handle.read(size)
                if len(block) != size:
                    return None
                blocks.append(block)
                newlines += block.count(b"\n")
        return b"".join(reversed(blocks)).splitlines()[-limit:]
    except OSError:
        return None


def load_gate(home: Path) -> dict[str, dict[str, dict]] | None:
    """Start and end rows by wake key from decision-log/wake-gate.jsonl, or None.

    A missing or unreadable ledger returns None so the trigger breakdown renders
    UNKNOWN rather than a clean zero; a torn line is skipped, not fatal.
    """
    path = Path(home) / GATE_LOG
    if not path.exists():
        return None
    raw = _tail_lines(path, LEDGER_TAIL_LINES)
    if raw is None:
        return None
    starts, ends = {}, {}
    for line in raw:
        try:
            row = json.loads(line.decode("utf-8"))
        except (UnicodeError, ValueError):
            continue
        if not isinstance(row, dict) or not isinstance(row.get("key"), str):
            continue
        kind = row.get("kind")
        if kind == "start":
            starts[row["key"]] = row
        elif kind == "end":
            ends[row["key"]] = row
    return {"starts": starts, "ends": ends}


def reason_class(start: dict | None) -> str:
    """Which intentions a wake carried: again timer, idle initiative, both, other, or missing."""
    if not isinstance(start, dict):
        return "missing"
    reasons = set(start.get("reasons") or [])
    again = "intention:again" in reasons
    idle = "intention:idle-initiative" in reasons
    return "both" if again and idle else "again_only" if again else "idle_only" if idle else "other"


def by_reason(rows: list[dict], starts: dict, ends: dict) -> dict[str, dict]:
    """Settled wake results per trigger-reason class.

    Results come from the wake-gate end row, not the engine outcome text: a wake
    can yield and still report verified (unchanged) work. A wake with no end row
    is counted under ``unknown`` and one with no start row under ``missing``,
    never dropped or guessed.
    """
    classes: dict[str, dict] = {}
    for row in rows:
        wake = row["wake"]
        start = starts.get(wake)
        end = ends.get(wake)
        name = reason_class(start)
        bucket = classes.setdefault(name, {"wakes": 0, "verified": 0, "changed": 0,
                                           "blocked": 0, "other": 0, "unknown": 0,
                                           "same_dossier": 0, "seconds": 0.0})
        bucket["wakes"] += 1
        if isinstance(start, dict) and start.get("same_dossier_as_last") is True:
            bucket["same_dossier"] += 1
        if row.get("duration_s") is not None:
            bucket["seconds"] += row["duration_s"]
        if not isinstance(end, dict):
            bucket["unknown"] += 1
        elif end.get("result") in ("verified", "changed", "blocked"):
            bucket[end["result"]] += 1
        else:
            bucket["other"] += 1
    return classes


def decode(line: str) -> dict | None:
    """One decoded ledger event, or None for a torn/malformed line."""
    try:
        ev = json.loads(line)
        at = calendar.timegm(time.strptime(ev["at"], "%Y-%m-%dT%H:%M:%SZ"))
        return {"event": ev["event"], "outcome": str(ev.get("outcome", "")),
                "reason": str(ev.get("reason", "")), "role": ev.get("role", "?"),
                "key": ev.get("key", "?"), "wake": str(ev.get("wake", "")), "at": at,
                "ceiling_s": ev.get("ceiling_s"), "cut": ev.get("cut")}
    except (ValueError, KeyError, TypeError):
        return None


def load_events(home: Path) -> list[dict] | None:
    """Decode the recent ledger lines without scanning older history."""
    ledger = Path(home) / "engine" / "routing-ledger.jsonl"
    try:
        with ledger.open("rb") as handle:
            position = handle.seek(0, os.SEEK_END)
            blocks = []
            newlines = 0
            # Count one extra newline to exclude a partial first line even
            # when the final line ends in a newline.
            while position and newlines <= LEDGER_TAIL_LINES:
                size = min(position, LEDGER_READ_BLOCK)
                position -= size
                handle.seek(position)
                block = handle.read(size)
                if len(block) != size:
                    return None
                blocks.append(block)
                newlines += block.count(b"\n")
        lines = b"".join(reversed(blocks)).splitlines()[-LEDGER_TAIL_LINES:]
        return [e for line in lines if (e := decode(line.decode("utf-8"))) is not None]
    except (OSError, UnicodeError):
        return None

def first_wake_starts(events: list[dict]) -> dict[str, float]:
    """First recorded select per wake, including wakes with no recorded outcome."""
    starts = {}
    for ev in events:
        wake, at = ev.get("wake"), ev.get("at")
        if ev.get("event") == "select" and wake and type(at) in (int, float):
            if wake not in starts or at < starts[wake]:
                starts[wake] = at
    return starts


def wake_intervals(events: list[dict]) -> list[tuple[float, float]]:
    """[select, outcome] spans for wakes whose ledger has both ends.

    A retained tail can begin mid-wake, so a wake without a select or outcome is
    absent, never a zero-length interval. The shared dispatch lock a wake holds
    runs from its first select to its outcome.
    """
    starts = first_wake_starts(events)
    ends = {}
    for ev in events:
        wake, at = ev.get("wake"), ev.get("at")
        if ev.get("event") == "outcome" and wake and type(at) in (int, float):
            if wake not in ends or at > ends[wake]:
                ends[wake] = at
    return [(at, ends[wake]) for wake, at in starts.items()
            if wake in ends and ends[wake] >= at]


def interval_coverage(intervals: list[tuple[float, float]], start: float, end: float) -> float | None:
    """Fraction of [start, end] inside at least one interval; None for a torn span."""
    if type(start) not in (int, float) or type(end) not in (int, float) or end <= start:
        return None
    merged = []
    for a, b in sorted((max(a, start), min(b, end)) for a, b in intervals if b > start and a < end):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return sum(b - a for a, b in merged) / (end - start)


def classify(outcome: str, reason: str, cut: str | None = None) -> str:
    """Cause class of a finished wake, aligned with checks/wake-waste.py:classify.

    The recorded ``cut`` kind is the bound that actually ended the run, so it decides the
    class first; the reason text is only the fallback for older rows and unknown future cut
    values. Deciding from the text alone mislabeled a cut whose wording mentioned another
    boundary (wake-waste made the same move). The pre-deadline silent stall is named apart
    from a generic timeout: the wrapper cuts a childless engine that has been quiet before
    its soft deadline, and a reader who sees only "timeout" cannot tell that boundary from a
    run that used its whole slot (2026-11-30 docs wake). The tool-wait cut and the
    context-overflow cut carry their own classes too: a live child outliving its grace is not
    a provider that went silent, and an oversized prompt is a different repair from a timeout.
    """
    cut_classes = {
        "hard_cap": "hard cap",
        "stall": "silent stall",
        "idle_gap": "no output",
        "first_output": "no first output",
        "tool_wait_grace": "tool wait past grace",
        "soft_deadline": "soft deadline",
    }
    if isinstance(cut, str) and cut in cut_classes:
        return cut_classes[cut]
    text = reason.lower()
    if "no first output" in text:
        return "no first output"
    if "hard cap" in text:
        return "hard cap"
    if "tool wait ran past" in text:
        return "tool wait past grace"
    if "no output" in text:
        return "no output"
    if "silent" in text and "deadline" in text:
        return "silent stall"
    if "context overflow" in text or "exceeds the available context" in text:
        return "context overflow"
    if outcome.startswith("timeout"):
        return "timeout"
    return "yielded" if outcome == "yielded" else "no yield"


def summarize(values: list[float], ceilings: list[float | None] | None = None) -> dict[str, float | int]:
    """Mean / nearest-rank p50,p90 / max over measured seconds; empty for no sample.

    With ``ceilings`` (one per value, None where the ledger has no ceiling_s) it
    also counts the attempts that ran past their own recorded ceiling plus five
    seconds of recording slack. An attempt without a ceiling is UNKNOWN and is
    never counted as an overrun: ceiling_unknown says how many those were.
    """
    if not values:
        return {}
    ordered = sorted(values)
    n = len(ordered)
    rank = lambda q: ordered[min(n - 1, math.ceil(n * q) - 1)]
    s = {"n": n, "mean": sum(ordered) / n, "p50": rank(0.5), "p90": rank(0.9),
         "max": ordered[-1]}
    if ceilings is not None:
        paired = [(v, c) for v, c in zip(values, ceilings) if c is not None]
        s["cap_overrun"] = sum(1 for v, c in paired if v > c + CAP_SLACK_S)
        s["cap_known"] = len(paired)
        s["ceiling_unknown"] = n - len(paired)
    return s


def evaluate(events: list[dict], now: float, window_s: float,
             gate: dict | None = None) -> dict:
    """Aggregate finished wakes whose outcome falls in the window.

    Selects are read from the whole retained tail: a wake that started just
    before the window still has a measured duration when its outcome is inside.
    """
    starts = first_wake_starts(events)
    outcomes = [ev for ev in events if ev["event"] == "outcome"
                and now - window_s <= ev["at"] <= now + 5]
    rows = []
    for ev in outcomes:
        start = starts.get(ev["wake"])
        duration = None if start is None or start > ev["at"] else ev["at"] - start
        rows.append({"wake": ev["wake"], "role": ev["role"], "key": ev["key"],
                     "at": ev["at"], "outcome": ev["outcome"], "reason": ev["reason"],
                     "class": classify(ev["outcome"], ev["reason"], ev.get("cut")),
                     "duration_s": duration,
                     "ceiling_s": ev.get("ceiling_s")})
    measured = [(r["duration_s"], r["ceiling_s"]) for r in rows if r["duration_s"] is not None]
    by_role: dict[str, list[float]] = defaultdict(list)
    by_key: dict[str, list[float]] = defaultdict(list)
    by_class: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        if r["duration_s"] is not None:
            by_role[r["role"]].append(r["duration_s"])
            by_key[r["key"]].append(r["duration_s"])
            by_class[r["class"]].append(r["duration_s"])
    finished = {ev["wake"] for ev in events if ev["event"] == "outcome"}
    # An open select is in flight only while its attempt can still be running: the
    # last select's own ceiling (or the site horizon when the row has none) plus the
    # same grace engine-unexplained-selects uses. Older opens are expired: the wake
    # wrote no outcome, e.g. killed by a containment trip or reboot.
    latest = {}
    for ev in events:
        if ev["event"] == "select" and ev.get("wake") in starts:
            wake = ev["wake"]
            if wake not in latest or ev["at"] >= latest[wake]["at"]:
                latest[wake] = ev
    in_flight = 0
    expired_keys = []
    for wake, at in starts.items():
        if wake in finished or not (now - window_s <= at <= now + 5):
            continue
        select = latest.get(wake)
        bound = select.get("ceiling_s") if select else None
        if (not isinstance(bound, (int, float)) or isinstance(bound, bool)
                or bound <= 0):
            bound = DEFAULT_HORIZON_S
        opened = select["at"] if select else at
        if now > opened + bound + EXPIRY_GRACE_S:
            expired_keys.append(wake)
        else:
            in_flight += 1
    expired_kinds = None
    if gate is not None:
        ends = gate.get("ends") or {}
        expired_kinds = {"skipped": 0, "no_end_row": 0, "other": 0}
        for wake in expired_keys:
            end = ends.get(wake)
            if not isinstance(end, dict):
                expired_kinds["no_end_row"] += 1
            elif end.get("state") == "skipped":
                expired_kinds["skipped"] += 1
            else:
                expired_kinds["other"] += 1
    return {"outcomes": len(rows),
            "durations": summarize([m[0] for m in measured], [m[1] for m in measured]),
            "unpaired": len(rows) - len(measured), "in_flight": in_flight,
            "expired_no_outcome": len(expired_keys),
            "expired_kinds": expired_kinds,
            "by_role": {k: summarize(v) for k, v in by_role.items()},
            "by_key": {k: summarize(v) for k, v in by_key.items()},
            "by_class": {k: summarize(v) for k, v in by_class.items()},
            "by_reason": (by_reason(rows, gate["starts"], gate["ends"])
                          if gate is not None else None),
            "rows": sorted(rows, key=lambda r: r["at"], reverse=True)}


def fmt_s(seconds: float | None) -> str:
    if seconds is None:
        return "UNKNOWN"
    return f"{int(seconds // 60)}m{int(seconds % 60):02d}s"


def routed_keys(home: Path) -> set[str] | None:
    """Candidate keys selectable by the live routes file, or None when it is unreadable."""
    try:
        routes = json.loads((Path(home) / "engine" / "routes.json").read_text())
        roles = routes["roles"]
        if not isinstance(roles, dict):
            return None
        return {f"{c['engine']}:{c['model']}:{c.get('account') or '-'}"
                for candidates in roles.values() if isinstance(candidates, list)
                for c in candidates if isinstance(c, dict)}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def render(home: Path, window_s: float, now: float,
           events: list[dict] | None = None, s: dict | None = None) -> str:
    if events is None:
        events = load_events(home)
    if events is None:
        return f"wake-view: UNKNOWN: no readable routing ledger under {home}/engine"
    if s is None:
        s = evaluate(events, now, window_s, gate=load_gate(home))
    if not s["outcomes"]:
        return "wake-view: UNKNOWN: no wake outcomes in window"
    routed = routed_keys(home)

    def mark(key: str) -> str:
        return " [not routed]" if routed is not None and key not in routed else ""

    stamp = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(now))
    d = s["durations"]
    expired_note = ""
    if s.get("expired_no_outcome"):
        kinds = s.get("expired_kinds")
        if kinds is None:
            expired_note = (f"; expired with no outcome {s['expired_no_outcome']} "
                            "(skipped/no-end split UNKNOWN: no readable wake-gate ledger)")
        else:
            parts = [f"{name.replace('_', ' ')} {count}"
                     for name, count in kinds.items() if count]
            expired_note = (f"; expired with no outcome {s['expired_no_outcome']} "
                            f"({', '.join(parts) or 'none classified'})")
    lines = [f"Wake-time report  {stamp}",
             f"window: last {int(window_s)} s of outcomes",
             f"finished wakes: {s['outcomes']}; durations measured {d.get('n', 0)}, "
             f"UNKNOWN {s['unpaired']}; in flight {s['in_flight']}" + expired_note]
    if d:
        lines.append(f"  wake duration  mean {fmt_s(d['mean'])}  p50 {fmt_s(d['p50'])}  "
                     f"p90 {fmt_s(d['p90'])}  max {fmt_s(d['max'])}  (n={d['n']})")
        if "cap_known" in d:
            lines.append(f"  past own ceiling (+{int(CAP_SLACK_S)}s): {d['cap_overrun']} of {d['cap_known']} "
                         f"with a recorded ceiling; UNKNOWN {d['ceiling_unknown']}")
    else:
        lines.append("  wake duration  UNKNOWN (no paired select/outcome in the retained ledger)")
    total_s = sum(v["mean"] * v["n"] for v in s["by_class"].values())

    def share(seconds: float) -> str:
        return f" {100 * seconds / total_s:.0f}%" if total_s else ""

    for label, field in (("wake-seconds by role", "by_role"), ("wake-seconds by outcome class", "by_class")):
        # Descending by seconds spent, not by wake count: a role or class that
        # spends the most engine time is the one a reader has to see first, even
        # when it ran few long wakes rather than many short ones.
        parts = [f"{k} {fmt_s(v['mean'] * v['n'])} total/{fmt_s(v['mean'])} mean/{fmt_s(v['max'])} max"
                 f" ({v['n']}){share(v['mean'] * v['n'])}"
                 for k, v in sorted(s[field].items(), key=lambda kv: -kv[1]["mean"] * kv[1]["n"])]
        lines.append(f"  {label}: " + (", ".join(parts) if parts else "UNKNOWN"))
    keys = sorted(s["by_key"].items(), key=lambda kv: -(kv[1]["mean"] * kv[1]["n"]))[:6]
    lines.append("  wake-seconds by candidate: " + (", ".join(
        f"{k} {fmt_s(v['mean'] * v['n'])} total ({v['n']}){mark(k)}{share(v['mean'] * v['n'])}"
        for k, v in keys) if keys else "UNKNOWN"))
    reasons = s.get("by_reason")
    if reasons is None:
        lines.append("  wake results by trigger: UNKNOWN (no readable wake-gate ledger)")
    else:
        parts = [f"{REASON_LABELS.get(k, k)} {v['wakes']} wakes "
                 f"(verified {v['verified']}, changed {v['changed']}, blocked {v['blocked']}, "
                 f"other {v['other']}, unknown {v['unknown']}; "
                 f"same dossier {v['same_dossier']}; {fmt_s(v['seconds'])})"
                 for k, v in sorted(reasons.items(), key=lambda kv: (-kv[1]["wakes"], kv[0]))]
        lines.append("  wake results by trigger: " + (", ".join(parts) if parts else "UNKNOWN"))
    longest = sorted((r for r in s["rows"] if r["duration_s"] is not None),
                     key=lambda r: -r["duration_s"])[:5]
    if longest:
        lines.append("  longest finished wakes: " + "; ".join(
            f"{fmt_s(r['duration_s'])} {r['role']} {r['class']} {r['key']}{mark(r['key'])}" for r in longest))
    return "\n".join(lines)


SITE_PATH = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME")
                 or ".mishe-tauftauf")
REDRAW_EVERY = 300  # seconds, matching the window command's sleep


def pin_dir():
    """The release `runtime/current` names under the site, or None when unreadable."""
    try:
        pin = (SITE_PATH / "runtime" / "current").resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return pin if pin.is_dir() else None


def loaded_release_root():
    """The site release this process was loaded from, or None for a checkout run."""
    releases = (SITE_PATH / "releases").resolve()
    try:
        rel = Path(__file__).resolve().relative_to(releases)
    except ValueError:
        return None
    parts = rel.parts
    if len(parts) >= 3 and parts[1] == "tools":
        return releases / parts[0]
    return None


def reload_files():
    """The files this copy must stay current with: the pin for a release copy,
    its own files for a checkout run (a manual run is never moved onto the pin)."""
    pin = pin_dir() if loaded_release_root() is not None else None
    if pin is not None:
        return (pin / "tools" / "wake_view.py",)
    return (Path(__file__).resolve(),)


def own_stamp():
    """Identity of the watched files; the watched paths are part of it so a pin
    move onto byte-identical copies still reads as a change."""
    files = reload_files()
    try:
        return (tuple(str(p) for p in files), tuple(p.stat().st_mtime_ns for p in files))
    except OSError:
        return None


def maybe_reexec(stamp):
    """Re-run the current copy when the pin moved, after the new copy proves it
    starts and stays up; otherwise keep drawing and retry on the next redraw.

    Same rule as tools/map_view.py: a stale pane must heal itself instead of
    waiting for a mind to respawn it. The exec chdirs to the release root first,
    so the pane's cwd names the code it runs."""
    files = reload_files()
    now = own_stamp()
    if now is None or stamp is None or now == stamp:
        return stamp
    main_file = files[0]
    try:
        compile(main_file.read_text(), str(main_file), "exec")
    except (OSError, SyntaxError, ValueError):
        return stamp
    try:
        # Started the way the exec starts it, with no arguments: the copy's stdout
        # is a pipe, so it prints one report and exits instead of entering the loop.
        probe = subprocess.run(
            [sys.executable, str(main_file)],
            capture_output=True, text=True, timeout=60, cwd=str(main_file.parent.parent))
    except (OSError, subprocess.SubprocessError):
        return stamp
    if probe.returncode not in (0, 3) or not (probe.stdout.strip() or probe.stderr.strip()):
        return stamp
    sys.stdout.flush()
    try:
        os.chdir(main_file.parent.parent)
    except OSError:
        return stamp
    os.execv(sys.executable, [sys.executable, str(main_file), *sys.argv[1:]])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--home", type=Path, default=DEFAULT_HOME)
    ap.add_argument("--window", type=float, default=DEFAULT_WINDOW_S)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--once", action="store_true", help="print one report and exit")
    a = ap.parse_args(argv)
    if a.once or a.json or not sys.stdout.isatty():
        return report(a)
    stamp = own_stamp()
    while True:
        stamp = maybe_reexec(stamp)
        sys.stdout.write("\x1b[2J\x1b[H" + render_report(a) + "\n")
        sys.stdout.flush()
        time.sleep(REDRAW_EVERY)


def report(a) -> int:
    events = load_events(a.home)
    if events is None:
        print("wake-view: UNKNOWN: no readable routing ledger", file=sys.stderr)
        return 3
    now = time.time()
    s = evaluate(events, now, a.window, gate=load_gate(a.home))
    if a.json:
        print(json.dumps({k: v for k, v in s.items() if k != "rows"}, sort_keys=True))
    else:
        print(render(a.home, a.window, now, events, s))
    return 0


def render_report(a) -> str:
    events = load_events(a.home)
    if events is None:
        return f"wake-view: UNKNOWN: no readable routing ledger under {a.home}/engine"
    now = time.time()
    s = evaluate(events, now, a.window, gate=load_gate(a.home))
    return render(a.home, a.window, now, events, s)


if __name__ == "__main__":
    sys.exit(main())

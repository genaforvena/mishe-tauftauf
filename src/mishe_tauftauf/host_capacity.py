"""Independent host resource boundary and reversible optional-work admission.

Capacity is a measured resource state, never a claim that incidents are fixed.
This process runs outside the workload slice and never needs the chat locks.
"""
from __future__ import annotations

import argparse
import fcntl
import math
from pathlib import Path
import re
import time

from . import recovery_io as recovery


# The producer runs every 120s (duties.json "every": 120) and writes the guard row at the end of
# each tick, so the previous tick's guard is read ~120s old at the start of the next one.
# 120s keeps the unit inside the host containment start limit (3 starts per 300s); a 60s cadence
# gets 2 of every 5 starts rejected, and each rejection leaves the guard row older than the window.
# 180s tolerates one slightly late tick (120s cadence + slack) and no more. Widened from 90s only
# as far as the 120s cadence needs; genome's review of b7f740c8 asked for 180, not 240.
# 300s (raised 2026-12-14): 180 turned one skipped tick into a cascade. After a silent crash at
# 20:42:44Z the guard aged past 180s and the next healthy tick refused its own just-written guard,
# reading UNKNOWN; 831 of 871 UNKNOWN rows are that one-tick episode. One missed tick plus the
# next tick's own latency must stay inside the window, so 2*120 + slack. A guard older than that
# still fails closed, and the failed-unit signal covers a producer that stops running.
GUARD_MAX_AGE = 300


def decide(previous, observation, *, now, stable_seconds=120, max_gap=20, anon_reading=False):
    old = previous or {}
    row = {"version": 1, "checked_at": now, "max_age": 20,
           "observation": observation, "managed_units": old.get("managed_units", []),
           "pending_stops": old.get("pending_stops", {}),
           "pending_starts": old.get("pending_starts", {}),
           "clear_since": None, "oom_delta": 0, "scope": "resource capacity; not functional restoration",
           # Row-level window label: memory_full/io_full are the avg60 of the pressure `full` lines
           # (recovery_io.pressure, slice memory.pressure); memory_some is the slice's `some` line.
           # Readers of host-samples.jsonl need this without the source.
           "pressure_window": {"memory_full": "avg60 full", "memory_some": "avg60 some",
                               "io_full": "avg60 full"}}
    try:
        values = [observation[k] for k in ("memory_full", "io_full", "available_ratio", "current", "high", "max")]
        if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values):
            raise ValueError("invalid resource values")
        memory, io, available, current, high, maximum = values
        if not (0 < high < maximum and available <= 1 and memory <= 100 and io <= 100):
            raise ValueError("invalid resource bounds")
        count = observation["events"]["oom_kill"]
        if type(count) is not int or count < 0:
            raise ValueError("invalid OOM counter")
        before = old.get("observation") or {}
        row["oom_delta"] = max(0, count - before.get("events", {}).get("oom_kill", count))
        # Near-max CRITICAL depends on the reading. The raw cgroup current includes reclaimable cache, so
        # near max alone is not a stall: it needs memory pressure (avg60 full >= 5). The anon reading (genome,
        # 2026-11-15) is anon itself, so near max alone stays CRITICAL: anon at memory.max is the 2026-11-01 blocker.
        near_max = current >= maximum * (.9 if anon_reading else .97)
        critical = memory >= 25 or available < .06 or row["oom_delta"] > 0 or (near_max and (anon_reading or memory >= 5))
        overloaded = critical or current >= high * .9 or available < .12 or memory >= 5 or io >= 40
        # Clear band 0.85*high: the steady working set of this slice sits at ~0.80-0.82*high,
        # so a 0.8 cut reset the stability timer on every ordinary sample (2026-11-01 flap).
        # Overload still re-holds at 0.9*high, leaving a 0.05*high band between clear and overload.
        clear = current < high * .85 and available >= .18 and memory < 1 and io < 10
        # In-band (0.85-0.9*high, not overloaded): a running clear timer is held, not reset, so a plateau
        # straddling the clear cut cannot latch LIMITED. A timer is only started by a sample below the cut.
        in_band = current < high * .9 and available >= .18 and memory < 1 and io < 10
        # max_gap bounds how stale the previous sample may be and still count toward the hold. The
        # producer timer runs every 120 s, so the production tick passes GUARD_MAX_AGE; a 20 s gap
        # would reset clear_since on every 120 s sample and LIMITED could never clear (2026-11-09).
        contiguous = 0 <= now - old.get("checked_at", now) <= max_gap
        since = old.get("clear_since") if contiguous else None
        if not overloaded:
            if since is not None and in_band:
                row["clear_since"] = since
            elif clear:
                row["clear_since"] = now
        held = old.get("resource_limited", old.get("limited", False)) and not (
            row["clear_since"] is not None and now - row["clear_since"] >= stable_seconds)
        limited = overloaded or held
        state = "CRITICAL" if critical else "LIMITED" if limited else "NORMAL"
    except (KeyError, TypeError, ValueError):
        state, limited = "UNKNOWN", True
    row.update(state=state, limited=limited, resource_limited=limited,
               slots=0 if state == "CRITICAL" else 1 if limited else 4,
               cooldown=30 if limited else 5, render_timeout=30)
    return row


def status(root, *, now=None):
    now = time.time() if now is None else now
    try:
        row = recovery.read_json(Path(root) / "host-capacity.json")
        if (not isinstance(row, dict) or row.get("version") != 1
                or row.get("state") not in {"NORMAL", "LIMITED", "CRITICAL", "UNKNOWN"}
                or type(row.get("limited")) is not bool
                or type(row.get("slots")) is not int or not 0 <= row["slots"] <= 4
                or type(row.get("checked_at")) not in (int, float)
                or not 0 <= now - row["checked_at"] <= 20
                or row.get("cooldown") not in (5, 30)
                or row.get("render_timeout") != 30
                or (row["state"] == "NORMAL" and (row["limited"] or row["slots"] != 4))
                or (row["state"] == "CRITICAL" and row["slots"] != 0)
                or (row["state"] in {"UNKNOWN", "LIMITED"} and (not row["limited"] or row["slots"] > 1))):
            raise ValueError("invalid or stale host capacity")
        return row
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"state": "UNKNOWN", "limited": True, "slots": 1, "cooldown": 30,
                "render_timeout": 30, "reason": str(exc)}


def _cgroup_pressure_field(path, name, line, field):
    try:
        rows = (Path(path) / f"{name}.pressure").read_text().splitlines()
        row = next(x for x in rows if x.startswith(f"{line} "))
        return dict(x.split("=", 1) for x in row.split()[1:])[field]
    except (OSError, ValueError, KeyError, StopIteration):
        return None


def cgroup_pressure(path, name, line="full"):
    """avg60 PSI of one cgroup v2 controller and one line ("full" or "some"), or None."""
    value = _cgroup_pressure_field(path, name, line, "avg60")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def cgroup_pressure_total(path, name, line="full"):
    """Cumulative PSI stall time (microseconds) for one cgroup line, or None.

    The kernel exports `total` so consumers can average over custom intervals
    instead of the 10/60/300 s windows; consecutive rows give the exact stall
    fraction of the ~120 s producer tick.
    """
    value = _cgroup_pressure_field(path, name, line, "total")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def observe(slice_path):
    """Capacity reading for the controlled slice.

    Memory pressure is read from the slice's own memory.pressure, never the global /proc/pressure:
    a contained neighbour slice under its own memory.high (2026-11-20, m2shell php asan build)
    raised global PSI and gated this slice's dispatch while the slice sat at zero pressure. A
    missing slice reading becomes None, which decide() maps to UNKNOWN (fail closed). IO and
    available memory stay host-wide (unchanged). Global memory PSI is kept in the observation as
    visibility only and is not used by decide().
    """
    try:
        path = Path(slice_path)
        current, high, maximum = [int((path / name).read_text())
                                  for name in ("memory.current", "memory.high", "memory.max")]
        events = dict((key, int(value)) for key, value in
                      (line.split() for line in (path / "memory.events").read_text().splitlines()))
        host = recovery.pressure()
        return {"memory_full": cgroup_pressure(path, "memory"),
                "memory_some": cgroup_pressure(path, "memory", line="some"),
                "memory_full_total_us": cgroup_pressure_total(path, "memory"),
                "memory_some_total_us": cgroup_pressure_total(path, "memory", line="some"),
                "io_full": host["io_full"],
                "available_ratio": host["available_ratio"], "host_memory_full": host["memory_full"],
                "current": current, "high": high, "max": maximum, "events": events}
    except (OSError, ValueError, TypeError):
        return None


def unit_states(names):
    if not names:
        return {}
    receipt = recovery.run_probe(["systemctl", "--user", "show", "--property=Id,ActiveState", *names], timeout=3)
    if receipt["ok"] is not True:
        raise ValueError("optional service states unavailable: " + receipt["stderr"])
    states = {}
    for block in receipt["stdout"].split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if fields.get("Id") in names:
            states[fields["Id"]] = fields.get("ActiveState", "unknown")
    if (set(states) != set(names) or
            any(value not in {"active", "inactive", "failed", "activating", "deactivating", "reloading"}
                for value in states.values())):
        raise ValueError("incomplete optional service states")
    return states


def unit_action(verb, units):
    return recovery.run_probe(["systemctl", "--user", verb, "--no-block", *units], timeout=3)


def reconcile(root, row, config):
    names = config["optional_units"]
    if (not isinstance(names, list) or len(names) > 16 or
            any(not isinstance(n, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.service", n) for n in names)):
        raise ValueError("invalid optional service inventory")
    managed = set(row.get("managed_units", []))
    pending = dict(row.get("pending_stops", {}))
    starts = dict(row.get("pending_starts", {}))
    if not (managed | set(pending) | set(starts)) <= set(names):
        raise ValueError("managed optional inventory removed; reconcile before changing coverage")
    states = unit_states(names)
    for name, action in list(pending.items()):
        if action["phase"] == "requested" and states[name] in {"inactive", "failed"}:
            managed.add(name)
            del pending[name]
        elif action["phase"] in {"intent", "UNKNOWN"}:
            if states[name] == "active":
                # An idempotent stop can be tried again while still active;
                # an interrupted stop never authorizes a blind later start.
                del pending[name]
            else:
                row["action_error"] = "uncertain interrupted stop: " + name
        elif row["checked_at"] - action["at"] > 30:
            row["action_error"] = "stop not observed within 30s: " + name
    if not row["limited"]:
        # difference_update removes from the set while the generator walks it;
        # that raises "Set changed size during iteration" and took the
        # controller down on every tick that followed a load-shed.  Collect
        # the names first.
        managed.difference_update([n for n in managed if states[n] == "active"])
        for name, stamp in list(starts.items()):
            if states[name] == "active":
                del starts[name]
            elif row["checked_at"] - stamp > 30:
                row["action_error"] = "restoration not observed within 30s: " + name
    else:
        starts.clear()
    verb = "stop" if row["limited"] else "start"
    targets = ([n for n in names if states[n] in {"active", "activating"} and n not in pending]
               if row["limited"] else [n for n in sorted(managed) if states[n] in {"inactive", "failed"}])
    row.update(managed_units=sorted(managed), pending_stops=pending, pending_starts=starts)
    if targets:
        intent = {"at": row["checked_at"], "verb": verb, "units": targets, "phase": "intent"}
        row["action"] = intent
        if verb == "stop":
            pending.update({n: {"at": row["checked_at"], "phase": "intent"} for n in targets})
        else:
            for name in targets:
                starts.setdefault(name, row["checked_at"])
        recovery.save(Path(root) / "host-capacity.json", row)
        recovery.event(Path(root), {"host_action": intent})
        receipt = unit_action(verb, targets)
        row["action"] = dict(intent, phase="requested" if receipt["ok"] else "UNKNOWN", receipt=receipt)
        recovery.event(Path(root), {"host_action": row["action"]})
        after = unit_states(names)
        if verb == "stop":
            for name in targets:
                if receipt["ok"] is True:
                    if after[name] in {"inactive", "failed"}:
                        managed.add(name)
                        pending.pop(name, None)
                    else:
                        pending[name]["phase"] = "requested"
                elif after[name] == "active" and receipt["ok"] is False:
                    pending.pop(name, None)
                else:
                    pending[name]["phase"] = "UNKNOWN"
        else:
            # A queued job is not evidence that a service actually started.
            managed.difference_update([n for n in targets if after[n] == "active"])
            for name in targets:
                if after[name] == "active":
                    starts.pop(name, None)
        if receipt["ok"] is not True:
            row["action_error"] = "optional " + verb + " failed or uncertain: " + receipt.get("stderr", "")
        row.update(managed_units=sorted(managed), pending_stops=pending, pending_starts=starts)
    return row


GUARD_SCOPE = "capacity producer freshness; not restoration"

def capacity_cause(row):
    """Name the reading that crossed a bound for a non-NORMAL capacity verdict.

    The RED signal otherwise carries only the bare guard verdict (``capacity=CRITICAL``,
    ``state=FRESH``) and a reader must open the sample log to learn why. Mirrors the
    thresholds in ``decide()`` against the very observation that produced the verdict,
    so the guard output explains itself. NORMAL and UNKNOWN rows carry no cause.
    """
    state = row.get("state")
    if state not in {"CRITICAL", "LIMITED"}:
        return None
    obs = row.get("observation")
    if not isinstance(obs, dict):
        return None

    def num(key, default=0.0):
        value = obs.get(key, default)
        return value if type(value) in (int, float) and math.isfinite(value) else default

    memory = num("memory_full")
    io = num("io_full")
    available = num("available_ratio")
    current = num("current")
    high = num("high", 1.0)
    maximum = num("max", 1.0)
    oom = row.get("oom_delta", 0)
    near_max = bool(high and maximum) and current >= maximum * .97
    if state == "CRITICAL":
        if type(oom) in (int, float) and oom > 0:
            return f"oom_delta=+{oom}"
        if memory >= 25:
            return f"memory_full={memory:g}>=25"
        if available < .06:
            return f"available={available:.3f}<0.06"
        if near_max and memory >= 5:
            return f"near_max current={current / 1e9:.1f}GiB and memory_full={memory:g}>=5"
        return "critical bound (see observation)"
    if current >= high * .9:
        return f"current={current / 1e9:.1f}GiB>=0.9*high"
    if available < .12:
        return f"available={available:.3f}<0.12"
    if memory >= 5:
        return f"memory_full={memory:g}>=5"
    if io >= 40:
        return f"io_full={io:g}>=40"
    return "recovery hold: awaiting stable clear"



def guard_diagnostic(guard_row, observed_at):
    """Return the guard freshness verdict and each check that failed, with the inputs seen."""
    if not isinstance(guard_row, dict):
        return {"fresh": False, "failed": ["present"], "seen": type(guard_row).__name__}
    checked = guard_row.get("checked_at")
    try:
        # A usable timestamp is a finite number of plausible epoch seconds: NaN, inf, 10**300 and 10**400 are rejected guards, never
        # exceptions raised later by the age arithmetic or the rounding of the diagnostic.
        numeric = type(checked) in (int, float) and math.isfinite(checked) and abs(checked) < 1e15
    except OverflowError:
        numeric = False
    raw_age = observed_at - checked if numeric else None
    checks = {
        # a list or object in a field is a wrong value, not an unhashable-type error that would be misreported as a read failure
        "state": isinstance(guard_row.get("state"), str) and guard_row.get("state") in {"FRESH", "UNKNOWN"},
        "capacity": isinstance(guard_row.get("capacity"), str) and guard_row.get("capacity") in {"NORMAL", "LIMITED", "CRITICAL", "UNKNOWN"},
        "scope": guard_row.get("scope") == GUARD_SCOPE,
        "checked_at": numeric,
        "age": numeric and 0 <= raw_age <= GUARD_MAX_AGE,
    }
    return {"fresh": all(checks.values()), "failed": [name for name, ok in checks.items() if not ok],
            "state": str(guard_row.get("state"))[:40], "capacity": str(guard_row.get("capacity"))[:40],
            "checked_at": checked if numeric else None, "age": round(raw_age, 3) if numeric else None,
            "observed_at": round(observed_at, 3)}


def tick(root, config, *, now=None):
    root = Path(root)
    realtime = now is None
    now = time.time() if now is None else now
    root.mkdir(parents=True, exist_ok=True)
    try:
        return _tick_locked(root, config, now=now, realtime=realtime)
    except Exception as exc:
        # A crashed tick must still leave evidence: at 20:42:44Z on 2026-12-14 one tick raised
        # before recovery.save, the producer script discarded the traceback (exit=1, no output),
        # and the guard aged past GUARD_MAX_AGE so the next healthy tick also read UNKNOWN.
        # Fail closed with the reason retained in the row instead of dying silent.
        row = {"version": 1, "checked_at": now, "max_age": 20, "observation": None,
               "managed_units": [], "pending_stops": {}, "pending_starts": {},
               "clear_since": None, "oom_delta": 0,
               "scope": "resource capacity; not functional restoration",
               "pressure_window": {"memory_full": "avg60 full", "memory_some": "avg60 some",
                                   "io_full": "avg60 full"},
               "state": "UNKNOWN", "limited": True, "resource_limited": True,
               "slots": 1, "cooldown": 30, "render_timeout": 30,
               "tick_error": f"{type(exc).__name__}: {exc}"[:500]}
        try:
            recovery.save(root / "host-capacity.json", row)
        except Exception:
            pass
        try:
            with (root / "host-samples.jsonl").open("a") as log:
                import json
                log.write(json.dumps(row, allow_nan=False) + "\n")
        except Exception:
            pass
        try:
            recovery.event(root, {"host_capacity": row, "resolver": "health", "backup": "genome",
                                  "deadline_seconds": 300}, recipients=["health", "genome"])
        except Exception:
            pass
        try:
            guard(root, now=now)
        except Exception:
            pass
        return row


def _tick_locked(root, config, *, now, realtime):
    try:
        with (root / "host-capacity.lock").open("a+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # Another tick holds the lock; busy is not a failure. Return the last
                # observed row if fresh, otherwise UNKNOWN without crashing the unit.
                path = root / "host-capacity.json"
                if path.exists():
                    try:
                        row = recovery.read_json(path)
                        if isinstance(row, dict) and row.get("version") == 1 and 0 <= now - row.get("checked_at", now) <= row.get("max_age", 20):
                            return row
                    except (ValueError, OSError):
                        pass
                return {"version": 1, "checked_at": now, "max_age": 20, "state": "UNKNOWN", "limited": True, "slots": 1, "cooldown": 30, "render_timeout": 30, "reason": "capacity controller busy; retry"}
            path = root / "host-capacity.json"
            previous = recovery.read_json(path) if path.exists() else None
            if previous is not None and (not isinstance(previous, dict) or previous.get("version") != 1):
                raise ValueError("corrupt capacity state retained; reconcile before reset")
            row = decide(previous, observe(config["slice_path"]), now=now,
                         stable_seconds=config.get("stable_seconds", 120), max_gap=GUARD_MAX_AGE)
            try:
                row = reconcile(root, row, config)
            except (OSError, ValueError) as exc:
                row["action_error"] = str(exc)
            try:
                guard_row = recovery.read_json(root / "host-capacity-guard.json")
                # A guard may update after acquisition began but before this read.
                # Compare with the read time, not the older sample-start timestamp.
                observed_at = time.time() if realtime else now
                diagnostic = guard_diagnostic(guard_row, observed_at)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                diagnostic = {"fresh": False, "failed": ["read"], "read_error": str(exc)[:200]}
            guard_fresh = diagnostic["fresh"]
            row["guard_fresh"] = guard_fresh
            if not guard_fresh:
                # Keep the rejected inputs in the sample so a stale guard, a wrong field
                # and a read error can be told apart from the row alone.
                row["guard_diagnostic"] = diagnostic
                row["action_error"] = row.get("action_error", "independent host guard missing or stale")
            if row.get("action_error"):
                row.update(resource_state=row["state"], state="UNKNOWN", limited=True,
                           slots=min(row["slots"], 1), cooldown=30)
            recovery.save(path, row)
            with (root / "host-samples.jsonl").open("a") as log:
                import json
                log.write(json.dumps(row, allow_nan=False) + "\n")
            if (not previous or previous["state"] != row["state"] or row["oom_delta"]
                    or previous.get("action_error") != row.get("action_error")):
                recovery.event(root, {"host_capacity": row, "resolver": "health", "backup": "genome",
                                      "deadline_seconds": 300}, recipients=["health", "genome"])
            return row
    except BlockingIOError:
        # Fallback if the lock file itself contended at open; treat as busy, not failure.
        return {"version": 1, "checked_at": now, "max_age": 20, "state": "UNKNOWN", "limited": True, "slots": 1, "cooldown": 30, "render_timeout": 30, "reason": "capacity controller busy; retry"}



def guard(root, *, now=None):
    now = time.time() if now is None else now
    row = status(root, now=now)
    result = {"checked_at": now, "state": "UNKNOWN" if "reason" in row else "FRESH",
              "capacity": row["state"], "scope": "capacity producer freshness; not restoration"}
    cause = capacity_cause(row)
    if cause:
        result["cause"] = cause
    path = Path(root) / "host-capacity-guard.json"
    try:
        previous = recovery.read_json(path)
    except ValueError:
        previous = {}
    if previous.get("state") != result["state"]:
        recovery.event(Path(root), {"host_guard": result}, recipients=["health", "genome"])
    recovery.save(path, result)
    return result


def main():
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("action", choices=("watch", "once", "guard", "status"))
    args = parser.parse_args()
    if args.action in {"guard", "status"}:
        row = guard(args.root) if args.action == "guard" else status(args.root)
        print(json.dumps(row))
        return 3 if row["state"] == "UNKNOWN" else 0
    config = recovery.read_json(args.root / "host-config.json")
    while True:
        row = tick(args.root, config)
        recovery.notify_watchdog()
        if args.action == "once":
            print(json.dumps(row))
            return 0
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())

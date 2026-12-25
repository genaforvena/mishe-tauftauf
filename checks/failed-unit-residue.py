#!/usr/bin/env python3
"""Detector: manager units left in the failed state long after they failed.


Every unit is attributed to the site whose environment it carries (the
``MISHE_SEED_HOME`` in its ``systemctl show`` Environment), because one systemd user
manager hosts several sites: on 2026-12-13 all 17 failed units on this host were
finest-tunes' and reproducibility-tail's, none were this site's, and the line named
neither. A unit with no such environment is named ``untagged``: unattributable, still
counted.

Observed 2026-12-08: during the 03:36-03:38Z CPU starvation the failure reporters themselves
(mishe-failed@mishe-producer-*.service.service) hit TimeoutStartSec, so the producers' failures were
never reported as signals. Those units stayed failed for hours and the producer signals read GREEN,
so nothing named the residue. This check lists the manager units systemd reports as failed and turns a
lost failure report cannot stay invisible.

A repeating failure is residue too, even when each failure is fresh. Observed 2026-12-08:
``bssh-human-typed-relay.service`` runs from a 5-minute timer and fails every run (its ExecStart named
a check file absent from its release), so it re-entered failed 17 times in one hour and was never
older than --max-age at a sample: the age test alone said GREEN while the unit had been failing
continuously for days, had no OnFailure signal, and was not in unit-restart-churn's watched set. A
unit whose current failure is not older than --max-age is therefore RED when the journal shows its
identical failure line at least --min-repeats times inside --repeat-window seconds, or spans at
least --repeat-span seconds (its first and last failure inside the window).

It reads ``systemctl list-units --state=failed`` in both scopes (system, the
default, and ``--user``), each unit's ``InactiveEnterTimestampMonotonic``
(the time it entered the failed state, on the monotonic clock measured
against /proc/uptime), and, for units that are not old, the journal's
repeated failure lines with their timestamps (``--user`` journal for user
units, system journal for system units). A failed failure-report unit
(``<prefix>-failed@*.service``, the OnFailure reporter itself) is measured
against --reporter-max-age (default 300 s), because its only trigger already
fired and systemd never retries it: a failed reporter is a lost report while
the producer's signal still reads GREEN. It does not reset anything: a
reset would erase the state the operator and the journal still need.
Journal evidence is the record.

Both scopes are covered because a system-scope failure has no
user-manager reporter either: observed 2026-12-16,
``mishe-containment-trip.service`` (failed since 2026-12-15 14:31Z) and
``plant-mishe-boot-admit.service`` sat in the system manager's failed state
for ~10-19 h while this check, reading only ``--user``, reported GREEN.
Their failure reports were not lost (the containment trip is a host-guard
unit and boot-admission names boot-admit), but the same blindness would
hide a genuinely lost system-scope report.

Exit status:
  0  no failed manager unit is older than --max-age, or repeating (GREEN)
  2  at least one failed manager unit is older than --max-age or repeating (RED), names in the line
  3  undecidable: systemctl or /proc/uptime unreadable, or a failed unit has no timestamp (UNKNOWN)
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

REPEAT_WINDOW_SECONDS = 900
#: How far apart a unit's first and last failure inside the window must be to count as repeating.
#: A fixed repeat count alone misses a slower timer: at one run per 300 s, a 900 s window holds at
#: most three failures (the bssh relay at 49 runs a week was exactly 3, one short sample from GREEN).
#: Kept above one retry pair (two failures seconds apart) and below two timer periods.
REPEAT_SPAN_SECONDS = 700
MIN_REPEATS = 3
#: systemd's Result for a unit whose start requests were refused by StartLimitBurst. The
#: journal's only line for those is "Failed with result 'start-limit-hit'", with no
#: ExecStart output, so a count of failures cannot tell it from a unit that ran and
#: exited badly: dispatch's 60 s timer hit burst 3 on 2026-12-13 while its runs
#: succeeded, and the line read as "repeating" without saying the work never started.
START_LIMIT_RESULT = "start-limit-hit"
#: The journal's own phrasing for a unit's run ending badly; counted per unit over the window.
FAILURE_MARK = ": Failed with result"
MAX_AGE_SECONDS = 3600
#: How long a failed *failure-report* unit (``<prefix>-failed@*.service``) may stay failed.
#: A reporter is triggered once by its producer's OnFailure and never retried by systemd, so a
#: failed reporter is already a lost report: the producer's signal was never written. Observed
#: 2026-12-25: under neighbour memory pressure the reporters' own guard condition timed out at
#: TimeoutStartSec=60 (pid never started) or the report itself was SIGTERMed at 60 s, leaving
#: five rtail-failed@ units in the failed state; the hour-long bound delayed naming the lost
#: reports, and the residue went RED only once the oldest crossed 60 min. Five minutes still
#: covers a reporter queued behind a transient host stall.
REPORTER_MAX_AGE_SECONDS = 300
#: The environment variable a site's generated units carry, naming that site's home.
SITE_HOME_VAR = "MISHE_SEED_HOME"
#: How long a failed *transient* unit may stay failed before it is RED. A transient unit is a
#: one-shot run started by systemd-run (row37 score jobs, delivery scopes); its failed entry is
#: kept only so the journal and `systemctl status` can explain the run, and the only way to clear
#: it is `reset-failed`, which erases that state. Measured 2026-12-11: row37-llama-8083-score's
#: load_model ran ~3.5 min under the CPU-starved slice, failed at 07:13:49, and stayed RED as
#: "residue" for 90 min with no report lost and no reviewer to read a reset. The longer bound
#: still catches a transient left failed for hours, while a durable unit keeps the 60 min bound:
#: its failure is meant to be reported and reset.
TRANSIENT_MAX_AGE_SECONDS = 6 * 3600
UNIT_SUFFIXES = (".service", ".socket", ".timer", ".path", ".mount")
#: The ``systemctl show`` properties one unit read collects: failed-since, transient,
#: last Result and MISHE_SEED_HOME attribution.
PROPERTIES = ("InactiveEnterTimestampMonotonic", "Transient", "Result", "Environment")

#: The two systemctl scopes this check reads. ``--user`` is the consumer's own manager;
#: the system scope is the default (no flag), read the same way so a system unit's residue
#: cannot hide behind GREEN (see the module docstring, 2026-12-16). A unit is named with
#: its scope in the line, because the same name in both managers is two different units.
SCOPES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("system", ()),
    ("user", ("--user",)),
)


def read_uptime(path: str = "/proc/uptime") -> float | None:
    try:
        with open(path) as handle:
            return float(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def scope_args(scope: str) -> tuple[str, ...]:
    """The systemctl flag tuple for a scope name (``()`` for the system scope)."""
    for name, flags in SCOPES:
        if name == scope:
            return flags
    raise ValueError(f"unknown scope {scope!r}")


def scoped_name(scope: str, unit: str) -> str:
    """A unit's display name carrying its scope, so the line names the manager that blamed it."""
    return f"{unit} [{scope}]"


def failed_units(run, scope: str = "user") -> list[str] | None:
    """Names of failed units in one scope, or None when systemctl cannot be read."""
    res = run(["systemctl", *scope_args(scope), "list-units", "--state=failed",
               "--no-legend", "--plain"])
    if res.returncode != 0:
        return None
    names = []
    for line in res.stdout.splitlines():
        for token in line.split():
            if token.endswith(UNIT_SUFFIXES):
                names.append(token)
                break
    return names


def unit_facts(run, unit: str, scope: str = "user") -> dict[str, str]:
    """systemd's Transient, Result, Environment and failed-since fields for one unit.

    One ``systemctl show`` per unit, not four: under the CPU-bound plants slice each
    invocation waits for its fork/exec (measured 2026-12-15: 16 failed units took
    12.1 s of a producer's 30 s check budget in per-property calls), and every field
    here is optional evidence, so a failed read yields an empty value rather than
    a second attempt.
    """
    return all_unit_facts(run, [unit], scope).get(unit, {})


def all_unit_facts(run, units: list[str], scope: str = "user") -> dict[str, dict[str, str]]:
    """Every unit's facts from one batched ``systemctl show``, or {} on failure.

    A single call with all units on its command line replaces one fork/exec per
    unit: under the 100% plant-cpu-throttle quota each fork waited seconds
    (2026-12-15 15:48Z producer EngineTimeout at 31.4 s after 2.4 s at 15:26Z
    with several units). ``systemctl show`` separates units with a blank line
    and accepts several operands in one invocation (verified live: two units in
    0.26 s). A wholly failed call yields {} so every field stays optional
    evidence, never an exception downstream.
    """
    if not units:
        return {}
    res = run(["systemctl", *scope_args(scope), "show", *units,
               "-p", "InactiveEnterTimestampMonotonic", "-p", "Transient",
               "-p", "Result", "-p", "Environment"])
    if res.returncode != 0:
        return {}
    facts: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for line in res.stdout.splitlines():
        if not line.strip():
            current = None
            continue
        name, sep, value = line.partition("=")
        if not sep or name not in PROPERTIES:
            continue
        if current is None:
            current = {}
            # Blocks arrive in operand order; the nth block is the nth unit.
            facts[units[len(facts)]] = current
        current[name] = value.strip()
    return facts


def failed_since_monotonic(facts: dict[str, str]) -> float | None:
    """Seconds since boot at which the unit entered the failed state, or None when unknown."""
    try:
        return int(facts["InactiveEnterTimestampMonotonic"]) / 1_000_000
    except (KeyError, ValueError):
        return None


def is_transient(facts: dict[str, str]) -> bool:
    """Whether systemd reports the unit as transient (a one-shot run, not a durable unit).

    An unreadable answer counts as durable: the 60 min bound is the stricter one, so a failed
    read never hides a stuck unit behind the longer transient bound.
    """
    return facts.get("Transient") == "yes"


def is_failure_reporter(name: str) -> bool:
    """Whether the unit name is a failure-report unit (``<prefix>-failed@...service``)."""
    unit = name.partition(" [")[0]
    prefix, sep, _rest = unit.partition("@")
    return bool(sep) and prefix.endswith("-failed") and unit.endswith(".service")


def unit_result(facts: dict[str, str]) -> str:
    """systemd's ``Result`` for the unit's last run (``start-limit-hit`` when starts were refused)."""
    return facts.get("Result", "")


def site_of(facts: dict[str, str]) -> str | None:
    """The MISHE_SEED_HOME the unit's environment names, or None when it carries none.

    A unit from another site sharing this user manager still fails here, but naming its
    site tells the reader whose failure it is instead of leaving it anonymous.
    """
    for token in facts.get("Environment", "").split():
        name, sep, value = token.partition("=")
        if sep and name == SITE_HOME_VAR and value:
            return value
    return None


def failure_repeats(run, units: list[str], window: float,
                    scope: str = "user") -> dict[str, list[int]] | None:
    """Each unit's failure times (epoch seconds) inside ``window``, or None when the journal is unreadable.

    A unit that re-enters failed from a timer is never old at a sample, so the age test alone cannot
    see it. The journal's per-unit ``Failed with result`` line is the record of each run ending badly;
    its timestamps are the only evidence on disk of how long the failure has been continuous.
    """
    # journalctl's own --grep keeps the full 15-min journal (7,710 lines at
    # 15:51Z) out of this process; the filtered set was byte-identical then
    # (122 lines). The mark has no regex metacharacters.
    res = run(["journalctl", *scope_args(scope), "--since", f"-{int(window)}s", "--no-pager",
               "-o", "short-unix", "--grep", FAILURE_MARK])
    if res.returncode != 0:
        # journalctl exits 1 for a match-less --grep with "-- No entries --" and empty
        # stderr (verified live 2026-12-21 with a quiet 15-min window). That is a
        # readable journal proving nothing failed, not an unreadable one; treating it
        # as unreadable turned GREEN transient residue into spurious UNKNOWN.
        if (res.returncode == 1 and not (res.stderr or "").strip()
                and res.stdout.strip() in ("-- No entries --", "")):
            return {name: [] for name in units}
        return None
    times = {name: [] for name in units}
    for line in res.stdout.splitlines():
        if FAILURE_MARK not in line:
            continue
        stamp, _, rest = line.partition(" ")
        # "short-unix" is "<stamp> <host> <ident>[pid]: unit: Failed with result ..." and the
        # plain-cat fixture starts at the unit, so the unit is the last token before the mark.
        head = rest.partition(FAILURE_MARK)[0].split()
        name = head[-1] if head else None
        if name not in times:
            continue
        try:
            times[name].append(int(float(stamp)))
        except ValueError:
            continue        # a line without its timestamp is not evidence of when it failed
    return times


def is_repeating(stamps: list[int], min_repeats: int = MIN_REPEATS,
                 min_span: float = REPEAT_SPAN_SECONDS) -> bool:
    """Whether one unit's failure times show a continuous failure, not one fresh event.

    A count alone misses a slow timer (a 5-minute unit gives at most three lines in a 900 s window):
    the span between the first and last failure inside the window is the direct evidence that the
    unit kept failing, and it does not depend on the timer's period.
    """
    return len(stamps) >= min_repeats or (len(stamps) >= 2 and max(stamps) - min(stamps) >= min_span)


def classify(units: dict[str, float | None], uptime: float, max_age: float,
             repeats: dict[str, list[int] | None] | None = None,
             min_repeats: int = MIN_REPEATS,
             min_span: float = REPEAT_SPAN_SECONDS,
             transient: set[str] | None = None,
             sites: dict[str, str | None] | None = None,
             transient_max_age: float = TRANSIENT_MAX_AGE_SECONDS,
             results: dict[str, str] | None = None,
             reporter_max_age: float = REPORTER_MAX_AGE_SECONDS) -> tuple[int, str]:
    """Return (exit code, line) for failed units mapped to the boot-relative second they failed at.

    ``repeats`` maps a failed unit to its failure times inside the repeat window (None when the
    journal could not be read). A unit younger than ``max_age`` is still RED when it repeated at
    least ``min_repeats`` times or its failures span ``min_span`` seconds: a timer-driven unit that
    fails every run never ages.
    A failed unit that systemd reports as transient (a one-shot ``systemd-run`` job) is measured
    against ``transient_max_age`` instead: its failed entry is diagnostic state that only
    ``reset-failed`` clears.
    """
    if not units:
        return 0, "GREEN: no failed manager unit"
    unknown = [name for name, since in units.items() if since is None]
    ages = {name: uptime - since for name, since in units.items() if since is not None}
    transient = transient or set()
    reporter_bound = min(max_age, reporter_max_age)

    def bound(name: str) -> float:
        if is_failure_reporter(name):
            return reporter_bound
        return transient_max_age if name in transient else max_age

    old = sorted(((age, name) for name, age in ages.items()
                  if not is_failure_reporter(name) and age > bound(name)), reverse=True)
    old_reporters = sorted(((age, name) for name, age in ages.items()
                            if is_failure_reporter(name) and age > bound(name)), reverse=True)
    repeats = repeats or {}
    repeating = []
    for name, stamps in repeats.items():
        if stamps is None or (name in ages and ages[name] > bound(name)):
            continue
        if is_repeating(stamps, min_repeats, min_span):
            span = max(stamps) - min(stamps) if stamps else 0
            repeating.append((len(stamps), span, name))
    results = results or {}
    refused = sorted(name for _, _, name in repeating if results.get(name) == START_LIMIT_RESULT)
    causes = []
    if old_reporters:
        shown = ", ".join(
            f"{name} {age / 60:.0f} min" + (f" ({results[name]})" if results.get(name) else "")
            for age, name in old_reporters[:12])
        more = f" (+{len(old_reporters) - 12} more)" if len(old_reporters) > 12 else ""
        causes.append(f"{len(old_reporters)} failed failure-report unit(s) older than "
                      f"{reporter_bound / 60:.0f} min not reset: {shown}{more}; each report was "
                      f"lost or timed out, so the producer's failure signal was never written")
    if old:
        shown = ", ".join(f"{name} {age / 60:.0f} min" for age, name in old[:12])
        more = f" (+{len(old) - 12} more)" if len(old) > 12 else ""
        causes.append(f"{len(old)} failed manager unit(s) older than their bound not reset: "
                      f"{shown}{more}; the failure reports for these were lost or never ran")
    if repeating:
        shown = ", ".join(f"{name} x{count} over {span / 60:.0f} min" for count, span, name in repeating[:12])
        clause = (f"{len(repeating)} failed manager unit(s) repeating (each failure younger than "
                  f"{max_age / 60:.0f} min, so the age test alone called them fresh): {shown}")
        if refused:
            clause += (f"; start-limit-hit so the work never started: {', '.join(refused)}"
                       " (a timer starting faster than the run finishes, not a failing run)")
        causes.append(clause)
    if sites and (old or old_reporters or repeating):
        # Only the units the causes above blame: a failed unit that is fresh and not repeating
        # is not residue, and naming its site read as if it were (measured 2026-12-13: 8 blamed,
        # 5 more tagged).
        blamed = ([name for _, name in old] + [name for _, name in old_reporters]
                  + [name for _, _, name in repeating])
        tagged = ", ".join(f"{name} ({sites[name]})" for name in sorted(blamed) if sites.get(name))
        if tagged:
            causes.append(f"site of each failed unit: {tagged}")
        untagged = sorted(name for name in blamed if not sites.get(name))
        if untagged:
            shown = ", ".join(untagged[:12])
            more = f" (+{len(untagged) - 12} more)" if len(untagged) > 12 else ""
            causes.append(f"no {SITE_HOME_VAR} in the unit environment, so the site is unknown: "
                          f"{shown}{more}")
    if causes:
        return 2, "RED: " + "; ".join(causes)
    if unknown:
        return 3, f"UNKNOWN: failed manager unit(s) without a failure timestamp: {', '.join(unknown)}"
    unmeasured = sorted(name for name, stamps in repeats.items() if stamps is None)
    if unmeasured:
        return 3, (f"UNKNOWN: {len(units)} failed manager unit(s) younger than {max_age / 60:.0f} min, "
                   f"but the journal is unreadable so a repeating failure cannot be ruled out: "
                   f"{', '.join(unmeasured)}")
    return 0, (f"GREEN: {len(units)} failed manager unit(s), all newer than {max_age / 60:.0f} min "
               "and not repeating")


def sample(run, uptime: float | None, max_age: float,
           repeat_window: float = REPEAT_WINDOW_SECONDS,
           min_repeats: int = MIN_REPEATS,
           min_span: float = REPEAT_SPAN_SECONDS,
           site_home: str | None = None,
           reporter_max_age: float = REPORTER_MAX_AGE_SECONDS) -> tuple[int, str]:
    if uptime is None:
        return 3, "UNKNOWN: /proc/uptime is unreadable"
    # Merge both scopes under scoped display names: the same unit name in the
    # system and user managers is two units, and classify keys on the name.
    units: dict[str, float | None] = {}
    facts: dict[str, dict[str, str]] = {}
    unreadable: list[str] = []
    for scope, _flags in SCOPES:
        names = failed_units(run, scope)
        if names is None:
            unreadable.append(scope)
            continue
        batched = all_unit_facts(run, names, scope)
        for name in names:
            display = scoped_name(scope, name)
            props = batched.get(name, {})
            facts[display] = props
            units[display] = failed_since_monotonic(props)
    if unreadable:
        return 3, (f"UNKNOWN: systemctl list-units --state=failed could not be read "
                   f"for scope(s): {', '.join(unreadable)}")
    transient = {name for name, props in facts.items() if is_transient(props)}
    # Only units the age test would call fresh need the journal: an old unit is RED anyway.
    # The journal is per scope, and a display name's unit part is what the journal names.
    repeats: dict[str, list[int] | None] = {}
    fresh_by_scope: dict[str, list[str]] = {}
    for display, since in units.items():
        if since is not None and uptime - since <= (
                TRANSIENT_MAX_AGE_SECONDS if display in transient else max_age):
            unit, _, scope = display.partition(" [")
            fresh_by_scope.setdefault(scope.strip("]"), []).append(unit)
    for scope, fresh_units in fresh_by_scope.items():
        times = failure_repeats(run, fresh_units, repeat_window, scope)
        if times is None:
            for unit in fresh_units:
                repeats[scoped_name(scope, unit)] = None
        else:
            for unit, stamps in times.items():
                repeats[scoped_name(scope, unit)] = stamps
    results = {name: unit_result(props) for name, props in facts.items()}
    sites = {name: site_of(props) for name, props in facts.items()} if site_home is not None else None
    return classify(units, uptime, max_age, repeats or None, min_repeats, min_span, transient, sites,
                    results=results, reporter_max_age=reporter_max_age)


def _run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=30)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-age", type=float, default=MAX_AGE_SECONDS,
                        help="seconds a failed unit may stay failed before it is RED (default 3600)")
    parser.add_argument("--repeat-window", type=float, default=REPEAT_WINDOW_SECONDS,
                        help="seconds of journal searched for repeated failures (default 900)")
    parser.add_argument("--min-repeats", type=int, default=MIN_REPEATS,
                        help="failures of one unit inside the window that make it RED (default 3)")
    parser.add_argument("--repeat-span", type=float, default=REPEAT_SPAN_SECONDS,
                        help="seconds between a unit's first and last failure inside the window "
                             f"that make it RED regardless of count (default {REPEAT_SPAN_SECONDS:g})")
    parser.add_argument("--reporter-max-age", type=float, default=REPORTER_MAX_AGE_SECONDS,
                        help="seconds a failed failure-report unit (<prefix>-failed@*.service) may "
                             f"stay failed before it is RED (default {REPORTER_MAX_AGE_SECONDS})")
    parser.add_argument("--site-home", default=os.environ.get(SITE_HOME_VAR),
                        help=f"this site's home, named next to each failed unit attributed to it "
                             f"(default ${SITE_HOME_VAR}; a unit's own {SITE_HOME_VAR} is the attribution)")
    args = parser.parse_args(argv)
    try:
        code, line = sample(_run, read_uptime(), args.max_age, args.repeat_window,
                            args.min_repeats, args.repeat_span, args.site_home,
                            args.reporter_max_age)
    except (OSError, subprocess.SubprocessError) as error:
        code, line = 3, f"UNKNOWN: {error}"
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())

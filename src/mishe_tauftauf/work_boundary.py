"""Literal Git/CLI protocols for work facts; human walls are never parsed."""
from __future__ import annotations
import calendar
import os
import subprocess
import sys
import time
from pathlib import Path


class ObserverDeadlineExceeded(ValueError):
    """The end-to-end pin-observation budget ran out: UNKNOWN, not a pass."""


def check_deadline(deadline, stage):
    """Fail closed when the shared monotonic budget is gone before this stage finishes."""
    if deadline is not None and time.monotonic() >= deadline:
        raise ObserverDeadlineExceeded("observer budget exhausted during " + stage)


def deadline_left(deadline, default, stage):
    """Timeout allowed for the next bounded call, or fail closed when the budget is gone."""
    if deadline is None:
        return default
    left = deadline - time.monotonic()
    if left <= 0:
        raise ObserverDeadlineExceeded("observer budget exhausted during " + stage)
    return min(default, left)

#: The exact paths whose changes cannot reach a mechanism. Each one is
#: admitted by evidence, recorded in the plan's classification inventory.
#: ``README.md`` is the reader's front page: the runtime names it as a
#: default document to render and as a search corpus, never as behaviour.
ORDINARY_PATHS = frozenset({"README.md", "src/mishe_tauftauf/producers.py"})


def work_identifier(value):
    return isinstance(value, str) and bool(value) and value not in (".", "..") and set(value) <= set("abcdefghijklmnopqrstuvwxyz0123456789-_.")


def _same_git_repo(a, b):
    """Whether two paths are in the same Git repository, or None when that cannot be read."""
    def common(path):
        out = subprocess.run(["git", "-C", str(path), "rev-parse", "--git-common-dir"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode or not out.stdout.strip():
            return None
        raw = Path(out.stdout.strip())
        return os.path.realpath(raw if raw.is_absolute() else Path(path) / raw)
    left, right = common(a), common(b)
    if not left or not right:
        return None
    return left == right


def duty_word(word, *, home, repo, source, python):
    # signal-coverage is Mishe's own observer. A sibling plant's checkout carries a seed copy of it
    # (finest-tunes: 589 lines, each run EngineTimeout at 120 s on 2026-12-15 to 2027-01-01) while the
    # pinned release carries the live one (1089 lines, about 5.5 s). Every plant therefore runs the
    # pinned copy; other scripts of the same name keep resolving in their own checkout (rtail's
    # queue-state.py). Without a pin, the word resolves as before.
    if word.endswith("checks/signal-coverage.py"):
        pinned = Path(home) / "runtime" / "current" / "checks" / "signal-coverage.py"
        if pinned.is_file():
            return str(pinned)
    # Executable repository paths come from the committed release through the
    # site's runtime/current pin link, so a pin move takes effect on the next
    # timer tick without rewriting ~112 producer units and re-arming every
    # timer (the runner link in units.py does the same for observer-checks).
    # Measured 2026-12-13: engine-unexplained-selects stayed RED 79 min after
    # its fix was pinned, because the 14:27 run still executed the pre-fix
    # release bytes baked into ExecStart at the previous sync. Fall back to
    # the source release when the site has no pin yet (fresh plant, tests).
    # An exact {repo} argument is the shared repository whose state is observed.
    if word.startswith("{repo}/"):
        pin = Path(home) / "runtime" / "current"
        # ``{repo}/`` follows the pin only when the pin is a release of the plant's own
        # repository (the main plant). A sibling plant pins main's code while its own
        # scripts live in its checkout, so resolving through that pin would run a main
        # file that merely shares the name (rtail's checks/queue-state.py).
        own_pin = pin.is_dir() and _same_git_repo(pin, repo) is not False
        base = str(pin) if own_pin else str(source)
        word = base + word[len("{repo}"):]
    return word.replace("{home}", str(home)).replace("{repo}", str(repo)).replace("{python}", str(python))


def runtime_source(repo, pythonpath):
    import os
    if os.pathsep in str(pythonpath):
        raise ValueError("generated consumers require a single runtime PYTHONPATH")
    root = Path(pythonpath).resolve().parent
    # Full committed releases carry their own manifest. Legacy partial
    # snapshots retain their historical caller behavior until promoted.
    return root if (root/"duties.json").is_file() else Path(repo).resolve()


def duties_source(repo, pythonpath):
    """The tree whose duties manifest and scripts this plant reads.

    The pin release tree carries the manifest only when it is a worktree of the plant's
    own repository. A sibling plant pins main's code but keeps its own duties and checks
    in its checkout, so its manifest must come from there, never from main's pinned
    ``duties.json`` (which rendered main's 139 duties under the sibling's prefix).
    """
    root = runtime_source(repo, pythonpath)
    if root == Path(repo).resolve() or _same_git_repo(root, Path(repo)) is not False:
        return root
    return Path(repo).resolve()


def unit_load_state(unit):
    """systemd's LoadState for ``unit``: loaded, not-found, ... or UNKNOWN when systemctl cannot say."""
    try:
        result = subprocess.run(["systemctl", "--user", "show", unit, "-p", "LoadState", "--value"],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "UNKNOWN"
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else "UNKNOWN"


def unit_recovery_properties(units: set[str]) -> dict[str, dict[str, str]]:
    """Read the recovery properties for the whole sweep in one manager call."""
    # An empty operand or an uninstantiated template can abort the entire
    # systemctl request. Leave such incident records untouched.
    units = {unit for unit in units if unit.isascii() and 0 < len(unit) <= 255
             and "\0" not in unit and not unit.endswith("@") and not unit.rpartition(".")[0].endswith("@")}
    if not units:
        return {}
    try:
        result = subprocess.run(
            ["systemctl", "--user", "show", "-p",
             "Id,Names,Result,ExecMainStatus,ExecMainExitTimestamp,InactiveEnterTimestamp,"
             "ActiveState,ActiveEnterTimestamp,ConditionResult,Type", "--", *sorted(units)],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if result.returncode:
        return {}
    found = {}
    for block in result.stdout.split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        names = {values.get("Id", ""), *values.get("Names", "").split()}
        # systemctl accepts service names without their suffix in manual reports.
        names |= {name.removesuffix(".service") for name in names}
        for unit in names & units:
            found[unit] = values
    return found


def _unit_timestamp(stamp):
    # systemd prints local time, e.g. "Sun 2026-11-08 00:21:39 UTC".
    try:
        parsed = time.strptime(stamp, "%a %Y-%m-%d %H:%M:%S %Z")
    except ValueError:
        return None
    return calendar.timegm(parsed) if parsed.tm_zone in ("UTC", "GMT") else time.mktime(parsed)


def unit_last_exit(unit, values):
    """``(exited_at, clean)`` for the unit's latest exit: epoch seconds and whether it exited 0 with Result=success.
    None when systemctl cannot say or the exit time is absent (no exit yet, or unreadable: never a clean exit).

    systemd clears ``ExecMainExitTimestamp`` as soon as the next start is queued (``activating``), so use that unit's
    journal for the last completed run. ``InactiveEnterTimestamp`` keeps the prior exit time, but systemd resets
    ``Result`` and ``ExecMainStatus`` for the new invocation; combining those values falsely treated a failed prior
    run as clean (2026-12-14: witness retry).
    """
    if values.get("ActiveState") == "activating":
        return _journal_last_exit(unit)
    if "ExecMainExitTimestamp" not in values and "InactiveEnterTimestamp" not in values:
        return None
    stamp = (values.get("ExecMainExitTimestamp", "") or values.get("InactiveEnterTimestamp", "")).strip()
    if not stamp:
        return _journal_last_exit(unit)
    exited_at = _unit_timestamp(stamp)
    if exited_at is None:
        return None
    # A unit whose last evaluation skipped it (ConditionResult=no, e.g. the host guard's marker) ran nothing: systemd
    # still reports Result=success and ExecMainStatus=0 for the skip, so that is not a clean exit (2026-12-11:
    # network-endpoint-rtt read GREEN for 2h18m of skipped runs while its data went stale).
    skipped = values.get("ConditionResult") == "no"
    return exited_at, (values.get("Result") == "success" and values.get("ExecMainStatus") == "0" and not skipped)


def unit_active_since(values):
    """Epoch seconds when ``unit`` entered its current active state, or None when it is not active or unreadable.

    A long-running monitor (Restart=always) never exits cleanly, so ``unit_last_exit`` cannot show its recovery: the
    2026-11-08 kill of mishe-dual-probe left failed-mishe-dual-probe-service expired to UNKNOWN for a week while the unit
    ran unbroken from 2026-11-14 00:50Z. Its start time is the evidence for that case.
    """
    stamp = values.get("ActiveEnterTimestamp", "").strip()
    if values.get("ActiveState") != "active" or not stamp:
        return None
    return _unit_timestamp(stamp)


NO_WORK_WAKE_OUTCOMES = frozenset({"busy", "held", "waiting", "blocked", "skipped"})
"""``mishe wake`` outcomes that exit 0 without running an engine or settling a record.

A restart that is refused because another wake holds the slot (``busy``), arrives after a hold was written
(``held``), or defers to a model wait (``waiting``) runs no work, so it is not the unit's recovery. Both live
cases were within two hours on 2026-12-19: steward printed "wake steward: busy (another wake is running)" at
03:34:01 and its RED cleared to GREEN ``failure-recovered``; discover printed "wake discover: held (hold or
delivery admission arrived while waiting)" at 04:13:05 and cleared the same way six seconds later. The
supervisor was still holding the role's own open dispatch in both, which is why each start waited and then
found nothing to do. ``unknown``/``failed`` exit 3/4 and are already failures; ``reconciled`` is work.
"""


def _journal_last_exit(unit):
    """``(exited_at, clean)`` from the unit's own journal, for a unit systemd has forgotten.

    The exit is the latest one whose invocation did work; a no-work start is skipped, see below.

    systemd garbage-collects an inactive unit that nothing references, and then ``systemctl show`` reports Result=success
    with blank exit timestamps. Such a unit recovered at 2026-11-12 16:44:24Z (journal: "Finished ... engine exit 0") but
    stayed RED because no timestamp was readable (the failure-recovered path needs one). The journal keeps the exit:
    systemd logs "Finished <unit>" for a clean run and "Failed with result" / "Failed to start" otherwise. The latest
    such event decides. None when journalctl cannot answer or no exit event is retained.

    A wake that printed a no-work outcome (``NO_WORK_WAKE_OUTCOMES``) in the same invocation ran nothing: its
    "Finished" is not recovery evidence, so the reader walks back past it to the latest invocation that did work.
    Only outcome lines between the two adjacent exit events count, so neither a previous run's ``busy`` can
    poison a later real run that printed nothing before it was cut, nor a later ``skipped (nothing owed)``
    erase the real run that already recovered the unit (2026-12-20: witness reconciled at 22:33:04Z, then
    skipped twice, and stayed RED until 23:42Z). A failed exit is never skipped: a no-work line before it
    does not turn the failure into a clean recovery (review, 2026-12-23).
    """
    # ``journalctl -g`` matches the message field, so the wake's own line is matched by ``^wake ``; the
    # short-unix prefix keeps its epoch second first for the timestamp read below.
    try:
        result = subprocess.run(["journalctl", "--user", "-u", unit, "-o", "short-unix", "--no-pager", "-n", "50",
                                 "-g", "^Finished |Failed with result|Failed to start|^wake "],
                                capture_output=True, text=True, errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if result.returncode:
        return None
    events = []
    for line in result.stdout.splitlines():
        stamp = line.partition(" ")[0]
        try:
            at = float(stamp)
        except ValueError:
            continue
        if "]: wake " in line:
            # "wake <role>: <outcome> (<detail>)": the outcome is the first token after the role's colon.
            outcome = line.split("]: wake ", 1)[1].partition(":")[2].split(None, 1)
            events.append((at, "no-work" if outcome and outcome[0] in NO_WORK_WAKE_OUTCOMES else "work"))
        elif "]: Finished " in line:
            events.append((at, "finished"))
        else:
            events.append((at, "failed"))
    # journalctl prints newest first; order by the timestamp so the sequence reads chronologically.
    events.sort(key=lambda event: event[0])
    exits = [i for i, (_, kind) in enumerate(events) if kind in ("finished", "failed")]
    if not exits:
        return None
    # Walk back from the newest exit to the latest invocation that did work; a no-work run proves nothing
    # either way, so it must not hide an earlier real recovery or an earlier failure.
    latest = exits[-1]
    for position in reversed(range(len(exits))):
        index = exits[position]
        at, kind = events[index]
        previous_exit = exits[position - 1] if position > 0 else -1
        if kind == "finished" and any(event_kind == "no-work" for _, event_kind in events[previous_exit + 1:index]):
            continue
        return at, kind == "finished"
    return events[latest][0], False


def failure_signal(name):
    """True for a failure incident's signal name (``failed-...``); other signals are not failure incidents."""
    return name.startswith("failed-")


def unit_properties(unit, *names):
    """systemd's values for ``names`` on ``unit``: a dict of the properties systemd answered.

    External unit text is decoded at this boundary. A property systemd does not
    answer for is absent from the dict; a systemctl that cannot say yields an
    empty dict, so the caller keeps the reading unknown rather than inventing it.
    """
    try:
        result = subprocess.run(["systemctl", "--user", "show", unit, "-p", ",".join(names)],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {}
    if result.returncode:
        return {}
    values = {}
    for line in result.stdout.splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() in names:
            values[name.strip()] = value.strip()
    return values


def failure_signature(unit):
    """Only stable systemd failure classes, never timestamps or journal prose.

    A report started by ``OnFailure=`` receives the failed invocation's class as
    ``MONITOR_SERVICE_RESULT``/``MONITOR_EXIT_CODE``/``MONITOR_EXIT_STATUS``
    (systemd.exec), frozen at the failure. Prefer it: ``systemctl show`` reads the
    unit's *current* properties, and the producer's restart can reset them to
    ``Result=success|ExecMainCode=0|ExecMainStatus=0`` before this runs (2026-12-21
    05:15Z: a timed-out readings producer was reported as a success). Read the
    unit only when the monitor variables are absent (a manual ``mishe failed``), and
    never accepts the reset ``Result=success|ExecMainStatus=0`` state as a failure
    class: if the fallback sees it, the unit already restarted and the class is UNKNOWN.
    """
    monitor = os.environ
    if monitor.get("MONITOR_SERVICE_RESULT"):
        fields = (("Result", "MONITOR_SERVICE_RESULT"), ("ExecMainCode", "MONITOR_EXIT_CODE"),
                  ("ExecMainStatus", "MONITOR_EXIT_STATUS"))
        if all(monitor.get(name) for _, name in fields):
            return "|".join(f + "=" + monitor[name] for f, name in fields)
    try:
        result = subprocess.run(["systemctl", "--user", "show", unit, "-p",
                                 "Result,ExecMainCode,ExecMainStatus"], capture_output=True, text=True, timeout=10)
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        fields = ("Result", "ExecMainCode", "ExecMainStatus")
        if result.returncode or any(not values.get(f) for f in fields):
            return "UNKNOWN-systemd-failure-class"
        signature = "|".join(f + "=" + values[f] for f in fields)
        if values["Result"] == "success" and values["ExecMainStatus"] == "0":
            # A report can outlive the failed invocation (a producer restarts while the
            # report runs), and systemctl show then reads the reset Result=success|0|0.
            # Never store that as a failure class: an absent MONITOR_* environment is the
            # observation, and UNKNOWN is honest. 2026-12-21 17:58Z gpu-free and 18:42Z
            # vartmp-fs-stall incidents both recorded the false success this way.
            print(f"mishe: failure signature for {unit}: MONITOR_* absent and systemctl "
                  f"show reports a restarted unit ({signature}); recording UNKNOWN",
                  file=sys.stderr)
            return "UNKNOWN-systemd-failure-class"
        return signature
    except (OSError, subprocess.SubprocessError):
        return "UNKNOWN-systemd-failure-class"


def git(repo, *args):
    if repo is None:
        raise ValueError("no repository configured")
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise ValueError(f"git {args[0]} exit {out.returncode}: {out.stderr[:300]}")
    return out.stdout


def head(repo):
    return git(repo, "rev-parse", "HEAD").strip()


def commit_time(repo, sha):
    return int(git(repo, "show", "-s", "--format=%ct", sha).strip())



def commits_since(repo, when, path):
    """SHAs of commits touching ``path`` dated at or after ``when`` (epoch seconds).

    ``git log --since`` compares whole-second commit dates, so widen by one second: a peer can
    land in the cut's own second, and its caller compares bytes anyway. A bare epoch is not a
    date Git parses, so format ISO or the filter silently selects nothing.
    """
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when - 1))
    return git(repo, "log", "--format=%h", "--since", since, "--", path).split()


def commit_file_bytes(repo, sha, path):
    """The file's bytes in commit ``sha``, or None when that commit does not hold the path."""
    out = subprocess.run(["git", "-C", str(repo), "show", f"{sha}:{path}", "--"], capture_output=True, timeout=30)
    if out.returncode:
        return None
    return out.stdout

def dirty(repo):
    # -z preserves spaces and newlines in filenames. Include untracked files.
    unstaged = git(repo, "ls-files", "-z", "--modified", "--others", "--exclude-standard")
    staged = git(repo, "diff", "--cached", "--name-only", "-z", "HEAD")
    return sorted(set(x for x in (unstaged + staged).split("\0") if x))


def index_entries(repo):
    entries = {}
    for item in git(repo, "ls-files", "--stage", "-z").split("\0"):
        if not item:
            continue
        metadata, name = item.split("\t", 1)
        mode, blob, stage = metadata.split()
        entries.setdefault(name, []).append(dict(mode=mode, blob=blob, stage=stage))
    return entries


def is_ancestor(repo, ancestor, descendant):
    """True when ``ancestor`` is reachable from ``descendant``. Exit 1 is the
    honest "no", not a failure; only a real Git error (unknown revision, ...) raises."""
    out = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", ancestor, descendant],
                         capture_output=True, text=True, timeout=30)
    if out.returncode not in (0, 1):
        raise ValueError(f"git merge-base exit {out.returncode}: {out.stderr[:300]}")
    return out.returncode == 0


def new_commits(repo, before, after, role, key):
    # A rewind -- ``after`` reachable from ``before`` -- removed the commits made
    # during the wake, so there is no honest range and the caller must record
    # UNKNOWN. A rewrite -- ``after`` a sibling of ``before`` because the shared tip
    # was amended or reset under the wake (observed 2026-11-11 00:55Z and 01:06Z) --
    # still has its new commits reachable from ``after`` alone, so enumerate them;
    # ``before..after`` is that set. Requiring ``before`` to be an ancestor threw the
    # work away as a spurious UNKNOWN.
    if before != after and is_ancestor(repo, after, before):
        raise ValueError(f"head rewound during the wake: {after} is an ancestor of {before}")
    commits = git(repo, "rev-list", "--reverse", f"{before}..{after}").splitlines()
    own = []
    for sha in commits:
        text = git(repo, "show", "-s", "--format=%B", sha)
        trailers = subprocess.run(["git", "interpret-trailers", "--parse"], input=text,
                                 capture_output=True, text=True, check=True).stdout.splitlines()
        wakes = [x.removeprefix("Mishe-Wake: ") for x in trailers if x.startswith("Mishe-Wake: ")]
        roles = [x.removeprefix("Mishe-Role: ") for x in trailers if x.startswith("Mishe-Role: ")]
        if wakes == [key] and roles == [role]:
            own.append(sha)
    return commits, own


def commit_role(repo, sha):
    text = git(repo, "show", "-s", "--format=%B", sha)
    result = subprocess.run(["git", "interpret-trailers", "--parse"], input=text,
                            capture_output=True, text=True, check=True)
    lines = result.stdout.splitlines()
    roles = [x.removeprefix("Mishe-Role: ") for x in lines if x.startswith("Mishe-Role: ")]
    wakes = [x.removeprefix("Mishe-Wake: ") for x in lines if x.startswith("Mishe-Wake: ")]
    return roles[0] if len(roles) == len(wakes) == 1 else None


def wake_time(key):
    try:
        prefix, role, number = key.rsplit("-", 2)
        return int(number) / 1e9 if key.startswith("wake-") else None
    except (ValueError, TypeError):
        return None


def wake_role(key):
    """The role a wake key names (``wake-ROLE-N``), or None when it is not a wake key."""
    try:
        prefix, rest = key.split("-", 1)
        role, number = rest.rsplit("-", 1)
        int(number)
    except (ValueError, TypeError):
        return None
    return role if prefix == "wake" and role else None


def wake_file_key(path):
    """The wake key (``wake-ROLE-N``) a ``wakes/`` file belongs to, whatever its suffix."""
    name = path.name
    for suffix in (".prompt.md", ".snapshot.json"):
        if name.endswith(suffix):
            return name.removesuffix(suffix)
    return name[: name.find(".")] if "." in name else name


def snapshot_key(path):
    return path.name.removesuffix(".snapshot.json")


def work_start_key(path):
    return path.name.removesuffix(".work-start.json")


def full_sha(repo, value):
    import re
    if not re.fullmatch("[0-9a-f]{40}", value): raise ValueError("release needs a full commit SHA")
    resolved = git(repo, "rev-parse", value + "^{commit}").strip()
    if resolved != value: raise ValueError("release SHA mismatch")
    return value


def changed_paths(repo, before, after):
    return [p for p in git(repo, "diff", "--name-only", "-z", before, after).split("\0") if p]


def commits_after(repo, before, after=None):
    """Commit SHAs after ``before`` up to ``after`` (default HEAD), oldest first.

    A shallow clone whose boundary is newer than ``before`` cannot walk
    ``before..after`` even though ``before`` may be an ancestor: git answers
    "Invalid revision range". Name that cause instead of a bare git error.
    """
    after = after or "HEAD"
    try:
        return [c for c in git(repo, "rev-list", "--reverse", f"{before}..{after}").splitlines() if c]
    except ValueError as exc:
        if "Invalid revision range" not in str(exc):
            raise
        shallow = Path(repo) / ".git" / "shallow"
        if shallow.is_file():
            raise ValueError(
                f"git history is shallow: {before[:7]}..{after} cannot be walked because "
                f"{shallow} cuts the history; deepen it (git -C {repo} fetch --deepen=…)") from exc
        raise


def argv_file(path):
    from .state_files import read_json
    value = read_json(path)
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x and "\0" not in x for x in value):
        raise ValueError("command file needs a nonempty JSON argv array")
    return value



def clean_tree(repo):
    return not git(repo, "status", "--porcelain").strip()


def release_classification(paths):
    """Every change takes the one delivery path (operator policy, 2026-11-14).

    There is no strong path any more: delivery is automatic and never waits for a reviewer. The
    deterministic check, activation, observation of the live consumers and automatic rollback gate
    every change; review is asynchronous evidence after the pin moves.
    """
    return "ordinary"


def tree_files(repo):
    return [x for x in git(repo,"ls-files","-z","--cached","--others","--exclude-standard").split("\0") if x]



def trial_args():
    import argparse
    parser=argparse.ArgumentParser(description="Deterministic useful-work checkpoint producer")
    parser.add_argument("--home",type=Path,required=True)
    return parser.parse_args()


def pythonpath_entries(environment_text):
    """PYTHONPATH values in a ``systemctl show -p Environment`` line (external text, decoded at this boundary)."""
    return [word[len("PYTHONPATH="):] for word in str(environment_text).split() if word.startswith("PYTHONPATH=")]


def _arm_unit_for(expected):
    """The ``<prefix>-arm.service`` whose home names ``expected``'s release.

    Plants share one user manager with different prefixes (``mishe-``,
    ``tgft-``, ...). Probing ``mishe-arm`` for a tgft promotion always
    failed the PYTHONPATH comparison (tgft deliver 18:44Z). Derive the
    home from the expected path (…/<home>/releases/<sha>/src or
    …/<home>/runtime/current/src) and match MISHE_SEED_HOME in the
    installed units; fall back to mishe-arm when nothing names that home.
    """
    expected = Path(expected)
    home = None
    parts = expected.parts
    for marker in ("releases", "runtime"):
        if marker in parts:
            idx = parts.index(marker)
            if idx > 0:
                home = Path(*parts[:idx])
            break
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    try:
        paths = sorted(unit_dir.glob("*-arm.service"))
    except OSError:
        paths = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        home_key = "Environment=MISHE_SEED_HOME="
        installed_home = next((line[len(home_key):].strip() for line in text.splitlines()
                               if line.startswith(home_key)), "")
        if home and installed_home and Path(installed_home).resolve() == home.resolve():
            return path.name
    return "mishe-arm.service"

def invoke_arm_consumer(expected, *, deadline=None):
    """Exercise a future oneshot invocation; never restart an active worker.

    With a shared observer deadline each systemctl call is capped at the budget remaining for it,
    and a success that completes after the budget is gone is still an UNKNOWN, never a pass.
    """
    unit = _arm_unit_for(expected)
    def prop(name):
        return subprocess.check_output(
            ["systemctl", "--user", "show", unit, "-p", name, "--value"],
            text=True, timeout=deadline_left(deadline, 10, "arm consumer properties")).strip()
    if prop("ActiveState") not in ("inactive", "failed"):
        raise ValueError("arm consumer already active; cannot prove a fresh invocation")
    # The unit names runtime/current (a symlink), the caller names the release: compare the real directories.
    wanted = Path(expected).resolve()
    if not any(Path(v).resolve() == wanted for v in pythonpath_entries(prop("Environment"))):
        raise ValueError("arm consumer does not use intended release")
    before = prop("ExecMainStartTimestampMonotonic")
    # A failed arm start (start-limit-hit from the delivery's own repeated arm starts: tgft
    # rollback probe 2026-12-12) would refuse this fresh invocation before it runs; arm is
    # idempotent, so clear the failure latch first. Best-effort: a reset refusal must not
    # mask the start's own outcome.
    subprocess.run(["systemctl", "--user", "reset-failed", unit], capture_output=True,
                   timeout=deadline_left(deadline, 10, "arm consumer reset"))
    subprocess.run(["systemctl", "--user", "start", unit], check=True, capture_output=True,
                   timeout=deadline_left(deadline, 60, "arm consumer start"))
    after = prop("ExecMainStartTimestampMonotonic")
    if not after.isdecimal() or int(after) <= int(before or "0") or prop("Result") != "success" or prop("ExecMainStatus") != "0":
        # A host-containment latch condition-skips every plant unit: `systemctl start` still
        # exits 0 but nothing runs, so name the latch instead of a generic UNKNOWN
        # (22b38d71 promotion rolled back at 03:05Z with the guard tripped). An unknown unit
        # also reports ConditionResult=no, so the latch wording needs LoadState=loaded
        # (fleet_budget._probe_problem makes the same distinction).
        if (prop("ConditionResult") == "no" and prop("ActiveState") in ("inactive", "failed")
                and prop("LoadState") == "loaded"):
            raise ValueError("arm consumer start was condition-skipped: the host containment guard is latched")
        raise ValueError("fresh arm consumer invocation was not observed successful")
    check_deadline(deadline, "arm consumer")
    return dict(unit=unit, started_monotonic=after, pythonpath=str(expected), result="success")

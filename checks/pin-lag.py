#!/usr/bin/env python3
"""Detector: the running pin trails committed main by a bounded age.

Reads the pin (readlink of SITE/runtime/current, no writes) and local main. The age is the commit
time of the oldest commit on main that is not yet in the pinned release. It is GREEN under
--green-age (default 60 min), AMBER up to --red-age (default 3 h), RED beyond that — except while
a promotion is still running (a live work/releases record in a non-terminal phase that is moving
this HEAD, or a sibling plant's such record while its delivery unit holds the shared host):
then the lag is progress and reads GREEN with the run's stage, up to --red-age.

It also reports the stage and last failure reason of the newest delivery run log, with how long ago
that run started, so a lagging pin says where it stopped instead of only that it lags. Stages:
check, review, apply, verify. When nothing is being promoted, it appends the delivery-cadence
signal's own last decision while that line is fresh (inside the signal's max_age): a lag that waits
on a gate reads as that gate, not as a stale stage of an earlier run.

Exit status:
  0  GREEN   the pin is main's HEAD, or the oldest unreleased commit is younger than --green-age,
             or a promotion of this HEAD is in flight and younger than --red-age
  1  AMBER   older than --green-age, not yet older than --red-age, no promotion in flight
  2  RED     the oldest unreleased commit is older than --red-age (even with a promotion in flight)
  3  UNKNOWN no pin, the pin is not a commit in this clone, or it is not an ancestor of HEAD
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

GREEN_AGE_S = 60 * 60.0
RED_AGE_S = 3 * 3600.0
DELIVERY_DIR = Path("operator/plans/moving-pin-20261105/delivery")
DELIVERY_RECORDS = Path("work/releases")
STAGE_PATTERNS = [
    ("verify", re.compile(r"verify exit|verify did not|delivery not verified")),
    ("apply", re.compile(r"apply exit|apply\b")),
    ("review", re.compile(r"review not clear|gate check: phase=|review-unavailable")),
    ("check", re.compile(r"check started|waiting up to|retarget|check failed|check-failed|\"phase\": \"checking\"")),
]
LEGEND_MARK = "verified-or-nothing-to-do"
# The delivery wrapper prints a one-line exit-code legend as the run log's last line, e.g.
# "[promote exit 0: 0 delivered, 2 could not start, 3 not delivered ...]". It names what each exit
# code means, not this run's result, so it must not be read as the stage or the failure reason.
LEGEND_PATTERN = re.compile(r"^\[(?:promote|deliver(?:\.sh)?) exit \d")
FAILURE_PATTERN = re.compile(r"exit [1-9]|not clear|refused|failed|unavailable|still busy|did not deliver")
# The single promote path writes its result as a JSON record; its "phase" is the run's own outcome
# (the exit-code legend is not). Map what the record says to the reported stage and failure reason.
PHASE_STAGE = {
    "checking": "check", "check-failed": "check",
    "check-mutated-source": "check", "check-mutated-command": "check",
    "waiting-for-wakes": "activate", "delivery-busy": "activate", "activating": "activate",
    "review": "review", "review-failed": "review",
    "applying": "apply", "applied": "apply", "apply-failed": "apply",
    "verified": "verify", "delivered": "verify", "rolled-back": "verify", "verify-failed": "verify",
}
# Phases a promote writes while it is still working. A record in one of these is a live run, not a
# result: the pin is about to move, so a lagging pin is progress rather than a fault. ``delivery-busy``
# is deliberately absent: the promote writes it only as it gives up, so a record in that phase is a
# dead run, not a live one (2026-11-17: counting it as live let a delivery that never started read
# "delivery in flight" for up to red_age while the outcome signal still said VERIFIED).
IN_FLIGHT_PHASES = frozenset({"checking", "waiting-for-wakes", "activating",
                              "review", "applying"})
PHASE_FAILURE = {
    "check-failed": "check failed",
    "check-mutated-source": "committed source changed during checks",
    "check-mutated-command": "command changed during check",
    "delivery-busy": "delivery lock was not free in time",
    "review-failed": "review not clear",
    "apply-failed": "apply failed",
    "verify-failed": "verify failed",
    "rolled-back": "observation failed, rolled back",
}


def git(repo: Path, *args: str, timeout: float = 30.0) -> tuple[int, str]:
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout,
                              env={"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin",
                                   "HOME": str(Path.home())})
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)
    return done.returncode, done.stdout.strip() if done.returncode == 0 else (done.stderr.strip() or done.stdout.strip())


def pinned_sha(home: Path) -> tuple[str | None, str]:
    link = home / "runtime" / "current"
    if not link.is_symlink():
        return None, "no runtime/current symlink"
    target = link.readlink().name
    if not re.fullmatch(r"[0-9a-f]{40}", target):
        return None, f"pin does not name a full commit: {target[:40]}"
    return target, ""

def source_repo(home: Path, repo: Path) -> Path:
    """The clone that holds the pin SHA.

    The site clone (``home.parent``) for a single-repo plant. For a plant
    pinned from another repository (tgft: pin is a main-repo commit, site
    checkout is finest-tunes), the pin's own worktree names that clone via
    ``--git-common-dir``; reading lag in the site clone only ever answered
    UNKNOWN ("pin is not a commit in this clone").
    """
    pin, _ = pinned_sha(home)
    if not pin:
        return repo
    if git(repo, "cat-file", "-e", f"{pin}^{{commit}}")[0] == 0:
        return repo
    code, common = git(home / "runtime" / "current", "rev-parse", "--path-format=absolute", "--git-common-dir")
    if code != 0 or not common.strip():
        return repo
    return Path(common.strip()).parent


def newest_run_log(delivery: Path) -> Path | None:
    logs = sorted(delivery.glob("deliver-run-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    return logs[0] if logs else None

CADENCE_SIGNAL = "delivery-cadence"
"""The duty that starts promotions; its ``.detail`` is the last decision it printed."""
CADENCE_MAX_AGE_S = 600.0
"""Registration default for that signal (``signals/registry.json``); used when it is unreadable."""
CADENCE_STAMP = re.compile(r"^\[\d{2}:\d{2}:\d{2}\]\s*")


def _log_age(log: Path | None, now: float) -> str:
    """How long ago the newest run log started, so a finished run's stage is not read as current."""
    try:
        age = now - log.stat().st_mtime
    except (AttributeError, OSError):
        return ""
    return f" (run started {age / 60:.0f} min ago)"


def cadence_decision(home: Path, now: float) -> str:
    """The cadence's last printed decision, when that decision is still fresh, else "".

    Only a fresh line is quoted: the cadence runs every few minutes and rewrites its detail, so an
    old detail is a cadence that stopped (its own signal ages UNKNOWN, and quoting residue would
    hide that). The bound is the signal's registered ``max_age`` so the quote cannot outlive the
    reading it belongs to; an unreadable registry falls back to the registration default below.
    """
    detail_path = Path(home) / "signals" / f"{CADENCE_SIGNAL}.detail"
    try:
        written = detail_path.stat().st_mtime
        text = detail_path.read_text(errors="replace")
    except OSError:
        return ""
    max_age = CADENCE_MAX_AGE_S
    try:
        entry = json.loads((Path(home) / "signals" / "registry.json").read_text(errors="replace"))
        registered = entry.get(CADENCE_SIGNAL, {}).get("max_age") if isinstance(entry, dict) else None
        if isinstance(registered, (int, float)) and registered > 0:
            max_age = float(registered)
    except (OSError, ValueError, AttributeError):
        pass
    if not 0 <= now - written <= max_age:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    # The producer stamps the line "[HH:MM:SS] <decision>"; the age computed here is the same fact
    # in minutes and cannot disagree with it, so the stamp is dropped rather than printed twice.
    decision = CADENCE_STAMP.sub("", lines[-1]).strip()
    if not decision:
        return ""
    return f"cadence last decision {(now - written) / 60:.0f} min ago: {decision[:200]}"


def promote_record(text: str) -> dict | None:
    """The JSON result record the single promote path prints, or None for a legacy or empty log."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        record = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return record if isinstance(record, dict) and "phase" in record else None


def record_stage_and_failure(record: dict) -> tuple[str, str]:
    phase = record.get("phase")
    failure = PHASE_FAILURE.get(phase, "")
    check = record.get("check")
    if phase == "check-failed" and isinstance(check, dict) and check.get("timed_out"):
        # A timeout is not a failing test: the check was killed at its hang net, so the
        # next step is to read the faulthandler dump for the hung frame, not the test
        # names. 2026-12-16: d155da07's check hung 1500 s in device_sleep_pattern and
        # this line said only "check failed", so the cause took digging into the log.
        bound = check.get("timeout_s")
        failure = f"check timed out after {bound:g} s" if isinstance(bound, (int, float)) else "check timed out"
    sha = str(record.get("sha") or "")
    if failure and sha:
        failure = f"{failure} ({sha[:8]})"
    return PHASE_STAGE.get(phase, "unknown"), failure[:200]


RECORD_STAMP = re.compile(r"-(\d{9,})\.json$")


def _record_stamp(path: Path) -> float:
    """Ordering key for a promotion record: its creation time, from the name when it carries one.

    ``release_promotion`` names every record ``<sha>-<created_at ns>.json``, so ordering needs no
    content read (checked over all 1137 records in the live store: every name matched its own
    ``created_at``). An older or foreign record without that suffix falls back to its mtime.
    """
    match = RECORD_STAMP.search(path.name)
    if match:
        return int(match.group(1)) / 1e9
    try:
        return path.stat().st_mtime
    except OSError:
        return float("-inf")


def newest_record(home: Path) -> dict | None:
    """The newest promote result record, or None. Its ``phase`` is the run's live state: a
    promote that is still running has already written ``checking``/``waiting-for-wakes`` while
    its wrapper log stays empty (the record JSON is printed only when the run returns).

    Candidates are ordered by the timestamp in their name and parsed newest-first, stopping at
    the first record that has a ``phase``: reading and decoding all 1206 records twice per run
    cost 40 s of this check's 42 s (profile, 2026-12-15), while this reads one or two.
    """
    paths = sorted((home / DELIVERY_RECORDS).glob("*.json"), key=_record_stamp, reverse=True)
    for path in paths:
        try:
            record = json.loads(path.read_text(errors="replace"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and "phase" in record:
            return record
    return None


def last_stage_and_failure(home: Path, log: Path | None) -> tuple[str, str]:
    if log is None:
        return "unknown", "no delivery run log"
    text = log.read_text(errors="replace")
    record = promote_record(text)
    if record is not None:
        return record_stage_and_failure(record)
    # The wrapper log is empty until the run returns, so a still-running promote has no record
    # in it: read the live record the promote path already wrote for this run — a record created
    # at or after the log started belongs to it, an older one is a previous, already-reported run.
    try:
        started = log.stat().st_mtime
    except OSError:
        started = None
    live = newest_record(home)
    if live is not None and started is not None:
        created = live.get("created_at")
        if isinstance(created, (int, float)) and created >= started:
            return record_stage_and_failure(live)
    # A legacy (retired deliver.sh) or still-running log has no record: scan its own lines, skipping
    # the exit-code legend the wrapper prints last (it names every code, not this run's result).
    stage = "unknown"
    failure = ""
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln or LEGEND_MARK in ln or LEGEND_PATTERN.match(ln):
            continue
        for name, pat in STAGE_PATTERNS:
            if pat.search(ln):
                stage = name
                break
        if FAILURE_PATTERN.search(ln):
            failure = ln
    return stage, failure[:200]


def in_flight(home: Path, now: float, red_age: float = RED_AGE_S) -> tuple[str, str] | None:
    """The promotion that is still running, as (stage, sha), or None.

    The single promote path writes a ``work/releases`` record when it starts and updates its
    ``phase`` in place as the run advances; a non-terminal phase means the pin is being moved
    right now. A record older than ``red_age`` is not trusted as live: a promote that died
    without finishing leaves its phase behind, and no delivery takes that long to show progress.
    Age alone is not enough either: concurrent promotions created seconds apart can leave a
    superseded retry in ``waiting-for-wakes`` while the delivered one moves the pin
    (2026-12-14 ca31eafa/a96c771c), and its process is gone long before ``red_age``. When
    canonical liveness (``promote_is_live``) definitely says the process is dead, the record
    is not in flight; when liveness is untellable (None), the age bound above still applies.
    """
    record = newest_record(home)
    if record is None or record.get("phase") not in IN_FLIGHT_PHASES:
        return None
    created = record.get("created_at")
    if not isinstance(created, (int, float)) or now - created > red_age:
        return None
    if promote_is_live(record) is False:
        return None
    return PHASE_STAGE.get(str(record.get("phase")), "unknown"), str(record.get("sha") or "")


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def promote_is_live(promote: dict) -> bool | None:
    """Whether the promotion that wrote ``promote`` is still running: True, False, or None
    when this cannot be told (no recorded pid and the process table is unreadable).

    Canonical for every reader of work/releases records (pin-delivery, dispatch-wait,
    delivery-cadence): a record's pid if it has one, else its sha in the process table.
    A sibling plant's delivery unit is not this promotion: matching any running delivery
    unit would call a dead record live whenever another plant happens to be delivering.

    Driven first by the record's own boot evidence: a record written before this boot
    belongs to a process the reboot ended, so its RUNNING phase can never advance
    (2026-12-14: 7579065b read "checking" for 3 h after the 12:09Z reboot).
    """
    pid = promote.get("pid")
    if isinstance(pid, int) and not isinstance(pid, bool):
        return pid_alive(pid)
    created = promote.get("created_at")
    if isinstance(created, (int, float)) and not isinstance(created, bool) and predates_boot(float(created)):
        return False
    sha = str(promote.get("sha") or "")
    if not sha:
        return None
    try:
        done = subprocess.run(["pgrep", "-af", f"release advance.*--sha {sha}"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode not in (0, 1):
        return None
    # The pattern names the promotion argv, so this probe (which carries the sha but not
    # "release advance --sha") cannot match itself; exclude self pid anyway for hand runs
    # whose shell line contains both (2026-12-14 smoke).
    return any(line.split()[0].isdigit() and int(line.split()[0]) != os.getpid()
               for line in done.stdout.splitlines() if line.split())


def predates_boot(created_at: float, now: float | None = None,
                  uptime_path: Path = Path("/proc/uptime")) -> bool:
    """True when ``created_at`` (wall clock) is older than this boot, so its process cannot live.

    /proc/uptime's first field is the boot age in seconds. Untellable (missing or
    malformed uptime) is False: only positive evidence of a reboot may call a record
    dead, the same rule as untellable liveness. A clock step shifts the derived boot
    instant, so this is one more reason a record is dead, never the only one.
    """
    try:
        uptime = float(uptime_path.read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return False
    if not 0 <= uptime <= 400 * 24 * 3600:
        return False
    clock = time.time() if now is None else now
    return created_at < clock - uptime

SIBLING_UNIT_GLOBS = ("moving-pin-delivery-*", "genome-deliver-*", "*-moving-pin-delivery-*")
"""Transient delivery units on the shared user manager; mirrors delivery-cadence's RUNNING_UNITS."""


def _systemctl_show(unit: str, *props: str) -> dict[str, str]:
    try:
        done = subprocess.run(
            ["systemctl", "--user", "show", unit, *(f"-p{p}" for p in props)],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return {}
    if done.returncode != 0:
        return {}
    out: dict[str, str] = {}
    for ln in done.stdout.splitlines():
        if "=" in ln:
            key, val = ln.split("=", 1)
            out[key] = val
    return out


def sibling_homes() -> list[Path]:
    """Site homes named by a running delivery unit's promote-head argv, deduplicated.

    All plants share one user manager, and the cadence refuses to start beside any
    sibling's check stage (memory PSI ~61 on 2026-12-12). A sibling unit's ExecStart
    names ``<SITE>/operator/delivery/promote-head*.sh``; that SITE's live record is
    the evidence this pin is legitimately waiting, not stalled.
    """
    try:
        done = subprocess.run(
            ["systemctl", "--user", "list-units", "--no-legend",
             "--state=activating,active,running",
             "--plain", "--no-ask-password", *SIBLING_UNIT_GLOBS],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0 or not done.stdout:
        return []
    homes: list[Path] = []
    for ln in done.stdout.splitlines():
        fields = ln.split()
        if not fields:
            continue
        unit = fields[0]
        if not unit.endswith(".service"):
            continue
        exec_start = _systemctl_show(unit, "ExecStart").get("ExecStart", "")
        match = re.search(r"(/[^ \t]*?)/operator/delivery/promote-head[^ \t]*\.sh", exec_start)
        if match:
            home = Path(match.group(1))
            if home not in homes:
                homes.append(home)
    return homes


def sibling_flight(home: Path, now: float, red_age: float = RED_AGE_S) -> tuple[str, str, Path] | None:
    """A sibling plant's live record as (stage, sha, sibling home), or None.

    Same trust bar as ``in_flight``: non-terminal phase and younger than ``red_age``;
    the caller still checks the sha is an ancestor of this HEAD. The sibling home is
    returned so its own newest delivery attempts, not this site's unrelated log, can
    explain a waiting pin.

    A sibling serves at most once per ``red_age``: measured 2026-12-13, tgft's
    promotions ran back to back (08:59-12:13Z) and this pin read GREEN "waiting"
    for 90 min while the oldest unreleased commit crossed its GREEN bound. A
    sibling record older than ``red_age`` is therefore not a wait but a stall on
    the shared host, and this pin's lag goes back to its own age colour.
    """
    for sib in sibling_homes():
        if sib == Path(home):
            continue
        flight = in_flight(sib, now, red_age)
        if flight is not None:
            return flight[0], flight[1], sib
    return None


def sibling_in_flight(home: Path, now: float, red_age: float = RED_AGE_S) -> tuple[str, str] | None:
    flight = sibling_flight(home, now, red_age)
    return flight[:2] if flight is not None else None


def sibling_last_failure(sib: Path) -> str:
    """The newest recorded failure among a sibling's recent delivery attempts, or "".

    Reads only the sibling's own delivery logs (its operator/delivery directory, or
    this site's plans path when that is where it writes). A still-running attempt's
    empty log is skipped to its live record; an empty failure there does not erase
    the previous completed attempt's timeout, which is the evidence the waiting pin
    needs (2026-12-26: bssh timed out twice at 1500 s while main pin-lag said "last
    failure: none in newest run log" because it read main's own log).
    """
    logs: list[Path] = []
    for sub in (Path("operator/delivery"), DELIVERY_DIR):
        logs.extend((sib / sub).glob("deliver-run-*.log"))
    for log in sorted(set(logs), key=lambda p: p.stat().st_mtime, reverse=True)[:6]:
        _, failure = last_stage_and_failure(sib, log)
        if failure:
            return failure
    return ""


def evaluate(home: Path, now: float, green_age: float = GREEN_AGE_S, red_age: float = RED_AGE_S) -> tuple[int, list[str]]:
    repo = source_repo(home, home.parent)
    code, head = git(repo, "rev-parse", "HEAD")
    if code != 0:
        return 3, [f"cannot read local HEAD: {head[:120]}"]
    pin, why = pinned_sha(home)
    if pin is None:
        return 3, [why]
    if pin == head:
        return 0, [f"pin {pin[:8]} is HEAD"]
    if git(repo, "cat-file", "-e", f"{pin}^{{commit}}")[0] != 0:
        return 3, [f"pin {pin[:8]} is not a commit in this clone"]
    if git(repo, "merge-base", "--is-ancestor", pin, head)[0] != 0:
        return 3, [f"pin {pin[:8]} is not an ancestor of HEAD {head[:8]}"]
    code, rows = git(repo, "log", f"{pin}..{head}", "--format=%ct")
    if code != 0:
        return 3, [f"cannot list unreleased commits: {rows[:160]}"]
    times = sorted(int(t) for t in rows.split() if t.isdigit())
    if not times:
        return 0, [f"pin {pin[:8]} has no unreleased commit"]
    age = now - times[0]
    log = newest_run_log(home / DELIVERY_DIR)
    stage, failure = last_stage_and_failure(home, log)
    detail = [
        f"pin {pin[:8]} trails HEAD {head[:8]} by {len(times)} commit(s); oldest unreleased is {age / 60:.0f} min old",
        f"last delivery stage: {stage}{_log_age(log, now)}",
        f"last failure: {failure or 'none in newest run log'}",
    ]
    flight = in_flight(home, now, red_age)
    sibling = False
    sibling_home: Path | None = None
    if flight is None:
        # A sibling plant's promotion holds the shared host: this pin cannot start
        # (cadence skips), so its lag is waiting, not a stall. Same ancestor gate.
        sib_flight = sibling_flight(home, now, red_age)
        sibling = sib_flight is not None
        if sib_flight is not None:
            flight = sib_flight[:2]
            sibling_home = sib_flight[2]
    if flight is not None:
        fstage, fsha = flight
        # Only a run that is moving HEAD (or a commit on the way to it) explains this lag; a record
        # naming anything else is not this pin's delivery. A run naming the pin itself is a
        # duplicate promotion of what is already delivered (2026-12-15 10:17Z: a second
        # promotion of 922310a6 activating while the pin already named it, masking 5 unreleased
        # commits): it moves nothing past the pin, so it cannot explain HEAD lag either.
        if not fsha or fsha == pin or git(repo, "cat-file", "-e", f"{fsha}^{{commit}}")[0] != 0 \
                or git(repo, "merge-base", "--is-ancestor", fsha, head)[0] != 0:
            flight = None
        else:
            where = " (sibling plant)" if sibling else ""
            detail.insert(1, f"delivery in flight: {fstage} for {fsha[:8]}{where}")
            if sibling_home is not None:
                sfailure = sibling_last_failure(sibling_home)
                if sfailure:
                    detail.insert(3, f"sibling last failure: {sfailure}")
    if flight is None:
        # Nothing is being promoted: the lag is a wait, so name what is waiting it. The cadence's
        # own last decision is the honest answer when it is fresh (2026-12-19: "wake replay backlog
        # still draining" for 25 min while the stage line quoted a run that had already finished).
        waited = cadence_decision(home, now)
        if waited:
            detail.append(waited)
    if age > red_age:
        # Even a live delivery that has run past --red-age is worth waking a resolver: progress
        # that slow is the fault, not the lag it leaves behind.
        return 2, detail
    if flight is not None:
        return 0, detail
    if age > green_age:
        return 1, detail
    return 0, detail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", "--home", dest="site", type=Path,
                        default=Path(__file__).resolve().parent.parent / ".mishe-tauftauf",
                        help="site home (--home is the name the scheduler coverage check passes)")
    parser.add_argument("--green-age", type=float, default=GREEN_AGE_S)
    parser.add_argument("--red-age", type=float, default=RED_AGE_S)
    args = parser.parse_args(argv)
    code, lines = evaluate(args.site, time.time(), args.green_age, args.red_age)
    state = {0: "GREEN", 1: "AMBER", 2: "RED", 3: "UNKNOWN"}[code]
    print(f"pin-lag {state}")
    for ln in lines:
        print(ln)
    return code


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Producer: the automatic moving-pin cadence, defined in the repository.

Keep the moving pin close to main by starting one small promotion whenever the pin
trails a settled HEAD (operator, 2026-11-14: "deliver as often as possible"). This
logic used to live in a hand-written ``cadence.sh`` under the site's ``operator/``
area, driven by a hand-installed ``mishe-delivery-cadence.timer``: ``mishe sync``
neither generated nor observed it, so a stalled cadence produced silence. Declared
as the ``delivery-cadence`` duty, the timer is generated from ``duties.json`` and
the ``delivery-cadence`` signal ages to UNKNOWN if the cadence stops running.

Starts one promotion when all hold:
  - no promotion, heal or patch gate is already running;
  - no wake skipped by an earlier hold is still awaiting replay (``wake-replay-ledger.json``
    has an entry younger than REPLAY_DRAIN_MAX_S, or an older entry whose wake unit is still
    active/activating, i.e. queued behind saturated slots), so the replay burst drains instead
    of being fenced by the next promotion;
  - the pin trails HEAD and the newest commit is older than SETTLE_S (minds done);
  - HEAD is outside the retry bound, or the latest outcome for it authorizes a retry:
    a delivery-busy launch (no effect), a check-failed promotion older than the bound,
    or a RUNNING record past its hold bound whose promotion process is gone (a dead run);
  - this plant is not deferring one tick to a longer-waiting sibling plant (fairness below).

Siblings share one gate (6c8fc04c2): a promotion runs the whole suite unlocked for
8-13 min, longer than the 600 s tick, so first-come skip starved main all morning
2026-12-13 while tgft promoted back to back. Before launching, this cadence reads
sibling plants' last-served stamps (``delivery-cadence.last`` in their homes, found
via their producer-delivery-cadence units): if a sibling whose pin trails its HEAD
was served earlier than this plant, this plant defers one tick to the earliest
such sibling it has not yet deferred to since that sibling's serve, recording the
set of spent serve stamps in ``delivery-cadence.fair`` (a single-number file from
an older release parses as one spent stamp), so each earlier sibling gets one
tick in turn and a spent stamp cannot mask another. A sibling
with unreadable or absent evidence is not due, and this plant proceeds: fairness
never wedges a plant on missing evidence.

Remote CI is not a condition: the promotion check runs the whole suite on the exact
bytes in a clean worktree, so CI is only logged here. This script never edits the
gate; it only starts the installed promotion, which re-targets, checks, reviews,
applies and verifies.

Exit: 0 after an observation, 3 for an uncertain launch. A skip and a started promotion both read as a healthy
run; the signal is GREEN while the cadence keeps running and ages to UNKNOWN if it
stops, which wakes its resolver.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf import wake  # noqa: E402

SETTLE_S = 60
"""The newest commit must be at least this old before a promotion starts (minds done with it)."""

RETRY_S = 10800
"""Bound between attempts without a current no-effect refusal."""

import re

FAIR_STATE = "delivery-cadence.fair"
"""Marker of the sibling serve this plant already deferred one tick for (its stamp)."""

SIBLING_CADENCE_UNITS = ("*-producer-delivery-cadence.service",)
"""Producer cadence units of every plant on the shared user manager."""

REPLAY_LEDGER = "wake-replay-ledger.json"
"""Skipped wake starts (``wake.record_wake_unserved``) whose trigger still awaits replay."""

REPLAY_DRAIN_MAX_S = 1200
"""Longest an abandoned pending replay may defer the next promotion before delivery proceeds.

A promotion hold fences queued wakes; each skipped start leaves a replay entry that clears
when the replayed wake actually starts. Launching the next promotion immediately while that
backlog is pending writes another hold and fences the replay burst, so the plant spends
its whole time in a skip/replay loop with almost no wake completing (operator measurement
2026-12-18 00:00-02:40Z: 13 core roles skipped 9-17 times each, only 1-3 completed wakes;
HEAD moved every 2-4 min and the 120 s cadence tick launched a promotion as soon as the
previous one ended). An age cap alone fails open exactly in the loop when a backlog
legitimately waits longer than the cap: at 02:55:00Z the five pending roles were 1272 s old
behind five saturated slots and the cadence launched the next hold. So an entry past the
cap still blocks while its ``<site prefix>-wake@ROLE.service`` unit is active or activating
(the replay trigger is queued, not lost); only an entry whose wake unit is no longer live is
stale and stops suppressing delivery, keeping a genuinely stuck/dead trigger bounded while
``wake-starvation`` reports it RED at 30 min. The prefix is the site's own
(``wake.wake_prefix(home)``): a sibling plant runs ``tgft-wake@ROLE.service``, and reading
the main plant's units instead would let an aged sibling replay be fenced again.
"""


def should_defer(last_self: float | None, sibling_stamps: list[float]) -> float | None:
    """The sibling stamp this plant must yield one tick to, or None to proceed.

    Longest-waiting fairness: the plant whose last promotion started earliest wins
    the next free slot. This plant defers only when a sibling was served strictly
    earlier than it, so two plants served at the same instant never both defer.
    Unreadable sibling evidence yields no stamp, and a plant that was never served
    (None) is the longest-waiting of all, so nothing defers it.
    """
    if last_self is None or not sibling_stamps:
        return None
    earlier = [s for s in sibling_stamps if s < last_self]
    return min(earlier) if earlier else None


NEVER_SERVED_CLAIM_S = 1200.0
"""How long a never-served sibling's one-tick deferral claim keeps this plant from
deferring again to the same epoch-0 claim (see run's fairness block)."""


def _fair_state(home: Path) -> tuple[set[float], float | None]:
    """(spent sibling stamps, last never-served claim time) from FAIR_STATE.

    A single-stamp file left by an older release parses as one spent stamp, so a
    rolling upgrade does not re-defer twice for the same sibling serve.
    """
    path = Path(home) / FAIR_STATE
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return set(), None
    try:
        data = json.loads(raw)
    except ValueError:
        try:
            return {float(raw)}, None
        except ValueError:
            return set(), None
    if isinstance(data, dict):
        spent_raw = data.get("spent") or []
        if not isinstance(spent_raw, list):
            spent_raw = []
        spent = {float(s) for s in spent_raw
                 if isinstance(s, (int, float)) and not isinstance(s, bool)}
        claim = data.get("never_claim_at")
        claim_at = float(claim) if isinstance(claim, (int, float)) and not isinstance(claim, bool) else None
        return spent, claim_at
    if isinstance(data, bool):
        return set(), None
    if isinstance(data, (int, float)):
        return {float(data)}, None
    if isinstance(data, list):
        return {float(s) for s in data
                if isinstance(s, (int, float)) and not isinstance(s, bool)}, None
    return set(), None


def _write_fair_state(home: Path, spent: set[float], claim_at: float | None) -> None:
    try:
        (Path(home) / FAIR_STATE).write_text(
            json.dumps({"spent": sorted(spent), "never_claim_at": claim_at}) + "\n", encoding="utf-8")
    except OSError:
        pass


def _sibling_cadences() -> list[tuple[Path, Path]]:
    """``(home, repo)`` of every plant's cadence unit on the shared user manager, from ExecStart."""
    found: list[tuple[Path, Path]] = []
    try:
        done = subprocess.run(
            ["systemctl", "--user", "list-units", "--all", "--no-legend", "--plain", "--no-ask-password",
             *SIBLING_CADENCE_UNITS],
            capture_output=True, text=True, timeout=15)
        if done.returncode != 0:
            return found
    except Exception:
        return found
    for line in done.stdout.splitlines():
        fields = line.split()
        if not fields or not fields[0].endswith(".service"):
            continue
        try:
            show = subprocess.run(["systemctl", "--user", "show", fields[0], "-pExecStart"],
                                  capture_output=True, text=True, timeout=15)
        except Exception:
            continue
        if show.returncode != 0:
            continue
        home_m = re.search(r"--home ([^ ]+)", show.stdout)
        repo_m = re.search(r"--repo ([^ ]+)", show.stdout)
        if home_m and repo_m:
            pair = (Path(home_m.group(1)), Path(repo_m.group(1)))
            if pair not in found:
                found.append(pair)
    return found


def _sibling_trailing(sibling: Path, repo: Path) -> bool:
    """True while the sibling's pin trails the HEAD its cadence would promote.

    A served sibling's pin *is* its last-served sha while new commits land, so
    trailing is pin-versus-HEAD, never pin-versus-last-served (tgft launched
    11:29/11:51/12:13Z on 2026-12-13 while main, served 10:45Z, waited: the
    old pin-vs-last-served test counted no sibling as waiting, ever).
    """
    pin = pin_sha(sibling)
    if not pin:
        return False
    head = _git(source_repo(sibling, repo), "rev-parse", "HEAD").stdout.strip()
    return bool(head) and pin != head

def _sibling_has_deliver(sibling: Path) -> bool:
    """True when the sibling plant can actually take a delivery slot.

    A trailing sibling whose home has no launchable ``bin/mishe-deliver`` can
    never be served; deferring to it would fence this plant forever
    (2026-12-25: bssh trails HEAD but has no mishe-deliver, so main deferred
    every tick and bssh's pin stayed stale). Such a sibling is not "waiting"
    in any meaningful sense and is skipped. The check is self-healing: once a
    launcher appears, the sibling counts as waiting again.
    """
    launcher = Path(sibling) / "bin" / "mishe-deliver"
    return launcher.is_file() and os.access(launcher, os.X_OK)

def _sibling_last_served(home: Path) -> list[float]:
    """Last-served stamps of sibling plants that still trail their HEAD, from their units.

    Homes and repos come from sibling cadence units' ExecStart ``--home``/``--repo``;
    any unreadable sibling is skipped, never treated as due. A sibling that trails
    HEAD but has never recorded a started promotion is treated as served at epoch 0
    (longest-waiting): a running plant must not starve it just because the sibling
    has no cadence state yet (2026-12-25: four siblings never started, main fenced
    them every tick because this function returned no stamp for them).
    """
    stamps: list[float] = []
    for sibling, repo in _sibling_cadences():
        if sibling == Path(home).resolve():
            continue
        if not _sibling_trailing(sibling, repo):
            continue
        if not _sibling_has_deliver(sibling):
            _log(f"sibling {sibling} trails HEAD but has no bin/mishe-deliver: not waiting")
            continue
        state = _read_state(sibling)
        if state is None:
            stamps.append(0.0)
            continue
        if state[2] != "started":
            # Unknown outcome: use the recorded attempt time; it is evidence the
            # sibling tried, but still counts as waiting if trailing.
            stamps.append(state[1])
            continue
        stamps.append(state[1])
    return stamps


def _newest_promotion_refused(home: Path, head: str, attempted_at: float, now: float) -> bool:
    """A recorded delivery-busy outcome can authorize a retry of the latest launch.

    A launch can end before it writes a promotion record. Use the record's creation
    time so a refusal predating that launch cannot authorize another retry.
    """
    directory = home / "work" / "releases"
    try:
        newest = max(directory.glob(f"{head}-*.json"), key=lambda path: path.stat().st_mtime, default=None)
        if newest is None:
            return False
        record = json.loads(newest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(record, dict):
        return False
    created_at = record.get("created_at")
    return (record.get("sha") == head and record.get("phase") == "delivery-busy"
            and isinstance(created_at, (int, float)) and attempted_at <= created_at <= now)


CHECK_FAILED = "check-failed"
"""A promotion whose check stage ran and failed: a real verdict on that sha's bytes."""

CHECK_FAILED_RETRY_S = 1800
"""Wait after a failed check before the same sha is checked again.

Shorter than RETRY_S because a failure is often a defect fixed minutes later
(2026-12-11: the failing line was fixed 60 s after the check started), while the
ordinary bound exists to keep a deterministic failure from re-running the suite
every tick. One retry per half hour is cheap next to a stale RED latch, and the
retry is still bounded by the ordinary bound when the sha keeps failing.
Observed 2026-12-11 over SITE/work/releases: 99 of 1017 promotion records are
check-failed and 98 of their shas were never delivered later. The gap to the next
promotion is usually 10-30 min because HEAD moves on, but it was 97 min
(62cbb6457) and 327 min (a2671680c) when it did not, and the latch stayed RED for
that whole time with nothing re-checking the failed sha.

"""


CHECK_FAILED_ATTEMPTS = 1
"""How many check-failed promotions of one sha the cadence retries before leaving it.

A defect fixed minutes later (2026-12-11: ``eac833aa`` failed on a parsing
boundary moved out 60 s after its check started) earns a re-check; a failure that
repeats is deterministic for that sha, and retrying it forever would run the whole
suite every half hour. A later HEAD moves the cadence on anyway.
"""


def _newest_promotion_check_failed(home: Path, head: str, attempted_at: float, now: float,
                                   retry: float = CHECK_FAILED_RETRY_S,
                                   attempts: int = CHECK_FAILED_ATTEMPTS) -> bool:
    """True when HEAD's newest promotion failed its check and is old enough to re-try.

    A failed check is terminal for that sha (``_promote`` saves the record and
    returns) and the cadence's retry bound is keyed on HEAD, so without this the pin
    waits the whole bound on a failure a later fix may already have resolved
    (measured 2026-12-11: ``eac833aa`` failed at 13:58Z on a parsing boundary moved
    out at 13:59Z; nothing re-checked that sha and pin-delivery stayed RED until
    the next promotion). The retry is bounded twice: by ``retry`` seconds since the
    failure and by ``attempts`` check-failed records for HEAD. Since the current
    failed record is included in that count, a budget of one allows exactly one
    re-check and then stops on a second failure. Only the newest record for HEAD
    determines whether a retry is eligible, so a later successful attempt
    supersedes an older failure.
    """
    directory = home / "work" / "releases"
    try:
        records = []
        for path in directory.glob(f"{head}-*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict) and record.get("sha") == head:
                records.append((path.stat().st_mtime, record))
    except (OSError, ValueError):
        return False
    if not records:
        return False
    _, newest = max(records, key=lambda item: item[0])
    created_at = newest.get("created_at")
    failed = sum(1 for _, record in records if record.get("phase") == CHECK_FAILED)
    return (newest.get("phase") == CHECK_FAILED
            and isinstance(created_at, (int, float))
            and attempted_at <= created_at and now - created_at >= retry
            and failed <= attempts)

_PIN_LAG = None
RUNNING_PHASES = frozenset({"checking", "waiting-for-wakes", "activating"})


def _pin_lag():
    global _PIN_LAG
    if _PIN_LAG is None:
        import importlib.util
        path = Path(__file__).resolve().parent / "pin-lag.py"
        spec = importlib.util.spec_from_file_location("pin_lag_for_delivery_cadence", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _PIN_LAG = module
    return _PIN_LAG


def _newest_promotion_dead(home: Path, head: str, attempted_at: float, now: float,
                            promote_is_live=None) -> bool:
    """True when HEAD's newest promotion is a dead run past its hold bound: retry now.

    A promotion killed (e.g. host reboot) never rewrites its RUNNING phase, so without
    this the RETRY_S latch parks the pin until HEAD moves (2026-12-13 d326a898:
    steward had to launch by hand at 02:40Z). Aged from the newest stamp the record
    carries; only consulted past the record's own activation_hold_s (default stuck
    60 min); untellable liveness never authorizes.
    """
    directory = home / "work" / "releases"
    try:
        records = []
        for path in directory.glob(f"{head}-*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict) and record.get("sha") == head:
                records.append((path.stat().st_mtime, record))
    except (OSError, ValueError):
        return False
    if not records:
        return False
    _, newest = max(records, key=lambda item: item[0])
    if newest.get("phase") not in RUNNING_PHASES:
        return False
    created_at = newest.get("created_at")
    if not isinstance(created_at, (int, float)) or not (attempted_at <= created_at <= now):
        return False
    hold = newest.get("activation_hold_s")
    bound = max(3600.0, float(hold)) if isinstance(hold, (int, float)) and not isinstance(hold, bool) else 3600.0
    stamps = [s for s in (newest.get("waiting_since"), newest.get("activation_started_at"), created_at)
              if isinstance(s, (int, float)) and not isinstance(s, bool)]
    if now - max(stamps) <= bound:
        return False
    checker = promote_is_live if promote_is_live is not None else _pin_lag().promote_is_live
    return checker(newest) is False


LATCH_ABORT_RETRY_S = 60.0
"""Wait after a latch-aborted promotion before retrying, so rollback settles while the latch is gone."""


def _containment_latched() -> bool:
    """True while the host containment guard latch is set; unreadable state counts as latched (fail safe)."""
    try:
        from mishe_tauftauf import release_promotion
        return release_promotion.containment_latch() is not None
    except Exception:
        return True


def _newest_promotion_latch_aborted(home: Path, head: str, attempted_at: float, now: float,
                                    *, retry: float = LATCH_ABORT_RETRY_S,
                                    latched=None) -> bool:
    """True when HEAD's newest promotion aborted on the host containment latch and the latch is now clear.

    A latch trip during activation makes the root-fs probe condition-skipped and the unit restore
    fail (2026-12-26 a46bf349c: phase UNKNOWN, rollback_error "condition-skipped: the host containment
    guard is latched"). That is an external interruption, not a verdict on the bytes; without this the
    RETRY_S latch parks the pin until HEAD moves while the latch is long gone. Only a record whose
    failure or rollback_error names the condition skip qualifies, and only once the latch is absent.
    """
    directory = home / "work" / "releases"
    try:
        records = []
        for path in directory.glob(f"{head}-*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict) and record.get("sha") == head:
                records.append((path.stat().st_mtime, record))
    except (OSError, ValueError):
        return False
    if not records:
        return False
    _, newest = max(records, key=lambda item: item[0])
    created_at = newest.get("created_at")
    if not isinstance(created_at, (int, float)) or not (attempted_at <= created_at <= now):
        return False
    if newest.get("phase") not in ("UNKNOWN", "rolled-back"):
        return False
    text = " ".join(str(newest.get(key) or "") for key in ("failure", "rollback_error"))
    if "condition-skipped" not in text:
        return False
    if now - created_at < retry:
        return False
    check = _containment_latched if latched is None else latched
    return not check()


RUNNING_UNITS = ("moving-pin-delivery-*", "genome-deliver-*", "*-moving-pin-delivery-*")
"""Transient units a promotion or heal runs as; one running means the cadence must not start another.

``*-moving-pin-delivery-*`` covers a sibling plant's prefixed units (``tgft-moving-pin-delivery-*``):
all plants share one user manager and one host, and each promotion runs the whole suite unlocked
(``release_promotion._promote`` takes the dispatch lock only after the check), so two plants'
check stages running at once contend for CPU/memory/IO and pushed memory PSI some avg60 to ~61
on 2026-12-12 (deliveries 231127 main + 231203 tgft). A plant must therefore see the other's
transient unit and skip, not just its own prefix."""

RUNNING_PROCESSES = (
    r"^(/bin/)?bash [^ ]*delivery/(deliver|heal).sh",
    r"^[^ ]*python[0-9.]* -m mishe_tauftauf.wall_patch",
    # ``mishe-promote``'s ``promote-head.sh`` execs ``release advance``, so a promotion
    # started outside its unit (a hand-run ``mishe-deliver``) is still seen. A delivery
    # request consumed by another role's wake does NOT look like this: it runs the
    # promotion in-process in the consumer's own CLI (measured 2026-11-18: record
    # 56262f54-1794982435362421925 was created by ``mishe-wake@genome.service``, whose
    # argv is ``wake``), which is what ``_admission_held`` covers.
    r"^[^ ]*python[0-9.]* -m mishe_tauftauf release advance",
)
"""Legacy delivery/heal scripts, the patch gate and ``release advance``, matched by argv like the retired ``cadence.sh``."""


def _log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S', time.gmtime())}] {message}")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def pin_sha(home: Path) -> str:
    """The commit the pointer names, or "" when ``runtime/current`` is missing or unreadable."""
    try:
        return Path(os.path.realpath(home / "runtime" / "current")).name
    except OSError:
        return ""

def source_repo(home: Path, repo: Path, override: Path | None = None) -> Path:
    """The checkout whose git holds the pin's SHAs.

    For the main site that is ``repo`` itself. For a plant whose pin is a
    commit of another repository (tgft: pin from main, units and state in
    finest-tunes), ``--source-repo`` still wins; otherwise the pin's own
    git worktree names it. ``git -C <pin> rev-parse --git-common-dir``
    points at the repository that actually holds the pin SHA, so a pin
    that is not a commit in the site clone is read there, never guessed
    from a sibling layout. A checkout with no such pin keeps ``repo``;
    the caller then reads HEAD in the site clone as before.
    Head, settle and ancestry are read there; ``repo`` keeps naming the site
    checkout for state, logs and the promoter.
    """
    if override is not None:
        return Path(override)
    pin = pin_sha(Path(home))
    if not pin:
        return repo
    if _git(repo, "cat-file", "-e", f"{pin}^{{commit}}").returncode == 0:
        return repo
    release = Path(home) / "runtime" / "current"
    common = _git(release, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common.returncode != 0 or not common.stdout.strip():
        return repo
    return Path(common.stdout.strip()).parent


def _running(cmd: list) -> bool:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and bool(done.stdout)


def _units_running() -> str:
    """The running promotion/heal units, space-joined, or "" when none."""
    units = subprocess.run(
        ["systemctl", "--user", "list-units", "--no-legend", "--state=activating,active,running", *RUNNING_UNITS],
        capture_output=True, text=True)
    if units.returncode != 0:
        return ""
    return " ".join(line.split()[0] for line in units.stdout.splitlines() if line.split())


def _admission_held(home: Path) -> bool:
    """True while a consumed delivery request holds delivery admission.

    ``delivery_requests.consume`` writes ``work/delivery-admission.json`` before it
    starts validating and promoting and removes it when the attempt ends, so the
    marker exists for a request-consumed promotion's whole check stage -- the stage
    that runs before any dispatch lock. Measured 2026-11-18 06:13:55Z: the record
    ``56262f54-1794982435362421925`` (request 8948d803…) was started by
    ``mishe-wake@genome.service`` and its suite ran beside the cadence's 632f743e
    promotion, which started 54 s later. A marker whose owner died is released by
    the next consume pass (``ADMISSION_MAX_AGE_SECONDS``), so this can only make the
    cadence skip, never wedge it.
    """
    return (Path(home) / "work" / "delivery-admission.json").exists()


def _process_detail(pattern: str) -> str:
    """Name the matching process's target plant and sha from its argv, when present.

    Diagnostic only: it never decides the gate. A promotion launched by another
    plant's ``mishe-deliver`` carries ``--sync-repo /home/... --sha ...`` while the
    anchored argv pattern alone cannot say which sibling held the gate (measured
    2026-12-26: main's commit-to-delivered pre stage reached 42 min while the
    journal named only the pattern). Missing or unreadable pgrep output returns
    ``""`` and the reason keeps the pattern.
    """
    try:
        done = subprocess.run(["pgrep", "-af", pattern], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in done.stdout.splitlines():
        sync = re.search(r"--sync-repo ([^ ]+)", line)
        home = re.search(r"--home ([^ ]+)", line)
        sha = re.search(r"--sha ([0-9a-fA-F]{7,40})", line)
        target = sync.group(1) if sync else (home.group(1) if home else "")
        parts = []
        if target:
            parts.append(f"target {target}")
        if sha:
            parts.append(f"sha {sha.group(1)[:8]}")
        if parts:
            return ", ".join(parts)
    return ""


def gate_running(home) -> str:
    """Why the cadence must skip now: what holds admission, or "" when the gate is free.

    The reason names the holder, so a journal line says whether this plant waits
    behind its own promotion, a sibling plant's, a request or the patch gate
    (2026-12-13: six main ticks read only "admission held" while tgft's promotion
    held the gate).
    """
    if _admission_held(Path(home)):
        return "a delivery request holds admission"
    for pattern in RUNNING_PROCESSES:
        if _running(["pgrep", "-f", pattern]):
            detail = _process_detail(pattern)
            return f"a process matches {pattern}" + (f" ({detail})" if detail else "")
    units = _units_running()
    if units:
        return units
    if shutil.which("pgrep") is None:
        # "no promotion" and "could not look" must not read the same: a tick that
        # skipped silently on a missing pgrep would let the pin stall with the
        # cadence signal still GREEN.
        return "could not rule out a running promotion: pgrep is not installed"
    return ""


def _live_wake_roles(home: Path | str) -> set[str]:
    """Roles whose wake unit of this site holds a running or queued start right now.

    A skipped wake's replay can sit queued behind saturated dispatch slots for longer than
    REPLAY_DRAIN_MAX_S; its start job being live proves the trigger is still being served,
    so the entry is not abandoned. ActiveState alone does not prove that: a unit in
    ``activating/start`` whose process ended ``waiting`` (no routed model) keeps that state
    while the trigger is parked, and reading it as a live replay let three entries age to
    the wake-starvation RED bound on 2026-12-18 04:40Z with every unit inactive. The start
    job (``systemctl list-jobs``) is the state that ends with the trigger. Only this site's
    prefix counts (``wake.wake_prefix(home)``): every plant on the shared user manager runs
    its own ``<prefix>-wake@ROLE.service``, so reading the main plant's units would miss a
    sibling's queued replay (fencing it again) and could credit a same-named role of another
    plant. Unreadable systemd output yields no live roles (fail-open toward delivery after
    the age cap, never a wedge).
    """
    prefix = wake.wake_prefix(home)
    head = f"{prefix}-wake@"
    try:
        done = subprocess.run(
            ["systemctl", "--user", "list-jobs", "--no-legend", "--plain",
             "--no-ask-password"],
            capture_output=True, text=True, timeout=15)
        if done.returncode != 0:
            return set()
    except (OSError, subprocess.SubprocessError):
        return set()
    live: set[str] = set()
    for line in done.stdout.splitlines():
        # job_id unit verb state [unit result message]
        fields = line.split()
        if len(fields) < 4:
            continue
        unit, verb, state = fields[1], fields[2], fields[3]
        if not (unit.startswith(head) and unit.endswith(".service")):
            continue
        if verb not in ("start", "restart") or state not in ("running", "waiting"):
            continue
        live.add(unit[len(head):-len(".service")])
    return live


def replay_backlog(home: Path, now: float, *, max_age: float = REPLAY_DRAIN_MAX_S,
                   live_roles: set[str] | None = None) -> str:
    """Why the cadence must wait for skipped wakes to replay, or "" when none is pending.

    A pending entry younger than ``max_age`` is wake service still being restored after a
    hold: starting another promotion now would write the next hold and fence the replayed
    wakes again. An entry at or past ``max_age`` still blocks while its wake unit is live
    (queued behind saturated slots); only entries whose unit is gone are stale and stop
    blocking delivery. ``live_roles`` is injectable for tests; when None the live units are
    read only if an aged entry needs the check. A missing, unreadable or malformed ledger
    never blocks (same fail-open reading as ``wake.pending_replays``: corrupt state must not
    wedge the pin).
    """
    try:
        data = json.loads((Path(home) / REPLAY_LEDGER).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    pending: dict[str, float] = {}
    aged: list[tuple[str, float]] = []
    for role, stamp in data.items():
        if isinstance(role, str) and isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            age = max(0.0, now - float(stamp))
            if age < max_age:
                pending[role] = age
            else:
                aged.append((role, age))
    if aged:
        if live_roles is None:
            live_roles = _live_wake_roles(home)
        for role, age in aged:
            if role in live_roles:
                pending[role] = age
    if not pending:
        return ""
    oldest = max(pending.values())
    roles = ", ".join(sorted(pending))
    return f"{len(pending)} wake replay(s) pending ({roles}; oldest {int(oldest)}s)"


def should_start(pin: str, head: str, newest_at: float, last: tuple | None, now: float,
                 *, settle: int = SETTLE_S, retry: int = RETRY_S, refused: bool = False) -> tuple:
    """``(start, reason)`` for the pure timing gate, so the decision is testable without a delivery.

    ``pin``/``head`` are commit sha strings, ``newest_at`` the HEAD commit time, ``last`` the
    ``(sha, attempted_at)`` last written or None, and ``now`` the current epoch seconds.
    ``refused`` marks a latest outcome for HEAD that authorizes a retry before the bound:
    a delivery-busy launch (no effect) or a check-failed promotion old enough to re-check
    (the failure was a verdict on that sha's bytes, and a later fix may resolve it).
    """
    if not pin or not head:
        return False, "no pin or HEAD to compare"
    if pin == head and not refused:
        return False, "pin is HEAD: nothing to do"
    if pin == head:
        # A dead promotion of HEAD that flipped the pin but never confirmed
        # activation (2026-12-15 f4a4e1f9) leaves pin == HEAD with no delivered
        # record. `refused` (the dead-run retry authorization in run()) is the
        # only way back in: re-promote the same sha from itself.
        return True, "deliver"
    if now - newest_at < settle:
        return False, f"newest commit is {int(now - newest_at)}s old (< {settle}s): wait"
    if last is not None and last[0] == head and not refused and 0 <= now - last[1] < retry:
        return False, f"{head[:8]} was attempted {int((now - last[1]) / 60)} min ago: wait for HEAD to move"
    return True, "deliver"


def _read_state(home: Path):
    try:
        fields = (home / "delivery-cadence.last").read_text(encoding="utf-8").split()
        if len(fields) not in (2, 3) or (len(fields) == 3 and fields[2] not in ("unknown", "started")):
            return None
        return fields[0], float(fields[1]), fields[2] if len(fields) == 3 else "started"
    except (OSError, ValueError):
        return None


def _remote_ci(repo: Path, head: str) -> str:
    try:
        done = subprocess.run(["gh", "run", "list", "-L", "10", "--json", "headSha,status,conclusion"],
                              cwd=str(repo), capture_output=True, text=True, timeout=30)
        for run in json.loads(done.stdout or "[]"):
            if run.get("headSha") == head:
                return f"{run.get('status')}:{run.get('conclusion')}"
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return "unknown"


def run(home: Path, repo: Path, *, now: float | None = None, source_override: Path | None = None) -> int:
    tick_at = time.time() if now is None else now
    if os.environ.get("MISHE_WAKE_KEY"):
        _log("inside a wake: skip")
        return 0
    held = gate_running(home)
    if held:
        _log(f"a delivery, request promotion or gate is running ({held}): skip")
        return 0
    backlog = replay_backlog(home, tick_at)
    if backlog:
        _log(f"wake replay backlog still draining ({backlog}): skip until wakes replay")
        return 0
    src_repo = source_repo(home, repo, source_override)
    pin = pin_sha(home)
    # A pin that is not a commit in the source clone can never be promoted safely:
    # TARGET_SHA would name a foreign HEAD the promoter cannot resolve (tgft 19:13Z:
    # fa5f0784 from finest-tunes, promoter fatal invalid reference). Refuse loudly
    # instead of launching; the pin's own clone is named by source_repo above.
    if pin and src_repo == Path(repo) and _git(src_repo, "cat-file", "-e", f"{pin}^{{commit}}").returncode != 0:
        _log(f"pin {pin[:8]} is not a commit in {src_repo}: not promoting its HEAD")
        return 3
    head = _git(src_repo, "rev-parse", "HEAD").stdout.strip()
    # Promote only commits origin/main holds. The promotion takes the shared checkout's HEAD, so an
    # unpushed commit whose push is then rejected leaves the pin naming a commit main never contained
    # (2026-11-22: pin 406dffc7 was reset away by a non-fast-forward push).
    on_main = _git(src_repo, "merge-base", "--is-ancestor", head, "origin/main")
    if on_main.returncode not in (0, 1):
        _log(f"origin/main is unreadable (rc {on_main.returncode}): promotion outcome unknown")
        return 3
    if on_main.returncode == 1:
        # A peer's unpushed HEAD must not idle the cadence for a whole tick: origin/main
        # already holds commits the pin lacks. Promote that tip, bound to TARGET_SHA;
        # promote-head.sh honours it instead of re-reading the checkout's HEAD.
        pushed = _git(src_repo, "rev-parse", "origin/main").stdout.strip()
        if not pushed or pushed == pin:
            _log(f"HEAD {head[:8]} is not on origin/main yet and nothing newer is pushed: not promoting an unpushed commit")
            return 0
        ahead = _git(src_repo, "rev-list", "--count", f"{pin}..{pushed}")
        if ahead.returncode != 0:
            _log(f"cannot count commits beyond the pin (rc {ahead.returncode}): promotion outcome unknown")
            return 3
        if (ahead.stdout.strip() or "0") == "0":
            _log(f"origin/main {pushed[:8]} holds no commit beyond pin {pin[:8]}: not promoting a tip behind the pin")
            return 0
        head = pushed
    newest = _git(src_repo, "log", "-1", "--format=%ct", head).stdout.strip()
    last = _read_state(home)
    retry = bool(last and last[0] == head and last[2] == "started"
                 and (_newest_promotion_refused(home, head, last[1], tick_at)
                      or _newest_promotion_check_failed(home, head, last[1], tick_at)
                      or _newest_promotion_dead(home, head, last[1], tick_at)
                      or _newest_promotion_latch_aborted(home, head, last[1], tick_at)))
    start, reason = should_start(pin, head, float(newest or 0), last, tick_at, refused=retry)
    if not start:
        _log(reason)
        if pin != head and last and last[0] == head and last[2] == "unknown":
            _log("previous launch outcome remains unknown")
            return 3
        return 0
    # Longest-waiting fairness: a plant served more recently than a waiting sibling
    # defers one tick to the earliest sibling it has not already deferred to since that
    # sibling's serve stamp. The spent set is cumulative, not one marker: on 2026-12-26
    # gbt's marker named bssh's stale 11:00Z serve, so should_defer kept returning that
    # same spent stamp and gbt relaunched at 12:37Z ahead of main (waiting since 11:31Z).
    # A never-served sibling (0.0) is re-deferred on a bounded claim window so a missed
    # tick does not starve it forever while keeping this plant from wedging.
    last_self = last[1] if last and last[2] == "started" else None
    stamps = _sibling_last_served(home)
    due = should_defer(last_self, stamps)
    if due is not None:
        spent, claim_at = _fair_state(home)
        # Prune stamps that no longer name a current sibling: spent only needs to
        # mask live sibling serve stamps, so the file stays bounded by the sibling
        # count instead of growing one float per sibling serve forever.
        live = set(stamps)
        if not spent <= live:
            spent &= live
            _write_fair_state(home, spent, claim_at)
        defer = False
        while due is not None:
            if due == 0.0:
                if claim_at is not None and 0 <= tick_at - claim_at < NEVER_SERVED_CLAIM_S:
                    stamps = [s for s in stamps if s != 0.0]
                    due = should_defer(last_self, stamps)
                    continue
                _write_fair_state(home, spent, tick_at)
                defer = True
                break
            if due in spent:
                stamps = [s for s in stamps if s != due]
                due = should_defer(last_self, stamps)
                continue
            spent.add(due)
            _write_fair_state(home, spent, claim_at)
            defer = True
            break
        if defer:
            _log("a longer-waiting sibling plant takes the next slot: deferring one tick")
            return 0
    # A pin rewritten away by an amend is not an ancestor of HEAD; the promotion re-targets from
    # the merge base, so only note it.
    if _git(src_repo, "merge-base", "--is-ancestor", pin, head).returncode != 0:
        _log(f"pin {pin[:8]} is not an ancestor of HEAD (amended away): delivering from the merge base")
    _log(f"remote CI on {head[:8]}: {_remote_ci(src_repo, head)} (signal only)")
    base = _git(src_repo, "merge-base", pin, head).stdout.strip() or pin
    count = _git(src_repo, "rev-list", "--count", f"{base}..{head}").stdout.strip()
    state_path = home / "delivery-cadence.last"
    try:
        previous = state_path.read_bytes()
    except FileNotFoundError:
        previous = None
    attempted_at = time.time() if now is None else now
    state_path.write_text(f"{head} {attempted_at} unknown\n", encoding="utf-8")
    _log(f"pin {pin[:8]} -> HEAD {head[:8]}, {count or '?'} commits, delivering")
    # Bind the promotion to the SHA checked above: promote-head.sh prefers TARGET_SHA over a
    # re-read of HEAD, so the detached service cannot select a commit this check never saw.
    env = {**os.environ, "MISHE_SEED_HOME": str(home), "TARGET_SHA": head}
    env.pop("MISHE_WAKE_KEY", None)
    env.pop("MISHE_ROLE", None)
    try:
        done = subprocess.run([str(home / "bin" / "mishe-deliver")], env=env,
                              capture_output=True, text=True, timeout=120)
    except OSError as exc:
        _log(f"could not start the promotion: {type(exc).__name__}: {exc}")
        if previous is None:
            state_path.unlink()
        else:
            state_path.write_bytes(previous)
        return 3
    except subprocess.SubprocessError as exc:
        _log(f"promotion launch outcome unknown: {type(exc).__name__}: {exc}")
        return 3
    for line in (done.stdout + done.stderr).splitlines()[-2:]:
        _log(line)
    if done.returncode != 0:
        _log(f"promotion launch exited {done.returncode}; outcome unknown")
        return 3
    state_path.write_text(f"{head} {attempted_at} started\n", encoding="utf-8")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Start one moving-pin promotion when the pin trails a settled HEAD.")
    parser.add_argument("--home", type=Path, required=True, help="the site home")
    parser.add_argument("--repo", type=Path, required=True, help="the shared repository")
    parser.add_argument("--source-repo", type=Path, help="checkout holding the pin SHAs when it differs from --repo (a plant pinned from another repo)")
    parser.add_argument("--gate", action="store_true",
                        help="print what holds the single-flight delivery gate and exit 1 when busy, 0 when free; start nothing")
    args = parser.parse_args(argv)
    if args.gate:
        held = gate_running(args.home)
        if held:
            print(held)
            return 1
        return 0
    return run(args.home, args.repo, source_override=args.source_repo)


if __name__ == "__main__":
    sys.exit(main())

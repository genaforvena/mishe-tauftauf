"""Generated systemd units: the only triggers the runtime has.

``render`` is pure and deterministic. ``sync`` writes exactly what render says
and removes only stale files it generated (each carries MARKER), so units that
belong to anything else are never touched; it also installs the site's runner
path as a link to the pinned release (``_install_runner_link``), because the
schedule must run reviewed bytes. Each installed unit is written to a
hidden sibling and renamed into place, so a concurrent reload or doctor read
never sees a half-written file. ``doctor`` compares expected and installed files
and never reports GREEN on missing or unreadable evidence.
"""
from __future__ import annotations

import ast
import fcntl
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import cross_plant, signal_store
from .early_floor import FLOOR_BYTES
# Per-process cache of a pin file's (text, AST) keyed by its stat: doctor runs the
# same pin scan several times in one process (the units pin and the wrapper pin,
# and every doctor call in one test), and parsing 384 files with a full ast.walk
# each costs ~2.5 s per call. The stat key keeps a rewritten file from being reused.
_PIN_FILE_CACHE: dict = {}


def marker_for(prefix: str) -> str:
    """The generated-unit marker for a plant prefix (`tgft` → `# tgft-generated: ...`).

    Every plant sharing a unit directory already owns a unique prefix; deriving the
    marker from that same prefix keeps render, sync reclaim and doctor consistent when
    one code checkout (a main-repo pin) serves several plants (2026-12-25: sibling
    release advance refused because main's constant marker named `mishe` while the
    sibling prefix was `tgft`).
    """
    return f"# {prefix}-generated: observation runtime (edit nothing here; run `mishe sync`)"


# The main plant's marker, kept for release scanners (cross_plant) that read the
# module-level constant from a pinned units.py. Rendering uses marker_for(cfg.prefix).
MARKER = marker_for("mishe")

def marker_owner(marker: str) -> str | None:
    """The plant a generated-unit marker names (`# gk-generated:` → `gk`), or None."""
    if marker.startswith("# ") and "-generated:" in marker:
        return marker.split("-generated:", 1)[0].lstrip("# ").strip() or None
    return None
WAKE_TIMEOUT = 1800
SLACK = 300
# The wake unit's systemd TimeoutStartSec: initial serialization check, dispatch/reconcile
# wait budget and the engine's own ceiling all run inside it. wake.run_wake reserves the
# engine ceiling from this before waiting so a long hold/queue wait ends "held", not killed.
WAKE_START_TIMEOUT = 3 * WAKE_TIMEOUT + SLACK
# Doctor is a read-only comparison, but it parses the pin's whole package for import
# problems (~13 s measured on the live 2636-file pin) and reads the unit dir and every
# release under it. A 120 s start limit killed it mid-GREEN on a loaded host
# (2026-12-11 06:46Z, 22 timeouts in 7 days while each run used ~9 s CPU), and the
# kill is recorded as a failure; the deadline must leave room for that parse plus the
# host's contention, not just the quiet-host 10 s.
DOCTOR_TIMEOUT = 300
# How long doctor waits out a promotion's unit sync before reporting unit drift.
# release_promotion.activate() moves the pin before run_units(sync) rewrites the
# units (2026-12-25 13:12Z: doctor read the old relay units 1 s after the flip and
# reported drift that sync cleared 6 s later). An exclusive dispatch lock is held
# for the whole activation, so a unit diff seen under it is in-flight, not drift.
DOCTOR_PROMOTION_SETTLE_S = 60.0
DOCTOR_PROMOTION_POLL_S = 0.5
# Roles whose path triggers are coalesced: a burst of signal writes waits this many seconds, then starts
# the wake once. Keep the window such that window + wake runtime leaves at most StartLimitBurst-1 starts
# per StartLimitIntervalUSec (the host drop-in allows 3 per 5 min). Senses is the measured offender;
# health hit start-limit-hit on 2026-11-12 (08:33:39, 08:34:18, 08:36:51, 08:38:07 starts, each a
# producer rewrite of an unchanged signal file), so it is coalesced the same way.
# network hit start-limit-hit on 2026-11-12 (13:34:44, 13:35:34, 13:37:39, 13:38:45 starts; DMs 300309-300313
# each touched inbox/network and each wake runs about a minute), so it is coalesced too.
# The speaker is the room's conversational voice: its call should reach a wake promptly, and the
# shared 150 s start spacing already bounds repeated starts, so it gets a short window instead of 120 s.
WAKE_DEBOUNCE_SECONDS = {"senses": 120, "health": 120, "network": 120, "speaker": 5}
# Every other role gets the same coalescing window (DM 300343, 2026-11-12: genome hit start-limit-hit at
# 2026-11-11 with the direct path trigger, and a RED signal is a path trigger for any subscriber). Ordinary
# wake runtime is about a minute, so 120 s keeps two starts per 5 min at most.
WAKE_DEBOUNCE_DEFAULT_SECONDS = 120
# Upper bound of one debounce run: its window plus the start spacing (wake.START_SPACING_SECONDS, 150 s).
WAKE_DEBOUNCE_TIMEOUT = 600


def wake_debounce_seconds(role: str) -> int:
    return WAKE_DEBOUNCE_SECONDS.get(role, WAKE_DEBOUNCE_DEFAULT_SECONDS)


# The wake unit's own memory throttle. The generated unit declares it, and a wake that runs in the
# unit restores it at runtime when a protected host drop-in shadows it with a lower value (see
# ``ensure_wake_memory_high``): a wake pinned at its throttle makes no progress and runs out its
# engine budget instead (2026-11-10: five MiniMax wakes timed out at 1800 s at the 1 GiB mark).
WAKE_MEMORY_HIGH = "1536M"
WAKE_MEMORY_HIGH_BYTES = FLOOR_BYTES
# Per-role wake floors above the shared one. discover had a 1792M exception
# (2026-12-13, retention planner held ~1.65 GB of Path objects) but two Dec 24
# episodes still stalled above 1792M (1897/1852 MiB, local high 134k/327k) and a
# genome wake stalled at the shared 1536M (1537 MiB) - see
# .mishe-tauftauf/discovery/assessment-own-slice-memory-pressure-wake-high-20261225.md.
# Exception reverted 2026-12-25: raising did not meet the reversal criterion.
# The retention planner was already streamed (8d2f17b92, Dec 13); the Dec 24
# discover episodes were research/body/clock_bound.py on the full redmi10 lane,
# which still peaks near 1720 MiB cgroup after 55ece9c77 - see
# .mishe-tauftauf/discovery/assessment-clock-bound-wake-memory-20261225.md.
WAKE_MEMORY_HIGH_BY_ROLE: dict[str, str] = {}


def wake_memory_high_bytes(role: str) -> int:
    """The declared MemoryHigh floor in bytes for one wake role."""
    declared = WAKE_MEMORY_HIGH_BY_ROLE.get(role)
    if declared is None:
        return WAKE_MEMORY_HIGH_BYTES
    return int(declared.rstrip("M")) * 1024 * 1024

# The producer's own memory throttle. The protected host drop-in shadows the
# generated value with ``MemoryHigh=1G``, so the declared value alone never
# takes effect: a producer pinned at 1 GiB stalls instead of finishing
# (2026-11-13/14: 15 slow runs peaked at exactly 1.0G, 8 of them EngineTimeout,
# each blocked on I/O at cpu/elapsed 0.03). The producer restores its own floor
# at run start, the way a wake does (``wake_memory``).
PRODUCER_MEMORY_HIGH = "1536M"
PRODUCER_MEMORY_HIGH_BYTES = FLOOR_BYTES

#: The schedule's runner path, as ``duties.json`` names it under the site home.
RUNNER_SITE_PATH = Path("checks-runner") / "observer-checks.py"

#: Where that path points: the pinned release's copy, relative so the site home may move.
RUNNER_LINK = os.path.join("..", "runtime", "current", "checks-runner", "observer-checks.py")


@dataclass
class Config:
    home: Path
    repo: Path
    python: str
    pythonpath: str
    unit_dir: Path
    prefix: str = "mishe"
    lifeline_roles: tuple = ("genome", "health")
    plants_slice: str | None = "mishe-plants.slice"
    lifeline_slice: str | None = "mishe-lifeline.slice"
    doctor_every: int = 300


@dataclass
class Producer:
    name: str
    command: list
    every_seconds: int
    timeout: int = 120


@dataclass
class SyncReport:
    written: list = field(default_factory=list)
    removed: list = field(default_factory=list)
    linked: list = field(default_factory=list)
    reclaimed: list = field(default_factory=list)
    retired: list = field(default_factory=list)


@dataclass
class DoctorReport:
    state: str
    problems: list = field(default_factory=list)


def _env(cfg: Config) -> str:
    return (f"Environment=PYTHONPATH={cfg.pythonpath}\n"
            f"Environment=MISHE_SEED_HOME={cfg.home}\n"
            f"Environment=MISHE_REPO={cfg.repo}\n"
            # The site bin holds the `mishe` wrapper: a wake mind that types bare
            # `mishe yield` must find it, or its wake ends without a yield.
            f"Environment=PATH={cfg.home}/bin:/home/mesh-home/.local/bin:/usr/local/bin:/usr/bin:/bin\n")


def _cmd(cfg: Config, *words: str) -> str:
    return " ".join([cfg.python, "-m", "mishe_tauftauf", "--home", str(cfg.home), *words])


def _exec_word(word: str) -> str:
    """One argv word as systemd reads an ExecStart token: whitespace splits it, so a word with a space
    (``living room``) is double-quoted; ``$`` and ``%`` are specifiers and are escaped as ``$$`` and ``%%``."""
    text = word.replace("%", "%%").replace("$", "$$")
    if text and not re.search(r'[\s"\\]', text):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _self_args(cfg: Config) -> list:
    """The settings a doctor run needs to rebuild exactly what sync generated."""
    args = ["--unit-dir", str(cfg.unit_dir), "--prefix", cfg.prefix, "--repo", str(cfg.repo),
            "--pythonpath", cfg.pythonpath]
    if cfg.plants_slice is None and cfg.lifeline_slice is None:
        args.append("--no-slices")
    return args


def _file(prefix: str, *sections: str) -> str:
    return marker_for(prefix) + "\n" + "\n".join(sections) + "\n"


def _is_wake_failure_signal(name: str, prefix: str) -> bool:
    """Failure notices written by a failed wake unit (OnFailure), which must not re-trigger wakes."""
    return name.startswith(f"failed-{prefix}-wake-")


def _onfailure_units(cfg: Config, roles, producers) -> list:
    """Every unit this renderer installs with ``OnFailure=mishe-failed@%n.service``."""
    p = cfg.prefix
    found = [f"{p}-doctor.service", f"{p}-dual-probe.service"]
    found += [f"{p}-producer-{prod.name}.service" for prod in producers]
    found += [f"{p}-wake@{role}.service" for role in sorted(roles)]
    found += [f"{p}-wake-debounce-{role}.service" for role in sorted(roles)]
    return found


def failure_watch(cfg: Config, roles, producers, resolvers=None) -> dict:
    """``role`` → failure signals that role's path unit must watch, known before any failure.

    ``failure.report`` registers ``failed-<unit>`` only when the unit first fails, so a
    watched list rendered from the registry alone is wrong exactly once per new unit: the
    activation's sync writes the path units, the new unit fails seconds later, the registry
    gains a signal, and the generated units are stale from that moment (2026-11-17
    22:38:53Z live: ``review-backlog`` was declared by the pin delivered at 22:39:54Z, its
    first failure 4 s after that activation's sync registered
    ``failed-mishe-producer-review-backlog-service`` for genome, and doctor went RED at
    22:39:16 — a self-inflicted health wake, because the sync could not have listed a signal
    that did not exist yet). The resolver of a unit is fixed when the units are generated
    (``duties.resolvers``), so the path can already name it.

    Wake and debounce failures are filtered out by ``_is_wake_failure_signal``: those files
    must never re-trigger a wake.
    """
    from . import failure
    watched: dict = {}
    for unit in _onfailure_units(cfg, roles, producers):
        name = signal_name(unit)
        if _is_wake_failure_signal(name, cfg.prefix):
            continue
        role = failure.resolver_role(cfg.home, unit, declared=roles, configured=resolvers)
        if role in roles:
            watched.setdefault(role, []).append(name)
    return watched


def claude_sessions_dir(repo: Path) -> Path:
    """Where Claude Code keeps this repo's interactive-session transcripts.

    The same default ``checks/human-typed-relayed.py`` reads (``~/.claude/projects/<repo-slug>``).
    """
    rel = str(Path(repo).resolve()).lstrip("/")
    return Path.home() / ".claude" / "projects" / ("-" + rel.replace("/", "-"))


def _relayed_something(cfg: Config) -> bool:
    """Whether the cursor records a relayed transcript: it maps file name to a byte offset.

    The check creates ``cursor.json`` holding ``{}`` on its first run, even where no transcript
    exists, so mere presence proves nothing (bssh, 2026-12-09). A non-empty map is a session
    that ran here; it keeps the relay after that sessions directory moves away.
    """
    path = cfg.home / "human-typed" / "cursor.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data)


def typed_relay_expected(cfg: Config) -> bool:
    """Whether this plant can ever have human-typed lines to relay.

    The relay reads Claude Code transcripts, so a plant where Claude Code never ran (a
    builder-only host such as bssh) has nothing to relay and the unit fails every tick with
    UNKNOWN (2026-12-09: bssh-human-typed-relay x3 in 10 min). The sessions directory, or a
    cursor that already relayed a session, is the evidence one has run here. A fresh plant
    gets the pair on the first sync after a session directory appears.
    """
    return claude_sessions_dir(cfg.repo).is_dir() or _relayed_something(cfg)


def relay_script_problems(cfg: Config) -> list:
    """Doctor line when the pinned release lacks the typed-relay check its unit would run."""
    from .work_boundary import runtime_source
    relay = runtime_source(cfg.repo, cfg.pythonpath) / "checks" / "human-typed-relayed.py"
    if relay.is_file():
        return []
    return [f"typed relay not emitted: {relay} is missing from the pinned release (run `mishe sync` after a delivery that carries it)"]


def render(cfg: Config, roles, *, producers=(), resolvers=None) -> dict:
    from .delivery_requests import admission_path
    producers = tuple(producers)
    p = cfg.prefix
    failed = f"OnFailure={p}-failed@%n.service"
    files = {}
    files[f"{p}-wake@.service"] = _file(p, 
        f"[Unit]\nDescription=Mishe wake %i\n{failed}"
        # A start while a delivery admission is present only returns "held": it does no work
        # but each start still spends the host StartLimitBurst budget, so a short burst of them turns
        # the wake RED (2026-11-11: mishe-wake@genome.service start-limit-hit, 73rd occurrence). A
        # start skipped by an unmet condition is not counted toward the limit (measured with a
        # path-triggered probe), so refuse the start instead of running the no-op.
        # The site hold condition is per role below and fences every role, including the
        # interactive speaker: a promotion's activation hold must not gain a new lock holder.
        f"\nConditionPathExists=!{admission_path(cfg.home)}",
        "[Service]\nType=oneshot\nUMask=0077\n" + f"WorkingDirectory={cfg.repo}\n" + _env(cfg)
        + f"ExecStart={_cmd(cfg, 'wake', '%i', '--repo', str(cfg.repo), '--timeout', str(WAKE_TIMEOUT))}\n"
        # Initial serialization check and dispatch/reconcile each have a
        # bounded lock wait. The engine retains its full configured budget.
        f"TimeoutStartSec={WAKE_START_TIMEOUT}\nTimeoutStopSec=20\nKillMode=control-group\n"
        # MemoryHigh throttles a wake before MemoryMax kills it: an engine plus a 760 MB tape scan
        # otherwise sits at the 1G prefix default and stalls on memory pressure. A protected host
        # drop-in can shadow this value; the wake restores its own floor at runtime (wake_memory).
        f"MemoryAccounting=yes\nMemoryHigh={WAKE_MEMORY_HIGH}\nMemoryMax=2G\nTasksMax=256\nCPUWeight=50\nIOWeight=50\n")
    from . import failure
    from .state_files import read_json
    from .work_boundary import failure_signal
    registry = signal_store.registry(cfg.home)
    predicted = failure_watch(cfg, roles, producers, resolvers)
    for role in sorted(roles):
        slice_name = cfg.lifeline_slice if role in cfg.lifeline_roles else cfg.plants_slice
        if slice_name:
            files[f"{p}-wake@{role}.service.d/10-slice.conf"] = _file(p, f"[Service]\nSlice={slice_name}")
        if role in WAKE_MEMORY_HIGH_BY_ROLE:
            files[f"{p}-wake@{role}.service.d/10-memory.conf"] = _file(p, 
                f"[Service]\nMemoryAccounting=yes\nMemoryHigh={WAKE_MEMORY_HIGH_BY_ROLE[role]}\nMemoryMax=2G\n")
        files[f"{p}-wake@{role}.service.d/10-hold.conf"] = _file(p, 
            f"[Unit]\nConditionPathExists=!{cfg.home / 'hold'}")
        watched = [f"PathChanged={cfg.home}/inbox/{role}"]
        # A failed wake writes its own failure signal through OnFailure. Triggering on those would let two roles
        # re-fire each other (health <-> genome) and hit StartLimitBurst; the wake still reads them in its dossier.
        # The predicted names are the same files before their unit has failed once (see ``failure_watch``).
        names = set()
        for name, entry in registry.items():
            if _is_wake_failure_signal(name, p):
                continue
            subscribers = entry.get("subscribers", [])
            if failure_signal(name):
                # A failure signal's stored subscriber is the last role ``failure._onboard`` wrote.
                # It lags resolver_role() until the next recovery sweep re-points it, and rendering
                # from the lagging subscriber makes sync write a path unit that goes stale the moment
                # the sweep runs (2026-12-26 01:09Z: rtail-doctor RED loop on three old signals once
                # clear_recovered re-pointed operator -> genome after the 01:06Z promotion sync).
                # Render the effective resolver now so the unit is already stable.
                incident = read_json(cfg.home / "work" / "incidents" / f"{name}.json")
                unit = failure.unit_for(name, incident)
                if unit is not None:
                    subscribers = [failure.resolver_role(cfg.home, unit, declared=roles, configured=resolvers)]
            if role in subscribers:
                names.add(name)
        names.update(predicted.get(role, ()))
        watched += [f"PathChanged={cfg.home}/signals/{name}.json" for name in sorted(names)]
        # A path change starts this oneshot, which sleeps out the burst and then starts the wake once.
        # A change while it sleeps is a no-op (the unit is already active), so one burst of signal writes
        # becomes one wake start. Uncoalesced, senses restarted every ~100 s and hit StartLimitBurst=3
        # per 5 min (2026-11-12: 29 starts in 6 h, start-limit-hit at 07:51:58, 07:52:46, 07:57:51).
        target = f"{p}-wake-debounce-{role}.service"
        from .roles import INTERACTIVE as _INTERACTIVE_ROLES
        from .wake import INTERACTIVE_DEBOUNCE_LINGER_SECONDS as _LINGER
        linger = ["--linger", str(int(_LINGER))] if role in _INTERACTIVE_ROLES else []
        files[target] = _file(p, 
            # OnFailure routes a refused debounce to the failed-unit signal (review of e77d2c1a: the raise was
            # only visible in the journal). The failed signal name is excluded from path triggers above.
            f"[Unit]\nDescription=Coalesce wake triggers for {role}\n{failed}",
            # Same interpreter, PYTHONPATH (the release pin) and working directory as the wake unit, so the
            # debounce imports the pinned code rather than whatever the user's environment resolves.
            "[Service]\nType=oneshot\n" + f"WorkingDirectory={cfg.repo}\n" + _env(cfg)
            # The debounce waits out the window and the shared start spacing, checks and records under one
            # ledger lock, then starts the wake itself (wake.debounced_start). No ExecStopPost start: that ran
            # after a failed or timed-out debounce and skipped the spacing. A failed debounce starts nothing;
            # the owed inbox is picked up by the next resume_owed.
            + f"ExecStart={_cmd(cfg, 'wake-debounce', role, '--window', str(wake_debounce_seconds(role)), *linger)}\n"
            + f"TimeoutStartSec={WAKE_DEBOUNCE_TIMEOUT}\n"
            # A root-migration flip stops this unit as part of its quiesce
            # (`systemctl --user stop 'mishe-wake-debounce-*.service'`). Without
            # this, the deliberate SIGTERM read as "Failed with result 'signal'",
            # fired OnFailure and minted a RED failed-mishe-wake-debounce-<role>
            # signal for an intended stop (2026-11-17 12:00:41Z: health,
            # field-review and genome all at once). A TimeoutStartSec kill still
            # records `timeout`, and an OOM SIGKILL stays a failure, so only the
            # deliberate stop becomes quiet.
            + "SuccessExitStatus=SIGTERM\n")
        files[f"{p}-wake-{role}.path"] = _file(p, 
            f"[Unit]\nDescription=Mishe wake triggers for {role}",
            "[Path]\n" + "\n".join(watched) + f"\nUnit={target}",
            "[Install]\nWantedBy=paths.target")
    files[f"{p}-failed@.service"] = _file(p, 
        "[Unit]\nDescription=Mishe failure report for %i",
        "[Service]\nType=oneshot\n" + _env(cfg) + f"ExecStart={_cmd(cfg, 'failed', '%i')}\nTimeoutStartSec=60\n")
    files[f"{p}-arm.service"] = _file(p, 
        "[Unit]\nDescription=Re-arm the next-due timer",
        "[Service]\nType=oneshot\n" + _env(cfg) + f"ExecStart={_cmd(cfg, 'arm')}\n",
        "[Install]\nWantedBy=default.target")
    files[f"{p}-doctor.service"] = _file(p, 
        f"[Unit]\nDescription=Mishe doctor\n{failed}",
        # Unbuffered so a run killed by TimeoutStartSec keeps the lines it already printed in the journal.
        "[Service]\nType=oneshot\n" + _env(cfg) + "Environment=PYTHONUNBUFFERED=1\n"
        + f"ExecStart={_cmd(cfg, 'doctor', *_self_args(cfg))}\nTimeoutStartSec={DOCTOR_TIMEOUT}\n")
    files[f"{p}-doctor.timer"] = _file(p, 
        "[Unit]\nDescription=Run the Mishe doctor",
        f"[Timer]\nOnBootSec=60\nOnUnitActiveSec={cfg.doctor_every}\nAccuracySec=10s\nUnit={p}-doctor.service",
        "[Install]\nWantedBy=timers.target")
    # The typed relay was hand-written in the unit dir on 2026-11-20: it ran the
    # working tree's script, so an uncommitted edit became live immediately and a
    # fresh plant had no relay at all. Emit it from the pinned release like every
    # other trigger; sync then replaces the hand-written files and enables the timer.
    from .work_boundary import runtime_source
    source = runtime_source(cfg.repo, cfg.pythonpath)
    relay = source / "checks" / "human-typed-relayed.py"
    # A pin that predates the check would emit a unit that fails on every tick (2026-12-08:
    # bssh pin b5b75a3e lacked it). Omit the pair so sync retires the stale generated files;
    # doctor names the gap through relay_script_problems instead of leaving it silent.
    # A plant where Claude Code never ran has no transcripts to relay, so the unit would fail
    # UNKNOWN on every tick (2026-12-09: bssh x3 in 10 min); omit the pair there too.
    if relay.is_file() and typed_relay_expected(cfg):
        files[f"{p}-human-typed-relay.service"] = _file(p, 
            "[Unit]\nDescription=Relay the human's typed lines into the operator chat",
            "[Service]\nType=oneshot\nUMask=0077\n" + _env(cfg)
            + f"ExecStart={_exec_word(str(cfg.python))} {_exec_word(str(relay))}"
            + f" --home {_exec_word(str(cfg.home))} --repo {_exec_word(str(cfg.repo))} --relay\n"
            + "TimeoutStartSec=60\n")
        files[f"{p}-human-typed-relay.timer"] = _file(p, 
            "[Unit]\nDescription=Relay human typed lines every 5 minutes",
            f"[Timer]\nOnBootSec=90\nOnUnitActiveSec=300\nAccuracySec=10s\nUnit={p}-human-typed-relay.service",
            "[Install]\nWantedBy=timers.target")
    # Replace the handwritten checkout caller under the same unit names, so its timer keeps its schedule.
    if any(prod.name == "human-inbound-relayed" for prod in producers):
        relay = source / "checks" / "human-inbound-relayed.py"
        files[f"{p}-human-inbound-relay.service"] = _file(p, 
            "[Unit]\nDescription=Relay human Telegram lines to Steward",
            "[Service]\nType=oneshot\nUMask=0077\n" + _env(cfg)
            + f"ExecStart={_exec_word(str(cfg.python))} -I {_exec_word(str(relay))}"
            + f" --home {_exec_word(str(cfg.home))} --relay\nTimeoutStartSec=60\n")
        files[f"{p}-human-inbound-relay.timer"] = _file(p, 
            "[Unit]\nDescription=Relay human Telegram lines every 5 minutes",
            f"[Timer]\nOnBootSec=60\nOnUnitActiveSec=300\nAccuracySec=10s\nUnit={p}-human-inbound-relay.service",
            "[Install]\nWantedBy=timers.target")
    # The root-fs stall probe is a long-running monitor, not a timer: it must come back after a
    # reboot or crash by itself (a transient unit does neither). Restart=always, because a clean
    # exit from a monitor would otherwise end the stall record silently.
    files[f"{p}-dual-probe.service"] = _file(p, 
        f"[Unit]\nDescription=Mishe root-fs stall probe\n{failed}",
        # No PYTHONPATH pin: dual_probe.py is stdlib-only and runs with -I, so a release pin
        # would only make this a pinned non-oneshot, which the moving-pin observer rejects.
        "[Service]\nType=simple\nUMask=0077\n" + f"Environment=MISHE_SEED_HOME={cfg.home}\n"
        + f"WorkingDirectory={cfg.home}/operator\n"
        + f"ExecStart=/usr/bin/python3 -I {cfg.home}/operator/dual_probe.py\n"
        + "Restart=always\nRestartSec=60\n"
        + f"Slice={cfg.plants_slice}\n" * bool(cfg.plants_slice),
        "[Install]\nWantedBy=default.target")
    # A probe whose start was skipped by the containment condition is never retried by systemd:
    # ConditionPathExists=!/var/lib/mishe-containment/tripped is only evaluated at start, and
    # Restart=always covers a crash, not a skipped start (rtail/nginx2root probes dead from the
    # 2026-12-13 stop to 2026-12-14 16:07Z, restarted by hand). A timer restarts it once the
    # condition clears; `start` on a running unit is a no-op, so this is safe while it is live.
    files[f"{p}-dual-probe.timer"] = _file(p, 
        "[Unit]\nDescription=Restart the root-fs stall probe if a containment trip skipped it",
        f"[Timer]\nOnBootSec=5min\nOnUnitInactiveSec=5min\nAccuracySec=30s\nUnit={p}-dual-probe.service",
        "[Install]\nWantedBy=timers.target")
    for prod in producers:
        files[f"{p}-producer-{prod.name}.service"] = _file(p, 
            f"[Unit]\nDescription=Mishe producer {prod.name}\n{failed}",
            "[Service]\nType=oneshot\nUMask=0077\n" + _env(cfg)
            # A producer under MemoryHigh=1G stalled the root-fs fsync on 2026-11-13 (16 s stalls while
            # reclaim throttled the slice); 1536M cleared the stalls at runtime. Persist it here. Only the
            # soft MemoryHigh throttle is set: a hard MemoryMax kill has no evidence behind it.
            # The declared value is not the effective one: a protected host drop-in shadows it with 1G,
            # so the producer restores its own floor at run start (producers._restore_memory_floor).
            # A producer killed by a signal systemd sent (a start timeout or an external stop) records
            # `Failed with result 'signal'` and fires OnFailure. 2026-12-15 06:40:39Z: devto was 122 s
            # into a 480 s check when it got TERM, with no `Stopping` line in the journal, and its next
            # run succeeded in 307 s; the failure signal was a RED for the kill, not for a failed check.
            # SIGTERM as success does not hide a real overrun: the check's own `run_bounded` timeout
            # kills it first and records a failed observation, and a TimeoutStartSec kill still records
            # `timeout`. Same reasoning as the debounce unit above.
            + f"ExecStart={' '.join(_exec_word(w) for w in prod.command)}\nTimeoutStartSec={prod.timeout}\n"
            + "SuccessExitStatus=SIGTERM\n"
            + f"MemoryAccounting=yes\nMemoryHigh={PRODUCER_MEMORY_HIGH}\n"
            + f"Slice={cfg.plants_slice}\n" * bool(cfg.plants_slice))
        # Producers with the same period started together fire in lockstep (about 17 at one second every
        # period), a write burst that stalled the root-fs probe's fsync on 2026-11-13. A per-activation
        # random delay breaks that lockstep; it is a quarter of the period, capped at 120 s, so short
        # timers are not pushed far.
        jitter = timer_jitter(prod.every_seconds)
        files[f"{p}-producer-{prod.name}.timer"] = _file(p, 
            f"[Unit]\nDescription=Run producer {prod.name}",
            f"[Timer]\nOnBootSec=30\nOnUnitActiveSec={prod.every_seconds}\nRandomizedDelaySec={jitter}\nAccuracySec={TIMER_ACCURACY_S}s\nUnit={p}-producer-{prod.name}.service",
            "[Install]\nWantedBy=timers.target")
    return files


TIMER_ACCURACY_S = 5
"""The timer's ``AccuracySec``: a run may start this late past its period. Paired with ``timer_jitter``."""

HOST_START_BURST = 3
HOST_START_INTERVAL_S = 300
"""The start budget the protected host drop-in gives each plant unit (``StartLimitBurst``/``StartLimitIntervalSec``).

Owned by the human host guard, not by these units: this constant mirrors it so a check can compare timers to it.
"""


def start_budget_violation(every_seconds: int, *, burst: int = HOST_START_BURST,
                           interval_s: int = HOST_START_INTERVAL_S) -> str | None:
    """Return a reason when a timer of this period can exceed its start budget, else None.

    A timer never fires sooner than ``every_seconds`` after its last run (the random delay only adds).
    So the most starts that fit in one ``interval_s`` window is ``interval_s // every_seconds + 1``;
    systemd refuses the start that would make that count exceed ``burst``. 2026-11-21: a 60 s dispatch
    timer under burst 3 per 300 s could hit start-limit-hit on about one tick in two.
    """
    worst = interval_s // max(1, every_seconds) + 1
    if worst > burst:
        return (f"period {every_seconds}s can start {worst} times in {interval_s}s; "
                f"the host start budget allows {burst}")
    return None


def timer_jitter(every_seconds: int) -> int:
    """The producer timer's ``RandomizedDelaySec``: a quarter of the period, capped at 120 s.

    Producers with the same period started together fire in lockstep (about 17 at one
    second every period), a write burst that stalled the root-fs probe's fsync on
    2026-11-13. A per-activation random delay breaks that lockstep, so the longest gap
    between two runs is ``every + timer_jitter(every) + TIMER_ACCURACY_S``. A duty whose
    ``max_age`` sits below that reads expired while its producer is healthy (2026-11-16:
    ``audio-listener-coverage`` max_age 120 under a 105 s period flapped on every run).
    """
    return max(1, min(120, every_seconds // 4))


def signal_name(unit: str) -> str:
    """The signal that records a failure of ``unit`` (unit names carry @ and .)."""
    return "failed-" + re.sub(r"[^a-z0-9_-]+", "-", unit.lower()).strip("-")


def producer_unit_for_signal(name: str) -> str | None:
    """The producer unit whose failure signal is ``name``, or None. ``failed-mishe-producer-X-service`` is
    ``mishe-producer-X.service``; accepted only when ``signal_name`` maps it back to ``name``, so a lossy mapping cannot
    name a different unit (failure.clear_recovered uses this for incidents that predate the ``unit`` field)."""
    if not (name.startswith("failed-mishe-producer-") and name.endswith("-service")):
        return None
    candidate = name[len("failed-"):-len("-service")] + ".service"
    return candidate if signal_name(candidate) == name else None


PLANT_UNIT_PREFIXES = ("mishe-wake", "mishe-producer-", "mishe-failed@", "mishe-doctor", "mishe-arm", "mishe-next-due")


def is_plant_unit(name: str) -> bool:
    """Whether a unit is one this runtime generated, not a foreign consumer with a ``mishe-`` prefix."""
    return name.startswith(PLANT_UNIT_PREFIXES)


def is_health_wake(unit: str, prefix: str = "mishe") -> bool:
    # The health debounce is part of health's wake: its failure must not be routed to health's own inbox,
    # which the debounce watches (review of 20f172c7: a self-routed failure retriggers the debounce).
    return unit in {f"{prefix}-wake@health.service", f"{prefix}-wake-debounce-health.service"}


def user_timer_names(glob: str) -> list[str]:
    """Names of user timers matching ``glob``, loaded or not (systemctl output decoded here)."""
    listed = subprocess.run(
        ["systemctl", "--user", "list-units", "--type=timer", "--all", "--plain",
         "--no-legend", glob],
        check=False, capture_output=True, text=True).stdout
    return [line.split()[0] for line in listed.splitlines() if line.strip()]

def legacy_next_due_base(base: str) -> str | None:
    """The pre-prefix ``mishe-next-due-<tag>`` base for ``base``'s home tag, or None.

    Timers armed by a pin predating per-plant naming carry the main plant's prefix with this
    home's tag. Decoded here (unit-name text) so callers need no string parsing of their own.
    """
    stem, sep, tag = base.rpartition("-next-due-")
    if not sep or not tag or base.startswith("mishe-next-due-"):
        return None
    return f"mishe-next-due-{tag}"


REVIEW_UNIT_PREFIX = "mishe-release-review-"
"""Unit-name prefix shared by a first review and its retry units."""

REVIEW_RETRY_UNIT_PREFIX = "mishe-release-review-retry-"
"""Unit-name prefix a failed release review's transient retry unit is started under."""

REVIEW_RETRY_LIVE_STATES = frozenset({"active", "activating", "reloading"})
"""``ACTIVE`` column values that mean a retry rung still exists and will still fire."""


def live_review_retry_units(prefix: str = REVIEW_UNIT_PREFIX, *, run=None) -> dict[str, dict[str, tuple[str, ...]]]:
    """``sha[:12]`` → ``{"timers": (...), "services": (...)}`` of live review units.

    A first review runs as ``<prefix><sha[:12]>[-<previous[:12]>]`` and a retry
    unit as ``<prefix>retry-<sha[:12]>-<epoch>``, so the name carries the record
    it reviews. ``--all`` also lists units that were stopped, which is how a rung
    a stop/collect cycle removed is told apart from one that merely has not fired
    yet (``active``/``waiting``) or is running now (``active``/``activating``).
    The groups let a caller replace a pending deadline without killing work: a
    ``.timer`` may be stopped and re-armed, a ``.service`` is a review running now
    and must never be duplicated.
    A manager that cannot answer yields no entry: the caller then re-arms, the
    earlier behaviour, which costs one duplicate and never a stranded review.
    """
    run = subprocess.run if run is None else run
    try:
        result = run(["systemctl", "--user", "list-units", prefix + "*", "--all",
                      "--plain", "--no-legend"], capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return {}
    found = {}
    for row in (getattr(result, "stdout", "") or "").splitlines():
        columns = row.split()
        if len(columns) > 2 and columns[0].startswith(prefix) \
                and columns[2] in REVIEW_RETRY_LIVE_STATES:
            rest = columns[0][len(prefix):]
            if rest.startswith("retry-"):
                rest = rest[len("retry-"):]
            sha = rest.split("-", 1)[0]
            group = found.setdefault(sha, {"timers": [], "services": []})
            group["timers" if columns[0].endswith(".timer") else "services"].append(columns[0])
    return {sha: {key: tuple(names) for key, names in groups.items()}
            for sha, groups in found.items()}


def _show_properties(units_argv: list[str], props: str) -> dict[str, dict[str, str]]:
    """One batched ``systemctl show`` for many units: unit id -> {property: value}.

    A missing unit still gets its own (empty) block, so a caller keyed by id sees it as
    unseen rather than merging it with a neighbour. Decoded here (systemctl output text).
    The call is bounded: a stalled systemd manager must not block an arming producer past
    its own engine limit (rtail-producer-delivery-cadence hit a 120 s limit here when the
    manager was mid-delivery).
    """
    if not units_argv:
        return {}
    try:
        listed = subprocess.run(["systemctl", "--user", "show", *units_argv, "-p", props],
                                check=False, capture_output=True, text=True, timeout=20.0).stdout
    except subprocess.TimeoutExpired:
        # A stalled systemd manager burns the arming producer's engine limit here. A timed-out
        # show yields empty blocks and the caller falls back to replacing the timer instead of
        # crashing the arm (rtail-producer-delivery-cadence hit a 120 s limit when the manager
        # was mid-delivery).
        return {}
    blocks: dict[str, dict[str, str]] = {}
    pending: dict[str, str] = {}
    current: dict[str, str] | None = None
    for line in listed.splitlines():
        if not line.strip():
            current = None
            pending = {}
            continue
        key, sep, value = line.partition("=")
        if not sep:
            continue
        if key == "Id":
            current = dict(pending)
            blocks[value.strip()] = current
            current[key] = value.strip()
        elif current is not None:
            current[key] = value.strip()
        else:
            # systemctl prints properties before Id within a block (verified live).
            pending[key] = value.strip()
    return blocks


def timers_run_release(timers: list[str], root: str) -> bool:
    """True when every timer's service runs the release at ``root`` (PYTHONPATH decoded here).

    Two batched shows for all timers/services instead of one round-trip each: under host
    load each ``systemctl show`` cost 0.2-1.3 s (2026-12-15 yield-latency measurement), and
    the arm no-op check runs on every producer signal write.
    """
    trigger_blocks = _show_properties(timers, "Id,Triggers")
    services = sorted({b["Triggers"] for b in trigger_blocks.values() if b.get("Triggers")})
    env_blocks = _show_properties(services, "Id,Environment")
    for service in services:
        env = env_blocks.get(service, {}).get("Environment", "")
        if f"PYTHONPATH={root}" not in env.split():
            return False
    return True


def manager_error(result) -> str:
    """A short manager error from a failed systemd-run/ctl call, decoded here."""
    text = (result.stderr or result.stdout or b"")
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return text.strip() or f"rc={result.returncode}"


def unit_is_active(unit: str, *, timeout: float = 15.0) -> bool:
    """True when the unit is active or activating (a running Type=oneshot reports activating)."""
    try:
        result = subprocess.run(["systemctl", "--user", "show", "--property=ActiveState", "--value", unit],
                                check=False, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    return result.stdout.strip() in {"active", "activating", "reloading"}


def loaded_site_service_names(listing: str, prefix: str) -> list[str]:
    """Loaded non-template services under ``prefix`` from ``list-units`` text.

    ``list-units --all --type=service --no-legend`` prints one fixed-column
    row per unit systemd has loaded: name, load state, active state, sub
    state. Only ``loaded`` rows count: a ``not-found`` row names a unit whose
    file systemd cannot find, and the ``●`` failed-unit rows name generated
    ``name@instance.service.service`` aliases rather than the unit itself.
    A template instance (``name@role.service``) is left out: ``systemctl
    show`` rejects a whole batch when one of its names is a template.
    """
    units: list[str] = []
    seen: set[str] = set()
    for row in listing.splitlines():
        columns = row.split()
        if columns and columns[0] == "●":
            columns = columns[1:]
        if len(columns) < 2:
            continue
        unit = columns[0]
        if (columns[1] != "loaded" or not unit.startswith(prefix)
                or not unit.endswith(".service") or "@" in unit
                or unit in seen):
            continue
        seen.add(unit)
        units.append(unit)
    return units


def _generated_marker(text: str) -> str | None:
    """The generated-unit marker line of ``text``, or None when the text is not generated.

    Each plant patches MARKER in its own release. A different marker at a path this plant
    renders means the 2026-11-20 03:54Z collision: the other plant used our prefix with its
    own marker. ``sync`` reclaims that path (it only writes paths it renders, so the path is
    ours); a correctly prefixed other plant writes names we never touch.
    """
    first = text.splitlines()[0] if text else ""
    return first if first.startswith("# ") and "-generated: " in first else None


def _write_unit(path: Path, text: str) -> None:
    """Install one unit file atomically, so no reader or reload sees a half-written unit.

    A concurrent ``systemctl daemon-reload`` or ``doctor`` read once observed truncated
    units while ``sync`` rewrote them (2026-11-10: two arm producers failed arming the
    next-due timer in the same window as a reload storm). Write a hidden sibling — systemd
    ignores hidden files and ``_installed`` skips them, so a leak from an interrupted run
    is inert — then rename it into place.
    """
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _installed(cfg: Config) -> dict:
    found = {}
    if not cfg.unit_dir.is_dir():
        return found
    for path in sorted(cfg.unit_dir.rglob("*")):
        if path.name.startswith("."):                      # systemd ignores hidden files; so do we
            continue
        if path.is_file() and not path.is_symlink() and not any(part.endswith(".wants") for part in path.parts):
            rel = str(path.relative_to(cfg.unit_dir))
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeError:
                continue
            # The marker is derived from the same plant prefix as the unit name. A sibling
            # plant (m2shell, 2026-11-21) installs marked units into this same directory;
            # without the prefix check sync unlinked them and doctor called them stale.
            if text.startswith(marker_for(cfg.prefix)) and rel.startswith(f"{cfg.prefix}-"):
                found[rel] = text
    return found


def _install_runner_link(home: Path, report: SyncReport) -> None:
    """Make the schedule's runner path open the pinned release's bytes.

    ``duties.json`` runs ``SITE/checks-runner/observer-checks.py`` every 900 s, and the
    checks that read the runner's tables read that same path. It used to be a hand-copied
    file: nothing installed it, so it kept whatever bytes were current when someone last
    copied it. Measured 2026-11-17: promotion of ``0e67fdb1`` failed
    ``tests/test_runner_bytes.py`` because the live copy hashed ``43f980fd`` (the
    2026-11-16 file) while the commit carried ``9a84df2f``, and only a stale docstring
    differed.

    Pointing the path through ``runtime/current`` fixes the class rather than that copy:
    the pointer is swapped atomically at activation, and every activation runs this sync,
    so the schedule and the checks that read it open the reviewed bytes of the release the
    plant runs. A regular file already at the path is kept, renamed aside as
    ``<name>.pre-link-<epoch>``, never silently overwritten.
    """
    link = Path(home) / RUNNER_SITE_PATH
    if not (Path(home) / "runtime" / "current" / RUNNER_SITE_PATH).is_file():
        return                      # no pin carrying the runner: leave the path as it is
    if link.is_symlink() and os.readlink(link) == RUNNER_LINK:
        return
    if link.is_symlink() or link.exists():
        aside = link.with_name(f"{link.name}.pre-link-{int(time.time())}")
        while aside.exists() or aside.is_symlink():
            aside = aside.with_name(aside.name + "-" + str(os.getpid()))
        link.rename(aside)
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(RUNNER_LINK, link)
    report.linked.append(str(RUNNER_SITE_PATH))


def _retired_manifest_units(repo) -> list[str]:
    """Producer units ``duties.json`` lists under ``retired`` (empty when unreadable)."""
    data = json.loads((Path(repo) / "duties.json").read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return []
    found: list[str] = []
    for row in data.get("retired") or []:
        if isinstance(row, dict):
            found.extend(str(u) for u in row.get("units") or [])
    return found


def _retire_listed_signals(cfg, producers) -> list[str]:
    """Retire registry entries ``duties.json`` retired but sync left behind.

    Retiring a duty removes its producer timer, but the signal registration
    persists — the new pin never registers it again — so signal-coverage
    flags it stale forever (local-engine-probe, 2026-12-15: duty retired in
    2c45a9273, sync removed the timer, registry entry orphaned until a hand
    ``signal retire``). Prune here, the step that removed the timer, and
    only names the manifest lists as retired that are not also declared
    producers — a name a duty still declares is never touched.
    """
    declared = {p.name for p in producers}
    try:
        units_listed = _retired_manifest_units(cfg.repo)
    except (OSError, ValueError):
        return []
    now = time.time()
    retired = []
    for unit in units_listed:
        base = unit.removesuffix(".service")
        bases = [base]
        # A retired row may name the unit with the plant prefix (the real
        # producer name, mishe-producer-X.service) instead of the signal name
        # X. Signal-coverage then reads X stale forever: 2026-12-22 retired
        # mishe-producer-note3-body-app.service and left note3-body-app.
        prefixed = f"{cfg.prefix}-producer-"
        if base.startswith(prefixed) and len(base) > len(prefixed):
            bases.append(base[len(prefixed):])
        candidates = []
        for stem in bases:
            candidates += [stem, signal_name(f"{cfg.prefix}-producer-{stem}.service")]
        for name in candidates:
            if name in declared or name not in signal_store.registry(cfg.home):
                continue
            try:
                signal_store.retire(cfg.home, name, now=now,
                                    reason=f"duties.json retired {unit!r} (retired with its duty; "
                                           "sync pruned the orphaned registration)")
            except ValueError:
                continue
            retired.append(name)
    return retired

def sync(cfg: Config, roles, *, producers=(), resolvers=None, runner=None, uninstall: bool = False,
         enable: bool = True, preserve_marker: bool = False) -> SyncReport:
    """Write generated units, remove stale generated ones, reload systemd.

    ``uninstall`` renders nothing, so every generated unit is stale and goes. A
    trigger is disabled before its file is removed, so no enable link dangles. With
    ``enable=False`` the files are installed and systemd reloaded, but no trigger is
    enabled or started: installed, not running.
    """
    if not uninstall:
        # ``doctor`` is the one signal sync itself registers. A registration made
        # before ``reoffer`` existed has no recheck path: yielding.settle arms a
        # known disposition's recheck wake only for a reoffered, subscribed signal
        # (yielding.py), so the disposition lapses unserved — signal-coverage
        # flagged exactly that on 2026-12-12. Self-heal it here, carrying the
        # existing subscribers and wake_on forward (register replaces the entry).
        existing = signal_store.registry(cfg.home).get("doctor")
        if existing is None:
            signal_store.register(cfg.home, "doctor", max_age=3 * cfg.doctor_every,
                                  subscribers=["health"], reoffer=3600)
        elif "reoffer" not in existing:
            signal_store.register(cfg.home, "doctor", max_age=float(existing.get("max_age", 3 * cfg.doctor_every)),
                                  subscribers=existing.get("subscribers", ["health"]), reoffer=3600,
                                  wake_on=existing.get("wake_on", "change"))
        for name in ("inbox", "signals"):       # watched parents must exist; the watched files must not
            (cfg.home / name).mkdir(parents=True, exist_ok=True)
    expected = {} if uninstall else render(cfg, roles, producers=producers, resolvers=resolvers)
    report = SyncReport()
    if not uninstall:
        _install_runner_link(cfg.home, report)
        report.retired = _retire_listed_signals(cfg, producers)
    for rel, text in expected.items():
        path = cfg.unit_dir / rel
        existing = None
        if path.exists():
            try:
                existing = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                existing = None
        if existing is not None:
            marker = _generated_marker(existing)
            if marker is not None and marker != marker_for(cfg.prefix):
                # 2026-11-20 03:54Z: the second plant's promotion rendered with
                # prefix="mishe" but its own MARKER and rewrote 179 of this plant's
                # units. The path is one we render, so it is ours: reclaim it rather
                # than leave doctor RED "...: missing" until a manual unlink. The
                # other plant's correctly prefixed units use names we never touch.
                report.reclaimed.append(rel)
        if existing != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_unit(path, text)
            report.written.append(rel)
    stale = [rel for rel in _installed(cfg) if rel not in expected]
    if runner is not None:
        # One call, no per-unit reload: `disable` without --no-reload reloads the manager,
        # and one reload per stale trigger in a large prune (rtail 2026-12-26: ~150 timers)
        # takes minutes under the plant lock and writes the containment drop-in's 1G
        # MemoryHigh back onto every running unit each time (wake-memory-floor RED).
        triggers = [rel for rel in stale if rel.endswith((".path", ".timer"))]
        if triggers:
            runner(["systemctl", "--user", "disable", "--now", "--no-reload", *triggers])
    for rel in stale:
        (cfg.unit_dir / rel).unlink()
        report.removed.append(rel)
    # One explicit reload per sync, and one enable call per kind: a per-unit loop spawns
    # one systemctl process per trigger and can hold the plant lock for minutes.
    if runner is not None and (report.written or report.removed or enable):
        runner(["systemctl", "--user", "daemon-reload"])
    if runner is not None and enable:
        triggers, arms = [], []
        for rel in sorted(expected):                 # desired state, not the diff: idempotent
            if rel.endswith((".path", ".timer")):
                triggers.append(rel)
            elif rel.endswith("-arm.service"):
                arms.append(rel)                     # re-arms the next-due timer at boot
        if arms:
            runner(["systemctl", "--user", "enable", "--no-reload", *arms])   # boot re-arm first: a failing trigger enable must not skip it
        if triggers:
            runner(["systemctl", "--user", "enable", "--now", "--no-reload", *triggers])
    marker = cfg.home / "units-installed"
    # Only a sync that actually talks to systemd may change the site's claim. ``runner is None``
    # (--no-systemctl) is a render or a held probe: it enables no trigger, so it must revoke none
    # either. 2026-11-17 23:41Z a scratch `sync --no-systemctl --no-enable --unit-dir /tmp/probe`
    # deleted this marker; runtime_cli.scheduler() then took its record-only branch and stopped
    # arming mishe-next-due timers, so the 5-minute next-due-armed producer went RED.
    if runner is not None:
        if uninstall or (not enable and not preserve_marker):
            marker.unlink(missing_ok=True)
        elif enable:
            marker.write_text("units installed and enabled by mishe sync\n", encoding="utf-8")
    return report


def _pin_import_problems(pythonpath: str) -> list:
    """Every relative import in the pinned package must resolve inside that pin.

    A unit can be GREEN while its PYTHONPATH pin is missing a module the package
    imports (the observer-checks failure of 2026-11-05 imported revive_boundary
    from a stale runtime). Static and deterministic: nothing is executed.
    """
    pkg = Path(pythonpath) / "mishe_tauftauf"
    if not (pkg / "__init__.py").is_file():
        return [f"pin {pythonpath}: mishe_tauftauf package missing"]

    def has_module(base_dir: Path, parts) -> bool:
        base = base_dir.joinpath(*parts)
        return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()

    # Parse each file once and reuse the trees: import-target _module_names lookups
    # would otherwise reparse the same modules per import (measured 4x the package's
    # file count in parses per call, ~2 s of every doctor run on the live pin). The
    # trees are also kept in _PIN_FILE_CACHE across calls in one process.
    texts, trees, unreadable = {}, {}, {}
    files = sorted(pkg.rglob("*.py"))
    for src in files:
        try:
            stat = src.stat()
            key = (str(src), stat.st_mtime_ns, stat.st_size)
            cached = _PIN_FILE_CACHE.get(key)
            if cached is None:
                text = src.read_text(encoding="utf-8")
                cached = _PIN_FILE_CACHE[key] = (text, ast.parse(text, filename=str(src)))
            texts[src], trees[src] = cached
        except (SyntaxError, UnicodeDecodeError, OSError) as exc:
            unreadable[src] = type(exc).__name__
            texts[src] = trees[src] = None
    # Grouped per file and flattened in file order at the end: exactly the list the
    # single-pass scan produced (unreadable files interleaved where they sort), so
    # consumers that assert on it see no change.
    by_file = {}
    for src in files:
        problems = []
        if src in unreadable:
            by_file[src] = [f"pin {src.relative_to(pkg)}: unreadable ({unreadable[src]})"]
            continue
        rel = src.relative_to(pkg)
        # One walk per file, collecting the relative imports: the per-import resolution below
        # is unchanged, so the reported problems and their order stay identical.
        relative_imports = [node for node in ast.walk(trees[src])
                            if isinstance(node, ast.ImportFrom) and node.level >= 1]
        for node in relative_imports:
            # A relative import resolves from the file's own package, one directory up per extra dot.
            anchor = src.parent
            for _ in range(node.level - 1):
                anchor = anchor.parent
            if not anchor.is_relative_to(pkg):
                problems.append(f"pin {rel}: relative import escapes the package")
                continue
            if node.module:
                parts = node.module.split(".")
                if not has_module(anchor, parts):
                    problems.append(f"pin {rel}: imports missing module {node.module}")
                    continue
                target = anchor.joinpath(*parts)
                target_file = target.with_suffix(".py") if target.with_suffix(".py").is_file() else target / "__init__.py"
                known = _module_names(target_file, trees, texts)
                for alias in node.names:
                    # A name is reported missing only when the target is fully static (no star import, no __getattr__) and the name
                    # is neither defined/imported there nor a submodule: a stale pin can lack a symbol as well as a module.
                    if alias.name != "*" and known is not None and alias.name not in known and not has_module(anchor.joinpath(*parts), [alias.name]):
                        problems.append(f"pin {rel}: {node.module} does not define {alias.name}")
            else:
                exported = _module_names(anchor / "__init__.py", trees, texts)
                for alias in node.names:
                    if alias.name != "*" and not has_module(anchor, [alias.name]) and (exported is None or alias.name not in exported):
                        problems.append(f"pin {rel}: imports missing module {alias.name}")
        by_file[src] = problems
    return [problem for src in files for problem in by_file[src]]


def _module_names(path: Path, trees=None, texts=None):
    """Top-level names a module defines or imports (including inside top-level if/try/with/for blocks), or None when that cannot be
    decided statically (unreadable, a star import or a module ``__getattr__``): unknown is never reported as missing."""
    tree = (trees or {}).get(path)
    text = (texts or {}).get(path)
    if tree is None or text is None:                    # outside the caller's parsed set: parse it here
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
        except (SyntaxError, UnicodeDecodeError, OSError):
            return None
    if any(marker in text for marker in ("globals()", "__dict__", "sys.modules", "setattr(")):
        return None                                   # the namespace is built at run time: undecidable, so never reported as missing
    names, dynamic = set(), [False]

    def targets(node):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for item in node.elts:
                targets(item)
        elif isinstance(node, ast.Starred):
            targets(node.value)

    def visit(body):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Import):
                names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "*":
                        dynamic[0] = True
                    names.add(alias.asname or alias.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                    targets(target)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                targets(node.target); visit(node.body); visit(node.orelse)
            elif isinstance(node, (ast.If, ast.While)):
                visit(node.body); visit(node.orelse)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                visit(node.body)
            elif isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
                visit(node.body); visit(node.orelse); visit(node.finalbody)
                for handler in node.handlers:
                    visit(handler.body)
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    visit(case.body)
            elif type(node).__name__ == "TypeAlias":
                targets(node.name)
            elif hasattr(node, "body") and isinstance(getattr(node, "body"), list):
                dynamic[0] = True                      # a statement kind this scan does not know that nests statements: undecidable

    visit(tree.body)
    if dynamic[0] or "__getattr__" in names:
        return None
    return names


def _wrapper_pythonpath(wrapper: Path):
    """The PYTHONPATH the site's operator wrapper exports, or None when it names none."""
    for line in wrapper.read_text(encoding="utf-8").splitlines():
        if line.startswith("export PYTHONPATH="):
            return line[len("export PYTHONPATH="):].strip().strip("'\"")
    return None


def _wrapper_pin_problems(home: Path, known: dict | None = None) -> list:
    """The operator wrapper's PYTHONPATH pin must import every module it names.

    The 2026-11-05 renderer failure came through this wrapper: its stale runtime pin
    lacked revive_boundary while the units stayed GREEN. Unreadable or unpinned
    wrappers are reported, never treated as clean. ``known`` maps a pythonpath to
    problems computed moments earlier in the same doctor run (the units pin is
    usually the very same release): pass it to skip reparsing the same pin.
    """
    wrapper = home / "bin" / "mishe-tauftauf"
    try:
        pin = _wrapper_pythonpath(wrapper)
    except OSError as exc:
        return [f"wrapper {wrapper.name}: unreadable ({type(exc).__name__})"]
    if pin is None:
        return [f"wrapper {wrapper.name}: exports no PYTHONPATH pin"]
    # The units pin is typically ``runtime/current/src`` while the wrapper exports the
    # resolved release path: compare real directories, not spelling.
    if known is not None:
        for known_pin, known_problems in known.items():
            if str(Path(known_pin).resolve()) == str(Path(pin).resolve()):
                return [f"wrapper {p}" for p in known_problems]
    return [f"wrapper {p}" for p in _pin_import_problems(pin)]


def _exclusive_dispatch_held(home) -> bool:
    """True while a promotion/delivery holds the dispatch lock exclusively.

    Wakes hold that lock shared; a shared non-blocking attempt coexists with wakes
    and fails only against an exclusive holder. Missing or unreadable lock state
    reads as not held: doctor must never block or fail on lock-file access.
    """
    from .core.state import DispatchStore
    dispatch = Path(home) / "dispatch"
    if not dispatch.is_dir():
        return False
    path = DispatchStore(dispatch).lock_path
    if not path.exists():
        return False
    try:
        with path.open("a+") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        return False
    return False


def _unit_problems(cfg: Config, expected: dict, installed: dict, our_marker: str):
    """Unit comparison problems and the paths another plant generated at ours."""
    problems = []
    foreign = []
    for rel, text in expected.items():
        if rel not in installed:
            problems.append(f"{rel}: missing")
            path = cfg.unit_dir / rel
            try:
                marker = _generated_marker(path.read_text(encoding="utf-8")) if path.is_file() else None
            except (OSError, UnicodeError):
                marker = None
            if marker is not None and marker != our_marker:
                # _installed() skips foreign markers, so a collision reads as "missing".
                # A separate line names the other plant and the now-working recovery
                # action without changing the existing per-unit problem contract.
                owner = marker.split("-generated:", 1)[0].lstrip("# ").strip()
                foreign.append((rel, owner))
                problems.append(f"{rel}: foreign-generated by {owner} at our path; run `mishe sync` to reclaim")
        elif installed[rel] != text:
            problems.append(f"{rel}: drift from generated content (run `mishe sync` to regenerate)")
    for rel in installed:
        if rel not in expected:
            problems.append(f"{rel}: stale generated unit")
    return problems, foreign


def _settled_unit_problems(cfg, roles, *, producers=(), resolvers=None, our_marker,
                           problems, foreign, pause=None):
    """Recompare units while a promotion may still be syncing them.

    ``release_promotion.activate()`` moves ``runtime/current`` before its sync
    rewrites the units, so a doctor run overlapping that window renders expected
    from the new release against old installed files. The exclusive dispatch lock
    is held for the whole activation: while it is held a unit diff is in-flight,
    so wait for it to settle (or to clear) and compare again once before reporting.
    ``pause`` (the plant-lock handle) releases the shared plant lock while
    sleeping: activation's sync needs the plant lock exclusively after taking the
    dispatch lock, so holding it here would deadlock the sync being waited on.
    """
    if not problems:
        return problems, foreign
    deadline = time.monotonic() + DOCTOR_PROMOTION_SETTLE_S
    while True:
        if _exclusive_dispatch_held(cfg.home):
            if time.monotonic() >= deadline:
                break
            if pause is not None:
                with pause():
                    time.sleep(DOCTOR_PROMOTION_POLL_S)
            else:
                time.sleep(DOCTOR_PROMOTION_POLL_S)
        expected = render(cfg, roles, producers=producers, resolvers=resolvers)
        installed = _installed(cfg)
        problems, foreign = _unit_problems(cfg, expected, installed, our_marker)
        if not problems or not _exclusive_dispatch_held(cfg.home):
            return problems, foreign
    return problems, foreign


def doctor(cfg: Config, roles, *, producers=(), resolvers=None, phase=None, settle_pause=None) -> DoctorReport:
    # ``phase`` (optional) names each substep as it completes, so a doctor run killed
    # by TimeoutStartSec shows which step blocked instead of one lumped gap
    # (2026-12-15 14:25Z: 119 s between phase lines, 4.2 s CPU — blocked, unattributed).
    def _ph(what: str) -> None:
        if phase is not None:
            phase(what)
    try:
        expected = render(cfg, roles, producers=producers, resolvers=resolvers)
        _ph("doctor rendered expected units")
        installed = _installed(cfg)
        _ph("doctor read installed units")
    except OSError as exc:
        return DoctorReport("UNKNOWN", [f"cannot read installed units: {exc}"])
    pin_problems = _pin_import_problems(cfg.pythonpath)
    _ph("doctor checked pin imports")
    problems = relay_script_problems(cfg)
    problems += pin_problems + _wrapper_pin_problems(cfg.home, known={cfg.pythonpath: pin_problems})
    our_marker = marker_for(cfg.prefix)
    problems += cross_plant.release_problems(cfg.home, our_prefix=cfg.prefix, our_marker=our_marker)
    _ph("doctor checked relay, wrapper pin and cross-plant releases")
    unit_problems, foreign = _unit_problems(cfg, expected, installed, our_marker)
    try:
        unit_problems, foreign = _settled_unit_problems(
            cfg, roles, producers=producers, resolvers=resolvers, our_marker=our_marker,
            problems=unit_problems, foreign=foreign, pause=settle_pause)
    except OSError as exc:
        return DoctorReport("UNKNOWN", [f"cannot read installed units: {exc}"])
    problems += unit_problems
    if len(foreign) >= 2:
        # A 179-unit collision (2026-11-20 03:54Z) buries the per-unit lines past
        # doctor_reason's 400-char limit. Lead the cause with a count so a mind woken
        # by the RED edge sees the scope and the single reclaim action immediately;
        # the per-unit lines stay for consumers and the single-unit case.
        owners = ", ".join(sorted({owner for _, owner in foreign}))
        problems.insert(0, f"{len(foreign)} of our units are foreign-generated by {owners}; "
                           "run `mishe sync` to reclaim them all")
    return DoctorReport("RED" if problems else "GREEN", problems)

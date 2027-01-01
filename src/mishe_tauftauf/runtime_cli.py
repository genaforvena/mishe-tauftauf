"""Command line for the observation-driven runtime, registered into the one ``mishe`` parser."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

EXIT = {"unknown": 3, "failed": 4}
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def _unexpanded_command(text: str) -> bool:
    """One line that is wholly ``$(...)`` or backticks: a quoted heredoc passed the command, not its output."""
    lone = text.strip()
    if "\n" in lone or len(lone) < 3:
        return False
    return lone.startswith("$(") and lone.endswith(")") or lone[0] == lone[-1] == "`"


def duration(text: str) -> float:
    if not text or text[-1] not in UNITS or not text[:-1].replace(".", "", 1).isdigit():
        raise argparse.ArgumentTypeError(f"duration {text!r} must look like 90s, 30m, 2h or 1d")
    return float(text[:-1]) * UNITS[text[-1]]


def _hold_writer_identity(environ=None) -> str:
    """Identity tokens for whoever ran `mishe hold on`.

    Appended to the hold text so a short hold that ends with no recorded
    disposition still names its writer when the detector's later RED is read.
    A wake caller carries role/wake/invocation; a plain shell carries only uid.
    """
    environ = os.environ if environ is None else environ
    tokens = [f"uid={os.getuid()}"]
    for env_key, label in (("MISHE_ROLE", "role"), ("MISHE_WAKE_KEY", "wake"),
                           ("INVOCATION_ID", "invocation")):
        value = environ.get(env_key)
        if value:
            tokens.append(f"{label}={value}")
    return " ".join(tokens)


def _wake_identity(environ=None) -> str:
    """The wake this command runs inside, or '' for a plain shell or a service."""
    environ = os.environ if environ is None else environ
    role = environ.get("MISHE_ROLE") or ""
    key = environ.get("MISHE_WAKE_KEY") or ""
    if not role and not key:
        return ""
    return " ".join(part for part in (f"role={role}" if role else "", f"wake={key}" if key else ""))


def _refuse_promotion_from_wake(command: str) -> None:
    """Refuse a direct promotion from inside a wake, which can never acquire the lock it drains.

    A running wake holds the shared dispatch lock (wake.py ``_Worker.run``) and
    ``held_delivery_lock`` waits for every holder to drain before taking it
    exclusively. A wake that calls advance/promote therefore waits on itself until
    the engine hard cap kills the wake (2026-12-27 witness wake: 35 min, cut with
    bg job still running), fails the wake unit, and single-flight-blocks the
    automatic delivery cadence for the whole wait (08:35-09:02, every tick skipped).
    """
    who = _wake_identity()
    if not who:
        return
    raise ValueError(
        f"release {command} cannot run inside a wake ({who}): the wake holds the shared "
        "dispatch lock the promotion drains, so the call waits on itself until the hard "
        f"cap kills the wake and blocks the delivery cadence. Queue it with `mishe release "
        "request --sha ... --previous ... --check-file ... --observe-file ...` and yield; "
        f"the automatic cadence promotes it. Manual drivers outside a wake use `mishe release {command}`.")


# Tape entries whose record payloads doctor verifies per run. A cold slice of 2000
# entries measured 0.3-0.5 s (2026-11-09), so 20000 keeps a run to a few seconds
# and a cold full tape (~230 s measured) completes in about 15 doctor runs.
FEED_VERIFY_SLICE = 20000
# A cycle whose run count exceeds this multiple of the runs needed to cover the tape
# length it began with is stalled: the tape is outgrowing verification, so records stop
# being covered while every run still succeeds. The budget is frozen at cycle start so
# growth during the cycle cannot inflate the expected count and hide the stall.
FEED_VERIFY_STALL_FACTOR = 3


def default_home() -> Path:
    value = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    return Path(value) if value else Path(".mishe-tauftauf")


def default_pythonpath() -> str:
    """The runtime the installed wake unit runs, else this checkout's src.

    Generated units pin PYTHONPATH to the release they were rendered from, so a
    plain ``doctor`` run from the working tree must compare against that pin,
    not against whatever checkout the command happens to import from.

    Plants share one user manager with different prefixes (``mishe-``,
    ``tgft-``, ...), so the wake unit to read is the one whose
    ``MISHE_SEED_HOME`` names the wanted home, not always ``mishe-wake@``.
    A wanted home with no installed wake unit falls back to this checkout.
    """
    from .revive_boundary import pinned_path
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    checkout = str(Path(__file__).resolve().parents[1])
    wanted = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if wanted:
        try:
            paths = sorted(unit_dir.glob("*-wake@.service"))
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
            if installed_home and Path(wanted).resolve() == Path(installed_home).resolve():
                return pinned_path(text) or checkout
        return checkout
    try:
        text = (unit_dir / "mishe-wake@.service").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        text = ""
    return pinned_path(text) or checkout


def declared_roles(home: Path) -> list[str]:
    from .roles import declared
    return sorted(declared(home))


def scheduler(home: Path):
    from . import arm as armmod
    """Real systemd timer when this site has installed units; otherwise record only."""
    def schedule(epoch):
        from .state_files import write_json
        installed = (home / "units-installed").exists() and shutil.which("systemd-run")
        if installed:
            from . import signal_store
            signal_store.expire(home, now=time.time())
            if not (home / "hold").exists():
                from . import wake
                # Resume first: its admission gate may add an engine-wait intention, and the
                # timer must target that retry rather than the pre-resume target.
                wake.resume_owed(home, declared_roles(home), now=time.time())
            epoch = armmod.target(home)
        write_json(home / "next-due.json", {"at": epoch})
        if installed:
            armmod.systemd_scheduler(epoch, command=[sys.executable, "-m", "mishe_tauftauf",
                                                     "--home", str(home), "due"],
                                     lock=home / "next-due.lock", source=armmod.pin_source(home))
    return schedule


def parse_when(text: str) -> dict:
    if not text.startswith("signal:"):
        raise argparse.ArgumentTypeError("--when must look like signal:NAME=VALUE or signal:NAME@STATE")
    body = text[len("signal:"):]
    if "=" in body:
        name, value = body.split("=", 1)
        # A state word ("OK"/"STALE"/"UNKNOWN") is not a reading: ``signal_store.observe`` refuses
        # to store one, so ``{equals: "UNKNOWN"}`` can never be met even while the signal is
        # UNKNOWN — the mind asks to be woken on the state and silently gets a dead subscription.
        # Map a state word onto the state condition; every other value stays a value comparison.
        from .live_signal import OK, STALE, UNKNOWN
        if value in (OK, STALE, UNKNOWN):
            return {"signal": name, "state": value}
        return {"signal": name, "equals": value}
    if "@" in body:
        name, state = body.split("@", 1)
        return {"signal": name, "state": state}
    raise argparse.ArgumentTypeError("--when needs =VALUE or @STATE")

def signal_text(name: str, sig, now: float) -> str:
    """One signal as words: value or state, age, source, the event behind it and present reason.

    ``Signal`` is a dataclass, so printing it shows an epoch and quoted fields. A person reading
    ``mishe signal show`` needs the merged cause and the freshness the docs promise instead.
    ``event`` names the occurrence behind the reading (a pin's SHA and phase); without it a
    promoted pin's VERIFIED is indistinguishable from the previous pin's, and a reader has to
    reconcile ``runtime/current`` by hand. It is printed only when the stored reading carries one.
    """
    from .plant_view import _stamp
    from .plant_view_boundary import safe
    head = f"{name}: {sig.value} (OK)" if sig.state == "OK" else f"{name}: {sig.state}"
    when = _stamp(sig.observed_at, now) if sig.observed_at is not None else "never observed"
    event = getattr(sig, "event", None)
    line = (f"{head}, observed {when}, from {safe(sig.source)}"
            + (f" ({safe(event)})" if event else ""))
    return line + (f" - {safe(sig.reason)}" if sig.reason else "")


def disposition_text(record: dict, now: float) -> str:
    """The active disposition answering a signal, one line a reader can act on.

    A dispositioned RED stays RED; without this line a reader of ``mishe signal
    show`` saw only the RED and had to look the answer up elsewhere to know
    whether it was already decided, by whom and until when.
    """
    from .plant_view import _stamp
    from .plant_view_boundary import safe
    recheck = record.get("recheck_at")
    when = _stamp(recheck, now) if isinstance(recheck, (int, float)) and not isinstance(recheck, bool) else "time UNKNOWN"
    evidence = " ".join(str(record.get("evidence", "")).split())
    return (f"  disposition: {safe(str(record.get('kind', 'known')))}, "
            f"owner {safe(str(record.get('owner', '')))}, recheck {when} - {safe(evidence)}")


def signal_edges_text(rows, limit: int) -> list[str]:
    """The newest ``limit`` stored edges of one signal, oldest first, as words.

    ``mishe signal show`` prints only the current reading. A wake triggered by an
    edge that recovered before the wake ran (plant-cpu-throttle RED at 13:51:30Z,
    GREEN at 13:53:47Z, wake at 14:08:45Z) therefore arrived as a GREEN line with
    no cause; the stored edges are the record of what happened.
    """
    if limit <= 0:
        return []
    from .plant_view_boundary import safe
    if not rows:
        return ["  no stored edges"]
    shown = rows[-limit:]
    lines = [f"  last {len(shown)} of {len(rows)} edge(s):"]
    for edge in shown:
        at = edge.get("at")
        when = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
                if isinstance(at, (int, float)) and not isinstance(at, bool) else "unknown time")
        state, value = edge.get("state"), edge.get("value")
        reading = value if state in (None, "OK") else state
        line = f"    {when} {safe(str(reading)) if reading is not None else '?'}"
        rev = edge.get("rev")
        if isinstance(rev, int) and not isinstance(rev, bool):
            line += f" (rev {rev})"
        event = edge.get("event")
        if event:
            line += f" [{safe(str(event))}]"
        reason = edge.get("reason")
        if reason:
            line += f" - {safe(str(reason))}"
        lines.append(line)
    return lines


def edge_runs(rows) -> list[dict]:
    """The stored edges folded into consecutive runs, oldest first.

    ``edges.jsonl`` keeps one row per transition, so a person asking "how long was it
    RED" pairs each RED with the next healthy edge by hand, and the open run has no
    closing edge yet. A check's RED is stored as state OK with value "RED" (GREEN is
    value "GREEN"), while an unreadable probe stores state UNKNOWN: a row is unhealthy
    when its state is not OK or its value is RED or UNKNOWN. Edges of the same class
    join one run: an UNKNOWN edge does not end a RED, the same rule ``turn_at`` uses,
    because UNKNOWN is "not measured", not recovery. Each run carries ``unhealthy``,
    ``start``, ``end`` (None while open), ``seconds`` (None while open), the ``reason``
    that first appeared in it and ``end_edges`` (further edges folded in after start).
    """
    runs: list[dict] = []
    for edge in rows:
        at = edge.get("at")
        if not isinstance(at, (int, float)) or isinstance(at, bool):
            continue
        state, value = edge.get("state"), edge.get("value")
        unhealthy = state not in (None, "OK") or value in ("RED", "UNKNOWN")
        if runs and runs[-1]["unhealthy"] == unhealthy:
            run = runs[-1]
            run["end_edges"] += 1
            if unhealthy and run["reason"] is None and edge.get("reason"):
                run["reason"] = edge.get("reason")
            continue
        runs.append({"unhealthy": unhealthy, "start": at, "end": None, "seconds": None,
                     "reason": edge.get("reason") if unhealthy else None,
                     "end_edges": 0})
    for run, nxt in zip(runs, runs[1:]):
        run["end"] = nxt["start"]
        run["seconds"] = nxt["start"] - run["start"]
    return runs


def edge_runs_text(runs, now: float) -> str:
    """One line: the unhealthy runs, their total time, and the run still open.

    The total alone hides the longest incidents: gpu-free read "166 unhealthy
    run(s), 70.30h in total" on 2026-12-22 while one neighbour run
    (row37-pool-05.service) was 19.0 h of it, so a resolver saw a flap count and
    missed a day-long hold. The longest closed unhealthy run is named with its
    start, length and reason.
    """
    def dur(seconds: float) -> str:
        minutes = seconds / 60
        return f"{minutes:.0f}m" if minutes < 90 else f"{minutes / 60:.2f}h"

    incidents = [r for r in runs if r["unhealthy"]]
    open_run = runs[-1] if runs and runs[-1]["end"] is None else None
    total = sum(r["seconds"] or 0 for r in incidents if r["seconds"] is not None)
    if open_run is not None and open_run["unhealthy"]:
        total += max(0.0, now - open_run["start"])
    parts = [f"  {len(incidents)} unhealthy run(s), {dur(total)} in total"]
    closed = [r for r in incidents if r["seconds"] is not None]
    if closed and len(incidents) > 1:
        longest = max(closed, key=lambda r: r["seconds"])
        since = time.strftime("%m-%d %H:%MZ", time.gmtime(longest["start"]))
        reason = longest.get("reason")
        parts.append(f"longest {dur(longest['seconds'])} from {since}"
                     + (f" - {reason}" if reason else ""))
    if open_run is None:
        parts.append("none open")
    else:
        since = time.strftime("%H:%M:%SZ", time.gmtime(open_run["start"]))
        held = dur(max(0.0, now - open_run["start"]))
        kind = "unhealthy" if open_run["unhealthy"] else "healthy"
        parts.append(f"{kind} since {since} ({held})")
    return ", ".join(parts)


WAKE_TIMEOUT = 1800.0                      # equals wake.DEFAULT_TIMEOUT (pinned by a test)
YIELD_RESULTS = ("changed", "verified", "blocked")   # equals yielding.RESULTS (pinned by a test)

def _unit_flags(p) -> None:
    """Unit-rendering flags shared by every command that writes or checks generated units."""
    p.add_argument("--unit-dir", type=Path, default=Path.home() / ".config" / "systemd" / "user")
    p.add_argument("--prefix", default="mishe")
    p.add_argument("--no-slices", action="store_true", help="scratch namespaces: no host slices")
    p.add_argument("--pythonpath", default=default_pythonpath())
    p.add_argument("--repo", type=Path, default=os.environ.get("MISHE_REPO") or Path.cwd())


def _regenerate_units(args, home: Path, now: float) -> int:
    """Rewrite the generated units after a signal's subscribers changed, like a plain ``mishe sync``.

    Plain-sync semantics: enable stays on so the units-installed claim survives (a runner-backed
    no-enable sync deletes it, 2026-11-17 outage).
    """
    return run_units(argparse.Namespace(command="sync", repo=args.repo, source_repo=None,
                                        pythonpath=args.pythonpath, unit_dir=args.unit_dir,
                                        prefix=args.prefix, no_slices=args.no_slices,
                                        no_systemctl=args.no_systemctl, no_enable=False,
                                        uninstall=False), home, now)


def register(sub) -> None:
    """Add the runtime commands to the ``mishe`` parser. Heavy modules load only when a command runs."""
    def add(*args, **kwargs):
        p = sub.add_parser(*args, **kwargs)
        p.set_defaults(func=cmd_runtime)
        return p
    p = add("budget-produce"); p.add_argument("--out", type=Path, help="write atomically here; omit for a dry-run to stdout")
    p = add("wake"); p.add_argument("role"); p.add_argument("--timeout", type=float, default=WAKE_TIMEOUT)
    p.add_argument("--repo", type=Path, default=os.environ.get("MISHE_REPO"), help="engine working directory (default: MISHE_REPO)")
    p.add_argument("--dry-run", action="store_true",
                   help="print what the wake would do (owed reasons, engine, model, argv) and change nothing")
    p = add("yield"); p.add_argument("--result", choices=YIELD_RESULTS, required=True)
    p.add_argument("--continue", dest="continue_", action="store_true")
    p.add_argument("--again", type=duration); p.add_argument("--when", type=parse_when)
    p.add_argument("--file", type=Path, help="wall text file (default: stdin)")
    p.add_argument("--work-file", type=Path)
    p.add_argument("--artifact", type=Path, action="append", default=[])
    release = add("release").add_subparsers(dest="release_command", required=True)
    p = release.add_parser("promote"); p.set_defaults(func=cmd_runtime)
    p.add_argument("--sha", required=True); p.add_argument("--previous", required=True)
    p.add_argument("--check-file", type=Path, required=True); p.add_argument("--observe-file", type=Path, required=True)
    p.add_argument("--strong-patch"); p.add_argument("--repo", type=Path, default=os.environ.get("MISHE_REPO"))
    p.add_argument("--sync-repo", type=Path, help="site checkout the generated units name (default: the site home's parent); --repo names the checkout holding the SHAs")
    p = release.add_parser("request"); p.set_defaults(func=cmd_runtime)
    p.add_argument("--sha", required=True); p.add_argument("--previous", required=True)
    p.add_argument("--check-file", type=Path); p.add_argument("--observe-file", type=Path)
    p.add_argument("--patch", help="Fresh reviewed strong patch with activation/recovery plan")
    p.add_argument("--repo", type=Path, default=os.environ.get("MISHE_REPO"))
    p = release.add_parser("advance"); p.set_defaults(func=cmd_runtime)
    p.add_argument("--check-file", type=Path); p.add_argument("--observe-file", type=Path)
    p.add_argument("--sha", help="explicit commit to consider as head (default: repository HEAD)")
    p.add_argument("--plan", action="store_true", help="print the advance target and stop, with no effect")
    p.add_argument("--repo", type=Path, default=os.environ.get("MISHE_REPO"))
    p.add_argument("--sync-repo", type=Path, help="site checkout the generated units name (default: the site home's parent); --repo names the checkout holding the SHAs")
    p = release.add_parser("consume"); p.set_defaults(func=cmd_runtime)
    for action in ("revert", "review"):
        p = release.add_parser(action); p.set_defaults(func=cmd_runtime); p.add_argument("--id", required=True)
    comp = add("component").add_subparsers(dest="component_command", required=True)
    p = comp.add_parser("promote"); p.set_defaults(func=cmd_runtime)
    p.add_argument("name"); p.add_argument("sha"); p.add_argument("--check-file", type=Path, required=True)
    p.add_argument("--repo", type=Path, default=os.environ.get("MISHE_REPO"))
    p.add_argument("--no-install", dest="install", action="store_false", default=True,
                   help="skip copying the promoted bytes to $SITE/bin/NAME (staging only; consumers still read that install)")
    p = comp.add_parser("install", help="copy promoted bytes to $SITE/bin/NAME (the step promotion alone does not do)"); p.set_defaults(func=cmd_runtime); p.add_argument("name")
    p = comp.add_parser("rollback"); p.set_defaults(func=cmd_runtime); p.add_argument("name")
    p = comp.add_parser("verify"); p.set_defaults(func=cmd_runtime); p.add_argument("name", nargs="?")
    work = add("work").add_subparsers(dest="work_command", required=True)
    p = work.add_parser("poll"); p.set_defaults(func=cmd_runtime)
    p.add_argument("--repo", type=Path, default=os.environ.get("MISHE_REPO"))
    p = work.add_parser("check"); p.set_defaults(func=cmd_runtime)
    p.add_argument("--file", type=Path, required=True); p.add_argument("--output", type=Path, required=True)
    p.add_argument("--repo", type=Path, default=os.environ.get("MISHE_REPO"))
    p = work.add_parser("show"); p.set_defaults(func=cmd_runtime); p.add_argument("role")
    p = work.add_parser("set"); p.set_defaults(func=cmd_runtime); p.add_argument("--file", type=Path, required=True)
    p.add_argument("--role", help="explicit operator target; residents may edit only their own role")
    p = work.add_parser("report"); p.set_defaults(func=cmd_runtime)
    p.add_argument("--start", required=True); p.add_argument("--end", required=True); p.add_argument("--output", type=Path, required=True)
    sig = add("signal").add_subparsers(dest="signal_command", required=True)
    p = sig.add_parser("register"); p.set_defaults(func=cmd_runtime); p.add_argument("name"); p.add_argument("--max-age", type=float, required=True)
    p.add_argument("--subscribers", default="")
    _unit_flags(p)   # register regenerates units when subscribers change (see run())
    p.add_argument("--no-systemctl", action="store_true",
                   help="rewrite the generated unit files but do not talk to systemd (scratch renders, tests)")
    p = sig.add_parser("observe"); p.set_defaults(func=cmd_runtime); p.add_argument("name"); p.add_argument("value"); p.add_argument("--source", default="cli")
    p.add_argument("--event", default=None, help="the occurrence behind the reading (e.g. a pin id): a new event is an edge even for the same value")
    p.add_argument("--reason", default="", help="the cause behind a not-OK reading, stored on the reading itself for subscribers")
    p = sig.add_parser("observe-unknown", help="record that NAME could not be read (state UNKNOWN); unlike observe, it does not refresh freshness")
    p.set_defaults(func=cmd_runtime); p.add_argument("name"); p.add_argument("--reason", default="no readable observation"); p.add_argument("--source", default="cli")
    p = sig.add_parser("retire", help="remove a closed experiment's signal (registration and files) with a recorded reason"); p.set_defaults(func=cmd_runtime)
    p.add_argument("name"); p.add_argument("--reason", required=True)
    _unit_flags(p)   # retire regenerates units when the retired name was watched (see run())
    p.add_argument("--no-systemctl", action="store_true",
                   help="rewrite the generated unit files but do not talk to systemd (scratch renders, tests)")
    p = sig.add_parser("show"); p.set_defaults(func=cmd_runtime); p.add_argument("name")
    p.add_argument("--edges", type=int, default=0, metavar="N",
                   help="also print the newest N stored transitions of NAME from signals/edges.jsonl (oldest first)")
    p = sig.add_parser("run", help="observe NAME by running CMD from SITE_HOME: exit 0 GREEN, declared red exits RED, other exits UNKNOWN",
                       usage="mishe signal run NAME [--red-codes CODES] [--unknown-codes CODES] [--green-codes CODES] [--timeout SECONDS] -- CMD...",
                       epilog="The check command is required after -- (everything after it runs untouched, from SITE_HOME); without it the run errors. Example: mishe signal run gardener-weeds --red-codes 1 -- /absolute/path/weeds-check.sh")
    p.add_argument("name"); p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--red-codes", default="2", help="exit codes that mean RED (default 2)")
    p.add_argument("--unknown-codes", default="none", help="exit codes that mean stale or missing input: UNKNOWN, unit succeeds")
    p.add_argument("--green-codes", default="none", help="exit codes that mean a live non-fault state: GREEN, unit succeeds")
    p.set_defaults(cmd=[])
    p = add("produce"); p.add_argument("name")
    inbox = add("inbox").add_subparsers(dest="inbox_command", required=True)
    p = inbox.add_parser("touch"); p.set_defaults(func=cmd_runtime); p.add_argument("role")
    hold = add("hold"); hold.add_argument("state", choices=("on", "off", "status"))
    hold.add_argument("--reason", default=None,
                      help="why autonomous work must stop; required for 'on' and must not be the old default 'held'")
    add("arm"); add("due"); add("migrate")
    p = add("plants", help="list the plants bound to this host's unit directory and check their units")
    p.add_argument("--unit-dir", type=Path, default=Path.home() / ".config" / "systemd" / "user")
    p.add_argument("--adopt", action="store_true", help="bind unbound plants whose generated units name one site")
    p = add("wake-debounce"); p.add_argument("role"); p.add_argument("--window", type=float, required=True)
    p.add_argument("--linger", type=float, default=0.0,
                   help="keep the debounce unit active this many seconds so path triggers coalesce inside the host start budget")
    p = add("failed"); p.add_argument("unit")
    for name in ("sync", "doctor"):
        p = add(name)
        _unit_flags(p)
        if name == "sync":
            p.add_argument("--no-systemctl", action="store_true")
            p.add_argument("--no-enable", action="store_true", help="install the units but enable and start no trigger")
            p.add_argument("--uninstall", action="store_true", help="remove the generated units (and only those)")
            p.add_argument("--claim-prefix", action="store_true",
                           help="bind a prefix that has no units yet to this site (a new plant)")
            p.add_argument("--rebind-prefix", action="store_true",
                           help="move a prefix or a site to another binding on purpose; never needed in normal use")
        else:
            p.add_argument("--no-observe", action="store_true",
                           help="report to stdout only; do not publish the doctor meta-signal, so a "
                                "diagnostic run cannot wake its health subscriber")


def run(args) -> int:
    from . import arm as armmod
    from . import engines, owed, signal_store, wake, yielding
    home = args.home.resolve()
    now = time.time()
    if args.command == "budget-produce":
        from . import budget_producer
        return budget_producer.main(home, args.out)
    if args.command == "component":
        from . import components
        return components.main_component(args)
    if args.command == "release":
        from . import release_promotion as promotion, work_boundary
        import json
        if args.release_command == "request":
            from . import delivery_requests
            result = delivery_requests.enqueue(home, args.repo, args.sha, previous=args.previous,
                role=os.environ.get("MISHE_ROLE"), key=os.environ.get("MISHE_WAKE_KEY"), patch=args.patch,
                check=work_boundary.argv_file(args.check_file) if args.check_file else None,
                observe=work_boundary.argv_file(args.observe_file) if args.observe_file else None)
            print(json.dumps(result, indent=2))
            return 0
        if args.release_command == "consume":
            from . import delivery_requests
            result = delivery_requests.consume(home)
            wake.resume_owed(home, declared_roles(home), now=now)
            armmod.arm(home, scheduler=scheduler(home))
            print(json.dumps(result, indent=2))
            return 0
        if args.release_command == "advance":
            if args.repo is None:
                raise ValueError("release advance needs --repo")
            pin = promotion.current_link(home).resolve().name
            if len(pin) != 40 or any(c not in "0123456789abcdef" for c in pin):
                raise ValueError("release advance: runtime/current does not name a release")
            target, reason = promotion.advance_target(args.repo, pin, head=args.sha)
            if target is None and not args.plan and args.sha == pin:
                # Explicit same-sha request (the cadence's dead-at-activation
                # retry, 2026-12-15 f4a4e1f9): the pin already names the target,
                # but that promotion died before confirming activation or
                # observing consumers. Re-promote it from itself; advance_target
                # alone can never name it (no commits after the pin).
                target = pin
            if args.plan or target is None:
                print(json.dumps(dict(pin=pin, target=target, reason=reason), indent=2))
                return 0
            if args.check_file is None or args.observe_file is None:
                raise ValueError("release advance needs --check-file and --observe-file to advance")
            _refuse_promotion_from_wake("advance")
            result = promotion.promote(home, args.repo, target, sync_repo=(args.sync_repo or home.parent),
                check=work_boundary.argv_file(args.check_file), observe=work_boundary.argv_file(args.observe_file),
                previous=pin, wait_s=promotion.activation_hold_s(home))
            print(json.dumps(result, indent=2))
            return 0 if result.get("phase") == "delivered" else 3
        if args.release_command == "promote":
            _refuse_promotion_from_wake("promote")
            result = promotion.promote(home, args.repo, args.sha, sync_repo=(args.sync_repo or home.parent),
                check=work_boundary.argv_file(args.check_file), observe=work_boundary.argv_file(args.observe_file),
                previous=args.previous, strong_patch=args.strong_patch)
        elif args.release_command == "revert": result = promotion.revert(home, args.id)
        else: result = promotion.review(home, args.id)
        print(json.dumps(result, indent=2))
        return 0 if result.get("phase") in ("delivered", "reverted", "reviewed", "review-pending") else 3
    if args.command == "work":
        from . import work_state, work_metrics
        from .state_files import read_json, write_json
        import json
        if args.work_command == "poll":
            from . import release_promotion, delivery_requests
            delivery_requests.consume(home)
            release_promotion.merge_reviews(home)
            skipped = []
            rearmed = release_promotion.rearm_lost_review_retries(home, skipped=skipped)
            rerun = release_promotion.schedule_inconclusive_reruns(home, skipped=skipped)
            reminded = release_promotion.reoffer_open_review_findings(home, clock=lambda: now)
            work_state.sweep(home, repo=args.repo, now=now)
            print("work watches checked" +
                  (f"; re-armed {len(rearmed)} lost review retries" if rearmed else "") +
                  (f"; skipped {len(skipped)} review retries on a busy lock" if skipped else "") +
                  (f"; scheduled {len(rerun)} inconclusive review rerun(s)" if rerun else "") +
                  (f"; reminded {len(reminded)} owner(s) of open review findings" if reminded else ""))
            return 0
        if args.work_command == "check":
            from . import work_receipts, work_boundary
            if not args.output.resolve().is_relative_to(home): raise ValueError("check output must be under SITE_HOME")
            result = work_receipts.check(args.repo, work_boundary.argv_file(args.file), now=now)
            role, key = os.environ.get("MISHE_ROLE"), os.environ.get("MISHE_WAKE_KEY")
            if role and key:
                from .observations import validate_slug
                validate_slug(key)
                result.update(role=role, wake_key=key)
                write_json(home/"wakes"/f"{key}.check-{time.time_ns()}.json", result)
            write_json(args.output, result)
            return 0 if result["code"] == 0 and result["bound"] else 2
        if args.work_command == "show":
            print(json.dumps(work_state.load(home, args.role), indent=2))
        elif args.work_command == "set":
            record = read_json(args.file)
            resident = os.environ.get("MISHE_ROLE")
            role = resident or args.role
            if not role or record.get("role") != role or (resident and args.role and args.role != resident):
                raise ValueError("work role must match current wake or explicit operator --role")
            work_state.save(home, role, record)
        else:
            from datetime import datetime
            def epoch(value):
                dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if dt.tzinfo is None: raise ValueError("report timestamps need timezone")
                return dt.timestamp()
            result = work_metrics.report(home, start=epoch(args.start), end=epoch(args.end))
            if not args.output.resolve().is_relative_to(home): raise ValueError("output must be under SITE_HOME")
            write_json(args.output, result)
            print(f"{result['wakes']} wakes; {len(result['attributed_commits'])} attributed commits; missing usage={result['missing_usage']}")
        return 0
    if args.command == "signal":
        if args.signal_command == "register":
            subscribers = [s for s in args.subscribers.split(",") if s]
            # A subscriber that is not a declared role gets no wake: its wake .path unit is generated
            # from the charters, so the registration looks right while nothing ever listens. Say it
            # here and still register, because a charter may follow in the same setup step.
            from .roles import declared
            known = declared(home)
            missing = [s for s in subscribers if s not in known]
            if missing:
                sys.stderr.write(f"signal register: {', '.join(missing)} has no charter in "
                                 f"{home / 'charters'}, so it will not be woken; create the charter "
                                 f"and run `mishe sync` to subscribe it\n")
            previous = signal_store.registry(home).get(args.name) or {}
            before = sorted(previous.get("subscribers", []))
            signal_store.register(home, args.name, max_age=args.max_age, subscribers=subscribers)
            after = sorted(set(subscribers))
            if after != before:
                # A subscribed name is a PathChanged watch in each subscriber's generated wake
                # .path unit; a registration that only changes the registry leaves the installed
                # unit stale, so doctor flags drift until someone runs `mishe sync` (2027-01-01
                # 11:22Z subq-empty-args registered for steward and missed the path unit). This
                # command is the caller with a sync, so it regenerates the units itself.
                print(f"  subscribers: {', '.join(after) or 'none'} — regenerating units to update the watch lines")
                regen = _regenerate_units(args, home, now)
                if regen:
                    # The registration itself stands; only the unit regeneration was refused.
                    # Plant-lock refusal (exit 2) for an unbound/foreign site means this home
                    # cannot own the target unit dir (scratch sandbox clone, or an unbound home).
                    # The registration is correct and a sandbox novice task cannot act on the
                    # refusal. Warn and keep exit 0 only for that case; every other failure
                    # (including a real broken sync on the owning site) stays non-zero.
                    print(f"mishe: {args.name} is registered, but its units were not regenerated: "
                          f"the sync above was refused (exit {regen}). In a sandbox, render into a "
                          f"scratch unit dir instead: mishe signal register {args.name} "
                          f"--max-age {args.max_age:g} --subscribers {','.join(subscribers)} "
                          f"--unit-dir PATH --no-systemctl", file=sys.stderr)
                    if regen == 2:
                        from . import plant_lock as _pl
                        reg = _pl.registry(Path(args.unit_dir))
                        owner = (reg.get(args.prefix) or {}).get("home")
                        foreign = owner is not None and Path(owner).resolve() != home.resolve()
                        unbound = (owner is None
                                   and not _pl.evidence(Path(args.unit_dir), args.prefix)
                                   and not any(isinstance(e, dict) and Path(e.get("home", "")).resolve() == home.resolve()
                                               for p, e in reg.items() if p != args.prefix))
                        # Exit 0 only for the unbound/foreign-site plant-lock refusal (DM: novice
                        # sandbox clone, unbound target). Every other regeneration failure stays
                        # non-zero so a real broken sync on the owning site is visible.
                        if foreign or unbound:
                            return 0
                    return regen
        elif args.signal_command == "observe":
            edge = signal_store.observe(home, args.name, args.value, now=now, source=args.source, event=args.event, reason=args.reason)
            armmod.arm(home, scheduler=scheduler(home))
            print("edge" if edge else "refreshed")
        elif args.signal_command == "observe-unknown":
            edge = signal_store.observe_unknown(home, args.name, now=now, reason=args.reason, source=args.source)
            # A recorded UNKNOWN changes what is due: the signal no longer waits for its expiry, and the
            # timer that would expire it must be re-armed to the next real due thing. Every other command
            # that writes signal state arms (observe, signal run, produce); this one did not, so the timer
            # kept firing on the old target after the reading had already been superseded.
            armmod.arm(home, scheduler=scheduler(home))
            print("edge" if edge else "unchanged")
        elif args.signal_command == "run":
            from . import producers
            command = args.cmd
            if not command:
                raise ValueError("signal run needs a command after --")
            # The producer runs in SITE_HOME, so a relative script path typed in the caller's directory
            # (./check.sh) would not exist there (DM 311852: EngineNotStarted, silent). Resolve a path-like
            # program against the caller's cwd when that file exists; bare names keep their PATH lookup.
            if "/" in command[0] and not os.path.isabs(command[0]) and os.path.exists(command[0]):
                command = [os.path.abspath(command[0])] + list(command[1:])
            # A producer that overruns its unit's TimeoutStartSec is SIGTERMed by systemd with no trace of
            # where it was (2026-11-25 unit-restart-churn: check printed exit=0, process still alive 53 s later).
            # Dump every thread's stack to the journal on SIGTERM, then let the default action terminate.
            import faulthandler
            import signal as _signal
            faulthandler.register(_signal.SIGTERM, file=sys.stderr, all_threads=True, chain=True)
            # Arm inside the producer's floor guard (``after``): the arm tail can wait on locks
            # while the unit is still live, and a delivery reload there left it at 1G unguarded
            # (2026-12-14 17:46Z inotify-headroom RED).
            code = producers.run(home, args.name, command, now=now, timeout=args.timeout,
                                red_codes=tuple(int(c) for c in args.red_codes.split(",") if c != "none"),
                                unknown_codes=tuple(int(c) for c in args.unknown_codes.split(",") if c != "none"),
                                green_codes=tuple(int(c) for c in args.green_codes.split(",") if c != "none"),
                                after=lambda: armmod.arm(home, scheduler=scheduler(home)))
            return code
        elif args.signal_command == "retire":
            subscribers = signal_store.retire(home, args.name, now=now, reason=args.reason)
            armmod.arm(home, scheduler=scheduler(home))
            print(f"retired {args.name}")
            if subscribers:
                # A subscribed name is a PathChanged watch in each subscriber's generated wake
                # .path unit; retire removes it from the registry but not from the installed
                # unit, and printing the sync hint was not enough: the 19:32Z and 20:07Z retires
                # each left the stale watch line installed and bought a doctor RED plus a health
                # wake. This command is the caller with a sync, so it regenerates the units
                # itself. Plain-sync semantics: enable stays on so the units-installed claim
                # survives (a runner-backed no-enable sync deletes it, 2026-11-17 outage).
                print(f"  watched by: {', '.join(subscribers)} — regenerating units to drop the stale watch line")
                regen = _regenerate_units(args, home, now)
                if regen:
                    # The retire itself stands (registration and files are gone); only the unit
                    # regeneration was refused (DM 312871: a sandbox retire against the live unit
                    # dir printed the refusal yet exited 0, so the reader could not tell whether
                    # regeneration happened). Fail visibly and name the sandbox-safe invocation.
                    print(f"mishe: {args.name} is retired, but its units were not regenerated: "
                          f"the sync above was refused (exit {regen}). In a sandbox, render into a "
                          f"scratch unit dir instead: mishe signal retire {args.name} --reason \"...\" "
                          f"--unit-dir PATH --no-systemctl", file=sys.stderr)
                    return regen
                if args.name in signal_store.registry(home):
                    raise ValueError(f"{args.name} was re-registered by the regeneration: a duty or "
                                     "builtin still declares it — retire the duty first, then the signal")
        else:
            print(signal_text(args.name, signal_store.read(home, args.name, now=now), now))
            from . import dispositions
            known = dispositions.active(home, args.name, now=now)
            if known is not None:
                print(disposition_text(known, now))
            if args.edges < 0:
                raise ValueError("--edges must be 0 or greater")
            if args.edges:
                from .plant_view_boundary import safe
                try:
                    rows = signal_store.history(home, [args.name]).get(args.name, [])
                except (OSError, UnicodeError) as exc:
                    print(f"  edge history unavailable: {safe(str(exc))}")
                else:
                    for line in signal_edges_text(rows, args.edges):
                        print(line)
                    print(edge_runs_text(edge_runs(rows), now))
        return 0
    if args.command == "produce":
        from . import producers
        try:
            print(producers.produce(home, args.name, now=now,
                                    after=lambda: armmod.arm(home, scheduler=scheduler(home))))
        except producers.ObservationFailed as exc:
            print(f"mishe: {args.name}: observation failed: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.command == "inbox":
        owed.touch_inbox(home, args.role)
        return 0
    if args.command == "hold":
        path = home / "hold"
        if args.state == "on":
            reason = (args.reason or "").strip()
            if not reason or reason == "held":
                print("mishe hold on needs --reason explaining why autonomous work must stop; "
                      "the old default 'held' is refused", file=sys.stderr)
                return 2
            path.write_text(f"{reason}\nwriter: {_hold_writer_identity()}\n")
        elif args.state == "off":
            path.unlink(missing_ok=True)
            wake.resume_owed(home, declared_roles(home), now=now)  # wakes that arrived while held would not otherwise return
            armmod.arm(home, scheduler=scheduler(home))
        print("held" if path.exists() else "running")
        return 0
    if args.command == "wake-debounce":
        begun = time.time()
        started = wake.debounced_start(home, args.role, args.window)
        if started is None:
            armmod.arm(home, scheduler=scheduler(home))
        # Stay active so path triggers that arrive during the window are absorbed by systemd
        # instead of starting this oneshot again inside the host's 3-per-5-min start budget.
        if args.linger > 0:
            time.sleep(max(0.0, args.linger - (time.time() - begun)))
        return 0
    if args.command == "arm":
        print(armmod.arm(home, scheduler=scheduler(home)))
        return 0
    if args.command == "due":
        roles = declared_roles(home)
        print(armmod.due(home, now=now, scheduler=scheduler(home), roles=roles,
                         starter=wake.starter_for(home)))
        return 0
    if args.command == "yield":
        role, key = os.environ.get("MISHE_ROLE"), os.environ.get("MISHE_WAKE_KEY")
        if not role or not key:
            print("mishe: yield only works inside a wake (MISHE_ROLE and MISHE_WAKE_KEY are unset)", file=sys.stderr)
            return 2
        from .state_files import read_json
        text = args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read()
        if _unexpanded_command(text):
            print("mishe: the wall text is only an unexpanded shell command, not its output; nothing was saved. "
                  "Redirect the file into yield instead: mishe yield --result RESULT < wall.md", file=sys.stderr)
            return 2
        message = yielding.settle(home, role, key, text=text, result=args.result, now=now,
                                  continue_=args.continue_, again=args.again, when=args.when,
                                  artifacts=args.artifact, work_record=read_json(args.work_file) if args.work_file else None)
        # Print before arming: settle already wrote the receipt, and under host load the arm's
        # systemctl round-trips pushed a yield past the harness window, so the one-shot engine
        # exited on a backgrounded command and the settled wake was recorded as lost (2026-12-15,
        # 11 losses in 24 h). An arm failure after settle is reported, never allowed to swallow
        # the receipt line.
        print(message, flush=True)
        try:
            armmod.arm(home, scheduler=scheduler(home))
        except Exception as exc:  # noqa: BLE001 - the receipt is settled; a failed re-arm must stay visible
            print(f"mishe: yield settled but re-arm failed: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "migrate":
        import json
        from . import migrate
        print(json.dumps(migrate.apply(home, declared_roles(home), now=now), sort_keys=True))
        return 0
    if args.command == "failed":
        from . import failure, work_boundary
        refused = failure.refusal(args.unit)
        if refused:
            print(refused, file=sys.stderr)
            return 2
        try:
            print(failure.report(home, args.unit, now=now, signature=work_boundary.failure_signature(args.unit)))
        except TimeoutError as exc:
            # The signal and re-offer are already recorded; only the resolver's message was not
            # published. Fail visibly (exit 3) instead of a 60 s SIGTERM with no trace.
            print(f"mishe: failure recorded, resolver message not published: {exc}", file=sys.stderr)
            return 3
        return 0
    if args.command in ("sync", "doctor"):
        return run_units(args, home, now)
    if args.command == "novice":
        from . import novice_cli
        return novice_cli.run(args)
    if args.command == "plants":
        return run_plants(args)
    role = args.role                                   # wake
    selected = engines.for_role(home, role)
    if args.dry_run:
        import json
        plan = wake.preview(home, role, engine=selected, now=now, repo=args.repo)
        print(json.dumps(plan, indent=2, sort_keys=True))
        return {"run": 0, "skip": 0, "wait": 0, "held": 2}.get(plan["would"], 0)
    result = wake.run_wake(home, role, roles=declared_roles(home), engine=selected,
                           now=now, timeout=args.timeout, repo=args.repo, lock_wait=args.timeout)
    print(f"wake {role}: {result.outcome}" + (f" ({result.detail})" if result.detail else ""))
    if result.outcome == "waiting" or wake._model_wait_pending(home, declared_roles(home)):
        armmod.arm(home, scheduler=scheduler(home))
    return EXIT.get(result.outcome, 0)


def run_units(args, home: Path, now: float) -> int:
    """sync and doctor, under the plant lock: one prefix, one site (see plant_lock)."""
    from . import plant_lock
    if not home.is_dir():                   # before the plant lock: a bogus home must not wait on the host's lock
        raise ValueError(f"site home does not exist: {home}")
    live = Path(args.unit_dir).resolve() == (Path.home() / ".config" / "systemd" / "user").resolve()
    binds = args.command == "sync" and not getattr(args, "uninstall", False)
    # The phase line carries the step's own seconds beside the run total. With only the total,
    # the 2026-12-16 02:54Z promotion read "waiting for the plant lock at 637.3s" and sent a
    # reader hunting a lock wait that never happened: the lock is acquired in milliseconds, and
    # the 637 s was this process's own start plus the step before. Both lines printed 637.3 s.
    _phase("reached the plant lock")
    try:
        if args.command == "doctor":
            # Doctor must not hold the shared plant lock while waiting for a
            # promotion's sync: activation holds the dispatch lock and then asks
            # the plant lock exclusively for its sync, so holding it across the
            # wait deadlocks the sync doctor is waiting for (2026-12-27 08:06Z).
            hold = plant_lock.Hold(home, args.prefix, args.unit_dir, live=live, bind=binds,
                                   claim=getattr(args, "claim_prefix", False),
                                   rebind=getattr(args, "rebind_prefix", False))
            with hold:
                _phase("plant lock held")
                return _run_units(args, home, now, plant_hold=hold)
        with plant_lock.guard(home, args.prefix, args.unit_dir, live=live, bind=binds,
                              claim=getattr(args, "claim_prefix", False),
                              rebind=getattr(args, "rebind_prefix", False)):
            _phase("plant lock held")
            return _run_units(args, home, now)
    except plant_lock.PlantLockError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


def run_plants(args) -> int:
    """List the plants bound in the live unit directory, or adopt unbound ones from their units."""
    from . import plant_lock
    unit_dir = Path(args.unit_dir)
    if getattr(args, "adopt", False):
        for line in plant_lock.adopt(unit_dir) or ["nothing to adopt"]:
            print(line)
    plants = plant_lock.registry(unit_dir)
    for prefix, entry in sorted(plants.items()):
        print(f"{prefix}\t{entry.get('home')}")
    problems = plant_lock.problems(unit_dir)
    for problem in problems:
        print(f"PROBLEM {problem}")
    return 1 if problems else 0
def _phase(what: str) -> None:
    """A timestamped phase line on stderr, so a TimeoutStartSec kill names where the run died.

    Journald keeps partial lines, but a doctor run that prints nothing between start and the
    SIGTERM leaves only the CPU and memory peak to guess from (2026-12-14 03:39Z: 8.5 s CPU,
    1.0G peak, killed at 300 s, no way to tell reclaim from a lock wait). Each line prints the
    step's own seconds as well as the run total: the total alone cannot separate a slow step
    from the one before it, which is how a 637 s process start read as a 637 s lock wait.
    """
    global _PHASE_LAST
    now = time.monotonic()
    total, step = now - _PHASE_CLOCK, now - _PHASE_LAST
    _PHASE_LAST = now
    print(f"mishe: doctor phase {what} at {total:.1f}s (step {step:.1f}s)",
          file=sys.stderr, flush=True)


_PHASE_CLOCK = _PHASE_LAST = time.monotonic()


def _run_units(args, home: Path, now: float, *, plant_hold=None) -> int:
    import subprocess
    from . import signal_store, units
    if not home.is_dir():                   # before anything writes: a bogus home must stay uncreated
        raise ValueError(f"site home does not exist: {home}")
    _phase(f"{args.command} {home} (plant lock next)")
    cfg = units.Config(home=home, repo=Path(args.repo).resolve(), python=sys.executable,
                       pythonpath=args.pythonpath, unit_dir=args.unit_dir, prefix=args.prefix,
                       **({"plants_slice": None, "lifeline_slice": None} if args.no_slices else {}))
    roles = declared_roles(home)
    from . import producers
    from . import duties
    from .state_files import write_json
    from .work_boundary import duties_source
    source_repo = Path(getattr(args, "source_repo", None) or duties_source(cfg.repo, args.pythonpath)).resolve()
    # Only the writer registers: a doctor run that added watches for the manifest it is reading would
    # change the expectation it is checked against (see producers.load). And only a sync that installs
    # where systemd loads the units may claim them: a render into a scratch --unit-dir writes no unit
    # systemd runs, so registering its duties leaves a signal with no producer that turns UNKNOWN on
    # its max_age and wakes the resolver (2026-11-17: main-publication registered 23:30:53 by a probe
    # render from the checkout, no mishe-producer-main-publication unit existed, signal UNKNOWN 23:50).
    live_units = (Path.home() / ".config" / "systemd" / "user").resolve()
    installs = (args.command == "sync" and not getattr(args, "uninstall", False)
                and Path(args.unit_dir).resolve() == live_units)
    register = installs
    declared = producers.load(home, python=sys.executable, declared=duties.declared(cfg.repo, home, source=source_repo),
                              register=register)
    declared += producers.load(home, python=sys.executable, register=register)
    _phase("producers and duties loaded")
    resolvers = duties.resolvers(source_repo, args.prefix)
    write_json(home / "resolvers.generated.json", resolvers)
    _phase("resolvers written")
    if args.command == "sync":
        runner = None if args.no_systemctl else (lambda c: subprocess.run(c, check=True))
        report = units.sync(cfg, roles, producers=declared, resolvers=resolvers, runner=runner,
                            uninstall=args.uninstall, enable=not args.no_enable,
                            preserve_marker=getattr(args, "preserve_marker", False))
        print(f"written {len(report.written)}, removed {len(report.removed)}")
        if report.linked:
            print("linked " + ", ".join(report.linked))
        return 0
    doctor_report = units.doctor(cfg, roles, producers=declared, resolvers=resolvers,
                                 phase=lambda w: _phase(w),
                                 settle_pause=plant_hold.paused if plant_hold is not None else None)
    from . import plant_lock as _plants
    if Path(args.unit_dir).resolve() == live_units:
        for problem in _plants.problems(Path(args.unit_dir)):
            doctor_report.state = "RED"
            doctor_report.problems.append(problem)
    from . import release_promotion
    for problem in release_promotion.probe_problems(home, cfg.unit_dir, now=now, prefix=cfg.prefix):
        doctor_report.state = "RED"
        doctor_report.problems.append(problem)
    # Self-clear promotion holds left behind by a dead promotion writer: a
    # stale hold fences every wake indefinitely, so the periodic doctor run
    # removes it when the writer is gone and the dispatch lock is free.
    if release_promotion.clear_stale_hold(home):
        from . import wake
        doctor_report.state = "RED"
        doctor_report.problems.append("stale promotion hold removed; wakes resume")
        wake.resume_owed(home, declared_roles(home), now=now)
    for duty in duties.load(source_repo):
        if duty["resolver"] not in roles:
            doctor_report.state = "RED"
            doctor_report.problems.append(f"duty {duty['name']}: resolver role {duty['resolver']!r} has no charter")
    top = subprocess.run(["git", "-C", str(home.parent), "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True)
    if top.returncode == 0 and Path(top.stdout.strip()).resolve() == home.parent:
        tracked = subprocess.run(["git", "-C", str(home.parent), "ls-files", "--", home.name],
                                 capture_output=True, text=True)
        if tracked.returncode or tracked.stdout.strip():
            doctor_report.state = "RED"
            doctor_report.problems.append("HOLD local-plant-in-git: remove staged or tracked site files from the index")
        else:
            print("PASS local plant out of Git")
    _phase("plant and release checks done, verifying tape")
    if (home / "chat.log").exists():                   # the tape is the record; unreadable means not GREEN
        from .feed import Feed, FeedError
        from .state_files import read_json, write_json
        # Every run scans the whole tape for the tape-level checks, streaming each
        # entry instead of materializing the list (~2-3 s, bounded memory: the
        # 313,481-entry tape's list crossed the unit's 1 GiB memory-high threshold
        # on 2026-12-14 and the run was throttled until its 300 s timeout). Record
        # payload verification covers one FEED_VERIFY_SLICE window per run, starting
        # at the stamped cursor and wrapping at the tape end, so a cold store (a full
        # pass measured ~230 s, longer than the unit's start timeout) never kills
        # doctor. The stamp keeps the cursor, the time the last full cycle
        # completed, and the run count and tape length of the cycle in progress (the
        # stall budget).
        stamp_path = home / "doctor-feed-verified.json"
        cursor, cycle_done, cycle_runs, cycle_entries = 1, 0.0, 0, 0
        try:
            stamp = read_json(stamp_path)
            if isinstance(stamp, dict):
                cursor = max(1, int(stamp.get("cursor", 1)))
                cycle_done = float(stamp.get("verified_at", 0.0))
                cycle_runs = max(0, int(stamp.get("cycle_runs", 0)))
                cycle_entries = max(0, int(stamp.get("cycle_entries", 0)))
        except (TypeError, ValueError):
            cursor, cycle_done, cycle_runs, cycle_entries = 1, 0.0, 0, 0
        try:
            feed = Feed(home)
            length = feed.scan()                         # whole tape: the tape-level checks, and its length
            window = feed.entries(start=cursor, limit=FEED_VERIFY_SLICE)
            if len(window) < FEED_VERIFY_SLICE:           # reached the tape end: the cycle is complete
                # The length now is the run budget for the next cycle, frozen there so
                # growth during that cycle cannot inflate the expected count.
                cursor, cycle_done, cycle_runs, cycle_entries = 1, now, 0, length
            else:
                cursor = window[-1].sequence + 1
                cycle_runs += 1
                if not cycle_entries:                     # first run of a cycle from an empty stamp
                    cycle_entries = length
            expected_runs = max(1, -(-cycle_entries // FEED_VERIFY_SLICE))
            if cycle_runs > expected_runs * FEED_VERIFY_STALL_FACTOR:
                when = (f"last completed cycle {now - cycle_done:.0f}s ago" if cycle_done
                        else "no cycle has completed yet")
                doctor_report.state = "RED"
                doctor_report.problems.append(
                    f"chat.log: feed-verify-stalled: {cycle_runs} runs without covering the "
                    f"{cycle_entries}-entry tape this cycle began with (expected <={expected_runs}); "
                    f"{when}; the tape is outgrowing verification")
            write_json(stamp_path, {"cursor": cursor, "verified_at": cycle_done,
                                    "cycle_runs": cycle_runs, "cycle_entries": cycle_entries})
        except FeedError as exc:
            doctor_report.state = "RED"
            doctor_report.problems.append(f"chat.log: feed-corrupt: {exc}")
    if ("doctor" in signal_store.registry(home) and not getattr(args, "no_observe", False)
            and not os.environ.get("MISHE_WAKE_KEY")):
        # The meta-signal: a doctor that stops running ages out to UNKNOWN on schedule.
        # A RED carries its cause: the flap clears in minutes, so a subscriber woken by the edge
        # must be able to read why from the signal alone (the dossier, the pane and `signal show`
        # all print this reason) instead of re-deriving a transient that is already gone.
        # Only the scheduled monitor is the liveness probe, so only it publishes. ``--no-observe``
        # suppresses the write for a diagnostic run outside a wake, and ``MISHE_WAKE_KEY`` does so
        # inside one: a wake's own `doctor` (a reproduction, a post-cleanup recheck) is never
        # liveness, and publishing from it is what flapped the signal and woke health a second time
        # (2026-11-15 22:06Z RED -> 22:08Z GREEN, both published by the health wake's own probes).
        signal_store.observe(home, "doctor", "GREEN" if doctor_report.state == "GREEN" else "RED",
                             now=now, source="doctor", reason=doctor_reason(doctor_report))
        armmod_arm(home)
    print(doctor_report.state)
    for problem in doctor_report.problems:
        print(f"  {problem}")
    return {"GREEN": 0, "RED": 1}.get(doctor_report.state, 3)


DOCTOR_REASON_LIMIT = 400


def doctor_reason(report) -> str:
    """The cause behind a doctor reading, bounded; "" when GREEN.

    A doctor RED is usually transient — the condition is gone by the time the woken subscriber
    looks — so the reading itself must carry the cause. Without it every flap arrives as a bare
    ``doctor: OK 'RED'`` with nothing to act on.
    """
    if report.state == "GREEN" or not report.problems:
        return ""
    text = "; ".join(report.problems)
    if len(text) <= DOCTOR_REASON_LIMIT:
        return text
    return text[:DOCTOR_REASON_LIMIT] + "…"


def armmod_arm(home: Path) -> None:
    from . import arm as armmod
    armmod.arm(home, scheduler=scheduler(home))


def command_tail(argv: list) -> tuple[list, list]:
    """Split off everything after ``--`` (a command to run), untouched by argparse."""
    if "--" in argv:
        cut = argv.index("--")
        return argv[:cut], argv[cut + 1:]
    return argv, []


def cmd_runtime(args) -> int:
    from .core.supervisor import SupervisorError
    try:
        return run(args)
    except (OSError, ValueError, SupervisorError) as exc:
        print(f"mishe: {exc}", file=sys.stderr)
        return 2

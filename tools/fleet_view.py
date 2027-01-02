#!/usr/bin/env python3
"""Fleet window: the sibling plants on this host, plant-wide, at a glance.

Read-only terminal view over the plants registered in the unit directory's
plant registry (``mishe-plants.json``; see ``plant_lock.registry``) plus this
plant's own ``fleet.json`` mirror list. For each sibling it shows the shared
budget it runs on (the copy ``fleet_budget`` mirrors here every cycle, with
its ``fleet`` provenance block) and its ``budget-free`` signal. A sibling
whose copy is stale, missing or malformed reads UNKNOWN with the reason —
never as calm. Plain words first, numbers second.

This plant (``mishe``) is shown first, from its own ``engine/budget.json``.
Siblings are every other plant in the registry whose site exists; ``fleet.json``
membership only decides which of them receive the mirrored budget, and a plant
outside that list is shown as NOT MIRRORED so the gap is visible, not hidden.

Home resolution mirrors the other outer views: ``MISHE_TAUFTAUF_HOME`` /
``MISHE_SEED_HOME`` env, else ``.mishe-tauftauf`` relative to the cwd (the
window command runs from the checkout). The unit directory is ``~/.config/systemd/user``. At most 41 rows by 170 columns, like the other windows.

On a tty it redraws in place every 60 s and re-execs onto the pinned release
copy when the pin moves (see maybe_reexec); --once and non-tty print once
and exit.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from mishe_tauftauf import fleet_budget, plant_view_boundary, signal_store  # noqa: E402
from mishe_tauftauf.state_files import read_json as _boundary_read_json  # noqa: E402

MAX_ROWS, MAX_COLS = 41, 170
REDRAW_EVERY_S = 60  # matches the old window-command sleep; the loop redraws in place
STALE_S = 900.0  # mirrors budget_producer.MAX_AGE_S / fleet_budget freshness


def read_json(path: Path):
    try:
        doc = _boundary_read_json(path)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def fmt_age(now: float, ts) -> str:
    if not isinstance(ts, (int, float)):
        return "UNKNOWN"
    s = now - ts
    if s < 0:
        return "UNKNOWN (in the future)"
    if s < 5400:
        return f"{int(s // 60)} min ago"
    return f"{s / 3600:.1f} h ago"


def line(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)[:MAX_COLS]


TOP_NO_YIELD_ROLES = 4   # roles named per plant before the line folds the rest into a count

def wake_usage_row(wake, now: float) -> str:
    """One line: tokens per plant from the wake streams over their short window.

    ``fleet_budget.wake_usage`` reads each plant's ``wakes/*.prompt.out.jsonl``
    usage records, the only per-wake usage left since the omp engine runs
    ``--no-session`` and stats.db stopped advancing.  Absent is "" (older
    plant-usage files and pinned siblings do not carry it); a stale or
    malformed record is UNKNOWN with the reason, and a plant that could not be
    read is named rather than shown as zero.  A plant with wakes that ran and
    never settled gets a second line naming the roles, most lost first.
    """
    if not isinstance(wake, dict):
        return ""
    observed = wake.get("observed_at")
    if not isinstance(observed, (int, float)) or not 0 <= now - observed <= STALE_S:
        return "  wake usage: UNKNOWN (wake-stream scan stale or unobserved)"
    by_plant = wake.get("by_plant")
    if not isinstance(by_plant, dict):
        return "  wake usage: UNKNOWN (no per-plant wake totals)"
    hours = wake.get("window_h")
    span = f"{hours:g}h" if isinstance(hours, (int, float)) else "window"
    burned, unread, quiet, idle = [], [], [], []
    for plant in sorted(by_plant):
        row = by_plant[plant]
        if not isinstance(row, dict):
            continue
        tokens = row.get("tokens")
        undecodable = row.get("undecodable")
        if row.get("error"):
            unread.append(f"{plant} UNKNOWN ({str(row['error'])[:60]})")
        elif isinstance(tokens, (int, float)) and not isinstance(tokens, bool) and tokens:
            cost = row.get("cost")
            paid = (f" (${cost:.2f})" if isinstance(cost, (int, float))
                    and not isinstance(cost, bool) and cost > 0 else "")
            burned.append((tokens, f"{plant} {tokens:,.0f} tok{paid}"))
        elif undecodable:
            # Turns in the window carried a usage block that could not be decoded: the
            # plant is not idle, its spend is unknown, so it is never shown as 0.
            unread.append(f"{plant} UNKNOWN ({undecodable} undecodable turn(s))")
        elif isinstance(tokens, (int, float)) and not isinstance(tokens, bool):
            # Readable and zero: the plant was scanned and spent nothing. Hidden, it read
            # as missing; named, the reader can tell a quiet plant from an unread one.
            # A plant with wake streams in the window (wakes > 0) was not idle: it woke
            # and either waited without a model call or was refused (429, zero usage).
            # Calling that idle hides a spent account, so name the wake count instead.
            wakes = row.get("wakes")
            n = wakes if isinstance(wakes, int) and not isinstance(wakes, bool) else 0
            if n > 0:
                quiet.append(f"{plant} 0 tok ({n} wake{'s' if n != 1 else ''})")
            else:
                idle.append(f"{plant} 0 tok")
    burned.sort(reverse=True)
    bits = [text for _, text in burned]
    if unread:
        bits.extend(unread)
    if quiet:
        bits.append("no tokens: " + ", ".join(quiet))
    if idle:
        bits.append("idle: " + ", ".join(idle))
    lost = []
    for plant in sorted(by_plant):
        tally = (by_plant[plant] or {}).get("no_yield_by_role") if isinstance(by_plant[plant], dict) else None
        if not isinstance(tally, dict) or not tally:
            continue
        roles = sorted(((n, role) for role, n in tally.items()
                        if isinstance(n, int) and not isinstance(n, bool)), reverse=True)
        top = ", ".join(f"{role} {n}" for n, role in roles[:TOP_NO_YIELD_ROLES])
        rest = len(roles) - TOP_NO_YIELD_ROLES
        lost.append(f"{plant} {sum(n for n, _ in roles)} ({top}{f', +{rest} role(s)' if rest > 0 else ''})")
    rows = []
    if bits:
        rows.append(f"  wake usage {span}: " + "; ".join(bits))
    else:
        rows.append(f"  wake usage {span}: no plant burned in the window")
    if lost:
        rows.append("  wakes with no yield, 24h by role: " + "; ".join(lost))
    return "\n".join(rows)


def wake_usage_rows(usage: dict, now: float) -> list[str]:
    """Both wake-usage windows (1 h and 24 h) as separate view rows, deduplicated.

    The 24 h row is where the provider-reported dollars show up: a plant can spend nothing
    inside the last hour yet have burned paid quota across the day.  ``no_yield_by_role`` is
    always a 24 h count and appears under both windows, so it is kept once.
    """
    rows: list[str] = []
    no_yield: list[str] = []
    seen: set = set()
    for key in ("wake_usage", "wake_usage_24h"):
        block = wake_usage_row(usage.get(key), now)
        for text in block.splitlines():
            if text in seen:
                continue
            seen.add(text)
            (no_yield if text.startswith("  wakes with no yield, 24h by role:") else rows).append(text)
    return rows + no_yield


def usage_rows(home: Path, name: str, now: float) -> list[str]:
    """One fleet-wide line: token use per plant over the usage window.

    ``fleet_budget`` writes the per-plant totals locally to
    ``engine/plant-usage.json`` (and into each sibling's mirrored
    ``budget.json``) every cycle, naming the plant that burned a shared
    window.  A missing, errored or stale file reads UNKNOWN with the reason,
    never as a calm zero; a zero with a recent ``last_seen_at`` is shown as
    such, because spend under an unmapped folder is a mapping question.
    A failed last-seen scan (``last_seen_error``) is shown too: without it a
    zero reads as idle when the age evidence simply never arrived.
    """
    usage = read_json(home / "engine" / "plant-usage.json")
    if usage is None:
        return ["  usage: UNKNOWN (engine/plant-usage.json missing or unreadable)"]
    if usage.get("error"):
        rows = [f"  usage: UNKNOWN ({str(usage['error'])[:100]})"]
        return rows + wake_usage_rows(usage, now)
    observed = usage.get("observed_at")
    if not isinstance(observed, (int, float)) or not 0 <= now - observed <= STALE_S:
        return ["  usage: UNKNOWN (per-plant usage stale or unobserved)"]
    by_plant = usage.get("by_plant")
    if not isinstance(by_plant, dict):
        return ["  usage: UNKNOWN (no per-plant totals in engine/plant-usage.json)"]
    window = usage.get("window") if isinstance(usage.get("window"), str) else "24h"

    def _fmt(row) -> str | None:
        if not isinstance(row, dict):
            return None
        tokens, requests = row.get("tokens"), row.get("requests")
        if not isinstance(tokens, (int, float)) or isinstance(tokens, bool):
            return None
        if not isinstance(requests, (int, float)) or isinstance(requests, bool):
            return None
        return f"{tokens:,.0f} tok / {requests:,.0f} req"

    def _seen(row) -> str:
        """`last run <age>` for a zero row with a fresh stamp, else ""."""
        if not isinstance(row, dict) or row.get("tokens") != 0:
            return ""
        stamp = row.get("last_seen_at")
        return f"; last run {fmt_age(now, stamp / 1000)}" if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) else ""

    own = _fmt(by_plant.get(name))
    if own is None:
        return [f"  usage {window}: UNKNOWN (no row for {name})"]
    writer_stale = usage.get("stats_writer_stale")
    writer_age = usage.get("stats_writer_age_s")
    if writer_stale is True and isinstance(writer_age, (int, float)):
        # The per-plant zeros and their last-run ages are the dead database's own stale
        # rows.  Appended after six plants' zero rows the warning sat past MAX_COLS and
        # line() cut it off, leaving a calm row of zeros (live view, 2026-12-19).  Put the
        # cause first and drop the dead zero rows; real nonzero totals still show after it.
        burning = []
        for plant in sorted(by_plant):
            row = by_plant[plant]
            text = _fmt(row)
            if text and isinstance(row.get("tokens"), (int, float)) and not isinstance(row.get("tokens"), bool) and row["tokens"]:
                burning.append((row["tokens"], f"{plant} {text}"))
        burning.sort(key=lambda item: item[0], reverse=True)
        bits = [f"stats writer STALE ({fmt_age(now, now - writer_age)}): "
                "token use UNKNOWN, zero rows are not idle plants"]
        bits.extend(text for _, text in burning)
        rows = [f"  usage {window}: " + "; ".join(bits)]
        rows.extend(wake_usage_rows(usage, now))
        return rows
    bits = [f"{name} {own}{_seen(by_plant[name])}"]
    others = []
    for plant in sorted(by_plant):
        if plant == name or plant == "unassigned":
            continue
        row = by_plant[plant]
        text = _fmt(row)
        if not text:
            continue
        seen = _seen(row)
        if row.get("tokens") or seen:
            others.append((row["tokens"], f"{plant} {text}{seen}"))
    others.sort(key=lambda item: item[0], reverse=True)
    bits.extend(text for _, text in others)
    writer_stale = usage.get("stats_writer_stale")
    writer_age = usage.get("stats_writer_age_s")
    if writer_stale is True and isinstance(writer_age, (int, float)):
        bits.append(f"stats writer STALE ({fmt_age(now, now - writer_age)}): "
                    "token use UNKNOWN, the zeros above are not idle plants")
    writer_error = usage.get("stats_writer_error")
    if isinstance(writer_error, str) and writer_error:
        bits.append(f"stats writer UNKNOWN ({writer_error[:80]})")
    seen_error = usage.get("last_seen_error")
    if isinstance(seen_error, str) and seen_error:
        bits.append(f"last_seen UNKNOWN ({seen_error[:80]})")
    unassigned = by_plant.get("unassigned")
    if isinstance(unassigned, dict) and unassigned:
        bits.append("unassigned " + ", ".join(sorted(unassigned)))

    rows = [f"  usage {window}: " + "; ".join(bits)]
    rows.extend(wake_usage_rows(usage, now))
    return rows


FAILED_UNIT_S = 3600.0


def _unit_prefixes(plants: dict) -> dict:
    """{"<prefix>-": plant} for every plant, so a failed user unit is charged to its plant.

    A unit is named ``<prefix>-<unit>`` (``tgft-producer-budget.service``) or, for the
    plant's own self-revival/keeper/UI units, ``plant-<prefix>-<unit>``
    (``plant-bssh-revive.service``). Two plants whose prefixes nest (``mishe`` and
    ``mishe-tauftauf``) are separated by the ``-`` that follows the prefix, and the
    longest prefix wins, exactly like stats folder labels. Without the ``plant-`` form a
    failed revive unit read ``unassigned to any plant`` (2026-12-23 bssh revive).
    """
    return {f"{name}-": name for name in plants} | {f"plant-{name}-": name for name in plants}


def failed_units(plants: dict) -> tuple[dict, str | None]:
    """({plant: [failed unit names]}, error) from one ``systemctl --user`` read.

    A failed unit is live evidence a plant is broken, and the fleet view showed none of it:
    on 2026-12-13 tgft had 12 failed producer/wake units while its budget block read FRESH.
    The read is one call for the whole host; a systemctl failure is the error, never a calm
    zero, and a failed unit naming no registered plant stays visible under ``unassigned``.
    Names are kept, not only counts: a count cannot tell 13 failures from one missing
    producer tree (tgft, 2026-12-14) from 13 distinct faults, and the reader then re-runs
    systemctl to learn it. The fleet-budget signal names them the same way.
    """
    try:
        result = subprocess.run(["systemctl", "--user", "list-units", "--state=failed", "--all", "--plain", "--no-legend"],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, f"{type(exc).__name__}: {exc}"
    if result.returncode != 0:
        return {}, f"systemctl exit {result.returncode}: {plant_view_boundary.first_line(result.stderr or '')}"
    prefixes = _unit_prefixes(plants)
    names: dict[str, list[str]] = {name: [] for name in plants}
    unassigned = []
    for unit in plant_view_boundary.failed_unit_names(result.stdout):
        hits = [p for p in prefixes if unit[:len(p)] == p]
        if hits:
            names[prefixes[max(hits, key=len)]].append(unit)
        else:
            unassigned.append(unit)
    if unassigned:
        names["unassigned"] = unassigned
    return names, None


FAILED_NAMES_SHOWN = 3


def failed_row(units: list) -> str:
    """One plant-block row: count first, then the first few unit names and how many more.

    Count first because it is the finding: ``12 failed units`` with ``tgft-doctor, …``
    beside it says at once whether this is one tree or twelve faults.
    """
    names = sorted(str(u) for u in units)
    shown = ", ".join(names[:FAILED_NAMES_SHOWN])
    rest = len(names) - FAILED_NAMES_SHOWN
    tail = f" (+{rest} more)" if rest > 0 else ""
    return f"  failed units: {len(names)}: {shown}{tail}" if names else "  failed units: 0 (none)"


def wake_rate(home: Path, now: float) -> tuple[dict, str | None]:
    """({yields, starts: {1h, 6h, 24h: count}, newest_at}, error) from wake file names.

    Every wake writes ``wakes/wake-<role>-<ns>.(prompt.md|work-start.json|yield.json|...)``;
    the nanosecond stamp in the name is the wake's start, so no file is opened and no clock
    is trusted beyond the directory listing (0.03 s for 43772 entries here). A yield is a
    wake that reached its hand-back; a start is a wake that was admitted. A plant with no
    recent yield is stalled even when its units are not failed, and a plant that starts
    many wakes and yields few is losing them: 2026-12-24 bssh read "wakes: 39 in 24h (0 in
    1h)" while 56 wakes started and failed in the hour, because only yields were counted
    and the label said wakes. Both are counted by wake key, so a wake with two start
    records (.prompt.md and .work-start.json) counts once, never twice. A missing directory
    is UNKNOWN, never zero.
    """
    directory = Path(home) / "wakes"
    keys = {"start": {}, "yield": {}}  # kind -> {wake key: stamp}; the key dedupes records
    newest = None
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                record = plant_view_boundary.wake_record(entry.name)
                if record is None:
                    continue
                kind, key = record
                if kind not in keys or not key.isdigit():
                    continue
                stamp = int(key) / 1e9
                if stamp > now + 3600 or stamp < 0:
                    continue
                keys[kind][key] = stamp
                if kind == "yield" and (newest is None or stamp > newest):
                    newest = stamp
    except OSError as exc:
        return {}, f"{type(exc).__name__}: {exc}"[:120]
    counts = {}
    for kind, stamps in keys.items():
        windows = {1: 0, 6: 0, 24: 0}
        for stamp in stamps.values():
            age = now - stamp
            for hours in windows:
                if age <= hours * 3600:
                    windows[hours] += 1
        counts[kind] = windows
    return {"yields": counts["yield"], "starts": counts["start"], "newest_at": newest}, None


def _urgent(block: list) -> bool:
    """True when a plant block carries a RED finding: failed units, or no yield in 24 h."""
    text = "\n".join(block)
    return ("failed units: UNKNOWN" in text or "failed units: 0 (none)" not in text
            or "none yielded in 24h" in text)


def _newest_yield(home: Path) -> tuple[float | None, str | None]:
    """Newest yield stamp (s) in the whole wake history, or (None, error).

    Read only when the 24 h window is empty, so an idle plant's age is still named without
    two scans in the common case.
    """
    newest = None
    try:
        with os.scandir(Path(home) / "wakes") as entries:
            for entry in entries:
                stamp = plant_view_boundary.yield_stamp(entry.name)
                if stamp is not None and (newest is None or stamp > newest):
                    newest = stamp
    except OSError as exc:
        return None, f"{type(exc).__name__}: {exc}"[:120]
    return newest, None


def pin_rows(home: Path) -> str:
    """One line: the release this plant runs, from the pointer-backed record.

    ``runtime/current`` is the pin; ``health/runtime-release.json`` is its mirror written
    on every pointer move. Disagreement between them is shown, not resolved here (the
    pointer is the authority), so a stale record is visible instead of silent. A symlink
    whose target is gone is DANGLING: ``realpath`` still names a sha, but nothing runs.
    """
    record = read_json(Path(home) / "health" / "runtime-release.json") or {}
    sha = record.get("sha") if isinstance(record.get("sha"), str) else ""
    link = Path(home) / "runtime" / "current"
    pointed = Path(os.path.realpath(link)).name if os.path.islink(link) else ""
    if not sha and not pointed:
        return "  pin: UNKNOWN (runtime/current and runtime-release.json unreadable)"
    if os.path.islink(link) and not link.exists():
        return f"  pin: {pointed[:9]} (target missing: DANGLING)"
    if sha and pointed and sha != pointed:
        return f"  pin: {pointed[:9]} (record says {sha[:9]}: STALE record)"
    return f"  pin: {(pointed or sha)[:9]}"


def plant_rows(home: Path, now: float, *, accounts_detail=True) -> list[str]:
    """Rows for one plant site: budget copy state, budget-free signal, home path."""
    budget = read_json(home / "engine" / "budget.json")
    rows: list[str] = []
    if budget is None:
        rows.append("  budget: UNKNOWN (engine/budget.json missing or unreadable)")
    else:
        produced = budget.get("produced_at")
        fleet = budget.get("fleet") if isinstance(budget.get("fleet"), dict) else {}
        src = fleet.get("from") or "this plant"
        copied = fleet.get("copied_at")
        fresh = isinstance(produced, (int, float)) and 0 <= now - produced <= STALE_S
        state = "FRESH" if fresh else "STALE"
        if not isinstance(produced, (int, float)) or not 0 < produced <= now:
            state = "UNKNOWN"
        origin = f"copied {fmt_age(now, copied)} from {src}" if fleet else "local"
        rows.append(f"  budget: {state} (produced {fmt_age(now, produced)}, {origin})")
        accounts = budget.get("accounts") if accounts_detail else {}
        if not isinstance(accounts, dict):
            rows.append("    accounts UNKNOWN")
            accounts = {}
        for alias in sorted(a for a in accounts if isinstance(accounts[a], dict)):
            acct = accounts[alias]
            wins = acct["windows"] if isinstance(acct.get("windows"), dict) else {}
            bits = []
            for wname in sorted(wins):
                w = wins[wname]
                if isinstance(w, dict) and isinstance(w.get("used"), (int, float)):
                    bits.append(f"{wname} used {w['used']:.0%}")
            # A bare UNREADABLE repeats a question a human must re-ask each wake ("is quota masked?").
            # The producer now carries the source reason (blocked-until, no report); show it, truncated.
            reason = acct.get("reason")
            suffix = f" — {str(reason)[:90]}" if isinstance(reason, str) and reason else ""
            rows.append(f"    {alias}: {acct.get('state') or 'UNKNOWN'}" + (f" ({', '.join(bits)})" if bits else "") + suffix)
    try:
        sig = signal_store.read(home, "budget-free", now=now)
        val = sig.value if sig.state == signal_store.OK and sig.value else "UNKNOWN"
        rows.append(f"  budget-free signal: {val} ({str(sig.reason or '')[:100]})")
    except (OSError, ValueError, KeyError, TypeError):
        rows.append("  budget-free signal: UNKNOWN (registration or reading unavailable)")
    return rows


def report(argv=None) -> int:
    """Print one frame. The loop and the print-once paths share this so a
    probe copy proves exactly what the loop runs."""
    from mishe_tauftauf import plant_lock

    args = plant_view_boundary.fleet_arguments(argv)
    home = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf")
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    now = time.time()

    out: list[str] = []
    out.append("FLEET — sibling plants on this host and the shared budget they run on")
    out.append("  Shared accounts appear under the first plant. Use --details for sibling accounts." if not args.details else "")

    fleet_cfg = read_json(Path(".") / "fleet.json") or read_json(home.parent / "fleet.json") or {}
    mirrored = set(fleet_cfg.get("plants") or [])

    registry = {}
    try:
        registry = plant_lock.registry(unit_dir)
    except Exception as exc:  # unreadable registry is UNKNOWN, never an empty fleet shown as calm
        out.append(f"plant registry: UNKNOWN ({exc})")
        registry = None
    if registry == {}:
        out.append("plant registry: UNKNOWN (no plants bound in the unit directory)")

    own_prefix = plant_lock.site_prefix(home) or "mishe"
    plants = [(own_prefix, home, True)]
    if registry:
        for name in sorted(registry):
            if name == own_prefix:
                continue
            bound = registry.get(name) or {}
            h = bound.get("home") if isinstance(bound, dict) else None
            if h:
                plants.append((name, Path(h), name in mirrored))
    # One failed-units read for the host, shared by every block below.
    failed, failed_error = failed_units(registry or {})
    # One parked-paths read, taken lazily only when a plant is silent: parked plants are a
    # decision, not a stall, and the fleet finding says so (fleet_budget.parked_paths); the
    # view must name the same fact instead of repeating a systemctl read per silent plant.
    parked_cache: dict = {}

    def parked(name):
        if "value" not in parked_cache:
            parked_cache["value"] = fleet_budget.parked_paths(
                {n: str(h) for n, h, _ in plants})[0]
        return name in parked_cache["value"]

    blocks = []
    for name, h, is_mirrored in plants:
        tag = "" if is_mirrored else "  NOT in fleet.json mirror list"
        exists = h.is_dir()
        header = f"{name}  ({h}){tag}" if exists else f"{name}  ({h})  UNKNOWN (site missing)"
        rows = plant_rows(h, now, accounts_detail=name == own_prefix or args.details) if exists else []
        if exists:
            rows.append(pin_rows(h))
            counts, counts_error = wake_rate(h, now)
            if counts_error:
                rows.append(f"  wakes: UNKNOWN ({counts_error})")
            else:
                started, yielded = counts["starts"], counts["yields"]
                if yielded[24] == 0:
                    # No yield in the window: show the age of the last one ever, so a stale plant is
                    # told apart from a brand-new one instead of both reading "never".
                    seen, seen_error = _newest_yield(h)
                    age = fmt_age(now, seen) if seen is not None else ("UNKNOWN" if seen_error else "never")
                    parked_suffix = " (parked: wake paths disabled)" if parked(name) else ""
                    rows.append(f"  wakes: {started[24]} started ({started[6]} in 6h, {started[1]} in 1h), "
                                f"none yielded in 24h; last yield {age}{parked_suffix}")
                else:
                    rows.append(f"  wakes: {started[24]} started ({started[6]} in 6h, {started[1]} in 1h), "
                                f"{yielded[24]} yielded ({yielded[6]} in 6h, {yielded[1]} in 1h); "
                                f"last yield {fmt_age(now, counts['newest_at'])}")
            if failed_error:
                rows.append(f"  failed units: UNKNOWN ({failed_error})")
            else:
                rows.append(failed_row(failed.get(name, [])))
        blocks.append((name, [header] + rows + (usage_rows(home, own_prefix, now) if name == own_prefix and exists else []) + [""]))

    # Never show a plant cut mid-block: a block fits whole or is named as omitted, in
    # document order.  A RED finding (failed units, no yield in 24 h) outranks a calm plant
    # for the remaining rows: on 2026-12-13 tgft's 12 failed units were the very block cut
    # for length while four healthy plants were shown.
    # The reservation below counts only the urgent blocks still ahead, never the
    # block being decided (it is already on the left of the sum), and reserves no
    # per-block separator: each block carries its own trailing blank row. The
    # unassigned footer row and the omitted-names row each reserve one row, so
    # what is kept always fits under MAX_ROWS with the footers printed.
    footer_rows = (1 if failed.get("unassigned") else 0) + 1
    order = sorted(range(len(blocks)), key=lambda i: (not _urgent(blocks[i][1]), i))
    kept, skipped = {}, []
    used = len(out)
    for idx in order:
        ahead = [j for j in order if j != idx and j not in kept and j not in skipped
                 and _urgent(blocks[j][1])]
        reserve = sum(len(blocks[j][1]) for j in ahead)
        if used + len(blocks[idx][1]) + reserve + footer_rows > MAX_ROWS:
            skipped.append(idx)
            continue
        kept[idx] = blocks[idx][1]
        used += len(blocks[idx][1])
    for idx, block in enumerate(blocks):
        if idx in kept:
            out.extend(kept[idx])
    if failed.get("unassigned"):
        units = sorted(str(u) for u in failed["unassigned"])
        shown = ", ".join(units[:6]) + (f" (+{len(units) - 6} more)" if len(units) > 6 else "")
        out.append(line(f"  failed units unassigned to any plant: {len(units)}: {shown}"))
    if skipped:
        names = ", ".join(blocks[i][0] for i in sorted(skipped))
        out.append(line(f"... {len(skipped)} more plant(s) omitted to fit this window: {names}"))

    for row in [line(r) for r in out[:MAX_ROWS]]:
        print(row)
    return 0


def _loaded_release_root(home: Path) -> Path | None:
    """The site release this process was loaded from, or None for a checkout run."""
    try:
        releases = (home / "releases").resolve()
        rel = Path(__file__).resolve().relative_to(releases)
    except (OSError, RuntimeError, ValueError):
        return None
    parts = rel.parts
    if len(parts) >= 3 and parts[1] == "tools":
        return releases / parts[0]
    return None


def _pin_release_dir(home: Path) -> Path | None:
    """The release `runtime/current` names under the site, or None when unreadable."""
    try:
        pin = (home / "runtime" / "current").resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return pin if pin.is_dir() else None


def _reload_target(home: Path) -> Path:
    """The copy this pane must stay current with: the pin copy for a
    release-loaded pane, its own file for a checkout run (a manual run is
    never silently moved onto the pin)."""
    if _loaded_release_root(home) is not None:
        pin = _pin_release_dir(home)
        if pin is not None:
            return pin / "tools" / "fleet_view.py"
    return Path(__file__).resolve()


def _own_stamp(home: Path) -> tuple | None:
    """Identity of the watched file; the path is part of it so a pin move onto
    a byte-identical copy still reads as a change."""
    target = _reload_target(home)
    try:
        return (str(target), target.stat().st_mtime_ns)
    except OSError:
        return None


def maybe_reexec(home: Path, stamp: tuple | None) -> tuple | None:
    """Re-run the current copy in place when the pin moved, after the new copy
    proves it starts; otherwise keep drawing and retry on the next redraw.

    Same rule as tools/delivery_view.py: a stale pane must heal itself instead
    of waiting for a mind to respawn it. The old shell-loop window command
    re-ran the same relative path from the pane's old cwd, so a fleet pane
    could sit on a superseded release until hand-respawned."""
    target = _reload_target(home)
    now = _own_stamp(home)
    if now is None or stamp is None or now == stamp:
        return stamp
    try:
        compile(target.read_text(), str(target), "exec")
    except (OSError, SyntaxError, ValueError):
        return stamp
    try:
        probe = subprocess.run(
            [sys.executable, str(target)],
            capture_output=True, text=True, timeout=60, cwd=str(target.parent.parent),
            env={**os.environ, "MISHE_TAUFTAUF_HOME": str(home)})
    except (OSError, subprocess.SubprocessError):
        return stamp
    if probe.returncode != 0 or not (probe.stdout.strip() or probe.stderr.strip()):
        return stamp
    sys.stdout.flush()
    try:
        os.chdir(target.parent.parent)
    except OSError:
        return stamp
    os.execv(sys.executable, [sys.executable, str(target), *sys.argv[1:]])
    return stamp  # unreachable; execv replaces this process


def main(argv=None) -> int:
    args = plant_view_boundary.fleet_arguments(argv)
    home = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf")
    if args.once or not sys.stdout.isatty():
        return report(argv)
    stamp = _own_stamp(home)
    while True:
        stamp = maybe_reexec(home, stamp)
        sys.stdout.write("\x1b[2J\x1b[H")
        sys.stdout.flush()
        report(argv)
        time.sleep(REDRAW_EVERY_S)


if __name__ == "__main__":
    raise SystemExit(main())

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
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from mishe_tauftauf import plant_view_boundary, signal_store  # noqa: E402
from mishe_tauftauf.state_files import read_json as _boundary_read_json  # noqa: E402

MAX_ROWS, MAX_COLS = 41, 170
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


def usage_rows(home: Path, name: str, now: float) -> list[str]:
    """One fleet-wide line: token use per plant over the usage window.

    ``fleet_budget`` writes the per-plant totals locally to
    ``engine/plant-usage.json`` (and into each sibling's mirrored
    ``budget.json``) every cycle, naming the plant that burned a shared
    window.  A missing, errored or stale file reads UNKNOWN with the reason,
    never as a calm zero; a zero with a recent ``last_seen_at`` is shown as
    such, because spend under an unmapped folder is a mapping question.
    """
    usage = read_json(home / "engine" / "plant-usage.json")
    if usage is None:
        return ["  usage: UNKNOWN (engine/plant-usage.json missing or unreadable)"]
    if usage.get("error"):
        return [f"  usage: UNKNOWN ({str(usage['error'])[:100]})"]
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

    own = _fmt(by_plant.get(name))
    if own is None:
        return [f"  usage {window}: UNKNOWN (no row for {name})"]
    bits = [f"{name} {own}"]
    own_row = by_plant[name] if isinstance(by_plant[name], dict) else {}
    last_seen = own_row.get("last_seen_at")
    if own_row.get("tokens") == 0 and isinstance(last_seen, (int, float)):
        bits.append(f"last run {fmt_age(now, last_seen / 1000)}")
    others = []
    for plant in sorted(by_plant):
        if plant == name or plant == "unassigned":
            continue
        row = by_plant[plant]
        text = _fmt(row)
        if text and isinstance(row, dict) and row.get("tokens"):
            others.append((row["tokens"], f"{plant} {text}"))
    others.sort(reverse=True)
    bits.extend(text for _, text in others)
    unassigned = by_plant.get("unassigned")
    if isinstance(unassigned, dict) and unassigned:
        bits.append("unassigned " + ", ".join(sorted(unassigned)))
    return [f"  usage {window}: " + "; ".join(bits)]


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


def main(argv=None) -> int:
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

    for idx, (name, h, is_mirrored) in enumerate(plants):
        tag = "" if is_mirrored else "  NOT in fleet.json mirror list"
        exists = h.is_dir()
        header = f"{name}  ({h}){tag}" if exists else f"{name}  ({h})  UNKNOWN (site missing)"
        block = [header] + (plant_rows(h, now, accounts_detail=idx == 0 or args.details) if exists else []) + (usage_rows(home, own_prefix, now) if idx == 0 and exists else []) + [""]
        # Never show a plant cut mid-block: the block fits whole, or it (and
        # every plant after it) is replaced by one line naming what is omitted.
        omitted = len(plants) - idx
        if len(out) + len(block) + int(omitted > 1) > MAX_ROWS:
            names = ", ".join(n for n, _, _ in plants[idx:])
            out.append(line(f"... {omitted} more plant(s) omitted to fit this window: {names}"))
            break
        out.extend(block)

    for row in [line(r) for r in out[:MAX_ROWS]]:
        print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

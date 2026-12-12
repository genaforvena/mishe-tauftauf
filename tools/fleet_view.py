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
window command runs from the checkout). The unit directory is
``$XDG_RUNTIME_DIR/systemd/user`` or ``~/.config/systemd/user``; override with
``--unit-dir``. At most 41 rows by 170 columns, like the other windows.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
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
    return text[:MAX_COLS]


def plant_rows(home: Path, now: float) -> list[str]:
    """Rows for one plant site: budget copy state, budget-free signal, home path."""
    budget = read_json(home / "engine" / "budget.json")
    sig = read_json(home / "signals" / "budget-free.json")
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
        rows.append(
            f"  budget: {state} (produced {fmt_age(now, produced)}; "
            f"copied {fmt_age(now, copied)} from {src})"
        )
        accounts = budget.get("accounts") or {}
        for alias in sorted(a for a in accounts if isinstance(accounts[a], dict)):
            acct = accounts[alias]
            wins = acct.get("windows") or {}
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
    if sig is None:
        rows.append("  budget-free signal: UNKNOWN (signals/budget-free.json missing or unreadable)")
    else:
        val = sig.get("value") or sig.get("state") or "UNKNOWN"
        rows.append(f"  budget-free signal: {val} ({str(sig.get('reason') or sig.get('cause') or '')[:80]})")
    return rows


def main(argv=None) -> int:
    from mishe_tauftauf import plant_lock

    home = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf")
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    now = time.time()


    out: list[str] = []
    out.append("FLEET — sibling plants on this host and the shared budget they run on")
    out.append("")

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
        block = [header] + (plant_rows(h, now) if exists else []) + [""]
        # Never show a plant cut mid-block: the block fits whole, or it (and
        # every plant after it) is replaced by one line naming what is omitted.
        omitted = len(plants) - idx
        if len(out) + len(block) > MAX_ROWS:
            names = ", ".join(n for n, _, _ in plants[idx:])
            out.append(line(f"... {omitted} more plant(s) omitted to fit this window: {names}"))
            break
        out.extend(block)

    for row in [line(r) for r in out[:MAX_ROWS]]:
        print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

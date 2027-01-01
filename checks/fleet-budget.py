#!/usr/bin/env python3
"""Producer: mirror the budget view into the sibling plants (src/mishe_tauftauf/fleet_budget.py).

Exit 0 mirrored to every listed sibling and no per-plant fleet finding, 2 a sibling could
not be written or a plant has failed units / no yield in 24 h / a stale pin record, 3 the
source (engine/budget.json) or the plant registry could not be read. The fleet findings are
the charter's step-2 fleet signal: they ride this producer's own exit code, so the
``fleet-budget`` signal goes RED on a stalled sibling instead of only the on-demand view
showing it. ``--no-findings`` mirrors only (the pre-step-2 behaviour, kept for tests).
"""
import argparse
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--home", required=True)
ap.add_argument("--repo", required=True)
ap.add_argument("--unit-dir", default=str(Path.home() / ".config" / "systemd" / "user"))
ap.add_argument("--no-findings", action="store_true", help="mirror only; skip per-plant findings")
args = ap.parse_args()
try:
    from mishe_tauftauf import fleet_budget
except ImportError:
    sys.path.insert(0, str(Path(args.repo) / "src"))
    from mishe_tauftauf import fleet_budget

try:
    result = fleet_budget.publish(args.repo, args.home, args.unit_dir)
except (OSError, ValueError) as exc:
    print(f"fleet-budget: {exc}")
    sys.exit(3)
code, text = fleet_budget.verdict(result)
if code == 0 and not args.no_findings:
    import inspect
    import time
    from mishe_tauftauf import plant_lock as _pl
    # This script may run from the working tree against an older pinned library
    # (pin lag), whose fleet_findings predates the mirror arguments.  That skew
    # is UNKNOWN (exit 3), never a traceback: the pinned producer stays
    # consistent, and the findings leg simply waits for the pin to catch up.
    _params = inspect.signature(fleet_budget.fleet_findings).parameters
    if not {"mirror_signals", "mirror_plants"} <= _params.keys():
        print("fleet-budget: UNKNOWN pinned fleet_findings lacks mirror_signals/mirror_plants; pin behind this script")
        sys.exit(3)
    _n = len(_pl.registry(Path(args.unit_dir)))
    _mirrors, _mirror_plants = [], []
    try:
        _cfg = fleet_budget.load_config(args.repo)
        _mirrors = list(_cfg.get("mirror_signals") or []) + list(_cfg.get("derived") or [])
        _mirror_plants = list(_cfg.get("plants") or [])
    except (OSError, ValueError):
        _mirrors, _mirror_plants = [], []
    # The per-plant usage line is soft: a pinned library without usage_text still gets the
    # findings verdict, just without the line (no pin-lag UNKNOWN for a detail).
    _usage = ""
    if hasattr(fleet_budget, "usage_text"):
        try:
            _usage = fleet_budget.usage_text(fleet_budget.wake_usage(time.time(), unit_dir=args.unit_dir))
        except (OSError, ValueError):
            _usage = "usage 1h: UNKNOWN (wake streams unreadable)"
    _kw = {"usage": _usage} if _usage and "usage" in inspect.signature(fleet_budget.fleet_verdict).parameters else {}
    fcode, ftext = fleet_budget.fleet_verdict(
        fleet_budget.fleet_findings(time.time(), unit_dir=args.unit_dir,
                                    mirror_signals=_mirrors, mirror_plants=_mirror_plants),
        plants_seen=_n, **_kw)
    if fcode != 0:
        code, text = fcode, ftext
print(text)
sys.exit(code)

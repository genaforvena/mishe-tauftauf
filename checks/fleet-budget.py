#!/usr/bin/env python3
"""Producer: mirror the budget view into the sibling plants (src/mishe_tauftauf/fleet_budget.py).

Exit 0 mirrored to every listed sibling, 2 a sibling could not be written, 3 the source
(engine/budget.json) or the plant registry could not be read.
"""
import argparse
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--home", required=True)
ap.add_argument("--repo", required=True)
ap.add_argument("--unit-dir", default=str(Path.home() / ".config" / "systemd" / "user"))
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
print(text)
sys.exit(code)

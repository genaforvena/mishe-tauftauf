#!/usr/bin/env python3
"""Make a second plant's own runtime release from a Mishe source tree.

    fork_release.py SOURCE_TREE RELEASE_DIR --prefix NAME --resolver ROLE

Copies bin/, src/ and checks/ into RELEASE_DIR (which must not exist) and renames the unit
namespace `mishe-*` to `NAME-*`, and the default resolver roles `health` and `genome` to ROLE.
Every expected literal must be present: if the source has moved on, this fails and says which
one, instead of leaving a half-renamed plant that writes into another plant's units.
"""
import argparse
import re
import shutil
import sys
from pathlib import Path


def edits(prefix: str, role: str) -> list:
    """(file under src/mishe_tauftauf, exact old text, new text)."""
    return [
        ("units.py", "# mishe-generated:", f"# {prefix}-generated:"),
        ("units.py", 'prefix: str = "mishe"', f'prefix: str = "{prefix}"'),
        ("units.py", 'lifeline_roles: tuple = ("genome", "health")', "lifeline_roles: tuple = ()"),
        ("units.py", 'subscribers=["health"]', f'subscribers=["{role}"]'),
        ("units.py", '"failed-mishe-producer-"', f'"failed-{prefix}-producer-"'),
        ("units.py", 'PLANT_UNIT_PREFIXES = ("mishe-wake", "mishe-producer-", "mishe-failed@", "mishe-doctor", "mishe-arm", "mishe-next-due")',
         f'PLANT_UNIT_PREFIXES = ("{prefix}-wake", "{prefix}-producer-", "{prefix}-failed@", "{prefix}-doctor", "{prefix}-arm", "{prefix}-next-due")'),
        ("wake.py", "mishe-wake@", f"{prefix}-wake@"),
        ("runtime_cli.py", '"mishe-wake@.service"', f'"{prefix}-wake@.service"'),
        ("discovery.py", '"mishe-wake@.service"', f'"{prefix}-wake@.service"'),
        ("early_floor.py", '("mishe-wake@", "mishe-producer-")', f'("{prefix}-wake@", "{prefix}-producer-")'),
        ("duties.py", 'prefix: str = "mishe"', f'prefix: str = "{prefix}"'),
        ("wake_memory.py", 'prefix: str = "mishe"', f'prefix: str = "{prefix}"'),
        ("release_promotion.py", 'DUAL_PROBE = "mishe-dual-probe.service"', f'DUAL_PROBE = "{prefix}-dual-probe.service"'),
        ("release_promotion.py", 'prefix="mishe"', f'prefix="{prefix}"'),
        ("revive_boundary.py", "default='mishe'", f"default='{prefix}'"),
        ("revive_boundary.py", "prefix: str = 'mishe'", f"prefix: str = '{prefix}'"),
        ("revive.py", "def producer_glob(prefix: str = 'mishe')", f"def producer_glob(prefix: str = '{prefix}')"),
        ("revive.py", "if prefix == 'mishe'", f"if prefix == '{prefix}'"),
        ("failure.py", 'DEFAULT_RESOLVER = "health"', f'DEFAULT_RESOLVER = "{role}"'),
        ("failure.py", 'FALLBACK_RESOLVER = "genome"', f'FALLBACK_RESOLVER = "{role}"'),
        ("failure.py", '"genome"', f'"{role}"'),
        ("delivery_requests.py", 'subscribers=["genome"]', f'subscribers=["{role}"]'),
        ("ci_watch.py", 'wall.message(home, "ci", "genome"', f'wall.message(home, "ci", "{role}"'),
    ]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path)
    parser.add_argument("release", type=Path)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--resolver", required=True)
    args = parser.parse_args(argv)
    if args.prefix == "mishe" or not re.fullmatch(r"[a-z][a-z0-9]{1,15}", args.prefix):
        parser.error("--prefix: 2-16 lowercase letters or digits, and not 'mishe'")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", args.resolver):
        parser.error("--resolver: a role name")
    if args.release.exists():
        parser.error(f"{args.release} already exists")
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    for part in ("bin", "src", "checks"):
        shutil.copytree(args.source / part, args.release / part, ignore=ignore)
    package = args.release / "src" / "mishe_tauftauf"
    missing = []
    for name, old, new in edits(args.prefix, args.resolver):
        path = package / name
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        # `failure.py "genome"` is a catch-all after the two constants: absent is fine once they matched.
        if old not in text:
            if (name, old) != ("failure.py", '"genome"'):
                missing.append(f"{name}: {old}")
            continue
        path.write_text(text.replace(old, new), encoding="utf-8")
    if missing:
        shutil.rmtree(args.release)
        print("source has moved on; update this script. Not found:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 2
    print(f"release ready: {args.release} (prefix {args.prefix}, resolver {args.resolver})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

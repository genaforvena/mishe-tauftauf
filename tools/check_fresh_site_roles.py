#!/usr/bin/env python3
"""Reject a stale role list in the reader book's fresh-site passage.

`docs/getting-started.md` says which roles a fresh site's doctor reports as
"has no charter": every duty resolver that `init` does not create. That list
was hand-maintained and drifted when `novice-unaided` (resolver `novice`) was
added to `duties.json`. This check derives the expected set from the two
sources of truth and compares it with the backticked names in the sentence:

    expected = {resolver of each duty in duties.json} - roles.DEFAULT

The sentence is found by its opening words ("does`` not create:") and ends at
"The set comes from". Run from the checkout root:
``python3 tools/check_fresh_site_roles.py``; exits 1 with the missing and extra
names. Reads the committed page through ``git archive`` like the other reader
checks, so the working tree cannot hide a drift the clone would receive.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = "docs/getting-started.md"
ROLES_PY = ROOT / "src" / "mishe_tauftauf" / "roles.py"
DUTIES = ROOT / "duties.json"
SENTENCE = re.compile(r"not create:(.*?)The set comes from", re.DOTALL)
NAME = re.compile(r"`([a-z][a-z0-9-]*)`")


def committed_page() -> str:
    return subprocess.run(
        ["git", "-C", str(ROOT), "show", f"HEAD:{PAGE}"],
        check=True, capture_output=True,
    ).stdout.decode("utf-8", "surrogateescape")


def default_roles() -> set[str]:
    spec = importlib.util.spec_from_file_location("_roles", ROLES_PY)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return set(module.DEFAULT)


def expected_roles() -> set[str]:
    data = json.loads(DUTIES.read_text(encoding="utf-8"))
    resolvers = {duty["resolver"] for duty in data["duties"] if duty.get("resolver")}
    return resolvers - default_roles()


def named_roles(page: str) -> set[str]:
    match = SENTENCE.search(page)
    if match is None:
        raise SystemExit(f"{PAGE}: fresh-site role sentence not found (expected 'not create:' ... 'The set comes from')")
    return set(NAME.findall(match.group(1)))


def main() -> int:
    expected = expected_roles()
    listed = named_roles(committed_page())
    missing = sorted(expected - listed)
    extra = sorted(listed - expected)
    if not missing and not extra:
        print(f"ok: {len(expected)} fresh-site resolver roles match duties.json")
        return 0
    if missing:
        print(f"{PAGE}: roles missing from the fresh-site list: {', '.join(missing)}")
    if extra:
        print(f"{PAGE}: roles listed but no duty resolves to them: {', '.join(extra)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())

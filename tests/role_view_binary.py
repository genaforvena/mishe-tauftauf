"""Resolve the mishe-role-view fold for tests, hermetically.

Order: ``MISHE_ROLE_VIEW_BIN`` (explicit override), then ``$MISHE_SEED_HOME/bin/mishe-role-view``
(then ``$MISHE_TAUFTAUF_HOME``, as the product reader does). The site install must match
the sha256 in ``mishe-role-view.install.json`` next to it. If nothing resolves, a test
is skipped with the reason, so a checkout without a built fold runs the rest of the
suite and says exactly what is missing.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch


def resolve_role_view_binary() -> tuple[str | None, str]:
    """Return ``(path, "")`` when a usable binary exists, else ``(None, reason)``."""
    override = os.environ.get("MISHE_ROLE_VIEW_BIN")
    if override:
        if os.path.isfile(override) and os.access(override, os.X_OK):
            return override, ""
        return None, "MISHE_ROLE_VIEW_BIN names no executable file"
    home = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not home:
        return None, "mishe-role-view not available: set MISHE_ROLE_VIEW_BIN or MISHE_SEED_HOME"
    candidate = Path(home) / "bin" / "mishe-role-view"
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        return None, f"mishe-role-view not installed at {candidate}"
    try:
        recorded = json.loads(candidate.with_name("mishe-role-view.install.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
    except (OSError, ValueError) as exc:
        return None, f"mishe-role-view install unreadable: {exc}"
    if recorded.get("sha256") != digest:
        return None, "mishe-role-view install does not match its recorded sha256"
    return str(candidate), ""


ROLE_VIEW_BIN, ROLE_VIEW_SKIP_REASON = resolve_role_view_binary()


def requires_role_view_binary(test):
    """Skip the test when no fold resolves; otherwise run it with MISHE_ROLE_VIEW_BIN pinned."""
    if ROLE_VIEW_BIN is None:
        return unittest.skip(ROLE_VIEW_SKIP_REASON)(test)

    @functools.wraps(test)
    def run(self, *args, **kwargs):
        with patch.dict(os.environ, {"MISHE_ROLE_VIEW_BIN": ROLE_VIEW_BIN}):
            return test(self, *args, **kwargs)

    return run

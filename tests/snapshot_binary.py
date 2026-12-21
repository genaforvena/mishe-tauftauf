"""Resolve the mishe-snapshot one-pass reader for tests, hermetically.

Order: ``MISHE_SNAPSHOT_BIN`` (explicit override), then
``$MISHE_SEED_HOME/bin/mishe-snapshot`` (then ``$MISHE_TAUFTAUF_HOME``). The
site install must match the sha256 in ``mishe-snapshot.install.json`` beside
it. If nothing resolves, a test skips with the reason, so a checkout without a
built reader runs the rest of the suite and says exactly what is missing.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest


def resolve_snapshot_binary() -> tuple[str | None, str]:
    """Return ``(path, "")`` when a usable binary exists, else ``(None, reason)``."""
    override = os.environ.get("MISHE_SNAPSHOT_BIN")
    if override:
        if os.path.isfile(override) and os.access(override, os.X_OK):
            return override, ""
        return None, "MISHE_SNAPSHOT_BIN names no executable file"
    home = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not home:
        return None, "mishe-snapshot not available: set MISHE_SNAPSHOT_BIN or MISHE_SEED_HOME"
    candidate = Path(home) / "bin" / "mishe-snapshot"
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        return None, f"mishe-snapshot not installed at {candidate}"
    try:
        import hashlib
        import json
        recorded = json.loads(candidate.with_name("mishe-snapshot.install.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
    except (OSError, ValueError) as exc:
        return None, f"mishe-snapshot install unreadable: {exc}"
    if recorded.get("sha256") != digest:
        return None, "mishe-snapshot install does not match its recorded sha256"
    return str(candidate), ""


SNAPSHOT_BIN, SNAPSHOT_SKIP_REASON = resolve_snapshot_binary()


@pytest.fixture
def pin_snapshot_binary(monkeypatch):
    """Skip when no snapshot reader resolves; otherwise pin ``MISHE_SNAPSHOT_BIN``.

    Apply with ``@pytest.mark.usefixtures("pin_snapshot_binary")`` on a module
    whose tests assert the shared snapshot read. The delivery check builds the
    crate from the committed tree and exports the override; a plain checkout
    without a built reader skips with the reason instead of falling back.
    """
    if SNAPSHOT_BIN is None:
        pytest.skip(SNAPSHOT_SKIP_REASON)
    monkeypatch.setenv("MISHE_SNAPSHOT_BIN", SNAPSHOT_BIN)


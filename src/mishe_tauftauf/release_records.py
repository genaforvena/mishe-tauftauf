"""Consumer-side reader for release-ledger review fields (``mishe-release-records``).

The binary ``rust/mishe-release-records`` prints every top-level field of each
``work/releases/*.json`` record except the large ``check``/``config_before``/
``config_after``/``command_artifacts`` blobs, which are validated and skipped
without allocating. This module owns binary resolution and the stdout contract;
callers apply the hold decision to the decoded fields and never interpret the
record text themselves.

There is no quiet fallback: a missing, unverified or failing binary, or output
outside the contract, raises ReleaseRecordsUnknown so callers treat the ledger
as unreadable rather than as an empty hold set.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ENV_OVERRIDE = "MISHE_RELEASE_RECORDS_BIN"
INSTALL_NAME = "mishe-release-records.install.json"


class ReleaseRecordsUnknown(ValueError):
    """The release-ledger summary cannot be read."""


def site_install(home) -> Path | None:
    """The verified site install ``$HOME/bin/mishe-release-records``, else None."""
    binary = Path(home) / "bin" / "mishe-release-records"
    try:
        record = json.loads((binary.parent / INSTALL_NAME).read_text(encoding="utf-8"))
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if not os.access(binary, os.X_OK) or record.get("sha256") != digest:
        return None
    return binary


def resolve_binary(home) -> Path:
    """Explicit override first, then the verified site install under ``home``."""
    chosen = os.environ.get(ENV_OVERRIDE)
    if chosen:
        path = Path(chosen)
        if not (path.is_file() and os.access(path, os.X_OK)):
            raise ReleaseRecordsUnknown(f"mishe-release-records is not an executable file: {path}")
        return path
    installed = site_install(home)
    if installed is None:
        raise ReleaseRecordsUnknown(
            f"no verified mishe-release-records install under {Path(home) / 'bin'} "
            f"and {ENV_OVERRIDE} is unset")
    return installed


def records(home, records_dir) -> list[dict]:
    """One row per ``*.json`` file in ``records_dir``, sorted by file name.

    Each row is ``{"file": name, "fields": {...}}`` for a JSON-object record or
    ``{"file": name, "error": "unreadable" | "invalid" | "not-object"}`` when the
    record cannot be read or is not an object. Raises ReleaseRecordsUnknown on a
    binary, exit-status or output-contract failure.
    """
    exe = resolve_binary(home)
    try:
        done = subprocess.run([str(exe), str(records_dir)],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReleaseRecordsUnknown(f"mishe-release-records could not run: {exc}") from exc
    if done.returncode != 0:
        raise ReleaseRecordsUnknown(
            f"mishe-release-records exit {done.returncode}: {done.stderr.strip()[:200]}")
    rows = []
    try:
        for line in done.stdout.split("\n"):
            if not line:
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("file"), str):
                raise ValueError("row is not a file object")
            if "error" not in row and not isinstance(row.get("fields"), dict):
                raise ValueError("row has neither fields nor error")
            rows.append(row)
    except ValueError as exc:
        raise ReleaseRecordsUnknown(f"mishe-release-records output outside contract: {exc}") from exc
    return rows

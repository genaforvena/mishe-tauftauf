#!/usr/bin/env python3
"""Producer and detector: the omp token-stats database stays fresh.

The gap this closes.  ``mishe stats`` reads ``stats.db`` (the omp session
usage database) and reports STALE when nobody has run ``omp stats`` for a
while.  Nothing in the plant ran it: the only omp-related producer
(``omp-db``) quick-checks the agent database, not ``stats.db``.  On
2026-11-25 the stats went STALE at 13:21Z and FRESH again only after a manual
``omp stats --json`` at 13:22Z; the same gap stood at 13:52Z.

This script is the duty.  It runs ``omp stats --json`` once, inside a
memory-capped scope (the 2026-11-25 manual refresh ran the same way, under
``MemoryMax=2G``, so the stats sync cannot charge the plant slice), then measures
how old the database's newest row is.  The output of ``omp stats`` is discarded: only
its side effect on ``stats.db`` matters here.  A small state file records what was seen.

Exit codes (duties.json maps 2 to RED and 3 to UNKNOWN):
  0  stats.db's newest row is younger than ``--max-age`` after the refresh (GREEN)
  2  the refresh ran but the newest row is still older (RED), or the database holds no
     rows at all (an empty database is never fresh)
  3  the refresh itself failed or timed out, the database is missing or unreadable, or
     its newest row cannot be measured (UNKNOWN)
"""
from __future__ import annotations
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path


RED = 2
UNKNOWN = 3


def stats_db_path() -> Path:
    pi_config = os.environ.get("PI_CONFIG_DIR")
    if pi_config:
        root = Path(pi_config) if os.path.isabs(pi_config) else Path.home() / pi_config
        return root / "stats.db"
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg and (Path(xdg) / "omp").is_dir():
        return Path(xdg) / "omp" / "stats.db"
    return Path.home() / ".omp" / "stats.db"


NEWEST_SQL = "SELECT MAX(timestamp) FROM messages"


def newest_row(db: Path) -> tuple[float | None, str | None]:
    """(newest messages.timestamp in seconds, error) read-only, so an unmeasurable one is UNKNOWN.

    The file mtime is not freshness: ``omp stats`` rewrites the database even when it
    ingests nothing ("Synced 0 new entries"), so a fresh mtime with frozen content reads
    GREEN while every consumer's window is empty. On 2026-12-14 stats.db was 20 minutes
    young with its newest row 53 h old, and the omp one-shot engine runs ``--no-session``
    so no new session file is written to ingest (fleet_budget.STATS_WRITER_MAX_AGE_S).
    """
    try:
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            raw = con.execute(NEWEST_SQL).fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as exc:
        return None, f"stats.db unreadable: {exc}"
    if raw is None:
        return None, "stats.db has no rows: nothing measured yet, not fresh"
    if not isinstance(raw, (int, float)):
        return None, f"stats.db newest timestamp malformed: {raw!r}"
    return raw / 1000, None


def refresh(timeout: float, memory_max: str) -> tuple[int, str]:
    """Run ``omp stats --json`` in a memory-capped scope; return (rc, stderr tail)."""
    cmd = ["omp", "stats", "--json"]
    try:
        probe = subprocess.run(["systemd-run", "--version"], capture_output=True)
    except OSError as exc:
        # No systemd-run: running omp uncapped would break the memory-cap contract above.
        return UNKNOWN, f"systemd-run unavailable: {exc}"
    if probe.returncode == 0:
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "-p", f"MemoryMax={memory_max}", *cmd]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return UNKNOWN, "timeout"
    except OSError as exc:
        return UNKNOWN, f"spawn failed: {exc}"
    return proc.returncode, (proc.stderr or "").strip()[-300:]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--home", required=True, help="site home (absolute)")
    ap.add_argument("--max-age", type=float, default=1800.0, help="seconds the newest stats row may age")
    ap.add_argument("--timeout", type=float, default=150.0, help="refresh timeout, seconds")
    ap.add_argument("--memory-max", default="2G", help="MemoryMax for the refresh scope")
    args = ap.parse_args(argv)

    rc, err = refresh(args.timeout, args.memory_max)
    now = time.time()  # after the refresh: the row it just wrote must not read as future
    db = stats_db_path()
    newest, row_error = newest_row(db) if db.is_file() else (None, f"{db} missing")
    age = None if newest is None else max(0.0, now - newest)

    state = {"observed_epoch": round(now, 1), "refresh_rc": rc, "refresh_stderr_tail": err,
             "db": str(db), "newest_row_age_s": None if age is None else round(age, 1),
             "newest_row_error": row_error}
    out = Path(args.home) / "health" / "stats-refresh.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        tmp.replace(out)
    except OSError as exc:
        print(f"stats-refresh: could not write state: {exc}", file=sys.stderr)

    if rc != 0:
        print(f"stats-refresh UNKNOWN: omp stats rc={rc} {err}", file=sys.stderr)
        return UNKNOWN
    if age is None:
        print(f"stats-refresh UNKNOWN: {row_error}", file=sys.stderr)
        return UNKNOWN
    if age > args.max_age:
        print(f"stats-refresh RED: newest stats row {age:.0f}s old after a successful refresh "
              f"(limit {args.max_age:.0f}s); a fresh mtime is not fresh content", file=sys.stderr)
        return RED
    print(f"stats-refresh GREEN: newest stats row {age:.0f}s old")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

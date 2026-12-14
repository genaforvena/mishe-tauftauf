"""stats-refresh judges the newest stats row, not the database file mtime."""
import importlib.util
import json
import os
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("stats_refresh", ROOT / "checks" / "stats-refresh.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _db(path: Path, newest_ms: int | None) -> Path:
    con = sqlite3.connect(path)
    try:
        con.execute("create table messages(id integer primary key, timestamp integer)")
        if newest_ms is not None:
            con.execute("insert into messages(timestamp) values (?)", (newest_ms,))
        con.commit()
    finally:
        con.close()
    return path


def _run(mod, tmp_path, monkeypatch, db, refresh_rc=0, args=()):
    monkeypatch.setattr(mod, "stats_db_path", lambda: db)
    monkeypatch.setattr(mod, "refresh", lambda timeout, memory_max: (refresh_rc, ""))
    rc = mod.main(["--home", str(tmp_path / "site"), *args])
    state = json.loads((tmp_path / "site" / "health" / "stats-refresh.json").read_text())
    return rc, state


def test_missing_systemd_run_is_unknown_with_state(tmp_path, monkeypatch, capsys):
    mod = _load()
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    monkeypatch.setenv("HOME", str(tmp_path))
    rc = mod.main(["--home", str(tmp_path / "site")])
    assert rc == mod.UNKNOWN
    state = json.loads((tmp_path / "site" / "health" / "stats-refresh.json").read_text())
    assert state["refresh_rc"] == mod.UNKNOWN
    assert "systemd-run unavailable" in state["refresh_stderr_tail"]
    assert "stats-refresh UNKNOWN" in capsys.readouterr().err


def test_fresh_mtime_with_frozen_content_is_red(tmp_path, monkeypatch, capsys):
    # The 2026-12-14 reading: omp stats rewrote the file ("Synced 0 new entries") while
    # its newest row was 53 h old, so the mtime read GREEN and every window read empty.
    mod = _load()
    db = _db(tmp_path / "stats.db", int((time.time() - 53 * 3600) * 1000))
    os.utime(db, None)
    rc, state = _run(mod, tmp_path, monkeypatch, db)
    assert rc == mod.RED
    assert state["newest_row_age_s"] > 52 * 3600
    assert "stats-refresh RED" in capsys.readouterr().err


def test_recent_row_is_green(tmp_path, monkeypatch):
    mod = _load()
    db = _db(tmp_path / "stats.db", int((time.time() - 60) * 1000))
    rc, state = _run(mod, tmp_path, monkeypatch, db)
    assert rc == 0
    assert state["newest_row_age_s"] < 300


def test_empty_database_is_never_fresh(tmp_path, monkeypatch, capsys):
    mod = _load()
    db = _db(tmp_path / "stats.db", None)
    rc, state = _run(mod, tmp_path, monkeypatch, db)
    assert rc == mod.UNKNOWN
    assert "no rows" in state["newest_row_error"]
    assert "stats-refresh UNKNOWN" in capsys.readouterr().err


def test_missing_database_is_unknown(tmp_path, monkeypatch, capsys):
    mod = _load()
    rc, state = _run(mod, tmp_path, monkeypatch, tmp_path / "absent.db")
    assert rc == mod.UNKNOWN
    assert "absent.db missing" in state["newest_row_error"]
    assert "stats-refresh UNKNOWN" in capsys.readouterr().err

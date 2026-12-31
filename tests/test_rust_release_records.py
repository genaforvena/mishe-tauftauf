"""Differential for rust/mishe-release-records against Python json.loads."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from mishe_tauftauf import release_records

SKIP = {"check", "config_before", "config_after", "command_artifacts"}


def _reference(directory):
    out = {}
    for path in sorted(directory.glob("*.json")):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out[path.name] = "invalid"
            continue
        if not isinstance(value, dict):
            out[path.name] = "not-object"
            continue
        out[path.name] = {k: v for k, v in value.items() if k not in SKIP}
    return out


def _binary():
    try:
        return release_records.resolve_binary(Path(__file__).resolve().parent)
    except release_records.ReleaseRecordsUnknown:
        pytest.skip("mishe-release-records not built or no MISHE_RELEASE_RECORDS_BIN")


def test_matches_python_on_fixtures(tmp_path):
    exe = _binary()
    records = tmp_path / "releases"
    records.mkdir()
    cases = {
        "a.json": {"review_pending": True, "phase": "delivered", "observed": False,
                   "source": "/x/releases/abc", "check": {"blob": "x" * 50000}},
        "b.json": {"review_pending": False, "phase": "activating", "review_error": None},
        "d.json": {"observed": True, "nested": [[[{"deep": [1, 2, 3]}]], "skip" * 1000]},
        "e.json": [1, 2, 3],
        "f.json": "not an object",
        "g.json": None,
        "h.json": "{}",
        "i.json": "{\"review_pending\": true,}",
        "j.json": "{\"review_pending\": true} trailing",
        "k.json": b"\xff\xfe".decode("latin1"),
        "l.json": {"phase": "UNKNOWN", "review_pending": True, "source": "relative"},
        "m.json": {"review_error": 5, "phase": "delivered", "review_pending": True},
    }
    for name, value in cases.items():
        path = records / name
        if name == "k.json":
            path.write_bytes(b"\xff\xfe")
        elif isinstance(value, str) and name in {"h.json", "i.json", "j.json"}:
            path.write_text(value)
        else:
            path.write_text(json.dumps(value))
    (records / "c.json").write_text(
        '{"phase": "delivered", "review_pending": true, "review_pending": false, '
        '"review_retry_state": "exhausted"}')
    ref = _reference(records)
    # UTF-8 invalid bytes: Rust is invalid; Python read_text raises -> same class.
    done = subprocess.run([str(exe), str(records)], capture_output=True, text=True, timeout=10)
    assert done.returncode == 0, done.stderr
    rows = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r["file"] for r in rows] == sorted(ref)
    for row in rows:
        name = row["file"]
        if "error" in row:
            assert row["error"] in {"unreadable", "invalid", "not-object"}
            if row["error"] == "invalid":
                # Python either failed to parse or decoded a non-UTF-8 file; both are
                # the wait-never class in the caller.
                assert ref[name] == "invalid", name
            elif row["error"] == "not-object":
                assert ref[name] == "not-object", name
        else:
            assert row["fields"] == ref[name], name


def test_missing_directory_is_empty(tmp_path):
    exe = _binary()
    done = subprocess.run([str(exe), str(tmp_path / "absent")], capture_output=True, text=True, timeout=10)
    assert done.returncode == 0 and done.stdout == ""


def test_pending_review_names_uses_the_binary(tmp_path, monkeypatch):
    exe = _binary()
    monkeypatch.setenv("MISHE_RELEASE_RECORDS_BIN", str(exe))
    home = tmp_path / "site"
    records = home / "work" / "releases"
    records.mkdir(parents=True)
    source = str(home / "releases" / "abc")
    (records / "held.json").write_text(json.dumps({
        "review_pending": True, "phase": "delivered", "source": source, "observed": True,
        "config_before": {"big": "x" * 200000}}))
    (records / "spent.json").write_text(json.dumps({
        "review_pending": True, "phase": "delivered", "source": str(home / "releases" / "spent"),
        "review_retry_state": "exhausted"}))
    from mishe_tauftauf import disk_budget
    assert disk_budget._pending_review_release_names(home) == {"abc"}


def test_records_keeps_unicode_line_separator_inside_one_row(tmp_path, monkeypatch):
    # The binary prints one JSON object per newline-terminated line. A non-blob
    # string value may legally contain raw U+2028; str.splitlines() would split
    # inside it and reject the whole ledger (disk-budget 21:19Z "Expecting value").
    fake = tmp_path / "fake-records"
    fake.write_text("#!" + __import__("sys").executable + "\n"
                    "import json, sys\n"
                    "print(json.dumps({'file': 'a.json', 'fields': {'note': 'x\u2028y'}},"
                    " ensure_ascii=False))\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("MISHE_RELEASE_RECORDS_BIN", str(fake))
    rows = release_records.records(tmp_path, tmp_path / "releases")
    assert rows == [{"file": "a.json", "fields": {"note": "x\u2028y"}}]

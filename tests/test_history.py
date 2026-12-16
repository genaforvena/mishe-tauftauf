"""`mishe history ROLE`: what a role did in earlier wakes, from the wake-gate ledger.

2026-12-12 (program T08): docs/mesh.md documented only a raw `jq` pipeline over
`decision-log/wake-gate.jsonl`, so a person on a fresh site got `No such file (os error 2)` from jq
instead of "no wakes yet", and everyone else had to know the ledger schema. The reader joins each
start to its end row by key and says plainly when a wake has no recorded settlement.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from mishe_tauftauf import history

REPO = Path(__file__).resolve().parents[1]


def _append(home, *rows):
    path = home / "decision-log" / "wake-gate.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def test_a_wake_joins_its_own_end_row_not_a_peer_row_in_between(tmp_path):
    # Two roles interleave in the shared ledger: alpha starts, beta starts and ends, alpha ends.
    _append(tmp_path,
            {"kind": "start", "role": "alpha", "key": "a1", "ts": 100, "trigger": "inbox", "reasons": ["inbox"]},
            {"kind": "start", "role": "beta", "key": "b1", "ts": 101, "trigger": "signal:x", "reasons": ["signal:x"]},
            {"kind": "end", "role": "beta", "key": "b1", "ts": 102, "state": "yielded", "result": "changed", "detail": ""},
            {"kind": "end", "role": "alpha", "key": "a1", "ts": 103, "state": "yielded", "result": "verified", "detail": "engine exit 0"})
    entries = history.wakes(tmp_path, "alpha")
    assert [e["key"] for e in entries] == ["a1"]
    assert entries[0]["result"] == "verified" and entries[0]["trigger"] == "inbox"


def test_a_start_without_an_end_is_unknown_not_success(tmp_path):
    _append(tmp_path, {"kind": "start", "role": "alpha", "key": "a1", "ts": 100, "trigger": "inbox"})
    (entry,) = history.wakes(tmp_path, "alpha")
    assert entry["state"].startswith("UNKNOWN") and entry["result"] is None
    assert "UNKNOWN" in history.format_history("alpha", [entry])


def test_a_hard_cap_cut_reports_its_state_and_detail(tmp_path):
    _append(tmp_path,
            {"kind": "start", "role": "alpha", "key": "a1", "ts": 100, "trigger": "inbox"},
            {"kind": "end", "role": "alpha", "key": "a1", "ts": 2200, "state": "unknown",
             "result": None, "detail": "engine timed out: exceeded 2100s (hard cap)"})
    text = history.format_history("alpha", history.wakes(tmp_path, "alpha"))
    assert "unknown" in text and "hard cap" in text and "no yield" in text


def test_a_fresh_site_with_a_charter_says_no_wakes_rather_than_failing(tmp_path):
    assert history.wakes(tmp_path, "gardener") == []
    text = history.format_history("gardener", [])
    assert "no wakes recorded yet" in text and "gardener" in text


def test_a_declared_role_with_no_ledger_prints_no_wakes(tmp_path):
    # The documented path must work on a fresh site: no ledger file yet, exit 0, a plain sentence.
    env_home = tmp_path / "site"
    (env_home / "charters").mkdir(parents=True)
    (env_home / "charters" / "gardener.md").write_text("# gardener\n")
    proc = subprocess.run([sys.executable, "-m", "mishe_tauftauf", "--home", str(env_home), "history", "gardener"],
                          cwd=REPO, env={"PYTHONPATH": str(REPO / "src"), "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert "no wakes recorded yet" in proc.stdout
    js = subprocess.run([sys.executable, "-m", "mishe_tauftauf", "--home", str(env_home), "history", "gardener", "--json"],
                        cwd=REPO, env={"PYTHONPATH": str(REPO / "src"), "PATH": "/usr/bin:/bin"},
                        capture_output=True, text=True)
    assert js.returncode == 0 and json.loads(js.stdout) == []


def test_history_refuses_a_role_without_a_charter(tmp_path):
    # DM 314353: after a role is removed, `history gardener` still said "no wakes recorded yet"
    # and exited 0, which reads like an existing role that merely has not woken. Refuse it the
    # way `view` and `pain read` do, even when the old role's rows are still in the ledger.
    env_home = tmp_path / "site"
    (env_home / "charters").mkdir(parents=True)
    _append(env_home, {"kind": "start", "role": "gardener", "key": "g1", "ts": 100, "trigger": "inbox"})
    for extra in ([], ["--json"]):
        proc = subprocess.run([sys.executable, "-m", "mishe_tauftauf", "--home", str(env_home), "history", "gardener", *extra],
                              cwd=REPO, env={"PYTHONPATH": str(REPO / "src"), "PATH": "/usr/bin:/bin"},
                              capture_output=True, text=True)
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert proc.stdout == ""
        assert "unknown role 'gardener'" in proc.stderr
        assert str(env_home / "charters" / "gardener.md") in proc.stderr and "mishe sync" in proc.stderr

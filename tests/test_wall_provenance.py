"""Dourish & Bellotti 1992 shared feedback: wall provenance as persistent record (wall_view.py / wall.py)."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mishe_tauftauf import wall
from tests.tape_binary import pin_tape_binary
from mishe_tauftauf.wall_text import document_digest


def _setup_wall(home: Path) -> None:
    (home / "coordination-mode.json").write_text(
        json.dumps({"mode": "wall", "until": (datetime.now(timezone.utc) + timedelta(hours=10)).isoformat()}),
        encoding="utf-8",
    )


def test_wall_provenance_shows_age_for_old_entry(tmp_path, monkeypatch):
    _setup_wall(tmp_path)
    # Write via wall.write so audit entry exists.
    wall.write(tmp_path, "senses", "# plate\nUseful work.\n")
    # Backdate the audit entry's ts to 10h ago so the rendered margin shows an old age.
    audit = tmp_path / "logs" / "wall-write-audit.jsonl"
    entries = audit.read_text(encoding="utf-8").splitlines()
    last = json.loads(entries[-1])
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=10, minutes=2)).isoformat()
    last["ts"] = old_ts
    # Keep mtime as original wall mtime; only audit ts drives the age display.
    audit.write_text("\n".join(entries[:-1] + [json.dumps(last)]) + "\n", encoding="utf-8")
    pane = wall.mind_block(tmp_path, "senses")
    # Must be inside MIND WALL block (after the header) and show age.
    assert "WALL PROVENANCE: walls/senses.md @" in pane
    assert " persistent record" in pane
    # Age should reflect ~10h.
    assert "10." in pane and "h" in pane
    # Digest short must be present.
    digest = document_digest("# plate\nUseful work.\n")
    assert digest[:12] in pane
    # Must be after MIND WALL header, not before.
    assert pane.index("MIND WALL —") < pane.index("WALL PROVENANCE:")


def test_wall_provenance_unknown_when_no_audit_entry(tmp_path):
    _setup_wall(tmp_path)
    # Create wall file directly without audit entry.
    (tmp_path / "walls").mkdir(parents=True, exist_ok=True)
    (tmp_path / "walls" / "senses.md").write_text("# plate\nFresh notes.\n", encoding="utf-8")
    # Ensure no audit log.
    assert not (tmp_path / "logs" / "wall-write-audit.jsonl").exists()
    pane = wall.mind_block(tmp_path, "senses")
    assert "WALL PROVENANCE: walls/senses.md @" in pane
    assert "UNKNOWN" in pane
    assert "no audit entry" in pane or "no file" not in pane.lower()
    # Digest still present.
    digest = document_digest("# plate\nFresh notes.\n")
    assert digest[:12] in pane


def test_wall_provenance_unknown_when_no_file(tmp_path):
    _setup_wall(tmp_path)
    pane = wall.mind_block(tmp_path, "senses")
    assert "WALL PROVENANCE: walls/senses.md" in pane
    assert "UNKNOWN" in pane
    assert "no file" in pane.lower()


@pytest.mark.usefixtures("pin_tape_binary")
def test_mind_block_shows_the_roles_last_wake_dispatch_and_no_pane_machinery(tmp_path):
    from mishe_tauftauf import wall
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    (tmp_path / "chat.log").write_text("")
    (tmp_path / "walls").mkdir()
    (tmp_path / "walls" / "docs.md").write_text("# plate\n")
    assert "WAKE: none yet" in wall.mind_block(tmp_path, "docs")
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="docs", key="wake-docs-1", state=UNKNOWN, detail="engine exit 0 without a yield"))
    block = wall.mind_block(tmp_path, "docs")
    assert "WAKE: unknown wake-docs-1" in block and "without a yield" in block
    assert "# plate" in block and "TRANSPORT" not in block and "ACTIVITY" not in block


def test_wall_provenance_reads_newest_match_backward_across_chunks(tmp_path, monkeypatch):
    """Provenance takes the newest audit entry for the digest, reading backward in chunks."""
    _setup_wall(tmp_path)
    (tmp_path / "walls").mkdir(parents=True, exist_ok=True)
    notes = "# plate\nUseful work.\n"
    (tmp_path / "walls" / "senses.md").write_text(notes, encoding="utf-8")
    digest = document_digest(notes)
    logs = tmp_path / "logs"
    logs.mkdir()
    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(hours=30)).isoformat()
    new_ts = (now - timedelta(hours=10)).isoformat()
    lines = []
    for index in range(60):
        lines.append(json.dumps({"role": "genome", "digest": f"other-{index}", "ts": now.isoformat()}))
    lines.append(json.dumps({"role": "senses", "digest": digest, "ts": old_ts}))
    for index in range(40):
        if index % 9 == 0:
            lines.append("")
        if index % 13 == 0:
            lines.append("{not json")
        if index == 20:
            lines.append(json.dumps({"role": "witness", "digest": "x" * 500, "ts": now.isoformat()}))
        lines.append(json.dumps({"role": "genome", "digest": f"later-{index}", "ts": now.isoformat()}))
    lines.append(json.dumps({"role": "senses", "digest": digest, "ts": new_ts}))
    for index in range(40):
        lines.append(json.dumps({"role": "genome", "digest": f"newest-{index}", "ts": now.isoformat()}))
    (logs / "wall-write-audit.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(wall, "_AUDIT_PROVENANCE_CHUNK_BYTES", 64)
    pane = wall.mind_block(tmp_path, "senses")
    assert f"(audit {new_ts}) — persistent record" in pane
    assert old_ts not in pane


def test_latest_audit_entry_matches_or_none_and_missing_file_raises(tmp_path):
    from mishe_tauftauf.wall_text import latest_audit_entry
    with pytest.raises(OSError):
        latest_audit_entry(tmp_path / "missing.jsonl", lambda entry: True)
    path = tmp_path / "audit.jsonl"
    path.write_text("\n".join(json.dumps({"role": "genome", "digest": str(i)}) for i in range(30)) + "\n", encoding="utf-8")
    assert latest_audit_entry(path, lambda e: e.get("digest") == "7", chunk_bytes=32) == {"role": "genome", "digest": "7"}
    assert latest_audit_entry(path, lambda e: e.get("digest") == "absent", chunk_bytes=32) is None

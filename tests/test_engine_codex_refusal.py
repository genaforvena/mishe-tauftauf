"""Refusal handling while a codex allowance window is spent."""
import time
from datetime import datetime, timezone

from mishe_tauftauf import codex_usage
import json


def _rollout(root, name, rows):
    day = root / "2026" / "11" / "15"
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"rollout-{name}.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return path


def _token_count(stamp, used5, used7, reset5, reset7, limit="codex"):
    return {"timestamp": stamp, "type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
        "limit_id": limit,
        "primary": {"used_percent": used5, "window_minutes": 300, "resets_at": reset5},
        "secondary": {"used_percent": used7, "window_minutes": 10080, "resets_at": reset7}}}}


def test_a_refusal_newer_than_the_reading_makes_the_account_stale_with_the_cause(tmp_path):
    now = time.time()
    stamp = datetime.fromtimestamp(now - 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    refusal = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _rollout(tmp_path, "spent", [_token_count(stamp, 100.0, 40.0, now + 3600, now + 86400),
                                 {"timestamp": refusal, "type": "event_msg", "payload": {"type": "token_count", "rate_limits":
                                 {"limit_id": "premium", "primary": None, "secondary": None}}}])
    row = codex_usage.account_row(now, sessions=tmp_path)
    assert row["state"] == "STALE"
    assert "refused" in row["reason"]
    assert "5h" in row["windows"]


def test_a_refusal_with_every_window_reset_is_not_a_refusal(tmp_path):
    now = time.time()
    stamp = datetime.fromtimestamp(now - 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    refusal = datetime.fromtimestamp(now - 30, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _rollout(tmp_path, "spent", [_token_count(stamp, 100.0, 40.0, now - 3600, now - 3600),
                                 {"timestamp": refusal, "type": "event_msg", "payload": {"type": "token_count", "rate_limits":
                                 {"limit_id": "premium", "primary": None, "secondary": None}}}])
    row = codex_usage.account_row(now, sessions=tmp_path)
    assert row["state"] == "STALE"
    assert "reason" not in row


def test_refresh_is_held_by_a_refusal_with_the_window_still_ahead(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(codex_usage.shutil, "which", lambda name: "/bin/codex")
    run = lambda argv, **kw: calls.append((argv, kw))
    now = 1_000_000.0
    found = {"reading": {"at": now - 30.0, "rate_limits": {"limit_id": "codex",
        "primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": now + 3600},
        "secondary": {"used_percent": 40.0, "window_minutes": 10080, "resets_at": now + 86400}}},
                      "refusal": {"at": now}}
    monkeypatch.setattr(codex_usage, "readings", lambda sessions=None, **k: found)
    assert codex_usage.refresh(now, sessions=tmp_path, run=run) is False
    assert len(calls) == 0

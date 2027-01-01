"""Refusal handling while a codex allowance window is spent."""
import time
from datetime import datetime, timezone

from mishe_tauftauf import codex_text, codex_usage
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
    # The reset always carries its UTC date so the reason text is stable across midnight
    # (a same-day short form flipped the cause and woke subscribers at 00:10Z on 2026-12-22).
    base = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp()
    assert codex_text.until_stamp(base + 3600) == "that window resets 21 Dec 13:00Z"
    assert codex_text.until_stamp(base + 20 * 3600) == "that window resets 22 Dec 08:00Z"
    assert row["blocked_until"] == datetime.fromtimestamp(now + 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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


def test_a_windowed_event_of_another_limit_is_not_a_refusal(tmp_path, monkeypatch):
    """Only a windowless event is a refusal; another limit_id's windows say nothing about codex-a."""
    now = time.time()
    reading = datetime.fromtimestamp(now - 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    other = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _rollout(tmp_path, "mixed", [_token_count(reading, 100.0, 40.0, now + 3600, now + 86400),
                                 _token_count(other, 10.0, 5.0, now + 7200, now + 90000, limit="premium")])
    found = codex_usage.readings(sessions=tmp_path)
    assert found["reading"]["rate_limits"]["limit_id"] == "codex"
    assert found["refusal"] is None
    row = codex_usage.account_row(now, sessions=tmp_path)
    assert "reason" not in row
    calls = []
    monkeypatch.setattr(codex_usage.shutil, "which", lambda name: "/bin/codex")
    monkeypatch.setattr(codex_usage, "PROBE_AFTER_S", 0.0)
    assert codex_usage.refresh(now, sessions=tmp_path, run=lambda argv, **kw: calls.append(argv)) is True
    assert len(calls) == 1


def test_a_windowless_event_older_than_the_reading_is_not_a_refusal(tmp_path):
    now = time.time()
    refusal = datetime.fromtimestamp(now - 600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    reading = datetime.fromtimestamp(now - 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _rollout(tmp_path, "recovered", [{"timestamp": refusal, "type": "event_msg", "payload": {"type": "token_count",
                                 "rate_limits": {"limit_id": "premium", "primary": None, "secondary": None}}},
                                 _token_count(reading, 10.0, 5.0, now + 3600, now + 86400)])
    found = codex_usage.readings(sessions=tmp_path)
    assert found["reading"] is not None
    assert found["refusal"] is None


def test_a_refusal_whose_window_has_since_reset_no_longer_blocks_the_probe(tmp_path, monkeypatch):
    """A refusal at T with reset R > T clears once now >= R, so the probe can write a fresh reading."""
    calls = []
    monkeypatch.setattr(codex_usage.shutil, "which", lambda name: "/bin/codex")
    monkeypatch.setattr(codex_usage, "PROBE_AFTER_S", 0.0)
    now = 1_000_000.0
    found = {"reading": {"at": now - 7200.0, "rate_limits": {"limit_id": "codex",
        "primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": now - 600.0},
        "secondary": {"used_percent": 40.0, "window_minutes": 10080, "resets_at": now - 300.0}}},
                      "refusal": {"at": now - 3600.0}}
    monkeypatch.setattr(codex_usage, "readings", lambda sessions=None, **k: found)
    row = codex_usage.account_row(now, sessions=tmp_path)
    assert "blocked_until" not in row and "reason" not in row
    assert row["state"] == "STALE"
    assert codex_usage.refresh(now, sessions=tmp_path, run=lambda argv, **kw: calls.append(argv)) is True
    assert len(calls) == 1

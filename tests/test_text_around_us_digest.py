"""The daily digest duty: one send per day inside the window, coverage from the listener, purge after."""
import importlib.util
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("digest", ROOT / "tools" / "text_around_us_digest.py")
dg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dg)
from mishe_tauftauf import text_around_us as tau  # noqa: E402


def local_epoch(hour, day=10):
    # an epoch whose host-local hour is `hour`
    import datetime as dt
    d = dt.datetime(2026, 12, day, hour, 0, tzinfo=dt.timezone.utc).astimezone()
    return d.timestamp()


YESTERDAY = local_epoch(8) - 86400


def seed(tmp_path, monkeypatch, text="Добрый вечер", now=None, analysed_s=43200.0):
    day_epoch = YESTERDAY if now is None else now - 86400
    tau.accept(tmp_path, day_epoch, text, "")
    log = audio_log(tmp_path)
    log.parent.mkdir(parents=True, exist_ok=True)
    # An earlier retained row marks the log as reaching before the delivered day (a day at
    # the log's oldest retained day is truncated and reads UNKNOWN).
    log.write_text(json.dumps({"t": day_epoch - 3 * 86400, "new_s": 0.0,
                               "status": "NO_SPEECH"}) + "\n"
                   + json.dumps({"t": day_epoch + 60, "new_s": analysed_s,
                                 "status": "NO_SPEECH"}) + "\n")
    # A fresh heartbeat claiming full coverage must not override the delivered day's own log.
    st = log.with_name("audio-listener-status.json")
    st.write_text(json.dumps({"t": time.time(), "wall_s": 3600.0, "analysed_s": 3600.0}))
    sent = []
    monkeypatch.setattr(dg.tau, "send_via_mesh_tg", lambda t: sent.append(t) or True)
    return sent


def audio_log(tmp_path):
    return tmp_path / "spatial" / "work" / "household" / "audio.jsonl"


def test_before_the_window_nothing_is_sent(tmp_path, monkeypatch):
    sent = seed(tmp_path, monkeypatch)
    for h in (6, 7):
        code, detail = dg.run(tmp_path, local_epoch(h))
        assert code == 0 and detail["action"] == "outside the digest window"
    assert sent == []


def test_after_a_missed_window_the_day_is_caught_up_once(tmp_path, monkeypatch):
    sent = seed(tmp_path, monkeypatch)
    day = tau.day_of(YESTERDAY)
    code, detail = dg.run(tmp_path, local_epoch(12))
    assert code == 0 and detail["action"] == "caught up missed days" and detail["days"] == [day]
    assert len(sent) == 1 and "Добрый вечер" in sent[0]
    assert day in tau._load_delivered(tmp_path)
    code, detail = dg.run(tmp_path, local_epoch(13))
    assert code == 0 and detail["action"] == "outside the digest window"
    assert len(sent) == 1


def test_older_missed_day_is_caught_up_before_the_window_but_not_yesterdays(tmp_path, monkeypatch):
    sent = seed(tmp_path, monkeypatch)
    two_days_ago = local_epoch(8) - 2 * 86400
    tau.accept(tmp_path, two_days_ago, "Давний разговор", "")
    older = tau.day_of(two_days_ago)
    code, detail = dg.run(tmp_path, local_epoch(6))
    assert code == 0 and detail["action"] == "caught up missed days" and detail["days"] == [older]
    assert len(sent) == 1 and "Давний разговор" in sent[0]
    code, detail = dg.run(tmp_path, local_epoch(9))
    assert code == 0 and detail["delivered"] is True
    assert len(sent) == 2 and "Добрый вечер" in sent[1]


def test_failed_catch_up_send_is_unknown_and_keeps_the_day(tmp_path, monkeypatch):
    seed(tmp_path, monkeypatch)
    monkeypatch.setattr(dg.tau, "send_via_mesh_tg", lambda t: False)
    day = tau.day_of(YESTERDAY)
    code, detail = dg.run(tmp_path, local_epoch(12))
    assert code == 3 and detail["action"] == "catch-up send failed"
    assert day not in tau._load_delivered(tmp_path)
    assert tau._day_path(tmp_path, day).exists()


def test_in_the_window_sends_once_with_coverage_and_purges_after(tmp_path, monkeypatch):
    sent = seed(tmp_path, monkeypatch, now=local_epoch(9))
    day = tau.day_of(YESTERDAY)
    code, detail = dg.run(tmp_path, local_epoch(9))
    assert code == 0 and detail["delivered"] is True and detail["rows"] == 1
    assert detail["coverage"] == 50.0
    assert len(sent) == 1 and "Coverage 50.0%" in sent[0] and "Добрый вечер" in sent[0]
    assert day in tau._load_delivered(tmp_path)
    assert tau._day_path(tmp_path, day).exists()      # kept for 14 days after delivery
    code, detail = dg.run(tmp_path, local_epoch(10))
    assert detail["action"] == "already delivered" and len(sent) == 1


def test_no_listener_reading_still_sends_and_says_coverage_unknown(tmp_path, monkeypatch):
    sent = seed(tmp_path, monkeypatch)
    audio_log(tmp_path).unlink()
    code, detail = dg.run(tmp_path, local_epoch(9))
    assert code == 0 and detail["coverage"] is None
    assert "Coverage UNKNOWN" in sent[0]


def test_older_day_coverage_comes_from_that_days_rows_not_the_heartbeat(tmp_path, monkeypatch):
    sent = seed(tmp_path, monkeypatch, analysed_s=43200.0)
    older_day = local_epoch(8) - 2 * 86400
    tau.accept(tmp_path, older_day, "Давний разговор", "")
    with audio_log(tmp_path).open("a") as fh:
        fh.write(json.dumps({"t": older_day + 60, "new_s": 21600.0, "status": "NO_SPEECH"}) + "\n")
        fh.write(json.dumps({"t": older_day + 120, "new_s": 3600.0, "status": "UNKNOWN"}) + "\n")
    code, detail = dg.run(tmp_path, local_epoch(6))
    assert code == 0 and detail["days"] == [tau.day_of(older_day)]
    assert detail["results"][0]["coverage"] == 25.0
    assert "Coverage 25.0%" in sent[0]
    code, detail = dg.run(tmp_path, local_epoch(9))
    assert code == 0 and detail["coverage"] == 50.0


def test_day_before_the_retained_log_reads_coverage_unknown(tmp_path, monkeypatch):
    sent = seed(tmp_path, monkeypatch)
    audio_log(tmp_path).write_text(
        json.dumps({"t": YESTERDAY + 60, "new_s": 43200.0, "status": "NO_SPEECH"}) + "\n")
    older_day = local_epoch(8) - 2 * 86400
    tau.accept(tmp_path, older_day, "Давний разговор", "")
    code, detail = dg.run(tmp_path, local_epoch(6))
    assert code == 0 and detail["days"] == [tau.day_of(older_day)]
    assert detail["results"][0]["coverage"] is None
    assert "Coverage UNKNOWN" in sent[0]


def test_a_failed_send_is_unknown_and_keeps_the_day_for_retry(tmp_path, monkeypatch):
    seed(tmp_path, monkeypatch)
    monkeypatch.setattr(dg.tau, "send_via_mesh_tg", lambda t: False)
    day = tau.day_of(YESTERDAY)
    code, detail = dg.run(tmp_path, local_epoch(9))
    assert code == 3 and detail["delivered"] is False
    assert day not in tau._load_delivered(tmp_path)
    assert tau._day_path(tmp_path, day).exists()


def test_an_empty_but_covered_day_reads_nothing_heard(tmp_path, monkeypatch):
    seed(tmp_path, monkeypatch, now=local_epoch(9))
    st = tmp_path / "spatial/work/household/audio-listener-status.json"
    st.write_text(json.dumps({"t": local_epoch(9), "wall_s": 3600.0, "analysed_s": 3600.0}))
    code, detail = dg.run(tmp_path, local_epoch(9))
    assert code == 0 and detail["rows"] == 1

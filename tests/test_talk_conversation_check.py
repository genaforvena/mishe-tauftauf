"""checks/talk-conversation.py: a conversation that ended must reach the speaker mind.

The call watcher records talk-conversation when an exchange closes; the check keeps that
record fresh so an expired end reads UNKNOWN (a stale end is not a reviewed one), names a
missing record, and refuses a malformed one.
"""
import importlib.util
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("talk_conversation", REPO / "checks/talk-conversation.py")
tc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tc)

NOW = 1797713000.0


def _record(home, value, at):
    # the shape signal_store writes: the edge time is observed_at
    (home / "signals").mkdir(parents=True, exist_ok=True)
    (home / "signals" / "talk-conversation.json").write_text(
        json.dumps({"value": value, "state": "OK", "observed_at": at, "source": "household_call_watcher"}),
        encoding="utf-8")


def test_a_store_written_record_is_read_by_its_observed_at(tmp_path):
    _record(tmp_path, "ended stop word: from 20:00Z to 20:01Z, 1 min, 1 answered", NOW - 60)
    assert tc.measure(tmp_path, now=NOW)["verdict"] == tc.GREEN


def test_its_own_red_does_not_sustain_itself(tmp_path):
    _record(tmp_path, "RED", NOW - 60)
    assert tc.measure(tmp_path, now=NOW)["verdict"] == tc.UNKNOWN


def test_its_own_unknown_null_does_not_flip_to_red(tmp_path):
    # observe_unknown stores the UNKNOWN as value null; that must stay UNKNOWN on the next pass
    _record(tmp_path, None, NOW - 60)
    assert tc.measure(tmp_path, now=NOW)["verdict"] == tc.UNKNOWN


def test_no_record_is_unknown(tmp_path):
    assert tc.measure(tmp_path, now=NOW)["verdict"] == tc.UNKNOWN


def test_a_fresh_record_is_green_and_carries_the_summary(tmp_path):
    _record(tmp_path, "ended stop word: from 20:00Z to 20:05Z, 5 min, 3 answered", NOW - 60)
    reading = tc.measure(tmp_path, now=NOW)
    assert reading["verdict"] == tc.GREEN and "3 answered" in reading["why"]


def test_an_expired_record_is_unknown_not_green(tmp_path):
    _record(tmp_path, "ended no new sentence in the window: from 18:00Z to 18:02Z, 2 min, 1 answered",
            NOW - tc.MAX_AGE_S - 60)
    assert tc.measure(tmp_path, now=NOW)["verdict"] == tc.UNKNOWN


def test_a_malformed_record_is_red(tmp_path):
    _record(tmp_path, 17, NOW - 60)
    assert tc.measure(tmp_path, now=NOW)["verdict"] == tc.RED


def test_the_check_publishes_the_signal_with_speaker_subscribed(tmp_path, capsys):
    home = tmp_path / "site"
    _record(home, "ended quiet flag: from 20:00Z to 20:01Z, 1 min, 1 answered", time.time() - 30)
    assert tc.main(["--home", str(home)]) == tc.GREEN
    assert "talk-conversation" in capsys.readouterr().out
    sys.path.insert(0, str(REPO / "src"))
    from mishe_tauftauf import signal_store
    entry = signal_store.registry(home)["talk-conversation"]
    assert entry["subscribers"] == ["speaker"]
    assert signal_store.read(home, "talk-conversation", now=time.time()).value.startswith("ended quiet flag")

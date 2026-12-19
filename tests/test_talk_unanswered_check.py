"""checks/talk-unanswered.py: an acknowledged call must get a spoken line or a recorded decision.

Measured 2026-12-19: a bare "мише" got the Yes clip and nothing else (95 min with no follow-up
was the worst case), and a mind launch that returned busy or capped left an ack with no line and
no decision. The detector reads what the watcher and the voice unit already left behind.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("talk_unanswered", REPO / "checks/talk-unanswered.py")
tu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tu)

NOW = 1797698800.0


def _site(tmp_path, rows=(), exchanges=(), pending=()):
    home = tmp_path / "site"
    work = home / "spatial" / "work" / "household"
    work.mkdir(parents=True)
    (work / "responder.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    talk = home / "private" / "talk"
    talk.mkdir(parents=True)
    if exchanges:
        (talk / "exchanges.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in exchanges), encoding="utf-8")
    for t, age in pending:
        path = talk / f"pending-{t:.1f}.json"
        path.write_text(json.dumps({"t": t, "at": NOW - age, "request": "x", "lang": "ru"}), encoding="utf-8")
        os.utime(path, (NOW - age, NOW - age))
    return home


def _ack(heard):
    return {"t": heard + 1.0, "heard": heard, "kind": "ack", "target": "bose"}


def _spoken(t):
    return {"t": t, "lang": "ru", "reply": "...", "kind": "spoken", "target": "bose", "end": t + 3.0}


def test_a_template_reply_after_the_ack_is_green(tmp_path):
    home = _site(tmp_path, rows=[_ack(NOW - 400), _spoken(NOW - 399)])
    r = tu.measure(home, now=NOW)
    assert r["verdict"] == tu.GREEN


def test_a_voice_decision_after_the_ack_is_green(tmp_path):
    """Even SILENCE is a recorded decision: the call was considered and answered with nothing."""
    home = _site(tmp_path,
                 rows=[_ack(NOW - 400), _spoken(NOW - 395)],
                 exchanges=[{"t": NOW - 400, "heard": "они должны", "said": None, "outcome": "silent"}])
    assert tu.measure(home, now=NOW)["verdict"] == tu.GREEN
    home2 = _site(tmp_path / "b", rows=[_ack(NOW - 400)], exchanges=[
        {"t": NOW - 400, "heard": "x", "said": None, "outcome": "silent"}])
    assert tu.measure(home2, now=NOW)["verdict"] == tu.GREEN


def test_a_name_only_closure_is_not_a_fault(tmp_path):
    home = _site(tmp_path, rows=[_ack(NOW - 400),
                                 {"t": NOW - 370, "heard": NOW - 400, "kind": "name-only"}])
    assert tu.measure(home, now=NOW)["verdict"] == tu.GREEN


def test_an_ack_with_no_line_and_no_decision_is_red(tmp_path):
    home = _site(tmp_path, rows=[_ack(NOW - 400)])
    r = tu.measure(home, now=NOW)
    assert r["verdict"] == tu.RED and "no spoken line or recorded decision" in r["why"]
    assert r["unanswered"] == [NOW - 400]


def test_an_answer_still_in_flight_is_not_a_fault_until_the_pending_limit(tmp_path):
    young = _site(tmp_path / "a", rows=[_ack(NOW - 400)], pending=[(NOW - 400, 200.0)])
    assert tu.measure(young, now=NOW)["verdict"] == tu.GREEN
    stale = _site(tmp_path / "b", rows=[_ack(NOW - 400)], pending=[(NOW - 400, 500.0)])
    r = tu.measure(stale, now=NOW)
    assert r["verdict"] == tu.RED and "still pending" in r["why"]


def test_a_call_younger_than_the_grace_is_left_to_finish(tmp_path):
    home = _site(tmp_path, rows=[_ack(NOW - 20)])
    r = tu.measure(home, now=NOW)
    assert r["verdict"] == tu.UNKNOWN and "no acknowledged call older than" in r["why"]
    # once the grace has passed with no follow-up, it is RED
    assert tu.measure(home, now=NOW + 950)["verdict"] == tu.UNKNOWN  # aged out of the 15 min window
    assert tu.measure(home, now=NOW + 140)["verdict"] == tu.RED


def test_a_quiet_room_and_an_unreadable_log_are_unknown_never_green(tmp_path):
    quiet = _site(tmp_path / "a", rows=[])
    assert tu.measure(quiet, now=NOW)["verdict"] == tu.UNKNOWN
    missing = tmp_path / "b"
    (missing / "spatial" / "work" / "household").mkdir(parents=True)
    assert tu.measure(missing, now=NOW)["verdict"] == tu.UNKNOWN


def test_the_check_publishes_the_signal_with_speaker_subscribed(tmp_path, capsys):
    home = _site(tmp_path, rows=[_ack(NOW - 400)])
    sys.path.insert(0, str(REPO / "src"))
    from mishe_tauftauf import signal_store
    # the check measures at the wall clock, so put the ack just inside its live window
    import time
    now = time.time()
    (home / "spatial" / "work" / "household" / "responder.jsonl").write_text(
        json.dumps(_ack(now - 400)) + "\n", encoding="utf-8")
    rc = tu.main(["--home", str(home)])
    assert rc == tu.RED and "talk-unanswered" in capsys.readouterr().out
    entry = signal_store.registry(home)["talk-unanswered"]
    assert entry["subscribers"] == ["speaker"] and entry["wake_on"] == "state"
    assert signal_store.read(home, "talk-unanswered", now=now).value == "RED"

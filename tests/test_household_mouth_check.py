"""checks/household-mouth.py: did a spoken line reach the room, and on which output?

The routing lives in tools/household_responder.py; this check reads what its runs left behind
(responder.jsonl rows with their ``target``) against the speaker path's own reading, so the two
facts Ilya asked to keep apart stay apart: the bridge carries audio, and Mishe's voice plays on it.
"""
import importlib.util
import json
import os
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("household_mouth", REPO / "checks/household-mouth.py")
hm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hm)

NOW = 1_794_000_000.0


def _site(tmp_path, *, speaker="GREEN", speaker_age=0.0, rows=()):
    (tmp_path / "signals").mkdir(parents=True, exist_ok=True)
    if speaker is not None:
        (tmp_path / "signals" / "gbt-speaker-usage.json").write_text(
            json.dumps({"value": speaker, "reason": "audio is routed to alsa_output.x"}), encoding="utf-8")
        seen = tmp_path / "signals" / "gbt-speaker-usage.seen"
        seen.write_text("", encoding="utf-8")
        os.utime(seen, (NOW - speaker_age, NOW - speaker_age))
    path = tmp_path / hm.RESPONDER
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return tmp_path


def _row(t, kind="spoken", target="bose"):
    row = {"t": t, "lang": "ru", "reply": "x", "kind": kind}
    if target is not None:
        row["target"] = target
    return row


def test_a_line_on_a_healthy_speaker_is_green(tmp_path):
    site = _site(tmp_path, rows=[_row(NOW - 60), _row(NOW - 30, kind="ack")])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.GREEN and r["bose"] == 2 and r["note3"] == 0


def test_a_fallback_line_while_the_speaker_is_red_is_red_and_names_why(tmp_path):
    site = _site(tmp_path, speaker="RED", rows=[_row(NOW - 60, target="note3")])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.RED
    assert "Note3 fallback" in r["why"] and "RED" in r["why"] and "alsa_output" in r["why"]


def test_a_fallback_line_while_the_speaker_reads_green_is_red(tmp_path):
    """The fallback firing although the speaker was available: the routing is not doing its job."""
    site = _site(tmp_path, rows=[_row(NOW - 60, target="note3")])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.RED and "speaker path reads GREEN" in r["why"]


def test_a_speaker_line_while_the_speaker_path_is_red_is_red(tmp_path):
    site = _site(tmp_path, speaker="RED", rows=[_row(NOW - 60)])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.RED and "went to the speaker" in r["why"]


def test_a_quiet_window_is_unknown_never_red(tmp_path):
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 10)])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN and "no line spoken" in r["why"]


def test_a_stale_or_missing_speaker_reading_cannot_judge_a_fallback(tmp_path):
    stale = _site(tmp_path / "a", speaker_age=hm.READING_MAX_AGE_S + 5, rows=[_row(NOW - 60, target="note3")])
    assert hm.measure(stale, now=NOW)["verdict"] == hm.UNKNOWN
    missing = _site(tmp_path / "b", speaker=None, rows=[_row(NOW - 60, target="note3")])
    assert hm.measure(missing, now=NOW)["verdict"] == hm.UNKNOWN


def test_an_untagged_row_does_not_hide_the_newest_tagged_line(tmp_path):
    """Rows from before the speaker was the mouth have no target: they are skipped, not fatal.

    Live 2026-12-19 16:54Z: the newest rows were acks written by the ack path without a
    target while the last spoken line before them played on the bose speaker; the check
    read the ack, said "the newest line carries no output tag" and threw the bose line
    away, so a working speaker could never read GREEN while targetless acks kept coming.
    """
    site = _site(tmp_path, rows=[_row(NOW - 40, target="bose"),
                                 _row(NOW - 20, kind="ack", target=None)])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.GREEN and r["bose"] == 1, r


def test_a_line_that_could_not_set_the_wideband_profile_is_unknown_not_green(tmp_path):
    """The bridge reads linked and flowing in any card profile, so the row's own cause decides.

    2026-12-21 10:41Z: lines played on the Bose while the card had no A2DP endpoint and the
    Bose mic was silent; a healthy bridge reading would have called that GREEN.
    """
    row = _row(NOW - 60)
    row["profile_why"] = "card profile not set rc=1: 'Failure: No such entity'"
    site = _site(tmp_path, rows=[row])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN, r
    assert "wideband profile was not set" in r["why"] and "No such entity" in r["why"]


def test_the_newest_failed_line_is_red_even_after_an_older_success(tmp_path):
    failed = _row(NOW - 10, kind="spoken-failed", target="note3")
    failed["note3_why"] = "adb push failed: adb: device not found"
    site = _site(tmp_path, rows=[_row(NOW - 30), failed])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.RED, r
    assert "did not play" in r["why"] and "spoken-failed" in r["why"]
    assert "adb: device not found" in r["why"]


def test_a_failed_ack_is_red_not_a_quiet_room(tmp_path):
    site = _site(tmp_path, rows=[_row(NOW - 10, kind="ack-failed", target="bose")])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.RED, r
    assert "ack-failed on bose" in r["why"]


def test_a_failure_stays_red_after_its_row_ages_past_the_window(tmp_path):
    """A failed line at 20:03 is still a broken mouth at 20:25, not a quiet room."""
    failed = _row(NOW - hm.WINDOW_S - 600, kind="ack-failed", target="note3")
    failed["note3_why"] = "adb push failed rc=1: adb: device not found"
    site = _site(tmp_path, rows=[failed])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.RED, r
    assert "ack-failed on note3" in r["why"]
    assert "25 min ago" in r["why"]
    assert "adb push failed" in r["why"]


def test_a_newer_played_line_clears_an_earlier_failure(tmp_path):
    failed = _row(NOW - hm.WINDOW_S - 600, kind="ack-failed", target="note3")
    site = _site(tmp_path, rows=[failed, _row(NOW - 30)])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.GREEN, r


def test_only_untagged_rows_are_no_line(tmp_path):
    """With no tagged line in the window there is nothing to judge: UNKNOWN, never RED."""
    site = _site(tmp_path, rows=[_row(NOW - 30, target=None), _row(NOW - 10, target=None)])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN and "no line spoken" in r["why"]


def test_a_quiet_window_names_the_last_line_and_target(tmp_path):
    """Quiet is not dead: the reason says when and where a line last played, so a reader can
    tell a silent evening from a mouth that has never worked."""
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120, target="bose")])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN
    assert "no line spoken in the last 15 min" in r["why"]
    assert "on the speaker" in r["why"] and "17 min ago" in r["why"], r["why"]
    assert time.strftime("%H:%MZ", time.gmtime(NOW - hm.WINDOW_S - 120)) in r["why"]


def test_a_quiet_window_keeps_the_last_lines_wideband_profile_failure(tmp_path):
    """The in-window reading names the profile failure; after 15 min a quiet room must not hide it.

    2027-01-01 06:15Z: a Bose line carried profile_why (card had no a2dp-sink profile, played
    on 8 kHz CVSD); at 06:31Z the check said only "quiet room, nothing to judge, not a fault".
    """
    row = _row(NOW - hm.WINDOW_S - 120, target="bose")
    row["profile_why"] = "card profile not set rc=1: Failure: No such entity"
    site = _site(tmp_path, rows=[row])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN
    assert "quiet room" in r["why"]
    assert "wideband-profile failure" in r["why"], r["why"]
    assert "No such entity" in r["why"]
    assert "narrowband" in r["why"]


def test_a_quiet_window_dates_a_last_line_from_an_earlier_day(tmp_path):
    """A line from yesterday must not read as this evening's clock time."""
    site = _site(tmp_path, rows=[_row(NOW - 26 * 3600, target="note3")])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN
    assert time.strftime("%b %d %H:%MZ", time.gmtime(NOW - 26 * 3600)) in r["why"]
    assert "Note3 fallback" in r["why"] and "26.0 h ago" in r["why"], r["why"]


def test_a_quiet_window_with_no_retained_line_says_so(tmp_path):
    site = _site(tmp_path, rows=[])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN and "no line in the retained log" in r["why"]


def _talk(site, rows):
    """Write transcript rows in the listener's own shape: ``epoch`` is the time, ``t`` is text."""
    day = time.strftime("%Y-%m-%d", time.gmtime(NOW))
    path = site / "private" / "text-around-us" / f"{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"epoch": t, "t": time.strftime("%H:%M:%S", time.gmtime(t)), "text": text}
            for t, text in rows]
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def test_room_talk_with_no_line_spoken_points_at_the_call_path(tmp_path):
    """A quiet room and an unheard answer are different: talk in the window means someone
    was heard and nothing was spoken back (2026-12-21: the call watcher was down from
    19:28Z and the note still said "quiet room, not a fault")."""
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120)])
    _talk(site, [(NOW - 90, "привет миша"), (NOW - 30, "ты здесь")])
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN
    assert "the room was heard" in r["why"] and "nothing was spoken back" in r["why"], r["why"]
    assert "quiet room" not in r["why"]
    # the newest row that calls Mishe is named; "ты здесь" after it is not a call
    assert time.strftime("%H:%MZ", time.gmtime(NOW - 90)) in r["why"]


def test_room_talk_older_than_the_window_is_a_quiet_room(tmp_path):
    site = _site(tmp_path)
    _talk(site, [(NOW - hm.WINDOW_S - 5, "старая фраза")])
    r = hm.measure(site, now=NOW)
    assert "quiet room" in r["why"] and "the room was heard" not in r["why"], r["why"]


def test_an_unreadable_transcript_stays_a_quiet_room(tmp_path):
    """A missing transcript is not evidence of talk: the note must not claim a call path fault."""
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120)])
    (site / "private" / "text-around-us" / f"{time.strftime('%Y-%m-%d', time.gmtime(NOW))}.jsonl").unlink(missing_ok=True)
    r = hm.measure(site, now=NOW)
    assert "quiet room" in r["why"], r["why"]

def test_noise_that_does_not_name_mishe_is_a_quiet_room(tmp_path):
    """The listener transcribes every sound: a row alone is not a call, so television or
    far-field noise in the window must not read as talk heard and unanswered (2026-12-21
    22:49Z: "амо" / "стин" turned the quiet note into a call-path fault)."""
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120)])
    _talk(site, [(NOW - 90, "амо"), (NOW - 30, "стин")])
    r = hm.measure(site, now=NOW)
    assert "quiet room" in r["why"] and "the room was heard" not in r["why"], r["why"]



def test_an_unreadable_responder_log_is_unknown(tmp_path):
    site = _site(tmp_path)
    (site / hm.RESPONDER).unlink()
    assert hm.measure(site, now=NOW)["verdict"] == hm.UNKNOWN


def _unknown_verdict_site(tmp_path, rows):
    site = _site(tmp_path, rows=rows)
    (site / "signals" / "gbt-speaker-usage.json").write_text(
        json.dumps({"value": None, "state": "UNKNOWN",
                    "reason": "the player's links cannot be read"}),
        encoding="utf-8")
    return site


def test_a_line_while_the_speaker_verdict_is_unknown_stays_unknown(tmp_path):
    """A fresh UNKNOWN speaker reading is not evidence that the speaker is down."""
    for target in ("bose", "note3"):
        site = _unknown_verdict_site(tmp_path / target, [_row(NOW - 60, target=target)])
        r = hm.measure(site, now=NOW)
        assert r["verdict"] == hm.UNKNOWN, (target, r)
        assert "no verdict" in r["why"] and "links cannot be read" in r["why"]


def test_exit_codes_and_the_signal_reading(tmp_path, monkeypatch):
    import time
    site = _site(tmp_path, speaker="RED", rows=[_row(time.time() - 60, target="note3")])
    seen = site / "signals" / "gbt-speaker-usage.seen"
    os.utime(seen, (time.time(), time.time()))
    monkeypatch.setenv("MISHE_SEED_HOME", str(site))
    published = []
    monkeypatch.setattr(hm, "publish", lambda home, reading, detail: published.append((reading["verdict"], detail)))
    assert hm.main(["--home", str(site)]) == hm.RED
    assert published and published[0][0] == hm.RED


def test_a_quiet_run_does_not_mint_a_new_edge_when_only_the_age_changes(tmp_path):
    """Quiet repeats are not an edge: the cause lives in the text, the number in the age.

    Live 2026-12-19: household-mouth UNKNOWN rewrote its signal and woke senses every 5-min
    run once the reason carried "N min ago" (and the check's unprefixed reason alternated with
    the runner's printed line). Both writers now store the printed line and compare numbers as
    non-cause, so the quiet period is one edge and no wake.
    """
    site = _site(tmp_path)
    first_why = "no line spoken in the last 15 min (last at 20:50Z on the speaker, 26 min ago)"
    hm.publish(site, {"verdict": hm.UNKNOWN, "why": first_why}, first_why)
    first = json.loads((site / "signals" / "household-mouth.json").read_text(encoding="utf-8"))
    assert first["state"] == "UNKNOWN"
    assert first["reason"] == f"UNKNOWN household-mouth: {first_why}"

    later_why = "no line spoken in the last 15 min (last at 20:50Z on the speaker, 37 min ago)"
    hm.publish(site, {"verdict": hm.UNKNOWN, "why": later_why}, later_why)
    second = json.loads((site / "signals" / "household-mouth.json").read_text(encoding="utf-8"))
    assert second["rev"] == first["rev"] and second["reason"] == first["reason"]

    changed_why = "no line spoken in the last 15 min (no line in the retained log)"
    hm.publish(site, {"verdict": hm.UNKNOWN, "why": changed_why}, changed_why)
    third = json.loads((site / "signals" / "household-mouth.json").read_text(encoding="utf-8"))
    assert third["rev"] == first["rev"] + 1
    assert third["reason"] == f"UNKNOWN household-mouth: {changed_why}"


def test_a_quiet_publish_keeps_the_duty_reoffer(tmp_path):
    """Live 2026-12-20: publish() re-registered the signal without the duty's reoffer, so the
    ignored quiet UNKNOWN's known disposition had no recheck wake (signal-coverage
    unserveable-disposition). A refresh without reoffer must keep the registered one."""
    from mishe_tauftauf import signal_store

    site = _site(tmp_path)
    signal_store.register(site, "household-mouth", max_age=1200, subscribers=["speaker"],
                          reoffer=3600, wake_on="state")
    why = "no line spoken in the last 15 min (no line in the retained log)"
    hm.publish(site, {"verdict": hm.UNKNOWN, "why": why}, why)
    entry = json.loads((site / "signals" / "registry.json").read_text(encoding="utf-8"))["household-mouth"]
    assert entry["reoffer"] == 3600


def test_heard_call_that_reached_the_speaker_mind_is_not_a_call_path_fault(tmp_path):
    """2026-12-31 19:25:37Z: the call watcher woke the speaker mind for the call row and the
    mind chose no line. The reason must say the call reached the mind, not blame the path."""
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120)])
    _talk(site, [(NOW - 90, "это миша"), (NOW - 30, "ладно")])
    log = site / "spatial" / "work" / "household" / "call-watcher.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('no ack: ack disabled by no-ack.flag\n'
                   + json.dumps({"t": NOW - 90, "action": "wake-speaker", "ack": False,
                                 "entry": "318641", "rows": 1}) + "\n", encoding="utf-8")
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN
    assert "reached the speaker mind" in r["why"] and "318641" in r["why"], r["why"]
    assert "no line yet" in r["why"], r["why"]
    assert "check the call path" not in r["why"]


def test_recent_woken_call_is_not_yet_a_silence_choice(tmp_path):
    """A reply takes minutes: 2026-12-31 four answered calls replied at 354-361 s after the
    call. Inside REPLY_GRACE_S the note must say 'no line yet', not claim a chosen silence."""
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120)])
    _talk(site, [(NOW - 90, "это миша")])
    log = site / "spatial" / "work" / "household" / "call-watcher.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"t": NOW - 90, "action": "wake-speaker", "ack": False,
                               "entry": "318654", "rows": 14}) + "\n", encoding="utf-8")
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN
    assert "no line yet" in r["why"] and "not a fault yet" in r["why"], r["why"]
    assert "mind's choice" not in r["why"], r["why"]


def test_heard_call_without_a_wake_still_points_at_the_call_path(tmp_path):
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120)])
    _talk(site, [(NOW - 90, "привет миша")])
    r = hm.measure(site, now=NOW)
    assert "check the call path" in r["why"], r["why"]


def test_heard_call_the_watcher_judged_silent_is_a_decision_not_a_path_fault(tmp_path):
    """2027-01-01 14:18:48Z: the room named Mishe, the call watcher logged silent/nothing for
    that row on the next chained pass, and no wake-speaker row exists. The reason must name
    the judged silence, stay UNKNOWN (never GREEN), and not blame the call path."""
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120)])
    _talk(site, [(NOW - 90, "это про мишу разговор")])
    log = site / "spatial" / "work" / "household" / "call-watcher.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"t": NOW - 90, "action": "silent", "intent": "nothing"}) + "\n",
                   encoding="utf-8")
    r = hm.measure(site, now=NOW)
    assert r["verdict"] == hm.UNKNOWN
    assert "chose no line" in r["why"] and "intent nothing" in r["why"], r["why"]
    assert "check the call path" not in r["why"]


def test_a_silent_row_for_another_call_does_not_explain_this_heard_call(tmp_path):
    """The reverted attempt matched a silent row from 14:11:34Z to the 14:18 call. A silent
    decision is keyed by the call's own epoch, so another call's row must not clear the
    call-path reading."""
    site = _site(tmp_path, rows=[_row(NOW - hm.WINDOW_S - 120)])
    _talk(site, [(NOW - 90, "это миша")])
    log = site / "spatial" / "work" / "household" / "call-watcher.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"t": NOW - 400, "action": "silent", "intent": "nothing"}) + "\n",
                   encoding="utf-8")
    r = hm.measure(site, now=NOW)
    assert "check the call path" in r["why"], r["why"]

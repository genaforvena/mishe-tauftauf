"""Continuous listener machinery for tools/audio_listener.py (no devices, no models, no site data)."""
import json
import os
import queue
import shutil
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import audio_hint as ah  # noqa: E402
import audio_listener as al  # noqa: E402
import pytest  # noqa: E402

BPS = al.BPS


@pytest.fixture(autouse=True)
def no_real_gigaam(monkeypatch):
    """Tests never start the host's model; each GigaAM test says what it answers."""
    monkeypatch.setattr(al.GIGAAM, "transcribe", lambda wav: None)
    # The GigaAM double above answers None, which sends the real transcribe_segment to
    # whisper (a 120 s subprocess). A test that reaches it has not said what the
    # transcriber answers, and on a loaded host it flakes as a UNKNOWN row
    # (2026-12-22 delivery edf7898c). Fail loudly instead; patch al.transcribe_segment.
    monkeypatch.setattr(ah, "transcribe", lambda *a, **k: pytest.fail(
        "test reached the real whisper transcriber; patch al.transcribe_segment"))


def chunk(seconds=1):
    return b"\x01\x00" * (ah.RATE * seconds)


def vocab():
    return {
        "prompt": "x",
        "hint_words": {ah.tok(w) for w in ["mishe", "миша"]},
        "stop_words": [ah.tok("стоп")],
        "stop_phrases": [tuple(ah.tokens("stop listening"))],
    }


def test_segmenter_has_no_gap_and_one_second_overlap():
    seg = al.Segmenter()
    segs = []
    for i in range(30):
        segs += seg.feed(chunk(), float(i))
    # first segment: 8 new seconds (at second 8); then 7 new seconds at 15, 22, 29
    assert [round(s.new_s) for s in segs] == [8, 7, 7, 7]
    assert all(len(s.pcm) == al.SEG_S * BPS for s in segs)
    # new spans add up to the stream length minus the 1 s still incomplete: contiguous, no gap
    assert sum(s.new_s for s in segs) == 29


def test_queue_drops_oldest_and_counts():
    ledger = al.Ledger()
    q = queue.Queue(maxsize=2)
    for name in ["a", "b", "c", "d", "e"]:
        al.offer(q, name, ledger)
    assert ledger.drops == 3
    assert [q.get_nowait(), q.get_nowait()] == ["d", "e"]


def test_coverage_is_analysed_over_wall_and_reads_red_under_50():
    ledger = al.Ledger()
    ledger.add("wall", 700.0)
    ledger.add("captured", 700.0)
    ledger.add("analysed", 300.0)  # 0.429
    doc = al.status_doc(ledger, "LISTENING")
    assert doc["coverage"] == 0.429 and doc["coverage_state"] == "RED"
    ledger.add("analysed", 200.0)  # 0.714
    assert al.status_doc(ledger, "LISTENING")["coverage_state"] == "GREEN"


def test_status_doc_splits_captured_seconds_by_source():
    """A source decision is priced from the status: FIFO hold against camera run."""
    ledger = al.Ledger()
    ledger.add("wall", 700.0)
    ledger.add("captured", 700.0)
    ledger.add("captured_fifo", 400.0)
    ledger.add("captured_camera", 300.0)
    doc = al.status_doc(ledger, "LISTENING")
    assert doc["captured_fifo_s"] == 400.0 and doc["captured_camera_s"] == 300.0
    assert al.status_doc(al.Ledger(), "LISTENING")["captured_fifo_s"] == 0.0


def test_status_doc_records_suspend_cause_and_splits_paused_seconds():
    ledger = al.Ledger()
    ledger.add("wall", 700.0)
    ledger.add("suspended", 180.0)
    ledger.add("suspended_stop", 60.0)
    ledger.add("suspended_speaking", 120.0)
    doc = al.status_doc(ledger, "SUSPENDED", cause="speaking")
    assert doc["suspend_cause"] == "speaking"
    assert doc["suspended_s"] == 180.0
    assert doc["suspended_stop_s"] == 60.0 and doc["suspended_speaking_s"] == 120.0
    assert al.status_doc(ledger, "LISTENING", cause="speaking")["suspend_cause"] is None


def test_heartbeat_reading_is_green_red_or_unknown_never_green_when_stale():
    now = 1_000_000.0
    fresh = {"t": now - 10, "state": "LISTENING", "coverage_state": "GREEN", "coverage": 0.9}
    assert al.reading(fresh, now) == ("GREEN", "coverage 0.9")
    low = dict(fresh, coverage_state="RED", coverage=0.3)
    assert al.reading(low, now)[0] == "RED"
    assert al.reading(dict(fresh, t=now - 500), now)[0] == "UNKNOWN"  # stale
    assert al.reading(None, now)[0] == "UNKNOWN"  # missing
    assert al.reading(dict(fresh, state="RESTARTING"), now)[0] == "UNKNOWN"
    assert al.reading(dict(fresh, state="RESTARTING"), now)[1] == "listener state RESTARTING"
    # The restart count and arecord error are what tell a 2 s retry from a crash loop.
    assert al.reading(dict(fresh, state="RESTARTING", restarts=12, capture_error="arecord: device busy"), now) == (
        "UNKNOWN", "listener state RESTARTING (12 restarts since start; capture error: arecord: device busy)")
    assert al.reading(dict(fresh, state="SUSPENDED"), now)[0] == "UNKNOWN"
    assert al.reading(dict(fresh, state="SUSPENDED", suspend_cause="household_stop"), now) == (
        "UNKNOWN", "suspended by a household stop: not observed")
    # A speaking-lock snapshot is Mishe's own voice, not a missing observation: coverage stands.
    assert al.reading(dict(fresh, state="SUSPENDED", suspend_cause="speaking"), now) == ("GREEN", "coverage 0.9")
    assert al.reading(dict(fresh, state="STOPPED"), now)[0] == "UNKNOWN"
    assert al.reading(dict(fresh, coverage_state="WARMING", coverage=None), now)[0] == "UNKNOWN"
    # Status written before the cause split names the suspension without blaming a stop.
    legacy = dict(fresh, state="SUSPENDED")
    assert al.reading(legacy, now) == ("UNKNOWN", "suspended: not observed")


def test_warming_reason_names_the_suspension_and_what_is_still_needed():
    now = 1_000_000.0
    doc = {"t": now - 10, "state": "LISTENING", "coverage_state": "WARMING", "coverage": None,
           "suspended_s": 3050.1, "suspended_stop_s": 3050.1, "suspended_speaking_s": 0.0,
           "warming_need_s": 48.7}
    value, why = al.reading(doc, now)
    assert value == "UNKNOWN"
    assert "51 min of the hour suspended by a household stop" in why and "49 s more listening needed" in why
    # Counterexample: a slow restart (no suspension) must not claim a stop.
    _, why = al.reading(dict(doc, suspended_s=0.0, suspended_stop_s=0.0), now)
    assert "suspended" not in why and "49 s more listening needed" in why
    # Speaking pauses are named separately, never as a household stop.
    _, why = al.reading(dict(doc, suspended_s=1800.0, suspended_stop_s=0.0, suspended_speaking_s=1800.0), now)
    assert "30 min of the hour paused while Mishe spoke" in why and "household stop" not in why
    # An old status without the fields keeps the plain reason.
    _, why = al.reading({"t": now - 10, "state": "LISTENING", "coverage_state": "WARMING"}, now)
    assert why == "warming up: coverage not yet measured"
    # GREEN and RED carry the same clause: a high coverage over a mostly suspended hour is not a full hour.
    green = {"t": now - 10, "state": "LISTENING", "coverage_state": "GREEN", "coverage": 0.992,
             "suspended_s": 2620.1, "suspended_stop_s": 2620.1, "suspended_speaking_s": 0.0}
    assert al.reading(green, now) == ("GREEN", "coverage 0.992 (44 min of the hour suspended by a household stop)")
    _, why = al.reading(dict(green, coverage_state="RED", coverage=0.3), now)
    assert why == "coverage 0.3 under 0.5 (44 min of the hour suspended by a household stop)"
    # A short suspension (under a minute) is noise and stays out.
    _, why = al.reading(dict(green, suspended_s=12.0, suspended_stop_s=12.0), now)
    assert why == "coverage 0.992"
    # WARMING keeps the verdict UNKNOWN but no longer hides yield or a stale release: the
    # ~10 min after a restart must not be blind to a silent transcriber or wrong-release bytes.
    warm = dict(doc, suspended_s=0.0, suspended_stop_s=0.0, text_share_passed=0.0, loud_1h=3, text_loud_1h=0,
                very_loud_1h=2, text_very_loud_1h=0, code_state="stale",
                code_release="384e1559e349", pin_release="abc123456789")
    value, why = al.reading(dict(warm, started_s_ago=372), now)
    assert value == "UNKNOWN"
    assert why == ("warming up: 49 s more listening needed"
                   "; 0% of the segments transcribed returned text"
                   "; text in 0 of 3 loud (RMS>=800) segments"
                   "; running code 384e1559e for 6 min while the pin is abc123456 - this process keeps its started release")
    # Below VERY_LOUD_MIN_N the subclause is noise (2026-12-14 22Z: 0 of 1 at night); at scale it returns.
    assert "very loud" not in why
    _, why_big = al.reading(dict(warm, loud_1h=72, very_loud_1h=65, started_s_ago=372), now)
    assert "including 0 of 65 very loud (RMS>=3400)" in why_big


def test_reading_names_transcriber_yield_beside_green_coverage():
    now = 1_000_000.0
    doc = {"t": now - 10, "state": "LISTENING", "coverage_state": "GREEN", "coverage": 0.994,
           "text_share_passed": 0.032}
    # Counterexample from 2026-12-14: near-perfect coverage and almost no text. GREEN stays GREEN
    # (the listener did hear the hour), but the line must not read as if speech was recognised.
    assert al.reading(doc, now) == ("GREEN", "coverage 0.994; 3% of the segments transcribed returned text")
    # RED and a suspension keep the clauses in a fixed order.
    red = dict(doc, coverage_state="RED", coverage=0.3, suspended_s=2620.1,
               suspended_stop_s=2620.1, suspended_speaking_s=0.0)
    assert al.reading(red, now) == (
        "RED", "coverage 0.3 under 0.5 (44 min of the hour suspended by a household stop)"
        "; 3% of the segments transcribed returned text")
    # An old status without the field keeps the plain reason; no share is not 0%.
    assert al.reading(dict(doc, text_share_passed=None), now) == ("GREEN", "coverage 0.994")
    # Loud denominator: 0% over 185 passed with only 7 loud is a quiet room, not a verdict.
    loud = dict(doc, text_share_passed=0.0, loud_1h=7, text_loud_1h=0)
    assert al.reading(loud, now) == (
        "GREEN", "coverage 0.994; 0% of the segments transcribed returned text"
        "; text in 0 of 7 loud (RMS>=800) segments")
    # Very loud is a subset of loud: a sustained >=3400 stretch (2026-12-14 19h, 0/65 in
    # the hour) must not read as 65 loud segments failing the transcriber.
    very = dict(loud, loud_1h=72, text_loud_1h=0, very_loud_1h=65, text_very_loud_1h=0)
    assert al.reading(very, now)[1].endswith(
        "; text in 0 of 72 loud (RMS>=800) segments, including 0 of 65 very loud (RMS>=3400)")
    assert al.reading(dict(very, very_loud_1h=0, text_very_loud_1h=0), now)[1].endswith(
        "; text in 0 of 72 loud (RMS>=800) segments")  # zero very-loud adds nothing
    assert al.reading(dict(very, very_loud_1h=9, text_very_loud_1h=0), now)[1].endswith(
        "; text in 0 of 72 loud (RMS>=800) segments")  # below VERY_LOUD_MIN_N adds nothing: 0 of 1 at night is noise


def test_a_digitally_silent_source_reads_unknown_not_green():
    """2026-12-21: the Bose mic delivered RMS 4-8 for 2.5 h while coverage stayed GREEN."""
    now = 1_000_000.0
    doc = {"t": now - 10, "state": "LISTENING", "coverage_state": "GREEN", "coverage": 0.99,
           "silent_s": 3500.0, "room_s": 0.0, "silent_share": 0.99}
    value, why = al.reading(doc, now)
    assert value == "UNKNOWN"
    assert "no room sound in 3500 s of captured audio (99% of captured)" in why
    assert "the microphone source is silent, not the room" in why
    # Counterexample: one segment with room sound means the source hears, so the share alone
    # is not the evidence - the room sum is.
    assert al.reading(dict(doc, room_s=7.0), now) == ("GREEN", "coverage 0.99")
    # A short silent stretch is not a verdict, and a status without the fields is UNKNOWN
    # evidence, not silence.
    assert al.reading(dict(doc, silent_s=30.0), now)[0] == "GREEN"
    assert al.reading({"t": now - 10, "state": "LISTENING", "coverage_state": "GREEN",
                       "coverage": 0.99}, now) == ("GREEN", "coverage 0.99")


def test_process_counts_silence_level_segments_apart_from_room_sound(monkeypatch, tmp_path):
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "gate_wav", lambda p: "DROP energy: silence")
    ledger = al.Ledger()
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "")
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (al.SILENT_RMS_MAX, 8 * ah.RATE))
    al.process(seg, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (al.SILENT_RMS_MAX + 1, 8 * ah.RATE))
    al.process(seg, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    s = ledger.summary()
    assert (s["silent"], s["room"]) == (7.0, 7.0)
    level = al.Ledger()
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (al.LOW_LEVEL_RMS_MAX, 8 * ah.RATE))
    al.process(seg, level, tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert (level.summary()["room"], level.summary()["level"]) == (7.0, 7.0)


def test_a_source_stuck_at_floor_level_reads_unknown_not_green():
    """2026-12-22: the Bose HFP mic read RMS 20-180 against the camera's 400-800 in one room."""
    now = 1_000_000.0
    doc = {"t": now - 10, "state": "LISTENING", "coverage_state": "GREEN", "coverage": 0.99,
           "silent_s": 0.0, "room_s": 600.0, "level_s": 600.0}
    value, why = al.reading(doc, now)
    assert value == "UNKNOWN"
    assert "600 s of captured audio stayed at or below RMS 200" in why
    # The share decides: a single loud segment does not clear a low hour, a mostly audible
    # hour does.
    assert al.reading(dict(doc, room_s=607.0), now)[0] == "UNKNOWN"
    assert al.reading(dict(doc, room_s=600.0, level_s=120.0), now)[0] == "GREEN"
    # A short stretch is not a verdict, and a status without level_s is UNKNOWN evidence.
    assert al.reading(dict(doc, level_s=30.0), now)[0] == "GREEN"
    assert al.reading({k: v for k, v in doc.items() if k != "level_s"}, now)[0] == "GREEN"


def test_camera_quiet_night_floor_does_not_read_like_a_dead_source():
    """2026-12-26 00:15Z: camera fallback at night read 2975/3598 s <= RMS 200 and went UNKNOWN.

    The camera's own quiet-night floor is 150-220, so the 200 FIFO threshold names a sleeping
    room a dead source; the camera floor gate is 120, below its observed normal floor.
    """
    now = 1_000_000.0
    base = {"t": now - 10, "state": "LISTENING", "coverage_state": "GREEN", "coverage": 1.0,
            "silent_s": 0.0, "room_s": 3598.0, "level_s": 2975.0,
            "room_fifo_s": 0.0, "level_fifo_s": 0.0,
            "room_camera_s": 3598.0, "level_camera_s": 0.0}
    assert al.reading(base, now) == ("GREEN", "coverage 1.0")
    # A camera floor collapse below its observed normal floor stays UNKNOWN.
    collapse = dict(base, room_camera_s=600.0, level_camera_s=600.0)
    value, why = al.reading(collapse, now)
    assert value == "UNKNOWN"
    assert "600 s of camera capture stayed at or below RMS 120" in why
    # The FIFO dead-mic check keeps its RMS 200 floor while the camera audio is fine.
    fifo = dict(base, room_fifo_s=600.0, level_fifo_s=600.0)
    value, why = al.reading(fifo, now)
    assert value == "UNKNOWN"
    assert "600 s of captured audio stayed at or below RMS 200" in why
    # Each source is judged on its own share and floor.
    assert al.reading(dict(fifo, level_fifo_s=100.0), now)[0] == "GREEN"
    assert al.reading(dict(base, room_fifo_s=600.0, level_fifo_s=600.0,
                           room_camera_s=600.0, level_camera_s=0.0), now)[0] == "UNKNOWN"


def test_process_tracks_floor_level_per_source(monkeypatch, tmp_path):
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "gate_wav", lambda p: "DROP energy: silence")
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "")
    cam_dev = "plughw:CARD=Camera,DEV=0"
    fifo = "/home/x/capture.fifo"
    pcm = b"\0" * (al.SEG_S * al.BPS)
    # Camera quiet-night floor 180: room_camera counts, level_camera (RMS 120) does not.
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (180.0, 8 * ah.RATE))
    cam = al.Segment(time.time(), pcm, 7.0, cam_dev)
    l1 = al.Ledger()
    al.process(cam, l1, tmp_path, vocab(), "livingroom", cam_dev, fifo)
    s = l1.summary()
    assert (s["room_camera"], s["level_camera"], s["level"]) == (7.0, 0.0, 7.0)
    # Camera collapsed to 100: level_camera counts.
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (100.0, 8 * ah.RATE))
    l2 = al.Ledger()
    al.process(cam, l2, tmp_path, vocab(), "livingroom", cam_dev, fifo)
    s = l2.summary()
    assert (s["room_camera"], s["level_camera"]) == (7.0, 7.0)
    # FIFO at 150: level_fifo counts (<= RMS 200), not the camera counters.
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (150.0, 8 * ah.RATE))
    fseg = al.Segment(time.time(), pcm, 7.0, fifo)
    l3 = al.Ledger()
    al.process(fseg, l3, tmp_path, vocab(), "livingroom", cam_dev, fifo)
    s = l3.summary()
    assert (s["room_fifo"], s["level_fifo"], s["room_camera"], s["level_camera"]) == (
        7.0, 7.0, 0.0, 0.0)


def test_code_state_separates_a_pin_move_from_a_stale_process(tmp_path, monkeypatch):
    now = 1_000_000.0
    assert al.code_state(tmp_path, now - 5000, now)["code_state"] == "unknown"  # no pin: no claim
    release = tmp_path / "releases" / "newer"
    (release / "tools").mkdir(parents=True)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "current").symlink_to(release)
    here = Path(__file__).resolve()
    monkeypatch.setattr(al, "site_root", lambda: here.parents[1])  # this checkout is not under releases
    assert al.loaded_release() is None
    assert al.code_state(tmp_path, now - 5000, now) == {
        "code_release": None, "pin_release": "newer", "code_state": "unknown", "started_s_ago": 5000}
    # A pin that just moved is a restart in progress; past CODE_STALE_S the mismatch is named.
    # The process keeps the release it started from: loaded_release reads the path as imported,
    # so moving runtime/current under a running process must not rename it (2026-12-14: the
    # listener reported code_state current while its status lacked the very_loud clause).
    site = tmp_path
    monkeypatch.setattr(al, "site_root", lambda: site)
    monkeypatch.setattr(al, "LOADED_FILE", site / "releases" / "older" / "tools" / "audio_listener.py")
    assert al.loaded_release() == "older"
    assert al.code_state(site, now - 30, now) == {
        "code_release": "older", "pin_release": "newer", "code_state": "moved", "started_s_ago": 30}
    # The release is fixed when the process loads: a symlink followed later must not rename it.
    # Reproduces 2026-12-19: runtime/current moved under a process loaded from the older release.
    old_rel, new_rel = site / "releases" / "older", site / "releases" / "newer"
    (old_rel / "tools").mkdir(parents=True)
    (old_rel / "tools" / "audio_listener.py").write_text("")
    (site / "runtime" / "current").unlink()
    (site / "runtime" / "current").symlink_to(old_rel)
    loaded = (site / "runtime" / "current" / "tools" / "audio_listener.py").resolve()
    monkeypatch.setattr(al, "LOADED_FILE", loaded)
    (site / "runtime" / "current").unlink()
    (site / "runtime" / "current").symlink_to(new_rel)
    assert al.loaded_release() == "older"
    assert al.code_state(site, now - 30, now)["code_release"] == "older"
    monkeypatch.setattr(al, "loaded_release", lambda: "older")
    assert al.code_state(tmp_path, now - 30, now)["code_state"] == "moved"
    assert al.code_state(tmp_path, now - al.CODE_STALE_S, now)["code_state"] == "stale"
    monkeypatch.setattr(al, "pinned_release", lambda site: "older")
    assert al.code_state(tmp_path, now - 7200, now)["code_state"] == "current"


def test_code_state_is_current_when_the_pinned_copy_is_byte_identical(tmp_path, monkeypatch):
    """The reload check and the status agree: a pin the process will not reload from is not stale.

    Reproduces 2026-12-20: a promotion that left tools/audio_listener.py unchanged moved the
    pin, pin_reload_due said no reload, and code_state still read stale after ten minutes, so
    the household line told the operator to restart a process running the same bytes.
    """
    now = 1_000_000.0
    site = tmp_path
    old_rel, new_rel = site / "releases" / "older", site / "releases" / "newer"
    for rel in (old_rel, new_rel):
        (rel / "tools").mkdir(parents=True)
        (rel / "tools" / "audio_listener.py").write_text("same")
    (site / "runtime").mkdir()
    (site / "runtime" / "current").symlink_to(new_rel)
    monkeypatch.setattr(al, "site_root", lambda: site)
    monkeypatch.setattr(al, "LOADED_FILE", old_rel / "tools" / "audio_listener.py")
    assert al.code_state(site, now - 7200, now)["code_state"] == "current"
    assert al.pin_reload_due(site) is None  # the one answer both read
    # Different bytes are a real supersession: stale past the window, reload due.
    (new_rel / "tools" / "audio_listener.py").write_text("new")
    assert al.code_state(site, now - 7200, now)["code_state"] == "stale"
    assert al.pin_reload_due(site) is not None
    # An unreadable pinned copy is no evidence for either: the aged mismatch stays named.
    (new_rel / "tools" / "audio_listener.py").unlink()
    assert al.code_state(site, now - 7200, now)["code_state"] == "stale"
    assert al.pin_reload_due(site) is None


def test_reclaimed_loaded_release_still_compares_and_reloads_on_new_bytes(tmp_path, monkeypatch):
    """The loaded release worktree can be reclaimed while the listener still runs from it.

    Reproduces 2026-12-20: pid 2270764 ran from releases/b774c3ca1 after retention removed
    that directory; same_loaded_bytes hit OSError, returned None, and pin_reload_due read
    that as no evidence forever, so the listener could never follow a later pin with new
    bytes (and code_state read stale even when the pin's copy was byte-identical).
    """
    now = 1_000_000.0
    site = tmp_path
    old_rel, new_rel = site / "releases" / "older", site / "releases" / "newer"
    for rel in (old_rel, new_rel):
        (rel / "tools").mkdir(parents=True)
        (rel / "tools" / "audio_listener.py").write_text("old")
    (site / "runtime").mkdir()
    (site / "runtime" / "current").symlink_to(new_rel)
    loaded = old_rel / "tools" / "audio_listener.py"
    monkeypatch.setattr(al, "site_root", lambda: site)
    monkeypatch.setattr(al, "LOADED_FILE", loaded)
    monkeypatch.setattr(al, "LOADED_BYTES", loaded.read_bytes())
    shutil.rmtree(old_rel)
    assert not loaded.exists()
    assert al.loaded_release() == "older"
    # Same bytes under the pin: the reclaimed directory does not make the process stale.
    assert al.same_loaded_bytes(site) is True
    assert al.code_state(site, now - 7200, now)["code_state"] == "current"
    assert al.pin_reload_due(site) is None
    # Different bytes under the pin: the process must still follow the pin.
    (new_rel / "tools" / "audio_listener.py").write_text("new")
    assert al.same_loaded_bytes(site) is False
    assert al.code_state(site, now - 7200, now)["code_state"] == "stale"
    assert al.pin_reload_due(site) == site / "runtime" / "current" / "tools" / "audio_listener.py"
    # No import copy (unreadable at launch) and the old file gone: no evidence, no reload.
    monkeypatch.setattr(al, "LOADED_BYTES", None)
    assert al.same_loaded_bytes(site) is None
    assert al.pin_reload_due(site) is None


def test_reading_names_stale_code_but_not_a_fresh_pin_move():
    now = 1_000_000.0
    base = {"t": now - 10, "state": "LISTENING", "coverage_state": "GREEN", "coverage": 0.99}
    stale = dict(base, code_state="stale", code_release="384e1559e349", pin_release="abc12345678",
                 started_s_ago=7200)
    value, why = al.reading(stale, now)
    assert value == "GREEN"
    assert "running code 384e1559e for 120 min while the pin is abc123456" in why
    # Counterexamples: a just-moved pin and an unknown code identity add nothing.
    assert al.reading(dict(stale, code_state="moved"), now) == ("GREEN", "coverage 0.99")
    assert al.reading(dict(stale, code_state="unknown"), now) == ("GREEN", "coverage 0.99")
    assert al.reading(base, now) == ("GREEN", "coverage 0.99")  # an old status predates the field


def test_status_doc_records_the_code_identity(tmp_path):
    ledger = al.Ledger()
    doc = al.status_doc(ledger, "LISTENING", site=tmp_path, started=1.0)
    assert set(doc) >= {"code_release", "pin_release", "code_state", "started_s_ago"}
    assert doc["code_state"] == "unknown"  # no pin under tmp_path: no claim


def test_pin_reload_only_when_the_pinned_copy_differs(tmp_path, monkeypatch):
    """A pin move with new bytes reloads; identical bytes, a checkout run or no pin do not."""
    site = tmp_path
    old_rel, new_rel = site / "releases" / "older", site / "releases" / "newer"
    for rel, text in ((old_rel, "old"), (new_rel, "new")):
        (rel / "tools").mkdir(parents=True)
        (rel / "tools" / "audio_listener.py").write_text(text)
    (site / "runtime").mkdir()
    (site / "runtime" / "current").symlink_to(new_rel)
    monkeypatch.setattr(al, "site_root", lambda: site)
    monkeypatch.setattr(al, "LOADED_FILE", old_rel / "tools" / "audio_listener.py")
    assert al.pin_reload_due(site) == site / "runtime" / "current" / "tools" / "audio_listener.py"
    # Same bytes under the new pin: an unchanged promotion is not a reload.
    (new_rel / "tools" / "audio_listener.py").write_text("old")
    assert al.pin_reload_due(site) is None
    # A checkout run is never moved onto the pin.
    monkeypatch.setattr(al, "loaded_release", lambda: None)
    assert al.pin_reload_due(site) is None
    # Running the pin itself: nothing to follow.
    monkeypatch.setattr(al, "loaded_release", lambda: "newer")
    assert al.pin_reload_due(site) is None


def test_helper_reload_follows_a_worker_only_pin_move(tmp_path, monkeypatch):
    """A pin that changed only the resident worker's file still reloads the listener.

    Reproduces 2026-12-22: THREADS 4 -> 2 was pinned while the resident GigaAM worker kept
    the old release's copy, because the reload compared only tools/audio_listener.py.
    """
    site = tmp_path
    old_rel, new_rel = site / "releases" / "older", site / "releases" / "newer"
    for rel in (old_rel, new_rel):
        (rel / "tools").mkdir(parents=True)
        (rel / "tools" / "audio_listener.py").write_text("same")
        (rel / "tools" / "gigaam_worker.py").write_text("THREADS = 4")
    (site / "runtime").mkdir()
    (site / "runtime" / "current").symlink_to(new_rel)
    monkeypatch.setattr(al, "site_root", lambda: site)
    monkeypatch.setattr(al, "LOADED_FILE", old_rel / "tools" / "audio_listener.py")
    monkeypatch.setattr(al, "LOADED_BYTES", b"same")
    # The listener's own script is identical under the pin: the old check says no reload.
    assert al.pin_reload_due(site) is None
    assert al.helper_reload_due(site) is False
    # The worker file changed under the pin: the worker already started is superseded.
    (new_rel / "tools" / "gigaam_worker.py").write_text("THREADS = 2")
    assert al.helper_reload_due(site) is True
    # A checkout run or a missing loaded copy is no evidence.
    monkeypatch.setattr(al, "loaded_release", lambda: None)
    assert al.helper_reload_due(site) is False
    monkeypatch.setattr(al, "loaded_release", lambda: "older")
    monkeypatch.setattr(al, "release_file_bytes", lambda path: None)
    assert al.helper_reload_due(site) is False


def test_capture_loop_flags_a_pin_reload_but_a_stop_stays_stopped(monkeypatch, tmp_path):
    monkeypatch.setattr(al, "start_arecord", lambda device, err: None)
    monkeypatch.setattr(al, "read_chunk", lambda proc, n=al.BPS, timeout=5.0: None)
    monkeypatch.setattr(al, "arecord_reason", lambda err: None)
    monkeypatch.setattr(al, "capture_gain", lambda: None)
    monkeypatch.setattr(al, "write_status", lambda site, doc: None)
    monkeypatch.setattr(al, "STATUS_EVERY", 0.0)  # every loop pass is a status tick
    stop = al.threading.Event()
    monkeypatch.setattr(stop, "wait", lambda seconds=None: stop.set() or False)  # a stop arrives
    monkeypatch.setattr(al, "pin_reload_due", lambda site: tmp_path / "pin")
    assert al.capture_loop(tmp_path, al.Ledger(), queue.Queue(), "plughw:0,0", stop) is True
    stop2 = al.threading.Event()
    monkeypatch.setattr(stop2, "wait", lambda seconds=None: stop2.set() or False)
    monkeypatch.setattr(al, "pin_reload_due", lambda site: None)
    assert al.capture_loop(tmp_path, al.Ledger(), queue.Queue(), "plughw:0,0", stop2) is False


def test_a_reload_keeps_the_coverage_window_when_the_pid_is_unchanged(tmp_path):
    """os.execv keeps the pid and the listening stream; the rolling hour must not restart."""
    ledger = al.Ledger()
    ledger.add("wall", 1200.0)
    ledger.add("captured", 1150.0)
    ledger.add("analysed", 1000.0)
    ledger.add("hint", 0.0, {"t": 1.0, "lang": "ru", "text": "миша"})
    ledger.drops, ledger.segments, ledger.restarts = 2, 150, 1
    al.save_ledger(tmp_path, ledger)
    restored = al.restore_ledger(tmp_path)  # same pid in this process
    doc = al.status_doc(restored, "LISTENING", site=tmp_path)
    assert doc["coverage_state"] == "GREEN"  # not UNKNOWN WARMING with 0 s observed
    assert doc["coverage"] == round(1000.0 / 1200.0, 3)
    assert doc["hints_1h"] == 1 and doc["last_hints"] == [{"t": 1.0, "lang": "ru", "text": "миша"}]
    assert (restored.drops, restored.segments, restored.restarts) == (2, 150, 1)


def test_a_saved_window_is_not_adopted_by_a_fresh_process_or_a_corrupt_file(tmp_path):
    ledger = al.Ledger()
    ledger.add("wall", 1200.0)
    al.save_ledger(tmp_path, ledger)
    path = al.ledger_path(tmp_path)
    snap = json.loads(path.read_text())
    snap["pid"] += 1  # another process (systemd restart, crash) wrote a fresh pid
    path.write_text(json.dumps(snap))
    assert al.restore_ledger(tmp_path).summary()["wall"] == 0.0
    path.write_text("not json")
    assert al.restore_ledger(tmp_path).summary()["wall"] == 0.0
    path.unlink()
    assert al.restore_ledger(tmp_path).summary()["wall"] == 0.0


def test_listen_saves_the_window_for_the_reloaded_copy_and_drops_it_after_a_stop(monkeypatch, tmp_path):
    docs = []
    reloading = {"on": True}

    def fake_loop(site, ledger, q, device, stop):
        if reloading["on"]:
            ledger.add("wall", 700.0)
            ledger.add("analysed", 650.0)
            ledger.add("captured", 680.0)
        return reloading["on"]

    monkeypatch.setattr(ah, "load_vocabulary", lambda site: {})
    monkeypatch.setattr(al, "capture_loop", fake_loop)
    monkeypatch.setattr(al, "pin_reload_due", lambda site: tmp_path / "pin" / "tools" / "audio_listener.py")
    monkeypatch.setattr(al.os, "chdir", lambda p: None)
    monkeypatch.setattr(al.os, "execv", lambda exe, argv: None)
    monkeypatch.setattr(al, "write_status", lambda site, doc: docs.append(doc))
    args = al.argparse.Namespace(device="plughw:0,0", room="livingroom", site=str(tmp_path))
    al.listen(args)
    saved = al.ledger_path(tmp_path)
    assert saved.exists()
    carried = al.restore_ledger(tmp_path)
    assert carried.summary()["wall"] == 700.0 and carried.summary()["analysed"] == 650.0
    # The next start (same pid here) carries the window into its status instead of warming.
    reloading["on"] = False
    al.listen(args)
    stopped = docs[-1]
    assert stopped["state"] == "STOPPED"
    assert stopped["wall_s"] == 700.0 and stopped["coverage_state"] == "GREEN"
    # A clean stop drops the file so a later process starts its own window.
    assert not saved.exists()


def test_listen_replays_its_arguments_onto_the_pinned_copy(monkeypatch, tmp_path):
    """The re-exec keeps the invocation: same device, room and site in the new process."""
    execed = []
    monkeypatch.setattr(ah, "load_vocabulary", lambda site: {})
    monkeypatch.setattr(al, "capture_loop", lambda *a: True)
    monkeypatch.setattr(al, "pin_reload_due", lambda site: tmp_path / "pin" / "tools" / "audio_listener.py")
    monkeypatch.setattr(al.os, "chdir", lambda p: execed.append(("chdir", str(p))))
    monkeypatch.setattr(al.os, "execv", lambda exe, argv: execed.append((exe, argv)))
    monkeypatch.setattr(al, "write_status", lambda site, doc: None)
    args = al.argparse.Namespace(device="plughw:0,0", room="livingroom", site=str(tmp_path))
    al.ARGV[:] = ["listen", "--device", "plughw:0,0", "--site", str(tmp_path)]
    assert al.listen(args) == 0
    target = tmp_path / "pin" / "tools" / "audio_listener.py"
    assert execed[0] == ("chdir", str(tmp_path / "pin"))
    assert execed[1][1] == [al.sys.executable, str(target), "listen", "--device", "plughw:0,0",
                           "--site", str(tmp_path)]



def test_restarting_capture_names_arecord_error_and_device():
    ledger = al.Ledger()
    ledger.device = "plughw:CARD=Camera,DEV=0"
    ledger.capture_error = "arecord: main:834: audio open error: No such file or directory"
    doc = al.status_doc(ledger, "RESTARTING")
    assert doc["state"] == "RESTARTING"
    assert doc["device"] == "plughw:CARD=Camera,DEV=0"
    assert doc["capture_error"].endswith("audio open error: No such file or directory")


def test_arecord_reason_keeps_the_last_nonempty_line():
    import io
    assert al.arecord_reason(io.BytesIO(b"warn: x\n\narecord: audio open error: No such file or directory\n")) \
        == "arecord: audio open error: No such file or directory"
    assert al.arecord_reason(io.BytesIO(b"")) is None
    assert al.arecord_reason(None) is None


def test_heartbeat_exit_codes(tmp_path, monkeypatch):
    import json
    import time as _t
    site = tmp_path
    (ah.out_dir(site) / al.STATUS_NAME).write_text(json.dumps(
        {"t": _t.time(), "state": "LISTENING", "coverage_state": "GREEN", "coverage": 0.8}))
    assert al.main(["heartbeat", "--site", str(site)]) == al.EXIT_GREEN
    (ah.out_dir(site) / al.STATUS_NAME).write_text(json.dumps(
        {"t": _t.time(), "state": "LISTENING", "coverage_state": "RED", "coverage": 0.2}))
    assert al.main(["heartbeat", "--site", str(site)]) == al.EXIT_RED
    (ah.out_dir(site) / al.STATUS_NAME).unlink()
    assert al.main(["heartbeat", "--site", str(site)]) == al.EXIT_UNKNOWN


def test_capture_gain_parses_amixer_and_reads_absent_as_none(monkeypatch):
    """The mic level is kept with its percent and dB; an unreadable card is None, not a guess."""
    out = ("Simple mixer control 'Mic',0\n"
           "  Capabilities: cvolume cvolume-joined cswitch cswitch-joined\n"
           "  Capture channels: Mono\n"
           "  Limits: Capture 0 - 8191\n"
           "  Mono: Capture 6552 [80%] [25.58dB] [on]\n")
    monkeypatch.setattr(al.subprocess, "run",
                        lambda *a, **k: al.subprocess.CompletedProcess(a, 0, stdout=out, stderr=""))
    assert al.capture_gain() == {"raw": 6552, "pct": 80, "db": 25.58, "on": True}
    monkeypatch.setattr(al.subprocess, "run",
                        lambda *a, **k: al.subprocess.CompletedProcess(a, 1, stdout="", stderr="no card"))
    assert al.capture_gain() is None


def test_status_doc_names_the_capture_gain_beside_the_coverage():
    ledger = al.Ledger()
    ledger.add("wall", 700.0)
    ledger.add("analysed", 700.0)
    assert al.status_doc(ledger, "LISTENING")["capture_gain"] is None
    ledger.gain = {"raw": 6552, "pct": 80, "db": 25.58, "on": True}
    assert al.status_doc(ledger, "LISTENING")["capture_gain"]["pct"] == 80


def test_status_doc_reports_text_share_beside_green_coverage():
    """Coverage counts a NO_SPEECH segment as analysed, so GREEN can hide a silent transcriber.

    The status carries how many analysed segments returned text in the window, so a person
    reads "coverage 1.0, text 0 of 100" instead of a healthy-looking listener.
    """
    ledger = al.Ledger()
    ledger.add("wall", 700.0)
    for _ in range(4):
        ledger.add("analysed", 175.0)
    ledger.add("text", 0.0)
    doc = al.status_doc(ledger, "LISTENING")
    assert doc["coverage_state"] == "GREEN"
    assert (doc["analysed_1h"], doc["text_1h"], doc["text_share"]) == (4, 1, 0.25)
    # Counterexample: nothing analysed in the window is unknown, not a 0% yield.
    empty = al.status_doc(al.Ledger(), "LISTENING")
    assert empty["text_share"] is None
    assert empty["passed_1h"] == 0 and empty["text_share_passed"] is None


def test_status_doc_reports_text_share_among_gate_passed_segments(monkeypatch, tmp_path):
    """Gate-dropped quiet must not dilute transcriber yield.

    analysed counts SILENT_OR_DROPPED rows too, so text_share mixes a quiet room
    with a dead transcriber. passed_1h counts only segments the gate sent to
    transcription; text_share_passed is the yield on that denominator.
    """
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (10.0, 8 * ah.RATE))
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "")
    ledger = al.Ledger()
    ledger.add("wall", 700.0)
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS rms 20")
    al.process(seg, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "DROP rms 1")
    al.process(seg, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    doc = al.status_doc(ledger, "LISTENING")
    assert (doc["analysed_1h"], doc["passed_1h"], doc["text_1h"]) == (2, 1, 0)
    assert doc["text_share_passed"] == 0.0  # gate passed one, transcriber returned nothing
    assert doc["text_share"] == 0.0
    assert (doc["loud_1h"], doc["text_loud_1h"]) == (0, 0)  # RMS 10 passes the gate mock but is not loud


def test_status_doc_counts_loud_gate_passed_segments_and_their_text(monkeypatch, tmp_path):
    """A 0% yield over floor noise cannot judge the transcriber (2026-12-14 17:30Z:
    0 text in 185 passed, only 7 of them loud). Loud counts name the judging denominator."""
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "hello there")
    ledger = al.Ledger()
    ledger.add("wall", 700.0)
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS rms 900")
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (900.0, 8 * ah.RATE))
    al.process(seg, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (500.0, 8 * ah.RATE))
    al.process(seg, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (4000.0, 8 * ah.RATE))
    al.process(seg, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    doc = al.status_doc(ledger, "LISTENING")
    assert (doc["passed_1h"], doc["text_1h"], doc["loud_1h"], doc["text_loud_1h"]) == (3, 3, 2, 2)
    # The 4000-RMS segment is also very loud; 900 is loud only.
    assert (doc["very_loud_1h"], doc["text_very_loud_1h"]) == (1, 1)


def test_capture_loop_clears_the_gain_when_a_tick_cannot_read_it(monkeypatch, tmp_path):
    """A good read, then a failed one: the status must say UNKNOWN, not keep the old level."""
    reads = iter([{"raw": 6552, "pct": 80, "db": 25.58, "on": True}, None])
    monkeypatch.setattr(al, "capture_gain", lambda: next(reads, None))
    monkeypatch.setattr(al, "start_arecord", lambda device, err: None)
    monkeypatch.setattr(al, "read_chunk", lambda proc, n=al.BPS, timeout=5.0: None)
    monkeypatch.setattr(al, "arecord_reason", lambda err: None)
    monkeypatch.setattr(al, "STATUS_EVERY", 0.0)  # every loop pass is a status tick
    docs = []
    monkeypatch.setattr(al, "write_status", lambda site, doc: docs.append(doc["capture_gain"]))
    stop = al.threading.Event()

    def fake_wait(seconds=None):
        if len(docs) >= 2:
            stop.set()
        return False

    stop.wait = fake_wait
    al.capture_loop(tmp_path, al.Ledger(), queue.Queue(), "plughw:0,0", stop)
    assert docs[:2] == [{"raw": 6552, "pct": 80, "db": 25.58, "on": True}, None]


def test_hint_row_chains_call_watcher_and_silence_does_not(monkeypatch, tmp_path):
    chained = []
    monkeypatch.setattr(ah, "chain_call_watcher", lambda site: chained.append(site))
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "gate_wav", lambda p: "PASS")
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    monkeypatch.setattr(ah, "transcribe", lambda *a, **k: "Миша включи свет")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert chained == [tmp_path]
    monkeypatch.setattr(ah, "gate_wav", lambda p: "DROP rms 1")
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert chained == [tmp_path]


def test_a_bare_gigaam_name_is_stored_in_the_transcript_stream(monkeypatch, tmp_path):
    """A bare 'миша' from GigaAM is real speech, not prompt echo, and the watcher reads this stream."""
    monkeypatch.setattr(ah, "chain_call_watcher", lambda site: None)
    emitted = []
    monkeypatch.setattr(ah, "emit", lambda site, row: emitted.append(row))
    monkeypatch.setattr(ah, "gate_wav", lambda p: "PASS")
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    monkeypatch.setattr(al.GIGAAM, "transcribe", lambda wav: "миша")
    v = vocab()
    v["prompt"] = "Миша, Мише, Мишка"  # the prompt holds the name; GigaAM does not echo it
    seg = al.Segment(1794069300.0, b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, v, "livingroom", "plughw:0,0")
    assert emitted and emitted[0]["stored"] == "stored" and emitted[0]["status"] == "HINT"
    sys.path.insert(0, str(TOOLS.parent / "src"))
    from mishe_tauftauf import text_around_us as tau
    assert [r["text"] for r in tau.recent(tmp_path, 1794069301.0, 10)] == ["миша"]


def test_coverage_just_under_half_reads_red_not_rounded_green():
    ledger = al.Ledger()
    ledger.add("wall", 10000.0)
    ledger.add("captured", 10000.0)
    ledger.add("analysed", 4996.0)  # raw 0.4996 rounds to 0.5 at three places
    doc = al.status_doc(ledger, "LISTENING")
    assert doc["coverage_state"] == "RED"


def test_coverage_warms_up_before_min_wall_and_says_how_much_is_missing():
    ledger = al.Ledger()
    ledger.add("wall", 100.0)
    ledger.add("analysed", 100.0)
    ledger.add("suspended", 900.0)  # an hour-long household stop is not wall; it must not read as uptime
    doc = al.status_doc(ledger, "LISTENING")
    assert doc["coverage"] is None and doc["coverage_state"] == "WARMING"
    assert doc["warming_need_s"] == 500.0
    assert doc["suspended_s"] == 900.0
    ledger.add("wall", 600.0)
    ledger.add("analysed", 600.0)
    doc = al.status_doc(ledger, "LISTENING")
    assert doc["coverage_state"] == "GREEN" and doc["warming_need_s"] is None


def test_read_chunk_returns_none_on_stall():
    proc = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"],
                            stdout=subprocess.PIPE)
    try:
        assert al.read_chunk(proc, n=16, timeout=0.5) is None
    finally:
        al.stop_proc(proc)


def test_read_chunk_reads_exact_bytes():
    proc = subprocess.Popen([sys.executable, "-I", "-c",
                             "import sys; sys.stdout.buffer.write(b'x' * 40)"],
                            stdout=subprocess.PIPE)
    try:
        assert al.read_chunk(proc, n=16, timeout=5) == b"x" * 16
        assert al.read_chunk(proc, n=16, timeout=5) == b"x" * 16
        assert al.read_chunk(proc, n=16, timeout=5) is None  # closed before 16 bytes
    finally:
        al.stop_proc(proc)


def real_vocab():
    """The operator's vocabulary as written in the household site file (copied, not read from the site)."""
    prompt = ("Миша, Мише, Мишка, Mishe, Mishi, Meshie, Misha, Бруно, Розалия, Rozalia, Роза, Илья, "
              "стоп, хватит слушать, stop listening.")
    return {
        "prompt": prompt,
        "hint_words": {ah.tok(w) for w in ["mishe", "миша", "мише", "мишка", "misha", "meshie", "mishi"]},
        "stop_words": [ah.tok(w) for w in ["стоп", "stop"]],
        "stop_phrases": [tuple(ah.tokens(p)) for p in ["хватит слушать", "stop listening"]],
    }


def test_prompt_echo_from_quiet_segment_is_not_a_call():
    # DM 297993: the 09:58Z hint row was the prompt echoed back on a quiet segment
    echo = "Миша, Мише, Мише, Мише, Мишка, Mishe, Бруно,"
    assert al.hint_match(echo, real_vocab())[0] is None
    idx, _, toks = ah.find_hint(echo, real_vocab())
    assert al.call_rejection(echo, idx, toks, real_vocab()).startswith("prompt echo: a word repeats")


def test_bare_name_with_no_command_is_not_a_call():
    # DM 297993: the 10:26Z row "Миша," alone
    assert al.hint_match("Миша,", real_vocab())[0] is None


def test_full_prompt_echo_is_rejected():
    full = real_vocab()["prompt"]
    assert al.hint_match(full, real_vocab())[0] is None


def test_real_call_with_command_is_accepted():
    assert al.hint_match("Миша включи свет", real_vocab())[0] is not None
    assert al.hint_match("Mishe turn on the light", real_vocab())[0] is not None


def test_short_stop_command_is_still_a_stop():
    v = real_vocab()
    found, reason = al.hint_match("Миша стоп", v)
    assert found is not None and reason is None
    assert ah.is_stop(found[2][found[0] + 1:], v)


def test_hint_reading_observes_through_listener_rows_only(tmp_path):
    import json
    import time as _t
    now = _t.time()
    assert al.hint_reading(None, now)[0] == "UNKNOWN"
    assert al.hint_reading({"mode": "listen", "t": now - 200, "status": "NO_HINT"}, now)[0] == "UNKNOWN"  # stale
    assert al.hint_reading({"mode": "listen", "t": now, "status": "UNKNOWN"}, now)[0] == "UNKNOWN"
    assert al.hint_reading({"mode": "listen", "t": now, "status": "SUSPENDED"}, now)[0] == "UNKNOWN"
    assert al.hint_reading({"mode": "listen", "t": now, "status": "NO_HINT"}, now)[0] == "GREEN"
    # A dropped-silence row is not an analysed segment, but a fresh one means the listener
    # is alive and observing a quiet room, so the hint duty is GREEN and names the drop
    # instead of reading as a stale row.
    value, why = al.hint_reading({"mode": "listen", "t": now, "status": "SILENT_OR_DROPPED"}, now)
    assert value == "GREEN" and "dropped as silence" in why
    # A row that carries the gate's verdict must quote the measured level, so a person can tell
    # a room sitting at the threshold from a microphone that hears nothing.
    value, why = al.hint_reading({"mode": "listen", "t": now, "status": "SILENT_OR_DROPPED",
                                  "gate": "DROP energy: silence (RMS 280 < threshold 300)"}, now)
    assert value == "GREEN" and "RMS 280 < threshold 300" in why and "dropped as silence" in why
    # An unfamiliar gate text is passed through as-is, not parsed into a claim.
    why = al.hint_reading({"mode": "listen", "t": now, "status": "SILENT_OR_DROPPED",
                           "gate": "DROP energy: wav-read-error"}, now)[1]
    assert "wav-read-error" in why and "dropped as silence" not in why
    # Age wins over the drop explanation: an old silent row is a stall, not a live listener.
    assert "s old" in al.hint_reading({"mode": "listen", "t": now - 600,
                                      "status": "SILENT_OR_DROPPED"}, now)[1]
    # An active household stop explains an old row: the reason must name it, not a stall.
    row = {"mode": "listen", "t": now - 600, "status": "NO_HINT"}
    value, why = al.hint_reading(row, now, suspended_until=now + 1800)
    assert value == "UNKNOWN" and "household stop" in why and " s old" not in why
    # An expired suspension is not evidence: the age speaks again.
    assert "s old" in al.hint_reading(row, now, suspended_until=now - 1)[1]
    # The freshness bound is the caller's, and hint() passes HINT_MAX_AGE_S, which must
    # equal the audio-hint-livingroom duty's registered max_age in duties.json: a wider
    # bound would let the hint line call a row live after the signal itself expired.
    duties = json.loads((Path(__file__).resolve().parents[1] / "duties.json").read_text())
    hint_duty = next(d for d in duties["duties"] if d["name"] == "audio-hint-livingroom")
    assert al.HINT_MAX_AGE_S == hint_duty["max_age"]
    row = {"mode": "listen", "t": now - 200, "status": "SILENT_OR_DROPPED",
           "gate": "DROP energy: silence (RMS 240 < threshold 300)"}
    assert "dropped as silence" in al.hint_reading(row, now, max_age=300)[1]
    assert "s old" in al.hint_reading(row, now, max_age=150)[1]
    assert "s old" in al.hint_reading(row, now, max_age=200 - 4)[1]
    assert "s old" in al.hint_reading(row, now, max_age=al.HINT_MAX_AGE_S)[1]
    site = tmp_path
    path = ah.out_dir(site) / "audio.jsonl"
    path.write_text(
        json.dumps({"mode": "window", "t": now, "status": "UNKNOWN"}) + "\n"
        + json.dumps({"mode": "listen", "t": now - 5, "status": "NO_SPEECH"}) + "\n"
        + "{torn line\n"
        + json.dumps({"mode": "window", "t": now, "status": "UNKNOWN"}) + "\n")
    row = al.last_listen_row(site)
    assert row["status"] == "NO_SPEECH"  # window rows and torn lines are ignored
    assert al.main(["hint", "--site", str(site)]) == al.EXIT_GREEN
    path.unlink()
    assert al.main(["hint", "--site", str(site)]) == al.EXIT_HINT_UNKNOWN


def test_last_listen_row_is_newest_by_time_not_file_order(tmp_path):
    # Two analysis workers append in completion order, so the last line can be an older
    # segment. The reader must return the newest t, or a live listener reads as stale.
    import json
    import time as _t
    now = _t.time()
    path = ah.out_dir(tmp_path) / "audio.jsonl"
    path.write_text(
        json.dumps({"mode": "listen", "t": now - 30, "status": "NO_SPEECH"}) + "\n"
        + json.dumps({"mode": "listen", "t": now - 3600, "status": "NO_HINT"}) + "\n")
    assert al.last_listen_row(tmp_path)["t"] == now - 30
    assert al.hint_reading(al.last_listen_row(tmp_path), now)[0] == "GREEN"


def test_hint_names_the_gap_since_the_last_analysed_segment(tmp_path, capsys):
    # A dropped-silence row alone cannot say whether the listener analysed anything
    # recently: one quiet segment and an hour of quiet read the same. The reason must
    # carry the gap, and say the tail is exhausted instead of inventing an age.
    import json
    import time as _t
    now = _t.time()
    path = ah.out_dir(tmp_path) / "audio.jsonl"
    drop = {"mode": "listen", "status": "SILENT_OR_DROPPED",
            "gate": "DROP energy: silence (RMS 262 < threshold 300)"}
    path.write_text(
        json.dumps(dict(drop, t=now - 1200)) + "\n"
        + json.dumps({"mode": "listen", "t": now - 900, "status": "NO_SPEECH"}) + "\n"
        + json.dumps(dict(drop, t=now - 5)) + "\n")
    assert al.last_analysed_age(tmp_path, now) == 900
    assert al.main(["hint", "--site", str(tmp_path)]) == al.EXIT_GREEN
    reason = json.loads(capsys.readouterr().out)["reason"]
    assert "last analysed 15 min ago" in reason and "RMS 262" in reason
    # A sub-two-minute gap says seconds, not "0 min ago": the byte that read as
    # "analysed just now" against "no analysed audio" on the same line (live
    # 2026-12-13 12:30Z). Mirror of map_tiles._age_text's sub-2-min step.
    # Inside the analysed window the newest drop is breathing, not a stall: the
    # verdict GREENs and names both the recent analysis and the dropped newest
    # segment (24h retained-log simulation 2026-12-15: newest-drop-only read
    # UNKNOWN 233/823 sampled verdicts, 61 transitions; analysed-within-300s
    # reads 106/823, 33 transitions).
    path.write_text(
        json.dumps(dict(drop, t=now - 120)) + "\n"
        + json.dumps({"mode": "listen", "t": now - 42, "status": "NO_SPEECH"}) + "\n"
        + json.dumps(dict(drop, t=now - 5)) + "\n")
    assert al.main(["hint", "--site", str(tmp_path)]) == al.EXIT_GREEN
    reason = json.loads(capsys.readouterr().out)["reason"]
    assert "last analysed 42 s ago" in reason and "RMS 262" in reason
    assert "0 min ago" not in reason and "no analysed audio" not in reason
    # Past the window a fresh drop is still a live listener in a quiet room, so the
    # verdict stays GREEN and names the full gap instead of reading as an unknown sensor.
    path.write_text(
        json.dumps({"mode": "listen", "t": now - 301, "status": "NO_SPEECH"}) + "\n"
        + json.dumps(dict(drop, t=now - 5)) + "\n")
    assert al.main(["hint", "--site", str(tmp_path)]) == al.EXIT_GREEN
    reason = json.loads(capsys.readouterr().out)["reason"]
    assert "last analysed 5 min ago" in reason and "dropped as silence" in reason
    assert "listener alive" in reason
    # No analysed row in the tail: the age is a lower bound, so the line says the
    # window is exhausted rather than printing the window's own length as the gap.
    path.write_text(json.dumps(dict(drop, t=now - 5)) + "\n")
    assert al.last_analysed_age(tmp_path, now) is None
    assert al.main(["hint", "--site", str(tmp_path)]) == al.EXIT_GREEN
    reason = json.loads(capsys.readouterr().out)["reason"]
    assert "no analysed segment" in reason and "min ago" not in reason
    # A newest analysed row already answers the question: no gap clause is added.
    path.write_text(json.dumps({"mode": "listen", "t": now - 5, "status": "NO_SPEECH"}) + "\n")
    assert al.main(["hint", "--site", str(tmp_path)]) == al.EXIT_GREEN

def test_last_analysed_age_is_newest_by_time_not_file_order(tmp_path):
    # Review of f9f4cb187: two workers append in completion order, so an older
    # analysed segment can be the last qualifying line. The age must read the
    # greatest t (as last_listen_row does), not the first qualifying row backwards.
    import json
    import time as _t
    now = _t.time()
    path = ah.out_dir(tmp_path) / "audio.jsonl"
    path.write_text(
        json.dumps({"mode": "listen", "t": now - 300, "status": "NO_SPEECH"}) + "\n"
        + json.dumps({"mode": "listen", "t": now - 1800, "status": "NO_HINT"}) + "\n")
    assert al.last_analysed_age(tmp_path, now) == 300


def test_hint_adds_no_gap_clause_during_a_household_stop(tmp_path, capsys):
    # Review of f9f4cb187: while a household stop is active, hint_reading's
    # suspended reason explains the gap; hint() must not append an analysed-age
    # clause that reads as a stall the stop caused.
    import json
    import time as _t
    now = _t.time()
    path = ah.out_dir(tmp_path) / "audio.jsonl"
    drop = {"mode": "listen", "status": "SILENT_OR_DROPPED",
            "gate": "DROP energy: silence (RMS 262 < threshold 300)"}
    path.write_text(
        json.dumps({"mode": "listen", "t": now - 900, "status": "NO_SPEECH"}) + "\n"
        + json.dumps(dict(drop, t=now - 5)) + "\n")
    ah.write_suspend(tmp_path, 1.0, "test stop")
    assert al.main(["hint", "--site", str(tmp_path)]) == al.EXIT_HINT_UNKNOWN
    reason = json.loads(capsys.readouterr().out)["reason"]
    assert "household stop" in reason
    assert "last analysed" not in reason and "no analysed segment" not in reason


def test_derived_wav_stats_separates_tone_from_speech_like_signal(tmp_path):
    import array as _array
    import wave as _wave
    def write(name, samples):
        p = tmp_path / name
        with _wave.open(str(p), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(ah.RATE)
            w.writeframes(_array.array("h", samples).tobytes())
        return p
    tone = write("tone.wav", [1000 if (i // 160) % 2 == 0 else -1000 for i in range(ah.RATE)])
    alternating = write("alt.wav", [2000 if i % 2 == 0 else -2000 for i in range(ah.RATE)])
    tone_zcr, tone_crest = ah.derived_wav_stats(tone)
    alt_zcr, alt_crest = ah.derived_wav_stats(alternating)
    assert tone_zcr < alt_zcr
    assert alt_crest == 1.0 and tone_crest == 1.0
    assert ah.derived_wav_stats(write("empty.wav", [])) == (0.0, 0.0)

def test_processed_row_carries_classify_elapsed_seconds(monkeypatch, tmp_path):
    rows = []
    monkeypatch.setattr(ah, "emit", lambda site, row: rows.append(dict(row)))
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (1234.0, 8 * ah.RATE))
    clock = iter([100.0, 115.5])
    monkeypatch.setattr(al.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS")
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert rows[-1]["elapsed_s"] == 15.5
    assert rows[-1]["load1"] == round(os.getloadavg()[0], 2)
    assert isinstance(rows[-1]["load1"], float)
    assert rows[-1]["worker_cold"] is False


def test_processed_row_records_slice_cpu_stall_seconds_from_the_counter(monkeypatch, tmp_path):
    """The row's stall seconds are the counter's growth over the classify, not an avg10 window."""
    rows = []
    monkeypatch.setattr(ah, "emit", lambda site, row: rows.append(dict(row)))
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (1234.0, 8 * ah.RATE))
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS")
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "")
    reads = iter([1_000_000, 3_500_000])
    monkeypatch.setattr(al, "_psi_total", lambda p: next(reads))
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert rows[-1]["own_cpu_stall_s"] == 2.5


def test_processed_row_omits_stall_seconds_when_a_counter_read_is_unreadable(monkeypatch, tmp_path):
    """An unreadable counter leaves the field absent, never a zero that reads as no waiting."""
    rows = []
    monkeypatch.setattr(ah, "emit", lambda site, row: rows.append(dict(row)))
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (1234.0, 8 * ah.RATE))
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS")
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "")
    monkeypatch.setattr(al, "_psi_total", lambda p: None)
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert "own_cpu_stall_s" not in rows[-1]


def test_processed_row_marks_a_cold_worker(monkeypatch, tmp_path):
    """The first inference after a listener reload or worker drop carries worker_cold=True."""
    rows = []
    monkeypatch.setattr(ah, "emit", lambda site, row: rows.append(dict(row)))
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (1234.0, 8 * ah.RATE))
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS")
    monkeypatch.setattr(al, "transcribe_segment",
                        lambda wav, v, row=None: row.update(engine="gigaam") or "")
    monkeypatch.setattr(al.GIGAAM, "cold", True)
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert rows[-1]["worker_cold"] is True


def test_shared_transcript_stores_one_pass_and_skips_the_spot(tmp_path, monkeypatch):
    """With a shared transcriber the segment is transcribed once, stored, and hint-gated from that text."""
    from mishe_tauftauf import text_around_us as tau
    calls, rows = [], []
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, vocab, row=None: calls.append(wav) or (row.update(lang="ru") if row else None) or "Миша, на кухне холодно")
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS rms 20")
    monkeypatch.setattr(ah, "emit", lambda site, row: rows.append(row))
    ledger = al.Ledger()
    seg = al.Segment(1_796_864_000.0, b"\0\0" * 100, 8.0)
    al.process(seg, ledger, tmp_path, {"hint_words": {"миша"}, "stop_words": set(), "stop_phrases": [],
                                      "prompt": ""}, "livingroom", "plughw:0,0")
    assert len(calls) == 1, calls
    assert any("холодно" in r["text"] for r in tau.read_day(tmp_path, tau.day_of(seg.t)))
    assert rows[-1]["status"] == "HINT"
    assert "на кухне холодно" in rows[-1]["hint"]


def test_processed_row_carries_queue_wait_apart_from_classify_elapsed(monkeypatch, tmp_path):
    rows = []
    monkeypatch.setattr(ah, "emit", lambda site, row: rows.append(dict(row)))
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (1234.0, 8 * ah.RATE))
    clock = iter([100.0, 104.25, 111.0])
    monkeypatch.setattr(al.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS")
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0, queued_at=96.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert rows[-1]["queue_wait_s"] == 4.0
    assert rows[-1]["elapsed_s"] == 6.75


def test_shared_transcript_still_honours_a_stop_phrase(tmp_path, monkeypatch):
    from mishe_tauftauf import text_around_us as tau
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, vocab, row=None: "стоп")
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS rms 20")
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    seg = al.Segment(1_796_864_000.0, b"\0\0" * 100, 8.0)
    al.process(seg, al.Ledger(), tmp_path, {"hint_words": set(), "stop_words": {"стоп"},
                                           "stop_phrases": [], "prompt": ""}, "livingroom", "plughw:0,0")
    assert tau.suspend_state(tmp_path, seg.t + 1) == "stop phrase"
    assert tau.read_day(tmp_path, tau.day_of(seg.t)) == []


def test_stop_records_which_phrase_fired(tmp_path, monkeypatch):
    # Ten stops on 2026-12-10 read the same generic reason, so a real stop, a misheard
    # word and a hallucination could not be told apart. The reason now names the match.
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS rms 20")
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    seg = al.Segment(1_796_864_000.0, b"\0\0" * 100, 8.0)
    row = {}
    al.stop_action(tmp_path, row, "ну всё, хватит слушать", seg.t, {"stop_words": set(), "stop_phrases": []})
    assert row["action"] == "suspended audio 1 h"
    reason = json.loads((tmp_path / "spatial/work/household/audio-suspend.json").read_text())["reason"]
    assert reason == "text-around-us stop: хватит слушать"
    # Counterexample: ordinary talk writes nothing and keeps the earlier reason.
    al.stop_action(tmp_path, row, "добрый день", seg.t + 10, {"stop_words": set(), "stop_phrases": []})
    assert json.loads((tmp_path / "spatial/work/household/audio-suspend.json").read_text())["reason"] == reason


def test_shared_transcript_suspended_capture_stores_nothing(tmp_path, monkeypatch):
    from mishe_tauftauf import text_around_us as tau
    (tmp_path / "quiet").write_text("")
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, vocab, row=None: "обычный разговор")
    monkeypatch.setattr(ah, "gate_wav", lambda wav: "PASS rms 20")
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    seg = al.Segment(1_796_864_000.0, b"\0\0" * 100, 8.0)
    al.process(seg, al.Ledger(), tmp_path, {"hint_words": set(), "stop_words": set(),
                                           "stop_phrases": [], "prompt": ""}, "livingroom", "plughw:0,0")
    assert tau.read_day(tmp_path, tau.day_of(seg.t)) == []


def engines(monkeypatch, gigaam, whisper):
    calls = []
    monkeypatch.setattr(al.GIGAAM, "transcribe", lambda wav: gigaam)
    monkeypatch.setattr(ah, "transcribe", lambda wav, prompt, lang, model=None: calls.append(lang) or whisper)
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    return calls


def test_russian_comes_from_gigaam_without_a_whisper_pass(monkeypatch):
    calls, row = engines(monkeypatch, "проверка связи", "никогда"), {}
    assert al.transcribe_segment(Path("x.wav"), vocab(), row) == "проверка связи"
    assert calls == [] and row == {"lang": "ru", "engine": "gigaam"}


def test_nothing_from_gigaam_is_no_text_and_no_whisper_guess(monkeypatch):
    calls, row = engines(monkeypatch, "", "stop listening"), {}
    assert al.transcribe_segment(Path("x.wav"), vocab(), row) == ""
    assert calls == [] and row == {"engine": "gigaam"}


def test_unavailable_gigaam_falls_back_to_both_whisper_passes_and_says_so(monkeypatch):
    calls, row = engines(monkeypatch, None, ""), {}
    assert al.transcribe_segment(Path("x.wav"), vocab(), row) == ""
    assert calls == ["ru", "en"] and row == {"engine": "whisper-base"}


def test_gigaam_timeout_does_not_also_run_whisper(monkeypatch):
    """A timed-out worker is still busy with the segment; whisper would only compete for the
    same CPU (2026-12-21: the fallback itself timed out at 120 s under load)."""
    calls, row = engines(monkeypatch, None, ""), {}
    monkeypatch.setattr(al.GIGAAM, "timed_out", True)
    assert al.transcribe_segment(Path("x.wav"), vocab(), row) == ""
    assert calls == [] and row == {"engine": "gigaam-timeout"}


FAKE_WORKER = """import json, sys
for line in sys.stdin:
    path = line.rstrip("\\n")
    if path == "die":
        sys.exit(1)
    print(json.dumps({"error": "x"} if path == "bad" else {"text": "heard " + path}), flush=True)
"""


def test_retry_window_is_not_a_timeout(tmp_path):
    """A request skipped inside the retry window was never sent, so it is not a read timeout:
    otherwise every segment of the window reads gigaam-timeout and skips the whisper fallback."""
    script = tmp_path / "w.py"
    script.write_text(FAKE_WORKER)
    clock = [0.0]
    c = al.Worker([sys.executable, "-I", str(script)], clock=lambda: clock[0])
    try:
        assert c.request("die") is None
        c.timed_out = True  # as a real read timeout would leave it
        assert c.request("a.wav") is None
        assert c.timed_out is False
    finally:
        c.close()


def test_gigaam_client_answers_reports_failure_as_none_and_restarts_later(tmp_path):
    script = tmp_path / "w.py"
    script.write_text(FAKE_WORKER)
    clock = [0.0]
    c = al.Worker([sys.executable, "-I", str(script)], clock=lambda: clock[0])
    try:
        assert c.request("a.wav") == "heard a.wav"
        assert c.request("bad") is None  # one bad segment keeps the process
        assert c.request("b.wav") == "heard b.wav"
        assert c.request("die") is None
        assert c.request("c.wav") is None  # inside the retry delay: no respawn storm
        # Not sent, so not a timeout: a stale flag would make transcribe_segment skip whisper.
        assert c.timed_out is False
        clock[0] = al.GIGAAM_RETRY_S + 1
        assert c.request("c.wav") == "heard c.wav"
    finally:
        c.close()


def test_worker_cold_marks_only_the_request_that_spawned_the_process(tmp_path):
    """A fresh worker pays the model load once; later requests and a retry-window skip stay warm."""
    script = tmp_path / "w.py"
    script.write_text(FAKE_WORKER)
    clock = [0.0]
    c = al.Worker([sys.executable, "-I", str(script)], clock=lambda: clock[0])
    try:
        assert c.request("a.wav") == "heard a.wav"
        assert c.cold is True
        assert c.request("b.wav") == "heard b.wav"
        assert c.cold is False
        assert c.request("die") is None  # the worker exited; the next sent request respawns
        assert c.cold is False
        assert c.request("c.wav") is None  # inside the retry delay: nothing spawned
        assert c.cold is False
        clock[0] = al.GIGAAM_RETRY_S + 1
        assert c.request("c.wav") == "heard c.wav"
        assert c.cold is True
    finally:
        c.close()


def test_worker_front_end_decodes_ctc_and_frames_like_the_model_expects():
    np = pytest.importorskip("numpy")
    import gigaam_worker as gw
    assert gw.ctc_decode([1, 1, 3, 1, 3, 2, 2], ["", "а", "б"]) == "аа" + "б"
    feats = gw.log_mel(np.zeros(gw.RATE, dtype=np.float32))
    assert feats.shape == (gw.N_MELS, 101)
    assert float(feats.max()) == pytest.approx(float(np.log(1e-9)))


def test_worker_front_end_is_level_invariant_after_normalization():
    """Quiet speech must not read as silence: the same waveform at two gains
    normalizes to one log-mel, and silence stays at the clip floor."""
    np = pytest.importorskip("numpy")
    import gigaam_worker as gw
    rng = np.random.default_rng(7)
    speech = (0.3 * np.sin(2 * np.pi * 220 * np.arange(gw.RATE) / gw.RATE)
              + 0.05 * rng.standard_normal(gw.RATE)).astype(np.float32)
    loud = gw.log_mel(gw.normalized(speech))
    quiet = gw.log_mel(gw.normalized(speech * 0.03))  # ~-30 dB: raw log-mel would shift by ~7
    assert float(np.max(np.abs(loud - quiet))) < 1e-4
    assert float(gw.log_mel(gw.normalized(np.zeros(gw.RATE, dtype=np.float32))).max()) == pytest.approx(
        float(np.log(1e-9)))
    assert float(np.sqrt(np.mean(gw.normalized(speech * 0.03) ** 2))) == pytest.approx(gw.TARGET_RMS, rel=1e-3)


def test_bare_name_is_a_call_unless_the_recognizer_was_prompted():
    """GigaAM takes no prompt, so it cannot echo one: the echo filters are for whisper only."""
    vocab = {"hint_words": {"миша"}, "stop_words": ["стоп"], "stop_phrases": [], "prompt": "Миша стоп"}
    assert al.hint_match("Миша.", vocab)[0] is None
    found, reason = al.hint_match("Миша.", vocab, prompted=False)
    assert reason is None and found[0] == 0


def test_source_floor_needs_held_seconds_before_judging():
    floor = al.SourceFloor(hold_s=30.0)
    assert floor.floor_share() is None and not floor.carries_no_room()
    for i in range(3):
        floor.add(8.0, 30.0, now=i)
    # 24 s held is still less than the hold, so the share stays undecided.
    assert floor.floor_share() is None
    floor.add(8.0, 30.0, now=4)
    assert floor.floor_share() == 1.0 and floor.carries_no_room()


def test_source_floor_room_sound_keeps_the_source():
    floor = al.SourceFloor(hold_s=30.0)
    for i, rms in enumerate([30.0, 400.0, 30.0, 400.0, 30.0]):
        floor.add(8.0, rms, now=i)
    # Half the held seconds are at floor: below LOW_LEVEL_SHARE, so this source still
    # carries room sound and must not be abandoned.
    assert floor.floor_share() == pytest.approx(0.6)
    assert not floor.carries_no_room()


def test_source_floor_forgets_evidence_older_than_the_hold():
    floor = al.SourceFloor(hold_s=20.0)
    floor.add(20.0, 30.0, now=0)
    floor.add(28.0, 400.0, now=100)  # the old floor evidence falls outside the hold
    assert floor.floor_share() == 0.0


def test_source_floor_words_judge_content_over_the_long_window():
    """A murmur above the floor but with no words is abandoned; speech keeps the source.

    From 2026-12-22: the FIFO read 60-99% of its energy in 300 Hz-1 kHz, floor share 0.77,
    and only 3.1 words/100 s, while the camera read 30.8. Level alone kept it selected.
    """
    floor = al.SourceFloor(hold_s=30.0, content_s=100.0)
    for i in range(15):
        floor.add(8.0, 900.0, now=i * 7.0)  # loud, never at floor
        floor.heard(8.0, 0, now=i * 7.0)
    # Level says the source carries room, but 120 s with no words of 100 s judged is empty
    assert floor.floor_share() == 0.0
    assert floor.words_per_100s() == 0.0
    assert floor.carries_no_room()


def test_source_floor_quiet_hour_with_speech_keeps_the_source():
    """A floor-level window that still transcribes at the keep rate is being heard.

    The documented case is a run reading 0.89 floor share at 13.0 words/100 s (2026-12-22),
    where the level rule alone would have dropped the FIFO.
    """
    floor = al.SourceFloor(hold_s=30.0, content_s=100.0)
    for i in range(15):
        floor.add(8.0, 120.0, now=i * 7.0)  # below the floor threshold most of the time
        floor.heard(8.0, 3, now=i * 7.0)  # but it transcribes speech: 37.5 words/100 s
    assert floor.floor_share() == 1.0  # the level check alone would abandon it
    assert floor.words_per_100s() >= al.KEEP_WORDS_PER_100S
    assert not floor.carries_no_room()


def test_source_floor_few_words_at_floor_still_abandons():
    """Between the low and keep rates the level decides: a floor source with a few words goes."""
    floor = al.SourceFloor(hold_s=30.0, content_s=100.0)
    for i in range(15):
        floor.add(8.0, 120.0, now=i * 7.0)
        floor.heard(8.0, 1 if i % 2 else 0, now=i * 7.0)  # ~6.7 words/100 s
    assert al.LOW_WORDS_PER_100S < floor.words_per_100s() < al.KEEP_WORDS_PER_100S
    assert floor.carries_no_room()


def test_source_floor_decayed_rate_does_not_keep_a_silent_source():
    """A 600 s rate still high from earlier speech must not keep a source that went silent.

    Replay of the 24 h FIFO journal (2026-12-21 10:36-10:42Z): the Bose mic delivered RMS 0
    rows for 210 s and was kept because the 600 s rate, decaying from speech that ended at
    10:37:09, still read 12-18 words/100 s. None of the 51 reads the keep branch spared in
    the day carried a word.
    """
    floor = al.SourceFloor()  # the real 60 s hold and 600 s content window
    for i in range(50):
        floor.add(8.0, 900.0, now=i * 7.0)
        floor.heard(8.0, 3, now=i * 7.0)  # speech: 37.5 words/100 s
    for i in range(50, 65):
        floor.add(8.0, 0.0, now=i * 7.0)  # the source goes digitally silent
        floor.heard(8.0, 0, now=i * 7.0)
    assert floor.floor_share() == 1.0
    assert floor.words_per_100s() >= al.KEEP_WORDS_PER_100S  # the long window still remembers
    assert floor.recent_words_per_100s() == 0.0
    assert floor.carries_no_room()


def test_source_floor_transcription_stall_does_not_read_stale_speech():
    """While transcription completions stall, a stale recent window must not keep the FIFO.

    `heard` normally advances with every processed FIFO segment (0 words for a gate-dropped
    or no-speech row), so it agrees with `ev` through digital silence. It stops while `ev`
    keeps arriving when a worker stalls (GIGAAM_TIMEOUT_S is 60 s; journal 12-21 19:01Z:
    elapsed_s 60-77 s, FIFO row gaps 242-372 s). A cut from the newest word entry then keeps
    reading the last minute of speech for the whole stall (journal replay: 77 s of FIFO
    audio held with the newest completion older than 60 s, 49 s of it at RMS <= 50). The
    cut belongs to the newest captured row, `ev`.
    """
    floor = al.SourceFloor()  # the real 60 s hold and 600 s content window
    for i in range(50):
        floor.add(8.0, 900.0, now=i * 7.0)
        floor.heard(8.0, 3, now=i * 7.0)  # speech: 37.5 words/100 s
    for i in range(50, 120):
        floor.add(8.0, 0.0, now=i * 7.0)  # capture rows keep arriving, no heard completions
    assert floor.floor_share() == 1.0
    assert floor.words_per_100s() >= al.KEEP_WORDS_PER_100S  # the long window still remembers
    assert floor.carries_no_room()


def test_source_floor_content_needs_its_own_window_before_judging():
    floor = al.SourceFloor(hold_s=8.0, content_s=600.0)
    for i in range(3):
        floor.add(8.0, 900.0, now=i * 7.0)
        floor.heard(8.0, 0, now=i * 7.0)
    assert floor.floor_share() == 0.0
    assert floor.words_per_100s() is None  # 24 s of content evidence is not 600
    assert not floor.carries_no_room()


def test_worker_counts_words_only_from_the_fifo(monkeypatch):
    """The shared content meter must hear the FIFO's words, never the camera's."""
    floor = al.SourceFloor(hold_s=8.0, content_s=8.0)
    monkeypatch.setattr(al, "process", lambda seg, *a: 4)
    q = queue.Queue()
    q.put(al.Segment(0.0, b"\0\0" * 8, 7.0, source="plughw:Camera"))
    q.put(al.Segment(1.0, b"\0\0" * 8, 7.0, source="/home/mesh-home/.config/goluboytooth/capture.fifo"))
    q.put(None)
    al.worker(q, al.Ledger(), None, {}, "livingroom", "plughw:Camera", floor,
              "/home/mesh-home/.config/goluboytooth/capture.fifo")
    # One 7 s FIFO row with 4 words: the camera's row was not counted.
    assert floor.words_per_100s() == pytest.approx(100.0 * 4 / 7.0)


def test_worker_counts_a_silent_fifo_row_as_captured_time(monkeypatch):
    """A FIFO row yielding no words still reaches `heard` and grows the content denominator.

    The gate can drop a segment before transcription, but the worker calls `heard(seg.new_s,
    0)` for every processed FIFO segment; that is why a run of silence pulls the content
    rate down and why the recent window's anchor only matters when completions stall.
    """
    monkeypatch.setattr(al, "process", lambda seg, *a: 0)
    q = queue.Queue()
    q.put(al.Segment(0.0, b"\0\0" * 8, 7.0, source="capture.fifo"))
    q.put(None)
    floor = al.SourceFloor(hold_s=8.0, content_s=8.0)
    al.worker(q, al.Ledger(), None, {}, "livingroom", "plughw:Camera", floor, "capture.fifo")
    assert len(floor.words) == 1 and floor.words_per_100s() == 0.0


def test_source_floor_reset_forgets_level_and_words():
    floor = al.SourceFloor(hold_s=8.0, content_s=8.0)
    floor.add(8.0, 30.0, now=0)
    floor.heard(8.0, 0, now=0)
    assert floor.carries_no_room()
    floor.reset()
    assert floor.floor_share() is None and floor.words_per_100s() is None


def test_source_floor_between_the_rates_without_floor_evidence_keeps():
    """Between LOW and KEEP words/100 s, a source below the floor share is still kept.

    The level rule can only abandon a source at LOW_LEVEL_SHARE; a middling word rate at
    ordinary level is not evidence against it (only a floor-level window lets the level
    decide against a middling rate).
    """
    floor = al.SourceFloor(hold_s=30.0, content_s=100.0)
    for i in range(15):
        floor.add(8.0, 900.0, now=i * 7.0)  # never at floor
        floor.heard(8.0, 1 if i % 2 else 0, now=i * 7.0)  # ~6.7 words/100 s
    assert al.LOW_WORDS_PER_100S < floor.words_per_100s() < al.KEEP_WORDS_PER_100S
    assert floor.floor_share() == 0.0
    assert not floor.carries_no_room()


def test_source_floor_reading_while_a_worker_trims_does_not_raise():
    """The capture thread reads the windows while workers add and trim: no RuntimeError.

    A deque popleft during iteration raises, and an uncaught one ends the listener, so the
    readers snapshot the deque first. The deque must be long (a real hold is ~86 levels at
    7 s per row) and the thread switch short, or the window closes before a switch lands;
    at 60 s and 50 reads the unsnapshotted copy fails every time in about 0.2 s.
    """
    import threading

    floor = al.SourceFloor(hold_s=60.0, content_s=60.0)
    for i in range(100):
        floor.add(8.0, 30.0, now=i * 0.01)
        floor.heard(8.0, 1, now=i * 0.01)
    stop = threading.Event()

    def trim():
        n = 0.0
        while not stop.is_set():
            n += 0.01
            floor.add(8.0, 30.0, now=100.0 + n)  # trims the oldest rows as add() always does

    switch = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    t = threading.Thread(target=trim)
    t.start()
    try:
        for _ in range(50):
            floor.floor_share()
            floor.words_per_100s()
            floor.carries_no_room()
    finally:
        stop.set()
        t.join()
        sys.setswitchinterval(switch)




def test_pcm_rms_matches_16_bit_samples():
    pcm = b"\x00\x00" * 4 + b"\x10\x00" * 4  # four zeros then four samples of 16
    assert al.pcm_rms(pcm) == pytest.approx((4 * 16 * 16 / 8) ** 0.5)
    assert al.pcm_rms(b"") == 0.0


def test_gbt_capture_ready_requires_a_live_bridge_status_and_fifo(tmp_path):
    fifo = tmp_path / "capture.fifo"
    fifo.write_text("")
    status = tmp_path / "stream-status"
    status.write_text("{}")
    now = status.stat().st_mtime + 1
    assert al.gbt_capture_ready(fifo, status, now) is True
    assert al.gbt_capture_ready(fifo, status, now + al.GBT_STATUS_FRESH_S + 1) is False
    assert al.gbt_capture_ready(tmp_path / "missing", status, now) is False
    status.unlink()
    assert al.gbt_capture_ready(fifo, status, now) is False


def test_gbt_capture_ready_falls_back_to_camera_when_the_speaker_link_is_down(tmp_path):
    """A fresh bridge status with no connected speaker is not a usable capture path."""
    fifo = tmp_path / "capture.fifo"
    fifo.write_text("")
    status = tmp_path / "stream-status"
    now = 1_798_130_000.0
    status.write_text(json.dumps({"link": "connected", "link_fresh": True,
                                  "capture_flowing": False}))
    now = status.stat().st_mtime + 1
    assert al.gbt_capture_ready(fifo, status, now) is False
    status.write_text(json.dumps({"link": "connected", "link_fresh": True,
                                  "capture_flowing": True}))
    now = status.stat().st_mtime + 1
    assert al.gbt_capture_ready(fifo, status, now) is True
    status.write_text(json.dumps({"link": "connected", "link_fresh": True,
                                  "capture_flowing": True,
                                  "capture_error": "no_capture_source"}))
    now = status.stat().st_mtime + 1
    assert al.gbt_capture_ready(fifo, status, now) is False
    status.write_text(json.dumps({"link": "not-connected", "link_fresh": True,
                                  "speaker_sink": None, "capture_error": "profile_switch_failed"}))
    now = status.stat().st_mtime + 1
    assert al.gbt_capture_ready(fifo, status, now) is False
    status.write_text(json.dumps({"link": "connected", "link_fresh": False}))
    now = status.stat().st_mtime + 1
    assert al.gbt_capture_ready(fifo, status, now) is False
    status.write_text("not json")
    now = status.stat().st_mtime + 1
    assert al.gbt_capture_ready(fifo, status, now) is False


def test_capture_loop_leaves_a_floor_level_gbt_fifo_for_the_camera(monkeypatch, tmp_path):
    """A live bridge whose microphone carries only floor must not starve the listener."""
    started = []
    monkeypatch.setattr(al, "start_fifo", lambda fifo, err: started.append(("fifo", str(fifo))) or object())
    monkeypatch.setattr(al, "start_arecord", lambda device, err: started.append(("arecord", device)) or object())
    monkeypatch.setattr(al, "stop_proc", lambda proc: None)
    monkeypatch.setattr(al, "arecord_reason", lambda err: None)
    monkeypatch.setattr(al, "capture_gain", lambda: None)
    monkeypatch.setattr(al, "source_gain",
                        lambda: ("bluez_input.28_11_A5_B8_9E_A2.0", ""))
    monkeypatch.setattr(al, "write_status", lambda site, doc: None)
    monkeypatch.setattr(al, "STATUS_EVERY", 1e9)
    monkeypatch.setattr(al, "gbt_capture_ready", lambda fifo: True)
    monkeypatch.setattr(al, "FLOOR_HOLD_S", 8.0)
    floor_chunk = b"\0" * (al.SEG_S * al.BPS)
    reads = iter([floor_chunk, floor_chunk, None])
    monkeypatch.setattr(al, "read_chunk", lambda proc, n=al.BPS, timeout=5.0: next(reads))
    stop = al.threading.Event()

    def wait(seconds=None):
        stop.set()
        return False

    monkeypatch.setattr(stop, "wait", wait)
    q = queue.Queue()
    fifo = tmp_path / "capture.fifo"
    ledger = al.Ledger()
    assert al.capture_loop(tmp_path, ledger, q, "plughw:Camera", stop, str(fifo)) is False
    assert started == [("fifo", str(fifo)), ("arecord", "plughw:Camera")]
    assert ledger.device == "plughw:Camera"
    # The floor-level FIFO segment is still handed on (it was observed), then the camera's.
    assert [q.get_nowait().source for _ in range(q.qsize())] == [str(fifo), "plughw:Camera"]


def test_capture_loop_prefers_the_gbt_fifo_and_falls_back_to_the_camera(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(al, "start_fifo", lambda fifo, err: started.append(("fifo", str(fifo))) or object())
    monkeypatch.setattr(al, "start_arecord", lambda device, err: started.append(("arecord", device)) or object())
    monkeypatch.setattr(al, "read_chunk", lambda proc, n=al.BPS, timeout=5.0: None)
    monkeypatch.setattr(al, "stop_proc", lambda proc: None)
    monkeypatch.setattr(al, "arecord_reason", lambda err: None)
    monkeypatch.setattr(al, "capture_gain", lambda: None)
    monkeypatch.setattr(al, "write_status", lambda site, doc: None)
    monkeypatch.setattr(al, "STATUS_EVERY", 0.0)
    ready = {"on": True}
    monkeypatch.setattr(al, "gbt_capture_ready", lambda fifo: ready["on"])
    stop = al.threading.Event()
    calls = {"n": 0}

    def wait(seconds=None):
        calls["n"] += 1
        ready["on"] = False  # the bridge goes stale after the first session
        if calls["n"] >= 2:
            stop.set()
        return False

    monkeypatch.setattr(stop, "wait", wait)
    fifo = tmp_path / "capture.fifo"
    ledger = al.Ledger()
    assert al.capture_loop(tmp_path, ledger, queue.Queue(), "plughw:Camera", stop, str(fifo)) is False
    assert started == [("fifo", str(fifo)), ("arecord", "plughw:Camera")]
    assert ledger.device == "plughw:Camera"


def test_capture_loop_retries_the_fifo_while_the_camera_keeps_delivering(monkeypatch, tmp_path):
    """The FIFO retry is a deadline: a camera that never errors must not hold the FIFO out forever.

    2026-12-23: one fallback at 07:05Z left the camera running for 6 h+ because the retry was
    only read when proc was None, so the documented FIFO_RETRY_S rest never ended.
    """
    started = []
    clock = {"t": 1000.0}
    monkeypatch.setattr(al.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(al, "start_fifo", lambda fifo, err: started.append("fifo") or object())
    monkeypatch.setattr(al, "start_arecord", lambda device, err: started.append("arecord") or object())
    monkeypatch.setattr(al, "stop_proc", lambda proc: None)
    monkeypatch.setattr(al, "arecord_reason", lambda err: None)
    monkeypatch.setattr(al, "capture_gain", lambda: None)
    monkeypatch.setattr(al, "source_gain", lambda: (None, ""))
    monkeypatch.setattr(al, "write_status", lambda site, doc: None)
    monkeypatch.setattr(al, "STATUS_EVERY", 1e9)
    monkeypatch.setattr(al, "gbt_capture_ready", lambda fifo: True)
    monkeypatch.setattr(al, "FIFO_RETRY_S", 600.0)
    monkeypatch.setattr(al, "FLOOR_HOLD_S", 8.0)
    floor_chunk = b"\0" * (al.SEG_S * al.BPS)
    fifo_reads = iter([floor_chunk, floor_chunk])  # enough floor to hand the FIFO to the camera
    stop = al.threading.Event()
    reads = {"n": 0}

    def read(proc, n=al.BPS, timeout=5.0):
        reads["n"] += 1
        clock["t"] += 100.0  # a chunk is a second of audio, but the deadline needs crossing
        if reads["n"] > 8:
            stop.set()
        # The camera keeps delivering: no error, no stall, so proc never clears on its own.
        return next(fifo_reads, b"\x01\x00" * al.BPS)

    monkeypatch.setattr(al, "read_chunk", read)
    assert al.capture_loop(tmp_path, al.Ledger(), queue.Queue(), "plughw:Camera", stop,
                           str(tmp_path / "capture.fifo")) is False
    assert started[:2] == ["fifo", "arecord"]
    # Past the 600 s deadline the FIFO is reopened; before it, the camera is left alone.
    assert started.count("fifo") == 2 and started.count("arecord") == 1


def test_capture_loop_holds_the_fifo_out_after_a_speaking_lock_ends(monkeypatch, tmp_path):
    """Reopening the Bose FIFO right after a line flips the card to HFP and the Bose beeps.

    2027-01-01: the room heard a beep 8 s after the 04:13:16 capture-profile switch that
    followed Mishe's 04:12:38 line. After a speaking lock ends, keep the FIFO closed for
    FIFO_AFTER_SPEAKING_S and use the camera; only then retry the FIFO.
    """
    started = []
    clock = {"t": 1000.0}

    class Proc:
        def __init__(self, kind):
            self.kind = kind

    monkeypatch.setattr(al.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(al, "start_fifo", lambda fifo, err: started.append("fifo") or Proc("fifo"))
    monkeypatch.setattr(al, "start_arecord", lambda device, err: started.append("arecord") or Proc("camera"))
    monkeypatch.setattr(al, "stop_proc", lambda proc: None)
    monkeypatch.setattr(al, "arecord_reason", lambda err: None)
    monkeypatch.setattr(al, "capture_gain", lambda: None)
    monkeypatch.setattr(al, "source_gain", lambda: (None, ""))
    monkeypatch.setattr(al, "write_status", lambda site, doc: None)
    monkeypatch.setattr(al, "STATUS_EVERY", 1e9)
    monkeypatch.setattr(al, "gbt_capture_ready", lambda fifo: True)
    monkeypatch.setattr(al, "FIFO_AFTER_SPEAKING_S", 120.0)
    monkeypatch.setattr(al.ah, "is_suspended", lambda site, now: None)
    speaking = {"on": True}
    monkeypatch.setattr(al.ah, "speaking_until", lambda site, now: 1.0 if speaking["on"] else None)
    stop = al.threading.Event()

    def wait(seconds=None):
        if seconds is not None:
            clock["t"] += 5.0  # the speaking-lock poll waits 5 s
            speaking["on"] = False  # the line ends during that wait
        return False

    monkeypatch.setattr(stop, "wait", wait)
    reads = {"n": 0}

    def read(proc, n=al.BPS, timeout=5.0):
        reads["n"] += 1
        clock["t"] += 50.0
        if reads["n"] >= 4:
            stop.set()
        return b"\x01\x00" * al.BPS

    monkeypatch.setattr(al, "read_chunk", read)
    fifo = tmp_path / "capture.fifo"
    assert al.capture_loop(tmp_path, al.Ledger(), queue.Queue(), "plughw:Camera", stop, str(fifo)) is False
    # The first capture after the speaking lock ends stays on the camera: no profile flip.
    assert started[:2] == ["arecord", "fifo"]
    # The FIFO comes back only after the grace window, and the camera ran through it.
    assert reads["n"] >= 4


def test_capture_loop_keeps_the_bose_gain_applied_while_the_fifo_is_held(monkeypatch, tmp_path):
    """A FIFO session checks the source gain and puts a failure on the ledger, not in a log."""
    checks = []
    answers = iter([("bluez_input.x", "set-source-volume rc=1: No such entity"),
                    ("bluez_input.x", "")])
    monkeypatch.setattr(al, "source_gain", lambda: checks.append(1) or next(answers, ("bluez_input.x", "")))
    monkeypatch.setattr(al, "start_fifo", lambda fifo, err: object())
    monkeypatch.setattr(al, "stop_proc", lambda proc: None)
    monkeypatch.setattr(al, "capture_gain", lambda: None)
    monkeypatch.setattr(al, "write_status", lambda site, doc: None)
    monkeypatch.setattr(al, "STATUS_EVERY", 1e9)
    monkeypatch.setattr(al, "GAIN_EVERY_S", 0.0)
    monkeypatch.setattr(al, "GAIN_RETRY_S", 0.0)
    monkeypatch.setattr(al, "gbt_capture_ready", lambda fifo: True)
    reads = iter([b"\x01\x00" * al.BPS, b"\x01\x00" * al.BPS, None])
    monkeypatch.setattr(al, "read_chunk", lambda proc, n=al.BPS, timeout=5.0: next(reads))
    stop = al.threading.Event()

    def wait(seconds=None):
        if len(checks) >= 2:
            stop.set()
        return False

    monkeypatch.setattr(stop, "wait", wait)
    ledger = al.Ledger()
    assert al.capture_loop(tmp_path, ledger, queue.Queue(), "plughw:Camera", stop, str(tmp_path / "capture.fifo")) is False
    assert len(checks) >= 2  # a failure is retried, so the next check ran
    assert ledger.source_gain == "bluez_input.x"
    assert ledger.source_gain_error is None  # the last applied check cleared the error
    assert al.status_doc(ledger, "LISTENING")["source_gain"] == "bluez_input.x"


def test_source_gain_sets_a_drifted_volume_and_leaves_a_correct_one(monkeypatch):
    """The Bose source is put back to 150% only when it differs; a missing source is no error."""
    calls = []

    def run(argv, **k):
        calls.append(argv)
        if argv[1:3] == ["list", "short"]:
            out = "42\tbluez_input.28_11_A5_B8_9E_A2.0\tPipeWire\ts16le 1ch 8000Hz\tRUNNING\n"
            return al.subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
        if argv[1] == "get-source-volume":
            return al.subprocess.CompletedProcess(argv, 0, stdout="Volume: mono: 65536 / 100%\n", stderr="")
        return al.subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(al.subprocess, "run", run)
    assert al.source_gain() == ("bluez_input.28_11_A5_B8_9E_A2.0", "")
    assert ["pactl", "set-source-volume", "bluez_input.28_11_A5_B8_9E_A2.0", "150%"] in calls
    calls.clear()
    monkeypatch.setattr(al.subprocess, "run", lambda argv, **k: (
        al.subprocess.CompletedProcess(argv, 0, stdout="Volume: mono: 98304 / 150%\n", stderr="")
        if argv[1] == "get-source-volume" else run(argv, **k)))
    assert al.source_gain() == ("bluez_input.28_11_A5_B8_9E_A2.0", "")
    assert not any("set-source-volume" in c for c in calls)
    # No Bose source listed (the card is on A2DP): nothing to set, and not a failure.
    monkeypatch.setattr(al.subprocess, "run", lambda argv, **k: al.subprocess.CompletedProcess(
        argv, 0, stdout="42\talsa_input.usb-Camera\tPipeWire\ts16le 1ch 48000Hz\tSUSPENDED\n", stderr=""))
    assert al.source_gain() == (None, "")


def test_source_gain_names_a_failed_set_as_unknown(monkeypatch):
    def run(argv, **k):
        if argv[1:3] == ["list", "short"]:
            return al.subprocess.CompletedProcess(argv, 0, stdout="42\tbluez_input.x\tPipeWire\ts16le 1ch 8000Hz\tRUNNING\n", stderr="")
        if argv[1] == "get-source-volume":
            return al.subprocess.CompletedProcess(argv, 0, stdout="Volume: mono: 65536 / 100%\n", stderr="")
        return al.subprocess.CompletedProcess(argv, 1, stdout="", stderr="No such entity")

    monkeypatch.setattr(al.subprocess, "run", run)
    name, why = al.source_gain()
    assert name == "bluez_input.x" and "rc=1" in why and "No such entity" in why


def test_start_fifo_reads_the_bridge_stream(tmp_path):
    fifo = tmp_path / "capture.fifo"
    os.mkfifo(fifo)
    import threading

    def write():
        with open(fifo, "wb", buffering=0) as f:
            f.write(b"x" * 32)

    th = threading.Thread(target=write)
    th.start()
    proc = al.start_fifo(fifo, subprocess.DEVNULL)
    try:
        assert al.read_chunk(proc, n=32, timeout=5) == b"x" * 32
    finally:
        al.stop_proc(proc)
        th.join(timeout=5)


def test_capture_loop_stamps_segments_with_the_active_capture_source(monkeypatch, tmp_path):
    """A row's source names the path that actually captured it, not the --device argument."""
    monkeypatch.setattr(al, "start_fifo", lambda fifo, err: object())
    monkeypatch.setattr(al, "start_arecord", lambda device, err: object())
    monkeypatch.setattr(al, "stop_proc", lambda proc: None)
    monkeypatch.setattr(al, "arecord_reason", lambda err: None)
    monkeypatch.setattr(al, "capture_gain", lambda: None)
    monkeypatch.setattr(al, "write_status", lambda site, doc: None)
    monkeypatch.setattr(al, "STATUS_EVERY", 1e9)
    ready = {"on": True}
    monkeypatch.setattr(al, "gbt_capture_ready", lambda fifo: ready["on"])
    chunk = b"\0" * (al.SEG_S * al.BPS)
    reads = iter([chunk, None, chunk, None])
    monkeypatch.setattr(al, "read_chunk", lambda proc, n=al.BPS, timeout=5.0: next(reads))
    stop = al.threading.Event()
    calls = {"n": 0}

    def wait(seconds=None):
        calls["n"] += 1
        ready["on"] = False  # the bridge goes stale after the first session
        if calls["n"] >= 2:
            stop.set()
        return False

    monkeypatch.setattr(stop, "wait", wait)
    q = queue.Queue()
    fifo = tmp_path / "capture.fifo"
    al.capture_loop(tmp_path, al.Ledger(), q, "plughw:Camera", stop, str(fifo))
    assert [q.get_nowait().source for _ in range(q.qsize())] == [str(fifo), "plughw:Camera"]


def test_row_source_names_the_segment_capture_path_over_the_device_arg(monkeypatch, tmp_path):
    emitted = []
    monkeypatch.setattr(ah, "emit", lambda site, row: emitted.append(row))
    monkeypatch.setattr(ah, "gate_wav", lambda p: "DROP rms 1")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0, "/tmp/capture.fifo")
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:Camera")
    plain = al.Segment(2.0, b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(plain, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:Camera")
    assert [row["source"] for row in emitted] == ["/tmp/capture.fifo", "plughw:Camera"]


def test_the_calibrated_soft_floor_moves_the_quiet_speech_gate(monkeypatch, tmp_path):
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "chain_call_watcher", lambda site: None)
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (180.0, 8 * ah.RATE))
    monkeypatch.setattr(ah, "gate_wav", lambda p: "DROP energy: silence (RMS 180 < threshold 300)")
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    heard = []
    monkeypatch.setattr(al.GIGAAM, "transcribe", lambda wav: heard.append(wav) or "тихая речь")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    (ah.out_dir(tmp_path) / "selftest.json").write_text(json.dumps(
        {"calibrated_listener_gate_rms": 250.0}), encoding="utf-8")
    assert al.calibrated_soft_energy(tmp_path) == 250.0
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert heard == []  # 180 < a 250 quiet-room floor
    (ah.out_dir(tmp_path) / "selftest.json").write_text(json.dumps(
        {"calibrated_listener_gate_rms": 100.0}), encoding="utf-8")
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert len(heard) == 1
    (ah.out_dir(tmp_path) / "selftest.json").write_text('{"calibrated_listener_gate_rms": 999}',
                                                        encoding="utf-8")
    assert al.calibrated_soft_energy(tmp_path) == al.SOFT_ENERGY_MIN_RMS


def test_quiet_speech_below_the_gate_still_goes_to_gigaam(monkeypatch, tmp_path):
    """Quiet room speech (RMS 120-300) was dropped by the fixed gate; GigaAM normalizes level."""
    emitted = []
    monkeypatch.setattr(ah, "emit", lambda site, row: emitted.append(row))
    monkeypatch.setattr(ah, "chain_call_watcher", lambda site: None)
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (180.0, 8 * ah.RATE))
    monkeypatch.setattr(ah, "gate_wav", lambda p: "DROP energy: silence (RMS 180 < threshold 300)")
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    heard = []
    monkeypatch.setattr(al.GIGAAM, "transcribe", lambda wav: heard.append(wav) or "тихая речь")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert len(heard) == 1
    assert emitted[0]["gate"].startswith("PASS soft energy")
    assert emitted[0]["status"] == "NO_HINT" and emitted[0]["stored"] == "stored"


def test_silence_level_segment_below_the_soft_floor_is_not_transcribed(monkeypatch, tmp_path):
    emitted = []
    monkeypatch.setattr(ah, "emit", lambda site, row: emitted.append(row))
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (60.0, 8 * ah.RATE))
    monkeypatch.setattr(ah, "gate_wav", lambda p: "DROP energy: silence (RMS 60 < threshold 300)")
    heard = []
    monkeypatch.setattr(al.GIGAAM, "transcribe", lambda wav: heard.append(wav) or "noise")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert heard == [] and emitted[0]["status"] == "SILENT_OR_DROPPED"


def test_a_load_spike_backlogs_segments_instead_of_dropping_them(monkeypatch, tmp_path):
    """The old 3-slot queue shed ~40 s of room talk during a host load spike (2026-12-21)."""
    ledger = al.Ledger()
    q = queue.Queue(maxsize=al.QUEUE_MAX)
    segs = [al.Segment(1000.0 + i, b"\0" * (al.SEG_S * al.BPS), 7.0) for i in range(50)]
    for seg in segs:
        al.offer(q, seg, ledger)
    assert ledger.drops == 0 and q.qsize() == 50
    assert al.QUEUE_MAX >= 60  # at least ~7 minutes of 7 s hops
    q2, ledger2 = queue.Queue(maxsize=al.QUEUE_MAX), al.Ledger()
    for seg in range(al.QUEUE_MAX + 2):
        al.offer(q2, f"x{seg}", ledger2)
    assert ledger2.drops == 2 and q2.qsize() == al.QUEUE_MAX


def test_delayed_analysis_counts_in_its_capture_window(monkeypatch, tmp_path):
    """A backlogged segment adds its analysed seconds at capture time, not at drain time."""
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "gate_wav", lambda p: "PASS")
    monkeypatch.setattr(ah, "rms_of_wav", lambda p: (500.0, 8 * ah.RATE))
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "")
    ledger = al.Ledger()
    old = al.Segment(time.time() - 7200, b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(old, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert ledger.summary()["analysed"] == 0.0
    fresh = al.Segment(time.time() - 20, b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(fresh, ledger, tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert ledger.summary()["analysed"] == 7.0


def test_a_selftest_window_diverts_the_transcript_and_never_wakes_the_mind(monkeypatch, tmp_path):
    emitted = []
    chained = []
    monkeypatch.setattr(ah, "emit", lambda site, row: emitted.append(row))
    monkeypatch.setattr(ah, "chain_call_watcher", lambda site: chained.append(site))
    monkeypatch.setattr(ah, "gate_wav", lambda p: "PASS")
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    now = time.time()
    (ah.out_dir(tmp_path) / ah.SELFTEST_WINDOW).write_text(
        json.dumps({"id": "w1", "since": now - 5, "until": now + 30}), encoding="utf-8")
    monkeypatch.setattr(al.GIGAAM, "transcribe", lambda wav: "миша проверка слуха")
    seg = al.Segment(now, b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert emitted[0]["status"] == "SELFTEST" and emitted[0]["stored"] == "selftest"
    assert chained == []  # a test phrase is never a call
    from mishe_tauftauf import text_around_us as tau
    assert tau.recent(tmp_path, now + 1, 60) == []
    rows = [json.loads(x) for x in (ah.out_dir(tmp_path) / ah.SELFTEST_CAPTURE).read_text().splitlines()]
    assert rows == [{"t": emitted[0]["t"], "id": "w1", "text": "миша проверка слуха"}]


def _psi(avg10: float, avg60: float) -> str:
    return f"some avg10={avg10:.2f} avg60={avg60:.2f} avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"


def test_memory_pressure_snapshot_names_host_own_and_hottest_sibling(tmp_path, monkeypatch):
    root = tmp_path / "user.slice"
    root.mkdir()
    (root / "mishe.slice").mkdir()
    (root / "mishe.slice" / "memory.pressure").write_text(_psi(0.00, 0.00))
    for name, v10, v60 in (("other.slice", 0.0, 0.5), ("tgft.slice", 2.5, 9.5), ("third.slice", 4.0, 3.0)):
        (root / name).mkdir()
        (root / name / "memory.pressure").write_text(_psi(v10, v60))
    real = al._psi_windows
    proc = {"/proc/pressure/memory": (7.5, 12.25), "/proc/pressure/cpu": (3.25, 4.5),
            "/proc/pressure/io": (0.5, 1.75)}
    monkeypatch.setattr(al, "_psi_windows", lambda p: proc[str(p)]
                        if str(p) in proc else real(p))
    snap = al.memory_pressure_snapshot(root)
    assert snap == {
        "host_mem_psi10": 7.5, "host_mem_psi60": 12.25,
        "own_mem_psi10": 0.0, "own_mem_psi60": 0.0,
        "sibling_mem_name": "tgft.slice",
        "sibling_mem_psi10": 2.5, "sibling_mem_psi60": 9.5,
        "host_cpu_psi10": 3.25, "host_cpu_psi60": 4.5,
        "own_cpu_psi10": None, "own_cpu_psi60": None,
        "host_io_psi10": 0.5, "host_io_psi60": 1.75,
    }


def test_memory_pressure_snapshot_keeps_unreadable_sources_none_not_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(al, "_psi_windows", lambda p: (None, None))
    snap = al.memory_pressure_snapshot(tmp_path / "absent")
    assert snap == {
        "host_mem_psi10": None, "host_mem_psi60": None,
        "own_mem_psi10": None, "own_mem_psi60": None,
        "sibling_mem_name": None,
        "sibling_mem_psi10": None, "sibling_mem_psi60": None,
        "host_cpu_psi10": None, "host_cpu_psi60": None,
        "own_cpu_psi10": None, "own_cpu_psi60": None,
        "host_io_psi10": None, "host_io_psi60": None,
    }
    root = tmp_path / "partial"
    (root / "mishe.slice").mkdir(parents=True)
    (root / "mishe.slice" / "memory.pressure").write_text("garbage\n")
    (root / "eaten.slice").mkdir()
    (root / "eaten.slice" / "memory.pressure").write_text("some avg10=bad avg60=1.00 avg300=0.0 total=1\n")
    monkeypatch.setattr(al, "_psi_windows", lambda p: (None, None)
                        if str(p).startswith(str(tmp_path)) else (None, None))
    # A slice with no parseable avg60 is skipped, not named as the hottest.
    snap = al.memory_pressure_snapshot(root)
    assert snap["sibling_mem_name"] is None and snap["own_mem_psi60"] is None


def test_plain_room_speech_chains_the_watcher_only_while_a_confirmation_is_pending(monkeypatch, tmp_path):
    chained = []
    monkeypatch.setattr(ah, "chain_call_watcher", lambda site: chained.append(site))
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "gate_wav", lambda p: "PASS")
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    monkeypatch.setattr(al, "transcribe_segment", lambda wav, v, row=None: "да")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert chained == []
    pending = tmp_path / "spatial" / "work" / "household" / "pending-confirm.json"
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text("{}\n", encoding="utf-8")
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert chained == [tmp_path]


def test_a_named_sentence_without_a_hint_match_chains_the_call_watcher(monkeypatch, tmp_path):
    """A long sentence naming Mishe with no clean HINT match is NO_HINT; it must still wake the watcher."""
    chained = []
    monkeypatch.setattr(ah, "chain_call_watcher", lambda site: chained.append(site))
    monkeypatch.setattr(ah, "chain_if_confirm_pending", lambda site: chained.append("confirm"))
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "gate_wav", lambda p: "PASS")
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    monkeypatch.setattr(ah, "transcribe", lambda *a, **k: "ну вот что то про мишу говорили вчера вечером")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert chained == [tmp_path]


def test_an_unnamed_sentence_does_not_chain_the_call_watcher(monkeypatch, tmp_path):
    chained = []
    monkeypatch.setattr(ah, "chain_call_watcher", lambda site: chained.append(site))
    monkeypatch.setattr(ah, "chain_if_confirm_pending", lambda site: chained.append("confirm"))
    monkeypatch.setattr(ah, "emit", lambda site, row: None)
    monkeypatch.setattr(ah, "gate_wav", lambda p: "PASS")
    monkeypatch.setattr(ah, "text_gate", lambda t: "PASS")
    monkeypatch.setattr(ah, "transcribe", lambda *a, **k: "ну вот что то говорили вчера вечером")
    seg = al.Segment(time.time(), b"\0" * (al.SEG_S * al.BPS), 7.0)
    al.process(seg, al.Ledger(), tmp_path, vocab(), "livingroom", "plughw:0,0")
    assert chained == ["confirm"]

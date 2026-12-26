"""checks/gbt-speaker-usage.py: the Bose path is judged by its audio, not by its link word.

Measured 2026-12-19: ``link-status`` read ``connected`` for two days while the bridge's inner
``pw-play`` fed the S/PDIF default sink with zero links into the speaker. A check that trusted the
link word would have called that healthy, so these tests drive the two readings separately: where
the player's audio goes, and whether it is being consumed.
"""
import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gbt_speaker_usage", REPO / "checks/gbt-speaker-usage.py")
gsu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gsu)

ADDRESS = "28:11:A5:B8:9E:A2"
WANT = "bluez_output.28_11_A5_B8_9E_A2"


@pytest.fixture
def devices(tmp_path):
    path = tmp_path / "devices.json"
    path.write_text('{"speaker": {"address": "%s"}}' % ADDRESS, encoding="utf-8")
    return path


@pytest.fixture
def link_status(tmp_path):
    path = tmp_path / "link-status"
    path.write_text("connected\n", encoding="utf-8")
    return path


def reading(monkeypatch, devices, link_status, tmp_path, *, sink, rate=190000.0, note=""):
    monkeypatch.setattr(gsu, "player_pid", lambda *a, **k: "4242")
    monkeypatch.setattr(gsu, "stream_sink", lambda: sink)
    monkeypatch.setattr(gsu, "flow_rate", lambda pid, state, now: (rate, note))
    return gsu.measure(devices=devices, link_status=link_status, state=tmp_path / "state.json")


def test_audio_reaching_the_speaker_is_green(monkeypatch, devices, link_status, tmp_path):
    r = reading(monkeypatch, devices, link_status, tmp_path, sink=WANT + ".1")
    assert r["verdict"] == gsu.GREEN


def test_the_2026_12_19_misroute_to_the_default_sink_is_red(monkeypatch, devices, link_status, tmp_path):
    """The exact defect: connected link, audio going to the S/PDIF sink, bytes still flowing."""
    r = reading(monkeypatch, devices, link_status, tmp_path,
                sink="alsa_output.pci-0000_2d_00.4.iec958-stereo")
    assert r["verdict"] == gsu.RED
    assert "iec958" in r["why"] and WANT in r["why"]


def test_a_disconnected_speaker_link_is_named_as_disconnected_not_a_misroute(
        monkeypatch, devices, link_status, tmp_path):
    """2026-12-25: the Bose is off; pw-play falls back to S/PDIF and the RED must not
    read like the 2026-12-19 bridge misroute (link-status really says not-connected)."""
    link_status.write_text("not-connected\n", encoding="utf-8")
    r = reading(monkeypatch, devices, link_status, tmp_path,
                sink="alsa_output.pci-0000_2d_00.4.iec958-stereo")
    assert r["verdict"] == gsu.RED
    assert "not connected" in r["why"] and "not-connected" in r["why"]
    assert "iec958" in r["why"] and WANT in r["why"]


def test_a_routed_but_stalled_path_is_red(monkeypatch, devices, link_status, tmp_path):
    r = reading(monkeypatch, devices, link_status, tmp_path, sink=WANT + ".1", rate=100.0)
    assert r["verdict"] == gsu.RED
    assert "100 B/s" in r["why"]


def test_the_profile_suffix_and_hex_case_do_not_make_a_misroute(monkeypatch, devices, link_status, tmp_path):
    r = reading(monkeypatch, devices, link_status, tmp_path,
                sink="bluez_output.28_11_a5_b8_9e_a2.1")
    assert r["verdict"] == gsu.GREEN


def test_an_unreadable_rate_is_unknown_never_green(monkeypatch, devices, link_status, tmp_path):
    r = reading(monkeypatch, devices, link_status, tmp_path, sink=WANT + ".1", rate=None,
                note="no previous counter, so no rate yet")
    assert r["verdict"] == gsu.UNKNOWN
    assert "no previous counter" in r["why"]


def test_a_missing_speaker_address_is_unknown(tmp_path, link_status):
    devices = tmp_path / "devices.json"
    devices.write_text('{"speaker": {}}', encoding="utf-8")
    r = gsu.measure(devices=devices, link_status=link_status, state=tmp_path / "state.json")
    assert r["verdict"] == gsu.UNKNOWN


def test_a_missing_player_is_unknown(monkeypatch, devices, link_status, tmp_path):
    monkeypatch.setattr(gsu, "player_pid", lambda *a, **k: None)
    r = gsu.measure(devices=devices, link_status=link_status, state=tmp_path / "state.json")
    assert r["verdict"] == gsu.UNKNOWN

def test_a_disconnected_link_with_no_player_is_red_not_unknown(monkeypatch, devices, link_status, tmp_path):
    """2026-12-26: speaker off/unreachable => gbt-audio waits with no pw-play and no sink.
    This is a known disconnected state (link-status says not-connected), not an unreadable
    bridge mystery; classify as RED so the signal names the real condition."""
    link_status.write_text("not-connected\n", encoding="utf-8")
    monkeypatch.setattr(gsu, "player_pid", lambda *a, **k: None)
    r = gsu.measure(devices=devices, link_status=link_status, state=tmp_path / "state.json")
    assert r["verdict"] == gsu.RED
    assert "not connected" in r["why"]
    assert "not-connected" in r["why"]


def test_unreadable_links_are_unknown_not_a_wrong_route(monkeypatch, devices, link_status, tmp_path):
    monkeypatch.setattr(gsu, "player_pid", lambda *a, **k: "4242")
    monkeypatch.setattr(gsu, "stream_sink", lambda: None)
    r = gsu.measure(devices=devices, link_status=link_status, state=tmp_path / "state.json")
    assert r["verdict"] == gsu.UNKNOWN


def test_sink_name_keeps_the_address_case():
    # PipeWire names the sink with the address's own hex case; the check must not guess.
    assert gsu.sink_name(ADDRESS) == WANT


def test_same_sink_accepts_a_profile_suffix_and_ignores_case():
    assert gsu.same_sink(WANT + ".1", WANT)
    assert gsu.same_sink(WANT, WANT)
    assert gsu.same_sink("bluez_output.28_11_a5_b8_9e_a2.1", WANT)
    assert not gsu.same_sink("alsa_output.pci-0000_2d_00.4.iec958-stereo", WANT)
    assert not gsu.same_sink(None, WANT)


def test_stream_sink_reads_either_direction_of_a_pw_link():
    # pw-link -l prints each link twice; a parser that trusts only one direction loses the edge.
    graph = (
        "bluez_output.28_11_A5_B8_9E_A2.1:playback_FL\n"
        "  |<- pw-play:output_FL\n"
        "bluez_output.28_11_A5_B8_9E_A2.1:playback_FR\n"
        "  |<- pw-play:output_FR\n"
        "pw-play:output_FL\n"
        "  |-> bluez_output.28_11_A5_B8_9E_A2.1:playback_FL\n"
    )
    seen = gsu._run
    gsu._run = lambda argv, timeout=10: graph if argv[:2] == ["pw-link", "-l"] else seen(argv, timeout)
    try:
        assert gsu.stream_sink() == "bluez_output.28_11_A5_B8_9E_A2.1"
    finally:
        gsu._run = seen


def test_stream_sink_names_the_wrong_sink_rather_than_nothing():
    """A misroute must be visible: returning None would read as 'unreadable', not 'wrong place'."""
    graph = ("alsa_output.pci-0000_2d_00.4.iec958-stereo:playback_FL\n"
             "  |<- pw-play:output_FL\n")
    seen = gsu._run
    gsu._run = lambda argv, timeout=10: graph
    try:
        assert gsu.stream_sink() == "alsa_output.pci-0000_2d_00.4.iec958-stereo"
    finally:
        gsu._run = seen


def test_stream_sink_is_none_without_a_player_edge():
    seen = gsu._run
    gsu._run = lambda argv, timeout=10: "bluez_output.x:playback_FL\n  |<- something:output_FL\n"
    try:
        assert gsu.stream_sink() is None
    finally:
        gsu._run = seen

"""checks/gbt-capture-health.py: catch a stranded Bose capture while the listener holds the FIFO.

gbt row 4.5 recovers an external card-profile reset mid-capture, but its blind re-selects are
bounded. When they run out the bridge keeps the listener attached (no EOF) and publishes
``capture_error`` / ``capture_flowing: false``; nothing transcribes and only a journal reader
notices. These tests drive the listener status and bridge status together:
idle/healthy are GREEN, the first unhealthy sample is UNKNOWN, a persisted fault is RED, and a
missing or stale status is never GREEN.
"""
import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gbt_capture_health", REPO / "checks/gbt-capture-health.py")
gch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gch)

FIFO = "/home/mesh-home/.config/goluboytooth/capture.fifo"
CAMERA = "plughw:CARD=Camera,DEV=0"
NOW = 1_798_100_000.0


def write_listener(site: Path, now: float, **over):
    doc = {"t": now, "state": "LISTENING", "device": FIFO, "coverage_state": "GREEN"}
    doc.update(over)
    p = site / "spatial" / "work" / "household" / "audio-listener-status.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc), encoding="utf-8")


def write_bridge(path: Path, now: float, **over):
    doc = {"written": now, "linked": True, "flowing": True, "capture_flowing": True,
           "capture_error": None, "card_profile": "headset-head-unit-cvsd",
           "capture_device": "1909137"}
    doc.update(over)
    path.write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def site(tmp_path):
    s = tmp_path / "site"
    s.mkdir()
    return s


def measure(site, bridge, state, now):
    return gch.measure(site, bridge, state, now=now)


def test_camera_fallback_is_idle_not_a_health_claim(site, tmp_path):
    write_listener(site, NOW, device=CAMERA)
    bridge = tmp_path / "stream-status"
    write_bridge(bridge, NOW, capture_flowing=False, capture_error=None, card_profile="a2dp-sink")
    r = measure(site, bridge, tmp_path / "state.json", NOW)
    assert r["verdict"] == gch.GREEN and r["held"] is False


def test_suspended_holding_the_fifo_path_is_idle(site, tmp_path):
    write_listener(site, NOW, state="SUSPENDED", device=FIFO)
    bridge = tmp_path / "stream-status"
    write_bridge(bridge, NOW)
    r = measure(site, bridge, tmp_path / "state.json", NOW)
    assert r["verdict"] == gch.GREEN and r["held"] is False


def test_held_fifo_and_healthy_bridge_capture_is_green(site, tmp_path):
    write_listener(site, NOW)
    bridge = tmp_path / "stream-status"
    write_bridge(bridge, NOW)
    r = measure(site, bridge, tmp_path / "state.json", NOW)
    assert r["verdict"] == gch.GREEN and r["held"] is True


@pytest.mark.parametrize("over", [
    {"capture_error": "no_capture_source", "capture_flowing": False, "card_profile": None},
    {"capture_error": "profile_switch_failed", "capture_flowing": False},
    {"capture_error": None, "capture_flowing": False},
    {"capture_error": None, "capture_flowing": True, "card_profile": "a2dp-sink"},
])
def test_a_persisted_bridge_capture_fault_while_the_fifo_is_held_is_red(site, tmp_path, over):
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    write_listener(site, NOW)
    write_bridge(bridge, NOW, **over)
    first = measure(site, bridge, state, NOW)
    assert first["verdict"] == gch.UNKNOWN, "a single sample may be a startup transient"
    write_listener(site, NOW + 300)
    write_bridge(bridge, NOW + 300, **over)
    second = measure(site, bridge, state, NOW + 300)
    assert second["verdict"] == gch.RED


def test_a_transient_fault_clears_on_the_next_run(site, tmp_path):
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    write_listener(site, NOW)
    write_bridge(bridge, NOW, capture_error="no_capture_source", capture_flowing=False)
    assert measure(site, bridge, state, NOW)["verdict"] == gch.UNKNOWN
    write_listener(site, NOW + 300)
    write_bridge(bridge, NOW + 300)
    assert measure(site, bridge, state, NOW + 300)["verdict"] == gch.GREEN


def test_the_red_reason_names_the_bridge_fault(site, tmp_path):
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    write_listener(site, NOW)
    write_bridge(bridge, NOW, capture_error="no_capture_source", capture_flowing=False,
                 card_profile=None)
    measure(site, bridge, state, NOW)
    write_listener(site, NOW + 300)
    write_bridge(bridge, NOW + 300, capture_error="no_capture_source", capture_flowing=False,
                 card_profile=None)
    r = measure(site, bridge, state, NOW + 300)
    assert "no_capture_source" in r["why"] and "FIFO" in r["why"]


def test_a_stale_bridge_status_while_the_fifo_is_held_is_unknown(site, tmp_path):
    bridge = tmp_path / "stream-status"
    write_listener(site, NOW)
    write_bridge(bridge, NOW - 60)
    r = measure(site, bridge, tmp_path / "state.json", NOW)
    assert r["verdict"] == gch.UNKNOWN and "stale" in r["why"]


def test_a_missing_bridge_status_while_the_fifo_is_held_is_unknown(site, tmp_path):
    write_listener(site, NOW)
    r = measure(site, tmp_path / "missing-status", tmp_path / "state.json", NOW)
    assert r["verdict"] == gch.UNKNOWN


def test_a_fifo_restart_spin_with_a_disconnected_speaker_is_red(site, tmp_path):
    """The listener selected the FIFO but is restarting on it: not idle camera GREEN."""
    write_listener(site, NOW, state="RESTARTING", device=FIFO, coverage_state="RED")
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    write_bridge(bridge, NOW, link="not-connected", speaker_sink=None,
                 capture_flowing=False, capture_error="profile_switch_failed",
                 card_profile=None)
    first = measure(site, bridge, state, NOW)
    assert first["verdict"] == gch.UNKNOWN, "a single sample may be a transient"
    assert "not-connected" in first["why"]
    write_listener(site, NOW + 300, state="RESTARTING", device=FIFO, coverage_state="RED")
    write_bridge(bridge, NOW + 300, link="not-connected", speaker_sink=None,
                 capture_flowing=False, capture_error="profile_switch_failed",
                 card_profile=None)
    second = measure(site, bridge, state, NOW + 300)
    assert second["verdict"] == gch.RED and second["held"] is False


def test_a_fifo_restart_spin_is_red_even_without_a_readable_bridge_status(site, tmp_path):
    write_listener(site, NOW, state="RESTARTING", device=FIFO)
    state = tmp_path / "state.json"
    r = measure(site, tmp_path / "missing-status", state, NOW)
    assert r["verdict"] == gch.UNKNOWN
    write_listener(site, NOW + 300, state="RESTARTING", device=FIFO)
    r = measure(site, tmp_path / "missing-status", state, NOW + 300)
    assert r["verdict"] == gch.RED and "RESTARTING" in r["why"]


def test_a_camera_restart_is_not_judged_as_a_bridge_fault(site, tmp_path):
    write_listener(site, NOW, state="RESTARTING", device=CAMERA)
    bridge = tmp_path / "stream-status"
    write_bridge(bridge, NOW, link="not-connected", capture_flowing=False,
                 capture_error="profile_switch_failed", card_profile=None)
    r = measure(site, bridge, tmp_path / "state.json", NOW)
    assert r["verdict"] == gch.GREEN and r["held"] is False


def test_a_stale_listener_status_is_unknown(site, tmp_path):
    bridge = tmp_path / "stream-status"
    write_listener(site, NOW - 300)
    write_bridge(bridge, NOW)
    r = measure(site, bridge, tmp_path / "state.json", NOW)
    assert r["verdict"] == gch.UNKNOWN and "listener status" in r["why"]


def test_idle_camera_with_lost_a2dp_profile_goes_red_after_confirmation(site, tmp_path):
    """The 2027-01-01 04:27-08:52Z blind spot: listener on camera, card stuck on HFP."""
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    for t, want in ((NOW, gch.UNKNOWN), (NOW + 300, gch.RED)):
        write_listener(site, t, device=CAMERA)
        write_bridge(bridge, t, link="connected", capture_flowing=False,
                     card_profile="headset-head-unit-cvsd", a2dp_sink_available=False)
        r = measure(site, bridge, state, t)
        assert r["verdict"] == want and r["held"] is False
    assert "a2dp_sink_available" in r["why"] and "headset-head-unit-cvsd" in r["why"]


def test_a_suspended_speaker_with_lost_a2dp_profile_is_red_too(site, tmp_path):
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    write_listener(site, NOW, state="SUSPENDED", device=FIFO)
    write_bridge(bridge, NOW, link="connected", capture_flowing=False,
                 card_profile="headset-head-unit-cvsd", a2dp_sink_available=False)
    assert measure(site, bridge, state, NOW)["verdict"] == gch.UNKNOWN
    write_listener(site, NOW + 300, state="SUSPENDED", device=FIFO)
    write_bridge(bridge, NOW + 300, link="connected", capture_flowing=False,
                 card_profile="headset-head-unit-cvsd", a2dp_sink_available=False)
    r = measure(site, bridge, state, NOW + 300)
    assert r["verdict"] == gch.RED and r["held"] is False


def test_a_brief_profile_swap_in_idle_does_not_alarm(site, tmp_path):
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    write_listener(site, NOW, device=CAMERA)
    write_bridge(bridge, NOW, link="connected", capture_flowing=False,
                 card_profile="off", a2dp_sink_available=False)
    assert measure(site, bridge, state, NOW)["verdict"] == gch.UNKNOWN
    write_listener(site, NOW + 30, device=CAMERA)
    write_bridge(bridge, NOW + 30, link="connected", capture_flowing=False,
                 card_profile="a2dp-sink", a2dp_sink_available=True)
    r = measure(site, bridge, state, NOW + 30)
    assert r["verdict"] == gch.GREEN and r["held"] is False


def test_a_disconnected_speaker_or_stale_status_is_not_profile_loss(site, tmp_path):
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    write_listener(site, NOW, device=CAMERA)
    write_bridge(bridge, NOW, link="not-connected", capture_flowing=False,
                 card_profile="off", a2dp_sink_available=False)
    assert measure(site, bridge, state, NOW)["verdict"] == gch.GREEN
    write_bridge(bridge, NOW - 300, link="connected", capture_flowing=False,
                 card_profile="headset-head-unit-cvsd", a2dp_sink_available=False)
    assert measure(site, bridge, state, NOW)["verdict"] == gch.GREEN


def test_a_profile_fault_clears_and_resets_after_a2dp_returns(site, tmp_path):
    bridge = tmp_path / "stream-status"
    state = tmp_path / "state.json"
    write_listener(site, NOW, device=CAMERA)
    write_bridge(bridge, NOW, link="connected", capture_flowing=False,
                 card_profile="headset-head-unit-cvsd", a2dp_sink_available=False)
    assert measure(site, bridge, state, NOW)["verdict"] == gch.UNKNOWN
    write_listener(site, NOW + 300, device=CAMERA)
    write_bridge(bridge, NOW + 300, link="connected", capture_flowing=False,
                 card_profile="a2dp-sink", a2dp_sink_available=True)
    assert measure(site, bridge, state, NOW + 300)["verdict"] == gch.GREEN
    write_listener(site, NOW + 310, device=CAMERA)
    write_bridge(bridge, NOW + 310, link="connected", capture_flowing=False,
                 card_profile="headset-head-unit-cvsd", a2dp_sink_available=False)
    r = measure(site, bridge, state, NOW + 310)
    assert r["verdict"] == gch.UNKNOWN, "a fresh fault needs its own confirmation window"

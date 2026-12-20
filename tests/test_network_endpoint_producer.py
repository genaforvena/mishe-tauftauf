"""Endpoint round-trip producer and detector: a dead or stale eth0 ping is UNKNOWN, never GREEN.

The producer reads the sing-box outbound server IPs from the router's own config and pings
each via eth0, so a rotation is followed automatically and the tun0 ~1 ms figure never
masquerades as the path. The detector judges only the newest batch, so a retired endpoint's
last row cannot hold it UNKNOWN forever.
"""
import calendar
import importlib.util
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


boundary = load(REPO / "tools" / "network_boundary.py", "network_boundary_endpoint_under_test")
producer = load(REPO / "tools" / "network_endpoint_rtt.py", "network_endpoint_rtt_under_test")
care = load(REPO / "checks" / "network-care.py", "network_care_endpoint_under_test")

NOW = calendar.timegm(time.strptime("2026-12-11T02:00Z", "%Y-%m-%dT%H:%MZ"))

PING_OK = """@@TARGET 144.225.67.208
PING 144.225.67.208 (144.225.67.208): 56 data bytes
64 bytes from 144.225.67.208: seq=0 ttl=50 time=193.749 ms
64 bytes from 144.225.67.208: seq=1 ttl=50 time=193.308 ms

--- 144.225.67.208 ping statistics ---
8 packets transmitted, 8 packets received, 0% packet loss
round-trip min/avg/max = 193.200/193.419/193.749 ms
@@HANDSHAKE 144.225.67.208
appconnect=0.834011 code=200
"""

PING_LOST = """@@TARGET 144.225.67.208
PING 144.225.67.208 (144.225.67.208): 56 data bytes

--- 144.225.67.208 ping statistics ---
8 packets transmitted, 0 packets received, 100% packet loss
"""


def test_decode_endpoint_pings_answer_and_silence():
    rows = boundary.decode_endpoint_pings(PING_OK + PING_LOST.replace("208", "36"), 8)
    assert rows[0] == {"target": "144.225.67.208", "avg_ms": 193.419, "loss": 0.0, "packets": 8}
    assert rows[1]["target"] == "144.225.67.36"
    assert rows[1]["avg_ms"] is None and rows[1]["loss"] == 100.0


def test_decode_endpoint_handshake_reads_answer_and_failure():
    out = boundary.decode_endpoint_handshake(
        "@@HANDSHAKE 144.225.67.208\nappconnect=0.834011 code=200\n"
        "@@HANDSHAKE 144.225.67.36\nappconnect=0.000000 code=000\n")
    assert out == {"144.225.67.208": 834.0, "144.225.67.36": None}
    assert boundary.decode_endpoint_handshake("no handshake blocks\n") == {}


def test_decode_endpoint_pings_no_blocks_raises():
    try:
        boundary.decode_endpoint_pings("no pings here\n", 8)
    except ValueError:
        return
    raise AssertionError("expected ValueError when no target block is present")


class TestProducer(unittest.TestCase):
    def test_collect_stamps_rows_and_uses_eth0(self):
        fake = mock.Mock(returncode=0, stdout=PING_OK, stderr="")
        rows = producer.collect(NOW, run=lambda *a, **k: fake)
        self.assertEqual(rows, [{"at": "2026-12-11T02:00Z", "target": "144.225.67.208",
                                 "from": "router eth0", "handshake_ms": 834.0,
                                 "avg_ms": 193.419, "loss": 0.0, "packets": 8}])

    def test_failed_ssh_writes_nothing(self):
        fake = mock.Mock(returncode=1, stdout="", stderr="denied")
        self.assertIsNone(producer.collect(NOW, run=lambda *a, **k: fake))

    def test_append_drops_rows_older_than_keep(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / "network").mkdir()
            old = {"at": "2026-12-01T02:00Z", "target": "144.225.67.36", "avg_ms": 1.0, "loss": 0, "packets": 8}
            (home / "network" / "endpoint-rtt.jsonl").write_text(json.dumps(old) + "\n")
            new = {"at": "2026-12-11T02:00Z", "target": "144.225.67.208", "avg_ms": 2.0, "loss": 0, "packets": 8}
            kept = producer.append_rows(home, [new], NOW)
            self.assertEqual([r["target"] for r in kept], ["144.225.67.208"])


def _row(at, target, avg, loss=0, handshake=834.0):
    return {"at": at, "target": target, "from": "router eth0", "avg_ms": avg, "loss": loss,
            "packets": 8, "handshake_ms": handshake}


class TestEndpointState(unittest.TestCase):
    def test_fresh_batch_green(self):
        rows = [_row("2026-12-11T01:59Z", "144.225.67.208", 193.4)]
        code, msg = care.endpoint_state(rows, NOW)
        self.assertEqual(code, 0)
        self.assertIn("144.225.67.208 193.4 ms", msg)
        self.assertIn("handshake 834 ms", msg)

    def test_missing_handshake_unknown(self):
        rows = [_row("2026-12-11T01:59Z", "144.225.67.208", 193.4, handshake=None)]
        code, msg = care.endpoint_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("direct handshake no answer", msg)

    def test_no_rows_unknown(self):
        code, _ = care.endpoint_state([], NOW)
        self.assertEqual(code, 3)

    def test_stale_newest_batch_unknown(self):
        rows = [_row("2026-12-10T22:52Z", "144.225.67.36", 199.1)]
        code, msg = care.endpoint_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("newest reading", msg)

    def test_no_answer_unknown(self):
        rows = [_row("2026-12-11T01:59Z", "144.225.67.208", None, 100)]
        code, msg = care.endpoint_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("no answer", msg)

    def test_retired_endpoint_does_not_hold_unknown(self):
        rows = [
            _row("2026-12-11T01:27Z", "144.225.67.36", 199.1),   # retired at rotation
            _row("2026-12-11T01:59Z", "144.225.67.208", 193.4),  # newest batch only
        ]
        # Judge at 03:59Z: the retired row is 2.5 h old (past the window bound)
        # but the newest batch is exactly 2 h old, still fresh.
        code, msg = care.endpoint_state(rows, NOW + 2 * 3600)
        self.assertEqual(code, 0)
        self.assertNotIn("144.225.67.36", msg)

    def test_one_missed_run_is_unknown_not_green(self):
        # The producer runs every 2 h. At the old 3 h bound a batch 4 h old (one
        # run missed) still read GREEN while the window had already said UNKNOWN.
        rows = [_row("2026-12-11T01:59Z", "144.225.67.208", 193.4)]
        code, msg = care.endpoint_state(rows, NOW + 4 * 3600)
        self.assertEqual(code, 3)
        self.assertIn("newest reading", msg)


class TestDuties(unittest.TestCase):
    def test_endpoint_duties_declared(self):
        duties = {d["name"]: d for d in json.loads((REPO / "duties.json").read_text(encoding="utf-8"))["duties"]}
        prod = duties["network-endpoint-rtt"]
        self.assertEqual(prod["command"][1:], ["{repo}/tools/network_endpoint_rtt.py", "--home", "{home}"])
        self.assertEqual(prod["resolver"], "network")
        det = duties["network-endpoint"]
        self.assertEqual(det["command"][1:], ["{repo}/checks/network-care.py", "endpoint", "--home", "{home}", "--repo", "{repo}"])
        self.assertEqual(det["resolver"], "network")
